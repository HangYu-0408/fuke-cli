"""Offline checks for the portable, template-preserving XLSX writer."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile

from fuke.knowledge.common import ExportError
from fuke.knowledge import xlsx_writer

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
SHEET = "xl/worksheets/sheet1.xml"
TEMPLATE = Path(xlsx_writer.__file__).resolve().parents[1] / "assets" / "导入模板.xlsx"


def row(body="正文", goods=""):
    return ["原场景", "原问题", body, goods, "售前", "", "", "", "开启", "开启", "开启"]


def custom_row(body="正文", goods="", keywords=""):
    qa = row(body, goods)
    return [qa[0], keywords, *qa[1:]]


def assert_frozen_header(case, root):
    pane = root.find('m:sheetViews/m:sheetView/m:pane', NS)
    case.assertIsNotNone(pane)
    case.assertEqual(pane.attrib, {'ySplit': '1', 'topLeftCell': 'A2',
                                  'activePane': 'bottomLeft', 'state': 'frozen'})


def read_values(package, part=SHEET):
    strings = ["".join(item.itertext()) for item in ET.fromstring(package.read("xl/sharedStrings.xml"))]
    root = ET.fromstring(package.read(part))
    values = {}
    for cell in root.findall("m:sheetData/m:row/m:c", NS):
        if cell.get("t") == "s":
            values[cell.get("r")] = strings[int(cell.find("m:v", NS).text)]
        else:
            values[cell.get("r")] = "".join(cell.find("m:is", NS).itertext())
    return root, values


class XlsxWriterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "export.xlsx"

    def test_zero_rows_has_eleven_headers_and_unchanged_styles(self):
        summary = xlsx_writer.write_workbook([], self.output)
        self.assertEqual((summary["rows"], summary["columns"], summary["matching_cells"]), (0, 11, 0))
        self.assertEqual(summary["multi_goods"], 0)
        with zipfile.ZipFile(TEMPLATE) as source, zipfile.ZipFile(self.output) as output:
            root, values = read_values(output)
            _, original = read_values(source)
            self.assertEqual(root.find("m:dimension", NS).get("ref"), "A1:K1")
            self.assertEqual(len(root.findall("m:sheetData/m:row", NS)), 1)
            self.assertEqual(values["A1"], "场景")
            assert_frozen_header(self, root)
            self.assertEqual([values[f"{chr(66+i)}1"] for i in range(10)], [original[f"{chr(65+i)}1"] for i in range(10)])
            self.assertEqual(source.read("xl/styles.xml"), output.read("xl/styles.xml"))
            self.assertEqual(summary["template_fidelity"]["unchanged_part_count"], 10)

    def test_text_round_trip_preserves_long_ids_formula_prefix_xml_and_crlf(self):
        body = '=literal <tag key="quoted"> & \'single\'\r\n第二行\n第三行\r尾'
        long_id = "123456789012345678901234567890"
        data = [row(body, long_id), row("", "")]
        summary = xlsx_writer.write_workbook(data, self.output)
        with zipfile.ZipFile(self.output) as package:
            root, values = read_values(package)
            self.assertEqual(values["C2"], body)
            self.assertEqual(values["D2"], long_id)
            self.assertEqual(values["C3"], "")
            self.assertFalse(root.findall(".//m:f", NS))
            self.assertEqual(root.find('.//m:c[@r="D2"]', NS).get("t"), "inlineStr")
            xml = package.read(SHEET)
            self.assertIn(b"&#13;", xml)
            self.assertIn(b"&lt;tag", xml)
            self.assertIn(b"&amp;", xml)
            self.assertIn(b"&quot;quoted&quot;", xml)
        self.assertEqual(summary["cr_count"], 2)
        self.assertEqual(summary["crlf_count"], 1)

    def test_goods_wrap_only_in_d_and_preserves_all_other_package_parts(self):
        data = [row(goods="\n".join(str(10**16+i) for i in range(14))), row(goods="\n".join(str(i) for i in range(100))), row(goods="分类甲，分类乙")]
        summary = xlsx_writer.write_workbook(data, self.output)
        self.assertEqual(summary["multi_goods"], 2)
        self.assertEqual(summary["max_ids"], 100)
        with zipfile.ZipFile(TEMPLATE) as source, zipfile.ZipFile(self.output) as output:
            root, values = read_values(output)
            original_root, _ = read_values(source)
            source_styles = ET.fromstring(source.read("xl/styles.xml"))
            output_styles = ET.fromstring(output.read("xl/styles.xml"))
            old_xfs = list(source_styles.find("m:cellXfs", NS))
            new_xfs = list(output_styles.find("m:cellXfs", NS))
            self.assertEqual(len(new_xfs), len(old_xfs)+1)
            wrapped_style = new_xfs[-1]
            self.assertEqual(wrapped_style.get("fontId"), old_xfs[0].get("fontId"))
            self.assertEqual(wrapped_style.get("fillId"), old_xfs[0].get("fillId"))
            self.assertEqual(wrapped_style.get("borderId"), old_xfs[0].get("borderId"))
            self.assertEqual(wrapped_style.find("m:alignment", NS).get("wrapText"), "true")
            self.assertEqual(root.find('.//m:row[@r="2"]', NS).get("ht"), "210")
            self.assertEqual(root.find('.//m:row[@r="3"]', NS).get("ht"), "409")
            self.assertEqual(values["D2"].count("\n"), 13)
            self.assertEqual(values["D3"].count("\n"), 99)
            for cell in root.findall("m:sheetData/m:row/m:c", NS):
                if not cell.get("r").endswith("1") and cell.get("r") not in ("D2", "D3"):
                    self.assertNotIn("s", cell.attrib)
            for name in source.namelist():
                if name not in (SHEET, "xl/styles.xml"):
                    self.assertEqual(source.read(name), output.read(name), name)
            before_cols = original_root.findall("m:cols/m:col", NS)
            after_cols = root.findall("m:cols/m:col", NS)
            self.assertEqual(after_cols[0].get("width"), "15.22")
            self.assertEqual(len(after_cols), len(before_cols)+1)
            for before, after in zip(before_cols, after_cols[1:]):
                self.assertEqual(float(before.get("width")), float(after.get("width")))
                self.assertEqual(int(before.get("min"))+1, int(after.get("min")))
                self.assertEqual(int(before.get("max"))+1, int(after.get("max")))
            self.assertEqual(after_cols[-1].get("min"), "12")
        self.assertEqual(summary["template_fidelity"]["unchanged_part_count"], 9)

    def test_more_than_100_goods_is_a_clear_error_and_creates_no_output(self):
        with self.assertRaisesRegex(ExportError, "D2.*101.*100"):
            xlsx_writer.write_workbook([row(goods="\n".join(str(i) for i in range(101)))], self.output)
        self.assertFalse(self.output.exists())
        with self.assertRaisesRegex(ExportError, "E2.*101.*100"):
            xlsx_writer.write_workbook([], self.output, data_sheets=[{
                'key': 'custom_agent', 'kind': 'custom', 'name': '自定义Agent知识',
                'rows': [custom_row(goods='\n'.join(str(i) for i in range(101)))]}])
        self.assertFalse(self.output.exists())

    def test_invalid_xml_and_excel_string_limit_are_rejected(self):
        for value, error in [("坏\x00字符", "非法 XML"), ("x"*32768, "32767"), ("\ud800", "非法 XML")]:
            with self.subTest(error=error):
                with self.assertRaisesRegex(ExportError, error):
                    xlsx_writer.write_workbook([row(value)], self.output)
        self.assertFalse(self.output.exists())

    def test_missing_columns_and_nontext_values_are_rejected(self):
        with self.assertRaisesRegex(ExportError, "11 列"):
            xlsx_writer.write_workbook([["only one"]], self.output)
        data = row()
        data[2] = 123
        with self.assertRaisesRegex(ExportError, "C2.*文本"):
            xlsx_writer.write_workbook([data], self.output)

    def test_failed_final_validation_keeps_existing_output_and_cleans_temp(self):
        self.output.write_bytes(b"existing workbook must survive")
        with mock.patch.object(xlsx_writer, "_verify_package", side_effect=ExportError("校验失败")):
            with self.assertRaisesRegex(ExportError, "校验失败"):
                xlsx_writer.write_workbook([row()], self.output)
        self.assertEqual(self.output.read_bytes(), b"existing workbook must survive")
        self.assertEqual([item.name for item in self.output.parent.iterdir()], [self.output.name])

    def test_output_cannot_replace_original_template(self):
        with self.assertRaisesRegex(ExportError, "不能覆盖"):
            xlsx_writer.write_workbook([], TEMPLATE)

    def test_agent_rows_get_separate_registered_sheet_with_original_instructions(self):
        normal = [row("普通正文", "100\n101")]
        agents = [row("{自定义Agent}@合成推荐\r\n正文", "200\n201\n202"), row("=literal agent")]
        summary = xlsx_writer.write_workbook(normal, self.output, agent_rows=agents)
        self.assertEqual((summary["rows"], summary["normal_data_rows"], summary["agent_data_rows"]), (3, 1, 2))
        self.assertEqual(summary["matching_cells"], 33)
        self.assertEqual(summary["multi_goods"], 2)
        self.assertEqual(summary["max_ids"], 3)
        self.assertEqual(summary["crlf_count"], 1)
        self.assertEqual(summary["sheets"], [
            {"name": "导入模板", "rows": 1, "columns": 11},
            {"name": "关联Agent知识", "rows": 2, "columns": 11}])
        with zipfile.ZipFile(TEMPLATE) as source, zipfile.ZipFile(self.output) as output:
            main, main_values = read_values(output)
            agent, agent_values = read_values(output, "xl/worksheets/sheet3.xml")
            self.assertEqual(main_values["C2"], "普通正文")
            self.assertNotIn("C3", main_values)
            self.assertEqual(agent_values["C2"], agents[0][2])
            self.assertEqual(agent_values["C3"], "=literal agent")
            self.assertEqual(agent_values["D2"], "200\n201\n202")
            self.assertEqual(agent_values["A1"], "场景")
            self.assertEqual(agent.find("m:dimension", NS).get("ref"), "A1:K3")
            self.assertFalse(agent.findall(".//m:f", NS))
            self.assertEqual(agent.find('.//m:row[@r="2"]', NS).get("ht"), "45")
            self.assertEqual(main.find('.//m:c[@r="D2"]', NS).get("s"), agent.find('.//m:c[@r="D2"]', NS).get("s"))
            workbook = ET.fromstring(output.read("xl/workbook.xml"))
            sheets = workbook.find("m:sheets", NS)
            self.assertEqual([s.get("name") for s in sheets], ["导入模板", "模板使用说明", "关联Agent知识"])
            rid = sheets[-1].get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            relations = ET.fromstring(output.read("xl/_rels/workbook.xml.rels"))
            matching = [r for r in relations if r.get("Id") == rid]
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0].get("Target"), "worksheets/sheet3.xml")
            content_types = ET.fromstring(output.read("[Content_Types].xml"))
            self.assertEqual(len([c for c in content_types if c.get("PartName") == "/xl/worksheets/sheet3.xml"]), 1)
            self.assertEqual(source.read("xl/worksheets/sheet2.xml"), output.read("xl/worksheets/sheet2.xml"))
            self.assertEqual(source.read("docProps/app.xml"), output.read("docProps/app.xml"))
            self.assertEqual(source.read("xl/sharedStrings.xml"), output.read("xl/sharedStrings.xml"))
            self.assertEqual(len(ET.fromstring(output.read("xl/styles.xml")).find("m:cellXfs", NS)),
                             len(ET.fromstring(source.read("xl/styles.xml")).find("m:cellXfs", NS)) + 1)

    def test_all_agent_library_keeps_empty_ordinary_import_page(self):
        summary = xlsx_writer.write_workbook([], self.output, agent_rows=[row("{自定义Agent}@合成")])
        self.assertEqual(summary["normal_data_rows"], 0)
        self.assertEqual(summary["agent_data_rows"], 1)
        with zipfile.ZipFile(self.output) as output, zipfile.ZipFile(TEMPLATE) as source:
            main, values = read_values(output)
            self.assertEqual(main.find("m:dimension", NS).get("ref"), "A1:K1")
            self.assertEqual(len(values), 11)
            _, agents = read_values(output, "xl/worksheets/sheet3.xml")
            self.assertEqual(agents["C2"], "{自定义Agent}@合成")
            self.assertEqual(source.read("xl/styles.xml"), output.read("xl/styles.xml"))

    def test_empty_agent_rows_keep_original_two_sheet_package_structure(self):
        summary = xlsx_writer.write_workbook([row()], self.output, agent_rows=[])
        self.assertEqual(summary["agent_data_rows"], 0)
        self.assertFalse(summary["template_fidelity"]["agent_sheet_added"])
        with zipfile.ZipFile(TEMPLATE) as source, zipfile.ZipFile(self.output) as output:
            self.assertEqual(source.namelist(), output.namelist())
            self.assertEqual(source.read("xl/workbook.xml"), output.read("xl/workbook.xml"))
            self.assertEqual(source.read("xl/_rels/workbook.xml.rels"), output.read("xl/_rels/workbook.xml.rels"))

    def test_invalid_agent_rows_do_not_replace_existing_output(self):
        self.output.write_bytes(b"existing output")
        for agents in ([row("bad\x00text")], [["missing columns"]], [row(goods="\n".join(str(i) for i in range(101)))], "bad rows"):
            with self.subTest(agents=type(agents).__name__):
                with self.assertRaises(ExportError):
                    xlsx_writer.write_workbook([row()], self.output, agent_rows=agents)
                self.assertEqual(self.output.read_bytes(), b"existing output")
                self.assertEqual([p.name for p in self.output.parent.iterdir()], [self.output.name])

    def test_failed_agent_validation_preserves_existing_output(self):
        self.output.write_bytes(b"existing output")
        with mock.patch.object(xlsx_writer, "_verify_sheet", side_effect=[None, ExportError("Agent 校验失败")]):
            with self.assertRaisesRegex(ExportError, "Agent 校验失败"):
                xlsx_writer.write_workbook([row()], self.output, agent_rows=[row("Agent")])
        self.assertEqual(self.output.read_bytes(), b"existing output")
        self.assertEqual([p.name for p in self.output.parent.iterdir()], [self.output.name])

    def test_custom_only_reuses_first_sheet_without_unselected_qa_tab(self):
        custom = custom_row('【literal】{推理}\r\n正文', '12345678901234567890\n12345678901234567891', '安装+费用;师傅')
        custom[0] = '上门安装怎么预约;需要收费吗'
        sheets = [{'key': 'custom_normal', 'kind': 'custom', 'name': '自定义知识库', 'rows': [custom]}]
        summary = xlsx_writer.write_workbook([], self.output, data_sheets=sheets)
        self.assertEqual(summary['rows'], 1)
        self.assertEqual(summary['columns'], 12)
        self.assertEqual(summary['matching_cells'], 12)
        self.assertEqual((summary['normal_data_rows'], summary['agent_data_rows']), (1, 0))
        self.assertEqual(summary['sheets'], [{'key': 'custom_normal', 'kind': 'custom',
                                            'name': '自定义知识库', 'rows': 1, 'columns': 12}])
        with zipfile.ZipFile(self.output) as output, zipfile.ZipFile(TEMPLATE) as source:
            root, values = read_values(output)
            self.assertEqual(values['A1'], '顾客问法')
            self.assertEqual(values['B1'], '关键词组')
            self.assertEqual(values['A2'], custom[0])
            self.assertEqual(values['C2'], custom[2])
            self.assertEqual(values['D2'], custom[3])
            self.assertEqual(values['B2'], '安装+费用;师傅')
            self.assertEqual(values['E2'], custom[4])
            self.assertNotIn('s', root.find('.//m:c[@r="D2"]', NS).attrib)
            self.assertIn('s', root.find('.//m:c[@r="E2"]', NS).attrib)
            assert_frozen_header(self, root)
            self.assertEqual(root.find('m:dimension', NS).get('ref'), 'A1:L2')
            self.assertEqual(root.find('.//m:row[@r="2"]', NS).get('ht'), '30')
            self.assertEqual(root.find('.//m:c[@r="B1"]', NS).get('s'), '1')
            columns = {int(c.get('min')): c for c in root.find('m:cols', NS)}
            self.assertEqual(columns[2].get('width'), columns[1].get('width'))
            for old in ET.fromstring(source.read(SHEET)).find('m:cols', NS):
                shifted = columns[int(old.get('min'))+2]
                self.assertEqual(shifted.get('width'), old.get('width'))
                self.assertEqual(int(shifted.get('max')), int(old.get('max'))+2)
            self.assertEqual(columns[13].get('width'), '11.33')
            names = [s.get('name') for s in ET.fromstring(output.read('xl/workbook.xml')).find('m:sheets', NS)]
            self.assertEqual(names, ['自定义知识库', '模板使用说明'])
            self.assertEqual(source.read('xl/worksheets/sheet2.xml'), output.read('xl/worksheets/sheet2.xml'))
            self.assertEqual(source.read('xl/sharedStrings.xml'), output.read('xl/sharedStrings.xml'))
            self.assertNotIn('xl/worksheets/sheet3.xml', output.namelist())

    def test_four_classes_have_distinct_registered_sheets_and_combined_counts(self):
        specs = [
            {'key': 'qa_normal', 'kind': 'qa', 'name': '导入模板', 'rows': [row('普通正文', '1\n2')]},
            {'key': 'qa_agent', 'kind': 'qa', 'name': '关联Agent知识', 'rows': [row('{自定义Agent}@合成')]},
            {'key': 'custom_normal', 'kind': 'custom', 'name': '自定义知识库', 'rows': [custom_row('原文\r\n保持', keywords='A+B;C')]},
            {'key': 'custom_agent', 'kind': 'custom', 'name': '自定义Agent知识',
             'rows': [custom_row('{自定义Agent}@分类', '3\n4\n5'), custom_row('=literal', keywords='甲+乙;丙')]},
        ]
        summary = xlsx_writer.write_workbook([], self.output, data_sheets=specs)
        self.assertEqual((summary['rows'], summary['normal_data_rows'], summary['agent_data_rows']), (5, 2, 3))
        self.assertEqual(summary['matching_cells'], 2*11 + 3*12)
        self.assertEqual(summary['multi_goods'], 2)
        self.assertEqual(summary['max_ids'], 3)
        self.assertEqual(summary['crlf_count'], 1)
        with zipfile.ZipFile(self.output) as package, zipfile.ZipFile(TEMPLATE) as source:
            workbook = ET.fromstring(package.read('xl/workbook.xml'))
            names = [s.get('name') for s in workbook.find('m:sheets', NS)]
            self.assertEqual(names, ['导入模板', '模板使用说明', '关联Agent知识', '自定义知识库', '自定义Agent知识'])
            relations = {r.get('Id'): r.get('Target') for r in ET.fromstring(package.read('xl/_rels/workbook.xml.rels'))}
            registered = list(workbook.find('m:sheets', NS))
            for index, spec in enumerate(specs):
                sheet_index = 0 if index == 0 else index+1
                rid = registered[sheet_index].get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
                part = relations[rid]
                part = part.lstrip('/') if part.startswith('/') else 'xl/'+part
                root, values = read_values(package, part)
                assert_frozen_header(self, root)
                self.assertEqual(len(root.findall('m:sheetData/m:row', NS)), len(spec['rows'])+1)
                for row_index, expected in enumerate(spec['rows'], 2):
                    self.assertEqual([values[f'{chr(65+i)}{row_index}'] for i in range(len(expected))], expected)
                self.assertFalse(root.findall('.//m:f', NS))
            self.assertEqual(source.read('xl/worksheets/sheet2.xml'), package.read('xl/worksheets/sheet2.xml'))

    def test_selected_agent_only_and_empty_custom_range_do_not_create_other_data_tabs(self):
        for key, kind, name, data, columns in [
                ('qa_agent', 'qa', '关联Agent知识', [row('{自定义Agent}@合成')], 11),
                ('custom_agent', 'custom', '自定义Agent知识', [], 12)]:
            with self.subTest(key=key):
                summary = xlsx_writer.write_workbook([], self.output, data_sheets=[
                    {'key': key, 'kind': kind, 'name': name, 'rows': data}])
                self.assertEqual(summary['normal_data_rows'], 0)
                self.assertEqual(summary['agent_data_rows'], len(data))
                with zipfile.ZipFile(self.output) as package:
                    names = [s.get('name') for s in ET.fromstring(package.read('xl/workbook.xml')).find('m:sheets', NS)]
                    self.assertEqual(names, [name, '模板使用说明'])
                    root, values = read_values(package)
                    assert_frozen_header(self, root)
                    self.assertEqual(len(root.findall('m:sheetData/m:row', NS)), len(data)+1)
                    self.assertEqual(root.find('m:dimension', NS).get('ref'), f'A1:{chr(64+columns)}{len(data)+1}')

    def test_invalid_selected_sheet_metadata_or_rows_preserve_existing_output(self):
        self.output.write_bytes(b'existing selected output')
        valid = {'key': 'custom_normal', 'kind': 'custom', 'name': '自定义知识库', 'rows': [custom_row(keywords='A+B;C')]}
        cases = [[], [dict(valid, rows=[row()])], [dict(valid, rows=[custom_row(keywords='bad\x00key')])],
                 [dict(valid, name='bad/name')], [dict(valid, name='模板使用说明')],
                 [dict(valid, name='x'*32)], [dict(valid, key=['not hashable'])],
                 [valid, dict(valid, key='custom_agent')],
                 [valid, dict(valid, name='another')], [dict(valid, kind='qa')]]
        for specs in cases:
            with self.subTest(case=specs):
                with self.assertRaises(ExportError):
                    xlsx_writer.write_workbook([], self.output, data_sheets=specs)
                self.assertEqual(self.output.read_bytes(), b'existing selected output')
                self.assertEqual([p.name for p in self.output.parent.iterdir()], [self.output.name])


if __name__ == "__main__":
    unittest.main()
