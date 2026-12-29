"""按需取接待明细、智能体和表格，离线复用同样的整理逻辑。"""
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re

from ._author_io import grid, many, objects, pick, read_data, save_json, string, unique, workbook
from ._author_playbook import classify_row_intent
from ._author_rules import DELIVERY_LABELS, _mode_label, derive_delivery_state


def _dates(args):
    days = [d.strip() for raw in args.days for d in re.split("[,，]", raw) if d.strip()]
    if args.start or args.end:
        start = date.fromisoformat(args.start or args.end)
        end = date.fromisoformat(args.end or args.start)
        if end < start:
            raise ValueError("结束日期早于开始日期")
        days.extend((start + timedelta(days=n)).isoformat() for n in range((end-start).days + 1))
    return unique(days)


def _pages(get, size, issues, source, key=None):
    from ._assistant.client import ERRORS, records
    rows, page, total, seen, missed = [], 1, None, set(), 0
    while True:
        try:
            data = get(page)
            batch = records(data, key)
            if isinstance(data, dict):
                reported = pick(data, "total_count", "count", "total")
                if reported != "":
                    total = int(reported)
            if not batch:
                if total and len(rows) < total:
                    issues.append(f"{source} 第 {page} 页为空，取得 {len(rows)}/{total} 条")
                break
            signature = tuple(string(pick(r, "id", "_id", "request_id", default=r))
                              for r in batch if isinstance(r, dict))
            if signature in seen and (total is None or any("id" in r or "request_id" in r for r in batch)):
                issues.append(f"{source} 第 {page} 页重复，后续数据未确认")
                break
            seen.add(signature)
            rows.extend(batch)
            if total is not None and len(rows) + missed >= total:
                break
            if total is None and (size <= 0 or len(batch) < size):
                break
            page += 1
        except ERRORS as e:
            issues.append(f"{source} 第 {page} 页读取失败，{e}")
            if total and size > 0 and page * size < total:
                missed += size
                page += 1
                continue
            break
    return rows, total


def fetch(args):
    # 仅在线动作加载共享客户端，沿用 Context、shop_client 和双身份店铺定位。
    from ._assistant.client import ERRORS, connect, identifier, route_id, settings
    days = _dates(args) if args.command == "collect" else []
    extra = settings(args.params)
    if args.command == "collect" and not days and not extra:
        raise ValueError("线上取接待请提供 --day、--start/--end 或 --params，也可以直接读本地 --input。")
    api = connect(args)
    issues, size = api.issues, args.page_size
    meta = {"shop_id": api.sid, "shop_name": api.shop.name, "platform": api.shop.platform}
    out = {"metadata": meta, "issues": issues}
    if args.command == "collect":
        out["records"] = []
        meta.update(days=days, chunks=[])
        for day in days or [""]:
            query = {"search_type": 1, "score_min": 0, "score_max": 100, "key_words": "",
                     "page_size": size, **extra}
            if day:
                query.setdefault("start_time", day)
                query.setdefault("end_time", day)
            rows, total = _pages(lambda page: api.call("GET", f"/deepTuning/getMsgList/{api.sid}",
                                 query={**query, "page": page}), int(query["page_size"]), issues, day or "接待")
            meta["chunks"].append({"date": day, "fetched": len(rows), "api_total_count": total})
            out["records"].extend(r for r in rows if isinstance(r, dict)
                                  and string(r.get("shop_id", api.sid)) == str(api.sid))
    elif args.command in ("list-agents", "agent-detail"):
        agents = [{"id": k} for k in args.agent_id] if getattr(args, "agent_id", None) else api.list_agents()
        if args.command == "list-agents":
            out["agents"] = agents
        else:
            out["details"] = []
            for row in agents:
                key = identifier(row, "agent_id")
                try:
                    out["details"].append({**row, **api.get_agent(key)})
                except ERRORS as e:
                    issues.append(f"智能体 {key} 详情未取到，{e}")
    else:
        tables = [{"id": k} for k in args.table_id] if args.table_id else api.list_table_knowledge()
        out["tables"] = []
        for entry in tables:
            key = identifier(entry, "table_id")
            table = dict(entry)
            try:
                detail = api.call("GET", "/tableKnowledge/getTableKnowledge/" + route_id(key))
                if isinstance(detail, dict):
                    table.update(detail)
            except ERRORS as e:
                issues.append(f"表 {key} 表头未取到，{e}")
            if str(table.get("shop_id", api.sid)) != str(api.sid):
                issues.append(f"表 {key} 的店铺与当前选择不一致")
                continue
            rows, total = _pages(lambda n: api.get_table_rows(key, n, size, extra.get("key_words", "")),
                                 size, issues, f"表 {key}", "cell_data")
            out["tables"].append({**table, "cells": rows, "cell_count": total if total is not None else len(rows)})
    return out


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _buyer(history):
    lines = []
    for m in objects(history):
        value = pick(m, "text", "content", "message", "msg")
        nested = _object(value)
        original = _object(nested.get("originalData"))
        role = string(pick(original, "role") or pick(m, "role", "sender_type", "msg_type", "type"))
        if role in ("0", "user", "customer", "buyer", "买家") or original.get("is_customer") or original.get("user_nickname"):
            if nested:
                value = pick({**original, **nested}, "text", "content", "message", "msg", "content_text", "original_text")
            if value:
                lines.append(string(value))
    return "\n".join(lines)


def _created(value):
    raw = string(value).replace("/", "-")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if not parsed.tzinfo:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return raw


def question_intent(question):
    intent = classify_row_intent("", question)
    if intent != "其他咨询":
        return intent
    if re.search(r"尺码|码数|穿几码|选.{0,3}码|[大小]一码|偏[大小]|腰围|胸围|身高|体重", question):
        return "尺码选择"
    from ._author_intents import NOISE_LABEL, classify
    label, _ = classify(question)
    return label if label != NOISE_LABEL else "其他咨询"


def normalize(r, categories=None):
    params, result = _object(r.get("ai_params")), _object(r.get("result"))
    products = objects(params.get("goods_info_list", []))
    product = string(pick(r, "关联商品", "goods_params_name", "goods_name", "product", "商品名称")
                     or unique(string(g.get("goods_name")) for g in products))
    product_id = string(pick(r, "商品编号", "goods_params_id", "product_id", "goods_id", "itemId", "c_id")
                        or unique(string(pick(g, "goods_c_id", "goods_merchant_id")) for g in products))
    category = string(pick(r, "品类", "category", "商品分类", "category_name"))
    for label, words in (categories or {}).items():
        if any(string(w).casefold() in product.casefold() for w in many(words) if w):
            category = label
            break
    history = r.get("买家对话") or _buyer(params.get("message_history", r.get("message_history", [])))
    q = string(pick(r, "顾客原声", "问题", "question", "last_question", "买家问题")
               or result.get("last_question") or (history.splitlines()[-1] if history else ""))
    status = pick(r, "_send_status_raw", "_send_status", "send_status", "状态码", "发送状态")
    mode = pick(r, "_night_watch_mode", "night_watch_mode", "接待模式")
    sent = pick(r, "_actually_sent", "actually_sent", "实际发送")
    state = DELIVERY_LABELS.get(derive_delivery_state(status, mode, sent))
    stated = pick(r, "投递状态", "发送状态")
    if stated == "已发送":
        stated = "正常回复"
    if stated in DELIVERY_LABELS.values():
        state = stated
    if not state:
        state = r.get("投递状态") or (status if status in DELIVERY_LABELS.values() else "无法判定")
    return {"_source_id": string(pick(r, "_source_id", "id", "request_id")), "_row_key": string(r.get("_row_key")),
            "问题时间": string(pick(r, "问题时间", "time")) or _created(pick(r, "created_at", "CreatedAt")),
            "品类": category or "未归类", "商品编号": product_id, "关联商品": product,
            "顾客原声": q, "买家对话": history or q,
            "AI客服回复": string(pick(r, "AI客服回复", "reply", "result_text", "answer", "_generated_reply")
                             or pick(result, "result_text", "result")),
            "状态码": status, "接待模式": _mode_label(mode) or mode, "实际发送": sent,
            "投递状态": state,
            "意图": string(pick(r, "意图", "intent", "咨询意图", "场景")) or question_intent(q)}


def _sample(rows, size):
    if not size or size < 0 or size >= len(rows):
        return rows
    buckets = defaultdict(deque)
    for row in rows:
        buckets[row["关联商品"] or row["商品编号"]].append(row)
    remaining = deque(sorted(buckets.values(), key=len, reverse=True))
    picked = []
    while remaining and len(picked) < size:
        queue = remaining.popleft()
        picked.append(queue.popleft())
        if queue:
            remaining.append(queue)
    return picked


def collect(args, data):
    meta = data.get("metadata", {}) if isinstance(data, dict) else {}
    issues = list(data.get("issues", [])) if isinstance(data, dict) else []
    source = data.get("material", data) if isinstance(data, dict) else data
    raw = objects(source, "records", "full_records", "rows", "list", "items")
    days = _dates(args) if args.input else []
    categories = read_data(args.categories) if args.categories else {}
    category = args.category or (args.focus if args.focus_type == "category" else "")
    product = args.product or (args.focus if args.focus_type == "product" else "")
    records, seen, repeats, no_date = [], set(), 0, 0
    for row in raw:
        rec = normalize(row, categories)
        if days and rec["问题时间"][:10].replace("/", "-") not in days:
            no_date += int(not rec["问题时间"])
            continue
        if category and category.casefold() not in rec["品类"].casefold() and not (
                rec["品类"] == "未归类" and category.casefold() in rec["关联商品"].casefold()):
            continue
        if product and product.casefold() not in (rec["关联商品"] + "\n" + rec["商品编号"]).casefold():
            continue
        if args.product_id and args.product_id not in re.split(r"[,，、;；|\s]+", rec["商品编号"]):
            continue
        if args.keyword and not any(w.casefold() in rec["顾客原声"].casefold() for w in args.keyword):
            continue
        key = rec["_source_id"]
        if key and key in seen:
            repeats += 1
            continue
        if key:
            seen.add(key)
        records.append(rec)
    if no_date:
        issues.append(f"{no_date} 条记录缺少日期，未计入所选日期")
    if not records:
        issues.append("所选范围没有接待记录")
    records.sort(key=lambda row: row["问题时间"], reverse=True)
    groups, stats, questions = defaultdict(list), defaultdict(list), defaultdict(list)
    for i, r in enumerate(records, 1):
        r["_row_key"] = r["_row_key"] or f"r{i:06d}"
        stats[r["品类"]].append(r)
        q = r["顾客原声"]
        if not re.fullmatch(r"\s*(?:好的?|嗯+|收到|谢谢|你好|您好|在吗|ok|\[[^\]]+\])?[\W_]*", q, re.I):
            groups[r["意图"]].append(r)
            questions[q].append(r)
    def blind(rows):
        return sum(r["投递状态"] in ("未发送", "兜底回复") for r in rows)
    scenes = [{"intent": k, "needs_review": k == "其他咨询", "count": len(v), "blind_count": blind(v),
               "questions": unique(r["顾客原声"] for r in v), "row_keys": [r["_row_key"] for r in v],
               "products": unique(r["关联商品"] for r in v)}
              for k, v in sorted(groups.items(), key=lambda pair: -len(pair[1]))]
    by_category = [{"品类": k, "记录": len(v), "未发送和兜底": blind(v),
                    "商品": unique(r["关联商品"] for r in v), "问法": unique(r["顾客原声"] for r in v)}
                   for k, v in stats.items()]
    frequent = [{"问法": q, "出现次数": len(v), "未发送和兜底": blind(v), "行号": [r["_row_key"] for r in v]}
                for q, v in sorted(questions.items(), key=lambda pair: -len(pair[1]))]
    out = {"metadata": meta, "platform": args.platform or meta.get("platform_code") or meta.get("platform", ""),
           "focus": {"category": category, "product": product, "product_id": args.product_id,
                     "days": days or meta.get("days", []), "input": len(raw), "duplicates": repeats},
           "scope": args.scope, "record_count": len(records), "blind_count": blind(records),
           "delivery_state_counts": dict(Counter(r["投递状态"] for r in records)),
           "categories": by_category, "questions": frequent, "top_scenes": scenes, "issues": issues}
    if args.output_dir:
        folder = Path(args.output_dir).expanduser()
        files = {"material": save_json(folder / "scope_material.json", out),
                 "records": save_json(folder / "scope_records.json", {"metadata": meta, "focus": out["focus"], "records": records})}
        digest = folder / "scope_digest.txt"
        digest.write_text("\n".join([args.scope or "接待问法"] + [
            f"{s['intent']}（{s['count']} 次，其中未发送或兜底 {s['blind_count']} 次）\n" +
            "\n".join(s["questions"]) for s in scenes]), encoding="utf-8")
        out["files"] = {**files, "digest": str(digest)}
    if args.sample_size or args.blindspot_sample_size or args.batch_size or args.action == "prepare-material":
        samples = {"sample": _sample(records, args.sample_size),
                   "blindspot": _sample([r for r in records if r["投递状态"] in ("未发送", "兜底回复")],
                                        args.blindspot_sample_size)}
        out["sample_counts"] = {k: len(v) for k, v in samples.items()}
        if args.output_dir:
            for name, rows in samples.items():
                size = args.batch_size if args.batch_size and args.batch_size > 0 else len(rows) or 1
                out["files"][name] = [
                    save_json(folder / f"{name}_batch_{n:03d}.json",
                              {"batch_index": n, "records": rows[start:start+size]})
                    for n, start in enumerate(range(0, len(rows), size), 1)]
        else:
            out["samples"] = samples
    out["records"] = records
    if args.xlsx:
        out["xlsx"] = workbook(args.xlsx, {
            "品类分析": grid(by_category, ["品类", "记录", "未发送和兜底", "商品", "问法"]),
            "高频问法": grid(frequent, ["问法", "出现次数", "未发送和兜底", "行号"]),
            "接待素材": grid(records, list(records[0]) if records else ["顾客原声"])})
    return out
