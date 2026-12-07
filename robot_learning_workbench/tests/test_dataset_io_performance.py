from dataclasses import replace

import numpy as np
import pytest

from robot_learning_workbench import run as worker
from robot_learning_workbench.data import curation, native, publication, quality, review, validation
from test_native_dataset import episode, execution


def test_owned_publication_reuses_commits_with_canonical_identity(tmp_path, monkeypatch):
    event_dir = tmp_path / 'worker'
    event_dir.mkdir()
    (event_dir / 'run.json').write_text('{}')
    state = {'seq': 0, 'context': {}}
    observed = []
    opens = []
    real_open = native.h5py.File

    def file(path, *args, **kwargs):
        if '/segments/' in str(path):
            opens.append(path.parent.name)
        return real_open(path, *args, **kwargs)

    def events(event):
        worker._stage_event(event_dir, state, event)
        observed.append(event['payload']['dataset_identity']['metadata_sha256'])

    with native.NativeRun(tmp_path / 'native', execution('simulation_evaluation')) as owner:
        segments = [owner.segment(f'ep-{i}') for i in range(4)]
        claims = [owner.claim_attempt(segment) for segment in segments]
        for ordinal in (1, 0, 2, 3):
            with monkeypatch.context() as patch:
                patch.setattr(native.h5py, 'File', file)
                summary = publication.publish_attempt(
                    owner, segments[ordinal], claims[ordinal], episode(), {},
                    {'category': 'max_steps', 'success': False}, events)
            catalog = native.load_catalog(owner.root)
            assert observed[-1] == catalog.identity.metadata_sha256
            assert summary['completed_episodes'] == summary['failures'] == len(observed)
        assert [ep.episode_id for ep in catalog.episodes] == [f'evaluation-{i}' for i in range(1, 5)]
    assert opens == ['00000001-ep-1']


def test_resumed_publication_revalidates_unknown_events(tmp_path):
    config = execution('source')
    config['task_code'] = {'placement.py': 'b'*64}
    with native.NativeRun(tmp_path / 'dataset', config) as owner:
        segment = owner.segment('old')
        claim = owner.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='old')
        segment.record_attempt(claim, status='success', episode_id='old')
        segment.commit()
    with native.NativeRun(owner.root, config, append=True) as resumed:
        segment = resumed.segment('new')
        claim = resumed.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='new')
        segment.record_attempt(claim, status='success', episode_id='new')
        segment.commit()
        events = []
        publication.publish_event(resumed, 'new', events.append)
        full = native.load_catalog(owner.root)
        assert events[0]['payload']['dataset_identity']['metadata_sha256'] == full.identity.metadata_sha256
        # Plain protocol input cannot use writer-local proof. An old segment
        # disappearing after the event was sent changes the verified identity.
        import shutil
        shutil.rmtree(full.episodes[0].file.parent)
        event_dir = tmp_path / 'worker'
        event_dir.mkdir()
        (event_dir / 'run.json').write_text('{}')
        with pytest.raises(native.DataError, match='metadata identity changed'):
            worker._stage_event(event_dir, {'seq': 0, 'context': {}}, dict(events[0]))


@pytest.mark.parametrize('initial_pts', [0, 3])
def test_late_video_window_preserves_the_index_and_uses_seek_on_bound_clock(tmp_path, initial_pts):
    import av
    from lerobot.datasets.compute_stats import sample_indices, auto_downsample_height_width, get_feature_stats
    from robot_learning_workbench.data.lerobot import _video_window

    path = tmp_path / 'shard.mp4'
    with av.open(path, 'w') as output:
        stream = output.add_stream('libx264', rate=30)
        stream.width, stream.height, stream.pix_fmt = 64, 48, 'yuv420p'
        stream.options = {'g': '12', 'sc_threshold': '0'}
        for index in range(180):
            rgb = np.full((48, 64, 3), index, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format='rgb24')
            frame.pts = index + initial_pts
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    with av.open(path) as source:
        frames = list(source.decode(video=0))
    window = 132 if initial_pts == 0 else 132 + initial_pts
    indices = [window - initial_pts + i for i in sample_indices(8)]
    pixels = [auto_downsample_height_width(frames[i].to_ndarray(format='rgb24').transpose(2, 0, 1)) for i in indices]
    expected = get_feature_stats(np.stack(pixels), axis=(0, 2, 3), keepdims=True)
    decoded = []
    offset, start_frame = (4., 12) if initial_pts == 0 else (0., 132)
    start, stop, stats = _video_window(dict(path=path, fps=30, shape=[48, 64, 3], from_timestamp=offset),
                                       start_frame, start_frame + 8, checkpoint=lambda: decoded.append(1))
    assert (start, stop) == pytest.approx((window / 30, (window + 8) / 30))
    for key, value in expected.items():
        np.testing.assert_array_equal(stats[key], value if key == 'count' else np.squeeze(value / 255., axis=0))
    assert len(decoded) <= 20 if initial_pts == 0 else len(decoded) == 140


@pytest.mark.parametrize('operation', ['quality', 'review', 'validation'])
def test_trimmed_analysis_reuses_one_hdf5_handle(tmp_path, monkeypatch, operation):
    with native.NativeRun(tmp_path / 'native', execution()) as owner:
        segment = owner.segment('one')
        segment.write_episode(episode(8), episode_id='original')
        segment.commit()
    catalog = native.load_catalog(owner.root)
    ep = replace(catalog.episodes[0], start=2, stop=7)
    catalog = replace(catalog, episodes=(ep,))
    monkeypatch.setattr(review, 'load_catalog', lambda _: catalog)
    monkeypatch.setattr(curation, '_catalog', lambda _: catalog)
    original = native.h5py.File
    opened = []

    def file(*args, **kwargs):
        handle = original(*args, **kwargs)
        opened.append(handle)
        return handle

    monkeypatch.setattr(native.h5py, 'File', file)
    if operation == 'quality':
        result = quality.episode_quality(catalog, ep, {})
        assert result['duration'] == pytest.approx(5 / 30)
    elif operation == 'review':
        with review.EpisodeReview(catalog.root, 'original') as reader:
            info = reader.info()
            assert info['plot']['original_range'] == [2, 7]
            assert reader.frame(0)['original_frame'] == 2
    else:
        assert validation.validate_dataset(catalog, inspect_video=False)['episodes'][0]['frames'] == 5
    assert len(opened) == 1
    assert not opened[0].id.valid


@pytest.mark.parametrize('dtype', [np.float32, np.float64])
def test_motion_metrics_match_framewise_reference_across_chunk_boundaries(tmp_path, dtype):
    import torch

    frames = 4300
    rng = np.random.default_rng(41)
    times = np.cumsum(rng.uniform(.025, .047, frames))
    targets = (2e-4*rng.normal(size=(frames, 6))).astype(dtype)
    positions = np.cumsum(rng.normal(0., 4e-5, (frames, 3)), axis=0).astype(dtype)
    poses = np.repeat(np.eye(4, dtype=dtype)[None], frames, axis=0)
    poses[:, :3, 3] = positions
    sample = episode(frames)
    sample.data['joint_targets'] = torch.from_numpy(targets)
    sample.data['obs']['timestamp'] = torch.from_numpy(times[:, None])
    sample.data['obs']['datagen_info'] = {
        'eef_pose': {'tool0': torch.from_numpy(poses)}, 'object_pose': {'cube_red': torch.from_numpy(poses)}}
    config = execution('source')
    config['recording'].update(pose_frame='robot_base', units='m_rad_s')
    with native.NativeRun(tmp_path / 'native', config) as owner:
        segment = owner.segment('curve')
        segment.write_episode(sample, episode_id='curve')
        segment.commit()
    catalog = native.load_catalog(owner.root)
    first, stop = 7, 4231
    ep = replace(catalog.episodes[0], start=first, stop=stop)
    old_velocity = None
    acceleration = np.zeros(6)
    idle = cmd_idle = 0
    distance = 0.
    for index in range(first+1, stop):
        dt = float(times[index] - times[index-1])
        velocity = (targets[index] - targets[index-1]) / dt
        if old_velocity is not None:
            acceleration += ((velocity - old_velocity) / dt)**2
        old_velocity = velocity
        step = np.linalg.norm(positions[index] - positions[index-1])
        cmd_idle += np.max(np.abs(velocity)) < np.deg2rad(1)
        idle += step / dt < .002
        distance += float(step)
    result = quality.episode_quality(catalog, ep, {})
    intervals = stop-first-1
    assert result['command_stop_fraction'] == cmd_idle / intervals
    assert result['stop_fraction'] == idle / intervals
    assert result['jitter'] == pytest.approx(np.sqrt(acceleration[:5].mean() / (intervals-1)), rel=1e-12)
    assert result['gripper_jitter'] == pytest.approx(np.sqrt(acceleration[5] / (intervals-1)), rel=1e-12)
    assert result['target_movement_m'] == pytest.approx(distance, rel=2e-8)
    assert result['lift_height_m'] == float(positions[first:stop, 2].max()) - float(positions[first, 2])
    assert result['initial_objects']['cube_red'] == positions[0].tolist()
