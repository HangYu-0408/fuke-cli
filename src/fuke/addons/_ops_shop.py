"""Industry, ERP account lookup and template-shop synchronization."""
from urllib.parse import quote

from ._ops_api import rows


MODULES = {
    1: "问答知识库", 2: "关键词/自定义知识库", 4: "进店欢迎语", 5: "违禁词", 6: "场景解决方案",
    7: "自动回复设置", 8: "全局通用设置", 9: "跟单结束语", 10: "时效管理", 11: "变量管理",
    12: "行业包", 13: "自定义Agent", 14: "表格知识", 15: "尺码表", 16: "商品分类",
    17: "智能跟单", 18: "客户端设置", 19: "风控策略-回复拦截",
}


def modules(text):
    aliases = {"问答": 1, "关键词": 2, "关键词知识库": 2, "自定义知识库": 2, "欢迎语": 4,
               "违禁词管理": 5, "无人值守配置": 7, "无人值守": 7, "全局设置": 8,
               "时效": 10, "变量": 11, "表格": 14, "agent": 13, "回复拦截": 19}
    aliases.update({name.casefold(): number for number, name in MODULES.items()})
    result = []
    for value in text.replace("，", ",").split(","):
        name = value.strip().casefold()
        if not name:
            continue
        number = int(name) if name.isdecimal() else aliases.get(name)
        if number is None:
            raise ValueError(f"未识别的模块 {name}，可用 ops sync-modules 查询或直接指定服务编号。")
        if number not in result:
            result.append(number)
    if not result:
        raise ValueError("--modules 需要至少一个模块。")
    return result


def write(service, path, body):
    if service.args.preview:
        return {"status": "preview", "path": path, "body": body, "sent": False}
    return {"status": "submitted", "data": service.call("POST", path, body=body)}


def sync_result(result):
    """Different versions return task IDs, shop totals or per-module outcomes."""
    data = result.get("data")
    if not isinstance(data, dict):
        return result
    details = [m for row in data.get("shop_results") or [] for m in row.get("module_results") or []]
    issues = [m for m in details if m.get("status") in ("failed", "skipped") or m.get("prohibited_reasons")]
    if issues:
        result["issues"] = issues
    success = int(data.get("success_count") or 0)
    failed = int(data.get("failed_count") or 0)
    if failed or any(m.get("status") == "failed" for m in issues):
        result["status"] = "partial" if success or any(m.get("status") == "success" for m in details) else "failed"
    elif issues or data.get("skipped_count") and int(data["skipped_count"]):
        result["status"] = "partial"
    elif success and success == int(data.get("total") or success):
        result["status"] = "done"
    elif data.get("total") is not None:
        result["status"] = "unverified"
    return result


def industry(service, sid):
    a = service.args
    path = "/kb/getShopKBQaIndustryList"
    base = {"shop_id": sid}
    if a.action == "industries":
        data = service.call("POST", path, body={**base, **a.params})
        items = rows(data)
        return {"status": "ok", "count": len(items), "items": items}
    wanted = a.action == "subscribe"
    action = "/kb/subscribeIndustry" if wanted else "/kb/unsubscribeIndustry"
    result = write(service, action, {**a.params, **base, "industry_id": a.industry_id})
    if not a.preview:
        from ..knowledge.common import ExportError
        try:
            after = rows(service.call("POST", path, body=base))
            matched = [r for r in after if str(r.get("industry_id")) == str(a.industry_id)]
            result["status"] = "unverified"
            if len(matched) == 1 and "is_selected" in matched[0]:
                result["industry"] = matched[0]
                actual = str(matched[0]["is_selected"]).lower()
                if actual in (("1", "true") if wanted else ("0", "false")):
                    result["status"] = "verified"
        except (ExportError, TypeError, ValueError) as exc:
            result.update(status="unverified", error=str(exc))
    return result


def run(service):
    a = service.args
    if a.action == "erp-accounts":
        data = service.call("GET", "/erp/accounts", query={"user_id": service.uid})
        return {"status": "ok", "data": data}
    if a.action == "sync-resolve" or a.action == "sync" and a.code:
        src = service.call("GET", "/shop/getShopByShopCode/" + quote(a.code, safe=""))
        if a.action == "sync-resolve":
            return {"status": "ok", "source": src}
        if not isinstance(src, dict) or not (src.get("ID") or src.get("id")):
            raise ValueError("模板码未解析出有效的源店铺。")
        source_id = int(src.get("ID") or src.get("id"))
    elif a.action == "sync":
        source_id = a.source_shop_id
    sid = a.shop_id if a.preview and a.shop_id is not None else service.shop.id
    if a.action in ("industries", "subscribe", "unsubscribe"):
        return industry(service, sid)
    if a.action == "scenarios":
        result = service.call("POST", "/kb/getShopKBCategoryList",
                              body={"industry_system_type": a.system_type, **a.params, "shop_id": sid})
        return {"status": "ok", "items": rows(result)}
    if a.action == "match":
        result = service.call("POST", f"/qa/question/{sid}", body={"questions": a.question})
        return {"status": "ok", "data": result}
    if a.action == "conflicts":
        result = service.call("GET", f"/kb/getContentMatchNum/{sid}")
        total = result.get("total") if isinstance(result, dict) else result
        return {"status": "ok", "total": total, "has_existing": int(total) > 0}
    if a.action == "configured":
        return write(service, "/shop/updateIsConfiguredKB", {"shop_id": sid, "is_configured_kb": bool(a.configured)})
    if a.action == "sync-code":
        return write(service, "/shop/generateShopCode", {"shop_id": sid})
    if a.action == "sync":
        body = {"shop_id": source_id, "sync_shop_ids": [sid], "sync_modules": modules(a.modules),
                "sync_timeliness": a.timeliness, "replace": a.replace}
        return sync_result(write(service, "/shop/syncShopData", body))
    raise ValueError("请选择运营操作。")
