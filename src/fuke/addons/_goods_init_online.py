"""Read-only shop operations. Identity, transport and shop selection belong to core."""
from ..knowledge.common import ExportError, without_secrets
from ._goods_catalog import fingerprint


def shop_options(parser, page_size):
    options = parser.add_argument_group("在线店铺（沿用 fuke 登录）")
    options.add_argument("--shop", "--shop-name", help="店铺名称")
    options.add_argument("--shop-id", type=int, help="店铺编号")
    options.add_argument("--platform", help="平台")
    options.add_argument("--customer", "--responsible", help="员工代查时的客户负责人")
    options.add_argument("--customer-id", type=int, help="客户主账号编号")
    options.add_argument("--role", "--type", choices=["center", "admin"])
    options.add_argument("--profile", help="登录别名")
    options.add_argument("--env", help="环境名称或服务前缀")
    options.add_argument("--base-url", "--origin", help="服务地址")
    options.add_argument("--api-version", help="接口版本")
    options.add_argument("--home", help="fuke 配置目录")
    options.add_argument("--timeout", type=float, default=60)
    options.add_argument("--page-size", type=int, default=page_size)


class ShopReader:
    def __init__(self, args, *, client_type=None):
        from ..accounts import shop_client
        from ..state import Context

        ctx = Context(args)
        options = {"client_type": client_type} if client_type is not None else {}
        self.client = shop_client(ctx, args.customer_id, args.customer, **options)
        self.shop = self.client.select_shop(args.shop, args.platform, args.shop_id)
        self.page_size = args.page_size
        self.parsed = {}
        self.details = {}
        self.context = {"base_url": ctx.url, "shop_id": self.shop.id,
                        "shop_name": self.shop.name, "platform": self.shop.platform}

    def _data(self, method, path, body=None):
        # The shared client checks both code and status_code before returning.
        response = self.client._request(method, path, body=body)
        return without_secrets(response.get("data"))

    def _pages(self, path, filters):
        page, count = 1, 0
        seen = set()
        while True:
            data = self._data("POST", path, {**filters, "shop_id": self.shop.id,
                                             "page": page, "page_size": self.page_size})
            if not isinstance(data, dict) or "total" not in data or "list" not in data:
                raise ValueError(f"第 {page} 页未返回完整的列表和总数")
            total, rows = int(data["total"]), data["list"]
            if rows is None and total == 0:
                return
            if not isinstance(rows, list) or (not rows and count < total):
                raise ValueError(f"第 {page} 页异常，已读 {count} 条，共 {total} 条")
            for row in rows:
                if not isinstance(row, dict) or not row.get("id") or row["id"] in seen:
                    raise ValueError(f"第 {page} 页有重复或缺少编号的记录")
                if row.get("shop_id") and str(row["shop_id"]) != str(self.shop.id):
                    raise ValueError(f"第 {page} 页存在其他店铺记录")
                seen.add(row["id"])
                yield row
            count += len(rows)
            if count >= total:
                return
            page += 1

    def parse_identity(self, link):
        if link in self.parsed:
            return self.parsed[link]
        data = self._data("POST", "/commodity/checkCIDsFormat", {"shop_id": self.shop.id, "links": [link]})
        if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], str) or not data[0]:
            raise ValueError("服务未解析出唯一的平台商品 ID")
        self.parsed[link] = data[0]
        return data[0]

    def detail(self, row):
        if row["id"] in self.details:
            return self.details[row["id"]]
        record = self._data("GET", f"/commodity/getCommodityById/{int(row['id'])}")
        if not isinstance(record, dict) or any(str(record.get(k)) != str(row[k]) for k in ("id", "c_id", "shop_id")):
            raise ValueError("商品详情与列表标识不一致")
        guards = ("is_ai", "category", "size_chart", "status", "template_bind_source")
        record["_list_guard"] = {k: row[k] for k in guards if k in row}
        result = {"id": row["id"], "c_id": row["c_id"], "snapshot_hash": fingerprint(record), "data": record}
        self.details[row["id"]] = result
        return result

    def goods(self, search="", details=False):
        filters = {"search_name": search, "sort_type": 1, "status": 0, "size_chart_bind": 0,
                   "template_bind": 0, "knowledge_limit_status": 0, "category_bind": 0,
                   "category_id": 0, "category_bind_ids": []}
        records, errors = [], []
        try:
            for row in self._pages("/commodity/getCommodityList", filters):
                if not row.get("c_id") or str(row.get("shop_id")) != str(self.shop.id):
                    errors.append({"id": row["id"], "error": "商品缺少店铺或平台标识"})
                    continue
                if details:
                    try:
                        row = self.detail(row)
                    except (ExportError, ValueError, TypeError) as exc:
                        errors.append({"id": row["id"], "error": str(exc)})
                records.append(row)
        except (ExportError, ValueError, TypeError) as exc:
            errors.append({"error": str(exc)})
        summary = {"total": len(records), "errors": len(errors)}
        return {"context": self.context, "total": len(records), "records": records,
                "search": search, "summary": summary, "errors": errors}

    def retrieve(self, intents, scopes):
        filters = {"category_id": 0, "seven_consultation_sort": -1, "update_sort": 0,
                   "knowledge_types": [], "search_title": "", "search_content": "", "search_question": "",
                   "c_id": "", "filter_goods_ids": [], "filter_category_ids": [], "filter_sub_order_type_list": [],
                   "filter_step_order_status": 255, "filter_time_liness_id": 0, "filter_time_liness_type": 255,
                   "merchant_relation_type": 255, "filter_count": 0}
        items, errors, cache = [], [], {}
        for index, intent in enumerate(intents):
            if not isinstance(intent, dict):
                errors.append({"index": index, "error": "检索项需要提供问法或场景编号"})
                continue
            utterances = intent.get("utterances") or []
            if isinstance(utterances, str):
                utterances = [utterances]
            ids = intent.get("scene_ids") or []
            if isinstance(ids, (int, str)):
                ids = [ids]
            if (not isinstance(utterances, list) or not all(isinstance(q, str) and q.strip() for q in utterances)
                    or not isinstance(ids, list) or not all(isinstance(i, (int, str)) for i in ids)):
                errors.append({"index": index, "error": "问法应为文本，场景编号应为数字或文本"})
                continue
            searches = []
            if not utterances and not ids:
                errors.append({"index": index, "error": "缺少问法或场景编号"})
            for text in dict.fromkeys(utterances or ([""] if ids else [])):
                for scope in scopes:
                    params = {**filters, "search_qa_ids": ids, "industry_system_type": scope, "regex_content": text}
                    key = (scope, text, tuple(ids))
                    search = {"scope": scope, "utterance": text, "candidates": []}
                    if key not in cache:
                        try:
                            search["candidates"].extend(self._pages("/kb/getData", params))
                            cache[key] = search["candidates"]
                        except (ExportError, TypeError, ValueError) as exc:
                            search["error"] = str(exc)
                            errors.append({"index": index, "scope": scope, "utterance": text, "error": str(exc)})
                    else:
                        search["candidates"] = cache[key]
                    searches.append(search)
            items.append({**intent, "searches": searches})
        return {"context": self.context, "items": items, "errors": errors,
                "summary": {"intents": len(items), "searches": sum(len(i["searches"]) for i in items),
                            "errors": len(errors)}}
