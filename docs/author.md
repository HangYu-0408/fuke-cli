# 知识写作与维护

`fuke author` 可以从已有知识、顾客问法或商家规则开始，整理问答、自定义知识、推理话术和智能体配置。写作时按用户提供的业务口径、语气和修改范围处理。资料不足处可留空，让 Agent 结合上下文补全。生成的文件保存在本机，不会自动写回店铺。

以下示例的商品、编号和政策均为虚构。

| 想做的事 | 可直接使用的命令 |
| --- | --- |
| 提取顾客原话，为编写或验证知识准备素材 | `author collect` |
| 有业务规则，想生成提示词、配置表 | `author draft`、`author pack` |
| 查现有智能体和表格 | `author list-agents`、`author agent-detail`、`author fetch-tables` |
| 定位意图、找缺列、查已有覆盖 | `author locate`、`author gap`、`author audit`、`author matrix` |
| 写售后分支或复核提示词 | `author reason`、`author check` |
| 起草问答、维护已有知识或制作配置表 | `author options`、`author reference`、`author import` |

命令前加 `fuke`。各动作带 `--help` 可查参数。`--json` 显示完整结果，指定 `-o 结果.json` 时完整内容写入文件，终端给出摘要。`--input` 可接文件名或 `-` 读取标准输入 JSON。多数本地资料也可直接写文件名，支持 JSON、逐行 JSON、CSV、Excel，Excel 用 `--sheet` 选页。编号含前导零或位数长时，源表也宜保存为文本。部分结果有 `issues` 时返回 1，已经完成的行和文件仍可用。用词提醒、审核建议与发布结果分别看待。

## 直接试一份候选

把下面内容保存为 `需求.json`。也可以直接提供已有的 `agents`、接待摘要或每行一个问题的文本。

```json
{"agents":[{"name":"笔记本选纸","description":"顾客询问当前笔记本纸张和钢笔书写适用性","questions":["这款钢笔写会透吗"],"tables":["纸品参数"],"fields":["型号","纸张克重","适用笔型"],"products":["演示本甲"],"match_key":"商品编号和规格","example":"请问您想了解哪种规格的笔记本？","basis":"商家给出的选纸需求"}]}
```

```sh
fuke author draft 需求.json -o 候选.json --xlsx 配置.xlsx --csv-dir 参数表
fuke author check 候选.json --platform 京东
fuke author pack 候选.json --tables 参数.xlsx --existing 已有智能体.json --xlsx 对照.xlsx
```

只有第一条依赖上面的示例。生成的 `agents[]` 包含 `name`、`description`、`prompt`、`tables`、`fields`、`needs_human`、`basis`、`intents` 等。可用 `goal`、`workflow`、`tone`、`example`、`limits`、`handoff` 提供现成段落，也可直接给 `prompt` 或旧稿 `agent_name`、`sections`、`full_prompt`。初稿来自规则和给定资料，用户已有的 Agent 负责梳理例外和润色。`check` 支持 `--text`，也可用 `--kind agent` 或 `--kind reason` 选评分表。结果含原有经验的用词级别、上下文、引用和缺项。给每项提供 `scores` 维度分数后计算总分，没打分时留空。

## 用顾客原话准备写作素材

```sh
fuke author collect --input 接待.json --category 纸品 --categories 类目.json --work-dir 素材 --xlsx 问法.xlsx
fuke author collect --from-records 素材/scope_records.json --product-id 001 -o 单品.json
fuke author draft 单品.json --table-name 纸品参数 --field 适用笔型 -o 单品候选.json
```

`类目.json` 可以写成 `{"纸品":["笔记本","便签"]}`。接待可直接给记录数组，或 `records`、`full_records`、旧 `material.full_records`。可用 `顾客原声`、`关联商品`、`商品编号`、`品类`、`意图`、`问题时间`，也能读后台扁平字段和嵌套的 `result`、`ai_params`。`--product` 做标题或编号包含匹配，`--product-id` 精确取编号。`--keyword` 可重复，`--scope` 只记录语义范围说明，便于助手判断。

`--work-dir` 另存明细 `scope_records.json`、归纳结果 `scope_material.json` 和可读摘要 `scope_digest.txt`。需要逐条核对旧回复时，可对照实际对话和适用商品，再决定哪些内容写入知识。

`collect` 优先采用记录上已有的「意图」，缺失时结合问法做规则初分。来自接待材料的候选在 `questions` 保存原问，在 `row_keys` 保留对应明细编号。「其他咨询」且 `needs_review` 为真的一组是待归类素材，里面可能有多个不同诉求。可以让 Agent 结合商品与上下文给每条记录补写「意图」，之后重新生成候选。比如将 `素材/scope_records.json` 另存为 `意图已整理.json`，更新 `records` 内对应行的「意图」后运行以下命令。

```sh
fuke author draft 意图已整理.json -o 候选.json
fuke author check 候选.json
```

以下是**在线读取**示例，换成授权身份和店铺。只有需要在线读取时才用主程序已有的登录。员工按负责人或客户主账号代办。`--env`、`--base-url`、`--api-version` 和 `--profile` 复用主程序配置。

```sh
fuke author collect --profile 客户示例 --shop-id 71 --start 2025-01-01 --end 2025-01-03 --work-dir 素材
fuke author collect --profile 员工示例 --customer-id 19 --shop-id 71 --day 2025-01-03 --params '{"ai_mode":2}' -o 接待.json
fuke author list-agents --shop-id 71
fuke author agent-detail --shop-id 71 -o 已有智能体.json
fuke author fetch-tables --shop-id 71 -o 表格.json
```

日期按天取数，可重复 `--day` 或提供起止日期。`--page-size` 是分页大小。`--params` 可传服务当前支持的接待查询字段。智能体和表格可分别重复提供 `--agent-id` 和 `--table-id` 读取指定项。需要核对的日期、页或详情失败会列出原因。

## 场景归属和表格核对

```sh
fuke author locate 候选.json --kb 知识.xlsx -o 定位资料.json
fuke author gap 候选.json --tables 表格.json --gap-input 所需字段.json --csv-dir 待补表格 -o 缺口.json
fuke author pack 候选.json --mapping 归属.json --kb 知识.xlsx --table-gap 缺口.json -o 配置.xlsx
fuke author audit 已有智能体.json --tables 表格.json --aliases 问法别名.json --key 型号 -o 配置核对.xlsx
fuke author matrix 已有智能体.json --existing 另一版.json -o 版本对照.xlsx
```

- `--kb` 接受导出工作簿、快照或场景字典。保留同名场景的多条条件，按名称、触发词和内容提供检索线索。`unresolved` 只表示尚未定位。助手可对照全库给出多对多的 `--mapping`，见[意图与表格](../skills/fuke/references/意图定位与表格.md)。
- `--tables` 可重复给出表格 JSON、CSV、Excel 或目录。`--gap-input` 接受 `{"gap_items":[{"target_table":"纸品参数","param_tag":"纸张克重","sources":[{"agent":"笔记本选纸","intent_name":"选纸"}],"reason":"回答书写适配"}]}`。缺表时可按实际商品生成待填表。已有值保留，新增列留空，建议集中列在“表格缺口清单”。不提供表格清单时，未找到引用不能证明线上缺表。
- `--aliases` 可用 `{"纸张克重":["多厚","多少克"]}`。配置核对区分专属回答和综合引用，`--broad-fields` 可调整按字段数估算综合引用的起点，单个智能体也可用 `broad` 指定。`--key` 检查同一键下多行差异。
- `pack`、`audit`、`matrix` 不给输出路径时各自写到当前目录的 `exports`。`-o` 可直接写 Excel，或用 `--xlsx` 与 `-o 结果.json` 同时保存。已有同名指定文件会被覆盖。

## 推理话术

```json
{"title":"收到的本子少了一册","steps":[{"check":"结合顾客消息检查缺少哪一册","branches":[{"when":"顾客尚未说明","messages":["抱歉给您添麻烦了。","请问缺少的是哪一册？"]},{"when":"顾客已说清且需要核实","reply":"请稍等，我来帮您核实。","todo":true}]}]}
```

```sh
fuke author reason 分支.json --text-out 推理.txt -o 核对.json
fuke author reason 推理.txt --format legacy --todo '{待办@默认}' -o 历史格式.txt
fuke author check 推理.txt
```

`blocks` 可放多段，`branches` 可嵌套，`action` 可表达动态回复。默认 `init` 使用 `[sep]`，`legacy` 使用 `{分隔符}`。查看每段 `warnings`，已有正文可直接转写。业务取舍见[推理与售后](../skills/fuke/references/推理与售后.md)。

## 整理问答和自定义知识

```sh
fuke author options 自备语料.csv
fuke author reference 自备语料.csv --shop-profile 店铺资料.json --output-dir 参考稿
fuke author reference 自备语料.csv --content-mode zero-source --output-dir 问题稿
fuke author import 审核后.xlsx --output-dir 导入资料
```

- 语料可以是每行一个问题的文本、表格、JSON 或 `collect` 保存的对话资料。可用“知识库类型”列标注“问答知识库”或“自定义知识库”，也可提供“行业类目、二级类目、平台、场景、咨询意图”等信息。
- 用普通问法起稿时，按本次资料卡中的 `facts` 和 `replies` 及问法意图拟写候选。旧语料里的答复不会直接套到新店。只想收集问题时，`--content-mode zero-source` 将答案留空。已经有确定的问答资料时，`author import` 可直接整理原答案。
- 默认只处理给定资料。需要示例时才用 `--supplements`。例如 `fuke author reference --category 食品 --supplements` 会列出通用问法和食品类目的自定义示例。提供了语料时，此选项只追加对应类目示例。示例带来源标记，不能据此认定店铺政策。资料卡和匹配方法见[问答参考](../skills/fuke/references/新店问答参考.md)。

指定 `--output-dir` 后可生成两库明细 CSV、配置模板、审核清单和整理结果 JSON。同名批次自动编号。审核表默认选取标为通过、已通过或保留且有最终答案的行，可重复使用 `--status` 选择其他标记。缺问题或答案的行会列出原因。

## 维护已写入的知识

```sh
fuke kb list --shop-id 71 --repository all --knowledge normal --out 已有知识.json
fuke author reference 已有知识.json --output-dir 待修改 --out 待修改.json
fuke author import 修改后.xlsx --output-dir 配置资料 --out 修改内容.json
```

可以用 `--repository qa` 或 `--repository custom` 单独选库。读取 `kb list` 输出时，`reference` 将正文开头的“【问法】”与原答案分开。没有这个标识时，用场景问法或标题定位，保留正文。同一问法下不同条件和知识条目各列一行。JSON 和审核清单保留原店铺、场景、条件及知识编号，方便核对具体适用范围。

按用户需要调整答案、语气或适用场景。选择审核表方式时，把更新内容写入“审核后答案”，再用 `author import` 整理。实际写回原店时，可用 `kb` 按编号修改并复查，避免把修改稿当成新增知识重复导入。

## 离线测试

```sh
PYTHONPATH=src python3 -B -m unittest discover -s tests_addons -p 'test_author*.py'
```

以上测试使用模拟响应。业务资料见[写作与配置索引](../skills/fuke/references/写作与配置索引.md)。
