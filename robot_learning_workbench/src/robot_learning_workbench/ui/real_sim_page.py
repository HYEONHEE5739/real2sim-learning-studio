"""Scene/engine selection, supervised Leader control and measured Follower→Sim views."""
from pathlib import Path
from os.path import samestat
from hashlib import sha256
import math
from html import escape
from ..robot.calibration import JOINTS
from PyQt6.QtGui import QPixmap,QDesktopServices
from PyQt6.QtCore import QTimer,QSize,QProcess,QUrl,Qt
from PyQt6.QtWidgets import (QApplication,QFileDialog,QComboBox,QDialog,QGridLayout,QHBoxLayout,QLabel,
                             QPlainTextEdit,QPushButton,QVBoxLayout,QWidget)
from .view import ppm_image
from .jobs import BackendJob
from .session_client import SessionClient
from .view import LiveCameraView,LiveSessionLayout,LiveCameraArea,ToggleSwitch
from .theme import action_icon


def review_recording(parent, review):
    """Approve a single preview sheet, explicitly choose local fitting, or cancel."""
    sheet = Path(review['sheet'])
    original = sheet.lstat()
    raw = sheet.read_bytes()
    image = QPixmap()
    if sha256(raw).hexdigest() != review['sheet_sha256'] or not image.loadFromData(raw):
        raise ValueError('비교 이미지를 확인할 수 없습니다. 정밀 정합을 다시 시작하세요.')
    dialog = QDialog(parent)
    dialog.setWindowTitle('정밀 정합 · 비교 이미지 검토')
    layout = QVBoxLayout(dialog)
    preview = QLabel()
    preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
    size = dialog.screen().availableGeometry()
    preview.setPixmap(image.scaled(min(900,int(size.width()*.75)), min(530,int(size.height()*.5)),
                                   Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
    layout.addWidget(preview)
    settings = QHBoxLayout()
    layout.addLayout(settings)
    inspect = QPushButton('원본 크기로 열기')
    inspect.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(sheet))))
    settings.addWidget(inspect)
    settings.addWidget(QLabel('Codex CLI 모델'))
    models = QComboBox()
    models.addItems(review['models'])
    models.setEditable(not models.count())
    settings.addWidget(models,1)
    note = QLabel((review.get('reason') or '') +
                  ' 전송을 선택하면 위 Side 비교 이미지 한 장만 모델에 보냅니다. 검증 자세와 Wrist 영상은 제외합니다.')
    note.setWordWrap(True)
    layout.addWidget(note)
    actions = QHBoxLayout()
    layout.addLayout(actions)
    send = QPushButton('비교 이미지 1장 전송 후 정밀 정합')
    send.setEnabled(bool(models.count()))
    models.currentTextChanged.connect(lambda name: send.setEnabled(bool(name.strip())))
    send.clicked.connect(dialog.accept)
    local = QPushButton('로컬 정합만 진행')
    local.clicked.connect(lambda: dialog.done(2))
    cancel = QPushButton('취소')
    cancel.clicked.connect(dialog.reject)
    for button in (send, local, cancel):
        button.setAutoDefault(False)
        actions.addWidget(button)
    cancel.setDefault(True)
    try:
        choice = dialog.exec()
        if choice == 2:
            return {'model': None}
        if choice == QDialog.DialogCode.Accepted and models.currentText().strip():
            return {'model': models.currentText().strip()}
        # A concurrent review may already own a new preview with identical pixels.
        if (sheet == Path(parent.recording_folder)/'preview.png' and not sheet.is_symlink()
                and sheet.is_file() and samestat(sheet.lstat(), original) and sheet.read_bytes() == raw):
            sheet.unlink()
        return None
    finally:
        dialog.deleteLater()


class RealSimPage(QWidget):
    def __init__(self,python,modules,workspace,parent=None):
        super().__init__(parent);self.workspace=Path(workspace);self.template=None;self.project=None;self.last_progress={};self.selection_key=None
        self.selected_correction = {}
        self.pending_setup_stamp = None
        self.catalog_loaded = False
        self.client=SessionClient(python,modules,self);self.client.progress.connect(self.update_progress);self.client.preview.connect(self.show_preview);self.client.error.connect(self.show_error);self.client.received.connect(self.event_received);self.client.terminal.connect(self.ended)
        self.job=BackendJob(python,self);self.job.finished.connect(self.loaded);self.job.process.stateChanged.connect(lambda _:self.buttons())
        self.session_layout=LiveSessionLayout(self);box=self.session_layout.content_layout;title=QLabel('2. Real / Sim');title.setObjectName('dashboardTitle');self.session_layout.header.insertWidget(0,title)
        selection=QHBoxLayout();box.addLayout(selection);selection.addWidget(QLabel('Scene'));self.scene_combo=QComboBox();selection.addWidget(self.scene_combo,1)
        selection.addWidget(QLabel('Simulation'));self.engine=QComboBox();self.engine.addItem('MuJoCo','mujoco');self.engine.addItem('Isaac Lab','isaaclab');selection.addWidget(self.engine)
        self.view_mode=QComboBox();self.view_mode.addItems(['Side 크게','Wrist 크게','4분할']);selection.addWidget(self.view_mode)
        choices = QHBoxLayout()
        box.addLayout(choices)
        self.calibration = QComboBox()
        self.p2_selection = QComboBox()
        self.input_mode = QComboBox()
        self.input_mode.addItem('Teleop', False)
        self.input_mode.addItem('Follower 관측 전용', True)
        for label,combo in [('하드웨어 캘리브레이션',self.calibration),('Real/Sim 보정 캘리브레이션',self.p2_selection),('연결',self.input_mode)]:
            choices.addWidget(QLabel(label))
            choices.addWidget(combo,1)
            combo.currentIndexChanged.connect(self.load_selected)
        self.populate_calibrations([])
        self.scene_combo.currentIndexChanged.connect(self.load_selected);self.engine.currentIndexChanged.connect(self.load_selected)
        self.state=QLabel('DISCONNECTED');self.state.setObjectName('mutedLabel');selection.addWidget(self.state);self.camera_area=LiveCameraArea();self.preview_grid=grid=QGridLayout(self.camera_area);grid.setContentsMargins(0,0,0,0);grid.setSpacing(4);box.addWidget(self.camera_area,8);self.session_layout.set_camera(self.camera_area);self.previews={}
        for i,name in enumerate(('side','sim_side','wrist','sim_wrist')):
            title=('SIM 'if name.startswith('sim_')else'REAL ')+name.removeprefix('sim_').upper()
            view=LiveCameraView('영상 없음',title=title)
            view.setMinimumHeight(100)
            self.previews[name]=view
            grid.addWidget(view,i//2,i%2)
        self.view_mode.currentIndexChanged.connect(self.layout_previews);self.view_mode.setCurrentIndex(2)
        self.measured=QLabel('Follower 측정값 (rad) · —');box.addWidget(self.measured)
        self.simulated=QLabel('Sim 관절값 (rad) · —');self.simulated.setWordWrap(True);box.addWidget(self.simulated)
        correction_row = QHBoxLayout()
        self.correction_toggle = ToggleSwitch('Sim 관절 보정')
        self.correction_toggle.setObjectName('jointCorrectionSwitch')
        self.correction_status = QLabel()
        self.correction_status.setWordWrap(True)
        correction_row.addWidget(self.correction_toggle)
        correction_row.addWidget(self.correction_status, 1)
        box.addLayout(correction_row)
        self.correction_toggle.toggled.connect(
            lambda enabled: self.send('sim_joint_correction', {'enabled':enabled}))
        self.recording_folder = ''
        self.record_pending = None
        self.refining = False
        self.published_scene = None
        self.connect_button = QPushButton('Real/Sim 연결 · Teleop')
        self.record = QPushButton('녹화 시작')
        self.stop_button = QPushButton('Teleop 중단 · 연결 해제')
        self.connect_button.setObjectName('primaryAction')
        self.stop_button.setObjectName('stopAction')
        for button, icon in ((self.connect_button,'connect'), (self.record,'record'), (self.stop_button,'stop')):
            button.setIcon(action_icon(icon))
            button.setIconSize(QSize(21,21))
            button.setMinimumHeight(42)
            self.session_layout.actions.addWidget(button,1)
        self.connect_button.clicked.connect(self.connect_session)
        self.record.clicked.connect(self.record_click)
        self.stop_button.clicked.connect(self.cancel_run)
        self.record_info = QLabel()
        self.record_info.setWordWrap(True)
        self.discard = QPushButton('녹화 취소')
        self.discard.clicked.connect(lambda: self.record_command('p2_cancel'))
        self.choose_folder = QPushButton('녹화 폴더 선택')
        self.choose_folder.clicked.connect(self.select_recording)
        self.copy_folder = QPushButton('경로 복사')
        self.copy_folder.clicked.connect(lambda:QApplication.clipboard().setText(self.recording_folder))
        self.open_folder = QPushButton('폴더 열기')
        self.open_folder.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(self.recording_folder)))
        self.refit_button = QPushButton('정밀 정합 · 새 Scene 만들기')
        self.refit_button.clicked.connect(self.refine_scene)
        recording = QHBoxLayout()
        for widget in (self.record_info,self.discard,self.choose_folder,self.copy_folder,self.open_folder,self.refit_button):
            recording.addWidget(widget,int(widget is self.record_info))
        box.addLayout(recording)
        self.capture_hint = QLabel('Scene과 엔진을 선택하세요.')
        self.capture_hint.setWordWrap(True)
        box.addWidget(self.capture_hint)
        self.operation_message=QLabel();self.operation_message.setWordWrap(True);box.addWidget(self.operation_message);self.operation_message.hide()
        self.operation_message.linkActivated.connect(
            lambda _: QDesktopServices.openUrl(QUrl.fromLocalFile(self.report_path)) if self.report_path else None)
        self.report_path = ''
        self.log=QPlainTextEdit();self.log.hide();box.addWidget(self.log);self.buttons()
        self.catalog_signature=None;self.setup_stamp=None;self.pending_setup_stamp=None;self.catalog_timer=QTimer(self);self.catalog_timer.setInterval(1500);self.catalog_timer.timeout.connect(self.refresh_scenes)
        self.client.log.connect(self.log.appendPlainText)
        self.job.log.connect(self.log.appendPlainText)
    def populate_calibrations(self, options):
        for box,default in ((self.calibration,'프로젝트 기본값'),(self.p2_selection,'Scene 보정 자동 선택')):
            previous = box.currentData()
            box.blockSignals(True)
            box.clear()
            box.addItem(default,None)
            if box is self.p2_selection:
                box.addItem('끄기 · 오차 보정 전 수집',False)
            else:
                for option in options:
                    box.addItem(option['label'],option['path'])
            if previous is not None:
                index = box.findData(previous)
                if index < 0:
                    box.addItem('이전 선택 누락 · 다시 선택하세요',previous)
                    index = box.count()-1
                box.setCurrentIndex(index)
            box.blockSignals(False)

    def selection(self,row):
        return row['scene'],self.engine.currentData(),self.calibration.currentData(),self.p2_selection.currentData(),self.input_mode.currentData()

    def record_click(self):
        recording = self.last_progress.get('p2', {}).get('status') == 'recording'
        self.record_command('p2_stop' if recording else 'p2_start')

    def record_command(self, kind):
        if self.record_pending:
            return
        try:
            self.operation_message.hide()
            self.record_pending = self.client.send(kind,{})
            self.buttons()
        except Exception as error:
            self.show_error(str(error))

    def recording_buttons(self, active, available, idle):
        progress = self.last_progress.get('p2',{})
        status = progress.get('status')
        recording = status == 'recording'
        busy = recording or status == 'saving'
        if blocked := self.selected_correction.get('recording_blocked'):
            reason = blocked
        elif available:
            reason = '보정 전 영상을 녹화하려면 오차 보정을 끄고 다시 연결하세요.'
        elif not self.selected_correction.get('calibration_set'):
            reason = 'Follower 하드웨어 캘리브레이션을 선택하세요.'
        elif not active or self.last_progress.get('session_state') != 'TELEOP_ACTIVE':
            reason = 'Teleop 추종 중에 Side·Wrist를 함께 녹화할 수 있습니다.'
        else:
            reason = ''
        self.record.setText('녹화 종료 · 저장' if recording else '저장 중…' if busy else '녹화 시작')
        self.record.setEnabled(not self.record_pending and active and (recording or (not busy and not reason)))
        self.record.setToolTip('녹화를 종료해도 Teleop은 유지됩니다.' if busy else reason)
        self.discard.setVisible(recording)
        self.discard.setEnabled(active and not self.record_pending)
        self.choose_folder.setEnabled(idle)
        for button in (self.copy_folder,self.open_folder):
            button.setVisible(bool(self.recording_folder) and not busy)
            button.setToolTip(self.recording_folder)
        source = self.scene_combo.currentData()
        self.refit_button.setEnabled(bool(idle and source and self.recording_folder))
        self.refit_button.setToolTip('기준 Scene과 녹화 폴더를 선택하세요.' if idle else '연결 해제 후 정합할 수 있습니다.')
        if self.refining:
            reason = ('비교 이미지 준비 중…' if self.refining == 'session_refine_preview'
                      else '녹화 영상을 정합하고 별도 자세로 검증 중…')
        elif status:
            label = {'recording':f"녹화 중 · {progress['seconds']:.1f}초",'saving':'저장 확인 중',
                     'completed':'저장 완료','cancelled':'녹화 취소','incomplete':'저장 미완료'}.get(status,status)
            detail = progress.get('analysis_hint') if status == 'completed' else progress.get('error')
            reason = f"{label} · {progress['count']}쌍 · 누락 {progress['dropped']}"
            if detail:
                reason += ' · ' + detail
        elif self.recording_folder:
            reason = '선택한 녹화 · ' + Path(self.recording_folder).name
        self.record_info.setToolTip(self.recording_folder or reason)
        self.record_info.setText(reason or '여러 관절 자세를 보여 주세요. 원하는 시점에 녹화를 종료하세요.')

    def select_recording(self):
        folder = QFileDialog.getExistingDirectory(self,'정밀 정합용 녹화 폴더',str(self.workspace/'recordings'))
        if folder:
            self.recording_folder = folder
            self.operation_message.hide()
            self.buttons()

    def refine_scene(self):
        if self.refit_button.isEnabled():
            self.refine_job('session_refine_preview')

    def refine_job(self, operation, **options):
        row = self.scene_combo.currentData()
        if self.active() or not row or not self.recording_folder:
            self.refining = False
            self.buttons()
            return
        self.operation_message.hide()
        self.refining = operation
        self.buttons()
        try:
            self.job.start(operation, project=row['project'], scene=row['scene'],
                           recording=self.recording_folder, **options)
        except (RuntimeError, ValueError, OSError) as error:
            self.refining = False
            self.buttons()
            self.show_error(str(error))

    def refined(self, response):
        if self.refining == 'session_refine_preview' and response.get('ok') and response['result'].get('sheet'):
            review = response['result']
            try:
                options = review_recording(self, review)
                if options is not None and not getattr(self.window(),'closing',False):
                    self.refine_job('session_refine_scene', **options, sheet_sha256=review['sheet_sha256'])
                    return
            except (ValueError, RuntimeError, OSError, KeyError, TypeError) as error:
                self.show_error(str(error))
            self.refining = False
            self.buttons()
            return
        self.refining = False
        self.buttons()
        if not response.get('ok'):
            self.show_error(response.get('error',{}).get('message','녹화 정합 실패'))
            return
        result = response['result']
        target = result.get('scene')
        if result.get('status') == 'PUBLISHED' and target:
            self.published_scene = str(target)
            self.refresh_scenes(force=True)
            message = '정밀 정합 완료 · 새 Scene ' + Path(target).parent.name
        else:
            message = '초기 Scene 유지 · ' + (result.get('reason') or result.get('status') or '정합 결과를 확인하세요.')
        self.report_path = result.get('report') or ''
        message = escape(message)
        if self.report_path:
            message += ' · <a href="result">정합 전후 비교 보기</a>'
        self.operation_message.setText(message)
        self.operation_message.show()

    def layout_previews(self,index):
        names=('side','sim_side')if index==0 else('wrist','sim_wrist')if index==1 else tuple(self.previews)
        for panel in self.previews.values():
            self.preview_grid.removeWidget(panel);panel.hide()
        for i,name in enumerate(names):
            self.preview_grid.addWidget(self.previews[name],i//2,i%2);self.previews[name].show()
    def active(self):return self.client.active()
    def stop_timers(self):self.client.timer.stop();self.catalog_timer.stop()
    def refresh_scenes(self,force=False):
        if getattr(self.window(),'closing',False):return
        if self.refining or self.active()or self.job.process.state()!=QProcess.ProcessState.NotRunning:return
        paths=set((self.workspace/'scenes').glob('*/project.yaml'))
        for index in range(self.scene_combo.count()):
            row=self.scene_combo.itemData(index)
            if not row:continue
            entry=Path(row['scene']);project=Path(row['project'])
            paths.update((entry,entry.parent/'manifest.json',project/'configuration',project/'exports'))
            paths.update(project/file for file in row.get('engine_config',{}).values())
        signature=self.file_stamps(paths)
        signature += self.correction_stamp()
        if not force and signature==self.catalog_signature:return
        self.catalog_signature=signature
        if signature or self.scene_combo.count():self.job.start('session_execution_scenes',workspace=str(self.workspace))

    @staticmethod
    def file_stamps(paths):
        rows=[]
        for path in sorted(paths):
            try:
                info=path.stat()
            except OSError:
                rows.append((str(path),None))
            else:
                rows.append((str(path),info.st_ino,info.st_mtime_ns,info.st_ctime_ns,info.st_size))
        return tuple(rows)
    def showEvent(self,event):
        super().showEvent(event)
        if hasattr(self,'catalog_timer') and not getattr(self.window(),'closing',False):
            self.catalog_timer.start();self.refresh_scenes()
    def buttons(self):
        idle=not self.refining and not self.active() and self.job.process.state()==QProcess.ProcessState.NotRunning
        self.calibration.setEnabled(idle);self.p2_selection.setEnabled(idle);self.input_mode.setEnabled(idle)
        self.scene_combo.setEnabled(idle);self.engine.setEnabled(idle)
        self.client.teleop_button(self.connect_button, self.last_progress, self.client.running,
                                  idle and self.template is not None, 'Real/Sim 연결 · Teleop')
        self.stop_button.setEnabled(self.active())
        active = self.client.running and not self.client.cancel_requested
        status = self.last_progress.get('joint_correction', self.selected_correction if self.template else {})
        toggle = self.correction_toggle
        available = status.get('available', False)
        self.recording_buttons(active,available,idle)
        toggle.setEnabled(active and available and self.last_progress.get('session_state') in ('OBSERVING','TELEOP_ACTIVE'))
        toggle.blockSignals(True)
        toggle.setChecked(bool(status.get('enabled',False)))
        toggle.blockSignals(False)
        if available:
            label = status['name']
            suffix = (' · 적용 중' if status.get('enabled') else ' · 꺼짐') if active else ' · 연결 시 적용'
            message = label + suffix
        else:
            message = status.get('reason') or 'Real/Sim 보정 미적용'
        if self.template and (ref := self.selected_correction.get('calibration_set')):
            from .pipeline_scripts import calibration_note
            message = calibration_note(ref, 'paired_session', {}, {}) + ' · ' + message
        self.correction_status.setText(message)

    def correction_stamp(self):
        from ..robot.effective_profile import FILENAME
        return self.file_stamps(path for name in (FILENAME,'capture.yaml') for path in (self.workspace/'devices').glob('*/'+name)
                                if not path.parent.name.startswith(('.', '_')))
    def load_selected(self):
        if self.active():return
        row=self.scene_combo.currentData()
        if not row:
            self.template=None;self.project=None;self.last_progress={};self.pending_setup_stamp=None
            self.selection_key=None;self.selected_correction={}
            for preview in self.previews.values():
                preview.clear()
                preview.setText('영상 없음')
            self.measured.setText('Follower 측정값 (rad) · —')
            self.measured.setToolTip('')
            self.simulated.setText('Sim 관절값 (rad) · —')
            self.recording_folder = '';self.buttons();return
        if row:
            allowed=row.get('engines',[])
            self.engine.blockSignals(True)
            for i in range(self.engine.count()):self.engine.model().item(i).setEnabled(('isaac'if self.engine.itemData(i)=='isaaclab'else self.engine.itemData(i))in allowed)
            if ('isaac'if self.engine.currentData()=='isaaclab'else self.engine.currentData())not in allowed:
                self.template=None;self.project=None;self.engine.blockSignals(False);self.buttons()
                self.capture_hint.setText(row.get('reason')or'선택 엔진의 Native Pose를 사용할 수 없습니다. 준비된 엔진을 직접 선택하세요.');return
            self.engine.blockSignals(False)
            if self.engine.currentIndex()<0:
                self.template=None;self.project=None;self.buttons();self.capture_hint.setText(row.get('reason')or'등록된 엔진 설정이 없습니다.');return
            selection=self.selection(row)
            watched=[Path(row['project'])/'project.yaml',Path(row['scene']),Path(row['scene']).parent/'manifest.json']
            watched.extend(Path(row['project'])/p for p in row.get('engine_config',{}).values())
            stamp=(selection,self.file_stamps(watched),self.correction_stamp())
            if self.template is not None and stamp==self.setup_stamp:self.buttons();return
            self.template=None;self.project=None;self.last_progress={}
            self.selected_correction = {}
            if self.selection_key and selection[0] != self.selection_key[0]:
                self.recording_folder = ''
            self.selection_key=selection
            self.buttons()
            if self.job.process.state()!=QProcess.ProcessState.NotRunning:
                return
            self.pending_setup_stamp=stamp
            self.job.start('session_real_setup',workspace=str(self.workspace),project=row['project'],scene=row['scene'],engine=self.engine.currentData(),
                           calibration_configuration=selection[2],observe_only=selection[4],enabled=selection[3] is not False)
    def loaded(self,response):
        if getattr(self.window(),'closing',False):return
        if self.refining:
            self.refined(response)
            return
        if not response.get('ok'):
            self.published_scene = None
            if self.pending_setup_stamp and self.selection_key != self.pending_setup_stamp[0]:
                self.load_selected()
                return
            self.show_error(response.get('error',{}).get('message','Scene 설정 오류'));self.buttons();return
        result=response['result']
        if 'scenes'in result:
            self.populate_calibrations(result.get('calibration_options',[]))
            previous = self.scene_combo.currentData()
            rows = [row for row in result['scenes'] if Path(row['scene']).is_file()]
            self.scene_combo.blockSignals(True);self.scene_combo.clear()
            for row in rows:
                self.scene_combo.addItem(row['name']+' · '+row['revision']+' · '+row['project_id']+' / '+', '.join(row['engines']),row)
            index = -1
            if self.published_scene:
                index = next((i for i, row in enumerate(rows) if row['scene'] == self.published_scene), -1)
                self.published_scene = None
                if index >= 0:
                    self.p2_selection.blockSignals(True)
                    self.p2_selection.setCurrentIndex(0)
                    self.p2_selection.blockSignals(False)
            elif previous:
                keys = ('scene', 'revision', 'project_id', 'scene_id')
                index = next((i for i, row in enumerate(rows)
                              if all(row.get(key) == previous.get(key) for key in keys)), -1)
            elif rows and not self.catalog_loaded:
                first = rows[0]
                latest = first.get('last_registered', first['revision'])
                index = next((i for i, row in enumerate(rows)
                              if row['project_id'] == first['project_id'] and row['project'] == first['project']
                              and row['revision'] == latest), -1)
            self.scene_combo.setCurrentIndex(index)
            self.catalog_loaded = True
            self.scene_combo.blockSignals(False)
            self.load_selected()
            if not self.scene_combo.currentData():
                self.capture_hint.setText('Scene이 삭제 또는 교체되었습니다. 버전을 직접 선택하세요.' if self.scene_combo.count()
                                          else '등록된 실행 Scene이 없습니다. Builder에서 Scene Package를 준비하세요.')
        else:
            pending=self.pending_setup_stamp
            row=self.scene_combo.currentData()
            if not pending or not row or self.selection(row) != pending[0]:
                self.load_selected()
                return
            if not Path(row['scene']).is_file() or not (Path(row['project'])/'project.yaml').is_file():
                self.scene_combo.setCurrentIndex(-1)
                return
            if self.correction_stamp()!=pending[2] or any(self.file_stamps([Path(item[0])])[0] != item for item in pending[1]):
                self.load_selected()
                return
            self.setup_stamp=pending
            self.template=result['recipe'];self.project={'project':result['project'],'name':result['name']}
            self.selected_correction = result.get('joint_correction', {})
            self.capture_hint.setText('연결할 준비가 되었습니다.');self.capture_hint.show();self.buttons()
    def connect_session(self):
        try:
            if self.client.running:
                self.client.teleop_click(self.connect_button, self.last_progress)
                return
            if self.active():return
            if any(p is not self and p.active()for p in getattr(self.window(),'sessions',{}).values())or any(p.active()for p in getattr(self.window(),'workflows',{}).values()):raise ValueError('다른 장치/Simulation Session을 먼저 중단하세요.')
            row = self.scene_combo.currentData()
            if self.template is None or not row or not Path(row['scene']).is_file():
                self.scene_combo.setCurrentIndex(-1)
                raise ValueError('실행 Scene을 다시 선택하세요.')
            path = self.client.session_recipe(self.workspace / 'real_sim', 'real_sim', self.template)
            self.last_progress={};self.operation_message.hide();self.client.connect_session(path)
            self.state.setText('CONNECTING · Scene/Follower/Camera 준비 중');self.buttons()
        except Exception as error:self.show_error(str(error))
    def send(self,kind,payload=None):
        try:
            self.operation_message.hide();self.client.send(kind,payload)
        except Exception as error:self.show_error(str(error))
    def cancel_run(self):
        self.client.cancel();self.buttons()
        self.capture_hint.setText('중단 요청 전송 · 정지 확인과 연결 해제 대기 중')
    def update_progress(self,progress):
        if progress.get('p2'):
            recording = progress['p2']
            if recording['status'] == 'completed':
                self.recording_folder = recording.get('folder','')
            elif recording['status'] == 'recording':
                self.recording_folder = ''
        self.last_progress.update(progress)
        p = self.last_progress
        state = p.get('session_state','CONNECTING')
        self.state.setText(('MEMORY · 합성 시험 / ' if p.get('device_source')=='memory' else '')+state)
        self.buttons()
        phases={'scene_check':'Scene 검사','devices':'장치 연결','cameras':'카메라 준비','sim_initialization':'Sim 초기화','first_frame':'첫 영상 대기'}
        if self.client.cancel_requested:
            hint = '중단 요청 전송 · 정지 확인과 연결 해제 대기 중'
        elif state == 'CONNECTING':
            hint = p.get('capture_reason') or phases.get(p.get('connection_phase'),'연결 중…')
        elif state == 'ALIGNING':
            hint = '저속 이동 중 · 추종을 시작한 뒤 녹화할 수 있습니다.'
        elif (p.get('teleop_offer') or {}).get('action') in ('blocked','move'):
            from .view import capture_progress_text
            hint = capture_progress_text(p)
        elif state == 'TELEOP_ACTIVE':
            hint = '녹화 종료 후에도 Teleop은 계속됩니다. 저장 완료 후 연결을 해제하고 정밀 정합하세요.'
        else:
            hint = p.get('reason') or p.get('teleoperation_reason') or '관측 중 · Teleop을 시작하세요.'
        self.capture_hint.show()
        self.capture_hint.setText(hint)
        self.capture_hint.setToolTip(hint)
        if p.get('q_measured'):
            self.measured.setText('Follower 측정값 (rad) · '+', '.join(f'{q:.4f}' for q in p['q_measured']))
            self.measured.setToolTip('\n'.join(
                f"{name} · {math.degrees(q):.2f}° · RAW {p.get('raw', {}).get(name, '—')}"
                for name, q in zip(JOINTS, p['q_measured'])))
        if p.get('simulation'):
            simulation=p['simulation'];delta=max(abs(q)for q in simulation['sim_joint_delta_rad'])
            application = simulation.get('state_application')
            if application in ('native_measured_joint_state', 'native_effective_kinematic_state'):
                mode = 'Native Pose · 물체 배치 고정 · Sim 관절값 (rad) · '
            elif application == 'native_physics_joint_target':
                mode = 'Native Physics · 실제 관절값 (rad) · '
            else:
                mode = 'Sim 관절값 (rad) · '
            self.simulated.setText(mode+', '.join(f'{q:.4f}'for q in simulation['applied_sim_joint_rad'])+f' · 최대 추종 차이 {delta:.4f}rad')
        for n,timing in p.get('camera_timing',{}).items():
            if timing:
                skew=timing.get('joint_skew_ms')
                suffix=f' · Δt {skew:.0f}ms' if skew is not None else ' · camera receipt'
                self.previews[n].set_camera_status(('MEMORY 'if p.get('device_source')=='memory'else'REAL ')+n.upper()+f" · {timing.get('received_fps',0)or 0:.1f}FPS · age {timing['age_ms']:.0f}ms"+suffix)
        if p.get('render_timing'):
            for n in('sim_side','sim_wrist'):self.previews[n].set_camera_status('SIM '+n[4:].upper()+f" · render {p['render_timing']['render_ms']:.0f}ms · age {p['render_timing']['age_ms']:.0f}ms")
        if progress.get('error'):self.show_error(progress['error'])
    def event_received(self,event):
        payload = event['payload']
        if event['kind'] == 'command_ack' and self.record_pending and payload.get('command_id') == self.record_pending:
            self.record_pending = None
            self.buttons()
        if event['kind']=='error' or event['kind']=='command_ack' and payload.get('status')=='rejected':
            self.show_error(payload.get('reason') or payload.get('message') or str(payload))
    def show_preview(self,name,raw):
        if name in self.previews:
            image=ppm_image(raw)
            if not image.isNull():self.previews[name].setPixmap(QPixmap.fromImage(image))
    def show_error(self,message):self.client.pending_start=None;self.log.appendPlainText(message);self.operation_message.setText(escape(message));self.operation_message.show()
    def ended(self,status):
        self.record_pending = None
        self.last_progress={};self.state.setText('DISCONNECTED · '+status);self.capture_hint.hide();self.buttons()
        self.simulated.setText('Sim 관절값 (rad) · —')
        for name,view in self.previews.items():view.clear();view.setText('연결 종료');view.set_camera_status(('SIM 'if name.startswith('sim_')else'REAL ')+name.removeprefix('sim_').upper()+' · 연결 종료')
    def hideEvent(self,event):
        self.catalog_timer.stop()
        if self.client.running:self.send('teleop_stop')
        super().hideEvent(event)
