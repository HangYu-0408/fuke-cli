"""Read the saved deletion workbook to verify text, counts, and plain formatting."""
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from fuke.knowledge.deletion_report import HEADERS, write_deletion_report, report_values

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def source(body='正文', *, custom=False):
    row = ['场景', '问题', body, '12345678901234567890\n12345678901234567891', '售前', '', '', '', '开启', '关闭', '关闭']
    if custom:
        row[0] = '可以安装吗;收费吗'
        row.insert(1, '安装+费用;师傅')
    return {'sheet': '自定义知识库' if custom else '导入模板', 'excel_row': 2,
            'repository': 'custom' if custom else 'qa', 'knowledge': 'normal', 'values': row}


def values(root):
    return {c.get('r'): ''.join(c.find('m:is', NS).itertext()) for c in root.findall('m:sheetData/m:row/m:c', NS)}


class DeletionReportTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/'结果 空格.xlsx'

    def test_literal_text_and_plain_styles_in_three_frozen_sheets(self):
        body = '=literal <tag> & "quoted"\r\n正文\n次行'
        row = source(body)
        target = {**row, 'rows': [row], 'condition_id': 11, 'content_id': 101,
                  'goods_count': 250, 'reason': '已回读确认', 'candidate_count': 1}
        skip = {**source(custom=True), 'reason': '匹配到多条', 'candidate_count': 2}
        failed = {**target, 'reason': '结果待核实'}
        self.assertEqual(write_deletion_report(self.path, [target], [skip], [failed]), str(self.path))
        with zipfile.ZipFile(self.path) as z:
            names = [x.get('name') for x in ET.fromstring(z.read('xl/workbook.xml')).find('m:sheets', NS)]
            self.assertEqual(names, ['已删除', '已跳过', '失败或待核实'])
            for n in (1, 2, 3):
                sheet = ET.fromstring(z.read(f'xl/worksheets/sheet{n}.xml'))
                self.assertEqual(sheet.find('m:dimension', NS).get('ref'), 'A1:N2')
                self.assertEqual(sheet.find('m:sheetViews/m:sheetView/m:pane', NS).attrib,
                                 {'ySplit': '1', 'topLeftCell': 'A2', 'activePane': 'bottomLeft', 'state': 'frozen'})
                self.assertFalse(sheet.findall('.//m:f', NS))
                self.assertTrue(all(c.get('t')=='inlineStr' for c in sheet.findall('.//m:c', NS)))
            delivered = values(ET.fromstring(z.read('xl/worksheets/sheet1.xml')))
            self.assertEqual(delivered['H2'], body)
            self.assertEqual(delivered['I2'], row['values'][3])
            self.assertEqual(delivered['J2'], '250')
            self.assertEqual(delivered['N2'], '101')
            custom = values(ET.fromstring(z.read('xl/worksheets/sheet2.xml')))
            self.assertEqual(custom['F2'], '安装+费用;师傅')
            self.assertEqual(custom['G2'], '问题')
            self.assertEqual(custom['L2'], '2')
            styles = ET.fromstring(z.read('xl/styles.xml'))
            body_style, header_style = styles.find('m:cellXfs', NS)
            self.assertEqual(body_style.get('fillId'), '0')
            self.assertEqual(header_style.get('fillId'), '2')
            self.assertEqual(header_style.get('fontId'), '1')
            self.assertEqual(body_style.find('m:alignment', NS).get('horizontal'), 'center')
            border = styles.find('m:borders', NS)[1]
            self.assertTrue(all(border.find('m:'+side, NS).get('style')=='medium' for side in ('left','right','top','bottom')))
            self.assertIsNone(z.testzip())

    def test_empty_report_still_has_three_header_only_sheets(self):
        write_deletion_report(self.path, [], [], [])
        with zipfile.ZipFile(self.path) as z:
            for i in (1,2,3):
                sheet = ET.fromstring(z.read(f'xl/worksheets/sheet{i}.xml'))
                self.assertEqual(len(sheet.findall('m:sheetData/m:row', NS)), 1)
                self.assertEqual(list(values(sheet).values()), HEADERS)

    def test_product_split_source_rows_are_preserved_in_one_result_entry(self):
        a = source()
        b = {**a, 'excel_row': 3, 'values': list(a['values'])}
        b['values'][3] = '99\n12345678901234567890'
        flattened = report_values({**a, 'rows': [a,b], 'goods_count': 3})
        self.assertEqual(flattened[1], '2、3')
        self.assertEqual(flattened[8], '12345678901234567890\n12345678901234567891\n99')


if __name__ == '__main__':
    unittest.main()
