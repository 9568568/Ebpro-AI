# Ebpro-AI（归档整理版）

> 本仓库为 **Maii-kai/ebpro-ai-studio**（MIT 许可证）v1.2.0-rc.4 的归档整理版。原仓库已不可访问（2026-12-18 核查返回 404），本仓库基于 2026-12-16 审阅时保存的完整副本整理上传，保留原 `LICENSE`（Copyright (c) 2026 Maii Studio contributors）与原作者归属，**并非本仓库维护者的原创作品**。原 README 内容保留在下方，未删改原作者信息。

用途：驱动真实的威纶通 EasyBuilder Pro 生成/编辑 HMI 工程的 MCP 工具（剪贴板原生对象包 + 属性窗口自动化 + 可选 x86 原生桥 DLL），验证基线为 EasyBuilder Pro V6.10.02.421s。

**安全提醒**：本程序包含向 EasyBuilder Pro 进程注入 DLL、接管剪贴板、模拟键盘鼠标自动化的代码，属于高权限工具。请只在隔离的 Windows 机器/虚拟机上、对工程副本试用，不要在日常办公机或生产工程上直接运行。

**完整性说明**：原副本中 `templates/*.bin`、`tests/fixtures/*.zip` 等 99 个二进制文件在保存时即为 0 字节占位（原包如此），本仓库原样保留；如需这些模板/夹具的真实内容，须另行从原作者发布包获取。

---

# ebpro-ai-studio（Maii Studio · EasyBuilder Pro）

Maii Studio 是 Windows 上的威纶通 EasyBuilder Pro 工程自动化工具。它提供 PySide6 侧边栏、组件与模板库，以及由本机 REST 和 MCP 客户端共用的执行器。v1.2.0-rc.4 的编辑器验证基线是 **EasyBuilder Pro V6.10.02.421s**。本项目专注威纶通，不包含 MCGS 后端。

[English](README.en.md) · [更新日志](CHANGELOG.md) · [421s 验收数据](NIGHT_ACCEPTANCE.md)

## 试用 v1.2.0-rc.4

1. 在 Windows x64 上单独安装 EasyBuilder Pro，打开工程副本，选中要编辑的页面。
2. 准备好候选包 `Maii-Studio-v1.2.0-rc.4-win64.zip`。用 PowerShell 的 `Get-FileHash .\Maii-Studio-v1.2.0-rc.4-win64.zip -Algorithm SHA256` 与同目录的 `SHA256SUMS.txt` 比对。已发布版本见 [GitHub Releases](https://github.com/Maii-kai/ebpro-ai-studio/releases)。
3. 完整解压到新目录，双击 `01-启动MaiiAI.cmd`。保留旧版 Workspace，按新目录的配置重新接入 MCP 客户端。首次试用请先阅读[选窗与覆盖确认](#选择工程与确认覆盖)。

34 类控件中，25 类可在[指定条件](#在线写入核验)下分组合并。421s 上一次 80 件混排的 REST 生成耗时从 2.930 秒降至同一副本的 0.782 秒，另一副本复测为 0.740 秒。两件位灯的中位数从 143 毫秒增加至 162 毫秒。计时不含网络和预检。验证使用本机模拟点，未连接现场 PLC。

### 写入前检查

rc.3 已包含 `win32timezone`。打开工程后运行 `get_ebpro_environment`，先看 `environment_error`。若显示 `missing_win32timezone`，请检查是否仍在运行旧版服务，完整解压新版后从新目录重启。侧边栏显示编辑器版本和高速通道状态，悬停可查看原因。

`editor_version` 显示目标版本，`editor_build_verified` 核对运行文件，`native_bridge_available` 表示组件在位。`fast_path_available` 只说明基础条件是否满足，具体原因见 `fast_path_reason`。请用 `get_window_properties` 确认尺寸，点位有歧义时先核对。信捷 XD/XL 原位换址的补充核验见[驱动说明](PLC_DRIVERS.md#信捷-xdxl-原位换址)。

**模拟预览会保存工程。** 要求不保存时，请用 `validate_hmi_layout` 预检或 `read_active_canvas` 核对，勿调用 `save_project` 和 `capture_simulation_preview`。

## 功能

| 场景 | 能力 |
| --- | --- |
| 生成与修改画面 | 34 类原生控件、页面管理、布局预检、选区收藏、在原位更新已有对象 |
| 工程核对 | 画布回读、模拟截图、当前工程和窗口选择 |
| 工程数据 | 多语言标签、资料取样、事件报警、宏、PLC 点表导入与绑定 |
| 材料与组件 | PNG、两态图片、组件库和自定义收藏 |
| 客户端 | 桌面侧边栏、本机 FastAPI、FastMCP SSE、stdio 入口 |

## PLC 点表与高速写入

本版新增 **素材库 → PLC**，分别进入「新增外部画面」和「核对 / 换绑已有画面」。先从「+」导入表格，再选择工程并预览。点表生成默认使用 `external_pages_only`，不会静默改为本机演示。旧工程目录、设备或导航无法核实时停止。见[外部驱动矩阵和使用限制](PLC_DRIVERS.md)。

先在 EasyBuilder Pro 配置设备。符号驱动须先向对应的工程设备导入相同的标签。使用 `import_plc_tags` 导入点表，生成时填写 `device`（工程内名称）与 `tag`（点位名称），或直接填写 `device` 与 `address`。

| 设备 | 点表 | 421s 已验证的高速组合 |
| --- | --- | --- |
| Beckhoff TwinCAT Free Tag Names | TwinCAT TPY | BOOL 位灯和位开关，可附同设备位安全条件。已校准的 INT、DINT、REAL 数值、字灯与设置字组合 |
| 普通 MODBUS TCP/IP | 通用 CSV、TSV 或 XLSX | 0x 位灯和位开关，可附同设备位安全条件。4x 字灯和设置字。按已校准格式使用 3x/4x 数值 |
| CODESYS V3 (Ethernet) | 符号配置 XML | BOOL 位灯和位开关，可附同设备 BOOL 安全条件。REAL 数值，INT/UINT/UDINT/WORD/DWORD 字灯，DINT 设置字 |
| OMRON EtherNet/IP NJ/NX | Sysmac Studio 八列制表符 TXT | BOOL 位灯和位开关，可附同设备 BOOL 安全条件。REAL 数值，INT/UINT/UDINT/WORD/DWORD 字灯，DINT 设置字 |
| Inovance H3U Series (Ethernet) | 六列 CSV | 默认 BOOL 位灯在 X、Y、M 区。X/Y 使用八进制，范围 0–377。M 复归型和切换开关，D 数值显示与设定 |
| 汇川 H5U Series (Ethernet) | 通用点表 | UB 默认位灯、UB 复归型和切换开关，UW 数值显示与设定。M、D 仅预览 |
| 三菱 FX3U、QJ71E71，台达 DVP，信捷 XC | 通用点表、FX3U 的 GX Works2 注释表 | X/Y/M 位灯，M 复归型和切换开关，D 数值显示与设定。Q 的 X/Y 为十六进制，另外三种为八进制 |
| XINJE MTX XD/XL Series | 通用点表，驱动 `xd` | X/Y（含 X10000、Y10000）、M、HM 位灯，Y、M、HM 复归型和切换开关，D、HD 数值显示与设定。XC 和其他 XD 驱动不能套用 |
| Siemens S7-1200/S7-1500 (Ethernet) 绝对寻址 | 六列 CSV、含 Logical Address 的 TIA CSV/XLSX、STEP 7 SDF | 默认 BOOL 位灯在 I、Q、M、DBnBit 区。另支持 M 复归型和切换开关，MW 与 DB1、2、10、100 的 DBW 偶偏移数值显示与设定 |
| 本机 HMI | 通用 CSV、TSV 或 XLSX | 使用本机 LB/LW 等已标定模板 |

六列 CSV 的列名为 `设备,名称,地址,类型,注释,来源`，支持 UTF-8、UTF-8 BOM 和 GB18030。通用示例地址可用 `Y40`、`D2000`、`M0.0`、`MW10` 或 `DB1.DBW2`。标签的地址、访问权限和类型随驱动校验。

信捷 MTX XD/XL 点表请传 `driver="xd"` 和实际设备名。导入后检查 `warnings` 与 `unresolved_external_count`，用 `table_id` 绑定外部点位。`*-weintek.csv` 仅供本机演示。检查已有控件时，若目录缺项，可参考 `archive_hint`，再用 `canvas_index` 核对属性。详见[设备核验](PLC_DRIVERS.md#信捷-xdxl-原位换址)。

`external_pages_only` 在自建空白、占号工程验证了 S7 多页新增，也在同一占号副本中联测了 TwinCAT、CODESYS V3、欧姆龙 NJ/NX 各两件 BOOL 位灯。三份工程均已保存重开并离线编译，均为 0 错误。需要可核实的旧导航与设备信息，默认键盘等未识别对象可能阻断生成。

GX Works2 两列注释 CSV 可带单列标题，使用制表符与双引号。导入默认只读，自动归一八进制 I/O 并在摘要列出已跳过的 P 指针。可按地址传 `gx_overrides` 指定 REAL、DINT 或 RW。参见[模拟表](tests/fixtures/gxworks2_comments.csv)。

106 份规则覆盖 9 个寄存器驱动。默认组合使用 144×39、ASCII 别名和已验证地址。默认开关不带内嵌标签。标准数值框支持 16 位有符号整数、REAL 和 DINT，零小数，可写范围固定为 0–9999。明确指定驱动 `s7` 时，MW 和 DBW 的 32 位点位使用 MD、DBDn，字节偏移不变。普通一基 MODBUS TCP 新增 4x REAL/DINT 和 0x 切换开关。XD/XL 在 421s 实测 X-10000 可回读和编译，未验证现场硬件上限。详见[驱动与样式限制](PLC_DRIVERS.md)。多页生成仍可能需要前台交互。

高速路径先在当前工程和窗口核对首件。支持的其他组合可走属性窗口。未经标定的外部 `blob_properties`、无法核实的驱动或地址区会被拦截。汇川 H3U 高速位灯需要 ASCII 设备别名。结果中 `external_fast_count` 与 `external_dialog_count` 分别统计写入路径。S7CommPlus 符号驱动的离线点表导入和高速组合尚未标定。

### 开发版的 S7 样式与断点续建

中文 421s 已验证 9 种样式，附在 8 份 S7 规则内。用 `get_ebpro_environment(types=["numeric","bit_switch"])` 查询 `external_styles`。点表绑定时可选 `auto_style=true`，仅在尺寸、类型、权限、限值和动作相符时补齐样式。每组仍核实当前页首件。

**同页布局只传一次。** 在已打开的空白页，用 `validate_hmi_layout` 提交整页控件、`tag_table`、`window_no`、新 `checkpoint_id` 和 `prepare=true`。查看预检结果、预计高速率和耗时区间。通过且 `next_action=generate` 时，调用 `generate_hmi_layout(layout_id=…, background=true)`，用 `validate_hmi_layout(check="task", task_id=…)` 查询进度和预计剩余时间。断线可凭 `layout_id` 找回任务。用 `generate_hmi_layout(stop_task_id=…)` 请求在安全断点停止。确认任务已停止或失败后用 `validate_hmi_layout` 的 `check="progress"` 查断点，完成后用 `check="audit"` 逐件验收。逐页查看 `audit.quality`，用 `check="coverage"` 和 `audit_ids` 汇总同一外部点表的覆盖情况。短编号仅在当前服务内有效，保留原请求用于重启后恢复。[按页续建与验收](PLC_DRIVERS.md#按页续建)说明参数、限制与返回值。断点不会保存工程。

421s 的真实 MCP 客户端测试覆盖 4 页、346 件控件、64 个不同点位和 16 个导航目标。84 个 PLC 控件中，71 个高速写入，13 个通过属性窗口核对首件。重开后再次逐件核对，离线编译 0 错误、0 注意。混排页的通用回读仍可能返回 `verified_objects=false`。专项验收只覆盖请求中可核实的字段，未覆盖的项目列在 `unchecked`。单件换址以 `readback` 实读结果为准。

### 西门子变量关联预检

桌面端打开 **素材库 → + → 西门子变量关联**。选择绝对地址或符号路径，导入点表，核对工程、活动页号和设备别名，再点 **预检当前页**。可按点位名、地址、路径和注释搜索。预检和选点不写工程。对已核实的绝对寻址位灯、位开关和数值框，可勾选后复核新旧地址，单独确认才会逐件换绑。详见[桌面端操作](SIEMENS_BINDINGS.md#在桌面端核对现有画面)。

本版已为本机名为 `Local HMI` 的 421s 工程补齐 I、Q、M、DBnBit 四区默认 BOOL 位灯的批量新建校准。每个区仍需核对首件。八件对照试验中，四件使用属性窗口，四件通过高速路径写入，保存重开后与全属性窗口组逐件一致。见[新建位灯验收记录](SIEMENS_BINDINGS.md#6-批量新建位灯的对照试验)。

本版提供 `preview_s7_bindings`。导入点表后，可以提交控件需求，也可以指定工程名和活动页号对照已有画面。预检列出匹配依据、歧义、类型、权限和重叠写入目标，不修改控件。仅凭点表无法确认工程内已配置该设备或变量。详见[西门子点表和预检示例](SIEMENS_BINDINGS.md)。已发布的 v1.2.0-rc.1 便携包不含此接口。

没有名称或文字的位灯也能核对现有点位。活动页预检对已核实的同设备 S7 绝对寻址控件，按现有地址反查点表，在 `current_point` 显示当前点位名、原始 PLC 地址、注释和权限。改绑候选单独列出。详见[核对当前点位](SIEMENS_BINDINGS.md#按现有地址反查点位)。

421s 支持[核对位开关](SIEMENS_BINDINGS.md#核对位开关)。默认“设为 ON”（空描述）与复归型（有效单行描述）可从 LB 转 M，或从 M 转同设备 M、Q、DBnBit。可写控件须在点表明确标注 `RW`，仅支持读写共用地址、无联锁的已标定样式。

PLC 地址调整后，可[对照新旧点表](SIEMENS_BINDINGS.md#对照新旧点表)，按旧地址追溯同名点位，核实地址复用、权限及注释变化。筛选并勾选变化项后需重新预检，工具不会自动换绑。桌面端确认换绑后，可在素材库查看逐件进度或停止后续换绑。

对结构体和数组，可用[通用符号点表示例](tests/fixtures/s7_symbol_paths.csv)测试只读预检。完整路径按名称和下标分段展示。仅匹配到 `Running` 这样的末级成员名时，列出所属路径供人工核对。S7CommPlus 驱动导入与原位写入尚未验证。

本版的 `plan_s7_rebind` 支持完整 `object_ref` 或[页面快照和画布序号](SIEMENS_BINDINGS.md#用快照和画布序号制定计划)。16 位有符号只读数值框已覆盖 IW、MW、QW、DBn，启用输入仅覆盖 MW、DBn。无符号只读限 MW，浮点只读限已有 MD 同区换绑。数值框仅允许偶数字节偏移，具体来源和限制见[换绑矩阵](SIEMENS_BINDINGS.md#5-在独立测试副本上核对换绑计划)。通过真实属性窗口逐件执行，需单独确认。高速写入范围不变，未连接现场 PLC。

## 修改已有文字、图形与控件的外观（开发版）

用 `read_active_canvas` 按类型和位置定位对象，取同一次读取返回的 `object_ref`。下表给出每项的 `changes` 示例，只传需要改的字段。

| 对象 | `changes` 示例 |
|---|---|
| 普通静态文字 `text` | `{"properties":{"文字/批注":{"color":"#165A82","font":"Arial","font_size":18,"alignment":"left","italic":false,"underline":true}}}` |
| 矩形 `rectangle` | `{"properties":{"形状":{"border_color":"#165A82","fill_color":"#EDF3F7"}}}` |
| 线条 `line` | `{"properties":{"形状":{"line_color":"#165A82"}}}` |
| 位开关 `bit_switch` 或位灯 `bit_lamp` 的普通标签 | `{"properties":{"外观":{"label_color":"#165A82","label_font":"微软雅黑","label_size":16,"label_color_state_1":"#08734C","label_font_state_1":"微软雅黑","label_size_state_1":18}}}` |
| 位灯 `bit_lamp` 的标准图库图片 Lamp - Standard | `{"properties":{"Style":{"picture_color":"#8094A5","picture_color_state_1":"#16B77D"}}}` |
| 数值显示或数值输入 `numeric` | `{"properties":{"外观":{"font_family":"Arial","font_size":18,"font_color":"#165A82"}}}` |

矩形原本已填充时才可改 `fill_color`。静态文字的 `alignment` 控制多行对齐，文字颜色兼容嵌套字段 `Label.Color`、`标签.颜色`。这些静态文字字段不适用于控件标签、窗口背景及文字库。

421s 开发版中，已有位开关、位灯和数值控件的单件与批量修改都使用 `changes.properties.外观`，也可写成 `changes.properties.Style`。本机、已识别的寄存器驱动与符号驱动共用真实属性窗口。仅当原样式可核实且修改后地址可回读时，画布记录才会提供 `style_guard_sha256`。缺少该字段时不要尝试修改外观。计划中只传对象引用与所需外观，换址、改正文或其他属性页单独处理。

- 位控件字段不带后缀时作用于状态 0，带 `_state_1` 时作用于状态 1。标签须已启用，且能读到对应状态的普通文字。修改标准位灯图片颜色不需要文字标签。仅图片颜色接受 `"default"`，用于恢复该状态的图库默认色。
- 数值控件只支持字体、整数字号和字色。底色、边框色不在可写范围内。修改后核对设备、地址、模式，以及数值控件的读写属性和数据格式。遇到回读不符立即停止并核对现场。

- 单件修改用 `plan_hmi_change(action="update_object", object_ref=ref, changes=changes)`。核对计划后调用 `apply_hmi_change`。
- 同页批量修改用 `plan_batch_update(items=[{"object_ref":ref,"changes":changes}])`。每批 1–100 件，每个对象只传一次。核对各项的 `before` 和 `after`，再用 `apply_batch_update(plan_id=…, confirm=true)` 执行。可传 `limit` 分段。
- 中断或超时先查 `get_batch_update_status(plan_id=…)`。运行中不要重发。核对原工程、画布、弹窗与已确认件数后，续跑加 `resume=true`，撤回已核实的修改加 `restore=true`，继续撤回同时加两项。都使用原 `plan_id` 和 `confirm=true`。仅取消剩余计划用 `cancel=true`，已完成的修改会保留。

批量静态文字须能确认未勾选“仅作为批注”。操作后重新读取画布，检查文字自动调整宽高后的间距。断点由当前 Windows 用户加密保存，超过 30 天未更新的记录会在下次规划时清理。工程仍需另行保存。重开后请先确认原工程文件并显式选择实例，同名且内容相同的副本无法仅凭画布区分。

## 从源码运行

要求 Windows 10/11、Python 3.10 或以上，以及独立安装的 EasyBuilder Pro。在仓库根目录运行：

```powershell
git clone https://github.com/Maii-kai/ebpro-ai-studio.git
cd ebpro-ai-studio
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

先在 EasyBuilder Pro 打开工程副本并选择页面。如果 Maii 找不到编辑器，添加安装目录到 PATH 或设置 `WEINTEK_EBPRO_EXE` 指向实际安装的可执行文件。

### MCP 和 REST

SSE 默认为 `http://127.0.0.1:18888/mcp/`，REST 使用同一端口。首次启动会在运行目录生成访问密钥。源码模式默认位置为 `.local/api_key.txt`。SSE、SSE 消息 POST 和 REST 都需要 `X-API-Key`。支持环境变量 `MAII_PORT`、`MAII_RUNTIME_DIR` 和 `MAII_WORKSPACE_DIR`。stdio 客户端使用本地运行目录的密钥。

在支持 stdio 的客户端为本仓库设置工作目录。下面的 `command` 使用 PowerShell；如果客户端没有 `cwd` 选项，请在客户端中选择本仓库作为工作目录，或改为本机的 Python 和脚本路径。

```json
{
  "mcpServers": {
    "maii-studio": {
      "command": "powershell.exe",
      "args": ["-NoProfile", "-Command", "& ./.venv/Scripts/python.exe mcp_cli.py --stdio-bridge"]
    }
  }
}
```

查看工具可用 `.\.venv\Scripts\python.exe mcp_cli.py --list-tools`。首次生成推荐按 `get_ebpro_environment`、`validate_hmi_layout`、`generate_hmi_layout`、`read_active_canvas` 的顺序操作。粘贴和回读会替换当前剪贴板。

默认 `full` 列出 35 个工具。给 `--list-tools` 或 `--stdio-bridge` 加 `--tool-profile core` 可只列出 16 个常用工具。参数优先于环境变量 `MAII_MCP_PROFILE=core|full`。两者均省略时，stdio 沿用服务档位。精简档仍支持按名称直接调用隐藏工具，鉴权与确认要求不变。便携包在 Maii 未运行时双击 `03-启动MaiiAI-core.cmd` 即可启用精简档。

参阅 [DeepSeek 与通用模型推荐工作流](packaging/deepseek-folder/Docs/推荐工作流提示词.txt)。点表建页用 `import_plc_tags` 和 `generate_project_from_tags`。存量页先用 `read_active_canvas` 和 `inspect_plc_bindings`。遇到 `503` 或 `needs_review` 应停止操作并询问用户。

`get_ebpro_environment` 和 `/api/status` 返回 `service_pid`、服务与目标编辑器的提升状态及权限不匹配提示。模态状态未知时，`has_modal_dialog` 为 `null`，失败详情在 `modal_check_error`。使用 `--ensure-running` 时可通过 `service_pid` 核对服务进程，通过 `windows_error` 排查窗口读取。

CLI 直连命令失败时会以非零退出码返回 JSON 错误回执，stdout 和 stderr 各写一份。只需要采集其中一个流。MCP stdio 的 stdout 承载 JSON-RPC。

### 选择工程与确认覆盖

单开 EasyBuilder Pro 时可直接操作。多开时先用 `get_ebpro_environment` 查看 `instances` 中的工程标题和窗口句柄。在 MCP 中用 `select_ebpro_instance(hwnd=...)` 或 `select_ebpro_instance(project=...)` 按句柄或唯一工程名选择目标，仅在当前会话生效。调用 `select_ebpro_instance()` 可取消选择。

REST 调用 `POST /api/editor/select` 后保留 Cookie，或将返回的 `editor_target` 放入每次请求的 `X-Maii-Editor-Target`。单次指定句柄可用 `X-Maii-Editor-Hwnd`。两个请求头只能选一个。直连命令每次传 `--editor-target` 或 `--editor-hwnd`，便携脚本 `Invoke-MaiiTool.ps1` 对应 `-EditorTarget` 或 `-EditorHwnd`。

`clear_active_canvas` 首次调用只预览要清空的活动页。`generate_project_from_tags` 的四个目标页中只要有一页已存在，也会先返回预览。两种预览都返回 `state=confirmation_required`，尚未写入。四页均为新页时直接生成。

向用户展示工程名和待清空页 `overwrite_windows`，四页生成还要列出新建页 `create_windows`。用户明确同意后，在同一会话、同一目标上用原参数加 `confirm=true` 和本次 `confirmation_id` 再调用。确认编号 10 分钟内有效，只能使用一次。目标变化或编号失效时重新预览。四页生成逐页回读核对，失败时停止，先检查已写入的页面，勿自动重试。

多客户端共用服务时，各自使用独立的 MCP 会话、Cookie 或 `editor_target`。无状态请求仅凭窗口句柄无法区分调用方，请勿共享确认编号。便携脚本对选窗、清页和四页生成默认只输出回执，如需留存请指定 `-OutFile`。

确认同时绑定目标页的控件内容。四页生成会临时切换到待覆盖页读取控件，再切回原页。原生组件不可用时，回读可能替换系统剪贴板。若无法可靠取得控件记录（例如无原生组件且空页复制超时），停止覆盖。预览后请勿编辑工程，控件变化时须重新预览。此检查无法锁定编辑器中的手工操作。

### 在线写入核验

421s 上，`place_widgets` 指定当前活动空页的 `window_no`、基准和级联偏移均为零、整批为 2 至 1000 件时，可按每组最多 40 件进行原生多选写入。以下组合可在同一页混排。

REST `/api/generate` 和 MCP `generate_hmi_layout` 也需指定 `window_no`，组件展开后每次请求最多 500 件。未设置的可选字段直接省略。显式空文字可能启用空白标签，不能代表省略。回执中 `local_selection_count` 是通过整页回读的本机多选控件数，`local_selection_batches` 是确认的分组数，含末组只剩一件的情况。未使用多选时省略这两个字段。`mode=native` 还包括逐件原生写入。外部设备与文字标签另查各自计数，二者可能重叠。

| 控件 | 多选写入支持范围 |
| --- | --- |
| 本机 LB 位灯 | 默认样式，指定 `address` |
| 本机 LB 位开关 | `mode` 为复归型、切换开关、设为 ON 或设为 OFF，可附 `label` |
| 本机 LW 数值 | `input_enabled` 控制输入权限，`data_format` 支持 16 位和 32 位有符号、无符号整数及 32 位浮点 |
| 静态文字 | 指定 `label`，可选 `align_in_box`、`font_size` 和 `color`。已补测 15、17、25 号字，未识别字号沿用普通路径 |
| 功能键 | `mode` 为切换基本窗口，`blob_properties.window_no` 指定目标，可附 `label` |
| 矩形、椭圆、直线、多边形 | 使用已标定的绘图属性。单像素宽或高的直线单独处理，多边形限五顶点箭头 |
| 图片 | 当前工程已登记的两帧素材，可选 `frame`。一段可用两组素材，第三组另起一段。发送前复核工程和帧引用 |
| 多状态指示灯、多状态切换开关、滑动开关、项目选单、ASCII | 显式指定本机 `LW-n`，其余采用默认模板。项目选单使用模板自带的两项 |
| 多状态设置 | 默认模板，或本机 `LW-n` 搭配 `mode="写入常数"`、`blob_properties.value` 为 0–65535 的整数，可附 `label`。仅支持默认或显式 `16-bit Unsigned` 格式的常数合并 |
| 组合按钮 | 默认模板。复杂动作列表仍需单独配置 |
| 直接窗口 | 本机 `LB-n` 和显式 `blob_properties.window_no`，目标须为可嵌入窗口。支持 ON 或 OFF 触发及 `show_control_bar` |
| 间接窗口 | 本机 `LW-n`，可选 `show_control_bar` |
| 表针 | 本机 `LW-n`，默认样式，正方形 |
| 移动图形 | 本机 `LW-n`，默认单状态或同时设置 `state_count=3` 和 `use_vector=true` |
| 流动块 | 先向右再向下，宽高均至少 36 像素。固定速度 `speed` 或动态速度 `LW-0` 至 `LW-9999` 二选一，支持反向和前背景色 |
| 报警条、报警显示表格 | 默认样式、透明背景、日期 `MM/DD/YY` 或 `DD/MM/YY`、时间 `HH:MM:SS` 或 `HH:MM`。报警条支持速度和平滑滚动，报警显示表格支持按优先等级或发生次数排序。仅放置显示控件，事件登录由工程另行配置 |
| 事件显示 | 即时模式。字号 16 或 20，支持显示触发日期、显示网格及设置网格色。使用工程已有的事件登录 |

初始空页允许分段。连续至少两件符合条件的控件按原顺序合并，遇到未覆盖的控件、属性、`label_tag` 或外部设备时保留原有路径。下一段开始前确认工程、页号、控件数及前段记录。初始非空页沿用原有写入方式。

棒图、圆饼图、日期时间和普通表格的连续回读存在变化。趋势图、XY 图和自定义选项的项目选单存在未标定的嵌套记录。遇到上述控件时从该件开始沿用普通路径，避免用不确定的记录核对后续多选。实测数据见[夜间验收](NIGHT_ACCEPTANCE.md)。

每组写入后立即回读整页，核对本组与先前各组的记录。静态文字按编辑器实际字形尺寸核对。组合按钮额外检查两次连续回读。未确认分组不计入 `paste_index`，请先检查画布，勿按计数直接重试。详见[默认位灯](ONLINE_ACCEPTANCE.md#第三轮原生写入和回读)、[混合控件](ONLINE_ACCEPTANCE.md#第四轮混合控件写入)和[分段写入实测](ONLINE_ACCEPTANCE.md#第五轮分段写入)。

四页生成按控件类型和矩形匹配回读对象，另核对位灯、位开关和数值的设备及地址、开关动作、数值格式和输入权限、基本窗口跳转。趋势图和报警表比对完整控件记录。启用子系统配置时，还要核对编辑器导出的取样和事件记录及索引。关闭子系统配置时需要自行确认已有配置。

核验失败停止后续写入，保留已放置的控件。属性错误回执中 `verification=mismatch` 表示不一致，`unverified` 表示未读到所需属性。结合 `window_no`、`widget_type`、`x`、`y`、`field`、`expected` 和 `observed` 排查。四页点表生成会将外部点位映射到本机地址。直接绑定外部 PLC 的高速批次按组回读设备和地址，首件仍走属性窗口校准。编辑器回读和离线模拟均不能证明现场通讯正常。

### 历史数据显示与取样

421s 的历史表要求相应取样组已启用历史记录。只配置实时取样会导致历史表编译失败。以下是向空取样表调用 `configure_data_sampling` 的本机离线示例。

```json
{"groups":[
  {"description":"Local demo A","address":"LW-7220","interval_seconds":1,"channels":[{"name":"VALUE A","format":"16-bit Unsigned"}],"hmi_history_folder":"Maii_421_ATest01"},
  {"description":"Local demo B","address":"LW-7222","interval_seconds":1,"channels":[{"name":"VALUE B","format":"16-bit Unsigned"}],"hmi_history_folder":"Maii_421_BTest01"}
]}
```

- 默认仅做实时取样。显式指定 `hmi_history_folder` 才配置保存到 HMI，按日分文件，保留 7 天。文件夹名为 1 至 16 位英文字母、数字或下划线，字母开头，排除保留名。组间及与已有配置重名时停止，比较时忽略大小写。示例的 1 秒周期仅用于离线模拟，实际项目须评估闪存寿命和存储空间。
- 追加后检查回执 `write_status` 和 `indices`。按返回的实际编号指定 `history_data_display` 的 `blob_properties.sampling_index`，当前仅支持 1、2。已有分组会占用编号，若实际编号超出范围，停止放置历史表并检查工程配置，避免误绑到其他组。
- 画布回读可核对已标定历史表的索引、字体、字号、网格、表头和颜色。索引不代表取样配置仍然有效。请在离线模拟中分别改变两组本机值，核对各表新增记录。

### 构建可选的 x86 编辑器组件

安装 Visual Studio Build Tools 的 C/C++ x86/x64 工具和 Windows SDK。在仓库根目录执行 `.\native\build_ebpro_x86.ps1`。脚本编译并验证两个编辑器组件。源码模式在 `native/` 查找两件组件。缺少组件或当前编辑器不适用时，执行器使用 Windows 剪贴板和属性窗口。

便携包可用 `.\.venv\Scripts\python.exe -m pip install pyinstaller` 安装构建依赖，再执行 `.\packaging\build_deepseek_bundle.ps1`，在 `dist/` 生成完整 ZIP。脚本支持不含编辑器组件的构建，并检查便携包中的本地路径和运行配置。

## 贡献

改动前先读 [AGENTS.md](AGENTS.md)。测试用通用虚构点位和空白工程，自定义模板需用实际编辑器采样并校准。运行 `.\.venv\Scripts\python.exe -m unittest discover -s tests`。提交界面或高速写入变更时，请附编辑器版本和能公开共享的复现说明。

本项目采用 [MIT License](LICENSE)。它由社区维护，与 Weintek／威纶通无官方隶属关系。EasyBuilder Pro 需从厂商获取，相关标识归各权利人所有。参见 [第三方声明](THIRD_PARTY_NOTICES.md)。
