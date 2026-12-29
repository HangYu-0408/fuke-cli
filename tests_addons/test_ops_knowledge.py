"""Offline request/response coverage of both login types for the knowledge operations."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import OpenerDirector

from fuke.addons import ops
from fuke.addons._ops_api import Service
from fuke.addons._ops_files import read


class OperationsKnowledge(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("FUKE_")}
        scope = patch.dict(os.environ, dict(env, FUKE_HOME=tmp.name, FUKE_STORE="file",
                                          FUKE_BASE_URL="https://sample.invalid/store/api/v8"), clear=True)
        scope.start()
        self.addCleanup(scope.stop)
        for role in ("admin", "center"):
            ctx = Service(ops.parser().parse_args(["shops", "--role", role])).ctx
            ctx.save(user_id=8 if role == "admin" else 42, token="mock-" + role)
        remote = patch.object(OpenerDirector, "open", side_effect=self.respond)
        remote.start()
        self.addCleanup(remote.stop)
        self.staff = ["--type", "admin", "--customer-id", "42"]
        self.calls = []
        self.products = {1: {"status_code": 200, "data": [{"id": 11, "knowledge_name": "材质"}]},
                         2: {"code": 0, "data": None}, 3: {"code": 403},
                         4: [{"id": 14, "knowledge_name": "重量", "token": "mock-secret"}]}
        self.trigger_ack = {"status_code": 200, "data": None}
        self.updates = {}
        self.change = "save"

    def respond(self, request, **kwargs):
        url = urlsplit(request.full_url)
        self.assertEqual(url.hostname, "sample.invalid")
        self.assertTrue(url.path.startswith("/store/api/v8/"))
        path = url.path.removeprefix("/store/api/v8/")
        body = json.loads(request.data or b"{}")
        self.calls.append((path, request.get_method(), body))
        token = request.get_header("X-token")
        if path == "base/getTokenByUserId":
            self.assertEqual(token, "mock-admin")
            self.assertEqual(body["id"], 42)
            return self.reply({"code": 0, "data": {"token": "mock-agent", "user": {"ID": 42}}})
        self.assertIn(token, ["mock-center", "mock-agent"])
        if path == "user/getUserInfo":
            data = {"userInfo": {"ID": 42, "parent_id": 0}}
        elif path == "shop/listByUidAndType/42":
            data = [{"id": 12, "name": "演示", "platform": "pdd"}]
        elif path.startswith("commodity/knowledge/list/"):
            self.assertEqual(request.get_method(), "GET")
            return self.reply(self.products[int(path.split("/")[-1])])
        elif path == "kb/batchSaveQATrigger":
            return self.reply(self.trigger_ack)
        elif path == "kb/updateCondition":
            self.assertNotIn("content_only", body)
            self.assertEqual(body["shop_id"], 12)
            self.assertNotIn("ignored_field", body)
            self.updates[(body["kb_qa_id"], body["condition_id"])] = body
            if self.change == "lost_response":
                raise TimeoutError()
            data = {}
        elif path == "kb/getData":
            self.assertEqual(body["shop_id"], 12)
            scope = body["industry_system_type"]
            field = "biz_kb_qa_content_v2s" if scope == 3 else "biz_kb_qa_contents"
            conditions = [{"id": 10 + i, "merchant_relation_type": kind, "relation_ids": goods, "shop_id": 12,
                           field: [{"id": 100 + i, "content": f"范围{scope}答案{i}"}]}
                          for i, (kind, goods) in enumerate([(0, []), (2, [1]), ("1", ["1", 2]), (1, [50])])]
            for cond in conditions:
                if cond["id"] == 10:
                    cond[field].append({"id": 201, "content": "第二条", "enabled": False})
                update = self.updates.get((scope, cond["id"]))
                cond["auto_send_type"] = update["auto_send_type"] if update else [1, 3]
                cond["ignored_field"] = "额外字段"
                for r in cond[field]:
                    r["auto_send_types"] = cond["auto_send_type"]
                if update and self.change == "incomplete":
                    cond[field][-1]["auto_send_types"] = [1, 3]
                if update and self.change == "renumber":
                    cond[field][-1]["id"] += 300
            scene = {"id": scope, "title": "测试", "biz_kb_qa_conditions": conditions}
            data = {"total": 1, "is_v2": scope == 3, "list": [scene]}
        else:
            raise AssertionError(path)
        return self.reply({"code": 0, "data": data})

    @staticmethod
    def reply(data):
        return io.BytesIO(json.dumps(data).encode())

    def run_ops(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as output:
            rc = ops.main([str(arg) for arg in args])
        self.assertEqual(rc, code, output.getvalue())
        self.assertNotIn("mock-", output.getvalue())
        return json.loads(output.getvalue())

    def test_products_legacy_no_shop(self):
        out = self.root / "knowledge.xlsx"
        result = self.run_ops("product-knowledge", "--commodity-id", 1, "--out", out)
        self.assertEqual(result["count"], 1)
        self.assertTrue(result["has_knowledge"])
        self.assertEqual(read(out)[0]["knowledge_name"], "材质")
        self.assertFalse(self.run_ops("product-knowledge", "--id", 2)["has_knowledge"])
        self.assertNotIn("shop/listByUidAndType/42", [c[0] for c in self.calls])

    def test_product_shapes(self):
        for data in ({"knowledge_list": [{"id": 7}]}, {"id": 7}, {"list": [{"id": 7}]}):
            self.products[1] = {"code": 0, "data": data}
            result = self.run_ops("product-knowledge", "--id", 1)
            self.assertEqual(result["items"][0]["id"], 7)

    def test_product_ids_partial(self):
        result = self.run_ops("product-knowledge", *self.staff, "--id", 3, "--goods-id", 4, code=1)
        self.assertEqual(result["count"], 1)
        self.assertEqual([e["has_knowledge"] for e in result["summary"]], [None, True])
        self.assertIn("403", result["issues"][0]["error"])
        self.assertEqual(result["items"][0]["id"], 14)

    def test_product_knowledge_and_direct_qa(self):
        result = self.run_ops("product-knowledge", *self.staff, "--id", 1, "--id", 2,
                              "--shop", "演示", "--repository", "all")
        self.assertEqual([row["count"] for row in result["summary"]], [3, 2])
        self.assertEqual([row["repository"] for row in result["items"]],
                         ["product", "qa", "qa", "custom", "custom"])
        self.assertEqual([row["condition_id"] for row in result["items"][1:]], [12] * 4)
        self.assertEqual([path for path, *_ in self.calls].count("kb/getData"), 2)

    def test_qa_alone(self):
        result = self.run_ops("product-knowledge", "--id", 2, "--repository", "qa", "--shop-id", 12)
        self.assertEqual(result["items"][0]["content"], "范围1答案2")
        self.assertFalse(any(path.startswith("commodity/") for path, *_ in self.calls))

    def test_offline_previews(self):
        self.run_ops("product-knowledge", "--id", 1, "--profile", "none", "--preview")
        result = self.run_ops("qa-triggers", "--data", '[{"k":[1,2]}]', "--profile", "none", "--preview")
        self.assertEqual(result["body"]["data"], [{"k": [1, 2]}])
        self.assertFalse(result["sent"])
        self.assertFalse(self.calls)

    def test_submit_array(self):
        data = [{"id": 111, "test_value": False}, {"id": 112, "nested": ["甲", "乙"]}]
        result = self.run_ops("qa-triggers", "--data", json.dumps(data), "--shop-id", 12, *self.staff)
        self.assertEqual(result["status"], "submitted")
        self.assertEqual(result["count"], 2)
        self.assertEqual(self.calls[-1], ("kb/batchSaveQATrigger", "POST", {"shop_id": 12, "data": data}))

    def test_reuse_preview_file(self):
        path = self.root / "plan.json"
        body = {"shop_id": 12, "data": [{"key": 100}]}
        self.run_ops("qa-triggers", "--data", json.dumps(body), "--preview", "--out", path)
        self.run_ops("qa-triggers", "--data-file", path)
        self.assertEqual(self.calls[-1][2], body)

    def test_bad_data(self):
        self.run_ops("qa-triggers", "--data", "42", code=2)
        self.assertFalse(self.calls)

    def test_reuse_named_shop_preview(self):
        path = self.root / "plan-by-name.json"
        self.run_ops("qa-triggers", "--data", "[{}]", "--shop", "演示", "--platform", "pdd",
                     "--preview", "--out", path)
        self.assertFalse(self.calls)
        self.run_ops("qa-triggers", "--input", path)
        self.assertEqual(self.calls[-1][2]["shop_id"], 12)

    def test_business_ack(self):
        for ack, expected in [({}, "submitted"), ({"shop_id": 99}, "unverified"),
                              ({"failed_count": "1"}, "partial"), ({"failed_count": 2}, "failed"),
                              ({"success": False}, "failed")]:
            self.trigger_ack = {"status_code": 200, "data": ack}
            result = self.run_ops("qa-triggers", "--data", "[{},{}]", "--shop-id", 12,
                                  code=0 if expected == "submitted" else 1)
            self.assertEqual(result["status"], expected)
            self.assertEqual(result["data"], ack)

    def test_stdin_rejected(self):
        self.trigger_ack = {"code": 400, "message": "invalid"}
        with patch("sys.stdin", io.StringIO('[{"id":11}]')):
            self.run_ops("qa-triggers", "--input", "-", "--shop-id", 12, code=2)
        self.assertEqual(len([x for x in self.calls if x[0] == "kb/batchSaveQATrigger"]), 1)

    def test_auto_send_read_and_preview(self):
        args = ("qa-triggers", "--shop-id", 12, "--repository", "custom", "--condition-id", 10)
        result = self.run_ops(*args)["items"][0]
        self.assertEqual(result["before"], {"auto_send_type": [1, 3], "contents": {"100": [1, 3], "201": [1, 3]}})
        plan = self.run_ops(*args, "--auto-send-types", "[1,2]", "--preview")["items"][0]
        self.assertFalse(plan["sent"])
        self.assertEqual(plan["body"]["auto_send_type"], [1, 2])
        self.assertEqual(plan["body"]["biz_kb_qa_contents"][1]["auto_send_types"], [1, 2])
        same = self.run_ops(*args, "--auto-send-types", "3,1")["items"][0]
        self.assertEqual(same["status"], "unchanged")
        self.assertFalse(self.updates)

    def test_auto_send_batch_and_clear(self):
        args = ("qa-triggers", *self.staff, "--shop-id", 12, "--repository", "custom",
                "--condition-id", 10, "--condition-id", 12, "--condition-id", 10)
        result = self.run_ops(*args, "--auto-send-types", "1,2")
        self.assertEqual([entry["status"] for entry in result["items"]], ["verified", "verified"])
        self.assertEqual(self.updates[(3, 12)]["relation_ids"], ["1", 2])
        second = self.updates[(3, 10)]["biz_kb_qa_contents"][1]
        self.assertEqual((second["content_id"], second["enabled"], second["content"]), (201, False, "第二条"))
        self.assertEqual(result["items"][0]["after"]["contents"], {"100": [1, 2], "201": [1, 2]})
        clear = self.run_ops(*args, "--auto-send-types", "[]")["items"][0]
        self.assertEqual(clear["after"], {"auto_send_type": [], "contents": {"100": [], "201": []}})

    def test_auto_send_verify_each_row(self):
        for mode in ("incomplete", "renumber"):
            self.updates.clear()
            self.change = mode
            result = self.run_ops("qa-triggers", "--repository", "qa", "--condition-id", 10,
                                  "--shop-id", 12, "--auto-send-types", "2", code=1)
            self.assertEqual(result["items"][0]["status"], "unverified")

    def test_auto_send_lost_response_recheck_and_missing(self):
        self.change = "lost_response"
        out = self.run_ops("qa-triggers", "--repository", "qa", "--condition-id", 999,
                           "--condition-id", 10, "--shop-id", 12, "--auto-send-types", "2", code=1)
        self.assertEqual([r["status"] for r in out["items"]], ["not_found", "verified"])
        self.assertTrue(out["items"][1]["write_error"])
        self.assertEqual(len([c for c in self.calls if c[0] == "kb/updateCondition"]), 1)

    def test_auto_send_scope(self):
        out = self.run_ops("qa-triggers", "--shop-id", 12, "--condition-id", 10, "--auto-send-types", "2", code=1)
        self.assertEqual(out["items"][0]["status"], "ambiguous")
        self.run_ops("qa-triggers", "--shop-id", 12, "--data", "[]", "--auto-send-types", "1", code=2)
        self.assertFalse(self.updates)

    def test_batch_array(self):
        path = self.root / "tasks.json"
        path.write_text('[{"shop_id":12,"action":"qa-triggers","data":[{"a":1},{"b":2}]}]', encoding="utf8")
        result = self.run_ops("batch", "-f", path, "--preview")
        self.assertEqual(result["items"][0]["result"]["count"], 2)
        self.assertFalse(self.calls)
