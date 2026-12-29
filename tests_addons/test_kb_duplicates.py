"""Knowledge review by category using synthetic scenes only."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fuke.addons import kb
from fuke.knowledge.fuke_client import Shop

SAMPLE = Path(__file__).resolve().parents[1] / "docs" / "examples" / "snapshot.json"


def sheet_rows(package, n):
    sheet = ET.fromstring(package.read(f"xl/worksheets/sheet{n}.xml"))
    return [["".join(c.itertext()) for c in row] for row in sheet.findall(".//{*}row")]


class KnowledgeDuplicatesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = json.loads(SAMPLE.read_text("utf-8"))
        qa = self.data["scenes"][0]
        qa.update(kb_category_id=10, title="能拆开卖吗", kb_category_name="商品购买")
        condition = qa["biz_kb_qa_conditions"][0]
        condition.update(relation_sku_ids=[44], csr_ids=[8], csr_names=["售前组"],
                         timeliness_type=1, timeliness_id=42, biz_kb_qa_timeliness={"name": "促销期"})
        condition["biz_kb_qa_content_v2s"] = [dict(id=111, content="【单卖】支持单买", knowledge_type=1)]
        other = deepcopy(qa)
        other.update(id=2, title="可否单卖", category_id="10")
        del other["kb_category_id"]
        other["biz_kb_qa_conditions"][0].update(id=12, biz_kb_qa_content_v2s=[
            dict(id=113, content="【拆开购买】仅售套装"), dict(id=114, content="旧答", enabled=False)])
        single = deepcopy(qa)
        single.update(id=3, kb_category_id=20)
        single["biz_kb_qa_conditions"][0].update(id=13, biz_kb_qa_content_v2s=[dict(id=115, content="包邮")])
        self.data["scenes"] += [other, single]
        self.data["custom_scenes"][0].update(kb_category_id=10)
        self.snapshot = self.root / "snapshot.json"
        self.snapshot.write_text(json.dumps(self.data), "utf-8")
        auth = patch.object(kb, "shop_client", side_effect=AssertionError("unexpected login"))
        self.auth = auth.start()
        self.addCleanup(auth.stop)

    def call(self, *args, status=0):
        output = io.StringIO()
        with redirect_stdout(output):
            code = kb.main(["duplicates", "--home", str(self.root), *map(str, args)])
        self.assertEqual(code, status, output.getvalue())
        return json.loads(output.getvalue())

    def test_cross_scene_candidates_keep_condition_and_separate_libraries(self):
        result = self.call("--snapshot", self.snapshot)
        self.assertEqual(result["summary"], dict(scanned=5, candidate_groups=2, candidate_items=4))
        qa, custom = result["groups"]
        self.assertEqual((qa["kind"], qa["repository"], qa["category_id"]), ("candidate", "qa", 10))
        self.assertEqual([item["title"] for item in qa["items"]], ["能拆开卖吗", "可否单卖"])
        one, two = qa["items"]
        self.assertEqual((one["condition_id"], two["condition_id"]), (11, 12))
        self.assertEqual((one["scene_id"], two["scene_id"]), (1, 2))
        self.assertEqual((one["question"], two["question"]), ("单卖", "拆开购买"))
        self.assertIn("未付款", one["order_status"])
        self.assertEqual(one["condition"]["relation_sku_ids"], [44])
        self.assertEqual(one["condition"]["csr_names"], ["售前组"])
        self.assertEqual(one["condition"]["timeliness_id"], 42)
        self.assertEqual(custom["repository"], "custom")
        self.assertEqual(custom["items"][1]["type"], "Agent")
        self.assertEqual([i["ref"] for group in result["groups"] for i in group["items"]], [1, 2, 3, 4])

    def test_several_conditions_one_scene_only_available_repository(self):
        first, second, _ = self.data["scenes"]
        first["biz_kb_qa_conditions"].append(second["biz_kb_qa_conditions"][0])
        first["biz_kb_qa_conditions"][1].update(order_relation_type_list=[4], sub_order_type_list=[12])
        self.data.update(collected_repositories=["qa"], scenes=[first])
        del self.data["custom_scenes"], self.data["custom_catalog_meta"]
        self.snapshot.write_text(json.dumps(self.data), "utf-8")
        result = self.call("--snapshot", self.snapshot, "--include-disabled")
        a, b, c = result["groups"][0]["items"]
        self.assertIn("售前", a["order_status"])
        self.assertEqual(b["order_status"], "售后 / 退款成功")
        self.assertFalse(c["enabled"])
        self.assertEqual(result["groups"][0]["kind"], "candidate")
        failed = self.call("--snapshot", self.snapshot, "--repository", "custom", status=2)
        self.assertIn("未采集", failed["errors"][0]["message"])

    def test_category_filter_excludes_singletons(self):
        got = self.call("--snapshot", self.snapshot, "--category-id", 20)
        self.assertEqual(got["summary"], dict(scanned=1, candidate_groups=0, candidate_items=0))

    def test_mocked_client_only_reads_catalog_and_keeps_partial_results(self):
        self.auth.side_effect = None
        client = Mock()
        self.auth.return_value = client
        client.select_shop.side_effect = lambda _, __, sid: Shop(sid, f"示例{sid}", "pdd")
        with patch("fuke.addons._kb_engine._read_catalog", side_effect=[
                (self.data["scenes"], {"is_v2": True}), ValueError("该库暂不可读"),
                (self.data["scenes"], {"is_v2": True}), ([], {})]) as read:
            result = self.call("--shop-id", 101, "--shop-id", 202, status=1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([g["shop_id"] for g in result["groups"]], [101, 202])
        self.assertEqual([c.args[-1] for c in read.call_args_list], [1, 3, 1, 3])
        self.assertEqual([c[0] for c in client.method_calls], ["select_shop", "select_shop"])
        self.assertEqual(result["errors"][0]["repository"], "custom")

    def test_reference_workbook_preserves_content_and_classification(self):
        candidates = self.root / "候选.json"
        self.call("--snapshot", self.snapshot, "--out", candidates)
        judged = self.root / "判定.json"
        judged.write_text(json.dumps([
            {"kind": "冲突", "refs": [1, 2], "reason": "同一套装单卖口径相反"},
            {"category_id": 99, "reason": "同义", "items": [
                {"id": 101, "title": "怎么退", "content": "原路退"},
                {"id": 102, "title": "退款退到哪", "content": "原路退"}]}]), "utf-8-sig")
        out = self.root / "复核.xlsx"
        result = self.call("--candidates", candidates, "--items-file", judged, "--out", out)
        self.assertEqual(result["summary"], dict(duplicate_items=2, conflict_items=2, other_items=0))
        with ZipFile(out) as package:
            self.assertEqual([s.get("name") for s in ET.fromstring(package.read("xl/workbook.xml"))
                              .findall(".//{*}sheet")], ["重复清单", "互搏冲突"])
            self.assertIn("原路退", sheet_rows(package, 1)[1])
            headings, first, second = sheet_rows(package, 2)
            row = dict(zip(headings, first))
            self.assertEqual(row["判定依据"], "同一套装单卖口径相反")
            self.assertEqual(row["知识编号"], "111")
            self.assertEqual(row["时效"], "促销期")
            self.assertEqual(row["限定客服"], "售前组")
            self.assertIn("【拆开购买】仅售套装", second)
            style = ET.fromstring(package.read("xl/styles.xml"))
            self.assertEqual({e.get("style") for e in style.findall(".//{*}border/*[@style]")}, {"thick"})
            self.assertEqual([e.get("fillId") for e in style.find("{*}cellXfs")][:2], ["0", "2"])
            self.assertIsNotNone(style.find("{*}fonts")[1].find("{*}b"))
            self.assertTrue(all(e.get("horizontal") == e.get("vertical") == "center"
                                for e in style.findall(".//{*}alignment")))

    def test_raw_candidate_workbook_has_no_verdict(self):
        candidates = self.root / "候选.json"
        self.call("--snapshot", SAMPLE, "--out", candidates)
        out = self.root / "原文.xlsx"
        self.call("--candidates", candidates, "--out", out)
        with ZipFile(out) as package:
            self.assertEqual([s.get("name") for s in ET.fromstring(package.read("xl/workbook.xml"))
                              .findall(".//{*}sheet")], ["待判定"])
            self.assertEqual(len(sheet_rows(package, 1)), 5)

    def test_inline_legacy_and_partial_result_do_not_require_login(self):
        groups = [{"kind": "互搏", "items": [{"id": 7, "title": "保修", "content": "无"},
                                          {"id": 8, "title": "质保", "content": "一年"}]},
                  {"kind": "不重复", "items": [{"title": "不同条件"}]}, {"kind": "重复", "refs": [100]}]
        result = self.call("--items", json.dumps(groups), status=1)
        self.assertEqual(result["summary"], dict(duplicate_items=0, conflict_items=2, other_items=1))
        self.assertEqual(len(result["errors"]), 1)
        self.auth.assert_not_called()


if __name__ == "__main__":
    unittest.main()
