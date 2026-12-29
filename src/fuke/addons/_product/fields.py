"""把指定的改动合入商品详情，其他可写字段沿用旧值。"""
from copy import deepcopy
import html
import re

from .._goods_catalog import canonical
from .._goods_media import render_information

DEFAULTS = dict(alias2="", name_switch=True, merchant_code="", info_locked=False, ai_introduction="",
                cat_name="", buyer_show_content="", buyer_show_images=[], detail_attributes="",
                detail_images=[], sku_info="", sku_web_info="", sku_list=[], sku_switch=False,
                main_image_switch=2, main_image_info="", web_main_image_info="", is_ai=False,
                picture_link="", template_id=0)
WRITABLE = (*DEFAULTS, "name", "alias", "info", "web_info")
FIELDS = {**{k: k for k in WRITABLE if k not in ("info", "web_info")},
          "information": "info", "web_information": "web_info"}
SWITCHES = ("is_ai", "sku_switch", "name_switch", "main_image_switch", "info_locked")
EXTRA = ("fields", "sku_updates", "unlink_template", "append_information", "prepend_information",
         "append_main_image_info", "prepend_main_image_info")


def value(record, name):
    if name in record and record[name] is not None:
        return record[name]
    if name in ("main_image_info", "web_main_image_info", "info_locked"):
        return (record.get("extend") or {}).get(name)
    if name == "is_ai":
        return (record.get("_list_guard") or {}).get(name)
    return record.get(name)


def main_text(web):
    text = re.sub(r"<br\s*/?>", "\n", re.sub(r"<div><br\s*/?></div>$", "", web, flags=re.I), flags=re.I)
    text = re.sub(r"</(?:div|p|li|h[1-6])>", "\n", text, flags=re.I)
    return html.unescape(re.sub(r"<[a-z/!][^>]*>", "", text, flags=re.I)).rstrip("\n")


def sku_key(row):
    return str(row.get("sku_id", row.get("skuId", "")) or "")


def merge_cards(cards, patches):
    updated = deepcopy(cards or [])
    if isinstance(patches, dict):
        patches = [{"sku_id": key, **(val if isinstance(val, dict) else {"content": val})}
                   for key, val in patches.items()]
    if not isinstance(patches, list):
        raise ValueError("sku_updates 需要规格数组或按规格编号整理的对象")
    for patch in patches:
        key = sku_key(patch)
        name = patch.get("sku_name")
        if not key and not name:
            raise ValueError("规格改动需要 sku_id 或唯一的 sku_name")
        matches = [i for i, item in enumerate(updated) if
                   (sku_key(item) == key if key else item.get("sku_name") == name)]
        action = patch.get("op", "update")
        if len(matches) > 1:
            raise ValueError(f"规格 {key or name} 匹配多张卡片")
        if action == "delete":
            if matches:
                updated.pop(matches[0])
            continue
        if action not in ("create", "update", "upsert"):
            raise ValueError(f"未知规格操作 {action}")
        if not matches and action == "update":
            raise ValueError(f"未找到规格 {key or name}")
        index = matches[0] if matches else len(updated)
        original = updated[index] if matches else {}
        card = deepcopy(original)
        for field, item in patch.items():
            if field in ("op", "append_content", "prepend_content") or (
                    field in ("sku_id", "skuId") and matches):
                continue
            card[field] = item
        if "append_content" in patch or "prepend_content" in patch:
            card["content"] = (patch.get("prepend_content", "") + (card.get("content") or "")
                               + patch.get("append_content", ""))
        # Web clients edit lists, while this form of the shop API persists slash-separated text.
        if isinstance(original.get("scenes", ""), str) and isinstance(card.get("scenes"), list):
            card["scenes"] = "/".join(map(str, card["scenes"]))
        if matches:
            if action == "create" and card != original:
                raise ValueError(f"已有同编号规格 {key or name}")
            updated[index] = card
        else:
            updated.append(card)
    return updated


def changes_for(op):
    return {k: op[k] for k in (*FIELDS, *EXTRA) if k in op and (k != "unlink_template" or op[k])}


def targets(before, changes):
    patch = dict(changes.get("fields") or {})
    if {"id", "c_id", "shop_id"} & set(patch):
        raise ValueError("商品身份请在操作顶层指定")
    patch.update({FIELDS[k]: v for k, v in changes.items() if k in FIELDS})
    if "name" in patch and "alias" not in patch and before.get("alias", "") in ("", before.get("name")):
        patch["alias"] = patch["name"]
    if changes.get("unlink_template"):
        patch["template_id"] = 0
    if "sku_updates" in changes:
        if "sku_list" not in patch and "sku_list" not in before and before:
            raise ValueError("无法合并规格，详情未返回 sku_list")
        patch["sku_list"] = merge_cards(patch.get("sku_list", before.get("sku_list")), changes["sku_updates"])
    if "main_image_info" in patch and "web_main_image_info" not in patch:
        patch["web_main_image_info"] = render_information(patch["main_image_info"])
    for field, plain, web in (("information", "info", "web_info"),
                              ("main_image_info", "main_image_info", "web_main_image_info")):
        left = changes.get("prepend_" + field, "")
        right = changes.get("append_" + field, "")
        if not (left or right):
            continue
        raw = patch.get(plain, value(before, plain))
        markup = patch.get(web, value(before, web))
        if raw is None and plain == "info" and before:
            raise ValueError("旧正文未读到，无法增补")
        patch[plain] = left + (raw if raw is not None else main_text(markup or "")) + right
        patch[web] = render_information(left) + (markup if markup is not None else
                                                render_information(raw or "")) + render_information(right)
    return patch


def payload(before, target, shop, cid):
    if before is None:
        result = {**deepcopy(DEFAULTS), **target, "merchant_code": "", "info_locked": False}
        result.setdefault("alias", result["name"])
    else:
        result = {k: deepcopy(before[k]) for k in WRITABLE if k in before}
        for key in ("is_ai", "info_locked", "web_main_image_info", "main_image_info"):
            if value(before, key) is not None:
                result[key] = value(before, key)
        result.setdefault("web_main_image_info", "")
        if result.get("main_image_info") is None:
            result["main_image_info"] = main_text(result["web_main_image_info"] or "")
        result.update(target)
        if "is_ai" not in result:
            raise ValueError("详情和列表都未返回 is_ai，请补充该开关的实际值")
        result["id"] = before["id"]
        if not result.get("name"):
            raise ValueError("详情缺少商品名称，无法提交完整更新")
    if shop.operator:
        result["updated_by"] = shop.operator
    return {**result, "c_id": cid, "shop_id": shop.shop.id}


def comparable(key, item):
    if key == "sku_list" and isinstance(item, list):
        return sorted(canonical(item), key=sku_key)
    if key in ("supplement_templates", "category") and isinstance(item, list):
        return sorted(canonical(item), key=lambda row: str(row.get("id")) if isinstance(row, dict) else str(row))
    return canonical(item)


def differences(actual, target, before=None):
    if not actual:
        return ["record_not_found"]
    protected = ("category", "size_chart", "status", "supplement_templates", "template_info", "template_bind_source")
    original = before or {}
    expected = {k: value(original, k) for k in (*WRITABLE, *protected)
                if k in original or value(original, k) is not None}
    template_changed = "template_id" in target and target["template_id"] != original.get("template_id")
    if template_changed:
        expected.pop("template_info", None)
        expected.pop("template_bind_source", None)
    expected.update(target)
    diff = []
    for key, wanted in expected.items():
        got = value(actual, key)
        if key == "main_image_info" and got is None and "web_main_image_info" in expected:
            continue  # Some versions only expose the rendered value.
        if comparable(key, got) != comparable(key, wanted):
            diff.append(key)
    for key, old in (original.get("_list_guard") or {}).items():
        if key == "template_bind_source" and template_changed:
            continue
        if comparable(key, (actual.get("_list_guard") or {}).get(key)) != comparable(key, target.get(key, old)):
            diff.append("_list_guard." + key)
    if template_changed:
        info_id = (actual.get("template_info") or {}).get("id")
        if info_id is not None and str(info_id) != str(target["template_id"]):
            diff.append("template_info")
        if not target["template_id"] and any(str(row.get("template_bind_source") or 0) != "0"
                                              for row in (actual, actual.get("_list_guard") or {})):
            diff.append("template_bind_source")
    return diff
