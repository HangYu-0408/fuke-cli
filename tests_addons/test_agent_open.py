"""Offline CLI tests. All records, workbooks and HTTP responses are synthetic."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from fuke import cli
from fuke.addons import agent, open as platform
from fuke.state import Context


class Commands(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self._patch(patch.dict(os.environ, {"FUKE_HOME": root.name, "FUKE_ORIGIN": "https://fuke.invalid"},
                               clear=True))
        self.login = self._patch(patch.object(Context, "load", side_effect=AssertionError("unexpected login")))
        self.http = self._patch(patch("urllib.request.build_opener", side_effect=AssertionError("unexpected HTTP")))

    def _patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def file(self, name, data, encoding="utf-8"):
        path = self.root / name
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        path.write_bytes(text.encode(encoding))
        return path

    def call(self, *args, stdin="", code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(sys, "stdin", io.StringIO(stdin)):
            actual = cli.main([*map(str, args), "--json"])
        self.assertEqual(actual, code, out.getvalue() + err.getvalue())
        self.assertEqual(err.getvalue(), "")
        return json.loads(out.getvalue())

    def test_help_and_errors_return_codes(self):
        for module in (agent, platform):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(module.main(["--help"]), 0)
            self.assertIn("--json", output.getvalue())
            self.assertIn("draft", output.getvalue())
        self.assertIn("error", self.call("agent", "draft", code=1))
        self.assertIn("error", self.call("open", "draft", "-f", "-", stdin="{", code=1))
        self.assertIn("error", self.call("open", "preview", "detail", code=1))
        self.assertIn("error", self.call("open", "preview", "list", "-q", "oops", code=1))

    def test_agent_dialogue_help_and_retired_shortcuts_are_offline(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(agent.main(["ask", "--help"]), 0)
        for flag in ("--agent-id", "--scene-id", "--condition-id", "--content-id", "--also", "--csr-id"):
            self.assertIn(flag, output.getvalue())
        for action in ("inspect", "create", "bind", "test", "logs", "price", "price-ask",
                       "price-lookup", "price-serve", "create-publication-confirmation"):
            with self.subTest(action=action):
                self.assertIn("error", self.call("agent", action, code=1))
        self.assertIn("error", self.call("agent", "ask", "--question", "怎么选", "--verify-price", code=1))
        self.assertFalse(self.login.called)
        self.assertFalse(self.http.called)

    def test_csv_to_draft_and_export_roundtrip(self):
        src = self.file("演示.csv", '货号,备注\n001,"杯子,蓝色"\n002,"多行\n说明"\n', "gb18030")
        schema = self.file("字段.json", {"headers": [{"header_name": "型号", "description": "商品编号"}, "说明"]})
        dest = self.root / "草稿.json"
        summary = self.call("agent", "draft", "--input", src, "--name", "杯子",
                            "--headers-json", schema, "-o", dest)
        self.assertEqual(summary["row_count"], 2)
        draft = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual(draft["rows"], [["001", "杯子,蓝色"], ["002", "多行\n说明"]])
        self.assertEqual(draft["headers"][0]["description"], "商品编号")
        export = self.file("另一份导出.json", {"data": {
            "table_name": "杯子", "headers": [{**draft["headers"][0], "header_id": "abc"}, "说明"],
            "cell_data": [{"cell_value": row} for row in draft["rows"]], "count": 2}})
        self.assertTrue(self.call("agent", "verify", dest, export)["verified"])
        self.assertTrue(self.call("agent", "verify-table", "--input", src, "--headers-json", schema,
                                  "--against", export)["verified"])

    def test_required_and_blank_are_distinct(self):
        source = self.file("records.json", [{"编号": "001", "余量": 0}, {"编号": False, "备注": "  "}])
        check = self.call("agent", "check", source, "--required", "编号", "--required", "余量",
                          "--required", "单位", code=1)
        self.assertEqual(check["missing_columns"], ["单位"])
        self.assertEqual(check["missing_cells"], [{"column": 2, "field": "余量", "row": 2}])
        self.assertTrue(self.call("agent", "check", source, "--field", "编号")["complete"])
        all_fields = self.call("agent", "check", source, "--header-field", "description", code=1)
        self.assertEqual(all_fields["missing_cell_count"], 3)
        self.assertEqual(all_fields["missing_attribute_count"], 3)

    def test_verify_full_grid_and_partial_page(self):
        src = self.file("a.json", '{"headers":[{"name":"售价","unit":"元"},"库存"],"rows":[[12.30,0],[22,1]]}')
        dest = self.file("b.json", {"table": {"headers": [{"name": "售价", "unit": "分"}, "可售"]},
                                   "count": 2, "rows": [{"售价": "12.30", "可售": "5"}]})
        result = self.call("agent", "verify", src, dest, code=1)
        self.assertFalse(result["verified"])
        self.assertEqual(result["metadata_change_count"], 2)
        self.assertIn("一页", result["issues"][0])
        self.assertEqual(result["changed_cell_count"], 3)
        self.assertEqual(result["changed_cells"][0], {"row": 1, "column": 2, "expected": "0", "actual": "5"})
        self.assertIsNone(result["changed_cells"][1]["actual"])

    def test_identical_partial_export_is_not_verified(self):
        src = self.file("表.csv", "款号\n001\n")
        partial = {"table": {"headers": ["款号"]}, "query": {"page": 2}, "rows": [{"款号": "001"}]}
        result = self.call("agent", "verify", src, "-", stdin=json.dumps(partial), code=1)
        self.assertEqual(result["changed_cell_count"], 0)
        self.assertFalse(result["verified"])
        self.assertIn("第 2 页", result["issues"][0])

    def test_missing_export_cell_is_distinct_from_saved_blank(self):
        src = self.file("表.csv", "款号,备注\n001,\n")
        export = {"headers": ["款号", "备注"], "cell_data": [{"cell_value": ["001"]}]}
        result = self.call("agent", "verify", src, "-", stdin=json.dumps(export), code=1)
        self.assertFalse(result["verified"])
        self.assertIn("1 个单元格", result["issues"][0])
        export["cell_data"][0]["cell_value"].append(None)
        self.assertTrue(self.call("agent", "verify", src, "-", stdin=json.dumps(export))["verified"])

    def test_unlabelled_and_duplicate_columns_keep_values(self):
        src = self.file("列.csv", "编号,编号\n01,02,03\n04,05,\n", "utf-8-sig")
        draft = self.call("agent", "draft", src, code=1)
        self.assertEqual(draft["rows"], [["01", "02", "03"], ["04", "05", ""]])
        self.assertEqual(len(draft["issues"]), 2)
        schema = self.file("新表头.json", ["甲", "乙", "丙"])
        repaired = self.call("agent", "draft", src, "--headers-json", schema)
        self.assertEqual(repaired["issues"], [])

    def test_xlsx_multisheet_cached_values_links_and_bad_cell(self):
        path = self.root / "示意.xlsx"
        with ZipFile(path, "w") as z:
            z.writestr("xl/workbook.xml", '<workbook xmlns:r="urn:r"><sheets><sheet name="商品" r:id="a"/>'
                       '<sheet name="附表" r:id="b"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<Relationships>'
                       '<Relationship Id="a" Target="/xl/worksheets/a.xml"/>'
                       '<Relationship Id="b" Target="worksheets/b.xml"/></Relationships>')
            z.writestr("xl/sharedStrings.xml", '<sst><si><r><t>编</t></r><r><t>号</t></r></si></sst>')
            z.writestr("xl/worksheets/a.xml", '<worksheet xmlns:r="urn:r"><sheetData>'
                       '<row><c r="A2" t="s"><v>0</v></c><c r="B2" t="str"><v>库存</v></c>'
                       '<c r="C2" t="str"><v>备注</v></c><c r="D2" t="str"><v>链接</v></c></row>'
                       '<row><c r="A3" t="inlineStr"><is><t>001</t></is></c>'
                       '<c r="B3"><f>2-2</f><v>0</v></c><c r="D3" t="str"><v>点此</v></c></row>'
                       '</sheetData><hyperlinks><hyperlink ref="D3" r:id="web"/></hyperlinks></worksheet>')
            z.writestr("xl/worksheets/_rels/a.xml.rels", '<Relationships>'
                       '<Relationship Id="web" Target="https://merchant.invalid/001"/></Relationships>')
            z.writestr("xl/worksheets/b.xml", '<worksheet><sheetData><row><c t="str"><v>数量</v></c></row>'
                       '<row><c r="A2"><f>1+1</f></c></row><row><c r="A3"><v>4</v></c></row>'
                       '</sheetData></worksheet>')
        result = self.call("agent", "draft", path)
        self.assertEqual(result["sheet"], "商品")
        self.assertEqual(result["headers"][0]["header_name"], "编号")
        self.assertEqual(result["rows"], [["001", "0", "", "https://merchant.invalid/001"]])
        other = self.call("agent", "draft", path, "--sheet", "附表", code=1)
        self.assertEqual(other["rows"], [[""], ["4"]])
        self.assertIn("A2", other["issues"][0])
        self.assertIn("商品", self.call("agent", "draft", path, "--sheet", "不存在", code=1)["error"])

    def test_response_only_nested_union(self):
        sample = {"ok": True, "rows": [None, {"id": "001", "price": 1}, {"price": 1.5, "qty": 0}],
                  "empty": [], "unknown": None}
        draft = self.call("open", "draft", "-f", "-", stdin=json.dumps(sample))
        ok, rows, empty, unknown = draft["output_config"]
        self.assertEqual(ok["type"], "boolean")
        self.assertEqual([f["type"] for f in rows["items"]["children"]], ["string", "number", "integer"])
        self.assertEqual(empty["items"]["type"], "待核实")
        self.assertEqual(unknown["type"], "待核实")
        self.assertEqual(draft["input_binding"], [])

    def test_raw_response_named_response_and_records(self):
        sample = self.file("响应.json", {"response": {"flag": True}, "status": "ok"})
        fields = self.call("open", "draft", sample)["output_config"]
        self.assertEqual([f["name"] for f in fields], ["response", "status"])
        records = self.file("库存.json", [{"sku": "001"}, {"qty": 0}])
        fields = self.call("open", "draft", "--response", records)["output_config"]
        self.assertEqual([f["name"] for f in fields], ["sku", "qty"])

    def test_all_native_actions_can_be_previewed_before_the_command(self):
        routes = self.call("open", "routes")
        for action, route in routes.items():
            with self.subTest(action=action):
                method, url = route.split(" ", 1)
                args = ["open", "--preview", action]
                if "{id}" in url:
                    args.append("001")
                if method in ("POST", "PUT"):
                    args.extend(["-f", "-"])
                preview = self.call(*args, stdin="{}")
                self.assertFalse(preview["sent"])
                self.assertEqual(preview["method"], method)
                self.assertEqual(preview["url"].split("?")[0], url.replace("{id}", "001"))

    def test_draft_to_offline_preview(self):
        sample = self.file("样例.json", {"request": {"rows": [{"id": "001"}], "page": 1, "token": "mock-secret"},
                                      "attrs": {"rows[].id": "platform_goods_id"}, "response": {"ok": True}})
        dest = self.root / "字段.json"
        self.call("open", "draft", sample, "-o", dest)
        result = self.call("open", "preview", "-f", dest, "--url", "https://merchant.invalid",
                           "--http-method", "post", "--id", "22")
        self.assertFalse(result["sent"])
        self.assertFalse(result["would_write"])
        body = result["body"]
        self.assertEqual(body["id"], "22")
        self.assertEqual(body["http_method"], "POST")
        self.assertEqual(body["input_binding"][0]["items"]["children"][0]["attr"], "platform_goods_id")
        self.assertEqual(body["input_binding"][1]["source"], "待填写")
        self.assertEqual(body["test_values"]["rows"][0]["id"], "001")
        self.assertNotIn("mock-secret", dest.read_text(encoding="utf-8"))

    def test_write_preview_masks_secrets_and_never_sends(self):
        data = {"url": "https://merchant.invalid/demo?access_token=dummy1",
                "headers": [{"key": "Authorization", "value": "dummy2", "sensitive": True},
                            {"key": "X-Custom", "value_env": "UNSET_KEY"}],
                "test_values": {"clientSecret": "dummy3"}}
        out = self.root / "预览.json"
        summary = self.call("open", "openapi-update", "abc/2", "--preview", "--file", "-", "-o", out,
                            "--open-path", "/custom/v2", "-q", "api_key=dummy4", stdin=json.dumps(data))
        self.assertTrue(summary["would_write"])
        self.assertFalse(summary["sent"])
        raw = out.read_text(encoding="utf-8")
        self.assertNotIn("dummy", raw)
        preview = json.loads(raw)
        self.assertEqual(preview["method"], "PUT")
        self.assertEqual(preview["url"], "https://fuke.invalid/custom/v2/connections/openapi/abc%2F2?api_key=***")
        self.assertEqual(preview["body"]["headers"][1]["value"], "***")
        self.login.assert_not_called()
        self.http.assert_not_called()

    def test_routes_query_and_offline_detail_export(self):
        routes = self.call("open", "routes")
        self.assertIn("/csrc/api/v1/user/account-summary", routes["access"])
        listing = self.call("open", "preview", "list", "-q", "tag=a", "-q", "tag=b", "-q", "page=4")
        query = parse_qs(urlsplit(listing["url"]).query)
        self.assertEqual(query["modes"], ["2"])
        self.assertEqual(query["tag"], ["a", "b"])
        self.assertEqual(query["page"], ["4"])
        detail = {"data": {"mode": 2, "http_method": "GET", "url": "https://merchant.invalid", "name": "demo",
                           "headers": [{"key": "X-Key", "sensitive": True}],
                           "methods": [{"config": {"test_values": {"sku": "A"}}}]}}
        export = self.call("open", "export", "-f", "-", stdin=json.dumps(detail))
        self.assertTrue(export["headers"][0]["keep_existing"])
        self.assertEqual(export["test_values"], {"sku": "A"})
        self.assertFalse(self.call("open", "preview", "openapi-create", "-f", "-", stdin=json.dumps(export))["sent"])

    def test_simulated_native_request_and_business_failure(self):
        self.login.side_effect = None
        self.login.return_value = {"token": "local-fixture"}
        self.http.side_effect = None
        send = self.http.return_value.open
        summary = io.BytesIO(b'{"status_code":200,"data":{"open_platform_enabled":1,"other":"irrelevant"}}')
        summary.status = 200
        send.return_value = summary
        self.assertEqual(self.call("open", "access"), {"open_platform_enabled": 1})
        reply = io.BytesIO(b'{"status_code":200,"data":{"success":false,"token":"private"}}')
        reply.status = 200
        send.return_value = reply
        result = self.call("open", "openapi-create", "--request-id", "example", "-f", "-",
                           stdin='{"name":"demo"}', code=1)
        self.assertEqual(result, {"success": False, "token": "***"})
        req = send.call_args.args[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("X-token"), "local-fixture")
        self.assertEqual(req.get_header("X-request-id"), "example")
        self.assertEqual(json.loads(req.data), {"name": "demo"})
        detail = io.BytesIO(b'{"status_code":200,"data":{"connection_id":"demo","mode":2}}')
        detail.status = 200
        send.side_effect = [detail, TimeoutError()]
        error = self.call("open", "delete", "demo", "--request-id", "example", code=1)
        self.assertIn("写入结果未知", error["error"])
        self.assertIn("example", error["error"])
        self.assertEqual(send.call_count, 4)


if __name__ == "__main__":
    unittest.main()
