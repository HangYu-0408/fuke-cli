"""写手模块的本地资料读写。编号和业务正文一律保留为文本。"""
import csv
import json
import re
import unicodedata
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from ._agent_open_cli import read_json
from ._agent_table import load_table


def string(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "、".join(map(string, value))
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def pick(row, *names, default=""):
    for key in names:
        if row.get(key) not in (None, "", []):
            return row[key]
    return default


def many(value):
    return value if isinstance(value, list) else ([] if value in (None, "") else [value])


def unique(items):
    return list(dict.fromkeys(s for s in items if s))


def objects(data, *keys):
    if isinstance(data, dict):
        for key in keys:
            if key in data:
                data = data[key]
                break
    return [r for r in many(data) if isinstance(r, dict)]


def sheet_names(path):
    try:
        with ZipFile(path) as z:
            return [s.get("name") for s in ET.fromstring(z.read("xl/workbook.xml")).findall("{*}sheets/{*}sheet")]
    except (BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError(f"无法读取工作簿 {path}") from exc


def read_data(path, sheet=None):
    path = Path(path).expanduser()
    if path.suffix.lower() in (".csv", ".xlsx"):
        data = load_table(path, sheet=sheet)
        names = [h["header_name"] for h in data["headers"]]
        return [dict(zip(names, row)) for row in data["rows"]]
    if path.suffix.lower() in (".txt", ".md"):
        return path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in (".jsonl", ".ndjson"):
        return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    return read_json(path)


def ensure_path(path):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def save_json(path, value):
    ensure_path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(path)


def save_csv(path, rows, headers):
    with ensure_path(path).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, headers, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


def grid(rows, headers):
    return [headers] + [[r.get(h, "") for h in headers] for r in rows]


# Minimal Open XML workbook, independent of the knowledge-export template.
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def sheet_title(title, existing):
    name = re.sub(r"[\[\]:*?/\\]", "_", _ILLEGAL.sub("", title)).strip("' ") or "资料"
    candidate = name[:31].rstrip("'")
    i = 1
    while candidate.casefold() in {s.casefold() for s in existing}:
        i += 1
        suffix = f"_{i}"
        candidate = name[:31-len(suffix)] + suffix
    return candidate


def _column(n):
    s = ""
    while n:
        n, digit = divmod(n - 1, 26)
        s = chr(65 + digit) + s
    return s


def _styles():
    fonts = ['<font><sz val="11"/><name val="Calibri"/></font>',
             '<font><b/><sz val="11"/><name val="Calibri"/></font>',
             '<font><u/><color rgb="FF0563C1"/><sz val="11"/></font>']
    edge = "".join(f'<{side} style="thick"/>' for side in ("left", "right", "top", "bottom"))
    xfs = "".join(
        f'<xf numFmtId="0" fontId="{font}" fillId="{fill}" borderId="1" xfId="0" applyFont="1" '
        'applyFill="1" applyAlignment="1" applyBorder="1"><alignment horizontal="center" '
        'vertical="center" wrapText="1"/></xf>' for font, fill in [(0, 0), (1, 2), (2, 0)])
    return (f'<styleSheet xmlns="{_MAIN}"><fonts count="3">{"".join(fonts)}</fonts>'
            '<fills count="3"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid">'
            '<fgColor rgb="FFDAE9F7"/><bgColor indexed="64"/></patternFill></fill></fills>'
            f'<borders count="2"><border/><border>{edge}</border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            f'<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>{xfs}</cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def _width(text):
    return max((sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line)
                for line in text.splitlines()), default=0)


def _write_sheet(z, index, rows, dropdown=None):
    rows = [[_ILLEGAL.sub("", string(v)) for v in row] for row in rows]
    widths = {}
    for row in rows:
        for i, val in enumerate(row, 1):
            widths[i] = min(68, max(widths.get(i, 10), _width(val) + 4))
    cols = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in widths.items())
    parts = [f'<worksheet xmlns="{_MAIN}" xmlns:r="{_REL}"><sheetViews><sheetView workbookViewId="0">'
             '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
             f'</sheetView></sheetViews><cols>{cols}</cols><sheetData>']
    links = []
    for r, row in enumerate(rows, 1):
        parts.append(f'<row r="{r}">')
        for i, val in enumerate(row, 1):
            ref = _column(i) + str(r)
            style = 2 if r == 1 else 1
            if r > 1 and re.fullmatch(r"https?://\S+", val, re.I):
                links.append((ref, val))
                style = 3
            parts.append(f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">'
                         f'{escape(val)}</t></is></c>')
        parts.append("</row>")
    parts.append("</sheetData>")
    if rows and rows[0]:
        parts.append(f'<autoFilter ref="A1:{_column(len(rows[0]))}{len(rows)}"/>')
    if dropdown and len(rows) > 1:
        col, values = dropdown
        parts.append(f'<dataValidations count="1"><dataValidation type="list" allowBlank="1" '
                     f'sqref="{col}2:{col}{len(rows)}"><formula1>"{escape(values)}"</formula1>'
                     '</dataValidation></dataValidations>')
    if links:
        parts.append("<hyperlinks>")
        rel = []
        for ref, url in links:
            parts.append(f'<hyperlink ref="{ref}" r:id="r{ref}"/>')
            rel.append(f'<Relationship Id="r{ref}" Type="{_REL}/hyperlink" Target={quoteattr(url)} TargetMode="External"/>')
        parts.append("</hyperlinks>")
        z.writestr(f"xl/worksheets/_rels/sheet{index}.xml.rels",
                   f'<Relationships xmlns="{_PKG}">{"".join(rel)}</Relationships>')
    parts.append("</worksheet>")
    z.writestr(f"xl/worksheets/sheet{index}.xml", "".join(parts))


def workbook(path, sheets, dropdowns=None):
    titles, rels, types = {}, [], []
    with ZipFile(ensure_path(path), "w", compression=ZIP_DEFLATED) as z:
        z.writestr("_rels/.rels", f'<Relationships xmlns="{_PKG}"><Relationship Id="r1" '
                   f'Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/styles.xml", _styles())
        for i, (name, rows) in enumerate(sheets.items(), 1):
            title = sheet_title(name, titles)
            titles[title] = f'<sheet name={quoteattr(title)} sheetId="{i}" r:id="r{i}"/>'
            rels.append(f'<Relationship Id="r{i}" Type="{_REL}/worksheet" Target="worksheets/sheet{i}.xml"/>')
            types.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{_MIME}worksheet+xml"/>')
            _write_sheet(z, i, rows, (dropdowns or {}).get(name))
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}">'
                   f'<sheets>{"".join(titles.values())}</sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{_PKG}">{"".join(rels)}'
                   f'<Relationship Id="style" Type="{_REL}/styles" Target="styles.xml"/></Relationships>')
        z.writestr("[Content_Types].xml",
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   f'<Override PartName="/xl/workbook.xml" ContentType="{_MIME}sheet.main+xml"/>'
                   f'<Override PartName="/xl/styles.xml" ContentType="{_MIME}styles+xml"/>{"".join(types)}</Types>')
    return str(path)
