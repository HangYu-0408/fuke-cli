"""Knowledge spreadsheet builder, upload and task status."""
from __future__ import annotations

from pathlib import Path
import time

from ..knowledge.common import ExportError
from ._ops_files import records, value, workbook

FIELDS = {
    "question": "知识问题(必填)", "content": "知识内容(必填)", "bind": "绑定商品 (商品id或指定分类)",
    "order_status": "订单状态", "timeliness": "知识时效", "presale": "预售状态", "csr": "限定客服",
    "human_collab": "人机协同开关", "smart_transfer": "智能转接开关", "night_watch": "夜间值守开关",
}
DONE = {"done", "success", "succeeded", "completed", "complete", "finished", "ok"}
FAILED = {"failed", "fail", "failure", "error", "errored", "cancelled", "canceled"}


def prepare(args):
    data = [] if args.action == "import-template" else records(args.input, args.sheet)
    lines, issues = [], []
    for i, item in enumerate(data, 1):
        if not isinstance(item, dict):
            issues.append({"index": i, "error": "请提供包含知识问题和内容的记录。"})
            continue
        row = {k: item.get(k, item.get(h, item.get(h.replace("(必填)", ""), ""))) for k, h in FIELDS.items()}
        for k, v in row.items():
            if isinstance(v, list):
                row[k] = "\n".join(map(value, v))
        if not value(row["question"]).strip() or not value(row["content"]).strip():
            issues.append({"index": i, "error": "知识问题或内容缺失。"})
        for k in ("human_collab", "smart_transfer", "night_watch"):
            if row[k] and row[k] not in ("开启", "关闭"):
                issues.append({"index": i, "field": k, "error": "请核对开关值，历史模板为开启或关闭。"})
        lines.append(row)
    if args.action in ("import-build", "import-template"):
        path = Path(args.out).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        workbook(path, list(FIELDS.values()), [list(r.values()) for r in lines], "导入模板")
        result = {"output": str(path.resolve())}
    else:
        result = {"items": lines}
    return {**result, "status": "partial" if issues else "ok", "count": len(lines), "issues": issues}


def status(service, task_id):
    args = service.args
    query = {"shop_id": service.shop.id, "task_id": task_id}
    start, count = time.monotonic(), 0
    while True:
        count += 1
        data = service.call("GET", "/kb/importKBQaCSV/task", query=query)
        if not isinstance(data, dict) or not data.get("status"):
            raise ValueError("导入任务没有返回状态。")
        state = str(data["status"]).lower().strip()
        if state == "not_found":
            return {"status": "unverified" if task_id is not None else "no_task", "task": data, "polls": count}
        if (task_id is not None and str(data.get("task_id")) != str(task_id)
                or str(data.get("shop_id", service.shop.id)) != str(service.shop.id)):
            return {"status": "unverified", "polls": count, "task": data,
                    "error": "返回的导入任务与请求的任务或店铺不一致。"}
        verdict = "done" if state in DONE else "failed" if state in FAILED else "running"
        if state == "partial" or (verdict == "done" and int(data.get("failed_count") or 0) > 0):
            verdict = "partial"
        elapsed = time.monotonic() - start
        if verdict != "running" or not args.wait or (
                args.wait_timeout is not None and elapsed >= args.wait_timeout):
            return {"status": verdict, "task": data, "polls": count}
        delay = max(0, args.interval)
        if args.wait_timeout is not None:
            delay = min(delay, args.wait_timeout - elapsed)
        time.sleep(delay)


def online(service):
    args = service.args
    if args.action == "import-status":
        return status(service, args.task_id)
    path = Path(args.input).expanduser()
    if not path.is_file():
        raise ValueError(f"找不到文件 {path}。")
    if args.preview:
        return {"status": "preview", "sent": False, "file": path.name,
                "shop_id": args.shop_id, "shop": args.shop}
    sid = service.shop.id
    data = service.call("POST", "/kb/importKBQaCSV", file=path, body={"shop_id": sid})
    result = {"status": "submitted", "response": data}
    if not isinstance(data, dict):
        data = {}
    if data.get("already_running") in (True, "true", "1") or str(data.get("shop_id", sid)) != str(sid):
        return {**result, "status": "unverified",
                "error": "服务返回了已有任务或其他店铺的任务，未确认本次文件导入。请用 import-status 核对。"}
    if args.wait:
        if data.get("task_id") is None:
            result.update(status="unverified", error="未返回任务编号，请按店铺查询导入状态。")
        else:
            try:
                result.update(status(service, data["task_id"]))
            except (ValueError, ExportError) as exc:
                result.update(status="unverified", error=str(exc))
    return result
