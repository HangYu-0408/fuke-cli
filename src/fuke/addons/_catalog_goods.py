"""从福客商品列表取名次，从同一商品详情取正文、开关及规格。"""
from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal, InvalidOperation

from ..knowledge.common import ExportError, without_secrets
from ..knowledge.fuke_client import SHANGHAI
from ._catalog_service import FAILURES, Shop, local_rows
from ._goods_init_cli import load

HEAT = "last_7_daily_heat"
LIST = "/commodity/getCommodityList"
FILTERS = dict(sort_type=1, status=0, size_chart_bind=0, template_bind=0, knowledge_limit_status=0,
               category_bind=0, category_id=0, category_bind_ids=[])
SINGLE, TEMPLATE, UNKNOWN = "单个商品信息", "使用标准模板", "未知"


def describe(row):
    # 编辑页根据 template_id 选择详情区的单品/标准模板。空正文、锁定、AI 开关各自独立。
    template = row.get("template_id")
    mode = UNKNOWN
    if "template_id" in row:
        mode = SINGLE if template in (0, "0", "", None) else TEMPLATE
    has_text = None
    if "info" in row or "web_info" in row:
        has_text = any(str(row.get(field) or "").strip() for field in ("info", "web_info"))
    if row.get("info_locked") is None and isinstance(row.get("extend"), dict):
        row["info_locked"] = row["extend"].get("info_locked")
    return dict(row, detail_mode=mode, detail_info_enabled=None if mode == UNKNOWN else mode == SINGLE,
                has_detail_info=has_text)


def merge_detail(row, detail):
    if not isinstance(detail, dict):
        raise ExportError("未返回商品详情")
    for field in ("id", "c_id", "shop_id"):
        if field in row and field in detail and str(row[field]) != str(detail[field]):
            raise ExportError(f"详情与列表的 {field} 不一致")
    merged = {**row, **detail}
    if HEAT in row:
        merged[HEAT] = row[HEAT]
    if detail.get("is_ai") is None and "is_ai" in row:
        merged["is_ai"] = row["is_ai"]
    if detail.get("info_locked") is None and isinstance(detail.get("extend"), dict):
        if "info_locked" in detail["extend"]:
            merged["info_locked"] = detail["extend"]["info_locked"]
    return merged


def heat_value(row):
    try:
        value = Decimal(str(row.get(HEAT)))
        if value.is_finite():
            return value
    except InvalidOperation:
        pass
    return Decimal("-Infinity")


def from_file(path, result, hot, top):
    source = without_secrets(load(path))
    meta = source if isinstance(source, dict) else {}
    result["context"] = meta.get("context", {})
    for field in ("fetched_at", "filters"):
        if field in meta:
            result[field] = meta[field]
    result["errors"].extend(meta.get("errors") or [])
    rows = []
    for i, item in enumerate(local_rows(source), 1):
        try:
            if not isinstance(item, dict):
                raise ExportError("不是商品记录")
            detail = item.get("data")
            if isinstance(detail, dict):
                item = merge_detail({**(detail.get("_list_guard") or {}),
                                     **{k: v for k, v in item.items() if k != "data"}}, detail)
            rows.append(item)
        except FAILURES as exc:
            result["errors"].append({"position": i, "error": str(exc)})
    result["source_total"] = meta.get("source_total", len(rows))
    if hot:
        if meta.get("kind") == "hot" and all("rank" in row for row in rows):
            result["ranking"].update(meta.get("ranking") or {}, reused=True)
            if top:
                return [row for row in rows if row["rank"] is None or row["rank"] <= top][:top]
        else:
            rows.sort(key=heat_value, reverse=True)
            rows = [dict(row, rank=i if heat_value(row).is_finite() else None)
                    for i, row in enumerate(rows, 1)]
            result["ranking"].update(source="本地文件按近7日咨询热度降序，同值保留文件顺序")
    return rows[:top or None]


def online(args, result, hot, top):
    shop = Shop(args)
    filters = {**FILTERS, "search_name": args.search, **args.params}
    if args.status is not None:
        filters["status"] = args.status
    if hot:
        filters["sort_type"] = 2
        result["ranking"].update(source=LIST, sort_type=2)
    result.update(context=shop.context, filters=filters,
                  fetched_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"))
    items = []
    for pos, row in shop.pages(LIST, filters, result, args.page_size, post=True, top=top):
        if hot:
            row["rank"] = pos
        if selected(args, row):
            items.append(row)

    def fetch(row):
        errors = []
        if not args.list_only:
            try:
                data = shop.read(f"/commodity/getCommodityById/{int(row['id'])}")
                if not isinstance(data, dict) or data.get("id") is None:
                    raise ExportError("商品详情缺少编号")
                row = merge_detail(row, data)
                row["detail_read"] = True
            except FAILURES as exc:
                errors.append({"id": row["id"], "error": "读取详情失败，" + str(exc)})
                row["detail_read"] = False
        if args.skus:
            try:
                if not row.get("c_id"):
                    raise ExportError("缺少平台商品编号")
                data = shop.read("/commodity/getCommoditySkus",
                                 dict(shop_id=shop.id, cid=row["c_id"], page=0, page_size=0))
                if not isinstance(data, dict) or "list" not in data:
                    raise ExportError("未返回关联规格列表")
                row["relation_skus"] = data["list"] or []
            except FAILURES as exc:
                errors.append({"id": row["id"], "error": "读取关联规格失败，" + str(exc)})
        return row, errors

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for row, errors in pool.map(fetch, items):
            result["errors"].extend(errors)
            yield row


def selected(args, row):
    return ((not args.goods_id and not args.c_id) or str(row.get("id")) in args.goods_id
            or str(row.get("c_id")) in args.c_id)


def goods(args):
    hot = args.action == "hot"
    top = args.top if hot else None
    result = {"kind": args.action, "records": [], "errors": []}
    if hot:
        result["ranking"] = {"metric": HEAT, "period": "近7日咨询热度"}
        result["top"] = top or None
    rows = from_file(args.input, result, hot, top) if args.input else online(args, result, hot, top)
    for item in rows:
        if not selected(args, item):
            continue
        row = describe(item)
        if args.keyword and not any(word.casefold() in json.dumps(row, ensure_ascii=False).casefold()
                                    for word in args.keyword):
            continue
        if args.mode and args.mode != row["detail_mode"]:
            continue
        result["records"].append(row)
    rows = result["records"]
    matched = {str(r.get("id")) for r in rows}
    platforms = {str(r.get("c_id")) for r in rows}
    for key, missing in (("id", args.goods_id - matched), ("c_id", args.c_id - platforms)):
        for value in sorted(missing):
            result["errors"].append({key: value, "error": "本次筛选范围内未找到该商品"})
    result["summary"] = {"modes": dict(Counter(r["detail_mode"] for r in rows)),
                         "sku_count": sum(len(r["sku_list"]) for r in rows if isinstance(r.get("sku_list"), list))}
    if hot:
        result["summary"]["missing_heat"] = sum(not heat_value(row).is_finite() for row in rows)
    return result
