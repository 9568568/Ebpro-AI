"""Review two point-table versions without enabling direct editor writes."""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ui.s7_picker import ACCESS

_STATUS = {"moved": "地址变化", "unchanged": "地址相同", "ambiguous": "有歧义",
           "blocked": "已拦截", "not_listed": "旧表未列出", "missing": "新表缺少原名"}


def _notes(change, row, overridden):
    notes = []
    if change.get("rebind_limit"):
        notes.append(change["rebind_limit"])
    if change.get("reason"):
        notes.append(change["reason"])
    if change.get("reused_by"):
        notes.append(f"原地址现由 {change['reused_by']} 使用")
    if change.get("formerly_used_by"):
        notes.append("新地址原属 " + "、".join(change["formerly_used_by"]))
    if change.get("verify_device") or change["baseline_point"].get("device_source") == "request":
        notes.append("设备列未填写")
    if change.get("access_changed"):
        notes.append("权限变化")
    if change.get("comment_changed"):
        notes.append("注释变化")
    for overlap in change.get("shared_words", []):
        side = "原地址" if overlap["side"] == "source" else "新地址"
        table = "旧表" if overlap["version"] == "baseline" else "新表"
        notes.append(f"{side}与{table}的 {'、'.join(overlap['tags'])} 共用存储区")
    if overridden:
        notes.append("已有手工选择")
    elif row["status"] != "unmatched" and not (
            row["status"] == "candidate" and row["tag"] == change["baseline_point"].get("tag")):
        notes.append("需核对原预检结果")
    return notes


def _point_text(label, point):
    if point.get("tag"):
        comment = point["comment"] + ("…" if point.get("comment_truncated") else "")
        return f"{label}  {point['tag']}  ·  {point['plc_address']}  ·  {ACCESS[point['access']]}  {comment}"
    if point.get("candidates"):
        return f"{label}  共 {point['candidate_count']} 个候选  {'、'.join(point['candidates'])}"
    return ""


class S7Comparison(QDialog):
    def __init__(self, parent, report, overrides):
        super().__init__(parent)
        self.setObjectName("s7")
        self.setWindowTitle("对照旧表  ·  仅供复核")
        self.resize(parent.size())
        self.options = {}
        self.selected = {}
        self._keys = []
        self._details = []
        rows = [(i, row) for i, row in enumerate(report["rows"]) if "table_change" in row]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        heading = QLabel()
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setWordWrap(True)
        canvas = report["canvas"]
        heading.setText(f"{canvas['project']}  ·  第 {canvas['window_no']} 页  ·  {report['device']}  ·  "
                        f"旧表 {report['baseline_tag_table'][-8:]} → 新表 {report['table_id'][-8:]}  ·  "
                        f"已核实 {len(rows)} 件控件")
        layout.addWidget(heading)
        filters = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索点位名、PLC 地址、注释或核实原因")
        self.query.setClearButtonEnabled(True)
        self.eligible = QCheckBox("仅看可选项")
        self.select_visible = QPushButton("勾选筛选结果")
        self.clear = QPushButton("清空勾选")
        for button in (self.select_visible, self.clear):
            button.setAutoDefault(False)
        filters.addWidget(self.query, 1)
        for control in (self.eligible, self.select_visible, self.clear):
            filters.addWidget(control)
        layout.addLayout(filters)
        self.grid = QTableWidget(len(rows), 6)
        self.grid.setHorizontalHeaderLabels(["序号", "旧表点位名", "画布地址", "新表同名地址", "对照结果", "需人工核实"])
        self.grid.verticalHeader().hide()
        self.grid.verticalHeader().setDefaultSectionSize(34)
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.grid.setWordWrap(False)
        self.grid.setShowGrid(False)
        self.grid.horizontalHeader().setStretchLastSection(True)
        for j, width in enumerate((68, 127, 116, 120, 94, 180)):
            self.grid.setColumnWidth(j, width)
        for i, (index, row) in enumerate(rows):
            change = row["table_change"]
            name = change["baseline_point"].get("tag", "—")
            notes = _notes(change, row, index in overrides)
            if change["status"] == "moved" and not notes:
                self.options[i] = (index, dict(object_ref=row["object_ref"], tag=name))
            cells = (str(row["canvas_index"]), name, row["current"]["address"],
                     change.get("target_register", "—"), _STATUS[change["status"]], "，".join(notes) or "—")
            detail = [_point_text("旧表", change["baseline_point"]),
                      _point_text("新表", change.get("target_point", {})), *notes]
            # After a partial migration a lamp can be absent from the old
            # export but already have a name at this address in the new one.
            current = row.get("current_point", {})
            if current.get("tag") and current != change.get("target_point"):
                detail.append(_point_text("按画布地址查新表", current))
            self._details.append("\n".join(filter(None, detail)))
            self._keys.append(" ".join((*cells, self._details[-1])).casefold())
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if j == 0 and i in self.options:
                    item.setCheckState(Qt.CheckState.Unchecked)
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                self.grid.setItem(i, j, item)
        layout.addWidget(self.grid, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFixedHeight(84)
        layout.addWidget(self.detail)
        actions = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        actions.addWidget(self.summary, 1)
        close = QPushButton("关闭")
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        self.preview = QPushButton()
        self.preview.setObjectName("compare")
        self.preview.setAutoDefault(False)
        self.preview.clicked.connect(self.accept)
        actions.addWidget(self.preview)
        layout.addLayout(actions)
        self.grid.itemChanged.connect(self._update)
        self.grid.currentCellChanged.connect(self._show_detail)
        self.query.textChanged.connect(self._filter)
        self.eligible.toggled.connect(self._filter)
        self.select_visible.clicked.connect(lambda: self._check(True))
        self.clear.clicked.connect(lambda: self._check(False))
        self._filter()

    def _show_detail(self):
        i = self.grid.currentRow()
        self.detail.setPlainText(self._details[i] if i >= 0 else "")

    def _filter(self):
        words = self.query.text().casefold().split()
        self._visible = set()
        for i, key in enumerate(self._keys):
            show = (not self.eligible.isChecked() or i in self.options) and all(w in key for w in words)
            self.grid.setRowHidden(i, not show)
            if show:
                self._visible.add(i)
        self.grid.setCurrentCell(min(self._visible, default=-1), 0)
        self._show_detail()
        self._update()

    def _check(self, checked):
        with QSignalBlocker(self.grid):
            for i in self.options:
                if not checked or i in self._visible:
                    self.grid.item(i, 0).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self._update()

    def _update(self):
        checked = {i for i in self.options if self.grid.item(i, 0).checkState() == Qt.CheckState.Checked}
        self.selected = {index: option for i, (index, option) in self.options.items() if i in checked}
        hidden = len(checked - self._visible)
        available = self._visible.intersection(self.options)
        self.select_visible.setEnabled(bool(available - checked))
        self.clear.setEnabled(bool(checked))
        self.summary.setText(f"已勾选 {len(checked)} 件，其中 {hidden} 件被隐藏。请清除筛选后再预检。"
                             if hidden else f"显示 {len(self._visible)} 件，可选 {len(available)} 件。重新预检不会写入工程。")
        self.preview.setText(f"重新预检 {len(self.selected)} 件")
        self.preview.setEnabled(bool(checked) and not hidden)
