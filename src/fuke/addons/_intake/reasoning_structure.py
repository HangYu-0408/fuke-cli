"""Validate the ordered workflow and nested branches of reasoning knowledge."""
import re


class ReasoningStructureError(ValueError):
    pass


NODE = re.compile(r'^( *)(?:(?P<number>[1-9]\d*)\.\s*|-\s+)(?P<text>\S.*)$')
REPLY_ACTION = re.compile(r'回复|回答|反问|询问|追问|告知|说明|引导|安抚|继续接待|不再回应|无需回应|不重复回应')
FIXED_REPLY = re.compile(r'(?:回复|回答|话术|告知)(?:话术)?\s*[：:]\s*')
CONDITION_START = re.compile(r'^(?:若|如果|当|仅当|只有|假如|顾客|客户|用户|买家)')
TODO_MARKER = re.compile(r'\{待办(?:@默认)?\}')
DYNAMIC_SEPARATOR = re.compile(r'(?:以|用|使用)\s*\[sep\]\s*(?:分隔|隔开)|在(?:消息|回复|话术)(?:之间|间)插入\[sep\]')
EXPLICIT_MESSAGE = re.compile(r'(?:^|[，,：:])\s*(?:回复|回答|发送)(?![：:]|要求|范围|限制|内容|顺序|方式|格式|时机|条件|语气|原则|时|前|后|中|应|需|须)|^(?:先|再|接着|然后|继续)(?:回复|回答|发送)|第[一二三四五六七八九十\d]+条(?:消息|回复)')


def fixed_replies(node):
    """Parse reply instructions outside their own quoted message content."""
    text, replies, offset = node['text'], [], 0
    for marker in re.finditer(r'\[\s*sep\s*\]', text, re.I):
        if marker.group() != '[sep]':
            raise ReasoningStructureError(f"第{node['line']}行：消息分隔符必须原样写为[sep]。")
    while reply := FIXED_REPLY.search(text, offset):
        suffix = text[reply.end():]
        if not suffix and node['children']:
            break
        quote = suffix[:1]
        closing = {'“': '”', '‘': '’', '"': '"', "'": "'"}.get(quote)
        end = suffix.find(closing, 1) if closing else -1
        if end < 0:
            raise ReasoningStructureError(f"第{node['line']}行：固定回复须放在完整引号内；动态回复要求写成明确的组织话术指令。")
        message = suffix[1:end]
        messages = message.split('[sep]')
        if any(not TODO_MARKER.sub('', segment).strip() for segment in messages):
            raise ReasoningStructureError(f"第{node['line']}行：[sep]两侧必须有实际消息，不能位于首尾或产生空消息。")
        if any(TODO_MARKER.search(segment) for segment in messages[:-1]):
            raise ReasoningStructureError(f"第{node['line']}行：待办应放在[sep]分隔后的最终等待消息末尾。")
        offset = reply.end() + end + 1
        replies.append({'prefix': text[:reply.start()], 'start': reply.end(), 'end': offset})
        tail = text[offset:]
        if re.match(r'^[\s，,；;。]*(?:然后|再|接着|继续|并|且)?(?:发送|发|说)?[：:\s]*[“‘"\']', tail):
            raise ReasoningStructureError(f"第{node['line']}行：同一分支的连续消息应放在一条回复里用[sep]分隔，不能并列写多条话术。")
    if len(replies) > 1:
        raise ReasoningStructureError(f"第{node['line']}行：同一分支只能有一条回复指令，连续消息须用[sep]分隔。")
    dynamic = list(DYNAMIC_SEPARATOR.finditer(text))
    for marker in re.finditer(re.escape('[sep]'), text):
        if not any(r['start'] <= marker.start() < r['end'] for r in replies) and not any(d.start() <= marker.start() < d.end() for d in dynamic):
            raise ReasoningStructureError(f"第{node['line']}行：[sep]须放在同一条固定话术的引号内，或写明动态消息以[sep]分隔。")
    return replies


def validate_reasoning_structure(body):
    """Root steps are ordered; flat or nested bullets belong to those steps.

    A root bullet may share its step's zero indentation, matching the authored
    format. Further children add two spaces. Nested ordered lists restart at
    one per parent. This checks structure and reply directives, not semantics.
    """
    roots, stack = [], {}
    for line_number, raw in enumerate(body.splitlines(), 1):
        if not raw.strip():
            continue
        if '\t' in raw:
            raise ReasoningStructureError(f'第{line_number}行：层级缩进必须用空格，不能用 Tab。')
        match = NODE.fullmatch(raw.rstrip())
        if not match:
            raise ReasoningStructureError(f'第{line_number}行：推理正文每行必须是有序步骤或“- ”分支，不能写散段政策、标题、表格或代码围栏。')
        indent, number, text = len(match[1]), match['number'], match['text']
        if indent % 2:
            raise ReasoningStructureError(f'第{line_number}行：子层级每次增加2个空格，不能使用奇数缩进。')
        if re.search(r'`|\*\*|__', text) or re.match(r'#{1,6}(?:\s|$)|>|\||~~~', text):
            raise ReasoningStructureError(f'第{line_number}行：推理只使用列表和纯文本，不使用 Markdown 标题、加粗、引用、表格或代码语法。')
        node = {'text': text, 'children': [], 'number': int(number) if number else None, 'line': line_number}
        if number and indent == 0:
            if int(number) != len(roots) + 1:
                raise ReasoningStructureError(f'第{line_number}行：顶层步骤必须从1开始连续编号，不跳号或重复。')
            roots.append(node)
            stack = {0: node}
            continue
        depth = 1 if indent == 0 else indent // 2 + 1
        parent = stack.get(depth - 1)
        if parent is None:
            raise ReasoningStructureError(f'第{line_number}行：分支缺少父步骤或缩进跳级，无法确定所属条件。')
        if number:
            siblings = [c for c in parent['children'] if c['number'] is not None]
            if int(number) != len(siblings) + 1:
                raise ReasoningStructureError(f'第{line_number}行：同一父分支下的有序子步骤必须从1连续编号。')
        parent['children'].append(node)
        stack = {level: value for level, value in stack.items() if level < depth}
        stack[depth] = node
    if not roots:
        raise ReasoningStructureError('推理正文必须有从1开始的有序步骤。')

    def descendants(node):
        for child in node['children']:
            yield child
            yield from descendants(child)

    reply_paths = {}

    def review_messages(node, path=()):
        replies = fixed_replies(node)
        explicit = list(EXPLICIT_MESSAGE.finditer(node['text'])) if not replies else []
        if len(explicit) > 1 and '[sep]' not in node['text']:
            raise ReasoningStructureError(f"第{node['line']}行：连续多条动态消息须在同一条组织话术指令中以[sep]分隔。")
        prefix = replies[0]['prefix'] if replies else node['text'][:explicit[0].start()] if explicit else node['text']
        if CONDITION_START.match(prefix):
            path += (prefix.rstrip(' ：:，,。；;'),)
        if replies or explicit:
            if path in reply_paths:
                previous = reply_paths[path]
                raise ReasoningStructureError(f"第{node['line']}行与第{previous}行属于同一分支却分别写了回复；先删冗余，确需连续消息时合并并用[sep]分隔。")
            reply_paths[path] = node['line']
        for child in node['children']:
            review_messages(child, path)

    for root in roots:
        children = list(descendants(root))
        if not children:
            raise ReasoningStructureError(f"第{root['line']}行：每个顶层步骤必须展开无序分支，不能只给政策加编号。")
        if not any(REPLY_ACTION.search(child['text']) for child in children):
            raise ReasoningStructureError(f"第{root['line']}行：步骤缺少明确的回复、追问或引导指令，政策罗列不能代替客服决策流程。")
        for child in [root, *children]:
            if not child['children'] and child['text'].endswith(('：', ':')):
                raise ReasoningStructureError(f"第{child['line']}行：分支以冒号结束却没有子步骤或回复。")
        review_messages(root)
