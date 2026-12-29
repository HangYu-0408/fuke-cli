"""福客历史对话查询。接待记录按请求号查看，会话按 c_code 读取原文。"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import json
import sys

from ..accounts import shop_client
from ..cli import Parser, object_arg
from ..knowledge.common import ExportError, normalize_name, normalize_platform, without_secrets
from ..knowledge.fuke_client import SHANGHAI, _data, _records
from ..state import Context
from ._agent_open_cli import output_options, read_json
from ._author_io import pick, save_json
from ._bot_cli import online


def parser():
    root = Parser(prog="fuke chat", description="查福客历史对话，整理问答或核对实际回复。")
    root.add_argument("--json", action="store_true")
    actions = root.add_subparsers(dest="action", required=True)
    for name, label in (("records", "查买家问题和回复记录"), ("detail", "按请求号取记录详情"),
                        ("sessions", "列出会话编号"), ("messages", "按会话读取消息原文"),
                        ("search", "查找含关键词的会话，保留上下文")):
        p = actions.add_parser(name, help=label, description=label, allow_abbrev=False)
        online(p)
        output_options(p)
        p.add_argument("-i", "--input", "--snapshot", help="已有 JSON 或 -，只在本地查询")
        p.add_argument("--params", type=object_arg, default={}, help="列表或详情接口的补充参数，JSON 对象")
        if name == "detail":
            p.add_argument("--request-id", "--uid", required=True, help="接待记录的 request_id")
            continue
        p.add_argument("--date", "--day", type=date.fromisoformat, help="北京时间 YYYY-MM-DD，在线默认昨天")
        p.add_argument("--start", "--start-date", type=date.fromisoformat, help="开始日期")
        p.add_argument("--end", "--end-date", type=date.fromisoformat, help="结束日期，含当天")
        p.add_argument("--page", type=int, help="只读记录或会话列表的指定页，默认读完")
        if name == "records":
            p.add_argument("-q", "--keyword", default="", help="按福客接待记录关键词筛选")
        if name in ("messages", "search"):
            p.add_argument("--session-id", "--c-code", "--conversation-id", action="append", default=[],
                           help="会话 c_code，可重复，指定时直接查原文")
            p.add_argument("--message-params", type=object_arg, default={}, help="消息接口补充参数")
            p.add_argument("--message-page-size", type=int, help="消息分页大小，默认沿用 --page-size")
            p.add_argument("-q", "--keyword", "--text", action="append", default=[], required=name == "search",
                           help="任一关键词出现在原文中即保留整段会话，可重复")
    return root


def period(args):
    first = args.start or args.date or args.end
    if not first:
        if args.input:
            return {}
        first = datetime.now(SHANGHAI).date() - timedelta(days=1)
    last = args.end or args.date or first
    if last < first:
        raise ValueError("结束日期早于开始日期。")
    if args.action == "records":
        return {"start_time": first.isoformat(), "end_time": last.isoformat()}
    return {"start_time": int(datetime.combine(first, time.min, SHANGHAI).timestamp()),
            "end_time": int(datetime.combine(last, time.max, SHANGHAI).timestamp())}


def code(row):
    return str(pick(row, "c_code", "session_id", "_c_code", "conversation_id", "会话编号"))


def pages(client, shop, path, params, size, page, issues):
    # 接待接口的总数可能封顶，整页时继续查。重叠页按记录、会话或消息编号合并。
    rows, number, total = {}, page or 1, None
    sid = str(params.get("c_code", ""))
    while True:
        try:
            query = {**params, "page_size": size, "page": number}
            response = client._request("GET", path, query=query)
            data = _data(response)
            meta = data if isinstance(data, dict) else {}
            reported = str(pick(meta, "total_count", "total"))
            if reported.isdigit():
                total = int(reported)
            more = meta.get("has_more")
            if data is None:
                raise ExportError("接口没有返回列表。")
            if total == 0 and more is not True and not pick(meta, "list", "List", "rows", "records"):
                break
            batch = _records(response, "接待记录")
            actual = int(meta.get("page_size") or size)
            before = len(rows)
            for row in batch:
                if str(row.get("shop_id") or shop.id) != str(shop.id) or (sid and code(row) not in ("", sid)):
                    issues.append(f"{path} 第 {number} 页店铺或会话编号不符，跳过该条。")
                    continue
                if sid:
                    key = pick(row, "message_id", "id")
                elif "deepTuning" in path:
                    key = pick(row, "id", "request_id")
                else:
                    key = code(row)
                rows[str(key) if key != "" else json.dumps(row, sort_keys=True)] = row
            if page is not None:
                break
            missing = total is not None and len(rows) < total
            if not batch or more is False:
                if missing or more is True:
                    issues.append(f"{path} 已到末页，取得 {len(rows)}/{total if total is not None else '未知'} 条。")
                break
            if len(rows) == before or actual <= 0:
                raise ExportError("接口返回重复页或分页大小异常，后续记录未确认。")
            if more is not True and not missing:
                if len(batch) < actual or (total is not None and "deepTuning" not in path):
                    break
            number += 1
        except (ExportError, TypeError, ValueError, OSError) as exc:
            status = getattr(exc, "status", None)
            reason = f"HTTP {status}，{exc}" if status else str(exc)
            if status == 400:
                reason += " 请核对可查日期和分页大小。"
            message = f"{path} 第 {number} 页读取失败，{reason}"
            if not rows and not sid:
                raise ExportError(message) from exc
            issues.append(f"{sid} {message}".strip())
            break
    return list(rows.values())


def fetch(args, span, issues):
    client = shop_client(Context(args), args.customer_id, args.customer)
    shop = client.select_shop(args.shop, args.platform, args.shop_id)
    issues.extend(getattr(client, "shop_warnings", []))
    meta = {"shop_id": shop.id, "shop_name": shop.name, "platform": shop.platform, **span}
    if args.action == "detail":
        query = {**args.params, "shop_id": shop.id, "request_id": args.request_id}
        item = _data(client._request("GET", "/user-robot-message/record-detail", query=query))
        if not item:
            raise ExportError("未找到该请求的详情。")
        if (not isinstance(item, dict) or str(item.get("shop_id")) != str(shop.id)
                or str(item.get("request_id")) != args.request_id):
            raise ExportError("详情与请求号或店铺不符。")
        return meta, [item]
    size = args.page_size or 50
    if args.action == "records":
        query = {"search_type": 1, "score_min": 0, "score_max": 100, "key_words": args.keyword,
                 **span, **args.params}
        return meta, pages(client, shop, f"/deepTuning/getMsgList/{shop.id}", query, size, args.page, issues)
    if getattr(args, "session_id", None):
        rows = [{"c_code": key} for key in dict.fromkeys(args.session_id)]
    else:
        query = {"mode": 1, "key_words": "", "appoint_type": 1, "platform": shop.platform,
                 "start_rate": 0, "end_rate": 1, **span, **args.params}
        rows = pages(client, shop, f"/user-robot-message/record-list/{shop.id}", query, size, args.page, issues)
    if args.action != "sessions":
        for row in rows:
            sid = code(row)
            if not sid:
                issues.append("缺少会话编号，无法查询该条消息。")
                continue
            before = len(issues)
            query = {**span, "key_words": "", **args.message_params, "c_code": sid}
            row["messages"] = pages(client, shop, f"/user-robot-message/customer-record-list/{shop.id}",
                                    query, args.message_page_size or size, None, issues)
            row["messages_complete"] = before == len(issues)
    return meta, rows


def moment(row):
    value = str(pick(row, "m_time", "time", "timestamp", "send_time", "created_at", "CreatedAt",
                     "时间", "问题时间", "会话时间", "date"))
    try:
        if value.isdigit():
            return int(value) / (1000 if len(value) >= 12 else 1)
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=SHANGHAI)).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0


def text(row):
    value = pick(row, "text", "content", "message", "body", "内容", "消息内容", "消息原文", "ai_reply_content")
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, dict):
        info = value.get("info")
        value = pick(value, "content", "text", "desc", "title",
                     default=pick(info, "text", "content", "goods_name", "title", "desc") if isinstance(info, dict) else "")
    return str(value).translate(str.maketrans("", "", "\u200b\u0007\u200e"))


def local(args, span, issues):
    obj = read_json(args.input)
    meta = obj.get("metadata", {}) if isinstance(obj, dict) else {}
    if isinstance(obj, dict):
        if obj.get("status") == "error":
            raise ExportError(obj.get("message") or "原查询失败。")
        if obj.get("status") == "partial":
            issues.extend(obj.get("issues") or ["原文件仅包含部分查询结果。"])
    data = _data(obj)
    records = args.action in ("records", "detail")
    if isinstance(data, dict):
        keys = ("detail", "records", "full_records") if records else ("sessions", "conversations")
        if not code(data) and isinstance(data.get("messages"), list):
            keys += ("messages",)
        data = next((data[k] for k in (*keys, "list", "rows") if k in data), data)
    rows, groups = [], {}
    for row in data if isinstance(data, list) else [data]:
        if not isinstance(row, dict):
            issues.append("跳过格式无法识别的记录。")
            continue
        shop = {**meta, **row}
        if ((args.shop_id and str(shop.get("shop_id")) != str(args.shop_id))
                or (args.shop and normalize_name(shop.get("shop_name")) != normalize_name(args.shop))
                or (args.platform and normalize_platform(shop.get("platform")) != normalize_platform(args.platform))):
            continue
        if records:
            if args.action == "detail":
                if str(pick(row, "request_id", "_request_id")) == args.request_id:
                    return meta, [row]
                continue
            if span:
                day = datetime.fromtimestamp(moment(row), SHANGHAI).date().isoformat()
                if not span["start_time"] <= day <= span["end_time"]:
                    continue
            content = [row[k] for k in ("question", "last_question", "顾客原声", "问题", "reply", "answer",
                       "result_text", "AI客服回复", "result", "ai_params") if k in row]
            if not args.keyword or normalize_name(args.keyword) in normalize_name(json.dumps(content, ensure_ascii=False)):
                rows.append(row)
            continue
        sid = code(row) or (args.session_id[0] if len(getattr(args, "session_id", [])) == 1 else "")
        if getattr(args, "session_id", []) and sid not in args.session_id:
            continue
        if "messages" in row or not text(row):
            rows.append({**row, "c_code": sid})
        else:
            key = (shop.get("shop_id"), sid)
            group = groups.setdefault(key, {"shop_id": key[0], "c_code": sid, "messages": []})
            group["messages"].append(row)
    if args.action == "detail":
        raise ExportError("所给文件中未找到该请求。")
    return meta, rows + list(groups.values())


def execute(args):
    issues = []
    span = {} if args.action == "detail" else period(args)
    meta, rows = (local if args.input else fetch)(args, span, issues)
    if args.action == "detail":
        return {"metadata": meta, "detail": rows[0], "count": 1, "issues": issues}
    if args.action == "records":
        return {"metadata": meta, "records": rows, "count": len(rows), "issues": issues}
    sessions = []
    for row in rows:
        row["session_id"] = code(row)
        if args.action == "sessions":
            messages = row.pop("messages", None) or []
            if args.input and span and not any(span["start_time"] <= moment(m) <= span["end_time"]
                                                for m in [row, *messages] if isinstance(m, dict)):
                continue
        else:
            if not isinstance(row.get("messages"), list):
                issues.append(f"会话 {code(row)} 没有消息原文。")
                continue
            messages = []
            for msg in row["messages"]:
                if not isinstance(msg, dict):
                    issues.append(f"会话 {code(row)} 有无法读取的消息。")
                    continue
                shop_id = row.get("shop_id") or meta.get("shop_id")
                if ((code(msg) and code(row) and code(msg) != code(row)) or
                        (shop_id and str(msg.get("shop_id") or shop_id) != str(shop_id))):
                    issues.append(f"会话 {code(row)} 的消息归属不符，已跳过。")
                    row["messages_complete"] = False
                    continue
                if args.input and span and not span["start_time"] <= moment(msg) <= span["end_time"]:
                    continue
                msg.setdefault("text", text(msg))
                messages.append(msg)
            if args.input and span and not messages:
                continue
            if all(moment(m) for m in messages):
                messages.sort(key=moment)
            if args.keyword and not any(normalize_name(k) in normalize_name(text(m))
                                        for k in args.keyword for m in messages):
                continue
            row["messages"] = messages
        sessions.append(row)
    return {"metadata": meta, "sessions": sessions, "count": len(sessions), "issues": issues}


def main(argv=None):
    cli = parser()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        cli.print_help()
        return 0
    try:
        args = cli.parse_args(argv)
        result = without_secrets(execute(args))
        result["status"] = "partial" if result["issues"] else "ok"
        if args.out:
            try:
                save_json(args.out, result)
                result = {k: v for k, v in result.items() if k not in ("detail", "sessions", "records")}
                result["file"] = args.out
            except OSError as exc:
                result["status"] = "partial"
                result["issues"].append(f"结果未能保存，{exc}")
    except SystemExit as exc:
        return exc.code
    except (ExportError, ValueError, TypeError, OSError, OverflowError) as exc:
        result = {"status": "error", "message": str(exc)}
        if hasattr(exc, "candidates"):
            result["candidates"] = exc.candidates
    print(json.dumps(result, ensure_ascii=False))
    return {"ok": 0, "partial": 1, "error": 2}[result["status"]]
