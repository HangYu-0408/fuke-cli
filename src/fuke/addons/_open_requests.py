"""Routes, request building and output masking from the standalone executor."""
from copy import copy
import datetime as dt
from http.client import HTTPException
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .. import accounts
from ._open_fields import is_openapi, require_openapi

BASE = "/api/open-platform/v1"
ACCESS = "/user/account-summary"
ROUTES = {
    "access": ("GET", ACCESS),
    "list": ("GET", "/connections"),
    "detail": ("GET", "/connections/{id}"),
    "references": ("GET", "/connections/{id}/references"),
    "methods": ("GET", "/methods:selectable"),
    "openapi-test": ("POST", "/connections/openapi:test"),
    "openapi-create": ("POST", "/connections/openapi"),
    "openapi-update": ("PUT", "/connections/openapi/{id}"),
    "delete": ("DELETE", "/connections/{id}"),
    "logs": ("GET", "/invocations"),
    "log": ("GET", "/invocations/{id}"),
}
SAVED = {"openapi-create", "openapi-update", "delete"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_SECRET_NAMES = {
    "token", "xtoken", "accesstoken", "refreshtoken", "authorization", "cookie",
    "password", "xapikey", "apikey", "secret", "clientsecret", "appsecret", "signature",
    "mcpsessionid",
}
_SAFE_HEADERS = {"accept", "content-type", "x-request-id"}


def _secret(key):
    return str(key).casefold().replace("-", "").replace("_", "") in _SECRET_NAMES


def public_headers(headers):
    if isinstance(headers, str):
        try:
            headers = json.loads(headers)
        except ValueError:
            return "***"
    if isinstance(headers, dict):
        return {k: clean(v) if k.lower() in _SAFE_HEADERS else "***" for k, v in headers.items()}
    if not isinstance(headers, list):
        return "***"
    result = []
    for item in headers:
        if not isinstance(item, dict):
            result.append("***")
            continue
        row = dict(item)
        if "value" in row and (row.get("sensitive") or str(row.get("key")).lower() not in _SAFE_HEADERS):
            row["value"] = "***"
        result.append(clean(row))
    return result


def clean(obj):
    """Mask the display/file copy only. Keep field names and business types."""
    if isinstance(obj, list):
        return [clean(v) for v in obj]
    if isinstance(obj, str):
        if obj.lstrip().startswith(("{", "[")):
            try:
                raw = json.loads(obj)
            except ValueError:
                pass
            else:
                filtered = clean(raw)
                if filtered != raw:
                    return json.dumps(filtered, ensure_ascii=False)
        obj = re.sub(r"(?i)([?&](?:key|[\w-]*(?:token|secret|signature|api[_-]?key|password|authorization|cookie))=)[^&#\s]+",
                     r"\1***", obj)
        obj = re.sub(r"(?i)(https?://)[^/?#\s@]+@", r"\1***@", obj)
        obj = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer ***", obj)
        return re.sub(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", "***", obj)
    if not isinstance(obj, dict):
        return obj
    result = {}
    for key, value in obj.items():
        if _secret(key) or (key == "value" and (_secret(obj.get("name")) or obj.get("sensitive"))):
            result[key] = "***"
        elif key.lower().replace("-", "_") in {"headers", "request_headers", "response_headers"}:
            result[key] = public_headers(value)
        else:
            result[key] = clean(value)
    return result


def resolve_headers(data, preview):
    headers = data.get("headers")
    if not isinstance(headers, list):
        return
    for item in headers:
        if not isinstance(item, dict) or "value_env" not in item:
            continue
        var = item.pop("value_env")
        if preview:
            item["value"] = "***"
        elif not isinstance(var, str) or not os.getenv(var):
            raise ValueError("未找到商家请求头指定的环境变量，请检查 value_env。")
        else:
            item["value"] = os.environ[var]


def query(op, args):
    params = {}
    if op in ("list", "logs"):
        params["product"] = 1
    if op in ("list", "references", "logs"):
        params.update(page=1, page_size=20)
    if op == "logs":
        tz = dt.timezone(dt.timedelta(hours=8))
        end = dt.datetime.combine(dt.datetime.now(tz).date() + dt.timedelta(days=1), dt.time(), tz)
        params.update(start_time=(end-dt.timedelta(days=args.days)).isoformat(), end_time=end.isoformat())
    custom = {}
    for item in args.query:
        k, sep, v = item.partition("=")
        if not k or not sep:
            raise ValueError("查询条件使用 -q 字段名=值")
        custom.setdefault(k, []).append(v)
    if op == "list":
        for key in ("mode", "modes"):
            for value in custom.pop(key, []):
                if value not in ("", "2", "openapi", "OpenAPI"):
                    raise ValueError("连接列表仅支持 OpenAPI，筛选参数为 modes=2。")
        params["modes"] = 2
    params.update({k: v if len(v) > 1 else v[0] for k, v in custom.items()})
    return params or None


def route_id(val):
    if not val or val in (".", ".."):
        raise ValueError("请提供 --id，或直接在命令后填写 ID")
    return urllib.parse.quote(val, safe="")


def endpoint(ctx, op, open_path):
    """Keep the origin bound to the selected CLI session, including for custom versions."""
    method, path = ROUTES[op]
    if op == "access":
        return method, ctx.url.rstrip("/") + path
    parts = urllib.parse.urlsplit(ctx.url)
    if open_path:
        root = "/" + open_path.strip("/")
    elif "/open-platform/" in parts.path:
        root = parts.path.rstrip("/")
    else:
        # The service root may have a gateway prefix before /csrc/api/v1.
        gateway = parts.path.partition("/csrc/api/")[0] if "/csrc/api/" in parts.path else ""
        root = gateway + BASE
    return method, f"{parts.scheme}://{parts.netloc}{root}{path}"


def request_token(ctx, args):
    if ctx.role == "admin" or args.customer or args.customer_id is not None:
        return accounts.shop_client(ctx, args.customer_id, args.customer)._token
    return ctx.load(required=True)["token"]


def request(ctx, op, args, connection_id, data, *, token=None):
    method, url = endpoint(ctx, op, args.open_path)
    if "{id}" in ROUTES[op][1]:
        url = url.replace("{id}", route_id(connection_id))
    elif connection_id and op != "openapi-test":
        raise ValueError("此操作不接收 ID，请核对命令名。")
    params = query(op, args)
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    if data is not None:
        require_openapi(data)
        if connection_id and op == "openapi-test":
            if "id" in data and str(data["id"]) != connection_id:
                raise ValueError("测试请求体与命令的 id 不一致。")
            data["id"] = connection_id
        resolve_headers(data, args.preview)
    writing = op in SAVED
    if args.preview:
        return {"preview": True, "sent": False, "would_write": writing,
                "note": "仅离线预览，未发送，未校验平台必填项。",
                "method": method, "url": url, "body": data}
    token = token or request_token(ctx, args)
    if op in ("delete", "references"):
        # These paths are shared between connection types. Only use the requested OpenAPI record.
        check = copy(args)
        check.query = []
        detail = request(ctx, "detail", check, connection_id, None, token=token)
        if not detail or not (detail.get("mode") or detail.get("http_method") or detail.get("url")):
            raise ValueError("未读到连接详情，无法核对连接类型。")
    headers = {"Accept": "application/json", "x-token": token}
    uncertain = ""
    if writing:
        rid = args.request_id or str(uuid.uuid4())
        headers["X-Request-Id"] = rid
        uncertain = f" 写入结果未知，请先核对已有连接。请求 ID {rid}"
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = urllib.request.Request(url, headers=headers, data=body, method=method)
    try:
        try:
            response = urllib.request.build_opener(NoRedirect()).open(req, timeout=ctx.timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            obj = json.load(response)
    except (OSError, ValueError, HTTPException) as exc:
        raise RuntimeError(f"福客请求或响应异常（{type(exc).__name__}）。" + uncertain) from None
    if not isinstance(obj, dict) or "status_code" not in obj:
        raise RuntimeError("福客响应格式异常。" + uncertain)
    if not 200 <= response.status < 300 or str(obj.get("status_code")) != "200":
        info = {k: obj[k] for k in ("status_code", "reason", "message", "request_id") if obj.get(k)}
        message = json.dumps(clean(info), ensure_ascii=False).replace(token, "***")
        raise RuntimeError(f"福客 HTTP {response.status} {message}")
    result = obj.get("data")
    if op == "access" and isinstance(result, dict):
        return {k: v for k, v in result.items() if k.startswith("open_platform") and "mcp" not in k.lower()}
    if op == "detail":
        require_openapi(result)
        actual_id = result.get("connection_id") or result.get("id")
        if actual_id is not None and str(actual_id) != str(connection_id):
            raise ValueError("返回的连接编号与请求不一致。")
    if op == "log" and isinstance(result, dict):
        require_openapi(result.get("invocation") or result)
    if op in ("list", "methods", "logs"):
        if isinstance(result, list):
            return [row for row in result if is_openapi(row)]
        key = "connections" if op == "methods" else "list"
        if isinstance(result, dict) and isinstance(result.get(key), list):
            entries = result[key]
            visible = [r for r in entries if is_openapi(r)]
            if len(visible) != len(entries):
                result = {**result, key: visible, "page_openapi_count": len(visible)}
                if str(result.get("total")) == str(len(entries)):
                    result["total"] = len(visible)
    return result
