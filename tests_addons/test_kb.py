"""Public CLI integration with a synthetic two-shop catalogue and on-disk snapshots."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import OpenerDirector

from fuke.addons import kb
from fuke.addons._kb_content import agent_identity, base_condition, transform
from fuke.knowledge.fuke_client import FukeClient

SAMPLE = Path(__file__).resolve().parents[1] / "docs" / "examples" / "snapshot.json"


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.data = json.loads(SAMPLE.read_text("utf-8"))
        self.shops = {101: {1: self.data["scenes"], 3: self.data["custom_scenes"]},
                      202: {1: [{"id": 1, "title": "商品材质", "biz_kb_qa_conditions": []}], 3: []}}
        self.writes, self.reads = [], []
        self.replay = "ok"
        self.client = FukeClient("https://demo.example.invalid/csrc/api/v1")
        self.client._token = "synthetic-test"
        self.client.customer_id = self.client.shop_owner_id = 7
        for mock in (patch.object(kb, "shop_client", return_value=self.client),
                     patch.object(OpenerDirector, "open", side_effect=self.respond)):
            mock.start()
            self.addCleanup(mock.stop)

    def call(self, *args, status=0):
        output = io.StringIO()
        with redirect_stdout(output):
            got = kb.main([str(arg) for arg in (*args, "--json", "--home", self.root,
                                               "--base-url", "https://demo.example.invalid/csrc/api/v1")])
        self.assertEqual(got, status, output.getvalue())
        self.assertNotIn("synthetic-test", output.getvalue())
        return json.loads(output.getvalue())

    def respond(self, req, **kwargs):
        self.assertEqual(req.get_header("X-token"), "synthetic-test")
        self.assertEqual(urlsplit(req.full_url).hostname, "demo.example.invalid")
        path = urlsplit(req.full_url).path.split("/v1/")[-1]
        body = json.loads(req.data) if req.data else {}
        if path == "shop/listByUidAndType/7":
            data = [{"id": s, "name": f"样例店{s}", "platform": "pdd"} for s in self.shops]
        elif path == "kb/getData":
            self.reads.append(body)
            scope = body["industry_system_type"]
            selected = body["search_qa_ids"]
            scenes = [s for s in self.shops[body["shop_id"]][scope] if not selected or s["id"] in selected]
            data = {"list": scenes, "total": len(scenes), "is_v2": scope == 1}
        elif path == "kb/getConditionById":
            data = self.detail
        else:
            self.writes.append((path, body))
            data = self.mutate(path, body) if self.replay != "discard" else {}
            if self.replay == "timeout":
                raise TimeoutError("Interrupted after service committed")
        return io.BytesIO(json.dumps({"status_code": 200, "data": data}).encode())

    def mutate(self, path, body):
        if path == "kb/addKeywordKBQa":
            self.shops[body["shop_id"]][3].append({**body, "id": 25, "biz_kb_qa_conditions": []})
            return 25
        if path == "kb/updateKeywordKBQa":
            self.data["custom_scenes"][0].update(body)
            return {}
        if path == "kb/deleteKeywordKBQa":
            self.shops[body["shop_id"]][3][:] = [s for s in self.shops[body["shop_id"]][3]
                                               if s["id"] != body["kb_qa_id"]]
            return {}
        if path == "kb/toggleConditionContentEnabled":
            for scene in self.shops[body["shop_id"]][body["industry_system_type"]]:
                for cond in scene["biz_kb_qa_conditions"]:
                    if cond["id"] != body["condition_id"]:
                        continue
                    for row in cond.get("biz_kb_qa_content_v2s") or cond["biz_kb_qa_contents"]:
                        if row["id"] == body["content_id"]:
                            row["enabled"] = bool(body["enabled"])
                            return {"enabled": row["enabled"]}
            self.fail("unmatched toggle")
        if path == "kb/syncKbQa":
            if not body["dry_run"]:
                cond = deepcopy(self.data["scenes"][0]["biz_kb_qa_conditions"][0])
                cond["shop_id"], cond["id"] = 202, 220
                for row in cond["biz_kb_qa_content_v2s"]:
                    row["id"] += 300
                self.shops[202][1][0]["biz_kb_qa_conditions"] = [cond]
            return {"ok": True, "token": "synthetic-test"}
        if path in ("kb/updateCondition", "kb/addCondition"):
            for bucket in self.shops[body.get("shop_id", 101)].values():
                for scene in bucket:
                    if path == "kb/addCondition" and body["kb_qa_id"] == scene["id"]:
                        row = {**body["biz_kb_qa_contents"][0], "id": 500, "enabled": True}
                        condition = {**body, "id": 70, "biz_kb_qa_contents": [row]}
                        scene["biz_kb_qa_conditions"].append(condition)
                        return 70
                    for cond in scene["biz_kb_qa_conditions"]:
                        if path == "kb/updateCondition" and cond["id"] == body["condition_id"]:
                            key = "biz_kb_qa_content_v2s" if cond.get("biz_kb_qa_content_v2s") else "biz_kb_qa_contents"
                            if body.get("append_only"):
                                cond[key].append({**body["biz_kb_qa_contents"][0], "id": 501})
                            else:
                                changed, = body["biz_kb_qa_contents"]
                                one, = [r for r in cond[key] if r["id"] == changed["content_id"]]
                                one.update(changed)
                            return {}
        self.fail(f"unexpected {path}")

    def test_snapshot_read_both_versions_and_agent_filter(self):
        output = self.call("list", "--snapshot", SAMPLE, "--knowledge", "agent")
        self.assertEqual([r["content_id"] for r in output["results"]], [112, 212])
        self.assertFalse(self.reads or self.writes)

    def test_review_keeps_conditions_separate_and_never_writes(self):
        for repo, scope in (("qa", 1), ("custom", 3)):
            scene, = self.shops[101][scope]
            original = scene["biz_kb_qa_conditions"][0]
            key = "biz_kb_qa_content_v2s" if scope == 1 else "biz_kb_qa_contents"
            prototype = original[key][0]
            other = deepcopy(original)
            other["id"] = 78
            other[key] = [dict(prototype, id=12, content="【包装】桶装")]
            scene["biz_kb_qa_conditions"].append(other)
            original[key] = [dict(prototype, id=7, content="【包装】纸盒"),
                             dict(prototype, id=8, content="【包装】纸盒"),
                             dict(prototype, id=9, content="【包装】纸箱"),
                             dict(prototype, id=10, content="【包装】旧版", enabled=False),
                             dict(prototype, id=11, content="【其他】")]
            out = self.call("review", "--shop-id", 101, "--repository", repo)
            self.assertEqual({x["issue"]: x["content_ids"] for x in out["results"]},
                             {"multiple_answers":[7, 8, 9], "duplicate":[7, 8], "empty_text":[11]})
            self.assertTrue(all(x["repository"] == repo for x in out["results"]))
            self.assertEqual(self.call("review", "--shop-id", 101, "--repository", repo,
                                       "--content-id", 9)["results"][0]["content_ids"], [7, 8, 9])
        self.assertFalse(self.writes)

    def test_snapshot_review_no_login(self):
        out = self.call("review", "--snapshot", SAMPLE)
        self.assertEqual(out["results"], [])
        self.assertEqual(out["operations"], [])
        self.assertFalse(self.reads or self.writes)

    def test_save_plan_then_apply_preserves_unselected_item(self):
        plan = self.root/"计划.json"
        result = self.call("toggle", "--snapshot", SAMPLE, "--content-id", 111, "--enabled", "off", "-o", plan)
        self.assertEqual(result["summary"], {"planned": 1})
        self.assertFalse(self.reads or self.writes)
        old = deepcopy(self.data["scenes"][0]["biz_kb_qa_conditions"][0]["biz_kb_qa_content_v2s"][1])
        result = self.call("apply", "--plan", plan)
        self.assertEqual(result["summary"], {"verified": 1})
        path, body = self.writes[0]
        self.assertEqual(path, "kb/toggleConditionContentEnabled")
        self.assertEqual(body["enabled"], 0)
        self.assertEqual(body["content_id"], 111)
        self.assertEqual(self.data["scenes"][0]["biz_kb_qa_conditions"][0]["biz_kb_qa_content_v2s"][1], old)
        self.assertEqual(self.call("apply", "--input", plan)["summary"], {"unchanged": 1})
        self.assertEqual(len(self.writes), 1)

    def test_live_preview_has_no_write(self):
        op = self.call("edit", "--shop-id", 101, "--query", "封面", "--find", "牛皮纸",
                       "--replace-with", "纸板", "--preview")
        self.assertIn("纸板", op["results"][0]["changes"][0]["after"]["web_content"])
        self.assertTrue(self.reads)
        self.assertFalse(self.writes)

    def test_same_condition_append_and_repeat(self):
        args = ("add", "--shop-id", 101, "--scene-id", 1, "--condition-id", 11, "--content", "【颜色】棕色。")
        self.assertEqual(self.call(*args)["summary"], {"verified": 1})
        self.assertTrue(self.writes[0][1]["append_only"])
        self.assertNotIn("id", self.writes[0][1]["biz_kb_qa_contents"][0])
        self.assertEqual(self.call(*args)["summary"], {"unchanged": 1})
        self.assertEqual(len(self.writes), 1)

    def test_add_condition_custom_matching_and_repeat(self):
        args = ("add", "--shop-id", 101, "--question", "支持邮寄吗", "--title", "配送",
                "--content", "【配送】可以。", "--condition", json.dumps({"relation_ids": [77],
                                                               "merchant_relation_type": 1}))
        self.assertEqual(self.call(*args)["summary"], {"verified": 1})
        self.assertEqual([p for p, _ in self.writes], ["kb/addKeywordKBQa", "kb/addCondition"])
        self.assertEqual(self.writes[0][1]["reg_ex"], "^(?=.*配送).*$")
        self.assertEqual(self.writes[1][1]["kb_qa_id"], 25)
        self.assertEqual(self.call(*args)["summary"], {"unchanged": 1})

    def test_grouped_keywords_compile_automatically_and_accept_override(self):
        args = ("keywords", "--shop-id", 101, "--scene-id", 2, "--title", "尺寸+定制;A.2")
        self.assertEqual(self.call(*args)["summary"], {"verified": 1})
        self.assertEqual(self.writes[0][1]["reg_ex"], r"^(?=.*尺寸)(?=.*定制).*$|^(?=.*A\.2).*$")
        self.assertEqual(self.call(*args, "--reg-ex", "custom")["summary"], {"verified": 1})
        self.assertEqual(self.writes[-1][1]["reg_ex"], "custom")

    def test_rejected_keywords_explain_validation_issue(self):
        reply = {"status_code": 400, "message": "标题过长 synthetic-test"}
        with patch("fuke.addons._kb_engine.post", return_value=reply):
            result = self.call("keywords", "--shop-id", 101, "--scene-id", 2, "--title", "演示", status=2)
        self.assertIn("标题过长", result["results"][0]["write_error"])

    def test_custom_question_patch_keeps_keywords(self):
        old_title = self.data["custom_scenes"][0]["title"]
        result = self.call("keywords", "--shop-id", 101, "--scene-id", 2, "--question", "支持定制吗")
        self.assertEqual(result["summary"], {"verified": 1})
        self.assertEqual(self.writes[0][1]["title"], old_title)
        self.assertEqual(self.writes[0][1]["kb_qa_id"], 2)

    def test_bind_agent_preserves_heading_and_escapes_html(self):
        result = self.call("bind-agent", "--shop-id", 101, "--content-id", 211,
                           "--agent-id", "opaque-a", "--agent-name", '推荐&"选品"')
        after = result["results"][0]["changes"][0]["after"]
        self.assertEqual(result["summary"], {"verified": 1})
        self.assertTrue(after["content"].startswith("【印字位置】{自定义Agent}@"))
        self.assertEqual(agent_identity(after), "opaque-a")
        self.assertIn("&amp;&quot;", after["web_content"])

    def test_agent_add_has_required_editor_body(self):
        plan = self.call("add", "--snapshot", SAMPLE, "--scene-id", 1, "--condition-id", 11,
                         "--content", "【怎么选】", "--agent-id", "test-agent", "--agent-name", "导购")
        item = plan["results"][0]["body"]["biz_kb_qa_contents"][0]
        self.assertEqual(item["content_mode"], 1)
        self.assertEqual(item["auto_send_types"], [1, 2, 3])
        self.assertEqual(agent_identity(item), "test-agent")

    def test_cleanup_duplicate_plan_remains_replayable(self):
        rows = self.data["custom_scenes"][0]["biz_kb_qa_conditions"][0]["biz_kb_qa_contents"]
        rows.append({**rows[0], "id": 213, "content": rows[0]["content"]+"   \r\n\n\n"})
        path = self.root/"清洗.json"
        self.call("clean", "--shop-id", 101, "--disable-duplicates", "--preview", "-o", path)
        result = self.call("apply", "--input", path)
        self.assertEqual(result["summary"], {"verified": 2})
        self.assertEqual(len(self.writes[0][1]["biz_kb_qa_contents"]), 1)
        changed = self.data["custom_scenes"][0]["biz_kb_qa_conditions"][0]["biz_kb_qa_contents"]
        self.assertFalse(changed[2]["enabled"])
        self.assertEqual(changed[0]["content"], changed[2]["content"])

    def test_incomplete_batch_retains_success(self):
        plan = self.root/"actions.json"
        plan.write_text(json.dumps([{"action":"bad-name"},
                                    {"action":"toggle", "shop_id":101, "content_id":[211, 888], "enabled":False},
                                    {"action":"toggle", "shop_id":404, "enabled":True}]), encoding="utf-8")
        reply = self.call("apply", "--input", plan, status=1)
        self.assertEqual(reply["summary"], {"error": 3, "verified": 1})
        self.assertEqual(len(self.writes), 1)

    def test_no_retry_after_lost_response(self):
        self.replay = "timeout"
        result = self.call("edit", "--shop-id", 101, "--content-id", 211, "--content", "【位置】新版")
        self.assertEqual(result["summary"], {"verified": 1})
        self.assertIn("write_error", result["results"][0])
        self.assertEqual(len(self.writes), 1)

    def test_success_reply_without_write_is_unverified(self):
        self.replay = "discard"
        result = self.call("toggle", "--shop-id", 101, "--content-id", 111, "--enabled", "false", status=2)
        self.assertEqual(result["summary"], {"unverified": 1})

    def test_sync_multiple_shops_readback_and_rejected_target(self):
        result = self.call("sync", "--shop-id", 101, "--target-shop-id", 202, "--target-shop-id", 404,
                           "--content-id", 111, "--confirm-missing-condition", status=1)
        self.assertEqual(result["summary"], {"verified": 1, "error": 1})
        self.assertEqual(len(self.writes), 1)
        self.assertFalse(self.writes[0][1]["dry_run"])
        self.assertTrue(self.writes[0][1]["confirm_missing_condition"])
        self.assertEqual(result["results"][0]["verified"]["content_id"], 411)

    def test_sync_service_preview_sent_but_not_executed(self):
        result = self.call("sync", "--shop-id", 101, "--target-shop-id", 202, "--service-preview",
                           "--content-id", 111)
        self.assertEqual(result["summary"], {"service_preview": 1})
        self.assertTrue(self.writes[0][1]["dry_run"])
        self.assertFalse(self.shops[202][1][0]["biz_kb_qa_conditions"])

    def test_native_sync_missing_condition_reports_destination_and_action(self):
        args = ("sync", "--shop-id", 101, "--target-shop-id", 202, "--content-id", 111)
        self.mutate = lambda path, body: {"results": [{"shop_id": 202, "status": "skipped",
            "reason_code": "missing_condition_confirmation_required", "message": "目标缺少条件"}]}
        preview = self.call(*args, "--service-preview")["results"][0]
        self.assertEqual(preview["status"], "service_preview")
        self.assertIn("--confirm-missing-condition", preview["message"])
        failure = self.call(*args, status=2)["results"][0]
        self.assertEqual(failure["service_status"], "skipped")
        self.assertIn("目标缺少条件", failure["message"])
        self.assertFalse(self.shops[202][1][0]["biz_kb_qa_conditions"])

    def test_replacing_visible_html_preserves_attributes(self):
        row = {"content":"包装&纸", "web_content":'<span data-kind="包装">包装&amp;纸</span>'}
        result = transform(row, {"action": "edit", "find":"包装", "replace_with":"纸张"})
        self.assertEqual(result["web_content"], '<span data-kind="包装">纸张&amp;纸</span>')

    def test_reasoning_and_todo_in_multiline_content(self):
        made = transform({}, {"action":"add", "content":"【问法】{推理}\n  回复{待办}"})
        self.assertIn('data-tag-type="reasoning"', made["web_content"])
        self.assertIn('data-tag-type="todo"', made["web_content"])
        self.assertIn("<br>&nbsp;&nbsp;", made["web_content"])
        self.assertEqual(made["knowledge_type"], 2)
        self.assertIn("{待办@默认}", made["content"])

    def test_nonequivalent_conditions_do_not_merge(self):
        old = self.data["scenes"][0]["biz_kb_qa_conditions"][0]
        self.assertNotEqual(base_condition()["relation_ids"], old["relation_ids"])
        reply = self.call("add", "--snapshot", SAMPLE, "--scene-id", 1, "--content", "【新问法】内容")
        self.assertEqual(reply["results"][0]["endpoint"], "/kb/addCondition")

    def test_add_disabled_verifies_and_adjusts_service_default(self):
        result = self.call("add", "--shop-id", 101, "--scene-id", 1, "--content", "【问题】答案", "--enabled", "off")
        self.assertEqual(result["summary"], {"verified": 1})
        self.assertEqual(result["results"][0]["switch"]["status"], "verified")
        self.assertEqual(self.writes[-1][1]["enabled"], 0)

    def test_delete_custom_scene_after_preview(self):
        args = ("scene-delete", "--shop-id", 101, "--scene-id", 2)
        plan = self.call(*args, "--preview")
        self.assertEqual(plan["results"][0]["conditions"], 1)
        self.assertEqual(plan["operations"][0]["repository"], "custom")
        self.assertEqual(self.call(*args)["summary"], {"verified": 1})
        self.assertFalse(self.shops[101][3])
        self.assertEqual(len(self.shops[101][1]), 1)

    def test_custom_scene_actions_never_retarget_qa(self):
        for action in (("scene-delete",), ("keywords", "--question", "修改问法")):
            args = (*action, "--repository", "qa", "--scene-id", 2)
            for target in (("--snapshot", SAMPLE, "--preview"), ("--shop-id", 101)):
                result = self.call(*args, *target, status=2)
                self.assertIn("qa", result["results"][0]["message"])
                self.assertFalse(result["operations"])
        self.assertFalse(self.reads or self.writes)

    def test_apply_rejects_wrong_library_and_continues_other_rows(self):
        path = self.root / "批量.json"
        path.write_text(json.dumps([
            {"action": "scene-delete", "repository": "qa", "scene_id": 2},
            {"action": "keywords", "repository": "custom", "scene_id": 2, "question": "可以定制吗"},
        ]), encoding="utf-8")
        result = self.call("apply", "--shop-id", 101, "-f", path, status=1)
        self.assertEqual(result["summary"], {"error": 1, "verified": 1})
        self.assertEqual([path for path, body in self.writes], ["kb/updateKeywordKBQa"])

    def test_append_to_target_remaps_shop_local_products(self):
        args = ("sync", "--shop-id", 101, "--target-shop-id", 202, "--content-id", 111, "--strategy", "append")
        self.assertIn("relation_ids", self.call(*args, status=2)["results"][0]["message"])
        args += ("--target-condition", '{"relation_ids":[49]}')
        self.assertEqual(self.call(*args)["summary"], {"verified": 1})
        self.assertEqual(self.writes[0][1]["relation_ids"], [49])
        self.assertEqual(self.writes[0][1]["shop_id"], 202)
        self.assertEqual(self.call(*args)["summary"], {"unchanged": 1})

    def test_append_custom_uses_destination_agent(self):
        args = ("sync", "--snapshot", SAMPLE, "--target-shop-id", 202, "--content-id", 212,
                "--strategy", "append", "--agent-id", "temporary", "--agent-name", "目标助手")
        plan = self.call(*args)["results"][0]["target_operation"]
        self.assertEqual(plan["agent_id"], "temporary")
        self.assertNotIn("定制助手", str(plan))
        self.assertFalse(self.reads or self.writes)

    def test_agent_catalogue_anomaly_requires_real_detail(self):
        tags = [{"type":"custom_agent", "agent_id":"x", "agent_name":"推荐"}]
        projected = tags + [{"type":"custom_agent", "agent_name":"x", "invalid":True}]
        self.detail = {"id": 21, "biz_kb_qa_content_v2s":[{"id":211, "tag_meta":tags}]}
        args = ("bind-agent", "--shop-id",101, "--agent-id","x","--agent-name","推荐","--content-id",211)
        original = self.mutate
        def mutate(path, body):
            result = original(path, body)
            self.data["custom_scenes"][0]["biz_kb_qa_conditions"][0]["biz_kb_qa_contents"][0]["tag_meta"] = projected
            return result
        self.mutate = mutate
        result = self.call(*args)["results"][0]
        self.assertIn("warning", result)
        self.assertTrue(result["agent_detail_verified"])
        self.detail["biz_kb_qa_content_v2s"][0]["tag_meta"] = projected
        self.assertEqual(self.call(*args, status=2)["summary"], {"unverified": 1})
        self.detail["biz_kb_qa_content_v2s"][0].update(tag_meta=tags, web_content='<span data-agent-id="y"></span>')
        self.assertEqual(self.call(*args, status=2)["summary"], {"unverified": 1})
