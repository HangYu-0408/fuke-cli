"""Synthetic staff and customer directories. All backend requests use local fixtures."""
import csv
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fuke.addons import directory as d
from fuke.knowledge.common import ExportError


class DemoService:
    calls = []
    warnings = False
    absent = False

    def __init__(self, args):
        self.args = args
        self.ctx = SimpleNamespace(role=args.role)
        self.uid = args.customer_id or 11

    def management(self, method, path, query):
        assert self.ctx.role == "admin" and method == "GET"
        self.calls.append((path, query))
        if path.startswith("/backend/"):
            if self.absent:
                raise ExportError("档案不可见")
            return {"user_id": self.uid, "nick_name": f"负责人{self.uid}", "company_name": "测试企业",
                    "service_expiration_time": "2025-10-10T16:00:00Z", "remaining_points": 1200,
                    "phone": "无需输出", "password": "不可见"}
        page = query["page"]
        if self.warnings and page == 2:
            raise ExportError("未读完第二页")
        return {"total": 2, "list": [{"shop_id": str(50 + page), "shop_name": "同名店",
                  "platform_type": "pdd", "enable": page, "token_status": 0, "auth_count": 3,
                  "token_expiry": "0001-01-01T00:00:00Z", "usable_auth_count": 2}]}

    def call(self, method, path, query=None):
        assert method == "GET"
        self.calls.append((path, query))
        if path.startswith("/shop/getShopToken/"):
            if path.endswith("52"):
                raise ExportError("平台授权信息暂不可用")
            return {"status": 1, "token": "不可见", "expire_date": "2025-11-09T16:00:00Z",
                    "platform_shop_name": "平台展示名"}
        assert path.startswith("/shop/listByUidAndType/")
        return [{"id": 51, "platform": "pdd", "name": "同名店", "reply_question_num": 3, "question_num": 6,
                 "reception_rate": 50, "usage_points": "2.5"},
                {"id": 53, "platform": "pdd", "name": "第三家", "reply_question_num": 9, "question_num": 10,
                 "reception_rate": 90, "usage_points": 1}]


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        DemoService.calls = []
        DemoService.absent = DemoService.warnings = False
        self.home = TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.folder = Path(self.home.name)
        for mock in (patch.object(d, "Service", DemoService),
                     patch.object(d, "Context", lambda args: SimpleNamespace(role=args.role))):
            mock.start()
            self.addCleanup(mock.stop)

    def call(self, command="shops", *args, code=0, role="admin"):
        out = StringIO()
        with redirect_stdout(out):
            actual = d.main([command, "--role", role, "--json", *map(str, args)])
        self.assertEqual(actual, code, out.getvalue())
        self.assertNotIn("无需输出", out.getvalue())
        self.assertNotIn('"password"', out.getvalue())
        return json.loads(out.getvalue())

    def test_multi_owner_directory_hides_account_balances(self):
        data = self.call("shops", "--customer-id", "11", "--customer", "负责人11", "--customer-id", "12")
        self.assertEqual(data["summary"]["customers"], 2)
        self.assertEqual(len(data["items"]), 4)
        self.assertEqual(data["accounts"][0]["service_expiration_time"], "2025-10-11 00:00:00")
        self.assertNotIn("remaining_points", data["accounts"][0])
        self.assertNotIn("period", data)
        self.assertIsNone(data["items"][0]["token_expiry"])
        self.assertFalse(any(path.startswith("/shop/listByUidAndType/") for path, _ in DemoService.calls))

    def test_shops_paginate_without_stats(self):
        data = self.call("shops", "--customer-id", "11")
        self.assertEqual(data["summary"]["enabled"], 1)
        self.assertEqual(data["summary"]["disabled"], 1)
        self.assertEqual(data["items"][0]["auth_count"], 3)
        self.assertFalse(any(path.startswith("/shop/") for path, q in DemoService.calls))

    def test_center_has_only_visible_shops(self):
        data = self.call("shops", role="center")
        for key in ("reception_rate", "usage_points", "question_num", "reply_question_num"):
            self.assertNotIn(key, json.dumps(data))
        self.assertEqual(len(data["items"]), 2)
        self.assertFalse(any("get-detail" in path for path, q in DemoService.calls))
        self.assertFalse(any(r["state"] for r in data["items"]))

    def test_per_shop_auth_error_not_unauthorized(self):
        data = self.call("authorizations", "--customer-id", "11", code=1)
        self.assertEqual(data["summary"]["authorized"], 1)
        self.assertEqual(data["summary"]["unauthorized"], 0)
        self.assertEqual(data["summary"]["authorization_checked"], 1)
        self.assertEqual(data["items"][0]["expire_date"], "2025-11-10 00:00:00")
        self.assertEqual(data["items"][0]["authorization_label"], "已授权")
        self.assertNotIn("token", data["items"][0])
        self.assertIn("未完成项", d.sheets(data))

    def test_filter_avoids_auth_calls_for_other_shops(self):
        data = self.call("authorizations", "--customer-id", "11", "--shop-id", "51", "--platform", "拼多多")
        self.assertEqual(len(data["items"]), 1)
        self.assertFalse(any(path.endswith("52") for path, q in DemoService.calls))

    def test_errors_keep_usable_rows(self):
        DemoService.warnings = DemoService.absent = True
        data = self.call("shops", "--customer-id", "11", code=1)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(len(data["errors"]), 2)
        self.assertNotIn("usage_points", data["summary"])

    def test_removed_report_arguments_do_not_query_services(self):
        self.call("group", code=2)
        for args in [("--start", "2025-02-02"), ("--end", "2025-02-03"), ("--group-name", "示例"),
                     ("--statistics",)]:
            self.call("shops", *args, code=2)
        self.assertFalse(DemoService.calls)

    def test_legacy_input_only_retains_directory_fields(self):
        path = self.folder / "old.json"
        path.write_text(json.dumps({"action": "group", "status": "ok",
                        "period": {"start": "2025-03-04"}, "summary": {"group_name": "示例"},
                        "items": [{"shop_id": 54, "shop_name": "合成店", "usage_points": 4,
                                   "has_statistics": True, "authorization_status": 1}],
                        "accounts": [{"customer_id": 45, "remaining_points": 999}]}), encoding="utf-8")
        result = self.call("authorizations", "--input", path)
        self.assertEqual(result["summary"]["authorized"], 1)
        self.assertEqual(result["items"][0]["shop_id"], 54)
        for key in ("remaining_points", "usage_points", "has_statistics", "period", "group_name"):
            self.assertNotIn(key, json.dumps(result))
        self.assertFalse(DemoService.calls)

    def test_center_authorizations(self):
        data = self.call("shops", "--with-authorizations", role="center")
        self.assertEqual(data["summary"]["authorized"], 2)
        self.assertTrue(data["with_authorizations"])

    def test_xlsx_csv_from_json_without_login(self):
        raw, excel, csv_file = [self.folder / ("明细." + ext) for ext in ("json", "xlsx", "csv")]
        self.call("shops", "--customer-id", "11", "--out", raw)
        self.assertNotIn("不可见", raw.read_text(encoding="utf-8"))
        with patch.object(d, "Context", side_effect=AssertionError("离线导出无登录依赖")):
            self.call("shops", "--input", raw, "--out", excel)
            self.call("shops", "--input", raw, "--out", csv_file)
        with ZipFile(excel) as book:
            for name in book.namelist():
                if name.endswith(".xml"):
                    ET.fromstring(book.read(name))
            titles = [node.get("name") for node in ET.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")]
            self.assertEqual(titles, ["负责人店铺明细", "负责人汇总"])
            content = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
            self.assertEqual(content.find(".//{*}c[@r='A2']").get("t"), "inlineStr")
            self.assertTrue(content.findall(".//{*}c[@t='inlineStr']"))
        with csv_file.open(encoding="utf-8-sig") as src:
            rows = list(csv.DictReader(src))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]["启停状态"], "停用")
            self.assertNotIn("接受问题数", rows[1])

    def test_employee_customer_filter_reuses_resolved_owner(self):
        mock = {"customers": [{"user_id": 11, "nick_name": "示例"}]}
        with patch.object(d, "customers", return_value=mock) as candidates:
            data = self.call("shops", "--customer-params", '{"company_name":"企业"}')
        self.assertEqual(data["summary"]["customers"], 1)
        self.assertEqual(candidates.call_args.kwargs["params"], {"company_name": "企业"})
