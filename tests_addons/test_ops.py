"""The live endpoints are replaced at HTTP transport level; no customer data required."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import OpenerDirector
from zipfile import ZipFile

from fuke.addons import ops
from fuke.addons._ops_files import read, save
from fuke.addons._ops_api import Service


class Operations(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("FUKE_")}
        env.update(FUKE_STORE="file", FUKE_HOME=folder.name, FUKE_BASE_URL="https://api.example.invalid")
        scope = patch.dict(os.environ, env, clear=True)
        scope.start()
        self.addCleanup(scope.stop)
        self.calls = []
        self.groups = [{"id": 3, "name": "售后"}, {"id": 4, "name": "退款"}]
        self.accounts = [{"ID": 100 + i, "userName": f"测试:客服{i}", "shopId": 12,
                          "phone": str(100 + i), "typeIds": [3]} for i in range(3)]
        self.shops = [{"shop_id": 12, "shop_name": "演示", "platform_type": "pdd", "enable": 1},
                      {"shop_id": 13, "shop_name": "演示", "platform_type": "jd", "enable": 1}]
        self.detail = {"id": 42, "user_id": 77, "authority_id": 1, "level": 3, "phone": "",
                       "company_name": "演示公司", "customer_level": "示例", "shops": []}
        self.selected = False
        self.task = {"status": "done", "task_id": "001", "success_count": 6, "failed_count": 0}
        self.task_missing = False
        self.lost_response = False
        self.staff = ["--role", "admin", "--customer-id", "77"]
        for role in ("center", "admin"):
            ctx = Service(ops.parser().parse_args(["shops", "--role", role])).ctx
            ctx.save(user_id=77 if role == "center" else 1, token=f"mock-{role}")
        requests = patch.object(OpenerDirector, "open", side_effect=self.open)
        requests.start()
        self.addCleanup(requests.stop)

    def open(self, request, **kwargs):
        url = urlsplit(request.full_url)
        self.assertEqual(url.hostname, "api.example.invalid")
        path = url.path.split("/v1/")[-1]
        form = "multipart" in request.get_header("Content-type", "")
        body = request.data if form else json.loads(request.data or b"{}")
        query = parse_qs(url.query)
        self.calls.append((path, request.get_method(), body, query))
        token = request.get_header("X-token")
        if path.startswith(("backend/", "customer-management/", "base/getToken")):
            self.assertEqual(token, "mock-admin")
        else:
            self.assertIn(token, ("mock-center", "mock-client"))
        response = self.respond(path, body, query)
        return io.BytesIO(json.dumps(response).encode())

    def respond(self, path, body, query):
        def ok(data):
            return {"code": 0, "data": data}
        if path == "base/getTokenByUserId":
            self.assertEqual(body["id"], 77)
            return ok({"token": "mock-client", "user": {"ID": 77}})
        if path == "user/getUserInfo":
            return ok({"userInfo": {"ID": 77, "userName": "sample", "parent_id": 0}})
        if path == "shop/listByUidAndType/77":
            return [{"id": 12, "name": "演示", "platform": "pdd", "question_num": 66,
                     "reply_question_num": 44, "reception_rate": 66.6, "usage_points": 12,
                     "usage_power": 7, "reply_intercept_usage": 9, "dialogue_test_usage": 3,
                     "open_platform_connection_usage": 1, "open_platform_connection_points": 8,
                     "open_platform_workorder_usage": 5, "open_platform_workorder_points": 20}]
        if path == "backend/customer-management/get-detail/77":
            return ok(self.detail)
        if path == "backend/base/get-platform-list":
            return ok([{"platform_type": "pdd", "platform_name": "拼多多"}])
        if path == "customer-management/get-detail/77/shops":
            idx = int(query["page"][0]) - 1
            return ok({"total": len(self.shops), "shops": self.shops[idx:idx + 1]})
        if path == "customer-management/updateShopEnable":
            self.assertEqual(set(body), {"shop_id", "enable"})
            next(s for s in self.shops if s["shop_id"] == body["shop_id"])["enable"] = body["enable"]
            return ok({})
        if path == "shop/getShopToken/12":
            return ok({"status": 1, "access_token": "mock-platform", "expire_date": "2099-01-01",
                       "auth_url": "https://example.invalid/start"})
        if path == "erp/accounts":
            return ok([{"id": 4, "name": "示例账户", "status": "active",
                        "authUrl": "https://example.invalid/start"}])
        if path == "userTypes/getTypes":
            return ok(self.groups)
        if path == "userTypes/create":
            self.groups.append(dict(body, id=9))
            return ok({})
        if path == "userTypes/update":
            next(row for row in self.groups if row["id"] == body["id"])["name"] = body["name"]
            return ok({})
        if path == "userTypes/delete/9":
            self.groups[:] = [g for g in self.groups if g["id"] != 9]
            return ok({})
        if path == "user/getUserList":
            self.assertEqual(body["shopId"], 12)
            users = [u for u in self.accounts if body["keyword"] in u["userName"]]
            idx = body["page"] - 1
            return ok({"list": users[idx:idx + 1], "total": len(users)})
        if path == "user/setUserTypes":
            next(u for u in self.accounts if u["ID"] == body["id"])["typeIds"] = body["userTypeIds"]
            if self.lost_response:
                raise TimeoutError()
            return ok(None)
        if path == "kb/getShopKBQaIndustryList":
            return ok([{"industry_id": 5, "is_selected": self.selected}])
        if path in ("kb/subscribeIndustry", "kb/unsubscribeIndustry"):
            self.selected = "unsubscribe" not in path
            return ok(None)
        if path == "shop/getShopByShopCode/test":
            return ok({"ID": 9})
        if path == "shop/syncShopData":
            self.assertEqual(body["shop_id"], 9)
            return ok(getattr(self, "sync_result", {"task_id": 70}))
        if path == "qa/question/12":
            return [{"question": q} for q in body["questions"]]
        if path == "kb/importKBQaCSV":
            self.assertIn(b'name="file"', body)
            self.assertIn(b'name="shop_id"', body)
            return ok(getattr(self, "submitted", {"task_id": "001", "shop_id": 12, "already_running": False}))
        if path == "kb/importKBQaCSV/task":
            if self.task_missing:
                return {"status_code": 400, "message": "导入任务不存在"}
            return ok(self.task)
        raise AssertionError(path)

    def cli(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as output:
            rc = ops.main([str(x) for x in args])
        text = output.getvalue()
        self.assertNotIn("mock-", text)
        self.assertEqual(rc, code, text)
        return json.loads(text)

    def file(self, rows, name="rows.json"):
        p = self.root / name
        p.write_text(json.dumps(rows), encoding="utf-8")
        return p

    def test_platforms_customer_and_staff_listing(self):
        self.assertEqual(self.cli("platforms", *self.staff)["items"][0]["platform_type"], "pdd")
        self.assertEqual(self.cli("customer", *self.staff)["data"]["id"], 42)
        self.assertEqual(self.cli("shops", *self.staff)["count"], 2)
        self.assertEqual(self.cli("customer", *self.staff)["data"]["company_name"], "演示公司")

    def test_customer_view_exports_only_shop_and_authorization_fields(self):
        shop = {"id": 12, "name": "演示", "platform": "pdd"}
        for identity in ((*self.staff, "--customer-view"), ("--role", "center")):
            path = self.root / "名册.json"
            data = self.cli("shops", *identity, "--out", path)
            self.assertEqual(data["items"], [shop])
            self.assertEqual(read(path)["items"], [shop])
            result = self.cli("authorizations", *identity)
            self.assertEqual(result["items"], [{**shop, "authorization_status": 1, "authorization_label": "已授权",
                                               "expire_date": "2099-01-01", "platform_shop_name": None}])

    def test_customer_output_only_uses_configuration_fields(self):
        self.detail.update(remaining_points=20, actual_balance_power=5, custom_agent_limit=10,
                           shops=[{"shop_id": 12, "question_num": 66, "reception_rate": 2,
                                   "usage_points": 1, "open_platform_workorder_usage": 3}])
        data = self.cli("customer", *self.staff)["data"]
        self.assertEqual(data["custom_agent_limit"], 10)
        self.assertNotIn("remaining_points", data)
        self.assertNotIn("actual_balance_power", data)
        self.assertEqual(data["shops"], [{"shop_id": 12}])

    def test_authorization_status_and_account_lookup_only(self):
        self.shops[0]["platform_auth_url"] = "https://example.invalid/start"
        item = self.cli("authorizations", *self.staff, "--shop-id", 12)["items"][0]
        self.assertEqual(item["authorization_label"], "已授权")
        self.assertEqual(item["expire_date"], "2099-01-01")
        self.assertNotIn("platform_auth_url", item)
        result = self.cli("erp-accounts", *self.staff)
        self.assertEqual(result["data"], [{"id": 4, "name": "示例账户", "status": "active"}])
        self.assertTrue(all(m == "GET" for path, m, *_ in self.calls if path.startswith(("erp/", "shop/"))))

    def test_removed_operations_do_not_run_in_batch_or_alone(self):
        removed = ["shop-add", "platform-link", "erp-link", "erp-refresh", "company", "import-receipt", "file-logs"]
        for op in removed:
            self.assertEqual(self.cli(op, *self.staff, code=2)["status"], "error")
        result = self.cli("batch", *self.staff, "-f", self.file([{"action": op} for op in removed]), code=1)
        self.assertEqual(result["issues"], len(removed))
        self.assertTrue(all(row["status"] == "failed" for row in result["items"]))
        self.assertEqual(self.calls, [])

    def test_retired_parameters_in_commands_and_batch_do_not_send_requests(self):
        file = self.file([], "导入.xlsx")
        for option, value in (("--file-log", True), ("--file-url", "旧文件"), ("--synergy-url", "旧地址")):
            args = [option] if value is True else [option, value]
            self.cli("import-submit", "--shop-id", 12, "-f", file, *args, code=2)
            row = {"action": "import-submit", "input": str(file), "shop_id": 12, option[2:].replace("-", "_"): value}
            self.cli("batch", "-f", self.file([row]), code=1)
        for action in ("shops", "authorizations"):
            for args in (("--statistics",), ("--start-time", 5), ("--end-time", 9)):
                self.cli(action, *self.staff, *args, code=2)
        self.assertTrue({"企业名称", "公司名称", "客户档案编号"}.isdisjoint(ops.ALIASES))
        self.assertFalse(self.calls)

    def test_shop_state_preview_write_and_no_change(self):
        args = ("shop-state", *self.staff, "--shop", "演示", "--platform", "京东", "--enable", 2)
        self.assertFalse(self.cli(*args, "--preview")["sent"])
        self.assertEqual(self.shops[1]["enable"], 1)
        self.assertEqual(self.cli(*args)["status"], "verified")
        self.assertEqual(self.cli(*args)["status"], "unchanged")
        self.assertEqual([row["enable"] for row in self.shops], [1, 2])
        changes = [(p, b) for p, m, b, _ in self.calls if m == "POST"]
        self.assertEqual(changes, [("customer-management/updateShopEnable", {"shop_id": 13, "enable": 2})])

    def test_bulk_enable_and_disable_from_spreadsheet(self):
        self.shops[1]["enable"] = 2
        file = self.root / "状态.xlsx"
        save(file, {"items": [{"主账号编号": 77, "店铺编号": 12, "启停值": 2},
                              {"主账号编号": 77, "店铺编号": 13, "启停值": 1}]})
        args = ("batch", "--role", "admin", "--action", "shop-state", "-f", file)
        plan = self.cli(*args, "--preview")
        self.assertEqual([item["status"] for item in plan["items"]], ["preview", "preview"])
        self.assertEqual([shop["enable"] for shop in self.shops], [1, 2])
        result = self.cli(*args)
        self.assertEqual([item["status"] for item in result["items"]], ["verified", "verified"])
        self.assertEqual([shop["enable"] for shop in self.shops], [2, 1])

    def test_state_batch_continues_after_unmatched_store(self):
        file = self.file([{"店铺编号": 999, "启停值": 2}, {"店铺编号": 12, "启停值": 2}])
        result = self.cli("batch", *self.staff, "--action", "shop-state", "--input", file, code=1)
        self.assertEqual(result["issues"], 1)
        self.assertEqual(result["items"][1]["status"], "verified")
        self.assertEqual(len(result["retry"]), 1)

    def test_group_discovery_and_offline_matching(self):
        target = self.root / "sample.json"
        accounts = self.cli("accounts", *self.staff, "--shop-id", 12, "--out", target)
        self.assertEqual(accounts["count"], 3)
        self.calls.clear()
        file = self.file([{"账号": "客服1", "昵称": "客服1", "分组": "退款"},
                          {"phone": "100", "group": "售后"}, {"account": "客服8", "group": "售后"}])
        result = self.cli("groups-plan", "-f", file, "--snapshot", target, code=1)
        self.assertEqual([a["status"] for a in result["items"]], ["ready", "unchanged", "not_found"])
        self.assertEqual(self.calls, [])

    def test_create_new_group_and_ambiguous_post_readback(self):
        self.lost_response = True
        file = self.file([{"account": "测试:客服0", "group": "调研"}])
        result = self.cli("groups-apply", "-f", file, "--shop-id", "12", "--create-missing")
        self.assertEqual(result["items"][0]["status"], "verified")
        self.assertEqual(result["items"][0]["after_type_ids"], [9])
        self.assertEqual(len([c for c in self.calls if c[0] == "user/setUserTypes"]), 1)

    def test_ambiguous_account_and_spreadsheet_conflicts(self):
        file = self.file([{"account": "客服0", "group": "退款"}, {"account": "客服0", "group": "售后"},
                          {"id": 102, "shop_id": 99, "group": "退款"}])
        result = self.cli("groups-apply", "-f", file, "--shop-id", "12", code=1)
        self.assertTrue(all(i["status"] == "conflict" for i in result["items"]))
        self.assertFalse(any(c[0] == "user/setUserTypes" for c in self.calls))

    def test_industry_readback_and_question_match(self):
        for name in ("subscribe", "unsubscribe"):
            result = self.cli(name, "--shop-id", 12, "--industry-id", 5)
            self.assertEqual(result["status"], "verified")
        self.assertEqual(len(self.cli("match", "--shop-id", 12, "-q", "甲", "-q", "乙")["data"]), 2)

    def test_template_preview_and_dispatch(self):
        args = ("sync", "--shop-id", 12, "--modules", "问答,表格知识,23")
        self.assertEqual(self.cli(*args, "--source-shop-id", 9, "--preview")["body"]["sync_modules"], [1, 14, 23])
        self.assertFalse(self.calls)
        self.assertEqual(self.cli(*args, "--code", "test")["status"], "submitted")

    def test_xlsx_and_csv_preserve_long_ids_and_link(self):
        for suffix in (".xlsx", ".csv"):
            path = self.root / ("导出" + suffix)
            row = {"id": "01234567890123456789", "地址": "https://example.invalid?a=2&b=3"}
            save(path, {"items": [row]})
            self.assertEqual(read(path), [row])
            if suffix == ".xlsx":
                with ZipFile(path) as book:
                    style = book.read("xl/styles.xml")
                    self.assertIn(b'val="single"', style)
                    self.assertIn(b'style="thick"', style)

    def test_sync_data_handles_real_summary_and_module_results(self):
        args = ["sync", "--shop-id", "12", "--source-shop-id", "9", "--modules", "自定义知识库"]
        self.sync_result = {"success_count": 1, "failed_count": 0, "total": 1}
        self.assertEqual(self.cli(*args)["status"], "done")
        sent = [body for path, _, body, _ in self.calls if path == "shop/syncShopData"]
        self.assertEqual(sent, [{"shop_id": 9, "sync_shop_ids": [12], "sync_modules": [2],
                                 "sync_timeliness": 0, "replace": False}])
        self.sync_result.update(success_count=0, failed_count=1)
        self.assertEqual(self.cli(*args, code=1)["status"], "failed")
        self.sync_result.update(success_count=1, failed_count=0, shop_results=[
            {"module_results": [{"module_id": 2, "status": "skipped", "skipped_reason": "已有同名场景"}]}])
        partial = self.cli(*args, code=1)
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["issues"][0]["skipped_reason"], "已有同名场景")

    def test_temporary_account_group_roundtrip(self):
        before = self.cli("groups", *self.staff)["items"]
        self.cli("group-create", *self.staff, "--name", "演示组")
        flags = [*self.staff, "--group-id", "9"]
        self.assertEqual(self.cli("group-rename", *flags, "--name", "临时组")["status"], "verified")
        plan = self.cli("group-delete", *flags, "--preview")
        self.assertEqual(plan["before"], "临时组")
        self.assertFalse(plan["sent"])
        self.assertEqual(self.cli("group-delete", *flags)["status"], "verified")
        self.assertFalse(self.cli("group-delete", *flags)["sent"])
        self.assertEqual(self.cli("groups", *self.staff)["items"], before)
        self.assertEqual([(p, m) for p, m, *_ in self.calls if p.startswith("userTypes/") and m != "GET"],
                         [("userTypes/create", "POST"), ("userTypes/update", "PUT"),
                          ("userTypes/delete/9", "DELETE")])

    def test_template_and_knowledge_import(self):
        path = self.root / "知识.xlsx"
        self.cli("import-template", "--out", path)
        self.assertEqual(self.cli("import-check", "-f", path)["count"], 0)
        self.cli("import-build", "-f", self.file([{"question": "红色", "content": "有货"}]), "--out", path)
        self.assertEqual(self.cli("import-check", "-f", path)["items"][0]["question"], "红色")
        self.assertFalse(self.cli("import-submit", "--shop-id", 12, "-f", path, "--preview")["sent"])
        self.assertFalse(self.calls)
        result = self.cli("import-submit", "--shop-id", 12, "-f", path, "--wait")
        self.assertEqual(result["status"], "done")
        self.assertEqual([c[:2] for c in self.calls if c[0].startswith("kb/")],
                         [("kb/importKBQaCSV", "POST"), ("kb/importKBQaCSV/task", "GET")])

    def test_delegated_import_wait_and_read_back(self):
        path = self.root / "单行导入.xlsx"
        self.cli("import-build", "-f", self.file([{"question": "编号", "content": "演示"}]), "--out", path)
        self.submitted = {"task_id": 21, "shop_id": 12, "status": "processing", "already_running": False}
        self.task.update(task_id=21, shop_id=12, success_count=1, total_rows=1, progress_percent=100,
                         condition_ids=[33])
        result = self.cli("import-submit", "--shop-id", 12, *self.staff, "-f", path, "--wait")
        self.assertEqual(result["status"], "done")
        readback = self.cli("import-status", "--shop-id", 12, *self.staff, "--task-id", "21")
        self.assertEqual(readback["task"], result["task"])
        self.assertEqual(readback["task"]["condition_ids"], [33])

    def test_existing_or_mismatched_import_is_not_credited_to_new_upload(self):
        self.submitted = {"already_running": True, "task_id": 55, "shop_id": 12}
        path = self.file([], "test.xlsx")
        result = self.cli("import-submit", "--shop-id", 12, "-f", path, "--wait", code=1)
        self.assertEqual(result["status"], "unverified")
        self.assertFalse(any(row[0].endswith("/task") for row in self.calls))
        for task in ({"task_id": "002", "shop_id": 12}, {"task_id": "001", "shop_id": 13}):
            self.task.update(task)
            result = self.cli("import-status", "--shop-id", 12, "--task-id", "001", code=1)
            self.assertEqual(result["status"], "unverified")

    def test_pending_import_not_mistaken_for_success(self):
        self.task["status"] = "processing"
        result = self.cli("import-status", "--shop-id", 12, "--task-id", "001")
        self.assertEqual(result["status"], "running")
        self.task_missing = True
        self.assertEqual(self.cli("import-status", "--shop-id", 12)["status"], "no_task")

    def test_polling_keeps_import_failures_and_row_numbers(self):
        errors = [{"row": 4, "message": "知识内容缺失"}]
        self.task.update(status="processing", failed_count=1, errors=errors)

        def finish(_):
            self.task["status"] = "done"

        with patch.object(ops.imports.time, "sleep", side_effect=finish) as pause:
            result = self.cli("import-submit", "--shop-id", 12, "-f", self.file([], "导入.xlsx"),
                              "--wait", "--interval", 3, code=1)
        pause.assert_called_once_with(3)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["polls"], 2)
        self.assertEqual(result["task"]["errors"], errors)
        status = self.cli("import-status", "--shop-id", 12, "--task-id", "001", code=1)
        self.assertEqual(status["task"], result["task"])

    def test_partial_and_failed_status_return_error_rows_without_waiting(self):
        for state in ("partial", "failed"):
            self.task.update(status=state, errors=[{"row": 3, "message": "格式错误"}])
            with patch.object(ops.imports.time, "sleep", side_effect=AssertionError("终态无需等待")):
                result = self.cli("import-status", "--shop-id", 12, "--task-id", "001", "--wait", code=1)
            self.assertEqual(result["status"], state)
            self.assertEqual(result["task"], self.task)
