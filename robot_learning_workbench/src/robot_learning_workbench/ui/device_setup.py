from scene_contract.naming import numbered_path
"""Basic device choices and an explicit advanced Recipe editor; no SDK in Qt."""
import json
from pathlib import Path
import yaml
from PyQt6.QtCore import QProcess,Qt,QTimer
from PyQt6.QtWidgets import QDialog,QWidget,QVBoxLayout,QHBoxLayout,QFormLayout,QLineEdit,QPushButton,QLabel,QComboBox,QFileDialog,QMessageBox,QInputDialog
from .recipe_editor import RecipeEditor
from .jobs import BackendJob
from .session_client import SessionClient
from .view import add_disclosure


class DeviceSetup(QDialog):
    def __init__(self,workspace,python,modules,parent=None):
        super().__init__(parent);self.workspace=Path(workspace);self.saved_recipe=None;self.dirty=False;self.operation=None;self.inventory={};self.project=None
        self.setWindowTitle('장치 설정');self.resize(610,400);box=QVBoxLayout(self)
        title = QLabel('장치 설정');title.setObjectName('dashboardTitle');box.addWidget(title)
        form=QFormLayout();box.addLayout(form)
        self.configuration=QComboBox();form.addRow('저장 구성',self.configuration);self.configuration.currentIndexChanged.connect(self.select_saved)
        self.name=QLineEdit('SO-101 devices');form.addRow('구성 이름',self.name)
        self.name.textEdited.connect(self.changed)
        self.robot=QComboBox();self.robot.addItem('SO-101 Leader / Follower','so101');self.robot.addItem('카메라만 사용','cameras');form.addRow('Robot',self.robot)
        for key,label in(('leader','Leader'),('follower','Follower'),('side','Side Camera'),('wrist','Wrist Camera')):
            combo=QComboBox();setattr(self,key,combo);form.addRow(label,combo);combo.currentIndexChanged.connect(self.changed)
        self.robot.currentIndexChanged.connect(self.changed)
        self.model_file = QLineEdit()
        self.model_file.setPlaceholderText('Precision 전에 선택할 작업공간 URDF')
        self.model_file.textEdited.connect(self.changed)
        model_row = QHBoxLayout()
        model_row.addWidget(self.model_file)
        choose = QPushButton('URDF 선택')
        choose.clicked.connect(self.choose_model)
        model_row.addWidget(choose)
        form.addRow('로봇 모델', model_row)
        self.set_direct_sight(False)
        self.status=QLabel('장치 검색은 포트를 열거나 모터를 활성화하지 않습니다.');self.status.setWordWrap(True);box.addWidget(self.status)
        advanced_panel = QWidget()
        advanced_box = QVBoxLayout(advanced_panel);advanced_box.setContentsMargins(0,0,0,0)
        self.advanced=RecipeEditor(self, backend_python=python);advanced_box.addWidget(self.advanced,1)
        self.advanced.changed.connect(self.changed)
        advrow=QHBoxLayout();advanced_box.addLayout(advrow)
        for label,fn in(('구성 불러오기',self.load_file),('고급 구성 새 파일 저장',self.save_advanced)):
            button=QPushButton(label);button.clicked.connect(fn);advrow.addWidget(button)
        self.advanced_toggle=add_disclosure(box,advanced_panel,'고급 설정')
        box.setStretchFactor(advanced_panel,1)
        box.addStretch()
        row=QHBoxLayout();box.addLayout(row)
        for label,fn in(('장치 검색',self.search),('저장',self.save_selected),('Precision 관절 보정',self.open_precision),('닫기',self.reject)):
            button=QPushButton(label);button.clicked.connect(fn);row.addWidget(button)
        self.apply_button=QPushButton('선택 구성 적용');self.apply_button.setObjectName('primaryAction')
        self.apply_button.clicked.connect(self.apply_selected);row.insertWidget(2,self.apply_button)
        self.job=BackendJob(python,self);self.job.finished.connect(self.result);self.job.log.connect(self.status.setText)
        self.catalog_job=None
        self.catalog_pending=False
        self.calibration_client=SessionClient(python,modules,self);self.calibration_client.progress.connect(self.calibration_progress);self.calibration_client.error.connect(self.status.setText);self.calibration_client.terminal.connect(lambda state:self.status.setText('Calibration Worker '+state+' · 연결 전에 파일/장치 identity를 다시 검사합니다'))
        self.refresh_configurations()
    def changed(self,*_):
        self.dirty=True
        self.apply_button.setEnabled(False)
    def set_direct_sight(self, enabled):
        self.direct_sight = enabled
        self.setWindowTitle('장치 설정 · 일반 Teleop 직접 시야' if enabled else '장치 설정')
        self.side.setEnabled(not enabled)
        self.wrist.setEnabled(not enabled)
    def showEvent(self,event):
        super().showEvent(event)
        self.request_configurations()

    def refresh_configurations(self):
        from ..robot.registration import catalog_configurations
        existing = {self.configuration.itemData(i):self.configuration.itemData(i,Qt.ItemDataRole.ToolTipRole)
                    for i in range(self.configuration.count())}
        rows = [(path,existing.get(str(path))) for path,_ in catalog_configurations(self.workspace, check_inputs=False)]
        self.show_configurations(rows)

    def request_configurations(self):
        if self.catalog_job is None:
            self.catalog_job=BackendJob(self.job.python,self)
            self.catalog_job.finished.connect(self.configurations_received)
        if self.catalog_job.process.state()!=QProcess.ProcessState.NotRunning:
            self.catalog_pending=True
            return
        self.catalog_pending=False
        self.catalog_job.start('device_configurations',workspace=str(self.workspace))

    def configurations_received(self,response):
        if self.catalog_pending:
            self.request_configurations()
            return
        if response.get('ok'):
            self.show_configurations(response['result']['configurations'])

    def show_configurations(self,rows):
        from .builder_facade import catalog_mapping

        selected=str(self.saved_recipe)if self.saved_recipe else None;self.configuration.blockSignals(True);self.configuration.clear();self.configuration.addItem('저장 구성 선택',None)
        for path,error in rows:
            path=Path(path)
            self.configuration.addItem(path.parent.name+(' · 설정 오류' if error else ''),str(path))
            if error:self.configuration.setItemData(self.configuration.count()-1,error,Qt.ItemDataRole.ToolTipRole)
        if selected and catalog_mapping(selected).get('stage') in ('scene_capture','capture_session'):
            if self.configuration.findData(selected)<0:self.configuration.addItem(Path(selected).stem,selected)
            self.configuration.setCurrentIndex(self.configuration.findData(selected))
        elif selected:
            self.saved_recipe=None
        self.configuration.blockSignals(False)
        self.apply_button.setEnabled(bool(self.saved_recipe and self.saved_recipe.is_file() and not self.dirty))
    def request(self,operation,**arguments):
        from PyQt6.QtCore import QProcess
        if self.job.process.state()!=QProcess.ProcessState.NotRunning:self.status.setText('현재 장치 설정 작업이 끝날 때까지 기다리세요');return
        try:self.operation=operation;self.job.start(operation,**arguments)
        except Exception as error:self.status.setText(str(error))
    def search(self):self.request('session_devices')
    def discovered(self,result):
        self.inventory=result
        for key in('leader','follower','side','wrist'):
            combo=getattr(self,key);current=combo.currentData();combo.blockSignals(True);combo.clear();combo.addItem('선택하세요',None)
            for row in result['serial'if key in('leader','follower')else'cameras']:
                combo.addItem(row['path']+(' · USB '+str(row.get('serial'))if key in('leader','follower')else''),row if key in('leader','follower')else row['path'])
            if current is not None:
                index=combo.findData(current)
                if index<0:combo.addItem(str(current),current);index=combo.count()-1
                combo.setCurrentIndex(index)
            combo.blockSignals(False)
    def choose_model(self):
        path,_ = QFileDialog.getOpenFileName(self,'작업공간 로봇 모델',str(self.workspace),'URDF (*.urdf)')
        if path:
            self.model_file.setText(path)
            self.changed()

    def save_selected(self):
        choices = {k: getattr(self, k).currentData() for k in ('robot', 'leader', 'follower', 'side', 'wrist')}
        choices['direct_sight'] = self.direct_sight
        if self.model_file.text().strip() and choices['robot']=='so101':
            choices['robot_model'] = self.model_file.text().strip()
        self.request('session_device_configure', workspace=str(self.workspace), name=self.name.text(),
                     existing=str(self.saved_recipe) if self.saved_recipe else None, choices=choices)
    def apply_selected(self):
        if self.saved_recipe and not self.dirty:
            self.request('session_device_apply', workspace=str(self.workspace),
                         configuration=str(self.saved_recipe), project=self.project)
    def result(self,response):
        if not response.get('ok'):self.status.setText(response.get('error',{}).get('message','장치 설정 오류'));return
        result=response['result']
        if self.operation=='session_devices':self.discovered(result)
        elif 'path'in result:
            try:
                self.load_recipe(result['path'])
                if self.operation == 'session_device_apply':
                    self.accept()
                else:
                    if self.isVisible():self.request_configurations()
                    self.status.setText('저장됨 · Precision 관절 보정에서 각 로봇의 영점과 양끝을 기록하세요.'
                                        if self.direct_sight else '저장됨 · 이 구성을 사용하려면 선택 구성 적용을 누르세요.')
            except Exception as error:self.status.setText(str(error))
    def select_saved(self):
        if self.configuration.currentData():
            try:self.load_recipe(self.configuration.currentData())
            except Exception as error:self.saved_recipe=None;self.apply_button.setEnabled(False);self.status.setText(str(error))
        else:
            self.saved_recipe=None
            self.apply_button.setEnabled(False)
    def load_file(self):
        file,_=QFileDialog.getOpenFileName(self,'장치 구성 불러오기',str(self.workspace),'YAML (*.yaml *.yml)')
        if file:
            try:self.load_recipe(file)
            except Exception as error:self.status.setText(str(error))
    def load_recipe(self,path):
        path=Path(path).resolve();data=yaml.safe_load(path.read_text())
        if data.get('stage')not in('scene_capture','capture_session'):raise ValueError('Scene Prepare 장치 구성을 선택하세요. Real/Sim은 Scene에서 구성을 복원합니다.')
        for k,v in data['inputs'].items():data['inputs'][k]=str((path.parent/v).resolve())
        specs={key:yaml.safe_load(Path(data['inputs'][key]).read_text())
               for key in ('leader_device_profile','device_profile') if key in data['inputs']}
        cameras = {}
        if 'camera_config' in data['inputs']:
            cameras = yaml.safe_load(Path(data['inputs']['camera_config']).read_text())['cameras']
        elif data['execution'].get('purpose') != 'manual' or data['execution'].get('direct_sight') is not True:
            raise ValueError('촬영에는 Side/Wrist 카메라 구성이 필요합니다')
        self.model_file.setText(data['inputs'].get('robot_model',''))
        self.calibration_ref = data.pop('calibration_set', None)
        self.advanced.text.setPlainText(yaml.safe_dump(data,sort_keys=False,allow_unicode=True));self.saved_recipe=path
        self.name.setText(path.parent.name if path.name=='capture.yaml' else path.stem)
        for key,spec_key in(('leader','leader_device_profile'),('follower','device_profile')):
            combo=getattr(self,key);combo.blockSignals(True);combo.clear()
            if spec_key in data['inputs']:
                spec=specs[spec_key];item={**spec.get('usb_identity',{}),'path':spec['sdk']['port']};combo.addItem(str(item.get('serial')or item['path'])+' · 저장 identity',item)
            else:combo.addItem('사용하지 않음',None)
            combo.blockSignals(False)
        self.robot.setCurrentIndex(0 if specs else 1)
        for name in('side','wrist'):
            combo=getattr(self,name);combo.blockSignals(True);combo.clear();p=cameras.get(name,{}).get('index_or_path');combo.addItem(str(p) if p is not None else '직접 시야',p);combo.blockSignals(False)
        self.status.setText('저장 구성 복원 · '+('Precision/model rad 측정 가능 · 로봇 연결 · Teleop 버튼으로 연결 후 구동'if data['stage']!='scene_capture'else'SDK native / Camera 관측 · model rad 및 제어 권한 없음'))
        if self.calibration_ref:
            self.status.setText(f"보정 {self.calibration_ref['set_id']} · {self.calibration_ref['revision']} · 연결 전 지문 확인")
        self.dirty=False;self.advanced.dirty=False;self.refresh_configurations()
    def save_advanced(self):
        if getattr(self, 'calibration_ref', None):
            self.status.setText('발행된 보정본은 고급 구성으로 복사할 수 없습니다. 선택 구성 적용 또는 Calibration에서 새 보정본 발행을 사용하세요.')
            return
        try:self.request('session_device_save',workspace=str(self.workspace),name=self.name.text(),recipe=self.advanced.data())
        except Exception as error:self.status.setText(str(error))
    def recipe(self):
        if not self.saved_recipe or self.dirty:raise ValueError('장치 구성을 저장한 후 연결하세요')
        data = self.advanced.data()
        if getattr(self, 'calibration_ref', None):
            fields = data['inputs']
            if 'leader_calibration_profile' not in fields:
                fields.pop('leader_device_profile',None)
            if 'calibration_profile' not in fields:
                raise ValueError('촬영을 위해 Follower 관절 보정을 먼저 완료하세요.')
        return data
    def open_precision(self):
        if not self.saved_recipe or self.dirty:
            self.status.setText('먼저 로봇과 포트 구성을 저장하세요.')
            return
        parent = self.parentWidget()
        window = parent.window() if parent else None
        page = getattr(window,'sessions',{}).get('precision')
        if page is None or page.active() or self.calibration_client.active() or self.job.process.state()!=QProcess.ProcessState.NotRunning:
            self.status.setText('진행 중인 작업을 종료하고 Calibration 탭을 선택하세요.')
            return
        path = str(self.saved_recipe)
        def select():
            page.refresh()
            index = page.configuration.findData(path)
            if index < 0:
                page.error('저장 장치 구성을 찾을 수 없습니다.')
                return
            page.configuration.setCurrentIndex(index)
            page.tabs.setCurrentIndex(0)
            window.tabs.setCurrentWidget(page)
        self.reject()
        QTimer.singleShot(0,select)

    def calibration(self):
        try:
            data=self.recipe();role,ok=QInputDialog.getItem(self,'공식 SDK Calibration','개체 선택',['follower','leader'],0,False)
            if not ok:return
            answer=QMessageBox.warning(self,'현장 감독 SDK Calibration','공식 절차는 Torque를 끄고 Homing/Range 레지스터를 기록합니다. 팔을 지지하고 충돌 위험을 제거하세요. 직접 감독하며 수동 자세 이동과 각 SDK 지시에 응답할 준비가 됐습니까? 기존 Calibration은 덮어쓰지 않습니다.',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,QMessageBox.StandardButton.Cancel)
            if answer!=QMessageBox.StandardButton.Yes:return
            key='device_profile'if role=='follower'else'leader_device_profile';file=numbered_path(self.workspace/'devices','sdk_'+role,suffix='.yaml');output=numbered_path(self.workspace/'calibration','sdk_'+role)
            file.parent.mkdir(parents=True,exist_ok=True);file.write_text(yaml.safe_dump({'schema_version':1,'stage':'sdk_calibration','inputs':{'device_profile':data['inputs'][key]},'execution':{'confirm_on_site':True,'timeout_s':600},'output':{'directory':str(output)}}));self.calibration_client.connect_session(file)
        except Exception as error:self.status.setText(str(error))
    def calibration_progress(self,progress):
        prompt=progress.get('calibration_prompt')
        client=self.calibration_client
        if not prompt or not client.running or client.cancel_requested:
            return
        identity=(client.handle['run_id'],prompt['id'])
        if identity==getattr(self,'calibration_prompt_identity',None):
            return
        self.calibration_prompt_identity=identity
        QTimer.singleShot(0,lambda:self.show_calibration_prompt(identity,prompt))

    def show_calibration_prompt(self,identity,prompt):
        client=self.calibration_client
        def current():
            return (client.running and not client.cancel_requested
                    and client.handle['run_id']==identity[0]
                    and self.calibration_prompt_identity==identity)
        if not current():
            return
        response,ok=QInputDialog.getText(self,'공식 SDK · '+prompt['role'],prompt['text'])
        if not current():
            return
        try:
            if ok:
                client.send('calibration_response',{'prompt_id':prompt['id'],'response':response})
            else:
                client.cancel()
        except (OSError, RuntimeError, ValueError) as error:
            self.status.setText(str(error))
    def accept(self):
        if self.calibration_client.active():self.calibration_client.cancel();self.status.setText('Calibration Worker 종료를 기다립니다');return
        super().accept()
    def done(self,result):
        if self.catalog_job is not None:
            self.catalog_job.retire()
            self.catalog_job=None
        super().done(result)
    def reject(self):
        if self.calibration_client.active():self.calibration_client.cancel();self.status.setText('Calibration Worker 종료를 기다립니다');return
        from PyQt6.QtCore import QProcess
        if self.job.process.state()!=QProcess.ProcessState.NotRunning:self.status.setText('현재 장치 설정 작업이 끝날 때까지 기다리세요');return
        super().reject()
    def closeEvent(self,event):
        if self.calibration_client.active():self.calibration_client.cancel();event.ignore();self.status.setText('Calibration Worker 종료를 기다립니다');return
        from PyQt6.QtCore import QProcess
        if self.job.process.state()!=QProcess.ProcessState.NotRunning:event.ignore();self.status.setText('현재 장치 설정 작업이 끝날 때까지 기다리세요');return
        super().closeEvent(event)
