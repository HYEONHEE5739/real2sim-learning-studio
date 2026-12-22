"""Recorded SO-101 feature, model-radian and camera clock contracts."""
from pathlib import Path

from .io_primitives import DataError, parse_fps, read_json
from .native import Catalog, load_catalog


def correction_semantics(record):
    from scene_contract.effective_calibration import joint_profile
    from ..recipe import _plain

    profile = joint_profile(record)
    result = {key: _plain(getattr(profile, key)) for key in ('scale', 'offset_rad', 'sag_rad_per_nm')}
    if any(profile.sag_rad_per_nm):
        result['gravity'] = record['gravity_identity']
    return result


def kinematic_model(path):
    """The chain used by the controller, independent of URDF mesh paths and comments."""
    import xml.etree.ElementTree as ET

    joints = {}
    for joint in ET.parse(path).getroot().findall('joint'):
        name = joint.attrib['name']
        if name in joints:
            raise ValueError(f'Duplicate URDF joint {name}')
        joint_data = {'type': joint.attrib['type']}
        for element in ('parent', 'child', 'origin', 'axis', 'limit', 'mimic'):
            node = joint.find(element)
            if node is not None:
                joint_data[element] = {k: v if k in ('link', 'joint') else [float(x) for x in v.split()]
                                       for k, v in node.attrib.items()}
        joints[name] = joint_data
    if not joints:
        raise ValueError('URDF joint tree is empty')
    return joints


def execution_semantics(plan):
    """Compare the applied coordinate system, including camera pose and encoder conversion."""
    from ..recipe import _plain

    inputs = plan.resolved_inputs
    scene = plan.scene.scene
    cameras = scene.get('cameras', {})
    if not {'side', 'wrist'} <= cameras.keys():
        raise ValueError('Side and wrist camera geometry required')
    calibration = inputs.get('device_effective_calibration')
    if calibration and not calibration.get('coefficients'):
        raise ValueError('Real/Sim 보정 변환 정보가 없습니다.')
    coefficients = calibration and calibration['coefficients']
    follower = inputs.get('calibration_set', {}).get('roles', {}).get('follower')
    bound = scene.get('validation', {}).get('follower_setup')
    if bound:
        mapping = {key: bound[key] for key in ('axis_order', 'joints')}
        if follower and _plain(follower) != _plain(mapping):
            raise ValueError('Scene과 Follower 관절 좌표가 다릅니다.')
        follower = mapping
    # The simulator consumes model radians. Compare its own Scene mapping and
    # fitted values without transforming policy targets a second time.
    if plan.stage == 'simulation_evaluation':
        from scene_contract.effective_calibration import scene_correction

        path = scene_correction(plan.scene.files)
        if path:
            fitted = read_json(plan.scene.root / path)
            if _plain(follower) != fitted['mapping_identity']:
                raise ValueError('Scene과 보정본의 Follower 관절 좌표가 다릅니다.')
            coefficients = correction_semantics(fitted)
    # Object placements and camera quality reports vary between trials. Only
    # the two optical paths and their ancestors define policy coordinates.
    geometry = {name: {k: v for k, v in cameras[name].items() if k != 'validation'}
                for name in ('side', 'wrist')}
    frames = _plain(scene['frames'])
    pending = {'robot_base', 'world'}
    for camera in geometry.values():
        pending.update(camera[key] for key in ('frame_id', 'mount_frame_id', 'optical_frame_id') if key in camera)
    parents = {}
    while pending:
        key = pending.pop()
        if key in parents or key not in frames:
            continue
        node = parents[key] = frames[key]
        if isinstance(node, dict) and node.get('parent'):
            pending.add(node['parent'])
    return _plain(dict(
        units=scene['units'], frames=parents, cameras=geometry,
        follower=follower, correction=coefficients,
    ))


def contract_differences(expected, actual):
    """A Scene rename does not change the recorded control coordinates."""
    if not expected or not actual:
        return list(expected or {}) or ['missing_contract']
    fields = (expected.keys() | actual.keys()) - {'scene_identity'}
    differences = {key for key in fields if key not in expected or key not in actual or expected[key] != actual[key]}
    for key in ('robot_model', 'execution_basis'):
        if not expected.get(key):
            differences.add(key)
    return sorted(differences)


def _camera_contract(catalog: Catalog,fps: int) -> dict:
    cameras=None
    for ep in catalog.episodes:
        try:
            current={name:{'shape':list(info['shape']),'fps':float(parse_fps(info['fps'])),'color':'rgb'} for name,info in ep.media.items()}
        except ValueError as error:
            raise DataError('CONTROL_CONTRACT_INVALID','cameras',str(error)) from error
        if cameras is not None and cameras!=current:raise DataError('CONTROL_CONTRACT_INVALID','cameras','Mixed camera contracts')
        if any(value['fps']!=fps or len(value['shape'])!=3 or value['shape'][2]!=3 for value in current.values()):raise DataError('CONTROL_CONTRACT_INVALID','cameras','RGB shape or camera/control FPS differs')
        cameras=current
    return cameras or {}


def control_contract(source: Catalog|Path|str) -> dict|None:
    """Recorded SO101 learning IO meaning, not evidence of Policy performance.

    Original v8 convert_isaac2lerobot.py uses joint_targets; the official
    processors normalize numbers but do not infer robotics units or semantics.
    External datasets need no Workbench provenance to remain readable.
    """
    from .recording import policy_joint_contract

    joint_io = policy_joint_contract()
    catalog=source if isinstance(source,Catalog) else load_catalog(source)
    if catalog.kind=='curated' and catalog.episodes and catalog.episodes[0].format=='lerobot':
        return control_contract(catalog.parent)
    saved=(catalog.metadata or {}).get('control_contract')
    if saved is not None:
        if (not isinstance(saved,dict) or saved.get('schema_version')!=1
                or any(saved.get(key) != value for key, value in joint_io.items())
                or saved.get('policy_tensor_dtype')!='float32' or saved.get('pose_frame')!='robot_base'
                or not isinstance(saved.get('robot_model'), dict) or not saved['robot_model']
                or not isinstance(saved.get('execution_basis'), dict) or not saved['execution_basis']):
            raise DataError('CONTROL_CONTRACT_INVALID','control_contract','Unsupported or inconsistent stored policy meaning')
        if catalog.kind == 'lerobot':
            metadata = read_json(catalog.root/'meta/info.json')
            fps = metadata['fps']
            for key in ('observation.state', 'action'):
                feature = metadata['features'].get(key, {})
                if (feature.get('shape') != [6] or feature.get('dtype') not in ('float32', 'float64')
                        or feature.get('names') != joint_io['joint_order']):
                    raise DataError('CONTROL_CONTRACT_INVALID', key, 'Official feature must be six floating model joints in declared order')
        else:
            fps = catalog.execution.get('recording', {}).get('fps')
        if type(saved.get('control_hz')) is not int or saved['control_hz']!=fps or saved.get('cameras')!=_camera_contract(catalog,fps):
            raise DataError('CONTROL_CONTRACT_INVALID','control_contract','Saved camera/clock and actual official metadata differ')
        if 'command_processing' in saved and saved['command_processing']!={'position_target_policy':'saturation_inward_v1','training_target':'applied'}:
            raise DataError('CONTROL_CONTRACT_INVALID','command_processing','Unknown action processing contract')
        return saved
    execution=catalog.execution;recording=execution.get('recording',{})
    if recording.get('joint_order')!=joint_io['joint_order']:
        if recording.get('units')=='m_rad_s' and recording.get('observation_phase')=='pre_step':
            raise DataError('CONTROL_CONTRACT_INVALID','joint_order','Recorded Workbench joints differ; explicit remapping required')
        return None
    if (recording.get('units')!='m_rad_s' or recording.get('observation_phase')!='pre_step'
            or recording.get('task_phase')!='post_step' or recording.get('pose_frame')!='robot_base'):
        raise DataError('CONTROL_CONTRACT_INVALID','recording','Explicit pre-step model-radian contract required')
    if any(not isinstance(execution.get(key), dict) or not execution[key] for key in ('robot_model', 'execution_basis')):
        raise DataError('CONTROL_CONTRACT_INVALID','execution_basis','Execution coordinates and robot model required')
    fps=recording.get('fps')
    if type(fps) is not int or fps<=0:raise DataError('CONTROL_CONTRACT_INVALID','fps','Explicit integer control/recording FPS required')
    cameras=_camera_contract(catalog,fps)
    contract=dict(schema_version=1,scene_identity=execution.get('scene_identity'),
        execution_basis=execution['execution_basis'],robot_model=execution['robot_model'],
        pose_frame='robot_base',control_hz=fps,cameras=cameras,policy_tensor_dtype='float32', **joint_io)
    if recording.get('position_target_policy') is not None:
        if recording.get('position_target_policy')!='saturation_inward_v1' or recording.get('joint_targets_role')!='applied':raise DataError('CONTROL_CONTRACT_INVALID','recording','Unknown or ambiguous command policy/target role')
        contract['command_processing']={'position_target_policy':'saturation_inward_v1','training_target':'applied'}
    return contract
