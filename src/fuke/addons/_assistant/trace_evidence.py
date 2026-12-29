"""Join read-only SLS evidence to a business request without changing test verdicts."""
from __future__ import annotations

import json
import re
import ast
import time
from copy import deepcopy
from datetime import datetime
from typing import Any, Mapping
from .sls_client import _literal_fragment_end

SENSITIVE_KEYS = {'cookie', 'cookies', 'api_key', 'apikey', 'x-api-key', 'secret', 'access_token', 'refresh_token', 'password', 'passwd', 'access_key_id', 'access_key_secret', 'accesskeyid', 'accesskeysecret', 'authorization', 'x-token', 'token', 'security_token', 'securitytoken'}
SHOP_KEYS = {'shop_id', 'shopid'}
EVENT_MARKERS = {
    'entry': ('接口入口', 'message_history', '请求参数', 'aiDialogue'),
    'selection': ('知识选择结果', 'judge_result', '知识选择', '场景选择'),
    'model_call': ('chat_stream_new', 'System Prompt', 'system_prompt', 'user_prompt', 'sys_prompt', 'system_messages'),
    'raw_reply': ('大模型原始回复', '原始回复结果'),
    'final_result': ('无人值守算法返回', 'used_agent_id', 'is_agent', 'list_result'),
    'delivery': ('发送回执', 'send_receipt', 'delivery_status'),
}

def parse_application_event(value: Any) -> dict[str, Any] | None:
    """Decode observed JSON or Python-literal application records without executing them."""
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return None
    start = value.find('{')
    if start < 0:
        return None
    end = _literal_fragment_end(value, start)
    if end is None:
        return None
    text = value[start:end]
    for parser in (json.loads, ast.literal_eval):
        try:
            result = parser(text)
            if isinstance(result, dict):
                return result
        except (ValueError, SyntaxError, RecursionError, MemoryError):
            pass
    return None

def _walk(value: Any, depth: int = 0):
    if depth > 12:
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key), item
            yield from _walk(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, depth + 1)
    elif isinstance(value, str):
        text = value.strip()
        parsed = parse_application_event(text)
        if parsed is not None:
            yield from _walk(parsed, depth + 1)
        elif text.startswith('['):
            try:
                yield from _walk(json.loads(text), depth + 1)
            except (ValueError, TypeError):
                pass

def redact_log(value: Any, *, secrets: tuple[str, ...] = ()) -> Any:
    if isinstance(value, Mapping):
        return {str(k): '[redacted]' if str(k).casefold() in SENSITIVE_KEYS else redact_log(v, secrets=secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_log(v, secrets=secrets) for v in value]
    if isinstance(value, str):
        text = value
        for secret in secrets:
            if secret:
                text = text.replace(secret, '[redacted]')
        text = re.sub(r"(?i)Bearer\s+[^\s\"',;}]+", "Bearer [redacted]", text)
        parsed = parse_application_event(text)
        if isinstance(parsed, (dict, list)):
            prefix = text[:text.find('{')]
            return prefix + json.dumps(redact_log(parsed, secrets=secrets), ensure_ascii=False)
        text = re.sub(r'eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}', '[redacted-jwt]', text)
        text = re.sub(r'(?i)((?:password|access_key_secret|x-token|token|api[_-]?key|cookie|authorization)["\s]*[:=]["\s]*)([^"\s,}]+)', r'\1[redacted]', text)
        return text
    return value

def inspect_trace(result: Mapping[str, Any], *, uid: str, target: Mapping[str, Any], trusted_request: bool = False, secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    """Only expose a trace after checking its shop against authenticated evidence."""
    logs = list(result.get('logs') or [])
    expected_shop = str(target.get('shop_id') or '').strip()
    if not expected_shop:
        raise ValueError('日志诊断需要明确shop_id')
    seen_shops = {str(v).strip() for log in logs for k, v in _walk(log) if k.casefold() in SHOP_KEYS and isinstance(v, (str, int)) and str(v).strip() not in {'', '0'}}
    conflict = bool(seen_shops - {expected_shop})
    by_proxy = result.get("shop_verified") is True and str(result.get("verified_shop_id")) == expected_shop
    verified = not conflict and (trusted_request or by_proxy or expected_shop in seen_shops)
    meta = redact_log({k: deepcopy(v) for k, v in result.items() if k != 'logs'}, secrets=secrets)
    if conflict:
        ownership = 'conflicting_shop'
    elif by_proxy:
        ownership = "verified_by_proxy"
    elif trusted_request:
        ownership = 'verified_by_authenticated_test_request'
    elif verified:
        ownership = 'verified_by_log_shop_id'
    else:
        ownership = 'unverified'
    safe_logs = redact_log(logs, secrets=secrets) if verified else []
    coverage = {key: [] for key in EVENT_MARKERS}
    events = []
    for index, log in enumerate(safe_logs):
        text = json.dumps(log, ensure_ascii=False)
        event = parse_application_event(log.get('content') if isinstance(log, dict) else log)
        if event:
            events.append({'log_index': index, 'event': event.get('event'), 'time': log.get('__time__'), 'model_name': event.get('model_name'), 'call_id': event.get('id')})
        for stage, markers in EVENT_MARKERS.items():
            if any(marker in text for marker in markers):
                coverage[stage].append(index)
    return {
        **meta,
        'uid': uid,
        'target': dict(target),
        'ownership': ownership,
        'ownership_verified': verified,
        'logs': safe_logs,
        'withheld_log_count': len(logs) if not verified else 0,
        'event_coverage': coverage,
        'events': events,
        'query_complete': bool(result.get('complete')),
        'retrieval_complete': bool(result.get('complete')) and verified,
        'coverage_assessment': 'observed_markers_only_not_proof_of_entire_chain',
        'diagnosis_status': 'evidence_ready' if safe_logs else 'no_logs' if not logs else 'ownership_unverified',
        'limitations': ['Event coverage uses observed markers; a missing marker does not prove a stage did not run.', 'Logs do not prove buyer delivery without a platform receipt.'],
    }

def _timestamp(value: Any) -> int | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp())
    except ValueError:
        return None

def enrich_regression_logs(run: Mapping[str, Any], sls_client: Any, *, mode: str = 'failures', buffer_seconds: int = 120, max_pages: int = 10, empty_retries: int = 2, trusted_requests: bool = False, secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    if mode not in {'none', 'failures', 'all'}:
        raise ValueError('sls-traces只接受none、failures或all')
    enriched = deepcopy(dict(run))
    if mode == 'none':
        return enriched
    target = dict(enriched.get('target') or {})
    counts = {'requested': 0, 'evidence_ready': 0, 'no_logs': 0, 'errors': 0, 'missing_request_id': 0}
    for case in enriched.get('cases') or []:
        if mode == 'failures' and case.get('status') not in {'failed', 'uncertain', 'technical_error'}:
            continue
        for turn in case.get('turns') or []:
            uid = str(turn.get('request_id') or '').strip()
            if not uid:
                turn['sls_trace'] = {'diagnosis_status': 'missing_request_id', 'logs': []}
                counts['missing_request_id'] += 1
                continue
            counts['requested'] += 1
            start = _timestamp(turn.get('started_at') or enriched.get('started_at'))
            end = _timestamp(turn.get('completed_at') or enriched.get('completed_at'))
            try:
                result = sls_client.trace(uid, start_time=start-buffer_seconds if start is not None else None, end_time=end+buffer_seconds if end is not None else None, max_pages=max_pages)
                queries = 1
                while not result.get('logs') and result.get('complete') and queries <= empty_retries:
                    time.sleep(min(queries, 2))
                    result = sls_client.trace(uid, start_time=start-buffer_seconds if start is not None else None, end_time=end+buffer_seconds if end is not None else None, max_pages=max_pages)
                    queries += 1
                trace = inspect_trace(result, uid=uid, target=target, trusted_request=trusted_requests, secrets=secrets)
                trace['index_delay_queries'] = queries
                turn['sls_trace'] = trace
                if trace['diagnosis_status'] == 'evidence_ready':
                    counts['evidence_ready'] += 1
                else:
                    counts['no_logs'] += 1
            except Exception as exc:
                # Diagnostics are optional evidence, never a replacement for the test verdict.
                turn['sls_trace'] = {'uid': uid, 'diagnosis_status': 'query_error', 'error_type': type(exc).__name__, 'logs': []}
                counts['errors'] += 1
    enriched['sls_enrichment'] = {'mode': mode, 'counts': counts, 'original_verdicts_preserved': True}
    return enriched
