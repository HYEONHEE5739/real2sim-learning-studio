"""Offline official fixtures with synthetic recordings and untrained weights."""
import atexit
from functools import lru_cache
from pathlib import Path
import tempfile


def _temporary_root():
    directory = tempfile.TemporaryDirectory(prefix='workbench-policy-fixture-')
    atexit.register(directory.cleanup)
    return Path(directory.name)


@lru_cache(maxsize=1)
def official_datasets():
    import numpy as np
    from robot_learning_workbench.data import curation, lerobot
    from robot_learning_workbench.data.video import AsyncVideoWriter
    from test_dataset_publication import lerobot_dataset_source

    root = _temporary_root()
    media = {}
    for name, offset in [('side', 0), ('wrist', 35)]:
        media[name] = root / f'{name}.mp4'
        writer = AsyncVideoWriter(media[name])
        for value in (30, 80, 130):
            writer.write(np.full((480, 640, 3), value + offset, np.uint8))
        writer.close()
    source = lerobot_dataset_source(root, media=media)
    view = curation.save_curation(root/'split.json', source, splits={'train': ['ep0'], 'val': ['ep1']})
    return {role: lerobot.materialize(view, root/role, split=role, task='pick red cube')
            for role in ('train', 'val')}


@lru_cache(maxsize=None)
def official_checkpoint(policy_type='act', step=2):
    """The step is a fixture label. No optimizer update or download is performed."""
    import torch
    import draccus
    from lerobot.configs.train import TrainPipelineConfig
    from lerobot.datasets.lerobot_dataset import LeRobotDatasetMetadata
    from lerobot.policies.factory import get_policy_class, make_pre_post_processors
    from lerobot.utils.train_utils import save_training_state
    from robot_learning_workbench.learning.policy import _resolved_request, seal_checkpoint

    root = _temporary_root()
    dataset = official_datasets()['train']
    options = (dict(dim_model=32, n_heads=4, dim_feedforward=64, n_encoder_layers=1, n_decoder_layers=1,
                    n_vae_encoder_layers=1, chunk_size=2, n_action_steps=2)
               if policy_type == 'act' else dict(down_dims=[32, 64], diffusion_step_embed_dim=32))
    request = dict(dataset=dict(repo_id='workbench/native', root=str(dataset), video_backend='pyav',
                                use_imagenet_stats=False), output_dir=str(root/'out'),
                   policy=dict(type=policy_type, device='cpu', pretrained_backbone_weights=None,
                               push_to_hub=False, **options), steps=step, batch_size=1,
                   num_workers=0, eval_freq=0, log_freq=1, save_freq=1, wandb=dict(enable=False))
    config = draccus.decode(TrainPipelineConfig, _resolved_request(request, features=True))
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(17)
        policy = get_policy_class(policy_type)(config.policy)
        meta = LeRobotDatasetMetadata(config.dataset.repo_id, root=dataset)
        pre, post = make_pre_post_processors(config.policy, dataset_stats=meta.stats)
        folder = root/'pretrained_model'
        policy.save_pretrained(folder)
        pre.save_pretrained(folder)
        post.save_pretrained(folder)
        config.save_pretrained(folder)
        optimizer = config.optimizer.build(policy.parameters())
        scheduler = config.scheduler.build(optimizer, step) if config.scheduler else None
        save_training_state(root, step, optimizer, scheduler)
    seal_checkpoint(root, dataset=dataset, config=request, recipe_sha256='0'*64)
    return root
