"""尺码表及商品关联。批量回执以 success_ids、failed_items 逐项核算。"""
from __future__ import annotations

import json

from ..knowledge.common import ExportError, without_secrets
from ._catalog_service import FAILURES, Shop, Uncertain, connect
from ._goods_init_cli import load


def detail(shop, ident):
    data = shop.read(f"/sizeChart/detail/{int(ident)}")
    if not isinstance(data, dict) or str(data.get("id")) != str(ident):
        raise ExportError("返回的尺码表详情编号不匹配")
    return data


def scene(row):
    config = row.get("scene_config") or {}
    return {"scene_config_id": row.get("scene_config_id") or config.get("id") or row.get("id"),
            "knowledge": row.get("knowledge") or "", "auto_send": row.get("auto_send", 2)}


def options(shop, path, params):
    data = shop.read(path, dict(params, shop_id=shop.id))
    if not isinstance(data, dict) or "list" not in data:
        raise ExportError("未返回选项列表")
    return data["list"] or []


def edit(shop, args):
    patch = without_secrets(load(args.input)) if args.input else {}
    if not isinstance(patch, dict):
        raise ExportError("尺码表内容需要一个 JSON 对象")
    if "records" in patch:
        if len(patch["records"]) != 1:
            raise ExportError("请指定本次编辑的一份尺码表")
        patch = patch["records"][0]
    editing = args.action == "update"
    ident = getattr(args, "id", None) or patch.get("id")
    if editing and ident is None:
        raise ExportError("修改需要尺码表编号 --id 或文件中的 id")
    old = detail(shop, ident) if editing else {}
    row = {**old, **patch, **args.params}
    for key in ("name", "content", "enabled", "critical_strategy", "goods_ids", "relation_sku_ids"):
        if getattr(args, key) is not None:
            row[key] = getattr(args, key)
    if args.table_data is not None:
        row["table_data"] = args.table_data
    if not row.get("name"):
        raise ExportError("缺少尺码表名称，可用 --name 指定")
    text = (args.text or row.get("is_table") is False or row.get("source_type") == "LEGACY_TEXT"
            or ("content" in row and "table_data" not in row))
    body = dict(args.params, shop_id=shop.id, name=row["name"], goods_ids=row.get("goods_ids") or [])
    if text:
        if "content" not in row:
            raise ExportError("文字尺码表需要 content 或 --content")
        body.update(content=row["content"], source_type="LEGACY_TEXT", is_table=False)
    else:
        table = row.get("table_data")
        if table is None and "items" in row:
            table = {"items": row["items"]}
        if isinstance(table, list):
            table = {"items": table}
        if isinstance(table, dict):
            table = json.dumps({"version": 2, **table}, ensure_ascii=False)
        if not table:
            raise ExportError("表格式尺码表需要 table_data 或 --table-data")
        body.update(table_data=table, relation_sku_ids=row.get("relation_sku_ids") or [],
                    enabled=row.get("enabled", 1), critical_strategy=row.get("critical_strategy") or "LARGER")
    scenes = row.get("special_scenes")
    if scenes is None and not editing:
        scenes = options(shop, "/sizeChartScene/list", {})
    body["special_scenes"] = [scene(item) for item in scenes or []]
    if editing:
        body["id"] = int(ident)
    path = "/sizeChart/" + ("text/" if text else "") + args.action
    data = shop.client.write("PUT" if editing else "POST", path, body)
    return {"action": args.action, "id": body.get("id") or (data.get("id") if isinstance(data, dict) else None),
            "name": body["name"], "result": data}


def issue(result, exc, **keys):
    result["errors"].append({**keys, "error": str(exc),
                             "outcome": "unknown" if isinstance(exc, Uncertain) else "failed"})


def batch_result(result, shop_id, operation, ids, data):
    if not isinstance(data, dict):
        raise Uncertain("缺少批量回执")
    if str(data.get("shop_id")) != str(shop_id) or data.get("operation") != operation:
        raise Uncertain("批量回执的店铺或操作与请求不一致")
    success = data.get("success_ids")
    failures = data.get("failed_items")
    if not isinstance(success, list) or not isinstance(failures, list):
        raise Uncertain("回执未列明成功和失败编号")
    failed = {str(item["id"]): item for item in failures if isinstance(item, dict) and "id" in item}
    done = {str(ident) for ident in success}
    expected = {str(ident) for ident in ids}
    state = "all_success" if not failures else "partial_success" if success else "all_failed"
    inconsistent = (data.get("result_status", state) != state
                    or len(success) != len(done) or len(failures) != len(failed)
                    or not (done | set(failed)).issubset(expected)
                    or any(str(data.get(key, count)) != str(count) for key, count in
                           (("total_count", len(ids)), ("success_count", len(success)), ("failed_count", len(failures)))))
    for ident in ids:
        key = str(ident)
        if inconsistent:
            issue(result, Uncertain("批量回执的统计与请求编号或结果不一致"), id=ident)
        elif (key in failed) == (key in done):
            issue(result, Uncertain("回执缺少该编号或结果冲突"), id=ident)
        elif key in failed:
            item = failed[key]
            result["errors"].append({"id": ident, "outcome": "failed", "item": item,
                                     "error": item.get("message") or item.get("reason") or "服务返回失败"})
        else:
            result["records"].append({"id": ident, "action": operation})


def change_many(shop, args, result):
    ids = list(dict.fromkeys(args.id))
    delete = args.action == "delete"
    operation = "delete" if delete else ("enable" if args.enabled else "disable")
    fields = dict(args.params, shop_id=shop.id)
    if not delete:
        fields["enabled"] = args.enabled
    if len(ids) == 1 or getattr(args, "text", False):
        path = ("/sizeChart/text/delete" if getattr(args, "text", False) else
                "/sizeChart/delete" if delete else "/sizeChart/toggleEnabled")
        for ident in ids:
            try:
                data = shop.client.write("DELETE" if delete else "POST", path, dict(fields, id=ident))
                result["records"].append({"id": ident, "action": operation, "result": data})
            except FAILURES as exc:
                issue(result, exc, id=ident)
        return
    path = "/sizeChart/batchDelete" if delete else "/sizeChart/batchToggleEnabled"
    for start in range(0, len(ids), args.batch_size):
        chunk = ids[start:start + args.batch_size]
        try:
            data = shop.client.write("POST", path, dict(fields, ids=chunk))
            batch_result(result, shop.id, operation, chunk, data)
        except FAILURES as exc:
            for ident in chunk:
                issue(result, exc, id=ident)


def relate(shop, args, result):
    removing = args.action == "unbind"
    path = "/sizeChart/unbind" if removing else "/sizeChart/replace"
    for goods_id in dict.fromkeys(args.goods_id):
        body = dict(args.params, goods_id=goods_id, shop_id=shop.id)
        if removing:
            body["size_chart_id"] = args.id
        else:
            body.update(new_size_chart_id=args.id, old_size_chart_id=args.old_id)
        try:
            data = shop.client.write("POST", path, body)
            result["records"].append({**body, "result": data})
        except FAILURES as exc:
            issue(result, exc, goods_id=goods_id, id=args.id)


def charts(shop, args, result):
    query = dict(args.params)
    if args.text:
        if args.keyword:
            query["name"] = args.keyword
        path = "/sizeChart/text/list"
    else:
        if args.keyword:
            query.update(keyword=args.keyword, keyword_type=args.keyword_type)
        if args.source_type:
            query["source_type"] = args.source_type
        path = "/sizeChart/list"
    if args.action == "get":
        entries = ((None, {"id": ident}) for ident in args.id)
    else:
        entries = shop.pages(path, query, result, args.page_size)
    for _, row in entries:
        if args.details:
            try:
                row = {**row, **detail(shop, row["id"])}
            except FAILURES as exc:
                issue(result, exc, id=row["id"])
                if args.action == "get":
                    continue
        result["records"].append(row)


def auto_learn(shop, args):
    params = dict(args.params, shop_id=shop.id)
    if args.enabled is None:
        data = shop.read("/sizeChart/getAutoLearnSetting", params)
        if not isinstance(data, dict) or "auto_learn_enabled" not in data:
            raise ExportError("未返回尺码表自动学习状态")
        return data
    data = shop.client.write("PUT", "/sizeChart/updateAutoLearnSetting",
                             dict(params, auto_learn_enabled=args.enabled))
    if not isinstance(data, dict) or str(data.get("shop_id")) != str(shop.id) or (
            str(data.get("auto_learn_enabled")) != str(args.enabled)):
        raise Uncertain("服务未确认该店的自动学习设置，请用 size auto 回读")
    return data


def sizes(args):
    action = args.action
    if action == "recognize":
        # 图片识别只需要登录，不要求先选择一家店。
        _, client = connect(args)
        data = client.write("POST", "/sizeChart/picToRuler", {}, image=args.image)
        if not isinstance(data, dict) or not data.get("result"):
            raise ExportError("服务未返回识别文字")
        return {"kind": "size", "records": [data], "errors": []}
    shop = Shop(args)
    result = dict(kind="size", context=shop.context, records=[], errors=[])
    records = result["records"]
    try:
        if action in ("list", "get"):
            charts(shop, args, result)
        elif action in ("toggle", "delete"):
            change_many(shop, args, result)
        elif action in ("create", "update"):
            records.append(edit(shop, args))
        elif action == "copy":
            # 复制接口不带 shop_id，按所选店铺核对来源。
            detail(shop, args.id)
            data = shop.client.write("POST", "/sizeChart/copy", dict(args.params, id=args.id, new_name=args.name))
            records.append({"source_id": args.id, "name": args.name, "result": data})
        elif action in ("bind", "unbind", "replace"):
            relate(shop, args, result)
        elif action == "auto":
            records.append(auto_learn(shop, args))
        elif action == "scenes":
            records.extend(options(shop, "/sizeChartScene/list", args.params))
        elif action == "presets":
            records.extend(options(shop, "/sizeChartPreset/list", {"page": 1, "page_size": 0, **args.params}))
        elif action == "templates":
            params = dict(search_title="尺码表/尺码推荐", search_content="", regex_content="", category_id=0,
                          industry_system_type=1, search_qa_ids=[])
            for _, row in shop.pages("/kb/getData", {**params, **args.params}, result, args.page_size, post=True):
                records.extend(row.get("biz_qa_template") or [])
    except FAILURES as exc:
        issue(result, exc)
    return result
