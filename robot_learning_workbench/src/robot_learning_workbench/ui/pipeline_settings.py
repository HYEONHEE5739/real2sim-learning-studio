"""One saved YAML buffer and compact input selectors for pipeline stages."""
from pathlib import Path
import yaml
from PyQt6.QtCore import Qt,pyqtSignal,QProcess
from PyQt6.QtWidgets import QWidget,QVBoxLayout,QGridLayout,QLabel,QPushButton,QLineEdit,QFileDialog,QComboBox,QDialog
from .recipe_editor import RecipeEditorDialog
from .pipeline_scripts import default_script,rebase_paths,with_recipe_guide
from .jobs import BackendJob
from .view import update_scene_revisions


SCENE_STAGES = ('annotation', 'datagen', 'simulation_evaluation', 'real_evaluation')


SELECTORS={
    'annotation':('dataset',),'datagen':('dataset',),
    'train':('dataset','training_config','policy','checkpoint'),
    'simulation_evaluation':('policy',),'offline_validation':('dataset','policy'),
    'hub_download':(),'hub_upload':('artifact',),
    'real_evaluation':('policy','scene','device_profile','calibration_profile','camera_config'),
}
LABELS={'dataset':'입력 Dataset','training_config':'공식 Training JSON','policy':'Policy / Checkpoint','scene':'Scene Package (scene.json)',
        'checkpoint':'Resume Checkpoint · 선택','artifact':'업로드할 Dataset / Policy',
        'device_profile':'Follower 장치 Profile','calibration_profile':'Precision Profile','camera_config':'Camera 설정'}


class PipelineSettings(QWidget):
    changed=pyqtSignal()
    apply_requested=pyqtSignal(object)
    error=pyqtSignal(str)

    def __init__(self,stage,python,workspace,engine,parent=None):
        super().__init__(parent);self.stage=stage;self.python=python;self.workspace=Path(workspace).resolve();self.engine=engine
        self.directory=self.workspace/'scripts'/stage;self.version=0;self.syncing=False;self.invalid_selection=False;self.query_version=None;self.query_operation=None
        box=QVBoxLayout(self);box.setContentsMargins(12,12,12,12);box.addWidget(QLabel('실행 설정'))
        self.scene=None;self.scene_rows=[]
        if stage in SCENE_STAGES:
            self.scene=QComboBox();self.scene.addItem('Scene 선택',None);box.addWidget(self.scene)
            self.scene.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            browse=QPushButton('폴더 선택');box.addWidget(browse);browse.clicked.connect(self.choose_scene);self.scene.currentIndexChanged.connect(self.select_scene)
            box.addWidget(QLabel('Scene 버전 (Revision)'))
            self.revision = QComboBox()
            self.revision.setAccessibleName('Scene 버전 (Revision)')
            self.revision.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.revision.view().setMinimumWidth(400)
            self.revision.currentIndexChanged.connect(self.select_revision)
            box.addWidget(self.revision)
            self.revision_note = QLabel()
            self.revision_note.setWordWrap(True)
            box.addWidget(self.revision_note)
        self.selectors={}
        inputs=QGridLayout();box.addLayout(inputs)
        for index,key in enumerate(SELECTORS[stage]):
            button=QPushButton(LABELS[key]);button.clicked.connect(lambda _,k=key:self.choose_input(k));inputs.addWidget(button,index,0);self.selectors[key]=button
        fields = ()
        if stage in ('hub_download','hub_upload'):
            fields = (('inputs','repo_id','Repo ID'),('inputs','revision','Revision'))
        elif stage in ('simulation_evaluation','real_evaluation'):
            fields = (('execution','task_instruction','작업 문장'),)
        self.form_fields = {}
        for section,key,title in fields:
            box.addWidget(QLabel(title))
            field = QLineEdit()
            field.setAccessibleName(title)
            field.textEdited.connect(lambda text,s=section,k=key:self.edit_field(s,k,text))
            box.addWidget(field)
            self.form_fields[section,key] = field
        self.real_mode = None
        if stage == 'real_evaluation':
            box.addWidget(QLabel('실행 모드'))
            self.real_mode = QComboBox()
            self.real_mode.addItem('관측 · 추론 미리보기', 'observe_only')
            self.real_mode.addItem('실물 자율 구동', 'execute')
            box.addWidget(self.real_mode)
            self.real_mode.currentIndexChanged.connect(self.select_real_mode)
        self.load_button=QPushButton('Recipe 불러오기');box.addWidget(self.load_button);self.load_button.clicked.connect(self.choose_script)
        self.script_path=QLineEdit();self.script_path.setReadOnly(True);self.script_path.setPlaceholderText('아직 저장하지 않은 Script');box.addWidget(self.script_path)
        placement = None
        if stage in ('datagen','simulation_evaluation'):
            from .placement_editor import open_placement
            placement = lambda: open_placement(self, python, self.base())
            button = QPushButton('3D 물체 배치')
            button.clicked.connect(placement)
            box.addWidget(button)
        self.yaml_dialog = RecipeEditorDialog(self, self.save_and_apply, placement=placement)
        self.editor = self.yaml_dialog.editor
        self.editor.text.setPlainText(default_script(stage,self.workspace,engine.currentText()))
        self.yaml_button = QPushButton('YAML 코드 보기')
        self.yaml_button.clicked.connect(self.yaml_dialog.open)
        self.error.connect(self.yaml_dialog.show_error)
        box.addWidget(self.yaml_button)
        box.addStretch()
        self.save_button=QPushButton('저장 및 적용');self.save_button.setObjectName('primaryAction');box.addWidget(self.save_button);self.save_button.clicked.connect(self.save_and_apply)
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
        self.version+=1;self.refresh_labels();self.changed.emit()

    def update(self,fn):
        self.editor.update(fn)

    def select_real_mode(self):
        mode = self.real_mode.currentData()
        if mode is not None:
            try:
                self.update(lambda data: data.setdefault('execution', {}).update(
                    mode=mode, enable_motion=mode == 'execute'))
            except (ValueError, AttributeError, yaml.YAMLError) as error:
                self.error.emit('YAML을 먼저 수정하세요: '+str(error))

    def set_inputs(self,values):
        def edit(data):data.setdefault('inputs',{}).update(values)
        self.update(edit)

    def base(self):return self.editor.path.parent if self.editor.path else self.directory

    def refresh_labels(self):
        try:
            data=self.editor.data()
        except (ValueError,yaml.YAMLError):data={}
        inputs=data.get('inputs',{});inputs=inputs if isinstance(inputs,dict)else{}
        for key,button in self.selectors.items():
            value=inputs.get(key,'');value=value if isinstance(value,str)else''
            missing=bool(value and '://' not in value and not (self.base()/value).exists())
            label=LABELS[key]+(' · '+Path(value).name if value else'')+(' · 누락' if missing else '')
            button.setText(button.fontMetrics().elidedText(label,Qt.TextElideMode.ElideMiddle,183));button.setToolTip(value)
        for (section,key),field in self.form_fields.items():
            group = data.get(section,{})
            value = group.get(key,'') if isinstance(group,dict) else ''
            if isinstance(value,str) and field.text()!=value:
                field.setText(value)
        if self.real_mode is not None:
            execution = data.get('execution', {})
            mode = execution.get('mode', 'observe_only') if isinstance(execution, dict) else None
            blocked = self.real_mode.blockSignals(True)
            try:
                self.real_mode.setCurrentIndex(self.real_mode.findData(mode))
            finally:
                self.real_mode.blockSignals(blocked)
        if self.scene is None:return
        engine=data.get('engine')
        if self.stage != 'real_evaluation':
            blocked=self.engine.blockSignals(True)
            try:self.engine.setCurrentIndex(self.engine.findText(engine)if isinstance(engine,str)else-1)
            finally:self.engine.blockSignals(blocked)
        value=inputs.get('scene');path=str((self.base()/value).resolve())if isinstance(value,str)and value else None
        exact = next((row for row in self.scene_rows if path and path in (row['scene'], row.get('previous_scene'))), None)
        project = exact['project'] if exact else path
        index = self.scene.findData(project) if project else 0
        blocked=self.scene.blockSignals(True)
        try:
            name=Path(path).parent.name if path and Path(path).name=='scene.json'else Path(path).name if path else''
            self.scene.setItemText(0,('외부 Scene · ' if Path(path).is_file() else 'Scene 누락 · ')+name if path and index <= 0 else'Scene 선택')
            self.scene.setItemData(0,path if index <= 0 else None,Qt.ItemDataRole.ToolTipRole)
            self.scene.setCurrentIndex(max(0, index))
        finally:self.scene.blockSignals(blocked)
        requested = inputs.get('scene_revision') or (exact['revision'] if exact else None)
        update_scene_revisions(self.revision, self.revision_note,
            [row for row in self.scene_rows if row['project'] == project],
            requested if isinstance(requested, str) else None, engine)

    def set_busy(self,busy):
        self.setEnabled(not busy);self.engine.setEnabled(not busy)
        self.yaml_dialog.set_busy(busy)

    def showEvent(self,event):
        super().showEvent(event)
        if self.scene is not None and self.isEnabled()and self.query.process.state()==QProcess.ProcessState.NotRunning:
            self.query_operation='scenes';self.query_version=self.version;self.query.start('pipeline_scenes',workspace=str(self.workspace))

    def engine_changed(self,*_):
        if self.syncing or self.stage not in ('annotation','datagen','simulation_evaluation'):return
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
            self.use_revision(rows[-1])

    def selected_revision(self):
        return next((row for row in self.scene_rows if row['project'] == self.scene.currentData()
                     and row['revision'] == self.revision.currentData()), None)

    def select_revision(self, *_):
        if row := self.selected_revision():
            self.use_revision(row)

    def set_engine_config(self, inputs, row, engine):
        key = 'isaac' if engine == 'isaaclab' else engine
        config = row['engine_config'].get(key)
        if config and self.stage not in ('datagen', 'real_evaluation'):
            inputs['engine_config'] = config
        else:
            inputs.pop('engine_config', None)

    def use_revision(self, row):
        if self.stage != 'real_evaluation' and self.engine.currentText() not in ('mujoco', 'isaaclab'):
            self.refresh_labels()
            self.error.emit('YAML의 engine을 mujoco 또는 isaaclab으로 지정하세요.')
            return
        def edit(data):
            inputs = data.setdefault('inputs', {})
            inputs.update(scene=row['project'], scene_revision=row['revision'])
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
        rows = response['result']['scenes']
        self.scene_rows = [row for row in self.scene_rows if row['project'] != project] + rows
        self.load_scene_options()
        if select and version == self.version and self.isEnabled():
            if rows:
                self.use_revision(rows[-1])
            else:
                self.error.emit('등록된 실행 Scene을 찾지 못했습니다.')

    def choose_input(self,key):
        from .paths import input_directory
        if self.query.process.state()!=QProcess.ProcessState.NotRunning:self.error.emit('입력 목록을 읽은 뒤 다시 선택하세요.');return
        if key=='dataset'and self.stage in ('annotation','datagen'):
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
            if key=='dataset'and self.stage in ('annotation','datagen'):
                def edit(data):
                    data.setdefault('inputs',{}).update(dataset=value,scene='');data['inputs'].pop('engine_config',None)
                    data['inputs'].pop('scene_revision',None)
                self.update(edit)
            elif key == 'scene':
                row = next((row for row in self.scene_rows if row['scene'] == str(Path(value).resolve())), None)
                if row:
                    self.use_revision(row)
                else:
                    self.change_scene_path(value)
            else:self.set_inputs({key:value})
        except Exception as error:self.error.emit('YAML을 먼저 수정하세요: '+str(error));return
        if key=='dataset'and self.stage in ('annotation','datagen'):
            self.query_version=self.version;self.query_operation='dataset';self.query.start('pipeline_dataset',workspace=str(self.workspace),path=value,stage=self.stage)

    def received(self,response):
        if not response.get('ok'):self.error.emit(response.get('error',{}).get('message','입력 조회 실패'));return
        data=response['result']
        if self.query_operation=='scenes':
            self.scene_rows = [row for row in self.scene_rows
                               if not Path(row['project']).is_relative_to(self.workspace / 'scenes')]
            paths = {row['project'] for row in data['scenes']}
            self.scene_rows = [row for row in self.scene_rows if row['project'] not in paths] + data['scenes']
            self.load_scene_options();return
        if self.query_version!=self.version:return
        self.update(lambda doc:(doc.__setitem__('engine',data['engine']),doc.setdefault('inputs',{}).update(data['inputs'])))
        self.request_task()

    def request_task(self):
        if self.stage not in ('annotation','datagen','simulation_evaluation'):return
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
        data=self.editor.data();role='success' if self.stage=='simulation_evaluation' else 'acceptance'
        current=data.get('functions',{});params=current.get(role,{}).get('params',{})
        default_name={'annotation':'pick_place.annotation','datagen':'pick_place.v8_datagen',
                      'simulation_evaluation':'pick_place.v8_evaluation'}[self.stage]
        blank=not current or (set(current)=={role} and current[role].get('function')==default_name
                              and params=={'object':'','target':''})
        if not blank:return
        def edit(doc):
            doc['functions']=result['functions']
            if self.stage=='simulation_evaluation' and not doc.setdefault('execution',{}).get('task_instruction'):
                doc['execution']['task_instruction']=result['instruction']
        self.update(edit)

    def choose_script(self):
        self.directory.mkdir(parents=True,exist_ok=True)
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
        except Exception:
            self.invalid_selection=True;self.changed.emit();raise
        self.invalid_selection=False
        self.editor.load(path, text=with_recipe_guide(self.stage, text))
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
            if mode not in ('observe_only', 'execute') or execution.get('enable_motion', False) is not (mode == 'execute'):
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
            parent = dialog or (self.yaml_dialog if self.yaml_dialog.isVisible() else self)
            target,_=QFileDialog.getSaveFileName(parent,'Script 저장 및 적용',str(self.editor.path or self.directory/(self.stage+'.yaml')),'YAML (*.yaml *.yml)')
            if not target:return
            path=Path(target).resolve()
            if not path.suffix:path=path.with_suffix('.yaml')
            if path.suffix.lower()not in('.yaml','.yml'):raise ValueError('YAML 파일로 저장하세요.')
            if any(path.is_relative_to(self.workspace/name)for name in ('scenes','devices','runtime','.assets')):raise ValueError('Script는 자산 폴더 대신 scripts에 저장하세요.')
            row = self.selected_revision() if self.scene is not None else None
            inputs = data.get('inputs', {})
            pin = row and isinstance(inputs.get('scene'), str) and inputs['scene'] and not inputs.get('scene_revision') and (
                str((self.base()/inputs['scene']).resolve()) in (row['project'], row['scene'], row.get('previous_scene')))
            if pin:
                inputs['scene_revision'] = row['revision']
                if str((self.base()/inputs['scene']).resolve()) == row['project']:
                    self.set_engine_config(inputs, row, data.get('engine'))
            if path.parent != self.base() or pin:
                rebased = rebase_paths(data, self.base())
                if rebased != self.editor.data():
                    self.editor.set_data(rebased)
            self.editor.save(path);self.invalid_selection=False;self.script_path.setText(path.name);self.script_path.setToolTip(str(path))
            if self.yaml_dialog.isVisible():self.yaml_dialog.accept()
            self.apply_requested.emit(path)
            return True
        except Exception as error:
            self.changed.emit();self.error.emit(str(error))
            if dialog is not None:raise
        return False
