"""Choose datasets and review a backend-generated publication plan."""
from collections import Counter
import math
from pathlib import Path

import yaml
from PyQt6.QtCore import Qt, QProcess, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)
from scene_contract.atomic import write_atomic_bytes
from scene_contract.naming import numbered_path

from .jobs import BackendJob
from .paths import protected_destination


class DatasetMergeDialog(QDialog):
    def __init__(self,python,workspace,rows=(),parent=None):
        super().__init__(parent);self.workspace=Path(workspace);self.setWindowTitle('Dataset Merge');self.resize(760,440)
        layout=QVBoxLayout(self);layout.addWidget(QLabel('합칠 LeRobot Dataset을 둘 이상 선택하세요. 현재 편집 중인 데이터는 자동으로 포함하지 않습니다.'))
        self.list=QListWidget();self.list.setWordWrap(True);layout.addWidget(self.list,1)
        self.status=QLabel();self.status.setWordWrap(True);layout.addWidget(self.status)
        buttons=QHBoxLayout();layout.addLayout(buttons)
        add=QPushButton('외부 Dataset 폴더 추가');add.clicked.connect(self.browse);buttons.addWidget(add);buttons.addStretch()
        self.merge_button=QPushButton('선택 Dataset 합치기');self.merge_button.clicked.connect(self.accept);buttons.addWidget(self.merge_button)
        cancel=QPushButton('취소');cancel.clicked.connect(self.reject);buttons.addWidget(cancel)
        for row in rows:
            if row['category']=='lerobot'and row['readable']:self.add_item(Path(row['path']),row['name'],row['episodes'])
        self.list.itemChanged.connect(self.update_count);self.update_count()
        self.job=BackendJob(python,self);self.job.finished.connect(self.loaded);self.catalog_started=False

    def showEvent(self,event):
        super().showEvent(event)
        if not self.catalog_started:
            self.catalog_started=True;self.status.setText('LeRobot Dataset 목록을 읽는 중…');self.job.start('curation_datasets',workspace=str(self.workspace))

    def loaded(self,response):
        if not response.get('ok'):
            self.status.setText(response.get('error',{}).get('message','목록을 읽지 못했습니다. 외부 폴더를 추가할 수 있습니다.'));return
        for row in response['result']['datasets']:
            if row['category']=='lerobot'and row['readable']:self.add_item(Path(row['path']),row['name'],row['episodes'])
        self.update_count()

    def done(self,result):
        if self.job.process.state()!=QProcess.ProcessState.NotRunning:
            self.job.stop()
            if not self.job.process.waitForFinished(1000):self.job.process.kill();self.job.process.waitForFinished(1000)
        super().done(result)

    @property
    def paths(self):
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole)for i in range(self.list.count())if self.list.item(i).checkState()==Qt.CheckState.Checked]

    def add_item(self,path,name,episodes=None):
        path=str(path.resolve())
        if any(self.list.item(i).data(Qt.ItemDataRole.UserRole)==path for i in range(self.list.count())):return
        item=QListWidgetItem(name+(f' · {episodes} Episode'if episodes is not None else'')+'\n'+path)
        item.setData(Qt.ItemDataRole.UserRole,path);item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable);item.setCheckState(Qt.CheckState.Unchecked);self.list.addItem(item)

    def add_folder(self,path):
        path=Path(path).resolve()
        if not(path/'meta/info.json').is_file():self.status.setText('meta/info.json이 있는 LeRobot Dataset 최상위 폴더를 선택하세요.');return
        self.add_item(path,path.name);self.update_count()

    def browse(self):
        path=QFileDialog.getExistingDirectory(self,'추가할 LeRobot Dataset',str(self.workspace/'dataset'))
        if path:self.add_folder(path)

    def update_count(self,*_):
        count=len(self.paths);self.merge_button.setEnabled(count>=2);self.status.setText(f'{count}개 선택 · 출력 폴더는 다음 화면에서 선택합니다.')


def _plan_text(plan):
    split = ' · '.join(f'{key} {value}' for key, value in plan['split_counts'].items())
    excluded = Counter((item['source'], item['reason']) for item in plan['excluded'])
    lines = [
        f"원본 요청 {plan['requested_episodes']}회",
        f"발행 {plan['published_episodes']}구간 · {plan['published_frames']:,}프레임",
        '', '원본별 배정',
        *(f'{name}   {count}회' for name, count in plan['counts'].items()),
        '', '제외 사유' if excluded else '제외 없음',
        *(f'{source} · {reason}   {count}회' for (source, reason), count in excluded.items()),
        '', '발행 구간 분할', split, '', '카메라', ' + '.join(plan['cameras']),
        '', '발행 위치', plan['output'],
    ]
    if plan.get('output_conflict'):
        lines.extend(('', str(plan['output_conflict'])))
    return '\n'.join(lines)


def _mix_mode(spec):
    """Check that loading the form will not silently discard YAML fields."""
    if (not isinstance(spec, dict) or spec.get('kind') != 'lerobot_mix'
            or type(spec.get('schema_version')) is not int or spec['schema_version'] != 1
            or set(spec) - {'schema_version', 'kind', 'seed', 'sampling', 'sources', 'cameras',
                            'quality', 'feedback_evaluations', 'output'}):
        raise ValueError('버전 1의 lerobot_mix Recipe를 선택하세요.')
    sampling = spec.get('sampling')
    rows = spec.get('sources')
    if (not isinstance(sampling, dict) or sampling.get('unit') != 'source_episode'
            or set(sampling) - {'unit', 'total'} or not isinstance(rows, list) or not rows):
        raise ValueError('sampling 단위와 원본 목록을 확인하세요.')
    mode = 'weight' if 'total' in sampling else 'count'
    if any(not isinstance(row, dict) or set(row) != {'id', 'dataset', mode}
           or not isinstance(row['id'], str) or not isinstance(row['dataset'], str)
           or type(row[mode]) not in (int, float) for row in rows):
        raise ValueError('원본별 ID와 경로를 지정하고 고정 수량 또는 가중치와 총량을 사용하세요.')
    quality = spec.get('quality', {})
    feedback = spec.get('feedback_evaluations', [])
    output = spec.get('output')
    if (type(spec.get('seed')) is not int or type(sampling.get('total', 1)) is not int
            or spec.get('cameras') not in (['side'], ['side', 'wrist'], ['wrist', 'side'])
            or not isinstance(quality, dict) or set(quality) - {'max_command_idle_fraction', 'exclude_saturated_frames'}
            or type(quality.get('exclude_saturated_frames', False)) is not bool
            or type(quality.get('max_command_idle_fraction', 0)) not in (int, float)
            or not isinstance(feedback, list) or any(not isinstance(s, str) or not s.strip()
                                                     or s.splitlines() != [s] for s in feedback)
            or not isinstance(output, dict) or set(output) != {'directory'} or not isinstance(output['directory'], str)):
        raise ValueError('seed, 총량, 카메라, 품질, 참고 평가 및 발행 경로 형식을 확인하세요.')
    return mode


class DatasetMixDialog(QDialog):
    """Only an unchanged, successful preview can be sent to the writer."""

    train_requested = pyqtSignal(str)

    def __init__(self, python, workspace, parent=None):
        super().__init__(parent)
        self.python = python
        self.base_dir = self.workspace = Path(workspace).resolve()
        self.loaded = {}
        self.saved_path = self.saved_content = None
        self.job = self.plan = self.published = self.publication = None
        self.publishing = False
        self.setWindowTitle('학습 데이터 혼합')
        self.resize(1100, 650)
        layout = QVBoxLayout(self)
        panels = QHBoxLayout()
        layout.addLayout(panels, 1)
        self.form = QWidget()
        panels.addWidget(self.form, 3)
        left = QVBoxLayout(self.form)
        left.setContentsMargins(0, 0, 8, 0)

        def row(*items):
            line = QHBoxLayout()
            left.addLayout(line)
            for item in items:
                line.addWidget(QLabel(item) if isinstance(item, str) else item)

        def button(label, fn):
            widget = QPushButton(label)
            widget.setAutoDefault(False)
            widget.clicked.connect(fn)
            return widget

        row(button('Recipe 불러오기', self.load_recipe), button('Recipe 새로 저장', self.save_recipe))
        self.mode = QComboBox()
        self.mode.addItem('고정 수량', 'count')
        self.mode.addItem('가중치', 'weight')
        self.total = QLineEdit('1')
        self.seed = QLineEdit('0')
        row('배정 방식', self.mode, '가중치 총량', self.total, 'Seed', self.seed)
        row('원본 데이터 · 셀을 두 번 눌러 편집', button('폴더 추가', self.browse_source),
            button('선택 제거', self.remove_source))
        self.sources = QTableWidget(0, 3)
        self.sources.setHorizontalHeaderLabels(['고유 ID', 'Dataset 폴더', '수량'])
        self.sources.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.sources.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.sources.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        left.addWidget(self.sources, 2)
        self.cameras = QComboBox()
        self.cameras.addItems(['Side + Wrist', 'Side'])
        self.idle = QLineEdit()
        self.idle.setPlaceholderText('0~1 · 선택')
        self.saturation = QCheckBox('포화 프레임 제외')
        row('카메라', self.cameras, '유휴 비율 상한', self.idle, self.saturation)
        self.feedback = QPlainTextEdit()
        self.feedback.setPlaceholderText('평가 경로를 한 줄에 하나씩 입력하세요.')
        self.feedback.setMaximumHeight(84)
        row('참고 평가 · 출처만 기록하며 학습에서 제외', button('평가 추가', self.browse_feedback))
        left.addWidget(self.feedback)
        self.output = QLineEdit(str(numbered_path(self.workspace / 'dataset', 'mix')))
        row('새 발행 경로', self.output, button('상위 폴더…', self.browse_output))

        right = QVBoxLayout()
        panels.addLayout(right, 2)
        right.addWidget(QLabel('발행 계획'))
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setPlaceholderText('미리보기로 원본별 배정과 실제 발행 구간을 확인하세요.')
        right.addWidget(self.summary)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.preview_button = button('혼합 미리보기', lambda: self.start(False))
        self.publish_button = button('새 Dataset 발행', lambda: self.start(True))
        self.train_button = button('학습 입력으로 사용', lambda: self.train_requested.emit(self.published))
        self.close_button = button('닫기', self.reject)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        for widget in (self.preview_button, self.publish_button, self.train_button, self.close_button):
            actions.addWidget(widget)
        for edit in (self.total, self.seed, self.idle, self.output, self.feedback):
            edit.textChanged.connect(self.invalidate)
        self.saturation.toggled.connect(self.invalidate)
        self.sources.itemChanged.connect(self.invalidate)
        self.mode.currentIndexChanged.connect(self.invalidate)
        self.cameras.currentIndexChanged.connect(self.invalidate)
        self.invalidate()

    def invalidate(self):
        if self.publishing:
            return
        if self.job:
            job, self.job = self.job, None
            job.retire()
        self.plan = self.published = self.publication = None
        self.publish_button.setEnabled(False)
        self.train_button.setEnabled(False)
        self.preview_button.setEnabled(True)
        self.summary.clear()
        self.status.setText('상대 경로 기준 · ' + str(self.base_dir))
        weighted = self.mode.currentData() == 'weight'
        self.total.setEnabled(weighted)
        self.sources.horizontalHeaderItem(2).setText('가중치' if weighted else '수량')

    def _append(self, name, path, amount):
        i = self.sources.rowCount()
        self.sources.insertRow(i)
        for j, value in enumerate((name, path, amount)):
            self.sources.setItem(i, j, QTableWidgetItem(str(value)))
        self.sources.selectRow(i)

    def add_folder(self, path):
        if self.publishing:
            return
        path = Path(path).resolve()
        ids = {self.sources.item(i, 0).text() for i in range(self.sources.rowCount())}
        name, n = path.name, 1
        while name in ids:
            n += 1
            name = f'{path.name}_{n}'
        self._append(name, path, 1)

    def remove_source(self):
        if self.sources.currentRow() >= 0:
            self.sources.removeRow(self.sources.currentRow())
            self.invalidate()

    def browse_source(self):
        path = QFileDialog.getExistingDirectory(self, '원본 Dataset', str(self.workspace / 'dataset'))
        if path:
            self.add_folder(path)

    def browse_feedback(self):
        path = QFileDialog.getExistingDirectory(self, '참고한 평가', str(self.workspace / 'evaluation'))
        if path:
            self.feedback.appendPlainText(path)

    def browse_output(self):
        path = QFileDialog.getExistingDirectory(self, '발행 상위 폴더', str(self.workspace / 'dataset'))
        if path:
            self.output.setText(str(numbered_path(path, 'mix')))

    def recipe(self):
        def number(text):
            if text.strip().isdigit():
                return int(text)
            value = float(text)
            if not math.isfinite(value):
                raise ValueError(text)
            return value

        mode = self.mode.currentData()
        spec = {'schema_version': 1, 'kind': 'lerobot_mix', 'sampling': {'unit': 'source_episode'},
                'sources': [], 'cameras': ['side'] if self.cameras.currentIndex() else ['side', 'wrist'],
                'output': {'directory': self.output.text()}}
        if self.loaded.get('cameras') == ['wrist', 'side'] and not self.cameras.currentIndex():
            spec['cameras'] = self.loaded['cameras']
        if not self.sources.rowCount() or not self.output.text().strip():
            raise ValueError('원본과 새 발행 경로를 지정하세요.')
        quality = {}
        try:
            spec['seed'] = int(self.seed.text())
            if mode == 'weight':
                spec['sampling']['total'] = int(self.total.text())
            for i in range(self.sources.rowCount()):
                name, path, value = (self.sources.item(i, j).text() for j in range(3))
                spec['sources'].append({'id': name, 'dataset': path, mode: number(value)})
            if self.idle.text().strip():
                quality['max_command_idle_fraction'] = number(self.idle.text())
        except ValueError as exc:
            raise ValueError('Seed와 총량은 정수, 수량·가중치·유휴 비율은 숫자를 입력하세요.') from exc
        if self.saturation.isChecked() or 'exclude_saturated_frames' in self.loaded.get('quality', {}):
            quality['exclude_saturated_frames'] = self.saturation.isChecked()
        if quality or 'quality' in self.loaded:
            spec['quality'] = quality
        feedback = [p for p in self.feedback.toPlainText().splitlines() if p.strip()]
        if feedback or 'feedback_evaluations' in self.loaded:
            spec['feedback_evaluations'] = feedback
        return spec

    def load_recipe(self):
        name, _ = QFileDialog.getOpenFileName(self, '혼합 Recipe', str(self.base_dir), 'YAML (*.yaml *.yml)')
        if not name:
            return
        try:
            path = Path(name).resolve()
            content = path.read_bytes()
            spec = yaml.safe_load(content)
            mode = _mix_mode(spec)
        except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
            self.status.setText(str(exc))
            return
        self._set_recipe(path, content, spec, mode)

    def _set_recipe(self, path, content, spec, mode):
        self.saved_path, self.saved_content = path, content
        self.loaded, self.base_dir = spec, path.parent
        self.sources.setRowCount(0)
        self.mode.setCurrentIndex(self.mode.findData(mode))
        self.seed.setText(str(spec['seed']))
        self.total.setText(str(spec['sampling'].get('total', 1)))
        for item in spec['sources']:
            self._append(item['id'], item['dataset'], item[mode])
        self.cameras.setCurrentIndex(int(spec['cameras'] == ['side']))
        quality = spec.get('quality', {})
        self.idle.setText(str(quality.get('max_command_idle_fraction', '')))
        self.saturation.setChecked(quality.get('exclude_saturated_frames', False))
        self.feedback.setPlainText('\n'.join(spec.get('feedback_evaluations', [])))
        self.output.setText(spec['output']['directory'])
        self.invalidate()

    def save_recipe(self):
        name, _ = QFileDialog.getSaveFileName(self, '혼합 Recipe 새로 저장', str(self.base_dir / 'mix.yaml'),
                                              'YAML (*.yaml *.yml)')
        if not name:
            return
        try:
            path = Path(name)
            if path.suffix.lower() not in ('.yml', '.yaml'):
                path = path.with_suffix('.yaml')
            if protected_destination(path, backend_python=self.python, workspace=self.workspace):
                raise ValueError('보존 자료입니다. 다른 위치를 선택하세요.')
            spec = self.recipe()
            roots = [s['dataset'] for s in spec['sources']] + spec.get('feedback_evaluations', [])
            if any(path.resolve().is_relative_to((self.base_dir / p).resolve()) for p in roots):
                raise ValueError('원본 밖에 Recipe를 저장하세요.')
            if path.resolve().parent != self.base_dir:
                for row in spec['sources']:
                    row['dataset'] = str(self.base_dir / row['dataset'])
                spec['output']['directory'] = str(self.base_dir / spec['output']['directory'])
                if 'feedback_evaluations' in spec:
                    spec['feedback_evaluations'] = [str(self.base_dir / p) for p in spec['feedback_evaluations']]
            content = yaml.safe_dump(spec, allow_unicode=True, sort_keys=False).encode('utf-8')
            write_atomic_bytes(path, content, exclusive=True)
            self._set_recipe(path.resolve(), content, spec, self.mode.currentData())
            self.status.setText('저장됨 · ' + str(path))
        except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
            self.status.setText(str(exc))

    def start(self, publish):
        if self.job or (publish and not self.publish_button.isEnabled()):
            return
        if not publish:
            self.invalidate()
        try:
            if self.saved_path and self.saved_path.read_bytes() != self.saved_content:
                raise ValueError('저장된 Recipe가 변경되었습니다. 다시 불러오거나 새로 저장하세요.')
            args = dict(recipe=self.recipe(), workspace=str(self.workspace), base_dir=str(self.base_dir))
            if publish:
                args['expected_plan'] = self.plan
            job = self.job = BackendJob(self.python, self)
            job.finished.connect(lambda reply: self.finished_job(job, reply))
            self.publishing = publish
            self.form.setEnabled(not publish)
            self.close_button.setEnabled(not publish)
            self.preview_button.setEnabled(False)
            self.publish_button.setEnabled(False)
            self.status.setText('발행 중 · 완료까지 창을 유지합니다.' if publish else '혼합 계획 확인 중…')
            job.start('mix_publish' if publish else 'mix_preview', **args)
        except (ValueError, RuntimeError, OSError) as exc:
            if self.job:
                self.finished_job(self.job, {'error': {'message': str(exc)}})
            else:
                self.invalidate()
                self.status.setText(str(exc))

    def finished_job(self, job, reply):
        if self.job is not job:
            return
        self.job = None
        job.deleteLater()
        published, self.publishing = self.publishing, False
        self.form.setEnabled(True)
        self.close_button.setEnabled(True)
        self.preview_button.setEnabled(True)
        self.plan = None
        try:
            if not reply.get('ok'):
                raise ValueError(reply.get('error', {}).get('message', '혼합 실패'))
            result = reply['result']
            if published:
                self.publication = result['publication']
                self.published = result['output']
                self.status.setText('발행 완료 · ' + self.published)
                self.train_button.setEnabled(True)
            else:
                self.summary.setPlainText(_plan_text(result))
                self.plan = result
                self.publish_button.setEnabled(not result.get('output_conflict'))
                self.status.setText('발행 위치를 변경하세요.' if result.get('output_conflict') else '발행 계획을 확인하세요.')
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            self.summary.clear()
            self.status.setText('혼합 실패 · ' + str(exc))

    def done(self, result):
        if self.publishing:
            return
        if self.job:
            self.invalidate()
        super().done(result)
