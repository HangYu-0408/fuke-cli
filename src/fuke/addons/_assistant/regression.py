from __future__ import annotations

import re
import time
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4
from pathlib import Path
from typing import Any, Mapping, Protocol

from .workspace import atomic_write_json, atomic_write_text

Json = dict[str, Any]


class DialogueClient(Protocol):
    def resolve_focus_product(self, shop_id: int, query: str) -> Json: ...

    def dialogue_snapshot(
        self,
        *,
        shop_id: int,
        history: list[Json],
        order_type: int = 1,
        specify_csr: int = 0,
        specify_type: int = 0,
        csr_id: int = 0,
        focus_product: Mapping[str, Any] | None = None,
        assistant_name: str | None = None,
        cst_name: str | None = None,
    ) -> Json: ...


def _find_used_agent_id(value: Any, depth: int = 0) -> str:
    if depth > 8:
        return ""
    if isinstance(value, dict):
        for key in ("used_agent_id", "usedAgentId"):
            if value.get(key) not in (None, ""):
                return str(value[key])
        for nested in value.values():
            found = _find_used_agent_id(nested, depth + 1)
            if found:
                return found
    elif isinstance(value, list):
        for nested in value:
            found = _find_used_agent_id(nested, depth + 1)
            if found:
                return found
    return ""


def normalize_dialogue_evidence(raw: Any) -> Json:
    """Keep the stable recall and tracing fields observed in the test-window response."""

    data = raw if isinstance(raw, dict) else {}
    used_agent_id = _find_used_agent_id(data)
    is_agent_raw = data.get("is_agent")
    try:
        is_agent = int(is_agent_raw) if is_agent_raw not in (None, "") else None
    except (ValueError, TypeError):
        is_agent = None
    trigger = data.get("trigger")
    trigger_count = len(trigger) if isinstance(trigger, list) else None
    triggered = (
        True
        if is_agent == 1 or bool(used_agent_id)
        else False
        if is_agent == 0
        else None
    )
    return {
        "request_id": data.get("request_id"),
        "is_agent": is_agent,
        "custom_agent_triggered": triggered,
        "used_agent_id": used_agent_id or None,
        "used_agent_name": data.get("used_agent_name"),
        "trigger_count": trigger_count,
        "reference_type": data.get("reference_type"),
        "reference_id": data.get("reference_id"),
        "reference_condition_id": data.get("reference_condition_id"),
        "reference_content_id": data.get("reference_content_id"),
        "focus_sku_id": data.get("focus_sku_id"),
        "focus_sku_name": data.get("focus_sku_name"),
        "goods_id": data.get("goods_id"),
        "goods_template_id": data.get("goods_template_id"),
    }


def _strings(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if value in (None, ""):
        return []
    return [str(value)]


def _control_tag_satisfied(value: str, evidence: Mapping[str, Any] | None) -> bool:
    if value not in {"{待办}", "{待办@默认}"}:
        return False
    current = dict(evidence or {})
    raw = current.get("raw") if isinstance(current.get("raw"), dict) else {}
    trigger = raw.get("trigger") if isinstance(raw, dict) else None
    reference = str(raw.get("reference") or "") if isinstance(raw, dict) else ""
    return (
        isinstance(trigger, list)
        and any(str(item).strip() == "待办" for item in trigger)
    ) or "待办" in reference


def evaluate_reply(
    reply: str,
    expectation: Mapping[str, Any] | None,
    *,
    evidence: Mapping[str, Any] | None = None,
) -> Json:
    """Apply only explicit deterministic user acceptance rules; semantic rules remain unassessed."""

    if not expectation:
        return {"status": "unassessed", "reason": "用户未提供验收要求"}
    evaluator = str(expectation.get("evaluator") or "").strip().lower()
    expected = expectation.get("expected")
    options = expectation.get("options") if isinstance(expectation.get("options"), dict) else {}
    ignore_case = bool(options.get("ignore_case"))
    actual = reply.casefold() if ignore_case else reply

    if evaluator == "exact":
        wanted = str(expected or "")
        passed = actual == (wanted.casefold() if ignore_case else wanted)
    elif evaluator == "regex":
        flags = re.IGNORECASE if ignore_case else 0
        passed = re.search(str(expected or ""), reply, flags) is not None
    elif evaluator == "contains_all":
        values = _strings(expected)
        compared = [item.casefold() for item in values] if ignore_case else values
        passed = bool(compared) and all(
            item in actual or _control_tag_satisfied(values[index], evidence)
            for index, item in enumerate(compared)
        )
    elif evaluator == "contains_any":
        values = _strings(expected)
        compared = [item.casefold() for item in values] if ignore_case else values
        passed = bool(compared) and any(item in actual for item in compared)
    elif evaluator == "not_contains_any":
        values = _strings(expected)
        compared = [item.casefold() for item in values] if ignore_case else values
        passed = bool(compared) and all(item not in actual for item in compared)
    else:
        return {
            "status": "unassessed",
            "reason": "需要Codex或人工按用户验收要求进行语义评估",
            "requested_evaluator": evaluator or None,
        }
    return {
        "status": "passed" if passed else "failed",
        "reason": "满足用户确定性验收要求" if passed else "未满足用户确定性验收要求",
        "evaluator": evaluator,
        "expected": expected,
    }


def _normalize_case(raw: Mapping[str, Any], index: int) -> Json:
    case_id = str(raw.get("case_id") or f"case-{index + 1:03d}").strip()
    messages = raw.get("messages")
    if isinstance(messages, str):
        messages = [messages]
    if not isinstance(messages, list):
        raise ValueError(f"{case_id}缺少messages列表")
    normalized_messages: list[Json] = []
    for item in messages:
        if isinstance(item, str):
            item = {"content": item}
        if not isinstance(item, dict) or str(item.get("role") or "user") != "user":
            raise ValueError(f"{case_id}的输入messages只允许用户轮次")
        content = item.get("content")
        if isinstance(content, dict):
            content = content.get("content")
        content = str(content or "").strip()
        if content:
            message: Json = {"role": "user", "content": content}
            if "focus_product" in item or "focus_product_query" in item:
                message["focus_product"] = item.get(
                    "focus_product", item.get("focus_product_query")
                )
            normalized_messages.append(message)
    if not normalized_messages:
        raise ValueError(f"{case_id}没有有效用户消息")
    runtime = raw.get("runtime") if isinstance(raw.get("runtime"), dict) else {}
    initial_history = raw.get("initial_history", [])
    if not isinstance(initial_history, list):
        raise ValueError(f"{case_id}的initial_history必须是原始会话消息列表")
    for item in initial_history:
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
            raise ValueError(f"{case_id}的initial_history只接受user/assistant消息")
        content = item.get("content")
        text = content.get("content") if isinstance(content, dict) else content
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{case_id}的initial_history包含空消息或无效正文")
    return {
        "case_id": case_id,
        "source_type": str(raw.get("source_type") or "user_provided"),
        "source_ref": raw.get("source_ref"),
        "messages": normalized_messages,
        "runtime": dict(runtime),
        "initial_history": deepcopy(initial_history),
        "expectation": dict(raw["expectation"]) if isinstance(raw.get("expectation"), dict) else None,
        "tags": list(raw.get("tags") or []),
    }


def run_current_regression(
    client: DialogueClient,
    *,
    target: Mapping[str, Any],
    cases: list[Mapping[str, Any]],
    require_target_agent: bool = True,
) -> Json:
    """Run real dialogue against the current online Agent configuration and retain raw evidence."""

    if not cases:
        raise ValueError("没有测试Case")
    shop_id = int(str(target.get("shop_id") or "0"))
    agent_id = str(target.get("agent_id") or "").strip()
    if shop_id <= 0 or (require_target_agent and not agent_id):
        raise ValueError("测试目标缺少shop_id或agent_id")
    started_at = datetime.now(timezone.utc).isoformat()
    results: list[Json] = []

    for index, source in enumerate(cases):
        try:
            if isinstance(source, str):
                source = {"messages": [source]}
            case = _normalize_case(source, index)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            results.append({"case_id": (source.get("case_id") if isinstance(source, dict) else None)
                            or f"case-{index + 1:03d}", "status": "technical_error", "turns": [],
                            "failure_layer": "input", "failure_reason": str(exc)})
            continue
        started = time.perf_counter()
        history: list[Json] = []
        session_label = uuid4().hex
        assistant_name = f"assistant_{session_label}"
        cst_name = session_label
        last_message_id = int(time.time() * 1000) - 1

        def append_window_message(role: str, content: str) -> None:
            nonlocal last_message_id
            last_message_id = max(int(time.time() * 1000), last_message_id + 1)
            stamp = str(last_message_id)
            history.append(
                {
                    "content": {
                        "content": content,
                        "type": 0,
                        "originalData": "",
                    },
                    "date": stamp,
                    "id": stamp,
                    "role": role,
                }
            )

        for original in case["initial_history"]:
            content = original["content"]
            text = content["content"] if isinstance(content, dict) else content
            if original["role"] == "assistant" and not text.startswith("\b\b"):
                text = "\b\b" + text
            append_window_message(original["role"], text)
            # Preserve source IDs/times and rich content when present. Missing values
            # are generated as in the test window; source text is never rewritten.
            seeded = history[-1]
            if isinstance(content, dict):
                seeded["content"] = {**deepcopy(content), "content": text}
                seeded["content"].setdefault("type", 0)
                seeded["content"].setdefault("originalData", "")
            for field in ("id", "date"):
                if original.get(field) is not None:
                    seeded[field] = str(original[field])

        turns: list[Json] = []
        status = "unassessed"
        failure_layer = None
        failure_reason = None
        evaluation = None
        try:
            runtime = case["runtime"]
            order_type = int(runtime.get("order_status_id", runtime.get("order_type", 1)))
            specify_csr = int(runtime.get("specify_csr") or 0)
            specify_type = int(runtime.get("specify_type") or 0)
            csr_id = int(runtime.get("csr_id") or 0)
            default_product_query = runtime.get("focus_product") or runtime.get("focus_product_query")
            focus_product = (
                client.resolve_focus_product(shop_id, default_product_query)
                if default_product_query
                else None
            )
            for message in case["messages"]:
                if "focus_product" in message:
                    product_query = message.get("focus_product")
                    focus_product = (
                        client.resolve_focus_product(shop_id, product_query)
                        if product_query
                        else None
                    )
                append_window_message("user", message["content"])
                turn_started_at = datetime.now(timezone.utc).isoformat()
                response = client.dialogue_snapshot(
                    shop_id=shop_id,
                    history=history,
                    order_type=order_type,
                    specify_csr=specify_csr,
                    specify_type=specify_type,
                    csr_id=csr_id,
                    focus_product=focus_product,
                    assistant_name=assistant_name,
                    cst_name=cst_name,
                )
                answer = str(response.get("answer") or "")
                raw = response.get("raw")
                recall = normalize_dialogue_evidence(raw)
                append_window_message("assistant", f"\b\b{answer}")
                turns.append(
                    {
                        "input": message["content"],
                        "reply": answer,
                        "started_at": turn_started_at,
                        "completed_at": datetime.now(timezone.utc).isoformat(),
                        **recall,
                        "runtime": response.get("runtime") or {
                            "order_type": order_type,
                            "specify_csr": specify_csr,
                            "specify_type": specify_type,
                            "csr_id": csr_id,
                            "focus_product": focus_product,
                        },
                        "raw": raw,
                    }
                )

            used_ids = [str(turn["used_agent_id"]) for turn in turns if turn.get("used_agent_id")]
            not_triggered = [
                turn for turn in turns if turn.get("custom_agent_triggered") is False
            ]
            missing_evidence = [
                turn
                for turn in turns
                if turn.get("custom_agent_triggered") is None
                or not turn.get("used_agent_id")
            ]
            if require_target_agent and not_triggered:
                status = "failed"
                failure_layer = "agent_recall"
                failure_reason = "真实响应明确显示未触发自定义Agent"
            elif require_target_agent and any(item != agent_id for item in used_ids):
                status = "failed"
                failure_layer = "agent_recall"
                failure_reason = "真实响应命中了其他Agent"
            elif require_target_agent and missing_evidence:
                status = "uncertain"
                failure_layer = "agent_recall"
                failure_reason = "真实响应缺少完整的自定义Agent召回证据"
            else:
                evaluation = evaluate_reply(
                    turns[-1]["reply"],
                    case.get("expectation"),
                    evidence=turns[-1],
                )
                status = evaluation["status"]
                failure_layer = "business_answer" if status == "failed" else None
                failure_reason = evaluation.get("reason") if status == "failed" else None
        except Exception as exc:
            status = "technical_error"
            failure_layer = "technical_error"
            failure_reason = str(exc)

        results.append(
            {
                "case_id": case["case_id"],
                "status": status,
                "source_type": case["source_type"],
                "source_ref": case.get("source_ref"),
                "messages": case["messages"],
                "runtime": case["runtime"], "tags": case["tags"],
                "initial_history": case["initial_history"],
                "expectation": case.get("expectation"),
                "evaluation": evaluation,
                "turns": turns,
                "failure_layer": failure_layer,
                "failure_reason": failure_reason,
                "latency_ms": round((time.perf_counter() - started) * 1000),
            }
        )

    counts = {
        key: sum(result["status"] == key for result in results)
        for key in ("passed", "failed", "uncertain", "unassessed", "technical_error")
    }
    assessed = counts["passed"] + counts["failed"]
    return {
        "schema_version": "agent-regression/v1",
        "scope": "current_online_agent",
        "candidate_prompt_tested": False,
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "target": dict(target),
        "settings": {"require_target_agent": require_target_agent},
        "counts": {
            "requested": len(cases),
            "executed": sum(r.get("failure_layer") != "input" for r in results),
            "assessed": assessed,
            **counts,
        },
        "pass_rate": None if assessed == 0 else counts["passed"] / assessed,
        "cases": results,
    }


def write_regression_bundle(
    output_dir: Path, *, cases: list[Mapping[str, Any]], run: Mapping[str, Any]
) -> Path:
    output_dir = output_dir.resolve()
    serialized = deepcopy(dict(run))
    for case_index, case in enumerate(serialized.get("cases") or [], start=1):
        for index, turn in enumerate(case.get("turns") or [], start=1):
            raw = turn.pop("raw", None)
            raw_file = f"raw/case-{case_index:03d}-turn-{index:02d}.json"
            atomic_write_json(output_dir / raw_file, raw)
            turn["raw_file"] = raw_file
            trace = turn.get('sls_trace')
            if isinstance(trace, dict) and 'logs' in trace:
                trace_file = f'sls/case-{case_index:03d}-turn-{index:02d}.json'
                atomic_write_json(output_dir / trace_file, trace)
                turn['sls_trace'] = {k: v for k, v in trace.items() if k != 'logs'}
                turn['sls_trace']['raw_file'] = trace_file
    failures = [
        case
        for case in serialized.get("cases") or []
        if case.get("status") in {"failed", "uncertain", "technical_error"}
    ]
    atomic_write_json(output_dir / "test_cases.json", list(cases))
    atomic_write_json(output_dir / "raw_results.json", serialized)
    atomic_write_json(output_dir / "failures.json", failures)
    counts = serialized.get("counts") or {}
    status = str(serialized.get("status") or "completed")
    report = (
        "# Agent真实回归报告\n\n"
        f"- 运行状态：{status}\n"
        f"- 测试范围：当前线上Agent（未测试未发布候选）\n"
        f"- 目标：{(serialized.get('target') or {}).get('agent_name')} "
        f"({(serialized.get('target') or {}).get('agent_id')})\n"
        f"- 请求Case：{counts.get('requested', 0)}\n"
        f"- 已执行Case：{counts.get('executed', 0)}\n"
        f"- 通过／失败／不确定／未评估／技术失败："
        f"{counts.get('passed', 0)}／{counts.get('failed', 0)}／"
        f"{counts.get('uncertain', 0)}／{counts.get('unassessed', 0)}／"
        f"{counts.get('technical_error', 0)}\n"
    )
    atomic_write_text(output_dir / "report.md", report)
    return output_dir
