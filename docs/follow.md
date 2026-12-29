# 智能跟单与高亮

`fuke follow` 管理店铺的跟单场景、任务和每轮话术。员工可以加 `--profile 员工 --customer-id 77`，客户可用自己的登录。下方编号仅为示例。

```sh
fuke follow scenes --shop-id 12
fuke follow list --shop-id 12 --scene 7
fuke follow export --shop-id 12 --scene 7 --out 话术.xlsx
fuke follow export --shop-id 12 --task 80 --out 原始任务.json
fuke follow convert --input 话术.xlsx --out 合并.json
fuke follow edit --shop-id 12 --scene 7 --task 80 --round 2 --text "您好，还需要了解哪种规格？"
fuke follow upload --shop-id 12 -f 话术.xlsx --preview
fuke follow delete --shop-id 12 --scene 7 --task 80 --preview
```

默认先查新版场景，没有可用场景时尝试旧版。可用 `--follow-version v1` 或 `v2` 指定。同一个场景可有多个任务。导出时不指定场景就遍历可见场景。JSON 保留完整任务，Excel 和 CSV 按轮次展开，适合修改话术。用 `convert` 可离线检查同一任务合并后的内容。

表格列为场景编号、任务编号、任务名、轮次、话术、延时、时间单位、话术类型、意图块。时间单位和话术类型使用后台的值，意图块为 JSON。任务编号为空时按同场景的任务名查找，唯一同名会更新，找不到时上传会新建。多轮话术共用同一任务名。改一轮时保留其他轮次和未指定的配置。上传已有任务以该店的任务编号为准。不同店的编号可能不同。

`edit`、`upload` 和 `delete` 可加 `--preview` 查看变更，省略时提交。删除作用于整项任务。回执的 `verified` 表示回读核对了名称、话术、延时、时间单位、话术类型和意图块。它不能证明买家已收到消息。批量任务如有异常，可根据 `errors` 定位，其他结果仍然保留。

## 定位关键词

```sh
fuke kb find 发货 话术.xlsx --field 话术
fuke kb find "蓝色|绿色" 资料.json --regex --json
fuke kb find 规格 资料.csv --out 命中.xlsx
```

也可从标准输入接收 JSON 或纯文本。多页 Excel 通过 `--sheet` 选页，多个字段可重复给 `--field`。高亮以【】标记命中文字，JSON 同时给出原文、字段位置、命中数和从零开始的字符区间，区间不含右端点。默认忽略大小写，需要区分时用 `--case-sensitive`。
