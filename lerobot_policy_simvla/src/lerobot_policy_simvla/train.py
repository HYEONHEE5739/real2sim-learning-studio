"""Standalone SimVLA CLI using the pinned LeRobot trainer and checkpoint writer."""
from contextlib import nullcontext
from dataclasses import dataclass, replace
from functools import partial
from itertools import islice
import time

from lerobot.configs import parser
from lerobot.configs.train import TrainPipelineConfig

from .configuration_simvla import SimVLAConfig


@dataclass(frozen=True)
class Microbatches:
    rows: tuple
    preprocessor: object = None


class _DeferredPreprocessor:
    """Keep LeRobot's checkpointable pipeline and prepare one raw batch at a time."""

    def __init__(self, processor):
        self.processor = processor

    def __call__(self, batch):
        if isinstance(batch, Microbatches):
            return replace(batch, preprocessor=self.processor)
        return self.processor(batch)

    def save_pretrained(self, *args, **kwargs):
        return self.processor.save_pretrained(*args, **kwargs)


def _split_batch(batch, size):
    import torch

    total_rows = len(batch['action'])
    for start in range(0, total_rows, size):
        end = start + size

        def select(value):
            if isinstance(value, torch.Tensor) and value.ndim > 0 and len(value) == total_rows:
                return value[start:end]
            if isinstance(value, (list, tuple)) and len(value) == total_rows:
                return value[start:end]
            return value

        yield {key: select(value) for key, value in batch.items()}


def _batch_parts(batch, microbatch_size):
    import torch

    if not isinstance(batch, Microbatches):
        return tuple(_split_batch(batch, microbatch_size))
    if all(len(piece['action']) == microbatch_size for piece in batch.rows[:-1]):
        return batch.rows
    # Preserve the old sample and RNG boundaries if a short final loader batch
    # occurs inside the group when cycle() wraps to the next epoch.
    combined = {}
    for key, first in batch.rows[0].items():
        values = [piece[key] for piece in batch.rows]
        combined[key] = torch.cat(values) if isinstance(first, torch.Tensor) else [item for value in values for item in value]
    return tuple(_split_batch(combined, microbatch_size))


def update_accumulated(microbatch_size, metrics, policy, batch, optimizer,
                       grad_clip_norm, accelerator, lr_scheduler=None, lock=None):
    """Accumulate microbatches within one official, checkpointed optimizer step."""
    import torch

    started = time.perf_counter()
    policy.train()
    parts = _batch_parts(batch, microbatch_size)
    preprocess = batch.preprocessor if isinstance(batch, Microbatches) else None
    # Grouped loader inputs are still on CPU. A single already-processed batch
    # needs no count or weighting because it defines the entire optimizer step.
    if len(parts) == 1:
        weights = (1.,)
    else:
        counts = [int((~piece['action_is_pad']).sum()) if 'action_is_pad' in piece else len(piece['action'])
                  for piece in parts]
        denominator = max(sum(counts), 1)
        weights = [count / denominator for count in counts]
    total_loss = None
    for raw, weight in zip(parts, weights):
        piece = preprocess(raw) if preprocess is not None else raw
        with accelerator.autocast():
            loss, _ = policy(piece, scalar_metrics=False)
        accelerator.backward(loss * weight)
        value = loss.detach().to(torch.float64) * weight
        total_loss = value if total_loss is None else total_loss + value
        del piece, loss
    norm = accelerator.clip_grad_norm_(policy.parameters(), grad_clip_norm if grad_clip_norm > 0 else float('inf'))
    with lock if lock is not None else nullcontext():
        optimizer.step()
    optimizer.zero_grad()
    if lr_scheduler is not None:
        lr_scheduler.step()
    accelerator.unwrap_model(policy, keep_fp32_wrapper=True).update()
    loss_value, grad_norm = torch.stack((total_loss, norm.detach().to(total_loss))).cpu().tolist()
    metrics.loss = loss_value
    metrics.grad_norm = grad_norm
    metrics.lr = optimizer.param_groups[0]['lr']
    metrics.update_s = time.perf_counter() - started
    return metrics, {'velocity_loss': loss_value}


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
            pre, post = make_simvla_pre_post_processors(policy_cfg, kwargs.get('dataset_stats'))
        else:
            pre, post = original_processors(policy_cfg=policy_cfg, pretrained_path=pretrained_path, **kwargs)
        if policy.gradient_accumulation_steps > 1:
            pre = _DeferredPreprocessor(pre)
        return pre, post

    def accumulated_batches(loader):
        batches = original_cycle(loader)
        count = policy.gradient_accumulation_steps
        if count == 1:
            yield from batches
            return
        while group := tuple(islice(batches, count)):
            yield Microbatches(group)

    class SimVLAAccelerator(Accelerator):
        def prepare_data_loader(self, data_loader, device_placement=None, **kwargs):
            if policy.gradient_accumulation_steps > 1:
                device_placement = False
            return super().prepare_data_loader(data_loader, device_placement=device_placement, **kwargs)

    device = torch.device(policy.device)
    if device.type not in ('cpu', 'cuda'):
        raise ValueError('SimVLA training supports CPU or CUDA')
    if device.type == 'cuda' and policy.precision == 'bf16' and not torch.cuda.is_bf16_supported():
        raise ValueError('SimVLA BF16 requires CUDA BF16 support')
    accelerator = SimVLAAccelerator(cpu=device.type == 'cpu', step_scheduler_with_optimizer=False)
    if accelerator.num_processes != 1:
        raise ValueError('Use one trainer process for this SimVLA launcher')
    if device.type == 'cuda':
        torch.cuda.reset_peak_memory_stats()
    update = partial(update_accumulated, config.batch_size)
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
