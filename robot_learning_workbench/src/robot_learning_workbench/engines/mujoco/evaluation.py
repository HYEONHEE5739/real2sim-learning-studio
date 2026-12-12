"""ACT simulation evaluation: Placement termination, no gripper/grasp success gate."""


from ...attempt_progress import attach_progress, attempt_result_summary
from ..common import require_evaluation_budget, run_evaluation_attempts
from pathlib import Path
import time,resource
import numpy as np
from .rendering import camera_rgb, episode_renderer, RendererSlot, render_workers
from ...learning.policy import load_policy,infer,observation_batch,preflight_action,ActionRejected
from ...data.native import NativeRun,load_catalog,history,resume_to,digest,atomic_json,native_api,DataError
from robot_learning_workbench.data.recording import ExpertControlDigest, add_initial, record_frame
from robot_learning_workbench.commands import control_commands, reject_unapplied_step, step_completed
from robot_learning_workbench.data.publication import publish_event


from ...data.publication import publish_attempt
from ...tasks.evaluation import evaluation_result, evaluation_execution, trackers_for, post_evaluation, report_limit
from ...learning.policy import policy_inputs, reset_inference
from ...learning.benchmark import InferenceBenchmark
from ...learning.experiment import write_experiment_manifest
from ...run import execution_failure
from ...run import abort_videos


def _await_expert(controls, payload, before, rgb, events, commands):
    """Freeze the pre-step sample until one matching correction or policy handoff."""
    from ...data import video
    tick, env = payload['tick'], payload['env_index']
    generations = {}
    if video._preview_sink is not None:
        for view, image in rgb.items():
            generation = video._preview_sink(view, image, tick, tick/30, env, force=True)
            if generation is not None:
                generations[view] = generation
    progress = dict(payload['progress'], expert_paused=True, expert_preview=generations,
                    expert_joint_rad=np.asarray(before['joint_positions']).tolist())
    events(dict(kind='status', payload=dict(payload, progress=progress)))
    while True:
        control_commands(commands(), controls, events, tick=tick, episode_id=payload['episode_id'], env_index=env)
        if controls['cancelled'] or controls['skipped'] or controls['steps'] or not controls['paused']:
            return
        time.sleep(.01)


def rollout(plan,model,data,b,kin,policy_bundle,segment,claim,*,events,commands,env_index=0,benchmark=None,renderer_slot=None):
    """Each recorded pre-step row has one real, accepted physics command."""
    import torch
    from .state import read_sample,snapshot
    from .source import initial_arrays
    from .control import command_target,step
    from ...data.video import AsyncVideoWriter
    from ...tasks.execution import placement_signal,recorded_signals,update_signals,success_at,metrics
    policy,pre,post,record,contract=policy_bundle
    expert_round = plan.effective_settings['execution'].get('expert_round')
    if not expert_round:
        policy.reset()
    timing = None
    benchmark = benchmark if benchmark is not None else InferenceBenchmark()
    eid='evaluation-'+str(claim['attempt']);ep=native_api()[0]();ep.seed=claim['seed'];add_initial(ep,initial_arrays(model,data,b))
    initial=snapshot(model,data,b)
    signals={};trackers=trackers_for(plan,eid,control_dt_s=float(model.opt.timestep)*b.decimation,env_index=env_index);state={};videos={};previous=None;latencies=[];tick=0;placed=False;grasp=False
    report=dict(env_index=env_index,success=False,category='max_steps',steps=0,first_grasp_post_tick=None,first_placement_post_tick=None,initial_snapshot=initial,policy_reset=True,physics_effect='not_started',recipe_sha256=plan.recipe_sha256)
    controls=dict(paused=False,steps=0,cancelled=False,marks=[],skipped=False)
    if expert_round:
        controls.update(paused=True, expert_round=expert_round)
        evidence = ExpertControlDigest(eid, expert_round)
        report.update(expert_round=expert_round, expert_frames=0, expert_limits_rad=np.asarray(b.limits).tolist())
    def sample(phase,t):
        from ...tasks.execution import contact_object,add_placement_points
        row=read_sample(model,data,b,phase,t,episode_id=eid,env_index=env_index,object_id=contact_object(plan));row['signals']=dict(signals)
        return add_placement_points(plan,row)
    initial_row=sample('pre_step',0);initial_positions={n:p[:3,3].copy()for n,p in initial_row['object_poses'].items()};phase='camera';applying=False
    initial_row={**initial_row,'phase':'episode_start'};update_signals(plan,initial_row,trackers,signals);placed=success_at(plan,initial_row);report.setdefault('declared_metrics',{}).update(metrics(plan,initial_row))
    if placed:report.update(success=True,category='task_success')
    try:
        with episode_renderer(model,b,renderer_slot) as renderer:
            for name in ('side','wrist'):videos[name]=AsyncVideoWriter(segment.folder/(name+'.mp4'),env_index=env_index)
            while tick<report_limit(plan)and not placed:
                progress = dict(applied_steps=tick)
                if expert_round:
                    progress.update(expert_round=expert_round, expert_frames=report['expert_frames'],
                                    expert_paused=False, expert_tick=tick, expert_episode_id=eid,
                                    expert_joint_rad=[], expert_limits_rad=report['expert_limits_rad'], expert_preview={})
                payload = dict(episode_id=eid, env_index=env_index, tick=tick, progress=progress)
                if not (expert_round and controls['paused']):
                    events(dict(kind='status',payload=payload))
                    control_commands(commands(),controls,events,tick=tick,episode_id=eid,env_index=env_index)
                if controls['cancelled'] or controls['skipped']:
                    report.update(category='cancelled',steps=tick);return None,{},report
                if not expert_round and controls['paused'] and not controls['steps']:time.sleep(.01);continue
                timing = None if expert_round and controls['paused'] else benchmark.frame()
                phase='observation';before=sample('pre_step',tick);update_signals(plan,before,trackers,signals);placed=success_at(plan,before)
                if placed:report.update(success=True,category='task_success');break
                rgb={}
                phase='camera'
                for name in ('side','wrist'):rgb[name]=camera_rgb(renderer,data,name).copy()
                if expert_round and controls['paused']:
                    _await_expert(controls, payload, before, rgb, events, commands)
                    if controls['cancelled'] or controls['skipped']:
                        report.update(category='cancelled',steps=tick)
                        return None,{},report
                    # Never reuse a chunk predicted before a manual state change.
                    reset_inference(policy,pre,post)
                    if not controls['paused']:
                        events(dict(kind='status',payload=payload))
                    timing = benchmark.frame()
                correction = controls.pop('expert_target', None)
                phase='policy'
                with timing.measure('preprocessing'):
                    batch=observation_batch(before['joint_positions'],rgb,joint_order=before['joint_order'],task=plan.effective_settings['execution'].get('task_instruction'))
                started=time.perf_counter()
                try:
                    original=infer(policy,pre,post,batch,contract=contract,timing=timing)[0]
                    with timing.measure('postprocessing'):
                        requested = original if correction is None else np.asarray(correction, dtype=np.float64)
                        target=preflight_action(requested,limits=b.limits,applied_dtype=np.float64)
                        target=command_target(target,b)
                except ActionRejected as error:
                    error.diagnostics['applied_dtype']='float64';report.update(category='action_safety_rejection',rejection={'tick':tick,**error.diagnostics});break
                report.setdefault('declared_metrics',{}).update(metrics(plan,before))
                latencies.append(time.perf_counter()-started);goal=kin.forward_kinematics(target[:5]);phase='recording'
                record_frame(ep,before,goal,target,time_s=tick/30,base=b.world_from_robot_base,signals={**recorded_signals(signals),'grasp':grasp,'place':placement_signal(plan,before)},previous_pose=previous,command_requested=requested,command_limits=b.limits)
                ep.add('obs/physics_timestamp',torch.tensor(float(data.time),dtype=torch.float64))
                for name,writer in videos.items():writer.write(rgb[name])
                phase='physics';applying=True
                with timing.measure('command_delivery'):
                    step(model,data,b,target)
                timing.finish()
                applying=False
                report['physics_effect']='applied'
                if expert_round:
                    # A post-step observation failure cannot undo a confirmed correction.
                    step_completed(controls, events, tick)
                    evidence.update(tick, correction is not None, requested, target)
                    ep.add('expert/active',torch.tensor(int(correction is not None),dtype=torch.uint8))
                    ep.add('expert/frame_index',torch.tensor(tick,dtype=torch.int64))
                    ep.add('expert/policy_target_rad',torch.tensor(original,dtype=torch.float64))
                    ep.add('expert/requested_rad',torch.tensor(requested,dtype=torch.float64))
                    report['expert_frames'] += int(correction is not None)
                phase='task';after=sample('post_step',tick);placed,grasp=post_evaluation(plan,after,trackers,signals,state,initial_positions,report,command=target)
                ep.add('states/joint_pos',torch.from_numpy(after['joint_positions'].copy()))
                ep.add('states/joint_vel',torch.from_numpy(data.qvel[list(b.v_indices)].copy()))
                ep.add('states/finger_contact',torch.tensor([after.get('contacts',{}).get('left',False),after.get('contacts',{}).get('right',False)],dtype=torch.bool))
                ep.add('states/grasp_latched',torch.tensor([grasp],dtype=torch.uint8));ep.add('states/placement',torch.tensor([placement_signal(plan,after)],dtype=torch.uint8));ep.add('states/task_success',torch.tensor([placed],dtype=torch.uint8))
                ep.add('states/physics_timestamp',torch.tensor(float(data.time),dtype=torch.float64))
                ep.add('policy/action_queue_remaining',torch.tensor(len(policy._action_queue) if hasattr(policy,'_action_queue') else len(policy._queues['action']) if hasattr(policy,'_queues') and 'action' in policy._queues else -1,dtype=torch.int64))
                previous=goal
                if not expert_round:
                    step_completed(controls,events,tick)
                tick+=1
                if placed:report.update(success=True,category='task_success');break
        if expert_round:
            events(dict(kind='status', payload=dict(episode_id=eid, env_index=env_index, tick=tick,
                progress=dict(applied_steps=tick, expert_round=expert_round, expert_frames=report['expert_frames'],
                              expert_tick=tick, expert_paused=None, expert_episode_id=eid,
                              expert_preview={}, expert_joint_rad=[]))))
        final=sample('episode_end',max(0,tick-1));update_signals(plan,final,trackers,signals);report.setdefault('declared_metrics',{}).update(metrics(plan,final))
        if not placed:placed=success_at(plan,final)
        if placed or tick>=report_limit(plan):report.update(evaluation_result(placed=placed,grasp=grasp,steps=tick,limit=report_limit(plan)))
        if plan.function_bindings['success'].name not in('pick_place.v8_evaluation','pick_place.placement'):report.pop('placement',None)
        report.update(steps=tick,inference_mean_s=float(np.mean(latencies)) if latencies else None,inference_calls=len(latencies),policy_chunk_steps=getattr(policy.config,'n_action_steps',None),peak_rss_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024)
        if not tick:return None,{},report
        ep.pre_export()
        if placed and plan.function_bindings['success'].name in('pick_place.v8_evaluation','pick_place.placement'):ep.data['obs']['events']['place'][-1]=1
        for writer in videos.values():writer.close()
        return ep,{name:writer.video_path for name,writer in videos.items()},report
    except Exception as error:
        if applying:
            report['physics_effect'] = 'unknown'
        report.update(execution_failure(error,phase=phase,steps=tick,applying=applying))
        return None,{},report
    finally:
        if expert_round:
            report['expert_controls'] = evidence.record()
        if timing is not None:
            timing.finish()
        from robot_learning_workbench.data.recording import command_summary
        try:report['saturation']=command_summary(ep)
        except Exception as error:report['saturation']={'status':'unavailable','reason':str(error)}
        abort_videos(videos,report)
        if expert_round and not applying:
            reject_unapplied_step(controls, events, f"교정 적용 전 회차 종료 · {report['category']}")


def run(plan,*,events,commands):
    import mujoco
    from ...recipe import verify_prepared_inputs
    from ...generation.mimic import bind_kinematics
    from .source import resolved_model_config,execution_contract,reset_placements
    from .model import build_model
    from ...robot.calibration import JOINTS,execution_urdf
    from .state import restore_episode
    verify_prepared_inputs(plan);cfg=resolved_model_config(plan)
    if not set(plan.object_order)<=set(cfg.active_object_ids):raise ValueError('Evaluation creation order differs from explicit engine configuration')
    model,b=build_model(plan.scene,cfg);data=mujoco.MjData(model);bundle=policy_inputs(plan,b.urdf_sha256)
    kin=bind_kinematics(execution_urdf(plan.scene),model_sha256=b.urdf_sha256,joint_order=JOINTS)
    execution=evaluation_execution(plan,execution_contract(plan,b,cfg),bundle[3]);previous=plan.resolved_inputs.get('resume_dataset')
    owner=resume_to(previous['path'],plan.output_path,execution) if previous else NativeRun(plan.output_path,execution)
    from ...tasks.evaluation import evaluation_provenance
    owner.evaluation_provenance = evaluation_provenance(plan)
    attach_progress(owner, events, plan.effective_settings['execution'].get('num_envs', 1), total_episodes=execution['episodes'])
    benchmark = InferenceBenchmark()
    render_slot=RendererSlot(model,b)
    try:
        write_experiment_manifest(plan, policy_record=bundle[3])
        require_evaluation_budget(owner, execution)
        if plan.effective_settings['execution'].get('num_envs',1)>1:return rollout_parallel(plan,owner,model,b,kin,bundle,execution,events=events,commands=commands,benchmark=benchmark)
        def reset():
            restore_episode(model,data,b,None)
            reset_placements(plan,model,data,b)

        return run_evaluation_attempts(
            owner, execution, reset=reset, events=events,
            rollout=lambda segment, claim: rollout(
                plan,model,data,b,kin,bundle,segment,claim,events=events,commands=commands,
                benchmark=benchmark,renderer_slot=render_slot),
        )
    finally:
        try:
            render_slot.close()
        finally:
            try:atomic_json(owner.root/'inference_benchmark.json', benchmark.summary())
            finally:owner.close()


def rollout_parallel(plan,owner,model,b,kin,bundle,execution,*,events,commands,benchmark=None):
    """Independent policy queues and MjData, one immutable Native publisher."""
    import mujoco
    from concurrent.futures import wait,FIRST_COMPLETED
    from robot_learning_workbench.commands import command_channels
    from robot_learning_workbench.engines.mujoco.source import reset_placements
    from .state import restore_episode
    from ...generation.mimic import bind_kinematics
    from ...robot.calibration import execution_urdf,JOINTS
    from ...run import StageResult
    from ...learning.policy import fork_policy_bundle
    n=plan.effective_settings['execution']['num_envs'];states=[mujoco.MjData(model) for _ in range(n)]
    bundles=[fork_policy_bundle(bundle) for _ in range(n)];kinematics=[bind_kinematics(execution_urdf(plan.scene),model_sha256=b.urdf_sha256,joint_order=JOINTS) for _ in range(n)]
    polls,send=command_channels(commands,events,n);number=max((a['attempt'] for a in history(owner.root)),default=0);available=list(range(n));pending={};cancelled=False;fatal=None;summary={}
    def evaluate(i,segment,claim,*,renderer_slot):
        started=time.perf_counter()
        try:restore_episode(model,states[i],b,None);placements=reset_placements(plan, model, states[i], b)
        except Exception as error:ep,media,report=None,{},execution_failure(error,phase='reset',steps=0);placements=None
        else:ep,media,report=rollout(plan,model,states[i],b,kinematics[i],bundles[i],segment,claim,events=send,commands=polls[i],env_index=i,benchmark=benchmark,renderer_slot=renderer_slot)
        duration=time.perf_counter()-started;report.update(env_index=i,placements=placements,elapsed_s=duration,actual_fps=report['steps']/duration)
        return ep,media,report
    with render_workers(model,b,n,'mujoco-evaluation') as submit:
        try:
            while pending or (available and number<execution['episodes'] and not cancelled and fatal is None):
                while available and number<execution['episodes'] and not cancelled and fatal is None:
                    i=available.pop(0);number+=1;segment=owner.segment('evaluation-'+str(number));claim=owner.claim_attempt(segment)
                    pending[submit(i,evaluate,i,segment,claim)]=(i,segment,claim)
                if not pending:break
                done,_=wait(pending,return_when=FIRST_COMPLETED)
                for future in done:
                    i,segment,claim=pending.pop(future);ep,media,report=future.result();error=report.pop('_exception',None)
                    summary=publish_attempt(owner,segment,claim,ep,media,report,send);available.append(i);cancelled|=report['category']=='cancelled'
                    if error is not None:fatal=fatal or error;send.stop()
        finally:send.stop()
    if fatal is not None:raise fatal
    return StageResult('cancelled' if cancelled else 'completed',(str(owner.root),),len(load_catalog(owner.root).episodes),attempt_result_summary(owner, {**summary,'env_num':n}))


