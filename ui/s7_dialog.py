"""Desktop entry for Siemens tag import, preview and confirmed lamp changes."""
from __future__ import annotations

from threading import Event

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QIntValidator
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.ebpro_canvas_reader import _window_context
from core.ebpro_executor import editor_instances
from core.s7_bindings import S7Preview, preview_s7_bindings, s7_point_options
from core.s7_rebind import RebindMonitor
from ui.palette import style
from ui.s7_comparison import S7Comparison
from ui.s7_picker import ACCESS, PointPicker
from ui.s7_review import RebindReview, resolve_plan


_STYLE = style("""
QDialog#s7 { background: $background; }
QDialog#s7 QWidget { color: $text; font-family: "Segoe UI", "Microsoft YaHei UI"; font-size: 13px; }
QDialog#s7 QLabel#muted { color: #afb4bf; }
QDialog#s7 QLabel#error { color: #ffb998; }
QDialog#s7 QTableView::indicator:unchecked {
    border: 1px solid #929ca9; border-radius: 2px; background: $surface;
}
QDialog#s7 QLineEdit, QDialog#s7 QComboBox, QDialog#s7 QPushButton {
    background: $surface; border: 1px solid #3b3e47; border-radius: 5px; padding: 5px 8px; min-height: 20px;
}
QDialog#s7 QPushButton:hover, QDialog#s7 QComboBox:hover { background: $selected; }
QDialog#s7 QPushButton#compare { background: #bce3ff; color: #122637; font-weight: 600; }
QDialog#s7 QPushButton#compare:hover { background: #d3edff; }
QDialog#s7 QWidget:disabled, QDialog#s7 QPushButton#compare:disabled { color: $muted; background: $surface; }
QDialog#s7 QTableView, QDialog#s7 QPlainTextEdit, QDialog#s7 QComboBox QAbstractItemView {
    background: $surface; selection-background-color: #29435a; selection-color: $text;
    border: 1px solid #32353e; border-radius: 5px;
}
QDialog#s7 QHeaderView::section { color: #c4c9d3; background: $selected; border: none; padding: 7px 5px; }
QDialog#s7 QTableView::item { padding: 0px 5px; border-bottom: 1px solid $line; }
QDialog#s7 QPlainTextEdit { padding: 5px; }
""")

_KINDS = {"bit_lamp": "位灯", "bit_switch": "位开关", "numeric": "数值", "word_lamp": "多状态灯",
          "set_word": "字设定"}
_STATUS = {"candidate": "候选", "unmatched": "无候选", "ambiguous": "有歧义", "blocked": "已拦截",
           "conflict": "写入冲突", "unverified": "待核实", "not_listed": "表内未找到"}
_SOURCE = {"tag": "指定点位", "description": "控件描述", "label": "显示文字"}
_PREVIEW_HEADERS = ["序号", "控件", "原设备", "原地址", "当前点位", "拟关联点位", "目标地址", "状态"]


def _label(text="", kind="muted"):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName(kind)
    return label


def _choice(placeholder):
    box = QComboBox()
    box.setPlaceholderText(placeholder)
    box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    box.setMinimumContentsLength(8)
    return box


def _present(row, rows):
    current = row["current"]
    point = row.get("current_point", {})
    name = point.get("tag") or _STATUS.get(point.get("status"), "—")
    status = "地址相同" if row.get("same_binding") else _STATUS[row["status"]]
    if row.get("caption_mismatch"):
        status = "文字不符"
    cells = (str(row["canvas_index"]), _KINDS[current["type"]], current.get("device") or "—",
             current.get("address") or "—", name, row.get("tag") or "—", row.get("address") or "—", status)
    notes = [f"位置 ({current.get('x', '?')}, {current.get('y', '?')})"]
    if row.get("caption_mismatch"):
        notes.append(f"画布地址对应「{name}」，控件文字匹配「{row['tag']}」。请核实点表版本和实际用途。")
    if current["type"] == "bit_switch" and current.get("mode"):
        notes.append(f"开关动作  {current['mode']}")
    if current["type"] == "numeric" and type(current.get("input_enabled")) is bool:
        permission = "启用输入" if current["input_enabled"] else "禁用输入"
        notes.append(f"数值格式  {current.get('data_format', '未核实')}  ·  {permission}")
    for field, title in (("description", "描述"), ("label", "文字")):
        if current.get(field):
            notes.append(f"{title}  {current[field]}")
    if point.get("tag"):
        notes.append(f"当前点位  {name}  ·  {point['plc_address']}  ·  {ACCESS[point['access']]}")
        if point.get("comment"):
            notes.append(point["comment"] + ("…" if point.get("comment_truncated") else ""))
    if row.get("matched_from"):
        notes.append(f"匹配依据  {_SOURCE.get(row['matched_from'], row['matched_from'])}  ·  {row['plc_address']}")
    if row.get("control", {}).get("tag"):
        notes.append("手工指定  " + row["control"]["tag"])
    if row.get("conflicts_with"):
        peers = [str(rows[i-1]["canvas_index"]) for i in row["conflicts_with"]]
        notes.append(f"与 {row['conflict_count']} 件控件写入重叠，画布序号  " + "、".join(peers))
    if point.get("device_source") == "request" or row.get("device_source") == "request":
        notes.append("点表设备列为空，请核实设备归属。")
    for item in (point, row):
        if item.get("reason"):
            notes.append(item["reason"])
        if item.get("candidates"):
            notes.append("有歧义  " + "、".join(item["candidates"]))
    for field in ("rebind_limit", "generation_limit"):
        if row.get(field):
            notes.append(row[field])
    for field in ("review_names", "review_paths"):
        if row.get(field):
            notes.append("待核对  " + "、".join(row[field]))
    for hint in row.get("caption_hints", ()):
        notes.append(f"邻近文字「{hint['label']}」仅供复核  " + "、".join(hint["review_names"]))
    return cells, "    ".join(notes)


class S7Dialog(QDialog):
    """Use the main window's worker and the same executor as REST and MCP."""

    _progress = Signal(str, int, int, int)

    def __init__(self, parent, store, backend):
        super().__init__(parent)
        self.store, self.backend = store, backend
        self._monitor = None
        self._progress.connect(self._step, Qt.ConnectionType.QueuedConnection)
        parent.library_panel.stop_rebind.clicked.connect(self.request_stop)
        self.setWindowTitle("西门子变量关联  ·  S7-1200 / S7-1500")
        self.setObjectName("s7")
        self.setStyleSheet(_STYLE)
        area = self.screen().availableGeometry()
        self.resize(min(960, area.width()-40), min(600, area.height()-80))
        self.report = None
        self._search = []
        self._receipt = []
        self._overrides = {}
        self._compared = set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(11)
        self.inputs = QWidget()
        form = QGridLayout(self.inputs)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(9)
        form.setVerticalSpacing(9)
        self.mode = _choice("寻址方式")
        self.mode.addItem("绝对地址", "absolute")
        self.mode.addItem("符号路径", "symbolic")
        self.mode.setCurrentIndex(0)
        self.tables = _choice("请选择或导入点表")
        self.import_button = QPushButton("导入点表…")
        self.editors = _choice("请选择已打开的工程")
        self.page = QLineEdit()
        self.page.setValidator(QIntValidator(0, 1999, self.page))
        self.page.setPlaceholderText("0–1999")
        self.page.setFixedWidth(88)
        self.device = QLineEdit()
        self.device.setPlaceholderText("工程中的设备别名")
        self.refresh_button = QPushButton("刷新列表")
        self.compare = QPushButton("预检当前页")
        self.compare.setObjectName("compare")
        for item, title, r, c in ((self.mode, "寻址", 0, 0), (self.tables, "点表", 0, 2),
                                  (self.editors, "工程", 1, 0), (self.page, "页号", 1, 2),
                                  (self.device, "设备", 1, 4)):
            item.setAccessibleName(title)
            form.addWidget(_label(title), r, c)
            form.addWidget(item, r, c + 1, 1, 3 if item is self.tables else 1)
        form.setColumnStretch(1, 4)
        form.setColumnStretch(5, 3)
        form.addWidget(self.import_button, 0, 6)
        form.addWidget(self.refresh_button, 1, 6)
        layout.addWidget(self.inputs)
        tools = QHBoxLayout()
        notice = _label("预检只读，可能替换剪贴板。换绑须勾选已核实的控件并单独确认。可写控件须明确标注 RW。")
        notice.setWordWrap(True)
        tools.addWidget(notice, 1)
        tools.addWidget(self.compare)
        layout.addLayout(tools)
        line = QHBoxLayout()
        self.status = _label()
        self.status.setWordWrap(True)
        self.status.setMaximumHeight(58)
        self.search = QLineEdit()
        self.search.setPlaceholderText("筛选点位、地址、状态")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(184)
        self.search.setMaximumWidth(225)
        self.assign = QPushButton("指定点位…")
        self.assign.setToolTip("只重新预检所选点位，不修改控件。留空恢复按文字匹配。")
        self.assign.setAutoDefault(False)
        self.browse = QPushButton("从点表选择…")
        self.browse.setAutoDefault(False)
        line.addWidget(self.status, 1)
        line.addWidget(self.search)
        line.addWidget(self.browse)
        line.addWidget(self.assign)
        layout.addLayout(line)
        self.grid = QTableWidget(0, 8)
        self.grid.setHorizontalHeaderLabels(_PREVIEW_HEADERS)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid.setShowGrid(False)
        self.grid.setWordWrap(False)
        self.grid.verticalHeader().hide()
        self.grid.verticalHeader().setDefaultSectionSize(34)
        header = self.grid.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setMinimumSectionSize(50)
        for i, width in enumerate((78, 76, 96, 112, 130, 130, 112, 86)):
            self.grid.setColumnWidth(i, width)
        header.setStretchLastSection(True)
        layout.addWidget(self.grid, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("选择一行查看原始地址、匹配依据和需要核实的事项。")
        self.detail.setFixedHeight(81)
        layout.addWidget(self.detail)
        footer = QHBoxLayout()
        self.selection = _label()
        self.selection.setWordWrap(True)
        footer.addWidget(self.selection, 1)
        self.check_batch = QPushButton()
        self.check_batch.setAutoDefault(False)
        self.check_batch.clicked.connect(self._toggle_batch)
        footer.addWidget(self.check_batch)
        self.versions = QPushButton("对照旧表…")
        self.versions.setToolTip("预检后可选择旧版绝对地址点表，按原地址及完整点位名核对变化。")
        self.versions.setAutoDefault(False)
        self.versions.clicked.connect(self._compare_versions)
        footer.addWidget(self.versions)
        self.review = QPushButton("复核换绑…")
        self.review.setAutoDefault(False)
        footer.addWidget(self.review)
        layout.addLayout(footer)

        for button in (self.import_button, self.refresh_button, self.compare):
            button.setAutoDefault(False)
        self.editors.currentIndexChanged.connect(self._editor_changed)
        self.tables.currentIndexChanged.connect(self._invalidate)
        self.mode.currentIndexChanged.connect(self._invalidate)
        self.page.textChanged.connect(self._invalidate)
        self.device.textChanged.connect(self._invalidate)
        self.search.textChanged.connect(self._filter)
        self.grid.currentCellChanged.connect(self._show_detail)
        self.grid.itemChanged.connect(self._selection_changed)
        self.review.clicked.connect(self._plan)
        self.refresh_button.clicked.connect(self.refresh)
        self.import_button.clicked.connect(self._import)
        self.compare.clicked.connect(self._preview)
        self.assign.clicked.connect(self._assign)
        self.browse.clicked.connect(self._browse)
        self._invalidate()

    def _message(self, text, *, error=False):
        self.status.setObjectName("error" if error else "muted")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)
        self.status.setToolTip(text)

    def _invalidate(self):
        self.report = None
        self._receipt.clear()
        self.grid.setHorizontalHeaderLabels(_PREVIEW_HEADERS)
        self._overrides = {}
        self._compared = set()
        self.versions.setEnabled(False)
        self.assign.setEnabled(False)
        self.browse.setEnabled(False)
        self.grid.setRowCount(0)
        self._selection_changed()
        self._search.clear()
        self.detail.clear()
        self.search.clear()
        self._message("请选择点表、工程和活动页，并填写设备别名。")
        self._ready()

    def _ready(self):
        device = self.device.text().strip()
        self.compare.setEnabled(bool(self.inputs.isEnabled() and self.editors.currentData()
                                     and self.tables.currentData() and self.page.hasAcceptableInput()
                                     and self.page.text().isascii() and self.page.text().isdecimal()
                                     and device))

    def _editor_changed(self):
        editor = self.editors.currentData()
        page = None
        if editor:
            try:
                page = _window_context(editor["title"])["window_no"]
            except RuntimeError:
                pass
        self.page.setText("" if page is None else str(page))
        self._invalidate()

    def _run(self, message, action, done, *, preserve=False, invalidate_on_error=False):
        owner = self.parentWidget()
        if owner._library_operation or owner._closing:
            return
        if not preserve:
            self._invalidate()
        else:
            self.setEnabled(False)
        self.inputs.setEnabled(False)
        self.compare.setEnabled(False)
        self._message(message)

        def finish(result):
            if preserve:
                self.setEnabled(True)
            self.inputs.setEnabled(True)
            done(result)
            self._ready()

        def failed(reason):
            if preserve:
                self.setEnabled(True)
            self.inputs.setEnabled(True)
            if invalidate_on_error:
                self._invalidate()
            self._message(reason, error=True)
            self._ready()

        owner._run_library_action(action, finish, on_error=failed)

    def _add_table(self, table):
        ident = table["table_id"]
        index = self.tables.findData(ident)
        if index < 0:
            self.tables.addItem(f"{table['name']}  ·  {table['total']} 点  ·  {ident[-8:]}", ident)
            index = self.tables.count() - 1
            self.tables.setItemData(index, ident, Qt.ItemDataRole.ToolTipRole)
        return index

    def refresh(self):
        store = self.store
        previous, editor = self.tables.currentData(), self.editors.currentData()
        self.editors.clear()
        self.tables.clear()

        def loaded(result):
            tables, editors = result
            for table in tables["tables"]:
                self._add_table(table)
            selected = self.tables.findData(previous) if previous else -1
            if selected < 0 and tables["active_table"]:
                selected = self.tables.findData(tables["active_table"])
            self.tables.setCurrentIndex(selected)
            index = 0 if not editor and len(editors) == 1 else -1
            for i, row in enumerate(editors):
                self.editors.addItem(f"{row['project']}  ·  HWND {row['hwnd']}", row)
                if editor and all(row.get(k) == editor.get(k) for k in ("hwnd", "pid", "project", "project_id")):
                    index = i
            self.editors.setCurrentIndex(index)
            self._editor_changed()
            if not editors:
                self._message("可以先导入点表。打开 EasyBuilder Pro 工程后，点击刷新列表。")

        self._run("正在读取点表和编辑器列表…",
                  lambda: (store.list(), [r for r in editor_instances() if r["project"]]), loaded)

    def _import(self):
        absolute = self.mode.currentData() == "absolute"
        formats = "点表 (*.xlsx *.csv *.tsv *.sdf)" if absolute else "通用符号点表 (*.xlsx *.csv *.tsv)"
        filename, _ = QFileDialog.getOpenFileName(self, "导入西门子点表", "", formats)
        if not filename:
            return
        device_filter = None
        if not filename.lower().endswith(".sdf"):
            value, ok = QInputDialog.getText(self, "按设备导入", "可选填点表设备列中的名称，留空导入全部点位。")
            if not ok:
                return
            device_filter = value.strip() or None
        store = self.store
        mode = "s7_absolute" if absolute else "auto"

        def imported(table):
            self.tables.setCurrentIndex(self._add_table(table))
            self.device.setText(table.get("device_filter", ""))
            message = f"已导入点表「{table['name']}」，共 {table['total']} 点。请核对工程设备别名。"
            self._message(message)
            self.parentWidget().library_panel.set_feedback(message)
            self.parentWidget().append_log(message)

        self._run("正在校验并导入点表…",
                  lambda: store.import_local_file(filename, address_mode=mode, device_filter=device_filter), imported)

    def _browse(self):
        index = self.grid.currentRow()
        report = self.report
        if not report or index < 0 or not self.browse.isEnabled():
            return
        row, store = report["rows"][index], self.store
        previous_message = self.status.text()

        def load():
            return s7_point_options(store, table_id=report["table_id"], device=report["device"],
                                    addressing=report["addressing"], control=row["control"], canvas_row=row)

        def loaded(options):
            if not self.isVisible() or self.report is not report:
                return
            self._message(previous_message)
            picker = PointPicker(self, options, report["device"], row["canvas_index"])
            picker.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

            def selected():
                if self.isVisible() and self.report is report and picker.selector:
                    self._override(index, picker.selector)

            picker.accepted.connect(selected)
            picker.open()

        self._run("正在核对点表、数据类型和权限…", load, loaded, preserve=True)

    def _compare_versions(self):
        report = self.report
        if not report or not self.versions.isEnabled():
            return
        choices = {f"{self.tables.itemText(i)}  ·  {self.tables.itemData(i)}": self.tables.itemData(i)
                   for i in range(self.tables.count()) if self.tables.itemData(i) != report["table_id"]}
        label, ok = QInputDialog.getItem(self, "对照旧表", "选择与现有画面对应的旧版点表。当前选中的表作为新版。",
                                         list(choices), 0, False)
        if not ok or label not in choices:
            return
        editor, backend, store = self.editors.currentData(), self.backend, self.store
        target = {k: report["canvas"][k] for k in ("project", "window_no", "scope", "snapshot")}
        request = S7Preview(device=report["device"], addressing="absolute", tag_table=report["table_id"],
                            baseline_tag_table=choices[label], canvas=target)
        previous_message = self.status.text()

        def compare():
            with backend.executor.editor_request(selection=editor):
                return preview_s7_bindings(store, request, read_canvas=backend.read_active_canvas)

        def show(result):
            if not self.isVisible() or self.report is not report:
                return
            self._message(previous_message)
            window = S7Comparison(self, result, self._overrides)
            window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

            def selected():
                if self.isVisible() and self.report is report and window.selected:
                    self._preview(overrides=self._overrides | window.selected, focus=min(window.selected),
                                  compared=set(window.selected))

            window.accepted.connect(selected)
            window.open()

        self._run("正在按原地址和点位名核对新旧点表…", compare, show,
                  preserve=True, invalidate_on_error=True)

    def _assign(self):
        index = self.grid.currentRow()
        if not self.report or index < 0 or not self.assign.isEnabled():
            return
        row = self.report["rows"][index]
        value, ok = QInputDialog.getText(
            self, "指定点位并重新预检",
            f"画布第 {row['canvas_index']} 件。输入点位名或原始 PLC 地址，留空恢复文字匹配。\n仅预检，不写入工程。",
            text=self._overrides.get(index, {}).get("tag", ""))
        if not ok:
            return
        self._override(index, value)

    def _override(self, index, value):
        row = self.report["rows"][index]
        overrides = self._overrides.copy()
        if value.strip():
            overrides[index] = dict(object_ref=row["object_ref"], tag=value.strip())
        else:
            overrides.pop(index, None)
        self._preview(overrides=overrides, focus=index)

    def _preview(self, *, overrides=None, focus=None, compared=None):
        if not self.compare.isEnabled():
            return
        editor = self.editors.currentData()
        target = dict(project=editor["project"], window_no=int(self.page.text()))
        if overrides is None:
            overrides = self._overrides.copy()
        if overrides or focus is not None:
            previous = self.report["canvas"]
            target.update(scope=previous["scope"], snapshot=previous["snapshot"], overrides=list(overrides.values()))
        try:
            request = S7Preview(device=self.device.text(), addressing=self.mode.currentData(),
                                tag_table=self.tables.currentData(), canvas=target)
        except ValueError:
            self._message("请核对工程、页号、设备别名和点位名长度。", error=True)
            return
        backend, store = self.backend, self.store

        def read():
            with backend.executor.editor_request(selection=editor):
                return preview_s7_bindings(store, request, read_canvas=backend.read_active_canvas)

        def received(report):
            self._overrides = overrides
            # A new comparison is the sole source for bulk review. Neither
            # caption matches nor earlier manual picks belong to that set.
            if compared and all(report["rows"][i].get("can_plan_rebind") is True
                                and report["rows"][i].get("tag") == overrides[i]["tag"]
                                and report["rows"][i]["object_ref"] == overrides[i]["object_ref"]
                                for i in compared):
                self._compared = compared
            self._render(report)
            if focus is not None:
                self.grid.setCurrentCell(focus, 0)

        self._run("正在核对活动页、设备和地址…", read, received)

    def _render(self, report):
        self.report = report
        rows = report["rows"]
        self.grid.setUpdatesEnabled(False)
        self.grid.blockSignals(True)
        try:
            self.grid.setRowCount(len(rows))
            self._search.clear()
            for i, row in enumerate(rows):
                cells, detail = _present(row, rows)
                self._search.append((" ".join(cells) + " " + detail).casefold())
                for j, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    item.setToolTip(text)
                    if j == 0 and row.get("can_plan_rebind") is True:
                        item.setCheckState(Qt.CheckState.Unchecked)
                        item.setToolTip("勾选后可复核原位换绑计划")
                    else:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                    if j == 7 and (row.get("caption_mismatch") or row["status"] not in ("candidate", "unmatched")):
                        item.setForeground(QColor("#ffbf88"))
                    self.grid.setItem(i, j, item)
        finally:
            self.grid.blockSignals(False)
            self.grid.setUpdatesEnabled(True)
        canvas = report["canvas"]
        counts = canvas.get("current_point_counts", {})
        self.versions.setEnabled(bool(counts) and self.tables.count() > 1 and report["addressing"] == "absolute")
        message = f"可对照 {len(rows)} 件  ·  候选 {report['counts'].get('candidate', 0)} 件"
        if counts:
            message += f"  ·  现有地址匹配 {counts.get('matched', 0)} / {sum(counts.values())}"
        if self._overrides:
            message += f"  ·  手工指定 {len(self._overrides)} 件"
        if not canvas["verified_objects"]:
            message += "  ·  整页未核实，仅供人工复核"
        self._message(message)
        self._filter()

    def _filter(self):
        query = self.search.text().strip().casefold()
        first = None
        for i, text in enumerate(self._search):
            visible = query in text
            self.grid.setRowHidden(i, not visible)
            if visible and first is None:
                first = i
        if first is None:
            self.grid.setCurrentCell(-1, -1)
            self.detail.clear()
        else:
            self.grid.setCurrentCell(first, 0)
        self._selection_changed()

    def _checked(self):
        if not self.report:
            return []
        return [i for i, row in enumerate(self.report["rows"])
                if row.get("can_plan_rebind") is True
                and self.grid.item(i, 0).checkState() == Qt.CheckState.Checked]

    def _toggle_batch(self):
        checked = self._checked()
        if not checked and any(self.grid.isRowHidden(i) for i in self._compared):
            return
        with QSignalBlocker(self.grid):
            for i in checked or self._compared:
                self.grid.item(i, 0).setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
        self._selection_changed()

    def _selection_changed(self):
        checked = self._checked()
        if self._receipt:
            self.selection.setText("本次换绑记录仅供核对。请重新预检后再操作。")
            return
        hidden = sum(self.grid.isRowHidden(i) for i in checked)
        self.check_batch.setVisible(bool(checked or self._compared))
        self.check_batch.setText("清空勾选" if checked else f"勾选本次对照 {len(self._compared)} 件")
        self.check_batch.setEnabled(bool(checked) or not any(self.grid.isRowHidden(i) for i in self._compared))
        self.review.setEnabled(bool(checked) and not hidden)
        if hidden:
            text = f"已勾选 {len(checked)} 件，其中 {hidden} 件被筛选隐藏。请清除筛选再复核。"
        elif checked:
            text = f"已勾选 {len(checked)} 件。重新预检会清空勾选。"
        else:
            text = "仅可勾选已核实且地址需要更改的控件，请检查类型、权限和换绑限制。"
        self.selection.setText(text)

    def _plan(self):
        indices = self._checked()
        if not indices or not self.review.isEnabled() or any(self.grid.isRowHidden(i) for i in indices):
            return
        report, overrides = self.report, self._overrides.copy()
        editor, executor = self.editors.currentData(), self.backend.executor
        request = dict(device=report["device"], tag_table=report["table_id"], bindings=[
            {k: report["rows"][i][k] for k in ("object_ref", "binding_tag", "address")} for i in indices])

        def plan():
            with executor.editor_request(selection=editor):
                return executor.plan_s7_rebind(request)

        def planned(result):
            if self.parentWidget()._closing:
                return
            if not self.isVisible():
                self._resolve(editor, result, False, report, overrides)
                return
            review = RebindReview(self, editor, result)
            review.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

            def decided(code):
                confirm = code == QDialog.DialogCode.Accepted and review.approved and self.isVisible()
                self._resolve(editor, result, confirm, report, overrides)

            review.finished.connect(decided)
            review.open()

        self._run("正在重新核实点表、工程和控件快照…", plan, planned)

    def _show_receipt(self, plan, result):
        """Show the ordered plan and outcome without retaining actionable refs."""
        count = result["confirmed"]
        clean_stop = result["state"] == "stopped" and result.get("stop_requested")
        trusted = result["state"] in ("applied", "needs_review") or clean_stop
        with QSignalBlocker(self.grid):
            self.grid.setHorizontalHeaderLabels(
                ["序号", "结果", "原设备", "原地址", "目标点位", "目标设备", "目标地址", "PLC 地址"])
            self.grid.setRowCount(len(plan["edits"]))
            for i, edit in enumerate(plan["edits"]):
                old, target = edit["current"], edit["changes"]
                if trusted and type(count) is int and i < count:
                    status = "已回读"
                elif clean_stop:
                    status = "未执行"
                else:
                    status = "待核实"
                cells = (str(edit["index"] + 1), status, old["device"], old["address"], edit["tag"],
                         target["device"], target["address"], edit["plc_address"])
                for j, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                    item.setToolTip(text)
                    self.grid.setItem(i, j, item)
                self._search.append(" ".join(cells).casefold())
                self._receipt.append(f"画布第 {cells[0]} 件  ·  {status}  ·  位置 ({old['x']}, {old['y']})\n"
                                     f"{cells[2]} {cells[3]} → {cells[5]} {cells[6]}  ·  {cells[4]}  {cells[7]}")
        self._filter()
        self._show_detail(self.grid.currentRow())

    def _step(self, plan_id, confirmed, total, canvas_index):
        # Queued events from a completed plan must not replace its receipt.
        monitor = self._monitor
        if not monitor or monitor.plan_id != plan_id or monitor.stop.is_set():
            return
        self.parentWidget().library_panel.rebind_count.setText(
            f"已核实 {confirmed}/{total} 件\n当前画布序号 {canvas_index}")

    def request_stop(self):
        if self._monitor:
            self._monitor.stop.set()
            panel = self.parentWidget().library_panel
            panel.stop_rebind.setEnabled(False)
            panel.rebind_count.setText("已请求停止，等待核实…")

    def _resolve(self, editor, plan, confirm, report, overrides):
        owner, executor = self.parentWidget(), self.backend.executor
        if owner._closing or owner._library_operation:
            return
        total = len(plan["edits"])
        monitor = None
        if confirm:
            # Keep the review window off the editor canvas during selection.
            self.hide()
            self._monitor = monitor = RebindMonitor(plan["plan_id"], Event(), self._progress.emit)
            panel = owner.library_panel
            panel.set_feedback()
            panel.rebind_count.setText(f"正在核对画布，合计 {total} 件")
            panel.stop_rebind.setEnabled(True)
            panel.rebind_progress.show()

        def resolved(result):
            if confirm:
                self._monitor = None
                owner.library_panel.rebind_progress.hide()
            if owner._closing:
                return
            state, count = result["state"], result["confirmed"]
            ok = state == "applied" and count == total and confirm
            if state == "cancelled" and not confirm:
                self._overrides = overrides
                self._render(report)
                self._message("计划已取消，未写入工程。")
                return
            if ok:
                message = f"已换绑并回读 {count} 件。请核对画面并自行保存工程。"
            elif state == "stopped" and result.get("stop_requested"):
                message = (f"已按要求停止。已核实 {count}/{total} 件，剩余 {total-count} 件未修改。"
                           "已修改项保留。请先核对画面，再重新预检。")
            else:
                progress = f"已核实 {count}/{total} 件" if count is not None else "完成数量未知"
                message = f"已停止（{state}），{progress}。请核对画面和弹窗后再预检。{result.get('message', '')}"
            self._message(message, error=not ok)
            self.detail.setPlainText(message)
            owner.append_log(message)
            owner.library_panel.set_feedback(message)
            if confirm:
                self._show_receipt(plan, result)
                self.open()

        self._run("正在逐件换绑并回读…" if confirm else "正在取消计划…",
                  lambda: resolve_plan(executor, editor, plan["plan_id"], confirm=confirm, monitor=monitor),
                  resolved)

    def _show_detail(self, index):
        self.assign.setEnabled(False)
        self.browse.setEnabled(False)
        if 0 <= index < len(self._receipt):
            self.detail.setPlainText(self._receipt[index])
            return
        if self.report and 0 <= index < len(self.report["rows"]):
            row = self.report["rows"][index]
            self.assign.setEnabled(bool(row.get("object_ref") and row["status"] != "unverified"))
            self.browse.setEnabled(self.assign.isEnabled() and bool(row.get("control")))
            self.detail.setPlainText(_present(row, self.report["rows"])[1])
