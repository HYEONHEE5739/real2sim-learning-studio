# Real2Sim Learning Studio

A Qt Workbench for building simulation scenes from real observations, collecting
and curating demonstrations, training LeRobot policies, and evaluating them in
simulation or with a supervised SO-101 Follower.

| Package | Responsibility |
|---|---|
| [scene_contract](scene_contract/) | Scene package integrity, frame and calibration bindings, and shared SO-101 math |
| [real2sim_builder](real2sim_builder/) | Scene authoring and Refit, Object Library, review evidence, and native MuJoCo/Isaac exports |
| [robot_learning_workbench](robot_learning_workbench/) | Studio, Recipe preparation and workers, teleoperation, data generation, training, and policy evaluation |

The repository ships source and configuration examples. Supply your own authorized
Scene packages, robot assets, calibrated device, and SDK environments. The
[external assets guide](docs/external-assets.md) records the separate inputs and
the local evidence used by some development tests.

## Start Studio

Use existing Qt and backend Python environments. The local package installation
order is `scene_contract`, `real2sim_builder`, then `robot_learning_workbench`.
Install the optional `lerobot_policy_simvla` package if you use that policy family.
The packages list their dependencies in their respective `pyproject.toml` files.

```bash
QT_PYTHON=/path/to/qt/python BACKEND_PYTHON=/path/to/backend/python \
  WORKBENCH_WORKSPACE=/path/to/workbench_runs ./run_workbench_ui.sh
```

For Isaac workflows, provision Isaac Sim and Isaac Lab and set `ISAACLAB_ROOT`
to your existing installation when required. The launcher also supports local
defaults when the environment variables are omitted. [Run launcher](run_workbench_ui.sh)

## Create a Scene and train a policy

1. In **Scene Prepare**, open a Project, select the robot rig, and add Scene
   photos, Model References, and a memo. The Project autosaves these inputs.
   Capture synchronized Side/Wrist and measured joint data when available.
   Open **Scene 만들기** to start the Agent and inspect the resulting Candidate
   report. Ready native profiles become available through the exported Revision.
2. In **Real / Sim**, select the registered Revision and engine. Native Pose
   reproduces the measured robot pose against the stored object layout.
   **촬영 · 정밀 정합** selects paired evidence and starts a Refit when needed.
3. In **Workspace Pipeline**, select the Scene and **Scene 버전 (Revision)**.
   Source Demo reads the Leader and records the simulated robot in Native
   Physics. Set `execution.single_task` to describe the demonstration. Annotation
   replays it and records task boundaries. Mimic / Datagen generates additional
   episodes. Data Curation supports selection, independent splits and LeRobot
   Dataset export. Train an installed policy and load the resulting checkpoint
   in Sim Eval with the matching Scene and Recipe.

See the [Scene Prepare and Refit guide](real2sim_builder/AUTO_SCENE_FITTING.md),
[Scene authoring contract](real2sim_builder/SCENE_AUTHORING.md),
[Curation guide](docs/data-curation-playback.md), and
[current Source example](examples/source-mujoco.yaml).

The backend CLI can validate a Recipe's schema before you supply its actual inputs.
Prepare verifies resolved Scene, assets and dataset identities. Relative Recipe
paths resolve from the Recipe file.

```bash
python -B -m robot_learning_workbench.cli validate examples/source-mujoco.yaml
python -B -m robot_learning_workbench.cli prepare /path/to/recipe.yaml \
  --task-modules robot_learning_workbench/task_modules.yaml
```

## SO-101 calibration and Real Evaluation

SDK motor calibration and Precision encoder mapping establish the six-axis
`model rad` contract. The approved device's `effective_calibration.json` supplies
the additional Sim–Real correction. The current `so-101-device` P2 applies five
arm offsets and keeps the measured gripper value. Its Side `K` and first radial
distortion coefficient describe the original 640×480 image. The exported
camera projection records the undistorted execution grid used for simulation
and policy images. [Joint data contract](docs/data-contracts.md#so-101-joint-data-contract)

Real/Sim resolves the active device correction first. Source Demo and Real
Evaluation prefer the Scene package's manifest-bound correction, with a device
fallback when the package has no snapshot. The Recipe option
`execution.device_effective_enabled` controls the correction in those two stages.
[Profile resolution](robot_learning_workbench/src/robot_learning_workbench/robot/effective_profile.py#L42)

| Real Evaluation mode | Behavior |
|---|---|
| `observe_only` | Reads Follower feedback and cameras, runs policy inference, and displays command previews. |
| `execute` | Requires `enable_motion: true`, a matching Scene and Precision command mapping, and explicit on-site workspace and emergency-stop confirmation for the run. Requires valid observations and bounded policy targets. A stop request or timeout interrupts command delivery. |

Real Evaluation uses the undistorted Side/Wrist image grid, applies forward
correction to the measured state, and applies the inverse and approved joint
limits to policy targets. Execute further checks tracking, per-step change and
speed at dispatch. Run in observation mode when checking a new setup and use
execute only after verifying the workspace, device mapping and stop controls.
[Recipe checks](robot_learning_workbench/src/robot_learning_workbench/recipe.py#L321) ·
[Execution approval and control](robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L140)

## Code and verification

- [Project deep dive](docs/PROJECT_DEEP_DIVE.md) and
  [Builder / Workbench code map](docs/BUILDER_WORKBENCH_LAYOUT.md)
- [Track 1 and Track 2 refactoring report](docs/audit/REFACTORING_REPORT.md) and
  [saved Phase 1–5 verification](docs/reviews/phase1-5-verification/README.md)
- [Offline focused verification](.agents/skills/verify-real2sim/SKILL.md)

A native package readiness result establishes the checks recorded for its engine
and mode. Runtime physics behavior, independent camera accuracy, and successful
real-world rollouts each require their own evidence.

## Licensing

See [third-party notices](THIRD_PARTY_NOTICES.md) for included licenses and
attribution. Scene asset redistribution requires separate provenance review.
