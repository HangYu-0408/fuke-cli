"""Transport for customer lookup, shop configuration and knowledge imports."""
from __future__ import annotations

from functools import cached_property
import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from uuid import uuid4

from .. import accounts
from ..auth import error_code
from ..knowledge.common import ExportError, normalize_platform, without_secrets
from ..knowledge.fuke_client import _NoRedirect, _network_failure
from ..state import Context


def platform(label):
    raw = normalize_platform(label or "")
    return {"tmall": "taobao", "tb": "taobao", "tm": "taobao", "jingdong": "jd",
            "pinduoduo": "pdd", "douyin": "dd", "dy": "dd", "快手": "ks",
            "kuaishou": "ks", "淘宝 / 天猫": "taobao", "微信小店": "wx", "小红书": "xhs"}.get(raw, raw)


def multipart(path, fields):
    boundary = "fuke" + uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
             for k, v in fields.items() if v is not None]
    name = Path(path).name.replace('"', '_').replace('\n', '_').replace('\r', '_')
    media = ("text/csv" if name.lower().endswith(".csv") else
             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    parts += [f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
              f'Content-Type: {media}\r\n\r\n'.encode(), Path(path).read_bytes(),
              f'\r\n--{boundary}--\r\n'.encode()]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def without_auth_links(value):
    if isinstance(value, list):
        return [without_auth_links(item) for item in value]
    if isinstance(value, dict):
        return {key: without_auth_links(item) for key, item in value.items()
                if not key.lower().replace("_", "").replace("-", "").endswith((
                    "authurl", "authorizeurl", "authorizationurl", "authlink", "authorizelink", "authorizationlink"))}
    return value


def send(base, token, timeout, method, path, *, query=None, body=None, file=None):
    """Writes are sent once. Read-back resolves uncertain outcomes where the API allows it."""
    url = base.rstrip("/") + path
    if query:
        url += "?" + urlencode({k: v for k, v in query.items() if v is not None}, doseq=True)
    headers = {"Accept": "application/json", "x-token": token}
    payload = None
    if file:
        payload, headers["Content-Type"] = multipart(file, body or {})
    elif body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = Request(url, data=payload, method=method, headers=headers)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            result = json.load(response)
    except HTTPError as err:
        err.close()
        raise ExportError(f"{method} {path.split('/')[1]} 请求未完成（HTTP {err.code}）。") from None
    except (URLError, OSError) as err:
        raise _network_failure(err, request) from None
    except ValueError:
        raise ExportError("接口没有返回 JSON，请检查服务地址和接口版本。") from None
    if method == "GET" and path.startswith(("/erp/accounts", "/shop/", "/customer-management/",
                                             "/backend/customer-management/")):
        result = without_auth_links(result)
    if isinstance(result, dict) and ({"code", "status_code"} & result.keys()):
        code = error_code(result)
        if code:
            if (path == "/kb/importKBQaCSV/task" and code == "400" and
                    (result.get("message") or result.get("msg")) == "导入任务不存在"):
                return {"status": "not_found", "message": "导入任务不存在"}
            raise ExportError(f"{method} {path.split('/')[1]} 业务未成功（代码 {code}）。")
        return without_secrets(result.get("data"))
    if path.startswith(("/qa/question/", "/commodity/knowledge/list/")) and isinstance(result, list):
        return without_secrets(result)
    if path.startswith("/shop/listByUidAndType/") and (
        isinstance(result, list) or isinstance(result, dict) and "list" in result
    ):
        return without_secrets(result)
    raise ExportError("接口没有返回可识别的业务状态，请核对操作结果。")


class Service:
    def __init__(self, args):
        self.args = args
        self.ctx = Context(args)

    @cached_property
    def uid(self):
        if self.ctx.role == "admin":
            if not (self.args.customer_id or self.args.customer):
                raise ValueError("请选择客户负责人 --customer 或主账号 --customer-id。")
            return accounts.resolve(self.ctx, self.args.customer_id, self.args.customer)
        return self.client.shop_owner_id

    @cached_property
    def client(self):
        return accounts.shop_client(self.ctx, self.args.customer_id, self.args.customer)

    @cached_property
    def shop(self):
        args = self.args
        return self.client.select_shop(args.shop, platform(args.platform), args.shop_id)

    def management(self, method, path, **kwargs):
        return send(self.ctx.url, accounts.staff(self.ctx), self.ctx.timeout, method, path, **kwargs)

    def call(self, method, path, **kwargs):
        return send(self.ctx.url, self.client._token, self.ctx.timeout, method, path, **kwargs)


def rows(data):
    if isinstance(data, dict):
        for key in ("list", "records", "rows", "items", "shops"):
            if key in data:
                value = data[key]
                if value is None and str(data.get("total")) == "0":
                    return []
                if isinstance(value, list):
                    return value
    if isinstance(data, list):
        return data
    raise ValueError("服务返回的列表无法识别。")


def batch_result(entries):
    issues = [e for e in entries if e.get("error") or e.get("status") in
              {"ambiguous", "not_found", "unverified", "conflict", "failed", "partial", "changed"}]
    return {"status": "partial" if issues else "ok", "count": len(entries),
            "issues": len(issues), "items": entries}
