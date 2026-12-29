"""Adapted from the Agent assistant's table_input. Only read saved cell values."""
from __future__ import annotations

import csv
import io
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from ._agent_open_cli import read_json


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _header(item):
    result = dict(item) if isinstance(item, dict) else {}
    title = (item.get("header_name") or item.get("name")) if isinstance(item, dict) else item
    result["header_name"] = _text(title).strip()
    if "description" in result:
        result["description"] = _text(result["description"])
    return result


def _table(headers, rows, schema, issues):
    """Keep unmatched data and flag ambiguous positions instead of truncating cells."""
    if not isinstance(rows, list) or not isinstance(headers, list):
        raise ValueError("请提供表头 headers 和数据行 rows 数组，或一组按列名填写的记录。")
    columns = [_header(h) for h in headers]
    while columns and not any(columns[-1].values()):
        columns.pop()
    names = [h["header_name"] for h in columns]
    known = set(names)
    result = []
    for i, row in enumerate(rows, 1):
        if (isinstance(row, dict) and isinstance(row.get("cell_value"), (list, dict))
                and "cell_value" not in known):
            row = row["cell_value"]
            if isinstance(row, list) and headers and len(row) != len(headers):
                issues.append(f"数据第 {i} 行导出了 {len(row)} 个单元格，表头共 {len(headers)} 列。")
        if isinstance(row, dict):
            for key in row:
                if key not in known:
                    columns.append(_header(key))
                    names.append(key)
                    known.add(key)
                    if headers:
                        issues.append(f"数据第 {i} 行的“{key}”不在原表头中，已补在末尾。")
            row = [row.get(n) for n in names]
        if not isinstance(row, list):
            issues.append(f"数据第 {i} 行缺少单元格列表，已保留该行位置。")
            row = [row]
        cells = [_text(x) for x in row]
        while len(cells) > len(columns) and not cells[-1]:
            cells.pop()
        result.append(cells)
    width = max(len(columns), max(map(len, result), default=0))
    columns.extend(_header("") for _ in range(width - len(columns)))
    if schema is not None:
        if not isinstance(schema, list):
            raise ValueError("--headers-json 请提供字段数组或带 headers 的对象。")
        if width and len(schema) != width:
            issues.append(f"字段定义共 {len(schema)} 列，资料共 {width} 列，已按顺序对应，保留其余列。")
        for index, spec in enumerate(schema):
            if index >= width:
                columns.append(_header(spec))
            elif isinstance(spec, dict) and not {"name", "header_name"} & spec.keys():
                columns[index].update(spec)
            else:
                columns[index] = _header(spec)
    if not columns:
        raise ValueError("没有可识别的列，请检查表头或工作表。")
    seen = set()
    for i, column in enumerate(columns, 1):
        name = column["header_name"]
        if not name:
            issues.append(f"第 {i} 列缺少表头名称。")
        elif name in seen:
            issues.append(f"第 {i} 列表头“{name}”重名。")
        seen.add(name)
    for row in result:
        row.extend([""] * (len(columns) - len(row)))
    return columns, result


def _relation_id(node):
    return next((v for k, v in node.attrib.items() if k.endswith("}id")), "")


def _relations(z, part):
    parent, filename = posixpath.split(part)
    path = posixpath.join(parent, "_rels", filename + ".rels")
    if path not in z.namelist():
        return {}
    return {r.get("Id"): r.get("Target", "") for r in ET.fromstring(z.read(path))}


def _address(ref):
    m = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?([1-9]\d*)", ref)
    if not m:
        raise ValueError(f"单元格位置 {ref} 无法识别，请另存为标准 xlsx。")
    col = 0
    for c in m[1].upper():
        col = col * 26 + ord(c) - 64
    if col > 16384:
        raise ValueError(f"单元格位置 {ref} 超出 Excel 列范围。")
    return int(m[2]), col - 1


def _rich(node):
    if node is None:
        return ""
    parts = []
    for child in node:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "t":
            parts.append(child.text or "")
        elif tag == "r":
            parts.append(child.findtext("{*}t", ""))
    return "".join(parts)


def _cell(cell, strings):
    kind, ref = cell.get("t", "n"), cell.get("r", "")
    value = cell.findtext("{*}v", "")
    formula = cell.find("{*}f")
    if kind == "e":
        raise ValueError(f"{ref} 有公式错误，请在 Excel 中检查并保存。")
    if formula is not None:
        # A literal hyperlink has a known target even when no cached result is stored.
        link = re.match(r'\s*=?\s*(?:_xlfn\.)?HYPERLINK\(\s*"(https?://[^"]+)"\s*[,;)]',
                        formula.text or "", re.I)
        if link:
            return link[1]
        if not value and kind != "str":
            raise ValueError(f"{ref} 的公式没有可读的计算结果，请用 Excel 重新计算并保存或粘贴为值。")
    if kind == "inlineStr":
        return _rich(cell.find("{*}is"))
    if kind == "s":
        if not value.isdecimal() or int(value) >= len(strings):
            raise ValueError(f"{ref} 引用的共享文字不存在，请另存工作簿后重试。")
        return strings[int(value)]
    if kind == "b" and value:
        return "TRUE" if value == "1" else "FALSE"
    if kind == "n" and value:
        try:
            number = Decimal(value)
            if not number.is_finite():
                raise InvalidOperation
            # Outside the Excel numeric range keep the original exponent notation.
            return format(number, "f") if abs(number.adjusted()) <= 308 else value
        except InvalidOperation:
            raise ValueError(f"{ref} 的数字格式异常，请改为文本并确认原值。") from None
    return value


def _xlsx(path, sheet, info, issues):
    workbook = "xl/workbook.xml"
    with ZipFile(path) as z:
        sheets = ET.fromstring(z.read(workbook)).findall("{*}sheets/{*}sheet")
        candidates = [s for s in sheets if s.get("name") == sheet] if sheet is not None else [
            s for s in sheets if s.get("state", "visible") == "visible"]
        if sheet is None and not candidates:
            candidates = sheets
        if not candidates:
            names = "、".join(s.get("name", "") for s in sheets)
            raise ValueError(f"请用 --sheet 指定要处理的工作表名称。可用工作表有 {names}。")
        info["sheet"] = candidates[0].get("name")
        if len(candidates) > 1:
            info["sheets"] = [s.get("name") for s in candidates]
        part = _relations(z, workbook)[_relation_id(candidates[0])]
        part = posixpath.normpath(posixpath.join("xl", part)).lstrip("/")
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            strings = [_rich(x) for x in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("{*}si")]
        root = ET.fromstring(z.read(part))
        rels = _relations(z, part)
    grid = {}
    for i, row in enumerate(root.findall("{*}sheetData/{*}row"), 1):
        row_number = int(row.get("r", i))
        col = -1
        for cell in row.findall("{*}c"):
            if cell.get("r"):
                row_number, col = _address(cell.get("r"))
            else:
                col += 1
            try:
                value = _cell(cell, strings)
            except ValueError as exc:
                issues.append(str(exc))
                value = ""
            if value or cell.find("{*}f") is not None or cell.get("t") == "e":
                grid.setdefault(row_number, {})[col] = value
    if not grid:
        raise ValueError("工作表没有数据，请检查表头或选择其他工作表。")
    header = min(grid)
    for link in root.findall("{*}hyperlinks/{*}hyperlink"):
        target = rels.get(_relation_id(link), "")
        if not target.lower().startswith(("http://", "https://")):
            continue
        row, col = _address(link.get("ref", "").split(":")[0])
        if row <= header:
            continue
        label = grid.get(row, {}).get(col, "")
        if label.lower().startswith(("http://", "https://")) and label != target:
            issues.append(f"{link.get('ref')} 显示的网址和实际链接不一致，已保留显示值。")
            continue
        if not label or re.search(r"链接|网址|URL|link", grid[header].get(col, ""), re.I):
            grid.setdefault(row, {})[col] = target
    return [[line.get(i, "") for i in range(max(line) + 1)] for _, line in sorted(grid.items())]


def _csv(path):
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gb18030")
        except UnicodeDecodeError:
            raise ValueError("CSV 编码无法识别，请另存为 UTF-8 CSV。") from None
    try:
        return [r for r in csv.reader(io.StringIO(text, newline="")) if any(r)]
    except csv.Error as exc:
        raise ValueError(f"CSV 读取失败，请检查引号和分隔符。{exc}") from None


def _snapshot(path, issues):
    # Parsing decimal literals as text preserves prices such as 12.30.
    raw = read_json(path, parse_float=str)
    if isinstance(raw, dict) and "data" in raw and not {"rows", "cell_data"} & raw.keys():
        raw = raw["data"]
    if isinstance(raw, list):
        if raw and isinstance(raw[0], list):
            return {}, raw[0], raw[1:]
        return {}, [], raw
    if not isinstance(raw, dict):
        raise ValueError("表格 JSON 应包含 headers 和 rows，或是记录数组。")
    meta = raw.get("table")
    if isinstance(meta, dict):
        raw = {**meta, **raw}
    rows = raw.get("rows", raw.get("cell_data"))
    headers = raw.get("headers", [])
    if isinstance(headers, str):
        headers = json.loads(headers)
    if isinstance(rows, list):
        count = raw.get("count")
        query = raw.get("query")
        page = raw.get("page", query.get("page") if isinstance(query, dict) else None)
        if count is not None and str(count) != str(len(rows)):
            issues.append(f"导出标有 {count} 行，文件内有 {len(rows)} 行，可能只导出了一页。")
        elif str(page).isdecimal() and int(page) > 1:
            issues.append(f"导出标有第 {page} 页，无法确认是否包含前面的数据。")
    if isinstance(raw.get("issues"), list):
        issues.extend(map(str, raw["issues"]))
    return raw, headers, rows


def load_table(path, *, name=None, description=None, sheet=None, headers_json=None, comparing=False):
    path = Path(path).expanduser()
    suffix = path.suffix.lower()
    info, meta, issues = {}, {}, []
    if suffix == ".json" or str(path) == "-":
        meta, headers, rows = _snapshot(path, issues)
    elif suffix in {".xlsx", ".csv"}:
        try:
            grid = _xlsx(path, sheet, info, issues) if suffix == ".xlsx" else _csv(path)
        except (BadZipFile, ET.ParseError, KeyError, RuntimeError):
            raise ValueError("无法读取工作簿，请检查文件是否损坏或加密，并另存为标准 xlsx。") from None
        if not grid:
            raise ValueError("请提供首行含业务表头的资料。")
        headers, rows = grid[0], grid[1:]
    else:
        raise ValueError("请使用 .xlsx、.csv 或 .json 表格资料。")
    schema = read_json(headers_json) if headers_json else None
    if isinstance(schema, dict):
        schema = schema.get("headers")
        if schema is None:
            raise ValueError("字段文件中未找到 headers。")
    columns, rows = _table(headers, rows, schema, issues)
    title = name if name is not None else meta.get("name") or meta.get("table_name")
    desc = description if description is not None else meta.get("description")
    # A local file name is not evidence of the name in the shop.
    if title is not None or not comparing:
        info["name"] = _text(title if title is not None else ("表格知识" if str(path) == "-" else path.stem)).strip()
    if desc is not None or not comparing:
        info["description"] = _text(desc)
    return {**info, "headers": columns, "rows": rows, "issues": list(dict.fromkeys(issues))}
