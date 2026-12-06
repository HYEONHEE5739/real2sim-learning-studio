"""Refit input selection beside the live capture history."""
from dataclasses import asdict
from pathlib import Path
import time

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHeaderView, QLabel, QPlainTextEdit,
                             QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .files import CATALOG_ERRORS, catalog_mapping
from .scene import local_path


class RefitInputs(QWidget):
    def __init__(self, project, source, options, table, parent=None):
        super().__init__(parent)
        self.project = project
        self.current = table
        self.identity = None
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
        from scene_contract.package import load_scene

        self.identity = None
        path = Path(self.source.currentData())
        if not path.is_relative_to(self.project.root):
            raise ValueError('기준 Scene이 선택한 프로젝트에 속하지 않습니다.')
        self.identity = asdict(load_scene(path).identity)
        saved = catalog_mapping(self.project.root/'working/reconstruction_memo.json')
        self.memo.setPlainText(saved.get('text', '') if saved.get('source_identity') == self.identity else '')
        self.load_captures()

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
        from .observations import rechecked_blur_images, view_quality_reasons

        path = Path(self.source.currentData())
        source = catalog_mapping(path.parent/'authored_scene.json')
        used = set(source.get('reconstruction_state', {}).get('input_image_ids', ()))
        # An exported Candidate can also carry previous comparison observations.
        for key in ('alignment_image_ids', 'alignment_validation_image_ids'):
            used.update(source.get('reconstruction_state', {}).get(key, ()))
        sessions = {row['id']: (index, row) for index, row in enumerate(self.current.rows, 1)
                    if row.get('id')}
        groups = {}
        for view in self.project.read_evidence(resolve=False)['images']:
            if view.get('snapshot_id') and view.get('capture_manifest'):
                groups.setdefault(view['snapshot_id'], []).append(view)
        checks = rechecked_blur_images(self.project, [view for views in groups.values() for view in views])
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
        layouts = {}
        archive_rows = []
        current_pairs = {}
        for key, views in groups.items():
            try:
                captures = {view['camera']: view for view in views}
                if len(views) != 2 or set(captures) != {'side', 'wrist'}:
                    continue
                manifest_path = local_path(self.project.root, views[0]['capture_manifest'])
                if not manifest_path.is_file() or any(v['capture_manifest'] != views[0]['capture_manifest'] for v in views):
                    continue
                manifest = catalog_mapping(manifest_path)
                if not manifest:
                    continue
                pair = manifest.get('pair_scene_identity')
                baseline = views[0].get('runtime_baseline') or views[0].get('runtime_baseline_ref')
                if baseline and not pair:
                    pair = baseline.get('scene_identity')
                    if not pair and baseline.get('pair_path'):
                        pair_path = local_path(self.project.root, baseline['pair_path'])
                        pair = catalog_mapping(pair_path).get('scene_identity')
                    if not pair:
                        continue
                if pair and pair != self.identity:
                    continue
                if any(not local_path(self.project.root, v['path']).is_file() for v in views):
                    continue
                layout_id = views[0]['scene_state_id']
                if any(v['scene_state_id'] != layout_id for v in views):
                    continue
                layouts[key] = layout_id
                index, live = sessions.get(key, (manifest_path.parent.name.removeprefix('capture_'), {}))
                saved_metadata = catalog_mapping(manifest_path.parent/'metadata.json') if not live else {}
                stamp = live.get('unix_ns') or saved_metadata.get('unix_ns')
                when = (time.strftime('%H:%M:%S', time.localtime(stamp/1e9)) if stamp else
                        time.strftime('저장 %H:%M:%S', time.localtime(manifest_path.stat().st_mtime)))
                paths = {}
                for camera, view in captures.items():
                    paths[camera] = local_path(self.project.root, view['path'])
                    baseline = view.get('runtime_baseline_ref') or view.get('runtime_baseline') or {}
                    if baseline.get('path'):
                        paths['sim_' + camera] = local_path(self.project.root, baseline['path'])
                seen = any(v['id'] in used for v in views)
                reasons = [reason for v in views for reason in view_quality_reasons(v, rechecked=checks)]
                eligible = not reasons and all(v.get('q_measured') is not None for v in views)
                train = eligible and not seen and all(v.get('split') != 'validation' for v in views)
                row = (key, index, when, paths, train, eligible, seen)
                archive_rows.append((manifest_path.parent.parent.name, row))
                if key in sessions and pair:
                    current_pairs[key] = train
            except (*CATALOG_ERRORS, OverflowError):
                continue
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
        for offset, label in enumerate(text):
            table.setItem(row, start + offset, QTableWidgetItem(str(label)))
        for offset, camera in enumerate(cameras):
            if camera in paths:
                icon = QIcon(QPixmap(str(paths[camera])).scaled(66, 42, Qt.AspectRatioMode.KeepAspectRatio,
                                                                 Qt.TransformationMode.SmoothTransformation))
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
