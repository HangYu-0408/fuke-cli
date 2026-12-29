"""智能体发布、在线快照、离线版本与旧版变更包。"""
from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ...knowledge.common import normalize_name
from ...state import api_url
from .._agent_open_cli import read_json
from .._open_requests import route_id
from . import agent_change as change
from .client import ERRORS, connect, identifier, records, settings, unique
from .prompt_rules import extract_table_references
from .workspace import atomic_write_json, atomic_write_text, sha256_text


def text_file(path):
    return Path(path).expanduser().read_text(encoding="utf-8-sig")


def baseline(value):
    if not isinstance(value, dict):
        raise ValueError("请提供智能体详情或快照。")
    for key in ("baseline", "prewrite_readback", "snapshot", "agent", "data"):
        if "clues" not in value and isinstance(value.get(key), dict) and "clues" in value[key]:
            return value[key]
    return value


def version(args):
    prompt = text_file(args.prompt_file)
    folder = args.workspace / "projects" / args.project_id / "versions" / args.version_id
    info = change.inspect_prompt(prompt)
    manifest = {"version_id": args.version_id, "project_id": args.project_id,
                "parent_version_id": args.parent_version_id, "kind": args.kind,
                "status": "created", "prompt_sha256": info["sha256"], "prompt_chars": len(prompt),
                "table_refs": info["table_references"], "placeholders": info["placeholders"],
                "created_at": datetime.now(timezone.utc).isoformat()}
    source = baseline(read_json(args.snapshot)) if args.snapshot else {}
    if source.get("clues") != prompt:
        source.pop("web_clues", None)
    atomic_write_json(folder / "snapshot.json", {**source, "clues": prompt})
    atomic_write_json(folder / "manifest.json", manifest)
    atomic_write_text(folder / "prompt.txt", prompt)
    for item in ("test_cases.json", "raw_results.json", "failures.json"):
        if not (folder / item).exists():
            atomic_write_json(folder / item, [])
    if not (folder / "report.md").exists():
        atomic_write_text(folder / "report.md", "# 测试报告\n\n尚未运行测试。\n")
    return {"path": str(folder), "manifest": manifest}


def local(args):
    if args.action == "normalize-url":
        url = api_url(args.url, args.api_version)
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        match = re.search(r"/v[0-9][^/]*$", url)
        return {"origin": origin, "api_url": url, "csr_base_url": url[:match.start()] if match else url,
                "router_prefix": match.group() if match else "", "webui_url": origin + "/lmr/webui/#/customAgent"}
    if args.action == "create-version":
        return version(args)
    if args.action == "prompt-check":
        before, after = [change.inspect_prompt(text_file(p)) for p in (args.original, args.candidate)]
        checks = {k + "_preserved": before[k] == after[k] for k in ("table_references", "placeholders")}
        if args.limit is not None:
            checks["character_limit"] = after["characters"] <= args.limit
        return {"ok": all(checks.values()), "checks": checks, "before": before, "after": after}
    if args.action == "verify-agent-readback":
        _, plan = change.load_agent_change_bundle(args.bundle_dir)
        return change.verify_agent_readback(plan, baseline(read_json(args.readback_json)))
    original = baseline(read_json(args.baseline_json))
    if args.action == "check-agent-conflict":
        return change.check_agent_conflict(original, baseline(read_json(args.current_json)))
    names = None
    if args.table_names_json:
        raw = read_json(args.table_names_json)
        tables = raw["tables"] if isinstance(raw, dict) and "tables" in raw else records(raw)
        names = [item if isinstance(item, str) else table_name(item) for item in tables]
    literals = read_json(args.required_literals_json) if args.required_literals_json else []
    if isinstance(literals, dict):
        literals = literals.get("required_literals", [])
    fields = edits(args)
    result = change.plan_agent_change(original, prompt=fields.get("clues", original.get("clues", "")),
                                      description=fields.get("description", original.get("description", "")),
                                      available_table_names=names, required_literals=literals)
    if args.output_dir:
        change.write_agent_change_bundle(args.output_dir, original, result)
    return result


def edits(args):
    raw = settings(getattr(args, "fields", None))
    for key in ("name", "description", "related_goods", "related_order", "related_sku"):
        if getattr(args, key, None) is not None:
            raw[key] = getattr(args, key)
    if args.prompt is not None:
        raw["clues"] = args.prompt
    if args.prompt_file:
        raw["clues"] = text_file(args.prompt_file)
    if args.description_file:
        raw["description"] = text_file(args.description_file)
    return raw


def table_name(row):
    return str(row.get("name") or row.get("table_name") or "").strip()


def references(detail, names):
    refs = extract_table_references(detail.get("clues") or "")
    rich = detail.get("web_clues") or ""
    linked = [name for name in refs if name in names and f'data-table-name="{html.escape(name)}"' in rich]
    return {"references": refs, "linked": linked, "missing_tables": [n for n in refs if n not in names],
            "unlinked": [n for n in refs if n in names and n not in linked]}


def build_web_clues(prompt: str, table_names: set[str]) -> str:
    rendered: list[str] = []
    token_pattern = re.compile(r"\{待办(?:@([^{}\r\n]+))?\}|##([^#\r\n]+)##|\{openapi@([^:{}]+):([^{}]+)\}")
    for line in re.split(r"\r?\n", prompt):
        pieces: list[str] = []
        cursor = 0
        for match in token_pattern.finditer(line):
            pieces.append(html.escape(line[cursor : match.start()], quote=True))
            todo_name, table_name, method, label = match.groups()
            if match.group(0).startswith("{待办"):
                token = html.escape(match.group(0), quote=True)
                pieces.append(
                    '<span contenteditable="false" data-tag="true" '
                    'unselectable="on" style="color: rgb(22, 93, 255); '
                    f'user-select: none;">{token}</span>'
                )
            elif method:
                pieces.append(
                    '<span contenteditable="false" data-tag-type="external_method" data-method-protocol="openapi" '
                    f'data-scene-id="{html.escape(method)}" data-scene-name="{html.escape(label)}">'
                    f'{html.escape(match.group())}</span>'
                )
            elif table_name is not None and table_name.strip() in table_names:
                name = table_name.strip()
                pieces.append(
                    '<span contenteditable="false" data-tableKnowledge="true" '
                    'data-tag-type="table_knowledge" '
                    f'data-table-name="{html.escape(name, quote=True)}" '
                    'style="color: rgb(22, 93, 255); user-select: none;">'
                    f"{html.escape(match.group(0), quote=True)}</span>"
                )
            else:
                pieces.append(html.escape(match.group(0), quote=True))
            cursor = match.end()
        pieces.append(html.escape(line[cursor:], quote=True))
        content = "".join(pieces)
        rendered.append(f"<div>{content}</div>" if content else "<div><br></div>")
    return "".join(rendered)


def send_agent(api, fields, before=None, *, preview=False, evidence=None):
    creating = before is None
    result = evidence if evidence is not None else {}
    before = before or {}
    key = identifier(before, "agent_id")
    body = {k: before[k] for k in change._CONFIG_FIELDS if k in before}
    if creating:
        body.update(related_goods=0, related_sku=0, related_order=0)
    body.update(fields, shop_id=api.sid)
    if creating and (not body.get("name") or "clues" not in body):
        raise ValueError("创建智能体需要名称和提示词。")
    prompt = body.get("clues", "")
    names = set()
    if extract_table_references(prompt):
        try:
            names = {table_name(t) for t in api.list_table_knowledge()}
        except ERRORS as exc:
            api.issues.append(f"未能核实表格目录，{exc}")
    if "web_clues" not in fields and (prompt != before.get("clues") or not body.get("web_clues")):
        body["web_clues"] = build_web_clues(prompt, set(extract_table_references(prompt)))
    result.update(prewrite_readback=before, preview=body, online_write_performed=False,
                  changed_fields=[k for k in body if before.get(k) != body[k]], **references(body, names))
    if preview:
        result.update(status="preview")
        return result
    if result["missing_tables"]:
        api.issues.append("已保留引用标签，店内尚未匹配到表格 " + "、".join(result["missing_tables"]))
    if creating:
        prior = [r for r in api.list_agents() if normalize_name(r.get("name")) == normalize_name(body["name"])]
        if prior:
            saved = api.get_agent(identifier(unique(prior, "同名智能体"), "agent_id"))
            return verify_saved(result, body, saved, "reused", names)
    if not creating and not result["changed_fields"]:
        return verify_saved(result, body, before, "unchanged", names)
    try:
        if creating:
            reply = api.call("POST", "/customizeAgent/create", body=body)
            if isinstance(reply, dict):
                key = identifier(reply, "agent_id")
        else:
            reply = api.call("PUT", "/customizeAgent/updateAgent/" + route_id(key), body=body)
        result.update(write_response=reply, online_write_performed=True)
    except ERRORS as exc:
        result.update(write_error=str(exc), online_write_performed="unknown")
    try:
        if creating and not key:
            for delay in (0, .2, .5, 1):
                if delay:
                    time.sleep(delay)
                rows = [r for r in api.list_agents() if normalize_name(r.get("name")) == normalize_name(body["name"])]
                if rows:
                    key = identifier(unique(rows, "新建智能体"), "agent_id")
                    break
        if not key:
            raise ValueError("列表中尚未找到新建的智能体。")
        result["agent_id"] = key
        saved = api.get_agent(key)
        return verify_saved(result, body, saved, "created" if creating else "updated", names)
    except ERRORS as exc:
        result.update(readback_error=str(exc), status="write_outcome_unknown", verified=False)
        return result


def verify_saved(result, body, saved, status, names):
    diff = [k for k in body if str(body[k]) != str(saved.get(k))]
    key = identifier(saved, "agent_id")
    result.update(id=key, agent_id=key, name=saved.get("name"), postwrite_readback=saved,
                  verified=not diff, verification={"verified": not diff, "different_fields": diff},
                  status=status if not diff else "conflict" if status == "reused" else "verification_failed",
                  **references(saved, names))
    result["references_verified"] = not (result["missing_tables"] or result["unlinked"])
    return result


def save_evidence(folder, result):
    if not folder:
        return
    for key in ("prewrite_readback", "postwrite_readback", "write_response", "conflict_check",
                "verification", "preview", "confirmation"):
        if key in result:
            atomic_write_json(folder / (key.replace("_", "-") + ".json"), result[key])
    atomic_write_json(folder / "publication.json", result)


def discover(api, detail, folder):
    target = dict(change.agent_identity(detail), shop_name=api.shop.name, platform=api.shop.platform)
    tables = []
    try:
        tables = api.list_table_knowledge()
    except ERRORS as exc:
        api.issues.append(str(exc))
    result = {"schema_version": "agent-discovery/v1", "target": target, "shop": vars(api.shop),
              "baseline": detail, "tables": tables, "discovered_at": datetime.now(timezone.utc).isoformat()}
    if folder:
        for key, value in (("target", target), ("baseline", detail), ("tables", tables), ("discovery", result)):
            atomic_write_json(folder / (key + ".json"), value)
    return result


def run(args):
    action = args.action
    original, target, fields, evidence = None, {}, {}, {}
    if action == "publish-agent-change" and args.confirmation_json and not args.change_bundle:
        raise ValueError("核对指定的确认文件需要对应的 --change-bundle。")
    if action == "publish-agent-change" and args.change_bundle:
        original, plan = change.load_agent_change_bundle(args.change_bundle)
        target = plan["target"]
        fields = plan["candidate"]["fields"]
        if args.confirmation_json:
            approval = read_json(args.confirmation_json)
            evidence["confirmation"] = approval
            evidence["confirmation_checks"] = change.validate_confirmation(plan, approval)
            if (change.agent_config_sha256(original) != plan["baseline"]["config_sha256"]
                    or change.agent_config_sha256({**original, **fields}) != plan["candidate"]["config_sha256"]
                    or sha256_text(text_file(args.change_bundle / "prompt.diff")) != plan["changes"]["diff_sha256"]):
                raise ValueError("变更包内容与提供的确认文件不符。")
    if action == "restore-agent":
        path = Path(args.snapshot).expanduser()
        if path.is_dir():
            path = next((path / name for name in ("snapshot.json", "baseline.json", "prewrite-readback.json")
                         if (path / name).is_file()), path / "snapshot.json")
        previous = baseline(read_json(path))
        fields = {k: previous[k] for k in change._CONFIG_FIELDS if k in previous}
        target = {"agent_id": identifier(previous, "agent_id"), "shop_id": previous.get("shop_id")}
    if action in ("create-agent", "update-agent", "publish-agent-change"):
        changes = edits(args)
        if action == "create-agent" and args.agent_name:
            changes.setdefault("name", args.agent_name)
        if original and args.confirmation_json and any(fields.get(k) != v for k, v in changes.items()):
            raise ValueError("补充字段与提供的确认文件不一致。")
        fields.update(changes)
    api = connect(args, target)
    if action == "list-agents":
        rows = api.list_agents()
        return {"shop_id": api.sid, "agents": rows, "count": len(rows)}
    key = args.agent_id or target.get("agent_id")
    if target.get("agent_id") and (str(target["agent_id"]) != str(key) or
                                   str(target.get("shop_id") or api.sid) != str(api.sid)):
        raise ValueError("快照或变更包的目标与当前店铺、智能体不一致。")
    before = None if action == "create-agent" else api.agent(key, args.agent_name)
    if action in ("update-agent", "restore-agent", "publish-agent-change") and not fields:
        raise ValueError("未取得准备写入的字段，请提供提示词、描述、配置或变更包。")
    if action == "snapshot-agent":
        if args.output_dir:
            atomic_write_json(args.output_dir / "snapshot.json", before)
        return before
    if action == "discover-agent":
        result = discover(api, before, args.output_dir)
    elif action == "inspect-agent-tables":
        info = references(before, {table_name(t) for t in api.list_table_knowledge()})
        result = {**info, "name": before["name"], "id": identifier(before), "verified":
                  not (info["missing_tables"] or info["unlinked"])}
    else:
        if before and args.output_dir:
            atomic_write_json(args.output_dir / "prewrite-readback.json", before)
        if action == "delete-agent":
            result = delete(api, before, args.preview)
        else:
            if original:
                evidence["conflict_check"] = change.check_agent_conflict(original, before)
                if not evidence["conflict_check"]["safe_to_write"] and not args.preview:
                    result = {**evidence, "status": "conflict", "prewrite_readback": before,
                              "verified": False, "online_write_performed": False}
                    save_evidence(args.output_dir, result)
                    return result
            result = send_agent(api, fields, before, preview=args.preview, evidence=evidence)
            if result.get("status") == "updated":
                result["status"] = {"publish-agent-change": "published", "restore-agent": "restored"}.get(
                    action, "updated")
            if action == "publish-agent-change":
                result["successful"] = result.get("verified")
        save_evidence(args.output_dir, result)
    return {"shop_id": api.sid, "issues": api.issues, **result}


def delete(api, before, preview):
    key = identifier(before, "agent_id")
    result = {"agent_id": key, "prewrite_readback": before, "online_write_performed": False}
    if preview:
        return dict(result, status="preview")
    try:
        result["write_response"] = api.call("DELETE", "/customizeAgent/deleteAgent/" + route_id(key))
        result["online_write_performed"] = True
    except ERRORS as exc:
        result.update(write_error=str(exc), online_write_performed="unknown")
    try:
        ok = all(identifier(r, "agent_id") != key for r in api.list_agents())
        return dict(result, verified=ok, status="deleted" if ok else "still_present")
    except ERRORS as exc:
        return dict(result, verified=False, status="write_outcome_unknown", readback_error=str(exc))
