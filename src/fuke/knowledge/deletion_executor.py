"""Execute an already reviewed deletion plan with bounded, condition-safe writes."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import json
from pathlib import Path
import re
import threading
import uuid

from .common import ExportError
from .fuke_client import AuthenticationError, CaptchaRequired, NetworkError
from .deletion_client import DeletionSkippedError, DeletionUncertainError
from .deletion_report import write_deletion_report


_SHANGHAI = dt.timezone(dt.timedelta(hours=8))
_ROW_FIELDS = ('sheet', 'excel_row', 'repository', 'knowledge', 'values', 'reason', 'candidate_count')
_TARGET_FIELDS = ('key', 'shop_id', 'repository', 'scene_id', 'condition_id', 'content_id', 'content_version',
                  'fingerprint', 'rows', 'values', 'knowledge', 'question', 'goods_count',
                  'reason', 'candidate_count')


def _row_key(row):
    return (str(row.get('sheet', '')), row.get('excel_row'))


def _safe_row(row):
    return {key: row[key] for key in _ROW_FIELDS if key in row}


def _safe_target(target):
    result = {key: target[key] for key in _TARGET_FIELDS if key in target}
    result['rows'] = [_safe_row(row) for row in target.get('rows', [])]
    return result


def _backup(plan):
    loaded = plan.get('loaded') or {}
    return {'config': {key: value for key, value in (plan.get('config') or {}).items()
                       if key in ('base_url', 'shop_id', 'shop_name', 'platform', 'customer_id', 'parent_id')},
            'input_rows': plan.get('input_rows', 0), 'matched_rows': plan.get('matched_rows', 0),
            'loaded': {key: loaded[key] for key in ('file_path', 'file_sha256', 'input_rows', 'repositories')
                       if key in loaded},
            'source_rows': [_safe_row(row) for row in loaded.get('rows', [])],
            'targets': [_safe_target(target) for target in plan.get('targets', [])],
            'skipped': [_safe_row(row) for row in plan.get('skipped', [])]}


def _json(path, value):
    def default(item):
        if isinstance(item, Path):
            return str(item)
        raise TypeError('unsupported result value')
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=default), encoding='utf-8')


def _safe_error(error):
    if isinstance(error, AuthenticationError):
        return '登录已失效，已停止后续删除，请重新登录后重新匹配。'
    if isinstance(error, CaptchaRequired):
        return '福客要求验证，已停止后续删除，请完成验证后重新匹配。'
    if isinstance(error, ExportError):
        return str(error)
    return '删除请求未完成，请查看结果清单并核对后台记录。'


def _uncertain(error):
    return isinstance(error, (DeletionUncertainError, NetworkError, TimeoutError, ConnectionError))


def _unique_targets(targets):
    result, conflicts = {}, set()
    for target in targets:
        if not isinstance(target, dict) or not isinstance(target.get('key'), str):
            raise ExportError('删除预览信息无法识别，请重新匹配表格。')
        for field in ('shop_id', 'condition_id', 'content_id'):
            if type(target.get(field)) is not int or target[field] <= 0:
                raise ExportError('删除预览缺少准确的后台编号，请重新匹配表格。')
        if target.get('content_version') not in ('v2', 'legacy') or not isinstance(target.get('fingerprint'), str):
            raise ExportError('删除预览缺少准确的知识版本，请重新匹配表格。')
        if (target.get('repository') not in ('qa', 'custom') or
                target['key'] != f"{target['repository']}:{target['condition_id']}:{target['content_id']}:{target['content_version']}" or
                not isinstance(target.get('rows'), list) or not target['rows']):
            raise ExportError('删除预览的来源信息无法识别，请重新匹配表格。')
        key = target['key']
        if key in result:
            if result[key]['fingerprint'] != target['fingerprint']:
                conflicts.add(key)
            else:
                seen = {_row_key(row) for row in result[key].get('rows', [])}
                result[key]['rows'].extend(dict(row) for row in target.get('rows', []) if _row_key(row) not in seen)
        else:
            result[key] = {**target, 'rows': [dict(row) for row in target.get('rows', [])]}
    return result, conflicts


def execute_deletion(plan, current_plan, output_dir, delete_one, verify_target, *,
                     concurrency=4, progress=None, cancel_event=None):
    """Delete only confirmed unchanged targets; return a human-readable report.

    ``verify_target`` returns absent/unchanged/changed/unknown. It is used before
    every write, after every write, and before any retry of an uncertain write.
    Targets sharing a condition are processed by one worker in source order.
    """
    if type(concurrency) is not int or concurrency < 1:
        raise ExportError('删除并发数应为正整数。')
    config, fresh_config = plan.get('config') or {}, current_plan.get('config') or {}
    if type(config.get('shop_id')) is not int or config['shop_id'] <= 0:
        raise ExportError('删除预览缺少店铺信息，请重新选择店铺并匹配。')
    for field in ('shop_id', 'platform'):
        if config.get(field) and str(config[field]) != str(fresh_config.get(field)):
            raise ExportError('当前店铺或登录身份与删除预览不一致，请重新匹配。')
    def owner(record):
        parent = record.get('parent_id')
        return parent if parent and parent != '0' else record.get('customer_id')
    if owner(config) and str(owner(config)) != str(owner(fresh_config)):
        raise ExportError('清单所属客户与当前店铺的主账号不一致。')
    original, original_conflicts = _unique_targets(plan.get('targets', []))
    current, current_conflicts = _unique_targets(current_plan.get('targets', []))
    for target in (*original.values(), *current.values()):
        if target['shop_id'] != config['shop_id']:
            raise ExportError('删除清单包含其他店铺的知识，已停止。')
    skipped = [_safe_row(row) for row in plan.get('skipped', [])]
    changed_targets, eligible = [], []
    fresh_skips = {_row_key(row): row for row in current_plan.get('skipped', [])}
    for key, target in original.items():
        fresh = current.get(key)
        if key in original_conflicts or key in current_conflicts:
            reason = '同一后台编号在预览中有冲突，已跳过。'
        elif fresh is None:
            affected = [fresh_skips[_row_key(row)] for row in target.get('rows', []) if _row_key(row) in fresh_skips]
            details = list(dict.fromkeys(row.get('reason', '') for row in affected))
            reason = '确认后已不能唯一匹配此知识，未删除。'
            if any(details):
                reason += '；'.join(x for x in details if x)
            if affected:
                target['candidate_count'] = max(row.get('candidate_count', 0) for row in affected)
        elif fresh['fingerprint'] != target['fingerprint']:
            reason = '知识或关联条件在预览后发生变化，未删除。'
        else:
            eligible.append(target)
            continue
        changed_targets.append({**target, 'reason': reason})

    output = Path(output_dir).expanduser().resolve()
    stamp = dt.datetime.now(_SHANGHAI).strftime('%Y-%m-%d_%H-%M-%S')+'_'+uuid.uuid4().hex[:6]
    shop_name = str(config.get('shop_name') or '店铺')
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', shop_name).rstrip(' .')[:100] or '店铺'
    run_dir = output / '.fuke-delete-runs' / stamp
    report = output / f'{safe_name}删除知识结果{stamp}.xlsx'
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
        _json(run_dir/'confirmed_plan.json', _backup(plan))
        _json(run_dir/'current_plan.json', _backup(current_plan))
        if current_plan.get('source_snapshot') is not None:
            from .export_service import clean_snapshot
            _json(run_dir/'source_before_delete.json', clean_snapshot(current_plan['source_snapshot']))
        # If the process is closed mid-request, this readable file must not
        # misleadingly look like a completed empty result. The final report
        # replaces these pending entries after all outcomes are recorded.
        pending = [{**target, 'reason': '任务尚未完成，此项结果待核实；请重新匹配或查看本次执行记录。'}
                   for target in original.values()]
        write_deletion_report(report, [], skipped, pending)
        journal = (run_dir/'events.jsonl').open('x', encoding='utf-8')
    except (OSError, ValueError, TypeError, ExportError):
        raise ExportError('无法创建删除结果记录，尚未发送删除请求，请检查保存位置。') from None

    stopped = threading.Event()
    lock = threading.Lock()
    deleted, failed, skipped_targets = [], [], []
    outcomes = {'deleted': deleted, 'failed': failed, 'skipped_target': skipped_targets}
    completed = 0
    stop_reason = ['']

    def halted():
        return stopped.is_set() or bool(cancel_event is not None and cancel_event.is_set())

    def notify(message):
        if progress is not None:
            try:
                progress(message)
            except Exception:
                pass

    def record(category, target, reason):
        nonlocal completed
        entry = {**_safe_target(target), 'reason': reason, 'candidate_count': target.get('candidate_count', 1)}
        with lock:
            try:
                journal.write(json.dumps({'status': category, **entry}, ensure_ascii=False)+'\n')
                journal.flush()
            except (OSError, ValueError, TypeError):
                stopped.set()
                raise ExportError('删除记录无法继续保存，已停止后续请求，请检查本次结果目录。') from None
            outcomes[category].append(entry)
            completed += 1
            message = f'已处理 {completed}/{len(original)} 条待删知识，已确认删除 {len(deleted)} 条。'
        notify(message)

    def check(target):
        try:
            state = verify_target(target)
            return state if state in ('absent', 'unchanged', 'changed', 'unknown') else 'unknown'
        except (AuthenticationError, CaptchaRequired) as error:
            stop_reason[0] = _safe_error(error)
            stopped.set()
            return 'unknown'
        except Exception:
            return 'unknown'

    def process(target):
        if halted():
            record('skipped_target', target, stop_reason[0] or '本次任务已停止，未发送删除请求。')
            return
        state = check(target)
        if state != 'unchanged':
            reason = {'absent': '后台已不存在此知识，未发送删除请求。',
                      'changed': '知识或关联条件已变化，未发送删除请求。',
                      'unknown': '删除前无法核对此知识，未发送删除请求。'}[state]
            if state == 'unknown' and stop_reason[0]:
                reason = stop_reason[0]
            record('skipped_target', target, reason)
            return
        for attempt in range(2):
            if halted():
                record('skipped_target' if attempt == 0 else 'failed', target,
                       '本次任务已停止，未发送删除请求。' if attempt == 0 else '首次请求未确认，任务已停止，未再次发送删除。')
                return
            try:
                delete_one(target)
            except DeletionSkippedError as error:
                # The transport performed its final membership check and did
                # not issue a POST. Keep this separate from failed writes.
                record('skipped_target', target, str(error))
                return
            except Exception as error:
                if isinstance(error, (AuthenticationError, CaptchaRequired)):
                    stop_reason[0] = _safe_error(error)
                    stopped.set()
                if _uncertain(error):
                    state = check(target)
                    if state == 'absent':
                        record('deleted', target, '删除响应未完整返回，回查已确认删除。')
                        return
                    if state == 'unchanged' and attempt == 0 and not halted():
                        continue
                    reason = {'unchanged': '删除请求重试后仍未完成，回查确认知识仍存在。',
                              'changed': '删除响应未确认，回查发现知识已变化，未继续重试。',
                              'unknown': '删除响应和回查均未能确认结果，未继续重试。'}[state]
                    record('failed', target, reason)
                    return
                record('failed', target, _safe_error(error))
                return
            else:
                state = check(target)
                if state == 'absent':
                    record('deleted', target, '已删除，并完成后台回读确认。')
                else:
                    record('failed', target, '福客已响应删除，但回读尚未确认目标消失；请核对后台，本次未再次删除。')
                return

    def group(targets):
        for target in targets:
            process(target)

    try:
        for target in changed_targets:
            record('skipped_target', target, target['reason'])
        groups = defaultdict(list)
        for target in eligible:
            groups[target['condition_id']].append(target)
        with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix='fuke-delete') as pool:
            futures = [pool.submit(group, targets) for targets in groups.values()]
            for future in as_completed(futures):
                future.result()
    finally:
        journal.close()

    for target in skipped_targets:
        for row in target.get('rows') or [target]:
            skipped.append({**_safe_row(row), 'reason': target['reason'], 'candidate_count': target.get('candidate_count', 1)})
    unique_skipped = {}
    for row in skipped:
        unique_skipped.setdefault(_row_key(row), row)
    skipped = list(unique_skipped.values())
    interrupted = halted()
    result = {'status': 'cancelled' if interrupted else 'completed_with_failures' if failed else
                        'completed_with_skipped' if skipped else 'completed',
              'shop_name': shop_name, 'platform': config.get('platform', ''),
              'shop_id': config['shop_id'], 'input_rows': plan.get('input_rows', 0),
              'planned_count': len(original), 'deleted_count': len(deleted), 'warnings': plan.get('warnings', []),
              'skipped_count': len(skipped), 'skipped_target_count': len(skipped_targets),
              'failed_count': len(failed), 'deleted': deleted, 'skipped': skipped, 'failed': failed,
              'report': str(report), 'xlsx': str(report), 'report_dir': str(output),
              'run_dir': str(run_dir), 'concurrency': concurrency,
              'stop_reason': stop_reason[0] or ('用户已停止本次任务。' if interrupted else '')}
    _json(run_dir/'result.json', result)
    try:
        write_deletion_report(report, deleted, skipped, failed)
    except ExportError:
        raise ExportError(f'删除操作已结束，已确认删除{len(deleted)}条，但结果表格未能更新；请查看本次记录目录：{run_dir}') from None
    notify(f'处理结束：已删除 {len(deleted)} 条，跳过 {len(skipped)} 行，失败或待核实 {len(failed)} 条。')
    return result
