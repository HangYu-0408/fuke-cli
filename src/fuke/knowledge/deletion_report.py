"""Plain, text-only XLSX results for knowledge deletion."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
import re
import tempfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
import zipfile

from .common import ExportError


HEADERS = ['来源工作表', '原表行号', '知识库', '知识类型', '场景/顾客问法', '关键词组',
           '知识问题', '知识内容', '表格中的绑定商品', '完整关联商品数', '处理说明',
           '匹配数量', '后台条件编号', '后台知识编号']
SHEET_NAMES = ('已删除', '已跳过', '失败或待核实')
_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
_BAD_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')
_WIDTHS = (20, 18, 18, 16, 30, 28, 30, 55, 30, 18, 52, 14, 22, 22)


def _column(index):
    result = ''
    while index:
        index, remainder = divmod(index-1, 26)
        result = chr(65+remainder)+result
    return result


def _text(value):
    value = '' if value is None else str(value)
    value = _BAD_XML.sub('', value)
    # The complete input remains in the JSON journal when a report cell is too large.
    if len(value.encode('utf-16-le'))//2 > 32767:
        suffix = '（内容过长，完整值见本次删除记录）'
        budget = 32767-len(suffix)
        value = value.encode('utf-16-le')[:budget*2].decode('utf-16-le', errors='ignore')+suffix
    return escape(value, {'"': '&quot;', "'": '&apos;'}).replace('\r', '&#13;')


def _strings(values):
    return list(dict.fromkeys(str(x) for x in values if x is not None and str(x)))


def report_values(entry):
    """Flatten a source row or a deduplicated backend target into report columns."""
    sources = entry.get('rows') or [entry]
    source = sources[0]
    values = entry.get('values') or source.get('values') or []
    repository = entry.get('repository') or source.get('repository')
    custom = repository == 'custom'
    question_index, body_index, goods_index = (2, 3, 4) if custom else (1, 2, 3)
    def cell(index):
        return values[index] if index < len(values) else ''
    sheets = _strings(x.get('sheet', '') for x in sources)
    line_numbers = []
    for row in sources:
        number = row.get('excel_row')
        if number is not None:
            line_numbers.append(f"{row.get('sheet', '')}!{number}" if len(sheets)>1 else str(number))
    goods = []
    for row in sources:
        row_values = row.get('values') or []
        if len(row_values) > goods_index:
            goods.extend(str(row_values[goods_index]).replace('\r\n', '\n').split('\n'))
    knowledge = entry.get('knowledge') or source.get('knowledge')
    return ['、'.join(sheets), '、'.join(_strings(line_numbers)),
            '自定义知识库' if custom else '问答知识库',
            '绑定Agent的知识' if knowledge == 'agent' else '普通知识' if knowledge == 'normal' else '',
            cell(0), cell(1) if custom else '', entry.get('question') or cell(question_index),
            cell(body_index), '\n'.join(_strings(goods)) or cell(goods_index),
            entry.get('goods_count', ''), entry.get('reason', ''), entry.get('candidate_count', ''),
            entry.get('condition_id', ''), entry.get('content_id', '')]


def _sheet(entries):
    rows = [HEADERS]+[report_values(entry) for entry in entries]
    cells = []
    for row_number, values in enumerate(rows, 1):
        style = 1 if row_number == 1 else 0
        height = 30 if row_number == 1 else 66
        columns = ''.join(f'<c r="{_column(i)}{row_number}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{_text(value)}</t></is></c>'
                          for i, value in enumerate(values, 1))
        cells.append(f'<row r="{row_number}" ht="{height}" customHeight="1">{columns}</row>')
    widths = ''.join(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>'
                     for i, width in enumerate(_WIDTHS, 1))
    last_row = len(rows)
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<worksheet xmlns="{_NS}"><dimension ref="A1:N{last_row}"/>'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/></sheetView></sheetViews>'
            '<sheetFormatPr defaultRowHeight="20"/>'
            f'<cols>{widths}</cols><sheetData>{"".join(cells)}</sheetData>'
            f'<autoFilter ref="A1:N{last_row}"/></worksheet>').encode('utf-8')


_STYLES = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{_NS}"><fonts count="2"><font><sz val="11"/><name val="Microsoft YaHei"/></font><font><b/><sz val="11"/><name val="Microsoft YaHei"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFEFEAF8"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border><border><left style="medium"><color rgb="FF808080"/></left><right style="medium"><color rgb="FF808080"/></right><top style="medium"><color rgb="FF808080"/></top><bottom style="medium"><color rgb="FF808080"/></bottom><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="49" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1" applyBorder="1" applyNumberFormat="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf><xf numFmtId="49" fontId="1" fillId="2" borderId="1" xfId="0" applyAlignment="1" applyBorder="1" applyFont="1" applyFill="1" applyNumberFormat="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'''.encode('utf-8')


def write_deletion_report(path, deleted, skipped, failed):
    """Save three result sheets atomically; every value remains literal text."""
    output = Path(path)
    temporary = None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        timestamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        relation_ns = 'http://schemas.openxmlformats.org/package/2006/relationships'
        sheets = ''.join(f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, name in enumerate(SHEET_NAMES, 1))
        relations = ''.join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1,4))
        overrides = ''.join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1,4))
        parts = {
            '[Content_Types].xml': f'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/><Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>{overrides}</Types>',
            '_rels/.rels': f'<Relationships xmlns="{relation_ns}"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>',
            'xl/workbook.xml': f'<workbook xmlns="{_NS}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><bookViews><workbookView activeTab="0"/></bookViews><sheets>{sheets}</sheets></workbook>',
            'xl/_rels/workbook.xml.rels': f'<Relationships xmlns="{relation_ns}">{relations}<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
            'xl/styles.xml': _STYLES,
            'docProps/core.xml': f'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dcterms:created xsi:type="dcterms:W3CDTF">{timestamp}</dcterms:created></cp:coreProperties>',
        }
        for i, entries in enumerate((deleted, skipped, failed), 1):
            parts[f'xl/worksheets/sheet{i}.xml'] = _sheet(entries)
        descriptor, name = tempfile.mkstemp(prefix='.deletion-report-', suffix='.tmp', dir=output.parent)
        os.close(descriptor)
        temporary = Path(name)
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as package:
            for name, content in parts.items():
                payload = content.encode('utf-8') if isinstance(content, str) else content
                ET.fromstring(payload)
                package.writestr(name, payload)
        with zipfile.ZipFile(temporary) as package:
            if package.testzip() is not None:
                raise ExportError('删除结果表格校验未通过。')
            for i, entries in enumerate((deleted, skipped, failed), 1):
                actual = ET.fromstring(package.read(f'xl/worksheets/sheet{i}.xml'))
                if len(actual.findall(f'{{{_NS}}}sheetData/{{{_NS}}}row')) != len(entries)+1:
                    raise ExportError('删除结果表格行数不一致。')
        os.replace(temporary, output)
        temporary = None
        return str(output)
    except ExportError:
        raise
    except (OSError, ValueError, TypeError, zipfile.BadZipFile, ET.ParseError):
        raise ExportError('无法保存删除结果表格，请检查保存位置并关闭同名表格。') from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
