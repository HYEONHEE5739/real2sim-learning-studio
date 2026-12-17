"""Compare Native workflow contracts and read historical, unversioned producers."""

from collections.abc import Mapping
from pathlib import Path, PurePosixPath
import re

from ._legacy_workflow_pins import (
    LEGACY_V1_WORKFLOWS,
    _DATA_LAYER_REFACTOR, _ENGINE_COMMON, _MODULE_EXTRACTION, _PACKAGE_SPLIT, _UTILITY_SHARED,
)
from .io_primitives import digest

# Change this version when the observable collection, replay or continuation contract changes.
WORKFLOW_CONTRACT_VERSION = 'native-collection/1'
_VERSION = 'workflow_contract_version'
_OPTIONAL_LEGACY_PINS = {
    'robot_learning_workbench/data/lineage.py': _DATA_LAYER_REFACTOR['robot_learning_workbench/data/lineage.py'],
    'robot_learning_workbench/data/publication.py': _DATA_LAYER_REFACTOR['robot_learning_workbench/data/publication.py'],
    'real2sim_builder/native_mujoco/replay.py': ('9d656d16060e78d5d994d3e4f5899a60443f8b0c93ef9de5fc9bf4ad63ef1ebb',),
}
_SHA256 = re.compile('[0-9a-f]{64}')

_PRODUCER_ORCHESTRATION = frozenset({
    'run.py', 'recipe.py', 'cli.py', 'commands.py', 'robot/configuration.py',
    'recipe_inputs.py', 'ipc.py', 'preview.py', 'engines/common.py',
    'data/native.py', 'data/recording.py', 'data/publication.py', 'tasks/execution.py',
    *(f'engines/{engine}/{stage}.py'
      for engine in ('mujoco', 'isaac') for stage in ('source', 'annotation', 'datagen', 'evaluation')),
})
_LEGACY_PRODUCER_NAMES = frozenset({
    *(PurePosixPath(path).name for path in _PRODUCER_ORCHESTRATION),
    'operations.py', 'workflow.py', 'recipe_editor.py', 'session_client.py',
})


def is_producer_orchestration(recorded_path):
    """Scope same-path append exemptions to producer modules and legacy flat keys."""
    path = PurePosixPath(recorded_path)
    if not path.parts:
        return False
    if len(path.parts) == 1:
        return path.name in _LEGACY_PRODUCER_NAMES
    if path.parts[0] != 'robot_learning_workbench':
        return False
    relative = path.relative_to('robot_learning_workbench')
    return relative.as_posix() in _PRODUCER_ORCHESTRATION or relative.is_relative_to('ui')


def same_workflow_after_package_split(before, after):
    """Recognize only forward transitions between recorded migration fingerprints."""
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return False
    for path in before.keys() | after.keys():
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        # These implementations existed before every consuming stage pinned them.
        if old is None and path in _OPTIONAL_LEGACY_PINS and new in _OPTIONAL_LEGACY_PINS[path]:
            continue
        for table in (_PACKAGE_SPLIT, _ENGINE_COMMON, _MODULE_EXTRACTION, _UTILITY_SHARED, _DATA_LAYER_REFACTOR):
            transition = table.get(path)
            if transition and old == transition[0]:
                old = transition[1]
                if old == new:
                    break
        else:
            return False
    return True


def same_ik_after_constant_move(before, after):
    """Only the reviewed constant extraction. Other IK fields still compare byte-for-byte."""
    return (before.get('code_sha256'), after.get('code_sha256')) == (
        'd2805867001621be4e6834626ea8dacd399990b6476f6b7e24ae8c59a9a102dc',
        'cfff1331a9aa96fa6f34f894eb4bcc0831b2fa9b192e2759b32cd34b4c4fb91d',
    ) and {**before, 'code_sha256': after['code_sha256']} == after


def same_placement_after_module_move(before, after, workflow):
    """Recognize the exact placement source move only with the pinned 2D helper."""
    if not isinstance(before, Mapping) or not isinstance(after, Mapping) or before.keys() != after.keys():
        return False
    placement = 'robot_learning_workbench/tasks/placement.py'
    geometry = 'robot_learning_workbench/tasks/geometry2d.py'
    if (workflow.get(placement) != _MODULE_EXTRACTION[placement][1]
            or workflow.get(geometry) != _MODULE_EXTRACTION[geometry][1]):
        return False
    changed = [path for path in before if before[path] != after[path]]
    return (len(changed) == 1 and Path(changed[0]).as_posix().endswith('/' + placement)
            and (before[changed[0]], after[changed[0]]) == _MODULE_EXTRACTION[placement])


def _valid_provenance(files):
    return (isinstance(files, Mapping) and bool(files)
            and all(isinstance(key, str) and isinstance(value, str) and _SHA256.fullmatch(value)
                    for key, value in files.items()))


def _legacy_v1(record, *, append):
    files = record.get('workflow_code')
    if not isinstance(files, Mapping):
        return False
    files = {k: v for k, v in files.items() if v is not None or k not in _OPTIONAL_LEGACY_PINS}
    if not _valid_provenance(files):
        return False
    signatures = LEGACY_V1_WORKFLOWS.get((record.get('stage'), record.get('engine')), {})
    producer = {k: v for k, v in files.items() if is_producer_orchestration(k)}
    core = digest({k: v for k, v in files.items() if k not in producer})
    if append:
        return any(core in permitted for permitted in signatures.values())
    if core in signatures.get(digest(producer), ()):
        return True
    # An unpinned publication module may be filled only if the resulting
    # producer AND its core match the same audited release.
    publication = 'robot_learning_workbench/data/publication.py'
    return publication not in producer and any(
        core in signatures.get(digest({**producer, publication: sha}), ())
        for sha in _OPTIONAL_LEGACY_PINS[publication]
    )


def compatible_workflow(before, after, *, append):
    """Compare producer contracts without changing either recorded provenance map."""
    if _VERSION in before or _VERSION in after:
        if after.get(_VERSION) != WORKFLOW_CONTRACT_VERSION or not _valid_provenance(after.get('workflow_code')):
            return False
        if _VERSION in before:
            return before[_VERSION] == WORKFLOW_CONTRACT_VERSION and _valid_provenance(before.get('workflow_code'))
        return WORKFLOW_CONTRACT_VERSION == 'native-collection/1' and _legacy_v1(before, append=append)

    if 'workflow_code' not in before and 'workflow_code' not in after:
        return True
    old, new = before.get('workflow_code'), after.get('workflow_code')
    if not isinstance(old, Mapping) or not isinstance(new, Mapping):
        return False
    if append:
        old = {k: v for k, v in old.items() if not is_producer_orchestration(k)}
        new = {k: v for k, v in new.items() if not is_producer_orchestration(k)}
    return same_workflow_after_package_split(old, new)
