"""Inspect preserved device/Capture/Policy inputs through R03; never open devices.

Live collection, measured Calibration and real rollout are separate hardware gates.
Reports contain diagnostics/references, not another Capture or Dataset format.
"""
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING
import numpy as np
from ..data.native import DataError,atomic_json
from ..learning.experiment import write_experiment_manifest
from .calibration import JOINTS,load_profile,review_joint,mapper_from_scene,joint_specs
if TYPE_CHECKING:
    from lerobot.robots.so101_follower.config_so101_follower import SO101FollowerConfig
    from .devices import Follower
    from ..recipe import PreparedRun


def capture_reader() -> ModuleType:
    """Builder owns this reader; independent Workbench stages do not need it."""
    from importlib import import_module
    try:return import_module('real2sim_builder.capture')
    except ImportError as error:
        raise DataError('STAGE_DEPENDENCY_MISSING','offline','Install the offline extra in the backend environment; Builder Capture unavailable: '+str(error)) from error


def sdk_configuration(spec):
    """Validate official constructor config, without constructing a serial SDK bus."""
    role=spec.get('role')
    if role=='leader':
        from lerobot.teleoperators.so101_leader.config_so101_leader import SO101LeaderConfig
        cls=SO101LeaderConfig
    elif role=='follower':
        from lerobot.robots.so101_follower.config_so101_follower import SO101FollowerConfig
        cls=SO101FollowerConfig
    else:raise ValueError('Explicit leader/follower role required')
    cfg=cls(**dict(spec['sdk']))
    if not cfg.use_degrees:raise ValueError('Precision mapping requires degree-native SDK config')
    if role=='follower' and (cfg.cameras or cfg.max_relative_target is not None or not cfg.disable_torque_on_disconnect):raise ValueError('Explicit camera ownership, no SDK target limiter, release-on-disconnect required')
    return cfg


def capture_binding(manifest,scene,calibration_id):
    """Return explicit unbound reasons; historical model changes need evidence."""
    reasons=[]
    if manifest.get('joint_names')!=list(JOINTS) or manifest.get('joint_units')!=['rad']*6:reasons.append('Capture requires declared six-joint model-radian coordinates')
    if scene is None or not calibration_id:return reasons+['Explicit Scene/device_observation calibration binding missing']
    from ..recipe import _plain
    from ..data.native import digest
    if manifest.get('scene_identity')!=_plain(scene.identity) or manifest.get('calibration_sha256')!=digest(_plain(scene.calibration)):
        reasons.append('Capture camera/Scene Calibration identity is not explicitly bound')
    mapper=mapper_from_scene(scene,calibration_id,role='follower',phase='device_observation')
    captured, selected = manifest.get('joint_mapping', {}), mapper.metadata()
    matches = captured.get('sha256') == selected['sha256']
    if not matches and captured.get('schema') == selected.get('schema') and 'profile' in captured:
        from .registration import mapping_coordinates_equal

        # New portable Scene exports omit the local port. Validate both full
        # mappings before disregarding that connection detail alone.
        matches = mapping_coordinates_equal(captured, selected)
    if manifest.get('source_robot_sha256')!=mapper.profile['urdf_sha256'] or not matches:
        reasons.append('Historical Capture model/mapping differs; approved rebinding/equivalence evidence required')
    return reasons


def _encoding_follower(profile: dict, config: 'SO101FollowerConfig', calibration_path: Path) -> 'Follower':
    """Tables for official SDK normalization; no serial constructor or IO handles."""
    import hashlib,json
    from types import SimpleNamespace
    from lerobot.motors import Motor,MotorCalibration,MotorNormMode
    from lerobot.motors.motors_bus import MotorsBus
    from lerobot.motors.feetech.feetech import FeetechMotorsBus
    from .devices import Follower
    raw=calibration_path.read_bytes()
    identity={**profile['identity'], 'port':str(Path(config.port).resolve())}
    profile={**profile, 'identity':identity}
    if hashlib.sha256(raw).hexdigest()!=identity['calibration_sha256']:raise ValueError('Motor calibration file identity changed')
    motors={n:Motor(i+1,'sts3215',MotorNormMode.RANGE_0_100 if n=='gripper' else MotorNormMode.DEGREES) for i,n in enumerate(JOINTS)}
    data=json.loads(raw)
    if set(data)!=set(JOINTS):raise ValueError('Six SDK motor calibration records required')
    for n,c in data.items():
        if set(c)!={'id','drive_mode','homing_offset','range_min','range_max'} or any(type(v)is not int for v in c.values()):raise ValueError('Invalid integer SDK calibration')
        if c['id']!=motors[n].id or c['drive_mode'] not in (0,1) or not 0<=c['range_min']<c['range_max']<4096:raise ValueError('Invalid SDK motor ID/range')
    # Unlike Feetech.__init__, the official base initializer only builds tables.
    bus=object.__new__(FeetechMotorsBus)
    MotorsBus.__init__(bus,config.port,motors,{n:MotorCalibration(**c) for n,c in data.items()})
    follower=Follower(SimpleNamespace(id=config.id,bus=bus),profile=profile,identity=identity,calibration_path=calibration_path,model_hash=profile['urdf_sha256'])
    follower._check_identity(hardware=False)
    low=bus._normalize({c.id:c.range_min for c in bus.calibration.values()})
    high=bus._normalize({c.id:c.range_max for c in bus.calibration.values()})
    follower.limits={n:sorted((low[m.id],high[m.id])) for n,m in motors.items()}
    return follower


def _reject_command(plan: 'PreparedRun', report: dict, error: Exception, recording=None, *, policy_record=None) -> None:
    report['status']='REJECTED'
    report['policy']['command_preflight']={**getattr(error,'command_preflight',{}),
        'encoding_possible':False,'reason':str(error),'code':getattr(error,'code',type(error).__name__)}
    if recording is None:
        plan.output_path.mkdir();atomic_json(plan.output_path/'offline-inspection.json',report)
    else:
        from ..data.real_evaluation import save_real_evaluation
        report['error'] = str(error)
        save_real_evaluation(recording, report, 'offline-inspection.json', policy_record=policy_record,
                                     manifest_writer=write_experiment_manifest)


def run(plan,*,events,commands):
    opts=plan.effective_settings['execution']
    if opts.get('mode')!='offline' or opts.get('enable_motion'):raise DataError('HARDWARE_NOT_APPROVED','execution','Only explicit offline inspection is enabled; no port, torque or camera access')
    reader=capture_reader() if plan.stage in ('capture','real_sim','real_evaluation') else None
    from ..recipe import verify_prepared_inputs,_plain
    from ..run import StageResult
    verify_prepared_inputs(plan)
    for cmd in commands():
        if cmd['kind']=='cancel':
            events({'kind':'command_ack','payload':{'command_id':cmd['command_id'],'status':'completed'}})
            return StageResult('cancelled',(),0,{'hardware_connected':False})
    device=_plain(plan.input_documents['device_profile']);cfg=sdk_configuration(device)
    from ..data.real_evaluation import RealEvaluationRecording, save_real_evaluation
    recording = RealEvaluationRecording(plan) if plan.stage == 'real_evaluation' else None
    record = None
    report=dict(stage=plan.stage,mode='offline',hardware_connected=False,physical_verified=False,
                status='CODE_READY',sdk_config_class=type(cfg).__module__+'.'+type(cfg).__name__,
                scope='preserved-input inspection; not hardware operation',inputs=_plain(plan.resolved_inputs))
    profile=None
    if 'calibration_profile' in plan.resolved_inputs:
        from .configuration import precision_device_id
        profile=load_profile(plan.resolved_inputs['calibration_profile']['path'],role=device['role'])
        selected_id = precision_device_id(device['role'], cfg.id, device.get('calibration_path'))
        if profile['identity'].get('id') != selected_id:
            raise ValueError('Selected device/config and Calibration identity differ')
        if motor := plan.resolved_inputs.get('motor_calibration'):
            if motor['files'][Path(motor['path']).name] != profile['identity']['calibration_sha256']:
                raise ValueError('SDK motor Calibration SHA-256 differs from Precision identity')
        report['joint_reviews']={n:{k:v for k,v in review_joint(e).items() if k in ('status','review','reason')} for n,e in profile['joints'].items()}
        report['profile_physical_verified']=profile.get('physical_verified',False)
    if plan.stage in ('capture','real_sim','real_evaluation'):
        if 'capture_session' not in plan.resolved_inputs:raise DataError('CAPTURE_INPUT_REQUIRED','capture_session','Explicit preserved Capture/Snapshot session required for offline mode')
        # Builder owns portable Capture schemas and measured-time validation.
        root=Path(plan.resolved_inputs['capture_session']['path']);manifest,samples,_=reader.load_session(root)
        report['capture']={'samples':len(samples),'clock':manifest['clock'],'joint_names':manifest['joint_names'],
                           'images':sum(len(s['images']) for s in samples),'schema':manifest['schema']}
        if not samples:raise ValueError('No committed measured observations')
        if 'camera_config' in plan.input_documents:
            cameras=_plain(plan.input_documents['camera_config']).get('cameras',{})
            actual={c['id']:c['resolution'] for c in manifest['cameras']}
            if {n:c['resolution'] for n,c in cameras.items()}!=actual:raise ValueError('Selected camera config differs from recorded Capture')
        if plan.scene is not None:
            if tuple(manifest['joint_names'])!=JOINTS or tuple(plan.scene.scene['robot']['joint_order'])!=JOINTS:raise ValueError('Scene and measured Capture joint order differ')
            report['scene_identity']=_plain(plan.scene_identity)
            reasons=capture_binding(manifest,plan.scene,device.get('calibration_id'))
            report['capture_binding']={'compatible':not reasons,'reasons':reasons}
            if reasons:report['status']='PARTIAL'
            report['real_sim_comparison']='measured inputs validated; new engine rendering/residual fitting not performed'
        if plan.stage=='real_evaluation' and report.get('capture_binding',{}).get('compatible') is not True:
            report.update(status='PARTIAL',policy={'inference_performed':False,'command_sent':False},command_binding='Capture coordinates not bound to selected Scene; no inference or command conversion')
        elif plan.stage=='real_evaluation':
            if plan.scene is None:raise ValueError('Explicit Scene required for offline Policy binding')
            from ..learning.benchmark import InferenceBenchmark
            from ..learning.policy import policy_inputs,observation_batch,infer,real_control_blockers
            from .effective_profile import pipeline_policy_adapter, log_pipeline_correction
            from .live import policy_camera_grids, require_policy_camera_time
            from ..data.native import digest
            from real2sim_builder.cameras import rectify_rgb
            from PIL import Image
            robot=plan.scene.scene['robot'];urdf=robot.get('model_sha256')
            if not urdf:
                from ..data.native import file_sha256
                from .calibration import execution_urdf
                urdf=file_sha256(execution_urdf(plan.scene))
            observation_mapper = mapper_from_scene(plan.scene, device['calibration_id'],
                                                   role='follower', phase='device_observation')
            adapter, correction = pipeline_policy_adapter(plan, observation_mapper)
            report['joint_correction'] = correction
            log_pipeline_correction(events, correction)
            policy,pre,post,record,contract=policy_inputs(plan,urdf)
            sample=samples[0];images={}
            grids = policy_camera_grids(plan.scene)
            report['policy_camera_projection_sha256'] = digest(grids)
            from real2sim_builder.scene import local_path
            for image in sample['images']:
                name=image['camera'].removeprefix('real_')
                if name not in grids or name in images:raise ValueError('Explicit Side/Wrist camera mapping required')
                require_policy_camera_time(name, image.get('timestamp_ns'), sample['timestamp_ns'])
                with Image.open(local_path(root,image['path'])) as pixels:
                    images[name] = np.asarray(pixels.convert('RGB'))
            if set(images) != set(grids):raise ValueError('Explicit Side/Wrist camera mapping required')
            measured = np.asarray(sample['q_measured'])
            benchmark = InferenceBenchmark()
            timing = benchmark.frame()
            with timing.measure('preprocessing'):
                observation = adapter.real_to_sim(measured) if adapter else measured
                policy_images = {name: rectify_rgb(rgb, grids[name], cached=True) for name, rgb in images.items()}
                batch=observation_batch(observation,policy_images,joint_order=manifest['joint_names'],task=opts.get('task_instruction'))
            action=infer(policy,pre,post,batch,contract=contract,timing=timing)[0]
            report['identity'] = device.get('identity')
            report['mapping'] = observation_mapper.metadata()
            report['camera_metadata'] = manifest['cameras']
            report['policy']={'step':record['step'],'action_model_rad':action.tolist(),'command_sent':False,'control_contract':contract,
                              'real_control_blockers':real_control_blockers(record),'motion_approved':False,
                              'q_measured':measured.tolist(),'policy_observation_model_rad':observation.tolist()}
            with timing.measure('postprocessing'):
                real_target = adapter.sim_to_real(action) if adapter else action
            timing.finish()
            report['inference_benchmark'] = benchmark.summary()
            if adapter:
                report['policy']['real_command_preview_rad'] = real_target.tolist()
            observation_row = dict(timestamp_ns=sample['timestamp_ns'], q_measured=measured.tolist(),
                                   policy_observation_model_rad=observation.tolist(), policy_action_model_rad=action.tolist(),
                                   real_command_preview_rad=real_target.tolist(), command_sent=False,
                                   camera_timing={image['camera'].removeprefix('real_'): {'timestamp_ns': image.get('timestamp_ns')}
                                                  for image in sample['images']})
            command_id=device.get('command_calibration_id')
            if not command_id:report.update(status='PARTIAL',command_binding='missing explicit device_command calibration ID')
            else:
                # Even an offline encoder preflight requires the command-phase record.
                mapper=mapper_from_scene(plan.scene,command_id,role='follower',phase='device_command')
                from .calibration import PrecisionMapper
                from .registration import mapping_coordinates_equal
                if profile is None or not mapping_coordinates_equal(mapper.metadata(), PrecisionMapper(profile).metadata()):
                    raise ValueError('Selected Calibration and Scene command binding identity/model differ')
                if 'motor_calibration' not in plan.resolved_inputs:
                    report.update(status='PARTIAL',command_binding='device_profile.calibration_path missing; SDK encoding not verified')
                else:
                    from .control import encode_model_target
                    from .devices import DeviceError
                    from ..data.native import file_sha256
                    models=[plan.scene.root/f.path for f in plan.scene.files if f.sha256==urdf and f.path.endswith('.urdf')]
                    if len(models)!=1 or file_sha256(models[0])!=mapper.profile['urdf_sha256']:raise ValueError('Command Calibration execution URDF identity differs')
                    try:
                        follower=_encoding_follower(profile,cfg,Path(plan.resolved_inputs['motor_calibration']['path']))
                        _,native,checked=encode_model_target(real_target,follower=follower,model_bounds={n:s['limits'] for n,s in joint_specs(models[0]).items()})
                    except (ValueError,DeviceError) as error:
                        recording.add(observation_row, images)
                        _reject_command(plan,report,error,recording,policy_record=record)
                        raise
                    report['policy'].update(native_target=native,sdk_goal_raw=follower.last_encoded_goal_raw,command_preflight=checked)
                    report['command_binding']='encoding verified offline; no hardware safety approval or command send'
            recording.add(observation_row, images)
    if plan.stage=='precision_calibration' and 'joint_reviews' not in report:raise ValueError('Explicit preserved calibration_profile required')
    path=plan.output_path/'offline-inspection.json'
    if recording is not None:
        saved = save_real_evaluation(recording, report, path.name, policy_record=record,
                                     manifest_writer=write_experiment_manifest)
    else:
        plan.output_path.mkdir();atomic_json(path,report)
        saved = 0
    return StageResult('completed',(str(path),),saved,{'status':report['status'],'hardware_connected':False,'physical_verified':False})
