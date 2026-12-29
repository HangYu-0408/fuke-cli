"""Synthetic knowledge, message formatting, order conditions and diagnostic cases."""
import unittest

from fuke.addons._intake.conditions import build_condition, condition_signature, options, products
from fuke.addons._intake.knowledge import render
from fuke.addons._intake.service import checked, Uncertain
from fuke.knowledge.common import ExportError


class Knowledge(unittest.TestCase):
    def test_plain_qa_is_not_rewritten(self):
        payload, advice = render("【合成问法】\r\n测试 < & >")
        self.assertEqual(payload["content"], "【合成问法】\n测试 < & >")
        self.assertIn("<br>测试 &lt; &amp; &gt;", payload["web_content"])
        self.assertEqual(payload["knowledge_type"], 1)
        self.assertFalse(advice)

    def test_separate_question_answer(self):
        payload, _ = render({"question": "问句", "answer": "答句"})
        self.assertEqual(payload["content"], "【问句】答句")

    def test_immediate_todo(self):
        payload, advice = render({"content": "【合成问】{待办}请稍等，我来核实一下。", "human_handling": "required"})
        self.assertFalse(advice)
        self.assertIn("{待办@默认}", payload["content"])
        self.assertEqual(payload["todo_plan_id"], "default_todo")
        self.assertEqual(payload["tag_meta"][0]["type"], "todo")
        self.assertIn('data-tag-type="todo"', payload["web_content"])

    def test_reasoning_nested_todo(self):
        branch = '  - 回复：“收到啦[sep]我帮您核实一下{待办}”'
        content = "【测试帮助】{推理}\n1.查看聊天中的测试资料。\n- 若信息不足，追问缺失的资料。\n- 若资料齐全：\n" + branch
        payload, advice = render({"kind": "reasoning", "content": content, "todo_branches": [branch],
                                  "human_handling": "conditional"})
        self.assertEqual(advice, [])
        self.assertEqual(payload["knowledge_type"], 2)
        self.assertEqual(payload["content_mode"], 1)
        self.assertIn("&nbsp;&nbsp;- ", payload["web_content"])
        self.assertIn("[sep]", payload["web_content"])
        self.assertEqual([v["type"] for v in payload["tag_meta"]], ["reasoning", "todo"])

    def test_infer_reasoning_and_preserve_dynamic_messages(self):
        payload, _ = render({"kind": "reasoning", "content": "【合成问】\n1.查看聊天资料。\n- 按资料组织回复，以[sep]分隔。"})
        self.assertTrue(payload["content"].startswith("【合成问】{推理}\n"))
        self.assertEqual(payload["tag_meta"], [{"type": "reasoning", "name": "推理"}])

    def test_second_bracket_splits_on_backend(self):
        with self.assertRaisesRegex(ValueError, "拆"):
            render("【测试】请点【按钮】")

    def test_empty_answer(self):
        with self.assertRaisesRegex(ValueError, "缺少"):
            render("【合成问】{待办}")

    def test_long_qa_warns_without_truncating(self):
        text = "【测试】" + "合成文字" * 100
        payload, advice = render(text)
        self.assertEqual(payload["content"], text)
        self.assertTrue(advice)

    def test_overrides_original_default(self):
        payload, _ = render({"content": "【合成问】答", "fields": {"auto_send_types": [5], "content_mode": 6}})
        self.assertEqual(payload["auto_send_types"], [5])
        self.assertEqual(payload["content_mode"], 6)

    def test_policy_inquiry_no_todo(self):
        _, advice = render("【合成问】这类测试可以申请退款。")
        self.assertFalse(advice)

    def test_no_unsupported_operations_in_suggestions(self):
        for body in ("确认库存状态", "若已发货", "修改收货地址", "不能读取订单明细", "若库存充足"):
            with self.subTest(body=body):
                _, advice = render(f"【合成问】{{推理}}\n1.{body}。\n- 回复：“测试”")
                self.assertTrue(advice)

    def test_waiting_promise_is_detected(self):
        for text in ("【测试】{待办}已经为您退款", "【测试】{待办}这次运费由我们承担",
                     "【测试】{推理}\n1.查看聊天中的信息。\n- 回复：“我们会补发[sep]请稍等{待办}”"):
            with self.subTest(text=text):
                _, advice = render(text)
                self.assertIn("承诺", " ".join(advice))

    def test_pending_refund_inquiry_no_promise(self):
        _, advice = render("【合成问】{待办}我帮您看一下退款进度，请稍等。")
        self.assertFalse(advice)

    def test_unbound_todo(self):
        _, advice = render({"content": "【合成问】{推理}\n1.查看聊天。\n- 回复：“请稍等{待办}”",
                            "todo_branches": ["{待办}"]})
        self.assertIn("分支", " ".join(advice))

    def test_fixed_reply_todo_outside_quotes(self):
        _, advice = render("【合成问】{推理}\n1.查看聊天。\n- 回复：“请稍等”{待办}")
        self.assertIn("引号", " ".join(advice))

    def test_bad_message_separator(self):
        for message in ("[sep]测试", "测试[sep]", "测试[SEP]文本", "甲[sep][sep]乙", "甲{待办}[sep]乙"):
            with self.subTest(message=message):
                _, advice = render(f"【合成问】{{推理}}\n1.读取聊天资料。\n- 回复：“{message}”")
                self.assertTrue(advice)

    def test_sibling_branches_are_not_consecutive(self):
        _, advice = render("【合成问】{推理}\n1.判断顾客的问题。\n- 若顾客问甲，回复：“甲”\n- 若顾客问乙，回复：“乙”")
        self.assertFalse(advice)

    def test_bad_hierarchy(self):
        for tree in ("1.政策一", "1.步骤\n   - 回复：“测试”", "- 孤立分支", "2.步骤\n- 回复：“测试”",
                     "1.步骤\n- **加粗**", "1.步骤\n- 回复：未加引号", "1.步骤\n- 只有条件：",
                     "1.步骤\n- 回复：“甲”\n- 回复：“乙”"):
            with self.subTest(tree=tree):
                _, advice = render("【合成问】{推理}\n" + tree)
                self.assertTrue(advice)


class Conditions(unittest.TestCase):
    def test_platform_aliases(self):
        taobao = options("天猫")
        self.assertIn(3, [s["id"] for s in taobao[0]["states"]])
        self.assertNotIn(3, [s["id"] for s in options("抖店")[0]["states"]])

    def test_sub_state_subset(self):
        c = build_condition(1, "taobao", {"order_stages": "售后", "order_sub_states": [9, 8, 7]}, {})
        self.assertEqual(c["sub_order_type_list"], [9, 8, 7])
        self.assertEqual(c["order_relation_type_list"], [4])

    def test_sub_state_alone(self):
        c = build_condition(1, "pdd", {"order_sub_states": ["待发货", "待签收"]}, {})
        self.assertEqual(c["order_relation_type_list"], [2, 3])
        self.assertEqual(c["sub_order_type_list"], [4, 6])

    def test_future_platform_and_status(self):
        c = build_condition(3, "test", {"order_stages": [101], "order_sub_states": [102],
                                         "fields": {"future_setting": "synthetic"}}, {})
        self.assertEqual(c["future_setting"], "synthetic")
        self.assertEqual(c["sub_order_type_list"], [102])

    def test_normalization_and_id_order(self):
        c = build_condition(2, "taobao", {"order_stages": ["售前", "发货前"]}, {})
        other = {**c, "csr_type": 0, "timeliness_id": 0, "order_relation_type_list": [2, 1]}
        self.assertEqual(condition_signature(c), condition_signature(other))

    def test_partial_platform_binding(self):
        c = build_condition(2, "pdd", {"order_stages": ["售前"], "product_ids": "A、B"}, {"A": 102, "B": 99})
        self.assertEqual(c["relation_ids"], [99, 102])
        self.assertEqual(c["merchant_relation_type"], 1)

    def test_product_ids_preserve_leading_zeroes(self):
        self.assertEqual(products("001，002 001;AB"), ["001", "002", "AB"])

    def test_product_binding_unresolved(self):
        with self.assertRaisesRegex(ValueError, "待解析"):
            build_condition(1, "jd", {"product_ids": ["X"]}, {})

    def test_product_mapping_conflict(self):
        with self.assertRaisesRegex(ValueError, "重复"):
            build_condition(1, "jd", {"product_ids": ["X", "Y"]}, {"X": 7, "Y": 7})


class Responses(unittest.TestCase):
    def test_bad_second_success_marker(self):
        with self.assertRaises(ExportError):
            checked({"status_code": 200, "code": 403}, True)

    def test_unconfirmed_write(self):
        for response in (None, [], {}, {"status_code": 503}):
            with self.subTest(response=response), self.assertRaises(Uncertain):
                checked(response, True)

    def test_zero_equivalent_id_success(self):
        self.assertEqual(checked({"code": "0", "data": {"eq_condition_id": 0}}, True)["eq_condition_id"], 0)


class SingleRequest(unittest.TestCase):
    """Exercise the real request builder with a local in-memory response only."""
    def setUp(self):
        from unittest.mock import Mock
        from uuid import uuid4
        from fuke.addons._intake.service import IntakeClient
        self.client = IntakeClient("https://synthetic.invalid/api/v9")
        self.client._open = Mock()
        self.client._token = uuid4().hex

    def test_json_body_and_path(self):
        import json
        from io import BytesIO
        self.client._open.return_value = BytesIO(b'{"code":0,"data":31}')
        body = {"shop_id": 21, "question": "合成问句"}
        reply = self.client._request("POST", "/kb/addKeywordKBQa", body=body)
        self.assertEqual(reply["data"], 31)
        request = self.client._open.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/api/v9/kb/addKeywordKBQa"))
        self.assertEqual(json.loads(request.data), body)
        self.assertEqual(request.get_method(), "POST")

    def test_single_attempt_on_timeout(self):
        self.client._open.side_effect = TimeoutError()
        with self.assertRaises(Uncertain):
            self.client._request("POST", "/kb/addCondition", body={})
        self.assertEqual(self.client._open.call_count, 1)

    def test_single_attempt_on_bad_reply(self):
        from io import BytesIO
        self.client._open.return_value = BytesIO(b'{"incomplete":')
        with self.assertRaises(Uncertain):
            self.client._request("POST", "/kb/updateCondition", body={})
        self.assertEqual(self.client._open.call_count, 1)

    def test_http_rejection_no_replay(self):
        from urllib.error import HTTPError
        self.client._open.side_effect = HTTPError("https://synthetic.invalid", 403, "synthetic", {}, None)
        with self.assertRaisesRegex(ExportError, "403"):
            self.client._request("POST", "/kb/addCondition", body={})
        self.assertEqual(self.client._open.call_count, 1)

    def test_no_session(self):
        self.client._token = None
        with self.assertRaisesRegex(ExportError, "登录"):
            self.client._request("POST", "/kb/addCondition", body={})
        self.client._open.assert_not_called()

    def test_read_uses_shared_transport(self):
        from io import BytesIO
        self.client._open.return_value = BytesIO(b'{"status_code":200,"data":{"total":0,"list":null}}')
        result = self.client._request("POST", "/kb/getData", body={"shop_id": 21})
        self.assertEqual(result["data"]["total"], 0)
        self.assertEqual(self.client._calls, 1)
