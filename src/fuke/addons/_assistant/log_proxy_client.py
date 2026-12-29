from __future__ import annotations

import json
import re
import ssl
import time
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, quote_plus, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .sls_client import _timestamp

MAX_RATE_LIMIT_RETRIES = 2


class LogProxyConfigError(ValueError):
    """Safe configuration error; input values are never reflected."""


class LogProxyApiError(RuntimeError):
    """Safe transport/protocol error without response bodies or credentials."""

    def __init__(self, message: str, *, status_code: int | None = None, error_code: str):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        # Never send the customer's bearer token to a redirect destination.
        return None


def _http_error(status: Any) -> LogProxyApiError:
    status = status if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599 else None
    if status == 401:
        return LogProxyApiError("日志代理身份验证失败，请重新登录福客中心", status_code=status, error_code="UNAUTHORIZED")
    if status == 403:
        return LogProxyApiError("当前福客账号无权查询该店铺日志", status_code=status, error_code="FORBIDDEN")
    if status == 429:
        return LogProxyApiError("日志代理查询已达到限额，请稍后重试或缩小查询范围", status_code=status, error_code="RATE_LIMITED")
    if status is not None and 300 <= status < 400:
        return LogProxyApiError("日志代理重定向已拒绝", status_code=status, error_code="REDIRECT_BLOCKED")
    message = f"日志代理返回HTTP {status}" if status is not None else "日志代理返回无效HTTP状态"
    return LogProxyApiError(message, status_code=status, error_code="HTTP_ERROR")


def _rate_limit_delay(headers: Any, retry_index: int) -> float:
    """Honor a bounded delta-seconds Retry-After; never retain header text."""
    value = headers.get("Retry-After") if headers is not None else None
    if value is None and headers is not None:
        value = headers.get("retry-after")
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value.strip()):
        seconds = int(value.strip())
        if seconds <= 60:
            return float(seconds)
    return float(2 * (retry_index + 1))


class LogProxyClient:
    """SlsClient-compatible trace/search methods, scoped to one shop.

    The proxy authorizes the customer token and checks log ownership before it
    returns data. The CLI can still reject explicit ownership conflicts without
    repeating the proxy's candidate trace lookups.
    """

    def __init__(self, token, shop_id, proxy_url, ca_file=None, timeout=60):
        if not proxy_url:
            raise LogProxyConfigError("请用 --log-proxy 或 FUKE_LOG_PROXY_URL 指定日志代理地址。")
        parsed = urlsplit(proxy_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            raise LogProxyConfigError("请提供日志代理的 HTTPS 地址。")
        self.proxy_url = proxy_url.rstrip("/")
        self._token = token
        self.shop_id = int(shop_id)
        self.timeout_seconds = timeout
        context = ssl.create_default_context()
        if ca_file:
            context.load_verify_locations(cafile=str(Path(ca_file).expanduser()))
        self._opener = build_opener(_NoRedirect(), HTTPSHandler(context=context))

    def __repr__(self) -> str:
        return f"LogProxyClient(shop_id={self.shop_id})"

    def _redact_payload(self, value: Any, depth: int = 0) -> Any:
        if depth > 64:
            raise LogProxyApiError("日志代理响应结构过深", error_code="INVALID_RESPONSE")
        if isinstance(value, str):
            for secret in {self._token, quote(self._token, safe=""), quote_plus(self._token, safe="")}:
                value = value.replace(secret, "[REDACTED]")
            return value
        if isinstance(value, dict):
            return {self._redact_payload(key, depth + 1): self._redact_payload(nested, depth + 1) for key, nested in value.items()}
        if isinstance(value, list):
            return [self._redact_payload(nested, depth + 1) for nested in value]
        return value

    def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        request = Request(self.proxy_url + endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST",
                          headers={"Authorization": "Bearer " + self._token, "Content-Type": "application/json", "Accept": "application/json", "Accept-Encoding": "identity"})
        for retry_index in range(MAX_RATE_LIMIT_RETRIES + 1):
            retry_delay = None
            try:
                with self._opener.open(request, timeout=self.timeout_seconds) as response:
                    # Defense in depth, including custom opener/handler behavior.
                    if response.geturl() != request.full_url:
                        raise LogProxyApiError("日志代理响应地址与请求不一致", error_code="RESPONSE_ORIGIN_MISMATCH")
                    status = response.getcode()
                    if status == 429 and retry_index < MAX_RATE_LIMIT_RETRIES:
                        retry_delay = _rate_limit_delay(response.headers, retry_index)
                    elif not isinstance(status, int) or isinstance(status, bool) or not 200 <= status < 300:
                        raise _http_error(status)
                    else:
                        raw = response.read()
            except HTTPError as exc:
                status = exc.code
                if status == 429 and retry_index < MAX_RATE_LIMIT_RETRIES:
                    retry_delay = _rate_limit_delay(exc.headers, retry_index)
                # Do not read or retain an upstream error body, reason or URL.
                try:
                    exc.close()
                except OSError:
                    pass
                if retry_delay is None:
                    raise _http_error(status) from None
            except (URLError, OSError, ValueError, UnicodeError, HTTPException):
                raise LogProxyApiError("无法完成日志代理HTTPS查询，请检查网络及受信任证书", error_code="NETWORK_ERROR") from None
            if retry_delay is None:
                break
            # Only read-only 429 requests are retried; 401/403 fail immediately.
            time.sleep(retry_delay)
        try:
            result = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            raise LogProxyApiError("日志代理返回无效JSON", error_code="INVALID_RESPONSE") from None
        if not isinstance(result, dict) or result.get("ok") is not True:
            # Server-provided code/message can contain secrets or arbitrary text.
            raise LogProxyApiError("日志代理拒绝了查询，请核对登录身份、店铺及查询范围", error_code="PROXY_REJECTED")
        data = result.get("data")
        if (not isinstance(data, dict) or not isinstance(data.get("logs"), list)
                or any(not isinstance(log, dict) for log in data["logs"])
                or not isinstance(data.get("count"), int) or isinstance(data["count"], bool)
                or data["count"] != len(data["logs"])
                or not isinstance(data.get("complete"), bool) or not isinstance(data.get("truncated"), bool)):
            raise LogProxyApiError("日志代理返回无效日志结构", error_code="INVALID_RESPONSE")
        if "shop_id" in data and str(data["shop_id"]) != str(self.shop_id):
            raise LogProxyApiError("日志代理响应的店铺与请求不一致", error_code="SHOP_MISMATCH")
        if "verified_shop_id" in data and str(data["verified_shop_id"]) != str(self.shop_id):
            raise LogProxyApiError("日志代理核验的店铺与请求不一致", error_code="SHOP_MISMATCH")
        return self._redact_payload(data)

    def _payload(self, start_time: Any, end_time: Any, max_pages: int) -> dict[str, Any]:
        payload = {"shop_id": self.shop_id}
        if max_pages is not None:
            payload["max_pages"] = max_pages
        try:
            if start_time is not None:
                payload["start_time"] = _timestamp(start_time)
            if end_time is not None:
                payload["end_time"] = _timestamp(end_time)
        except ValueError:
            raise LogProxyConfigError("日志代理时间必须为非负Unix秒或带时区的ISO 8601时间") from None
        if "start_time" in payload and "end_time" in payload and payload["start_time"] >= payload["end_time"]:
            raise LogProxyConfigError("日志代理时间窗必须满足 start_time < end_time")
        return payload

    def trace(self, uid: str, start_time: Any = None, end_time: Any = None, *, max_pages: int = 10) -> dict[str, Any]:
        payload = self._payload(start_time, end_time, max_pages)
        payload["uid"] = uid
        result = self._post("/v1/trace", payload)
        if "uid" in result and result["uid"] != uid:
            raise LogProxyApiError("日志代理响应的uid与请求不一致", error_code="UID_MISMATCH")
        return result

    def search_chat(self, keyword: str, start_time: Any, end_time: Any, *, max_pages: int = 10, max_candidates: int | None = None) -> dict[str, Any]:
        if start_time is None or end_time is None:
            raise LogProxyConfigError("聊天原文检索必须提供明确的 start_time 和 end_time")
        payload = self._payload(start_time, end_time, max_pages)
        payload["keyword"] = keyword
        if max_candidates is not None:
            payload["max_candidates"] = max_candidates
        return self._post("/v1/search", payload)
