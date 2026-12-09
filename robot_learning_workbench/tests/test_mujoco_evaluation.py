"""Mujoco evaluation contracts and regressions."""

import numpy as np
import pytest

from pathlib import Path
from robot_learning_workbench.data import native as n
from types import SimpleNamespace as NS


# Evaluation initial state

@pytest.mark.parametrize('engine',['mujoco'])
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


# Mujoco multi env

ROOT=Path(__file__).resolve().parents[2]

def test_random_evaluation_reuses_workspace_contract_and_placement_gate(tmp_path):
    import yaml
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    from robot_learning_workbench.engines.mujoco.evaluation import evaluation_execution
    path=tmp_path/'r.yaml';spec=yaml.safe_load((ROOT/'docs/evidence/p01-rollout/mujoco-verified.yaml').read_text())
    random=yaml.safe_load((ROOT/'docs/evidence/random-placement/release/random.yaml').read_text());spec['objects']=random['objects'];spec['execution']['env_num']=4;spec['output']['directory']=str(tmp_path/'out');path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))
    record={'step':4,'files':{}}
    value=evaluation_execution(plan,{'recording':{}},record)
    assert value['rng_policy']=='evaluation_seed_entropy_placement_v1'
    assert plan.function_bindings['success'].name=='pick_place.v8_evaluation'


# Position saturation

def test_summary_error_cannot_skip_real_video_cleanup(tmp_path,monkeypatch):
    from robot_learning_workbench.engines.mujoco import evaluation
    from robot_learning_workbench.data import recording
    from robot_learning_workbench.data.video import AsyncVideoWriter
    from robot_learning_workbench.data.native import load_catalog
    plan=prepared_evaluation(tmp_path);closed=[];close=AsyncVideoWriter.close
    def summarize(ep):raise KeyError('partial diagnostics fixture')
    def track(writer):
        result=close(writer);closed.append(writer.video_path);return result
    monkeypatch.setattr(recording,'command_summary',summarize);monkeypatch.setattr(AsyncVideoWriter,'close',track)
    result=evaluation.run(plan,events=lambda row:None,commands=lambda:())
    assert result.status=='completed' and len(closed)==2
    ep=load_catalog(plan.output_path).episodes[0]
    assert ep.metadata['saturation']['status']=='unavailable'
    assert ep.metadata['category']=='max_steps'


# Simulation evaluation

def test_evaluation_success_is_placement_independent_of_grasp():
    from robot_learning_workbench.engines.mujoco.evaluation import evaluation_result
    assert evaluation_result(placed=True,grasp=False,steps=1,limit=10)['category']=='task_success'
    assert evaluation_result(placed=False,grasp=True,steps=10,limit=10)['category']=='max_steps'

def test_execution_error_preserves_structured_identity_and_trace(capsys):
    from robot_learning_workbench.engines.mujoco.evaluation import execution_failure
    from robot_learning_workbench.data.native import DataError
    try:raise DataError('CALIBRATION_INVALID','robot','wrong model',effect='not_started')
    except DataError as error:report=execution_failure(error,phase='reset',steps=0)
    assert report['error']['code']=='CALIBRATION_INVALID'
    assert report['error']['issues'][0]['field']=='robot'
    assert report['_exception'].code=='CALIBRATION_INVALID'
    assert report['error']['effect']=='unknown'
    assert 'wrong model' in capsys.readouterr().err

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

def test_observed_reset_error_is_committed_failure_and_owner_closed(tmp_path,monkeypatch):
    from robot_learning_workbench.engines.mujoco import evaluation,source
    from robot_learning_workbench.data.native import history,recover,read_json
    from robot_learning_workbench.tasks.registry import TaskError
    plan=prepared_evaluation(tmp_path)
    def reject(*args):raise TaskError('PLACEMENT_INVALID','objects.cube_red','injected reset failure')
    monkeypatch.setattr(source,'reset_placements',reject)
    with pytest.raises(TaskError):evaluation.run(plan,events=lambda row:None,commands=lambda:())
    rows=history(plan.output_path);assert len(rows)==1 and rows[0]['status']=='failure'
    assert rows[0]['diagnostics']['error']['code']=='PLACEMENT_INVALID'
    assert read_json(plan.output_path/'run.json')['closed']
    assert not recover(plan.output_path)['unresolved_intents']

def test_injected_large_second_action_is_saturated_and_recorded_before_real_engine(tmp_path,monkeypatch):
    """Controlled fault test, not evidence the learned checkpoint emitted this target."""
    from robot_learning_workbench.engines.mujoco import evaluation,control
    from robot_learning_workbench.data.native import load_catalog,read_array
    plan=prepared_evaluation(tmp_path);original=evaluation.infer;calls=[];steps=[];engine_step=control.step
    def unsafe(*args,**kwargs):
        action=original(*args,**kwargs);calls.append(action.copy())
        if len(calls)==2:action[0,0]=100.
        return action
    def apply(*args):steps.append(np.array(args[-1],copy=True));return engine_step(*args)
    monkeypatch.setattr(evaluation,'infer',unsafe);monkeypatch.setattr(control,'step',apply)
    result=evaluation.run(plan,events=lambda row:None,commands=lambda:())
    assert result.status=='completed' and len(steps)==3
    episode=load_catalog(plan.output_path).episodes[0]
    assert episode.num_frames==3 and episode.metadata['category']=='max_steps'
    assert read_array(episode,'commands/requested_joint_rad')[1,0]==100.
    assert read_array(episode,'commands/saturation_mask')[1,0]
    assert read_array(episode,'joint_targets')[1,0]==steps[1][0]<100.
    assert episode.metadata['saturation']['saturated_steps']==1
    np.testing.assert_array_equal(read_array(episode,'commands/applied_joint_rad'),np.stack(steps))
    from robot_learning_workbench.data.curation import inspect_dataset, filter_episodes
    inspected = inspect_dataset(plan.output_path)
    assert inspected['evaluation']['failures'] == 1
    assert inspected['evaluation']['policy_checkpoint'] == plan.resolved_inputs['policy']['path']
    assert inspected['evaluation']['engine'] == 'mujoco'
    assert episode.episode_id in filter_episodes(plan.output_path, recorded_success=False, category='max_steps')

@pytest.mark.parametrize('envs', [1, 2])
def test_native_mujoco_evaluation_writes_benchmark_and_manifest(tmp_path, envs, record_property):
    from robot_learning_workbench.engines.mujoco import evaluation
    from robot_learning_workbench.data.native import load_catalog, read_json

    plan = prepared_evaluation(tmp_path, envs=envs)
    result = evaluation.run(plan, events=lambda _: None, commands=lambda: ())
    assert result.status == 'completed'
    catalog = load_catalog(plan.output_path)
    assert len(catalog.episodes) == 2
    benchmark = read_json(plan.output_path/'inference_benchmark.json')
    assert benchmark['control_cycles'] == sum(episode.num_frames for episode in catalog.episodes)
    assert benchmark['latency_ms']['command_delivery']['samples'] == benchmark['control_cycles']
    assert benchmark['latency_ms']['model_forward']['samples'] == 2
    assert benchmark['latency_ms']['queued_action']['samples'] == 4
    assert benchmark['control_deadline_misses'] <= benchmark['control_cycles']
    manifest = read_json(plan.output_path/'experiment_manifest.json')
    assert manifest['seed'] == plan.effective_settings['execution']['seed']
    assert manifest['scene_revision'] == plan.scene_identity['revision']
    for stage in ('preprocessing', 'model_forward', 'postprocessing', 'command_delivery'):
        record_property(stage + '_p50_ms', benchmark['latency_ms'][stage]['p50'])
    record_property('control_deadline_misses', benchmark['control_deadline_misses'])

def test_mujoco_parallel_evaluation_rejects_an_exhausted_cumulative_target(tmp_path,monkeypatch):
    from robot_learning_workbench.data.native import read_json
    from robot_learning_workbench.engines.mujoco import evaluation

    plan=prepared_evaluation(tmp_path,envs=2)
    prior=[{'attempt':1,'status':'success'},{'attempt':2,'status':'failure'}]
    from robot_learning_workbench.engines import common
    monkeypatch.setattr(common,'history',lambda _:prior)
    monkeypatch.setattr(evaluation,'rollout_parallel',lambda *args,**kwargs:None)
    with pytest.raises(ValueError,match='Cumulative evaluation attempts'):
        evaluation.run(plan,events=lambda _:None,commands=lambda:())
    assert read_json(plan.output_path/'run.json')['closed']

def test_abort_failure_still_attempts_remaining_video_cleanup():
    from robot_learning_workbench.engines.mujoco.evaluation import abort_videos
    closed=[];report={'success':False,'category':'cancelled','steps':2}
    class Video:
        _closed=False
        def __init__(self,name):self.name=name
        def abort(self):
            closed.append(self.name)
            if self.name=='side':raise OSError('injected unlink error')
    abort_videos({'side':Video('side'),'wrist':Video('wrist')},report)
    assert closed==['side','wrist'] and report['category']=='execution_error'
    assert isinstance(report['_exception'],ExceptionGroup)

def test_native_evaluation_identity_includes_training_dataset_and_processors(tmp_path):
    from robot_learning_workbench.engines.mujoco.evaluation import evaluation_execution
    from robot_learning_workbench.data.native import digest
    plan=prepared_evaluation(tmp_path)
    record={'files':{'policy_preprocessor.json':'a','model.safetensors':'b'},'step':4,'control_contract':None,'dataset_identity':{'dataset_id':'train','metadata_sha256':'identity'}}
    result=evaluation_execution(plan,{'recording':{}},record)
    assert result['policy_identity']==digest(record)
    assert result['policy_training_dataset']==record['dataset_identity']
    assert result['policy_files']==record['files'] and result['policy_checkpoint_step']==4
