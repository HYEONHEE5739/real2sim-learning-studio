"""Adapted from the Apache-2.0 upstream v1 modeling_smolvlm_vla.py. See NOTICE."""
# Modified for the SO-101 plugin.
from __future__ import annotations

from typing import Dict, Optional

import torch


class FlowV1:
    def forward_vlm_efficient(
        self,
        pixel_values: torch.FloatTensor,    # [B, V, C, H, W] - Already preprocessed
        image_mask: torch.Tensor | None,           # [B, V]
        input_ids: torch.LongTensor | None = None,  # [B, L] - Pre-tokenized text
    ) -> Dict[str, torch.Tensor]:
        """
        Efficient VLM forward for training - uses FULL VLM to fuse vision and language.

        Key improvement: Uses complete VLM forward (vision encoder + language model)
        to get features that fuse visual and linguistic information, rather than
        just using the vision encoder alone.

        Pipeline:
          pixel_values → vision_encoder → image_features
                                               ↓
          input_ids → text_embeddings ─────────┤
                                               ↓
                                 [image_feats, text_embeds] (concat)
                                               ↓
                                 language_model forward
                                               ↓
                                 fused VLM features → return

        Returns:
          { "vlm_features": [B, T_enc, D] }
        """
        if pixel_values.dim() == 6:
            if pixel_values.size(2) == 1:
                pixel_values = pixel_values.squeeze(2)
            else:
                pixel_values = pixel_values[:, :, 0]
        B, V, C, H, W = pixel_values.shape
        device = pixel_values.device
        dtype = pixel_values.dtype

        # ========== Step 1: Get vision features ==========
        # Flatten images: [B, V, C, H, W] -> [B*V, C, H, W]
        flat_images = pixel_values.flatten(0, 1)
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

        # Encode images through SmolVLM's vision encoder (SigLIP)
        vision_outputs = self.vlm.model.vision_model(
            pixel_values=valid_images,
            output_hidden_states=False,
            return_dict=True,
        )

        # Get image features and project to LM space
        image_features = vision_outputs.last_hidden_state  # [num_valid, num_patches, vision_hidden]

        # Project to language model space using the connector/projector
        if hasattr(self.vlm.model, 'connector'):
            image_features = self.vlm.model.connector(image_features)
        elif hasattr(self.vlm.model, 'multi_modal_projector'):
            image_features = self.vlm.model.multi_modal_projector(image_features)

        # ========== Step 2: Get text embeddings ==========
        # Idefics3 (SmolVLM) uses 'text_model' instead of 'language_model'
        text_embeds = self.vlm.model.text_model.get_input_embeddings()(input_ids)  # [B, L, D]

        # ========== Step 3: Build combined sequence per sample ==========
        # For each sample, concatenate: [image_features_view1, ..., image_features_viewN, text_embeds]
        hidden_size = image_features.shape[-1]
        num_patches = image_features.shape[1]

        if flat_mask is None:
            padded_inputs_embeds = torch.cat((image_features.reshape(B, V * num_patches, hidden_size),
                                              text_embeds), dim=1).to(dtype)
            attention_mask = torch.ones(padded_inputs_embeds.shape[:2], device=device, dtype=torch.long)
        else:
            # Reconstruct image features with batch structure
            full_image_features = image_features.new_zeros(B * V, num_patches, hidden_size)
            full_image_features[flat_mask] = image_features
            full_image_features = full_image_features.view(B, V, num_patches, hidden_size)

            batch_inputs_embeds = []
            max_seq_len = 0

            for b in range(B):
                # Get valid image features for this sample
                sample_image_feats = full_image_features[b, valid_view_mask[b]]  # [num_valid, num_patches, D]
                sample_image_feats = sample_image_feats.reshape(-1, hidden_size)  # [num_valid*num_patches, D]

                # Get text embeddings for this sample
                sample_text_embeds = text_embeds[b]  # [L, D]

                # Concatenate: [image_features, text_embeds]
                combined = torch.cat([sample_image_feats, sample_text_embeds], dim=0)  # [T, D]
                batch_inputs_embeds.append(combined)
                max_seq_len = max(max_seq_len, combined.shape[0])

            # ========== Step 4: Pad and stack ==========
            padded_inputs_embeds = torch.zeros(B, max_seq_len, hidden_size, device=device, dtype=dtype)
            attention_mask = torch.zeros(B, max_seq_len, device=device, dtype=torch.long)

            for b, embeds in enumerate(batch_inputs_embeds):
                seq_len = embeds.shape[0]
                padded_inputs_embeds[b, :seq_len] = embeds
                attention_mask[b, :seq_len] = 1

        # ========== Step 5: Forward through text model (Idefics3/SmolVLM) ==========
        # This fuses visual and linguistic information through the full transformer
        lm_outputs = self.vlm.model.text_model(
            inputs_embeds=padded_inputs_embeds,
            use_cache=False,
            attention_mask=attention_mask,
            output_hidden_states=False,
            return_dict=True,
        )

        # Use the last hidden state as VLM features
        # This now contains fused vision-language representations
        vlm_features = lm_outputs.last_hidden_state  # [B, max_seq_len, D]

        return {"vlm_features": vlm_features}

    def forward(
        self,
        input_ids: torch.LongTensor,        # [B, L] - tokenized language instruction
        image_input: torch.FloatTensor,     # [B, V, C, H, W]
        image_mask: torch.Tensor | None,           # [B, V]
        proprio: torch.Tensor,              # [B, dim_proprio]
        action: torch.Tensor,               # [B, T=num_actions, D=dim_action]
        action_valid: torch.Tensor | None = None,
    ) -> Dict[str, torch.Tensor]:
        """
        Flow Matching training.

        1) Time sampling: t ~ Beta(1.5, 1) * 0.999 + 0.001
        2) Interpolation: x_t = t * noise + (1-t) * actions
        3) Target: velocity u_t = noise - actions
        4) Model predicts v_t, compute MSE(v_t, u_t)
        """
        enc = self.forward_vlm_efficient(image_input, image_mask, input_ids)

        B = input_ids.shape[0]
        device = input_ids.device

        # Beta(1.5, 1) time sampling
        beta_dist = torch.distributions.Beta(
            torch.tensor(1.5, device=device),
            torch.tensor(1.0, device=device),
            validate_args=False,
        )
        t = beta_dist.sample((B,)) * 0.999 + 0.001

        # Normalize action and proprio
        if hasattr(self.action_space, 'normalize_action'):
            action_norm = self.action_space.normalize_action(action)
        elif hasattr(self.action_space, 'normalize'):
            action_norm = self.action_space.normalize(action)
        else:
            action_norm = action

        if hasattr(self.action_space, 'normalize_state'):
            proprio_norm = self.action_space.normalize_state(proprio)
        elif hasattr(self.action_space, 'normalize'):
            proprio_norm = self.action_space.normalize(proprio)
        else:
            proprio_norm = proprio

        # Flow Matching
        noise = torch.randn_like(action_norm)
        t_expanded = t.view(-1, 1, 1)
        x_t = t_expanded * noise + (1 - t_expanded) * action_norm
        u_t = noise - action_norm

        # Model prediction (no aux_visual_inputs for SmolVLM)
        v_t = self.transformer(
            vlm_features=enc["vlm_features"],
            action_with_noise=x_t,
            t=t,
            proprio=proprio_norm,
        )

        # MSE loss
        squared_error = torch.square(v_t - u_t)
        if action_valid is not None:
            keep = torch.arange(squared_error.shape[1], device=device)[None, :] < action_valid[:, None]
            velocity_loss = (squared_error * keep[..., None]).sum() / (keep.sum() * squared_error.shape[-1]).clamp_min(1)
        else:
            velocity_loss = squared_error.mean()

        return {"velocity_loss": velocity_loss}

    @torch.no_grad()
    def generate_actions(
        self,
        input_ids: torch.LongTensor,
        image_input: torch.FloatTensor,
        image_mask: torch.Tensor | None,
        proprio: torch.Tensor,
        steps: int = 10,
    ) -> torch.Tensor:
        """
        Flow Matching inference (Euler integration).

        1) Initialize x_t = noise (t=1)
        2) Loop t from 1 to 0:
           - Model predicts velocity v_t
           - Euler update: x_t = x_t + dt * v_t
        3) Final x_0 ≈ target action
        """
        self.eval()
        enc = self.forward_vlm_efficient(image_input, image_mask, input_ids)

        B = input_ids.shape[0]
        D = self.action_space.dim_action
        device = proprio.device
        dtype = proprio.dtype

        # Normalize proprio
        if hasattr(self.action_space, 'normalize_state'):
            proprio_norm = self.action_space.normalize_state(proprio)
        elif hasattr(self.action_space, 'normalize'):
            proprio_norm = self.action_space.normalize(proprio)
        else:
            proprio_norm = proprio

        # Euler integration
        steps = max(1, int(steps))
        dt = -1.0 / steps

        x_t = torch.randn(B, self.num_actions, D, device=device, dtype=dtype)
        t = 1.0

        while t > -dt / 2:
            t_tensor = torch.full((B,), t, device=device, dtype=dtype)

            v_t = self.transformer(
                vlm_features=enc["vlm_features"],
                action_with_noise=x_t,
                proprio=proprio_norm,
                t=t_tensor,
            )

            x_t = x_t + dt * v_t
            t = t + dt

        return self.action_space.postprocess(x_t)
