"""Refit input selection beside the live capture history."""
from pathlib import Path

from PyQt6.QtCore import QProcess, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHeaderView, QLabel, QPlainTextEdit,
                             QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .refit_catalog import capture_catalog


class RefitInputs(QWidget):
    catalog_ready = pyqtSignal(str)

    def __init__(self, project, source, options, table, parent=None, *, python=None):
        super().__init__(parent)
        self.project = project
        self.current = table
        self.identity = None
        self.catalog_source = None
        self.job = None
        self.loading = False
        self.pending_catalog = None
        self.active_catalog = None
        self._archive_rows = []
        if python is not None:
            from robot_learning_workbench.ui.jobs import BackendJob
            self.job = BackendJob(python, self)
            self.job.finished.connect(self.catalog_received)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.source = QComboBox()
        self.source.setAccessibleName('기준 Scene')
        choices = {str(Path(row['scene']).resolve()): row['revision'] for row in options}
        path = str(Path(source).resolve())
        choices.setdefault(path, Path(path).parent.name)
        for filename, label in choices.items():
            self.source.addItem(label, filename)
        self.source.setCurrentIndex(self.source.findData(path))
        layout.addWidget(QLabel('기준 Scene'))
        layout.addWidget(self.source)
        self.empty = QLabel('이번 세션의 Pair가 없습니다. 고급 옵션에서 이전 촬영을 선택할 수 있습니다.')
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty)
        self.memo = QPlainTextEdit()
        self.memo.setPlaceholderText('Reconstruction Memo · 물체 배치, 외형 등 개선할 점')
        self.memo.setFixedHeight(60)
        layout.addWidget(self.memo)
        self.advanced_button = QPushButton('고급 옵션')
        self.advanced_button.setCheckable(True)
        layout.addWidget(self.advanced_button)
        self.advanced = QWidget()
        advanced_layout = QVBoxLayout(self.advanced)
        self.relock = QCheckBox('카메라가 물리적으로 이동함 (Side/Wrist 잠금부터 다시 수행)')
        advanced_layout.addWidget(self.relock)
        advanced_layout.addWidget(QLabel('다른 세션 추가 또는 이번 촬영의 비교·독립 평가 지정'))
        self.archive = self._table(['사용', '촬영 세션', '#', '시각', 'Real Side', 'Real Wrist'])
        advanced_layout.addWidget(self.archive)
        self.advanced.hide()
        self.advanced_button.toggled.connect(self.advanced.setVisible)
        self.advanced_button.toggled.connect(lambda visible: self.populate_archive() if visible else None)
        layout.addWidget(self.advanced)
        self.defaults = {}
        self.roles = {}

    def change_source(self):
        self.identity = None
        self.load_captures()

    def capture_rows(self):
        return [dict(id=row.get('id'), unix_ns=row.get('unix_ns')) for row in self.current.rows]

    @staticmethod
    def _table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(46)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setIconSize(QSize(66, 42))
        table.setFixedHeight(151)
        return table

    def load_captures(self):
        source = self.source.currentData()
        if self.job is None:
            self.show_catalog(source, capture_catalog(self.project.root, source, self.capture_rows()))
            return
        self.pending_catalog = (source, self.capture_rows())
        self.loading = True
        self.start_catalog()

    def start_catalog(self):
        if self.job.process.state() != QProcess.ProcessState.NotRunning or self.pending_catalog is None:
            return
        self.active_catalog, self.pending_catalog = self.pending_catalog, None
        source, sessions = self.active_catalog
        self.job.start('refit_captures', project=str(self.project.root), source=source, sessions=sessions)

    def catalog_received(self, response):
        source, _ = self.active_catalog
        if self.pending_catalog is not None:
            self.start_catalog()
            return
        self.loading = False
        if not response.get('ok'):
            self.identity = None
            self.catalog_ready.emit(response.get('error', {}).get('message', '촬영 목록을 읽지 못했습니다.'))
            return
        self.show_catalog(source, response['result'])
        self.catalog_ready.emit('')

    def show_catalog(self, source, catalog):
        sessions = {row['id']: (index, row) for index, row in enumerate(self.current.rows, 1) if row.get('id')}
        if self.catalog_source != source:
            self.catalog_source = source
            self.memo.setPlainText(catalog['memo'])
        self.identity = catalog['identity']
        previous_checks = {}
        column = self.current.columnCount() - 1
        for key, (index, _) in sessions.items():
            item = self.current.item(index-1, column)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                previous_checks[key] = item.checkState()
        previous_roles = {key: role.currentData() for key, role in self.roles.items()}
        self.defaults.clear()
        self.roles.clear()
        self.archive.setRowCount(0)
        current_pairs = catalog['current_pairs']
        archive_rows = catalog['archive_rows']
        layouts = catalog['layouts']
        for key, (index, _) in sessions.items():
            train = current_pairs.get(key, False)
            check = QTableWidgetItem()
            flags = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable
            check.setFlags(flags | Qt.ItemFlag.ItemIsEnabled if train else flags)
            check.setCheckState(previous_checks.get(key, Qt.CheckState.Checked) if train else Qt.CheckState.Unchecked)
            if train:
                self.defaults[key] = check
            check.setToolTip('정합에 사용할 촬영' if train else '저장·등록 상태 또는 기준 Scene을 확인하세요.')
            self.current.setItem(index-1, column, check)
        self.empty.setVisible(not sessions)
        self._archive_rows = sorted(archive_rows, key=lambda entry: (entry[0], str(entry[1][1])), reverse=True)
        self.layouts = layouts
        if self.advanced_button.isChecked():
            self.populate_archive()
            for key, choice in self.roles.items():
                index = choice.findData(previous_roles.get(key))
                if index >= 0:
                    choice.setCurrentIndex(index)

    @staticmethod
    def _cells(table, row, start, text, paths, cameras):
        from robot_learning_workbench.ui.snapshot_table import thumbnail

        for offset, label in enumerate(text):
            table.setItem(row, start + offset, QTableWidgetItem(str(label)))
        for offset, camera in enumerate(cameras):
            if camera in paths:
                icon = QIcon(thumbnail(paths[camera], 66, 42))
                table.setItem(row, start + len(text) + offset, QTableWidgetItem(icon, ''))

    def populate_archive(self):
        if self.archive.rowCount():
            return
        for session, (key, index, when, paths, train, eligible, seen) in self._archive_rows:
            row = self.archive.rowCount()
            self.archive.insertRow(row)
            choice = QComboBox()
            choice.addItem('기본 선택 따름' if key in self.defaults else '제외', None)
            if train and key not in self.defaults:
                choice.addItem('정합', 'train')
            if eligible:
                choice.addItem('별도 비교', 'validation')
                if not seen:
                    choice.addItem('독립 평가', 'independent')
            self.roles[key] = choice
            self.archive.setCellWidget(row, 0, choice)
            self._cells(self.archive, row, 1, [session, index, when], paths, ('side', 'wrist'))

    def selections(self):
        selected = {'train': [], 'validation': [], 'independent': []}
        for key in dict.fromkeys([*self.defaults, *self.roles]):
            choice = self.roles[key].currentData() if key in self.roles else None
            if choice is None and key in self.defaults and self.defaults[key].checkState() == Qt.CheckState.Checked:
                choice = 'train'
            if choice:
                selected[choice].append(key)
        return selected

    def request(self):
        captures = self.selections()
        chosen = captures['train'] + captures['validation']
        layouts = {self.layouts[key] for key in chosen}
        if len(layouts) > 1:
            raise ValueError('한 배치에서 촬영한 Capture를 선택하세요.')
        return {
            'scene_state_id': next(iter(layouts), None),
            'refit_capture_ids': chosen,
            'validation_capture_ids': captures['validation'],
            'independent_capture_ids': captures['independent'],
            'relock_cameras': self.relock.isChecked(),
            'refit_memo': self.memo.toPlainText(),
        }
