"""Scene/engine selection, supervised Leader control and measured Follower→Sim views."""
from pathlib import Path
import math
from ..robot.calibration import JOINTS
from PyQt6.QtGui import QPixmap,QDesktopServices
from PyQt6.QtCore import QTimer,QSize,QProcess,QUrl
from PyQt6.QtWidgets import (QAbstractItemView,QApplication,QCheckBox,QComboBox,QGridLayout,QHBoxLayout,QLabel,
                             QPlainTextEdit,QPushButton,QTableWidgetItem,QVBoxLayout,QWidget)
from .view import ppm_image
from .jobs import BackendJob
from .paths import save_session_recipe
from .session_client import SessionClient
from .snapshot_table import SnapshotTable
from .view import LiveCameraView,LiveSessionLayout,LiveCameraArea,ToggleSwitch
from .theme import action_icon


class RealSimPage(QWidget):
    def __init__(self,python,modules,workspace,parent=None):
        super().__init__(parent);self.workspace=Path(workspace);self.template=None;self.project=None;self.last_progress={};self.selection_key=None;self.recipe_path=None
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
        for label,combo in [('장치 · 관절 보정',self.calibration),('오차 보정',self.p2_selection)]:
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
        actions=self.session_layout.actions;self.connect_button=QPushButton('Real/Sim 연결 · Teleop');self.capture_button=QPushButton('Capture');self.stop_button=QPushButton('중단')
        self.connect_button.setObjectName('primaryAction');self.stop_button.setObjectName('stopAction')
        for b in(self.connect_button,self.capture_button,self.stop_button):actions.addWidget(b,1)
        for b,icon in[(self.connect_button,'connect'),(self.capture_button,'capture'),(self.stop_button,'stop')]:b.setIcon(action_icon(icon));b.setIconSize(QSize(21,21));b.setMinimumHeight(42)
        self.connect_button.clicked.connect(self.connect_session);self.capture_button.clicked.connect(lambda:self.send('session_snapshot'));self.stop_button.clicked.connect(self.cancel_run)
        self.recording_folder = ''
        self.record = QPushButton('오차 보정용 20초 녹화')
        self.wrist = QCheckBox('Wrist 포함')
        self.record_info = QLabel()
        self.record_info.setWordWrap(True)
        self.copy_folder = QPushButton('경로 복사')
        self.open_folder = QPushButton('폴더 열기')
        recording = QHBoxLayout()
        for widget in (self.record,self.wrist,self.record_info,self.copy_folder,self.open_folder):
            recording.addWidget(widget,int(widget is self.record_info))
        box.addLayout(recording)
        self.record.clicked.connect(self.record_click)
        self.copy_folder.clicked.connect(lambda:QApplication.clipboard().setText(self.recording_folder))
        self.open_folder.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(self.recording_folder)))
        self.capture_hint=QLabel('Scene과 엔진을 선택하세요.');self.capture_hint.setWordWrap(True);box.addWidget(self.capture_hint)
        self.operation_message=QLabel();self.operation_message.setWordWrap(True);box.addWidget(self.operation_message);self.operation_message.hide()
        self.history_toggle=QPushButton('촬영 · 정밀 정합 (0)')
        self.history_toggle.setObjectName('ghostAction')
        self.history_panel=QWidget();details=QVBoxLayout(self.history_panel);details.setContentsMargins(0,0,0,0)
        details.addWidget(QLabel('이번 실행의 Paired Capture · Real Side / Sim Side / Real Wrist / Sim Wrist'))
        self.run_folder=QLabel();self.run_folder.setWordWrap(True);self.run_folder.hide();details.addWidget(self.run_folder)
        self.snapshot_table=SnapshotTable(paired=True,parent=self,python=python);self.snapshot_table.error.connect(self.show_error);details.addWidget(self.snapshot_table,1)
        self.snapshot_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.snapshot_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.snapshot_table.insertColumn(self.snapshot_table.columnCount())
        self.snapshot_table.setHorizontalHeaderItem(self.snapshot_table.columnCount()-1, QTableWidgetItem('정합 사용'))
        self.snapshot_table.setColumnWidth(self.snapshot_table.columnCount()-1, 86)
        self.session_layout.set_history(self.history_toggle,self.history_panel,self.snapshot_table,title='촬영 · 정밀 정합')
        self.refit_inputs = None
        self.refit_source_key = None
        self.refit_message = QLabel()
        self.refit_message.setWordWrap(True)
        self.refit_message.hide()
        details.addWidget(self.refit_message)
        self.refit_button = QPushButton('정밀 정합하기')
        self.refit_button.setEnabled(False)
        self.refit_button.setObjectName('primaryAction')
        self.refit_button.clicked.connect(self.open_reconstruction)
        self.session_layout.history_dialog.layout().addWidget(self.refit_button)
        self.history_toggle.clicked.connect(self.refresh_refit_inputs)
        self.log=QPlainTextEdit();self.log.hide();box.addWidget(self.log);self.buttons()
        self.catalog_signature=None;self.setup_stamp=None;self.pending_setup_stamp=None;self.catalog_timer=QTimer(self);self.catalog_timer.setInterval(1500);self.catalog_timer.timeout.connect(self.refresh_scenes)
        self.client.log.connect(self.log.appendPlainText)
        self.job.log.connect(self.log.appendPlainText)
    def populate_calibrations(self, options):
        for box,default in ((self.calibration,'프로젝트 기본값'),(self.p2_selection,'기존 연결 사용 · 직접 선택 시 미적용')):
            previous = box.currentData()
            box.blockSignals(True)
            box.clear()
            box.addItem(default,None)
            if box is self.p2_selection:
                box.addItem('끄기 · 오차 보정 전 수집',False)
            for option in options:
                if box is self.calibration or option['p2']:
                    box.addItem(option['label'],option['path'])
            if previous is not None:
                index = box.findData(previous)
                if index < 0:
                    box.addItem('이전 선택 누락 · 다시 선택하세요',previous)
                    index = box.count()-1
                box.setCurrentIndex(index)
            box.blockSignals(False)

    def selection(self,row):
        return row['scene'],self.engine.currentData(),self.calibration.currentData(),self.p2_selection.currentData()

    def record_click(self):
        if self.last_progress.get('p2',{}).get('status') == 'recording':
            self.send('p2_cancel')
        else:
            self.send('p2_start',{'wrist':self.wrist.isChecked()})

    def recording_buttons(self, active, available):
        progress = self.last_progress.get('p2',{})
        status = progress.get('status')
        recording = status == 'recording'
        busy = recording or status == 'saving'
        if folder := progress.get('folder'):
            self.recording_folder = folder
        for button in (self.copy_folder,self.open_folder):
            button.setVisible(bool(self.recording_folder) and not busy)
            button.setToolTip(self.recording_folder)
        self.wrist.setEnabled(not busy)
        self.record.setText('녹화 취소' if recording else '오차 보정용 20초 녹화')
        reason = ''
        if available:
            reason = '오차 보정을 끄고 다시 연결하세요.'
        elif not self.selected_correction.get('calibration_set'):
            reason = 'Follower 관절 보정본을 선택하세요.'
        elif not active or self.last_progress.get('session_state') != 'TELEOP_ACTIVE':
            reason = '오차 보정 전 수집 · Teleop 추종이 시작되면 녹화할 수 있습니다.'
        elif self.last_progress.get('capture_pending'):
            reason = '진행 중인 Capture가 끝난 뒤 녹화하세요.'
        self.record.setEnabled((recording and active) or (not busy and not reason))
        self.record.setToolTip(reason)
        if busy:
            self.capture_button.setEnabled(False)
        if status:
            label = {'recording':f"{progress['seconds']:.1f}초 남음",'saving':'저장 확인 중',
                     'completed':'저장 완료','cancelled':'취소','incomplete':'불완전'}[status]
            reason = f"{label} · {progress['count']}쌍 · 누락 {progress['dropped']} · {progress.get('error','')}"
        self.record_info.setText(reason)

    def layout_previews(self,index):
        names=('side','sim_side')if index==0 else('wrist','sim_wrist')if index==1 else tuple(self.previews)
        for panel in self.previews.values():
            self.preview_grid.removeWidget(panel);panel.hide()
        for i,name in enumerate(names):
            self.preview_grid.addWidget(self.previews[name],i//2,i%2);self.previews[name].show()
    def refresh_refit_inputs(self):
        from .builder_facade import CATALOG_ERRORS

        selected = self.scene_combo.currentData()
        if not selected:
            self.refit_button.setEnabled(False)
            if self.refit_inputs:
                self.refit_inputs.hide()
            self.refit_message.setText('Real/Sim에서 기준 Scene을 선택하세요.')
            self.refit_message.show()
            return
        try:
            options = [self.scene_combo.itemData(i) for i in range(self.scene_combo.count())]
            engine = self.engine.currentData()
            native_engine = 'isaac' if engine == 'isaaclab' else engine
            options = [row for row in options if row and row['project'] == selected['project']
                       and native_engine in row.get('engines', [])]
            key = (selected['project'], selected['scene'], tuple(row['scene'] for row in options))
            if self.refit_inputs is None or key != self.refit_source_key:
                from .builder_facade import make_refit_inputs
                if self.refit_inputs:
                    self.refit_inputs.hide()
                    self.refit_inputs.job.retire()
                    self.refit_inputs.deleteLater()
                    self.refit_inputs = None
                self.refit_inputs = make_refit_inputs(selected['project'],
                                               selected['scene'], options, self.snapshot_table,
                                               catalog_job=BackendJob(self.job.python, self))
                self.refit_source_key = key
                layout = self.history_panel.layout()
                layout.insertWidget(layout.indexOf(self.refit_message), self.refit_inputs)
                self.refit_inputs.source.currentIndexChanged.connect(self.refresh_refit_source)
                self.refit_inputs.catalog_ready.connect(self.refit_catalog_ready)
                self.refresh_refit_source()
            else:
                self.refit_inputs.show()
                if self.refit_inputs.identity:
                    self.refit_button.setEnabled(False)
                    self.refit_inputs.load_captures()
                else:
                    self.refresh_refit_source()
        except (*CATALOG_ERRORS, RuntimeError) as error:
            self.refit_message.setText(str(error))
            self.refit_message.show()

    def refresh_refit_source(self):
        try:
            self.refit_button.setEnabled(False)
            self.refit_inputs.change_source()
            self.refit_message.setText('정합에 사용할 촬영 목록을 읽는 중…')
            self.refit_message.show()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
            self.refit_message.setText(str(error))
            self.refit_message.show()

    def refit_catalog_ready(self, error):
        if self.scene_combo.currentData():
            self.refit_message.setText(error)
            self.refit_message.setVisible(bool(error))
            self.refit_button.setEnabled(not error and bool(self.refit_inputs.identity))

    def open_reconstruction(self):
        if self.active() or not self.refit_inputs or not self.refit_inputs.identity or self.refit_inputs.loading:
            return
        try:
            from .builder_facade import reconstruction_dialog
            request = self.refit_inputs.request()
            dialog = reconstruction_dialog(self.refit_inputs.project.root, self.job.python,
                self.session_layout.history_dialog, refit=True, source_scene=self.refit_inputs.source.currentData(),
                refit_request=request, engine=self.engine.currentData())
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
        except Exception as error:
            self.refit_message.setText(str(error))
            self.refit_message.show()

    def sync_capture_history(self):
        self.history_toggle.setText(f'촬영 · 정밀 정합 ({len(self.rows)})')
        if self.session_layout.history_dialog.isVisible():
            self.refresh_refit_inputs()

    def reset_capture_history(self):
        self.snapshot_table.reset()
        self.run_folder.hide()
        self.sync_capture_history()
    @property
    def rows(self):return self.snapshot_table.rows
    def active(self):return self.client.active()
    def stop_timers(self):self.client.timer.stop();self.catalog_timer.stop()
    def refresh_scenes(self,force=False):
        if getattr(self.window(),'closing',False):return
        if self.active()or self.job.process.state()!=QProcess.ProcessState.NotRunning:return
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
        from PyQt6.QtCore import QProcess
        idle=not self.active()and self.job.process.state()==QProcess.ProcessState.NotRunning
        self.calibration.setEnabled(idle);self.p2_selection.setEnabled(idle)
        self.scene_combo.setEnabled(idle);self.engine.setEnabled(idle)
        self.refit_button.setEnabled(idle and self.scene_combo.currentData() is not None)
        self.client.teleop_button(self.connect_button, self.last_progress, self.client.running,
                                  idle and self.template is not None, 'Real/Sim 연결 · Teleop')
        self.capture_button.setEnabled(self.client.running and not self.client.cancel_requested and self.last_progress.get('capture_request_allowed',False) and self.last_progress.get('session_state') != 'ALIGNING')
        waiting=self.last_progress.get('capture_pending')and not self.last_progress.get('capture_request_allowed')
        full=self.last_progress.get('capture_queue_capacity')and self.last_progress.get('capture_queue_size',0)>=self.last_progress['capture_queue_capacity']
        self.capture_button.setText(('대기열 가득 참'if full else'캡처 중…')if waiting else'캡처');self.stop_button.setEnabled(self.active())
        active = self.client.running and not self.client.cancel_requested
        status = self.last_progress.get('joint_correction', self.selected_correction if self.template else {})
        toggle = self.correction_toggle
        available = status.get('available', False)
        self.recording_buttons(active,available)
        toggle.setEnabled(active and available and self.last_progress.get('session_state') in ('OBSERVING','TELEOP_ACTIVE'))
        toggle.blockSignals(True)
        toggle.setChecked(bool(status.get('enabled',False)))
        toggle.blockSignals(False)
        if available:
            label = status['name']
            suffix = (' · 적용 중' if status.get('enabled') else ' · 꺼짐') if active else ' · 연결 시 적용'
            message = label + suffix
        else:
            message = status.get('reason') or 'P2 미적용'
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
            self.reset_capture_history();self.buttons();return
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
            self.template=None;self.project=None;self.last_progress={};self.buttons()
            if selection!=self.selection_key:self.reset_capture_history()
            self.selection_key=selection
            if self.job.process.state()!=QProcess.ProcessState.NotRunning:
                return
            self.pending_setup_stamp=stamp
            self.job.start('session_real_setup',workspace=str(self.workspace),project=row['project'],scene=row['scene'],engine=self.engine.currentData(),
                           calibration_configuration=selection[2],p2_configuration=selection[3] or None,enabled=selection[3] is not False)
    def loaded(self,response):
        if getattr(self.window(),'closing',False):return
        if not response.get('ok'):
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
            if previous:
                keys = ('scene', 'manifest_sha256', 'project_id', 'scene_id')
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
            self.capture_hint.setText('연결할 준비가 되었습니다.');self.capture_hint.show();self.operation_message.hide();self.buttons()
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
            path = save_session_recipe(self.workspace / 'real_sim', 'real_sim', self.template)
            self.last_progress={};self.operation_message.hide();self.recipe_path=path;self.client.connect_session(path);self.reset_capture_history()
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
        self.last_progress.update(progress);p=self.last_progress;self.state.setText(('MEMORY · 합성 시험 / 'if p.get('device_source')=='memory'else'')+p.get('session_state','CONNECTING'));self.buttons()
        from .view import capture_progress_text
        phases={'scene_check':'Scene 검사','devices':'장치 연결','cameras':'카메라 준비','sim_initialization':'Sim 초기화','first_frame':'첫 영상 대기'}
        self.capture_hint.show();self.capture_hint.setText(phases.get(p.get('connection_phase'),'연결 중…')if p.get('session_state')=='CONNECTING'else capture_progress_text(p))
        if self.client.cancel_requested:
            self.capture_hint.setText('중단 요청 전송 · 정지 확인과 연결 해제 대기 중')
        elif p.get('p2',{}).get('status') in ('recording','saving'):
            self.capture_hint.setText('20초 녹화 저장이 끝나면 Capture할 수 있습니다.')
        elif p.get('session_state')=='CONNECTING' and progress.get('capture_reason'):
            self.capture_hint.setText(progress['capture_reason'])
        self.capture_hint.setToolTip(p.get('capture_reason',''))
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
        if progress.get('capture_update'):
            update = progress['capture_update']
            self.snapshot_table.append(update)
            self.history_toggle.setText(f'촬영 · 정밀 정합 ({len(self.rows)})')
            if update.get('phase') in ('REGISTERED', 'FAILED'):
                self.sync_capture_history()
        if progress.get('snapshot'):
            snapshot=progress['snapshot'];self.snapshot_table.append(snapshot)
            self.sync_capture_history()
            folder=Path(snapshot['path']).parent
            self.run_folder.setText('Capture 저장 폴더 · '+folder.name);self.run_folder.setToolTip(str(folder));self.run_folder.show()
        if progress.get('error'):self.show_error(progress['error'])
    def event_received(self,event):
        if event['kind']=='error'or event['kind']=='command_ack'and event['payload'].get('status')=='rejected':
            payload=event['payload'];reason=payload.get('reason')or payload.get('message')or str(payload)
            self.snapshot_table.reject(payload.get('command_id'),reason);self.show_error(reason)
    def show_preview(self,name,raw):
        if name in self.previews:
            image=ppm_image(raw)
            if not image.isNull():self.previews[name].setPixmap(QPixmap.fromImage(image))
    def show_error(self,message):self.client.pending_start=None;self.log.appendPlainText(message);self.operation_message.setText(message);self.operation_message.show()
    def ended(self,status):
        self.snapshot_table.finish_pending('연결 종료: 최종 저장·등록 완료를 확인하지 못했습니다. 원본 저장 경로를 확인하세요.')
        self.sync_capture_history()
        handle=self.client.handle
        if status in('completed','cancelled')and handle and self.recipe_path and self.recipe_path.stem==Path(handle['output_path']).name and not Path(handle['output_path']).exists():
            try:self.recipe_path.unlink(missing_ok=True)
            except OSError as error:self.show_error('임시 연결 설정 정리 실패: '+str(error))
            self.run_folder.hide();self.operation_message.setText('Paired Capture 없이 종료했습니다.' if not self.recording_folder else '녹화 폴더 · '+self.recording_folder);self.operation_message.show()
        self.last_progress={};self.state.setText('DISCONNECTED · '+status);self.capture_hint.hide();self.buttons()
        self.simulated.setText('Sim 관절값 (rad) · —')
        for name,view in self.previews.items():view.clear();view.setText('연결 종료');view.set_camera_status(('SIM 'if name.startswith('sim_')else'REAL ')+name.removeprefix('sim_').upper()+' · 연결 종료')
    def hideEvent(self,event):
        self.catalog_timer.stop()
        if self.client.running:self.send('teleop_stop')
        super().hideEvent(event)
