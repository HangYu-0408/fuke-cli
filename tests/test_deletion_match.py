"""Deletion matching is read-only and uses only synthetic local workbooks."""
from pathlib import Path
import copy
import hashlib
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile


from fuke.knowledge.common import ExportError
from fuke.knowledge.deletion_match import (read_deletion_workbook, build_deletion_plan,
                                   condition_content_fingerprint)
from fuke.knowledge.export_service import export_snapshot
from fuke.knowledge.qa_mapping import HEADERS, CUSTOM_HEADERS, map_snapshot
from synthetic import fixture
from test_export_selection import both_repositories

NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
RELS = 'http://schemas.openxmlformats.org/package/2006/relationships'
OFFICE_RELS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def loaded_rows(values, *, repository='qa', knowledge='normal'):
    name = {'qa': '导入模板', 'custom': '自定义知识库'}[repository]
    return {'file_path': 'synthetic.xlsx', 'file_sha256': 'synthetic-file-hash',
            'input_rows': len(values), 'repositories': [repository],
            'rows': [{'sheet': name, 'excel_row': i+2, 'repository': repository,
                      'knowledge': knowledge, 'values': list(row)} for i, row in enumerate(values)]}


def column(index):
    result = ''
    while index:
        index, remain = divmod(index-1, 26)
        result = chr(65+remain)+result
    return result


def workbook(path, sheets):
    """Create a small plain XLSX fixture without authoring dependencies."""
    book = ET.Element(f'{{{NS}}}workbook')
    tabs = ET.SubElement(book, f'{{{NS}}}sheets')
    rels = ET.Element(f'{{{RELS}}}Relationships')
    parts = {}
    for index, (name, values, options) in enumerate(sheets, 1):
        attrs = {'name': name, 'sheetId': str(index), f'{{{OFFICE_RELS}}}id': f'rId{index}'}
        if options.get('hidden_sheet'):
            attrs['state'] = 'hidden'
        ET.SubElement(tabs, f'{{{NS}}}sheet', attrs)
        ET.SubElement(rels, f'{{{RELS}}}Relationship', {
            'Id': f'rId{index}', 'Type': OFFICE_RELS+'/worksheet',
            'Target': f'worksheets/sheet{index}.xml'})
        doc = ET.Element(f'{{{NS}}}worksheet')
        data = ET.SubElement(doc, f'{{{NS}}}sheetData')
        for row_number, row in enumerate(values, 1):
            row_attrs = {'r': str(row_number)}
            if row_number in options.get('hidden_rows', ()):
                row_attrs['hidden'] = '1'
            element = ET.SubElement(data, f'{{{NS}}}row', row_attrs)
            for col_number, value in enumerate(row, 1):
                ref = f'{column(col_number)}{row_number}'
                cell = ET.SubElement(element, f'{{{NS}}}c', {'r': ref, 't': 'inlineStr'})
                inline = ET.SubElement(cell, f'{{{NS}}}is')
                ET.SubElement(inline, f'{{{NS}}}t').text = value
                if options.get('formula_cell') == ref:
                    ET.SubElement(cell, f'{{{NS}}}f').text = '1+1'
                if options.get('numeric_cell') == ref:
                    cell.remove(inline)
                    cell.set('t', 'n')
                    ET.SubElement(cell, f'{{{NS}}}v').text = value
        if options.get('filter'):
            ET.SubElement(doc, f'{{{NS}}}autoFilter', {'ref': f'A1:{column(len(values[0]))}{len(values)}'})
        parts[f'xl/worksheets/sheet{index}.xml'] = ET.tostring(doc).replace(b'\r', b'&#13;')
    parts['xl/workbook.xml'] = ET.tostring(book)
    parts['xl/_rels/workbook.xml.rels'] = ET.tostring(rels)
    with zipfile.ZipFile(path, 'w') as package:
        for name, value in parts.items():
            package.writestr(name, value)


class WorkbookReadingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/'待删除.xlsx'

    def test_real_export_all_four_data_tabs_preserves_text_and_counts(self):
        source = both_repositories(205)
        result = export_snapshot(source, self.folder.name)
        loaded = read_deletion_workbook(result['xlsx'])
        self.assertEqual(loaded['input_rows'], 12)
        self.assertEqual(loaded['repositories'], ['qa', 'custom'])
        self.assertEqual(loaded['file_sha256'], hashlib.sha256(Path(result['xlsx']).read_bytes()).hexdigest())
        self.assertEqual({x['knowledge'] for x in loaded['rows']}, {'normal', 'agent'})
        self.assertTrue(any('\r\n' in x['values'][3] for x in loaded['rows'] if x['repository']=='custom'))
        plan = build_deletion_plan(loaded, source)
        self.assertEqual((plan['input_rows'], plan['matched_rows'], len(plan['targets'])), (12, 12, 4))
        self.assertEqual(plan['skipped'], [])
        self.assertTrue(all(x['goods_count']==205 for x in plan['targets']))

    def test_hidden_rows_and_hidden_sheets_are_still_all_input_data(self):
        row = map_snapshot(fixture(1))['rows'][0]
        workbook(self.path, [('导入模板', [HEADERS, row, row],
                              {'hidden_rows': (3,), 'filter': True, 'hidden_sheet': True}),
                             ('模板使用说明', [['notes'], ['123']], {'numeric_cell': 'A2'})])
        loaded = read_deletion_workbook(self.path)
        self.assertEqual(loaded['input_rows'], 2)
        self.assertEqual([x['excel_row'] for x in loaded['rows']], [2,3])

    def test_column_order_and_old_custom_keyword_position_are_supported(self):
        source = both_repositories(1)
        custom_source = dict(source, scenes=source['custom_scenes'], catalog_meta=source['custom_catalog_meta'])
        row = map_snapshot(custom_source, repository='custom')['rows'][0]
        old_headers = [CUSTOM_HEADERS[0], *CUSTOM_HEADERS[2:], CUSTOM_HEADERS[1]]
        old_values = [row[0], *row[2:], row[1]]
        workbook(self.path, [('自定义知识库', [old_headers, old_values], {})])
        self.assertEqual(read_deletion_workbook(self.path)['rows'][0]['values'], row)
        qa = map_snapshot(fixture(1))['rows'][0]
        workbook(self.path, [('另存的新工作表', [list(reversed(HEADERS)), list(reversed(qa))], {})])
        loaded = read_deletion_workbook(self.path)
        self.assertEqual(loaded['rows'][0]['values'], qa)
        self.assertIsNone(loaded['rows'][0]['knowledge'])

    def test_unknown_nonempty_sheets_do_not_silently_disappear(self):
        row = map_snapshot(fixture(1))['rows'][0]
        workbook(self.path, [('导入模板', [HEADERS, row], {}), ('遗漏知识', [['不认识的列'], ['内容']], {})])
        result = read_deletion_workbook(self.path)
        self.assertEqual(result["input_rows"], 1)
        self.assertEqual(result["warnings"][0]["sheet"], "遗漏知识")

    def test_numeric_long_id_is_preserved_and_reported(self):
        row = map_snapshot(fixture(1))['rows'][0]
        workbook(self.path, [('导入模板', [HEADERS, row], {"numeric_cell": "D2"})])
        result = read_deletion_workbook(self.path)
        self.assertEqual(result["rows"][0]["values"][3], row[3])
        self.assertIn("长编号", result["warnings"][0]["reason"])

    def test_formula_without_cache_does_not_drop_other_rows(self):
        row = map_snapshot(fixture(1))['rows'][0]
        workbook(self.path, [('导入模板', [HEADERS, row, row], {"formula_cell": "C2"})])
        result = read_deletion_workbook(self.path)
        self.assertEqual([r["excel_row"] for r in result["rows"]], [3])
        self.assertEqual(result["warnings"][0]["excel_row"], 2)

    def test_blank_rows_are_ignored_and_extra_columns_are_reported(self):
        row = map_snapshot(fixture(1))['rows'][0]
        workbook(self.path, [('导入模板', [HEADERS, ['']*11, row], {})])
        self.assertEqual(read_deletion_workbook(self.path)['rows'][0]['excel_row'], 3)
        workbook(self.path, [('导入模板', [HEADERS, row+['unexpected']], {})])
        loaded = read_deletion_workbook(self.path)
        self.assertIn("字段外", loaded["warnings"][0]["reason"])
        self.assertEqual(loaded["rows"][0]["values"], row)

    def test_invalid_or_empty_workbook_is_an_actionable_error(self):
        self.path.write_bytes(b'not a workbook')
        with self.assertRaises(ExportError):
            read_deletion_workbook(self.path)
        workbook(self.path, [('导入模板', [HEADERS], {})])
        with self.assertRaisesRegex(ExportError, '没有知识数据'):
            read_deletion_workbook(self.path)


class MatchingTests(unittest.TestCase):
    def test_all_business_columns_participate_and_text_is_not_fuzzy(self):
        source = fixture(1)
        row = map_snapshot(source)['rows'][0]
        for index in range(len(row)):
            changed = list(row)
            changed[index] += 'changed'
            with self.subTest(column=index):
                plan = build_deletion_plan(loaded_rows([changed]), source)
                self.assertEqual(plan['targets'], [])
                self.assertEqual(plan['skipped'][0]['candidate_count'], 0)
        self.assertEqual(len(build_deletion_plan(loaded_rows([row]), source)['targets']), 1)

    def test_goods_order_and_line_endings_do_not_prevent_exact_business_match(self):
        source = fixture(2)
        row = map_snapshot(source)['rows'][0]
        row[3] = '\n'.join(reversed(row[3].split('\n')))
        row[2] = row[2].replace('\r\n', '\n')
        plan = build_deletion_plan(loaded_rows([row]), source)
        self.assertEqual(len(plan['targets']), 1)
        self.assertEqual(plan['targets'][0]['goods_count'], 2)

    def test_split_or_merged_goods_and_repeated_input_rows_delete_one_real_item(self):
        source = fixture(205)
        rows = map_snapshot(source)['rows']
        split = build_deletion_plan(loaded_rows(rows+[rows[0]]), source)
        self.assertEqual((split['matched_rows'], len(split['targets'])), (4,1))
        merged = list(rows[0]);merged[3] = '\n'.join(row[3] for row in rows)
        plan = build_deletion_plan(loaded_rows([merged]), source)
        self.assertEqual(len(plan['targets']), 1)
        self.assertEqual(plan['targets'][0]['goods_count'], 205)

    def test_independent_backend_items_with_different_goods_remain_independent(self):
        source = fixture(2)
        conditions = source['scenes'][0]['biz_kb_qa_conditions']
        conditions[0]['relation_ids'] = [1]
        second = copy.deepcopy(conditions[0]);second['id'] = 12
        second['relation_ids'] = [2];second['biz_kb_qa_content_v2s'][0]['id'] = 101
        conditions.append(second)
        rows = map_snapshot(source)['rows']
        plan = build_deletion_plan(loaded_rows(rows), source)
        self.assertEqual(len(plan['targets']), 2)
        self.assertEqual({x['content_id'] for x in plan['targets']}, {100,101})

    def test_ambiguous_candidates_are_globally_blocked_without_affecting_other_items(self):
        source = fixture(101)
        conditions = source['scenes'][0]['biz_kb_qa_conditions']
        original = conditions[0]
        second = copy.deepcopy(original);second['id'] = 12
        second['relation_ids'] = list(range(1,101));second['biz_kb_qa_content_v2s'][0]['id'] = 101
        third = copy.deepcopy(second);third['id'] = 13
        third['biz_kb_qa_content_v2s'][0].update(id=102, content='【另一知识】其他正文')
        conditions.extend([second,third])
        rows = map_snapshot(source)['rows']
        first_chunk = rows[0]
        full_first = list(first_chunk);full_first[3] += '\n'+rows[1][3]
        plan = build_deletion_plan(loaded_rows([first_chunk, full_first, rows[-1]]), source)
        self.assertEqual([x['content_id'] for x in plan['targets']], [102])
        self.assertEqual(len(plan['skipped']), 2)
        self.assertEqual(plan['skipped'][0]['candidate_count'], 2)
        self.assertIn('其他多重匹配', plan['skipped'][1]['reason'])

    def test_known_agent_page_disambiguates_but_a_renamed_page_does_not_guess(self):
        source = fixture(1)
        condition = source['scenes'][0]['biz_kb_qa_conditions'][0]
        agent = copy.deepcopy(condition['biz_kb_qa_content_v2s'][0]);agent.update(id=101,knowledge_type=3)
        condition['biz_kb_qa_content_v2s'].append(agent)
        row = map_snapshot(source)['rows'][0]
        regular = build_deletion_plan(loaded_rows([row]), source)
        self.assertEqual([x['content_id'] for x in regular['targets']], [100])
        named_agent = build_deletion_plan(loaded_rows([row],knowledge='agent'), source)
        self.assertEqual([x['content_id'] for x in named_agent['targets']], [101])
        unknown = build_deletion_plan(loaded_rows([row],knowledge=None), source)
        self.assertEqual(unknown['targets'], [])
        self.assertEqual(unknown['skipped'][0]['candidate_count'], 2)

    def test_legacy_identifiers_and_fingerprint_have_no_credentials_or_input_mutation(self):
        source = fixture(1)
        condition = source['scenes'][0]['biz_kb_qa_conditions'][0]
        condition['biz_kb_qa_contents'] = condition.pop('biz_kb_qa_content_v2s')
        source['catalog_meta']['is_v2'] = False
        row = map_snapshot(source)['rows'][0]
        loaded = loaded_rows([row])
        original_source,original_loaded = copy.deepcopy(source),copy.deepcopy(loaded)
        plan = build_deletion_plan(loaded, source)
        self.assertEqual(plan['targets'][0]['content_version'], 'legacy')
        self.assertEqual(plan['targets'][0]['scene_id'], 9)
        self.assertNotIn('DO_NOT_STORE_SECRET', json.dumps(plan))
        self.assertEqual(source, original_source)
        self.assertEqual(loaded, original_loaded)

    def test_actual_content_array_determines_version_even_with_catalog_fallback(self):
        for catalog_v2 in (True, False):
            with self.subTest(catalog_v2=catalog_v2):
                source = fixture(1)
                source['catalog_meta']['is_v2'] = catalog_v2
                condition = source['scenes'][0]['biz_kb_qa_conditions'][0]
                actual_field = 'biz_kb_qa_contents' if catalog_v2 else 'biz_kb_qa_content_v2s'
                other_field = 'biz_kb_qa_content_v2s' if catalog_v2 else 'biz_kb_qa_contents'
                contents = condition['biz_kb_qa_content_v2s']
                condition[actual_field] = contents
                condition[other_field] = []
                row = map_snapshot(source)['rows'][0]
                plan = build_deletion_plan(loaded_rows([row]), source)
                self.assertEqual(plan['targets'][0]['content_version'], 'legacy' if catalog_v2 else 'v2')

    def test_wrong_shop_missing_repository_or_invalid_backend_identifier_stops_plan(self):
        source = fixture(1)
        row = map_snapshot(source)['rows'][0]
        mixed = copy.deepcopy(source);mixed['scenes'][0]['biz_kb_qa_conditions'][0]['shop_id']=92
        with self.assertRaises(ExportError):
            build_deletion_plan(loaded_rows([row]), mixed)
        mixed = copy.deepcopy(source);mixed['scenes'][0]['biz_kb_qa_conditions'][0]['biz_kb_qa_content_v2s'][0]['shop_id']=92
        with self.assertRaises(ExportError):
            build_deletion_plan(loaded_rows([row]), mixed)
        custom = loaded_rows([['']*12], repository='custom')
        with self.assertRaises(ExportError):
            build_deletion_plan(custom, source)
        invalid = copy.deepcopy(source);invalid['scenes'][0]['biz_kb_qa_conditions'][0]['biz_kb_qa_content_v2s'][0]['id']=False
        with self.assertRaises(ExportError):
            build_deletion_plan(loaded_rows([row]), invalid)

    def test_fingerprint_ignores_sibling_delete_clocks_but_tracks_real_item_changes(self):
        condition = fixture(1)['scenes'][0]['biz_kb_qa_conditions'][0]
        content = condition['biz_kb_qa_content_v2s'][0]
        expected = condition_content_fingerprint(condition,content)
        read_back = dict(condition, is_v2=True, UpdatedAt='later', CreatedAt='earlier',
                         associated_display_object={'name':'derived'})
        read_back['biz_kb_qa_content_v2s'] = []
        self.assertEqual(condition_content_fingerprint(read_back,content), expected)
        changed = dict(condition, auto_send_type=[2])
        self.assertNotEqual(condition_content_fingerprint(changed,content), expected)
        self.assertNotEqual(condition_content_fingerprint(condition,dict(content,updated_at='later')), expected)


if __name__ == '__main__':
    unittest.main()
