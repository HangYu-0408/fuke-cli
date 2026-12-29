# 客户选店、客服分组与批量配置

`fuke ops --help` 列出操作。命令输出 JSON，可加 `--out 文件.json` 保存完整结果。带明细的结果也能导出为 Excel 或 CSV。下方编号和名称为示例。

## 身份和店铺

客户使用福客中心身份。员工用管理后台身份查询客户和店铺资料。需要代办的命令会在本次运行中取得选中客户的身份，不改变现有员工登录。环境可用 `--env`、`--base-url` 和 `--api-version` 调整。

```sh
fuke customer list --profile 员工 --customer 负责人姓名
fuke ops customer --profile 员工 --customer-id 77
fuke ops platforms --profile 员工
fuke ops shops --profile 员工 --customer-id 77 --out 店铺明细.xlsx
fuke ops shops --profile 员工 --customer-id 77 --customer-view
fuke ops authorizations --profile 员工 --customer-id 77 --platform 京东 --out 授权明细.xlsx
fuke ops erp-accounts --profile 店主
```

- `--customer-id` 是客户主账号 `user_id`，可换成 `--customer 负责人姓名`。同名时用主账号编号。
- 员工的 `shops` 默认按管理后台分页，包含启停、平台授权、到期、模板等实际返回的字段。店主直接查看福客中心可见店铺，员工也可用 `--customer-view` 查看同一范围。两边可见数量可能不同。支持 `--shop-id`、`--shop`、`--platform`、`--keyword`。额外查询参数可用 `--params` 传 JSON。
- `authorizations` 返回平台授权状态和到期时间，`erp-accounts` 列出已有 ERP 账户。两项均为只读查询。

## 启用或停用店铺

员工可用 `shop-state` 调整整家店铺的状态。当前后台的 `--enable 1` 表示启用，`--enable 2` 表示停用。按店铺编号定位，或用店名和平台区分同名店铺。

```sh
fuke ops shop-state --profile 员工 --customer-id 77 --shop-id 12 --enable 2 --preview
fuke ops shop-state --profile 员工 --customer-id 77 --shop 演示店 --platform 京东 --enable 1 --preview
```

`--preview` 只核对目标和当前状态。去掉后，命令会按店铺编号提交变更，再查回结果。`unchanged` 表示已经符合目标，`verified` 表示回读已确认，`unverified` 表示仍需核实。多店可用下方的批量清单。

## 客服名单

```sh
fuke ops groups --profile 店主
fuke ops accounts --profile 店主 --shop-id 12 --out 客服快照.json
fuke ops groups-plan --snapshot 客服快照.json -f 客服名单.xlsx --out 计划.json
fuke ops group-create --profile 店主 --name 售前 --name 售后 --preview
fuke ops group-rename --profile 店主 --group-id 7 --name 新名称 --preview
fuke ops group-delete --profile 店主 --group-id 7 --preview
fuke ops groups-apply --profile 店主 --shop-id 12 -f 客服名单.xlsx --create-missing --preview
```

名单可用 JSON、Excel、CSV 或 Markdown 表格。用客服编号、客服账号、昵称、电话、姓名定位，店铺编号、店铺名和平台可用于排除同名冲突。支持账号完整值、冒号后的短账号和 `--person-match` 指定的个人标识。重复、歧义或不匹配的记录会单列，其余继续。JSON 中的 `groups` 可给多个组名，`target_type_ids` 可给完整目标分组编号列表，空列表表示清空。新分组可单独创建或在应用原始名单时加 `--create-missing`。直接应用计划时会重新读取分组并识别已变化的记录。

分组本身属于客户主账号。重命名和删除用 `groups` 返回的 `id`，会影响这个账号下引用该组的店铺。删除会使原引用失效。加 `--preview` 只查询现有分组并返回变更前后的名称。

## 店铺设置、行业包和模板

```sh
fuke ops industries --shop-id 12
fuke ops subscribe --shop-id 12 --industry-id 2 --preview
fuke ops unsubscribe --shop-id 12 --industry-id 2 --preview
fuke ops scenarios --shop-id 12 --system-type 1
fuke ops match --shop-id 12 -q 如何退货 -q 几天发货
fuke ops conflicts --shop-id 12
fuke ops configured --shop-id 12 --configured 1 --preview
fuke ops sync-modules
fuke ops sync-code --shop-id 12 --preview
fuke ops sync-resolve --code 示例店铺码
fuke ops sync --source-shop-id 12 --shop-id 13 --modules 问答,商品分类,表格知识 --preview
```

`sync-code` 执行后会替换原店铺码。跨店同步可用 `--code` 代替 `--source-shop-id`，以编号或模块名选择同步范围。全局通用设置和客户端设置可分别列出。默认合并，`--replace` 会清空目标模块原有数据后覆盖。`--timeliness` 的 0、1、2 分别对应忽略时效、携带时效和跳过带时效的内容。

同步返回 `done` 表示后台报告全部成功。`submitted` 仅表示服务收到请求。`failed` 和 `partial` 表示失败或部分完成。若服务给出各模块的失败、跳过或受限原因，查看 `issues`。自定义知识可用 `fuke kb list --shop-id 13 --repository custom --query 核对文字` 在目标店回读。

## 按商品反查知识

```sh
fuke ops product-knowledge --commodity-id 101
fuke ops product-knowledge --shop-id 12 --id 101 --id 102 --repository all --out 商品关联.xlsx
fuke ops product-knowledge --profile 员工 --customer-id 77 --shop-id 12 --id 101 --repository custom
```

使用福客商品编号 `id`，可重复指定。手上只有链接或电商平台编号 `c_id` 时，可先用 [goods](product.md) 找到对应商品。

- 默认 `--repository product` 按福客商品编号直接查询关联的商品知识，接口不需要选店。
- `qa` 查问答库，`custom` 查自定义库，`all` 同时查商品知识和这两个库。查库时用 `--shop-id` 或 `--shop` 选择所属店铺。按商品编号直接绑定的问答会列出场景、条件、正文及编号。按分类、商品标题或全店生效的知识不计入单品直接绑定。
- `items` 是知识明细，`summary` 逐商品汇总，`issues` 记录查询不完整的范围。对应范围内查到知识时 `has_knowledge` 为 true，完整查完且未命中时为 false，未查完且未命中时为 null。用 `fuke kb list` 按场景或条件编号可进一步核对。加 `--preview` 可离线查看查询范围。

## 批量保存问答触发配置

### 修改条件及其全部知识的自动发送方式

先用 `fuke kb list` 查出要调整的条件编号 `condition_id`，已有编号可直接使用。每个条件可包含多条知识。下面依次举例查看当前值、预览两项变更、开启人机协同和智能转接、清空自动发送方式。各命令独立使用。

```sh
fuke ops qa-triggers --shop-id 12 --repository custom --condition-id 31
fuke ops qa-triggers --shop-id 12 --repository custom --condition-id 31 --condition-id 32 --auto-send-types 1,2 --preview
fuke ops qa-triggers --shop-id 12 --repository custom --condition-id 31 --auto-send-types 1,2
fuke ops qa-triggers --shop-id 12 --repository qa --condition-id 37 --auto-send-types '[]'
```

- `--repository` 接受 `qa` 问答库、`custom` 自定义库，默认查两个库。可多次指定 `--condition-id`，相同编号只处理一次。
- 省略 `--auto-send-types` 时只查询。提供参数时填写完整的目标组合。1 是人机协同，2 是智能转接，3 是夜间值守。`1,2` 与 `'[1,2]'` 等价，`'[]'` 清空该条件及其内容的自动发送方式。此操作与整条知识的启停分开。
- 加 `--preview` 会在线读取现有内容，仅展示待提交的请求。实际保存后按原场景、条件及每条内容的编号复查。查看 `items` 里的 `before` 和 `after`，其中 `contents` 按知识编号列出发送方式。`verified` 表示已全部确认，`unchanged` 表示原值已经符合目标。部分失败时其他条件继续处理。

### 复用旧版触发数组

```sh
fuke ops qa-triggers --shop-id 12 --input 触发配置.json --preview --out 请求预览.json
fuke ops qa-triggers --shop-id 12 --input 触发配置.json
fuke ops qa-triggers --profile 员工 --customer-id 77 --input 请求预览.json
```

后两条是分别使用客户和员工身份的提交示例，按需选用。输入可用福客触发配置 JSON 数组，也可用包含 `shop_id` 和 `data` 数组的完整请求体。支持 `--data` 直接传 JSON、`--input -` 从标准输入读取、`--data-file` 读取文件。条目字段沿用当前福客接口，命令原样提交数组。显式指定的目标店铺优先于文件里的店铺编号。

`--preview` 可在未登录时查看请求体，按店名操作会在实际提交时解析店铺编号。`count` 是提交的条目数，`submitted` 只表示接口接收了请求。实测旧接口接受数组后，自动发送方式仍可能保持原值。需要改变自动发送方式时用上面的 `--condition-id` 模式。可用 `fuke kb scene` 回查相关场景，再用 `fuke agent ask` 验证机器人回复。

## 导入知识和查询任务

```sh
fuke ops import-template --out 导入空表.xlsx
fuke ops import-build -f 知识.json --out 导入.xlsx
fuke ops import-check -f 导入.xlsx
fuke ops import-submit --shop-id 12 -f 导入.xlsx --preview
fuke ops import-status --shop-id 12 --task-id 123
```

- 导入表支持十列，包含知识问题、内容、绑定商品、订单状态、时效、预售、限定客服、人机协同、智能转接和夜间值守。JSON 也支持 `question`、`content`、`bind`、`order_status`、`timeliness`、`presale`、`csr`、`human_collab`、`smart_transfer`、`night_watch`。问题、内容缺失或开关值异常时，会报告行号并保留数据。
- `import-submit` 加 `--preview` 只预览。去掉后会把文件上传到福客指定店铺。按返回的任务编号用 `import-status` 查询，省略 `--task-id` 时按店铺查。导入结果保留在 `task` 中，包括服务返回的错误行及原因。
- 提交或查询时加 `--wait` 可等待终态，`--interval` 和 `--wait-timeout` 以秒计。没有历史任务返回 `no_task`。运行中、失败或存在失败行分别返回 `running`、`failed`、`partial`。若服务返回正在运行的其他任务或店铺、任务编号不匹配，返回 `unverified`，可用 `import-status` 进一步核对。
- 实测导入后，知识正文第一行为 `【知识问题】`，下一行是知识内容。可从 `task.condition_ids` 取出条件编号，用 `fuke kb list --shop-id 12 --condition-id 123` 核对结果。

## 跨店批量

```sh
fuke ops batch-read -f 店铺清单.xlsx
fuke ops batch --profile 员工 --customer-id 77 --action shop-state -f 状态清单.xlsx --preview --out 核对.json --retry-out 待核对.json
```

同一份清单可以同时安排启用和停用。以上命令已指定主账号，表格只需两列。去掉 `--preview` 即可执行。

| 店铺编号 | 启停值 |
| --- | --- |
| 12 | 2 |
| 13 | 1 |

批量清单每行对应一次操作。列名使用命令选项的下划线形式，或店铺编号、店铺名称、平台、主账号编号、负责人、启停值。交接表名称会按文件分组。用 `action` 或“操作”列指定不同动作，`--action` 提供默认值。若单行失败，其他行继续，结果保留行序和原因。待核对清单可以再次输入，写操作在重试前可根据回读结果判断是否还需要执行。
