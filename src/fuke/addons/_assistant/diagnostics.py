"""单次对话追踪、聊天关键词定位和回归日志补取。"""
from __future__ import annotations

import os
from pathlib import Path

from .._agent_open_cli import read_json
from .client import ERRORS, connect, identifier
from .log_proxy_client import LogProxyClient
from .regression import run_current_regression, write_regression_bundle
from .scenes import inspect
from .sls_client import SlsClient, SlsConfig, extract_uids
from .trace_evidence import enrich_regression_logs, inspect_trace, redact_log
from .workspace import atomic_write_json

DEFAULT_PROXY = "https://116.62.44.122"
PUBLIC_CA = Path(__file__).resolve().parents[2] / "assets" / "log-proxy-ca.pem"


def service(args, target, api=None):
    mode = args.log_mode or os.getenv("FUKE_SLS_MODE", "proxy").lower()
    if mode == "direct":
        config = SlsConfig.from_environ(config_path=args.sls_config)
        return SlsClient(config), (config.access_key_id, config.access_key_secret, config.security_token)
    url = args.log_proxy or os.getenv("FUKE_LOG_PROXY_URL", DEFAULT_PROXY)
    ca = args.ca_file or os.getenv("FUKE_LOG_PROXY_CA_FILE")
    if not ca and url.rstrip("/") == DEFAULT_PROXY:
        ca = PUBLIC_CA
    api = api or connect(args, target)
    proxy = LogProxyClient(api.client._token, api.sid, url, ca, timeout=api.ctx.timeout)
    return proxy, ()


def lookup(args, client, target, secrets):
    start, end = args.start_time, args.end_time
    if args.action == "query-sls-trace":
        raw = client.trace(args.uid, start_time=start, end_time=end, max_pages=args.max_pages)
        return inspect_trace(raw, uid=args.uid, target=target, secrets=secrets)
    options = {"max_pages": args.max_pages}
    if isinstance(client, LogProxyClient):
        options["max_candidates"] = args.max_candidates
    raw = client.search_chat(args.keyword, start_time=start, end_time=end, **options)
    verified, pending, blocked = set(), set(), set()
    examined, errors = [], []
    for log in raw.get("logs", []):
        evidence = inspect_trace({"logs": [log], "shop_verified": raw.get("shop_verified"),
                                  "verified_shop_id": raw.get("verified_shop_id")}, uid="", target=target,
                                 secrets=secrets)
        uids = set(extract_uids(log))
        if evidence["ownership_verified"]:
            verified.update(uids)
        elif evidence["ownership"] == "conflicting_shop":
            blocked.update(uids)
        else:
            pending.update(uids)
        examined.append((uids, evidence, log))
    pending = sorted(pending - verified - blocked)
    selected = pending[:args.max_candidates]
    for uid in selected:
        try:
            trace = client.trace(uid, start_time=start, end_time=end, max_pages=args.max_pages)
            if inspect_trace(trace, uid=uid, target=target, secrets=secrets)["ownership_verified"]:
                verified.add(uid)
        except ERRORS as exc:
            errors.append(str(exc))
    kept = [redact_log(log, secrets=secrets) for uids, evidence, log in examined
            if not uids.intersection(blocked) and (evidence["ownership_verified"] or uids.intersection(verified))]
    meta = {k: v for k, v in raw.items() if k not in ("candidate_uids", "logs", "count")}
    return {**redact_log(meta, secrets=secrets), "shop_id": target["shop_id"], "logs": kept, "count": len(kept),
            "candidate_uids": sorted({uid for log in kept for uid in extract_uids(log)}),
            "withheld_log_count": len(examined) - len(kept), "ownership_lookups": len(selected),
            "candidate_limit_reached": len(selected) < len(pending), "issues": errors}


def enrich(args, run, api=None):
    if args.sls_traces == "none":
        return run
    try:
        client, secrets = service(args, run["target"], api)
        return enrich_regression_logs(run, client, mode=args.sls_traces, max_pages=args.max_pages,
                                      trusted_requests=api is not None, secrets=secrets,
                                      empty_retries=args.empty_retries, buffer_seconds=args.buffer_seconds)
    except ERRORS as exc:
        return {**run, "issues": [*run.get("issues", []), str(exc)],
                "sls_enrichment": {"error": str(exc), "original_verdicts_preserved": True}}


def reload_raw(path, run):
    root = Path(path).expanduser().resolve().parent
    for case in run.get("cases", []):
        for turn in case.get("turns", []):
            if "raw" not in turn and turn.get("raw_file"):
                source = (root / turn["raw_file"]).resolve()
                if source.is_relative_to(root) and source.is_file():
                    turn["raw"] = read_json(source)
                else:
                    run.setdefault("issues", []).append("未取得原始响应 " + turn["raw_file"])


def run(args):
    if args.action in ("query-sls-trace", "search-sls-logs"):
        api = None if args.shop_id else connect(args)
        target = {"shop_id": args.shop_id or api.sid, "agent_id": args.agent_id}
        client, secrets = service(args, target, api)
        result = lookup(args, client, target, secrets)
        if args.output_dir:
            atomic_write_json(args.output_dir / "trace.json", result)
        return result
    if args.action == "enrich-regression-logs":
        data = read_json(args.run_json)
        if not isinstance(data.get("cases"), list) or not data.get("target", {}).get("shop_id"):
            raise ValueError("请提供包含 target.shop_id 和 cases 的回归结果。")
        if args.shop_id and str(args.shop_id) != str(data["target"]["shop_id"]):
            raise ValueError("回归记录与指定的店铺不一致。")
        reload_raw(args.run_json, data)
        result = enrich(args, data)
        cases = [{k: c[k] for k in ("case_id", "messages", "initial_history", "runtime", "expectation",
                                    "source_type", "source_ref", "tags") if k in c} for c in data["cases"]]
    else:
        source = read_json(args.test_cases_json)
        cases = source.get("cases", [source]) if isinstance(source, dict) else source
        if not isinstance(cases, list):
            raise ValueError("测试文件需要用例列表或包含 cases 的对象。")
        target = read_json(args.target_json) if args.target_json else {}
        target = target.get("target", target)
        api = connect(args, target)
        aid = args.agent_id or target.get("agent_id")
        name = args.agent_name or target.get("agent_name")
        agent = api.agent(aid, name) if name or args.check_binding else None
        if agent:
            aid, name = identifier(agent, "agent_id"), agent["name"]
        target = {**target, "shop_id": api.sid, "agent_id": aid, "agent_name": name,
                  "shop_name": api.shop.name, "platform": api.shop.platform}
        preflight = inspect(api, args, agent) if args.check_binding else None
        result = run_current_regression(api, target=target, cases=cases,
                                        require_target_agent=bool(aid) and not args.any_agent)
        if preflight:
            result.update(scene_binding_preflight=preflight, issues=api.issues)
        result = enrich(args, result, api)
    if args.output_dir:
        write_regression_bundle(args.output_dir, cases=cases, run=result)
    return result
