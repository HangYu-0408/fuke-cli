"""Look up commodity knowledge and directly linked answers. Save QA trigger arrays."""
from __future__ import annotations

from collections import Counter, defaultdict
import json

from ._kb_content import base_condition, condition_fields, content_rows
from ._kb_engine import ERRORS, UPDATE, Library
from ._ops_api import batch_result, rows
from ._ops_files import read
from ._ops_shop import write


def _product_items(data):
    # The original endpoint can return a single record, an array, or null.
    if data is None or data == {}:
        return []
    if isinstance(data, dict):
        if "knowledge_list" in data:
            data = data["knowledge_list"] or []
        elif not any(k in data for k in ("list", "records", "rows", "items")):
            return [data]
    return rows(data)


def _linked_answers(service, repo, wanted):
    # Read the selected library once for the whole input, then match product IDs.
    # Category IDs and shop-wide rules may share numbers with unrelated products.
    library = Library(service.shop, client=service.client, concurrency=service.args.read_concurrency)
    scenes, version = library.read(repo)
    for scene in scenes:
        for condition in scene.get("biz_kb_qa_conditions") or []:
            if str(condition.get("merchant_relation_type")) != "1":
                continue
            for key in dict.fromkeys(map(str, condition.get("relation_ids") or [])):
                if key not in wanted:
                    continue
                for answer in content_rows(scene, condition, version):
                    yield dict(repository=repo, shop_id=service.shop.id, commodity_id=wanted[key],
                               scene_id=scene["id"], question=scene.get("question"), title=scene.get("title"),
                               condition_id=condition["id"], condition=condition_fields(condition),
                               content_id=answer["id"], content=answer.get("content"), item=answer)


def product_knowledge(service):
    args = service.args
    wanted = {str(i): i for i in args.commodity_id}
    repos = ["product", "qa", "custom"] if args.repository == "all" else [args.repository]
    if args.preview:
        return dict(status="preview", sent=False, commodity_ids=list(wanted.values()),
                    repositories=repos, shop_id=args.shop_id, shop=args.shop)
    items, issues = [], []
    if "product" in repos:
        for cid in wanted.values():
            try:
                data = service.call("GET", f"/commodity/knowledge/list/{cid}")
                for row in _product_items(data):
                    if not isinstance(row, dict):
                        raise ValueError("无法识别商品知识记录。")
                    if str(row.get("commodity_id", cid)) != str(cid):
                        raise ValueError("商品知识返回了不同的商品编号。")
                    items.append(dict(row, repository="product", commodity_id=cid))
            except ERRORS as exc:
                issues.append(dict(repository="product", commodity_id=cid, error=str(exc)))
    for repo in repos:
        if repo != "product":
            try:
                items.extend(_linked_answers(service, repo, wanted))
            except ERRORS as exc:
                issue = dict(repository=repo, error=str(exc))
                if hasattr(exc, "candidates"):
                    issue["candidates"] = exc.candidates
                issues.append(issue)
    counts = Counter(item["commodity_id"] for item in items)
    summary = []
    for cid in wanted.values():
        incomplete = any(issue.get("commodity_id", cid) == cid for issue in issues)
        summary.append(dict(commodity_id=cid, count=counts[cid], status="partial" if incomplete else "ok",
                            has_knowledge=True if counts[cid] else None if incomplete else False))
    result = dict(status="partial" if issues else "ok", items=items, count=len(items), issues=issues,
                  summary=summary)
    if len(summary) == 1:
        result.update(summary[0])
    return result


def _types(raw):
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        raw = json.loads(raw) if raw.startswith("[") else raw.replace("，", ",").split(",")
    return sorted({int(str(value).strip()) for value in raw})


def _modes(condition, contents):
    return {"auto_send_type": _types(condition.get("auto_send_type")),
            "contents": {str(r["id"]): _types(r.get("auto_send_types")) for r in contents}}


def _find_conditions(library, repo, wanted, scene_id=None):
    scenes, version = library.read(repo, scene_id)
    for scene in scenes:
        for cond in scene.get("biz_kb_qa_conditions") or []:
            if int(cond["id"]) in wanted:
                yield scene["id"], cond, content_rows(scene, cond, version)


def _auto_send(service):
    args = service.args
    target = _types(args.auto_send_types)
    wanted = dict.fromkeys(args.condition_id)
    library = Library(service.shop, client=service.client, ctx=service.ctx, concurrency=args.read_concurrency)
    matches, issues, entries = defaultdict(list), [], []
    for repo in (["qa", "custom"] if args.repository == "all" else [args.repository]):
        try:
            for scene_id, cond, contents in _find_conditions(library, repo, wanted):
                matches[int(cond["id"])].append((repo, scene_id, cond, contents))
        except ERRORS as exc:
            issues.append({"repository": repo, "error": str(exc)})
    for cid in wanted:
        result = dict(condition_id=cid, shop_id=service.shop.id, sent=False)
        entries.append(result)
        if not matches[cid]:
            result.update(status="unverified" if issues else "not_found",
                          error="查询未完成，未找到条件。" if issues else "所选库中未找到条件。")
            continue
        if len(matches[cid]) > 1:
            result.update(status="ambiguous", error="同一编号匹配多个条件，可用 --repository 选库。")
            continue
        repo, scene_id, cond, contents = matches[cid][0]
        result.update(repository=repo, scene_id=scene_id)
        try:
            before = _modes(cond, contents)
            result.update(before=before)
            if target is None:
                result.update(status="ok")
                continue
            expected = dict(auto_send_type=target, contents={key: target for key in before["contents"]})
            result.update(target=target)
            if before == expected:
                result.update(status="unchanged")
                continue
            body = dict(base_condition(), **condition_fields(cond))
            body.update(condition_id=cond["id"], kb_qa_id=scene_id, shop_id=service.shop.id, auto_send_type=target,
                        biz_kb_qa_contents=[dict(r, content_id=r["id"], auto_send_types=target) for r in contents])
            if args.preview:
                result.update(status="preview", path=UPDATE, body=body)
                continue
            result.update(status="unverified", sent=True)
            try:
                result["reply"] = service.call("POST", UPDATE, body=body)
            except ERRORS as exc:
                result["write_error"] = str(exc)
            current = list(_find_conditions(library, repo, {cid}, scene_id))
            if len(current) == 1:
                result["after"] = _modes(current[0][1], current[0][2])
            if result.get("after") == expected:
                result.update(status="verified")
            else:
                result["error"] = "回读未确认条件及全部原知识条目的自动发送方式。"
        except ERRORS as exc:
            result.update(status="unverified" if result["sent"] else "failed", error=str(exc))
    summary = batch_result(entries)
    if issues:
        summary.update(status="partial", read_errors=issues)
    return summary


def qa_triggers(service):
    args = service.args
    if args.condition_id:
        return _auto_send(service)
    if args.auto_send_types is not None:
        raise ValueError("设置自动发送方式请用 --condition-id 选择知识条件。")
    source = json.loads(args.data) if args.data is not None else read(args.input)
    if isinstance(source, dict):
        if args.shop_id is None and not args.shop and source.get("shop"):
            args.shop = source["shop"]
            args.platform = args.platform or source.get("platform")
        source = source.get("body", source)
        if isinstance(source, dict) and "data" in source:
            if args.shop_id is None and not args.shop and source.get("shop_id") is not None:
                args.shop_id = int(source["shop_id"])
            source = source["data"]
    if not isinstance(source, list):
        raise ValueError("请提供福客触发配置的 JSON 数组，或带 data 数组的请求体。")
    shop_id = args.shop_id if args.preview else service.shop.id
    result = write(service, "/kb/batchSaveQATrigger", {"shop_id": shop_id, "data": source})
    result.update(shop_id=shop_id, count=len(source))
    if args.preview and args.shop:
        result.update(shop=args.shop, platform=args.platform)
    ack = result.get("data")
    if isinstance(ack, dict):
        if str(ack.get("shop_id", shop_id)) != str(shop_id):
            result.update(status="unverified", error="触发配置回执中的店铺编号与目标店铺不一致。")
        elif ack.get("failed_count") and str(ack["failed_count"]) != "0":
            result["status"] = "failed" if str(ack["failed_count"]) == str(len(source)) else "partial"
        elif ack.get("success") is False or ack.get("status") in ("failed", "partial"):
            result["status"] = "partial" if ack.get("status") == "partial" else "failed"
    return result
