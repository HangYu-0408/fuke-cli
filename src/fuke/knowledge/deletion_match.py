"""Read knowledge workbooks and build a read-only, unambiguous deletion plan.

No HTTP requests or deletion operations live here.  Workbook rows are compared
with the same public business values that the exporter writes, not with row
numbers saved by an earlier export.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
from pathlib import Path
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

from .common import ExportError
from .export_service import clean_snapshot, available_repositories
from .fuke_client import knowledge_contents
from .qa_mapping import HEADERS, CUSTOM_HEADERS, map_snapshot


_NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_KNOWN_SHEETS = {
    '导入模板': ('qa', 'normal'),
    '关联Agent知识': ('qa', 'agent'),
    '自定义知识库': ('custom', 'normal'),
    '自定义Agent知识': ('custom', 'agent'),
}
_CONDITION_FIELDS = (
    'id', 'kb_qa_id', 'shop_id', 'timeliness_type', 'timeliness_id',
    'merchant_relation_type', 'relation_ids', 'relation_sku_ids',
    'exclude_merchant_relation_type', 'exclude_relation_ids', 'exclude_relation_sku_ids',
    'order_relation_type_list', 'step_order_status', 'auto_send_type', 'sub_order_type_list',
    'csr_relation_type', 'csr_type', 'csr_ids', 'goods_title_relation_type',
    'goods_title_keywords', 'goods_title_keyword_groups',
)


def _newlines(value: str) -> str:
    return value.replace('\r\n', '\n').replace('\r', '\n')


def _runs(element: ET.Element | None) -> str:
    if element is None:
        return ''
    name = element.tag.rsplit('}', 1)[-1]
    if name in ('rPh', 'phoneticPr'):
        return ''
    if name == 't':
        return element.text or ''
    return ''.join(_runs(child) for child in element)


def _column_index(reference: str) -> int:
    match = re.fullmatch(r'([A-Z]+)[1-9]\d*', reference or '')
    if match is None:
        raise ExportError('表格含有无法识别的单元格位置，请重新保存为 XLSX 后重试。')
    result = 0
    for letter in match.group(1):
        result = result * 26 + ord(letter) - ord('A') + 1
    if result > 16384:
        raise ExportError('表格列数超过 Excel 上限。')
    return result


def _xml(package: zipfile.ZipFile, part: str) -> ET.Element:
    return ET.fromstring(package.read(part))


def _sheet_rows(package, part, strings, sheet_name, warnings):
    root = _xml(package, part)
    rows = []
    seen = set()
    previous_row = 0
    for row in root.findall('m:sheetData/m:row', _NS):
        number = int(row.get('r', previous_row + 1))
        if number <= 0 or number > 1_048_576 or number in seen:
            raise ExportError('表格包含重复或无效的行号，请重新保存后重试。')
        seen.add(number)
        previous_row = number
        values = {}
        previous_column = 0
        issue = ''
        for cell in row.findall('m:c', _NS):
            ref = cell.get('r')
            index = _column_index(ref) if ref else previous_column + 1
            if index in values:
                raise ExportError('表格包含重复单元格，请重新保存后重试。')
            previous_column = index
            kind = cell.get('t', 'n')
            raw = cell.find('m:v', _NS)
            raw_value = '' if raw is None or raw.text is None else raw.text
            if cell.find('m:f', _NS) is not None:
                if not raw_value:
                    issue = '公式没有已保存的计算结果，已跳过该行。'
                    break
                warnings.append({'sheet': sheet_name, 'excel_row': number,
                                 'reason': '公式只读取已保存的计算结果。'})
            if kind == 'inlineStr':
                value = _runs(cell.find('m:is', _NS))
            elif kind == 's':
                value = strings[int(raw_value)] if raw_value else ''
            elif kind in ('str', 'n', 'b', 'd'):
                value = raw_value
                if kind == 'n' and (len(raw_value) > 15 or 'e' in raw_value.lower()):
                    warnings.append({'sheet': sheet_name, 'excel_row': number,
                                     'reason': '按文件中的数值原文读取，长编号可能已被 Excel 改写。'})
            elif not raw_value:
                value = ''
            else:
                issue = '单元格内容不可读，已跳过该行。'
                break
            values[index] = value
        if issue:
            warnings.append({'sheet': sheet_name, 'excel_row': number, 'reason': issue})
        elif any(values.values()):
            rows.append((number, values))
    return sorted(rows, key=lambda item: item[0])


def read_deletion_workbook(path) -> dict:
    """Read every data row, including rows hidden by filters or manually.

    All business columns must be present. Column order may change, including
    the v1.3.0 custom layout with keyword groups in its last column.
    """
    path = Path(path).expanduser().resolve()
    try:
        payload = path.read_bytes()
        loaded_rows = []
        warnings = []
        with zipfile.ZipFile(io.BytesIO(payload)) as package:
            workbook = _xml(package, 'xl/workbook.xml')
            relationships = _xml(package, 'xl/_rels/workbook.xml.rels')
            relation_map = {item.get('Id'): item for item in relationships}
            strings = []
            if 'xl/sharedStrings.xml' in package.namelist():
                strings = [_runs(item) for item in _xml(package, 'xl/sharedStrings.xml')]
            for sheet in workbook.findall('m:sheets/m:sheet', _NS):
                name = sheet.get('name', '')
                if name == '模板使用说明':
                    continue
                relation = relation_map.get(sheet.get(f'{{{_REL_NS}}}id'))
                if relation is None or relation.get('TargetMode') == 'External':
                    raise ExportError('表格工作表引用无法识别，请使用完整的导出文件。')
                if relation.get('Type', '').rsplit('/', 1)[-1] != 'worksheet':
                    warnings.append({'sheet': name, 'reason': '跳过非数据工作表。'})
                    continue
                target = relation.get('Target', '').replace('\\', '/')
                part = posixpath.normpath(target.lstrip('/') if target.startswith('/') else 'xl/' + target)
                if not part.startswith('xl/worksheets/') or '/..' in part:
                    raise ExportError('表格工作表引用不在文件内部。')
                rows = _sheet_rows(package, part, strings, name, warnings)
                if not rows:
                    continue
                _, header = rows[0]
                headings = [value.strip() for _, value in sorted(header.items()) if value]
                if set(HEADERS).issubset(headings):
                    repository, expected = 'qa', HEADERS
                elif set(CUSTOM_HEADERS).issubset(headings):
                    repository, expected = 'custom', CUSTOM_HEADERS
                else:
                    warnings.append({'sheet': name, 'reason': '缺少完整的知识表头，已跳过该工作表。'})
                    continue
                lookup = {value.strip(): column for column, value in header.items() if value}
                if any(headings.count(value) != 1 for value in expected):
                    warnings.append({'sheet': name, 'reason': '业务列名重复，已跳过该工作表。'})
                    continue
                known = _KNOWN_SHEETS.get(name)
                if known is not None and known[0] != repository:
                    warnings.append({'sheet': name, 'reason': '名称与表头类型不一致，已按表头识别知识库。'})
                    known = None
                knowledge = known[1] if known is not None else None
                positions = {lookup[value] for value in expected}
                for number, cells in rows[1:]:
                    if any(value for col, value in cells.items() if col not in positions):
                        warnings.append({'sheet': name, 'excel_row': number,
                                         'reason': '知识字段外的附加列未参与匹配。'})
                    values = [cells.get(lookup[value], '') for value in expected]
                    if not any(values):
                        continue
                    loaded_rows.append({'sheet': name, 'excel_row': number,
                                        'repository': repository, 'knowledge': knowledge,
                                        'values': values})
        if not loaded_rows:
            reason = ' '.join(f"{w['sheet']} {w['reason']}" for w in warnings)
            raise ExportError('表格没有知识数据。' + reason)
        return {'file_path': str(path), 'file_sha256': hashlib.sha256(payload).hexdigest(),
                'input_rows': len(loaded_rows), 'rows': loaded_rows, 'warnings': warnings,
                'repositories': [repo for repo in ('qa', 'custom')
                                 if any(row['repository'] == repo for row in loaded_rows)]}
    except ExportError:
        raise
    except (OSError, KeyError, ValueError, TypeError, IndexError, RuntimeError,
            zipfile.BadZipFile, ET.ParseError):
        raise ExportError('无法读取删除表格，请关闭正在保存的文件，并使用完整的 XLSX 导出文件重试。') from None


def condition_content_fingerprint(condition: dict, content: dict) -> str:
    """Hash the real condition and item, excluding sibling contents and clocks.

    A sibling's deletion may change the condition's UpdatedAt value. The item's
    own timestamps remain included so a change to this item is still detected.
    """
    value = {'condition': {key: condition.get(key) for key in _CONDITION_FIELDS},
             'content': content}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def _positive_id(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not re.fullmatch(r'[0-9]+', str(value)) or int(value) <= 0:
        raise ExportError(f'后台返回的{label}无效，无法准确定位知识，请重新读取。')
    return int(value)


def _goods_key(value):
    value = _newlines(value)
    lines = value.split('\n')
    if value and all(re.fullmatch(r'[0-9]+', line) for line in lines):
        return ('ids', tuple(sorted(set(lines))))
    return ('text', value)


def _business_key(values, repository):
    index = 4 if repository == 'custom' else 3
    return tuple(_goods_key(value) if position == index else _newlines(value)
                 for position, value in enumerate(values))


def _loaded_copy(loaded):
    if not isinstance(loaded, dict) or not isinstance(loaded.get('rows'), list):
        raise ExportError('请先上传并读取待删除表格。')
    rows = []
    for row in loaded['rows']:
        if (not isinstance(row, dict) or row.get('repository') not in ('qa', 'custom') or
                row.get('knowledge') not in (None, 'normal', 'agent') or
                not isinstance(row.get('values'), list) or
                len(row['values']) != (12 if row['repository'] == 'custom' else 11) or
                any(not isinstance(value, str) for value in row['values']) or
                not isinstance(row.get('sheet'), str) or
                type(row.get('excel_row')) is not int or row['excel_row'] < 1):
            raise ExportError('待删除表格的知识行结构无效，请重新上传。')
        rows.append({key: copy.deepcopy(row[key]) for key in
                     ('sheet', 'excel_row', 'repository', 'knowledge', 'values')})
    repos = [repo for repo in ('qa', 'custom') if any(row['repository'] == repo for row in rows)]
    return {'file_path': str(loaded.get('file_path', '')),
            'file_sha256': str(loaded.get('file_sha256', '')),
            'input_rows': len(rows), 'rows': rows, 'repositories': repos,
            'warnings': loaded.get('warnings', [])}


def build_deletion_plan(loaded, snapshot) -> dict:
    """Match all columns, then globally exclude every ambiguous candidate.

    Matching happens before any execution. Numeric goods are compared as sets;
    all other business text is exact apart from equivalent newline encodings.
    """
    loaded = _loaded_copy(loaded)
    snapshot = clean_snapshot(snapshot)
    shop_id = _positive_id(snapshot['config']['shop_id'], '店铺编号')
    if any(repo not in available_repositories(snapshot) for repo in loaded['repositories']):
        raise ExportError('本次后台快照未包含上传表格所需的知识库，请重新读取。')
    records = {}
    lookup = {}
    for repository in loaded['repositories']:
        source = dict(snapshot)
        source['scenes'] = snapshot['custom_scenes'] if repository == 'custom' else snapshot['scenes']
        source['catalog_meta'] = snapshot.get('custom_catalog_meta' if repository == 'custom' else 'catalog_meta') or {}
        mapped = map_snapshot(source, repository=repository)
        ordinary = iter(mapped['rows'])
        agents = iter(mapped['agent_rows'])
        for meta in mapped['manifest']:
            values = next(agents if meta['is_agent'] else ordinary)
            condition_id = _positive_id(meta['condition_id'], '知识条件编号')
            content_id = _positive_id(meta['content_id'], '知识编号')
            scene_index, condition_index, content_index = meta['source_indices']
            scene = source['scenes'][scene_index]
            condition = scene['biz_kb_qa_conditions'][condition_index]
            if str(condition.get('shop_id')) != str(shop_id):
                raise ExportError('后台知识不属于当前店铺，已停止匹配。')
            content_rows = knowledge_contents(condition, meta['is_v2'])
            content = content_rows[content_index]
            if content.get('shop_id') is not None and str(content['shop_id']) != str(shop_id):
                raise ExportError('后台知识正文不属于当前店铺，已停止匹配。')
            # A migrated catalog can still return a legacy-only condition (or
            # the reverse). The deletion format follows the actual array used.
            version = 'v2' if content_rows is condition.get('biz_kb_qa_content_v2s') else 'legacy'
            key = f'{repository}:{condition_id}:{content_id}:{version}'
            fingerprint = condition_content_fingerprint(condition, content)
            knowledge = 'agent' if meta['is_agent'] else 'normal'
            if key not in records:
                records[key] = {'key': key, 'shop_id': shop_id, 'repository': repository,
                                'scene_id': meta['scene_id'],
                                'condition_id': condition_id, 'content_id': content_id,
                                'content_version': version, 'fingerprint': fingerprint,
                                'rows': [], 'values': list(values), 'knowledge': knowledge,
                                'question': values[2 if repository == 'custom' else 1],
                                'goods_count': 0, '_business_rows': [], '_goods': set()}
            record = records[key]
            if record['fingerprint'] != fingerprint or record['knowledge'] != knowledge:
                raise ExportError('后台同一知识编号对应了不同内容，请重新读取后再匹配。')
            record['_business_rows'].append(list(values))
            business = _business_key(values, repository)
            lookup.setdefault((repository, knowledge, business), set()).add(key)
            goods = business[4 if repository == 'custom' else 3]
            if goods[0] == 'ids':
                record['_goods'].update(goods[1])
    # A user may have combined the rows produced for >100 products. Support
    # that full goods set without merging distinct real backend identities.
    for key, record in records.items():
        if record['_goods']:
            values = list(record['values'])
            values[4 if record['repository'] == 'custom' else 3] = '\n'.join(sorted(record['_goods']))
            business = _business_key(values, record['repository'])
            lookup.setdefault((record['repository'], record['knowledge'], business), set()).add(key)
            record['goods_count'] = len(record['_goods'])
    matches = []
    blocked = set()
    for row in loaded['rows']:
        business = _business_key(row['values'], row['repository'])
        kinds = ('normal', 'agent') if row['knowledge'] is None else (row['knowledge'],)
        candidates = set()
        for knowledge in kinds:
            candidates.update(lookup.get((row['repository'], knowledge, business), set()))
        matches.append((row, candidates))
        if len(candidates) > 1:
            blocked.update(candidates)
    targets, skipped = {}, []
    for row, candidates in matches:
        if not candidates:
            skipped.append({**copy.deepcopy(row), 'reason': '未找到所有业务字段均一致的后台知识，已跳过',
                            'candidate_count': 0})
        elif len(candidates) > 1:
            skipped.append({**copy.deepcopy(row), 'reason': '匹配到多条后台知识，已全部跳过',
                            'candidate_count': len(candidates)})
        else:
            key = next(iter(candidates))
            if key in blocked:
                skipped.append({**copy.deepcopy(row), 'reason': '该知识同时涉及其他多重匹配行，本次已跳过',
                                'candidate_count': 1})
                continue
            if key not in targets:
                targets[key] = {name: copy.deepcopy(value) for name, value in records[key].items()
                                if not name.startswith('_')}
            targets[key]['rows'].append(copy.deepcopy(row))
    return {'config': copy.deepcopy(snapshot['config']), 'loaded': loaded,
            'warnings': loaded.get('warnings', []),
            'input_rows': len(loaded['rows']),
            'matched_rows': sum(len(target['rows']) for target in targets.values()),
            'targets': list(targets.values()), 'skipped': skipped,
            'target_count': len(targets), 'skipped_count': len(skipped)}
