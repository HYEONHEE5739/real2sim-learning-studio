"""Single reconstruction control screen. Saved Project inputs remain backend-owned."""
from scene_contract.naming import numbered_path
import copy
import json
import os
from pathlib import Path
import tempfile
import time
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtCore import QSignalBlocker,QUrl,QProcess,QProcessEnvironment,QThread,QTimer,QSettings,pyqtSignal
from PyQt6.QtWidgets import (QDialog,QDialogButtonBox,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,
    QPushButton,QPlainTextEdit,QGroupBox,QProgressBar,QMessageBox,QScrollArea,QWidget)
from .project import Project
from .files import CATALOG_ERRORS,catalog_mapping,catalog_rows,read,write
from .candidate import Candidate, WORKSPACE_PIPELINE, catalog_candidates, require_workspace_candidate
from . import codex_cli


class AccountQuery(QThread):
    result=pyqtSignal(object)
    def run(self):
        try:self.result.emit({'snapshot':codex_cli.snapshot()})
        except Exception as error:self.result.emit({'error':str(error)})


def saved_configuration(project,candidate):
    """Read workspace configuration without editing Scene inputs."""
    path=project.root/'input/reconstruction.yaml'
    result=copy.deepcopy(read(path)if path.is_file()else{})
    frozen=project.root/'scratch/agent'/candidate/'reconstruction-config.yaml'
    if (frozen.parent/'workspace/run.json').is_file() and frozen.is_file():
        result=read(frozen)
    result['candidate']=candidate
    if not result.get('scene_state_id'):
        rows=project.read_evidence(resolve=False)['images']
        photos=[i for i in rows if i.get('role')=='scene_photo']
        states=[i.get('scene_state_id')for i in (photos or rows)if i.get('scene_state_id')and i.get('role')!='model_reference']
        if states:result['scene_state_id']=states[-1]
    return result


class CodexAccountControls:
    """One official login, usage, model and reasoning selector for Studio's Qt tools."""

    def build_account(self, inputs_layout, log_title):
        self.auth_process = QProcess(self)
        self.query = self.account = self.auth_guard = None
        self.pending_start = self.pending_close = False
        self.generation = 0
        self.preferences = QSettings('Real2Sim', 'BuilderCodex')
        cli=QGroupBox('Codex CLI');form=QVBoxLayout(cli);inputs_layout.addWidget(cli)
        account_row = QHBoxLayout();form.addLayout(account_row)
        self.login_status=QLabel('로그인 상태 확인 중…');account_row.addWidget(self.login_status,1)
        self.version=QLabel();account_row.addWidget(self.version)
        models=QHBoxLayout();form.addLayout(models)
        self.model=QComboBox();self.model.setEditable(True);self.model.setMinimumWidth(270)
        self.effort=QComboBox()
        models.addWidget(QLabel('모델'));models.addWidget(self.model,1);models.addWidget(QLabel('추론 강도'));models.addWidget(self.effort,1)
        self.model.currentTextChanged.connect(self.model_changed)
        self.usage_box=QVBoxLayout();form.addLayout(self.usage_box)
        self.usage_title=QLabel('Usage & Limits');self.usage_title.setStyleSheet('font-weight:600');self.usage_box.addWidget(self.usage_title)
        self.usage_rows=QVBoxLayout();self.usage_box.addLayout(self.usage_rows)
        row=QHBoxLayout();form.addLayout(row)
        self.refresh=QPushButton('사용량 새로고침');self.refresh.clicked.connect(lambda:self.refresh_account());row.addWidget(self.refresh)
        self.login=QPushButton('로그인');self.login.clicked.connect(self.authenticate);row.addWidget(self.login)
        self.login.setToolTip('공식 로그인으로 계정을 전환합니다. 이어서 실행하면 저장된 대화가 현재 로그인으로 재개됩니다.')
        self.logout = QPushButton('로그아웃')
        self.logout.clicked.connect(lambda: self.authenticate(logout=True))
        self.logout.hide()
        row.addWidget(self.logout)
        self.log_dialog = QDialog(self)
        self.log_dialog.setWindowTitle(log_title)
        self.log_dialog.resize(960, 620)
        log_layout = QVBoxLayout(self.log_dialog)
        self.summary = QPlainTextEdit(self.log_dialog)
        self.summary.setReadOnly(True)
        self.summary.setPlaceholderText('아직 표시할 로그가 없습니다.')
        log_layout.addWidget(self.summary, 1)
        close_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self.log_dialog)
        close_buttons.button(QDialogButtonBox.StandardButton.Close).setText('닫기')
        close_buttons.rejected.connect(self.log_dialog.close)
        log_layout.addWidget(close_buttons)
        self.auth_process.readyReadStandardOutput.connect(self.auth_output);self.auth_process.readyReadStandardError.connect(self.auth_output)
        self.auth_process.finished.connect(self.auth_finished);self.auth_process.errorOccurred.connect(self.auth_error)

    def clear_account(self):
        self.account=None;self.login_status.setText('로그인 상태 · 조회 불가');self.render_usage([])
        self.logout.hide()

    def render_usage(self,rows):
        while self.usage_rows.count():
            widget=self.usage_rows.takeAt(0).widget()
            if widget:widget.hide();widget.deleteLater()
        if not rows:self.usage_rows.addWidget(QLabel('사용량 · 조회 불가'));return
        for row in rows:
            minutes=row['minutes'];period='5시간'if minutes==300 else'주간'if minutes==10080 else str(minutes)+'분'if minutes else'기간 미제공'
            scope=row.get('model')or'적용 모델 미확인'
            reset=row.get('resets_at')
            if isinstance(reset,(float,int)):
                remaining=max(0,int(reset-time.time()));days,remain=divmod(remaining,86400);hours,remain=divmod(remain,3600)
                text=f'초기화까지 {days}일 {hours}시간 {remain//60}분 · '+time.strftime('%m/%d %H:%M',time.localtime(reset))
            else:text='초기화 시각 · 조회 불가'
            line = QWidget()
            labels = QHBoxLayout(line)
            labels.setContentsMargins(0,0,0,0)
            labels.addWidget(QLabel(f"{row['name']} · {scope} · {period} 한도     {row['remaining']:g}% 남음"), 1)
            labels.addWidget(QLabel(text))
            self.usage_rows.addWidget(line)
            bar=QProgressBar();bar.setRange(0,100);bar.setValue(round(row['remaining']));bar.setTextVisible(False)
            bar.setStyleSheet('QProgressBar { min-height: 8px; max-height: 8px; }')
            bar.setFixedHeight(8)
            self.usage_rows.addWidget(bar)

    def refresh_account(self):
        if self.query is not None or self.auth_process.state()!=QProcess.ProcessState.NotRunning:return
        generation=self.generation;self.query=AccountQuery(self)
        self.query.result.connect(lambda result:self.account_result(result,generation))
        self.query.finished.connect(self.query_finished);self.query.start();self.controls()

    def query_finished(self):
        self.query.deleteLater();self.query=None;self.controls()
        if self.pending_close and not self.busy():self.close()

    def show_account(self, snapshot):
        self.account=snapshot;self.version.setText(self.account['version'])
        logged=self.account['logged_in'];identity=self.account.get('account')or{}
        self.login_status.setText(('로그인됨'if logged else'로그인 필요')+' · '+' · '.join(str(identity[k])for k in ('email','planType')if identity.get(k)))
        self.login.setText('계정 전환'if logged else'로그인')
        self.logout.setVisible(logged)
        self.render_usage(self.account.get('usage',[]))

    def model_changed(self,*_):
        selected=self.effort.currentData()or self.preferences.value('effort','')
        self.effort.clear()
        row=next((m for m in (self.account or{}).get('models',[])if m['model']==self.model.currentText()),None)
        if row:
            for effort in row.get('supportedReasoningEfforts', []):self.effort.addItem(effort['reasoningEffort'],effort['reasoningEffort'])
            index=self.effort.findData(selected or row.get('defaultReasoningEffort'))
            if index<0:index=self.effort.findData(row.get('defaultReasoningEffort'))
            if index>=0:self.effort.setCurrentIndex(index)
        else:self.effort.addItem('CLI 기본값 · 지원 여부 미확인',None)

    def authenticate(self, *, logout=False):
        if self.busy()or self.pending_start or self.query is not None:return
        try:
            program=codex_cli.executable();codex_cli.capabilities(program)
            guard=codex_cli.auth_lock(exclusive=True);guard.__enter__();self.auth_guard=guard
            switch=bool(self.account and self.account['logged_in'])
            self.generation+=1;self.clear_account();self.model.clear();self.effort.clear()
            self.auth_action='logout' if switch or logout else 'login'
            self.auth_relogin = switch and not logout
            self.auth_process.setProcessEnvironment(self.cli_environment())
            self.auth_process.start(program,[self.auth_action]);self.controls()
            self.summary.setPlainText('공식 Codex 인증 절차를 진행하세요. 인증 정보는 이 Project에 저장하지 않습니다.')
        except Exception as error:
            self.release_auth();self.summary.setPlainText(str(error))
        self.open_log()

    def cli_environment(self):
        env=QProcessEnvironment()
        for key,value in codex_cli.environment().items():env.insert(key,value)
        return env

    def auth_output(self):
        # Official browser/device instructions are transient UI text, never a file.
        data=bytes(self.auth_process.readAllStandardOutput())+bytes(self.auth_process.readAllStandardError())
        self.summary.appendPlainText(data.decode(errors='replace')[-4000:])

    def auth_finished(self,code,*_):
        if self.auth_action=='logout' and self.auth_relogin and code==0 and not self.pending_close:
            self.auth_action='login';self.auth_process.start(codex_cli.executable(),['login']);return
        self.release_auth();self.controls()
        if not self.pending_close:self.refresh_account()

    def release_auth(self):
        if self.auth_guard:self.auth_guard.__exit__(None,None,None);self.auth_guard=None

    def auth_error(self,*_):
        self.release_auth();self.clear_account();self.summary.setPlainText('Codex 인증 프로세스를 실행하지 못했습니다.');self.controls()

    def open_log(self):
        if not self.log_dialog.isVisible():
            self.log_dialog.show()
            scrollbar = self.summary.verticalScrollBar()
            scrollbar.setValue(scrollbar.minimum())
        self.log_dialog.raise_()
        self.log_dialog.activateWindow()

class ImageAccountPanel(QWidget, CodexAccountControls):
    """Show only verified image-capable models. The user chooses any fallback."""
    changed = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.build_account(layout, 'Codex CLI · 계정 및 사용량')
        self.model.setEditable(False)
        self.model.setPlaceholderText('사용량 새로고침으로 모델 조회')
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.clear_account()
        self.login_status.setText('계정 조회 전 · 녹화에는 로그인이 필요 없습니다.')
        self.model.currentTextChanged.connect(self.changed)
        self.login.setToolTip('공식 Codex 인증 절차로 계정을 전환합니다.')
        self.controls()

    def busy(self):
        return self.query is not None or self.auth_process.state() != QProcess.ProcessState.NotRunning

    def controls(self):
        for widget in (self.login, self.refresh, self.logout, self.model, self.effort):
            widget.setEnabled(not self.busy())
        self.changed.emit()

    def account_result(self, result, generation):
        if generation != self.generation or self.pending_close:
            return
        selected = self.model.currentText()
        self.model.clear()
        self.effort.clear()
        if 'error' in result:
            self.clear_account()
            self.notice.setText(result['error'])
            self.controls()
            return
        snapshot = result['snapshot']
        self.show_account(snapshot)
        models = snapshot.get('models', [])
        preferred = []
        for row in models:
            name = row.get('model')
            if not name or not codex_cli.image_supported(name, models):
                continue
            self.model.addItem(name)
            if 'astra' in (name + ' ' + str(row.get('displayName', ''))).casefold():
                preferred.append(name)
        if not snapshot['logged_in']:
            message = '분석을 실행하려면 먼저 로그인하세요.'
        elif not self.model.count():
            message = snapshot.get('models_error') or '이 계정에서 이미지 입력 지원이 확인된 모델이 없습니다.'
        elif not preferred:
            message = 'Astra 이미지 모델이 없습니다. 다른 이미지 모델을 직접 선택하세요.'
        else:
            message = ''
        self.notice.setText(message)
        self.model.setPlaceholderText('이미지 분석 모델 선택')
        choice = selected if self.model.findText(selected) >= 0 else next(iter(preferred), '')
        self.model.setCurrentIndex(self.model.findText(choice))
        self.model_changed()
        self.controls()


class ReconstructionDialog(QDialog, CodexAccountControls):
    def __init__(self,project,python,parent=None,*,refit=False,source_scene=None,capture_ids=None,engine=None,
                 initial_candidate=None,validation_capture_ids=None,independent_capture_ids=None,
                 refit_request=None):
        super().__init__(parent)
        self.project=Project(project);self.python=str(python);self.refit=refit
        self.refit_request = copy.deepcopy(refit_request)
        self.refit_engine = engine
        self.source_identity=None
        self.initial_candidate=initial_candidate
        self.validation_capture_ids=list(validation_capture_ids or [])
        self.independent_capture_ids=list(independent_capture_ids or [])
        if sum(bool(x) for x in (initial_candidate,source_scene))>1:
            raise ValueError('Select a single alignment source')
        self.capture_ids=list(capture_ids or[])
        if source_scene:
            self.source_identity = self._package_identity(source_scene)
            if refit and capture_ids is not None:
                self._refit_selection()
        elif refit:
            self.source_identity = self._refit_selection()['source_identity']
        if Path(codex_cli.environment()['CODEX_HOME']).is_relative_to(self.project.root):raise ValueError('Codex 인증 폴더는 Project 밖에 있어야 합니다.')
        self.process=QProcess(self)
        self.started_at=None;self.stage_seen=None;self.stage_since=None
        self.temporary=None;self.report_started=False
        self.displayed_report = None
        saved=catalog_mapping(self.project.root/'input/reconstruction.yaml')
        state=catalog_mapping(self.project.root/'working/state.json')
        name=numbered_path(self.project.root/'scratch/agent','auto').name
        configured=saved.get('candidate')
        from .scene import identifier
        if configured and configured != state.get('candidate'):
            try:
                name=identifier(configured)
            except ValueError:
                pass
        self.fresh_run=False
        self.recover_from_files=False
        active=state.get('candidate')
        self.candidate=QComboBox()
        self.candidate.setAccessibleName('Scene 실행 기록')
        if refit:
            self._load_refit_history()
        else:
            identifier(name)
            self.load_run_history(active,name)
        self.setWindowTitle('Agent Real2Sim · 정밀 정합' if refit else 'Agent Real2Sim · Scene 만들기')
        from .ui_theme import apply_style
        apply_style(self)
        layout=QVBoxLayout(self);layout.setSpacing(8)
        title=QLabel(self.windowTitle());title.setObjectName('dashboardTitle');layout.addWidget(title)
        self.inputs_scroll = QScrollArea()
        self.inputs_scroll.setWidgetResizable(True)
        self.inputs_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.inputs_scroll.setMinimumHeight(200)
        content = QWidget()
        inputs_layout = QVBoxLayout(content)
        inputs_layout.setContentsMargins(0, 0, 0, 0)
        inputs_layout.setSpacing(8)
        self.inputs_scroll.setWidget(content)
        layout.addWidget(self.inputs_scroll, 1)
        self.build_account(inputs_layout, 'Scene 제작 로그 · 검토 사항')
        scene=QGroupBox('Scene');scene_layout=QVBoxLayout(scene);inputs_layout.addWidget(scene)
        work_row = QHBoxLayout();scene_layout.addLayout(work_row)
        work_row.addWidget(QLabel(self.project.info['name']))
        work_row.addWidget(self.candidate, 1)
        if refit:
            source = self.source_identity['revision'] if self.source_identity else ''
            scene_layout.addWidget(QLabel(f'기준 Scene · {source}'))
        evidence = QLabel('' if refit else
                          '여러 각도의 휴대폰 사진과 메모로 모델을 만들고, 같은 배치의 Scene Prepare Capture 전체의 Side/Wrist와 측정 q로 배치를 맞춥니다.')
        self.input_summary = evidence
        evidence.setWordWrap(True)
        scene_layout.addWidget(evidence)
        progress=QGroupBox('Scene 제작 진행 상황');steps=QVBoxLayout(progress);layout.addWidget(progress)
        self.stage_labels={}
        titles=(('analysis','Codex 코드 작성 · 렌더 실험'),
                ('fitting','Scene · Native 관측 검증'),
                ('checkpoint','검토 결과 저장' if refit else 'Scene 초안 저장'))
        for key,title in titles:
            label=QLabel('○ '+title);steps.addWidget(label);self.stage_labels[key]=(label,title)
        self.current=QLabel('저장된 작업 확인 중…');self.current.setWordWrap(True);steps.addWidget(self.current)
        self.pixel_summary=QLabel();self.pixel_summary.setWordWrap(True);self.pixel_summary.hide();steps.addWidget(self.pixel_summary)
        self.elapsed=QLabel();steps.addWidget(self.elapsed);self.elapsed.hide()
        row=QHBoxLayout();layout.addLayout(row)
        self.start=QPushButton('재정합 시작' if refit else '새로 생성')
        self.start.setObjectName('primaryAction')
        self.start.clicked.connect(lambda: self.run(fresh=True));row.addWidget(self.start)
        self.start.setToolTip('현재 입력으로 새 Candidate를 생성합니다.')
        self.resume=QPushButton('이어서 실행');self.resume.clicked.connect(lambda: self.run())
        self.resume.setToolTip('표시된 Candidate의 저장된 입력과 Codex 대화로 이어서 실행합니다.')
        row.addWidget(self.resume)
        self.file_recovery=QPushButton('작업 파일로 복구')
        self.file_recovery.setToolTip('이전 대화는 보존하고, 저장된 작업 파일로 새 Codex 대화를 시작합니다.')
        self.file_recovery.clicked.connect(lambda: self.run(recover_from_files=True))
        self.file_recovery.hide()
        row.addWidget(self.file_recovery)
        self.stop=QPushButton('중단');self.stop.setObjectName('stopAction');self.stop.clicked.connect(self.request_stop);self.stop.setEnabled(False);row.addWidget(self.stop)
        review_actions = QHBoxLayout()
        layout.addLayout(review_actions)
        self.evidence_button = QPushButton('제작 기록 / 결과 이미지 보기')
        self.evidence_button.clicked.connect(self.open_evidence)
        review_actions.addWidget(self.evidence_button, 1)
        self.log_button = QPushButton('실행 로그 / 검토 사항 보기')
        self.log_button.clicked.connect(self.open_log)
        review_actions.addWidget(self.log_button, 1)

        self.process.readyReadStandardOutput.connect(self.discard_output);self.process.readyReadStandardError.connect(self.discard_output)
        self.process.finished.connect(self.finished);self.process.errorOccurred.connect(self.process_error)
        self.process.stateChanged.connect(lambda _:self.controls())
        self.timer=QTimer(self);self.timer.setInterval(1000);self.timer.timeout.connect(self.update_progress);self.timer.start()

        self.candidate.currentIndexChanged.connect(self.run_selected)
        self.clear_account();self.update_progress();self.controls();QTimer.singleShot(0,self.refresh_account)
        self.resize(800, self._preferred_height())

    def _preferred_height(self):
        scroll = self.inputs_scroll
        content = scroll.widget()
        content.layout().activate()
        content.setMinimumHeight(content.sizeHint().height())
        self.layout().activate()
        height = self.height() + content.minimumHeight() - scroll.viewport().height() if self.isVisible() else (
            self.layout().sizeHint().height() - scroll.sizeHint().height() + content.minimumHeight())
        return min(height, self.screen().availableGeometry().height() - 40)

    def _fit_account_panel(self):
        height = self._preferred_height()
        if self.height() < height:
            self.resize(self.width(), height)

    @property
    def candidate_name(self):
        return self.candidate.currentData() if isinstance(self.candidate,QComboBox) else self.candidate.text()

    def load_run_history(self,active,fallback):
        history=[]
        for folder,info in catalog_candidates(self.project):
            if info.get('source_revision'):continue
            report_path=folder/'reconstruction.json'
            try:
                report=catalog_mapping(report_path)
                if not report and not self.library_draft(folder,info):continue
                latest=(report_path if report else folder/'candidate.json').stat().st_mtime_ns
                history.append((latest,folder.name,report))
            except CATALOG_ERRORS:
                continue
        for _,name,report in sorted(history,reverse=True):
            self.candidate.addItem(self.run_caption(name,report),name)
        self.history_names={name for _,name,_ in history}
        if history:
            self.candidate.setCurrentIndex(max(0,self.candidate.findData(active or '')))
        else:
            self.candidate.addItem(fallback+' · 실행 전',fallback)

    @staticmethod
    def run_caption(name,report,stage=None):
        status=report.get('status','실행 전')
        if not isinstance(status,str):status='READ_ERROR'
        label={'STOPPED':'중단','RUNNING':'진행 중','PAUSED':'일시 중지','FAILED':'실패','DRAFT_READY':'초안 생성 완료','PARTIAL_DRAFT':'부분 Scene',
               'NEEDS_RUNTIME':'실행 환경 필요','NEEDS_REVIEW':'검토 필요','NEEDS_MORE_DATA':'추가 자료 필요'}.get(status,status)
        stage=report.get('failed_stage',stage)
        if type(stage) is int:
            label+=f' · Stage {stage}'
        return f'{name} · {label}'

    @staticmethod
    def library_draft(folder, info):
        scene=folder/'candidate_scene.yaml'
        return (info.get('status')=='OPEN' and not scene.is_symlink()
                and any(isinstance(obj.get('object_asset'),dict) and obj['object_asset'].get('user_selected')
                        for obj in catalog_rows(catalog_mapping(scene),'objects')))

    def run_selected(self):
        self.report_started=False
        self.displayed_report = None
        self.elapsed.hide()
        self.summary.clear()
        self.update_progress()
        self.controls()

    def _package_identity(self, source):
        from dataclasses import asdict
        from scene_contract.package import load_scene

        path = Path(source).resolve()
        if not path.is_relative_to(self.project.root):
            raise ValueError('Refit source belongs to another Project')
        return asdict(load_scene(path).identity)

    def _refit_selection(self):
        if self.initial_candidate:
            rows=[r for r in self.project.read_evidence(resolve=False)['images']
                  if r.get('snapshot_id') in self.capture_ids and r.get('capture_manifest')]
            layouts={r['scene_state_id'] for r in rows if r.get('scene_state_id')}
            if not self.capture_ids or len(layouts)!=1:
                raise ValueError('한 배치에서 촬영한 Capture를 선택하세요.')
            from .automation import alignment_source_identity
            owner=Candidate(self.project,self.initial_candidate)
            return {'scene_state_id':layouts.pop(),'capture_ids':self.capture_ids,
                    'source_identity':alignment_source_identity(self.project,owner)}
        from .automation import select_refit_pairs
        selected=select_refit_pairs(self.project,capture_ids=self.capture_ids,source_identity=self.source_identity)
        if selected.get('code'):raise ValueError(selected['code']+': '+'; '.join(selected['needs']))
        return selected

    def _load_refit_history(self):
        parent = self.project.root/'scratch/agent'
        engine = 'isaac' if self.refit_engine == 'isaaclab' else self.refit_engine or 'mujoco'
        history = []
        for folder, info in catalog_candidates(self.project):
            path = folder/'reconstruction-config.yaml'
            if path.is_symlink() or not path.is_file():
                continue
            try:
                source = info.get('source_revision') or {}
                report = catalog_mapping(folder/'reconstruction.json')
                if (folder/'reconstruction.json').is_file() and report.get('pipeline') != WORKSPACE_PIPELINE:
                    continue
                config = catalog_mapping(path)
                if (self.source_identity and source.get('identity') == self.source_identity
                        and config.get('fitting', {}).get('engine', 'mujoco') == engine
                        and (self.refit_request is not None or sorted(config.get('refit_capture_ids', [])) == sorted(self.capture_ids))):
                    history.append((path.stat().st_mtime_ns, folder.name, report))
            except CATALOG_ERRORS:
                continue
        with QSignalBlocker(self.candidate):
            self.candidate.clear()
            for _, name, report in sorted(history, reverse=True):
                self.candidate.addItem(self.run_caption(name, report), name)
            if not history:
                self.candidate.addItem('새 정밀 정합', numbered_path(parent, 'refit').name)
        self.history_names = {name for _, name, _ in history}

    def configuration(self,candidate=None):
        name = candidate or self.candidate_name
        result=saved_configuration(self.project,name)
        if self.refit:
            if (self.project.root/'scratch/agent'/name/'workspace/run.json').is_file():
                return result
            if self.refit_engine:result.setdefault('fitting',{})['engine']='isaac'if self.refit_engine=='isaaclab'else self.refit_engine
            for key in ('initial_scene_candidate','validation_capture_ids','independent_capture_ids'):
                result.pop(key,None)
            if self.refit_request is not None:
                if not self._has_refit_inputs():
                    raise ValueError('촬영 · 정밀 정합 창에서 정합 입력을 선택하세요.')
                result.update(self.refit_request, refit_source_identity=self.source_identity)
                return result
            selected = self._refit_selection()
            result['refit_source_identity']=selected['source_identity']
            result['refit_capture_ids']=self.capture_ids
            if self.initial_candidate:result['initial_scene_candidate']=self.initial_candidate
            if self.validation_capture_ids:result['validation_capture_ids']=list(self.validation_capture_ids)
            if self.independent_capture_ids:result['independent_capture_ids']=list(self.independent_capture_ids)
            result['scene_state_id']=selected['scene_state_id']
        return result

    def _has_refit_inputs(self):
        if self.refit_request is None:
            return bool(self.capture_ids)
        request = self.refit_request
        return bool(request.get('scene_state_id') and
                    set(request['refit_capture_ids']) - set(request['validation_capture_ids']))

    def _update_refit_summary(self, root):
        path = root/'reconstruction-config.yaml'
        saved = catalog_mapping(path) if (root/'workspace/run.json').is_file() else {}
        request = saved or self.refit_request or {
            'refit_capture_ids': self.capture_ids, 'validation_capture_ids': self.validation_capture_ids,
            'independent_capture_ids': self.independent_capture_ids,
        }
        validation = len(request.get('validation_capture_ids', ()))
        training = len(request.get('refit_capture_ids', ())) - validation
        independent = len(request.get('independent_capture_ids', ()))
        if training == 0 and not saved:
            self.input_summary.setText('새 정합 입력 0건 · 이전 작업을 선택하거나 촬영 창에서 입력을 추가하세요.')
            return
        parts = [f'정합 {training}건']
        if validation:
            parts.append(f'비교 {validation}건')
        if independent:
            parts.append(f'독립 평가 {independent}건')
        parts.append('카메라 다시 잠금' if request.get('relock_cameras') else '카메라 잠금 유지')
        self.input_summary.setText(('저장된 입력 · ' if saved else '선택된 입력 · ') + ' · '.join(parts))

    def busy(self):return self.process.state()!=QProcess.ProcessState.NotRunning

    def controls(self):
        auth=self.auth_process.state()!=QProcess.ProcessState.NotRunning
        query=self.query is not None
        locked=self.busy()or auth or self.pending_start
        self.start.setEnabled(not locked and not query and (not self.refit or self._has_refit_inputs()))
        root=self.project.root/'scratch/agent'/self.candidate_name
        if self.refit:
            self._update_refit_summary(root)
        path=root/'reconstruction.json'
        report=catalog_mapping(path)
        if self.resume is not None:
            self.candidate.setEnabled(not locked)
            info=catalog_mapping(root/'candidate.json') if (root/'candidate_scene.yaml').is_file() else {}
            resumable = report.get('pipeline') == WORKSPACE_PIPELINE if path.is_file() else self.library_draft(root, info)
            if self.refit:
                resumable = (root/'workspace/run.json').is_file() and report.get('export_status') != 'REVIEW_PACKAGE_READY'
            self.resume.setEnabled(not locked and not query and info.get('status')=='OPEN' and resumable)
        can_recover = (report.get('pipeline') == WORKSPACE_PIPELINE
                       and report.get('status') == 'FAILED' and (root/'workspace/codex-session.json').is_file()
                       and not (root/'workspace/validated.json').is_file()
                       and report.get('error_code') not in ('AUTHENTICATION_FAILED', 'NETWORK_FAILED', 'MODEL_UNAVAILABLE'))
        self.file_recovery.setVisible(can_recover)
        self.file_recovery.setEnabled(can_recover and not locked and not query)
        self.model.setEnabled(not locked);self.effort.setEnabled(not locked)
        self.login.setEnabled(not locked and not query);self.refresh.setEnabled(not auth and not query)
        self.logout.setEnabled(not locked and not query)
        self.stop.setEnabled(self.busy())

    def account_result(self,result,generation):
        if generation!=self.generation:return
        if 'error'in result:
            self.clear_account()
            self.summary.setPlainText(result['error'])
            self.pending_start=False
            self.controls();return
        self.show_account(result['snapshot'])
        QTimer.singleShot(0, self._fit_account_panel)
        selected=self.model.currentText()or str(self.preferences.value('model',''))
        self.model.blockSignals(True);self.model.clear()
        for model in self.account['models']:self.model.addItem(model['model'])
        if selected:self.model.setCurrentText(selected)
        elif self.account['models']:
            default=next((m for m in self.account['models']if m.get('isDefault')),self.account['models'][0]);self.model.setCurrentText(default['model'])
        self.model.blockSignals(False);self.model_changed()
        self.model.setPlaceholderText('지원 모델 ID 직접 입력'if not self.account['models']else'모델 선택')
        if self.pending_start:
            self.pending_start=False
            if not self.account['logged_in']:self.summary.setPlainText('Builder Codex 로그인 후 이어서 실행하세요.')
            else:
                try:self.launch()
                except Exception as error:
                    self.summary.setPlainText(str(error))
                    self.open_log()
        self.controls()

    def run(self,*,fresh=False,recover_from_files=False):
        if self.busy()or self.query is not None or self.pending_start:return
        if not fresh and not self.resume.isEnabled():return
        if self.refit and fresh and not self._has_refit_inputs():
            self.summary.setPlainText('촬영 · 정밀 정합 창에서 정합 입력을 선택하세요.')
            self.open_log()
            return
        if fresh and not self.refit:
            from .agent_workspace import initial_capture_availability
            name=numbered_path(self.project.root/'scratch/agent','auto').name
            try:
                has_captures,eligible=initial_capture_availability(self.project,self.configuration(name))
            except CATALOG_ERRORS as error:
                self.summary.setPlainText('저장된 캡처 검사 실패 · '+str(error))
                return
            if has_captures and not eligible:
                yes,no=QMessageBox.StandardButton.Yes,QMessageBox.StandardButton.No
                message=('저장된 캡처 중 정합 적격 항목이 0건입니다. '
                         '이대로 진행하면 초안(PARTIAL_DRAFT)만 생성됩니다. 계속하시겠습니까?')
                if QMessageBox.question(self,'정합 적격 캡처 없음',message,yes|no,no)!=yes:
                    return
        self.fresh_run=fresh
        self.recover_from_files=recover_from_files
        self.pending_start=True;self.refresh_account();self.controls()

    def launch(self):
        prefix = 'refit' if self.refit else 'auto'
        name=numbered_path(self.project.root/'scratch/agent',prefix).name if self.fresh_run else self.candidate_name
        require_workspace_candidate(self.project.root/'scratch/agent'/name)
        if not self.refit and not self.fresh_run:
            owner=Candidate(self.project,name)
            owner.require_open()
            from .scene import SCHEMA
            scene=owner.scene
            if not isinstance(scene,dict) or scene.get('schema')!=SCHEMA:
                raise ValueError(f'Candidate Scene을 읽을 수 없습니다: {name}')
        config=self.configuration(name)
        if self.account and self.account.get('logged_in'):
            codex_cli.selection_args(self.model.currentText(),self.effort.currentData(),self.account['models'])
        from real2sim_builder.candidate import project_busy
        if project_busy(self.project):raise ValueError('이 Project가 실행 중입니다. 기존 작업 종료 후 재개하세요.')
        if self.fresh_run:
            if not self.refit:
                from .candidate import exclusive
                with exclusive(self.project):
                    Candidate.create(self.project,name,pending_capture_selection=True)
                    self.project.control('resume')
            index=self.candidate.findData(name)
            if index<0:
                self.candidate.insertItem(0,name+' · 실행 전',name)
                index=0
            self.history_names.add(name)
            self.candidate.setCurrentIndex(index)
            self.fresh_run=False
        if self.temporary:self.temporary.cleanup()
        self.temporary=tempfile.TemporaryDirectory(prefix='real2sim-reconstruct-')
        path=Path(self.temporary.name)/'configuration.yaml';write(path,config)
        args=['refit-pairs'if self.refit else'reconstruct',str(self.project.root),'--candidate',name,'--config',str(path)]
        if self.refit:args+=['--scene-state',config.get('scene_state_id','')]
        if self.recover_from_files:
            args.append('--recover-from-files')
            self.recover_from_files=False
        self.preferences.setValue('model',self.model.currentText());self.preferences.setValue('effort',self.effort.currentData()or'')
        self.start_cli(args)

    def start_cli(self,args):
        env=QProcessEnvironment.systemEnvironment();root=Path(__file__).absolute().parents[1]
        repository=root.parent.parent
        paths=[str(root),str(repository/'scene_contract/src')]
        env.insert('PYTHONPATH',os.pathsep.join(paths));env.remove('PYTHONHOME');env.insert('PYTHONNOUSERSITE','1');env.insert('PYTHONDONTWRITEBYTECODE','1')
        env.insert('REAL2SIM_CODEX_HOME',codex_cli.environment()['CODEX_HOME'])
        env.insert('REAL2SIM_CODEX_MODEL',self.model.currentText());env.insert('REAL2SIM_CODEX_EFFORT',self.effort.currentData()or'')
        self.report_started=True;self.report_mtime=(self.project.root/'scratch/agent'/self.candidate_name/'reconstruction.json').stat().st_mtime_ns if (self.project.root/'scratch/agent'/self.candidate_name/'reconstruction.json').exists()else None
        self.summary.clear();self.started_at=time.monotonic();self.stage_seen=None;self.stage_since=None
        self.elapsed.setText('이번 실행 00:00 · 시작 중');self.elapsed.show()
        self.process.setProcessEnvironment(env);self.process.start(self.python,['-B','-m','real2sim_builder.cli',*args])

    def request_stop(self):
        if self.busy():self.project.control('stop');self.summary.setPlainText('중단 요청 · 하위 프로세스 종료와 결과 보존을 기다리는 중…')

    def discard_output(self):
        self.process.readAllStandardOutput();self.process.readAllStandardError()

    def process_error(self,*_):
        self.summary.setPlainText('실행 실패 · '+self.process.errorString());self.controls()

    def update_progress(self):
        if not self.refit and not self.busy() and not self.pending_start:
            parent=self.project.root/'scratch/agent'
            if any(not (parent/name/'candidate.json').is_file() or not (parent/name/'candidate_scene.yaml').is_file()
                   for name in self.history_names):
                current=self.candidate_name
                blocked=self.candidate.blockSignals(True)
                try:
                    self.candidate.clear()
                    self.load_run_history(current,numbered_path(parent,'auto').name)
                finally:
                    self.candidate.blockSignals(blocked)
                self.summary.setPlainText('삭제되거나 누락된 Candidate를 목록에서 제외했습니다.')
                self.controls()
                self.report_started=True
        root=self.project.root/'scratch/agent'/self.candidate_name
        try:
            state=self.project.state;report=json.loads((root/'reconstruction.json').read_text())if(root/'reconstruction.json').is_file()else{}
            stage=state.get('stage')if self.busy() and state.get('candidate') in (None,self.candidate_name) else None
            if self.busy() and self.started_at is not None:
                now=time.monotonic()
                if stage!=self.stage_seen:self.stage_seen=stage;self.stage_since=now
                total=int(now-self.started_at)
                text=f'이번 실행 {total//60:02d}:{total%60:02d}'
                if stage and self.stage_since is not None:
                    seconds=int(now-self.stage_since)
                    text+=f' · 현재 단계 {seconds//60:02d}:{seconds%60:02d}'
                self.elapsed.setText(text+' · 실행 중')
            if not self.busy() and report and not self.report_started and report != self.displayed_report:
                self.show_report(report)
            if report and report.get('pipeline') != WORKSPACE_PIPELINE and not self.busy():
                self.current.setText('이전 Reconstruction 기록 · 새 Candidate에서 Agent를 실행할 수 있습니다.')
                return
            mapping={'AGENT_INPUTS':'analysis','AGENT_WORKSPACE':'analysis',
                     'WORKSPACE_VALIDATION':'fitting','CHECKPOINT':'checkpoint'}
            saved = bool(report.get('saved_draft') or report.get('selected_checkpoint'))
            complete = {'analysis': saved or bool(report.get('modeling_calls')),
                        'fitting': bool(report.get('selected_checkpoint')),
                        'checkpoint': bool(report.get('selected_checkpoint')) if self.refit else saved}
            for key,(label,title) in self.stage_labels.items():
                text=('● ' if mapping.get(stage)==key else '✓ ' if complete[key] else '○ ')+title
                if label.text()!=text:label.setText(text)
            labels={'AGENT_INPUTS':'Scene 관측과 Library 버전 준비 중',
                    'AGENT_WORKSPACE':'Codex 작업 폴더에서 코드·도구 실행 중',
                    'WORKSPACE_VALIDATION':'제출 Scene과 선택한 Native 관측 검증 중',
                    'CHECKPOINT':'검토 결과 저장 중'}
            count=state.get('codex_calls',0) if self.busy() else report.get('modeling_calls',0)
            calls=f'Codex 시도 {count}회'
            self.current.setText(f"현재 작업: {labels.get(stage,report.get('status','대기'))} · {calls}")
            if self.refit and 'fitting_iterations' in report:
                self.current.setText(self.current.text() + f" · 정합 검토 {report['fitting_iterations']}회")
            summary = (report.get('selection') or {}).get('summary', '')
            self.pixel_summary.setText(summary)
            self.pixel_summary.setVisible(bool(summary))
            if report:
                caption=self.run_caption(self.candidate_name,report)
                if caption!=self.candidate.currentText():
                    self.candidate.setItemText(self.candidate.currentIndex(),caption)
        except CATALOG_ERRORS:
            self.current.setText('현재 작업 기록을 읽을 수 없습니다.')

    def open_evidence(self):
        path=self.project.root/'scratch/agent'/self.candidate_name/'evidence/index.html'
        if path.is_file()and not path.is_symlink()and path.resolve().is_relative_to(self.project.root.resolve()):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.information(self, '제작 기록', '아직 생성된 제작 기록이 없습니다.')

    def show_report(self,report):
        status=report.get('status','FAILED');code=report.get('error_code')
        names={'PARTIAL_DRAFT':'Scene 초안 저장 · 검토 사항 있음','NEEDS_MORE_DATA':'추가 자료 필요','STOPPED':'중단 · 저장된 작업 보존',
               'DRAFT_READY':'초안 Package 생성 · 센서/물리 정확도 별도 검증',
               'FAILED':'실패 · 저장된 작업 보존','USAGE_LIMIT':'사용량 한도 도달 · 한도 충전 또는 계정 전환 후 이어서 실행',
               'AUTHENTICATION_FAILED':'인증 필요 · 로그인 후 이어서 실행','MODEL_UNAVAILABLE':'모델 접근 불가 · 모델을 다시 선택하세요.'}
        if status=='STOPPED' and report.get('pipeline')==WORKSPACE_PIPELINE:
            names['STOPPED']='중단 · 이어서 실행 가능'
        if status=='DRAFT_READY' and report.get('pipeline')==WORKSPACE_PIPELINE and not report.get('review_package'):
            names['DRAFT_READY']='Scene 초안 저장 · Native Package 미완료'
        self.summary.setPlainText(names.get(code,names.get(status,status))+'\n'+str(report.get('error',''))+'\n'+'\n'.join(report.get('needs',[])))
        session=report.get('codex_session',{})
        mode=session.get('session_mode')
        if mode=='RESUMED_THREAD':
            self.summary.appendPlainText('Codex 세션 · 기존 대화 재개' if session.get('thread_id')
                                         else 'Codex 세션 · 기존 대화 재개 시도')
        elif mode=='FILES_RECOVERY':
            self.summary.appendPlainText('Codex 세션 · 저장된 작업 파일로 새 대화 시작')
        if report.get('saved_draft'):
            self.summary.appendPlainText('Scene 초안 저장됨 · 같은 Candidate에서 계속 수정할 수 있습니다.')
        if report.get('trial_validation') == 'NOT_RUN':
            self.summary.appendPlainText('복구한 미검증 정합 초안 · 제작 기록에서 열고 이어서 실행할 수 있습니다.')
        comparison=report.get('stages',{}).get('native_comparison')
        if comparison:
            self.summary.appendPlainText(f"Native 비교 영상 {comparison['views']} / {comparison['requested']}개 · 제작 기록에서 확인")
        selection = report.get('selection', {})
        if selection.get('summary'):
            self.summary.appendPlainText('정합 후보 판정 · ' + selection['summary'])
            if report.get('retained_previous_scene'):
                pixels = selection.get('pixels')
                retained = '기존 Scene 유지'
                if pixels:
                    retained += (f" · 균등 평균 {pixels['mean_before_px']:.2f} px"
                                 f" · 최대 그룹 오차 {pixels['max_group_before_px']:.2f} px")
                self.summary.appendPlainText(retained)
        if report.get('draft'):
            pending=report['draft']['pending_assets']
            self.summary.appendPlainText('부분 Scene · 제작 대기 자산 '+', '.join(pending))
        if report.get('review_package'):
            package=report['review_package']
            loaded=package['native_readiness'].get('mujoco',{}).get('pose')
            self.summary.appendPlainText('Real/Sim · '+package['identity']['revision']+' · MuJoCo Pose '+str(loaded))
        if report.get('alignment_status'):self.summary.appendPlainText('Real/Sim 정합 · '+report['alignment_status'])
        for view in report.get('observation_metrics', []):
            values=[]
            for obj in view['objects']:
                landmark=obj.get('landmark_rmse_px')
                iou=obj.get('iou')
                if landmark is not None or iou is not None:
                    parts=([f'{landmark:.2f} px'] if landmark is not None else [])
                    parts+=([f'IoU {iou:.3f}'] if iou is not None else [])
                    values.append(obj['object_id']+' '+', '.join(parts))
            text=' · '.join(values) if values else '객체 관측으로 평가할 수 없음'
            self.summary.appendPlainText(f"{view['camera']} / {view['image_id']} · {text}")
        if report.get('completion'):
            c=report['completion'];self.summary.appendPlainText('Object 재구성: '+c['object_reconstruction']+' / Scene 좌표 합성: '+c['scene_compilation']+' / 센서·물리·Task 정확도: NOT_VERIFIED')
        for row in report.get('history',[]):
            if 'metrics'in row:
                values=['%s/%s MAE %.5f'%(r.get('camera_type','?'),r['split'],r['mae'])for r in row['metrics'].get('images',[])]
                self.summary.appendPlainText('반복 '+str(row['iteration']+1)+' · '+('Best 채택'if row['accepted']else'Best 유지')+' · '+'; '.join(values))
        self.displayed_report = report
        scrollbar = self.summary.verticalScrollBar()
        scrollbar.setValue(scrollbar.minimum())

    def finished(self,code,*_):
        if self.started_at is not None:
            seconds=int(time.monotonic()-self.started_at);self.elapsed.setText(f'이번 실행 {seconds//60:02d}:{seconds%60:02d} · 종료');self.started_at=None
        self.discard_output();self.report_started=False
        root=self.project.root/'scratch/agent'/self.candidate_name;path=root/'reconstruction.json'
        try:
            if path.stat().st_mtime_ns!=getattr(self,'report_mtime',None):
                self.show_report(read(path))
            elif code:
                self.summary.setPlainText('실행 실패 · 종료 코드 '+str(code))
        except CATALOG_ERRORS as error:
            if code:self.summary.setPlainText(f'실행 실패 · 종료 코드 {code} · {error}')
        if self.temporary:self.temporary.cleanup();self.temporary=None
        self.report_started=True;self.update_progress();self.controls();self.refresh_account()
        if self.pending_close and self.query is None:self.close()

    def reject(self):
        self.close()

    def closeEvent(self,event):
        if self.busy()or self.query is not None or self.auth_process.state()!=QProcess.ProcessState.NotRunning:
            self.pending_close=True;self.request_stop()
            if self.auth_process.state()!=QProcess.ProcessState.NotRunning:self.auth_process.terminate()
            event.ignore();return
        self.timer.stop()
        self.log_dialog.close()
        if self.temporary:self.temporary.cleanup()
        event.accept()
