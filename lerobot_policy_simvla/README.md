# SimVLA for LeRobot 0.4.1

The plugin uses the original SimVLA action Transformers and flow-matching paths with SO-101 state and action dimensions. Both SimVLA 1.0 variants use SmolVLM-500M-Instruct. SimVLA 2.0 uses the vision tower of SigLIP2 Large and a learned embedding over the BERT tokenizer vocabulary.

| Variant | Backbone | Action width / layers / heads | Input size |
|---|---|---|---|
| `v1_small` | SmolVLM-500M-Instruct | 768 / 12 / 12 | 384×384 |
| `v1_large` | SmolVLM-500M-Instruct | 1024 / 24 / 16 | 384×384 |
| `v2` | SigLIP2 Large | 1024 / 24 / 16 | 256×256 |

The v2 positional table accommodates both 256-token camera grids, the 50 text tokens and the full action horizon. Side RGB comes first and Wrist RGB second. Workbench's input is 640×480 RGB in `[0, 1]` and six absolute model-radian values in shoulder pan, shoulder lift, elbow flex, wrist flex, wrist roll and gripper order. The LeRobot processors apply dataset mean/std to state and action. The model applies image preprocessing. The postprocessor restores model radians before existing Workbench command checks.

## Install and select a policy

Install the plugin with the same Python that runs the Workbench backend.

```sh
python -m pip install -e './lerobot_policy_simvla[lora,adam8]'
```

Provision local Hugging Face snapshots of `HuggingFaceTB/SmolVLM-500M-Instruct` for v1, and `google/siglip2-large-patch16-256` plus the `bert-base-uncased` tokenizer (no BERT model weights required) for v2. Workbench presets discover snapshots under `~/.cache/lerobot-policy-simvla/{smolvlm,siglip2,bert}`. Absolute paths may also be entered in the training JSON. For these six-axis policies the upstream backbone is initialized from its official pretrained weights and the policy's action head is initialized for SO-101. Fine-tune or resume from a six-axis SimVLA checkpoint.

In Workbench, select **모델 학습 → 공식 Training JSON 편집 → SimVLA · v1_small / v1_large / v2**. Select a local Dataset and new output directory, enter the paths for the selected variant, set the training step budget and save the JSON and Recipe. In Sim Eval or Real Evaluation, set `execution.task_instruction` and select the saved checkpoint. Set `policy.inference_device` to `cuda` in the training configuration to record GPU inference as the checkpoint default. With multiple SimVLA evaluation environments the model is held once and each environment gets its own action queue. Chunk generation is serialized within the Worker.

The standalone CLI runs the pinned LeRobot trainer. Its process-local factory bindings fill the policy and processor dispatch that 0.4.1 lacks.

```sh
lerobot-simvla-train --config_path=/absolute/path/train_config.json \
  --policy.type=simvla --policy.variant=v1_small
```

## Memory and checkpoints

- Start at `batch_size: 1` with `precision: bf16`, `freeze_backbone: true`, `gradient_checkpointing: true`, and `optimizer_8bit: true` on CUDA. `gradient_accumulation_steps` groups microbatches into one optimizer step. The saved step and learning-rate scheduler advance once per optimizer step.
- `lora_rank` enables adapter tuning on backbone attention projections while the base remains frozen. Otherwise `freeze_backbone: false` enables full backbone training. The optimizer preset uses separate backbone, core and action rates. V2 also schedules the text group independently through its LR multiplier.
- `ema_decay` optionally tracks float32 trainable parameters on CPU for v2. It adds host memory, transfer and checkpoint costs. `use_ema_for_inference` is an explicit inference setting.
- Workbench checkpoints keep the LeRobot model and processor files, plus local backbone configuration, tokenizer and optional EMA state in `simvla_assets/`. Resume uses the standard optimizer/RNG checkpoint paths and the original Dataset identity. Keep the full checkpoint directory when moving it.

## Upstream

The adapter changes the robot feature contract and enables local assets, activation checkpointing and padding-aware training. Both model implementations use the existing PyTorch attention path. See the [license](LICENSE) and [source notice](NOTICE).

- [SimVLA 1.0 source](https://github.com/LUOyk1999/SimVLA/tree/0bf12c7209c13aa31bab7957d4f9bd2acd703539)
- [SimVLA 2.0 source](https://github.com/LUOyk1999/SimVLA2/tree/2c11f1e0030e3484e0b77696b0ccde2ea3480712)
- [LeRobot 0.4.1 trainer](https://github.com/huggingface/lerobot/blob/v0.4.1/src/lerobot/scripts/lerobot_train.py)
