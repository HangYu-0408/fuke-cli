"""Discover, match and update customer-service groups using the account API."""
from __future__ import annotations

from collections import defaultdict
import re

from ..knowledge.common import ExportError, normalize_name
from ._ops_api import batch_result, platform, rows
from ._ops_files import read, records


def groups(service):
    return rows(service.call("GET", "/userTypes/getTypes"))


def accounts(service, keyword=""):
    shop_id = service.shop.id
    result, seen, page = [], set(), 1
    issue = None
    while True:
        try:
            data = service.call("POST", "/user/getUserList",
                                body={"page": page, "pageSize": service.args.page_size,
                                      "keyword": keyword, "shopId": shop_id})
            part = rows(data)
            count = len(result)
            for account in part:
                uid = account.get("ID", account.get("id"))
                if not uid or str(account.get("shopId", shop_id)) != str(shop_id) or uid in seen:
                    issue = "返回的客服有跨店、缺编号或重复记录，已保留其余账号。"
                    continue
                fields = ("shopId", "userName", "nickName", "phone", "mobile", "telephone", "email",
                          "tel", "enable", "typeIds", "types")
                result.append(dict({k: account[k] for k in fields if k in account}, ID=uid))
                seen.add(uid)
            if not isinstance(data, dict) or len(result) >= int(data.get("total", len(result))):
                break
            if len(result) == count:
                issue = "未获取全部客服，服务返回空页或重复页面。"
                break
            page += 1
        except (ValueError, TypeError, ExportError) as exc:
            if not result:
                raise
            issue = str(exc)
            break
    return result, issue


def discover(service):
    users, issue = accounts(service, service.args.keyword or "")
    shop = service.shop
    return {"status": "partial" if issue else "ok", "issue": issue,
            "context": {"shop_id": shop.id, "shop_name": shop.name, "platform": shop.platform},
            "groups": groups(service), "accounts": users, "count": len(users)}


def ensure(service, name, preview=False):
    name = name.strip()
    if not name:
        raise ValueError("请提供分组名称。")
    existing = [g for g in groups(service) if g.get("name") == name]
    if existing:
        if len(existing) > 1:
            return {"status": "ambiguous", "name": name, "candidates": existing}
        return {"status": "reused", "id": existing[0]["id"], "name": name}
    if preview:
        return {"status": "preview", "name": name, "sent": False}
    result = {"status": "unverified", "name": name}
    try:
        service.call("POST", "/userTypes/create", body={"name": name})
    except ExportError as exc:
        result["request_note"] = str(exc)
    verified = [g for g in groups(service) if g.get("name") == name]
    if len(verified) == 1:
        result.update(status="verified", id=verified[0]["id"])
    return result


def edit_group(service):
    args = service.args
    deleting = args.action == "group-delete"
    current = [g for g in groups(service) if str(g.get("id")) == str(args.group_id)]
    if not current:
        return {"status": "unchanged" if deleting else "not_found", "id": args.group_id, "sent": False}
    name = None if deleting else args.name.strip()
    if not deleting and not name:
        raise ValueError("请提供分组名称。")
    result = {"id": args.group_id, "before": current[0]["name"], "after": name, "sent": False}
    if name == result["before"]:
        return {**result, "status": "unchanged"}
    if args.preview:
        return {**result, "status": "preview"}
    result.update(status="unverified", sent=True)
    try:
        if deleting:
            service.call("DELETE", f"/userTypes/delete/{args.group_id}")
        else:
            service.call("PUT", "/userTypes/update", body={"id": args.group_id, "name": name})
    except ExportError as exc:
        result["request_note"] = str(exc)
    try:
        after = [g for g in groups(service) if str(g.get("id")) == str(args.group_id)]
        if (deleting and not after) or (not deleting and len(after) == 1 and after[0].get("name") == name):
            result["status"] = "verified"
    except (ExportError, ValueError) as exc:
        result["error"] = str(exc)
    return result


def norm(v):
    return normalize_name(v or "")


def short(name):
    return norm(name).rsplit(":", 1)[-1]


def person(name):
    text = short(name)
    match = re.fullmatch(r"(?:jd[-_](?:[a-z]{2}\d+[-_])?|mi[-_][a-z]+\d+[-_]?)([a-z][a-z0-9]*)", text)
    return match.group(1) if match else text


def account_matches(item, users, allow_person):
    uid = item.get("id") or item.get("ID") or item.get("客服编号")
    if uid:
        return "id", [r for r in users if str(r["ID"]) == str(uid)]
    label = item.get("account") or item.get("nickname") or item.get("userName") or item.get("客服账号") or item.get("账号") or item.get("昵称")
    phone = item.get("phone") or item.get("手机号") or item.get("电话")
    name = item.get("name") or item.get("姓名")
    checks = [("full", label, norm), ("short", label, short), ("phone", phone, norm),
              ("name", name, norm), ("short_name", name, short)]
    if allow_person:
        checks.append(("person", label, person))
    for method, value, extract in checks:
        if not extract(value):
            continue
        keys = ("phone", "mobile", "tel", "telephone") if method == "phone" else ("userName", "nickName")
        candidates = [r for r in users if any(extract(r.get(k)) == extract(value) for k in keys)]
        if candidates:
            return method, candidates
    return None, []


def type_ids(user):
    values = user.get("typeIds")
    if values is None:
        values = [t["id"] for t in user.get("types") or []]
    if isinstance(values, str):
        values = re.split(r"[,，\s]+", values.strip("[] "))
    return sorted({int(i) for i in values if str(i).strip()})


def plan_one(item, snapshot, allow_person=False):
    context = snapshot["context"]
    shop = item.get("shop") or item.get("店铺名称") or item.get("店铺") or item.get("shop_name")
    channel = item.get("platform") or item.get("平台") or item.get("channel")
    sid = item.get("shop_id") or item.get("店铺编号")
    if ((shop and norm(shop) != norm(context.get("shop_name")))
            or (channel and platform(channel) != platform(context.get("platform")))
            or (sid and str(sid) != str(context.get("shop_id")))):
        return {"status": "conflict", "error": "名单的店铺或平台与目标不一致。"}
    match, found = account_matches(item, snapshot["accounts"], allow_person)
    if len(found) != 1:
        return {"status": "ambiguous" if found else "not_found", "method": match,
                "candidates": [{"id": r["ID"], "account": r.get("userName")} for r in found]}
    user = found[0]
    result = {"id": user["ID"], "account": user.get("userName"), "method": match,
              "shop_id": context["shop_id"], "old_type_ids": type_ids(user)}
    target = item.get("target_type_ids", item.get("group_ids"))
    labels = item.get("groups", item.get("group") or item.get("客服分组") or item.get("分组"))
    if target is None and not labels:
        raise ValueError("未指定目标分组。")
    if target is None:
        target = []
        missing = []
        labels = labels if isinstance(labels, list) else [labels]
        for label in labels:
            matches = [g for g in snapshot["groups"] if norm(g.get("name")) == norm(label)]
            if len(matches) > 1:
                return {**result, "status": "ambiguous", "error": f"多个分组同名：{label}"}
            if not matches:
                missing.append(label)
            else:
                target.append(matches[0]["id"])
        if missing:
            return {**result, "status": "not_found", "missing_groups": missing,
                    "error": "目标组尚未创建，可用 group-create 或 groups-apply --create-missing。"}
    result["target_type_ids"] = type_ids({"typeIds": target})
    result["status"] = "ready" if result["target_type_ids"] != result["old_type_ids"] else "unchanged"
    if "old_type_ids" in item and result["status"] == "ready" and type_ids(
            {"typeIds": item["old_type_ids"]}) != result["old_type_ids"]:
        result.update(status="changed", error="原分组在计划生成后已变化，请核对。")
    return result


def apply_one(service, item):
    if item["status"] != "ready":
        return
    item["status"] = "unverified"
    try:
        service.call("PUT", "/user/setUserTypes",
                     body={"id": item["id"], "userTypeIds": item["target_type_ids"]})
    except ExportError as exc:
        item["request_note"] = str(exc)
    candidates, issue = accounts(service, item.get("account") or "")
    matches = [r for r in candidates if r["ID"] == item["id"]]
    if issue:
        item["request_note"] = issue
    if len(matches) == 1:
        item["after_type_ids"] = type_ids(matches[0])
        if item["after_type_ids"] == item["target_type_ids"]:
            item["status"] = "verified"


def assignments(service):
    args = service.args
    live = args.action == "groups-apply" and not args.preview
    source = records(args.input, args.sheet)
    snapshot = read(args.snapshot) if args.snapshot and not live else discover(service)
    if snapshot.get("issue"):
        raise ValueError(snapshot["issue"])
    if not snapshot.get("context", {}).get("shop_id"):
        raise ValueError("客服快照需要包含 context.shop_id。")
    results, by_user, created = [], defaultdict(list), {}
    for idx, row in enumerate(source, 1):
        try:
            if not isinstance(row, dict):
                raise ValueError("请提供名单行。")
            item = plan_one(row, snapshot, args.person_match)
            if live and args.create_missing and item.get("missing_groups"):
                for name in item["missing_groups"]:
                    if name not in created:
                        created[name] = ensure(service, name)
                snapshot["groups"] = groups(service)
                item = plan_one(row, snapshot, args.person_match)
            if item.get("id"):
                by_user[item["id"]].append(item)
        except (TypeError, KeyError, ValueError, ExportError) as exc:
            item = {"status": "failed", "error": str(exc)}
        item["index"] = idx
        results.append(item)
    for group in by_user.values():
        if len(group) > 1:
            for item in group:
                item.update(status="conflict", error="多个来源行对应同一客服，请合并目标分组。")
    for item in results:
        if live and item["status"] == "ready":
            try:
                apply_one(service, item)
            except (TypeError, KeyError, ValueError, ExportError) as exc:
                item.update(status="unverified", error=str(exc))
    return {**batch_result(results), "context": snapshot["context"], "created": list(created.values())}
