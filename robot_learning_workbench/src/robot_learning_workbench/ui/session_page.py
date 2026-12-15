"""Scene material Capture with explicit start/stop Leader Teleoperation."""
import json,math
from pathlib import Path
import yaml
from PyQt6.QtCore import Qt,QSize,QProcess
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,QPushButton,QComboBox,QFileDialog,QInputDialog,QPlainTextEdit,QScrollArea,QAbstractItemView,QMessageBox
from .view import LiveCameraView,LiveSessionLayout,LiveCameraArea
from .session_client import SessionClient
from .snapshot_table import SnapshotTable,capture_eligibility_text
from .device_setup import DeviceSetup
from .scene_inputs import SceneInputs
from .view import ppm_image
from ..robot.calibration import JOINTS
from .jobs import BackendJob
from .paths import save_session_recipe
from .theme import action_icon


class CapturePage(QWidget):
    def __init__(self,python,modules,workspace,parent=None):
        super().__init__(parent);self.setObjectName('sessionPage');self.workspace=Path(workspace);self.project=None;self.last_progress={};self.finishing=False;self.project_buttons=[]
        self.materials_write = None
        self.after_materials_save = None
        self.capture_removal_pending = None
        self.client=SessionClient(python,modules,self);self.settings=DeviceSetup(workspace,python,modules,self);self.job=BackendJob(python,self);self.job.finished.connect(self.project_result);self.job.process.stateChanged.connect(lambda _:self.buttons(self.client.running))
        self.client.progress.connect(self.update_progress);self.client.received.connect(self.event_received);self.client.preview.connect(self.show_preview);self.client.error.connect(self.show_error);self.client.terminal.connect(self.ended)
        self.settings.calibration_client.terminal.connect(self.calibration_ended);self.request_control=False;self.start_pending=False
        self.session_layout=LiveSessionLayout(self);layout=self.session_layout.content_layout
        title=QLabel('1. Scene Prepare');title.setObjectName('dashboardTitle');self.session_layout.header.insertWidget(0,title)
        project_row=QHBoxLayout();layout.addLayout(project_row);project_row.addWidget(QLabel('Project'))
        self.project_combo=QComboBox();self.project_combo.addItem('새 프로젝트를 만드세요',None);self.project_combo.setMinimumWidth(220);project_row.addWidget(self.project_combo,1)
        for label,fn in [('새 프로젝트',self.new_project),('프로젝트 열기',self.choose_project)]:
            button=QPushButton(label);button.clicked.connect(fn);project_row.addWidget(button);self.project_buttons.append(button)
        self.project_path=QLabel('Project를 선택하세요');self.project_path.setObjectName('mutedLabel');project_row.addWidget(self.project_path,1)
        self.project_combo.currentIndexChanged.connect(self.select_project)
        body=QHBoxLayout();body.setSpacing(4);layout.addLayout(body,1);left=QVBoxLayout();left.setSpacing(4);body.addLayout(left,1);side=QWidget();side.setObjectName('navigationPanel');right=QVBoxLayout(side);scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(side);scroll.setFixedWidth(240);body.addWidget(scroll)
        self.camera_area=LiveCameraArea();grid=QGridLayout(self.camera_area);grid.setContentsMargins(0,0,0,0);grid.setSpacing(4);left.addWidget(self.camera_area,5);self.session_layout.set_camera(self.camera_area);self.session_layout.set_action_area(self.camera_area);self.previews={}
        names=('side','wrist')
        for i,name in enumerate(names):
            view=LiveCameraView('영상 없음',title='REAL '+name.upper())
            view.setMinimumHeight(160);self.previews[name]=view
            grid.addWidget(view,0,i)
        state_row=QHBoxLayout();left.addLayout(state_row);state_row.addWidget(QLabel('로봇 상태 (Follower Feedback)'));self.state=QLabel('DISCONNECTED');state_row.addWidget(self.state,1)
        joints=QHBoxLayout();left.addLayout(joints);self.joint_labels=[]
        for name in('Shoulder Pan','Shoulder Lift','Elbow Flex','Wrist Flex','Wrist Roll','Gripper'):
            label=QLabel(name+'\n— rad\n—°');label.setAlignment(Qt.AlignmentFlag.AlignCenter);label.setObjectName('jointCard');joints.addWidget(label,1);self.joint_labels.append(label)
        actions=QGridLayout();self.session_layout.actions.addLayout(actions)
        self.connect_button=QPushButton('로봇 연결 · Teleop');self.connect_button.setObjectName('primaryAction');self.connect_button.clicked.connect(self.connect_session)
        self.capture_button=QPushButton('캡처');self.capture_button.clicked.connect(lambda:self.send('session_snapshot'))
        self.finish_button=QPushButton('종료');self.finish_button.setObjectName('stopAction');self.finish_button.clicked.connect(self.finish)
        for i,b in enumerate((self.connect_button,self.capture_button,self.finish_button)):actions.addWidget(b,0,i);actions.setColumnStretch(i,1)
        for b,icon in[(self.connect_button,'connect'),(self.capture_button,'capture'),(self.finish_button,'stop')]:b.setIcon(action_icon(icon));b.setIconSize(QSize(21,21));b.setMinimumHeight(42)
        self.connection_hint=QLabel();self.connection_hint.setWordWrap(True);self.connection_hint.setObjectName('mutedLabel');left.addWidget(self.connection_hint)
        self.capture_hint=QLabel();self.capture_hint.setWordWrap(True);self.capture_hint.hide();left.addWidget(self.capture_hint)
        self.teleop_hint=QLabel();self.teleop_hint.setWordWrap(True);self.teleop_hint.setObjectName('mutedLabel');left.addWidget(self.teleop_hint);self.teleop_hint.hide()
        self.operation_message=QLabel();self.operation_message.setWordWrap(True);left.addWidget(self.operation_message);self.operation_message.hide()
        self.history_toggle=QPushButton('촬영 기록')
        self.history_toggle.setObjectName('ghostAction')
        self.history_panel=QWidget();history=QVBoxLayout(self.history_panel);history.setContentsMargins(0,0,0,0)
        self.snapshot_table=SnapshotTable(parent=self,python=python);self.snapshot_table.error.connect(self.show_error);history.addWidget(self.snapshot_table)
        self.snapshot_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.snapshot_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        history_actions=QHBoxLayout();history.addLayout(history_actions);history_actions.addStretch()
        self.clean_missing_button=QPushButton('누락 참조 정리')
        self.clean_missing_button.clicked.connect(lambda:self.request_capture_removal(missing=True))
        history_actions.addWidget(self.clean_missing_button)
        self.remove_captures_button=QPushButton('선택 캡처 영구 삭제')
        self.remove_captures_button.clicked.connect(self.request_capture_removal)
        history_actions.addWidget(self.remove_captures_button)
        self.history_status=QLabel();self.history_status.setTextFormat(Qt.TextFormat.PlainText)
        self.history_status.setWordWrap(True);self.history_status.hide()
        history.addWidget(self.history_status)
        self.snapshot_table.itemSelectionChanged.connect(self.capture_history_actions)
        self.session_layout.set_history(self.history_toggle,self.history_panel,self.snapshot_table)
        self.history_toggle.clicked.connect(self.refresh_capture_history)
        self.purpose = QComboBox()
        self.purpose.addItem('Capture · 제어 기록', 'capture')
        self.purpose.addItem('Capture · 촬영만 저장', 'no_record')
        self.purpose.addItem('일반 Teleop · 직접 시야', 'manual')
        self.purpose.addItem('일반 Teleop · 카메라', 'monitored')
        project_row.addWidget(self.purpose)
        self.purpose.currentIndexChanged.connect(lambda: self.buttons(self.client.running))
        self.settings_button=QPushButton('장치 설정');self.settings_button.clicked.connect(self.edit_settings);project_row.addWidget(self.settings_button)
        self.device_state=QLabel('저장 구성 선택 · 자동 연결 없음');self.device_state.setWordWrap(True);left.insertWidget(0,self.device_state)
        self.materials=SceneInputs(workspace,self);right.addWidget(self.materials,1);self.materials.saveRequested.connect(self.store_materials)
        self.materials.reconstructionRequested.connect(self.request_reconstruction)
        self.materials.robotRigRequested.connect(self.select_robot_rig)
        self.materials.backend_python=python
        self.input_button=self.materials.add;self.notes=self.materials.notes;self.save_materials=self.materials.save
        self.notes.textChanged.connect(lambda:self.buttons(self.client.running))
        right.addStretch(1);self.session_label=QLabel('세션 없음');self.session_label.setWordWrap(True);right.addWidget(self.session_label)
        note=QLabel('종료: 로봇·카메라 연결 해제, Torque 유지');note.setWordWrap(True);note.setObjectName('mutedLabel');right.addWidget(note)
        self.diagnostics_button=QPushButton('진단 로그');self.diagnostics_button.setObjectName('ghostAction');self.log=QPlainTextEdit();self.log.setReadOnly(True)
        self.client.log.connect(self.log.appendPlainText)
        self.settings.calibration_client.log.connect(self.log.appendPlainText)
        self.log_dialog=self.session_layout.add_popup(self.diagnostics_button,self.log,'진단 로그',(1000,600))
        self.buttons(False)
        self.catalog_job=BackendJob(python,self);self.catalog_job.finished.connect(self.projects_loaded)
        self.catalog_job.start('source_scenes',workspace=str(self.workspace))
    def active(self):return self.client.active()or self.settings.calibration_client.active()
    def cancel_run(self):self.start_pending=False;self.request_control=False;self.client.cancel();self.settings.calibration_client.cancel()
    def buttons(self,connected):
        idle=not self.active()and not self.finishing and self.materials_write is None and self.job.process.state()==QProcess.ProcessState.NotRunning
        connected=connected and not self.finishing and not self.client.cancel_requested
        progress=self.last_progress
        starting=self.request_control or self.start_pending
        restart=not starting and connected and progress.get('session_state')=='OBSERVING'and progress.get('teleoperation_available',False)and not progress.get('teleop_active',False)
        inputs_saved=not self.materials.has_unsaved_materials()
        self.purpose.setEnabled(idle)
        manual = self.purpose.currentData() in ('manual', 'monitored')
        self.connect_button.setEnabled(idle and (manual or self.project is not None) and inputs_saved and self.settings.saved_recipe is not None or restart)
        self.connect_button.setText('Teleop 활성'if connected and progress.get('teleop_active')else'Teleop 시작 중…'if connected and starting else'Teleop 다시 시작'if restart else'연결됨'if connected else'연결 중…'if self.active()else'로봇 연결 · Teleop')
        reason=''
        if self.finishing:reason='현재 연결 종료를 기다리세요.'
        elif self.active():reason='현재 Session이 연결 중이거나 실행 중입니다.'
        elif not idle:reason='Project·장치 구성 불러오기를 기다리세요.'
        elif self.project is None and not manual:reason='위에서 Project를 선택하거나 새 프로젝트를 만드세요.'
        elif not inputs_saved:reason='Scene 입력 자동 저장을 기다리세요.'
        elif self.settings.saved_recipe is None:reason='장치 설정에서 저장된 로봇·카메라 구성을 선택하고 적용하세요.'
        self.connect_button.setToolTip((progress.get('teleoperation_reason')or reason)if connected else(reason or'연결 준비 후 Leader → Follower Teleop을 시작합니다.'));self.connection_hint.setText(reason)
        self.connection_hint.setVisible(bool(reason)and idle)
        self.capture_button.setEnabled(connected and progress.get('capture_request_allowed',False))
        waiting=connected and progress.get('capture_pending')and not progress.get('capture_request_allowed')
        full=progress.get('capture_queue_capacity')and progress.get('capture_queue_size',0)>=progress['capture_queue_capacity']
        self.capture_button.setText(('대기열 가득 참'if full else'캡처 중…')if waiting else'캡처')
        self.finish_button.setText('종료 중…'if self.finishing else'종료')
        self.finish_button.setEnabled(self.active()and not self.finishing)
        for button in self.project_buttons:button.setEnabled(idle)
        self.settings.configuration.setEnabled(idle)
        self.materials.setEnabled(bool(self.project) and (idle or self.materials_write is not None and not self.active()))
        self.settings_button.setEnabled(idle);self.project_combo.setEnabled(idle)
        self.capture_history_actions()

    def history_selection(self):
        rows=[self.rows[index.row()] for index in self.snapshot_table.selectionModel().selectedRows()]
        captures=[];failed_ids=set()
        for row in rows:
            if not row.get('id'):
                return [],set()
            if row.get('path') and row.get('phase') in (None,'REGISTERED'):
                captures.append({'path':row['path'],'id':row['id']})
            elif row.get('phase')=='FAILED' and not row.get('path'):
                failed_ids.add(row['id'])
            else:
                return [],set()
        return captures,failed_ids

    def capture_history_actions(self):
        idle=bool(self.project) and not self.active() and not self.finishing and self.capture_removal_pending is None
        idle=idle and self.job.process.state()==QProcess.ProcessState.NotRunning
        captures,failed_ids=self.history_selection()
        self.remove_captures_button.setEnabled(idle and bool(captures or failed_ids))
        self.remove_captures_button.setToolTip(
            '촬영 연결을 종료한 뒤 정리할 수 있습니다.' if self.active() or self.finishing else
            '캡처 원본과 활성 참조를 삭제합니다. 파일이 없는 실패 요청은 목록에서 지웁니다.')
        self.clean_missing_button.setEnabled(idle and bool((self.project or {}).get('missing_snapshots')))

    def request_capture_removal(self, *, missing=False):
        button=self.clean_missing_button if missing else self.remove_captures_button
        if not button.isEnabled():
            return
        path=self.project['project']
        if missing:
            captures=[{'path':folder} for folder in self.project['missing_snapshots']]
            failed_ids=set()
            message=f'원본 폴더가 없는 캡처 {len(captures)}건의 참조를 정리하고 동결된 입력 복사본을 삭제할까요?'
        else:
            captures,failed_ids=self.history_selection()
            actions=[]
            if captures:
                actions.append(f'저장된 캡처 {len(captures)}건의 원본, 활성 참조, 동결된 입력 복사본을 영구 삭제합니다.')
                actions.append('복구할 수 없습니다. 이 캡처를 사용한 작업을 이어서 실행하려면 새 Candidate가 필요합니다.')
            if failed_ids:actions.append(f'파일이 없는 실패 기록 {len(failed_ids)}건을 목록에서 지웁니다.')
            message='\n'.join([*actions,'계속할까요?'])
        yes=QMessageBox.StandardButton.Yes
        no=QMessageBox.StandardButton.No
        if QMessageBox.question(self.session_layout.history_dialog,button.text(),message,yes|no,no)!=yes:
            return
        if not button.isEnabled() or self.project['project']!=path:
            return
        if not captures:
            count=self.snapshot_table.discard_failed_attempts(failed_ids)
            self.update_history_count()
            self.show_history_status(f'실패 기록 {count}건을 목록에서 지웠습니다.')
            self.capture_history_actions()
            return
        self.capture_removal_pending=failed_ids
        self.capture_history_actions()
        try:
            self.job.start('session_remove_captures',path=path,workspace=str(self.workspace),captures=captures,
                           missing=missing,permanent=not missing)
        except Exception as error:
            self.project_result({'ok':False,'error':{'message':str(error)}})

    def show_history_status(self,message):
        self.history_status.setText(message)
        self.history_status.setVisible(bool(message))

    def update_history_count(self):
        title=f'촬영 기록 ({len(self.rows)})'
        self.history_toggle.setText(title)
        self.session_layout.history_dialog.setWindowTitle(title)

    def refresh_capture_history(self):
        if (self.project and not self.active() and self.job.process.state()==QProcess.ProcessState.NotRunning
                and any(row.get('path') and (not Path(row['path']).is_dir()
                        or any(not Path(image).is_file() for image in row.get('images',{}).values()))
                        for row in self.rows if row.get('phase') in (None,'REGISTERED'))):
            self.job.start('session_project',path=self.project['project'],workspace=str(self.workspace))

    def showEvent(self,event):
        super().showEvent(event)
        if hasattr(self,'catalog_job') and not self.active() and self.catalog_job.process.state()==QProcess.ProcessState.NotRunning:
            self.catalog_job.start('source_scenes',workspace=str(self.workspace))
            self.refresh_capture_history()

    def projects_loaded(self,response):
        if not response.get('ok'):
            self.show_error(response.get('error',{}).get('message','Project 목록을 읽지 못했습니다.'));return
        if self.active():return
        selected=self.project['project']if self.project else self.project_combo.currentData()
        self.project_combo.blockSignals(True);self.project_combo.clear();self.project_combo.addItem('Project 선택 또는 새 프로젝트 만들기',None)
        for item in response['result']['scenes']:
            self.project_combo.addItem(item['name'],item['project']);self.project_combo.setItemData(self.project_combo.count()-1,item['project'],Qt.ItemDataRole.ToolTipRole)
        index=self.project_combo.findData(selected)
        if selected and index<0:
            from .builder_facade import catalog_mapping
            metadata=catalog_mapping(Path(selected)/'project.yaml')
            if metadata.get('schema')=='real2sim.project/1' and isinstance(metadata.get('name'),str):
                self.project_combo.addItem(metadata['name'],selected);index=self.project_combo.count()-1
        self.project_combo.setCurrentIndex(max(index,0));self.project_combo.blockSignals(False)
        if selected and index<0 and self.project:
            if not self.materials.has_unsaved_materials():
                self.deselect_project()
                if (Path(selected)/'project.yaml').is_file():
                    self.show_error('선택한 Project의 project.yaml을 읽을 수 없습니다.')
            else:
                self.settings.saved_recipe=None
                self.buttons(False)
                self.show_error('선택한 Project를 읽을 수 없어 변경사항을 저장하지 못했습니다.')
    def edit_settings(self):
        if self.active():return
        from PyQt6.QtWidgets import QDialog

        previous = self.settings.saved_recipe
        self.settings.project = self.project['project'] if self.project else None
        self.settings.set_direct_sight(self.purpose.currentData() == 'manual')
        if self.settings.exec() == QDialog.DialogCode.Accepted and self.settings.saved_recipe:
            path = self.settings.saved_recipe
            if self.project:
                self.project['configuration_path'] = str(path)
            self.device_state.setText('장치 구성 적용 · '+path.parent.name)
        elif previous:
            try:self.settings.load_recipe(previous)
            except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
                self.settings.saved_recipe=None;self.show_error(str(error))
        else:
            self.settings.saved_recipe=None;self.settings.refresh_configurations()
        self.buttons(False)
    def request_reconstruction(self):
        if self.project and not self.active():
            self.run_after_saving(self.materials.open_reconstruction)

    def run_after_saving(self,action):
        if self.after_materials_save is None:
            self.after_materials_save=action
            self.continue_after_save()

    def continue_after_save(self):
        if self.flush_materials():
            action,self.after_materials_save=self.after_materials_save,None
            if action is not None:
                action()

    def store_materials(self,_files,_notes):
        self.flush_materials()

    def flush_materials(self):
        if self.materials_write is not None or self.job.process.state()!=QProcess.ProcessState.NotRunning:
            return False
        if self.active() or self.finishing:
            return not self.materials.has_unsaved_materials()
        self.materials.memo_timer.stop()
        if not self.project or not self.materials.has_unsaved_materials():
            return True
        changes=self.materials.changes()
        self.materials_write=changes
        self.materials.set_saving(True)
        self.buttons(False)
        try:
            self.job.start('session_materials',path=self.project['project'],**changes)
        except Exception as error:
            self.project_result({'ok':False,'error':{'message':str(error)}})
        return False

    def finish_materials_save(self,response):
        changes,self.materials_write=self.materials_write,None
        if not response.get('ok'):
            self.after_materials_save=None
            self.materials.memo_timer.stop()
            message=response.get('error',{}).get('message','Project error')
            self.materials.save_error=message
            self.show_error(message)
        else:
            data=response['result']
            self.project.update(data)
            if self.materials.save_error and self.operation_message.text()==self.materials.save_error:
                self.operation_message.clear();self.operation_message.hide()
            self.materials.apply_saved(data,changes)
        self.materials.set_saving(False)
        self.buttons(False)
        if response.get('ok') and (self.after_materials_save or not self.materials.memo_timer.isActive()):
            self.continue_after_save()

    def select_robot_rig(self,_path):
        self.flush_materials()
    def choose_project(self):
        if self.active():return
        path=QFileDialog.getExistingDirectory(self,'Builder Project 선택',str(self.workspace/'scenes'))
        if path:self.load_project(path)
    def new_project(self):
        if self.active():return
        name,ok=QInputDialog.getText(self,'새 Builder Project','Project 이름')
        if ok and name:
            configuration = self.settings.saved_recipe
            self.run_after_saving(lambda:self.job.start('session_new_project', directory=str(self.workspace/'scenes'), name=name,
                                                        configuration=str(configuration) if configuration else None))
    def load_project(self,path):
        if self.active():raise ValueError('연결 중 Project를 변경할 수 없습니다')
        self.run_after_saving(lambda:self._load_project(path))

    def _load_project(self,path):
        self.project=None;self.settings.saved_recipe=None;self.snapshot_table.reset();self.materials.load({});self.project_path.setText('Scene 입력 검사 중…');self.buttons(False)
        self.update_history_count();self.show_history_status('')
        for control in(self.project_combo,self.settings_button,self.materials,*self.project_buttons):control.setEnabled(False)
        try:self.job.start('session_project',path=str(path),workspace=str(self.workspace))
        except Exception as error:self.buttons(False);self.show_error(str(error))
    def select_project(self,index):
        if self.active():return
        path=self.project_combo.itemData(index)
        current=self.project['project'] if self.project else None
        if path==current:return
        self.project_combo.blockSignals(True)
        self.project_combo.setCurrentIndex(max(0,self.project_combo.findData(current)))
        self.project_combo.blockSignals(False)
        if path is None:
            self.run_after_saving(self.deselect_project)
        else:
            self.load_project(path)

    def deselect_project(self):
        self.project=None;self.settings.saved_recipe=None;self.snapshot_table.reset();self.materials.load({})
        self.project_combo.setCurrentIndex(0)
        self.update_history_count();self.show_history_status('')
        self.project_path.setText('Project를 선택하세요');self.device_state.setText('장치 설정에서 로봇/카메라를 선택하세요');self.buttons(False)

    def project_result(self,response):
        if self.materials_write is not None:
            self.finish_materials_save(response)
            return
        removing=self.capture_removal_pending
        self.capture_removal_pending=None
        if self.active():
            self.show_error('연결 중 Project 변경 결과를 적용하지 않습니다');return
        if not response.get('ok'):
            message=response.get('error',{}).get('message','Project error')
            if removing is not None:self.show_history_status(message)
            self.buttons(False);self.show_error(message)
            if not self.materials.save_error and not self.materials.memo_timer.isActive():
                self.continue_after_save()
            return
        data=response['result']
        if 'project'not in data:return
        if not (Path(data['project']) / 'project.yaml').is_file():
            self.deselect_project()
            self.show_error('선택한 Scene 프로젝트가 삭제되었습니다.')
            return
        changed=self.project is None or self.project['project']!=data['project']
        self.project=data
        if changed:self.materials.load(data)
        if data.get('configuration_path'):
            try:self.settings.load_recipe(data['configuration_path']);self.device_state.setText('장치 구성 자동 복원 · '+Path(data['configuration_path']).parent.name+' · 연결 전 USB identity 재검사')
            except Exception as error:self.settings.saved_recipe=None;self.show_error(str(error))
        elif changed or data.get('catalog_errors'):
            self.settings.saved_recipe=None;self.device_state.setText('장치 설정에서 로봇/카메라를 선택하세요')
        removal=data.get('capture_removal')
        dismissed=0
        if removal and removing:
            dismissed=self.snapshot_table.discard_failed_attempts(removing)
        snapshots=data.get('snapshots')
        if snapshots is not None:
            current={(row['id'],row.get('path')) for row in self.rows}
            available={(row['id'],row['path']) for row in snapshots}
            failed={(row['id'],row.get('path')):row for row in self.rows if row.get('phase')=='FAILED'}
            if changed or removal or current-available-failed.keys():
                self.snapshot_table.reset()
                if not changed:
                    snapshots=[*snapshots,*(row for key,row in failed.items() if key not in available)]
            for row in snapshots:self.snapshot_table.append(row)
        self.update_history_count()
        warning_prefix='일부 캡처를 불러오지 못했습니다'
        snapshot_errors=data.get('snapshot_errors',[])
        catalog_errors=data.get('catalog_errors',[])
        warning=warning_prefix+f' ({len(snapshot_errors)}건). 진단 로그를 확인하세요.' if snapshot_errors else ''
        catalog_warning='일부 Project 자료를 읽을 수 없습니다. 진단 로그를 확인하세요.'
        status=''
        if removal:
            status=f"누락 참조 {removal['count']}건을 정리했습니다." if removal['missing'] else f"캡처 {removal['count']}건을 영구 삭제했습니다."
        if dismissed:status+=f' 실패 기록 {dismissed}건을 목록에서 지웠습니다.'
        self.show_history_status('\n'.join(filter(None,(status,warning))))
        if warning or catalog_errors:
            self.log.appendPlainText('\n'.join([*snapshot_errors,*catalog_errors]))
            self.show_error(warning or catalog_warning)
        elif removal or self.operation_message.text().startswith((warning_prefix,catalog_warning)):
            self.operation_message.clear();self.operation_message.hide()
        self.project_combo.blockSignals(True)
        if self.project_combo.findData(data['project'])<0:self.project_combo.addItem(data['name'],data['project'])
        self.project_combo.setCurrentIndex(self.project_combo.findData(data['project']));self.project_combo.blockSignals(False);self.project_path.setText(Path(data['project']).name);self.project_path.setToolTip(data['project'])
        self.buttons(False)
        if not self.materials.save_error and not self.materials.memo_timer.isActive():
            self.continue_after_save()
    def connect_session(self):
        if not self.client.running:self.start_pending=False
        try:
            if self.client.running:
                if self.isVisible()and self.last_progress.get('session_state')=='OBSERVING'and self.last_progress.get('teleoperation_available')and not self.finishing and not self.client.cancel_requested:self.send('teleop_start')
                return
            if self.active()or self.finishing:return
            if any(p is not self and p.active()for p in getattr(self.window(),'sessions',{}).values())or any(p.active()for p in getattr(self.window(),'workflows',{}).values()):raise ValueError('다른 Worker를 먼저 종료하세요')
            data = self.settings.recipe()
            data.pop('engine', None)
            purpose = self.purpose.currentData()
            manual = purpose in ('manual', 'monitored')
            opts = data['execution']
            if purpose != 'manual' and opts.get('direct_sight') is True and 'camera_config' not in data['inputs']:
                raise ValueError('이 운용에는 Side/Wrist 카메라가 필요합니다. 장치 설정에서 두 카메라를 선택하세요.')
            if manual:
                if data['stage'] != 'capture_session':
                    raise ValueError('일반 Teleop은 Leader/Follower Precision 구성이 필요합니다')
                data['inputs'].pop('project', None)
                opts.update(purpose='manual', record_control=False, direct_sight=purpose == 'manual')
                if opts['direct_sight']:
                    if QMessageBox.question(self, '직접 시야 확인', '로봇과 주변을 직접 볼 수 있습니까? 카메라와 촬영 없이 조작합니다.',
                                            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                            QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                        return
                    data['inputs'].pop('camera_config', None)
            else:
                data['inputs']['project'] = self.project['project']
                if data['stage'] == 'capture_session':
                    opts.pop('direct_sight', None)
                    opts.update(purpose='capture', record_control=purpose == 'capture')

            self.last_progress={};self.operation_message.clear();self.operation_message.hide();self.teleop_hint.hide()
            path = save_session_recipe(self.workspace / 'capture', 'session', data)
            # This click authorizes exactly one start after connection readiness.
            self.request_control=data['stage']=='capture_session'and 'leader_device_profile'in data['inputs']
            self.client.connect_session(path)
            if manual:
                self.session_label.setText('일반 Teleop · 촬영/제어 기록 꺼짐')
                self.session_label.setToolTip('')
            else:
                group = 'observations' if data['stage'] == 'scene_capture' else 'captures'
                folder = Path(self.project['project'])/'input'/group/path.stem
                self.session_label.setText('이번 실행 저장 폴더\n'+str(folder))
                self.session_label.setToolTip(str(folder))
            self.buttons(False);self.state.setText('입력 검사 / CONNECTING')
        except Exception as error:self.request_control=False;self.show_error(str(error))
    def send(self,kind,payload=None):
        try:
            if kind in('teleop_start','session_snapshot'):self.operation_message.clear();self.operation_message.hide()
            if kind=='teleop_start':
                if self.start_pending:return
                self.start_pending=True;self.buttons(True)
            return self.client.send(kind,payload)
        except Exception as error:self.show_error(str(error))
    def finish(self):
        self.request_control=False;self.finishing=True;self.state.setText('종료 중…')
        self.client.finish();self.settings.calibration_client.cancel()
        if self.client.active() and not self.client.cancel_requested:
            self.finishing=False
            self.state.setText('종료 요청을 다시 시도하세요')
        self.buttons(False)
    def calibration_ended(self,status):
        if self.finishing and not self.active():self.ended(status)
        else:
            self.buttons(self.client.running)
            if not self.materials.save_error and not self.materials.memo_timer.isActive():
                self.continue_after_save()
    def update_progress(self,progress):
        if progress.get('teleop_active') or progress.get('error'):self.start_pending=False
        self.last_progress.update(progress);p=self.last_progress;state=p.get('session_state','CONNECTING');connected=state in('OBSERVING','TELEOP_ACTIVE','CAPTURING');self.buttons(connected);self.state.setText('종료 중…'if self.finishing else state)
        self.capture_hint.setVisible(connected and not self.finishing)
        from .view import capture_progress_text
        self.capture_hint.setText(capture_progress_text(p))
        self.capture_hint.setToolTip(p.get('capture_reason',''))
        teleop_reason=p.get('teleoperation_reason','');self.teleop_hint.setText(teleop_reason);self.teleop_hint.setVisible(connected and bool(teleop_reason))
        q=p.get('q_measured')
        if q:
            for name,label,value in zip(JOINTS,self.joint_labels,q):
                raw = p.get('raw',{}).get(name)
                detail = f'RAW {raw}' if raw is not None else f'{value:.4f} rad'
                label.setText(label.text().split('\n')[0]+f'\n{detail}\n{math.degrees(value):.2f}°')
        if getattr(self.client,'stage',None)=='scene_capture'and not p.get('sdk_feedback'):
            for label in self.joint_labels:label.setText(label.text().split('\n')[0]+'\n로봇 미사용\n—')
        if p.get('sdk_feedback'):
            feedback=p['sdk_feedback']
            for name,label in zip(JOINTS,self.joint_labels):
                raw = feedback.get('raw',{}).get(name)
                detail = f'RAW {raw}' if raw is not None else 'RAW 미수신'
                label.setText(label.text().split('\n')[0]+f'\n{detail}\n각도 보정 미연결')
        source=p.get('device_source');self.device_state.setText(('MEMORY · 합성 시험'if source=='memory'else'HARDWARE · 실측')+'\n'+('종료 중…'if self.finishing else state))
        for n,timing in p.get('camera_timing',{}).items():
            if timing:
                skew=timing.get('joint_skew_ms');suffix=f' · Δt {skew:.0f}ms'if skew is not None else' · camera receipt'
                self.previews[n].set_camera_status(('FAKE 'if source=='memory'else'REAL ')+n.upper()+f" · 640×480 · {timing.get('received_fps',0)or 0:.1f}FPS · age {timing['age_ms']:.0f}ms"+suffix)
        for key in ('capture_update','snapshot'):
            if row:=progress.get(key):
                self.snapshot_table.append(row);self.update_history_count()
                if row.get('phase') in ('RAW_SAVED','REGISTERED') or row.get('status')=='SAVED':
                    if message:=capture_eligibility_text(row):
                        self.operation_message.setText(message);self.operation_message.show()
        if progress.get('error'):self.request_control=False;self.show_error(progress['error'])
        if self.request_control and state=='OBSERVING':
            self.request_control=False
            if self.isVisible()and self.client.running and not self.finishing and not self.client.cancel_requested and p.get('teleoperation_available')and not p.get('teleop_active')and not progress.get('error'):self.send('teleop_start')
    def event_received(self,event):
        if event['kind']=='log':self.log.appendPlainText(str(event['payload'].get('message',event['payload'])));return
        if event['kind']=='error'or event['kind']=='command_ack'and event['payload'].get('status')=='rejected':
            self.request_control=False
            payload=event['payload'];reason=payload.get('reason')or payload.get('message')or json.dumps(payload,ensure_ascii=False)
            self.snapshot_table.reject(payload.get('command_id'),reason);self.show_error(reason)
    def show_preview(self,camera,raw):
        if camera in self.previews:
            image=ppm_image(raw)
            if not image.isNull():self.previews[camera].setPixmap(QPixmap.fromImage(image))
    def show_error(self,message):self.start_pending=False;self.request_control=False;self.log.appendPlainText(message);self.operation_message.setText(message);self.operation_message.show()
    def ended(self,status):
        self.start_pending=False;self.request_control=False
        self.snapshot_table.finish_pending('연결 종료: 최종 저장·등록 완료를 확인하지 못했습니다. 원본 저장 경로를 확인하세요.')
        if self.finishing and self.settings.calibration_client.active():self.buttons(False);return
        if self.finishing:self.session_label.setText('종료 · 저장된 Snapshot '+str(len(self.rows))+'개 표시\n'+self.session_label.toolTip())
        self.finishing=False;self.state.setText('연결 종료'if status in('completed','cancelled')else'연결 상태 확인 필요');self.last_progress={};self.buttons(False)
        self.teleop_hint.hide();self.capture_hint.hide();self.device_state.setText(self.state.text())
        if status in('completed','cancelled'):self.operation_message.clear();self.operation_message.hide()
        for name,view in self.previews.items():
            view.clear();view.setText('연결 종료');view.set_camera_status('REAL '+name.upper()+' · 연결 종료')
        for label in self.joint_labels:label.setText(label.text().split('\n')[0]+'\n— rad\n—°')
        if not self.materials.save_error:
            self.flush_materials()
    @property
    def rows(self):return self.snapshot_table.rows
    def stop_timers(self):self.client.timer.stop();self.settings.calibration_client.timer.stop()
    def hideEvent(self,event):
        self.start_pending=False;self.request_control=False
        if self.client.running and self.client.stage=='capture_session':self.send('teleop_stop')
        if not self.materials.save_error or self.materials.memo_timer.isActive():
            self.flush_materials()
        super().hideEvent(event)
