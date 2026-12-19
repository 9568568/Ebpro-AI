# Maii Studio 工程生成

## DeepSeek 与通用模型的推荐流程

可直接使用 [12 步工作流提示词](Docs/推荐工作流提示词.txt)。`core` 档列出 16 个常用工具，默认 `full` 列出 35 个。两档均可按名称调用已注册工具。若客户端只允许调用列出的工具，需使用完整档访问其他功能。

- 先查环境，多开时用 `select_ebpro_instance` 选定目标。各驱动点表用 `import_plc_tags` 和 `generate_project_from_tags` 建页。
- 存量页先用 `read_active_canvas` 和 `inspect_plc_bindings`。用 `plan_hmi_change` 单件换址，用 `plan_batch_update` 批量改外观。仅在西门子 S7 专项比对、换绑时使用 `preview_s7_bindings`、`plan_s7_rebind`。
- 遇到 `503` 或 `needs_review` 立即停止，保留现场并询问用户。不要重新写入、关闭弹窗或清空画布。

## 操作边界

- 先用 `get_ebpro_environment` 核对目标实例、工程和 `editor_version`。读取失败时报告 `environment_error`，不得猜测版本。检查 `editor_build_verified` 与 `fast_path_available`，不可用时查看 `fast_path_reason`。基础条件满足后，各控件仍须按驱动、地址、样式和首件核验结果确定写入方式。
- 用 `get_window_properties` 核对目标页宽高，禁止按桌面窗口大小或示例默认值推断分辨率。点位地址冲突、类型或读写权限不清时，列出待确认项，暂停相关绑定。
- **`capture_simulation_preview` 会保存工程。** 用户要求不保存时，禁止调用该工具和 `save_project`。可用 `validate_hmi_layout` 预检布局、`read_active_canvas` 回读已有控件。要求先看演示图再确认时，确认前不得向工程导入素材、生成控件或写入宏。演示图不能证明已写入或已通过模拟验证。

## 文字与点位

多语言文字先用 `read_label_library` 核对当前工程的语言顺序，用 `configure_label_library` 按名称更新。每项填写 `name`，并选用 `text`（默认文字）、`texts`（各语言文字）或 `states`（每个状态一行各语言文字）。回读后，将标签名填在 `bit_switch`、`bit_lamp`、`word_lamp`、`set_word`、`function_key` 或 `text` 控件顶层的 `label_tag`。已有控件可通过 `plan_hmi_change` 的 `update_object` 在 `changes.label_tag` 指定名称，再确认执行。

批量生成时将同类控件相邻排列，在同一次请求中分别填写目标标签全名和地址。Maii 在当前工程窗口核对首件后批量绑定，适用于位开关、位指示灯的本机 LB，多状态指示灯、数值设定的本机 LW，以及功能键和静态文字。其他设备或文字样式组合可通过属性窗口完成。结果中的 `label_fast_count` 是高速绑定数，`label_dialog_count` 包含首件和逐件绑定数。静态文字随标签正文自动调整尺寸。

外部 MODBUS 位指示灯支持同一设备的 0x 线圈地址与文字标签一起批量绑定，在控件顶层填写工程中的设备全名 `device`、地址 `address` 和 `label_tag`。倍福符号地址与文字标签组合时，Maii 通过属性窗口逐件绑定。

移动便携包后，从新目录启动 Maii 会刷新本机配置；已注册的客户端需重新接入。点表的「设备、地址、数据类型」可填写工程设备名、符号标签和 BOOL 等类型。例如将 `device` 与 `address: "MAIN.stCyl[0].bOut"` 写在新控件顶层，省略 `blob_properties`；已有控件用 `plan_hmi_change` 的 `changes` 指定二者，再用 `apply_hmi_change` 确认。手工配好的复归按钮、安全条件或整组控件可在编辑器中选中复制，用 `save_clipboard_to_library` 收藏为「组合块」或「自定义」，再用 `place_library_item` 按组合左上角坐标放置。大工程离线预览可用 `timeout_seconds` 调整启动等待时间（默认 90 秒，可选 15–180 秒）。详见根目录《快速上手与常见问题.md》。

在威纶通 EasyBuilder Pro 中写入当前工程。桌面程序为 `App\MaiiStudioUI.exe`，MCP 入口为 `App\MaiiStudioMCP.exe`，服务名为 `maii-studio`。

## 极速一次通过速查

- 通过 `MCP/Invoke-MaiiTool.ps1` 调用本机服务。预览前查看 `has_modal_dialog` 与 `modal_dialog_title`，先处理弹窗，禁止强杀 EasyBuilder Pro。
- `upsert_ebpro_macro` 接收 `name, code, macro_id, periodic_seconds, run_on_startup`。宏先声明变量，例如 `short v = 100`，下一行写 `SetData(v, "Local HMI", LW, 120, 1)`。
- 开窗设初值可用 `set_word`，指定地址、模式「当窗口打开时设置」和 `blob_properties.value`。每次开窗都会重新设值。
- 文字优先用 Arial、黑体、仿宋，按钮按对应控件公布的字体选择。水平对齐支持 left / center / right 和左对齐 / 置中对齐 / 右对齐。
- 报警列表 `alarm_table` 的消息文本建议控制在 12 个汉字以内，以免被原厂默认列宽截断。
- 切图的 `text_box` 使用组件内相对坐标，原图坐标先减去组件的 x、y。预检返回的 `suggested_width` 与 `suggested_height` 为文字所需尺寸，贴边时还须调整位置。

## 从点表生成页面

用 `import_plc_tags(file_path="inputs/设备点表.tpy")` 导入倍福 TwinCAT 点表，也可导入 XLSX、CSV 或 TSV。Excel 使用首张含名称和地址表头的工作表，公式读取最近一次保存的计算值。

绑定倍福标签前，在工程的自由标签设备中导入同一份 TPY。在新控件顶层填写 `device`（工程内设备名）与 `tag`（点表中的完整符号地址），也可直接填写 `device` 与 `address`。例如可用 `DemoRack.Sensor[1].Value` 指定数组中的一个测点。已有控件通过 `update_object` 的 `changes.device` 和 `changes.address` 原位换址。

同页同设备的外部 PLC 控件可放进同一次 `generate_hmi_layout`。先看 `validate_hmi_layout` 的 `performance` 估算及 `fallback_reasons`。每组须核对当前页首件，实际写入方式以 `external_fast_count` 和 `external_dialog_count` 为准。未经标定的外部 `blob_properties` 会被拦截。

在 V6.10.02.421s 中，倍福自由标签的位开关、位灯支持 BOOL，默认数值控件、字灯和设置字支持 INT、DINT、REAL。普通 MODBUS TCP/IP 的位开关、位灯可用 `0x`，字灯和设置字可用 `4x`，数值控件按已核对的 `3x` 或 `4x` 资料格式绑定。位开关可同时绑定同设备的安全条件。外部设备别名含中文时使用属性窗口；点表和工程中的名称应始终保持一致。

用 `generate_project_from_tags(tag_table=table_id, preview_only=true)` 预览新增外部绑定页。核对通信参数、设备、点位和权限，解决阻断项后再执行。只有用户明确要求本机四页演示时才传 `binding_mode="local_demo"`。

## 信捷 MTX XD/XL 建件与换址

- `device` 填工程设备名。确认设备类型为 `XINJE MTX XD/XL Series` 后，通用点表导入用 `driver="xd"`。检查 `warnings` 和 `unresolved_external_count`，生成时用 `tag_table` 引用返回的 `table_id`。`*-weintek.csv` 仅供本机演示。
- X10000、Y10000 和 HM0 可用 `bit_lamp`，HD0 用 `numeric`。只读数值显示用 `properties={"一般属性":{"1206":false}}`。X 只读，X/Y 采用八进制。寄存器地址不要加 `VAR://`。未核实驱动时，核对工程实例、设备名和系统参数设备列表，勿改用本机地址。
- `inspect_plc_bindings` 的 `archive_hint` 只供比对。必要时展开目录树或传入从 1 开始的 `canvas_index` 核实属性。换址使用最新的 `object_ref`，核对执行后的 `readback`。

## S7 样式和断点

1. 先用 `import_plc_tags` 导入 S7 绝对地址点表，确认工程设备、权限、格式、动作和限值。把同一页的静态控件和 PLC 控件放进一个请求。用 `tag` 直接绑定，多设备时明确 `device`。用 `get_ebpro_environment(types=["numeric","bit_switch"])` 查 `external_styles`。允许套用预设时，传 `auto_style=true`，对匹配的尺寸、地址区和用途自动补齐样式。保留用户指定的字段和保护条件。
2. 新建页使用已打开的空白页、原生通道和零偏移。调用 `validate_hmi_layout` 一次传整页、`tag_table`、`window_no`、每页唯一的 `checkpoint_id` 和 `prepare=true`。保留原始请求。查看 `ok`、`performance.fast_rate_percent`、`estimated_seconds` 及 `fallback_reasons`。估算不保证实际耗时。每组仍核对当前页首件。图片、文字标签库引用和安全条件不支持断点，改用常规预检。
3. 仅当预检通过且 `checkpoint.next_action=generate` 时，调用 `generate_hmi_layout(layout_id=…, background=true)`，记下 `task_id`。每隔约 1 秒用 `validate_hmi_layout(check="task", task_id=…)` 查询已确认件数、剩余件数和预计秒数。重连后也可用 `check="task", layout_id=…` 找回任务。运行期间不要切页或再次写入。完成后核对 `result.external_fast_count` 与 `result.external_dialog_count`。禁止拆成逐件循环或先放本机占位再逐件改址。
4. 用户要求停止时，调用 `generate_hmi_layout(stop_task_id=…)`，继续查询到终态。停止在安全断点生效，整组可能已完成。任务停止、失败或查无记录时，先重新确认实例和活动页。调用 `validate_hmi_layout(layout_id=…, check="progress")`。编号过期或服务、编辑器重启时，改传原始完整布局和原断点编号查询。仅在 `next_action=resume` 时按原任务加 `resume=true`，只传剩余控件会导致校验失败。`done` 直接验收，`review` 停止并核对现场。保留弹窗，勿擅自关闭、清页或重贴。
5. 写入后用 `validate_hmi_layout(layout_id=…, check="audit")` 验收。按 `audit.matched_count`、`issues` 及 `unchecked` 报告，遇到不一致先停止。查看 `audit.quality` 风险。多个页面使用同一外部点表时，收齐各页 `audit.audit_id`，用 `validate_hmi_layout(check="coverage", audit_ids=[…])` 核对漏点、同页重复和重复写入。页面改动后重新验收。单件换址以 `readback` 实读为准。即使整页专项核对通过，也不能据此忽略 `verified_objects=false` 的编辑限制。**断点不会保存工程。**

## 清空与覆盖确认

`clear_active_canvas` 首次调用只预览要清空的活动页。`generate_project_from_tags` 的本机四页演示模式下，只要有一页已存在，也会先返回预览。两种预览都返回 `state=confirmation_required`，尚未写入。四页均为新页时可直接生成。

向用户展示工程名和待清空页 `overwrite_windows`，四页生成还要列出新建页 `create_windows`。用户明确同意后，在同一会话、同一目标上用原参数加 `confirm=true` 和本次 `confirmation_id` 再调用。确认编号 10 分钟内有效，只能使用一次。目标变化或编号失效时重新预览。四页生成逐页回读核对，失败时停止，先检查已写入的页面，勿自动重试。

## 威纶通工程

先在 EasyBuilder Pro 打开目标工程和页面。可从便携包目录调用工具，或通过已注册的 MCP 调用同名工具。高速写入支持 V6.10.02.421s。

在当前空页批量生成本机控件时传入 `window_no`，未使用的可选字段直接省略，尤其不要以空字符串代替未设置的标签。回执中的 `local_selection_count` 表示通过整页回读的本机多选控件数，`local_selection_batches` 表示已确认的分组数。未用多选则省略两项。不要将 `mode=native` 当作多选数量或外部设备通信证明。

## 页面规则

- 保留参考图中的核心标签与数据。禁止增加标语、操作提示小字和次要装饰角标。用对齐、留白和原生控件表达结构。
- 用 `update_window_properties` 设置页面底色。保持 `include_background: false`，禁止用全屏矩形、整屏或拆块图片、`bit_lamp` 铺底。顶栏、侧栏和卡片用 `rectangle`，圆点用 `ellipse`，分割线用 `line`，顶栏时钟用透明的 `date_time`。
- 按业务用途选原生控件。导航用 `function_key`，位操作用 `bit_switch`，数值、趋势和表格按元素生成。标题、参数名、单位和独立状态用 `text`。按钮与指示灯的文字写入其原生 `label`，直接使用 UTF-8 中文。双色状态灯可分别设置 `label_color` 和 `label_color_state_1`，并检查对比度。
- 有参考图时先检测并确认各区块的原始坐标，按同一画布变换保留上下、左右位置与顺序。工业设备插图、Logo 和特殊图标用 `split_reference_image` 从原图裁切，设置 `kind: "picture"`。禁止用 QPainter 或 PIL 重画插图替代裁切。带字按钮用 `strip_text: true`，按 `stripped_text_boxes` 对齐原生标签，可将 `detected_text_color` 用作 `blob_properties.label_color`。用 `text_box` 限定组件内去字范围。
- 只处理用户指定的页面，使用用户提供的地址与取样配置。地址未知时仅为独立演示页配置本机地址，并报告待确认绑定。
- 用 `validate_hmi_layout` 和 `read_active_canvas` 验收。四角方块是编辑器选中手柄。禁止自行清屏做字体实验，或用 Python 截屏脚本代替回读。

## 修改已有控件与删除

换真实点表时，先打开目标页并调用 `read_active_canvas`，用类型、位置和尺寸找到原控件，取该项完整的 `object_ref`。把它原样传给 `plan_hmi_change`。单控件的页号已在标识内。可操作对象须能从编辑器选中并核对，即使老页面另有无法完整识别的对象，也可单独处理。若其他按钮、文字或未知控件挡住目标中心，或实际选中的对象与预期不符，请在编辑器中人工核对。底板矩形、椭圆及线条允许与目标叠放，仍须核对实际选中项。

只有数值类型编号的控件，如果单选后能核对来源页、对象类别、类型编号和矩形，支持确认后删除，也可用 `properties` 精确指定属性页和字段。快捷字段适用于已识别类型且有对应属性的控件。

- **修改**。指定 `action="update_object"`、`object_ref` 和 `changes`。按目标的属性窗口选字段。带地址的控件可改 `address`，例如位开关的 `LB-10` 或数值控件的 `LW-200`。已有文字或标签用 `label`，动作模式用 `mode`，工程备注用 `description`。其他字段通过 `properties` 按“页签 → 精确字段名称或编号 → 值”填写。不同控件、模式和型号提供的字段可能不同。
- **外部 PLC 换址**。用工程中已配置的设备名称，同时传 `device` 和 `address`。例如，对支持字地址的控件传 `changes={"device":"MODBUS RTU","address":"4x-100"}`，寄存器类型须出现在该设备的下拉列表中。也可用 `changes={"address":"产线PLC:D-100"}`。设备或寄存器找不到时按返回提示核对已打开的属性窗口。
- 计划返回 `state="planned"` 后，调用 `apply_hmi_change(plan_id=返回的计划编号)`。外部换址须同时检查 `state="applied"`、`confirmed=1` 及 `readback` 中的设备、地址和行为。不得以 `expected` 代替回读。每完成一项重新读画布，取下一项的最新标识。遇到 `needs_review` 或缺少回读时停止并核对现场。`verified_objects=false` 时只能报告逐项已确认的内容。
- **删除单个控件**。用 `action="delete_object"` 和目标的 `object_ref` 制定计划。与用户核对目标后，调用 `apply_hmi_change(plan_id=计划编号, confirm=true)`；取消用 `cancel=true`。
- **删除整个窗口**。用 `plan_hmi_change(action="delete_window", window_no=目标页号)` 查看计划。核对目标窗口和引用，只在计划可执行且用户确认后传 `confirm=true`。启动页、保留页或仅余的可用页不能删除；引用或启动页无法核对时须人工复核。

例如修改 135 页上的一个数值控件，可在同一 PowerShell 会话执行以下命令。先把示例的坐标、设备名及地址换成点表和画布回读中的实际值。

```powershell
$tool = '.\MCP\Invoke-MaiiTool.ps1'
$page = & $tool -Tool read_active_canvas | ConvertFrom-Json
$target = @($page.widgets | Where-Object { $_.type -eq 'numeric' -and $_.x -eq 160 -and $_.y -eq 80 })
if ($page.window_no -ne 135 -or $target.Count -ne 1) { throw '请核对活动页和目标控件坐标。' }
$request = @{ action = 'update_object'; object_ref = $target[0].object_ref; changes = @{ device = 'MODBUS RTU'; address = '4x-100' } }
$plan = & $tool -Tool plan_hmi_change -ArgsJson ($request | ConvertTo-Json -Depth 12 -Compress) | ConvertFrom-Json
if ($plan.state -eq 'planned') {
    & $tool -Tool apply_hmi_change -ArgsJson (@{ plan_id = $plan.plan_id } | ConvertTo-Json -Compress)
}
```

## 生成流程

MCP 的 `get_ebpro_environment` 默认返回状态与模板列表。查字段时传 `{"types":["numeric","option_list"]}`，需要全部能力时传 `{"include_capabilities":true}`。

1. 在便携包根目录运行一次 `Start-MaiiService`。检查返回的 `status`、`ebpro_running`、`project` 与 `active_window`。如果当前客户端会随命令结束清理子进程，传 `-KeepSessionOpen`。
2. 调一次 `detect_reference_elements`。把参考图放在 `Workspace\inputs\`，用 `{"source_image":"inputs/ref.png","canvas_width":1024,"canvas_height":600,"fit_mode":"contain"}` 获取 `annotated_preview_abs` 和候选框 `B01…`。结合原图确认每个非容器元素的用途、文字和坐标。
   检测返回的 `semantic_role`、`role_reason` 与模式分组用于核对用途。区分可编辑数值、只读测量值、下拉选择、互斥模式、导航和静态装饰。地址或工艺联动未知时，仅配置本地演示并记录待确认项。
3. 调一次 `split_reference_image`。同一请求传入所有需要的局部素材，画布、适配模式和检测一致。没有局部素材时可跳过拆图与导入。
4. 调一次 `import_picture_assets_batch`。直接传入上一步的 `import_pairs`。按输入顺序取 `assets[].asset_id`，用于对应控件的 `blob_properties.image_asset_id`。
5. 同一份生成请求可先传给 `validate_hmi_layout`。顶层 `window_no` 是本次预检、生成的目标页；导航按钮的 `blob_properties.window_no` 是按下按钮后的跳转页。预检接受 `reset_cascade`，此步骤只检查布局。填写实际画布宽高；预检提示尺寸不符时，按目标页的实际尺寸调整。修复 `errors`，并确认 `text_clip`、`control_overlap`、`cumulative_bitmap_warning` 都为零后才调用生成工具。可按预检建议缩小 `numeric` 的 `font_size` 或放宽控件间距。禁止循环截图猜坐标。
   有参考图时把已核对的候选与坐标传入预检和生成的 `detected_elements`。处理 `reference_layout_drift`、`static_button_downgrade`、`static_nav_downgrade` 和 `missing_font_glyph`。保持单位原文，缺字时换用含目标字形的字体，文字控件启用点阵化后仍需在模拟器核对。1 像素分隔线使用 `line`，带图标的按钮预留 `label_padding_left`。
6. 调一次 `generate_hmi_widgets`，传入完整控件列表及目标 `window_no`。写入完成后调一次 `read_active_canvas`，核对页号、数量和控件位置，并报告待确认的地址或业务绑定。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\MCP\Start-MaiiService.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\MCP\Invoke-MaiiTool.ps1 -Tool split_reference_image -ArgsFile .\Workspace\runs\split.json
```

其余工具使用相同的 `-Tool` 与 `-ArgsFile` 调用方式。短参数也可传 `-ArgsJson`。

## 请求示例

### 声明式组件成页

有参考图时先检测坐标并切出局部图标，再把素材 ID 写进 `header_bar.image_asset_id` 或 `nav_bar.items[].image_asset_id`。无参考图时直接按画布规划 `blocks`。可以混用 `widgets`，预检会返回 `expanded_widgets`，便于逐项核对。

```json
{
  "window_no": 10,
  "theme": "dark_high_contrast",
  "blocks": [
    {"type":"header_bar","x":16,"y":12,"width":992,"height":66,"title":"温区控制","subtitle":"设定值与运行监视"},
    {"type":"metric_card","x":16,"y":90,"width":235,"height":82,"label":"冷却流量","address":"LW-40","unit":"m³/h","integer_digits":3,"decimal_places":1,"demo_value":12.4},
    {"type":"form_card","x":16,"y":190,"width":420,"height":180,"title":"温区设定","rows":[["温区一","LW-41",3,1,"℃",68.2]]},
    {"type":"button_bar","x":16,"y":472,"width":480,"height":50,"mode_address":"LW-50","items":[{"label":"自动","value":1},{"label":"手动","value":2},{"label":"启动","address":"LB-10"}]},
    {"type":"nav_bar","x":16,"y":546,"width":992,"height":42,"items":[{"label":"运行总览","window_no":10}]}
  ]
}
```

先把同一组 `blocks` 和画布尺寸传给 `validate_hmi_layout`，再调用 `generate_hmi_widgets`。单独放置 `text` 时可设置 `align_in_box: true`，通过 `alignment` 与 `vertical_alignment` 控制对齐。单位缺字时可设置 `auto_font: true`。

`form_card.rows` 支持以显示值指定负数初值、上下限和步进。例如 `{"label":"偏差","address":"LW-60","decimal_places":1,"demo_value":-0.5,"device_min":-1.5,"device_max":1.5,"step":0.1}`。给数值和两个步进按钮预留足够宽度。`button_bar` 的模式项用同一 `mode_address` 和不同的 `value`，所选项会随当前模式字高亮。

允许保存工程时，首次保存可用 `save_project(output_path="runs/总览.emtp")`，返回结果包含实际保存位置。已有工程用 `save_project()` 原位保存。用 `capture_simulation_preview` 截图时，`window_no` 只核对编辑器当前页面，离线模拟默认显示工程启动页。查看非启动页（如 135 页）须传 `navigation`，填写从启动页逐步导航到目标页的实际按钮中心坐标。例如编辑器已打开 135 页、启动页上通往该页的按钮位于 (84, 120) 时，传 `{"window_no":135,"navigation":[[84,120]],"output_name":"page135.png"}`。预览结束后工具会关闭本次模拟器。

以下坐标用于 1024×600 示例页。按检测结果替换坐标、文案和目标窗口。三个素材 ID 需替换为实际导入结果。棒图与数值地址是演示地址。趋势图使用工程中已有的资料取样索引 1，报警表使用该工程的事件或报警登录配置。

### 原生底板、分割线与时钟

生成深色或浅色画面前，先用 `get_window_properties` 核对页号、尺寸和已有底层窗口，然后调用 `update_window_properties` 设置页面。省略 `window_no` 时针对当前活动页。

```json
{"window_no": 10, "background_color": "#0B1420", "underlay_windows": [90, 91]}
```

浅色页面可用 `#F3F7FB`。底色会启用背景填充。只填写要改的字段，更新后以返回的完整属性为准。`underlay_windows` 只填工程中可选的母版编号，最多三项，从底层到顶层排列。`[]` 清空，省略则保留。EasyBuilder Pro 单独管理 4 号公共窗口时，复用已创建的普通母版窗口。新建时也可把底色、弹窗坐标和母版一起传给 `create_project_window`。

把以下对象并入同一份 `widgets` 列表，再预检和生成。先放置底板，再放置其上的文字和控件。水平线用 `height: 1`，垂直线用 `width: 1`。需要从左下向右上绘制斜线时设置 `direction: "rising"`。时钟底板沿用日期/时间模板样式。

```json
{
  "widgets": [
    {"type":"rectangle","x":0,"y":0,"width":1024,"height":54,"blob_properties":{"filled":true,"fill_color":"#192E45","border_color":"#192E45","border_width":1}},
    {"type":"ellipse","x":962,"y":72,"width":14,"height":14,"blob_properties":{"filled":true,"fill_color":"#34D399","border_color":"#34D399","border_width":1}},
    {"type":"line","x":24,"y":62,"width":976,"height":1,"blob_properties":{"line_color":"#8499AE","line_width":1,"line_style":"solid"}},
    {"type":"date_time","x":668,"y":8,"width":328,"height":38,"blob_properties":{"font":"Tahoma","font_size":18,"color":"#192E45","transparent":true,"show_weekday":false,"date_format":"YYYY-MM-DD","time_format":"HH:MM:SS"}}
  ]
}
```

### 工艺箭头、历史表、事件表与流动块

- `polygon` 使用五顶点闭合箭头，顶点随宽高缩放。可设 `filled`、`fill_color`、`border_color` 和 `border_width`。
- `history_data_display` 须关联已启用历史记录的资料取样。按实际编号设置 `sampling_index`，仅支持 1 或 2，省略时为 1。支持仿宋或黑体、12 或 18 号字，可设置网格、表头、底色及日期和时间字色。
- `configure_data_sampling` 默认仅做实时取样。明确需要保存到 HMI 时，可给每组指定唯一的 `hmi_history_folder`，以英文字母开头，限 1 至 16 位英文字母、数字或下划线。按日分文件并保留 7 天，须评估闪存写入寿命。用回执 `indices` 核实实际编号，离线模拟时核对新记录。
- `event_display` 读取工程已有的事件登录。可使用 16 或 20 号字，调整网格颜色及触发日期列是否显示。
- `flow_block` 沿先向右再向下的管路流动，宽高至少 36 像素。固定速度设 `speed`，动态速度使用顶层 `address`（`Local HMI` 的 `LW` 地址）。每个流动块只选一种速度方式。

```json
{
  "widgets": [
    {"type":"polygon","x":24,"y":78,"width":168,"height":64,"blob_properties":{"filled":true,"fill_color":"#2D8B69","border_color":"#195E48","border_width":2}},
    {"type":"flow_block","x":266,"y":78,"width":200,"height":88,"blob_properties":{"speed":12,"foreground_color":"#2D8B69","background_color":"#D7E3EA"}},
    {"type":"history_data_display","x":24,"y":206,"width":456,"height":260,"blob_properties":{"sampling_index":1,"font":"黑体","font_size":18,"show_header":true,"show_grid":true}},
    {"type":"event_display","x":514,"y":206,"width":486,"height":260,"blob_properties":{"font_size":20,"show_trigger_date":true,"grid_color":"#8299AE"}}
  ]
}
```

### 配方检视、操作记录、XY 曲线图和表格

- `recipe_view` 显示工程配方数据库中的首个配方目录。可设置字号、底色和网格开关与颜色。
- `operation_log` 查看工程已启用的操作记录。可调整字号、网格及时间列的显示和格式。
- `xy_plot` 支持一或两个通道，可设置背景、首个通道的曲线颜色、第一条参考线及固定轴限。传 `x_min`、`x_max`、`y_min`、`y_max` 时，使用首个通道的固定范围。
- `table` 是 MT8102iP 支持的原生等距表格。可设置行数、列数、填充开关和边框与网格的颜色、线宽。宽高须为网格线和单元格留出空间。

### `split_reference_image` · split.json

```json
{
  "source_image": "inputs/ref.png",
  "output_dir": "p10_assets",
  "canvas_width": 1024,
  "canvas_height": 600,
  "fit_mode": "contain",
  "coord_space": "canvas",
  "snap_edges": false,
  "include_background": false,
  "components": [
    {"name": "machine", "kind": "picture", "x": 24, "y": 74, "width": 260, "height": 194},
    {"name": "start", "kind": "bit_switch", "x": 312, "y": 146, "width": 108, "height": 42, "strip_text": true},
    {"name": "status", "kind": "bit_lamp", "x": 442, "y": 146, "width": 92, "height": 42, "strip_text": true}
  ]
}
```

### `import_picture_assets_batch` · import.json

```json
{
  "pairs": [
    {"off_png": "p10_assets/machine_off.png", "on_png": "p10_assets/machine_off.png"},
    {"off_png": "p10_assets/start_off.png", "on_png": "p10_assets/start_on.png"},
    {"off_png": "p10_assets/status_off.png", "on_png": "p10_assets/status_on.png"}
  ]
}
```

### `validate_hmi_layout` · validate.json

```json
{
  "canvas_width": 1024,
  "canvas_height": 600,
  "widgets": [
    {"type":"picture","x":24,"y":74,"width":260,"height":194,"blob_properties":{"image_asset_id":"MACHINE_ASSET_ID"}},
    {"type":"text","x":24,"y":18,"width":180,"height":36,"label":"设备运行","blob_properties":{"font":"黑体","font_size":20,"color":"#24324A"}},
    {"type":"numeric","x":312,"y":74,"width":95,"height":40,"address":"LW-100","blob_properties":{"input_enabled":false,"integer_digits":2,"decimal_places":1,"font_size":20}},
    {"type":"bit_switch","x":312,"y":146,"width":108,"height":42,"address":"LB-100","mode":"切换开关","label":"启动","blob_properties":{"image_asset_id":"START_ASSET_ID","label_color":"#FFFFFF"}},
    {"type":"bit_lamp","x":442,"y":146,"width":92,"height":42,"address":"LB-101","label":"运行","blob_properties":{"image_asset_id":"STATUS_ASSET_ID"}},
    {"type":"bar_graph","x":312,"y":214,"width":222,"height":24,"address":"LW-102","blob_properties":{"direction":"往右移动"}},
    {"type":"trend_display","x":24,"y":290,"width":472,"height":280,"blob_properties":{"show_grid":true}},
    {"type":"alarm_table","x":520,"y":290,"width":480,"height":280,"blob_properties":{"font_size":14}}
  ]
}
```

将示例 `label_color` 换成按钮实际的 `detected_text_color`。指示灯模板若没有可用的标签颜色属性，使用模板字色或按参考图布局放置独立原生 `text`。

### `generate_hmi_widgets` · generate.json

将通过预检并修正后的同一份 `widgets` 列表写入生成请求。下面是完整请求格式。

```json
{
  "window_no": 10,
  "widgets": [
    {"type":"picture","x":24,"y":74,"width":260,"height":194,"blob_properties":{"image_asset_id":"MACHINE_ASSET_ID"}},
    {"type":"text","x":24,"y":18,"width":180,"height":36,"label":"设备运行","blob_properties":{"font":"黑体","font_size":20,"color":"#24324A"}},
    {"type":"numeric","x":312,"y":74,"width":95,"height":40,"address":"LW-100","blob_properties":{"input_enabled":false,"integer_digits":2,"decimal_places":1,"font_size":20}},
    {"type":"bit_switch","x":312,"y":146,"width":108,"height":42,"address":"LB-100","mode":"切换开关","label":"启动","blob_properties":{"image_asset_id":"START_ASSET_ID","label_color":"#FFFFFF"}},
    {"type":"bit_lamp","x":442,"y":146,"width":92,"height":42,"address":"LB-101","label":"运行","blob_properties":{"image_asset_id":"STATUS_ASSET_ID"}},
    {"type":"bar_graph","x":312,"y":214,"width":222,"height":24,"address":"LW-102","blob_properties":{"direction":"往右移动"}},
    {"type":"trend_display","x":24,"y":290,"width":472,"height":280,"blob_properties":{"show_grid":true}},
    {"type":"alarm_table","x":520,"y":290,"width":480,"height":280,"blob_properties":{"font_size":14}}
  ]
}
```

深色底板上可用透明数值显示。项目选单的 `options` 依序绑定从 0 开始的寄存器值。

```json
{"window_no":10,"widgets":[
  {"type":"numeric","x":24,"y":74,"width":150,"height":40,"address":"LW-100","blob_properties":{"use_vector":false,"draw_interior":false,"draw_frame":false,"font_color":"#E2E8F0"}},
  {"type":"option_list","x":220,"y":74,"width":290,"height":42,"address":"LW-121","blob_properties":{"options":["P001 · 车架焊接","P002 · 侧板点焊","P003 · 加强筋满焊"],"font_color":"#E2E8F0","background_color":"#1E293B"}}
]}
```


### CODESYS 与欧姆龙点表

CODESYS V3 (Ethernet) 使用符号配置 XML。OMRON EtherNet/IP (NJ/NX Series) 使用 Sysmac Studio 导出的八列制表符 TXT。先将点表导入工程中对应的设备，再用 `import_plc_tags` 导入同一份点表，生成时填写工程设备名 `device` 和点位名 `tag`。结构成员使用完整路径，数组使用导出文件中的下标。大数组按范围保留，可直接填写范围内的元素。直接指定欧姆龙的 `address` 时使用属性窗口显示的完整名称，例如 `VAR://Training.Input[1]`。若原厂编辑器导入后中文显示异常，可在中文 Windows 上将 UTF-8 点表的副本另存为 GB18030 后重新导入工程。

421s 已核对两种驱动上的 BOOL 位指示灯、BOOL 位开关（可附同设备 BOOL 安全条件）、REAL 数值控件、INT／UINT／UDINT／WORD／DWORD 字指示灯和 DINT 设置字控件。同批先在当前工程核对首件。其余类型组合或当前工程中无法核实的点位通过属性窗口逐件核对。返回中的 `external_fast_count` 和 `external_dialog_count` 分别记录实际批量写入与属性窗口配置的件数。


### 多工程选择与操作结果

单开 EasyBuilder Pro 时可直接操作。多开时先用 `get_ebpro_environment` 查看 `instances` 中的工程标题和窗口句柄。在 MCP 中用 `select_ebpro_instance(hwnd=...)` 或 `select_ebpro_instance(project=...)` 按句柄或唯一工程名选择目标，仅在当前会话生效。调用 `select_ebpro_instance()` 可取消选择。

REST 调用 `POST /api/editor/select` 后保留 Cookie，或将返回的 `editor_target` 放入每次请求的 `X-Maii-Editor-Target`。单次指定句柄可用 `X-Maii-Editor-Hwnd`。两个请求头只能选一个。直连命令每次传 `--editor-target` 或 `--editor-hwnd`，便携脚本 `Invoke-MaiiTool.ps1` 对应 `-EditorTarget` 或 `-EditorHwnd`。

新建窗口返回 `created_pending_activation` 表示窗口已在工程目录中创建，当前活动页仍待确认。请先核对页号。收藏返回 `pasted_pending_position` 表示控件已落地，请按 `before_count`、`after_count` 和 `actual_bounds` 核对位置，勿重复粘贴。无法可靠读取当前包围框时该字段为 null。图片素材 ID 仅在本次服务会话内有效，重启后重新导入即可获取新 ID。

### 汇川 H3U 与西门子绝对地址点表

可用 `import_plc_tags` 导入汇川 H3U 的六列 CSV（设备、名称、地址、类型、注释、来源），支持 UTF-8、UTF-8 BOM 和 GB18030。西门子 S7-1200/S7-1500 绝对地址可用同样的 CSV，也可用含 `Logical Address` 的 TIA CSV/XLSX 或 STEP 7 SDF。生成时用当前工程中的 `device` 和点位名 `tag`，位开关可在 `properties.安全` 中引用同设备的位标签。数值控件使用点表的数据格式。

也可填写 `device` 和 `address`，例如汇川 `X0`、`Y40`、`M2000`、`D2000` 或西门子 `M0.0`、`MW10`、`DB1.DBW2`。汇川 X/Y 使用八进制，范围为 0–377。点表地址超限、位号非法或类型宽度不匹配时整表导入失败，活动点表继续可用。

汇川 H3U Ethernet 在 421s 支持 X、Y、M 默认 BOOL 位灯、M 复归型和切换开关以及 D 数值框。设备别名须为 ASCII。西门子 S7-1200/1500 绝对寻址支持 I、Q、M、DBnBit 默认位灯、M 复归型和切换开关、已标定的 MW 和 DB 数值框。S7CommPlus 符号驱动的离线导入和高速写入待验证。
