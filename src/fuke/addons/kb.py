"""Composable knowledge actions for 'fuke kb' and 'fuke knowledge'."""
from __future__ import annotations

import argparse
import json
import sys

from ..accounts import shop_client
from ..knowledge.commands import source
from ..knowledge.common import without_secrets
from ..knowledge.fuke_client import Shop
from ..state import Context
from . import init, _kb_duplicates, _kb_find
from ._goods_init_cli import Parser, execute_and_print, load, print_error, save
from ._kb_engine import ERRORS, Library, array, summary


ACTIONS = {
    "list": "查找知识、条件、问法和完整正文",
    "review": "只读检查同一条件下的重复内容、同问多答和空白文本",
    "duplicates": _kb_duplicates.DESCRIPTION,
    "add": "新建知识，可追加到已有条件或创建自定义场景",
    "edit": "按编号或匹配文字修改正文、标签或字段",
    "toggle": "启用或停用匹配的知识条目",
    "clean": "整理空行、行尾空格，可停用同条件重复项",
    "bind-agent": "将问法关联到指定智能体",
    "keywords": "修改自定义场景的问法、关键词或正则",
    "scene-delete": "按编号删除整个自定义场景，包含场景内的知识",
    "sync": "把匹配知识同步到一个或多个目标店铺",
    "apply": "逐项执行 JSON 中的动作或此前的预览计划",
}

FIELDS = ("repository", "scene_id", "condition_id", "content_id", "query", "current_enabled",
          "knowledge", "content", "condition", "payload", "enabled", "find", "replace_with",
          "agent_id", "agent_name", "title", "question", "reg_ex", "disable_duplicates",
          "target_shop_id", "replace", "sync_timeliness", "confirm_missing_condition", "service_preview",
          "strategy", "target_scene_id", "target_condition")


def boolean(value):
    if value.casefold() in ("on", "true", "1", "开", "启用"):
        return True
    if value.casefold() in ("off", "false", "0", "关", "停用"):
        return False
    raise argparse.ArgumentTypeError("请使用 true、false、on 或 off")


def object_value(s):
    value = json.loads(s)
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("需要 JSON 对象")
    return value


def parser():
    root = Parser(prog="fuke kb", description="问答知识库与自定义知识库。可从已有知识开始查询、维护、调优和验证，也可从表格配置。",
                  epilog="导出、按表反查和定向删除见 fuke knowledge。按买家原话查对话见 fuke chat。")
    actions = root.add_subparsers(dest="action", required=True, metavar="动作")
    _kb_find.register(actions.add_parser("find", help="离线查找知识表或快照，标出匹配片段"))
    for name, label in ACTIONS.items():
        p = actions.add_parser(name, description=label, help=label, allow_abbrev=False)
        p.add_argument("--snapshot", help="离线读取已有快照，可传文件、目录或 -")
        p.add_argument("--shop-id", type=int, action="append", help="来源店铺编号，可重复")
        p.add_argument("--shop", "--shop-name", help="来源店名")
        p.add_argument("--platform", help="来源平台")
        p.add_argument("--customer-id", type=int, help="主账号编号")
        p.add_argument("--customer", "--responsible", help="员工代查客户负责人")
        p.add_argument("--type", "--role", dest="role", choices=("center", "admin"))
        p.add_argument("--profile", help="登录别名")
        p.add_argument("--env", help="环境名或前缀")
        p.add_argument("--base-url", "--origin", help="接口地址")
        p.add_argument("--api-version", help="接口版本")
        p.add_argument("--home", help="配置目录")
        p.add_argument("--timeout", type=float, default=60)
        p.add_argument("--read-concurrency", type=int, default=8)
        p.add_argument("--preview", "--dry-run", action="store_true", help="只生成计划，不发起写请求")
        p.add_argument("-o", "--out", "--output", help="保存候选或判定结果（JSON 或 Excel）" if name == "duplicates"
                       else "保存完整 JSON，控制台显示摘要")
        p.add_argument("--json", action="store_true", help="默认以 JSON 输出")
        if name == "apply":
            p.add_argument("--input", "--plan", "-f", required=True, help="动作、动作列表、预览结果或 -")
            continue
        p.add_argument("--repository", choices=("qa", "custom", "all"), help="问答库、自定义库或全部")
        if name == "duplicates":
            _kb_duplicates.register(p)
            continue
        p.add_argument("--scene-id", type=int, help="场景编号", required=name == "scene-delete")
        if name == "scene-delete":
            continue
        if name in ("add", "keywords"):
            p.add_argument("--question", help="自定义场景的顾客问法")
            p.add_argument("--title", help="自定义场景标题或关键词组")
            p.add_argument("--reg-ex", "--regex", help="自定义场景匹配表达式")
        if name == "keywords":
            continue
        p.add_argument("--condition-id", type=int, help="条件编号")
        if name != "add":
            p.add_argument("--content-id", type=int, action="append", help="知识编号，可重复")
            p.add_argument("--query", help="正文包含的文字")
            p.add_argument("--knowledge", choices=("all", "agent", "normal"))
            p.add_argument("--current-enabled", type=boolean, help="按原开关状态筛选")
        if name in ("add", "edit", "bind-agent"):
            p.add_argument("--content", help="完整知识正文，关联智能体时可只提供【问法】")
            p.add_argument("--payload", type=object_value, help="知识条目字段 JSON 对象")
            p.add_argument("--agent-id", help="智能体编号")
            p.add_argument("--agent-name", help="智能体名称")
        if name == "add":
            p.add_argument("--condition", type=object_value, help="订单、商品、时效等条件 JSON 对象")
        if name == "edit":
            p.add_argument("--find", help="要逐字替换的原文")
            p.add_argument("--replace-with", help="替换文字，可传空字符串")
        if name in ("toggle", "add", "edit"):
            p.add_argument("--enabled", type=boolean, required=name == "toggle")
        if name == "clean":
            p.add_argument("--disable-duplicates", action="store_true", help="停用同一条件内重复的后续条目")
        if name == "sync":
            p.add_argument("--target-shop-id", type=int, required=True, action="append", help="目标店铺，可重复")
            p.add_argument("--replace", action="store_true", help="向服务请求覆盖已有匹配项")
            p.add_argument("--confirm-missing-condition", action="store_true", help="允许服务补齐缺失条件")
            p.add_argument("--sync-timeliness", type=int)
            p.add_argument("--service-preview", action="store_true", help="调用服务的 dry_run，不执行同步")
            p.add_argument("--strategy", choices=("native", "append"), help="服务同步，或按目标店查重后追加")
            p.add_argument("--target-scene-id", type=int, help="追加到目标场景编号")
            p.add_argument("--target-condition", type=object_value, help="替换目标店的商品、客服、时效等条件字段")
            p.add_argument("--agent-id", help="追加时使用目标店智能体编号")
            p.add_argument("--agent-name", help="追加时使用目标店智能体名称")
    init.register(actions)
    return root


def execute(args):
    if args.action == "duplicates" and (args.items is not None or args.items_file or args.candidates):
        return _kb_duplicates.judgments(args)
    snapshot = source(args.snapshot) if args.snapshot else None
    if args.action == "apply":
        data = load(args.input)
        ops = array(data.get("operations", data) if isinstance(data, dict) else data)
    else:
        ops = [{"action": args.action, **{k: v for k, v in vars(args).items()
                                          if k in FIELDS and v is not None}}]
    results = []
    ctx, client = None, None
    reviewed = 0
    for index, raw in enumerate(ops):
        if args.action == "apply" and (not isinstance(raw, dict) or raw.get("action") not in ACTIONS
                                      or raw.get("action") in ("apply", "duplicates")):
            results.append(dict(index=index, status="error", message="此项缺少可识别的知识动作"))
            continue
        op = without_secrets({k: v for k, v in raw.items() if k in FIELDS or k == "action"})
        sources = args.shop_id or array(raw.get("shop_id")) or [None]
        for shop_id in sources:
            try:
                if snapshot is not None:
                    cfg = snapshot["config"]
                    shop = Shop(int(cfg["shop_id"]), cfg.get("shop_name"), cfg.get("platform"))
                    if shop_id is not None and str(shop.id) != str(shop_id):
                        raise ValueError("快照的店铺编号与本项来源店不一致")
                else:
                    if client is None:
                        ctx = Context(args)
                        client = shop_client(ctx, args.customer_id, args.customer)
                    shop = client.select_shop(args.shop or raw.get("shop"), args.platform or raw.get("platform"), shop_id)
                library = Library(shop, ctx=ctx, client=client, snapshot=snapshot,
                                  preview=args.preview, concurrency=args.read_concurrency)
                if args.action == "duplicates":
                    results.extend(_kb_duplicates.scan(library, args))
                    continue
                for result in library.process(dict(op, shop_id=shop.id)):
                    results.append(dict(index=index, **result))
                reviewed += library.reviewed
            except ERRORS as exc:
                results.append(dict(index=index, shop_id=shop_id, status="error",
                                    message=str(exc), candidates=getattr(exc, "candidates", [])))
    if args.action == "duplicates":
        return _kb_duplicates.candidates(results)
    output = summary(results)
    if args.action == "review":
        output["summary"].update(active_checked=reviewed, findings=output["summary"].get("review", 0))
    return without_secrets(output)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    argv = sys.argv[1:] if argv is None else argv
    as_json = "--json" in argv
    argv = [arg for arg in argv if arg != "--json"]
    p = parser()
    try:
        if not argv:
            p.print_help()
            return 0
        args = p.parse_args(argv)
        args.json = as_json
        if args.action == "find":
            return _kb_find.show(args)
        if args.action not in ACTIONS:
            args.command = args.action
            return execute_and_print(args, init._execute)
        result = execute(args)
        if args.out:
            writer = _kb_duplicates.write if args.action == "duplicates" else save
            receipt = dict(status=result["status"], summary=result["summary"], output=writer(args.out, result))
            if result.get("errors"):
                receipt["errors"] = result["errors"]
            result = receipt
    except SystemExit as exc:
        return int(exc.code or 0)
    except ERRORS + (RuntimeError,) as exc:
        if argv and argv[0] not in ACTIONS and argv[0] != "find":
            return print_error(exc, as_json)
        result = {"status": "error", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return {"ok": 0, "partial": 1, "error": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
