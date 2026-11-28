"""Model-coordinate handoffs and incompatible Dataset declarations."""
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from robot_learning_workbench.data import lerobot, native
from robot_learning_workbench.robot.calibration import JOINTS


def test_source_and_diagnostics_keep_distinct_gripper_ranges():
    from robot_learning_workbench.data.recording import collection_coordinates
    from robot_learning_workbench.engines.mujoco.source import source_target

    bounds = np.array([[-1., 1.]]*5 + [[-.174533, 1.74533]])
    binding = SimpleNamespace(limits=bounds)
    q = np.array([.11, -.22, .33, -.44, .55, -.12])
    np.testing.assert_array_equal(source_target(q, binding), q)
    np.testing.assert_allclose(collection_coordinates(q), [*q[:5], 0.], atol=1e-7)
    assert q[5] == -.12


def test_declared_dataset_contract_checks_real_feature_axis_order(tmp_path):
    from test_lerobot_dataset import source

    catalog = source(tmp_path)
    contract = lerobot.control_contract(catalog)
    meta = tmp_path / 'meta'
    meta.mkdir()
    features = {key: {'dtype': 'float32', 'shape': [6], 'names': list(JOINTS)}
                for key in ('observation.state', 'action')}
    official = replace(catalog, root=tmp_path, kind='lerobot', metadata={'control_contract': contract})
    native.atomic_json(meta / 'info.json', {'fps': 30, 'features': features})
    assert lerobot.control_contract(official) == contract
    features['observation.state']['names'][3:5] = reversed(features['observation.state']['names'][3:5])
    native.atomic_json(meta / 'info.json', {'fps': 30, 'features': features})
    with pytest.raises(native.DataError, match='observation.state'):
        lerobot.control_contract(official)


def test_mimic_gripper_uses_the_same_model_target_as_policy_dataset():
    import torch
    from test_mimic_regression import episode
    from robot_learning_workbench.generation import mimic

    annotated = episode()
    frames = len(annotated['actions'])
    annotated['joint_targets'] = torch.zeros(frames, 6)
    annotated['joint_targets'][:, 5] = -.12
    annotated['actions'][:, 6] = -.12
    config = mimic.configuration('block', 'cup')
    pool = mimic.source_pool([('demo', annotated)], config)
    np.testing.assert_allclose(pool.datagen_infos[0].gripper_action['tool0'], -.12, atol=1e-7)
    annotated['actions'][:, 6] = .5  # e.g. a fraction placed in the radians field
    with pytest.raises(ValueError, match='Gripper action differs'):
        mimic.source_pool([('demo', annotated)], config)


def test_native_target_to_lerobot_and_act_processor_keeps_signed_six_axis_model_rad(tmp_path):
    import json
    from pathlib import Path
    import torch
    from lerobot.configs.types import FeatureType, PolicyFeature
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    from lerobot.policies.act.configuration_act import ACTConfig
    from lerobot.policies.act.processor_act import make_act_pre_post_processors
    from robot_learning_workbench.data.recording import record_frame
    from robot_learning_workbench.learning.policy import infer, observation_batch, preflight_action
    from robot_learning_workbench.robot.calibration import SO101SimJointMapper

    # Separate SDK arm-degree/sign and gripper-percent decoding from the rig's
    # model-radian contract. Give each slot a distinguishable signed value.
    encoder = SO101SimJointMapper(arm_sign=(-1, 1, -1, 1, -1))
    q = encoder.calibrated_to_urdf([21., 17., 13., -23., -31., 37.])
    np.testing.assert_allclose(np.rad2deg(q), [-21., 17., -13., -23., 31., 37.])
    dataset_doc = Path(__file__).resolve().parents[2] / 'docs/evidence/l03-lerobot/input-contracts.json'
    execution = json.loads(dataset_doc.read_text())['mujoco']['execution']
    bounds = np.array([[-2., 2.]]*5 + [[-.174533, 1.74533]])
    request = np.array([.12, -.26, .34, -.48, .57, -.12])
    ee = np.eye(4)
    with native.NativeRun(tmp_path / 'native', execution) as run:
        segment = run.segment('demo')
        episode = native.native_api()[0]()
        for tick in range(3):
            measured, target = q + tick*.01, request + tick*.02
            record_frame(episode, {'eef_pose': ee, 'joint_positions': measured, 'object_poses': {}},
                         ee, target, time_s=tick/30, command_requested=target, command_limits=bounds)
        episode.success = True
        segment.write_episode(episode, episode_id='demo')
        segment.commit()
    out = lerobot.materialize(run.root, tmp_path / 'lerobot', task='Place the block.')
    dataset = LeRobotDataset('workbench/native', root=out, video_backend='pyav')
    contract = lerobot.control_contract(out)
    assert contract['joint_order'] == list(JOINTS)
    assert contract['observation']['units'] == contract['action']['units'] == ['rad']*6
    row = dataset.hf_dataset.with_format(None)[0]
    np.testing.assert_allclose(row['observation.state'], q, atol=1e-7)
    np.testing.assert_allclose(row['action'], request, atol=1e-7)

    # Exercise the installed official pre/postprocessing with local Dataset stats.
    # The policy double emits a known normalized action. No training/model IO.
    cameras = {name: np.zeros((480, 640, 3), np.uint8) for name in ('side', 'wrist')}
    config = ACTConfig(
        device='cpu',
        input_features={'observation.state': PolicyFeature(FeatureType.STATE, (6,))},
        output_features={'action': PolicyFeature(FeatureType.ACTION, (6,))},
    )
    stats = dataset.meta.stats
    pre, post = make_act_pre_post_processors(config, stats)
    batch = observation_batch(q, cameras, joint_order=JOINTS)
    normalizer = pre.steps[-1]
    assert normalizer.__class__.__name__ == 'NormalizerProcessorStep'
    action_stats = stats['action']
    normalized_action = (torch.tensor(request, dtype=torch.float32)
                         - torch.as_tensor(action_stats['mean'], dtype=torch.float32)) / (
                             torch.as_tensor(action_stats['std'], dtype=torch.float32) + 1e-8)
    assert not np.allclose(normalized_action, request)

    def select_action(processed):
        assert torch.all(processed['observation.state'].abs() > .5)
        return normalized_action[None]

    result = infer(SimpleNamespace(select_action=select_action), pre, post, batch, contract=contract)[0]
    np.testing.assert_allclose(result, request, atol=1e-6)
    for dtype in (np.float32, np.float64):
        np.testing.assert_allclose(preflight_action(result, limits=bounds, applied_dtype=dtype),
                                   request, atol=1e-6)
