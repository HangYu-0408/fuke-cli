from __future__ import annotations

import difflib
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from .prompt_rules import extract_placeholders, extract_table_references
from .workspace import atomic_write_json, atomic_write_text, sha256_text

Json = dict[str, Any]

_CONFIG_FIELDS = (
    "name",
    "description",
    "clues",
    "web_clues",
    "related_goods",
    "related_order",
    "related_sku",
)


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _single_identifier(agent: Mapping[str, Any], keys: tuple[str, ...], label: str) -> str:
    values = {
        str(agent[key]).strip()
        for key in keys
        if key in agent and agent[key] not in (None, "")
    }
    if not values:
        raise ValueError(f"Agent基线缺少{label}")
    if len(values) > 1:
        raise ValueError(f"Agent基线中的{label}互相冲突")
    return next(iter(values))


def agent_identity(agent: Mapping[str, Any]) -> Json:
    """Return the minimum verified identity needed to scope an Agent change."""

    name = str(agent.get("name") or "").strip()
    if not name:
        raise ValueError("Agent基线缺少名称")
    return {
        "agent_id": _single_identifier(agent, ("id", "_id", "agent_id"), "Agent ID"),
        "shop_id": _single_identifier(agent, ("shop_id", "shopId"), "店铺 ID"),
        "agent_name": name,
    }


def agent_config(agent: Mapping[str, Any]) -> Json:
    """Normalize fields whose change should invalidate a write preview."""

    result = agent_identity(agent)
    for field in _CONFIG_FIELDS:
        if field in agent:
            result[field] = agent[field]
    return result


def agent_config_sha256(agent: Mapping[str, Any]) -> str:
    return _canonical_sha256(agent_config(agent))


def inspect_prompt(text: str) -> Json:
    return {
        "characters": len(text),
        "sha256": sha256_text(text),
        "table_references": extract_table_references(text),
        "placeholders": extract_placeholders(text),
    }


def _change_diff(before: Mapping[str, Any], description: str, prompt: str) -> str:
    original = (
        f"场景描述\n{str(before.get('description') or '')}\n\n"
        f"Prompt\n{str(before.get('clues') or '')}\n"
    ).splitlines(keepends=True)
    candidate = (
        f"场景描述\n{description}\n\n"
        f"Prompt\n{prompt}\n"
    ).splitlines(keepends=True)
    return "".join(
        difflib.unified_diff(
            original,
            candidate,
            fromfile="agent-baseline",
            tofile="agent-candidate",
        )
    )


def _violations(checks: Mapping[str, bool], details: Mapping[str, Any]) -> list[str]:
    messages = {
        "prompt_present": "候选Prompt不能为空",
        "description_present": "候选场景描述不能为空",
        "table_references_resolved": "表格知识引用尚未全部核对",
        "required_literals_preserved": "用户指定的Prompt固定文本未全部保留",
        "has_changes": "候选与基线没有可发布的字段变化",
    }
    result = [messages[key] for key, passed in checks.items() if not passed]
    missing = details.get("missing_table_references") or []
    if missing:
        result.append("不存在的表格知识引用：" + "、".join(str(item) for item in missing))
    return result


def plan_agent_change(
    baseline: Mapping[str, Any],
    *,
    prompt: str,
    description: str,
    available_table_names: Iterable[str] | None = None,
    required_literals: Iterable[str] | None = None,
) -> Json:
    """Compare a candidate with a snapshot. Checks are advisory."""

    target = agent_identity(baseline)
    baseline_prompt = str(baseline.get("clues") or "")
    baseline_description = str(baseline.get("description") or "")
    before_prompt = inspect_prompt(baseline_prompt)
    after_prompt = inspect_prompt(prompt)

    known_tables = None
    if available_table_names is not None:
        known_tables = {str(name).strip() for name in available_table_names if str(name).strip()}
    missing_tables = (
        []
        if known_tables is None
        else [name for name in after_prompt["table_references"] if name not in known_tables]
    )
    table_refs_changed = before_prompt["table_references"] != after_prompt["table_references"]
    placeholders_changed = before_prompt["placeholders"] != after_prompt["placeholders"]
    required = [str(item) for item in (required_literals or []) if str(item)]
    missing_required = [item for item in required if item not in prompt]
    changed_fields = [
        field
        for field, original, candidate in (
            ("description", baseline_description, description),
            ("clues", baseline_prompt, prompt),
        )
        if original != candidate
    ]

    table_references_resolved = not after_prompt["table_references"] or (
        known_tables is not None and not missing_tables
    )
    checks = {
        "prompt_present": bool(prompt.strip()),
        "description_present": bool(description.strip()),
        "table_references_resolved": table_references_resolved,
        "required_literals_preserved": not missing_required,
        "has_changes": bool(changed_fields),
    }

    candidate_config = agent_config(baseline)
    candidate_config.update({"description": description, "clues": prompt})
    details = {
        "table_catalog_checked": known_tables is not None,
        "available_table_names": None if known_tables is None else sorted(known_tables),
        "missing_table_references": missing_tables,
        "table_references_changed": table_refs_changed,
        "placeholders_changed": placeholders_changed,
        "required_literals": required,
        "missing_required_literals": missing_required,
    }
    diff = _change_diff(baseline, description, prompt)
    return {
        "schema_version": "agent-change/v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "target": target,
        "baseline": {
            "raw_sha256": _canonical_sha256(dict(baseline)),
            "config_sha256": agent_config_sha256(baseline),
            "prompt": before_prompt,
            "description_sha256": sha256_text(baseline_description),
        },
        "candidate": {
            "config_sha256": _canonical_sha256(candidate_config),
            "prompt": after_prompt,
            "description_sha256": sha256_text(description),
            "fields": {"description": description, "clues": prompt},
        },
        "changes": {
            "changed_fields": changed_fields,
            "diff": diff,
            **details,
        },
        "checks": checks,
        "violations": _violations(checks, details),
        "candidate_ready": all(checks.values()),
        "online_write_performed": False,
    }


def check_agent_conflict(
    baseline: Mapping[str, Any], current: Mapping[str, Any]
) -> Json:
    """Compare a fresh online read with the baseline used for the candidate."""

    baseline_target = agent_identity(baseline)
    current_target = agent_identity(current)
    identity_matches = baseline_target == current_target
    baseline_hash = agent_config_sha256(baseline)
    current_hash = agent_config_sha256(current)
    config_unchanged = baseline_hash == current_hash
    return {
        "target": baseline_target,
        "current_target": current_target,
        "identity_matches": identity_matches,
        "config_unchanged": config_unchanged,
        "baseline_config_sha256": baseline_hash,
        "current_config_sha256": current_hash,
        "safe_to_write": identity_matches and config_unchanged,
    }


def verify_agent_readback(plan: Mapping[str, Any], readback: Mapping[str, Any]) -> Json:
    """Verify that a post-write readback matches the reviewed candidate and target."""

    target = dict(plan.get("target") or {})
    candidate = dict(plan.get("candidate") or {})
    fields = dict(candidate.get("fields") or {})
    actual_target = agent_identity(readback)
    checks = {
        "identity_matches": actual_target == target,
        "description_matches": str(readback.get("description") or "")
        == str(fields.get("description") or ""),
        "prompt_matches": str(readback.get("clues") or "")
        == str(fields.get("clues") or ""),
    }
    return {
        "target": target,
        "actual_target": actual_target,
        "checks": checks,
        "expected_prompt_sha256": (candidate.get("prompt") or {}).get("sha256"),
        "actual_prompt_sha256": sha256_text(str(readback.get("clues") or "")),
        "actual_config_sha256": agent_config_sha256(readback),
        "verified": all(checks.values()),
    }


def write_agent_change_bundle(output_dir: Path, baseline: Mapping[str, Any], plan: Mapping[str, Any]) -> Path:
    """Save files in the original Windows layout."""

    output_dir = output_dir.resolve()
    candidate = dict(plan.get("candidate") or {})
    fields = dict(candidate.get("fields") or {})
    changes = dict(plan.get("changes") or {})
    diff = str(changes.pop("diff", ""))
    manifest = dict(plan)
    manifest["candidate"] = {
        key: value for key, value in candidate.items() if key != "fields"
    }
    manifest["candidate"]["fields_file"] = "candidate_fields.json"
    manifest["changes"] = changes
    manifest["changes"]["diff_file"] = "prompt.diff"
    manifest["changes"]["diff_sha256"] = sha256_text(diff)

    atomic_write_json(output_dir / "baseline.json", dict(baseline))
    atomic_write_json(output_dir / "candidate_fields.json", fields)
    atomic_write_text(output_dir / "prompt_candidate.txt", str(fields.get("clues") or ""))
    atomic_write_text(
        output_dir / "description_candidate.txt",
        str(fields.get("description") or ""),
    )
    atomic_write_text(output_dir / "prompt.diff", diff)
    atomic_write_json(output_dir / "manifest.json", manifest)
    return output_dir


def load_agent_change_bundle(bundle_dir: Path) -> tuple[Json, Json]:
    """Load and reconnect a change bundle for conflict or publish checks."""

    baseline = json.loads((bundle_dir / "baseline.json").read_text(encoding="utf-8-sig"))
    manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8-sig"))
    fields = json.loads((bundle_dir / "candidate_fields.json").read_text(encoding="utf-8-sig"))
    if not isinstance(baseline, dict) or not isinstance(manifest, dict) or not isinstance(fields, dict):
        raise ValueError("Agent变更审计包结构无效")
    manifest.setdefault("candidate", {})["fields"] = fields
    return baseline, manifest


def confirmation_template(plan: Mapping[str, Any]) -> Json:
    candidate = plan.get("candidate") if isinstance(plan.get("candidate"), dict) else {}
    baseline = plan.get("baseline") if isinstance(plan.get("baseline"), dict) else {}
    changes = plan.get("changes") if isinstance(plan.get("changes"), dict) else {}
    return {
        "schema_version": "agent-publication-confirmation/v1",
        "action": "publish_agent_change",
        "confirmed": False,
        "target": dict(plan.get("target") or {}),
        "baseline_config_sha256": baseline.get("config_sha256"),
        "candidate_config_sha256": candidate.get("config_sha256"),
        "diff_sha256": changes.get("diff_sha256"),
        "confirmed_at": None,
        "confirmed_by": None,
    }


def validate_confirmation(plan: Mapping[str, Any], confirmation: Mapping[str, Any]) -> Json:
    expected = confirmation_template(plan)
    target = expected["target"]
    checks = {
        "scope_complete": bool(
            target.get("agent_id")
            and target.get("shop_id")
            and expected["baseline_config_sha256"]
            and expected["candidate_config_sha256"]
            and expected["diff_sha256"]
        ),
        "confirmed": confirmation.get("confirmed") is True,
        "action_matches": confirmation.get("action") == expected["action"],
        "target_matches": confirmation.get("target") == expected["target"],
        "baseline_hash_matches": confirmation.get("baseline_config_sha256")
        == expected["baseline_config_sha256"],
        "candidate_hash_matches": confirmation.get("candidate_config_sha256")
        == expected["candidate_config_sha256"],
        "diff_hash_matches": confirmation.get("diff_sha256") == expected["diff_sha256"],
        "confirmed_at_present": bool(str(confirmation.get("confirmed_at") or "").strip()),
        "confirmed_by_present": bool(str(confirmation.get("confirmed_by") or "").strip()),
    }
    if not all(checks.values()):
        failed = "、".join(key for key, value in checks.items() if not value)
        raise ValueError("发布确认与当前候选不匹配：" + failed)
    return checks
