"""Offline Isaac workflow input boundaries; actual app is a separate evidence run."""
import json
from pathlib import Path
import numpy as np
import pytest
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


def test_native_camera_steps_store_equal_observation_keys_in_both_engines(tmp_path):
    from robot_learning_workbench.data import native
    from robot_learning_workbench.engines.isaac import source as isaac
    from robot_learning_workbench.engines.mujoco import source as mujoco

    policy_keys=[]
    for name,source,dtype in [('mujoco',mujoco,np.float64),('isaac',isaac,np.float32)]:
        with native.NativeRun(tmp_path/name,{'stage':'source','engine':name}) as owner:
            segment=owner.segment('two-steps')
            episode=native.native_api()[0]()
            q=np.arange(6,dtype=dtype)
            for tick in range(2):
                source.record_frame(episode,dict(joint_positions=q,joint_velocities=q+tick+.5,
                    eef_pose=np.eye(4),object_poses={}),np.eye(4),q,time_s=tick/30,base=np.eye(4))
            segment.write_episode(episode,episode_id='demo');segment.commit()
        saved=native.load_catalog(owner.root).episodes[0]
        handler=native.open_native(saved)
        try:policy=handler.load_episode(saved.key,'cpu').data['obs']['policy']
        finally:handler.close()
        policy_keys.append(set(policy))
        velocities=policy['joint_vel'].numpy()
        assert velocities.dtype==dtype
        np.testing.assert_array_equal(velocities,np.stack([q+.5,q+1.5]))
    assert policy_keys[0]==policy_keys[1]=={'ee_state','joint_pos','joint_vel'}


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


@pytest.mark.parametrize(
    'acceptance,marks,manual_events,expected',
    [
        ('pick_place.annotation', [1], {}, {'grasp': 1, 'place': 3}),
        ('custom.accept', [], {'contact': 2}, {'contact': 2}),
        ('custom.accept', [], {'contact': 3}, None),
    ],
)
def test_shared_annotation_retains_manual_boundary_schema(acceptance, marks, manual_events, expected):
    from types import SimpleNamespace as NS

    import torch

    from robot_learning_workbench.engines.common import finish_annotation
    from test_native_dataset import episode

    native = episode(4)
    native.success = False
    native.data['obs']['events'] = {'place': torch.zeros((4, 1), dtype=torch.uint8)}
    native.data['obs']['datagen_info'] = {'subtask_term_signals': {}}
    plan = NS(effective_settings={'execution': {'mode': 'manual'}},
              function_bindings={'acceptance': NS(name=acceptance)})
    report = {}
    accepted = finish_annotation(plan, native, frames=4,
                                 controls={'marks': marks, 'event_marks': manual_events},
                                 passed=True, report=report)
    assert accepted == native.success == (expected is not None)
    assert report['physical_replay_passed'] is True
    assert report['status'] == ('success' if accepted else 'failure')
    if expected is None:
        assert 'annotation' not in report
    else:
        assert report['annotation'] == {**expected, 'method': 'manual', 'acceptance_function': acceptance}
        for name in expected.keys() - {'place'}:
            event = native.data['obs']['events'][name]
            assert event.dtype == torch.uint8
            assert torch.equal(event, native.data['obs']['datagen_info']['subtask_term_signals'][name])
