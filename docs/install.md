# 安装与更新

Windows 和 macOS 统一从 [npm 上的 fuke-cli](https://www.npmjs.com/package/fuke-cli) 安装和更新，无需手动下载文件，也无需 Git、GitHub 权限或 npm 账号。运行环境需要 Node.js 18 及以上版本（含 npm）和 Python 3.10 及以上版本。用户可以自备环境，也可以让 Agent 协助检查和安装。

## 安装或更新到最新版

```sh
npm install -g fuke-cli --allow-scripts=fuke-cli
```

安装脚本会查找可用的 Python、验证 CLI 版本并同步配套技能。npm 12 默认会跳过未经允许的安装脚本，命令中的 `--allow-scripts=fuke-cli` 只对这次安装生效。更新会保留个人的福客账号和环境配置。

也可以把下面这句话发给能操作本机终端的 Agent。

> 请用 `npm install -g fuke-cli --allow-scripts=fuke-cli` 安装或更新福客 CLI，检查 `fuke --version` 和 `fuke --help`，确认你能读取配套的 fuke 技能。如果缺少 Node.js、npm 或 Python，请告诉我缺什么。

能运行命令并读取输出的 Agent 就能使用 CLI。只能在远端运行的 Agent 需要在它能访问的环境中安装。

## 检查与调整

- `fuke --version` 显示已安装版本。`fuke --help` 列出命令，`fuke kb --help` 可查看知识库操作。以上检查无需登录福客。
- 默认技能目录是用户主目录下的 `.agents/skills/fuke`。设置了 `CODEX_HOME` 时使用其下的 `skills/fuke`。设置了 `FUKE_SKILLS_DIR` 时优先使用其下的 `fuke`。
- 如果安装脚本被跳过，或需要换到其他 Agent 的技能目录，可按需设置 `FUKE_SKILLS_DIR`，再执行 `fuke setup`。它会同步技能并打印位置。部分 Agent 需新开会话才会发现新技能。
- 有多套 Python 时可用 `FUKE_PYTHON` 指定解释器路径。Windows PowerShell 若提示脚本被阻止，使用 `npm.cmd` 和 `fuke.cmd` 代替 `npm` 和 `fuke` 即可。
- 如需安装指定版本，在包名后加上版本号。例如安装 1.0.0 可运行 `npm install -g fuke-cli@1.0.0 --allow-scripts=fuke-cli`。
- 运行 `npm uninstall -g fuke-cli` 卸载命令。单独复制的技能和个人配置会保留，默认配置目录为用户主目录下的 `.fuke`。

## 业务手册

| 目标 | 入口 |
| --- | --- |
| 环境、身份、验证码、客户与选店 | [env、auth、customer、shop](身份和环境.md) |
| 整店启停、负责人店铺、授权状态、行业包、分组与模板同步 | [directory](directory.md) · [ops](ops.md) |
| 问答与自定义知识库、条件、维护与验证 | [kb 按业务规则配置](intake.md) |
| 商品、规格开关、图文、模板、分类、全店清空、尺码表 | [goods](product.md) · [catalog](catalog.md) |
| 九组合导出、重做表格、按清单删除、编辑、同步 | [knowledge](知识处理.md) · [kb](kb.md) |
| 智能体、表格、对话复测、阿里云日志和开放平台 API | [agent](bot.md) · [open](agent-open.md) |
| 问答候选、提示词、推理流程 | [author](author.md) |
| 智能跟单、关键词检索与高亮 | [follow、kb find](follow.md) |
| 检索福客对话与原话，核对回复 | [chat](chat.md) |
