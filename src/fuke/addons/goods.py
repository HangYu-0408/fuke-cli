"""商品知识、图片、分类、模板和原生规格的统一入口。"""
from pathlib import Path
import json

from ._goods_catalog import Catalog, canonical_ids, resolve
from ._goods_init_cli import Parser, load, run, save
from ._goods_init_online import shop_options
from ._goods_media import prepare, preview
from ._product import categories, templates
from ._product.changes import build_plan, catalog_for, execute_plan
from ._product.fields import EXTRA, FIELDS, SWITCHES
from ._product.inventory import inventory
from ._product.shop import ProductShop, context_matches
from ._product.uploads import upload

IDENTITY_FIELDS = ("id", "c_id", "link", "spu_id", "SPU ID", "SPU_ID", "spuid", "平台商品ID",
                   "source", "expected_hash", "shop_id")


def _identity(row):
    return {k: row[k] for k in IDENTITY_FIELDS if k in row}


def _match(args):
    items = []
    if args.input:
        data = load(args.input)
        items = data.get("items", [data]) if isinstance(data, dict) else data
    if args.query:
        items += [{"key": q, "where": [{"field": args.field, "op": args.mode, "value": q}]} for q in args.query]
    if not items:
        raise ValueError("请提供 --input 匹配条件或 --query 检索词")
    result = resolve(load(args.catalog), items)
    s = result["summary"]
    desc = (f"唯一匹配 {s['unique']}，多条候选 {s['ambiguous']}，未找到 {s['not_found']}，"
            f"资料不足 {s['incomplete_catalog']}")
    if not args.out and not args.json:
        for row in result["results"]:
            names = "、".join(f"{c.get('name', '')}（{c.get('c_id') or c.get('id') or c.get('link')}）"
                             for c in row["candidates"])
            desc += f"\n{row['key'] or row['index'] + 1}　{names or '无确定候选'}"
    return result, desc


def _rows(data):
    if isinstance(data, dict):
        for key in ("operations", "items", "binding_changes", "records"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    if not isinstance(data, list):
        raise ValueError("输入需要商品对象或操作数组")
    return data


def _text_or_json(value):
    try:
        return json.loads(value)
    except ValueError:
        return value


def _flag(value):
    if value.lower() in ("on", "yes", "true", "1", "开启", "开"):
        return True
    if value.lower() in ("off", "no", "false", "0", "关闭", "关"):
        return False
    return _text_or_json(value)


def _values(args):
    names = ("name", "alias", "merchant_code", "information", "main_image_info", "unlink_template",
             "expected_hash", "auto_bind_enabled", "merchant_codes", "supplement_ids", *SWITCHES)
    values = {k: getattr(args, k) for k in names if getattr(args, k, None) is not None}
    for pair in getattr(args, "fields", []) or []:
        key, sep, raw = pair.partition("=")
        if not sep or not key:
            raise ValueError("参数 --set 写成 字段=值")
        if args.command in ("create", "update", "upsert", "apply") and key not in (
                *FIELDS, *EXTRA, "info", "web_info", "format", "images", "videos"):
            values.setdefault("fields", {})[key] = _text_or_json(raw)
        else:
            values[key] = _text_or_json(raw)
    return values


def _selectors(args):
    columns = {key: getattr(args, key) for key in ("id", "c_id", "link") if getattr(args, key, None)}
    if len({len(values) for values in columns.values()}) > 1:
        raise ValueError("同时按多种编号定位时数量不同，请按商品对应提供或使用 --input")
    return [dict(zip(columns, row)) for row in zip(*columns.values())]


def _relation_rows(args, rows, values):
    category = args.command == "category"
    group = {**values}
    if category:
        if args.category_id:
            group["category_id"] = args.category_id[0]
        if _selectors(args):
            group["goods"] = _selectors(args)
        rows = rows or [{}]
    else:
        if args.template_type:
            group["template_type"] = args.template_type[0]
        if args.template_id:
            if args.action in ("add", "remove", "replace"):
                group["template_ids"] = args.template_id
            elif args.action in templates.EDIT and not rows:
                rows = [{"template_id": tid} for tid in args.template_id]
            else:
                group["template_id"] = args.template_id[0]
        rows = rows or _selectors(args) or [{}]
    result = []
    for row in rows:
        if not isinstance(row, dict):
            result.append({"action": "缺少操作对象"})
            continue
        op = {**row, **group}
        op["action"] = (op.get("op", op.get("action", "")) if args.action == "apply" else args.action)
        result.append(op)
    return result


def _sku_rows(args, rows):
    grouped = {}
    result = []
    for row in rows:
        if not isinstance(row, dict):
            result.append(row)
            continue
        try:
            row = canonical_ids(row)
        except ValueError:
            result.append(row)
            continue
        if "sku_updates" in row or "sku_list" in row:
            result.append({**row, "op": "update"})
            continue
        op = {k: row[k] for k in ("id", "link", "c_id", "spu_id", "source", "expected_hash", "sku_switch") if k in row}
        patch = {k: v for k, v in row.items() if k not in op and k not in (
            "SPU_ID", "SPU ID", "spuid", "平台商品ID", "shop_id", "snapshot_hash")}
        for k in ("sku_id", "sku_name", "content", "scenes"):
            if getattr(args, k) is not None:
                patch[k] = getattr(args, k)
        if args.action != "apply":
            patch["op"] = "upsert" if args.action == "upload" else args.action
        key = tuple(str(op.get(k, "")) for k in ("id", "c_id", "spu_id", "link", "expected_hash", "sku_switch"))
        if key not in grouped:
            grouped[key] = {**op, "op": "update", "sku_updates": []}
            result.append(grouped[key])
        grouped[key]["sku_updates"].append(patch)
    return result


def _description(data):
    stats = data["summary"]
    if "verified" in stats:
        return (f"已核实 {stats['verified']}，无需写入 {stats['skipped']}，"
                f"待核实 {stats['unverified']}，错误 {stats['errors']}")
    return f"读取 {stats['total']} 条，错误 {stats['errors']}"


def _limits(args, media, indexes):
    for i, op in zip(indexes, media["operations"]):
        for key, limit in (("information", args.max_info_chars), ("name", args.max_name_chars)):
            if limit is not None and len(str(op.get(key) or "").encode("utf-16-le")) // 2 > limit:
                media["errors"].append({"index": i, "error": f"{key} 超过本次指定的 {limit} 字，未截断"})
    media["summary"]["errors"] = len(media["errors"])


def _media(args, document, shop=None, context=None, send=False):
    folder = Path(args.input or "-").expanduser().resolve().parent
    if send:
        media, indexes = upload(shop, document, folder, args)
    else:
        context = context or {}
        manifest = load(args.image_manifest) if args.image_manifest else None
        if manifest:
            context_matches(context, manifest.get("context") or {})
        media, indexes = prepare(document, folder, manifest, context.get("platform") or args.platform,
                                 context.get("shop_id"))
    _limits(args, media, indexes)
    return media, indexes


def _prepare(args):
    data = load(args.input) if args.input else []
    if args.command == "upload" and (args.path or args.url):
        if isinstance(data, dict):
            context = data.get("context") or {}
        else:
            context = {}
        rows = _rows(data)
        for key in ("path", "url"):
            for value in getattr(args, key) or []:
                marker = "{{image:" + str(len(rows) + 1) + "}}"
                rows.append({"information": marker, "images": [{"marker": marker, key: value}]})
        data = {"context": context, "operations": rows}
    if not data:
        raise ValueError("请提供 --input 或图片 --path、--url")
    send = args.command == "upload" or getattr(args, "upload", False) or (
        args.command == "prepare-images" and bool(args.shop or args.shop_id))
    shop = ProductShop(args) if send or getattr(args, "online", False) else None
    catalog = Catalog(load(args.catalog)) if getattr(args, "catalog", None) else None
    context = shop.context if shop else catalog.context if catalog else {}
    if isinstance(data, dict):
        context_matches(context, data.get("context") or {})
    result, indexes = _media(args, data, shop, context, send)
    if args.command == "plan":
        result = build_plan(shop, result, indexes, catalog)
        s = result["summary"]
        desc = (f"仅预览　新增 {s['create']}，更新 {s['update']}，删除 {s['delete']}，读取 {s['read']}，"
                f"不变 {s['skip']}，草稿 {s['draft']}，冲突 {s['conflict']}，重复 {s['duplicates']}")
        if not args.out and not args.json:
            for entry in result["entries"]:
                target = entry.get("c_id") or entry.get("id") or entry.get("link")
                desc += f"\n{target}　{entry['action']}　{entry.get('reason') or '、'.join(entry['changes'])}"
    else:
        s = result["summary"]
        desc = (f"整理 {s['operations']} 项，已嵌入图片 {s['images']} 张、视频 {s['videos']} 个，"
                f"待提供上传地址的图片 {s['pending_images']} 张")
        if send:
            desc += f"\n上传并核实 {s['uploaded']} 张，复用 {s['reused']} 张，尚未写入商品"
        if args.html:
            s["html"] = save(args.html, preview(result["operations"]))
            desc += f"\n本地预览已保存到 {s['html']}"
        elif not args.out and not args.json:
            for op in result["operations"]:
                desc += "\n" + op.get("information", "")
    return result, desc


def _online(args):
    if (args.command == "sku" and args.action not in ("list", "audit", "download")
            and args.input and Path(args.input).suffix.lower() in (".csv", ".xlsx")):
        from ._product.sku_table import read_table
        rows, info, errors, warnings = read_table(args.input, args)
        if rows:
            result = _online_data(args, rows)
        else:
            result = {"results": [], "errors": [], "warnings": [],
                      "summary": dict(total=0, verified=0, skipped=0, unverified=0, failed=0)}
        result["sku_table"] = info
        result["errors"].extend(errors)
        result["warnings"].extend(warnings)
        result["summary"].update(errors=len(result["errors"]), warnings=len(result["warnings"]),
                                 native_cards=info["native_cards"], skipped_relations=info["skipped_relations"])
        return result
    return _online_data(args, load(args.input) if args.input else [])


def _online_data(args, data):
    rows = _rows(data)
    values = _values(args)
    if getattr(args, "catalog", None) and (
            args.command == "heat" or (args.command == "sku" and args.action in ("audit", "list", "download"))
            or (args.command == "switch" and not values and not args.input)):
        return inventory(None, args, rows or _selectors(args))
    shop = ProductShop(args)
    if isinstance(data, dict):
        context_matches(shop.context, data.get("context") or {})
    if args.command == "auth":
        return {"context": shop.context, "summary": {"total": 1, "errors": 0, "login_success": True}}
    if args.command in ("category", "template"):
        if args.action in ("list", "options", "download"):
            return (categories if args.command == "category" else templates).listing(shop, args)
        ops = [] if args.input and not rows else _relation_rows(args, rows, values)
        if args.command == "category":
            return categories.execute(shop, args, ops)
        send = any(item.get("images") for item in ops)
        media, indexes = _media(args, ops, shop, shop.context, send)
        invalid = {e["index"] for e in media["errors"]}
        work = [{"index": i, **row} for i, row in zip(indexes, media["operations"]) if i not in invalid]
        return templates.execute(shop, args, work, media["errors"], media["warnings"])

    selectors = _selectors(args)
    if selectors and rows and len(selectors) == 1:
        rows = [{**selectors[0], **row} if isinstance(row, dict) else row for row in rows]
    rows = rows or selectors
    if (args.command in ("list", "download", "heat", "picker")
            or (args.command == "sku" and args.action in ("list", "audit", "download"))
            or (args.command == "switch" and not values and not args.input)):
        return inventory(shop, args, rows)

    catalog = catalog_for(shop)
    if getattr(args, "plan", None):
        doc = load(args.plan)
        if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
            raise ValueError("请提供 plan 生成的含 entries 的计划")
        return execute_plan(shop, args, doc, catalog, verify=args.command == "verify")
    if args.command == "delete-all" and not (rows or args.input):
        rows = [{"op": "delete_all"}]
    elif args.command == "delete-all":
        rows = [{"op": "delete", **_identity(row)} if isinstance(row, dict) else row for row in rows]
    if args.command == "switch" and args.all and not rows and not args.input:
        rows = [{"id": r["id"]} for r, _, _ in catalog.rows]
    if not rows:
        raise ValueError("请通过 --input、--id、--c-id 或 --link 指定商品")
    if isinstance(data, dict) and "records" in data and values:
        # Downloaded list rows can have empty bodies and stale switch values.
        rows = [_identity(row) if isinstance(row, dict) else row for row in rows]
    if args.command == "switch":
        rows = [{**_identity(row), **{k: row[k] for k in SWITCHES if k in row}}
                if isinstance(row, dict) else row for row in rows]
        values = {k: v for k, v in values.items() if k in (*SWITCHES, "expected_hash")}
    rows = [{**op, **values} if isinstance(op, dict) else op for op in rows]
    if args.command == "sku":
        rows = _sku_rows(args, rows)
    elif args.command in ("read", "delete"):
        rows = [{**_identity(op), "op": args.command} if isinstance(op, dict) else op for op in rows]
    elif args.command not in ("apply", "delete-all"):
        action = "update" if args.command == "switch" else args.command
        rows = [{**op, "op": action} if isinstance(op, dict) else op for op in rows]
    send = any(isinstance(op, dict) and op.get("images") and op.get("op") in ("create", "upsert", "update")
               for op in rows)
    media, indexes = _media(args, rows, shop, shop.context, send)
    doc = build_plan(shop, media, indexes, catalog)
    report = execute_plan(shop, args, doc, catalog)
    if send:
        report["image_summary"] = media["summary"]
        report["assets"] = media["assets"]
    return report


def _execute(args):
    for name in ("read_workers", "write_workers", "delete_workers", "image_workers"):
        if getattr(args, name, None) is not None and getattr(args, name) < 1:
            setattr(args, name, 1)  # Zero parallelism means run sequentially.
    if getattr(args, "read_retries", 0) < 0:
        args.read_retries = 0
    if args.command in ("match", "resolve"):
        return _match(args)
    if args.command in ("prepare", "prepare-images", "media", "plan", "upload"):
        return _prepare(args)
    result = _online(args)
    desc = _description(result)
    if "sku_table" in result:
        info = result["sku_table"]
        desc += f"。读取原生规格 {info['native_cards']} 张，跳过关联规格 {info['skipped_relations']} 行"
    if not args.out and not args.json:
        if args.command == "auth":
            context = result["context"]
            desc = f"已定位 {context['shop_name']}（{context['platform']}，店铺编号 {context['shop_id']}）"
        for r in result.get("records", []):
            item = r.get("data", r)
            name = item.get("name", item.get("category_name", ""))
            desc += f"\n{item.get('c_id') or item.get('id')}　{name}"
            if args.command in ("switch", "sku"):
                desc += "　" + "，".join(f"{k}={item[k]}" for k in SWITCHES)
                if args.command == "sku":
                    desc += f"　{len(item.get('cards', []))} 张卡片"
            if args.command == "heat":
                desc += f"　{item.get('last_7_daily_heat', '未知')}"
        for r in result.get("results", []):
            desc += f"\n{r.get('c_id') or r.get('category_name') or r.get('template_id') or r.get('id', '')}　{r['status']}"
            if r.get("record"):
                desc += "\n" + json.dumps(r["record"], ensure_ascii=False)
    return result, desc


def _output(cmd):
    cmd.add_argument("-o", "--out", "--output", help="完整结果 JSON 文件")


def _shop(cmd):
    shop_options(cmd, 1000)
    cmd.add_argument("--read-workers", type=int, default=64, help="同时读取的商品数")
    cmd.add_argument("--read-retries", type=int, default=3, help="回读暂时不可见时的重试次数")


def _images(cmd):
    cmd.add_argument("--image-manifest", help="复用图片上传清单")
    cmd.add_argument("--image-workers", type=int, default=16)
    cmd.add_argument("--max-image-bytes", type=int, help="本次指定的图片字节上限")
    cmd.add_argument("--max-info-chars", type=int, help="本次指定的正文字数上限")
    cmd.add_argument("--max-name-chars", type=int, help="本次指定的名称字数上限")


def _business(cmd, name):
    _output(cmd)
    _shop(cmd)
    cmd.add_argument("--input", help="批量 JSON、Excel 或 CSV，- 读取 JSON" if name == "sku"
                     else "单项或批量 JSON，- 表示标准输入")
    cmd.add_argument("--id", "--commodity-id", action="append", type=int, help="后台商品编号，可重复")
    cmd.add_argument("--c-id", "--spu-id", action="append", help="平台商品编号，可重复")
    cmd.add_argument("--link", action="append", help="平台商品链接，可重复")
    if name in ("heat", "sku", "switch"):
        cmd.add_argument("--catalog", help="用本地详情目录盘点，无需登录")
    if name in ("download", "list", "picker", "heat", "sku", "switch", "category", "template"):
        cmd.add_argument("--search", default="", help="服务端检索词")
        cmd.add_argument("--details", action="store_true", help="同时读取真实详情")
        if name != "template":
            cmd.add_argument("--category-id", action="append", type=int, help="商品分类编号")
            cmd.add_argument("--filters", help="传给商品列表的筛选字段 JSON")
            cmd.add_argument("--keyword", action="append", help="在下载详情中检索，可多次指定")
    if name in ("download", "list", "picker", "heat", "auth"):
        return
    if name in ("apply", "verify"):
        cmd.add_argument("--plan", required=name == "verify", help="使用已有计划，回读核对原商品状态")
    if name == "sku":
        cmd.add_argument("action", nargs="?", default="list",
                         help="list、audit、download、update、create、upsert、upload、delete、apply")
        cmd.add_argument("--sheet", help="Excel 工作表名，优先使用规格明细页")
        cmd.add_argument("--sku-id")
        cmd.add_argument("--sku-name")
        cmd.add_argument("--content", help="该规格的卡片内容")
        cmd.add_argument("--scenes", type=_text_or_json, help="原生触发场景 JSON 或文本")
    if name == "switch":
        cmd.add_argument("--all", action="store_true", help="将指定的开关改动应用到本店所有商品")
    if name == "category":
        cmd.add_argument("action", nargs="?", default="list",
                         help="list、options、create、save、bind、unbind、replace、update、delete、apply")
    if name == "template":
        cmd.add_argument("action", nargs="?", default="list",
                         help="list、apply、" + "、".join((*templates.EDIT, *templates.LINK)))
        cmd.add_argument("--template-id", action="append", type=int)
        cmd.add_argument("--template-type", action="append", type=int, help="标准为 1，补充为 2，可传实际类型")
        cmd.add_argument("--supplement-id", dest="supplement_ids", type=int, action="append")
        cmd.add_argument("--auto-bind-enabled", "--enabled", type=_flag)
        cmd.add_argument("--merchant-codes", type=_text_or_json, help="商家编码 JSON 数组")
        cmd.add_argument("--audit-bindings", action="store_true", help="比对操作前后店内商品的标准模板")
    cmd.add_argument("--write-workers", type=int)
    cmd.add_argument("--delete-workers", type=int, default=16)
    _images(cmd)
    if name in ("delete", "delete-all", "verify", "read"):
        return
    cmd.add_argument("--set", dest="fields", action="append", help="字段=值，可重复，值可以是 JSON")
    cmd.add_argument("--name", "--category-name")
    cmd.add_argument("--information", "--info")
    cmd.add_argument("--expected-hash", help="与下载文件的 snapshot_hash 核对")
    if name not in ("category", "template"):
        cmd.add_argument("--alias")
        cmd.add_argument("--merchant-code")
        cmd.add_argument("--main-image-info", help="主图知识文字")
        cmd.add_argument("--unlink-template", action="store_true", default=None)
        for field in SWITCHES:
            cmd.add_argument("--" + field.replace("_", "-"),
                             type=_text_or_json if field == "main_image_switch" else _flag,
                             help="传服务使用的状态值" if field == "main_image_switch" else "on、off 或原始状态值")


def main(argv=None):
    parser = Parser(prog="fuke goods", description="商品知识、图片、原生规格、分类与模板。可直接执行单项或批量操作")
    commands = parser.add_subparsers(dest="command", required=True)
    match = commands.add_parser("match", aliases=["resolve"], help="在本地目录按型号、编码等匹配")
    match.add_argument("--catalog", required=True, help="商品列表或含详情的目录 JSON")
    match.add_argument("--input", help="含 items 和 where 条件的 JSON")
    match.add_argument("--query", action="append", help="直接检索型号等，可多次提供")
    match.add_argument("--field", default="name", help="检索字段，默认 name")
    match.add_argument("--mode", choices=("exact", "token", "contains"), default="token", help="默认按完整型号查找")
    _output(match)
    media = commands.add_parser("prepare", aliases=["prepare-images", "media"],
                                help="本地整理图文，prepare-images 指定店铺时上传")
    media.add_argument("--upload", action="store_true", help="同时上传图片，不改商品")
    images = commands.add_parser("upload", aliases=["upload-images"], help="上传知识图片、回读并替换正文标记")
    images.set_defaults(command="upload")
    images.add_argument("--path", action="append", help="单独上传本地图片，可重复")
    images.add_argument("--url", action="append", help="单独上传网络图片，可重复")
    preview_cmd = commands.add_parser("plan", help="比对差异，不上传或提交")
    mode = preview_cmd.add_mutually_exclusive_group()
    mode.add_argument("--catalog", help="现有商品目录 JSON，不提供时生成草稿")
    mode.add_argument("--online", action="store_true", help="读取线上商品详情并由服务解析链接")
    for cmd in (media, images, preview_cmd):
        _shop(cmd)
        _output(cmd)
        _images(cmd)
        cmd.add_argument("--input", required=cmd is not images, help="商品操作 JSON，可含 images、videos")
        if cmd is not preview_cmd:
            cmd.add_argument("--html", help="生成本地图文预览")
    for name, aliases, help_text in (
        ("auth", [], "核对当前店铺和账号归属"), ("list", [], "分页读取商品目录"),
        ("download", ["export"], "下载商品完整详情和快照，可按内容筛选"),
        ("picker", [], "读取分类可选商品"), ("heat", [], "按列表返回的近七日热度排序"),
        ("read", ["get", "detail"], "按编号或链接回读商品详情"),
        ("create", [], "新增商品"), ("update", [], "合并修改已有商品"),
        ("upsert", [], "存在则更新，缺少则新建"), ("delete", [], "按标识删除商品"),
        ("delete-all", ["delete_all"], "删除当前店铺本次读到的全部商品"),
        ("apply", ["batch"], "直接执行操作文件或已有计划，回读核对"),
        ("verify", ["readback"], "只读核对已有计划"),
        ("sku", ["skus"], "下载、盘点或修改原生规格卡片"),
        ("switch", ["switches", "lock"], "读取或批量修改开关和资料锁"),
        ("category", ["categories"], "分类下载、自动创建、绑定和移除"),
        ("template", ["templates"], "标准及补充模板、自动绑定、引用核查、恢复")):
        cmd = commands.add_parser(name, aliases=aliases, help=help_text)
        cmd.set_defaults(command=name)
        _business(cmd, name)
    return run(parser, argv, _execute)


if __name__ == "__main__":
    raise SystemExit(main())
