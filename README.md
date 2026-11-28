# Real2Sim Learning Studio

**Real2Sim, Imitation Learning & Simulation Evaluation**

Codex Agent scene authoring and measured-capture alignment, simulation data
collection and generation, non-destructive curation, official LeRobot training
and simulation policy evaluation in a Qt Workbench.
The backend uses Isaac Lab/Isaac Sim, MuJoCo and LeRobot APIs.

**Source-only release:** the source, tests, package definitions and documentation
are published together. The complete Scene v8 package, including SO-101 meshes,
derived USDs, textures and calibration assets, is not distributed. **A clone alone
cannot run the complete simulation workflow.** Supply an intact, authorized Scene
package and the pinned SDK environments separately.

## Architecture

| Package | Responsibility |
|---|---|
| [scene_contract](scene_contract/) | Shared read-only Scene package, asset integrity, frame and Calibration binding contracts. |
| [real2sim_builder](real2sim_builder/) | Codex Agent reconstruction and alignment, versioned Object Library, Candidate review and immutable USD/MJCF Scene exports. |
| [robot_learning_workbench](robot_learning_workbench/) | Recipe/Worker execution, simulation workflows, Native datasets, curation, learning, evaluation and Qt UI. |

The three sibling packages retain their existing import structure. Builder and
Workbench use `scene_contract`; simulation engines own live physics state.

## Workflow

**Scene authoring.** One readable Scene image is enough to start. Codex proposes a
Scene and the Builder saves the first usable draft and its verified Asset Versions
before comparing Native renders. Later trials carry view-specific feedback. A
structurally complete draft can be exported for review with independent MuJoCo
and Isaac Pose/Physics readiness. New measured captures support Real/Sim refinement. The Agent uses phone views for
shape and all eligible captures of the same layout for shared sensor and pose
comparison. Interrupted work can resume from saved scripts, renders and review
feedback in the same Candidate. A registered
initial Review Package with a ready Pose profile can be opened in Real/Sim
before the next precision pass. See the [Agent Real2Sim guide](real2sim_builder/AUTO_SCENE_FITTING.md)
and [Workbench buttons](docs/auto-reconstruction-ui.md).

**Learning:** Native Physics Package → Source → Annotation → Fixed/Random DataGen →
Curation → official LeRobot Dataset → official Policy Training → Simulation Evaluation.

## Features

- Actual Isaac and MuJoCo execution; independent environments tested at `env_num=1/4`.
- Pre-step state/RGB and requested/applied position targets; separate post-step Task results.
- Pinocchio DLS + Best Effort; inward position-target Saturation within approved model limits.
- Fixed placement and entropy-based Workspace Random placement; no Random Pose seed restoration.
- Source/DataGen append to the same Native dataset path, immutable closed segments and attempt history.
- Original/curated/materialized separation, selection, trim, independent train/val Revision saves, task-object position distributions and multi-Dataset LeRobot Merge.
- Data Curation lists saved Workspace Source, Annotation, DataGen and LeRobot Datasets; open a result to review episodes, original-resolution Side/Wrist frames, playback and recorded trajectories. External Datasets and saved selection revisions can also be opened.
- Curation playback follows recorded timestamps through a persistent decoder worker. Recorded robot/object motion, Idle/Jitter review hints, clickable initial positions and numeric/position comparisons are described in [the Curation guide](docs/data-curation-playback.md).
- Source YAML owns `execution.single_task`; Annotation and DataGen inherit it, and LeRobot exports preserve the recorded instruction. Curation shows the instruction, opens the chosen Dataset immediately and displays included/total Episode counts.
- Curation revisions live under `workbench_runs/curation/<kind>/<dataset>/`, with named `r001/r002` versions. A Revision opens as its selected Dataset: excluding 2 of 10 Episodes shows 8, and further selection stays within those 8. Annotation/DataGen input pickers accept saved whole-Episode revisions; LeRobot conversion also supports trimmed selections.
- Scene objects declare `spawn: always|recipe`. Task scripts select optional instances in both engines. `objects.<id>.task_object` records Curation targets, whose Episode-start distribution fills the analysis panel. Scene notes start with an editable authoring template. See [Scene authoring](real2sim_builder/SCENE_AUTHORING.md).
- Official LeRobot Dataset materialization with existing encoded video sharing.
- Official LeRobot Registry/Factory and CLI training, local fine-tuning, checkpoints/Resume and independent validation. ACT, SmolVLA and Diffusion have smoke execution evidence; other registered models require their own inputs/dependencies and validation.
- Commit-pinned Hugging Face Dataset/Policy downloads and explicit, parent-commit guarded uploads to existing Repos. Smoke validation performs no uploads.
- Real/Sim uses Native Pose with measured Follower state and four-image Pair capture. Builder records readiness and registers available engine profiles. Source, DataGen and physical evaluation use Native Physics. Archived scenes with stored geometry remain available as Agent alignment sources when their inputs validate.
- Manual reference-angle Precision Calibration: Raw collection, Fit, separate-pose review, immutable Profile save and explicitly approved device configuration revision. SDK Motor Calibration is a separate procedure.
- Device observation and Teleoperation use their own session, device configuration,
  mapping and safety checks. Agent Scene reconstruction operates on saved inputs.
- Qt workflow pages and selected-environment Side/Wrist 640×480 latest-frame Preview.
- tool0 remains a coordinate/FK reference with its visual guide hidden. Source preview and recording share one camera render; newly recorded MuJoCo RGB and Policy inputs exclude debug sites, and Isaac frame debug visualization stays disabled. Existing MP4s remain unchanged.

The SmolVLA path explicitly compiles one SHA-pinned LeRobot 0.4.1 module with a
documented padding-loss compatibility change. Installed SDK files remain unchanged.

## Requirements and installation status

Previously used local environments: Python **3.11.15**, NumPy **1.26.0**, Torch
**2.7.0+cu128**, Isaac Sim **5.1**, Isaac Lab **2.3.0**, MuJoCo **3.3.7**,
Pinocchio **2.7.0** (`pin`), LeRobot **0.4.1**, PyQt6/Qt **6.11.0**.
The Qt frontend and engine/learning backend use separate existing interpreters.
Per-package dependencies are in each `pyproject.toml`.

**This is not yet a self-contained, freshly install-tested distribution.** Scene v8,
calibration/assets, collected datasets, checkpoints and pretrained caches are local
dependencies; they are not silently replaced by sample data. Some regression tests
also require the preserved local B01/B02/B03 evidence and original projects.
See [external assets and reproducibility](docs/external-assets.md).

After separately provisioning the pinned SDK environments, the package installation
order is `scene_contract` → `real2sim_builder` → `robot_learning_workbench`, using the
three local directories. This order follows package dependencies; no clean-machine
installation or automatic Isaac/CUDA provisioning is claimed.

## Usage

After provisioning the existing Qt and backend environments:

```bash
./run_workbench_ui.sh
```

The launcher resolves its repository from its own location. `QT_PYTHON`,
`BACKEND_PYTHON`, `ISAACLAB_ROOT` and `WORKBENCH_WORKSPACE` select your existing
installations and output root. Defaults are the repository's
`workbench_runs/runtime/qt/bin/python3.11`, the current account's
`~/miniconda3/envs/lerobot-arena/bin/python`, and `workbench_runs`. If
`ISAACLAB_ROOT` is unset, `~/IsaacLab/source/isaaclab` is added only when it exists;
MuJoCo-only UI use does not require that source path. Explicit missing runtime
paths fail with their setting name. Existing `--backend-python` and `--workspace`
CLI overrides keep precedence. No interpreter or model is installed automatically.

For example, the same existing UI entry point accepts explicit paths:

```bash
PYTHONPATH="$PWD/scene_contract/src:$PWD/real2sim_builder/src:$PWD/robot_learning_workbench/src:$ISAACLAB_ROOT/source/isaaclab" \
  "$QT_PYTHON" -B -m robot_learning_workbench.ui.app \
  --backend-python "$BACKEND_PYTHON" \
  --task-modules "$PWD/robot_learning_workbench/task_modules.yaml" \
  --workspace "$WORKBENCH_WORKSPACE"
```

For Scene authoring, select the Project in **Scene Prepare**, save the Scene
Photos, Model References and Memo, then open **Scene 만들기**. Select the
existing Codex CLI account, model and reasoning effort in that window. Codex writes and runs scene-specific experiments in a restricted workspace. The Builder validates the resulting Scene and Asset Versions before publishing a Native Review Package. The
[Agent guide](real2sim_builder/AUTO_SCENE_FITTING.md#실행중단재개) covers Blender and
USD runtime paths, CLI commands, stop and resume.

In a backend environment where the three packages are available, use a saved Recipe:

```bash
python -B -m robot_learning_workbench.cli validate /path/to/recipe.yaml
python -B -m robot_learning_workbench.cli prepare /path/to/recipe.yaml \
  --task-modules robot_learning_workbench/task_modules.yaml
python -B -m robot_learning_workbench.cli run /path/to/recipe.yaml \
  --task-modules robot_learning_workbench/task_modules.yaml --request-id unique-run-id
```

New Run output suggestions use `scenes/`, `source/`, `annotation/`, `datagen/`,
`dataset/`, `policy/` and `evaluation/` under the Workspace. Explicit saved Recipe
paths stay authoritative; collection Resume appends to the selected existing Dataset.

Review and adapt the [Recipe/config examples](examples/README.md) first. They are
copies of exercised settings with local paths replaced; external inputs must be
provided before `prepare` or execution. Physical motion requires explicit on-site approval;
see the Capture session report for read-only operation and remaining hardware limits.

### B-10 in Workspace Pipeline

Source Demo applies the Scene Package's manifest-bound `effective_calibration.json`
to Leader model radians before sending targets to the simulator. If the Package
has no snapshot, Prepare checks `devices/so-101-device` in the owning
workspace. Turn off **Sim 관절 보정 사용** before saving the Source
Recipe to keep the original targets. Each collected episode records correction
status and profile SHA. `collection/requested_action` keeps the Leader input,
`commands/requested_joint_rad` records the requested Sim target, and
`joint_targets` records the target after the engine's limit check.
Source uses the execution URDF limits on all six axes. See the
[joint data contract](docs/data-contracts.md#so-101-joint-data-contract) for
the Dataset, Policy and SDK units.

For **Real Evaluation**, select the Policy and its matching `scene.json`, along
with the Follower, Precision and Camera settings. The same profile selection
converts measured Follower angles before Policy inference. The inverse clamps
the command preview to the intersection of URDF and calibrated motor limits.
`hardware-report.json` keeps `q_measured`, `policy_observation_model_rad`,
`policy_action_model_rad` and `real_command_preview_rad` together with the
profile identity. This evaluation runs in observation-only mode. The preview
has no motor dispatch. Offline evaluation uses the same conversions before
SDK encoding checks. The CLI's supervised gripper trial can send one gripper
target after its existing approval and displacement checks. Its arm values only
feed the Policy. Setting `execution.device_effective_enabled: false` in the
Recipe disables both conversions.

## Current limitations

The Agent transition verified Qt reopen, archived measured-q MuJoCo replay,
synthetic MuJoCo physics and Isaac USD export/parsing. Fresh online Codex
execution, Isaac PhysX and real-robot operation were outside this verification.
See the [transition evidence](real2sim_builder/AUTO_SCENE_FITTING.md#제거한-엔진과-검증-근거).

- Independent Side/Wrist alignment accuracy and generalization across layouts
  remain unverified. Real control follows the separate device configuration and safety checks.
  Workspace Real Evaluation supports observation and inference only.
- `env_num=1/4` was tested; arbitrary N, all Scenes, long runs and OOM recovery are not certified.
- Preview polling targets approximately 30Hz; actual simulation/Preview throughput is lower.
- ACT/SmolVLA/Diffusion short smoke training does not establish convergence or task success. The earlier canonical
  rollout matrix recorded 20 maximum-step failures per engine, Placement success **0**.
- The historical Isaac cube–cup position residual **1.197188790mm** remains OPEN.
- Same-path collection Resume is an Episode boundary operation, not an exact mid-physics checkpoint.

The local Studio now owns `pickplace_colorblock` under `workbench_runs/scenes/`,
with its closed v8 Package and a separate device configuration binding. Selecting
this Scene restores configuration without connecting hardware. Capture supports
optional Input Data and free-form notes; new users can start with cameras alone.
Unbound observations remain reference evidence and do not acquire robot actions or
model-radian semantics. See [Scene preparation and v8 migration](docs/scene-preparation-v8.md).
These local assets and the copied Qt runtime are excluded from Git; a clone still
requires separately provisioned assets and SDK/Qt environments.

## Documentation

- [Architecture](docs/architecture.md) · [Interfaces](docs/interfaces.md) · [Capability map](CAPABILITY-MAP.md)
- [Tasks](tasks/todo.md) · [Plan](tasks/plan.md)
- [Scene package SPEC](SPEC-scene-package.md) · [Simulation SPEC](SPEC-simulation-workflows.md)
- [Learning SPEC](SPEC-lerobot-learning.md) · [Curation SPEC](SPEC-data-curation.md)
- [Native Dataset transition](docs/native-dataset-transition.md)
- [Saturation recovery](docs/position-saturation-recovery.md)
- [Resume/Multi-Env/SmolVLA/Preview results](docs/resume-multienv-smolvla-preview.md)
- [Publication review](docs/github-upload-preparation.md)
- [Agent Real2Sim architecture, operation and evidence](real2sim_builder/AUTO_SCENE_FITTING.md)
- [Earlier Scene Builder and Workflow guide](docs/builder-scene-guide.md)
- [Scene preparation, owned v8 and device setup](docs/scene-preparation-v8.md)
- [Precision Calibration and Builder Export integration](docs/precision-export-integration.md)
- [Leader Teleoperation recovery and workflow audit](docs/leader-teleop-recovery.md)
- [Earlier read-only Real/Sim implementation](docs/real-sim-observation.md)
- [Capture status and button fixes](docs/capture-feedback.md)
- [Persistent Capture / Real-Sim sessions](docs/capture-paired-sessions.md)
- [Architecture completion and feature transfer](docs/architecture-completion.md)
- [Live observation, Capture and gripper approval boundary](docs/hardware-read-gripper.md)
- [Four code-review fixes and verification](docs/code-review-followup.md)
- [Original Qt UI restoration and current Worker integration](docs/ui-original-restoration.md)

Historical reports contain local absolute paths and links to `docs/evidence/`.
Those preserved evidence directories are excluded from publication; such links are
not downloadable release artifacts or independently reproducible CI results.

## Licensing

See [third-party notices](THIRD_PARTY_NOTICES.md). Existing BSD/Apache notices are
retained. A blanket MIT/Apache license for the project's own code has not been
selected on the owner's behalf. Public source visibility alone does not grant
an additional open-source license. Scene asset redistribution requires separate
provenance review.
