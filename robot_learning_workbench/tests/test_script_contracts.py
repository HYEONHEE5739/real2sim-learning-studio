"""Script contracts contracts and regressions."""

import pytest
import subprocess
import yaml

import os
from pathlib import Path
from robot_learning_workbench.ui import operations


# Pipeline scripts

@pytest.mark.parametrize('stage,group,inputs', [
    ('annotation', 'annotation', ('dataset', 'scene')),
    ('datagen', 'datagen', ('dataset', 'scene')),
    ('train', 'policy', ('dataset', 'training_config')),
    ('simulation_evaluation', 'evaluation', ('scene', 'engine_config', 'policy')),
    ('offline_validation', 'evaluation', ('dataset', 'policy')),
    ('hub_download', 'dataset', ('repo_id', 'revision')),
    ('hub_upload', 'dataset', ('artifact', 'repo_id', 'revision')),
    ('real_evaluation', 'evaluation', ('policy', 'scene', 'device_profile', 'calibration_profile', 'camera_config')),
])
def test_default_scripts_follow_existing_recipe_schema(tmp_path,stage,group,inputs):
    from robot_learning_workbench.ui.pipeline_scripts import default_script
    from robot_learning_workbench.recipe import read_recipe
    text=default_script(stage,tmp_path,'mujoco');data=yaml.safe_load(text)
    assert text.splitlines()[0].startswith('# ')
    assert text.splitlines()[0].endswith('사용 안내')
    assert text.index('output.directory') < text.index('schema_version: 1')
    assert tuple(data['inputs']) == inputs
    assert Path(data['output']['directory']) == tmp_path/group/(stage+'_001')
    for key,value in data['inputs'].items():
        if not value:data['inputs'][key]='owner/repo'if key=='repo_id'else'/explicit/'+key
    if stage=='hub_upload':data['execution']['parent_commit']='0'*40
    if stage in('simulation_evaluation','real_evaluation'):data['execution']['task_instruction']='Put the selected block in the cup.'
    path=tmp_path/(stage+'.yaml');path.write_text(yaml.safe_dump(data))
    assert read_recipe(path).spec.stage==stage
    assert data['output']['directory'].startswith(str(tmp_path))
    if stage=='real_evaluation':assert data['execution']['mode']=='observe_only'and data['execution']['enable_motion']is False

def test_recorded_dataset_uses_exact_scene_not_latest(tmp_path,monkeypatch):
    from robot_learning_workbench.ui import pipeline_inputs
    from robot_learning_workbench.data.native import NativeRun
    from checkpoint_fixture import execution
    config=execution('source');config.update(scene_identity={'scene_id':'scene','revision':'old'},engine='mujoco')
    with NativeRun(tmp_path/'data',config)as run:pass
    old=dict(scene_id='scene',revision='old',scene='/old/scene.json',engine_config={'mujoco':'/old/model.json'})
    latest={**old,'revision':'new','scene':'/new/scene.json'}
    monkeypatch.setattr(pipeline_inputs,'scenes',lambda workspace:{'scenes':[old,latest]})
    result=pipeline_inputs.dataset_inputs(tmp_path,run.root,'annotation')
    assert result['inputs']=={'dataset':str(run.root),'scene':'/old/scene.json'}
    assert pipeline_inputs.dataset_inputs(tmp_path,run.root,'datagen')['inputs']==result['inputs']
    monkeypatch.setattr(pipeline_inputs,'scenes',lambda workspace:{'scenes':[latest]})
    with pytest.raises(ValueError,match='정확히 일치'):pipeline_inputs.dataset_inputs(tmp_path,run.root,'annotation')


# Placement editor

ROOT = Path(__file__).resolve().parents[2]

QT = Path(os.environ.get('QT_PYTHON', ROOT/'workbench_runs/runtime/qt/bin/python3.11'))

def test_replace_objects_preserves_other_yaml_and_comments(tmp_path):
    if not QT.is_file():pytest.skip('Workbench Qt is not installed')
    script="""
from robot_learning_workbench.ui.placement_editor import with_objects
import yaml
block={'red_block':{'placement':{'function':'placement.fixed_xy','params':{'xy_m':[0.,0.]}}}}
for old in ('objects: {}', 'objects:\\n  old:\\n    nested: true', 'objects: {old: &thing 1}'):
    header='# guide\\nstage: source # inline\\ninputs:\\n  scene: test\\n'
    tail='# task comment\\nfunctions:\\n  success: keep # unchanged\\n'
    text=header+old+'\\n'+tail
    updated=with_objects(text,block)
    assert updated.startswith(header) and updated.endswith(tail)
    assert yaml.safe_load(updated)['objects']==block
assert yaml.safe_load(with_objects('{stage: source, objects: {}}',block))['objects']==block
"""
    result=subprocess.run([str(QT),'-B','-c',script],capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr


# Ui contracts

def test_stage_support_comes_from_the_execution_registry():
    from robot_learning_workbench.recipe import STAGE_SPECS

    for stage, spec in STAGE_SPECS.items():
        support = operations.stage_support(stage)
        assert support == dict(interface=spec.interface, runnable=spec.interface!='dedicated', reason=spec.guide)
    assert operations.stage_support('paired_session')['interface'] == 'session'
    assert operations.stage_support('real_sim')['interface'] == 'offline'
    assert operations.stage_support('real_evaluation')['interface'] == 'workflow'
    assert not operations.stage_support('unknown')['runnable']


@pytest.mark.parametrize('stage,inputs,guide', [
    ('convert', {'dataset':'original'}, '선별'),
    ('merge', {'datasets':['first','second']}, '혼합'),
])
def test_dedicated_stage_returns_guidance_without_worker(tmp_path, monkeypatch, stage, inputs, guide):
    from robot_learning_workbench import run

    path = tmp_path/'dedicated.yaml'
    path.write_text(yaml.safe_dump(dict(schema_version=1,stage=stage,inputs=inputs,
                                       execution={},output={'directory':'result'})))
    monkeypatch.setattr(run,'start',lambda req:pytest.fail('unexpected launch'))
    reply = operations.execute(dict(operation='start',arguments={'path':str(path),'request_id':'intent'}))
    assert reply['runnable'] is False and guide in reply['reason']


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

@pytest.mark.parametrize('change', ['device_profile','mode'])
def test_start_rejects_changed_real_target_before_worker_creation(tmp_path, monkeypatch, change):
    from robot_learning_workbench import run
    import copy

    selected = dict(schema_version=1, stage='real_evaluation',
                    inputs=dict(policy='model',scene='scene',device_profile='first',
                                calibration_profile='follower',camera_config='cameras'),
                    execution=dict(mode='observe_only', episodes=1, enable_motion=False),
                    output=dict(directory='output'))
    changed = copy.deepcopy(selected)
    if change == 'mode':
        changed['execution'].update(mode='execute',enable_motion=True)
    else:
        changed['inputs']['device_profile'] = 'replacement'
    path = tmp_path/'real.yaml'
    path.write_text(yaml.safe_dump(changed))
    monkeypatch.setattr(run, 'start', lambda req:pytest.fail('unapproved target'))
    with pytest.raises(ValueError, match='변경'):
        operations.execute(dict(operation='start',arguments=dict(path=str(path),request_id='real',selected=selected)))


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

def test_source_uses_current_duration_but_never_switches_leader_silently(tmp_path, monkeypatch):
    from authoring_fixture import source_doc
    from robot_learning_workbench import run
    seen = []
    path = source_doc(tmp_path).path
    selected = yaml.safe_load(path.read_text())
    monkeypatch.setattr(run, 'start', lambda req:seen.append(req) or run.RunHandle('r','i',tmp_path/'run'))
    launch = dict(operation='start', arguments=dict(path=str(path), request_id='i', selected=selected,
                  modules=str(Path(__file__).parents[1]/'task_modules.yaml')))
    source_doc(tmp_path, execution={'episodes':3, 'episode_time_s':10.})
    assert operations.execute(launch)['recipe']['execution']['episodes'] == 3
    source_doc(tmp_path, inputs=dict(scene='scene/scene.json', device_profile='other.json'))
    with pytest.raises(ValueError, match='변경'):
        operations.execute(launch)
    assert len(seen) == 1


def test_training_start_skips_unused_task_modules(tmp_path,monkeypatch):
    from robot_learning_workbench import run
    seen=[]
    path = tmp_path/'train.yaml'
    path.write_text(yaml.safe_dump(dict(schema_version=1,stage='train',inputs=dict(dataset='data',training_config='config'),
        execution=dict(mode='scratch'),output=dict(directory='model'))))
    monkeypatch.setattr(run,'start',lambda req:seen.append(req) or run.RunHandle('r','i',tmp_path/'run'))
    operations.execute(dict(operation='start',arguments=dict(path=str(path),modules='missing_modules',request_id='i')))
    assert seen[0].task_modules == ()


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

def test_prepared_gripper_is_labeled_as_approval_pending_write_not_observation(monkeypatch):
    from types import SimpleNamespace as NS
    from robot_learning_workbench import cli
    from robot_learning_workbench.ui import operations
    from robot_learning_workbench.robot import live,configuration
    p=NS(stage='real_evaluation',effective_settings={'execution':{'mode':'gripper_once','max_gripper_delta_raw':1}},
        resolved_inputs={'calibration_profile':{'path':'controlled'}},input_documents={'device_profile':{'command_calibration_id':'command'}},scene=object(),summary=lambda:{})
    monkeypatch.setattr(cli,'prepare',lambda *a,**kw:p)
    monkeypatch.setattr(live,'open_inputs',lambda _:(NS(precision_mapper=object()),{}))
    monkeypatch.setattr(configuration,'bind_gripper_command',lambda *a:{'motion_approved':False})
    with pytest.raises(ValueError,match='역변환'):
        operations.prepared('controlled','controlled')
    from robot_learning_workbench.robot import effective_profile
    monkeypatch.setattr(effective_profile,'pipeline_joint_adapter',lambda *a,**kw:(object(),{'enabled':True}))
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
