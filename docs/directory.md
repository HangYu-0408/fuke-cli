# 负责人店铺与授权清单

`fuke directory shops` 汇集店铺编号、平台、启停状态、应用模板及后台记录的授权信息。要逐店核对平台授权状态、平台店名和到期时间，可用 `fuke directory authorizations` 或在 `shops` 后加 `--with-authorizations`。两个命令均只读。

```sh
fuke directory shops --profile 员工 --customer 李经理 --customer-id 77 --out 负责人店铺明细.xlsx
fuke directory shops --profile 员工 --customer-params '{"company_name":"示例企业"}' --out 店铺清单.json
fuke directory authorizations --profile 员工 --customer-id 77 --platform 拼多多 --out 授权明细.xlsx
fuke directory shops --profile 店主 --with-authorizations --out 本店授权.csv
fuke directory shops --input 店铺清单.json --out 店铺清单.xlsx
```

## 选择范围

- 员工通过管理后台查询。可多次指定 `--customer-id` 主账号编号或 `--customer` 负责人全名。同名负责人可用主账号编号区分。要按负责人关键词或其他条件筛选，可用 `--customer-search` 或 `--customer-params`。指定 `--all-customers` 可查后台全部可见客户。
- 店主通过福客中心查询当前账号可见的店铺。企业名称、销售经理和店铺席位等管理后台字段可能为空。
- 两种身份都可用 `--shop-id`、`--shop`、`--platform`、`--keyword` 缩小范围。同一主账号下按店铺编号去重，同名但不同编号的店铺分别列出。环境、域名和版本可通过 `--env`、`--base-url` 和 `--api-version` 指定。

## 读取与导出

默认输出 JSON。Excel 包含逐店明细和负责人汇总，部分读取失败时另列“未完成项”。CSV 只导出逐店明细。授权状态未查到的店铺不计入“未授权”。状态 `partial` 表示部分完成，可查看 `errors` 定位未完成项。

保存 JSON 后用 `--input` 可离线转成其他格式，无需登录。导入旧版文件时只保留名册和授权相关字段。离线转换沿用已保存的内容，不会补查平台授权。
