"""接待素材、Agent 写作、问答参考与推理知识。"""
from pathlib import Path

from ..knowledge.common import ExportError, without_secrets
from ._agent_open_cli import Parser, output_options, run
from ._author_io import ensure_path, read_data, save_json

ACTIONS = [
    ("collect", ["fetch-material", "prepare-material", "category-analysis"], "从对话或本地资料整理写知识所需的顾客问法"),
    ("list-agents", [], "列出店铺现有智能体"),
    ("agent-detail", ["fetch-agents"], "读取指定或全部智能体提示词和引用"),
    ("fetch-tables", [], "读取表格结构、列说明和数据行"),
    ("draft", ["generate", "build"], "用接待摘要或业务说明生成六段式 Agent 候选"),
    ("pack", ["locate-build", "build-report"], "生成 Agent 配置、意图定位和资料缺口工作簿"),
    ("locate", ["locate-prep"], "提取问答场景和条件，整理意图候选与反查结果"),
    ("gap", ["table-gap", "table-gap-analyze"], "核对参数、表头、缺失表和待补列"),
    ("audit", ["audit-category"], "交叉核对表格、现有 Agent 和买家问法"),
    ("matrix", ["build-matrix"], "比较智能体职责、引用与原提示词"),
    ("check", ["check-prompt", "evaluate"], "检查平台用语、表格变量与六维评分"),
    ("reason", ["reasoning"], "整理推理分支，生成或转换待办与分隔标签"),
    ("reference", ["qa"], "整理问答与自定义知识，起草新内容或维护既有知识"),
    ("options", [], "查看可用语料范围、归类参考和店铺资料字段"),
    ("import", ["import-reviewed"], "从已选行或已有知识资料制作导入文件"),
]
ONLINE = {"collect", "list-agents", "agent-detail", "fetch-tables"}
REFERENCE = {"reference", "import", "options"}
ANALYSIS = {"pack", "gap", "audit", "matrix", "locate"}


def _parser():
    root = Parser(prog="fuke author", description="写作和整理本地资料无需登录。查店铺时复用当前身份。")
    commands = root.add_subparsers(dest="action", required=True, metavar="动作")
    for name, aliases, label in ACTIONS:
        p = commands.add_parser(name, aliases=aliases, help=label, description=label)
        p.set_defaults(command=name, kind=None, xlsx=None)
        p.add_argument("source", nargs="?", help="本地资料文件，- 表示标准输入 JSON")
        p.add_argument("--input", "-f", "--from-records", "--agent-pack", "--pack", "--corpus", "--agents",
                       help="本地资料路径，也可以直接写文件名")
        p.add_argument("--sheet", help="读取指定工作表")
        p.add_argument("--platform", help="目标平台代码或名称")
        p.add_argument("--output-dir", "--work-dir", help="保存业务文件的目录")
        output_options(p)
        if name in ONLINE:
            for flag, hint in (("profile", "身份别名"), ("env", "环境名、前缀或地址"), ("home", "本机配置目录"),
                               ("api-version", "接口版本"), ("customer", "员工代办的负责人")):
                p.add_argument("--" + flag, help=hint)
            p.add_argument("--base-url", "--origin")
            p.add_argument("--type", "--role", dest="role", help="center 客户，admin 员工")
            p.add_argument("--customer-id", type=int, help="客户主账号")
            p.add_argument("--shop", "--shop-name")
            p.add_argument("--shop-id", type=int)
            p.add_argument("--timeout", type=float, default=60)
            p.add_argument("--page-size", type=int, default=100, help="读取分页大小")
            p.add_argument("--params", help="额外查询参数 JSON 对象或文件")
            if name == "agent-detail":
                p.add_argument("--agent-id", action="append", default=[])
            if name == "fetch-tables":
                p.add_argument("--table-id", action="append", default=[])
        if name in {"collect", "draft"}:
            p.add_argument("--day", "--days", action="append", default=[], dest="days", help="可重复或以逗号分隔")
            p.add_argument("--start", "--start-date", help="开始日期 YYYY-MM-DD")
            p.add_argument("--end", "--end-date", help="结束日期 YYYY-MM-DD")
            p.add_argument("--scope", default="", help="供写作者理解的语义范围说明")
            p.add_argument("--focus-type", help="category 或 product")
            p.add_argument("--focus")
            p.add_argument("--product", help="商品标题或编号包含的文字")
            p.add_argument("--product-id", help="精确平台商品编号")
            p.add_argument("--keyword", action="append", help="问法包含任一给定词，可重复")
            p.add_argument("--categories", help="品类与标题关键词映射 JSON")
            p.add_argument("--sample-size", type=int, help="可按商品轮流取样，不影响完整明细")
            p.add_argument("--blindspot-sample-size", type=int, help="单独抽取未发送和兜底记录")
            p.add_argument("--batch-size", type=int, help="把取样记录按指定行数分批另存")
        if name in {"collect", "draft", "audit", "matrix"} | REFERENCE:
            p.add_argument("--category", help="品类或行业类目")
        if name in {"draft", "collect", "audit", "matrix", "gap", "pack"}:
            p.add_argument("--xlsx", help="另存 Excel 工作簿")
        if name in {"draft"} | ANALYSIS:
            p.add_argument("--table-name", action="append", default=[], help="拟引用的表名，可重复")
            p.add_argument("--field", action="append", default=[], help="查询字段，可重复")
            p.add_argument("--tables", "--tables-json", "--table-knowledge", action="append", default=[],
                           help="表格知识 JSON、Excel、CSV 或目录，可重复")
            p.add_argument("--gap-input", help="各意图所需参数和目标表 JSON")
            p.add_argument("--table-gap", help="复用 gap 结果 JSON")
            p.add_argument("--kb", "--kb-xlsx", help="知识导出、快照或场景字典")
            p.add_argument("--mapping", help="Agent 给出的多对多语义定位 JSON")
            p.add_argument("--existing", "--coverage", help="现有智能体详情 JSON")
            p.add_argument("--csv-dir", help="每张补充后的参数表另存为 CSV")
        if name in {"audit", "matrix"}:
            p.add_argument("--records", help="接待记录文件")
            p.add_argument("--aliases", help="字段与顾客说法的映射 JSON")
            p.add_argument("--key", help="检查该列是否有重复值")
            p.add_argument("--broad-fields", type=int, default=5, help="按声明列数估算综合引用的起点")
        if name == "check":
            p.add_argument("--kind", choices=("agent", "reason"), help="默认按推理标签识别")
            p.add_argument("--text", help="直接提供提示词")
        if name == "reason":
            p.add_argument("--format", choices=("init", "legacy"), default="init", help="init 用 [sep]，legacy 用 {分隔符}")
            p.add_argument("--todo", help="待办标记，例如 {待办@默认}")
            p.add_argument("--text", help="直接提供推理正文")
            p.add_argument("--text-out", help="另存可粘贴的正文")
        if name in REFERENCE:
            p.add_argument("--mode", choices=("reference", "import"))
            p.add_argument("--shop-profile", help="店铺资料卡 JSON，可含 facts 和 replies")
            p.add_argument("--subcategory", help="指定二级类目")
            p.add_argument("--match-mode", choices=("strict", "broad"), default="strict",
                           help="broad 在没有指定二级类目语料时可援引主类资料")
            p.add_argument("--tone", help="自然口语、标准客服、亲和电商或简洁专业")
            p.add_argument("--content-mode", choices=("sanitized-reference", "zero-source"),
                           default="sanitized-reference", help="zero-source 保留问题，答案留空")
            if name != "import":
                p.add_argument("--supplements", action="store_true", help="按需补充类目问题，未提供资料时另含通用问法")
            p.add_argument("--review-file", help="审核表路径")
            p.add_argument("--status", action="append", help="按审核状态选行，可重复")
            p.add_argument("--list-options", action="store_true")
            p.add_argument("--list-subcategories", metavar="类目")
            for opt in ("qa-limit", "custom-limit", "qa-per-scene", "custom-per-scene"):
                p.add_argument("--" + opt, type=int, help="本次指定取用条数，省略则全取")
    return root


def _business(args):
    name = args.command
    if name in REFERENCE:
        from ._author_reference import reference, import_rows
        if name == "import" or args.mode == "import":
            return import_rows(args)
        return reference(args)
    if args.input:
        data = without_secrets(read_data(args.input, args.sheet))
    elif getattr(args, "text", None):
        data = args.text
    elif name in ONLINE:
        from ._author_material import fetch
        data = fetch(args)
    elif name in {"gap", "audit", "matrix", "locate"}:
        data = {}
    else:
        raise ValueError("请用 --input 提供本地资料，或直接填写文件名。")
    if name == "collect":
        from ._author_material import collect
        return collect(args, data)
    if name in ONLINE:
        if isinstance(data, list):
            key = {"list-agents": "agents", "agent-detail": "details", "fetch-tables": "tables"}[name]
            data = {key: data}
        if args.output_dir:
            filename = {"list-agents": "agent_list", "agent-detail": "agent_details", "fetch-tables": "tables"}[name]
            data["file"] = save_json(Path(args.output_dir) / (filename + ".json"), data)
        return data
    if name == "reason":
        from ._author_writing import reason
        result = reason(data, args)
        if args.text_out or args.output_dir:
            path = ensure_path(args.text_out or Path(args.output_dir) / "推理知识.txt")
            path.write_text(result["text"] + "\n", encoding="utf-8")
            result["file"] = str(path)
        return result
    if name == "check":
        from ._author_writing import inspect
        return inspect(data, args)
    if name == "draft":
        from ._author_writing import draft
        data = draft(data, args)
        if args.output_dir:
            data["file"] = save_json(Path(args.output_dir) / "agent_pack.json", data)
        if not args.xlsx and not args.csv_dir:
            return data
    from ._author_analysis import analyze
    result = analyze(data, args)
    if name == "draft":
        return {**data, "xlsx": result.get("xlsx"), "csv": result.get("csv", {}),
                "findings": result["findings"], "issues": result["issues"]}
    return result


def _execute(args):
    args.input = args.input or args.source
    if args.output_dir and not args.input:
        defaults = {"draft": "scope_material.json", "pack": "agent_pack.json",
                    "matrix": "agent_details.json", "audit": "agent_details.json",
                    "locate": "agent_pack.json", "gap": "agent_pack.json"}
        if args.action == "prepare-material":
            defaults["collect"] = "material.json"
        source = Path(args.output_dir).expanduser() / defaults.get(args.command, "")
        if source.is_file():
            args.input = str(source)
    if args.action == "prepare-material" and not args.input:
        raise ValueError("请指定本地素材 --input，或提供含 material.json 的 --work-dir。")
    if args.out and args.out.lower().endswith(".xlsx") and args.command in {"collect", "pack", "draft", "audit", "matrix", "gap"}:
        args.xlsx, args.out = args.out, None
    if args.command == "reason" and args.out and args.out.lower().endswith((".txt", ".md")):
        args.text_out, args.out = args.out, None
    if args.command in ("pack", "audit", "matrix") and not args.xlsx and (args.output_dir or not args.out):
        filename = {"pack": "Agent配置", "audit": "品类体检", "matrix": "智能体对照"}[args.command]
        args.xlsx = str(Path(args.output_dir or "exports") / (filename + ".xlsx"))
    try:
        result = _business(args)
    except ExportError as e:
        error = {"error": str(e)}
        if hasattr(e, "candidates"):
            error["candidates"] = e.candidates
        args.out = None
        return error, error, "", 1
    except (TypeError, KeyError, AttributeError, IndexError) as e:
        raise ValueError(f"请核对 {args.command} 的资料结构或接口返回字段（{type(e).__name__}）。") from e
    if args.output_dir and args.command in ("locate", "gap", "check"):
        label = {"locate": "locate_feed", "gap": "table_gap", "check": "prompt_check"}[args.command]
        result["file"] = save_json(Path(args.output_dir) / (label + ".json"), result)
    summary = {k: v for k, v in result.items() if k in ("files", "xlsx", "file", "csv", "count", "counts", "record_count",
               "issues", "error_count", "warn_count", "blind_count", "kb_scene_count", "delivery_state_counts")}
    for key in ("agents", "details", "tables", "blocks", "checks"):
        if key in result:
            summary[key + "_count"] = len(result[key])
    if not args.out and not args.json and any(k in summary for k in ("files", "file", "xlsx")):
        result = summary
    return result, summary, "", int(bool(result.get("issues")))


def main(argv=None):
    return run(_parser(), argv, _execute)
