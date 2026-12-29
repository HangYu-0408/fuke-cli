"""场景对照、参数表缺口、现有 Agent 交叉核对与配置工作簿。"""
from collections import defaultdict
import csv
from pathlib import Path
import re

from ..knowledge.common import normalize_name
from ._agent_table import load_table
from ._author_io import ensure_path, many, objects, pick, read_data, sheet_names, sheet_title, string, unique, workbook
from ._author_material import normalize
from ._author_playbook import classify_row_intent
from ._author_writing import agent_rows, inspect


def _key(value):
    return re.sub(r"\s+", "", normalize_name(value))


def _knowledge_rows(path, issues):
    if Path(path).suffix.lower() == ".xlsx":
        for sheet in sheet_names(path):
            try:
                for row in read_data(path, sheet):
                    yield sheet, row
            except ValueError as e:
                issues.append(f"{sheet} 无法读取，{e}")
        return
    data = read_data(path)
    if isinstance(data, dict) and "config" in data and "scenes" in data:
        from ..knowledge.qa_mapping import map_snapshot
        for repo, key in (("qa", "scenes"), ("custom", "custom_scenes")):
            if data.get(key):
                mapped = map_snapshot({**data, "scenes": data[key]}, repository=repo)
                for record in mapped["rows"] + mapped["agent_rows"]:
                    yield repo, dict(zip(mapped["headers"], record))
        return
    for row in objects(data, "kb_scenes", "scenes", "rows"):
        yield string(pick(row, "sheet", "sheets")), row


def read_kb(path, issues):
    grouped = {}
    for sheet, source in _knowledge_rows(path, issues):
        r = {re.split(r"[\s（(]", str(k).strip())[0]: string(v) for k, v in source.items()}
        name = pick(r, "scene_name", "场景", "场景名", "title", "问题场景", "知识问题", "问题")
        if not name:
            continue
        entry = grouped.setdefault(name, {"scene_name": name, "conditions": []})
        item = {"trigger": string(unique([pick(r, "trigger", "顾客问法", "触发条件", "问法", "question"),
                                           pick(r, "知识问题", "问题", "关键词组")])),
                "content": pick(r, "content", "知识内容", "答案", "回复内容", "审核后答案"),
                "bound_goods": pick(r, "bound_goods", "绑定商品", "适用商品", "关联商品"),
                "order_status": pick(r, "order_status", "订单状态", "适用阶段"), "sheets": sheet}
        if item not in entry["conditions"]:
            entry["conditions"].append(item)
    for entry in grouped.values():
        for k in entry["conditions"][0]:
            entry[k] = "\n".join(unique(r[k] for r in entry["conditions"]))
    return list(grouped.values())


def locate(agents, scenes, mapping, issues):
    if isinstance(mapping, dict):
        mapping = mapping.get("mapping", mapping)
    by_name = {pick(r, "agent_name", "name"): r for r in objects(mapping, "agents")}
    known = {s["scene_name"]: s for s in scenes}
    coverage = {s: [] for s in known}
    gaps, result = [], []
    for agent in agents:
        name = agent["name"]
        intents = by_name.get(name, {}).get("intents") or agent.get("intents") or [name]
        work = []
        for i, raw in enumerate(many(intents), 1):
            item = dict(raw) if isinstance(raw, dict) else {"intent_name": string(raw)}
            intent = string(pick(item, "intent_name", "name", "意图", default=name))
            item.update(intent_name=intent, intent_id=item.get("intent_id", i))
            matches = [m if isinstance(m, dict) else {"kb_scene": string(m)} for m in many(item.get("matches"))]
            status = item.get("status")
            if not status and not matches:
                key = _key(intent)
                signal = classify_row_intent("", intent)
                for title, s in known.items():
                    if not key:
                        continue
                    literal = key == _key(title)
                    same_intent = signal != "其他咨询" and signal == classify_row_intent(title, s["trigger"])
                    if literal or key in _key(title + "\n" + s["trigger"] + "\n" + s["content"]) or same_intent:
                        matches.append({"kb_scene": title, "confidence": "high" if literal else "medium",
                                        "relation": "同名" if literal else "相似问法" if same_intent else "包含"})
                status = "matched" if len(matches) == 1 and matches[0]["relation"] == "同名" else "candidate" if matches else "unresolved"
            status = status or ("candidate" if matches else "unresolved")
            if (status == "matched" and not matches) or (known and any(m.get("kb_scene") not in known for m in matches)):
                issues.append(f"{name} 的 {intent} 缺少可核对的场景，已标为待确认")
                status = "candidate"
            for m in matches:
                if m.get("kb_scene"):
                    coverage.setdefault(m["kb_scene"], []).append(f"{name}/{intent}")
            item.update(matches=matches, status=status)
            if status != "matched":
                gaps.append({"agent": name, **item})
            work.append(item)
        result.append({"agent_name": name, "intents": work})
    return {"agents": result, "coverage": coverage, "gaps": gaps}


def _tables(paths, issues):
    tables = {}
    def add(table, default):
        name = string(pick(table, "name", "table_name", default=default))
        headers = many(pick(table, "headers", "columns", "cols"))
        cols = [string(pick(c, "header_name", "name")) if isinstance(c, dict) else string(c) for c in headers]
        descriptions = [string(c.get("description")) if isinstance(c, dict) else "" for c in headers]
        rows = []
        for cell in many(pick(table, "cells", "cell_data", "rows")):
            value = cell.get("cell_value", cell) if isinstance(cell, dict) else cell
            if isinstance(value, dict):
                for key in value:
                    if key not in cols:
                        cols.append(key)
                        descriptions.append("")
                value = [value.get(col, "") for col in cols]
            rows.append([string(v) for v in many(value)])
        width = max([len(cols), *map(len, rows)])
        if width > len(cols):
            issues.append(f"{name} 存在没有表头的数据列")
            cols.extend([""] * (width - len(cols)))
        if name in tables:
            issues.append(f"表格 {name} 同名，使用后提供的资料")
        tables[name] = {"existing_cols": cols, "descriptions": descriptions,
                        "rows": [row + [""] * (width - len(row)) for row in rows],
                        "covered": [], "missing_cols": [], "new": False}

    for source in paths:
        path = Path(source).expanduser()
        files = sorted(p for p in path.iterdir() if p.suffix.lower() in {".xlsx", ".csv", ".json"}) if path.is_dir() else [path]
        for file in files:
            try:
                if file.suffix.lower() in (".xlsx", ".csv"):
                    for sheet in sheet_names(file) if file.suffix.lower() == ".xlsx" else [None]:
                        try:
                            table = load_table(file, sheet=sheet, name=sheet or file.stem)
                            add(table, file.stem)
                            issues.extend(f"{file.name} {e}" for e in table.get("issues", []))
                        except ValueError as e:
                            issues.append(f"{file.name} {sheet}，{e}")
                else:
                    data = read_data(file)
                    if isinstance(data, list) and (not data or not isinstance(data[0], dict) or
                                                   not any(k in data[0] for k in ("headers", "cells"))):
                        add(load_table(file), file.stem)
                    else:
                        for table in objects(data, "tables"):
                            add(table, file.stem)
            except (ValueError, OSError) as e:
                issues.append(f"{file.name} 读取失败，{e}")
    return tables


def _hit(tag, cols):
    key = _key(tag)
    exact = next((c for c in cols if _key(c) == key), None)
    if exact:
        return exact
    return next((c for c in cols if len(key) >= 2 and key in _key(c)), None)


def table_gap(agents, args, issues):
    tables = _tables(args.tables, issues)
    if args.table_gap:
        gap = read_data(args.table_gap)
        for name, value in gap["tables"].items():
            tables[name] = {**tables.get(name, {}), **value}
        return {**gap, "tables": tables}
    dangling = unique(t for agent in agents for t in agent["tables"] if t not in tables)
    explicit = read_data(args.gap_input) if args.gap_input else {}
    requests = objects(explicit, "gap_items") if explicit else []
    if not requests:
        for a in agents:
            targets = a["tables"] or args.table_name
            if not targets and len(tables) == 1:
                targets = list(tables)
            for field in a["fields"]:
                found = [t for t in targets if _hit(field, tables.get(t, {}).get("existing_cols", []))]
                target = found or targets
                if len(target) != 1:
                    issues.append(f"{a['name']} 查询的 {field} 需要核对归属表")
                    continue
                requests.append({"target_table": target[0], "param_tag": field,
                                 "sources": [{"agent": a["name"]}], "reason": "提示词声明的查询字段"})
    for t in args.table_name:
        for field in args.field:
            requests.append({"target_table": t, "param_tag": field, "reason": "指定字段"})
    for req in requests:
        tag = string(pick(req, "param_tag", "field", "参数"))
        name = string(pick(req, "target_table", "table", "目标表"))
        if not tag or not name:
            issues.append("有参数缺少字段名或目标表")
            continue
        products = unique(p for a in agents if name in a["tables"] for p in many(a.get("products")))
        table = tables.setdefault(name, {"existing_cols": ["商品名称"] if products else [], "new": True,
                                        "rows": [[p] for p in products], "covered": [], "missing_cols": []})
        hit = _hit(tag, table["existing_cols"])
        bucket = table["covered" if hit else "missing_cols"]
        entry = next((e for e in bucket if e["param_tag"] == tag), None)
        if not entry:
            entry = {"param_tag": tag, "sources": [], "reason": req.get("reason", "")}
            if hit:
                entry["hit_existing_col"] = hit
            bucket.append(entry)
        for src in many(req.get("sources")):
            if src not in entry["sources"]:
                entry["sources"].append(src)
    return {"tables": tables, "dangling_refs": dangling, "inventory_provided": bool(args.tables)}


def _audit(agents, tables, args):
    records = [normalize(r) for r in objects(read_data(args.records), "records", "full_records", "rows")] if args.records else []
    if args.category:
        records = [r for r in records if args.category in r["品类"] or args.category in r["关联商品"]]
    aliases = read_data(args.aliases) if args.aliases else {}
    columns, problems, conflicts = [], [], []
    for name, table in tables.items():
        cols, rows = table["existing_cols"], table.get("rows", [])
        descriptions = table.get("descriptions", [])
        if not any(descriptions):
            problems.append([name, "整张表缺少列说明"])
        if len(set(cols)) < len(cols):
            problems.append([name, "存在同名列，需区分含义"])
        for j, col in enumerate(cols):
            owners, refs = [], []
            for a in agents:
                if name not in a["tables"]:
                    continue
                if _key(col) in {_key(f) for f in a["fields"]}:
                    broad = a.get("broad", len(a["fields"]) >= args.broad_fields)
                    (refs if broad else owners).append(a["name"])
            terms = unique([col, *many(aliases.get(col))])
            hits = [r for r in records if any(_key(t) in _key(r["顾客原声"]) for t in terms)]
            missing = [i for i, row in enumerate(rows, 2) if j >= len(row) or not string(row[j])]
            if missing:
                conflicts.append([name, col, "空值", missing])
            if any(descriptions) and (j >= len(descriptions) or not descriptions[j]):
                conflicts.append([name, col, "缺列说明", ""])
            columns.append({"table": name, "field": col, "dedicated": unique(owners), "referenced": unique(refs),
                            "count": len(hits), "questions": unique(r["顾客原声"] for r in hits),
                            "blank_rows": missing, "possible_gap": bool(hits and not owners)})
        key_col = args.key or next((k for k in ("型号", "商品型号", "完整型号") if k in cols), "")
        if key_col and key_col in cols:
            grouped = defaultdict(list)
            for i, row in enumerate(rows, 2):
                key = string(row[cols.index(key_col)])
                if key:
                    grouped[key].append(i)
            for key, positions in grouped.items():
                if len(positions) > 1:
                    diffs = {col: unique(rows[i-2][j] for i in positions if len(rows[i-2]) > j)
                             for j, col in enumerate(cols)}
                    differences = {k: v for k, v in diffs.items() if len(v) > 1}
                    note = "存在差异 " + string(differences) if differences else "未发现不同的非空值"
                    conflicts.append([name, key_col, f"重复键 {key}，{note}", positions])
    gaps = sorted((c for c in columns if not c["dedicated"]), key=lambda c: -c["count"])
    return {"columns": columns, "gaps": gaps, "problems": problems, "conflicts": conflicts,
            "record_count": len(records)}


def _config_sheets(agents, mapping, checks, gap, existing):
    config = [["序号", "名称", "场景描述", "提示词", "引用表格", "转人工", "生成依据", "意图(对应知识库场景)", "定位状态"]]
    detail = [["Agent名称", "意图ID", "意图名称", "意图说明", "命中知识库场景", "置信度", "关系", "定位状态"]]
    missing = [["Agent名称", "意图名称", "意图说明", "定位状态", "建议"]]
    coverage = [["知识库场景", "被哪些Agent意图引用", "引用次数", "备注"]]
    evidence = [["名称", "生成依据", "接待行号", "相关商品"]]
    for i, (agent, loc) in enumerate(zip(agents, mapping["agents"]), 1):
        name, intents = agent["name"], loc["intents"]
        summaries, statuses = [], []
        for it in intents:
            intent, desc = it["intent_name"], it.get("intent_desc", "")
            status = it["status"]
            statuses.append(status)
            labels = []
            for m in it["matches"] or [{}]:
                title = m.get("kb_scene", "")
                detail.append([name, it["intent_id"], intent, desc, title, m.get("confidence"), m.get("relation"), status])
                if title:
                    labels.append(title)
            summaries.append(intent + " → " + ("、".join(labels) or ("待新建" if status == "missing" else "待定位")))
            if status != "matched":
                missing.append([name, intent, desc, status, "评估新建场景" if status == "missing" else "对照问法、适用条件与答案"])
        status = ("有缺口" if "missing" in statuses else "需确认" if "candidate" in statuses
                  else "已覆盖" if statuses and all(s == "matched" for s in statuses) else "未定位")
        human = "否" if string(agent["needs_human"]).lower() in ("false", "0", "否", "不") else "是"
        config.append([i, name, agent["description"], agent["prompt"], agent["tables"], human, agent["basis"],
                       "\n".join(summaries), status])
        evidence.append([name, agent["basis"], agent.get("row_keys"), agent.get("products")])
    for title, refs in mapping["coverage"].items():
        coverage.append([title, refs, len(refs), "" if refs else "未引用，核对是否在本次范围内"])
    sheets = {"Agent 配置": config, "素材依据": evidence,
              "合规扫描": [["名称", "字段", "级别", "类别", "上下文", "提示"]] + [
                  [h["name"], h["field"], h["severity"], h["category"], h["hits"], h["note"]] for h in checks["findings"]],
              "口径说明": [["项目", "口径"], ["用途", "配置候选，未发布到店铺"],
                       ["定位", "同名与相似问法可作线索，缺少字面命中仍待判断。"],
                       ["提示", "严重度沿用历史经验，结合平台和上下文判断。"]],
              "意图定位明细": detail, "缺口清单": missing, "知识库场景覆盖": coverage}
    if existing:
        sheets["现有覆盖对照"] = [["名称", "查询字段", "表格", "场景描述", "原提示词"]] + [
            [a["name"], a["fields"], a["tables"], a["description"], a["prompt"]] for a in existing]
    if any(any(k in a for k in ("related_goods", "related_sku", "related_order")) for a in agents):
        sheets["关联开关"] = [["名称", "关联商品", "关联规格", "关联订单", "业务属性"]] + [
            [a["name"], a.get("related_goods"), a.get("related_sku"), a.get("related_order"), a["attributes"]]
            for a in agents]
    table_gaps = [["目标表", "字段", "处理建议", "来源Agent/意图", "依据或已覆盖列"]]
    sheets["表格缺口清单"] = table_gaps
    for name in gap.get("dangling_refs", []):
        table_gaps.append([name, "", "未在所给资料中找到引用表", "", "核对表名和表格范围"])
    for name, t in gap["tables"].items():
        new = [r["param_tag"] for r in t.get("missing_cols", [])]
        columns = t.get("existing_cols", []) + new
        if columns:
            sheets[sheet_title(name, sheets)] = [columns] + [
                row + [""] * len(new) for row in t.get("rows", [])]
        for row in t.get("missing_cols", []) + t.get("covered", []):
            action = "已覆盖" if row.get("hit_existing_col") else "拟新建表" if t.get("new") else "拟增列"
            table_gaps.append([name, row["param_tag"], action, row.get("sources"),
                               row.get("hit_existing_col") or row.get("reason")])
    return sheets


def analyze(data, args):
    agents = agent_rows(data)
    issues = list(data.get("issues", [])) if isinstance(data, dict) else []
    scenes = read_kb(args.kb, issues) if args.kb else data.get("kb_scenes", []) if isinstance(data, dict) else []
    mapping = locate(agents, scenes, read_data(args.mapping) if args.mapping else {}, issues)
    if args.command == "locate":
        return {"kb_scene_count": len(scenes), "kb_scenes": scenes, "agents": agents,
                "mapping": mapping, "issues": issues}
    gap = table_gap(agents, args, issues)
    exports = {}
    if args.csv_dir:
        for i, (name, table) in enumerate(gap["tables"].items(), 1):
            extra = [m["param_tag"] for m in table.get("missing_cols", [])]
            headers = table.get("existing_cols", []) + extra
            title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)
            path = ensure_path(Path(args.csv_dir) / f"{i}_{title}.csv")
            with path.open("w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(headers)
                for row in table.get("rows", []):
                    writer.writerow(row + [""] * len(extra))
            exports[name] = str(path)
    if args.command == "gap" and not args.xlsx:
        return {**gap, "csv": exports, "issues": issues}
    checks = inspect(data, args)
    existing = agent_rows(read_data(args.existing)) if args.existing else []
    out = {"agents": agents, **checks, "mapping": mapping, "table_gap": gap, "csv": exports, "issues": issues}
    if args.command in ("audit", "matrix"):
        audit = _audit(agents, gap["tables"], args)
        for a, check in zip(agents, checks["checks"]):
            cols = unique(c for name in a["tables"] for c in gap["tables"].get(name, {}).get("existing_cols", []))
            for field in a["fields"]:
                if not cols or _hit(field, cols):
                    continue
                pair = next(((x, y) for x in cols for y in cols if x != y and _key(x+y) == _key(field)), None)
                check["notices"].append(f"查询字段 {field} 可能漏写分隔符，核对 {string(pair)}" if pair else
                                        f"在引用表中未找到 {field}")
        repeated = defaultdict(list)
        for check in checks["checks"]:
            for msg in check["notices"]:
                repeated[msg].append(check["name"])
        audit["common"] = {msg: names for msg, names in repeated.items() if len(names) > 1}
        out["audit"] = audit
        if args.xlsx:
            sheets = {"品类总览": [["接待数", "智能体数", "表格数", "有问法且缺专属覆盖的列"],
                              [audit["record_count"], len(agents), len(gap["tables"]),
                               sum(c["possible_gap"] for c in audit["columns"])]],
                      "表格体检": [["表名", "字段", "专属覆盖", "引用覆盖", "问法次数", "问法", "空值行"]] + [
                          [c["table"], c["field"], c["dedicated"], c["referenced"], c["count"], c["questions"], c["blank_rows"]]
                          for c in audit["columns"]],
                      "Agent 体检": [["名称", "引用表格", "字段", "业务属性", "已识别段落", "提示", "原提示词"]] + [
                          [c["name"], c["tables"], c["fields"], c["attributes"], c["sections_found"], c["notices"], a["prompt"]]
                          for a, c in zip(agents, checks["checks"])],
                      "全局共性问题": [["表名或智能体", "问题"]] + audit["problems"] + [
                          [names, msg] for msg, names in audit["common"].items()],
                      "缺口清单": [["表名", "字段", "问法", "次数"]] + [[c["table"], c["field"], c["questions"], c["count"]]
                                 for c in audit["gaps"]],
                      "数据一致性": [["表名", "字段", "问题", "行号"]] + audit["conflicts"],
                      "口径说明": [["项目", "口径"], ["专属覆盖", f"默认声明少于 {args.broad_fields} 列为专属，结合实际场景复核。"],
                               ["次数", "问法中出现字段名或指定别名的记录数，未出现不代表没有需求。"]]}
            supplemental = _config_sheets(agents, mapping, checks, gap, existing)
            for title in ("合规扫描", "表格缺口清单", "现有覆盖对照"):
                if title in supplemental:
                    sheets[title] = supplemental[title]
            out["xlsx"] = workbook(args.xlsx, sheets)
    elif args.xlsx:
        out["xlsx"] = workbook(args.xlsx, _config_sheets(agents, mapping, checks, gap, existing))
    if args.command == "gap":
        return {**gap, "xlsx": out["xlsx"], "csv": exports, "issues": issues}
    return out
