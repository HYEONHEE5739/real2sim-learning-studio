# Modified to expose activation checkpointing in the LeRobot plugin.
"""Action transformer for SimVLA2.

Fixed recipe:
  * concat conditioning: VLM features projected into ``hidden_size`` and
    concatenated with the (action + proprio + time) tokens
  * flow-matching head: action tokens are the noisy inputs, the model
    predicts the velocity ``noise - x0``

  x_action = encode([action_noise, proprio, time_emb])   # [B, num_actions, H]
  x_vlm    = vlm_proj(vlm_features)                      # [B, T_vlm,  H]
  x        = cat([x_action, x_vlm]) + pos_emb
  y        = decode(norm(blocks(x)))[:, :num_actions]    # velocity
"""
from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as F
from .transformer_common import ConcatActionTransformer, ConcatBlock, basic_init, timestep_embedding


class Mlp(nn.Module):
    """MLP used in ViT-style blocks."""

    def __init__(self, in_features: int, hidden_features: int, drop: float = 0.0) -> None:
        super().__init__()
        self.fc1 = nn.Linear(in_features, hidden_features)
        self.act = nn.GELU(approximate="tanh")
        self.drop1 = nn.Dropout(drop)
        self.fc2 = nn.Linear(hidden_features, in_features)
        self.drop2 = nn.Dropout(drop)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.fc1(x)
        x = self.act(x)
        x = self.drop1(x)
        x = self.fc2(x)
        x = self.drop2(x)
        return x


class Attention(nn.Module):
    """Multi-Head Self-Attention on PyTorch's fused SDPA."""

    def __init__(
        self,
        dim: int,
        num_heads: int = 8,
        qkv_bias: bool = False,
        attn_drop: float = 0.0,
        proj_drop: float = 0.0,
    ) -> None:
        super().__init__()
        assert dim % num_heads == 0, "dim should be divisible by num_heads"
        self.num_heads = num_heads
        self.head_dim = dim // num_heads

        self.qkv = nn.Linear(dim, dim * 3, bias=qkv_bias)
        self.attn_drop = nn.Dropout(attn_drop)
        self.proj = nn.Linear(dim, dim)
        self.proj_drop = nn.Dropout(proj_drop)

    def forward(self, x: torch.Tensor, attn_mask: torch.Tensor | None = None) -> torch.Tensor:
        B, T, C = x.shape
        qkv = (
            self.qkv(x)
            .reshape(B, T, 3, self.num_heads, self.head_dim)
            .permute(2, 0, 3, 1, 4)
        )
        q, k, v = qkv.unbind(0)

        if attn_mask is not None:
            attn_mask = attn_mask.to(device=x.device, dtype=torch.bool)
            if attn_mask.dim() == 2:
                attn_mask = attn_mask.unsqueeze(0).unsqueeze(0)
            elif attn_mask.dim() == 3:
                attn_mask = attn_mask.unsqueeze(1)
            elif attn_mask.dim() != 4:
                raise ValueError(
                    f"attn_mask must have rank 2, 3, or 4, got {attn_mask.dim()}."
                )

        # SDPA's boolean mask means True = attend, so invert our True = block.
        x = F.scaled_dot_product_attention(
            q, k, v,
            attn_mask=~attn_mask if attn_mask is not None else None,
            dropout_p=self.attn_drop.p if self.training else 0.0,
        )

        x = x.transpose(1, 2).reshape(B, T, C)
        x = self.proj(x)
        x = self.proj_drop(x)
        return x


class TransformerBlock(ConcatBlock):
    attention_type = Attention
    mlp_type = Mlp


class ActionTransformer(ConcatActionTransformer):
    """Concat-conditioned Transformer for SimVLA2's flow-matching action head.

    Layout per step:
      x = cat([action_encoder([noise, proprio, time_emb]),  vlm_proj(vlm)])
      x = x + pos_emb
      y = action_decoder(norm(blocks(x)))[:, :num_actions]
    """

    block_type = TransformerBlock
    supports_vlm_mask = True

    def __init__(
        self,
        hidden_size: int = 1024,
        vlm_hidden_size: int = 1024,
        depth: int = 24,
        num_heads: int = 16,
        mlp_ratio: float = 4.0,
        dim_action: int = 26,
        dim_propio: int = 21,
        dim_time: int = 32,
        max_len_seq: int = 1024,
        num_actions: int = 10,
    ) -> None:
        super().__init__()
        self.hidden_size = hidden_size
        self.dim_action = dim_action
        self.dim_time = dim_time
        self.num_actions = num_actions

        self._init_concat(hidden_size, vlm_hidden_size, depth, num_heads, mlp_ratio,
                          dim_action, dim_propio, dim_time, max_len_seq)
        self.apply(basic_init)

    def forward(
        self,
        vlm_features: torch.Tensor,                      # [B, T_vlm, D_vlm]
        vlm_attention_mask: torch.Tensor | None = None,  # [B, T_vlm], True = attend
        action_with_noise: torch.Tensor | None = None,   # [B, num_actions, dim_action]
        proprio: torch.Tensor | None = None,             # [B, dim_proprio]
        t: torch.Tensor | None = None,                   # [B]
    ) -> torch.Tensor:
        """Predict velocity of the flow-matching action chunk.

        Returns
        -------
        Tensor: predicted velocity, shape ``[B, num_actions, dim_action]``
        """
        return self._forward_concat(vlm_features, action_with_noise, proprio, t, vlm_attention_mask)
