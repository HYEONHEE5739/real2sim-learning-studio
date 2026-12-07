"""Adapted from the Apache-2.0 upstream v2 modeling_simvla2.py. See NOTICE."""
# Modified for the SO-101 plugin.
from __future__ import annotations

from typing import Dict, Optional

import torch


class FlowV2:
    def forward_vlm(
        self,
        pixel_values: torch.FloatTensor,                     # [B, V, C, H, W]
        image_mask: torch.Tensor | None,                            # [B, V]
        input_ids: torch.LongTensor,                         # [B, L]
        text_attention_mask: Optional[torch.Tensor] = None,  # [B, L], BERT-style 1/0
    ) -> Dict[str, torch.Tensor]:
        """Encode images with SigLIP2 and text with embedding, then concatenate.

        Pipeline (D = SigLIP2 hidden size, 1024 for siglip2-large):
          pixel_values -> SigLIP2 -> image_features [N_valid, num_patches, D]
          input_ids    -> Embedding -> text_features [B, L, D]
          concat per sample -> vlm_features [B, T_total, D]

        Returns:
          {"vlm_features": [B, T_total, D]}
          plus "vlm_attention_mask": [B, T_total] (1=attend, 0=block) when
          text_attention_mask is provided. Masks out text padding and the
          per-sample right-pad added when views vary within a batch.
        """
        B, V, C, H, W = pixel_values.shape
        device = pixel_values.device
        dtype = pixel_values.dtype

        # Only the valid views go through the vision tower.
        flat_images = pixel_values.flatten(0, 1)        # [B*V, C, H, W]
        # The policy already validated both registered cameras. None encodes
        # that fixed layout without a device-to-host boolean-mask shape query.
        flat_mask = None
        valid_images = flat_images
        if image_mask is not None:
            valid_view_mask = image_mask.bool()
            flat_mask = valid_view_mask.flatten()
            valid_images = flat_images[flat_mask]

        if valid_images.shape[0] == 0:
            raise ValueError("At least one image view must be valid.")

        # SigLIP2's position table is sized to the checkpoint's native resolution
        # (256 here), so any other image_size would fail on the shape of the add.
        # transformers short-circuits back to the un-interpolated table when the
        # patch count already matches, so this is a no-op at 256.
        vision_out = self.vision_model(
            pixel_values=valid_images,
            interpolate_pos_encoding=True,
            return_dict=True,
        )
        image_features = vision_out.last_hidden_state    # [N_valid, num_patches, D]

        text_features = self.text_embedding(input_ids)

        if flat_mask is None:
            visual = image_features.reshape(B, V * image_features.shape[1], image_features.shape[2])
            out = {"vlm_features": torch.cat((visual, text_features), dim=1)}
            if text_attention_mask is not None:
                attend = torch.ones(visual.shape[:2], device=device, dtype=torch.bool)
                text = text_attention_mask.to(device=device, dtype=torch.bool)
                out["vlm_attention_mask"] = torch.cat((attend, text), dim=1)
            return out

        # Put the image features back in their [B, V] slots, then concatenate each
        # sample's valid views with its text.
        hidden_size = image_features.shape[-1]
        num_patches = image_features.shape[1]

        full_image_features = image_features.new_zeros(B * V, num_patches, hidden_size)
        full_image_features[flat_mask] = image_features
        full_image_features = full_image_features.view(B, V, num_patches, hidden_size)

        batch_embeds = []
        batch_lens = []
        max_seq_len = 0

        for b in range(B):
            sample_img = full_image_features[b, valid_view_mask[b]].reshape(-1, hidden_size)
            sample_txt = text_features[b]
            combined = torch.cat([sample_img, sample_txt], dim=0)
            batch_embeds.append(combined)
            batch_lens.append((sample_img.shape[0], sample_txt.shape[0]))
            max_seq_len = max(max_seq_len, combined.shape[0])

        out_dtype = batch_embeds[0].dtype if len(batch_embeds) > 0 else dtype
        vlm_features = torch.zeros(B, max_seq_len, hidden_size, device=device, dtype=out_dtype)
        for b, embeds in enumerate(batch_embeds):
            vlm_features[b, :embeds.shape[0]] = embeds

        out = {"vlm_features": vlm_features}
        if text_attention_mask is not None:
            # Build [B, max_seq_len] where 1=attend, 0=block. Image slots are
            # always real (image_mask handled view-level, invalid views are
            # dropped rather than zero-padded here); text slots take the BERT
            # attention_mask; the tail past (n_img + L) is right-pad from the
            # ragged concat above and must be masked.
            attn = torch.zeros(B, max_seq_len, device=device, dtype=torch.bool)
            text_am = text_attention_mask.to(device=device, dtype=torch.bool)
            for b, (n_img_tokens, n_txt_tokens) in enumerate(batch_lens):
                if n_img_tokens > 0:
                    attn[b, :n_img_tokens] = True
                attn[b, n_img_tokens : n_img_tokens + n_txt_tokens] = text_am[b, :n_txt_tokens]
            out["vlm_attention_mask"] = attn
        return out

    def _normalize_inputs(self, action, proprio):
        return self.action_space.normalize_action(action), self.action_space.normalize_state(proprio)

    def forward(
        self,
        input_ids: torch.LongTensor,        # [B, L]
        image_input: torch.FloatTensor,      # [B, V, C, H, W]
        image_mask: torch.Tensor | None,            # [B, V]
        proprio: torch.Tensor,               # [B, dim_proprio]
        action: torch.Tensor,                # [B, T, dim_action]
        action_valid: Optional[torch.Tensor] = None,   # [B] valid action rows
        attention_mask: Optional[torch.Tensor] = None,   # [B, L] BERT text mask
    ) -> Dict[str, torch.Tensor]:
        """Flow-matching training step.

        ``action_valid`` is the per-sample count of real (non-padded) action
        rows. A chunk that runs past the end of an episode is padded with the
        final pose, and the loss drops those padded rows. When
        ``action_valid`` is None, the loss is a plain global mean.
        """
        enc = self.forward_vlm(image_input, image_mask, input_ids, attention_mask)
        action_norm, proprio_norm = self._normalize_inputs(action, proprio)
        return self._forward_flow_matching(enc, action_norm, proprio_norm, action_valid)

    @staticmethod
    def _masked_mean(
        sq_err: torch.Tensor,
        action_valid: Optional[torch.Tensor],
    ) -> torch.Tensor:
        """Mean over valid action rows.

        ``action_valid[i]`` is the number of non-padded rows for sample ``i``.
        When ``None``, this is a plain global mean. Otherwise the sum is
        divided by the number of valid elements in the batch.
        """
        if action_valid is None:
            return torch.mean(sq_err)
        H = sq_err.shape[1]
        steps = torch.arange(H, device=sq_err.device).view(1, -1)
        keep = (steps < action_valid.to(sq_err.device).view(-1, 1)).unsqueeze(-1)
        keep = keep.expand_as(sq_err)
        denom = keep.sum().clamp(min=1)
        return (sq_err * keep).sum() / denom

    def _forward_flow_matching(self, enc, action_norm, proprio_norm, action_valid=None) -> Dict[str, torch.Tensor]:
        """1) t ~ Beta(1.5, 1)  2) x_t = t*noise + (1-t)*x0  3) target noise - x0."""
        B = action_norm.shape[0]
        device = action_norm.device

        beta_dist = torch.distributions.Beta(
            torch.tensor(1.5, device=device),
            torch.tensor(1.0, device=device),
            validate_args=False,
        )
        t = beta_dist.sample((B,)) * 0.999 + 0.001

        noise = torch.randn_like(action_norm)
        t_expanded = t.view(-1, 1, 1)
        x_t = t_expanded * noise + (1 - t_expanded) * action_norm
        u_t = noise - action_norm

        v_t = self.transformer(
            vlm_features=enc["vlm_features"],
            vlm_attention_mask=enc.get("vlm_attention_mask"),
            action_with_noise=x_t,
            t=t,
            proprio=proprio_norm,
        )
        return {"velocity_loss": self._masked_mean(
            torch.square(v_t - u_t), action_valid,
        )}

    @torch.no_grad()
    def generate_actions(
        self,
        input_ids: torch.LongTensor,
        image_input: torch.FloatTensor,
        image_mask: torch.Tensor | None,
        proprio: torch.Tensor,
        steps: int = 10,
        attention_mask: Optional[torch.Tensor] = None,
    ) -> torch.Tensor:
        """Flow-matching inference."""
        self.eval()
        enc = self.forward_vlm(image_input, image_mask, input_ids, attention_mask)

        B = input_ids.shape[0]
        D = self.action_space.dim_action
        proprio_norm = self.action_space.normalize_state(proprio)

        x_0 = self._sample_flow_matching(
            enc, proprio_norm, B, D, proprio.device, proprio.dtype, steps,
        )
        return self.action_space.postprocess(x_0)

    def _sample_flow_matching(self, enc, proprio_norm, B, D, device, dtype, steps):
        """Euler integration from t=1 down to t=0."""
        steps = max(1, int(steps))
        dt = -1.0 / steps

        x_t = torch.randn(B, self.num_actions, D, device=device, dtype=dtype)
        t = 1.0

        while t > -dt / 2:
            t_tensor = torch.full((B,), t, device=device, dtype=dtype)
            v_t = self.transformer(
                vlm_features=enc["vlm_features"],
                vlm_attention_mask=enc.get("vlm_attention_mask"),
                action_with_noise=x_t,
                proprio=proprio_norm,
                t=t_tensor,
            )
            x_t = x_t + dt * v_t
            t = t + dt
        return x_t
