"""fuke agent 的智能体、在线表格、场景和诊断入口。"""
from __future__ import annotations

from pathlib import Path

from ..knowledge.common import ExportError, without_secrets
from ._agent_open_cli import input_file, output_options


def online(p):
    group = p.add_argument_group("店铺与身份")
    group.add_argument("--shop", "--shop-name", help="店铺名")
    group.add_argument("--shop-id", type=int, help="店铺编号")
    group.add_argument("--platform", help="平台名")
    group.add_argument("--customer", "--responsible", help="员工代客户操作时的负责人")
    group.add_argument("--customer-id", type=int, help="客户主账号编号")
    group.add_argument("--profile", help="本机登录别名")
    group.add_argument("--role", "--type", choices=("center", "admin"))
    group.add_argument("--env", help="环境、前缀或地址")
    group.add_argument("--base-url", "--origin", help="临时接口地址")
    group.add_argument("--api-version", help="接口版本")
    group.add_argument("--home", help="本机配置目录")
    group.add_argument("--timeout", type=float, default=60, help="单次请求超时秒数")
    group.add_argument("--page-size", type=int, help="单页条数")


def table_target(p):
    p.add_argument("--table-id", help="表格编号")
    p.add_argument("--table-name", help="线上表格名称")


def target(p):
    p.add_argument("--agent-id", help="智能体编号")
    p.add_argument("--agent-name", "--agent", help="当前智能体名称")


def editor(p):
    p.add_argument("--name", help="新名称")
    p.add_argument("--description", help="场景描述")
    p.add_argument("--description-file", help="场景描述文本文件")
    p.add_argument("--prompt", help="提示词原文")
    p.add_argument("--prompt-file", help="提示词文本文件")
    p.add_argument("--fields", "--params", help="补充接口字段的 JSON 对象或文件")
    for field in ("goods", "sku", "order"):
        p.add_argument("--related-" + field, type=int, help="覆盖对应的关联设置")


def scene_options(p, scope=3):
    p.add_argument("--scene-id", "--knowledge-id", type=int, help="场景编号")
    p.add_argument("--condition-id", type=int, help="指定已有条件，保留原知识并追加")
    p.add_argument("--scope", "--industry-system-type", type=int, default=scope, help="知识库范围编号")
    p.add_argument("--filters", help="场景筛选 JSON 对象或文件")
    p.add_argument("--condition-json", help="条件字段 JSON 对象或文件")
    p.add_argument("--content-json", help="知识内容设置 JSON 对象或文件")
    p.add_argument("--reg-ex", default="", help="新建场景的匹配规则")
    p.add_argument("--title", default="", help="新建场景标题")


def register(commands):
    def command(action, title, module, aliases=(), *, local=False, folder=False):
        p = commands.add_parser(action, aliases=list(aliases), description=title, help=title, allow_abbrev=False)
        p.set_defaults(action=action, module=module)
        if not local:
            online(p)
        if folder:
            p.add_argument("--output-dir", type=Path, help="保存快照或证据的目录")
        output_options(p)
        return p

    command("login", "验证现有登录及可见店铺（首次登录用 fuke auth login）", "account")
    command("list-shops", "列出当前身份可见店铺", "account")
    p = command("normalize-url", "解析服务地址，不联网", "local", local=True)
    p.add_argument("url")
    p.add_argument("--api-version")
    p = command("create-version", "从提示词和可选快照建立本地版本", "local", local=True)
    p.add_argument("workspace", type=Path)
    p.add_argument("project_id")
    p.add_argument("version_id")
    p.add_argument("prompt_file")
    p.add_argument("--kind", default="candidate")
    p.add_argument("--parent-version-id")
    p.add_argument("--snapshot", "--baseline-json")
    p = command("prompt-check", "核对提示词引用和占位符", "local", local=True)
    p.add_argument("--original", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--limit", type=int)
    p = command("plan-agent-change", "离线生成提示词差异和变更包", "local", local=True, folder=True)
    p.add_argument("--baseline-json", required=True)
    p.add_argument("--prompt-file")
    p.add_argument("--description-file")
    p.add_argument("--prompt")
    p.add_argument("--description")
    p.add_argument("--table-names-json")
    p.add_argument("--required-literals-json")
    p.add_argument("--allow-table-reference-changes", action="store_true", help="兼容旧版，默认记录差异")
    p.add_argument("--allow-placeholder-changes", action="store_true", help="兼容旧版，默认记录差异")
    p = command("check-agent-conflict", "离线检查两份智能体配置是否冲突", "local", local=True)
    p.add_argument("--baseline-json", required=True)
    p.add_argument("--current-json", required=True)
    p = command("verify-agent-readback", "离线比对变更包与已回读的结果", "local", local=True)
    p.add_argument("--bundle-dir", "--change-bundle", type=Path, required=True)
    p.add_argument("--readback-json", required=True)
    for action, title, aliases in (
        ("list-agents", "列出本店智能体", ["list"]),
        ("discover-agent", "定位智能体并导出配置、目标和表格目录", ["discover"]),
        ("snapshot-agent", "读取当前配置，可保存为恢复快照", ["snapshot", "get-agent", "agent-detail"]),
        ("inspect-agent-tables", "核实提示词、编辑器标签和线上表格引用", []),
        ("create-agent", "新建智能体并回读", []),
        ("update-agent", "按指定字段修改智能体并回读", ["update"]),
        ("publish-agent-change", "发布变更包或直接发布指定字段", ["publish", "publish-agent"]),
        ("restore-agent", "从快照恢复已有智能体并回读", ["restore", "rollback-agent"]),
        ("delete-agent", "删除智能体并复查列表", ["delete"]),
    ):
        p = command(action, title, "agents", aliases, folder=action != "list-agents")
        target(p)
        if action in ("create-agent", "update-agent", "publish-agent-change"):
            editor(p)
        if action == "publish-agent-change":
            p.add_argument("--change-bundle", type=Path)
            p.add_argument("--confirmation-json", help="选填，核对旧版确认文件")
        if action == "restore-agent":
            p.add_argument("--snapshot", "--snapshot-json", "--input", "-f", required=True)
        if action in ("create-agent", "update-agent", "publish-agent-change", "restore-agent", "delete-agent"):
            p.add_argument("--preview", action="store_true", help="只读线上资料并生成请求，不写入")

    p = command("list-tables", "列出线上表格及字段", "tables")
    p.add_argument("--keyword", default="")
    p = command("delete-table", "删除指定表格，回读店铺表格目录核对", "tables")
    table_target(p)
    p.add_argument("--preview", action="store_true")
    p = command("get-table", "分页查询或取得完整表格快照", "tables", ["snapshot-table", "export-table"])
    table_target(p)
    p.add_argument("--keyword", default="")
    p.add_argument("--page", type=int)
    for action, title in (("create-table", "新建线上表格，逐格回读并核实字段"),
                          ("verify-online-table", "将源文件与线上表格逐格比对"),
                          ("update-table", "替换数据或按修改方案更新表格并回读"),
                          ("restore-table", "从完整快照恢复线上表格")):
        p = command(action, title, "tables", folder=action in ("update-table", "restore-table"))
        if action != "create-table":
            table_target(p)
        if action != "restore-table":
            input_file(p, "表格源文件")
            for field in ("sheet", "name", "description", "headers-json"):
                p.add_argument("--" + field)
        else:
            p.add_argument("--snapshot", "--input", "-f", required=True)
        if action in ("update-table", "restore-table"):
            if action == "update-table":
                p.add_argument("--patch", help="含 operations 的 JSON 对象或文件")
            else:
                p.set_defaults(patch=None)
            p.add_argument("--preview", action="store_true")
            p.add_argument("--rollback-on-error", action="store_true", help="更新未核实后尝试写回原表并再核对")

    for action, title, aliases in (
        ("list-scenes", "搜索场景、条件和知识", ["scenes", "get-scene"]),
        ("create-scene", "新建场景并回读，也可复用已有问法", []),
        ("bind-agent", "新建或复用场景并绑定智能体，可批量追加", ["bind-scene", "bind-agent-scene"]),
        ("inspect-agent-scene-binding", "核对智能体的场景绑定", ["bindings"]),
    ):
        p = command(action, title, "scenes", aliases)
        scene_options(p, None if action == "inspect-agent-scene-binding" else 3)
        target(p)
        p.add_argument("--target-json")
        p.add_argument("--question")
        p.add_argument("--keyword")
        p.add_argument("--product-id", "--product")
        p.add_argument("-f", "--input", help="批量问法文件")
        p.add_argument("--preview", action="store_true")

    p = command("products", "按名称或平台商品编号查焦点商品", "dialogue", ["search-products"])
    p.add_argument("--keyword", default="")
    p = command("list-csrs", "列出可用于测试的客服", "dialogue")
    p.add_argument("--keyword", default="", help="按名称或编号筛选客服")
    p = command("ask", "通过店铺测试窗提问，可核对智能体和知识命中情况", "dialogue")
    target(p)
    p.add_argument("--product-id", "--product", help="焦点商品的平台编号")
    p.add_argument("--scene-id", "--knowledge-id", help="期望命中的场景编号")
    p.add_argument("--condition-id", help="期望命中的条件编号")
    p.add_argument("--content-id", help="期望命中的知识内容编号")
    p.add_argument("--question", "--test-question", help="顾客问法")
    p.add_argument("--also", action="append", default=[], help="另开对话实测，可重复")
    p.add_argument("--order-type", type=int, default=1)
    p.add_argument("--csr-id", type=int, default=0)
    p.add_argument("--specify-type", type=int, default=0)
    p.add_argument("--dialogue-json", help="测试窗参数 JSON 对象或文件")

    for action, title, aliases in (
        ("run-current-regression", "实测当前线上配置，保存多轮对话、判定和证据", ["regression"]),
        ("enrich-regression-logs", "为已有回归结果补日志，不重发对话", []),
        ("query-sls-trace", "按业务请求编号追踪日志", ["trace"]),
        ("search-sls-logs", "按时间及聊天原文搜索日志", ["search-logs"]),
    ):
        p = command(action, title, "diagnostics", aliases, folder=True)
        target(p)
        p.add_argument("--log-proxy", help="日志代理 HTTPS 地址")
        p.add_argument("--ca-file", help="代理使用的证书文件")
        p.add_argument("--log-mode", choices=["proxy", "direct"])
        p.add_argument("--sls-config", help="直连的日志配置文件")
        p.add_argument("--max-pages", type=int, help="按需指定查询页数")
        if action in ("query-sls-trace", "search-sls-logs"):
            search = action == "search-sls-logs"
            p.add_argument("--start-time", required=search)
            p.add_argument("--end-time", required=search)
            p.add_argument("--max-candidates", type=int)
            if search:
                p.add_argument("--keyword", required=True)
            else:
                p.add_argument("--uid", "--request-id", required=True)
        else:
            regression = action == "run-current-regression"
            p.add_argument("--sls-traces", choices=("none", "failures", "all"),
                           default="none" if regression else "failures")
            p.add_argument("--empty-retries", type=int, default=2)
            p.add_argument("--buffer-seconds", type=int, default=120)
            if regression:
                scene_options(p, None)
                p.add_argument("--target-json")
                p.add_argument("--test-cases-json", "--input", "-f", required=True)
                p.add_argument("--any-agent", action="store_true", help="仅评估回复，不要求命中指定智能体")
                p.add_argument("--check-binding", action="store_true", help="附加场景绑定信息")
                p.add_argument("--dialogue-json", help="测试窗参数 JSON 对象或文件")
            else:
                p.add_argument("--run-json", "--input", "-f", required=True)


def account(args):
    from ..accounts import shop_client
    from ..state import Context
    ctx = Context(args)
    client = shop_client(ctx, args.customer_id, args.customer)
    shops = client.filter_shops(client.list_shops(), args.shop, args.platform, args.shop_id)
    result = {"role": ctx.role, "count": len(shops), "issues": client.shop_warnings}
    if args.action == "login":
        return dict(result, status="authenticated", visible_shop_count=len(shops))
    return dict(result, shops=[{"shop_id": s.id, "shop_name": s.name, "platform": s.platform} for s in shops])


def execute(args):
    from importlib import import_module
    try:
        if args.module == "account":
            result = account(args)
        elif args.module == "local":
            from ._assistant.agents import local
            result = local(args)
        else:
            result = import_module("._assistant." + args.module, __package__).run(args)
    except ExportError as exc:
        result = {"error": str(exc)}
        if hasattr(exc, "candidates"):
            result["candidates"] = exc.candidates
    except (TypeError, KeyError, AttributeError, IndexError) as exc:
        result = {"error": "输入或接口返回结构不完整。", "kind": type(exc).__name__}
        if isinstance(exc, KeyError):
            result["missing_field"] = str(exc)
    result = without_secrets(result)
    summary = {k: result[k] for k in ("status", "error", "issues", "verified", "id", "agent_id", "shop_id",
               "scene_id", "count", "counts", "failures", "diagnosis_status", "message", "candidate_ready",
               "changed_cell_count", "safe_to_write", "agent_hit", "binding_hit", "sls_enrichment") if k in result}
    counts = result.get("counts") or {}
    log_counts = (result.get("sls_enrichment") or {}).get("counts", {})
    failed = (result.get("error") or result.get("issues") or result.get("verified") is False or
              result.get("ok") is False or result.get("safe_to_write") is False or result.get("failures") or
              counts.get("technical_error") or counts.get("failed") or counts.get("uncertain") or
              log_counts.get("errors") or result.get("complete") is False or
              result.get("diagnosis_status") == "ownership_unverified")
    return result, summary, "", int(bool(failed))
