"""Phase 4 wire contract and recorded clock validation without ROS imports."""
from pathlib import Path
import json
import os
import shutil
import sqlite3
import subprocess
from hashlib import sha256
from types import SimpleNamespace

import pytest

BRIDGE = Path(__file__).resolve().parents[2] / 'adapters/ros2'


@pytest.fixture
def contract(monkeypatch):
    monkeypatch.syspath_prepend(str(BRIDGE))
    import contract
    return contract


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


def test_system_ros2_bag_round_trip_and_deleted_image_detection(contract, tmp_path):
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
    assert json.loads(checked.stdout)['timing']['/side/image']['max_abs_skew_ms'] == 4.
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
