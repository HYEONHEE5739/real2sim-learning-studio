"""Standalone SimVLA CLI using the pinned LeRobot trainer and checkpoint writer."""
from contextlib import nullcontext
from functools import partial
from itertools import islice
import time

from lerobot.configs import parser
from lerobot.configs.train import TrainPipelineConfig

from .configuration_simvla import SimVLAConfig


def update_accumulated(microbatch_size, metrics, policy, batch, optimizer,
                       grad_clip_norm, accelerator, lr_scheduler=None, lock=None):
    """Accumulate microbatches within one official, checkpointed optimizer step."""
    import torch

    started = time.perf_counter()
    policy.train()
    total_rows = len(batch['action'])
    valid = ~batch['action_is_pad'] if 'action_is_pad' in batch else None
    denominator = int(valid.sum()) if valid is not None else total_rows
    total_loss = 0.0
    for start in range(0, total_rows, microbatch_size):
        stop = min(start + microbatch_size, total_rows)
        def slice_batch(value):
            if isinstance(value, torch.Tensor) and value.ndim > 0 and value.shape[0] == total_rows:
                return value[start:stop]
            if isinstance(value, (list, tuple)) and len(value) == total_rows:
                return value[start:stop]
            return value

        piece = {key: slice_batch(value) for key, value in batch.items()}
        count = int(valid[start:stop].sum()) if valid is not None else stop - start
        with accelerator.autocast():
            loss, _ = policy(piece)
        weight = count / max(denominator, 1)
        accelerator.backward(loss * weight)
        total_loss += loss.detach().item() * weight
    norm = accelerator.clip_grad_norm_(policy.parameters(), grad_clip_norm if grad_clip_norm > 0 else float('inf'))
    with lock if lock is not None else nullcontext():
        optimizer.step()
    optimizer.zero_grad()
    if lr_scheduler is not None:
        lr_scheduler.step()
    accelerator.unwrap_model(policy, keep_fp32_wrapper=True).update()
    metrics.loss = total_loss
    metrics.grad_norm = norm.item()
    metrics.lr = optimizer.param_groups[0]['lr']
    metrics.update_s = time.perf_counter() - started
    return metrics, {'velocity_loss': total_loss}


@parser.wrap()
def run(config: TrainPipelineConfig):
    import torch
    from accelerate import Accelerator
    from lerobot.policies import factory
    from lerobot.scripts import lerobot_train as trainer
    from unittest.mock import patch

    from .modeling_simvla import SimVLAPolicy
    from .processor_simvla import make_simvla_pre_post_processors

    policy = config.policy
    if not isinstance(policy, SimVLAConfig) or not config.use_policy_training_preset:
        raise ValueError('Use the SimVLA policy and its grouped optimizer preset')
    original_class = factory.get_policy_class
    original_processors = trainer.make_pre_post_processors
    original_cycle = trainer.cycle

    def get_policy_class(name):
        return SimVLAPolicy if name == 'simvla' else original_class(name)

    def processors(policy_cfg, pretrained_path=None, **kwargs):
        if isinstance(policy_cfg, SimVLAConfig) and pretrained_path is None:
            return make_simvla_pre_post_processors(policy_cfg, kwargs.get('dataset_stats'))
        return original_processors(policy_cfg=policy_cfg, pretrained_path=pretrained_path, **kwargs)

    def accumulated_batches(loader):
        batches = original_cycle(loader)
        count = policy.gradient_accumulation_steps
        if count == 1:
            yield from batches
            return
        while group := tuple(islice(batches, count)):
            combined = {}
            for key, sample in group[0].items():
                values = [batch[key] for batch in group]
                combined[key] = torch.cat(values) if isinstance(sample, torch.Tensor) else [item for value in values for item in value]
            yield combined

    device = torch.device(policy.device)
    if device.type not in ('cpu', 'cuda'):
        raise ValueError('SimVLA training supports CPU or CUDA')
    if device.type == 'cuda' and policy.precision == 'bf16' and not torch.cuda.is_bf16_supported():
        raise ValueError('SimVLA BF16 requires CUDA BF16 support')
    accelerator = Accelerator(cpu=device.type == 'cpu', step_scheduler_with_optimizer=False)
    if accelerator.num_processes != 1:
        raise ValueError('Use one trainer process for this SimVLA launcher')
    if device.type == 'cuda':
        torch.cuda.reset_peak_memory_stats()
    update = trainer.update_policy if policy.gradient_accumulation_steps == 1 else partial(
        update_accumulated, config.batch_size)
    # LeRobot 0.4.1's model/processor factories lack third-party dispatch.
    # Bind only these in-memory references for the lifetime of this CLI run.
    with patch.object(factory, 'get_policy_class', get_policy_class), \
            patch.object(trainer, 'make_pre_post_processors', processors), \
            patch.object(trainer, 'cycle', accumulated_batches), \
            patch.object(trainer, 'update_policy', update):
        trainer.train(config, accelerator=accelerator)
    if device.type == 'cuda':
        print(f'SimVLA CUDA peak allocated {torch.cuda.max_memory_allocated()/2**20:.1f} MiB', flush=True)


def main():
    run()


if __name__ == '__main__':
    main()
