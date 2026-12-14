"""Device-scoped Sim joint correction and its portable Scene snapshot."""
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np

from .calibration import EffectiveJointCalibration, GravityTorques, JOINTS, fingerprint
from ..data.native import atomic_json, file_sha256

from scene_contract.effective_calibration import (
    DeviceJointAdapter as DeviceJointAdapter,
    FILENAME as FILENAME,
    SCHEMA as SCHEMA,
    _gravity_identity as _gravity_identity,
    _kinematics_identity as _kinematics_identity,
    _mapping_identity as _mapping_identity,
    device_profile_path as device_profile_path,
    joint_profile as joint_profile,
)


__all__ = [
    'DeviceJointAdapter', 'EffectiveJointCalibration', 'FILENAME', 'GravityTorques', 'JOINTS',
    'RealPolicyCalibrationAdapter', 'SCHEMA', 'approve_device_profile', 'configuration_mapping',
    'device_profile_path', 'device_side_projection', 'fingerprint', 'joint_profile',
    'load_device_profile', 'log_pipeline_correction', 'pipeline_joint_adapter',
    'pipeline_policy_adapter', 'pipeline_profile',
]


def __getattr__(name):
    # Keep the Builder optional for code that only uses the portable profile.
    if name in ('configuration_mapping', 'device_side_projection', 'load_device_profile'):
        from real2sim_builder import device_calibration

        return getattr(device_calibration, name)
    raise AttributeError(name)


def resolve_scene_profile(root, bound, profile_sha256, *, configuration=None, source=False):
    """Choose from the registered metadata in Studio or the verified package at Prepare."""
    from scene_contract.calibration_set import read_set, reference

    selected = read_set(configuration) if configuration and Path(configuration).is_file() else None
    packaged = (root / FILENAME, 'scene', profile_sha256) if profile_sha256 else None
    if source and selected and set(selected['roles']) == {'leader'}:
        # A Leader-only Source has no local Follower. Resolve F from the
        # registered Scene only, never from a nearby device or old project.
        return packaged
    if selected is not None or bound is not None:
        if not selected or bound != reference(selected):
            raise ValueError('Scene과 선택한 장치 보정본이 다릅니다. 일치하는 Revision을 선택하거나 새로 발행하세요.')
        if bool(packaged) != bool(selected['effective']) or (packaged and profile_sha256 != selected['effective_sha256']):
            raise ValueError('Scene의 Sim / Real 오차 보정과 승인된 보정본이 다릅니다.')
    if packaged or selected:
        return packaged
    if configuration and Path(configuration).is_file():
        # Legacy approvals belong to this explicitly bound configuration only.
        local = device_profile_path(configuration)
        if local.is_file():
            from real2sim_builder.device_calibration import load_device_profile
            record = load_device_profile(local)
            if record['device_id'] != Path(configuration).parent.name:
                raise ValueError('다른 장치에 승인된 Sim / Real 오차 보정입니다.')
            return local, 'device', file_sha256(local)
    return None


def pipeline_profile(package, device_path, *, configuration=None, archived=False, source=False):
    """All live stages use the sealed snapshot. Never guess a device from a folder name."""
    bound = getattr(package, 'scene', {}).get('validation', {}).get('calibration_set')
    profile_sha256 = next((item.sha256 for item in package.files if item.path == FILENAME), None)
    result = resolve_scene_profile(package.root, bound, profile_sha256, configuration=configuration, source=source)
    if result or not archived or bound is not None:
        return result
    # Historical inventory only. Never used for a live device or new execution.
    for anchor in (configuration, device_path):
        if anchor is not None and (local := device_profile_path(anchor)).is_file():
            return local, 'device', None

    anchor = Path(configuration or device_path)
    devices = next((folder for folder in anchor.parents if folder.name == 'devices'), None)
    if devices is None:
        scenes = next((folder for folder in package.root.parents if folder.name == 'scenes'), None)
        if scenes is not None:
            devices = scenes.parent / 'devices'
    if devices is not None:
        default = devices / 'so-101-device' / FILENAME
        if default.is_file():
            return default, 'device', None
    return None


def pipeline_joint_adapter(plan, *, precision_mapper=None):
    """Build the pinned correction for Source or Real Evaluation once per run."""
    from scene_contract.transforms import resolve_transform
    from .calibration import execution_urdf, mapper_from_scene, mujoco_dynamics_urdf

    if not plan.effective_settings['execution'].get('device_effective_enabled', True):
        return None, {'enabled': False, 'reason': 'disabled'}
    entry = plan.resolved_inputs.get('device_effective_calibration')
    if entry is None:
        return None, {'enabled': False, 'reason': 'profile_missing'}
    from real2sim_builder.device_calibration import load_device_profile

    path = Path(entry['path'])
    sha256 = entry['files'][path.name]
    record = load_device_profile(path, expected_sha256=sha256)
    package = plan.scene
    if precision_mapper is None:
        # The physical correction belongs to the Scene's Follower even though
        # Source only reads its separately calibrated Leader.
        mapping_ids = []
        for name, item in package.calibration['records'].items():
            if item['kind'] != 'encoder_mapping' or item['application'].get('phase') != 'device_observation':
                continue
            parameters = (json.loads((package.root / item['parameters_file']).read_bytes())
                          if 'parameters_file' in item else item['parameters'])
            if parameters.get('profile', parameters).get('role') == 'follower':
                mapping_ids.append(name)
        if len(mapping_ids) != 1:
            raise ValueError('Source joint correction requires one Scene Follower observation mapping')
        precision_mapper = mapper_from_scene(package, mapping_ids[0], role='follower',
                                            phase='device_observation')
    base = resolve_transform(package.scene['frames'], source='robot_base', target='world')
    nominal=execution_urdf(package)
    urdf=nominal if plan.engine in ('isaac','isaaclab') else mujoco_dynamics_urdf(package)
    adapter=DeviceJointAdapter(record,urdf,base,precision_mapper.metadata(),gravity_reference=nominal)
    return adapter, {'enabled': True, 'source': entry['source'], 'sha256': sha256,
                     'device_id': record['device_id'], 'profile_name': record['profile_name']}


def log_pipeline_correction(events, state):
    if state['enabled']:
        message = f"Sim 관절 보정: {state['profile_name']} 적용 중 ({state['source']})"
    else:
        reason = {'disabled': '사용자 설정', 'profile_missing': '프로필 없음'}[state['reason']]
        message = f'Sim 관절 보정: 미적용 ({reason})'
    events({'kind': 'log', 'payload': {'level': 'info', 'message': message}})


def pipeline_policy_adapter(plan, precision_mapper):
    joint_adapter, state = pipeline_joint_adapter(plan, precision_mapper=precision_mapper)
    return (RealPolicyCalibrationAdapter(joint_adapter, precision_mapper) if joint_adapter else None), state


def approve_device_profile(configuration, source, urdf, *, profile_name,
                           source_candidate=None, fit_mean_px=None, loo_mean_px=None,
                           side_camera=None, publish=True):
    """Publish a user-approved fit beside the existing capture.yaml atomically."""
    from dataclasses import replace
    from real2sim_builder.device_calibration import (
        configuration_mapping, device_side_projection, load_device_profile,
    )

    configuration = Path(configuration).resolve()
    from scene_contract.calibration_set import read_set
    selected = read_set(configuration)
    if selected and publish:
        raise ValueError('통합 보정본은 기존 Sim / Real 오차 보정을 덮어쓸 수 없습니다. 영상 검토 후 새 버전을 발행하세요.')
    mapping = configuration_mapping(configuration)
    source_digest = file_sha256(source)
    profile = EffectiveJointCalibration.load(source)
    if source_digest != file_sha256(source):
        raise ValueError('Fit profile changed during approval')
    model_digest = file_sha256(urdf)
    if profile.urdf_sha256 != model_digest or profile.mapping_sha256 != mapping['sha256']:
        raise ValueError('Fit URDF or Follower mapping does not match the approved inputs')
    gravity = GravityTorques(urdf)
    gravity_identity = _gravity_identity(gravity)
    if model_digest != file_sha256(urdf):
        raise ValueError('Fit URDF changed during approval')
    portable = replace(profile, base_delta=(0.,)*6, side_delta=(0.,)*6,
                       mount_translation_m=(0.,)*3, mount_rotation_rad=(0.,)*3,
                       scene_binding_sha256='')
    record = dict(schema=SCHEMA, device_id=selected['roles']['follower']['device']['id'] if selected else configuration.parent.name,
                  profile_name=profile_name, source_candidate=source_candidate,
                  fit_mean_px=fit_mean_px, loo_mean_px=loo_mean_px,
                  promoted_at=datetime.now(timezone.utc).isoformat(),
                  source_profile_sha256=source_digest,
                  mapping_identity=_mapping_identity(mapping),
                  gravity_identity=gravity_identity,
                  profile=asdict(portable))
    path = device_profile_path(configuration)
    if not any(portable.sag_rad_per_nm):
        record['kinematics_identity'] = _kinematics_identity(gravity)
    if side_camera is None and not selected and path.is_file():
        side_camera = load_device_profile(path).get('side_camera')
    if side_camera is not None:
        from real2sim_builder.files import read

        settings = read(configuration.parent / read(configuration)['inputs']['camera_config'])['cameras']['side']
        record['side_camera'] = side_camera
        device_side_projection(record, settings)
    joint_profile(record)
    if not publish:
        return json.loads(json.dumps(record))
    atomic_json(path, record)
    return path


class RealPolicyCalibrationAdapter:
    """Translate absolute model-radian policy I/O without accessing a device."""

    def __init__(self, joint_adapter, precision_mapper):
        self.joint_adapter = joint_adapter
        real_ranges = dict(zip(JOINTS, joint_adapter.gravity.limits))
        limits = precision_mapper.command_limits(real_ranges)
        self.limits = np.array([limits[name] for name in JOINTS])

    def real_to_sim(self, measured):
        return self.joint_adapter.real_to_sim(measured)

    def sim_to_real(self, target):
        return self.joint_adapter.sim_to_real(target, limits=self.limits)
