"""Scene-name selection and one saved YAML buffer for Live Source collection."""
from pathlib import Path
import json,yaml
from PyQt6.QtCore import Qt,pyqtSignal,QTimer
from PyQt6.QtWidgets import QPushButton,QFileDialog,QCheckBox
from .recipe_editor import RecipeEditorDialog
from .pipeline_scripts import default_script, rebase_paths, with_recipe_guide
from .pipeline_settings import RecipeSettingsPanel
from .jobs import BackendJob
from .builder_facade import scene_project_record
from ..recipe_editing import declared_scene_selection, replace_recipe_scalar
from .view import update_scene_revisions


class SourceSettings(RecipeSettingsPanel):
    apply_requested=pyqtSignal(object)
    changed=pyqtSignal()
    error=pyqtSignal(str)

    def __init__(self,python,workspace,engine,parent=None):
        super().__init__(parent, script_placeholder='아직 저장하지 않은 Source Script')
        self.workspace=Path(workspace);self.engine=engine;self.syncing=False
        self.directory=self.workspace/'scripts/source'
        self.revision_rows = []
        self.scene_pin = (None, None)
        self.add_scene_inputs()
        self.add_calibration_inputs()
        self.task_text = self.text_input('작업 문장')
        self.task_text.setPlaceholderText('single_task')
        self.task_text.textEdited.connect(lambda text:self.update_choice('single_task',text))
        self.joint_correction=QCheckBox('Real/Sim 보정 캘리브레이션 사용')
        self.joint_correction.setToolTip('실시간 Leader 입력에 선택한 Scene의 Follower 보정을 한 번 적용합니다. 기록 재생에는 다시 적용하지 않습니다.')
        self.joint_correction.setChecked(True);self.inputs_box.addWidget(self.joint_correction)
        self.joint_correction.toggled.connect(lambda enabled:self.update_choice('device_effective_enabled',enabled))
        from .placement_editor import open_placement
        placement = lambda: open_placement(self, python, self.editor.path.parent if self.editor.path else self.directory)
        self.yaml_dialog = RecipeEditorDialog(self, self.save_and_apply, placement=placement, backend_python=python)
        self.editor = self.yaml_dialog.editor
        self.placement_button = QPushButton('3D 물체 배치')
        self.placement_button.clicked.connect(placement)
        self.add_tool(self.placement_button)
        self.yaml_button = QPushButton('YAML 코드 보기')
        self.yaml_button.clicked.connect(self.yaml_dialog.open)
        self.error.connect(self.yaml_dialog.show_error)
        self.add_tool(self.yaml_button)
        self.scene.currentIndexChanged.connect(self.select_scene)
        self.revision.currentIndexChanged.connect(self.select_revision)
        self.open_scene.clicked.connect(self.choose_scene);self.load_button.clicked.connect(self.choose_script);self.save_button.clicked.connect(self.save_and_apply)
        self.editor.changed.connect(self.changed);self.engine.currentTextChanged.connect(self.select_engine)
        self.editor.changed.connect(self.sync_execution_fields)
        self.editor.text.setPlainText(self.default_script())
        self.catalog=BackendJob(python,self);self.catalog.finished.connect(self.scenes_loaded)
        self.scene_watch = QTimer(self)
        self.scene_watch.setInterval(1000)
        self.scene_watch.timeout.connect(self.check_scene)
        self.scene_watch.start()
        self.catalog.start('source_scenes',workspace=str(self.workspace),include_revisions=True)

    def showEvent(self,event):
        super().showEvent(event)
        from PyQt6.QtCore import QProcess
        if hasattr(self,'catalog')and self.editor.isEnabled()and self.catalog.process.state()==QProcess.ProcessState.NotRunning:self.catalog.start('source_scenes',workspace=str(self.workspace),include_revisions=True)

    def default_script(self):
        return default_script('source', self.workspace, self.engine.currentText())


    def set_busy(self,busy):
        for widget in(self.scene,self.open_scene,self.revision,self.task_text,self.joint_correction,self.load_button,self.save_button,self.yaml_button,self.placement_button,self.engine):widget.setEnabled(not busy)
        self.calibration_choices['calibration_configuration'].setEnabled(not busy)
        self.calibration_choices['p2_configuration'].setEnabled(
            not busy and bool(self.calibration_choices['calibration_configuration'].currentData()))
        self.yaml_dialog.set_busy(busy)

    def check_scene(self):
        if not self.isVisible() or not self.load_button.isEnabled():
            return
        self.check_script()
        if not self.load_button.isEnabled():
            return
        project, revision = self.scene_pin
        if not project:
            return
        old = self.revision_rows
        self.revision_rows = [r for r in old if Path(r['scene']).is_file()]
        if self.revision_rows != old or (self.scene.currentData() and not (Path(project)/'project.yaml').is_file()):
            self.sync_execution_fields()
            self.changed.emit()

    def scenes_loaded(self,response):
        if not response.get('ok'):self.error.emit(response.get('error',{}).get('message','Scene 목록을 읽지 못했습니다.'));return
        self.calibration_options = response['result'].get('calibration_options', [])
        selected=self.scene.currentData();rows=response['result']['scenes'];self.scene.blockSignals(True);self.scene.clear();self.scene.addItem('Scene 선택',None)
        self.revision_rows = [row for row in self.revision_rows
                              if not Path(row['project']).is_relative_to(self.workspace.resolve() / 'scenes')]
        self.revision_rows.extend(response['result'].get('revisions', ()))
        self.revision_rows = [row for row in self.revision_rows if Path(row['scene']).is_file()]
        for row in rows:self.scene.addItem(row['name'],row['project']);self.scene.setItemData(self.scene.count()-1,row['project'],Qt.ItemDataRole.ToolTipRole)
        index=self.scene.findData(selected)
        if selected and index<0 and (Path(selected)/'project.yaml').is_file():
            if scene_project_record(selected):
                self.scene.addItem(Path(selected).name,selected);index=self.scene.count()-1
        self.scene.setCurrentIndex(max(index,0));self.scene.blockSignals(False)
        previous = self.scene_pin[1]
        self.sync_execution_fields()
        if selected and (index <= 0 or (previous and not any(
                row['project'] == selected and row['revision'] == previous for row in self.revision_rows))):
            self.changed.emit()

    def choose_scene(self):
        path=QFileDialog.getExistingDirectory(self,'Scene 최상위 폴더 선택',str(self.workspace/'scenes'))
        if not path:return
        if not(Path(path)/'project.yaml').is_file():self.error.emit('project.yaml이 있는 Scene 최상위 폴더를 선택하세요.');return
        try:
            self.refresh_project_revisions(path)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.error.emit(str(error))
            return
        index=self.scene.findData(path)
        if index<0:self.scene.addItem(Path(path).name,path);index=self.scene.count()-1
        self.scene.setCurrentIndex(index)
        self.sync_execution_fields()

    def refresh_project_revisions(self, path):
        from .pipeline_inputs import scenes
        rows = scenes(self.workspace, project_path=path)['scenes']
        self.revision_rows = [row for row in self.revision_rows if row['project'] != path] + rows

    def select_scene(self,*_):
        if self.syncing:return
        path=self.scene.currentData()
        revisions = [row for row in self.revision_rows if row['project'] == path]
        self.update_choice('scene',path or'')
        self.update_choice('scene_revision', revisions[-1].get('last_registered', revisions[-1]['revision']) if revisions else '')

    def select_revision(self, *_):
        revision = self.revision.currentData()
        if not self.syncing and revision:
            value = self.editor.data().get('inputs', {}).get('scene')
            if isinstance(value, str) and Path(value).name == 'scene.json' and self.scene.currentData():
                self.update_choice('scene', self.scene.currentData())
            self.update_choice('scene_revision', revision)

    def select_engine(self,*_):
        if not self.syncing:self.update_choice('engine',self.engine.currentText())

    def update_choice(self,key,value):
        try:
            section = {'scene':'inputs','scene_revision':'inputs','single_task':'execution','device_effective_enabled':'execution'}.get(key)
            self.editor.text.setPlainText(replace_recipe_scalar(self.editor.text.toPlainText(), section, key, value))
        except Exception as error:self.changed.emit();self.error.emit('YAML 편집 내용을 먼저 수정하세요: '+str(error))

    def sync_execution_fields(self):
        try:
            data = self.editor.data()
            execution = data.get('execution',{})
            text = execution.get('single_task','')
            enabled = execution.get('device_effective_enabled', True)
        except (ValueError,yaml.YAMLError,AttributeError):
            return
        if isinstance(text,str) and self.task_text.text()!=text:
            self.task_text.setText(text)
        self.field_state(self.task_text, 'ready' if isinstance(text, str) and text.strip()
                         else 'missing' if 'single_task' in execution else 'optional')
        self.task_text.setToolTip(text if isinstance(text, str) else '')
        if type(enabled) is bool:
            blocked = self.joint_correction.blockSignals(True)
            self.joint_correction.setChecked(enabled)
            self.joint_correction.blockSignals(blocked)
        self.sync_scene(data)

    def sync_scene(self, data):
        self.syncing=True
        try:
            engine = data.get('engine', 'mujoco')
            self.engine.setCurrentIndex(self.engine.findText(engine) if isinstance(engine, str) else -1)
            inputs = data.get('inputs')
            inputs = inputs if isinstance(inputs, dict) else {}
            self.sync_calibration(inputs, self.editor.data().get("execution", {}))
            self.joint_correction.setVisible(not inputs.get('calibration_configuration'))
            base = self.editor.path.parent if self.editor.path else self.directory
            declared, path, requested = declared_scene_selection(inputs, base, self.revision_rows)
            if path and not (Path(path)/'project.yaml').is_file():
                index=-1
            else:
                index=self.scene.findData(path)
            if path and index<0:
                record=scene_project_record(path)
                if isinstance(record.get('name'),str):
                    self.scene.addItem(record['name'],path);index=self.scene.count()-1
            self.scene.setCurrentIndex(max(index,0))
            fallback = Path(declared).name if declared and index <= 0 else 'Scene 선택'
            self.scene.setItemText(0, fallback)
            rows = [row for row in self.revision_rows if row['project'] == path]
            previous = self.scene_pin[1] if self.scene_pin[0] == path else None
            row = update_scene_revisions(self.revision, self.revision_note, rows,
                                   requested if isinstance(requested, str) else None, self.engine.currentText(), previous=previous)
            self.scene_pin = (path, self.revision.currentData())
            execution = data.get('execution')
            self.scene_states(declared, row, required=True, requested=requested, engine=engine,
                              inputs=inputs, execution=execution if isinstance(execution,dict) else {})
        finally:self.syncing=False

    def sync_script(self,data):
        self.sync_scene(data)
        self.script_path.setText(self.editor.path.name if self.editor.path else'');self.script_path.setToolTip(str(self.editor.path or''))

    def choose_script(self):
        path,_=QFileDialog.getOpenFileName(self,'저장된 Source Script',str(self.directory),'YAML Script (*.yaml *.yml)')
        if path:
            try:self.load_script(path)
            except Exception as error:self.changed.emit();self.error.emit(str(error))

    def load_script(self,path):
        text = Path(path).read_text(encoding='utf-8-sig')
        data = yaml.safe_load(text)
        if not isinstance(data,dict)or data.get('stage')!='source':raise ValueError('Source YAML Script를 선택하세요.')
        if 'source_dataset'in data.get('inputs',{}):raise ValueError('Source Demo는 Leader 수집 전용입니다. 저장 자료는 Data Curation에서 재생하세요.')
        value = data.get('inputs', {}).get('scene')
        if isinstance(value, str) and value:
            project = (Path(path).resolve().parent / value).resolve()
            if (project / 'project.yaml').is_file():
                self.refresh_project_revisions(str(project))
        self.scene_pin = (None, None)
        self.editor.load(path, text=with_recipe_guide('source', text))
        self.reload_reason = ''
        self.sync_script(data)
        self.apply_requested.emit(self.editor.path)

    def save_and_apply(self, *, dialog=None):
        try:
            data=self.editor.data()
            if data.get('stage')!='source':raise ValueError('stage: source를 유지하세요.')
            if 'source_dataset'in data.get('inputs',{}):raise ValueError('저장 Target Stream 대신 Scene을 선택하세요. 재생은 Data Curation을 사용하세요.')
            target = self.choose_script_target('source', dialog)
            if not target:return
            base = self.editor.path.parent if self.editor.path else self.directory
            value = data.get('inputs', {}).get('scene')
            if isinstance(value, str) and value and self.revision.currentData():
                resolved = str((base / value).resolve())
                if (resolved == self.scene.currentData() or any(
                        resolved == row['scene'] and row['revision'] == self.revision.currentData()
                        for row in self.revision_rows)) and not data['inputs'].get('scene_revision'):
                    self.update_choice('scene_revision', self.revision.currentData())
                    data = self.editor.data()
            self.bind_script_inputs(data, base)
            if target.parent != base:
                rebase_paths(data, base)
            if data != self.editor.data():
                self.editor.set_data(data)
            self.editor.save(target);self.reload_reason='';self.sync_script(data)
            if self.yaml_dialog.isVisible():self.yaml_dialog.accept()
            self.apply_requested.emit(self.editor.path)
            return True
        except Exception as error:
            self.changed.emit();self.error.emit(str(error))
            if dialog is not None:raise
        return False
