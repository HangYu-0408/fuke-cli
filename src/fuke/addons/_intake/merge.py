"""Offline and live saves use the same condition matching and list merge."""
from copy import deepcopy

from .conditions import (CONDITION_FIELDS, build_condition, condition_signature, conditions, contents, digest,
                         products)
from .knowledge import canonical_content
from .plan import candidates, group_key
from .service import ERRORS


def same(row, payload):
    return (canonical_content(row.get("content") or "") == payload["content"]
            and int(row.get("knowledge_type", 1)) == payload["knowledge_type"])


def same_entry(row, item):
    payload = item["payload"]
    # The server normalizes editor HTML. Check the actual text and tags separately.
    extra = set(item.get("explicit_fields") or []) - {"content", "web_content", "knowledge_type"}
    return same(row, payload) and all(row.get(k) == payload.get(k) for k in extra)


def extra_fields(spec):
    return {k: v for k, v in (spec.get("fields") or {}).items() if k not in CONDITION_FIELDS}


def by_id(rows, value):
    return [row for row in rows if str(row.get("id")) == str(value)]


def desired_condition(context, scene, item):
    spec = item["conditions"]
    cid = spec.get("condition_id")
    replace = item["route"].get("replace_content_id")
    existing = None
    if cid or replace is not None:
        matched = [c for c in conditions(scene) if (not cid or str(c["id"]) == str(cid))
                   and (replace is None or by_id(contents(c), replace))]
        if len(matched) != 1:
            raise ValueError("没有唯一匹配的条件或待替换知识，请核对编号")
        existing = matched[0]
        if replace is not None:
            targets = by_id(contents(existing), replace)
            if len(targets) != 1 or int(targets[0].get("knowledge_type", 1)) not in (1, 2):
                raise ValueError(f"知识 {replace} 不唯一或不属于问答和推理")
        if not (spec.keys() - {"condition_id"}):
            desired = {k: deepcopy(existing[k]) for k in CONDITION_FIELDS if k in existing}
            return {**desired, "shop_id": context.get("shop_id"), "condition_id": existing["id"]}, existing
    desired = build_condition(context.get("shop_id"), context.get("platform"), spec,
                              item["product_bindings"], existing)
    signature = condition_signature(desired)
    if existing:
        if condition_signature(existing) != signature or any(
                existing.get(k) != v for k, v in extra_fields(spec).items()):
            raise ValueError("指定条件与适用范围不符，编辑知识不会修改原有条件")
    else:
        matched = [c for c in conditions(scene) if condition_signature(c) == signature and
                   all(c.get(k) == v for k, v in extra_fields(spec).items())]
        if len(matched) > 1:
            raise ValueError("有多组等价条件，可用 condition_id 选择")
        if matched:
            existing = matched[0]
            desired["condition_id"] = existing["id"]
    return desired, existing


def batches(context, scene, items):
    groups, failures = {}, []
    for item in items:
        try:
            desired, existing = desired_condition(context, scene, item)
            key = ("existing", existing["id"]) if existing else (
                "new", condition_signature(desired), digest(extra_fields(item["conditions"])))
            groups.setdefault(key, (desired, existing, []))[2].append(item)
        except ERRORS as exc:
            failures.append((item, str(exc)))
    return list(groups.values()), failures


def merge(sid, desired, existing, items):
    original = contents(existing) if existing else []
    rows = deepcopy(original)
    decisions, replaced, requests = {}, set(), []
    # Resolve replacements first so an append of the old text is not lost.
    for item in items:
        target = item["route"].get("replace_content_id")
        if target is None:
            continue
        if str(target) in replaced:
            raise ValueError(f"知识 {target} 有多个替换方案，请合并修改内容")
        matches = by_id(rows, target)
        if len(matches) != 1 or int(matches[0].get("knowledge_type", 1)) not in (1, 2):
            raise ValueError(f"知识 {target} 不存在、不唯一或不属于问答和推理")
        row = matches[0]
        payload = item["payload"]
        action = "reuse" if same_entry(row, item) else "replace"
        if action == "replace":
            # Preserve existing media, sending settings and fallback values unless explicitly supplied.
            rendered = {"content", "web_content", "tag_meta", "knowledge_type", "todo_plan_id",
                        "todo_tag_type", "todo_plan_name"}
            explicit = set(item.get("explicit_fields", []))
            row.update({k: v for k, v in payload.items() if k in rendered or k in explicit or k not in row})
            # The editor updates one content_id at a time, without resubmitting its siblings.
            requests.append({"item_ids": [item["id"]], "body": {
                "condition_id": existing["id"], "content_only": True,
                "biz_kb_qa_contents": [{**row, "content_id": row["id"]}]}})
        decisions[item["id"]] = {"action": action, "content_id": row["id"], "enabled": row.get("enabled", True)}
        replaced.add(str(target))
    for item in items:
        if item["id"] in decisions:
            continue
        payload = item["payload"]
        match = next((row for row in rows if same_entry(row, item) and row.get("enabled", True)), None)
        if match:
            decisions[item["id"]] = {"action": "reuse" if match.get("id") else "deduplicate",
                                     "content_id": match.get("id")}
        else:
            rows.append(deepcopy(payload))
            decisions[item["id"]] = {"action": "append", "content_id": None}
    additions = rows[len(original):]
    if additions:
        fields = {"condition_id": existing["id"], "append_only": True} if existing else {**desired, "kb_qa_id": sid}
        requests.append({"item_ids": [key for key, d in decisions.items() if d["action"] in ("append", "deduplicate")],
                         "body": {**fields, "biz_kb_qa_contents": additions}})
    length = sum(len((row.get("content") or "").encode("utf-16-le")) // 2 for row in rows)
    return {"endpoint": "/kb/updateCondition" if existing else "/kb/addCondition",
            "body": {**desired, "kb_qa_id": sid, "biz_kb_qa_contents": rows},
            "requests": requests, "changed": bool(requests), "decisions": decisions, "length": length,
            "retained": [r for r in original if str(r.get("id")) not in replaced]}


def locate(scene, desired, spec):
    matches = [c for c in conditions(scene) if condition_signature(c) == condition_signature(desired)
               and all(c.get(k) == v for k, v in extra_fields(spec).items())
               and (not desired["condition_id"] or str(c["id"]) == str(desired["condition_id"]))]
    if len(matches) != 1:
        raise ValueError("回读没有唯一匹配的条件，请核对订单阶段和商品范围")
    return matches[0]


def check_retained(condition, retained):
    for before in retained:
        matches = by_id(contents(condition), before.get("id"))
        if (len(matches) != 1 or matches[0].get("content") != before.get("content")
                or matches[0].get("knowledge_type", 1) != before.get("knowledge_type", 1)
                or matches[0].get("enabled", True) != before.get("enabled", True)):
            raise ValueError(f"未确认原知识 {before.get('id')} 的内容、类型和启用状态保持不变")


def check_content(condition, item, decision):
    expected_id = decision.get("content_id")
    rows = contents(condition)
    if expected_id is not None:
        rows = by_id(rows, expected_id)
    matches = [row for row in rows if same_entry(row, item)
               and bool(row.get("enabled", True)) == bool(decision.get("enabled", True))]
    if len(matches) != 1 or not matches[0].get("id"):
        raise ValueError("未唯一回读到正文、类型和启用状态相符的知识")
    found = matches[0]
    if "{待办@默认}" in item["payload"]["content"]:
        if not any(tag.get("type") == "todo" for tag in found.get("tag_meta") or []) or (
                found.get("todo_plan_id") != item["payload"]["todo_plan_id"]):
            raise ValueError("回读未确认待办标签及对应计划")
    return found


def preview(result, retrieval, scene=None):
    snapshots = {}
    for hit in retrieval.get("items", []):
        snapshots.update(candidates(hit.get("searches", [])))
    groups = {}
    for item in result["items"]:
        groups.setdefault(group_key(item), []).append(item)
    result["batches"] = []
    for (mode, scope, key, *rest), group in groups.items():
        current = snapshots.get((scope, key)) if mode == "existing" else None
        if scene and mode == "existing" and str(scene.get("id")) == str(key):
            current = scene
        sid = key if mode == "existing" else None
        pending = []
        for item in group:
            spec = item["conditions"]
            reasons = []
            if mode == "existing" and not current:
                reasons.append("缺少场景快照，合并结果以实际回读为准")
            if set(products(spec.get("product_ids"))) - item["product_bindings"].keys():
                reasons.append("需从当前店铺解析商品编号")
            if (not result["context"].get("platform") and not (spec.get("order_sub_states") or spec.get("sub_order_type_list"))
                    and not (current and (item["route"].get("replace_content_id") or spec.get("condition_id")))):
                reasons.append("订单子状态待按实际平台展开")
            if reasons:
                result["warnings"].append({"id": item["id"], "message": "，".join(reasons)})
                if len(reasons) > 1 or current or mode == "custom" or item["route"].get("replace_content_id") or spec.get("condition_id"):
                    continue
            pending.append(item)
        groups_for_scene, failed = batches(result["context"], current or {}, pending)
        result["errors"].extend({"id": item["id"], "error": reason} for item, reason in failed)
        for desired, existing, items in groups_for_scene:
            try:
                batch = merge(sid, desired, existing, items)
                batch.pop("retained")
                batch.update(scope=scope, snapshot_available=bool(current))
                result["batches"].append(batch)
                if batch["length"] > 2000:
                    result["warnings"].append({"message": "同条件合计超过旧版编辑器的 2000 字，请核对当前平台容量"})
            except ERRORS as exc:
                result["errors"].extend({"id": item["id"], "error": str(exc)} for item in items)
    return result
