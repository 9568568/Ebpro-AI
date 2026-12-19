---
name: weintek-ai-studio
description: 在 Maii Studio 中查询 EasyBuilder Pro 控件能力、导入 PLC 点表、还原参考图、生成或修改原生 HMI 页面时使用。普通 Python 开发和无关 UI 工作无需加载。
---

# Maii Studio · EasyBuilder Pro

MCP 服务 `maii-studio` 支持 EasyBuilder Pro V6.10.02.421s 的控件、页面、两态 PNG 素材及多品牌 PLC 点表。使用 `query_ebpro_docs` 检索随源码提供的操作指引。

## 按任务选择资料

- 查询控件、地址和宏时使用 `search_ebpro_docs` 和 `read_ebpro_doc`。涉及厂商限制时查官方手册。
- 实际操作工程前用 `get_ebpro_environment` 核对编辑器实例、目标页面、已加载模板与 `blob_capabilities`。
- 外部 PLC 绑定、参考图还原和控件能力清单见[工程操作参考](references/operations.md)。
- 生成后用 `read_active_canvas` 回读核对目标、数量和坐标，列出待确认的绑定。

## 工程操作

多开 EasyBuilder Pro 时，先查看 `get_ebpro_environment` 返回的 `instances`，用 `select_ebpro_instance` 选择目标，再核对页面。选择仅对当前 MCP 会话生效。生成会替换当前剪贴板。批次出错时停止，已经放置的控件需要回读确认。已有控件改址先获取最新 object_ref，再审阅 plan_hmi_change，并用 apply_hmi_change 应用。

核对 `editor_version` 和 `editor_build_verified`，无法读取版本时不得声称已验证 421s。`fast_path_available=true` 只表示基础条件满足，各控件的实际写入方式以首件核验和执行回执为准。用 `get_window_properties` 核实目标页尺寸，不从桌面窗口或示例推测分辨率。点位冲突、数据类型或权限未知时，暂停相关绑定并列出待确认项。

**`capture_simulation_preview` 会保存工程。** 用户要求不保存时，禁止调用该工具和 `save_project`。改用 `validate_hmi_layout` 检查布局，用 `read_active_canvas` 核对已有控件。若用户只要演示图或要求先确认方案，确认前不写入工程。单独绘制的演示图不能证明控件已写入或模拟运行成功。

`clear_active_canvas` 首次调用只预览要清空的活动页。`generate_project_from_tags` 的四个目标页中只要有一页已存在，也会先返回预览。两种预览都返回 `state=confirmation_required`，尚未写入。四页均为新页时直接生成。

向用户展示工程名和待清空页 `overwrite_windows`，四页生成还要列出新建页 `create_windows`。用户明确同意后，在同一会话、同一目标上用原参数加 `confirm=true` 和本次 `confirmation_id` 再调用。确认编号 10 分钟内有效，只能使用一次。目标变化或编号失效时重新预览。四页生成逐页回读核对，失败时停止，先检查已写入的页面，勿自动重试。

## 修改已有文字、图形与控件的外观（开发版）

从同一次 `read_active_canvas` 结果按类型、位置取得最新 `object_ref`。仅传要改的字段，颜色用 `#RRGGBB`。

- `text` 用 `changes={"properties":{"文字/批注":{"color":"#165A82","font":"Arial","font_size":18,"alignment":"left","italic":false,"underline":true}}}`。`alignment` 控制多行对齐。文字颜色兼容嵌套的 `Label.Color`、`标签.颜色`。勿用于位灯或按钮标签、窗口背景及文字库。
- `rectangle` 用 `changes={"properties":{"形状":{"border_color":"#165A82","fill_color":"#EDF3F7"}}}`。原来已填充才可传 `fill_color`。`line` 用 `changes={"properties":{"形状":{"line_color":"#165A82"}}}`。
- 421s 已有位开关、位灯和数值控件的单件与批量修改用 `changes.properties.外观` 或 `changes.properties.Style`。本机、已识别的寄存器驱动与符号驱动共用真实属性窗口。原样式和修改后地址须可核实。若 `read_active_canvas` 的对象缺少 `style_guard_sha256`，跳过该对象并说明原因。每件的外观与换址、改正文或其他属性页分开计划。
- `bit_switch` 和 `bit_lamp` 的普通标签用 `changes={"properties":{"外观":{"label_color":"#165A82","label_font":"微软雅黑","label_size":16,"label_color_state_1":"#08734C","label_font_state_1":"微软雅黑","label_size_state_1":18}}}`。仅修改已启用且有可读普通正文的状态。不带后缀为状态 0，带 `_state_1` 为状态 1。
- 标准图库 Lamp - Standard 的 `bit_lamp` 图片用 `changes={"properties":{"Style":{"picture_color":"#8094A5","picture_color_state_1":"#16B77D"}}}`。无需启用标签。仅图片颜色接受 `"default"` 恢复对应状态的图库默认色。
- `numeric` 显示和输入用 `changes={"properties":{"外观":{"font_family":"Arial","font_size":18,"font_color":"#165A82"}}}`。仅改字体、整数字号和字色。操作后核对设备、地址、位控件模式、数值读写属性及数据格式。回读不符时停止并核对现场。
- 单件用 `plan_hmi_change(action="update_object", object_ref=ref, changes=changes)`，核对后用 `apply_hmi_change`。同页批量用 `plan_batch_update(items=[{"object_ref":ref,"changes":changes}])`，每批 1–100 件，不重复引用同一对象。核对各项 `before`、`after`，获授权后用 `apply_batch_update(plan_id=…, confirm=true)`，可传 `limit` 分段。
- 超时或中断先查 `get_batch_update_status(plan_id=…)`，运行中勿重发。核对原工程、画布、弹窗和已确认件数，续跑加 `resume=true`，撤回已核实修改加 `restore=true`，继续撤回同时加两项，均须原 `plan_id` 和 `confirm=true`。仅取消剩余计划用 `cancel=true`。回读画布复核文字尺寸与布局，断点不会自动保存工程。
- 批量静态文字须能确认未启用“仅作为批注”。重开工程后先确认原文件并显式选择实例。同名且画布相同的副本无法仅靠画布区分。

## 信捷 MTX XD/XL 建件与换址

- `device` 填工程设备名。确认设备类型为 `XINJE MTX XD/XL Series` 后，通用点表导入用 `driver="xd"`。检查 `warnings` 和 `unresolved_external_count`，生成时用 `tag_table` 引用返回的 `table_id`。`*-weintek.csv` 仅供本机演示。
- X10000、Y10000 和 HM0 可用 `bit_lamp`，HD0 用 `numeric`。只读数值显示用 `properties={"一般属性":{"1206":false}}`。X 只读，X/Y 采用八进制。寄存器地址不要加 `VAR://`。未核实驱动时，核对工程实例、设备名和系统参数设备列表，勿改用本机地址。
- `inspect_plc_bindings` 的 `archive_hint` 只供比对。必要时展开目录树或传入从 1 开始的 `canvas_index` 核实属性。换址使用最新的 `object_ref`，核对执行后的 `readback`。

## 外部控件与按页续建

1. 先用 `import_plc_tags` 导入 S7 绝对地址点表，确认工程设备、权限、格式、动作和限值。把同一页的静态控件和 PLC 控件放进一个请求。用 `tag` 直接绑定，多设备时明确 `device`。用 `get_ebpro_environment(types=["numeric","bit_switch"])` 查 `external_styles`。允许套用预设时，传 `auto_style=true`，对匹配的尺寸、地址区和用途自动补齐样式。保留用户指定的字段和保护条件。
2. 新建页使用已打开的空白页、原生通道和零偏移。调用 `validate_hmi_layout` 一次传整页、`tag_table`、`window_no`、每页唯一的 `checkpoint_id` 和 `prepare=true`。保留原始请求。查看 `ok`、`performance.fast_rate_percent`、`estimated_seconds` 及 `fallback_reasons`。估算不保证实际耗时。每组仍核对当前页首件。图片、文字标签库引用和安全条件不支持断点，改用常规预检。
3. 仅当预检通过且 `checkpoint.next_action=generate` 时，调用 `generate_hmi_layout(layout_id=…, background=true)`，记下 `task_id`。每隔约 1 秒用 `validate_hmi_layout(check="task", task_id=…)` 查询已确认件数、剩余件数和预计秒数。重连后也可用 `check="task", layout_id=…` 找回任务。运行期间不要切页或再次写入。完成后核对 `result.external_fast_count` 与 `result.external_dialog_count`。禁止拆成逐件循环或先放本机占位再逐件改址。
4. 用户要求停止时，调用 `generate_hmi_layout(stop_task_id=…)`，继续查询到终态。停止在安全断点生效，整组可能已完成。任务停止、失败或查无记录时，先重新确认实例和活动页。调用 `validate_hmi_layout(layout_id=…, check="progress")`。编号过期或服务、编辑器重启时，改传原始完整布局和原断点编号查询。仅在 `next_action=resume` 时按原任务加 `resume=true`，只传剩余控件会导致校验失败。`done` 直接验收，`review` 停止并核对现场。保留弹窗，勿擅自关闭、清页或重贴。
5. 写入后用 `validate_hmi_layout(layout_id=…, check="audit")` 验收。按 `audit.matched_count`、`issues` 及 `unchecked` 报告，遇到不一致先停止。查看 `audit.quality` 风险。多个页面使用同一外部点表时，收齐各页 `audit.audit_id`，用 `validate_hmi_layout(check="coverage", audit_ids=[…])` 核对漏点、同页重复和重复写入。页面改动后重新验收。单件换址以 `readback` 实读为准。即使整页专项核对通过，也不能据此忽略 `verified_objects=false` 的编辑限制。**断点不会保存工程。**
