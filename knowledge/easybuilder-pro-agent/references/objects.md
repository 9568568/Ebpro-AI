# EasyBuilder Pro 中文控件索引

## Maii 已验证的控件

以下类型可按名称查询当前可用字段和枚举，例如 get_ebpro_environment(types=["numeric"])。具体能力取决于当前可用模板和工程机型。

### 数值输入、数值显示 · Numeric · `numeric`

输入使用 input_enabled=true，只读显示使用 false。

### 字符串输入与显示 · ASCII · `ascii`

用 word_count 配置字数容量。

### 位状态灯、位指示灯 · Bit Lamp · `bit_lamp`

绑定本机位地址，显示开关状态。

### 位开关 · Toggle Switch · `bit_switch`

将操作按钮绑定本机位地址。

### 多状态指示灯 · Word Lamp · `word_lamp`

按字值显示状态。

### 多状态开关 · Multi-State Switch · `multi_state_switch`

使用字地址切换状态。

### 字设定 · Set Word · `set_word`

把常数或步进值写入字地址。

### 功能键、导航键 · Function Key · `function_key`

跨页导航须指定已有目标窗口。

### 组合按钮 · Combo Button · `combo_button`

创建组合操作按钮。

### 下拉选择 · Option List · `option_list`

在 options 中提供选项文本。

### 滑动输入 · Slider · `slider`

按滑动位置输入数值。

### 棒图 · Bar Graph · `bar_graph`

用条形长度显示过程量。

### 仪表 · Meter Display · `meter`

用表盘展示测量值。

### 饼图 · Pie Chart · `pie_chart`

用扇区呈现数据。

### 趋势图 · Trend Display · `trend_display`

关联已配置的资料取样。

### 历史数据显示 · History Data Display · `history_data_display`

显示取样历史值。

### 报警显示 · Alarm Display · `alarm_display`

显示报警消息。

### 报警表 · Alarm Table · `alarm_table`

按表格显示报警记录。

### 事件显示 · Event Display · `event_display`

展示事件记录。

### 操作记录 · Operation Log · `operation_log`

显示操作日志。

### 二维曲线 · XY Plot · `xy_plot`

显示两组数值的关系。

### 配方视图 · Recipe View · `recipe_view`

展示配方记录。

### 流动块 · Flow Block · `flow_block`

表现流动方向。

### 数据表格 · Table · `table`

创建行列布局。

### 直接窗口 · Direct Window · `direct_window`

按位状态显示指定页面。

### 间接窗口 · Indirect Window · `indirect_window`

依据字值选择显示的页面。

### 移动图形 · Moving Shape · `moving_shape`

由字地址控制图形状态。

### 日期时间、时钟 · Date/Time · `date_time`

按设置显示日期或时间。

### 静态文字 · Text · `text`

使用 label 写入正文。

### 图片 · Picture · `picture`

使用本工程导入后返回的 image_asset_id。

### 矩形 · Rectangle · `rectangle`

用于底板与卡片。

### 直线、分隔线 · Line · `line`

绘制水平或垂直分隔线。

### 椭圆 · Ellipse · `ellipse`

用于圆形与椭圆图形。

### 多边形 · Polygon · `polygon`

绘制箭头等几何图形。

## 可执行区块示例

examples/blocks/ 下有六个单页请求，可分别传给 validate_hmi_layout。four_pages.json 按窗口列出四个请求。先准备 10–13 号窗口，再为每项选择对应窗口、预检并生成。

## 手册可查

其他控件与属性可查阅[威纶通 EasyBuilder Pro 官方资料](https://www.weintek.com/globalw/Download/Download.aspx)。在 Maii 中以当前模板和工具返回的属性能力为准。
