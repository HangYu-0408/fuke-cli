# 问答和自定义知识库的日常维护与调优

`fuke kb` 用于单条和批量编辑。导出、离线制表和按 Excel 删除见 [知识处理](知识处理.md)。示例编号是虚构的，请替换为实际店铺、场景、条件和条目编号。

## 从已有知识开始

有店铺和问法就能开始，无需新建初始化表。普通问答库选 `--repository qa`，自定义知识库选 `--repository custom`。未指定时，检索和清点默认覆盖两个库。编写新规则、按商品或订单条件合并已有内容见[条件配置与保存](intake.md)。

| 想解决的问题 | 可用操作 |
| --- | --- |
| 顾客具体怎么问 | `chat records` 或 `chat search` 读取福客原话和上下文 |
| 同一个问题为什么有两个答案 | `kb review` 给出场景、条件、知识编号和具体内容。核对适用商品、有效期和商家原意后再调整 |
| 知识写对了，换个问法就找不到 | `kb retrieve` 看候选，`kb keywords` 调整自定义问法，再用 `kb recall` 核对多种说法 |
| 答案过期或适用商品变更 | `kb edit` 定向更新正文，`kb toggle` 启停。新条件可用 `kb add --condition`，复杂调整可用 `kb merge` 和 `kb save` |
| 修改后机器人怎么回答 | `kb verify` 回读、`agent ask` 测试实际回复。按返回的请求编号查询[阿里云日志](bot.md) |

```sh
fuke kb review --shop-id 101 --repository custom
fuke kb review --snapshot docs/examples/snapshot.json
fuke kb edit --shop-id 101 --repository qa --content-id 111 --find 牛皮纸 --replace-with 纸板 --preview
fuke kb keywords --shop-id 101 --scene-id 2 --question "能印字吗" --title "定制+印字;刻字" --preview
fuke kb verify --shop-id 101 --repository custom --scene-id 2 --content-id 211
fuke kb recall --shop-id 101 --repository custom --scene-id 2 --query "能印字吗" --query "能刻字吗"
fuke agent ask --shop-id 101 --question "能印字吗" --scene-id 2 --content-id 211
```

`review` 只读检查启用中的内容，分店、分库、分场景、分条件核对。结果中的 `empty_text` 表示待核对的空正文，`duplicate` 表示重复内容，`multiple_answers` 表示同一【问法】下有不同正文。不同答案可能是有效的多种表达。筛选命中一个条目时会列出同条件下相关条目供比较。检查不会更改店铺，语义相近但措辞不同的问法由 Agent 判断。

要比较同一类目下的不同场景，用 [kb duplicates](duplicates.md) 整理问法、条件和答案，判定后生成重复和冲突清单。批量设置自动发送模式、按商品反查知识见[问答触发与商品反查](ops.md)。

`keywords` 和 `scene-delete` 操作自定义场景，省略库名即可。显式指定标准问答库时会说明适用范围，不会切换到同编号的自定义场景。

查已导出的文件用 `fuke kb find 发货 话术.xlsx --field 话术`。例如“明天发货”显示为“明天【发货】”。只标记输出，不会更改原表或线上话术。

## 选条目与查看计划

支持客户和员工身份。员工可传 `--profile 员工 --customer-id 主账号编号`，或用 `--customer 负责人`。在线读取时可改用 `--shop 店名 --platform 平台`。每给一次 `--shop-id` 增加一个来源店。

```sh
fuke kb list --shop-id 101 --repository qa --query 封面
fuke kb list --snapshot docs/examples/snapshot.json --knowledge agent
fuke kb toggle --snapshot docs/examples/snapshot.json --content-id 111 --enabled off --out 计划.json
fuke kb edit --shop-id 101 --find 牛皮纸 --replace-with 纸板 --preview
fuke kb clean --shop-id 101 --repository custom --disable-duplicates --preview
```

- 可用 `--repository qa|custom|all`、`--scene-id`、`--condition-id`、可重复的 `--content-id`、`--knowledge agent|normal|all`、`--current-enabled` 和 `--query` 缩小范围。不加筛选会匹配所选店铺的全部知识。
- 传 `--snapshot` 时只读本地资料。在线命令加 `--preview` 只生成计划，不向平台提交变更。保存的 JSON 中 `operations` 可用于后续执行。
- `edit` 可以整段替换，也可以按字面替换可见文字。涉及标签、跨标签内容或需要自定义富文本时，用 `--payload` 提供一致的 `content` 和 `web_content`。开关调用平台的单条开关接口。未选中的知识不会随正文更新一并提交。
- `clean` 统一换行、清理行尾空白、保留段落和缩进。加 `--disable-duplicates` 会停用同条件内后续重复项，不自动删除。语义近似、逻辑冲突和改写由使用者的 Agent 结合业务判断。

## 写入与回读

下列示例会执行对应操作。可随时加 `--preview` 检查。通过 `--condition` 给出订单、商品、客服、时效等条件，或通过 `--condition-id` 追加到指定条件。

```sh
fuke kb add --shop-id 101 --scene-id 1 --condition-id 11 --content "【如何包装】用纸盒包装。"
fuke kb add --shop-id 101 --repository custom --question "可以印字吗" --content "【印字】支持印字。"
fuke kb keywords --shop-id 101 --scene-id 2 --title "尺寸+定制;刻字"
fuke kb bind-agent --shop-id 101 --content-id 211 --agent-id 示例编号 --agent-name 定制助手
fuke kb toggle --shop-id 101 --content-id 112 --enabled on
fuke kb apply --profile 店主 --input 计划.json
```

`add` 新建自定义场景或 `keywords` 修改关键词时，`--title` 中的 `+` 表示词语同时出现，`;` 表示任意一组匹配即可。示例会匹配同时含有“尺寸”和“定制”的内容，或者含有“刻字”的内容。匹配表达式会自动生成，也可以通过 `--reg-ex` 单独指定。

`bind-agent` 默认保留原来开头的【问法】，用智能体标签替换答复。也可给 `--content "【新的问法】"`。新增知识时可直接写 `--agent-id` 和 `--agent-name`。在服务默认启用新条目的情况下，`add --enabled off` 会在确认新条目编号后另发停用请求，两个请求之间可能短暂启用。

`fuke kb scene-delete --shop-id 101 --scene-id 2 --preview` 可查看将删除的自定义场景及条件数。去掉 `--preview` 会删除整个自定义场景，包括场景下的所有知识。按 Excel 指定条目删除则使用 `fuke knowledge delete`。

## 跨店同步

```sh
fuke kb sync --shop-id 101 --target-shop-id 202 --target-shop-id 303 --content-id 111 --preview
fuke kb sync --shop-id 101 --target-shop-id 202 --content-id 111 --service-preview
fuke kb sync --shop-id 101 --target-shop-id 202 --content-id 111 --confirm-missing-condition --replace
fuke kb sync --shop-id 101 --target-shop-id 202 --content-id 111 --strategy append --target-condition '{"relation_ids":[49]}' --preview
```

默认 `native` 调用平台单条内容同步。普通预览不会提交，`--service-preview` 会发送服务端试算请求。返回 `service_status: skipped` 时，可从 `message` 查看原因。目标店缺少相同条件时，`--confirm-missing-condition` 允许补建条件。第三条示例会实际同步，其中 `--replace` 向平台请求覆盖已有匹配项。有效期可用 `--sync-timeliness` 指定，支持情况以实际服务为准。

`--strategy append` 按目标店的已有条件查重后追加。相同内容会跳过，内容不同则保留原答案并添加新答案。要更新旧答案，可用目标店的条目编号执行 `kb edit`，或使用平台同步的 `--replace`。自定义场景按问法查找，问答场景默认沿用标准场景编号。可传 `--target-scene-id` 指定目标场景。商品、客服、时效等店铺内编号需要在 `--target-condition` 中给出相应映射。遇到智能体知识时传目标店的 `--agent-id` 和 `--agent-name`。其他引用如专用待办、图片和模板需核对是否能在目标店复用。

例如同一款水杯在甲店和乙店分别是商品 101 和 49。复制这款水杯专用的问答时，可以先用 `goods list` 取得乙店目录，再用 `goods match --catalog 目录.json --query 型号` 查找同款，确认后用上面的 `--target-condition` 传入 49。整店通用问答没有这一步。若乙店是两只装，还要核对答案是否适用。各平台订单阶段也可能不同，追加时可按目标店设置。

## 批量输入和结果

`apply --input 文件.json` 支持单个对象、数组或预览文件。也可用 `--input -` 从标准输入读取。各行按顺序执行，失败不会丢失其他结果。

```json
[
  {"action":"toggle","shop_id":101,"content_id":[111,112],"enabled":false},
  {"action":"add","shop_id":202,"repository":"custom","question":"可以定制吗","content":"【定制】可以。"}
]
```

`matched` 表示命中，`planned` 表示未提交，`service_preview` 表示服务试算，`unchanged` 表示无变化，`verified` 表示回读确认，`unverified` 表示尚无法确认。保存响应中断后先查真实结果，不自动重复提交。若知识列表显示失效 Agent 标签，程序会另查条件详情，在 `warning` 和 `agent_detail_verified` 中说明。绑定信息可回读仅表示配置存在，实际回复效果需要在对话中复测。

## 跨店核对

同步后可在目标店回读问法、正文、适用条件和启用状态。同款商品在不同店铺可能使用不同编号。跨平台同步时，商品、智能体和发货时效等信息以目标店的实际配置为准。
