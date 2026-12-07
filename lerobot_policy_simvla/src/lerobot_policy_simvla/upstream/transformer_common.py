"""Shared concat action transformer from the vendored SimVLA v1/v2 implementations."""
import math

import torch
import torch.nn as nn
from torch.utils.checkpoint import checkpoint


def basic_init(module: nn.Module) -> None:
    """Xavier-uniform for ``nn.Linear`` weights, zero bias."""
    if isinstance(module, nn.Linear):
        nn.init.xavier_uniform_(module.weight)
        if module.bias is not None:
            nn.init.constant_(module.bias, 0.0)


def timestep_embedding(t: torch.Tensor, dim: int, max_period: int = 100) -> torch.Tensor:
    """Sinusoidal timestep embedding (same convention as DiT / DDPM)."""
    half = dim // 2
    freqs = torch.exp(
        -math.log(max_period)
        * torch.arange(start=0, end=half, dtype=t.dtype, device=t.device)
        / half
    )
    args = t[:, None] * freqs[None]
    embedding = torch.cat([torch.cos(args), torch.sin(args)], dim=-1)
    if dim % 2 == 1:
        embedding = torch.cat([embedding, torch.zeros_like(embedding[:, :1])], dim=-1)
    return embedding


class ConcatBlock(nn.Module):
    """Standard Transformer block (pre-LN)."""

    attention_type: type[nn.Module]
    mlp_type: type[nn.Module]

    def __init__(self, hidden_size: int, num_heads: int, mlp_ratio: float = 4.0) -> None:
        super().__init__()
        self.norm1 = nn.LayerNorm(hidden_size)
        self.norm2 = nn.LayerNorm(hidden_size)
        self.attn = self.attention_type(hidden_size, num_heads=num_heads, qkv_bias=True, attn_drop=0.1)
        self.mlp = self.mlp_type(
            in_features=hidden_size,
            hidden_features=int(hidden_size * mlp_ratio),
            drop=0.1,
        )

    def forward(self, x: torch.Tensor, attn_mask: torch.Tensor | None = None) -> torch.Tensor:
        kwargs = {"attn_mask": attn_mask} if attn_mask is not None else {}
        x = x + self.attn(self.norm1(x), **kwargs)
        x = x + self.mlp(self.norm2(x))
        return x


class ConcatActionTransformer(nn.Module):
    """Register modules under the original checkpoint names and in the original order."""

    block_type: type[nn.Module]
    supports_vlm_mask = False

    def _init_concat(self, hidden_size, vlm_hidden_size, depth, num_heads, mlp_ratio,
                     dim_action, dim_propio, dim_time, max_len_seq):
        self.blocks = nn.ModuleList(
            [self.block_type(hidden_size, num_heads, mlp_ratio=mlp_ratio) for _ in range(depth)]
        )
        self.vlm_proj = nn.Linear(vlm_hidden_size, hidden_size)

        self.pos_emb = nn.Parameter(torch.zeros(1, max_len_seq, hidden_size), requires_grad=True)
        nn.init.normal_(self.pos_emb, std=0.02)

        self.norm = nn.LayerNorm(hidden_size)

        action_input_dim = dim_action + dim_time + dim_propio
        self.action_encoder = nn.Linear(action_input_dim, hidden_size)
        self.action_decoder = nn.Linear(hidden_size, dim_action)

    def _forward_concat(self, vlm_features, action_with_noise, proprio, t, vlm_attention_mask=None):
        B, num_actions = action_with_noise.shape[:2]

        # Encode (action + proprio + time) into per-step tokens.
        time_emb = timestep_embedding(t, self.dim_time)
        time_tokens = time_emb.unsqueeze(1).expand(B, num_actions, self.dim_time)
        proprio_tokens = proprio.unsqueeze(1).expand(B, num_actions, proprio.shape[-1])

        action_tokens = torch.cat([action_with_noise, proprio_tokens, time_tokens], dim=-1)
        x = self.action_encoder(action_tokens)  # [B, N, H]

        # Concat VLM features and add positional embedding.
        x = torch.cat([x, self.vlm_proj(vlm_features)], dim=1)
        seq_len = x.shape[1]
        if seq_len > self.pos_emb.shape[1]:
            composition = (
                f" (action={num_actions}, vlm={vlm_features.shape[1]})" if self.supports_vlm_mask else ""
            )
            raise ValueError(
                f"Sequence length {seq_len}{composition} exceeds max_len_seq={self.pos_emb.shape[1]}."
            )
        x = x + self.pos_emb[:, :seq_len, :]

        # Build key-padding mask over the concatenated stream, if provided.
        attn_mask = None
        if vlm_attention_mask is not None:
            if vlm_attention_mask.shape != vlm_features.shape[:2]:
                raise ValueError(
                    "vlm_attention_mask shape must match vlm_features[:2], "
                    f"got {tuple(vlm_attention_mask.shape)} and {tuple(vlm_features.shape[:2])}."
                )
            token_valid = torch.cat(
                [
                    torch.ones(B, num_actions, device=x.device, dtype=torch.bool),
                    vlm_attention_mask.to(device=x.device, dtype=torch.bool),
                ],
                dim=1,
            )
            # Convention (see Attention.forward): True = block.
            attn_mask = (~token_valid)[:, None, None, :]

        kwargs = {"attn_mask": attn_mask} if self.supports_vlm_mask else {}
        for block in self.blocks:
            if self.training and getattr(self, "gradient_checkpointing", False):
                x = checkpoint(block, x, use_reentrant=False, **kwargs)
            else:
                x = block(x, **kwargs)

        return self.action_decoder(self.norm(x[:, :num_actions]))
