"""问答与自定义知识库配置。原始规则与拟写的客服回复分开保存。"""
import argparse
import json
from pathlib import Path
import re

from ._goods_init_cli import Parser, load, run, save
from ._goods_init_online import shop_options
from ._intake.conditions import DEFAULT_CONCURRENCY, digest, options, products
from ._init_workbook import HEADERS, QUESTIONS, intake_item, read_workbook, write_template


def _text(value):
    if value is None:
        return ""
    return str(value).strip().replace("\r\n", "\n").replace("\r", "\n")


def _rows(document, errors):
    if isinstance(document, dict):
        if "items" in document or "rows" in document:
            document = document.get("items", document.get("rows"))
        elif set(document).intersection((*HEADERS, "question", "number", "题号", "business_logic", "notes")):
            document = [document]
        else:
            document = [{HEADERS[0]: key, **(value if isinstance(value, dict) else {HEADERS[1]: value})}
                        for key, value in document.items()]
    if not isinstance(document, list):
        raise ValueError("请提供规则数组、问题与答案的对应表或 read 结果")
    for index, row in enumerate(document):
        if isinstance(row, str):
            row = {HEADERS[0]: row}
        if isinstance(row, (list, tuple)) and len(row) <= len(HEADERS) + 1:
            row = dict(zip((*HEADERS, "product_ids"), row))
        if not isinstance(row, dict):
            errors.append({"index": index, "error": "无法识别规则行，请提供配置问题、业务逻辑或特殊备注"})
            continue
        question = _text(row.get(HEADERS[0], row.get("question")))
        number = _text(row.get("题号", row.get("number", question)))
        if number.isdecimal() and 1 <= int(number) <= len(QUESTIONS):
            if not question or question == number:
                question = QUESTIONS[int(number) - 1]
        if not question and number:
            question = f"第 {number} 题"
        logic = _text(row.get(HEADERS[1], row.get("business_logic", row.get("answer"))))
        notes = _text(row.get(HEADERS[2], row.get("notes")))
        if not any((question, logic, notes)):
            if any(_text(v) for v in row.values()):
                errors.append({"index": index, "error": "此行没有可识别的问题或填写内容"})
            continue
        try:
            ids = products(row.get("product_ids") or row.get("商品ID") or row.get("平台商品ID") or row.get("c_id"))
        except ValueError as exc:
            errors.append({"index": index, "error": str(exc)})
            continue
        yield index + 2, row.get("id"), (question, logic, notes, "、".join(ids))


def _key(question):
    return question.strip().rstrip("?？").strip()


def _template(args):
    rows = [(q, "", "", "") for q in QUESTIONS]
    errors = []
    provided = args.rows or args.prefill
    if args.rows:
        rows = [row for _, _, row in _rows(load(args.rows), errors)]
    elif args.prefill:
        positions = {_key(q): n for n, q in enumerate(QUESTIONS)}
        for _, _, (question, logic, notes, ids) in _rows(load(args.prefill), errors):
            pos = positions.get(_key(question))
            if pos is None or any(rows[pos][1:]):
                rows.append((question, logic, notes, ids))
            else:
                rows[pos] = (rows[pos][0], logic, notes, ids)
    accepted = []
    for n, row in enumerate(rows, 2):
        for col, value in zip("ABCD", row):
            if len(value) > 32767 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", value):
                errors.append({"index": n - 2, "error": f"{col}{n} 超过 Excel 的 32767 字限制或含无法写入的控制字符"})
                if not args.rows and n - 2 < len(QUESTIONS):
                    accepted.append((QUESTIONS[n-2], "", "", ""))
                break
        else:
            accepted.append(row)
    rows = accepted
    output = write_template(args.xlsx, rows)
    filled = sum(bool(logic or notes) for _, logic, notes, _ in rows)
    summary = {"output": output, "rows": len(rows), "filled_rows": filled, "blank_template": not provided}
    if errors:
        summary["errors"] = errors
    return {"summary": summary, "errors": errors}, f"共 {len(rows)} 题，已填 {filled} 题\n已保存到 {output}"


def _read(path, sheet):
    if path != "-" and Path(path).suffix.lower() != ".json":
        return read_workbook(path, sheet)
    document = load(path)
    if isinstance(document, dict) and isinstance(document.get("items"), list):
        if all(isinstance(row, dict) and "status" in row and "question" in row
               for row in document["items"]):
            for index, row in enumerate(document["items"], 2):
                for field in ("business_logic", "notes", "issue"):
                    row.setdefault(field, "")
                row["id"] = str(row.get("id", f"row-{index}"))
            return document
    errors, items = [], []
    for i, reference, row in _rows(document, errors):
        item = intake_item(i, row)
        if reference is not None:
            item["id"] = str(reference)
        items.append(item)
    source = "-" if path == "-" else str(Path(path).expanduser().resolve())
    return {"schema_version": 1, "source_path": source, "source_sha256": digest(document),
            "items": items, "errors": errors}


def _sources(paths, sheet):
    if not paths:
        return {}
    if len(paths) == 1:
        return _read(paths[0], sheet)
    files, items, errors = [], [], []
    for index, path in enumerate(paths):
        try:
            part = _read(path, sheet)
            files.append({"path": part.get("source_path", path), "sha256": part.get("source_sha256")})
            items.extend({**row, "source_id": row["id"], "source_path": path,
                          "id": f"{index + 1}:{row['id']}"} for row in part["items"])
            errors.extend({**issue, "source_path": path} for issue in part.get("errors", []))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append({"index": index, "error": str(exc)})
    return {"schema_version": 1, "source_files": files, "source_sha256": digest(files),
            "items": items, "errors": errors}


def organize(intake):
    """Group identical evidence and flag different answers to the same question."""
    groups, variants, unfilled, issues = {}, {}, [], []
    for row in intake["items"]:
        if row.get("issue") or row["status"] == "needs_clarification":
            issues.append(row)
        elif row["status"] == "unfilled":
            unfilled.append(row)
        else:
            key = (_key(row["question"]), tuple(products(row.get("product_ids"))))
            logic, notes = row.get("business_logic", ""), row.get("notes", "")
            rule = groups.setdefault((key, logic, notes), {
                "question": row["question"], "business_logic": logic, "notes": notes,
                "source_ids": [], "source_evidence": [s for s in (logic, notes) if s],
            })
            if key[1]:
                rule["product_ids"] = list(key[1])
            rule["source_ids"].append(row["id"])
            variants.setdefault(key, set()).add((logic, notes))
    for (key, _, _), rule in groups.items():
        rule["status"] = "different_answers" if len(variants[key]) > 1 else "needs_model_review"
    return {"rules": list(groups.values()), "unfilled": unfilled, "issues": issues,
            "different_answers": sum(len(v) > 1 for v in variants.values())}


def _report(result):
    lines = ["# 知识库业务规则", ""]
    for rule in result["rules"]:
        flag = "（同题有不同填写）" if rule["status"] == "different_answers" else ""
        lines += [f"## {rule['question']}{flag}", "", rule["business_logic"]]
        if rule.get("product_ids"):
            lines += ["", "商品　" + "、".join(rule["product_ids"])]
        if rule["notes"]:
            lines += ["", "备注　" + rule["notes"]]
        lines += ["", "来源　" + "、".join(rule["source_ids"]), ""]
    for label, key in (("需要核对", "issues"), ("未填写", "unfilled")):
        if result[key]:
            lines += ["## " + label, ""]
            lines.extend(f"- {r['id']}　{r['question']}　{r.get('issue', '')}　"
                         f"{r.get('business_logic', '')}　{r.get('notes', '')}".rstrip()
                         for r in result[key])
            lines.append("")
    return "\n".join(lines)


def _execute(args):
    if hasattr(args, "scope") and not args.scope:
        args.scope = {"qa": [1], "custom": [3], "all": [1, 3]}.get(args.repository)
    if args.command in ("template", "prefill"):
        return _template(args)
    if args.command in ("read", "organize") or (args.command == "preview" and not args.plan):
        paths = args.input if args.command != "preview" else args.intake
        if not paths:
            raise ValueError("请提供 --input 业务表或 --plan 方案")
        result = _sources(paths, args.sheet)
    elif args.command in ("preview", "merge", "save", "apply", "check", "verify"):
        return _plan(args)
    else:
        return _online(args)
    items = result["items"]
    filled = sum(r["status"] == "needs_model_review" for r in items)
    empty = sum(r["status"] == "unfilled" for r in items)
    uncertain = len(items) - filled - empty
    summary = {"rows": len(items), "filled_rows": filled, "unfilled": empty, "needs_clarification": uncertain}
    if result.get("errors"):
        summary["errors"] = len(result["errors"])
    result["summary"] = summary
    desc = f"共 {len(items)} 题，已填 {filled} 题，未填 {empty} 题，待核对 {uncertain} 题"
    if args.command == "read":
        if not args.out and not args.json:
            for row in items:
                desc += "\n" + "　".join(filter(None, (row["id"], row["question"], row["business_logic"],
                                                       row["notes"], row["issue"])))
    else:
        grouped = organize(result)
        summary.update(rules=len(grouped["rules"]), different_answers=grouped.pop("different_answers"))
        result.update(grouped)
        desc += f"，整理出 {summary['rules']} 条规则，同题不同填写 {summary['different_answers']} 组"
        if args.markdown:
            summary["markdown"] = save(args.markdown, _report(result))
            desc += f"\n整理稿已保存到 {summary['markdown']}"
        elif not args.out and not args.json:
            desc += "\n" + _report(result)
    return result, desc


def main(argv=None):
    parser = Parser(prog="fuke init", description="知识库配置兼容入口。完整维护与调优命令见 fuke kb --help。")
    register(parser.add_subparsers(dest="command", required=True), legacy=True)
    return run(parser, argv, _execute)


def register(sub, *, legacy=False):
    form = sub.add_parser("template", help="生成 41 题空表或按给定规则制表")
    mode = form.add_mutually_exclusive_group()
    mode.add_argument("--rows", help="仅使用文件中的规则行（JSON）")
    mode.add_argument("--prefill", help="按题号或问题预填标准表（JSON）")
    pre = sub.add_parser("prefill", help="在 41 题表上预填答案，新增问题放在末尾")
    pre.add_argument("--input", "--rows", dest="prefill", required=True, help="规则文件（JSON）")
    pre.set_defaults(rows=None)
    for cmd in (form, pre):
        cmd.add_argument("-o", "--out", "--output", dest="xlsx", required=True, metavar="文件.xlsx")
    reader = sub.add_parser("read", help="读取三列原文并标出来源行、空白和异常")
    organize_cmd = sub.add_parser("organize", help="整理规则，汇合同题同答案的来源并标出差异")
    organize_cmd.add_argument("--markdown", help="另存可读的整理稿（.md）")
    for cmd in (reader, organize_cmd):
        cmd.add_argument("--input", "--intake", action="append", required=True, help="配置表 XLSX、规则 JSON 或读表结果")
        cmd.add_argument("--sheet", help="指定 Excel 工作表名")
        cmd.add_argument("-o", "--out", "--output", help="保存完整 JSON 结果")
    for name, help_text in (
        ("retrieve", "按问法、事件或场景编号查询候选和已有知识"),
        ("scene", "读取场景、条件和全部知识，可按编号或范围查询"),
        ("recall", "用原声问法检索，检查目标场景是否召回"),
        ("conditions", "离线查看订单阶段和子状态，给场景编号时读取现有条件"),
        ("products", "查看当前店铺商品或将平台编号解析成福客商品编号"),
        ("capabilities", "查询当前店铺知识库能力"),
        ("create", "新建自定义场景并回读"),
        ("preview", "离线预览方案和合并结果，也可整理原始业务表"),
        ("merge", "离线合并方案与场景快照，显示保存内容"),
        ("check", "离线检查方案、来源、候选及话术"),
        ("save", "保存方案，按场景合并、回读并核对召回"),
        ("apply", "兼容旧方案，默认离线核对，--apply 执行保存"),
        ("verify", "独立回读核对方案、执行记录或指定场景的知识"),
    ):
        if name == "apply" and not legacy:
            continue  # kb apply handles individual/batch edits; old init apply accepts a different plan.
        cmd = sub.add_parser(name, help=help_text, description=help_text)
        shop_options(cmd, None)
        if name in ("save", "create", "apply"):
            cmd._action_groups[-1].title = "店铺与登录（沿用 fuke 当前身份）"
        cmd.add_argument("--concurrency", type=_positive, default=DEFAULT_CONCURRENCY, help="并行请求数")
        if name in ("products", "create", "retrieve", "scene", "conditions", "recall"):
            cmd.add_argument("--params", type=_object, help="检索、商品列表或创建场景的附加 JSON 字段")
        cmd.add_argument("-o", "--out", "--output", help="保存完整结果，预览可直接填 .md")
        if name in ("retrieve", "scene", "recall", "conditions", "verify"):
            cmd.add_argument("--scene-id", action="append", type=int, help="场景编号，可重复")
            cmd.add_argument("--repository", choices=("qa", "custom", "all"), help="问答库、自定义库或全部")
            cmd.add_argument("--scope", action="append", type=int, help="直接指定后台知识库范围，可重复")
        if name in ("retrieve", "scene", "recall", "create", "products"):
            cmd.add_argument("--query", "--question", action="append", help="顾客原声问法或商品搜索词")
        if name in ("retrieve", "scene", "recall"):
            cmd.add_argument("--intents", "--input", help="检索意图 JSON")
            cmd.add_argument("--intake", action="append", help="来源表、读表结果，可重复")
            cmd.add_argument("--sheet", help="工作表名")
            cmd.add_argument("--special-event", help="商品链接事件填 product_link")
            cmd.add_argument("--event-title", help="指定实际的商品链接场景标题")
            cmd.add_argument("--capabilities", action="store_true", help="同时查询知识库能力")
        if name in ("retrieve", "products"):
            cmd.add_argument("--product-id", action="append", help="平台商品编号，可重复")
        if name in ("preview", "merge", "check", "save", "apply", "verify"):
            cmd.add_argument("--plan", help="方案、单项知识或预览 JSON")
            cmd.add_argument("--intake", "--input" if name == "preview" else "--source",
                             action="append", help="业务表或读表结果，可重复")
            if name != "preview":
                cmd.add_argument("--input", dest="plan", help="同 --plan")
            cmd.add_argument("--sheet", help="工作表名")
            cmd.add_argument("--retrieval", help="检索结果 JSON")
            cmd.add_argument("--scene", help="单个场景 JSON 或 scene 命令的结果")
            cmd.add_argument("--markdown", help="另存可读预览稿")
            if name in ("save", "apply", "verify"):
                cmd.add_argument("--journal", help="执行记录，用于续跑或单独验证")
                cmd.add_argument("--read-delays", help="保存未立即可见时，追加回读前等待的秒数，逗号分隔")
            if name in ("save", "apply"):
                cmd.add_argument("--apply", action="store_true", help="旧 apply 命令执行保存，save 已默认执行")
                cmd.add_argument("--dry-run", action="store_true", help="只做离线检查")
            if name == "verify":
                cmd.add_argument("--condition-id", type=int, help="按编号核对条件")
                cmd.add_argument("--content-id", type=int, help="按编号核对知识")
                cmd.add_argument("--content", help="核对知识完整正文")


def _positive(value):
    value = int(value)
    if value < 1:
        raise argparse.ArgumentTypeError("并行请求数需为正整数")
    return value


def _object(text):
    result = json.loads(text)
    if not isinstance(result, dict):
        raise argparse.ArgumentTypeError("请填写 JSON 对象")
    return result


def _online(args):
    from ._intake.service import ERRORS, Service

    cmd = args.command
    if cmd == "conditions" and not args.scene_id:
        stages = options(args.platform)
        description = "\n".join(f"{s['id']} {s['name']}　" +
                                "、".join(f"{v['id']} {v['name']}" for v in s["states"]) for s in stages)
        return {"summary": {"stages": len(stages)}, "stages": stages}, description
    if cmd in ("products", "capabilities", "create"):
        if cmd == "create" and not args.query:
            raise ValueError("请用 --question 指定新场景的首问")
        service = Service(args)
        result = {"context": service.context, "errors": []}
        if cmd == "capabilities":
            result["capabilities"] = service.capabilities()
            result["summary"] = {"capabilities": result["capabilities"]}
            return result, json.dumps(result["capabilities"], ensure_ascii=False, indent=2)
        if cmd == "products" and args.product_id:
            mapping, errors = service.resolve(args.product_id)
            result.update(product_bindings=mapping, errors=[{"product_id": k, "error": v} for k, v in errors.items()],
                          summary={"products": len(mapping), "errors": len(errors)})
            return result, "\n".join(f"{k}　对应福客商品 {v}" for k, v in mapping.items())
        rows = result["items"] = []
        for query in dict.fromkeys(args.query or [""]):
            try:
                if cmd == "products":
                    rows.extend(service.product_rows(query, args.params))
                else:
                    sid = service.create(query, args.params)
                    row = {"scene_id": sid, "scope": 3, "question": query, "status": "created"}
                    rows.append(row)
                    row["scene"] = service.scene(3, sid)
                    row["status"] = "verified"
            except ERRORS as exc:
                result["errors"].append({"error": str(exc), "query": query})
        result["summary"] = {"count": len(rows), "errors": len(result["errors"])}
        if cmd == "create" and len(rows) == 1:
            result["summary"]["scene_id"] = result["scene_id"] = rows[0]["scene_id"]
        return result, "\n".join(f"{r.get('id') or r.get('scene_id')}　{r.get('question') or r.get('c_id')}" for r in rows)
    return _retrieve(args)


def _retrieve(args):
    from ._intake.service import Service

    path = getattr(args, "intents", None)
    data = load(path) if path else []
    intents = data.get("items", [data]) if isinstance(data, dict) else data
    if not isinstance(intents, list):
        raise ValueError("请提供检索意图数组")
    ids = args.scene_id or []
    queries = getattr(args, "query", None) or []
    event = getattr(args, "special_event", None)
    if queries or ids or event or (not intents and args.command == "scene"):
        intent = {"utterances": queries, "scene_ids": ids, "all": args.command == "scene"}
        if event:
            intent.update(special_event=event, event_title=args.event_title)
        intents.append(intent)
    if getattr(args, "product_id", None):
        for intent in intents:
            if isinstance(intent, dict):
                intent.setdefault("product_ids", args.product_id)
    if not intents:
        raise ValueError("请提供 --query 顾客问法、--scene-id 场景编号或 --intents 文件")
    if args.command == "recall" and any(not i.get("utterances") and not i.get("query")
                                       and not i.get("special_event") for i in intents if isinstance(i, dict)):
        raise ValueError("普通召回需要顾客问法，只按编号读取可用 scene")
    source = _sources(getattr(args, "intake", None), getattr(args, "sheet", None))
    result = Service(args).retrieve(intents, source, args.scope or [1, 3], bool(path or getattr(args, "capabilities", False)),
                                    args.command == "recall")
    summary = result["summary"]
    if args.command == "recall":
        checks = [s for i in result["items"] for s in i["searches"] if "recalled" in s]
        summary.update(checked=len(checks), recalled=sum(bool(s["recalled"]) for s in checks))
    desc = f"检索 {summary['intents']} 组，共 {summary['searches']} 次查询"
    hits = []
    for item in result["items"]:
        for search in item["searches"]:
            hits.extend(search["candidates"])
            if not args.out and not args.json:
                desc += f"\n{search['utterance']}　范围 {search['scope']}　"
                desc += "、".join(str(r["id"]) for r in search["candidates"]) or "无结果"
                if "recalled" in search:
                    desc += "　命中" if search["recalled"] else "　未命中"
    if args.command in ("scene", "conditions"):
        from ._intake.conditions import conditions
        result["scenes"] = hits
        result["conditions"] = [c for scene in hits for c in conditions(scene)]
        summary.update(scenes=len(hits), conditions=len(result["conditions"]))
        if not args.out and not args.json:
            desc += "\n" + json.dumps(result["conditions"] if args.command == "conditions" else hits,
                                      ensure_ascii=False, indent=2)
    return result, desc


def _verify_scene(args):
    from ._intake.conditions import conditions, contents
    from ._intake.knowledge import canonical_content
    from ._intake.service import ERRORS, Service

    if not args.scene_id:
        raise ValueError("请给出 --scene-id、--plan 或 --journal")
    service = Service(args)
    items, errors = [], []
    for sid in args.scene_id:
        problems = []
        for scope in args.scope or [1, 3]:
            try:
                scene = service.scene(scope, sid)
                matches = [c for c in conditions(scene) if not args.condition_id or str(c["id"]) == str(args.condition_id)]
                rows = [r for c in matches for r in contents(c)
                        if (not args.content_id or str(r["id"]) == str(args.content_id))
                        and (not args.content or canonical_content(r.get("content", "")) == canonical_content(args.content))]
                if (args.condition_id and not matches) or ((args.content_id or args.content) and not rows):
                    raise ValueError("未回读到相符的条件或知识")
                items.append({"scope": scope, "scene_id": sid, "conditions": matches, "contents": rows, "verified": True})
                break
            except ERRORS as exc:
                problems.append(str(exc))
        else:
            errors.append({"scene_id": sid, "error": "，".join(problems)})
    return {"context": service.context, "items": items, "errors": errors,
            "summary": {"verified": len(items), "writes": 0, "errors": len(errors)}}, f"已回读核对 {len(items)} 个场景"


def _plan(args):
    from copy import deepcopy
    from ..knowledge.common import without_secrets
    from ._intake.conditions import scene_fingerprint
    from ._intake.execution import Execution, read_journal
    from ._intake.merge import preview
    from ._intake.plan import compile_plan, document, markdown
    from ._intake.service import Service, combine_targets

    verify = args.command == "verify"
    writing = (args.command == "save" or (args.command == "apply" and args.apply)) and not args.dry_run
    previous = read_journal(args.journal) if writing or verify else {}
    if verify and not previous and not args.plan:
        return _verify_scene(args)
    raw = load(args.plan) if args.plan else previous.get("plan")
    if raw is None:
        raise ValueError("请用 --plan 提供方案 JSON")
    raw = without_secrets(raw)
    plan = document(raw)
    if writing and plan.get("demo_only"):
        raise ValueError("该方案标注为仅供演示，可用 preview 查看")
    source = _sources(args.intake, args.sheet)
    retrieval = without_secrets(load(args.retrieval)) if args.retrieval else {}
    scene = without_secrets(load(args.scene)) if args.scene else None
    if scene and "items" in scene and "scenes" in scene:
        retrieval = scene
        scene = None
    if scene and "scene_id" in scene and len(scene.get("items", [])) == 1:
        scene = scene["items"][0].get("scene", scene)
    if scene and "scene" in scene:
        scene = scene["scene"]
    prior = raw if isinstance(raw, dict) and "plan" in raw else previous
    context = combine_targets(plan, retrieval, prior, scene or {}, {"context": {
        "shop_id": args.shop_id, "shop_name": args.shop, "platform": args.platform}})
    compiled = compile_plan(plan, source, retrieval, context)
    if prior and not source and not retrieval and prior.get("plan_sha256") == compiled["plan_sha256"]:
        built = prior.get("compiled") or prior.get("items")
        if isinstance(built, list):
            compiled["items"] = built
            compiled["errors"] = [issue for issue in prior.get("errors", []) if "index" in issue]
            compiled["warnings"] = prior.get("warnings", [])
    if scene:
        for item in compiled["items"]:
            route = item["route"]
            if route.get("scene_id") is not None and str(route["scene_id"]) == str(scene.get("id")):
                route.setdefault("scene_fingerprint", scene_fingerprint(scene))
    if not (verify or writing) or not compiled["items"]:
        result = preview(compiled, retrieval, scene)
        summary = result["summary"] = {"mode": "check_only", "ready": len(result["items"]), "writes": 0,
                                      "skipped": len(result["skipped"]), "errors": len(result["errors"]),
                                      "warnings": len(result["warnings"]), "batches": len(result["batches"])}
        desc = f"离线核对 {summary['ready']} 项，跳过 {summary['skipped']} 项，未写入"
        if args.out and Path(args.out).suffix.lower() in (".md", ".markdown"):
            args.markdown, args.out = args.out, None
        if args.markdown:
            summary["preview"] = save(args.markdown, markdown(result))
            if not args.out:
                summary["output"] = summary["preview"]
            desc += f"\n预览已保存到 {summary['preview']}"
        elif not args.out and not args.json:
            desc += "\n" + markdown(result)
        return result, desc
    if args.markdown:
        save(args.markdown, markdown(preview(deepcopy(compiled), retrieval, scene)))
    delays = [0.25, 0.75, 1.5]
    if args.read_delays is not None:
        delays = [float(v) for v in args.read_delays.split(",") if v.strip()]
    if any(not 0 <= delay < float("inf") for delay in delays):
        raise ValueError("追加回读间隔需为非负秒数")
    result = Execution(Service(args, context), compiled, previous, args.journal if writing else None, verify, delays).run()
    summary = result["summary"]
    if args.journal:
        summary["journal"] = str(Path(args.journal).expanduser().resolve())
    desc = f"店铺 {result['shop']['name']}　新建场景 {summary['created']}，提交条件 {summary['writes']}，回读通过 {summary['verified']}，复用 {summary['already_exists']}"
    for key, record in result["items"].items():
        desc += f"\n{key}　场景 {record.get('scene_id', '—')}　知识 {record.get('content_id', '—')}　{record['status']}"
    return result, desc


if __name__ == "__main__":
    raise SystemExit(main())
