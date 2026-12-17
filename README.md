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
   The first catalog load uses the first project's last registered Revision
   when available. Refresh keeps the same Scene and manifest. If either
   disappears or changes, select the Revision again.
3. In **Workspace Pipeline**, select the Scene and **Scene 버전 (Revision)**.
   Source Demo reads the Leader and records the simulated robot in Native
   Physics. Set `execution.single_task` to describe the demonstration. Annotation
   replays it and records task boundaries. Mimic / Datagen generates additional
   episodes. Data Curation supports selection, independent splits and LeRobot
   Dataset export. Train an installed policy and load the resulting checkpoint
   in Sim Eval with the matching Scene and Recipe.

For Source and Datagen, `num_episodes` counts **additional** episodes.
Use `execution.resume: true` to append to the existing output, or
`inputs.resume_dataset` to continue a compatible Native run in a new folder.
Choose one continuation method. Legacy `episodes` and `target_successes`
remain cumulative.

In **05 모델 학습**, `scratch` starts without a Workbench checkpoint.
`finetune` loads weights from `inputs.policy` for a new training run.
`resume` restores training state from `inputs.checkpoint`. Only the selected
mode's model input is used. If the Recipe changes on disk after preparation,
reload and apply it again before starting.

**Scene Prepare → Teleop** uses the saved Leader and Follower configuration.
Choose **일반 Teleop · 직접 시야** only when you can see the arm and workspace
directly. Confirm the prompt each time. **일반 Teleop · 카메라** requires live
views. Neither option records a dataset or needs a Scene. The corresponding
`capture_session` settings are `purpose: manual`, `record_control: false` and
`direct_sight: true` only for direct supervision. **Capture · 제어 기록** keeps
the default control recording. **Capture · 촬영만 저장** saves synchronized
captures without a control recording. Use **Real / Sim** for a rendered comparison.

**Teleop start pose** is read-only on connection and reconnection. In Scene
Prepare and Real / Sim, wait for a fresh preview. Press **Teleop 시작** to
follow if all six measured gaps to the reachable target are at most 0.35 rad.
For a larger gap on a verified memory path, press **Leader 위치로 천천히 이동**
to move to a fixed target. **이동 중 · 정지** stops the move. After settling,
the Follower holds its goal until you press **이동 완료 · Teleop 시작**.
A new large gap requires a new move. Capture and recording exclude the move
and hold. Physical slow moves remain blocked pending verified path clearance
and per-axis drive limits. See the [start-pose contract](docs/data-contracts.md#teleop-start-pose).

**Data Curation → 결과 관리** lists worker history separately from available
outputs. Select a run, then **참조 확인** to see dependencies. For eligible
closed results use **휴지통 이동** and **원위치 복원**. Both require a verified
owner and content fingerprint. **다시 연결** returns a manually moved original
directory inside the workspace to its empty former location. It cannot recover
deleted bytes. Moving a finished result to the trash releases its name for
a new run. Use **다른 이름으로 복원…** when the old location is occupied.
Select the new result explicitly when reusing a path.
Unverified older runs, shared assets, captures and registered
Scenes remain protected. Removing a result externally does not erase its history.

Before a Hub download, resolve the revision to a full commit SHA. Review
the file list before approving an upload. The Dataset uploader rebuilds
videos for the selected frame ranges in a temporary copy, so sharing a
local video with an excluded episode does not publish that episode.

New training configurations request `policy.device: cuda`. New Sim Eval,
Offline Validation and Real Evaluation drafts request `execution.inference_device:
cuda:0`. Use **추론 장치** to select CPU explicitly. Older recipes with no device
override use the checkpoint's inference preference or the previous CPU fallback.
Check the training log and `inference_benchmark.json` for actual model and
input devices. The renderer can use a different device.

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

1. Register the device roles and robot URDF in Scene Prepare. Open
   **4 · Calibration → 관절 보정**. Measure all six axes separately for each
   Leader and Follower. The first sweep needs no prior LeRobot CLI calibration.
   For the same device and role, select individual axes to recalibrate.
2. Save the zero, move through the safe range in either order, then save the
   range. All six rows show encoder degrees from the saved zero and retain
   both extrema. The gripper accepts one-sided travel from zero (at least
   5°). No opening percentage or extra angle entry is required. Existing
   profiles keep their original scales until the joint is recalibrated.
   The policy uses six absolute joint positions in model radians.
3. Review the selected axes before approving the change. A successful save
   publishes `calibration/<set_id>/<revision>/calibration.json` and derives
   the SDK and Precision files from the same measurements. An open project
   keeps its current binding until you choose **프로젝트에 적용**. Select a
   matching Scene revision before connecting.

Studio reads homed integer `Present_Position` values through LeRobot. For
new sweeps each count corresponds to 2π/4095 rad, with wrap every 4096 counts.
Torque-off calibration saves and Teleop accept readings up to 1° (11 counts)
beyond a taught encoder-zero endpoint. Teleop requires the reading to stay
inside the URDF limits. This tolerance never extends motor goals or applies
to Real Evaluation. The original RAW and angle are retained. Teleoperation
uses the Leader angle and the Follower's own calibration. Studio checks the
quantized goal in radians and sends that integer `Goal_Position` with SDK
normalization disabled. A successful write does not confirm physical arrival.

Capture checks the peak-to-peak span of **each of the six measured angles**
over 0.6 s before Sim/Real correction. Each span must be at most 1°. The
stability window allows gaps up to 0.2 s. Calibration captures also require
gaps of at most 100 ms and fresh, time-aligned Side and Wrist frames.

[Calibration and visual review](docs/data-contracts.md#관절-보정과-영상-검토) ·
[Joint data contract](docs/data-contracts.md#so-101-joint-data-contract)

In **2 · Real / Sim**, select the Scene revision, **장치 · 관절 보정**
and **오차 보정** independently. To collect an uncorrected pair, choose
**끄기**, connect, check both views, start Teleop and press **오차 보정용 20초 녹화**.
Finishing or cancelling the recording leaves Teleop running.
Use **경로 복사** and the [local P2 review commands](docs/data-contracts.md#기존-scene에서-오차-보정용-영상-만들기).
Only an explicit image approval sends the selected fit sheet. A cached
response can resume locally. Approval saves a separate calibration.
Sealing a Scene and approving inverse commands are separate options.
Recorded Sim poses already use model radians.

| Real Evaluation mode | Behavior |
|---|---|
| `observe_only` | Reads Follower feedback and cameras, runs policy inference, and displays command previews. |
| `gripper_once` | Requires an explicit `max_gripper_delta_raw` and separate approval of the exact proposal. Keeps `enable_motion: false`. Sends at most one gripper goal, with no arm or torque writes. |
| `execute` | Requires `enable_motion: true`, a matching Scene and Precision command mapping, and explicit on-site workspace and emergency-stop confirmation for each attempt. Requires valid observations and bounded policy targets. A stop request or timeout interrupts command delivery. |

Both physical policy modes require an active P2 profile with explicit inverse
approval, including when a legacy recipe is opened. Use `observe_only` to
review a preview without commanding motion.

Real Evaluation uses the undistorted Side/Wrist image grid, applies forward
correction to the measured state, and applies the inverse and approved joint
limits to policy targets. Execute further checks tracking, per-step change and
speed at dispatch. Run in observation mode when checking a new setup and use
execute only after verifying the workspace, device mapping and stop controls.
[Recipe checks](robot_learning_workbench/src/robot_learning_workbench/recipe.py#L327) ·
[Execution approval and control](robot_learning_workbench/src/robot_learning_workbench/robot/live.py#L275)

In **Real Evaluation → 평가 방식**, **Base Rollout** runs for a duration and
keeps diagnostics only. New drafts start with motion disabled. For example,
use this execution block with your existing validated inputs and a new output.

```yaml
execution:
  strategy: base
  duration_s: 20
  mode: observe_only
  enable_motion: false
  inference_device: cuda:0
```

Keep the task instruction for language policies. **Episode Evaluation**
uses `strategy: episodic`, `episodes` and optional `max_frames` / `timeout_s`
instead of `duration_s`. Existing recipes without `strategy` retain this
behavior. Save with →, discard with ← and end with Esc. Wait for confirmed
stop before rearranging the scene. Motion requires fresh approval for each
episode. In execute mode `inference_timeout_s` is the maximum usable inference
time (default 0.1 s, maximum 0.2 s). A 100 ms performance warning never
extends the deadline. Expired actions are discarded, and recovery is bounded.

The first approval prompt follows device connection, policy warmup and input
revalidation. Starting another attempt requests preparation. Confirm only
the fresh prompt for that attempt. If the command journal is lost, check the
physical stop state on site. Run history alone cannot confirm a stop.

## Code and verification

- [Project deep dive](docs/PROJECT_DEEP_DIVE.md) and
  [Builder / Workbench code map](docs/BUILDER_WORKBENCH_LAYOUT.md)
- [Track 1 and Track 2 refactoring report](docs/audit/REFACTORING_REPORT.md) and
  [saved Phase 1–5 verification](docs/reviews/phase1-5-verification/README.md)
- [What the historical checks measured](docs/preimplementation-checks.md) ·
  [How to read older demonstrations and their resume records](docs/preimplementation-checks.md#demonstration-data-compatibility)
- [Offline focused verification](.agents/skills/verify-real2sim/SKILL.md)

A native package readiness result establishes the checks recorded for its engine
and mode. Runtime physics behavior, independent camera accuracy, and successful
real-world rollouts each require their own evidence.

## Licensing

See [third-party notices](THIRD_PARTY_NOTICES.md) for included licenses and
attribution. Scene asset redistribution requires separate provenance review.
