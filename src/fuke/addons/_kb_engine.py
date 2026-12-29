"""Fuke knowledge edit, verification and cross-shop synchronization."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from ..auth import checked, error_code, post
from ..knowledge.common import ExportError, without_secrets
from ..knowledge.export_service import available_repositories
from ..knowledge.fuke_client import _read_catalog
from ..knowledge.qa_mapping import is_agent_knowledge
from ._assistant.agent_tags import binding_evidence, invalid_tags
from ._kb_content import (agent_identity, base_condition, condition_fields, content_rows, equivalent,
                          keyword_pattern, same_condition, transform)

SCOPES = {"qa": 1, "custom": 3}
UPDATE = "/kb/updateCondition"
ADD = "/kb/addCondition"
CREATE = "/kb/addKeywordKBQa"
KEYWORDS = "/kb/updateKeywordKBQa"
DELETE_SCENE = "/kb/deleteKeywordKBQa"
SYNC = "/kb/syncKbQa"
ERRORS = (ExportError, ValueError, TypeError, KeyError, IndexError, AttributeError, OSError)


def array(value):
    return value if isinstance(value, list) else ([] if value is None else [value])


def enabled(value):
    return value not in (False, 0, "0", "false")


def matches(item, op):
    ids = {str(i) for i in array(op.get("content_id"))}
    family = op.get("knowledge", "all")
    return ((not ids or str(item.get("id")) in ids)
            and (family == "all" or (family == "agent") == is_agent_knowledge(item))
            and (op.get("query") or "") in (item.get("content") or "")
            and (op.get("find") or "") in (item.get("content") or "")
            and ("current_enabled" not in op or enabled(item.get("enabled", True)) == op["current_enabled"]))


def review_rows(rows):
    """Check active answers within one condition. Different replies may both be intentional."""
    by_text, by_question = defaultdict(list), defaultdict(list)
    for row in rows:
        if not enabled(row.get("enabled", True)):
            continue
        text = (row.get("content") or "").strip()
        question = re.match(r"^【([^】]+)】", text)
        answer = text[question.end():].strip() if question else text
        if not answer and not (row.get("images") or row.get("biz_qa_template") or is_agent_knowledge(row)):
            yield "empty_text", [row]
            continue
        by_text[text].append(row)
        if question:
            by_question[question[1].strip()].append(row)
    for group in by_text.values():
        variants = []
        for row in group:
            for variant in variants:
                if equivalent(variant[0], row):
                    variant.append(row)
                    break
            else:
                variants.append([row])
        for variant in variants:
            if len(variant) > 1:
                yield "duplicate", variant
    for group in by_question.values():
        if len({r["content"].strip() for r in group}) > 1:
            yield "multiple_answers", group


def unique(rows, label):
    if len(rows) != 1:
        raise ValueError(f"{label}匹配到 {len(rows)} 项，请核对编号或范围")
    return rows[0]


def verify_content(after, expected, old=None):
    """Use readback, including structured Agent identity, rather than a successful HTTP response."""
    if not equivalent(after, expected):
        return False
    if old is not None:
        for field, value in expected.items():
            if field in ("web_content", "tag_meta") or old.get(field) == value:
                continue
            if field == "knowledge_type" and agent_identity(expected):
                continue
            actual = after.get(field, True if field == "enabled" else None)
            if actual != value and not (actual is None and value in (None, "", [])):
                return False
    return True


class Library:
    def __init__(self, shop, *, ctx=None, client=None, snapshot=None, preview=False, concurrency=8):
        self.shop = shop
        self.ctx, self.client = ctx, client
        self.snapshot = snapshot
        self.preview = preview or snapshot is not None
        self.concurrency = concurrency
        self.reviewed = 0

    def read(self, repo, scene_id=None):
        if self.snapshot is not None:
            if repo not in available_repositories(self.snapshot):
                raise ValueError("这份快照未采集所选知识库")
            prefix = "" if repo == "qa" else "custom_"
            scenes = self.snapshot[prefix+"scenes"]
            version = self.snapshot.get(prefix+"catalog_meta", {}).get("is_v2")
        else:
            self.client.knowledge_params = {"search_qa_ids": [int(scene_id)]} if scene_id else {}
            scenes, meta = _read_catalog(self.client, self.shop, self.concurrency, SCOPES[repo])
            version = meta.get("is_v2")
        if scene_id:
            scenes = [s for s in scenes if str(s["id"]) == str(scene_id)]
        return scenes, version

    def write(self, endpoint, body):
        # The read client retries temporary transport failures. Mutations are sent once and re-read.
        response = post(self.ctx, endpoint, body, token=self.client._token)
        detail = response.get("message") or response.get("msg")
        if error_code(response) == "400" and isinstance(detail, str) and detail:
            if self.client._token:
                detail = detail.replace(self.client._token, "***")
            raise ExportError(f"保存知识未成功（代码 400）。{detail}")
        checked(response, "保存知识")
        return without_secrets(response.get("data"))

    def submit(self, record, endpoint, body, check):
        if self.preview:
            return dict(record, status="planned", sent=False, endpoint=endpoint, body=body)
        result = dict(record, endpoint=endpoint, sent=True, status="unverified")
        try:
            result["reply"] = self.write(endpoint, body)
        except ERRORS as exc:
            result["write_error"] = str(exc)
        try:
            confirmed = check()
            if confirmed:
                result.update(status="verified", verified=confirmed)
            else:
                result["message"] = "回读未核实全部变更，请检查当前知识，避免重复写入"
        except ERRORS as exc:
            result["message"] = str(exc)
        return result

    def condition(self, repo, scene_id, cond_id):
        scenes, version = self.read(repo, scene_id)
        scene = unique(scenes, "场景")
        cond = unique([c for c in scene.get("biz_kb_qa_conditions") or []
                       if str(c.get("id")) == str(cond_id)], "条件")
        return content_rows(scene, cond, version)

    def agent_check(self, record, row, cond_id, desired):
        """The catalogue may duplicate a valid Agent tag as an invalid id-only label."""
        ident = agent_identity(desired)
        if not ident:
            return True
        if not invalid_tags(row):
            return bool(binding_evidence(row, ident))
        record["warning"] = "知识列表含失效的 Agent 标记，另查条件详情核对实际关联"
        data = self.client._request("GET", "/kb/getConditionById", query={"condition_id": cond_id})["data"]
        if str(data.get("id")) != str(cond_id) or str(data.get("shop_id", self.shop.id)) != str(self.shop.id):
            return False
        detail = unique([x for x in content_rows({}, data, row.get("is_v2"))
                         if str(x["id"]) == str(row["id"])], "详情内的知识")
        verified = bool(binding_evidence(detail, ident))
        record["agent_detail_verified"] = verified
        return verified

    def toggle(self, repo, scene_id, condition_id, row, desired):
        key = dict(shop_id=self.shop.id, repository=repo, scene_id=scene_id, condition_id=condition_id,
                   content_id=row["id"])
        op = dict(key, action="toggle", enabled=desired)
        body = {"industry_system_type": SCOPES[repo], "shop_id": self.shop.id, "condition_id": condition_id,
                "content_id": row["id"], "enabled": int(desired)}

        def verify():
            rows = self.condition(repo, scene_id, condition_id)
            current = unique([x for x in rows if x["id"] == row["id"]], "知识条目")
            return equivalent(current, {**row, "enabled": desired})

        return self.submit(dict(key, operation=op, before=row.get("enabled", True), after=desired),
                           "/kb/toggleConditionContentEnabled", body, verify)

    def update(self, repo, scene, cond, original, op):
        key = dict(shop_id=self.shop.id, repository=repo, scene_id=scene["id"], condition_id=cond["id"])
        seen = []
        for row in original:
            if not matches(row, op):
                continue
            ident = row.get("id")
            try:
                after = transform(row, op)
                if op["action"] == "clean" and op.get("disable_duplicates") and enabled(after.get("enabled", True)):
                    if any(equivalent(prior, after) for prior in seen):
                        after = {**after, "enabled": False}
                    else:
                        seen.append(after)
                desired = enabled(after.get("enabled", True))
                before = enabled(row.get("enabled", True))
                # The editor's save endpoint ignores enabled. Toggle via the dedicated route.
                if "enabled" in row:
                    after["enabled"] = row["enabled"]
                else:
                    after.pop("enabled", None)
                if after == row and before == desired:
                    yield dict(key, content_id=ident, status="unchanged", sent=False)
                    continue
                if after != row:
                    exact = {**op, **key, "content_id": [ident]}
                    exact.pop("enabled", None)
                    exact.pop("disable_duplicates", None)
                    body = {"condition_id": cond["id"], "content_only": True,
                            "biz_kb_qa_contents": [{**after, "content_id": ident}]}

                    binding = {}

                    def verify():
                        rows = self.condition(repo, scene["id"], cond["id"])
                        current = unique([x for x in rows if x["id"] == ident], "知识条目")
                        return (verify_content(current, after, row) and
                                self.agent_check(binding, current, cond["id"], after))

                    result = self.submit(dict(key, content_id=ident, operation=exact,
                                              changes=[{"before": row, "after": after}]), UPDATE, body, verify)
                    yield {**result, **binding}
                    if result["status"] == "unverified":
                        continue
                if desired != before:
                    yield self.toggle(repo, scene["id"], cond["id"], after, desired)
            except ERRORS as exc:
                yield dict(key, content_id=ident, status="error", message=str(exc), sent=False)

    def keywords(self, scene, op):
        fields = ("question", "title", "reg_ex")
        if not any(field in op for field in fields):
            raise ValueError("请提供 question、title 或 reg_ex")
        body = {key: op.get(key, scene.get(key) or "") for key in fields}
        if "title" in op and "reg_ex" not in op:
            body["reg_ex"] = keyword_pattern(body["title"])
        body.update(shop_id=self.shop.id, kb_qa_id=scene["id"])
        record = dict(shop_id=self.shop.id, scene_id=scene["id"], repository="custom", operation=op)
        if all((scene.get(key) or "") == body[key] for key in fields):
            return dict(record, status="unchanged", sent=False)

        def verify():
            current = unique(self.read("custom", scene["id"])[0], "自定义场景")
            return all((current.get(key) or "") == body[key] for key in fields)

        return self.submit(record, KEYWORDS, body, verify)

    def add(self, repo, scenes, version, op):
        scene_id = op.get("scene_id")
        record = dict(shop_id=self.shop.id, repository=repo, scene_id=scene_id, operation=op)
        desired = transform({}, op)
        condition = {**base_condition(), **(op.get("condition") or {})}
        if not scene_id:
            if repo != "custom" or not op.get("question"):
                raise ValueError("请选择已有场景，或用 --question 指定新自定义场景")
            scenes = [s for s in scenes if s.get("question") == op["question"]]
            if not scenes:
                create = {"question": op["question"], "reg_ex": op.get("reg_ex", keyword_pattern(op.get("title", ""))),
                          "title": op.get("title", ""), "shop_id": self.shop.id}
                if self.preview:
                    return dict(record, status="planned", sent=False, endpoint=CREATE, body=create,
                                next_request={"endpoint": ADD, "condition": condition, "content": desired})
                record.update(created_scene_request=create, sent=True)
                try:
                    reply = self.write(CREATE, create)
                    identifier = reply.get("id") if isinstance(reply, dict) else reply
                    scenes, version = self.read(repo, identifier)
                    scenes = [s for s in scenes if s.get("question") == op["question"]]
                    record["scene_id"] = unique(scenes, "新场景")["id"]
                except ERRORS as exc:
                    return dict(record, status="unverified", message=f"请核对场景创建结果。{exc}")
        scene = unique(scenes, "场景")
        record["scene_id"] = scene["id"]
        conds = scene.get("biz_kb_qa_conditions") or []
        if op.get("condition_id") is not None:
            existing = unique([c for c in conds if str(c["id"]) == str(op["condition_id"])], "指定条件")
        else:
            candidates = [c for c in conds if same_condition(c, condition)]
            existing = unique(candidates, "等价条件") if candidates else None
        old = content_rows(scene, existing, version) if existing else []
        if existing:
            record["condition_id"] = existing["id"]
            found = next((r for r in old if equivalent(r, desired)), None)
            if found:
                return dict(record, status="unchanged", sent=False, content_id=found.get("id"))
            endpoint = UPDATE
            body = {"condition_id": existing["id"], "append_only": True, "biz_kb_qa_contents": [desired]}
        else:
            endpoint = ADD
            body = {**condition, "condition_id": 0, "shop_id": self.shop.id, "kb_qa_id": scene["id"],
                    "biz_kb_qa_contents": [desired]}

        def verify():
            current, ver = self.read(repo, scene["id"])
            current = unique(current, "场景")
            for c in current.get("biz_kb_qa_conditions") or []:
                if (existing and c["id"] != existing["id"]) or (not existing and not same_condition(c, condition)):
                    continue
                rows = content_rows(current, c, ver)
                if not all(any(r["id"] == item["id"] and equivalent(r, item) for r in rows) for item in old):
                    return False
                # Newly added records may be unconditionally enabled by the backend.
                # Only adjust a row demonstrably added by this call.
                old_ids = {item["id"] for item in old}
                matched = [row for row in rows if row["id"] not in old_ids and
                           equivalent(row, {**desired, "enabled": row.get("enabled", True)})]
                if len(matched) == 1:
                    row = matched[0]
                    if not self.agent_check(record, row, c["id"], desired):
                        return False
                    if "enabled" in desired and row.get("enabled", True) != desired["enabled"]:
                        switch = self.toggle(repo, scene["id"], c["id"], row, desired["enabled"])
                        record["switch"] = switch
                        if switch["status"] != "verified":
                            return False
                    return {"condition_id": c["id"], "content_id": row["id"]}
            return False

        result = self.submit(record, endpoint, body, verify)
        result.update(record)
        return result

    def sync(self, repo, scene, cond, row, op, target):
        body = {"shop_id": self.shop.id, "condition_id": cond["id"], "content_id": row["id"],
                "sync_shop_ids": [target], "sync_type": "content", "replace": op.get("replace", False),
                "sync_timeliness": op.get("sync_timeliness", 0), "dry_run": bool(op.get("service_preview")),
                "confirm_missing_condition": op.get("confirm_missing_condition", False)}
        exact = dict(op, repository=repo, scene_id=scene["id"], condition_id=cond["id"],
                     content_id=[row["id"]], target_shop_id=[target])
        record = dict(shop_id=self.shop.id, repository=repo, scene_id=scene["id"], condition_id=cond["id"],
                      content_id=row["id"], target_shop_id=target, operation=exact)
        if op.get("strategy") == "append":
            if op.get("service_preview"):
                raise ValueError("逐店追加可用 --preview，--service-preview 属于服务同步接口")
            fields = condition_fields(cond)
            override = op.get("target_condition") or {}
            if not isinstance(override, dict):
                raise ValueError("目标条件应为 JSON 对象")
            missing = [k for k in ("relation_ids", "relation_sku_ids", "exclude_relation_ids",
                                   "exclude_relation_sku_ids", "timeliness_id", "csr_ids")
                       if fields.get(k) and k not in override]
            if missing:
                raise ValueError("目标店需要对应的条件编号，使用 --target-condition 指定 " + ", ".join(missing))
            fields.update(override)
            translated = dict(action="add", shop_id=target, repository=repo, condition=fields,
                              enabled=enabled(row.get("enabled", True)))
            if repo == "qa" or op.get("target_scene_id"):
                translated["scene_id"] = op.get("target_scene_id") or scene["id"]
            else:
                translated.update(question=scene.get("question"), title=scene.get("title") or "",
                                  reg_ex=scene.get("reg_ex") or "")
            if is_agent_knowledge(row):
                if not op.get("agent_id") or not op.get("agent_name"):
                    raise ValueError("请用 --agent-id 和 --agent-name 指定目标店智能体")
                translated.update(agent_id=op["agent_id"], agent_name=op["agent_name"],
                                  content=row["content"].split("{自定义Agent}@", 1)[0])
            else:
                keys = ("content", "web_content", "images", "fallback_types", "fallback_content", "tag_meta",
                        "auto_send_types", "content_mode", "knowledge_type", "biz_qa_template", "todo_plan_id",
                        "todo_tag_type", "todo_plan_name")
                translated["payload"] = {k: row[k] for k in keys if k in row}
            if self.snapshot is not None:
                return dict(record, status="planned", sent=False, target_operation=translated)
            shop = self.client.select_shop(None, None, target)
            dest = Library(shop, ctx=self.ctx, client=self.client, concurrency=self.concurrency, preview=self.preview)
            result = next(dest.process(translated))
            return dict(record, status=result["status"], sent=result.get("sent", False), target_result=result)
        if self.preview:
            return dict(record, status="planned", sent=False, endpoint=SYNC, body=body)
        shop = self.client.select_shop(None, None, target)
        if body["dry_run"]:
            return sync_feedback(dict(record, status="service_preview", sent=True, reply=self.write(SYNC, body)))
        dest = Library(shop, ctx=self.ctx, client=self.client, concurrency=self.concurrency)

        def verify():
            scenes, version = dest.read(repo, scene["id"] if repo == "qa" else None)
            for other in scenes:
                if repo == "custom" and not (other.get("question") == scene.get("question")
                                             and other.get("title") == scene.get("title")):
                    continue
                for c in other.get("biz_kb_qa_conditions") or []:
                    if not same_condition(c, cond):
                        continue
                    for item in content_rows(other, c, version):
                        if equivalent(item, row):
                            return {"scene_id": other["id"], "condition_id": c["id"], "content_id": item["id"]}
            return False

        return sync_feedback(self.submit(record, SYNC, body, verify))

    def process(self, op):
        action = op["action"]
        repo = op.get("repository", "all")
        if action in ("keywords", "scene-delete"):
            if repo not in ("custom", "all"):
                raise ValueError(f"{action} 仅用于自定义知识库，不能操作指定的库 {repo}。请核对知识库和场景编号")
            if not op.get("scene_id"):
                raise ValueError("编辑自定义场景需要指定 --scene-id")
            repo = "custom"
            op = dict(op, repository=repo)
        if repo not in ("qa", "custom", "all"):
            raise ValueError("repository 为 qa、custom 或 all")
        if repo == "all" and action == "add":
            repo = "custom" if op.get("question") else "qa"
        repos = list(SCOPES) if repo == "all" else [repo]
        if self.snapshot is not None and repo == "all":
            repos = available_repositories(self.snapshot)
        if action == "sync" and not op.get("target_shop_id"):
            raise ValueError("请指定 --target-shop-id，可重复")
        requested = {str(i) for i in array(op.get("content_id"))}
        found, count = set(), 0
        for scope in repos:
            try:
                scenes, version = self.read(scope, op.get("scene_id"))
                if action == "add":
                    yield self.add(scope, scenes, version, op)
                    return
                if action == "scene-delete":
                    scene = unique(scenes, "自定义场景")
                    body = {"shop_id": self.shop.id, "kb_qa_id": scene["id"]}
                    record = dict(shop_id=self.shop.id, scene_id=scene["id"], repository=scope, operation=op,
                                  question=scene.get("question"), title=scene.get("title"),
                                  conditions=len(scene.get("biz_kb_qa_conditions") or []))
                    yield self.submit(record, DELETE_SCENE, body, lambda: not self.read(scope, scene["id"])[0])
                    return
                if action == "keywords":
                    yield self.keywords(unique(scenes, "自定义场景"), op)
                    return
                for scene in scenes:
                    for cond in scene.get("biz_kb_qa_conditions") or []:
                        if op.get("condition_id") and str(cond["id"]) != str(op["condition_id"]):
                            continue
                        original = content_rows(scene, cond, version)
                        selected = [row for row in original if matches(row, op)]
                        if not selected:
                            continue
                        found.update(str(row.get("id")) for row in selected)
                        count += len(selected)
                        if action == "review":
                            self.reviewed += sum(enabled(row.get("enabled", True)) for row in selected)
                            for issue, group in review_rows(original):
                                if not any(matches(r, op) for r in group):
                                    continue
                                yield dict(status="review", issue=issue, shop_id=self.shop.id,
                                           repository=scope, scene_id=scene["id"], condition_id=cond["id"],
                                           title=scene.get("title"), question=scene.get("question"),
                                           condition=condition_fields(cond), content_ids=[r.get("id") for r in group],
                                           items=group)
                        elif action == "list":
                            for row in selected:
                                yield dict(status="matched", shop_id=self.shop.id, repository=scope,
                                           scene_id=scene["id"], title=scene.get("title"),
                                           question=scene.get("question"), reg_ex=scene.get("reg_ex"),
                                           condition_id=cond["id"], condition=condition_fields(cond),
                                           content_id=row.get("id"), item=row)
                        elif action == "sync":
                            for row in selected:
                                for target in dict.fromkeys(array(op["target_shop_id"])):
                                    try:
                                        yield self.sync(scope, scene, cond, row, op, int(target))
                                    except ERRORS as exc:
                                        yield dict(status="error", target_shop_id=target, content_id=row["id"],
                                                   message=str(exc))
                        else:
                            yield from self.update(scope, scene, cond, original, op)
            except ERRORS as exc:
                yield dict(status="error", repository=scope, shop_id=self.shop.id, message=str(exc))
        if requested - found:
            yield dict(status="error", message="未找到部分知识编号或当前筛选条件不匹配",
                       missing=sorted(requested - found))
        elif count == 0 and action not in ("list", "review", "add", "keywords", "scene-delete"):
            yield dict(status="error", message="没有符合所选条件的知识")


def sync_feedback(record):
    """A successful HTTP response may report a skipped operation for the destination."""
    reply = record.get("reply")
    if not isinstance(reply, dict):
        return record
    for entry in reply.get("results") or []:
        if not isinstance(entry, dict) or str(entry.get("shop_id")) != str(record["target_shop_id"]):
            continue
        status = entry.get("status")
        record["service_status"] = status
        if status in ("skipped", "failed", "needs_review"):
            if record["status"] != "service_preview":
                record["status"] = "unchanged" if status == "skipped" and record.get("verified") else "error"
            record["message"] = entry.get("message") or entry.get("reason_code") or status
            if entry.get("reason_code") == "missing_condition_confirmation_required":
                record["message"] += "。如需补建目标条件，可加 --confirm-missing-condition"
        break
    return record


def summary(rows):
    counts = Counter(r["status"] for r in rows)
    failures = counts["unverified"] + counts["error"]
    status = "ok" if not failures else ("error" if failures == len(rows) else "partial")
    return {"status": status, "summary": dict(counts), "results": rows,
            "operations": [r["operation"] for r in rows if r.get("operation") and r["status"] == "planned"]}
