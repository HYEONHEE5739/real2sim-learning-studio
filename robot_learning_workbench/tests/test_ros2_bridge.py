"""Phase 4 wire contract and recorded clock validation without ROS imports."""
from pathlib import Path
import json
import os
import shutil
import sqlite3
import subprocess
from dataclasses import asdict
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import sys
from types import SimpleNamespace

import numpy as np
import pytest

BRIDGE = Path(__file__).resolve().parents[2] / 'adapters/ros2'


@pytest.fixture
def contract(monkeypatch):
    monkeypatch.syspath_prepend(str(BRIDGE))
    import contract
    return contract


def test_package_export_uses_its_own_contract(monkeypatch):
    from importlib import import_module

    monkeypatch.syspath_prepend(str(BRIDGE.parents[1]))
    monkeypatch.setitem(sys.modules, 'contract', SimpleNamespace())
    package = import_module('adapters.ros2')
    assert package.__name__ == 'adapters.ros2'
    exported = import_module('adapters.ros2.export_episode')
    bundled = import_module('adapters.ros2.contract')
    assert exported.recorded_times is bundled.recorded_times


def test_source_clock_preserves_measured_skew_and_marks_unavailable(contract):
    rows = contract.recorded_times(
        [100.0, 100.033, 100.073],
        {'side': [100.006, None, 100.074], 'wrist': [99.994, 100.029, 100.068]})
    assert rows[0]['camera_ns']['side'] - rows[0]['joint_ns'] == 6_000_000
    assert rows[0]['camera_ns']['wrist'] - rows[0]['joint_ns'] == -6_000_000
    assert rows[1]['camera_ns']['side'] is None
    assert rows[-1]['joint_ns'] - rows[0]['joint_ns'] == 73_000_000


def test_round_trip_metrics_report_missing_wrong_stamps_and_skew(contract):
    rows = contract.recorded_times([0., .04, .08], {'side': [.002, .044, .081], 'wrist': [0., .04, .08]})
    observed = [(0, rows[0]['camera_ns']['side']), (2, rows[2]['camera_ns']['side'] + 10_000_000)]
    report = contract.timing_report(rows, 'side', observed, tolerance_ns=5_000_000)
    assert report['missing_frames'] == 1
    assert report['missing_rate'] == pytest.approx(1/3)
    assert report['stamp_mismatches'] == 1
    assert report['out_of_tolerance'] == 1
    assert report['max_abs_skew_ms'] == 11.0


def test_rejects_nonfinite_or_nonmonotonic_recorded_clocks(contract):
    for stamps in ([0., 0.], [0., float('nan')]):
        with pytest.raises(ValueError, match='Finite|increasing'):
            contract.recorded_times(stamps, {})


def test_camera_info_grid_matches_the_recorded_pixel_source(contract, monkeypatch):
    import numpy as np
    import export_episode

    raw = [[678.46, 0., 319.5], [0., 678.46, 239.5], [0., 0., 1.]]
    rect = [[720.23, 0., 319.5], [0., 720.23, 239.5], [0., 0., 1.]]
    distortion = [.20033, 0., 0., 0., 0.]
    grid = {'raw_K': raw, 'newCameraMatrix': rect, 'raw_distortion': distortion}
    monkeypatch.setattr(export_episode, 'package_rectification', lambda _: {'side': grid})
    frame = lambda parent: {'parent': parent, 'state': 'reference', 'T_parent_from_frame': np.eye(4)}
    frames = {'world': frame(None), 'robot_base': frame('world'),
              'side': frame('world'), 'robot_link_wrist': frame('robot_base'), 'wrist': frame('robot_link_wrist')}
    scene_cameras = {name: dict(K=rect, distortion=[0.]*5, resolution=[640, 480], frame_id=name,
                               convention='x_right_y_down_z_forward') for name in ('side', 'wrist')}
    package = SimpleNamespace(scene={'frames': frames, 'cameras': scene_cameras})
    real, _ = export_episode.camera_layout(package, real=True)
    sim, _ = export_episode.camera_layout(package, real=False)
    assert real['side']['k'][0] == 678.46 and real['side']['d'] == distortion
    assert real['side']['p'][0] == sim['side']['k'][0] == 720.23
    assert sim['side']['d'] == [0.]*5
    assert sim['side']['source_raw_k'] == raw


def test_ros_export_rejects_lerobot_before_reading_scene(contract, monkeypatch, tmp_path):
    import export_episode
    from robot_learning_workbench.data import review
    from robot_learning_workbench.data.native import NativeEpisode

    dataset = tmp_path / 'lerobot'
    ep = NativeEpisode('episode-0', dataset / 'data.parquet', '', 2, {}, {}, dataset, format='lerobot')
    catalog = SimpleNamespace(episodes=[ep], execution={'scene_identity': {
        'scene_id': 'fixture', 'revision': 'v1'}})
    monkeypatch.setattr(review, 'load_catalog', lambda _: catalog)
    monkeypatch.setattr(review, '_chunks', lambda *_, **__: (values for values in (np.array([0., .04]),)))
    scene = tmp_path / 'scene' / 'scene.json'
    loaded = []

    def load_scene(path, **kwargs):
        loaded.append(path)
        return SimpleNamespace(root=scene.parent)

    monkeypatch.setattr(export_episode, 'load_scene', load_scene)
    output = tmp_path / 'ros2'
    with pytest.raises(ValueError, match='Native HDF5'):
        export_episode.export_episode(dataset, ep.episode_id, scene, output)
    assert not loaded and not output.exists()


def _ros_episode(contract, monkeypatch, tmp_path, *, enabled, has_policy):
    import h5py
    import export_episode
    from robot_learning_workbench.data import review
    from robot_learning_workbench.data.native import DatasetIdentity, NativeEpisode
    from scene_contract.package import SceneIdentity

    dataset = tmp_path / 'recording'
    dataset.mkdir()
    native = dataset / 'episodes.hdf5'
    measured = np.array([[.02, .03, 0., 0., 0., 0.], [.03, .04, 0., 0., 0., 0.]])
    corrected = measured + [0., .0663, 0., 0., .010, 0.]
    times = np.array([0., .04])
    state_key = 'obs/policy/joint_pos'
    with h5py.File(native, 'w') as file:
        group = file.create_group('data/demo_0')
        group[state_key] = measured
        if has_policy:
            group['obs/evaluation/policy_observation_rad'] = corrected
        group['joint_targets'] = corrected
        group['obs/timestamp'] = times

    root = tmp_path / 'scene'
    root.mkdir()
    urdf = root / 'robot.urdf'
    links = ['robot_base', *(f'link_{i}' for i in range(1, 7)), 'tool0']
    urdf.write_text('<robot name="fixture">' + ''.join(f'<link name="{link}"/>' for link in links) + ''.join(
        f'<joint name="{name}" type="revolute"><parent link="{links[i]}"/><child link="{links[i+1]}"/>'
        '<origin xyz="0.1 0 0"/><axis xyz="0 0 1"/></joint>'
        for i, name in enumerate(contract.JOINTS)
    ) + '<joint name="tip" type="fixed"><parent link="link_6"/><child link="tool0"/>'
        '<origin xyz="0.1 0 0"/></joint></robot>')
    from robot_learning_workbench.data.control_contract import kinematic_model
    identity = SceneIdentity('fixture', 'v1')
    cameras = {
        name: {'K': np.eye(3).tolist(), 'distortion': [0.] * 5, 'resolution': [1, 1], 'frame_id': name,
               'convention': 'x_right_y_down_z_forward'} for name in contract.CAMERAS}
    frames = {
        name: {'parent': parent, 'state': 'reference', 'T_parent_from_frame': np.eye(4).tolist()}
        for name, parent in {'world': None, 'robot_base': 'world', 'side': 'world',
                             'robot_link_link_5': 'robot_base', 'wrist': 'robot_link_link_5'}.items()}
    package = SimpleNamespace(
        root=root, identity=identity, calibration={'records': {}},
        files=[SimpleNamespace(path=urdf.name)],
        scene={'robot': {'joint_order': contract.JOINTS, 'asset_path': urdf.name}, 'frames': frames, 'cameras': cameras})
    media = {name: {'fps': 25} for name in contract.CAMERAS}
    metadata = {}
    if enabled is not None:
        metadata['joint_correction'] = {
            'enabled': enabled, 'source': 'scene', 'coefficients': {'offset_rad': [0., .0663, 0., 0., .010]}}
    ep = NativeEpisode('episode-0', native, 'demo_0', 2, metadata, media, dataset)
    catalog = SimpleNamespace(
        episodes=[ep], identity=DatasetIdentity('real'),
        execution={'engine': 'real', 'stage': 'real_evaluation', 'scene_identity': asdict(identity),
                   'robot_model': kinematic_model(urdf), 'recording': {'joint_order': contract.JOINTS, 'units': 'model_rad'}})
    monkeypatch.setattr(review, 'load_catalog', lambda _: catalog)
    monkeypatch.setattr(review, '_chunks', lambda *_, **__: (values for values in (times,)))
    monkeypatch.setattr(review, '_video_frames', lambda ep, camera, start, stop: (
        (index, times[index], np.zeros((1, 1, 3), dtype=np.uint8)) for index in range(start, stop)))
    monkeypatch.setattr(export_episode, 'load_scene', lambda *_a, **_kw: package)
    monkeypatch.setattr(export_episode, 'package_rectification', lambda _: {})
    return catalog, root, measured, corrected, state_key


def test_ros_export_checks_recorded_kinematics_before_writing(contract, monkeypatch, tmp_path):
    import export_episode

    catalog, root, *_ = _ros_episode(contract, monkeypatch, tmp_path, enabled=False, has_policy=False)
    episode, = catalog.episodes
    catalog.execution['robot_model'][contract.JOINTS[0]]['axis']['xyz'][0] = 1.
    output = tmp_path/'ros2'
    with pytest.raises(ValueError, match='kinematics'):
        export_episode.export_episode(episode.source_root, episode.episode_id, root/'scene.json', output)
    assert not output.exists()


@pytest.mark.parametrize('trace', ['disabled', 'device', 'execution', 'unknown'])
def test_sim_ros_export_preserves_recorded_correction_without_reapplication(contract, monkeypatch, tmp_path, trace):
    import export_episode

    catalog, root, measured, _, state_key = _ros_episode(
        contract, monkeypatch, tmp_path, enabled=None, has_policy=False)
    ep, = catalog.episodes
    catalog.execution.update(engine='mujoco', stage='source')
    coefficients = {'offset_rad': [.01, .02, 0., 0., 0.]}
    if trace == 'device':
        ep.metadata['joint_correction'] = dict(enabled=True, source='device', coefficients=coefficients)
    elif trace == 'disabled':
        ep.metadata['joint_correction'] = dict(enabled=False, reason='disabled')
    elif trace == 'execution':
        catalog.execution['execution_basis'] = {'correction': coefficients}
    output = tmp_path / 'ros2'
    export_episode.export_episode(ep.source_root, ep.episode_id, root / 'scene.json', output)
    header = json.loads((output / 'episode.json').read_text())
    assert header['joint_space'] == 'sim_model_rad' and header['joint_source'] == state_key
    expected = (dict(enabled=True, source='execution', coefficients=coefficients)
                if trace == 'execution' else ep.metadata.get('joint_correction'))
    assert header['source']['joint_correction'] == expected
    np.testing.assert_allclose([row['q_rad'] for row in header['rows']], measured)


@pytest.mark.parametrize(('enabled', 'has_policy'), [(True, True), (False, True), (None, True), (True, False)])
def test_real_ros_export_uses_declared_joint_space_for_joints_and_tf(contract, monkeypatch, tmp_path, enabled, has_policy):
    import export_episode
    from real2sim_builder.calibration.geometry import link_transforms

    catalog, root, measured, corrected, state_key = _ros_episode(
        contract, monkeypatch, tmp_path, enabled=enabled, has_policy=has_policy)
    ep, = catalog.episodes
    dataset, urdf = ep.source_root, root / 'robot.urdf'

    output = tmp_path / 'ros2'
    if enabled and not has_policy:
        with pytest.raises(ValueError, match='lacks corrected policy observations'):
            export_episode.export_episode(dataset, ep.episode_id, root / 'scene.json', output)
        assert not output.exists()
        return
    export_episode.export_episode(dataset, ep.episode_id, root / 'scene.json', output)
    header = json.loads((output / 'episode.json').read_text())
    frames = list(map(json.loads, (output / 'frames.jsonl').read_text().splitlines()))
    assert header['joint_space'] == ('sim_model_rad' if enabled else 'real_model_rad')
    assert header['joint_source'] == ('obs/evaluation/policy_observation_rad' if enabled else state_key)
    assert header['source']['joint_correction'] == ep.metadata.get('joint_correction')
    for frame, row, raw, q in zip(frames, header['rows'], measured, corrected if enabled else measured, strict=True):
        assert row['q_rad'] == pytest.approx(q)
        if enabled:
            assert row['q_measured_rad'] == pytest.approx(raw)
        else:
            assert 'q_measured_rad' not in row
        expected = link_transforms(urdf, dict(zip(contract.JOINTS, q, strict=True)))
        raw_poses = link_transforms(urdf, dict(zip(contract.JOINTS, raw, strict=True)))
        if enabled:
            assert np.linalg.norm(expected['tool0'][:3, 3] - raw_poses['tool0'][:3, 3]) > .01
        eef = next(edge for edge in frame['tf'] if edge['child'] == 'eef')
        wrist = next(edge for edge in frame['tf'] if edge['child'] == 'wrist_camera_optical_frame')
        assert eef['xyz_m'] == pytest.approx(expected['tool0'][:3, 3])
        assert wrist['xyz_m'] == pytest.approx(np.linalg.solve(expected['tool0'], expected['link_5'])[:3, 3])


@pytest.mark.parametrize('boundary_stamps', [False, True])
def test_system_ros2_bag_round_trip_and_deleted_image_detection(contract, tmp_path, boundary_stamps):
    # ROS is optional for Workbench tests. Verify it in its own interpreter.
    system_python = Path('/usr/bin/python3')
    setup = Path('/opt/ros/humble/setup.bash')
    if not system_python.is_file() or not setup.is_file():
        pytest.skip('System ROS 2 Humble unavailable')
    env = {key: value for key, value in os.environ.items() if key not in ('PYTHONPATH', 'PYTHONHOME', 'LD_LIBRARY_PATH')}
    env['ROS_LOG_DIR'] = str(tmp_path/'ros-logs')
    def cli(*arguments):
        return subprocess.run(['bash', '-c', 'source "$1"; shift; exec /usr/bin/python3 -B "$@"',
                               'ros2', str(setup), str(BRIDGE/'rosbag_bridge.py'), *map(str, arguments)],
                              env=env, capture_output=True, text=True, timeout=20)

    bundle = tmp_path/'bridge'
    bundle.mkdir()
    pixels = b'\x0a\x1b\x2c'
    clock = contract.recorded_times([0., .04], {'side': [.004, .044], 'wrist': [0., .04]})
    if boundary_stamps:
        # Versioned indexes allow zero and missing camera stamps independently.
        clock = [dict(joint_ns=4_000_000, camera_ns={'side': 0, 'wrist': 4_000_000}),
                 dict(joint_ns=44_000_000, camera_ns={'side': None, 'wrist': 44_000_000})]
    def edge(parent, child):
        return dict(parent=parent, child=child, xyz_m=[0., 0., 0.], quat_xyzw=[0., 0., 0., 1.])
    description = b'<robot name="fixture"><link name="robot_base"/></robot>'
    static = [edge('world', 'robot_base'), edge('world', 'side_camera_optical_frame')]
    dynamic = [edge('robot_base', 'eef'), edge('eef', 'wrist_camera_optical_frame')]
    cameras = {name: dict(width=1, height=1, frame_id=f'{name}_camera_optical_frame', encoding='rgb8',
                          k=[1.,0.,0.,0.,1.,0.,0.,0.,1.], d=[0.]*5, p=[1.,0.,0.,0.,0.,1.,0.,0.,0.,0.,1.,0.],
                          distortion_model='plumb_bob') for name in contract.CAMERAS}
    for i, row in enumerate(clock):
        row.update(q_rad=[i*.01]*6, image_sha256=dict.fromkeys(contract.CAMERAS, sha256(pixels).hexdigest()),
                   dynamic_tf_sha256=contract.transform_digest(dynamic))
    for name in contract.CAMERAS:
        (bundle/name).mkdir()
        for i in range(2):
            (bundle/name/f'{i:08}.rgb').write_bytes(pixels)
    (bundle/'robot.urdf').write_bytes(description)
    (bundle/'frames.jsonl').write_text(''.join(json.dumps({'index': i, 'tf': dynamic})+'\n' for i in range(2)))
    index = dict(schema=contract.SCHEMA, joint_order=contract.JOINTS, joint_units='rad',
                 static_tf=static, dynamic_edges=[[t['parent'], t['child']] for t in dynamic],
                 robot_description_sha256=sha256(description).hexdigest(),
                 recorded_eef_max_delta_m=None, recorded_eef_max_angle_rad=None,
                 cameras=cameras, rows=clock, source={}, clock={})
    (bundle/'episode.json').write_text(json.dumps(index))
    bag = tmp_path/'recording'
    created = cli('record', bundle, bag)
    assert created.returncode == 0, created.stderr
    checked = cli('verify', bag)
    assert checked.returncode == 0, checked.stderr + checked.stdout
    timing = json.loads(checked.stdout)['timing']['/side/image']
    assert timing['max_abs_skew_ms'] == 4.
    assert timing['median_signed_skew_ms'] == (-4. if boundary_stamps else 4.)
    assert timing['unavailable_source_stamps'] == int(boundary_stamps)
    broken = tmp_path/'missing'
    shutil.copytree(bag, broken)
    with sqlite3.connect(next(broken.glob('*.db3'))) as db:
        db.execute("DELETE FROM messages WHERE id = (SELECT MIN(messages.id) FROM messages "
                   "JOIN topics ON topics.id = messages.topic_id WHERE topics.name = '/side/image')")
    checked = cli('verify', broken)
    assert checked.returncode == 1
    report = json.loads(checked.stdout)
    assert report['timing']['/side/image']['missing_frames'] == 1
    assert report['issues']['image_info_alignment'] == 1


@pytest.fixture
def replay_bridge(contract, monkeypatch):
    # Exercise the actual callback and ownership logic without a DDS graph.
    for name, classes in {
        'builtin_interfaces.msg': ('Time',),
        'geometry_msgs.msg': ('TransformStamped',),
        'rclpy.serialization': ('deserialize_message', 'serialize_message'),
        'sensor_msgs.msg': ('CameraInfo', 'Image', 'JointState'),
        'std_msgs.msg': ('Header', 'String'),
        'tf2_msgs.msg': ('TFMessage',),
        'rosgraph_msgs.msg': ('Clock',),
    }.items():
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**dict.fromkeys(classes, object)))
    ros = SimpleNamespace()
    tf = SimpleNamespace()
    monkeypatch.setitem(sys.modules, 'rclpy', ros)
    monkeypatch.setitem(sys.modules, 'rclpy.qos', SimpleNamespace(
        QoSProfile=lambda **options: options,
        ReliabilityPolicy=SimpleNamespace(BEST_EFFORT=1, RELIABLE=2),
        DurabilityPolicy=SimpleNamespace(TRANSIENT_LOCAL=1, VOLATILE=2),
    ))
    monkeypatch.setitem(sys.modules, 'rclpy.time',
                        SimpleNamespace(Time=SimpleNamespace(from_msg=lambda stamp: stamp)))
    monkeypatch.setitem(sys.modules, 'rosbag2_py', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'tf2_ros', tf)
    spec = spec_from_file_location('workbench_test_rosbag_bridge', BRIDGE/'rosbag_bridge.py')
    bridge = module_from_spec(spec)
    spec.loader.exec_module(bridge)
    monkeypatch.setattr(bridge, 'read_index', lambda _: {'rows': [{}], 'cameras': {}})
    return bridge, ros, tf


@pytest.mark.parametrize('failed', ['create_node', 'buffer', 'destroy_node'])
def test_probe_releases_ros_resources_after_failure(replay_bridge, tmp_path, failed):
    bridge, ros, tf = replay_bridge
    lifecycle = []
    ros.init = lambda: lifecycle.append('init')
    ros.shutdown = lambda: lifecycle.append('shutdown')
    ros.spin_once = lambda *_, **__: None

    def phase(name, value=None):
        lifecycle.append(name)
        if failed == name:
            raise RuntimeError(f'{name} failed')
        return value

    ros.create_node = lambda _: phase('create_node', SimpleNamespace(
        destroy_node=lambda: phase('destroy_node'),
        create_subscription=lambda *_: None,
    ))
    tf.Buffer = lambda: phase('buffer', SimpleNamespace(can_transform=lambda *_: False))
    with pytest.raises(RuntimeError, match=f'{failed} failed'):
        bridge.probe_replay(tmp_path, 0)
    assert lifecycle == (['init', 'create_node', 'shutdown'] if failed == 'create_node' else
                         ['init', 'create_node', 'buffer', 'destroy_node', 'shutdown'])


def test_probe_does_not_accept_or_index_an_empty_tf_message(replay_bridge, tmp_path, monkeypatch):
    bridge, ros, tf = replay_bridge
    monkeypatch.setattr(bridge, 'read_index', lambda _: {'rows': [{}, {}], 'cameras': {}})
    callbacks = {}
    observed_transforms = []
    used_stamps = []
    prior_stamp = object()
    valid = SimpleNamespace(header=SimpleNamespace(stamp=prior_stamp))
    ros.init = ros.shutdown = lambda: None
    ros.create_node = lambda _: SimpleNamespace(
        create_subscription=lambda _, topic, callback, qos: callbacks.update({topic: callback}),
        destroy_node=lambda: None,
    )

    def spin(*_, **__):
        for topic, callback in callbacks.items():
            if topic == '/tf':
                callback(SimpleNamespace(transforms=[valid]))
                callback(SimpleNamespace(transforms=[]))
            elif topic == '/tf_static':
                callback(SimpleNamespace(transforms=[valid]))
            else:
                callback(object())
                if topic not in bridge.STATIC_TOPICS:
                    callback(object())

    ros.spin_once = spin
    tf.Buffer = lambda: SimpleNamespace(
        set_transform=lambda msg, _: observed_transforms.append(msg),
        set_transform_static=lambda *_: None,
        can_transform=lambda _, frame, stamp: used_stamps.append(stamp) or True,
    )
    ticks = iter([0., .1, .1, .1, 2.])
    monkeypatch.setattr(bridge, 'time', SimpleNamespace(monotonic=lambda: next(ticks)))
    report = bridge.probe_replay(tmp_path, 1)
    assert not report['ok']
    assert report['topic_counts']['/tf'] == 2
    assert observed_transforms == [valid]
    assert used_stamps == [prior_stamp, prior_stamp]
