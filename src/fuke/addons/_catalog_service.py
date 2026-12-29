"""工作台读写。沿用主程序的登录、店铺选择和网络连接。"""
from __future__ import annotations

import json
import mimetypes
import uuid
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from ..accounts import shop_client
from ..knowledge.common import ExportError, without_secrets
from ..knowledge.fuke_client import FukeClient
from ..state import Context

FAILURES = (ExportError, ValueError, TypeError, OSError, HTTPException, KeyError, AttributeError, IndexError, OverflowError)


class Uncertain(ExportError):
    """未能确认已发送的写入结果。"""


def checked(response):
    if not isinstance(response, dict) or not {"code", "status_code"}.intersection(response):
        raise Uncertain("未取得福客业务回执")
    for key in ("code", "status_code"):
        if key in response and str(response[key]) not in ("200", "0"):
            code = str(response[key])
            error = Uncertain if code.isdigit() and code.startswith("5") else ExportError
            raise error("福客未确认操作成功，业务码 " + (code if code.isdigit() else "未知"))
    return without_secrets(response.get("data"))


def picture(path):
    file = Path(path).expanduser()
    boundary = uuid.uuid4().hex
    mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="pic"; '
            f'filename="size{file.suffix}"\r\nContent-Type: {mime}\r\n\r\n')
    return (f"multipart/form-data; boundary={boundary}",
            head.encode() + file.read_bytes() + f"\r\n--{boundary}--\r\n".encode())


class CatalogClient(FukeClient):
    """变更和图片识别只提交一次。读取仍用主程序的请求方法。"""

    def write(self, method, path, params, image=None):
        if not self._token:
            raise ExportError("当前会话已失效")
        if image:
            content_type, body = picture(image)
        elif method == "DELETE":
            path += "?" + urlencode(params, doseq=True)
            content_type, body = "application/json", None
        else:
            content_type = "application/json; charset=utf-8"
            body = json.dumps(params, ensure_ascii=False).encode()
        req = Request(self.base_url + path, method=method, data=body,
                      headers={"Content-Type": content_type, "x-token": self._token})
        try:
            with self._open(req) as stream:
                response = json.load(stream)
        except HTTPError as exc:
            kind = Uncertain if exc.code >= 500 else ExportError
            raise kind(f"福客未确认操作成功，HTTP {exc.code}") from None
        except (HTTPException, ValueError, OSError) as exc:
            raise Uncertain(f"未收到完整回执（{type(exc).__name__}），请回读实际结果") from None
        return checked(response)


def local_rows(data):
    if isinstance(data, dict):
        if "id" in data and isinstance(data.get("data"), dict):
            return [data]
        if isinstance(data.get("data"), (dict, list)):
            return local_rows(data["data"])
        for field in ("records", "list", "items"):
            if isinstance(data.get(field), list):
                return data[field]
        return [data]
    if isinstance(data, list):
        return data
    raise ValueError("需要 JSON 对象或记录数组")


def same_shop(row, shop_id):
    if row.get("shop_id") is not None and str(row["shop_id"]) != str(shop_id):
        raise ExportError("记录不属于所选店铺")


def connect(args):
    ctx = Context(args)
    return ctx, shop_client(ctx, args.customer_id, args.customer, client_type=CatalogClient)


class Shop:
    def __init__(self, args):
        ctx, self.client = connect(args)
        shop = self.client.select_shop(args.shop, args.platform, args.shop_id)
        self.id = shop.id
        self.platform = shop.platform
        self.context = dict(shop_id=shop.id, shop_name=shop.name, platform=shop.platform, base_url=ctx.url)

    def read(self, path, params=None, *, post=False):
        if post:
            response = self.client._request("POST", path, body=params)
        else:
            response = self.client._request("GET", path, query=params)
        data = checked(response)
        if isinstance(data, dict):
            same_shop(data, self.id)
        return data

    def pages(self, path, filters, result, page_size, *, post=False, top=None):
        """保留服务端顺序及原始位置，不能因个别坏行把后面的商品提前。"""
        page, offset, seen = 1, 0, set()
        errors = result["errors"]
        while True:
            params = dict(filters, shop_id=self.id, page=page, page_size=page_size)
            try:
                data = self.read(path, params, post=post)
                if not isinstance(data, dict) or "list" not in data:
                    raise ExportError("服务没有返回列表")
                rows = data["list"]
                total = int(data["total"]) if data.get("total") is not None else None
                if rows is None and total == 0:
                    rows = []
                if not isinstance(rows, list):
                    raise ExportError("列表格式无法识别")
                if total is not None:
                    result["source_total"] = total
                elif page_size:
                    errors.append({"page": page, "error": "服务未提供总数，无法确认是否还有下一页"})
                if not rows and total is not None and offset < total:
                    raise ExportError("尚未取完，服务返回空页")
            except FAILURES as exc:
                errors.append({"page": page, "error": str(exc)})
                return
            for row in rows:
                offset += 1
                try:
                    if not isinstance(row, dict) or not row.get("id"):
                        raise ExportError("列表记录缺少编号")
                    same_shop(row, self.id)
                    key = str(row["id"])
                    if key in seen:
                        raise ExportError(f"列表重复返回编号 {key}")
                    seen.add(key)
                    yield offset, row
                except ExportError as exc:
                    errors.append({"page": page, "position": offset, "error": str(exc)})
                if top and offset >= top:
                    return
            if total is None or offset >= total:
                return
            page += 1
