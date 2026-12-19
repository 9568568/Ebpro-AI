# EasyBuilder Pro 宏指令（Macro Reference）

## 新建或更新工程宏

调用 `upsert_ebpro_macro(name, code, macro_id=None, periodic_seconds=None, run_on_startup=False)`。省略编号时分配一个空闲编号，指定 1–255 时写入该编号。名称为 1–64 个单行可显示字符。周期按秒填写，支持 0.1–86400 秒，步长 0.1 秒。省略周期可按键触发，`run_on_startup=True` 可让宏在人机启动时执行一次。启动执行与周期执行可同时启用。

源码包含一个 `macro_command main()`，以 `end macro_command` 单独一行结束。全局变量和子程序可以写在主程序之前。编译成功后，在编辑器的功能键属性中选「触发宏指令」并指定返回的 `macro_id`。编译出错时，按原厂诊断与可核实的源码行号修改后再提交。

定位编译错误时，剪贴板可能被替换为编辑器选中的源码行。遇到重复行或无法核对位置时，返回原厂错误文本。

## 周期仿真与超限报警

下例使用本机演示地址。将名称设为「温度仿真」，`periodic_seconds=1`。每秒改变 LW-300 的温度读数，达到 30 时置位 LB-30，温度回落后自动复位。

```text
macro_command main()
short temp = 0
bool high = false
GetData(temp, "Local HMI", LW, 300, 1)
if temp < 20 or temp >= 34 then
    temp = 20
else
    temp = temp + 1
end if
high = temp >= 30
SetData(temp, "Local HMI", LW, 300, 1)
SetData(high, "Local HMI", LB, 30, 1)
end macro_command
```

用 `configure_data_sampling` 配置 LW-300 的定时取样，数据格式选 `16-bit Signed`，将返回的取样编号用于趋势显示。用 `configure_event_alarms` 添加 `{"address":"LB-30","trigger":"ON","message":"温度超限"}` 后，报警表会显示触发的消息。

`GetData(变量, "Local HMI", 区域, 首地址, 个数)` 读取，`SetData` 使用相同参数顺序写入。最后的个数按元素计算。位变量使用 `bool` 和 LB；一个 `short` 或 `unsigned short` 占一个 LW，一个 `int`、`unsigned int` 或 `float` 占连续两个 LW。例如读取两个 `float` 时，声明 `float values[2]` 并传 `values[0], "Local HMI", LW, 300, 2`，实际覆盖 LW-300 至 LW-303。地址区写 `LW`，首地址写整数。写常数时先赋值给对应类型的变量，再传给 `SetData`。

变量类型、读写指令与主程序结构见[原厂手册第 18 章](https://dl.weintek.com/public/EBPro/UserManual/eng/UserManual_separate_chapter/Chapter-18-Macro-Reference-UserManual-eng.pdf)。
