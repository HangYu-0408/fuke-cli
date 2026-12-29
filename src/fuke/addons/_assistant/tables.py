"""在线表格目录、完整快照、逐格核对、整表或局部更新。"""
from __future__ import annotations

from pathlib import Path

from ...knowledge.common import normalize_name
from .._agent_open_cli import read_json
from .._agent_table import load_table, _table
from .._open_requests import route_id
from .agents import table_name
from .client import ERRORS, connect, identifier, records, settings, unique
from .table_create import create_table_verified
from .table_knowledge import (apply_table_patch, diff_snapshots, row_sha,
                              snapshot_sha, snapshot_to_csv, validate_snapshot)
from .workspace import atomic_write_json


def snapshot(api, key=None, name=None, *, keyword="", page=None, partial=False):
    catalog = api.list_table_knowledge()
    matches = [row for row in catalog if (identifier(row, "table_id") == str(key) if key
               else not name or normalize_name(name) == normalize_name(table_name(row)))]
    row = unique(matches, "表格知识")
    if str(row.get("shop_id", api.sid)) != str(api.sid):
        raise ValueError("表格所属店铺与目标不符。")
    key = identifier(row, "table_id")
    size = api.page_size or 200

    def get(number, length):
        return api.get_table_rows(key, page=number, page_size=length, keyword=keyword)

    if page is not None:
        data = get(page, size)
        source = records(data, "cell_data")
        count = data.get("count", len(source))
    else:
        source = api.pages(get, key="cell_data", size=size, partial=partial)
        count = len(source)
    issues = list(api.issues)
    headers, rows = _table(row.get("headers"), source, None, issues)
    result = {"id": key, "shop_id": api.sid, "name": table_name(row), "description": row.get("description") or "",
              "headers": headers, "rows": rows, "count": count, "issues": issues,
              "updated_at": row.get("updated_at"), "row_sha": [row_sha(x) for x in rows]}
    if page is not None or keyword:
        result["query"] = {"keyword": keyword, "page": page, "page_size": size}
    result["sha"] = snapshot_sha(result)
    return result


def save(api, before, desired):
    key = route_id(str(before["id"]))
    if before["rows"] != desired["rows"] or [h["header_name"] for h in before["headers"]] != [
            h["header_name"] for h in desired["headers"]]:
        api._multipart_request("POST", f"/tableKnowledge/uploadKnowledge/{key}", fields={"shop_id": api.sid},
                               file_field="table_file", filename="knowledge.csv", content=snapshot_to_csv(desired))
    api.call("PUT", f"/tableKnowledge/updateTableKnowledge/{key}", body={
        "table_name": desired["name"], "description": desired["description"], "headers": desired["headers"]})


def compare(expected, actual):
    from ..agent import _verify
    return _verify({**expected, "issues": expected.get("issues", [])}, actual, True)[0]


def update(api, args, before, source):
    result = {"id": before["id"], "shop_id": api.sid, "prewrite_readback": before}
    if before["issues"]:
        return dict(result, status="incomplete", verified=False, issues=before["issues"])
    if args.patch:
        desired, summary = apply_table_patch(before, settings(args.patch))
        result["patch_summary"] = summary
    else:
        if source is None:
            raise ValueError("请提供表格文件或 --patch 修改方案。")
        desired = {**before, **source}
        old = {h["header_name"]: h for h in before["headers"]}
        desired["headers"] = [{**old.get(h["header_name"], {}), **h} for h in desired["headers"]]
    diff = diff_snapshots(before, desired)
    result["changes"] = diff
    if args.preview:
        desired.update(count=len(desired["rows"]), sha=snapshot_sha(desired),
                       row_sha=[row_sha(row) for row in desired["rows"]])
        return dict(result, status="preview", candidate=desired, online_write_performed=False)
    if not diff["changed"]:
        return dict(result, status="unchanged", verified=True)
    issues = validate_snapshot(desired)
    if issues:
        return dict(result, status="invalid_input", verified=False, issues=issues)
    if args.output_dir:
        atomic_write_json(args.output_dir / "table-before.json", before)
    try:
        save(api, before, desired)
    except ERRORS as exc:
        result["write_error"] = str(exc)
    try:
        actual = snapshot(api, before["id"])
        check = compare(desired, actual)
        result.update(postwrite_readback=actual, verification=check, verified=check["verified"])
    except ERRORS as exc:
        result.update(readback_error=str(exc), verified=False)
    result["status"] = "updated" if result["verified"] else "unverified"
    if not result["verified"] and args.rollback_on_error:
        try:
            current = result.get("postwrite_readback") or snapshot(api, before["id"])
            if not compare(before, current)["verified"]:
                save(api, current, before)
            result["restoration"] = compare(before, snapshot(api, before["id"]))
        except ERRORS as exc:
            result["restoration"] = {"verified": False, "error": str(exc)}
    if args.output_dir:
        atomic_write_json(args.output_dir / "table-update.json", result)
    return result


def run(args):
    action = args.action
    path = getattr(args, "file", None) or getattr(args, "source", None)
    source, target = None, {}
    if action == "restore-table":
        path = args.snapshot
        target = read_json(path)
        target = target.get("prewrite_readback", target)
        if target.get("query") or target.get("issues") or str(target.get("count", len(target["rows"]))) != str(len(target["rows"])):
            raise ValueError("这是筛选或未完整取得的表格，请用完整快照恢复，或用 update-table 指定替换内容。")
        source = {k: target[k] for k in ("headers", "rows", "name", "description")}
    elif path:
        source = load_table(path, name=args.name, description=args.description, sheet=args.sheet,
                            headers_json=args.headers_json, comparing=action != "create-table")
        if source["issues"] and action in ("create-table", "update-table"):
            return {"status": "incomplete", "verified": False, "issues": source["issues"], "source": source}
    if action in ("create-table", "verify-online-table") and source is None:
        raise ValueError("请用 --input 或直接给出表格路径。")
    api = connect(args, target)
    if action == "list-tables":
        return {"shop_id": api.sid, "tables": api.list_table_knowledge(keyword=args.keyword)}
    if action == "create-table":
        return {"shop_id": api.sid, **create_table_verified(api, api.sid, source)}
    key = args.table_id or target.get("id")
    name = args.table_name or (source or {}).get("name")
    if action == "delete-table":
        if not (key or name):
            raise ValueError("请选择要删除的表格编号或表名")
        current = snapshot(api, key, name, partial=True)
        key = current["id"]
        if name and current["name"] != name:
            raise ValueError("指定表名与编号对应的表格不一致")
        result = {"shop_id":api.sid, "id":key, "name":current["name"], "count":current["count"]}
        if args.preview:
            return {**result, "status":"preview"}
        api.call("DELETE", "/tableKnowledge/deleteTableKnowledge/" + route_id(str(key)))
        gone = not any(identifier(v,"table_id") == str(key) for v in api.list_table_knowledge())
        return {**result,"status":"deleted" if gone else "still_present","verified":gone}
    if action in ("verify-online-table", "update-table") and path and not key and not name:
        name = Path(path).stem
    if action == "get-table":
        return snapshot(api, key, name, keyword=args.keyword, page=args.page, partial=True)
    if action == "restore-table" and (str(target.get("shop_id", api.sid)) != str(api.sid) or
                                       str(target.get("id", key)) != str(key)):
        raise ValueError("表格快照与恢复目标不一致。")
    before = snapshot(api, key, name, partial=True)
    if action == "verify-online-table":
        return {"id": before["id"], "shop_id": api.sid, **compare(source, before)}
    return update(api, args, before, source)
