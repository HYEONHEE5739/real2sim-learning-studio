"""Qt workflow contracts and regressions."""

import json
import os
import pytest
import subprocess
import sys

from pathlib import Path
from robot_learning_workbench import run
from test_qt_shell import UI
from test_runner_protocol import claim_without_spawn


# Attempt progress

def test_workbench_attempt_progress_switches_between_single_and_multi_env(tmp_path):

    qt('''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage

app = QApplication([])
page = WorkflowPage('simulation_evaluation', '/no/worker', 'modules')
page.timer.stop()
rows = [dict(env_index=i, attempts=1, successes=int(i==0), failures=int(i==1),
             skipped=0, cancelled=0, state='running', episode_id=f'evaluation-{i+1}', frames=15)
        for i in range(2)]
summary = dict(attempts=2, total_episodes=10, successes=1, failures=1, skipped=0, cancelled=0)
assert page.show_attempt_progress({'summary': summary, 'per_env': rows})
assert '완료 2 / 전체 10 · 성공 1 · 실패 1' in page.progress_text.text()
assert not page.env_progress.isHidden()
assert page.env_progress.topLevelItem(1).text(3) == '1'
assert page.env_progress.topLevelItem(1).text(6) == '15'
assert page.show_attempt_progress({'summary': summary, 'per_env': rows[:1]})
assert page.env_progress.isHidden()
assert not page.show_attempt_progress({})
assert page.env_progress.topLevelItemCount() == 0
for stage, rate in [('annotation', '채택률'), ('datagen', '성공률')]:
    stage_page = WorkflowPage(stage, '/no/worker', 'modules')
    stage_page.timer.stop()
    assert stage_page.show_attempt_progress({'summary': summary, 'per_env': rows})
    assert f'{rate} 50.0%' in stage_page.progress_text.text()
    assert stage_page.env_progress.topLevelItemCount() == 2
''', tmp_path)


# Pipeline effective calibration

def test_workspace_controls_save_source_opt_out_and_offer_real_eval_scene(tmp_path):

    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication, QComboBox, QFileDialog
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings
from robot_learning_workbench.ui.source_settings import SourceSettings

app = QApplication([])
workspace = Path(sys.argv[1])
BackendJob.start = lambda *args, **kwargs: None
engine = QComboBox()
engine.addItem('mujoco')
source = SourceSettings(sys.executable, workspace, engine)
assert source.joint_correction.isChecked()
source.joint_correction.click()
assert source.editor.data()['execution']['device_effective_enabled'] is False
source.editor.text.setPlainText(source.default_script())
assert source.joint_correction.isChecked()
source.set_busy(True)
assert not source.joint_correction.isEnabled()
evaluate = PipelineSettings('real_evaluation', sys.executable, workspace, engine)
scene = str(workspace / 'exports/scene.json')
QFileDialog.getOpenFileName = lambda *args, **kwargs: (scene, '')
evaluate.selectors['scene'].click()
assert evaluate.editor.data()['inputs']['scene'] == scene
source.set_busy(False)
options = [dict(path=str(workspace/'devices'/name/'capture.yaml'),label=name,p2=bool(i))
           for i, name in enumerate(('direct', 'corrected'))]
source.scenes_loaded(dict(ok=True,result=dict(scenes=[],calibration_options=options)))
evaluate.query_operation='scenes'
evaluate.received(dict(ok=True,result=dict(scenes=[],calibration_options=options)))
for panel in (source,evaluate):
    calibration = panel.calibration_choices['calibration_configuration']
    p2 = panel.calibration_choices['p2_configuration']
    assert calibration.count()==3 and p2.count()==2 and not p2.isEnabled()
    calibration.setCurrentIndex(1)
    calibration.activated.emit(1)
    doc = panel.editor.data()
    assert doc['inputs']['calibration_configuration']==options[0]['path']
    assert not {'device_profile','calibration_profile','p2_configuration','camera_config'} & doc['inputs'].keys()
    assert p2.isEnabled() and doc['execution']['device_effective_enabled'] is True
    assert p2.currentText() == 'Scene 보정 자동 선택'
    p2.setCurrentIndex(p2.count()-1)
    p2.activated.emit(p2.currentIndex())
    assert panel.editor.data()['execution']['device_effective_enabled'] is False
    p2.setCurrentIndex(1)
    p2.activated.emit(1)
    doc = panel.editor.data()
    assert doc['inputs']['p2_configuration']==options[1]['path']
    assert doc['execution']['device_effective_enabled'] is True
    calibration.setCurrentIndex(2)
    calibration.activated.emit(2)
    assert 'p2_configuration' not in panel.editor.data()['inputs']
    assert panel.editor.data()['execution']['device_effective_enabled'] is True
    panel.set_busy(True)
    assert not calibration.isEnabled() and not p2.isEnabled()
assert evaluate.editor.data()['inputs']['scene'] == scene
''', tmp_path)


# Pipeline scripts

def qt(code,tmp_path):
    result=subprocess.run([UI,'-B','-c',code,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=40)
    assert result.returncode==0,result.stdout+result.stderr

def test_every_page_opens_yaml_popup_and_keeps_drafts_when_switching(tmp_path):
    qt('''
import sys,yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QPushButton
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([])
for stage in ('annotation','datagen','train','simulation_evaluation','offline_validation','hub_download','hub_upload','real_evaluation'):
 p=WorkflowPage(stage,'/no/worker','modules');p.resize(1320,900);p.show();app.processEvents()
 assert not p.editor.isVisible()
 p.settings.yaml_button.click();app.processEvents()
 dialog=p.settings.yaml_dialog
 assert dialog.isWindow()and dialog.isVisible()and dialog.width()>=700
 assert p.settings.layout().indexOf(p.editor)==-1 and p.editor.window() is dialog
 assert p.editor.isVisible()and yaml.safe_load(p.editor.text.toPlainText())['stage']==stage
 assert not any(hasattr(p,name)for name in ('counts','placement','object_table','dataset_resume','training_settings','hub_settings','mode','output'))
 assert p.settings.load_button.text()=='Recipe 불러오기'and p.settings.save_button.text()=='저장 및 적용'
 p.editor.text.appendPlainText('# keep my draft');text=p.editor.text.toPlainText()
 dialog.close();assert not dialog.isVisible()
 p.hide();p.show();assert p.editor.text.toPlainText()==text
 p.settings.yaml_button.click();app.processEvents()
 assert dialog.isVisible()and p.editor.text.toPlainText()==text
 dialog.close()
 assert not p.start_button.isEnabled()
 p.timer.stop();p.close()
assert not any(name in sys.modules for name in ('torch','mujoco','isaaclab','lerobot','serial'))
''',tmp_path)

def test_real_eval_duration_survives_input_watch_until_edit_finishes(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QComboBox
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings

app = QApplication([])
BackendJob.start = lambda *args, **kwargs: None
settings = PipelineSettings('real_evaluation', sys.executable, Path(sys.argv[1]), QComboBox())
settings.show()
settings.activateWindow()
field = settings.duration
field.setFocus()
app.processEvents()
assert field.hasFocus()
field.selectAll()
QTest.keyClicks(field, '5.5')
settings.input_watch.timeout.emit()
assert field.text() == '5.5'
assert settings.editor.data()['execution']['duration_s'] == 20.0
QTest.keyClick(field, Qt.Key.Key_Return)
assert settings.editor.data()['execution']['duration_s'] == 5.5
field.selectAll()
QTest.keyClicks(field, '0')
QTest.keyClick(field, Qt.Key.Key_Return)
assert field.text() == '5.5'
assert settings.editor.data()['execution']['duration_s'] == 5.5
''', tmp_path)

@pytest.mark.parametrize('choice', ['yes', 'no', 'changed'])
def test_real_eval_mode_selection_requires_start_confirmation(tmp_path, choice):
    qt('''
import json,sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication, QMessageBox
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([])
p=WorkflowPage('real_evaluation','/no/worker','modules')
assert p.editor.data()['execution']['strategy'] == 'base'
assert p.editor.data()['execution']['inference_device'] == 'cuda:0'
assert p.manual_controls.isHidden()
p.settings.select_strategy(1)
assert 'duration_s' not in p.editor.data()['execution']
assert p.editor.data()['execution']['episodes'] == 1
p.settings.select_strategy(0)
assert 'episodes' not in p.editor.data()['execution']
mode=p.settings.real_mode
assert mode.currentData()=='observe_only'
mode.setCurrentIndex(mode.findData('execute'))
data=p.editor.data();p.settings.validate_stage(data);p.sync_execution(data)
assert data['execution']['enable_motion'] is True
path=Path(sys.argv[1])/'eval.yaml'
path.write_text(p.editor.text.toPlainText());p.editor.load(path)
p.ready={'recipe_sha256':p.editor.saved_sha256,'prepared_sha256':'b'}
messages=[];requests=[]
p.job.start=lambda *args,**kw:requests.append((args,kw))
choice=CHOICE
def confirm(*args):
    messages.append(args[2])
    p.poll()  # A modal dialog can re-enter the event loop.
    if choice == 'changed':
        path.write_bytes(path.read_bytes()+b'# external change')
    return QMessageBox.StandardButton.No if choice == 'no' else QMessageBox.StandardButton.Yes
QMessageBox.question=confirm
p.start_run()
assert requests[0][0]==('start',) and not messages
run=Path(sys.argv[1])/'run1';run.mkdir();(run/'commands').mkdir()
(run/'run.json').write_text(json.dumps(dict(run_id='run1',request_id='request1',stage='real_evaluation',status='running',phase='running')))
p.job_finished({'ok':True,'result':dict(run_id='run1',request_id='request1',run_dir=str(run),output_path=str(run/'out'))})
from robot_learning_workbench.ipc import command_rows
p.poll()
assert not messages and not command_rows(run)
record=json.loads((run/'run.json').read_text())
record['progress']={'policy_approval_target':'ready-after-warmup'}
(run/'run.json').write_text(json.dumps(record))
p.poll()
assert len(messages)==1 and '0.5 rad/s' in messages[0] and '비상 정지' in messages[0]
command=command_rows(run)[0]['payload']
if choice == 'yes':
    assert command['episode_id']=='ready-after-warmup'
    assert command['kind']=='policy_approve'
    assert command['payload']==dict(workspace_clear=True,emergency_stop_ready=True)
else:
    assert command['kind']=='cancel'
heartbeat = run/'session-heartbeat.json'
before = json.loads(heartbeat.read_text())['timestamp_ns']
p._last_heartbeat -= 500_000_000
p.poll()
assert json.loads(heartbeat.read_text())['timestamp_ns'] > before
assert len(command_rows(run)) == 1 and len(messages)==1
p.timer.stop();p.close()
'''.replace('CHOICE',repr(choice)),tmp_path)

def test_load_apply_and_prepare_identity_do_not_start_or_overwrite_input(tmp_path):
    qt('''
import sys,hashlib,yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QFileDialog
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);r=root/'r.yaml'
r.write_text('# keep my task note\\nschema_version: 1\\nstage: annotation\\nengine: mujoco\\ninputs: {dataset: ./source, scene: ./scene/scene.json}\\nexecution: {mode: auto}\\noutput: {directory: ./annotation}\\nfunctions: {acceptance: {function: pick_place.annotation, params: {object: red, target: cup}}}\\n')
original=r.read_bytes();p=WorkflowPage('annotation','/no/worker','modules');p.show();app.processEvents();requests=[]
p.job.start=lambda operation,**kw:requests.append((operation,kw))
p.settings.load_script(r)
assert r.read_bytes()==original and p.busy and requests[-1][0]=='prepare'
assert p.editor.text.toPlainText().startswith('# Annotation 사용 안내')
assert '# keep my task note' in p.editor.text.toPlainText()
sha=hashlib.sha256(original).hexdigest()
p.job_finished({'ok':True,'result':{'runnable':True,'state':'runtime_ready','reason':'ready','recipe_sha256':sha,'prepared_sha256':'plan'}})
assert p.start_button.isEnabled()and all(op=='prepare'for op,_ in requests)
p.settings.yaml_button.click();app.processEvents()
p.settings.set_inputs({'dataset':'./source'})
assert '# Annotation 사용 안내' in p.editor.text.toPlainText()
assert '# keep my task note' in p.editor.text.toPlainText()
p.editor.text.appendPlainText('# edit');assert p.ready is None and not p.start_button.isEnabled()
target=root/'scripts'/'annotation'/'new.yaml';QFileDialog.getSaveFileName=lambda *a,**k:(str(target),'')
p.settings.yaml_dialog.save_button.click();saved=yaml.safe_load(target.read_text())
assert not p.settings.yaml_dialog.isVisible()
assert target.read_text().count('# Annotation 사용 안내')==1
assert '# keep my task note' in target.read_text()
assert Path(saved['inputs']['dataset'])==root/'source'and Path(saved['output']['directory'])==root/'annotation'
assert r.read_bytes()==original and not p.editor.dirty and p.busy
assert p.editor.saved_sha256 == hashlib.sha256(target.read_bytes()).hexdigest()
p.cancel_run();p.job_finished({'ok':True,'result':{'runnable':True,'state':'runtime_ready','reason':'late','recipe_sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'prepared_sha256':'late'}})
assert p.ready is None and not p.busy and all(op=='prepare'for op,_ in requests)
p.settings.restore_run_script(target.read_bytes(),target.parent,target)
assert p.editor.text.toPlainText().count('# Annotation 사용 안내')==1
assert '# keep my task note' in p.editor.text.toPlainText()
p.timer.stop();p.close()
''',tmp_path)

def test_idle_watcher_reprepares_external_yaml_only_without_edits_or_approval(tmp_path):
    qt(r'''
import hashlib, sys, yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
BackendJob.start=lambda *a, **kw:None
page=WorkflowPage('offline_validation','/no/worker','modules')
calls=[]
page.job.start=lambda op,**kw:calls.append(op)
path=Path(sys.argv[1])/'validation.yaml'
raw=yaml.safe_dump(page.editor.data())
path.write_text(raw)
page.settings.load_script(path)
def prepared():
    page.job_finished(dict(ok=True,result=dict(runnable=True, state='runtime_ready',
        recipe_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), prepared_sha256='plan')))
prepared()
page.settings.check_script()
assert calls==['prepare']
path.write_text(raw+'# updated\n')
page.settings.check_script()
page.settings.check_script()
assert not page.ready and calls==['prepare','prepare']
prepared()
assert page.ready and '# updated' in page.editor.text.toPlainText()
page.editor.text.appendPlainText('# draft')
path.write_text(raw+'# external\n')
page.settings.check_script()
assert not page.start_button.isEnabled() and '다른 이름' in page.state.text()
assert '# draft' in page.editor.text.toPlainText() and path.read_text()==raw+'# external\n'
page.settings.load_script(path)
prepared()
page.settings.set_busy(True)
path.write_text(raw)
page.settings.check_script()
assert calls==['prepare']*3 and '# external' in page.editor.text.toPlainText()
page.settings.set_busy(False)
page.settings.check_script()
assert calls==['prepare']*4
prepared()
path.unlink()
page.settings.check_script()
assert not page.start_button.isEnabled() and 'Recipe' in page.state.text()
path.write_text(raw)
page.settings.check_script()
assert calls==['prepare']*5
page.job_finished(dict(ok=False,error=dict(code='INPUT_CHANGED',message='원본이 교체됨',
                  issues=[dict(field='inputs.dataset',reason='원본이 교체됨')])))
assert '새 결과 사용' in page.settings.selectors['dataset'].text()
assert '새 결과 사용' not in page.settings.selectors['policy'].text()
assert not page.ready and not page.start_button.isEnabled()
page.editor.text.appendPlainText('# new choice')
assert not page.settings.replaced_input and '저장' in page.state.text()
page.timer.stop()
''', tmp_path)

def test_external_recipe_replacement_requires_reload_even_after_retry(tmp_path):
    qt(r'''
import hashlib, sys, yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication, QMessageBox
from robot_learning_workbench.ui.workflow import WorkflowPage

app = QApplication([])
page = WorkflowPage('hub_upload', '/no/worker', 'modules')
path = Path(sys.argv[1]) / 'upload.yaml'
data = page.editor.data()
data['inputs'].update(artifact='dataset', repo_id='owner/first', revision='main')
data['execution'].update(parent_commit='a'*40, confirm_upload=True)
first = b'\xef\xbb\xbf' + yaml.safe_dump(data, line_break='\r\n').encode()
second = first.replace(b'owner/first', b'owner/second')
calls, prompts = [], []
page.job.start = lambda operation, **kwargs: calls.append(operation)
QMessageBox.question = lambda *args: prompts.append(args[2]) or QMessageBox.StandardButton.No
def complete(raw):
    page.job_finished(dict(ok=True, result=dict(runnable=True, state='runtime_ready',
        recipe_sha256=hashlib.sha256(raw).hexdigest(), prepared_sha256='plan', upload_files=['meta/info.json'])))

path.write_bytes(first)
page.settings.load_script(path)
shown = page.editor.text.toPlainText()
assert shown.startswith('# Hub 업로드') and 'owner/first' in shown
assert page.editor.saved_sha256 == hashlib.sha256(first).hexdigest()
path.write_bytes(second)
complete(second)  # Backend and disk agree, the editor does not.
assert page.ready is None
page.start_run()
page.start_run()
assert calls == ['prepare'] and not prompts
assert page.editor.text.toPlainText() == shown and path.read_bytes() == second

page.settings.load_script(path)
complete(second)
assert page.ready
path.write_bytes(first)
page.start_run()
page.start_run()
assert page.ready is None and calls == ['prepare', 'prepare'] and not prompts
page.settings.load_script(path)
complete(first)
def replace_during_confirmation(*args):
    prompts.append(args[2])
    path.write_bytes(second)
    return QMessageBox.StandardButton.Yes
QMessageBox.question = replace_during_confirmation
page.start_run()
assert len(prompts) == 1 and 'owner/first' in prompts[0]
assert '브랜치 main' in prompts[0] and '비공개' in prompts[0] and 'meta/info.json' in prompts[0]
assert page.ready is None and 'start' not in calls
assert page.editor.text.toPlainText() == shown and path.read_bytes() == second
try:
    page.editor.save()
except ValueError as exc:
    assert '변경' in str(exc)
else:
    raise AssertionError('External edits must survive a stale save')
assert path.read_bytes() == second
page.timer.stop()
page.close()
''', tmp_path)

def test_hub_resolution_preserves_upload_branch_and_pins_download(tmp_path):
    qt('''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage

app = QApplication([])
commit = 'b' * 40
for stage, revision in [('hub_upload', 'release'), ('hub_upload', ''), ('hub_download', 'release')]:
    page = WorkflowPage(stage, '/no/worker', 'modules')
    data = page.editor.data()
    data['inputs'].update(repo_id='owner/repo', revision=revision)
    if stage == 'hub_upload':
        data['execution']['confirm_upload'] = True
    page.editor.set_data(data)
    hub = page.hub_actions
    calls = []
    hub.job.start = lambda op, **kw: calls.append(kw)
    hub.resolve()
    assert calls[0]['revision'] == (revision or 'main')
    hub.received({'ok': True, 'result': dict(calls[0], commit=commit, private=False)})
    saved = page.editor.data()
    if stage == 'hub_upload':
        assert saved['inputs']['revision'] == (revision or 'main')
        assert saved['execution']['parent_commit'] == commit
        assert saved['execution']['private'] is False
        assert saved['execution']['confirm_upload'] is False
    else:
        assert saved['inputs']['revision'] == commit
        assert 'parent_commit' not in saved['execution']
    page.timer.stop()
    page.close()
''', tmp_path)

def test_hub_actions_discard_stale_resolve_and_upload_requires_click_confirmation(tmp_path):
    qt('''
import sys,hashlib,yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QMessageBox
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('hub_upload','/no/worker','modules')
requests=[];p.job.start=lambda op,**kw:requests.append((op,kw))
data=p.editor.data();data['inputs'].update(artifact=str(root/'dataset'),repo_id='owner/repo');data['execution'].update(parent_commit='a'*40,confirm_upload=True)
r=root/'upload.yaml';r.write_text(yaml.safe_dump(data));p.settings.load_script(r)
sha=hashlib.sha256(r.read_bytes()).hexdigest()
p.job_finished({'ok':True,'result':{'runnable':True,'state':'runtime_ready','reason':'ready','recipe_sha256':sha,'prepared_sha256':'plan'}})
p.hub_actions.operation='resolve';p.hub_actions.version=p.settings.version
p.editor.text.appendPlainText('# edit');before=p.editor.text.toPlainText()
p.hub_actions.received({'ok':True,'result':{'commit':'b'*40,'private':False}})
assert p.editor.text.toPlainText()==before
p.settings.load_script(r);p.job_finished({'ok':True,'result':{'runnable':True,'state':'runtime_ready','reason':'ready','recipe_sha256':sha,'prepared_sha256':'plan'}})
prompts=[]
QMessageBox.question=lambda *a,**kw:prompts.append(a[2]) or QMessageBox.StandardButton.No
p.start_run();assert not prompts and all(op=='prepare'for op,_ in requests)
p.ready['upload_files']=['meta/info.json','videos/a.mp4']
p.start_run();assert all(op=='prepare'for op,_ in requests)
assert len(prompts)==1 and all(path in prompts[0] for path in p.ready['upload_files'])
QMessageBox.question=lambda *a,**kw:QMessageBox.StandardButton.Yes
p.start_run();assert requests[-1][0]=='start'and requests[-1][1]['expected_prepared_sha256']=='plan'
p.busy=False;p.timer.stop();p.close()
''',tmp_path)

def test_train_mode_explains_and_selects_checkpoint_for_the_saved_recipe(tmp_path):
    qt('''
import json, sys, yaml
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QComboBox
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings

app = QApplication([])
root = Path(sys.argv[1])
settings = PipelineSettings('train', sys.executable, root, QComboBox())
initial = settings.selectors['policy']
resume = settings.selectors['checkpoint']
assert settings.train_mode.currentData() == 'scratch'
assert not initial.isEnabled() and not resume.isEnabled()
assert '비워' in settings.train_help.text()

checkpoint = root / '040000' / 'pretrained_model'
checkpoint.mkdir(parents=True)
(checkpoint / 'config.json').write_text('{"type":"act"}')
config = root / 'train.json'
config.write_text('{"policy":{"type":"smolvla"}}')
doc = settings.editor.data()
doc['execution']['mode'] = 'finetune'
doc['inputs'].update(policy='040000', training_config='train.json')
script = root / 'recipe.yaml'
script.write_text(yaml.safe_dump(doc))
settings.load_script(script)
assert settings.train_mode.currentData() == 'finetune'
assert initial.isEnabled() and not resume.isEnabled() and '040000' in initial.text()
assert '모델 불일치' in initial.text()
assert all(name in settings.train_help.text() for name in ('smolvla', 'act', '0부터'))
assert not settings.editor.dirty
config.write_text('{"policy":{"type":"act"}}')
settings.load_script(script)
assert initial.property('inputState') == 'ready' and '모델 불일치' not in initial.text()

QTest.keyClick(settings.train_mode, Qt.Key.Key_Down)
assert settings.editor.data()['execution']['mode'] == 'resume'
assert not initial.isEnabled() and resume.isEnabled()
assert resume.property('inputState') == 'missing' and '50000' in settings.train_help.text()
assert '040000' in initial.text() and '✓' not in initial.text()
settings.set_inputs({'checkpoint':'040000'})
assert resume.property('inputState') == 'ready'
assert yaml.safe_load(script.read_text()) == doc
assert json.loads(config.read_text()) == {'policy': {'type':'act'}}
''', tmp_path)


def test_training_json_save_preserves_official_fields_and_source_config(tmp_path):
    qt('''
import sys,json
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QFileDialog
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.training_json import TrainingJsonDialog
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('train','/no/worker','modules')
BackendJob.start=lambda *args,**kwargs:None
p.settings.set_inputs({'dataset':str(root/'dataset')})
old=root/'original.json';cfg={'policy':{'type':'act','device':'cpu','chunk_size':20},'steps':123,'custom_official_field':{'preserve':True}}
old.write_text(json.dumps(cfg));dialog=TrainingJsonDialog(p);dialog.load(old)
new=root/'saved.json';QFileDialog.getSaveFileName=lambda *args,**kw:(str(new),'')
dialog.save();saved=json.loads(new.read_text())
assert saved['policy']==dict(cfg['policy'],push_to_hub=False)
assert all(saved[k]==v for k,v in cfg.items() if k!='policy') and json.loads(old.read_text())==cfg
assert saved['dataset']['root']==str(root/'dataset')and saved['output_dir']==p.editor.data()['output']['directory']and saved['resume']is False
assert p.editor.data()['inputs']['training_config']==str(new)and p.editor.dirty
new=root/'scratch.json'
cfg['policy']['pretrained_path']=str(root/'previous')
dialog.text.setPlainText(json.dumps(cfg))
dialog.save()
assert 'pretrained_path' not in json.loads(new.read_text())['policy']
assert 'pretrained_path' not in json.loads(old.read_text())['policy']
dialog.reject();p.timer.stop();p.close()
''',tmp_path)

def test_bad_script_selection_cannot_run_the_previous_script(tmp_path):
    qt('''
import sys,yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('offline_validation','/no/worker','modules')
p.job.start=lambda *args,**kw:None
r=root/'good.yaml';r.write_text(yaml.safe_dump(p.editor.data()));p.settings.load_script(r)
p.job_finished({'ok':False,'error':{'message':'missing dataset'}})
wrong=root/'wrong.yaml';wrong.write_text('stage: train\\n')
try:p.settings.load_script(wrong)
except ValueError:pass
else:raise AssertionError('wrong stage accepted')
assert p.ready is None and not p.start_button.isEnabled()
p.editor.text.setPlainText('inputs: [broken');assert p.editor.dirty and not p.start_button.isEnabled()
p.timer.stop();p.close()
''',tmp_path)

def test_scene_task_populates_blank_script_but_preserves_user_functions_and_stale_replies(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);p=WorkflowPage('simulation_evaluation','/no/worker','modules');s=p.settings
s.set_inputs({'scene':'/chosen/scene.json'})
result={'status':'CONFIGURED','instruction':'Put red in cup.','functions':{'success':{'function':'pick_place.v8_evaluation','params':{'object':'red','target':'cup'}}}}
s.task_version=s.version;s.task_received({'ok':True,'result':result})
assert s.editor.data()['functions']==result['functions']
assert s.editor.data()['execution']['task_instruction']==result['instruction']
s.update(lambda doc:doc['functions']['success']['params'].update(target='my_cup'))
before=s.editor.text.toPlainText();s.task_version=s.version
s.task_received({'ok':True,'result':result});assert s.editor.text.toPlainText()==before
s.task_version=s.version-1
s.task_received({'ok':True,'result':result});assert s.editor.text.toPlainText()==before
assert not any(n in sys.modules for n in ('mujoco','isaaclab','torch','serial','real2sim_builder.authoring'))
p.timer.stop();p.close()
''',tmp_path)


# Pipeline selection sync

def test_source_and_followup_use_project_revision_selector_and_save_explicit_pin(tmp_path):
    pipeline_selection_sync_qt('''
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
rows[1]['calibration_set'] = dict(set_id='abcdef12345678', revision='v07', sha256='a'*64)
for row in rows:
 target=Path(row['scene']);target.parent.mkdir(parents=True,exist_ok=True);target.write_text('{}')
(root/'project.yaml').write_text('schema: real2sim.project/1')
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
 note = settings.revision_note.text()
 assert '12345678/v07' in note
 if stage=='source':
    assert 'Leader' in note
    settings.joint_correction.click()
    assert 'Real/Sim 보정 캘리브레이션 꺼짐' in settings.revision_note.text()
    settings.joint_correction.click()
 elif stage=='datagen':
    assert '추가 변환 없음' in note
 else:
    assert '관측' in note and '전송 없음' in note
    settings.scene_rows[0]['calibration_inputs'] = dict(device_profile='old-device.json')
    combo = settings.calibration_choices['calibration_configuration']
    combo.addItem('New',str(workspace/'devices/new/capture.yaml'))
    combo.setCurrentIndex(combo.count()-1)
    combo.activated.emit(combo.currentIndex())
    assert 'device_profile' not in settings.editor.data()['inputs']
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
 if stage=='real_evaluation':
    assert data['inputs']['calibration_configuration'].endswith('new/capture.yaml')
    assert 'device_profile' not in data['inputs']
 settings.close()
''',tmp_path)


def test_prepared_scene_calibration_note_describes_the_selected_mode():
    from robot_learning_workbench.ui.pipeline_scripts import prepared_scene_log

    inputs = {'scene': {'path':'scene.json'}, 'device_effective_calibration': {'path':'p2.json'},
              'calibration_set': dict(set_id='abcdefgh', revision='r12')}
    plan = dict(stage='real_evaluation', resolved_inputs=inputs)
    for mode, meaning in [('execute','역변환'), ('observe_only','전송 없음'), ('offline','오프라인'),
                          ('gripper_once','그리퍼만')]:
        plan['effective_settings'] = {'execution': {'mode': mode}}
        label = prepared_scene_log(plan)
        assert 'abcdefgh/r12' in label and meaning in label
    inputs.pop('device_effective_calibration')
    plan['effective_settings'] = {'execution': {'mode': 'observe_only'}}
    assert 'Real/Sim 보정 캘리브레이션 미적용' in prepared_scene_log(plan) and '전송 없음' in prepared_scene_log(plan)
    plan['effective_settings']['execution']['device_effective_enabled'] = False
    assert 'Real/Sim 보정 캘리브레이션 꺼짐' in prepared_scene_log(plan) and '전송 없음' in prepared_scene_log(plan)
    inputs['source_dataset'] = {'path':'recorded'}
    assert '기록 재생' in prepared_scene_log(dict(plan, stage='source'))


@pytest.mark.parametrize('stage',['annotation','datagen','simulation_evaluation'])
def test_yaml_engine_edit_then_scene_selection_uses_the_edited_engine(tmp_path,stage):
    pipeline_selection_sync_qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1])
p=WorkflowPage(STAGE,'/no/worker','modules');s=p.settings
row={'name':'Scene','revision':'r1','project':str(root/'project'),'scene':str(root/'project/export/scene.json'),
     'engines':['isaac','mujoco'],'engine_config':{'isaac':str(root/'isaac.json'),'mujoco':str(root/'mujoco.json')}}
for item in [row]:
 target=Path(item['scene']);target.parent.mkdir(parents=True,exist_ok=True);target.write_text('{}')
 project=Path(item['project']);project.mkdir(parents=True,exist_ok=True)
 (project/'project.yaml').write_text('schema: real2sim.project/1')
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
    pipeline_selection_sync_qt('''
import sys,yaml
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('datagen','/no/worker','modules');s=p.settings
script=root/'script.yaml';script.write_text(yaml.safe_dump(p.editor.data()));p.editor.load(script)
rows=[{'name':'Scene','revision':rev,'project':str(root/'project'),'scene':str(root/rev/'scene.json'),'engines':['mujoco'],'engine_config':{}}for rev in ('old','new')]
for item in rows:
 target=Path(item['scene']);target.parent.mkdir(parents=True,exist_ok=True);target.write_text('{}')
 project=Path(item['project']);project.mkdir(parents=True,exist_ok=True)
 (project/'project.yaml').write_text('schema: real2sim.project/1')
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
    pipeline_selection_sync_qt('''
import sys,yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('annotation','/no/worker','modules');s=p.settings
row={'name':'Scene','revision':'r','project':str(root),'scene':str(root/'scene.json'),'engines':['mujoco'],'engine_config':{}}
for item in [row]:
 target=Path(item['scene']);target.parent.mkdir(parents=True,exist_ok=True);target.write_text('{}')
 project=Path(item['project']);project.mkdir(parents=True,exist_ok=True)
 (project/'project.yaml').write_text('schema: real2sim.project/1')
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
    pipeline_selection_sync_qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage(STAGE,'/no/worker','modules');s=p.settings
row={'name':'Scene','revision':'r','project':str(root),'scene':str(root/'scene.json'),'engines':['mujoco','isaac'],
     'engine_config':{'mujoco':str(root/'mj.json'),'isaac':str(root/'is.json')}}
for item in [row]:
 target=Path(item['scene']);target.parent.mkdir(parents=True,exist_ok=True);target.write_text('{}')
 project=Path(item['project']);project.mkdir(parents=True,exist_ok=True)
 (project/'project.yaml').write_text('schema: real2sim.project/1')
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


# Policy paths

def test_qt_script_selector_keeps_root_and_leaf_without_backend_imports(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QFileDialog
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);p=WorkflowPage('offline_validation',sys.executable,'modules');p.editor.path=Path(sys.argv[1])/'r.yaml'
model = Path(sys.argv[1])/'checkpoints/000004/pretrained_model'
model.mkdir(parents=True)
(model/'config.json').write_text('{"type":"act"}')
for path in (model.parent, model):
 QFileDialog.getExistingDirectory=lambda *a,**kw:str(path)
 p.settings.choose_input('policy')
 assert p.editor.data()['inputs']['policy']==str(path)
 assert p.settings.selectors['policy'].toolTip()==str(path)
assert not any(n in sys.modules for n in ('torch','lerobot','mujoco','isaaclab'))
p.timer.stop();p.close()
''', tmp_path)


# Step command conflicts

def test_qt_step_pending_waits_for_matching_terminal_ack(tmp_path):
    qt('''
import sys,json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench import run
app=QApplication([]);root=Path(sys.argv[1]);folder=root/'run';folder.mkdir();(folder/'commands').mkdir()
(folder/'run.json').write_text(json.dumps(dict(run_id='run',request_id='request',status='running',phase='running',stage='annotation')))
p=WorkflowPage('annotation','/no/worker','modules');p.timer.stop()
p.handle=dict(run_id='run',request_id='request',run_dir=str(folder),output_path=str(root/'out'))
p.context={'episode_id':'one','env_index':0,'tick':1};sent=[]
def send(h,c):sent.append(c);return NS(status='accepted')
with patch.object(run,'send_command',side_effect=send):
 p.poll();p.command('step');p.command('step')
 assert len(sent)==1 and not p.commands['step'].isEnabled()
 cid=sent[0]['command_id']
 def ack(id_,status):
  with patch.object(run,'read_events',return_value=NS(items=[{'kind':'command_ack','payload':dict(command_id=id_,status=status)}],next_seq=1)):p.poll()
 ack('unrelated','completed');assert not p.commands['step'].isEnabled()
 ack(cid,'accepted');assert not p.commands['step'].isEnabled()
 ack(cid,'rejected');assert p.commands['step'].isEnabled()
 p.command('step');assert len(sent)==2
 ack(sent[-1]['command_id'],'completed');assert p.commands['step'].isEnabled()
 p.cancel_run();assert not p.commands['step'].isEnabled()or p.stop_requested
p.close()
''',tmp_path)


# Ui contracts

def test_live_source_and_observe_only_controls_are_distinct(tmp_path):
    import subprocess,os
    from test_qt_shell import UI
    code='''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.source_page import SourcePage
app=QApplication([])
p=SourcePage(sys.executable,'modules',Path(sys.argv[1]))
assert p.editor.data()['stage']=='source'
assert {'save','discard'}<=set(p.commands)
q=WorkflowPage('real_evaluation',sys.executable,'modules')
for page in (p,q):page.timer.stop();page.close()
'''
    result=subprocess.run([UI,'-B','-c',code,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert result.returncode==0,result.stderr

_MANUAL_ANNOTATION_QT = '''
import json
import sys
from pathlib import Path

from PyQt6.QtWidgets import QApplication
from robot_learning_workbench import run
from robot_learning_workbench.commands import control_commands, step_completed
from robot_learning_workbench.ui.workflow import WorkflowPage

app = QApplication([])
folder = Path(sys.argv[1]) / 'run'
for name in ('acks', 'commands'):
    (folder / name).mkdir(parents=True)
(folder / 'run.json').write_text(json.dumps({'run_id': folder.name, 'request_id': 'request',
                                           'stage': 'annotation', 'status': 'running', 'phase': 'running'}))
page = WorkflowPage('annotation', sys.executable, 'modules')
page.timer.stop()
page.sync_execution({'engine': 'mujoco', 'execution': {'mode': 'manual', 'env_num': 2}})
page.handle = {'run_id': folder.name, 'request_id': 'request', 'run_dir': str(folder),
               'output_path': str(folder.parent / 'out')}
page.context = {}
state = {'seq': 0, 'context': {}, 'seen_commands': set(), 'command_seq': 0}
control = {'steps': 0, 'paused': False, 'cancelled': False, 'marks': []}

def emit(event):
    run._stage_event(folder, state, event)

def frame(env, episode, tick):
    emit({'kind': 'status', 'payload': {'episode_id': episode, 'env_index': env,
                                        'tick': tick, 'progress': {'frames': tick}}})

def drain(tick):
    commands = run._poll_commands(folder, state, 'annotation')
    control_commands(commands, control, emit, tick=tick, episode_id='episode-a', env_index=0)
    return commands
'''

def test_qt_annotation_pause_and_resume_preserve_latest_frame_context(tmp_path):

    qt(_MANUAL_ANNOTATION_QT + '''
emit({'kind': 'status', 'payload': {'progress': {'summary': {'total_episodes': 3}, 'per_env': []}}})
frame(0, 'episode-a', 7)
page.poll()
for kind, paused in [('pause', True), ('resume', False)]:
    page.commands[kind].click()
    command, = drain(7)
    assert command['episode_id'] == 'episode-a' and command['env_index'] == 0
    assert control['paused'] is paused
    published = run.read_events(folder).items[-1]
    assert published['kind'] == 'status' and 'tick' not in published['payload']
    page.poll()
    assert (page.context.get('episode_id'), page.context.get('env_index'), page.context.get('tick')) == ('episode-a', 0, 7), page.context
page.close()
''', tmp_path)

def test_qt_annotation_marks_the_stepped_frame_without_waiting_for_telemetry(tmp_path):

    qt(_MANUAL_ANNOTATION_QT + '''
frame(0, 'episode-a', 7)
frame(1, 'episode-b', 3)
page.mark_frame.setValue(8)
page.poll()
assert not page.commands['mark'].isEnabled()
page.commands['step'].click()
step, = drain(7)
assert step['episode_id'] == 'episode-a' and step['env_index'] == 0

# Exercise the UI ACK path even when the next telemetry event has not arrived.
page.preview_env.setValue(1)
step_completed(control, emit, 8)
page.poll()
assert page.pending_step_id is None
assert not page.commands['mark'].isEnabled(), 'A step ACK belongs to the environment that requested it'
page.preview_env.setValue(0)
page.poll()
assert page.commands['mark'].isEnabled(), page.log.toPlainText()
page.commands['mark'].click()
mark, = drain(8)
assert mark['episode_id'] == 'episode-a' and mark['env_index'] == 0
assert control['event_marks'] == {'grasp': 8}

# Completion for the prior episode cannot make its frame markable in the new one.
page.commands['step'].click()
next_step, = drain(8)
assert next_step['episode_id'] == 'episode-a'
frame(0, 'episode-c', 1)
step_completed(control, emit, 9)
page.poll()
assert page.pending_step_id is None
assert page.context['episode_id'] == 'episode-c' and page.context['tick'] == 1
assert not page.commands['mark'].isEnabled()
page.close()
''', tmp_path)


# Ui restoration

def ui_restoration_qt(script,tmp_path):
    result=subprocess.run([UI,'-B','-c',script,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr

def test_source_shortcuts_target_existing_r03_commands_and_keep_script_dirty(tmp_path):
    ui_restoration_qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication,QFileDialog
from PyQt6.QtTest import QTest
from PyQt6.QtCore import Qt
from robot_learning_workbench.ui.source_page import SourcePage
app=QApplication([]);root=Path(sys.argv[1]);p=SourcePage('/no/worker','modules',root);p.show();app.processEvents()
seen=[];p.command=lambda kind:seen.append(kind)
p.commands['save'].setEnabled(True);p.commands['discard'].setEnabled(True)
p.viewer.setFocus();QTest.keyClick(p.viewer,Qt.Key.Key_Right);QTest.keyClick(p.viewer,Qt.Key.Key_Left)
assert seen==['save','discard']
p.settings.yaml_button.click();app.processEvents();dialog=p.settings.yaml_dialog
assert dialog.isVisible()and p.editor.window() is dialog and p.settings.layout().indexOf(p.editor)==-1
document=p.editor.text.document();header,body=p.editor.text.toPlainText().split('schema_version:',1)
assert header.startswith('# Source Demo 사용 안내') and 'resume' in header
assert 'scene.json' in header and 'task_object' in header
assert 'placement.fixed_xy' in header and 'placement.random_workspace' in header
assert '#' not in body
comment=document.firstBlock().layout().formats()[0].format.foreground().color()
key=document.findBlockByLineNumber(header.count('\\n')).layout().formats()[0].format.foreground().color()
assert comment!=key
p.editor.text.setPlainText(p.editor.text.toPlainText().replace('num_episodes: 10','num_episodes: 3'))
dialog.close();p.settings.yaml_button.click();app.processEvents()
assert dialog.isVisible()and p.editor.data()['execution']['num_episodes']==3
dialog.close()
assert p.editor.dirty and not p.start_button.isEnabled()
p.settings.update_choice('single_task','Pick up the red block.')
p.settings.update_choice('scene',str(root/'my-scene'))
p.settings.joint_correction.setChecked(False)
assert p.editor.text.toPlainText().startswith(header)
target=root/'scripts'/'source'/'custom.yaml';requests=[];parents=[]
p.job.start=lambda operation,**kw:requests.append((operation,kw))
QFileDialog.getSaveFileName=lambda parent,*args: (parents.append(parent) or str(target),'')
p.settings.yaml_button.click();dialog.save_button.click()
assert parents==[dialog] and not dialog.isVisible()
assert requests==[('prepare',{'path':str(target),'modules':'modules'})]
assert not p.editor.dirty and 'num_episodes: 3' in target.read_text()
p.timer.stop();p.close()
''',tmp_path)
    from robot_learning_workbench.recipe import read_recipe
    doc = read_recipe(tmp_path/'scripts'/'source'/'custom.yaml')
    assert doc.spec.execution['num_episodes'] == 3
    assert doc.spec.execution['device_effective_enabled'] is False

def test_source_recipe_guide_preserves_saved_comments_without_editing_file(tmp_path):
    ui_restoration_qt('''
from pathlib import Path
import sys
import yaml
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.source_page import SourcePage
BackendJob.start=lambda *args,**kwargs:None
app=QApplication([]);root=Path(sys.argv[1]);page=SourcePage('/no/worker','modules',root)
current=page.settings.default_script()
guide,body=current.split('schema_version:',1)
custom='# Source Demo 사용 안내\\n# 사용자가 수정한 안내\\n'
body='# 나의 배치 메모\\nschema_version:'+body
for name,header in (('custom',custom),('plain',''),('current',guide)):
    path=root/(name+'.yaml')
    original=header+body
    path.write_text(original)
    page.settings.load_script(path)
    displayed=page.editor.text.toPlainText()
    assert displayed==(header or guide)+body,name
    assert displayed.count('# Source Demo 사용 안내')==1
    assert page.editor.data()==yaml.safe_load(original)
    assert not page.editor.dirty and path.read_text()==original
page.busy=False
page.ready={'recipe_sha256':page.editor.saved_sha256}
requests=[]
page.client.start_prepared=lambda *a:requests.append('start')
page.job.start=lambda *a,**kw:requests.append('prepare')
path.write_text(original+'# external change\\n')
page.start_run()
page.start_run()
assert not requests and page.ready is None
page.timer.stop();page.close()
''',tmp_path)


def test_script_save_as_preserves_relative_inputs_and_occupied_output_name(tmp_path, monkeypatch):
    qt('''
from pathlib import Path
import sys, yaml
from PyQt6.QtWidgets import QApplication, QComboBox, QFileDialog
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.pipeline_scripts import rebase_paths
from robot_learning_workbench.ui.source_settings import SourceSettings

app = QApplication([])
root = Path(sys.argv[1])
BackendJob.start = lambda *a, **kw: None
engine = QComboBox()
engine.addItem('mujoco')
panel = SourceSettings(sys.executable, root, engine)
base = root/'recipes'
base.mkdir()
link = base/'demo'
link.symlink_to(root/'missing')
source = base/'original.yaml'
data = panel.editor.data()
data['inputs'] = {'scene':'../scene','engine_config':'./engine.yaml'}
data['execution']['single_task'] = 'Pick up the block.'
data['output'] = {'directory':'demo'}
original = yaml.safe_dump(data)
source.write_text(original)
panel.load_script(source)
buffer = panel.editor.text.toPlainText()
target = root/'saved'/'taken.yaml'
target.parent.mkdir()
target.symlink_to(root/'nowhere')
errors = []
panel.error.connect(errors.append)
QFileDialog.getSaveFileName = lambda *args: (str(target), '')
assert not panel.save_and_apply()
assert '이미 있는 이름입니다' in errors[-1] and str(target) in errors[-1]
assert target.is_symlink() and not (root/'nowhere').exists()
assert panel.editor.text.toPlainText() == buffer and not panel.editor.dirty
target = root/'saved'/'trial.yaml'
assert panel.save_and_apply()
saved = yaml.safe_load(target.read_text())
assert saved['inputs'] == {'scene':str(root/'scene'),'engine_config':str(base/'engine.yaml')}
assert saved['output']['directory'] == str(link) and link.is_symlink()
assert source.read_text() == original and not (root/'missing').exists()
other = dict(inputs=dict(datasets=['../a','b','hf://fixture/data'], revision='hash'))
assert rebase_paths(other, base)['inputs'] == dict(datasets=[str(root/'a'),str(base/'b'),'hf://fixture/data'], revision='hash')
''', tmp_path)
    doc = run.read_recipe(tmp_path/'saved/trial.yaml')
    output = tmp_path/'recipes/demo'
    monkeypatch.setattr(run.subprocess, 'Popen', lambda *a, **kw: pytest.fail('occupied output launched a worker'))
    with pytest.raises(run.RunError, match='이미 있는 이름입니다') as caught:
        run.start(run.StartRequest('save-as', doc.path, doc.sha256, 'source', output))
    assert str(output) in str(caught.value)
    assert not (output.parent/'.workbench-runs').exists()


def test_source_voice_follows_worker_reset_retry_and_durable_save(tmp_path):
    ui_restoration_qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.source_page import SourcePage
BackendJob.start=lambda *args,**kwargs:None
app=QApplication([]);page=SourcePage('/no/worker','modules',Path(sys.argv[1]))
heard=[]
page.speak_source=heard.append
page.editor.path=Path('source.yaml')
page.client.running=True
def event(kind,**payload):page.received({'kind':kind,'payload':payload})
def phase(name,number):
    event('status',progress={'source_phase':name,'source_episode_number':number})
phase('resetting',4)
assert '초기화 중' in page.progress_text.text()
phase('recording',4)
for tick in range(1,5):event('status',episode_id='source-8',env_index=0,tick=tick)
page.client.send=lambda *args,**kwargs:'discard-id'
page.command('discard')
event('command_ack',command_id='discard-id',status='completed',applied_tick=4)
assert heard==['Resetting.','Episode 4.']
phase('discarded',4);phase('resetting',4);phase('recording',4)
event('status',episode_id='source-9',env_index=0,tick=1)
page.client.send=lambda *args,**kwargs:'save-id'
page.command('save')
event('command_ack',command_id='save-id',status='completed',applied_tick=1)
assert heard[-1]=='Episode 4.'
event('episode_committed',episode_id='source-9')
event('episode_committed',episode_id='source-9')
phase('resetting',5);phase('recording',5)
assert heard==['Resetting.','Episode 4.','Discarded.',
               'Resetting.','Episode 4.','Saved.',
               'Resetting.','Episode 5.']
page.pending_commands.add('rejected-id')
event('command_ack',command_id='rejected-id',status='rejected',reason='test')
assert heard[-1]=='Rejected.'
page.client.cancel_requested=True
phase('resetting',6)
assert heard[-1]=='Rejected.'
page.timer.stop();page.close()
''',tmp_path)

def test_prepare_response_cannot_override_edits_made_during_check(tmp_path):
    ui_restoration_qt('''
from pathlib import Path
import sys,hashlib
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);r=root/'r.yaml';r.write_text('schema_version: 1\\nstage: datagen\\nengine: mujoco\\ninputs: {}\\nexecution: {num_episodes: 1}\\noutput: {directory: data}\\n')
p=WorkflowPage('datagen','/no/worker','modules');p.job.start=lambda *a,**k:None;p.settings.load_script(r);p.operation='prepare';p.busy=True
sha=hashlib.sha256(r.read_bytes()).hexdigest();p.editor.text.appendPlainText('# edit while preparing')
p.job_finished({'ok':True,'result':{'runnable':True,'state':'runtime_ready','reason':'ready','recipe_sha256':sha,'prepared_sha256':'old-check'}})
assert p.ready is None and not p.start_button.isEnabled() and p.editor.dirty
p.settings.load_script(r);r.unlink();p.operation='prepare'
p.job_finished({'ok':True,'result':{'runnable':True,'state':'runtime_ready','reason':'ready','recipe_sha256':sha,'prepared_sha256':'old-check'}})
assert p.ready is None and not p.start_button.isEnabled() and ('Recipe'in p.state.text()or 'r.yaml'in p.state.text())
p.timer.stop();p.close()
''',tmp_path)

def test_datagen_handoff_requires_explicit_start_and_completed_result(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication, QMessageBox
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui import workflow, paths
app = QApplication([])
root = Path(sys.argv[1])
requests = []
BackendJob.start = lambda self, op, **kw: requests.append(op)
QMessageBox.information = lambda *args: None
w = Window('/no/worker', root/'modules', root/'space')
w.show()
w.tabs.setCurrentIndex(2)
p = w.workflows['datagen']
draft = root/'target.yaml'
draft.write_text(p.editor.text.toPlainText())
w.curation.datagen_requested.emit(str(draft))
assert w.stack.currentWidget() is p and p.busy and requests[-1] == 'prepare'
assert 'start' not in requests
p.job_finished({'ok':False, 'error':{'message':'fixture'}})
p.editor.text.appendPlainText('# pending')
w.curation.datagen_requested.emit(str(draft))
assert '# pending' in p.editor.text.toPlainText() and not p.busy
p.poll = lambda: None
p.active = lambda: False
paths.run_result_path = workflow.run_result_path = lambda _: root/'generated'
p.handle = {'run_id':'worker'}
p._verified_terminal = 'worker'
for status in ['cancelled','failed','completed']:
    p.observed_status = status
    p.operation = 'terminal_catalog'
    p.job_finished({'ok': True, 'result':{'inspection':{'episodes':['ep'], 'unresolved_source_intents':[]}}})
    assert p.followup.isVisible() == (status == 'completed')
p.followup.click()
assert w.curation.mix_dialog.sources.item(0,1).text() == str(root/'generated')
assert 'start' not in requests
''',tmp_path)


def test_mix_to_train_never_repins_replaced_dataset_or_overwrites_a_new_selection(tmp_path):
    import json
    from test_dataset_publication import _mix_fixture
    from robot_learning_workbench.data.native import load_catalog
    from robot_learning_workbench.ui.operations import execute

    spec = _mix_fixture(tmp_path)
    def publish(name):
        args = dict(workspace=str(tmp_path), base_dir=str(tmp_path),
                    recipe=dict(spec, output={'directory':name}))
        args['expected_plan'] = execute(dict(operation='mix_preview', arguments=args))
        return execute(dict(operation='mix_publish', arguments=args))

    first = publish('A')
    publish('B')
    a, b = [load_catalog(tmp_path/name) for name in ('A', 'B')]
    assert a.identity != b.identity
    (tmp_path/'receipt.json').write_text(json.dumps(first))
    qt(r'''
import json, sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication, QMessageBox
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui import pipeline_settings
BackendJob.start = lambda *args, **kwargs: None
app = QApplication([])
root = Path(sys.argv[1])
a, b = root/'A', root/'B'
w = Window('/no/worker', root/'modules', root)
w.show()
w.tabs.setCurrentIndex(2)
w.curation_shortcut.click()
w.curation.mix_button.click()
train = w.workflows['train']
train.settings.set_inputs({'dataset':'old selection'})
d = w.curation.mix_dialog
reply = json.loads((root/'receipt.json').read_text())
d.job = BackendJob('/no/worker', d)
d.publishing = True
d.finished_job(d.job, dict(ok=True, result=reply))
assert d.train_button.isEnabled()
warnings = []
QMessageBox.warning = lambda _, title, text: warnings.append(text)
QMessageBox.question = lambda *a, **kw: QMessageBox.StandardButton.Yes
def swap():
    a.rename(root/'hold')
    b.rename(a)
    (root/'hold').rename(b)
def draft():
    return train.editor.text.toPlainText(), train.settings.version, train.editor.dirty
before = draft()
swap()
d.train_button.click()
assert draft() == before and d.isVisible() and '다시 선택' in warnings.pop()
swap()
tasks = a/'meta/tasks.parquet'
original = tasks.read_bytes()
tasks.write_bytes(original + b'modified')
d.train_button.click()
assert draft() == before and d.isVisible() and '다시 선택' in warnings.pop()
tasks.write_bytes(original)
bind = pipeline_settings.bind_result_inputs
def swap_at_binding(*args, **kwargs):
    swap()
    bind(*args, **kwargs)
pipeline_settings.bind_result_inputs = swap_at_binding
d.train_button.click()
assert draft() == before and d.isVisible() and '다시 선택' in warnings.pop()
swap()
pipeline_settings.bind_result_inputs = bind
def changed(*args, **kwargs):
    train.settings.set_inputs({'dataset':'new selection'})
    return QMessageBox.StandardButton.Yes
QMessageBox.question = changed
d.train_button.click()
assert train.editor.data()['inputs']['dataset'] == 'new selection' and d.isVisible()
QMessageBox.question = lambda *a, **kw: QMessageBox.StandardButton.Yes
d.train_button.click()
assert not d.isVisible()
data = train.editor.data()
assert data['inputs']['dataset'] == str(a)
assert data['input_identities']['dataset'] == reply['publication']['pin']
assert not {'torch','lerobot'} & set(sys.modules)
''', tmp_path)
    assert first['publication']['identity'] == vars(a.identity)
    assert first['publication']['plan_sha256'] == a.metadata['mix']['plan_sha256']


def test_mixed_dataset_handoff_preserves_drafts_and_invalidates_stale_preflight(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication, QMessageBox
from robot_learning_workbench.recipe_inputs import mixed_dataset_selection
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
BackendJob.start = lambda *args, **kwargs: None
app = QApplication([])
root = Path(sys.argv[1])
output = root / "mix"
(output / "meta").mkdir(parents=True)
(output / "meta/info.json").write_text("{}")
(output / "workbench.json").write_text('{"dataset_id":"published"}')
w = Window("/no/worker", root/"modules", root/"space")
w.show()
w.tabs.setCurrentIndex(2)
w.curation_shortcut.click()
w.curation.mix_button.click()
page = w.workflows["train"]
page.settings.set_inputs({"dataset": "other"})
dialog = w.curation.mix_dialog
dialog.published = str(output)
dialog.publication = mixed_dataset_selection(output)
QMessageBox.question = lambda *a, **kw: QMessageBox.StandardButton.No
dialog.train_requested.emit(str(output))
assert page.editor.data()["inputs"]["dataset"] == "other" and dialog.isVisible()
QMessageBox.question = lambda *a, **kw: QMessageBox.StandardButton.Yes
dialog.train_requested.emit(str(output))
assert page.editor.data()["inputs"]["dataset"] == str(output)
assert w.stack.currentWidget() is page and not dialog.isVisible()
def load_saved():
    script = root / "train.yaml"
    script.write_text(page.editor.text.toPlainText())
    page.editor.load(script)
load_saved()
page.apply_script(page.editor.path)
check = dict(status="warning",name="출처",expected="관절 순서",actual="미기록",fix="원본 확인")
report = dict(training_preflight=dict(status="warning",checks=[check]),
              recipe_sha256=page.editor.saved_sha256,runnable=True,state="runtime_ready",plan={})
page.job_finished(dict(ok=True,result=report))
for size in [(1320,900),(1920,1080)]:
    w.resize(*size)
    app.processEvents()
    assert page.ready and page.preflight.isVisible(), page.state.text()
    assert page.preflight.topLevelItem(0).text(0) == "확인 필요"
    assert page.preflight.width() > 400
page.apply_script(page.editor.path)
page.settings.set_inputs({"dataset":"new"})
page.job_finished(dict(ok=True,result=report))
assert not page.ready and page.preflight.isHidden() and not page.start_button.isEnabled()
load_saved()
page.apply_script(page.editor.path)
page.job_finished(dict(ok=False,error={"message":"split val"}))
assert page.preflight.topLevelItem(0).text(0) == "실행 불가"
assert not page.ready and page.preflight.topLevelItem(0).text(3) == "split val"
page.start_button.click()
assert page.operation == "prepare" and not page.ready and not page.handle
''', tmp_path)


def test_source_preview_and_training_primary_settings_match_original_priorities(tmp_path):
    ui_restoration_qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'space');w.resize(1320,900);w.show();w.tabs.setCurrentIndex(2);w.navigation.setCurrentRow(w.page_rows['Source Demo']);app.processEvents()
p=w.workflows['source'];assert p.previews['side'].height()>=250
w.navigation.setCurrentRow(w.page_rows['모델 학습']);app.processEvents();t=w.workflows['train']
assert not t.editor.isVisible()and t.settings.selectors['training_config'].isVisible()
assert not hasattr(t,'training_settings')
w.close();app.processEvents()
''',tmp_path)


# Worker exit integration

@pytest.mark.parametrize('code', [0, 7])
def test_actual_producer_exit_backend_and_qt_display_agree(tmp_path, monkeypatch, code):
    handle, _ = claim_without_spawn(tmp_path, monkeypatch)
    (tmp_path / 'handle.json').write_text(json.dumps(run._plain(handle)))
    producer = tmp_path / 'producer.py'
    producer.write_text('''import sys
from pathlib import Path
from robot_learning_workbench import run
from robot_learning_workbench.data import native
sys.path.insert(0,TESTS)
from test_native_dataset import episode
from test_native_dataset import execution
request=run.load_worker_request(Path(sys.argv[1]))
def publish(plan,*,events,commands):
    with native.NativeRun(plan.output_path,execution()) as writer:
        segment=writer.segment('published')
        segment.write_episode(episode(),episode_id='kept')
        segment.commit()
    return run.StageResult('completed',(str(plan.output_path),),completed_episodes=1,
                           attempt_summary={'latest':{'success':False},'successes':0,'failures':1})
result=run.execute(request,_runner=publish)
assert result.status=='completed',result
(request.run_dir/'producer-ready').touch()
sys.stdin.read()
raise SystemExit(EXIT)
'''.replace('TESTS', repr(str(Path(__file__).parent))).replace('EXIT', str(code)))
    pipeline_selection_sync_qt('''
import hashlib,json,subprocess,sys,threading,time
from dataclasses import asdict
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench import run
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.session_client import SessionClient
from robot_learning_workbench.ui.operations import run_outcome
app=QApplication([]);root=Path(sys.argv[1]);handle=json.loads((root/'handle.json').read_text());folder=Path(handle['run_dir'])
child=subprocess.Popen([BACKEND,'-B',str(root/'producer.py'),str(folder)],stdin=subprocess.PIPE)
monitor=threading.Thread(target=run._monitor,args=(child,folder));monitor.start()
p=WorkflowPage('offline_validation','/no/worker','modules');p.timer.stop()
client=SessionClient('/no/worker','modules');client.timer.stop();errors=[];terminal=[]
client.error.connect(errors.append);client.terminal.connect(terminal.append)
try:
 deadline=time.monotonic()+15
 while not (folder/'producer-ready').exists():
  assert time.monotonic()<deadline and child.poll() is None
  time.sleep(.02)
 original={str(f.relative_to(root/'output')):hashlib.sha256(f.read_bytes()).hexdigest()for f in(root/'output').rglob('*')if f.is_file()}
 before=run.read_status(folder);assert before.status=='completed'and before.exit_code is None
 p.handle={**handle,'output_path':str(root/'output')};p.poll();before_text=p.state.text()
 assert '종료 미확인'in before_text
 client.handle=handle;client.running=True;client.stage='train';client.poll()
 assert terminal==['completed']and not client.active()and not errors
 child.stdin.close();monitor.join(timeout=10);assert not monitor.is_alive()
 state=run.read_status(folder);assert child.returncode==CODE and state.exit_code==CODE
 backend=subprocess.run([BACKEND,'-B','-m','robot_learning_workbench.cli','status',str(folder)],capture_output=True,text=True,timeout=10)
 assert backend.returncode==0,backend.stderr
 backend_state=json.loads(backend.stdout);assert backend_state['exit_code']==CODE and backend_state['status']=='completed'
 outcome=run_outcome({**json.loads((folder/'run.json').read_text()),**asdict(state)})
 assert outcome['worker_finished']and outcome['process_finished']and outcome['exit_code']==CODE
 assert outcome['task_success']is False and outcome['successes']==0
 p.poll();after_text=p.state.text()
 client.poll();client.poll()
 assert len(errors)==int(bool(CODE))and (not CODE or str(CODE)in errors[0])
 assert terminal==['completed']  # Exit diagnostics do not re-publish the task result.
 assert 'exit '+str(CODE)in after_text and ('비정상 종료'in after_text)==bool(CODE)
 assert 'Task 성공 0 / 실패 1'in after_text
 assert {str(f.relative_to(root/'output')):hashlib.sha256(f.read_bytes()).hexdigest()for f in(root/'output').rglob('*')if f.is_file()}==original
 assert json.loads((folder/'process_exit.json').read_text())['pid']==json.loads((folder/'run.json').read_text())['worker_identity']['pid']
 (root/'ui-backend.json').write_text(json.dumps({'before':before_text,'after':after_text,'backend':backend_state,'actual_returncode':child.returncode},ensure_ascii=False))
finally:
 if child.poll() is None:
  if not child.stdin.closed:child.stdin.close()
  child.wait(timeout=10)
 monitor.join(timeout=10);p.close()
'''.replace('BACKEND', repr(sys.executable)).replace('CODE', str(code)), tmp_path)
    from robot_learning_workbench.data import native
    catalog = native.load_catalog(tmp_path / 'output')
    assert len(catalog.episodes) == 1 and catalog.episodes[0].episode_id == 'kept'
    assert native.read_array(catalog.episodes[0], 'actions').shape == (3, 7)


# Workflow lifecycle

def test_training_loss_uses_only_the_current_runs_official_log(tmp_path):
    pipeline_selection_sync_qt('''
import json,sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage

app=QApplication([]);root=Path(sys.argv[1]);page=WorkflowPage('train','/no/worker','modules');page.timer.stop()
for name,text in [('old','step:200 loss:0.05\\nstep:400 loss:0.02\\n'),('new','step:200 loss:6.29\\n')]:
    from robot_learning_workbench.run import output_reservation_path
    output=root/name
    output.mkdir()
    run=root/(name+'-run')
    run.mkdir()
    owner=dict(run_id=run.name, request_id=name, output_generation=run.name, status='running', phase='running')
    (run/'run.json').write_text(json.dumps(owner))
    output_reservation_path(output).write_text(json.dumps(owner))
    output.with_suffix('.official.log').write_text(text)
    output.with_suffix('.training-intent.json').write_text(json.dumps({'config': {'log_freq': 200}}))
    page.operation='start'
    page.job_finished({'ok': True, 'result': dict(owner, run_dir=str(run), output_path=str(output))})
    page.show_loss()
    expected=([0.05,0.02] if name=='old' else [6.29])
    assert [point['loss'] for point in page.loss_chart.points]==expected
assert not page.loss_chart.grab().isNull()
''',tmp_path)

@pytest.mark.parametrize('previous',[False,True])
def test_stop_during_start_targets_only_the_late_new_run(tmp_path,previous):
    pipeline_selection_sync_qt('''
import json,sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('offline_validation','/no/worker','modules');p.timer.stop()
def run(name,status):
 folder=root/name;folder.mkdir();(folder/'commands').mkdir()
 handle={'run_id':name,'request_id':name+'-request','run_dir':str(folder),'output_path':str(root/(name+'-output'))}
 (folder/'run.json').write_text(json.dumps(dict(stage='offline_validation',status=status,phase='running',request_id=handle['request_id'],run_id=name,completed_episodes=0)))
 return handle
from robot_learning_workbench.ipc import command_rows
old=run('previous','completed');new=run('new','running')
if PREVIOUS:p.handle=old
p.operation='start';p.busy=True;p.buttons()
p.cancel_button.click();p.poll()
assert not command_rows(root/'previous')
assert '취소'in p.state.text()or '중단'in p.state.text()
p.job_finished({'ok':True,'result':new})
commands=command_rows(root/'new')
assert len(commands)==1 and commands[0]['payload']['kind']=='cancel'
assert not command_rows(root/'previous')
assert '취소'in p.state.text()or '중단'in p.state.text()
p.cancel_run();assert len(command_rows(root/'new'))==1
p.poll();assert '중단'in p.state.text()and not p.cancel_button.isEnabled()
data=json.loads((root/'new/run.json').read_text());data.update(status='cancelled',phase='terminal');(root/'new/run.json').write_text(json.dumps(data))
p.poll();assert not p.active()and not p.cancel_button.isEnabled()
p.close()
'''.replace('PREVIOUS',repr(previous)),tmp_path)

def test_failed_start_releases_pending_stop_without_a_phantom_run(tmp_path):
    pipeline_selection_sync_qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);p=WorkflowPage('offline_validation','/no/worker','modules');p.timer.stop()
p.operation='start';p.busy=True;p.cancel_run()
p.job_finished({'ok':False,'error':{'message':'start failed'}})
assert p.handle is None and not p.active()and not p.cancel_button.isEnabled()
assert p.operation is None and 'start failed'in p.state.text()
p.close()
''',tmp_path)

def test_cancel_delivery_retry_reuses_the_same_command_id(tmp_path):
    pipeline_selection_sync_qt('''
import sys,json
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench import run
app=QApplication([]);root=Path(sys.argv[1]);folder=root/'run';folder.mkdir();(folder/'commands').mkdir()
(folder/'run.json').write_text(json.dumps(dict(run_id='run',request_id='request',status='running',phase='running')))
p=WorkflowPage('offline_validation','/no/worker','modules');p.timer.stop();p.handle={'run_id':'run','request_id':'request','run_dir':str(folder),'output_path':str(root/'output')}
send=run.send_command;ids=[]
def controlled(handle,command):
 ids.append(command['command_id'])
 if len(ids)==1:raise OSError('controlled write error')
 return send(handle,command)
with patch.object(run,'send_command',side_effect=controlled):
 p.cancel_run();assert p.cancel_button.isEnabled()and '전달 실패'in p.state.text()
 p.cancel_run();assert not p.cancel_button.isEnabled()
from robot_learning_workbench.ipc import command_rows
assert len(ids)==2 and ids[0]==ids[1]and len(command_rows(folder))==1
p.close()
''',tmp_path)

def test_new_start_discards_previous_terminal_handle_before_waiting(tmp_path):
    pipeline_selection_sync_qt('''
import sys,json,yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('offline_validation','/no/worker','modules');p.timer.stop()
folder=root/'old';folder.mkdir();(folder/'run.json').write_text(json.dumps(dict(status='completed',phase='terminal',request_id='old-request')))
p.handle={'run_id':'old','request_id':'old-request','run_dir':str(folder),'output_path':str(root/'old-output')}
script=root/'r.yaml';script.write_text(yaml.safe_dump(p.editor.data()));p.editor.load(script);p.ready={'recipe_sha256':p.editor.saved_sha256,'prepared_sha256':'plan'}
requests=[];p.job.start=lambda op,**kw:requests.append((op,kw));p.start_run()
assert p.handle is None and p.operation=='start'and p.active()and requests[-1][0]=='start'
p.cancel_run();p.job_finished({'ok':False,'error':{'message':'controlled start failure'}});p.close()
''',tmp_path)

def test_window_close_remembers_stop_before_a_handle_exists(tmp_path):
    pipeline_selection_sync_qt('''
from types import SimpleNamespace
from unittest.mock import Mock
from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.app import Window
app=QApplication([]);p=WorkflowPage('offline_validation','/no/worker','modules');p.timer.stop()
p.operation='start';p.busy=True
capture=SimpleNamespace(active=lambda:False,after_materials_save=None)
owner = QMainWindow()
owner.setCentralWidget(QWidget())
owner.workflows = {'validation': p}
owner.sessions = {'capture': capture, 'real_sim': SimpleNamespace(active=lambda: False, catalog_timer=Mock())}
owner.curation = SimpleNamespace(close_review=Mock())
owner.comparison_dialog = None
owner.closing = False
owner.close_timeout_s = Window.close_timeout_s
owner.close_timer = Mock()
owner.wait_to_close = Window.wait_to_close.__get__(owner)
event = Mock()
Window.closeEvent(owner, event)
event.ignore.assert_called_once()
owner.close_timer.start.assert_called_once_with(100)
assert p.stop_requested and p.handle is None
p.job_finished({'ok':False,'error':{'message':'controlled failure'}});p.close()
''',tmp_path)

@pytest.mark.parametrize('snapshot',[True,False])
def test_reopen_restores_saved_manual_vector_settings_without_start_or_source_write(tmp_path,snapshot):
    pipeline_selection_sync_qt('''
import sys,json,yaml,hashlib
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QFileDialog
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.run import StartRequest,WorkerRequest,_plain
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('annotation','/no/worker','modules');p.timer.stop()
data=dict(schema_version=1,stage='annotation',engine='isaaclab',inputs={'dataset':'./source','scene':'./scene.json'},execution={'mode':'manual','env_num':4},functions={'acceptance':{'function':'pick_place.annotation','params':{'object':'red','target':'cup'}},'signals':{'grasp':{'function':'pick_place.stable_grasp','params':{'object':'red'}}}},output={'directory':'./output'})
original=root/'original.yaml';original.write_text(yaml.safe_dump(data));raw=original.read_bytes()
folder=root/'saved-run';folder.mkdir();(folder/'commands').mkdir()
req=StartRequest('request',original,hashlib.sha256(raw).hexdigest(),'annotation',root/'output')
(folder/'worker_request.json').write_text(json.dumps(_plain(WorkerRequest(req,folder.name,folder,sys.executable,'fixture'))))
(folder/'run.json').write_text(json.dumps(dict(run_id=folder.name,request_id='request',stage='annotation',status='running',phase='running',completed_episodes=0)))
if SNAPSHOT:
 (folder/'prepared.json').write_text(json.dumps({'saved_yaml':{'recipe':raw.decode()}}));original.write_text('stage: source\\n')
before={str(f):f.read_bytes()for f in(folder/'worker_request.json',folder/'run.json',original)}
requests=[];p.job.start=lambda *a,**k:requests.append((a,k));QFileDialog.getExistingDirectory=lambda *a,**k:str(folder)
p.reopen_run()
assert p.handle is not None and p.handle['run_id']==folder.name
assert p.execution['mode']=='manual'and p.engine.currentText()=='isaaclab'and p.preview_env.maximum()==3
assert not p.manual_controls.isHidden()and p.mark_event.currentText()=='grasp'
assert p.editor.path is None and p.editor.dirty
assert p.editor.data()['inputs']['dataset']==str(root/'source')
assert all(Path(f).read_bytes()==value for f,value in before.items())and not requests
assert p.ready is None and not p.start_button.isEnabled()
status=json.loads((folder/'run.json').read_text());status.update(status='cancelled',phase='terminal');(folder/'run.json').write_text(json.dumps(status))
p.close()
'''.replace('SNAPSHOT',repr(snapshot)),tmp_path)

def test_reopen_rejects_changed_snapshot_before_attaching(tmp_path):
    pipeline_selection_sync_qt('''
import sys,json,hashlib
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QFileDialog
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.run import StartRequest,WorkerRequest,_plain
app=QApplication([]);root=Path(sys.argv[1]);p=WorkflowPage('annotation','/no/worker','modules');p.timer.stop()
original=root/'original.yaml';original.write_text('schema_version: 1\\nstage: annotation\\nengine: mujoco\\ninputs: {dataset: source}\\nexecution: {mode: auto}\\nfunctions: {acceptance: {function: pick_place.annotation, params: {object: red, target: cup}}}\\noutput: {directory: output}\\n')
folder=root/'saved-run';folder.mkdir();req=StartRequest('request',original,hashlib.sha256(original.read_bytes()).hexdigest(),'annotation',root/'output')
(folder/'worker_request.json').write_text(json.dumps(_plain(WorkerRequest(req,folder.name,folder,sys.executable,'fixture'))))
(folder/'run.json').write_text(json.dumps(dict(run_id=folder.name,request_id='request',stage='annotation',status='completed',phase='terminal')))
(folder/'prepared.json').write_text(json.dumps({'saved_yaml':{'recipe':original.read_text()+'# changed\\n'}}))
QFileDialog.getExistingDirectory=lambda *a,**k:str(folder);p.reopen_run()
assert p.handle is None and not p.active()and not p.start_button.isEnabled()
assert '변경'in p.state.text()or 'identity'in p.state.text()
p.close()
''',tmp_path)

def test_reused_output_path_cannot_show_new_report_in_old_evaluation(tmp_path):
    pipeline_selection_sync_qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench import run
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);output=root/'evaluation';output.mkdir()
(output/'hardware-report.json').write_text('{}')
page=WorkflowPage('real_evaluation','/no/worker','modules');page.timer.stop()
page.handle={'run_dir':str(root/'previous'),'run_id':'previous','output_path':str(output)}
run._atomic(run.output_reservation_path(output),{'run_dir':str(root/'current'),'run_id':'current','output_generation':'current'})
requests=[];page.job.start=lambda *a,**kw:requests.append(a)
page.verify_terminal_output();page.open_result()
assert not requests and '다른 실행' in page.dataset_state and '다른 실행' in page.state.text()
page.handle=None;page.close()
''',tmp_path)

def test_real_observation_frame_count_in_running_and_terminal_ui(tmp_path):
    pipeline_selection_sync_qt('''
import json,sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);page=WorkflowPage('real_evaluation','/no/worker','modules');page.timer.stop();page.context={}
page.handle={'run_id':'run','request_id':'request','run_dir':str(root),'output_path':str(root/'output')}
record=dict(status='running',phase='running',request_id='request',run_id='run',completed_episodes=0,progress={'measured_frames':2})
(root/'run.json').write_text(json.dumps(record))
page.poll()
assert page.progress_text.text()=='관측 2 프레임',(page.progress_text.text(),page.state.text())
record.update(status='completed',phase='terminal',attempt_summary={'frames':3})
(root/'run.json').write_text(json.dumps(record))
page.poll()
assert '관측 3 프레임' in page.state.text(),page.state.text()
assert 'Episode' not in page.state.text()
record.update(status='failed',attempt_summary=None,progress={
    'measured_frames':1, 'real_eval_state':'recording', 'target':'attempt1', 'round':1, 'episodes':10})
(root/'run.json').write_text(json.dumps(record))
page.operation='terminal_hardware'
page.job_finished({'ok':True,'result':{'status':'FAILED','frames':3,'command_sent':False}})
assert '관측 3 프레임' in page.state.text(),page.state.text()
assert page.progress_text.text()=='회차 1/10 · 실패',page.progress_text.text()
assert not page.round_next.isEnabled() and not page.round_retry.isEnabled()
from robot_learning_workbench.ui.operations import execute
hardware = dict(status='EXECUTION_COMPLETED', frames=1, control_ticks=1, holds=1,
                command_sent=True, execution_outcome='no_policy_action', policy_actions=0,
                slow_inferences=2, inference_discards=1,
                inference_benchmark=dict(inference_deadline_ms=150,
                    latency_ms=dict(policy_input_to_action=dict(p95=112.5))),
                skipped_ticks=dict(last=dict(remaining_control_ms=62.)))
def display(report):
    (root/'hardware-report.json').write_text(json.dumps(report))
    page.display_hardware_result(execute(dict(operation='hardware_result', arguments=dict(path=str(root)))))
    return page.log.toPlainText()
text = display(hardware)
assert '정책 동작 없음' in text and '100ms 이상 2회' in text and '폐기 1회' in text, text
assert '112.5ms' in text and '62.0ms' in text and '150ms' in text
assert '구동 미검증' in display(dict(status='HARDWARE_READ_VERIFIED', drive_checks_not_run=['activation']))
text = display(dict(status='FAILED', error='Policy timeout', failure_diagnostic=dict(stage='L06'),
                    motion_stop=dict(state='unknown'), stop_diagnostic=dict(stage='S03', error='no readback')))
assert '실행 오류 · error · Policy timeout' in text and 'L06' in text
assert '정지 확인 · stop_diagnostic' in text and 'S03' in text and 'no readback' in text
page.close()
''',tmp_path)

# Names used by fixtures imported from the original sections.
pipeline_selection_sync_qt = qt


def test_real_rollout_shortcuts_are_scoped_and_phase_dependent(tmp_path):
    qt("""
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QShortcut
from PyQt6.QtCore import Qt
from robot_learning_workbench.ui.workflow import WorkflowPage
app = QApplication([])
page = WorkflowPage('real_evaluation', '/no/worker', 'modules')
page.timer.stop()
page.execution = {'mode': 'observe_only'}
shortcuts = page.preview_card.findChildren(QShortcut)
assert {s.key().toString() for s in shortcuts} == {'Right', 'Left', 'Esc'}
assert all(not s.autoRepeat() and s.context() == Qt.ShortcutContext.WidgetWithChildrenShortcut for s in shortcuts)
progress = dict(target='attempt2', round=1, episodes=2)
page.show_round({**progress, 'real_eval_state':'waiting'}, True)
assert page.round_next.isEnabled() and '다음' in page.round_next.text() and not page.round_retry.isEnabled()
page.show_round({**progress, 'real_eval_state':'recording'}, True)
assert page.round_retry.isEnabled() and '저장' in page.round_next.text()
page.show_round({**progress, 'real_eval_state':'saving'}, True)
assert not page.round_next.isEnabled() and not page.round_retry.isEnabled()
sent = []
page.send_round_command = sent.append
page.execution = {'mode': 'execute'}
page.handle = {'run_id':'reopened'}
page.ready = None
page.show_round({**progress, 'real_eval_state':'waiting'}, True)
page.advance_round()
assert not sent and '승인' in page.progress_text.text()
assert not page.round_next.isEnabled()
page.ready = {'recipe_sha256': 'ready'}
page._supervised_run = 'reopened'
page.verify_recipe = lambda *args: False
page.advance_round()
assert not sent
page.verify_recipe = lambda *args: True
page.show_round({**progress, 'real_eval_state':'waiting'}, True)
page.advance_round()
assert sent == ['resume']
from PyQt6.QtWidgets import QMessageBox
QMessageBox.question = lambda *args: QMessageBox.StandardButton.Yes
approval = dict(progress, real_eval_state='approval', attempt_id='attempt2', target='approval-fresh')
page.show_round(approval, True)
assert sent == ['resume', 'policy_approve'] and page.round_target == 'approval-fresh'
page.show_round(approval, True)
assert sent == ['resume', 'policy_approve']
""", tmp_path)


def test_scene_revision_refresh_keeps_missing_pin_and_open_does_not_create_folder(tmp_path):
    from test_qt_shell import qt

    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication, QComboBox, QLabel, QFileDialog, QWidget
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.view import update_scene_revisions
app = QApplication([])
root = Path(sys.argv[1])
combo, note = QComboBox(), QLabel()
other = dict(revision='other', scene=str(root/'scene.json'), engines=['mujoco'])
assert update_scene_revisions(combo, note, [other], None, previous='deleted') is None
assert combo.currentData() == 'deleted'
assert update_scene_revisions(combo, note, [dict(other,last_registered='deleted')], None) is None
assert combo.currentData() == 'deleted'
assert update_scene_revisions(combo, note, [dict(other,last_registered='deleted')], 'other')['revision'] == 'other'
assert update_scene_revisions(combo, note, [other], None, previous='deleted') is None
assert not combo.model().item(combo.currentIndex()).isEnabled()
parent = QWidget(); parent.workspace = root
page = WorkflowPage('datagen','/no/worker','modules',parent)
QFileDialog.getOpenFileName = lambda *args: ('', '')
page.settings.choose_script()
assert not page.settings.directory.exists()
''', tmp_path)


def test_pipeline_save_pins_inputs_and_reselection_is_explicit(tmp_path):
    qt('''
from pathlib import Path
import sys, yaml
from PyQt6.QtWidgets import QApplication, QComboBox, QFileDialog
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings
from robot_learning_workbench.run import _atomic, output_reservation_path
app = QApplication([])
root = Path(sys.argv[1])
dataset = root/'dataset/demo'
(dataset/'meta').mkdir(parents=True)
(dataset/'meta/info.json').write_text('{}')
(dataset/'workbench.json').write_text('{"dataset_id":"first"}')
policy = root/'policy/model'
(policy/'pretrained_model').mkdir(parents=True)
(policy/'pretrained_model/config.json').write_text('{"type":"act"}')
(policy/'workbench-checkpoint.json').write_text('{"step":42}')
source = root/'original.yaml'
source.write_text(yaml.safe_dump(dict(schema_version=1, stage='offline_validation',
    inputs={'dataset':'dataset/demo','policy':'policy/model/pretrained_model'},
    execution={}, output={'directory':'eval'})))
old = source.read_bytes()
target = root/'saved.yaml'
QFileDialog.getSaveFileName = lambda *args: (str(target), '')
def publish(name):
    journal = root/'dataset/.workbench-runs'/name
    journal.mkdir(parents=True)
    _atomic(journal/'run.json', dict(status='completed', phase='terminal', run_id=name))
    _atomic(output_reservation_path(dataset), dict(run_dir=str(journal), run_id=name, output_generation=name,
                                                   output_reused=name=='B'))
publish('A')
panel = PipelineSettings('offline_validation', sys.executable, root, QComboBox())
errors = []
panel.error.connect(errors.append)
panel.load_script(source)
assert panel.save_and_apply() and source.read_bytes() == old, errors
pins = yaml.safe_load(target.read_bytes())['input_identities']
assert pins['dataset']['generation'] == 'A' and pins['dataset']['dataset_id'] == 'first'
assert len(pins['policy']['sha256']) == 64
publish('B')
reopened = PipelineSettings('offline_validation', sys.executable, root, QComboBox())
reopened.load_script(source)
buffer = reopened.editor.text.toPlainText()
assert not reopened.save_and_apply()
assert reopened.editor.text.toPlainText() == buffer and not reopened.editor.dirty
assert yaml.safe_load(target.read_bytes())['input_identities'] == pins
target = root/'next.yaml'
assert reopened.save_and_apply() and source.read_bytes() == old
assert yaml.safe_load(target.read_bytes())['input_identities']['dataset']['generation'] == 'B'
QFileDialog.getExistingDirectory = lambda *args: str(dataset)
reopened.choose_input('dataset')
assert reopened.editor.data()['input_identities']['dataset']['generation'] == 'B'
assert reopened.save_and_apply() and yaml.safe_load(target.read_bytes())['input_identities']['dataset']['generation'] == 'B'
assert not any(n in sys.modules for n in ('torch','lerobot','mujoco','isaaclab'))
''', tmp_path)


def test_append_reselection_and_removing_unused_training_pins(tmp_path):
    qt('''
from pathlib import Path
import sys, yaml
from PyQt6.QtWidgets import QApplication, QComboBox, QFileDialog
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings
from robot_learning_workbench.ui.source_settings import SourceSettings
from robot_learning_workbench.run import _atomic, output_reservation_path
app = QApplication([])
root = Path(sys.argv[1])
BackendJob.start = lambda *a, **kw: None
engine = QComboBox()
engine.addItem('mujoco')
panel = SourceSettings(sys.executable, root, engine)
output = root/'source/demo'
output.mkdir(parents=True)
_atomic(output/'run.json', dict(kind='native_run', dataset_id='d', metadata={}))
journal = root/'source/.workbench-runs/B'
journal.mkdir(parents=True)
_atomic(journal/'run.json', dict(status='completed', phase='terminal', run_id='B'))
_atomic(output_reservation_path(output), dict(run_dir=str(journal), run_id='B', output_generation='B', output_reused=True))
doc = panel.editor.data()
doc['execution']['resume'] = True
doc['output']['directory'] = str(output)
panel.editor.set_data(doc)
target = root/'source.yaml'
QFileDialog.getSaveFileName = lambda *a: (str(target), '')
QFileDialog.getExistingDirectory = lambda *a: ''
assert not panel.save_and_apply() and not target.exists()
QFileDialog.getExistingDirectory = lambda *a: str(output)
assert panel.save_and_apply()
assert yaml.safe_load(target.read_bytes())['input_identities']['append_dataset']['generation'] == 'B'
model = root/'weights'
model.mkdir()
_atomic(model/'config.json', dict(type='act'))
train = PipelineSettings('train', sys.executable, root, engine)
train.set_inputs({'policy':str(model)})
assert 'policy' in train.editor.data()['input_identities']
train.update(lambda data: data['inputs'].pop('policy'))
train.set_inputs({'checkpoint':str(model)})
assert set(train.editor.data()['input_identities']) == {'checkpoint'}
''', tmp_path)


def test_expert_round_selection_preserves_sim_recipe_and_unsaved_fields(tmp_path):
    qt('''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.jobs import BackendJob

app = QApplication([])
BackendJob.start = lambda *a, **kw: None
page = WorkflowPage('simulation_evaluation', '/no/worker', 'modules')
settings = page.settings
task = settings.form_fields['execution', 'task_instruction']
page.editor.update(lambda d: d['execution'].pop('task_instruction', None))
settings.sim_mode.activated.emit(1)
assert task.property('inputState') == 'missing'
settings.sim_mode.activated.emit(0)
assert task.property('inputState') == 'optional'
settings.edit_field('execution', 'task_instruction', 'keep this prompt')
original = page.editor.data()
assert settings.expert_round.isHidden() and 'expert_round' not in original['execution']
settings.sim_mode.activated.emit(1)
assert page.editor.data()['execution']['expert_round'] == 1
settings.expert_round.setValue(2)
page.sync_execution(page.editor.data())
assert not page.manual_controls.isHidden() and '전문가' in page.start_button.text()
assert page.execution['expert_round'] == 2
page.editor.update(lambda d: d['execution'].update(expert_round=3))
assert settings.expert_round.value() == 3
settings.sim_mode.activated.emit(0)
page.sync_execution(page.editor.data())
assert page.editor.data() == original and page.manual_controls.isHidden()
assert settings.expert_round.isHidden() and page.start_button.text() == 'Sim 평가 시작'
''', tmp_path)


def test_expert_controls_bind_both_previews_and_submit_once_per_tick(tmp_path):
    qt(r'''
import json, sys
from pathlib import Path
from types import SimpleNamespace as NS
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench import run

app = QApplication([])
BackendJob.start = lambda *a, **kw: None
root = Path(sys.argv[1])
window = Window('/no/worker', root / 'modules', root / 'workspace')
window.tabs.setCurrentIndex(2)
window.navigation.setCurrentRow(window.page_rows['Sim 평가'])
p = window.workflows['simulation_evaluation']
p.settings.sim_mode.activated.emit(1)
p.sync_execution(p.editor.data())
folder = root / 'run'
folder.mkdir()
(folder / 'commands').mkdir()
p.handle = dict(run_id='run', request_id='request', run_dir=str(folder), output_path=str(root / 'out'))
progress = dict(expert_round=1, expert_paused=True, expert_episode_id='evaluation-2', expert_tick=0,
                expert_joint_rad=[0.1]*6, expert_limits_rad=[[-1, 1]]*6, expert_preview=dict(side=3, wrist=4),
                expert_frames=0, summary=dict(total_episodes=1, attempts=1, successes=1))
record = dict(run_id='run', request_id='request', status='running', phase='running',
              stage='simulation_evaluation', progress=progress)
events, sent = [], []
images = dict(side=(3, 0), wrist=(2, 0))
def preview(path, camera):
    gen, tick = images[camera]
    return dict(generation=gen, frame_index=tick), b'P6\n2 2\n255\n' + bytes([100, 110, 120])*4
run.read_preview_frame = preview
run.read_events = lambda *a: NS(items=events, next_seq=1)
def send(handle, command):
    sent.append(command)
    return NS(status='accepted')
run.send_command = send
def poll(**fields):
    progress.update(fields)
    (folder / 'run.json').write_text(json.dumps(record))
    p.poll()
    events.clear()
def ack(status='completed'):
    events.append(dict(kind='command_ack', payload=dict(command_id=sent[-1]['command_id'], status=status)))

window.show()
p.buttons()
poll()
step, pause, resume = [p.commands[k] for k in ('step', 'pause', 'resume')]
assert not step.isEnabled() and resume.isEnabled(), p.state.text()
assert '성공률' not in p.progress_text.text() and '독립 평가 제외' in p.progress_text.text()
images['wrist'] = (4, 0)
poll()
assert step.isEnabled() and not pause.isEnabled(), p.state.text()
p.expert_targets[1].setValue(-0.332)
for width, height in ((1320, 900), (1920, 1080)):
    window.resize(width, height)
    app.processEvents()
    assert window.width() == width and window.height() == height
    assert all(field.isVisible() and field.width() >= field.minimumSizeHint().width() for field in p.expert_targets)
    assert window.grab().save(str(root / f'expert-{width}.png'))
    poll()
step.click()
step.click()
assert len(sent) == 1 and sent[0]['episode_id'] == 'evaluation-2' and sent[0]['env_index'] == 0
assert sent[0]['payload'] == dict(count=1, tick=0, target_rad=[0.1,-0.332,0.1,0.1,0.1,0.1])
ack()
poll()
assert not step.isEnabled()
images.update(side=(5, 1), wrist=(6, 0))
poll(expert_tick=1, expert_preview=dict(side=5, wrist=6), expert_frames=1, expert_joint_rad=[0.2]*6)
assert not step.isEnabled()
images['wrist'] = (7, 1)
poll(expert_preview=dict(side=5, wrist=7))
assert step.isEnabled() and p.expert_targets[1].value() == 0.2
# A transient status read failure clears the displayed previews. The paused
# worker will not generate new frames until the current correction is applied.
(folder / 'run.json').write_text('{')
p.poll()
assert not step.isEnabled()
poll()
assert step.isEnabled() and p.expert_targets[1].value() == 0.2
resume.click()
assert sent[-1]['kind'] == 'resume' and sent[-1]['payload'] == {}
ack()
poll(expert_paused=False)
assert pause.isEnabled() and not step.isEnabled()
pause.click()
ack('rejected')
poll()
assert pause.isEnabled()
pause.click()
ack()
poll(expert_paused=True)
assert step.isEnabled()
# Delayed rejection frees the next episode, but never frees a newer command.
step.click()
previous_id = sent[-1]['command_id']
images.update(side=(8, 0), wrist=(9, 0))
poll(expert_episode_id='evaluation-3', expert_tick=0, expert_preview=dict(side=8, wrist=9))
assert not step.isEnabled() and not resume.isEnabled()
ack('rejected')
poll()
assert step.isEnabled() and resume.isEnabled()
step.click()
assert sent[-1]['episode_id'] == 'evaluation-3' and sent[-1]['command_id'] != previous_id
events.append(dict(kind='command_ack', payload=dict(command_id=previous_id, status='rejected')))
poll()
assert p.expert_pending == sent[-1]['command_id'] and not step.isEnabled() and not resume.isEnabled()
ack()
poll()
p.cancel_run()
poll()
assert sent[-1]['kind'] == 'cancel' and not any(b.isEnabled() for b in p.commands.values())
p.verify_terminal_output = lambda: None
record.update(status='cancelled', phase='terminal', attempt_summary=dict(successes=1, failures=0, success_rate=1))
poll()
assert '독립 평가 제외' in p.state.text() and '성공률' not in p.state.text(), p.state.text()
window.close()
''', tmp_path)


def test_gripper_requires_review_of_the_exact_one_shot_proposal(tmp_path):
    qt(r'''
import sys
from types import SimpleNamespace as NS
from PyQt6.QtWidgets import QApplication,QMessageBox
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench import run
from scene_contract.so101 import fingerprint
app=QApplication([])
BackendJob.start=lambda *a,**kw:None
page=WorkflowPage('real_evaluation','/no/worker','modules')
page.settings.real_mode.setCurrentIndex(page.settings.real_mode.findData('gripper_once'))
data=page.editor.data()
assert data['execution']['mode']=='gripper_once' and data['execution']['enable_motion'] is False
page.settings.validate_stage(data)
page.sync_execution(data)
sent=[]
page.verify_recipe=lambda *a:True
page.ready={'verified':True}
page.handle=dict(run_id='run',request_id='req',run_dir=sys.argv[1])
page.stop_requested=False
run.send_command=lambda handle,cmd: sent.append(cmd) or NS(status='accepted')
old=dict(current_raw=23,target_raw=25,max_delta_raw=4,created_ns=100)
new=dict(old,current_raw=24,created_ns=110)
def show(p):
    page.show_round(dict(gripper_proposal=p),True)
show(old)
assert not page.round_next.isEnabled()
page._supervised_run='run'
show(old)
assert page.round_next.isEnabled() and not page.round_retry.isEnabled()
QMessageBox.question=lambda *a: QMessageBox.StandardButton.No
page.round_next.click()
assert not sent
QMessageBox.question=lambda *a: show(new) or QMessageBox.StandardButton.Yes
page.round_next.click()
assert not sent
QMessageBox.question=lambda *a: QMessageBox.StandardButton.Yes
page.round_next.click()
show(new)
page.round_next.click()
assert len(sent)==1 and sent[0]['kind']=='gripper_approve'
assert sent[0]['payload']==dict(target_raw=25,proposal_sha256=fingerprint(new),supervised=True,clear=True,stop_ready=True)
assert sent[0]['episode_id']=='gripper-once'
''',tmp_path)


def test_finished_result_reopens_without_worker_and_does_not_follow_reused_name(tmp_path):
    qt("""
import sys, yaml, shutil
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QFileDialog
from robot_learning_workbench import run
from robot_learning_workbench.ui.paths import run_result_path
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[1]);output=root/'output';output.mkdir()
page=WorkflowPage('annotation','/no/worker','modules')
recipe=dict(schema_version=1,stage='annotation',engine='mujoco',inputs={'dataset':'./source'},
            execution={'mode':'auto'},functions={'acceptance':{'function':'pick_place.annotation',
            'params':{'object':'red','target':'cup'}}},output={'directory':'./output'})
summary=dict(status='completed',stage='annotation',run_id='old',recipe_path=str(root/'script.yaml'),
             saved_yaml={'recipe':yaml.safe_dump(recipe)},progress={},exit_code=0,
             completed_episodes=2,log='saved message')
def publish(run_id):
    run._atomic(output/'execution.log', dict(summary, schema='studio.execution/1', phase='terminal',
        run_id=run_id, output_generation=run_id, output_file_identity=list(run._path_identity(output))))
publish('old')
def unexpected(*args, **kwargs):
    raise AssertionError('archived result must not use the journal')
run.read_status=run.read_events=run.select_preview_env=unexpected
QFileDialog.getExistingDirectory=lambda *a,**k:str(output)
calls=[]
page.job.start=lambda op,**kw:calls.append(op)
page.reopen_run()
assert page.handle and page.handle['archived'], page.state.text()
assert not page.timer.isActive() and page.editor.path is None
assert page.editor.data()['inputs']['dataset']==str(root/'source')
assert 'saved message' in page.log.toPlainText()
assert page.outcome['completed_episodes']==2
assert calls in ([],['catalog'])
if calls:
    page.job_finished({'ok':True,'result':{'inspection':{'episodes':[],'unresolved_source_intents':[]}}})
page.select_preview(0);page.poll()
assert not page.active() and run_result_path(page.handle)==output
shutil.rmtree(output)
output.mkdir()
publish('new')
run.send_command=unexpected
page.cancel_run()
assert run_result_path(page.handle) is None
page.open_result()
assert '다른 실행' in page.state.text()
page.close()
""",tmp_path)


def test_studio_session_retires_after_terminal_callbacks_and_confirmed_exit(tmp_path):
    qt("""
import sys,json
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench import run_archive
from robot_learning_workbench.ui.session_client import SessionClient
app=QApplication([]);root=Path(sys.argv[1]);folder=root/'owned';folder.mkdir()
handle=dict(run_dir=str(folder),run_id=folder.name,request_id='request',output_path=str(root/'output'))
(folder/'run.json').write_text(json.dumps(dict(handle,status='completed',phase='terminal')))
(folder/'spawn.json').write_text(json.dumps(dict(exit_monitored=True)))
client=SessionClient('/no/worker','modules');client.phase='start';client.stage='source'
seen=[]
client.terminal.connect(seen.append)
run_archive.compact_run=lambda h,seq,**kw:seen.append((h['run_id'],seq)) or True
client.done({'ok':True,'result':handle});client.poll()
assert seen==['completed'] and client.exit_pending is not None
(folder/'process_exit.json').write_text('{"exit_code":0}')
client.poll();client.poll()
assert seen==['completed',('owned',0)] and handle['archived']
assert client.exit_pending is None and not client.timer.isActive()
""",tmp_path)
