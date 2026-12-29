---
name: fuke
description: 用福客 CLI 为客户和员工配置已有店铺。适用于问答库和自定义库维护、知识查重与答案冲突复核、商品与 SKU、智能体和表格知识、智能跟单、客服分组、跨店同步及商家 API 对接，也可查福客对话、复测回复和追踪阿里云日志。
---

# 福客店铺配置

从已有问法、编号、表格、快照或上次结果直接开始。Agent 负责业务判断和写作，按需调用 `fuke`。读表、写作和离线分析无需登录或选店。

命令简写前加 `fuke`，示例编号换成实际值。用 `fuke <业务> <动作> --help` 查参数，`--json` 取结构化结果。找不到命令或需更新时见[安装与更新](../../docs/install.md)。

## 按目标选工具

| 用户想做什么 | 可用命令与资料 |
| --- | --- |
| 查买家原话、写问答、推理话术或智能体提示词 | [chat 查对话](../../docs/chat.md)、[author 起草和检查](../../docs/author.md)、[写作与配置参考](references/写作与配置索引.md) |
| 整理商家规则、配置问法、商品链接事件和生效条件 | [kb 制表与预填、goods 整理图文](../../docs/goods-init.md)、[kb retrieve 查场景、kb save 保存方案](../../docs/intake.md) |
| 新增、查改、启停、清洗知识或绑定智能体 | [kb 日常维护](../../docs/kb.md)。用 `kb list` 查条目，`kb edit --content-id 编号` 改单条 |
| 多店导出、离线制表、Excel 反查和按表删除 | [knowledge 导出与反查](../../docs/知识处理.md)。用 `knowledge rebuild` 从快照制表，`kb find` 离线查词并高亮 |
| 匹配商品、维护图文、SKU 卡片、批量开关、分类、模板或清空福客商品知识 | [goods 商品维护](../../docs/product.md)、[catalog 下载、热度、详情和尺码表](../../docs/catalog.md) |
| 创建、发布或恢复智能体，绑定场景，维护表格知识 | [agent 智能体与表格](../../docs/bot.md)、[本地表格起草和比对](../../docs/agent-open.md) |
| 对接商家 API、引用方法、测试和查调用日志 | [open 开放平台](../../docs/agent-open.md)、[对接要点](references/开放平台.md) |
| 导出、按轮修改或上传智能跟单话术 | [follow 智能跟单](../../docs/follow.md) |
| 查负责人名下店铺、平台与 ERP 授权状态，批量启停店铺、管理客服分组和行业包 | [directory 店铺与授权清单](../../docs/directory.md)、[ops 店铺配置](../../docs/ops.md) |
| 跨店同步、批量导入和查进度 | [kb sync 复制指定知识](../../docs/kb.md)、[ops sync 同步模板模块、import-submit 导入、import-status 查进度](../../docs/ops.md) |

- 标准问答库用 `--repository qa`，自定义库用 `--repository custom`。`kb keywords` 和 `kb scene-delete` 仅适用于自定义库，指定 `qa` 会报错。删除场景会一并删除其中所有知识。
- 按商品查关联知识用 `fuke ops product-knowledge --commodity-id 福客商品编号`。福客编号取自 `goods list` 的 `id`，也可按平台编号用 `goods read --shop-id 101 --c-id 平台商品编号` 查询。加 `--shop-id 101 --repository all` 同时查商品页和两库直接关联的问答。
- 用 `ops qa-triggers --shop-id 101 --condition-id 31 --condition-id 32` 看当前自动发送模式，加 `--auto-send-types 1,2` 可改成人机协同和智能转接，影响选中条件下的所有答案。可选 `--preview` 预览。旧版触发数组可用 `--input` 提交，回执和核实方式见 [ops](../../docs/ops.md)。

## 查重与答案冲突

`kb review` 快查同一条件下的空白、重复正文和同问多答。语义查重和冲突复核用 `kb duplicates`。

- 取候选用 `fuke kb duplicates --shop-id 101 --out 候选.json`。可用 `--repository` 选 `qa`、`custom` 或 `all`，用 `--category-id 12` 限定分类。离线时用 `--snapshot 快照.json` 替换 `--shop-id 101`。
- 已有候选时，Agent 比较 `groups[].items` 的问法、答案、适用条件和订单阶段。意图相同且适用范围重叠时，答复同义或仅详略不同可判重复，结论矛盾则判答案冲突。例如“支持定制”和“不支持定制”在相同条件下冲突，分别限于不同款式则可并存。
- 按[判定文件格式](../../docs/duplicates.md)保留对应编号。使用候选序号时加 `--candidates 候选.json`。判定文件已含原文和条件时可直接用 `fuke kb duplicates --items-file 判定.json --out 复核.xlsx`，重复和答案冲突分两页列出，不改动店铺。

## 访问后台时

- `auth list` 查看已有身份，`--profile` 选用。客户用 `auth login --type center` 登录福客中心，`shop list` 查店。员工用 `auth login --type admin` 进入管理后台，可直接处理后台业务。
- 员工代客时用 `--customer 负责人` 或 `--customer-id 主账号编号`（`user_id`）。只知道店名可用 `customer list --shop 店名` 反查。同名店按平台和店铺编号区分。
- `--env`、`--base-url`、`--api-version` 可临时切换[身份对应的环境](../../docs/身份和环境.md)。返回 `needs_input` 时用原身份和环境的 `auth continue` 接续验证。

## 核对效果

- `kb verify` 回读问法、正文和条件，`kb recall` 看顾客问法命中哪个场景，`agent ask` 测试实际回复。
- 用 `agent inspect-agent-scene-binding` 核对绑定编号。智能体同名时，用 `agent list-agents` 查店内智能体编号。`agent ask --agent-id 编号` 的 `agent_hit` 表示是否命中该智能体，指定编号不会强制调用它。
- 多轮追问用 `agent run-current-regression`。阿里云日志可按请求号用 `agent query-sls-trace` 追踪，或按原话用 `agent search-sls-logs` 搜索。见 [agent 复测与日志](../../docs/bot.md)。

按已有证据区分提交、保存、命中、生成回复和实际送达。写入结果不明时可按编号回读。部分失败时保留可用结果，说明已完成、跳过和待核实的项、原因及文件位置。
