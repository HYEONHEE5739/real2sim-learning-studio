"""Portable device joint correction, keyed to Precision and model identity."""
from pathlib import Path

import numpy as np

from .so101 import (
    EffectiveJointCalibration, GravityTorques, JOINTS, mapper_from_metadata,
)

FILENAME = 'real_sim_calibration.json'
SCHEMA = 'so101.device-effective-calibration/1'


def scene_correction(entries):
    """Return the declared Scene correction only. Never pick a stray file from disk."""
    match = None
    for entry in entries:
        name = entry['path'] if isinstance(entry, dict) else entry.path
        if name == FILENAME:
            if match is not None:
                raise ValueError('Scene에 Real/Sim 보정 캘리브레이션이 중복 선언되었습니다.')
            match = name
    return match


def device_profile_path(configuration):
    return Path(configuration).parent / FILENAME


def mapping_coordinates(profile):
    joints = {}
    for name in JOINTS:
        entry = profile['joints'][name]
        joints[name] = {k:entry[k] for k in ('anchor_raw','reference_angle_rad','rad_per_count','limits')}
        joints[name]['motor'] = {k:entry['motor'][k] for k in ('calibration','resolution','mode','apply_drive_mode')}
    return dict(axis_order=list(JOINTS), joints=joints)


def _mapping_identity(mapping):
    return mapping_coordinates(mapper_from_metadata(mapping).profile)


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
    return dict(bodies=rows, joints=joints)


def _kinematics_identity(gravity):
    """Describe the articulated chain and limits independently of link inertials."""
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
    return dict(frames=frames, joints=joints)


def joint_profile(record):
    if (not isinstance(record, dict) or record.get('schema') != SCHEMA
            or any(not isinstance(record.get(k), str) or not record[k] for k in ('device_id','profile_name'))
            or any(not isinstance(record.get(k), dict) or not record[k]
                   for k in ('mapping_identity','gravity_identity'))):
        raise ValueError('Invalid device effective calibration record')
    profile = EffectiveJointCalibration(**record['profile'])
    if 'kinematics_identity' in record and (not isinstance(record['kinematics_identity'], dict)
                                             or any(profile.sag_rad_per_nm)):
        raise ValueError('Invalid kinematics-only device calibration identity')
    if any(profile.base_delta + profile.side_delta + profile.mount_translation_m +
           profile.mount_rotation_rad):
        raise ValueError('A device profile must contain only joint correction')
    return profile


class DeviceJointAdapter:
    """Compute a separate Sim pose using a dedicated gravity model and MjData."""

    def __init__(self, record, urdf, base, mapping=None, *, gravity_reference=None):
        self.profile = joint_profile(record)
        if mapping is not None and _mapping_identity(mapping) != record['mapping_identity']:
            raise ValueError('Device effective calibration Follower coordinates differ')
        self.gravity = GravityTorques(urdf)
        if 'kinematics_identity' in record:
            if _kinematics_identity(self.gravity) != record['kinematics_identity']:
                raise ValueError('Device effective calibration joint kinematics or limits differ')
        elif _gravity_identity(self.gravity) != record['gravity_identity']:
            if gravity_reference is None:
                raise ValueError('Device effective calibration robot dynamics differ')
            reference = GravityTorques(gravity_reference)
            if (_gravity_identity(reference) != record['gravity_identity']
                    or _kinematics_identity(reference) != _kinematics_identity(self.gravity)):
                raise ValueError('Device effective calibration gravity reference or joint limits differ')
            self.gravity = reference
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
