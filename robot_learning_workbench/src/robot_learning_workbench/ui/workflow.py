"""Stage-local saved Recipe and existing Run IPC. Physics stays in backend Python."""
import json
from pathlib import Path
import uuid
import time
from PyQt6.QtCore import Qt,QTimer,QUrl,QProcess
from PyQt6.QtGui import QPixmap,QDesktopServices
from PyQt6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QFileDialog,QComboBox,QSpinBox,QDoubleSpinBox,QPlainTextEdit,QGridLayout,QSplitter,QScrollArea,QDialog,QProgressBar,QTreeWidget,QTreeWidgetItem
from .pipeline_settings import PipelineSettings
from .view import ppm_image
from .jobs import BackendJob
from .operations import run_outcome
from .paths import run_result_path
from ..run_view import exit_record_pending, fresh_preview_frames
from ..recipe import STAGE_SPECS


_DEDICATED_PAGES = frozenset({'source', 'capture', 'real_sim'})
_PREVIEW_KINDS = {'annotation': 'sim', 'datagen': 'sim', 'simulation_evaluation': 'sim', 'real_evaluation': 'real'}


class WorkflowPage(QWidget):
    def __init__(self,stage,python,modules,parent=None):
        super().__init__(parent)
        self.stage_spec = STAGE_SPECS[stage]
        if stage in _DEDICATED_PAGES:raise ValueError('Use the dedicated SourcePage or Session page')
        preview_kind = _PREVIEW_KINDS.get(stage)
        from .theme import STYLE
        from .view import LiveCameraView
        self.setStyleSheet(STYLE)
        self.stage=stage;self.workspace=Path(getattr(parent,'workspace',Path.cwd())).resolve();self.backend_python=python;self.modules=str(modules)
        self.handle=None;self.after_seq=0;self.request_id=None;self.ready=None;self.busy=False;self.stop_requested=False;self.cancel_command_id=None;self.cancel_queued=False;self.start_after_prepare=False;self.execution={};self.dataset_state='미확인';self.owned_runs=set()
        self.reset_frame_context()
        titles={'annotation':'Annotation','datagen':'Mimic / Datagen','train':'모델 학습','hub_download':'Hub 다운로드','hub_upload':'Hub 업로드','simulation_evaluation':'Sim 평가','offline_validation':'Offline Validation','real_evaluation':'Real Evaluation'}
        self.heading=QLabel(titles[stage]);self.heading.setObjectName('dashboardTitle');self.heading.hide()
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0);outer.setSpacing(4)
        self.splitter=QSplitter(Qt.Orientation.Horizontal);outer.addWidget(self.splitter,1)
        self.viewer=QWidget();self.viewer.setObjectName('workspaceCanvas');box=QVBoxLayout(self.viewer);box.setContentsMargins(0,0,0,0);box.setSpacing(4);self.splitter.addWidget(self.viewer)
        self.settings_scroll=QScrollArea();self.settings_scroll.setObjectName('settingsPanel');self.settings_scroll.setWidgetResizable(True);self.settings_scroll.setFixedWidth(240)
        self.engine=QComboBox(self);self.engine.addItems(['mujoco','isaaclab'])
        self.settings=PipelineSettings(stage,python,self.workspace,self.engine,self);self.editor=self.settings.editor
        self.settings_scroll.setWidget(self.settings);self.splitter.addWidget(self.settings_scroll)
        self.splitter.setChildrenCollapsible(False);self.splitter.setStretchFactor(0,1);self.splitter.setStretchFactor(1,0);self.splitter.setSizes([850,240])
        if stage=='real_evaluation':
            status = QLabel('observe_only로 정책 출력을 미리 봅니다. execute를 선택하고 시작 시 승인하면 실제 Follower가 움직입니다.')
            status.setObjectName('safetyBanner')
            status.setWordWrap(True)
            box.addWidget(status)
            review_row = QHBoxLayout()
            self.inverse_status = QLabel('정합 미선택')
            self.inverse_status.setWordWrap(True)
            review_row.addWidget(self.inverse_status,1)
            self.review_inverse = QPushButton('역변환 검증·승인')
            self.review_inverse.clicked.connect(lambda: self.inverse_action('review'))
            self.revoke_inverse = QPushButton('승인 취소')
            self.revoke_inverse.clicked.connect(lambda: self.inverse_action('revoke'))
            review_row.addWidget(self.review_inverse)
            review_row.addWidget(self.revoke_inverse)
            box.addLayout(review_row)
            self.inverse_job = BackendJob(python,self)
            self.inverse_job.finished.connect(self.inverse_finished)
        self.state=QLabel('입력을 선택하거나 Script를 불러오세요.');self.state.setWordWrap(True);self.state.setStyleSheet('background: transparent; padding: 6px;')
        self.action_card=QWidget();self.action_card.setObjectName('actionCard');actions=QHBoxLayout(self.action_card);actions.addWidget(self.state,1);box.addWidget(self.action_card)
        self.start_button=QPushButton({'annotation':'Annotation 시작','datagen':'데이터 생성 시작','train':'학습 시작','simulation_evaluation':'Sim 평가 시작','real_evaluation':'Policy 관측 시작','offline_validation':'Validation 시작','hub_download':'다운로드 시작','hub_upload':'업로드 시작'}[stage]);self.start_button.setObjectName('primaryAction')
        self.inspect_button = QPushButton('상세 검사')
        self.inspect_button.clicked.connect(lambda: self.apply_script(self.editor.path, inspect=True))
        actions.addWidget(self.inspect_button)
        self.cancel_button=QPushButton('현재 workflow 중지');self.cancel_button.setObjectName('stopAction');actions.addWidget(self.start_button);actions.addWidget(self.cancel_button)
        if stage == 'train':
            self.preflight = QTreeWidget()
            self.preflight.setRootIsDecorated(False)
            self.preflight.setHeaderLabels(['학습 준비', '항목', '예상', '입력값', '조치'])
            self.preflight.setMaximumHeight(220)
            self.preflight.setWordWrap(True)
            self.preflight.hide()
            box.addWidget(self.preflight)
        self.start_button.setEnabled(False);self.cancel_button.setEnabled(False);self.start_button.clicked.connect(self.start_run);self.cancel_button.clicked.connect(self.cancel_run)
        self.mark_event=QComboBox();self.mark_event.setEditable(True);self.mark_event.addItem('grasp')
        self.commands={};self.mark_frame=QSpinBox();self.mark_frame.setRange(1,1000000);self.manual_controls=QWidget();controls=QGridLayout(self.manual_controls);box.addWidget(self.manual_controls);self.manual_controls.hide()
        if stage=='annotation':
            controls.addWidget(self.mark_event,1,0);self.mark_frame.setMaximumWidth(110);controls.addWidget(self.mark_frame,1,1)
            for i,(kind,text) in enumerate([('pause','일시정지'),('resume','재생'),('step','한 스텝'),('mark','Event 표시'),('skip','Episode 건너뛰기')]):
                button=QPushButton(text);button.setEnabled(False);button.clicked.connect(lambda _,k=kind:self.command(k));controls.addWidget(button,0,i);self.commands[kind]=button
        elif stage == 'simulation_evaluation':
            self.build_expert_controls(controls)
        self.preview_env=QSpinBox();self.preview_env.setMaximumWidth(80);self.preview_env.setRange(0,0);self.preview_env.valueChanged.connect(self.select_preview)
        if preview_kind == 'sim':
            env_row=QHBoxLayout();box.addLayout(env_row);env_row.addWidget(QLabel('Preview Env'));env_row.addWidget(self.preview_env);env_row.addStretch()
        self.progress_bar=QProgressBar();self.progress_bar.setRange(0,1);self.progress_bar.setValue(0);self.progress_bar.setFormat('Worker 대기');self.progress_text=QLabel('');self.progress_text.setWordWrap(True)
        if preview_kind or stage == 'train':box.addWidget(self.progress_bar);box.addWidget(self.progress_text)
        self.env_progress = None
        if preview_kind == 'sim':
            self.env_progress = QTreeWidget()
            self.env_progress.setHeaderLabels(['환경', '시도', '성공', '실패', '상태', 'Episode', '프레임'])
            self.env_progress.setRootIsDecorated(False)
            self.env_progress.setUniformRowHeights(True)
            self.env_progress.setMaximumHeight(120)
            self.env_progress.hide()
            box.addWidget(self.env_progress)
        self.media_splitter=QSplitter(Qt.Orientation.Vertical);box.addWidget(self.media_splitter,1)
        self.preview_card=QWidget();self.preview_card.setObjectName('previewCard');grid=QGridLayout(self.preview_card)
        grid.setContentsMargins(0,0,0,0);grid.setSpacing(4);self.media_splitter.addWidget(self.preview_card)
        self.previews={};self.sim_previews={}
        for col,name in enumerate(('side','wrist')):
            title=(preview_kind or 'sim').upper() + ' ' + name.upper()
            self.previews[name]=LiveCameraView('영상 없음',title=title)
            self.previews[name].setMinimumSize(120,90)
            grid.addWidget(self.previews[name],0,col)
            grid.setColumnStretch(col,1)
        if stage == 'real_evaluation':
            from PyQt6.QtGui import QShortcut, QKeySequence
            self.round_target = self.round_phase = self.round_pending = self.round_consent = None
            self.round_next = QPushButton('회차 종료·저장 (→)')
            self.round_retry = QPushButton('폐기·다시 (←)')
            self.cancel_button.setText('전체 종료 (Esc)')
            self.round_next.clicked.connect(self.advance_round)
            self.round_retry.clicked.connect(lambda: self.send_round_command('discard'))
            for index, button in enumerate((self.round_next, self.round_retry)):
                controls.addWidget(button, 0, index)
                button.setEnabled(False)
            self.preview_card.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            for key, button in (('Right', self.round_next), ('Left', self.round_retry), ('Escape', self.cancel_button)):
                shortcut = QShortcut(QKeySequence(key), self.preview_card)
                shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                shortcut.setAutoRepeat(False)
                shortcut.activated.connect(button.click)
        self.preview_card.setVisible(preview_kind is not None)
        self.log_card=QWidget();self.log_card.setObjectName('logCard');log_box=QVBoxLayout(self.log_card);self.media_splitter.addWidget(self.log_card)
        tools=QGridLayout();log_box.addLayout(tools);tools.addWidget(QLabel('진행 / 오류 로그'),0,0)
        self.result_button=QPushButton('결과 상세');self.result_button.clicked.connect(self.open_result);tools.addWidget(self.result_button,0,1)
        self.reopen_button=QPushButton('기존 Run 열기');self.reopen_button.clicked.connect(self.reopen_run);tools.addWidget(self.reopen_button,0,2)
        self.followup = None
        if stage in ('datagen', 'simulation_evaluation', 'real_evaluation'):
            self.followup = QPushButton('학습 데이터 혼합' if stage == 'datagen' else '평가 비교')
            self.followup.hide()
            tools.addWidget(self.followup, 1, 0, 1, 3)
        self.loss_chart=None
        if stage=='train':
            from .learning import LossChart
            self.loss_chart=LossChart();self.loss_chart.hide();loss_button=QPushButton('학습 Loss 그래프');loss_button.clicked.connect(self.show_loss);tools.addWidget(loss_button,1,0)
        self.log=QPlainTextEdit();self.log.setObjectName('console');self.log.setReadOnly(True);self.log.setMaximumBlockCount(1000);log_box.addWidget(self.log)
        self.media_splitter.setStretchFactor(0,3);self.media_splitter.setStretchFactor(1,1);self.media_splitter.setSizes([560,126])
        self.job=BackendJob(python,self);self.job.finished.connect(self.job_finished);self.job.log.connect(self.log.appendPlainText);self.operation=None
        self.timer=QTimer(self);self.timer.setInterval(34);self.timer.timeout.connect(self.poll);self.generations={}
        self.exit_deadline=None
        self.settings.changed.connect(self.invalidate);self.settings.error.connect(self.show_error);self.settings.apply_requested.connect(self.apply_script)
        if stage=='train':
            button = QPushButton('학습 JSON 편집')
            button.setToolTip('공식 Training JSON 편집')
            button.setAccessibleName('공식 Training JSON 편집')
            self.settings.add_tool(button)
            button.clicked.connect(self.edit_training_json)
        if self.stage_spec.hub_transfer:
            from .hub import HubActions
            self.hub_actions = HubActions(self)
            self.hub_actions.resolve_button.setObjectName('panelTool')
            self.hub_actions.create_button.setObjectName('panelTool')
            self.hub_actions.layout().setSpacing(self.settings.tools_grid.spacing())
            self.settings.tools_grid.addWidget(self.hub_actions, self.settings.tools_grid.rowCount(), 0, 1, 2)
        self.buttons()

    def inverse_inputs(self):
        data = self.editor.data()
        inputs = data['inputs']
        row = self.settings.selected_revision()
        base = self.settings.base()
        if selected := inputs.get('calibration_configuration'):
            config = (base/selected).resolve()
        elif device := inputs.get('device_profile'):
            config = (base/device).resolve().parent/'capture.yaml'
        elif row:
            from ..robot.registration import bound_configuration
            config = bound_configuration(row['project'],self.workspace)
        else:
            config = None
        if not config:
            raise ValueError('검증할 Follower 하드웨어 캘리브레이션을 선택하세요.')
        scene = row['scene'] if row else str((base/inputs.get('scene','')).resolve())
        return dict(configuration=str(config),scene=scene)

    def inverse_action(self, action, **values):
        from PyQt6.QtWidgets import QMessageBox
        try:
            if action != 'revoke' and self.active():
                raise ValueError('관측을 마친 뒤 검증 결과를 확인하세요.')
            selection = self.inverse_inputs()
            if action == 'revoke':
                if QMessageBox.question(self,'역변환 승인 취소',
                        Path(selection['configuration']).parent.name+'의 승인을 취소할까요? 이후 실물 명령은 차단됩니다.'
                        )!=QMessageBox.StandardButton.Yes:
                    return
            elif not self.editor.data().get('execution',{}).get('device_effective_enabled',True):
                raise ValueError('사용자가 보정을 끔 · 자동 선택을 켜세요.')
            self.inverse_selection = selection
            self.inverse_job.start('inverse_review', action=action, **selection, **values)
            self.inverse_status.setText('로컬 승인 상태 확인 중…')
        except (KeyError,OSError,RuntimeError,ValueError) as error:
            self.inverse_status.setText(str(error))

    def inverse_finished(self, response):
        from PyQt6.QtWidgets import QMessageBox,QInputDialog
        if not response.get('ok'):
            self.inverse_status.setText('확인 필요 · '+response.get('error',{}).get('message','검증 오류'))
            return
        try:
            if self.inverse_selection != self.inverse_inputs():
                raise ValueError('선택이 바뀌었습니다. 현재 장치를 다시 검토하세요.')
        except (ValueError,KeyError,OSError) as error:
            self.inverse_status.setText(str(error))
            return
        result = response['result']
        if 'approved' in result:
            self.inverse_status.setText(result['status'])
            return
        target = result['target']
        self.inverse_status.setText(result.get('status') or ' · '.join(result['issues']) or '독립 자세 검증 완료 · 검토자 승인 대기')
        dialog = QDialog(self)
        dialog.setWindowTitle('역변환 검증 · 장치 명령 없음')
        dialog.resize(760,540)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('Follower '+target['setup']['usb_identity']['serial']+' · 6축 순서 '+
                                 ' / '.join(target['setup']['axis_order'])))
        summary = QPlainTextEdit()
        summary.setReadOnly(True)
        summary.setPlainText(json.dumps({k:result[k] for k in ('reviewer','approved_at','issues','holdout_q','rows') if k in result},ensure_ascii=False,indent=2)
                             +'\n'+json.dumps(target,ensure_ascii=False,indent=2))
        layout.addWidget(summary)
        layout.addWidget(QLabel('독립 자세 순서대로 현장 실측 정수 RAW와 별도 측정한 기준 모델 각도(rad)를 입력하세요.'))
        evidence = QPlainTextEdit()
        sample = dict(inspection='',measurements=[dict(raw=[],model_q=[]) for _ in result['holdout_q']])
        evidence.setPlainText(json.dumps(result.get('evidence',sample),ensure_ascii=False,indent=2))
        layout.addWidget(evidence)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        load = QPushButton('점검 자료 불러오기')
        check = QPushButton('오차·도달 범위 검증')
        approve = QPushButton('역변환 승인')
        for button in (load,check,approve):
            buttons.addWidget(button)
        approve.setEnabled(result['valid'])
        evidence.textChanged.connect(lambda: approve.setEnabled(False))

        def load_data():
            path = QFileDialog.getOpenFileName(dialog,'현장 점검 자료',str(self.workspace),'JSON (*.json)')[0]
            if path:
                try:
                    evidence.setPlainText(Path(path).read_text())
                except OSError as exc:
                    QMessageBox.warning(dialog,'파일 읽기 실패',str(exc))

        def validate():
            try:
                data = json.loads(evidence.toPlainText())
                if not isinstance(data,dict):
                    raise ValueError('현장 점검 자료는 JSON 객체여야 합니다.')
                data.setdefault('setup',target)
            except ValueError as exc:
                QMessageBox.warning(dialog,'측정값 확인',str(exc))
                return
            dialog.accept()
            self.inverse_action('review',evidence=data)

        def accept():
            reviewer,ok = QInputDialog.getText(dialog,'역변환 승인',
                '현재 설치 상태와 독립 검증 결과를 확인했습니다. 검토자 이름을 입력하세요. 매 구동 동의는 별도입니다.')
            if ok and reviewer.strip():
                dialog.accept()
                self.inverse_action('approve',review={k:v for k,v in result.items() if k not in ('status','reviewer','approved_at')},reviewer=reviewer)

        load.clicked.connect(load_data)
        check.clicked.connect(validate)
        approve.clicked.connect(accept)
        dialog.exec()
        dialog.deleteLater()

    def build_expert_controls(self, controls):
        from scene_contract.so101 import JOINTS
        self.expert_targets = []
        controls.addWidget(QLabel('MuJoCo 단일 환경 · 6축 절대 목표 (rad) · 독립 평가 제외'), 0, 0, 1, 6)
        for i, (joint, title) in enumerate(zip(JOINTS, ('어깨 회전', '어깨 높이', '팔꿈치', '손목 굽힘', '손목 회전', '그리퍼'), strict=True)):
            field = QDoubleSpinBox()
            field.setAccessibleName(joint)
            field.setToolTip(joint + ' (rad)')
            field.setDecimals(6)
            field.setSingleStep(0.01)
            field.setEnabled(False)
            controls.addWidget(QLabel(title), 1, i)
            controls.addWidget(field, 2, i)
            self.expert_targets.append(field)
        for i, (kind, title) in enumerate((('pause', '교정 시작 · 일시정지'), ('step', '목표 적용 · 한 틱'), ('resume', '정책 복귀'))):
            button = QPushButton(title)
            button.setEnabled(False)
            button.clicked.connect(lambda _, k=kind: self.command(k))
            controls.addWidget(button, 3, 2*i, 1, 2)
            self.commands[kind] = button

    def show_expert_controls(self, progress, active):
        # Bind edits to the exact two preview frames on screen. A late vector
        # must never acquire the identity of the next observation.
        episode, tick = progress.get('expert_episode_id'), progress.get('expert_tick')
        paused = progress.get('expert_paused')
        current = (episode, tick, paused)
        q, limits = progress.get('expert_joint_rad') or (), progress.get('expert_limits_rad') or ()
        images = progress.get('expert_preview') or {}
        synced = len(q) == len(limits) == 6 and all(
            name in images and self.expert_displayed.get(name) == (images[name], tick)
            for name in self.previews)
        if current != self.expert_context:
            self.expert_context = current
            self.expert_submitted = False
            self.expert_initialized = False
        if paused and synced and not self.expert_initialized:
            from math import ceil, floor
            for field, value, (low, high) in zip(self.expert_targets, q, limits, strict=True):
                scale = 10 ** field.decimals()
                field.setRange(ceil(low * scale) / scale, floor(high * scale) / scale)
                field.setValue(value)
            self.expert_initialized = True
        enabled = bool(active and episode and type(tick) is int and not self.expert_pending and not self.expert_submitted)
        self.commands['pause'].setEnabled(enabled and paused is False)
        self.commands['resume'].setEnabled(enabled and paused is True)
        self.commands['step'].setEnabled(enabled and paused is True and synced)
        for field in self.expert_targets:
            field.setEnabled(self.commands['step'].isEnabled())
        if active:
            mode = ('명령 확인과 다음 틱 대기' if self.expert_pending or self.expert_submitted else
                    '한 스텝은 일시정지 후 가능' if paused is False else
                    '교정 목표 입력' if self.commands['step'].isEnabled() else '현재 틱과 두 카메라 영상 동기화 대기')
            self.state.setText(f"{episode or '준비 중'} · 틱 {tick if tick is not None else '—'} · {mode}")

    def edit_training_json(self):
        from .training_json import TrainingJsonDialog
        dialog=TrainingJsonDialog(self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def show_error(self,message):
        self.state.setText(message);self.log.appendPlainText(message)

    def buttons(self):
        active=self.active();self.settings.set_busy(active)
        self.settings.update_start(self.start_button, self.state, active)
        self.inspect_button.setEnabled(self.start_button.isEnabled())
        self.cancel_button.setEnabled(active and self.operation not in ('terminal_catalog', 'terminal_hardware')
            and not(self.stop_requested and(self.busy or self.cancel_queued)))
        if hasattr(self,'hub_actions'):self.hub_actions.setEnabled(not active)

    def invalidate(self):
        self.ready=None
        if self.stage == 'real_evaluation':
            from ..robot.effective_profile import correction_status
            enabled = self.settings.correction_mode.currentData() is not False
            self.inverse_status.setText('선택 변경 · 역변환 승인 확인 필요' if enabled
                                        else correction_status(None,enabled=False))
            self.review_inverse.setEnabled(enabled)
        if not self.active():self.state.clear()
        if self.stage == 'train':
            self.preflight.clear()
            self.preflight.hide()
        self.buttons()

    def verify_recipe(self, path, prepared=None):
        try:
            if self.handle and getattr(self, '_supervised_run', None) == self.handle.get('run_id'):
                return self.ready is prepared and not self.editor.dirty
            self.editor.verify_saved(path)
        except (OSError, ValueError) as error:
            self.ready = None
            self.start_after_prepare = False
            self.policy_approval_pending = False
            self.show_error(str(error))
            self.buttons()
            return False
        return True

    def apply_script(self,path,*,start=False,inspect=False):
        if self.active():self.show_error('현재 실행이 끝난 뒤 Script를 적용하세요.');return
        if self.settings.query_operation=='dataset'and self.settings.query_version==self.settings.version and self.settings.query.process.state()!=QProcess.ProcessState.NotRunning:
            self.show_error('입력 데이터의 Scene 조회가 끝난 뒤 적용하세요.');return
        if not self.verify_recipe(path):
            return
        try:
            data=self.editor.data();self.settings.validate_stage(data);self.sync_execution(data)
            self.preflight_version = self.settings.version
            if self.stage == 'train':
                self.preflight.hide()
                self.preflight.clear()
            if self.env_progress is not None:
                self.handle = None
                self.saved_attempt_progress = {}
                self.show_attempt_progress({})
                self.progress_text.clear()
            if not (inspect or start):
                self.ready = {'stage':self.stage}
                self.state.setText('설정 선택 · ' + self.editor.path.name)
                self.buttons()
                return
            self.ready=None;self.stop_requested=False;self.cancel_command_id=None;self.cancel_queued=False;self.start_after_prepare=start;self.busy=True;self.operation='prepare';self.state.setText('Script와 입력 준비 중…');self.buttons()
            self.job.start('prepare',path=str(path),modules=self.modules,engine=data.get('engine'))
        except Exception as error:self.busy=False;self.start_after_prepare=False;self.show_error(str(error));self.buttons()

    def sync_execution(self,data):
        self.execution=data.get('execution',{})
        self.settings.syncing=True
        try:
            if 'engine'in data:self.engine.setCurrentText(data['engine'])
        finally:self.settings.syncing=False
        self.preview_env.blockSignals(True)
        try:self.preview_env.setRange(0,max(0,int(self.execution.get('env_num',self.execution.get('num_envs',1)))-1));self.preview_env.setValue(0)
        finally:self.preview_env.blockSignals(False)
        self.manual_controls.setVisible(self.stage=='annotation'and self.execution.get('mode')=='manual')
        if self.stage == 'simulation_evaluation':
            expert = 'expert_round' in self.execution
            self.manual_controls.setVisible(expert)
            self.start_button.setText('전문가 교정 수집 시작' if expert else 'Sim 평가 시작')
        if self.stage == 'real_evaluation':
            live = self.execution.get('mode') in ('execute', 'observe_only')
            base = self.execution.get('strategy') == 'base'
            self.manual_controls.setVisible(live and not base)
            from PyQt6.QtGui import QShortcut
            for shortcut in self.preview_card.findChildren(QShortcut):
                if shortcut.key().toString() in ('Right','Left'):
                    shortcut.setEnabled(live and not base)
            mode = '실물 구동' if self.execution.get('mode') == 'execute' else '정책 관측'
            self.start_button.setText(f"회차 1/{self.execution.get('episodes', 1)} 시작 · {mode}" if live else 'Policy 관측 시작')
            if self.execution.get('mode')=='gripper_once':
                self.start_button.setText('그리퍼 1회 제안 확인')
            elif base:
                self.start_button.setText(f"Base 시작 · {mode}")
        if self.stage=='annotation':self.mark_event.clear();self.mark_event.addItems(list(data.get('functions',{}).get('signals',{}))or['grasp'])

    def show_attempt_progress(self, progress):
        if self.env_progress is None:
            return False
        summary = progress.get('summary')
        if self.stage == 'simulation_evaluation' and 'expert_round' in self.execution:
            self.env_progress.hide()
            frames = progress.get('expert_frames', '—')
            self.progress_text.setText(f"교정 라운드 {self.execution['expert_round']} · 이번 회차 교정 {frames} 프레임 · 독립 평가 제외")
            return True
        if not summary:
            self.env_progress.clear()
            self.env_progress.hide()
            self._shown_env_progress = None
            return False
        attempts, successes, failures = (summary.get(key, 0) for key in ('attempts', 'successes', 'failures'))
        rate_label = '채택률' if self.stage == 'annotation' else '성공률'
        rate = f' · {rate_label} {successes / attempts:.1%}' if attempts else f' · {rate_label} —'
        if self.stage == 'datagen':
            text = f"성공 {successes} / 목표 {summary.get('target_successes') or '—'} · 시도 {attempts} / 최대 {summary.get('max_attempts') or '—'} · 실패 {failures}"
            if 'shortfall' in summary:
                text += f" · 남은 예산 {summary['remaining_attempts']}회 · {summary['shortfall']}개 부족"
        else:
            success_label = '채택' if self.stage == 'annotation' else '성공'
            text = f"완료 {attempts} / 전체 {summary.get('total_episodes') or '—'} · {success_label} {successes} · 실패 {failures}"
        for key, label in (('skipped', '스킵'), ('cancelled', '취소')):
            if summary.get(key):
                text += f" · {label} {summary[key]}"
        self.progress_text.setText(text + rate)
        rows = progress.get('per_env', [])
        if rows != getattr(self, '_shown_env_progress', None):
            self._shown_env_progress = rows
            self.env_progress.clear()
            states = {'running': '실행 중', 'paused': '일시정지', 'idle': '대기', 'done': '종료'}
            for row in rows:
                item = QTreeWidgetItem([f"Env {row['env_index']}", str(row['attempts']), str(row['successes']),
                                        str(row['failures']), states.get(row['state'], row['state']),
                                        row.get('episode_id') or '—', str(row['frames'])])
                item.setToolTip(4, f"스킵 {row['skipped']} · 취소 {row['cancelled']}")
                self.env_progress.addTopLevelItem(item)
        self.env_progress.setVisible(len(rows) > 1)
        return True

    def display_hardware_result(self,data):
        if preview:=data.get('inverse_review'):
            self.log.appendPlainText('실측·모델 목표·역변환·한계 적용·양자화·잔차(rad) · '+json.dumps(preview,ensure_ascii=False))
        self.log.appendPlainText('최근 Run '+str(data.get('status'))+' · 측정 '+str(data.get('frames',0))+' frame · command_sent='+str(data.get('command_sent',False)))
        if 'control_ticks' in data:
            self.log.appendPlainText(
                f"제어 {data['control_ticks']}틱 · 자세 유지 {data.get('holds', 0)}회 · "
                f"정책 동작 {data.get('policy_actions', 0)}회 · 활성화 재시도 {data.get('activation_retries', 0)}회")
        if 'inference_discards' in data:
            timing = [f"추론 100ms 이상 {data.get('slow_inferences', 0)}회", f"기한 초과 폐기 {data['inference_discards']}회"]
            for key, label in (('inference_deadline_ms', '사용 기한'), ('inference_p95_ms', '완료한 추론 p95'),
                               ('remaining_control_ms', '마지막 스킵 또는 정지 시 복구 잔여')):
                if isinstance(value := data.get(key), (float, int)):
                    timing.append(f'{label} {value:g}ms' if key == 'inference_deadline_ms' else f'{label} {value:.1f}ms')
            self.log.appendPlainText(' · '.join(timing))
        if data.get('execution_outcome') == 'no_policy_action':
            self.log.appendPlainText('이번 회차에 정책 동작 없음 · 학습용 내보내기 불가')
        if data.get('drive_checks_not_run'):
            self.log.appendPlainText('관측 전용 · 구동 미검증 (승인, 명령 보정, 워밍업, 토크 활성화, 추종 및 정지 확인)')
        for key, title in (('error', '실행 오류'), ('failure_diagnostic', '실패 진단'),
                           ('motion_stop', '정지 명령 결과'), ('stop_diagnostic', '정지 확인'),
                           ('native_recording_error', '기록 오류')):
            if data.get(key):
                self.log.appendPlainText(f'{title} · {key} · {data[key]}')
    def show_loss(self):
        if self.stage!='train':return
        if self.handle:
            output = run_result_path(self.handle)
            if output is None:
                self.loss_chart.set_output(None)
                self.show_error('선택한 실행의 결과 경로가 누락되었거나 다른 실행에 사용 중입니다.')
                return
            self.loss_chart.set_output(output)
        if not hasattr(self,'loss_dialog'):
            self.loss_dialog=QDialog(self);self.loss_dialog.setWindowTitle('학습 Loss · 공식 로그');self.loss_dialog.resize(1000,600);QVBoxLayout(self.loss_dialog).addWidget(self.loss_chart)
        self.loss_chart.refresh(force=True)
        self.loss_chart.show();self.loss_dialog.show();self.loss_dialog.raise_()

    def hideEvent(self,event):
        if hasattr(self,'loss_dialog'):self.loss_dialog.hide()
        super().hideEvent(event)

    def select_preview(self,index):
        if self.handle and not self.handle.get('archived'):
            from ..run import select_preview_env
            select_preview_env(self.handle['run_dir'],index)
        self.generations.clear()
        self.expert_displayed.clear()
        for label in self.previews.values():label.clear()

    def reset_frame_context(self):
        self._verified_terminal = None
        self.compare_after_exit = False
        self.comparison_offer = None
        if getattr(self, 'followup', None) is not None:
            self.followup.hide()
        if getattr(self, 'comparison_job', None):
            self.comparison_job.retire()
        self.comparison_job = None
        self.context = {}
        self.env_contexts = {}
        self.hardware_report_frames = None
        self.pending_step_id = None
        self.pending_step_target = None
        self.expert_context = self.expert_pending = None
        self.expert_displayed = {}
        if hasattr(self, 'expert_targets'):
            self.generations.clear()
            self.show_expert_controls({}, False)

    def frame_context(self, index):
        return self.env_contexts.get(index, self.context if self.context.get('env_index') == index else {})

    def update_frame_context(self, payload):
        frame = {key: payload[key] for key in ('episode_id', 'env_index', 'tick') if key in payload}
        if not frame:
            return
        if 'env_index' in frame:
            index = frame['env_index']
            context = self.env_contexts.setdefault(index, self.frame_context(index))
        elif 'env_index' not in self.context:
            context = self.context
        else:
            return
        if 'episode_id' in frame and frame['episode_id'] != context.get('episode_id'):
            context.pop('tick', None)
        if 'tick' in frame:
            frame['tick'] = max(frame['tick'], context.get('tick', -1))
        context.update(frame)
        self.context = context

    def finish_step(self, payload):
        if (self.expert_pending and payload.get('command_id') == self.expert_pending
                and payload.get('status') in ('completed', 'rejected')):
            self.expert_pending = None
            if payload['status'] == 'rejected':
                self.expert_submitted = False
        if (payload.get('command_id') != self.pending_step_id or
                payload.get('status') not in ('completed', 'rejected')):
            return
        target = self.pending_step_target
        self.pending_step_id = self.pending_step_target = None
        tick = payload.get('applied_tick')
        if target is None or payload['status'] != 'completed' or type(tick) is not int:
            return
        index, episode = target
        context = self.frame_context(index)
        if context.get('episode_id') == episode:
            context['tick'] = max(tick, context.get('tick', -1))

    def can_approve_round(self):
        return bool(self.ready and self.handle and
                    getattr(self, '_supervised_run', None) == self.handle['run_id'])

    def show_round(self, progress, active):
        if self.execution.get('mode')=='gripper_once':
            proposal = progress.get('gripper_proposal')
            self.manual_controls.setVisible(bool(active and proposal))
            self.round_retry.setEnabled(False)
            if proposal != getattr(self,'gripper_proposal',None):
                self.round_pending = None
            self.gripper_proposal = proposal
            self.round_phase, self.round_target = 'gripper', 'gripper-once'
            self.round_next.setEnabled(bool(active and proposal and self.can_approve_round() and not self.round_pending))
            self.round_next.setText('그리퍼 1회 승인')
            if active and proposal:
                msg = '승인 전달 · 확인 중' if self.round_pending else '별도 승인 대기' if self.can_approve_round() else '시작한 화면에서만 승인 가능'
                self.progress_text.setText(f"그리퍼 RAW {proposal['current_raw']} → {proposal['target_raw']} · {msg}")
            return
        phase, target = progress.get('real_eval_state'), progress.get('target')
        self.manual_controls.setVisible(self.execution.get('mode') in ('observe_only', 'execute'))
        if (self.round_phase, self.round_target) != (phase, target):
            self.round_pending = None
        self.round_phase, self.round_target = phase, target
        self.round_next.setText({'waiting': '다음 회차 시작 (→)', 'approval': '실물 구동 승인 (→)'}.get(
            phase, '회차 종료·저장 (→)'))
        enabled = active and bool(target) and not self.round_pending
        if (active and phase in ('waiting', 'approval') and self.execution.get('mode') == 'execute'
                and not self.can_approve_round()):
            self.round_consent = None
            self.round_next.setEnabled(False)
            self.round_retry.setEnabled(False)
            self.progress_text.setText(f"회차 {progress['round']}/{progress['episodes']} · 구동 승인 불가 · "
                                       "실행을 시작한 화면과 적용한 Recipe를 확인하세요.")
            return
        self.round_next.setEnabled(bool(enabled and phase in ('recording', 'waiting', 'approval')))
        self.round_retry.setEnabled(bool(enabled and phase == 'recording'))
        if active and phase:
            text = {'waiting': '정지 확인 · 블록 재배치 후 다음 회차를 시작하세요',
                    'approval': '작업 공간 확인 및 실물 구동 승인 대기', 'saving': '정지 확인 · 저장 중',
                    'discarding': '폐기 중', 'recording': '기록 중'}.get(phase, phase)
            if self.round_pending:
                text = '요청 전달 · Worker 확인 대기'
            elif not target and phase in ('waiting','approval','recording'):
                text = '회차 준비 중 · 실행 대상 확인 대기'
            elif phase in ('waiting', 'approval'):
                text += ' · 재시도는 기록 중에 가능'
            self.progress_text.setText(f"회차 {progress['round']}/{progress['episodes']} · {text}")
        if (active and phase == 'approval' and self.round_consent == progress.get('attempt_id', target)
                and not self.round_pending):
            self.round_consent = None
            self.advance_round()

    def advance_round(self):
        from PyQt6.QtWidgets import QMessageBox
        if self.round_phase == 'gripper':
            proposal, handle, ready = self.gripper_proposal, self.handle, self.ready
            if (not proposal or self.round_pending or self.stop_requested or not self.can_approve_round()
                    or not self.verify_recipe(self.editor.path,ready)):
                return
            answer = QMessageBox.question(self, '그리퍼 1회 승인',
                f"모터 6만 RAW {proposal['current_raw']} → {proposal['target_raw']} (한도 {proposal['max_delta_raw']} RAW)\n"
                "팔·토크 변경 없음. 현장에서 작업 공간과 비상 정지를 확인하고 한 번만 전송할까요?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if (answer == QMessageBox.StandardButton.Yes and self.handle is handle and self.ready is ready
                    and self.can_approve_round() and self.round_next.isEnabled() and self.gripper_proposal==proposal
                    and self.verify_recipe(self.editor.path,ready)):
                from scene_contract.so101 import fingerprint
                self.send_round_command('gripper_approve',dict(proposal_sha256=fingerprint(proposal),
                    target_raw=proposal['target_raw'],supervised=True,clear=True,stop_ready=True))
            return
        if self.round_phase == 'recording':
            self.send_round_command('save')
            return
        if self.round_phase not in ('waiting', 'approval') or self.round_pending:
            return
        target, handle, ready = self.round_target, self.handle, self.ready
        if self.execution.get('mode') == 'execute':
            if not self.can_approve_round() or not self.verify_recipe(self.editor.path, ready):
                return
        if self.round_phase == 'waiting':
            # Resume requests preparation only. Consent follows the worker's approval status.
            self.round_consent = self.round_target if self.execution.get('mode') == 'execute' else None
            self.send_round_command('resume')
            return
        if self.execution.get('mode') != 'execute':
            return
        answer = QMessageBox.question(self, '실물 회차 승인',
            'Follower가 움직입니다. 재배치를 마쳤고 작업 공간과 비상 정지를 확인했습니까?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if (answer == QMessageBox.StandardButton.Yes and self.handle is handle and self.can_approve_round()
                and self.round_phase == 'approval'
                and self.round_target == target and self.ready is ready and self.verify_recipe(self.editor.path, ready)):
            self.send_round_command('policy_approve')

    def send_round_command(self, kind, payload=None):
        from ..run import RunHandle, send_command
        if not self.handle or self.handle.get('archived') or self.stop_requested or self.round_pending or not self.round_target:
            return
        handle = self.handle
        command_id = uuid.uuid4().hex
        if payload is None:
            payload = dict(workspace_clear=True, emergency_stop_ready=True) if kind == 'policy_approve' else {}
        try:
            receipt = send_command(RunHandle(handle['run_id'], handle['request_id'], Path(handle['run_dir'])),
                                   dict(command_id=command_id, kind=kind, episode_id=self.round_target, payload=payload))
            if receipt.status == 'rejected':
                self.state.setText(receipt.reason)
                return
            self.round_pending = command_id
            self.round_next.setEnabled(False)
            self.round_retry.setEnabled(False)
        except Exception as error:
            self.state.setText(str(error))

    def command(self,kind):
        if not self.handle or self.handle.get('archived') or not self.active()or self.stop_requested:return
        if kind=='step'and self.pending_step_id:return
        index = self.preview_env.value()
        context = self.frame_context(index)
        if kind=='mark' and not (context.get('episode_id') and 0<self.mark_frame.value()<=context.get('tick',-1)):
            self.log.appendPlainText('아직 재생하지 않은 frame은 표시할 수 없습니다');return
        from ..run import RunHandle,send_command
        payload={'count':1} if kind=='step' else ({'event':self.mark_event.currentText().strip(),'frame':self.mark_frame.value()} if kind=='mark' else ({'reason':'user'} if kind=='skip' else {}))
        expert = self.stage == 'simulation_evaluation'
        if expert:
            if not self.expert_context or not self.commands[kind].isEnabled():
                return
            episode, tick, _ = self.expert_context
            context = {'episode_id': episode}
            if kind == 'step':
                payload.update(tick=tick, target_rad=[field.value() for field in self.expert_targets])
        try:
            h=self.handle;command={'command_id':uuid.uuid4().hex,'kind':kind,'payload':payload}
            if 'episode_id' in context:command.update(episode_id=context['episode_id'],env_index=index)
            receipt=send_command(RunHandle(h['run_id'],h['request_id'],Path(h['run_dir'])),command)
            if expert and receipt.status != 'rejected':
                self.expert_submitted = True
                if receipt.status != 'completed':
                    self.expert_pending = command['command_id']
                for control in (*self.commands.values(), *self.expert_targets):
                    control.setEnabled(False)
            elif kind=='step'and receipt.status not in ('completed','rejected'):
                self.pending_step_id=command['command_id']
                self.pending_step_target=(index, context['episode_id']) if 'episode_id' in context else None
                self.commands['step'].setEnabled(False)
            self.log.appendPlainText(kind+' 요청: '+receipt.status+' · 실제 적용 ACK는 로그로 확인')
        except Exception as error:self.log.appendPlainText(str(error))

    def reopen_run(self):
        if self.active():return
        folder=QFileDialog.getExistingDirectory(self,'저장 결과 폴더 (execution.log) 또는 실행 중인 Run 폴더')
        if not folder:return
        try:
            import yaml
            from ..run import load_worker_request,read_status
            from ..recipe import recipe_document
            from ..run_archive import read_archive
            from ..ipc import RunStatus
            path = Path(folder).resolve()
            archive = read_archive(path)
            if archive is not None:
                if archive['stage'] != self.stage:
                    raise ValueError('현재 화면과 저장 결과의 단계가 다릅니다.')
                doc = recipe_document(Path(archive['recipe_path']), archive['recipe'], self.stage)
                raw = yaml.safe_dump(archive['recipe'], allow_unicode=True, sort_keys=False).encode()
                snapshot = path / 'execution.log'
                status = RunStatus(archive['status'], 'terminal', archive.get('progress'), 0,
                                   archive.get('error'), archive.get('exit_code'), archive.get('process_error'))
                handle = dict(run_id=archive['run_id'], output_path=str(path), archived=True)
            else:
                record=json.loads((path/'run.json').read_text());wire=load_worker_request(path);req=wire.request
                if record['stage']!=self.stage or req.expected_stage!=self.stage:raise ValueError('현재 화면과 Run stage가 다릅니다')
                if wire.run_id!=path.name or record['run_id']!=wire.run_id or record['request_id']!=req.request_id or wire.run_dir.resolve()!=path:raise ValueError('Run identity가 저장된 실행과 다릅니다.')
                doc = recipe_document(req.recipe_path, req.recipe, self.stage)
                raw = yaml.safe_dump(req.recipe, allow_unicode=True, sort_keys=False).encode()
                snapshot = path / 'worker_request.json'
                if(doc.base_dir/doc.spec.output['directory']).resolve()!=req.output_path.resolve():raise ValueError('저장된 Run 출력 identity가 다릅니다.')
                status=read_status(path)
                handle = dict(run_id=wire.run_id, request_id=req.request_id, run_dir=str(path),
                              output_path=str(req.output_path))
            self.observed_status=status.status
            self.ready=None;self.stop_requested=status.phase=='stopping';self.cancel_command_id=None;self.cancel_queued=self.stop_requested
            self.settings.restore_run_script(raw,doc.base_dir,snapshot);self.sync_execution(self.editor.data())
            self.reset_frame_context()
            self.handle=handle;self.dataset_state='저장 결과' if archive is not None else '미확인'
            self.after_seq=0;self.generations.clear()
            self.exit_deadline=None;self.timer.stop()
            self.saved_attempt_progress = {}
            if self.loss_chart:self.loss_chart.set_output(run_result_path(self.handle))
            self.state.setText('기존 Run · '+status.status);self.buttons()
            if archive is not None:
                self.log.setPlainText(archive.get('log') or '')
                # A saved result reuses terminal rendering without replaying IPC or polling the old worker.
                self.poll(archive, status)
            else:
                self.timer.start(34)
                self.poll()
        except Exception as error:self.state.setText(str(error))
    def active(self):
        if self.busy or self.handle is None or self.handle.get('archived'):return self.busy
        from ..run import read_status
        from .builder_facade import CATALOG_ERRORS
        try:
            self.observed_status=read_status(self.handle['run_dir']).status
        except CATALOG_ERRORS:
            # A missing status file cannot prove that a launched worker exited.
            pass
        return getattr(self,'observed_status',None) not in ('completed','cancelled','failed','unknown')

    def confirm_policy_start(self, target):
        from PyQt6.QtWidgets import QMessageBox
        from ..run import RunHandle, read_status, send_command

        # Latch before opening a modal dialog: its nested event loop keeps polling.
        self.policy_approval_pending = False
        current, ready = self.handle, self.ready
        if not ready or not self.verify_recipe(self.editor.path, ready):
            self.cancel_run()
            return
        speed = self.execution.get('max_joint_speed_rad_s', .5)
        delta = self.execution.get('max_joint_delta_rad', .05)
        timeout = self.execution.get('inference_timeout_s', .1)
        answer = QMessageBox.question(self, '실물 정책 구동 시작',
            f'Follower가 실제로 움직입니다. 작업 공간을 비우고 물리 비상 정지를 준비하세요.\n\n'
            f'관절 속도 상한 {speed:g} rad/s · 스텝 변화량 상한 {delta:g} rad · '
            f'추론 제한 {timeout:g}초\n'
            '첫 명령은 측정 자세를 유지한 뒤 속도를 점진적으로 높입니다.\n'
            '중단 버튼을 누르면 새 명령을 멈추고 마지막 목표를 유지합니다.\n'
            '작업 공간이 안전하고 물리 비상 정지가 준비됐습니까?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if self.handle is not current or self.stop_requested:
            return
        if answer != QMessageBox.StandardButton.Yes or self.ready is not ready or not self.verify_recipe(self.editor.path, ready):
            self.cancel_run()
            return
        handle = RunHandle(current['run_id'], current['request_id'], Path(current['run_dir']))
        try:
            status = read_status(handle.run_dir)
            if (status.status != 'running' or status.phase != 'running'
                    or status.progress.get('policy_approval_target') != target):
                self.show_error('실물 구동 승인 요청이 만료되거나 바뀌었습니다.')
                return
            receipt = send_command(handle, {'command_id': uuid.uuid4().hex, 'kind': 'policy_approve',
                                   'episode_id': target,
                                   'payload': {'workspace_clear': True, 'emergency_stop_ready': True}})
            if receipt.status == 'rejected':
                raise ValueError(receipt.reason)
            self.state.setText('운영자 승인 전달 · 워커 확인 대기')
        except Exception as error:
            self.cancel_run()
            self.show_error('운영자 승인 전달 실패 · ' + str(error))

    def start_run(self):
        if self.editor.path is None or self.editor.dirty or self.settings.invalid_selection or self.active():return
        if hasattr(self,'hub_actions')and self.hub_actions.job.process.state()!=QProcess.ProcessState.NotRunning:self.show_error('Hub 조회가 끝난 뒤 실행하세요.');return
        if any(page is not self and page.active() for page in [*getattr(self.window(),'workflows',{}).values(),*getattr(self.window(),'sessions',{}).values()]):
            self.state.setText('현재 실행 중인 worker를 종료한 뒤 시작하세요');return
        if self.stage == 'hub_upload' and not (self.ready or {}).get('upload_approval'):
            self.apply_script(self.editor.path,start=True)
            return
        if self.ready is None:
            self.apply_script(self.editor.path)
            if self.ready is None:
                return
        ready = self.ready
        if not self.verify_recipe(self.editor.path, ready):
            return
        self.policy_approval_pending = self.stage == 'real_evaluation' and self.execution.get('mode') in ('execute','gripper_once')
        if self.stage=='hub_upload':
            from PyQt6.QtWidgets import QMessageBox
            data=self.editor.data()
            inputs, opts = data['inputs'], data['execution']
            files = ready.get('upload_files', [])
            if not files:
                self.show_error('전송 파일 목록이 없습니다. 저장 및 적용 후 다시 확인하세요.')
                return
            scope = '비공개' if opts.get('private') else '공개'
            parent = '첫 업로드' if opts.get('initial_upload') else opts['parent_commit']
            message = (f"{inputs.get('artifact', '')} → {inputs.get('repo_id', '')}\n"
                       f"브랜치 {inputs.get('revision') or 'main'} · {scope} · {parent}\n")
            if opts.get('repo_type') == 'dataset':
                message += '선별 영상은 선택 구간만 다시 인코딩합니다.\n'
            manifest = '\n'.join(files)
            buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            message += f"전송 파일 {len(files)}개\n"
            if len(files) > 10 or len(manifest) > 600:
                dialog = QMessageBox(QMessageBox.Icon.Question, 'Hub 업로드',
                    message + '세부 정보에서 목록을 확인하세요. 이 Script로 업로드할까요?', buttons, self)
                dialog.setTextFormat(Qt.TextFormat.PlainText)
                dialog.setDetailedText(manifest)
                dialog.setDefaultButton(QMessageBox.StandardButton.No)
                answer = dialog.exec()
            else:
                answer = QMessageBox.question(self, 'Hub 업로드', message + manifest + '\n이 Script로 업로드할까요?',
                                              buttons, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
            # The confirmation dialog runs a nested Qt event loop.
            if self.ready is not ready or not self.verify_recipe(self.editor.path, ready):
                return
        for name,label in self.previews.items():label.clear();label.setText(name+' · 새 Run 대기')
        self.reset_frame_context()
        self.handle=None;self.after_seq=0;self.generations.clear()
        if self.loss_chart:self.loss_chart.set_output(None)
        if self.env_progress is not None:
            self.show_attempt_progress({})
            self.progress_text.clear()
            self.saved_attempt_progress = {}
        self.stop_requested=False;self.cancel_command_id=None;self.cancel_queued=False
        self.request_id=uuid.uuid4().hex;self.operation='start';self.busy=True;self.start_button.setEnabled(False);self.state.setText('worker 시작 준비 중…')
        self.buttons()
        try:
            self.job.start('start',path=str(self.editor.path),modules=self.modules,request_id=self.request_id,
                           selected=self.editor.data(),append_owner=self.editor.append_owner,
                           upload_approval=self.ready.get('upload_approval'))
        except Exception as error:self.job_finished({'ok':False,'error':{'message':str(error)}})
    def show_training_checks(self, report):
        from PyQt6.QtWidgets import QHeaderView
        labels = {'pass': '통과', 'warning': '확인 필요', 'blocked': '실행 불가'}
        self.preflight.clear()
        for check in report['checks']:
            values = [labels[check['status']], check['name'], check['expected'], check['actual'], check['fix']]
            item = QTreeWidgetItem([str(value) for value in values])
            self.preflight.addTopLevelItem(item)
        self.preflight.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for column in (0, 1):
            self.preflight.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.preflight.show()

    def job_finished(self,response):
        self.busy=False
        if self.operation == 'prepare':
            if getattr(self, 'preflight_version', self.settings.version) != self.settings.version:
                self.ready = self.operation = None
                self.start_after_prepare = False
                self.state.clear()
                self.buttons()
                return
            if self.stage == 'train' and not response.get('ok') and not self.stop_requested:
                message = response.get('error', {}).get('message', '입력 확인 실패')
                self.show_training_checks({'checks': [dict(status='blocked', name='저장된 입력',
                    expected='학습 입력과 모델 설정', actual=message,
                    fix='데이터·학습 방식·경로를 맞춘 뒤 다시 저장 및 적용하세요.')]})
        if self.operation=='terminal_catalog':self.dataset_state='저장 검증 통과' if response.get('ok') else '저장 검증 실패: '+response.get('error',{}).get('message','오류')
        if self.operation=='terminal_hardware' and not response.get('ok'):
            self.dataset_state='실물 결과 검증 실패: '+response.get('error',{}).get('message','오류')
        if not response.get('ok'):
            terminal_check=self.operation in ('terminal_hardware','terminal_catalog')
            error = response.get('error', {})
            self.ready=None;self.operation=None;self.start_after_prepare=False;self.state.setText(response.get('error',{}).get('message','Backend 오류'));self.buttons()
            if terminal_check:self.poll()
            return
        data=response['result']
        if self.operation=='prepare':
            start=self.start_after_prepare;self.start_after_prepare=False;self.operation=None
            if self.stop_requested:self.ready=None;self.state.setText('Script 적용을 취소했습니다.');self.buttons();return
            if not self.verify_recipe(self.editor.path, data):
                return
            from .view import missing_prepared_input
            if missing := missing_prepared_input(data):
                self.ready=None;self.show_error(missing);self.buttons();return
            self.ready=data if data['runnable']and data['state']=='runtime_ready'else None
            self.state.setText('실행 준비됨 · '+self.editor.path.name if self.ready else data['reason']);self.buttons()
            if self.stage == 'train' and data.get('training_preflight'):
                checks = data['training_preflight']
                self.show_training_checks(checks)
                if checks['status'] == 'warning':
                    self.state.setText('학습 준비 · 확인 필요 · 아래 표에서 미확인 항목을 검토하세요.')
            if self.ready:
                for notice in data.get('plan', {}).get('effective_settings', {}).get('notices', ()):
                    self.log.appendPlainText(notice)
                from .pipeline_scripts import prepared_scene_log
                if message := prepared_scene_log(data.get('plan', {})):
                    self.log.appendPlainText(message)
            if start and self.ready:self.start_run()
            return
        elif (self.operation in ('terminal_hardware', 'terminal_catalog') and self.handle
              and getattr(self, '_verified_terminal', None) == self.handle['run_id']
              and run_result_path(self.handle) is None):
            self.dataset_state = '원본 누락'
            self.operation = None
            self.buttons()
            return
        elif self.operation=='terminal_hardware':
            self.hardware_report_frames = data.get('frames')
            self.dataset_state='실물 결과 재개방 확인 · 측정 frame '+str(data.get('frames',data.get('verified_capture_frames',0)));self.state.setText('측정 frame '+str(data.get('frames',data.get('verified_capture_frames',0)))+' · '+str(data.get('status'))+' · command_sent='+str(data.get('command_sent',False)))
            self.display_hardware_result(data)
            self.log.appendPlainText('결과: '+str(data.get('status'))+' · 측정 '+str(data.get('frames',0))+' frame · command_sent='+str(data.get('command_sent',False)))
            for kind,labels in (('real',self.previews),('sim',self.sim_previews)):
                for n,path in data.get('images',{}).get(kind,{}).items():
                    if n in labels:labels[n].setPixmap(QPixmap(path).scaled(640,480,Qt.AspectRatioMode.KeepAspectRatio))
        elif self.operation=='terminal_catalog':
            self.log.appendPlainText('저장 결과 재개방 확인 · 완료 Episode '+str(len(data['inspection']['episodes']))+' / 미완료 intent '+str(len(data['inspection']['unresolved_source_intents'])))
            self.saved_attempt_progress = data.get('attempt_progress', {})
            if self.stage == 'annotation' and self.saved_attempt_progress and self.observed_status == 'completed':
                summary = self.saved_attempt_progress['summary']
                summary['total_episodes'] = summary['attempts']
        elif self.operation=='start':
            if data.get('runnable') is False:
                self.ready = self.operation = None
                self.show_error(data['reason'])
                self.buttons()
                return
            if snapshot := data.get('recipe'):
                self.editor.display_snapshot(snapshot)
                self.sync_execution(snapshot)
                self.ready = {'stage':self.stage}
            self.reset_frame_context()
            if self.stage == 'real_evaluation':
                self.round_consent = self.round_pending = self.round_target = self.round_phase = None
                self.preview_card.setFocus()
            self.handle=data;self.observed_status=None;self.owned_runs.add(data['run_dir']);self.dataset_state='미확인';self.after_seq=0;self.generations.clear();self.operation=None
            self.exit_deadline=None;self.timer.start(34)
            if self.loss_chart:self.loss_chart.set_output(data['output_path'])
            if self.stop_requested:self.send_cancel()
            elif getattr(self, 'policy_approval_pending', False):
                from ..run import RunHandle, touch_session

                handle = RunHandle(data['run_id'], data['request_id'], Path(data['run_dir']))
                try:
                    self._supervised_run = handle.run_id
                    self._last_heartbeat = time.monotonic_ns()
                    touch_session(handle, self._last_heartbeat)
                    self.state.setText('그리퍼 제안 준비 중 · 별도 승인 필요' if self.execution.get('mode')=='gripper_once' else '장치 연결 · 정책 워밍업 중 · 준비 후 실물 구동 승인')
                except Exception as error:
                    self.cancel_run()
                    self.show_error('운영자 연결 실패 · '+str(error))
            else:self.state.setText('worker 실행 중')
        terminal_check=self.operation in ('terminal_catalog', 'terminal_hardware')
        self.operation=None;self.buttons()
        if terminal_check:
            if (self.handle and getattr(self, 'observed_status', None) == 'completed' and self.followup
                    and self._verified_terminal == self.handle['run_id']):
                if self.stage == 'datagen':
                    self.followup.setVisible(bool(data['inspection']['episodes']))
                elif hasattr(self.window(), 'compare_completed'):
                    if self.handle.get('run_dir') in self.owned_runs:
                        # Take comparison identity from the final result, after journal cleanup.
                        self.compare_after_exit = True
                    else:
                        self.window().compare_completed(self)
            if self.handle and self.handle.get('archived'):
                if self.stage != 'real_evaluation':
                    self.log.appendPlainText(self.dataset_state)
            else:
                self.poll()
    def cancel_run(self):
        self.stop_requested=True;self.start_after_prepare=False
        if self.busy and self.operation in('prepare','start'):
            self.state.setText('취소 요청을 기억했습니다 · '+('시작 응답'if self.operation=='start'else'입력 작업 종료')+'를 기다립니다.');self.buttons();return
        if not self.handle or self.handle.get('archived'):return
        self.send_cancel();self.buttons()

    def send_cancel(self):
        if self.cancel_queued:return
        from ..run import RunHandle,send_command
        h=self.handle
        if self.cancel_command_id is None:self.cancel_command_id=uuid.uuid4().hex
        try:
            receipt=send_command(RunHandle(h['run_id'],h['request_id'],Path(h['run_dir'])),{'command_id':self.cancel_command_id,'kind':'cancel','payload':{}})
            self.cancel_queued=True;self.state.setText('취소 요청 '+receipt.status+' · 실제 종료를 기다립니다')
        except Exception as error:self.show_error('취소 전달 실패 · 다시 중단을 눌러 재시도하세요: '+str(error))

    def verify_terminal_output(self):
        if self.busy or getattr(self,'_verified_terminal',None)==self.handle['run_id']:
            return
        output=run_result_path(self.handle)
        if output is None:
            self.dataset_state='같은 이름으로 다른 실행이 시작됨'
            return
        benchmark = output / 'inference_benchmark.json'
        if benchmark.is_file() and getattr(self, '_shown_device', None) != self.handle['run_id']:
            try:
                summary = json.loads(benchmark.read_text())
                times = summary['latency_ms']
                self.log.appendPlainText(f"정책 장치 {summary.get('policy_devices')} · p50 (ms) "
                    f"새 청크 {times['model_forward']['p50']} · 큐 인출 {times['queued_action']['p50']}")
                self._shown_device = self.handle['run_id']
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                self.log.appendPlainText('추론 장치·지연 통계 확인 불가')
        if self.stage=='real_evaluation' and (output/'hardware-report.json').is_file():
            operation,command='terminal_hardware','hardware_result'
        elif self.stage_spec.native_mode == 'physics' or (
                self.stage=='real_evaluation' and (output/'run.json').is_file()):
            operation,command='terminal_catalog','catalog'
        else:
            return
        self._verified_terminal=self.handle['run_id']
        self.operation=operation
        self.busy=True
        try:
            self.job.start(command,path=str(output))
        except (OSError, RuntimeError, ValueError) as error:
            self.job_finished({'ok':False,'error':{'message':str(error)}})
            self.log.appendPlainText(self.dataset_state)

    def poll(self, archive=None, status=None):
        if not self.handle or (self.handle.get('archived') and archive is None):
            self.timer.stop();return
        if self.operation in('prepare','start'):return
        from ..run import read_status,read_events
        try:
            if archive is not None:
                record = archive
                events = ()
            else:
                record=json.loads((Path(self.handle['run_dir'])/'run.json').read_text());status=read_status(self.handle['run_dir'])
                if (record.get('run_id'), record.get('request_id')) != (self.handle['run_id'], self.handle['request_id']):
                    raise ValueError('선택한 실행 기록이 교체되었습니다.')
                if (status.phase != 'terminal' and status.status != 'unknown'
                        and getattr(self, '_supervised_run', None) == self.handle['run_id']
                        and time.monotonic_ns() - self._last_heartbeat >= 400_000_000):
                    from ..run import RunHandle, touch_session
                    self._last_heartbeat = time.monotonic_ns()
                    touch_session(RunHandle(record['run_id'], record['request_id'], Path(self.handle['run_dir'])),
                                  self._last_heartbeat)
                page = read_events(self.handle['run_dir'], self.after_seq, 100)
                self.after_seq, events = page.next_seq, page.items
            self.observed_status=status.status
            if self.loss_chart and self.loss_chart.isVisible():
                if status.phase=='terminal' and run_result_path(self.handle) is None:self.loss_chart.set_output(None)
                self.loss_chart.refresh(force=status.phase=='terminal')
            for event in events:
                payload=event['payload']
                if event['kind']=='log':
                    self.log.appendPlainText(payload.get('message',''))
                if event['kind']=='status':
                    self.update_frame_context(payload)
                if event['kind']=='command_ack':
                    self.log.appendPlainText('실제 명령 ACK · '+json.dumps(payload,ensure_ascii=False))
                    self.finish_step(payload)
                    if payload.get('status') == 'rejected' and payload.get('command_id') == getattr(self, 'round_pending', None):
                        self.round_pending = self.round_consent = None
                if event['kind']=='error':self.log.appendPlainText(json.dumps(payload,ensure_ascii=False))
            outcome=run_outcome({**record,'status':status.status,'exit_code':status.exit_code,'process_error':status.process_error});self.outcome=outcome
            terminal=outcome['worker_finished']or status.status=='unknown';self.progress_bar.setRange(0,1 if terminal else 0);self.progress_bar.setValue(1 if status.status=='completed'else 0);self.progress_bar.setFormat('Worker '+status.status)
            progress = record.get('progress') or {}
            expert = self.stage == 'simulation_evaluation' and 'expert_round' in self.execution
            if not progress.get('summary') and not (expert and 'expert_frames' in progress):
                progress = outcome['summary'] if outcome['summary'].get('summary') else getattr(self, 'saved_attempt_progress', {})
            if not self.show_attempt_progress(progress):
                self.progress_text.setText('Episode '+str(outcome['completed_episodes'])+' · Attempt '+str(outcome['attempts']if outcome['attempts']is not None else'미집계')+' · Env '+str(self.context.get('env_index','—'))+' / tick '+str(self.context.get('tick','—'))+(' · '+(outcome.get('goal_message') or '목표 미달') if outcome['goal_reached']is False else''))
            round_progress = record.get('progress') or {}
            observed_frames=(record.get('attempt_summary') or {}).get('frames')
            if observed_frames is None:
                observed_frames = self.hardware_report_frames if terminal else None
            if observed_frames is None:
                observed_frames = round_progress.get('measured_frames')
            if self.stage=='real_evaluation' and observed_frames is not None:
                self.progress_text.setText(f'관측 {observed_frames} 프레임')
            context = self.frame_context(self.preview_env.value())
            controls_enabled = not self.stop_requested and not outcome['worker_finished'] and status.status!='unknown'
            if self.stage == 'real_evaluation':
                target = round_progress.get('policy_approval_target')
                if (self.execution.get('mode')=='execute' and target and controls_enabled and status.phase == 'running' and status.status == 'running'
                        and getattr(self, 'policy_approval_pending', False)
                        and getattr(self, '_supervised_run', None) == self.handle['run_id']):
                    self.confirm_policy_start(target)
                    return
                if self.execution.get('strategy') == 'base':
                    self.progress_text.setText(f"Base · 관측 {observed_frames or 0} · 현재 자세 유지 {round_progress.get('holds', 0)} · 정책 동작 {round_progress.get('policy_actions', 0)}")
                else:
                    self.show_round(round_progress, controls_enabled)
                if terminal and round_progress.get('real_eval_state'):
                    label = {'failed': '실패', 'cancelled': '중단', 'completed': '완료'}.get(status.status, '상태 미확인')
                    self.progress_text.setText(f"회차 {round_progress['round']}/{round_progress['episodes']} · {label}")
            for kind, button in self.commands.items() if self.stage == 'annotation' else ():
                enabled = controls_enabled
                if kind == 'step':
                    vector = self.engine.currentText() == 'isaaclab' and int(self.execution.get('env_num', self.execution.get('num_envs', 1))) > 1
                    enabled = enabled and self.pending_step_id is None and not vector
                    button.setText('한 스텝 · 단일 환경 전용' if vector else
                                   '한 스텝 · 응답 대기' if self.pending_step_id else '한 스텝')
                elif kind == 'mark':
                    enabled = (enabled and self.execution.get('mode') == 'manual' and bool(context.get('episode_id'))
                               and self.mark_frame.value() <= context.get('tick', -1))
                button.setEnabled(enabled)
            if outcome['worker_finished'] or status.status=='unknown':
                self.cancel_button.setEnabled(False)
                if expert:
                    self.show_expert_controls({}, False)
                if not getattr(self.window(),'closing',False):
                    self.verify_terminal_output()
                if getattr(self,'_preview_terminal_cleared',None)!=self.handle['run_id']:
                    for name,label in self.previews.items():label.clear();label.setText(name+' · Live Preview 종료')
                    self._preview_terminal_cleared=self.handle['run_id']
                text='작업 '+status.status+' · '+self.dataset_state+' · 완료 Episode '+str(outcome['completed_episodes'])
                if self.stage=='real_evaluation' and observed_frames is not None:text=f'작업 {status.status} · 관측 {observed_frames} 프레임'
                if status.status=='completed' and not Path(self.handle['output_path']).exists():
                    text+=' · 결과 경로 누락'
                text+=' · 프로세스 종료 미확인'if status.exit_code is None else ' · Process exit '+str(status.exit_code)+(' (비정상 종료)'if status.exit_code!=0 else' (정상 종료)')
                if outcome.get('existing_episodes') is not None:text+=' · 기존 '+str(outcome['existing_episodes'])+' / 추가 '+str(outcome['added_episodes'])
                if outcome['goal_reached'] is False:text+=' · '+(outcome.get('goal_message') or '목표 미달')
                if outcome['needs_resume']:text+=' · 새 worker에서 기존 Dataset 추가 저장 필요'
                if outcome['budget_exhausted']:text+=' · Attempt 예산 소진'
                if expert:
                    text+=' · 전문가 교정 수집 · 독립 평가 제외'
                else:
                    if outcome['successes'] is not None:text+=' · Task 성공 '+str(outcome['successes'])+' / 실패 '+str(outcome['failures'])
                    if outcome['success_rate'] is not None:text+=' · 성공률 '+str(outcome['success_rate'])
                if outcome['error']:text+=' · '+outcome['error'].get('message','오류')
                if outcome['process_error']:text+=' · '+outcome['process_error']['message']
                self.state.setText(text);self.buttons()
                if self.stage=='train':self.show_training_result()
                if archive is not None:
                    return
                if self.after_seq >= status.last_event_seq or not events:
                    if exit_record_pending(self.handle['run_dir'], status):
                        if self.exit_deadline is None:self.exit_deadline=time.monotonic()+5
                        if time.monotonic()<self.exit_deadline:
                            if self.timer.interval()!=250:self.timer.start(250)
                            return
                    self.timer.stop()
                    folder = self.handle['run_dir']
                    if (not self.busy and status.exit_code is not None and outcome['worker_finished']
                            and self.after_seq >= status.last_event_seq and folder in self.owned_runs):
                        from ..run_archive import compact_run
                        if compact_run(self.handle, self.after_seq):
                            self.handle['archived'] = True
                            self.owned_runs.discard(folder)
                    if self.compare_after_exit:
                        self.compare_after_exit = False
                        self.window().compare_completed(self)
                return
            if getattr(self,'_preview_selected',None)!=(self.handle['run_id'],self.preview_env.value()) and (Path(self.handle['run_dir'])/'preview').is_dir():
                self.select_preview(self.preview_env.value());self._preview_selected=(self.handle['run_id'],self.preview_env.value())
            if self.stop_requested:
                self.state.setText('중단 요청됨 · 실제 Worker 종료를 기다립니다.')
            elif not expert:
                self.state.setText('Worker '+status.status+' · '+str(record.get('progress',{}))+(' · Vector pause/resume는 전체 Scene에 적용' if self.engine.currentText()=='isaaclab' and int(self.execution.get('env_num',self.execution.get('num_envs',1)))>1 else ''))
            for camera, meta, raw in fresh_preview_frames(
                    self.handle['run_dir'], self.previews, self.generations, env_index=self.preview_env.value()):
                label = self.previews[camera]
                if not hasattr(self,'preview_metrics'):self.preview_metrics={}
                metric=self.preview_metrics.setdefault((self.handle['run_id'],self.preview_env.value(),camera),{'frames':0,'first_ns':time.monotonic_ns(),'latency_ns':[],'generation_skips':0,'previous_generation':0,'shape':meta.get('shape')})
                metric['frames']+=1;metric['last_ns']=time.monotonic_ns();metric['latency_ns'].append(metric['last_ns']-meta.get('published_monotonic_ns',metric['last_ns']));metric['generation_skips']+=max(0,meta['generation']-metric['previous_generation']-1) if metric['previous_generation'] else 0;metric['previous_generation']=meta['generation']
                metric['latency_ns']=metric['latency_ns'][-300:]
                image=ppm_image(raw)
                if expert:
                    self.expert_displayed.pop(camera, None)
                if not image.isNull():
                    label.setPixmap(QPixmap.fromImage(image))
                    label.set_camera_status(f'{label.title} · {image.width()}×{image.height()}')
                    if expert:
                        self.expert_displayed[camera] = (meta['generation'], meta.get('frame_index'))
            if expert:
                self.show_expert_controls(round_progress, controls_enabled and status.phase == 'running')
        except Exception as error:
            self.state.setText('실행 기록 확인 불가 · ' + str(error))
            self.ready = None
            self.outcome = None
            self.reset_frame_context()
            for name, view in self.previews.items():
                view.clear()
                view.setText(name + ' · 실행 기록 없음')
            if self.loss_chart:
                self.loss_chart.set_output(None)
            if getattr(self, 'observed_status', None) in ('completed', 'failed', 'cancelled'):
                self.handle = None
                self.timer.stop()
            self.buttons()
    def open_result(self):
        if self.handle:
            path=run_result_path(self.handle)
            if path is None:
                self.show_error('선택한 실행의 결과 경로가 누락되었거나 다른 실행에 사용 중입니다.')
                return
            if self.stage in ('simulation_evaluation', 'real_evaluation') and (path/'run.json').is_file():
                window = self.window()
                if hasattr(window, 'curation_dialog'):
                    window.curation.datasets.last_path = str(path)
                    window.curation.load_source(str(path))
                    window.curation_dialog.show()
                    window.curation_dialog.raise_()
                    return
            if path.exists():QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            else:self.show_error(f'저장된 결과 경로가 누락되었습니다 · {path}')
    def show_training_result(self):
        output=run_result_path(self.handle)
        if output is None:return
        path=output/'training-result.json'
        if path.is_file() and getattr(self,'_shown_training',None)!=self.handle['run_id']:
            from .builder_facade import CATALOG_ERRORS
            try:
                result=json.loads(path.read_text())
                message=json.dumps({'loss':result['metrics'],'checkpoints':result['checkpoints']},ensure_ascii=False)
                if self.observed_status == 'completed':
                    message += '\n학습 완료 · 새 체크포인트로 평가를 저장하면 이전 모델의 결과와 비교할 수 있습니다.'
            except CATALOG_ERRORS as error:
                message='학습 결과 요약을 읽을 수 없습니다 · '+str(error)
            self.log.appendPlainText(message);self._shown_training=self.handle['run_id']
