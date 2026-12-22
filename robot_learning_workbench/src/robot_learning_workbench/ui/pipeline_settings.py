"""One saved YAML buffer and compact input selectors for pipeline stages."""
from pathlib import Path
import json
import yaml
from PyQt6.QtCore import Qt,pyqtSignal,QProcess,QTimer
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton, QLineEdit, QSpinBox,
    QFileDialog, QComboBox, QDialog, QFrame, QSizePolicy, QStyle, QStyleOptionFrame, QStylePainter,
)
from .recipe_editor import RecipeEditorDialog
from .pipeline_scripts import DEFAULT_DECISION_FUNCTIONS, calibration_note, default_script, rebase_paths, with_recipe_guide
from .jobs import BackendJob
from .view import update_scene_revisions
from .theme import RECIPE_PANEL_STYLE
from ..recipe_editing import declared_scene_selection
from ..recipe import STAGE_SPECS, TRAIN_MODEL_INPUT, normalize_recipe_options, policy_model_path
from ..recipe_inputs import bind_result_inputs, mixed_dataset_selection


SELECTORS = {
    'annotation': ('dataset',),
    'datagen': ('dataset',),
    'train': ('dataset', 'training_config', 'policy', 'checkpoint'),
    'simulation_evaluation': ('policy',),
    'offline_validation': ('dataset', 'policy'),
    'hub_download': (),
    'hub_upload': ('artifact',),
    'real_evaluation': ('scene', 'policy', 'device_profile', 'calibration_profile', 'camera_config'),
}
SCENE_STAGES = tuple(stage for stage in SELECTORS if STAGE_SPECS[stage].scene_binding)
LABELS={'dataset':'입력 Dataset','training_config':'공식 Training JSON','policy':'Policy / Checkpoint','scene':'Scene Package (scene.json)',
        'checkpoint':'Resume Checkpoint','artifact':'업로드할 Dataset / Policy',
        'device_profile':'Follower 장치 Profile','calibration_profile':'하드웨어 캘리브레이션','camera_config':'Camera 설정'}


_STATE_TEXT = {'missing': '● 미선택', 'ready': '✓', 'optional': '○ 선택'}

_TRAIN_MODES = {
    'scratch': ('처음부터 학습',
                '두 체크포인트 칸을 비워 두세요. 새 정책 학습을 0스텝에서 시작합니다.'),
    'finetune': ('가중치로 새 학습',
                 '초기 가중치를 선택하세요. 새 데이터로 학습할 수 있고 스텝은 0부터 셉니다.'),
    'resume': ('학습 이어가기',
               '같은 데이터로 이어갈 체크포인트를 선택하세요. 학습 상태와 스텝을 복원합니다. '
               '4만에서 1만 스텝 더 학습하려면 JSON의 steps를 50000으로 설정하세요.'),
}
_TRAIN_PICKERS = {'policy': ('초기 가중치', 'finetune'), 'checkpoint': ('재개할 체크포인트', 'resume')}


def _model_type(path):
    """Read only the policy type from a local model or training configuration."""
    if not path.is_file():
        return None
    with path.open(encoding='utf-8-sig') as stream:
        config = json.load(stream)
    if isinstance(config, dict):
        policy = config.get('policy', config)
        if isinstance(policy, dict) and isinstance(policy.get('type'), str):
            return policy['type']
    return None


def _set_input_state(widget, state):
    if widget.property('inputState') != state:
        widget.setProperty('inputState', state)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


class _SceneCombo(QComboBox):
    """Elide the closed selector without changing the full item in the popup."""

    def initStyleOption(self, option):
        super().initStyleOption(option)
        bounds = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                             QStyle.SubControl.SC_ComboBoxEditField, self)
        # The expanded list and the note already show the engine names.
        value = self.currentData()
        if value and option.currentText.startswith(value + ' · '):
            option.currentText = value
        option.currentText = self.fontMetrics().elidedText(
            option.currentText, Qt.TextElideMode.ElideMiddle, max(0, bounds.width() - 4))


class _SettingsText(QLineEdit):
    """Show the start of long values at rest, retaining native text editing on focus."""

    def paintEvent(self, event):
        option = QStyleOptionFrame()
        self.initStyleOption(option)
        area = self.style().subElementRect(QStyle.SubElement.SE_LineEditContents, option, self)
        area.adjust(2, 0, -2, 0)
        value = self.text()
        if self.hasFocus() or self.fontMetrics().horizontalAdvance(value) <= area.width():
            super().paintEvent(event)
            return
        painter = QStylePainter(self)
        painter.drawPrimitive(QStyle.PrimitiveElement.PE_PanelLineEdit, option)
        value = self.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight, area.width())
        painter.drawItemText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             self.palette(), self.isEnabled(), value, QPalette.ColorRole.Text)


class _PathInput(QPushButton):
    def __init__(self, title):
        super().__init__()
        self.title = title
        self.detail = ''
        self.caption = title
        self.setAccessibleName(title)
        self.setObjectName('pathInput')
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def show_value(self, value, *, required, base, inactive_mode=None, mismatch=False, replaced=False):
        missing = bool(value and '://' not in value and not (base / value).exists())
        if inactive_mode:
            state, marker = 'optional', f'{inactive_mode} 전용'
        elif replaced:
            state, marker = 'missing', '새 결과 사용…'
        elif mismatch:
            state, marker = 'missing', '● 모델 불일치'
        elif missing or (required and not value):
            state, marker = 'missing', '● 경로 누락' if missing else _STATE_TEXT['missing']
        else:
            state = 'ready' if value else 'optional'
            marker = _STATE_TEXT[state]
        _set_input_state(self, state)
        self.caption = f'{self.title}  {marker}'
        self.detail = '원본이 교체됨' if replaced else Path(value).name if value else ''
        self.setToolTip(value or self.title)
        self.setAccessibleDescription(f'{marker} {value}')
        self._fit_text()

    def _fit_text(self):
        text = self.caption
        if self.detail:
            text += '\n' + self.fontMetrics().elidedText(
                self.detail, Qt.TextElideMode.ElideMiddle, max(1, self.width() - 20))
        self.setText(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_text()


class RecipeSettingsPanel(QWidget):
    """Common visual hierarchy for the Source and workflow Recipe forms."""

    def __init__(self, parent, *, script_placeholder):
        super().__init__(parent)
        self.setObjectName('recipePanel')
        self.setStyleSheet(RECIPE_PANEL_STYLE)
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 10, 10, 10)
        box.setSpacing(5)
        self._heading(box, 'Recipe')
        self.load_button = QPushButton('Recipe 불러오기')
        self.load_button.setObjectName('loadRecipe')
        box.addWidget(self.load_button)
        self.script_path = _SettingsText()
        self.script_path.setObjectName('scriptName')
        self.script_path.setAccessibleName('현재 Script')
        self.script_path.setReadOnly(True)
        self.script_path.setPlaceholderText(script_placeholder)
        box.addWidget(self.script_path)

        self._heading(box, '입력 항목')
        self.inputs_box = QVBoxLayout()
        self.inputs_box.setSpacing(4)
        box.addLayout(self.inputs_box)
        self._badges = {}
        box.addStretch()
        self._heading(box, '보조 도구')
        self.tools_grid = QGridLayout()
        self.tools_grid.setSpacing(4)
        for column in range(2):
            self.tools_grid.setColumnStretch(column, 1)
        box.addLayout(self.tools_grid)
        self.save_button = QPushButton('저장 및 적용')
        self.save_button.setObjectName('primaryAction')
        box.addWidget(self.save_button)
        self.reload_reason = ''
        self.replaced_input = None
        self.checked_script = None
        self.calibration_choices = {}
        self.calibration_options = []

    def add_calibration_inputs(self):
        for key, label in (('calibration_configuration', '하드웨어 캘리브레이션'), ('p2_configuration', 'Real/Sim 보정 캘리브레이션')):
            combo = _SceneCombo()
            combo.setAccessibleName(label)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.field_heading(label, combo)
            self.inputs_box.addWidget(combo)
            self.calibration_choices[key] = combo
            combo.activated.connect(lambda _, k=key: self.choose_calibration(k))

    def choose_calibration(self, key):
        value = self.calibration_choices[key].currentData()
        def edit(data):
            inputs = data.setdefault('inputs', {})
            if key == 'calibration_configuration':
                if value:
                    for legacy in ('device_profile','leader_device_profile','leader_calibration_profile',
                                   'source_robot_model','calibration_profile','camera_config','device_effective_calibration'):
                        inputs.pop(legacy, None)
                inputs.pop('p2_configuration', None)
            if value:
                inputs[key] = value
            else:
                inputs.pop(key, None)
            execution = data.setdefault('execution', {})
            if key == 'p2_configuration':
                execution['device_effective_enabled'] = value is not False
            else:
                execution.setdefault('device_effective_enabled', True)
        try:
            self.editor.update(edit)
        except (ValueError, TypeError, AttributeError, yaml.YAMLError) as error:
            self.error.emit('YAML을 먼저 수정하세요. ' + str(error))

    def sync_calibration(self, inputs, execution):
        direct = bool(inputs.get('calibration_configuration'))
        base = self.editor.path.parent if self.editor.path else self.directory
        for key, combo in self.calibration_choices.items():
            p2 = key == 'p2_configuration'
            options = [(row['label'], row['path']) for row in self.calibration_options if not p2 or row['p2']]
            value = inputs.get(key)
            path = str((base/value).resolve()) if value and isinstance(value, str) else None
            missing = path and not any(v == path for _, v in options)
            if missing:
                options.append((f'확인 필요 · {Path(path).parent.name}', path))
            default = 'Scene 보정 자동 선택' if p2 else '기존 입력 사용'
            if p2 and direct:
                options.append(('끄기', False))
            options.insert(0, (default, None))
            if options != [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]:
                combo.clear()
                for title, item in options:
                    combo.addItem(title, item)
            off = p2 and direct and execution.get('device_effective_enabled') is False
            combo.setCurrentIndex(len(options)-1 if off else combo.findData(path) if path else 0)
            combo.setToolTip('끄기' if off else path or default)
            combo.setEnabled(not p2 or direct)
            self.field_state(combo, 'missing' if missing else 'ready' if path else 'optional')

    @staticmethod
    def file_version(path):
        try:
            info = path.stat()
            return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        except OSError:
            return None

    def check_script(self):
        """Reprepare changed settings while idle. Never restart a job or accept a replaced result."""
        path = self.editor.path
        if not path or not self.load_button.isEnabled() or QApplication.activeModalWidget():
            return
        if hasattr(self, 'duration') and self.duration.hasFocus() and self.duration.isModified():
            return
        training = None
        if getattr(self, 'stage', None) == 'train' and not self.editor.dirty:
            try:
                training = self.file_version(path.parent / self.editor.data()['inputs']['training_config'])
            except (KeyError, TypeError, ValueError, yaml.YAMLError):
                pass
        key = path, self.editor.saved_sha256, self.editor.dirty, self.file_version(path), training
        before = self.checked_script
        if key == before:
            return
        self.checked_script = key
        try:
            changed = self.editor.disk_sha256() != self.editor.saved_sha256
            if changed and self.editor.dirty:
                raise ValueError('외부 변경과 편집이 겹칩니다. 다른 이름으로 저장하거나 Recipe를 다시 불러오세요.')
            if not self.editor.dirty and (changed or self.reload_reason or (
                    before and key[:3] == before[:3] and training != before[-1])):
                self.load_script(path)
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
            self.reload_reason = f'Recipe · {error}'
            self.changed.emit()

    def update_start(self, button, state, active):
        if active:
            reason = '진행 중인 작업이 끝난 뒤 시작하세요.'
        elif self.reload_reason:
            reason = self.reload_reason
        elif self.replaced_input:
            reason = '원본이 교체됨 · 새 결과 사용에서 입력을 다시 선택하세요.'
        elif getattr(self, 'invalid_selection', False):
            reason = '현재 단계의 Recipe를 다시 선택하세요.'
        elif self.editor.dirty:
            reason = 'Script 편집 중 · 저장 및 적용하세요.'
        elif self.editor.path is None or not self.editor.path.is_file():
            reason = 'Recipe 파일을 불러오거나 저장 및 적용하세요.'
        else:
            reason = ''
        button.setEnabled(not reason)
        button.setToolTip(reason)
        if not active and reason and not state.text():
            state.setText(reason)

    def choose_script_target(self, stage, dialog):
        parent = dialog or (self.yaml_dialog if self.yaml_dialog.isVisible() else self)
        initial = self.editor.path or self.directory / (stage + '.yaml')
        name, _ = QFileDialog.getSaveFileName(parent, 'Script 저장 및 적용', str(initial), 'YAML (*.yaml *.yml)')
        if not name:
            return None
        target = Path(name).absolute()
        if not target.suffix:
            target = target.with_suffix('.yaml')
        if target.suffix.lower() not in ('.yaml', '.yml'):
            raise ValueError('YAML 파일로 저장하세요.')
        # Do this before rebasing paths or changing any selections in the buffer.
        self.editor.check_save_target(target, workspace=self.workspace)
        return target

    def bind_script_inputs(self, data, base):
        normalize_recipe_options(data)
        if data['stage'] == 'train':
            mode = data['execution']['mode']
            if isinstance(mode, str) and mode in TRAIN_MODEL_INPUT:
                for key in _TRAIN_PICKERS:
                    if key != TRAIN_MODEL_INPUT[mode]:
                        data['inputs'].pop(key, None)
                        data.get('input_identities', {}).pop(key, None)
        def reselect(output):
            value = QFileDialog.getExistingDirectory(self, '동일 경로가 변경되었습니다. 이어쓸 Dataset을 다시 선택하세요.',
                                                     str(output.parent))
            return bool(value and Path(value).resolve() == output)
        bind_result_inputs(data, base, reselect_append=reselect)

    @staticmethod
    def _heading(box, title):
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName('settingsHeading')
        rule = QFrame()
        rule.setObjectName('settingsRule')
        rule.setFixedHeight(1)
        row.addWidget(label)
        row.addWidget(rule, 1)
        box.addLayout(row)

    def add_tool(self, button):
        button.setObjectName('panelTool')
        row, column = divmod(self.tools_grid.count(), 2)
        self.tools_grid.addWidget(button, row, column)

    def field_heading(self, title, widget):
        row = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName('fieldTitle')
        label.setBuddy(widget)
        row.addWidget(label, 1)
        badge = QLabel()
        badge.setObjectName('fieldState')
        self._badges[widget] = badge
        row.addWidget(badge)
        self.inputs_box.addLayout(row)

    def field_state(self, widget, state, caption=None):
        badge = self._badges[widget]
        badge.setText(caption or _STATE_TEXT[state])
        _set_input_state(badge, state)
        _set_input_state(widget, state)

    def text_input(self, title):
        field = _SettingsText()
        field.setAccessibleName(title)
        self.field_heading(title, field)
        self.inputs_box.addWidget(field)
        return field

    def add_scene_inputs(self):
        self.scene = _SceneCombo()
        self.scene.setObjectName('scenePicker')
        self.scene.setAccessibleName('Scene')
        self.scene.addItem('Scene 선택', None)
        self.field_heading('Scene', self.scene)
        self.open_scene = QPushButton('폴더…')
        self.open_scene.setObjectName('panelTool')
        self.open_scene.setToolTip('등록된 Scene 대신 폴더 직접 선택')
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(self.scene, 1)
        row.addWidget(self.open_scene)
        self.inputs_box.addLayout(row)
        self.revision = _SceneCombo()
        self.revision.setAccessibleName('Scene 버전 (Revision)')
        self.field_heading('Scene 버전 (Revision)', self.revision)
        for combo in (self.scene, self.revision):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.view().setMinimumWidth(400)
        self.inputs_box.addWidget(self.revision)
        self.revision_note = QLabel()
        self.revision_note.setObjectName('revisionNote')
        self.revision_note.setWordWrap(True)
        self.inputs_box.addWidget(self.revision_note)

    def scene_states(self, path, row, *, required, requested, engine, inputs, execution):
        exists = bool(path and (Path(path).is_file() or (Path(path) / 'project.yaml').is_file()))
        self.field_state(self.scene, 'ready' if exists else 'missing' if path or required else 'optional',
                         '● 경로 확인' if path and not exists else None)
        backend = 'isaac' if engine == 'isaaclab' else engine
        if row and (not backend or backend in row['engines']):
            self.field_state(self.revision, 'ready')
        elif requested or row:
            self.field_state(self.revision, 'missing', '● 확인 필요')
        else:
            self.field_state(self.revision, 'optional')
        self.scene.setToolTip(path or 'Scene 선택')
        self.revision.setToolTip(self.revision.currentText())
        if row and not inputs.get('calibration_configuration') and (ref:=row.get('calibration_set')):
            stage = getattr(self,'stage','source')
            action = calibration_note(ref, stage, inputs, execution)
            if stage == 'real_evaluation' and row.get('calibration_error'):
                action += ' · ' + row['calibration_error']
            if stage == 'source':
                action = 'Scene ' + action
            self.revision_note.setText(' · '.join(filter(None, [self.revision_note.text(), action])))
            self.revision_note.show()


class PipelineSettings(RecipeSettingsPanel):
    changed=pyqtSignal()
    apply_requested=pyqtSignal(object)
    error=pyqtSignal(str)

    def __init__(self,stage,python,workspace,engine,parent=None):
        super().__init__(parent, script_placeholder='아직 저장하지 않은 Script')
        self.stage=stage;self.python=python;self.workspace=Path(workspace).resolve();self.engine=engine
        self.stage_spec = STAGE_SPECS[stage]
        self.directory=self.workspace/'scripts'/stage;self.version=0;self.syncing=False;self.invalid_selection=False;self.query_version=None;self.query_operation=None
        box = self.inputs_box
        self.scene=None;self.scene_rows=[]
        if stage == 'train':
            self.train_mode = QComboBox()
            self.train_mode.setAccessibleName('학습 방식')
            self.train_mode.setPlaceholderText('학습 방식 선택')
            self.train_mode.setToolTip('Recipe를 불러오면 학습 방식과 저장된 체크포인트 경로가 자동으로 표시됩니다.')
            self.train_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.field_heading('학습 방식', self.train_mode)
            for mode in self.stage_spec.modes:
                self.train_mode.addItem(f'{_TRAIN_MODES[mode][0]} ({mode})', mode)
            box.addWidget(self.train_mode)
            self.train_mode.activated.connect(
                lambda index: self.edit_field('execution', 'mode', self.train_mode.itemData(index)))
            self.train_help = QLabel()
            self.train_help.setWordWrap(True)
            self.train_help.setTextFormat(Qt.TextFormat.PlainText)
            box.addWidget(self.train_help)
        if self.stage_spec.scene_binding:
            self.add_scene_inputs()
            if stage == 'real_evaluation':
                self.add_calibration_inputs()
            self.open_scene.clicked.connect(self.choose_scene)
            self.scene.currentIndexChanged.connect(self.select_scene)
            self.revision.currentIndexChanged.connect(self.select_revision)
        self.selectors={}
        for key in SELECTORS[stage]:
            title = 'scene.json 직접 지정' if key == 'scene' else LABELS[key]
            if stage == 'train' and key in _TRAIN_PICKERS:
                title = _TRAIN_PICKERS[key][0]
            button = _PathInput(title)
            button.clicked.connect(lambda _, k=key: self.choose_input(k))
            box.addWidget(button)
            self.selectors[key] = button
        fields = ()
        if self.stage_spec.hub_transfer:
            fields = (('inputs','repo_id','Repo ID'),('inputs','revision','Revision'))
        elif stage in ('simulation_evaluation', 'real_evaluation'):
            fields = (('execution','task_instruction','작업 문장'),)
        self.form_fields = {}
        for section,key,title in fields:
            field = self.text_input(title)
            field.textEdited.connect(lambda text,s=section,k=key:self.edit_field(s,k,text))
            self.form_fields[section,key] = field
        self.inference_device = None
        if 'inference_device' in self.stage_spec.optional_execution:
            self.inference_device = QComboBox()
            self.field_heading('추론 장치', self.inference_device)
            self.inference_device.addItems(['cuda:0', 'cpu', 'cuda', 'mps'])
            self.inference_device.setToolTip('생략 시 체크포인트의 inference_device를 따르고 없으면 기존 CPU 사용')
            self.inference_device.activated.connect(lambda _: self.edit_field(
                'execution', 'inference_device', self.inference_device.currentText().split()[0]))
            box.addWidget(self.inference_device)
        if stage == 'simulation_evaluation':
            self.sim_mode = QComboBox()
            self.sim_mode.addItems(['일반 Sim 평가', '전문가 교정 수집'])
            self.sim_mode.setToolTip('교정 수집은 MuJoCo 단일 환경에서만 지원합니다. 독립 평가에서 제외됩니다.')
            self.field_heading('실행 방식', self.sim_mode)
            box.addWidget(self.sim_mode)
            self.expert_round = QSpinBox()
            self.expert_round.setRange(1, 2147483647)
            self.expert_round.setPrefix('교정 라운드 ')
            box.addWidget(self.expert_round)
            self.sim_mode.activated.connect(self.select_sim_mode)
            self.expert_round.valueChanged.connect(lambda n: self.edit_field('execution', 'expert_round', n))
        self.real_mode = None
        if stage == 'real_evaluation':
            self.strategy = QComboBox()
            self.strategy.addItem('Base Rollout · 시간 지정', 'base')
            self.strategy.addItem('Episode Evaluation · 회차 저장', 'episodic')
            self.field_heading('평가 방식', self.strategy)
            box.addWidget(self.strategy)
            self.strategy.activated.connect(self.select_strategy)
            self.duration = QLineEdit()
            self.duration.setPlaceholderText('Base 실행 시간 (초)')
            self.duration.setToolTip('Base 실행 시간 (초)')
            self.duration.editingFinished.connect(self.set_duration)
            box.addWidget(self.duration)
            self.real_mode = QComboBox()
            self.field_heading('실행 모드', self.real_mode)
            self.real_mode.addItem('관측 · 추론 미리보기', 'observe_only')
            self.real_mode.addItem('실물 자율 구동', 'execute')
            self.real_mode.addItem('그리퍼 1회 · 별도 승인', 'gripper_once')
            box.addWidget(self.real_mode)
            self.real_mode.currentIndexChanged.connect(self.select_real_mode)
        self.load_button.clicked.connect(self.choose_script)
        placement = None
        if self.stage_spec.allows_objects:
            from .placement_editor import open_placement
            placement = lambda: open_placement(self, python, self.base())
            button = QPushButton('3D 물체 배치')
            button.clicked.connect(placement)
            self.add_tool(button)
        self.yaml_dialog = RecipeEditorDialog(self, self.save_and_apply, placement=placement, backend_python=python)
        self.editor = self.yaml_dialog.editor
        self.editor.text.setPlainText(default_script(stage,self.workspace,engine.currentText()))
        self.yaml_button = QPushButton('YAML 코드 보기')
        self.yaml_button.clicked.connect(self.yaml_dialog.open)
        self.error.connect(self.yaml_dialog.show_error)
        self.add_tool(self.yaml_button)
        self.save_button.clicked.connect(self.save_and_apply)
        self.editor.changed.connect(self.edited);self.engine.currentTextChanged.connect(self.engine_changed)
        self.query=BackendJob(python,self);self.query.finished.connect(self.received)
        self.project_query=BackendJob(python,self);self.project_query.finished.connect(self.project_revisions_received)
        self.pending_project_query=None;self.active_project_query=None
        self.task_query=BackendJob(python,self);self.task_query.finished.connect(self.task_received)
        self.task_version=None;self.task_pending=False;self.task_modules=getattr(parent,'modules',None)
        self.refresh_labels()

    def edit_field(self,section,key,text):
        try:
            self.update(lambda data:data.setdefault(section,{}).__setitem__(key,text))
        except (ValueError,AttributeError,yaml.YAMLError) as error:
            self.error.emit('YAML을 먼저 수정하세요: '+str(error))

    def edited(self):
        self.replaced_input = None
        self.version+=1;self.refresh_labels();self.changed.emit()

    def update(self,fn):
        self.editor.update(fn)

    def select_sim_mode(self, index):
        if index:
            self.edit_field('execution', 'expert_round', self.expert_round.value())
        else:
            try:
                self.update(lambda data: data.get('execution', {}).pop('expert_round', None))
            except (ValueError, AttributeError, yaml.YAMLError) as error:
                self.error.emit('YAML을 먼저 수정하세요: ' + str(error))

    def select_strategy(self, index):
        strategy = self.strategy.itemData(index)
        def change(data):
            opts = data.setdefault('execution', {})
            opts['strategy'] = strategy
            if strategy == 'base':
                for key in ('episodes','max_frames','timeout_s'):
                    opts.pop(key, None)
                opts.setdefault('duration_s', 20.0)
            else:
                opts.pop('duration_s', None)
                opts.setdefault('episodes', 1)
                opts.setdefault('max_frames', 300)
        self.update(change)

    def set_duration(self):
        if self.strategy.currentData() != 'base':
            return
        self.duration.setModified(False)
        try:
            import math
            value = float(self.duration.text())
            if not math.isfinite(value) or value <= 0:
                raise ValueError
            self.edit_field('execution', 'duration_s', value)
        except ValueError:
            self.refresh_labels()
            self.error.emit('Base 실행 시간은 0보다 큰 초 단위로 입력하세요.')

    def select_real_mode(self):
        mode = self.real_mode.currentData()
        if mode is not None:
            try:
                def edit(data):
                    opts = data.setdefault('execution', {})
                    opts.update(mode=mode, enable_motion=mode == 'execute')
                    if mode == 'gripper_once':
                        opts.pop('duration_s',None)
                        opts.update(strategy='episodic',episodes=1)
                self.update(edit)
            except (ValueError, AttributeError, yaml.YAMLError) as error:
                self.error.emit('YAML을 먼저 수정하세요: '+str(error))

    def set_inputs(self,values,*,publication=None):
        def edit(data):
            data.setdefault('inputs',{}).update(values)
            bind_result_inputs(data, self.base(), selected=values)
            if publication is not None:
                mixed_dataset_selection(values['dataset'], expected=publication,
                                        bound=data.get('input_identities', {}).get('dataset', {}))
        self.update(edit)

    def base(self):return self.editor.path.parent if self.editor.path else self.directory

    def refresh_train_mode(self, mode, inputs):
        index = self.train_mode.findData(mode) if isinstance(mode, str) else -1
        self.train_mode.setCurrentIndex(index)
        self.field_state(self.train_mode, 'ready' if index >= 0 else 'missing')
        if index < 0:
            self.train_help.setText('학습 방식을 선택하면 사용할 체크포인트가 표시됩니다.')
            return None, False
        active = TRAIN_MODEL_INPUT[mode]
        _, guide = _TRAIN_MODES[mode]
        mismatch = False
        selected = inputs.get(active)
        training = inputs.get('training_config')
        if isinstance(selected, str) and selected and isinstance(training, str) and training:
            try:
                expected = _model_type(self.base() / training)
                actual = _model_type(policy_model_path(self.base() / selected) / 'config.json')
            except (OSError, ValueError, RuntimeError):
                expected = actual = None
            if expected and actual and expected != actual:
                mismatch = True
                guide += f'\n학습 JSON은 {expected}, 체크포인트는 {actual}입니다. 같은 모델 종류를 선택하세요.'
        if any(inputs.get(key) for key in _TRAIN_PICKERS if key != active):
            guide += '\n비활성 칸의 경로는 YAML에 남아 있지만 이 학습 방식에 사용되지 않습니다.'
        self.train_help.setText(guide)
        return active, mismatch

    def refresh_labels(self):
        try:
            data=self.editor.data()
        except (ValueError,yaml.YAMLError):data={}
        inputs=data.get('inputs',{});inputs=inputs if isinstance(inputs,dict)else{}
        execution = data.get('execution', {})
        execution = execution if isinstance(execution, dict) else {}
        if self.inference_device is not None:
            device = execution.get('inference_device')
            if not isinstance(device, str):
                device = 'cpu'
                try:
                    path = self.base() / inputs['policy']
                    folder = path / 'pretrained_model' if (path / 'pretrained_model').is_dir() else path
                    device = json.loads((folder / 'config.json').read_text()).get('inference_device', 'cpu')
                except (KeyError, OSError, ValueError, AttributeError, TypeError):
                    device = '미확인'
                device = f'{device} · 기존 설정'
            while self.inference_device.count() > 4:
                self.inference_device.removeItem(4)
            if self.inference_device.findText(device) < 0:
                self.inference_device.addItem(device)
                if ' · ' in device:
                    self.inference_device.model().item(4).setEnabled(False)
            self.inference_device.setCurrentText(device)
        required = set(self.stage_spec.required_inputs)
        if self.stage == 'train':
            active, mismatch = self.refresh_train_mode(execution.get('mode'), inputs)
            if active:
                required.add(active)
        elif self.stage == 'real_evaluation':
            self.sync_calibration(inputs, execution)
            required.update(('scene', 'calibration_profile', 'camera_config'))
        for key,button in self.selectors.items():
            if key in ('device_profile', 'calibration_profile', 'camera_config'):
                button.setVisible(not inputs.get('calibration_configuration'))
            value=inputs.get(key,'');value=value if isinstance(value,str)else''
            # The file picker is an alternate way to fill the same Scene input.
            if key == 'scene' and Path(value).name != 'scene.json':
                value = ''
            if self.stage == 'train' and key in _TRAIN_PICKERS:
                button.setEnabled(key == active)
                button.show_value(value, required=key == active, base=self.base(), replaced=self.replaced_input==key,
                                  inactive_mode=_TRAIN_PICKERS[key][1] if key != active else None,
                                  mismatch=key == active and mismatch)
            else:
                button.show_value(value, required=key != 'scene' and key in required, base=self.base(), replaced=self.replaced_input==key)
        for (section,key),field in self.form_fields.items():
            group = data.get(section,{})
            value = group.get(key,'') if isinstance(group,dict) else ''
            if isinstance(value,str) and field.text()!=value:
                field.setText(value)
            present = isinstance(value, str) and bool(value.strip())
            explicit_task = key == 'task_instruction' and (key in execution or 'expert_round' in execution)
            self.field_state(field, 'ready' if present else 'missing' if key in required or explicit_task else 'optional')
            field.setToolTip(value if isinstance(value, str) else '')
        if self.stage == 'simulation_evaluation':
            expert = 'expert_round' in execution
            number = execution.get('expert_round', 1)
            self.sim_mode.setCurrentIndex(int(expert))
            self.expert_round.setVisible(expert)
            valid = type(number) is int and 1 <= number <= self.expert_round.maximum()
            self.field_state(self.sim_mode, 'ready' if valid else 'missing')
            if valid and self.expert_round.value() != number:
                blocked = self.expert_round.blockSignals(True)
                try:
                    self.expert_round.setValue(number)
                finally:
                    self.expert_round.blockSignals(blocked)
        if self.real_mode is not None:
            strategy = execution.get('strategy', 'episodic')
            self.strategy.setCurrentIndex(self.strategy.findData(strategy))
            self.duration.setVisible(strategy == 'base')
            # The input watcher refreshes labels while the operator is typing.
            if not (self.duration.hasFocus() and self.duration.isModified()):
                self.duration.setText(str(execution.get('duration_s', '')))
            mode = execution.get('mode', 'observe_only')
            blocked = self.real_mode.blockSignals(True)
            try:
                self.real_mode.setCurrentIndex(self.real_mode.findData(mode))
            finally:
                self.real_mode.blockSignals(blocked)
            self.field_state(self.real_mode, 'ready' if self.real_mode.currentIndex() >= 0 else 'missing')
        if self.scene is None:return
        engine=data.get('engine')
        if self.stage != 'real_evaluation':
            blocked=self.engine.blockSignals(True)
            try:self.engine.setCurrentIndex(self.engine.findText(engine)if isinstance(engine,str)else-1)
            finally:self.engine.blockSignals(blocked)
        path, project, requested = declared_scene_selection(inputs, self.base(), self.scene_rows)
        index = self.scene.findData(project) if project and (Path(project)/'project.yaml').is_file() else 0
        blocked=self.scene.blockSignals(True)
        try:
            name=Path(path).parent.name if path and Path(path).name=='scene.json'else Path(path).name if path else''
            fallback = 'Scene 선택'
            if path and index <= 0:
                if Path(path).is_file():
                    fallback = '외부 Scene · ' + name
                elif (Path(path) / 'project.yaml').is_file():
                    fallback = name
                else:
                    fallback = 'Scene 누락 · ' + name
            self.scene.setItemText(0, fallback)
            self.scene.setItemData(0,path if index <= 0 else None,Qt.ItemDataRole.ToolTipRole)
            self.scene.setCurrentIndex(max(0, index))
        finally:self.scene.blockSignals(blocked)
        old_project, old_revision = getattr(self, 'scene_pin', (None, None))
        row = update_scene_revisions(self.revision, self.revision_note,
            [row for row in self.scene_rows if row['project'] == project],
            requested if isinstance(requested, str) else None, engine,
            previous=old_revision if old_project == project else None)
        self.scene_pin = (project, self.revision.currentData())
        self.scene_states(path, row, required='scene' in required, requested=requested, engine=engine,
                          inputs=inputs, execution=execution)

    def set_busy(self,busy):
        self.setEnabled(not busy);self.engine.setEnabled(not busy)
        self.yaml_dialog.set_busy(busy)

    def check_inputs(self):
        if not self.isVisible() or not self.isEnabled():
            return
        self.check_script()
        if not self.isEnabled():
            return
        before = tuple(button.property('inputState') for button in self.selectors.values())
        rows = [row for row in self.scene_rows if Path(row['scene']).is_file()]
        removed = rows != self.scene_rows
        self.scene_rows = rows
        if removed:
            self.load_scene_options()
        else:
            self.refresh_labels()
        if removed or before != tuple(button.property('inputState') for button in self.selectors.values()):
            self.changed.emit()

    def showEvent(self,event):
        super().showEvent(event)
        if not hasattr(self, 'input_watch'):
            self.input_watch = QTimer(self)
            self.input_watch.setInterval(1000)
            self.input_watch.timeout.connect(self.check_inputs)
            self.input_watch.start()
        if self.scene is not None and self.isEnabled()and self.query.process.state()==QProcess.ProcessState.NotRunning:
            self.query_operation='scenes';self.query_version=self.version;self.query.start('pipeline_scenes',workspace=str(self.workspace))

    def engine_changed(self,*_):
        if self.syncing or not self.stage_spec.requires_engine:return
        try:
            engine = self.engine.currentText()
            row = self.selected_revision()
            def edit(data):
                data['engine'] = engine
                if row:
                    self.set_engine_config(data['inputs'], row, engine)
            self.update(edit)
            self.request_task()
        except Exception as error:self.error.emit('YAML을 먼저 수정하세요: '+str(error))

    def select_scene(self,*_):
        if self.syncing or not self.scene.currentData():return
        rows = [row for row in self.scene_rows if row['project'] == self.scene.currentData()]
        if rows:
            self.default_revision(rows[-1])

    def default_revision(self, row):
        latest = row.get('last_registered', row['revision'])
        if latest == row['revision']:
            self.use_revision(row)
            return
        def edit(data):
            inputs = data.setdefault('inputs', {})
            inputs.update(scene=row['project'], scene_revision=latest)
            inputs.pop('engine_config', None)
        self.update(edit)
        self.error.emit('최신 등록 Scene이 누락되었습니다. 사용할 버전을 직접 선택하세요.')

    def selected_revision(self):
        return next((row for row in self.scene_rows if row['project'] == self.scene.currentData()
                     and row['revision'] == self.revision.currentData()), None)

    def select_revision(self, *_):
        if row := self.selected_revision():
            self.use_revision(row)

    def set_engine_config(self, inputs, row, engine):
        key = 'isaac' if engine == 'isaaclab' else engine
        config = row['engine_config'].get(key)
        if config and self.stage_spec.scene_binding == 'registered' and self.stage_spec.requires_engine:
            inputs['engine_config'] = config
        else:
            inputs.pop('engine_config', None)

    def use_revision(self, row):
        if self.stage_spec.requires_engine and self.engine.currentText() not in ('mujoco', 'isaaclab'):
            self.refresh_labels()
            self.error.emit('YAML의 engine을 mujoco 또는 isaaclab으로 지정하세요.')
            return
        def edit(data):
            inputs = data.setdefault('inputs', {})
            inputs.update(scene=row['project'], scene_revision=row['revision'])
            if self.stage == 'real_evaluation' and not inputs.get('calibration_configuration') and row.get('calibration_inputs'):
                inputs.update(row['calibration_inputs'])
            self.set_engine_config(inputs, row, data.get('engine'))
        try:self.update(edit);self.request_task()
        except Exception as error:self.error.emit('YAML을 먼저 수정하세요: '+str(error))

    def choose_scene(self):
        folder=QFileDialog.getExistingDirectory(self,'Scene Project 또는 Export 폴더',str(self.workspace/'scenes'))
        if not folder:return
        root=Path(folder);matches=[r for r in self.scene_rows if Path(r['project'])==root or Path(r['scene']).parent==root]
        if (root/'project.yaml').is_file():
            self.refresh_project_revisions(root, select=True)
            return
        if matches:
            self.use_revision(matches[-1]);return
        if (root/'scene.json').is_file():
            try:self.change_scene_path(str(root/'scene.json'));self.request_task()
            except Exception as error:self.error.emit('YAML을 먼저 수정하세요: '+str(error))
            return
        self.error.emit('등록된 실행 Scene 또는 scene.json이 있는 Export 폴더를 선택하세요.')

    def change_scene_path(self, path):
        def edit(data):
            inputs = data.setdefault('inputs', {})
            inputs['scene'] = path
            inputs.pop('scene_revision', None)
            inputs.pop('engine_config', None)
        self.update(edit)

    def load_scene_options(self):
        blocked = self.scene.blockSignals(True)
        try:
            self.scene.clear()
            self.scene.addItem('Scene 선택', None)
            for path, name in {row['project']: row['name'] for row in self.scene_rows}.items():
                self.scene.addItem(name, path)
        finally:
            self.scene.blockSignals(blocked)
        self.refresh_labels()

    def refresh_project_revisions(self, project, *, select=False):
        self.pending_project_query = (str(project.resolve()), select, self.version)
        self.start_project_query()

    def start_project_query(self):
        if self.pending_project_query is None or self.project_query.process.state()!=QProcess.ProcessState.NotRunning:
            return
        self.active_project_query = self.pending_project_query
        self.pending_project_query = None
        self.project_query.start('pipeline_scenes',workspace=str(self.workspace),project_path=self.active_project_query[0])

    def project_revisions_received(self, response):
        if self.pending_project_query is not None:
            self.start_project_query()
            return
        project, select, version = self.active_project_query
        if not response.get('ok'):
            self.error.emit(response.get('error',{}).get('message','Scene 버전 조회 실패'))
            return
        rows = [row for row in response['result']['scenes'] if Path(row['scene']).is_file()]
        self.scene_rows = [row for row in self.scene_rows if row['project'] != project] + rows
        self.load_scene_options()
        if select and version == self.version and self.isEnabled():
            if rows:
                self.default_revision(rows[-1])
            else:
                self.error.emit('등록된 실행 Scene을 찾지 못했습니다.')

    def choose_input(self,key):
        from .paths import input_directory
        if self.query.process.state()!=QProcess.ProcessState.NotRunning:self.error.emit('입력 목록을 읽은 뒤 다시 선택하세요.');return
        if key == 'dataset' and self.stage_spec.dataset_format == 'replay':
            from .dataset_input import DatasetInputDialog
            dialog=DatasetInputDialog(self.python,self.workspace,self.stage,self)
            try:
                value=dialog.path if dialog.exec()==QDialog.DialogCode.Accepted else''
            finally:
                dialog.deleteLater()
        elif key in ('dataset','policy','checkpoint','artifact'):
            value=QFileDialog.getExistingDirectory(self,LABELS[key],str(input_directory(self.workspace,self.stage,key)))
        else:value,_=QFileDialog.getOpenFileName(self,LABELS[key],str(self.workspace),'JSON / YAML (*.json *.yaml *.yml)')
        if not value:return
        try:
            if key == 'dataset' and self.stage_spec.dataset_format == 'replay':
                def edit(data):
                    data.setdefault('inputs',{}).update(dataset=value,scene='');data['inputs'].pop('engine_config',None)
                    data['inputs'].pop('scene_revision',None)
                    bind_result_inputs(data, self.base(), selected={'dataset'})
                self.update(edit)
            elif key == 'scene':
                row = next((row for row in self.scene_rows if row['scene'] == str(Path(value).resolve())), None)
                if row:
                    self.use_revision(row)
                else:
                    self.change_scene_path(value)
            else:self.set_inputs({key:value})
        except Exception as error:self.error.emit('YAML을 먼저 수정하세요: '+str(error));return
        if key == 'dataset' and self.stage_spec.dataset_format == 'replay':
            self.query_version=self.version;self.query_operation='dataset';self.query.start('pipeline_dataset',workspace=str(self.workspace),path=value,stage=self.stage)

    def received(self,response):
        if not response.get('ok'):self.error.emit(response.get('error',{}).get('message','입력 조회 실패'));return
        data=response['result']
        if self.query_operation=='scenes':
            self.calibration_options = data.get('calibration_options', [])
            self.scene_rows = [row for row in self.scene_rows
                               if not Path(row['project']).is_relative_to(self.workspace / 'scenes')]
            paths = {row['project'] for row in data['scenes']}
            self.scene_rows = [row for row in self.scene_rows if row['project'] not in paths] + data['scenes']
            self.scene_rows = [row for row in self.scene_rows if Path(row['scene']).is_file()]
            self.load_scene_options();return
        if self.query_version!=self.version:return
        try:
            dataset = self.editor.data().get('inputs', {}).get('dataset')
            if dataset and not (self.base() / dataset).exists():
                self.changed.emit()
                return
        except (ValueError, TypeError, yaml.YAMLError):
            return
        self.update(lambda doc:(doc.__setitem__('engine',data['engine']),doc.setdefault('inputs',{}).update(data['inputs'])))
        self.request_task()

    def request_task(self):
        if not self.stage_spec.decision_role:return
        if not self.task_modules:return
        if self.task_query.process.state()!=QProcess.ProcessState.NotRunning:
            self.task_pending=True;return
        try:data=self.editor.data();path=data.get('inputs',{}).get('scene')
        except (ValueError,yaml.YAMLError):return
        if not path:return
        row = self.selected_revision()
        actual = row['scene'] if row else str((self.base()/path).resolve())
        if row and ('isaac' if data['engine'] == 'isaaclab' else data['engine']) not in row['engines']:
            return
        self.task_pending=False;self.task_version=self.version
        self.task_query.start('pipeline_task',path=actual,
            modules=self.task_modules,stage=self.stage,engine=data['engine'])

    def task_received(self,response):
        if self.task_pending:
            self.task_pending=False;self.request_task();return
        if self.task_version!=self.version:return
        if not response.get('ok'):
            self.error.emit(response.get('error',{}).get('message','Scene 작업 설정 조회 실패'));return
        result=response['result']
        if result['status']=='NO_TASK':return
        if result['status']!='CONFIGURED':
            self.error.emit('Scene 작업에 추가 구현이 필요합니다: '+'; '.join(result['needs']));return
        data = self.editor.data()
        role = self.stage_spec.decision_role
        default_name = DEFAULT_DECISION_FUNCTIONS[self.stage]
        current=data.get('functions',{});params=current.get(role,{}).get('params',{})
        blank=not current or (set(current)=={role} and current[role].get('function')==default_name
                              and params=={'object':'','target':''})
        if not blank:return
        def edit(doc):
            doc['functions']=result['functions']
            if self.stage=='simulation_evaluation' and not doc.setdefault('execution',{}).get('task_instruction'):
                doc['execution']['task_instruction']=result['instruction']
        self.update(edit)

    def choose_script(self):
        path,_=QFileDialog.getOpenFileName(self,'저장된 '+self.stage+' Script',str(self.directory),'YAML (*.yaml *.yml)')
        if path:
            try:self.load_script(path)
            except Exception as error:self.changed.emit();self.error.emit(str(error))

    def load_script(self,path):
        if not self.isEnabled():raise ValueError('현재 실행이 끝난 뒤 Script를 변경하세요.')
        try:
            text = Path(path).read_text(encoding='utf-8-sig')
            data = yaml.safe_load(text)
            self.validate_stage(data)
            self.editor.load(path, text=with_recipe_guide(self.stage, text))
        except Exception:
            self.invalid_selection=True;self.changed.emit();raise
        self.invalid_selection=False;self.reload_reason=''
        self.scene_pin = (None, None)
        value = data.get('inputs', {}).get('scene')
        if self.scene is not None and isinstance(value, str) and value:
            project = (Path(path).resolve().parent / value).resolve()
            if (project/'project.yaml').is_file():
                self.refresh_project_revisions(project)
        self.script_path.setText(self.editor.path.name);self.script_path.setToolTip(str(self.editor.path));self.refresh_labels();self.apply_requested.emit(self.editor.path)

    def validate_stage(self,data):
        if not isinstance(data,dict)or data.get('stage')!=self.stage:raise ValueError('stage: '+self.stage+'인 Script를 선택하세요.')
        if self.stage == 'real_evaluation':
            execution = data.get('execution', {})
            mode = execution.get('mode')
            if mode not in ('observe_only', 'execute', 'gripper_once') or execution.get('enable_motion', False) is not (mode == 'execute'):
                raise ValueError('Real Evaluation 실행 모드와 enable_motion 설정을 확인하세요.')

    def restore_run_script(self,raw,base,snapshot):
        """An archived Run becomes an unsaved draft; never edit its saved bytes."""
        text = raw.decode('utf-8-sig')
        data = rebase_paths(yaml.safe_load(text), base)
        self.editor.path=None;self.invalid_selection=False
        self.editor.set_data(data, template=with_recipe_guide(self.stage, text))
        self.script_path.setText('Run snapshot · '+snapshot.parent.name);self.script_path.setToolTip(str(snapshot))
        self.refresh_labels()

    def save_and_apply(self, *, dialog=None):
        if not self.isEnabled():self.error.emit('현재 실행이 끝난 뒤 저장하세요.');return
        try:
            data=self.editor.data();self.validate_stage(data)
            path = self.choose_script_target(self.stage, dialog)
            if not path:return
            row = self.selected_revision() if self.scene is not None else None
            inputs = data.get('inputs', {})
            pin = row and isinstance(inputs.get('scene'), str) and inputs['scene'] and not inputs.get('scene_revision') and (
                str((self.base()/inputs['scene']).resolve()) in (row['project'], row['scene']))
            if pin:
                inputs['scene_revision'] = row['revision']
                if str((self.base()/inputs['scene']).resolve()) == row['project']:
                    self.set_engine_config(inputs, row, data.get('engine'))
            opts = data.get('execution', {})
            if self.stage in ('simulation_evaluation', 'real_evaluation') and isinstance(opts.get('task_instruction'), str) and not opts['task_instruction'].strip():
                opts.pop('task_instruction')
            self.bind_script_inputs(data, self.base())
            if path.parent != self.base() or pin or data != self.editor.data():
                rebased = rebase_paths(data, self.base())
                if rebased != self.editor.data():
                    self.editor.set_data(rebased)
            self.editor.save(path);self.invalid_selection=False;self.reload_reason='';self.script_path.setText(path.name);self.script_path.setToolTip(str(path))
            if self.yaml_dialog.isVisible():self.yaml_dialog.accept()
            self.apply_requested.emit(path)
            return True
        except Exception as error:
            self.changed.emit();self.error.emit(str(error))
            if dialog is not None:raise
        return False
