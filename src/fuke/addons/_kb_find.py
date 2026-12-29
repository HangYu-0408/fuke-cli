"""Search exported shop data or stdin. Offsets are Unicode code point indexes."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

from ._ops_files import read, save


def values(data, path=""):
    if isinstance(data, dict):
        for key, row in data.items():
            yield from values(row, f"{path}.{key}" if path else key)
    elif isinstance(data, list):
        for i, row in enumerate(data, 1):
            yield from values(row, f"{path}[{i}]")
    elif data is not None:
        yield path, str(data)


def search(data, pattern, field=None):
    for path, text in values(data):
        if field and not any(path == f or path.endswith("." + f) for f in field):
            continue
        spans = [m.span() for m in pattern.finditer(text) if m.start() < m.end()]
        if spans:
            yield {"位置":path, "原文":text, "命中":len(spans),
                   "高亮":pattern.sub(lambda m:"【" + m[0] + "】" if m[0] else "", text), "区间":spans}


def register(parser):
    parser.add_argument("keyword")
    parser.add_argument("source", nargs="?", default="-", help="默认从标准输入读取。支持 JSON、CSV、Excel 和纯文本")
    parser.add_argument("--field", action="append")
    parser.add_argument("--sheet")
    parser.add_argument("--regex", action="store_true")
    parser.add_argument("--case-sensitive", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("-o", "--out")


def show(args):
    try:
        if Path(args.source).suffix.lower() in (".xlsx", ".csv"):
            data = read(args.source, args.sheet)
        else:
            text = sys.stdin.read() if args.source == "-" else Path(args.source).read_text(encoding="utf-8-sig")
            try:
                data = json.loads(text.lstrip("\ufeff"))
            except ValueError:
                data = text.splitlines()
        pattern = re.compile(args.keyword if args.regex else re.escape(args.keyword),
                             0 if args.case_sensitive else re.IGNORECASE)
        hits = list(search(data, pattern, args.field))
        result = {"count":len(hits), "occurrences":sum(h["命中"] for h in hits), "items":hits}
        if args.out:
            result["output"] = save(args.out, result)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            for hit in hits:
                print(hit["位置"], hit["高亮"])
            print(f"匹配 {len(hits)} 项，命中 {result['occurrences']} 次")
        return 0
    except (OSError, ValueError, re.error) as exc:
        print(json.dumps({"status":"error", "message":str(exc)}, ensure_ascii=False))
        return 2
