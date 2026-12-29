"""店铺测试窗、焦点商品与客服。测试时只读取实际命中信息，不改变线上绑定。"""
from __future__ import annotations

import time

from .client import ERRORS, connect, identifier
from .regression import normalize_dialogue_evidence


def ask(api, args, product, agent_id):
    questions = ([args.question] if args.question else []) + args.also
    if not questions:
        raise ValueError("请提供 --question 或 --also。")
    expected = {"reference_id": args.scene_id, "reference_condition_id": args.condition_id,
                "reference_content_id": args.content_id}
    expected = {k: str(v) for k, v in expected.items() if v is not None}
    replies = []
    for question in questions:
        item = {"question": question}
        try:
            stamp = int(time.time())
            response = api.dialogue_snapshot(shop_id=api.sid, history=[{"role": "user", "content": question}],
                                             focus_product=product, order_type=args.order_type, csr_id=args.csr_id,
                                             specify_csr=int(bool(args.csr_id)), specify_type=args.specify_type)
            trace = normalize_dialogue_evidence(response["raw"])
            item.update(dialogue_at=stamp, answer=response["answer"], trace=trace, runtime=response["runtime"])
            if agent_id:
                item["agent_hit"] = trace["used_agent_id"] == str(agent_id)
            if expected:
                item["binding_hit"] = all(trace[k] is not None and str(trace[k]) == v for k, v in expected.items())
            if agent_id or expected:
                item["verified"] = bool(response["answer"] and item.get("agent_hit", True)
                                        and item.get("binding_hit", True))
        except ERRORS as exc:
            item.update(error=str(exc), verified=False)
        replies.append(item)
    if len(replies) == 1:
        return replies[0]
    return {"replies": replies, "failures": sum(x.get("verified") is False for x in replies)}


def run(args):
    api = connect(args)
    result = {"shop_id": api.sid, "issues": api.issues}
    try:
        if args.action == "products":
            return dict(result, products=api.products(args.keyword, partial=True))
        if args.action == "list-csrs":
            rows = api.pages(lambda p, n: api.call("POST", "/user/getUserList", body={
                "shopId": api.sid, "page": p, "pageSize": n}), size=api.page_size or 100, partial=True)
            if args.keyword:
                keys = ("id", "ID", "csr_id", "user_id", "name", "user_name", "nick_name", "nickname", "csr_name")
                keyword = args.keyword.casefold()
                rows = [row for row in rows if any(keyword in str(row.get(k, "")).casefold() for k in keys)]
            return dict(result, csrs=rows)
        product = api.resolve_focus_product(api.sid, args.product_id, by_id=True) if args.product_id else None
        if product:
            result.update(product_id=product["c_id"], goods_id=product["id"], goods_template_id=product.get("template_id"))
        agent_id = args.agent_id
        if args.agent_name:
            agent_id = identifier(api.agent(agent_id, args.agent_name), "agent_id")
        if agent_id:
            result["agent_id"] = agent_id
        result.update(ask(api, args, product, agent_id))
    except ERRORS as exc:
        result.update(error=str(exc), verified=False)
        if hasattr(exc, "candidates"):
            result["candidates"] = exc.candidates
    return result
