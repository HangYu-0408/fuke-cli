# 根据业务规则配置和维护知识库

这组命令把商家给出的规则放到目标店铺的问答或推理知识里。助手负责理解原文、选择场景、拟写回复和判断是否需要人工处理。命令负责读取原文、匹配商品、生成后台字段、保存和核对结果。已有方案可以直接保存，已有场景可以直接查看，工具之间没有固定的调用顺序。

使用主程序已有的 Python 3.10 或以上版本，只用标准库，无需安装 Excel、浏览器或第三方包。Mac 与 Windows 命令相同。下面的编号、店名和问答都是虚构示例，实际使用时替换为目标店铺的资料。

| 想做的事 | 命令 | 对店铺的影响 |
| --- | --- | --- |
| 生成 41 题空表、预填或按原文制表 | `template`、`prefill` | 仅本地 |
| 读取一份或多份资料、整理同题回答 | `read`、`organize` | 仅本地 |
| 查看订单阶段和子状态 | `conditions --platform 平台` | 仅本地 |
| 检查方案、生成可读预览、模拟整组合并 | `check`、`preview`、`merge` | 仅本地 |
| 搜索、按编号读场景、查条件、查商品、查知识库状态 | `retrieve`、`scene`、`conditions --scene-id 编号`、`products`、`capabilities` | 在线读取 |
| 单独新建自定义场景 | `create` | 创建场景并回读 |
| 配置问答和推理知识 | `save`、兼容命令 `fuke init apply --apply` | 按方案创建场景、新增或更新条件下的知识 |
| 核对保存结果或检查顾客问法 | `verify`、`recall` | 在线读取 |

加 `--json` 查看完整结果。再加 `--out 结果.json` 时，文件保存完整内容，屏幕显示摘要。JSON 输入可用 UTF-8 文件，也可用 `-` 从标准输入读取。命令出错返回 1，批量操作会保留可用结果。查看 `errors` 确认没完成的项，`warnings` 是供判断的提示。

## 用哪家店

在线命令复用 `fuke` 当前登录。客户可以指定 `--role center --shop-id 21`，员工可用 `--role admin --customer-id 42 --shop-id 21`。也可换成 `--customer "测试负责人"` 或 `--shop "合成测试店" --platform 拼多多`。子账号沿用主程序核对的主账号归属和可见店铺。用 `--profile` 切登录别名，`--env`、`--base-url`、`--api-version` 可指定本次服务。无需在方案或表格里写登录信息。

检索结果、方案和执行记录里已有的客户、店铺、平台和环境会与实际目标核对。已有店铺编号可省去选店参数。员工可沿用记录里的主账号编号。本地命令无需登录，预览时只给平台也可以展开默认订单状态。

## 41 题和商家原文

```text
fuke kb template --out 空表.xlsx
fuke kb prefill --input 原文.json --out 预填.xlsx
fuke kb template --rows 原文.json --out 本次规则.xlsx
fuke kb read --input 本次规则.xlsx --out 来源.json
fuke kb organize --input 首份.xlsx --input 补充.json --markdown 整理稿.md --out 整理.json
```

空表有「配置问题」「业务逻辑」「特殊备注」三列，第 22 题是商品产地。业务逻辑记录店铺的实际规则，特殊备注可放例外、适用范围、是否实际操作等。按题号、问题或原文填写均可。下例可用作 `原文.json`。

```json
[
  {"题号": 1, "业务逻辑": "向顾客问好", "特殊备注": "使用简短问候"},
  {"配置问题": "样品怎样领取？", "业务逻辑": "请先说明需要哪款样品", "product_ids": ["A1", "B2"]}
]
```

`template --prefill` 与 `prefill` 都保留其余标准问题，自定义问题放末尾。`template --rows` 只生成给出的行。有指定商品时自动附加「商品ID」列，编号按文本保存。也可给 `read` 传三列数组、问题与答案的对应表或先前读表结果。多张工作表可用 `--sheet` 选择。存在无计算结果的公式、错误单元格或缺失问题时，查看 `issue` 和原单元格位置。

文档中的检索与方案示例使用「本次规则.xlsx」第 3 行的样品规则。换用标准预填表时请按实际行号引用。单表行号如 `row-2`，多份来源加文件顺序，如 `1:row-2`。整理时同题、同答案、同备注、同商品范围共用一条规则并保留全部来源。同范围不同答案会标记 `different_answers`。空白、存疑和未引用的行分别保留。商家没有给出的政策不从题目、历史店铺或示例推导。

## 查候选、商品与后台条件

```text
fuke kb retrieve --shop-id 21 --query "能领样品吗" --query "我想先看看样品" --out 候选.json
fuke kb retrieve --shop-id 21 --intake 来源.json --intents 意图.json --out 检索.json
fuke kb scene --shop-id 21 --scope 1 --scene-id 31 --out 场景.json
fuke kb conditions --platform 淘宝
fuke kb conditions --shop-id 21 --scene-id 31
fuke kb products --shop-id 21 --product-id A1 --product-id B2 --json
fuke kb products --shop-id 21 --query 样品
fuke kb capabilities --shop-id 21
```

`意图.json` 可含多个意图，每项可引用多个来源，同一行也可按订单状态或商品拆分。

```json
{
  "items": [
    {"id": "sample", "source_ids": ["row-3"], "utterances": ["能领样品吗", "我想先看看样品"], "product_ids": ["A1"]}
  ]
}
```

- 普通咨询用顾客实际会说的话。默认同时查标准库 1 和自定义库 3，可用 `--repository qa` 或 `--repository custom` 指定知识库。`--scope` 可重复。支持 `scene_ids`、`--scene-id` 和 `--params` 传入的额外检索字段。只想看场景目录时用 `scene`，不传编号会读取选定范围的所有页。按编号回读可查看已有条件及同组知识。
- 同一批相同查询只请求一次，输出按原意图排列。`--page-size` 可调整每页数量，翻页直到取完。零命中与查询失败分开记录。`retrieve --capabilities` 可同时取知识库能力，批量传 `--intents` 时也会读取。能力查询出错会保留已查到的候选。
- 看标题、原问、场景说明和已有知识。排名靠前只表示检索相关，空场景也可能适用。不同问法实际进入不同场景时，可按诉求拆分。已有合适知识可复用，确需改写时指定那条知识的编号。没有合适场景时可用自定义场景。
- `products` 按当前店铺读取商品，平台编号 `c_id` 对应福客内部商品编号 `id`。按编号解析时先读全店分页，对缺失项按原编号补查，精确匹配。平台长编号建议在 Excel 中以文本录入，避免精度丢失。指定商品的来源行会把范围传给检索和方案，也可以选其中一部分。无法确定映射的项单独报告，不扩大到全部商品。
- `conditions` 的本地列表来自原工具中淘宝及天猫、抖店、拼多多、京东的已知选项。新平台或新的取值可直接给出后台阶段及子状态编号，也能复用实际条件编号。配置与付款、发货、签收有关的差异时，优先放入后台条件。

### 商品链接特殊消息

```text
fuke kb retrieve --shop-id 21 --special-event product_link --out 链接场景.json
fuke kb retrieve --shop-id 21 --special-event product_link --scene-id 737
```

接待程序收到纯商品链接时使用 `【收到顾客发送的商品链接】`。意图可写 `{"id":"link","special_event":"product_link"}`。未给编号时按当前场景定义查找，给了编号就定向读取并核对标题。环境里的标题不同可以加 `--event-title` 或在项目里填 `event_title`。方案中的问法保留完整占位符，使用已有专用场景。定义不唯一或不符时返回具体问题，不转去新建自定义场景。顾客发链接又用文字问某个问题时，可针对实际诉求另查普通场景。

## 从一条知识到批量方案

下例的 `方案.json` 也可直接用于 `save`。单项可省去外层 `items`，用 `scene_id`、`scope` 代替 `route` 里对应的字段，`knowledge` 也可只写正文字符串。

```json
{
  "items": [
    {
      "id": "sample",
      "title": "领取样品",
      "source_ids": ["row-3"],
      "source_evidence": ["请先说明需要哪款样品"],
      "utterances": ["能领样品吗", "我想先看看样品"],
      "route": {"action": "use_existing", "scope": 1, "scene_id": 31, "reason": "场景覆盖样品咨询"},
      "conditions": {"order_stages": ["售前"], "order_sub_states": [15], "product_ids": ["A1"]},
      "knowledge": {"kind": "qa", "content": "【能领样品吗】您想了解哪一款样品呢？", "human_handling": "none"}
    },
    {"id": "pending", "status": "needs_clarification", "reason": "本次没有提供其他样品规则"}
  ]
}
```

| 字段 | 用法 |
| --- | --- |
| `id`、`source_ids` | 按项目编号对应意图，按来源行找到业务原文。省略项目编号时按顺序编号 |
| `status`、`domain` | 默认处理 `ready`、`shop_init`。未填 `unfilled`、范围外 `excluded`、待确认 `needs_clarification` 等保留原因并跳过 |
| `candidate_reviews` | 记录各候选的 `scope`、`scene_id`、`semantic_match` 和 `reason`，供模型核对。可在 `route.existing_knowledge_reason` 说明已有知识如何处理 |
| `route` | `use_existing` 使用现有场景。加 `replace_content_id` 定向替换问答或推理。新场景用 `create_custom`，首问取 `route.question` 或第一条 `utterances` |
| `conditions` | `order_stages` 取售前、发货前、发货后、售后或编号。`order_sub_states` 可用名称或编号，如待发货对应 4。已有条件可直接给 `condition_id` |
| `product_ids` | 平台商品编号列表，优先用项目明确的子集，再沿用检索、来源中的商品范围。内部编号由当前店铺重新解析并与已有映射核对 |
| `knowledge` | `qa` 直接问答，`reasoning` 分支回复。可写 `content`，也可以分别写 `question` 和 `answer` |
| `fields` | `conditions.fields` 传后台条件原始字段，`knowledge.fields` 传内容字段，`route.fields` 传自定义场景创建字段。扩展字段的实际支持以当前服务为准 |

新增条件省略阶段时默认覆盖该平台已知的全部阶段。指定子状态时可推得所属阶段。没有任何商品范围时默认全部商品。普通新增条件采用全部客服、永久有效、发送模式 `[1,2,3]`。可从当前场景回读范围并复用，或用实际字段覆盖。按编号更新已有知识时会沿用所在条件，不用重新填写所有条件。仅指定内部商品编号时可用 `commodity_ids`，此时不会进行平台编号转换。

### 怎样写问答、推理与待办

问答的回答会整段发给顾客，适合简短、能直接说出口的话。分支、收集资料和多步指引用推理。后台把正文的第二组 `【…】` 当成新知识起点，按钮和页面名请改用普通引号。脚本保留正文、换行和缩进，生成后台的富文本与标签信息。写作提醒不会自动改写商家的政策。

```text
【顾客需要核实样品信息】{推理}
1.查看顾客在本次聊天中是否说清了样品名称。
- 若没有说明，回复：“您想了解哪款样品呢？”
- 若已说明：
  - 回复：“收到啦[sep]请稍等，我帮您核实一下{待办}”
```

- 推理用连续编号表示步骤，短横线展开互斥分支，子层级增加两个空格。依据聊天中顾客已经提供的资料或明确政策判断。顾客已提供的信息不用反复索取。主动索要订单号应有原始业务要求，核对订单本身不代表顾客需要再报订单号。
- 固定回复用成对引号。动态回复写清依据与要点。同一分支要连发多条时用字面量 `[sep]` 分隔，避免空消息。不同条件的回复各写在自己的分支里。
- 纯解释、追问、顾客自助通常无需待办。查实际库存、联系仓库或修改订单等对话外动作要按商家业务判断。资料未齐可先追问，确实要人处理时再加待办。等待话术用客服第一人称，核实前不承诺费用、退款或办理结果。核实后的政策可保留在 `source_evidence` 和 `human_reason`，这些内部说明不会作为回复发送。
- 简单问答需要立刻转人处理时写 `【问法】{待办}请稍等，我来核实一下。`。推理里的待办放到对应分支最后一条回复的引号内。`{待办}` 会转成默认计划 `{待办@默认}`。`human_handling` 可写 `none`、`required`、`conditional`。若给出 `todo_branches`，用完整分支行保留缩进和列表符号，方便检查。
- 工具可提示结构、外部操作、待办位置和过早承诺等常见问题。对实际政策、语义是否相符以及处理是否需要人工，结合本次资料判断。商品介绍、尺码表和智能体配置可分别交给相应模块处理。

### 商品链接绑定方案示例

测试环境中该场景编号为 `737`，标题是“【特殊消息】收到顾客发送商品链接”。其他环境可以先查实际编号，或在方案中省略 `scene_id`。以下 `链接方案.json` 把售前问答限定到一个平台商品编号，保存时将核对该编号对应的店内商品，不会修改商品本身。

```json
{
  "id": "link",
  "special_event": "product_link",
  "scope": 1,
  "scene_id": 737,
  "product_ids": ["A1"],
  "conditions": {"order_stages": ["售前"]},
  "knowledge": "【收到顾客发送的商品链接】您好，想了解这款商品的哪个方面呢？"
}
```

```sh
fuke kb save --shop-id 21 --plan 链接方案.json --dry-run
fuke kb save --shop-id 21 --plan 链接方案.json
fuke kb verify --shop-id 21 --plan 链接方案.json
```

第二条命令会实际保存。回读时 `binding_check` 核对商品，`routing_check` 核对特殊消息场景和占位符。单条链接事件显示 `routing_checks=1`、`recall_checks=0` 是正常结果。实际接待效果需要另用纯商品链接测试。

## 合并、保存与回读

```text
fuke kb preview --plan 方案.json --intake 来源.json --retrieval 检索.json --markdown 预览.md --out 预览.json
fuke kb merge --plan 方案.json --scene 场景.json --out 合并.json
fuke kb check --plan 方案.json --platform 拼多多
fuke kb create --shop-id 21 --question "我想先看看样品"
fuke kb save --shop-id 21 --plan 方案.json --journal 执行.json --out 结果.json
fuke kb verify --journal 执行.json
fuke kb verify --shop-id 21 --plan 方案.json
fuke kb verify --shop-id 21 --scene-id 31 --condition-id 51 --content-id 61
fuke kb recall --shop-id 21 --scope 1 --scene-id 31 --query "能领样品吗"
```

`preview --input 原文.xlsx` 保留原型的规则整理用法。预览方案时用 `--plan`，可直接 `--out 预览.md`。已有场景快照时，`batches` 展示拟提交的完整分组和新增、替换、复用或去重决定。缺少快照、平台或商品映射时会提示哪些值待在线确定。旧版编辑器同条件合计 2000 字的经验用于提示，不截断内容。预览 JSON 可传给 `save --plan`。标有 `demo_only: true` 的方案只用于本地演示。

`save` 直接执行，`save --dry-run` 只做本地检查。旧版 `fuke init apply` 不加 `--apply` 仍只检查。旧计划中的 `source_sha256`、`retrieval_sha256` 可以继续用于核对文件版本。检索摘要按键排序的紧凑 UTF-8 JSON 计算。来源依据和候选评审存在差异时会给提示。保存时回读实际场景，发现所带场景快照过期会报告该项，便于用最新内容重新合并。

- 单独 `create` 只创建场景。方案中 `create_custom` 会取得编号再配置知识，同一批相同首问合并。若创建成功但后续失败，执行记录中保留场景编号。
- 不同场景可并行，`--concurrency` 可调整请求并发数。同一场景依次处理不同条件。新条件可一次新增多条。已有条件按内容编号逐条替换，再一次追加多条新知识，保留同条件下的其他知识。预览中的 `body` 是预计合并结果，`requests` 展示实际要发送的变更。优先读新版知识字段，兼容旧字段。系统把全客服条件的类型从 1 改为 0，或把不限时效编号从空值改为 0 时仍视为等价。
- 已有相同启用知识复用。替换只针对所指的问答或推理，保留未选知识及其编号和启用状态，包括智能体。编辑知识不会通过省略条目删除旧内容，也不能代替启停接口。
- 保存后重新读取正文、类型、启用状态、条件、绑定商品、默认待办元数据和原知识。响应不明时通过回读核实。后台有延迟时默认再等 0.25、0.75、1.5 秒分别读取，可用 `--read-delays 0.5,2` 调整。不会自动重发写请求。
- `--journal` 可选。续跑同一方案时带上同一执行记录，已确认的项直接沿用，未确认的项先只读核对。独立 `verify` 不覆盖执行记录。需要调整方案时可另存新记录。多名操作者同时编辑同一条件时，后台没有提供原子锁，仍需对照回读结果。
- `verified` 表示回读符合，`already_exists` 表示复用。普通项目有问法时逐条重新检索，`saved_but_not_recalled` 表示已保存但有问法未命中，`recall_uncertain` 表示召回检索失败。`uncertain` 表示还不能从回读确认，`failed` 给出已知失败原因。查 `items` 下各项目的 `scene_id`、`condition_id`、`content_id` 和 `binding_check` 可继续定位。
- `recall` 按问法检索后再比较场景编号，不会把目标编号作为搜索过滤条件。特殊消息单列 `routing_check`，只核对专用场景和占位符。回读和召回都不能证明真实聊天最终选用了该知识，也不能证明人工任务已办完。
