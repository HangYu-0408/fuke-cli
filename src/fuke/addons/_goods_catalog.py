"""本地目录和条件匹配，沿用商品助手 resolve 的型号边界和详情判断。"""
from collections import defaultdict
import hashlib
import json
import re
import unicodedata


VOLATILE = {"enabled_knowledge_char_count", "is_knowledge_over_limit", "last_7_daily_heat", "created_at", "updated_at", "updated_by"}


def canonical(value):
    if isinstance(value, dict):
        return {key: canonical(item) for key, item in value.items() if key not in VOLATILE}
    if isinstance(value, list):
        return [canonical(item) for item in value]
    return value


def fingerprint(value):
    return hashlib.sha256(json.dumps(canonical(value), ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


DEFAULT_NORMALIZERS = ("nfkc", "casefold", "dash")
NORMALIZERS = set(DEFAULT_NORMALIZERS) | {"compact_spaces"}


def normalize(value, transforms):
    text = str(value).strip()
    for transform in transforms:
        if transform == "nfkc":
            text = unicodedata.normalize("NFKC", text)
        elif transform == "casefold":
            text = text.casefold()
        elif transform == "dash":
            text = text.translate(str.maketrans({char: "-" for char in "‐‑‒–—−－"}))
        elif transform == "compact_spaces":
            text = re.sub(r"\s+", "", text)
    return text


def field_value(record, field):
    current = record
    for part in field.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current if isinstance(current, (str, int, float, bool)) else None


def condition_matches(actual, condition):
    transforms = condition.get("normalize", DEFAULT_NORMALIZERS)
    expected = normalize(condition["value"], transforms)
    actual = normalize(actual, transforms)
    mode = condition.get("op", "token")
    if mode == "exact":
        return actual == expected
    if mode == "contains":
        return expected in actual
    # A complete model may touch Chinese title text. Alphanumeric prefixes,
    # suffixes and separator-linked variants still belong to the identifier.
    pattern = (r"(?<![A-Za-z0-9])(?<![A-Za-z0-9][-_.])" + re.escape(expected)
               + r"(?![A-Za-z0-9]|[-_.][A-Za-z0-9])")
    return re.search(pattern, actual) is not None


def canonical_ids(row):
    result = dict(row)
    for alias in ("spuid", "SPU ID", "spu_id", "SPU_ID", "平台商品ID"):
        if alias in row and row[alias] not in ("", None):
            if result.get("c_id") not in (None, "") and str(result["c_id"]) != str(row[alias]):
                raise ValueError(f"{alias} 与 c_id 不一致")
            result["c_id"] = row[alias]
    for key in ("id", "c_id"):
        if key not in result or result[key] is None:
            continue
        value = result[key]
        if type(value) not in (int, str) or re.fullmatch(
                r"[+-]?(?:(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)", str(value).strip()):
            raise ValueError(f"{key} 疑似丢失精度，请提供原始编号文本")
        if key == "c_id":
            result[key] = str(value).strip()
    return result


class Catalog:
    def __init__(self, data):
        wrapper = data if isinstance(data, dict) else {}
        context = wrapper.get("context") or {}
        if not isinstance(context, dict):
            raise ValueError("商品目录的 context 应为对象")
        self.context = {k: context[k] for k in ("shop_id", "shop_name", "platform", "origin", "base_url", "user_id", "shop_owner_id")
                        if k in context}
        rows = wrapper.get("data", data)
        total = rows.get("total") if isinstance(rows, dict) else None
        if isinstance(rows, dict):
            rows = rows.get("records", rows.get("list", rows.get("items")))
        if not isinstance(rows, list):
            raise ValueError("商品目录需要 records 数组或商品列表")
        self.rows = []
        self.errors = []
        self.index = defaultdict(set)
        self.partial = bool(wrapper.get("partial") or wrapper.get("errors") or wrapper.get("search")
                            or (total is not None and str(total) != str(len(rows))))
        self.duplicate_ids = set()
        for i, entry in enumerate(rows):
            try:
                if not isinstance(entry, dict) or not isinstance(entry.get("data", entry), dict):
                    raise ValueError("商品记录应为对象")
                record = canonical_ids(entry.get("data", entry))
                for key in ("id", "c_id", "shop_id"):
                    if key in entry and str(entry[key]) != str(record.setdefault(key, entry[key])):
                        raise ValueError(f"目录和详情的 {key} 不一致")
                if ("shop_id" in self.context and "shop_id" in record
                        and str(record["shop_id"]) != str(self.context["shop_id"])):
                    raise ValueError("记录的店铺与目录不一致")
                if not any(record.get(k) for k in ("id", "c_id", "link")):
                    raise ValueError("缺少 id、平台商品 ID 或链接")
                if record.get("id") and self.index["id", str(record["id"])]:
                    self.duplicate_ids.add(str(record["id"]))
                    raise ValueError("重复的后台商品 ID")
                for key in ("id", "c_id", "link"):
                    if record.get(key):
                        self.index[key, str(record[key])].add(len(self.rows))
                detailed = "data" in entry or bool(record.get("info") or record.get("web_info"))
                self.rows.append((record, entry.get("snapshot_hash"), detailed))
            except ValueError as exc:
                self.errors.append({"index": i, "error": str(exc)})
                self.partial = True

    def locate(self, op):
        matches = []
        for key in ("id", "c_id", "link"):
            if not op.get(key):
                continue
            hit = self.index.get((key, str(op[key])), set())
            if key == "link" and not hit:
                raise ValueError("目录中没有相同链接，请提供已解析的平台商品 ID 或使用在线解析")
            if hit or key != "link":
                matches.append(hit)
        if not matches:
            raise ValueError("缺少商品 ID 或链接")
        common = set.intersection(*matches)
        if not common and any(matches):
            raise ValueError("给出的商品标识指向不同记录")
        if len(common) > 1:
            raise ValueError("目录匹配多条商品，请补充后台 ID")
        if not common:
            return None, None, False
        row = self.rows[common.pop()]
        if str(row[0].get("id")) in self.duplicate_ids:
            raise ValueError("该商品的后台 ID 在目录中重复，无法区分")
        return row


def _conditions(item):
    conditions = item.get("where")
    if not isinstance(conditions, list) or not conditions:
        raise ValueError("请用 where 指定匹配字段和值")
    for condition in conditions:
        if not isinstance(condition, dict) or not isinstance(condition.get("field"), str) or not condition["field"]:
            raise ValueError("请指定要匹配的字段 field")
        if condition.get("op", "token") not in ("token", "exact", "contains"):
            raise ValueError("匹配方式可用 token、exact 或 contains")
        transforms = condition.get("normalize", DEFAULT_NORMALIZERS)
        if not isinstance(transforms, (list, tuple)) or any(n not in NORMALIZERS for n in transforms):
            raise ValueError("未知的匹配预处理方式")
        if condition.get("value") is None or not normalize(condition["value"], transforms):
            raise ValueError("请指定有效的检索值 value")
    return conditions


def _match(catalog, item):
    conditions = _conditions(item)
    candidates, pending = [], []
    for record, snapshot, detailed in catalog.rows:
        evidence, missing = [], []
        for condition in conditions:
            field = condition["field"]
            actual = field_value(record, field)
            if actual is None or (not detailed and field in {"info", "web_info"} and not actual):
                missing.append(field)
            elif not condition_matches(actual, condition):
                break
            else:
                evidence.append({"field": field, "actual": actual})
        else:
            identity = {k: record[k] for k in ("id", "c_id", "name", "link") if k in record}
            if missing:
                pending.append({**identity, "missing_fields": missing})
            else:
                if snapshot:
                    identity["snapshot_hash"] = snapshot
                candidates.append({**identity, "evidence": evidence})
    status = ("incomplete_catalog" if pending or catalog.partial else "unique" if len(candidates) == 1
              else "ambiguous" if candidates else "not_found")
    result = {"key": item.get("key"), "source": item.get("source"), "where": conditions,
              "status": status, "candidates": candidates}
    if status == "unique":
        result["target"] = candidates[0]
    if pending:
        result["pending"] = pending
    return result


def resolve(catalog, items):
    if not isinstance(catalog, Catalog):
        catalog = Catalog(catalog)
    if not isinstance(items, list):
        raise ValueError("匹配输入应为 items 数组")
    results, errors, by_target = [], list(catalog.errors), defaultdict(list)
    for index, item in enumerate(items):
        try:
            if not isinstance(item, dict):
                raise ValueError("每个匹配请求应包含 where 条件")
            result = {"index": index, **_match(catalog, item)}
            if "target" in result:
                t = result["target"]
                key = next((k, t[k]) for k in ("id", "c_id", "link") if t.get(k))
                by_target[key].append(
                    {k: result[k] for k in ("index", "key", "source")})
            results.append(result)
        except (ValueError, TypeError) as exc:
            errors.append({"index": index, "error": str(exc)})
    shared = [{field: key, "items": group} for (field, key), group in by_target.items() if len(group) > 1]
    summary = {s: sum(r["status"] == s for r in results)
               for s in ("unique", "ambiguous", "not_found", "incomplete_catalog")}
    return {"context": catalog.context, "catalog_total": len(catalog.rows), "partial": catalog.partial, "results": results,
            "shared_targets": shared, "errors": errors, "summary": {**summary, "errors": len(errors)}}
