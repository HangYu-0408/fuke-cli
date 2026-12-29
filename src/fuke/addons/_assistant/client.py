"""店铺上下文与业务接口。写请求只发送一次，不复用核心的读取重试。"""
from __future__ import annotations

import json
import time
import uuid
from http.client import HTTPException
from typing import Any, Mapping
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from ... import accounts
from ...knowledge.common import ExportError, normalize_name, without_secrets
from ...state import Context
from .._open_requests import clean, route_id
from .._agent_open_cli import read_json

ERRORS = (ExportError, OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError, AttributeError)


def identifier(row, *keys):
    return str(next((row[k] for k in ("id", "_id", *keys) if row.get(k) not in ("", None)), ""))


def unique(rows, kind):
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise ValueError(f"没有找到匹配的{kind}。")
    error = ExportError(f"匹配到多个{kind}，请用编号区分。")
    error.candidates = [{k: v for k, v in item.items() if k in
                         ("name", "id", "_id", "c_id", "question", "agent_id", "method_id", "display_name")}
                        for item in rows]
    raise error


def records(data, key=None):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for name in ([key] if key else ("list", "List", "rows", "records", "items", "data", "users", "invocations", "references")):
            if isinstance(data.get(name), list):
                return data[name]
        if str(data.get("total_count", data.get("total", data.get("count")))) == "0":
            return []
    raise ValueError("接口没有返回可识别的列表。")


def unwrap(response):
    if isinstance(response, dict):
        for key in ("status_code", "code"):
            if key in response and str(response[key]) not in ("0", "200"):
                status = str(response[key])
                detail = response.get("message") or response.get("msg")
                reason = f"（{status}）" if status.isdecimal() else ""
                if isinstance(detail, str) and any(term in detail for term in
                        ("不能超过", "不能为空", "正在解析", "已存在", "不可编辑", "最多允许")):
                    reason += " " + detail
                raise RuntimeError("福客接口返回业务错误" + reason)
        data = response.get("data", response)
        if isinstance(data, dict) and response.get("request_id") and not data.get("request_id"):
            data = {**data, "request_id": response["request_id"]}
        return without_secrets(data)
    return without_secrets(response)


def settings(value):
    if not value:
        return {}
    data = json.loads(value) if value.lstrip().startswith("{") else read_json(value)
    if not isinstance(data, dict):
        raise ValueError("参数应是 JSON 对象或对应的文件路径。")
    return data


def connect(args, target=None):
    ctx = Context(args)
    client = accounts.shop_client(ctx, args.customer_id, args.customer)
    target = target or {}
    sid = args.shop_id or target.get("shop_id")
    shop = client.select_shop(args.shop or (None if sid else target.get("shop_name")),
                              args.platform or (None if sid else target.get("platform")), sid)
    if target.get("shop_id") and str(target["shop_id"]) != str(shop.id):
        raise ValueError("资料记录的店铺与当前选择不一致。")
    return API(client, ctx, shop, args)


class API:
    def __init__(self, client, ctx, shop, args):
        self.client, self.ctx, self.shop = client, ctx, shop
        self.sid = shop.id
        self.page_size = args.page_size
        self.dialogue_options = settings(getattr(args, "dialogue_json", None))
        self.issues = []

    def _send(self, method, url, data=None, content_type="application/json; charset=utf-8"):
        request = Request(url, method=method, data=data, headers={
            "Accept": "application/json", "Content-Type": content_type, "x-token": self.client._token})
        try:
            with self.client._open(request) as response:
                raw = response.read().decode("utf-8-sig")
                return unwrap(json.loads(raw.replace(self.client._token, "***")))
        except HTTPError as exc:
            exc.close()
            raise RuntimeError(f"福客接口 HTTP {exc.code}，请核对权限与环境。") from None
        except (HTTPException, OSError, ValueError):
            raise RuntimeError("福客接口未返回可识别的结果，请核对网络和实际保存状态。") from None

    def call(self, method, path, *, query=None, body=None):
        url = self.ctx.url + path + ("?" + urlencode(query, doseq=True) if query else "")
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        return self._send(method, url, data)

    def pages(self, fetch, *, size, key=None, partial=False, first=None):
        rows, page, total = [], 1, None
        seen = set()
        while True:
            try:
                initial = page == 1 and first is not None
                data = first if initial else fetch(page, size)
                batch = records(data, key)
                meta = data if isinstance(data, dict) else {}
                if not initial and meta.get("page") is not None and int(meta["page"]) != page:
                    raise ValueError(f"请求第 {page} 页，返回第 {meta['page']} 页。")
                reported = meta.get("total_count", meta.get("total"))
                if key == "cell_data":
                    reported = meta.get("count", reported)
                if reported is not None:
                    total = int(reported)
                more = meta.get("has_more")
                before = len(rows)
                # 表格中的相同行可能是有效数据。目录和场景则按对象编号合并重叠页。
                if key == "cell_data":
                    if total is None and meta.get("page") is None and batch:
                        signature = json.dumps(batch, sort_keys=True)
                        if signature in seen:
                            raise ValueError("表格缺少页码和总数，接口返回重复页。")
                        seen.add(signature)
                    rows.extend(batch)
                    if total is not None and len(rows) > total:
                        raise ValueError(f"已取得 {len(rows)} 条，超过接口所报 {total} 条。")
                else:
                    for row in batch:
                        uid = identifier(row, "ID", "agent_id", "table_id", "kb_qa_id", "csr_id", "user_id", "c_id")
                        uid = uid or json.dumps(row, sort_keys=True)
                        if uid not in seen:
                            seen.add(uid)
                            rows.append(row)
                if batch and before == len(rows):
                    raise ValueError("接口返回重复页，已保留前面结果。")
                if not batch or more is False:
                    if more is True or (total is not None and len(rows) < total):
                        raise ValueError(f"列表缺页，已取得 {len(rows)} 条。")
                    break
                if more is not True:
                    if total is not None and len(rows) >= total:
                        break
                    if total is None and (initial or len(batch) < int(meta.get("page_size") or size)):
                        break
                if initial:
                    size = int(meta.get("page_size") or len(batch))
                page += 1
            except ERRORS as exc:
                if not partial or not rows:
                    raise
                self.issues.append(f"第 {page} 页未完整取得，{exc}")
                break
        return rows

    def list_agents(self):
        path = f"/customizeAgent/getCustomizeList/{self.sid}"
        data = self.call("GET", path, query={"page": 0, "page_size": 0})
        return self.pages(lambda p, n: self.call("GET", path, query={"page": p, "page_size": n}),
                          size=self.page_size or 100, first=data)

    def get_agent(self, key):
        data = self.call("GET", "/customizeAgent/agentDetail/" + route_id(str(key)))
        if not isinstance(data, dict):
            raise ValueError("没有取得智能体详情。")
        data.setdefault("id", identifier(data, "agent_id") or key)
        if not (data.get("shop_id") or data.get("shopId")):
            members = [r for r in self.list_agents() if identifier(r, "agent_id") == str(key)]
            selected = unique(members, "店内智能体")
            data.setdefault("name", selected.get("name"))
            data["shop_id"] = selected.get("shop_id", self.sid)
        data.setdefault("shop_id", data.get("shopId"))
        if str(data["shop_id"]) != str(self.sid) or str(data["id"]) != str(key):
            raise ValueError("回读智能体的店铺或编号不匹配。")
        return data

    def agent(self, key=None, name=None):
        if not key and not name:
            raise ValueError("请提供 --agent-id 或 --agent-name。")
        if not key:
            selected = unique([row for row in self.list_agents()
                               if normalize_name(row.get("name")) == normalize_name(name)], "智能体")
            key = identifier(selected, "agent_id")
        detail = self.get_agent(key)
        if name and normalize_name(detail.get("name")) != normalize_name(name):
            raise ValueError("智能体详情的名称与所选目标不一致。")
        return detail

    def list_table_knowledge(self, shop_id=None, keyword=""):
        path = f"/tableKnowledge/getTableKnowledgeList/{self.sid}"
        data = self.call("GET", path, query={"key_words": keyword})
        return self.pages(lambda p, n: self.call("GET", path, query={
            "key_words": keyword, "page": p, "page_size": n}), size=self.page_size or 100, first=data)

    def get_table_rows(self, key, page, page_size, keyword=""):
        return self.call("GET", "/tableKnowledge/getKnowledgeList/" + route_id(str(key)),
                         query={"key_words": keyword, "page_size": page_size, "page": page})

    def products(self, query="", partial=False):
        return self.pages(lambda p, n: self.call("POST", "/commodity/getShopAllCommodity", body={
            "shop_id": self.sid, "search_name": query, "page": p, "page_size": n,
            "status": 0, "cat_id": 0, "category_id": 0}), size=self.page_size or 100, partial=partial)

    def resolve_focus_product(self, shop_id, query, by_id=False):
        if isinstance(query, dict):
            return query
        rows = self.products(str(query))
        exact = [r for r in rows if str(r.get("c_id")) == str(query)]
        named = [r for r in rows if normalize_name(query) in
                 (normalize_name(r.get("name")), normalize_name(r.get("alias")))]
        item = unique(exact if by_id else exact or named or rows, "焦点商品")
        if str(item.get("shop_id", self.sid)) != str(self.sid) or not item.get("id"):
            raise ValueError("焦点商品的店铺不匹配或缺少内部编号。")
        return item

    def _multipart_request(
        self,
        method: str,
        path: str,
        *,
        fields: dict[str, Any],
        file_field: str,
        filename: str,
        content: bytes,
        content_type: str = "text/csv",
    ) -> Any:
        boundary = f"----AgentLab{uuid.uuid4().hex}"
        chunks: list[bytes] = []
        for name, value in fields.items():
            chunks.extend([
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                str(value).encode("utf-8"),
                b"\r\n",
            ])
        chunks.extend([
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode(),
            f"Content-Type: {content_type}\r\n\r\n".encode(),
            content,
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ])
        return self._send(method, self.ctx.url + path, b"".join(chunks),
                          f"multipart/form-data; boundary={boundary}")

    def dialogue_snapshot(
        self,
        *,
        shop_id: int,
        history: list[dict[str, Any]],
        order_type: int = 1,
        specify_csr: int = 0,
        specify_type: int = 0,
        csr_id: int = 0,
        focus_product: Mapping[str, Any] | None = None,
        assistant_name: str | None = None,
        cst_name: str | None = None,
    ) -> dict[str, Any]:
        def message(item: dict[str, Any], index: int) -> dict[str, Any]:
            stamp = str(item.get("date") or int(time.time() * 1000) + index)
            raw_content = item.get("content")
            if isinstance(raw_content, dict):
                content = dict(raw_content)
                content.setdefault("content", "")
                content.setdefault("type", 0)
                content.setdefault("originalData", "")
            else:
                content = {
                    "content": str(raw_content or ""),
                    "type": 0,
                    "originalData": "",
                }
            return {
                "content": content,
                "date": stamp,
                "id": str(item.get("id") or stamp),
                "role": str(item.get("role") or "user"),
            }

        product = dict(focus_product or {})
        product_id = int(str(product.get("id") or "0"))
        template_id = int(str(product.get("template_id") or "0"))
        payload = {
            "assistant_name": assistant_name or f"agent_lab_{uuid.uuid4()}",
            "bottom_up_times": 0,
            "content_type": 1,
            "cst_name": cst_name or f"buyer_{uuid.uuid4()}",
            "merchant_ids": [],
            "merchant_type": 1 if product_id > 0 else 0,
            "message_history": [message(item, index) for index, item in enumerate(history)],
            "order_type": order_type,
            "platform_id": 0,
            "shop_id": shop_id,
            "source": 2,
            "style": 1,
            "user_id": 0,
            "goods_info_list": [],
            "night_watch_mode": 5,
            "goods_id": product_id,
            "goods_template_id": template_id if product_id > 0 else 0,
            "req_ai_mode": "dialogue",
            "speech_type": 0,
            "speech_time": "",
        }
        if specify_csr:
            payload.update(
                {
                    "specify_csr": specify_csr,
                    "specify_type": specify_type,
                    "csr_id": csr_id,
                }
            )
        payload.update(self.dialogue_options, shop_id=self.sid)
        data = self.call("POST", "/aiDialogue/dialogue", body=payload)
        if not isinstance(data, dict):
            raise ValueError("会话测试响应结构无法识别")
        data = clean(data)
        replies = data.get("list_result")
        answer = ("\n".join(str(item) for item in replies) if isinstance(replies, list) and replies
                  else str(data.get("result") or data.get("content") or ""))
        return {"answer": answer, "raw": data, "runtime": {
            "order_type": payload["order_type"],
            "specify_csr": payload.get("specify_csr", 0),
            "specify_type": payload.get("specify_type", 0),
            "csr_id": payload.get("csr_id", 0),
            "assistant_name": payload["assistant_name"],
            "cst_name": payload["cst_name"],
            "history_count": len(payload["message_history"]),
            "focus_product": {
                key: product.get(key)
                for key in ("id", "template_id", "c_id", "name", "alias")
                if product.get(key) not in (None, "")
            } if product_id > 0 else None,
        }}
