"""所有样例均在临时目录生成。线上路径仅走共享客户端的模拟返回。"""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch, Mock
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fuke import cli
from fuke.addons._author_io import read_data, sheet_names, workbook
from fuke.addons._author_rules import derive_delivery_state
from fuke.addons._author_writing import RUBRICS


class Synthetic(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.client = Mock()
        self.client.select_shop.return_value = SimpleNamespace(id=71, name="模拟门店", platform="pdd")
        self.client._open.side_effect = AssertionError("测试不访问网络")
        api = patch("fuke.addons._assistant.client.API.call", side_effect=AssertionError("离线任务不应联网"))
        self.request = api.start()
        self.addCleanup(api.stop)
        patcher = patch("fuke.accounts.shop_client", return_value=self.client)
        self.connect = patcher.start()
        self.addCleanup(patcher.stop)
        guard = patch("fuke.state.Context.load", side_effect=AssertionError("不访问本机登录资料"))
        guard.start()
        self.addCleanup(guard.stop)

    def put(self, name, data):
        path = self.root / name
        path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def call(self, *argv, code=0):
        output = io.StringIO()
        with redirect_stdout(output):
            actual = cli.main(["author", *map(str, argv), "--json"])
        self.assertEqual(actual, code, output.getvalue())
        return json.loads(output.getvalue())


class Collection(Synthetic):
    def test_delivery(self):
        for values, expected in [
            ((7, 2, True), "unsent"), ((7, "人机协同", True), "sent"), ((10, None, False), "unsent"),
            ((0, "", None), "sent"), ((4, 3, True), "fallback"), ((8, None, None), "fallback"),
            ((3, 1, "true"), "sent"), ((8, 2, 0), "unsent"), ((99, 2, None), None),
            ((1, 1, True), "sent"), (("1", 1, "false"), "unsent"), ((1, 1, None), None),
            ((None, 3, False), None)]:
            with self.subTest(values=values):
                self.assertEqual(derive_delivery_state(*values), expected)

    def test_compact_delivery_and_old_material_unknown(self):
        self.request.side_effect = [{"total_count": 3, "list": [
            {"id": 1, "night_watch_mode": 1, "send_status": 1, "actually_sent": True, "last_question": "如何选码"},
            {"id": 2, "night_watch_mode": 1, "send_status": 3, "actually_sent": False, "last_question": "会偏大吗"},
            {"id": 3, "night_watch_mode": 1, "send_status": 1, "last_question": "想问尺码"}]}]
        out = self.call("collect", "--home", self.root, "--day", "2025-06-01", "--shop-id", 71)
        self.assertEqual(out["delivery_state_counts"], {"正常回复": 1, "未发送": 1, "无法判定": 1})
        self.assertEqual(out["blind_count"], 1)
        index = self.put("历史.json", [{"状态码": 1, "实际发送": True, "投递状态": "无法判定", "顾客原声": "如何选码"}])
        self.assertEqual(self.call("collect", index)["delivery_state_counts"], {"正常回复": 1})

    def test_diagnosis_material_keeps_delivery_and_generated_reply(self):
        records = [{"_source_id": "23", "_generated_reply": "示例生成回复", "_send_status": 3,
                    "_actually_sent": False, "发送状态": "未发送", "顾客原声": "快递送哪了"}]
        out = self.call("collect", self.put("未发送.json", {"records": records}))
        self.assertEqual(out["blind_count"], 1)
        self.assertEqual(out["records"][0]["投递状态"], "未发送")
        self.assertEqual(out["records"][0]["AI客服回复"], "示例生成回复")
        self.assertEqual(out["records"][0]["状态码"], 3)

    def test_group_questions_as_evidence_instead_of_prompt(self):
        phrases = ["这件尺码怎么选", "腰围是看哪里", "甲乙丙丁你能帮忙吗", "还有甲乙丙吗"]
        source = self.put("问题.txt", "\n".join(phrases))
        agents = self.call("draft", source)["agents"]
        self.assertEqual(len(agents), 2)
        self.assertEqual({a["name"] for a in agents}, {"尺码选择", "其他咨询"})
        self.assertEqual(sum(a["needs_review"] for a in agents), 1)
        self.assertEqual(set(q for a in agents for q in a["questions"]), set(phrases))
        for a in agents:
            self.assertEqual(len(a["row_keys"]), 2)
            for phrase in phrases:
                self.assertNotIn(phrase, a["prompt"])
                self.assertNotIn(phrase, a["description"])
                self.assertNotIn(phrase, a["name"])

    def test_explicit_intent_precedes_fallback(self):
        original = self.put("指定意图.json", {"records": [{"顾客原声": "请问尺码", "意图": "售前选品"}]})
        agent = self.call("draft", original)["agents"][0]
        self.assertEqual(agent["name"], "售前选品")
        self.assertFalse(agent["needs_review"])

    def test_two_roles_page_day_failure(self):
        def response(method, path, query, **kwargs):
            self.assertEqual((method, path), ("GET", "/deepTuning/getMsgList/71"))
            self.assertEqual(query["ai_mode"], 2)
            self.assertEqual(query["end_time"], query["start_time"])
            day = query["start_time"]
            page = query["page"]
            if day.endswith("02") and page == 2:
                raise ValueError("模拟中断")
            return {"total_count": 2, "list": [
                {"id": day + str(page), "last_question": "发什么快递", "send_status": 8}]}
        self.request.side_effect = response
        for role in ("admin", "center"):
            flags = ["--customer-id", 19] if role == "admin" else []
            out = self.call("collect", "--start", "2025-01-01", "--end", "2025-01-03", "--page-size", 1,
                            "--params", '{"ai_mode":2}', "--home", self.root, "--type", role, "--shop-id", 71,
                            "--profile", "模拟", "--env", "demo", *flags, code=1)
            self.assertEqual(out["blind_count"], 5)
            self.assertEqual(out["record_count"], 5)
            self.assertEqual(len(out["metadata"]["chunks"]), 3)
            self.assertIn("模拟中断", out["issues"][0])
            ctx, uid, owner = self.connect.call_args.args
            self.assertEqual((ctx.role, ctx.name, ctx.env), (role, "模拟", "demo"))
            self.assertEqual(uid, 19 if role == "admin" else None)
            self.client.select_shop.assert_called_with(None, None, 71)

    def test_online_read_only_details_partial(self):
        self.request.side_effect = [
            {"List": [{"id": "a"}, {"id": "b"}]},
            {"id": "a", "shop_id": 71, "name": "询价", "clues": "按表查价"},
            ValueError("模拟缺项")]
        out = self.call("agent-detail", "--home", self.root, "--shop", "模拟门店", code=1)
        self.assertEqual(out["details"][0]["clues"], "按表查价")
        self.assertIn("b", out["issues"][0])
        self.assertEqual(self.request.call_args_list[0].kwargs["query"], {"page": 0, "page_size": 0})
        self.assertTrue(all(c.args[0] == "GET" for c in self.request.call_args_list))

    def test_fetch_tables_by_table_id(self):
        self.request.side_effect = [
            {"list": [{"id": "t", "name": "手册"}]},
            {"headers": [{"header_name": "颜色"}]},
            {"count": 2, "cell_data": [{"cell_value": ["红"]}]},
            {"count": 2, "cell_data": [{"cell_value": ["蓝"]}]}]
        out = self.call("fetch-tables", "--home", self.root, "--shop-id", 71, "--page-size", 1)
        self.assertEqual(out["tables"][0]["cells"][1]["cell_value"], ["蓝"])
        self.assertEqual(self.request.call_args.args[1], "/tableKnowledge/getKnowledgeList/t")
        self.assertEqual(self.request.call_args.kwargs["query"]["page"], 2)

    def test_material_and_offline_draft(self):
        item = {"id": 3, "CreatedAt": "2025-01-03T16:00:00Z",
                "ai_params": json.dumps({"goods_info_list": [{"goods_name": "样品甲", "goods_c_id": "001"}],
                                         "message_history": [{"role": "user", "content": {"text": "甲款"}}]}),
                "result": json.dumps({"last_question": "多久发货", "result_text": "请稍等"}),
                "send_status": 7, "night_watch_mode": 2}
        inp = self.put("接待.json", [item, item, {"last_question": "价钱", "goods_params_id": "0012"}])
        result = self.call("collect", inp, "--product-id", "001", "--categories", self.put("类目.json", {"文具": ["样品"]}),
                           "--category", "文具", "--work-dir", self.root, "--xlsx", self.root / "接待.xlsx")
        self.connect.assert_not_called()
        self.assertEqual(result["focus"]["duplicates"], 1)
        self.assertEqual(result["records"][0]["问题时间"], "2025-01-04 00:00:00")
        self.assertEqual(result["records"][0]["买家对话"], "甲款")
        self.assertEqual(result["top_scenes"][0]["intent"], "发货时效")
        new = self.call("draft", result["files"]["material"], "--table-name", "货期", "--field", "预计发货")
        prompt = new["agents"][0]["prompt"]
        self.assertIn("六、引用表格", prompt)
        self.assertIn("##货期##", prompt)
        self.assertEqual(self.call("collect", "--from-records", result["files"]["records"], "--product", "无结果",
                                   code=1)["record_count"], 0)


class AgentAnalysis(Synthetic):
    def setUp(self):
        super().setUp()
        self.agents = self.put("A.json", {"agents": [
            {"name": "产品问答", "description": "挑选", "clues": "查询字段：“续航”+“配件型号”\n{业务属性@焦点商品名称}",
             "web_clues": '<span data-table-name="参数">表</span>', "products": ["样品"],
             "intents": [{"intent_name": "材质"}, {"intent_name": "有没有赠品"}, {"intent_name": "清洗"}]}]})
        self.table = self.put("表.json", {"tables": [{"name": "参数", "headers": ["型号", "续航时间", "材质"],
                    "cells": [{"cell_value": ["001", "0", ""]}, {"cell_value": ["001", "3", "纸"]}]}]})
        self.kb = self.root / "问答.xlsx"
        workbook(self.kb, {"导入模板": [["场景", "知识问题(必填)", "知识内容(必填)", "绑定商品 (选填)", "订单状态"],
                                      ["材质", "什么做的", "纸", "001", "未下单"], ["材质", "材料", "木", "002", "发货后"],
                                      ["活动", "会赠送吗", "以页面为准", "", ""]],
                           "关联Agent知识": [["场景", "知识内容"], ["安装", "问安装"]], "说明": [["说明"], ["无"]]})

    def test_kb_mapping_three_levels_and_conditions(self):
        out = self.call("locate", self.agents, "--kb", self.kb)
        self.assertEqual(out["kb_scene_count"], 3)
        self.assertEqual(len(out["kb_scenes"][0]["conditions"]), 2)
        self.assertEqual([i["status"] for i in out["mapping"]["agents"][0]["intents"]],
                         ["matched", "candidate", "unresolved"])
        self.assertEqual(out["mapping"]["coverage"]["安装"], [])
        self.assertEqual(out["agents"][0]["attributes"], ["焦点商品名称"])

    def test_snapshot(self):
        snapshot = self.put("合成.json", {"config": {"shop_id": 71}, "scenes": [
            {"id": 1, "title": "售后", "biz_kb_qa_conditions": [{"id": 2, "shop_id": 71,
             "biz_kb_qa_contents": [{"id": 3, "content": "【怎么退货】从订单页申请", "knowledge_type": 1}]}]}],
            "catalog_meta": {"is_v2": False}, "products": [], "categories": [], "csr_types": [], "csr_users": []})
        out = self.call("locate", "--kb", snapshot)
        self.assertEqual(out["kb_scenes"][0]["scene_name"], "售后")
        self.assertIn("怎么退货", out["kb_scenes"][0]["trigger"])

    def test_gap_direction_and_new_table(self):
        out = self.call("gap", self.agents, "--tables", self.table)
        t = out["tables"]["参数"]
        self.assertEqual(t["missing_cols"][0]["param_tag"], "配件型号")
        self.assertEqual(t["covered"][0]["hit_existing_col"], "续航时间")
        self.assertEqual(t["rows"][0][1], "0")
        out = self.call("gap", self.agents, "--xlsx", self.root / "补表.xlsx")
        self.assertIn("参数", out["dangling_refs"])
        self.assertEqual(read_data(out["xlsx"], "参数")[0]["商品名称"], "样品")

    def test_pack_with_semantic_mapping(self):
        mapping = {"agents": [{"agent_name": "产品问答", "intents": [
            {"intent_name": "礼物", "status": "matched", "matches": [
                {"kb_scene": "活动", "relation": "同义", "confidence": "high"}, {"kb_scene": "材质"}]},
            {"intent_name": "清洗", "status": "missing"}]}]}
        out = self.call("pack", self.agents, "--tables", self.table, "--kb", self.kb,
                        "--mapping", self.put("定位.json", mapping), "-o", self.root / "配置.xlsx")
        self.assertEqual(len(read_data(out["xlsx"], "意图定位明细")), 3)
        self.assertEqual(read_data(out["xlsx"], "Agent 配置")[0]["定位状态"], "有缺口")
        self.assertIn("配件型号", read_data(out["xlsx"], "参数")[0])
        self.assertIn("表格缺口清单", sheet_names(out["xlsx"]))
        with ZipFile(out["xlsx"]) as z:
            for part in z.namelist():
                ET.fromstring(z.read(part))

    def test_audit_fields_not_name(self):
        data = self.put("智能体.json", {"details": [{"name": "对比", "clues": "##参数##查询字段：型号、材质、续航时间",
                                               "broad": True}, {"name": "说明", "clues": "##参数##查询字段：型号"}]})
        records = self.put("接待.json", [{"问题": "什么材料做的"}])
        result = self.call("audit", data, "--records", records, "--tables", self.table, "--key", "型号",
                           "--aliases", self.put("别名.json", {"材质": ["材料"]}), "--work-dir", self.root)
        self.assertEqual(result["audit"]["columns"][0]["dedicated"], ["说明"])
        self.assertEqual(result["audit"]["columns"][2]["referenced"], ["对比"])
        self.assertTrue(result["audit"]["columns"][2]["possible_gap"])
        self.assertEqual(result["audit"]["columns"][2]["blank_rows"], [2])
        self.assertEqual(len(result["audit"]["problems"]), 1)
        self.assertIn("数据一致性", sheet_names(result["xlsx"]))

    def test_check_platform_and_negation(self):
        for platform, severity in [("京东", "ERROR"), ("新渠道", "WARN")]:
            out = self.call("check", "--text", "亲亲，您好。不要承诺到货时间。第一行最大功率。{业务属性@型号}",
                            "--platform", platform)
            self.assertEqual([i["severity"] for i in out["findings"]], [severity])
        result = self.call("check", "--text", "不得宣称治疗，然而这款保证有效。")
        self.assertEqual(result["findings"][0]["category"], "承诺类")

    def test_reason_conversion_and_scoring(self):
        path = self.put("推理.json", {"title": "漏发了", "steps": [{"check": "核对聊天中的凭证",
                        "branches": [{"when": "顾客尚未说明缺少哪件", "reply": "请问少了哪一件？"},
                                     {"when": "信息齐全", "messages": ["抱歉让您久等了。", "我请同事核对。"], "todo": True}]}]})
        legacy = self.call("reason", path, "--format", "legacy", "--todo", "{待办@默认}", "-o", self.root / "稿.txt")
        self.assertIn("{分隔符}", legacy["text"])
        new = self.call("reason", legacy["file"])
        self.assertEqual(new["blocks"][0]["warnings"], [])
        self.assertIn("[sep]我请同事核对。{待办@默认}”", new["text"])
        rated = self.call("check", self.put("评分.json", {"prompt": new["text"], "scores": RUBRICS["reason"]}))
        self.assertEqual(rated["checks"][0]["score"], 100)
        self.assertFalse(rated["findings"])

    def test_ambiguous_and_placeholders(self):
        self.assertTrue(self.call("reason", "--text", "【缺件】{推理}\n1. 核实\n- 回复：“{待办}”")["blocks"][0]["warnings"])
        check = self.call("check", "--text", "{{业务属性@型号}}")
        self.assertTrue(check["checks"][0]["notices"])
        self.assertIsNone(check["checks"][0]["score"])



class References(Synthetic):
    def setUp(self):
        super().setUp()
        self.source = self.put("资料.csv",
            "行业类目,二级类目,平台,知识库类型,场景,问题,回复内容,汇总近7日咨询量\n"
            "食品饮品,糕点,拼多多,问答知识库,物流,【什么时候发货/什么时候发货】,旧答案,9\n"
            "食品饮品,糕点,拼多多,问答知识库,物流,什么时候发货,不应继承,1\n"
            "食品饮品,糕点,拼多多,自定义知识库,咨询发票,怎么开票,旧答案,4\n"
            "食品饮品,饮品,拼多多,问答知识库,收货,我能拒收吗,旧答案,10\n"
            "食品饮品,糕点,京东,问答知识库,退款,怎么退款,旧答案,15\n"
            "食品饮品,,拼多多,问答知识库,快递,发什么快递,旧答案,23\n")
        self.scope = [self.source, "--category", "食品", "--platform", "pdd", "--subcategory", "糕点"]

    def test_ref_filter_and_facts(self):
        profile = self.put("资料卡.json", {"facts": {"shipping_time": "三个工作日"}})
        out = self.call("reference", *self.scope, "--shop-profile", profile, "--output-dir", self.root)
        self.assertEqual(out["counts"], {"问答知识库": 1, "自定义知识库": 1})
        self.assertNotIn("旧答案", str(out))
        qa = out["rows"][0]
        self.assertEqual(qa["问题"], "【什么时候发货】")
        self.assertIn("三个工作日", qa["回复内容"])
        self.assertEqual(qa["汇总近7日咨询量"], "9")
        self.assertTrue(out["rows"][1]["待补充店铺资料"])
        files = out["files"]
        self.assertEqual(sheet_names(files["template"]), ["店铺", "商品", "活动"])
        self.assertEqual(sheet_names(files["audit"]), ["审核清单", "使用说明", "待补充店铺资料"])
        self.assertEqual(len(read_data(files["audit"])[0]), 19)
        self.assertTrue(read_data(files["audit"], "待补充店铺资料"))
        self.assertEqual(len(read_data(files["template"])[0]), 8)
        self.assertEqual(len(read_data(files["问答知识库"])), 1)
        self.assertNotIn("旧答案", Path(files["问答知识库"]).read_text(encoding="utf-8-sig"))
        self.connect.assert_not_called()

    def test_blank_and_round_trip(self):
        result = self.call("qa", *self.scope, "--content-mode", "zero-source", "--output-dir", self.root)
        rows = read_data(result["files"]["audit"])
        self.assertTrue(all(not r["建议参考回复"] and not r["审核后答案"] for r in rows))
        rows[0].update({"审核状态": "通过", "审核后答案": "请查看当前订单的预计发货时间。"})
        rows.append({**rows[1], "审核状态": "通过"})
        edited = self.root / "审核后.xlsx"
        workbook(edited, {"审核清单": [list(rows[0])] + [list(r.values()) for r in rows]})
        out = self.call("import", edited, "--output-dir", self.root, code=1)
        self.assertEqual(out["count"], 1)
        self.assertEqual(len(out["skipped"]), 1)
        self.assertEqual(read_data(out["files"]["template"])[0]["问题"], rows[0]["问题"])
        self.assertIn("当前订单", Path(out["files"]["csv"]).read_text(encoding="utf-8-sig"))

    def test_broad_only_when_requested(self):
        scope = self.scope[:-1] + ["水果"]
        self.assertEqual(self.call("reference", *scope, code=1)["count"], 0)
        result = self.call("reference", *scope, "--match-mode", "broad")
        self.assertTrue(result["used_parent"])
        self.assertEqual(result["rows"][0]["问题"], "【发什么快递】")
        self.assertEqual(result["count"], 1)

    def test_no_unsolicited_general_or_category_examples(self):
        for category in ("食品", "3C数码配件", "图书"):
            out = self.call("reference", "--category", category, "--output-dir", self.root, code=1)
            self.assertEqual(out["rows"], [])
            self.assertNotIn("files", out)
            self.assertIn("--supplements", out["issues"][0])
        self.assertEqual(self.call("options")["options"], [])
        source = self.put("问题.txt", "我的商品怎么清洗")
        result = self.call("qa", source, "--category", "3C数码配件")
        self.assertEqual(result["counts"], {"问答知识库": 1})
        self.assertEqual(result["rows"][0]["来源类型"], "自备语料")
        self.connect.assert_not_called()

    def test_supplements_never_replace_user_questions(self):
        out = self.call("reference", *self.scope, "--supplements")
        self.assertEqual(out["counts"]["问答知识库"], 1)
        self.assertGreater(out["counts"]["自定义知识库"], 1)
        self.assertEqual(sum(row["来源类型"] == "自备语料" for row in out["rows"]), 2)
        self.assertTrue(all("示例" in row["来源类型"] for row in out["rows"] if row["来源类型"] != "自备语料"))

    def test_existing_kb_list_preserves_answers_and_separate_conditions(self):
        base = {"status": "matched", "shop_id": 9, "scene_id": 2, "question": "开票规则", "title": "开票"}
        rows = [{**base, "repository": repository, "condition_id": n, "content_id": 100 + n,
                 "item": {"content": f"【怎么开票】\n按规则 {n} 处理。"}}
                for n, repository in enumerate(("qa", "custom", "custom"), 1)]
        kb = self.put("现有知识.json", {"results": rows})
        result = self.call("reference", kb, "--output-dir", self.root)
        self.assertEqual(result["counts"], {"问答知识库": 1, "自定义知识库": 2})
        self.assertEqual({row["condition_id"] for row in result["rows"]}, {1, 2, 3})
        for row in result["rows"]:
            self.assertEqual(row["场景"], "开票规则")
            self.assertEqual(row["问题"], "【怎么开票】")
            self.assertEqual(row["回复内容"], f"按规则 {row['condition_id']} 处理。")
        imported = self.call("import", result["files"]["audit"], "--status", "待审核")
        self.assertEqual({row["content_id"] for row in imported["rows"]}, {"101", "102", "103"})
        blank = self.call("reference", kb, "--content-mode", "zero-source")
        self.assertTrue(all(row["回复内容"] == "" for row in blank["rows"]))
        self.assertNotIn("按规则", str(blank))
        self.connect.assert_not_called()

    def test_existing_custom_answer_without_header_and_import_columns(self):
        kb = self.put("自定义.json", {"results": [{"question": "如何选色", "repository": "custom",
                      "content_id": 44, "item": {"content": "以色号为准。"}}]})
        result = self.call("import", kb)["rows"][0]
        self.assertEqual(result["知识库类型"], "自定义知识库")
        self.assertEqual(result["回复内容"], "以色号为准。")
        self.assertEqual(result["content_id"], 44)
        edited = self.call("reference", kb)["rows"][0]
        self.assertEqual(edited["回复内容"], "以色号为准。")
        self.assertEqual(edited["问题"], "如何选色")
        csv = self.put("知识.csv", "知识问题(必填),知识内容(必填)\n颜色问题,以色号为准。")
        self.assertEqual(self.call("import", csv)["rows"][0]["回复内容"], "以色号为准。")

    def test_general_and_external(self):
        out = self.call("reference", "--category", "3C数码配件", "--supplements")
        self.assertTrue(all("排名" in r["来源类型"] for r in out["rows"]))
        self.assertIn("自定义知识库", out["counts"])
        options = self.call("options", self.source)
        self.assertTrue(any(r["subcategory"] == "饮品" for r in options["options"]))
        custom = self.put("演示.json", [{"平台": "新平台", "问题": "自选款式怎么配", "行业类目": "新类目"}])
        out = self.call("reference", custom, "--platform", "新平台", "--category", "新类目")
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["rows"][0]["回复内容"], "")

    def test_numeric_product_and_xml(self):
        path = self.root / "读写.xlsx"
        header = ["商品编号", "输入", "链接"]
        data = ["000123456789012345678", "=2+2", "https://example.invalid/item?a=1&b=2"]
        workbook(path, {"甲/乙": [header, data]})
        self.assertEqual(read_data(path), [dict(zip(header, data))])
        with ZipFile(path) as z:
            style = ET.fromstring(z.read("xl/styles.xml"))
            self.assertEqual(style.find(".//{*}left").get("style"), "thick")
            self.assertIsNone(ET.fromstring(z.read("xl/worksheets/sheet1.xml")).find(".//{*}f"))



class Handover(Synthetic):
    def test_agent_list(self):
        self.request.side_effect = [{"List": [{"id": "demo", "name": "测试智能体"}]}]
        out = self.call("list-agents", "--shop-id", 71, "--home", self.root)
        self.assertEqual(out["agents"][0]["id"], "demo")

    def test_gap_csv_without_inputs(self):
        out = self.call("gap", "--table-name", "纸品参数", "--field", "商品编号", "--field", "规格",
                        "--field", "适用笔型", "--csv-dir", self.root)
        self.assertEqual(Path(out["csv"]["纸品参数"]).read_text(encoding="utf-8-sig").strip(),
                         "商品编号,规格,适用笔型")

    def test_old_material_samples_by_product(self):
        rows = [{"关联商品": p, "顾客原声": "哪里申请售后", "投递状态": "未发送"}
                for p in ("甲", "甲", "甲", "乙", "丙")]
        self.put("material.json", {"material": {"full_records": rows}})
        result = self.call("prepare-material", "--work-dir", self.root, "--sample-size", 3,
                           "--blindspot-sample-size", 2, "--batch-size", 2)
        self.assertEqual(result["sample_counts"], {"sample": 3, "blindspot": 2})
        self.assertEqual(len(result["files"]["sample"]), 2)
        sample = [r["关联商品"] for f in result["files"]["sample"] for r in read_data(f)["records"]]
        self.assertEqual(sample, ["甲", "乙", "丙"])
        self.assertEqual(len(read_data(result["files"]["records"])["records"]), 5)
        self.connect.assert_not_called()

    def test_old_draft_and_switches(self):
        inp = self.put("旧稿.json", {"agent_name": "助理", "sections": [
                       {"key": "goal", "content": "选择合适规格"}, {"key": "role", "content": "选购顾问"}],
                       "related_goods": 1, "related_sku": 0})
        out = self.call("pack", inp, "--xlsx", self.root / "旧稿.xlsx")
        self.assertTrue(out["agents"][0]["prompt"].startswith("# 角色定位\n选购顾问"))
        self.assertEqual(read_data(out["xlsx"], "关联开关")[0]["关联规格"], "0")

    def test_facts_and_plain_list(self):
        question = self.put("问题.json", ["什么时候发货", "有发票吗"])
        profile = self.put("新店.json", {"facts": {"shipping_time": "付款后两天内发出。"}})
        out = self.call("reference", question, "--shop-profile", profile)
        self.assertEqual(out["count"], 2)
        self.assertTrue(any(r["回复内容"].startswith("付款后两天内发出。") for r in out["rows"]))

    def test_recover_middle_page_and_keep_others(self):
        self.request.side_effect = [{"total_count": 3, "list": [{"id": 1, "last_question": "多久能到"}]},
                                    ValueError("第二页失败"),
                                    {"total_count": 3, "list": [{"id": 3, "last_question": "何时发货"}]}]
        out = self.call("collect", "--home", self.root, "--day", "2025-05-01", "--page-size", 1, code=1)
        self.assertEqual([r["_source_id"] for r in out["records"]], ["1", "3"])
        self.assertIn("第二页失败", out["issues"][0])

    def test_documented_draft_with_csv(self):
        source = self.put("需求.json", {"agents": [{"name": "笔记本选纸", "tables": ["纸品参数"],
                          "fields": ["型号", "纸张克重", "适用笔型"], "products": ["演示本甲"]}]})
        out = self.call("draft", source, "--xlsx", self.root / "配置.xlsx", "--csv-dir", self.root,
                        "-o", self.root / "候选.json")
        self.assertEqual(read_data(out["csv"]["纸品参数"])[0]["商品名称"], "演示本甲")
        self.assertTrue(Path(out["xlsx"]).is_file())
        self.assertIn("纸张克重", read_data(out["file"])["agents"][0]["prompt"])

    def test_audit_spliced_fields(self):
        table = self.put("规格.csv", "型号,材质,长度\n甲,纸,0\n甲,纸,2\n")
        data = self.put("智能体.json", [{"name": "问参数", "clues": "##规格##查询字段：材质长度"}])
        out = self.call("matrix", data, "--tables", table, "-o", self.root / "对照.xlsx")
        self.assertIn("分隔符", str(out["checks"][0]["notices"]))
        self.assertIn("长度", str(out["audit"]["conflicts"]))
