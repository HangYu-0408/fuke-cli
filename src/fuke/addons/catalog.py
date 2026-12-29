"""工作台商品专项命令。"""
from __future__ import annotations

import argparse
import json
import sys

from ..cli import Parser, object_arg
from ..knowledge.common import ExportError, normalize_platform, without_secrets
from ._catalog_export import offline, output
from ._catalog_goods import SINGLE, TEMPLATE, UNKNOWN, goods
from ._catalog_service import FAILURES, Shop, local_rows, same_shop
from ._catalog_size import sizes
from ._goods_init_cli import load
from ._goods_init_online import shop_options


def switch(value):
    if value.casefold() in ("1", "true", "on", "enable", "开启", "启用"):
        return 1
    if value.casefold() in ("0", "false", "off", "disable", "关闭", "停用"):
        return 0
    raise argparse.ArgumentTypeError("请输入 on 或 off，也可用 1 或 0")


def positive(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("请输入正整数")
    return n


def auth_status(args):
    if args.input:
        source = load(args.input)
        context = source.get("context", {}) if isinstance(source, dict) else {}
        rows = local_rows(source)
        if not rows or not isinstance(rows[0], dict):
            raise ExportError("未找到店铺授权状态")
        data = rows[0]
        shop_id = args.shop_id or context.get("shop_id") or data.get("shop_id")
        same_shop(context, shop_id)
        same_shop(data, shop_id)
        platform = normalize_platform(args.platform or context.get("platform") or data.get("platform") or "")
        context = dict(shop_id=shop_id, platform=platform, shop_name=context.get("shop_name"))
    else:
        shop = Shop(args)
        context = shop.context
        data = shop.read(f"/shop/getShopToken/{shop.id}")
    if not isinstance(data, dict) or not ("status" in data or "auth_status" in data):
        raise ExportError("未返回授权状态")
    state = data.get("auth_status", data.get("status"))
    label = {"1": "已授权", "2": "未授权", "3": "已过期"}.get(str(state), "未知")
    row = dict(auth_status=state, status_label=label, expire_date=data.get("expire_date"),
               platform_shop_name=data.get("platform_shop_name"), merchant_type=data.get("merchant_type"))
    return dict(kind=args.action, context=context, records=[row], errors=[])


def parser():
    root = Parser(prog="fuke catalog", description="尺码表管理、热度榜、商品详情与下载、店铺授权状态查询",
                  epilog="示例  fuke catalog hot --shop-id 101 --out 热度商品.xlsx")
    root.set_defaults(menu=root)
    commands = root.add_subparsers()
    size = commands.add_parser("size", aliases=["size-chart"], help="尺码表查询、编辑、批量操作与商品关联")
    size.set_defaults(menu=size)
    actions = size.add_subparsers()

    def command(name, help_text, func=sizes, aliases=()):
        scope = actions if func is sizes else commands
        cmd = scope.add_parser(name, aliases=list(aliases), help=help_text, description=help_text,
                               allow_abbrev=False)
        cmd.set_defaults(action=name, execute=func)
        cmd.add_argument("-o", "--out", "--output", help="保存完整结果，支持 .json、.csv 或 .xlsx")
        cmd.add_argument("--json", help="业务结果默认以 JSON 输出", action="store_true")
        if func is not offline:
            shop_options(cmd, 100)
        if func in (goods, sizes) and name not in ("get", "recognize"):
            cmd.add_argument("--params", type=object_arg, default={}, help="补充服务字段的 JSON 对象")
        return cmd

    for name, label, aliases in (
        ("hot", "按福客的近7日咨询热度排序，默认前100名，含规格明细", ("heat",)),
        ("details", "查看详情页信息使用状态、正文和模板", ("detail", "detail-status")),
        ("download", "下载店铺商品、详情和规格", ()),
    ):
        cmd = command(name, label, goods, aliases)
        cmd.add_argument("--input", help="离线使用商品 JSON 或已下载的结果，- 表示标准输入")
        cmd.add_argument("--search", default="", help="服务端商品搜索，热度名次在搜索范围内计算")
        cmd.add_argument("--status", type=int, help="服务端上下架筛选")
        cmd.add_argument("--goods-id", "--id", action="append", help="精确筛选福客商品编号，可重复")
        cmd.add_argument("--c-id", action="append", help="精确筛选平台商品编号，可重复")
        cmd.add_argument("--keyword", action="append", help="在取回的资料中搜索文字，可重复")
        cmd.add_argument("--mode", choices=[SINGLE, TEMPLATE, UNKNOWN], help="按详情来源筛选")
        cmd.add_argument("--list-only", action="store_true", help="仅下载商品列表，不逐件读取详情")
        cmd.add_argument("--skus", action="store_true", help="另取可关联尺码表的规格及内部编号")
        cmd.add_argument("--workers", type=positive, default=8, help="同时读取的商品数，默认 8")
        if name == "hot":
            cmd.add_argument("--top", "--limit", type=int, default=100, help="取前多少名，0 表示全部")
            cmd.add_argument("--all", dest="top", action="store_const", const=0, help="读取全部名次")

    cmd = command("export", "将已下载的 JSON 离线转为 Excel 或 CSV", offline)
    cmd.add_argument("--input", required=True, help="保存的 JSON 或 -")
    cmd = command("auth-status", "查看店铺平台授权状态和到期日", auth_status)
    cmd.add_argument("--input", help="复用一份店铺授权状态 JSON")

    cmd = command("list", "按名称、商品编号或来源查询尺码表，支持下载详情")
    cmd.add_argument("--text", action="store_true", help="查询文字版尺码表列表")
    cmd.add_argument("--keyword", "--search", help="尺码表名称或商品编号")
    cmd.add_argument("--keyword-type", default="name", help="网页字段，如 name、goods_id")
    cmd.add_argument("--source-type", help="来源，如 MANUAL、SKU_NAME、PRODUCT_DETAIL_IMG")
    cmd.add_argument("--details", action="store_true", help="同时读取每份尺码表的内容和绑定关系")
    cmd = command("get", "读取指定尺码表详情")
    cmd.add_argument("--id", type=int, action="append", required=True, help="尺码表编号，可重复")
    cmd.set_defaults(text=False, keyword=None, source_type=None, details=True, params={})
    for name, label in (("create", "创建表格或文字尺码表"), ("update", "合并现有详情后修改尺码表")):
        cmd = command(name, label)
        if name == "update":
            cmd.add_argument("--id", type=int, help="尺码表编号，也可从文件获取")
        cmd.add_argument("--input", help="尺码表 JSON 或 -，可复用 get 结果")
        cmd.add_argument("--text", action="store_true", help="使用文字版接口")
        cmd.add_argument("--name", help="尺码表名称")
        cmd.add_argument("--content", help="文字版尺码表的内容")
        cmd.add_argument("--table-data", type=json.loads, help="表格式尺码表的 JSON 内容")
        cmd.add_argument("--goods-id", dest="goods_ids", type=int, action="append", help="关联福客商品编号，可重复")
        cmd.add_argument("--sku-id", dest="relation_sku_ids", type=int, action="append", help="关联福客规格编号，可重复")
        cmd.add_argument("--enabled", type=switch, help="表格式尺码表开关，on 或 off")
        cmd.add_argument("--critical-strategy", help="临界尺码策略，如 LARGER 或 SMALLER")
    cmd = command("copy", "复制指定尺码表")
    cmd.add_argument("--id", type=int, required=True, help="原尺码表编号")
    cmd.add_argument("--name", "--new-name", required=True, help="副本名称")
    for name, label in (("toggle", "启用或停用尺码表"), ("delete", "删除尺码表，将解除其商品关联")):
        cmd = command(name, label)
        cmd.add_argument("--id", type=int, action="append", required=True, help="尺码表编号，可重复")
        cmd.add_argument("--batch-size", type=positive, default=100, help="分批提交的每批数量，默认同网页")
        if name == "toggle":
            cmd.add_argument("--enabled", type=switch, required=True, help="on 或 off")
        else:
            cmd.add_argument("--text", action="store_true", help="删除文字版列表中的尺码表")
    for name, label in (("bind", "给商品绑定尺码表"), ("replace", "替换商品已绑定的尺码表"),
                        ("unbind", "解除商品的尺码表关联")):
        cmd = command(name, label)
        cmd.add_argument("--id", "--size-chart-id", type=int, required=True, help="目标尺码表编号")
        cmd.add_argument("--goods-id", type=int, action="append", required=True, help="福客商品编号，可重复")
        if name != "unbind":
            cmd.add_argument("--old-id", type=int, default=0, required=name == "replace", help="原尺码表编号，未绑定时为0")
    cmd = command("auto", "查看或设置店铺尺码表自动学习")
    cmd.add_argument("--enabled", type=switch, help="on 或 off，不传则只查看")
    command("scenes", "查询特殊场景及编号")
    command("presets", "查询尺码维度预设值")
    command("templates", "读取文字尺码推荐的知识模板")
    cmd = command("recognize", "上传尺码图片并返回识别文字")
    cmd.add_argument("--image", required=True, help="本地图片路径")
    return root


def run(args):
    if args.execute is offline:
        return offline(args.input)
    if args.execute is goods:
        if getattr(args, "top", 0) < 0:
            raise ExportError("请用 --top 0 取全部，或指定正数名次")
        args.goods_id, args.c_id = set(args.goods_id or []), set(args.c_id or [])
    return args.execute(args)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parser().parse_args([arg for arg in argv if arg != "--json"])
        if not hasattr(args, "execute"):
            args.menu.print_help()
            return 0
        result = without_secrets(run(args))
        result.setdefault("summary", {}).update(count=len(result["records"]), errors=len(result["errors"]))
        result["status"] = "partial" if result["errors"] else "ok"
        if args.out:
            try:
                path = output(args.out, result)
                result = {k: v for k, v in result.items() if k != "records"}
                result["output"] = path
            except (*FAILURES, ImportError) as exc:
                result["errors"].append({"error": "导出失败，" + str(exc)})
                result["summary"]["errors"] = len(result["errors"])
                result["status"] = "partial"
    except SystemExit as exc:
        return int(exc.code or 0)
    except FAILURES as exc:
        result = {"status": "error", "message": str(exc)}
        if hasattr(exc, "candidates"):
            result["candidates"] = without_secrets(exc.candidates)
    print(json.dumps(result, ensure_ascii=False))
    return {"ok": 0, "partial": 1, "error": 2}[result["status"]]
