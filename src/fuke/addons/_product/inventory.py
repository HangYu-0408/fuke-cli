"""商品目录筛选、近七日热度、开关和原生 SKU 盘点。"""
from collections import Counter
import json
import re

from .._goods_catalog import Catalog, canonical_ids
from .._goods_init_cli import load
from .fields import SWITCHES, sku_key, value
from .shop import FAILURES, parallel


def sku_report(record):
    cards = record.get("sku_list") or []
    counts = Counter(sku_key(c) for c in cards)
    report = []
    for i, card in enumerate(cards):
        sku = sku_key(card)
        text = " ".join(str(card.get(k) or "") for k in ("content", "web_content", "sku_name", "scenes"))
        report.append({
            "index": i, "sku_id": sku, "sku_name": card.get("sku_name"), "duplicate_id": counts[sku] > 1,
            "missing": [k for k in ("sku_id", "sku_name", "content")
                        if not (sku if k == "sku_id" else card.get(k))],
            "has_image": bool(card.get("sku_img")), "scenes": card.get("scenes"),
            "content_characters": len(card.get("content") or ""), "has_web_content": bool(card.get("web_content")),
            "sale_status_fields": [k for k in card if re.search("status|sale|shelf|enabled", k, re.I)],
            "price_fields": [k for k in card if re.search("price|amount|cost", k, re.I)],
            "price_signals": re.findall(r"[¥￥]|价格|售价|单价|\d+(?:\.\d+)?\s*元(?!素|件)", text)
        })
    return report


def inventory(shop, args, selectors):
    sku = args.command == "sku"
    switches = args.command == "switch"
    detailed = args.details or sku or switches or args.keyword or args.command == "download"
    filters = json.loads(args.filters) if args.filters else {}
    if not isinstance(filters, dict):
        raise ValueError("--filters 请提供 JSON 对象")
    if args.command == "heat":
        filters.setdefault("sort_type", 2)
    if args.category_id:
        if len(args.category_id) == 1:
            filters["category_id"] = args.category_id[0]
        else:
            filters["category_bind_ids"] = args.category_id
    if shop is None:
        local = Catalog(load(args.catalog))
        source = local.rows
        if selectors:
            source = []
            for i, op in enumerate(selectors):
                try:
                    record = local.locate(canonical_ids(op))
                    if record[0] is None:
                        raise ValueError("目录中没有该商品")
                    source.append(record)
                except FAILURES as exc:
                    local.errors.append({"index": i, "error": str(exc)})
        records = [{"data": row, "snapshot_hash": stamp} for row, stamp, _ in source
                   if not args.search or args.search in str(row.get("name", ""))]
        data = {"context": local.context, "records": records, "errors": local.errors, "summary": {},
                "partial": bool(local.partial or selectors or args.search)}
    else:
        data = shop.goods(args.search, detailed and not selectors, filters, picker=args.command == "picker")
    errors = data["errors"]
    if selectors and shop is not None:
        catalog = Catalog(data)
        def get(pair):
            i, op = pair
            try:
                row = shop.lookup(op, catalog)
                return shop.detail(row) if detailed else row, None
            except FAILURES as exc:
                return None, {"index": i, "error": str(exc)}
        found = {}
        for row, issue in parallel(get, enumerate(selectors), shop.workers):
            if issue:
                errors.append(issue)
            else:
                found[row["id"]] = row
        data.update(records=list(found.values()), partial=True)
    records = []
    for row in data["records"]:
        item = row.get("data", row)
        if args.keyword and not any(term.casefold() in json.dumps(item, ensure_ascii=False).casefold()
                                    for term in args.keyword):
            continue
        if sku and "sku_list" not in item:
            errors.append({"id": item.get("id"), "error": "没有规格详情，无法判断是否有卡片"})
        if sku or switches:
            row = {k: item[k] for k in ("id", "c_id", "name", "shop_id") if k in item} | {
                "snapshot_hash": row.get("snapshot_hash"),
                **{k: value(item, k) for k in SWITCHES}}
        if sku:
            row.update({k: item.get(k) for k in ("sku_info", "sku_web_info", "sku_list")})
            try:
                row["cards"] = sku_report(item)
            except FAILURES as exc:
                errors.append({"id": row["id"], "error": str(exc)})
        records.append(row)
    if args.command == "heat":
        def heat(row):
            try:
                return float(row.get("data", row).get("last_7_daily_heat"))
            except (ValueError, TypeError):
                return float("-inf")
        records.sort(key=heat, reverse=True)
        data["summary"]["missing_heat"] = sum(heat(r) == float("-inf") for r in records)
    if sku:
        cards = [c for r in records for c in r.get("cards", [])]
        data["summary"].update(cards=len(cards), duplicate_cards=sum(c["duplicate_id"] for c in cards),
                               incomplete_cards=sum(bool(c["missing"]) for c in cards),
                               price_signals=sum(bool(c["price_signals"]) for c in cards))
    data.update(records=records, total=len(records), partial=bool(data["partial"] or args.keyword or errors))
    data["summary"].update(total=len(records), errors=len(errors))
    return data
