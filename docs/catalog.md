# 工作台商品与尺码表

`fuke catalog` 可以下载商品与规格、按咨询热度取榜、查看详情信息的使用状态、管理尺码表和查询店铺授权状态。仅需主程序自带的 Python 标准库和项目代码，Excel 也不需要另装软件。

示例全部使用虚构编号。店铺相关命令沿用已有登录。客户可指定 `--profile`，员工代办可加 `--customer` 或 `--customer-id`。店铺可按编号选，也可以用 `--shop` 配合 `--platform`。环境用 `--env`、`--base-url` 或 `--api-version` 调整。选项放在具体动作后面。

```sh
fuke catalog hot --profile 示例客户 --shop-id 101 --out 热度商品.xlsx
fuke catalog details --profile 示例员工 --type admin --customer-id 201 --shop 示例店 --platform 淘宝 --out 详情状态.xlsx
fuke catalog size --help
```

## 热度榜、详情和下载

| 需求 | 示例 |
| --- | --- |
| 取近 7 日咨询热度前 100 名及规格 | `fuke catalog hot --shop-id 101 --out 热度.xlsx` |
| 取上架商品中前 30 名 | `fuke catalog hot --shop-id 101 --status 1 --top 30` |
| 保留全部名次，另取可用于绑定尺码表的规格 | `fuke catalog hot --shop-id 101 --all --skus --out 全榜.json` |
| 下载全店商品和详情 | `fuke catalog download --shop-id 101 --out 商品.json` |
| 按平台商品编号查详情 | `fuke catalog details --shop-id 101 --c-id 00031 --c-id 00032` |
| 搜商品，再筛选资料中含有指定文字的记录 | `fuke catalog details --shop-id 101 --search 外套 --keyword 面料 --out 外套.xlsx` |
| 从已下载资料筛出使用标准模板的商品 | `fuke catalog details --input 商品.json --mode 使用标准模板 --out 模板商品.xlsx` |
| 将已有结果转成工作簿 | `fuke catalog export --input 全榜.json --out 全榜.xlsx` |

**热度口径**　在线用商品列表的热度排序 `POST /commodity/getCommodityList`，发送 `sort_type=2`。排名取返回顺序，按页连续计数。近 7 日咨询热度取列表的 `last_7_daily_heat`，保留 0 和并列顺序。详情里的热度不会覆盖列表值。默认取盘点中的前 100 名，可用 `--top` 调整，`--all` 或 `--top 0` 取全部。网页未给出起止时刻、是否含当天、并列规则或刷新频率，下载时间 `fetched_at` 仅表示本次取数时间。资料没有表明该值等于销量或咨询人数。

`--search`、`--status` 和 `--params` 传给线上商品列表，在这一范围内取榜。上下架常用值为 0 全部、1 上架、2 下架。按分类等条件查询可传 `--params '{"category_id":9}'`。在取回的范围内，用 `--goods-id` 指定福客内部商品编号，`--c-id` 指定平台商品编号，多个编号可重复传。用 `--keyword` 查资料文字，可多次指定，命中任一词即保留。筛选后保留原名次。页大小用 `--page-size` 调整，同时读取的商品数用 `--workers` 调整。

`hot`、`details` 和 `download` 默认逐件读 `GET /commodity/getCommodityById/{id}`，包含正文、规格卡片 `sku_list`、分类、尺码表和服务实际返回的其他字段。只需列表时加 `--list-only`。加 `--skus` 会另读 `GET /commodity/getCommoditySkus`，用店铺编号和平台商品编号取可供关联的规格。工作簿把卡片与关联规格放在“规格明细”中，用“规格来源”区分。

**详情页状态**　网页编辑区按 `template_id` 选择信息来源。未绑定模板时为“单个商品信息”，绑定后为“使用标准模板”。`detail_info_enabled` 表示是否选择单品详情页信息，未返回模板字段时为未知。可用 `--mode 单个商品信息`、`--mode 使用标准模板` 或 `--mode 未知` 筛选。另列正文是否有值、信息锁定、商品 AI、名称、主图和规格开关。锁定影响同步更新。当前页面未见另一个独立的详情页开通开关，不能据此确认实际回复是否采用了正文。

`--input` 可读取本命令或商品模块的 JSON、商品数组、标准输入 `-`。商品读表和转存无需登录。已有本模块的热榜直接保留名次。对普通商品文件使用 `hot` 时，根据文件内的热度值按数值降序排列，缺失值放在末尾并留空名次。结果中的 `ranking.source` 标明来源。文件可能只含部分商品。

## 尺码表

尺码表编号、福客商品编号、平台商品编号和规格编号各自独立。绑定用商品列表里的 `id`，关联具体规格用 `--skus` 返回的 `relation_skus[].id`。读写例子彼此独立。新建、修改、复制、绑定、启停、删除和设置自动学习都会实际提交。

```sh
fuke catalog size list --shop-id 101 --keyword 外套 --details --out 尺码表.xlsx
fuke catalog size list --shop-id 101 --source-type MANUAL
fuke catalog size list --shop-id 101 --keyword-type goods_id --keyword 301
fuke catalog size list --shop-id 101 --text --keyword 示例
fuke catalog size get --shop-id 101 --id 401 --out 单表.json
fuke catalog size scenes --shop-id 101
fuke catalog size presets --shop-id 101
fuke catalog size templates --shop-id 101
fuke catalog size recognize --image 尺码图.png
```

来源可用商品详情图 `PRODUCT_DETAIL_IMG`、规格名称 `SKU_NAME`、手动创建 `MANUAL` 或服务支持的新值。`scenes` 查特殊场景，`presets` 查维度预设，`templates` 查知识库中的文字推荐模板。`recognize` 用已登录身份上传图片并返回识别文字，无需选店，也不会自动创建尺码表。

### 新建与修改

将下面的合成样例保存为 `示例.json` 就能用作表格式尺码表输入。可直接复用单份 `size get` 保存的 JSON。表格内容可用对象或序列化文本，维度顺序和每行的 `values` 对应。

```json
{
  "name": "示例外套",
  "goods_ids": [301],
  "relation_sku_ids": [],
  "enabled": 1,
  "critical_strategy": "LARGER",
  "table_data": {
    "version": 2,
    "items": [{
      "description": "示例",
      "params": [{"key": "height", "name": "身高", "unit": "cm", "type": "RANGE", "is_custom": false}],
      "rows": [{"recommended_size": "S", "values": ["150~155"]}]
    }]
  }
}
```

```sh
fuke catalog size create --shop-id 101 --input 示例.json
fuke catalog size create --shop-id 101 --text --name 示例文字表 --content "示例款请参考尺码图" --goods-id 301
fuke catalog size update --shop-id 101 --id 401 --name 示例新名称
fuke catalog size update --shop-id 101 --id 401 --input 示例.json --critical-strategy SMALLER
fuke catalog size copy --shop-id 101 --id 401 --new-name 示例副本
```

修改会读取原表，再合并指定字段。传 `--goods-id` 或 `--sku-id` 时，会分别替换对应的关联列表，可重复传多个。临界策略 `LARGER` 推荐大码，`SMALLER` 推荐小码。特殊场景可在输入中提供 `special_scenes`，例如 `[{"scene_config_id":501,"auto_send":1,"knowledge":"示例说明"}]`。场景编号来自当前店铺，自动发送为 1，关闭为 2。新建未提供场景时沿用页面做法，查询当前场景并默认关闭自动发送。文字版按 `content` 或 `--text` 选择相应接口。

### 关联、启停与删除

```sh
fuke catalog size bind --shop-id 101 --id 401 --goods-id 301
fuke catalog size replace --shop-id 101 --old-id 401 --id 402 --goods-id 301
fuke catalog size unbind --shop-id 101 --id 402 --goods-id 301 --goods-id 302
fuke catalog size toggle --shop-id 101 --id 401 --id 402 --enabled off
fuke catalog size auto --shop-id 101
fuke catalog size auto --shop-id 101 --enabled on
fuke catalog size delete --shop-id 101 --id 401 --id 402
fuke catalog size delete --shop-id 101 --text --id 403
```

商品解绑只影响指定关联。删除尺码表会解除该表的全部商品关联。多份表的启停和删除默认按网页每批 100 份提交，可用 `--batch-size` 调整，后续批次可独立继续。文字版列表的删除逐份执行。自动学习是店铺设置，省略 `--enabled` 只读取当前值。

## 店铺授权状态查询

```sh
fuke catalog auth-status --shop-id 101 --out 授权状态.json
fuke catalog auth-status --input 授权状态.json --out 授权状态.xlsx
```

第一条读取已有店铺的状态、到期日、平台店名和商家类型。第二条离线转换已保存的结果，无需重新登录。

## 输出与验收

命令默认打印 JSON。带 `--out` 时将明细保存到指定文件，终端返回路径、统计和异常。JSON 保留可复用数据，Excel 支持长编号、可点击链接和“待核对”工作表，CSV 使用 UTF-8 并将嵌套内容保存在同一行。单件详情失败时保留列表信息并标记 `detail_read=false`。批量操作按服务返回的成功编号、失败明细分别记录。写入超时或回执不完整时，`outcome=unknown` 表示还需回读，命令不会自动重发该写入。

退出码 0 表示完成，1 表示有异常或待核对项，2 表示参数、身份或整体读取失败。离线测试命令如下。

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests_addons -p 'test_catalog*.py'
```

核对线上结果时，可以按相同店铺和筛选条件比较榜单、规格与商品详情，写入尺码表后可回读检查。
