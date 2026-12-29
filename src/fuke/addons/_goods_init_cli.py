"""Shared I/O for the two local data tools."""
import argparse
import json
from pathlib import Path
import sys

from ..knowledge.common import ExportError


def load(path):
    try:
        raw = sys.stdin.read() if path == "-" else Path(path).expanduser().read_text(encoding="utf-8-sig")
        return json.loads(raw.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} 第 {exc.lineno} 行第 {exc.colno} 列 JSON 格式有误") from exc


def save(path, data):
    dest = Path(path).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    dest.write_text(text.rstrip("\n") + "\n", encoding="utf-8")
    return str(dest)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f"{self.prog} {message}")


def run(parser, argv, execute):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser.add_argument("--json", action="store_true", help="以 JSON 输出，指定 --out 时打印摘要")
    as_json = "--json" in argv
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    try:
        if not argv or argv == ["--json"]:
            parser.print_help()
            return 0
        args = parser.parse_args([s for s in argv if s != "--json"])
        args.json = as_json
        return execute_and_print(args, execute)
    except SystemExit as exc:  # argparse --help
        return int(exc.code or 0)
    except (ExportError, OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError) as exc:
        return print_error(exc, as_json)


def print_error(exc, as_json):
    if as_json:
        error = {"error": str(exc)}
        if hasattr(exc, "candidates"):
            error["candidates"] = exc.candidates
        print(json.dumps(error, ensure_ascii=False))
    else:
        print(f"未完成，{exc}", file=sys.stderr)
    return 1


def execute_and_print(args, execute):
    as_json = args.json
    result, description = execute(args)
    summary = dict(result["summary"])
    for issue in result.get("errors", []) + result.get("warnings", []):
        position = f"第 {issue['index']+1} 项" if "index" in issue else ""
        description += f"\n{position}　{issue.get('error') or issue.get('message')}"
    if getattr(args, "out", None):
        summary["output"] = save(args.out, result)
        description += f"\n已保存到 {summary['output']}"
    if as_json:
        print(json.dumps(summary if "output" in summary else result, ensure_ascii=False))
    else:
        print(description)
    return 1 if result.get("errors") else 0
