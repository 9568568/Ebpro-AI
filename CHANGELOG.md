# 更新日志 · Changelog

## v1.2.0-rc.4 · 2026-12-15

Windows x64 测试版，验证基线为中文版 EasyBuilder Pro V6.10.02.421s。请完整解压到新目录，使用工程副本测试。

### 信捷 XD/XL 与点位盘点

- 修复单台 XINJE MTX XD/XL Series 设备在七列设备列表下无法识别的问题。新建与换址共用设备核验，支持 X10000、Y10000、HM0 位灯和 HD0 数值显示。设备身份有冲突或地址类型不匹配时，在写入前停止。
- 修复长页面连续盘点时目录行数可能变为零的问题。矩形只参与目录顺序核对。目录候选缺失时，提供可核对的原生地址提示，仍需逐件核实属性。
- 点表导入会提示未解析的外部地址，并说明本机演示 CSV 的用途。信捷外部点表可指定 `driver="xd"` 和工程内的设备名。

### 画面生成与验收

- 支持预检后复用布局、后台任务进度查询、断点核对和画面质量检查。恢复前核对工程、窗口和已生成控件，无法确认时停止。
- 优化已标定的西门子绝对寻址控件生成。高速路径仍需核对编辑器版本、驱动、样式及实际首件。

### English

This Windows x64 test build fixes Xinje XD/XL detection in seven-column device lists and repeated scans of long pages. Tag imports flag unresolved addresses and label local demo mappings. Layout generation adds background progress, checkpoint verification and page quality checks. Extract to a new folder and test on a project copy.

## v1.2.0-rc.3 · 2026-12-14

Windows x64 稳定性候选版。请完整解压到新目录，使用工程副本验证。无需手工补充 Python 文件。

### 便携包与环境检查

- 补齐读取 Windows 进程创建时间所需的 `win32timezone`。修复已打开工程时查询环境可能返回 HTTP 500 的问题。构建时检查内嵌模块，并由打包后的程序实际读取进程创建时间。
- `get_ebpro_environment` 和启动回执显示编辑器版本、高速通道基础条件及不可用原因。缺少依赖时提供诊断，无法核实工程身份时不继续操作。高速写入仍须匹配指定的 421s 文件、目标驱动及控件样式。
- 补充 AI 操作说明。缺少工程分辨率或遇到点位冲突时先核实。模拟预览会保存工程，要求不保存时仅做只读核对或离线示意。

### 信捷 XD/XL 设备核验

- 修复原位换址时画布设备表缺失或签名未知导致 X10000、Y10000、HM0、HD0 无法通过预检的问题。使用系统参数中的完整设备名和驱动类型补充核验，读完取消。执行前重新核对设备与目标控件，冲突时停止。
- 保留扩展 I/O 的八进制范围、输入只读和数据宽度检查。未扩大已标定的高速写入范围。

### English

The portable build now includes and tests the Windows time-zone dependency used to identify open projects. Environment checks report the editor version and fast-path prerequisites. Xinje MTX XD/XL address changes can verify the device in system settings when the canvas header lacks driver evidence. The tool checks the project again before editing. Simulation previews save the project, so use read-only checks when saving is prohibited.

## v1.2.0-rc.2 · 2026-12-14

Windows x64 候选版，验证基线为 EasyBuilder Pro V6.10.02.421s 中文版。建议先在工程副本上核对地址和写入权限。

### 外部 PLC 与点表

- 为 9 个主流寄存器驱动提供 106 份高速 JSON Profile。按驱动、地址区和数据宽度校验 1–5 位偏移。支持已标定的 X/Y 位灯、切换型位开关，以及 32 位 REAL、DINT 数值显示和设定。八进制与十六进制 I/O 分开处理。每组须在当前工程和窗口核对首件，详见[驱动矩阵](PLC_DRIVERS.md)。
- 西门子绝对寻址新增 DB1、DB2、DB10、DB100 的位灯和数值控件。指定 S7 驱动的 32 位 MW、DBW 点位按相同字节偏移使用 MD、DBDn。支持已有画面的变量预检和经确认的逐件换绑。
- 适配信捷 XINJE MTX XD/XL Series 的基本和扩展 X/Y、M、D、HM、HD。修复 X10000 误用汇川规则、HM 和 HD 误入符号标签选择框的问题。变更计划在打开属性窗口前检查地址和控件类型。
- 支持三菱 GX Works2 两列注释表。自动识别标题和表头、归一化八进制 I/O，跳过程序指针并在摘要中列出。默认只读，可按点位指定类型和权限。

### 后台合并与安全分页建页

- 静态后台合并限已核实的当前页和首件。已验证在两件只读 S7 MW 数值框的页面上合并追加 50 件同类控件。页面快照、设备表或回读不符时停止。
- 外部点表生成先检查可用页号、旧导航和设备，再按容量分页，只新增空闲页并核对跳转目标。无法核实的组合会停止，已写入内容保留。多页生成仍可能需要前台交互。

### English

This candidate includes 106 fast profiles across nine register drivers. It adds typed 32-bit displays and inputs, toggle switches, X/Y lamps and four verified Siemens DB numbers. Xinje MTX XD/XL now handles extended I/O and HM/HD registers. GX Works2 two-column comment imports default to read-only. External page generation checks devices, free page numbers and navigation before adding pages. Background merging remains limited to the verified read-only S7 MW layout.

## [v1.2.0-rc.1](https://github.com/Maii-kai/ebpro-ai-studio/releases/tag/v1.2.0-rc.1) · 2026-12-13

本次为 Windows x64 预发布版，测试基线为 EasyBuilder Pro 6.10.02.421s 中文版。请先用工程副本验证。

### 升级时需要调整

- 多开编辑器时，每个 MCP 会话独立选择实例。REST 客户端保留选窗 Cookie 或传入目标请求头。直连 CLI 使用 `--editor-target` 或 `--editor-hwnd`。
- 清空画布或按点表生成四页且涉及覆盖时，首次请求返回 `confirmation_required`。核对工程和页号并获得明确同意后，在原会话携带一次性确认编号重新请求。[调用说明](README.md#选择工程与确认覆盖)

### 在线写入和核验

- 修复 REST 和 MCP 补入空字段导致合并失效的问题。34 类原生控件中，25 类在指定属性下可分组合并。回执分别返回已确认的控件数和分组数。
- 每组回读核对当前页和之前写入的记录。四页生成增加地址、数值格式、输入权限和跳转目标检查。失败后停止后续写入，保留已放置控件。
- 历史取样可指定 HMI 保存文件夹。历史表需绑定实际返回的取样编号，当前支持 1 和 2。
- [实测结果](NIGHT_ACCEPTANCE.md)包含小批次变慢、错址停写和重开后的记录差异。未验证现场 PLC 通信。

### English

This release candidate adds session-scoped editor selection, one-time overwrite confirmation and readback after each group. Eligible controls from 25 of 34 types can be grouped on an initially empty page. REST and MCP preserve omitted fields and report the confirmed group and control counts. History displays can use the actual sampling indices returned by the editor. Review the [upgrade instructions and benchmarks](README.en.md#first-write-and-upgrade-notes) before updating clients.
