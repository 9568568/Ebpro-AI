# 第三方声明

本项目与 Weintek／威纶通无官方隶属关系。EasyBuilder Pro 为厂商产品，需独立安装。源码库不分发厂商软件、厂商手册正文或独立厂商图形资源。程序中的产品及驱动名称仅用于兼容性识别。自建工程采集的控件记录用于模板校准和回归。

## Python 直接依赖

以下许可证来自依赖的发行元数据。构建或再分发二进制时，也应遵循实际捆绑版本及其传递依赖、Qt 和 OCR 模型所附的许可证及声明。

| 依赖 | 许可证 |
| --- | --- |
| PySide6／Qt for Python | LGPL-3.0-only、GPL-2.0-only 或 GPL-3.0-only，详见 Qt 发行文件 |
| FastAPI、MCP Python SDK、Pydantic | MIT |
| Uvicorn | BSD-3-Clause |
| pywin32 | PSF |
| uiautomation | Apache-2.0 |
| cryptography | Apache-2.0 或 BSD-3-Clause |
| opencv-python-headless | Python 分发包为 Apache-2.0，OpenCV 和其他捆绑组件见发行声明 |
| rapidocr-onnxruntime | Apache-2.0，模型与运行时见发行声明 |
| PyInstaller（可选构建工具） | GPL-2.0-or-later，附 bootloader 分发例外 |

便携版的 `App/_internal/licenses/` 收录 Python、Qt 和依赖包提供的许可证文本。Qt 与 PySide6 使用 LGPL v3，动态库可替换为接口兼容的版本。对应源码可从 [Qt 源码归档](https://download.qt.io/archive/qt/) 和 [Qt for Python 源码库](https://code.qt.io/cgit/pyside/pyside-setup.git/) 获取。v1.2.0-rc.1 至 v1.2.0-rc.4 均使用 6.11.3。

本地控件索引承接 [writeq/easybuilder-pro-agent](https://github.com/writeq/easybuilder-pro-agent) 的文档索引工作。保留其 [MIT 许可证与版权说明](https://github.com/Maii-kai/ebpro-ai-studio/blob/main/knowledge/easybuilder-pro-agent/LICENSE)。厂商文档与 JS SDK 由其官方站点提供。
