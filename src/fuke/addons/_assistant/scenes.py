"""场景检索、按条件追加智能体知识、单条和批量回读。"""
from __future__ import annotations

import html
import time

from ...knowledge.common import normalize_name
from .._agent_open_cli import read_json
from .._intake.conditions import build_condition, options as platform_options
from .agent_tags import binding_evidence, invalid_tags
from .client import ERRORS, connect, identifier, settings, unique


def search(api, args, text="", sid=None, scope=None, partial=False):
    base = dict(category_id=0, industry_system_type=scope if scope is not None else args.scope,
                seven_consultation_sort=-1, update_sort=0, knowledge_types=[], regex_content=text,
                search_title="", search_content="", search_question="", c_id="", filter_goods_ids=[],
                filter_category_ids=[], filter_sub_order_type_list=[], filter_step_order_status=255,
                filter_time_liness_id=0, filter_time_liness_type=255, merchant_relation_type=255, filter_count=0)
    base.update(settings(args.filters), shop_id=api.sid, search_qa_ids=[sid] if sid else [])
    rows = api.pages(lambda p, n: api.call("POST", "/kb/getData", body=dict(base, page=p, page_size=n)),
                     size=api.page_size or 20, partial=partial)
    return [r for r in rows if str(r.get("shop_id", api.sid)) == str(api.sid)
            and (not sid or identifier(r, "kb_qa_id") == str(sid))]


def content_list(cond):
    items = cond.get("biz_kb_qa_content_v2s") or cond.get("biz_kb_qa_contents") or []
    return [items] if isinstance(items, dict) else items


def matches_condition(cond, desired):
    # 顺序不影响勾选范围。接口有时把同一编号返回成数字或字符串。
    for field, wanted in desired.items():
        if field in ("condition_id", "shop_id", "kb_qa_id", "content_only", "biz_kb_qa_contents"):
            continue
        if field not in cond:
            if field in ("merchant_relation_type", "order_relation_type_list") or (field == "relation_ids" and wanted):
                return False
            continue
        actual = cond[field]
        # As in kb.same_condition, the server normalizes unused selector fields.
        if field == "csr_type" and all(
                str(item.get("csr_relation_type")) == "1" and not item.get("csr_ids")
                for item in (cond, desired)):
            continue
        if field == "timeliness_id" and all(
                str(item.get("timeliness_type", 0)) == "0"
                and item.get(field) in (None, 0, "0", "") for item in (cond, desired)):
            continue
        if isinstance(wanted, list):
            if sorted(map(str, actual or [])) != sorted(map(str, wanted)):
                return False
        elif wanted != actual and str(wanted) != str(actual):
            return False
    return True


def detail_item(api, scene, cond, item, details):
    """Some catalogue rows carry extra invalid labels. Check that exact content in condition detail."""
    cid, row_id = cond.get("id"), item.get("id")
    if cid is None or row_id is None:
        return None
    if cid not in details:
        details[cid] = api.call("GET", "/kb/getConditionById", query={"condition_id": cid})
    data = details[cid]
    if (str(data.get("id")) != str(cid)
            or str(data.get("shop_id", api.sid)) != str(api.sid)
            or str(data.get("kb_qa_id", scene.get("id"))) != str(scene.get("id"))):
        return None
    matches = [r for r in content_list(data) if str(r.get("id")) == str(row_id)]
    return matches[0] if len(matches) == 1 else None


def bindings(scenes, agent, *, content=None, condition=None, api=None, details=None):
    key, name = identifier(agent, "agent_id"), agent["name"]
    if not key:
        return []
    if details is None:
        details = {}
    result = []
    for scene in scenes:
        for cond in scene.get("biz_kb_qa_conditions") or []:
            if condition:
                if condition.get("condition_id") and str(cond.get("id")) != str(condition["condition_id"]):
                    continue
                if not matches_condition(cond, condition):
                    continue
            for item in content_list(cond):
                text = str(item.get("content", "")).strip()
                if not text.endswith("{自定义Agent}@" + name) or (content is not None and text != content):
                    continue
                detail = None
                if invalid_tags(item):
                    if api is None:
                        continue
                    try:
                        detail = detail_item(api, scene, cond, item, details)
                    except ERRORS as exc:
                        if content is not None:
                            raise
                        note = f"条件 {cond.get('id')} 的智能体标签失效，详情未核实，{exc}"
                        if note not in api.issues:
                            api.issues.append(note)
                        continue
                    if not detail or str(detail.get("content", text)).strip() != text:
                        continue
                    item = {**item, **detail}
                evidence = binding_evidence(detail or item, key, name)
                if not evidence:
                    continue
                active = (str(item.get("enabled", True) or "").lower() not in ("", "0", "false")
                          and str(item.get("knowledge_type", 3)) == "3")
                if content is not None and not active:
                    continue
                result.append({"scene_id": scene.get("id"), "condition_id": cond.get("id"),
                               "content_id": item.get("id"), "content": text, "enabled": active,
                               "title": scene.get("title") or scene.get("question"), **evidence,
                               "agent_detail_verified": detail is not None})
    return result


def inspect(api, args, agent):
    matches = []
    details = {}
    for scope in ([args.scope] if args.scope is not None else [1, 3]):
        try:
            candidates = search(api, args, agent["name"], args.scene_id, scope, partial=True)
            found = bindings(candidates, agent, api=api, details=details)
            if not found:
                found = bindings(search(api, args, "", args.scene_id, scope, partial=True), agent,
                                 api=api, details=details)
            matches.extend(item for item in found if item not in matches)
        except ERRORS as exc:
            api.issues.append(f"场景范围 {scope}，{exc}")
    groups = {}
    for item in matches:
        group = groups.setdefault(item["scene_id"], {"knowledge_id": str(item["scene_id"]),
                                  "knowledge_title": item["title"], "contents": [], "shop_id": str(api.sid)})
        group["contents"].append(item["content"])
    return {"bound": any(item["enabled"] for item in matches), "binding_count": len(matches),
            "bindings": matches, "knowledge_scenes": list(groups.values()),
            "read_only": True, "issues": api.issues}


def knowledge(agent, question, options):
    name, key = agent["name"], identifier(agent, "agent_id")
    marker = "{自定义Agent}@" + name
    heading = "【" + question + "】"
    tag = html.escape(name)
    rich = (html.escape(heading) + '<span contenteditable="false" data-agent="true" data-tag-type="custom_agent" '
            f'data-variable-name="{tag}" data-agent-id="{html.escape(key)}" data-agent-name="{tag}" '
            f'style="color: rgb(114, 46, 209);">{html.escape(marker)}</span><br>')
    item = dict(biz_qa_template=[], knowledge_type=3, content_mode=1, auto_send_types=[1, 2, 3],
                enabled=True, fallback_types=[], images=[], fallback_content="", todo_plan_id="",
                todo_tag_type=0, todo_plan_name="", tag_style_version=2)
    item.update(options, content=heading + marker, web_content=rich,
                tag_meta=[dict(type="custom_agent", agent_id=key, agent_name=name, index=1)])
    return item


def condition(api, product, options, existing=None):
    # Keep raw backend fields, including new selectors a shop may already support.
    fields = dict(options)
    spec = {k: fields.pop(k) for k in ("order_stages", "order_sub_states") if k in fields}
    platform = api.shop.platform
    if not existing and not spec and not (platform and any(s["states"] for s in platform_options(platform))):
        fields.setdefault("sub_order_type_list", [])
    defaults = build_condition(api.sid, platform, {**spec, "fields": fields}, {}, existing=existing)
    if existing:
        # Appending knowledge to a selected condition must keep its original scope.
        defaults.update({key: existing[key] for key in defaults if key in existing})
        if product and str(product["id"]) not in map(str, defaults.get("relation_ids") or []):
            raise ValueError("所选条件未包含指定商品，请核对条件或另建一条。")
    elif product:
        defaults.update(merchant_relation_type=1, relation_ids=[int(product["id"])])
    return defaults


def scene_for(api, args, question, sid):
    if sid:
        return unique(search(api, args, sid=sid), "场景")
    if not question:
        raise ValueError("请提供问法或场景编号。")
    found = [r for r in search(api, args, text=question)
             if normalize_name(question) in (normalize_name(r.get("question")), normalize_name(r.get("title")))]
    return unique(found, "同名场景") if found else None


def bind(api, args, agent=None, product=None, *, row=None):
    row = row or {}
    question = row.get("question", args.question)
    sid = row.get("scene_id", row.get("kb_qa_id", args.scene_id))
    result = {"question": question, "scene_id": sid, "verified": False}
    try:
        scene = scene_for(api, args, question, sid)
        if not scene:
            body = dict(reg_ex=args.reg_ex, title=args.title, shop_id=api.sid, question=question)
            if args.preview:
                result.update(status="preview", scene_request=body, verified=None)
            else:
                try:
                    reply = api.call("POST", "/kb/addKeywordKBQa", body=body)
                    sid = identifier(reply, "kb_qa_id") if isinstance(reply, dict) else reply
                    sid = int(sid) if str(sid).isdecimal() else None
                    result.update(scene_id=sid, scene_created=True)
                except ERRORS as exc:
                    result["scene_write_error"] = str(exc)
                scene = scene_for(api, args, question, sid)
                if not scene:
                    return dict(result, status="scene_unverified")
        if scene:
            if result.get("scene_created") and scene.get("question") and normalize_name(
                    scene["question"]) != normalize_name(question):
                return dict(result, status="scene_unverified", error="新场景的问法与提交内容不一致。")
            sid = scene["id"]
            question = question or scene.get("question") or scene.get("title")
            result.update(scene_id=sid, question=question)
        if agent is None:
            if not scene:
                return result
            matched = not scene.get("question") or normalize_name(scene["question"]) == normalize_name(question)
            return dict(result, scene=scene, verified=matched, status="created" if result.get("scene_created") else "existing")
        if not question:
            raise ValueError("未取得场景问法，请提供 --question。")
        options = {**settings(args.condition_json), **row.get("condition", {})}
        cid = row.get("condition_id", args.condition_id) or options.pop("condition_id", 0)
        conditions = (scene or {}).get("biz_kb_qa_conditions") or []
        existing = unique([c for c in conditions if str(c["id"]) == str(cid)], "条件") if cid else None
        desired = condition(api, product, options, existing)
        item = knowledge(agent, question, {"auto_send_types": desired["auto_send_type"], **settings(args.content_json)})
        desired.update(shop_id=api.sid, kb_qa_id=sid, condition_id=cid)
        matches = bindings([scene], agent, content=item["content"], condition=desired, api=api) if scene else []
        if not matches:
            if not existing:
                same = [c for c in conditions if matches_condition(c, desired)]
                if len(same) == 1:
                    existing = same[0]
            if existing:
                desired.update(condition_id=existing["id"], content_only=True)
            desired["biz_kb_qa_contents"] = [*content_list(existing or {}), item]
            if args.preview:
                return dict(result, status="preview", verified=None, condition_request=desired)
            try:
                api.call("POST", "/kb/updateCondition" if existing else "/kb/addCondition", body=desired)
            except ERRORS as exc:
                result["condition_write_error"] = str(exc)
            for delay in (0, .25, .75, 1.5):
                if delay:
                    time.sleep(delay)
                scene = scene_for(api, args, question, sid)
                matches = bindings([scene], agent, content=item["content"], condition=desired, api=api)
                if matches:
                    break
            result["status"] = "saved" if matches else "binding_unverified"
            try:
                result["recalled"] = any(str(x.get("id")) == str(sid)
                                         for x in search(api, args, text=question, partial=True))
            except ERRORS as exc:
                result["recall_error"] = str(exc)
        if matches:
            result.update(matches[0])
        return dict(result, bound=bool(matches), matching_bindings=len(matches), verified=bool(matches))
    except ERRORS as exc:
        return dict(result, error=str(exc), verified=False)


def run(args):
    target = read_json(args.target_json) if args.target_json else {}
    target = target.get("target", target)
    api = connect(args, target)
    if args.action == "list-scenes":
        items = search(api, args, args.keyword or args.question or "", args.scene_id, partial=True)
        return {"scenes": items, "count": len(items), "issues": api.issues}
    if args.action == "create-scene":
        return bind(api, args)
    agent = api.agent(args.agent_id or target.get("agent_id"), args.agent_name or target.get("agent_name"))
    if args.action == "inspect-agent-scene-binding":
        return inspect(api, args, agent)
    rows = read_json(args.input) if args.input else [{}]
    rows = rows.get("rows", [rows]) if isinstance(rows, dict) else rows
    results = []
    for row in rows:
        try:
            row = {"question": row} if isinstance(row, str) else row
            pid = row.get("product_id", args.product_id)
            product = api.resolve_focus_product(api.sid, pid, by_id=True) if pid else None
            results.append(bind(api, args, agent, product, row=row))
        except ERRORS as exc:
            results.append({"error": str(exc), "verified": False})
    return {"shop_id": api.sid, "agent_id": identifier(agent), "issues": api.issues,
            **({"results": results, "failures": sum(r["verified"] is False for r in results)}
               if args.input else results[0])}
