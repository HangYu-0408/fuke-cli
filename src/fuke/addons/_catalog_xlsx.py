"""标准库商品工作簿。长文本分列保存，编号保留前导零，链接无需公式。"""
from __future__ import annotations

from copy import deepcopy
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZIP_DEFLATED, ZipFile

from ..knowledge.deletion_report import _BAD_XML, _NS, _STYLES, _column

PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml"


def styles():
    root = ET.fromstring(_STYLES)
    fonts, formats = root.find("{*}fonts"), root.find("{*}cellXfs")
    font = deepcopy(fonts[0])
    ET.SubElement(font, f"{{{_NS}}}u")
    ET.SubElement(font, f"{{{_NS}}}color", rgb="FF0563C1")
    fonts.append(font)
    fonts.set("count", str(len(fonts)))
    link = deepcopy(formats[0])
    link.set("fontId", str(len(fonts) - 1))
    link.set("applyFont", "1")
    formats.append(link)
    numeric = deepcopy(formats[0])
    numeric.set("numFmtId", "0")
    formats.append(numeric)
    formats.set("count", str(len(formats)))
    for edge in root.findall('.//{*}border/*[@style]'):
        edge.set("style", "thick")
    return ET.tostring(root, encoding="utf-8")


def pieces(value):
    text = _BAD_XML.sub("", "" if value is None else str(value))
    # Excel 每格最多容纳 32767 个 UTF-16 单元。
    raw = text.encode("utf-16-le")
    while len(raw) > 65534:
        part = raw[:65534].decode("utf-16-le", errors="ignore")
        yield part
        raw = raw[len(part.encode("utf-16-le")):]
    yield raw.decode("utf-16-le")


def worksheet(package, index, rows):
    rows = iter(rows)
    headers = next(rows)
    cells, lengths = [], [1] * len(headers)
    for row in rows:
        chunks = [list(pieces(v)) for v in row]
        lengths = [max(n, len(parts)) for n, parts in zip(lengths, chunks)]
        cells.append(chunks)
    names = [[name] + [f"{name}（续{i}）" for i in range(1, n)] for name, n in zip(headers, lengths)]
    widths = [min(56, max(16, 6 + len(title) * 2)) for titles in names for title in titles]
    numeric_columns = {i for i, title in enumerate((name for group in names for name in group), 1)
                       if title in ("热度名次", "近7日咨询热度", "关联商品数")}
    links, relations = [], []
    with package.open(f"xl/worksheets/sheet{index}.xml", "w") as stream:
        def emit(text):
            stream.write(text.encode("utf-8"))

        emit(f'<worksheet xmlns="{_NS}" xmlns:r="{REL}"><cols>')
        for i, width in enumerate(widths, 1):
            emit(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>')
        emit('</cols><sheetData>')
        for r, row in enumerate([names, *cells], 1):
            emit(f'<row r="{r}">')
            col = 0
            for parts, count in zip(row, lengths):
                for value in parts + [""] * (count - len(parts)):
                    col += 1
                    ref, style = f"{_column(col)}{r}", int(r == 1)
                    if r > 1 and col in numeric_columns and value.isascii() and value.isdigit() and len(value) <= 15:
                        emit(f'<c r="{ref}" s="3"><v>{value}</v></c>')
                        continue
                    if r > 1 and len(parts) == 1 and value.lower().startswith(("http://", "https://")) and not any(
                            c.isspace() for c in value):
                        style = 2
                        links.append(f'<hyperlink ref="{ref}" r:id="r{ref}"/>')
                        relations.append(f'<Relationship Id="r{ref}" Type="{REL}/hyperlink" '
                                         f'TargetMode="External" Target={quoteattr(value)}/>')
                    emit(f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">'
                         f'{escape(value)}</t></is></c>')
            emit('</row>')
        emit('</sheetData>')
        if links:
            emit('<hyperlinks>' + ''.join(links) + '</hyperlinks>')
        emit('</worksheet>')
    if relations:
        package.writestr(f"xl/worksheets/_rels/sheet{index}.xml.rels",
                         f'<Relationships xmlns="{PKG}">{"".join(relations)}</Relationships>')


def workbook(path, sheets):
    names, rels, types = [], [], []
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as package:
        package.writestr("_rels/.rels", f'<Relationships xmlns="{PKG}"><Relationship Id="r1" '
                         f'Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        package.writestr("xl/styles.xml", styles())
        for i, (name, rows) in enumerate(sheets.items(), 1):
            names.append(f'<sheet name={quoteattr(name)} sheetId="{i}" r:id="r{i}"/>')
            part = f'worksheets/sheet{i}.xml'
            rels.append(f'<Relationship Id="r{i}" Type="{REL}/worksheet" Target="{part}"/>')
            types.append(f'<Override PartName="/xl/{part}" ContentType="{MIME}.worksheet+xml"/>')
            worksheet(package, i, rows)
        package.writestr("xl/workbook.xml", f'<workbook xmlns="{_NS}" xmlns:r="{REL}"><sheets>'
                         + "".join(names) + '</sheets></workbook>')
        package.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{PKG}">{"".join(rels)}'
                         f'<Relationship Id="styles" Type="{REL}/styles" Target="styles.xml"/></Relationships>')
        package.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Default Extension="xml" ContentType="application/xml"/>'
                         f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}.sheet.main+xml"/>'
                         f'<Override PartName="/xl/styles.xml" ContentType="{MIME}.styles+xml"/>{"".join(types)}</Types>')
