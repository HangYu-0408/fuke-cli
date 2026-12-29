"""Exercise fuke's public CLI, real on-disk sessions and workbooks with synthetic HTTP replies."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import OpenerDirector

from fuke.cli import main
from synthetic import cells, fixture


OLD = "https://old.example.invalid/csrc/api/v1"
NEW = "https://new.example.invalid/csrc/api/v1"


class IntegrationReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, FUKE_HOME=str(self.root / "会话"), FUKE_STORE="file")
        env.start()
        self.addCleanup(env.stop)
        for key in list(os.environ):
            if key.startswith("FUKE_") and key not in ("FUKE_HOME", "FUKE_STORE"):
                del os.environ[key]
        self.requests = []
        self.customers = {"list": [], "total": 0}
        self.sample = fixture(1)
        self.require_sms = False
        transport = patch.object(OpenerDirector, "open", side_effect=self.respond)
        transport.start()
        self.addCleanup(transport.stop)

    def respond(self, request, **kwargs):
        """Keep the real request construction and response decoding on both login paths."""
        url = urlsplit(request.full_url)
        body = json.loads(request.data) if request.data else {}
        token = request.get_header("X-token")
        self.requests.append((url.hostname, url.path, token, body))
        path = url.path.split("/api/v1/")[-1]
        code = 0
        if path == "backend-auth/login":
            if self.require_sms and not body.get("code"):
                code = 10005
                data = {"need_sms_verify": True, "phone": "00012345678"}
            else:
                data = {"token": "mock-staff", "user": {"ID": 7, "userName": body["username"]}}
        elif path == "aliyun-sms/captcha":
            data = {"captcha_id": "image-1", "image": "data:image/png;base64,aW1hZ2U="}
        elif path == "aliyun-sms/new_sendsms_v2":
            self.assertEqual(body["captcha_code"], "01234")
            self.assertEqual(body["captcha_id"], "image-1")
            data = {}
        elif path == "customer-management/get-list":
            data = self.customers if body["page"] == 1 else {"list": None, "total": 2}
        elif path == "base/getTokenByUserId":
            self.assertEqual((token, body["id"]), ("mock-staff", 77))
            data = {"token": "mock-delegated", "user": {"ID": 77}}
        elif path == "base/login":
            data = {"token": "mock-center", "user": {"ID": 77, "userName": body["username"]}}
        elif path == "user/getUserInfo":
            data = {"userInfo": {"ID": 77, "userName": "shop", "parent_id": "0"}}
        elif path == "shop/listByUidAndType/77":
            data = [{"id": 91, "name": "示例旗舰店", "platform": "pdd"}]
        elif path == "kb/getData":
            self.assertEqual(body["shop_id"], 91)
            data = {"list": self.sample["scenes"], "total": 1, "is_v2": True}
        elif path in ("commodity/getCommodityByIds", "commodity/getCommodityList"):
            data = {"list": self.sample["products"], "total": 1}
        else:
            self.fail(f"Unexpected request to {url.path}")
        return BytesIO(json.dumps({"code": code, "data": data}).encode())

    def cli(self, *args, stdin="", expected=0):
        out = StringIO()
        with patch("sys.stdin", StringIO(stdin)), redirect_stdout(out):
            status = main([str(arg) for arg in args])
        text = out.getvalue()
        for marker in ("mock-staff", "mock-delegated", "mock-center", "mock-explicit",
                       "mock-old-password", "mock-old-token", "00012345678"):
            self.assertNotIn(marker, text)
        if expected is not None:
            self.assertEqual(status, expected, text)
        return json.loads(text)

    def test_address_override_does_not_forward_environment_password(self):
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_USERNAME="other", FUKE_PASSWORD="mock-old-password")
        self.cli("auth", "login", "admin", "--base-url", NEW, expected=None)
        self.assertFalse(any(r[3].get("password") == "mock-old-password" for r in self.requests),
                         "旧环境的密码被发往另一个服务地址")

    def test_alias_override_does_not_forward_environment_token(self):
        self.cli("env", "set", "second", NEW)
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_TOKEN="mock-old-token")
        self.cli("auth", "login", "center", "--env", "second", expected=None)
        self.assertFalse(any(r[2] == "mock-old-token" for r in self.requests),
                         "新环境回读身份时沿用了旧环境的令牌")

    def test_admin_import_cannot_relabel_environment_token_for_later_use(self):
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_TOKEN="mock-old-token")
        self.cli("auth", "login", "admin", "--base-url", NEW, expected=None)
        # Staff token import may be entirely local. Check the next command as well.
        self.cli("customer", "list", "--role", "admin", "--base-url", NEW, expected=None)
        self.assertFalse(any(r[2] == "mock-old-token" for r in self.requests),
                         "旧环境员工令牌被保存到新环境，并在后续查询中使用")

    def test_explicit_login_at_new_address_does_not_inherit_verification_codes(self):
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_USERNAME="other", FUKE_SMS_CODE="001234",
                          FUKE_CAPTCHA="old-captcha", FUKE_CAPTCHA_ID="old-challenge")
        self.cli("auth", "login", "center", "--base-url", NEW, "-u", "shop", "--password", "demo")
        host, _, _, body = self.requests[0]
        self.assertEqual((host, body["username"]), ("new.example.invalid", "shop"))
        self.assertTrue({"001234", "old-captcha", "old-challenge"}.isdisjoint(body.values()),
                        "新地址的登录请求混入旧环境的验证码")

    def test_same_endpoint_alias_still_accepts_matching_environment_credentials(self):
        self.cli("env", "set", "first", OLD + "/")
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_USERNAME="shop", FUKE_PASSWORD="mock-old-password")
        result = self.cli("auth", "login", "center", "--env", "first")
        self.assertEqual(result["user_id"], 77)
        self.assertEqual(self.requests[0][0], "old.example.invalid")
        self.assertEqual(self.requests[0][3]["username"], "shop")

    def test_environment_alias_matches_normalized_url_but_not_another_api_or_profile(self):
        self.cli("env", "set", "团队", "https://OLD.example.invalid:443/csrc/api/v1/")
        os.environ.update(FUKE_ENV="团队", FUKE_PROFILE="owner", FUKE_TOKEN="mock-center")
        for options in (("--api-version", "2"), ("--profile", "other"), ("--base-url", OLD + "/other")):
            with self.subTest(options=options):
                self.cli("auth", "login", "center", *options, expected=None)
                self.assertFalse(self.requests)
        self.cli("auth", "login", "center", "--base-url", OLD, "--api-version", "1")
        self.assertEqual(self.requests[-1][2], "mock-center")

    def test_direct_password_login_works_on_a_new_endpoint_without_env_registration(self):
        os.environ["FUKE_PASSWORD"] = "mock-current-password"
        self.cli("auth", "login", "center", "--base-url", NEW, "--username", "shop")
        host, _, _, body = self.requests[0]
        self.assertEqual((host, body["username"], body["password"]),
                         ("new.example.invalid", "shop", "mock-current-password"))

    def test_explicit_password_wins_over_inherited_token(self):
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_TOKEN="mock-old-token")
        self.cli("auth", "login", "center", "--username", "shop", "--password", "demo")
        self.assertEqual(self.requests[0][3]["password"], "demo")
        self.assertEqual(self.requests[-1][2], "mock-center")

    def test_explicit_token_beats_inherited_password(self):
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_USERNAME="other", FUKE_PASSWORD="mock-old-password")
        self.cli("auth", "login", "admin", "--token", "mock-explicit")
        self.cli("customer", "list")
        self.assertEqual(self.requests[-1][2], "mock-explicit", "实际使用了旧账号密码登录得到的会话")
        self.assertFalse(any(body.get("password") for _, _, _, body in self.requests))

    def test_stdin_token_does_not_inherit_other_account_name(self):
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_USERNAME="other")
        result = self.cli("auth", "login", "center", "--stdin", stdin=json.dumps({"x-token": "mock-explicit"}))
        self.assertEqual(result["user_id"], 77)
        self.assertEqual(self.requests[0][2], "mock-explicit")

    def test_changed_account_does_not_inherit_password(self):
        os.environ.update(FUKE_BASE_URL=OLD, FUKE_USERNAME="other", FUKE_PASSWORD="mock-old-password")
        self.cli("auth", "login", "admin", "--username", "different", expected=None)
        self.assertFalse(any(r[3].get("password") == "mock-old-password" for r in self.requests),
                         "切换账号后不应给新账号填入旧账号的密码")

    def test_persisted_session_is_scoped_by_address_version_role_and_profile(self):
        self.cli("env", "set", "work", OLD)
        self.cli("auth", "login", "admin", "--env", "work", "--profile", "alpha", "--token", "mock-staff")
        self.cli("env", "set", "work", NEW)
        self.requests.clear()
        for override in (["--env", "work"], ["--base-url", OLD, "--api-version", "v2"],
                         ["--base-url", OLD, "--role", "center"],
                         ["--base-url", OLD, "--profile", "beta", "--role", "admin"]):
            with self.subTest(override=override):
                status = self.cli("auth", "status", "--verify", *override, expected=None)
                self.assertNotEqual(status["status"], "authenticated")
        self.assertEqual(self.requests, [])
        self.cli("customer", "list", "--base-url", OLD)
        self.assertEqual(self.requests[-1][2], "mock-staff")

    def test_switch_back_recovers_each_environments_own_login(self):
        for base, token in ((OLD, "mock-staff"), (NEW, "mock-explicit")):
            self.cli("auth", "login", "admin", "--base-url", base, "--token", token)
        for base, token in ((OLD, "mock-staff"), (NEW, "mock-explicit")):
            self.cli("customer", "list", "--base-url", base)
            host, _, actual, _ = self.requests[-1]
            self.assertEqual((host, actual), (urlsplit(base).hostname, token))

    def test_moving_an_alias_updates_default_address_and_keeps_original_session(self):
        self.cli("env", "set", "work", OLD)
        self.cli("auth", "login", "admin", "--env", "work", "--token", "mock-staff")
        self.cli("env", "set", "work", NEW)
        self.assertEqual(self.cli("env", "list")["base_url"], NEW)
        self.assertEqual(self.cli("auth", "status")["status"], "not_logged_in")
        self.cli("env", "set", "work", OLD)
        self.cli("customer", "list")
        self.assertEqual(self.requests[-1][2], "mock-staff")

    def test_invalid_environment_does_not_break_current_selection(self):
        self.cli("env", "use", OLD)
        self.cli("env", "use", "https://demo.invalid:bad", expected=2)
        self.assertEqual(self.cli("env", "list")["base_url"], OLD)
        self.cli("env", "clear")

    def test_clear_can_recover_a_previously_saved_invalid_address(self):
        home = Path(os.environ["FUKE_HOME"])
        home.mkdir(exist_ok=True)
        (home / "settings.json").write_text('{"environment":"https://demo.invalid:bad"}', encoding="utf-8")
        self.cli("env", "clear")
        self.assertIsNone(self.cli("env", "list").get("environment"))

    def test_null_list_with_zero_customers_is_success(self):
        self.cli("auth", "login", "admin", "--token", "mock-staff")
        self.customers = {"list": None, "total": 0}
        result = self.cli("customer", "list", "--customer", "查无此人")
        self.assertEqual((result["customers"], result["count"], result["total"]), ([], 0, 0))
        self.assertEqual(self.requests[-1][3]["search_nick_name"], "查无此人")

    def test_positive_total_with_null_first_page_is_not_an_empty_success(self):
        self.cli("auth", "login", "admin", "--token", "mock-staff")
        self.customers = {"list": None, "total": 2}
        result = self.cli("customer", "list", expected=None)
        self.assertIn(result["status"], ("error", "partial"))

    def test_missing_later_page_keeps_first_page_and_removes_credentials(self):
        self.cli("auth", "login", "admin", "--token", "mock-staff")
        self.customers = {"list": [{"user_id": 77, "meta": {"x-token": "mock-old-token"}}], "total": 2}
        result = self.cli("customer", "list", "--page-size", 1, expected=1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([r["user_id"] for r in result["customers"]], [77])
        self.assertEqual(result["total"], 2)

    def test_staff_challenge_keeps_device_and_leading_zeroes(self):
        self.require_sms = True
        challenge = self.cli("auth", "login", "admin", "--username", "staff", "--password", "demo",
                             "--base-url", NEW, "--profile", "staff")
        image = Path(challenge["image_path"])
        self.assertTrue(image.is_file())
        before = len(self.requests)
        self.cli("auth", "continue", "--base-url", OLD, "--captcha", "01234", expected=2)
        self.assertEqual(len(self.requests), before)
        self.assertEqual(self.cli("auth", "continue", "--captcha", "01234")["kind"], "sms_code")
        result = self.cli("auth", "continue", "--sms-code", "012345")
        self.assertEqual(result["user_id"], 7)
        self.assertEqual(self.requests[-1][3]["code"], "012345")
        self.assertEqual(self.requests[0][3]["fingerprint"], self.requests[-1][3]["fingerprint"])
        self.assertFalse(image.exists())

    def test_both_roles_export_same_shop_then_rebuild_without_session(self):
        self.cli("auth", "login", "center", "--profile", "center", "-u", "shop", "--password", "demo")
        export = ("knowledge", "export", "--shop-id", 91, "--repository", "qa", "--out", self.root)
        direct = self.cli(*export)
        self.assertEqual(self.requests[-1][2], "mock-center")
        self.cli("auth", "login", "admin", "--profile", "staff", "--token", "mock-staff")
        self.customers = {"list": [{"id": 999, "user_id": 77, "nick_name": "示例负责人"}], "total": 1}
        delegated = self.cli(*export, "--customer", "示例负责人")
        self.assertEqual(self.requests[-1][2], "mock-delegated")
        self.cli("customer", "list")
        self.assertEqual(self.requests[-1][2], "mock-staff")
        self.requests.clear()
        fresh = self.root / "全新目录"
        rebuilt = self.cli("knowledge", "rebuild", "--snapshot", delegated["snapshot"],
                           "--home", fresh, "--out", self.root)
        self.assertEqual(self.requests, [])
        expected = cells(direct["xlsx"])
        self.assertEqual(expected["D2"], "900000000000000001")
        for result in (delegated, rebuilt):
            self.assertEqual(cells(result["xlsx"]), expected)
            self.assertEqual(result["source_knowledge_count"], 1)
            snapshot = Path(result["snapshot"]).read_text(encoding="utf-8")
            self.assertNotIn("mock-", snapshot)

    def test_goods_list_accepts_same_success_code_as_shop_list(self):
        self.cli("auth", "login", "center", "--token", "mock-center")
        result = self.cli("goods", "list", "--shop-id", 91, "--json")
        self.assertEqual(result["records"][0]["c_id"], "900000000000000001")

    def test_init_search_accepts_the_same_response_as_knowledge_export(self):
        self.cli("auth", "login", "center", "--token", "mock-center")
        result = self.cli("init", "retrieve", "--shop-id", 91, "--query", "什么时候发货", "--json")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["items"][0]["searches"][0]["candidates"][0]["id"],
                         self.sample["scenes"][0]["id"])


if __name__ == "__main__":
    unittest.main()
