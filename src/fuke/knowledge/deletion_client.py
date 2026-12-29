"""Opt-in, shop-checked single-knowledge deletion transport.

The export client remains read-only. Writes are never retried here:
an uncertain response must be resolved by reading the target before any retry.
"""
from __future__ import annotations

import json
import hashlib
import math
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request

from .common import ExportError
from .fuke_client import (FukeClient, AuthenticationError, ApiError,
                         ReadPermissionError, _positive_int, _network_failure)


class DeletionUncertainError(ExportError):
    """The server may have accepted the write; first check its current state."""


class DeletionSkippedError(ExportError):
    """The target changed or disappeared before a write was sent."""


def _scene_signature(repository, scene):
    fields = ('title', 'question') if repository == 'custom' else ('title',)
    value = {key: scene.get(key) for key in fields}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


class DeletionClient(FukeClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._deletion_scope = {}
        self._deletion_scenes = {}

    def _clear_identity(self):
        super()._clear_identity()
        self._deletion_scope = {}
        self._deletion_scenes = {}

    def set_deletion_scope(self, snapshot):
        """Register IDs only from the freshly read, validated shop snapshot."""
        from .export_service import clean_snapshot
        snapshot = clean_snapshot(snapshot)
        if self._selected_shop is None or snapshot['config']['shop_id'] != self._selected_shop.id:
            raise ExportError('知识快照与本次店铺不一致，请重新匹配。')
        scope, scene_signatures = {}, {}
        for repository, member in (('qa', 'scenes'), ('custom', 'custom_scenes')):
            for scene in snapshot.get(member, []):
                scene_id = _positive_int(scene.get('id'), '知识场景编号')
                scene_signatures[(repository, scene_id)] = _scene_signature(repository, scene)
                for condition in scene.get('biz_kb_qa_conditions') or []:
                    identifier = _positive_int(condition.get('id'), '知识条件编号')
                    location = (repository, scene_id)
                    if identifier in scope and scope[identifier] != location:
                        raise ExportError('后台知识条件归属重复，已停止处理。')
                    scope[identifier] = location
        self._deletion_scope = scope
        self._deletion_scenes = scene_signatures

    def _rejection(self, status, message):
        detail = message if isinstance(message, str) else ''
        if self._token:
            detail = detail.replace(self._token, '[凭据已隐藏]')
        detail = re.sub(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[凭据已隐藏]', detail)
        detail = re.sub(r'[\x00-\x1f\x7f]+', ' ', detail).strip()[:240]
        safe_code = str(status) if type(status) is int or isinstance(status, str) and re.fullmatch(r'\d{1,9}', status) else '未知'
        return ApiError(f'福客拒绝删除（代码{safe_code}）：{detail or "后台未提供具体原因，请稍后重新匹配。"}', status=status)

    def _desktop_request(self, method, path, *, body=None, query=None, last_content=False):
        single = (method, path) == ('POST', '/kb/deleteConditionContent')
        last = ((method, path) == ('POST', '/kb/deleteCondition') and last_content is True and
                isinstance(body, dict) and set(body) == {'condition_id'})
        if not (single or last):
            raise ExportError('删除模块仅允许删除已匹配的单条知识，清空条件需先核对最后一条。')
        if last:
            _positive_int(body['condition_id'], '知识条件编号')
        if not self._token:
            raise AuthenticationError('登录已失效，请重新登录后匹配。')
        writing = method == 'POST'
        headers = {'Accept': 'application/json', 'x-token': self._token}
        payload = None
        if body is not None:
            headers['Content-Type'] = 'application/json; charset=utf-8'
            payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
        url = self.base_url + path + ('?' + urlencode(query) if query else '')
        request = Request(url, data=payload, headers=headers, method=method)
        with self._lock:
            self._calls += 1
            self._active += 1
            self._peak = max(self._peak, self._active)
        try:
            with self._open(request) as response:
                result = json.load(response)
            if not isinstance(result, dict) or not ({'code', 'status_code'} & result.keys()):
                if writing:
                    raise DeletionUncertainError('删除响应未能确认，将先核对后台结果。')
                raise ApiError('无法识别知识核对响应，请稍后重试。')
            failures = [result[k] for k in ('code', 'status_code') if k in result and str(result[k]) not in ('0', '200')]
            if failures:
                status = next((v for v in failures if str(v) in ('401', '403')), failures[0])
                if str(status).isdigit():
                    status = int(status)
                error = self._failure(result.get('message') or result.get('msg') or '', status=status)
                if isinstance(error, AuthenticationError):
                    raise error
                if isinstance(error, ReadPermissionError):
                    raise ReadPermissionError('当前账号没有处理该知识的权限。', status=status)
                if writing and isinstance(status, int) and status >= 500:
                    raise DeletionUncertainError('删除服务响应异常，将先核对后台结果。')
                raise self._rejection(status, result.get('message') or result.get('msg'))
            return result
        except HTTPError as error:
            if error.code == 401:
                self._clear_identity()
                raise AuthenticationError('登录已失效，请重新登录后匹配。') from None
            if error.code == 403:
                raise ReadPermissionError('当前账号没有处理该知识的权限。', status=403) from None
            if writing and error.code >= 500:
                raise DeletionUncertainError('删除服务暂时未能确认结果，将先核对后台。') from None
            detail = ''
            try:
                rejected = json.loads(error.read())
                if isinstance(rejected, dict):
                    detail = rejected.get('message') or rejected.get('msg') or ''
            except (ValueError, OSError, UnicodeError):
                pass
            raise self._rejection(error.code, detail) from None
        except (URLError, TimeoutError, OSError) as error:
            if writing:
                raise DeletionUncertainError('删除请求连接中断或超时，将先核对后台结果。') from None
            raise _network_failure(error, request) from None
        except (ValueError, UnicodeError):
            if writing:
                raise DeletionUncertainError('删除响应无法读取，将先核对后台结果。') from None
            raise ApiError('知识核对响应无法读取，请稍后重试。') from None
        finally:
            with self._lock:
                self._active -= 1

    def get_condition(self, condition_id):
        if self._selected_shop is None:
            raise ExportError('请先选择本次操作的店铺。')
        identifier = _positive_int(condition_id, '知识条件编号')
        location = self._deletion_scope.get(identifier)
        if location is None:
            raise ExportError('知识不在本次店铺匹配范围内，请重新匹配。')
        repository, scene_id = location
        # getConditionById omits shop ownership in the real response. Use the
        # same shop-scoped projection as export, filtered to this scene, so both
        # identity and the content fingerprint can be verified consistently.
        body = {'shop_id': self._selected_shop.id, 'page': 1, 'page_size': 20,
                'category_id': 0, 'industry_system_type': 3 if repository == 'custom' else 1,
                'search_qa_ids': [scene_id], 'search_title': '', 'search_content': '',
                'search_question': '', 'knowledge_types': [], 'regex_content': '',
                'c_id': '', 'filter_goods_ids': [], 'filter_category_ids': [],
                'filter_sub_order_type_list': [], 'filter_step_order_status': 255,
                'filter_time_liness_id': 0, 'filter_time_liness_type': 0,
                'merchant_relation_type': 255, 'filter_count': 0,
                'seven_consultation_sort': 0, 'update_sort': 0}
        found = []
        observed = set()
        pages = 1
        number = 1
        while number <= pages:
            body['page'] = number
            result = self._request('POST', '/kb/getData', body=dict(body))
            data = result.get('data')
            if not isinstance(data, dict) or not isinstance(data.get('list'), list):
                raise ApiError('知识回查列表无法识别，暂时无法核对。')
            if not str(data.get('total')).isdecimal():
                raise ApiError('知识回查数量无法识别，暂时无法核对。')
            total = int(data['total'])
            if number == 1:
                pages = max(1, math.ceil(total / (len(data['list']) or 20)))
            if total and not data['list']:
                raise ApiError('知识回查分页不完整，暂时无法核对。')
            for scene in data['list']:
                if not isinstance(scene, dict) or not scene.get('id'):
                    raise ApiError('知识回查场景无法识别，暂时无法核对。')
                observed.add(str(scene['id']))
                if str(scene.get('id')) != str(scene_id):
                    continue
                if _scene_signature(repository, scene) != self._deletion_scenes.get((repository, scene_id)):
                    raise DeletionSkippedError('场景、顾客问法或关键词组在匹配后已变化，本次已跳过。')
                if 'biz_kb_qa_conditions' not in scene:
                    raise ApiError('场景未返回知识条件，暂时无法核对。')
                for condition in scene.get('biz_kb_qa_conditions') or []:
                    if str(condition.get('id')) == str(identifier):
                        if _positive_int(condition.get('shop_id'), '知识归属店铺') != self._selected_shop.id:
                            raise ExportError('知识不属于本次选择的店铺，已停止该项处理。')
                        found.append(condition)
            number += 1
        if len(observed) != total:
            raise ApiError('知识回查总数与返回内容不符，暂时无法核对。')
        if len(found) > 1:
            raise ApiError('知识回查结果重复，暂时无法核对。')
        return found[0] if found else None

    def _target_content(self, target):
        if self._selected_shop is None or _positive_int(target.get('shop_id'), '目标店铺') != self._selected_shop.id:
            raise ExportError('删除目标与本次店铺不一致，请重新匹配。')
        version = target.get('content_version')
        if version not in ('v2', 'legacy'):
            raise ExportError('知识版本无法识别，请重新匹配。')
        location = self._deletion_scope.get(target.get('condition_id'))
        if location != (target.get('repository'), target.get('scene_id')):
            raise ExportError('删除目标的知识库或场景归属不一致，请重新匹配。')
        condition = self.get_condition(target['condition_id'])
        if condition is None:
            return None, None
        field = 'biz_kb_qa_content_v2s' if version == 'v2' else 'biz_kb_qa_contents'
        records = condition.get(field)
        if records is None:
            # A complete condition with null content arrays represents an empty
            # group. A missing field is not enough evidence for absence.
            if field not in condition:
                raise ApiError('知识内容列表缺失，暂时无法核对删除结果。')
            records = []
        if not isinstance(records, list) or any(not isinstance(row, dict) or not row.get('id') for row in records):
            raise ApiError('知识内容列表无法识别，暂时无法核对删除结果。')
        identifier = _positive_int(target.get('content_id'), '知识编号')
        matches = [item for item in records if isinstance(item, dict) and str(item.get('id')) == str(identifier)]
        if len(matches) > 1:
            raise ApiError('后台知识编号重复，暂时无法核对该记录。')
        return condition, matches[0] if matches else None

    def verify_target(self, target):
        from .deletion_match import condition_content_fingerprint
        try:
            condition, content = self._target_content(target)
            if content is None:
                return 'absent'
            return ('unchanged' if condition_content_fingerprint(condition, content) == target['fingerprint']
                    else 'changed')
        except AuthenticationError:
            raise
        except DeletionSkippedError:
            return 'changed'
        except ExportError:
            return 'unknown'

    def delete_knowledge(self, target):
        from .deletion_match import condition_content_fingerprint
        condition, content = self._target_content(target)
        if content is None:
            raise DeletionSkippedError('该知识已不存在，本次未发送删除。')
        if condition_content_fingerprint(condition, content) != target['fingerprint']:
            raise DeletionSkippedError('该知识在匹配后已变化，本次已跳过。')
        # The service rejects deleting the final content with the single-item
        # endpoint. Removing its condition is equivalent only when a fresh,
        # complete response proves no other content exists in either storage.
        fields = ('biz_kb_qa_content_v2s', 'biz_kb_qa_contents')
        complete = all(field in condition and (condition[field] is None or isinstance(condition[field], list))
                       for field in fields)
        all_contents = [item for field in fields for item in condition.get(field) or []] if complete else []
        if complete and len(all_contents) == 1 and all_contents[0] is content:
            return self._desktop_request('POST', '/kb/deleteCondition',
                                         body={'condition_id': _positive_int(target['condition_id'], '知识条件编号')},
                                         last_content=True)
        return self._desktop_request('POST', '/kb/deleteConditionContent', body={
            'condition_id': _positive_int(target['condition_id'], '知识条件编号'),
            'content_id': _positive_int(target['content_id'], '知识编号'),
            'content_version': target['content_version'],
        })
