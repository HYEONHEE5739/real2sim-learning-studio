"""Mujoco datagen contracts and regressions."""

import json
import numpy as np
import pytest

from copy import deepcopy
from dataclasses import asdict, replace
from importlib import import_module
from pathlib import Path
from robot_learning_workbench import recipe
from robot_learning_workbench.data.native import history, load_catalog, native_api, NativeRun
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.tasks import placement as p
from test_recipe_preparation import recipe_preparation_registry as registry, scene, source_doc
from unittest.mock import patch


# Datagen settings

def inputs(tmp_path,scene,engine,declared):
    settings={'initial_joint_rad':[0.]*6,'active_object_ids':['cube_red'],
              'object_physics':{'cube_red':{'mass_kg':.05,'material':{'static_friction':1.,'dynamic_friction':1.,'restitution':0.}}}}
    if engine=='isaac':settings['isaac']={'physics_timestep_s':1/300,'decimation':10}
    execution={'stage':'annotation','engine':engine,'scene_identity':asdict(scene.identity),
               'model_config':settings,'active_objects':['cube_red'],'partition':'unpartitioned',
               'recording':dict(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30,resolution=[640,480])}
    with NativeRun(tmp_path/'annotation',execution)as owner:pass
    values={'scene':'scene/scene.json','dataset':str(owner.root)}
    if declared is not None:
        override=deepcopy(settings);declared(override)
        path=tmp_path/'engine.json';path.write_text(json.dumps(override));values['engine_config']=str(path)
    doc=source_doc(tmp_path,stage='datagen',engine='isaaclab'if engine=='isaac'else engine,inputs=values,
        functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup'}}},
        execution={'seed':1047,'num_episodes':1,'max_attempts':2})
    plan=recipe.prepare_recipe(doc,scene=scene,tasks=registry())
    return plan,load_catalog(owner.root)

@pytest.mark.parametrize(('selected', 'recorded', 'recipe_value', 'recorded_value'), [('mujoco', 'isaac', 'mujoco', 'isaaclab')])
def test_datagen_engine_mismatch_identifies_recipe_fix(tmp_path, scene, selected, recorded,
                                                   recipe_value, recorded_value):
    plan, _ = inputs(tmp_path, scene, recorded, None)
    module = import_module('robot_learning_workbench.engines.' + selected + '.datagen')
    with pytest.raises(recipe.RecipeError) as error:
        module.load_inputs(replace(plan, engine=selected))
    assert error.value.code == 'INPUT_CONFLICT'
    assert '02 Annotation' in str(error.value)
    assert f'engine: {recipe_value}' in str(error.value)
    assert f'engine: {recorded_value}' in str(error.value)
    assert not plan.output_path.exists()

@pytest.mark.parametrize('engine',['mujoco'])
@pytest.mark.parametrize('field',['mass_kg','dynamic_friction'])
def test_both_datagen_loaders_reject_conflicting_explicit_physics_before_source_selection(tmp_path,scene,engine,field,monkeypatch):
    def change(cfg):
        target=cfg['object_physics']['cube_red']
        if field=='dynamic_friction':target=target['material']
        target[field]=.2
    plan,catalog=inputs(tmp_path,scene,engine,change)
    module=import_module('robot_learning_workbench.engines.'+engine+'.datagen')
    from robot_learning_workbench.tasks import execution
    def source_selection(*args):raise AssertionError('Explicit engine_config was ignored before source selection')
    monkeypatch.setattr(execution,'mimic_objects',source_selection)
    if engine=='isaac':monkeypatch.setattr(module,'model_identity',lambda *args:catalog.execution.get('model_sha256'))
    with pytest.raises(recipe.RecipeError)as error:module.load_inputs(plan)
    assert error.value.code=='INPUT_CONFLICT'and error.value.effect=='not_started'
    assert field in str(error.value)and 'inputs.engine_config'in str(error.value)
    assert not plan.output_path.exists()


# Datagen workflows

ROOT=Path(__file__).resolve().parents[2]

def test_native_annotation_pool_and_fixed_ik_binding():
    from robot_learning_workbench.engines.mujoco.datagen import load_inputs
    from robot_learning_workbench.recipe import prepare_recipe,read_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    import tempfile,yaml
    settings=json.loads((ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text())
    with tempfile.TemporaryDirectory() as directory:
        path=Path(directory)/'r.yaml';spec=dict(schema_version=1,stage='datagen',engine='mujoco',inputs={'scene':str(Path(settings['package_root'])/'scene.json'),'dataset':str(ROOT/'docs/evidence/mujoco-workflows/runs-final/annotation-auto')},execution={'target_successes':1,'max_attempts':2,'seed':1047},output={'directory':'new'},objects={name:{'placement':{'function':'placement.fixed_xy','params':{'frame':'world','support':'table','xy_m':[i*.05,-.22]}}} for i,name in enumerate(('cube_red','cube_blue','cube_green'))},functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup_a'}}})
        path.write_text(yaml.safe_dump(spec,sort_keys=False));registry=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement'))
        plan=prepare_recipe(read_recipe(path),tasks=registry)
        catalog,pool,config,kin=load_inputs(plan)
        assert pool.episode_ids==tuple(e.episode_id for e in catalog.episodes)
        assert pool.subtask_boundaries['tool0']==[[(0,224),(224,388)]]
        assert kin.identity['solver']=='pinocchio_dls' and kin.identity['policy']=='best_effort'

@pytest.mark.parametrize('env_count', [2, 4])
def test_parallel_datagen_routes_commands_and_records_cancelled_attempts(tmp_path, monkeypatch, env_count):
    from threading import Barrier, Event
    from types import SimpleNamespace
    import mujoco
    from robot_learning_workbench.commands import control_commands
    from robot_learning_workbench.data.native import NativeRun, history, load_catalog
    from robot_learning_workbench.engines.mujoco import datagen, source, state

    monkeypatch.setattr(state, 'restore_episode', lambda *a: None)
    monkeypatch.setattr(source, 'reset_placements', lambda *a: {})
    monkeypatch.setattr(datagen, 'execution_urdf', lambda scene: None)
    monkeypatch.setattr(datagen.mimic, 'bind_kinematics', lambda *a, **k: object())

    active = Event()
    all_envs = Barrier(env_count, action=active.set)
    def generate(plan, model, data, binding, pool, kin, segment, claim, *, events, commands, env_index, renderer_slot):
        assert renderer_slot.model is model and renderer_slot.bindings is binding
        all_envs.wait(timeout=5)
        controls = {'paused': False, 'cancelled': False}
        control_commands(commands(), controls, events, tick=0, episode_id=f"datagen-{claim['attempt']}", env_index=env_index)
        return None, {}, {'status': 'cancelled' if controls['cancelled'] else 'failure',
                          'category': 'interrupted', 'paused': controls['paused'], 'ik_diagnostics': []}

    monkeypatch.setattr(datagen, 'generate_attempt', generate)
    # Inject after all workers reach the barrier, not during pre-allocation polls.
    messages = iter([[
        {'kind': 'pause', 'command_id': 'pause', 'env_index': env_count - 1},
        {'kind': 'cancel', 'command_id': 'cancel'},
    ]])
    events = []
    output = tmp_path / 'datagen'
    model = mujoco.MjModel.from_xml_string('<mujoco/>')
    with NativeRun(output, {'stage': 'datagen', 'seed': 7}) as owner:
        result = datagen.run_parallel(
            SimpleNamespace(scene=None), owner, model, SimpleNamespace(urdf_sha256='rig'), None, None, None,
            {'num_envs': env_count, 'target_successes': env_count, 'max_attempts': env_count},
            events=events.append, commands=lambda: next(messages, []) if active.is_set() else [],
        )

    rows = history(output)
    assert result.status == 'cancelled'
    assert len(rows) == env_count and not load_catalog(output).episodes
    assert {row['status'] for row in rows} == {'cancelled'}
    assert {row['diagnostics']['env_index'] for row in rows} == set(range(env_count))
    assert [row['diagnostics']['env_index'] for row in rows if row['diagnostics']['paused']] == [env_count - 1]
    assert sorted(event['payload']['command_id'] for event in events) == ['cancel', 'pause']

def test_historical_annotation_with_different_compiled_model_is_rejected(tmp_path):
    import yaml
    from robot_learning_workbench.engines.mujoco import datagen
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    template=yaml.safe_load((ROOT/'docs/evidence/simulation-workflows/mujoco-first.yaml').read_text())
    template['output']['directory']=str(tmp_path/'rejected')
    path=tmp_path/'recipe.yaml';path.write_text(yaml.safe_dump(template))
    plan=prepare_recipe(read_recipe(path),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))
    with pytest.raises(ValueError,match='Annotation model identity differs'):datagen.run(plan,events=lambda _:None,commands=lambda:())
    assert not plan.output_path.exists()

def test_mujoco_real_generation_cancel_and_invalid_ik_never_publish(tmp_path,monkeypatch):
    import yaml
    from robot_learning_workbench.engines.mujoco import datagen
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    from robot_learning_workbench.data.native import load_catalog,history
    from robot_learning_workbench.generation.mimic import IKFailure
    template=yaml.safe_load((ROOT/'docs/evidence/simulation-workflows/mujoco-first.yaml').read_text())
    registry=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement'))
    path=tmp_path/'r.yaml';template['output']['directory']=str(tmp_path/'cancelled');template['execution']['max_attempts']=1
    from mujoco_fixture import current_recordings
    template['inputs']['dataset']=str(current_recordings()[1])
    path.write_text(yaml.safe_dump(template,sort_keys=False));events=[]
    def cancel_after_two_steps():
        # Command polling also runs before the generator emits its first frame.
        if events and events[-1]['payload'].get('tick') == 2:
            return ({'command_id':'stop','kind':'cancel'},)
        return ()
    result=datagen.run(prepare_recipe(read_recipe(path),tasks=registry),events=events.append,commands=cancel_after_two_steps)
    assert result.status=='cancelled' and not load_catalog(tmp_path/'cancelled').episodes
    assert history(tmp_path/'cancelled')[0]['diagnostics']['steps']==2
    template['output']['directory']=str(tmp_path/'invalid');path.write_text(yaml.safe_dump(template,sort_keys=False))
    original=datagen.mimic.solve_dls;calls=[]
    def invalid(*a,**kw):
        calls.append(1)
        if len(calls)==2:raise IKFailure({'failure_reason':'candidate_jump','command_applied':False})
        return original(*a,**kw)
    monkeypatch.setattr(datagen.mimic,'solve_dls',invalid)
    result=datagen.run(prepare_recipe(read_recipe(path),tasks=registry),events=lambda row:None,commands=lambda:())
    assert result.completed_episodes==0 and result.attempt_summary['budget_exhausted']
    assert not load_catalog(tmp_path/'invalid').episodes
    record=history(tmp_path/'invalid')[0]
    assert record['status']=='ik_failure' and record['diagnostics']['steps']==1
    assert record['diagnostics']['ik_summary']['applied_steps']==1
    assert record['diagnostics']['initial_snapshot']
    assert record['diagnostics']['last_applied_ik']['command_applied']
    assert not record['diagnostics']['invalid_ik']['command_applied']

def test_float32_gripper_request_saturates_and_retains_physical_task_failure(tmp_path,monkeypatch):
    import yaml
    from robot_learning_workbench.engines.mujoco import datagen
    from robot_learning_workbench.recipe import prepare_recipe,read_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    from robot_learning_workbench.data.native import history,load_catalog
    spec=yaml.safe_load((ROOT/'docs/evidence/simulation-workflows/mujoco-first.yaml').read_text());spec['output']['directory']=str(tmp_path/'rejected');spec['execution']['max_attempts']=1
    from mujoco_fixture import current_recordings
    spec['inputs']['dataset']=str(current_recordings()[1])
    path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(spec,sort_keys=False));plan=prepare_recipe(read_recipe(path),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))
    catalog,pool,cfg,kin=datagen.load_inputs(plan);upper=float(np.nextafter(np.float32(kin.limits[5,1]),np.float32(np.inf)))
    assert 0<upper-kin.limits[5,1]<1e-7  # First float32 input above the actual pinned model bound.
    for info in pool.datagen_infos:info.gripper_action['tool0'].fill_(upper)
    monkeypatch.setattr(datagen,'load_inputs',lambda plan:(catalog,pool,cfg,kin))
    result=datagen.run(plan,events=lambda row:None,commands=lambda:())
    record=history(plan.output_path)[0]
    assert result.completed_episodes==0 and not load_catalog(plan.output_path).episodes
    assert record['status']=='failure' and record['diagnostics']['steps']==399
    assert record['diagnostics']['saturation']['per_joint_counts']['gripper']==399
    assert record['diagnostics']['category']=='grasp_failure'
    assert 'invalid_ik' not in record['diagnostics']


# Dataset append

def execution():
    return dict(stage='source',engine='mujoco',scene_identity={'revision':'r'},model_sha256='model',calibration={},task_code={},seed=7,recording={'joint_order':['q'],'position_target_policy':'saturation_inward_v1'},active_objects=['cube'],partition='unpartitioned',rng_policy='source_base_seed_plus_attempt_minus_one',episodes=2)

def add(owner):
    import torch
    number=max((r['attempt'] for r in history(owner.root)),default=0)+1
    segment=owner.segment('source-'+str(number));claim=owner.claim_attempt(segment);ep=native_api()[0]();ep.data={'actions':torch.zeros((2,7))};ep.success=True
    segment.write_episode(ep,episode_id='source-'+str(number));segment.record_attempt(claim,status='success',episode_id='source-'+str(number));segment.commit()

def test_recipe_uses_additional_count_and_existing_output_only_with_explicit_resume(tmp_path):
    import yaml
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    root=Path(__file__).resolve().parents[2]
    spec=yaml.safe_load((root/'docs/evidence/simulation-workflows/mujoco-worker-final.yaml').read_text());spec['execution'].pop('target_successes');spec['execution'].update(num_episodes=2,resume=False,env_num=1);spec['output']['directory']=str(tmp_path/'data')
    path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(spec));registry=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement'))
    plan=prepare_recipe(read_recipe(path),tasks=registry);assert plan.effective_settings['execution']['num_episodes']==2
    cfg=execution();cfg['stage']='source'
    with NativeRun(tmp_path/'data',cfg) as owner:add(owner)
    with pytest.raises(ValueError):prepare_recipe(read_recipe(path),tasks=registry)
    # Wrong stage still rejected as early as preparation, before engine or append.
    spec['execution']['resume']=True;path.write_text(yaml.safe_dump(spec))
    with pytest.raises(ValueError):prepare_recipe(read_recipe(path),tasks=registry)


# Random workspace

def _random_plan(tmp_path):
    import yaml
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    root=Path(__file__).resolve().parents[2]
    spec=yaml.safe_load((root/'docs/evidence/simulation-workflows/mujoco-worker-final.yaml').read_text())
    for item in spec['objects'].values():item['placement']={'function':'placement.random_workspace','params':{'frame':'object_marker','support':'table','workspace':'marker'}}
    from mujoco_fixture import current_recordings
    spec['inputs']['dataset']=str(current_recordings()[1])
    spec['output']['directory']=str(tmp_path/'dataset');spec['execution']['max_attempts']=1
    path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(spec,sort_keys=False))
    return prepare_recipe(read_recipe(path),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))

def test_invalid_candidates_close_attempt_without_episode_or_unknown_claim(tmp_path):
    from robot_learning_workbench.engines.mujoco.datagen import run
    from robot_learning_workbench.data.native import load_catalog,history
    plan=_random_plan(tmp_path)
    def reject(*args,**kw):p._fail('INVALID_PLACEMENT','cube_red','Impossible controlled fixture',attempts=1000)
    with patch.object(p,'workspace_reset_poses',side_effect=reject):
        result=run(plan,events=lambda _:None,commands=lambda:())
    assert result.completed_episodes==0 and result.attempt_summary['budget_exhausted']
    assert not load_catalog(plan.output_path).episodes
    rows=history(plan.output_path);assert len(rows)==1 and rows[0]['status']=='failure'
    assert rows[0]['diagnostics']['code']=='INVALID_PLACEMENT'

def test_engine_reset_exception_is_not_candidate_rejection(tmp_path):
    from robot_learning_workbench.engines.mujoco.datagen import run
    from robot_learning_workbench.data.native import load_catalog,history
    plan=_random_plan(tmp_path);error=ValueError('Controlled SDK state error');error.placement_records={'cube_red':{'applied':'unknown'}}
    with patch('robot_learning_workbench.engines.mujoco.source.reset_placements',side_effect=error):
        with pytest.raises(ValueError,match='SDK state'):run(plan,events=lambda _:None,commands=lambda:())
    assert not load_catalog(plan.output_path).episodes
    rows=history(plan.output_path);assert rows[0]['diagnostics']['category']=='engine_reset_error'
    assert rows[0]['diagnostics']['effect']=='unknown'
    assert rows[0]['diagnostics']['placements']['cube_red']['applied']=='unknown'


def test_failed_placement_cancels_before_claiming_another_attempt(tmp_path):
    from test_native_dataset import execution
    from robot_learning_workbench.engines.common import run_generation_attempts
    from robot_learning_workbench.tasks.registry import TaskError
    events = []
    def place():
        raise TaskError('INVALID_PLACEMENT','test','outside')
    def poll():
        return [{'kind':'cancel', 'command_id':'stop'}] if history(owner.root) else []
    with NativeRun(tmp_path/'run', execution()) as owner:
        result = run_generation_attempts(owner,None,None,execution(),reset=lambda:None,place=place,
            generate=None,events=events.append,commands=poll,random_poses=True)
    assert len(history(owner.root)) == 1 and result.status == 'cancelled'
    assert [e['payload']['command_id'] for e in events if e['kind']=='command_ack'] == ['stop']


@pytest.mark.parametrize('phase', ['cancel', 'restore_episode', 'generate_attempt'])
def test_parallel_datagen_distinguishes_precancel_and_nonplacement_task_error(tmp_path, monkeypatch, phase):
    from types import SimpleNamespace
    import mujoco
    from robot_learning_workbench.engines.mujoco import datagen, source, state
    from robot_learning_workbench.tasks.registry import TaskError

    def fail(*a, **kw):
        raise TaskError('TASK_FAILED','simulation','physics failure')
    monkeypatch.setattr(state,'restore_episode',fail if phase == 'restore_episode' else lambda *a:None)
    monkeypatch.setattr(source,'reset_placements',lambda *a:{})
    monkeypatch.setattr(datagen,'execution_urdf',lambda scene:None)
    monkeypatch.setattr(datagen.mimic,'bind_kinematics',lambda *a, **kw:None)
    monkeypatch.setattr(datagen,'generate_attempt',fail)
    model = mujoco.MjModel.from_xml_string('<mujoco/>')
    events = []
    with NativeRun(tmp_path/'run',{'stage':'datagen','seed':7}) as owner:
        args = (SimpleNamespace(scene=None),owner,model,SimpleNamespace(urdf_sha256='rig'),None,None,None,
                {'num_envs':2,'target_successes':1,'max_attempts':3})
        if phase == 'cancel':
            result = datagen.run_parallel(*args,events=events.append,
                commands=lambda:[{'kind':'cancel','command_id':'stop'}])
            assert result.status == 'cancelled' and not history(owner.root)
            assert events == [{'kind':'command_ack','payload':{'command_id':'stop','status':'completed'}}]
        else:
            with pytest.raises(TaskError, match='physics failure'):
                datagen.run_parallel(*args,events=events.append,commands=lambda:())
            row, = history(owner.root)
            assert row['diagnostics']['category'] == 'execution_error'
            assert row['diagnostics']['phase'] == phase
