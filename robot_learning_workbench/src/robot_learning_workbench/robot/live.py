"""Real capture, read-only inference and supervised policy execution."""
from pathlib import Path
from typing import TYPE_CHECKING
from collections.abc import Callable,Iterable
from concurrent.futures import Future
from functools import partial
from queue import Empty, Queue
from threading import Thread
import time
import numpy as np
from ..data.native import DataError,atomic_json
from ..learning.experiment import write_experiment_manifest
from .calibration import JOINTS,load_profile,mapper_from_scene
from .devices import CameraReader,stereo_camera_configs,close_devices,DeviceError
from .configuration import create_observer, execution_command_bounds, follower_observation, same_precision_device
from .capture import observed_positions,Stability
if TYPE_CHECKING:
    from ..recipe import PreparedRun
    from ..run import StageResult
    from .devices import Follower


def policy_bundle(plan: 'PreparedRun') -> tuple:
    """Reuse official Policy loading with the selected execution model contract."""
    from ..learning.policy import policy_inputs
    if plan.scene is None:raise ValueError('Explicit Scene and Policy control binding required before live inference')
    urdf=plan.scene.scene['robot'].get('model_sha256')
    if not urdf:
        from ..data.native import file_sha256
        from .calibration import execution_urdf

        urdf = file_sha256(execution_urdf(plan.scene))
    return policy_inputs(plan,urdf)


def open_inputs(plan: 'PreparedRun') -> tuple['Follower',dict[str,CameraReader]]:
    """Construct explicit pinned devices; SDK constructors do not connect."""
    from ..recipe import _plain
    spec=_plain(plan.input_documents['device_profile'])
    selected=plan.resolved_inputs['calibration_profile']
    path=Path(selected['path'])
    profile=load_profile(path,expected_sha256=selected['files'][path.name],role=spec['role'])
    if plan.scene is not None:
        if binding:=plan.resolved_inputs.get('device_observation_calibration'):
            _,mapper=follower_observation(plan.scene,profile,binding['value'])
            policy_camera_grids(plan.scene)
            if 'camera_config' not in plan.input_documents:
                raise ValueError('Real Evaluation requires explicit Side/Wrist cameras')
        else:
            if not spec.get('calibration_id'):raise ValueError('Explicit observation Calibration ID required')
            mapper=mapper_from_scene(plan.scene,spec['calibration_id'],role=spec['role'],phase='device_observation')
        if not same_precision_device(mapper.profile['identity'], profile['identity']):
            raise ValueError('Selected profile and Scene observation identity differ')
        profile = {**mapper.profile, 'identity': {**mapper.profile['identity'], 'port': profile['identity']['port']}}
    device=create_observer(spec,profile);cameras={}
    if 'camera_config' in plan.input_documents:
        configs=stereo_camera_configs(
            _plain(plan.input_documents['camera_config'])['cameras'],
            names_error='Explicit Side/Wrist cameras required', resolution_error='Original RGB640x480/30FPS required',
            distinct_error='Side/Wrist cannot be the same camera',
        )
        cameras={name:CameraReader.from_config(config) for name,config in configs.items()}
    return device,cameras


def policy_camera_grids(package):
    """Use the same manifest-bound pinhole grid as the simulated Policy inputs."""
    from real2sim_builder.cameras import package_rectification, rectification_parameters

    saved=package_rectification(package)
    grids={}
    for name in ('side','wrist'):
        camera=package.scene['cameras'][name]
        if any(camera['distortion']) or tuple(camera['resolution'])!=(640,480):
            raise ValueError(name+': Real Evaluation requires a 640×480 rectified execution camera')
        grids[name]=saved.get(name) or rectification_parameters(camera['K'],camera['distortion'],camera['resolution'])
    return grids


_CONTROL_PERIOD_S = 1 / 30
_CAMERA_JOINT_SKEW_NS = 100_000_000
_LIVE_FRAME_AGE_NS = 200_000_000
_POLICY_APPROVAL_TIMEOUT_S = 15
_POLICY_APPROVAL_FIELDS = ('workspace_clear', 'emergency_stop_ready')


class _InferenceWorker:
    """Run policy calls on one daemon. Only the control loop may send goals."""

    def __init__(self):
        self.jobs = Queue(maxsize=1)
        self.thread = Thread(target=self._run, name='real-policy-inference', daemon=True)
        self.thread.start()

    def submit(self, fn, *args, **kwargs):
        result = Future()
        self.jobs.put_nowait((partial(fn, *args, **kwargs), result))
        return result

    def _run(self):
        while (job := self.jobs.get()) is not None:
            call, result = job
            try:
                result.set_result(call())
            except BaseException as error:
                result.set_exception(error)

    def close(self):
        # The caller owns submissions. Discard a job still waiting to be taken.
        try:
            _, pending = self.jobs.get_nowait()
        except Empty:
            pass
        else:
            pending.cancel()
        self.jobs.put_nowait(None)
        self.thread.join(timeout=1.)
        return not self.thread.is_alive()


class _PolicyCancelled(Exception):
    pass


def _await_policy_approval(events, commands):
    """Accept the operator's confirmation for this run before opening devices."""
    deadline = time.monotonic() + _POLICY_APPROVAL_TIMEOUT_S
    events({'kind': 'log', 'payload': {'level': 'info', 'message': 'Waiting for Real Eval operator approval'}})
    while time.monotonic() < deadline:
        approval = None
        pending = list(commands())
        cancelled = any(command['kind'] == 'cancel' for command in pending)
        for command in pending:
            kind = command['kind']
            payload = {'command_id': command['command_id']}
            if kind == 'cancel':
                payload['status'] = 'completed'
            elif not cancelled and approval is None and kind == 'policy_approve' and all(
                    command.get('payload', {}).get(key) is True for key in _POLICY_APPROVAL_FIELDS):
                approval = dict.fromkeys(_POLICY_APPROVAL_FIELDS, True)
                approval.update(command_id=command['command_id'], approved_monotonic_ns=time.monotonic_ns())
                payload['status'] = 'completed'
            else:
                reason = 'Cancel takes priority' if cancelled else 'One explicit workspace and emergency-stop confirmation required'
                payload.update(status='rejected', reason=reason)
            events({'kind': 'command_ack', 'payload': payload})
        if cancelled or approval is not None:
            return None if cancelled else approval
        time.sleep(.003)
    raise DataError('ARM_MOTION_NOT_APPROVED', 'execution', 'Real Eval requires operator approval for this run')


def require_policy_camera_time(name, stamp, joint_stamp, *, now=None):
    """Validate the camera/joint pair in its clock domain, plus freshness for live input."""
    if type(stamp) is not int or type(joint_stamp) is not int or abs(stamp - joint_stamp) > _CAMERA_JOINT_SKEW_NS:
        raise TimeoutError(f'{name}: invalid or skewed Camera/Joint observations; no inference')
    if now is not None and not 0 <= now - stamp <= _LIVE_FRAME_AGE_NS:
        raise TimeoutError(f'{name}: stale Camera frame; no inference')


def run(plan: 'PreparedRun', *, events: Callable[[dict],None], commands: Callable[[],Iterable[dict]]) -> 'StageResult':
    from ..recipe import verify_prepared_inputs,_plain
    from ..run import StageResult
    opts=plan.effective_settings['execution'];mode=opts.get('mode')
    execute = mode == 'execute' and opts.get('enable_motion') is True and plan.stage == 'real_evaluation'
    if mode=='gripper_once' and not opts.get('enable_motion'):
        return gripper_trial(plan,events=events,commands=commands)
    if not execute and (opts.get('enable_motion') or mode not in ('observe_only','live_capture')):
        raise DataError('ARM_MOTION_NOT_APPROVED','execution','ARM_MOTION_NOT_APPROVED: live workers collect observations only')
    if plan.stage not in('capture','real_evaluation'):raise ValueError('Live Real/Sim uses paired_session; real_sim is offline inspection only')
    if plan.stage=='real_evaluation' and opts.get('episodes',1)!=1:
        raise ValueError('Live Real Eval requires episodes=1')
    verify_prepared_inputs(plan)
    frames=opts.get('max_frames',1)
    if type(frames)is not int or frames<1:raise ValueError('Positive observation max_frames required')
    approval = _await_policy_approval(events, commands) if execute else None
    if execute and approval is None:
        return StageResult('cancelled', (), 0, {'frames': 0, 'arm_commands': 0, 'command_sent': False})
    policy=None
    if plan.stage=='real_evaluation':
        from ..learning.benchmark import InferenceBenchmark
        from ..learning.policy import observation_batch,infer,action_queue_depth
        policy,pre,post,record,contract=policy_bundle(plan)
        policy.reset()
        benchmark = InferenceBenchmark()
    device,cameras=open_inputs(plan);owned={'device':device,**cameras};rows=[];images=[];cancelled=False
    report=dict(mode=mode,hardware_connected=False,physical_verified=False,arm_commands=0,torque_commands=0,command_sent=False,frames=0)
    if approval is not None:
        report['operator_approval'] = approval
    from ..data.real_evaluation import RealEvaluationRecording, save_real_evaluation
    recording = None
    started=time.monotonic()
    limit=opts.get('timeout_s') if plan.stage=='real_evaluation' else None
    actuation = None
    inference_worker = None
    last_goal_dispatch = None
    timing_span = None
    stopped = False
    phase = 'device'

    def stop_actuation():
        if actuation is None:
            return None
        result = actuation.stop()
        report['torque_commands'] = device.torque_commands
        if result is not None:
            report['motion_stop'] = result
            if result['state'] == 'unknown':
                report['command_effect'] = 'unknown'
        return result

    def poll_stop():
        nonlocal stopped
        for command in commands():
            kind = command['kind']
            if kind == 'cancel':
                stopped = True
                result = stop_actuation()
                if result and result['state'] == 'unknown':
                    reason = 'Follower stop not confirmed: ' + '; '.join(result['errors'])
                    events({'kind':'command_ack','payload':{'command_id':command['command_id'],
                            'status':'rejected','reason':reason}})
                    raise DeviceError('policy_stop', reason, effect='unknown')
                events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':'completed'}})
            else:
                events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':'rejected',
                'reason':'Only cancel is accepted during live operation'}})
        return stopped

    def check_deadline():
        if poll_stop():
            raise _PolicyCancelled
        if limit is not None and time.monotonic()-started >= limit:
            raise TimeoutError('Real Evaluation session deadline exceeded')

    def wait_until(deadline):
        while (remaining := deadline - time.monotonic()) > 0:
            check_deadline()
            time.sleep(min(.003, remaining))

    def save_evaluation():
        if timing_span is not None:
            timing_span.finish()
        report['inference_benchmark'] = benchmark.summary()
        return save_real_evaluation(recording, report, 'hardware-report.json', policy_record=record,
                                     manifest_writer=write_experiment_manifest)

    try:
        policy_calibration = None
        if policy is not None:
            from ..data.native import digest
            from real2sim_builder.cameras import rectify_rgb
            from .effective_profile import pipeline_policy_adapter, log_pipeline_correction
            recording = RealEvaluationRecording(plan)
            report['policy']={'identity':digest(record),'step':record.get('step'),'control_contract':contract}
            grids=policy_camera_grids(plan.scene)
            report['policy_camera_projection_sha256']=digest(grids)
            policy_calibration, correction = pipeline_policy_adapter(plan, device.precision_mapper)
            report['joint_correction'] = correction
            log_pipeline_correction(events, correction)
        if execute:
            if policy_calibration is None:
                raise ValueError('Six-axis policy execution requires the active joint calibration')
            from .calibration import execution_urdf, joint_specs
            from .configuration import follower_command
            from .supervised import PolicyActuation
            command_id, mapper = follower_command(plan.scene, device.precision_mapper,
                plan.resolved_inputs['device_command_calibration']['value'])
            bounds = execution_command_bounds(mapper, {name: joint['limits']
                for name, joint in joint_specs(execution_urdf(plan.scene)).items()})
            delta = opts.get('max_joint_delta_rad', .05)
            speed = opts.get('max_joint_speed_rad_s', .5)
            inference_limit = opts.get('inference_timeout_s', .1)
            step_limit = min(delta, speed * _CONTROL_PERIOD_S)
            actuation = PolicyActuation(device, bounds, step_limit)
            inference_worker = _InferenceWorker()
            if set(cameras) != {'side', 'wrist'}:
                raise ValueError('Policy execution requires both live cameras')
            report['motion_limits'] = {'command_calibration_id': command_id, 'joint_rad': bounds,
                'max_joint_delta_rad': delta, 'max_joint_speed_rad_s': speed,
                'effective_delta_rad': step_limit, 'inference_timeout_s': inference_limit,
                'initial_ramp_s': actuation.ramp_s, 'max_tracking_error_rad': actuation.max_tracking_error_rad,
                'stop_behavior': 'hold_present_release_session_torque_on_disconnect'}
            check_deadline()
        device.connect();report['hardware_connected']=True
        for camera in cameras.values():camera.start()
        stability=Stability();deadline=time.monotonic()+3
        while cameras and any(camera.nearest() is None for camera in cameras.values()):
            if execute:
                check_deadline()
            if limit is not None and time.monotonic()-started>=limit:raise TimeoutError('Observation timeout waiting for camera')
            if time.monotonic()>deadline:raise TimeoutError('Camera startup timeout')
            time.sleep(.01)
        for index in range(frames):
            if limit is not None and time.monotonic()-started>=limit:
                raise TimeoutError('Observation timeout before requested frame count')
            begin=time.monotonic()
            if policy is not None:
                timing_span = benchmark.frame()
            cancelled = poll_stop()
            if cancelled:break
            phase = 'device'
            native,interval=device.read();t=interval['end']['monotonic_ns']
            q=observed_positions(device.precision_mapper,native,raw=device.last_raw,motor_specs=device.motor_specs)
            if execute and not np.isfinite([q[name] for name in JOINTS]).all():
                raise ValueError('Nonfinite Follower joint observation')
            stability.add(t,native);rgb={};timing={}
            phase = 'camera'
            for name,camera in cameras.items():
                packet=camera.nearest(t)
                if packet is None:raise TimeoutError(name+': no frame')
                stamp=packet['read_end']['monotonic_ns']
                now = time.monotonic_ns()
                eligible=abs(stamp-t)<=_CAMERA_JOINT_SKEW_NS and 0<=now-stamp<=_LIVE_FRAME_AGE_NS
                if policy is not None:
                    require_policy_camera_time(name, stamp, t, now=now)
                if execute and (packet['rgb'].shape != (480,640,3) or packet['rgb'].dtype != np.uint8):
                    raise ValueError(name+': invalid live RGB frame')
                rgb[name]=packet['rgb'];timing[name]={'timestamp_ns':stamp,'read_start_ns':packet['read_start']['monotonic_ns'],'sequence':packet['sequence'],'joint_skew_ns':stamp-t,'eligible':eligible}
            rows.append(dict(id='sample_'+str(index),timestamp_ns=t,q_measured=[q[n]for n in JOINTS],native=native,raw=dict(device.last_raw),
                camera_timing=timing,feedback_interval=interval,command_sent=False,command_applied=False,stability=stability.assess()))
            if policy is not None:
                phase = 'policy'
                measured = rows[-1]['q_measured']
                inference_start=time.monotonic()
                with timing_span.measure('preprocessing'):
                    observation = policy_calibration.real_to_sim(measured).tolist() if policy_calibration else measured
                    rows[-1]['policy_observation_model_rad'] = observation
                    pixels={name:rectify_rgb(image,grids[name],cached=True) for name,image in rgb.items()}
                    batch=observation_batch(observation,pixels,joint_order=JOINTS,task=opts.get('task_instruction'))
                if execute:
                    inference_deadline = inference_start + inference_limit
                    check_deadline()
                    if time.monotonic() >= inference_deadline:
                        raise TimeoutError('Policy preprocessing deadline exceeded')
                    pending = inference_worker.submit(infer, policy, pre, post, batch, contract=contract, timing=timing_span)
                    while not pending.done():
                        check_deadline()
                        if time.monotonic() >= inference_deadline:
                            raise TimeoutError('Policy inference deadline exceeded')
                        time.sleep(.003)
                    check_deadline()
                    if time.monotonic() >= inference_deadline:
                        raise TimeoutError('Policy inference deadline exceeded')
                    action = np.asarray(pending.result()[0])
                    if action.shape != (6,) or action.dtype.kind not in 'fiu' or not np.isfinite(action).all():
                        raise ValueError('Nonfinite or invalid six-axis Policy action')
                else:
                    action=infer(policy,pre,post,batch,contract=contract,timing=timing_span)[0]
                rows[-1].update(policy_action_model_rad=action.tolist(),inference_s=time.monotonic()-inference_start,
                    observation_latency_s=(time.monotonic_ns()-t)/1e9,policy_queue_depth=action_queue_depth(policy))
                if policy_calibration:
                    with timing_span.measure('postprocessing'):
                        rows[-1]['real_command_preview_rad'] = policy_calibration.sim_to_real(action).tolist()
                if execute:
                    target = np.asarray(rows[-1]['real_command_preview_rad'], dtype=float)
                    if target.shape != (6,) or not np.isfinite(target).all():
                        raise ValueError('Nonfinite or invalid inverse-calibrated Follower target')
                    check_deadline()
                    phase = 'command'
                    if last_goal_dispatch is not None:
                        wait_until(last_goal_dispatch + _CONTROL_PERIOD_S)
                    check_deadline()
                    latest, command_feedback = device.read()
                    decoded = observed_positions(device.precision_mapper, latest, raw=device.last_raw,
                                                 motor_specs=device.motor_specs)
                    command_q = np.array([decoded[name] for name in JOINTS])
                    if not np.isfinite(command_q).all():
                        raise ValueError('Nonfinite Follower command feedback')
                    command_end = command_feedback['end']['monotonic_ns']
                    dispatch_started = None

                    def guard():
                        nonlocal dispatch_started
                        check_deadline()
                        now = time.monotonic_ns()
                        if not 0 <= now-command_end <= 100_000_000 or not 0 <= now-t <= 200_000_000 or any(
                                not 0 <= now-row['timestamp_ns'] <= _LIVE_FRAME_AGE_NS for row in timing.values()):
                            raise TimeoutError('Camera or Follower feedback expired before Policy goal')
                        dispatch_started = time.monotonic()

                    with timing_span.measure('command_delivery'):
                        goal = actuation.send(target, command_q, guard)
                    last_goal_dispatch = dispatch_started
                    benchmark.command_dispatched()
                    rows[-1].update(command_feedback_model_rad=command_q.tolist(), command_feedback_interval=command_feedback,
                                    encoded_follower_target_rad=goal.tolist(), command_sent=True,
                                    command_applied='unverified')
                    report.update(arm_commands=report['arm_commands']+1, command_sent=True)
                    try:
                        check_deadline()
                    except (_PolicyCancelled, TimeoutError, DeviceError):
                        timing_span.finish()
                        recording.add(rows[-1], rgb)
                        raise
                timing_span.finish()
            if recording is not None:
                recording.add(rows[-1], rgb)
            if rgb:
                if mode=='live_capture':images.append(rgb)
                from ..data import video
                if video._preview_sink is not None:
                    for name,image in rgb.items():video._preview_sink(name,image,index,(t-rows[0]['timestamp_ns'])/1e9,0)
            events({'kind':'status','payload':{'tick':index,
                'progress':{'measured_frames':len(rows),'arm_commands':report['arm_commands']}}})
            if limit is not None and time.monotonic()-started>=limit:
                raise TimeoutError('Observation exceeded requested timeout')
            if index+1<frames:
                if execute:
                    if rows[-1]['policy_queue_depth'] and last_goal_dispatch is not None:
                        begin = max(begin, last_goal_dispatch)
                    wait_until(begin + _CONTROL_PERIOD_S)
                else:
                    time.sleep(max(0,_CONTROL_PERIOD_S-(time.monotonic()-begin)))
        stop_result = stop_actuation()
        if stop_result and stop_result['state'] == 'unknown':
            raise DeviceError('policy_stop', '; '.join(stop_result['errors']), effect='unknown')
        report.update(frames=len(rows),observations=rows,identity=device.identity,mapping=device.precision_mapper.metadata(),
            camera_metadata={n:c.metadata for n,c in cameras.items()},elapsed_s=time.monotonic()-started,
            measured_hz=len(rows)/(time.monotonic()-started),
            status='cancelled' if cancelled else ('EXECUTION_COMPLETED' if execute else 'HARDWARE_READ_VERIFIED'))
        if mode=='live_capture' and not cancelled:
            from .capture import save_session,prepare_snapshot
            if set(cameras)!={'side','wrist'}:raise ValueError('Live Capture requires both cameras')
            if 'robot_model'not in plan.resolved_inputs:raise ValueError('Explicit portable robot_model required')
            model=Path(plan.resolved_inputs['robot_model']['path'])
            from ..data.native import file_sha256
            if file_sha256(model)!=device.profile['urdf_sha256']:raise ValueError('Capture model differs from Precision mapping')
            last=rows[-1]
            state={'joint_names':list(JOINTS),'sim_joint_mapping':device.precision_mapper.metadata(),
                'precision_observation_only':True,'sent_target':None,'physical_follower_measured_joint_state':last['native'],
                'precision_raw_feedback':{'follower':last['raw']},'hardware':{'follower':{'motor_specs':device.motor_specs}},
                'measured_samples':[{'timestamp_ns':r['timestamp_ns'],'native':r['native'],'raw':r['raw']}for r in rows],
                'real_stability':last['stability'],'timestamps':{'follower':last['feedback_interval'],'real_cameras':{
                    'real_'+n:{'read_start':{'monotonic_ns':p['read_start_ns']},'read_end':{'monotonic_ns':p['timestamp_ns']},'sequence':p['sequence']}for n,p in last['camera_timing'].items()}}}
            try:
                _,_,warnings=prepare_snapshot(state,{'real_'+n:rgb for n,rgb in images[-1].items()},{'cameras':{n:{'resolution':[640,480]}for n in cameras}})
                report['snapshot_quality']={'eligible':not warnings,'warnings':warnings,'physical_calibration_verified':False}
            except ValueError as error:report['snapshot_quality']={'eligible':False,'reason':str(error),'physical_calibration_verified':False}
            metadata={'hardware_identity':device.identity,'hardware_synchronized':False,'command_source':'observation_only_no_training_action',
                      'camera_metadata':report['camera_metadata']}
            if plan.scene is not None:
                from ..data.native import digest
                metadata.update(scene_identity=_plain(plan.scene_identity),calibration_sha256=digest(_plain(plan.scene.calibration)))
            save_session(plan.output_path,model=model,mapping=device.precision_mapper.metadata(),samples=rows,images=images,metadata=metadata,scene=plan.scene)
        elif recording is None:plan.output_path.mkdir()
        if recording is not None:
            saved = save_evaluation()
        else:
            atomic_json(plan.output_path/'hardware-report.json',report)
            saved = 0
        return StageResult('cancelled'if cancelled else 'completed',(str(plan.output_path),),saved,
                           {key: report[key] for key in ('frames','arm_commands','command_sent')})
    except _PolicyCancelled:
        stop_actuation()
        report.update(status='cancelled', frames=len(rows), observations=rows)
        saved = save_evaluation() if recording is not None else 0
        if recording is None:
            plan.output_path.mkdir(exist_ok=True)
            atomic_json(plan.output_path/'hardware-report.json',report)
        return StageResult('cancelled',(str(plan.output_path),),saved,
                           {key: report[key] for key in ('frames','arm_commands','command_sent')})
    except Exception as error:
        stop_actuation()
        if getattr(error, 'effect', None) == 'unknown':
            report['command_effect'] = 'unknown'
        report.update(status='FAILED',frames=len(rows),elapsed_s=time.monotonic()-started,observations=rows,error=str(error),
                      failure_reason='timeout' if isinstance(error, TimeoutError) else phase + '_error')
        if recording is not None:
            save_evaluation()
        else:
            plan.output_path.mkdir(exist_ok=True)
            atomic_json(plan.output_path/'hardware-report.json',report)
        raise
    finally:
        try:
            if actuation is not None and not actuation.stopped:
                stop_actuation()
            close_devices(owned)
        finally:
            try:
                if recording is not None and not recording.finalized:
                    recording.close()
            finally:
                # Retire devices and recording before waiting for abandoned inference.
                # The worker never owns the motor channel and only its caller uses results.
                inference_finished = inference_worker is None or inference_worker.close()
                if inference_finished and policy is not None:
                    policy.reset()


def gripper_trial(plan: 'PreparedRun', *, events: Callable[[dict],None], commands: Callable[[],Iterable[dict]]) -> 'StageResult':
    """R03 one-shot preflight, supervised approval, exactly one motor6 goal."""
    from ..recipe import verify_prepared_inputs,_plain
    from ..run import StageResult
    from .configuration import bind_gripper_command
    from .devices import gripper_proposal,send_gripper_once
    from .calibration import joint_specs,fingerprint
    verify_prepared_inputs(plan);opts=plan.effective_settings['execution']
    if plan.stage not in ('teleoperation','real_evaluation'):raise DataError('ARM_MOTION_NOT_APPROVED','stage','Gripper-only Teleoperation/Policy stage required')
    if (plan.stage=='teleoperation' and 'gripper_target_rad'not in opts) or 'max_gripper_delta_raw'not in opts:raise ValueError('Explicit direction/target and small displacement budget required; no default motion')
    device,cameras=open_inputs(plan);report={'command_sent':False,'arm_commands':0,'torque_commands':0,'status':'BLOCKED'}
    policy=None
    record=None
    from ..data.real_evaluation import RealEvaluationRecording, save_real_evaluation
    recording = RealEvaluationRecording(plan) if plan.stage == 'real_evaluation' else None
    try:
        spec=_plain(plan.input_documents['device_profile'])
        if plan.scene is None or not spec.get('command_calibration_id'):raise ValueError('Explicit Scene command Calibration required; no observation binding fallback')
        bind_gripper_command(device,plan.scene,spec['command_calibration_id'])
        if not device._connected:device.connect()
        models=[plan.scene.root/f.path for f in plan.scene.files if f.sha256==device.profile['urdf_sha256'] and f.path.endswith('.urdf')]
        if len(models)!=1:raise ValueError('Exact command mapping URDF required')
        requested=opts.get('gripper_target_rad')
        if plan.stage=='real_evaluation':
            from real2sim_builder.cameras import rectify_rgb
            from ..data.native import digest
            from ..learning.benchmark import InferenceBenchmark
            from ..learning.policy import observation_batch,infer
            from .effective_profile import pipeline_joint_adapter, log_pipeline_correction
            joint_adapter, correction = pipeline_joint_adapter(plan, precision_mapper=device.precision_mapper)
            report['joint_correction'] = correction
            log_pipeline_correction(events, correction)
            policy,pre,post,record,contract=policy_bundle(plan);policy.reset()
            if set(cameras)!={'side','wrist'}:raise ValueError('Real Policy needs both physical cameras')
            grids = policy_camera_grids(plan.scene)
            report['policy_camera_projection_sha256'] = digest(grids)
            for c in cameras.values():c.start()
            deadline=time.monotonic()+3
            while any(c.nearest() is None for c in cameras.values()):
                if time.monotonic()>deadline:raise ValueError('Camera startup timeout')
                time.sleep(.01)
            native,interval=device.read();q=observed_positions(device.precision_mapper,native,raw=device.last_raw,motor_specs=device.motor_specs)
            stamp = interval['end']['monotonic_ns']
            packets = {name: camera.nearest(stamp) for name, camera in cameras.items()}
            now = time.monotonic_ns()
            for name, packet in packets.items():
                if packet is None:
                    raise TimeoutError(f'{name}: no frame; no inference')
                require_policy_camera_time(name, packet['read_end']['monotonic_ns'], stamp, now=now)
            measured = [q[n] for n in JOINTS]
            benchmark = InferenceBenchmark()
            timing = benchmark.frame()
            with timing.measure('preprocessing'):
                observation = joint_adapter.real_to_sim(measured).tolist() if joint_adapter else measured
                pixels = {name: rectify_rgb(packet['rgb'], grids[name], cached=True) for name, packet in packets.items()}
                batch=observation_batch(observation,pixels,joint_order=JOINTS,task=opts.get('task_instruction'))
            action=infer(policy,pre,post,batch,contract=contract,timing=timing)[0]
            timing.finish()
            report['inference_benchmark'] = benchmark.summary()
            report.update(mode='gripper_once', q_measured=measured, policy_observation_model_rad=observation,
                          policy={'step': record.get('step'), 'control_contract': contract},
                          identity=device.identity, mapping=device.precision_mapper.metadata(),
                          camera_metadata={name: getattr(camera, 'metadata', None) for name, camera in cameras.items()})
            # Device joint calibration leaves the gripper unchanged. The one-shot path
            # bounds and encodes only this coordinate for supervised approval.
            report['policy_action_model_rad']=action.tolist();requested=float(action[5])
            observation_row = dict(timestamp_ns=interval['end']['monotonic_ns'], q_measured=measured,
                                   policy_observation_model_rad=observation,
                                   policy_action_model_rad=action.tolist(), command_sent=False,
                                   camera_timing={name: {'timestamp_ns': packet['read_end']['monotonic_ns']}
                                                  for name, packet in packets.items()})
            recording.add(observation_row, {name: packet['rgb'] for name, packet in packets.items()})
        proposal=gripper_proposal(device,requested,model_bounds={n:s['limits']for n,s in joint_specs(models[0]).items()},max_delta_raw=opts['max_gripper_delta_raw'])
        report['proposal']=proposal
        events({'kind':'status','payload':{'progress':{'gripper_proposal':proposal},'episode_id':'gripper-once'}})
        deadline=time.monotonic()+30;approved=False;cancelled=False
        while time.monotonic()<deadline and not approved and not cancelled:
            pending=list(commands())
            if any(command['kind']=='cancel'for command in pending):
                cancelled=True;device.stop()
                for command in pending:
                    ack={'command_id':command['command_id'],'status':'completed'if command['kind']=='cancel'else'rejected'}
                    if command['kind']!='cancel':ack['reason']='Cancel takes priority over approval in the same command batch'
                    events({'kind':'command_ack','payload':ack})
                break
            for command in pending:
                payload=command.get('payload',{});kind=command['kind']
                if approved:
                    events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':'rejected','reason':'One-shot approval already consumed; no second send'}})
                    continue
                if kind=='cancel':cancelled=True;ok=True
                else:
                    ok=kind=='gripper_approve' and payload.get('proposal_sha256')==fingerprint(proposal) and payload.get('target_raw')==proposal['target_raw'] and all(payload.get(k)is True for k in ('supervised','clear','stop_ready'))
                    if ok:
                        if recording is not None:
                            delivery = benchmark.frame()
                            with delivery.measure('command_delivery'):
                                motion = send_gripper_once(device,proposal,approved=True)
                            delivery.finish(active_cycle=False)
                            report['inference_benchmark'] = benchmark.summary()
                        else:
                            motion = send_gripper_once(device,proposal,approved=True)
                        report['motion']=motion;report['command_sent']=True;approved=True
                        if recording is not None:observation_row['command_sent'] = True
                ack={'command_id':command['command_id'],'status':'completed'if ok else'rejected'}
                if not ok:ack['reason']='Exact current proposal and explicit supervised/clear/stop-ready approval required'
                events({'kind':'command_ack','payload':ack})
            if not approved and not cancelled:time.sleep(.05)
        report['status']='SINGLE_COMMAND_VERIFIED'if approved else 'CANCELLED'if cancelled else'APPROVAL_TIMEOUT'
        if recording is not None:
            saved = save_real_evaluation(recording, report, 'gripper-report.json', policy_record=record,
                                     manifest_writer=write_experiment_manifest)
        else:
            plan.output_path.mkdir();atomic_json(plan.output_path/'gripper-report.json',report)
            saved = 0
        return StageResult('completed'if approved else'cancelled',(str(plan.output_path),),saved,report)
    except (DeviceError, TimeoutError, ValueError) as error:
        effect = getattr(error, 'effect', 'not_applied')
        report.update(status='FAILED',effect=effect,command_sent='unknown'if effect=='unknown'else report['command_sent'],error=str(error))
        if recording is not None:
            save_real_evaluation(recording, report, 'gripper-report.json', policy_record=record,
                                     manifest_writer=write_experiment_manifest)
        else:
            plan.output_path.mkdir(exist_ok=True);atomic_json(plan.output_path/'gripper-report.json',report)
        raise
    finally:
        if recording is not None:recording.close()
        try:
            if policy is not None:policy.reset()
        finally:close_devices({'device':device,**cameras})
