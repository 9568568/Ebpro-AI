# ebpro-ai-studio

## 范围与运行约定

- Windows 10/11，Python 3.10+。桌面 PySide6 与本机 FastAPI/FastMCP SSE 共用 `EBProExecutor`。服务仅绑定回环地址，REST、SSE 和消息请求均需 `X-API-Key`。
- 单件放置、完整批次和重置共用执行器实例锁。批次在调用线程依次执行。任何失败均停止后续写入，已添加控件保留。Qt 后台任务通过信号通知界面。
- 目标页须已打开。剪贴板格式 ID 在每次会话可能变化，以格式名重新注册。`reset_first` 和 `reset_cascade` 只重置本地计数。
- 仅提交通用模拟点位及脱敏夹具。运行密钥、临时工程、机器路径和本机生成的桥接产物留在工作目录之外的发布材料或已忽略的本机目录。

## 读写分层

- **只读宽进，字段独立。** 画布与归档按字段核实，不依赖高速模板的全身哈希、默认尺寸或采样区间。主地址只看对应设备、驱动、控件类型、主选择码和偏移。辅助槽、安全槽、后段未知项不得清空已核实字段。未知值保持缺失，不填默认值。
- **属性弹窗跨驱动通用。** 外观、常规属性及未标定的合法地址共用真实属性窗口，禁止按驱动特权或高速采样上限阻断。地址预检仅拦截确定的语法、进制、位字类型及只读区错误。修改前后核对目标、绑定和非目标内容。失败时保留弹窗及已粘贴控件。
- **严格白名单仅限高速二进制直写。** 全身保护哈希、模板几何和标定范围只决定高速资格。外部 PLC 与 `label_tag` 还须核对当前工程和窗口的真实首件。条件不符时静默回退属性窗，显式声明仅限高速的接口除外。复用通用流程，禁止为单一驱动重复新建平行功能模块。

421s 九类寄存器驱动的高速矩阵见 [PLC_DRIVERS.md](PLC_DRIVERS.md) 和 [驱动规则](knowledge/plc_drivers.json)。`templates/` 须来自真实编辑器，按 schema 校验哈希、长度、矩形、锚点及字段边界与重叠。二进制字段先采集双样本，再回读、保存并离线编译。按 `external_fast_count`、`external_dialog_count`、`label_fast_count`、`label_dialog_count` 核对批次。

## 工程操作与检查

- 多开时显式选择编辑器实例。REST 可在每次请求使用 `X-Maii-Editor-Hwnd`。
- 返回 `created_pending_activation`、`pasted_pending_position` 时先回读画布，再决定是否继续操作。
- 自启编辑器须绑定独立 Windows Job，在 `try/finally` 中只回收本次自启 PID，核对新增残留为零。
- 测试子进程使用 `stdin=subprocess.DEVNULL`，模拟 HTTP 服务提供 `Content-Length` 并设置 `daemon=True`。修改共享执行器、写入路径、服务协议或准备发布时，在仓库根目录设置 `QT_QPA_PLATFORM=offscreen` 并运行 `.venv\Scripts\python.exe -m unittest discover -s tests`。
- 交付便携包时使用 `packaging/build_deepseek_bundle.ps1` 构建，并用 `check_portable_archive` 检查。
