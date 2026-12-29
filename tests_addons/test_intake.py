"""Synthetic shop and workbooks. No account, browser or HTTP connection."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile
from threading import Lock, Barrier
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fuke.cli import main
from fuke.knowledge.common import ExportError
from fuke.knowledge.fuke_client import Shop
from fuke.addons._intake.conditions import PRODUCT_LINK_PLACEHOLDER, build_condition, contents, digest
from fuke.addons._intake.service import Uncertain, WRITES


def entry(key="one", sid=31, text="【测试问法】测试答复", **fields):
    return {"id": key, "scene_id": sid, "knowledge": text, "utterances": ["测试问法"],
            "conditions": {"order_stages": ["发货前"]}, **fields}


class Store:
    def __init__(self):
        self.shop = Shop(21, "合成测试店", "pdd")
        self.customer_id = self.shop_owner_id = 42
        self.calls = []
        self.lock = Lock()
        self.barrier = None
        self.scenes = {31: {"id": 31, "title": "测试场景", "biz_kb_qa_conditions": []},
                       32: {"id": 32, "title": "测试二", "biz_kb_qa_conditions": []},
                       47: {"id": 47, "title": "【特殊消息】收到顾客发送商品链接", "biz_kb_qa_conditions": []}}
        self.products = [{"id": 202, "shop_id": 21, "c_id": "A1"}, {"id": 203, "shop_id": 21, "c_id": "B2"}]
        self.extra = []
        self.custom = set()
        self.seq = 300
        self.failure = None
        self.delay = 0
        self.partial = {}
        self.hook = None

    def select_shop(self, name, platform, shop_id):
        self.selection = (name, platform, shop_id)
        return self.shop

    def new_id(self):
        self.seq += 1
        return self.seq

    def writes(self):
        return [(path, body) for path, body in self.calls if path in WRITES]

    def add_existing(self, rows, sid=31, cid=99, **spec):
        condition = build_condition(21, "pdd", {"order_stages": ["发货前"], **spec}, {})
        condition.update(id=cid, csr_type=0, timeliness_id=0, biz_kb_qa_content_v2s=rows)
        self.scenes[sid]["biz_kb_qa_conditions"].append(condition)
        return condition

    def _request(self, method, path, body=None, query=None):
        params = body or query
        self.calls.append((path, deepcopy(params)))
        if path in WRITES and self.barrier:
            self.barrier.wait(timeout=3)
        with self.lock:
            if self.hook:
                reply = self.hook(path, params)
                if reply is not None:
                    return reply
            if path == "/kb/v2/capabilities":
                return {"code": 0, "data": {"runtime_ready": True}}
            if path == "/commodity/getShopAllCommodity":
                rows = self.products
                if body["search_name"]:
                    rows = [p for p in rows + self.extra if body["search_name"] in p["c_id"]]
                return self.page(rows, body)
            if path == "/kb/getData":
                ids = body["search_qa_ids"]
                q = body["regex_content"]
                rows = []
                for sid, scene in self.scenes.items():
                    if body["industry_system_type"] != (3 if sid in self.custom else 1):
                        continue
                    if ids and sid not in ids:
                        continue
                    if q and (q == "漏召回" or (q.startswith("自建") and scene.get("question") != q)):
                        continue
                    rows.append(scene)
                if ids and self.delay and self.writes():
                    self.delay -= 1
                    rows = [{**r, "biz_kb_qa_conditions": []} for r in rows]
                return self.page(rows, body)
            if path == "/kb/addKeywordKBQa":
                sid = self.new_id()
                self.scenes[sid] = {"id": sid, "question": body["question"], "biz_kb_qa_conditions": []}
                self.custom.add(sid)
                return {"status_code": 200, "data": sid}
            if path in ("/kb/addCondition", "/kb/updateCondition"):
                sid = body.get("kb_qa_id") or next(
                    key for key, scene in self.scenes.items()
                    if any(c["id"] == body["condition_id"] for c in scene["biz_kb_qa_conditions"]))
                if self.failure == sid:
                    return {"code": 0, "status_code": 420106}
                conditions = self.scenes[sid]["biz_kb_qa_conditions"]
                if path == "/kb/addCondition":
                    condition = deepcopy(body)
                    del condition["biz_kb_qa_contents"]
                    condition.update(id=self.new_id(), csr_type=0, timeliness_id=0)
                    conditions.append(condition)
                else:
                    condition = next(c for c in conditions if c["id"] == body["condition_id"])
                    assert bool(body.get("content_only")) != bool(body.get("append_only"))
                rows = deepcopy(contents(condition))
                changes = deepcopy(body["biz_kb_qa_contents"])
                for row in changes:
                    row.setdefault("enabled", True)
                    if body.get("content_only"):
                        assert len(changes) == 1
                        ident = row.pop("content_id")
                        rows[next(i for i, old in enumerate(rows) if old["id"] == ident)] = row
                    else:
                        assert not row.get("id") and not row.get("content_id")
                        row["id"] = self.new_id()
                        rows.append(row)
                condition["biz_kb_qa_content_v2s"] = rows
                if self.partial.get("lost_response"):
                    raise Uncertain("合成中断")
                if self.partial.get("drop_old"):
                    rows.pop(0)
                if self.partial.get("wrong_type"):
                    rows[-1]["knowledge_type"] = 5
                if self.partial.get("wrong_todo"):
                    rows[-1]["tag_meta"] = []
                if self.partial.get("wrong_plan"):
                    rows[-1]["todo_plan_id"] = ""
                if self.partial.get("wrong_products"):
                    condition.update(merchant_relation_type=0, relation_ids=[])
                return {"code": 0, "data": {"eq_condition_id": 0}}
        raise AssertionError(path)

    @staticmethod
    def page(rows, body):
        start = (body["page"] - 1) * body["page_size"]
        return {"status_code": 200, "data": {"list": deepcopy(rows[start:start + body["page_size"]]) or None,
                                             "total": len(rows)}}


class Case(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.store = Store()
        factory = patch("fuke.accounts.shop_client", return_value=self.store)
        self.factory = factory.start()
        self.addCleanup(factory.stop)
        network = patch("fuke.knowledge.fuke_client.FukeClient._open", side_effect=AssertionError("禁止联网"))
        network.start()
        self.addCleanup(network.stop)

    def file(self, data, name="plan.json"):
        target = self.home / name
        target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8-sig")
        return target

    def call(self, *args, code=0):
        output = StringIO()
        online = args[0] not in ("read", "prefill", "template", "organize")
        options = ["--home", str(self.home), "--base-url", "https://synthetic.invalid/api/v9"] if online else []
        with redirect_stdout(output):
            actual = main(["init" if args[0] == "apply" else "kb", *map(str, args), *options, "--json"])
        self.assertEqual(code, actual, output.getvalue())
        return json.loads(output.getvalue())

    def save(self, data, *args, code=0):
        return self.call("save", "--plan", self.file(data), *args, code=code)


class Local(Case):
    def test_template_round_trip(self):
        target = self.home / "测试.xlsx"
        self.assertEqual(self.call("template", "-o", target)["rows"], 41)
        read = self.call("read", "--input", target)
        self.assertEqual(read["items"][21]["question"], "商品产地是哪里？")
        self.assertEqual(read["summary"]["unfilled"], 41)
        self.assertEqual(read["items"][0]["cells"]["业务逻辑"], "B2")
        with ZipFile(target) as book:
            styles = book.read("xl/styles.xml")
            self.assertEqual(styles.count(b'style="thick"'), 4)
            self.assertIn(b'wrapText="1"', styles)
            self.assertNotIn(b'r="D1"', book.read("xl/worksheets/sheet1.xml"))
        self.factory.assert_not_called()

    def test_prefill_optional_products_and_custom_rules(self):
        target = self.home / "商品.xlsx"
        rules = [{"number": 22, "answer": "合成回答", "product_ids": ["0012", "A1"]}, ["新问题", "合成答案"]]
        self.assertEqual(self.call("prefill", "--input", self.file(rules), "--out", target)["rows"], 42)
        read = self.call("organize", "--input", target)
        self.assertEqual(read["rules"][0]["product_ids"], ["0012", "A1"])
        self.assertEqual(read["items"][21]["cells"]["商品ID"], "D23")
        self.assertEqual(read["summary"]["rules"], 2)

    def test_merge_workbooks_disambiguates_product_ranges_and_references(self):
        x = self.file([["问题", "规则", "", "A1"], ["问题", "规则", "", "B2"]], "a.json")
        y = self.file([["问题", "规则", "", "A1"], ["问题", "不同", "", "B2"]], "b.json")
        doc = self.call("organize", "--input", x, "--input", y)
        self.assertEqual(doc["rules"][0]["source_ids"], ["1:row-2", "2:row-2"])
        self.assertEqual(doc["summary"]["different_answers"], 1)
        self.assertEqual(len(doc["rules"]), 3)

    def test_partial_source_failure(self):
        result = self.call("read", "--input", self.home / "missing.xlsx", "--input", self.file({"1": "答"}), code=1)
        self.assertEqual(result["items"][0]["id"], "2:row-2")
        self.assertTrue(result["errors"])

    def test_original_preview_alias(self):
        result = self.call("preview", "--input", self.file({"1": "答"}))
        self.assertEqual(len(result["rules"]), 1)
        self.factory.assert_not_called()

    def test_original_plan_markdown_and_skipped(self):
        plan = {"items": [entry(source_ids=["row-2"], source_evidence=["合成规则"]),
                          {"id": "later", "status": "needs_clarification", "reason": "待补资料"}]}
        path = self.home / "预览.md"
        doc = self.call("preview", "--intake", self.file({"1": "合成规则"}, "source.json"),
                        "--plan", self.file(plan), "-o", path)
        self.assertEqual(doc["ready"], 1)
        self.assertIn("待补资料", path.read_text())
        self.assertIn("合成规则", path.read_text())
        self.factory.assert_not_called()

    def test_preview_without_login_and_apply_check_only(self):
        data = [entry(), entry("two", text="【问】第二条")]
        for cmd in ("preview", "check", "merge", "apply"):
            result = self.call(cmd, "--plan", self.file(data), "--platform", "拼多多")
            self.assertEqual(len(result["batches"]), 1)
            self.assertEqual(result["summary"]["writes"], 0)
        self.factory.assert_not_called()

    def test_preview_uses_actual_scene_and_replaces_only_selected(self):
        self.store.add_existing([{"id": 81, "content": "【问】答", "knowledge_type": 1}])
        data = self.file(self.store.scenes[31], "scene.json")
        result = self.call("merge", "--input", self.file([entry(replace_content_id=81)]), "--scene", data, "--platform", "pdd")
        batch = result["batches"][0]
        self.assertEqual(batch["endpoint"], "/kb/updateCondition")
        self.assertEqual(batch["body"]["biz_kb_qa_contents"][0]["id"], 81)
        self.factory.assert_not_called()

    def test_demo_only(self):
        self.save({"demo_only": True, "items": [entry()]}, code=1)
        self.factory.assert_not_called()

    def test_review_differences_are_advisory(self):
        source = self.file({"1": "示例"}, "rules.json")
        plan = {"source_sha256": "other", "items": [entry(source_ids=["row-2"], source_evidence=["不同"])]}
        doc = self.call("check", "--plan", self.file(plan), "--intake", source)
        self.assertGreaterEqual(len(doc["warnings"]), 2)
        self.factory.assert_not_called()

    def test_local_order_options(self):
        options = self.call("conditions", "--platform", "京东")["stages"]
        self.assertEqual([v["id"] for v in options[2]["states"]], [6])
        self.factory.assert_not_called()


class Retrieval(Case):
    def test_both_roles_and_customer_name(self):
        for role in ("admin", "center"):
            flags = ["--customer", "测试负责人"] if role == "admin" else []
            doc = self.call("retrieve", "--query", "测试", "--role", role, "--shop-id", 21, *flags)
            ctx, _, owner = self.factory.call_args.args
            self.assertEqual(ctx.role, role)
            self.assertEqual(owner, "测试负责人" if flags else None)
            self.assertEqual(doc["context"]["shop_id"], 21)
            self.assertEqual(self.store.selection[-1], 21)
            self.assertEqual(doc["summary"]["searches"], 2)

    def test_paginated_same_query_once_and_intent_order(self):
        intents = self.file([{"id": key, "utterances": ["测试", "测试"]} for key in ("a", "b")])
        doc = self.call("retrieve", "--intents", intents, "--page-size", 1)
        self.assertEqual([item["id"] for item in doc["items"]], ["a", "b"])
        self.assertEqual(len([p for p, _ in self.store.calls if p == "/kb/getData"]), 4)
        self.assertEqual(len(doc["items"][0]["searches"][0]["candidates"]), 3)
        self.assertTrue(doc["capabilities"]["runtime_ready"])

    def test_incomplete_pages_retain_partial_candidates(self):
        def hook(path, body):
            if body["page"] == 2:
                return {"code": 0, "data": {"list": None, "total": 3}}
        self.store.hook = hook
        doc = self.call("retrieve", "--query", "测试", "--page-size", 1, code=1)
        self.assertEqual(len(doc["items"][0]["searches"][0]["candidates"]), 1)
        self.assertEqual(doc["summary"]["errors"], 1)

    def test_condition_list_and_scene_read(self):
        self.store.add_existing([])
        for cmd in ("scene", "conditions"):
            doc = self.call(cmd, "--scene-id", 31)
            self.assertEqual(doc["conditions"][0]["id"], 99)
            self.assertEqual(len(doc["scenes"]), 1)

    def test_capabilities(self):
        self.assertTrue(self.call("capabilities")["capabilities"]["runtime_ready"])

    def test_invalid_intent_does_not_block_others(self):
        result = self.call("retrieve", "--intents", self.file([{}, None, "合成问法"]), code=1)
        self.assertEqual(result["summary"]["intents"], 1)
        self.assertEqual(result["summary"]["errors"], 2)

    def test_product_lookup_full_pages_exact_fallback(self):
        self.store.extra = [{"shop_id": 21, "id": 99, "c_id": "A10"}, {"shop_id": 21, "id": 100, "c_id": "A100"}]
        doc = self.call("products", "--product-id", "A1", "--product-id", "A10", "--page-size", 1)
        self.assertEqual(doc["product_bindings"], {"A1": 202, "A10": 99})
        self.assertEqual(len(self.store.calls), 4)

    def test_product_list(self):
        self.assertEqual(len(self.call("products", "--query", "B")["items"]), 1)

    def test_missing_and_ambiguous_product(self):
        self.store.products.append({"id": 200, "c_id": "A1", "shop_id": 21})
        doc = self.call("products", "--product-id", "A1,B2,C3", code=1)
        self.assertEqual(doc["product_bindings"], {"B2": 203})
        self.assertEqual(len(doc["errors"]), 2)

    def test_recall_search_does_not_force_scene_hit(self):
        doc = self.call("recall", "--query", "漏召回", "--scene-id", 31, "--scope", 1)
        self.assertFalse(doc["items"][0]["searches"][0]["recalled"])
        self.assertEqual(self.store.calls[0][1]["search_qa_ids"], [])

    def test_product_link_direction(self):
        for flags in (["--special-event", "product_link"], ["--query", PRODUCT_LINK_PLACEHOLDER, "--scene-id", 47]):
            doc = self.call("retrieve", *flags)
            search = doc["items"][0]["searches"][0]
            self.assertEqual(search["scene_id"], 47)
            self.assertEqual(len(search["candidates"]), 1)
            self.assertEqual(self.store.calls[-1][1]["regex_content"], "")

    def test_product_link_mismatch(self):
        self.call("retrieve", "--special-event", "product_link", "--scene-id", 31, code=1)
        self.assertFalse(self.store.writes())


class Saving(Case):
    def test_add_condition_batch_dedupe_and_verify(self):
        data = [entry(), entry("again"), entry("two", text="【另一问法】第二条")]
        result = self.save(data)
        self.assertEqual(result["summary"]["verified"], 3)
        self.assertEqual(len(self.store.writes()), 1)
        path, body = self.store.writes()[0]
        self.assertEqual(path, "/kb/addCondition")
        self.assertEqual(body["sub_order_type_list"], [4])
        self.assertEqual(len(body["biz_kb_qa_contents"]), 2)
        self.assertEqual(result["items"]["one"]["content_id"], result["items"]["again"]["content_id"])
        self.assertEqual(self.save(data)["summary"]["already_exists"], 3)
        self.assertEqual(len(self.store.writes()), 1)

    def test_append_preserves_agent_and_disabled(self):
        original = [{"id": 701, "content": "合成智能体", "knowledge_type": 3, "enabled": True},
                    {"id": 702, "content": "合成已停用", "knowledge_type": 1, "enabled": False}]
        condition = self.store.add_existing(deepcopy(original))
        self.save([entry()])
        path, body = self.store.writes()[0]
        self.assertEqual(path, "/kb/updateCondition")
        self.assertEqual(contents(condition)[:2], original)
        self.assertEqual(len(body["biz_kb_qa_contents"]), 1)
        self.assertTrue(body["append_only"])
        self.assertEqual(body["condition_id"], 99)

    def test_replace_and_append_preserve_other_fields_and_id(self):
        old = {"id": 77, "content": "【旧问】旧答", "images": ["合成图片"], "auto_send_types": [2], "knowledge_type": 1}
        self.store.add_existing([old])
        result = self.save([entry(replace_content_id=77), entry("plus", text=old["content"])])
        self.assertEqual(result["items"]["one"]["content_id"], 77)
        self.assertEqual(result["summary"]["writes"], 2)
        (_, edit), (_, add) = self.store.writes()
        self.assertTrue(edit["content_only"])
        self.assertTrue(add["append_only"])
        rows = edit["biz_kb_qa_contents"]
        self.assertEqual(rows[0]["content_id"], 77)
        self.assertEqual(rows[0]["images"], old["images"])
        self.assertEqual(rows[0]["auto_send_types"], [2])
        self.assertEqual(add["biz_kb_qa_contents"][0]["content"], old["content"])

    def test_old_content_field(self):
        condition = self.store.add_existing([{"id": 25, "content": "合成旧版"}])
        condition["biz_kb_qa_contents"] = condition.pop("biz_kb_qa_content_v2s")
        self.save([entry()])
        self.assertEqual(contents(condition)[0]["id"], 25)

    def test_preview_distinguishes_result_from_edits_and_appends(self):
        self.store.add_existing([{"id": 81, "content": "【旧问】旧答"}, {"id": 82, "content": "其他知识"}])
        scene = self.file(self.store.scenes[31], "scene.json")
        data = [entry(replace_content_id=81), entry("plus", text="【新问】新答"), entry("copy", text="【新问】新答")]
        batch = self.call("merge", "--plan", self.file(data), "--scene", scene, "--platform", "pdd")["batches"][0]
        self.assertEqual(len(batch["body"]["biz_kb_qa_contents"]), 3)
        edit, addition = batch["requests"]
        self.assertEqual(edit["item_ids"], ["one"])
        self.assertEqual(edit["body"]["biz_kb_qa_contents"][0]["content_id"], 81)
        self.assertTrue(addition["body"]["append_only"])
        self.assertEqual(addition["item_ids"], ["plus", "copy"])
        self.assertEqual(len(addition["body"]["biz_kb_qa_contents"]), 1)
        self.factory.assert_not_called()

    def test_partial_edit_failure_does_not_block_independent_changes(self):
        def reject_first(path, body):
            if body.get("content_only") and body["biz_kb_qa_contents"][0]["content_id"] == 77:
                return {"status_code": 400}
        self.store.hook = reject_first
        condition = self.store.add_existing([{"id": 77, "content": "第一条"}, {"id": 78, "content": "第二条"}])
        data = [entry(replace_content_id=77), entry("two", text="【第二问】答复", replace_content_id=78),
                entry("append", text="【追加】答复")]
        result = self.save(data, code=1)
        self.assertEqual(result["summary"]["writes"], 3)
        self.assertEqual(result["items"]["one"]["status"], "failed")
        self.assertEqual(result["items"]["two"]["status"], "verified")
        self.assertEqual(result["items"]["append"]["status"], "verified")
        self.assertEqual([r["content"] for r in contents(condition)], ["第一条", "【第二问】答复", "【追加】答复"])

    def test_uncertain_edit_reports_only_its_own_response(self):
        def lost_response(path, body):
            if body.get("content_only"):
                raise Uncertain("合成中断")
        self.store.hook = lost_response
        self.store.add_existing([{"id": 77, "content": "原文"}])
        data = [entry(replace_content_id=77), entry("append", text="【追加】答复")]
        result = self.save(data, "--read-delays", "0", code=1)
        self.assertEqual(result["items"]["one"]["status"], "uncertain")
        self.assertEqual(result["items"]["one"]["response_issue"], "合成中断")
        self.assertEqual(result["items"]["append"]["status"], "verified")
        self.assertNotIn("response_issue", result["items"]["append"])

    def test_no_agent_replacement_or_missing_target(self):
        self.store.add_existing([{"id": 77, "knowledge_type": 3, "content": "合成智能体"}])
        self.save([entry(replace_content_id=77)], code=1)
        self.save([entry(replace_content_id=78)], code=1)
        self.assertFalse(self.store.writes())

    def test_replacement_conflict(self):
        self.store.add_existing([{"id": 77, "knowledge_type": 1, "content": "原句"}])
        self.save([entry(replace_content_id=77), entry("two", replace_content_id=77)], code=1)
        self.assertFalse(self.store.writes())

    def test_multiple_equivalent_conditions_choose_by_id(self):
        self.store.add_existing([])
        self.store.add_existing([], cid=100)
        self.save([entry()], code=1)
        self.assertFalse(self.store.writes())
        result = self.save([entry(condition_id=100)])
        self.assertEqual(result["items"]["one"]["condition_id"], 100)

    def test_same_scene_distinct_groups(self):
        data = [entry(), entry("two", conditions={"order_stages": ["售前"], "order_sub_states": ["未下单"]})]
        self.save(data)
        self.assertEqual(len(self.store.writes()), 2)
        self.assertEqual(self.store.writes()[1][1]["sub_order_type_list"], [15])

    def test_distinct_scenes_really_concurrent(self):
        self.store.barrier = Barrier(2)
        self.save([entry(), entry("two", 32)], "--concurrency", 2)
        self.assertEqual(len(self.store.writes()), 2)

    def test_failure_does_not_stop_other_scene(self):
        self.store.failure = 31
        result = self.save([entry(), entry("two", 32)], "--concurrency", 1, code=1)
        self.assertIn("420106", result["items"]["one"]["error"])
        self.assertEqual(result["items"]["two"]["status"], "verified")

    def test_invalid_row_does_not_prevent_other_save(self):
        bad = entry("bad", text="【合成】另有【标题】")
        result = self.save([bad, entry()], code=1)
        self.assertEqual(result["errors"][0]["id"], "bad")
        self.assertEqual(result["items"]["one"]["status"], "verified")

    def test_lost_response_no_replay(self):
        self.store.partial["lost_response"] = True
        result = self.save([entry()])
        self.assertEqual(len(self.store.writes()), 1)
        self.assertIn("response_issue", result["items"]["one"])

    def test_readback_eventually_visible(self):
        self.store.delay = 2
        result = self.save([entry()], "--read-delays", "0,0")
        self.assertEqual(len(self.store.writes()), 1)
        self.assertEqual(result["summary"]["verified"], 1)

    def test_uncertain_journal_reconcile_read_only(self):
        journal = self.home / "执行.json"
        self.store.delay = 1
        result = self.save([entry()], "--journal", journal, "--read-delays", "", code=1)
        self.assertEqual(result["summary"]["uncertain"], 1)
        resumed = self.save([entry()], "--journal", journal)
        self.assertEqual(resumed["summary"]["verified"], 1)
        self.assertEqual(len(self.store.writes()), 1)

    def test_resume_success_and_verify_standalone(self):
        journal = self.home / "执行.json"
        result = self.save([entry()], "--journal", journal)
        before = journal.read_bytes()
        verified = self.call("verify", "--journal", journal)
        self.assertEqual(verified["summary"]["verified"], 1)
        self.assertEqual(journal.read_bytes(), before)
        self.assertEqual(self.save([entry()], "--journal", journal)["summary"]["writes"], 0)
        row = result["items"]["one"]
        self.call("verify", "--scene-id", 31, "--condition-id", row["condition_id"], "--content-id", row["content_id"])
        self.call("verify", "--scene-id", 31, "--content", "不一致", code=1)
        self.assertEqual(len(self.store.writes()), 1)

    def test_verify_missing_never_mutates(self):
        self.call("verify", "--plan", self.file([entry()]), code=1)
        self.assertFalse(self.store.writes())

    def test_missed_recall_and_resume(self):
        journal = self.home / "miss.json"
        data = [entry(utterances=["测试问法", "漏召回"])]
        result = self.save(data, "--journal", journal, code=1)
        self.assertEqual(result["summary"]["saved_but_not_recalled"], 1)
        self.assertFalse(result["items"]["one"]["recall"][1]["recalled"])
        self.save(data, "--journal", journal, code=1)
        self.assertEqual(len(self.store.writes()), 1)

    def test_todo_metadata_and_plan_readback(self):
        for key in ("wrong_todo", "wrong_plan"):
            with self.subTest(key=key):
                self.store.partial = {key: True}
                self.store.scenes[31]["biz_kb_qa_conditions"] = []
                result = self.save([entry(text="【问】{待办}请稍等")], "--read-delays", "", code=1)
                self.assertEqual(result["summary"]["uncertain"], 1)

    def test_readback_detects_loss_of_other_knowledge(self):
        self.store.partial["drop_old"] = True
        self.store.add_existing([{"id": 25, "content": "合成原句", "knowledge_type": 1}])
        result = self.save([entry()], "--read-delays", "", code=1)
        self.assertIn("25", result["items"]["one"]["error"])

    def test_cannot_match_by_text_only(self):
        self.store.partial["wrong_type"] = True
        self.save([entry()], "--read-delays", "", code=1)

    def test_custom_creation_single_or_combined_and_resume(self):
        journal = self.home / "新场景.json"
        data = [{"id": k, "action": "create_custom", "question": "自建合成", "knowledge": f"【问】{k}"} for k in ("a", "b")]
        result = self.save(data, "--journal", journal)
        self.assertEqual(result["items"]["a"]["scene_id"], result["items"]["b"]["scene_id"])
        self.assertEqual([p for p, _ in self.store.writes()], ["/kb/addKeywordKBQa", "/kb/addCondition"])
        self.save(data, "--journal", journal)
        self.call("verify", "--journal", journal)
        self.assertEqual(len(self.store.writes()), 2)

    def test_created_scene_retained_on_failure_then_resume(self):
        journal = self.home / "新场景.json"
        self.store.failure = 301
        data = [{"action": "create_custom", "question": "自建合成", "knowledge": "【问】答"}]
        result = self.save(data, "--journal", journal, code=1)
        self.assertEqual(result["items"]["1"]["scene_id"], 301)
        self.store.failure = None
        self.save(data, "--journal", journal)
        self.assertEqual([p for p, _ in self.store.writes()].count("/kb/addKeywordKBQa"), 1)

    def test_direct_custom_create(self):
        result = self.call("create", "--question", "自建合成", "--params", '{"title":"合成标题"}')
        self.assertEqual(result["items"][0]["status"], "verified")
        self.assertEqual(self.store.writes()[0][1]["title"], "合成标题")

    def test_link_event_737_product_scope_keeps_prior_condition(self):
        scene = self.store.scenes.pop(47)
        scene["id"] = 737
        self.store.scenes[737] = scene
        prior = self.store.add_existing([{"id": 120, "content": "已有知识", "knowledge_type": 1}], sid=737)
        expected = deepcopy(prior)
        doc = Path(__file__).resolve().parents[1] / "docs" / "intake.md"
        example = doc.read_text(encoding="utf-8").split("### 商品链接绑定方案示例", 1)[1]
        plan = json.loads(example.split("```json", 1)[1].split("```", 1)[0])
        result = self.save(plan)
        self.assertEqual(result["summary"]["writes"], 1)
        self.assertEqual(result["items"]["link"]["binding_check"]["relation_ids"], [202])
        self.assertEqual(self.store.writes()[0][0], "/kb/addCondition")
        self.assertEqual(len(scene["biz_kb_qa_conditions"]), 2)
        self.assertEqual(prior, expected)
        verified = self.call("verify", "--plan", self.file(plan))
        self.assertEqual(verified["summary"]["writes"], 0)
        self.assertEqual(verified["summary"]["routing_checks"], 1)
        self.assertEqual(verified["summary"]["recall_checks"], 0)
        self.assertEqual(verified["items"]["link"]["routing_check"]["placeholder"], PRODUCT_LINK_PLACEHOLDER)

    def test_link_event_no_natural_recall_and_flexible_id(self):
        result = self.save([{"id": "link", "knowledge": PRODUCT_LINK_PLACEHOLDER + "欢迎咨询"}])
        link = result["items"]["link"]
        self.assertTrue(link["routing_check"]["verified"])
        self.assertEqual(link["scene_id"], 47)
        self.assertEqual(link["recall"], [])
        self.assertTrue(all(not params.get("regex_content") for _, params in self.store.calls))

    def test_mismatched_special_scene_or_custom(self):
        data = [{"id": "link", "scene_id": 31, "knowledge": PRODUCT_LINK_PLACEHOLDER + "测试"}]
        self.save(data, code=1)
        data[0]["action"] = "create_custom"
        self.save(data, code=1)
        self.assertFalse(self.store.writes())

    def test_bind_source_items_old_apply_and_journal(self):
        source = self.file([["测试", "合成依据", "", "A1、B2"]], "source.json")
        intent = self.file([{"id": "one", "utterances": ["合成"], "source_ids": ["row-2"]}], "intents.json")
        retrieved = self.call("retrieve", "--intake", source, "--intents", intent)
        self.assertEqual(retrieved["product_bindings"], {"A1": 202, "B2": 203})
        path = self.file(retrieved, "retrieval.json")
        plan = {"items": [entry(source_ids=["row-2"], conditions={"order_stages": ["发货前"], "product_ids": ["A1"]})],
                "customer_id": 42, "shop": retrieved["shop"], "retrieval_sha256": digest(retrieved)}
        doc = self.call("apply", "--apply", "--role", "admin", "--plan", self.file(plan), "--retrieval", path)
        self.assertEqual(self.factory.call_args.args[1], 42)
        self.assertEqual(doc["items"]["one"]["binding_check"]["product_bindings"], {"A1": 202})
        self.assertEqual(self.store.writes()[0][1]["relation_ids"], [202])

    def test_missing_product_other_item_continues(self):
        doc = self.save([entry(product_ids=["missing"]), entry("other", 32)], code=1)
        self.assertIn("missing", doc["items"]["one"]["error"])
        self.assertEqual([body["kb_qa_id"] for _, body in self.store.writes()], [32])

    def test_changed_product_mapping(self):
        self.save([entry(product_ids=["A1"], product_bindings={"A1": 909})], code=1)
        self.assertFalse(self.store.writes())

    def test_readback_product_drift(self):
        self.store.partial["wrong_products"] = True
        doc = self.save([entry(product_ids=["A1"])], "--read-delays", "", code=1)
        self.assertEqual(doc["summary"]["uncertain"], 1)

    def test_different_target(self):
        for wrong in ({"customer_id": 43}, {"shop": {"shop_id": 20}}, {"base_url": "https://another.invalid"}):
            with self.subTest(wrong=wrong):
                self.save({**wrong, "items": [entry()]}, code=1)
        self.assertFalse(self.store.writes())

    def test_stale_scene(self):
        result = self.call("retrieve", "--scene-id", 31)
        self.store.add_existing([])
        self.save([entry()], "--retrieval", self.file(result, "old.json"), code=1)
        self.assertFalse(self.store.writes())

    def test_changed_custom_candidate(self):
        result = self.call("retrieve", "--query", "自建合成")
        self.store.custom.add(93)
        self.store.scenes[93] = {"id": 93, "question": "自建合成"}
        data = [{"action": "create_custom", "knowledge": "【问】答"}]
        self.save(data, "--retrieval", self.file(result, "old.json"), code=1)
        self.assertFalse(self.store.writes())

    def test_reuse_saved_preview(self):
        path = self.home / "preview.json"
        self.call("preview", "--plan", self.file([entry()]), "--out", path)
        self.call("save", "--input", path)
        self.assertEqual(len(self.store.writes()), 1)


class Continuity(Case):
    def test_documented_intake_to_preview_to_verification(self):
        import re
        doc = Path(__file__).resolve().parents[1] / "docs" / "intake.md"
        rules, intents, plan = [json.loads(block) for block in re.findall(
            r"```json\n(.*?)\n```", doc.read_text(encoding="utf-8"), re.S)][:3]
        form = self.home / "本次规则.xlsx"
        source = self.home / "来源.json"
        retrieval = self.home / "检索.json"
        preview = self.home / "预览.json"
        journal = self.home / "执行.json"
        self.call("template", "--rows", self.file(rules, "rules.json"), "--out", form)
        self.call("read", "--input", form, "--out", source)
        self.call("retrieve", "--shop-id", 21, "--intake", source, "--intents", self.file(intents, "意图.json"),
                  "--out", retrieval)
        self.call("preview", "--plan", self.file(plan), "--intake", source, "--retrieval", retrieval,
                  "--markdown", self.home / "预览.md", "--out", preview)
        result = self.call("save", "--shop-id", 21, "--plan", preview, "--journal", journal)
        self.assertNotIn("引用没有", str(result["warnings"]))
        self.assertEqual(result["summary"]["skipped"], 1)
        checked = self.call("verify", "--journal", journal)
        self.assertEqual(checked["summary"]["recall_checks"], 2)
        self.assertEqual(checked["items"]["sample"]["binding_check"]["relation_ids"], [202])

    def test_same_question_resumed_without_journal(self):
        plan = [{"action": "create_custom", "question": "自建测试", "knowledge": "【合成问】合成答"}]
        self.save(plan)
        self.assertEqual(self.save(plan)["summary"]["already_exists"], 1)
        self.assertEqual(len(self.store.writes()), 2)

    def test_new_scene_bad_condition_no_empty_scene(self):
        plan = [{"action": "create_custom", "question": "自建测试", "knowledge": "【合成问】合成答",
                 "conditions": {"order_stages": ["不存在的阶段"]}}]
        self.save(plan, code=1)
        self.assertFalse(self.store.writes())

    def test_preserve_input_reference_and_infer_goods(self):
        source = self.file([{"question": "测试", "id": "custom-row", "answer": "合成", "product_ids": ["A1"]}], "raw.json")
        plan = [entry(source_ids=["custom-row"])]
        self.save(plan, "--intake", source)
        self.assertEqual(self.store.writes()[0][1]["relation_ids"], [202])

    def test_broken_template_cell_does_not_lose_independent_rows(self):
        dest = self.home / "partial.xlsx"
        self.call("template", "--rows", self.file([["问题", "错误\x01"], ["问题二", "正常"]]), "-o", dest, code=1)
        read = self.call("read", "--input", dest)
        self.assertEqual(read["items"][0]["business_logic"], "正常")

    def test_different_explicit_options_on_replacement(self):
        c = self.store.add_existing([{"id": 103, "content": "【问】合成", "knowledge_type": 1, "auto_send_types": [1]}])
        self.save([entry(text={"content": "【问】合成", "auto_send_types": [3]}, replace_content_id=103)])
        self.assertEqual(contents(c)[0]["auto_send_types"], [3])

    def test_agent_conflict_does_not_block_append(self):
        self.store.add_existing([{"id": 103, "content": "合成智能体", "knowledge_type": 3}])
        result = self.save([entry(replace_content_id=103), entry("append")], code=1)
        self.assertEqual(result["items"]["append"]["status"], "verified")
        self.assertEqual(len(self.store.writes()), 1)

    def test_unknown_raw_condition_fields_survive_round_trip(self):
        doc = self.save([entry(conditions={"fields": {"synthetic_option": 123}})])
        self.assertEqual(self.store.writes()[0][1]["synthetic_option"], 123)
        self.assertEqual(doc["summary"]["verified"], 1)

    def test_coalesces_explicit_and_implicit_condition(self):
        self.store.add_existing([])
        self.save([entry(condition_id=99), entry("two", text="【测试二】答复二")])
        self.assertEqual(len(self.store.writes()), 1)
        self.assertEqual(len(self.store.writes()[0][1]["biz_kb_qa_contents"]), 2)

    def test_resume_does_not_lose_previously_verified_product(self):
        journal = self.home / "saved.json"
        data = [entry(product_ids=["A1"])]
        self.save(data, "--journal", journal)
        self.store.products = []
        doc = self.save(data, "--journal", journal)
        self.assertEqual(doc["items"]["one"]["status"], "verified")
        self.assertEqual(doc["summary"]["writes"], 0)

    def test_journal_prevents_switching_owners(self):
        journal = self.home / "saved.json"
        self.save([entry()], "--journal", journal)
        self.store.shop_owner_id = 55
        doc = self.call("verify", "--journal", journal, code=1)
        self.assertIn("主账号", doc["error"])

    def test_missed_recall_distinct_from_search_failure(self):
        def fail_search(path, body):
            if body.get("regex_content"):
                raise ExportError("合成读取失败")
        self.store.hook = fail_search
        result = self.save([entry()], code=1)
        self.assertEqual(result["items"]["one"]["status"], "recall_uncertain")
        self.assertEqual(len(self.store.writes()), 1)

    def test_unexpected_platform_event_title(self):
        self.store.scenes[47]["title"] = "测试平台特殊标题"
        input_row = {"id": "link", "event_title": "测试平台特殊标题", "knowledge": PRODUCT_LINK_PLACEHOLDER + "测试"}
        doc = self.save([input_row])
        self.assertEqual(doc["summary"]["routing_checks"], 1)
        self.assertEqual(doc["summary"]["recall_checks"], 0)

    def test_different_existing_plan_with_same_journal(self):
        path = self.home / "saved.json"
        self.save([entry()], "--journal", path)
        self.save([entry("different")], "--journal", path, code=1)
        self.assertEqual(len(self.store.writes()), 1)

    def test_unknown_status_code_is_not_success(self):
        def hook(path, body):
            if path in WRITES:
                return {}
        self.store.hook = hook
        doc = self.save([entry()], "--read-delays", "0", code=1)
        self.assertEqual(doc["items"]["one"]["status"], "uncertain")
        self.assertEqual(len(self.store.writes()), 1)

    def test_legacy_apply_check_uses_no_context(self):
        with patch("fuke.state.Context", side_effect=AssertionError("离线操作没有登录依赖")):
            self.call("apply", "--plan", self.file([entry()]))
            self.call("save", "--dry-run", "--plan", self.file([entry()]))

    def test_latest_journal_snapshot_after_write_then_reuse(self):
        from fuke.addons._intake.conditions import scene_fingerprint
        self.store.add_existing([{"id": 70, "content": "【测试问法】测试答复", "knowledge_type": 1,
                                  "enabled": True}], order_stages=["售前"])
        plan = [entry(), entry("already", conditions={"order_stages": ["售前"]})]
        result = self.save(plan)
        self.assertEqual(result["scene_snapshots"]["1:31"], scene_fingerprint(self.store.scenes[31]))
        self.assertEqual(result["summary"]["writes"], 1)

    def test_raw_snapshot_change_reported_even_without_intent_file(self):
        old = self.file(self.store.scenes[31], "scene.json")
        self.store.add_existing([])
        self.save([entry()], "--scene", old, code=1)
        self.assertFalse(self.store.writes())
