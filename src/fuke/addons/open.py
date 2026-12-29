"""福客开放平台。生成字段、离线预览或调用独立的连接操作。"""
from argparse import SUPPRESS

from ..knowledge.common import ExportError
from ..state import Context
from ._agent_open_cli import Parser, input_file, output_options, read_json, run
from ._open_fields import draft, from_detail
from ._open_requests import ROUTES, clean, endpoint, request, request_token, route_id


_LABELS = {
    "access": "查看开放平台权限", "list": "列出 OpenAPI 连接", "detail": "查询 OpenAPI 连接详情",
    "references": "查看连接被哪些店铺和智能体引用", "methods": "查询可选方法",
    "openapi-test": "测试商家接口", "openapi-create": "新建 OpenAPI 连接",
    "openapi-update": "更新 OpenAPI 连接",
    "delete": "核对类型并删除 OpenAPI 连接", "logs": "查询调用日志", "log": "查看单次调用详情",
}


def _parser():
    root = Parser(prog="fuke open", description="商家 OpenAPI 字段与连接。draft、routes、preview 离线可用。",
                  epilog="原生动作加 --preview 仅预览。省略时会实际请求福客，保存和删除会直接生效。")
    root.add_argument("--preview", action="store_true", help="原生动作只预览，不发送")
    commands = root.add_subparsers(dest="command", required=True, metavar="命令")
    fields = commands.add_parser("draft", aliases=["fields"], help="根据商家响应或请求与响应样例生成字段草稿")
    input_file(fields, "商家 JSON 样例，- 表示标准输入")
    fields.add_argument("--response", help="直接指定响应文件，按原始字段解析")
    fields.add_argument("--request", help="另行指定请求样例文件")
    fields.add_argument("--attrs", help="另行指定动态属性映射文件")
    output_options(fields)

    shared = Parser(add_help=False)
    shared.add_argument("--profile", help="本机身份别名")
    shared.add_argument("--type", "--role", dest="role", help="客户 center 或员工 admin")
    shared.add_argument("--customer-id", type=int, help="员工代客户操作时指定主账号 user_id")
    shared.add_argument("--customer", "--responsible", help="员工按负责人定位客户")
    shared.add_argument("--env", help="环境名、服务前缀或地址")
    shared.add_argument("--base-url", "--origin", help="本次使用的福客服务地址")
    shared.add_argument("--api-version", help="福客登录环境的接口版本")
    shared.add_argument("--open-path", help="开放平台接口根路径，默认 /api/open-platform/v1")
    shared.add_argument("--home", help="本机配置目录")
    shared.add_argument("--timeout", type=float, default=60, help="请求超时秒数")
    output_options(shared)
    commands.add_parser("routes", parents=[shared], help="离线查看原生动作、请求方式和地址")
    actions = {"preview": "离线预览原生动作，默认 openapi-test", "export": "把连接详情转为编辑或测试配置",
               "test": "读取已保存的 OpenAPI 连接，并实际调用商家接口一次", **_LABELS}
    for op, title in actions.items():
        p = commands.add_parser(op, parents=[shared], help=title, description=title)
        if op == "preview":
            p.add_argument("action", nargs="?", default="openapi-test", help="动作名，详见 routes")
            p.set_defaults(preview=True)
        else:
            p.add_argument("--preview", action="store_true", default=SUPPRESS, help="离线显示脱敏请求，不发送")
        p.add_argument("target", nargs="?", help="连接或调用记录 ID")
        p.add_argument("--id", help="也可直接在动作名后填写 ID")
        p.add_argument("-f", "--file", "--input", help="请求体或导出的详情 JSON，- 表示标准输入")
        p.add_argument("-q", "--query", action="append", default=[], help="查询参数 名称=值，可重复")
        p.add_argument("--days", type=int, default=3, help="logs 查询天数，默认近 3 个自然日")
        p.add_argument("--request-id", help="保存或删除时使用的请求编号")
        if op == "export":
            p.add_argument("--for-test", action="store_true", help="生成测试配置")
        if op == "preview" or op.startswith("openapi-"):
            p.add_argument("--url", help="提供或覆盖商家接口地址")
            p.add_argument("--http-method", help="提供或覆盖商家请求方式，如 GET、POST")
    return root


def _object(path):
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("请提供 JSON 对象。")
    return data


def _draft(args):
    sample = read_json(args.response or args.file or args.source)
    wrapped = (not args.response and isinstance(sample, dict) and "response" in sample
               and ("request" in sample or "attrs" in sample or len(sample) == 1))
    response = sample["response"] if wrapped else sample
    inputs = sample.get("request", {}) if wrapped else {}
    attrs = sample.get("attrs") if wrapped else None
    if args.request:
        inputs = _object(args.request)
    if args.attrs:
        attrs = _object(args.attrs)
    return draft(inputs, response, attrs)


def _export(detail, cid, for_test, *, reuse_values=False):
    if isinstance(detail, dict) and "url" not in detail and "data" in detail:
        detail = detail["data"]
    if not isinstance(detail, dict):
        raise ValueError("没有读到连接详情。")
    try:
        return from_detail(detail, cid, for_test, reuse_values=reuse_values)
    except (KeyError, AttributeError, TypeError) as exc:
        raise ValueError(f"请核对连接详情的地址、名称、请求头和方法配置。{exc}") from None


def _test_saved(ctx, args, cid):
    if args.file:
        raise ValueError("test 使用已保存的连接。要指定测试文件，请用 openapi-test -f 文件。")
    route_id(cid)
    if args.preview:
        detail = request(ctx, "detail", args, cid, None)
        plan = request(ctx, "openapi-test", args, cid, None)
        plan.update(detail_url=detail["url"], note="仅预览，未读取连接。执行时读取详情后用现有配置测试一次商家接口。")
        return plan
    token = request_token(ctx, args)
    detail = request(ctx, "detail", args, cid, None, token=token)
    data = _export(detail, cid, True, reuse_values=True)
    return request(ctx, "openapi-test", args, cid, data, token=token)


def _operation(args):
    if args.command in ("draft", "fields"):
        return _draft(args)
    if args.command == "export" and args.file:
        return _export(_object(args.file), args.id or args.target, args.for_test)
    ctx = Context(args)
    if args.command == "routes":
        return {op: " ".join(endpoint(ctx, op, args.open_path)) for op in ROUTES}

    op = args.action if args.command == "preview" else args.command
    saved_test = op == "test"
    if op == "export" or saved_test:
        op = "detail"
    if op not in ROUTES:
        if op.lower().endswith(".json") or op == "-":
            args.file, op = op, "openapi-test"
        else:
            raise ValueError("未识别的动作，请用 fuke open routes 查看可用动作。")
    target = args.target
    if ROUTES[op][0] in ("POST", "PUT") and not args.file and target and target.lower().endswith(".json"):
        args.file, target = target, None
    if args.id and target and args.id != target:
        raise ValueError("命令中给了两个不同的 ID，请核对目标。")
    cid = args.id or target
    if saved_test:
        return _test_saved(ctx, args, cid)
    data = None
    if ROUTES[op][0] in ("POST", "PUT"):
        data = _object(args.file) if args.file or not args.url else {}
        if args.url:
            data["url"] = args.url
        if args.http_method:
            data["http_method"] = args.http_method.upper()
    elif args.file:
        raise ValueError("该动作没有请求体，可用 -q 传递查询参数。")
    result = request(ctx, op, args, cid, data)
    if args.command == "export" and not args.preview:
        return _export(result, cid, args.for_test)
    return result


def _execute(args):
    try:
        result = clean(_operation(args))
    except ExportError as exc:
        raise ValueError(str(exc)) from None
    summary = {"action": args.command}
    message = ""
    if args.command in ("draft", "fields"):
        summary.update(input_count=len(result["input_binding"]), output_count=len(result["output_config"]))
        if args.out:
            message = f"已生成 {summary['input_count']} 个顶层入参、{summary['output_count']} 个顶层出参。"
    elif isinstance(result, dict):
        summary.update({k: result[k] for k in ("preview", "sent", "would_write", "success", "id") if k in result})
        if args.out and result.get("preview"):
            message = result.get("note", "")
    return result, summary, message, int(summary.get("success") is False)


def main(argv=None):
    return run(_parser(), argv, _execute)
