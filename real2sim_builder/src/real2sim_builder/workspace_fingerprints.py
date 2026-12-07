"""Identify the validator implementation and the receipt contract it implements."""
import re
from pathlib import Path

from .files import digest, sha

_VALIDATION_MODULES = (
    'agent_workspace.py', 'authoring.py', 'validation.py', 'scene.py', 'editing.py', 'object_assets.py',
    'observations.py', 'rendering.py', 'automation.py', 'candidate.py', 'fitting_scores.py',
    'submission_compiler.py', 'workspace_inputs.py', 'mujoco_renderer.py', 'blender_worker.py',
    'visual_evidence.py', 'calibration/side_lock.py',
    'files.py', 'project.py', 'capture.py',
    'exporters/mjcf.py', 'exporters/mjcf_articulation.py',
)
# Bump when the meaning of an accepted validation or its replay requirements change.
VALIDATION_CONTRACT_VERSION = 'workspace-validation/1'

# Frozen migration for receipts written before the version field was introduced.
_LEGACY_V1 = (
    'd4cb0ac629e2a4b3ab20b495f0354e8a00754fc2fbe883a6b199e09fb2e68a6b',  # d91712f
    'c117c6b044722f91650e091cb564bb85b5f4d78a1cddacb3fc6a6ac382956375',  # b37869a
    'e2a685f86dab8a37b64ae80ba1c373638d10e30da50659579ca4bc2ac3334030',  # 0c63516
    'c9f24309318cd3f4ab2841e8a89764a7fe7be3414a4700f4cc2b3fcdd0b2292a',  # 9f15eba
    '4e026a2cf1a6d8c8817daa405b458ba78a059977549886d3ebd1f67d4ddea990',  # 0005729
    'fa6a87a366db0174a0a452071f69f4da067cda20579731a7dca561e039e74b0f',  # ed7e9cb
)


def validation_identity():
    root = Path(__file__).parent
    return digest({name: sha(root / name) for name in _VALIDATION_MODULES})


def matches_validation(recorded, current):
    """Compatibility API for callers comparing two pre-versioned validator identities."""
    if not isinstance(recorded, str):
        return False
    if recorded == current:
        return True
    return recorded in _LEGACY_V1 and current in _LEGACY_V1[_LEGACY_V1.index(recorded) + 1:]


def accepts_validation_receipt(receipt):
    """Read old receipts in place. An explicit unsupported version always fails closed."""
    provenance = receipt.get('validator')
    if not isinstance(provenance, str) or not re.fullmatch('[0-9a-f]{64}', provenance):
        return False
    if 'validation_contract_version' in receipt:
        return receipt['validation_contract_version'] == VALIDATION_CONTRACT_VERSION
    return VALIDATION_CONTRACT_VERSION == 'workspace-validation/1' and provenance in _LEGACY_V1
