"""Shared errors and platform names for the self-contained export runtime."""
from __future__ import annotations
import unicodedata

PLATFORM_ALIASES = {
    'taobao': 'taobao', '淘宝': 'taobao', '天猫': 'taobao', '淘宝/天猫': 'taobao',
    'dd': 'dd', '抖音': 'dd', '抖店': 'dd',
    'pdd': 'pdd', '拼多多': 'pdd',
    'jd': 'jd', '京东': 'jd',
}

class ExportError(Exception):
    """An actionable error whose text is safe to show without credentials."""

def normalize_name(value: str) -> str:
    return unicodedata.normalize('NFKC', str(value)).strip().casefold()

def normalize_platform(value: str) -> str:
    normalized = normalize_name(value)
    return PLATFORM_ALIASES.get(normalized, normalized)


def without_secrets(value):
    """Strip credential fields recursively from stored business data."""
    if isinstance(value, list):
        return [without_secrets(v) for v in value]
    if isinstance(value, dict):
        return {k: without_secrets(v) for k, v in value.items()
                if str(k).casefold().replace("-", "").replace("_", "") not in
                {"password", "token", "xtoken", "accesstoken", "refreshtoken", "credentials",
                 "cookie", "cookies", "authorization", "secret", "apikey", "clientsecret"}}
    return value
