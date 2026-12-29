"""商品接口，共用主程序会话。读请求可以重试，变更请求只发一次。"""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import json
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

from ...knowledge.common import ExportError, without_secrets
from ...knowledge.fuke_client import FukeClient, AuthenticationError
from .._goods_init_online import ShopReader
from .._goods_catalog import Catalog, canonical_ids

FAILURES = (ExportError, ValueError, OSError, HTTPException, RuntimeError, TypeError, KeyError, AttributeError)
FILTERS = dict(sort_type=1, status=0, size_chart_bind=0, template_bind=0, knowledge_limit_status=0,
               category_bind=0, category_id=0, category_bind_ids=[])
WRITES = {"createCommodity", "updateCommodity", "saveCategory", "createCommodityTemplate",
          "updateCommodityTemplate", "replaceCommodityTemplate", "batchReplaceCommoditySupplementTemplates",
          "createAndBindSupplementTemplate", "deleteCommodityTemplate"}


def checked(response):
    if not isinstance(response, dict) or not ("code" in response or "status_code" in response):
        raise ExportError("福客没有返回业务状态")
    for key in ("status_code", "code"):
        if key in response and str(response[key]) not in ("0", "200"):
            status = str(response[key])
            raise ExportError("福客未确认操作成功，业务码 " + (status if status.isdigit() else "未知"))
    return response.get("data")


class ProductClient(FukeClient):
    """Use the core authenticated opener without the export client's automatic write retries."""
    def _request(self, method, path, *, body=None, **kwargs):
        if method != "DELETE" and not (method == "POST" and path.rsplit("/", 1)[-1] in WRITES):
            return super()._request(method, path, body=body, **kwargs)
        if not self._token:
            raise AuthenticationError("当前会话已失效")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        request = Request(self.base_url + path, data=data, method=method,
                          headers={"x-token": self._token, "Content-Type": "application/json; charset=utf-8"})
        try:
            with self._open(request) as response:
                result = json.load(response)
        except HTTPError as exc:
            exc.close()
            raise ExportError(f"福客写入响应 HTTP {exc.code}") from None
        except (HTTPException, OSError, ValueError) as exc:
            raise ExportError(f"未取得有效写入回执（{type(exc).__name__}）") from None
        checked(result)
        return result


def parallel(function, items, workers):
    if workers == 1:
        yield from map(function, items)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            yield from pool.map(function, items)


def context_matches(current, previous):
    if previous.get("origin") and current.get("base_url"):
        old, new = urlsplit(previous["origin"]), urlsplit(current["base_url"])
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            raise ValueError("文件来自不同的服务环境")
    for name in ("shop_id", "platform", "base_url", "user_id", "shop_owner_id"):
        if name in current and name in previous and str(current[name]) != str(previous[name]):
            raise ValueError(f"文件中的 {name} 与当前店铺、账号或环境不一致")


class ProductShop(ShopReader):
    def __init__(self, args):
        super().__init__(args, client_type=ProductClient)
        self.workers = args.read_workers
        self.retries = args.read_retries
        self.timeout = args.timeout
        for field in ("user_id", "shop_owner_id"):
            value = getattr(self.client, field, None)
            if isinstance(value, (str, int)):
                self.context[field] = value
        name = getattr(self.client, "username", None)
        self.operator = name if isinstance(name, str) else ""

    def _data(self, method, path, body=None, **kwargs):
        response = self.client._request(method, path, body=body, **kwargs)
        return without_secrets(checked(response))

    def post(self, route, **body):
        return self._data("POST", "/commodity/" + route, {**body, "shop_id": self.shop.id})

    def pages(self, route, params, method="POST", errors=None):
        seen, page, offset = set(), 1, 0
        while True:
            for attempt in range(self.retries + 1):
                query = {**params, "page": page, "page_size": self.page_size}
                if method == "GET":
                    data = self._data("GET", "/commodity/" + route, query=query)
                else:
                    data = self.post(route, **query)
                if isinstance(data, list):
                    data = {"total": len(data), "list": data}
                if not isinstance(data, dict) or "list" not in data:
                    raise ValueError(f"{route} 第 {page} 页缺少列表")
                rows = data["list"] or []
                if "total" not in data and "count" not in data:
                    if errors is None:
                        raise ValueError(f"{route} 未返回分页总数")
                    errors.append({"error": f"{route} 未返回总数，无法确认是否读完整"})
                total = int(data.get("total", data.get("count", len(rows))))
                if not isinstance(rows, list):
                    raise ValueError(f"{route} 第 {page} 页内容异常")
                if rows or total <= offset:
                    break
                if attempt == self.retries:
                    raise ValueError(f"{route} 第 {page} 页为空，已读 {len(seen)}，共 {total}")
                time.sleep(0.2 * (attempt + 1))
            start = len(seen)
            valid = []
            for row in rows:
                key = str(row.get("id") or "") if isinstance(row, dict) else ""
                if not key or key in seen or (route != "getCommodityTemplateList"
                                               and str(row.get("shop_id", self.shop.id)) != str(self.shop.id)):
                    message = f"{route} 第 {page} 页有重复、缺编号或跨店记录"
                    if errors is None:
                        raise ValueError(message)
                    errors.append({"error": message})
                    continue
                seen.add(key)
                valid.append(row)
            yield valid
            offset += len(rows)
            if offset >= total or not rows or (len(seen) == start and all(
                    isinstance(row, dict) and str(row.get("id")) in seen for row in rows)):
                return
            page += 1

    def parse_identity(self, link):
        if link not in self.parsed:
            data = self.post("checkCIDsFormat", links=[link])
            if not isinstance(data, list) or len(data) != 1 or type(data[0]) not in (str, int) or not data[0]:
                raise ValueError("未能解析出唯一平台商品编号")
            self.parsed[link] = str(data[0])
        return self.parsed[link]

    def detail(self, row, fresh=False):
        if fresh:
            self.details.pop(row["id"], None)
        result = super().detail(row)
        if "last_7_daily_heat" in row:
            result["data"]["last_7_daily_heat"] = row["last_7_daily_heat"]
        return result

    def goods(self, search="", details=False, filters=None, *, picker=False, fresh=False):
        records, errors = [], []
        params = dict(cat_id=0, category_id=0, status=0) if picker else FILTERS
        route = "getShopAllCommodity" if picker else "getCommodityList"
        params = {**params, "search_name": search, **(filters or {})}

        def read(row):
            if not row.get("c_id") or str(row.get("shop_id")) != str(self.shop.id):
                return None, {"id": row["id"], "error": "商品缺少店铺或平台标识"}
            if details:
                try:
                    return self.detail(row, fresh), None
                except FAILURES as exc:
                    return row, {"id": row["id"], "error": str(exc)}
            return row, None

        try:
            for page in self.pages(route, params, errors=errors):
                for record, error in parallel(read, page, self.workers if details else 1):
                    if error:
                        errors.append(error)
                    if record:
                        records.append(record)
        except FAILURES as exc:
            errors.append({"error": str(exc)})
        return {"context": self.context, "records": records, "total": len(records), "search": search,
                "partial": bool(search or filters or errors), "errors": errors,
                "summary": {"total": len(records), "errors": len(errors)}}

    def lookup(self, op, catalog):
        op = canonical_ids(op)
        if op.get("link"):
            cid = self.parse_identity(op["link"])
            if op.get("c_id") and cid != self.parse_identity(op["c_id"]):
                raise ValueError("平台编号与链接不一致")
            op["c_id"] = cid
            del op["link"]
        elif op.get("c_id"):
            op["c_id"] = self.parse_identity(op["c_id"])
        row = catalog.locate(op)[0]
        if not row:
            raise ValueError("本店未找到对应商品")
        return row

    def current(self, cid, item_id=None):
        """Search is fuzzy. Only an exact identity is usable as a readback."""
        page = self.goods(str(cid))
        if page["errors"]:
            raise ValueError(page["errors"][0]["error"])
        where = {"c_id": str(cid)}
        if item_id is not None:
            where["id"] = item_id
        row = Catalog(page).locate(where)[0]
        return self.detail(row, fresh=True)["data"] if row else None

    def poll(self, read, matches):
        """Retry only reads. Keep the most recent actual value when there is a mismatch."""
        for attempt in range(self.retries + 1):
            if attempt:
                time.sleep(0.2 * attempt)
            try:
                value = read()
                if matches(value) or attempt == self.retries:
                    return value
            except FAILURES:
                if attempt == self.retries:
                    raise
