"""Recorded SO-101 feature, model-radian and camera clock contracts."""
from pathlib import Path

from .io_primitives import DataError, digest, parse_fps, read_json
from .native import Catalog, load_catalog


def _sha(value):
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def correction_semantics(record):
    """Identify the checked DeviceJointAdapter transform, independently of approval receipts."""
    from scene_contract.effective_calibration import joint_profile

    profile = joint_profile(record)
    return digest(dict(schema=record['schema'], mapping=record['mapping_identity'],
                       kinematics=record.get('kinematics_identity'), gravity=record['gravity_identity'],
                       torque_reference=record.get('gravity_revalidation', {}).get('previous_identity'),
                       side_camera=record.get('side_camera'),
                       coefficients={key: getattr(profile, key)
                                     for key in ('scale', 'offset_rad', 'sag_rad_per_nm')}))


def execution_semantics(plan):
    """Bind verified Follower coordinates and camera geometry, independently of Scene labels."""
    from ..recipe import _plain

    inputs = getattr(plan, 'resolved_inputs', {})
    follower = inputs.get('calibration_set', {}).get('roles', {}).get('follower', {})
    if not all(_sha(follower.get(key)) for key in ('profile_sha256', 'sdk_sha256')):
        return None
    scene = plan.scene.scene
    fields = ('units', 'robot', 'frames', 'cameras')
    if not all(scene.get(key) for key in fields) or not {'side', 'wrist'} <= scene['cameras'].keys():
        return None
    p2 = inputs.get('device_effective_calibration')
    correction = p2.get('transform_sha256') if p2 else None
    if p2 and not _sha(correction):
        raise ValueError('Real/Sim 보정 변환 정보가 없습니다.')
    # Referenced calibration parameters or camera assets are identified by content.
    files = {item.path: item.sha256 for item in plan.scene.files}
    def bound(value):
        if isinstance(value, dict):
            return {key: bound(item) for key, item in value.items()}
        if isinstance(value, list):
            return [bound(item) for item in value]
        if isinstance(value, str) and value in files:
            return {'file_sha256': files[value]}
        return value
    geometry = {key: _plain(scene[key]) for key in fields}
    records = _plain(plan.scene.calibration['records'])
    # Device encoder mapping comes from the selected and verified profile. Preserve
    # every non-encoder transform (including baked geometry and camera calibration).
    transforms = {key: record for key, record in records.items() if record['kind'] != 'encoder_mapping'}
    basis = dict(schema='so101.execution-basis/2', geometry=bound(geometry), transforms=bound(transforms),
                 follower=_plain(follower), correction=correction)
    return digest(basis)


def contract_differences(expected, actual, *, simulation=False):
    """Ignore revision metadata only with equal positive execution evidence on both sides."""
    if not expected or not actual:
        return list(expected or {}) or ['missing_contract']
    basis = expected.get('execution_basis_sha256')
    proven = _sha(basis) and basis == actual.get('execution_basis_sha256')
    ignored = set()
    if simulation or proven:
        ignored.update(('scene_identity', 'calibration_sha256'))
    if simulation:
        ignored.add('execution_basis_sha256')
    fields = (expected.keys() | actual.keys()) - ignored
    return sorted(key for key in fields if expected.get(key) != actual.get(key)
                  or key not in expected or key not in actual)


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
        return control_contract(load_catalog(catalog.episodes[0].source_root))
    saved=(catalog.metadata or {}).get('control_contract')
    if saved is not None:
        if (not isinstance(saved,dict) or saved.get('schema_version')!=1
                or any(saved.get(key) != value for key, value in joint_io.items())
                or saved.get('policy_tensor_dtype')!='float32' or saved.get('pose_frame')!='robot_base'
                or not isinstance(saved.get('scene_identity'),dict) or not saved['scene_identity'].get('manifest_sha256')
                or not saved.get('robot_model_sha256') or not saved.get('calibration_sha256')):
            raise DataError('CONTROL_CONTRACT_INVALID','control_contract','Unsupported or inconsistent stored policy meaning')
        if 'execution_basis_sha256' in saved and not _sha(saved['execution_basis_sha256']):
            raise DataError('CONTROL_CONTRACT_INVALID', 'execution_basis_sha256', 'Invalid execution proof')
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
    calibration=execution.get('calibration');scene=execution.get('scene_identity')
    if not isinstance(calibration,dict) or not scene or not scene.get('manifest_sha256'):
        raise DataError('CONTROL_CONTRACT_INVALID','identity','Scene and Calibration identity required')
    models=[execution.get('urdf_sha256'),execution.get('ik',{}).get('model_sha256')]
    models += [r.get('execution_model_sha256') for r in calibration.get('records',{}).values() if r.get('kind')=='robot_residual']
    models=[value for value in models if value]
    if not models or len(set(models))!=1:raise DataError('CONTROL_CONTRACT_INVALID','model','Unambiguous execution kinematic model required')
    fps=recording.get('fps')
    if type(fps) is not int or fps<=0:raise DataError('CONTROL_CONTRACT_INVALID','fps','Explicit integer control/recording FPS required')
    cameras=_camera_contract(catalog,fps)
    contract=dict(schema_version=1,scene_identity=scene,calibration_sha256=digest(calibration),robot_model_sha256=models[0],
        pose_frame='robot_base',control_hz=fps,cameras=cameras,policy_tensor_dtype='float32', **joint_io)
    if 'execution_basis_sha256' in execution:
        if not _sha(execution['execution_basis_sha256']):
            raise DataError('CONTROL_CONTRACT_INVALID', 'execution_basis_sha256', 'Invalid execution proof')
        contract['execution_basis_sha256'] = execution['execution_basis_sha256']
    if recording.get('position_target_policy') is not None:
        if recording.get('position_target_policy')!='saturation_inward_v1' or recording.get('joint_targets_role')!='applied':raise DataError('CONTROL_CONTRACT_INVALID','recording','Unknown or ambiguous command policy/target role')
        contract['command_processing']={'position_target_policy':'saturation_inward_v1','training_target':'applied'}
    return contract
