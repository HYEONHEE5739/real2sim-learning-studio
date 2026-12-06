"""YAML edits and the compact Scene/engine selectors describe the same draft."""
import pytest
from test_pipeline_scripts import qt


def test_source_and_followup_use_project_revision_selector_and_save_explicit_pin(tmp_path):
    qt('''
from pathlib import Path
import sys,yaml
from PyQt6.QtWidgets import QApplication,QComboBox,QFileDialog
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.source_settings import SourceSettings
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings
app=QApplication([]);workspace=Path(sys.argv[1]);root=workspace/'scenes/project';project=str(root)
BackendJob.start=lambda *a,**kw:None
rows=[dict(project=project,name='Work Bench',revision=rev,scene=str(root/path/'scene.json'),
           engines=engines,engine_config={key:str(root/(rev+'-'+key+'.json')) for key in engines})
      for rev,path,engines in [('old','scratch/agent/a/exports/old',['mujoco']),
                               ('new','exports/new',['mujoco','isaac'])]]
for stage in ('source','datagen','real_evaluation'):
 engine=QComboBox();engine.addItems(['isaaclab','mujoco'])
 if stage=='source':
    settings=SourceSettings('/no/worker',workspace,engine)
    settings.scenes_loaded({'ok':True,'result':{'scenes':[{'name':'Work Bench','project':project}],'revisions':rows}})
 else:
    settings=PipelineSettings(stage,'/no/worker',workspace,engine)
    settings.query_operation='scenes';settings.received({'ok':True,'result':{'scenes':rows}})
 settings.scene.setCurrentIndex(1)
 assert settings.revision.currentData()=='new'
 assert settings.revision.currentText()=='new · MuJoCo / Isaac'
 settings.revision.setCurrentIndex(1)
 assert settings.revision.currentData()=='old'
 if stage!='real_evaluation':
    assert 'Isaac 실행 준비 안 됨' in settings.revision_note.text()
    engine.setCurrentText('mujoco')
    assert settings.revision_note.text()=='MuJoCo'
 target=workspace/'saved'/f'{stage}.yaml';calls=[];settings.apply_requested.connect(calls.append)
 QFileDialog.getSaveFileName=lambda *a,**kw:(str(target),'')
 settings.save_and_apply()
 data=yaml.safe_load(target.read_text())
 assert calls==[target] and data['inputs']['scene']==project and data['inputs']['scene_revision']=='old'
 settings.close()
''',tmp_path)


@pytest.mark.parametrize('stage',['annotation','datagen','simulation_evaluation'])
def test_yaml_engine_edit_then_scene_selection_uses_the_edited_engine(tmp_path,stage):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1])
p=WorkflowPage(STAGE,'/no/worker','modules');s=p.settings
row={'name':'Scene','revision':'r1','project':str(root/'project'),'scene':str(root/'project/export/scene.json'),
     'engines':['isaac','mujoco'],'engine_config':{'isaac':str(root/'isaac.json'),'mujoco':str(root/'mujoco.json')}}
s.query_operation='scenes';s.received({'ok':True,'result':{'scenes':[row]}})
for engine,key in (('isaaclab','isaac'),('mujoco','mujoco')):
 text=p.editor.text.toPlainText().replace('engine: '+p.engine.currentText(),'engine: '+engine)
 text+='\\n# Preserve typed comments and formatting\\n'
 version=s.version;p.ready={'old':'plan'};p.editor.text.setPlainText(text)
 assert p.engine.currentText()==engine,(engine,p.engine.currentText())
 assert p.editor.text.toPlainText()==text and s.version==version+1
 assert p.ready is None and p.editor.dirty and not p.start_button.isEnabled()
 s.scene.setCurrentIndex(0);s.scene.setCurrentIndex(1)
 inputs=p.editor.data()['inputs']
 if p.stage=='datagen':
  assert 'engine_config' not in inputs  # Annotation supplies the actual physics.
 else:
  assert inputs['engine_config']==row['engine_config'][key]
 assert p.editor.data()['engine']==engine
assert not any(n in sys.modules for n in ('mujoco','isaaclab','torch','serial'))
p.timer.stop();p.close()
'''.replace('STAGE',repr(stage)),tmp_path)


def test_yaml_scene_changes_show_exact_revision_or_external_path_without_rewriting(tmp_path):
    qt('''
import sys,yaml
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('datagen','/no/worker','modules');s=p.settings
script=root/'script.yaml';script.write_text(yaml.safe_dump(p.editor.data()));p.editor.load(script)
rows=[{'name':'Scene','revision':rev,'project':str(root/'project'),'scene':str(root/rev/'scene.json'),'engines':['mujoco'],'engine_config':{}}for rev in ('old','new')]
s.query_operation='scenes';s.received({'ok':True,'result':{'scenes':rows}})
for value,index,revision in (('./old/scene.json',1,'old'),('./new/scene.json',1,'new'),('./outside/scene.json',0,None),('',0,None)):
 data=p.editor.data();data['inputs']['scene']=value
 text=yaml.safe_dump(data,sort_keys=False)+'# retain this comment\\n';p.editor.text.setPlainText(text)
 assert s.scene.currentIndex()==index
 assert s.revision.currentData()==revision
 if value and index==0:
  assert str(root/'outside/scene.json')==s.scene.itemData(0,Qt.ItemDataRole.ToolTipRole)
  assert 'outside' in s.scene.currentText()
 if not value:assert s.scene.currentText()=='Scene 선택'
 assert p.editor.text.toPlainText()==text
assert script.read_text()!=p.editor.text.toPlainText()
p.timer.stop();p.close()
''',tmp_path)


def test_invalid_yaml_clears_stale_choices_and_recovers_without_overwriting(tmp_path):
    qt('''
import sys,yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('annotation','/no/worker','modules');s=p.settings
row={'name':'Scene','revision':'r','project':str(root),'scene':str(root/'scene.json'),'engines':['mujoco'],'engine_config':{}}
s.query_operation='scenes';s.received({'ok':True,'result':{'scenes':[row]}})
good=p.editor.data();good['inputs']['scene']=row['scene'];original=yaml.safe_dump(good)
for broken in ('inputs: [','engine: {bad: value}\\n','engine: unsupported\\n','inputs: {}\\n'):
 p.editor.text.setPlainText(original);assert s.scene.currentIndex()==1
 p.editor.text.setPlainText(broken)
 assert p.engine.currentIndex()==-1 and s.scene.currentIndex()==0
 assert p.editor.text.toPlainText()==broken and not p.start_button.isEnabled()
 if 'unsupported' in broken:
  s.scene.setCurrentIndex(1)
  assert p.editor.text.toPlainText()==broken,'Scene selection assumed MuJoCo for invalid YAML engine'
 p.editor.text.setPlainText(original)
 assert p.engine.currentText()=='mujoco' and s.scene.currentIndex()==1
 assert p.editor.text.toPlainText()==original
p.timer.stop();p.close()
''',tmp_path)


@pytest.mark.parametrize('stage',['datagen','simulation_evaluation'])
def test_engine_dropdown_still_updates_yaml_and_registered_scene_config(tmp_path,stage):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage(STAGE,'/no/worker','modules');s=p.settings
row={'name':'Scene','revision':'r','project':str(root),'scene':str(root/'scene.json'),'engines':['mujoco','isaac'],
     'engine_config':{'mujoco':str(root/'mj.json'),'isaac':str(root/'is.json')}}
s.query_operation='scenes';s.received({'ok':True,'result':{'scenes':[row]}});s.scene.setCurrentIndex(1)
for engine,key in (('isaaclab','isaac'),('mujoco','mujoco')):
 p.engine.setCurrentText(engine)
 assert p.editor.data()['engine']==engine
 inputs=p.editor.data()['inputs']
 if p.stage=='datagen':
  assert 'engine_config' not in inputs
 else:
  assert inputs['engine_config']==row['engine_config'][key]
 assert s.scene.currentIndex()==1
p.timer.stop();p.close()
'''.replace('STAGE',repr(stage)),tmp_path)
