"""Composable online collection, offline workbooks and deletion by manifest."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

from .. import __version__
from ..accounts import shop_client
from ..state import Context, api_url
from .common import ExportError
from .deletion_client import DeletionClient
from .deletion_executor import execute_deletion
from .deletion_match import build_deletion_plan, read_deletion_workbook
from .export_options import repository_codes
from .export_service import clean_snapshot, export_snapshot, load_snapshot, write_json
from .fuke_client import collect_snapshot


def read_json(path):
    try:
        if path == "-":
            return json.load(getattr(sys.stdin, "buffer", sys.stdin))
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        raise ExportError(f"无法读取 JSON 文件 {path}。") from None


def source(path):
    if path != "-":
        return load_snapshot(path)
    data = read_json(path)
    if isinstance(data, dict) and isinstance(data.get("snapshot"), str):
        return load_snapshot(data["snapshot"])
    return clean_snapshot(data)


def artifact(directory, folder, filename):
    return Path(directory).expanduser().resolve() / folder / uuid4().hex / filename


def batch(items, process):
    results = []
    for item in items:
        try:
            result = process(item)
            if result is not None:
                results.append(result)
        except (ExportError, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as error:
            result = {"status": "error", "input": item,
                      "message": str(error) if isinstance(error, (ExportError, OSError)) else
                                 "无法处理此项，请核对快照或服务返回的字段。"}
            if hasattr(error, "candidates"):
                result["candidates"] = error.candidates
            results.append(result)
    if not results:
        raise ExportError("没有符合条件的店铺或输入文件。")
    if len(results) == 1:
        return results[0]
    failed = sum(item["status"] == "error" for item in results)
    partial = sum(item["status"] == "partial" for item in results)
    return {"status": "error" if failed == len(results) else "partial" if failed or partial else "completed",
            "results": results, "failed_count": failed, "partial_count": partial,
            "completed_count": len(results) - failed - partial}


def export(args):
    if getattr(args, "snapshot", None):
        return batch(args.snapshot, lambda path: export_snapshot(
            source(path), args.output_dir, repository=args.repository, knowledge=args.knowledge))

    client = shop_client(Context(args), args.customer_id, args.customer)
    client.knowledge_params = args.params or {}
    available = client.filter_shops(client.list_shops(), platform=args.platform)
    names, ids = args.shop or [], args.shop_id or []
    if args.all_shops:
        targets = [(None, shop.id) for shop in available
                   if (not names or any(client.filter_shops([shop], name) for name in names))
                   and (not ids or shop.id in ids)]
    elif len(names) <= 1 and len(ids) <= 1:
        targets = [(next(iter(names), None), next(iter(ids), None))]
    else:
        targets = [(name, None) for name in names] + [(None, ident) for ident in ids]
    requested = repository_codes(args.repository or "all")
    completed = set()

    def process(target):
        name, identifier = target
        shop = client.select_shop(name, args.platform, identifier, available=available)
        if shop.id in completed:
            return None
        snapshot = collect_snapshot(client, shop, args.read_concurrency, repositories=requested, partial=True)
        snapshot = clean_snapshot(snapshot)
        collected = snapshot["collected_repositories"]
        if args.action == "snapshot":
            path = artifact(args.output_dir, "snapshots", "source.json")
            write_json(path, snapshot)
            result = {"status": "completed", "snapshot": str(path), **snapshot["config"],
                      "fetch_summary": snapshot.get("fetch_summary")}
        else:
            scope = "all" if len(collected) == 2 else collected[0]
            result = export_snapshot(snapshot, args.output_dir, repository=scope, knowledge=args.knowledge)
        if set(collected) != set(requested):
            result.update(status="partial", missing_repositories=sorted(set(requested) - set(collected)))
        completed.add(shop.id)
        return result

    result = batch(dict.fromkeys(targets), process)
    if client.shop_warnings:
        result["shop_warnings"] = client.shop_warnings
        if args.all_shops and result["status"] != "error":
            result["status"] = "partial"
    return result


def preview(args):
    loaded = read_deletion_workbook(args.workbook)
    if args.snapshot:
        snapshot = source(args.snapshot)
    elif args.action == "lookup" and not (args.shop or args.shop_id or args.platform):
        return {"status": "ok", **loaded}
    else:
        client = shop_client(Context(args), args.customer_id, args.customer)
        shop = client.select_shop(args.shop, args.platform, args.shop_id)
        snapshot = collect_snapshot(client, shop, args.read_concurrency, repositories=loaded["repositories"])
    plan = build_deletion_plan(loaded, snapshot)
    result = {k: v for k, v in plan.items() if k not in ("config", "loaded")}
    result.update(plan["config"])
    if args.action == "lookup":
        return {"status": "matched", **result}
    document = {"schema_version": 1, "version": __version__, "created_at": datetime.now(timezone.utc).isoformat(),
                "base_url": plan["config"].get("base_url"), "plan": plan}
    path = artifact(args.output_dir, ".fuke-delete-previews", "plan.json")
    write_json(path, document)
    return {"status": "preview_ready", **result, "plan": str(path),
            "message": "已生成清单，未执行删除。匹配包含隐藏行，同一知识的多行只处理一次。"}


def delete(args):
    doc = read_json(args.plan)
    if isinstance(doc, dict) and isinstance(doc.get("plan"), str):
        doc = read_json(doc["plan"])
    try:
        plan = doc.get("plan", doc)
        config, loaded = plan["config"], plan["loaded"]
        repos = loaded["repositories"]
        if not isinstance(plan["targets"], list) or not config["shop_id"]:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ExportError("清单缺少店铺、来源行或目标记录，请使用预览生成的 plan.json。") from None
    if not plan["targets"]:
        return {"status": "completed_with_skipped", "deleted_count": 0, "skipped": plan.get("skipped", []),
                "skipped_count": len(plan.get("skipped", [])), "message": "清单中没有待删除的知识。"}
    ctx = Context(args)
    for url in (doc.get("base_url"), config.get("base_url")):
        if url and api_url(url) != ctx.url:
            raise ExportError("清单来源环境与所选服务地址不一致，可用 --env 指定清单的来源环境。")
    customer = args.customer_id
    if ctx.role == "admin" and not customer and not args.customer:
        parent = config.get("parent_id")
        customer = parent if parent and parent != "0" else config.get("customer_id")
    client = shop_client(ctx, customer, args.customer, client_type=DeletionClient)
    shop = client.select_shop(None, config.get("platform"), config["shop_id"])
    snapshot = collect_snapshot(client, shop, args.read_concurrency, repositories=repos)
    client.set_deletion_scope(snapshot)
    current = build_deletion_plan(loaded, snapshot)
    current["source_snapshot"] = snapshot
    return execute_deletion(plan, current, args.output_dir, client.delete_knowledge,
                            client.verify_target, concurrency=args.concurrency)


def run(args):
    if args.action in ("export", "rebuild", "snapshot"):
        return export(args)
    if args.action in ("lookup", "preview"):
        return preview(args)
    return delete(args)
