# 智能体、场景绑定、表格知识和对话测试

运行 `fuke agent --help` 查看命令，运行 `fuke agent 命令名 --help` 查看参数。下面的编号、名称和输入均为虚构示例。创建、修改、发布、恢复、删除和绑定命令会直接写入所选店铺。示例可以分别使用。

## 选店与结果

首次登录使用主程序的 `fuke auth login`。已有登录时，`fuke agent login` 验证该身份能否取得店铺，`list-shops` 列出可见店铺。员工代客户处理时指定客户负责人或客户主账号。详见[身份和环境](身份和环境.md)。

```sh
fuke agent list-shops --profile 客户
fuke agent list-agents --shop 合成店 --platform 淘宝
fuke agent list-agents --profile 员工 --role admin --customer-id 81 --shop-id 11
fuke agent discover-agent --shop-id 11 --agent-name 合成助手 --output-dir 发现
```

- 在线命令可用 `--profile`、`--role`、`--customer`、`--customer-id`、`--shop-id` 或 `--shop` 与 `--platform`。环境可用 `--env`、`--base-url`、`--api-version` 临时选择。权限由实际服务决定。
- `--json` 输出机器可读结果。加 `-o 文件.json` 保存完整结果，终端显示摘要。`--output-dir` 用于写出旧版可读的多个文件。想保留不同次结果时使用不同的目录。
- `verified` 表示该项回读或核对是否一致。返回码 1 表示发现差异、未完成或有部分异常。先查看 `issues`、`error`、`write_error` 和回读结果。写入响应丢失时可用编号再次读取，避免重复新建。命中预期知识后，还可以根据实际回复判断回答质量。
- 本模块仅使用 Python 标准库和项目内已有的代码。离线资料处理不需要登录。普通提问和多轮回归使用福客店铺测试窗。需要追查后台日志时，可选择已有日志代理或阿里云日志服务。

## 新建、更新和恢复

```sh
fuke agent create-agent --shop-id 11 --name 合成助手 --description 回答选购问题 --prompt-file 提示词.txt
fuke agent snapshot-agent --shop-id 11 --agent-id A -o 原配置.json
fuke agent update-agent --shop-id 11 --agent-id A --description 处理选购和规格问题 --preview
fuke agent publish-agent-change --shop-id 11 --agent-id A --prompt-file 新提示词.txt --output-dir 发布记录
fuke agent restore-agent --snapshot 原配置.json
fuke agent inspect-agent-tables --shop-id 11 --agent-id A
```

`create-agent`、`update-agent`、`publish-agent-change` 可以用 `--prompt` 直接给文本，也支持 `--description-file`、`--related-goods`、`--related-order`、`--related-sku` 和 `--fields 设置.json`。普通版的发布走线上更新接口，保存后再读详情。只修改描述时保留原编辑器格式。修改提示词时会生成表格、待办和开放平台方法标签，也可在设置里直接提供 `web_clues`。

在提示词写 `##合成表##` 引用表格，也可用 `{openapi@M:尺码查询}` 引用已配置的方法。将 `M` 和名称换成 `fuke open methods` 返回的实际编号和显示名称。`inspect-agent-tables` 分开列出正文提到的表、编辑器实际关联的表、线上没有的表和缺少编辑器标签的表。绑定成功后仍可用对话测试检查实际效果。

`restore-agent` 接受详情 JSON、发现目录、版本目录或发布记录目录。它把名称、描述、提示词、编辑器内容和商品、规格、订单关联设置写回原智能体并逐项核对。仅有提示词的版本可额外指定 `--shop-id` 和 `--agent-id`。表格数据、场景和外部连接需要分别处理。删除智能体可用 `delete-agent --shop-id 11 --agent-id A --output-dir 删除记录`，先保存详情再删除并复查列表。删除后无法用旧编号恢复对象或绑定。

上述写命令支持 `--preview`，会读取线上资料并展示计划写入的内容。已有快照时可完全离线处理版本和差异。

```sh
fuke agent normalize-url demo.invalid --api-version v2
fuke agent create-version 工作区 项目甲 v2 新提示词.txt --snapshot 原配置.json
fuke agent prompt-check --original 提示词.txt --candidate 新提示词.txt
fuke agent plan-agent-change --baseline-json 发现/baseline.json --prompt-file 新提示词.txt --table-names-json 发现/tables.json --output-dir 变更
fuke agent check-agent-conflict --baseline-json 发现/baseline.json --current-json 当前配置.json
fuke agent publish-agent-change --change-bundle 变更 --output-dir 发布记录
fuke agent verify-agent-readback --bundle-dir 变更 --readback-json 发布记录/postwrite-readback.json
```

`discover-agent` 输出 `target.json`、`baseline.json`、`tables.json` 和 `discovery.json`。变更包保留 `manifest.json`、`candidate_fields.json`、提示词、说明和差异。可用 `--required-literals-json` 指定需要保留的文字数组。发布变更包会核对当前配置与基线，冲突时保留差异，可用最新配置更新方案或直接更新指定字段。可直接发布，已有旧版确认文件时可选用 `--confirmation-json` 核对。

## 本地表格与线上维护

```sh
fuke agent preview-table --input 合成表.xlsx --sheet 商品 --headers-json 字段.json -o 草稿.json
fuke agent check 草稿.json --required 编号 --header-field description
fuke agent verify 草稿.json 导出.json
fuke agent list-tables --shop-id 11
fuke agent create-table --shop-id 11 --input 草稿.json
fuke agent verify-table --shop-id 11 --table-id T --input 草稿.json
fuke agent get-table --shop-id 11 --table-id T -o 表格快照.json
fuke agent update-table --shop-id 11 --table-id T --patch 修改.json --output-dir 改表记录
fuke agent update-table --shop-id 11 --table-id T --input 替换.csv --preview
fuke agent restore-table --snapshot 表格快照.json
```

- `draft` 和 `preview-table` 等价，支持 Excel、CSV、JSON。含本地导出文件的 `verify-table` 继续离线核对，例如 `verify-table --input 草稿.json --against 导出.json`。只提供源文件时按线上表格核对，也可明确使用 `verify-online-table`。本地表格格式见[表格知识与商家接口](agent-open.md)。
- `create-table` 上传后回读表头和全部单元格，按需补上新表的列说明、类型和单位。同名同数据时复用已有表，已有字段设置差异记录在 `metadata_differences`。同名不同数据不覆盖。核对结果中 `changed_cells` 按不含表头的数据行、列编号定位，均从 1 开始。
- `get-table` 默认取全部行，`--keyword` 或 `--page` 用于局部查询，`--page-size` 设置单页条数。用于恢复时取完整快照。整表更新用 `--input`，仅改指定内容用 `--patch`。线上修改会按接口整表上传有变化的数据并回写字段设置。写前快照在 `--output-dir` 的 `table-before.json`，可加 `--rollback-on-error` 在核对失败时尝试写回原表，查看 `restoration.verified` 确认结果。

修改文件可以组合多个操作。下例把编号 01 的数量改为 12，再新增一行。

```json
{"operations":[
  {"op":"update_rows","where":{"编号":"01"},"set":{"数量":"12"}},
  {"op":"add_row","values":{"编号":"02","数量":"18"}}
]}
```

支持 `set_table_name`、`set_table_description`、`set_header_description`、`add_column`、`rename_column`、`delete_column`、`add_row`、`update_rows`、`delete_rows`、`bulk_update_rows`、`replace_text`。更新与删除可用 `row_numbers` 数组代替精确匹配的 `where`。批量逐行更新的 `updates` 项包含 `row_number` 和 `set`，需要时可把快照里对应的 `row_sha` 作为 `expected_row_sha` 检查行内容。

## 场景和绑定

```sh
fuke agent list-scenes --shop-id 11 --keyword 选购 --scope 3
fuke agent create-scene --shop-id 11 --question 怎么选
fuke agent bind-agent --shop-id 11 --agent-id A --scene-id 100 --condition-id 90
fuke agent bind-agent --shop-id 11 --agent-id A --input 批量问法.json
fuke agent inspect-agent-scene-binding --target-json 发现/target.json
```

场景可按 `--scene-id` 回读，或用 `--question` 匹配、创建。指定已有条件时保留原知识并追加。批量问法支持字符串或对象数组，例如 `["怎么选",{"question":"这款适合什么尺寸","product_id":"P"}]`。部分失败时根据每项的 `scene_id`、`condition_id`、`content_id` 和 `error` 续做。创建和绑定都支持 `--preview`。

默认按自定义场景查找，绑定检查会查看普通问答和自定义场景。可用 `--scope`、`--filters`、`--condition-json`、`--content-json` 调整知识库、筛选条件、订单阶段和发送设置。`bound` 表示查到已启用的绑定。`tag_verified` 和 `web_tag_verified` 说明内容是否包含智能体标签和编辑器标签。

- 新建条件时默认覆盖售前、发货前、发货后和售后，子状态与知识库配置使用同一份平台规则。需要限定阶段时可传 `--condition-json '{"order_stages":["售前"]}'`。也可以直接给实际的 `order_relation_type_list` 和 `sub_order_type_list`。
- 通过 `--product-id` 传平台商品编号，工具会查对应的店内编号。省略商品时新条件默认适用全部商品。`--condition-id` 会沿用所选条件已有的商品范围和订单状态，保留旧内容并追加智能体知识。

## 用测试窗核对实际回复

```sh
fuke agent products --shop-id 11 --keyword 合成商品
fuke agent list-csrs --shop-id 11 --keyword 售前
fuke agent ask --shop-id 11 --product P --question 怎么选尺寸 --also 还有其他规格吗
fuke agent ask --shop-id 11 --agent-id A --scene-id 100 --condition-id 90 --content-id 1 --product P --question 怎么选尺寸
```

- `ask` 返回实际回复 `answer`、本次对话的命中信息 `trace` 和测试条件 `runtime`。每个 `--also` 都另开对话，某次失败时其余问题继续执行。`--order-type`、`--csr-id`、`--specify-type` 和 `--dialogue-json` 可调整测试上下文。连续追问可用下方的回归命令。
- 可用 `--agent-id` 或 `--agent-name` 核对预期智能体，结果见 `agent_hit`。`--scene-id`、`--condition-id` 和 `--content-id` 分别核对场景、条件、知识内容，编号可取自 `bind-agent` 的结果。`binding_hit` 表示实测命中了所指定的全部知识编号。
- 这些目标只用于核对，不会改变店铺绑定或指定系统必须调用哪个智能体。指定目标时，有回复且各项都匹配才会返回 `verified=true`。未匹配时仍保留原回复和请求编号，可用 `trace.request_id` 查询日志。

## 多轮回归和日志诊断

```json
{"cases":[
  {"case_id":"选购","runtime":{"order_type":1,"focus_product":"P"},
   "messages":[{"content":"这款怎么选"},{"content":"换个商品呢","focus_product":"Q"}],
   "expectation":{"evaluator":"contains_all","expected":["规格"]}},
  {"case_id":"独立问法","messages":["可以介绍一下吗"]}
]}
```

```sh
fuke agent run-current-regression --target-json 发现/target.json --test-cases-json 测试.json --output-dir 回归
fuke agent query-sls-trace --shop-id 11 --uid D --output-dir 链路
fuke agent search-sls-logs --shop-id 11 --keyword 怎么选 --start-time 2026-01-01T08:00:00+08:00 --end-time 2026-01-01T09:00:00+08:00
fuke agent enrich-regression-logs --run-json 回归/raw_results.json --sls-traces failures --output-dir 补取
```

回归使用线上当前配置。每条用例独立，同一用例的轮次沿用历史。可用 `initial_history` 带入 user 和 assistant 的旧消息，某轮 `focus_product` 设为 null 清空焦点。支持 `exact`、`regex`、`contains_all`、`contains_any`、`not_contains_any`。没有明确判定规则时保留回复供评估。指定目标助手会逐轮检查命中情况，`--any-agent` 只检查回复，`--check-binding` 附加绑定核对。报告目录包括 `report.md`、`raw_results.json`、`failures.json`、`test_cases.json` 和逐轮原始响应。

- 对话的 `request_id` 对应日志的 `uid`。时间可以用 Unix 秒或带时区的 ISO 时间。默认沿用原福客 Agent 助手的 HTTPS 日志代理和随包公开 CA。仅在查日志时向所选代理发送当前福客客户令牌和店铺编号。已有福客身份即可尝试查询，不需要单独提供云密钥。可用 `--log-proxy` 或 `FUKE_LOG_PROXY_URL` 指定现有 HTTPS 日志代理。私有证书可用 `--ca-file` 或 `FUKE_LOG_PROXY_CA_FILE` 补充。由代理检查所选客户能否查询该店。
- 已开通阿里云日志直连的环境可选 `--log-mode direct` 或 `FUKE_SLS_MODE=direct`。`--sls-config` 或 `FUKE_SLS_CONFIG_FILE` 指向含 `endpoint`、`project`、`logstore` 的配置，沿用原有阿里云环境变量身份。可指定 `--max-pages` 和 `--max-candidates`，代理另有自身服务限制。
- 回归可用 `--sls-traces none|failures|all` 选择是否随测取证。已有结果可单独补日志，不会重发对话或改判。`event_coverage` 汇总找到的入口、场景选择、模型调用、回复、发送回执等线索。缺少日志、分页未完或归属未核实时，无法据此断言某一步没有执行。顾客是否收到回复还要看平台回执。

场景绑定检查按智能体编号识别。名称相同但编号冲突、缺少可核实的编号或只有失效标签时，不会仅凭名称报告已绑定。列表中标签失效时会尝试回读对应条件和内容详情。检查配置关系用 `agent inspect-agent-scene-binding`，检查实际回复用 `agent ask`。

## 离线验证

在仓库根目录运行。使用临时目录、模拟身份和合成接口，不访问福客或真实日志。

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests_addons -p 'test_bot*.py'
PYTHONPATH=src python3 -B -m unittest discover -s tests_addons -p 'test_agent_open.py'
```
