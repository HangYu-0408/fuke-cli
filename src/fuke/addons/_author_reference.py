"""整理自备问法、已有知识和可选的补充示例，制作审核表与配置模板。"""
from collections import Counter, defaultdict
from pathlib import Path
import re

from . import _author_playbook as rules
from ._author_io import grid, objects, pick, read_data, save_csv, save_json, string, workbook

# 通用类目同义词，不含历史店铺、品牌或排名。资料卡可追加或覆盖。
GROUPS = {
    "3C数码": "3C数码配件 电子数码/耳机 3c数码",
    "图书文教": "书籍/资料 图书 图书/书籍",
    "五金工具": "五金 五金工具行业 园林五金 百货五金",
    "建材/工业材料": "亚克力板", "家具": "住宅家具 办公家具 家用家具",
    "保健食品/用品": "保健用品/保健食品", "母婴用品": "婴儿用品行业 儿童户外出行用品",
    "服装服饰": "内衣 服装 服饰 鞋服", "美妆个护": "化妆品 洗护 洗护类 美妆洗护 孕妇化妆品",
    "厨卫用品": "厨卫", "外包/BPO": "外包", "家用电器": "小家电 电器",
    "家居用品": "挂衣架 家居用品/家具电器", "家纺": "家居用品/定制家纺 家居用品/定制桌布",
    "教育服务": "教育咨询", "汽车用品": "汽车配件 汽配", "运动户外": "渔具 运动/器材",
    "生鲜食品": "生鲜", "节庆用品": "节庆", "食品饮品": "食品 食品/饮品",
}
QA, CUSTOM = "问答知识库", "自定义知识库"
LOCATION = ("shop_id", "scene_id", "condition_id", "content_id")
GENERAL = ["什么时候发货", "发什么快递", "预计多久能到", "怎么开票", "怎么修改地址", "怎么申请售后",
           "退款多久能到账", "商品有运费险吗", "退货地址在哪里", "物流一直没更新怎么办", "商品破损怎么办",
           "收到的商品少件了", "有优惠券吗", "怎么转人工客服"]


def _scope(row, aliases):
    cat = string(pick(row, "行业类目", "category", "类目"))
    sub = string(pick(row, "二级类目", "subcategory"))
    platform = string(pick(row, "平台", "platform"))
    lib = string(pick(row, "知识库类型", "分类", "library", "repository", default=QA))
    lib = {"qa": QA, "问答": QA, "custom": CUSTOM, "自定义": CUSTOM}.get(lib.lower(), lib)
    return (aliases.get(cat.casefold(), cat), sub, rules.PLATFORM_ALIASES.get(platform.casefold(), platform), lib)


def _knowledge(row):
    """Preserve the source of a kb list entry, including different conditions for one question."""
    item = row.get("item")
    if not isinstance(item, dict) or "content" not in item:
        return row
    body = string(item["content"])
    header = re.match(r"^【([^】]+)】", body)
    scene = string(pick(row, "question", "title"))
    return {**row, "场景": scene, "问题": header[0] if header else scene,
            "_kb_answer": body[header.end():].strip() if header else body, "来源类型": "已有知识"}


def _source(args):
    if args.input:
        data = read_data(args.input, args.sheet)
        if isinstance(data, str):
            return [{"问题": line} for line in data.splitlines() if line.strip()]
        if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get("questions"), list)
                                      and "records" not in data):
            values = data if isinstance(data, list) else data["questions"]
            return [{"问题": r} if isinstance(r, str) else r for r in values if isinstance(r, (dict, str))]
        return objects(data, "rows", "records", "questions", "items", "results")
    if args.supplements:
        return [{"问题": q, "来源类型": "通用示例（非历史排名）"} for q in GENERAL]
    return []


def _select(rows, limit, per_scene):
    groups = defaultdict(list)
    for row in sorted(rows, key=rules.row_score, reverse=True):
        groups[row["场景"]].append(row)
    output = []
    for rank in range(max(map(len, groups.values()), default=0)):
        if per_scene is not None and rank >= per_scene:
            break
        for choices in groups.values():
            if limit is not None and len(output) >= limit:
                return output
            if rank < len(choices):
                output.append({**choices[rank], "场景排名": rank + 1})
    return output


def _prefix(folder, parts):
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", "_".join(p for p in parts if p)) or "店铺"
    folder = Path(folder).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    names = [f.name for f in folder.iterdir()]
    prefix, count = base, 1
    while any(n.startswith(prefix + "_") for n in names):
        count += 1
        prefix = f"{base}_{count}"
    return folder / prefix


def _template(prefix, rows, final=False):
    body = [{"序号": n, "分类": r["知识库类型"], "场景": r["场景"], "问题场景": r["场景"],
             "问题": r["问题"], rules.TEMPLATE_HEADERS[-1]: r["回复内容"]} for n, r in enumerate(rows, 1)]
    sheets = {"店铺": grid(body, rules.TEMPLATE_HEADERS),
              "商品": [rules.SECONDARY_TEMPLATE_HEADERS], "活动": [rules.SECONDARY_TEMPLATE_HEADERS]}
    label = "可导入" if final else "完整待审核"
    result = {"template": workbook(f"{prefix}_{label}_知识库配置模板.xlsx", sheets)}
    if final:
        result["csv"] = save_csv(f"{prefix}_可导入.csv", body, rules.TEMPLATE_HEADERS)
    return result


def _export(args, report, rows, parts):
    prefix = _prefix(args.output_dir, parts + ["参考稿"])
    files = _template(prefix, rows)
    location = [field for field in LOCATION if any(field in row for row in rows)]
    for lib in (QA, CUSTOM):
        files[lib] = save_csv(f"{prefix}_{lib}.csv", [r for r in rows if r["知识库类型"] == lib], rules.DETAIL_FIELDS + location)
    pending = Counter(q for r in rows for q in r["待补充店铺资料"].split("；") if q)
    audit = [{**row, "序号": i, "建议参考回复": row["回复内容"], "审核后答案": row["回复内容"],
              "审核状态": "待审核"} for i, row in enumerate(rows, 1)]
    sheets = {
        "审核清单": grid(audit, rules.AUDIT_HEADERS + location),
        "使用说明": [["事项", "说明"], ["范围", "核对类目、平台、适用商品和资料来源。"],
                 ["核实", "检查政策、时效、风险提示和语气。"], ["修改", "把最终话术写入审核后答案。"],
                 ["选择", "可标为通过、待审核或删除。"], ["导出", "用 author import 整理已选行，结果保存在本机。"]],
        "待补充店铺资料": [["序号", "建议最后确认的问题", "影响的配置条数"]] +
                       [[i, q, count] for i, (q, count) in enumerate(pending.most_common(), 1)]}
    files["audit"] = workbook(f"{prefix}_审核清单.xlsx", sheets, {"审核清单": ("M", "待审核,通过,删除")})
    files["report"] = save_json(f"{prefix}_报告.json", {**report, "pending": pending, "files": files})
    return files


def reference(args):
    profile = read_data(args.shop_profile) if args.shop_profile else {}
    aliases = {alias.casefold(): cat for cat, values in GROUPS.items() for alias in [cat, *values.split()]}
    aliases.update({k.casefold(): v for k, v in profile.get("category_aliases", {}).items()})
    category, sub, platform, _ = _scope(
        {"category": args.category or profile.get("category"),
         "subcategory": args.subcategory or profile.get("subcategory"),
         "platform": args.platform or profile.get("platform")}, aliases)
    tone = args.tone or profile.get("tone") or "自然口语"
    profile["_matched_category"] = category
    fine = profile["_fine_category"] = rules.resolve_fine_category(profile, category)
    source = _source(args)
    source_label = "自备资料" if args.input else "通用示例，无历史排名" if args.supplements else "未提供语料"
    scope_counts = Counter(_scope(row, aliases) for row in source)
    options = [dict(zip(("category", "subcategory", "platform", "library", "rows"), (*k, count)))
               for k, count in scope_counts.items()]
    if args.list_options or args.list_subcategories or args.command == "options":
        main = aliases.get(string(args.list_subcategories).casefold(), args.list_subcategories or category)
        return {"options": [r for r in options if not main or r["category"] == main],
                "aliases": aliases, "platform_aliases": rules.PLATFORM_ALIASES,
                "facts": rules.FACT_QUESTIONS, "intents": list(rules.PLAYBOOKS),
                "source": source_label}
    if not category and sub:
        parents = {c for c, s, p, _ in scope_counts if s == sub and (not platform or p == platform)}
        if len(parents) == 1:
            category = profile["_matched_category"] = parents.pop()
    exact = any((not category or c == category) and s == sub and (not platform or p == platform)
                for c, s, p, _ in scope_counts)
    broad = bool(sub and not exact and args.match_mode == "broad" and args.input)
    candidates, issues = defaultdict(dict), []
    skipped = 0
    original_count = len(source)
    if args.supplements:
        if not category:
            categories = {c for c, _, p, _ in scope_counts if c and (not platform or not p or p == platform)}
            if len(categories) == 1:
                category = categories.pop()
        supplement = (rules.FOOD_CUSTOM_SUPPLEMENTS if category in {"食品饮品", "生鲜食品", "保健食品/用品"}
                      else rules.THREE_C_CUSTOM_SUPPLEMENTS if category == "3C数码" else [])
        if supplement and args.input:
            source_label = "自备资料及类目示例"
        source.extend({"问题": q, "场景": s, "知识库类型": CUSTOM, "来源类型": "类目示例（非历史排名）"}
                      for s, q in supplement)
    for n, row in enumerate(source, 1):
        row = _knowledge(row)
        c, s, p, lib = _scope(row, aliases)
        if (category and c and c != category) or (platform and p and p != platform):
            skipped += 1
            continue
        if args.input and n <= original_count and s != ("" if broad else sub):
            if sub or any(not k[1] and k[0] == c and k[2] == p for k in scope_counts):
                skipped += 1
                continue
        question = string(pick(row, "问题", "question", "顾客原声", "last_question", "问法", "知识问题",
                               "知识问题(必填)", "常见问法", "顾客问法"))
        if not question:
            issues.append(row.get("message") or f"第 {n} 行缺少问题")
            continue
        q = question if "_kb_answer" in row else rules.clean_question(question)
        scene = string(pick(row, "场景", "scene", "问题场景", "scene_name"))
        intent = string(pick(row, "咨询意图", "intent")) or rules.classify_row_intent(scene, q)
        if "_kb_answer" not in row or not scene:
            scene = (rules.normalize_output_scene(scene, q, intent) if intent != "其他咨询"
                     else rules.sanitize_text(scene) or q.strip("【】"))
        scope = (c or category, s or ("" if broad else sub), p or platform, lib)
        r = {k: row[k] for k in (*LOCATION, "_kb_answer", "配置类型", "最高单店近7日咨询量",
                                       "汇总近7日咨询量", "出现次数", "来源客户数", "来源店铺数")
             if k in row}
        r.update({"问题": q, "场景": scene, "行业类目": scope[0], "二级类目": scope[1], "平台": scope[2],
                  "知识库类型": lib, "咨询意图": intent, "细分类目": fine,
                  "来源类型": row.get("来源类型") or "自备语料", "类目平台排名": row.get("类目平台排名", ""),
                  "原类目平台排名": pick(row, "类目平台排名", "原类目平台排名")})
        key = (q, *(string(r.get(field)) for field in LOCATION))
        old = candidates[scope].get(key)
        if not old or rules.row_score(r) > rules.row_score(old):
            candidates[scope][key] = r
    output = []
    blank = args.content_mode == "zero-source"
    for scope, pool in candidates.items():
        custom = scope[3] == CUSTOM
        selected = _select(pool.values(), args.custom_limit if custom else args.qa_limit,
                           args.custom_per_scene if custom else args.qa_per_scene)
        by_intent = defaultdict(list)
        for row in pool.values():
            by_intent[row["咨询意图"]].append(row["场景"])
        local = {**profile, "_matched_category": scope[0]}
        local["_fine_category"] = rules.resolve_fine_category(profile, scope[0])
        for row in selected:
            intent = row["咨询意图"]
            existing = row.pop("_kb_answer", None)
            if blank:
                answer, method = "", "零源留空"
            elif existing is not None:
                answer, method = string(existing), "保留已有知识"
            else:
                draft = profile.get("replies", {}).get(intent) or rules.build_intent_reply(intent, local)
                answer = rules.clean_reply_text(draft, tone) if draft else ""
                method = "按意图拟写" if answer else "待按店铺资料编写"
            level, risks, advice = rules.analyze_risk(row["问题"], answer)
            row.update({"回复内容": answer, "细分类目": local["_fine_category"], "聚合参考数": len(by_intent[intent]),
                        "聚合场景数": len(set(by_intent[intent])), "质量评分": rules.reply_quality_score(answer, intent),
                        "生成方式": method,
                        "待补充店铺资料": "；".join(rules.missing_fact_questions(intent, local)),
                        "风险等级": level, "风险类型": risks, "建议处理": advice, "新店使用前需确认": "是"})
        selected.sort(key=lambda row: bool(row["待补充店铺资料"]))
        for n, row in enumerate(selected, 1):
            row["本次排名"] = n
        output.extend(selected)
    review = rules.independent_review(output)
    if blank:
        for row in output:
            row.update({"独立复核状态": "待编写答案", "独立复核问题": "", "质量评分": ""})
        review = {"pending": len(output)}
    if not source and not args.input:
        issues.append("请提供问法、接待资料或 kb list 保存的知识文件。需要示例可加 --supplements。")
    elif not output:
        issues.append("没有匹配的问题，请核对范围或参考 options 中的组合。")
    report = {"count": len(output), "source": source_label,
              "options": options, "out_of_scope": skipped, "used_parent": broad, "mode": args.content_mode,
              "tone": tone, "quality": rules.quality_summary(output) if not blank else {},
              "counts": dict(Counter(r["知识库类型"] for r in output)), "review": review, "issues": issues}
    if args.output_dir and output:
        report["files"] = _export(args, report, output, [category, "" if broad else sub, platform, args.content_mode])
    return {**report, "rows": output}


def import_rows(args):
    path = args.review_file or args.input
    if not path:
        raise ValueError("请提供 --input 审核表、配置表或待导入资料。")
    data = read_data(path, args.sheet)
    rows, skipped, issues = [], [], []
    for i, row in enumerate(objects(data, "rows", "records", "items", "results"), 2):
        row = _knowledge(row)
        status = string(row.get("审核状态"))
        if "审核状态" in row and status not in (args.status or ["通过", "已通过", "保留"]):
            skipped.append({"row": i, "status": status})
            continue
        q = string(pick(row, "问题", "question", "知识问题", "知识问题(必填)"))
        answer = string(row.get("审核后答案") if "审核后答案" in row else
                        pick(row, "回复内容", "答案", "answer", "_kb_answer", "知识内容", "知识内容(必填)",
                             rules.TEMPLATE_HEADERS[-1]))
        if not q or not answer:
            issues.append(f"第 {i} 行缺少问题或最终答案")
            continue
        rows.append({**{k: row[k] for k in LOCATION if k in row},
                     "场景": string(pick(row, "场景", "问题场景", "scene")) or q.strip("【】"),
                     "知识库类型": _scope(row, {})[-1], "问题": q, "回复内容": answer})
    result = {"count": len(rows), "skipped": skipped, "issues": issues, "rows": rows}
    if args.output_dir and rows:
        result["files"] = _template(_prefix(args.output_dir, ["店铺知识"]), rows, True)
    return result
