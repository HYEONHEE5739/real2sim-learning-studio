# Recipe and configuration examples

| Stage | Files | How to use them |
|---|---|---|
| Source Demo | [source-mujoco.yaml](source-mujoco.yaml) | Select a registered Scene project and its exact Revision, set the task instruction, and choose a fresh output directory. Set up the Leader in Studio before recording. |
| Train smoke | [train-act.yaml](train-act.yaml) with [act-smoke.json](act-smoke.json), [train-smolvla.yaml](train-smolvla.yaml) with [smolvla-smoke.json](smolvla-smoke.json) | Short Trainer integration checks. Set both the Recipe and the matching training JSON to your authorized local LeRobot Dataset. For an actual training run, generate the installed policy's defaults in the training page. |
| Hub | [download](hub/download.yaml), [upload](hub/upload.yaml) | Download pins the revision of a Dataset. Upload starts with approval off. Supply the correct artifact, repository, visibility and parent commit before explicit approval. |
| Precision offline | [precision-offline.yaml](robot/precision-offline.yaml) | Inspect a saved device and Precision profile using the offline runner. Replace the paths with your own preserved profiles. |

Source uses the package's fixed scene objects with `objects: {}`. Add any
`spawn: recipe` objects needed for your task using their exact IDs from the
selected Revision, or use the Studio 3D placement editor. To append to a
compatible Source run, point `output.directory` at that run and set
`execution.resume: true`. `num_episodes` counts new demonstrations.

Recipe paths resolve relative to the YAML file. The official training JSON
resolves its paths in the trainer's working directory. The examples assume the
repository root for the latter.

```bash
python -B -m robot_learning_workbench.cli validate examples/source-mujoco.yaml
```

Supply the actual inputs before Prepare or Run. See the
[external assets guide](../docs/external-assets.md) for workspace prerequisites.
