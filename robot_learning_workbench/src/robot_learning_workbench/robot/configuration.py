"""Explicit device configuration binding; construction does not connect/activate."""
from pathlib import Path
from typing import TYPE_CHECKING

from scene_contract.so101 import execution_command_bounds as execution_command_bounds
if TYPE_CHECKING:
    from ..recipe import PreparedRun
    from .devices import Follower,Leader
    from scene_contract.package import ScenePackage


def observation_configuration(spec: dict):
    """Official SDK config must load exactly the selected calibration bytes."""
    from .offline import sdk_configuration
    path=Path(spec['calibration_path']);cfg=sdk_configuration(spec)
    if not path.is_absolute()or not path.is_file():raise ValueError('Explicit existing SDK calibration path required')
    if path.name!=str(cfg.id)+'.json'or Path(cfg.calibration_dir or path.parent).resolve()!=path.parent.resolve():raise ValueError('SDK config must load the explicit calibration file')
    cfg.calibration_dir=path.parent
    return cfg


def same_precision_device(left, right):
    """Compare persisted device identity, ignoring the local tty endpoint."""
    return ({key: value for key, value in left.items() if key != 'port'}
            == {key: value for key, value in right.items() if key != 'port'})


def precision_device_id(role, sdk_id, calibration_path):
    if role != 'leader':
        return sdk_id
    expected = f'{sdk_id}.json'
    if calibration_path is not None and Path(calibration_path).name != expected:
        raise ValueError('SDK calibration filename/device identity differs')
    return expected


def create_observer(spec: dict, profile: dict) -> 'Follower':
    """Construct a pinned SDK observation device; never connect/configure/calibrate."""
    import hashlib
    from .devices import Follower,Leader
    import copy
    spec=copy.deepcopy(spec);profile=copy.deepcopy(profile)
    if spec.get('usb_identity'):
        from .registration import resolve_serial
        port=resolve_serial(spec['usb_identity']);spec['sdk']['port']=port;profile['identity']['port']=str(Path(port).resolve())
    role=spec['role'];path=Path(spec['calibration_path'])
    if not path.is_absolute() or not path.is_file():raise ValueError('Explicit existing SDK calibration path required')
    if hashlib.sha256(path.read_bytes()).hexdigest()!=profile['identity']['calibration_sha256']:raise ValueError('SDK calibration identity differs from Precision profile')
    cfg=observation_configuration(spec)
    if role!=profile['role'] or str(Path(cfg.port).resolve())!=profile['identity']['port']:raise ValueError('Device role/port differs from approved identity')
    if role=='follower' and cfg.id!=profile['identity']['id']:raise ValueError('Follower ID differs from approved identity')
    expected=precision_device_id(role, cfg.id, path)
    if expected!=profile['identity']['id']:raise ValueError('SDK calibration filename/device identity differs')
    cls=Leader if role=='leader' else Follower
    device=cls.from_config(cfg,profile=profile,calibration_path=path,identity=profile['identity'],model_hash=profile['urdf_sha256'])
    device.usb_identity=spec.get('usb_identity')
    return device


def gripper_command_id(plan):
    """Use the prepared binding or an explicit legacy command ID, never an observation fallback."""
    declared = plan.input_documents['device_profile'].get('command_calibration_id')
    prepared = getattr(plan, 'resolved_inputs', {}).get('device_command_calibration', {}).get('value')
    if declared and prepared and declared != prepared:
        raise ValueError('Prepared and explicit gripper command Calibration IDs differ')
    if plan.scene is None or not isinstance(prepared or declared, str) or not (prepared or declared).strip():
        raise ValueError('Explicit Scene command Calibration required; no observation binding fallback')
    return prepared or declared


def prepare_gripper_command(device: 'Follower', plan: 'PreparedRun') -> dict:
    calibration_id = gripper_command_id(plan)
    scene = plan.scene
    if 'calibration_configuration' in getattr(plan, 'resolved_inputs', {}):
        scene = follower_view(scene, device.precision_mapper.profile, plan.resolved_inputs)
    return bind_gripper_command(device, scene, calibration_id)


def bind_gripper_command(device: 'Follower', scene: 'ScenePackage', calibration_id: str) -> dict:
    """Explicit command-phase evidence only; this grants no motion approval."""
    from .calibration import mapper_from_scene
    mapper=mapper_from_scene(scene,calibration_id,role='follower',phase='device_command')
    from .registration import mapping_coordinates_equal
    if (not mapping_coordinates_equal(device.precision_mapper.metadata(), mapper.metadata())
            or 'gripper' not in mapper.profile['joints']):
        raise ValueError('Command Calibration differs from connected motor/model mapping')
    device._command_binding_verified=True
    return {'calibration_id':calibration_id,'mapping_sha256':mapper.metadata()['sha256'],'motion_approved':False}


def create_leader(plan: 'PreparedRun') -> 'Leader':
    """Explicit SDK construction; callers must call connect/activate separately."""
    from .calibration import JOINTS, execution_urdf, load_profile, mapper_from_scene, profile_for_observation_model
    import json
    from ..recipe import _plain
    spec=_plain(plan.input_documents['device_profile']);role=spec.get('role','leader')
    if role!='leader':raise ValueError('Source device_profile must select a Leader, never a Follower')
    spec['role']='leader'
    calibration_id=spec.get('calibration_id')
    if entry:=plan.resolved_inputs.get('leader_calibration_profile'):
        path=Path(entry['path'])
        profile=load_profile(path,expected_sha256=entry['files'][path.name],role='leader')
        if tuple(plan.scene.scene['robot']['joint_order'])!=JOINTS:
            raise ValueError('Leader requires the Scene model-radian joint order')
        source=None
        if model:=plan.resolved_inputs.get('source_robot_model'):
            source=Path(model['path'])
            if model['files'][source.name]!=profile['urdf_sha256']:
                raise ValueError('Pinned source URDF differs from Leader Precision')
        else:
            source=next((plan.scene.root/file.path for file in plan.scene.files
                         if file.sha256==profile['urdf_sha256']),None)
        effective=profile_for_observation_model(profile,execution_urdf(plan.scene),source)
        if calibration_id:
            from .calibration import PrecisionMapper
            from .registration import mapping_coordinates_equal
            declared = mapper_from_scene(plan.scene, calibration_id, role='leader', phase='device_observation')
            if not mapping_coordinates_equal(declared.metadata(), PrecisionMapper(effective).metadata()):
                raise ValueError('Leader calibration_id와 선택한 Precision이 다릅니다. 장치 설정을 다시 연결하세요.')
        return create_observer(spec,effective)
    if not calibration_id:
        matches=[]
        for name,record in plan.scene.calibration['records'].items():
            if record['kind']!='encoder_mapping'or record['application'].get('phase')!='device_observation':continue
            parameters=json.loads((plan.scene.root/record['parameters_file']).read_text())if'parameters_file'in record else record['parameters']
            profile=parameters.get('profile',parameters)
            if profile.get('role')=='leader':matches.append(name)
        if len(matches)!=1:raise ValueError('Source needs one Scene-bound Leader device_observation mapping; specify device_profile.calibration_id to select among multiple mappings')
        calibration_id=matches[0]
    mapper=mapper_from_scene(plan.scene,calibration_id,role='leader',phase='device_observation')
    return create_observer(spec,mapper.profile)


def follower_view(package, profile, inputs):
    """Derive only the two runtime records with the same checks as a sealed export.
    The original Package remains the authority for policy provenance and geometry.
    """
    if 'calibration_configuration' not in inputs:
        return package
    from dataclasses import replace
    from real2sim_builder.export import follower_records
    from scene_contract.so101 import PrecisionMapper, capture_coordinate_profile, execution_urdf
    from .scene_render import verify_pose_mapping
    from ..recipe import _freeze, _plain

    selected = inputs['calibration_set']
    profile = capture_coordinate_profile(profile)
    if (selected.get('selection') != 'explicit' or profile['role']!='follower'
            or selected['roles']['follower']['sdk_sha256'] != profile['identity']['calibration_sha256']):
        raise ValueError('직접 선택한 Follower의 보정 근거가 다릅니다.')
    if any(record['kind']!='encoder_mapping' or record['target']!='robot'
           for record in package.calibration['records'].values()):
        raise ValueError('추가 Scene 변환과 실물 관절 보정의 관계를 먼저 확인하세요.')
    runtime = verify_pose_mapping(package, PrecisionMapper(profile).metadata())
    binding = {'records':{}}
    follower_records(binding, _plain(package.scene), execution_urdf(package), runtime)
    return replace(package,calibration=_freeze(binding))


def follower_observation(package, profile, calibration_id=None):
    """Select one manifest-bound observation mapping for the chosen Precision."""
    from ..data.native import file_sha256
    from .calibration import capture_coordinate_profile, execution_urdf, mapper_from_scene

    model_sha=file_sha256(execution_urdf(package))
    records=package.calibration['records']
    names=(calibration_id,) if calibration_id else records
    matches=[]
    for name in names:
        record=records.get(name,{})
        if (record.get('kind')!='encoder_mapping'
                or record['application'].get('phase')!='device_observation'
                or record.get('execution_model_sha256')!=model_sha):
            continue
        try:
            mapper=mapper_from_scene(package,name,role='follower',phase='device_observation')
        except (ValueError, KeyError):
            if calibration_id:
                raise
            continue
        bound=capture_coordinate_profile(mapper.profile)
        reference_hash=bound.get('runtime_model_binding',{}).get('saved_urdf_sha256')
        if (not same_precision_device(bound['identity'], profile['identity']) or bound.get('id')!=profile.get('id')
                or profile['urdf_sha256'] not in (bound['urdf_sha256'],reference_hash)):
            continue
        def coordinates(document):
            return {joint:{key:value for key,value in entry.items() if key!='limits'}
                    for joint,entry in document['joints'].items()}
        if coordinates(bound)==coordinates(profile):
            matches.append((name,mapper))
    if len(matches)!=1:
        raise ValueError('Expected one matching Follower device_observation Calibration for the selected Precision and execution URDF')
    return matches[0]


def follower_command(package, observation, calibration_id=None):
    """Select an explicitly packaged inverse of the same six-axis Precision map."""
    from .calibration import JOINTS, joint_specs, execution_urdf, mapper_from_scene
    from .registration import mapping_coordinates_equal

    records = package.calibration['records']
    names = (calibration_id,) if calibration_id else records
    matches = []
    for name in names:
        record = records.get(name, {})
        app = record.get('application', {})
        if (record.get('kind'), app.get('phase'), app.get('input_space'), app.get('output_space')) != (
                'encoder_mapping', 'device_command', 'model_rad', 'follower_homed_count'):
            continue
        if tuple(record.get('joint_order', ())) != JOINTS:
            continue
        try:
            mapper = mapper_from_scene(package, name, role='follower', phase='device_command')
        except (KeyError, ValueError):
            if calibration_id:
                raise
            continue
        if mapping_coordinates_equal(mapper.metadata(), observation.metadata()):
            bounds = {name: joint['limits'] for name, joint in joint_specs(execution_urdf(package)).items()}
            execution_command_bounds(mapper, bounds)
            matches.append((name, mapper))
    if len(matches) != 1:
        raise ValueError('Expected one matching six-axis Follower device_command Calibration for this observation mapping and URDF')
    return matches[0]
