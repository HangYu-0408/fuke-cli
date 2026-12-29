# 跨场景查重和答案冲突

“套装能拆开卖吗”和“可以单买一件吗”可能写在不同场景里。用 `fuke kb duplicates` 把同一大类里的知识放在一起，交给用户或 Agent 看这些问题是否问的是同一件事。也可以直接把已经判断好的内容整理成 Excel。这个命令只查询和制表，不修改线上知识。

## 查找候选

```sh
fuke kb duplicates --shop-id 101 --out 候选.json
fuke kb duplicates --shop-id 101 --repository qa --category-id 10 --include-disabled
fuke kb duplicates --snapshot docs/examples/snapshot.json --out 候选.json
fuke kb duplicates --candidates 候选.json --out 待判定.xlsx
```

示例相互独立。最后两条可以离线执行。使用 `--out` 时控制台显示摘要和文件路径，省略时直接显示 JSON。

- 可重复指定 `--shop-id`，也可用 `--shop` 和 `--platform` 选店。客户及员工的登录和选店见[身份和环境](身份和环境.md)。
- 默认检查问答和自定义库内启用的条目。用 `--repository qa` 或 `--repository custom` 单独选库，用 `--include-disabled` 也看停用的知识。快照按已采集范围读取。
- `groups` 按店铺、知识库、大类分开，每组有两条或更多内容。未标明大类编号时按大类名称分组，两者都缺失的归在该库未分类组。组内可能有多个场景、条件和问法。结果中的 `scanned` 统计所选范围的知识条数，`candidate_items` 只统计进入候选组的条数。
- 每个 `items` 条目带有问题、原文、订单状态和适用条件。商品或分类、指定规格、排除项、客服与时效等原始字段在 `condition`。场景、条件和知识分别用 `scene_id`、`condition_id` 和 `content_id` 定位。`ref` 是本次文件的候选序号，重新取数时可能变化。

## 如何判断

同一类目会有不同问题。先看问法和顾客实际想解决的事，再看两条知识在什么情况下同时生效。

- 同一商品、同一订单阶段都在问能否单卖，答案一致或可以互补，归入“重复”。合并时注意保留例外条件。
- 一条说“可以单卖”，另一条说“只能整套购买”，两者适用范围重叠，归入“冲突”。可以查商品资料、询问商家或用测试窗核对。
- 同一问题，发货前能改地址，发货后需要联系快递，若分别配置在两个订单阶段，两条可以同时保留。不同款式、时效、客服范围也可能需要不同答案。

同一条件内的空白、完全重复或相同标题下多种答复，可直接用 [`kb review`](kb.md) 快速检查。需要比较近义问法时由 Agent 结合候选内容判断。

## 输出判定结果

假设候选 1 和 3 都是同款商品的单卖问答，候选 5 和 7 都在说明退款方式。可把以下内容保存为 `判定.json`，按实际来源替换编号和理由。不同意图或适用条件不重叠的条目可以省略。

```json
[
  {"kind":"冲突","refs":[1,3],"reason":"同一套装售前，一条可以单卖，另一条仅整套出售"},
  {"kind":"重复","refs":[5,7],"reason":"均说明退款会原路退回"}
]
```

```sh
fuke kb duplicates --candidates 候选.json --items-file 判定.json --out 复核.xlsx
```

使用 `refs` 能按对应文件还原原文和条件，避免重新抄写。没有候选文件也能用 `--items-file` 或 `--items` 直接提供判定。下面是可独立制表的文件内容。

```json
[{"category_id":10,"kind":"冲突","reason":"同商品售前政策矛盾","items":[
  {"id":1,"title":"能拆开卖吗","content":"支持单卖","order_status":"售前"},
  {"id":2,"title":"可以单买吗","content":"仅售套装","order_status":"售前"}
]}]
```

```sh
fuke kb duplicates --items-file 已有判定.json --out 复核.xlsx
```

Excel 将结果分为“重复清单”和“互搏冲突”。兼容旧工具的 `kind: "互搏"`，仅写了理由且没有标明类型的旧判定按普通重复处理。未判定的候选单列“待判定”。部分来源读取失败或编号无法对应时，保留可用内容并在“未完成项”说明原因。

要调整线上知识时，可以查[问答和自定义知识库维护](kb.md)中的定向编辑、启停、召回和跨店核对说明。
