"""智能体助手、表格知识、场景、回归与日志。"""
from itertools import zip_longest

from . import _bot_cli

from ._agent_open_cli import Parser, input_file, output_options, run
from ._agent_table import load_table


def _parser():
    root = Parser(prog="fuke agent", description="智能体、表格知识、场景与对话诊断。离线任务无需登录。")
    commands = root.add_subparsers(dest="command", required=True, metavar="命令")
    for action, aliases, title in (
        ("draft", ["preview-table"], "从 Excel、CSV 或 JSON 生成表格知识草稿"),
        ("check", ["missing"], "查缺列、空白单元格和字段说明缺项"),
        ("verify", ["verify-table"], "与已有导出核对。verify-table 不带导出文件时核对线上表格"),
    ):
        p = commands.add_parser(action, aliases=aliases, help=title, description=title)
        p.set_defaults(action=action)
        input_file(p, "源资料路径（.xlsx、.csv、.json），- 表示从标准输入读取 JSON")
        p.add_argument("--sheet", help="源 Excel 工作表名，默认第一张可见表")
        p.add_argument("--headers-json", help="按列顺序提供字段定义的 JSON 文件")
        if action == "check":
            p.add_argument("--required", "--field", action="append", default=[], metavar="列名",
                           help="检查指定列，可重复。省略时检查全部列")
            p.add_argument("--header-field", action="append", default=[], metavar="属性",
                           help="同时查字段属性缺项，如 description、unit，可重复")
        else:
            p.add_argument("--name", help="指定表名")
            p.add_argument("--description", help="指定表格说明")
        if action == "verify":
            _bot_cli.online(p)
            _bot_cli.table_target(p)
            p.add_argument("export", nargs="?", help="已有导出路径，也可用 --against 指定")
            p.add_argument("--against", "--export", help="已有导出的 Excel、CSV 或 JSON 路径")
            p.add_argument("--export-sheet", help="导出文件中的工作表名")
        output_options(p)
    _bot_cli.register(commands)
    return root


def _summary(table):
    return {**{k: table[k] for k in ("name", "sheet", "sheets") if k in table},
            "row_count": len(table["rows"]), "column_count": len(table["headers"]),
            "columns": [h["header_name"] for h in table["headers"]]}


def _check(table, args):
    info = _summary(table)
    required = list(dict.fromkeys(args.required))
    missing = [name for name in required if name not in info["columns"]]
    cells, attributes = [], []
    for j, header in enumerate(table["headers"]):
        name = header["header_name"]
        if required and name not in required:
            continue
        position = {"column": j + 1, "field": name}
        for key in args.header_field:
            value = header.get(key)
            if value is None or not str(value).strip():
                attributes.append({**position, "attribute": key})
        for i, row in enumerate(table["rows"], 1):
            if not row[j].strip():
                cells.append({**position, "row": i})
    ok = not (missing or cells or attributes or table["issues"])
    summary = {**info, "complete": ok, "missing_columns": missing, "missing_cell_count": len(cells),
               "missing_attribute_count": len(attributes), "issues": table["issues"]}
    result = {**summary, "missing_cells": cells, "missing_attributes": attributes}
    messages = [f"共 {info['row_count']} 行、{info['column_count']} 列，"
                + ("所查字段齐全。" if ok else f"缺 {len(missing)} 列、{len(cells)} 个值、{len(attributes)} 项字段属性。")]
    if missing:
        messages.append("缺少列 " + "、".join(missing))
    if not (args.out or args.json):
        messages.extend(f"数据第 {c['row']} 行第 {c['column']} 列“{c['field']}”为空。" for c in cells)
        messages.extend(f"第 {a['column']} 列“{a['field']}”缺少 {a['attribute']}。" for a in attributes)
    return result, summary, messages, int(not ok)


def _verify(expected, actual, save):
    left, right = _summary(expected), _summary(actual)
    changes = []
    # Generated IDs, sort keys and file names do not describe table contents.
    for key in ("name", "description"):
        if key in expected and key in actual and expected[key] != actual[key]:
            changes.append({"field": key, "expected": expected[key], "actual": actual[key]})
    for j, (want, got) in enumerate(zip_longest(expected["headers"], actual["headers"], fillvalue={}), 1):
        for key in ("header_name", "description", "data_type", "unit"):
            if key != "header_name" and key not in want:
                continue
            if want.get(key, "") != got.get(key, ""):
                changes.append({"column": j, "field": key, "expected": want.get(key), "actual": got.get(key)})
    cells = []
    for i, (want, got) in enumerate(zip_longest(expected["rows"], actual["rows"], fillvalue=[]), 1):
        for j, (a, b) in enumerate(zip_longest(want, got), 1):
            if a != b:
                cells.append({"row": i, "column": j, "expected": a, "actual": b})
    issues = (["源资料 " + m for m in expected["issues"]] + ["已有导出 " + m for m in actual["issues"]])
    ok = not (changes or cells or issues)
    summary = {"verified": ok, "expected": left, "actual": right, "issues": issues,
               "metadata_change_count": len(changes), "changed_cell_count": len(cells)}
    result = {**summary, "metadata_changes": changes, "changed_cells": cells}
    messages = [f"源资料 {left['row_count']} 行、{left['column_count']} 列，"
                f"已有导出 {right['row_count']} 行、{right['column_count']} 列。"]
    if changes or cells:
        messages.append(f"有 {len(changes)} 项表格或字段差异、{len(cells)} 个单元格差异。")
    else:
        messages.append("核对一致。" if ok else "可读内容相同，资料不完整，尚未核实。")
    if not save:
        labels = {"name": "表名", "description": "说明", "header_name": "列名",
                  "data_type": "数据类型", "unit": "单位"}
        for change in changes:
            column = f"第 {change['column']} 列" if "column" in change else ""
            messages.append(f"{column}{labels[change['field']]}不同。")
        messages.extend(f"数据第 {c['row']} 行第 {c['column']} 列不同。" for c in cells)
    return result, summary, messages, int(not ok)


def _execute(args):
    if getattr(args, "module", None):
        return _bot_cli.execute(args)
    if args.command == "verify-table" and not (args.against or args.export or (args.file and args.source)):
        args.action, args.module = "verify-online-table", "tables"
        return _bot_cli.execute(args)
    source = args.file or args.source
    if not source:
        raise ValueError("请提供资料文件路径。")
    table = load_table(source, name=getattr(args, "name", None), description=getattr(args, "description", None),
                       sheet=args.sheet, headers_json=args.headers_json, comparing=args.action == "verify")
    if args.action == "verify":
        export = args.against or args.export or (args.source if args.file else None)
        if not export:
            raise ValueError("请提供已有导出路径，如 fuke agent verify 草稿.json 导出.csv。")
        other = load_table(export, sheet=args.export_sheet, comparing=True)
        result, summary, messages, code = _verify(table, other, args.out or args.json)
        if "sheets" in other:
            messages.append(f"已有导出使用工作表“{other['sheet']}”，可用 --export-sheet 切换。")
    elif args.action == "check":
        result, summary, messages, code = _check(table, args)
    else:
        summary = {**_summary(table), "issues": table["issues"]}
        result = {**table, "row_count": summary["row_count"], "column_count": summary["column_count"]}
        messages = [f"草稿“{table['name']}”共 {summary['row_count']} 行、{summary['column_count']} 列。",
                    "字段 " + "、".join(summary["columns"])]
        if not args.out:
            messages.append("用 -o 草稿.json 保存，或用 --json 查看全部内容。")
        code = int(bool(table["issues"]))
    if "sheets" in table:
        messages.append(f"源资料使用工作表“{table['sheet']}”，可用 --sheet 切换。")
    messages.extend(summary["issues"])
    return result, summary, "\n".join(messages), code


def main(argv=None):
    return run(_parser(), argv, _execute)
