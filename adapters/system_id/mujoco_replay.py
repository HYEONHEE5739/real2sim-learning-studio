"""Use the published Scene and device coordinates for offline safety checks/replay."""
from dataclasses import asdict, dataclass
from copy import copy
from itertools import combinations
from pathlib import Path

import mujoco
import numpy as np

from real2sim_builder.files import read, sha
from real2sim_builder.project import Project
from robot_learning_workbench.engines.mujoco.model import ModelConfig, build_model
from robot_learning_workbench.robot.calibration import JOINTS, execution_urdf, joint_specs, load_profile, mujoco_dynamics_urdf
from robot_learning_workbench.robot.configuration import execution_command_bounds, follower_command, follower_observation
from robot_learning_workbench.robot.effective_profile import DeviceJointAdapter, pipeline_profile, load_device_profile
from robot_learning_workbench.scene_preparation import registered_scene

from .trajectory import COLLISION_CLEARANCE_M, require_margin


class Clearance:
    """Check moving robot/obstacle and non-neighbor self pairs in model space."""

    def __init__(self, model, base_id):
        # Use native single-witness CCD for distance queries. MuJoCo falls back
        # to legacy MPR for multi-contact generation with a positive margin.
        # The physics replay still runs with the published flags.
        self.model = copy(model)
        self.model.opt.disableflags &= ~int(mujoco.mjtDisableBit.mjDSBL_NATIVECCD)
        self.model.opt.enableflags &= ~int(mujoco.mjtEnableBit.mjENBL_MULTICCD)
        self.data = mujoco.MjData(self.model)
        owners = model.geom_bodyid
        parents, weld = model.body_parentid, model.body_weldid
        robot_bodies = {base_id}
        for index, parent in enumerate(parents):
            if index != parent and parent in robot_bodies:
                robot_bodies.add(index)
        geoms = np.flatnonzero((model.geom_contype != 0) | (model.geom_conaffinity != 0)).tolist()
        robot = [i for i in geoms if owners[i] in robot_bodies]
        moving = [i for i in robot if weld[owners[i]] != weld[base_id]]
        environment = sorted(set(geoms) - set(robot))
        if not moving or not environment:
            raise ValueError('Missing moving robot or environment collision geoms')

        def separated_links(a, b):
            x, y = weld[owners[a]], weld[owners[b]]
            return x != y and weld[parents[x]] != y and weld[parents[y]] != x

        self.external = [(a, b) for a in moving for b in environment]
        self.moving = frozenset(moving)
        self.internal = [(a, b) for a, b in combinations(robot, 2) if separated_links(a, b)]
        self.pairs = np.array(self.external + self.internal, dtype=np.int32)
        self.left, self.right = self.pairs.T
        self.probe_radius = .06
        self.extents = model.geom_rbound[self.left] + model.geom_rbound[self.right] + self.probe_radius
        # Plane/heightfield have no useful bounding sphere.
        self.unbounded = np.isin(model.geom_type[self.right],
                                 (mujoco.mjtGeom.mjGEOM_PLANE, mujoco.mjtGeom.mjGEOM_HFIELD))

    def _span(self, geom, directions):
        """Support bounds of one geometry along unit world-space directions."""
        model, data = self.model, self.data
        kind = model.geom_type[geom]
        axes = data.geom_xmat[geom].reshape(3, 3)
        local = directions @ axes
        center = directions @ data.geom_xpos[geom]
        size = model.geom_size[geom]
        if kind == mujoco.mjtGeom.mjGEOM_MESH:
            mesh = model.geom_dataid[geom]
            start = model.mesh_vertadr[mesh]
            vertices = model.mesh_vert[start:start+model.mesh_vertnum[mesh]]
            projection = vertices @ local.T
            return center + projection.min(axis=0), center + projection.max(axis=0)
        if kind == mujoco.mjtGeom.mjGEOM_BOX:
            extent = np.abs(local) @ size
        elif kind == mujoco.mjtGeom.mjGEOM_SPHERE:
            extent = size[0]
        elif kind == mujoco.mjtGeom.mjGEOM_CAPSULE:
            extent = size[0] + size[1]*np.abs(local[:, 2])
        elif kind == mujoco.mjtGeom.mjGEOM_CYLINDER:
            extent = size[0]*np.linalg.norm(local[:, :2], axis=1) + size[1]*np.abs(local[:, 2])
        elif kind == mujoco.mjtGeom.mjGEOM_ELLIPSOID:
            extent = np.linalg.norm(local*size, axis=1)
        else:
            return None
        return center-extent, center+extent

    def _separation_bound(self, a, b):
        # A positive gap between exact projected convex support intervals is
        # a lower bound on separation, independent of the collision solver.
        data = self.data
        aa, bb = data.geom_xmat[a].reshape(3, 3).T, data.geom_xmat[b].reshape(3, 3).T
        axes = np.vstack((np.eye(3), aa, bb, np.cross(aa[:, None], bb[None]).reshape(-1, 3),
                          data.geom_xpos[a]-data.geom_xpos[b]))
        norm = np.linalg.norm(axes, axis=1)
        directions = axes[norm > 1e-10] / norm[norm > 1e-10, None]
        first, second = self._span(a, directions), self._span(b, directions)
        if first is None or second is None:
            return 0.
        return max(0., float(np.max(np.maximum(second[0]-first[1], first[0]-second[1])))-1e-6)

    def nearest(self):
        data = self.data
        radius = self.probe_radius
        nearest = radius, None
        delta = data.geom_xpos[self.left] - data.geom_xpos[self.right]
        close = self.unbounded | (np.einsum('ij,ij->i', delta, delta) < self.extents**2)
        for a, b in self.pairs[close]:
            distance = mujoco.mj_geomDistance(self.model, data, int(a), int(b), radius, None)
            if not np.isfinite(distance):
                raise ValueError('Nonfinite MuJoCo collision distance')
            if abs(distance) <= 1e-10:
                distance = min(radius, self._separation_bound(a, b))
            if distance < nearest[0]:
                nearest = float(distance), (self.model.geom(a).name, self.model.geom(b).name)
        return nearest

    def _check(self):
        distance, pair = self.nearest()
        if distance < COLLISION_CLEARANCE_M:
            raise ValueError(f'Collision clearance {distance*1000:.2f} mm < {COLLISION_CLEARANCE_M*1000:g} mm for {pair}')
        return distance, pair

    def check_state(self, qpos):
        self.data.qpos[:] = qpos
        mujoco.mj_forward(self.model, self.data)
        return self._check()

    def sweep(self, indices, positions):
        # All execution inputs are one-axis excitation. Check fine samples
        # between payloads, including quantized and repeated positions.
        points = [positions[0]]
        for a, b in zip(positions, positions[1:]):
            steps = max(1, int(np.ceil(np.max(np.abs(b-a))/.001)))
            points.extend(a + (b-a)*(index/steps) for index in range(1, steps+1))
        nearest = self.probe_radius, None
        for q in np.unique(points, axis=0):
            self.data.qpos[indices] = q
            mujoco.mj_forward(self.model, self.data)
            found = self._check()
            if found[0] < nearest[0]:
                nearest = found
        return {'min_clearance_lower_bound_m': nearest[0], 'nearest_pair': nearest[1],
                'probe_radius_m': self.probe_radius, 'min_required_m': COLLISION_CLEARANCE_M,
                'max_joint_sample_rad': .001, 'distance_solver': 'native_ccd_with_projected_separation_certificate',
                'external_pairs': len(self.external),
                'nonadjacent_self_pairs': len(self.internal)}


@dataclass
class ReplayRig:
    model: object
    bindings: object
    adapter: DeviceJointAdapter
    command_limits: np.ndarray
    clearance: Clearance
    identity: dict

    def map_positions(self, positions):
        return np.array([self.adapter.real_to_sim(q) for q in positions])

    def preflight(self, real_positions):
        require_margin(real_positions, self.command_limits, 'Follower motor/URDF')
        sim_positions = self.map_positions(real_positions)
        require_margin(sim_positions, self.bindings.limits, 'P2/MuJoCo')
        return self.clearance.sweep(list(self.bindings.q_indices), sim_positions)


def load_rig(project, revision, device_configuration):
    device_configuration = Path(device_configuration).resolve()
    package, inputs = registered_scene(Project(project, read_only=True), revision, engine='mujoco')
    cfg_path = Path(inputs['engine_config'])
    cfg_sha = sha(cfg_path)
    settings = read(cfg_path)
    model_settings = {key: value for key, value in settings.items() if key in ModelConfig.__dataclass_fields__}
    model, binding = build_model(package, ModelConfig(**model_settings))
    if sha(cfg_path) != cfg_sha:
        raise ValueError('MuJoCo engine settings changed during loading')
    precision = (device_configuration.parent / read(device_configuration)['inputs']['calibration_profile']).resolve()
    precision_sha = sha(precision)
    profile = load_profile(precision, expected_sha256=precision_sha, role='follower')
    observer_id, observer = follower_observation(package, profile)
    command_id, command = follower_command(package, observer)
    selection = pipeline_profile(package, device_configuration, configuration=device_configuration)
    if selection is None:
        raise ValueError('System ID requires a Scene or device P2 profile')
    profile_path, _, expected = selection
    p2_sha = expected or sha(profile_path)
    p2 = load_device_profile(profile_path, expected_sha256=p2_sha)
    if (p2['profile_name'] != 'P2' or p2['profile']['scale'] != [1.]*5
            or any(p2['profile']['sag_rad_per_nm'])):
        raise ValueError('Select the active unit-scale, zero-sag P2 device profile for this experiment')
    urdf = execution_urdf(package)
    adapter = DeviceJointAdapter(p2, mujoco_dynamics_urdf(package), binding.world_from_robot_base,
                                 observer.metadata(), gravity_reference=urdf)
    limits = execution_command_bounds(command, {name: row['limits'] for name, row in joint_specs(urdf).items()})
    limits = np.array([limits[name] for name in JOINTS])
    base = package.scene['robot']['bindings']['mujoco']['base_body']
    clearance = Clearance(model, model.body(base).id)
    identity = dict(scene=asdict(package.identity), model_sha256=binding.model_sha256, urdf_sha256=binding.urdf_sha256,
                    engine_config_sha256=cfg_sha, device_profile_name='P2', device_profile_sha256=p2_sha,
                    precision_sha256=precision_sha, device_observation_id=observer_id,
                    device_command_id=command_id)
    return ReplayRig(model, binding, adapter, limits, clearance, identity)


def replay(rig, command_t, commands, feedback_t, q_initial, v_initial):
    """Apply held targets to native position actuators; sample on the log clock."""
    model, bindings = rig.model, rig.bindings
    dt = model.opt.timestep
    targets = rig.map_positions(commands)
    rig.preflight(commands)
    qids, vids = list(bindings.q_indices), list(bindings.v_indices)
    grid = np.arange(int(np.ceil(feedback_t[-1]/dt))+1)*dt
    # Snap an exact physics boundary to its tick within floating-point error.
    command_ticks = np.ceil(np.nextafter(command_t/dt, -np.inf)).astype(int)
    held_indices = np.searchsorted(command_ticks, np.arange(len(grid)-1), side='right')-1
    schedule = targets[held_indices]
    data = mujoco.MjData(model)
    data.qpos[qids] = rig.adapter.real_to_sim(q_initial)
    data.qvel[vids] = v_initial
    data.ctrl[list(bindings.actuator_ids)] = targets[0]
    mujoco.mj_forward(model, data)
    q, v = [data.qpos[qids].copy()], [data.qvel[vids].copy()]
    warnings = [w.number for w in data.warning]
    min_distance = rig.clearance.check_state(data.qpos)[0]
    for index, target in enumerate(schedule, start=1):
        data.ctrl[list(bindings.actuator_ids)] = target
        mujoco.mj_step(model, data)
        if not np.isfinite(data.qpos).all() or not np.isfinite(data.qvel).all() or [w.number for w in data.warning] != warnings:
            raise ValueError('Unstable MuJoCo replay')
        if any(contact.geom1 in rig.clearance.moving or contact.geom2 in rig.clearance.moving for contact in data.contact):
            raise ValueError('Unexpected moving-robot contact during replay')
        if index % bindings.decimation == 0 or index == len(schedule):
            min_distance = min(min_distance, rig.clearance.check_state(data.qpos)[0])
        q.append(data.qpos[qids].copy())
        v.append(data.qvel[vids].copy())
    # Live model samples are reconstructed at feedback timestamps; commands
    # take effect on the first native tick at or after their logged send time.
    measured = np.stack([np.interp(feedback_t, grid, axis) for axis in np.asarray(q).T], axis=1)
    speed = np.stack([np.interp(feedback_t, grid, axis) for axis in np.asarray(v).T], axis=1)
    active_updates = command_ticks < len(schedule)
    dispatch_delay_s = command_ticks[active_updates]*dt-command_t[active_updates]
    return dict(target_rad=targets, q_rad=measured, velocity_rad_s=speed, physics_timestep_s=float(dt),
                replay_min_sampled_clearance_lower_bound_m=min_distance,
                max_command_tick_delay_ms=float(np.max(np.maximum(dispatch_delay_s, 0.))*1000))
