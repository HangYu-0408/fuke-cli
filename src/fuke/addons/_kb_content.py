"""Transform one knowledge condition without dropping untouched siblings or V2 tags."""
from __future__ import annotations

from copy import deepcopy
import html
import re

from ..knowledge.qa_mapping import _content_array, is_agent_knowledge


CONDITION_FIELDS = (
    "csr_relation_type", "csr_type", "csr_ids", "merchant_relation_type", "relation_ids",
    "relation_sku_ids", "exclude_merchant_relation_type", "exclude_relation_ids",
    "exclude_relation_sku_ids", "auto_send_type", "sub_order_type_list", "order_relation_type_list",
    "timeliness_type", "step_order_status", "timeliness_id", "goods_title_relation_type",
    "goods_title_keywords", "csr_group_invalid_ids", "csr_group_invalid_names",
)
REASONING = '<span contenteditable="false" data-reasoning="true" data-tag-type="reasoning" style="color:#722ed1">推理</span>'
TODO = '<span contenteditable="false" data-tag="true" data-tag-type="todo" plan_id="default_todo" style="color:#165dff">{待办@默认}</span>'


def keyword_pattern(title):
    """The editor joins required words with '+' and alternative groups with ';'."""
    groups = []
    for group in title.split(";"):
        words = [re.sub(r"([.*+?^$\{\}()|\[\]\\])", r"\\\1", word) for word in group.split("+") if word]
        if words:
            groups.append("^" + "".join(f"(?=.*{word})" for word in words) + ".*$")
    return "|".join(groups)


def base_condition():
    """A shop-wide condition. Custom orders, products and time windows can override any field."""
    return dict(csr_relation_type=1, csr_type=1, csr_ids=[], merchant_relation_type=0,
                relation_ids=[], relation_sku_ids=[], exclude_merchant_relation_type=0,
                exclude_relation_ids=[], exclude_relation_sku_ids=[], auto_send_type=[1, 2, 3],
                sub_order_type_list=[], order_relation_type_list=[1, 2, 3, 4],
                csr_group_invalid_ids=[], csr_group_invalid_names=[], timeliness_type=0,
                step_order_status=1, timeliness_id=None, goods_title_relation_type=0,
                goods_title_keywords=[])


def condition_fields(row):
    return {k: deepcopy(row[k]) for k in CONDITION_FIELDS if k in row}


def same_condition(a, b):
    def normalized(row):
        result = {**base_condition(), **condition_fields(row)}
        if result["csr_relation_type"] == 1 and not result["csr_ids"]:
            result["csr_type"] = 0
        for key, value in base_condition().items():
            if key.startswith("csr_group_invalid_"):
                result.pop(key, None)
            elif isinstance(value, list):
                result[key] = sorted(result[key] or [], key=str)
            elif value in (0, None):
                result[key] = result[key] or 0
        return result
    return normalized(a) == normalized(b)


def content_rows(scene, condition, version):
    return _content_array(scene, condition, version)[0]


def agent_identity(row):
    tags = row.get("tag_meta") or []
    for tag in ([tags] if isinstance(tags, dict) else tags):
        if isinstance(tag, dict) and tag.get("agent_id"):
            return str(tag["agent_id"])
    match = re.search(r'''data-agent-id=["']([^"']+)''', row.get("web_content") or "")
    return html.unescape(match.group(1)) if match else None


def equivalent(left, right):
    """Compare material content, independent of service-generated ids and editor styling."""
    return (left.get("content") == right.get("content")
            and left.get("enabled", True) == right.get("enabled", True)
            and is_agent_knowledge(left) == is_agent_knowledge(right)
            and agent_identity(left) == agent_identity(right)
            and (is_agent_knowledge(left) or str(left.get("knowledge_type", 1)) == str(right.get("knowledge_type", 1)))
            and all((left.get(key) or []) == (right.get(key) or []) for key in
                    ("images", "fallback_types", "biz_qa_template"))
            and (left.get("fallback_content") or "") == (right.get("fallback_content") or "")
            and (left.get("todo_plan_id") or "") == (right.get("todo_plan_id") or "")
            and all(left.get(key) == right.get(key) for key in ("auto_send_types", "content_mode")
                    if key in left and key in right))


def plain_payload(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("请提供知识正文或完整 payload")
    text = re.sub(r"\{待办\}", "{待办@默认}", text.replace("\r\n", "\n"))
    web = "<br>".join("&nbsp;" * (len(s)-len(s.lstrip(" "))) + html.escape(s.lstrip(" "), quote=False)
                       for s in text.split("\n"))
    tags = []
    if "{推理}" in text:
        web = web.replace("{推理}", REASONING)
        tags.append({"type": "reasoning", "name": "推理"})
    todo = "{待办@默认}" in text
    if todo:
        web = web.replace("{待办@默认}", TODO)
        tags.append({"type": "todo", "name": "默认"})
    return dict(content=text, web_content=web, tag_meta=tags, knowledge_type=2 if "{推理}" in text else 1,
                todo_plan_id="default_todo" if todo else "", todo_plan_name="默认" if todo else "",
                todo_tag_type=2 if todo else 0)


def bind_agent(text, ident, name):
    if not ident or not name:
        raise ValueError("关联智能体需要 agent_id 和 agent_name")
    label = "{自定义Agent}@" + str(name)
    prefix = text.split("{自定义Agent}@", 1)[0]
    if not prefix.strip():
        raise ValueError("请提供要关联的问法")
    title = html.escape(str(name), quote=True)
    markup = (f'<span contenteditable="false" data-agent="true" data-tag-type="custom_agent" '
              f'data-variable-name="{title}" data-agent-id="{html.escape(str(ident), quote=True)}" '
              f'data-agent-name="{title}">{html.escape(label, quote=False)}</span>')
    result = plain_payload(prefix)
    result.update(content=prefix + label, web_content=result["web_content"] + markup, knowledge_type=3)
    # The editor sends the rich-text tag. The service derives tag_meta on the next read.
    return result


def clean_text(value):
    """Retain indentation and hierarchy, trim trailing whitespace and excess blank lines."""
    text = "\n".join(s.rstrip() for s in value.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip("\n")


def replace_text(row, old, new):
    """Literal replacement in visible text only. Never substitute substrings in attributes."""
    if not old:
        raise ValueError("查找内容不能为空")
    text = row["content"]
    web = row.get("web_content")
    changed = text.replace(old, new)
    if changed == text:
        return {}
    if not web:
        return plain_payload(changed) if not is_agent_knowledge(row) else _agent_text_error()
    parts = re.split(r'(<[^>]*>)', web)
    hits = 0
    for idx in range(0, len(parts), 2):
        decoded = html.unescape(parts[idx])
        if old in decoded:
            hits += decoded.count(old)
            parts[idx] = html.escape(decoded.replace(old, new), quote=False).replace("\n", "<br>")
    if hits != text.count(old) or (is_agent_knowledge(row) and old in text.split("{自定义Agent}@", 1)[-1]):
        raise ValueError("替换涉及富文本标签或跨标签文字，请提供修改后的 content 和 web_content")
    return {"content": changed, "web_content": "".join(parts)}


def _agent_text_error():
    raise ValueError("当前 Agent 条目缺少富文本，请同时提供 agent_id 和 agent_name 重建关联")


def transform(row, op):
    action = op["action"]
    patch = deepcopy(op.get("payload") or {})
    if not isinstance(patch, dict):
        raise ValueError("payload 需要是 JSON 对象")
    for key in ("id", "shop_id", "condition_id", "kb_qa_id", "kb_qa_condition_id"):
        patch.pop(key, None)
    if action == "toggle" and op.get("enabled") is None:
        raise ValueError("开关操作需要指定 --enabled true 或 false")
    if op.get("enabled") is not None:
        if not isinstance(op["enabled"], bool):
            raise ValueError("enabled 应为布尔值")
        patch["enabled"] = op["enabled"]
    if action == "add":
        row = dict(biz_qa_template=[], fallback_types=[], images=[], fallback_content="",
                   content_mode=1, auto_send_types=[1, 2, 3])
    if action == "toggle":
        return {**row, **patch}
    text = op.get("content", patch.get("content"))
    if action == "bind-agent" or op.get("agent_id"):
        if text is None:
            heading = re.match(r"\s*(【[^】]+】)", row.get("content") or "")
            if not heading:
                raise ValueError("知识没有【问法】前缀，请用 --content 明确提供")
            text = heading.group(1)
        return {**row, **patch, **bind_agent(text, op.get("agent_id"), op.get("agent_name"))}
    if action == "clean":
        text = clean_text(row.get("content") or "")
        if text == row.get("content"):
            return {**row, **patch}
        if is_agent_knowledge(row) or any(t.get("type") not in ("todo", "reasoning")
                                         for t in (row.get("tag_meta") or []) if isinstance(t, dict)):
            raise ValueError("此条含特殊标签，清洗请提供完整富文本，原条目未修改")
    if op.get("find") is not None:
        if "replace_with" not in op:
            raise ValueError("请指定 --replace-with，空字符串表示移除匹配文字")
        patch = {**replace_text(row, op["find"], op["replace_with"]), **patch}
    elif text is not None:
        if "web_content" not in patch:
            if "{自定义Agent}" in text:
                return _agent_text_error()
            patch = {**plain_payload(text), **{k: v for k, v in patch.items() if k != "content"}}
        else:
            patch["content"] = text
    elif action == "edit" and not patch:
        raise ValueError("请提供 --content、--payload 或 --find 与 --replace-with")
    if action == "add" and not patch.get("content"):
        raise ValueError("新知识需要 content 或 payload.content")
    return {**row, **patch}
