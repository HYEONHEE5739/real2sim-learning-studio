"""Mujoco evaluation contracts and regressions."""

import numpy as np
import pytest

from pathlib import Path
from robot_learning_workbench.data import native as n
from types import SimpleNamespace as NS


# Evaluation initial state

def test_expert_round_is_single_mujoco_and_never_resumes(tmp_path):
    import yaml
    from robot_learning_workbench.recipe import read_recipe, RecipeError
    from robot_learning_workbench.tasks.evaluation import evaluation_execution

    path = tmp_path/'expert.yaml'
    spec = dict(schema_version=1, stage='simulation_evaluation', engine='mujoco',
                inputs=dict(scene='s', policy='p'), execution=dict(expert_round=1, seed=42, episodes=1),
                functions={'success':{'function':'fixture.success','params':{}}},
                output={'directory':'out'})
    path.write_text(yaml.safe_dump(spec))
    with pytest.raises(RecipeError, match='작업 문장'):
        read_recipe(path)
    spec['execution']['task_instruction'] = 'pick'
    path.write_text(yaml.safe_dump(spec))
    assert read_recipe(path).spec.execution['expert_round'] == 1
    for block, change in (('execution', {'env_num':2}), ('execution', {'num_envs':2}),
                          ('execution', {'expert_round':0}), ('execution', {'expert_round':True}),
                          ('inputs', {'resume_dataset':'old'}), ('inputs', {'device_profile':'follower'}),
                          (None, {'engine':'isaaclab'})):
        raw = {**spec, block:dict(spec[block], **change)} if block else {**spec, **change}
        path.write_text(yaml.safe_dump(raw))
        with pytest.raises(RecipeError):
            read_recipe(path)
    plan = NS(effective_settings={'execution':spec['execution']},
              function_bindings={}, input_documents={})
    record = {'step':2,'files':{},'training_lineage':{'feedback_evaluations':[{'dataset_id':'prior'}]}}
    correction = evaluation_execution(plan, {'recording':{}}, record)
    assert correction['expert_round'] == 1 and correction['policy_identity'] == n.digest(record)
    assert correction['training_lineage'] == record['training_lineage'] and correction['single_task']=='pick'
    del plan.effective_settings['execution']['expert_round']
    normal = evaluation_execution(plan, {'recording':{}}, record)
    assert 'expert_round' not in normal and normal['evaluation_contract'] != correction['evaluation_contract']
    from robot_learning_workbench.recipe_inputs import resolve_recipe_inputs
    with n.NativeRun(tmp_path/'manual', dict(stage='simulation_evaluation', engine='mujoco', expert_round=1)):
        pass
    spec['inputs'] = {'resume_dataset':'manual', **spec['inputs']}
    path.write_text(yaml.safe_dump(spec, sort_keys=False))
    with pytest.raises(RecipeError, match='전문가 교정') as error:
        resolve_recipe_inputs(read_recipe(path), None, {})
    assert error.value.code == 'RESUME_INCOMPATIBLE'


def _expert_rollout_fixture(root, monkeypatch, *, expert_round=1, policy_identity='a'*64,
                            training_lineage=None, scene_identity=None, cancel=False, intervene=True,
                            saturate=False, same_target=False, first_step_failure=None):
    """Actual worker rollout and Native publication, synthetic model, camera, policy and operator."""
    from contextlib import nullcontext
    from robot_learning_workbench.engines.mujoco import evaluation, source, state, control
    from robot_learning_workbench.preview import preview_session, read_preview_frame
    from robot_learning_workbench.recipe import FunctionBinding
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench import ipc, run
    from robot_learning_workbench.tasks.evaluation import evaluation_execution

    binding = FunctionBinding('success','fixture.success','predicate',None,'post_step',{},())
    opts = dict(expert_round=expert_round, episodes=1, seed=1, timeout_s=.2, task_instruction='pick red cube')
    if first_step_failure:
        opts['episodes'] = 2
    plan = NS(stage='simulation_evaluation', engine='mujoco',
              recipe_sha256='a'*64, function_bindings={'success':binding}, input_documents={},
              tasks=NS(functions={'fixture.success':NS(callable=lambda row,params:False)}),
              effective_settings={'execution':opts})
    record = dict(step=20,files={},training_lineage=training_lineage or dict(
        feedback_evaluations=[], feedback_history_status='recorded', input_checkpoint_sha256=None))
    cfg = n.read_json(ROOT/'docs/evidence/l03-lerobot/input-contracts.json')['mujoco']['execution']
    cfg.update(stage='simulation_evaluation', partition='unpartitioned')
    if scene_identity is not None:
        cfg['scene_identity'] = scene_identity
    cfg['recording'].update(position_target_policy='saturation_inward_v1', joint_targets_role='applied')
    execution = evaluation_execution(plan,cfg,record)
    execution['policy_identity'] = policy_identity
    data = NS(time=0., qvel=np.zeros(6), frame=0)
    b = NS(world_from_robot_base=np.eye(4), limits=np.tile([-1.,1.],(6,1)), v_indices=range(6),decimation=1)
    model = NS(opt=NS(timestep=1/30))
    kin = NS(forward_kinematics=lambda _:np.eye(4))
    actions, queue, pending, previewed, final = [], [], [], [], []
    resets = [[], [], []]
    journal = root.with_name(root.name+'-ipc')
    sent = []
    if first_step_failure:
        journal.mkdir()
        run._status(journal, 'running', 'running', request_id='one')
        worker = dict(seq=0, context={}, seen_commands=set(), command_seq=0, frame_progress={})
        handle = run.RunHandle(journal.name, 'one', journal)

    def sample(model, data, b, phase, tick, **kwargs):
        if first_step_failure == 'after' and phase == 'post_step':
            raise RuntimeError('post-step failed')
        return dict(phase=phase,tick=tick,object_poses={},joint_order=JOINTS,
                    joint_positions=np.full(6,data.frame*.01),eef_pose=np.eye(4))

    def step(model, data, b, target):
        actions.append(target.copy())
        if first_step_failure == 'unknown':
            raise RuntimeError('physics failed')
        data.frame += 1
        data.time = data.frame/30

    def policy_reset():
        queue.clear()
        resets[0].append(data.frame)

    def infer(policy, pre, post, batch, **kwargs):
        t = data.frame
        if first_step_failure == 'reject' and polls == 1:
            raise evaluation.ActionRejected('unsafe policy action', {})
        assert abs(float(batch['observation.state'][0,0]) - t*.01) < 1e-6
        assert abs(float(batch['observation.images.side'][0,0,0,0])*255 - t*20) < 1e-4
        if t in (2, 5) and intervene:
            assert not queue and all(t in called for called in resets)
        queue.append(t)
        return np.full((1,6), .1+t*.01)

    bundle = (NS(reset=policy_reset, config=NS(n_action_steps=2)),
              NS(reset=lambda:resets[1].append(data.frame)), NS(reset=lambda:resets[2].append(data.frame)),
              record, {'joint_order':JOINTS})
    polls = 0
    def commands():
        nonlocal polls
        polls += 1
        assert polls < 60, 'No progress at paused correction boundary'
        rows, pending[:] = pending.copy(), []
        if first_step_failure:
            for row in rows:
                assert ipc.send_command(handle, row).status == 'queued'
                sent.append(row)
            routed = ipc._poll_commands(journal, worker, plan.stage, plan=plan)
            if rows:
                assert ipc.send_command(handle, rows[0]).status == 'accepted'
            return routed
        return rows

    def events(event):
        if first_step_failure and event['kind'] in ('status', 'command_ack'):
            ipc._stage_event(journal, worker, event)
        if event['kind'] != 'status':
            return
        progress = event['payload']['progress']
        t = event['payload']['tick']
        command = dict(command_id='request-'+str(polls), episode_id=event['payload']['episode_id'], env_index=0)
        if progress.get('expert_paused'):
            assert progress['expert_tick'] == t
            assert progress['expert_joint_rad'] == [t*.01]*6
            for view in ('side','wrist'):
                meta, _ = read_preview_frame(root, view)
                assert meta['frame_index'] == t and meta['generation'] == progress['expert_preview'][view]
            previewed.append(t)
            if cancel and t == 1:
                pending.append(dict(command,kind='cancel'))
            elif not intervene or t in (2,5):
                pending.append(dict(command,kind='resume'))
            else:
                requested = [2.0]*6 if saturate and t == 1 else [.3+t*.02]*6
                if same_target:
                    requested = [.1+t*.01]*6
                pending.append(dict(command,kind='step',payload=dict(count=1,tick=t,target_rad=requested)))
                if first_step_failure == 'cancel':
                    pending.append(dict(kind='cancel', command_id='stop'))
        elif progress['expert_paused'] is None:
            final.append((progress['expert_tick'],progress['expert_frames']))
        elif t == 3 and intervene:
            pending.append(dict(command,kind='pause'))

    with n.NativeRun(root,execution) as owner, monkeypatch.context() as patch:
        patch.setattr(evaluation,'episode_renderer',lambda *args:nullcontext(None))
        patch.setattr(evaluation,'camera_rgb',lambda r,d,k:np.full((480,640,3),d.frame*20+60*(k=='wrist'),np.uint8))
        patch.setattr(source,'initial_arrays',lambda *a:dict(articulation={},rigid_object={}))
        patch.setattr(state,'snapshot',lambda *a:{})
        patch.setattr(state,'read_sample',sample)
        patch.setattr(evaluation,'infer',infer)
        patch.setattr(control,'step',step)
        fatal = first_step_failure in ('unknown','after')

        def rollout(segment, claim):
            episode,media,report = evaluation.rollout(plan,model,data,b,kin,bundle,segment,claim,
                                                      events=events,commands=commands)
            if not fatal:
                assert '_exception' not in report, report.get('_exception')
            return episode,media,report

        expectation = pytest.raises(RuntimeError, match='failed') if fatal else nullcontext()
        with preview_session(root,events,interval_s=100), expectation as failure:
            evaluation.run_evaluation_attempts(owner,execution,reset=lambda:None,rollout=rollout,events=events)
        if fatal:
            assert failure.value.effect == 'unknown' and len(actions) == 1
        if first_step_failure:
            def receipts(row):
                return [e['payload'] for e in ipc.read_events(journal).items
                        if e['kind']=='command_ack' and e['payload']['command_id']==row['command_id']]
            first = receipts(sent[0])
            expected = {'unknown':['accepted'], 'after':['accepted','completed']}.get(
                first_step_failure, ['accepted','rejected'])
            assert [r['status'] for r in first] == expected
            assert ipc.send_command(handle, sent[0]).status == expected[-1]
            if first_step_failure in ('cancel','reject'):
                assert first[-1]['reason']
                assert len(actions) == (0 if first_step_failure == 'cancel' else 6)
            if first_step_failure == 'after':
                assert first[-1]['applied_tick'] == 0
            if first_step_failure != 'reject':
                assert previewed == [0] and len(n.history(root)) == 1
                return n.load_catalog(root)
            assert sent[1]['episode_id'] == 'evaluation-2'
            assert [r['status'] for r in receipts(sent[1])] == ['accepted','completed']
            assert ipc.send_command(handle, sent[1]).applied_tick == 0
            assert not ipc._poll_commands(journal, worker, plan.stage, plan=plan)
            assert previewed.pop(0) == 0
            assert final.pop(0) == (0, 0)
        assert previewed == ([0,1] if cancel else list(range(6)) if intervene else [0])
        if not cancel:
            assert final == [(6, 4 if intervene else 0)]
    catalog = n.load_catalog(root)
    if not cancel:
        np.testing.assert_array_equal(n.read_array(catalog.episodes[0],'joint_targets'), actions)
    return catalog


@pytest.mark.parametrize('failure', ['reject','cancel','unknown','after'])
def test_expert_step_receipt_tracks_physical_application(tmp_path, monkeypatch, failure):
    catalog = _expert_rollout_fixture(tmp_path/'audit', monkeypatch, first_step_failure=failure)
    assert [e.episode_id for e in catalog.episodes] == (['evaluation-2'] if failure=='reject' else [])
    report = n.history(catalog.root, require_final=True)[0]['diagnostics']
    assert report['category'] == dict(reject='action_safety_rejection', cancel='cancelled',
                                      unknown='engine_error', after='execution_error')[failure]
    assert report['physics_effect'] == {'unknown':'unknown', 'after':'applied'}.get(failure, 'not_started')


def test_expert_rollout_keeps_same_frame_policy_correction_and_applied_target(tmp_path,monkeypatch):
    ep, = _expert_rollout_fixture(tmp_path/'active',monkeypatch).episodes
    assert ep.metadata['expert_round'] == 1 and ep.metadata['expert_frames'] == 4
    assert n.read_array(ep,'expert/active').reshape(-1).tolist() == [1,1,0,1,1,0]
    assert n.read_array(ep,'expert/frame_index').reshape(-1).tolist() == list(range(6))
    np.testing.assert_allclose(n.read_array(ep,'obs/policy/joint_pos')[:,0], np.arange(6)*.01)
    np.testing.assert_allclose(n.read_array(ep,'expert/policy_target_rad')[:,0], np.arange(6)*.01+.1)
    np.testing.assert_allclose(n.read_array(ep,'joint_targets')[:,0],[.3,.32,.12,.36,.38,.15])
    assert not _expert_rollout_fixture(tmp_path/'cancel',monkeypatch,cancel=True).episodes
    empty, = _expert_rollout_fixture(tmp_path/'empty',monkeypatch,intervene=False).episodes
    assert empty.metadata['expert_frames'] == 0 and not n.read_array(empty,'expert/active').any()
    clipped, = _expert_rollout_fixture(tmp_path/'clipped',monkeypatch,saturate=True).episodes
    np.testing.assert_array_equal(n.read_array(clipped, 'expert/requested_rad')[1], [2.0]*6)
    np.testing.assert_array_equal(n.read_array(clipped, 'commands/requested_joint_rad')[1], [2.0]*6)
    assert n.read_array(clipped,'commands/saturation_mask')[1].all()
    np.testing.assert_array_equal(n.read_array(clipped,'joint_targets')[1], [1.0]*6)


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
