"""CLI integration checks using only synthetic API responses, no local server."""
from __future__ import annotations

from contextlib import redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import OpenerDirector
import zipfile

from fuke import __version__, cli
from fuke.state import api_url

SOURCE = Path(__file__).resolve().parents[1] / "docs" / "examples" / "snapshot.json"


class Service:
    def __init__(self):
        self.source = json.loads(SOURCE.read_text("utf-8"))
        self.calls = []
        self.challenges = set()
        self.fail_custom = False
        self.writes = []
        self.customers = [{"id": 900, "user_id": 25, "nick_name": "示例负责人"},
                          {"id": 901, "user_id": 26, "nick_name": "示例负责人乙"}]
        self.shops = [{"id": 101, "name": "示例纸品店", "platform": "pdd"},
                      {"id": 102, "name": "示例纸品店", "platform": "新平台"}]

    def open(self, request, **kwargs):
        url = urlsplit(request.full_url)
        path = url.path.split("/v1/")[-1]
        body = json.loads(request.data) if request.data else {}
        token = request.get_header("X-token")
        self.calls.append((path, token, body, url.hostname))
        data = self.handle(path, body, token)
        return io.BytesIO(json.dumps(data).encode())

    def handle(self, path, body, token):
        def ok(**data):
            return {"code": 0, "data": data}
        if path == "backend-auth/login":
            if "admin" in self.challenges and not body.get("code"):
                return {"code": 10005, "data": {"need_sms_verify": True, "phone": "00000000000"}}
            return ok(token="synthetic-staff", user={"ID": 17, "userName": body["username"]})
        if path == "aliyun-sms/captcha":
            return ok(image="data:image/png;base64,iVBORw0KGgo=", captcha_id="challenge")
        if path in ("aliyun-sms/new_sendsms_v2", "aliyun-sms/send"):
            return ok(retry_after=9)
        if path == "customer-management/get-list":
            assert token == "synthetic-staff"
            page = body["page"]
            return ok(list=self.customers[page-1:page], total=len(self.customers))
        if path == "base/getTokenByUserId":
            assert body["id"] == 25 and token == "synthetic-staff"
            return ok(user={"ID": 25, "parent_id": 0}, token="synthetic-delegate")
        if path == "base/login":
            if "center" in self.challenges and not body.get("code"):
                return {"code": 10005, "data": {"phone": "00000000000", "device_id": "test-device"}}
            if "image" in self.challenges and body["captcha"] == "captcha":
                return {"code": 7, "msg": "需要验证码", "data": {"captchaId": "abc"}}
            return ok(token="synthetic-center", user={"ID": 44, "userName": body["username"], "parent_id": 25})
        if path == "user/getUserInfo":
            if token == "synthetic-delegate":
                return ok(userInfo={"ID": 25})
            if token == "synthetic-center":
                return ok(userInfo={"ID": 44, "userName": "sample"})
            return {"code": 401}
        assert token in ("synthetic-center", "synthetic-delegate")
        if path == "shop/listByUidAndType/25":
            return self.shops
        if path == "kb/getData":
            if body["shop_id"] != 101:
                return {"code": 403}
            custom = body["industry_system_type"] == 3
            if custom and self.fail_custom:
                return {"status_code": 403}
            rows = self.source["custom_scenes" if custom else "scenes"]
            return {"status_code": 200, "data": {"is_v2": not custom, "total": len(rows), "list": rows}}
        if path == "commodity/getCommodityByIds":
            return ok(list=self.source["products"])
        if path in ("kb/deleteConditionContent", "kb/deleteCondition"):
            self.writes.append((path, body))
            for scene in self.source["scenes"] + self.source["custom_scenes"]:
                for condition in list(scene["biz_kb_qa_conditions"]):
                    if body["condition_id"] != condition["id"]:
                        continue
                    if path == "kb/deleteCondition":
                        scene["biz_kb_qa_conditions"].remove(condition)
                    else:
                        field = "biz_kb_qa_content_v2s" if body["content_version"] == "v2" else "biz_kb_qa_contents"
                        condition[field] = [r for r in condition[field] if r["id"] != body["content_id"]]
                    return ok()
            raise AssertionError("unexpected duplicate write")
        raise AssertionError(path)


class FukeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.service = Service()
        # Keep the Windows system certificate store available to urllib.
        env = {k: v for k, v in os.environ.items() if not k.startswith("FUKE_")}
        env.update(FUKE_HOME=tmp.name, FUKE_STORE="file")
        for manager in (patch.dict(os.environ, env, clear=True),
                        patch.object(OpenerDirector, "open", side_effect=self.service.open)):
            manager.start()
            self.addCleanup(manager.stop)

    def run_cli(self, *args, code=0, stdin=""):
        output = io.StringIO()
        with redirect_stdout(output), patch("sys.stdin", io.StringIO(stdin)):
            result = cli.main(list(map(str, args)))
        text = output.getvalue()
        self.assertEqual(result, code, text)
        self.assertNotIn("synthetic-", text)
        return json.loads(text)

    def login(self, role="center", profile="sample", *extra):
        return self.run_cli("auth", "login", "--type", role, "--profile", profile,
                            "--username", "sample", "--password", "synthetic-password", *extra)

    def test_relogin_same_environment_and_forget(self):
        self.login("center", "sample", "--remember")
        self.run_cli("auth", "logout")
        self.assertEqual(self.run_cli("auth", "login", "--profile", "sample")["status"], "authenticated")
        for option in (("--env","elsewhere"), ("--username","another"), ("--profile","new"), ("--type","admin")):
            self.run_cli("auth", "login", *option, code=2)
        self.run_cli("auth", "forget")
        self.assertEqual(self.run_cli("auth","status")["status"], "saved")
        self.run_cli("auth", "login", code=2)

    def test_remember_only_after_verification(self):
        self.service.challenges.add("admin")
        self.login("admin", "staff", "--remember")
        self.assertFalse((self.home / "logins").exists())
        self.run_cli("auth","forget")
        self.run_cli("auth","continue","--sms-code","001456")
        self.assertFalse((self.home / "logins").exists())

    def test_env_alias_version_and_no_cross_environment_credentials(self):
        self.run_cli("env", "set", "测试", "HTTPS://TEAM.EXAMPLE.INVALID:443/csrc/api/v1/")
        self.run_cli("env", "use", "测试")
        self.assertEqual(self.login()["base_url"], "https://team.example.invalid/csrc/api/v1")
        count = len(self.service.calls)
        for option in (["--env", "elsewhere"], ["--api-version", "v2"], ["--profile", "other"],
                       ["--type", "admin"], ["--base-url", "https://team.example.invalid/custom"]):
            self.run_cli("shop", "list", *option, code=2)
            self.assertEqual(len(self.service.calls), count)
        self.assertEqual(self.run_cli("--profile", "sample", "auth", "status", "--verify")["user_id"], 44)
        self.run_cli("env", "set", "测试", "elsewhere")
        self.assertEqual(self.run_cli("auth", "status")["status"], "not_logged_in")
        self.assertEqual(api_url("team.example.invalid", "2"), "https://team.example.invalid/csrc/api/v2")

    def test_login_by_json_status_list_use_and_logout(self):
        login = self.run_cli("auth", "login", "center", "--stdin", "--profile", "纸品", stdin=json.dumps(
            {"username": "sample", "password": "synthetic-password"}))
        self.assertEqual((login["user_id"], login["shop_owner_id"]), (44, 25))
        self.assertNotIn("synthetic-password", "".join(p.read_text() for p in self.home.rglob("*.json")))
        self.login("admin", "员工")
        self.assertEqual(len(self.run_cli("auth", "list")["profiles"]), 2)
        self.run_cli("auth", "use", "--profile", "纸品")
        self.assertEqual(self.run_cli("auth", "status")["profile"], "纸品")
        self.run_cli("auth", "logout")
        self.assertEqual(self.run_cli("auth", "status")["status"], "not_logged_in")
        self.assertEqual(self.run_cli("auth", "status", "--profile", "员工")["user_id"], 17)

    def test_token_and_identity_mismatch(self):
        result = self.run_cli("auth", "login", "--token", "synthetic-center", "--username", "different", code=2)
        self.assertIn("身份", result["message"])
        self.assertEqual(self.run_cli("auth", "login", "--token", "synthetic-center")["user_id"], 44)

    def test_admin_image_and_sms_resume_in_separate_calls(self):
        self.service.challenges.add("admin")
        result = self.login("admin")
        self.assertEqual(result["kind"], "image_captcha")
        path = Path(result["image_path"])
        self.assertTrue(path.exists())
        self.run_cli("auth", "continue", "--refresh")
        result = self.run_cli("auth", "continue", "--captcha", "01234")
        self.assertTrue(result["sms_sent"])
        self.assertEqual(self.service.calls[-1][2]["captcha_id"], "challenge")
        self.assertEqual(result["retry_after_seconds"], 9)
        result = self.run_cli("auth", "continue", "--sms-code", "001234")
        self.assertEqual(result["status"], "authenticated")
        self.assertFalse(path.exists())
        self.assertEqual(self.service.calls[-1][2]["code"], "001234")
        self.assertEqual(self.service.calls[-1][2]["fingerprint"], self.service.calls[0][2]["fingerprint"])
        self.assertEqual(len([p for p, *_ in self.service.calls if p == "aliyun-sms/new_sendsms_v2"]), 1)

    def test_customer_challenges(self):
        self.service.challenges.add("center")
        self.assertEqual(self.login()["kind"], "sms_code")
        self.assertEqual(self.run_cli("auth", "continue", "--sms", "000001")["status"], "authenticated")
        self.assertEqual(self.service.calls[-2][2]["captchaId"], "test-device")
        self.service.challenges = {"image"}
        self.assertEqual(self.login()["kind"], "image_captcha")
        self.assertEqual(self.run_cli("auth", "continue", "--captcha", "abcd")["user_id"], 44)
        self.assertEqual(self.service.calls[-2][2]["captchaId"], "abc")

    def test_customer_search_paging_ambiguity_and_exchange(self):
        self.login("admin")
        self.assertEqual(len(self.service.calls), 1)
        self.assertEqual(self.run_cli("customer", "list")["count"], 2)
        self.assertEqual(self.run_cli("customer", "resolve", "--customer", "示例负责人")["customer_id"], 25)
        self.service.customers[1]["nick_name"] = "示例负责人"
        ambiguous = self.run_cli("shop", "list", "--customer", "示例负责人", code=2)
        self.assertEqual(len(ambiguous["candidates"]), 2)
        shops = self.run_cli("shop", "list", "--customer-id", 25)
        self.assertEqual(shops["count"], 2)
        self.assertEqual(self.service.calls[-1][1], "synthetic-delegate")
        self.assertEqual(self.run_cli("auth", "status")["user_id"], 17)
        self.run_cli("customer", "list", "--page", 1)
        self.assertEqual(self.service.calls[-1][1], "synthetic-staff")

    def test_offline_nine_scopes_and_independent_lookup(self):
        for repo, repo_count in (("qa", 1), ("custom", 1), ("all", 2)):
            for kind, kind_count in (("normal", 1), ("agent", 1), ("all", 2)):
                result = self.run_cli("knowledge", "rebuild", "--snapshot", SOURCE, "--out", self.home,
                                      "--repository", repo, "--knowledge", kind)
                self.assertEqual(result["source_knowledge_count"], repo_count * kind_count)
                read = self.run_cli("knowledge", "lookup", "--xlsx", result["xlsx"])
                self.assertEqual(read["input_rows"], repo_count * kind_count)
                plan = self.run_cli("knowledge", "preview", "--workbook", result["xlsx"],
                                    "--snapshot", Path(result["snapshot"]).parent, "--out", self.home)
                self.assertEqual(plan["target_count"], repo_count * kind_count)
        self.assertEqual(self.service.calls, [])
        self.assertFalse((self.home / "sessions").exists())

    def test_two_roles_export_same_shop(self):
        self.login("center", "商家")
        self.login("admin", "员工")
        command = ("knowledge", "export", "--shop", "示例纸品店", "--platform", "拼多多", "--out", self.home)
        merchant = self.run_cli(*command, "--profile", "商家")
        staff = self.run_cli(*command, "--profile", "员工", "--customer", "示例负责人")
        self.assertEqual(staff["version"], __version__)
        self.assertEqual(merchant["knowledge_counts"], staff["knowledge_counts"])
        self.assertEqual(merchant["source_knowledge_count"], 4)
        with zipfile.ZipFile(merchant["xlsx"]) as a, zipfile.ZipFile(staff["xlsx"]) as b:
            for part in a.namelist():
                self.assertEqual(a.read(part), b.read(part))

    def test_shop_candidates_and_partial_batch(self):
        self.login()
        ambiguous = self.run_cli("shop", "get", "--shop", "示例纸品店", code=2)
        self.assertEqual(len(ambiguous["candidates"]), 2)
        self.assertEqual(self.run_cli("shop", "get", "--shop-id", 102)["shop"]["platform"], "新平台")
        result = self.run_cli("knowledge", "export", "--all-shops", "--out", self.home, code=1)
        self.assertEqual(result["completed_count"], 1)
        self.assertEqual(result["failed_count"], 1)
        self.assertTrue(Path(result["results"][0]["xlsx"]).exists())

    def test_partial_repository_and_stdin_replay(self):
        self.login()
        self.service.fail_custom = True
        result = self.run_cli("knowledge", "snapshot", "--shop-id", 101, "--out", self.home, code=1)
        self.assertEqual(result["missing_repositories"], ["custom"])
        replay = self.run_cli("knowledge", "export", "--snapshot", "-", "--out", self.home, stdin=json.dumps(result))
        self.assertEqual(replay["source_knowledge_count"], 2)
        self.assertEqual(replay["repository_scope"], "qa")
        self.run_cli("knowledge", "rebuild", "--snapshot", result["snapshot"], "--repository", "custom",
                     "--out", self.home, code=2)

    def test_plan_replay_skips_changes_and_reads_back_ambiguous_results(self):
        self.login()
        book = self.run_cli("knowledge", "export", "--shop-id", 101, "--out", self.home)
        preview = self.run_cli("knowledge", "preview", "--shop-id", 101, "--xlsx", book["xlsx"], "--out", self.home)
        self.assertEqual(preview["target_count"], 4)
        self.assertEqual(self.service.writes, [])
        self.run_cli("knowledge", "delete", "--plan", preview["plan"], "--env", "other", "--out", self.home, code=2)
        self.assertEqual(self.service.writes, [])
        self.service.source["scenes"][0]["biz_kb_qa_conditions"][0]["biz_kb_qa_content_v2s"][0]["content"] += "已变更"
        Path(book["xlsx"]).unlink()
        result = self.run_cli("knowledge", "delete", "--plan", "-", "--out", self.home,
                              "--concurrency", 11, stdin=json.dumps(preview))
        self.assertEqual((result["deleted_count"], result["skipped_count"]), (3, 1))
        self.assertTrue(Path(result["report"]).is_file())
        self.assertEqual(len(self.service.writes), 3)
        again = self.run_cli("knowledge", "delete", "--plan", preview["plan"], "--out", self.home)
        self.assertEqual(again["deleted_count"], 0)
        self.assertEqual(len(self.service.writes), 3)

    def test_batch_preserves_original_and_strips_nested_credentials(self):
        source = copy.deepcopy(self.service.source)
        source["products"][0]["token"] = "synthetic-secret"
        result = self.run_cli("knowledge", "rebuild", "--snapshot", "-", "--snapshot", self.home / "missing",
                              "--out", self.home, stdin=json.dumps(source), code=1)
        self.assertNotIn("synthetic-secret", Path(result["results"][0]["snapshot"]).read_text("utf-8"))
        self.assertEqual(result["failed_count"], 1)

    def test_legacy_split_files_without_shop_name_or_version(self):
        source = self.service.source
        for key in ("scenes", "products"):
            (self.home / (key + ".json")).write_text(json.dumps(source[key]), encoding="utf-8-sig")
        result = self.run_cli("knowledge", "rebuild", "--snapshot", self.home, "--out", self.home)
        self.assertEqual((result["shop_id"], result["source_knowledge_count"]), (101, 2))
        self.assertEqual(self.service.calls, [])

    def test_paginated_export_uses_query_and_server_page_size(self):
        self.login()
        scene = self.service.source["scenes"][0]
        def pages(request, **kwargs):
            if not request.full_url.endswith("/kb/getData"):
                return self.service.open(request, **kwargs)
            body = json.loads(request.data)
            self.assertEqual(body["search_title"], "材质")
            self.assertEqual(body["shop_id"], 101)
            rows = [scene] if body["page"] == 1 else [{"id": 2, "title": "空场景"}]
            return io.BytesIO(json.dumps({"code": "0", "data": {"total": "2", "list": rows}}).encode())
        with patch.object(OpenerDirector, "open", side_effect=pages):
            result = self.run_cli("knowledge", "snapshot", "--shop-id", 101, "--out", self.home,
                                  "--repository", "qa", "--params", '{"search_title":"材质"}')
        self.assertEqual(result["fetch_summary"]["scenes"], 2)
        self.assertEqual(result["fetch_summary"]["contents"], 2)

    def test_staff_can_use_same_owner_subaccount_plan(self):
        self.login()
        book = self.run_cli("knowledge", "export", "--shop-id", 101, "--out", self.home)
        plan = self.run_cli("knowledge", "preview", "--snapshot", book["snapshot"],
                            "--workbook", book["xlsx"], "--out", self.home)
        self.login("admin", "员工")
        result = self.run_cli("knowledge", "delete", "--plan", plan["plan"], "--out", self.home)
        self.assertEqual(result["deleted_count"], 4)
        self.assertTrue(all(token == "synthetic-delegate" for path, token, *_ in self.service.calls
                            if path.startswith("kb/delete")))

    def test_changing_profile_environment_alias_never_reads_old_login(self):
        self.run_cli("env", "set", "工作", "first.example.invalid")
        self.login("admin", "员工", "--env", "工作")
        self.run_cli("env", "set", "工作", "second.example.invalid")
        self.assertEqual(self.run_cli("auth", "status")["status"], "not_logged_in")
        self.assertEqual(len(self.service.calls), 1)

    def test_addons_own_arguments(self):
        for name in ("goods", "init", "kb", "agent", "open"):
            with patch.object(cli, "installed", return_value=True), patch.object(cli.importlib, "import_module") as module:
                module.return_value.main.return_value = 17
                self.assertEqual(cli.main([name, "--opaque", "x"]), 17)
                module.assert_called_once_with("fuke.addons." + name)
                module.return_value.main.assert_called_once_with(["--opaque", "x"])
