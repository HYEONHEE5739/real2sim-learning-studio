"""Scene-name selection and one saved YAML buffer for Live Source collection."""
from pathlib import Path
import json,yaml
from PyQt6.QtCore import Qt,pyqtSignal,QTimer
from PyQt6.QtWidgets import QPushButton,QFileDialog,QCheckBox
from .recipe_editor import RecipeEditorDialog
from .pipeline_scripts import recipe_draft
from .pipeline_settings import RecipeSettingsPanel
from .jobs import BackendJob
from .builder_facade import scene_project_record
from ..recipe_editing import declared_scene_selection, replace_recipe_scalar
from .view import update_scene_revisions


_SOURCE_RECIPE_INTRO = """# Source Demo 사용 안내
#
# 처음 기록하기
# 화면에서 엔진과 Scene을 선택하고 작업 문장을 입력합니다.
# 저장 및 적용 → 데모 기록 시작 → Leader로 Sim 로봇 조작 → 저장 / 다음.
# 다시 찍으려면 폐기 / 다시를 누릅니다. 실제 Follower에는 명령을 보내지 않습니다.
#
# 설정을 바꿀 때
# engine은 mujoco 또는 isaaclab입니다. inputs.scene은 Scene 프로젝트 폴더입니다.
# inputs.scene_revision에는 저장 시 선택한 Scene 버전이 기록됩니다.
# single_task에는 "빨간 블록을 컵에 넣으세요."처럼 데모에서 할 작업을 적습니다.
# num_episodes는 이번 실행에서 추가로 저장할 데모 수입니다. env_num은 1로 둡니다.
# episode_time_s는 데모 하나의 최대 시간(초), reset_time_s는 저장·폐기 뒤 대기 시간(초)입니다.
# device_effective_enabled가 true이면 사용 가능한 관절 보정을 Sim 입력에 적용합니다.
#
# 결과 저장과 이어 기록
# 처음에는 자동으로 지정된 새 output.directory와 resume: false를 사용합니다.
# 같은 Scene과 엔진으로 호환되는 기존 데모에 추가할 때만, 그 데모 폴더와 resume: true를 지정합니다.
"""
_LEGACY_SOURCE_RECIPE_GUIDE = _SOURCE_RECIPE_INTRO + (
    '# schema_version, stage, objects, functions는 기본값으로 둡니다.\n\n'
)
SOURCE_RECIPE_GUIDE = _SOURCE_RECIPE_INTRO + """# schema_version과 stage는 기본값을 유지합니다.
#
# 물체 선택
# 선택한 Revision의 실행 패키지(보통 exports/<revision>/)에서 scene.json을 엽니다.
# role이 task_object인 항목의 ID를 아래 objects에 그대로 씁니다.
# colorblock-pickplace의 예시는 red_block, green_block, blue_block입니다.
# Model Library의 이름이나 작업 문장(single_task)에는 생성 목록을 지정하는 효과가 없습니다.
# spawn이 recipe인 물체는 이 목록에 넣었을 때 생성됩니다.
# desk, paper, cup_1, cup_2처럼 환경에 기본 배치된 물체는 Scene 정의대로 들어옵니다.
# task_object는 생성 여부와 별개로 Curation에서 분석할 작업 대상을 지정합니다.
# 이 값을 명시하면 true인 물체만 작업 대상입니다. 전부 생략하면 이 목록 전체가 대상입니다.
#
# 배치 함수 (objects 안의 placement.function)
# placement.fixed_xy          같은 위치에서 반복 수집할 때. xy_m: [x, y] 필수.
# placement.random_xy         지지면 위 시작 위치를 에피소드마다 바꿀 때. xy_m은 생략.
# 위 두 함수는 지지면과 물체의 박스 치수로 높이를 계산하고 3 mm 여유를 둡니다.
# support는 scene.json의 supports ID, frame은 해당 support의 placement_frame_id입니다.
# placement.contact_fixed_xy  실제 충돌면을 기준으로 지정한 xy_m에 놓을 때.
# placement.contact_random_xy 실제 충돌면을 기준으로 지지면 안의 위치를 무작위로 고를 때.
# contact 함수는 region_xy_m이 있는 볼록 평면 support와 지원되는 충돌 형상이 필요합니다.
# 3D 물체 배치 버튼에서 지지면을 선택하고 위치를 옮기면 fixed_xy/random_xy를 작성합니다.
# rules: collision_contact가 있으면 기존 3 mm 여유 대신 실제 충돌면에 닿도록 배치합니다.
# min_center_distance_m: 0.05를 각 블록에 설정하면 지지면 위 중심 간 직선거리가 최소 50 mm입니다.
# 작업판을 고르면 support와 함께 surface_object에 작업판 ID가 기록됩니다.
# Random Area의 bounds_m은 해당 frame에서 [[x_min, y_min], [x_max, y_max]]입니다.
# yaw_rad는 frame의 로컬 Z축 기준 각도(rad)입니다. 0이면 frame 축에 맞춰 놓습니다.
# placement.random_workspace  작업판 안에서만 무작위로 놓을 때. workspace는 작업판 ID,
# frame은 작업판의 frame_id입니다. 평행한 박스 충돌면의 작업판·지지면을 사용합니다.
# 메시 지지면·작업판을 쓰는 refit_001-isaac-mujoco에서는 아래 fixed_xy 예제를 사용합니다.
# xy_m은 선택한 frame의 X/Y 좌표(m)입니다. random_workspace의 yaw_rad는 rad,
# separation_m은 물체 표면 간격(m)입니다.
#
# 예제 · colorblock-pickplace / refit_001-isaac-mujoco의 빨간 블록
# 아래쪽의 objects: {}를 다음 예제의 주석 표시를 떼고 붙인 YAML로 교체하세요.
# objects:
#   red_block:
#     placement:
#       function: placement.fixed_xy
#       params:
#         frame: world
#         support: desk
#         xy_m: [-0.019, -0.264]
#
# functions는 추가 측정·기록용입니다. 기본 수집에는 functions: {}를 사용합니다.
# 등록된 Source용 Tracker는 functions.signals 아래, 측정 함수는 functions.metrics에 둡니다.
# 기본 제공 pick_place.* 판정 함수는 지원하는 Annotation·DataGen·Sim 평가 단계에서 사용합니다.

"""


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
        self.joint_correction=QCheckBox('Sim 관절 보정 사용')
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
        data = recipe_draft('source', self.workspace, self.engine.currentText())
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        return SOURCE_RECIPE_GUIDE + text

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
            self.sync_calibration(inputs)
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
        if text.startswith(_LEGACY_SOURCE_RECIPE_GUIDE):
            text = SOURCE_RECIPE_GUIDE + text[len(_LEGACY_SOURCE_RECIPE_GUIDE):]
        elif not text.startswith('# Source Demo 사용 안내\n'):
            text = SOURCE_RECIPE_GUIDE + text
        self.scene_pin = (None, None)
        self.editor.load(path, text=text)
        self.reload_reason = ''
        self.sync_script(data)
        self.apply_requested.emit(self.editor.path)

    def save_and_apply(self, *, dialog=None):
        try:
            data=self.editor.data()
            if data.get('stage')!='source':raise ValueError('stage: source를 유지하세요.')
            if 'source_dataset'in data.get('inputs',{}):raise ValueError('저장 Target Stream 대신 Scene을 선택하세요. 재생은 Data Curation을 사용하세요.')
            initial=self.editor.path or self.directory/'source.yaml'
            parent = dialog or (self.yaml_dialog if self.yaml_dialog.isVisible() else self)
            path,_=QFileDialog.getSaveFileName(parent,'Source Script 저장 및 적용',str(initial),'YAML Script (*.yaml *.yml)')
            if not path:return
            target=Path(path)
            if not target.suffix:target=target.with_suffix('.yaml')
            if target.suffix.lower()not in('.yaml','.yml'):raise ValueError('Source Script는 .yaml 또는 .yml로 저장하세요.')
            if any(target.resolve().is_relative_to(self.workspace/name)for name in('scenes','devices','runtime','.assets')):raise ValueError('Scene·장치·Runtime 자료 대신 scripts/source 폴더에 저장하세요.')
            value = data.get('inputs', {}).get('scene')
            if isinstance(value, str) and value and self.revision.currentData():
                base = self.editor.path.parent if self.editor.path else self.directory
                resolved = str((base / value).resolve())
                if (resolved == self.scene.currentData() or any(
                        resolved in (row['scene'], row.get('previous_scene')) and row['revision'] == self.revision.currentData()
                        for row in self.revision_rows)) and not data['inputs'].get('scene_revision'):
                    self.update_choice('scene_revision', self.revision.currentData())
                    data = self.editor.data()
                if not Path(value).is_absolute() and target.resolve().parent != base:
                    self.update_choice('scene', str((base / value).resolve()))
                    data = self.editor.data()
            base = self.editor.path.parent if self.editor.path else self.directory
            self.bind_script_inputs(data, base)
            if data.get('execution', {}).get('resume') and target.resolve().parent != base:
                data['output']['directory'] = str((base/data['output']['directory']).resolve())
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
