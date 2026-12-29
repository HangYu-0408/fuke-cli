from __future__ import annotations

import re

TABLE_REFERENCE_RE = re.compile(r"##([^#\r\n]+)##")
PLACEHOLDER_RE = re.compile(
    r"\[(?:link|image|video|enter|sep)\]|\{\{[^{}\r\n]+\}\}|\{[^{}\r\n]+\}"
)


def extract_table_references(prompt: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in TABLE_REFERENCE_RE.findall(prompt):
        name = raw.strip()
        if name and name not in seen:
            seen.add(name)
            result.append(name)
    return result


def extract_placeholders(prompt: str) -> list[str]:
    return PLACEHOLDER_RE.findall(prompt)
