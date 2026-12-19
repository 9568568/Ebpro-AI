"""Explicit approval of a pinned, read-only S7 change plan."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from core.canvas_changes import ChangeConflict
from core.public_messages import public_text
from core.s7_rebind import monitor_rebind


def resolve_plan(executor, editor, plan_id, *, confirm, monitor=None):
    """Called by the worker only. Preserve partial readback counts on conflicts."""
    try:
        with executor.editor_request(selection=editor), monitor_rebind(monitor):
            if confirm is True:
                return executor.apply_hmi_change(plan_id, confirm=True)
            return executor.apply_hmi_change(plan_id, cancel=True)
    except ChangeConflict as exc:
        # A replay can carry the previous plan's "applied" state. It is never
        # a fresh success for this request.
        state = "needs_review" if exc.details.get("state") == "needs_review" else "stopped"
        return dict(state=state, confirmed=exc.details.get("confirmed", 0),
                    message=public_text(exc))
    except Exception as exc:
        return dict(state="stopped", confirmed=None, message=public_text(exc))


class RebindReview(QDialog):
    def __init__(self, parent, editor, plan):
        super().__init__(parent)
        self.setObjectName("s7")
        self.setWindowTitle("复核西门子原位换绑")
        self.resize(parent.size())
        self.approved = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        edits = plan["edits"]
        heading = QLabel()
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setWordWrap(True)
        heading.setText(f"{plan['project']}  ·  第 {plan['window_no']} 页  ·  HWND {editor['hwnd']}  ·  "
                        f"点表 {plan['table_id'][-8:]}  ·  共 {len(edits)} 件")
        layout.addWidget(heading)
        self.grid = QTableWidget(len(edits), 8)
        self.grid.setHorizontalHeaderLabels(["序号", "位置", "原设备", "原地址", "目标设备", "目标点位",
                                             "PLC 地址", "目标地址"])
        self.grid.verticalHeader().hide()
        self.grid.verticalHeader().setDefaultSectionSize(34)
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.grid.setShowGrid(False)
        self.grid.setWordWrap(False)
        for j, width in enumerate((55, 95, 120, 112, 120, 143, 128, 113)):
            self.grid.setColumnWidth(j, width)
        self.grid.horizontalHeader().setStretchLastSection(True)
        writable = 0
        for i, edit in enumerate(edits):
            old, target = edit["current"], edit["changes"]
            kind = old.get("type")
            if kind == "bit_switch":
                use = f"位开关 · {old['mode']} · 读写"
                writable += 1
            elif kind == "numeric":
                use = f"数值框 · {old['data_format']} · " + ("启用输入" if old["input_enabled"] else "禁用输入")
                writable += int(old["input_enabled"])
            else:
                use = "位灯 · 只读"
            cells = (str(edit["index"]+1), f"{old['x']}, {old['y']}", old["device"], old["address"],
                     target["device"], edit["tag"], edit["plc_address"], target["address"])
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(f"{text}\n{use}")
                self.grid.setItem(i, j, item)
        layout.addWidget(self.grid, 1)
        note = ("确认后将逐件修改 EasyBuilder Pro 中的控件并回读。可在素材库查看进度或停止后续换绑。"
                "请保持目标控件和画布中心可见。"
                "失败即停，已修改项不会回滚。不会自动保存、下载工程或连接 PLC。")
        if writable:
            note += f"\n其中 {writable} 件为可写控件，请逐件核实读写权限和目标用途。"
        if any(edit["device_source"] == "request" for edit in edits):
            note += "\n部分点位未填写设备列，目标设备取自本次输入，请核对归属。"
        warning = QLabel(note)
        warning.setWordWrap(True)
        layout.addWidget(warning)
        line = QHBoxLayout()
        self.checked = QCheckBox("已逐项核对工程、页号、设备及目标地址")
        line.addWidget(self.checked)
        line.addStretch()
        self.cancel = QPushButton("取消计划")
        self.cancel.setDefault(True)
        self.cancel.clicked.connect(self.reject)
        line.addWidget(self.cancel)
        self.commit = QPushButton(f"确认换绑 {len(edits)} 件")
        self.commit.setObjectName("compare")
        self.commit.setAutoDefault(False)
        self.commit.setEnabled(False)
        self.checked.toggled.connect(self.commit.setEnabled)
        self.commit.clicked.connect(self._commit)
        line.addWidget(self.commit)
        layout.addLayout(line)

    def _commit(self):
        if self.checked.isChecked():
            self.approved = True
            self.accept()
