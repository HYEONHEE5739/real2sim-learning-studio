"""SO-101 policy and optimizer configuration for LeRobot 0.4.1."""
from dataclasses import dataclass
import math

from lerobot.configs.policies import PreTrainedConfig
from lerobot.configs.types import NormalizationMode
from lerobot.optim.optimizers import AdamWConfig, OptimizerConfig

CAMERAS = ('observation.images.side', 'observation.images.wrist')
ARCHITECTURES = {
    'v1_small': (768, 12, 12, 384, 1e-4),
    'v1_large': (1024, 24, 16, 384, 2e-4),
    'v2': (1024, 24, 16, 256, 5e-4),
}


@OptimizerConfig.register_subclass('simvla_adamw8bit')
@dataclass
class SimVLAAdamW8bit(AdamWConfig):
    def build(self, params):
        import torch
        from bitsandbytes.optim import AdamW8bit

        if any(param.device.type != 'cuda' for group in params for param in group['params']):
            raise ValueError('SimVLA 8-bit AdamW requires CUDA')

        class CheckpointableAdamW8bit(AdamW8bit):
            def state_dict(self):
                saved = super().state_dict()
                # LeRobot 0.4.1 writes optimizer state with safetensors.
                entries = {}
                for key, state in saved['state'].items():
                    entry = {**state, 'step': torch.as_tensor(state['step'])}
                    for name in ('qmap1', 'qmap2'):
                        if name in entry:
                            entry[name] = entry[name].clone()
                    entries[key] = entry
                saved['state'] = entries
                return saved

            def load_state_dict(self, saved, **kwargs):
                restored = {key: {**state, 'step': int(state['step'])}
                            for key, state in saved['state'].items()}
                return super().load_state_dict({**saved, 'state': restored}, **kwargs)

        return CheckpointableAdamW8bit(params, lr=self.lr, betas=self.betas, eps=self.eps,
                                      weight_decay=self.weight_decay)


@PreTrainedConfig.register_subclass('simvla')
@dataclass
class SimVLAConfig(PreTrainedConfig):
    variant: str = 'v1_small'
    backbone_path: str = ''
    tokenizer_path: str = ''
    chunk_size: int = 10
    n_action_steps: int = 10
    flow_steps: int = 10
    precision: str = 'bf16'
    inference_device: str = 'cpu'
    gradient_checkpointing: bool = True
    gradient_accumulation_steps: int = 1
    freeze_backbone: bool = True
    lora_rank: int = 0
    optimizer_8bit: bool = False
    optimizer_lr: float | None = None
    backbone_lr_scale: float = 0.1
    v2_text_lr_scale: float = 1.0
    v2_core_lr_scale: float = 1.0
    ema_decay: float = 0.0
    use_ema_for_inference: bool = False
    tokenizer_max_length: int = 50
    v2_mask_text_padding: bool = False

    def __post_init__(self):
        super().__post_init__()
        if self.variant not in ARCHITECTURES:
            raise ValueError('SimVLA variant must be v1_small, v1_large, or v2')
        if self.precision not in ('float32', 'bf16') or self.inference_device not in ('cpu', 'cuda'):
            raise ValueError('Invalid SimVLA precision or inference device')
        if self.n_obs_steps != 1:
            raise ValueError('SimVLA consumes one synchronized observation')
        if not 1 <= self.n_action_steps <= self.chunk_size or self.flow_steps < 1:
            raise ValueError('Invalid SimVLA action horizon or flow integration steps')
        if self.gradient_accumulation_steps < 1 or self.lora_rank < 0:
            raise ValueError('Invalid gradient accumulation or LoRA rank')
        if not 0 <= self.ema_decay < 1 or self.ema_decay and self.variant != 'v2':
            raise ValueError('EMA is available for v2 with 0 < ema_decay < 1')
        if self.use_ema_for_inference and not self.ema_decay:
            raise ValueError('EMA inference requires EMA checkpoint state')
        rates = (self.learning_rate, self.backbone_lr_scale, self.v2_text_lr_scale, self.v2_core_lr_scale)
        if not all(math.isfinite(rate) and rate > 0 for rate in rates):
            raise ValueError('SimVLA learning rates must be positive and finite')
        if self.tokenizer_max_length != 50:
            raise ValueError('The official SimVLA token budget is 50')

    @property
    def learning_rate(self):
        return self.optimizer_lr if self.optimizer_lr is not None else ARCHITECTURES[self.variant][-1]

    @property
    def normalization_mapping(self):
        return {'STATE': NormalizationMode.MEAN_STD, 'ACTION': NormalizationMode.MEAN_STD,
                'VISUAL': NormalizationMode.IDENTITY}

    @property
    def observation_delta_indices(self):
        return None

    @property
    def action_delta_indices(self):
        return list(range(self.chunk_size))

    @property
    def reward_delta_indices(self):
        return None

    def get_optimizer_preset(self):
        optimizer = SimVLAAdamW8bit if self.optimizer_8bit else AdamWConfig
        return optimizer(lr=self.learning_rate, betas=(0.9, 0.95), weight_decay=0.0, grad_clip_norm=1.0)

    def get_scheduler_preset(self):
        return None

    def validate_features(self):
        inputs = {name: tuple(feature.shape) for name, feature in self.input_features.items()}
        outputs = {name: tuple(feature.shape) for name, feature in self.output_features.items()}
        if inputs != {'observation.state': (6,), **dict.fromkeys(CAMERAS, (3, 480, 640))}:
            raise ValueError('SimVLA requires six model-radian state values and 640×480 Side/Wrist RGB')
        if outputs != {'action': (6,)}:
            raise ValueError('SimVLA requires six absolute model-radian action targets')
