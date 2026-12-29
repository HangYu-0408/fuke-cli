"""Read-only Fuke API access and complete, shop-scoped knowledge collection."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
import socket
import ssl
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..state import api_url
from .common import ExportError, normalize_name, normalize_platform

SHANGHAI = timezone(timedelta(hours=8))
_TRANSIENT_STATUS = {429, 502, 503, 504}
_READ_ATTEMPTS = 3


class AuthenticationError(ExportError):
    """The current identity can no longer be used."""


class CaptchaRequired(ExportError):
    """A real login challenge needs the user."""


class ApiError(ExportError):
    """A safe API error, containing no raw request or response."""

    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


class ReadPermissionError(ApiError):
    pass


class NetworkError(ApiError):
    """A classified transport failure with no raw endpoint or credential text."""

    def __init__(self, message, *, kind, retryable=False, status=None):
        super().__init__(message, status=status)
        self.kind = kind
        self.retryable = retryable


def _network_failure(error, request=None):
    reason = error.reason if isinstance(error, URLError) else error
    # Inspect strings for known error signatures only; never echo their text.
    detail = str(reason).casefold()
    code = getattr(reason, 'winerror', None) or getattr(reason, 'errno', None)
    via_proxy = bool(request is not None and
                     (getattr(request, '_tunnel_host', None) or request.has_proxy()))
    if isinstance(reason, FileNotFoundError):
        return NetworkError('程序联网组件缺失，请使用完整的新版程序。',
                            kind='network_runtime_missing')
    if 'unknown url type' in detail and 'https' in detail:
        return NetworkError('程序的 HTTPS 连接组件未能加载，请使用更新后的完整程序包。',
                            kind='https_unavailable')
    if isinstance(reason, ssl.SSLCertVerificationError) or 'certificate_verify_failed' in detail:
        return NetworkError('无法验证福客的 HTTPS 证书，请检查系统时间或网络代理的证书配置后重试。',
                            kind='tls_certificate')
    if isinstance(reason, ssl.SSLError):
        return NetworkError('与福客建立加密连接失败，请检查网络或代理设置后重试。',
                            kind='tls_handshake', retryable=True)
    if '407' in detail and ('proxy' in detail or 'tunnel' in detail):
        return NetworkError('当前网络代理要求认证，请先完成代理认证后重试。',
                            kind='proxy_authentication', status=407)
    if 'tunnel connection failed' in detail:
        match = re.search(r'tunnel connection failed:\s*(\d{3})\b', detail)
        status = int(match.group(1)) if match else None
        return NetworkError('当前网络代理未能建立 HTTPS 连接，请检查代理设置后重试。',
                            kind='proxy_tunnel', retryable=status in _TRANSIENT_STATUS, status=status)
    if isinstance(reason, socket.gaierror) or code in (11001, 11002, 11004):
        return NetworkError('无法解析福客服务地址，请检查网络和 DNS 设置后重试。',
                            kind='dns', retryable=True)
    if isinstance(reason, TimeoutError) or code in (10060, 110):
        return NetworkError('连接福客超时，请检查网络连接后重试。',
                            kind='timeout', retryable=True)
    if isinstance(reason, PermissionError) or code == 10013:
        return NetworkError('系统阻止了程序连接福客，请检查程序的联网权限后重试。',
                            kind='connection_denied')
    if isinstance(reason, ConnectionRefusedError) or code in (10061, 111):
        if via_proxy:
            return NetworkError('无法连接当前网络代理，请确认代理程序已启动或代理设置正确。',
                                kind='proxy_connection', retryable=True)
        return NetworkError('福客连接被拒绝，请检查网络连接或稍后重试。',
                            kind='connection_refused', retryable=True)
    if isinstance(reason, (ConnectionResetError, ConnectionAbortedError)) or code in (10053, 10054):
        return NetworkError('连接福客时网络被中断，请检查网络或代理后重试。',
                            kind='connection_interrupted', retryable=True)
    return NetworkError('读取福客时网络连接失败，请检查网络或代理设置后重试。',
                        kind='connection', retryable=True)


class _SnapshotChanged(ExportError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Shop:
    id: int
    name: str
    platform: str


def _positive_int(value, label):
    if isinstance(value, bool):
        raise ExportError(f'{label}无效。')
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ExportError(f'{label}无效。') from None
    if parsed <= 0 or str(value).strip() != str(parsed):
        raise ExportError(f'{label}无效。')
    return parsed


def _parent_identity(value):
    """Empty metadata carries no scope; an explicit zero identifies a main account."""
    if value is None or value == '':
        return None
    if (type(value) is int and value == 0) or value == '0':
        return 0
    return _positive_int(value, '主账号身份')


def _data(response):
    return response.get('data', response) if isinstance(response, dict) else response


def _records(response, label):
    value = _data(response)
    if value is None:
        return []
    if isinstance(value, list):
        rows = value
    elif isinstance(value, dict):
        rows = next((value[k] for k in ('list', 'List', 'rows', 'records')
                     if isinstance(value.get(k), list)), None)
        if rows is None:
            raise ApiError(f'{label}响应缺少列表。')
    else:
        raise ApiError(f'{label}响应格式无法识别。')
    if any(not isinstance(row, dict) for row in rows):
        raise ApiError(f'{label}列表包含无法识别的记录。')
    return rows


def _assert_shop(record, shop_id, label, *, required=False):
    value = record.get('shop_id')
    if value is None and not required:
        return
    try:
        matching = int(value) == shop_id and not isinstance(value, bool)
    except (TypeError, ValueError):
        matching = False
    if not matching:
        raise ExportError(f'{label}返回了不属于当前店铺的数据，已停止。')


def knowledge_contents(condition, is_v2):
    """Use the same preferred/empty-fallback rule as the current page."""
    first, second = ('biz_kb_qa_content_v2s', 'biz_kb_qa_contents') if is_v2 else (
        'biz_kb_qa_contents', 'biz_kb_qa_content_v2s')
    rows = condition.get(first) or condition.get(second) or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ApiError('知识内容列表格式无法识别。')
    return rows


class FukeClient:
    def __init__(self, base_url=None, timeout=60):
        self.base_url = api_url(base_url) if base_url else api_url()
        self.timeout = timeout
        self.customer_id = None
        self.user_id = None
        self.parent_id = None
        self.shop_owner_id = None
        self._token = None
        self.username = None
        self._selected_shop = None
        self._local = threading.local()
        self._read_semaphore = None
        self._lock = threading.Lock()
        self._calls = 0
        self._active = 0
        self._peak = 0

    def _open(self, request):
        if not hasattr(self._local, 'opener'):
            self._local.opener = build_opener(_NoRedirect())
        return self._local.opener.open(request, timeout=self.timeout)

    def _clear_identity(self):
        self._token = None
        self.username = None
        self.customer_id = self.user_id = self.parent_id = self.shop_owner_id = None
        self._selected_shop = None

    def _failure(self, message='', *, status=None, login=False):
        lowered = str(message).casefold()
        if any(word in lowered for word in ('验证码', 'captcha', '动态码')):
            return CaptchaRequired('福客要求验证码，请完成当前验证后重试。')
        if status == 401 or any(word in lowered for word in
                               ('token', '登录过期', '登录失效', '登录超时', '请登录', '请先登录',
                                '未登录', '未登陆', '登陆过期', '鉴权失败', '认证失败')):
            self._clear_identity()
            return AuthenticationError('登录已失效或鉴权失败，请重新提供有效凭据。')
        if status == 403 or any(word in lowered for word in ('无权限', '无权', '没有权限')):
            return ReadPermissionError('当前账号没有读取该项资料的权限。', status=status)
        if login:
            return ApiError('登录未成功，请核对账号密码或当前登录要求。', status=status)
        return ApiError('福客未确认本次读取成功，请稍后重试或核对账号权限。', status=status)

    def _request(self, method, path, *, body=None, query=None, authenticated=True):
        login = path == '/base/login'
        attempts = 1 if login else _READ_ATTEMPTS
        for attempt in range(attempts):
            if authenticated:
                if not self._token:
                    raise AuthenticationError('尚未登录或登录已失效。')
            headers = {'Accept': 'application/json'}
            if authenticated:
                headers['x-token'] = self._token
            payload = None
            if body is not None:
                headers['Content-Type'] = 'application/json; charset=utf-8'
                payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
            url = self.base_url + path + ('?' + urlencode(query) if query else '')
            request = Request(url, data=payload, headers=headers, method=method)
            semaphore = self._read_semaphore
            if semaphore is not None:
                semaphore.acquire()
            error = None
            retry = False
            with self._lock:
                self._calls += 1
                self._active += 1
                self._peak = max(self._peak, self._active)
            try:
                with self._open(request) as response:
                    result = json.load(response)
                if not isinstance(result, (dict, list)):
                    raise ApiError('福客响应不是可识别的JSON对象。')
                if isinstance(result, list):
                    if not path.startswith('/shop/listByUidAndType/'):
                        raise ApiError('福客响应缺少成功标记。')
                    return result
                direct_shops = path.startswith('/shop/listByUidAndType/') and isinstance(result.get('list'), list)
                if not direct_shops and 'code' not in result and 'status_code' not in result:
                    raise ApiError('福客响应缺少成功标记。')
                failed = any(str(result[key]) not in ('0', '200') for key in ('code','status_code') if key in result)
                if failed:
                    status = next(result[key] for key in ('code', 'status_code') if key in result and str(result[key]) not in ('0', '200'))
                    if str(status).isdigit():
                        status = int(status)
                    error = self._failure(result.get('message') or result.get('msg') or '',
                                          status=status, login=login)
                    retry = isinstance(error, ApiError) and not isinstance(error, ReadPermissionError) and status in _TRANSIENT_STATUS
                else:
                    return result
            except HTTPError as exc:
                if 300 <= exc.code < 400:
                    error = ApiError('接口发生重定向，已阻止向新地址转发登录凭据。', status=exc.code)
                elif exc.code == 407:
                    error = NetworkError('当前网络代理要求认证，请先完成代理认证后重试。',
                                         kind='proxy_authentication', status=407)
                else:
                    detail = ''
                    try:
                        decoded = json.loads(exc.read())
                        if isinstance(decoded, dict):
                            detail = decoded.get('message') or decoded.get('msg') or ''
                    except (ValueError, OSError, UnicodeError):
                        pass
                    error = self._failure(detail, status=exc.code, login=login)
                    retry = isinstance(error, ApiError) and not isinstance(error, ReadPermissionError) and exc.code in _TRANSIENT_STATUS
            except (URLError, TimeoutError, OSError) as exc:
                error = _network_failure(exc, request)
                retry = error.retryable
            except (ValueError, UnicodeError):
                error = ApiError('福客没有返回合法JSON，本次读取已停止。')
            finally:
                with self._lock:
                    self._active -= 1
                if semaphore is not None:
                    semaphore.release()
            if retry and attempt + 1 < attempts:
                time.sleep(0.25 * (2 ** attempt))
                continue
            raise error
        raise ApiError('本次读取未完成。')

    def authenticate(self, credentials: dict, *, login_user=None):
        self._clear_identity()
        if not isinstance(credentials, dict):
            raise ExportError('凭据必须包含账号密码或运行时token。')
        try:
            token = credentials.get('token', credentials.get('x-token'))
            if 'token' in credentials or 'x-token' in credentials:
                if not isinstance(token, str) or not token.strip():
                    raise ExportError('运行时token不能为空。')
                token = token.strip()
            else:
                username, password = credentials.get('username'), credentials.get('password')
                if not isinstance(username, str) or not username.strip() or not isinstance(password, str) or not password:
                    raise ExportError('请提供完整的福客中心账号和密码。')
                response = self._request('POST', '/base/login', authenticated=False, body={
                    'username': username.strip(), 'password': password,
                    'captcha': credentials.get('captcha', 'captcha'),
                    'captchaId': credentials.get('captchaId', credentials.get('captcha_id', 'captchaId')),
                })
                data = _data(response)
                token = data.get('token') if isinstance(data, dict) else None
                if not isinstance(token, str) or not token:
                    raise ApiError('登录响应没有返回有效会话。')
                login_user = data.get('user')
                if login_user is not None:
                    if not isinstance(login_user, dict):
                        raise ApiError('登录响应的账户身份无法识别。')
                    _positive_int(login_user.get('ID'), '登录账户身份')
                    if ('userName' in login_user and
                            login_user['userName'] != username.strip()):
                        raise AuthenticationError('登录返回的账号与本次输入不一致，已停止。')
            self._token = token
            response = self._request('GET', '/user/getUserInfo')
            data = _data(response)
            user = data.get('userInfo') if isinstance(data, dict) else None
            if not isinstance(user, dict):
                raise ApiError('账户信息响应缺少真实客户身份。')
            customer_id = _positive_int(user.get('ID'), '客户身份')
            self.username = user.get('userName') or user.get('username')
            if credentials.get('username') and self.username and self.username != credentials['username'].strip():
                raise AuthenticationError('账号与回读身份不一致。')
            login_parent = None
            if login_user is not None:
                if _positive_int(login_user.get('ID'), '登录账户身份') != customer_id:
                    raise AuthenticationError('登录身份与账户回读不一致，已停止。')
                login_parent = _parent_identity(login_user.get('parent_id'))
            read_parent = _parent_identity(user.get('parent_id'))
            if login_parent is not None and read_parent is not None and login_parent != read_parent:
                raise AuthenticationError('登录与账户回读的主账号归属不一致，已停止。')
            # Some user-info responses omit parent_id. Keep the verified login's
            # parent scope while continuing to use this account's original token.
            parent_id = read_parent if read_parent is not None else login_parent or 0
            self.customer_id = self.user_id = customer_id
            self.parent_id = parent_id
            self.shop_owner_id = parent_id or customer_id
            return {'customer_id': customer_id, 'parent_id': parent_id, 'shop_owner_id': self.shop_owner_id}
        except BaseException:
            self._clear_identity()
            raise

    def list_shops(self):
        """Return supported shops visible to this login, without choosing one."""
        if self.customer_id is None:
            raise AuthenticationError('请先登录福客中心账号。')
        yesterday = datetime.now(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
        response = self._request('GET', f'/shop/listByUidAndType/{self.shop_owner_id}', query={
            'c_type': 1, 'start_time': int(yesterday.timestamp()),
            'end_time': int((yesterday + timedelta(days=1)).timestamp()) - 1,
            'skip_query_range': 1, 'with_query_range': 0,
        })
        self.shop_warnings = []
        rows = _records(response, '店铺')
        data = _data(response)
        if isinstance(data, dict) and isinstance(data.get('total'), int) and data['total'] > len(rows):
            self.shop_warnings.append('返回的店铺数量少于服务标注的总数。')
        shops = {}
        for row in rows:
            try:
                identifier = _positive_int(row.get('id', row.get('ID')), '店铺ID')
            except ExportError as error:
                self.shop_warnings.append(str(error))
                continue
            shop = Shop(identifier, str(row.get('name') or row.get('shop_name') or ''),
                        normalize_platform(row.get('platform') or ''))
            if identifier in shops and shops[identifier] != shop:
                self.shop_warnings.append(f'店铺 {identifier} 返回多条不同的信息。')
            shops[identifier] = shop
        return list(shops.values())

    def select_shop(self, name, platform, shop_id=None, *, available=None):
        if self.customer_id is None:
            raise AuthenticationError('请先登录福客中心账号。')
        matches = self.filter_shops(self.list_shops() if available is None else available, name, platform, shop_id)
        if not matches:
            raise ExportError('当前账号下没有匹配的店铺，请核对店铺名、平台或编号。')
        if len(matches) > 1:
            error = ExportError('匹配到多个店铺，可按店铺编号区分。')
            error.candidates = [vars(shop) for shop in matches]
            raise error
        selected = matches[0]
        self._selected_shop = selected
        return selected

    @staticmethod
    def filter_shops(shops, name=None, platform=None, shop_id=None):
        return [shop for shop in shops
                if (not name or normalize_name(name) == normalize_name(shop.name))
                and (not platform or normalize_platform(platform) == shop.platform)
                and (shop_id is None or str(shop_id) == str(shop.id))]

    def _qa_page(self, shop, page, page_size=20, *, industry_system_type=1):
        if type(industry_system_type) is not int or industry_system_type not in (1, 3):
            raise ExportError('知识库范围仅支持问答知识库和自定义知识库。')
        response = self._request('POST', '/kb/getData', body={
            'category_id': 0, 'search_qa_ids': [],
            'seven_consultation_sort': -1, 'update_sort': 0, 'knowledge_types': [],
            'regex_content': '', 'search_title': '', 'search_content': '',
            'search_question': '', 'c_id': '', 'filter_goods_ids': [],
            'filter_category_ids': [], 'filter_sub_order_type_list': [],
            'filter_step_order_status': 255, 'filter_time_liness_id': 0,
            'filter_time_liness_type': 255, 'merchant_relation_type': 255, 'filter_count': 0,
            **getattr(self, 'knowledge_params', {}),
            'shop_id': shop.id, 'page': page, 'page_size': page_size,
            'industry_system_type': industry_system_type,
        })
        data = _data(response)
        if not isinstance(data, dict) or isinstance(data.get('total'), bool):
            raise ApiError('问答列表响应缺少总数。')
        try:
            total = int(data['total'])
        except (KeyError, TypeError, ValueError):
            raise ApiError('问答列表响应缺少有效总数。') from None
        rows = data.get('list')
        if rows is None and total == 0:
            rows = []
        if total < 0 or not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ApiError('问答列表未返回完整可识别内容。')
        version = data.get('is_v2')
        if not isinstance(version, bool):
            version = {'true': True, 'false': False, '1': True, '0': False}.get(str(version).lower())
        return rows, total, version


def _parallel(items, function, concurrency):
    pool = ThreadPoolExecutor(max_workers=concurrency)
    jobs = [pool.submit(function, item) for item in items]
    try:
        for job in as_completed(jobs):
            yield job.result()
    except BaseException:
        for job in jobs:
            job.cancel()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _read_catalog(client, shop, concurrency, industry_system_type=1):
    first, total, is_v2 = client._qa_page(shop, 1, industry_system_type=industry_system_type)
    pages = {1: first}

    def page(number):
        rows, count, version = client._qa_page(shop, number, industry_system_type=industry_system_type)
        if count != total or version != is_v2:
            raise _SnapshotChanged('读取期间知识库发生变化。')
        return number, rows

    if total and not first:
        raise ApiError('知识库有记录，但服务返回的首页为空。')
    page_count = max(1, math.ceil(total / (len(first) or 1)))
    for number, rows in _parallel(range(2, page_count + 1), page, concurrency):
        pages[number] = rows
    unique = {}
    for number in sorted(pages):
        for scene in pages[number]:
            identifier = _positive_int(scene.get('id'), '场景ID')
            if identifier in unique and unique[identifier] != scene:
                raise _SnapshotChanged('同一场景在分页中发生变化。')
            unique[identifier] = scene
    if len(unique) != total:
        raise _SnapshotChanged('分页总数与去重后的场景数不一致。')
    for scene in unique.values():
        conditions = scene.get('biz_kb_qa_conditions') or []
        if not isinstance(conditions, list) or any(not isinstance(c, dict) for c in conditions):
            raise ApiError('知识条件列表格式无法识别。')
        for condition in conditions:
            _assert_shop(condition, shop.id, '知识条件', required=True)
            _positive_int(condition.get('id'), '条件ID')
            selected_version = is_v2 or scene.get('is_v2') is True or condition.get('is_v2') is True
            if (is_v2 is None and not any(isinstance(record.get('is_v2'), bool) for record in (scene, condition))
                    and condition.get('biz_kb_qa_contents') and condition.get('biz_kb_qa_content_v2s')):
                raise ApiError('知识有两个内容版本，服务未指明使用哪一个。')
            for content in knowledge_contents(condition, selected_version):
                _assert_shop(content, shop.id, '知识内容')
                _positive_int(content.get('id'), '知识ID')
    return list(unique.values()), {'total': total, 'pages': page_count, 'is_v2': is_v2}


def _fingerprint(scenes, meta):
    normalized = []
    for scene in scenes:
        conditions = json.loads(json.dumps(scene.get('biz_kb_qa_conditions') or [], ensure_ascii=False))
        for condition in conditions:
            for key in ('biz_kb_qa_contents', 'biz_kb_qa_content_v2s'):
                if isinstance(condition.get(key), list):
                    condition[key].sort(key=lambda item: str(item.get('id')))
        conditions.sort(key=lambda item: str(item.get('id')))
        normalized.append({'id': scene['id'], 'title': scene.get('title'),
                           'question': scene.get('question'), 'reg_ex': scene.get('reg_ex'),
                           'conditions': conditions})
    normalized.sort(key=lambda item: str(item['id']))
    payload = {'is_v2': meta['is_v2'], 'scenes': normalized}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def collect_snapshot(client, shop, concurrency=8, progress=None, *, repositories=('qa',), partial=False):
    """Collect the requested repositories and a shared set of auxiliary mappings."""
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency <= 0:
        raise ExportError('并发数必须是正整数。')
    if (not isinstance(repositories, (tuple, list)) or not repositories or
            any(repository not in ('qa', 'custom') for repository in repositories)):
        raise ExportError('知识库范围必须是非空的qa/custom列表。')
    repositories = tuple(repository for repository in ('qa', 'custom') if repository in repositories)
    customer_id, parent_id = client.customer_id, client.parent_id
    if customer_id is None or client._selected_shop != shop:
        raise ExportError('请先用当前账号按店铺名和平台唯一核对目标店铺。')
    if not isinstance(shop, Shop):
        raise ExportError('店铺身份无效。')
    client._read_semaphore = threading.BoundedSemaphore(concurrency)
    with client._lock:
        start_calls = client._calls
        client._peak = 0
    started = time.monotonic()
    warnings = []

    def notify(message):
        if progress:
            progress(message)

    catalogs = {}
    repository_verification = {}
    source_keys = []
    conditions = []
    for repository in repositories:
        label, industry_system_type = ('问答知识库', 1) if repository == 'qa' else ('自定义知识库', 3)
        notify(f'正在读取{label}全部分页。')
        try:
            repository_scenes, repository_meta = _read_catalog(client, shop, concurrency, industry_system_type)
        except ExportError as error:
            if not partial or len(repositories) == 1:
                raise
            warnings.append({'repository': repository, 'reason': str(error)})
            continue
        fingerprint = _fingerprint(repository_scenes, repository_meta)
        repository_keys, repository_conditions = [], []
        for scene in repository_scenes:
            for condition in scene.get('biz_kb_qa_conditions') or []:
                repository_conditions.append(condition)
                version = (repository_meta['is_v2'] or scene.get('is_v2') is True or
                           condition.get('is_v2') is True)
                repository_keys.extend((repository, condition['id'], content['id'])
                                       for content in knowledge_contents(condition, version))
        if len(repository_keys) != len(set(repository_keys)):
            if partial:
                warnings.append({'repository': repository, 'reason': '出现重复的知识编号，未合并进其他库。'})
                continue
            raise ExportError(f'完整{label}列表中出现重复知识身份，已停止以免重复导出。')
        conditions.extend(repository_conditions)
        source_keys.extend(repository_keys)
        catalogs[repository] = (repository_scenes, repository_meta)
        repository_verification[repository] = {
            'scenes': len(repository_scenes), 'contents': len(repository_keys),
            'read_rounds': 1, 'snapshot_sha256': fingerprint,
        }
    if not catalogs:
        raise ExportError('，'.join(item['repository'] + ' ' + item['reason'] for item in warnings))
    repositories = tuple(catalogs)
    scenes, meta = catalogs.get('qa', ([], {}))
    custom_scenes, custom_meta = catalogs.get('custom', ([], {}))
    def related_ids(mode):
        return sorted({int(value) for condition in conditions
                       if str(condition.get('merchant_relation_type')) == str(mode)
                       and isinstance(condition.get('relation_ids'), list)
                       for value in condition['relation_ids'] if re.fullmatch(r'[1-9][0-9]*', str(value))})

    product_ids, category_ids = related_ids(1), related_ids(2)

    def optional(label, function, default):
        try:
            return function()
        except ExportError as error:
            if not partial and isinstance(error, (AuthenticationError, CaptchaRequired)):
                raise
            warnings.append({'resource': label, 'reason': str(error)})
            return default

    def product_batch(chunk):
        def read():
            response = client._request('POST', '/commodity/getCommodityByIds', body={
                'shop_id': shop.id, 'ids': chunk, 'sku_ids': [], 'page': 1, 'page_size': 100,
            })
            rows = _records(response, '商品')
            for row in rows:
                identifier = _positive_int(row.get('id'), '商品ID')
                if identifier not in chunk:
                    raise ExportError('商品读取返回了未请求的商品，已停止。')
                _assert_shop(row, shop.id, '商品', required=True)
            return rows
        return optional('商品资料', read, [])

    notify('正在读取所选知识库关联的商品、分类和限定客服名称。')
    products = {}
    chunks = [product_ids[index:index + 100] for index in range(0, len(product_ids), 100)]
    for rows in _parallel(chunks, product_batch, concurrency):
        for row in rows:
            products[int(row['id'])] = row
    categories = {}
    if category_ids:
        response = optional('商品分类', lambda: client._request(
            'GET', f'/commodity/getCategoryList/{shop.id}', query={'page': 0, 'page_size': 0}), None)
        rows = optional('商品分类', lambda: _records(response, '分类'), []) if response is not None else []
        for row in rows:
            _assert_shop(row, shop.id, '分类')
            identifier = _positive_int(row.get('id'), '分类ID')
            categories[identifier] = row
        missing = [identifier for identifier in category_ids if not categories.get(identifier, {}).get('category_name')]
        for index in range(0, len(missing), 100):
            chunk = missing[index:index + 100]
            response = optional('分类名称', lambda chunk=chunk: client._request(
                'GET', f'/commodity/getCategoryOptions/{shop.id}', query={'ids': ','.join(map(str, chunk))}), None)
            rows = optional('分类名称', lambda: _records(response, '分类选项'), []) if response is not None else []
            for row in rows:
                _assert_shop(row, shop.id, '分类选项')
                identifier = _positive_int(row.get('id'), '分类ID')
                if identifier not in chunk:
                    raise ExportError('分类名称读取返回了未请求的分类，已停止。')
                row = dict(row)
                if not row.get('category_name') and isinstance(row.get('name'), str):
                    row['category_name'] = row['name']
                categories[identifier] = row
    specified = [condition for condition in conditions
                 if condition.get('csr_relation_type') == 2 and condition.get('csr_ids')]
    csr_types, csr_users = [], []
    if any(condition.get('csr_type') == 1 for condition in specified):
        csr_types = optional('客服组名称', lambda: _records(
            client._request('GET', '/userTypes/getTypes'), '客服组'), [])
    if any(condition.get('csr_type') == 2 for condition in specified):
        def read_users():
            response = client._request('POST', '/user/getUserList', body={
                'shopId': shop.id, 'page': 1, 'pageSize': 1000,
            })
            data = _data(response)
            rows = _records(response, '客服')
            total = data.get('total', len(rows)) if isinstance(data, dict) else len(rows)
            if not isinstance(total, int) or total < 0:
                raise ApiError('客服响应总数无法识别。')
            for page in range(2, math.ceil(total / 1000) + 1):
                response = client._request('POST', '/user/getUserList', body={
                    'shopId': shop.id, 'page': page, 'pageSize': 1000,
                })
                rows.extend(_records(response, '客服'))
            if len(rows) != total:
                raise ApiError('限定客服列表未完整返回。')
            for row in rows:
                _assert_shop(row, shop.id, '客服')
            return rows
        csr_users = optional('客服名称', read_users, [])
    missing_products = [identifier for identifier in product_ids
                        if not products.get(identifier, {}).get('c_id')]
    missing_categories = [identifier for identifier in category_ids
                          if not categories.get(identifier, {}).get('category_name')]
    if missing_products:
        warnings.append({'resource': '商品资料', 'reason': '部分关联商品未取得平台商品ID，相关字段将留空。', 'ids': missing_products})
    if missing_categories:
        warnings.append({'resource': '分类名称', 'reason': '部分关联分类未取得名称，相关字段将留空。', 'ids': missing_categories})
    verified_at = datetime.now(SHANGHAI).isoformat()
    config = {'shop_id': shop.id, 'shop_name': shop.name, 'platform': shop.platform,
              'customer_id': customer_id, 'base_url': client.base_url,
              'parent_id': parent_id}
    fingerprints = {repository: details['snapshot_sha256']
                    for repository, details in repository_verification.items()}
    combined_fingerprint = (next(iter(fingerprints.values())) if len(fingerprints) == 1 else
                            hashlib.sha256(json.dumps(fingerprints, sort_keys=True).encode('utf-8')).hexdigest())
    verification = {'standard_contents': repository_verification.get('qa', {}).get('contents', 0),
                    'custom_contents': repository_verification.get('custom', {}).get('contents', 0),
                    'verified_at': verified_at,
                    'snapshot_sha256': combined_fingerprint,
                    'standard_scenes': len(scenes), 'custom_scenes': len(custom_scenes),
                    'read_rounds': max(x['read_rounds'] for x in repository_verification.values()),
                    'repositories': repository_verification}
    summary = {**config, 'scenes': len(scenes)+len(custom_scenes), 'conditions': len(conditions),
               'contents': len(source_keys), 'unique_content_ids': len(set(source_keys)),
               'qa_scenes': len(scenes), 'custom_scenes': len(custom_scenes),
               'qa_contents': verification['standard_contents'], 'custom_contents': verification['custom_contents'],
               'repositories': repository_verification,
               'products_requested': len(product_ids), 'products_received': len(products),
               'missing_product_ids': missing_products, 'missing_category_ids': missing_categories,
               'read_concurrency': concurrency, 'peak_read_concurrency': client._peak,
               'read_calls': client._calls - start_calls, 'elapsed_seconds': round(time.monotonic() - started, 3),
               'warnings': warnings}
    notify(f'完整读取并核对了{len(source_keys)}条所选知识。')
    return {'schema_version': 1, 'config': config, 'catalog_meta': meta,
            'scenes': scenes, 'custom_scenes': custom_scenes, 'custom_catalog_meta': custom_meta,
            'collected_repositories': list(repositories), 'products': list(products.values()),
            'categories': list(categories.values()), 'csr_types': csr_types,
            'csr_users': csr_users, 'verification': verification, 'fetch_summary': summary}
