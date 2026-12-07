"""LeRobot policy around the upstream SimVLA encoders, heads and flow objectives."""
from collections import OrderedDict, deque
from copy import copy
from pathlib import Path
from threading import Lock
import json

import torch
from torch import nn
import torch.nn.functional as F
from lerobot.configs.policies import PreTrainedConfig
from lerobot.policies.pretrained import PreTrainedPolicy
from transformers import AutoConfig, AutoModelForImageTextToText, AutoTokenizer, SiglipVisionModel

from .configuration_simvla import ARCHITECTURES, CAMERAS, SimVLAConfig
from .upstream.flow_v1 import FlowV1
from .upstream.flow_v2 import FlowV2
from .upstream.transformer_v1 import SmolVLMActionTransformer
from .upstream.transformer_v2 import ActionTransformer


class NormalizedSO101:
    """The LeRobot processors own normalization. All six joints are continuous."""

    dim_action = 6

    @staticmethod
    def normalize_action(value):
        return value

    normalize_state = normalize_action
    postprocess = normalize_action


class SimVLA1Core(FlowV1, nn.Module):
    def __init__(self, backbone, config):
        super().__init__()
        self.vlm = backbone
        self.num_actions = config.chunk_size
        self.action_space = NormalizedSO101()
        width, depth, heads, _, _ = ARCHITECTURES[config.variant]
        self.transformer = SmolVLMActionTransformer(
            width, backbone.config.text_config.hidden_size, depth, heads, dim_action=6,
            dim_propio=6, max_len_seq=512, use_adaln=False,
        )


class SimVLA2Core(FlowV2, nn.Module):
    def __init__(self, backbone, config):
        super().__init__()
        self.vision_model = backbone
        backbone.vision_model.use_head = False
        if hasattr(backbone.vision_model, 'head'):
            del backbone.vision_model.head
        self.num_actions = config.chunk_size
        self.action_space = NormalizedSO101()
        width, depth, heads, _, _ = ARCHITECTURES['v2']
        feature_width = backbone.config.hidden_size
        self.text_embedding = nn.Embedding(30522, feature_width)
        # The official v2 LIBERO recipe uses a 1024-position table.
        sequence = 2 * (backbone.config.image_size // backbone.config.patch_size) ** 2
        sequence += config.tokenizer_max_length + config.chunk_size
        if sequence > 1024:
            raise ValueError('SimVLA v2 action horizon exceeds the upstream sequence budget')
        self.transformer = ActionTransformer(
            width, feature_width, depth, heads, dim_action=6, dim_propio=6,
            max_len_seq=1024, num_actions=config.chunk_size,
        )


class SimVLAPolicy(PreTrainedPolicy):
    config_class = SimVLAConfig
    name = 'simvla'

    def __init__(self, config, *, checkpoint=None, **kwargs):
        super().__init__(config)
        config.validate_features()
        is_v2 = config.variant == 'v2'
        bundle = Path(checkpoint) / 'simvla_assets' if checkpoint else None
        backbone_path = bundle / 'backbone' if bundle else Path(config.backbone_path)
        tokenizer_path = bundle / 'tokenizer' if bundle else Path(config.tokenizer_path or config.backbone_path)
        if not (backbone_path / 'config.json').is_file():
            raise ValueError('Select an explicit local official SimVLA backbone snapshot')
        self.tokenizer = AutoTokenizer.from_pretrained(tokenizer_path, local_files_only=True, trust_remote_code=False)
        if is_v2 and len(self.tokenizer) != 30522:
            raise ValueError('SimVLA v2 requires the official bert-base-uncased vocabulary')
        if is_v2:
            if bundle:
                from transformers import SiglipVisionConfig
                vision_config = SiglipVisionConfig.from_pretrained(backbone_path, local_files_only=True)
                backbone = SiglipVisionModel(vision_config)
            else:
                backbone = SiglipVisionModel.from_pretrained(backbone_path, local_files_only=True, attn_implementation='sdpa')
            self.core = SimVLA2Core(backbone, config)
            default_stats = ([.485, .456, .406], [.229, .224, .225])
        else:
            if bundle:
                vlm_config = AutoConfig.from_pretrained(backbone_path, local_files_only=True)
                backbone = AutoModelForImageTextToText.from_config(vlm_config, attn_implementation='sdpa')
            else:
                backbone = AutoModelForImageTextToText.from_pretrained(
                    backbone_path, local_files_only=True, trust_remote_code=False, attn_implementation='sdpa')
            self.core = SimVLA1Core(backbone, config)
            image_params = bundle / 'image.json' if bundle else backbone_path / 'preprocessor_config.json'
            with image_params.open() as stream:
                stats = json.load(stream)
            default_stats = (stats['image_mean'], stats['image_std'])
        self._image_stats = dict(zip(('image_mean', 'image_std'), default_stats))
        self.register_buffer('image_mean', torch.tensor(default_stats[0]).view(1, 1, 3, 1, 1), persistent=False)
        self.register_buffer('image_std', torch.tensor(default_stats[1]).view(1, 1, 3, 1, 1), persistent=False)

        if config.freeze_backbone or config.lora_rank:
            backbone.requires_grad_(False)
            if config.precision == 'bf16' and torch.device(config.device).type == 'cuda':
                backbone.to(dtype=torch.bfloat16)
        if config.lora_rank:
            from peft import LoraConfig, inject_adapter_in_model
            inject_adapter_in_model(
                LoraConfig(r=config.lora_rank, lora_alpha=2 * config.lora_rank,
                           target_modules=['q_proj', 'k_proj', 'v_proj', 'o_proj', 'out_proj']),
                backbone,
            )
        if config.gradient_checkpointing and (not config.freeze_backbone or config.lora_rank):
            backbone.gradient_checkpointing_enable(gradient_checkpointing_kwargs={'use_reentrant': False})
        self.core.transformer.gradient_checkpointing = config.gradient_checkpointing
        self._ema = {}
        self._token_cache = OrderedDict()
        self._rollout_lock = Lock()
        self.reset()
        if checkpoint is None:
            self.update()

    @property
    def backbone(self):
        return self.core.vision_model if self.config.variant == 'v2' else self.core.vlm

    def train(self, mode=True):
        super().train(mode)
        if self.config.freeze_backbone and not self.config.lora_rank:
            self.backbone.eval()
        return self

    def reset(self):
        self._action_queue = deque(maxlen=self.config.n_action_steps)

    def fork_for_rollout(self):
        if self.training:
            raise ValueError('SimVLA rollout can share only an evaluation model')
        replica = copy(self)
        replica.reset()
        return replica

    def _task_tokens(self, instructions):
        cache = getattr(self, '_token_cache', None)
        if cache is None:
            cache = self._token_cache = OrderedDict()
        length = self.config.tokenizer_max_length
        keys = [(instruction, length) for instruction in instructions]
        unique = dict.fromkeys(keys)
        missing = [key for key in unique if key not in cache]
        if missing:
            tokens = self.tokenizer([text for text, _ in missing], max_length=length,
                                    padding='max_length', truncation=True, return_tensors='pt')
            for key, ids, mask in zip(missing, tokens['input_ids'], tokens['attention_mask']):
                cache[key] = ids.clone(), mask.clone()
        for key in unique:
            cache.move_to_end(key)
        ids, masks = zip(*(cache[key] for key in keys))
        while len(cache) > 128:
            cache.popitem(last=False)
        return torch.stack(ids), torch.stack(masks)

    def _inputs(self, batch):
        cameras = torch.stack([batch[key] for key in CAMERAS], dim=1)
        state = batch['observation.state']
        size = ARCHITECTURES[self.config.variant][3]
        dtype = next(self.backbone.parameters()).dtype
        pixels = F.interpolate(cameras.flatten(0, 1), (size, size), mode='bicubic',
                               align_corners=False, antialias=self.config.variant != 'v2')
        pixels = pixels.reshape(state.shape[0], len(CAMERAS), 3, size, size)
        pixels = ((pixels - self.image_mean) / self.image_std).to(dtype)
        instructions = batch.get('task')
        if not isinstance(instructions, (list, tuple)) or len(instructions) != len(state) or any(
                not isinstance(task, str) or not task.strip() for task in instructions):
            raise ValueError('A task instruction is required for each SimVLA observation')
        ids, mask = self._task_tokens(instructions)
        kwargs = {'attention_mask': mask.to(state.device)} if (
            self.config.variant == 'v2' and self.config.v2_mask_text_padding) else {}
        return {
            'input_ids': ids.to(state.device), 'image_input': pixels, 'proprio': state,
            'image_mask': None,
            **kwargs,
        }

    def _autocast(self, batch):
        device = batch['observation.state'].device.type
        return torch.autocast(device, dtype=torch.bfloat16,
                              enabled=device == 'cuda' and self.config.precision == 'bf16')

    def forward(self, batch, *, scalar_metrics=True):
        valid = (~batch['action_is_pad']).sum(dim=1) if 'action_is_pad' in batch else None
        with self._autocast(batch):
            metrics = self.core(**self._inputs(batch), action=batch['action'], action_valid=valid)
        loss = metrics['velocity_loss']
        metric = loss.detach()
        return loss, {'velocity_loss': metric.item() if scalar_metrics else metric}

    @torch.no_grad()
    def predict_action_chunk(self, batch, **kwargs):
        with self._rollout_lock, self._autocast(batch):
            return self.core.generate_actions(**self._inputs(batch), steps=self.config.flow_steps).float()

    @torch.no_grad()
    def select_action(self, batch, **kwargs):
        if not self._action_queue:
            chunk = self.predict_action_chunk(batch)[:, :self.config.n_action_steps]
            self._action_queue.extend(chunk.transpose(0, 1))
        return self._action_queue.popleft()

    def get_optim_params(self):
        config = self.config
        rates = {'vision_language': config.backbone_lr_scale, 'text_embedding': config.v2_text_lr_scale,
                 'transformer_core': config.v2_core_lr_scale, 'action_head': 1.0}
        groups = {name: [] for name in rates}
        for name, parameter in self.core.named_parameters():
            if not parameter.requires_grad:
                continue
            if name.startswith(('vlm.', 'vision_model.')):
                group = 'vision_language'
            elif name.startswith('text_embedding.'):
                group = 'text_embedding'
            elif not name.startswith(
                    ('transformer.action_encoder.', 'transformer.action_decoder.')):
                group = 'transformer_core'
            else:
                group = 'action_head'
            groups[group].append(parameter)
        if config.variant != 'v2':
            rates['transformer_core'] = 1.0
        return [{'name': name, 'params': params, 'lr': config.learning_rate * rates[name]}
                for name, params in groups.items() if params]

    @torch.no_grad()
    def update(self):
        if not self.config.ema_decay:
            return
        parameters = [(name, param.detach()) for name, param in self.named_parameters() if param.requires_grad]
        if not parameters:
            return
        device = parameters[0][1].device
        if getattr(self, '_ema_parameter_device', None) != device:
            self._ema_parameter_device = device
            self._ema_device = torch.device('cpu')
            if device.type == 'cuda':
                shadow_bytes = 4 * sum(param.numel() for _, param in parameters)
                free_bytes, _ = torch.cuda.mem_get_info(device)
                # Keep most free memory for the next batch and the decoder.
                if shadow_bytes <= free_bytes // 4:
                    self._ema_device = device
        weight = 1 - self.config.ema_decay
        shadows, values = [], []
        for name, param in parameters:
            shadow = self._ema.get(name)
            if shadow is None:
                self._ema[name] = param.to(device=self._ema_device, dtype=torch.float32, copy=True)
                continue
            shadow = self._ema[name] = shadow.to(self._ema_device)
            value = param.to(device=self._ema_device, dtype=torch.float32)
            if self._ema_device.type == 'cuda' and param.dtype == torch.float32:
                shadows.append(shadow)
                values.append(value)
            else:
                shadow.lerp_(value, weight)
        if shadows:
            torch._foreach_lerp_(shadows, values, weight)

    def _save_pretrained(self, save_directory):
        from safetensors.torch import save_file

        super()._save_pretrained(save_directory)
        bundle = Path(save_directory) / 'simvla_assets'
        self.backbone.config.save_pretrained(bundle / 'backbone')
        self.tokenizer.save_pretrained(bundle / 'tokenizer')
        (bundle / 'image.json').write_text(json.dumps(self._image_stats), encoding='utf-8')
        if self._ema:
            save_file({name: value.cpu() for name, value in self._ema.items()}, str(bundle / 'ema.safetensors'))

    @classmethod
    def from_pretrained(cls, pretrained_name_or_path, *, config=None, local_files_only=True,
                        strict=True, load_ema=False, **kwargs):
        from safetensors.torch import load_file

        folder = Path(pretrained_name_or_path)
        if not (folder / 'simvla_assets' / 'backbone' / 'config.json').is_file():
            raise ValueError('A local six-axis SimVLA checkpoint with its tokenizer and backbone config is required')
        config = config or PreTrainedConfig.from_pretrained(folder, local_files_only=True)
        if not isinstance(config, SimVLAConfig):
            raise ValueError('Checkpoint policy type must be simvla')
        model = super().from_pretrained(folder, config=config, local_files_only=True, strict=strict,
                                        checkpoint=folder, **kwargs)
        ema_file = folder / 'simvla_assets' / 'ema.safetensors'
        if ema_file.is_file():
            model._ema = load_file(str(ema_file), device='cpu')
        if load_ema and config.use_ema_for_inference:
            if not model._ema:
                raise ValueError('This SimVLA checkpoint has no EMA weights')
            with torch.no_grad():
                for name, parameter in model.named_parameters():
                    if name in model._ema:
                        parameter.copy_(model._ema[name])
        return model
