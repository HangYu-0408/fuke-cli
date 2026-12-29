"""Shop and authorization lists for selected customer accounts."""
from __future__ import annotations

from copy import copy
import csv
from datetime import datetime
import json
from pathlib import Path
import sys

from ..accounts import customers
from ..knowledge.common import without_secrets
from ..knowledge.fuke_client import SHANGHAI
from ..state import Context
from . import _ops_accounts as clients
from ._ops_api import Service
from ._ops_files import read
from .ops import ERRORS, Parser, params

COMMANDS = {"shops": "负责人店铺明细", "authorizations": "负责人授权明细"}
IDENTITY = {"customer_id": "主账号编号", "owner": "负责人", "company": "企业名称"}
CUSTOMER = {"customer_manager": "客户经理", "sales_manager": "销售经理", "server_start_time": "服务开始时间",
            "service_expiration_time": "服务到期时间", "shop_seats": "店铺席位"}
SHOP = {"shop_id": "店铺编号", "shop_name": "店铺名称", "platform": "平台", "state": "启停状态",
        "is_use_service": "客服服务标记", "is_use_insight": "会眼服务标记",
        "merchant_type": "商家类型", "applied_template_name": "应用模板", "is_demo": "演示店标记",
        "token_status": "后台授权状态码", "token_expiry": "后台授权到期时间",
        "auth_count": "授权数", "usable_auth_count": "可用授权数"}
AUTH = {"authorization_label": "平台授权状态", "authorization_status": "平台授权状态码",
        "expire_date": "平台授权到期时间", "platform_shop_name": "平台店铺名称"}
COUNTS = {"shops": "店铺数", "enabled": "启用店铺", "disabled": "停用店铺", "authorized": "已授权店铺",
          "expired": "授权过期店铺", "unauthorized": "未授权店铺", "authorization_checked": "已查授权店铺"}


def parser():
    root = Parser(prog="fuke directory", description="按负责人、主账号或企业列出店铺和平台授权状态。")
    sub = root.add_subparsers(dest="action", required=True)
    for action, title in COMMANDS.items():
        cmd = sub.add_parser(action, help=title, description=title)
        cmd.add_argument("--role", "--type", choices=("center", "admin"))
        cmd.add_argument("--profile")
        cmd.add_argument("--env")
        cmd.add_argument("--base-url", "--origin")
        cmd.add_argument("--api-version")
        cmd.add_argument("--home")
        cmd.add_argument("--timeout", type=float, default=60)
        cmd.add_argument("--customer-id", "--user-id", type=int, action="append", default=[], help="主账号编号，可重复")
        cmd.add_argument("--customer", "--responsible", action="append", default=[], help="负责人全名，可重复")
        cmd.add_argument("--customer-search", help="按负责人关键词查询所有匹配账号")
        cmd.add_argument("--customer-params", type=params, help="客户查询参数，如企业名称过滤条件")
        cmd.add_argument("--all-customers", action="store_true", help="后台所有可见客户")
        cmd.add_argument("--shop-id", type=int)
        cmd.add_argument("--shop", "--shop-name")
        cmd.add_argument("--platform")
        cmd.add_argument("--keyword")
        cmd.add_argument("--page-size", type=int, default=20)
        cmd.add_argument("--c-type", type=int, default=1, help="福客中心店铺列表类型")
        cmd.add_argument("--params", type=params, default={}, help="店铺接口附加参数")
        cmd.add_argument("--with-authorizations", action="store_true", help="逐店核对平台授权")
        cmd.add_argument("-f", "--input", help="离线重导此模块保存的 JSON，或 - 读取标准输入")
        cmd.add_argument("-o", "--out", "--output", type=Path, help="保存为 Excel、CSV 或 JSON")
        cmd.add_argument("--json", action="store_true")
    return root


def local_time(value):
    if value in (None, "", 0, "0") or str(value).startswith(("0001-", "0000-")):
        return None
    try:
        if str(value).isdigit():
            sec = int(value)
            dt = datetime.fromtimestamp(sec / 1000 if sec > 10**11 else sec, SHANGHAI)
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (dt.astimezone(SHANGHAI) if dt.tzinfo else dt).isoformat(" ", timespec="seconds")[:19]
    except (ValueError, OverflowError, OSError):
        return value


def targets(ctx, args, errors):
    ids = dict.fromkeys(args.customer_id, "")
    search = args.all_customers or args.customer_search is not None or args.customer_params is not None
    if search:
        try:
            result = customers(ctx, owner=args.customer_search, params=args.customer_params)
            if result.get("issue"):
                errors.append({"message": result["issue"]})
            for row in result["customers"]:
                if not isinstance(row, dict) or not str(row.get("user_id")).isdigit():
                    errors.append({"message": "客户列表中有记录缺少主账号编号。"})
                    continue
                ids[int(row["user_id"])] = row.get("nick_name") or ""
        except ERRORS as exc:
            errors.append({"message": str(exc)})
    for uid, label in ids.items():
        yield uid, None, label
    for owner in dict.fromkeys(args.customer):
        yield None, owner, owner
    if not (search or ids or args.customer):
        yield None, None, ""


def summarize(items):
    checked = [r.get("authorization_status") for r in items if r.get("authorization_status") is not None]
    statuses = list(map(str, checked))
    states = [r["state"] for r in items if r.get("state") in ("启用", "停用")]
    return dict(shops=len(items), enabled=states.count("启用") if states else None,
                disabled=states.count("停用") if states else None, authorization_checked=len(checked),
                authorized=statuses.count("1") if checked else None, unauthorized=statuses.count("2") if checked else None,
                expired=statuses.count("3") if checked else None)


def directory_rows(identity, shops, errors):
    rows = {}
    for shop in shops:
        sid = clients.shop_id(shop)
        if not sid:
            errors.append({**identity, "message": "店铺缺少编号。"})
            continue
        entry = rows.setdefault(str(sid), {**identity, "shop_id": sid})
        entry.update({k: shop[k] for k in (*AUTH, *SHOP) if k in shop and shop[k] is not None})
        entry.update(shop_name=shop.get("shop_name") or shop.get("name") or entry.get("shop_name"),
                     platform=shop.get("platform_type") or shop.get("platform") or entry.get("platform"))
        code = shop.get("enable")
        entry["state"] = {"1": "启用", "2": "停用"}.get(str(code), code)
        for key in ("token_expiry", "expire_date"):
            if key in entry:
                entry[key] = local_time(entry[key])
        if shop.get("error"):
            entry["error"] = shop["error"]
            errors.append({**identity, "shop_id": sid, "message": shop["error"]})
    return list(rows.values())


def online(args):
    ctx = Context(args)
    want_auth = args.action == "authorizations" or args.with_authorizations
    errors, accounts, items, seen = [], [], [], set()
    for uid, owner, label in targets(ctx, args, errors):
        options = copy(args)
        options.customer_id, options.customer = uid, owner
        try:
            service = Service(options)
            uid = service.uid
            if uid in seen:
                continue
            seen.add(uid)
        except ERRORS as exc:
            errors.append({"customer_id": uid, "owner": label, "message": str(exc)})
            continue
        details, joined = {}, []
        identity = {"customer_id": uid, "owner": label, "company": ""}
        if ctx.role == "admin":
            options.customer_id, options.customer = uid, None
            try:
                details = clients.detail(service)
                identity.update(owner=details.get("nick_name") or label, company=details.get("company_name"))
            except ERRORS as exc:
                errors.append({**identity, "message": str(exc)})
        metadata = {k: local_time(details.get(k)) if k.endswith("_time") else details.get(k) for k in CUSTOMER}
        options.action = "authorizations" if want_auth else "shops"
        try:
            result = clients.listing(service)
            joined = directory_rows(identity, result["items"], errors)
            if result.get("warning"):
                errors.append({**identity, "message": result["warning"]})
        except ERRORS as exc:
            errors.append({**identity, "message": f"店铺列表读取失败。{exc}"})
        accounts.append({**identity, **metadata, **summarize(joined)})
        items.extend(joined)
    status = "ok" if not errors else ("partial" if items or accounts else "error")
    return {"status": status, "action": args.action, "with_authorizations": want_auth,
            "summary": {"customers": len(accounts), **summarize(items)},
            "accounts": accounts, "items": items, "errors": errors}


def offline(args):
    data = read(args.input)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("请提供 directory 保存的 JSON。")

    def keep(rows, columns):
        return [{k: row[k] for k in columns if k in row} for row in rows]

    items = keep(data["items"], [*IDENTITY, *SHOP, *AUTH, "error"])
    accounts = keep(data.get("accounts", []), [*IDENTITY, *CUSTOMER, *COUNTS])
    errors = keep(data.get("errors", []), [*IDENTITY, "shop_id", "message"])
    return {"status": data.get("status", "partial" if errors else "ok"), "action": args.action,
            "with_authorizations": args.action == "authorizations" or bool(data.get("with_authorizations")),
            "summary": {"customers": len(accounts), **summarize(items)},
            "accounts": accounts, "items": items, "errors": errors}


def table(rows, labels):
    return [list(labels.values())] + [[row.get(key) for key in labels] for row in rows]


def sheets(data):
    auth = AUTH if data.get("with_authorizations") else {}
    details = {**IDENTITY, **SHOP, **auth, "error": "读取异常"}
    result = {COMMANDS[data["action"]]: table(data["items"], details),
              "负责人汇总": table(data["accounts"], {**IDENTITY, **CUSTOMER, **COUNTS})}
    if data["errors"]:
        result["未完成项"] = table(data["errors"], {**IDENTITY, "shop_id": "店铺编号", "message": "说明"})
    return result


def save(path, data):
    path = path.expanduser()
    suffix = path.suffix.lower()
    path.parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".xlsx":
        from ._author_io import workbook
        workbook(path, sheets(data))
    elif suffix == ".csv":
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream).writerows(sheets(data)[COMMANDS[data["action"]]])
    elif suffix in ("", ".json"):
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        raise ValueError("输出支持 .json、.csv 和 .xlsx。")
    return str(path)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    argv = sys.argv[1:] if argv is None else argv
    root = parser()
    if not argv:
        root.print_help()
        return 0
    try:
        args = root.parse_args(argv)
        data = without_secrets(offline(args) if args.input else online(args))
        if args.out:
            path = save(args.out, data)
            data = {k: data[k] for k in ("status", "summary", "errors")}
            data["output"] = path
    except ERRORS as exc:
        data = {"status": "error", "message": str(exc)}
    print(json.dumps(data, ensure_ascii=False))
    return {"ok": 0, "partial": 1, "error": 2}.get(data.get("status"), 2)


if __name__ == "__main__":
    raise SystemExit(main())
