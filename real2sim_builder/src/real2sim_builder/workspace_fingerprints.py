"""Pin the trusted Scene validator and recognize its audited module move."""
from pathlib import Path

from .files import digest, sha

_VALIDATION_MODULES = (
    'agent_workspace.py', 'authoring.py', 'validation.py', 'scene.py', 'editing.py', 'object_assets.py',
    'observations.py', 'rendering.py', 'automation.py', 'candidate.py', 'fitting_scores.py',
    'submission_compiler.py', 'workspace_inputs.py', 'mujoco_renderer.py', 'blender_worker.py',
    'visual_evidence.py', 'calibration/side_lock.py',
)
# Exact snapshots are populated for the validated move from 4ab43ff.
_MODULE_MOVE = ('c117c6b044722f91650e091cb564bb85b5f4d78a1cddacb3fc6a6ac382956375', 'e2a685f86dab8a37b64ae80ba1c373638d10e30da50659579ca4bc2ac3334030')


def validation_identity():
    root = Path(__file__).parent
    return digest({name: sha(root / name) for name in _VALIDATION_MODULES})


def matches_validation(recorded, current):
    return isinstance(recorded, str) and (recorded == current or (recorded, current) == _MODULE_MOVE)
