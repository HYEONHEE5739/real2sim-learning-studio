from pathlib import Path

import numpy as np

from robot_learning_workbench.data import curation
from robot_learning_workbench.data.native import Catalog, DatasetIdentity, NativeRun
from test_native_dataset import episode
from test_lerobot_dataset import _millisecond_video


def test_recorded_quality_reports_clock_nonfinite_and_saturation_without_writes(tmp_path):
    import torch
    from robot_learning_workbench.data.validation import validate_dataset

    path = tmp_path / 'dataset'
    execution = {'stage': 'source', 'engine': 'mujoco', 'recording': {'fps': 30, 'units': 'model_rad'}}
    with NativeRun(path, execution) as run:
        segment = run.segment('fixture')
        ep = episode(5)
        ep.data['obs']['timestamp'] = torch.tensor([0., 1/30, 1/30, 3/30, 4/30])
        ep.data['obs']['policy'] = {'joint_pos': torch.zeros(5, 6)}
        ep.data['obs']['policy']['joint_pos'][-1, 0] = float('nan')
        ep.data['joint_targets'] = torch.tensor([[0.]*6, [0.]*6, [0.]*6, [1.]*6, [1.]*6])
        ep.data['commands'] = {'saturation_mask': torch.tensor([[False]*6]*4 + [[True] + [False]*5])}
        segment.write_episode(ep, episode_id='e0')
        segment.commit()
    original = {p: p.read_bytes() for p in path.rglob('*') if p.is_file()}
    report = validate_dataset(path)
    row = report['episodes'][0]
    assert row['clock']['duplicates'] == row['clock']['estimated_missing'] == 1
    assert row['nonfinite']['obs/policy/joint_pos'] == 1
    assert row['saturation']['saturated_frames'] == 1
    assert row['timing_coverage']['missing_views'] == ['side', 'wrist']
    assert report['summary']['episode_length_frames']['min'] == 5
    assert original == {p: p.read_bytes() for p in path.rglob('*') if p.is_file()}


def test_lerobot_original_frame_indices_are_used_for_drops_and_duplicates(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.data import validation

    values = {'timestamp': np.arange(4) / 30, 'source.timestamp': np.array([0., 1/30, 1/30, 4/30]),
              'source.frame_index': np.array([0, 1, 1, 4]), 'observation.state': np.zeros((4, 6)),
              'action': np.zeros((4, 6))}
    ep = SimpleNamespace(format='lerobot', episode_id='e0', selection_id=None, start=0, stop=None,
                         num_frames=4, metadata={}, media={})
    dataset = Catalog(Path(tmp_path), DatasetIdentity('fixture', '0'*64), (ep,),
                      {'recording': {'fps': 30, 'units': 'model_rad'}}, kind='lerobot')
    monkeypatch.setattr(curation, '_catalog', lambda source: dataset)

    def chunks(episode, name, size, official, **kwargs):
        if name not in values:
            raise validation.DataError('CURATION_FIELD_MISSING', name, 'test fixture field is not recorded')
        yield values[name]

    monkeypatch.setattr(validation, '_chunks', chunks)
    row = validation.validate_dataset(dataset)['episodes'][0]
    assert row['clock']['frame_indices'] == 'source.frame_index'
    assert row['clock']['estimated_missing'] == 2
    assert row['clock']['duplicates'] == 1


def test_video_skew_uses_original_joint_clock_and_reports_additional_camera(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.data import validation

    info = _millisecond_video(tmp_path / 'overhead.mp4', [0, 33, 67])
    values = {'timestamp': np.arange(3) / 30, 'source.timestamp': np.array([12., 12.05, 12.1]),
              'observation.state': np.zeros((3, 6)), 'action': np.zeros((3, 6))}
    ep = SimpleNamespace(format='lerobot', episode_id='e0', selection_id=None, start=0, stop=None,
                         num_frames=3, metadata={}, media={'overhead': info})
    dataset = Catalog(tmp_path, DatasetIdentity('fixture', '0'*64), (ep,), {'recording': {'fps': 30}}, kind='lerobot')
    monkeypatch.setattr(curation, '_catalog', lambda source: dataset)
    monkeypatch.setattr(validation, '_read', lambda episode, name, official, group: values.get(name))

    row = validation.validate_dataset(dataset)['episodes'][0]['timing_coverage']
    assert row['missing_views'] == ['side', 'wrist']
    video = row['cameras']['overhead']['video']
    assert video['off_grid_frames'] == video['missing_frames'] == 0
    np.testing.assert_allclose(video['video_to_joint_clock_skew_ms']['max'], 33.)
