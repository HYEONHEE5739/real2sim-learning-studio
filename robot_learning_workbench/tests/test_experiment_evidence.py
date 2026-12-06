from types import SimpleNamespace
import json
from pathlib import Path

import numpy as np
import pytest
import torch


def test_inference_breakdown_separates_action_queue_and_counts_deadline_misses(monkeypatch):
    from robot_learning_workbench.learning import benchmark, policy

    ticks = iter([0, 1, 3, 3, 8, 8, 10, 10, 14, 36,
                  40, 41, 43, 43, 44, 44, 46, 46, 49, 60])
    monkeypatch.setattr(benchmark.time, 'perf_counter_ns', lambda: next(ticks) * 1_000_000)
    stats = benchmark.InferenceBenchmark()
    queue = []
    def select_action(batch):
        if queue:
            return queue.pop()
        queue.append(batch)
        return batch
    model = SimpleNamespace(select_action=select_action, _action_queue=queue)
    batch = torch.arange(6, dtype=torch.float32)[None]
    for _ in range(2):
        frame = stats.frame()
        result = policy.infer(model, lambda x: x, lambda x: x, batch,
                              contract={'joint_order': policy.JOINTS}, timing=frame)
        assert result.tolist() == [list(range(6))]
        with frame.measure('command_delivery'):
            pass
        frame.finish()
    report = stats.summary()
    assert report['latency_ms']['preprocessing']['p50'] == 2
    assert report['latency_ms']['model_forward']['samples'] == 1
    assert report['latency_ms']['model_forward']['max'] == 5
    assert report['latency_ms']['queued_action']['p95'] == 1
    assert report['latency_ms']['postprocessing']['p50'] == 2
    assert report['latency_ms']['command_delivery']['p95'] == pytest.approx(3.95)
    assert report['control_deadline_misses'] == 1
    assert report['peak_vram_mb'] is None


def test_experiment_manifest_tracks_checkpoint_lineage_and_actual_calibration(tmp_path):
    from robot_learning_workbench.learning.experiment import write_experiment_manifest

    dataset_path = tmp_path / 'dataset'
    (dataset_path / 'meta').mkdir(parents=True)
    (dataset_path / 'meta/info.json').write_text('{"codebase_version": "v3.0"}')
    dataset = SimpleNamespace(root=dataset_path, kind='lerobot',
                              identity=SimpleNamespace(dataset_id='dataset', metadata_sha256='a'*64),
                              execution={'scene_identity': {'revision': 'source-revision'},
                                         'effective_joint_profile_sha256': 'b'*64})
    train_dir = tmp_path / 'train'
    checkpoints = []
    for step in (10, 20):
        path = train_dir / 'checkpoints' / str(step)
        path.mkdir(parents=True)
        checkpoints.append({'step': step, 'path': str(path)})
    train_plan = SimpleNamespace(stage='train', engine=None, output_path=train_dir, scene_identity=None,
                                 resolved_inputs={}, input_documents={}, effective_settings={'execution': {}})
    write_experiment_manifest(train_plan, dataset=dataset, training_config={'seed': 37, 'policy': {'type': 'act'}},
                              checkpoints=checkpoints)
    training = json.loads((train_dir / 'experiment_manifest.json').read_text())
    assert training['dataset_version'] == 'v3.0'
    assert training['dataset_sha256'] == 'a'*64
    assert training['scene_revision'] == 'source-revision'
    assert training['calibration_profile']['sha256'] == 'b'*64
    assert training['seed'] == 37
    assert training['previous_checkpoint'] == checkpoints[0]['path']
    assert len(training['git_commit']) == 40 and len(training['config_hash']) == 64

    eval_dir = tmp_path / 'eval'
    eval_dir.mkdir()
    evaluation = SimpleNamespace(stage='real_evaluation', engine=None, output_path=eval_dir,
                                 scene_identity={'revision': 'evaluation-revision'},
                                 resolved_inputs={'policy': {'path': checkpoints[1]['path']}},
                                 input_documents={'policy_config': {'type': 'act'}},
                                 effective_settings={'execution': {'mode': 'observe_only'}})
    record = {'dataset_identity': vars(dataset.identity), 'step': 20}
    write_experiment_manifest(evaluation, policy_record=record,
                              correction={'profile_name': 'P2', 'sha256': 'c'*64, 'enabled': True, 'source': 'scene'})
    result = json.loads((eval_dir / 'experiment_manifest.json').read_text())
    assert result['scene_revision'] == 'evaluation-revision'
    assert result['calibration_profile']['profile_name'] == 'P2'
    assert result['dataset_version'] == 'v3.0'
    assert result['previous_checkpoint'] == checkpoints[0]['path']
    assert result['checkpoint_path'] == checkpoints[1]['path']
    assert result['seed'] is None


def test_active_p2_round_trip_on_saved_capture_poses(record_property):
    from real2sim_builder.files import read, sha
    from robot_learning_workbench.robot.calibration import mapper_from_metadata
    from robot_learning_workbench.robot.effective_profile import DeviceJointAdapter, RealPolicyCalibrationAdapter, load_device_profile

    runs = Path(__file__).resolve().parents[2] / 'workbench_runs'
    session = runs / 'scenes/colorblock-pickplace/input/captures/session_20261130_05'
    profile_path = runs / 'devices/so-101-device/effective_calibration.json'
    states = sorted(session.glob('capture_*/state.json'))
    if not states or not profile_path.is_file():
        pytest.skip('Active P2 and saved poses are local workspace evidence')
    manifest = read(states[0].parent / 'capture_manifest.yaml')
    model = states[0].parent / manifest['robot']['path']
    protected = [profile_path, model, *states]
    original = [sha(path) for path in protected]
    profile = load_device_profile(profile_path)
    mapper = mapper_from_metadata(manifest['joint_mapping'])
    assert profile['profile_name'] == 'P2'
    adapter = RealPolicyCalibrationAdapter(
        DeviceJointAdapter(profile, model, np.eye(4), mapper.metadata()), mapper)
    measured = np.array([read(path)['q_measured'] for path in states])
    bounded = measured.clip(*adapter.limits.T)
    recovered = np.array([adapter.sim_to_real(adapter.real_to_sim(q)) for q in measured])
    error = float(np.max(np.abs(recovered - bounded)))
    assert error < 1e-5
    np.testing.assert_allclose(adapter.sim_to_real(np.full(6, 10.)), adapter.limits[:, 1])
    assert [sha(path) for path in protected] == original
    record_property('p2_round_trip_max_rad', error)
    record_property('p2_poses_tested', len(measured))
    record_property('p2_poses_clamped', int(np.any(bounded != measured, axis=1).sum()))


def test_dataset_scene_calibration_requires_matching_manifest(tmp_path, monkeypatch):
    from collections import namedtuple
    from hashlib import sha256
    from robot_learning_workbench import scene_preparation
    from robot_learning_workbench.learning.experiment import write_experiment_manifest

    root = tmp_path/'workbench_runs'
    published = root/'scene'
    published.mkdir(parents=True)
    raw = b'{"profile_name": "P2"}'
    (published/'effective_calibration.json').write_bytes(raw)
    Identity = namedtuple('Identity', 'scene_id revision manifest_sha256')
    identity = Identity('studio-project', 'rev-one', 'a'*64)
    package = SimpleNamespace(root=published, identity=identity,
                              files=[SimpleNamespace(path='effective_calibration.json', sha256=sha256(raw).hexdigest())])
    project = SimpleNamespace(info={'id': identity.scene_id})
    monkeypatch.setattr(scene_preparation, 'catalog_projects', lambda path: [project] if path == root else [])
    monkeypatch.setattr(scene_preparation, 'scene_registration', lambda *_: {'manifest_sha256': identity.manifest_sha256})
    monkeypatch.setattr(scene_preparation, 'registered_scene', lambda *_: (package, {}))
    dataset = SimpleNamespace(root=root/'data', kind='lerobot',
                              identity=SimpleNamespace(dataset_id='d', metadata_sha256='b'*64), execution={})
    (dataset.root/'meta').mkdir(parents=True)
    (dataset.root/'meta/info.json').write_text('{"codebase_version": "v3.0"}')
    plan = SimpleNamespace(stage='train', output_path=tmp_path, resolved_inputs={}, input_documents={},
                           effective_settings={'execution': {}})
    config = {'policy': {'type': 'act'}}
    dataset.execution['scene_identity'] = identity._asdict()
    assert write_experiment_manifest(plan, dataset=dataset, training_config=config)['calibration_profile']['profile_name'] == 'P2'
    dataset.execution['scene_identity']['manifest_sha256'] = 'c'*64
    assert write_experiment_manifest(plan, dataset=dataset, training_config=config)['calibration_profile'] is None
