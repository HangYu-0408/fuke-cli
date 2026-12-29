"""Offline contract tests for chat, never contact a real account or service."""
import contextlib
import io
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fuke.addons import chat
from fuke.knowledge.fuke_client import ApiError, Shop


class Demo:
    shop_warnings = []

    def __init__(self):
        self.calls = []
        self.respond = self.sample

    def select_shop(self, name, platform, shop_id):
        return Shop(7, "模拟店", "jd")

    def _request(self, method, path, *, query):
        self.calls.append((method, path, query))
        return {"code": 0, "data": self.respond(path, query)}

    @staticmethod
    def sample(path, q):
        if "record-detail" in path:
            return {**q, "token": "hidden", "question": "什么时候发货"}
        if "getMsgList" in path:
            return {"list": [{"shop_id": 7, "request_id": "r1", "c_code": "a"}]}
        if "customer-record-list" in path:
            if q["c_code"] == "b":
                return [{"id": 1, "content": "你好"}]
            return {"list": [{"message_id": "2", "direction": 2, "content": "今天", "m_time": 101},
                             {"message_id": "1", "direction": 1,
                              "content": json.dumps({"info": {"text": "什么时候发货"}}), "m_time": 100}],
                    "has_more": False}
        return [{"c_code": code} for code in {1: ["a", "b"], 2: ["b", "c"], 3: []}[q["page"]]]


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.client = Demo()
        context = patch.object(chat, "Context", side_effect=lambda args: args)
        client = patch.object(chat, "shop_client", return_value=self.client)
        self.context, self.login = context.start(), client.start()
        self.addCleanup(client.stop)
        self.addCleanup(context.stop)

    def cli(self, *args, data=None, code=0):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), patch("sys.stdin", io.StringIO(json.dumps(data))):
            status = chat.main([*args, "--json", *(["--input", "-"] if data is not None else [])])
        self.assertEqual(status, code, buf.getvalue())
        return json.loads(buf.getvalue())

    def test_records_two_identities(self):
        for role in ("center", "admin"):
            customer = ["--customer-id", "8"] if role == "admin" else []
            result = self.cli("records", "--day", "2026-01-01", "--keyword", "发货",
                              "--profile", "demo", "--role", role, "--base-url", "https://unit.invalid/v2",
                              "--api-version", "v3", "--params", '{"score_min":50}', *customer)
            ctx, uid, owner = self.login.call_args.args
            self.assertEqual((ctx.profile, ctx.role, ctx.base_url, ctx.api_version),
                             ("demo", role, "https://unit.invalid/v2", "v3"))
            self.assertEqual(uid, 8 if role == "admin" else None)
            self.assertIsNone(owner)
            method, path, params = self.client.calls[-1]
            self.assertEqual((method, path), ("GET", "/deepTuning/getMsgList/7"))
            self.assertEqual((params["start_time"], params["end_time"], params["key_words"], params["score_min"]),
                             ("2026-01-01", "2026-01-01", "发货", 50))
            self.assertEqual(result["records"][0]["request_id"], "r1")

    def test_detail(self):
        result = self.cli("detail", "--request-id", "r1")
        self.assertEqual(self.client.calls, [("GET", "/user-robot-message/record-detail",
                                              {"shop_id": 7, "request_id": "r1"})])
        self.assertNotIn("token", result["detail"])
        self.client.respond = lambda path, q: {**q, "shop_id": 9}
        self.assertIn("不符", self.cli("detail", "--request-id", "r1", code=2)["message"])

    def test_sessions_overlap_and_date(self):
        result = self.cli("sessions", "--start", "2026-01-02", "--end", "2026-01-03", "--env", "demo",
                          "--page-size", "2", "--params", '{"mode":3}')
        self.assertEqual(self.login.call_args.args[0].env, "demo")
        self.assertEqual([r["session_id"] for r in result["sessions"]], ["a", "b", "c"])
        self.assertEqual(len(self.client.calls), 3)
        method, path, query = self.client.calls[0]
        self.assertEqual((method, path), ("GET", "/user-robot-message/record-list/7"))
        first = datetime(2026, 1, 1, 16, tzinfo=timezone.utc).timestamp()
        self.assertEqual((query["mode"], query["platform"], query["start_time"], query["end_time"]),
                         (3, "jd", first, first + 172799))

    def test_direct_messages(self):
        out = self.cli("messages", "--c-code", "a", "--message-params", '{"extra":1}')
        self.assertEqual(len(self.client.calls), 1)
        _, path, query = self.client.calls[0]
        self.assertEqual((path, query["c_code"], query["extra"]), ("/user-robot-message/customer-record-list/7", "a", 1))
        self.assertEqual([m["text"] for m in out["sessions"][0]["messages"]], ["什么时候发货", "今天"])

    def test_search_preserves_context(self):
        out = self.cli("search", "-q", "发货", "--page", "1")
        self.assertEqual([s["c_code"] for s in out["sessions"]], ["a"])
        self.assertEqual(out["sessions"][0]["messages"][1]["content"], "今天")
        self.assertEqual(len(self.client.calls), 3)
        self.assertTrue(all(q["key_words"] == "" and m == "GET" for m, _, q in self.client.calls))

    def test_partial_messages(self):
        def partial(path, q):
            if q["c_code"] == "b":
                raise ApiError("限频", status=429)
            return [{"content": "原文"}, {"c_code": "b", "content": "不要合并"}]
        self.client.respond = partial
        out = self.cli("messages", "--session-id", "a", "--session-id", "b", code=1)
        self.assertEqual(out["status"], "partial")
        self.assertFalse(out["sessions"][0]["messages_complete"])
        self.assertEqual(len(out["sessions"][0]["messages"]), 1)
        self.assertIn("429", out["issues"][-1])

    def test_short_pages_continue_by_total_or_has_more(self):
        def paged(path, q):
            index = q["page"]
            self.assertLessEqual(index, 2)
            if "getMsgList" in path:
                return {"total_count": 2, "list": [{"request_id": str(index)}]}
            return {"has_more": index == 1, "list": [{"message_id": index, "content": str(index)}]}
        self.client.respond = paged
        self.assertEqual(self.cli("records")["count"], 2)
        self.assertEqual(len(self.cli("messages", "--session-id", "a")["sessions"][0]["messages"]), 2)
        self.assertEqual([q["page"] for _, _, q in self.client.calls], [1, 2, 1, 2])

    def test_last_full_page_and_requested_page_only(self):
        self.client.respond = lambda p, q: {"total_count": 2, "list": [{"c_code": "a"}, {"c_code": "b"}]}
        self.assertEqual(self.cli("sessions", "--page-size", "2")["count"], 2)
        self.assertEqual(len(self.client.calls), 1)
        self.client.respond = lambda p, q: {"has_more": True, "list": [{"request_id": "x"}]}
        self.assertEqual(self.cli("records", "--page", "3")["count"], 1)
        self.assertEqual([q["page"] for _, _, q in self.client.calls], [1, 3])

    def test_deep_tuning_total_can_be_capped(self):
        def capped(path, q):
            self.assertLessEqual(q["page"], 2)
            return {"list": [{"request_id": str(q["page"])}], "total_count": 1,
                    **({"has_more": False} if q["page"] == 2 else {})}
        self.client.respond = capped
        self.assertEqual(self.cli("records", "--page-size", "1")["count"], 2)
        self.assertEqual(len(self.client.calls), 2)

    def test_repeat_page_and_empty(self):
        self.client.respond = lambda p, q: {"list": None, "total_count": 0}
        self.assertEqual(self.cli("sessions")["count"], 0)
        self.client.respond = lambda p, q: {"list": [{"c_code": "a"}], "page_size": 1}
        out = self.cli("sessions", code=1)
        self.assertIn("重复页", out["issues"][0])
        self.assertEqual(out["count"], 1)

    def test_offline(self):
        obj = {"metadata": {"shop_id": 7}, "records": [{"request_id": "a", "question": "发货",
                "created_at": "2026-01-01T18:00:00Z"}, {"request_id": "b", "question": "退货"}]}
        out = self.cli("records", "--date", "2026-01-02", "-q", "发货", data=obj)
        self.assertEqual(out["count"], 1)
        detail = self.cli("detail", "--request-id", "a", data=out)
        self.assertEqual(detail["detail"]["question"], "发货")
        rows = [{"c_code": "a", "content": name, "shop_id": shop} for name, shop in
                (("发货", 7), ("今天", 7), ("另一家", 8))]
        out = self.cli("search", "-q", "发货", data=rows)
        self.assertEqual(out["count"], 1)
        self.assertEqual([m["text"] for m in out["sessions"][0]["messages"]], ["发货", "今天"])
        self.assertEqual(self.cli("messages", "--session-id", "a", data=out)["count"], 1)
        self.context.assert_not_called()
        self.login.assert_not_called()

    def test_local_date_and_incomplete_history(self):
        obj = {"status": "partial", "issues": ["日期可能不全"], "metadata": {"shop_id": 7},
               "sessions": [{"session_id": "a", "messages": [
                   {"content": "今天", "m_time": "2026-01-01T17:00:00Z"},
                   {"content": "明天", "m_time": "2026-01-02T17:00:00Z"},
                   {"content": "另一家", "m_time": "2026-01-01T17:00:00Z", "shop_id": 8}]}]}
        out = self.cli("messages", "--date", "2026-01-02", data=obj, code=1)
        self.assertEqual([m["text"] for m in out["sessions"][0]["messages"]], ["今天"])
        self.assertEqual(len(out["issues"]), 2)
        self.assertEqual(self.cli("sessions", "--date", "2026-01-02", data=out, code=1)["count"], 1)
        self.login.assert_not_called()

    def test_file_round_trip_and_failed_save(self):
        data = [{"request_id": "r1", "question": "有货吗"}]
        with patch.object(chat, "save_json") as save:
            out = self.cli("records", "-o", "example.json", data=data)
            self.assertEqual((out["file"], out["count"]), ("example.json", 1))
            self.assertNotIn("records", out)
            self.assertEqual(save.call_args.args[1]["records"], data)
            save.side_effect = OSError("模拟失败")
            out = self.cli("records", "-o", "example.json", data=data, code=1)
            self.assertEqual(out["records"], data)
            self.assertIn("模拟失败", out["issues"][0])

    def test_empty_and_failed_input_are_distinct(self):
        self.assertEqual(self.cli("messages", data={"messages": []})["count"], 0)
        self.assertEqual(self.cli("records", data={"status": "error", "message": "失败"}, code=2)["message"], "失败")
        self.login.assert_not_called()
