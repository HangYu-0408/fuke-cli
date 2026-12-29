"""合成的有状态店铺。所有入口复用这组数据，不访问外部服务或本机登录资料。"""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO, BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fuke.cli import main
from fuke.addons._product.fields import DEFAULTS
from fuke.addons._product.shop import ProductClient, checked
from fuke.addons._product.changes import write_workers
from fuke.knowledge.common import ExportError


class Store:
    user_id = 6
    shop_owner_id = 5
    username = "合成操作员"

    def __init__(self):
        self.calls = []
        self.writes = []
        self.products = {}
        for i in (1, 2):
            self.products[i] = dict(deepcopy(DEFAULTS), shop_id=7, id=i, name=f"示例{i}", c_id=f"00{i}",
                                    alias=f"别名{i}", info="旧文", web_info="旧文", is_ai=True,
                                    sku_list=[{"sku_id": "a", "content": "甲", "sku_img": "图", "scenes": [3]},
                                              {"sku_id": "b", "content": "乙"}],
                                    template_id=10, template_info={"id": 10}, template_bind_source=1,
                                    supplement_templates=[{"id": 20}], category=[], last_7_daily_heat=i * 8,
                                    extend={"web_main_image_info": "一<br>二<br>三"})
            for k in ("main_image_info", "web_main_image_info"):
                del self.products[i][k]
        self.categories = {}
        self.templates = {i: dict(id=i, name=f"模板{i}", template_type=i // 10, merchant_codes=["X"],
                                  auto_bind_enabled=False, information="旧", web_information="旧")
                          for i in (10, 11, 20, 21)}
        self.hooks = {}

    def select_shop(self, name, platform, shop_id):
        self.selection = (name, platform, shop_id)
        return SimpleNamespace(id=7, name="合成店", platform="pdd")

    @staticmethod
    def page(rows, params):
        n = params["page_size"]
        start = (params["page"] - 1) * n
        return {"list": rows[start:start+n], "total": len(rows)}

    def _request(self, method, path, body=None, query=None):
        self.calls.append((method, path, deepcopy(body), query))
        route, _, identifier = path.split("/", 2)[2].partition("/")
        if body is not None:
            assert body["shop_id"] == 7
        fn = self.hooks.get(route)
        if fn:
            answer = fn(method, identifier, body)
            if answer is not None:
                return answer
        data = self.handle(method, route, identifier, deepcopy(body), query)
        return {"status_code": 200, "data": deepcopy(data)}

    def handle(self, method, route, identifier, body, query):
        if route == "checkCIDsFormat":
            return [v.split("/")[-1] for v in body["links"]]
        if route in ("getCommodityList", "getShopAllCommodity"):
            terms = body.get("search_name", "")
            rows = [{**r, "info": "", "web_info": "", "sku_switch": False, "token": "私密字段"}
                    for r in self.products.values() if terms in r["c_id"] or terms in r["name"]]
            return self.page(rows, body)
        if route == "getCommodityById":
            assert method == "GET"
            return self.products[int(identifier)]
        if route == "getCategoryList":
            assert method == "GET" and identifier == "7"
            return self.page([c for c in self.categories.values() if query["key_words"] in c["category_name"]], query)
        if route == "getCategoryOptions":
            return [self.categories[int(i)] for i in query["ids"].split(",")]
        if route == "getCommodityTemplateList":
            rows = [t for t in self.templates.values() if t["template_type"] == body["template_type"]
                    and body["name"] in t["name"]]
            return self.page(rows, body)
        if route == "getTempInfoByTempId":
            assert method == "GET"
            return {**self.templates[int(identifier)], "related_commodity_ids": [
                i for i, p in self.products.items() if p["template_id"] == int(identifier)]}
        if route == "getCommoditySupplementTemplates":
            rows = self.products[body["commodity_id"]]["supplement_templates"]
            return {"count": len(rows), "list": rows}
        if route == "upload-token":
            key = "knowledge/s_7/" + body["object_key"].split("/")[-1]
            url = "https://images.invalid/" + key
            return dict(object_key=key, file_url=url, upload_url=url + "?temporary=private",
                        content_type=body["content_type"], headers={"Content-Type": body["content_type"]})

        self.writes.append((route, deepcopy(body)))
        if route == "deleteCommodity":
            assert method == "DELETE"
            self.products.pop(int(identifier))
            return
        assert method == "POST"
        if route in ("updateCommodity", "createCommodity"):
            assert "source" not in body and "_list_guard" not in body and "extend" not in body
            if route == "createCommodity":
                i = max(self.products, default=0) + 1
                self.products[i] = {"id": i, "category": [], "supplement_templates": []}
                body.update(merchant_code="", info_locked=False)
            else:
                i = body["id"]
            record = self.products[i]
            if body["template_id"] == 0:
                record.update(template_info={}, template_bind_source=0)
            body["extend"] = {"web_main_image_info": body.pop("web_main_image_info")}
            body.pop("main_image_info")
            record.update(body)
            return
        if route == "saveCategory":
            i = body.pop("category_id") or len(self.categories) + 1
            self.categories[i] = dict(body, id=i, commodity_num=len(body["commodity_ids"]))
            for product in self.products.values():
                product["category"] = [{"id": k} for k, cat in self.categories.items()
                                       if str(product["id"]) in cat["commodity_ids"]]
            return
        if route in ("updateCommodityTemplate", "createCommodityTemplate", "createAndBindSupplementTemplate"):
            i = body.get("id", max(self.templates) + 1)
            if route == "createAndBindSupplementTemplate":
                self.products[body.pop("commodity_id")]["supplement_templates"].append({"id": i})
                body.update(template_type=2, merchant_codes=[], auto_bind_enabled=False)
            self.templates[i] = dict(body, id=i)
            return {"id": i}
        if route == "replaceCommodityTemplate":
            self.products[body["commodity_id"]].update(template_id=body["template_id"],
                                                       template_info={"id": body["template_id"]})
            return
        if route == "batchReplaceCommoditySupplementTemplates":
            for i in body["commodity_ids"]:
                self.products[i]["supplement_templates"] = [{"id": k} for k in body["selected_template_ids"]]
            return
        raise AssertionError(route)


class Case(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store()
        self.p = self.store.products
        self.factory = self.start(patch("fuke.accounts.shop_client", return_value=self.store))
        self.start(patch("fuke.addons._product.uploads.urlopen", side_effect=AssertionError("测试不联网")))
        self.start(patch("fuke.addons._product.shop.time.sleep"))

    def start(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def file(self, data, name="操作.json"):
        path = self.root / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def call(self, *args, code=0, data=None, online=True):
        argv = ["goods", *map(str, args), "--json"]
        if online:
            argv += ["--home", str(self.root), "--base-url", "https://service.invalid"]
        if data is not None:
            argv += ["--input", str(self.file(data))]
        stream = StringIO()
        with redirect_stdout(stream):
            actual = main(argv)
        text = stream.getvalue()
        self.assertNotIn("私密字段", text)
        self.assertNotIn("temporary=private", text)
        self.assertEqual(actual, code, text)
        return json.loads(text)


class Products(Case):
    def test_both_roles_and_pagination(self):
        self.call("auth", "--role", "admin", "--customer-id", 5, "--shop-id", 7)
        self.assertEqual(self.factory.call_args.args[0].role, "admin")
        self.assertIs(self.factory.call_args.kwargs["client_type"], ProductClient)
        self.assertEqual(self.factory.call_args.args[1], 5)
        doc = self.call("download", "--page-size", 1, "--role", "center", "--keyword", "旧文")
        self.assertEqual(self.factory.call_args.args[0].role, "center")
        self.assertEqual(doc["summary"]["total"], 2)
        self.assertEqual(doc["records"][0]["data"]["info"], "旧文")
        self.assertEqual(doc["context"]["shop_owner_id"], 5)

    def test_filter_and_heat(self):
        result = self.call("heat", "--filters", '{"status":3}')
        self.assertEqual(result["records"][0]["id"], 2)
        self.assertEqual(self.store.calls[0][2]["status"], 3)
        self.assertEqual(self.call("picker", "--search", "001")["total"], 1)

    def test_link_read_alias_and_duplicate_link(self):
        doc = self.call("get", "--link", "https://example.invalid/001")
        self.assertEqual(doc["results"][0]["record"]["id"], 1)
        data = [{"op": "update", "spu_id": "001", "name": "新一"},
                {"op": "update", "link": "https://example.invalid/001", "name": "新一"}]
        doc = self.call("batch", data=data)
        self.assertEqual(doc["summary"]["duplicates"], 1)
        self.assertEqual(len(self.store.writes), 1)
        self.assertEqual(self.p[1]["alias"], "别名1")

    def test_download_with_explicit_ids(self):
        data = self.call("download", "--c-id", "001", "--c-id", "002")
        self.assertEqual([r["id"] for r in data["records"]], [1, 2])
        self.assertTrue(data["partial"])

    def test_create_reuse_and_followup(self):
        args = ("create", "--c-id", "000000000000003", "--name", "新", "--information", "甲\n乙",
                "--merchant-code", "0007", "--info-locked", "on")
        self.assertEqual(self.call(*args)["results"][0]["status"], "verified")
        self.assertEqual([a for a, b in self.store.writes], ["createCommodity", "updateCommodity"])
        self.assertEqual(self.p[3]["merchant_code"], "0007")
        self.assertEqual(self.p[3]["web_info"], "甲<br>乙")
        self.assertTrue(self.p[3]["info_locked"])
        self.assertEqual(self.call(*args)["summary"]["skipped"], 1)
        self.assertEqual(len(self.store.writes), 2)

    def test_main_image_and_unlink(self):
        self.call("update", "--id", 1, "--info", "", "--unlink-template")
        item = self.p[1]
        self.assertEqual(item["template_id"], 0)
        self.assertEqual(item["supplement_templates"], [{"id": 20}])
        self.assertEqual(self.store.writes[0][1]["main_image_info"], "一\n二\n三")
        self.assertEqual(item["info"], "")
        self.assertEqual(item["alias"], "别名1")
        self.assertTrue(item["is_ai"])

    def test_multifield_preserves_original_rich_text_and_appends(self):
        self.p[1].update(info="旧文", web_info="<p>旧文</p>")
        self.call("update", data={"c_id": "001", "append_main_image_info": "\n四", "prepend_information": "<新>\n"})
        self.assertEqual(self.p[1]["extend"]["web_main_image_info"], "一<br>二<br>三<br>四")
        self.assertEqual(self.p[1]["web_info"], "&lt;新&gt;<br><p>旧文</p>")

    def test_mixed_and_conflicting_items(self):
        report = self.call("apply", data=[{"op": "delete", "id": 1}, {"op": "update", "id": 1, "name": "不应执行"},
                                          {"op": "upsert", "c_id": "002", "alias": "变"},
                                          {"op": "upsert", "c_id": "003", "name": "新三", "information": "更多"},
                                          {"op": "update", "id": 404, "name": "缺失"}], code=1)
        self.assertEqual(report["summary"]["verified"], 2)
        self.assertEqual(len(self.store.writes), 2)
        self.assertEqual(self.p[2]["alias"], "变")
        self.assertEqual(self.p[1]["name"], "示例1")

    def test_mismatched_link_and_cross_shop(self):
        self.call("update", data={"link": "https://example.invalid/001", "c_id": "002", "name": "错"}, code=1)
        self.p[1]["shop_id"] = 8
        self.call("delete", "--id", 1, code=1)
        self.assertFalse(self.store.writes)

    def test_old_snapshot_change_does_not_write(self):
        plan = self.call("plan", "--online", data={"op": "update", "c_id": "001", "information": "新"})
        self.p[1]["name"] = "他人变动"
        self.call("apply", "--plan", self.file(plan), code=1)
        self.assertFalse(self.store.writes)
        self.call("update", "--id", 1, "--expected-hash", "旧指纹", "--info", "新", code=1)
        self.assertFalse(self.store.writes)

    def test_replay_plan_verify_and_identity(self):
        doc = self.call("plan", "--online", data={"op": "update", "id": 1, "information": "新"})
        plan = self.file(doc)
        self.call("verify", "--plan", plan, code=1)
        self.call("apply", "--plan", plan)
        self.call("verify", "--plan", plan)
        self.assertEqual(self.call("apply", "--plan", plan)["summary"]["skipped"], 1)
        self.assertEqual(len(self.store.writes), 1)
        self.store.user_id = 50
        self.call("apply", "--plan", plan, code=1)

    def test_deletion_readback_and_absent(self):
        self.call("delete", "--c-id", "001")
        self.assertEqual(self.call("delete", "--id", 1)["summary"]["skipped"], 1)
        self.assertEqual(self.store.writes, [("deleteCommodity", None)])
        self.store.hooks["deleteCommodity"] = lambda *a: {"status_code": 400}
        report = self.call("delete", "--id", 2, code=1)
        self.assertEqual(report["summary"]["unverified"], 1)

    def test_delete_all_only_planned(self):
        doc = self.call("plan", "--online", data={"op": "delete_all"})
        self.p[3] = dict(self.p[1], id=3, c_id="003")
        self.call("apply", "--plan", self.file(doc))
        self.assertEqual(list(self.p), [3])

    def test_uncertain_create_does_not_retry(self):
        def lose(method, ident, body):
            self.store.handle(method, "createCommodity", ident, body, None)
            raise TimeoutError("回执丢失")
        self.store.hooks["createCommodity"] = lose
        report = self.call("create", "--c-id", "003", "--name", "新三", "--info", "内容")
        self.assertEqual(report["summary"]["verified"], 1)
        self.assertEqual(len(self.store.writes), 1)
        self.assertIn("write_response_errors", report["results"][0])

    def test_unverified_preserved_state(self):
        def alter(method, ident, body):
            body["alias"] = "意外变化"
        self.store.hooks["updateCommodity"] = alter
        result = self.call("update", "--id", 1, "--info", "新", code=1)
        self.assertIn("alias", result["results"][0]["mismatches"])
        self.assertEqual(len(self.store.writes), 1)

    def test_empty_page_then_visible(self):
        def empty(*a):
            del self.store.hooks["getCommodityList"]
            return {"status_code": 200, "data": {"list": None, "total": 2}}
        self.store.hooks["getCommodityList"] = empty
        self.assertEqual(self.call("list")["total"], 2)

    def test_failed_write_leaves_other_items(self):
        self.store.hooks["updateCommodity"] = lambda m, i, b: {"status_code": 400} if b["id"] == 1 else None
        doc = self.call("update", "--id", 1, "--id", 2, "--name", "合成", "--write-workers", 1, code=1)
        self.assertEqual((doc["summary"]["verified"], doc["summary"]["unverified"]), (1, 1))
        self.assertEqual(self.p[2]["name"], "合成")

    def test_unchanged_sku_and_switches(self):
        self.call("switch", "--all", "--sku-switch", "on", "--name-switch", "off",
                  "--is-ai", "off", "--main-image-switch", "1", "--info-locked", "on")
        self.assertTrue(all(p["sku_switch"] and p["info_locked"] and not p["is_ai"] for p in self.p.values()))
        self.assertEqual(self.call("switch", "--id", 1)["records"][0]["main_image_switch"], 1)
        self.assertEqual(self.p[1]["sku_list"][1]["content"], "乙")

    def test_native_cards(self):
        self.call("sku", "update", "--id", 1, "--sku-id", "a", "--content", "修改", "--scenes", "[1, 4]")
        self.assertEqual(self.p[1]["sku_list"][0], {"sku_id": "a", "sku_img": "图", "scenes": [1, 4], "content": "修改"})
        self.call("sku", "delete", "--id", 1, "--sku-id", "a")
        self.assertEqual(len(self.p[1]["sku_list"]), 1)
        self.call("sku", "create", "--id", 1, "--sku-id", "c", "--sku-name", "新规格", "--content", "甲")
        self.assertEqual(self.call("sku", "audit")["summary"]["cards"], 4)
        self.assertEqual(len(self.p), 2)

    def test_group_many_cards(self):
        self.call("sku", "update", data=[{"id": 1, "sku_id": "a", "content": "一"},
                                        {"id": 1, "sku_id": "b", "append_content": "二"}])
        self.assertEqual(len(self.store.writes), 1)
        self.assertEqual([c["content"] for c in self.p[1]["sku_list"]], ["一", "乙二"])

    def test_optional_length_and_product_sections(self):
        data = {"id": 1, "format": "product", "information": {"样例": {"规格": "文字"}}}
        self.call("update", "--max-info-chars", 2, data=data, code=1)
        self.assertFalse(self.store.writes)
        self.call("update", data=data)
        self.assertEqual(self.p[1]["info"], "样例\n规格：文字")

    def test_worker_defaults(self):
        self.assertEqual(write_workers([], None), 64)
        entry = {"action": "create", "after": {"web_info": "<video />"}}
        self.assertEqual(write_workers([entry], None), 16)
        self.assertEqual(write_workers([entry], 25), 25)

    def test_business_error_and_single_attempt(self):
        with self.assertRaises(ExportError):
            checked({"code": 0, "status_code": 400})
        client = ProductClient("https://service.invalid")
        with patch.object(client, "_token", "synthetic"), patch.object(client, "_open", side_effect=TimeoutError) as req:
            with self.assertRaises(ExportError):
                client._request("POST", "/commodity/createCommodity", body={})
        self.assertEqual(req.call_count, 1)


class Relations(Case):
    def test_create_reuse_add_remove_and_read_both_ways(self):
        self.call("category", "create", "--name", "一组", "--id", 1)
        self.call("category", "bind", "--name", "一组", "--c-id", "002")
        report = self.call("categories", "bind", "--name", "一组", "--id", 2)
        self.assertEqual(report["summary"]["skipped"], 1)
        self.assertEqual(len(self.store.writes), 2)
        self.assertEqual(self.store.categories[1]["commodity_ids"], ["1", "2"])
        self.call("category", "unbind", "--category-id", 1, "--id", 1)
        self.assertEqual(self.store.categories[1]["commodity_ids"], ["2"])
        self.assertEqual(self.call("category", "options", "--category-id", 1)["summary"]["total"], 1)

    def test_category_replace_and_cross_membership(self):
        self.call("category", "apply", data=[{"op": "create", "name": "组1", "c_ids": ["001", "002"]},
                                             {"op": "create", "name": "组2", "commodity_ids": [1]}])
        self.assertEqual(self.call("category", "list", "--page-size", 1)["summary"]["total"], 2)
        self.call("category", "replace", data={"category_id": 1, "commodity_ids": []})
        self.assertEqual(self.p[1]["category"], [{"id": 2}])
        self.assertEqual(self.p[2]["category"], [])

    def test_category_error_does_not_drop_others(self):
        doc = self.call("category", "create", data=[{"name": "异常组", "commodity_ids": [999]},
                                                    {"name": "可用组", "id": 1}], code=1)
        self.assertEqual(doc["summary"]["verified"], 1)
        self.assertEqual(len(self.store.categories), 1)

    def test_category_bad_reverse(self):
        def reverse(method, identifier, body):
            for product in self.p.values():
                product["category"] = []
        self.store.hooks["getCommodityList"] = reverse
        doc = self.call("category", "bind", "--name", "组", "--id", 1, code=1)
        self.assertEqual(doc["results"][0]["reverse_check"]["different"], ["1"])

    def test_template_list_details_and_shared_relations(self):
        rows = self.call("template", "list", "--details", "--page-size", 1)
        self.assertEqual(rows["summary"]["total"], 4)
        record = self.call("template", "relations", "--template-id", 10)["results"][0]
        self.assertEqual(record["visible_ids"], [1, 2])
        self.assertEqual(self.call("template", "detail", "--id", 20)["results"][0]["record"]["template_type"], 2)

    def test_template_create_reuse_and_update(self):
        args = ("template", "create", "--name", "补充", "--template-type", 2, "--information", "<正文>\n内容")
        self.call(*args)
        self.assertEqual(self.call(*args)["summary"]["skipped"], 1)
        self.assertEqual(len(self.store.writes), 1)
        self.assertEqual(self.store.templates[22]["web_information"], "&lt;正文&gt;<br>内容")
        self.call("template", "update", "--template-id", 22, "--information", "新版")
        self.assertEqual(self.store.templates[22]["information"], "新版")
        self.assertEqual(self.store.templates[22]["template_type"], 2)
        self.call(*args, code=1)

    def test_auto_bind_changes_and_restore(self):
        def rebound(method, identifier, body):
            self.p[2]["template_id"] = 11
        self.store.hooks["updateCommodityTemplate"] = rebound
        report = self.call("template", "auto-bind", "--template-id", 11, "--enabled", "on")
        self.assertEqual(report["binding_changes"], [{"id": 2, "c_id": "002", "old_template_id": 10, "new_template_id": 11}])
        self.assertTrue(self.store.templates[11]["auto_bind_enabled"])
        self.assertEqual(self.store.templates[11]["merchant_codes"], ["X"])
        self.call("template", "restore", data=report)
        self.assertEqual(self.p[2]["template_id"], 10)
        self.assertEqual(self.store.writes[-1], ("replaceCommodityTemplate", {"commodity_id": 2, "template_id": 10, "shop_id": 7}))
        self.assertTrue(self.store.templates[11]["auto_bind_enabled"])

    def test_restore_detects_another_change(self):
        self.p[1]["template_id"] = 12
        self.call("template", "restore", data={"id": 1, "old_template_id": 10, "new_template_id": 11}, code=1)
        self.assertFalse(self.store.writes)

    def test_main_and_supplements_in_one(self):
        self.call("template", "bind", "--id", 1, "--template-id", 11, "--supplement-id", 21)
        self.assertEqual(self.p[1]["template_id"], 11)
        self.assertEqual(self.p[1]["supplement_templates"], [{"id": 21}])
        self.call("template", "audit", "--id", 1)
        self.call("template", "unbind", "--id", 1)
        self.assertEqual(self.p[1]["template_id"], 0)
        self.assertEqual(self.p[1]["supplement_templates"], [{"id": 21}])

    def test_supplements_merge_and_replace(self):
        self.call("template", "add", "--c-id", "001", "--template-id", 21)
        self.assertEqual(self.p[1]["supplement_templates"], [{"id": 20}, {"id": 21}])
        self.call("template", "remove", "--c-id", "001", "--template-id", 20)
        self.assertEqual(self.p[1]["supplement_templates"], [{"id": 21}])
        self.call("template", "replace", data={"id": 1, "supplement_ids": []})
        self.assertEqual(self.p[1]["supplement_templates"], [])
        self.assertEqual(self.call("template", "supplements", "--id", 2)["results"][0]["supplements"], [{"id": 20}])

    def test_supplement_new_and_reused(self):
        args = ("template", "create-and-bind", "--name", "合成补充", "--info", "新")
        self.call(*args, "--id", 1)
        self.call(*args, "--id", 2)
        self.assertEqual(self.p[1]["supplement_templates"], self.p[2]["supplement_templates"])
        self.assertEqual([r for r, _ in self.store.writes],
                         ["createAndBindSupplementTemplate", "batchReplaceCommoditySupplementTemplates"])

    def test_partial_template_batch(self):
        doc = self.call("template", "apply", data=[{"op": "update", "template_id": 10, "information": "新内容"},
                                                    {"op": "create", "name": "无正文"}], code=1)
        self.assertEqual(doc["summary"]["verified"], 1)
        self.assertEqual(self.store.templates[10]["information"], "新内容")

    def test_template_timeout_after_create(self):
        def lost(method, identifier, body):
            self.store.handle(method, "createCommodityTemplate", identifier, body, None)
            raise TimeoutError("模拟响应丢失")
        self.store.hooks["createCommodityTemplate"] = lost
        self.call("template", "create", "--name", "合成模板", "--info", "正文")
        self.assertEqual(len(self.store.writes), 1)


class Images(Case):
    png = b"\x89PNG\r\n\x1a\nsynthetic"

    def setUp(self):
        super().setUp()
        (self.root / "样图.png").write_bytes(self.png)
        self.op = dict(op="update", c_id="001", information="示例图 {{image:示例}}",
                       images=[{"marker": "{{image:示例}}", "path": "样图.png"}])
        self.sent = []
        self.request = self.start(patch("fuke.addons._product.uploads.urlopen", side_effect=self.transfer))

    def transfer(self, request, timeout=None):
        self.sent.append(request)
        if request.get_method() == "PUT":
            self.assertEqual(request.data, self.png)
            self.assertEqual(request.get_header("Content-type"), "image/png")
            return BytesIO()
        return BytesIO(self.png)

    def test_concurrent_dedup_resume_manifest(self):
        manifest = self.root / "清单.json"
        data = [self.op, dict(self.op, c_id="002")]
        doc = self.call("upload", "--image-manifest", manifest, data=data)
        self.assertEqual(doc["summary"]["images"], 2)
        self.assertEqual(doc["summary"]["uploaded"], 1)
        self.assertEqual([r.get_method() for r in self.sent], ["PUT", "GET"])
        self.assertNotIn("temporary=private", manifest.read_text())
        for request in self.sent:
            self.assertIsNone(request.get_header("X-token"))
        result = self.call("upload-images", "--image-manifest", manifest, data=data)
        self.assertEqual(result["summary"]["reused"], 1)
        self.assertEqual([r.get_method() for r in self.sent], ["PUT", "GET", "GET"])
        self.assertFalse(self.store.writes)
        self.call("apply", data=doc)
        self.assertIn("<img", self.p[2]["web_info"])

    def test_online_prepare_images_legacy_and_offline(self):
        result = self.call("prepare-images", data=self.op, online=False)
        self.assertEqual(result["summary"]["pending_images"], 1)
        self.assertFalse(self.factory.called)
        self.call("prepare-images", "--shop-id", 7, data=self.op)
        self.assertEqual(len(self.sent), 2)

    def test_apply_upload_and_video_and_template_unlink(self):
        op = dict(self.op, information="图 {{image:示例}}\n视频 {{video:示例}}\n末尾", unlink_template=True,
                  videos=[{"marker": "{{video:示例}}", "url": "https://video.invalid/demo.mp4"}])
        self.call("apply", data=op)
        self.assertEqual(self.p[1]["template_id"], 0)
        self.assertIn("<img", self.p[1]["info"])
        self.assertIn("</video><br>末尾", self.p[1]["web_info"])

    def test_remote_image_upload_and_local_dedup(self):
        op = dict(self.op, c_id="002", images=[{"marker": "{{image:示例}}", "url": "https://example.invalid/样图.png"}])
        self.call("apply", data=[self.op, op])
        self.assertEqual(sum(r.get_method() == "PUT" for r in self.sent), 1)
        self.assertEqual(self.p[1]["info"], self.p[2]["info"])

    def test_template_image(self):
        op = dict(self.op, op="create", name="含图模板")
        self.call("template", "apply", data=op)
        self.assertIn("<img", self.store.templates[22]["information"])

    def test_lost_put_and_checkpoint(self):
        manifest = self.root / "进度.json"
        def lost(request, **kwargs):
            if request.get_method() == "PUT":
                checkpoint = json.loads(manifest.read_text())
                self.assertEqual(next(iter(checkpoint["assets"].values()))["status"], "pending")
                raise TimeoutError("temporary=private")
            return self.transfer(request)
        self.request.side_effect = lost
        result = self.call("upload", "--image-manifest", manifest, data=self.op)
        self.assertEqual(result["summary"]["uploaded"], 1)
        self.assertEqual(next(iter(result["assets"].values()))["status"], "verified")

    def test_bad_readback_no_repeated_put(self):
        manifest = self.root / "进度.json"
        self.request.side_effect = lambda *a, **k: BytesIO(b"wrong")
        result = self.call("upload", "--image-manifest", manifest, data=self.op, code=1)
        self.assertEqual(next(iter(result["assets"].values()))["status"], "unverified")
        self.assertEqual(result["operations"], [])
        self.request.side_effect = self.transfer
        self.call("upload", "--image-manifest", manifest, data=self.op)
        self.assertEqual([r.get_method() for r in self.sent], ["GET"])

    def test_invalid_source_continues_other_goods(self):
        (self.root / "样图.png").write_text("网页")
        self.call("apply", data=[self.op, {"op": "update", "id": 2, "name": "无图"}], code=1)
        self.assertFalse(self.sent)
        self.assertEqual(self.p[2]["name"], "无图")
        self.assertEqual(self.p[1]["info"], "旧文")

    def test_invalid_ticket(self):
        self.store.hooks["upload-token"] = lambda *a: {"status_code": 200, "data": {
            "file_url": "https://files.invalid/knowledge/s_7/a.png",
            "upload_url": "https://files.invalid/knowledge/s_8/a.png?temporary=private"}}
        self.call("upload", data=self.op, code=1)
        self.assertFalse(self.sent)

    def test_manifest_scope(self):
        manifest = self.root / "清单.json"
        self.call("upload", "--image-manifest", manifest, data=self.op)
        self.store.user_id = 8
        self.call("upload", "--image-manifest", manifest, data=self.op, code=1)
        self.assertEqual(len(self.sent), 2)

    def test_plan_does_not_upload(self):
        doc = self.call("plan", "--online", data=self.op)
        self.assertEqual(doc["summary"]["draft"], 1)
        self.assertFalse(self.sent)
        self.assertFalse(self.store.writes)


class Compatibility(Case):
    def test_saved_catalog_is_enough_for_offline_work(self):
        self.p[1]["sku_list"][0].update(content="示例价格", sku_name="合成规格")
        path = self.root / "目录.json"
        self.call("download", "--out", path)
        self.factory.reset_mock()
        doc = self.call("sku", "audit", "--catalog", path, "--id", 1, online=False)
        self.assertEqual(doc["summary"]["cards"], 2)
        self.assertEqual(doc["summary"]["price_signals"], 1)
        self.assertEqual(self.call("heat", "--catalog", path, online=False)["records"][0]["data"]["id"], 2)
        self.assertEqual(self.call("switch", "--catalog", path, online=False)["records"][0]["is_ai"], True)
        self.assertEqual(self.call("resolve", "--catalog", path, "--query", "示例1", online=False)["summary"]["unique"], 1)
        self.assertFalse(self.factory.called)

    def test_upload_paths_and_default_manifest_are_reusable(self):
        (self.root / "a.png").write_bytes(Images.png)
        (self.root / "b.png").write_bytes(Images.png)
        output = self.root / "素材.json"
        with patch("fuke.addons._product.uploads.urlopen", side_effect=lambda req, **kw: BytesIO(Images.png)):
            summary = self.call("upload", "--path", self.root / "a.png", "--path", self.root / "b.png", "-o", output)
        self.assertEqual(summary["uploaded"], 1)
        self.assertEqual(len(json.loads(output.read_text())["operations"]), 2)
        self.assertEqual(Path(summary["image_manifest"]), output.with_suffix(".images.json"))
        self.assertEqual(json.loads(Path(summary["image_manifest"]).read_text())["context"]["shop_id"], 7)
        self.assertNotIn("temporary=private", output.read_text())

    def test_upload_size_requested_and_invalid_source(self):
        path = self.root / "test.png"
        path.write_bytes(Images.png)
        doc = self.call("upload", "--path", path, "--max-image-bytes", 1, code=1)
        self.assertIn("超过", doc["errors"][0]["error"])
        self.assertFalse(self.store.calls)

    def test_multiple_identifiers_are_for_one_product(self):
        self.call("delete", "--id", 1, "--c-id", "002", code=1)
        self.assertFalse(self.store.writes)
        self.assertEqual(self.call("read", "--id", 1, "--c-id", "001")["summary"]["total"], 1)

    def test_duplicate_shop_cid_needs_backend_id(self):
        self.p[2]["c_id"] = "001"
        self.call("update", "--c-id", "001", "--name", "歧义", code=1)
        self.assertFalse(self.store.writes)
        self.call("update", "--id", 2, "--c-id", "001", "--name", "指定")
        self.assertEqual(self.p[2]["name"], "指定")

    def test_new_alias_follows_old_name(self):
        self.p[1]["alias"] = self.p[1]["name"]
        self.call("update", "--id", 1, "--name", "合成名称")
        self.assertEqual(self.p[1]["alias"], "合成名称")

    def test_detail_fallback_on_extended_lock_and_list_switch(self):
        def alternate(method, identifier, body):
            record = deepcopy(self.p[int(identifier)])
            record.pop("is_ai")
            record["extend"]["info_locked"] = record.pop("info_locked")
            return {"status_code": 200, "data": record}
        self.p[1]["info_locked"] = True
        self.store.hooks["getCommodityById"] = alternate
        self.call("update", "--id", 1, "--name", "改名")
        self.assertTrue(self.store.writes[0][1]["is_ai"])
        self.assertTrue(self.store.writes[0][1]["info_locked"])

    def test_switch_changes_returned(self):
        doc = self.call("switch", "--all", "--main-image-switch", "1", "--sku-switch", "on")
        self.assertEqual(doc["results"][0]["switch_changes"]["main_image_switch"], {"before": 2, "after": 1})
        self.assertEqual(doc["results"][1]["switch_changes"]["sku_switch"], {"before": False, "after": True})

    def test_sku_reverse_order_and_audit_only_fields(self):
        def reorder(method, identifier, body):
            body["sku_list"].reverse()
            for r in body["sku_list"]:
                r["updated_at"] = "日期"
        self.store.hooks["updateCommodity"] = reorder
        self.call("sku", "update", "--id", 1, "--sku-id", "a", "--content", "内容")
        self.assertEqual(self.p[1]["sku_list"][1]["content"], "内容")

    def test_card_scenes_follow_shop_representation(self):
        self.p[1]["sku_list"][0]["scenes"] = ""
        self.call("sku", "update", "--id", 1, "--sku-id", "a", "--scenes", '["蓝色", "规格"]')
        self.assertEqual(self.p[1]["sku_list"][0]["scenes"], "蓝色/规格")

    def test_card_ambiguity_is_local(self):
        self.p[1]["sku_list"].append({"sku_id": "a"})
        result = self.call("sku", "update", "--id", 1, "--id", 2, "--sku-id", "a", "--content", "改动", code=1)
        self.assertEqual(result["summary"]["verified"], 1)
        self.assertEqual(self.p[2]["sku_list"][0]["content"], "改动")
        self.assertEqual(self.p[1]["sku_list"][0]["content"], "甲")

    def test_late_page_failure_keeps_results(self):
        def late(method, identifier, body):
            if body["page"] == 2:
                return {"status_code": 400}
        self.store.hooks["getCommodityList"] = late
        doc = self.call("download", "--page-size", 1, code=1)
        self.assertEqual(doc["records"][0]["data"]["id"], 1)
        self.assertTrue(doc["partial"])

    def test_incomplete_catalog_will_not_infer_absence(self):
        def incomplete(method, identifier, body):
            return {"status_code": 200, "data": {"list": []}}
        self.store.hooks["getCommodityList"] = incomplete
        self.call("upsert", "--name", "样例", "--info", "正文", "--c-id", "001", code=1)
        self.assertFalse(self.store.writes)

    def test_legacy_local_catalog_can_be_used_with_apply(self):
        catalog = self.root / "目录.json"
        self.call("download", "--out", catalog)
        doc = self.call("plan", "--catalog", catalog, data={"op": "update", "id": 1, "alias": "新别名"}, online=False)
        self.call("apply", "--plan", self.file(doc))
        self.assertEqual(self.p[1]["alias"], "新别名")

    def test_previous_origin_mismatch(self):
        data = {"context": {"origin": "https://elsewhere.invalid"}, "operations": [{"op": "delete", "id": 1}]}
        self.call("apply", data=data, code=1)
        self.assertFalse(self.store.writes)

    def test_volatile_field_change_after_plan(self):
        plan = self.call("plan", "--online", data={"op": "update", "id": 1, "append_information": "一"})
        self.p[1]["updated_at"] = "另一个日期"
        self.p[1]["last_7_daily_heat"] += 1
        path = self.file(plan)
        self.call("apply", "--plan", path)
        self.call("apply", "--plan", path)
        self.assertEqual(self.p[1]["info"], "旧文一")
        self.assertEqual(len(self.store.writes), 1)

    def test_selected_catalog_delete_and_verify(self):
        doc = self.call("list", "--id", 1)
        self.call("delete", data=doc)
        self.assertEqual(list(self.p), [2])

    def test_merged_card_and_image_update(self):
        self.call("update", data={"id": 1, "sku_updates": {"a": {"content": "新文本"}},
                                 "main_image_info": "A&B\n第二行", "sku_switch": True})
        self.assertEqual(self.p[1]["extend"]["web_main_image_info"], "A&amp;B<br>第二行")
        self.assertEqual(self.p[1]["sku_list"][0]["content"], "新文本")
        self.assertEqual(len(self.store.writes), 1)

    def test_authoritative_second_check(self):
        index = 0
        def intermittent(method, identifier, body):
            nonlocal index
            if self.p[1]["sku_switch"]:
                index += 1
                if index == 2:
                    return {"status_code": 200, "data": {**self.p[1], "sku_switch": False}}
        self.store.hooks["getCommodityById"] = intermittent
        doc = self.call("switch", "--id", 1, "--sku-switch", "on", code=1)
        self.assertEqual(doc["summary"]["unverified"], 1)
        self.assertEqual(index, 2)

    def test_category_many_commands_same_category(self):
        rows = [{"op": "bind", "name": "同组", "id": 1}, {"op": "bind", "name": "同组", "id": 2},
                {"op": "unbind", "name": "同组", "id": 1}]
        result = self.call("category", "apply", "--write-workers", 4, data=rows)
        self.assertEqual(result["summary"]["verified"], 3)
        self.assertEqual(self.store.categories[1]["commodity_ids"], ["2"])
        self.assertEqual(sum(c[1].endswith("getCommodityList") for c in self.store.calls), 2)

    def test_concurrent_binding_order_per_product(self):
        self.call("template", "apply", "--write-workers", 3, data=[
            {"op": "add", "id": 1, "template_id": 21}, {"op": "remove", "id": 1, "template_id": 20},
            {"op": "bind", "id": 2, "template_id": 11}])
        self.assertEqual(self.p[1]["supplement_templates"], [{"id": 21}])
        self.assertEqual(self.p[2]["template_id"], 11)

    def test_restoring_zero_unlinks_only_standard(self):
        self.call("template", "restore", data=[{"id": 1, "old_template_id": 0, "new_template_id": 10}])
        self.assertEqual(self.p[1]["template_id"], 0)
        self.assertEqual(self.p[1]["supplement_templates"], [{"id": 20}])

    def test_empty_restore(self):
        result = self.call("template", "restore", data={"binding_changes": []})
        self.assertEqual(result["summary"]["total"], 0)
        self.assertFalse(self.store.writes)

    def test_empty_category(self):
        self.call("category", "create", "--name", "空分类")
        doc = self.call("category", "list")
        self.assertEqual(doc["records"][0]["commodity_ids"], [])

    def test_bad_supplement_read_does_not_clear_existing(self):
        self.store.hooks["getCommoditySupplementTemplates"] = lambda *a: {
            "data": {"count": 1, "list": []}, "status_code": 200}
        self.call("template", "add", "--id", 1, "--template-id", 21, code=1)
        self.assertFalse(self.store.writes)


    def test_list_as_switch_selector_preserves_all_unrequested_fields(self):
        self.p[1]["sku_switch"] = True
        listing = self.call("list")
        self.assertFalse(listing["records"][0]["sku_switch"])
        self.call("switch", "--info-locked", "on", data=listing)
        self.assertTrue(self.p[1]["sku_switch"])
        self.assertTrue(self.p[2]["info_locked"])
        self.assertEqual(self.p[1]["info"], "旧文")
        self.assertEqual(self.p[1]["web_info"], "旧文")

    def test_switch_input_ignores_name_and_body(self):
        self.call("switch", data=[{"id": 1, "info": "", "name": "未要求改名", "name_switch": False}])
        self.assertEqual(self.p[1]["name"], "示例1")
        self.assertEqual(self.p[1]["info"], "旧文")
        self.assertFalse(self.p[1]["name_switch"])

    def test_update_with_catalog_preserves_body(self):
        listing = self.call("list", "--id", 2)
        self.call("update", "--alias", "只改别名", data=listing)
        self.assertEqual(self.p[2]["alias"], "只改别名")
        self.assertEqual(self.p[2]["info"], "旧文")

    def test_malformed_plan_entry_does_not_cancel_other_rows(self):
        plan = self.call("plan", "--online", data={"op": "update", "id": 1, "alias": "可继续"})
        plan["entries"].append(None)
        doc = self.call("apply", "--plan", self.file(plan), code=1)
        self.assertEqual(doc["summary"]["verified"], 1)
        self.assertEqual(self.p[1]["alias"], "可继续")

    def test_alternate_api_field_passthrough(self):
        self.call("update", "--id", 1, "--set", "example_field=12")
        self.assertEqual(self.p[1]["example_field"], 12)

    def test_mismatched_row_shop(self):
        self.call("delete", data=[{"shop_id": 8, "id": 1}], code=1)
        self.assertFalse(self.store.writes)

    def test_mismatched_category_locator(self):
        self.call("category", "bind", data=[{"name": "分类", "id": 1, "c_id": "002"}], code=1)
        self.assertFalse(self.store.writes)

    def test_late_template_page_error_keeps_first_page(self):
        def fail(method, identifier, body):
            if body["page"] == 2:
                return {"status_code": 400}
        self.store.hooks["getCommodityTemplateList"] = fail
        doc = self.call("template", "list", "--details", "--template-type", 1, "--page-size", 1, code=1)
        self.assertEqual([r["id"] for r in doc["records"]], [10])

    def test_sku_upload_keeps_original_cards(self):
        self.call("sku", "upload", data=[{"spu_id": "001", "sku_id": "new", "content": "样例"}])
        self.assertEqual(len(self.p[1]["sku_list"]), 3)
        self.assertEqual(self.p[1]["sku_list"][-1], {"sku_id": "new", "content": "样例"})


if __name__ == "__main__":
    unittest.main()
