# 福客历史对话

`fuke chat` 直接查询福客已有的接待记录和聊天原文，用于整理顾客问法、编写知识、核对配置后的实际回复。在线复用福客中心或管理后台登录。提供本地 JSON 时无需登录，也不会补发在线请求。

## 按需要查

| 要看什么 | 命令 | 结果 |
| --- | --- | --- |
| 一段时间内的买家问题和系统回复 | `records` | `records[]`，其中 `request_id` 对应一次请求 |
| 某次请求的详细内容 | `detail --request-id 请求号` | `detail`，包含福客当前可提供的请求、回复等字段 |
| 哪些会话可以查 | `sessions` | `sessions[]` 仅列索引，`c_code` 或 `session_id` 是会话号 |
| 一段或多段对话原文 | `messages --session-id 会话号` | `sessions[].messages[]`，保留时间、方向和原始内容 |
| 某个词出现在什么语境 | `search -q 关键词` | 保留命中会话在所查日期内的上下文 |

一次会话可以包含多次请求。`detail` 查看其中一次请求的处理详情。要核对顾客与客服实际说了什么，用 `messages` 查该会话原文。系统生成了回复，不足以说明这条回复已发给买家。

## 用法示例

店铺名、日期、请求号、会话号均为示例。客户使用已有身份，员工代查另给 `--customer-id` 或 `--customer 负责人姓名`。

```sh
fuke chat records --shop 示例纸品店 --date 2026-01-02 -o 接待.json
fuke author collect --input 接待.json -o 素材.json
fuke chat detail --shop 示例纸品店 --request-id R1
fuke chat sessions --profile 员工 --customer-id 88 --shop-id 7 --date 2026-01-02 --page 1
fuke chat messages --shop-id 7 --date 2026-01-02 --session-id C1 -o 对话.json
fuke chat search -i 对话.json -q 发货 -q 物流
fuke chat search --shop-id 7 --start 2026-01-01 --end 2026-01-03 -q 印字
```

- 按北京时间查整天，开始日、结束日均包含在内。在线省略日期默认昨天，单给开始或结束日期只查当天。`detail` 按请求号查，无需日期。
- 指定 `--session-id` 或 `--c-code` 直接查原文，可重复。省略时 `messages` 和 `search` 会逐个读取所选日期内的会话。搜索词可重复，任一词命中均保留整段。`records -q` 使用福客记录列表自身的关键词筛选。
- `--page` 只取记录或会话索引的指定页。默认自动翻页，`--page-size` 默认 50，`--message-page-size` 单独调整原文的分页大小。一个会话的消息跨页时会继续读取。
- 可用 `--profile`、`--role`、`--env`、`--base-url`、`--api-version` 选择身份与环境。`--params` 为记录、详情或会话列表接口补充 JSON 参数，例如 `'{"score_min":60}'`。消息接口可用 `--message-params`。
- `-o 文件.json` 保存完整结果，终端给出摘要。用 `-i 文件.json` 或 `-i -` 在本地查询，默认不限日期。本地 `detail` 只能展示文件中已有的字段。只有会话索引的文件不含消息原文。
- `status` 为 `partial` 时，查看 `issues` 和 `messages_complete` 判断哪些内容没有读全。接口没有返回完整消息时，不能据此判断某句话从未出现。
