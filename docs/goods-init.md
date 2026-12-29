# 知识库配置与商品知识

`fuke kb --help` 和 `fuke goods --help` 可查看命令。离线处理无需登录。加 `--json` 可获得完整结果，同时指定 `--out` 时结果写入文件，屏幕只显示摘要和文件位置。JSON 文件用 UTF-8 编码，输入路径也可写成 `-` 从标准输入读取。输出路径已有同名文件时会覆盖。

## 知识库配置

```text
fuke kb template --out 知识库配置表.xlsx
fuke kb prefill --input 规则.json --out 预填.xlsx
fuke kb template --rows 规则.json --out 本次规则.xlsx
fuke kb read --input 预填.xlsx --out 原文.json
fuke kb organize --input 预填.xlsx --markdown 整理稿.md --out 规则整理.json
```

`template` 生成含“商品产地”的 41 题空表。`prefill` 把已有规则填入这份表，可用题号（从 1 开始）或问题原文定位。新增和重复填写的问题排在末尾。只需要商家本次给出的几条规则时用 `template --rows`。

`规则.json` 可以这样写。内容仅为示例。

```json
[
  {"配置问题": "商品发货时间？", "业务逻辑": "48 小时内", "特殊备注": "预售款另计"},
  {"题号": 22, "业务逻辑": "江苏"}
]
```

`read` 保留来源、工作表、单元格位置和每题的填写状态。多个工作表含有配置列时，可用 `--sheet 表名` 选取。公式读取的是 Excel 上次保存的计算结果，缺少结果的单元格会标为待核对。

`organize` 可直接读表，也能读规则 JSON 或 `read` 的结果。相同问题、答案和备注合并显示并保留全部行号。同题不同填写用 `different_answers` 标出，空白和异常另列。整理稿供核对原始规则，客服话术及适用条件由使用者或其助手拟定。

## 商品图文

```text
fuke goods prepare --input 商品.json --html 图文预览.html --out 整理后.json
```

例如将下列文件和“杯盖.png”放在同一目录。图片路径相对于输入文件，视频网址仅作格式示例。

```json
{
  "operations": [{
    "op": "update", "c_id": "00123", "format": "product",
    "information": {
      "规格参数": {"容量": "500 mL"},
      "使用方法": {"杯盖拆装图": "{{image:杯盖}}", "清洗演示": "{{video:清洗}}"}
    },
    "images": [{"marker": "{{image:杯盖}}", "path": "杯盖.png"}],
    "videos": [{"marker": "{{video:清洗}}", "url": "https://video5.pddpic.com/example/clean.mp4"}]
  }]
}
```

- `information` 可直接给正文，也可给字段和取值。`format: product` 按分类、字段排版，保留多行说明。展示正文 `web_information` 自动生成，也可以单独给出。
- `prepare`（也叫 `prepare-images`）按内容识别重复本地图，网页预览引用本机文件。普通图片 `url` 或本地 `path` 保留位置并计入 `pending_images`。已有上传地址可填 `file_url`，也可用 `--image-manifest 图片清单.json` 按文件摘要复用旧版已核验的地址。不会下载或上传。
- 视频按原链接嵌入，保留视频后的文字。已有福客资料验证的是拼多多的 `video5.pddpic.com` HTTPS MP4 链接。可加 `--platform` 辅助检查，其他来源会提示兼容性未知。网页预览以链接展示远程素材，不检查播放效果。

## 商品匹配与计划

```text
fuke goods match --catalog 目录.json --query ZX-123U1
fuke goods match --catalog 目录.json --input 条件.json --out 匹配.json
fuke goods plan --catalog 目录.json --input 整理后.json --out 变更预览.json
```

目录可用 `list` 的结果或本地商品数组，例如 `[{"id":7,"c_id":"00123","name":"随行杯ZX-123U1","info":"原正文","web_info":"原展示正文"}]`。后台记录编号为 `id`，平台商品编号为 `c_id`，也识别 `spu_id`、`SPU ID`。长编号和带前导零的编号用文本保存。

默认按名称中的完整型号匹配，区分 ZX-123U1 与 ZX-123U1PRO，可用 `--field merchant_code --mode exact` 改为编码全等匹配。`条件.json` 支持组合条件，例如下方两个条件同时满足。

```json
{"items":[{"key":"白杯","where":[{"field":"name","value":"ZX-123U1"},{"field":"name","op":"contains","value":"白"}]}]}
```

多条候选、缺少字段或目录不全时可查看候选和缺失项。唯一匹配时可取 `target` 中的编号，含详情的结果还可将 `snapshot_hash` 用作操作的 `expected_hash`，检查整理期间原商品是否变化。

`plan` 接受原始商品文件或整理结果，支持 `create`、`update`、`upsert`、`read` 和 `delete`。有目录时展示原内容、拟变更内容及差异，保留未改动的别名、主图和规格等字段。重复操作会合并，冲突项单列。没有目录、缺少旧字段或图片还待上传时会标为草稿。计划仅供预览，不能直接当作接口请求。

## 在线只读查询

```text
fuke goods list --shop 店铺名 --platform 拼多多 --details --out 目录.json
fuke goods plan --online --shop-id 123 --input 商品.json --out 预览.json
fuke kb retrieve --shop-id 123 --query "今天下单多久能发货？" --out 候选.json
```

这些命令复用主程序的身份和环境设置，支持 `--profile`、`--env`、`--api-version`。员工代查可加 `--customer` 或 `--customer-id`。商品在线计划只取相关商品详情，链接由服务解析。初始化检索也可用 `--scene-id` 指定场景，或用 `--intents` 读取含 `items`、`utterances` 的批量问法，可带 `source_ids` 追溯原表。

本页列出的示例以读取和预览为主。实际保存、绑定与回读详见[商品维护](product.md)和[初始化](intake.md)。
