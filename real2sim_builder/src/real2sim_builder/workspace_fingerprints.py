"""Pin the trusted Scene validator and recognize its audited module move."""
from pathlib import Path

from .files import digest, sha

_VALIDATION_MODULES = (
    'agent_workspace.py', 'authoring.py', 'validation.py', 'scene.py', 'editing.py', 'object_assets.py',
    'observations.py', 'rendering.py', 'automation.py', 'candidate.py', 'fitting_scores.py',
    'submission_compiler.py', 'workspace_inputs.py', 'mujoco_renderer.py', 'blender_worker.py',
    'visual_evidence.py', 'calibration/side_lock.py',
    'files.py', 'observations.py', 'project.py', 'capture.py',
    'exporters/mjcf.py', 'exporters/mjcf_articulation.py',
)
# Exact snapshots are populated for the validated move from 4ab43ff.
_MODULE_MOVE = ('c117c6b044722f91650e091cb564bb85b5f4d78a1cddacb3fc6a6ac382956375', 'e2a685f86dab8a37b64ae80ba1c373638d10e30da50659579ca4bc2ac3334030')
_UTILITY_MOVE = ('e2a685f86dab8a37b64ae80ba1c373638d10e30da50659579ca4bc2ac3334030', 'c9f24309318cd3f4ab2841e8a89764a7fe7be3414a4700f4cc2b3fcdd0b2292a')
# Workspace receipts already used the explicit posed Scene in alignment_metrics.
# Restoring the calibration import only changes runs that previously failed before freezing inputs.
_REVIEW_FIX_B = ('c9f24309318cd3f4ab2841e8a89764a7fe7be3414a4700f4cc2b3fcdd0b2292a', '4e026a2cf1a6d8c8817daa405b458ba78a059977549886d3ebd1f67d4ddea990')
_WORKSPACE_RUN_EXTRACTION = (_REVIEW_FIX_B[1], 'fa6a87a366db0174a0a452071f69f4da067cda20579731a7dca561e039e74b0f')


def validation_identity():
    root = Path(__file__).parent
    return digest({name: sha(root / name) for name in _VALIDATION_MODULES})


def matches_validation(recorded, current):
    if not isinstance(recorded, str):
        return False
    if recorded == current:
        return True
    for previous, following in (_MODULE_MOVE, _UTILITY_MOVE, _REVIEW_FIX_B, _WORKSPACE_RUN_EXTRACTION):
        if recorded == previous:
            recorded = following
            if recorded == current:
                return True
    return False
