"""Staff and shop operations. Input and output work independently of the desktop."""
from __future__ import annotations

import argparse
import json
import sys
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from ..knowledge.common import ExportError, without_secrets
from . import _ops_accounts as clients, _ops_groups as groups, _ops_import as imports, _ops_shop as shop
from . import _ops_knowledge as knowledge
from ._ops_api import Service, batch_result
from ._ops_files import records, save

ERRORS = (ValueError, TypeError, ExportError, KeyError, OSError, AttributeError, BadZipFile, ParseError)
INCOMPLETE = {"unverified", "partial", "failed", "ambiguous", "conflict", "not_found", "changed"}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f"{self.prog} 参数有误，{message}")


def params(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("需要 JSON 对象。")
    return value


def parser():
    root = Parser(prog="fuke ops", description="客户、店铺、客服分组、模板同步和知识导入。默认输出 JSON。")
    sub = root.add_subparsers(dest="action", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-o", "--out", "--output", help="保存 JSON、CSV 或 Excel 明细")
    common.add_argument("--json", action="store_true", help="输出 JSON")
    common.add_argument("--preview", action="store_true", help="仅预览，跳过写请求。部分预览仍需读取当前数据")
    online = argparse.ArgumentParser(add_help=False, parents=[common])
    online.add_argument("--role", "--type", choices=["center", "admin"])
    online.add_argument("--profile", help="已登录身份")
    online.add_argument("--env", help="环境别名、域名前缀或完整根地址")
    online.add_argument("--base-url", "--origin")
    online.add_argument("--api-version")
    online.add_argument("--home")
    online.add_argument("--timeout", type=float, default=60)
    online.add_argument("--customer", "--responsible", help="客户负责人")
    online.add_argument("--customer-id", type=int, help="客户主账号 user_id")
    online.add_argument("--shop-id", type=int, help="店铺编号")
    online.add_argument("--shop", "--shop-name", help="店铺名称")
    online.add_argument("--platform", help="店铺平台或平台代码")

    def cmd(key, help_text, *, local=False, input_file=False):
        p = sub.add_parser(key, help=help_text, description=help_text, parents=[common if local else online])
        if input_file:
            p.add_argument("-f", "--input", required=True, help="JSON、CSV、XLSX、Markdown 表格或 - 读取 JSON")
            p.add_argument("--sheet", help="工作表名称")
        return p

    cmd("customer", "员工查询负责人服务详情")
    cmd("platforms", "员工查询当前环境支持的平台名称和编号")
    for action, title in (("shops", "查看现有店铺和配置状态"),
                          ("authorizations", "查询各店铺平台授权状态和到期时间")):
        p = cmd(action, title)
        p.add_argument("--keyword")
        p.add_argument("--c-type", type=int, default=1)
        p.add_argument("--page-size", type=int, default=20)
        p.add_argument("--customer-view", action="store_true", help="员工按客户身份查看可配置的店铺")
        p.add_argument("--params", type=params, default={})
    p = cmd("shop-state", "启用或停用选定店铺并回读")
    p.add_argument("--enable", type=int, required=True, help="后台 enable 状态码，当前 1 启用、2 停用")
    cmd("groups", "查看客服分组")
    cmd("group-create", "创建或复用客服分组").add_argument("--name", action="append", required=True)
    for action, title in (("group-rename", "按编号重命名账号级客服分组"),
                          ("group-delete", "删除账号级客服分组，所有引用该组的功能将失效")):
        p = cmd(action, title)
        p.add_argument("--group-id", type=int, required=True, help="客服分组编号")
        if action == "group-rename":
            p.add_argument("--name", required=True, help="新的分组名称")
    for action, title in (("accounts", "读取客服列表与分组，可保存为 JSON 快照"),
                          ("groups-plan", "按客服名单比对现有分组，支持离线快照"),
                          ("groups-apply", "应用客服名单或计划，逐一核对修改结果")):
        p = cmd(action, title, input_file=action != "accounts")
        p.add_argument("--page-size", type=int, default=20)
        p.set_defaults(keyword=None)
        if action == "accounts":
            p.add_argument("--keyword")
        else:
            p.add_argument("--snapshot", help="离线比对用 accounts JSON。实际写入时读取最新分组")
            p.add_argument("--person-match", action="store_true", help="允许匹配去掉已知平台前缀的完整个人标识")
            p.add_argument("--create-missing", action="store_true", help="应用名单时创建缺失的分组")
    cmd("erp-accounts", "查看客户已有的 ERP 账户")
    p = cmd("product-knowledge", "按福客商品编号查询商品知识或直接绑定该商品的问答")
    p.add_argument("--commodity-id", "--id", "--goods-id", type=int, action="append", required=True,
                   help="福客商品编号，可重复指定。平台商品编号可先用 goods match 转换")
    p.add_argument("--repository", choices=("product", "qa", "custom", "all"), default="product",
                   help="默认商品知识，qa 问答库，custom 自定义库，all 同时查三处")
    p.add_argument("--read-concurrency", type=int, default=8, help="读取知识库的并发数")
    p = cmd("qa-triggers", "按条件查询或更新自动发送方式，或提交原始触发配置数组")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--data", help="福客的触发配置 JSON 数组")
    source.add_argument("-f", "--input", "--data-file", help="读取 JSON 数组或请求体，- 从标准输入读取")
    source.add_argument("--condition-id", action="append", type=int, help="知识条件编号，可重复指定。默认仅查询")
    p.add_argument("--repository", choices=("qa", "custom", "all"), default="all", help="查找条件的库")
    p.add_argument("--auto-send-types", help="1 人机协同、2 智能转接、3 夜间值守。用逗号或数组给出，[] 清空")
    p.add_argument("--read-concurrency", type=int, default=8, help="读取知识库的并发数")
    cmd("conflicts", "查询已配置知识数量")
    cmd("sync-code", "生成模板店铺码，会替换该店原有店铺码")
    cmd("configured", "设置店铺知识已配置标记").add_argument("--configured", type=int, choices=(0, 1), required=True)
    for name, title in [("industries", "读取店铺行业包"), ("subscribe", "订阅行业包并复查"),
                        ("unsubscribe", "退订行业包并复查"), ("scenarios", "检索知识场景分类")]:
        p = cmd(name, title)
        p.add_argument("--params", type=params, default={}, help="附加接口字段 JSON")
        if name in ("subscribe", "unsubscribe"):
            p.add_argument("--industry-id", type=int, required=True)
        if name == "scenarios":
            p.add_argument("--system-type", type=int, default=1)
    cmd("match", "查询问句的知识召回").add_argument("-q", "--question", action="append", required=True)
    cmd("sync-modules", "查看模板同步的模块编号", local=True)
    cmd("sync-resolve", "从店铺码识别模板店铺").add_argument("--code", required=True)
    p = cmd("sync", "同步模板店配置到选定店铺，默认合并")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--source-shop-id", type=int)
    source.add_argument("--code")
    p.add_argument("--modules", required=True, help="模块名称或编号，以逗号分隔")
    p.add_argument("--timeliness", type=int, default=0, help="0 忽略时效、1 同步、2 跳过带时效项")
    p.add_argument("--replace", action="store_true", help="覆盖目标模块已有数据")
    cmd("import-template", "生成知识导入空表，提供 --out 路径", local=True)
    cmd("import-build", "从结构化行生成导入表，提供 --out 路径", local=True, input_file=True)
    cmd("import-check", "读取和核对导入表", local=True, input_file=True)
    for name, title in (("import-submit", "提交知识导入文件，可选等待导入完成"),
                        ("import-status", "读取导入状态和逐条错误")):
        p = cmd(name, title)
        if name == "import-submit":
            p.add_argument("-f", "--input", required=True, help="导入文件")
        else:
            p.add_argument("--task-id", help="导入任务编号，省略时按店铺查询")
        p.add_argument("--wait", action="store_true", help="等待导入终态")
        p.add_argument("--wait-timeout", type=float, help="等待秒数")
        p.add_argument("--interval", type=float, default=10, help="查状态的间隔秒数")
    cmd("batch-read", "读取多店清单、交接表分组或操作清单", local=True, input_file=True)
    p = cmd("batch", "逐行运行清单，保留每项结果，可重跑失败清单", input_file=True)
    p.add_argument("--action", dest="default_action", help="清单未指定操作时使用的命令名")
    p.add_argument("--retry-out", help="单独保存未完成项的输入清单，供核查后重新执行")
    return root


ALIASES = {"操作": "action", "平台类型": "platform", "店铺名称": "shop", "店铺名": "shop", "店铺": "shop", "shop_name": "shop",
           "店铺编号": "shop_id", "平台": "platform", "负责人": "customer", "客户负责人": "customer",
           "主账号编号": "customer_id", "启停值": "enable", "交接表名称": "handover", "目标文件": "input"}


def batch(args):
    sources = records(args.input, args.sheet)
    output, handovers = [], {}
    options = parser()
    for pos, source in enumerate(sources, 1):
        item = {"index": pos}
        try:
            row = {ALIASES.get(k.strip(), k.strip()): v for k, v in source.items()}
            if args.action == "batch-read":
                if row.get("handover"):
                    handovers.setdefault(row["handover"], []).append(row.get("shop"))
                item.update(row)
                item.setdefault("status", "ok")
            else:
                action = row.pop("action", None) or args.default_action
                if not action or action in ("batch", "batch-read"):
                    raise ValueError("请用 action 列或 --action 指定单项命令。")
                item.update(action=action, input=dict(row))
                argv = [action]
                for key in ("profile", "env", "base_url", "api_version", "role", "home", "customer",
                            "customer_id", "shop_id", "shop", "platform", "timeout"):
                    if action in ("import-template", "import-build", "import-check", "sync-modules"):
                        break
                    if getattr(args, key, None) is not None:
                        row.setdefault(key, getattr(args, key))
                for key, val in row.items():
                    if key == "handover" or val is None or val is False:
                        continue
                    if key in ("out", "output") and action not in ("import-build", "import-template"):
                        continue
                    flag = "--" + key.replace("_", "-")
                    if action == "qa-triggers" and key in ("data", "auto_send_types") and isinstance(val, list):
                        val = json.dumps(val, ensure_ascii=False)
                    for single in (val if isinstance(val, list) else [val]):
                        argv.append(flag)
                        if single is not True:
                            argv.append(json.dumps(single, ensure_ascii=False) if isinstance(single, dict) else str(single))
                if args.preview:
                    argv.append("--preview")
                if action in ("import-template", "import-build", "import-check") and args.preview:
                    result = {"status": "preview", "sent": False}
                else:
                    result = execute(options.parse_args(argv))
                item.update(status=result.get("status", "ok"), result=result)
                if item["status"] in INCOMPLETE:
                    item["error"] = result.get("error", "部分结果尚未核实。")
        except ERRORS as exc:
            item.update(status="failed", error=str(exc))
        output.append(item)
    result = batch_result(output)
    if args.action == "batch-read":
        result["handovers"] = handovers
    else:
        result["retry"] = [{"action": r["action"], **r["input"]} for r in output
                           if r["status"] in INCOMPLETE and "action" in r]
        if args.retry_out:
            result["retry_file"] = save(args.retry_out, {"items": without_secrets(result["retry"])})
    return result


def execute(a):
    if a.action in ("batch", "batch-read"):
        return batch(a)
    if a.action in ("import-template", "import-build", "import-check"):
        if a.action != "import-check" and not a.out:
            raise ValueError("请用 --out 指定 Excel 文件。")
        return imports.prepare(a)
    if a.action == "sync-modules":
        return {"status": "ok", "items": [{"id": k, "name": v} for k, v in shop.MODULES.items()]}
    service = Service(a)
    if a.action == "product-knowledge":
        return knowledge.product_knowledge(service)
    if a.action == "qa-triggers":
        return knowledge.qa_triggers(service)
    if a.action == "platforms":
        return {"status": "ok", "items": service.management("GET", "/backend/base/get-platform-list")}
    if a.action == "customer":
        return {"status": "ok", "customer_id": service.uid, "data": clients.detail(service)}
    if a.action in ("shops", "authorizations"):
        return clients.listing(service)
    if a.action == "shop-state":
        return clients.set_shop_state(service)
    if a.action == "groups":
        return {"status": "ok", "items": groups.groups(service)}
    if a.action in ("group-rename", "group-delete"):
        return groups.edit_group(service)
    if a.action == "group-create":
        output = []
        for name in a.name:
            try:
                output.append(groups.ensure(service, name, a.preview))
            except ERRORS as exc:
                output.append({"status": "failed", "name": name, "error": str(exc)})
        return batch_result(output)
    if a.action == "accounts":
        return groups.discover(service)
    if a.action in ("groups-plan", "groups-apply"):
        return groups.assignments(service)
    if a.action in ("import-submit", "import-status"):
        return imports.online(service)
    return shop.run(service)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    for handle in (sys.stdout, sys.stderr):
        if hasattr(handle, "reconfigure") and not handle.isatty():
            handle.reconfigure(encoding="utf-8")
    try:
        args = parser().parse_args([x for x in argv if x != "--json"] or ["--help"])
        result = without_secrets(execute(args))
        if args.out and args.action not in ("import-template", "import-build"):
            result["output"] = save(args.out, result)
        code = int(result.get("status") in INCOMPLETE)
    except SystemExit as exc:
        return int(exc.code or 0)
    except ERRORS as exc:
        result = {"status": "error", "error": str(exc)}
        if hasattr(exc, "candidates"):
            result["candidates"] = without_secrets(exc.candidates)
        code = 2
    print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
