"""标准模板和补充模板，含自动绑定、共享关系、误绑恢复及独立回读。"""
from collections import Counter
from copy import deepcopy

from .._goods_catalog import Catalog, fingerprint
from .._goods_media import MARKER
from .batch import batch, mutate
from .categories import one, sequence
from .fields import differences, payload
from .shop import FAILURES, parallel

FIELDS = ("name", "information", "web_information", "template_type", "merchant_codes", "auto_bind_enabled")
EDIT = ("create", "update", "auto-bind", "detail", "relations", "delete")
LINK = ("bind", "unbind", "restore", "supplements", "add", "remove", "replace", "create-and-bind", "audit")


def templates(shop, kind, name="", errors=None):
    for page in shop.pages("getCommodityTemplateList", {"template_type": kind, "name": name}, errors=errors):
        yield from page


def detail(shop, tid):
    record = shop._data("GET", f"/commodity/getTempInfoByTempId/{int(tid)}")
    if not isinstance(record, dict) or str(record.get("id")) != str(tid):
        raise ValueError("模板详情与所查编号不一致")
    return record


def listing(shop, args):
    errors, records = [], []
    def read(row):
        try:
            return detail(shop, row["id"]), None
        except FAILURES as exc:
            return row, {"id": row["id"], "error": str(exc)}
    for kind in args.template_type or (1, 2):
        try:
            params = {"template_type": kind, "name": args.search}
            for page in shop.pages("getCommodityTemplateList", params, errors=errors):
                if args.details:
                    for record, error in parallel(read, page, shop.workers):
                        records.append(record)
                        if error:
                            errors.append(error)
                else:
                    records.extend(page)
        except FAILURES as exc:
            errors.append({"template_type": kind, "error": str(exc)})
    return {"context": shop.context, "records": records, "errors": errors,
            "summary": {"total": len(records), "errors": len(errors)}}


def supplement_rows(data):
    if isinstance(data, dict):
        rows = next((data[k] for k in ("list", "items", "templates", "supplement_templates")
                     if isinstance(data.get(k), list)), None)
        if rows is None and data.get("count") == 0:
            rows = []
        if rows is None or int(data.get("count", len(rows))) != len(rows):
            raise ValueError("补充模板列表与数量不一致")
        return rows
    if not isinstance(data, list):
        raise ValueError("未返回补充模板列表")
    return data


def template_ids(data):
    return [int(row.get("id", row.get("template_id")) if isinstance(row, dict) else row)
            for row in supplement_rows(data)]


def compare(template, body):
    if not template:
        return ["template_not_found"]
    diff = []
    for key in FIELDS:
        if key not in body:
            continue
        old, new = template.get(key), body[key]
        if key == "merchant_codes":
            old, new = Counter(map(str, old or [])), Counter(map(str, new or []))
        if old != new:
            diff.append(key)
    return diff


def exact(shop, kind, name):
    row = one([t for t in templates(shop, kind, name) if t.get("name") == name], "同名模板")
    return detail(shop, row["id"]) if row else None


def edit(shop, op, result, catalog):
    action = op["action"]
    tid = op.get("template_id") or op.get("id")
    if action == "create":
        if not op.get("name") or "information" not in op:
            raise ValueError("新建模板需要名称和正文")
        body = {"merchant_codes": [], "auto_bind_enabled": False, "template_type": 1}
        body.update({k: op[k] for k in FIELDS if k in op})
        before = exact(shop, body["template_type"], body["name"])
        if before and compare(before, body):
            raise ValueError("同名同类型模板已经存在，内容不同")
    else:
        if tid is None:
            raise ValueError("缺少模板编号 template_id")
        before = detail(shop, tid)
        body = {k: before[k] for k in FIELDS if k in before}
        body["merchant_codes"] = body.get("merchant_codes") or []
        if action == "auto-bind" and "auto_bind_enabled" not in op:
            raise ValueError("请指定自动绑定开关 auto_bind_enabled")
        body.update({k: op[k] for k in FIELDS if k in op})
        body["id"] = before["id"]
    if before:
        result.update(template_id=before["id"], before_hash=fingerprint(before))
    if action in ("detail", "relations"):
        result.update(status="verified", record=before, snapshot_hash=fingerprint(before))
        if action == "relations":
            related = before.get("related_commodity_ids") or []
            if int(before.get("related_commodity_count", len(related))) != len(set(related)):
                raise ValueError("模板引用数量与关联商品编号不符")
            visible = {str(row["id"]) for row, _, _ in catalog.rows}
            result["visible_ids"] = [i for i in related if str(i) in visible]
            result["outside_or_not_visible"] = [i for i in related if str(i) not in visible]
        return
    if any(MARKER.search(str(v)) for v in body.values()):
        raise ValueError("模板中仍有未上传素材")
    if before and not compare(before, body):
        result["record"] = before
        return
    if op.get("expected_hash") and op["expected_hash"] != fingerprint(before):
        raise ValueError("模板已变动，未覆盖")
    if action == "create":
        data = mutate(result, lambda: shop.post("createCommodityTemplate", **body))
        tid = data.get("id") if isinstance(data, dict) else None
    else:
        result["before"] = before
        mutate(result, lambda: shop.post("updateCommodityTemplate", **body))
    def read():
        return detail(shop, tid) if tid else exact(shop, body["template_type"], body["name"])
    actual = shop.poll(read, lambda t: not compare(t, body))
    result.update(record=actual, mismatches=compare(actual, body))
    if result["mismatches"]:
        raise ValueError("模板回读未确认 " + "、".join(result["mismatches"]))
    result.update(template_id=actual["id"], snapshot_hash=fingerprint(actual))


def bind(shop, op, result, catalog):
    action = op["action"]
    where = {k: op[k] for k in ("id", "c_id", "link") if op.get(k)}
    if op.get("commodity_id"):
        where["id"] = op["commodity_id"]
    row = shop.lookup(where, catalog)
    before = shop.detail(row, fresh=True)["data"]
    cid, item_id = before["c_id"], before["id"]
    original = int(before.get("template_id") or 0)
    result.update(id=item_id, c_id=cid, old_template_id=original, before_hash=fingerprint(before))
    if op.get("expected_hash") and op["expected_hash"] != result["before_hash"]:
        raise ValueError("原商品已变动，未覆盖")
    def supplements():
        return supplement_rows(shop.post("getCommoditySupplementTemplates", commodity_id=item_id))

    supplement_keys = ("selected_template_ids", "supplement_ids", "add_ids", "remove_ids")
    use_supp = action in ("supplements", "add", "remove", "replace", "create-and-bind", "audit") or any(
        k in op for k in supplement_keys)
    previous = supplements() if use_supp else before.get("supplement_templates") or []
    current_ids = template_ids(previous)
    result["previous_supplement_ids"] = current_ids
    if action in ("supplements", "audit"):
        result.update(status="verified", record=before, supplements=previous, template_id=original)
        if "supplement_templates" in before and set(template_ids(before["supplement_templates"] or [])) != set(current_ids):
            result["status"] = "unverified"
            raise ValueError("详情和关联查询的补充模板不同")
        if action == "audit" and original:
            main = detail(shop, original)
            result["related_commodity_ids"] = main.get("related_commodity_ids")
            if "related_commodity_ids" in main and str(item_id) not in set(map(str, main["related_commodity_ids"] or [])):
                result["status"] = "unverified"
                raise ValueError("模板侧未查到当前商品")
        return

    desired = original
    if action == "unbind":
        desired = 0
    elif action == "restore":
        desired = int(op.get("old_template_id", op.get("template_id")))
        if original not in (desired, int(op.get("new_template_id", original))):
            raise ValueError("当前绑定已经再次变动，未恢复")
    elif action == "bind":
        if op.get("template_id") is None and not use_supp:
            raise ValueError("请提供标准模板编号或补充模板集合")
        desired = int(op.get("template_id", original))
    result["new_template_id"] = desired
    expected = list(current_ids)
    if action == "create-and-bind":
        if not op.get("name") or "information" not in op:
            raise ValueError("请指定补充模板名称和正文")
        fields = {k: op[k] for k in ("name", "information", "web_information")}
        existing = exact(shop, 2, op["name"])
        if existing and compare(existing, fields):
            raise ValueError("同名补充模板内容不一致")
        if not existing:
            mutate(result, lambda: shop.post("createAndBindSupplementTemplate", commodity_id=item_id, **fields))
            existing = shop.poll(lambda: exact(shop, 2, op["name"]), lambda t: not compare(t, fields))
            if compare(existing, fields):
                raise ValueError("尚未确认新建的补充模板")
        if existing["id"] not in expected:
            expected.append(existing["id"])
        result["created_or_reused_id"] = existing["id"]
    else:
        supplied = op.get("selected_template_ids", op.get("supplement_ids"))
        if action in ("add", "remove", "replace") and supplied is None:
            supplied = op.get("template_ids", op.get("template_id"))
            if supplied is None:
                raise ValueError("请提供补充模板编号")
        if supplied is not None:
            values = list(map(int, sequence(supplied)))
            if action == "add":
                expected += values
            elif action == "remove":
                expected = [i for i in expected if i not in values]
            else:
                expected = values
        expected += list(map(int, sequence(op.get("add_ids"))))
        remove = set(map(int, sequence(op.get("remove_ids"))))
        expected = list(dict.fromkeys(i for i in expected if i not in remove))

    if desired != original:
        if desired:
            mutate(result, lambda: shop.post("replaceCommodityTemplate", commodity_id=item_id, template_id=desired))
        else:
            body = payload(before, {"template_id": 0}, shop, cid)
            mutate(result, lambda: shop.post("updateCommodity", **body))
        now = shop.poll(lambda: shop.current(cid, item_id), lambda d: d and d.get("template_id") == desired)
        if not now or now.get("template_id") != desired:
            raise ValueError("标准模板未回读一致")
        result["main_verified"] = True
    result["supplement_ids"] = expected
    if set(expected) != set(current_ids) and not (action == "create-and-bind" and result.get("attempted")):
        mutate(result, lambda: shop.post("batchReplaceCommoditySupplementTemplates",
                                         commodity_ids=[item_id], selected_template_ids=expected))
    if use_supp:
        after_ids = shop.poll(lambda: template_ids(supplements()), lambda ids: set(ids) == set(expected))
        if set(after_ids) != set(expected):
            result["actual_supplement_ids"] = after_ids
            raise ValueError("补充模板关联查询与目标不同")
    def matches(record):
        return (record and int(record.get("template_id") or 0) == desired and
                ("supplement_templates" not in record or
                 set(template_ids(record["supplement_templates"] or [])) == set(expected)))
    after = shop.poll(lambda: shop.current(cid, item_id), matches)
    if not matches(after):
        raise ValueError("商品侧模板详情未回读一致")
    stable = deepcopy(before)
    stable.pop("supplement_templates", None)
    mismatch = differences(after, {"template_id": desired}, stable)
    if mismatch:
        result["mismatches"] = mismatch
        raise ValueError("关联后商品其他字段发生变化")
    result.update(template_id=desired, snapshot_hash=fingerprint(after))


def binding_changes(before, after):
    old = {r["id"]: r for r in before["records"]}
    return [{"id": r["id"], "c_id": r["c_id"], "old_template_id": old[r["id"]].get("template_id") or 0,
             "new_template_id": r.get("template_id") or 0}
            for r in after["records"] if r["id"] in old and (r.get("template_id") or 0)
            != (old[r["id"]].get("template_id") or 0)]


def execute(shop, args, items, errors, warnings):
    actions = {item.get("action") for item in items}
    audit = args.audit_bindings or "auto-bind" in actions
    snapshot = shop.goods() if audit or actions.intersection((*LINK, "relations")) else None
    catalog = Catalog(snapshot) if snapshot else None
    if snapshot:
        errors.extend(snapshot["errors"])

    def process(op, result):
        if op["action"] == "delete":
            tid = str(op.get("template_id") or op.get("id") or "")
            if not tid:
                raise ValueError("请提供模板编号 --template-id")
            def find():
                return next((r for k in (1, 2) for r in templates(shop, k)
                             if str(r["id"]) == tid), None)
            before = find()
            if not before:
                raise ValueError("在本店没有找到该模板")
            result.update(template_id=tid, name=before.get("name"))
            mutate(result, lambda: shop.post("deleteCommodityTemplate", id=int(tid)))
            if shop.poll(find, lambda row: row is None) is not None:
                raise ValueError("回读时仍存在该模板")
        elif op["action"] in EDIT:
            edit(shop, op, result, catalog)
        elif op["action"] in LINK:
            bind(shop, op, result, catalog)
        else:
            raise ValueError("未知模板操作，请用 template --help 查看")
    def group(item):
        if item["action"] == "create":
            return "name", str(item.get("template_type", 1)), str(item.get("name"))
        if item["action"] in EDIT:
            return "template", str(item.get("template_id") or item.get("id"))
        return "goods", str(item.get("commodity_id") or item.get("id") or item.get("c_id") or item.get("link"))

    report = batch(shop, args, items, process, errors=errors, warnings=warnings,
                   workers=args.write_workers or 1, group_by=group)
    if audit:
        after = shop.goods()
        report["binding_changes"] = binding_changes(snapshot, after)
        report["summary"]["changed_bindings"] = len(report["binding_changes"])
        report["errors"].extend(after["errors"])
        report["summary"]["errors"] = len(report["errors"])
    return report
