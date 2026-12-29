"""Selected exports contain only the requested repository and knowledge type."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from fuke.knowledge.common import ExportError
from fuke.knowledge.export_service import export_snapshot, load_snapshot
from synthetic import fixture, cells


def both_repositories(goods=101):
    source = fixture(goods)
    qa = source['scenes'][0]['biz_kb_qa_conditions'][0]
    qa['biz_kb_qa_content_v2s'].append({
        'id': 101, 'knowledge_type': 3, 'content': '【合成问答Agent】{自定义Agent}@合成Agent'})
    custom = copy.deepcopy(source['scenes'])
    custom[0].update(id=19, title='安装+费用;师傅', question='可以免费安装吗;怎么联系师傅',
                     reg_ex='^(?=.*安装)(?=.*费用).*$|^(?=.*师傅).*$')
    condition = custom[0]['biz_kb_qa_conditions'][0]
    condition['id'] = 21
    condition['biz_kb_qa_content_v2s'] = [
        {'id': 200, 'knowledge_type': 1, 'content': '【合成自定义】自定义正文\r\n保留下一行'},
        {'id': 201, 'knowledge_type': 1, 'content': '【合成自定义Agent】Agent正文',
         'tag_meta': [{'type': 'custom_agent', 'agent_id': 'synthetic-agent-id'}]},
    ]
    source.update(custom_scenes=custom, custom_catalog_meta={'is_v2': True, 'total': 1},
                  collected_repositories=['qa', 'custom'])
    return source


def workbook_names(path):
    with zipfile.ZipFile(path) as z:
        ns = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        return [x.get('name') for x in ET.fromstring(z.read('xl/workbook.xml')).find('m:sheets', ns)]


class SelectionTests(unittest.TestCase):
    def test_all_nine_combinations_preserve_exact_fields_and_product_batches(self):
        source = both_repositories()
        for repository in ('all', 'qa', 'custom'):
            for knowledge in ('all', 'normal', 'agent'):
                with self.subTest(repository=repository, knowledge=knowledge), tempfile.TemporaryDirectory() as folder:
                    result = export_snapshot(source, folder, repository=repository, knowledge=knowledge)
                    repos = ['qa', 'custom'] if repository == 'all' else [repository]
                    types = ['normal', 'agent'] if knowledge == 'all' else [knowledge]
                    keys = [r + '_' + t for r in repos for t in types]
                    self.assertEqual([x['key'] for x in result['sheets']], keys)
                    self.assertEqual(result['source_knowledge_count'], len(keys))
                    self.assertEqual(result['output_data_rows'], len(keys)*2)
                    self.assertEqual(result['unmapped'], [])
                    expected_names = [x['name'] for x in result['sheets']]
                    self.assertEqual(workbook_names(result['xlsx']), expected_names[:1] + ['模板使用说明'] + expected_names[1:])
                    for sheet in result['sheets']:
                        values = cells(result['xlsx'], sheet['name'])
                        goods_col = 'E' if sheet['kind'] == 'custom' else 'D'
                        self.assertEqual([len(values[f'{goods_col}{n}'].split('\n')) for n in (2, 3)], [100, 1])
                        self.assertEqual(values[f'{goods_col}3'], '900000000000000101')
                        if sheet['kind'] == 'custom':
                            self.assertEqual(sheet['columns'], 12)
                            self.assertEqual(values['A1'], '顾客问法')
                            self.assertEqual(values['A2'], '可以免费安装吗;怎么联系师傅')
                            self.assertEqual(values['B1'], '关键词组')
                            self.assertEqual(values['B2'], '安装+费用;师傅')
                            if sheet['key'] == 'custom_normal':
                                self.assertEqual(values['C2'], '合成自定义')
                                self.assertEqual(values['D2'], '自定义正文\r\n保留下一行')
                        else:
                            self.assertEqual(sheet['columns'], 11)
                            self.assertEqual(values['A2'], '物流问题')
                    manifest = json.loads((Path(result['snapshot']).parent/'row_manifest.json').read_text('utf-8'))
                    self.assertEqual(len(manifest), len(keys)*2)
                    self.assertEqual({x['repository'] for x in manifest}, set(repos))

    def test_old_snapshot_cannot_claim_custom_was_collected(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ExportError, '未采集'):
                export_snapshot(fixture(1), folder, repository='all')
            self.assertEqual(list(Path(folder).iterdir()), [])
            result = export_snapshot(fixture(1), folder)
            self.assertEqual(result['repository_scope'], 'qa')

    def test_filter_excludes_unmapped_issues_of_knowledge_not_being_exported(self):
        source = both_repositories(1)
        source['scenes'][0]['biz_kb_qa_conditions'][0]['biz_kb_qa_content_v2s'][0]['content'] = '合成无标题正文'
        with tempfile.TemporaryDirectory() as folder:
            agent = export_snapshot(source, folder, repository='qa', knowledge='agent')
            self.assertEqual(agent['status'], 'completed')
            self.assertEqual(agent['unmapped'], [])
            normal = export_snapshot(source, folder, repository='qa', knowledge='normal')
            self.assertEqual(normal['status'], 'completed_with_unmapped_fields')
            self.assertEqual(normal['unmapped'][0]['repository'], 'qa')

    def test_empty_custom_scope_keeps_its_own_header_only(self):
        source = both_repositories(1)
        source['custom_scenes'] = []
        with tempfile.TemporaryDirectory() as folder:
            result = export_snapshot(source, folder, repository='custom', knowledge='agent')
            self.assertEqual(result['source_knowledge_count'], 0)
            self.assertEqual(result['sheets'][0]['key'], 'custom_agent')
            self.assertEqual(workbook_names(result['xlsx']), ['自定义Agent知识', '模板使用说明'])
            self.assertEqual(cells(result['xlsx'], '自定义Agent知识')['B1'], '关键词组')

    def test_replay_defaults_to_the_saved_export_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            first = export_snapshot(both_repositories(1), folder, repository='custom', knowledge='agent')
            second = export_snapshot(load_snapshot(first['snapshot']), folder)
            self.assertEqual((second['repository_scope'], second['knowledge_scope']), ('custom', 'agent'))
            self.assertEqual([x['key'] for x in second['sheets']], ['custom_agent'])

    def test_cli_accepts_independent_repository_and_agent_filters(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)/'input.json'
            source.write_text(json.dumps(both_repositories(1), ensure_ascii=False), encoding='utf-8')
            import contextlib, io
            from fuke.cli import main
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(['knowledge', 'rebuild', '--snapshot', str(source),
                             '--repository', 'custom', '--knowledge', 'agent', '--output-dir', str(Path(folder)/'out')])
            self.assertEqual(code, 0, output.getvalue())
            result = json.loads(output.getvalue())
            self.assertEqual(result['source_knowledge_count'], 1)
            self.assertEqual([x['key'] for x in result['sheets']], ['custom_agent'])


if __name__ == '__main__':
    unittest.main()
