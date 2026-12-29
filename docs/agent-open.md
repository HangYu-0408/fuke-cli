# 表格知识与商家接口

用 `fuke agent --help` 和 `fuke open --help` 查看命令。前两节示例都能离线运行，不需要登录或选店。把文件名换成自己的路径即可。

两组命令都支持 `--json` 输出完整结果。加 `-o 文件.json` 后，完整结果写入该文件，终端显示摘要。输入 JSON 时，文件名写 `-` 可以从标准输入读取。

## 用已有表格生成草稿、查缺项或核对导出

```sh
fuke agent draft 商品.xlsx --sheet 商品 --name 商品选购表 --description 按型号查询 -o 草稿.json
fuke agent check 商品.csv --required 型号 --required 容量 --json
fuke agent check 草稿.json --header-field description
fuke agent verify 草稿.json 已有导出.json -o 核对.json
```

- `draft` 保留表名、说明、字段和各行文本，不上传。Excel 支持 `.xlsx`，默认第一张可见表。Excel 和 CSV 以首个非空行为表头。CSV 支持 UTF-8 和 GB18030。公式读取文件里保存的结果，链接只取地址。按显示格式补零的编号和日期取底层值，想保留显示形式时可用文本列。
- `check` 默认查全部列。用 `--required` 指定要查的列，可重复。结果分别列出缺少的列和空白单元格，0 和 false 都算有值。`--header-field` 还可查字段属性，如 `unit`。
- `verify` 按顺序核对列名和每个单元格。数据行号从 1 开始，不含表头。两边都有的表名和表格说明、源资料指定的列说明、类型和单位也会核对。文件名、平台生成的编号不参与比较。导出为 Excel 时可用 `--export-sheet` 选表。查看 `metadata_changes` 和 `changed_cells` 可找到差异位置及两边的值。只有部分分页数据时，结果会提示尚未核实。

JSON 可用记录数组、首行是表头的二维数组，或下方的草稿格式。福客导出的 `cell_data[].cell_value` 也可读。用 `--headers-json 字段.json` 可按列顺序补充或替换字段定义，文件内容可直接用下面的 `headers` 数组。

```json
{
  "name": "商品选购表",
  "description": "按型号查询",
  "headers": ["型号", {"header_name": "容量", "data_type": "number", "unit": "mL"}],
  "rows": [["001", "500"]]
}
```

## 从商家响应生成字段，预览连接请求

`样例.json` 可以只放原始响应对象，也可把请求、响应和字段来源放在一起。下面的 `itemId` 取自平台商品编号。

```json
{
  "request": {"itemId": "001"},
  "response": {"code": 0, "warehouses": [{"stock": 12}]},
  "attrs": {"itemId": "platform_goods_id"}
}
```

```sh
fuke open draft 样例.json -o 字段.json
fuke open preview openapi-test -f 字段.json --url https://merchant.invalid/stock --http-method GET --json
fuke open openapi-update 42 -f 编辑配置.json --preview
fuke open preview list -q name=库存 -q page=2
fuke open export -f 已有连接详情.json --for-test -o 测试配置.json
fuke open routes
```

- `draft` 生成入参 `input_binding`、测试值 `test_values`、出参 `output_config` 和状态字段 `status_fields`。可用 `--response 响应.json` 明确按原始字段读取，也可分开提供 `--request` 和 `--attrs`。对象数组会合并各项出现过的字段。属性路径可写 `rows[].id`。未确定的类型和来源标为“待核实”或“待填写”。出参含义、业务成功码、商家鉴权等按接口约定补充。
- `preview` 或原生动作加 `--preview` 只展示准备发往福客的请求。`sent: false` 表示没有发送，`would_write` 表示实际执行时是否会改动连接。预览不验证配置能否通过平台校验。请求头密钥和常见凭据会显示为 `***`，预览不会读取 `value_env` 指向的环境变量。
- `routes` 列出连接、引用、测试、保存、删除及日志等原生动作。可用 `--profile`、`--env` 或 `--origin` 选择福客身份和服务地址，`--open-path` 调整开放平台接口路径。`--url` 指商家接口地址。

## 查询开放平台和导出连接

开放平台的连接属于客户账号。福客中心身份可以直接使用。管理员工登录后，用 `--customer-id` 指定客户主账号，也能用 `--customer` 指定能唯一定位客户的负责人。CLI 复用当前员工登录切换客户，不会替换保存的员工身份。下方的身份名、编号和环境都是示例，按实际情况填写。

```sh
fuke open access --profile staff --env beta --role admin --customer-id 123
fuke open list --profile staff --env beta --role admin --customer-id 123 -q name=库存
fuke open detail 42 --profile center
fuke open references 42 --profile center -q page=2 -q page_size=20
fuke open methods --profile center
fuke open export 42 --profile center -o 编辑配置.json
fuke open export 42 --profile center --for-test -o 测试配置.json
fuke open logs --profile center --days 30 -q result=2 -q connection_name=库存
fuke open log 调用编号 --profile center
```

- `access` 用 `open_platform_openapi` 查看 OpenAPI 使用权限。`list` 自动按 `modes=2` 查询 OpenAPI 连接。可用 `-q name=库存` 按名称筛选。用返回的 `connection_id` 查详情、查引用或导出。`methods` 返回可供智能体选择的接口方法和 `method_id`。
- `logs` 按北京时间查最近 3 个自然日，页面也提供 7 天和 30 天。若服务返回混合记录，列表只显示 OpenAPI 及旧版未标注类型的记录。`page_openapi_count` 表示过滤后本页的条数，服务端跨页总数可能仍包括其他类型。用 `-q result=1` 筛选成功记录，2 表示失败。取记录里的 `invocation_id` 传给 `log`，可查看准备、执行、缺失参数和请求响应详情。留意 `request_truncated` 和 `response_truncated`，平台可能只保留了部分内容。
- `list`、`references`、`logs` 默认取第一页，每页 20 条。用 `-q page=2 -q page_size=20` 翻页。`export` 带 `-f` 时只转换本地详情，直接给连接编号时读取线上详情。
- 已保存的敏感请求头用 `keep_existing` 复用。普通自定义请求头在导出结果中可能是 `value_env` 占位符，发送前将对应环境变量设为实际值。新建连接时需要提供自己的请求头。

## 测试和维护连接

`fuke open test 42` 会读取保存的 OpenAPI 连接，用原有请求头和测试参数实际请求商家一次。测试不保存连接，但商家端可能执行实际业务。以下示例均只预览。

```sh
fuke open test 42 --preview
fuke open openapi-test 42 -f 测试配置.json --preview
fuke open openapi-create -f 新建配置.json --preview
fuke open openapi-update 42 -f 编辑配置.json --preview
fuke open delete 42 --preview
```

- OpenAPI 测试配置含商家地址、请求方法、请求头、入参绑定、测试值、出参、业务状态字段。保存时另加名称 `name`、场景描述 `scene_desc` 和产品 `product`。调用 `openapi-create` 新建，`openapi-update` 更新。
- `detail`、`export` 和 `test` 识别 OpenAPI 类型。查询引用或删除前，CLI 会先读取连接详情，核对是否为目标 OpenAPI 连接。旧版未返回 `mode` 时仍支持带有请求方法或接口地址的 API 资料。离线预览不会联网核对。
- 省略 `--preview` 会发送请求，创建、更新、删除会直接生效。写入结果未知时，可用 `detail` 或 `list` 核对。商家测试结果请结合 `success`、`http_status` 及响应内业务码判断。

**复制新连接时** 已保存的敏感头无法靠 `keep_existing` 迁到新的连接编号。请用新连接自己的值。实测环境的示例接口使用 `{"key":"Accept","value":"application/json","sensitive":true}` 可通过，换成 `false` 时服务返回字段无效。不同服务要求可能不同，可先用 `openapi-test` 核对。

命令成功返回 0。发现缺项、差异、资料不完整或执行失败时返回 1。可读部分会保留，留意 `issues` 或 `error`。

## 离线测试

在项目根目录运行，测试只用临时文件和模拟响应。

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests_addons -p 'test_*open*.py'
```
