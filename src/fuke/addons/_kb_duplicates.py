"""Cross-scene knowledge candidates and human/Agent judgments. No knowledge writes."""
from __future__ import annotations

import json
from pathlib import Path

from ..knowledge.common import without_secrets
from ..knowledge.export_service import available_repositories
from ..knowledge.qa_mapping import PARENTS, SUB_NAMES, TITLE, is_agent_knowledge
from ._catalog_xlsx import workbook
from ._goods_init_cli import load, save
from ._kb_content import agent_identity, condition_fields, content_rows
from ._kb_engine import ERRORS, SCOPES, array, enabled, summary

DESCRIPTION = "按大类汇集不同场景下的问法、答案和条件，或从已有判定生成重复和冲突清单"


def register(parser):
    parser.add_argument("--category-id", action="append", help="仅看指定大类编号，可重复。0 表示全部")
    parser.add_argument("--include-disabled", action="store_true", help="同时列出停用的知识")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--items", help='离线判定 JSON，例如 [{"kind":"冲突","refs":[1,2]}]')
    mode.add_argument("--items-file", help="读取判定 JSON 文件或 -，不连接店铺")
    parser.add_argument("--candidates", help="读取已有候选 JSON，可根据 ref 编号还原判定组中的原文和条件")


def _labels(codes, names):
    return "、".join(names.get(int(str(c)), str(c)) if names and str(c).isdecimal() else str(c)
                    for c in array(codes))


def _items(scene, condition, version, include_disabled):
    scope = condition_fields(condition)
    for key in ("csr_names", "biz_kb_qa_timeliness"):
        if condition.get(key):
            scope[key] = condition[key]
    stages = _labels(scope.get("order_relation_type_list"), PARENTS)
    states = _labels(scope.get("sub_order_type_list"), SUB_NAMES)
    for row in content_rows(scene, condition, version):
        active = enabled(row.get("enabled", True))
        if not active and not include_disabled:
            continue
        content = row.get("content") or row.get("web_content") or ""
        heading = TITLE.match(content.lstrip())
        title = scene.get("title") or scene.get("name") or ""
        question = scene.get("question") or ""
        item = dict(scene_id=scene.get("id"), condition_id=condition.get("id"), content_id=row.get("id"),
                    title=title, scene_question=question, question=heading[1] if heading else question or title,
                    content=content, enabled=active, order_status=" / ".join(filter(None, (stages, states))),
                    condition=scope, type="Agent" if is_agent_knowledge(row) else row.get("knowledge_type"),
                    source_hint="行业通用或模板" if any(scene.get(k) for k in (
                        "industry_id", "is_industry", "industry", "is_industry_general")) else "")
        for key in ("images", "biz_qa_template", "fallback_content", "todo_plan_id"):
            if row.get(key):
                item[key] = row[key]
        if is_agent_knowledge(row):
            item["agent_id"] = agent_identity(row)
        yield item


def scan(library, args):
    """One shop at a time. Group inside a library, irrespective of scene/condition ids."""
    categories = set(args.category_id or [])
    repos = available_repositories(library.snapshot) if library.snapshot is not None else SCOPES
    if args.repository and args.repository != "all":
        repos = [args.repository]
    for repo in repos:
        key = dict(shop_id=library.shop.id, shop_name=library.shop.name, repository=repo)
        try:
            scenes, version = library.read(repo)
        except ERRORS as exc:
            yield dict(key, status="error", message=str(exc))
            continue
        buckets = {}
        for scene in scenes:
            category = next((scene[k] for k in ("kb_category_id", "category_id", "kbCategoryId")
                             if scene.get(k) is not None), None)
            if categories and "0" not in categories and str(category) not in categories:
                continue
            category_name = scene.get("kb_category_name") or scene.get("category_name") or ""
            bucket_id = str(category) if category is not None else ("name", category_name)
            bucket = buckets.setdefault(bucket_id, dict(key, kind="candidate", category_id=category,
                                                        category_name=category_name, items=[]))
            for cond in scene.get("biz_kb_qa_conditions") or []:
                try:
                    bucket["items"].extend(_items(scene, cond, version, args.include_disabled))
                except ERRORS as exc:
                    yield dict(key, status="error", scene_id=scene.get("id"), message=str(exc))
        yield dict(key, status="read", scanned=sum(len(g["items"]) for g in buckets.values()),
                   groups=[g for g in buckets.values() if len(g["items"]) >= 2])


def candidates(results):
    scanned = sum(r.get("scanned", 0) for r in results)
    groups = [g for r in results for g in r.get("groups", [])]
    n = 0
    for group in groups:
        for item in group["items"]:
            n += 1
            item["ref"] = n
    return without_secrets(dict(status=summary(results)["status"], groups=groups,
        summary=dict(scanned=scanned, candidate_groups=len(groups), candidate_items=n),
        errors=[r for r in results if r["status"] == "error"],
        note="同组仅供比较。先看问法和适用范围，区分不同商品、订单阶段、客服和时效，再判断重复或冲突。"))


def _kind(group):
    kind = str(group.get("kind") or "").strip().casefold()
    if kind in ("冲突", "互搏", "互搏冲突", "矛盾", "conflict", "contradiction"):
        return "conflict"
    if kind in ("重复", "普通重复", "duplicate") or (not kind and group.get("reason")):
        return "duplicate"
    return kind or "candidate"


def judgments(args):
    """Accept self-contained groups as well as references into a previous candidate dump."""
    source = load(args.candidates) if args.candidates else {}
    if not args.items_file and args.items is None:
        if not isinstance(source, dict) or "scanned" not in source.get("summary", {}):
            raise ValueError("--candidates 读取的是 kb duplicates 生成的候选 JSON。判定文件可用 --items-file")
        return without_secrets(source)
    data = load(args.items_file) if args.items_file else json.loads(args.items)
    refs = {str(item["ref"]): {**{k: g.get(k) for k in ("shop_id", "shop_name", "repository",
                                                        "category_id", "category_name")}, **item}
            for g in source.get("groups", []) for item in g["items"] if "ref" in item}
    groups, errors = [], []
    for index, group in enumerate(array(data.get("groups", data) if isinstance(data, dict) else data)):
        if not isinstance(group, dict):
            errors.append(dict(index=index, message="请提供带 items 或 refs 的判定组"))
            continue
        items, incomplete = [], False
        for value in array(group.get("items") or group.get("refs")):
            row = value if isinstance(value, dict) else {"ref": value}
            key = str(row.get("ref"))
            if key in refs:
                items.append({**refs[key], **row})
            elif "ref" not in row or len(row) > 1:
                items.append(row)
            else:
                errors.append(dict(index=index, message=f"未找到候选 ref {key}，请核对 --candidates 文件"))
                incomplete = True
        if items:
            groups.append(dict(group, kind="candidate" if incomplete else _kind(group), items=items))
        elif not group.get("refs") and not group.get("items"):
            errors.append(dict(index=index, message="本组没有 items 或 refs"))
    counts = {k + "_items": sum(len(g["items"]) for g in groups if g["kind"] == k)
              for k in ("duplicate", "conflict")}
    counts["other_items"] = sum(len(g["items"]) for g in groups) - sum(counts.values())
    return without_secrets(dict(groups=groups, errors=errors, summary=counts,
                                status=("partial" if groups else "error") if errors else "ok"))


HEADERS = ["组号", "候选序号", "判定依据", "店铺名称", "店铺编号", "知识库", "大类编号", "大类名称",
           "场景", "场景问法", "知识问法", "知识内容", "订单状态", "适用商品或分类", "时效", "限定客服",
           "场景编号", "条件编号", "知识编号", "启用状态", "知识类型", "Agent 编号", "来源提示", "适用条件原始字段"]


def _row(number, group, entry):
    item = {**group, **entry}
    cond = item.get("condition") or {}
    relation = {0: "全店", 1: "商品", 2: "分类"}.get(cond.get("merchant_relation_type"), "")
    goods = " ".join(filter(None, (relation, _labels(cond.get("relation_ids"), {}))))
    time = (cond.get("biz_kb_qa_timeliness") or {}).get("name") or cond.get("timeliness_id")
    staff = _labels(cond.get("csr_names") or cond.get("csr_ids"), {})
    repo = item.get("repository")
    return [number, item.get("ref"), item.get("reason"), item.get("shop_name"), item.get("shop_id"),
            {"qa": "问答", "custom": "自定义"}.get(repo, repo), item.get("category_id"),
            item.get("category_name"), item.get("title"), item.get("scene_question"), item.get("question"),
            item.get("content") or item.get("answer"), item.get("order_status"), goods, time, staff,
            item.get("scene_id", item.get("id")), item.get("condition_id"), item.get("content_id"),
            ("启用" if enabled(item["enabled"]) else "停用") if "enabled" in item else "",
            item.get("type"), item.get("agent_id"), item.get("source_hint"),
            json.dumps(cond, ensure_ascii=False) if cond else ""]


def write(path, result):
    dest = Path(path).expanduser().resolve()
    if dest.suffix.casefold() != ".xlsx":
        return save(path, result)
    sheets = {"待判定": [HEADERS]} if "scanned" in result["summary"] else {
        "重复清单": [HEADERS], "互搏冲突": [HEADERS]}
    for number, group in enumerate(result["groups"], 1):
        title = {"duplicate": "重复清单", "conflict": "互搏冲突"}.get(group["kind"], "待判定")
        rows = sheets.setdefault(title, [HEADERS])
        rows.extend(_row(number, group, item) for item in group["items"])
    if result["errors"]:
        sheets["未完成项"] = [["原因", "相关信息"]] + [[e["message"], json.dumps(e, ensure_ascii=False)]
                                                  for e in result["errors"]]
    dest.parent.mkdir(parents=True, exist_ok=True)
    workbook(dest, sheets)
    return str(dest)
