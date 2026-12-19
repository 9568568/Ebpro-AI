"""Search a pinned, device-scoped PLC table without creating thousands of widgets."""
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QTableView, QVBoxLayout,
)


ACCESS = {"read_only": "只读", "write_only": "只写", "read_write": "读写"}


class _Points(QAbstractTableModel):
    headers = ("点位名", "PLC 地址或路径", "寄存器", "类型", "权限", "设备列", "注释", "预检")

    def __init__(self, options, parent):
        super().__init__(parent)
        self.options = options
        self.columns = [(p["name"], p["address"], p["register"] or "—", p["data_type"],
                         ACCESS[p["access"]], p["device"] or "未填写", p["comment"],
                         "仅预检" if p.get("rebind_limit") else "可选" if p["selector"] else "已拦截")
                        for p in options]
        self.keys = [" ".join(cells).casefold() for cells in self.columns]
        self.visible = list(range(len(options)))

    def filter(self, query, eligible):
        words = query.casefold().split()
        self.beginResetModel()
        self.visible = [i for i, key in enumerate(self.keys)
                        if (not eligible or self.options[i]["selector"]) and all(w in key for w in words)]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        i = self.visible[index.row()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self.columns[i][index.column()]
        if role == Qt.ItemDataRole.ForegroundRole and not self.options[i]["selector"]:
            return QColor("#ffbf88")


class PointPicker(QDialog):
    def __init__(self, parent, options, device, canvas_index):
        super().__init__(parent)
        self.setObjectName("s7")
        self.setWindowTitle(f"选择点位  ·  {device}  ·  画布第 {canvas_index} 件")
        self.resize(parent.size())
        self.selector = None
        self.model = _Points(options, self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        top = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setClearButtonEnabled(True)
        self.query.setPlaceholderText("搜索点位名、地址、路径或注释，多个词用空格分隔")
        self.eligible = QCheckBox("仅可选点位")
        self.count = QLabel()
        top.addWidget(self.query, 1)
        top.addWidget(self.eligible)
        top.addWidget(self.count)
        layout.addLayout(top)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeader().setStretchLastSection(True)
        for i, width in enumerate((145, 178, 108, 85, 61, 104, 137, 74)):
            self.table.setColumnWidth(i, width)
        layout.addWidget(self.table, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFixedHeight(72)
        layout.addWidget(self.detail)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.choose = QPushButton("选用并重新预检")
        self.choose.setObjectName("compare")
        self.choose.setAutoDefault(False)
        self.choose.clicked.connect(self.accept)
        actions.addWidget(self.choose)
        layout.addLayout(actions)
        self.query.textChanged.connect(self._filter)
        self.eligible.toggled.connect(self._filter)
        self.table.selectionModel().selectionChanged.connect(self._selected)
        self._filter()
        self.query.setFocus()

    def _filter(self):
        self.model.filter(self.query.text(), self.eligible.isChecked())
        self.count.setText(f"{self.model.rowCount()} / {len(self.model.options)} 点")
        self.table.clearSelection()
        self._selected()

    def _selected(self):
        self.selector = None
        indices = self.table.selectionModel().selectedRows()
        if len(indices) == 1:
            i = self.model.visible[indices[0].row()]
            point = self.model.options[i]
            self.selector = point["selector"]
            detail = "  ·  ".join(value for value in self.model.columns[i][:-1] if value and value != "—")
            if not point["device"]:
                detail += "\n点表未填写设备，请核实点位归属。"
            if point["reason"]:
                detail += "\n" + point["reason"]
            if point.get("rebind_limit"):
                detail += "\n仅可选用预检。" + point["rebind_limit"]
        elif not self.model.options:
            detail = "该设备下没有点位。请核对工程别名、设备列和点表版本。"
        elif not self.model.visible:
            detail = "未找到匹配项。请调整搜索条件或取消仅可选点位筛选。"
        else:
            detail = "选中一行查看详情。选用后将按原画布快照重新核对整页，不会写入工程。"
        self.detail.setPlainText(detail)
        self.choose.setEnabled(self.selector is not None)

    def accept(self):
        if self.selector is not None:
            super().accept()
