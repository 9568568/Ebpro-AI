# 资料取样与趋势图

先核对工程中的资料取样，再生成趋势图或历史数据显示控件。取样编号、首地址和数据格式分别决定读哪一组、从哪里读、每个通道占几个字。界面中的第一组编号为 1。

## 核对通道地址

以本机 `LW-100` 为首地址，每秒采样一次。连续通道按前一通道的字数递增。例如下列配置每次读取 6 个字。

| 通道 | 数据格式 | 地址范围 |
| --- | --- | --- |
| 1 | 16-bit Signed | LW-100 |
| 2 | 16-bit Unsigned | LW-101 |
| 3 | 32-bit Signed | LW-102 至 LW-103 |
| 4 | 32-bit Float | LW-104 至 LW-105 |

在 EasyBuilder Pro 的「资料取样」列表中核对编号和描述，打开该组的「数据格式」核对通道顺序。V6.10.02.421s 的 MT8102iP 测试工程支持从编辑器导出整表和通道格式为 XLSX。定时周期可选 0.1–0.9 秒（每档 0.1 秒）、1–120 秒（每档 1 秒）或 3–120 分钟（每档 1 分钟）。

## 批量汇入资料取样

打开目标工程，调用 `configure_data_sampling`，或向 `POST /api/data-sampling/import` 提交同一份 JSON。一次可配置 1 至 256 个分组，每组有 1 至 32 个通道。组内所有通道从 `address` 开始连续占字，按 `channels` 的顺序排列。

```json
{
  "groups": [
    {
      "description": "四温区测温",
      "address": "LW-100",
      "interval_seconds": 1,
      "channels": [
        {"name": "预热温度", "format": "16-bit Signed"},
        {"name": "恒温温度", "format": "16-bit Unsigned"},
        {"name": "保温温度", "format": "32-bit Signed"},
        {"name": "出料温度", "format": "32-bit Float"}
      ]
    }
  ]
}
```

汇入按数组顺序将新分组追加到现有列表，重复提交会再次追加。用返回的 `indices` 读取本次新增分组在工程中的实际编号，顺序与输入一一对应。例如，工程已有 1 组时，再汇入 2 组会得到 `[2, 3]`。整份工程最多容纳 256 组。

## 关联显示控件

- 趋势图 `trend_display` 接受 `blob_properties.sampling_index=1`，省略时同样读取第 1 组。当前模板已验证显示通道 1。
- 历史数据显示 `history_data_display` 接受 `blob_properties.sampling_index=1` 或 `2`，默认第 1 组。列格式沿用控件模板。
- 取样周期决定何时有新点。离线验收时，改变演示寄存器，等待至少一个取样周期，再核对读数及曲线变化。

原厂手册说明了定时周期和连续通道的地址排列。[EasyBuilder Pro《Data Sampling》第 8 章](https://dl.weintek.com/public/EBPro/UserManual/eng/UserManual_separate_chapter/Chapter-08-Data-Sampling-UserManual-eng.pdf)
