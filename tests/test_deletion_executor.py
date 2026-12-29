"""Deletion uses only isolated files and deterministic in-memory API callbacks."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

from fuke.knowledge.common import ExportError
from fuke.knowledge.fuke_client import AuthenticationError, NetworkError
from fuke.knowledge.deletion_executor import execute_deletion
from fuke.knowledge.deletion_client import DeletionSkippedError


def target(index, condition=None):
    condition = index if condition is None else condition
    values = ['场景', f'合成问题{index}', '正文', '', '售前', '', '', '', '开启', '关闭', '关闭']
    row = {'sheet': '导入模板', 'excel_row': index+1, 'repository': 'qa', 'knowledge': 'normal', 'values': values}
    return {'key': f'qa:{condition}:{index}:v2', 'shop_id': 10, 'repository': 'qa',
            'condition_id': condition, 'content_id': index, 'content_version': 'v2',
            'fingerprint': f'fingerprint-{index}', 'rows': [row], 'values': values,
            'knowledge': 'normal', 'question': values[1], 'goods_count': 0}


def plan(targets, skipped=None):
    rows = [row for t in targets for row in t['rows']]
    return {'config': {'shop_id': 10, 'shop_name': '合成测试店', 'platform': 'taobao'},
            'loaded': {'rows': rows, 'file_path': 'synthetic.xlsx', 'file_sha256': 'synthetic'},
            'input_rows': len(rows)+len(skipped or []), 'matched_rows': len(rows),
            'targets': targets, 'skipped': skipped or []}


class MemoryBackend:
    def __init__(self, targets):
        self.alive = {t['key'] for t in targets}
        self.calls = []
        self.lock = threading.Lock()

    def delete(self, item):
        with self.lock:
            self.calls.append(item['key'])
            self.alive.remove(item['key'])

    def verify(self, item):
        with self.lock:
            return 'unchanged' if item['key'] in self.alive else 'absent'


class DeletionExecutorTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.output = Path(self.folder.name)/'结果 中文'

    def run_plan(self, original, backend=None, current=None, **kwargs):
        backend = backend or MemoryBackend(original['targets'])
        result = execute_deletion(original, current if current is not None else copy.deepcopy(original),
                                  self.output, backend.delete, backend.verify, **kwargs)
        return result, backend

    def test_interrupted_process_leaves_a_report_marked_pending_instead_of_empty_success(self):
        original = plan([target(1), target(2)])
        backend = MemoryBackend(original['targets'])
        def interrupted(item):
            backend.delete(item)
            raise SystemExit('simulated process termination')
        with self.assertRaises(SystemExit):
            execute_deletion(original, copy.deepcopy(original), self.output,
                             interrupted, backend.verify, concurrency=1)
        report = next(self.output.glob('*.xlsx'))
        with zipfile.ZipFile(report) as package:
            xml = ET.fromstring(package.read('xl/worksheets/sheet3.xml'))
            text = ''.join(xml.itertext())
            self.assertIn('任务尚未完成', text)
            self.assertEqual(len(xml.findall('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}sheetData/{http://schemas.openxmlformats.org/spreadsheetml/2006/main}row')), 3)

    def test_cross_condition_concurrency_is_bounded_and_same_condition_is_serial(self):
        targets = [target(i, (i-1)//2+1) for i in range(1,13)]
        backend = MemoryBackend(targets)
        active = 0
        peak = 0
        groups = set()
        overlap = []
        def delete(item):
            nonlocal active, peak
            with backend.lock:
                active += 1
                peak = max(peak, active)
                if item['condition_id'] in groups:
                    overlap.append(item['condition_id'])
                groups.add(item['condition_id'])
            time.sleep(0.015)
            backend.delete(item)
            with backend.lock:
                active -= 1
                groups.remove(item['condition_id'])
        backend.delete_one = delete
        result = execute_deletion(plan(targets), plan(copy.deepcopy(targets)), self.output,
                                  backend.delete_one, backend.verify, concurrency=4)
        self.assertEqual(result['deleted_count'], 12)
        self.assertEqual(len(backend.calls), 12)
        self.assertGreaterEqual(peak, 2)
        self.assertLessEqual(peak, 4)
        self.assertEqual(overlap, [])

    def test_same_target_from_multiple_rows_is_sent_once_and_ambiguities_are_reported(self):
        a = target(1)
        b = copy.deepcopy(a)
        b['rows'][0]['excel_row'] = 3
        skip = {**a['rows'][0], 'excel_row': 4, 'reason': '匹配到多条', 'candidate_count': 2}
        original = plan([a,b], [skip])
        result, backend = self.run_plan(original)
        self.assertEqual(result['planned_count'], 1)
        self.assertEqual(result['deleted_count'], 1)
        self.assertEqual(result['skipped_count'], 1)
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(len(result['deleted'][0]['rows']), 2)
        self.assertEqual(result['skipped'][0]['candidate_count'], 2)
        self.assertTrue(Path(result['report']).is_file())
        with zipfile.ZipFile(result['report']) as z:
            ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            self.assertEqual(len(ET.fromstring(z.read('xl/worksheets/sheet1.xml')).find('m:sheetData',ns)),2)
            self.assertEqual(len(ET.fromstring(z.read('xl/worksheets/sheet2.xml')).find('m:sheetData',ns)),2)

    def test_revalidation_never_follows_replacement_ids_or_changed_fingerprints(self):
        original = plan([target(1),target(2),target(3)])
        fresh = copy.deepcopy(original)
        fresh['targets'][0]['fingerprint'] = 'changed'
        fresh['targets'][1] = target(99)
        result, backend = self.run_plan(original, current=fresh)
        self.assertEqual(backend.calls, [target(3)['key']])
        self.assertEqual(result['deleted_count'], 1)
        self.assertEqual(result['skipped_count'], 2)
        self.assertEqual(result['skipped_target_count'], 2)

    def test_changed_absent_or_unknown_immediately_before_write_is_skipped(self):
        for state in ('changed','absent','unknown'):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as folder:
                original = plan([target(1)])
                calls=[]
                result=execute_deletion(original, original, folder, lambda t:calls.append(t),lambda t:state)
                self.assertEqual(calls, [])
                self.assertEqual(result['skipped_count'], 1)
                self.assertEqual(result['deleted_count'], 0)

    def test_new_ambiguity_after_confirmation_is_skipped_with_actual_candidate_count(self):
        original=plan([target(1)])
        skipped={**original['targets'][0]['rows'][0], 'reason':'当前匹配到多条记录', 'candidate_count':2}
        fresh=plan([], [skipped])
        result,backend=self.run_plan(original,current=fresh)
        self.assertEqual(backend.calls,[])
        self.assertEqual(result['skipped_count'],1)
        self.assertEqual(result['skipped'][0]['candidate_count'],2)

    def test_timeout_after_server_applied_is_confirmed_without_second_delete(self):
        original = plan([target(1)])
        backend = MemoryBackend(original['targets'])
        def delete(item):
            backend.delete(item)
            raise NetworkError('连接超时', kind='timeout', retryable=True)
        result=execute_deletion(original, original, self.output, delete, backend.verify)
        self.assertEqual(result['deleted_count'], 1)
        self.assertEqual(len(backend.calls), 1)

    def test_timeout_retries_once_only_when_fresh_target_is_unchanged(self):
        original = plan([target(1)])
        backend = MemoryBackend(original['targets'])
        attempts=[]
        def delete(item):
            attempts.append(item['key'])
            if len(attempts)==1:
                raise NetworkError('连接超时', kind='timeout')
            backend.delete(item)
        result=execute_deletion(original, original, self.output, delete, backend.verify)
        self.assertEqual(result['deleted_count'], 1)
        self.assertEqual(len(attempts), 2)

    def test_timeout_with_unknown_result_does_not_retry(self):
        original = plan([target(1)])
        attempts=[]
        checks=[]
        def delete(item):
            attempts.append(item['key'])
            raise TimeoutError('sensitive raw request')
        def verify(item):
            checks.append(item['key'])
            return 'unchanged' if len(checks)==1 else 'unknown'
        result=execute_deletion(original, original, self.output, delete, verify)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(result['failed_count'], 1)
        self.assertNotIn('sensitive raw request', json.dumps(result))

    def test_success_response_without_confirmed_absence_is_not_counted_deleted(self):
        original=plan([target(1)])
        calls=[]
        result=execute_deletion(original,original,self.output,lambda t:calls.append(t),lambda t:'unchanged')
        self.assertEqual(len(calls),1)
        self.assertEqual(result['deleted_count'],0)
        self.assertEqual(result['failed_count'],1)

    def test_transport_skips_before_post_are_reported_as_skipped_not_failed(self):
        original=plan([target(1), target(2)])
        backend=MemoryBackend(original['targets'])
        def delete(item):
            if item['content_id']==1:
                raise DeletionSkippedError('最终核对发现知识已变化，未发送删除请求。')
            backend.delete(item)
        result=execute_deletion(original,original,self.output,delete,backend.verify)
        self.assertEqual((result['deleted_count'],result['skipped_count'],result['failed_count']),(1,1,0))
        self.assertEqual(backend.calls,[target(2)['key']])
        self.assertIn('已变化', result['skipped'][0]['reason'])

    def test_zero_targets_still_outputs_every_skipped_row_and_no_requests(self):
        row={**target(1)['rows'][0], 'reason':'匹配到两条记录，已跳过', 'candidate_count':2}
        original=plan([], [row])
        backend=MemoryBackend([])
        result=execute_deletion(original,original,self.output,backend.delete,backend.verify)
        self.assertEqual((result['planned_count'],result['deleted_count'],result['skipped_count'],result['failed_count']),(0,0,1,0))
        self.assertEqual(backend.calls,[])
        self.assertEqual(result['status'],'completed_with_skipped')
        saved=json.loads((Path(result['run_dir'])/'result.json').read_text('utf-8'))
        self.assertEqual(saved['skipped'],[row])
        with zipfile.ZipFile(result['report']) as z:
            ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            self.assertEqual(len(ET.fromstring(z.read('xl/worksheets/sheet2.xml')).find('m:sheetData',ns)),2)

    def test_single_failure_does_not_stop_other_targets_or_echo_unknown_errors(self):
        original=plan([target(1,1),target(2,1)])
        backend=MemoryBackend(original['targets'])
        def delete(item):
            if item['content_id']==1:
                raise RuntimeError('secret-token-and-password')
            backend.delete(item)
        result=execute_deletion(original,original,self.output,delete,backend.verify)
        self.assertEqual((result['deleted_count'],result['failed_count']),(1,1))
        self.assertNotIn('secret-token-and-password',json.dumps(result))

    def test_authentication_failure_stops_later_writes_and_explains_skips(self):
        original=plan([target(1,1),target(2,1),target(3,1)])
        backend=MemoryBackend(original['targets'])
        calls=[]
        def delete(item):
            calls.append(item['key'])
            raise AuthenticationError('sensitive-server-detail')
        result=execute_deletion(original,original,self.output,delete,backend.verify)
        self.assertEqual(len(calls),1)
        self.assertEqual((result['deleted_count'],result['failed_count'],result['skipped_count']),(0,1,2))
        self.assertEqual(result['status'],'cancelled')
        self.assertIn('登录', result['stop_reason'])
        self.assertTrue(all('登录' in row['reason'] for row in result['skipped']))
        self.assertNotIn('sensitive-server-detail',json.dumps(result))

    def test_cancelled_plan_does_not_send_any_write(self):
        original=plan([target(1),target(2)])
        cancel=threading.Event();cancel.set()
        result,backend=self.run_plan(original,cancel_event=cancel)
        self.assertEqual(backend.calls,[])
        self.assertEqual(result['status'],'cancelled')
        self.assertEqual(result['skipped_count'],2)

    def test_report_must_be_writable_before_first_delete(self):
        original=plan([target(1)])
        backend=MemoryBackend(original['targets'])
        with patch('fuke.knowledge.deletion_executor.write_deletion_report',side_effect=ExportError('无法保存')):
            with self.assertRaisesRegex(ExportError,'尚未发送'):
                execute_deletion(original,original,self.output,backend.delete,backend.verify)
        self.assertEqual(backend.calls,[])

    def test_journal_keeps_results_but_ignores_extra_credential_fields(self):
        original=plan([target(1)])
        original['token']='must-not-persist'
        original['config']['password']='must-not-persist'
        original['loaded']['password']='must-not-persist'
        original['targets'][0]['token']='must-not-persist'
        result,backend=self.run_plan(original)
        run_dir=Path(result['run_dir'])
        text='\n'.join(p.read_text('utf-8') for p in run_dir.iterdir() if p.suffix in ('.json','.jsonl'))
        self.assertNotIn('must-not-persist',text)
        events=[json.loads(line) for line in (run_dir/'events.jsonl').read_text('utf-8').splitlines()]
        self.assertEqual(events[0]['status'],'deleted')
        self.assertEqual(events[0]['content_id'],1)


if __name__ == '__main__':
    unittest.main()
