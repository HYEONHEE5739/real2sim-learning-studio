"""Isaac datagen contracts and regressions."""

from mujoco_fixture import task_package, task_config, task_recipe
import pytest
import sys

from pathlib import Path
from robot_learning_workbench import recipe
from robot_learning_workbench.data.native import history, NativeRun, read_json
from robot_learning_workbench.engines.isaac import datagen, env_cfg, source
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.tasks.registry import TaskError
from authoring_fixture import recipe_preparation_registry as registry, scene
from types import SimpleNamespace


# Datagen settings


# Isaac datagen

ROOT=Path(__file__).resolve().parents[2]

def test_isaac_annotation_model_and_pool_are_ready_for_fixed_ik(tmp_path):
    import yaml
    from robot_learning_workbench.engines.isaac.datagen import load_inputs
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    spec=task_recipe(isaac=True)
    spec['output']['directory']=str(tmp_path/'out')
    p=tmp_path/'r.yaml';p.write_text(yaml.safe_dump(spec,sort_keys=False));plan=prepare_recipe(read_recipe(p),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))
    catalog,pool,settings,kin=load_inputs(plan)
    assert len(catalog.episodes)==1 and pool.subtask_boundaries['tool0']==[[(0,20),(20,40)]]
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
    catalog = SimpleNamespace(identity={'dataset_id':'source'},execution=dict(partition='train',robot_model={'axis':'z'},execution_basis={'units':'rad'}),episodes=[])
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

    monkeypatch.setitem(sys.modules,'isaaclab.envs',SimpleNamespace(ManagerBasedEnv=lambda **_:env))
    monkeypatch.setattr(env_cfg,'build_env_cfg',lambda *_,**__:None)
    monkeypatch.setattr(datagen,'load_inputs',lambda _:(catalog,pool,{},SimpleNamespace(identity={})))
    monkeypatch.setattr(source,'execution_contract',lambda *_:dict(catalog.execution,engine='isaac'))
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

    from scene_contract.package import load_scene
    from robot_learning_workbench.data.control_contract import kinematic_model
    from scene_contract.so101 import execution_urdf
    from mujoco_fixture import task_package
    scene = load_scene(task_package(True)/'scene.json')
    placement = FunctionBinding('objects.cube_red.placement','placement.fixed_xy','placement',
                                {'xy_m':[.1,.2]},None,{},())
    plan = SimpleNamespace(stage='source', scene=scene, resolved_inputs={}, scene_identity={},
                           function_bindings={'objects.cube.placement':placement},
                           effective_settings={'execution':{}},object_order=('cube_red',))
    config = source.execution_contract(plan,dict(task_config(isaac=True),active_object_ids=[]))
    assert config['robot_model']==kinematic_model(execution_urdf(scene))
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
