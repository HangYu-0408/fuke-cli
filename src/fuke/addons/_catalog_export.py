"""本地导出。商品、规格和异常分表，长编号一律按文本写入。"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from ..knowledge.common import without_secrets
from ._catalog_service import local_rows
from ._goods_init_cli import load, save

LABELS = {
    "shop_id": "店铺编号", "shop_name": "店铺名", "platform": "平台", "rank": "热度名次",
    "last_7_daily_heat": "近7日咨询热度", "id": "福客编号", "c_id": "平台商品编号",
    "name": "名称", "alias": "简称", "alias2": "简称2", "merchant_code": "商家编码",
    "link": "商品链接", "picture_link": "商品图片", "status": "上下架状态", "category": "商品分类",
    "cat_name": "平台分类", "size_chart": "尺码表", "detail_mode": "商品详情来源",
    "detail_info_enabled": "使用单品详情页信息", "has_detail_info": "有详情正文",
    "info_locked": "信息锁定", "is_ai": "商品AI开关", "name_switch": "名称开关",
    "main_image_switch": "主图开关", "sku_switch": "规格开关", "template_id": "标准模板编号",
    "template_bind_source": "模板绑定来源", "info": "详情页正文", "web_info": "详情页展示正文",
    "detail_attributes": "详情页属性", "detail_images": "详情图", "ai_introduction": "AI商品介绍",
    "main_image_info": "主图信息", "sku_info": "规格信息", "sku_web_info": "规格展示正文",
    "sku_list": "规格卡片", "relation_skus": "可关联规格", "knowledge_list": "商品知识",
    "detail_read": "成功读取详情", "updated_at": "更新时间", "goods_id": "福客商品编号",
    "sku_id": "平台规格编号", "sku_name": "规格名称", "sku_img": "规格图片", "content": "内容",
    "scenes": "触发场景", "goods_ids": "关联商品编号", "relation_sku_ids": "关联规格编号",
    "enabled": "启用", "auto_learn_enabled": "自动学习", "source_type": "来源", "goods_count": "关联商品数",
    "table_data": "尺码表内容", "special_scenes": "特殊场景", "critical_strategy": "临界尺码策略",
    "scene_name": "场景名称", "updated_time": "更新时间", "action": "操作", "result": "回执",
    "auth_status": "授权状态码", "status_label": "授权状态", "expire_date": "到期时间",
    "platform_shop_name": "平台店名", "merchant_type": "商家类型", "error": "问题", "outcome": "处理状态",
    "position": "原序号", "page": "页码", "origin": "规格来源", "metric_source": "排名来源",
    "fetched_at": "取数时间",
}
NAMES = {"hot": "热度商品", "download": "店铺商品", "details": "详情页状态", "size": "尺码表",
         "auth-status": "店铺授权状态"}


def offline(path):
    doc = without_secrets(load(path))
    if isinstance(doc, dict) and isinstance(doc.get("records"), list):
        return {"kind": "download", "errors": [], **doc}
    return {"kind": "download", "records": local_rows(doc), "errors": []}


def cell(key, value):
    if key in ("detail_info_enabled", "has_detail_info", "detail_read"):
        return "未知" if value is None else "是" if value else "否"
    if key == "status":
        return {"1": "上架", "2": "下架"}.get(str(value), value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def table(rows, fallback):
    fields = dict.fromkeys(k for row in rows for k in row)
    keys = [k for k in LABELS if k in fields] + [k for k in fields if k not in LABELS]
    keys = keys or fallback
    yield [LABELS.get(k, k) for k in keys]
    for row in rows:
        yield [cell(k, row.get(k)) for k in keys]


def sheets(result, csv_only=False):
    context = result.get("context", {})
    base = {k: context[k] for k in ("shop_id", "shop_name", "platform") if k in context}
    if result.get("ranking"):
        base["metric_source"] = result["ranking"].get("source")
    if result.get("fetched_at"):
        base["fetched_at"] = result["fetched_at"]
    records, cards = [], []
    for item in result["records"]:
        row = {**base, **item} if isinstance(item, dict) else dict(base, result=item)
        if isinstance(row.get("data"), dict):
            row.update(row.pop("data"))
        if not csv_only:
            for key, label in (("sku_list", "商品规格卡片"), ("relation_skus", "尺码表可关联规格")):
                if isinstance(row.get(key), list):
                    for card in row.pop(key):
                        values = card if isinstance(card, dict) else {"content": card}
                        cards.append({**base, **values, "goods_id": row.get("id"), "c_id": row.get("c_id"),
                                      "name": row.get("name"), "origin": label, "rank": row.get("rank")})
        records.append(row)
    tables = {NAMES.get(result["kind"], "记录"): table(records, ["shop_id", "id", "name"])}
    if cards:
        tables["规格明细"] = table(cards, [])
    if result["errors"]:
        tables["待核对"] = table(result["errors"], ["error"])
    return tables


def output(path, result):
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    kind = target.suffix.casefold()
    if kind == ".xlsx":
        from ._catalog_xlsx import workbook
        workbook(target, sheets(result))
    elif kind == ".csv":
        with target.open("w", newline="", encoding="utf-8-sig") as stream:
            csv.writer(stream).writerows(next(iter(sheets(result, csv_only=True).values())))
    else:
        return save(target, result)
    return str(target.resolve())
