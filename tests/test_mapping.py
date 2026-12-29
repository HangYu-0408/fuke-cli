"""Behavioral tests use synthetic data only; no customer fixtures or network."""
import copy
import hashlib
import pathlib
import unittest

from fuke.knowledge.common import ExportError
from fuke.knowledge.qa_mapping import CUSTOM_HEADERS, HEADERS, map_snapshot


def fixture(platform='taobao', text='【合成问题】合成正文'):
    return {
        'config': {'shop_id': 10, 'shop_name': '合成测试店', 'platform': platform},
        'catalog_meta': {'is_v2': True},
        'scenes': [{'id': 100, 'title': '合成场景', 'biz_kb_qa_conditions': [{
            'id': 200, 'shop_id': 10, 'merchant_relation_type': 0, 'relation_ids': [],
            'order_relation_type_list': [2], 'sub_order_type_list': [4],
            'timeliness_type': 0, 'timeliness_id': None, 'step_order_status': 1,
            'csr_relation_type': 1, 'csr_type': 0, 'csr_ids': [],
            'auto_send_type': [1, 2, 3], 'biz_kb_qa_content_v2s': [
                {'id': 300, 'content': text, 'knowledge_type': 1, 'enabled': True}],
            'biz_kb_qa_contents': [],
        }]}], 'products': [], 'categories': [],
    }


def condition(snapshot):
    return snapshot['scenes'][0]['biz_kb_qa_conditions'][0]


class MappingTests(unittest.TestCase):
    def test_custom_questions_and_keyword_groups_are_independent_optional_raw_fields(self):
        cases = [
            ('怎么安装;安装费用多少', '安装+费用;预约+师傅'),
            ('', '安装+费用;预约+师傅'),
            ('能否自提？;到哪里取货？', ''),
            (None, None),
        ]
        for customer_questions, groups in cases:
            with self.subTest(questions=customer_questions, groups=groups):
                source = fixture()
                source['scenes'][0].update(question=customer_questions, title=groups)
                original = copy.deepcopy(source)
                result = map_snapshot(source, repository='custom')
                row = result['rows'][0]
                self.assertEqual(len(row), 12)
                self.assertEqual(row[:4], [customer_questions or '', groups or '', '合成问题', '合成正文'])
                self.assertEqual(row[4:], ['', '发货前', '', '', '', '开启', '开启', '开启'])
                self.assertEqual(result['headers'], CUSTOM_HEADERS)
                self.assertEqual(CUSTOM_HEADERS, ['顾客问法', '关键词组', *HEADERS[1:]])
                self.assertEqual(result['summary']['output_columns'], 12)
                self.assertEqual(result['summary']['first_column'], '顾客问法')
                self.assertEqual(result['summary']['repository'], 'custom')
                self.assertEqual(result['summary']['unmapped'], [])
                self.assertEqual(result['manifest'][0]['repository'], 'custom')
                self.assertEqual(result['manifest'][0]['sheet_name'], '自定义知识库')
                self.assertEqual(source, original)

    def test_agent_binding_metadata_routes_each_custom_item_without_rewriting_it(self):
        source = fixture()
        source['scenes'][0].update(question='合成顾客问法', title='型号+适配;推荐')
        contents = condition(source)['biz_kb_qa_content_v2s']
        contents.extend([
            {'id': 301, 'content': '【元数据类型关联】正文\r\n第二段', 'knowledge_type': 1,
             'tag_meta': [{'type': 'custom_agent', 'agent_id': None}]},
            {'id': 302, 'content': '【元数据ID关联】正文不含标签', 'knowledge_type': 1,
             'tag_meta': [{'agent_id': 'synthetic-agent-id'}]},
            {'id': 303, 'content': '【未关联】普通正文', 'knowledge_type': 1,
             'tag_meta': [{'agent_id': ''}, {'agent_id': None}, {'agent_id': 0},
                          {'agent_id': '0'}, {'agent_id': True}, 'not-a-binding']},
        ])
        result = map_snapshot(source, repository='custom')
        self.assertEqual([row[2] for row in result['rows']], ['合成问题', '未关联'])
        self.assertEqual([row[2] for row in result['agent_rows']], ['元数据类型关联', '元数据ID关联'])
        self.assertEqual(result['agent_rows'][0][3], '正文\r\n第二段')
        self.assertTrue(all(row[1] == '型号+适配;推荐'
                            for row in result['rows'] + result['agent_rows']))
        self.assertEqual([(entry['repository'], entry['sheet_name'], entry['excel_row'])
                          for entry in result['manifest']],
                         [('custom', '自定义知识库', 2), ('custom', '自定义Agent知识', 2),
                          ('custom', '自定义Agent知识', 3), ('custom', '自定义知识库', 3)])
        self.assertEqual((result['summary']['normal_knowledge_count'],
                          result['summary']['agent_knowledge_count']), (2, 2))
        # The same explicit binding is also honored in the original QA library.
        qa = map_snapshot(source)
        self.assertEqual([row[1] for row in qa['agent_rows']], ['元数据类型关联', '元数据ID关联'])
        self.assertEqual(len(qa['rows'][0]), 11)
        self.assertEqual(qa['headers'], HEADERS)
        self.assertTrue(all(item['repository'] == 'qa' for item in qa['manifest']))

    def test_custom_product_splits_keep_groups_and_all_platform_ids_in_column_e(self):
        source = fixture()
        source['scenes'][0].update(question='顾客问题甲;顾客问题乙', title='甲+乙;丙+丁')
        ids = list(range(1, 202))
        condition(source).update(merchant_relation_type=1, relation_ids=ids)
        condition(source)['biz_kb_qa_content_v2s'].append({
            'id': 301, 'content': '【合成Agent问题】{自定义Agent}@合成流程', 'knowledge_type': 3})
        expected = ['000' + str(10**24 + identity) for identity in ids]
        source['products'] = [{'id': identity, 'shop_id': 10, 'c_id': value}
                              for identity, value in zip(ids, expected)]
        original = copy.deepcopy(source)
        result = map_snapshot(source, repository='custom')
        for key in ('rows', 'agent_rows'):
            self.assertEqual([len(row) for row in result[key]], [12, 12, 12])
            self.assertEqual([len(row[4].split('\n')) for row in result[key]], [100, 100, 1])
            self.assertEqual([value for row in result[key] for value in row[4].split('\n')], expected)
            self.assertTrue(all(row[0] == '顾客问题甲;顾客问题乙' and row[1] == '甲+乙;丙+丁'
                                for row in result[key]))
        summary = result['summary']
        self.assertEqual((summary['source_knowledge_count'], summary['output_data_rows'],
                          summary['normal_data_rows'], summary['agent_data_rows']), (2, 6, 3, 3))
        self.assertEqual(summary['extra_rows_due_to_product_splits'], 4)
        self.assertEqual(summary['unmapped'], [])
        self.assertEqual(source, original)

    def test_custom_optional_fields_still_report_unsupported_text_without_losing_source(self):
        source = fixture()
        source['scenes'][0].update(question=['not', 'text'], title='关键词\x00尾部')
        before = copy.deepcopy(source)
        result = map_snapshot(source, repository='custom')
        self.assertEqual((result['rows'][0][0], result['rows'][0][1]), ('', ''))
        self.assertEqual({item['field'] for item in result['summary']['unmapped']},
                         {'顾客问法', '关键词组'})
        self.assertFalse(result['summary']['core_fields_complete'])
        self.assertEqual(source, before)
        source['scenes'][0].update(question='', title='😀'*16384)
        result = map_snapshot(source, repository='custom')
        self.assertEqual(result['rows'][0][1], '')
        self.assertEqual(result['summary']['unmapped'][0]['field'], '关键词组')
        self.assertEqual(result['summary']['unmapped'][0]['source_utf16_length'], 32768)

    def test_custom_missing_content_heading_is_reported_while_empty_retrieval_fields_are_normal(self):
        source = fixture(text='原文无括号标题\r\n仍保留正文')
        source['scenes'][0].update(question='', title='')
        result = map_snapshot(source, repository='custom')
        self.assertEqual(result['rows'][0][:4], ['', '', '', '原文无括号标题\r\n仍保留正文'])
        self.assertEqual({entry['field'] for entry in result['summary']['unmapped']}, {'知识问题'})
        self.assertFalse(result['summary']['core_fields_complete'])
        condition(source)['biz_kb_qa_content_v2s'][0]['content'] = '【合成问题】'
        empty_body = map_snapshot(source, repository='custom')
        self.assertEqual({entry['field'] for entry in empty_body['summary']['core_field_issues']},
                         {'知识内容'})
        with self.assertRaises(ExportError):
            map_snapshot(source, repository='unknown')

    def test_four_platform_status_rules_include_douyin_closed_states(self):
        cases = [
            ('taobao', [1, 3, 4], [15, 5, 11, 17, 19],
             '售前（未下单）,发货后（部分发货）,售后（商家同意退款,退款关闭,交易关闭）'),
            ('dd', [1, 3, 4], [15, 5, 6, 11, 17, 19, 21],
             '售前（未下单）,发货后,售后（商家同意退款,退款关闭,交易关闭）'),
            ('pdd', [1, 3, 4], [15, 5, 6, 11, 17, 19, 21],
             '售前（未下单）,发货后,售后（商家同意退款）'),
            ('jd', [1, 3, 4], [15, 5, 6, 9, 10, 7, 17, 19],
             '售前（未下单）,发货后,售后'),
        ]
        for platform, mains, subs, expected in cases:
            with self.subTest(platform=platform):
                source = fixture(platform)
                condition(source).update(order_relation_type_list=mains, sub_order_type_list=subs)
                result = map_snapshot(source)
                self.assertEqual(result['rows'][0][4], expected)
                self.assertEqual(result['summary']['unmapped'], [])

    def test_known_platform_legacy_codes_are_filtered_but_unknown_codes_are_visible(self):
        source = fixture('pdd')
        condition(source).update(order_relation_type_list=[1, 2, 3, 4],
                                 sub_order_type_list=list(range(1, 22)))
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][4], '售前,发货前,发货后,售后')
        self.assertEqual(result['summary']['unmapped'], [])
        self.assertEqual(result['summary']['legacy_status_condition_count'], 1)
        self.assertEqual(set(result['summary']['mapping_notes'][0]['ignored_sub_status_codes']),
                         {3, 7, 8, 16, 17, 18, 19, 21})
        condition(source)['sub_order_type_list'].append(999)
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][4], '')
        self.assertTrue(any(x['field'] == '订单状态' and x['content_id'] == 300
                            for x in result['summary']['unmapped']))

    def test_child_separator_changes_without_rewriting_punctuation_inside_a_status_name(self):
        source = fixture()
        condition(source).update(order_relation_type_list=[1, 4],
                                 sub_order_type_list=[15, 2, 18, 19])
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][4],
                         '售前（未下单,未付款）,售后（换货中，等待顾客确认收货,交易关闭）')
        self.assertEqual(result['summary']['unmapped'], [])

    def test_mixed_condition_routes_each_agent_knowledge_to_its_own_sheet(self):
        source = fixture()
        contents = condition(source)['biz_kb_qa_content_v2s']
        contents.extend([
            {'id': 301, 'content': '【标签关联】{自定义Agent}@合成流程', 'knowledge_type': 1},
            {'id': 302, 'content': '【第二普通问题】普通正文', 'knowledge_type': 1},
            {'id': 303, 'content': '【类型关联】' + '长文本😀' * 20, 'knowledge_type': 3},
        ])
        original = copy.deepcopy(source)
        result = map_snapshot(source)
        self.assertEqual([row[1] for row in result['rows']], ['合成问题', '第二普通问题'])
        self.assertEqual([row[1] for row in result['agent_rows']], ['标签关联', '类型关联'])
        self.assertEqual(result['agent_rows'][0][2], '{自定义Agent}@合成流程')
        self.assertEqual(result['agent_rows'][1][2], '长文本😀' * 20)
        self.assertEqual([(entry['content_id'], entry['sheet_name'], entry['excel_row'], entry['is_agent'])
                          for entry in result['manifest']],
                         [(300, '导入模板', 2, False), (301, '关联Agent知识', 2, True),
                          (302, '导入模板', 3, False), (303, '关联Agent知识', 3, True)])
        summary = result['summary']
        self.assertEqual((summary['source_knowledge_count'], summary['normal_knowledge_count'],
                          summary['agent_knowledge_count']), (4, 2, 2))
        self.assertEqual((summary['output_data_rows'], summary['normal_data_rows'],
                          summary['agent_data_rows']), (4, 2, 2))
        self.assertEqual(summary['max_cell_characters'], 80)
        self.assertEqual(summary['max_cell_utf16_units'], 100)
        self.assertEqual(summary['unmapped'], [])
        self.assertEqual(source, original)

    def test_product_splits_cover_both_sheets_without_losing_associations_or_counts(self):
        source = fixture()
        ids = list(range(1, 202))
        condition(source).update(merchant_relation_type=1, relation_ids=ids)
        condition(source)['biz_kb_qa_content_v2s'].append(
            {'id': 301, 'content': '【关联流程】{自定义Agent}@合成流程', 'knowledge_type': 3})
        expected_ids = [str(10 ** 24 + identity) for identity in ids]
        source['products'] = [{'id': identity, 'shop_id': 10, 'c_id': cid}
                              for identity, cid in zip(ids, expected_ids)]
        result = map_snapshot(source)
        for key in ('rows', 'agent_rows'):
            with self.subTest(sheet=key):
                self.assertEqual([len(row[3].split('\n')) for row in result[key]], [100, 100, 1])
                self.assertEqual([identity for row in result[key] for identity in row[3].split('\n')],
                                 expected_ids)
                self.assertTrue(all(row[4:] == result['rows'][0][4:] for row in result[key]))
        summary = result['summary']
        self.assertEqual((summary['source_knowledge_count'], summary['output_data_rows'],
                          summary['normal_data_rows'], summary['agent_data_rows']), (2, 6, 3, 3))
        self.assertEqual(summary['extra_rows_due_to_product_splits'], 4)
        self.assertEqual(summary['split_condition_count'], 1)
        self.assertEqual(summary['split_conditions'][0]['knowledge_count'], 2)
        self.assertEqual([entry['excel_row'] for entry in result['manifest']], [2, 3, 4, 2, 3, 4])
        self.assertEqual([entry['binding_batch'] for entry in result['manifest']], [1, 2, 3, 1, 2, 3])
        self.assertEqual(summary['unmapped'], [])

    def test_agent_only_library_has_an_empty_import_page_and_preserves_full_source_count(self):
        source = fixture(text='【仅关联流程】{自定义Agent}@合成流程')
        result = map_snapshot(source)
        self.assertEqual(result['rows'], [])
        self.assertEqual(len(result['agent_rows']), 1)
        self.assertEqual(result['summary']['source_knowledge_count'], 1)
        self.assertEqual(result['summary']['normal_knowledge_count'], 0)
        self.assertEqual(result['summary']['agent_knowledge_count'], 1)
        self.assertEqual(result['summary']['output_data_rows'], 1)
        self.assertEqual(result['summary']['extra_rows_due_to_product_splits'], 0)

    def test_product_batching_preserves_all_literal_long_ids_and_deduplicates_relations(self):
        source = fixture()
        ids = list(range(1, 202))
        condition(source).update(merchant_relation_type=1, relation_ids=ids + [1, 2])
        expected = ['000' + str(10 ** 24 + x) for x in ids]
        source['products'] = [{'id': x, 'shop_id': 10, 'c_id': cid}
                              for x, cid in zip(ids, expected)]
        result = map_snapshot(source)
        self.assertEqual([len(x[3].split('\n')) for x in result['rows']], [100, 100, 1])
        self.assertEqual([v for row in result['rows'] for v in row[3].split('\n')], expected)
        self.assertTrue(all(isinstance(v, str) for row in result['rows'] for v in row))
        self.assertEqual(result['summary']['source_knowledge_count'], 1)
        self.assertEqual(result['summary']['output_data_rows'], 3)
        self.assertEqual([x['binding_batch'] for x in result['manifest']], [1, 2, 3])
        self.assertEqual(result['summary']['unmapped'], [])

    def test_missing_binding_does_not_silently_export_a_partial_association(self):
        source = fixture()
        condition(source).update(merchant_relation_type=1, relation_ids=[1, 2])
        source['products'] = [{'id': 1, 'c_id': '90000000000000000001'}]
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][3], '')
        issue = next(x for x in result['summary']['unmapped'] if x['field'] == '绑定商品')
        self.assertEqual(issue['missing_product_ids'], ['2'])
        self.assertEqual(issue['content_id'], 300)

    def test_wrapped_categories_and_named_csr_time_presale_fields(self):
        source = fixture()
        condition(source).update(merchant_relation_type=2, relation_ids=[1, 2],
                                 timeliness_type=1, timeliness_id=5,
                                 biz_kb_qa_timeliness={'id': 5, 'name': '合成活动'},
                                 step_order_status=3, csr_relation_type=2,
                                 csr_type=1, csr_ids=[7, 8])
        source['categories'] = {'data': {'list': [
            {'id': 1, 'shop_id': 10, 'category_name': '合成分类甲'},
            {'id': 2, 'shop_id': 10, 'category_name': '合成分类乙'}]}}
        source['csr_types'] = {'data': [{'id': 7, 'name': '合成售前组'},
                                        {'id': 8, 'name': '合成售后组'}]}
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][3:8], [
            '合成分类甲，合成分类乙', '发货前', '合成活动', '定金已付尾款未付',
            '合成售前组,合成售后组'])
        self.assertEqual(result['summary']['unmapped'], [])
        condition(source).update(csr_type=2, csr_ids=[9])
        source['csr_users'] = {'data': {'list': [{'ID': 9, 'nickName': '合成客服甲'}]}}
        self.assertEqual(map_snapshot(source)['rows'][0][7], '合成客服甲')

    def test_tag_chain_crlf_boundary_only_and_snapshot_unchanged(self):
        text = ('【合成问题】{推理}\r\n \t{待办@默认}\n  第一段\r\n'
                '正文内部{待办@默认}\n下一段\n{"sample": "value"}\n尾段')
        source = fixture(text=text)
        original = copy.deepcopy(source)
        result = map_snapshot(source)
        expected = ('{推理} \t{待办@默认}  第一段\r\n'
                    '正文内部{待办@默认}\n下一段\n{"sample": "value"}\n尾段')
        self.assertEqual(result['rows'][0][:3], ['合成场景', '合成问题', expected])
        self.assertEqual(result['manifest'][0]['content_sha256'], hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(source, original)

    def test_adjacent_known_tags_are_supported_and_json_braces_are_not_tags(self):
        source = fixture(text='【合成问题】{推理}{原话复述}\n正文\n正常分段')
        self.assertEqual(map_snapshot(source)['rows'][0][2], '{推理}{原话复述}正文\n正常分段')
        source = fixture(text='【合成问题】{"key": 1}\r\n正文\n{未知标签}\n下一段')
        self.assertEqual(map_snapshot(source)['rows'][0][2],
                         '{"key": 1}\r\n正文\n{未知标签}\n下一段')

    def test_missing_title_keeps_all_body_text_and_reports_core_field(self):
        source = fixture(text='没有括号标题\n原始正文')
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][1:3], ['', '没有括号标题\n原始正文'])
        self.assertFalse(result['summary']['core_fields_complete'])
        self.assertTrue(any(x['field'] == '知识问题' and x['content_id'] == 300
                            for x in result['summary']['core_field_issues']))

    def test_missing_scene_and_empty_body_are_identified_by_knowledge_id(self):
        source = fixture(text='【合成问题】')
        source['scenes'][0]['title'] = None
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][:3], ['', '合成问题', ''])
        self.assertEqual({x['field'] for x in result['summary']['core_field_issues']},
                         {'场景', '知识内容'})
        self.assertTrue(all(x['content_id'] == 300 for x in result['summary']['core_field_issues']))

    def test_unknown_mapped_conditions_are_blank_and_each_reason_is_visible(self):
        source = fixture()
        condition(source).update(merchant_relation_type=99, order_relation_type_list=[99],
                                 sub_order_type_list=[999], timeliness_type=2,
                                 timeliness_id=0, step_order_status=99,
                                 csr_relation_type=2, csr_type=99, csr_ids=[1],
                                 auto_send_type=[99])
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][:3], ['合成场景', '合成问题', '合成正文'])
        self.assertEqual(result['rows'][0][3:], [''] * 8)
        self.assertEqual({x['field'] for x in result['summary']['unmapped']},
                         {'绑定商品', '订单状态', '知识时效', '预售状态', '限定客服',
                          '人机协同开关', '智能转接开关', '夜间值守开关'})
        self.assertTrue(all(x['content_id'] == 300 and x['reason']
                            for x in result['summary']['unmapped']))

    def test_over_2000_is_preserved_and_over_excel_utf16_limit_is_not_truncated(self):
        source = fixture(text='【合成问题】' + '字' * 2001)
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][2], '字' * 2001)
        self.assertTrue(any(x['field'] == '知识内容' for x in result['summary']['mapping_notes']))
        self.assertEqual(result['summary']['unmapped'], [])
        body = '😀' * 16384  # 32,768 UTF-16 units, despite fewer Python characters.
        source = fixture(text='【合成问题】' + body)
        before = copy.deepcopy(source)
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][2], '')
        self.assertFalse(result['summary']['mapping_complete'])
        self.assertEqual(result['summary']['source_knowledge_count'], 1)
        self.assertTrue(any(x.get('source_utf16_length') == 32768 and x['content_id'] == 300
                            for x in result['summary']['unmapped']))
        self.assertEqual(source, before)

    def test_illegal_xml_characters_are_visible_and_original_is_retained(self):
        source = fixture(text='【合成问题】原文\x00尾部')
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][2], '')
        self.assertTrue(any(x.get('character') == 'U+0000' for x in result['summary']['core_field_issues']))
        self.assertIn('\x00', condition(source)['biz_kb_qa_content_v2s'][0]['content'])

    def test_empty_send_array_is_all_off_missing_is_blank_and_fallback_is_per_content(self):
        source = fixture()
        condition(source)['auto_send_type'] = []
        condition(source)['biz_kb_qa_content_v2s'][0]['auto_send_types'] = [1, 2, 3]
        self.assertEqual(map_snapshot(source)['rows'][0][8:], ['关闭'] * 3)
        condition(source).pop('auto_send_type')
        contents = condition(source)['biz_kb_qa_content_v2s']
        contents[0].pop('auto_send_types')
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][8:], [''] * 3)
        self.assertEqual({x['field'] for x in result['summary']['unmapped']},
                         {'人机协同开关', '智能转接开关', '夜间值守开关'})
        contents[0]['auto_send_types'] = [1]
        contents.append({'id': 301, 'content': '【另一合成问题】正文', 'auto_send_types': [2, 3]})
        result = map_snapshot(source)
        self.assertEqual(result['rows'][0][8:], ['开启', '关闭', '关闭'])
        self.assertEqual(result['rows'][1][8:], ['关闭', '开启', '开启'])

    def test_version_selection_and_empty_array_fallback_do_not_merge_generations(self):
        source = fixture()
        condition(source)['biz_kb_qa_contents'] = [{'id': 301, 'content': '【旧问题】旧正文'}]
        self.assertEqual(map_snapshot(source)['rows'][0][1:3], ['合成问题', '合成正文'])
        source['catalog_meta']['is_v2'] = False
        self.assertEqual(map_snapshot(source)['rows'][0][1:3], ['旧问题', '旧正文'])
        condition(source)['biz_kb_qa_contents'] = []
        self.assertEqual(map_snapshot(source)['rows'][0][1:3], ['合成问题', '合成正文'])
        source.pop('catalog_meta')
        self.assertEqual(map_snapshot(source)['summary']['source_knowledge_count'], 1)
        condition(source)['biz_kb_qa_contents'] = [{'id': 301, 'content': '【旧问题】旧正文'}]
        with self.assertRaises(ExportError):
            map_snapshot(source)

    def test_empty_library_is_valid_and_unsupported_settings_are_counts_only(self):
        source = fixture()
        source['scenes'] = []
        result = map_snapshot(source)
        self.assertEqual(result['rows'], [])
        self.assertEqual(result['summary']['source_knowledge_count'], 0)
        source = fixture(text='【合成问题】{自定义Agent}@合成流程')
        condition(source).update(relation_sku_ids=[1], exclude_relation_ids=[2],
                                 goods_title_relation_type=1)
        content = condition(source)['biz_kb_qa_content_v2s'][0]
        content.update(enabled=False, knowledge_type=3)
        summary = map_snapshot(source)['summary']
        for key in ('inactive_knowledge_count', 'agent_knowledge_count', 'sku_condition_count',
                    'excluded_product_condition_count', 'goods_title_condition_count'):
            self.assertEqual(summary[key], 1)
        self.assertEqual(summary['unmapped'], [])


if __name__ == '__main__':
    unittest.main()
