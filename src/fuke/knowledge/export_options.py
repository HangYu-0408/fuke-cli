"""Independent repository and Agent filters shared by CLI and desktop."""
from .common import ExportError

REPOSITORY_LABELS = {'all': '全部知识库', 'qa': '问答知识库', 'custom': '自定义知识库'}
KNOWLEDGE_LABELS = {'all': '全部知识', 'normal': '普通（非Agent）知识', 'agent': '绑定Agent的知识'}
CATEGORIES = (
    {'key': 'qa_normal', 'name': '导入模板', 'kind': 'qa', 'agent': False, 'columns': 11},
    {'key': 'qa_agent', 'name': '关联Agent知识', 'kind': 'qa', 'agent': True, 'columns': 11},
    {'key': 'custom_normal', 'name': '自定义知识库', 'kind': 'custom', 'agent': False, 'columns': 12},
    {'key': 'custom_agent', 'name': '自定义Agent知识', 'kind': 'custom', 'agent': True, 'columns': 12},
)


def repository_codes(value):
    if value not in REPOSITORY_LABELS:
        raise ExportError('知识库范围须为all、qa或custom。')
    return ('qa', 'custom') if value == 'all' else (value,)


def validate_knowledge(value):
    if value not in KNOWLEDGE_LABELS:
        raise ExportError('知识类型须为all、normal或agent。')
    return value


def category_specs(repository, knowledge):
    repositories = repository_codes(repository)
    validate_knowledge(knowledge)
    return [dict(item) for item in CATEGORIES if item['kind'] in repositories and
            (knowledge == 'all' or item['agent'] == (knowledge == 'agent'))]


def selection_label(repository, knowledge):
    repository_codes(repository)
    validate_knowledge(knowledge)
    return REPOSITORY_LABELS[repository] + ' · ' + KNOWLEDGE_LABELS[knowledge]
