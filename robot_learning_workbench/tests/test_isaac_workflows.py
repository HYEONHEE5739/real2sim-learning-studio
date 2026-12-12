"""Isaac workflows contracts and regressions."""

import json
import numpy as np
import os
import pytest
import sys
import torch

from authoring_fixture import contact_placement_plan
from dataclasses import replace
from pathlib import Path
from robot_learning_workbench import recipe, run as w
from robot_learning_workbench.data import native as n
from robot_learning_workbench.engines.isaac import annotation, mdp, state
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.tasks.pick_place import placement_details, PlacementGeometry
from robot_learning_workbench.tasks.placement import SurfaceParams, validate_params, WorkspaceParams
from robot_learning_workbench.tasks.registry import load_registry, TaskError
from test_recipe_preparation import annotation_doc, dataset, scene, source_doc
from types import SimpleNamespace, SimpleNamespace as NS
from unittest.mock import patch


# Isaac hot path

def sample_env(count=4, device='cpu'):
    class Scene(dict):
        def __getitem__(self, key):
            if key.startswith('camera_'):
                self.camera_reads.append(key)
            return super().__getitem__(key)

    pose = torch.zeros((count, 7), device=device)
    pose[:, 0] = torch.arange(count, device=device)*2
    pose[:, 3] = 1
    robot = NS(joint_names=list(reversed(JOINTS)), body_names=['tool0'], data=NS(
        root_pose_w=pose, body_link_pose_w=pose[:, None, :],
        joint_pos=torch.arange(count*6,device=device,dtype=torch.float32).reshape(count,6),
        joint_vel=torch.zeros((count,6),device=device),
    ))
    cube_pose = pose.clone()
    cube_pose[:, 2] = .01
    cube = NS(data=NS(root_pose_w=cube_pose, root_pos_w=cube_pose[:, :3],
                      root_quat_w=cube_pose[:, 3:], root_lin_vel_w=torch.zeros((count,3),device=device)))
    target = NS(data=NS(root_pose_w=pose, root_pos_w=pose[:, :3],
                        root_quat_w=pose[:, 3:], root_lin_vel_w=torch.zeros((count,3),device=device)))
    camera = NS(data=NS(pos_w=pose[:, :3], quat_w_ros=pose[:,3:],
                        intrinsic_matrices=torch.eye(3,device=device).expand(count,-1,-1),
                        output={'rgb':torch.full((count,480,640,4),37,device=device,dtype=torch.uint8)}))
    scene = Scene(robot=robot, cube=cube, cup=target, camera_side=camera, camera_wrist=camera)
    scene.rigid_objects = dict(cube=cube, cup=target)
    scene.camera_reads = []
    return NS(num_envs=count, device=device, step_dt=1/30, scene=scene,
              cfg=NS(workbench_joint_order=JOINTS, workbench_active_objects=('cube',)))

@pytest.mark.parametrize('phase', ['episode_start', 'post_step', 'episode_end'])
def test_non_recording_phase_does_not_touch_camera(phase):
    env = sample_env()
    sample = state.read_sample(env, 2, phase, 0)
    assert not env.scene.camera_reads and sample['cameras'] == {}
    assert sample['joint_positions'].tolist() == [17.,16.,15.,14.,13.,12.]
    assert sample['object_poses']['cube'][2,3] == np.float64(np.float32(.01))
    pre = state.read_sample(env, 2, 'pre_step', 0)
    assert pre['cameras']['wrist']['rgb'].shape == (480,640,3)
    assert np.all(pre['cameras']['side']['rgb'] == 37)
    env.scene['camera_side'].data.output['rgb'].zero_()
    assert np.all(pre['cameras']['side']['rgb'] == 37)
    assert np.count_nonzero(state.read_sample(env, 2, phase, 0, include_cameras=True)['cameras']['side']['rgb']) == 0

def test_placement_only_transforms_selected_environment_once(monkeypatch):
    env = sample_env()
    sizes = []
    def subtract(target_pos, target_quat, object_pos, object_quat):
        sizes.append(len(target_pos))
        return object_pos-target_pos, object_quat

    def identity(quat, points):
        assert len(quat) == len(points) == 8
        return points

    monkeypatch.setitem(sys.modules, 'isaaclab.utils.math', NS(
        subtract_frame_transforms=subtract, quat_apply=identity))
    binding = NS(requires=('placement_points',), params=NS(object='cube', target='cup'))
    plan = NS(function_bindings={'success':binding, 'metrics':binding}, scene=NS(scene={
        'objects':{'cube':{'task_geometry':{'dimensions_m':(.02,.04,.06)}}}}))
    row = annotation.task_sample(env, plan, 'post_step', 0, 'ep', {}, env_index=2)
    assert sizes == [1]
    expected = torch.tensor([[x,y,z] for x in (-.01,.01) for y in (-.02,.02) for z in (-.03,.03)])
    expected[:,2] += torch.tensor(.01)
    assert torch.equal(row['placement_points']['cube']['points'], expected)
    assert torch.equal(row['linear_velocities']['cube'], torch.zeros(3))

def test_hot_predicates_use_one_host_decision_and_reject_nonfinite(monkeypatch):
    origin = torch.Tensor.__bool__
    decisions = []
    def boolean(value):
        decisions.append(value)
        return origin(value)
    monkeypatch.setattr(torch.Tensor, '__bool__', boolean)
    tensors = NS(root_state_w=torch.zeros((4,13)),joint_pos=torch.zeros((4,6)),joint_vel=torch.zeros((4,6)))
    env = NS(scene=NS(articulations={'robot':NS(data=tensors)}, rigid_objects={
        'cube':NS(data=NS(root_state_w=torch.zeros((4,13))))}))
    mdp.validate_post_state(env)
    assert len(decisions) == 1
    tensors.joint_vel[2,2] = float('nan')
    with pytest.raises(RuntimeError, match='effect unknown'):
        mdp.validate_post_state(env)
    decisions.clear()
    profile = PlacementGeometry((.02,)*3,(.08,)*3,.003, radial_sections_m=((-0.03,.035,.04),(0.04,.037,.042)))
    points = torch.zeros((8,3))
    assert placement_details(points, torch.zeros(3), profile)['success']
    assert len(decisions) <= 1

@pytest.mark.parametrize('reset_first', [True, False])
def test_relative_restore_writes_same_boundary_to_one_slot(reset_first):
    calls = []
    env = sample_env(2)
    env.scene.env_origins = torch.tensor([[0., 0., 0.], [2., 0., 0.]])
    env.cfg.workbench_inputs = {'profile': {'robot_base': {'T_world': np.eye(4)}}}
    env.physics_dt = 1 / 240
    env.reset = lambda *, env_ids: calls.append(('reset', env_ids.tolist()))
    env.sim = NS(forward=lambda: calls.append('forward'))
    env.scene.write_data_to_sim = lambda: calls.append('write')
    env.scene.update = lambda dt: calls.append(('update', dt))
    env.observation_manager = NS(compute=lambda: calls.append('observe'))
    robot = env.scene['robot']
    robot.data.soft_joint_pos_limits = torch.tensor([[[-2., 2.]] * 6] * 2)
    def write_joints(q, qd, *, joint_ids, env_ids):
        robot.data.joint_pos[env_ids[:, None], joint_ids] = q
        robot.data.joint_vel[env_ids[:, None], joint_ids] = qd
    robot.write_joint_state_to_sim = write_joints
    robot.set_joint_position_target = lambda q, **_: calls.append(('target', q.tolist()))
    initial = {'articulation': {'robot': {
        'root_pose': [[0., 0., 0., 1., 0., 0., 0.]], 'root_velocity': [[0.] * 6],
        'joint_position': [[0., .25, .5, .75, 1., 1.25]], 'joint_velocity': [[0.] * 6],
    }}, 'rigid_object': {}}
    for name, obj in env.scene.rigid_objects.items():
        obj.write_root_pose_to_sim = lambda pose, *, env_ids, obj=obj: obj.data.root_pose_w.index_copy_(0, env_ids, pose)
        obj.write_root_velocity_to_sim = lambda velocity, *, env_ids: None
        initial['rigid_object'][name] = {'root_pose': [[.125, 0., .25, 1., 0., 0., 0.]], 'root_velocity': [[0.] * 6]}

    if not reset_first:
        env.reset(env_ids=torch.tensor([1]))
    state.restore_episode(env, [1], initial, is_relative=True, reset_first=reset_first)

    assert calls == [('reset', [1]), ('target', initial['articulation']['robot']['joint_position']),
                     'write', 'forward', ('update', env.physics_dt), 'observe']
    assert robot.data.joint_pos.tolist() == [[0., 1., 2., 3., 4., 5.], [1.25, 1., .75, .5, .25, 0.]]
    torch.testing.assert_close(env.scene['cube'].data.root_pose_w[:, :3], torch.tensor([[0., 0., .01], [2.125, 0., .25]]))


# Isaac vector steps

def test_vector_tick_preserves_pending_pre_rows_while_one_env_restarts(monkeypatch):
    from robot_learning_workbench.engines.isaac import mdp
    from types import SimpleNamespace as NS
    import torch
    env=NS(num_envs=2,cfg=NS(workbench_joint_order=['q'+str(i) for i in range(6)]),scene={'robot':NS(joint_names=['q'+str(i) for i in range(6)],data=NS(joint_pos_target=torch.zeros(2,6)))})
    steps=[];resumed=[]
    monkeypatch.setattr(mdp,'apply_joint_targets',lambda e,q:steps.append(q.copy()))
    def one(i,length):
        for t in range(length):yield np.full(6,10*i+t);resumed.append((i,t))
        return 'done-'+str(i)
    streams={0:one(0,1),1:one(1,3)};ready={}
    assert mdp.advance_streams(env,streams,ready)==({},True)
    done,stepped=mdp.advance_streams(env,streams,ready);assert done=={0:'done-0'} and not stepped
    assert resumed==[(0,0),(1,0)] and len(steps)==1
    streams[0]=one(2,1)
    assert mdp.advance_streams(env,streams,ready)==({},True)
    np.testing.assert_array_equal(steps[-1][:,0],[20,11])
    assert resumed==[(0,0),(1,0)]

def test_global_pause_preserves_prepared_rows_until_real_vector_step(monkeypatch):
    from robot_learning_workbench.engines.isaac import mdp
    from types import SimpleNamespace as NS
    import torch
    env=NS(num_envs=2,cfg=NS(workbench_joint_order=['q'+str(i) for i in range(6)]),scene={'robot':NS(joint_names=['q'+str(i) for i in range(6)],data=NS(joint_pos_target=torch.zeros(2,6)))})
    applied=[];monkeypatch.setattr(mdp,'apply_joint_targets',lambda e,t:applied.append(t.copy()))
    def steps():yield np.ones(6);raise AssertionError('Cannot resume post logic without physics')
    streams={0:steps(),1:steps()};ready={}
    assert mdp.advance_streams(env,streams,ready,pause_check=lambda:True)==({},False)
    assert len(ready)==2 and not applied
    assert mdp.advance_streams(env,streams,ready,pause_check=lambda:False)==({},True)
    assert len(applied)==1 and not ready

def test_vector_delivery_feedback_times_only_the_applied_batch(monkeypatch):
    from types import SimpleNamespace as NS
    import torch
    from robot_learning_workbench.engines.isaac import mdp

    names = [f'q{i}' for i in range(6)]
    env = NS(num_envs=2, cfg=NS(workbench_joint_order=names),
             scene={'robot': NS(joint_names=names, data=NS(joint_pos_target=torch.zeros(2, 6)))})
    ticks = iter([20_000_000, 24_500_000])
    monkeypatch.setattr(mdp.time, 'perf_counter_ns', lambda: next(ticks))
    applied = []
    monkeypatch.setattr(mdp, 'apply_joint_targets', lambda _, targets: applied.append(targets.copy()))
    def stream(target):
        return (yield np.full(6, target))
    streams = {0: stream(.1), 1: stream(-.2)}
    ready, delivery = {}, {}
    assert mdp.advance_streams(env, streams, ready, pause_check=lambda: True, delivery_ms=delivery) == ({}, False)
    assert not delivery and not applied
    assert mdp.advance_streams(env, streams, ready, delivery_ms=delivery) == ({}, True)
    np.testing.assert_allclose(applied[0][:, 0], [.1, -.2])
    assert mdp.advance_streams(env, streams, ready, delivery_ms=delivery) == ({0: 4.5, 1: 4.5}, False)
    assert not delivery


# Isaac workflows

ROOT=Path(__file__).resolve().parents[2]

def test_isaac_recording_preserves_native_dtype_and_phase():
    from robot_learning_workbench.engines.isaac.source import record_frame
    from robot_learning_workbench.data.native import native_api
    q=np.zeros(6,dtype=np.float32);pose=np.eye(4)
    row=dict(joint_positions=q,joint_velocities=q.copy(),eef_pose=pose,object_poses={'cube_red':pose})
    ep=native_api()[0]();record_frame(ep,row,pose,q,time_s=0.,base=pose)
    ep.pre_export()
    assert ep.data['joint_targets'].numpy().dtype==np.float32
    assert ep.data['obs']['policy']['joint_vel'].numpy().dtype==np.float32
    assert ep.data['obs']['datagen_info']['eef_pose']['tool0'].numpy().dtype==np.float32

@pytest.mark.parametrize('env_count',[1,2])
def test_isaac_annotation_preserves_source_metadata_for_all_env_counts(tmp_path,monkeypatch,env_count):
    import sys
    from types import SimpleNamespace as NS
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data import native
    from robot_learning_workbench.engines.isaac import annotation, env_cfg
    from robot_learning_workbench.robot.calibration import JOINTS
    from test_native_dataset import episode

    camera_record={'author':'test Source','observed_frame_index':[0,1,2]}
    recording=dict(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',
                   observation_phase='pre_step',task_phase='post_step',fps=30,resolution=[640,480])
    with native.NativeRun(tmp_path/'source',dict(stage='source',engine='isaac',
                          recording=recording,model_config={'active_object_ids':[]})) as owner:
        segment=owner.segment('demo')
        segment.write_episode(episode(),episode_id='original',metadata=camera_record);segment.commit()
    source=native.load_catalog(owner.root)
    urdf=tmp_path/'robot.urdf'
    urdf.write_text('<robot name="fixture"/>')
    plan=NS(engine='isaac',scene=NS(),scene_identity=None,input_documents={},resolved_inputs={'dataset':{'path':source.root}},
            output_path=tmp_path/'annotation',effective_settings={'execution':{'num_envs':env_count,'mode':'auto'},
                                                                  'task_modules_sha256':{},'code_files':{}})
    env=NS(num_envs=env_count,reset=lambda:None,close=lambda:None)
    monkeypatch.setitem(sys.modules,'isaaclab.envs',NS(ManagerBasedEnv=lambda cfg:env))
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda plan:None)
    monkeypatch.setattr(annotation,'settings_for',lambda *args:{})
    monkeypatch.setattr(annotation,'model_identity',lambda *args:source.execution.get('model_sha256'))
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *args:{'robot_urdf':urdf})
    monkeypatch.setattr(env_cfg,'build_env_cfg',lambda *args,**kwargs:{})

    def replay(*args,**kwargs):
        return episode(),{},dict(status='success',trace=['debug'],source_initial_state={'marker':123})

    def replay_steps(*args,**kwargs):
        yield from ()
        return replay(*args,**kwargs)

    monkeypatch.setattr(annotation,'replay_episode',replay)
    monkeypatch.setattr(annotation,'replay_steps',replay_steps)
    observed=[]
    result=annotation.run(plan,events=observed.append,commands=lambda:())
    assert result.status=='completed' and result.completed_episodes==1
    [published]=native.load_catalog(plan.output_path).episodes
    assert published.metadata['source_metadata']==source.episodes[0].metadata
    assert published.metadata['source_lineage']['episode_id']=='original'
    assert published.metadata['source_initial_state']=={'marker':123}
    assert 'trace' not in published.metadata
    [attempt]=native.history(plan.output_path)
    assert 'source_initial_state' not in attempt['diagnostics']
    assert any(event['kind']=='episode_committed' for event in observed)

def test_isaac_engine_settings_are_scene_bound():
    from robot_learning_workbench.engines.isaac.source import validate_settings
    settings=json.loads((ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text())
    validate_settings(settings)
    with pytest.raises(ValueError):validate_settings({**settings,'isaac':{'physics_timestep_s':1/240,'decimation':7}})

def test_post_physics_nonfinite_state_is_unknown_failure():
    import torch
    from types import SimpleNamespace as NS
    from robot_learning_workbench.engines.isaac.mdp import validate_post_state
    robot=NS(data=NS(root_state_w=torch.zeros(1,13),joint_pos=torch.zeros(1,6),joint_vel=torch.zeros(1,6)))
    env=NS(scene=NS(articulations={'robot':robot},rigid_objects={}))
    validate_post_state(env)
    robot.data.joint_vel[0,-1]=float('nan')
    with pytest.raises(RuntimeError,match='after command'):validate_post_state(env)

def test_fixed_robot_root_is_not_reapplied_as_a_measurement_command():
    import torch
    from types import SimpleNamespace as NS
    from robot_learning_workbench.engines.isaac.state import restore_episode
    from robot_learning_workbench.robot.calibration import JOINTS
    calls=[]
    def forbidden(*a,**k):raise AssertionError('Fixed root must remain authored by Scene reset')
    robot=NS(joint_names=list(JOINTS),data=NS(soft_joint_pos_limits=torch.tensor([[[-3.,3.]]*6])),write_root_pose_to_sim=forbidden,write_root_velocity_to_sim=forbidden,write_joint_state_to_sim=lambda *a,**k:calls.append('joints'),set_joint_position_target=lambda *a,**k:calls.append('target'))
    class Scene(dict):
        def write_data_to_sim(self):pass
        def update(self,dt):pass
    scene=Scene(robot=robot);scene.rigid_objects={};scene.env_origins=torch.zeros((1,3))
    env=NS(device='cpu',num_envs=1,cfg=NS(workbench_joint_order=JOINTS,workbench_inputs={'profile':{'robot_base':{'T_world':np.eye(4)}}}),scene=scene,reset=lambda **kw:None,sim=NS(forward=lambda:None),physics_dt=1/240,observation_manager=NS(compute=lambda:{}))
    values={'articulation':{'robot':{'root_pose':np.array([[0.,0,0,1,0,0,0]],dtype=np.float32),'root_velocity':np.zeros((1,6),np.float32),'joint_position':np.zeros((1,6),np.float32),'joint_velocity':np.zeros((1,6),np.float32)}},'rigid_object':{}}
    restore_episode(env,[0],values)
    assert calls==['joints','target']

def test_annotation_uses_recorded_creation_order_not_empty_recipe_objects():
    from types import SimpleNamespace as NS
    from robot_learning_workbench.engines.isaac.source import settings_for
    settings=json.loads((ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text())
    plan=NS(stage='annotation',object_order=(),effective_settings={'execution':{}},input_documents={})
    assert settings_for(plan,settings)['active_object_ids']==settings['active_object_ids']

def test_incompatible_fixed_root_is_rejected_before_reset():
    from types import SimpleNamespace as NS
    from robot_learning_workbench.engines.isaac.state import validate_fixed_base
    import torch
    env=NS(cfg=NS(workbench_inputs={'profile':{'robot_base':{'T_world':np.eye(4)}}}),scene=NS(env_origins=torch.zeros((1,3))))
    root={'root_pose':np.array([[0.,0,0,1.00000024,0,0,0]]),'root_velocity':np.zeros((1,6))}
    validate_fixed_base(env,[0],root)
    root['root_pose'][0,0]=.01
    with pytest.raises(ValueError):validate_fixed_base(env,[0],root)
    root['root_pose'][0,0]=0;root['root_velocity'][0,0]=.01
    with pytest.raises(ValueError):validate_fixed_base(env,[0],root)

def test_multi_episode_isaac_annotation_keeps_original_initial_contract():
    from types import SimpleNamespace
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench.engines.isaac.annotation import validate_source
    contract={'stage':'source','engine':'isaac','recording':{'joint_order':list(JOINTS),'units':'m_rad_s','pose_frame':'robot_base','observation_phase':'pre_step','task_phase':'post_step','fps':30,'resolution':[640,480]}}
    validate_source(SimpleNamespace(execution=contract,episodes=[SimpleNamespace(start=0,stop=None,num_frames=388)]))
    validate_source(SimpleNamespace(execution=contract,episodes=[SimpleNamespace(start=0,stop=None,num_frames=388),SimpleNamespace(start=0,stop=None,num_frames=388)]))
    with pytest.raises(ValueError,match='Nonempty'):validate_source(SimpleNamespace(execution=contract,episodes=[]))

@pytest.mark.parametrize('case',['portable','moved','unknown','missing','same_engine'])
def test_annotation_only_projects_verified_mujoco_background_state(case):
    from robot_learning_workbench.engines.isaac.annotation import _initial_for_replay
    from robot_learning_workbench.engines.isaac.state import validate_initial

    def body(position):
        return {'root_pose':np.array([[*position,1.,0,0,0]]),'root_velocity':np.zeros((1,6))}

    desk=np.eye(4);desk[:3,3]=[.1,.2,.3]
    scene={'objects':{'desk':{'frame_id':'object_desk'}},'frames':{
        'world':{'parent':None,'T_parent_from_frame':np.eye(4),'state':'reference'},
        'object_desk':{'parent':'world','T_parent_from_frame':desk,'state':'reference'},
    }}
    source={'engine':'mujoco','active_objects':['red_block'],'static_environment':['desk','cup_1']}
    initial={'articulation':{'robot':{**body([0,0,0]),'joint_position':np.zeros((1,6)),
                                    'joint_velocity':np.zeros((1,6))}},
             'rigid_object':{'desk':body([.1,.2,.3]),'cup_1':body([.4,.5,0]),'red_block':body([.3,.2,0])}}
    names=('red_block','cup_1')
    if case=='moved':
        initial['rigid_object']['desk']['root_pose'][0,0]=.2
        with pytest.raises(ValueError,match='Fixed Source object differs'):
            _initial_for_replay(initial,source,scene,names)
    elif case=='unknown':
        initial['rigid_object']['unknown']=body([0,0,0])
        with pytest.raises(ValueError,match='Unexpected Source object state: unknown'):
            _initial_for_replay(initial,source,scene,names)
    elif case in ('missing','same_engine'):
        if case=='missing':
            del initial['rigid_object']['red_block']
        else:
            source['engine']='isaac'
        state=_initial_for_replay(initial,source,scene,names)
        with pytest.raises(ValueError,match='Complete robot and exact object state required'):
            validate_initial(state,1,names)
    else:
        state=validate_initial(_initial_for_replay(initial,source,scene,names),1,names)
        assert set(state['rigid_object'])==set(names)
        assert set(initial['rigid_object'])=={'desk',*names}
        for name in names:
            np.testing.assert_array_equal(state['rigid_object'][name]['root_pose'],
                                          initial['rigid_object'][name]['root_pose'])

def test_isaac_worker_shutdown_returns_before_terminal_publication(monkeypatch):
    import sys,types
    from types import SimpleNamespace
    from robot_learning_workbench import run
    closed=[]
    class Launcher:
        def __init__(self,**settings):
            self.fast=settings.get('fast_shutdown',True);self.app=self
        def close(self):
            if self.fast:raise SystemExit('SDK fast shutdown exits before execute writes terminal result')
            closed.append(True)
    monkeypatch.setitem(sys.modules,'isaaclab.app',types.SimpleNamespace(AppLauncher=Launcher))
    result=run.StageResult('completed',(),0,{})
    monkeypatch.setattr(run.importlib,'import_module',lambda *a,**kw:SimpleNamespace(run=lambda *a,**kw:result))
    plan=SimpleNamespace(stage='annotation',engine='isaac',effective_settings={'execution':{'headless':True}})
    assert run._run_stage(plan,events=lambda e:None,commands=lambda:()) is result
    assert closed==[True]

@pytest.mark.parametrize('stage',['source','annotation','datagen','simulation_evaluation'])
def test_supervised_isaac_worker_defers_kit_exit(monkeypatch,stage):
    import sys
    from contextlib import ExitStack
    from types import SimpleNamespace
    from robot_learning_workbench import run

    closed = []

    class Launcher:
        def __init__(self, **settings):
            assert settings['fast_shutdown'] is True
            self.app = self

        def close(self):
            closed.append(True)

    monkeypatch.setitem(sys.modules, 'isaaclab.app', SimpleNamespace(AppLauncher=Launcher))
    result = run.StageResult('completed', (), 0, {})
    monkeypatch.setattr(run.importlib, 'import_module',
                        lambda *a, **kw: SimpleNamespace(run=lambda *a, **kw: result))
    plan = SimpleNamespace(stage=stage, engine='isaac', effective_settings={'execution': {}})
    with ExitStack() as runtime:
        assert run._run_stage(plan, events=lambda e: None, commands=lambda: (), runtime=runtime) is result
        assert not closed
    assert closed == [True]

def test_failed_isaac_run_switches_to_normal_teardown_after_writing_result(monkeypatch):
    import sys
    from types import SimpleNamespace
    from robot_learning_workbench import run

    steps=[]
    def execute(request,*,_runner,runtime):
        runtime.callback(steps.append,'close')
        steps.append('saved')
        return run.RunResult('run','failed')

    settings=SimpleNamespace(set_bool=lambda name,value:steps.append((name,value)))
    monkeypatch.setitem(sys.modules,'carb.settings',SimpleNamespace(get_settings=lambda:settings))
    monkeypatch.setattr(run,'_execute',execute)
    assert run.execute(None).status=='failed'
    assert steps==['saved',('/app/fastShutdown',False),'close']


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

def test_isaac_partial_reset_error_marks_per_object_application_unknown(tmp_path):
    """Controlled SDK error path only; never counted as real Isaac execution."""
    from types import SimpleNamespace
    from robot_learning_workbench.engines.isaac.source import reset_placements
    plan=_random_plan(tmp_path)
    initial={'rigid_object':{n:{'root_pose':np.array([[0.,0.,0.,1.,0.,0.,0.]]),'root_velocity':np.zeros((1,6))} for n in plan.object_order}}
    import torch
    env=SimpleNamespace(scene=SimpleNamespace(env_origins=torch.zeros((1,3))),cfg=SimpleNamespace(workbench_inputs={'active_object_ids':plan.object_order,'compiled_physics':{'objects':{}}}))
    with patch('robot_learning_workbench.engines.isaac.source.initial_state',return_value=initial), \
         patch('robot_learning_workbench.engines.isaac.state.restore_episode',side_effect=RuntimeError('SDK partial write')), \
         patch.object(np.random,'default_rng',return_value=np.random.Generator(np.random.PCG64(9))):
        with pytest.raises(RuntimeError,match='partial write') as caught:reset_placements(plan,env)
    assert all(row['applied']=='unknown' for row in caught.value.placement_records.values())


# Real sim observation

def test_isaac_worker_preview_replaces_latest_request_at_camera_rate(tmp_path, monkeypatch):
    from robot_learning_workbench.robot import render_transport

    renderer = render_transport.RenderProcess.__new__(render_transport.RenderProcess)
    renderer.root = tmp_path
    renderer.engine = 'isaac'
    renderer.last_request = renderer.number = 0
    now = 1_000_000_000
    monkeypatch.setattr(render_transport.time, 'monotonic_ns', lambda: now)
    renderer.observe([0.] * 6)
    now += 20_000_000
    renderer.observe([.1] * 6)
    latest = tmp_path / 'latest.json'
    assert json.loads(latest.read_text())['q'] == [0.] * 6

    now += 20_000_000
    renderer.observe([.2] * 6)
    assert json.loads(latest.read_text())['q'] == [.2] * 6
    assert sorted(path.name for path in tmp_path.iterdir()) == ['latest.json']


# Reset spawn batch

@pytest.mark.parametrize('engine_name', ['isaac'])
@pytest.mark.parametrize('obstacle_role', ['background', 'workspace'])
def test_mixed_placement_checks_colliders_for_fixed_siblings(monkeypatch, engine_name, obstacle_role):
    plan = contact_placement_plan((0., .11))
    scene = plan.scene.scene
    scene['objects']['cup']['role'] = obstacle_role
    scene['objects']['paper'] = {'role': 'workspace', 'frame_id': 'paper', 'collision': {
        'kind': 'primitive', 'primitive': 'box', 'dimensions_m': [.4, .4, .0005],
    }}
    scene['frames']['paper'] = {**scene['frames']['world'], 'parent': 'world'}
    red = plan.function_bindings['objects.red.placement']
    red.params = WorkspaceParams('red', 'paper', 'desk', 'paper')
    red.name = 'placement.random_workspace'
    validate_params(red.params, plan.scene)
    validate_params(plan.function_bindings['objects.blue.placement'].params, plan.scene)
    monkeypatch.setattr(np.random, 'default_rng', lambda: SimpleNamespace(uniform=lambda *args: [0., 0.]))
    import torch
    from robot_learning_workbench.engines.isaac import source, state

    env = SimpleNamespace(scene=SimpleNamespace(env_origins=torch.zeros((1, 3))),
                          cfg=SimpleNamespace(workbench_inputs={'active_object_ids': plan.object_order,
                              'compiled_physics': {'objects': {
                                  name: {'collision': True} for name in scene['objects']
                              }}}))
    initial = {'rigid_object': {
        name: {'root_pose': np.array([[*np.asarray(scene['frames'][name]['T_parent_from_frame'])[:3, 3], 1., 0., 0., 0.]]),
               'root_velocity': np.zeros((1, 6))}
        for name in plan.object_order
    }}
    writes = []
    monkeypatch.setattr(source, 'initial_state', lambda *args: writes[-1] if writes else initial)
    monkeypatch.setattr(state, 'restore_episode', lambda _env, _ids, payload, **_: writes.append(payload))
    with pytest.raises(TaskError, match='objects.blue.placement: projected_overlap_or_separation'):
        source.reset_placements(plan, env)
    assert not writes


@pytest.mark.parametrize('fail_write, expect_writes', [(False, 1), (True, 2)])
def test_isaac_plan_writes_one_environment_and_restores_snapshot_on_error(monkeypatch, fail_write, expect_writes):
    from robot_learning_workbench.engines.isaac import source, state
    import torch

    plan = contact_placement_plan((.12, 0.))
    origins = torch.tensor([[0., 0., 0.], [1.25, .75, 0.]])
    env = SimpleNamespace(scene=SimpleNamespace(env_origins=origins),
                          cfg=SimpleNamespace(workbench_inputs={'active_object_ids': plan.object_order, 'compiled_physics': {'objects': {
                              name: {'collision': True} for name in plan.scene.scene['objects']
                          }}}))
    origin = origins[1].numpy()
    initial = {'rigid_object': {
        name: {'root_pose': np.array([np.r_[np.asarray(pos) + origin, [1., 0., 0., 0.]]]),
               'root_velocity': np.ones((1, 6))}
        for name, pos in [('red', (-.12, 0., .022)), ('blue', (0., 0., .022)), ('cup', (0., .11, .05))]
    }}
    writes = []

    resets = []

    def restore(engine, ids, payload, *, reset_first=True):
        assert engine is env and ids == [1]
        resets.append(reset_first)
        writes.append(payload)
        if fail_write and len(writes) == 1:
            raise RuntimeError('fixture partial write')

    monkeypatch.setattr(source, 'initial_state', lambda env, index: writes[-1] if writes else initial)
    monkeypatch.setattr(state, 'restore_episode', restore)
    draws = iter(([0., .11], [0., 0.]))
    monkeypatch.setattr(np.random, 'default_rng', lambda: SimpleNamespace(uniform=lambda *args: next(draws)))
    if fail_write:
        with pytest.raises(RuntimeError, match='partial write') as error:
            source.reset_placements(plan, env, env_index=1, reset_first=False)
        assert writes[-1] is initial
        assert all(row['applied'] is False for row in error.value.placement_records.values())
    else:
        records = source.reset_placements(plan, env, env_index=1, reset_first=False)
        assert records['red']['validation']['attempts'] == 2
        assert all(row['applied'] and not row['physical_collision_checked'] for row in records.values())
    assert len(writes) == expect_writes
    assert resets == ([False, True] if fail_write else [False])
    assert writes[0]['rigid_object']['cup'] is initial['rigid_object']['cup']
    np.testing.assert_allclose(writes[0]['rigid_object']['red']['root_pose'][0, :3], origin + [0., 0., .022])
    np.testing.assert_array_equal(initial['rigid_object']['red']['root_velocity'], np.ones((1, 6)))


# Source function contract

@pytest.fixture
def plans(tmp_path,monkeypatch,scene):
    import uuid,sys
    from robot_learning_workbench.tasks.registry import load_registry
    name='source_contract_'+uuid.uuid4().hex;path=tmp_path/(name+'.py')
    path.write_text('''from dataclasses import dataclass
from robot_learning_workbench.tasks.registry import FunctionSpec
from robot_learning_workbench.tasks.pick_place import SignalValue
@dataclass(frozen=True)
class Params:
 threshold:float=.2
def metric(sample,*,params):return {'threshold':params.threshold,'tick':sample['tick']}
class Tracker:
 def __init__(self,p,dt):self.p=p;self.dt=dt
 def update(self,sample):
  assert self.dt==sample['dt_s']
  return SignalValue(sample['tick']>=self.p.threshold,sample['tick'],sample['phase'],{})
def tracker(*,params,episode):return Tracker(params,episode['control_dt_s'])
FUNCTIONS={'contract.metric':FunctionSpec(kind='metrics',stages={'source'},engines={'independent'},params_type=Params,callable=metric),
 'contract.tracker':FunctionSpec(kind='tracker',stages={'source'},engines={'independent'},params_type=Params,callable=tracker,bindings={'source':{'phase':'pre_step'}})}
''')
    monkeypatch.syspath_prepend(str(tmp_path));tasks=load_registry(('robot_learning_workbench.tasks.placement',name))
    def build(threshold):
        functions={'metrics':{'function':'contract.metric','params':{'threshold':threshold}},
                   'signals':{'seen':{'function':'contract.tracker','params':{'threshold':threshold}}}}
        return recipe.prepare_recipe(source_doc(tmp_path,functions=functions),scene=scene,tasks=tasks,inputs={})
    yield build
    sys.modules.pop(name,None)

def _contract(plan,engine,tmp_path,monkeypatch):
    from robot_learning_workbench.engines.isaac import source,env_cfg
    urdf=tmp_path/'model.urdf';urdf.write_text('<robot name="synthetic"><link name="base"/></robot>')
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *a:{'robot_urdf':urdf})
    monkeypatch.setattr(source,'model_identity',lambda *a:'a'*64)
    from robot_learning_workbench.robot.calibration import JOINTS
    package=NS(scene={**plan.scene.scene,'robot':{**plan.scene.scene['robot'],'joint_order':list(JOINTS)}},calibration=plan.scene.calibration)
    return source.execution_contract(replace(plan,engine='isaac',scene=package),{'active_object_ids':['cube_red']})

@pytest.mark.parametrize('engine',['isaac'])
def test_source_execution_binds_actual_function_parameters_for_every_input_kind(tmp_path,monkeypatch,plans,engine):
    plan=plans(.2);other=plans(.9);one=_contract(plan,engine,tmp_path,monkeypatch);two=_contract(other,engine,tmp_path,monkeypatch)
    assert one['source_functions']['metrics']['params']['threshold']==.2
    assert one['source_functions']['signals.seen']['params']['threshold']==.2
    assert n.semantic_identity(one)!=n.semantic_identity(two)
    # Real Source append accepts the identical producer, but never parameter drift.
    from test_native_dataset import episode
    root=tmp_path/'native'
    with n.NativeRun(root,one)as run:
        seg=run.segment('first');claim=run.claim_attempt(seg);seg.write_episode(episode(),episode_id='one');seg.record_attempt(claim,status='success',episode_id='one');seg.commit()
    before={p:n.file_sha256(p)for p in root.rglob('*')if p.is_file()}
    with pytest.raises(n.DataError,match='source_functions'):n.NativeRun(root,two,append=True)
    assert before=={p:n.file_sha256(p)for p in root.rglob('*')if p.is_file()}
    with n.NativeRun(root,one,append=True)as run:assert len(n.load_catalog(run.root).episodes)==1

def test_recorded_isaac_vector_keeps_plan_and_records_actual_declared_metrics_and_signal(tmp_path,monkeypatch,plans):
    import torch
    from robot_learning_workbench.engines.isaac import source,mdp,state
    from robot_learning_workbench.generation import mimic
    from robot_learning_workbench.robot.calibration import JOINTS
    from test_native_dataset import execution
    from test_native_dataset import episode
    plan=replace(plans(.2),engine='isaac');original=source.collection_steps
    monkeypatch.setattr(mimic,'bind_kinematics',lambda *a,**k:NS(forward_kinematics=lambda q:np.eye(4)))
    monkeypatch.setattr(source,'initial_state',lambda *a,**k:{'articulation':{},'rigid_object':{}})
    monkeypatch.setattr(state,'restore_episode',lambda *a,**k:None);monkeypatch.setattr(source,'reset_placements',lambda *a,**k:None)
    monkeypatch.setattr(source,'pose_delta_action',lambda *a:torch.zeros(7))
    def sample(env,index,phase,tick,**kwargs):
        return dict(episode_id=kwargs['episode_id'],env_index=index,phase=phase,tick=tick,joint_positions=np.ones(6,np.float32),
            dt_s=env.step_dt,joint_velocities=np.zeros(6,np.float32),eef_pose=np.eye(4),object_poses={},
            cameras={key:{'rgb':np.zeros((8,8,3),np.uint8)}for key in('side','wrist')})
    monkeypatch.setattr(source,'read_sample',sample)
    class Video:
        def __init__(self,path,**kwargs):self.video_path=path;self._closed=False
        def write(self,rgb):pass
        def close(self):self._closed=True
        def abort(self):self._closed=True
    monkeypatch.setattr(source,'AsyncVideoWriter',Video)
    def collect(*args,**kwargs):
        gen=original(*args,**kwargs)
        try:
            while True:yield next(gen)
        except StopIteration as result:
            ep,media,initial,status=result.value
            return ep,{},initial,status  # Codec-only boundary: the real arrays are published.
    monkeypatch.setattr(source,'collection_steps',collect)
    env=NS(num_envs=2,device='cpu',step_dt=(1/210)*7,sim=NS(current_time=0.),cfg=NS(workbench_joint_order=JOINTS,
        workbench_inputs={'robot_urdf':tmp_path/'unused.urdf','profile':{'robot_base':{'T_world':np.eye(4)}}},
        workbench_joint_limits_rad=[[-2,2]]*6),
        obs_buf={'policy':{key:torch.zeros(2,width)for key,width in [('ee_state',7),('joint_pos',6),('joint_vel',6)]}})
    class Scene(dict):pass
    env.scene=Scene(robot=NS(joint_names=JOINTS,data=NS(joint_pos_target=torch.ones(2,6))));env.scene.env_origins=torch.zeros(2,3)
    monkeypatch.setattr(mdp,'apply_joint_targets',lambda e,t:setattr(e.sim,'current_time',e.sim.current_time+1/30))
    settings=execution('source');settings.update(engine='isaac',rng_policy='entropy_placement_per_call_v1',model_config={});settings.pop('seed')
    with n.NativeRun(tmp_path/'streams',settings)as run:
        seg=run.segment('streams')
        for i in range(2):seg.write_episode(episode(3),episode_id='e'+str(i))
        seg.commit()
    catalog=n.load_catalog(run.root);before={p:n.file_sha256(p)for p in run.root.rglob('*')if p.is_file()}
    with n.NativeRun(tmp_path/'recorded-vector',settings)as owner:
        result=source.collect_vector(plan,owner,env,NS(model_sha256='b'*64),catalog,{'episodes':2},events=lambda _:None,commands=lambda:())
    assert result.status=='completed'and result.completed_episodes==2
    for ep in n.load_catalog(owner.root).episodes:
        np.testing.assert_array_equal(n.read_array(ep,'metrics/pre_step/metrics/threshold'),[.2]*3)
        np.testing.assert_array_equal(n.read_array(ep,'obs/events/seen').reshape(-1),[0,1,1])
    assert before=={p:n.file_sha256(p)for p in run.root.rglob('*')if p.is_file()}


# Source safety ui

def test_isaac_preflight_saturates_inside_original_limits():
    from robot_learning_workbench.engines.isaac.mdp import validate_targets
    limits=np.tile([-3.,3.],(1,6,1));limits[0,3,1]=1.7453264625997165
    q=np.zeros((1,6));q[0,3]=limits[0,3,1]
    assert validate_targets(q,limits)[0,3]==1.7453263998031616


# Task objects

@pytest.mark.parametrize('blue_is_spawned', [False, True])
def test_isaac_reset_collides_only_with_present_optional_objects(monkeypatch, blue_is_spawned):
    import numpy as np
    import torch
    from robot_learning_workbench.engines.isaac import source, state
    from robot_learning_workbench.tasks.registry import TaskError

    # Red targets the authored pose of optional blue, which only exists if spawned.
    plan = contact_placement_plan((.1, 0.))
    plan.object_order = ('red',)
    red = plan.function_bindings['objects.red.placement']
    red.name = 'placement.surface_fixed_xy'
    red.request_fields = {'xy_m': (0., 0.)}
    ids = ('red', 'blue') if blue_is_spawned else ('red',)
    env = SimpleNamespace(
        scene=SimpleNamespace(env_origins=torch.zeros((1, 3))),
        cfg=SimpleNamespace(workbench_inputs={'active_object_ids': ids, 'compiled_physics': {'objects': {
            name: {'collision': True} for name in plan.scene.scene['objects']
        }}}),
    )
    poses = {'red': (-.12, 0., .022), 'blue': (0., 0., .022)}
    initial = {'rigid_object': {
        name: {'root_pose': np.array([[*poses[name], 1., 0., 0., 0.]]), 'root_velocity': np.zeros((1, 6))}
        for name in ids
    }}
    writes = []
    monkeypatch.setattr(source, 'initial_state', lambda *args: writes[-1] if writes else initial)
    monkeypatch.setattr(state, 'restore_episode', lambda _env, _ids, payload, **_: writes.append(payload))

    if blue_is_spawned:
        with pytest.raises(TaskError, match='center_distance_below_minimum'):
            source.reset_placements(plan, env)
        assert not writes
    else:
        records = source.reset_placements(plan, env)
        assert set(writes[0]['rigid_object']) == {'red'}
        np.testing.assert_allclose(np.asarray(records['red']['observed_world_pose'])[:3, 3], [0., 0., .022])


# Worker protocol

def test_isaac_annotation_worker_coalesces_frame_progress(tmp_path, scene, monkeypatch):
    from robot_learning_workbench.engines.isaac import env_cfg
    monkeypatch.setattr(env_cfg, 'prepare_camera_schema', lambda: None)
    dataset(tmp_path, scene)
    doc = annotation_doc(tmp_path)
    doc.path.write_text(doc.path.read_text().replace('engine: mujoco', 'engine: isaaclab'))
    from robot_learning_workbench.recipe import read_recipe
    doc = read_recipe(doc.path)
    modules = Path(__file__).resolve().parents[1] / 'task_modules.yaml'
    with monkeypatch.context() as patch:
        from types import SimpleNamespace
        patch.setattr(w.subprocess, 'Popen', lambda *a, **kw: SimpleNamespace(pid=os.getpid()))
        patch.setattr(w, '_worker_environment', lambda *a: {})
        handle = w.start(w.StartRequest('isaac-progress', doc.path, doc.sha256, 'annotation',
                                        tmp_path / 'annotation', modules, w._sha(modules.read_bytes())))

    def runner(plan, *, events, commands):
        assert plan.engine == 'isaac'
        from robot_learning_workbench.data.publication import source_progress
        with monkeypatch.context() as patch:
            patch.setattr(w.time, 'monotonic', lambda: 20.)
            for tick in range(8):
                events({'kind': 'status', 'payload': {'episode_id': 'a', 'env_index': 0,
                         'tick': tick, 'progress': {'frames': tick}}})
            source_progress(events, 'resetting', 2)
        return w.StageResult('completed')

    assert w.execute(w.load_worker_request(handle.run_dir), _runner=runner).status == 'completed'
    payloads = [row['payload'] for row in w.read_events(handle.run_dir).items if row['kind'] == 'status']
    assert [row['tick'] for row in payloads if 'tick' in row] == [0]
    assert any(row.get('progress', {}).get('source_phase') == 'resetting' for row in payloads)


def test_isaac_recorded_resume_keeps_previous_episodes_before_vector_dispatch(tmp_path, monkeypatch):
    from robot_learning_workbench.engines.isaac import source, env_cfg
    from robot_learning_workbench.generation import mimic
    from test_native_dataset import recorded_continuation

    plan, cfg = recorded_continuation(tmp_path, 'isaac')
    env = NS(num_envs=2, reset=lambda:None, close=lambda:None)
    monkeypatch.setitem(sys.modules, 'isaaclab.envs', NS(ManagerBasedEnv=lambda **kw:env))
    monkeypatch.setattr(env_cfg, 'build_env_cfg', lambda *a, **kw:None)
    monkeypatch.setattr(env_cfg, 'execution_inputs', lambda *_:{'robot_urdf':tmp_path/'first/run.json'})
    monkeypatch.setattr(mimic, 'bind_kinematics', lambda *a, **kw:None)
    monkeypatch.setattr(source, 'model_identity', lambda *_:'model')
    monkeypatch.setattr(source, 'settings_for', lambda *_:{})
    monkeypatch.setattr(source, 'execution_contract', lambda *_:dict(cfg))
    monkeypatch.setattr(source, 'collect_vector', lambda *args, **kw:args[-1])
    opts = source.run_recorded(plan, events=lambda _:None, commands=lambda:())
    assert opts['episodes'] == 3 and opts['previous_episodes'] == 1
    assert [row.episode_id for row in n.load_catalog(plan.output_path).episodes] == ['source-1']
