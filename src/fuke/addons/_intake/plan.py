"""Translate original or compact plans. No session or workbook is required."""
from copy import deepcopy

from .conditions import (PRODUCT_LINK_EVENT, PRODUCT_LINK_PLACEHOLDER, conditions, contents, digest,
                         products, scene_fingerprint, values)
from .knowledge import render
from .service import ERRORS, combine_targets, event_scene


def document(data):
    if isinstance(data, list):
        return {"items": data}
    if not isinstance(data, dict):
        raise ValueError("请提供方案对象或项目数组")
    if isinstance(data.get("plan"), dict):
        return data["plan"]
    if "items" in data:
        return data
    return {"items": [data], "context": combine_targets(data), "demo_only": data.get("demo_only", False)}


def candidates(searches):
    return {(int(s["scope"]), int(row["id"])): row
            for s in searches for row in s.get("candidates") or []}


def route_item(item, searched, payload, warnings):
    route = dict(item.get("route") or {})
    for key in ("action", "scene_id", "scope", "replace_content_id", "condition_id", "event_title"):
        if key in item:
            route.setdefault(key, item[key])
    searches = searched.get("searches") or []
    scenes = candidates(searches)
    utterances = values(item.get("utterances") or searched.get("utterances") or item.get("query"))
    utterances = list(dict.fromkeys(str(q).strip() for q in utterances if str(q).strip()))
    event = item.get("special_event") or searched.get("special_event")
    if payload["content"].startswith(PRODUCT_LINK_PLACEHOLDER):
        event = PRODUCT_LINK_EVENT
    if event == PRODUCT_LINK_EVENT:
        if not payload["content"].startswith(PRODUCT_LINK_PLACEHOLDER):
            raise ValueError(f"商品链接事件的知识以 {PRODUCT_LINK_PLACEHOLDER} 开头")
        if route.get("action") == "create_custom":
            raise ValueError("商品链接由接待程序路由到专用场景，自定义场景无法接收该事件")
        if searched.get("event_title"):
            route.setdefault("event_title", searched["event_title"])
        matches = [key for key, candidate in scenes.items() if event_scene(candidate, route)]
        if len(matches) == 1:
            route.setdefault("scope", matches[0][0])
            route.setdefault("scene_id", matches[0][1])
        utterances = [PRODUCT_LINK_PLACEHOLDER]
    action = route.setdefault("action", "use_existing")
    if action == "create_custom":
        if route.get("scene_id") is not None:
            raise ValueError("新建与现有场景编号同时出现，请指定一处配置位置")
        if route.get("replace_content_id") is not None:
            raise ValueError("新建场景中没有可替换的既有知识")
        route.setdefault("scope", 3)
        question = route.get("question") or item.get("question") or (utterances[0] if utterances else "")
        if not question:
            raise ValueError("新建场景需要提供 question 或 utterances")
        route["question"] = question
        utterances = utterances or [question]
        if searches:
            route["reviewed_candidate_fingerprints"] = {
                f"{scope}:{sid}": scene_fingerprint(scene) for (scope, sid), scene in scenes.items()}
            route["reviewed_scopes"] = sorted({int(s["scope"]) for s in searches})
    elif action == "use_existing":
        sid = route.get("scene_id")
        if sid is None and event != PRODUCT_LINK_EVENT:
            raise ValueError("请指定 scene_id，或用 create_custom 新建场景")
        if sid is not None:
            sid = route["scene_id"] = int(sid)
        libraries = {scope for scope, scene_id in scenes if scene_id == sid}
        if len(libraries) > 1 and not route.get("scope"):
            raise ValueError("多个库中有相同场景编号，请指定 scope")
        scope = int(route.setdefault("scope", next(iter(libraries), 1)))
        scene = scenes.get((scope, sid))
        if scene:
            if event == PRODUCT_LINK_EVENT and not event_scene(scene, route):
                raise ValueError("候选定义与商品链接事件不符")
            route.setdefault("scene_fingerprint", scene_fingerprint(scene))
            if route.get("replace_content_id") is not None:
                targets = [row for c in conditions(scene) for row in contents(c)
                           if str(row.get("id")) == str(route["replace_content_id"])]
                if len(targets) != 1 or int(targets[0].get("knowledge_type", 1)) not in (1, 2):
                    raise ValueError("替换目标在所选场景中不存在、不唯一或不是问答与推理知识")
        elif searches:
            warnings.append("检索结果里未找到指定场景，保存时将按编号回读")
        if not event:
            for search in searches:
                if (int(search["scope"]) == scope and search.get("utterance") in utterances and
                        not any(int(s["id"]) == sid for s in search["candidates"])):
                    warnings.append(f"问法未召回选定场景 {search['utterance']}")
    else:
        raise ValueError("route.action 可用 use_existing 或 create_custom")
    route["scope"] = int(route["scope"])
    reviews = item.get("candidate_reviews") or []
    reviewed = {(int(r["scope"]), int(r["scene_id"])): r for r in reviews}
    if scenes.keys() - reviewed.keys():
        warnings.append("部分候选尚无语义评审，可结合原问和已有知识判断")
    if reviewed.keys() - scenes.keys():
        warnings.append("部分评审未在提供的检索结果中找到对应场景")
    selected = reviewed.get((route["scope"], route.get("scene_id")), {})
    if selected.get("semantic_match") is False or (action == "create_custom" and
                                                   any(r.get("semantic_match") for r in reviews)):
        warnings.append("路由选择和候选评审有差异")
    return route, utterances, event


def compile_plan(plan, source, retrieval, context):
    rows = {str(row["id"]): row for row in source.get("items", [])}
    searches = {str(row["id"]): row for row in retrieval.get("items", []) if row.get("id") is not None}
    items, skipped, errors, warnings = [], [], [], []
    source_hashes = {doc.get("source_sha256") for doc in (plan, source, retrieval) if doc.get("source_sha256")}
    if len(source_hashes) > 1:
        warnings.append({"message": "方案、读表或检索结果的来源版本有差异"})
    if retrieval and plan.get("retrieval_sha256") and digest(retrieval) != plan["retrieval_sha256"]:
        warnings.append({"message": "检索结果版本和方案记录有差异"})
    errors.extend(source.get("errors") or [])
    covered, seen = set(), set()
    for index, item in enumerate(plan["items"]):
        key = str(index + 1)
        try:
            if not isinstance(item, dict):
                raise ValueError("方案项目应为对象")
            key = str(item.get("id", key))
            if key in seen:
                raise ValueError(f"项目编号 {key} 重复，无法区分执行记录")
            seen.add(key)
            searched = searches.get(key, {})
            if not searched and len(plan["items"]) == len(retrieval.get("items", [])) == 1 and not searches:
                searched = retrieval["items"][0]
            source_ids = [str(s) for s in values(item.get("source_ids") or searched.get("source_ids"))]
            covered.update(source_ids)
            if item.get("status", "ready") != "ready" or item.get("domain", "shop_init") != "shop_init":
                skipped.append({"id": key, "source_ids": source_ids, "status": item.get("status", "excluded"),
                                "title": item.get("title", key), "reason": item.get("reason") or item.get("domain")})
                continue
            knowledge = item.get("knowledge") or item.get("payload") or item
            payload, advice = render(knowledge)
            route, utterances, event = route_item(item, searched, payload, advice)
            texts = []
            inherited = []
            for sid in source_ids:
                if sid not in rows:
                    if source:
                        advice.append(f"来源中找不到 {sid}")
                    continue
                row = rows[sid]
                if row.get("status") in ("unfilled", "needs_clarification"):
                    advice.append(f"{sid} 未填或需核对")
                texts.extend(row.get(field) for field in ("business_logic", "notes") if row.get(field))
                inherited.extend(products(row.get("product_ids")))
            evidence = values(item.get("source_evidence")) or texts
            if texts and any(str(q) not in "\n".join(texts) for q in evidence):
                advice.append("部分引用没有在所列来源行中找到")
            spec = dict(item.get("conditions") or item.get("condition") or {})
            if route.get("condition_id") is not None:
                spec["condition_id"] = route["condition_id"]
            searched_ids = products(searched.get("product_ids"))
            keys = products(spec.get("product_ids") or item.get("product_ids") or searched_ids or inherited)
            if (inherited and not set(keys) <= set(inherited)) or (searched_ids and not set(keys) <= set(searched_ids)):
                raise ValueError("方案指定商品超出本项来源或检索范围，可按商品拆分项目")
            if keys:
                spec["product_ids"] = keys
            bindings = {**(retrieval.get("product_bindings") or {}), **(plan.get("product_bindings") or {}),
                        **(item.get("product_bindings") or {})}
            if not spec and not route.get("replace_content_id"):
                advice.append("未指定条件，使用当前平台全部订单阶段和全部商品")
            built = {"id": key, "index": index, "title": item.get("title") or key,
                     "source_ids": source_ids, "source_evidence": evidence, "utterances": utterances,
                     "route": route, "conditions": spec, "payload": payload,
                     "product_bindings": {k: int(bindings[k]) for k in keys if k in bindings},
                     "candidate_reviews": item.get("candidate_reviews") or []}
            if isinstance(knowledge, dict):
                built["explicit_fields"] = sorted((set(knowledge) | set(knowledge.get("fields") or {})) & set(payload))
                for field in ("human_handling", "human_reason"):
                    if field in knowledge:
                        built[field] = knowledge[field]
            if event:
                built["special_event"] = event
            items.append(built)
            warnings.extend({"index": index, "id": key, "message": m} for m in advice)
        except ERRORS as exc:
            errors.append({"id": key, "index": index, "error": str(exc)})
    return {"context": context, "items": items, "skipped": skipped, "errors": errors, "warnings": warnings,
            "uncovered": [k for k in rows if k not in covered], "plan": deepcopy(plan),
            "plan_sha256": digest(plan), "retrieval_sha256": digest(retrieval) if retrieval else None}


def group_key(item):
    route = item["route"]
    if route["action"] == "create_custom":
        return ("custom", route["scope"], route["question"].strip().casefold())
    return ("existing", route["scope"], route.get("scene_id"), route.get("event_title") if not route.get("scene_id") else None)


def markdown(result):
    ctx = result["context"]
    lines = ["# 知识库配置预览", "", "此预览未写入店铺。", "",
             f"店铺 {ctx.get('shop_name', '')}　编号 {ctx.get('shop_id', '待指定')}　平台 {ctx.get('platform', '待指定')}"]
    for item in result["items"]:
        route = item["route"]
        action = ("新建自定义场景 " + route["question"] if route["action"] == "create_custom"
                  else f"使用已有场景 {route.get('scene_id', '按特殊消息定义查找')}")
        if route.get("replace_content_id") is not None:
            action += f"　替换知识 {route['replace_content_id']}"
        fields = item["conditions"]
        stage_names = "、".join(map(str, values(fields.get("order_stages"))))
        states = "、".join(map(str, values(fields.get("order_sub_states"))))
        scope = [label + str(value) for label, value in (
            ("条件编号 ", fields.get("condition_id")), ("阶段 ", stage_names), ("子状态 ", states),
            ("商品 ", "、".join(products(fields.get("product_ids"))))) if value]
        scope.extend(f"{name} {value}" for name, value in fields.items() if name not in
                     ("condition_id", "order_stages", "order_sub_states", "product_ids"))
        pairs = "、".join(f"{key} → {internal}" for key, internal in item["product_bindings"].items())
        if pairs:
            scope.append("商品对应 " + pairs)
        fallback = "沿用原有条件" if route.get("replace_content_id") else "全部阶段和全部商品"
        human = {"none": "无需人工", "required": "需要人工", "conditional": "按分支判断"}
        lines.extend(["", f"## {item['title']}", "", action, "", "来源行 " + "、".join(item["source_ids"]),
                      "", "依据 " + " / ".join(map(str, item["source_evidence"])), "",
                      ("特殊消息 " if item.get("special_event") else "顾客问法 ") + " / ".join(item["utterances"]),
                      "", "适用范围 " + ("，".join(scope) or fallback), "",
                      f"人工处理 {human.get(item.get('human_handling'), '未标注')}　{item.get('human_reason', '')}"])
        for name in ("reason", "existing_knowledge_reason"):
            if route.get(name):
                lines.extend(["", route[name]])
        for r in item["candidate_reviews"]:
            lines.extend(["", f"- 候选 {r['scope']} / {r['scene_id']}　适配 {r.get('semantic_match')}　{r.get('reason', '')}"])
        lines.extend(["", "````text", item["payload"]["content"], "````"])
    for label, field in (("未执行", "skipped"), ("需核对", "errors"), ("提示", "warnings")):
        if result[field]:
            lines.extend(["", "## " + label, ""])
            for issue in result[field]:
                lines.append(f"- {issue.get('title', issue.get('id', ''))}　" +
                             str(issue.get("error") or issue.get("message") or issue.get("reason") or issue.get("status")))
    if result["uncovered"]:
        lines.extend(["", "方案未引用的来源行 " + "、".join(result["uncovered"])])
    if result.get("batches"):
        lines.extend(["", "## 条件合并明细", ""])
        names = {"append": "新增", "replace": "替换", "reuse": "复用", "deduplicate": "同批去重"}
        for batch in result["batches"]:
            body = batch["body"]
            changes = "、".join(f"{key} {names.get(value['action'], value['action'])}"
                             for key, value in batch["decisions"].items())
            lines.append(f"- 场景 {body.get('kb_qa_id') or '待定位'}　条件 {body['condition_id'] or '新增'}　"
                         f"合并后 {len(body['biz_kb_qa_contents'])} 条　{changes}")
    return "\n".join(lines)
