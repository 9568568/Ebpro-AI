# 多状态开关、嵌入窗口和移动图形

以下属性已在 EasyBuilder Pro V6.10.02.421s 测试工程中验证。坐标和尺寸使用画布像素。四类元件都支持单行 `description`，也可以用 `tag` 绑定已导入点表中的点位。

| 类型 | 绑定与用途 | 可设属性 |
| --- | --- | --- |
| `multi_state_switch` 多状态开关 | 同一本机字地址读取和写入状态，`mode` 选「加」或「减」 | 2 或 3 个状态、循环、分状态文字/字号/字色、操作前确认、最短按压 100 毫秒、声音、向量外观 |
| `direct_window` 直接窗口 | 本机位地址按 ON 或 OFF 条件显示指定窗口 | `window_no` 为工程中已存在的可嵌入窗口，编号 3–1999；`trigger_state`、`show_control_bar` |
| `indirect_window` 间接窗口 | 本机字地址的值选择目标窗口 | `show_control_bar` |
| `moving_shape` 移动图形 | 本机字地址作为移动控制的起始地址 | `state_count` 支持 1、3，`use_vector` 选择向量外观 |

多状态开关按从零开始的序号指定标签，可用字号为 16、18、20、24。操作前确认与最短按压时间任选一项。下面的开关在三个速度档之间循环。

```json
{"type":"multi_state_switch","x":40,"y":60,"width":160,"height":70,"address":"LW-321","mode":"加","blob_properties":{"state_count":3,"cycle":true,"label_state_0":"慢速","label_state_1":"常速","label_state_2":"快速","label_size_1":20,"label_color_1":"#157A60"}}
```
