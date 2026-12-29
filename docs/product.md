# 商品知识、规格、分类和模板

`fuke goods --help` 列出商品命令。只用 Python 标准库，支持 Mac 和 Windows。示例中的编号、店铺和资料都是虚构的。操作已有店铺时，换成实际目标。

## 按需选入口

| 需要做的事 | 命令 | 结果 |
|---|---|---|
| 本地整理图文、检索型号、看差异 | `prepare`、`match`、`plan` | 无需登录，`plan --online` 会读取店铺 |
| 查当前身份可见的店铺、目录、商品详情 | `auth`、`list`、`download`、`read` | `download` 默认含详情，`list` 可加 `--details` |
| 上传图片 | `upload` | 返回核验后的地址和已替换标记的正文，商品不变 |
| 直接维护商品 | `create`、`update`、`upsert`、`delete`、`delete-all` | 按指定目标保存或删除，随后回读 |
| 批量执行或复查 | `apply --input`、`apply --plan`、`verify --plan` | 前两者执行，最后一个只查结果 |
| 规格和开关 | `sku`、`switch` | 原生规格卡片、触发场景、名称、主图、资料锁及 AI 开关 |
| 分类 | `category`、`picker` | 下载、创建、调整成员、核对商品归属及读取可选商品 |
| 知识模板 | `template` | 标准与补充模板、自动绑定、引用核查和恢复 |

线上命令沿用 [身份和环境](身份和环境.md) 中的现有登录。客户可用 `--role center`。员工用 `--role admin --customer-id 51`，也可用 `--customer 负责人`。通过 `--shop-id 7` 或 `--shop 示例店 --platform 拼多多` 选店。可按需传 `--profile`、`--env`、`--base-url`、`--api-version`、`--home` 和 `--timeout`。计划与上传清单中的服务地址、账号、店铺信息用来核对文件归属。

输入可以是一个 JSON 对象、数组或包含 `operations` 数组的对象。命令行用 `--input 文件.json`，也可用 `--input -` 从标准输入读取。文件使用 UTF-8。加 `--json` 可以拿到完整结果，同时加 `--out 文件.json` 时，完整内容写入文件，屏幕只显示摘要和位置。

## 定位、下载与比对

```text
fuke goods auth --shop-id 7 --json
fuke goods list --shop-id 7 --search 示例 --out 候选.json
fuke goods download --shop-id 7 --out 详情.json
fuke goods download --shop-id 7 --keyword 材质 --out 含材质的商品.json
fuke goods read --shop-id 7 --c-id 00001 --json
fuke goods read --shop-id 7 --id 101 --id 102 --out 指定商品.json
fuke goods heat --catalog 详情.json --out 咨询热度.json
fuke goods match --catalog 详情.json --query ZX-100 --json
```

- `id` 是福客后台记录编号，`c_id` 是平台商品编号，也识别 `spu_id`、`spuid`、`SPU ID`。长编号和前导零用文本保存。平台链接用 `link`。在线操作由当前店铺服务解析链接与平台编号。同项给出的几种标识要对应同一条记录。重复使用一种参数可选多件商品，多种参数一起重复时按顺序一一配对。
- `--search` 用店铺服务搜索。`--keyword` 在取到的详情中检索，多次提供时命中任一即可。`--filters` 可传服务当前支持的筛选字段 JSON 对象，例如 `{"status":0}`。详情记录保留原字段、`snapshot_hash` 和列表中的分类、开关等，用于后续核对。只取列表时的空正文不代表真实正文为空。
- `heat` 按服务返回的 `last_7_daily_heat` 从高到低排列，没有值的排在末尾并单列数量。热度的统计口径以当前服务为准。
- `match` 也叫 `resolve`，默认按完整型号查找，避免把 ZX-100 与 ZX-100PRO 混为一款。用 `--field merchant_code --mode exact` 按商家编码精确匹配。组合检索可用 `--input` 传下方条件。同一项的多个条件同时满足才算命中。结果区分唯一、多条、未找到、目录不完整。一款多链接时可按实际需要取对应的多条编号。

```json
{"items":[{"key":"样例行","where":[{"field":"name","value":"ZX-100"},{"field":"name","op":"contains","value":"白"}]}]}
```

## 商品保存与删除

```text
fuke goods create --shop-id 7 --c-id 00001 --name 示例商品 --info 示例正文
fuke goods update --shop-id 7 --id 101 --alias 示例别名
fuke goods update --shop-id 7 --id 101 --unlink-template
fuke goods apply --shop-id 7 --input 操作.json --out 执行结果.json
fuke goods delete --shop-id 7 --c-id 00002
```

`create` 新建，同一编号已存在且指定内容一致时跳过。已有记录内容不同会报告冲突。`update` 修改已有记录。`upsert` 在不存在时新建。新增需要平台编号或链接、名称和正文。服务若忽略新建时指定的商家编码或资料锁，程序会在确认新建并读到后台编号后，按差异补一次更新。

`操作.json` 例子如下，可直接交给 `apply --input`。各项可以有各自的 `source` 标注原表行号等，来源不作为商品字段发送。

```json
{"operations":[
  {"op":"create","c_id":"00003","name":"示例新品","format":"product","information":{"规格参数":{"颜色":"蓝","容量":"300 mL"}}},
  {"op":"update","id":101,"merchant_code":"X01","info_locked":true,"append_information":"\n新增说明","source":"示例表第 2 行"},
  {"op":"upsert","c_id":"00004","name":"示例款","information":"示例内容"},
  {"op":"read","id":105},
  {"op":"delete","c_id":"00006"}
]}
```

- `information` 替换整份正文，省略时保留，空字符串清空。展示正文 `web_information` 默认同步生成，普通文字转义，换行在页面上显示为分行。可提供自己的展示正文。`prepend_information` 和 `append_information` 在原文前后增补，换行按输入保留。可在 `fields` 对象里传额外的接口字段。
- 更新会从详情合并已有别名、主图、规格、模板等字段。改名称时保留独立别名，原别名为空或等于原名称时跟随改名。`main_image_info` 修改主图知识文字，可用 `append_main_image_info` 或 `prepend_main_image_info` 增补。服务只返回主图展示文字时，程序保留原展示内容，从中还原换行和普通文本。此时只能独立核对展示内容，复杂排版建议同时提供原始文字与 `web_main_image_info`。
- `unlink_template:true` 可和正文更新一起提交，只解除标准模板。`delete` 删除整条商品。`delete-all` 或操作文件中的 `{"op":"delete_all"}` 对本次店铺目录里的商品逐条执行删除。计划生成后新增的商品不在该计划中。删除后再次读取目录核实剩余编号。
- 资料整理期间需要核对原版本时，将下载结果的 `snapshot_hash` 作为 `expected_hash` 放入操作，或用 `--expected-hash`。服务没有提供原子条件写入，读写之间仍可能有其他人改动。

### 可选的计划与回读

```text
fuke goods plan --catalog 详情.json --input 操作.json --out 离线差异.json
fuke goods plan --online --shop-id 7 --input 操作.json --out 计划.json
fuke goods apply --shop-id 7 --plan 计划.json --out 回执.json
fuke goods verify --shop-id 7 --plan 计划.json --out 复核.json
```

计划显示原值、目标值、冲突和重复来源。无目录或素材待上传时可能生成草稿，草稿和冲突项不写入。可以直接把原操作交给 `apply --input`，程序会在线读取并处理图片。使用已有的可执行计划时，程序核对最新状态，达到目标的项会跳过，原版本改变且目标未达到时会报告差异。增补文字按输入追加，重复提交原始增补操作会再次追加。续做可复用原计划，或按回执只处理尚未完成的项目。

## 图片与视频

```text
fuke goods prepare --input 图文.json --html 预览.html --out 整理.json
fuke goods upload --shop-id 7 --path 说明.png --path 尺寸.png --out 已上传.json
fuke goods upload --shop-id 7 --input 图文.json --out 可保存.json
fuke goods apply --shop-id 7 --input 可保存.json --out 回执.json
```

```json
{"op":"update","id":101,"information":"安装说明图 {{image:安装}}\n操作示范 {{video:操作}}",
 "images":[{"marker":"{{image:安装}}","path":"说明.png"}],
 "videos":[{"marker":"{{video:操作}}","url":"https://video.invalid/demo.mp4"}]}
```

`prepare` 也叫 `media`，本地整理不上传。兼容原 `prepare-images` 用法，不指定店铺时本地整理，指定 `--shop` 或 `--shop-id` 时上传。也可用 `prepare --upload`。图片路径相对输入文件，网络来源用 `url`，已知可用的图片地址用 `file_url`。图片和视频附近写明对应型号、场景或用途，方便助手判断什么时候发送。

上传按照实际文件内容识别 PNG、JPEG、GIF、WebP。同一批相同内容只上传一次，存储服务回读内容与原件一致后才替换标记。单独上传网络图片可用 `upload --url`。提供 `--out` 时默认把上传进度存到旁边的同名 `.images.json`，也可以用 `--image-manifest` 指定清单。再次使用该清单会先回读已有对象，无法核实的图片单独报告。图片上传与商品保存的结果分开记录。

视频沿用链接方式，不上传视频文件。旧版已验证拼多多的 `video5.pddpic.com` HTTPS MP4 格式。示例地址仅演示输入，实际使用请换成对应来源。未验证的平台或链接会提示兼容性。能回读标签不代表视频始终可播放。

## 原生规格与开关

### 直接编辑规格表

```sh
fuke catalog download --shop-id 7 --out 商品目录.xlsx
fuke goods sku upload --shop-id 7 --input 商品目录.xlsx --out 导入结果.json
fuke goods sku upload --shop-id 7 --input 卡片.xlsx --sheet 已修改
fuke goods sku upload --shop-id 7 --input 规格.csv
```

直接编辑目录的「规格明细」页，保存后用 `upload` 导入。命令优先读取这一页，也可用 `--sheet` 指定工作表。规格来源为「尺码表可关联规格」的行跳过。导入目录 CSV 时会展开「规格卡片」列中的 JSON 数组，忽略「可关联规格」。商品名称、热度、详情正文、规格开关、备注等列不会写回。回执的 `native_cards` 和 `skipped_relations` 分别列出读取的原生卡片和跳过的关联规格数量。

自行制表时，可以每行写一张卡片，第一行使用下列英文或中文列名。商品和规格编号、需要保留前导零的内容与场景，建议在录入前将 Excel 列设为文本。Excel 已丢失的零无法从数值还原。

```csv
平台商品编号,平台规格编号,规格名称,内容,触发场景
000001,0007,蓝色,轻柔手洗,清洗/护理
000001,0008,绿色,0008,001/002
```

商品用 `c_id`（平台商品编号）或 `goods_id`（福客商品编号）定位，单件也能在命令中指定 `--id` 或 `--c-id`。规格列可用 `sku_id`、`sku_name`、`content`、`scenes`、`sku_img`，分别对应平台规格编号、规格名称、内容、触发场景、规格图片。场景支持原文本和 JSON 数组。留空的卡片字段保留已有值，需要明确清空字段时可用 JSON。不同商品中相同的规格编号分别处理。

### 其他操作

```text
fuke goods sku audit --catalog 详情.json --out 规格盘点.json
fuke goods sku list --shop-id 7 --id 101 --json
fuke goods sku update --shop-id 7 --id 101 --sku-id A --content 示例文字
fuke goods sku apply --shop-id 7 --input 规格.json --out 规格回执.json
fuke goods switch --shop-id 7 --id 101 --json
fuke goods switch --shop-id 7 --id 101 --id 102 --sku-switch on --name-switch on
fuke goods switch --shop-id 7 --all --info-locked off --out 解锁结果.json
```

`sku audit` 可直接在线读取，也可用本地详情盘点卡片名称、编号、内容、图片、场景、重复编号、缺项和价格线索。价格线索供人工或助手研判。规格卡片位于父商品的 `sku_list`。同一父商品用同一种标识提交的多张卡片会合并保存。可按编号或唯一规格名称修改，其他卡片及未指定字段保留。

```json
[
  {"id":101,"sku_id":"A","op":"update","content":"示例文字","scenes":["示例触发条件"]},
  {"id":101,"sku_id":"B","op":"update","append_content":"\n补充信息"}
]
```

- 可用 `sku create`、`sku upsert`（也叫 `sku upload`）、`sku delete` 操作卡片。旧专项验证过已有卡片的修改，新增和删除卡片通过写回整组数据实现，需在目标平台核对服务是否接受。删除卡片不删商品。上述操作不更改电商平台上的库存或售价。
- 普通 `update` 也支持 `sku_updates` 数组，可与正文、主图和开关合并。直接提供 `sku_list` 表示替换整组卡片。仅在正文中区分规格时，可按公共信息和各规格分段，修改时保留未涉及的段落。
- `switch` 不带改动时查询，可以加 `--catalog` 离线查看。可批量传 `--is-ai`、`--sku-switch`、`--name-switch`、`--info-locked` 和 `--main-image-switch`。前四项可用 `on/off`，主图开关按服务的数值填写，旧版观察到 1 为开启、2 为关闭。开关也可在 JSON 中用下划线字段名提供不同商品各自的设置。回执的 `switch_changes` 给出前后值。规格开关可能在列表中滞后，程序用两次详情读数核对。

## 商品分类

```text
fuke goods category list --shop-id 7 --out 分类.json
fuke goods picker --shop-id 7 --search 示例 --out 可选商品.json
fuke goods category create --shop-id 7 --name 示例分类
fuke goods category bind --shop-id 7 --name 示例分类 --id 101 --id 102
fuke goods category unbind --shop-id 7 --category-id 8 --c-id 00001
fuke goods category apply --shop-id 7 --input 分类操作.json --out 分类回执.json
```

`bind` 按名称复用或新建分类，增加成员时保留原集合。`unbind` 只移除指定成员。`replace` 传完整目标集合，空数组表示清空成员。`save` 给出 `commodity_ids` 时也提交完整集合。`update` 可按编号改名。同名分类可用编号区分。程序核对分类成员，再从商品侧核对涉及的归属和其他原有分类。

```json
[
  {"op":"bind","category_name":"样例甲","c_ids":["00001","00002"]},
  {"op":"replace","category_id":9,"commodity_ids":[101,103]},
  {"op":"update","category_id":8,"new_name":"新分类名"}
]
```

## 标准模板、补充模板与自动绑定

```text
fuke goods template list --shop-id 7 --details --out 模板.json
fuke goods template relations --shop-id 7 --template-id 31 --json
fuke goods template create --shop-id 7 --template-type 1 --name 示例模板 --info 示例内容
fuke goods template update --shop-id 7 --template-id 31 --info 更新内容
fuke goods template auto-bind --shop-id 7 --template-id 31 --enabled on --out 绑定变化.json
fuke goods template restore --shop-id 7 --input 选定的恢复项.json
fuke goods template bind --shop-id 7 --id 101 --template-id 31
fuke goods template add --shop-id 7 --id 101 --template-id 42
fuke goods template audit --shop-id 7 --id 101 --json
fuke goods template apply --shop-id 7 --input 模板操作.json --out 模板回执.json
```

标准模板类型为 1，补充模板为 2。可传服务实际返回的类型。`detail` 查模板详情，`relations` 按当前店铺目录区分可见的引用和本店未查到的编号。共享模板内容变化可能影响多个商品。创建时按同类型同名查重，一致则复用。更新仅覆盖指定内容，可用 `merchant_codes` 提供商家编码数组，图文沿用商品标记。

`auto-bind` 设置模板自动绑定开关，返回操作前后商品的标准模板编号变化 `binding_changes`。其他模板操作可加 `--audit-bindings` 取得同样的对照。变化可能包含同时发生的其他操作。将确实需要恢复的记录交给 `restore`，每项保留 `id`、`c_id`、`old_template_id` 和 `new_template_id`。恢复时核对当前关系，保留自动绑定开关。原编号为 0 表示原先没有标准模板。

`bind` 更换商品的标准模板，`unbind` 解除标准模板。`supplements` 查看补充模板，`add` 和 `remove` 增减指定关联，`replace` 或直接传 `supplement_ids` 替换整个集合。`create-and-bind` 新建并关联补充模板，已有同名同内容模板时复用。通过商品详情和补充关联查询核对实际集合。

```json
[
  {"op":"update","template_id":31,"merchant_codes":["EX-A","EX-B"],"auto_bind_enabled":true},
  {"op":"bind","id":101,"template_id":31,"add_ids":[41,42]},
  {"op":"replace","id":102,"supplement_ids":[]},
  {"op":"create-and-bind","id":103,"name":"补充示例","information":"补充说明"}
]
```

## 回执与续做

`verified` 表示回读核实或查询成功，`skipped` 表示目标已达到、未再写入。`failed` 表示未能执行，`unverified` 表示尚未核实。返回码 1 时仍可使用已完成的结果。`errors`、`warnings`、`mismatches` 分别记录问题、提示和有差异的字段。`index` 从 0 开始。遇到超时，程序回读实际状态，不自动重复提交变更。大批量提供 `--out` 时会保存进度，含 `execution_in_progress` 的文件可能只有部分回执。

`--page-size` 控制分页，`--read-workers`、`--write-workers`、`--delete-workers`、`--image-workers` 可调并行数量。可用 `--read-retries` 调整结果暂时不可见时的回查次数。图片字节数、正文和名称长度可按需用 `--max-image-bytes`、`--max-info-chars`、`--max-name-chars` 指定，不自动裁剪内容。

已有规格的触发场景按店铺实际字段类型写入，字符串类型用斜杠分隔。商品规格尚未同步时，后台可能接受新增卡片的请求，但回读的列表仍为空。此时程序会提示核实失败并列出数量差异。视频能否播放仍需在相应平台验证。
