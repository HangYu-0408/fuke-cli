"""Create local differences from existing records, without emitting write requests."""
from collections import Counter
from copy import deepcopy

from ._product.shop import FAILURES
from ._product.fields import changes_for, targets, value
from ._goods_catalog import fingerprint
from ._goods_media import MARKER


def _entry(op, index, catalog, reader):
    kind = op.get("op")
    if kind not in ("create", "update", "upsert", "read", "delete"):
        raise ValueError("请指明 op（create、update、upsert、read 或 delete）")
    identity = {k: op[k] for k in ("id", "c_id", "link") if op.get(k) not in (None, "")}
    if not identity:
        raise ValueError("缺少后台 ID、平台商品 ID 或商品链接")
    if (catalog and op.get("shop_id") and catalog.context.get("shop_id")
            and str(op["shop_id"]) != str(catalog.context["shop_id"])):
        raise ValueError("商品的店铺编号与当前目录不同")
    if reader and (identity.get("link") or identity.get("c_id")):
        ids = {reader.parse_identity(identity[k]) for k in ("link", "c_id") if k in identity}
        if len(ids) > 1:
            raise ValueError("链接与平台商品 ID 不一致")
        identity["c_id"] = ids.pop()
        identity.pop("link", None)
    changes = changes_for(op)
    if op.get("unlink_template"):
        if kind != "update":
            raise ValueError("解除标准模板关联对应 update 操作")
        changes["unlink_template"] = True
    if kind in ("delete", "read") and changes:
        raise ValueError("读取或删除与所给变更字段冲突")
    if kind in ("update", "upsert") and not changes:
        raise ValueError("未提供需要修改的商品字段")
    if "name" in changes and not str(changes["name"] or "").strip():
        raise ValueError("缺少商品名称")
    if kind == "create" and (not op.get("name") or not op.get("information", "").strip()
                             or not (identity.get("c_id") or identity.get("link"))):
        raise ValueError("新建需要平台商品 ID 或链接、名称和正文")
    entry = {"index": index, "op": kind, **identity, "source": op.get("source"), "changes": changes}
    if catalog is None:
        entry.update(action="draft", reason="未提供商品目录，未判断现状")
        return entry
    before, snapshot, detailed = catalog.locate(identity)
    if before is None:
        if op.get("expected_hash"):
            raise ValueError("没有找到所依据的旧商品快照")
        if catalog.partial:
            entry.update(action="draft", reason="目录不完整，无法判断商品是否存在")
        elif kind in ("update", "read"):
            raise ValueError("未在所给目录中找到目标商品")
        elif kind == "delete":
            entry.update(action="skip", reason="目录中无此商品")
        elif not identity.get("c_id") or not op.get("name") or not op.get("information", "").strip():
            raise ValueError("新建缺少平台商品 ID、名称或正文")
        else:
            entry.update(action="create", after=targets({}, changes))
            entry["after"].setdefault("alias", op["name"])
            followup = [k for k in ("merchant_code", "info_locked") if changes.get(k)]
            if followup:
                entry["after_create"] = followup
        return entry
    if reader:
        detail = reader.detail(before)
        before, snapshot, detailed = detail["data"], detail["snapshot_hash"], True
    version = snapshot or fingerprint(before)
    if op.get("expected_hash") and version != op["expected_hash"] and kind != "read":
        raise ValueError("旧商品快照与 expected_hash 不一致，请检查变动")
    entry.update({k: before[k] for k in ("id", "c_id") if k in before})
    entry.update(before=before, before_hash=version)
    if kind in ("delete", "read"):
        entry.update(action=kind)
        return entry
    target = targets(before, changes)
    missing = [k for k in target if not detailed and (k not in before or k in ("info", "web_info"))]
    diff = {k: {"before": value(before, k) if k not in missing else None, "after": v}
            for k, v in target.items() if k in missing or v != value(before, k)}
    if kind == "create" and any(k not in missing for k in diff):
        raise ValueError("目录中已有该商品且内容不同，新建会重复")
    after = deepcopy(before)
    after.update(target)
    if changes.get("unlink_template") and before.get("template_id"):
        # The service fills in the new template detail. Do not predict its content.
        after.pop("template_info", None)
        after.pop("template_bind_source", None)
        if isinstance(after.get("_list_guard"), dict):
            after["_list_guard"].pop("template_bind_source", None)
    entry.update(diff=diff, after=after)
    if missing:
        entry.update(action="draft", missing_fields=missing, reason="缺少旧值，可使用含详情的目录")
    elif not diff:
        entry.update(action="skip", reason="指定内容与目录一致")
    else:
        entry.update(action="update")
    return entry


def plan(media, indexes, catalog=None, reader=None):
    entries, duplicates, seen = [], [], {}
    errors = list(media["errors"])
    invalid = {err["index"] for err in errors}
    if catalog:
        errors.extend({"catalog_index": e.get("index"), "error": e["error"]} for e in catalog.errors)

    def expand():
        for index, op in zip(indexes, media["operations"]):
            if op.get("op") == "delete_all" and catalog is not None:
                for row, _, _ in catalog.rows:
                    key = "id" if row.get("id") else "c_id" if row.get("c_id") else "link"
                    yield index, {"op": "delete", key: row[key], "source": op.get("source")}
            else:
                yield index, op

    for index, op in expand():
        if index in invalid:
            continue
        try:
            entry = _entry(op, index, catalog, reader)
            if op.get("expected_hash"):
                entry["expected_hash"] = op["expected_hash"]
            if any(MARKER.search(op.get(k, "")) for k in ("information", "web_information")):
                entry.update(action="draft", reason="尚有素材待上传或补充地址")
            key = next((k, str(entry[k])) for k in ("id", "c_id", "link") if entry.get(k) not in (None, ""))
            prior = seen.get(key)
            if prior:
                other, previous = prior
                if ((previous["op"], previous["changes"], other.get("images")) ==
                        (entry["op"], entry["changes"], op.get("images"))):
                    duplicates.append({"index": index, "same_as": previous["index"], "source": op.get("source")})
                    continue
                previous.update(action="conflict", reason="同一商品有不同操作或内容")
                entry.update(action="conflict", reason="同一商品有不同操作或内容")
                errors.append({"index": index, "conflicts_with": previous["index"], "error": entry["reason"]})
            else:
                seen[key] = (op, entry)
            entries.append(entry)
        except FAILURES as exc:
            errors.append({"index": index, "source": op.get("source"), "error": str(exc)})
    counts = Counter(e["action"] for e in entries)
    summary = {key: counts[key] for key in ("create", "update", "delete", "read", "skip", "draft", "conflict")}
    summary.update(duplicates=len(duplicates), errors=len(errors), warnings=len(media["warnings"]))
    return {"mode": "preview", "context": catalog.context if catalog else {},
            "baseline_total": len(catalog.rows) if catalog else None, "entries": entries,
            "duplicate_sources": duplicates, "warnings": media["warnings"], "errors": errors, "summary": summary}
