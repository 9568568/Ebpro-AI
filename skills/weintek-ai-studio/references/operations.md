# Maii Studio 工程操作参考

## 一、点表与参考图

### 外部 PLC 点表

用 `import_plc_tags` 导入汇川 H3U 六列 CSV 或西门子绝对地址 CSV/XLSX/SDF。生成时填写工程设备名 `device`、点位名 `tag`，也可填写 `device`、`address`。汇川 X/Y 用八进制。421s 已放行汇川 X/Y/M 区默认 BOOL 位灯，首件按设备和地址区核对。西门子绝对寻址 I/Q/M/DBnBit 区的默认 BOOL 位灯也支持高速批写。其他组合通过属性弹窗，可查 `external_dialog_count` 了解逐件配置数量。

### 参考图还原

1. 调用 `detect_reference_elements`，获取编号 `B01` 到 `Bxx`、OCR 文字、`annotated_preview` 和目标画布坐标。出现数量截断提示时，提高 `max_elements` 并核对原图。
2. 对照原图和标注图理解工控业务，逐一认领全部非容器元素。用 `parent_id` 和 `child_ids` 核对内部控件。趋势图、报警表、数值区及包含多个子按钮的区域禁止整块做成静态 `picture`。
3. 顶栏、侧栏、卡片底板、圆点、分割线和时钟使用原生 `rectangle`、`ellipse`、`line` 或 `date_time`。对自定义按钮和灯调用 `split_reference_image(strip_text=True)`，保持检测时的画布宽高和 `fit_mode`，设置 `coord_space="canvas"`。保持 `include_background=False`，局部插图和纯图标用 `kind="picture"`。从按钮皮肤取得 `stripped_text_boxes` 和 `detected_text_color`，必要时用组件局部 `text_box` 限定去字范围。
4. 调用 `import_picture_assets_batch`，将 PNG 静默导入当前工程图库，取得素材 `asset_id`。
5. 用 `validate_hmi_layout` 预检完整控件列表，一次性调整文字空间、边界和控件间距。
6. 调用 `generate_hmi_widgets`，把中文正文写入原生 `text` 或控件的 `label`，支持时用 `detected_text_color` 设置 `label_color`。趋势、报警、数值、棒图和下拉框分别用 `trend_display`、`alarm_table`、`numeric`、`bar_graph` 和 `option_list`。最后调用 `read_active_canvas` 核对数量和坐标。

---

## 二、支持批量生成的 34 类控件

`bit_switch`、`bit_lamp`、`word_lamp`、`numeric`、`text`、`picture`、`function_key`、`set_word`、`ascii`、`bar_graph`、`meter`、`option_list`、`slider`、`trend_display`、`alarm_display`、`combo_button`、`alarm_table`、`pie_chart`、`rectangle`、`ellipse`、`line`、`date_time`、`polygon`、`history_data_display`、`event_display`、`flow_block`、`recipe_view`、`operation_log`、`xy_plot`、`table`、`multi_state_switch`、`direct_window`、`indirect_window`、`moving_shape`。
