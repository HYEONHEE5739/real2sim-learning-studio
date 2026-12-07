"""Offline regressions for Isaac observation and episode boundaries."""
import sys
from types import SimpleNamespace as NS

import numpy as np
import pytest
import torch

from robot_learning_workbench.engines.isaac import annotation, mdp, state
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.tasks.pick_place import PlacementGeometry, placement_details


def sample_env(count=4, device='cpu'):
    class Scene(dict):
        def __getitem__(self, key):
            if key.startswith('camera_'):
                self.camera_reads.append(key)
            return super().__getitem__(key)

    pose = torch.zeros((count, 7), device=device)
    pose[:, 0] = torch.arange(count, device=device)*2
    pose[:, 3] = 1
    robot = NS(joint_names=list(reversed(JOINTS)), body_names=['tool0'], data=NS(
        root_pose_w=pose, body_link_pose_w=pose[:, None, :],
        joint_pos=torch.arange(count*6,device=device,dtype=torch.float32).reshape(count,6),
        joint_vel=torch.zeros((count,6),device=device),
    ))
    cube_pose = pose.clone()
    cube_pose[:, 2] = .01
    cube = NS(data=NS(root_pose_w=cube_pose, root_pos_w=cube_pose[:, :3],
                      root_quat_w=cube_pose[:, 3:], root_lin_vel_w=torch.zeros((count,3),device=device)))
    target = NS(data=NS(root_pose_w=pose, root_pos_w=pose[:, :3],
                        root_quat_w=pose[:, 3:], root_lin_vel_w=torch.zeros((count,3),device=device)))
    camera = NS(data=NS(pos_w=pose[:, :3], quat_w_ros=pose[:,3:],
                        intrinsic_matrices=torch.eye(3,device=device).expand(count,-1,-1),
                        output={'rgb':torch.full((count,480,640,4),37,device=device,dtype=torch.uint8)}))
    scene = Scene(robot=robot, cube=cube, cup=target, camera_side=camera, camera_wrist=camera)
    scene.rigid_objects = dict(cube=cube, cup=target)
    scene.camera_reads = []
    return NS(num_envs=count, device=device, step_dt=1/30, scene=scene,
              cfg=NS(workbench_joint_order=JOINTS, workbench_active_objects=('cube',)))


@pytest.mark.parametrize('phase', ['episode_start', 'post_step', 'episode_end'])
def test_non_recording_phase_does_not_touch_camera(phase):
    env = sample_env()
    sample = state.read_sample(env, 2, phase, 0)
    assert not env.scene.camera_reads and sample['cameras'] == {}
    assert sample['joint_positions'].tolist() == [17.,16.,15.,14.,13.,12.]
    assert sample['object_poses']['cube'][2,3] == np.float64(np.float32(.01))
    pre = state.read_sample(env, 2, 'pre_step', 0)
    assert pre['cameras']['wrist']['rgb'].shape == (480,640,3)
    assert np.all(pre['cameras']['side']['rgb'] == 37)
    env.scene['camera_side'].data.output['rgb'].zero_()
    assert np.all(pre['cameras']['side']['rgb'] == 37)
    assert np.count_nonzero(state.read_sample(env, 2, phase, 0, include_cameras=True)['cameras']['side']['rgb']) == 0


def test_placement_only_transforms_selected_environment_once(monkeypatch):
    env = sample_env()
    sizes = []
    def subtract(target_pos, target_quat, object_pos, object_quat):
        sizes.append(len(target_pos))
        return object_pos-target_pos, object_quat

    def identity(quat, points):
        assert len(quat) == len(points) == 8
        return points

    monkeypatch.setitem(sys.modules, 'isaaclab.utils.math', NS(
        subtract_frame_transforms=subtract, quat_apply=identity))
    binding = NS(requires=('placement_points',), params=NS(object='cube', target='cup'))
    plan = NS(function_bindings={'success':binding, 'metrics':binding}, scene=NS(scene={
        'objects':{'cube':{'task_geometry':{'dimensions_m':(.02,.04,.06)}}}}))
    row = annotation.task_sample(env, plan, 'post_step', 0, 'ep', {}, env_index=2)
    assert sizes == [1]
    expected = torch.tensor([[x,y,z] for x in (-.01,.01) for y in (-.02,.02) for z in (-.03,.03)])
    expected[:,2] += torch.tensor(.01)
    assert torch.equal(row['placement_points']['cube']['points'], expected)
    assert torch.equal(row['linear_velocities']['cube'], torch.zeros(3))


def test_hot_predicates_use_one_host_decision_and_reject_nonfinite(monkeypatch):
    origin = torch.Tensor.__bool__
    decisions = []
    def boolean(value):
        decisions.append(value)
        return origin(value)
    monkeypatch.setattr(torch.Tensor, '__bool__', boolean)
    tensors = NS(root_state_w=torch.zeros((4,13)),joint_pos=torch.zeros((4,6)),joint_vel=torch.zeros((4,6)))
    env = NS(scene=NS(articulations={'robot':NS(data=tensors)}, rigid_objects={
        'cube':NS(data=NS(root_state_w=torch.zeros((4,13))))}))
    mdp.validate_post_state(env)
    assert len(decisions) == 1
    tensors.joint_vel[2,2] = float('nan')
    with pytest.raises(RuntimeError, match='effect unknown'):
        mdp.validate_post_state(env)
    decisions.clear()
    profile = PlacementGeometry((.02,)*3,(.08,)*3,.003, radial_sections_m=((-0.03,.035,.04),(0.04,.037,.042)))
    points = torch.zeros((8,3))
    assert placement_details(points, torch.zeros(3), profile)['success']
    assert len(decisions) <= 1


@pytest.mark.parametrize('reset_first', [True, False])
def test_relative_restore_writes_same_boundary_to_one_slot(reset_first):
    calls = []
    env = sample_env(2)
    env.scene.env_origins = torch.tensor([[0., 0., 0.], [2., 0., 0.]])
    env.cfg.workbench_inputs = {'profile': {'robot_base': {'T_world': np.eye(4)}}}
    env.physics_dt = 1 / 240
    env.reset = lambda *, env_ids: calls.append(('reset', env_ids.tolist()))
    env.sim = NS(forward=lambda: calls.append('forward'))
    env.scene.write_data_to_sim = lambda: calls.append('write')
    env.scene.update = lambda dt: calls.append(('update', dt))
    env.observation_manager = NS(compute=lambda: calls.append('observe'))
    robot = env.scene['robot']
    robot.data.soft_joint_pos_limits = torch.tensor([[[-2., 2.]] * 6] * 2)
    def write_joints(q, qd, *, joint_ids, env_ids):
        robot.data.joint_pos[env_ids[:, None], joint_ids] = q
        robot.data.joint_vel[env_ids[:, None], joint_ids] = qd
    robot.write_joint_state_to_sim = write_joints
    robot.set_joint_position_target = lambda q, **_: calls.append(('target', q.tolist()))
    initial = {'articulation': {'robot': {
        'root_pose': [[0., 0., 0., 1., 0., 0., 0.]], 'root_velocity': [[0.] * 6],
        'joint_position': [[0., .25, .5, .75, 1., 1.25]], 'joint_velocity': [[0.] * 6],
    }}, 'rigid_object': {}}
    for name, obj in env.scene.rigid_objects.items():
        obj.write_root_pose_to_sim = lambda pose, *, env_ids, obj=obj: obj.data.root_pose_w.index_copy_(0, env_ids, pose)
        obj.write_root_velocity_to_sim = lambda velocity, *, env_ids: None
        initial['rigid_object'][name] = {'root_pose': [[.125, 0., .25, 1., 0., 0., 0.]], 'root_velocity': [[0.] * 6]}

    if not reset_first:
        env.reset(env_ids=torch.tensor([1]))
    state.restore_episode(env, [1], initial, is_relative=True, reset_first=reset_first)

    assert calls == [('reset', [1]), ('target', initial['articulation']['robot']['joint_position']),
                     'write', 'forward', ('update', env.physics_dt), 'observe']
    assert robot.data.joint_pos.tolist() == [[0., 1., 2., 3., 4., 5.], [1.25, 1., .75, .5, .25, 0.]]
    torch.testing.assert_close(env.scene['cube'].data.root_pose_w[:, :3], torch.tensor([[0., 0., .01], [2.125, 0., .25]]))
