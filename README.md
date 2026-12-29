# 福客 CLI 1.0.0

让客户和内部员工用现有的 Agent 或终端快速配置福客店铺。覆盖商品与 SKU、问答库和自定义库、智能体与表格知识、跟单话术和店铺批量设置。已有店铺可以直接从要改的知识开始。

客户从福客中心登录，员工从管理后台进入。可以更换环境、域名和接口版本。导出后的制表、查找、知识检查和写作可离线完成。

## 安装与更新

福客 CLI 统一通过 [npm](https://www.npmjs.com/package/fuke-cli) 分发。Windows 和 macOS 用下面这条命令安装或更新到最新版，无需 GitHub 或 npm 账号。运行环境需要 Node.js 18 及以上版本（含 npm）和 Python 3.10 及以上版本。

```sh
npm install -g fuke-cli --allow-scripts=fuke-cli
```

也可以直接把这句话发给能操作本机终端的 Agent。

> 请用 `npm install -g fuke-cli --allow-scripts=fuke-cli` 安装或更新福客 CLI，检查 `fuke --version` 和 `fuke --help`，确认你能读取配套的 fuke 技能。如果缺少 Node.js、npm 或 Python，请告诉我缺什么。

`-g` 让你在任意目录都能运行 `fuke`。`--allow-scripts=fuke-cli` 允许福客在本次安装时检查 Python 并同步技能。

## 检查安装

```sh
fuke --version
fuke --help
```

1.0.0 版会显示 `fuke 1.0.0`。如果安装脚本被跳过，运行 `fuke setup` 可补装技能并查看存放位置。部分 Agent 需要新开会话才能看到技能。

第一次试用可以让 Agent “用福客 CLI 生成一份空白的店铺知识配置表”。也可以自己执行下面的命令，无需登录福客。

```sh
fuke kb template -o 福客店铺配置.xlsx
```

## 常用操作

| 目标 | 命令示例 |
| --- | --- |
| 查看、切换本机登录 | `fuke auth list`、`fuke auth use --profile 我的店` |
| 客户登录、查店 | `fuke auth login --type center --profile 我的店`、`fuke shop list --profile 我的店` |
| 员工登录、查客户 | `fuke auth login --type admin --profile 员工号 --env beta`、`fuke customer list --profile 员工号` |
| 员工代查店铺 | `fuke shop list --profile 员工号 --customer 客户负责人` |
| 导出指定店铺 | `fuke knowledge export --profile 我的店 --shop 店铺甲 --platform 拼多多` |
| 查自定义库现有问答 | `fuke kb list --shop-id 101 --repository custom --query 发货` |
| 查同一条件下的重复内容和多个不同答案 | `fuke kb review --shop-id 101` |
| 用真实问法检查是否命中场景 | `fuke kb recall --shop-id 101 --repository qa --scene-id 31 --query "什么时候发货"` |
| 查看商品规格开关 | `fuke goods switch --shop-id 101` |
| 用机器人测试窗验证回复 | `fuke agent ask --shop-id 101 --question "什么时候发货"` |
| 多店只取快照 | `fuke knowledge snapshot --shop-id 101 --shop-id 102` |
| 离线只做自定义 Agent 页 | `fuke knowledge rebuild --snapshot 快照.json --repository custom --knowledge agent` |
| 只看 Excel 里的数据 | `fuke knowledge lookup --workbook 待查.xlsx` |
| 反查并生成清单 | `fuke knowledge preview --workbook 待查.xlsx --snapshot 已下载的快照.json` |

可按需求独立调用。指定命令后加 `--help` 查看用法。需要电脑代办时可以直接描述业务目标，例如“查示例店的问答和自定义知识，把纸品专区的发货时间从三天改为两天，其他商品不变。用顾客常问的两种说法测一下”。

## 配套手册

技能目录中的 `SKILL.md` 按任务列出命令和业务手册。默认目录为用户主目录下的 `.agents/skills/fuke`。设置过 `CODEX_HOME` 或 `FUKE_SKILLS_DIR` 的用户可运行 `fuke setup` 查看实际位置。

- `docs/install.md` 介绍更新、卸载、自定义技能目录和 Windows 终端用法。
- `docs/duplicates.md` 介绍如何整理问答，再由 Agent 复核重复内容和冲突答案。
- `docs/ops.md` 介绍如何按商品查知识和绑定问答，批量调整自动发送模式并核实结果。
- `docs/bot.md` 说明如何验证回复和查询日志。按需调用日志查询时，默认会向福客日志代理发送当前客户的登录令牌、店铺编号及查询条件。

可查询已有平台和 ERP 授权状态，不开店也不发起或刷新授权。`fuke init` 保留为旧命令的兼容入口，日常使用 `fuke kb`。清空商品处理的是福客内的商品知识，整店启停调整的是店铺服务状态。
