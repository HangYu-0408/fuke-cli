"""Read operational lists, preserve account identifiers, export tabular results."""
from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import sys
from xml.sax.saxutils import escape, quoteattr
import zipfile

from ._agent_table import _csv, _xlsx
from ..knowledge.xlsx_writer import _column


def read(path, sheet=None):
    file = Path(path).expanduser()
    suffix = file.suffix.lower()
    if suffix in (".csv", ".xlsx", ".md"):
        if suffix == ".xlsx":
            issues = []
            grid = _xlsx(file, sheet, {}, issues)
            if issues:
                raise ValueError("；".join(issues))
        elif suffix == ".csv":
            grid = _csv(file)
        else:
            grid = [[f.strip() for f in line.strip().strip("|").split("|")]
                    for line in file.read_text(encoding="utf-8-sig").splitlines()
                    if "|" in line and not re.fullmatch(r"[\s|:-]+", line)]
        if not grid:
            return []
        headers = [h.strip() for h in grid[0]]
        return [{k: v for k, v in zip(headers, line) if k and v != ""} for line in grid[1:]]
    source = sys.stdin.read() if path == "-" else file.read_text(encoding="utf-8-sig")
    return json.loads(source.lstrip("\ufeff"))


def records(path, sheet=None):
    data = read(path, sheet)
    if isinstance(data, dict):
        for key in ("items", "entries", "operations", "rows", "accounts"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    if not isinstance(data, list):
        raise ValueError("输入需要提供记录或记录列表。")
    return data


def value(item):
    if item is None:
        return ""
    return json.dumps(item, ensure_ascii=False) if isinstance(item, (list, dict)) else str(item)


def workbook(path, headers, lines, title):
    """Use the assignment template styles; create a single sheet of arbitrary width."""
    from tempfile import TemporaryDirectory
    from ._init_workbook import NS, write_template

    cells, links, rels = [], [], []
    for n, line in enumerate([headers, *lines], 1):
        row = []
        for idx, text in enumerate(map(value, line), 1):
            ref = _column(idx) + str(n)
            style = 1 if n == 1 else 2
            if n > 1 and text.lower().startswith(("https://", "http://")):
                style = 3
                index = len(links) + 1
                links.append(f'<hyperlink ref="{ref}" r:id="rId{index}"/>')
                rels.append(f'<Relationship Id="rId{index}" Type="{NS["r"]}/hyperlink" '
                            f'Target={quoteattr(text)} TargetMode="External"/>')
            row.append(f'<c r="{ref}" s="{style}" t="inlineStr"><is>'
                       f'<t xml:space="preserve">{escape(text)}</t></is></c>')
        cells.append(f'<row r="{n}">{"".join(row)}</row>')
    sheet = (f'<worksheet xmlns="{NS["s"]}" xmlns:r="{NS["r"]}"><cols>'
             f'<col min="1" max="{max(1, len(headers))}" width="26" customWidth="1"/></cols>'
             f'<sheetData>{"".join(cells)}</sheetData>')
    if links:
        sheet += f'<hyperlinks>{"".join(links)}</hyperlinks>'
    with TemporaryDirectory() as folder:
        sample = write_template(Path(folder) / "base.xlsx", [])
        with zipfile.ZipFile(sample) as base:
            parts = {n: base.read(n).decode() for n in base.namelist()}
    parts["xl/workbook.xml"] = parts["xl/workbook.xml"].replace("知识库配置表", escape(title))
    parts["xl/worksheets/sheet1.xml"] = sheet + "</worksheet>"
    if links:
        parts["xl/worksheets/_rels/sheet1.xml.rels"] = (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(rels) + "</Relationships>")
        style = parts["xl/styles.xml"].replace('<fonts count="2">', '<fonts count="3">')
        style = style.replace("</fonts>", '<font><u val="single"/><color rgb="FF0000FF"/></font></fonts>')
        style = style.replace('<cellXfs count="3">', '<cellXfs count="4">')
        style = style.replace("</cellXfs>", '<xf numFmtId="0" fontId="2" fillId="0" borderId="1" xfId="0" '
                              'applyFont="1" applyAlignment="1" applyBorder="1"><alignment horizontal="center" '
                              'vertical="center" wrapText="1"/></xf></cellXfs>')
        parts["xl/styles.xml"] = style
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as dest:
        for name, data in parts.items():
            dest.writestr(name, data)


def save(path, result):
    dest = Path(path).expanduser()
    dest.parent.mkdir(exist_ok=True, parents=True)
    if dest.suffix.lower() in (".xlsx", ".csv"):
        data = result.get("items", result.get("accounts", [result]))
        if not isinstance(data, list):
            data = [data]
        items = [r if isinstance(r, dict) else {"value": r} for r in data]
        headers = list(dict.fromkeys(k for r in items for k in r)) or ["结果"]
        table = [[value(r.get(h)) for h in headers] for r in items]
        if dest.suffix.lower() == ".csv":
            with dest.open("w", newline="", encoding="utf-8-sig") as f:
                csv.writer(f).writerows([headers, *table])
        else:
            workbook(dest, headers, table, "运营明细")
    else:
        dest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(dest.resolve())
