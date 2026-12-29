"""商品、分类和模板的逐项回执。"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import time

from .shop import FAILURES
from .uploads import checkpoint


def mutate(result, call):
    result["attempted"] = True
    try:
        return call()
    except FAILURES as exc:
        result.setdefault("write_response_errors", []).append(str(exc) or type(exc).__name__)
        return None


def batch(shop, args, work, execute, *, errors=(), warnings=(), workers=1, extra=None, group_by=None):
    """Each task owns its result. Only the collecting thread writes progress."""
    report = {"context": shop.context, "results": [], "errors": list(errors), "warnings": list(warnings),
              **(extra or {})}

    work = [{"index": i, **row} for i, row in enumerate(work)]

    def one(item):
        result = {k: item[k] for k in ("index", "source", "id", "c_id", "action") if k in item}
        try:
            execute(item, result)
            result.setdefault("status", "verified" if result.get("attempted") else "skipped")
        except FAILURES as exc:
            result.update(status="unverified" if result.get("attempted") or result.get("status") else "failed",
                          error=str(exc) or type(exc).__name__)
        return result

    def collect():
        if workers == 1:
            yield from map(one, work)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                groups = {}
                for i, item in enumerate(work):
                    key = group_by(item) if group_by else i
                    groups.setdefault(key, []).append(item)
                jobs = [pool.submit(lambda rows: list(map(one, rows)), group) for group in groups.values()]
                for task in as_completed(jobs):
                    yield from task.result()

    last = None
    for result in collect():
        report["results"].append(result)
        if result.get("error"):
            issue = {k: result[k] for k in ("index", "id", "c_id", "error") if k in result}
            if result.get("write_response_errors"):
                issue["error"] += "，写入回执 " + "，".join(result["write_response_errors"])
            report["errors"].append(issue)
        if args.out and (last is None or time.monotonic() - last >= 1 or result.get("error")):
            checkpoint(args.out, {**report, "execution_in_progress": True})
            last = time.monotonic()
    report["results"].sort(key=lambda row: row["index"])
    counts = Counter(r["status"] for r in report["results"])
    report["summary"] = {k: counts[k] for k in ("verified", "skipped", "unverified", "failed")}
    report["summary"].update(total=len(report["results"]), errors=len(report["errors"]),
                             warnings=len(report["warnings"]))
    return report
