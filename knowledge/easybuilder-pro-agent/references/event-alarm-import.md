# 批量汇入事件与报警

在 EasyBuilder Pro 中打开目标工程。调用 `configure_event_alarms`，或向 `POST /api/alarms/import` 提交同一份 JSON。一次可汇入 1 至 10000 条报警。每条记录指定触发位地址、有效状态和显示消息。下面的两条报警分别在 `LB-10` 置位、`LB-11` 复位时生效。

```json
{
  "alarms": [
    {"address": "LB-10", "trigger": "ON", "message": "预热区温度高", "category": 1, "color": "#D63A37"},
    {"address": "LB-11", "trigger": "OFF", "message": "冷却风机未就绪"}
  ]
}
```

`category` 指定 iP 工程的报警类别（0 至 255），`color` 指定消息文字颜色（`#RRGGBB`）。两项均可省略。汇入会保留已有报警，并将新条目追加到列表末尾。返回的 `indices` 按输入顺序列出实际编号，从 1 起算。重复提交会再次追加，汇入后工程的报警总数上限为 10000。

汇入后，用 `alarm_table` 显示报警列表或用 `alarm_display` 显示滚动消息。在模拟器中改变演示位，核对触发条件和中文消息。
