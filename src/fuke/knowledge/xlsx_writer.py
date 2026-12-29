"""Write mapped export rows into the bundled workbook using only the stdlib.

The original workbook is the package base. Only selected business sheets are
written; the original instructions and existing formatting are preserved.
This module knows nothing about account sessions or knowledge-source mapping.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
import re
import tempfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr
import zipfile

from .common import ExportError

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NSMAP = {"m": _NS}
_SHEET = "xl/worksheets/sheet1.xml"
_AGENT_SHEET = "xl/worksheets/sheet3.xml"
_AGENT_SHEET_NAME = "关联Agent知识"
_WORKBOOK = "xl/workbook.xml"
_RELATIONSHIPS = "xl/_rels/workbook.xml.rels"
_CONTENT_TYPES = "[Content_Types].xml"
_STYLES = "xl/styles.xml"
_DEFAULT_TEMPLATE = Path(__file__).resolve().parents[1] / "assets" / "导入模板.xlsx"
_GOODS = re.compile(r"[0-9]+(?:\n[0-9]+)*\Z")
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_COLUMN_COUNT = 11


def _column(index: int) -> str:
    """Return a one-based Excel column name."""
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _text(value: str) -> bytes:
    # XML normalizes literal CR; an entity preserves both CRLF and lone CR.
    return escape(value, {'"': "&quot;", "'": "&apos;"}).replace("\r", "&#13;").encode("utf-8")


def _inline_cell(reference: str, value: str, style: int | None = None) -> bytes:
    style_attribute = f' s="{style}"' if style is not None else ""
    return (
        f'<c r="{reference}" t="inlineStr"{style_attribute}><is><t xml:space="preserve">'.encode()
        + _text(value)
        + b"</t></is></c>"
    )


def _validate_rows(rows: list[list[str]], column_count: int = 11) -> tuple[dict[int, int], int]:
    if not isinstance(rows, list):
        raise ExportError("导出数据必须是由数据行组成的列表。")
    if len(rows) > 1_048_575:
        raise ExportError("数据行数超过 Excel 上限 1048575 行。")
    wrapped: dict[int, int] = {}
    max_ids = 0
    for row_number, row in enumerate(rows, 2):
        if not isinstance(row, list) or len(row) != column_count:
            raise ExportError(f"第 {row_number} 行必须恰好包含 {column_count} 列。")
        for column_number, value in enumerate(row, 1):
            reference = f"{_column(column_number)}{row_number}"
            if not isinstance(value, str):
                raise ExportError(f"单元格 {reference} 必须是文本，空值请使用空字符串。")
            if _INVALID_XML.search(value):
                raise ExportError(f"单元格 {reference} 含有 Excel 无法保存的非法 XML 字符。")
            if len(value.encode("utf-16-le")) // 2 > 32_767:
                raise ExportError(f"单元格 {reference} 超过 Excel 的 32767 字符上限。")
        goods_index = 4 if column_count == 12 else 3
        goods = row[goods_index]
        if _GOODS.fullmatch(goods):
            count = goods.count("\n") + 1
            if count > 100:
                raise ExportError(f"单元格 {_column(goods_index + 1)}{row_number} 有 {count} 个商品ID，超过每格 100 个的上限，请先拆分数据行。")
            max_ids = max(max_ids, count)
            if count > 1:
                wrapped[row_number] = min(409, 15 * count)
    return wrapped, max_ids


def _required_match(pattern: bytes, data: bytes, label: str) -> re.Match[bytes]:
    match = re.search(pattern, data, re.S)
    if match is None:
        raise ExportError(f"导入模板缺少可识别的{label}，请使用 Skill 内附的原始模板。")
    return match


def _read_cells(package: zipfile.ZipFile, part: str) -> tuple[ET.Element, dict[str, str]]:
    strings: list[str] = []
    if "xl/sharedStrings.xml" in package.namelist():
        strings = ["".join(item.itertext()) for item in ET.fromstring(package.read("xl/sharedStrings.xml"))]
    root = ET.fromstring(package.read(part))
    values: dict[str, str] = {}
    for cell in root.findall("m:sheetData/m:row/m:c", _NSMAP):
        kind = cell.get("t")
        value_node = cell.find("m:v", _NSMAP)
        if kind == "s":
            value = strings[int(value_node.text)] if value_node is not None and value_node.text else ""
        elif kind == "inlineStr":
            inline = cell.find("m:is", _NSMAP)
            value = "".join(inline.itertext()) if inline is not None else ""
        else:
            value = value_node.text if value_node is not None and value_node.text else ""
        values[cell.attrib["r"]] = value
    return root, values


def _serialize_style(element: ET.Element) -> bytes:
    """Serialize same-namespace style elements without changing old XML."""
    name = element.tag.rsplit("}", 1)[-1]
    attributes = "".join(f" {key}={quoteattr(value)}" for key, value in element.attrib.items())
    children = b"".join(_serialize_style(child) for child in element)
    text = _text(element.text) if element.text else b""
    return f"<{name}{attributes}>".encode() + text + children + f"</{name}>".encode()


def _add_wrap_style(source_styles: bytes, needed: bool) -> tuple[bytes, int | None, bytes]:
    styles = ET.fromstring(source_styles)
    cell_styles = styles.find("m:cellXfs", _NSMAP)
    if cell_styles is None or len(cell_styles) < 2:
        raise ExportError("导入模板缺少原始正文或表头样式。")
    if not needed:
        return source_styles, None, b""
    style_id = len(cell_styles)
    new_style = copy.deepcopy(cell_styles[0])
    new_style.set("applyAlignment", "true")
    alignment = new_style.find("m:alignment", _NSMAP)
    if alignment is None:
        alignment = ET.SubElement(new_style, f"{{{_NS}}}alignment")
    alignment.set("wrapText", "true")
    addition = _serialize_style(new_style)
    if b"</cellXfs>" not in source_styles:
        raise ExportError("导入模板样式结构无法识别。")
    changed = source_styles.replace(b"</cellXfs>", addition + b"</cellXfs>", 1)
    changed, count = re.subn(
        rb'(<cellXfs\b[^>]*\bcount=")\d+(")',
        lambda match: match.group(1) + str(style_id + 1).encode() + match.group(2),
        changed,
        count=1,
    )
    if count != 1:
        raise ExportError("导入模板样式计数无法识别。")
    return changed, style_id, addition


def _prepare_sheet(source_sheet: bytes, rows: list[list[str]], wrapped: dict[int, int], wrap_style: int | None, kind: str = 'qa') -> tuple[bytes, dict]:
    root = ET.fromstring(source_sheet)
    original_rows = root.findall("m:sheetData/m:row", _NSMAP)
    if len(original_rows) != 1 or original_rows[0].get("r") != "1":
        raise ExportError("导入模板第一张表必须仅含原始表头，不能含已有正文。")
    old_cells = original_rows[0].findall("m:c", _NSMAP)
    if [cell.get("r") for cell in old_cells] != [f"{_column(index)}1" for index in range(1, 11)]:
        raise ExportError("导入模板必须包含 A:J 的原始 10 列表头。")
    if any(cell.get("s") != "1" for cell in old_cells):
        raise ExportError("导入模板表头样式与内附原始模板不一致。")
    header = _required_match(rb'<row\b[^>]*\br="1"[^>]*>.*?</row>', source_sheet, "首行表头").group(0)
    offset = 2 if kind == 'custom' else 1
    shifted_header = re.sub(
        rb'(\br=")([A-Z]+)(1")',
        lambda match: match.group(1) + _column(ord(match.group(2).decode()) - 64 + offset).encode() + match.group(3),
        header,
    )
    first_heading = '顾客问法' if kind == 'custom' else '场景'
    column_count = 12 if kind == 'custom' else 11
    added_headings = _inline_cell("A1", first_heading, 1)
    if kind == 'custom':
        added_headings += _inline_cell('B1', '关键词组', 1)
    new_header = re.sub(rb"(<row\b[^>]*>)", lambda match: match.group(1) + added_headings, shifted_header, count=1)
    columns = _required_match(rb"<cols>.*?</cols>", source_sheet, "列宽配置").group(0)
    first_column = _required_match(rb'<col\b(?=[^>]*\bmin="1")(?=[^>]*\bmax="1")[^>]*>.*?</col>', columns, "第一列宽度").group(0)
    shifted_columns = re.sub(
        rb'(\b(?:min|max)=")(\d+)(")',
        lambda match: match.group(1) + str(int(match.group(2)) + offset).encode() + match.group(3),
        columns,
    )
    added_columns = first_column
    if kind == 'custom':
        added_columns += re.sub(rb'(\b(?:min|max)=")1(")', rb'\g<1>2\2', first_column)
    new_columns = shifted_columns.replace(b"<cols>", b"<cols>" + added_columns, 1)
    view = _required_match(rb'<sheetView\b[^>]*>.*?</sheetView>', source_sheet, "工作表视图").group(0)
    opening = _required_match(rb'<sheetView\b[^>]*>', view, "视图配置").group(0)
    # Only the freeze/selection controls change; retain every other view setting.
    new_view = re.sub(rb'<pane\b[^>]*(?:/>|>.*?</pane>)|<selection\b[^>]*(?:/>|>.*?</selection>)', b'', view, flags=re.S)
    frozen = (b'<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"></pane>'
              b'<selection pane="bottomLeft" activeCell="A2" sqref="A2"></selection>')
    new_view = new_view.replace(opening, opening + frozen, 1)
    goods_column = 5 if kind == 'custom' else 4
    data_rows: list[bytes] = []
    for row_number, row in enumerate(rows, 2):
        height = f' ht="{wrapped[row_number]}" customHeight="1"' if row_number in wrapped else ""
        cells = b"".join(
            _inline_cell(f"{_column(column_number)}{row_number}", value, wrap_style if column_number == goods_column and row_number in wrapped else None)
            for column_number, value in enumerate(row, 1)
        )
        data_rows.append(f'<row r="{row_number}"{height}>'.encode() + cells + b"</row>")
    addition = b"".join(data_rows)
    changed = source_sheet.replace(header, new_header, 1).replace(columns, new_columns, 1).replace(view, new_view, 1)
    if b"</sheetData>" not in changed:
        raise ExportError("导入模板数据区无法识别。")
    changed = changed.replace(b"</sheetData>", addition + b"</sheetData>", 1)
    dimension = _required_match(rb'(<dimension\b[^>]*\bref=")([^"]*)(")', source_sheet, "工作表范围").group(2)
    changed, count = re.subn(
        rb'(<dimension\b[^>]*\bref=")[^"]*(")',
        lambda match: match.group(1) + f"A1:{_column(column_count)}{len(rows) + 1}".encode() + match.group(2),
        changed,
        count=1,
    )
    if count != 1:
        raise ExportError("导入模板工作表范围无法识别。")
    return changed, {"header": header, "new_header": new_header, "columns": columns, "new_columns": new_columns, "view": view, "new_view": new_view, "addition": addition, "dimension": dimension, 'kind': kind, 'column_count': column_count}


def _sheet_metadata(template: zipfile.ZipFile, specs: list[dict]) -> dict[str, bytes]:
    """Rename the first business tab and append only the selected extra tabs."""
    workbook = template.read(_WORKBOOK)
    relationships = template.read(_RELATIONSHIPS)
    content_types = template.read(_CONTENT_TYPES)
    original_sheets = ET.fromstring(workbook).find('m:sheets', _NSMAP)
    if (original_sheets is None or len(original_sheets) != 2 or
            [s.get('name') for s in original_sheets] != ['导入模板', '模板使用说明']):
        raise ExportError('导入模板的工作表结构与内附原始模板不一致。')
    if specs[0]['name'] != '导入模板':
        first_tag = _required_match(rb'<sheet\b[^>]*\bsheetId="1"[^>]*>', workbook, '首表注册').group(0)
        renamed = re.sub(rb'\bname="[^"]*"',
                         lambda _: b'name=' + quoteattr(specs[0]['name']).encode('utf-8'), first_tag, count=1)
        workbook = workbook.replace(first_tag, renamed, 1)
    numeric_ids = [int(item.get('Id')[3:]) for item in ET.fromstring(relationships)
                   if re.fullmatch(r'rId[0-9]+', item.get('Id', ''))]
    next_relation = max(numeric_ids, default=0) + 1
    next_sheet_id = max(int(s.get('sheetId', '0')) for s in original_sheets) + 1
    for offset, spec in enumerate(specs[1:]):
        relation_id = f'rId{next_relation + offset}'
        sheet_id = next_sheet_id + offset
        part = spec['part']
        if part in template.namelist():
            raise ExportError('导入模板已有待新增的工作表文件。')
        additions = {
            _WORKBOOK: (b'</sheets>',
                        (f'<sheet name={quoteattr(spec["name"])} sheetId="{sheet_id}" '
                         f'r:id="{relation_id}"></sheet>').encode('utf-8')),
            _RELATIONSHIPS: (b'</Relationships>',
                             (f'<Relationship Id="{relation_id}" Target="{part.removeprefix("xl/")}" '
                              'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"></Relationship>').encode()),
            _CONTENT_TYPES: (b'</Types>',
                             (f'<Override PartName="/{part}" '
                              'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"></Override>').encode()),
        }
        values = {_WORKBOOK: workbook, _RELATIONSHIPS: relationships, _CONTENT_TYPES: content_types}
        for name, (closing, addition) in additions.items():
            if values[name].count(closing) != 1:
                raise ExportError('导入模板工作表注册结构无法识别。')
            values[name] = values[name].replace(closing, addition + closing, 1)
        workbook, relationships, content_types = (values[_WORKBOOK], values[_RELATIONSHIPS], values[_CONTENT_TYPES])
    changed = {_WORKBOOK: workbook, _RELATIONSHIPS: relationships, _CONTENT_TYPES: content_types}
    return {part: content for part, content in changed.items() if content != template.read(part)}


def _verify_sheet(template: zipfile.ZipFile, delivered: zipfile.ZipFile, part: str,
                  rows: list[list[str]], wrapped: dict[int, int],
                  wrap_style: int | None, changes: dict[str, bytes]) -> None:
    restored = delivered.read(part)
    if changes["addition"]:
        restored = restored.replace(changes["addition"], b"", 1)
    restored = restored.replace(changes["new_header"], changes["header"], 1).replace(changes["new_columns"], changes["columns"], 1)
    restored = restored.replace(changes["new_view"], changes["view"], 1)
    restored = re.sub(rb'(<dimension\b[^>]*\bref=")[^"]*(")', lambda match: match.group(1) + changes["dimension"] + match.group(2), restored, count=1)
    if restored != template.read(_SHEET):
        raise ExportError("导出校验失败：已有工作表格式发生意外变化。")
    root, values = _read_cells(delivered, part)
    _, old_values = _read_cells(template, _SHEET)
    column_count = changes['column_count']
    first_header = '顾客问法' if changes['kind'] == 'custom' else '场景'
    expected_headers = [first_header] + [old_values[f"{_column(index)}1"] for index in range(1, 11)]
    if changes['kind'] == 'custom':
        expected_headers.insert(1, '关键词组')
    if [values.get(f"{_column(index)}1", "") for index in range(1, column_count + 1)] != expected_headers:
        raise ExportError(f"导出校验失败：{column_count} 列表头不一致。")
    pane = root.find('m:sheetViews/m:sheetView/m:pane', _NSMAP)
    if pane is None or pane.attrib != {'ySplit': '1', 'topLeftCell': 'A2', 'activePane': 'bottomLeft', 'state': 'frozen'}:
        raise ExportError("导出校验失败：表头未正确冻结。")
    goods_column = 5 if changes['kind'] == 'custom' else 4
    data_rows = root.findall("m:sheetData/m:row", _NSMAP)
    if len(data_rows) != len(rows) + 1 or root.find("m:dimension", _NSMAP).get("ref") != f"A1:{_column(column_count)}{len(rows) + 1}":
        raise ExportError("导出校验失败：数据行数或工作表范围不一致。")
    if root.findall(".//m:f", _NSMAP):
        raise ExportError("导出校验失败：正文中出现了意外的公式。")
    for row_number, row in enumerate(rows, 2):
        xml_row = data_rows[row_number - 1]
        expected_row_attrs = {"r": str(row_number)}
        if row_number in wrapped:
            expected_row_attrs.update(ht=str(wrapped[row_number]), customHeight="1")
        if xml_row.attrib != expected_row_attrs:
            raise ExportError(f"导出校验失败：第 {row_number} 行格式不一致。")
        if len(xml_row) != column_count:
            raise ExportError(f"导出校验失败：第 {row_number} 行列数不一致。")
        for column_number, (value, cell) in enumerate(zip(row, xml_row), 1):
            ref = f"{_column(column_number)}{row_number}"
            attributes = {"r": ref, "t": "inlineStr"}
            if column_number == goods_column and row_number in wrapped:
                attributes["s"] = str(wrap_style)
            if cell.attrib != attributes or values.get(ref, "") != value:
                raise ExportError(f"导出校验失败：单元格 {ref} 的内容或格式不一致。")


def _verify_package(template: zipfile.ZipFile, temporary_path: Path, specs: list[dict],
                    wrap_style: int | None, new_style: bytes, metadata: dict[str, bytes]) -> dict:
    with zipfile.ZipFile(temporary_path) as delivered:
        expected_parts = template.namelist() + [spec['part'] for spec in specs[1:]]
        if expected_parts != delivered.namelist():
            raise ExportError("导出校验失败：工作簿文件结构发生意外变化。")
        allowed_changes = {_SHEET} | ({_STYLES} if new_style else set())
        allowed_changes.update(metadata)
        unchanged_parts = []
        for part in template.namelist():
            if part not in allowed_changes:
                if template.read(part) != delivered.read(part):
                    raise ExportError(f"导出校验失败：模板内容 {part} 被意外修改。")
                unchanged_parts.append(part)
        for spec in specs:
            _verify_sheet(template, delivered, spec['part'], spec['rows'], spec['wrapped'],
                          wrap_style, spec['changes'])
        for part, expected in metadata.items():
            actual = delivered.read(part)
            if actual != expected:
                raise ExportError('导出校验失败：工作表注册信息不一致。')
            ET.fromstring(actual)
        workbook_sheets = ET.fromstring(delivered.read(_WORKBOOK)).find('m:sheets', _NSMAP)
        expected_names = [specs[0]['name'], '模板使用说明'] + [spec['name'] for spec in specs[1:]]
        if [sheet.get('name') for sheet in workbook_sheets] != expected_names:
            raise ExportError('导出校验失败：工作表名称或顺序不一致。')
        if new_style:
            restored_styles = delivered.read(_STYLES).replace(new_style, b"", 1)
            restored_styles = re.sub(rb'(<cellXfs\b[^>]*\bcount=")\d+(")', lambda match: match.group(1) + str(wrap_style).encode() + match.group(2), restored_styles, count=1)
            if restored_styles != template.read(_STYLES):
                raise ExportError("导出校验失败：模板已有样式发生意外变化。")
        return {"unchanged_parts": unchanged_parts, "unchanged_part_count": len(unchanged_parts), "existing_sheet_xml_preserved": True, "existing_styles_preserved": True, "headers_shifted": True, "column_widths_shifted": True, "agent_sheet_added": any(s['key'].endswith('_agent') for s in specs), "formulas": 0}


def _normalize_sheets(rows, agent_rows, data_sheets):
    legacy = data_sheets is None
    if legacy:
        agent_rows = [] if agent_rows is None else agent_rows
        # Validate even an empty or malformed Agent argument before omission.
        _validate_rows(agent_rows)
        data_sheets = [{'key': 'qa_normal', 'name': '导入模板', 'kind': 'qa', 'rows': rows}]
        if agent_rows:
            data_sheets.append({'key': 'qa_agent', 'name': _AGENT_SHEET_NAME, 'kind': 'qa', 'rows': agent_rows})
    if not isinstance(data_sheets, list) or not data_sheets:
        raise ExportError('请至少指定一个需要导出的知识工作表。')
    kinds = {'qa_normal': 'qa', 'qa_agent': 'qa', 'custom_normal': 'custom', 'custom_agent': 'custom'}
    names, keys, specs = {'模板使用说明'.casefold()}, set(), []
    for index, item in enumerate(data_sheets):
        if not isinstance(item, dict):
            raise ExportError('知识工作表配置必须是对象。')
        key, kind, name = item.get('key'), item.get('kind'), item.get('name')
        if not isinstance(key, str) or key not in kinds or kinds[key] != kind or key in keys:
            raise ExportError('知识工作表类型无效或重复。')
        if (not isinstance(name, str) or not name.strip() or
                len(name.encode('utf-16-le', errors='surrogatepass')) // 2 > 31 or
                re.search(r'[\[\]:*?/\\]', name) or _INVALID_XML.search(name) or
                any(ord(c) < 32 for c in name) or name.startswith("'") or name.endswith("'") or
                name.casefold() in names):
            raise ExportError('工作表名称无效或重复，且不能占用模板说明页名称。')
        keys.add(key)
        names.add(name.casefold())
        count = 12 if kind == 'custom' else 11
        wrapped, max_ids = _validate_rows(item.get('rows'), count)
        specs.append({'key': key, 'name': name, 'kind': kind, 'columns': count,
                      'rows': item['rows'], 'wrapped': wrapped, 'max_ids': max_ids,
                      'part': _SHEET if index == 0 else f'xl/worksheets/sheet{index+2}.xml'})
    return specs, legacy


def write_workbook(rows: list[list[str]], output_path: Path, template_path: Path | None = None, *,
                   agent_rows: list[list[str]] | None = None, data_sheets: list[dict] | None = None) -> dict:
    """Create and verify selected QA/custom sheets, then atomically deliver them.

    Strings are always stored as text.  Only numeric IDs separated by real LF
    characters in QA column D / custom column E receive wrapping, with at most
    100 IDs per cell. Each data sheet freezes its first row.
    A failed write or validation leaves any existing output untouched.
    """
    specs, legacy = _normalize_sheets(rows, agent_rows, data_sheets)
    output = Path(output_path)
    template_file = Path(template_path) if template_path is not None else _DEFAULT_TEMPLATE
    temporary: Path | None = None
    try:
        if output.resolve() == template_file.resolve():
            raise ExportError("输出路径不能覆盖原始导入模板。")
        with zipfile.ZipFile(template_file) as template:
            if len(template.namelist()) != len(set(template.namelist())):
                raise ExportError("导入模板含有重复文件包条目，无法安全生成。")
            source_styles = template.read(_STYLES)
            changed_styles, wrap_style, style_addition = _add_wrap_style(source_styles, any(s['wrapped'] for s in specs))
            for spec in specs:
                spec['sheet'], spec['changes'] = _prepare_sheet(template.read(_SHEET), spec['rows'],
                                                               spec['wrapped'], wrap_style, spec['kind'])
            metadata = _sheet_metadata(template, specs)
            output.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=output.parent)
            os.close(descriptor)
            temporary = Path(temporary_name)
            with zipfile.ZipFile(temporary, "w") as package:
                package.comment = template.comment
                for info in template.infolist():
                    content = specs[0]['sheet'] if info.filename == _SHEET else changed_styles if info.filename == _STYLES else template.read(info.filename)
                    if info.filename in metadata:
                        content = metadata[info.filename]
                    # ZipFile.writestr mutates its ZipInfo argument.  A copy
                    # keeps the open template's offsets/CRC usable for checks.
                    package.writestr(copy.copy(info), content)
                for spec in specs[1:]:
                    sheet_info = copy.copy(template.getinfo(_SHEET))
                    sheet_info.filename = spec['part']
                    package.writestr(sheet_info, spec['sheet'])
            fidelity = _verify_package(template, temporary, specs, wrap_style, style_addition, metadata)
        os.replace(temporary, output)
        temporary = None
        total_rows = sum(len(s['rows']) for s in specs)
        all_values = [value for spec in specs for row in spec['rows'] for value in row]
        sheets = [{"name": s['name'], "rows": len(s['rows']), "columns": s['columns']} for s in specs]
        if not legacy:
            for summary, spec in zip(sheets, specs):
                summary.update(key=spec['key'], kind=spec['kind'])
        normal_rows = sum(len(s['rows']) for s in specs if s['key'].endswith('_normal'))
        agent_count = sum(len(s['rows']) for s in specs if s['key'].endswith('_agent'))
        return {"output": str(output), "rows": total_rows, "normal_data_rows": normal_rows,
                "agent_data_rows": agent_count, "sheets": sheets,
                "columns": max(s['columns'] for s in specs),
                "matching_cells": sum(len(s['rows'])*s['columns'] for s in specs),
                "multi_goods": sum(len(s['wrapped']) for s in specs),
                "max_ids": max(s['max_ids'] for s in specs),
                "cr_count": sum(value.count("\r") for value in all_values),
                "lf_count": sum(value.count("\n") for value in all_values),
                "crlf_count": sum(value.count("\r\n") for value in all_values),
                "template_fidelity": fidelity, "file_bytes": output.stat().st_size}
    except ExportError:
        raise
    except (OSError, ValueError, KeyError, IndexError, zipfile.BadZipFile, ET.ParseError) as exc:
        raise ExportError(f"无法生成 Excel 文件：{exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
