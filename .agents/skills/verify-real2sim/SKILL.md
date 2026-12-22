---
name: verify-real2sim
description: Verify Agent Real2Sim, Workbench Capture and Native execution with scoped tests and saved evidence.
---

# Verify Real2Sim

- **QUICK** is the default. Run only pytest files or nodes directly related to the changed module. Supply a named feature or `--test` to the runner. With neither, it exits before collection.
- **RUNTIME** runs the selected small fixture through the installed engine or other real boundary. Report which inputs are synthetic and which responses are doubled. A successful synthetic Native render establishes renderer and data contracts.
- **FULL workflow evidence** (`--level full agent-workflow`) reads saved workflow results. **Full pytest regression** (`--full`) selects all three package test trees and requires the user's explicit request for this task.

Run automated pytest through `scripts/check.py` at every level. It places pytest and its children in a private network namespace, shadows the installed Codex launchers and uses a temporary Codex home. Use local fixtures or fake executables for service behavior. Exclude live-only checks. If offline isolation fails, report the failure and stop that check. Do not retry with bare pytest or a script that bypasses isolation.

Preserve the Git Index and existing changes. Treat source Scene, Capture, Memo, q, Rig, calibration, Asset and Export files as read-only. Write only in a temporary or isolated owned Project. Preserve protected dimensions, Collision, Robot kinematics and sensor mount data. Model inference, installation, additional downloads, robot connection and the full test suite require separate task scope.

## Run a selected check

Use the installed Builder Python as `R2S_PYTHON`. Set QT_PYTHON to the existing Qt interpreter for detached source copies. Use the existing USD library via `REAL2SIM_USD_PYTHONPATH` when needed and the existing Workbench Qt interpreter for UI tests.

```bash
git status --short --branch
git diff --check
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --test real2sim_builder/tests/test_agent_workspace.py::test_submission_protects_measured_values_and_asset_paths
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime precision-alignment
```

Use a single node from [check.py](scripts/check.py) if it covers the change. Add `--dry-run` to preview selection without collecting tests. Use --collect-only with the same scope to verify collection in the offline environment. Run regression from a temporary source copy without personal projects or evidence folders. Fixture output contains `tests.xml`, `tests.log` and the test Project under `fixture/`.

| Feature key | QUICK | RUNTIME |
|---|---|---|
| `agent-reconstruction` | Appearance-only RGB, same-layout Capture inclusion, independent evaluation exclusion, persistent thread binding, usage pause/resume, optional file recovery, prompt arguments and optical provenance. | A scripted workspace writes and runs its own experiment. Actual MuJoCo previews at different q and an optional phone viewpoint, Candidate reopen after process exit, first draft before comparison, retained per-view quality and Review Export. Check engine readiness separately when there is no bound q or collision. Online image reasoning and asset creation require separate evidence. |
| `model-library` | Exact version selection, measured bounds and partial axis provenance. | Actual USDA registration, immutable version reuse across Projects, portable closure. |
| `capture` | Capture readiness and bounded storage queue during Teleop. | Actual file publication, interrupted registration and retry with memory device. |
| `initial-alignment` | Shared sensor frames, Rig identity and recorded q contract. | Verified synthetic Rig derivative and measured-q replay through Native Pose. |
| **precision-alignment** | Qt recording controls, selected views, locked Wrist pose. | Synthetic recorded images, joint and camera fit, independent verification, re-export, explicit inverse approval and cancellation on memory devices. |
| **ui-integration** | Scene Prepare, recording in a single session, Agent resume and history. | Offscreen Qt and the same offline recording and approval scenario. |
| `native-simulation` | Unsupported renderer rejected. | Actual MuJoCo Pose child, gravity/contact and steps. Inspect Isaac/PhysX evidence separately. |
| `native-export` | Stale validation and missing asset references rejected. | Native parser and moved Package closure for MuJoCo and Isaac USD. |

## Saved Agent evidence

For an explicitly selected pair of Agent Candidates use --level full agent-workflow with --project, --initial and --precision. This optional reader checks saved submission and measured pose provenance. It does not start the CLI. For normal Studio operation use the [Scene guide](../../../docs/builder-scene-guide.md). Report visual quality, physical calibration and native Isaac execution separately.

## Verdict

- `PASS` (0) means the named check was satisfied. A fixture pass stays a fixture result.
- `FAIL` (1) means an actual check failed, evidence is inconsistent or a selected pytest run did not pass.
- `NEEDS_DATA` (2) means an existing runtime, owned fixture or required saved evidence was unavailable.
- `NOT_RUN` (3) means the requested level was unsupported for that key or the test was skipped. Use the same status for unexecuted components of a broader workflow.

Report each result as feature, level, status, input kind, observed evidence and remaining unverified scope.
