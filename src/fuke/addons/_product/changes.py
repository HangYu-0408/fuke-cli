"""批量商品变更、旧计划复用和独立回读。"""
from threading import BoundedSemaphore

from .._goods_catalog import Catalog, fingerprint
from .._goods_media import MARKER
from .._goods_plan import plan
from .batch import batch, mutate
from .fields import SWITCHES, differences, targets, payload, value
from .shop import FAILURES, context_matches, parallel


def catalog_for(shop):
    snapshot = shop.goods()
    catalog = Catalog(snapshot)
    catalog.errors.extend(snapshot["errors"])
    return catalog


def build_plan(shop, media, indexes, catalog=None):
    if shop is None:
        return plan(media, indexes, catalog)
    catalog = catalog or catalog_for(shop)
    # Resolve each distinct link once, then fetch only the matched details.
    values = dict.fromkeys(row[key] for row in media["operations"] for key in ("link", "c_id")
                           if isinstance(row.get(key), str) and row[key])
    if len(values) > 1:
        def resolve(value):
            try:
                shop.parse_identity(value)
            except FAILURES:
                pass  # The individual plan entry reports the resolution error.
        list(parallel(resolve, values, shop.workers))

    required = {}
    for op in media["operations"]:
        if op.get("op") == "delete_all":
            required = {row["id"]: row for row, _, _ in catalog.rows if row.get("id")}
            break
        if not op.get("id") and not any(op.get(k) in shop.parsed for k in ("link", "c_id")
                                        if isinstance(op.get(k), str)):
            continue
        try:
            row = shop.lookup(op, catalog)
            required[row["id"]] = row
        except FAILURES:
            pass
    if len(required) > 1:
        def prefetch(row):
            try:
                shop.detail(row)
            except FAILURES:
                pass
        list(parallel(prefetch, required.values(), shop.workers))
    return plan(media, indexes, catalog, shop)


def write_workers(entries, explicit):
    if explicit:
        return explicit
    if any("<video" in str((e.get("after") or {}).get(k, "")).lower()
           for e in entries if e.get("action") in ("create", "update") for k in ("info", "web_info")):
        return 16
    return 64


def requested(entry):
    before = entry.get("before")
    target = targets(before or {}, entry["changes"])
    if entry["action"] == "create" and "name" in target:
        target.setdefault("alias", target["name"])
    return target


def execute_plan(shop, args, doc, catalog, verify=False):
    context_matches(shop.context, doc.get("context") or {})
    errors = list(doc.get("errors") or [])
    work = []
    for index, row in enumerate(doc["entries"]):
        if not isinstance(row, dict) or not isinstance(row.get("action"), str):
            errors.append({"index": index, "error": "这条计划缺少操作类型"})
            continue
        if row.get("action") in ("conflict", "draft"):
            errors.append({"index": row.get("index", index), "error": row.get("reason") or "尚未形成可执行目标"})
            continue
        work.append({"index": index, **row})
    deletes = BoundedSemaphore(args.delete_workers)
    writes = BoundedSemaphore(write_workers(work, args.write_workers))

    def execute(entry, result):
        action = entry["action"]
        if action not in ("create", "update", "delete", "skip", "read"):
            raise ValueError("无法识别计划动作")
        identity = {k: entry[k] for k in ("c_id", "id") if entry.get(k) is not None}
        if entry.get("link"):
            identity["c_id"] = shop.parse_identity(entry["link"])
        listed = catalog.locate(identity)[0]
        if listed is None and catalog.partial:
            raise ValueError("目录不完整，无法确认该商品是否存在")
        actual = shop.detail(listed, fresh=action != "read")["data"] if listed else None
        before = entry.get("before")
        if before and any(str(before[k]) != str(identity[k]) for k in identity if k in before):
            raise ValueError("计划中的商品身份与原详情不一致")
        if action == "read":
            if not actual:
                raise ValueError("商品不存在")
            result.update(record=actual, status="verified", snapshot_hash=fingerprint(actual))
            return
        if action == "delete" or (action == "skip" and entry["op"] == "delete"):
            if not actual:
                result["status"] = "verified" if verify else "skipped"
                return
            if verify or action == "skip":
                raise ValueError("回读时商品仍存在")
        else:
            target = requested(entry)
            if any(MARKER.search(str(v)) for v in target.values()):
                raise ValueError("存在未替换的素材标记")
            if actual and not differences(actual, target):
                if verify and before:
                    mismatch = differences(actual, target, before)
                    if mismatch:
                        result["mismatches"] = mismatch
                        raise ValueError("其他字段有变化")
                result.update(id=actual["id"], status="verified" if verify else "skipped",
                              snapshot_hash=fingerprint(actual))
                return
            if verify or action == "skip":
                result.update(record=actual, mismatches=differences(actual, target, before))
                raise ValueError("回读与计划不一致")
            if action == "create" and actual:
                raise ValueError("平台编号已存在且内容不同")
            if action == "create" and (not target.get("name") or not target.get("info")):
                raise ValueError("新建需要商品名称和正文")
        if action in ("update", "delete"):
            if not actual:
                raise ValueError("未找到计划目标")
            stamp = entry.get("before_hash") or entry.get("expected_hash")
            if stamp and fingerprint(actual) != stamp:
                raise ValueError("计划生成后商品已变化，本项未写入")
            result.update(before_hash=fingerprint(actual), id=actual["id"])
        if action == "delete":
            mutate(result, lambda: shop._data("DELETE", f"/commodity/deleteCommodity/{int(actual['id'])}"))
            result["status"] = "pending"
            return  # Reconcile all deletions against one complete shop list below.

        cid = actual["c_id"] if actual else identity["c_id"]
        item_id = actual["id"] if actual else None
        body = payload(actual, target, shop, cid)
        route = "createCommodity" if action == "create" else "updateCommodity"
        mutate(result, lambda: shop.post(route, **body))
        follow = {"merchant_code", "info_locked"}
        def settled(record):
            diff = differences(record, target, actual)
            return not diff or (action == "create" and set(diff) <= follow)
        record = shop.poll(lambda: shop.current(cid, item_id), settled)
        mismatch = differences(record, target, actual)
        if record:
            result["id"] = record["id"]
        if (action == "create" and not result.get("write_response_errors")
                and mismatch and set(mismatch) <= follow):
            # Some environments accept these fields only on an existing product.
            fix = {k: target[k] for k in mismatch}
            body = payload(record, fix, shop, cid)
            result["follow_up"] = list(fix)
            prior = record
            mutate(result, lambda: shop.post("updateCommodity", **body))
            record = shop.poll(lambda: shop.current(cid, prior["id"]),
                               lambda r: not differences(r, target, prior))
            mismatch = differences(record, target, prior)
        if not mismatch and "sku_switch" in target:
            # Some list versions keep returning the old switch state.
            record = shop.current(cid, record["id"])
            mismatch = differences(record, target, actual)
        if mismatch:
            result.update(mismatches=mismatch, record=record)
            if "sku_list" in mismatch and record is not None:
                result["sku_count_expected"] = len(target.get("sku_list") or [])
                result["sku_count_actual"] = len(record.get("sku_list") or [])
                if result["sku_count_expected"] and not result["sku_count_actual"]:
                    raise ValueError("回读未找到预期规格卡片。可查平台商品是否已同步规格，已有卡片可按 sku_id 修改。")
            raise ValueError("回读有差异 " + "、".join(mismatch))
        result["snapshot_hash"] = fingerprint(record)
        result["changed_fields"] = list(target) if not actual else [
            k for k in target if value(actual, k) != value(record, k)]
        result["switch_changes"] = {k: {"before": value(actual or {}, k), "after": value(record, k)}
                                    for k in result["changed_fields"] if k in SWITCHES}

    def limited(entry, result):
        with deletes if entry["action"] == "delete" else writes:
            execute(entry, result)

    groups = {e["action"] for e in work}
    count = ((args.delete_workers if "delete" in groups else 0)
             + (write_workers(work, args.write_workers) if groups - {"delete"} else 0))
    report = batch(shop, args, work, limited, errors=errors, warnings=doc.get("warnings", []),
                   workers=count or 1, extra={"duplicate_sources": doc.get("duplicate_sources", [])})
    deleted = [r for r in report["results"] if r.get("attempted") and r["action"] == "delete"]
    if deleted:
        ids = {str(r["id"]) for r in deleted}
        after = shop.poll(shop.goods, lambda d: not d["errors"] and
                          not any(str(row["id"]) in ids for row in d["records"]))
        remaining = {str(row["id"]) for row in after["records"]}
        report.update(remaining_total=after["total"], remaining_partial=bool(after["errors"]))
        report["errors"].extend(after["errors"])
        for r in deleted:
            if after["errors"] or str(r["id"]) in remaining:
                r.update(status="unverified", error="删除后仍存在或未读到完整目录")
                report["errors"].append({"index": r["index"], "id": r["id"], "error": r["error"]})
                report["summary"]["unverified"] += 1
            else:
                r["status"] = "verified"
                report["summary"]["verified"] += 1
        report["summary"]["errors"] = len(report["errors"])
    report["summary"]["duplicates"] = len(report["duplicate_sources"])
    return report
