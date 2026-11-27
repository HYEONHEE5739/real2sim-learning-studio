---
name: verify-real2sim
description: Verify Agent Real2Sim, Workbench Capture and Native execution with scoped tests and saved evidence.
---

# Verify Real2Sim

- **QUICK** is the default. Inspect the diff and run the named contract tests for the changed feature.
- **RUNTIME** runs the selected small fixture through the installed engine or other real boundary. Report which inputs are synthetic and which responses are doubled. A successful synthetic Native render establishes renderer and data contracts.
- **FULL** applies only to an explicitly requested workflow. Run it in an isolated writable copy with the existing UI and an agreed Codex/render budget. The runner verifies the saved evidence and never starts a model or control session itself.

Preserve the Git Index and existing changes. Treat source Scene, Capture, Memo, q, Rig, calibration, Asset and Export files as read-only. Write only in a temporary or isolated owned Project. Preserve protected dimensions, Collision, Robot kinematics and sensor mount data. Model inference, installation, additional downloads, robot connection and the full test suite require separate task scope.

## Run a selected check

Use the installed Builder Python as `R2S_PYTHON`. Use the existing USD library via `REAL2SIM_USD_PYTHONPATH` when needed and the existing Workbench Qt interpreter for UI tests.

```bash
git status --short --branch
git diff --check
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py agent-reconstruction
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level runtime precision-alignment
```

Use a single node from [check.py](scripts/check.py) if it covers the change. Fixture output contains `tests.xml`, `tests.log` and the test Project under `fixture/`.

| Feature key | QUICK | RUNTIME |
|---|---|---|
| `agent-reconstruction` | Appearance-only RGB, same-layout Capture inclusion, independent evaluation exclusion, persistent thread binding, usage pause/resume, optional file recovery, prompt arguments and optical provenance. | A scripted workspace writes and runs its own experiment. Actual MuJoCo previews at different q and an optional phone viewpoint, Candidate reopen after process exit, first draft before comparison, retained per-view quality and Review Export. Check engine readiness separately when there is no bound q or collision. Online image reasoning and asset creation require separate evidence. |
| `model-library` | Exact version selection, measured bounds and partial axis provenance. | Actual USDA registration, immutable version reuse across Projects, portable closure. |
| `capture` | Frozen raw request and bounded queue. | Actual file publication, interrupted registration and retry with memory device. |
| `initial-alignment` | Shared sensor frames, Rig identity and recorded q contract. | Verified synthetic Rig derivative and measured-q replay through Native Pose. |
| `precision-alignment` | Selected Capture IDs and immutable Source Revision reach the Agent. Unsupported Wrist pose edits are recorded. | Synthetic two-view Native re-render, comparison views excluded from the Agent request, retained Scene and Export. |
| `ui-integration` | Scene Prepare and Real/Sim dispatch, Agent resume and read-only history. | Actual offscreen Qt save and reopen with a CLI response fixture. |
| `native-simulation` | Unsupported renderer rejected. | Actual MuJoCo Pose child, gravity/contact and steps. Inspect Isaac/PhysX evidence separately. |
| `native-export` | Stale validation and missing asset references rejected. | Native parser and moved Package closure for MuJoCo and Isaac USD. |

## Full Agent workflow

In the existing UI submit the saved images, Model References, Memo and selected Rig. Inspect `workspace/run.json`, the submitted attempt events and `workspace/work` for the exact inputs, exercised commands, scripts, Scene submission and Library versions. Compare Agent previews with the Builder’s independent Native render. Reopen the first registered Package in Real/Sim and select new sealed Captures from the same layout for fitting. Use existing same-layout Captures as comparison views to detect regressions at other joint poses. The Agent receives all selected fitting views. Builder independently evaluates the explicit comparison guards and shares fitting-view feedback for another proposal if selection fails. Reserved independent evaluation Captures are excluded from both. Verify unbounded estimated Wrist edits separately from preservation of measured calibration and nominal Mount. Reused initial observations establish regression evidence only. Inspect Side and Wrist individually at their recorded q and compare the before/after Native images and metrics. Verify the precision Candidate references the first Package. Check actual collision/physics and each backend separately. Review remaining scene omissions and estimated values before reporting a visual result.

```bash
"$R2S_PYTHON" -B .agents/skills/verify-real2sim/scripts/check.py --level full agent-workflow \
  --project "$R2S_ISOLATED_PROJECT" --initial "$R2S_INITIAL_CANDIDATE" --precision "$R2S_PRECISION_CANDIDATE"
"$R2S_PYTHON" -B -m real2sim_builder.cli verify "$R2S_PACKAGE"
```

The FULL helper checks saved Agent and Export provenance, source-to-precision linkage and measured-q replay identity. Pair it with the actual UI interactions, visual comparison and engine execution evidence. USD parse success confirms file loading. Report Isaac/PhysX as NOT_RUN until native execution is evidenced.

## Verdict

- `PASS` (0) means the named check was satisfied. A fixture pass stays a fixture result.
- `FAIL` (1) means an actual check failed, evidence is inconsistent or a selected pytest run did not pass.
- `NEEDS_DATA` (2) means an existing runtime, owned fixture or required saved evidence was unavailable.
- `NOT_RUN` (3) means the requested level was unsupported for that key or the test was skipped. Use the same status for unexecuted components of a broader workflow.

Report each result as feature, level, status, input kind, observed evidence and remaining unverified scope.
