# 公开测试夹具

这些文件是 EasyBuilder Pro 的控件剪贴板记录和测试工作簿。样本用于回归校验，包含通用演示设备名和点位。几何复核文件为模板的第二份独立采样。

## 421s 非标控件回读

`421s_nonstandard.zip` 保存模拟工程第 49 页的三对归档。复制标识与来源窗口字段已清零。每页有六个数值框、一个位灯和一个位开关，包含 FX3U 或 XD/XL 与 S7 DB50，覆盖中英文描述、非默认尺寸、小数位、输入限值、通知位和外观修改。修改后保存重开，逐件核对属性与原生记录。仅用于回读回归，不能用于高速生成。

其中 `fx-auxiliary` 一对来自 FX3U 复杂绑定副本。第 1 件主读 D-100、独立写 D-200、通知 M-12，和第 6 件位开关共用 M-10 互锁。第 2 件的动态下限与上限为 D-300 和 D-301。编辑后仅改变这三件的外观与主偏移，附加绑定保持不变。

## 421s 西门子外部控件样式

`421s_s7_styles.zip` 收录两个独立模拟工程中 9 组单件样本，共 18 件。每件均使用虚构设备 BenchS7，复制标识与来源窗口字段已清零。仅保留控件归档，不含工程、编译结果或点表原件。两个副本均保存、重开并离线编译，结果均为 0 错误、0 注意，未连接 PLC。

`test_plc_styled.py` 核对样本 SHA-256、双向编码、保护字段和首件作用域。样式包括 213×60 的 INT 显示、121×40 的 INT、DINT、REAL 显示、216×57 的三类设定，以及 192×58 的复归型和切换开关。只授权已登记的完整字段组合。

## GX Works2 两列注释

`gxworks2_comments.csv` 是手写的虚构表，带单列标题、双引号、制表符、18 个模拟点位及 P0、P1 两个程序指针。测试在内存中转为 UTF-8、带 BOM 的 UTF-8 和 GB18030，覆盖八进制归一化、只读默认值、覆盖参数与跳过摘要。

## 421s 外部变量直写

`421s_plc_baton4.zip` 包含 9 组各 2 份独立副本保存重开后的原生页及 `controls.json`。已清零计时和来源 HWND。索引记录首件位置、目标地址、控件位置及编译结果。`test_plc_baton4.py` 用首件重新编码并逐件比对 106 个规则的正文。原有 MW 只读首件的第二个偏移还需对照 `421s_plc_profile_mw.zip`。范围仅限记录的签名、外观、动作与格式，未连接 PLC。18 份副本共包含 671 件追加控件，离线编译均为 0 错误、1 注意。复查 WideJ0 的提示为底板窗口 78 邮件功能尚未启用。

`421s_plc_word_candidates.zip` 仅供候选回放。两份自建副本 DemoWordA、DemoWordC 各含两个原有只读 MW 数值框以及真实属性窗创建的 BenchH3U D 与 BenchMB 4x 只读 INT16，偏移分别为 20、84。另有 DemoWordC 盲测 124 后及重开后的六件页，已清零计时与来源窗口标识。八个模拟外部设备用于检验驱动签名隔离。只有一份追加结果，未通过双副本离线编译门槛，不能据此登记规则。

`421s_plc_profile_mw.zip` 来自两份独立自建副本。DemoA 和 DemoB 的 `.bin` 是真实属性窗生成的 BenchS7 只读 MW-20 和 MW-84 单件，`.verify.page` 是分别追加 MW-124、保存重开后再次回读的两件页。两份离线编译均 0 错误、1 注意。夹具清零了复制计时与来源窗口标识，控件正文未改。该夹具不证明可写数值框、其他驱动或任意外观。

以下为第三轮 421s 独立自建副本。归档统一清零复制计时和来源 HWND，控件正文、设备签名与图层保留。前五组先由属性窗采 20、84 两个偏移，再对 124 做盲测。每份副本均核对属性、保存重开并离线编译，结果为 0 错误、1 注意。位开关限复归型，数值框限有符号 16 位、零小数、固定范围。回放见 `test_plc_baton3.py`。

| 脱敏文件 | 范围 |
| --- | --- |
| `421s_plc_profile_words.zip` | Word A/C，H3U D 与普通一基 MODBUS TCP 4x 只读数值框 |
| `421s_plc_profile_guard.zip` | Guard A/B，S7 M 与 H3U M 开关、S7 DB1.DBW 读写、S7 MW 与 H3U D 可写数值框 |
| `421s_plc_profile_decimal.zip` | Words A/B，FX3U、QJ71E71、DVP、XC 各自 D 读写数值框 |
| `421s_plc_profile_bits.zip` | Bits A/B，上述四种驱动各自 M 灯与开关，另含 H3U M 与普通 MODBUS TCP 0x 位灯 |
| `421s_plc_profile_inov.zip` | Inov A/B，H5U 的 UB 位灯、开关和 UW 读写数值框 |
| `421s_plc_lamp_rebind.zip` | OldLamp A/B，在已验证的 Bits 副本上逐件换绑 H3U M 与 MODBUS 0x 位灯。含 20 到 136、84 到 246 的两组写前、单选、写后与重开归档，另行编译通过 |

## 西门子点表版本

`s7_before.csv` 与 `s7_after.csv` 为虚构设备 BenchS7 的两版绝对地址点表。配合 `421s_s7_audit.zip` 回放 8 盏位灯。新版逆序排列，4 点跨区迁移，4 点地址不变，其中 1 点调整权限，1 点调整注释。

## 421s 剪贴板记录

- `421s_plc_inventory.json` 是自建 212 页的只读回放数据，包含五盏位灯的目录树、原生几何和取消前的属性字段。H3U、普通 MODBUS TCP、未声明规则的 FX3U、TwinCAT 与 CODESYS V3 各一件。后两件的目录树回显相同，须按设备名区分，不授予符号写权限。
- `421s_plc_mw_skin.zip` 含两个自建副本的 `forward` 与 `reverse`。第 195 页共七件，第 3 件为 BenchS7 禁用输入的 16-bit Signed 数值框。正向 MW-20 → MW-124 使用字号 20、固定上下限 1–125，反向使用字号 18、固定上下限 1–150，均为 1 位小数。每组含原页、单选、换绑后整页、复核单选、保存重开页和两次属性核对结果。两次离线编译均为 0 错误，窗口 78 各有 1 条邮件功能未启用的注意。仅供回放，禁止作为粘贴模板。
- `421s_beckhoff_control.bin`
- `421s_beckhoff_group14.bin`
- `421s_h3u_lamps.zip`
- `421s_label_tag_controls.zip`
- `421s_s7_lamps.zip`
- `421s_s7_switches.zip` 含 421s 自建副本第 202–207 页保存重开后的六份单件记录。每页一个默认“设为 ON”位开关，使用真实属性窗口分别绑定 BenchS7 的 M、Q、DBnBit 双样本。仅用于预检反查与拒绝误绑定，禁止作为粘贴模板。
- `421s_s7_momentary.zip` 中的 `M-7.bin` 与 `M-10.bin` 是两份独立副本的第 195 页重开记录。两份都可用 `421s_s7_lb_iq.zip` 中的 `before.bin` 核对七件原始对象。其中一份仅修改“启动命令”，另一份仅修改“Running”。归档头复制数与实际件数不同，读取时需另行核实原生枚举和几何位置。
- `421s_s7_local_hmi_lamps.zip` 来自 421s 独立测试工程的第 197 页。八件均经真实属性窗口绑定到 BenchS7，再逐件单选复制。与中文本机名样本分开核对 I、Q、M、DBnBit 四个地址区。第 198 页按区核实首件后高速新建各区第二件，两页保存重开后逐件一致，离线编译 0 错误。
- `421s_s7_rebind.zip` 含同一模拟页五盏位灯换绑前、换绑后与保存重开后的原生回读。设备为 BenchS7，本机别名为 Local HMI。记录声明数为 5，归档头部复制数量为 1，须配合独立几何枚举核对。仅用于读取回归。
- `421s_s7_lb_lamps.zip` 是 421s 第 195 页两盏默认 LB 位灯转 BenchS7 的独立采样，包含两次单选、修改前、每件修改后及保存重开后的原生记录。另有两只开关、两个数值框和一段文字供核对。仅用于读取回归。
- `421s_s7_lb_iq.zip` 采用同样的六份记录结构，独立核对 LB-341 转 I-35、LB-345 转 Q-42。另一份测试副本按点表预检并执行两件换绑，七件指纹与这些采样一致。
- `421s_s7_audit.zip` 包含 12 个虚构点位的 CSV 和第 198 页八盏灯的三份原生记录，依次为换绑前、四件跨区换绑后和重开后。用于核对当前地址反查与控件保留字段。
- `421s_s7_numeric.zip` 来自四份独立的 421s 自建副本。第 195 页第 3 件为禁用输入的 16-bit Signed 数值框，描述为“实际速度”。`iw20`、`iw124` 分别由 Local HMI LW-344 换到 BenchS7 IW-20、IW-124，`forward` 和 `reverse` 分别验证这两个 IW 地址正反向换绑。每组含 `before`、`selected`（原控件单选）、`after`、`reopen` 四份原生回读。仅用于读取回归，禁止作为粘贴模板。
- `421s_s7_words.zip` 含 12 组 16-bit Signed 只读数值框记录。`mw`、`qw`、`db` 各含 LW 转两个独立目标（1、2）和区内正反向（f、r）。DB 字区采用 DB1.DBW2、DB1.DBW124。
- `421s_s7_unsigned.zip` 含 4 组 16-bit Unsigned 只读 MW 记录。`421s_s7_float.zip` 含 2 组 32-bit Float 只读 MD 正反向记录。MD 样本是第 8 件 FlowRate，保留字段与 LW 不同，不可据此放行 LW 转 MD。
- `421s_s7_inputs.zip` 含 8 组第 4 件可写数值框记录。描述为 Target，模拟点位为 SetSpeed。MW、DBn 各含两个独立目标和区内正反向。固定上下限 0–9999，整数 4 位，小数 0 位，读写同址。
- `421s_s7_switch_m.zip`、`421s_s7_switch_q.zip`、`421s_s7_switch_db.zip` 分别记录复归型 LB 转 M 及 M 区内正反向、M 转 Q、M 转 DBnBit。`421s_s7_switch_on.zip` 与 `421s_s7_switch_on_cross.zip` 分别验证默认设为 ON 的前两种和后两种方向。两种样式各 8 组，不能互相替代。
- `421s_s7_switch_stop.zip` 记录两件实际复归型换绑。第一件回读确认后停止，重开副本重新预检，仅执行第二件。每组均有 before、selected、after、reopen。以上均为独立自建副本的回读证据，仅供测试。回放时核对完整对象、图层及设备表，重开对比忽略 24 字节复制头。
- `421s_s7_mixed.zip` 含真实短引用四件批次的 10 份回读。before、step1–3、after、reopen 记录全页，selected0–3 依次为位灯、复归型开关、只读数值框和可写数值框的原始单选记录。
- `421s_two_momentary_buttons.bin`
- `421s_two_momentary_buttons_moved.bin`
- `p0_batch2_canvas.bin`
- `p0_batch3_canvas.bin`
- `p0_mixed_canvas.bin`

## 西门子符号点表示例

`s7_symbol_paths.csv` 仅为手写的通用点表，用于验证字段分段、数组下标、同名成员与读写权限。没有连接 PLC 或从真实工程导出符号库。

## 取样和事件报警工作簿

- `ebpro_data_sampling_two_groups.xlsx`
- `ebpro_data_sampling_v1.xlsx`
- `ebpro_event_alarms_tk8071ip.xlsx`
- `ebpro_event_alarms_v1.xlsx`

## 模板几何复核

- `template_geometry/direct_window_a_50236.bin`
- `template_geometry/event_display_a_50273.bin`
- `template_geometry/flow_block_a_50273.bin`
- `template_geometry/history_data_display_a_50273.bin`
- `template_geometry/indirect_window_a_50236.bin`
- `template_geometry/moving_shape_a_50236.bin`
- `template_geometry/moving_shape_three_a_50236.bin`
- `template_geometry/multi_state_switch_a_50236.bin`
- `template_geometry/multi_state_switch_three_a_50236.bin`
- `template_geometry/operation_log_a_50273.bin`
- `template_geometry/polygon_a_50273.bin`
- `template_geometry/recipe_view_a_50273.bin`
- `template_geometry/table_a_50273.bin`
- `template_geometry/xy_plot_a_50273.bin`
