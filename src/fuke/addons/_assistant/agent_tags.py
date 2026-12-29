"""Verify the actual Agent ID in structured tags and editor HTML."""
from html.parser import HTMLParser


class _AgentIds(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        self.ids.update(value for field, value in attrs if field == "data-agent-id" and value)


def _tags(item):
    tags = item.get("tag_meta") or []
    if isinstance(tags, dict):
        tags = [tags]
    return [tag for tag in tags if isinstance(tag, dict) and tag.get("type") == "custom_agent"]


def invalid_tags(item):
    return any(str(tag.get("invalid") or "").lower() not in ("", "0", "false") for tag in _tags(item))


def binding_evidence(item, key, name=None):
    """Return evidence only when at least one ID is present and all available IDs agree."""
    if not key or invalid_tags(item):
        return None
    tags = _tags(item)
    if name and any(t.get("agent_name") not in (None, "", name) for t in tags):
        return None
    ids = {str(t["agent_id"]) for t in tags if t.get("agent_id") not in (None, "")}
    rich = _AgentIds()
    rich.feed(item.get("web_content") or "")
    rich.close()
    if (ids | rich.ids) != {key}:
        return None
    return {"tag_verified": key in ids, "web_tag_verified": key in rich.ids}
