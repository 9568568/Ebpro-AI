"""External pages share the same store, review and executor as the service."""
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from core.ebpro_executor import editor_instances
from core.tag_project_builder import generate_project_from_tags


class PLCDialog(QDialog):
    def __init__(self, owner, store, backend):
        super().__init__(owner)
        self.owner, self.backend, self.store = owner, backend, store
        self.review = None
        self.setWindowTitle("外部 PLC 变量关联中心")
        self.resize(710, 545)
        layout = QVBoxLayout(self)
        self.editors, self.tables = QComboBox(), QComboBox()
        header = QHBoxLayout()
        header.addWidget(QLabel("工程"))
        header.addWidget(self.editors, 1)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        header.addWidget(refresh)
        layout.addLayout(header)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        new, old = QWidget(), QWidget()
        self.tabs.addTab(new, "新增外部画面")
        self.tabs.addTab(old, "核对 / 换绑已有画面")
        form = QFormLayout(new)
        form.addRow("已导入点表", self.tables)
        self.device, self.endpoint, self.station = QLineEdit(), QLineEdit(), QLineEdit()
        self.device.setPlaceholderText("工程设备名。仅一台且已有通信参数时可留空")
        self.endpoint.setPlaceholderText("按实际底板填写，须同时指定设备名")
        self.station.setPlaceholderText("站号")
        form.addRow("外部设备", self.device)
        form.addRow("通信端点", self.endpoint)
        form.addRow("通信站号", self.station)
        self.seconds = QSpinBox()
        self.seconds.setRange(1, 120)
        self.seconds.setValue(12)
        self.seconds.setSuffix(" 秒 / 件")
        form.addRow("交互耗时估算参数", self.seconds)
        actions = QHBoxLayout()
        self.preview = QPushButton("预览分配与缺项")
        self.write = QPushButton("确认新增画面…")
        self.preview.clicked.connect(lambda: self.generate(False))
        self.write.clicked.connect(lambda: self.generate(True))
        actions.addWidget(self.preview)
        actions.addWidget(self.write)
        form.addRow(actions)
        panel = QFormLayout(old)
        self.page = QSpinBox()
        self.page.setRange(0, 1999)
        self.page.setValue(10)
        panel.addRow("当前活动页号", self.page)
        inspect = QPushButton("只读盘点当前页")
        inspect.clicked.connect(self.inspect)
        s7 = QPushButton("打开西门子对照与受控换绑…")
        s7.clicked.connect(self.open_s7)
        panel.addRow(inspect, s7)
        panel.addRow(QLabel("其他驱动只提供候选盘点。旧页修改须在西门子窗口重新核对并确认。"))
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        layout.addWidget(self.output, 1)
        for signal in (self.editors.currentIndexChanged, self.tables.currentIndexChanged,
                       self.device.textChanged, self.endpoint.textChanged, self.station.textChanged,
                       self.tabs.currentChanged, self.seconds.valueChanged):
            signal.connect(self.invalidate)
        self.invalidate()

    def invalidate(self):
        self.review = None
        self.write.setEnabled(False)
        self.output.setPlainText("在素材库 + 导入点表后刷新。预览会检查旧页，可能切换编辑器窗口。")

    def refresh(self):
        def loaded(data):
            self.editors.clear()
            self.tables.clear()
            tables, editors = data
            for e in editors:
                self.editors.addItem(f"{e['project']} · {e['hwnd']}", e)
            if len(editors) != 1:
                self.editors.setCurrentIndex(-1)
            for t in tables["tables"]:
                self.tables.addItem(f"{t['name']} · {t['total']} 点", t["table_id"])
            if tables["active_table"]:
                self.tables.setCurrentIndex(self.tables.findData(tables["active_table"]))
            self.invalidate()
        self.run(lambda: (self.store.list(), [e for e in editor_instances() if e["project"]]), loaded)

    def run(self, action, done):
        if self.owner._library_operation or self.owner._closing:
            return
        self.invalidate()
        self.setEnabled(False)
        self.output.setPlainText("正在核对工程，请等待结果…")

        def finish(result):
            self.setEnabled(True)
            done(result)

        self.owner._run_library_action(action, finish, on_error=lambda msg: finish_error(self, msg))

    def open_s7(self):
        self.accept()
        self.owner._open_s7()

    def inspect(self):
        e = self.editors.currentData()
        number = self.page.value()
        if not e:
            self.output.setPlainText("请选择工程。")
            return

        def action():
            with self.backend.executor.editor_request(selection=e):
                return self.backend.executor.inspect_plc_bindings(dict(project=e["project"], window_no=number))

        def done(result):
            lines = [f"覆盖 {result['coverage']}  缺口 {result['gaps']}"]
            for issue in ("tree_issue", "archive_issue"):
                if result.get(issue):
                    lines.append(result[issue]["message"])
            for o in result["objects"]:
                source = o["candidate"] or "无目录候选"
                if hint := o.get("archive_hint"):
                    source = f"原生地址提示（待核实） {hint['device']} / {hint['address']} ({hint['driver']})"
                lines.append(f"{o['canvas_index']} · {o['level']} · {source} · {o['risks']}")
            self.output.setPlainText("\n".join(lines))
        self.run(action, done)

    def generate(self, write):
        e, table = self.editors.currentData(), self.tables.currentData()
        name = self.device.text().strip()
        info = {k: edit.text().strip() for k, edit in (("endpoint", self.endpoint), ("station", self.station))
                if edit.text().strip()}
        if not e or not table or (info and not name):
            self.output.setPlainText("请选择工程和点表。补充端点或站号时，须明确工程设备名。")
            return
        review = self.review if write else None
        if write and (not review or QMessageBox.question(
                self, "仅新增外部画面", f"在 {e['project']} 执行预览中的分配？可能打开属性窗。失败即停，不保存。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes):
            return

        def action():
            with self.backend.executor.editor_request(selection=e):
                return generate_project_from_tags(
                    self.store, weintek=self.backend, tag_table=table, target_device=name or None,
                    connections={name: info} if info else {}, preview_only=not write, reviewed_plan=review)

        def done(result):
            paths = result["paths"]
            lines = [f"驱动与点数  {paths['drivers']}    新页  {result['planned_windows']}"]
            if result["blockers"]:
                lines += ["已阻断，未写入"] + result["blockers"]
            elif result["ok"]:
                lines.append(f"已核验  L4 {result['external_fast_count']} 件 · L3 {result['external_dialog_count']} 件")
            else:
                lo, hi = paths["dialog_minimum"], paths["dialog_maximum"]
                seconds = self.seconds.value()
                lines += [f"L4 候选 {paths['fast_candidates']} 件 · L3 预计 {lo}–{hi} 件",
                          f"仅交互部分约 {lo*seconds}–{hi*seconds} 秒，按上方参数估算。首件及回读决定实际路径。"]
                self.review = result["review_id"]
                self.write.setEnabled(True)
            lines.extend(f"{b['tag_name']}   {b['device']}  {b['address']}  →  {b['window_no']} 页 / {b['control']}"
                         for b in result["tag_bindings"])
            self.output.setPlainText("\n".join(lines))
        self.run(action, done)


def finish_error(dialog, message):
    dialog.setEnabled(True)
    dialog.output.setPlainText(message)
