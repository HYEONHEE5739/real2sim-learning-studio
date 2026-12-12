"""Isaac evaluation contracts and regressions."""

import numpy as np
import pytest

from pathlib import Path
from robot_learning_workbench.data import native as n
from types import SimpleNamespace as NS


# Evaluation initial state

@pytest.mark.parametrize('engine',['isaac'])
@pytest.mark.parametrize('success_phase',['episode_start','pre_step','post_step'])
def test_initial_success_is_not_policy_success_and_never_creates_fake_action_rows(tmp_path,monkeypatch,engine,success_phase):
    import torch
    from robot_learning_workbench.tasks.registry import FunctionSpec
    from robot_learning_workbench.tasks import execution as tasks
    from robot_learning_workbench.recipe import FunctionBinding
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench.data.publication import publish_attempt
    from robot_learning_workbench.learning.benchmark import InferenceBenchmark
    from robot_learning_workbench.engines.mujoco import evaluation as mj_eval,source as mj_source,state as mj_state,control
    from robot_learning_workbench.engines.isaac import evaluation as isaac_eval
    binding=FunctionBinding('success','fixture.success','predicate',None,success_phase,{},())
    spec=NS(callable=lambda row,params:True)
    plan=NS(recipe_sha256='a'*64,function_bindings={'success':binding},tasks=NS(functions={'fixture.success':spec}),
        effective_settings={'execution':{'timeout_s':.1}})
    def sample(phase,tick):
        return dict(phase=phase,tick=tick,object_poses={},joint_positions=np.zeros(6),joint_velocities=np.zeros(6),
            contacts={'left':False,'right':False,'force_w':np.zeros((2,3))},
            joint_order=JOINTS,eef_pose=np.eye(4),cameras={key:{'rgb':np.zeros((8,8,3),np.uint8)}for key in('side','wrist')})
    policy=NS(reset=lambda:None,config=NS(n_action_steps=1));calls=[]
    bundle=(policy,None,None,{}, {'joint_order':JOINTS})
    evaluation=mj_eval if engine=='mujoco'else isaac_eval
    monkeypatch.setattr(evaluation,'infer',lambda *a,**k:(calls.append('infer')or np.zeros((1,6))))
    monkeypatch.setattr(evaluation,'observation_batch',lambda *a,**k:{})
    class Video:
        def __init__(self,path,**kwargs):self.video_path=path;self._closed=False
        def write(self,rgb):pass
        def close(self):self._closed=True
        def abort(self):self._closed=True
    from robot_learning_workbench.data import video
    monkeypatch.setattr(video,'AsyncVideoWriter',Video)
    if engine=='isaac':monkeypatch.setattr(evaluation,'AsyncVideoWriter',Video)
    config=dict(stage='simulation_evaluation',scene_identity={'revision':'fixture'},calibration={},task_code={},seed=7,engine=engine,
        recording={},model_sha256='model',active_objects=[],partition='unpartitioned',rng_policy='fixture',policy_identity='policy',evaluation_contract='fixture',episodes=1)
    benchmark = InferenceBenchmark()
    with n.NativeRun(tmp_path/'attempts',config)as owner:
        segment=owner.segment('first');claim=owner.claim_attempt(segment)
        if engine=='mujoco':
            import mujoco
            class Renderer:
                def __init__(self,*a,**k):pass
                def __enter__(self):return self
                def __exit__(self,*a):pass
            monkeypatch.setattr(mujoco,'Renderer',Renderer)
            monkeypatch.setattr(mj_source,'initial_arrays',lambda *a:{'articulation':{},'rigid_object':{}})
            monkeypatch.setattr(mj_state,'snapshot',lambda *a:{})
            monkeypatch.setattr(mj_state,'read_sample',lambda model,data,b,phase,tick,**k:sample(phase,tick))
            monkeypatch.setattr(evaluation,'camera_rgb',lambda *a:np.zeros((8,8,3),np.uint8))
            monkeypatch.setattr(control,'command_target',lambda q,b:q)
            monkeypatch.setattr(control,'step',lambda *a:None)
            data=NS(time=0.,qvel=np.zeros(6));binding_model=NS(world_from_robot_base=np.eye(4),limits=np.tile([-2.,2.],(6,1)),v_indices=range(6),decimation=10,width=640,height=480)
            model=NS(opt=NS(timestep=1/300))
            ep,media,report=evaluation.rollout(plan,model,data,binding_model,NS(forward_kinematics=lambda q:np.eye(4)),bundle,segment,claim,events=lambda _:None,commands=lambda:(),benchmark=benchmark)
        else:
            from robot_learning_workbench.engines.isaac import mdp
            monkeypatch.setattr(mdp, 'apply_joint_targets', lambda *_: None)
            monkeypatch.setattr(evaluation,'initial_state',lambda *a,**k:{'articulation':{},'rigid_object':{}})
            monkeypatch.setattr(evaluation,'task_sample',lambda env,p,phase,tick,eid,signals,**k:sample(phase,tick))
            env=NS(device='cpu',step_dt=1/30,sim=NS(current_time=0.),scene=NS(env_origins=torch.zeros(1,3)),
                cfg=NS(workbench_inputs={'profile':{'robot_base':{'T_world':np.eye(4)}}},workbench_joint_limits_rad=[[-2,2]]*6),
                obs_buf={'policy':{'joint_pos':torch.zeros(1,6),'joint_vel':torch.zeros(1,6)}})
            ep,media,report=evaluation.rollout(plan,env,NS(forward_kinematics=lambda q:np.eye(4)),bundle,segment,claim,events=lambda _:None,commands=lambda:(),benchmark=benchmark)
        if success_phase!='post_step':
            assert report['success']is False and report['category']=='initial_state_satisfied'
            assert report['initial_state_success']is True and report['policy_executed']is False
            assert report['steps']==0 and report['inference_calls']==0 and not calls and ep is None
        else:
            assert report['success']is True and report['steps']==1 and len(calls)==1 and ep is not None
            assert len(ep.data['actions'])==1
        timing = benchmark.summary()
        assert timing['latency_ms']['command_delivery']['samples'] == int(success_phase == 'post_step')
        summary=publish_attempt(owner,segment,claim,ep,{},report,lambda _:None)
        assert summary['attempts']==1 and summary['successes']==int(success_phase=='post_step')
        assert summary['success_rate']==float(success_phase=='post_step')
        assert summary['completed_episodes']==int(success_phase=='post_step')
        assert summary['initial_state_satisfied']==int(success_phase!='post_step')
    before={p:n.file_sha256(p)for p in owner.root.rglob('*')if p.is_file()}
    with n.resume_to(owner.root,tmp_path/'resumed',{**config,'episodes':2})as resumed:
        new=resumed.claim_attempt(resumed.segment('next'))
        assert new['attempt']==2
        assert len(n.load_catalog(resumed.root).episodes)==int(success_phase=='post_step')
    assert before=={p:n.file_sha256(p)for p in owner.root.rglob('*')if p.is_file()}


# Simulation evaluation

def prepared_evaluation(tmp_path, *, envs=None):
    import json,yaml
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    root=Path(__file__).resolve().parents[2]
    spec=yaml.safe_load((root/'docs/evidence/p01-rollout/mujoco-first.yaml').read_text());spec['output']['directory']=str(tmp_path/'out')
    spec['execution']['timeout_s']=.1
    if envs is not None:
        spec['execution'].update(env_num=envs, episodes=2)
    from checkpoint_fixture import official_checkpoint
    spec['inputs']['policy']=str(official_checkpoint(Path(spec['inputs']['policy'])))
    p=tmp_path/'evaluation.yaml';p.write_text(yaml.safe_dump(spec,sort_keys=False))
    return prepare_recipe(read_recipe(p),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))

def test_isaac_close_error_still_closes_native_owner(tmp_path,monkeypatch):
    """Lifecycle unit only: no fake engine success or rollout acceptance."""
    import sys,types
    from robot_learning_workbench.engines.isaac import evaluation,env_cfg
    from robot_learning_workbench.data import native
    from robot_learning_workbench.generation import mimic
    from robot_learning_workbench import recipe
    plan=prepared_evaluation(tmp_path);plan=__import__('dataclasses').replace(plan,engine='isaac')
    monkeypatch.setattr(evaluation,'settings_for',lambda plan:{'active_object_ids':list(plan.object_order)})
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *args:{'robot_urdf':Path(__file__)})
    monkeypatch.setattr(env_cfg,'build_env_cfg',lambda *args,runtime_directory,**kwargs:runtime_directory)
    monkeypatch.setattr(evaluation,'policy_inputs',lambda *args:(None,None,None,{},None))
    monkeypatch.setattr(evaluation,'evaluation_execution',lambda *args:{'episodes':1})
    monkeypatch.setattr(evaluation,'execution_contract',lambda *args:{})
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda plan:None)
    monkeypatch.setattr(mimic,'bind_kinematics',lambda *args,**kwargs:None)
    closed=[]
    class Owner:
        def __init__(self, path, *_):
            self.root = path
            self.root.mkdir()
        def close(self):closed.append('owner')
    class Env:
        def __init__(self,*,cfg):
            self.layer=cfg/'static.usda'
            self.layer.parent.mkdir()
            self.layer.write_text('#usda 1.0')
        def reset(self):raise RuntimeError('injected setup failure')
        def close(self):
            assert self.layer.is_file()
            closed.append('env');raise RuntimeError('injected close failure')
    from robot_learning_workbench.engines import common
    monkeypatch.setattr(evaluation,'NativeRun',Owner)
    monkeypatch.setattr(native,'history',lambda root:[])
    monkeypatch.setattr(common,'history',native.history)
    monkeypatch.setitem(sys.modules,'isaaclab.envs',types.SimpleNamespace(ManagerBasedEnv=Env))
    with pytest.raises(RuntimeError,match='close failure'):evaluation.run(plan,events=lambda row:None,commands=lambda:())
    assert closed==['env','owner']
    assert not list(tmp_path.glob('isaac-evaluation-*'))

def test_isaac_vector_uses_the_urdf_bound_to_the_running_environment(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.data.native import NativeRun
    from robot_learning_workbench.engines.isaac import evaluation,env_cfg
    from robot_learning_workbench.generation import mimic
    from robot_learning_workbench.learning import policy

    bound=tmp_path/'normalized.urdf'
    env=SimpleNamespace(num_envs=2,cfg=SimpleNamespace(workbench_inputs={'robot_urdf':bound}))
    plan=SimpleNamespace(scene=None,input_documents={'engine_config':{'robot_urdf':'raw'}})
    used=[]
    def bind(path,**_):
        used.append(path)
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *_:{'robot_urdf':tmp_path/'raw.urdf'})
    monkeypatch.setattr(mimic,'bind_kinematics',bind)
    monkeypatch.setattr(policy,'fork_policy_bundle',lambda bundle:bundle)
    monkeypatch.setattr(evaluation,'initial_state',lambda *_:{})
    with NativeRun(tmp_path/'vector',{'stage':'simulation_evaluation','seed':3}) as owner:
        evaluation.rollout_vector(plan,owner,env,SimpleNamespace(model_sha256='model'),(),
                                  {'episodes':0},events=lambda _:None,commands=lambda:())
    assert used==[bound,bound]


def test_eval_heatmap_uses_scene_relative_initial_pose_without_second_origin_subtraction(tmp_path):
    from robot_learning_workbench.data.placement_coverage import read_eval_starts
    from robot_learning_workbench.data.recording import add_initial
    from scene_contract.package import SceneIdentity
    from dataclasses import asdict
    from test_native_dataset import episode

    identity = SceneIdentity('project', 'revision', 'a' * 64)
    world_from_paper = [[0., -1., 0., .2], [1., 0., 0., .3], [0., 0., 1., 0.], [0., 0., 0., 1.]]
    scene = NS(identity=identity, scene={'objects': {'cube': {}}, 'frames': {
        'world': {'parent': None, 'state': 'reference', 'T_parent_from_frame': np.eye(4).tolist()},
        'paper': {'parent': 'world', 'state': 'reference', 'T_parent_from_frame': world_from_paper}}})
    execution = {'stage': 'simulation_evaluation', 'engine': 'isaac', 'seed': 42, 'scene_identity': asdict(identity)}
    with n.NativeRun(tmp_path / 'eval', execution) as run:
        segment = run.segment('evaluation-1')
        claim = run.claim_attempt(segment)
        record = episode()
        add_initial(record, {'rigid_object': {'cube': {'root_pose': [[.18, .31, .01, 1., 0., 0., 0.]]}}})
        segment.write_episode(record, episode_id='one', metadata={
            'initial_frame': 'scene_world', 'engine_env_origin': [5., 10., 0.],
            'success': False, 'failure_reason': 'drop_failure'})
        segment.record_attempt(claim, status='failure', episode_id='one')
        segment.commit()
    starts = read_eval_starts(run.root, scene, object_id='cube', frame='paper')
    np.testing.assert_allclose(starts['rows'][0]['xy_m'], [.01, .02])
    assert starts['rows'][0]['outcome'] == 'drop_failure'
