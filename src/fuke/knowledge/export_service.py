"""Shared, UI-independent export operations used by the CLI and desktop app."""
from __future__ import annotations
import datetime as dt
import json
import pathlib
import re
import uuid
from .common import ExportError, normalize_platform, without_secrets
from .export_options import category_specs, repository_codes, validate_knowledge, selection_label

from .. import __version__ as VERSION
SHANGHAI = dt.timezone(dt.timedelta(hours=8))
SOURCE_KEYS = ('schema_version', 'config', 'catalog_meta', 'scenes', 'products',
               'categories', 'csr_types', 'csr_users', 'verification', 'fetch_summary',
               'custom_scenes', 'custom_catalog_meta', 'collected_repositories', 'export_selection')
CONFIG_KEYS = ('base_url', 'is_v2', 'shop_id', 'shop_name', 'platform', 'customer_id', 'parent_id', 'read_concurrency')

def write_json(path, value):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')

def available_repositories(snapshot):
    declared = snapshot.get('collected_repositories')
    if declared is None:
        declared = [code for code, key in (('qa', 'scenes'), ('custom', 'custom_scenes')) if key in snapshot]
    if (not isinstance(declared, (tuple, list)) or not declared or
            any(value not in ('qa', 'custom') for value in declared)):
        raise ExportError('快照缺少有效的已采集知识库范围。')
    return tuple(code for code in ('qa', 'custom') if code in declared)


def clean_snapshot(snapshot):
    if not isinstance(snapshot, dict):
        raise ExportError('快照应为包含店铺和知识的 JSON 对象。')
    result = {key: snapshot[key] for key in SOURCE_KEYS if key in snapshot}
    raw = snapshot.get('config') or snapshot
    if not isinstance(raw, dict):
        raise ExportError('快照中的店铺配置 config 无法读取。')
    config = {key: raw[key] for key in CONFIG_KEYS if key in raw}
    if not config.get('shop_id'):
        # Some earlier downloads kept shop ownership only on the conditions.
        owners = {str(cond['shop_id']) for key in ('scenes', 'custom_scenes')
                  for scene in (snapshot.get(key) or []) if isinstance(scene, dict)
                  for cond in (scene.get('biz_kb_qa_conditions') or [])
                  if isinstance(cond, dict) and cond.get('shop_id')}
        if len(owners) == 1:
            config['shop_id'] = owners.pop()
    if not str(config.get('shop_name') or '').strip():
        config['shop_name'] = '店铺' + str(config.get('shop_id', ''))
    try:
        if isinstance(config.get('shop_id'), bool):
            raise ValueError
        config['shop_id'] = int(config['shop_id'])
        if config['shop_id'] <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ExportError('快照缺少可唯一定位店铺的编号，请核对 config.shop_id。') from None
    config['platform'] = normalize_platform(config.get('platform') or '')
    result['config'] = config
    repositories = available_repositories(snapshot)
    result['collected_repositories'] = list(repositories)
    for code, key in (('qa', 'scenes'), ('custom', 'custom_scenes')):
        if code in repositories and not isinstance(result.get(key), list):
            raise ExportError('快照缺少已采集知识库的场景列表：' + code)
        if code not in repositories and result.get(key):
            raise ExportError('快照数据与声明的采集范围不一致。')
        for scene in result.get(key, []):
            if not isinstance(scene, dict):
                raise ExportError('快照场景结构不正确。')
            conditions = scene.get('biz_kb_qa_conditions') or []
            if not isinstance(conditions, list) or any(not isinstance(item, dict) for item in conditions):
                raise ExportError('快照知识条件结构不正确。')
            for condition in conditions:
                if condition.get('shop_id') is not None and str(condition['shop_id']) != str(config['shop_id']):
                    raise ExportError('快照包含其他店铺的数据，已停止导出。')
    result.setdefault('scenes', [])
    if not isinstance(result.get('verification'), dict):
        result.pop('verification', None)
    if isinstance(result.get('fetch_summary'), dict):
        result['fetch_summary'] = {k: v for k, v in result['fetch_summary'].items()
                                   if k.casefold() not in ('password', 'token', 'x-token', 'username', 'credentials')}
    else:
        result.pop('fetch_summary', None)
    return without_secrets(result)

def load_snapshot(path):
    path = pathlib.Path(path).expanduser().resolve()
    try:
        if path.is_dir() and (path / 'source.json').is_file():
            path = path / 'source.json'
        if path.is_dir():
            result = {}
            for key in SOURCE_KEYS:
                member = path / (key + '.json')
                if member.is_file():
                    result[key] = json.loads(member.read_text(encoding='utf-8-sig'))
        else:
            result = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        raise ExportError('无法读取原始快照，请检查路径和JSON文件。') from None
    return clean_snapshot(result)

def safe_filename(shop_name, moment):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(shop_name)).rstrip(' .')
    name = name[:100] or '店铺'
    return f'{name}导出知识{moment.strftime("%Y-%m-%d_%H-%M-%S")}.xlsx'

def export_snapshot(snapshot, output_dir, progress=None, *, repository=None, knowledge=None):
    """Create the workbook and private reports from a validated shop snapshot."""
    snapshot = clean_snapshot(snapshot)
    available = available_repositories(snapshot)
    previous = snapshot.get('export_selection')
    previous = previous if isinstance(previous, dict) else {}
    if repository is None:
        repository = previous.get('repository') or ('all' if len(available) == 2 else available[0])
    if knowledge is None:
        knowledge = previous.get('knowledge', 'all')
    requested = repository_codes(repository)
    validate_knowledge(knowledge)
    missing = [code for code in requested if code not in available]
    if missing:
        raise ExportError('快照未采集所需知识库（' + ','.join(missing) + '），请重新取数或选择快照已包含的范围。')
    specs = category_specs(repository, knowledge)
    snapshot['export_selection'] = {'repository': repository, 'knowledge': knowledge}
    if progress:
        progress('正在转换知识并生成表格。')
    from .qa_mapping import map_snapshot
    from .xlsx_writer import write_workbook
    moment = dt.datetime.now(SHANGHAI)
    output_dir = pathlib.Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    run_dir = output_dir / '.fuke-export-runs' / (moment.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8])
    run_dir.mkdir(parents=True)
    write_json(run_dir / 'source.json', snapshot)
    mapped_repositories = {}
    for code in requested:
        source = dict(snapshot)
        source['scenes'] = snapshot['scenes'] if code == 'qa' else snapshot['custom_scenes']
        source['catalog_meta'] = snapshot.get('catalog_meta' if code == 'qa' else 'custom_catalog_meta') or {}
        mapped_repositories[code] = map_snapshot(source, repository=code)
    data_sheets, manifest, unmapped = [], [], []
    knowledge_counts = {'qa_normal': 0, 'qa_agent': 0, 'custom_normal': 0, 'custom_agent': 0}
    selected_rows = {}
    for spec in specs:
        mapped = mapped_repositories[spec['kind']]
        rows = mapped['agent_rows' if spec['agent'] else 'rows']
        selected_rows[spec['key']] = rows
        records = [item for item in mapped['manifest'] if bool(item['is_agent']) == spec['agent']]
        manifest.extend(records)
        indices = {tuple(item['source_indices']) for item in records}
        knowledge_counts[spec['key']] = len(indices)
        unmapped.extend(item for item in mapped['summary']['unmapped']
                        if tuple(item.get('source_indices', ())) in indices)
        if rows:
            data_sheets.append({**spec, 'rows': rows})
    if not data_sheets:
        data_sheets.append({**specs[0], 'rows': []})
    for filename, key in (('mapped_rows', 'qa_normal'), ('agent_rows', 'qa_agent'),
                          ('custom_rows', 'custom_normal'), ('custom_agent_rows', 'custom_agent')):
        write_json(run_dir / (filename + '.json'), selected_rows.get(key, []))
    write_json(run_dir / 'row_manifest.json', manifest)
    total_rows = sum(len(item['rows']) for item in data_sheets)
    source_count = sum(knowledge_counts.values())
    summary = {
        'source_knowledge_count': source_count, 'output_data_rows': total_rows,
        'knowledge_counts': knowledge_counts, 'export_selection': snapshot['export_selection'],
        'extra_rows_due_to_product_splits': total_rows-source_count,
        'unmapped': unmapped, 'unmapped_field_count': len(unmapped), 'mapping_complete': not unmapped,
        'repositories': {code: item['summary'] for code, item in mapped_repositories.items()},
    }
    write_json(run_dir / 'mapping_summary.json', summary)
    output = output_dir / safe_filename(snapshot['config']['shop_name'], moment)
    if output.exists():
        output = output.with_name(output.stem + '-' + moment.strftime('%f') + output.suffix)
    try:
        validation = write_workbook([], output, data_sheets=data_sheets)
    except (ExportError, OSError) as error:
        raise ExportError(f'表格未生成，已保留快照 {run_dir / "source.json"}。{error}') from None
    write_json(run_dir / 'workbook_validation.json', validation)
    sheets = [{key: value for key, value in item.items() if key != 'rows'} |
              {'rows': len(item['rows'])} for item in data_sheets]
    normal_count = knowledge_counts['qa_normal'] + knowledge_counts['custom_normal']
    agent_count = knowledge_counts['qa_agent'] + knowledge_counts['custom_agent']
    normal_rows = sum(len(rows) for key, rows in selected_rows.items() if key.endswith('_normal'))
    agent_rows = sum(len(rows) for key, rows in selected_rows.items() if key.endswith('_agent'))
    sheet_names = {item['key']: item['name'] for item in sheets}
    result = {
        'status': 'completed_with_unmapped_fields' if unmapped else 'completed',
        'version': VERSION, 'shop_id': snapshot['config']['shop_id'],
        'warnings': (snapshot.get('fetch_summary') or {}).get('warnings', []),
        'shop_name': snapshot['config']['shop_name'],
        'platform': snapshot['config']['platform'],
        'source_knowledge_count': source_count, 'output_data_rows': total_rows,
        'normal_knowledge_count': normal_count, 'agent_knowledge_count': agent_count,
        'qa_knowledge_count': knowledge_counts['qa_normal'] + knowledge_counts['qa_agent'],
        'custom_knowledge_count': knowledge_counts['custom_normal'] + knowledge_counts['custom_agent'],
        'knowledge_counts': knowledge_counts, 'sheets': sheets,
        'repository_scope': repository, 'knowledge_scope': knowledge,
        'selection_label': selection_label(repository, knowledge),
        'normal_data_rows': normal_rows, 'agent_data_rows': agent_rows,
        'import_sheet': sheet_names.get('qa_normal'),
        'agent_knowledge_sheet': sheet_names.get('qa_agent'),
        'custom_sheet': sheet_names.get('custom_normal'),
        'custom_agent_sheet': sheet_names.get('custom_agent'),
        'columns': max(item['columns'] for item in sheets), 'xlsx': str(output),
        'unmapped_field_count': len(unmapped), 'unmapped': unmapped,
        'snapshot': str(run_dir / 'source.json'),
        'mapping_report': str(run_dir / 'mapping_summary.json'),
        'validation_report': str(run_dir / 'workbook_validation.json'),
    }
    write_json(run_dir / 'result.json', result)
    if progress:
        progress('表格已生成并完成核对。')
    return result


def export_shop(client, shop_name, platform, output_dir, shop_id=None,
                concurrency=8, progress=None, *, repository='all', knowledge='all'):
    """Reconfirm the visible target, collect it fully, then use the same writer."""
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency <= 0:
        raise ExportError('并发数必须是正整数。')
    from .fuke_client import collect_snapshot
    repositories = repository_codes(repository)
    validate_knowledge(knowledge)
    shop = client.select_shop(shop_name, platform, shop_id=shop_id)
    snapshot = collect_snapshot(client, shop, concurrency=concurrency, progress=progress,
                                repositories=repositories)
    return export_snapshot(snapshot, output_dir, progress=progress,
                           repository=repository, knowledge=knowledge)
