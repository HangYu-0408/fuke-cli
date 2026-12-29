"""从合成目录导出，经规格明细编辑后写进模拟商品，再在线上命令入口回读。"""
import csv
from copy import deepcopy

from fuke.addons._catalog_export import output
from fuke.addons._catalog_xlsx import workbook
from fuke.addons._agent_table import load_table

if __package__:
    from .test_product import Case
else:
    from test_product import Case


class SkuTables(Case):
    def catalog(self, suffix):
        self.p[1]["sku_list"] = [{"sku_id": "000012345678901234567", "sku_name": "甲",
                                 "content": "旧", "scenes": "A/B", "sku_img": "保留", "id": 987},
                                {"sku_id": "0002", "content": "乙", "scenes": ["002"]}]
        self.p[2]["sku_list"] = [{"sku_id": "0002", "content": "第二件"}]
        data = deepcopy(list(self.p.values()))
        data[0]["sku_list"][0].update(content="000123\n说明", scenes="000/002", id=444, extra="不带回")
        data[0]["sku_list"][1].update(scenes=["003", "004"])
        data[1]["sku_list"][0]["content"] = "另一件的内容"
        data[0]["relation_skus"] = [{"id": 88, "sku_id": "0002", "content": "关联不写回"},
                                    {"id": 89, "sku_id": "0044", "content": "不可新增"}]
        file = self.root / ("商品目录" + suffix)
        output(file, {"kind":"download", "context":{"shop_id":7,"platform":"pdd"},
                      "records":data, "errors":[]})
        return file

    def test_catalog_xlsx_round_trip(self):
        path = self.catalog(".xlsx")
        detail = load_table(path, sheet="规格明细")
        headers = [item["header_name"] for item in detail["headers"]]
        detail["rows"][0][headers.index("内容")] = "000888\n用户补充"
        workbook(path, {"店铺商品": [["名称"], ["摘要页"]], "规格明细": [headers, *detail["rows"]]})
        result = self.call("sku", "upload", "--input", path)
        self.assertEqual(result["sku_table"], {"sheet":"规格明细","input_rows":5,
                                              "native_cards":3,"skipped_relations":2})
        self.assertEqual(len(self.store.writes), 2)
        self.assertEqual(result["summary"]["verified"], 2)
        data = self.call("read", "--id", 1)["results"][0]["record"]
        self.assertEqual(data["sku_list"], [
            {"sku_id":"000012345678901234567","sku_name":"甲","content":"000888\n用户补充",
             "scenes":"000/002","sku_img":"保留","id":987},
            {"sku_id":"0002","content":"乙","scenes":["003","004"]}])
        self.assertEqual(self.p[2]["sku_list"],[{"sku_id":"0002","content":"另一件的内容"}])
        self.assertEqual(self.p[1]["name"],"示例1")
        self.assertEqual(self.p[1]["info"],"旧文")

    def test_catalog_csv_embedded_cards(self):
        path = self.catalog(".csv")
        result = self.call("sku","upload","--input",path)
        self.assertEqual(result["sku_table"]["native_cards"],3)
        self.assertEqual(result["sku_table"]["skipped_relations"],2)
        self.assertEqual(self.p[1]["sku_list"][0]["content"],"000123\n说明")
        self.assertEqual(self.p[1]["sku_list"][1]["scenes"],["003","004"])
        self.assertEqual(len(self.p[1]["sku_list"]),2)

    def test_plain_csv_grouping_and_partial_error(self):
        path = self.root / "卡片.csv"
        with path.open("w",encoding="utf-8-sig",newline="") as f:
            csv.writer(f).writerows([
                ["SPU ID","SKU ID","内容","触发场景","名称","操作","备忘"],
                ["001","00007","0007","00009","忽略","delete","无关"],
                ["001","00008","其他","001/002","","",""],
                ["002","","无编号","","","",""]])
        result = self.call("sku","upload","--input",path,code=1)
        self.assertEqual(result["summary"]["errors"],1)
        self.assertEqual(len(self.store.writes),1)
        self.assertEqual(self.p[1]["sku_list"][-2:],[
            {"sku_id":"00007","content":"0007","scenes":"00009"},
            {"sku_id":"00008","content":"其他","scenes":"001/002"}])
        self.assertEqual(self.p[1]["sku_list"][0]["content"],"甲")

    def test_explicit_sheet_selector_and_long_text(self):
        path = self.root / "明细.xlsx"
        text = "商品说明"*10000
        workbook(path,{"空白":[["表头"]],"新卡片":[["规格编号","内容","触发场景"],["a",text,'["0001"]']]})
        self.call("sku","upload","--sheet","新卡片","--id","1","--input",path)
        self.assertEqual(self.p[1]["sku_list"][0]["content"],text)
        self.assertEqual(self.p[1]["sku_list"][0]["scenes"],["0001"])
        self.assertEqual(self.p[1]["sku_list"][0]["sku_img"],"图")

    def test_associations_only_does_not_select_shop(self):
        path=self.root / "关联.csv"
        path.write_text("平台商品编号,平台规格编号,规格来源,内容\n001,a,尺码表可关联规格,不导入\n",encoding="utf8")
        result=self.call("sku","upload","--input",path,online=False)
        self.assertEqual(result["summary"]["skipped_relations"],1)
        self.factory.assert_not_called()
        self.assertEqual(self.store.writes,[])
