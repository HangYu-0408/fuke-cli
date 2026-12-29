"""Parallel scene jobs. Submit edits and appends separately, then read each condition back."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from threading import RLock
from time import sleep
from uuid import uuid4

from .._goods_init_cli import load
from .conditions import PRODUCT_LINK_EVENT, PRODUCT_LINK_PLACEHOLDER, products, scene_fingerprint
from .merge import batches, check_content, check_retained, locate, merge
from .plan import group_key
from .service import ERRORS, Uncertain, combine_targets, event_scene

SUCCESS = {"verified", "already_exists"}
UNCONFIRMED = {"in_progress", "uncertain", "saved_but_not_recalled", "recall_uncertain"}


def read_journal(path):
    if not path or not Path(path).expanduser().is_file():
        return {}
    return load(path)


def persist(path, journal):
    if not path:
        return
    dest = Path(path).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest.with_name(dest.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(journal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(dest)
    finally:
        temporary.unlink(missing_ok=True)


def recall(service, scope, sid, items, records):
    found = service.searches((scope, q, ()) for item in items
                             if item.get("special_event") != PRODUCT_LINK_EVENT for q in item["utterances"])
    for item in items:
        record = records[item["id"]]
        record["recall"] = []
        if item.get("special_event") == PRODUCT_LINK_EVENT:
            record.update(special_event=PRODUCT_LINK_EVENT, routing_check={
                "method": "scene_id_readback", "placeholder": PRODUCT_LINK_PLACEHOLDER, "verified": True})
            continue
        for q in item["utterances"]:
            hit = found[scope, q, ()]
            check = {"utterance": q, "recalled": any(str(s["id"]) == str(sid) for s in hit["candidates"])}
            if hit.get("error"):
                check.update(error=hit["error"], recalled=None)
            record["recall"].append(check)
        if any(r.get("error") for r in record["recall"]):
            record.update(status="recall_uncertain", error="已回读到知识，部分问法检索失败")
        elif not all(r["recalled"] for r in record["recall"]):
            record.update(status="saved_but_not_recalled", error="已回读到知识，部分问法未召回目标场景")


def check_batch(service, scope, sid, items, desired, decisions, retained, scene, delays):
    records = {}
    for delay in [0, *delays]:
        if delay:
            sleep(delay)
        try:
            if scene is None:
                scene = service.scene(scope, sid)
            current = locate(scene, desired, items[0]["conditions"])
            check_retained(current, retained)
            snapshot = scene_fingerprint(scene)
        except ERRORS as exc:
            records = {item["id"]: {"status": "uncertain", "error": str(exc)} for item in items}
        else:
            records = {}
            for item in items:
                key = item["id"]
                decision = decisions[key]
                try:
                    if item.get("special_event") == PRODUCT_LINK_EVENT and not event_scene(scene, item["route"]):
                        raise ValueError("回读的场景定义与商品链接事件不符")
                    found = check_content(current, item, decision)
                    records[key] = {
                        "status": "already_exists" if decision["action"] == "reuse" else "verified",
                        "action": decision["action"], "scope": scope, "scene_id": sid, "condition_id": current["id"],
                        "content_id": found["id"], "enabled": found.get("enabled", True), "scene_fingerprint": snapshot,
                        "binding_check": {"verified": True, "product_bindings": item["product_bindings"],
                                          "merchant_relation_type": current.get("merchant_relation_type"),
                                          "relation_ids": current.get("relation_ids") or []}}
                except ERRORS as exc:
                    records[key] = {"status": "uncertain", "error": str(exc)}
            if all(row["status"] in SUCCESS for row in records.values()):
                break
        scene = None
    confirmed = [item for item in items if records[item["id"]]["status"] in SUCCESS]
    if confirmed:
        recall(service, scope, sid, confirmed, records)
    return records, scene


class Execution:
    def __init__(self, service, compiled, previous, journal_path, verify, delays):
        self.service = service
        self.verify = verify
        self.delays = delays
        self.path = journal_path
        self.lock = RLock()
        self.previous = previous
        if previous:
            combine_targets(previous, {"context": service.context})
            if previous.get("plan_sha256") != compiled["plan_sha256"]:
                raise ValueError("该记录属于另一方案，请用相应方案或不同记录文件")
        self.journal = {**compiled, "context": service.context, "compiled": compiled["items"],
                        "items": deepcopy(previous.get("items", {})),
                        "scene_snapshots": dict(previous.get("scene_snapshots", {})),
                        "mode": "verify" if verify else "save",
                        "summary": {}, "writes": 0, "created": 0}
        self.journal["shop"] = {"shop_id": service.shop.id, "name": service.shop.name, "platform": service.shop.platform}
        self.journal["customer_id"] = service.context.get("customer_id")

    def record(self, items, status=None, results=None, **fields):
        with self.lock:
            for item in items:
                key = item["id"]
                row = {**fields, **(results[key] if results else {"status": status})}
                self.journal["items"][key] = row
                if row.get("scene_fingerprint"):
                    self.journal["scene_snapshots"][f"{row['scope']}:{row['scene_id']}"] = row["scene_fingerprint"]
            persist(self.path, self.journal)

    def submit(self, items, desired, existing, scene, scope, sid, verify):
        batch = merge(sid, desired, existing, items)
        decisions = batch["decisions"]
        if verify:
            for key, decision in decisions.items():
                previous = self.previous.get("items", {}).get(key, {})
                if previous.get("content_id"):
                    decision["content_id"] = previous["content_id"]
                    if "enabled" in previous:
                        decision["enabled"] = previous["enabled"]
                decision["action"] = "verify"
        writing = batch["changed"] and not verify
        location = {"scope": scope, "scene_id": sid}
        issues, results = {}, {}
        if writing:
            self.record(items, "in_progress", **location)
            for request in batch["requests"]:
                try:
                    with self.lock:
                        self.journal["writes"] += 1
                    self.service.call(batch["endpoint"], request["body"])
                except Uncertain as exc:
                    issues.update(dict.fromkeys(request["item_ids"], str(exc)))
                except ERRORS as exc:
                    for key in request["item_ids"]:
                        results[key] = {"status": "failed", "error": str(exc)}
            scene = None
        after = scene
        pending = [item for item in items if item["id"] not in results]
        if pending:
            checked, after = check_batch(self.service, scope, sid, pending, desired, decisions,
                                         batch["retained"] if writing else [], scene, self.delays if writing else [])
            results.update(checked)
        for key, row in results.items():
            if key in issues:
                row["response_issue"] = issues[key]
            if verify and row["status"] == "uncertain" and not self.previous:
                row["status"] = "not_verified"
        self.record(items, results=results, **location)
        return after

    def locate_scene(self, group, verify):
        route = group[0]["route"]
        scope, sid = route["scope"], route.get("scene_id")
        known = {self.previous.get("items", {}).get(item["id"], {}).get("scene_id") for item in group}
        known.discard(None)
        if len(known) == 1:
            sid = next(iter(known))
        if not sid and group[0].get("special_event") == PRODUCT_LINK_EVENT:
            matches = [s for s in self.service.scenes(scope) if event_scene(s, route)]
            if len(matches) != 1:
                raise ValueError(f"找到 {len(matches)} 个商品链接场景，请指定编号或核对 event_title")
            sid = matches[0]["id"]
        if route["action"] == "create_custom" and not sid:
            hits = [s for s in self.service.scenes(scope, route["question"])
                    if s.get("question") == route["question"]]
            if len(hits) == 1:
                sid = hits[0]["id"]
            elif hits or verify:
                raise Uncertain("未能按首问唯一确认已建场景，可按编号回读")
            else:
                self.record(group, "in_progress", scope=scope)
                sid = self.service.create(route["question"], route.get("fields"))
                with self.lock:
                    self.journal["created"] += 1
                self.record(group, "created", scope=scope, scene_id=sid)
        return scope, sid

    def run_group(self, group):
        previous = self.previous.get("items", {})
        location = {}
        try:
            replay = [i for i in group if previous.get(i["id"], {}).get("status") in UNCONFIRMED]
            scope, sid = self.locate_scene(group, self.verify or bool(replay))
            location = {"scope": scope, "scene_id": sid}
            scene = self.service.scene(scope, sid)
            for item in group:
                if item.get("special_event") == PRODUCT_LINK_EVENT and not event_scene(scene, item["route"]):
                    raise ValueError("指定场景与商品链接事件定义不符")
            expected = self.previous.get("scene_snapshots", {}).get(f"{scope}:{sid}")
            snapshots = {item["route"].get("scene_fingerprint") for item in group} - {None}
            if not self.verify and not replay and (expected or snapshots):
                if (expected and expected != scene_fingerprint(scene)) or (
                        not expected and snapshots != {scene_fingerprint(scene)}):
                    raise ValueError("场景在检索后有变化，请回读最新条件和知识后合并")
            # Previously uncertain items are read-only on resume. No write request is repeated.
            for readonly, selection in ((True, group if self.verify else replay),
                                        (False, [] if self.verify else [i for i in group if i not in replay])):
                groups, failures = batches(self.service.context, scene, selection)
                for item, message in failures:
                    self.record([item], "uncertain" if readonly else "failed", error=message, **location)
                for desired, existing, items in groups:
                    try:
                        if scene is None:
                            scene = self.service.scene(scope, sid)
                        scene = self.submit(items, desired, existing, scene, scope, sid, readonly)
                    except ERRORS as exc:
                        self.record(items, "uncertain" if isinstance(exc, Uncertain) else "failed",
                                    error=str(exc), **location)
        except ERRORS as exc:
            for item in group:
                row = self.journal["items"].get(item["id"], {})
                if row.get("status") in SUCCESS and not self.verify:
                    continue
                status = "uncertain" if isinstance(exc, Uncertain) or row.get("status") in UNCONFIRMED else "failed"
                if row.get("scene_id") and not location:
                    location = {"scope": row.get("scope"), "scene_id": row["scene_id"]}
                self.record([item], status, error=str(exc), **location)

    def run(self):
        pending = [item for item in self.journal["compiled"] if self.verify or
                   self.previous.get("items", {}).get(item["id"], {}).get("status") not in SUCCESS]
        wanted = [key for item in pending for key in products(item["conditions"].get("product_ids"))]
        bindings, problems = self.service.resolve(wanted)
        jobs = {}
        for item in pending:
            try:
                expected = item["product_bindings"]
                for key in products(item["conditions"].get("product_ids")):
                    if key in problems:
                        raise ValueError(problems[key])
                    if key in expected and bindings.get(key) != expected[key]:
                        raise ValueError(f"商品 {key} 对应的内部编号已变化，请核对当前店铺")
                    expected[key] = bindings[key]
                if item.get("special_event") == PRODUCT_LINK_EVENT and not item["route"].get("scene_id"):
                    scope, sid = self.locate_scene([item], self.verify)
                    item["route"].update(scene_id=sid, scope=scope)
                if item["route"]["action"] == "create_custom":
                    # A malformed new condition can be reported without leaving an empty scene.
                    _, failures = batches(self.service.context, {}, [item])
                    if failures:
                        raise ValueError(failures[0][1])
                jobs.setdefault(group_key(item), []).append(item)
            except ERRORS as exc:
                self.record([item], "failed", error=str(exc))
        if not self.verify:
            self.precheck_custom(jobs)
        self.journal["execution"] = {"concurrency": self.service.workers, "scene_groups": len(jobs)}
        with ThreadPoolExecutor(max_workers=self.service.workers) as pool:
            list(pool.map(self.run_group, jobs.values()))
        result = self.journal
        records = result["items"]
        result["errors"].extend({"id": key, "error": f"{key}　{row.get('error') or row['status']}"}
                                for key, row in records.items() if row["status"] not in SUCCESS)
        result["summary"] = {"mode": result["mode"], "items": len(records), "writes": result["writes"],
                             "created": result["created"], "skipped": len(result["skipped"]),
                             "errors": len(result["errors"]), "warnings": len(result["warnings"])}
        for status in ("verified", "already_exists", "uncertain", "saved_but_not_recalled", "recall_uncertain", "failed"):
            result["summary"][status] = sum(r["status"] == status for r in records.values())
        for action in ("append", "replace", "deduplicate"):
            result["summary"][action] = sum(r.get("action") == action for r in records.values())
        result["summary"]["recall_checks"] = sum(len(r.get("recall", [])) for r in records.values())
        result["summary"]["routing_checks"] = sum("routing_check" in r for r in records.values())
        persist(self.path, result)
        return result

    def precheck_custom(self, jobs):
        checks = {}
        for key, group in jobs.items():
            if key[0] != "custom" or any(i["id"] in self.previous.get("items", {}) for i in group):
                continue
            for item in group:
                route = item["route"]
                if "reviewed_candidate_fingerprints" in route:
                    checks.setdefault(key, []).append((item, [(scope, q, ()) for scope in route["reviewed_scopes"]
                                                              for q in item["utterances"]]))
        if not checks:
            return
        found = self.service.searches(q for rows in checks.values() for _, keys in rows for q in keys)
        for key, rows in checks.items():
            try:
                for item, queries in rows:
                    known = item["route"]["reviewed_candidate_fingerprints"]
                    for query in queries:
                        hit = found[query]
                        if hit.get("error"):
                            raise ValueError(hit["error"])
                        if any(known.get(f"{query[0]}:{s['id']}") != scene_fingerprint(s) for s in hit["candidates"]):
                            raise ValueError("新建前检索到新增或变更的候选，请核对是否可复用")
            except ERRORS as exc:
                self.record(jobs.pop(key), "failed", error=str(exc))
