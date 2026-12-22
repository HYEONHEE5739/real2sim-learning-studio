# Recipe and configuration examples

| Stage | Files | How to use them |
|---|---|---|
| Source Demo | [source-mujoco.yaml](source-mujoco.yaml) | Select a registered Scene project and its exact Revision, set the task instruction, and choose a fresh output directory. Set up the Leader in Studio before recording. |
| Train smoke | [train-act.yaml](train-act.yaml) with [act-smoke.json](act-smoke.json), [train-smolvla.yaml](train-smolvla.yaml) with [smolvla-smoke.json](smolvla-smoke.json) | Choose a local LeRobot dataset, a new output folder and the training mode in the Recipe. The JSON supplies model and trainer options. ACT uses CUDA here. SmolVLA requires an existing local model. Use Studio to generate defaults for the installed policy. |
| Hub | [download](hub/download.yaml), [upload](hub/upload.yaml) | Download pins the revision of a Dataset. Upload starts with approval off. Supply the correct artifact, repository, visibility and parent commit before explicit approval. |
| Precision offline | [precision-offline.yaml](robot/precision-offline.yaml) | Inspect a saved device and Precision profile using the offline runner. Replace the paths with your own preserved profiles. |

Source uses the package's fixed scene objects with `objects: {}`. Add any
`spawn: recipe` objects needed for your task using their exact IDs from the
selected Revision, or use the Studio 3D placement editor. To append to a
compatible Source run, point `output.directory` at that run and set
`execution.resume: true`. `num_episodes` counts new demonstrations.

Recipe paths resolve relative to the YAML file. Workbench fills the dataset
root, output folder and mode when it prepares the trainer configuration. Use
an absolute path for the local SmolVLA backbone.

Run the following check from the repository root in the Workbench backend
environment. It parses the Recipe without opening a device or contacting a
service. Replace placeholder inputs before preparing a run. Source results go
to the directory selected in the Recipe, such as
`workbench_runs/source/your-first-demo`.

```bash
python -B -m robot_learning_workbench.cli validate examples/source-mujoco.yaml
```

See the
[external assets guide](../docs/external-assets.md) for workspace prerequisites.
