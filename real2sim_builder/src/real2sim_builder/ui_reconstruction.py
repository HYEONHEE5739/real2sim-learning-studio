"""Single reconstruction control screen. Saved Project inputs remain backend-owned."""
from scene_contract.naming import numbered_path
import copy
import json
import os
from pathlib import Path
import tempfile
import time
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtCore import QUrl,QProcess,QProcessEnvironment,QThread,QTimer,QSettings,pyqtSignal
from PyQt6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,
    QPushButton,QPlainTextEdit,QGroupBox,QProgressBar,QMessageBox)
from .project import Project
from .files import CATALOG_ERRORS,catalog_mapping,catalog_rows,read,write,sha
from .candidate import Candidate,catalog_candidates
from . import codex_cli


class AccountQuery(QThread):
    result=pyqtSignal(object)
    def run(self):
        try:self.result.emit({'snapshot':codex_cli.snapshot()})
        except Exception as error:self.result.emit({'error':str(error)})


def saved_configuration(project,candidate):
    """Read the latest typed plan; opening this UI never edits Scene inputs."""
    path=project.root/'input/reconstruction.yaml'
    result=copy.deepcopy(read(path)if path.is_file()else{})
    # A stopped structural review may already have a newer Candidate-local plan.
    review=project.root/'scratch/agent'/candidate/'review-config.yaml'
    if review.is_file():result=copy.deepcopy(read(review))
    result['candidate']=candidate
    if not result.get('scene_state_id'):
        rows=project.read_evidence(resolve=False)['images']
        photos=[i for i in rows if i.get('role')=='scene_photo']
        states=[i.get('scene_state_id')for i in (photos or rows)if i.get('scene_state_id')and i.get('role')!='model_reference']
        if states:result['scene_state_id']=states[-1]
    return result


def choose_alignment(project_roots, python, parent, *, engine=None):
    """Select a frozen Scene and assign complete Captures to fit or validation."""
    from PyQt6.QtWidgets import QDialogButtonBox, QFormLayout, QInputDialog, QScrollArea, QWidget
    options = {}
    for root in project_roots:
        try:
            project=Project(root,read_only=True)
        except CATALOG_ERRORS:
            continue
        for folder,_ in catalog_candidates(project):
            path=folder/'candidate_scene.yaml'
            try:
                receipt=path.parent/'reconstruction.json'
                report=read(receipt) if receipt.is_file() else {}
                scene=read(path)
                eligible=bool(report.get('review_package') or (scene.get('objects') and
                    all(obj['pose']['value'] is not None for obj in scene['objects'])))
                if eligible:
                    options[f'{Path(root).name} / {path.parent.name}'] = Path(root), path.parent.name, report, scene.get('reconstruction_state', {}).get('input_image_ids', [])
            except CATALOG_ERRORS:
                continue
    title = 'Real/Sim 정밀 정합'
    if not options:
        raise ValueError('정밀 정합에 사용할 저장 Scene이 없습니다.')
    choice, ok = QInputDialog.getItem(parent,title,'시작할 Scene',sorted(options),0,False)
    if not ok:
        return
    root, name, report, source_image_ids = options[choice]
    used = set(report.get('capture_selection',{}).get('all',[]))
    records = {}
    missing = set()
    from .scene import local_path
    for im in catalog_rows(catalog_mapping(root/'input/evidence.yaml'),'images'):
        key=im.get('snapshot_id')
        if not isinstance(key,str) or not key or not im.get('capture_manifest'):
            continue
        try:
            if not all(isinstance(im[k],str) and im[k] for k in ('id','camera','capture_manifest','scene_state_id','snapshot_id')):
                raise ValueError('Invalid Capture metadata')
            if not all(local_path(root,im[k]).is_file() for k in ('capture_manifest','path')):
                raise ValueError('Missing Capture file')
        except (*CATALOG_ERRORS,RuntimeError):
            missing.add(key)
            continue
        if im['id'] in source_image_ids:
            used.add(key)
        records.setdefault(key,[]).append(im)
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel('같은 배치에서 촬영한 Capture를 선택하세요.'))
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget()
    rows = QFormLayout(content)
    selectors = {}
    for key, images in sorted(records.items()):
        if (key in missing or len({im['camera'] for im in images})!=len(images)
                or len({im['capture_manifest'] for im in images})!=1
                or len({im['scene_state_id'] for im in images})!=1):
            continue
        role = QComboBox()
        role.addItem('제외', None)
        if key not in used and all(im.get('split')!='validation' for im in images):
            role.addItem('정합','train')
        role.addItem('기존 결과 비교' if key in used else '별도 비교', 'validation')
        if key not in used:
            role.addItem('독립 평가용으로 제외', 'independent')
        rows.addRow(f"{images[0]['scene_state_id']} / {key}",role)
        selectors[key] = role
    if not selectors:
        raise ValueError('새로 사용할 Capture가 없습니다.')
    scroll.setWidget(content)
    layout.addWidget(scroll)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if dialog.exec():
        chosen = [key for key,role in selectors.items() if role.currentData() in ('train', 'validation')]
        validation = [key for key in chosen if selectors[key].currentData()=='validation']
        independent = [key for key,role in selectors.items() if role.currentData()=='independent']
        if len(validation)==len(chosen):
            raise ValueError('정합에 사용할 Capture를 하나 이상 선택하세요.')
        ReconstructionDialog(root,python,parent,refit=True,engine=engine,capture_ids=chosen,
                             validation_capture_ids=validation,independent_capture_ids=independent,initial_candidate=name).exec()


class ReconstructionDialog(QDialog):
    def __init__(self,project,python,parent=None,*,refit=False,source_scene=None,capture_ids=None,engine=None,initial_candidate=None,validation_capture_ids=None,independent_capture_ids=None):
        super().__init__(parent)
        self.project=Project(project);self.python=str(python);self.refit=refit
        self.source_identity=None
        self.initial_candidate=initial_candidate
        self.validation_capture_ids=list(validation_capture_ids or [])
        self.independent_capture_ids=list(independent_capture_ids or [])
        if sum(bool(x) for x in (initial_candidate,source_scene))>1:
            raise ValueError('Select a single alignment source')
        self.capture_ids=list(capture_ids or[])
        if source_scene:
            from scene_contract.package import load_scene
            from dataclasses import asdict
            path=Path(source_scene).resolve()
            if not path.is_relative_to(self.project.root):raise ValueError('Refit source belongs to another Project')
            self.source_identity=asdict(load_scene(path).identity)
        selection=self._refit_selection()if refit else None
        if Path(codex_cli.environment()['CODEX_HOME']).is_relative_to(self.project.root):raise ValueError('Codex 인증 폴더는 Project 밖에 있어야 합니다.')
        self.process=QProcess(self);self.auth_process=QProcess(self)
        self.query=None;self.account=None;self.pending_start=False;self.pending_close=False
        self.started_at=None;self.stage_seen=None;self.stage_since=None
        self.auth_guard=None;self.temporary=None;self.generation=0;self.report_started=False
        self.preferences=QSettings('Real2Sim','BuilderCodex')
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
        if refit:
            fitting=saved.get('fitting')
            name=self._saved_refit_candidate(selection, engine or (fitting.get('engine') if isinstance(fitting,dict) else None))
        identifier(name)
        if refit:
            self.candidate=QLabel(name)
        else:
            self.candidate=QComboBox()
            self.candidate.setAccessibleName('Scene 실행 기록')
            self.load_run_history(active,name)
        self.setWindowTitle('Agent Real2Sim · 정밀 정합' if refit else 'Agent Real2Sim · Scene 만들기');self.resize(800,830)
        from .ui_theme import apply_style
        apply_style(self)
        layout=QVBoxLayout(self);layout.setSpacing(14)
        title=QLabel(self.windowTitle());title.setObjectName('dashboardTitle');layout.addWidget(title)
        cli=QGroupBox('Codex CLI');form=QVBoxLayout(cli);layout.addWidget(cli)
        self.login_status=QLabel('로그인 상태 확인 중…');form.addWidget(self.login_status)
        self.version=QLabel();form.addWidget(self.version)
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
        scene=QGroupBox('Scene');scene_layout=QVBoxLayout(scene);layout.addWidget(scene)
        scene_layout.addWidget(QLabel(self.project.info['name']));scene_layout.addWidget(self.candidate)
        evidence = QLabel('선택한 Real/Sim Capture의 Side/Wrist와 측정 q로 정밀 정합합니다.' if refit else
                          '여러 각도의 휴대폰 사진과 메모로 모델을 만들고, 같은 배치의 Scene Prepare Capture 전체의 Side/Wrist와 측정 q로 배치를 맞춥니다.')
        evidence.setWordWrap(True)
        scene_layout.addWidget(evidence)
        progress=QGroupBox('Scene 제작 진행 상황');steps=QVBoxLayout(progress);layout.addWidget(progress)
        self.stage_labels={}
        titles=(('analysis','장면 분석'),('modeling','Library 선택 / 자산 제작'),
                ('camera','Scene / 공유 카메라 구성'),('fitting','Native 렌더 및 Agent 검토'),
                ('checkpoint','결과 저장'))
        for key,title in titles:
            label=QLabel('○ '+title);steps.addWidget(label);self.stage_labels[key]=(label,title)
        self.refit_engine=engine
        self.current=QLabel('저장된 작업 확인 중…');self.current.setWordWrap(True);steps.addWidget(self.current)
        self.elapsed=QLabel();steps.addWidget(self.elapsed);self.elapsed.hide()
        row=QHBoxLayout();layout.addLayout(row)
        self.start=QPushButton('재정합 시작 / 이어서 실행' if refit else '새로 생성')
        self.start.setObjectName('primaryAction')
        self.start.clicked.connect(lambda: self.run(fresh=not self.refit));row.addWidget(self.start)
        self.resume=None
        if not refit:
            self.start.setToolTip('현재 Scene 입력으로 새 Candidate를 생성합니다.')
            self.resume=QPushButton('이어서 실행');self.resume.clicked.connect(lambda: self.run())
            self.resume.setToolTip('표시된 Candidate의 저장된 Codex 대화와 작업을 이어서 실행합니다.')
            row.addWidget(self.resume)
        self.file_recovery=QPushButton('작업 파일로 복구')
        self.file_recovery.setToolTip('이전 대화는 보존하고, 저장된 작업 파일로 새 Codex 대화를 시작합니다.')
        self.file_recovery.clicked.connect(lambda: self.run(recover_from_files=True))
        self.file_recovery.hide()
        row.addWidget(self.file_recovery)
        self.stop=QPushButton('중단');self.stop.setObjectName('stopAction');self.stop.clicked.connect(self.request_stop);self.stop.setEnabled(False);row.addWidget(self.stop)
        self.evidence_button=QPushButton('제작 기록 / 결과 이미지 보기');self.evidence_button.clicked.connect(self.open_evidence);layout.addWidget(self.evidence_button)
        self.summary=QPlainTextEdit();self.summary.setReadOnly(True);self.summary.setMaximumHeight(150);layout.addWidget(self.summary)
        self.summary.hide()
        self.summary.textChanged.connect(lambda:self.summary.setVisible(bool(self.summary.toPlainText().strip())))
        self.process.readyReadStandardOutput.connect(self.discard_output);self.process.readyReadStandardError.connect(self.discard_output)
        self.process.finished.connect(self.finished);self.process.errorOccurred.connect(self.process_error)
        self.process.stateChanged.connect(lambda _:self.controls())
        self.auth_process.readyReadStandardOutput.connect(self.auth_output);self.auth_process.readyReadStandardError.connect(self.auth_output)
        self.auth_process.finished.connect(self.auth_finished);self.auth_process.errorOccurred.connect(self.auth_error)
        self.timer=QTimer(self);self.timer.setInterval(1000);self.timer.timeout.connect(self.update_progress);self.timer.start()

        if not refit:self.candidate.currentIndexChanged.connect(self.run_selected)
        self.clear_account();self.update_progress();self.controls();QTimer.singleShot(0,self.refresh_account)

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
        self.elapsed.hide()
        self.summary.clear()
        self.update_progress()
        self.controls()

    def _refit_selection(self):
        if self.initial_candidate:
            rows=[r for r in self.project.evidence['images'] if r.get('snapshot_id') in self.capture_ids and r.get('capture_manifest')]
            layouts={r['scene_state_id'] for r in rows}
            if not self.capture_ids or len(layouts)!=1 or {r['snapshot_id'] for r in rows}!=set(self.capture_ids):
                raise ValueError('한 배치에서 촬영한 Capture를 선택하세요.')
            from .automation import alignment_source_identity
            owner=Candidate(self.project,self.initial_candidate)
            return {'scene_state_id':layouts.pop(),'capture_ids':self.capture_ids,
                    'source_identity':alignment_source_identity(self.project,owner)}
        from .automation import select_refit_pairs
        selected=select_refit_pairs(self.project,capture_ids=self.capture_ids,source_identity=self.source_identity)
        if selected.get('code'):raise ValueError(selected['code']+': '+'; '.join(selected['needs']))
        return selected

    def _saved_refit_candidate(self, selection, engine):
        parent = self.project.root/'scratch/agent'
        matches=[]
        for folder,info in catalog_candidates(self.project):
            path=folder/'reconstruction-config.yaml'
            if path.is_symlink():continue
            try:
                source=info.get('source_revision') or {}
                config=catalog_mapping(path)
                if (info.get('status') == 'OPEN' and source.get('identity') == selection['source_identity']
                        and source.get('initial_candidate') == self.initial_candidate
                        and config.get('scene_state_id') == selection['scene_state_id']
                        and sorted(config.get('refit_capture_ids', [])) == sorted(selection['capture_ids'])
                        and sorted(config.get('validation_capture_ids', [])) == sorted(self.validation_capture_ids)
                        and sorted(config.get('independent_capture_ids', [])) == sorted(self.independent_capture_ids)
                        and config.get('fitting', {}).get('engine', 'mujoco') == ('isaac' if engine == 'isaaclab' else engine or 'mujoco')):
                    matches.append((path.stat().st_mtime_ns,folder.name))
            except CATALOG_ERRORS:
                continue
        if matches:
            return max(matches)[1]
        return numbered_path(parent, 'refit').name

    def configuration(self,candidate=None):
        result=saved_configuration(self.project,candidate or self.candidate_name)
        if self.refit:
            if self.refit_engine:result.setdefault('fitting',{})['engine']='isaac'if self.refit_engine=='isaaclab'else self.refit_engine
            selected=self._refit_selection()
            result['refit_source_identity']=selected['source_identity']
            result['refit_capture_ids']=selected['capture_ids']
            for key in ('initial_scene_candidate','validation_capture_ids','independent_capture_ids'):
                result.pop(key,None)
            if self.initial_candidate:result['initial_scene_candidate']=self.initial_candidate
            if self.validation_capture_ids:result['validation_capture_ids']=list(self.validation_capture_ids)
            if self.independent_capture_ids:result['independent_capture_ids']=list(self.independent_capture_ids)
            result['scene_state_id']=selected['scene_state_id']
        return result

    def busy(self):return self.process.state()!=QProcess.ProcessState.NotRunning

    def controls(self):
        auth=self.auth_process.state()!=QProcess.ProcessState.NotRunning
        query=self.query is not None
        locked=self.busy()or auth or self.pending_start
        self.start.setEnabled(not locked and not query)
        root=self.project.root/'scratch/agent'/self.candidate_name
        path=root/'reconstruction.json'
        report=catalog_mapping(path)
        if self.resume is not None:
            self.candidate.setEnabled(not locked)
            info=catalog_mapping(root/'candidate.json') if (root/'candidate_scene.yaml').is_file() else {}
            resumable=(report.get('pipeline') in ('codex-first/2','codex-workspace/1')) if report else self.library_draft(root,info)
            self.resume.setEnabled(not locked and not query and info.get('status')=='OPEN' and resumable)
        can_recover = (report.get('status') == 'FAILED' and (root/'workspace/codex-session.json').is_file()
                       and not (root/'workspace/validated.json').is_file()
                       and report.get('error_code') not in ('AUTHENTICATION_FAILED', 'NETWORK_FAILED', 'MODEL_UNAVAILABLE'))
        self.file_recovery.setVisible(can_recover)
        self.file_recovery.setEnabled(can_recover and not locked and not query)
        self.model.setEnabled(not locked);self.effort.setEnabled(not locked)
        self.login.setEnabled(not locked and not query);self.refresh.setEnabled(not auth and not query)
        self.stop.setEnabled(self.busy())

    def clear_account(self):
        self.account=None;self.login_status.setText('로그인 상태 · 조회 불가');self.render_usage([])

    def render_usage(self,rows):
        while self.usage_rows.count():
            widget=self.usage_rows.takeAt(0).widget()
            if widget:widget.hide();widget.deleteLater()
        if not rows:self.usage_rows.addWidget(QLabel('사용량 · 조회 불가'));return
        for row in rows:
            minutes=row['minutes'];period='5시간'if minutes==300 else'주간'if minutes==10080 else str(minutes)+'분'if minutes else'기간 미제공'
            scope=row.get('model')or'적용 모델 미확인'
            self.usage_rows.addWidget(QLabel(f"{row['name']} · {scope} · {period} 한도     {row['remaining']:g}% 남음"))
            bar=QProgressBar();bar.setRange(0,100);bar.setValue(round(row['remaining']));bar.setTextVisible(False);bar.setMaximumHeight(8)
            self.usage_rows.addWidget(bar)
            reset=row.get('resets_at')
            if isinstance(reset,(float,int)):
                remaining=max(0,int(reset-time.time()));days,remain=divmod(remaining,86400);hours,remain=divmod(remain,3600)
                text=f'초기화까지 {days}일 {hours}시간 {remain//60}분 · '+time.strftime('%m/%d %H:%M',time.localtime(reset))
            else:text='초기화 시각 · 조회 불가'
            self.usage_rows.addWidget(QLabel(text))

    def refresh_account(self):
        if self.query is not None or self.auth_process.state()!=QProcess.ProcessState.NotRunning:return
        generation=self.generation;self.query=AccountQuery(self)
        self.query.result.connect(lambda result:self.account_result(result,generation))
        self.query.finished.connect(self.query_finished);self.query.start();self.controls()

    def query_finished(self):
        self.query.deleteLater();self.query=None;self.controls()
        if self.pending_close and not self.busy():self.close()

    def account_result(self,result,generation):
        if generation!=self.generation:return
        if 'error'in result:
            self.clear_account()
            self.summary.setPlainText(result['error'])
            self.pending_start=False
            self.controls();return
        self.account=result['snapshot'];self.version.setText(self.account['version'])
        logged=self.account['logged_in'];identity=self.account.get('account')or{}
        self.login_status.setText(('로그인됨'if logged else'로그인 필요')+' · '+' · '.join(str(identity[k])for k in ('email','planType')if identity.get(k)))
        self.login.setText('계정 전환'if logged else'로그인')
        self.render_usage(self.account.get('usage',[]))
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
            if not logged:self.summary.setPlainText('Builder Codex 로그인 후 이어서 실행하세요.')
            else:
                try:self.launch()
                except Exception as error:self.summary.setPlainText(str(error))
        self.controls()

    def model_changed(self,*_):
        selected=self.effort.currentData()or self.preferences.value('effort','')
        self.effort.clear()
        row=next((m for m in (self.account or{}).get('models',[])if m['model']==self.model.currentText()),None)
        if row:
            for effort in row['supportedReasoningEfforts']:self.effort.addItem(effort['reasoningEffort'],effort['reasoningEffort'])
            index=self.effort.findData(selected or row.get('defaultReasoningEffort'))
            if index<0:index=self.effort.findData(row.get('defaultReasoningEffort'))
            if index>=0:self.effort.setCurrentIndex(index)
        else:self.effort.addItem('CLI 기본값 · 지원 여부 미확인',None)

    def authenticate(self):
        if self.busy()or self.pending_start or self.query is not None:return
        try:
            program=codex_cli.executable();codex_cli.capabilities(program)
            guard=codex_cli.auth_lock(exclusive=True);guard.__enter__();self.auth_guard=guard
            switch=bool(self.account and self.account['logged_in'])
            self.generation+=1;self.clear_account();self.model.clear();self.effort.clear()
            self.auth_action='logout'if switch else'login'
            self.auth_process.setProcessEnvironment(self.cli_environment())
            self.auth_process.start(program,[self.auth_action]);self.controls()
            self.summary.setPlainText('공식 Codex 인증 절차를 진행하세요. 인증 정보는 이 Project에 저장하지 않습니다.')
        except Exception as error:
            self.release_auth();self.summary.setPlainText(str(error))

    def cli_environment(self):
        env=QProcessEnvironment()
        for key,value in codex_cli.environment().items():env.insert(key,value)
        return env

    def auth_output(self):
        # Official browser/device instructions are transient UI text, never a file.
        data=bytes(self.auth_process.readAllStandardOutput())+bytes(self.auth_process.readAllStandardError())
        self.summary.appendPlainText(data.decode(errors='replace')[-4000:])

    def auth_finished(self,code,*_):
        if self.auth_action=='logout'and code==0 and not self.pending_close:
            self.auth_action='login';self.auth_process.start(codex_cli.executable(),['login']);return
        self.release_auth();self.controls();self.refresh_account()

    def release_auth(self):
        if self.auth_guard:self.auth_guard.__exit__(None,None,None);self.auth_guard=None

    def auth_error(self,*_):
        self.release_auth();self.clear_account();self.summary.setPlainText('Codex 인증 프로세스를 실행하지 못했습니다.');self.controls()

    def run(self,*,fresh=False,recover_from_files=False):
        if self.busy()or self.query is not None or self.pending_start:return
        if not self.refit and not fresh and not self.resume.isEnabled():return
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
        name=numbered_path(self.project.root/'scratch/agent','auto').name if self.fresh_run else self.candidate_name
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
        args=['refit-pairs'if self.refit else'reconstruct',str(self.project.root),'--candidate',self.candidate_name,'--config',str(path)]
        if self.refit:args+=['--scene-state',config.get('scene_state_id','')]
        if self.recover_from_files:
            args.append('--recover-from-files')
            self.recover_from_files=False
        self.preferences.setValue('model',self.model.currentText());self.preferences.setValue('effort',self.effort.currentData()or'')
        self.start_cli(args)

    def start_cli(self,args):
        env=QProcessEnvironment.systemEnvironment();root=Path(__file__).absolute().parents[1]
        repository=root.parent.parent
        paths=[str(root),str(repository/'scene_contract/src'),str(repository/'robot_learning_workbench/src')]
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
            stages=report.get('stages',{});stage=state.get('stage')if self.busy() and state.get('candidate') in (None,self.candidate_name) else None
            if self.busy() and self.started_at is not None:
                now=time.monotonic()
                if stage!=self.stage_seen:self.stage_seen=stage;self.stage_since=now
                total=int(now-self.started_at)
                text=f'이번 실행 {total//60:02d}:{total%60:02d}'
                if stage and self.stage_since is not None:
                    seconds=int(now-self.stage_since)
                    text+=f' · 현재 단계 {seconds//60:02d}:{seconds%60:02d}'
                self.elapsed.setText(text+' · 실행 중')
            if report.get('pipeline') not in (None,'codex-first/2','codex-workspace/1') and not self.busy():
                self.current.setText('이전 Reconstruction 기록 · 새 Candidate에서 Agent를 실행할 수 있습니다.')
                if not self.report_started:self.show_report(report)
                return
            autonomous=stage in ('AGENT_INPUTS','AGENT_WORKSPACE','WORKSPACE_VALIDATION') or report.get('pipeline')=='codex-workspace/1'
            mapping={'CODEX ANALYSIS':'analysis','SCENE_COMPOSITION':'camera','GEOMETRY':'modeling','CODEX_MODELING':'modeling','FITTING':'fitting','CODEX_REVIEW':'fitting','AGENT_EXPERIMENT':'fitting','CHECKPOINT':'checkpoint',
                     'AGENT_INPUTS':'analysis','AGENT_WORKSPACE':'analysis','WORKSPACE_VALIDATION':'fitting'}
            config=saved_configuration(self.project,self.candidate_name)
            complete={'analysis':bool(config.get('scene_analysis')),
                'modeling':stages.get('modeling',{}).get('status')=='ASSETS_READY','camera':stages.get('first_scene',{}).get('status')=='RENDERED',
                'fitting':report.get('status')=='VISUAL_DRAFT_REVIEWED','checkpoint':bool(report.get('selected_checkpoint'))}
            count=state.get('codex_calls',report.get('modeling_calls',0));review=state.get('review_calls',report.get('review_calls',0))
            assets=json.loads((root/'modeling/results.json').read_text())if(root/'modeling/results.json').is_file()else{}
            tasks=json.loads((root/'modeling/tasks.json').read_text())if(root/'modeling/tasks.json').is_file()else{}
            completed_names={name for key,record in assets.get('groups',{}).items()if record.get('fingerprint')==tasks.get('groups',{}).get(key,{}).get('fingerprint')for name in record.get('members',[])}
            total=len(config.get('objects',{}));completed=total if complete['modeling']else len(completed_names & set(config.get('objects',{})))
            for key,(label,title)in self.stage_labels.items():
                label.setVisible(not autonomous or key not in ('modeling','camera'))
                if autonomous:
                    title={'analysis':'Codex 코드 작성 · 렌더 실험','fitting':'Scene · Native 관측 검증','checkpoint':'검토 결과 저장'}.get(key,title)
                    if key == 'analysis':complete[key]=bool(report.get('saved_draft') or report.get('selected_checkpoint'))
                    elif key == 'fitting':complete[key]=bool(report.get('selected_checkpoint'))
                    elif key == 'checkpoint' and not self.refit:
                        title='Scene 초안 저장'
                        complete[key]=bool(report.get('saved_draft') or report.get('selected_checkpoint'))
                text=('● 'if mapping.get(stage)==key else'✓ 'if complete[key]else'○ ')+title
                if key=='modeling' and not autonomous:text+=f' ({completed}/{total})'
                if label.text()!=text:label.setText(text)
            labels={'CODEX ANALYSIS':'Codex 이미지·메모 분석 중','CODEX_MODELING':'Codex Blender 모델링 중','GEOMETRY':'USDA 자산 연결 중','SCENE_COMPOSITION':'최초 Scene / 추정 Camera 구성 중',
                'FITTING':'실제 다중 View 렌더 생성 중','CODEX_REVIEW':'Codex Before/After 검토 중','AGENT_EXPERIMENT':'Agent 실험 · '+str(state.get('task','')),'PHYSICS':'실제 물리 진단 중','VALIDATION':'결과 저장 중',
                'PARTIAL_DRAFT':'Scene 초안 저장 · 검토 사항 있음',
                'AGENT_INPUTS':'Scene 관측과 Library 버전 준비 중','AGENT_WORKSPACE':'Codex 작업 폴더에서 코드·도구 실행 중',
                'WORKSPACE_VALIDATION':'제출 Scene과 선택한 Native 관측 검증 중'}
            calls=f'Codex 시도 {count}회' if autonomous else f'완료 Codex {count}회 / 검토 {review}회'
            self.current.setText(f"현재 작업: {labels.get(stage,report.get('status','대기'))} · {calls}")
            if not self.refit and report:
                caption=self.run_caption(self.candidate_name,report)
                if caption!=self.candidate.currentText():
                    self.candidate.setItemText(self.candidate.currentIndex(),caption)
            if not self.busy() and report and not self.report_started:self.show_report(report)
        except CATALOG_ERRORS:
            self.current.setText('현재 작업 기록을 읽을 수 없습니다.')

    def open_evidence(self):
        path=self.project.root/'scratch/agent'/self.candidate_name/'evidence/index.html'
        if path.is_file()and not path.is_symlink()and path.resolve().is_relative_to(self.project.root.resolve()):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:self.summary.setPlainText('아직 생성된 제작 기록이 없습니다. 실행한 단계부터 실제 결과를 보존합니다.')

    def show_report(self,report):
        status=report.get('status','FAILED');code=report.get('error_code')
        names={'PARTIAL_DRAFT':'Scene 초안 저장 · 검토 사항 있음','INITIAL_SCENE_READY':'초기 Scene 저장 · Real/Sim 정합 전','INITIAL_SCENE_PARTIAL':'초기 Scene 부분 저장 · 미배치 또는 미완성 물체 확인','VISUAL_DRAFT_REVIEWED':'완료 · 시각 초안','NEEDS_MORE_DATA':'추가 자료 필요','STOPPED':'중단 · 이어서 실행 가능',
               'DRAFT_READY':'초안 Package 생성 · 센서/물리 정확도 별도 검증','REFINED_DRAFT':'수치 정합 초안 · 독립 정확도/물리/Task 미검증',
               'NEEDS_RUNTIME':'Runtime/인증 필요 · 완료 Stage 보존','NOT_SUPPORTED':'미지원 기능 · 완료 Stage 보존','NEEDS_REVIEW':'검토 필요 · 완료 Stage 보존',
               'FAILED':'실패 · 저장된 작업 보존','USAGE_LIMIT':'사용량 한도 도달 · 한도 충전 또는 계정 전환 후 이어서 실행',
               'AUTHENTICATION_FAILED':'인증 필요 · 로그인 후 이어서 실행','MODEL_UNAVAILABLE':'모델 접근 불가 · 모델을 다시 선택하세요.'}
        if status=='DRAFT_READY' and report.get('pipeline')=='codex-workspace/1' and not report.get('review_package'):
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
        comparison=report.get('stages',{}).get('native_comparison')
        if comparison:
            self.summary.appendPlainText(f"Native 비교 영상 {comparison['views']} / {comparison['requested']}개 · 제작 기록에서 확인")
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

    def closeEvent(self,event):
        if self.busy()or self.query is not None or self.auth_process.state()!=QProcess.ProcessState.NotRunning:
            self.pending_close=True;self.request_stop()
            if self.auth_process.state()!=QProcess.ProcessState.NotRunning:self.auth_process.terminate()
            event.ignore();return
        self.timer.stop()
        if self.temporary:self.temporary.cleanup()
        event.accept()
