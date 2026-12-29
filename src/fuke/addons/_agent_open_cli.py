"""Small shared command-line helpers for agent and open."""
import argparse
import json
from pathlib import Path
import sys


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f"{self.prog} {message}")


def input_file(parser, title):
    parser.add_argument("source", nargs="?", help=title)
    parser.add_argument("-f", "--file", "--input", help=title + "，也可直接写路径")


def output_options(parser):
    parser.add_argument("-o", "--out", "--output", help="将完整结果保存为 UTF-8 JSON")
    parser.add_argument("--json", action="store_true", help="输出 JSON，保存文件时输出摘要")


def read_json(path, **options):
    if not path:
        raise ValueError("请提供 JSON 文件，可用 -f - 从标准输入读取。")
    if str(path) == "-":
        raw = getattr(sys.stdin, "buffer", sys.stdin).read()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8-sig")
    else:
        raw = Path(path).expanduser().read_text(encoding="utf-8-sig")
    try:
        return json.loads(raw.lstrip("\ufeff"), **options)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} 的 JSON 格式有误，第 {exc.lineno} 行第 {exc.colno} 列。") from None


def run(parser, argv, execute):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    argv = list(sys.argv[1:] if argv is None else argv)
    parser.add_argument("--json", action="store_true", help="输出 JSON，也可写在子命令后")
    as_json = "--json" in argv
    try:
        if not argv or argv == ["--json"]:
            parser.print_help()
            return 0
        args = parser.parse_args(argv)
        args.json = as_json
        result, summary, message, code = execute(args)
        if args.out:
            path = Path(args.out).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                            encoding="utf-8")
            result = {**summary, "file": str(path)}
            message = f"{message}\n已保存到 {path}".lstrip()
        if as_json:
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        elif message:
            print(message)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return code
    except SystemExit as exc:  # argparse --help
        return int(exc.code or 0)
    except (OSError, ValueError, RuntimeError, EOFError, OverflowError) as exc:
        reason = f"找不到文件 {exc.filename}" if isinstance(exc, FileNotFoundError) else str(exc)
        if as_json:
            print(json.dumps({"error": reason}, ensure_ascii=False))
        else:
            print(f"未完成，{reason}", file=sys.stderr)
        return 1
