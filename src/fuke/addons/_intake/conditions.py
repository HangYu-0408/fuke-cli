"""订单阶段默认映射取自原初始化工具，调用方可提供当前平台实际参数。"""
from copy import deepcopy
from hashlib import sha256
import json
import re

from ...knowledge.common import normalize_platform


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


QUERY_DEFAULTS = {
    "page": 1, "page_size": 20, "category_id": 0, "search_qa_ids": [],
    "seven_consultation_sort": -1, "update_sort": 0, "knowledge_types": [],
    "regex_content": "", "search_title": "", "search_content": "", "search_question": "", "c_id": "",
    "filter_goods_ids": [], "filter_category_ids": [], "filter_sub_order_type_list": [],
    "filter_step_order_status": 255, "filter_time_liness_id": 0, "filter_time_liness_type": 255,
    "merchant_relation_type": 255, "filter_count": 0,
}
STAGES = {"售前": 1, "发货前": 2, "发货后": 3, "售后": 4}
STATE_NAMES = {15: '未下单', 2: '未付款', 3: '待付尾款', 1: '订单取消', 4: '待发货',
               5: '部分发货', 6: '待签收', 9: '已签收', 8: '货到付款已签收',
               10: '顾客申请退款', 11: '商家同意退款', 20: '等待顾客退货',
               14: '顾客已退货', 13: '商家拒绝退款', 12: '退款成功', 7: '已评价',
               16: '顾客申请换货', 17: '退款关闭', 18: '换货中，等待顾客确认收货',
               19: '交易关闭', 21: '售后理由修改'}
# Source: the current web UI's useOrderStatus module.
SUB_STATES = {
    1: [(15, "taobao dd pdd jd"), (2, "taobao dd pdd jd"), (3, "taobao"), (1, "taobao dd pdd jd")],
    2: [(4, "taobao dd pdd jd")],
    3: [(5, "taobao pdd"), (6, "taobao dd pdd jd")],
    4: [(9, "taobao dd pdd jd"), (8, "taobao"), (10, "taobao dd pdd jd"), (11, "taobao pdd dd"),
        (20, "taobao pdd"), (14, "taobao dd pdd"), (13, "taobao dd pdd"), (12, "taobao dd pdd"),
        (7, "taobao dd jd"), (16, "taobao"), (17, "taobao"), (18, "taobao"), (19, "taobao"), (21, "taobao")],
}
CONDITION_FIELDS = (
    "csr_relation_type", "csr_type", "csr_ids", "merchant_relation_type", "relation_ids", "relation_sku_ids",
    "exclude_merchant_relation_type", "exclude_relation_ids", "exclude_relation_sku_ids", "auto_send_type",
    "sub_order_type_list", "order_relation_type_list", "timeliness_type", "step_order_status", "timeliness_id",
    "goods_title_relation_type", "goods_title_keywords",
)
DEFAULT_CONCURRENCY = 32
PRODUCT_LINK_EVENT = "product_link"
PRODUCT_LINK_PLACEHOLDER = "【收到顾客发送的商品链接】"


def contents(condition):
    return condition.get("biz_kb_qa_content_v2s") or condition.get("biz_kb_qa_contents") or []


def conditions(scene):
    return scene.get("biz_kb_qa_conditions") or []


def condition_signature(condition):
    fields = {}
    for key in CONDITION_FIELDS:
        value = condition.get(key)
        if key == "csr_type" and condition.get("csr_relation_type") == 1 and not condition.get("csr_ids"):
            # All-CSR conditions submit csr_type=1 but the live readback normalizes it to 0.
            value = 0
        elif key in ("timeliness_id", "goods_title_relation_type", "timeliness_type"):
            value = value or 0
        elif key.endswith("ids") or key.endswith("list") or key in ("auto_send_type", "goods_title_keywords"):
            value = sorted(value or [], key=str)
        fields[key] = value
    return digest(fields)


def scene_fingerprint(scene):
    if scene is None:
        return None
    return digest({"id": scene["id"], "title": scene.get("title"), "question": scene.get("question"),
                   "conditions": [{"id": c["id"], "signature": condition_signature(c),
                       "contents": [{k: item.get(k) for k in ("id", "content", "web_content", "knowledge_type",
                                      "enabled", "tag_meta", "auto_send_types", "todo_plan_id")}
                                    for item in contents(c)]}
                                  for c in sorted(conditions(scene), key=lambda x: x["id"])]})


def values(value):
    if value is None:
        return []
    return value if isinstance(value, (list, tuple)) else [value]


def products(value):
    keys = []
    for part in values(value):
        if isinstance(part, (dict, list, bool, float)) or part is None:
            raise ValueError("平台商品编号请使用原始文本或整数，以免丢失精度")
        keys.extend(v for v in re.split(r"[\s,，;；、]+", str(part).strip()) if v)
    return sorted(set(keys))


def codes(value, labels):
    return list(dict.fromkeys(labels[v] if v in labels else int(v) for v in values(value)))


def options(platform):
    platform = normalize_platform(platform or "")
    return [{"name": name, "id": code, "states": [
        {"name": STATE_NAMES[state], "id": state, "platforms": names.split()}
        for state, names in SUB_STATES[code] if not platform or platform in names.split()]}
            for name, code in STAGES.items()]


def build_condition(shop_id, platform, spec, bindings, existing=None):
    """Expand friendly names or reuse an actual condition, keeping raw overrides."""
    spec = deepcopy(spec)
    fields = spec.pop("fields", {})
    spec.pop("condition_id", None)
    keys = products(spec.pop("product_ids", []))
    internal = sorted(int(v) for v in values(spec.pop("commodity_ids", [])))
    if keys:
        missing = [k for k in keys if k not in bindings]
        if missing:
            raise ValueError("待解析平台商品 " + "、".join(missing))
        mapped = sorted(int(bindings[k]) for k in keys)
        if len(set(mapped)) != len(keys) or (internal and internal != mapped):
            raise ValueError("商品对应的内部编号有重复或与条件不一致")
        internal = mapped

    condition = {"csr_relation_type": 1, "csr_type": 1, "csr_ids": [],
                 "merchant_relation_type": 0, "relation_ids": [], "relation_sku_ids": [],
                 "exclude_merchant_relation_type": 0, "exclude_relation_ids": [], "exclude_relation_sku_ids": [],
                 "auto_send_type": [1, 2, 3], "csr_group_invalid_ids": [], "csr_group_invalid_names": [],
                 "timeliness_type": 0, "step_order_status": 1, "timeliness_id": None,
                 "goods_title_relation_type": 0, "goods_title_keywords": []}
    if existing:
        condition.update({k: existing[k] for k in CONDITION_FIELDS if k in existing})
    stages = spec.pop("order_stages", None)
    states = spec.pop("order_sub_states", None)
    if existing is None or stages is not None or states is not None:
        raw = {**spec, **fields}
        stages = stages or raw.get("order_relation_type_list")
        states = states or raw.get("sub_order_type_list")
        sub = codes(states, {v: k for k, v in STATE_NAMES.items()})
        if not stages and sub:
            stages = [n for n, entries in SUB_STATES.items() if any(s in sub for s, _ in entries)]
            if not stages:
                raise ValueError("请给出当前子状态对应的订单阶段")
        stage_ids = sorted(codes(stages or list(STAGES), STAGES))
        if not sub and "sub_order_type_list" not in raw:
            selected = {s["id"]: [v["id"] for v in s["states"]] for s in options(platform)}
            if not platform or any(not selected.get(n) for n in stage_ids):
                raise ValueError("此平台或阶段缺少默认映射，可指定 order_sub_states 或后台的 sub_order_type_list")
            sub = [s for n in stage_ids for s in selected[n]]
        condition.update(sub_order_type_list=sub, order_relation_type_list=stage_ids)
    unrecognized = set(spec) - set(condition) - set(CONDITION_FIELDS)
    if unrecognized:
        raise ValueError(f"未识别的条件 {', '.join(sorted(unrecognized))}，后台原始参数可放在 conditions.fields 中")
    condition.update(spec)
    condition.update(fields)
    if internal:
        if condition.get("relation_ids") and sorted(map(int, condition["relation_ids"])) != internal:
            raise ValueError("指定商品与条件中的商品范围不一致")
        condition.update(merchant_relation_type=1, relation_ids=internal)
    condition.update(shop_id=shop_id, condition_id=(existing or {}).get("id", 0))
    return condition
