"""Qt shell contracts and regressions."""

import os
import subprocess

from pathlib import Path


# Pipeline scripts

def qt(code,tmp_path):
    result=subprocess.run([PIPELINE_SCRIPTS_UI,'-B','-c',code,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=40)
    assert result.returncode==0,result.stdout+result.stderr


# Studio theme

def test_studio_theme_reaches_every_page_editor_and_popup_without_white_overrides(tmp_path):
    studio_theme_qt(r'''
from pathlib import Path
import sys
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QApplication,QDialog,QVBoxLayout,QComboBox,QPlainTextEdit
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.theme import COLORS
app=QApplication([]);root=Path(sys.argv[1]);BackendJob.start=lambda *a,**k:None
w=Window('/no/worker',root/'modules',root/'workspace');w.show()
for page in w.sessions.values():page.stop_timers()
assert COLORS['accent']=='#00d9c0'
editors=[w.sessions['capture'].notes,*[p.editor.text for p in w.workflows.values()]]
for editor in editors:
 editor.ensurePolished()
 assert editor.palette().color(QPalette.ColorRole.Base).lightness()<65
 assert editor.palette().color(QPalette.ColorRole.Text).lightness()>170
assert w.sessions['capture'].connect_button.icon().isNull()is False
assert w.sessions['real_sim'].capture_button.icon().isNull()is False
assert w.safety.wordWrap()and '연결'in w.safety.text()and 'Teleop'in w.safety.text()
# Child dialogs inherit the same chrome, including native combo popup lists.
d=QDialog(w);layout=QVBoxLayout(d);combo=QComboBox();combo.addItems(['one','two']);layout.addWidget(combo)
d.show();app.processEvents();combo.ensurePolished();combo.view().ensurePolished()
assert combo.palette().color(QPalette.ColorRole.Base).lightness()<65
assert combo.view().palette().color(QPalette.ColorRole.Text).lightness()>170
d.close();w.close();app.processEvents()
assert not any(m in sys.modules for m in['torch','lerobot','mujoco','isaaclab','serial'])
''',tmp_path)


# Ui restoration

def ui_restoration_qt(script,tmp_path):
    result=subprocess.run([PIPELINE_SCRIPTS_UI,'-B','-c',script,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr

def test_workflow_has_viewer_and_one_recipe_popup_buffer(tmp_path):
    ui_restoration_qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.view import CameraView
app=QApplication([]);page=WorkflowPage('datagen',sys.executable,'modules')
page.resize(1320,900);page.show();app.processEvents()
assert page.width()==1320 and page.height()==900
assert page.splitter.widget(0) is page.viewer and page.splitter.widget(1) is page.settings_scroll
assert page.settings_scroll.width()==240
assert page.previews.keys()=={'side','wrist'} and all(isinstance(p,CameraView)for p in page.previews.values())
assert page.start_button.objectName()=='primaryAction' and page.cancel_button.objectName()=='stopAction'
assert not page.editor.isVisible()and not hasattr(page,'counts')and not hasattr(page,'object_table')
buffer=page.editor.text.toPlainText();page.settings.yaml_button.click();app.processEvents()
assert page.editor.isVisible()and page.editor.text.toPlainText()==buffer
assert page.editor.window() is page.settings.yaml_dialog and page.settings.layout().indexOf(page.editor)==-1
page.settings.yaml_dialog.close()
assert page.loss_chart is None
page.timer.stop();page.close()
assert not any(n in sys.modules for n in ('torch','lerobot','isaaclab','mujoco','serial'))
''',tmp_path)

def test_original_main_tabs_navigation_and_saved_stage_state_fit_both_sizes(tmp_path):
    ui_restoration_qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);window=Window('/no/worker',root/'modules.yaml',root/'workspace')
assert [window.tabs.tabText(i)for i in range(window.tabs.count())]==['1 · Scene Prepare','2 · Real / Sim','3 · Workspace Pipeline','4 · Precision Calibration']
assert window.navigation_panel.width()==220 and window.navigation.objectName()=='stageNavigation'
p=window.workflows['source'];recipe=root/'source.yaml'
recipe.write_text('schema_version: 1\\nstage: source\\nengine: mujoco\\ninputs: {}\\nexecution: {num_episodes: 1}\\noutput: {directory: source}\\n')
p.settings.load_script(recipe);p.editor.text.setPlainText(p.editor.text.toPlainText().replace('num_episodes: 1','num_episodes: 3'))
for size in ((1320,900),(1920,1080)):
    window.resize(*size);window.show();app.processEvents()
    assert (window.width(),window.height())==size
    window.tabs.setCurrentIndex(2)
    window.navigation.setCurrentRow(window.page_rows['Mimic / Datagen']);app.processEvents()
    assert window.stack.currentWidget() is window.workflows['datagen']
    window.navigation.setCurrentRow(window.page_rows['Source Demo']);app.processEvents()
    assert p.editor.dirty and p.editor.data()['execution']['num_episodes']==3 and not p.start_button.isEnabled()
    assert window.navigation.item(window.page_rows['Data Curation']).isHidden()
    window.curation_shortcut.click();app.processEvents()
    assert window.curation_dialog.isVisible() and window.stack.currentWidget() is p
    window.curation_dialog.close()
window.close();app.processEvents();assert not window.isVisible()
assert not any(n in sys.modules for n in ('torch','lerobot','isaaclab','mujoco','serial'))
''',tmp_path)

def test_missing_checkpoint_and_deleted_eval_result_keep_pipeline_ui_usable(tmp_path):
    from shutil import rmtree
    from real2sim_builder.files import write
    from robot_learning_workbench.recipe import RecipeError, prepare_recipe, read_recipe
    import pytest

    checkpoint=tmp_path/'train/checkpoints/000001'
    checkpoint.mkdir(parents=True)
    (checkpoint/'workbench-checkpoint.json').write_text('{}')
    recipe=tmp_path/'train.yaml'
    write(recipe, {'schema_version':1,'stage':'train',
                   'inputs':{'checkpoint':str(checkpoint),'dataset':'absent-dataset','training_config':'absent-config.json'},
                   'execution':{'mode':'resume'},'output':{'directory':'unstarted'}})
    doc=read_recipe(recipe)
    rmtree(checkpoint)
    with pytest.raises(RecipeError,match='000001') as error:
        prepare_recipe(doc)
    assert error.value.code=='INPUT_MISSING'

    ui_restoration_qt('''
from pathlib import Path
from shutil import rmtree
import sys
from PyQt6.QtWidgets import QApplication,QComboBox,QFileDialog,QWidget
from real2sim_builder.files import write
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1])
settings=PipelineSettings('train',sys.executable,root,QComboBox())
loaded=[];settings.apply_requested.connect(loaded.append)
settings.load_script(root/'train.yaml')
assert loaded==[root/'train.yaml'] and '누락' in settings.selectors['checkpoint'].text()
broken=root/'bad-recipe.yaml';broken.write_text('broken: [')
errors=[];settings.error.connect(errors.append)
QFileDialog.getOpenFileName=lambda *a:(str(broken),'')
settings.choose_script()
assert errors and settings.invalid_selection
settings.load_script(root/'train.yaml')
assert not settings.invalid_selection

parent=QWidget();parent.workspace=root
page=WorkflowPage('simulation_evaluation',sys.executable,'modules',parent)
run=root/'eval/run';write(run/'run.json',{'status':'completed','phase':'done'})
page.handle={'run_dir':str(run),'output_path':str(run/'results')}
assert not page.active()
rmtree(run)
assert not page.active()
page.poll()
assert '조회 실패' in page.state.text()
page.open_result()
assert '결과 경로가 누락' in page.state.text()
page.timer.stop();page.close();settings.close()
''',tmp_path)


# Workbench editor

WORKBENCH_EDITOR_UI=Path(__file__).resolve().parents[2]/'workbench_runs/runtime/qt/bin/python3.11'

def test_real_qt_recipe_edit_save_reload_and_inert_import(tmp_path):
    code='''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.recipe_editor import RecipeEditor
from pathlib import Path
import sys
app=QApplication([]);path=Path(sys.argv[1])/'r.yaml';path.write_text('stage: datagen\\n')
w=RecipeEditor();w.load(path);assert not w.dirty and w.state=='저장됨'
w.text.insertPlainText('# change\\n');assert w.dirty
w.save();assert not w.dirty;w.load(path);assert '# change' in w.text.toPlainText()
assert not any(x in sys.modules for x in ['torch','mujoco','isaaclab','lerobot'])
w.close()
'''
    env=dict(os.environ,QT_QPA_PLATFORM='offscreen');p=subprocess.run([str(WORKBENCH_EDITOR_UI),'-B','-c',code,str(tmp_path)],env=env,capture_output=True,text=True)
    assert p.returncode==0,p.stdout+p.stderr

def test_recipe_save_never_writes_installed_sdk(tmp_path):
    code='''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.recipe_editor import RecipeEditor
from pathlib import Path
from unittest.mock import patch
app=QApplication([]);w=RecipeEditor();w.text.setPlainText('stage: train')
with patch.object(Path,'write_text') as write:
 try:w.save('/home/hyeonhee/miniconda3/forbidden-ui.yaml')
 except ValueError:pass
 else:raise AssertionError('SDK path accepted')
 assert not write.called
'''
    p=subprocess.run([str(WORKBENCH_EDITOR_UI),'-B','-c',code],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert p.returncode==0,p.stdout+p.stderr


# Workbench window

UI=str(Path(__file__).resolve().parents[2]/'workbench_runs/runtime/qt/bin/python3.11')

def test_real_qt_stage_page_has_no_loss_or_pose_seed_and_dirty_disables_run(tmp_path):
    code='''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
from pathlib import Path
import sys
app=QApplication([]);root=Path(sys.argv[1]);recipe=root/'r.yaml'
recipe.write_text('schema_version: 1\\nstage: datagen\\nengine: mujoco\\ninputs: {}\\nexecution: {target_successes: 1, max_attempts: 2, seed: 1047}\\noutput: {directory: output}\\nobjects: {}\\n')
w=WorkflowPage('datagen',sys.executable,root/'modules.yaml');w.job.start=lambda *a,**k:None;w.settings.load_script(recipe);w.busy=False
assert not w.editor.dirty and not w.start_button.isEnabled()
w.editor.text.appendPlainText('# max_attempts edited in YAML');assert w.editor.dirty and not w.start_button.isEnabled()
assert not any(x in sys.modules for x in ['torch','mujoco','isaaclab','lerobot'])
w.timer.stop();w.close()
'''
    process=subprocess.run([UI,'-B','-c',code,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert process.returncode==0,process.stdout+process.stderr

def test_real_full_workbench_navigation_and_supported_controls(tmp_path):
    code='''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from pathlib import Path
import sys
app=QApplication([]);root=Path(sys.argv[1]);w=Window(sys.argv[2],root/'task_modules.yaml',root/'workspace');w.show();app.processEvents()
assert w.navigation.count()==10 and w.stack.count()==10
assert not w.workflows['datagen'].start_button.isEnabled()
assert w.source.previews.keys()=={'side','wrist'}
assert not any(n in sys.modules for n in ['torch','mujoco','isaaclab','lerobot'])
w.close()
from PyQt6.QtTest import QTest
for _ in range(500):app.processEvents();QTest.qWait(10)
assert not w.isVisible()
'''
    p=subprocess.run([UI,'-B','-c',code,str(tmp_path),'/home/hyeonhee/miniconda3/envs/lerobot-arena/bin/python'],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert p.returncode==0,p.stdout+p.stderr

def test_qt_backend_start_failure_is_terminal_not_busy_forever(tmp_path):
    code='''
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([]);j=BackendJob('/no/such/python');rows=[];j.finished.connect(rows.append);j.start('catalog',path='missing')
for _ in range(20):app.processEvents();QTest.qWait(10)
assert rows and not rows[0]['ok']
'''
    p=subprocess.run([UI,'-B','-c',code],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert p.returncode==0,p.stdout+p.stderr

def test_annotation_controls_and_review_cleanup(tmp_path):
    code='''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from pathlib import Path
import sys
app=QApplication([]);root=Path(sys.argv[1]);w=Window(sys.argv[2],root/'modules.yaml',root/'space')
p=w.workflows['annotation'];assert set(p.commands)=={'pause','resume','step','mark','skip'}
assert not p.commands['mark'].isEnabled()
f=w.curation.preview_directory;f.mkdir(parents=True);(f/'side.ppm').write_bytes(b'x')
w.close()
from PyQt6.QtTest import QTest
for _ in range(500):app.processEvents();QTest.qWait(10)
assert not f.exists()
'''
    p=subprocess.run([UI,'-B','-c',code,str(tmp_path),'/home/hyeonhee/miniconda3/envs/lerobot-arena/bin/python'],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert p.returncode==0,p.stdout+p.stderr

def test_manual_ui_command_preserves_explicit_episode_env_context(tmp_path):
    code='''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench import run
from pathlib import Path
from unittest.mock import patch
app=QApplication([]);p=WorkflowPage('annotation','python','modules');p.handle={'run_id':'r','request_id':'i','run_dir':'/tmp/r'};p.context={'tick':215,'episode_id':'source-1','env_index':0};p.mark_frame.setValue(203)
seen=[]
with patch.object(p,'active',return_value=True),patch.object(run,'send_command',side_effect=lambda h,c:seen.append(c) or type('R',(),{'status':'queued'})()):p.command('mark')
assert seen[0]['episode_id']=='source-1' and seen[0]['env_index']==0 and seen[0]['payload']['frame']==203
p.timer.stop()
'''
    p=subprocess.run([UI,'-B','-c',code],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert p.returncode==0,p.stdout+p.stderr

# Names used by fixtures imported from the original sections.
PIPELINE_SCRIPTS_UI = UI
studio_theme_qt = ui_restoration_qt
