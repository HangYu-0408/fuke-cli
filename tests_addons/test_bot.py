"""端到端合成接口。复用真实的双身份和请求构造，所有网络均由本测试接管。"""
import csv
import io
import json
import os
import unittest
import uuid
from contextlib import redirect_stdout, redirect_stderr
from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fuke import cli
from fuke.addons import agent
from fuke.addons._assistant.log_proxy_client import LogProxyClient
from fuke.addons._assistant.sls_client import SlsConfig, SlsClient
from fuke.addons._assistant.table_knowledge import apply_table_patch
from fuke.knowledge.fuke_client import FukeClient
from fuke.state import Context


def output(payload):
    return io.BytesIO(json.dumps(payload).encode())


class StoreTest(unittest.TestCase):
    def start(self, obj):
        self.addCleanup(obj.stop)
        return obj.start()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("FUKE_")}
        self.start(patch.dict(os.environ, {**env, "FUKE_HOME": temp.name, "FUKE_ENV": "https://shop.invalid/gw/csrc/api/v3"},
                              clear=True))
        self.start(patch("socket.socket.connect", side_effect=AssertionError("本测试不连接网络")))
        self.start(patch("time.sleep"))
        self.start(patch("fuke.addons._assistant.table_create.sleep"))
        self.user, self.staff = uuid.uuid4().hex, uuid.uuid4().hex
        self.login = self.start(patch.object(Context, "load", autospec=True, side_effect=lambda ctx, **k: {
            "token": self.staff if ctx.role == "admin" else self.user, "user_id": 81}))
        self.exchange = self.start(patch("fuke.accounts.post", return_value={
            "code": 0, "data": {"user": {"ID": 81}, "token": self.user}}))
        self.start(patch.object(FukeClient, "_open", side_effect=self.respond))
        self.bot = {"id": "A", "shop_id": 11, "name": "合成助手", "clues": "原文", "web_clues": "<div>原文</div>",
                    "description": "合成描述", "related_goods": 1, "related_sku": 0, "related_order": 0}
        self.agents = {"A": self.bot}
        self.table = {"id": "T", "name": "合成表", "description": "表信息", "shop_id": 11,
                      "headers": [{"header_name": "编号", "description": "编码", "header_id": "H", "unit": "个"},
                                  {"header_name": "数量", "data_type": "number", "header_id": "I"}]}
        self.rows = [["01", "2"], ["02", "3"], ["03", "5"]]
        self.scenes, self.calls, self.dialogues = {}, [], []
        self.lose_update = self.fail_meta = self.fail_page = False
        self.platform = "taobao"

    def call(self, *args, code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            actual = cli.main(["agent", *map(str, args), "--json"])
        self.assertNotIn(self.user, stdout.getvalue() + stderr.getvalue())
        self.assertNotIn(self.staff, stdout.getvalue() + stderr.getvalue())
        self.assertEqual(code, actual, stdout.getvalue() + stderr.getvalue())
        return json.loads(stdout.getvalue())

    def file(self, name, contents):
        p = self.root / name
        p.write_text(contents if isinstance(contents, str) else json.dumps(contents, ensure_ascii=False), encoding="utf-8")
        return p

    def respond(self, request):
        self.assertTrue(request.get_header("X-token") == self.user)
        parts = urlsplit(request.full_url)
        self.assertEqual(parts.hostname, "shop.invalid")
        self.assertTrue(parts.path.startswith("/gw/csrc/api/v3/"), parts.path)
        path = parts.path.removeprefix("/gw/csrc/api/v3")
        method = request.get_method()
        body = None
        if request.data and "multipart" in request.get_header("Content-type"):
            message = BytesParser(policy=default).parsebytes(
                ("Content-Type: " + request.get_header("Content-type") + "\r\n\r\n").encode() + request.data)
            body = {part.get_param("name", header="content-disposition"):
                    part.get_payload(decode=True).decode("utf-8-sig") for part in message.iter_parts()}
        elif request.data:
            body = json.loads(request.data)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.calls.append((method, path, body, query))
        data = self.backend(method, path, body, query)
        return output({"code": 0, "data": data, **({"request_id": "D"} if path == "/aiDialogue/dialogue" else {})})

    def backend(self, method, path, body, query):
        if path == "/user/getUserInfo":
            return {"userInfo": {"ID": 81}}
        if path == "/shop/listByUidAndType/81":
            return {"list": [{"id": 11, "name": "合成店", "platform": self.platform}]}
        if path == "/customizeAgent/getCustomizeList/11":
            return {"list": list(self.agents.values()), "total": len(self.agents)}
        if path.startswith("/customizeAgent/agentDetail/"):
            return {**self.agents[path.split("/")[-1]], "token": self.user}
        if path == "/customizeAgent/create":
            self.assertEqual(method, "POST")
            self.agents["B"] = {**body, "_id": "B"}
            return "成功"
        if path == "/customizeAgent/updateAgent/A":
            self.assertEqual(method, "PUT")
            self.bot.update(body)
            if self.lose_update:
                raise TimeoutError
            return {"ok": True}
        if path == "/customizeAgent/deleteAgent/A":
            self.assertEqual(method, "DELETE")
            self.agents.pop("A")
            return {}
        if path == "/tableKnowledge/getTableKnowledgeList/11":
            return [self.table] if self.table else []
        if path == "/tableKnowledge/getKnowledgeList/T":
            page, size = int(query["page"]), int(query["page_size"])
            if self.fail_page and page == 2:
                return {"cell_data": [], "count": len(self.rows)}
            return {"page": page, "count": len(self.rows),
                    "cell_data": [{"cell_value": x} for x in self.rows[(page - 1) * size:page * size]]}
        if path in ("/tableKnowledge/create", "/tableKnowledge/uploadKnowledge/T"):
            self.assertEqual(body["shop_id"], "11")
            headers, *self.rows = list(csv.reader(io.StringIO(body["table_file"])))
            if path.endswith("/create"):
                self.table = {"id": "T", "shop_id": 11, "name": body["table_name"],
                              "description": body["description"], "headers": [
                                  {"header_name": n, "header_id": str(i + 1)} for i, n in enumerate(headers)]}
            return self.table
        if path == "/tableKnowledge/updateTableKnowledge/T":
            self.assertEqual(method, "PUT")
            if self.fail_meta:
                self.fail_meta = False
                raise TimeoutError
            self.table.update(name=body["table_name"], description=body["description"], headers=body["headers"])
            return {}
        if path == "/commodity/getShopAllCommodity":
            return {"list": [{"id": 70, "c_id": "P", "template_id": 9, "shop_id": 11, "name": "合成商品"}]}
        if path == "/user/getUserList":
            return {"list": [{"id": 71, "name": "合成客服"}, {"id": 72, "name": "夜间客服"}]}
        if path == "/kb/getData":
            return {"list": list(self.scenes.values()), "total": len(self.scenes)}
        if path == "/kb/getConditionById":
            self.assertEqual((method, query), ("GET", {"condition_id": "90"}))
            return self.condition_detail
        if path == "/kb/addKeywordKBQa":
            sid = len(self.scenes) + 100
            self.scenes[sid] = {**body, "id": sid, "biz_kb_qa_conditions": []}
            return sid
        if path in ("/kb/addCondition", "/kb/updateCondition"):
            conds = self.scenes[body["kb_qa_id"]]["biz_kb_qa_conditions"]
            if path.endswith("updateCondition"):
                conds.pop()
                self.assertTrue(body["content_only"])
            contents = [{**item, "id": index + 1} for index, item in enumerate(body["biz_kb_qa_contents"])]
            conds.append({**body, "id": 90, "biz_kb_qa_content_v2s": contents})
            return {}
        if path == "/aiDialogue/dialogue":
            self.dialogues.append(body)
            text = body["message_history"][-1]["content"]["content"]
            if text == "模拟断线":
                raise TimeoutError
            aid = "B" if text == "其他助手" else "A"
            return {"list_result": ["合成回复", "请核对尺寸"], "is_agent": 1, "nested": {"usedAgentId": aid},
                    "reference_id": 100, "reference_condition_id": 90, "reference_content_id": 1,
                    "trigger": ["待办"], "password": self.user}
        self.fail("未预期接口 " + path)

    def test_ordinary_commands_and_aliases(self):
        names = """login list-shops preview-table list-tables create-table verify-table inspect-agent-tables
        create-agent normalize-url create-version plan-agent-change check-agent-conflict verify-agent-readback
        discover-agent run-current-regression query-sls-trace search-sls-logs enrich-regression-logs
        inspect-agent-scene-binding publish-agent-change ask products list-csrs""".split()
        aliases = "search-products regression trace search-logs bindings bind-scene snapshot".split()
        choices = agent._parser()._subparsers._group_actions[0].choices
        self.assertFalse(set(names + aliases) - choices.keys())
        self.assertTrue(all(choices[name].get_default("module") == "dialogue" for name in ("ask", "products", "list-csrs")))
        self.assertFalse(self.login.called)

    def test_offline_and_legacy_grid(self):
        path = self.file("表.csv", "编码,数据\n01,0\n")
        self.call("preview-table", "--input", path)
        self.call("check", path)
        self.call("verify-table", "--input", path, "--against", path)
        self.call("verify", path, path)
        self.call("prompt-check", "--original", path, "--candidate", path)
        result = self.call("normalize-url", "demo.invalid", "--api-version", "4")
        self.assertEqual(result["router_prefix"], "/v4")
        self.assertFalse(self.login.called)

    def test_center_and_admin_exchange_same_shop(self):
        self.assertEqual(self.call("login")["visible_shop_count"], 1)
        self.assertFalse(self.exchange.called)
        self.assertEqual(self.call("list-shops", "--role", "admin", "--customer-id", 81)["shops"][0]["shop_id"], 11)
        self.assertTrue(self.exchange.called)
        created = self.call("create-agent", "--role", "admin", "--customer-id", 81, "--shop", "合成店",
                            "--platform", "淘宝", "--name", "第二个", "--description", "用途",
                            "--prompt", "看##合成表##\n<示例>{待办@默认}")
        self.assertEqual(created["linked"], ["合成表"])
        self.assertIn("&lt;示例&gt;", created["postwrite_readback"]["web_clues"])
        self.assertEqual(self.call("inspect-agent-tables", "--agent-id", "B")["references"], ["合成表"])
        self.assertEqual(len(self.call("list-agents")["agents"]), 2)

    def test_publish_and_restore_windows_bundle(self):
        source, bundle, out = [self.root / x for x in ("发现", "变更", "结果")]
        self.call("discover-agent", "--agent-name", "合成助手", "--output-dir", source)
        prompt = self.file("prompt.txt", "改后##合成表##")
        plan = self.call("plan-agent-change", "--baseline-json", source / "baseline.json",
                         "--prompt-file", prompt, "--description", "改后", "--output-dir", bundle,
                         "--table-names-json", source / "tables.json")
        self.assertTrue(plan["candidate_ready"])
        result = self.call("publish-agent-change", "--change-bundle", bundle, "--output-dir", out)
        self.assertEqual(result["status"], "published")
        path = out / "postwrite-readback.json"
        self.call("verify-agent-readback", "--bundle-dir", bundle, "--readback-json", path)
        self.call("check-agent-conflict", "--baseline-json", source / "baseline.json", "--current-json", path, code=1)
        self.assertEqual(self.call("publish", "--change-bundle", bundle, code=1)["status"], "conflict")
        result = self.call("restore-agent", "--snapshot", out)
        self.assertTrue(result["verified"])
        self.assertEqual(self.bot["web_clues"], "<div>原文</div>")
        self.assertEqual(self.bot["related_sku"], 0)
        for file in self.root.rglob("*.json"):
            self.assertNotIn(self.user, file.read_text())

    def test_update_timeout_no_write_replay(self):
        self.lose_update = True
        result = self.call("update-agent", "--agent-id", "A", "--description", "另一个描述")
        self.assertTrue(result["verified"])
        self.assertIn("write_error", result)
        self.assertEqual(sum(method == "PUT" for method, *rest in self.calls), 1)
        self.assertEqual(self.bot["web_clues"], "<div>原文</div>")

    def test_version_direct_publish_delete(self):
        prompt = self.file("prompt.txt", "版本文本")
        version = self.call("create-version", self.root, "项目", "v2", prompt)
        self.call("restore", "--snapshot", version["path"], "--agent-id", "A")
        self.assertEqual(self.bot["clues"], "版本文本")
        self.call("publish-agent-change", "--agent-id", "A", "--prompt", "新文案")
        self.assertEqual(self.bot["clues"], "新文案")
        self.call("delete-agent", "--agent-id", "A", "--preview")
        self.assertTrue(self.agents)
        self.call("delete-agent", "--agent-id", "A", "--output-dir", self.root)
        self.assertFalse(self.agents)
        self.assertTrue((self.root / "prewrite-readback.json").exists())

    def test_create_table_and_verify_columns(self):
        self.table = None
        path = self.file("合成表.json", {"headers": [{"header_name": "编号", "description": "编码"}, "数量"],
                                      "rows": [["01", "1,2"], ["02", "多\n行"]]})
        result = self.call("create-table", "--input", path)
        self.assertEqual(result["status"], "created")
        self.assertEqual(self.table["headers"][0]["description"], "编码")
        self.assertEqual(self.call("create-table", path)["status"], "reused")
        self.assertEqual(self.call("list-tables")["tables"][0]["id"], "T")
        self.call("verify-table", path, "--shop-id", 11, "--page-size", 1)
        self.rows[1][1] = "不同"
        self.assertEqual(self.call("verify-table", "--input", path, "--table-id", "T",
                                   code=1)["changed_cells"][0]["row"], 2)
        self.call("create-table", path, code=1)
        self.assertEqual(sum(path == "/tableKnowledge/create" for _, path, *_ in self.calls), 1)

    def test_table_patch_preserves_column_id_and_restore(self):
        out = self.root / "快照.json"
        self.call("get-table", "--table-id", "T", "--page-size", 1, "-o", out)
        patch_file = self.file("patch.json", {"operations": [
            {"op": "update_rows", "where": {"编号": "01"}, "set": {"数量": 0}},
            {"op": "delete_rows", "row_numbers": [3, 2]},
            {"op": "add_row", "values": {"编号": "04", "数量": "2"}},
            {"op": "set_table_description", "value": "更新"}]})
        self.call("update-table", "--table-id", "T", "--patch", patch_file, "--preview")
        self.assertEqual(len(self.rows), 3)
        self.call("update-table", "--table-id", "T", "--patch", patch_file)
        self.assertEqual(self.rows, [["01", "0"], ["04", "2"]])
        self.assertEqual(self.table["headers"][0]["header_id"], "H")
        self.call("restore-table", "--snapshot", out)
        self.assertEqual(len(self.rows), 3)
        self.assertEqual(self.table["description"], "表信息")

    def test_partial_failure_rollback(self):
        self.fail_meta = True
        path = self.file("替换.csv", "编号,数量\n08,88\n")
        result = self.call("update-table", "--table-id", "T", path, "--description", "另一个",
                           "--rollback-on-error", code=1)
        self.assertTrue(result["restoration"]["verified"])
        self.assertEqual(self.rows[0], ["01", "2"])

    def test_agent_short_pages_and_partial_overlap(self):
        original = self.backend
        requested = []

        def paged(method, path, body, query):
            if path == "/commodity/getShopAllCommodity":
                index = body["page"]
                requested.append(index)
                ids = {1: [11, 12], 2: [12, 13]}[index]
                return {"total_count": 3, "list": [{"id": uid} for uid in ids]}
            if path == "/user/getUserList":
                index = body["page"]
                requested.append(index)
                return {"list": [{"id": index}], "has_more": index == 1}
            return original(method, path, body, query)

        with patch.object(self, "backend", side_effect=paged):
            self.assertEqual([r["id"] for r in self.call("products")["products"]], [11, 12, 13])
            self.assertEqual([r["id"] for r in self.call("list-csrs")["csrs"]], [1, 2])
        self.assertEqual(requested, [1, 2, 1, 2])

    def test_agent_catalog_continues_without_refetching_first_page(self):
        original = self.backend
        requested = []

        def paged(method, path, body, query):
            if path == "/customizeAgent/getCustomizeList/11":
                requested.append((query["page"], query["page_size"]))
                return {"list": [{"id": query["page"]}], "total_count": 2, "page_size": 1}
            return original(method, path, body, query)

        with patch.object(self, "backend", side_effect=paged):
            self.assertEqual(self.call("list-agents")["count"], 2)
        self.assertEqual(requested, [("0", "0"), ("2", "1")])

    def test_agent_repeated_page_and_identical_table_rows(self):
        original = self.backend

        def repeated(method, path, body, query):
            if path == "/kb/getData":
                self.assertLessEqual(body["page"], 2)
                return {"list": [{"id": 10, "question": "尺寸"}], "has_more": True}
            return original(method, path, body, query)

        with patch.object(self, "backend", side_effect=repeated):
            result = self.call("list-scenes", code=1)
        self.assertEqual(result["count"], 1)
        self.assertIn("重复页", result["issues"][0])
        self.rows = [["07", "3"], ["07", "3"]]
        self.assertEqual(self.call("get-table", "--table-id", "T", "--page-size", 1)["rows"], self.rows)

    def test_partial_table_pages(self):
        self.fail_page = True
        result = self.call("get-table", "--table-id", "T", "--page-size", 1, code=1)
        self.assertEqual(len(result["rows"]), 1)
        self.assertTrue(result["issues"])

    def test_binding_append_and_repeat(self):
        sid = self.call("create-scene", "--question", "问法一")["scene_id"]
        self.assertEqual(self.call("list-scenes", "--scene-id", sid)["count"], 1)
        args = ("bind-agent", "--agent-id", "A", "--scene-id", sid, "--condition-id", 90, "--product-id", "P")
        conds = self.scenes[sid]["biz_kb_qa_conditions"]
        conds.append({"id": 90, "merchant_relation_type": 1, "order_relation_type_list": [1],
                      "relation_ids": [70], "biz_kb_qa_content_v2s": [{"content": "旧内容"}]})
        self.call(*args)
        self.call(*args)
        items = conds[0]["biz_kb_qa_content_v2s"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["content"], "旧内容")
        self.assertEqual(items[1]["tag_meta"][0]["agent_id"], "A")
        self.assertIn('data-agent-id="A"', items[1]["web_content"])
        self.assertEqual(self.call("inspect-agent-scene-binding", "--agent-id", "A")["binding_count"], 1)
        self.assertEqual(sum(path == "/kb/updateCondition" for _, path, *_ in self.calls), 1)

    def test_binding_uses_ids_not_same_name_or_literal_text(self):
        self.agents["B"] = {**self.bot, "id": "B"}
        self.call("bind-agent", "--agent-id", "A", "--question", "定制")
        item = self.scenes[100]["biz_kb_qa_conditions"][0]["biz_kb_qa_content_v2s"][0]
        inspect = ("inspect-agent-scene-binding", "--agent-id")
        tag = item["tag_meta"][0]
        item.update(tag_meta=tag, web_content="<span data-agent-id='B'>同名</span>")
        self.assertFalse(self.call(*inspect, "A")["bound"])
        self.assertFalse(self.call(*inspect, "B")["bound"])
        item.pop("tag_meta")
        self.assertEqual(self.call(*inspect, "A")["binding_count"], 0)
        self.assertTrue(self.call(*inspect, "B")["bound"])
        for text in ("", '正文带有 data-agent-id="A" 字样'):
            item["web_content"] = text
            self.assertFalse(self.call(*inspect, "A")["bound"])
        item.update(tag_meta=dict(tag, invalid="false"), enabled="0")
        self.assertFalse(self.call(*inspect, "A")["bound"])
        item["enabled"] = "1"
        self.assertTrue(self.call(*inspect, "A")["bound"])

    def test_binding_uses_valid_detail_for_invalid_catalogue_tag_without_duplicating(self):
        original = self.backend
        def project(method, path, body, query):
            reply = original(method, path, body, query)
            if path == "/kb/addCondition":
                cond = self.scenes[100]["biz_kb_qa_conditions"][0]
                item = cond["biz_kb_qa_content_v2s"][0]
                self.condition_detail = {"id": 90, "biz_kb_qa_contents": [{"id": 1, "tag_meta": item["tag_meta"]}]}
                item["tag_meta"] = [*item["tag_meta"], {"type": "custom_agent", "invalid": True}]
            return reply
        self.backend = project
        args = ("bind-agent", "--agent-id", "A", "--question", "定制")
        self.assertTrue(self.call(*args)["agent_detail_verified"])
        self.assertTrue(self.call(*args)["verified"])
        self.assertEqual(sum(path in ("/kb/addCondition", "/kb/updateCondition") for _, path, *_ in self.calls), 1)
        report = self.call("inspect-agent-scene-binding", "--agent-id", "A")
        self.assertTrue(report["bound"])
        self.assertTrue(report["bindings"][0]["agent_detail_verified"])
        self.assertEqual(sum(path == "/kb/getConditionById" for _, path, *_ in self.calls), 3)

    def test_binding_invalid_tag_requires_same_condition_and_same_content_id(self):
        self.call("bind-agent", "--agent-id", "A", "--question", "定制")
        item = self.scenes[100]["biz_kb_qa_conditions"][0]["biz_kb_qa_content_v2s"][0]
        tag = item["tag_meta"][0]
        item["tag_meta"] = [dict(tag, invalid=True)]
        detail = {"id": 90, "shop_id": 11, "kb_qa_id": 100}
        for changes, row in [({}, item), ({}, {"id": 1}), ({}, {"id": 2, "tag_meta": [tag]}),
                             ({"id": 99}, {"id": 1, "tag_meta": [tag]}),
                             ({"shop_id": 12}, {"id": 1, "tag_meta": [tag]}),
                             ({"kb_qa_id": 101}, {"id": 1, "tag_meta": [tag]}),
                             ({}, {"id": 1, "tag_meta": [dict(tag, agent_id="B")]})]:
            self.condition_detail = dict(detail, **changes, biz_kb_qa_content_v2s=[row])
            result = self.call("inspect-agent-scene-binding", "--agent-id", "A")
            self.assertFalse(result["bound"])
            self.assertEqual(result["bindings"], [])

    def test_bind_readback_rejects_invalid_tag_even_if_rich_text_looks_right(self):
        original = self.backend
        def mark_invalid(method, path, body, query):
            reply = original(method, path, body, query)
            if path == "/kb/addCondition":
                self.condition_detail = self.scenes[100]["biz_kb_qa_conditions"][0]
                self.condition_detail["biz_kb_qa_content_v2s"][0]["tag_meta"][0]["invalid"] = True
            return reply
        self.backend = mark_invalid
        result = self.call("bind-agent", "--agent-id", "A", "--question", "定制", code=1)
        self.assertEqual(result["status"], "binding_unverified")
        self.assertFalse(result["verified"])
        self.assertEqual(sum(path == "/kb/addCondition" for _, path, *_ in self.calls), 1)

    def test_batch_partial_and_preview(self):
        self.call("bind-agent", "--agent", self.bot["name"], "--question", "预览", "--preview")
        self.assertFalse(self.scenes)
        path = self.file("批量.json", {"rows": ["问法一", {}, {"question": "问法二", "product_id": "P"}]})
        result = self.call("bind-agent", "--agent-id", "A", "--input", path, code=1)
        self.assertEqual(result["failures"], 1)
        self.assertEqual(len(self.scenes), 2)
        self.assertEqual(self.scenes[101]["biz_kb_qa_conditions"][0]["relation_ids"], [70])

    def test_create_agent_preserves_generic_method_tags_and_reuses(self):
        args = ("create-agent", "--name", "尺码助手", "--description", "匹配尺寸",
                "--prompt", "参考##合成表##和{openapi@M:尺码查询}", "--related-goods", 1)
        preview = self.call(*args, "--preview")
        self.assertNotIn("B", self.agents)
        self.assertEqual(preview["preview"]["related_goods"], 1)
        created = self.call(*args)
        self.assertTrue(created["verified"])
        saved = self.agents["B"]
        self.assertIn("{openapi@M:尺码查询}", saved["clues"])
        self.assertIn('data-method-protocol="openapi"', saved["web_clues"])
        self.assertIn('data-scene-id="M"', saved["web_clues"])
        self.assertEqual(self.call(*args)["status"], "reused")
        self.assertEqual(sum(path == "/customizeAgent/create" for _, path, *_ in self.calls), 1)

    def test_binding_rechecks_normalized_conditions(self):
        args = ("bind-agent", "--agent-id", "A", "--product-id", "P", "--question", "怎么选尺寸")
        self.call(*args)
        conds = self.scenes[100]["biz_kb_qa_conditions"]
        conds[0].update(csr_type=0, timeliness_id=0)
        self.assertTrue(self.call(*args)["verified"])
        self.assertEqual(len(conds), 1)
        self.assertEqual(sum(path == "/kb/addCondition" for _, path, *_ in self.calls), 1)

    def test_binding_uses_shop_platform_stages_and_keeps_actual_conditions(self):
        from fuke.addons._intake.conditions import options
        for platform in ("taobao", "jd", "dd", "pdd"):
            self.platform = platform
            result = self.call("bind-agent", "--agent-id", "A", "--question", platform)
            cond = self.scenes[result["scene_id"]]["biz_kb_qa_conditions"][0]
            self.assertEqual(cond["order_relation_type_list"], [1, 2, 3, 4])
            self.assertEqual(cond["sub_order_type_list"], [s["id"] for stage in options(platform) for s in stage["states"]])
        self.platform = "jd"
        result = self.call("bind-agent", "--agent-id", "A", "--question", "包裹签收",
                           "--condition-json", '{"order_stages":["发货后"],"extra_setting":"保留"}')
        actual = self.scenes[result["scene_id"]]["biz_kb_qa_conditions"][0]
        self.assertEqual(actual["order_relation_type_list"], [3])
        self.assertEqual(actual["sub_order_type_list"], [6])
        self.assertEqual(actual["extra_setting"], "保留")
        actual.update(order_relation_type_list=[9], sub_order_type_list=[301])
        self.call("create-agent", "--name", "合成助手二", "--prompt", "协助处理签收")
        self.call("bind-agent", "--agent-id", "B", "--scene-id", result["scene_id"], "--condition-id", 90)
        saved = self.scenes[result["scene_id"]]["biz_kb_qa_conditions"][0]
        self.assertEqual(saved["order_relation_type_list"], [9])
        self.assertEqual(saved["sub_order_type_list"], [301])
        self.assertEqual(len(saved["biz_kb_qa_content_v2s"]), 2)

    def test_explicit_filters_and_csr_selection_still_compared(self):
        from fuke.addons._assistant.scenes import matches_condition
        desired = {"csr_relation_type": 2, "csr_type": 1, "csr_ids": [11],
                   "timeliness_type": 1, "timeliness_id": 101}
        self.assertFalse(matches_condition(dict(desired, csr_type=0),desired))
        self.assertFalse(matches_condition(dict(desired, timeliness_id=0),desired))

    def test_ask_verifies_scene_and_agent_without_writing(self):
        binding = self.call("bind-agent", "--agent-id", "A", "--product", "P", "--question", "尺码怎么选")
        args = ("ask", "--agent", "合成助手", "--product", "P", "--csr-id", 71,
                "--scene-id", binding["scene_id"], "--condition-id", binding["condition_id"],
                "--content-id", binding["content_id"])
        self.calls.clear()
        answer = self.call(*args, "--question", "想选合适的尺寸")
        self.assertTrue(answer["agent_hit"] and answer["binding_hit"] and answer["verified"])
        self.assertEqual(answer["trace"]["request_id"], "D")
        self.assertEqual(answer["runtime"]["csr_id"], 71)
        self.assertEqual(self.dialogues[-1]["goods_id"], 70)
        self.assertEqual(self.dialogues[-1]["goods_template_id"], 9)
        self.assertEqual(self.dialogues[-1]["specify_csr"], 1)
        self.assertFalse(any(path.startswith("/kb/") for _, path, *_ in self.calls))
        mismatch = self.call(*args, "--question", "其他助手", code=1)
        self.assertFalse(mismatch["agent_hit"])
        self.assertTrue(mismatch["binding_hit"])
        self.assertFalse(mismatch["verified"])
        self.assertIn("合成回复", mismatch["answer"])
        wrong = self.call("ask", "--agent-id", "A", "--test-question", "规格", "--content-id", 17, code=1)
        self.assertFalse(wrong["binding_hit"])
        self.assertTrue(wrong["agent_hit"])
        self.assertFalse(wrong["verified"])

    def test_plain_ask_keeps_reply_without_expected_agent(self):
        reply = self.call("ask", "--question", "规格")
        self.assertEqual(reply["trace"]["used_agent_id"], "A")
        self.assertIn("请核对尺寸", reply["answer"])
        self.assertNotIn("agent_hit", reply)
        self.assertFalse(any(path.startswith("/customizeAgent/") for _, path, *_ in self.calls))
        self.assertEqual(self.call("list-csrs", "--keyword", "夜间")["csrs"][0]["id"], 72)
        self.assertEqual(len(self.call("list-csrs", "--keyword", "71")["csrs"]), 1)

    def test_independent_asks_partial(self):
        result = self.call("ask", "--question", "模拟断线", "--also", "继续", "--also", "再问",
                           "--order-type", 7, "--dialogue-json", '{"style":2}', code=1)
        self.assertEqual(result["failures"], 1)
        self.assertEqual(result["replies"][1]["trace"]["request_id"], "D")
        self.assertEqual(self.dialogues[1]["order_type"], 7)
        self.assertEqual(self.dialogues[1]["style"], 2)
        self.assertNotEqual(self.dialogues[1]["cst_name"], self.dialogues[2]["cst_name"])
        self.assertEqual(self.call("list-csrs")["csrs"][0]["id"], 71)
        self.assertEqual(self.call("products", "--keyword", "P")["products"][0]["id"], 70)

    def test_regression_history_and_partial_cases(self):
        messages = [{"content": "选择", "focus_product": "合成商品"}, {"content": "清空", "focus_product": None}]
        cases = [{"case_id": "一", "messages": messages, "initial_history": [
            {"role": "assistant", "content": "前文"}], "runtime": {"specify_csr": 1, "csr_id": 71},
            "expectation": {"evaluator": "contains_all", "expected": ["合成回复", "{待办}"]}},
            {"messages": ["其他助手"]}, {"messages": ["模拟断线"]}, {}, {"messages": ["测试"] * 6}]
        path = self.file("测试.json", {"cases": cases})
        out = self.root / "结果"
        result = self.call("run-current-regression", "--agent-id", "A", "--test-cases-json", path,
                           "--output-dir", out, code=1)
        self.assertEqual(result["counts"]["passed"], 1)
        self.assertEqual(result["counts"]["technical_error"], 2)
        self.assertEqual(result["counts"]["unassessed"], 1)
        self.assertEqual(result["cases"][1]["failure_layer"], "agent_recall")
        self.assertEqual(self.dialogues[0]["goods_id"], 70)
        self.assertEqual(self.dialogues[1]["goods_id"], 0)
        self.assertEqual(self.dialogues[0]["cst_name"], self.dialogues[1]["cst_name"])
        self.assertEqual(self.dialogues[0]["message_history"][0]["content"]["content"], "\b\b前文")
        self.assertTrue((out / "raw" / "case-001-turn-01.json").exists())
        self.assertTrue((out / "report.md").exists())
        self.assertTrue((out / "failures.json").exists())

    def test_default_log_proxy_and_custom_origin(self):
        from fuke.addons._assistant import diagnostics
        self.assertTrue(diagnostics.PUBLIC_CA.is_file())
        with patch.object(diagnostics, "LogProxyClient") as proxy:
            from types import SimpleNamespace
            opts = SimpleNamespace(log_mode=None, log_proxy=None, ca_file=None)
            api = SimpleNamespace(sid=11, client=SimpleNamespace(_token="mock"), ctx=SimpleNamespace(timeout=30))
            diagnostics.service(opts, {}, api)
            self.assertEqual(proxy.call_args.args[2:], (diagnostics.DEFAULT_PROXY, diagnostics.PUBLIC_CA))
            opts.log_proxy = "https://log.invalid"
            diagnostics.service(opts, {}, api)
            self.assertEqual(proxy.call_args.args[2:], ("https://log.invalid", None))

    def test_regression_still_saved_without_proxy(self):
        path = self.file("cases.json", ["合成问题"])
        with patch.dict(os.environ, {"FUKE_LOG_PROXY_URL": ""}):
            result = self.call("regression", "--input", path, "--sls-traces", "all", code=1)
        self.assertIn("合成回复", result["cases"][0]["turns"][0]["reply"])
        self.assertTrue(result["sls_enrichment"]["original_verdicts_preserved"])

    def test_trace_proxy_and_shop_conflict(self):
        class Response(io.BytesIO):
            def getcode(self):
                return 200

            def geturl(self):
                return "https://log.invalid/v1/trace"

        payload = {"shop_id": 11, "logs": [{"uid": "D", "shop_id": 11, "content":
                    json.dumps({"event": "模型", "used_agent_id": "A", "token": self.user})}],
                   "count": 1, "complete": True, "truncated": False}
        with patch("fuke.addons._assistant.log_proxy_client.build_opener") as factory:
            def respond(req, timeout):
                self.assertEqual(json.loads(req.data)["shop_id"], 11)
                self.assertTrue(req.get_header("Authorization").endswith(self.user))
                return Response(json.dumps({"ok": True, "data": payload}).encode())
            factory.return_value.open.side_effect = respond
            args = ("trace", "--uid", "D", "--shop-id", 11, "--log-proxy", "https://log.invalid")
            trace = self.call(*args)
            self.assertTrue(trace["ownership_verified"])
            self.assertTrue(trace["event_coverage"]["final_result"])
            payload["logs"][0]["shop_id"] = 999
            self.assertFalse(self.call(*args, code=1)["logs"])

    def test_search_by_keyword_and_recheck_ownership(self):
        raw = {"logs": [{"content": "INFO {'uid':'D'}"}, {"uid": "bad", "shop_id": 99}],
               "complete": True, "candidate_uids": ["bad", "D"]}
        with patch.object(LogProxyClient, "search_chat", return_value=raw), patch.object(
                LogProxyClient, "trace", return_value={"logs": [{"shop_id": 11}], "complete": True}):
            result = self.call("search-sls-logs", "--shop-id", 11, "--log-proxy", "https://log.invalid",
                               "--keyword", "测试", "--start-time", 10, "--end-time", 50)
        self.assertEqual(result["candidate_uids"], ["D"])
        self.assertEqual(result["withheld_log_count"], 1)
        self.assertEqual(result["ownership_lookups"], 1)

    def test_direct_trace_synthetic_config(self):
        config = SlsConfig(endpoint="logs.invalid", logstore="store", project="test",
                           access_key_id=uuid.uuid4().hex, access_key_secret=uuid.uuid4().hex, page_size=1)
        data = [{"logs": [{"uid": "D", "shop_id": 11}], "progress": "Complete"},
                {"logs": [{"request_id": "D", "shop_id": 11}], "progress": "Complete"},
                {"logs": [], "progress": "Complete"}]
        with patch.object(SlsConfig, "from_environ", return_value=config), patch.object(
                SlsClient, "_request_page", side_effect=data):
            trace = self.call("query-sls-trace", "--log-mode", "direct", "--uid", "D", "--shop-id", 11)
        self.assertEqual(trace["count"], 1)
        self.assertEqual(trace["pages"], 3)
        self.assertFalse(self.login.called)

    def test_direct_keyword_search_filters_other_shops_without_proxy(self):
        config = SlsConfig(endpoint="logs.invalid", logstore="store", project="test",
                           access_key_id=uuid.uuid4().hex, access_key_secret=uuid.uuid4().hex)
        data = {"logs": [{"uid": "D", "shop_id": 11, "content": "尺寸"},
                         {"uid": "Z", "shop_id": 22, "content": "尺寸"}], "progress": "Complete"}
        with patch.object(SlsConfig, "from_environ", return_value=config), patch.object(
                SlsClient, "_request_page", return_value=data) as query:
            result = self.call("search-logs", "--log-mode", "direct", "--shop-id", 11,
                               "--keyword", "尺寸", "--start-time", 10, "--end-time", 50)
        self.assertEqual(result["candidate_uids"], ["D"])
        self.assertEqual(result["withheld_log_count"], 1)
        self.assertIn("尺寸", query.call_args.args[0])
        self.assertFalse(self.login.called)

    def test_enrich_without_sending_again(self):
        out = self.root / "回归"
        self.call("regression", "--input", self.file("cases.json", ["问题"]), "--output-dir", out)
        with patch.object(LogProxyClient, "trace", return_value={"logs": [{"shop_id": 11}], "complete": True}):
            result = self.call("enrich-regression-logs", "--input", out / "raw_results.json", "--sls-traces", "all",
                               "--log-proxy", "https://log.invalid", "--output-dir", self.root / "补取")
        turn = result["cases"][0]["turns"][0]
        self.assertEqual(len(self.dialogues), 1)
        self.assertEqual(turn["sls_trace"]["diagnosis_status"], "evidence_ready")
        self.assertEqual(turn["raw"]["request_id"], "D")
        self.assertEqual(result["cases"][0]["status"], "unassessed")

    def test_patch_types(self):
        before = {**self.table, "rows": self.rows}
        candidate, info = apply_table_patch(before, {"operations": [
            {"op": "set_table_name", "value": "改名"},
            {"op": "set_header_description", "column": "编号", "description": "新说明"},
            {"op": "bulk_update_rows", "updates": [{"row_number": 1, "set": {"数量": 8}}]},
            {"op": "rename_column", "from": "编号", "to": "编码"},
            {"op": "replace_text", "find": "0", "replace": "P", "columns": ["编码"]},
            {"op": "add_column", "name": "测试列", "default": 0},
            {"op": "delete_column", "name": "数量"}]})
        self.assertEqual(info["operations"], 7)
        self.assertEqual(candidate["rows"][0], ["P1", "0"])
        self.assertEqual(candidate["headers"][0]["unit"], "个")
        self.assertEqual(self.rows[0], ["01", "2"])

    def test_missing_catalog_and_plain_mention(self):
        self.bot.update(clues="引用##合成表##", web_clues="<div>引用##合成表##</div>")
        current = self.call("inspect-agent-tables", "--agent-id", "A", code=1)
        self.assertEqual(current["unlinked"], ["合成表"])
        self.table = None
        result = self.call("update-agent", "--agent-id", "A", "--prompt", "参考##合成表##", code=1)
        self.assertIn("合成表", result["missing_tables"])
        self.assertFalse(result["references_verified"])
        self.assertIn('data-table-name="合成表"', self.bot["web_clues"])

    def test_legacy_bundle_bom_and_readback(self):
        old = self.file("before.json", self.bot)
        self.call("plan-agent-change", "--baseline-json", old, "--prompt", "替换",
                  "--output-dir", self.root, "--allow-table-reference-changes", "--allow-placeholder-changes")
        for name in ("baseline.json", "candidate_fields.json", "manifest.json"):
            p = self.root / name
            p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
        result = self.call("publish-agent-change", "--change-bundle", self.root)
        self.assertEqual(result["status"], "published")
        self.assertEqual(self.bot["clues"], "替换")
        self.assertFalse(self.call("verify-agent-readback", "--bundle-dir", self.root,
                                   "--readback-json", old, code=1)["verified"])

    def test_wrong_shop_or_duplicate_name(self):
        other = self.file("other.json", {**self.bot, "shop_id": 22})
        self.assertIn("error", self.call("restore", "--snapshot", other, "--shop-id", 11, code=1))
        self.agents["C"] = {**self.bot, "id": "C"}
        ambiguous = self.call("update", "--agent-name", self.bot["name"], "--prompt", "替换", code=1)
        self.assertEqual(len(ambiguous["candidates"]), 2)
        self.assertFalse(any(method == "PUT" for method, *_ in self.calls))
        self.assertEqual(self.call("get-agent", "--agent-id", "C")["id"], "C")

    def test_direct_trace_retains_pages_before_error(self):
        from fuke.addons._assistant.sls_client import SlsApiError
        config = SlsConfig(endpoint="logs.invalid", logstore="store", project="test",
                           access_key_id=uuid.uuid4().hex, access_key_secret=uuid.uuid4().hex, page_size=1)
        pages = [{"logs": [{"uid": "D", "shop_id": 11}], "progress": "Complete"}, SlsApiError("离线异常")]
        with patch.object(SlsConfig, "from_environ", return_value=config), patch.object(
                SlsClient, "_request_page", side_effect=pages):
            result = self.call("trace", "--log-mode", "direct", "--uid", "D", "--shop-id", 11, code=1)
        self.assertEqual(len(result["logs"]), 1)
        self.assertFalse(result["complete"])
        self.assertIn("离线异常", result["truncation_reason"])

    def test_table_partial_and_profile_options(self):
        single = self.root / "单页.json"
        self.call("get-table", "--page-size", 1, "--page", 2, "-o", single)
        self.call("restore-table", "--snapshot", single, code=1)
        self.assertFalse(any(method == "PUT" for method, *_ in self.calls))
        self.assertEqual(self.call("get-table", "--page-size", 1)["count"], 3)

    def test_product_scope_and_order_overrides(self):
        self.call("bind-agent", "--agent-id", "A", "--question", "条件", "--product", "P",
                  "--condition-json", '{"order_relation_type_list":[8],"sub_order_type_list":[27]}')
        cond = self.scenes[100]["biz_kb_qa_conditions"][0]
        self.assertEqual(cond["order_relation_type_list"], [8])
        self.assertEqual(cond["sub_order_type_list"], [27])
        self.assertEqual(cond["relation_ids"], [70])
        self.assertTrue(self.call("inspect-agent-scene-binding", "--agent-id", "A", "--scene-id", 100)["bound"])

    def test_regression_long_batch_and_missing_trace(self):
        path = self.file("cases.json", ["单轮"] * 101)
        result = self.call("regression", "--agent-id", "A", "--input", path)
        self.assertEqual(result["counts"]["executed"], 101)
        self.assertEqual(len(self.dialogues), 101)

    def test_raw_list_and_no_user_credentials(self):
        with patch.object(FukeClient, "_open", side_effect=lambda r: self.respond(r)
                          if "customizeAgent" not in r.full_url else output([{**self.bot, "password": self.user}])):
            result = self.call("list-agents", "--role", "admin", "--customer-id", 81)
        self.assertEqual(result["agents"][0]["id"], "A")
        self.assertNotIn("password", result["agents"][0])
