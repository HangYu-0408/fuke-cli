"""Offline replay of the Open Platform UI contract. No account or network required."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fuke import cli
from fuke.state import Context


def response(data):
    body = BytesIO(json.dumps({"status_code": 200, "data": data}).encode())
    body.status = 200
    return body


def connection():
    return {
        "connection_id": "example/42", "mode": 2, "name": "库存", "product": 1,
        "url": "https://merchant.invalid/demo", "http_method": "GET",
        "headers": [{"key": "X-App", "sensitive": False, "value_set": True, "value": "demo-app"},
                    {"key": "X-Key", "sensitive": True, "value_set": True, "value": ""}],
        "methods": [{"method_id": "method", "config": {
            "input_binding": [{"name": "sku", "type": "string", "source": "attr", "attr": "focus_sku_id"}],
            "test_values": {"sku": "001"}, "output_config": [{"name": "total", "type": "integer"}],
            "status_fields": []}}],
    }


class OpenRequests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.start(patch.dict(os.environ, {"FUKE_HOME": tmp.name,
                                            "FUKE_ORIGIN": "https://fuke.invalid/gate/csrc/api/v3"}, clear=True))
        self.load = self.start(patch.object(Context, "load", return_value={"token": "center"}))
        self.customer = self.start(patch("fuke.accounts.shop_client"))
        self.customer.return_value._token = "delegated"
        self.send = self.start(patch("urllib.request.build_opener")).return_value.open

    def start(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def call(self, *args, data=None, code=0):
        out = StringIO()
        with redirect_stdout(out), patch("sys.stdin", StringIO(json.dumps(data))):
            actual = cli.main(["open", *args, "--json"])
        self.assertEqual(actual, code, out.getvalue())
        return json.loads(out.getvalue())

    def test_delegated_access_and_log_filters(self):
        self.send.side_effect = [
            response({"open_platform_mcp": 1, "open_platform_openapi": 1, "plan": "unrelated"}),
            response({"total": "1", "list": [{"invocation_id": "inv"}]}),
        ]
        access = self.call("access", "--role", "admin", "--customer-id", "12")
        self.assertEqual(access, {"open_platform_openapi": 1})
        self.assertEqual(self.customer.call_args.args[1:], (12, None))
        self.call("logs", "--role", "admin", "--customer", "示例负责人", "--days", "30",
                  "-q", "result=2", "-q", "page=2", "-q", "connection_name=库存")
        self.assertEqual(self.customer.call_args.args[1:], (None, "示例负责人"))
        access_req, logs_req = [call.args[0] for call in self.send.call_args_list]
        self.assertTrue(access_req.full_url.endswith("/gate/csrc/api/v3/user/account-summary"))
        url = urlsplit(logs_req.full_url)
        self.assertEqual(url.path, "/gate/api/open-platform/v1/invocations")
        params = parse_qs(url.query)
        self.assertEqual(params["page"], ["2"])
        self.assertEqual(params["result"], ["2"])
        self.assertEqual(params["connection_name"], ["库存"])
        self.assertTrue(params["start_time"][0].endswith("T00:00:00+08:00"))
        for req in (access_req, logs_req):
            self.assertEqual(req.get_header("X-token"), "delegated")
        self.load.assert_not_called()

    def test_local_detail_uses_connection_id_and_method_config(self):
        item = connection()
        data = self.call("export", "--for-test", "-f", "-", data={"data": item})
        self.assertEqual(data["id"], item["connection_id"])
        self.assertEqual(data["headers"][0]["value_env"], "MERCHANT_HEADER_1")
        self.assertTrue(data["headers"][1]["keep_existing"])
        self.assertEqual(data["test_values"], {"sku": "001"})
        self.assertNotIn("demo-app", json.dumps(data))
        self.assertNotIn("id", self.call("export", "-f", "-", data=item))
        self.load.assert_not_called()
        self.send.assert_not_called()

    def test_saved_openapi_test_uses_one_customer_session_and_reuses_headers(self):
        self.send.side_effect = [response(connection()), response({"success": True, "http_status": 200})]
        self.call("test", "example/42", "--type", "admin", "--customer-id", "12")
        self.customer.assert_called_once()
        first, second = [call.args[0] for call in self.send.call_args_list]
        self.assertEqual(first.get_method(), "GET")
        self.assertTrue(first.full_url.endswith("/connections/example%2F42"))
        self.assertEqual(second.get_method(), "POST")
        self.assertTrue(second.full_url.endswith("/connections/openapi:test"))
        self.assertEqual(second.get_header("X-token"), "delegated")
        body = json.loads(second.data)
        self.assertEqual(body["id"], "example/42")
        self.assertEqual(body["headers"][0]["value"], "demo-app")
        self.assertTrue(body["headers"][1]["keep_existing"])
        self.assertNotIn("name", body)
        self.assertEqual(body["test_values"], {"sku": "001"})

    def test_saved_test_preview_needs_no_login(self):
        result = self.call("preview", "test", "example/42", "--type", "admin")
        self.assertFalse(result["sent"])
        self.assertFalse(result["would_write"])
        self.assertTrue(result["detail_url"].endswith("/connections/example%2F42"))
        self.assertTrue(result["url"].endswith("/connections/openapi:test"))
        self.call("test", code=1)
        self.customer.assert_not_called()
        self.send.assert_not_called()
        self.load.assert_not_called()

    def test_only_openapi_is_available_in_routes_previews_and_local_exports(self):
        routes = self.call("routes")
        self.assertFalse(any("mcp" in name for name in routes))
        for op in ("mcp-discover", "mcp-test", "mcp-create", "mcp-update"):
            self.call(op, code=1)
            self.call("preview", op, code=1)
        self.call("preview", "list", "-q", "modes=1", code=1)
        for mode in (1, "1", "MCP", 9):
            item = dict(connection(), mode=mode)
            self.call("export", "-f", "-", data=item, code=1)
            self.call("export", "-f", "-", "--for-test", data=item, code=1)
            self.call("preview", "openapi-test", "-f", "-", data=item, code=1)
        self.send.assert_not_called()
        self.load.assert_not_called()

    def test_mixed_results_only_return_api_connections_and_logs(self):
        entries = [{"id": 1, "mode": 1}, {"id": 2, "mode": "2"}, {"id": 3, "http_method": "GET"}]
        self.send.side_effect = [response({"list": entries, "total": 3}), response({"connections": entries}),
                                 response({"list": entries}), response({"invocation": {"mode": 1}})]
        listing = self.call("list")
        self.assertEqual(listing["list"], entries[1:])
        self.assertEqual(listing["total"], 2)
        url = urlsplit(self.send.call_args.args[0].full_url)
        self.assertEqual(parse_qs(url.query)["modes"], ["2"])
        self.assertEqual(self.call("methods")["connections"], entries[1:])
        self.assertEqual(self.call("logs")["list"], entries[1:])
        self.call("log", "other", code=1)

    def test_non_api_detail_never_reaches_delete_references_or_test(self):
        for action in ("detail", "references", "export", "test", "delete"):
            with self.subTest(action=action):
                self.send.reset_mock()
                self.send.return_value = response(dict(connection(), mode=1))
                self.assertIn("OpenAPI", self.call(action, "example/42", code=1)["error"])
                self.send.assert_called_once()
                self.assertEqual(self.send.call_args.args[0].get_method(), "GET")

    def test_deletion_checks_identity_and_accepts_legacy_openapi_details(self):
        for item in ({}, {"connection_id": "other", "mode": 2}, {"tools": []}):
            self.send.reset_mock()
            self.send.return_value = response(item)
            self.call("delete", "42", code=1)
            self.send.assert_called_once()
        self.send.reset_mock()
        legacy = {"id": "42", "http_method": "GET", "url": "https://merchant.invalid", "name": "example"}
        self.assertEqual(self.call("export", "-f", "-", data=legacy)["http_method"], "GET")
        self.send.side_effect = [response(legacy), response({"success": True})]
        self.call("delete", "42", "--role", "admin", "--customer-id", "12")
        self.customer.assert_called_once()
        self.assertEqual([call.args[0].get_method() for call in self.send.call_args_list], ["GET", "DELETE"])

    def test_mock_openapi_actions(self):
        for op, method, path, with_id, saved in (
            ("openapi-create", "POST", "openapi", False, True),
            ("openapi-update", "PUT", "openapi/42", True, True),
            ("openapi-test", "POST", "openapi:test", True, False),
            ("delete", "DELETE", "42", True, True),
        ):
            with self.subTest(op=op):
                self.send.side_effect = ([response({"connection_id": "42", "mode": 2})]
                                         if method == "DELETE" else []) + [response({"success": True})]
                args = [op, "--request-id", "example"]
                if with_id:
                    args += ["--id", "42"]
                if method != "DELETE":
                    args += ["-f", "-"]
                self.call(*args, data={"url": "https://merchant.invalid"})
                req = self.send.call_args.args[0]
                self.assertEqual(req.get_header("X-token"), "center")
                self.assertEqual(req.get_method(), method)
                self.assertTrue(req.full_url.endswith("/connections/" + path))
                self.assertEqual(req.get_header("X-request-id"), "example" if saved else None)
                if req.data:
                    self.assertEqual(json.loads(req.data).get("id"), None if saved else "42")

    def test_invocation_private_values_are_masked(self):
        self.send.return_value = response({
            "mcp_session_id": "internal",
            "request_headers": '{"Authorization":"internal"}',
            "response_body": '{"token":"internal","count":5}',
        })
        result = self.call("log", "inv")
        self.assertNotIn("internal", json.dumps(result))
        self.assertEqual(json.loads(result["response_body"])["count"], 5)


if __name__ == "__main__":
    unittest.main()
