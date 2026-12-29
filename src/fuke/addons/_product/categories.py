"""分类读写。saveCategory 接收分类下的完整后台商品编号集合。"""
from .._goods_catalog import Catalog
from .batch import batch, mutate
from .shop import FAILURES


def sequence(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def one(rows, label):
    if len(rows) > 1:
        raise ValueError(f"{label} 匹配多条，请补充编号")
    return rows[0] if rows else None


def members(row):
    ids = list(dict.fromkeys(map(str, row.get("commodity_ids") or [])))
    if int(row.get("commodity_num", len(ids))) != len(ids):
        raise ValueError("分类商品数与返回的编号数量不符")
    return ids


def categories(shop, search="", errors=None):
    params = {"key_words": search}
    for page in shop.pages(f"getCategoryList/{shop.shop.id}", params, "GET", errors):
        for row in page:
            yield {**row, "category_name": row.get("category_name", row.get("name"))}


def listing(shop, args):
    records, errors = [], []
    try:
        if args.action == "options":
            data = shop._data("GET", f"/commodity/getCategoryOptions/{shop.shop.id}",
                              query={"ids": ",".join(map(str, args.category_id or []))})
            records = data if isinstance(data, list) else data.get("list") or []
        else:
            for item in categories(shop, args.search, errors):
                if not args.category_id or item["id"] in args.category_id:
                    records.append(item)
                    try:
                        members(item)
                    except FAILURES as exc:
                        errors.append({"id": item["id"], "error": str(exc)})
    except FAILURES as exc:
        errors.append({"error": str(exc)})
    return {"context": shop.context, "records": records, "errors": errors,
            "summary": {"total": len(records), "errors": len(errors)}}


def product_ids(shop, op, catalog):
    locators = [{"id": item} for item in sequence(op.get("commodity_ids"))]
    where = {k: op[k] for k in ("id", "c_id", "link") if op.get(k)}
    if op.get("commodity_id"):
        where["id"] = op["commodity_id"]
    if where:
        locators.append(where)
    for field in ("c_id", "link"):
        locators.extend({field: key} for key in sequence(op.get(field + "s")))
    locators.extend(sequence(op.get("goods")))
    return list(dict.fromkeys(str(shop.lookup(locator, catalog)["id"]) for locator in locators))


def execute(shop, args, items):
    snapshot = shop.goods() if any(any(k in op for k in (
        "id", "commodity_id", "commodity_ids", "c_id", "c_ids", "link", "links", "goods")) for op in items) else []
    catalog = Catalog(snapshot)

    def process(op, result):
        action = op["action"]
        if action not in ("save", "create", "bind", "unbind", "replace", "update", "delete"):
            raise ValueError("请指定分类操作 create、bind、unbind、replace、update、delete 或 save")
        key = op.get("category_id")
        name = op.get("category_name") or op.get("name") or op.get("category")
        if not key and not name:
            raise ValueError("缺少分类编号或名称")
        def find():
            rows = categories(shop, "" if key else name)
            return one([r for r in rows if (str(r["id"]) == str(key) if key else r["category_name"] == name)],
                       "商品分类")
        before = find()
        if not before and (key or action in ("unbind", "update")):
            raise ValueError("没有找到原分类")
        old = members(before or {})
        if action == "delete":
            if not before:
                raise ValueError("未在本店找到对应的商品分类")
            result.update(category_id=before["id"], category_name=before["category_name"], previous_ids=old)
            mutate(result, lambda: shop._data("DELETE", f"/commodity/deleteCategory/{int(before['id'])}"))
            if shop.poll(find, lambda row: row is None) is not None:
                raise ValueError("回读时仍存在该分类")
            return
        supplied = product_ids(shop, op, catalog)
        new_name = op.get("new_name") or name or before["category_name"]
        if before and action == "create" and set(supplied) - set(old):
            raise ValueError("同名分类已存在但成员不同，增加成员可用 bind")
        if action == "unbind":
            expected = [x for x in old if x not in supplied]
        elif action == "replace" or (action == "save" and "commodity_ids" in op):
            expected = supplied
        else:
            expected = list(dict.fromkeys(old + supplied))
        if action == "replace" and not supplied and not any(k in op for k in ("commodity_ids", "goods", "c_ids")):
            raise ValueError("替换为空集合时可传 commodity_ids 空数组")
        if action in ("bind", "unbind") and not supplied:
            raise ValueError("请指定要绑定或移除的商品")
        result.update(category_name=new_name, previous_ids=old, commodity_ids=expected)
        if before and set(old) == set(expected) and new_name == before["category_name"]:
            result.update(category_id=before["id"])
            return
        body = dict(category_id=before["id"] if before else 0,
                    category_name=new_name, commodity_ids=expected)
        mutate(result, lambda: shop.post("saveCategory", **body))
        def matches(row):
            return bool(row and row["category_name"] == new_name and set(members(row)) == set(expected))
        after = shop.poll(find, matches)
        if not matches(after):
            result.update(record=after)
            raise ValueError("分类名称或绑定集合未回读一致")
        result["category_id"] = after["id"]
        if set(old) != set(expected):
            result["status"] = "pending"

    def group(op):
        return str(op.get("category_id") or op.get("category_name") or op.get("name") or op.get("category"))

    report = batch(shop, args, items, process, errors=snapshot.get("errors", []) if snapshot else [],
                   workers=args.write_workers or 1, group_by=group)
    changed = [r for r in report["results"] if r["status"] == "pending"]
    if not changed:
        return report
    # Check the final state of all changed categories with one shop read per pass.
    final = {str(r["category_id"]): set(r["commodity_ids"]) for r in changed}
    touched = {i for r in changed for i in set(r["previous_ids"]) ^ set(r["commodity_ids"])}

    def category_ids(row):
        return {str(v.get("id") if isinstance(v, dict) else v) for v in row.get("category") or []}

    prior = {str(row["id"]): category_ids(row) for row, _, _ in catalog.rows if "category" in row}

    def reverse_check():
        current = shop.goods()
        observed = {str(row["id"]): category_ids(row) for row in current["records"] if "category" in row}
        wrong = set()
        for identifier in touched & observed.keys():
            actual = observed[identifier]
            intended = {k for k, members in final.items() if identifier in members}
            if actual & final.keys() != intended:
                wrong.add(identifier)
            if identifier in prior and actual - final.keys() != prior[identifier] - final.keys():
                wrong.add(identifier)
        return touched - observed.keys(), wrong, current["errors"]

    missing, wrong, issues = shop.poll(reverse_check, lambda value: not any(value))
    report["errors"].extend(issues)
    for r in changed:
        affected = set(r["previous_ids"]) ^ set(r["commodity_ids"])
        r["reverse_check"] = {"missing": sorted(affected & missing), "different": sorted(affected & wrong)}
        if affected & (missing | wrong):
            r.update(status="unverified", error="分类已保存，商品侧的分类标记未全部核实")
            report["errors"].append({"index": r["index"], "error": r["error"]})
        else:
            r["status"] = "verified"
        report["summary"][r["status"]] += 1
    report["summary"]["errors"] = len(report["errors"])
    return report
