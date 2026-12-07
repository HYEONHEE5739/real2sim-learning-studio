from robot_learning_workbench.ui import operations


def test_ui_describes_supported_stages_and_real_evaluation_guard():
    assert operations.stage_support('datagen')['runnable']
    assert operations.stage_support('train')['runnable']
    assert operations.stage_support('source')['runnable']
    assert 'Source' in operations.stage_support('source')['reason']
    assert operations.stage_support('hub_upload')['runnable']
    capture = operations.stage_support('capture')
    assert capture['runnable'] and '오프라인' in capture['reason']
    evaluation = operations.stage_support('real_evaluation')
    assert evaluation['runnable'] and all(term in evaluation['reason'] for term in ('관측', '명령 매핑', '명시 시작'))


def test_worker_end_is_not_target_completion_or_task_success():
    state={'status':'completed','completed_episodes':0,'attempt_summary':{'target_reached':False,'budget_exhausted':False,'fresh_worker_required':True}}
    outcome=operations.run_outcome(state)
    assert outcome['worker_finished'] and outcome['needs_resume'] and outcome['goal_reached'] is False
    assert outcome['task_success'] is None


def test_cancel_ack_cannot_override_running_worker():
    outcome=operations.run_outcome({'status':'running','completed_episodes':0})
    assert not outcome['worker_finished']


def test_missing_dataset_error_does_not_return_fake_catalog(tmp_path):
    import pytest
    with pytest.raises(ValueError):operations.execute({'operation':'catalog','arguments':{'path':str(tmp_path/'missing')}})


def test_ui_curation_calls_existing_functions_directly(tmp_path,monkeypatch):
    from robot_learning_workbench.data import curation
    seen=[];monkeypatch.setattr(curation,'save_curation',lambda **kw:seen.append(kw))
    path=tmp_path/'revision.json'
    result=operations.execute({'operation':'save_curation','arguments':{'path':str(path),'source':'original','exclude':['bad']}})
    assert result['path']==str(path) and seen[0]['exclude']==['bad']


def test_actual_evaluation_failure_counts_are_distinct_from_worker_complete():
    state={'status':'completed','completed_episodes':2,'attempt_summary':{'successes':0,'failures':2,'attempts':2,'success_rate':0.,'latest':{'success':False}}}
    value=operations.run_outcome(state)
    assert value['worker_finished'] and value['successes']==0 and value['failures']==2 and value['task_success'] is False


def test_start_rejects_changed_recipe_before_worker_creation(tmp_path,monkeypatch):
    import pytest
    from types import SimpleNamespace
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data import native
    monkeypatch.setattr(recipe,'read_recipe',lambda p:SimpleNamespace(sha256='changed',base_dir=tmp_path,spec=SimpleNamespace(output={'directory':'out'})))
    monkeypatch.setattr(operations,'prepared',lambda *a:{'runnable':True,'prepared_sha256':'new'})
    monkeypatch.setattr(native,'file_sha256',lambda p:'modulehash')
    with pytest.raises(ValueError,match='변경'):
        operations.execute({'operation':'start','arguments':{'path':'r','modules':'m','request_id':'same','expected_recipe_sha256':'checked','expected_prepared_sha256':'old'}})


def test_worker_death_before_claim_is_detected_from_spawn_identity(tmp_path):
    import json
    from robot_learning_workbench.run import read_status
    (tmp_path/'run.json').write_text(json.dumps({'status':'prepared','phase':'preparing'}))
    (tmp_path/'spawn.json').write_text(json.dumps({'process_spawn_returned':True,'process_identity':{'pid':999999999,'start_ticks':'0','boot_id':'not-live'}}))
    assert read_status(tmp_path).status=='unknown'


def test_unobservable_spawn_without_claim_is_unknown(tmp_path):
    import json
    from robot_learning_workbench.run import read_status
    (tmp_path/'run.json').write_text(json.dumps({'status':'prepared','phase':'preparing'}))
    (tmp_path/'spawn.json').write_text(json.dumps({'identity_unobservable':True}))
    assert read_status(tmp_path).status=='unknown'


def test_training_start_preserves_prepare_without_task_modules(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench import recipe,run
    seen=[];doc=SimpleNamespace(sha256='same',path=tmp_path/'r.yaml',base_dir=tmp_path,spec=SimpleNamespace(stage='train',objects={},functions={},output={'directory':'out'}))
    monkeypatch.setattr(recipe,'read_recipe',lambda p:doc)
    monkeypatch.setattr(operations,'prepared',lambda *a:{'runnable':True,'prepared_sha256':'ready'})
    monkeypatch.setattr(run,'start',lambda req:seen.append(req) or run.RunHandle('r','i',tmp_path/'run'))
    operations.execute({'operation':'start','arguments':{'path':'r','modules':'missing_modules','request_id':'i','expected_recipe_sha256':'same','expected_prepared_sha256':'ready'}})
    assert seen[0].task_modules_path is None and seen[0].expected_modules_sha256 is None


def test_backend_error_serializes_recipe_issues_without_losing_cause(monkeypatch,capsys):
    import io,json
    from types import SimpleNamespace
    from robot_learning_workbench import recipe
    from robot_learning_workbench.recipe import RecipeError
    monkeypatch.setattr(operations.sys,'stdin',io.StringIO('{"operation":"prepare","arguments":{"path":"fixture.yaml"}}'))
    monkeypatch.setattr(recipe,'read_recipe',lambda path:SimpleNamespace(spec=SimpleNamespace(stage='train',engine=None)))
    def fail(_):raise RecipeError('INPUT_CONFLICT','inputs.training_config.resume','differs from saved mode')
    monkeypatch.setattr(operations,'execute',fail)
    assert operations.main()==2
    result=json.loads(capsys.readouterr().out)
    assert result['error']['code']=='INPUT_CONFLICT' and result['error']['issues'][0]['field']=='inputs.training_config.resume'


def test_live_source_and_observe_only_controls_are_distinct(tmp_path):
    import subprocess,os
    from test_workbench_window import UI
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


def test_prepared_gripper_is_labeled_as_approval_pending_write_not_observation(monkeypatch):
    from types import SimpleNamespace as NS
    from robot_learning_workbench import cli
    from robot_learning_workbench.ui import operations
    from robot_learning_workbench.robot import live,configuration
    p=NS(stage='real_evaluation',effective_settings={'execution':{'mode':'gripper_once','max_gripper_delta_raw':1}},
        resolved_inputs={'calibration_profile':{'path':'controlled'}},input_documents={'device_profile':{'command_calibration_id':'command'}},scene=object(),sha256='a'*64,recipe_sha256='b'*64,summary=lambda:{})
    monkeypatch.setattr(cli,'prepare',lambda *a,**kw:p)
    monkeypatch.setattr(live,'open_inputs',lambda _:(object(),{}))
    monkeypatch.setattr(configuration,'bind_gripper_command',lambda *a:{'motion_approved':False})
    value=operations.prepared('controlled','controlled')
    assert value['runnable'] is True and value['state']=='runtime_ready'
    assert '그리퍼' in value['reason'] and '승인' in value['reason']
    assert 'Goal/Torque 쓰기 없음'not in value['reason']


def test_hardware_result_reports_capture_frames_separately_from_native_episodes(tmp_path):
    import json
    from robot_learning_workbench.ui.operations import execute
    (tmp_path/'hardware-report.json').write_text(json.dumps({'status':'HARDWARE_READ_VERIFIED','frames':3,'command_sent':False,'physical_verified':False}))
    value=execute({'operation':'hardware_result','arguments':{'path':str(tmp_path)}})
    assert value['frames']==3 and value['command_sent'] is False and value['physical_verified'] is False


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
    from test_pipeline_scripts import qt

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
    from test_pipeline_scripts import qt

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
