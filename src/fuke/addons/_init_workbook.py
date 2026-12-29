"""Adapted from the shop-init workbook reader, writer and 41-question form."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import posixpath
from textwrap import wrap
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
import zipfile

from ._intake.conditions import products

NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
HEADERS = ("配置问题", "业务逻辑", "特殊备注")
PRODUCT_HEADER = "商品ID"


# Keep the template in the module so it travels with the installed Python package.
QUESTIONS = [
  "顾客打招呼如何回应？",
  "收到顾客发送的商品链接如何回应？",
  "顾客表达感谢如何回应？",
  "顾客表示再见如何回应？",
  "顾客表示确认如何回应？",
  "顾客要求转人工，如何处理？",
  "商品发货地？",
  "商品发货时间？",
  "是否支持加急发货？如果支持，是怎么加急（比如只是单纯告知顾客加急，不做实际动作；还是需要客服去订单备注一下等等）？",
  "是否支持延迟发货？",
  "商品发货后如何解答物流时效相关问题？",
  "是否支持送货上门？",
  "店铺默认发什么快递？",
  "支持指定快递吗（如顺丰）？如果支持，需要补差价吗？如果需要，怎么补（比如引导顾客小额打款）？",
  "发货是否包邮（特殊地区有特殊政策的，需列出）？",
  "质量问题，退换货运费怎么算？",
  "有没有运费险？",
  "能否优惠？",
  "是否有好评返现之类的活动？",
  "下单是否有赠品？赠品一般是什么？",
  "赠品是否可以更换？",
  "商品产地是哪里？",
  "商品是否支持升级包装（如礼袋）？",
  "是否支持开发票？",
  "支持的发票类型（普票/专票）？",
  "开票具体操作流程是什么？比如是引导顾客自己去订单上申请，还是引导他发抬头税号等信息客服登记？",
  "开票时效一般是多久？",
  "开票需要哪些信息？",
  "商品是否支持七天无理由退换？退换要求是什么？",
  "顾客要求退货，是否需要挽单？如果需要，如何挽单？",
  "退换货地址是哪里？",
  "退款时效是多久？",
  "顾客反映商品错发或漏发如何处理？",
  "顾客反馈商品破损如何处理？",
  "顾客反馈商品质量问题如何处理？",
  "商品是否支持保价？如果支持，保价多久？",
  "哪些情况不支持保价？",
  "发货后是否支持修改地址？如果支持，是引导顾客自己去订单修改；还是让他发来信息，客服修改？",
  "发货后，顾客要求催件怎么处理？",
  "发货后，顾客反馈物流信息异常怎么处理？",
  "发货后，是否支持拦截快递？如果支持，要不要顾客配合拒收？拦截或拒收后的退款时效是多久？"
]


def row_xml(n, values):
    style = 1 if n == 1 else 2
    lines = max(sum(max(1, len(wrap(line, width))) for line in value.split("\n"))
                for value, width in zip(values, (21, 28, 17, 20)))
    height = 26 if n == 1 else max(38, min(405, 18 * lines + 8))
    cells = "".join(f'<c r="{col}{n}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{escape(value)}</t></is></c>'
                    for col, value in zip("ABCD", values))
    return f'<row r="{n}" ht="{height}" customHeight="1">{cells}</row>'


def write_template(out, data):
    dest = Path(out).expanduser().resolve()
    headers = HEADERS + (PRODUCT_HEADER,) if any(len(r) > 3 and r[3] for r in data) else HEADERS
    product_col = '<col min="4" max="4" width="44" customWidth="1"/>' if PRODUCT_HEADER in headers else ""
    rows = "".join(row_xml(i, (tuple(r) + ("",))[:len(headers)]) for i, r in enumerate([headers, *data], 1))
    s, r = NS["s"], NS["r"]
    rels = "http://schemas.openxmlformats.org/package/2006/relationships"
    border = "".join(f'<{side} style="thick"><color rgb="FF000000"/></{side}>' for side in ("left", "right", "top", "bottom"))
    align = '<alignment horizontal="center" vertical="center" wrapText="1"/>'
    parts = {
        "[Content_Types].xml": '''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>''',
        "_rels/.rels": f'<Relationships xmlns="{rels}"><Relationship Id="rId1" Type="{r}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{s}" xmlns:r="{r}"><sheets><sheet name="知识库配置表" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'''<Relationships xmlns="{rels}">
<Relationship Id="rId1" Type="{r}/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="{r}/styles" Target="styles.xml"/></Relationships>''',
        "xl/styles.xml": f'''<styleSheet xmlns="{s}">
<fonts count="2"><font><name val="微软雅黑"/><sz val="11"/></font><font><name val="微软雅黑"/><b/><sz val="11"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFDCEAF7"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="2"><border/><border>{border}</border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyAlignment="1" applyFill="1" applyFont="1" applyBorder="1">{align}</xf>
<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1" applyBorder="1">{align}</xf></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>''',
        "xl/worksheets/sheet1.xml": f'''<worksheet xmlns="{s}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>
<cols><col min="1" max="1" width="48" customWidth="1"/><col min="2" max="2" width="62" customWidth="1"/><col min="3" max="3" width="40" customWidth="1"/>{product_col}</cols>
<sheetData>{rows}</sheetData></worksheet>''',
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in parts.items():
            archive.writestr(name, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + body)
    return str(dest)


def _sheet_cells(archive, path, shared):
    root = ET.fromstring(archive.read(path))
    rows = {}
    for number, row in enumerate(root.findall("s:sheetData/s:row", NS), 1):
        index = int(row.get("r", number))
        values = {}
        for cell in row.findall("s:c", NS):
            coordinate = cell.attrib["r"]
            column = coordinate.rstrip("0123456789")
            value_node = cell.find("s:v", NS)
            kind = cell.attrib.get("t", "")
            formula = cell.find("s:f", NS)
            if kind == "inlineStr":
                value = "".join(node.text or "" for node in cell.findall(".//s:t", NS))
            elif value_node is None:
                value = ""
            elif kind == "s":
                value = shared[int(value_node.text)]
            elif kind == "b":
                value = "TRUE" if value_node.text == "1" else "FALSE"
            else:
                value = value_node.text or ""
            values[column] = {"value": value.replace("\r\n", "\n"),
                              "error": kind == "e",
                              "uncached_formula": formula is not None and (value_node is None or not value_node.text)}
        rows[index] = values
    return rows


def read_workbook(path, sheet_name=None):
    source = Path(path).expanduser().resolve()
    raw = source.read_bytes()
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            shared = []
            if "xl/sharedStrings.xml" in archive.namelist():
                strings = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                shared = ["".join(t.text or "" for t in item.findall(".//s:t", NS))
                          for item in strings.findall("s:si", NS)]
            book = ET.fromstring(archive.read("xl/workbook.xml"))
            rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            targets = {r.attrib["Id"]: r.attrib["Target"] for r in rels}
            candidates = []
            for sheet in book.findall("s:sheets/s:sheet", NS):
                name = sheet.attrib["name"]
                if sheet_name and name != sheet_name:
                    continue
                target = targets[sheet.attrib["{" + NS["r"] + "}id"]]
                sheet_path = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
                rows = _sheet_cells(archive, sheet_path, shared)
                for row_index, cells in rows.items():
                    columns = {c["value"].strip(): col for col, c in cells.items()}
                    if HEADERS[0] in columns and any(h in columns for h in HEADERS[1:]):
                        for header, col in list(columns.items()):
                            if header.casefold().replace(" ", "") in ("商品id", "平台商品id", "product_ids", "商品编号", "c_id"):
                                columns[PRODUCT_HEADER] = col
                        candidates.append((name, row_index, columns, rows))
                        break
    except (OSError, zipfile.BadZipFile, KeyError, IndexError, TypeError, ValueError, ET.ParseError) as error:
        raise ValueError(f"无法读取 {source.name} 的 XLSX 结构，{error}") from error
    if not candidates:
        location = f"工作表「{sheet_name}」" if sheet_name else source.name
        raise ValueError(f"{location} 未找到“配置问题”和“业务逻辑”或“特殊备注”列")
    if len(candidates) > 1:
        names = "、".join(c[0] for c in candidates)
        raise ValueError(f"找到多个配置表，请用 --sheet 选择其中一个（{names}）")
    name, header_row, columns, rows = candidates[0]
    items = []
    for index, cells in sorted(rows.items()):
        if index <= header_row:
            continue
        headers = HEADERS + (PRODUCT_HEADER,) if PRODUCT_HEADER in columns else HEADERS
        fields = [cells.get(columns.get(h), {}) for h in headers]
        values = [field.get("value", "").strip() for field in fields]
        issues = []
        for h, field in zip(headers, fields):
            if field.get("error"):
                issues.append(f"{columns[h]}{index} 表格错误 {field['value']}")
            elif field.get("uncached_formula"):
                issues.append(f"{columns[h]}{index} 公式无缓存结果，可在 Excel 中计算后保存")
        if not any(values) and not issues:
            continue
        item = intake_item(index, values, issues)
        item["cells"] = {h: f"{columns[h]}{index}" for h in headers if h in columns}
        items.append(item)
    return {"schema_version": 1, "source_path": str(source), "sheet": name,
            "source_sha256": sha256(raw).hexdigest(), "items": items}


def intake_item(index, values, issues=None):
    question, logic, notes = values[:3]
    ids = products(values[3]) if len(values) > 3 else []
    issues = list(issues or [])
    if not question:
        issues.append("缺少配置问题")
    status = "needs_model_review" if logic or notes else "unfilled"
    return {**({"product_ids": ids} if ids else {}), "id": f"row-{index}", "row": index, "question": question,
            "business_logic": logic, "notes": notes, "issue": "，".join(issues),
            "status": "needs_clarification" if issues else status}
