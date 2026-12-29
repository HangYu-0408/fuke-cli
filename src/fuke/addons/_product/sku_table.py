"""将商品目录或独立表格中的原生规格转换成逐卡片补丁。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .._agent_table import load_table


def key(text):
    return re.sub(r"[\s_-]+", "", str(text)).casefold()


# The catalog's 福客编号 may be a card's own id. 福客商品编号 identifies the parent.
PRODUCT = {
    "id": ("goods_id", "福客商品编号", "福客商品ID", "商品内部编号", "commodity_id"),
    "c_id": ("c_id", "平台商品编号", "平台商品ID", "SPU ID", "SPU编号", "商品编号", "商品ID", "SPU"),
    "link": ("商品链接", "link"),
}
CARD = {
    "sku_id": ("sku_id", "平台规格编号", "平台规格ID", "规格编号", "规格ID", "SKU编号", "SKU编码", "SKU"),
    "sku_name": ("sku_name", "规格名称", "规格名", "SKU名称"),
    "content": ("content", "内容", "卡片内容", "规格内容", "规格卡片内容", "SKU内容"),
    "scenes": ("scenes", "触发场景", "触发条件", "规格场景"),
    "sku_img": ("sku_img", "规格图片", "SKU图片"),
}
ASSOCIATIONS = {key(v) for v in ("尺码表可关联规格", "可关联规格", "关联规格", "relation_skus", "relation_sku")}


def columns(header, cells):
    """Reassemble the numbered continuation columns written by catalog download."""
    values, tails = {}, []
    for name, value in zip(header, cells):
        if not name or value == "":
            continue
        match = re.fullmatch(r"(.+)（续(\d+)）", name)
        if match:
            tails.append((int(match[2]), key(match[1]), value))
        else:
            values[key(name)] = value
    for _, name, value in sorted(tails):
        values[name] = values.get(name, "") + value
    return values


def pick(row, *aliases):
    return next((row[key(name)] for name in aliases if row.get(key(name)) not in ("", None)), None)


def select(row, fields):
    return {field: val for field, aliases in fields.items() if (val := pick(row, *aliases)) is not None}


def parse_card(row):
    card = select(row, CARD)
    for field in ("sku_id", "sku_name"):
        if field in card:
            card[field] = str(card[field]).strip()
    scenes = card.get("scenes")
    if isinstance(scenes, str) and scenes.strip().startswith("["):
        try:
            parsed = json.loads(scenes)
        except ValueError:
            pass  # A bracketed scene name can also be ordinary text.
        else:
            if isinstance(parsed, list):
                card["scenes"] = parsed
    return card


def read_table(path, args):
    path = Path(path).expanduser()
    sheet = args.sheet
    if not sheet and path.suffix.lower() == ".xlsx":
        from .._author_io import sheet_names
        if "规格明细" in sheet_names(path):
            sheet = "规格明细"
    table = load_table(path, sheet=sheet)
    header = [c["header_name"] for c in table["headers"]]
    ops, errors = [], []
    warnings = [{"message": msg} for msg in table["issues"]]
    ignored = 0
    for number, cells in enumerate(table["rows"], 2):
        row = columns(header, cells)
        origin = pick(row, "规格来源", "origin")
        if key(origin) in ASSOCIATIONS:
            ignored += 1
            continue
        product = select(row, PRODUCT)
        if "id" not in product and not origin and "c_id" not in product:
            internal = pick(row, "id", "福客编号")
            if internal:
                product["id"] = internal
        product = {k: str(v).strip() for k, v in product.items()}
        packed = pick(row, "sku_list", "规格卡片")
        relations = pick(row, "relation_skus", "可关联规格")
        if relations is not None and (packed is not None or not select(row, CARD)):
            try:
                linked = json.loads(relations)
            except ValueError:
                linked = None
            ignored += len(linked) if isinstance(linked, list) else 1
            if packed is None:
                continue
        try:
            if packed is not None:
                cards = json.loads(packed)
                if not isinstance(cards, list):
                    raise ValueError("规格卡片列请提供 JSON 数组")
            else:
                cards = [row]
        except ValueError as exc:
            errors.append({"row": number, "error": f"表格第 {number} 行，{exc}"})
            continue
        for item in cards:
            if not isinstance(item, dict):
                errors.append({"row": number, "error": f"表格第 {number} 行，规格卡片格式无法识别"})
                continue
            fields = {key(k): v for k, v in item.items()}
            card = parse_card(fields)
            if not (card.get("sku_id") or card.get("sku_name") or args.sku_id or args.sku_name):
                errors.append({"row": number, "error": f"表格第 {number} 行，缺少规格编号或规格名称"})
                continue
            if not product and not (args.id or args.c_id or args.link):
                errors.append({"row": number, "error": f"表格第 {number} 行，缺少商品编号或商品链接"})
                continue
            if args.action == "apply" and (action := pick(fields, "op", "操作")):
                card["op"] = action
            ops.append({**product, **card, "source": {"row": number}})
    if not ops and not errors and not ignored and not any(key(k) in ("规格卡片", "skulist") for k in header):
        warnings.append({"message": "所选表没有可读取的原生规格卡片。"})
    return ops, {"sheet": table.get("sheet"), "input_rows": len(table["rows"]),
                 "native_cards": len(ops), "skipped_relations": ignored}, errors, warnings
