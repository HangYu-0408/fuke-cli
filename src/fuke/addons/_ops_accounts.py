"""Customer service details and per-shop authorization/administration."""
from __future__ import annotations

from datetime import datetime

from ..accounts import configuration_fields
from ..knowledge.common import ExportError, normalize_name
from ..knowledge.fuke_client import SHANGHAI
from ._ops_api import batch_result, platform, rows


def shop_id(shop):
    return shop.get("shop_id") or shop.get("ID") or shop.get("id")


def match(shop, args):
    return ((not args.shop_id or str(args.shop_id) == str(shop_id(shop)))
            and (not args.shop or normalize_name(args.shop) == normalize_name(
                shop.get("shop_name") or shop.get("name") or ""))
            and (not args.platform or platform(args.platform) == platform(
                shop.get("platform_type") or shop.get("platform"))))


def detail(service):
    data = service.management("GET", f"/backend/customer-management/get-detail/{service.uid}",
                              query={"page": 1, "page_size": 10})
    if not isinstance(data, dict) or str(data.get("user_id", service.uid)) != str(service.uid):
        raise ExportError("客户资料不完整或与目标主账号不一致。")
    return configuration_fields(data)


def managed_shops(service):
    """The detail form has a separate paged shop list in the current manager."""
    a = service.args
    page, all_rows, seen = 1, [], set()
    while True:
        query = {"page": page, "page_size": getattr(a, "page_size", 20),
                 "keyword": getattr(a, "keyword", None) or a.shop, "platform": platform(a.platform) or None,
                 **getattr(a, "params", {})}
        query["page"] = page
        try:
            data = service.management("GET", f"/customer-management/get-detail/{service.uid}/shops", query=query)
            part = rows(data)
            total = int(data.get("total", len(part))) if isinstance(data, dict) else len(part)
        except (ValueError, TypeError, ExportError) as exc:
            if not all_rows:
                raise
            return all_rows, total, str(exc)
        old = len(all_rows)
        for item in part:
            sid = shop_id(item)
            if sid and sid not in seen:
                all_rows.append(item)
                seen.add(sid)
        if len(all_rows) >= total:
            return all_rows, total, None
        if old == len(all_rows):
            return all_rows, total, "未获取完整店铺列表。"
        page += 1


def listing(service):
    args = service.args
    if service.ctx.role == "admin" and not getattr(args, "customer_view", False):
        all_rows, total, warning = managed_shops(service)
    else:
        midnight = datetime.now(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0)
        end = int(midnight.timestamp()) - 1
        start = end - 86399
        data = service.call("GET", f"/shop/listByUidAndType/{service.uid}",
                            query={"c_type": args.c_type, "start_time": start, "end_time": end,
                                   "key_word": args.keyword, "skip_query_range": 1, "with_query_range": 0,
                                   **args.params})
        all_rows = rows(data)
        total = int(data.get("total", len(all_rows))) if isinstance(data, dict) else len(all_rows)
        warning = "服务返回的店铺少于总数，明细不完整。" if total > len(all_rows) else None
    items = [configuration_fields(s) for s in all_rows if match(s, args)]
    if args.action == "authorizations":
        for item in items:
            try:
                sid = int(shop_id(item))
                auth = service.call("GET", f"/shop/getShopToken/{sid}")
                if not isinstance(auth, dict):
                    raise ValueError("授权接口未返回详情。")
                code = str(auth.get("status"))
                item.update(authorization_status=auth.get("status"),
                            authorization_label={"1": "已授权", "2": "未授权", "3": "授权已过期"}.get(code, "未知"),
                            expire_date=auth.get("expire_date"), platform_shop_name=auth.get("platform_shop_name"))
            except (ValueError, TypeError, ExportError) as exc:
                item["error"] = str(exc)
    result = batch_result(items)
    result.update(customer_id=service.uid, total=total)
    if warning:
        result.update(status="partial", warning=warning)
    return result


def set_shop_state(service):
    args = service.args
    found, _, warning = managed_shops(service)
    if warning:
        raise ValueError(warning)
    matches = [s for s in found if match(s, args)]
    if not (args.shop_id or args.shop) or len(matches) != 1:
        raise ValueError("请用编号或店名和平台定位一家店。批量修改可用 ops batch。")
    target = matches[0]
    sid = shop_id(target)
    result = {"customer_id": service.uid, "action": args.action, "shop_id": sid,
              "before": target.get("enable"), "after": args.enable}
    if str(result["before"]) == str(args.enable):
        return {**result, "status": "unchanged"}
    path = "/customer-management/updateShopEnable"
    if args.preview:
        return {**result, "status": "preview", "path": path, "sent": False}
    try:
        service.management("POST", path, body={"shop_id": sid, "enable": args.enable})
    except ExportError as exc:
        result["request_note"] = str(exc)
    try:
        found, _, warning = managed_shops(service)
        after = [s for s in found if str(shop_id(s)) == str(sid)]
        ok = not warning and len(after) == 1 and str(after[0].get("enable")) == str(args.enable)
        result["status"] = "verified" if ok else "unverified"
        if warning:
            result["error"] = warning
    except (ExportError, ValueError, TypeError) as exc:
        result.update(status="unverified", error=str(exc))
    return result
