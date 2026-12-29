"""Read-only SLS log searches using the standard library.

The wire protocol follows Alibaba Cloud's official Python SDK AuthV1 and
GetLogs (API 0.6.0), not the newer POST GetLogsV2 API. Protocol references:
https://github.com/aliyun/aliyun-log-python-sdk/blob/master/aliyun/log/auth.py
https://github.com/aliyun/aliyun-log-python-sdk/blob/master/aliyun/log/util.py
https://help.aliyun.com/en/sls/developer-reference/api-sls-2020-12-30-getlogs

``Complete`` describes one SLS query execution. A full page still requires a
subsequent page before this client can report that the search is complete.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import json
import math
import os
import re
import time
import sys
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import formatdate
from pathlib import Path
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, quote_plus, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_PUBLIC_CONFIG_FIELDS = {
    "endpoint", "project", "logstore", "environment", "content_field",
    "default_lookback_minutes", "page_size", "timeout_seconds",
    "incomplete_retries", "retry_delay_seconds",
}


class SlsConfigError(ValueError):
    """Invalid or missing configuration; messages never contain input values."""


class SlsApiError(RuntimeError):
    """Safe request failure without server bodies, URLs or request headers."""

    def __init__(
        self, message: str, *, status_code: int | None = None,
        error_code: str | None = None, query_request_id: str | None = None,
        error_message: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.query_request_id = query_request_id
        self.error_message = error_message


def _integer(value: Any, name: str, minimum: int) -> int:
    try:
        if isinstance(value, bool) or not re.fullmatch(r"\d+", str(value)):
            raise ValueError
        result = int(value)
        if result < minimum:
            raise ValueError
        return result
    except (ValueError, TypeError, OverflowError):
        raise SlsConfigError(f"SLS配置 {name} 不能小于 {minimum}") from None


def _number(value: Any, name: str, minimum: float) -> float:
    try:
        if isinstance(value, bool):
            raise ValueError
        result = float(value)
        if not math.isfinite(result) or result < minimum:
            raise ValueError
        return result
    except (ValueError, TypeError, OverflowError):
        raise SlsConfigError(f"SLS配置 {name} 超出有效范围") from None


@dataclass(frozen=True, slots=True, repr=False)
class SlsConfig:
    endpoint: str
    project: str
    logstore: str
    environment: str = "unspecified"
    content_field: str = "content"
    default_lookback_minutes: int = 60
    page_size: int = 100
    access_key_id: str = field(default="", repr=False)
    access_key_secret: str = field(default="", repr=False)
    security_token: str = field(default="", repr=False)
    timeout_seconds: float = 30.0
    incomplete_retries: int = 2
    retry_delay_seconds: float = 0.5

    def __post_init__(self) -> None:
        missing = [name for name in ("endpoint", "project", "logstore")
                   if not isinstance(getattr(self, name), str) or not getattr(self, name).strip()]
        if not isinstance(self.access_key_id, str) or not self.access_key_id.strip():
            missing.append("ALIBABA_CLOUD_ACCESS_KEY_ID")
        if not isinstance(self.access_key_secret, str) or not self.access_key_secret.strip():
            missing.append("ALIBABA_CLOUD_ACCESS_KEY_SECRET")
        if missing:
            raise SlsConfigError("SLS配置缺失: " + ", ".join(missing))
        endpoint = self.endpoint.strip()
        try:
            parsed = urlsplit(endpoint if "://" in endpoint else "https://" + endpoint)
            if (parsed.scheme != "https" or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment
                    or parsed.path not in ("", "/") or parsed.port not in (None, 443)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", parsed.hostname)):
                raise ValueError
        except ValueError:
            raise SlsConfigError("SLS endpoint 必须是无路径、无账号信息的HTTPS主机名") from None
        object.__setattr__(self, "endpoint", "https://" + parsed.hostname.lower())
        for name in ("project", "logstore"):
            value = getattr(self, name).strip()
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value):
                raise SlsConfigError(f"SLS配置 {name} 格式无效")
            object.__setattr__(self, name, value)
        if not isinstance(self.environment, str) or any(c in self.environment for c in "\r\n"):
            raise SlsConfigError("SLS配置 environment 格式无效")
        if not isinstance(self.content_field, str):
            raise SlsConfigError("SLS配置 content_field 必须为简单索引字段名或空字符串")
        if self.content_field and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_:]{0,127}", self.content_field):
            raise SlsConfigError("SLS配置 content_field 必须为简单索引字段名或空字符串")
        for name in ("access_key_id", "access_key_secret", "security_token"):
            value = getattr(self, name)
            if not isinstance(value, str) or any(c in value for c in "\r\n"):
                raise SlsConfigError("SLS凭据格式无效")
            object.__setattr__(self, name, value.strip())
        for name, minimum in (
            ("default_lookback_minutes", 1),
            ("page_size", 1), ("incomplete_retries", 0),
        ):
            object.__setattr__(self, name, _integer(getattr(self, name), name, minimum))
        object.__setattr__(self, "timeout_seconds", _number(self.timeout_seconds, "timeout_seconds", 0))
        object.__setattr__(self, "retry_delay_seconds", _number(self.retry_delay_seconds, "retry_delay_seconds", 0))

    def redact(self, value: str) -> str:
        for secret in sorted((self.access_key_id, self.access_key_secret, self.security_token), key=len, reverse=True):
            if secret:
                for spelling in {secret, quote(secret, safe=""), quote_plus(secret, safe="")}:
                    value = value.replace(spelling, "[REDACTED]")
        return value

    def public_dict(self) -> dict[str, Any]:
        return {
            name: self.redact(value) if isinstance(value := getattr(self, name), str) else value
            for name in sorted(_PUBLIC_CONFIG_FIELDS)
        }

    def __repr__(self) -> str:
        return "SlsConfig(" + ", ".join(f"{key}={value!r}" for key, value in self.public_dict().items()) + ")"

    @classmethod
    def from_environ(
        cls, environ: Mapping[str, str] | None = None, *, config_path: str | Path | None = None,
    ) -> SlsConfig:
        """Environment overrides optional non-secret JSON. Credentials are env-only.

        JSON path: ``config_path``, ``FUKE_SLS_CONFIG_FILE``, or
        ``FUKE_SLS_CONFIG``. JSON uses the lower-case dataclass field names.
        Without an explicit path, the current process may reuse the local
        non-secret profile under the user's application-data directory.
        """
        env = os.environ if environ is None else environ
        values: dict[str, Any] = {}
        path = config_path or env.get("FUKE_SLS_CONFIG_FILE") or env.get("FUKE_SLS_CONFIG")
        if not path and environ is None:
            if sys.platform == 'win32':
                base = Path(env.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
                default_path = base / 'Fuke' / 'Sls' / 'config.json'
            elif sys.platform == 'darwin':
                default_path = Path.home() / 'Library' / 'Application Support' / 'Fuke' / 'Sls' / 'config.json'
            else:
                default_path = Path(env.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'fuke' / 'sls.json'
            if default_path.is_file():
                path = default_path
        if path:
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError, TypeError):
                raise SlsConfigError("无法读取SLS无密钥JSON配置文件") from None
            if not isinstance(data, dict) or any(key not in _PUBLIC_CONFIG_FIELDS for key in data):
                raise SlsConfigError("SLS JSON配置只允许非密钥配置字段；凭据必须通过环境变量提供")
            values.update(data)
        for name in _PUBLIC_CONFIG_FIELDS:
            key = "FUKE_SLS_" + name.upper()
            if key in env:
                values[name] = env[key]
        for name in ("endpoint", "project", "logstore"):
            values.setdefault(name, "")
        for name, aliases in (
            ("access_key_id", ("ALIBABA_CLOUD_ACCESS_KEY_ID", "FUKE_SLS_ACCESS_KEY_ID")),
            ("access_key_secret", ("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "FUKE_SLS_ACCESS_KEY_SECRET")),
            ("security_token", ("ALIBABA_CLOUD_SECURITY_TOKEN", "FUKE_SLS_SECURITY_TOKEN", "FUKE_SLS_STS_TOKEN")),
        ):
            values[name] = next((env[key] for key in aliases if env.get(key)), "")
        return cls(**values)


def _canonical_string(method: str, resource: str, params: Mapping[str, Any], headers: Mapping[str, str]) -> str:
    """AuthV1 signs raw parameter values; URL encoding happens only on the wire."""
    lower = {key.lower(): str(value) for key, value in headers.items()}
    extra = "".join(
        f"{key}:{lower[key]}\n" for key in sorted(lower)
        if key.startswith("x-acs-") or (key.startswith("x-log-") and not key.startswith("x-log-meta-"))
    )
    canonical_resource = resource
    if params:
        canonical_resource += "?" + "&".join(f"{key}={params[key]}" for key in sorted(params))
    return "\n".join((method, lower.get("content-md5", ""), lower.get("content-type", ""), lower["date"])) + "\n" + extra + canonical_resource


def _timestamp(value: Any) -> int:
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError
        if isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError
            result = int(value.timestamp())
        elif isinstance(value, (int, float)):
            result = int(value)
        elif isinstance(value, str) and re.fullmatch(r"\d+", value):
            result = int(value)
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError
            result = int(parsed.timestamp())
        else:
            raise ValueError
        if result < 0 or result > 2**63 - 1:
            raise ValueError
        return result
    except (ValueError, TypeError, OverflowError, OSError):
        raise ValueError("SLS时间必须为非负Unix秒或带时区的ISO 8601时间") from None


def _search_term(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(f"SLS {name} 必须是非空单行文本")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _has_analytic_pipe(query: str) -> bool:
    quote = ""
    escaped = False
    for char in query:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "|":
            return True
    return False


def _literal_fragment_end(text: str, start: int) -> int | None:
    """Find a balanced dict/list repr without evaluating its content."""
    stack: list[str] = []
    quote = ""
    escaped = False
    pairs = {"}": "{", "]": "[", ")": "("}
    for index in range(start, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif quote:
            if char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char in "{[(":
            stack.append(char)
        elif char in "}])":
            if not stack or stack.pop() != pairs[char]:
                return None
            if not stack:
                return index + 1
    return None


def extract_uids(value: Any) -> list[str]:
    """Extract explicit uid fields from JSON or Python repr content/message.

    Other identifiers (request_id, x-log-requestid, user_id, etc.) are never
    interpreted as a business uid. Plain occurrences of the searched string
    are insufficient evidence. Python dict/list
    repr fragments use only ``ast.literal_eval``.
    """
    found: set[str] = set()
    decoder = json.JSONDecoder()

    def visit(item: Any, depth: int = 0) -> None:
        if depth > 16:
            return
        if isinstance(item, Mapping):
            for key, nested in item.items():
                if str(key).lower() == "uid" and isinstance(nested, (str, int)) and not isinstance(nested, bool):
                    text = str(nested)
                    if text:
                        found.add(text)
                visit(nested, depth + 1)
        elif isinstance(item, (list, tuple)):
            for nested in item:
                visit(nested, depth + 1)
        elif isinstance(item, str):
            text = item.strip()
            if not text:
                return
            try:
                decoded = json.loads(text)
            except (ValueError, RecursionError):
                # Application log messages may have a prefix before JSON.
                cursor = 0
                while cursor < len(text):
                    positions = [pos for token in ("{", "[") if (pos := text.find(token, cursor)) >= 0]
                    if not positions:
                        break
                    start = min(positions)
                    try:
                        decoded, end = decoder.raw_decode(text, start)
                    except (ValueError, RecursionError):
                        # Fuke log content also contains a timestamp/INFO
                        # prefix followed by Python dict repr (single quotes).
                        # Isolate one balanced literal, including trailing log
                        # text, rather than evaluating arbitrary expressions.
                        literal_end = _literal_fragment_end(text, start)
                        if literal_end is None:
                            cursor = start + 1
                            continue
                        try:
                            decoded = ast.literal_eval(text[start:literal_end])
                        except (ValueError, SyntaxError, RecursionError, TypeError, MemoryError):
                            cursor = start + 1
                        else:
                            visit(decoded, depth + 1)
                            cursor = literal_end
                    else:
                        visit(decoded, depth + 1)
                        cursor = end
            else:
                if decoded != item:
                    visit(decoded, depth + 1)

    visit(value)
    return sorted(found)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        # Do not forward an Authorization/security-token header to another host.
        return None


class SlsClient:
    def __init__(self, config: SlsConfig):
        self.config = config
        self._opener = build_opener(_NoRedirect())

    def _safe_identifier(self, value: Any) -> str | None:
        text = str(value) if value is not None else ""
        safe = self.config.redact(text)
        if safe != text or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", safe):
            return None
        return safe

    def _term_query(self, value: str, name: str) -> str:
        term = _search_term(value, name)
        field_name = self.config.content_field
        return f"{field_name}: {term}" if field_name else term

    def _build_request(self, query: str, start: int, end: int, offset: int) -> Request:
        config = self.config
        host = urlsplit(config.endpoint).hostname or ""
        if not host.startswith(config.project + "."):
            host = config.project + "." + host
        resource = "/logstores/" + config.logstore
        # The official SDK enables accurate/global second-order searches by
        # default; keep that ordering when walking offset-based result pages.
        params = {"type": "log", "from": str(start), "to": str(end), "topic": "", "accurate": "true",
                  "query": query, "line": str(config.page_size), "offset": str(offset), "reverse": "false"}
        headers = {"Host": host, "Accept": "application/json", "Accept-Encoding": "identity",
                   "Content-Length": "0", "x-log-bodyrawsize": "0", "x-log-apiversion": "0.6.0",
                   "x-log-signaturemethod": "hmac-sha1", "Date": formatdate(usegmt=True)}
        if config.security_token:
            headers["x-acs-security-token"] = config.security_token
        signature = base64.b64encode(hmac.new(
            config.access_key_secret.encode("utf-8"),
            _canonical_string("GET", resource, params, headers).encode("utf-8"), hashlib.sha1,
        ).digest()).decode("ascii")
        headers["Authorization"] = "LOG " + config.access_key_id + ":" + signature
        # AuthV1 adds x-log-date *after* computing the signature.
        headers["x-log-date"] = headers["Date"]
        return Request("https://" + host + resource + "?" + urlencode(params), method="GET", headers=headers)

    def _request_page(self, query: str, start: int, end: int, offset: int) -> dict[str, Any]:
        request = self._build_request(query, start, end, offset)
        try:
            with self._opener.open(request, timeout=self.config.timeout_seconds) as response:
                headers = {key.lower(): value for key, value in response.headers.items()}
                raw = response.read()
        except HTTPError as exc:
            code = None
            error_message = None
            try:
                payload = json.loads(exc.read(65536).decode("utf-8"))
                if isinstance(payload, dict):
                    code = self._safe_identifier(payload.get("errorCode"))
                    if isinstance(payload.get("errorMessage"), str):
                        safe = self.config.redact(payload["errorMessage"])
                        error_message = " ".join(safe.split())[:300]
            except (ValueError, OSError, UnicodeError):
                pass
            request_id = self._safe_identifier(exc.headers.get("x-log-requestid") if exc.headers else None)
            message = f"SLS查询HTTP {exc.code}" + (f" ({code})" if code else "")
            raise SlsApiError(message, status_code=exc.code, error_code=code,
                              query_request_id=request_id, error_message=error_message) from None
        except (URLError, OSError, ValueError, UnicodeError):
            # Exceptions can include URLs, signed headers or credentials. Do not
            # chain them or reflect their messages into user-visible output.
            raise SlsApiError("无法完成SLS HTTPS查询，请检查网络、endpoint及凭据配置") from None
        try:
            logs = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            raise SlsApiError("SLS查询返回了无效JSON") from None
        if not isinstance(logs, list) or any(not isinstance(row, dict) for row in logs):
            raise SlsApiError("SLS GetLogs响应应为日志对象数组")
        progress = str(headers.get("x-log-progress", ""))
        if progress not in ("Complete", "Incomplete"):
            raise SlsApiError("SLS查询缺少有效x-log-progress，无法确认完整性")
        if len(logs) > self.config.page_size:
            raise SlsApiError("SLS单页条数超出配置上限，无法安全分页")
        return {"logs": logs, "progress": progress,
                "query_request_id": self._safe_identifier(headers.get("x-log-requestid"))}

    def query_logs(
        self, query: str, start_time: Any, end_time: Any, *, max_pages: int | None = None,
    ) -> dict[str, Any]:
        """Search an explicit [start, end) window with bounded offset paging.

        Only search statements are accepted. SQL ignores ``line``/``offset``
        and would require a separate, explicitly bounded pagination strategy.
        ``attempts`` counts HTTP calls, including same-page Incomplete retries.
        """
        if not isinstance(query, str) or not query.strip():
            raise ValueError("请提供 SLS 检索语句。")
        if _has_analytic_pipe(query):
            raise ValueError("此SLS入口只支持检索语句；不支持含SQL分析管道的查询")
        start, end = _timestamp(start_time), _timestamp(end_time)
        if start >= end:
            raise ValueError("SLS查询时间窗必须满足 start_time < end_time")
        limit = None if max_pages is None else _integer(max_pages, "max_pages", 1)
        logs: list[dict[str, Any]] = []
        ids: list[str] = []
        details: list[dict[str, Any]] = []
        attempts = 0
        pages = 0
        complete = False
        reason = "max_pages_reached"
        progress = "Incomplete"
        offset = 0
        while limit is None or pages < limit:
            pages += 1
            for retry in range(self.config.incomplete_retries + 1):
                try:
                    response = self._request_page(query, start, end, offset)
                except SlsApiError as exc:
                    if not logs:
                        raise
                    reason = str(exc)
                    progress = "Incomplete"
                    response = {"logs": []}
                    break
                attempts += 1
                progress = response["progress"]
                request_id = response.get("query_request_id")
                if request_id and request_id not in ids:
                    ids.append(request_id)
                details.append({"offset": offset, "attempt": retry + 1, "progress": progress,
                                "count": len(response["logs"]), "query_request_id": request_id})
                if progress == "Complete":
                    break
                if retry < self.config.incomplete_retries:
                    time.sleep(self.config.retry_delay_seconds)
            # An Incomplete retry replaces the prior result for this offset.
            logs.extend(response["logs"])
            if progress != "Complete":
                if reason == "max_pages_reached":
                    reason = "incomplete_retries_exhausted"
                break
            if len(response["logs"]) < self.config.page_size:
                complete = True
                reason = None
                break
            offset += len(response["logs"])
        status = "complete" if complete else ("incomplete" if progress != "Complete" else "truncated")
        return {"status": status, "logs": logs, "count": len(logs), "complete": complete,
                "truncated": not complete, "truncation_reason": reason, "progress": progress,
                "query": query, "window": {"start_time": start, "end_time": end, "interval": "[start,end)"},
                "query_request_ids": ids, "attempts": attempts, "attempt_details": details,
                "pages": pages, "max_pages": limit, "environment": self.config.environment,
                "project": self.config.project, "logstore": self.config.logstore}

    def trace(
        self, uid: str, start_time: Any = None, end_time: Any = None, *, max_pages: int | None = None,
    ) -> dict[str, Any]:
        """Search configured content index, then require an exact explicit uid.

        An empty ``content_field`` explicitly selects full-text phrase search.
        The application uid itself need not be a separate SLS key-value index.
        """
        query = self._term_query(uid, "uid")
        end = _timestamp(end_time) if end_time is not None else int(time.time())
        start = _timestamp(start_time) if start_time is not None else max(0, end - self.config.default_lookback_minutes * 60)
        result = self.query_logs(query, start, end, max_pages=max_pages)
        candidates = result["logs"]
        matched = [log for log in candidates if uid in extract_uids(log)]
        return {**result, "uid": uid, "logs": matched, "count": len(matched),
                "candidate_count": len(candidates), "filtered_out_count": len(candidates) - len(matched),
                "uid_match": "exact_explicit_uid"}

    def search_chat(
        self, keyword: str, start_time: Any, end_time: Any, *, max_pages: int | None = None,
    ) -> dict[str, Any]:
        """Search chat text only in a caller-supplied explicit time window."""
        if start_time is None or end_time is None:
            raise ValueError("聊天原文检索必须提供明确的 start_time 和 end_time")
        result = self.query_logs(self._term_query(keyword, "聊天关键词"), start_time, end_time, max_pages=max_pages)
        uids = sorted({uid for log in result["logs"] for uid in extract_uids(log)})
        return {**result, "keyword": keyword, "candidate_uids": uids}
