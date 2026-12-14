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
assert COLORS['accent']=='#0a84ff'
w.compare_shortcut.click()
assert w.comparison_dialog.palette().color(QPalette.ColorRole.Highlight)==w.palette().color(QPalette.ColorRole.Highlight)
assert w.comparison_dialog.choices.palette().color(QPalette.ColorRole.Base).lightness()<65
w.comparison_dialog.close()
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
assert [window.tabs.tabText(i)for i in range(window.tabs.count())]==['1 · Scene Prepare','2 · Real / Sim','3 · Workspace Pipeline','4 · Calibration']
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
run=root/'eval/run';write(run/'run.json',{'status':'completed','phase':'terminal'})
output=root/'results'
output.mkdir()
page.handle={'run_dir':str(run),'output_path':str(output)}
assert not page.active()
rmtree(output)
page.open_result()
assert '결과 경로가 누락' in page.state.text()
assert page.handle and (run/'run.json').exists() and not output.exists()
rmtree(run)
assert not page.active()
page.poll()
message=page.state.text()
assert message.startswith('실행 기록 확인 불가 · ')
assert page.handle is None and page.ready is None and page.outcome is None
assert not page.timer.isActive()
page.open_result()
assert page.state.text()==message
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


def test_completed_evaluation_discovers_without_interrupting_or_reusing_stale_jobs(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui import paths, workflow
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
app = QApplication([])
root = Path(sys.argv[1])
requests = []
BackendJob.start = lambda self, op, **kw: requests.append((self, op, kw))
w = Window('/no/worker', root/'modules', root/'space')
w.show()
w.tabs.setCurrentIndex(2)
w.navigation.setCurrentRow(w.page_rows['Sim 평가'])
p = w.workflows['simulation_evaluation']
p.active = lambda: False
p.poll = lambda: None
paths.run_result_path = workflow.run_result_path = lambda _: root/'current'
def finish(run):
    p.reset_frame_context()
    p.handle = {'run_id':run}
    p.observed_status = 'completed'
    p.operation = 'terminal_catalog'
    p._verified_terminal = run
    p.job_finished({'ok': True,'result':{'inspection':{'episodes':['one'],'unresolved_source_intents':[]}}})
    job, op, args = requests[-1]
    assert op == 'auto_compare_evaluation' and args['expected_run_id'] == run
    return job
old = finish('prior')
new = finish('next')
old.finished.emit({'ok':False})
assert p.comparison_job is new
before, after = [dict(path=str(root/name), token=name, stage=p.stage) for name in ('prior','current')]
pair = dict(run=after['path'], outcome_comparable=False, incomparable_conditions=['feedback_retest'])
offer = dict(current=after, candidates=[before], reason='review',status='compared',
             report=dict(baseline=before['path'],runs=[before, after],comparisons=[pair]))
new.finished.emit({'ok':True, 'result':offer})
assert w.comparison_dialog is None and p.followup.isVisible() and '평가 비교' in p.log.toPlainText()
p.followup.click()
d = w.comparison_dialog
assert requests[-1][1] == 'comparison_choices'
requests[-1][0].finished.emit(dict(ok=True,result=dict(items=[before, after])))
assert requests[-1][1] == 'compare_runs' and d.chosen_baseline() == before
for size in [(1320,900),(1920,1080)]:
    w.resize(*size)
    app.processEvents()
    assert d.width() <= w.width()
d.use_followup(offer)
requests[-1][0].finished.emit(dict(ok=True,result=dict(items=[before, dict(after,token='other')])))
assert '교체' in d.status.text() and requests[-1][1] == 'comparison_choices'
d.close()
assert not any(op=='start' for _,op,kw in requests)
''', tmp_path)


def test_studio_comparison_matches_cli_and_preserves_pipeline(tmp_path, monkeypatch, capsys):
    import json
    import sys
    from robot_learning_workbench.cli import main

    evaluation = tmp_path / 'workspace' / 'evaluation'
    paths = []
    for n, successes in enumerate((0, 1, 2, 2, 3, 4), 1):
        root = evaluation / f'sim-{n:02}'
        root.mkdir(parents=True)
        paths.append(str(root))
        protocol = dict(task='pick blue' if n == 6 else 'pick red', success={'name': 'placed'})
        manifest = dict(stage='simulation_evaluation', engine='mujoco', scene_revision='scene',
                        evaluation_protocol=protocol)
        (root / 'experiment_manifest.json').write_text(json.dumps(manifest))
        cancelled = int(n == 3)
        summary = dict(attempts=4, successes=successes, failures=4 - successes - cancelled, cancelled=cancelled)
        (root / 'evaluation-summary.json').write_text(json.dumps(summary))
        if n != 1:
            timing = dict(latency_ms=dict(model_forward=dict(p50=10, p95=12.5, samples=4)))
            (root / 'inference_benchmark.json').write_text(json.dumps(timing))

    def snapshot():
        return {p.relative_to(evaluation): p.read_bytes() for p in evaluation.rglob('*') if p.is_file()}

    before = snapshot()
    assert main(['compare-runs', *paths, '--baseline', paths[2], '--format', 'json']) == 0
    (tmp_path / 'expected.json').write_text(capsys.readouterr().out)
    monkeypatch.setenv('BACKEND_PYTHON', sys.executable)
    qt(r'''
import json, os, sys
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window

app = QApplication([])
root = Path(sys.argv[1])
expected = json.loads((root / 'expected.json').read_text())
paths = [row['path'] for row in expected['runs']]
window = Window(os.environ['BACKEND_PYTHON'], root / 'modules.yaml', root / 'workspace')
window.tabs.setCurrentIndex(2)
window.show()
editor = window.source.editor
editor.text.setPlainText('stage: source\n# unsaved')
window.compare_shortcut.click()
dialog = window.comparison_dialog
window.compare_shortcut.click()
assert window.comparison_dialog is dialog and dialog.isVisible()
assert not dialog.isModal()
stop = window.source.cancel_button
assert dialog.frameGeometry().top() > stop.mapToGlobal(stop.rect().bottomLeft()).y()

def settle():
    for _ in range(800):
        QTest.qWait(10)
        if dialog.job is None:
            return
    raise AssertionError('Studio comparison backend did not finish')

def row_for(path):
    return next(i for i in range(dialog.table.rowCount())
                if dialog.table.item(i, 0).data(Qt.ItemDataRole.UserRole) == path)

settle()
items = [dialog.choices.item(i) for i in range(dialog.choices.count())]
assert {item.data(Qt.ItemDataRole.UserRole) for item in items} == set(paths)
for item in items:
    item.setCheckState(Qt.CheckState.Checked)
assert dialog.baseline.currentData() is None and not dialog.compare_button.isEnabled()
dialog.baseline.setCurrentIndex(dialog.baseline.findData(paths[2]))
dialog.search.setText('sim-04')
assert sum(not item.isHidden() for item in items) == 1
assert dialog.baseline.currentData() == paths[2] and dialog.compare_button.isEnabled()
dialog.compare_button.click()
settle()
assert dialog.report == expected
assert dialog.table.rowCount() == 5
assert dialog.grab().save(str(root / 'comparison-initial.png'))
assert any(dialog.details.item(i, 1).text() == '4 / 1 / 1' for i in range(dialog.details.rowCount()))
dialog.table.sortItems(0, Qt.SortOrder.DescendingOrder)
for path, delta in zip(paths, ('-50.0%p', '-25.0%p', None, '0.0%p', '+25.0%p', '—')):
    if delta is not None:
        assert dialog.table.item(row_for(path), 4).text() == delta
assert dialog.table.item(row_for(paths[0]), 3).text() == '0%'
assert dialog.table.item(row_for(paths[0]), 5).text() == '—'
row = row_for(paths[5])
assert '12.5' in dialog.table.item(row, 5).text()
assert '작업' in dialog.table.item(row, 6).text()
dialog.table.setCurrentCell(row, 0)
assert any('pick red' in dialog.details.item(i, 1).text() and 'pick blue' in dialog.details.item(i, 2).text()
           for i in range(dialog.details.rowCount()))
for width, height in ((1320, 900), (1920, 1080)):
    window.resize(width, height)
    dialog.resize(width - 120, height - 120)
    app.processEvents()
    assert window.width() == width and window.height() == height
    assert dialog.width() <= width and dialog.height() <= height
    assert dialog.grab().save(str(root / f'comparison-{width}.png'))

dialog.baseline.setCurrentIndex(dialog.baseline.findData(paths[1]))
settle()
assert dialog.report['baseline'] == paths[1]
assert dialog.table.item(row_for(paths[2]), 4).text() == '+25.0%p'
missing = Path(paths[2]).rename(root / 'removed')
dialog.baseline.setCurrentIndex(dialog.baseline.findData(paths[2]))
settle()
assert dialog.report['baseline'] == paths[2] and not Path(paths[2]).exists()
assert all(pair['incomparable_conditions'] == ['baseline_unavailable'] for pair in dialog.report['comparisons'])
assert dialog.table.item(row_for(paths[4]), 1).text() == '3 / 4'
assert dialog.table.item(row_for(paths[4]), 4).text() == '—'
missing.rename(paths[2])

dialog.close()
assert window.stack.currentWidget() is window.source and editor.dirty
assert editor.text.toPlainText() == 'stage: source\n# unsaved'
window.section.setCurrentIndex(1)
assert window.compare_shortcut.isVisible()
window.compare_shortcut.click()
assert window.comparison_dialog.isVisible() and window.comparison_dialog is not dialog
assert window.stack.currentWidget() is window.workflows['real_evaluation']
window.close()
for _ in range(500):
    QTest.qWait(10)
    if not window.isVisible():
        break
assert not window.isVisible()
assert not {'torch', 'lerobot', 'isaaclab', 'mujoco', 'serial'} & set(sys.modules)
''', tmp_path)
    assert snapshot() == before


def test_saved_labels_refresh_real_comparison_but_never_adopt_a_replacement(tmp_path, monkeypatch):
    import json
    import shutil
    from robot_learning_workbench.data.native import load_catalog
    from robot_learning_workbench.data import real_evaluation
    from robot_learning_workbench.learning.experiment import auto_compare_evaluation
    from robot_learning_workbench.results import comparison_choices
    from robot_learning_workbench.ui.operations import execute
    from test_learning_training import _evaluation_run

    a = _evaluation_run(tmp_path/'evaluation/A', real=True, outcomes=('drop_failure',))
    b = _evaluation_run(tmp_path/'evaluation/B', real=True, outcomes=(None,))
    baseline, current = comparison_choices(tmp_path)
    old = auto_compare_evaluation(tmp_path, b, baseline=baseline)
    assert old['report']['comparisons'][0]['incomparable_conditions'] == ['no_scored_episodes']

    def save(path, version, outcome):
        return execute(dict(operation='manual_eval_label', arguments=dict(
            workspace=str(tmp_path), run=str(path), expected_identity=vars(load_catalog(path).identity),
            expected_version=version, episode_id='e0', outcome=outcome)))

    scored = save(b, 0, 'success')
    assert scored['comparison_change']['before'] == current['token']
    assert scored['comparison_change']['identity'] == vars(load_catalog(b).identity)
    refreshed = auto_compare_evaluation(tmp_path, b, baseline=baseline)
    assert refreshed['report']['comparisons'][0]['success_rate_delta_pp'] == 100
    assert auto_compare_evaluation(tmp_path, b, expected=current, baseline=baseline)['status'] == 'unavailable'
    rescored = save(a, 1, 'success')
    items = comparison_choices(tmp_path)
    tied = auto_compare_evaluation(tmp_path, b, baseline=items[0])
    assert tied['report']['comparisons'][0]['success_rate_delta_pp'] == 0
    shutil.copytree(b.rename(tmp_path/'archived'), b)
    replaced = save(b, 1, 'other')
    copied = comparison_choices(tmp_path)
    assert replaced['comparison_change']['before'] != items[1]['token']
    write_label = real_evaluation.save_manual_label

    def concurrent_update(**kwargs):
        labels = write_label(**kwargs)
        (b/'inference_benchmark.json').write_text('{}')
        return labels

    monkeypatch.setattr(real_evaluation, 'save_manual_label', concurrent_update)
    assert save(b, 2, 'success')['comparison_change']['after'] is None
    (tmp_path/'cases.json').write_text(json.dumps(
        [old, scored, refreshed, rescored, items, tied, replaced, copied]))
    qt(r'''
import json, sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui import paths
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.experiment_comparison import relabelled_selection
from robot_learning_workbench.ui.jobs import BackendJob

app = QApplication([])
root = Path(sys.argv[1])
old, scored, refreshed, rescored, items, tied, replaced, copied = json.loads((root/'cases.json').read_text())
assert relabelled_selection(old['current'], dict(scored['comparison_change'], identity={}), old['report']) is None
assert relabelled_selection(old['current'], dict(scored['comparison_change'], after=None), old['report']) is None
requests = []
BackendJob.start = lambda self, op, **kw: requests.append((self, op, kw))
w = Window('/no/worker', root/'modules', root)
w.show()
w.source.editor.text.setPlainText('unsaved')
p = w.workflows['real_evaluation']
p.reset_frame_context()
p.observed_status = 'completed'
p.active = lambda: False
p.handle = {'run_id':None}
p.comparison_offer = old
paths.run_result_path = lambda _: root/'evaluation/B'
w.open_comparison('/no/worker', offer=old)
d = w.comparison_dialog
def respond(job, data):
    job.finished.emit(dict(ok=True, result=data))
respond(d.job, dict(items=[*old['candidates'], old['current']]))
respond(d.job, old['report'])
w.curation.load_source = lambda *a, **kw: None
def label(result):
    w.curation.operation = 'manual_eval_label'
    w.curation.finished(dict(ok=True, result=result))
def verify(offer):
    assert p.comparison_job is not None
    args = next(kw for job, op, kw in requests if job is p.comparison_job)
    assert args['baseline'] == offer['candidates'][0] == d.chosen_baseline()
    assert args['expected'] == offer['current']
    respond(p.comparison_job, offer)
    assert p.comparison_offer == offer
    assert d.job is not None and d.selected[offer['current']['path']] == offer['current']
    respond(d.job, offer['report'])
    assert d.report == offer['report']
label(scored)
verify(refreshed)
label(rescored)
verify(tied)
label(replaced)
assert d.report is None and p.comparison_offer is None
assert requests[-1][1] == 'comparison_choices'
respond(d.job, dict(items=copied))
assert '교체' in d.status.text() and d.chosen_baseline() == items[0]
assert d.selected[items[1]['path']] == items[1] and d._stale(items[1]['path'])
assert w.source.editor.text.toPlainText() == 'unsaved' and w.source.editor.dirty
assert not any(op == 'start' for _, op, _ in requests)
''', tmp_path)


def test_comparison_manual_denominators_and_stale_replies(tmp_path):
    import json
    from robot_learning_workbench.learning.experiment import compare_saved_runs
    from test_learning_training import _evaluation_run

    roots = [
        _evaluation_run(tmp_path/'zero'/'run', real=True, outcomes=('grasp_failure',) * 5),
        _evaluation_run(tmp_path/'ref'/'run', real=True, outcomes=('success',)*3 + ('drop_failure', 'other', None)),
        _evaluation_run(tmp_path/'unscored', real=True, outcomes=(None,)),
        _evaluation_run(tmp_path/'changed', real=True, profile='b'),
    ]
    report = compare_saved_runs(roots, baseline=roots[1])
    report['comparisons'].reverse()
    (tmp_path/'real.json').write_text(json.dumps(report))
    qt(r'''
import json, sys
from pathlib import Path
from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget
from robot_learning_workbench.ui import experiment_comparison as ui

class Job(QObject):
    finished = pyqtSignal(object)
    retired = False
    def __init__(self, python, owner):
        super().__init__(owner)
    def start(self, operation, **args):
        self.operation = operation
    def retire(self):
        self.retired = True
    def deliver(self, data):
        self.finished.emit(dict(ok=True, result=data))

app = QApplication([])
root = Path(sys.argv[1])
owner = QWidget()
owner.resize(1320, 900)
ui.BackendJob = Job
d = ui.ExperimentComparisonDialog('fake', root, owner)
d.show()
d.refresh()
d.job.deliver(dict(items=[]))
assert '폴더 추가' in d.status.text() and not d.compare_button.isEnabled()
report = json.loads((root/'real.json').read_text())
items = [dict(path=r['path'], token=r['path'], stage=r['stage']) for r in report['runs']]
d.refresh()
d.job.deliver(dict(items=items))
d.choices.setCurrentRow(0)
QTest.keyClick(d.choices, Qt.Key.Key_Space)
assert len(d.selected) == 1 and not d.compare_button.isEnabled()
for i in range(1, len(items)):
    d.choices.item(i).setCheckState(Qt.CheckState.Checked)
d.baseline.setCurrentIndex(2)
d.refresh()
assert not d.baseline.isEnabled() and not d.choices.isEnabled()
d.job.finished.emit({'ok':False,'error':{'message':'bad input'}})
assert d.baseline.isEnabled() and d.choices.isEnabled() and 'bad input' in d.status.text()
d.compare_button.click()
d.job.finished.emit({'ok':True, 'result':{}})
assert '조회 실패' in d.status.text() and d.compare_button.isEnabled() and d.report is None
d.compare_button.click()
old = d.job
d.compare_button.click()
assert d.job is old
d.baseline.setCurrentIndex(1)
assert old.retired and d.report is None
d.baseline.setCurrentIndex(2)
d.job.deliver(report)
old.deliver({})
assert d.report == report
def cells(table, row):
    return [table.item(row, i).text() for i in range(table.columnCount())]
assert cells(d.pinned, 0)[1:4] == ['3 / 5', '1', '60%']
assert cells(d.table, 2)[1:5] == ['0 / 5', '0', '0%', '-60.0%p']
assert cells(d.table, 2)[0] != cells(d.pinned, 0)[0]
assert cells(d.table, 1)[1:5] == ['—', '1', '—', '—']
d.table.setCurrentCell(1, 0)
assert 'no_scored_episodes' in d.reason_codes.text()
d.table.setCurrentCell(0, 0)
assert 'calibration' in d.reason_codes.text()
assert any(cells(d.details,i) == ['보정', 'a'*64, 'b'*64] for i in range(d.details.rowCount()))
pair = report['comparisons'][0]
pair['incomparable_conditions'] += ['feedback_retest', 'new_issue']
d.compare_button.click()
d.job.deliver(report)
assert '학습에 재사용' in d.reason.text() and 'new_issue' in d.reason_codes.text()
d.selection_button.click()
d.choices.item(1).setCheckState(Qt.CheckState.Unchecked)
assert d.baseline.currentData() is None and not d.compare_button.isEnabled() and not d.report
d.refresh()
items[0] = dict(items[0], token='replacement')
d.job.deliver(dict(items=items))
assert '교체' in d.status.text()
d.choices.item(0).setCheckState(Qt.CheckState.Unchecked)
assert items[0]['path'] not in d.selected
d.refresh()
late = d.job
QTest.keyClick(d, Qt.Key.Key_Escape)
assert late.retired and not d.isVisible()
late.deliver({})
assert not d.report
''', tmp_path)


def test_calibration_previews_only_pair_same_session_tick_and_time(tmp_path):
    qt("""
import sys
from pathlib import Path
import numpy as np
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.preview import preview_session
from robot_learning_workbench.data import video
from robot_learning_workbench.ui.session_client import SessionClient

app = QApplication([])
root = Path(sys.argv[1])
client = SessionClient(sys.executable, 'modules')
client.stage = 'paired_session'
client.handle = {'run_dir': str(root), 'run_id': root.name}
seen = []
client.frame_pair.connect(lambda *pair: seen.append(pair))
with preview_session(root, lambda _:None, interval_s=0):
    def send(name, tick, stamp, value):
        video._preview_sink(name, np.full((480,640,3),value,np.uint8), tick, stamp, 0)
        client.read_previews()
    send('side',0,0.,1)
    send('sim_side',1,0.,2)
    send('side',1,.1,3)
    assert not seen
    send('sim_side',1,.1,4)
    send('side',2,.2,5)
    send('sim_side',2,.2,6)
    client.read_previews()
    assert [(run,i,a[-1],b[-1]) for run,i,a,b in seen] == [(root.name,1,3,4), (root.name,2,5,6)]
assert not (root/'preview').exists()
""",tmp_path)
