"""Isaac datagen contracts and regressions."""

import json
import pytest
import sys

from copy import deepcopy
from dataclasses import asdict, replace
from importlib import import_module
from pathlib import Path
from robot_learning_workbench import recipe
from robot_learning_workbench.data.native import (
    file_sha256,
    history,
    load_catalog,
    NativeRun,
    read_json,
)
from robot_learning_workbench.engines.isaac import datagen, env_cfg, source
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.tasks.registry import TaskError
from test_recipe_preparation import recipe_preparation_registry as registry, scene, source_doc
from types import SimpleNamespace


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

@pytest.mark.parametrize(('selected', 'recorded', 'recipe_value', 'recorded_value'), [('isaac', 'mujoco', 'isaaclab', 'mujoco')])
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

@pytest.mark.parametrize('engine',['isaac'])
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


# Isaac datagen

ROOT=Path(__file__).resolve().parents[2]

def test_isaac_annotation_model_and_pool_are_ready_for_fixed_ik(tmp_path):
    import yaml
    from robot_learning_workbench.engines.isaac.datagen import load_inputs
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    settings=json.loads((ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text())
    spec=dict(schema_version=1,stage='datagen',engine='isaaclab',inputs={'scene':str(Path(settings['package_root'])/'scene.json'),'dataset':str(ROOT/'docs/evidence/simulation-workflows/isaac-production-annotation-second/annotation')},execution={'target_successes':1,'max_attempts':2,'seed':1047,'headless':True},output={'directory':str(tmp_path/'out')},objects={n:{'placement':{'function':'placement.fixed_xy','params':{'frame':'world','support':'table','xy_m':[i*.055,-.22]}}} for i,n in enumerate(('cube_red','cube_blue','cube_green'))},functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup_a'}}})
    p=tmp_path/'r.yaml';p.write_text(yaml.safe_dump(spec,sort_keys=False));plan=prepare_recipe(read_recipe(p),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))
    catalog,pool,settings,kin=load_inputs(plan)
    assert len(catalog.episodes)==1 and pool.subtask_boundaries['tool0']==[[(0,223),(223,388)]]
    assert kin.identity['policy']=='best_effort'

def test_isaac_datagen_publishes_measured_finger_contacts_alongside_force(tmp_path,monkeypatch):
    from types import SimpleNamespace as NS
    import numpy as np
    import torch
    from robot_learning_workbench.data import native, video
    from robot_learning_workbench.engines.isaac import annotation, datagen, state
    from robot_learning_workbench.generation import mimic
    from robot_learning_workbench.robot.calibration import JOINTS

    q=np.zeros(6,dtype=np.float32)
    pose=np.eye(4)
    force=np.array([[.2,0,0],[0,0,0]],dtype=np.float32)
    accepted=NS(kind='predicate',name='fixture.acceptance',requires=(),params={})
    plan=NS(function_bindings={'acceptance':accepted},effective_settings={'execution':{}},
            tasks=NS(functions={accepted.name:NS(callable=lambda row,params:True)}))
    cfg=NS(workbench_joint_limits_rad=[[-2,2]]*6,workbench_inputs={'profile':{'robot_base':{'T_world':pose}}})
    scene=type('Scene',(dict,),{})()
    scene['robot']=NS(joint_names=JOINTS,data=NS(joint_pos_target=torch.zeros((1,6))))
    scene.env_origins=torch.zeros((1,3))
    env=NS(scene=scene,cfg=cfg,step_dt=1/30)
    pool=NS(env_cfg=NS(subtask_configs={'tool0':[None]}))
    waypoint=NS(pose=torch.eye(4),gripper_action=torch.zeros(1),noise=0.)
    monkeypatch.setattr(state,'initial_state',lambda *args,**kwargs:{'articulation':{},'rigid_object':{}})
    monkeypatch.setattr(mimic,'randomize_boundaries',lambda *args,**kwargs:{})
    monkeypatch.setattr(mimic,'plan_subtask',lambda *args,**kwargs:
        NS(source_index=0,source_episode='input',boundary=(0,1),waypoints=[waypoint]))
    monkeypatch.setattr(mimic,'solve_dls',lambda *args,**kwargs:NS(command=q.copy(),diagnostics={}))
    monkeypatch.setattr(mimic,'ik_record',lambda *args,**kwargs:{})

    def sample(env,plan,phase,tick,eid,signals,*,env_index):
        return dict(phase=phase,tick=tick,dt_s=env.step_dt,joint_positions=q,joint_velocities=q,
                    eef_pose=pose,object_poses={},contacts={'left':True,'right':False,'force_w':force},
                    cameras={name:{'rgb':np.zeros((8,8,3),dtype=np.uint8)} for name in ('side','wrist')})

    monkeypatch.setattr(annotation,'task_sample',sample)
    monkeypatch.setattr(video,'AsyncVideoWriter',lambda path,**kwargs:
        NS(video_path=path,_closed=True,write=lambda rgb:None,close=lambda:None))
    with native.NativeRun(tmp_path/'generated',dict(stage='datagen',engine='isaac',seed=7)) as owner:
        segment=owner.segment('one')
        claim=owner.claim_attempt(segment)
        stream=datagen.generation_steps(plan,env,pool,NS(model_sha256='test'),segment,claim,
                                        events=lambda _:None,commands=lambda:())
        np.testing.assert_array_equal(next(stream),q)
        with pytest.raises(StopIteration) as done:
            next(stream)
        episode,_,report=done.value.value
        assert report['status']=='success'
        segment.write_episode(episode,episode_id='generated')
        segment.record_attempt(claim,status='success',episode_id='generated');segment.commit()
    [stored]=native.load_catalog(owner.root).episodes
    contacts=native.read_array(stored,'states/finger_contact')
    assert contacts.dtype==np.bool_
    np.testing.assert_array_equal(contacts,[[True,False]])
    np.testing.assert_array_equal(native.read_array(stored,'states/contact_force_w'),force[None])


# Isaac datagen execution

@pytest.mark.parametrize('fatal',[True,False])
def test_vector_records_placements_and_stops_peers_on_fatal_error(tmp_path,monkeypatch,fatal):
    error = RuntimeError('injected encoder failure')
    attempts = []
    closed = []
    bound = tmp_path/'bound.urdf'
    reset_slots = []
    env = SimpleNamespace(num_envs=2, device='cpu', reset=lambda *, env_ids:reset_slots.extend(env_ids.tolist()),
                          cfg=SimpleNamespace(workbench_inputs={'robot_urdf':bound}))
    plan = SimpleNamespace(scene=None, function_bindings={})
    catalog = SimpleNamespace(execution={'model_config':{}})
    references = []

    def generate(*args, env_index, **kwargs):
        claim = args[-1]
        attempts.append(claim['attempt'])
        if fatal and claim['attempt'] == 1:
            raise error
        try:
            yield None
            return None, {}, {'status':'failure', 'category':'place_failure', 'ik_diagnostics':[]}
        finally:
            closed.append(env_index)

    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *_:{'robot_urdf':tmp_path/'raw.urdf'})
    monkeypatch.setattr(datagen.mimic,'bind_kinematics',lambda path,**_:references.append(path))
    placement = {'cube':{'applied':True}}
    def place(_, engine, *, env_index, reset_first):
        assert engine is env and not reset_first and reset_slots[-1] == env_index
        return placement
    monkeypatch.setattr(source,'reset_placements',place)
    monkeypatch.setattr(datagen,'generation_steps',generate)
    with NativeRun(tmp_path/'dataset',{'stage':'datagen','seed':7}) as owner:
        args = plan,owner,env,None,catalog,SimpleNamespace(model_sha256='bound')
        opts = {'target_successes':2,'max_attempts':3 if fatal else 2}
        if fatal:
            with pytest.raises(RuntimeError) as caught:
                datagen.run_vector(*args,opts,events=lambda _:None,commands=lambda:())
            assert caught.value is error
        else:
            result = datagen.run_vector(*args,opts,events=lambda _:None,commands=lambda:())
            assert result.attempt_summary['budget_exhausted']
        rows = history(owner.root)
    assert attempts == [1,2] and closed == ([1] if fatal else [0,1])
    assert reset_slots == [0,1]
    assert references == [bound,bound]
    assert [row['status'] for row in rows] == ['failure','failure']
    assert [row['diagnostics']['category'] for row in rows] == (
        ['execution_error','vector_execution_error'] if fatal else ['place_failure','place_failure'])
    assert rows[0]['diagnostics']['placements']==placement
    if not fatal:
        assert rows[1]['diagnostics']['placements']==placement

@pytest.mark.parametrize(('kind','expected_attempts','fresh_worker'),[
    ('random_current',2,False),
    ('random_legacy',1,True),
    ('fixed',2,False),
])
def test_single_env_placement_history_separates_candidate_failure_from_worker_scope(
    tmp_path,monkeypatch,kind,expected_attempts,fresh_worker,
):
    from robot_learning_workbench import recipe

    options = {'seed':7,'max_attempts':2,
               **({'target_successes':2} if kind == 'random_legacy' else {'num_episodes':2})}
    function = 'placement.fixed_xy' if kind == 'fixed' else 'placement.random_workspace'
    binding = recipe.FunctionBinding('objects.cube.placement',function,'placement',{},None,{},())
    plan = SimpleNamespace(stage='datagen',output_path=tmp_path/'dataset',scene=None,resolved_inputs={},
                           effective_settings={'execution':options},
                           function_bindings={binding.role:binding})
    catalog = SimpleNamespace(identity={'dataset_id':'source'},execution={'partition':'train'},episodes=[])
    pool = SimpleNamespace(episode_ids=[],env_cfg=SimpleNamespace(subtask_configs={}))
    resets = []
    env = SimpleNamespace(num_envs=1,reset=lambda:resets.append(True),close=lambda:None)

    placements = {'cube':{'applied':True}}
    calls = []

    def reset_placements(*_, reset_first):
        assert not reset_first and len(resets) == len(calls) + 2
        calls.append('reset')
        if kind != 'fixed' and len(calls)==1:
            raise TaskError('INVALID_PLACEMENT','cube','infeasible sample')
        return placements

    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setitem(sys.modules,'isaaclab.envs',SimpleNamespace(ManagerBasedEnv=lambda **_:env))
    monkeypatch.setattr(env_cfg,'build_env_cfg',lambda *_,**__:None)
    monkeypatch.setattr(datagen,'load_inputs',lambda _:(catalog,pool,{},SimpleNamespace(identity={})))
    monkeypatch.setattr(source,'execution_contract',lambda *_:{'engine':'isaac'})
    monkeypatch.setattr(source,'reset_placements',reset_placements)
    monkeypatch.setattr(datagen,'generate_attempt',lambda *_,**__:(None,{},{
        'status':'failure','category':'place_failure','ik_diagnostics':[],
    }))
    result = datagen.run(plan,events=lambda _:None,commands=lambda:())
    rows = history(plan.output_path)
    assert len(rows) == expected_attempts
    assert len(resets) == expected_attempts + 1  # Initial engine warmup and one reset per attempt.
    assert result.attempt_summary['fresh_worker_required'] is fresh_worker
    assert read_json(plan.output_path/'run.json')['closed']
    if kind != 'fixed':
        assert rows[0]['diagnostics']['category']=='invalid_placement'
    if expected_attempts > 1:
        assert rows[-1]['diagnostics']['placements']==placements

def test_isaac_source_execution_pins_placement_bindings(tmp_path,monkeypatch):
    from robot_learning_workbench.recipe import FunctionBinding

    urdf = tmp_path/'robot.urdf'
    urdf.write_text('<robot name="fixture"/>')
    placement = FunctionBinding('objects.cube.placement','placement.fixed_xy','placement',
                                {'xy_m':[.1,.2]},None,{},())
    robot = {'joint_order':['pan','lift','elbow','pitch','roll','gripper']}
    plan = SimpleNamespace(stage='source', scene=SimpleNamespace(scene={'robot':robot,'objects':{}},calibration={}),
                           scene_identity={}, function_bindings={'objects.cube.placement':placement},
                           effective_settings={'execution':{},'task_modules_sha256':{},'code_files':{}},
                           object_order=('cube',))
    monkeypatch.setattr(source,'model_identity',lambda *_:'test-model')
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *_:{'robot_urdf':urdf})
    config = source.execution_contract(plan,{'active_object_ids':[]})
    assert config['urdf_sha256']==file_sha256(urdf)
    assert config['placements']['objects.cube.placement']['params']['xy_m']==[.1,.2]

def test_isaac_recorded_source_binds_its_running_environment_urdf(tmp_path,monkeypatch):
    from robot_learning_workbench.generation import mimic

    bound = tmp_path/'bound.urdf'
    env = SimpleNamespace(num_envs=2,cfg=SimpleNamespace(workbench_inputs={'robot_urdf':bound}))
    inputs = SimpleNamespace(execution={'model_config':{}},episodes=[None,None])
    references = []
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *_:{'robot_urdf':tmp_path/'raw.urdf'})
    monkeypatch.setattr(mimic,'bind_kinematics',lambda path,**_:references.append(path))
    monkeypatch.setattr(source,'initial_state',lambda *_:{})
    with NativeRun(tmp_path/'source',{'stage':'source'}) as owner:
        source.collect_vector(SimpleNamespace(scene=None),owner,env,SimpleNamespace(model_sha256='bound'),
                              inputs,{'episodes':0},events=lambda _:None,commands=lambda:())
    assert references==[bound,bound]


def test_vector_cancel_during_invalid_placement_has_no_new_attempt(tmp_path, monkeypatch):
    resets, events = [], []
    env = SimpleNamespace(num_envs=2, device='cpu', reset=lambda *, env_ids:resets.append(env_ids.item()),
                          cfg=SimpleNamespace(workbench_inputs={'robot_urdf':tmp_path/'bound.urdf'}))
    monkeypatch.setattr(datagen.mimic, 'bind_kinematics', lambda *a, **kw: None)
    def place(*a, **kw):
        raise TaskError('INVALID_PLACEMENT','cube','outside')
    monkeypatch.setattr(source, 'reset_placements', place)
    def commands():
        return [{'kind':'cancel','command_id':'stop'}] if resets else []
    with NativeRun(tmp_path/'dataset',{'stage':'datagen','seed':7}) as owner:
        result = datagen.run_vector(None,owner,env,None,None,SimpleNamespace(model_sha256='bound'),
                                    {'target_successes':2,'max_attempts':5},events=events.append,commands=commands)
    assert result.status == 'cancelled' and resets == [0]
    row, = history(owner.root)
    assert row['diagnostics']['category'] == 'invalid_placement'
    assert [e['payload']['command_id'] for e in events if e['kind']=='command_ack'] == ['stop']
