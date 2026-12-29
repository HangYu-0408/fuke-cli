"""Public CLI. Optional commands own their argument parsing and exit codes."""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import sys

from . import __version__
from .knowledge.common import ExportError

ADDONS = {
    "goods": "商品知识、规格信息和批量开关", "init": "兼容旧版配置表命令",
    "agent": "智能体、场景和表格", "open": "开放平台", "kb": "问答与自定义知识库配置、维护、调优和验证",
    "ops": "客户、店铺、客服分组与批量配置",
    "chat": "查福客对话原文，为知识编写和配置验证提供依据", "follow": "智能跟单话术", "catalog": "尺码表、热度和商品专项",
    "author": "从业务资料和对话编写问答与推理知识",
    "directory": "负责人店铺和授权清单",
}
KB_ACTIONS = {"list", "review", "duplicates", "find", "add", "edit", "toggle", "clean", "bind-agent", "sync", "apply", "keywords", "scene-delete"}


def installed(name):
    return importlib.util.find_spec("fuke.addons." + name) is not None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ExportError(f"{self.prog} 参数有误，{message}。可加 --help 查看示例。")


def object_arg(value):
    data = json.loads(value)
    if not isinstance(data, dict):
        raise argparse.ArgumentTypeError("需要 JSON 对象")
    return data


def parser():
    common = Parser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--json", action="store_true", help="输出 JSON（业务命令默认开启）")
    common.add_argument("--profile", help="本机身份别名")
    common.add_argument("--type", "--role", dest="role", choices=("center", "admin"),
                        help="客户用 center，员工用 admin")
    common.add_argument("--env", help="环境名、服务前缀或地址")
    common.add_argument("--base-url", "--origin", help="临时接口根地址，可带路径")
    common.add_argument("--api-version", help="接口版本，如 v1")
    common.add_argument("--home", help="本地配置目录，默认 ~/.fuke")
    common.add_argument("--timeout", type=float, help="单个网络请求的超时秒数，默认 60")
    extras = [name for name in ADDONS if name != "init" and installed(name)]
    root = Parser(prog="fuke", parents=[common], allow_abbrev=False,
                  description="福客 CLI · 为客户和员工快速配置店铺、商品与知识",
                  formatter_class=argparse.RawTextHelpFormatter,
                  epilog="其他命令，使用 fuke <命令> --help 查看用法\n" +
                         "\n".join(f"  {name:12} {ADDONS[name]}" for name in extras))
    root.add_argument("--version", action="version", version="%(prog)s " + __version__)
    domains = root.add_subparsers(dest="domain")

    def domain(name, description):
        group = domains.add_parser(name, parents=[common], help=description, description=description)
        group.set_defaults(usage_parser=group)
        actions = group.add_subparsers(dest="action")

        def command(key, help_text, **kwargs):
            return actions.add_parser(key, parents=[common], help=help_text, description=help_text,
                                      allow_abbrev=False, **kwargs)
        return command

    env = domain("env", "配置或临时选择服务环境")
    env("list", "查看已配置的地址与当前环境", aliases=["show"])
    configure = env("set", "登记环境名和服务前缀、域名或完整接口根地址")
    configure.add_argument("name")
    configure.add_argument("address")
    env("use", "设为默认环境").add_argument("name")
    env("clear", "取消默认环境，继续使用身份对应的地址")

    auth = domain("auth", "登录、接续验证和切换身份")
    for name, label in (("login", "登录福客中心或管理后台"), ("continue", "提交图片或短信验证码")):
        cmd = auth(name, label)
        if name == "login":
            cmd.add_argument("login_role", nargs="?", choices=("center", "admin"))
            cmd.add_argument("--token", help="已有的登录令牌")
            cmd.add_argument("--remember", action="store_true", help="验证通过后在本机记住账号和密码，用于下次登录")
        else:
            cmd.add_argument("--refresh", action="store_true", help="刷新管理后台图片验证码")
            cmd.add_argument("--resend", action="store_true", help="重新申请短信，后台会先刷新图片")
        cmd.add_argument("--username", "-u", help="登录账号")
        cmd.add_argument("--password", help="密码，也可用环境变量、标准输入或交互输入")
        cmd.add_argument("--credentials-stdin", "--stdin", action="store_true", help="从标准输入读取 JSON 登录资料")
        cmd.add_argument("--captcha", help="图片验证码")
        cmd.add_argument("--captcha-id", help="登录验证码编号")
        cmd.add_argument("--sms-code", "--sms", help="短信验证码")
    auth("status", "查看本机状态").add_argument("--verify", action="store_true", help="同时向服务核实当前权限")
    auth("list", "列出已保存和待验证的所有身份")
    auth("use", "把 --profile 指定的身份设为默认")
    auth("logout", "清除本机当前身份的登录或待验证记录")
    auth("forget", "移除当前身份记住的账号密码，保留有效会话")

    def customer_flags(cmd):
        cmd.add_argument("--customer", "--responsible", help="客户负责人全名")
        cmd.add_argument("--customer-id", type=int, help="客户主账号 user_id")

    def shop_flags(cmd, batch=False):
        customer_flags(cmd)
        cmd.add_argument("--shop", "--shop-name", action="append" if batch else "store",
                         help="店铺全名" + ("，可重复指定" if batch else ""))
        cmd.add_argument("--shop-id", type=int, action="append" if batch else "store",
                         help="店铺编号" + ("，可重复指定" if batch else ""))
        cmd.add_argument("--platform", help="平台代码或名称")
        if batch:
            cmd.add_argument("--all-shops", action="store_true", help="导出全部匹配的可见店铺")

    customer = domain("customer", "员工查询或定位客户")
    for name, desc in (("list", "查询客户，默认取全部分页"), ("resolve", "定位唯一客户主账号")):
        cmd = customer(name, desc)
        cmd.add_argument("--customer", "--responsible", help="客户负责人")
        if name == "list":
            cmd.add_argument("--page", type=int, help="只取指定页")
        else:
            cmd.add_argument("--customer-id", type=int)
        cmd.add_argument("--shop", help="按店铺名查询")
        cmd.add_argument("--phone", help="按手机号查询")
        cmd.add_argument("--username", help="按客户登录名查询")
        cmd.add_argument("--page-size", type=int, default=100)
        cmd.add_argument("--params", type=object_arg, help="补充或覆盖客户查询字段的 JSON 对象")

    shop = domain("shop", "查看账号可见的店铺")
    for name, desc in (("list", "列出可见店铺"), ("get", "按编号或名称定位唯一店铺")):
        cmd = shop(name, desc)
        shop_flags(cmd)
        if name == "list":
            cmd.add_argument("--query", help="店铺名包含的文字")

    knowledge = domain("knowledge", "知识导出、快照制表、反查与删除" +
                       ("。问答库和自定义库的维护见 fuke kb --help" if installed("kb") else ""))
    for name, desc in (("export", "按店铺批量导出，传 --snapshot 时离线制表"),
                       ("snapshot", "仅下载知识快照"),
                       ("rebuild", "从已有 --snapshot 离线重做 Excel"),
                       ("lookup", "读取 Excel，指定快照或店铺可反查知识编号"),
                       ("preview", "从 Excel 与快照或当前店铺生成删除清单，不执行删除"),
                       ("delete", "按 --plan 清单在线处理，返回逐条结果和报告")):
        cmd = knowledge(name, desc)
        if name not in ("delete", "rebuild"):
            shop_flags(cmd, batch=name in ("export", "snapshot"))
        if name == "delete":
            customer_flags(cmd)
            cmd.add_argument("--plan", required=True, help="预览生成的清单 JSON，或 - 从标准输入读取清单")
            cmd.add_argument("--concurrency", type=int, default=4, help="并行处理的条件组数")
        if name != "rebuild":
            cmd.add_argument("--read-concurrency", type=int, default=8, help="读取分页时的并发数")
        if name in ("lookup", "preview"):
            cmd.add_argument("--workbook", "--xlsx", required=True, help="知识 Excel，含隐藏行")
        if name not in ("snapshot", "delete"):
            cmd.add_argument("--snapshot", "--input", required=name == "rebuild",
                             action="append" if name in ("export", "rebuild") else "store",
                             help="源快照 JSON 或快照目录，- 从标准输入读取")
        if name in ("snapshot", "export", "rebuild"):
            cmd.add_argument("--repository", choices=("all", "qa", "custom"), help="全部、问答或自定义库")
            if name != "snapshot":
                cmd.add_argument("--knowledge", choices=("all", "normal", "agent"), help="全部、普通或绑定 Agent")
            if name != "rebuild":
                cmd.add_argument("--params", type=object_arg, help="补充知识查询字段的 JSON 对象")
        if name != "lookup":
            cmd.add_argument("--output-dir", "--out", "-o", default="exports", help="结果目录，默认 exports")
    return root


def dispatch(args):
    if args.domain == "knowledge":
        from .knowledge.commands import run
        return run(args)
    from . import accounts
    from .state import Context
    if getattr(args, "login_role", None):
        args.role = args.login_role
    handler = {"auth": accounts.auth, "env": accounts.environment,
               "customer": accounts.customer_command, "shop": accounts.shops}[args.domain]
    return handler(Context(args), args)


def route(argv):
    """Forward leading shared options to the selected business command."""
    index = 0
    options = {"--profile", "--type", "--role", "--env", "--base-url", "--origin",
               "--api-version", "--home", "--timeout"}
    while index < len(argv):
        key, sep, _ = argv[index].partition("=")
        if key == "--json":
            index += 1
        elif key in options:
            index += 1 if sep else 2
        else:
            break
    if index >= len(argv):
        return argv
    domain = argv[index]
    if domain == "knowledge" and index + 1 < len(argv) and argv[index + 1] in KB_ACTIONS:
        domain = "kb"
    if domain in ADDONS:
        return [domain, *argv[index + 1:], *argv[:index]]
    return argv


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    argv = route(argv)
    if argv and argv[0] in ADDONS and installed(argv[0]):
        try:
            return importlib.import_module("fuke.addons." + argv[0]).main(argv[1:])
        except (ExportError, ModuleNotFoundError) as error:
            print(json.dumps({"status":"error", "message":str(error)}, ensure_ascii=False))
            return 2
    root = parser()
    try:
        defaults = argparse.Namespace(profile=None, role=None, env=None, base_url=None,
                                      api_version=None, home=None, timeout=60)
        args = root.parse_args(argv, namespace=defaults)
        if not getattr(args, "action", None):
            getattr(args, "usage_parser", root).print_help()
            return 0
        result = dispatch(args)
    except ExportError as error:
        result = {"status": "error", "message": str(error)}
        if hasattr(error, "candidates"):
            result["candidates"] = error.candidates
        if hasattr(error, "kind"):
            result["kind"] = error.kind
    except (ValueError, OSError, EOFError, KeyError, TypeError, AttributeError, IndexError) as error:
        result = {"status": "error", "message": "请检查文件路径、输入内容和服务返回的数据格式。",
                  "kind": type(error).__name__}
        if isinstance(error, OSError) and error.filename:
            result.update(path=str(error.filename), message=error.strerror)
    result.setdefault("version", __version__)
    print(json.dumps(result, ensure_ascii=False))
    if result.get("status") == "error":
        return 2
    return int(result.get("status") in ("partial", "cancelled", "completed_with_failures"))


if __name__ == "__main__":
    raise SystemExit(main())
