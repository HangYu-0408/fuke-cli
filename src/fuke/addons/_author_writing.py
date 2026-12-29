"""结构化写作、标记转换与提示词检查。语义评价留给调用方的 Agent。"""
import re
from html import unescape

from ..knowledge.common import normalize_platform
from ._author_io import many, objects, pick, string, unique
from ._author_playbook import build_intent_reply
from ._author_material import question_intent
from ._author_rules import check_compliance

SECTIONS = ("核心目标", "关键行为与流程", "沟通风格与语气", "回复示例", "限制", "引用表格")
OLD_SECTIONS = {"role": "角色定位", "goal": "核心目标", "outputSpec": "输出标准与规范",
                "restriction": "业务限制", "supplement": "补充信息"}
RUBRICS = {
    "agent": dict(zip(("结构完整性", "业务逻辑", "表格引用", "话术质量", "限制与边界", "职责覆盖"),
                      (15, 25, 15, 15, 15, 15))),
    "reason": dict(zip(("目标与输入", "对象与信息边界", "分支与优先级", "缺失、冲突与异常", "动作、话术与标记", "聚焦度与可测试性"),
                       (15, 15, 25, 15, 15, 15))),
}
TODO = re.compile(r"\{待办(?:@[^{}]+)?\}")


def declared(prompt):
    fields = []
    for body in re.findall(r"查询字段[ \t]*[:：][ \t]*([^\n。；;]+)", prompt):
        fields.extend(s.strip(" \t“”\"‘’'") for s in re.split(r"[、,，+＋]", body))
    return unique(fields)


def _refs(row, prompt):
    html = string(row.get("web_clues"))
    linked = re.findall(r"""data-table-name=["']([^"']+)["']""", html)
    names = [t.get("name") if isinstance(t, dict) else string(t) for t in many(pick(row, "tables", "table"))]
    return unique([*names, *(unescape(t) for t in linked), *re.findall(r"##([^#\n]+)##", prompt)])


def _sections(parts):
    if isinstance(parts, dict):
        parts = [{"title": k, "content": v} for k, v in parts.items()]
    if isinstance(parts, list) and all(isinstance(p, dict) and p.get("key") in OLD_SECTIONS for p in parts):
        return "\n\n".join(f"# {OLD_SECTIONS[p['key']]}\n{string(p.get('content'))}"
                            for p in sorted(parts, key=lambda p: list(OLD_SECTIONS).index(p["key"])))
    return "\n".join((string(pick(p, "title", "heading", "name", "label")) + "\n" +
                      string(pick(p, "content", "text", "body"))).strip()
                     if isinstance(p, dict) else string(p) for p in many(parts))


def agent_rows(data):
    if isinstance(data, str):
        data = {"prompt": data}
    result = []
    for r in objects(data, "agents", "details", "candidates", "list", "rows", "blocks"):
        prompt = string(pick(r, "prompt", "full_prompt", "clues", "提示词", "content")) or _sections(r.get("sections"))
        title = string(pick(r, "name", "agent_name", "名称", "Agent名称", "title"))
        if not title and not prompt and not r.get("description"):
            continue
        tables = _refs(r, prompt)
        if not tables and r.get("引用表格"):
            tables = re.split("[，、,]", r["引用表格"])
        result.append({**r, "name": title, "prompt": prompt, "tables": tables,
                       "fields": unique([*many(r.get("fields")), *declared(prompt)]),
                       "attributes": unique(re.findall(r"\{业务属性@([^}]+)\}", prompt)),
                       "description": string(pick(r, "description", "场景描述")),
                       "basis": string(pick(r, "basis", "生成依据")),
                       "needs_human": pick(r, "needs_human", "转人工", default=bool(TODO.search(prompt)))})
    return result


def draft(data, args):
    if isinstance(data, str):
        data = [{"顾客原声": line} for line in data.splitlines() if line.strip()]
    if isinstance(data, list) and data and all(isinstance(r, str) for r in data):
        data = [{"顾客原声": line} for line in data if line.strip()]
    if isinstance(data, list) and any(isinstance(r, dict) and ("last_question" in r or "顾客原声" in r) for r in data):
        data = {"records": data}
    if isinstance(data, dict) and "records" in data and "top_scenes" not in data:
        from copy import copy
        from ._author_material import collect
        local = copy(args)
        local.xlsx = local.output_dir = None
        data = collect(local, data)
    rows = objects(data, "agents", "top_scenes", "scenes", "briefs", "rows")
    platform = args.platform or (data.get("platform") if isinstance(data, dict) else "") or ""
    agents, issues = [], list(data.get("issues", [])) if isinstance(data, dict) else []
    from_material = isinstance(data, dict) and "top_scenes" in data
    for i, row in enumerate(rows, 1):
        questions = many(pick(row, "questions", "question", "问题", "顾客原声", "问法", "last_question"))
        name = string(pick(row, "name", "agent_name", "intent", "scene", "名称", "场景", "意图"))
        # Legacy material used the whole buyer message as an unnamed intent.
        legacy_title = from_material and "needs_review" not in row and name in questions
        if questions and (not name or legacy_title):
            name = question_intent(string(questions[0]))
        if not name:
            issues.append(f"第 {i} 项缺少场景或问法")
            continue
        tables = _refs(row, "") or args.table_name
        fields = many(row.get("fields")) or args.field
        queries = "、".join(f"##{t}##" for t in tables)
        supplied = string(pick(row, "answer", "答案", "回复内容", "policy", "rule"))
        example = string(row.get("example")) or supplied or ("" if tables else build_intent_reply(name, {}))
        review = row.get("needs_review", name == "其他咨询")
        fallback = "问法尚未归入明确场景，待结合上下文整理。" if review else f"顾客咨询{name}"
        description = string(pick(row, "description", "场景描述")) or fallback
        if not row.get("description") and questions and not from_material:
            description += "，例如“" + "”“".join(map(string, questions)) + "”"
        goal = row.get("goal") or f"你是{platform}店铺客服，负责解答{name}。先确认本轮诉求，承接顾客已经补充的信息。"
        workflow = ["1. 从当前咨询及最近对话确认对象。顾客换款或切换订单时重新定位，只追问仍缺的关键信息。"]
        if tables:
            match_key = string(row.get("match_key")) or "当前焦点商品编号、规格或顾客明确的型号"
            workflow.append(f"2. 用{match_key}在{queries}中匹配。多行命中先区分关键差异，定位后从同一行取值。")
            if fields:
                workflow.append("查询字段：" + "、".join(map(string, fields)))
            workflow.append("3. 只回答顾客正在问的字段。未找到、字段为空或来源冲突时说明待核实，不能用相似款补齐。")
        elif supplied:
            workflow.append(f"2. 按已给规则答复，规则为“{supplied}”。条件不明确时先询问适用情况。")
        else:
            workflow.append(f"2. 围绕{name}，按已确认的店铺资料说明可操作的下一步。资料不足时说明待核实。")
        handoff = string(row.get("handoff")) or "请您稍等一下，我来帮您核实。{待办}"
        if row.get("needs_human", True):
            workflow.append(f"顾客要求人工或超出权限时回复“{handoff}”，本轮结束。")
        parts = [goal, row.get("workflow") or "\n".join(workflow),
                 row.get("tone") or "先直接回应，再补必要说明。一次追问一个关键点，不向顾客复述内部判断。",
                 example or "资料未能定位时回复“请问您具体想了解哪一款呢？”",
                 row.get("limits") or "不虚构价格、库存、参数和处理结果，不承诺未核实的时效或补偿。",
                 queries or "未指定表格"]
        prompt = "\n".join(f"{n}、{heading}\n{string(body)}" for n, heading, body in zip("一二三四五六", SECTIONS, parts))
        basis = row.get("basis") or (f"接待 {row['count']} 次，未发送或兜底 {row.get('blind_count', 0)} 次"
                                    if row.get("count") else string(questions))
        agents.append({"name": name, "description": description,
                       "prompt": pick(row, "prompt", "full_prompt", "clues") or _sections(row.get("sections")) or prompt, "tables": tables,
                       "fields": fields, "needs_human": row.get("needs_human", True), "basis": basis,
                       "intents": row.get("intents") or [{"intent_name": name, "intent_desc": description if from_material else string(questions)}],
                       "row_keys": row.get("row_keys", []), "products": row.get("products", []),
                       "questions": questions, "needs_review": review})
    return {"platform": platform, "scope": args.scope or (data.get("scope") if isinstance(data, dict) else ""),
            "agents": agents, "issues": issues}


def _branch(item, depth, sep, todo):
    if isinstance(item, str):
        yield "  "*depth + "- " + item
        return
    when = string(pick(item, "when", "condition", "条件"))
    if when and not when.startswith(("若", "当", "如果")):
        when = "若" + when
    messages = many(pick(item, "messages", "reply", "回复"))
    text = sep.join(string(m) for m in messages)
    if item.get("todo") and not TODO.search(text):
        text += todo
    action = string(item.get("action"))
    if text:
        action = (action + "，" if action else "") + f"回复：“{text}”"
    children = many(item.get("branches"))
    yield "  "*depth + "- " + when + ("，" if when and action else "") + action + ("：" if children else "")
    for child in children:
        yield from _branch(child, depth + 1, sep, todo)


def reason(data, args):
    from ._intake.reasoning_structure import validate_reasoning_structure
    if isinstance(data, str):
        data = [{"content": s} for s in re.split(r"(?m)(?=^【[^】]+】\{?推理)", data) if s.strip()]
    blocks, issues = [], []
    for n, row in enumerate(objects(data, "blocks", "rows", "scenarios"), 1):
        title = string(pick(row, "title", "question", "问题", "顾客问法")).strip("【】")
        content = string(pick(row, "content", "正文", "body", "prompt"))
        match = re.match(r"^【(.+?)】(?:\{推理\}|推理)?", content)
        if match:
            title = title or match[1]
            content = content[match.end():].strip()
        if not title:
            issues.append(f"第 {n} 条缺顾客问法标题")
        sep = "{分隔符}" if args.format == "legacy" else "[sep]"
        todo = args.todo or row.get("todo_marker") or ("{待办@默认}" if "{待办@默认}" in string(row) else "{待办}")
        lines = []
        steps = many(row.get("steps")) or ([row] if row.get("branches") else [])
        for index, step in enumerate(steps, 1):
            if isinstance(step, str):
                lines.append(f"{index}. {step}")
                continue
            lines.append(f"{index}. " + string(pick(step, "check", "name", "判断", default="根据本轮诉求和已有对话判断")))
            for item in many(step.get("branches")):
                lines.extend(_branch(item, 0, sep, todo))
        body = "\n".join(s for s in (content, "\n".join(lines)) if s)
        body = body.replace("{分隔符}", sep).replace("[sep]", sep)
        if args.todo or row.get("todo_marker"):
            body = TODO.sub(lambda _: todo, body)
        warnings = []
        try:
            validate_reasoning_structure(body.replace("{分隔符}", "[sep]"))
        except ValueError as e:
            warnings.append(str(e))
        for line in body.splitlines():
            if TODO.search(line) and not re.search(r'[“"][^”"\n]*[^“"\s]\{待办(?:@[^{}]+)?\}[”"]', line):
                warnings.append("待办建议放在完整等待话术的引号内末尾，检查 " + line)
        if "##" in body:
            warnings.append("涉及查表，核对是否应交给 Agent。")
        blocks.append({"title": title, "content": f"【{title}】{{推理}}\n{body}", "warnings": warnings})
    return {"format": args.format, "blocks": blocks, "text": "\n\n".join(b["content"] for b in blocks),
            "issues": issues}


def inspect(data, args):
    platform = args.platform or (data.get("platform") if isinstance(data, dict) else "") or ""
    results, findings = [], []
    for row in agent_rows(data):
        prompt = row["prompt"]
        kind = args.kind or ("reason" if "{推理}" in prompt else "agent")
        rubric = RUBRICS[kind]
        scores = row.get("scores", {})
        notices = []
        for part in ("name", "description", "prompt"):
            for hit in check_compliance(row[part], normalize_platform(platform)):
                findings.append({"name": row["name"], "field": part, **hit})
        if kind == "agent":
            if not row["description"]:
                notices.append("缺少场景描述")
            if not prompt:
                notices.append("提示词为空")
            elif any(h in prompt for h in SECTIONS[:3]):
                missing = [s for s in SECTIONS if s not in prompt]
                if missing and not any(h in prompt for h in ("角色定位", "输出标准与规范")):
                    notices.append("按六段式检查，尚未识别 " + string(missing))
            if any(f"##{table}##" not in prompt and table not in string(row.get("web_clues")) for table in row["tables"]):
                notices.append("声明的表名未出现在引用标签中")
            if row["fields"] and not row["tables"]:
                notices.append("声明了查询字段，尚未找到表格引用")
        else:
            if not re.match(r"^【.+?】\{推理\}", prompt):
                notices.append("检查推理标题和标签")
            if "##" in prompt:
                notices.append("存在查表引用，核对是否适合推理知识")
        placeholders = re.findall(r"\{\{(.*?)\}\}", prompt)
        if placeholders:
            notices.append("待补充或变量误用 " + string(placeholders))
        if re.search(r'[“"]\{待办(?:@[^}]+)?\}[”"]', prompt):
            notices.append("待办缺少等待话术")
        total = None
        if scores:
            if all(isinstance(scores.get(k), (int, float)) and 0 <= scores[k] <= v for k, v in rubric.items()):
                total = sum(scores[k] for k in rubric)
            else:
                notices.append("六维评分未填齐或超出参考分值，原分数已保留")
        results.append({"name": row["name"], "kind": kind, "rubric": rubric, "scores": scores, "score": total,
                        "sections_found": [s for s in SECTIONS if s in prompt] if kind == "agent" else [],
                        "fields": row["fields"], "tables": row["tables"], "attributes": row["attributes"],
                        "notices": notices})
    return {"platform": platform, "checks": results, "findings": findings,
            "error_count": sum(f["severity"] == "ERROR" for f in findings),
            "warn_count": sum(f["severity"] == "WARN" for f in findings)}
