"""Device-scoped Sim joint correction and its portable Scene snapshot."""
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np

from .calibration import EffectiveJointCalibration, GravityTorques, JOINTS, fingerprint
from ..data.native import atomic_json, file_sha256

FILENAME = 'effective_calibration.json'
SCHEMA = 'so101.device-effective-calibration/1'


def device_profile_path(configuration):
    return Path(configuration).parent / FILENAME


def pipeline_profile(package, device_path, *, configuration=None):
    """Resolve a manifest-bound snapshot, then an available workspace device profile."""
    packaged = next((item for item in package.files if item.path == FILENAME), None)
    if packaged is not None:
        return package.root / FILENAME, 'scene', packaged.sha256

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


def _mapping_identity(mapping):
    from .calibration import capture_coordinate_profile, mapper_from_metadata

    profile = capture_coordinate_profile(mapper_from_metadata(mapping).profile)
    profile['identity'].pop('port', None)
    return fingerprint(profile)


def _gravity_identity(gravity):
    # Camera/visual-only derivatives may introduce massless fixed leaves.
    # Keep every massive or articulated body and the full path to its root.
    model = gravity.model
    bodies = {i for i in range(1, model.nbody) if model.body_mass[i] or model.body_jntnum[i]}
    for index in tuple(bodies):
        while index := int(model.body_parentid[index]):
            bodies.add(index)
    fields = ('body_pos', 'body_quat', 'body_mass', 'body_ipos', 'body_iquat', 'body_inertia')
    rows = {model.body(i).name: [model.body(int(model.body_parentid[i])).name,
                                *(getattr(model, key)[i].tolist() for key in fields)]
            for i in bodies}
    joints = {model.joint(i).name: [model.body(int(model.jnt_bodyid[i])).name,
                                   int(model.jnt_type[i]), model.jnt_pos[i].tolist(),
                                   model.jnt_axis[i].tolist(), model.qpos0[model.jnt_qposadr[i]].item()]
              for i in range(model.njnt)}
    return fingerprint([rows, joints])


def _kinematics_identity(gravity):
    """Hash the articulated chain and limits independently of link inertials."""
    model = gravity.model
    bodies = set()
    joints = {}
    for name in JOINTS:
        index = model.joint(name).id
        body = int(model.jnt_bodyid[index])
        joints[name] = [model.body(body).name, int(model.jnt_type[index]),
                        model.jnt_pos[index].tolist(), model.jnt_axis[index].tolist(),
                        model.qpos0[model.jnt_qposadr[index]].item(), model.jnt_range[index].tolist()]
        while body and body not in bodies:
            bodies.add(body)
            body = int(model.body_parentid[body])
    frames = {model.body(i).name: [model.body(int(model.body_parentid[i])).name,
                                  model.body_pos[i].tolist(), model.body_quat[i].tolist()] for i in bodies}
    return fingerprint([frames, joints])


def device_side_projection(record, camera_settings=None):
    """Resolve the approved lens grid for this device's configured Side input."""
    from real2sim_builder.cameras import rectification_parameters

    if 'side_camera' not in record:
        return None
    side = record['side_camera']
    if (not isinstance(side, dict) or set(side) != {'camera_source', 'resolution', 'K', 'distortion'}
            or type(side['camera_source']) not in (str, int) or side['camera_source'] == ''
            or side['resolution'] != [640, 480]):
        raise ValueError('Invalid device Side camera calibration')
    if camera_settings is not None and (
            [camera_settings['width'], camera_settings['height']] != side['resolution']
            or camera_settings['index_or_path'] != side['camera_source']):
        raise ValueError('Device Side calibration does not match the selected camera source or resolution')
    return rectification_parameters(side['K'], side['distortion'], side['resolution'])


def load_device_profile(path, *, expected_sha256=None):
    raw = Path(path).read_bytes()
    if expected_sha256:
        import hashlib
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise ValueError('Device effective profile changed after Prepare')
    record = json.loads(raw)
    joint_profile(record)
    device_side_projection(record)
    return record


def joint_profile(record):
    if not isinstance(record, dict) or record.get('schema') != SCHEMA or any(
            not isinstance(record.get(k), str) or not record[k]
            for k in ('device_id', 'profile_name', 'mapping_identity', 'gravity_identity')):
        raise ValueError('Invalid device effective calibration record')
    if 'gravity_revalidation' in record:
        validation=record['gravity_revalidation']
        if (not isinstance(validation,dict)
                or validation.get('execution_identity')!=record['gravity_identity']
                or validation.get('correction_torque_source')!='previous_identity'
                or not isinstance(previous:=validation.get('previous_identity'),str)
                or len(previous)!=64 or any(c not in '0123456789abcdef' for c in previous)):
            raise ValueError('Invalid legacy gravity binding evidence')
    profile = EffectiveJointCalibration(**record['profile'])
    if 'kinematics_identity' in record:
        identity = record['kinematics_identity']
        if (not isinstance(identity, str) or len(identity) != 64
                or any(c not in '0123456789abcdef' for c in identity)
                or any(profile.sag_rad_per_nm) or 'gravity_revalidation' in record):
            raise ValueError('Invalid kinematics-only device calibration identity')
    if any(profile.base_delta + profile.side_delta + profile.mount_translation_m +
           profile.mount_rotation_rad) or profile.scene_binding_sha256:
        raise ValueError('A device profile must contain only joint correction')
    return profile


def configuration_mapping(configuration):
    """Resolve the exact Follower coordinate mapping used by the session, offline."""
    from real2sim_builder.files import read
    from .calibration import PrecisionMapper, load_profile, profile_for_model

    configuration = Path(configuration).resolve()
    inputs = read(configuration)['inputs']
    urdf = configuration.parent / inputs['robot_model']
    profile = load_profile(configuration.parent / inputs['calibration_profile'], role='follower')
    digest = file_sha256(urdf)
    if profile['urdf_sha256'] != digest:
        source = configuration.parent / inputs['source_robot_model']
        profile = profile_for_model(profile, digest, source_model=source.read_bytes(),
                                    execution_model=urdf.read_bytes())
    return PrecisionMapper(profile).metadata()


def approve_device_profile(configuration, source, urdf, *, profile_name,
                           source_candidate=None, fit_mean_px=None, loo_mean_px=None,
                           side_camera=None):
    """Publish a user-approved fit beside the existing capture.yaml atomically."""
    from dataclasses import replace

    configuration = Path(configuration).resolve()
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
    record = dict(schema=SCHEMA, device_id=configuration.parent.name,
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
    if side_camera is None and path.is_file():
        side_camera = load_device_profile(path).get('side_camera')
    if side_camera is not None:
        from real2sim_builder.files import read

        settings = read(configuration.parent / read(configuration)['inputs']['camera_config'])['cameras']['side']
        record['side_camera'] = side_camera
        device_side_projection(record, settings)
    joint_profile(record)
    atomic_json(path, record)
    return path


class DeviceJointAdapter:
    """Compute a separate Sim pose using a dedicated gravity model and MjData."""

    def __init__(self, record, urdf, base, mapping=None, *, gravity_reference=None):
        self.profile = joint_profile(record)
        if mapping is not None and _mapping_identity(mapping) != record['mapping_identity']:
            raise ValueError('Device effective calibration Follower coordinates differ')
        self.gravity = GravityTorques(urdf)
        previous=record.get('gravity_revalidation',{}).get('previous_identity')
        actual=_gravity_identity(self.gravity)
        if 'kinematics_identity' in record:
            if _kinematics_identity(self.gravity) != record['kinematics_identity']:
                raise ValueError('Device effective calibration joint kinematics or limits differ')
        elif actual not in (record['gravity_identity'],previous):
            raise ValueError('Device effective calibration robot dynamics differ')
        if previous and actual!=previous:
            # A fitted sag coefficient is tied to its original torque regressor.
            # Physics uses the mass-bearing model independently of that fit.
            if gravity_reference is None:
                raise ValueError('Device effective calibration requires its validated gravity reference')
            execution_limits=self.gravity.limits
            self.gravity=GravityTorques(gravity_reference)
            if _gravity_identity(self.gravity)!=previous or not np.array_equal(self.gravity.limits,execution_limits):
                raise ValueError('Device effective calibration gravity reference or joint limits differ')
        self.base = np.array(base, dtype=float, copy=True)

    def apply(self, measured, *, enabled=True):
        if not enabled:
            return np.array(measured, dtype=float, copy=True)
        return self.real_to_sim(measured)

    def real_to_sim(self, measured):
        torque = self.gravity.evaluate(measured, self.base) if any(self.profile.sag_rad_per_nm) else np.zeros(6)
        return self.profile.apply(measured, torque)

    def sim_to_real(self, target, *, limits=None):
        """Solve on the bounded real joint interval using the dedicated MjData."""
        target = np.asarray(target, dtype=float)
        if target.shape != (6,) or not np.isfinite(target).all():
            raise ValueError('Six finite Sim joint targets in model radians required')
        lower, upper = self.gravity.limits.T
        if limits is not None:
            limits = np.asarray(limits, dtype=float)
            if limits.shape != (6, 2) or not np.isfinite(limits).all():
                raise ValueError('Six finite real joint ranges required')
            lower = np.maximum(lower, limits[:, 0])
            upper = np.minimum(upper, limits[:, 1])
        if not np.isfinite([lower, upper]).all() or np.any(lower > upper):
            raise ValueError('Real joint limits have no valid overlap')

        scale = np.r_[self.profile.scale, 1.]
        offset = np.r_[self.profile.offset_rad, 0.]
        estimate = np.clip((target - offset) / scale, lower, upper)
        if not any(self.profile.sag_rad_per_nm):
            return estimate

        def projected_update(q):
            return np.clip(q + (target - self.real_to_sim(q)) / scale, lower, upper)

        for _ in range(10):
            updated = projected_update(estimate)
            # Removing the outward residual at a bound allows saturation while
            # still checking the radian residual on axes that can move.
            if np.max(np.abs(scale * (updated - estimate))) <= 1e-6:
                return estimate
            estimate = updated

        from scipy.optimize import root

        # Solve the projected equation with a finite-difference Jacobian when
        # the fixed-point map is too slow or fails to contract. Gravity is
        # evaluated only inside the real command limits, even at trial points.
        def residual(q):
            return scale * (q - projected_update(np.clip(q, lower, upper)))

        solved = root(residual, estimate, method='hybr', options={'maxfev': 80})
        if np.isfinite(solved.x).all():
            estimate = np.clip(solved.x, lower, upper)
            if np.max(np.abs(residual(estimate))) <= 1e-6:
                return estimate
        raise ValueError('Effective joint inverse did not converge within the bounded solve')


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
