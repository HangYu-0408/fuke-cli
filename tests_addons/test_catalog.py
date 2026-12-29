"""只用临时文件和合成响应，走主命令、双身份、选店和真实请求序列化。"""
from contextlib import redirect_stdout
import csv
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import uuid
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fuke.addons import catalog
from fuke.cli import main


class Case(unittest.TestCase):
    def mock(self, target, **kwargs):
        manager = patch(target, **kwargs)
        self.addCleanup(manager.stop)
        return manager.start()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {"FUKE_HOME": str(self.root), "FUKE_ENV": "api.example.invalid"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.session, self.exchanged = uuid.uuid4().hex, uuid.uuid4().hex
        self.login = self.mock("fuke.state.Context.load", return_value={"user_id": 8, "token": self.session})
        self.exchange = self.mock("fuke.accounts.post", side_effect=AssertionError("未预期的后台请求"))
        self.mock("fuke.addons._catalog_service.CatalogClient._open", side_effect=self.respond)
        self.platform = "pdd"
        self.calls = []
        self.routes = {}
        self.staff = False

    def respond(self, req):
        parts = urlsplit(req.full_url)
        self.assertEqual(parts.hostname, "api.example.invalid")
        self.assertTrue(req.get_header("X-token") == (self.exchanged if self.staff else self.session))
        path = parts.path.removeprefix("/csrc/api/v1")
        if path == "/user/getUserInfo":
            data = {"userInfo": {"ID": 8, "parent_id": 0}}
        elif path == "/shop/listByUidAndType/8":
            data = [{"id": 11, "platform": self.platform, "name": "样例店"}]
        else:
            query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
            if "multipart" in req.get_header("Content-type", ""):
                body = req.data
            else:
                body = json.loads(req.data) if req.data else None
            self.calls.append((req.method, path, query, body))
            self.assertIn(path, self.routes, "业务请求均应有对应的合成响应")
            res = self.routes[path]
            data = res(body or query) if callable(res) else res
            if isinstance(data, BaseException):
                raise data
            if isinstance(data, bytes):
                return BytesIO(data)
        return BytesIO(json.dumps({"status_code": 200, "data": data}).encode())

    def call(self, *argv, code=0):
        stream = StringIO()
        with redirect_stdout(stream):
            rc = main(["--json", "catalog", *map(str, argv)])
        output = stream.getvalue()
        self.assertFalse(self.session in output or self.exchanged in output)
        self.assertEqual(rc, code, output)
        return json.loads(output)

    def write(self, data, name="输入.json"):
        path = self.root / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8-sig")
        return path


class SizeTests(Case):
    def test_lists_and_staff_separation(self):
        self.staff = True
        self.exchange.side_effect = None
        self.exchange.return_value = {"code": 0, "data": {"user": {"ID": 8}, "token": self.exchanged}}
        self.routes["/sizeChart/list"] = lambda q: {"total": 2, "list": [{"id": int(q["page"])}]}
        self.routes["/sizeChart/detail/1"] = {"shop_id": 11, "id": 1, "goods_ids": [7]}
        self.routes["/sizeChart/detail/2"] = {"shop_id": 12, "id": 2}
        result = self.call("size", "list", "--type", "admin", "--customer-id", 8, "--shop", "样例店",
                           "--page-size", 1, "--keyword", "007", "--keyword-type", "goods_id",
                           "--source-type", "SKU_NAME", "--details", code=1)
        self.assertEqual(self.exchange.call_args.args[1:], ("/base/getTokenByUserId", {"id": 8}))
        self.assertEqual(self.calls[0], ("GET", "/sizeChart/list",
                         dict(shop_id="11", page_size="1", page="1", keyword="007",
                              keyword_type="goods_id", source_type="SKU_NAME"), None))
        self.assertEqual(result["records"][0]["goods_ids"], [7])
        self.assertEqual(result["records"][1], {"id": 2})
        self.assertEqual(result["errors"][0]["id"], 2)

    def test_text_list_detail_and_presets(self):
        self.routes["/sizeChart/text/list"] = {"total": 1, "list": [{"id": 7}]}
        self.routes["/sizeChart/detail/7"] = {"id": 7, "is_table": False, "content": "S"}
        self.routes["/sizeChartPreset/list"] = {"list": [{"category": "测试维度", "preset_value": 0}]}
        self.routes["/sizeChartScene/list"] = {"list": [{"id": 22, "scene_name": "场景甲"}]}
        result = self.call("size", "list", "--text", "--keyword", "示例", "--details")
        self.assertEqual(self.calls[0][2]["name"], "示例")
        self.assertEqual(result["records"][0]["content"], "S")
        self.assertEqual(self.call("size", "get", "--id", 7)["records"], result["records"])
        self.assertEqual(self.call("size", "presets")["records"][0]["preset_value"], 0)
        self.assertEqual(self.calls[-1][2]["page_size"], "0")
        self.assertEqual(self.call("size", "scenes")["records"][0]["id"], 22)
        self.exchange.assert_not_called()

    def test_create_structured_and_copy(self):
        self.routes["/sizeChartScene/list"] = {"list": [{"id": 5}]}
        self.routes["/sizeChart/create"] = {"id": 7}
        self.routes["/sizeChart/detail/7"] = {"id": 7, "shop_id": 11}
        self.routes["/sizeChart/copy"] = None
        items = [{"description": "示例", "params": [{"key": "height", "name": "身高", "unit": "cm",
                                                   "is_custom": False, "type": "RANGE"}],
                  "rows": [{"recommended_size": "S", "values": ["150~155"]}]}]
        result = self.call("size", "create", "--input", self.write({"name": "样例", "table_data": items}),
                           "--enabled", "off", "--goods-id", 22, "--sku-id", 33, "--critical-strategy", "SMALLER")
        self.assertEqual(result["records"][0]["id"], 7)
        body = self.calls[-1][3].copy()
        self.assertEqual(json.loads(body.pop("table_data")), {"version": 2, "items": items})
        self.assertEqual(body, {"name": "样例", "shop_id": 11, "goods_ids": [22], "relation_sku_ids": [33],
                                "critical_strategy": "SMALLER", "enabled": 0, "special_scenes": [
                                    {"scene_config_id": 5, "auto_send": 2, "knowledge": ""}]})
        self.call("size", "copy", "--id", 7, "--name", "另一份")
        self.assertEqual(self.calls[-1], ("POST", "/sizeChart/copy", {}, {"id": 7, "new_name": "另一份"}))

    def test_update_preserves_untouched_bindings_and_scene(self):
        self.routes["/sizeChart/detail/9"] = {
            "shop_id": 11, "id": 9, "table_data": '{"version":2,"items":[]}', "name": "原名",
            "enabled": 0, "goods_ids": [6], "relation_sku_ids": [5, 4], "critical_strategy": "SMALLER",
            "special_scenes": [{"id": 10, "scene_config": {"id": 11}, "auto_send": 1, "knowledge": "示例"}]}
        self.routes["/sizeChart/update"] = {}
        self.call("size", "update", "--id", 9, "--name", "改名", "--params", '{"extra":3}')
        method, _, _, body = self.calls[-1]
        self.assertEqual((method, body["enabled"], body["id"], body["name"], body["extra"]), ("PUT", 0, 9, "改名", 3))
        self.assertEqual((body["goods_ids"], body["relation_sku_ids"]), ([6], [5, 4]))
        self.assertEqual(body["special_scenes"], [{"scene_config_id": 11, "auto_send": 1, "knowledge": "示例"}])
        self.assertEqual(body["critical_strategy"], "SMALLER")

    def test_legacy_writes_and_delete_query(self):
        self.routes.update({"/sizeChart/text/create": {}, "/sizeChart/text/update": {}, "/sizeChart/text/delete": {},
                            "/sizeChart/detail/4": {"id": 4, "is_table": False, "name": "示例", "goods_ids": [8]}})
        self.call("size", "create", "--name", "示例", "--content", "甲", "--goods-id", 8,
                  "--params", '{"special_scenes":[]}')
        self.assertEqual(self.calls[-1][3], dict(name="示例", content="甲", goods_ids=[8], shop_id=11,
                                              source_type="LEGACY_TEXT", is_table=False, special_scenes=[]))
        self.call("size", "update", "--content", "乙", "--id", 4)
        self.assertEqual(self.calls[-1][:2], ("PUT", "/sizeChart/text/update"))
        self.assertEqual(self.calls[-1][3]["content"], "乙")
        self.call("size", "delete", "--id", 4, "--text")
        self.assertEqual(self.calls[-1], ("DELETE", "/sizeChart/text/delete", {"shop_id": "11", "id": "4"}, None))

    def test_relate_uses_internal_product_id_and_continues(self):
        self.routes["/sizeChart/replace"] = {}
        self.routes["/sizeChart/unbind"] = lambda b: TimeoutError() if b["goods_id"] == 4 else {}
        self.call("size", "bind", "--id", 7, "--goods-id", 5)
        self.assertEqual(self.calls[-1][3], dict(shop_id=11, goods_id=5, old_size_chart_id=0, new_size_chart_id=7))
        self.call("size", "replace", "--old-id", 6, "--id", 7, "--goods-id", 5)
        self.assertEqual(self.calls[-1][3]["old_size_chart_id"], 6)
        result = self.call("size", "unbind", "--id", 7, "--goods-id", 4, "--goods-id", 5, code=1)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(result["errors"][0]["outcome"], "unknown")
        self.assertEqual(self.calls[-1][3], dict(shop_id=11, goods_id=5, size_chart_id=7))
        self.assertEqual(result["records"][0]["goods_id"], 5)

    def test_toggle_delete_and_batch_receipts(self):
        self.routes.update({"/sizeChart/toggleEnabled": {}, "/sizeChart/delete": None})
        self.call("size", "toggle", "--id", 7, "--enabled", "off")
        self.assertEqual(self.calls[-1][3], {"id": 7, "shop_id": 11, "enabled": 0})
        self.call("size", "delete", "--id", 7)
        self.assertEqual(self.calls[-1], ("DELETE", "/sizeChart/delete", {"id": "7", "shop_id": "11"}, None))
        self.routes["/sizeChart/batchToggleEnabled"] = {
            "shop_id": 11, "operation": "enable", "success_ids": [1], "failed_items": [{"id": 2, "reason": "示例失败"}],
            "total_count": 2, "success_count": 1, "failed_count": 1, "result_status": "partial_success"}
        r = self.call("size", "toggle", "--enabled", 1, "--id", 1, "--id", 2, code=1)
        self.assertEqual(self.calls[-1][3], {"shop_id": 11, "ids": [1, 2], "enabled": 1})
        self.assertEqual(r["records"], [{"id": 1, "action": "enable"}])
        self.assertEqual(r["errors"][0]["error"], "示例失败")
        self.routes["/sizeChart/batchDelete"] = lambda body: {
            "shop_id": 11, "operation": "delete", "success_ids": body["ids"], "failed_items": []}
        args = [s for i in range(101) for s in ["--id", str(i + 1)]]
        result = self.call("size", "delete", *args)
        self.assertEqual(len(result["records"]), 101)
        self.assertEqual(self.calls[-1][3]["ids"], [101])

    def test_incomplete_batch_response(self):
        self.routes["/sizeChart/batchDelete"] = {
            "shop_id": 11, "operation": "delete", "success_ids": [1], "failed_items": []}
        r = self.call("size", "delete", "--id", 1, "--id", 2, code=1)
        self.assertEqual(r["records"], [{"id": 1, "action": "delete"}])
        self.assertEqual(r["errors"][0]["outcome"], "unknown")

    def test_contradictory_receipt_and_malformed_json_do_not_claim_success(self):
        self.routes["/sizeChart/batchDelete"] = {
            "shop_id": 11, "operation": "delete", "success_ids": [1, 2], "failed_items": [],
            "result_status": "all_failed"}
        result = self.call("size", "delete", "--id", 1, "--id", 2, code=1)
        self.assertEqual(result["records"], [])
        self.assertEqual([e["outcome"] for e in result["errors"]], ["unknown", "unknown"])
        self.routes["/sizeChart/toggleEnabled"] = b"{"
        r = self.call("size", "toggle", "--id", 1, "--enabled", "on", code=1)
        self.assertEqual(r["errors"][0]["outcome"], "unknown")
        self.assertEqual(len(self.calls), 2)

    def test_conflicting_shop_cannot_be_copied_or_modified(self):
        self.routes["/sizeChart/detail/9"] = {"id": 9, "shop_id": 12}
        for action in ("copy", "update"):
            result = self.call("size", action, "--id", 9, "--name", "示例", code=1)
            self.assertEqual(len(result["errors"]), 1)
        self.assertTrue(all(call[0] == "GET" for call in self.calls))

    def test_auto_get_update_and_missing_receipt(self):
        self.routes["/sizeChart/getAutoLearnSetting"] = {"shop_id": 11, "auto_learn_enabled": 0}
        self.routes["/sizeChart/updateAutoLearnSetting"] = lambda obj: obj
        self.assertEqual(self.call("size", "auto")["records"][0]["auto_learn_enabled"], 0)
        self.call("size", "auto", "--enabled", "on")
        self.assertEqual(self.calls[-1], ("PUT", "/sizeChart/updateAutoLearnSetting", {},
                                         {"shop_id": 11, "auto_learn_enabled": 1}))
        self.routes["/sizeChart/updateAutoLearnSetting"] = b'{"code":0,"status_code":400}'
        self.call("size", "auto", "--enabled", "off", code=1)
        self.assertEqual(len(self.calls), 3)

    def test_recognize_multipart_and_templates(self):
        path = self.root / "图片.png"
        path.write_bytes(b"synthetic image")
        self.routes["/sizeChart/picToRuler"] = {"result": "S"}
        r = self.call("size", "recognize", "--image", path)
        self.assertEqual(r["records"][0]["result"], "S")
        self.assertIn(b'name="pic"', self.calls[-1][3])
        self.assertIn(path.read_bytes(), self.calls[-1][3])
        self.routes["/kb/getData"] = {"list": [{"id": 1, "biz_qa_template": [{"template": '{"1":"S"}'}]}], "total": 1}
        self.assertEqual(self.call("size", "templates")["records"][0]["template"], '{"1":"S"}')
        self.assertEqual(self.calls[-1][3]["search_title"], "尺码表/尺码推荐")


GOODS = "/commodity/getCommodityList"
DETAIL = "/commodity/getCommodityById/"


class GoodsTests(Case):
    def test_heat_preserves_service_order_even_with_ties_and_zero(self):
        first = {"id": 9, "c_id": "009", "shop_id": 11, "last_7_daily_heat": 4, "is_ai": False}
        second = {"id": 1, "c_id": "001", "shop_id": 11, "last_7_daily_heat": 4}
        third = {"id": 3, "c_id": "003", "shop_id": 11, "last_7_daily_heat": 0}
        self.routes.update({
            GOODS: lambda q: {"total": 4, "list": [first, second] if q["page"] == 1 else [third, {"id": 4}]},
            DETAIL+"9": {"id": 9, "template_id": 0, "info": "甲", "last_7_daily_heat": 9,
                         "sku_list": [{"sku_id": "S01", "content": "甲"}]},
            DETAIL+"1": {"id": 1, "template_id": 24, "web_info": "乙", "extend": {"info_locked": 1}},
            DETAIL+"3": {"id": 3, "template_id": 0, "info": ""}})
        result = self.call("hot", "--shop-id", 11, "--search", "样例", "--page-size", 2, "--top", 3,
                           "--params", '{"category_id":5,"sort_type":1}', "--workers", 2)
        self.assertEqual(result["source_total"], 4)
        self.assertEqual(result["ranking"]["source"], GOODS)
        self.assertEqual(result["ranking"]["metric"], "last_7_daily_heat")
        self.assertIn("近7日", result["ranking"]["period"])
        self.assertEqual([r["rank"] for r in result["records"]], [1, 2, 3])
        self.assertEqual([r["id"] for r in result["records"]], [9, 1, 3])
        self.assertEqual([r["last_7_daily_heat"] for r in result["records"]], [4, 4, 0])
        self.assertEqual(result["summary"]["missing_heat"], 0)
        self.assertEqual(result["summary"]["sku_count"], 1)
        a, b, c = result["records"]
        self.assertFalse(a["is_ai"])
        self.assertTrue(a["detail_info_enabled"])
        self.assertTrue(b["has_detail_info"])
        self.assertFalse(b["detail_info_enabled"])
        self.assertEqual(b["info_locked"], 1)
        self.assertFalse(c["has_detail_info"])
        queries = [body for method, path, q, body in self.calls if path == GOODS]
        self.assertEqual([q["page"] for q in queries], [1, 2])
        for q in queries:
            self.assertEqual((q["category_id"], q["search_name"], q["sort_type"], q["shop_id"]), (5, "样例", 2, 11))
        self.assertEqual(len(self.calls), 5)

    def test_hot_default_100_and_all(self):
        self.routes[GOODS] = lambda q: {"total": 101, "list": [
            {"id": i+1, "last_7_daily_heat": 101-i} for i in range((q["page"]-1)*100, min(q["page"]*100, 101))]}
        r = self.call("heat", "--list-only")
        self.assertEqual(r["summary"]["count"], 100)
        self.assertEqual(len(self.calls), 1)
        r = self.call("hot", "--list-only", "--all")
        self.assertEqual(r["records"][-1]["rank"], 101)

    def test_exact_ids_filter_after_ranking_and_skus(self):
        self.routes[GOODS] = {"total": 2, "list": [{"id": 1, "c_id": "0091"}, {"id": 3, "c_id": "009"}]}
        self.routes[DETAIL+"3"] = {"id": 3, "template_id": 0, "info": "合成说明"}
        self.routes["/commodity/getCommoditySkus"] = {"list": [{"id": 80, "sku_id": "0991"}]}
        result = self.call("hot", "--c-id", "009", "--skus", "--keyword", "合成")
        self.assertEqual(result["records"][0]["rank"], 2)
        self.assertEqual(result["records"][0]["relation_skus"][0]["id"], 80)
        self.assertEqual(self.calls[-1][2], {"page": "0", "page_size": "0", "shop_id": "11", "cid": "009"})

    def test_partial_bad_page_wrong_detail_and_cross_shop_row(self):
        self.routes[GOODS] = lambda q: {"total": 6, "list": [
            {"id": 1, "c_id": "1"}, {"id": 2, "shop_id": 99}, {"id": 3}, {"id": 3}] if q["page"] == 1 else []}
        self.routes[DETAIL+"1"] = {"id": 2, "info": "不应合并"}
        self.routes[DETAIL+"3"] = {"id": 3, "web_info": "可用", "template_id": None}
        r = self.call("hot", code=1)
        self.assertEqual([row["rank"] for row in r["records"]], [1, 3])
        self.assertEqual(r["summary"]["errors"], 4)
        self.assertFalse(r["records"][0]["detail_read"])
        self.assertIsNone(r["records"][0]["detail_info_enabled"])
        self.assertNotIn("info", r["records"][0])
        self.assertTrue(r["records"][1]["has_detail_info"])

    def test_download_reuses_snapshot_and_csv(self):
        self.routes[GOODS] = {"total": 2, "list": [{"id": 2, "c_id": "0002"}, {"id": 3}]}
        self.routes[DETAIL+"2"] = {"id": 2, "info": "甲,乙", "template_id": 0, "sku_list": [{"sku_id": "099"}]}
        self.routes[DETAIL+"3"] = {"id": 3, "template_id": 5, "extend": {"info_locked": 0}}
        path = self.root / "商品.json"
        self.call("download", "--status", 1, "--out", path)
        self.assertEqual(self.calls[0][3]["status"], 1)
        self.login.reset_mock()
        r = self.call("detail-status", "--input", path, "--mode", "使用标准模板")
        self.assertEqual([row["id"] for row in r["records"]], [3])
        dest = self.root / "商品.csv"
        self.call("export", "--input", path, "--out", dest)
        with dest.open(encoding="utf-8-sig", newline="") as stream:
            row = next(csv.DictReader(stream))
        self.assertEqual(row["平台商品编号"], "0002")
        self.assertEqual(row["详情页正文"], "甲,乙")
        self.assertIn("099", row["规格卡片"])
        self.login.assert_not_called()

    def test_local_hot_numeric_order_and_reuse(self):
        source = self.write({"records": [{"id": 1, "data": {"id": 1, "last_7_daily_heat": "2",
                                                           "_list_guard": {"is_ai": True}}},
                                         {"id": 2}, {"id": 3, "last_7_daily_heat": 0},
                                         {"id": 4, "last_7_daily_heat": "10"}]})
        result = self.call("hot", "--input", source)
        self.assertEqual([r["id"] for r in result["records"]], [4, 1, 3, 2])
        self.assertTrue(result["records"][1]["is_ai"])
        self.assertIsNone(result["records"][-1]["rank"])
        self.assertIn("本地", result["ranking"]["source"])
        self.assertEqual(result["summary"]["missing_heat"], 1)
        saved = self.write({"kind": "hot", "records": [{"id": 6, "rank": 5}, {"id": 7, "rank": 8}],
                            "ranking": {"source": GOODS}})
        self.assertEqual(self.call("hot", "--input", saved, "--top", 6)["records"][0]["rank"], 5)
        self.login.assert_not_called()

    def test_xlsx_numbers_hyperlinks_styles_and_errors(self):
        long_id = "00012345678901234567890"
        path = self.write([{"id": 1, "c_id": long_id, "name": "=示例", "link": "https://example.invalid/?a=1&b=2",
                            "last_7_daily_heat": 0, "sku_list": [{"sku_id": long_id, "sku_name": "合成款"}]},
                           None])
        dest = self.root / "下载" / "热度.xlsx"
        r = self.call("hot", "--input", path, "--out", dest, code=1)
        self.assertEqual(r["summary"]["count"], 1)
        with ZipFile(dest) as book:
            for name in book.namelist():
                ET.fromstring(book.read(name))
            titles = [s.get("name") for s in ET.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")]
            self.assertEqual(titles, ["热度商品", "规格明细", "待核对"])
            xml = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
            self.assertIsNotNone(xml.find(".//{*}hyperlink"))
            self.assertIsNone(xml.find(".//{*}f"))
            self.assertIn(long_id, "".join(xml.itertext()))
            self.assertIn(long_id, book.read("xl/worksheets/sheet2.xml").decode())
            styles = ET.fromstring(book.read("xl/styles.xml"))
            self.assertIsNotNone(styles.find(".//{*}u"))
            self.assertEqual(len(styles.findall('.//*[@style="thick"]')), 4)
            self.assertTrue(styles.findall('.//*[@horizontal="center"]'))
        self.login.assert_not_called()

    def test_return_codes_and_help(self):
        with redirect_stdout(StringIO()) as stream:
            self.assertEqual(catalog.main(["size", "--help"]), 0)
        self.assertIn("unbind", stream.getvalue())
        self.call("size", "delete", code=2)
        self.call("hot", "--input", "不存在.json", code=2)
        self.login.assert_not_called()

    def test_long_field_is_lossless_and_heat_is_numeric(self):
        body = "甲" * 32766 + "😀尾部"
        path = self.write([{"name": "甲", "info": body, "last_7_daily_heat": 12}])
        dest = self.root / "长正文.xlsx"
        self.call("hot", "--input", path, "--out", dest)
        with ZipFile(dest) as book:
            xml = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
            rows = xml.findall(".//{*}row")
            headers = ["".join(c.itertext()) for c in rows[0]]
            self.assertIn("详情页正文（续1）", headers)
            start = headers.index("详情页正文")
            self.assertEqual("".join("".join(cell.itertext()) for cell in rows[1][start:start+2]), body)
            self.assertEqual(rows[1][headers.index("近7日咨询热度")].findtext("{*}v"), "12")

    def test_failed_file_write_keeps_results(self):
        r = self.call("download", "--input", self.write([{"id": 1}]), "--out", self.root, code=1)
        self.assertEqual(r["records"][0]["id"], 1)
        self.assertEqual(r["summary"]["errors"], 1)


class StatusTests(Case):
    def setUp(self):
        super().setUp()
        self.routes["/shop/getShopToken/11"] = dict(status=3, expire_date="2000-01-01", shop_id=11,
                                                  other=self.session, platform_shop_name="合成店铺")

    def test_status_only_and_offline_reuse(self):
        saved = self.root / "状态.json"
        self.call("auth-status", "--out", saved)
        self.assertNotIn(self.session, saved.read_text(encoding="utf-8"))
        r = self.call("auth-status", "--input", saved)
        self.assertEqual(r["records"][0]["status_label"], "已过期")
        self.assertEqual(r["records"][0]["expire_date"], "2000-01-01")
        self.assertEqual(self.calls, [("GET", "/shop/getShopToken/11", {}, None)])

    def test_status_fields_are_business_data_only(self):
        self.routes["/shop/getShopToken/11"].update(status=1, url="private", merchant_type="supplier")
        row = self.call("auth-status", "--shop-id", 11)["records"][0]
        self.assertEqual(row, dict(auth_status=1, status_label="已授权", platform_shop_name="合成店铺",
                                   expire_date="2000-01-01", merchant_type="supplier"))

    def test_offline_status_codes(self):
        for state, label in [(2, "未授权"), (3, "已过期"), (7, "未知")]:
            path = self.write({"shop_id": 11, "auth_status": state})
            item = self.call("auth-status", "--input", path)["records"][0]
            self.assertEqual(item["status_label"], label)
        self.login.assert_not_called()

    def test_offline_wrong_shop(self):
        path = self.write({"shop_id": 22, "auth_status": 1})
        self.call("auth-status", "--shop-id", 11, "--input", path, code=2)
        self.login.assert_not_called()

    def test_missing_status(self):
        self.routes["/shop/getShopToken/11"] = {"shop_id": 11}
        result = self.call("auth-status", code=2)
        self.assertIn("未返回授权状态", result["message"])

    def test_offline_export_status_to_csv(self):
        path = self.write({"shop_id": 11, "status": 2, "other": self.session})
        target = self.root / "状态.csv"
        self.call("auth-status", "--input", path, "--out", target)
        with target.open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0]["授权状态"], "未授权")
        self.assertNotIn("other", rows[0])
        self.login.assert_not_called()


if __name__ == "__main__":
    unittest.main()
