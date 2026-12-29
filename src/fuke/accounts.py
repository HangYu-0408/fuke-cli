"""Read staff-visible customers and resolve a shop-scoped client on demand."""
from __future__ import annotations

from .auth import post, checked, public, login
from .knowledge.common import ExportError, normalize_name, without_secrets
from .knowledge.fuke_client import AuthenticationError, FukeClient, _positive_int
from .state import load_json, api_url

SEARCH = "/customer-management/get-list"
EXCHANGE = "/base/getTokenByUserId"


def configuration_fields(value):
    """Keep configuration flags when the shop or customer API also returns dashboard totals."""
    if isinstance(value, list):
        return [configuration_fields(item) for item in value]
    if isinstance(value, dict):
        return {k: configuration_fields(v) for k, v in value.items()
                if k not in ("question_num", "reply_question_num", "reception_rate",
                             "open_platform_mcp", "day_change")
                and not k.startswith("total_usage_")
                and not k.endswith(("_points", "_power", "_usage"))}
    return value


def environment(ctx, args):
    if args.action == "set":
        ctx.envs[args.name] = api_url(args.address, args.api_version)
        ctx.save_settings()
    elif args.action == "use":
        url = ctx.resolve_url(args.name)
        ctx.settings["environment"] = args.name
        ctx.save_settings()
        return {"status": "selected", "environment": args.name, "base_url": url}
    elif args.action == "clear":
        ctx.settings.pop("environment", None)
        ctx.save_settings()
        return {"status": "cleared"}
    return {"status": "ok", "base_url": ctx.url, "environments": ctx.envs,
            "environment": ctx.settings.get("environment"), "config": str(ctx.settings_path)}


def auth(ctx, args):
    if args.action in ("login", "continue"):
        return login(ctx, args)
    if args.action == "list":
        items, errors = [], []
        for path in sorted((ctx.home / "sessions").glob("*.json")):
            try:
                row = load_json(path)
                items.append({**public(row), "current": path == ctx.path})
            except ExportError as error:
                errors.append(str(error))
        return {"status": "partial" if errors else "ok", "profiles": items, "errors": errors}
    if args.action == "logout":
        ctx.clear()
        return {"status": "logged_out", **ctx.describe()}
    if args.action == "forget":
        ctx.forget_login()
        return {"status": "forgotten", **ctx.describe()}
    record = ctx.load(metadata=True)
    if not record:
        return {"status": "not_logged_in", **ctx.describe()}
    if args.action == "use":
        ctx.select()
        return {"status": "selected", **public(record)}
    if record.get("kind"):
        return {"status": "needs_input", **public(record)}
    result = {"status": "saved", **public(record), "verified_now": False}
    if args.verify:
        if ctx.role == "admin":
            customers(ctx, page=1, page_size=1)
        else:
            shop_client(ctx)
        result.update(status="authenticated", verified_now=True)
    return result


def staff(ctx):
    if ctx.role != "admin":
        raise ExportError("查询客户需要管理后台身份，可用 --profile 指定员工别名。")
    return ctx.load(required=True)["token"]


def customers(ctx, *, owner="", shop="", username="", phone="", page=None, page_size=100, params=None):
    token = staff(ctx)
    body = {"page_size": page_size, "search_nick_name": owner or "", "search_phone": phone or "",
            "search_user_name": username or "", "search_shop_name": shop or "", "sales_manager": "",
            "customer_manager": "", "industry_category": "", "company_name": "", "level": 0,
            "sort_type": 1, **(params or {})}
    number = page or 1
    items = []
    total = None
    issue = None
    while True:
        try:
            data = checked(post(ctx, SEARCH, {**body, "page": number}, token=token), "查询客户")
            rows = data.get("list")
            if rows is None and str(data.get("total")) == "0":
                rows = []
            if not isinstance(rows, list):
                raise ExportError("客户搜索结果缺少列表。")
            total = int(data.get("total", len(rows)))
            if number > 1 and page is None and rows and items[-len(rows):] == rows:
                raise ExportError("后台重复返回上一页，客户列表可能不完整。")
            items.extend(rows)
            if page is not None or len(items) >= total:
                break
            if not rows:
                raise ExportError("后台尚未返回全部客户。")
            number += 1
        except (ExportError, ValueError, TypeError) as error:
            if not items:
                raise
            issue = str(error) if isinstance(error, ExportError) else "客户总数无法识别。"
            break
    return {"status": "partial" if issue else "ok", "customers": configuration_fields(without_secrets(items)),
            "total": total, "count": len(items), "issue": issue}


def resolve(ctx, customer_id=None, owner=None, **filters):
    if customer_id is not None:
        staff(ctx)
        return _positive_int(customer_id, "客户主账号 user_id")
    result = customers(ctx, owner=owner, **filters)
    candidates = result["customers"]
    exact = [r for r in candidates if isinstance(r, dict) and r.get("user_id") and
             (not owner or normalize_name(r.get("nick_name", "")) == normalize_name(owner))]
    ids = {str(r["user_id"]) for r in exact}
    if len(ids) != 1 or result["issue"]:
        error = ExportError(result["issue"] or "没有唯一匹配的客户，可用 --customer-id 指定客户主账号 user_id。")
        error.candidates = exact or candidates
        raise error
    return _positive_int(ids.pop(), "客户主账号 user_id")


def customer_command(ctx, args):
    filters = dict(owner=args.customer, shop=args.shop, phone=args.phone, username=args.username,
                   page_size=args.page_size, params=args.params)
    if args.action == "list":
        return customers(ctx, page=args.page, **filters)
    uid = resolve(ctx, customer_id=args.customer_id, **filters)
    return {"status": "resolved", "customer_id": uid, **ctx.describe()}


def shop_client(ctx, customer_id=None, owner=None, *, client_type=FukeClient):
    record = ctx.load(required=True)
    client = client_type(ctx.url, timeout=ctx.timeout)
    if ctx.role == "admin":
        if not owner and customer_id is None:
            raise ExportError("请用 --customer 指定负责人或用 --customer-id 指定客户主账号。")
        uid = resolve(ctx, customer_id, owner)
        data = checked(post(ctx, EXCHANGE, {"id": uid}, token=record["token"]), "切换客户身份")
        user = data.get("user") or {}
        if str(user.get("ID", user.get("id"))) != str(uid):
            raise AuthenticationError("管理后台返回的客户与目标主账号不一致。")
        # Only the exchanged token is used for shop requests. Never replace the staff session.
        client.authenticate({"token": data.get("token")}, login_user={**user, "ID": uid})
        if client.user_id != uid or client.parent_id:
            raise AuthenticationError("回读客户与选定主账号不一致。")
    else:
        if owner:
            raise ExportError("--customer 用于员工按负责人定位客户。客户身份可直接选择店铺。")
        client.authenticate({"token": record["token"]},
                            login_user={"ID": record["user_id"], "parent_id": record.get("parent_id")})
        if customer_id and client.shop_owner_id != customer_id:
            raise AuthenticationError("当前账号与目标客户不一致。")
    return client


def shops(ctx, args):
    client = shop_client(ctx, args.customer_id, args.customer)
    if args.action == "get":
        shop = client.select_shop(args.shop, args.platform, args.shop_id)
        return {"status": "ok", "shop": vars(shop), "customer_id": client.customer_id}
    rows = client.filter_shops(client.list_shops(), args.shop, args.platform, args.shop_id)
    if args.query:
        rows = [r for r in rows if normalize_name(args.query) in normalize_name(r.name)]
    return {"status": "partial" if client.shop_warnings else "ok", "warnings": client.shop_warnings,
            "shops": [vars(shop) for shop in rows], "count": len(rows),
            "customer_id": client.customer_id, "shop_owner_id": client.shop_owner_id}
