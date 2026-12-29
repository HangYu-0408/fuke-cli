"""Export and edit ordered follow-up tasks for both shop API versions."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path

from ._goods_init_online import shop_options
from ._ops_api import Service
from ._ops_files import records, save
from ..knowledge.common import ExportError

API = {"v1": "/followOrder/config", "v2": "/v2followOrder/config"}
ERRORS = (ValueError, TypeError, KeyError, ExportError, OSError, IndexError)


def scenes(api, version):
    errors = []
    for name in ([version] if version != "auto" else ("v2", "v1")):
        try:
            data = api.call("GET", API[name] + "/shopConfigTypes", query={"shop_id": api.shop.id})
            if isinstance(data, dict):
                data = data.get("list")
            if data:
                return name, data
        except ExportError as exc:
            errors.append(f"{name} {exc}")
    if errors:
        raise ExportError("、".join(errors))
    return version, []


def listing(api, base, scene, page_size):
    page, seen = 1, set()
    while True:
        data = api.call("GET", base + "/list", query={
            "shop_id": api.shop.id, "config_type": scene, "page": page, "page_size": page_size})
        batch = data.get("list") or []
        if not batch:
            if len(seen) < int(data.get("total") or 0):
                raise ValueError("场景任务分页返回不完整")
            return
        for row in batch:
            if row["id"] in seen:
                raise ValueError("场景任务分页出现重复编号")
            seen.add(row["id"])
            yield row
        if data.get("total") is not None and len(seen) >= int(data["total"]):
            return
        page += 1


def as_table(tasks):
    result = []
    for task in tasks:
        for i, item in enumerate(task.get("contents") or [], 1):
            result.append({"场景编号": task["config_type"], "任务编号": task["id"],
                           "任务名": task["name"], "轮次": item.get("round", i),
                           "话术": item.get("content", ""), "延时": item.get("after_minute"),
                           "时间单位": item.get("after_time_unit", 2),
                           "话术类型": item.get("speech_type", 1),
                           "意图块": item.get("ai_intent_blocks") or []})
    return result


def group_rows(data):
    grouped = {}
    for i, row in enumerate(data, 1):
        if "contents" in row:
            yield row
            continue
        try:
            scene = int(row.get("场景编号", row.get("config_type")))
            tid = int(row.get("任务编号", row.get("id")) or 0)
            name = str(row.get("任务名", row.get("name", "")))
            obj = grouped.setdefault((scene, tid, name), {"config_type": scene, "id": tid, "name": name, "contents": []})
            item = {"round": int(row.get("轮次", row.get("round", len(obj["contents"]) + 1)))}
            for col, field in (("延时", "after_minute"), ("时间单位", "after_time_unit"), ("话术类型", "speech_type")):
                if col in row or field in row:
                    item[field] = int(row.get(col, row.get(field)))
            if "话术" in row or "content" in row:
                item["content"] = row.get("话术", row.get("content"))
            if "意图块" in row:
                blocks = row["意图块"]
                item["ai_intent_blocks"] = json.loads(blocks) if isinstance(blocks, str) else blocks
            obj["contents"].append(item)
        except ERRORS as exc:
            yield {"_error": f"记录 {i} 无法解析：{exc}"}
    yield from (obj for obj in grouped.values() if obj["contents"])


def compose(original, changes, shop_id):
    data = {"goods_type": 1, "goods_ids": [], "relation_sku_ids": [], "time_type": 1,
            "start_time": "", "end_time": "", "target_type": 1, "target_tag_ids": [], "consult_status": 0,
            "deposit_mode": 1, "deposit_end": 0, "deposit_start": 0, "csr_relation_type": 1,
            "csr_type": 0, "csr_ids": [], "disturb_limit_enable": 2, "disturb_limit": 24,
            "buyer_transfer_filter_enable": 1, "buyer_transfer_filter_value": 30,
            "buyer_transfer_filter_unit": 1, "buyer_order_filter_enable": 2,
            "buyer_order_filter_value": 24, "buyer_order_filter_unit": 2}
    data.update(deepcopy(original))
    data.update({k:v for k,v in changes.items() if k != "contents" and v is not None})
    data["shop_id"] = shop_id
    data["config_type"] = int(data["config_type"])
    if not original:
        data.pop("id", None)
    old = {int(r.get("round", i)): dict(r) for i,r in enumerate(original.get("contents") or [],1)}
    seen = set()
    for i, edit in enumerate(changes.get("contents") or [], 1):
        pos = int(edit.get("round", i))
        if pos in seen:
            raise ValueError(f"第 {pos} 轮出现两个输入，无法判断使用哪条")
        seen.add(pos)
        current = old.setdefault(pos, {"speech_type": 1, "after_minute": 1, "after_time_unit": 2,
                                     "send_time_mode": 1, "specify_end_time": 0, "specify_start_time": 0})
        if "content" in edit and "web_content" not in edit and current.get("content") != edit["content"]:
            from html import escape
            current["web_content"] = escape(edit["content"]).replace("\n", "<br>")
        current.update(edit)
        current.update(round=pos)
    data["contents"] = [old[n] for n in sorted(old)]
    for row in data["contents"]:
        row.pop("id", None)
    return data


def apply_task(api, base, edit, args):
    if edit.get("_error"):
        raise ValueError(edit["_error"])
    scene = int(edit["config_type"])
    tid = int(edit.get("id") or 0)
    tasks = list(listing(api, base, scene, args.page_size))
    if tid:
        found = [t for t in tasks if int(t["id"]) == tid]
        if not found:
            raise ValueError(f"当前店铺场景没有任务 {tid}")
    else:
        found = [t for t in tasks if t["name"] == edit.get("name")]
        if len(found) > 1:
            raise ValueError("同名任务不唯一，请指定任务编号")
        tid = int(found[0]["id"]) if found else 0
    old = api.call("GET", f"{base}/{tid}") if tid else {}
    if args.action == "delete":
        if not tid:
            return {"status":"absent"}
        if args.preview:
            return {"status":"preview", "delete":tid, "name":old["name"]}
        api.call("DELETE", base + "/delete", query={"shop_id":api.shop.id, "id":tid})
        after = list(listing(api, base, scene, args.page_size))
        return {"status":"deleted" if all(t["id"] != tid for t in after) else "unverified", "id":tid}
    payload = compose(old, edit, api.shop.id)
    if not payload.get("name") or not payload.get("contents"):
        raise ValueError("新任务需要名称和至少一轮话术")
    action = "update" if old else "create"
    if args.preview:
        return {"status":"preview", "action":action, "body":payload}
    api.call("PUT" if old else "POST", base + "/" + action, body=payload)
    if not tid:
        found = [t for t in listing(api, base, scene, args.page_size) if t["name"] == payload["name"]]
        if len(found) != 1:
            return {"status":"unverified", "action":action, "name":payload["name"]}
        tid = found[0]["id"]
    actual = api.call("GET", f"{base}/{tid}")
    def visible(t):
        return (t.get("name"), [(r.get("content") or "", r.get("after_minute"),
                r.get("after_time_unit") or 2, r.get("speech_type") or 1, r.get("ai_intent_blocks") or [])
                for r in t.get("contents") or []])
    ok = visible(actual) == visible(payload)
    return {"status":"verified" if ok else "unverified", "id":tid, "action":action,
            "rounds":len(actual.get("contents") or [])}


def run(args):
    if args.action == "convert":
        return {"items":list(group_rows(records(args.input)))}
    api = Service(args)
    version, types = scenes(api, args.follow_version)
    result = {"shop_id":api.shop.id, "follow_version":version, "items":[], "errors":[]}
    if args.action == "scenes":
        return {**result, "items":types}
    ids = {int(t["config_type_id"]) for t in types}
    if not ids:
        raise ValueError("当前店铺没有可用跟单场景，可核对店铺权限或选择跟单版本")
    base = API[version]
    if args.action in ("upload","edit","delete"):
        if args.input:
            edits = group_rows(records(args.input))
        else:
            if args.scene is None or not args.task:
                raise ValueError("请指定 --scene 和 --task，或使用 --input")
            patch = {"config_type":args.scene,"id":args.task}
            if args.name is not None:
                patch["name"] = args.name
            if args.text is not None:
                patch["contents"] = [{"round":args.round,"content":args.text}]
            edits = [patch]
        for index, edit in enumerate(edits, 1):
            try:
                if not edit.get("_error") and int(edit["config_type"]) not in ids:
                    raise ValueError("当前店铺没有该跟单场景")
                item = apply_task(api, base, edit, args)
                result["items"].append(item)
                if item["status"] == "unverified":
                    result["errors"].append({"index":index,"message":"提交后未核实，请回查"})
            except ERRORS as exc:
                result["errors"].append({"index":index, "message":str(exc)})
    else:
        for scene in ([args.scene] if args.scene else sorted(ids)):
            try:
                for task in listing(api, base, scene, args.page_size):
                    if args.task and int(task["id"]) != args.task:
                        continue
                    if args.action == "export":
                        task = api.call("GET", f"{base}/{int(task['id'])}")
                    result["items"].append({**task,"config_type":scene})
            except ERRORS as exc:
                result["errors"].append({"scene":scene,"message":str(exc)})
    return result


def main(argv=None):
    p = argparse.ArgumentParser(prog="fuke follow", description="查询跟单场景、导出话术、修改轮次和批量上传")
    p.add_argument("action", choices=["scenes","list","export","convert","upload","edit","delete"])
    shop_options(p, 50)
    p.add_argument("--follow-version", choices=["auto","v1","v2"], default="auto")
    p.add_argument("--scene", type=int)
    p.add_argument("--task", type=int)
    p.add_argument("--round", type=int, default=1)
    p.add_argument("--name")
    p.add_argument("--text")
    p.add_argument("--input", "-f", help="JSON、Excel 或 CSV 任务和轮次")
    p.add_argument("--out","--output","-o")
    p.add_argument("--preview", action="store_true", help="查看写入内容")
    p.add_argument("--json", action="store_true")
    args=p.parse_args(argv)
    try:
        result = run(args)
        result["status"] = "partial" if result.get("errors") else "ok"
        result["count"] = len(result["items"])
        if args.out:
            persisted = result
            if args.action == "export" and Path(args.out).suffix.lower() in (".xlsx",".csv"):
                persisted = {**result,"items":as_table(result["items"])}
            result["output"] = save(args.out, persisted)
            if not args.json:
                result.pop("items")
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] == "partial")
    except ERRORS as exc:
        print(json.dumps({"status":"error","message":str(exc)}, ensure_ascii=False))
        return 2
