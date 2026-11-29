"""Concrete observation loops for R03. Real arm Goal/Torque writes are prohibited."""
from pathlib import Path
from typing import TYPE_CHECKING
from collections.abc import Callable,Iterable
import time
import numpy as np
from ..data.native import DataError,atomic_json
from .calibration import JOINTS,load_profile,mapper_from_scene
from .devices import CameraReader,close_devices,DeviceError
from .configuration import create_observer,follower_observation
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
    from lerobot.cameras.opencv.configuration_opencv import OpenCVCameraConfig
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
        if mapper.profile['identity']!=profile['identity']:raise ValueError('Selected profile and Scene observation identity differ')
        profile=mapper.profile
    device=create_observer(spec,profile);cameras={}
    if 'camera_config' in plan.input_documents:
        config=_plain(plan.input_documents['camera_config'])['cameras']
        if set(config)!={'side','wrist'}:raise ValueError('Explicit Side/Wrist cameras required')
        paths=[]
        for name,settings in config.items():
            cfg=OpenCVCameraConfig(**settings)
            if (cfg.width,cfg.height)!=(640,480) or cfg.fps!=30:raise ValueError('Original RGB640x480/30FPS required')
            path=Path('/dev/video'+str(cfg.index_or_path)) if isinstance(cfg.index_or_path,int) else Path(cfg.index_or_path)
            paths.append(path.resolve());cameras[name]=CameraReader.from_config(cfg)
        if len(set(paths))!=2:raise ValueError('Side/Wrist cannot be the same camera')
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


def run(plan: 'PreparedRun', *, events: Callable[[dict],None], commands: Callable[[],Iterable[dict]]) -> 'StageResult':
    from ..recipe import verify_prepared_inputs,_plain
    from ..run import StageResult
    opts=plan.effective_settings['execution'];mode=opts.get('mode')
    if mode=='gripper_once' and not opts.get('enable_motion'):
        return gripper_trial(plan,events=events,commands=commands)
    if opts.get('enable_motion') or mode not in ('observe_only','live_capture'):
        raise DataError('ARM_MOTION_NOT_APPROVED','execution','ARM_MOTION_NOT_APPROVED: live workers collect observations only')
    if plan.stage not in('capture','real_evaluation'):raise ValueError('Live Real/Sim uses paired_session; real_sim is offline inspection only')
    if plan.stage=='real_evaluation' and opts.get('episodes',1)!=1:
        raise ValueError('Observation-only Real Eval requires episodes=1')
    verify_prepared_inputs(plan)
    frames=opts.get('max_frames',1)
    if type(frames)is not int or frames<1:raise ValueError('Positive observation max_frames required')
    policy=None
    if plan.stage=='real_evaluation':
        from ..learning.policy import observation_batch,infer,action_queue_depth
        policy,pre,post,record,contract=policy_bundle(plan)
        policy.reset()
    device,cameras=open_inputs(plan);owned={'device':device,**cameras};rows=[];images=[];cancelled=False
    report=dict(mode=mode,hardware_connected=False,physical_verified=False,arm_commands=0,torque_commands=0,command_sent=False,frames=0)
    if policy is not None:
        from ..data.native import digest
        from real2sim_builder.cameras import rectify_rgb
        report['policy']={'identity':digest(record),'step':record.get('step'),'control_contract':contract}
        grids=policy_camera_grids(plan.scene)
        report['policy_camera_projection_sha256']=digest(grids)
    started=time.monotonic()
    limit=opts.get('timeout_s') if plan.stage=='real_evaluation' else None
    try:
        policy_calibration = None
        if policy is not None:
            from .effective_profile import pipeline_policy_adapter, log_pipeline_correction
            policy_calibration, correction = pipeline_policy_adapter(plan, device.precision_mapper)
            report['joint_correction'] = correction
            log_pipeline_correction(events, correction)
        device.connect();report['hardware_connected']=True
        for camera in cameras.values():camera.start()
        stability=Stability();deadline=time.monotonic()+3
        while cameras and any(camera.nearest() is None for camera in cameras.values()):
            if limit is not None and time.monotonic()-started>=limit:raise TimeoutError('Observation timeout waiting for camera')
            if time.monotonic()>deadline:raise ValueError('Camera startup timeout')
            time.sleep(.01)
        for index in range(frames):
            if limit is not None and time.monotonic()-started>=limit:
                raise TimeoutError('Observation timeout before requested frame count')
            begin=time.monotonic()
            for command in commands():
                kind=command['kind']
                if kind=='cancel':
                    cancelled=True;events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':'completed'}})
                else:events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':'rejected','reason':'Observation-only stage accepts cancel; no physical Step/Home/Reset'}})
            if cancelled:break
            native,interval=device.read();t=interval['end']['monotonic_ns']
            q=observed_positions(device.precision_mapper,native,raw=device.last_raw,motor_specs=device.motor_specs)
            stability.add(t,native);rgb={};timing={}
            for name,camera in cameras.items():
                packet=camera.nearest(t)
                if packet is None:raise ValueError(name+': no frame')
                stamp=packet['read_end']['monotonic_ns']
                eligible=abs(stamp-t)<=100_000_000 and time.monotonic_ns()-stamp<=200_000_000
                if not eligible and plan.stage=='real_evaluation':raise ValueError(name+': stale/skewed Camera/Joint observations; no inference')
                rgb[name]=packet['rgb'];timing[name]={'timestamp_ns':stamp,'read_start_ns':packet['read_start']['monotonic_ns'],'sequence':packet['sequence'],'joint_skew_ns':stamp-t,'eligible':eligible}
            rows.append(dict(id='sample_'+str(index),timestamp_ns=t,q_measured=[q[n]for n in JOINTS],native=native,raw=dict(device.last_raw),
                camera_timing=timing,feedback_interval=interval,command_sent=False,command_applied=False,stability=stability.assess()))
            if policy is not None:
                measured = rows[-1]['q_measured']
                observation = policy_calibration.real_to_sim(measured).tolist() if policy_calibration else measured
                rows[-1]['policy_observation_model_rad'] = observation
                pixels={name:rectify_rgb(image,grids[name],cached=True) for name,image in rgb.items()}
                batch=observation_batch(observation,pixels,joint_order=JOINTS,task=opts.get('task_instruction'))
                inference_start=time.perf_counter();action=infer(policy,pre,post,batch,contract=contract)[0]
                rows[-1].update(policy_action_model_rad=action.tolist(),inference_s=time.perf_counter()-inference_start,
                    observation_latency_s=(time.monotonic_ns()-t)/1e9,policy_queue_depth=action_queue_depth(policy))
                if policy_calibration:
                    rows[-1]['real_command_preview_rad'] = policy_calibration.sim_to_real(action).tolist()
            if rgb:
                if mode=='live_capture':images.append(rgb)
                from ..data import video
                if video._preview_sink is not None:
                    for name,image in rgb.items():video._preview_sink(name,image,index,(t-rows[0]['timestamp_ns'])/1e9,0)
            events({'kind':'status','payload':{'progress':{'measured_frames':len(rows),'arm_commands':0}}})
            if limit is not None and time.monotonic()-started>=limit:
                raise TimeoutError('Observation exceeded requested timeout')
            if index+1<frames:time.sleep(max(0,1/30-(time.monotonic()-begin)))
        report.update(frames=len(rows),observations=rows,identity=device.identity,mapping=device.precision_mapper.metadata(),
            camera_metadata={n:c.metadata for n,c in cameras.items()},elapsed_s=time.monotonic()-started,
            measured_hz=len(rows)/(time.monotonic()-started),status='cancelled'if cancelled else 'HARDWARE_READ_VERIFIED')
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
        else:plan.output_path.mkdir()
        atomic_json(plan.output_path/'hardware-report.json',report)
        return StageResult('cancelled'if cancelled else 'completed',(str(plan.output_path),),0,{'frames':len(rows),'arm_commands':0,'command_sent':False})
    except Exception as error:
        report.update(status='FAILED',frames=len(rows),elapsed_s=time.monotonic()-started,observations=rows,error=str(error))
        plan.output_path.mkdir(exist_ok=True)
        atomic_json(plan.output_path/'hardware-report.json',report)
        raise
    finally:
        try:
            if policy is not None:policy.reset()
        finally:close_devices(owned)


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
    try:
        spec=_plain(plan.input_documents['device_profile'])
        if plan.scene is None or not spec.get('command_calibration_id'):raise ValueError('Explicit Scene command Calibration required; no observation binding fallback')
        bind_gripper_command(device,plan.scene,spec['command_calibration_id'])
        if not device._connected:device.connect()
        models=[plan.scene.root/f.path for f in plan.scene.files if f.sha256==device.profile['urdf_sha256'] and f.path.endswith('.urdf')]
        if len(models)!=1:raise ValueError('Exact command mapping URDF required')
        requested=opts.get('gripper_target_rad')
        if plan.stage=='real_evaluation':
            from ..learning.policy import observation_batch,infer,action_queue_depth
            from .effective_profile import pipeline_joint_adapter, log_pipeline_correction
            joint_adapter, correction = pipeline_joint_adapter(plan, precision_mapper=device.precision_mapper)
            report['joint_correction'] = correction
            log_pipeline_correction(events, correction)
            policy,pre,post,record,contract=policy_bundle(plan);policy.reset()
            if set(cameras)!={'side','wrist'}:raise ValueError('Real Policy needs both physical cameras')
            for c in cameras.values():c.start()
            deadline=time.monotonic()+3
            while any(c.nearest() is None for c in cameras.values()):
                if time.monotonic()>deadline:raise ValueError('Camera startup timeout')
                time.sleep(.01)
            native,interval=device.read();q=observed_positions(device.precision_mapper,native,raw=device.last_raw,motor_specs=device.motor_specs)
            packets={n:c.nearest()for n,c in cameras.items()}
            if any(abs(p['read_end']['monotonic_ns']-interval['end']['monotonic_ns'])>100_000_000 for p in packets.values()):raise ValueError('Camera/Joint skew; no Policy command')
            measured = [q[n] for n in JOINTS]
            observation = joint_adapter.real_to_sim(measured).tolist() if joint_adapter else measured
            batch=observation_batch(observation,{n:p['rgb']for n,p in packets.items()},joint_order=JOINTS,task=opts.get('task_instruction'))
            action=infer(policy,pre,post,batch,contract=contract)[0]
            report.update(q_measured=measured, policy_observation_model_rad=observation)
            # B-10 is identity for the gripper. The existing one-shot path
            # bounds and encodes only this coordinate for supervised approval.
            report['policy_action_model_rad']=action.tolist();requested=float(action[5])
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
                        report['motion']=send_gripper_once(device,proposal,approved=True);report['command_sent']=True;approved=True
                ack={'command_id':command['command_id'],'status':'completed'if ok else'rejected'}
                if not ok:ack['reason']='Exact current proposal and explicit supervised/clear/stop-ready approval required'
                events({'kind':'command_ack','payload':ack})
            if not approved and not cancelled:time.sleep(.05)
        report['status']='SINGLE_COMMAND_VERIFIED'if approved else 'CANCELLED'if cancelled else'APPROVAL_TIMEOUT'
        plan.output_path.mkdir();atomic_json(plan.output_path/'gripper-report.json',report)
        return StageResult('completed'if approved else'cancelled',(str(plan.output_path),),0,report)
    except DeviceError as error:
        report.update(status='FAILED',effect=error.effect,command_sent='unknown'if error.effect=='unknown'else report['command_sent'],error=str(error))
        plan.output_path.mkdir(exist_ok=True);atomic_json(plan.output_path/'gripper-report.json',report)
        raise
    finally:
        try:
            if policy is not None:policy.reset()
        finally:close_devices({'device':device,**cameras})
