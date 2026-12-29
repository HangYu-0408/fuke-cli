"""Shop-scoped requests, paged lookups and reusable retrieval results."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import json
import re
from threading import BoundedSemaphore
from urllib.error import HTTPError
from urllib.request import Request

from ...knowledge.common import ExportError, normalize_name, normalize_platform, without_secrets
from ...knowledge.fuke_client import FukeClient
from .conditions import (PRODUCT_LINK_EVENT, PRODUCT_LINK_PLACEHOLDER, QUERY_DEFAULTS,
                         digest, products, values)

ERRORS = (ExportError, ValueError, TypeError, KeyError, AttributeError, OSError, RuntimeError, HTTPException)
WRITES = {"/kb/addKeywordKBQa", "/kb/addCondition", "/kb/updateCondition"}


class Uncertain(ExportError):
    """The request may have succeeded. Read back instead of replaying it."""


def checked(response, writing=False):
    codes = [response[k] for k in ("code", "status_code") if isinstance(response, dict) and k in response]
    if not codes:
        raise (Uncertain if writing else ExportError)("后台没有返回成功标记")
    for code in codes:
        if str(code) in ("0", "200"):
            continue
        if str(code) == "420106":
            raise ExportError("后台已有相同条件（420106），可按场景编号回读并合并")
        number = int(code) if str(code).isdecimal() else None
        reason = {401: "登录已失效", 403: "当前账号没有相应权限"}.get(number, "后台未确认操作成功")
        error = Uncertain if writing and (not number or 500 <= number < 600) else ExportError
        raise error(f"{reason}（{number or '未知代码'}）")
    return without_secrets(response.get("data"))


class IntakeClient(FukeClient):
    """Use the core session and per-thread opener. Export reads may retry, writes must not."""
    def _request(self, method, path, *, body=None, **kwargs):
        if path not in WRITES:
            return super()._request(method, path, body=body, **kwargs)
        if not self._token:
            raise ExportError("登录已失效")
        request = Request(self.base_url + path, method=method, data=json.dumps(body, ensure_ascii=False).encode(),
                          headers={"Accept": "application/json", "Content-Type": "application/json; charset=utf-8",
                                   "x-token": self._token})
        try:
            with self._open(request) as stream:
                return json.load(stream)
        except HTTPError as exc:
            exc.close()
            if 400 <= exc.code < 500:
                raise ExportError(f"后台拒绝保存（HTTP {exc.code}）") from None
            raise Uncertain(f"保存响应异常（HTTP {exc.code}）") from None
        except (OSError, ValueError, HTTPException):
            raise Uncertain("未收到完整保存响应") from None


def target(doc):
    context = doc.get("context") or {}
    shop = doc.get("shop") or context.get("shop") or {}
    return {k: v for k, v in {
        "shop_id": shop.get("shop_id") or shop.get("id") or context.get("shop_id") or doc.get("shop_id"),
        "shop_name": shop.get("name") or context.get("shop_name"),
        "platform": shop.get("platform") or context.get("platform") or doc.get("platform"),
        "customer_id": doc.get("customer_id") or context.get("customer_id"),
        "shop_owner_id": doc.get("shop_owner_id") or context.get("shop_owner_id"),
        "base_url": doc.get("base_url") or context.get("base_url"),
    }.items() if v is not None and v != ""}


def combine_targets(*documents):
    result = {}
    labels = {"shop_id": "店铺编号", "customer_id": "客户账号", "shop_owner_id": "主账号",
              "platform": "平台", "base_url": "服务环境", "shop_name": "店铺名称"}
    for doc in documents:
        for key, value in target(doc).items():
            if key == "platform":
                value = normalize_platform(value)
            if key == "base_url":
                value = value.rstrip("/")
            if key in result and (normalize_name(result[key]) != normalize_name(value) if key == "shop_name"
                                  else str(result[key]) != str(value)):
                raise ValueError(f"{labels[key]}与本次目标不一致，请核对方案、检索结果和当前登录")
            result[key] = value
    return result


def event_scene(scene, spec):
    """Recognize the product-link event by definition, independent of its ID."""
    title = scene.get("title") or ""
    if spec.get("event_title"):
        return title == spec["event_title"]
    label = re.sub(r"[【】\[\]\s]", "", title).replace("特殊消息", "").replace("的", "")
    return label == "收到顾客发送商品链接" or (
        not title and scene.get("question") == PRODUCT_LINK_PLACEHOLDER)


class Service:
    def __init__(self, args, expected=None):
        from ...accounts import shop_client
        from ...state import Context

        expected = expected or {}
        self.workers = args.concurrency
        self.slots = BoundedSemaphore(self.workers)
        ctx = Context(args)
        combine_targets({"context": expected}, {"base_url": ctx.url})
        customer = args.customer_id
        if ctx.role == "admin" and customer is None and not args.customer:
            customer = expected.get("shop_owner_id") or expected.get("customer_id")
        self.client = shop_client(ctx, customer, args.customer, client_type=IntakeClient)
        sid = args.shop_id or expected.get("shop_id")
        self.shop = self.client.select_shop(args.shop or (None if sid else expected.get("shop_name")),
                                            args.platform or expected.get("platform"), sid)
        self.context = {"base_url": ctx.url, "shop_id": self.shop.id, "shop_name": self.shop.name,
                        "platform": self.shop.platform}
        for field in ("customer_id", "shop_owner_id"):
            value = getattr(self.client, field, None)
            if isinstance(value, (str, int)):
                self.context[field] = value
        combine_targets({"context": expected}, {"context": self.context})
        self.page_size = args.page_size
        if self.page_size is not None and self.page_size <= 0:
            raise ValueError("每页记录数需为正整数")
        self.params = getattr(args, "params", None) or {}

    def call(self, path, body=None, query=None):
        with self.slots:
            if query is not None:
                response = self.client._request("GET", path, query=query)
            else:
                response = self.client._request("POST", path, body=body)
        return checked(response, path in WRITES)

    def capabilities(self):
        return self.call("/kb/v2/capabilities", query={"shop_id": self.shop.id})

    def pages(self, path, filters, size):
        def read(page):
            data = self.call(path, {**filters, "shop_id": self.shop.id, "page": page, "page_size": size})
            if not isinstance(data, dict) or "list" not in data:
                raise ValueError(f"第 {page} 页缺少列表，不能判断为空")
            rows = data["list"]
            total = int(data["total"]) if data.get("total") is not None else None
            if rows is None and total == 0:
                rows = []
            if not isinstance(rows, list) or (total is not None and total < 0):
                raise ValueError(f"第 {page} 页的列表或总数异常")
            return page, rows, total

        seen = set()

        def accept(page, rows, total):
            if not rows and total and len(seen) < total:
                raise ValueError(f"第 {page} 页缺少记录，已读取 {len(seen)} 条，共 {total} 条")
            for row in rows:
                if not isinstance(row, dict) or not row.get("id") or str(row["id"]) in seen:
                    raise ValueError(f"第 {page} 页有缺失编号或重复的记录")
                if row.get("shop_id") and str(row["shop_id"]) != str(self.shop.id):
                    raise ValueError(f"第 {page} 页有其他店铺的记录")
                seen.add(str(row["id"]))
                yield row

        page, rows, total = read(1)
        yield from accept(page, rows, total)
        if path == "/commodity/getShopAllCommodity" and total and len(rows) == size and total > size:
            # Only independent, known-size commodity pages can be fetched ahead.
            count = (total + size - 1) // size
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                for page, rows, current in pool.map(read, range(2, count + 1)):
                    if current != total:
                        raise ValueError("读取期间商品总数发生变化")
                    yield from accept(page, rows, current)
            if len(seen) != total:
                raise ValueError("商品分页不完整")
            return
        while (total is None and len(rows) >= size) or (total is not None and len(seen) < total):
            page, rows, current = read(page + 1)
            if total is not None and current != total:
                raise ValueError(f"第 {page} 页的记录总数发生变化")
            total = current
            yield from accept(page, rows, total)

    def scenes(self, scope, query="", ids=(), params=None):
        filters = {**QUERY_DEFAULTS, **(params or {}), "industry_system_type": scope,
                   "regex_content": query, "search_qa_ids": list(ids)}
        return self.pages("/kb/getData", filters, self.page_size or 20)

    def scene(self, scope, sid):
        matches = [s for s in self.scenes(scope, ids=[sid]) if str(s["id"]) == str(sid)]
        if len(matches) != 1:
            raise ValueError(f"范围 {scope} 中未找到场景 {sid}")
        return matches[0]

    def create(self, question, fields=None):
        if not question:
            raise ValueError("创建自定义场景需要原声问法")
        data = self.call("/kb/addKeywordKBQa", {"reg_ex": "", "title": "", **(fields or {}),
                                               "shop_id": self.shop.id, "question": question})
        sid = (data.get("id") or data.get("kb_qa_id")) if isinstance(data, dict) else data
        if not str(sid).isdecimal() or not int(sid):
            raise Uncertain("新建响应缺少场景编号，可按首问检索确认")
        return int(sid)

    def product_rows(self, search="", params=None):
        return self.pages("/commodity/getShopAllCommodity",
                          {"cat_id": 0, "category_id": 0, "status": 0, **(params or {}), "search_name": search},
                          self.page_size or 100)

    def resolve(self, wanted):
        wanted = products(wanted)
        if not wanted:
            return {}, {}
        matches = {key: set() for key in wanted}

        def collect(rows, group):
            for row in rows:
                key = str(row.get("c_id"))
                if key in group and str(row.get("shop_id")) == str(self.shop.id):
                    group[key].add(int(row["id"]))

        try:
            collect(self.product_rows(), matches)
        except ERRORS:
            # A partial scan cannot demonstrate uniqueness. Re-query each requested key.
            matches = {key: set() for key in wanted}

        def lookup(key):
            try:
                collect(self.product_rows(key), {key: matches[key]})
            except ERRORS as exc:
                return str(exc)
        missing = [key for key in wanted if not matches[key]]
        errors = {}
        if missing:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                for key, message in zip(missing, pool.map(lookup, missing)):
                    if message:
                        errors[key] = message
        bindings = {}
        for key, found in matches.items():
            if key in errors:
                continue
            if len(found) == 1:
                bindings[key] = next(iter(found))
            else:
                errors[key] = f"商品 {key} 在当前店铺有 {len(found)} 个精确匹配，无法确定绑定"
        return bindings, errors

    def searches(self, queries, params=None):
        """Only share results inside one round of reads, never across a mutation."""
        def search(key):
            scope, query, ids = key
            result = {"scope": scope, "utterance": query, "candidates": []}
            if ids:
                result.update(scene_ids=list(ids), method="scene_id_readback")
            try:
                result["candidates"].extend(self.scenes(scope, query, ids, params))
            except ERRORS as exc:
                result["error"] = str(exc)
            return result
        keys = list(dict.fromkeys(queries))
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            return dict(zip(keys, pool.map(search, keys)))

    def retrieve(self, intents, source, scopes, capabilities=False, recall=False):
        rows = {r["id"]: r for r in source.get("items", [])}
        items, errors, warnings, jobs = [], [], [], []
        for index, intent in enumerate(intents):
            try:
                if isinstance(intent, str):
                    intent = {"utterances": [intent]}
                if not isinstance(intent, dict):
                    raise ValueError("检索项应为问法或检索意图")
                item = without_secrets(intent)
                sources = values(item.get("source_ids"))
                inherited = [p for s in sources for p in products(rows.get(s, {}).get("product_ids"))]
                item["product_ids"] = products(item.get("product_ids") or inherited)
                if inherited and not set(item["product_ids"]) <= set(inherited):
                    raise ValueError("检索的商品超出本项来源行范围")
                utterances = list(dict.fromkeys(str(q).strip() for q in values(
                    item.get("utterances") or item.get("query")) if q and str(q).strip()))
                ids = tuple(dict.fromkeys(int(k) for k in values(item.get("scene_ids") or item.get("scene_id"))))
                libraries = [int(v) for v in values(item.get("scopes") or item.get("scope") or scopes)]
                event = item.get("special_event")
                if event == PRODUCT_LINK_EVENT or utterances == [PRODUCT_LINK_PLACEHOLDER]:
                    item.update(special_event=PRODUCT_LINK_EVENT, utterances=[PRODUCT_LINK_PLACEHOLDER])
                    keys = [(int(item.get("scope") or libraries[0]), "", ids)]
                else:
                    if not utterances and not ids and not item.get("all"):
                        raise ValueError("缺少问法或场景编号")
                    item["utterances"] = utterances
                    keys = [(scope, q, () if recall else ids) for q in utterances or [""] for scope in libraries]
                jobs.append((index, item, keys, ids))
            except ERRORS as exc:
                errors.append({"index": index, "error": str(exc)})

        found = self.searches([k for _, _, keys, _ in jobs for k in keys], self.params)
        for index, item, keys, ids in jobs:
            item["searches"] = []
            for key in keys:
                search = dict(found[key])
                if item.get("special_event") == PRODUCT_LINK_EVENT:
                    hits = [s for s in search["candidates"] if event_scene(s, item)
                            and (not ids or int(s["id"]) in ids)]
                    search.update(candidates=hits, method="scene_id_readback", utterance=PRODUCT_LINK_PLACEHOLDER)
                    if len(hits) == 1:
                        search.update(scene_id=hits[0]["id"], verified=True)
                    elif not search.get("error"):
                        search["error"] = f"找到 {len(hits)} 个符合定义的商品链接场景，请核对编号或 event_title"
                elif recall and ids:
                    search["matched_scene_ids"] = [s["id"] for s in search["candidates"] if int(s["id"]) in ids]
                    search["recalled"] = None if search.get("error") else bool(search["matched_scene_ids"])
                if search.get("error"):
                    errors.append({"index": index, "scope": key[0], "utterance": key[1], "error": search["error"]})
                item["searches"].append(search)
            items.append(item)
        bindings, issues = self.resolve([key for item in items for key in item["product_ids"]])
        errors.extend({"product_id": key, "error": reason} for key, reason in issues.items())
        errors.extend(source.get("errors") or [])
        result = {"schema_version": 1, "context": self.context, "base_url": self.context["base_url"],
                  "shop": {"shop_id": self.shop.id, "name": self.shop.name, "platform": self.shop.platform},
                  "customer_id": self.context.get("customer_id"), "intents_sha256": digest(intents),
                  "product_bindings": bindings, "items": items, "errors": errors, "warnings": warnings}
        if source.get("source_sha256"):
            result["source_sha256"] = source["source_sha256"]
        if capabilities:
            try:
                result["capabilities"] = self.capabilities()
            except ERRORS as exc:
                warnings.append({"message": f"知识库能力查询未完成，{exc}"})
        result["summary"] = {"intents": len(items), "searches": sum(len(i["searches"]) for i in items),
                             "errors": len(errors), "products": len(bindings)}
        return result
