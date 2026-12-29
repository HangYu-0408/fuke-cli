"""Convert a repository snapshot to the QA or custom-knowledge export layout.

This module performs no I/O and never changes the snapshot.  Source identifiers
remain in the manifest; any unrepresentable output field is blank and reported.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Any

from .common import ExportError, normalize_platform

HEADERS = [
    '场景', '知识问题(必填)', '知识内容(必填)',
    '绑定商品 (商品id或指定分类)', '订单状态', '知识时效', '预售状态',
    '限定客服', '人机协同开关', '智能转接开关', '夜间值守开关',
]
CUSTOM_HEADERS = ['顾客问法', '关键词组', *HEADERS[1:]]
FIELDS = ['场景', '知识问题', '知识内容', '绑定商品', '订单状态', '知识时效',
          '预售状态', '限定客服', '人机协同开关', '智能转接开关', '夜间值守开关']
PARENTS = {1: '售前', 2: '发货前', 3: '发货后', 4: '售后'}
SUB_NAMES = {
    15: '未下单', 2: '未付款', 3: '待付尾款', 1: '订单取消',
    4: '待发货', 5: '部分发货', 6: '待签收', 9: '已签收',
    8: '货到付款已签收', 10: '顾客申请退款', 11: '商家同意退款',
    20: '等待顾客退货', 14: '顾客已退货', 13: '商家拒绝退款',
    12: '退款成功', 7: '已评价', 16: '顾客申请换货',
    17: '退款关闭', 18: '换货中，等待顾客确认收货',
    19: '交易关闭', 21: '售后理由修改',
}
# Current platform eligibility from the site's order-status selector.  Douyin's
# current selector includes the two closed-order statuses, 17 and 19.
PLATFORM_SUBS = {
    'taobao': {1: [15, 2, 3, 1], 2: [4], 3: [5, 6],
               4: [9, 8, 10, 11, 20, 14, 13, 12, 7, 16, 17, 18, 19, 21]},
    'dd': {1: [15, 2, 1], 2: [4], 3: [6],
           4: [9, 10, 11, 14, 13, 12, 7, 17, 19]},
    'pdd': {1: [15, 2, 1], 2: [4], 3: [5, 6],
            4: [9, 10, 11, 20, 14, 13, 12]},
    'jd': {1: [15, 2, 1], 2: [4], 3: [6], 4: [9, 10, 7]},
}
PRESALES = {1: '', 2: '定金未付尾款未付', 3: '定金已付尾款未付',
            4: '定金已付尾款已付'}
TITLE = re.compile(r'^【([^】]*)】')
KNOWN_TAG = re.compile(
    r'\{(?:推理|原话复述|待办(?:@[^{}\r\n]+)?|记忆(?:触发点)?|分隔符|自定义Agent)\}')
INVALID_XML = re.compile(
    '[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')


def _list(value: Any, label: str) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        if 'data' in value:
            return _list(value['data'], label)
        for name in ('list', 'List', 'items'):
            if isinstance(value.get(name), list):
                return value[name]
    raise ExportError(f'{label}不是可识别的列表，请重新采集快照。')


def _integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r'[+-]?\d+', value):
        return int(value)
    return None


def _codes(value: Any) -> list[int | None] | None:
    if value is None:
        return []
    return [_integer(x) for x in value] if isinstance(value, list) else None


def _unique(values):
    return list(dict.fromkeys(values))


def _id_text(value: Any) -> str | None:
    # Floats cannot safely represent a long numeric identifier.
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    return text if text and not any(x in text for x in '\r\n') else None


def _names(value: Any) -> list[str] | None:
    if value is None:
        return []
    if isinstance(value, str):
        return [x.strip() for x in re.split(r'[,，;；|]', value) if x.strip()]
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return [x.strip() for x in value if x.strip()]
    return None


def _utf16_length(text: str) -> int:
    return len(text.encode('utf-16-le', errors='surrogatepass')) // 2


def _body_boundary(text: str) -> str:
    """Remove CR/LF only inside a known leading tag chain and its final gap."""
    position = 0
    pieces = []
    while True:
        tag = KNOWN_TAG.match(text, position)
        if not tag:
            break
        pieces.append(tag.group())
        position = tag.end()
        end = position
        while end < len(text) and text[end] in ' \t\r\n':
            end += 1
        pieces.append(text[position:end].replace('\r', '').replace('\n', ''))
        position = end
    return ''.join(pieces) + text[position:] if pieces else text


def _content_array(scene: dict, condition: dict, version: Any) -> tuple[list, bool, bool]:
    flags = [version, scene.get('is_v2'), condition.get('is_v2')]
    flags = [x for x in flags if isinstance(x, bool)]
    inferred = False
    if flags:
        # This matches the UI: an observed v2 flag promotes its descendants.
        is_v2 = any(flags)
    else:
        legacy = condition.get('biz_kb_qa_contents')
        modern = condition.get('biz_kb_qa_content_v2s')
        if legacy and modern:
            raise ExportError('快照有两套知识内容但没有is_v2标识，请重新采集知识版本信息。')
        is_v2 = bool(modern)
        inferred = bool(legacy or modern)
    primary = 'biz_kb_qa_content_v2s' if is_v2 else 'biz_kb_qa_contents'
    fallback = 'biz_kb_qa_contents' if is_v2 else 'biz_kb_qa_content_v2s'
    chosen = condition.get(primary) or condition.get(fallback) or []
    if not isinstance(chosen, list) or not all(isinstance(x, dict) for x in chosen):
        raise ExportError('知识内容结构不是可识别的列表，请重新采集快照。')
    return chosen, is_v2, inferred


def is_agent_knowledge(content: dict) -> bool:
    """Recognize each item's explicit Agent type, tag, or binding metadata."""
    if _integer(content.get('knowledge_type')) == 3:
        return True
    text = content.get('content')
    if isinstance(text, str) and '{自定义Agent}' in text:
        return True
    tags = content.get('tag_meta')
    if isinstance(tags, dict):
        tags = [tags]
    if not isinstance(tags, list):
        return False
    for tag in tags:
        if not isinstance(tag, dict):
            continue
        if tag.get('type') == 'custom_agent':
            return True
        identity = tag.get('agent_id')
        if isinstance(identity, str) and identity.strip() not in ('', '0'):
            return True
        if type(identity) is int and identity > 0:
            return True
    return False


def map_snapshot(snapshot: dict, *, repository: str = 'qa') -> dict:
    """Return ordinary/Agent rows and their mapping summary, without I/O."""
    if repository not in ('qa', 'custom'):
        raise ExportError('知识库类型仅支持qa或custom。')
    custom = repository == 'custom'
    fields = ['顾客问法', '关键词组', *FIELDS[1:]] if custom else FIELDS
    headers = CUSTOM_HEADERS if custom else HEADERS
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('config'), dict):
        raise ExportError('快照缺少店铺身份配置。')
    config = snapshot['config']
    platform = normalize_platform(config.get('platform', ''))
    shop_id = config.get('shop_id')
    if shop_id is None:
        raise ExportError('快照缺少店铺ID，无法核对导出范围。')
    scenes = _list(snapshot.get('scenes'), '场景')
    products = _list(snapshot.get('products'), '商品资料')
    categories = _list(snapshot.get('categories'), '商品分类')
    types = _list(snapshot.get('csr_types'), '客服类型')
    users = _list(snapshot.get('csr_users'), '客服账号')
    product_map, category_map = {}, {}
    for collection, target in ((products, product_map), (categories, category_map)):
        for item in collection:
            if not isinstance(item, dict):
                raise ExportError('商品或分类记录格式不正确，请重新采集。')
            if item.get('shop_id') is not None and str(item['shop_id']) != str(shop_id):
                raise ExportError('快照混入了其他店铺的商品或分类，请重新采集。')
            identity = _id_text(item.get('id', item.get('ID')))
            if identity is not None:
                target[identity] = item
    type_map = {str(x.get('id', x.get('ID'))): x.get('name') for x in types
                if isinstance(x, dict)}
    user_map = {str(x.get('ID', x.get('id'))): x.get('nickName') or x.get('name')
                for x in users if isinstance(x, dict)}
    meta = snapshot.get('catalog_meta') or {}
    version = meta.get('is_v2', config.get('is_v2')) if isinstance(meta, dict) else config.get('is_v2')
    child_map = PLATFORM_SUBS.get(platform, dict.fromkeys(PARENTS, ()))
    eligible = {x for values in child_map.values() for x in values}
    rows, agent_rows, manifest, unmapped, notes, split_conditions = [], [], [], [], [], []
    counts = Counter()
    condition_ids, knowledge_scene_ids = set(), set()
    source_keys = set()

    for scene_index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise ExportError('场景记录格式不正确，请重新采集快照。')
        for condition_index, condition in enumerate(_list(scene.get('biz_kb_qa_conditions'), '知识条件')):
            if not isinstance(condition, dict):
                raise ExportError('知识条件格式不正确，请重新采集快照。')
            if condition.get('shop_id') is not None and str(condition['shop_id']) != str(shop_id):
                raise ExportError('快照混入了其他店铺的知识条件，请重新采集。')
            contents, is_v2, inferred = _content_array(scene, condition, version)
            if not contents:
                continue
            condition_id = condition.get('id', condition.get('condition_id'))
            scene_id = scene.get('id')
            condition_ids.add((scene_index, condition_index))
            knowledge_scene_ids.add(scene_index)
            ctx = {'repository': repository, 'scene_id': scene_id, 'condition_id': condition_id}
            condition_issues = []

            def problem(field, reason, **details):
                condition_issues.append({'field': field, 'reason': reason, **details})

            def note(field, reason, **details):
                notes.append({**ctx, 'content_ids': [x.get('id') for x in contents],
                              'field': field, 'reason': reason, **details})

            if inferred:
                note('知识版本', '未提供版本标识，按唯一非空内容数组读取')
            for counter, present in (
                ('sku_condition_count', condition.get('relation_sku_ids')),
                ('excluded_product_condition_count', condition.get('exclude_relation_ids') or
                 condition.get('exclude_relation_sku_ids')),
                ('goods_title_condition_count', _integer(condition.get('goods_title_relation_type'))
                 not in (None, 0)),
            ):
                if present:
                    counts[counter] += 1

            mode = _integer(condition.get('merchant_relation_type'))
            relation = condition.get('relation_ids')
            if relation is None:
                relation = []
            relation_valid = isinstance(relation, list) and all(_id_text(x) is not None for x in relation)
            ids = _unique(_id_text(x) for x in relation) if relation_valid else []
            batches = ['']
            if mode in (1, 2):
                if not relation_valid or not ids:
                    problem('绑定商品', '指定范围没有有效关联ID，已留空')
                elif mode == 1:
                    missing = [x for x in ids if x not in product_map or
                               _id_text(product_map[x].get('c_id')) is None]
                    if missing:
                        problem('绑定商品', '商品ID无法完整转换为平台商品ID，整格留空',
                                missing_product_ids=missing)
                    else:
                        bound = _unique(_id_text(product_map[x]['c_id']) for x in ids)
                        batches = ['\n'.join(bound[i:i + 100]) for i in range(0, len(bound), 100)]
                        if len(batches) > 1:
                            split_conditions.append({**ctx, 'products': len(bound),
                                                     'knowledge_count': len(contents),
                                                     'batches': len(batches)})
                else:
                    missing = [x for x in ids if x not in category_map or
                               not isinstance(category_map[x].get('category_name'), str) or
                               not category_map[x]['category_name']]
                    if missing:
                        problem('绑定商品', '分类ID无法完整转换为分类名称，整格留空',
                                missing_category_ids=missing)
                    else:
                        batches = ['，'.join(_unique(category_map[x]['category_name'] for x in ids))]
            elif mode != 0:
                problem('绑定商品', '绑定范围类型缺失或未知，已留空', value=condition.get('merchant_relation_type'))

            main_codes = _codes(condition.get('order_relation_type_list'))
            sub_codes = _codes(condition.get('sub_order_type_list'))
            order_status = ''
            if main_codes is None or sub_codes is None:
                problem('订单状态', '订单状态不是有效数组，已留空')
            elif any(x not in PARENTS for x in main_codes) or any(x not in SUB_NAMES for x in sub_codes):
                problem('订单状态', '包含未知订单状态码，已留空',
                        unknown_parents=[x for x in main_codes if x not in PARENTS],
                        unknown_subs=[x for x in sub_codes if x not in SUB_NAMES])
            else:
                ineligible = _unique(x for x in sub_codes if x not in eligible)
                valid_subs = _unique(x for x in sub_codes if x in eligible)
                if ineligible:
                    counts['legacy_status_condition_count'] += 1
                    note('订单状态', '按前端显示规则忽略当前平台不适用的历史子状态码',
                         ignored_sub_status_codes=ineligible)
                if sub_codes and not valid_subs:
                    problem('订单状态', '本平台没有可映射的有效子状态，已留空')
                else:
                    mains = _unique(main_codes)
                    if valid_subs:
                        derived = [p for p in PARENTS if set(valid_subs) & set(child_map[p])]
                        if set(mains) != set(derived):
                            note('订单状态', '按前端显示规则从有效子状态确定一级状态',
                                 source_parents=mains, effective_parents=derived)
                        mains = [x for x in mains if x in derived] + [x for x in derived if x not in mains]
                    elif mains:
                        note('订单状态', '源子状态为空，按提供的一级状态映射')
                    parts = []
                    partial = False
                    for parent in mains:
                        selected = [x for x in valid_subs if x in child_map[parent]]
                        part = PARENTS[parent]
                        if selected and set(selected) != set(child_map[parent]):
                            part += '（' + ','.join(SUB_NAMES[x] for x in selected) + '）'
                            partial = True
                        parts.append(part)
                    order_status = ','.join(parts)
                    if partial:
                        counts['partial_order_status_condition_count'] += 1

            time_type = _integer(condition.get('timeliness_type'))
            time_id = condition.get('timeliness_id')
            time_name = ''
            if time_type == 2 or time_type == 1 and time_id in (None, 0, '0', ''):
                problem('知识时效', '原时效不存在或已删除，已留空')
            elif time_type not in (None, 0, 1):
                problem('知识时效', '时效类型未知，已留空', value=condition.get('timeliness_type'))
            elif time_id not in (None, 0, '0', ''):
                time = condition.get('biz_kb_qa_timeliness') or {}
                time_name = time.get('name') if isinstance(time, dict) else None
                if not isinstance(time_name, str) or not time_name:
                    problem('知识时效', '关联时效没有可映射名称，已留空')
                    time_name = ''
            presale_code = _integer(condition.get('step_order_status'))
            presale = PRESALES.get(presale_code, '')
            if condition.get('step_order_status') is not None and presale_code not in PRESALES:
                problem('预售状态', '预售状态码未知，已留空', value=condition.get('step_order_status'))

            csr = ''
            csr_relation = _integer(condition.get('csr_relation_type'))
            if csr_relation == 2:
                csr_type = _integer(condition.get('csr_type'))
                names = _names(condition.get('csr_names'))
                csr_ids = condition.get('csr_ids') or []
                if not isinstance(csr_ids, list) or any(_id_text(x) is None for x in csr_ids):
                    problem('限定客服', '客服关联ID不是有效数组，已留空')
                elif csr_type not in (1, 2):
                    problem('限定客服', '客服类型未知，已留空', value=condition.get('csr_type'))
                else:
                    csr_ids = _unique(_id_text(x) for x in csr_ids)
                    lookup = type_map if csr_type == 1 else user_map
                    if csr_ids and all(isinstance(lookup.get(x), str) and lookup[x] for x in csr_ids):
                        names = [lookup[x] for x in csr_ids]
                    if names and (not csr_ids or len(names) >= len(csr_ids)):
                        csr = ','.join(_unique(names))
                    else:
                        problem('限定客服', '客服ID无法完整转换为名称，整格留空', csr_ids=csr_ids)
            elif csr_relation != 1:
                problem('限定客服', '客服关联范围缺失或未知，已留空', value=condition.get('csr_relation_type'))
            if condition.get('csr_group_invalid') or condition.get('csr_group_invalid_ids'):
                counts['invalid_csr_condition_count'] += 1

            for content_index, content in enumerate(contents):
                content_id = content.get('id')
                context = {**ctx, 'content_id': content_id,
                           'source_indices': [scene_index, condition_index, content_index]}
                counts['source_knowledge_count'] += 1
                key = (repository, str(scene_id), str(condition_id), str(content_id))
                if key in source_keys:
                    counts['duplicate_source_identity_count'] += 1
                source_keys.add(key)
                for entry in condition_issues:
                    unmapped.append({**context, **entry})

                def content_problem(field, reason, **details):
                    unmapped.append({**context, 'field': field, 'reason': reason, **details})

                def safe_cell(value, field):
                    if not isinstance(value, str):
                        content_problem(field, '源字段不是文本，已留空')
                        return ''
                    bad = INVALID_XML.search(value)
                    if bad:
                        content_problem(field, '包含Excel不支持的XML字符，已留空',
                                        character=f'U+{ord(bad.group()):04X}')
                        return ''
                    length = _utf16_length(value)
                    if length > 32767:
                        content_problem(field, '超过Excel单格32767个UTF16单位，已留空',
                                        source_utf16_length=length)
                        return ''
                    return value

                if custom:
                    # Custom questions and keyword groups are independent,
                    # optional retrieval inputs. Keep '+' and ';' verbatim.
                    scene_title = scene.get('question')
                    scene_title = '' if scene_title is None else scene_title
                    keyword_groups = scene.get('title')
                    keyword_groups = '' if keyword_groups is None else keyword_groups
                else:
                    scene_title = scene.get('title')
                    if not isinstance(scene_title, str) or not scene_title:
                        content_problem('场景', '原始场景名称缺失或不是文本，已留空')
                        scene_title = ''
                text = content.get('content')
                if not isinstance(text, str):
                    content_problem('知识内容', '原content缺失或不是文本，已留空')
                    text = ''
                heading = TITLE.match(text)
                if heading:
                    question = heading.group(1)
                    body = text[heading.end():]
                    if not question:
                        content_problem('知识问题', '开头【】内没有问题文字，已留空')
                else:
                    question, body = '', text
                    content_problem('知识问题', '正文没有开头【标题】，问题列留空且正文保留原文')
                normalized = _body_boundary(body)
                if normalized != body:
                    counts['tag_boundary_normalized_knowledge_count'] += 1
                    counts['tag_boundary_removed_linebreak_characters'] += \
                        body.count('\r') + body.count('\n') - normalized.count('\r') - normalized.count('\n')
                body = normalized
                if not body.strip():
                    content_problem('知识内容', '去除标题后没有正文，已留空')
                if len(body) > 2000:
                    notes.append({**context, 'field': '知识内容',
                                  'reason': '超过模板说明的2000字，保留全文未截断',
                                  'source_characters': len(body)})
                if content.get('enabled') is False:
                    counts['inactive_knowledge_count'] += 1
                is_agent = is_agent_knowledge(content)
                if is_agent:
                    counts['agent_knowledge_count'] += 1
                else:
                    counts['normal_knowledge_count'] += 1

                sends = condition.get('auto_send_type')
                if sends is None:
                    sends = content.get('auto_send_types')
                send_codes = _codes(sends) if sends is not None else None
                if send_codes is None or any(x not in (1, 2, 3) for x in send_codes):
                    switches = ['', '', '']
                    reason = '缺少有效自动发送开关，已留空' if sends is None else '自动发送开关格式或状态码未知，已留空'
                    for field in FIELDS[8:]:
                        content_problem(field, reason)
                else:
                    switches = ['开启' if x in send_codes else '关闭' for x in (1, 2, 3)]
                values = [scene_title, question, body, '', order_status, time_name, presale, csr, *switches]
                if custom:
                    values.insert(1, keyword_groups)
                base = [safe_cell(value, field) for value, field in zip(values, fields)]
                content_hash = hashlib.sha256(text.encode('utf-8', errors='surrogatepass')).hexdigest()
                target_rows = agent_rows if is_agent else rows
                sheet_name = ('自定义Agent知识' if is_agent else '自定义知识库') if custom else (
                    '关联Agent知识' if is_agent else '导入模板')
                for batch_index, binding in enumerate(batches):
                    row = base.copy()
                    row[4 if custom else 3] = safe_cell(binding, '绑定商品')
                    target_rows.append(row)
                    manifest.append({**context, 'sheet_name': sheet_name,
                                     'is_agent': is_agent, 'excel_row': len(target_rows) + 1,
                                     'binding_batch': batch_index + 1,
                                     'binding_batches': len(batches),
                                     'content_sha256': content_hash, 'is_v2': is_v2})

    core_fields = fields[:4 if custom else 3]
    core_issues = [x for x in unmapped if x['field'] in core_fields]
    all_rows = rows + agent_rows
    summary = {
        'repository': repository,
        'shop_id': shop_id, 'shop_name': config.get('shop_name', ''), 'platform': platform,
        'scenes_read': len(scenes), 'scenes_with_knowledge': len(knowledge_scene_ids),
        'conditions': len(condition_ids), 'source_knowledge_count': counts['source_knowledge_count'],
        'output_data_rows': len(all_rows), 'normal_data_rows': len(rows),
        'agent_data_rows': len(agent_rows), 'output_columns': len(fields), 'first_column': fields[0],
        'split_condition_count': len(split_conditions), 'split_conditions': split_conditions,
        'extra_rows_due_to_product_splits': len(all_rows) - counts['source_knowledge_count'],
        'inactive_knowledge_count': counts['inactive_knowledge_count'],
        'agent_knowledge_count': counts['agent_knowledge_count'],
        'normal_knowledge_count': counts['normal_knowledge_count'],
        'sku_condition_count': counts['sku_condition_count'],
        'excluded_product_condition_count': counts['excluded_product_condition_count'],
        'goods_title_condition_count': counts['goods_title_condition_count'],
        'invalid_csr_condition_count': counts['invalid_csr_condition_count'],
        'legacy_status_condition_count': counts['legacy_status_condition_count'],
        'partial_order_status_condition_count': counts['partial_order_status_condition_count'],
        'duplicate_source_identity_count': counts['duplicate_source_identity_count'],
        'tag_boundary_normalized_knowledge_count': counts['tag_boundary_normalized_knowledge_count'],
        'tag_boundary_removed_linebreak_characters': counts['tag_boundary_removed_linebreak_characters'],
        'unmapped': unmapped, 'unmapped_field_count': len(unmapped),
        'core_field_issues': core_issues, 'core_fields_complete': not core_issues,
        'mapping_complete': not unmapped, 'mapping_notes': notes,
        'max_cell_characters': max((len(x) for row in all_rows for x in row), default=0),
        'max_cell_utf16_units': max((_utf16_length(x) for row in all_rows for x in row), default=0),
        'template_sheet_name': '自定义知识库' if custom else '导入模板',
        'verification': dict(snapshot.get('verification') or {}),
    }
    return {'rows': rows, 'agent_rows': agent_rows, 'headers': list(headers),
            'manifest': manifest, 'summary': summary}
