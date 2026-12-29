"""The client may delete only a verified single knowledge in its selected shop."""
import copy
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from fuke.knowledge.common import ExportError
from fuke.knowledge.deletion_client import DeletionClient, DeletionUncertainError, DeletionSkippedError
from fuke.knowledge.deletion_match import condition_content_fingerprint
from fuke.knowledge.fuke_client import AuthenticationError, FukeClient, Shop
from synthetic import fixture


class DeletionClientTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = fixture(1)
        self.client = DeletionClient()
        self.client._token = 'synthetic-token'
        config = self.snapshot['config']
        self.client._selected_shop = Shop(config['shop_id'], config['shop_name'], config['platform'])
        self.client.set_deletion_scope(self.snapshot)
        scene = self.snapshot['scenes'][0]
        condition = scene['biz_kb_qa_conditions'][0]
        content = condition['biz_kb_qa_content_v2s'][0]
        sibling = copy.deepcopy(content)
        sibling.update(id=101, content='【同组保留的知识】不会随选中知识一起删除')
        condition['biz_kb_qa_content_v2s'].append(sibling)
        self.target = {'shop_id': config['shop_id'], 'repository': 'qa', 'scene_id': scene['id'],
                       'condition_id': condition['id'], 'content_id': content['id'], 'content_version': 'v2',
                       'fingerprint': condition_content_fingerprint(condition, content)}
        self.response = {'status_code': 200, 'data': {'total': 1, 'is_v2': True, 'list': self.snapshot['scenes']}}

    def test_recheck_is_shop_and_scene_scoped_and_post_has_only_single_target(self):
        calls = []
        def opened(request):
            calls.append(request)
            return io.BytesIO(json.dumps({'status_code': 200, 'data': {}}).encode())
        with patch.object(self.client, '_request', return_value=self.response) as read, \
                patch.object(self.client, '_open', side_effect=opened):
            self.assertEqual(self.client.verify_target(self.target), 'unchanged')
            self.client.delete_knowledge(self.target)
        self.assertEqual(len(calls), 1)
        request = calls[0]
        self.assertTrue(request.full_url.endswith('/kb/deleteConditionContent'))
        self.assertEqual(json.loads(request.data), {k:self.target[k] for k in ('condition_id','content_id','content_version')})
        for call in read.call_args_list:
            self.assertEqual(call.args, ('POST', '/kb/getData'))
            self.assertEqual(call.kwargs['body']['shop_id'], self.target['shop_id'])
            self.assertEqual(call.kwargs['body']['search_qa_ids'], [self.target['scene_id']])

    def test_last_content_deletes_its_condition_only_after_final_unchanged_check(self):
        condition = self.snapshot['scenes'][0]['biz_kb_qa_conditions'][0]
        condition['biz_kb_qa_content_v2s'] = condition['biz_kb_qa_content_v2s'][:1]
        with patch.object(self.client, '_request', return_value=self.response), \
                patch.object(self.client, '_open', return_value=io.BytesIO(b'{"status_code":200,"data":{}}')) as write:
            self.client.delete_knowledge(self.target)
        request = write.call_args.args[0]
        self.assertTrue(request.full_url.endswith('/kb/deleteCondition'))
        self.assertEqual(json.loads(request.data), {'condition_id': self.target['condition_id']})
        self.assertEqual(write.call_count, 1)

    def test_other_array_contents_prevent_group_delete_for_v2_and_legacy_targets(self):
        condition = self.snapshot['scenes'][0]['biz_kb_qa_conditions'][0]
        content, sibling = copy.deepcopy(condition['biz_kb_qa_content_v2s'])
        for version in ('v2', 'legacy'):
            for same_id in (False, True):
                with self.subTest(version=version, same_id=same_id):
                    first = 'biz_kb_qa_content_v2s' if version == 'v2' else 'biz_kb_qa_contents'
                    second = 'biz_kb_qa_contents' if version == 'v2' else 'biz_kb_qa_content_v2s'
                    alternate = dict(sibling, id=content['id'] if same_id else sibling['id'])
                    condition[first], condition[second] = [content], [alternate]
                    target = dict(self.target, content_version=version,
                                  fingerprint=condition_content_fingerprint(condition, content))
                    with patch.object(self.client, '_request', return_value=self.response), \
                            patch.object(self.client, '_open', return_value=io.BytesIO(b'{"status_code":200,"data":{}}')) as write:
                        self.client.delete_knowledge(target)
                    request = write.call_args.args[0]
                    self.assertTrue(request.full_url.endswith('/kb/deleteConditionContent'))
                    self.assertEqual(json.loads(request.data)['content_version'], version)
                    self.assertEqual(write.call_count, 1)

    def test_last_content_readback_change_never_sends_group_delete(self):
        condition = self.snapshot['scenes'][0]['biz_kb_qa_conditions'][0]
        condition['biz_kb_qa_content_v2s'] = condition['biz_kb_qa_content_v2s'][:1]
        condition['biz_kb_qa_content_v2s'][0]['content'] = '已改变的最后一条知识'
        with patch.object(self.client, '_request', return_value=self.response), patch.object(self.client, '_open') as write:
            with self.assertRaises(DeletionSkippedError):self.client.delete_knowledge(self.target)
            write.assert_not_called()

    def test_business_rejection_preserves_readable_reason_and_status(self):
        reason = '至少需要保留一个知识内容'
        for key in ('message', 'msg'):
            with self.subTest(key=key):
                response = {'status_code': 400, key: reason, 'data': {}}
                with patch.object(self.client, '_request', return_value=self.response), \
                        patch.object(self.client, '_open', return_value=io.BytesIO(json.dumps(response).encode('utf-8'))):
                    with self.assertRaises(ExportError) as caught:self.client.delete_knowledge(self.target)
                self.assertIn(reason, str(caught.exception))
                self.assertIn('400', str(caught.exception))

    def test_http_rejection_uses_safe_business_reason_in_response_body(self):
        reason = '至少需要保留一个知识内容'
        failure = HTTPError('https://example.invalid', 400, 'Bad Request', {},
                            io.BytesIO(json.dumps({'status_code': 400, 'message': reason}).encode('utf-8')))
        self.addCleanup(failure.close)
        with patch.object(self.client, '_request', return_value=self.response), patch.object(self.client, '_open', side_effect=failure):
            with self.assertRaises(ExportError) as caught:self.client.delete_knowledge(self.target)
        self.assertIn(reason, str(caught.exception))
        self.assertIn('400', str(caught.exception))

    def test_rejection_does_not_echo_session_secret_or_jwt(self):
        secret = 'opaque-session-secret-value'
        self.client._token = secret
        jwt = '.'.join(('eyJhbGciOiJIUzI1NiJ9', 'eyJzdWIiOiJzeW50aGV0aWMifQ', 'synthetic-signature'))
        response = {'status_code':400, 'message':'请求未完成，凭证 '+secret+'，附加凭证 '+jwt}
        with patch.object(self.client, '_request', return_value=self.response), \
                patch.object(self.client, '_open', return_value=io.BytesIO(json.dumps(response).encode('utf-8'))):
            with self.assertRaises(ExportError) as caught:self.client.delete_knowledge(self.target)
        message = str(caught.exception)
        self.assertNotIn(secret, message)
        self.assertNotIn(jwt, message)
        self.assertNotIn('eyJhbGci', message)

    def test_incomplete_readback_never_proves_deletion(self):
        for data in ({"total": 1, "list": []}, {"total": 1, "list": [{"id": 9, "title": "物流问题"}]}):
            with self.subTest(data=data), patch.object(self.client, "_request", return_value={"data": data}):
                self.assertEqual(self.client.verify_target(self.target), "unknown")

    def test_missing_login_and_unknown_condition_cannot_send_delete(self):
        with self.assertRaises(ExportError):
            FukeClient()._request('POST', '/kb/deleteConditionContent', body={})
        with self.assertRaises(ExportError):
            self.client._desktop_request('POST', '/kb/deleteCondition', body={})

    def test_wrong_shop_unknown_condition_or_wrong_repository_never_sends_a_request(self):
        variants = [dict(self.target,shop_id=999), dict(self.target,condition_id=999),
                    dict(self.target,repository='custom'), dict(self.target,scene_id=999)]
        with patch.object(self.client, '_request') as read, patch.object(self.client, '_open') as write:
            for target in variants:
                with self.subTest(target=target), self.assertRaises(ExportError):
                    self.client.delete_knowledge(target)
            read.assert_not_called();write.assert_not_called()

    def test_changed_or_removed_target_is_skipped_without_post(self):
        with patch.object(self.client, '_request', return_value=self.response), patch.object(self.client, '_open') as write:
            self.snapshot['scenes'][0]['biz_kb_qa_conditions'][0]['biz_kb_qa_content_v2s'][0]['content'] = 'changed'
            self.assertEqual(self.client.verify_target(self.target), 'changed')
            with self.assertRaises(DeletionSkippedError):self.client.delete_knowledge(self.target)
            self.response['data']['list'] = []
            self.response['data']['total'] = 0
            self.assertEqual(self.client.verify_target(self.target), 'absent')
            with self.assertRaises(DeletionSkippedError):self.client.delete_knowledge(self.target)
            write.assert_not_called()

    def test_scene_changes_after_matching_are_rechecked_before_each_write(self):
        with patch.object(self.client, '_request', return_value=self.response), patch.object(self.client, '_open') as write:
            self.snapshot['scenes'][0]['title'] = '场景已修改'
            self.assertEqual(self.client.verify_target(self.target), 'changed')
            with self.assertRaises(DeletionSkippedError):self.client.delete_knowledge(self.target)
            write.assert_not_called()

    def test_write_timeout_is_uncertain_and_never_retried_by_transport(self):
        with patch.object(self.client, '_request', return_value=self.response), \
                patch.object(self.client, '_open', side_effect=TimeoutError('raw-sensitive-message')) as write:
            with self.assertRaises(DeletionUncertainError) as caught:
                self.client.delete_knowledge(self.target)
            self.assertNotIn('raw-sensitive-message', str(caught.exception))
            self.assertEqual(write.call_count, 1)

    def test_unauthorized_write_stops_identity_without_echoing_response(self):
        failure = HTTPError('https://example.invalid', 401, 'raw-sensitive-message', {}, io.BytesIO(b'{}'))
        self.addCleanup(failure.close)
        with patch.object(self.client, '_request', return_value=self.response), patch.object(self.client, '_open', side_effect=failure):
            with self.assertRaises(AuthenticationError):self.client.delete_knowledge(self.target)
        self.assertIsNone(self.client._token)
        self.assertEqual(self.client._deletion_scope, {})


if __name__ == '__main__':unittest.main()
