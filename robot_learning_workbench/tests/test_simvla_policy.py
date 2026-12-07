"""Offline SimVLA plugin contract independent of heavyweight model downloads."""
from dataclasses import asdict
from types import SimpleNamespace
from threading import Lock

import numpy as np
import pytest
import torch
from lerobot.configs.policies import PreTrainedConfig
from lerobot.configs.types import FeatureType, PolicyFeature
from robot_learning_workbench.learning.policy import fork_policy_bundle, observation_batch
from robot_learning_workbench.robot.calibration import JOINTS

pytest.importorskip('lerobot_policy_simvla')

from lerobot_policy_simvla import SimVLAConfig
from lerobot_policy_simvla.configuration_simvla import ARCHITECTURES, CAMERAS
from lerobot_policy_simvla.modeling_simvla import SimVLAPolicy
from lerobot_policy_simvla.processor_simvla import make_simvla_pre_post_processors


def features():
    return {
        'input_features': {
            'observation.state': PolicyFeature(FeatureType.STATE, (6,)),
            **{key: PolicyFeature(FeatureType.VISUAL, (3, 480, 640)) for key in CAMERAS},
        },
        'output_features': {'action': PolicyFeature(FeatureType.ACTION, (6,))},
    }


@pytest.mark.parametrize('variant', list(ARCHITECTURES))
def test_action_transformer_preserves_checkpoint_parameter_paths(variant):
    from lerobot_policy_simvla.upstream.transformer_v1 import SmolVLMActionTransformer
    from lerobot_policy_simvla.upstream.transformer_v2 import ActionTransformer

    cls = ActionTransformer if variant == 'v2' else SmolVLMActionTransformer
    settings = dict(hidden_size=16, vlm_hidden_size=12, depth=2, num_heads=4,
                    dim_action=6, dim_propio=6, dim_time=8, max_len_seq=12)
    original, restored = cls(**settings).eval(), cls(**settings).eval()
    head_keys = ['pos_emb', 'vlm_proj', 'norm', 'action_encoder', 'action_decoder']
    block_keys = ['norm1', 'norm2', 'attn.qkv', 'attn.proj', 'mlp.fc1', 'mlp.fc2']
    expected = {'pos_emb'}
    expected.update(f'{key}.{suffix}' for key in head_keys[1:] for suffix in ('weight', 'bias'))
    expected.update(f'blocks.{index}.{key}.{suffix}' for index in range(2)
                    for key in block_keys for suffix in ('weight', 'bias'))
    assert set(original.state_dict()) == expected
    restored.load_state_dict(original.state_dict(), strict=True)
    inputs = dict(vlm_features=torch.ones(1, 3, 12), action_with_noise=torch.zeros(1, 4, 6),
                  proprio=torch.zeros(1, 6), t=torch.ones(1))
    if variant == 'v2':
        inputs['vlm_attention_mask'] = torch.tensor([[True, False, True]])
    torch.testing.assert_close(restored(**inputs), original(**inputs), rtol=0, atol=0)


@pytest.mark.parametrize('variant', list(ARCHITECTURES))
def test_simvla_config_and_single_normalization(tmp_path, variant):
    config = SimVLAConfig(variant=variant, device='cpu', **features())
    config.save_pretrained(tmp_path)
    restored = PreTrainedConfig.from_pretrained(tmp_path, local_files_only=True)
    assert asdict(restored) == asdict(config)
    stats = {name: {'mean': torch.linspace(-0.5, 0.5, 6), 'std': torch.arange(1, 7).float()}
             for name in ('observation.state', 'action')}
    pre, post = make_simvla_pre_post_processors(restored, stats)
    joints = np.arange(6, dtype=np.float32) / 10
    rgb = np.full((480, 640, 3), 128, dtype=np.uint8)
    task = 'Place the red block in the cup.'
    batch = observation_batch(joints, {'side': rgb, 'wrist': rgb // 2}, joint_order=JOINTS, task=task)
    action = torch.arange(60).reshape(1, 10, 6).float() / 10
    processed = pre({**batch, 'action': action})
    assert processed['task'] == [task]
    for camera in CAMERAS:
        torch.testing.assert_close(processed[camera], batch[camera])
    torch.testing.assert_close(processed['observation.state'],
                               (batch['observation.state'] - stats['observation.state']['mean'])
                               / stats['observation.state']['std'])
    torch.testing.assert_close(post(processed['action']), action)


def test_parallel_simvla_forks_share_model_and_keep_distinct_action_queues():
    config = SimVLAConfig(device='cpu', n_action_steps=3, freeze_backbone=False, **features())
    policy = SimVLAPolicy.__new__(SimVLAPolicy)
    torch.nn.Module.__init__(policy)
    policy.config = config
    policy.core = torch.nn.Linear(6, 6)
    policy._rollout_lock = Lock()
    policy.eval()
    policy.reset()
    policy.predict_action_chunk = lambda batch: batch['mock_chunk']
    bundle = (policy, SimpleNamespace(), SimpleNamespace(), {}, {})
    first, second = [fork_policy_bundle(bundle)[0] for _ in range(2)]
    assert first.core is second.core is policy.core
    assert first._rollout_lock is second._rollout_lock
    chunk = torch.arange(18).reshape(1, 3, 6)
    torch.testing.assert_close(first.select_action({'mock_chunk': chunk}), chunk[:, 0])
    torch.testing.assert_close(second.select_action({'mock_chunk': chunk+100}), chunk[:, 0]+100)
    torch.testing.assert_close(first.select_action({}), chunk[:, 1])
    first.reset()
    torch.testing.assert_close(second.select_action({}), chunk[:, 1]+100)
    assert not first._action_queue


def test_v2_ema_updates_only_trainable_parameters_on_cpu():
    policy = SimVLAPolicy.__new__(SimVLAPolicy)
    torch.nn.Module.__init__(policy)
    policy.config = SimVLAConfig(variant='v2', device='cpu', ema_decay=.75, **features())
    policy.core = torch.nn.Linear(6, 6)
    policy.core.bias.requires_grad_(False)
    policy._ema = {}
    with torch.no_grad():
        policy.core.weight.fill_(2)
        policy.update()
        policy.core.weight.fill_(6)
        policy.update()
    assert set(policy._ema) == {'core.weight'}
    torch.testing.assert_close(policy._ema['core.weight'], torch.full((6, 6), 3.0))


def test_workbench_creates_distinct_simvla_recipe_defaults(tmp_path):
    from robot_learning_workbench.ui.operations import execute

    for variant in ARCHITECTURES:
        created = execute({'operation': 'training_config', 'arguments': {
            'policy_type': 'simvla', 'variant': variant,
            'dataset': str(tmp_path/'dataset'), 'output': str(tmp_path/'output'),
        }})['config']
        assert created['policy']['variant'] == variant
        assert created['policy']['type'] == 'simvla'
        assert not created['policy']['push_to_hub']


@pytest.fixture(params=['v1', 'v2'])
def encode_views(request):
    from lerobot_policy_simvla.upstream.flow_v1 import FlowV1
    from lerobot_policy_simvla.upstream.flow_v2 import FlowV2

    def vision(*, pixel_values, **_):
        view = pixel_values[:, 0, 0, 0]
        patches = pixel_values.new_tensor([[1., 2.], [3., 4.]])
        return SimpleNamespace(last_hidden_state=view[:, None, None] * patches)

    def embed(input_ids):
        return torch.stack((input_ids, -input_ids), dim=-1).float()

    if request.param == 'v2':
        encoder = FlowV2()
        encoder.vision_model = vision
        encoder.text_embedding = embed
        return lambda images, mask, words: encoder.forward_vlm(
            images, mask, words, words.ne(0))

    class TextEncoder:
        def get_input_embeddings(self):
            return embed

        def __call__(self, *, inputs_embeds, attention_mask, **_):
            self.attention_mask = attention_mask
            return SimpleNamespace(last_hidden_state=inputs_embeds)

    encoder = FlowV1()
    lm = TextEncoder()
    encoder.vlm = SimpleNamespace(model=SimpleNamespace(vision_model=vision, text_model=lm))

    def encode(images, mask, words):
        encoded = encoder.forward_vlm_efficient(images, mask, words)
        return {**encoded, 'vlm_attention_mask': lm.attention_mask.bool()}

    return encode


def test_simvla_packs_only_selected_camera_slots_in_batch_order(encode_views):
    images = torch.arange(1., 10.).reshape(3, 3, 1, 1, 1).requires_grad_()
    mask = torch.tensor([[False, True, False], [True, False, True], [False, False, False]])
    words = torch.tensor([[10], [11], [12]])

    encoded = encode_views(images, mask, words)
    torch.testing.assert_close(encoded['vlm_features'], torch.tensor([
        [[2., 4.], [6., 8.], [10., -10.], [0., 0.], [0., 0.]],
        [[4., 8.], [12., 16.], [6., 12.], [18., 24.], [11., -11.]],
        [[12., -12.], [0., 0.], [0., 0.], [0., 0.], [0., 0.]],
    ]))
    torch.testing.assert_close(encoded['vlm_attention_mask'], torch.tensor([
        [True, True, True, False, False],
        [True, True, True, True, True],
        [True, False, False, False, False],
    ]))
    encoded['vlm_features'].sum().backward()
    torch.testing.assert_close(images.grad.reshape(3, 3), mask.float() * 10.)


def test_simvla_rejects_batch_without_any_valid_camera(encode_views):
    with pytest.raises(ValueError, match='At least one image view'):
        encode_views(torch.zeros(2, 3, 1, 1, 1), torch.zeros(2, 3, dtype=torch.bool),
                     torch.ones(2, 1, dtype=torch.long))


def test_dense_simvla_camera_path_matches_all_valid_mask(encode_views):
    image = torch.arange(1., 7.).reshape(2, 3, 1, 1, 1).requires_grad_()
    words = torch.tensor([[11, 0], [12, 13]])
    dense = encode_views(image, None, words)
    masked = encode_views(image, torch.ones(2, 3, dtype=torch.bool), words)
    torch.testing.assert_close(dense, masked, atol=0, rtol=0)
    grad = torch.autograd.grad(dense['vlm_features'].sum(), image)[0]
    torch.testing.assert_close(grad, torch.full_like(image, 10))


def test_simvla_tokenization_is_reused_across_batch_orders():
    calls = []

    def tokenize(texts, *, max_length, **kwargs):
        calls.append((texts, max_length))
        ids = torch.tensor([[len(text), 0] for text in texts])
        return {'input_ids': ids, 'attention_mask': ids.ne(0)}

    policy = SimVLAPolicy.__new__(SimVLAPolicy)
    torch.nn.Module.__init__(policy)
    policy.config = SimpleNamespace(tokenizer_max_length=8)
    policy.tokenizer = tokenize

    ids, attention = policy._task_tokens(('red block', 'cup', 'cup'))
    swapped, swapped_attention = policy._task_tokens(('cup', 'red block'))
    assert calls == [(['red block', 'cup'], 8)]
    torch.testing.assert_close(swapped, ids[[1, 0]])
    torch.testing.assert_close(swapped_attention, attention[[1, 0]])
    policy.config.tokenizer_max_length = 16
    policy._task_tokens(('cup',))
    assert calls[-1] == (['cup'], 16)


def test_accumulated_update_preprocesses_one_microbatch_at_a_time():
    from contextlib import nullcontext
    from lerobot_policy_simvla import train

    events = []
    class Policy(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.weight = torch.nn.Parameter(torch.tensor(2.))

        def forward(self, data, *, scalar_metrics=True):
            assert not scalar_metrics
            events.append(('forward', data['task']))
            keep = ~data['action_is_pad']
            loss = ((self.weight - data['action']).square() * keep).sum() / keep.sum().clamp_min(1)
            return loss, {}

        def update(self):
            events.append('ema')

    policy = Policy()
    optimizer = torch.optim.SGD(policy.parameters(), lr=.25)
    scheduler = SimpleNamespace(step=lambda: events.append('scheduler'))
    accelerator = SimpleNamespace(autocast=nullcontext, backward=lambda loss: loss.backward(),
        clip_grad_norm_=torch.nn.utils.clip_grad_norm_, unwrap_model=lambda policy, **_: policy)

    def process(data):
        events.append(('pre', data['task']))
        return data

    def sample(values, padding, labels):
        return dict(action=torch.tensor(values), action_is_pad=torch.tensor(padding), task=labels)

    raw = (sample([[3., 40.]], [[False, True]], ['first']),
           sample([[4., 5.], [7., 80.]], [[False, False], [False, True]], ['second', 'third']))
    metrics, log = train.update_accumulated(2, SimpleNamespace(), policy,
        train.Microbatches(raw, process), optimizer, 0., accelerator, lr_scheduler=scheduler)
    assert events == [('pre', ['first', 'second']), ('forward', ['first', 'second']),
                      ('pre', ['third']), ('forward', ['third']), 'scheduler', 'ema']
    # Four valid action rows: residuals -1, -2, -3 and -5. Padding contributes nothing.
    torch.testing.assert_close(policy.weight, torch.tensor(3.375))
    assert metrics.loss == pytest.approx(39 / 4)
    assert log['velocity_loss'] == metrics.loss
