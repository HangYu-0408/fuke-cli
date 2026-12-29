"""Offline tests adapted from the original goods, resolve, videos and workbook cases."""
import base64
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fuke.addons import goods, init
from fuke.addons._init_workbook import HEADERS, NS, QUESTIONS
from fuke.cli import main


class CommandCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def file(self, name, obj):
        path = self.root / name
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8-sig")
        return path

    def call(self, *args, code=0):
        stream = StringIO()
        with redirect_stdout(stream):
            actual = main([str(s) for s in args] + ["--json"])
        self.assertEqual(actual, code, stream.getvalue())
        return json.loads(stream.getvalue())


class EntryTests(unittest.TestCase):
    def test_entrypoints_help_and_error_return_integers(self):
        for module in (init, goods):
            with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()):
                self.assertEqual(module.main(["--help"]), 0)
                self.assertIn("--json", out.getvalue())
                self.assertEqual(module.main(["missing"]), 1)


class WorkbookTests(CommandCase):
    def test_original_is_blank_and_rows_keep_provenance(self):
        dest = self.root / "空表.xlsx"
        output = self.call("init", "template", "--out", dest)
        self.assertEqual(output["rows"], 41)
        raw = dest.read_bytes()
        intake = self.call("init", "read", "--input", dest)
        self.assertEqual(intake["source_sha256"], sha256(raw).hexdigest())
        self.assertEqual([r["question"] for r in intake["items"]], QUESTIONS)
        self.assertEqual(intake["items"][21]["question"], "商品产地是哪里？")
        self.assertTrue(all(r["status"] == "unfilled" for r in intake["items"]))
        self.assertEqual(intake["items"][8]["cells"]["业务逻辑"], "B10")
        with ZipFile(dest) as book:
            for part in book.namelist():
                ET.fromstring(book.read(part))
            styles = ET.fromstring(book.read("xl/styles.xml"))
            self.assertEqual(len(styles.findall('.//*[@style="thick"]')), 4)
            self.assertEqual(len(styles.findall('.//*[@horizontal="center"]')), 2)
            self.assertIsNotNone(styles.find(".//s:b", NS))
            self.assertEqual([xf.get("fillId") for xf in styles.findall("s:cellXfs/s:xf", NS)], ["0", "2", "0"])
        self.assertEqual(raw, dest.read_bytes())

    def test_existing_workbook_and_question_list(self):
        root = Path(__file__).resolve().parents[1] / "开发资料"
        original = root / "核心源码/初始化配置Skill/fuke-shop-init/assets/店铺初始化配置表.xlsx"
        questions = root / "会销适配/packages/fuke-shop-init/assets/questions.json"
        if not original.exists() or not questions.exists():
            # Compare the published questions to the same 41-line source in a clean checkout.
            dest = self.root / "配置表.xlsx"
            self.call("init", "template", "--out", dest)
            intake = self.call("init", "read", "--input", dest)
            lines = "\n".join(r["question"] for r in intake["items"])
            self.assertEqual(sha256(lines.encode()).hexdigest(), "81495aec2070b6c45b7f364f743f043b99a4de2ff442f89f405bd39c6b53ce46")
            return
        intake = self.call("init", "read", "--input", original)
        expected = json.loads(questions.read_text(encoding="utf-8-sig"))
        self.assertEqual([row["question"] for row in intake["items"]], expected)
        self.assertEqual(QUESTIONS, expected)

    def test_prefill_overlay_by_number_and_question_preserves_others(self):
        rules = self.file("rules.json", {"22": "江苏", "商品发货时间": {"业务逻辑": "48 小时内", "特殊备注": "预售除外"}})
        dest = self.root / "填好.xlsx"
        result = self.call("init", "prefill", "--input", rules, "--out", dest)
        self.assertEqual((result["rows"], result["filled_rows"]), (41, 2))
        draft = self.call("init", "organize", "--input", dest)
        self.assertEqual(len(draft["unfilled"]), 39)
        self.assertEqual(draft["rules"][0]["source_ids"], ["row-9"])
        self.assertEqual(draft["rules"][0]["source_evidence"], ["48 小时内", "预售除外"])
        self.assertEqual(draft["rules"][1]["business_logic"], "江苏")

    def test_partial_prefill_keeps_valid_rows_without_login(self):
        rules = self.file("规则.json", [None, {"题号": 8, "业务逻辑": "隔天发货"}])
        dest = self.root / "表.xlsx"
        with patch("fuke.accounts.shop_client", side_effect=AssertionError("本地操作不应登录")):
            result = self.call("init", "template", "--prefill", rules, "--out", dest, code=1)
            self.assertEqual(result["errors"][0]["index"], 0)
            draft = self.call("init", "organize", "--input", dest)
            self.assertEqual(draft["rules"][0]["business_logic"], "隔天发货")

    def test_rows_only_duplicate_evidence_differences_partial_and_markdown(self):
        row = dict(zip(HEADERS, ("发货？", "今天 < 明天\nA & B", "有货时")))
        f = self.file("rows.json", [row, row, {"配置问题": "发货?", "业务逻辑": "周一"},
                                    {"特殊备注": "待核对"}, {"配置问题": "快递？"}])
        dest, intake, review = (self.root / name for name in ("规则.xlsx", "读取.json", "整理.md"))
        self.assertEqual(self.call("init", "template", "--rows", f, "--out", dest)["rows"], 5)
        summary = self.call("init", "read", "--input", dest, "--out", intake)
        self.assertEqual(summary["needs_clarification"], 1)
        draft = self.call("init", "organize", "--intake", intake, "--markdown", review)
        self.assertEqual(draft["rules"][0]["source_ids"], ["row-2", "row-3"])
        self.assertEqual(draft["rules"][0]["business_logic"], row["业务逻辑"])
        self.assertEqual(draft["summary"]["different_answers"], 1)
        self.assertIn("待核对", review.read_text(encoding="utf-8"))

    def test_uncached_formula_retained_alongside_good_row(self):
        path, alt = self.root / "a.xlsx", self.root / "b.xlsx"
        self.call("init", "template", "--out", path)
        with ZipFile(path) as src, ZipFile(alt, "w") as dst:
            for name in src.namelist():
                data = src.read(name)
                if name.endswith("sheet1.xml"):
                    sheet = ET.fromstring(data)
                    cell = sheet.find('.//*[@r="B2"]')
                    cell.clear()
                    cell.set("r", "B2")
                    ET.SubElement(cell, "{" + NS["s"] + "}f").text = "1+1"
                    ET.SubElement(cell, "{" + NS["s"] + "}v")
                    data = ET.tostring(sheet)
                dst.writestr(name, data)
        doc = self.call("init", "read", "--input", alt)
        self.assertEqual(doc["summary"]["unfilled"], 40)
        self.assertIn("B2", doc["items"][0]["issue"])


class MediaTests(CommandCase):
    video = "https://video5.pddpic.com/example/clip.mp4.f30.mp4"
    image = "https://csr-pictures.oss-cn-hangzhou.aliyuncs.com/knowledge/s_7/example.png"

    def test_product_facts_video_image_markup_and_prose(self):
        source = self.file("商品.json", {"operations": [{
            "op": "update", "c_id": "00033", "format": "product",
            "information": {"使用方法": {"尺寸图": "{{image:尺寸}}", "操作": "{{video:操作}}",
                                    "说明": "A & B\n小杯 < 500 mL"}},
            "images": [{"marker": "{{image:尺寸}}", "file_url": self.image}],
            "videos": [{"marker": "{{video:操作}}", "url": self.video}]}]})
        path = self.root / "prepared.json"
        summary = self.call("goods", "prepare-images", "--input", source, "--out", path)
        self.assertEqual((summary["images"], summary["videos"]), (1, 1))
        op = json.loads(path.read_text(encoding="utf-8"))["operations"][0]
        self.assertIn(f'<img src="{self.image}" width="120"/>', op["information"])
        self.assertIn(f'<video src="{self.video}" width="240" controls/>', op["information"])
        self.assertIn("controls></video><br>说明：A &amp; B<br>  小杯 &lt; 500 mL", op["web_information"])
        self.assertEqual(self.call("goods", "prepare", "--input", path)["operations"][0], op)

    def test_local_image_dedup_preview_and_manifest_resume(self):
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aV1EAAAAASUVORK5CYII=")
        (self.root / "使用.png").write_bytes(png)
        op = {"information": "使用图 {{image:图}}", "images": [{"marker": "{{image:图}}", "path": "使用.png"}]}
        source = self.file("原文.json", [op, op])
        preview = self.root / "预览.html"
        result = self.call("goods", "prepare", "--input", source, "--html", preview)
        digest = sha256(png).hexdigest()
        self.assertEqual(result["assets"][digest]["uses"], 2)
        self.assertEqual(result["summary"]["pending_images"], 2)
        self.assertIn("file://", preview.read_text(encoding="utf-8"))
        saved = self.file("manifest.json", {"assets": {digest: {"file_url": self.image, "status": "verified"}}})
        result = self.call("goods", "prepare", "--input", source, "--image-manifest", saved)
        self.assertEqual(result["summary"]["images"], 2)
        self.assertEqual(result["summary"]["pending_images"], 0)

    def test_missing_marker_does_not_drop_other_operations(self):
        f = self.file("ops.json", [{"information": "{{video:漏}}"}, {"information": {"容量": "500 mL"}}])
        result = self.call("goods", "prepare", "--input", f, code=1)
        self.assertEqual(result["errors"][0]["index"], 0)
        self.assertEqual(result["operations"][1]["web_information"], "容量：500 mL")


class MatchingTests(CommandCase):
    def test_full_model_boundaries_and_shared_target(self):
        catalog = self.file("目录.json", [{"id": i, "c_id": str(i), "name": "冰箱ZX-123U1" + variant}
                                    for i, variant in enumerate(("", "PRO", "-A"), 1)])
        result = self.call("goods", "match", "--catalog", catalog, "--query", "zx－123u1", "--query", "ZX-123U1")
        self.assertEqual(result["summary"]["unique"], 2)
        self.assertEqual(result["shared_targets"][0]["id"], 1)

    def test_ambiguous_and_unread_fields_have_no_target(self):
        catalog = self.file("目录.json", [{"id": 1, "name": "白杯", "info": "", "merchant_code": "A"},
                                        {"id": 2, "name": "银杯", "info": ""}])
        items = self.file("items.json", {"items": [{"where": [{"field": field, "value": value}]}
                                               for field, value in (("name","杯"), ("merchant_code","A"), ("info","A"))]})
        result = self.call("goods", "resolve", "--catalog", catalog, "--input", items)
        self.assertEqual([r["status"] for r in result["results"]], ["ambiguous", "incomplete_catalog", "incomplete_catalog"])
        self.assertFalse(any("target" in r for r in result["results"]))

    def test_mixed_shop_duplicate_and_incomplete_catalog_keeps_candidates(self):
        rows = [{"id": 1, "name": "杯", "shop_id": 1}, {"id": 2, "name": "壶", "shop_id": 2},
                {"id": 1, "name": "冰杯", "shop_id": 1}]
        catalog = self.file("目录.json", {"context": {"shop_id": 1}, "records": rows})
        result = self.call("goods", "match", "--catalog", catalog, "--query", "杯", code=1)
        self.assertEqual(len(result["errors"]), 2)
        self.assertEqual(result["results"][0]["candidates"][0]["name"], "杯")
        self.assertNotIn("target", result["results"][0])
        incomplete = self.file("partial.json", {"records": rows[:1], "total": 5})
        result = self.call("goods", "match", "--catalog", incomplete, "--query", "杯")
        self.assertEqual(result["summary"]["incomplete_catalog"], 1)

    def test_plan_preserves_sku_main_image_alias_and_snapshot(self):
        old = {"id": 8, "c_id": "0001", "name": "杯", "alias": "自定义", "info": "旧", "web_info": "旧",
               "sku_list": [{"name": "红"}], "template_id": 4, "supplement_templates": [{"id": 2}],
               "extend": {"web_main_image_info": "甲<br>乙<br>丙"}}
        catalog = self.file("目录.json", {"records": [{"data": old, "snapshot_hash": "v1"}]})
        op = {"op": "update", "spu_id": "0001", "name": "杯子", "information": "新",
              "expected_hash": "v1", "unlink_template": True}
        ops = self.file("操作.json", [op, op, {"op": "create", "c_id": "0002", "name": "壶", "information": "容量大"}])
        report = self.call("goods", "plan", "--input", ops, "--catalog", catalog)
        self.assertEqual(report["summary"]["duplicates"], 1)
        self.assertEqual(report["summary"]["create"], 1)
        entry = report["entries"][0]
        self.assertEqual(entry["after"], {**old, "info": "新", "web_info": "新", "name": "杯子", "template_id": 0})
        self.assertEqual(entry["before"], old)
        self.assertEqual(entry["action"], "update")

    def test_conflict_stale_snapshot_and_independent_items(self):
        catalog = self.file("目录.json", [{"id": 9, "c_id": "009", "name": "杯", "alias": "杯"}])
        ops = self.file("操作.json", [{"op": "update", "id": 9, "name": "甲"},
                                    {"op": "update", "c_id": "009", "name": "乙"},
                                    {"op": "delete", "id": 9, "expected_hash": "旧版本"},
                                    {"op": "create", "c_id": "1.202e11", "name": "壶", "information": "大"},
                                    {"op": "delete", "c_id": "010"}])
        report = self.call("goods", "plan", "--input", ops, "--catalog", catalog, code=1)
        self.assertEqual(report["summary"]["errors"], 3)
        self.assertEqual(report["summary"]["conflict"], 2)
        self.assertEqual(report["summary"]["skip"], 1)


class OnlineAdapterTests(CommandCase):
    def setUp(self):
        super().setUp()
        mock_client = patch("fuke.accounts.shop_client")
        self.addCleanup(mock_client.stop)
        self.factory = mock_client.start()
        self.client = self.factory.return_value
        self.client.select_shop.return_value = SimpleNamespace(id=7, name="测试店", platform="pdd")

    def test_online_catalog_reuses_core_and_keeps_partial_detail(self):
        row = {"shop_id": 7, "id": 1, "c_id": "A", "name": "杯", "token": "not-for-export"}
        self.client._request.side_effect = [
            {"status_code": 200, "data": {"list": [row], "total": 2}},
            {"status_code": 200, "data": {**row, "info": "图文"}},
            {"status_code": 200, "data": {"list": [{**row, "id": 2, "c_id": "B"}], "total": 2}},
            {"status_code": 400}]
        doc = self.call("goods", "list", "--home", self.root, "--role", "admin", "--customer-id", "9",
                        "--shop-id", "7", "--details", "--page-size", "1", code=1)
        self.assertEqual(self.factory.call_args.args[1], 9)
        self.assertEqual(doc["records"][0]["data"]["info"], "图文")
        self.assertNotIn("not-for-export", str(doc))
        self.assertEqual(doc["records"][1]["c_id"], "B")
        self.assertEqual(doc["errors"][0]["id"], 2)

    def test_online_plan_only_reads_relevant_detail_and_resolves_link_once(self):
        row = {"id": 1, "shop_id": 7, "c_id": "123", "is_ai": True, "info": ""}
        self.client._request.side_effect = [
            {"status_code": 200, "data": {"list": [row, {**row, "id": 2, "c_id": "456"}], "total": 2}},
            {"status_code": 200, "data": ["123"]},
            {"status_code": 200, "data": {**row, "info": "旧", "web_info": "旧"}}]
        operation = {"op": "update", "link": "https://example.invalid/link", "information": "新"}
        ops = self.file("online.json", [operation, operation])
        result = self.call("goods", "plan", "--input", ops, "--online", "--home", self.root)
        self.assertEqual(result["summary"]["update"], 1)
        self.assertEqual(result["summary"]["duplicates"], 1)
        self.assertEqual(result["entries"][0]["before"]["info"], "旧")
        self.assertEqual([c.args[1] for c in self.client._request.call_args_list],
                         ["/commodity/getCommodityList", "/commodity/checkCIDsFormat", "/commodity/getCommodityById/1"])

    def test_retrieval_uses_actual_query_and_no_fixed_scene(self):
        self.client._request.return_value = {"status_code": 200, "data": {"list": None, "total": 0}}
        doc = self.call("init", "retrieve", "--home", self.root, "--shop", "测试店", "--query", "多久能发货？")
        self.assertEqual(doc["summary"]["searches"], 2)
        request = self.client._request.call_args
        self.assertEqual(request.args, ("POST", "/kb/getData"))
        self.assertEqual(request.kwargs["body"]["regex_content"], "多久能发货？")
        self.assertEqual(request.kwargs["body"]["search_qa_ids"], [])
