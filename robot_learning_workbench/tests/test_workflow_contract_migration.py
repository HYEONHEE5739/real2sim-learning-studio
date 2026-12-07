"""Continuation at public Native entry points with provenance from released Prepare implementations."""
import json
from pathlib import Path

import pytest

from robot_learning_workbench.data import native
from robot_learning_workbench.data.workflow_migration import same_workflow_after_package_split
from robot_learning_workbench.engines.common import source_execution_contract
from robot_learning_workbench.recipe import prepare_recipe
from test_native_dataset import episode, execution
from test_recipe_preparation import dataset, registry, scene, source_doc


# Full prepare_recipe() output for the same MuJoCo datagen recipe at each revision.
# The JSON stores the first map plus successive updates, including the no-op 4ab43ff.
RELEASES = ('d91712f', 'b37869a', '2960e4c', '4ab43ff', '0c63516', '9f15eba')


def historical_workflow(revision):
    rows = json.loads((Path(__file__).parent / 'fixtures/datagen_workflow_history.json').read_text())
    code = {}
    for commit in RELEASES:
        code.update(rows[commit])
        if commit == revision:
            return code
    raise ValueError(revision)


@pytest.fixture
def datagen_contract(tmp_path, scene):
    dataset(tmp_path, scene)
    options = {'seed': 1047, 'target_successes': 2, 'max_attempts': 4}
    doc = source_doc(
        tmp_path, stage='datagen', inputs={'scene': 'scene/scene.json', 'dataset': 'data'},
        functions={'acceptance': {'function': 'pick_place.v8_datagen',
                                  'params': {'object': 'cube_red', 'target': 'cup'}}},
        execution=options,
    )
    plan = prepare_recipe(doc, scene=scene, tasks=registry(), inputs={})
    # Both engines use this builder before adding Datagen's IK identity and source pool.
    base = source_execution_contract(
        plan, engine='mujoco', model_sha256='d' * 64, urdf_sha256='e' * 64,
        model_config={}, active_objects=plan.object_order,
        joint_order=['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper'],
    )
    return {**execution('datagen'), **base, **options}


def legacy_execution(current, revision):
    before = dict(current)
    before.pop('workflow_contract_version', None)
    before['workflow_code'] = historical_workflow(revision)
    before['task_code'] = dict(current['task_code'])
    for path in before['task_code']:
        if path.endswith('/robot_learning_workbench/tasks/placement.py'):
            before['task_code'][path] = before['workflow_code']['robot_learning_workbench/tasks/placement.py']
    return before


def continue_run(path, execution_record, append):
    if append:
        return native.NativeRun(path, execution_record, append=True)
    return native.resume_to(path, path.parent / 'continued', execution_record)


@pytest.mark.parametrize('revision', RELEASES)
@pytest.mark.parametrize('append', [False, True], ids=['resume_to', 'append'])
def test_full_legacy_datagen_can_continue_without_relabeling_segments(tmp_path, datagen_contract, revision, append):
    old = legacy_execution(datagen_contract, revision)
    previous = tmp_path / 'previous'
    with native.NativeRun(previous, old) as run:
        seg = run.segment('generated')
        claim = run.claim_attempt(seg)
        seg.write_episode(episode(), episode_id='generated-1')
        seg.record_attempt(claim, status='success', episode_id='generated-1')
        seg.commit()
    header = next(previous.glob('segments/*/segment.json.gz'))
    original_bytes = header.read_bytes()

    with continue_run(previous, datagen_contract, append) as reopened:
        output = reopened.root

    catalog = native.load_catalog(output)
    assert [ep.episode_id for ep in catalog.episodes] == ['generated-1']
    assert (output / header.relative_to(previous)).read_bytes() == original_bytes
    manifest = native.read_json(output / 'run.json')
    assert manifest['execution_history'][-1] == old
    assert manifest['execution']['workflow_code'] == datagen_contract['workflow_code']
    assert manifest['execution']['workflow_contract_version'] == datagen_contract['workflow_contract_version']


@pytest.mark.parametrize('append', [False, True], ids=['resume_to', 'append'])
def test_unknown_legacy_generator_source_still_blocks(tmp_path, datagen_contract, append):
    old = legacy_execution(datagen_contract, 'd91712f')
    old['workflow_code']['robot_learning_workbench/generation/reference/data_generator.py'] = 'f' * 64
    previous = tmp_path / 'previous'
    with native.NativeRun(previous, old):
        pass
    manifest = (previous / 'run.json').read_bytes()

    with pytest.raises(native.DataError) as error:
        continue_run(previous, datagen_contract, append)

    assert error.value.code == 'RESUME_INCOMPATIBLE'
    assert (previous / 'run.json').read_bytes() == manifest


@pytest.mark.parametrize('append', [False, True], ids=['resume_to', 'append'])
def test_legacy_unpinned_helpers_can_be_null(tmp_path, datagen_contract, append):
    old = legacy_execution(datagen_contract, '9f15eba')
    for path in ('robot_learning_workbench/data/lineage.py', 'robot_learning_workbench/data/publication.py',
                 'real2sim_builder/native_mujoco/replay.py'):
        old['workflow_code'][path] = None
    previous = tmp_path / 'old'
    with native.NativeRun(previous, old):
        pass
    with continue_run(previous, datagen_contract, append):
        pass


@pytest.mark.parametrize('path,known_sha', [
    ('robot_learning_workbench/data/lineage.py', '21455db352ece5f2152474df5adaecd4cab788dce5ffae93682a100b0a192317'),
    ('robot_learning_workbench/data/publication.py', 'b5b302cc57e1f5a808cc304759d933b9abfd0fa620c030f2aa602ebf137637b1'),
    ('real2sim_builder/native_mujoco/replay.py', '9d656d16060e78d5d994d3e4f5899a60443f8b0c93ef9de5fc9bf4ad63ef1ebb'),
])
def test_old_unpinned_helpers_only_accept_audited_implementations(path, known_sha):
    assert same_workflow_after_package_split({path: None}, {path: known_sha})
    assert not same_workflow_after_package_split({path: None}, {path: '0' * 64})


def test_legacy_append_allows_orchestration_update_but_clone_requires_known_producer(tmp_path, datagen_contract):
    old = legacy_execution(datagen_contract, 'd91712f')
    for path in ('recipe_inputs.py', 'ipc.py', 'preview.py', 'engines/common.py'):
        old['workflow_code']['robot_learning_workbench/' + path] = 'c' * 64
    previous = tmp_path / 'old'
    with native.NativeRun(previous, old):
        pass
    with pytest.raises(native.DataError, match='workflow_code'):
        native.resume_to(previous, tmp_path / 'clone', datagen_contract)
    with native.NativeRun(previous, datagen_contract, append=True):
        pass


@pytest.mark.parametrize('append', [False, True], ids=['resume_to', 'append'])
def test_matching_version_allows_provenance_only_refactor_and_keeps_actual_hashes(
        tmp_path, datagen_contract, append):
    old = dict(datagen_contract)
    old['workflow_code'] = {**old['workflow_code'], 'robot_learning_workbench/generation/mimic.py': '1' * 64}
    previous = tmp_path / 'previous'
    with native.NativeRun(previous, old):
        pass

    with continue_run(previous, datagen_contract, append) as output:
        manifest = native.read_json(output.root / 'run.json')
        assert manifest['execution_history'][-1] == old
        assert manifest['execution'] == datagen_contract


@pytest.mark.parametrize('field,changed', [('workflow_contract_version', 'native-collection/999'),
                                          ('calibration', 'different device')])
def test_matching_file_hashes_cannot_mask_incompatible_contract(tmp_path, datagen_contract, field, changed):
    previous = tmp_path / 'previous'
    with native.NativeRun(previous, datagen_contract):
        pass

    with pytest.raises(native.DataError) as error:
        native.resume_to(previous, tmp_path / 'continued', {**datagen_contract, field: changed})
    assert error.value.code == 'RESUME_INCOMPATIBLE'


def test_source_and_annotation_record_current_contract_separately_from_input(tmp_path, scene):
    from types import SimpleNamespace
    from robot_learning_workbench.engines.common import annotation_execution_contract
    from test_recipe_preparation import annotation_doc

    source = prepare_recipe(source_doc(tmp_path), scene=scene, tasks=registry())
    opts = dict(engine='mujoco', model_sha256='a' * 64, urdf_sha256='b' * 64, model_config={})
    record = source_execution_contract(source, active_objects=source.object_order, joint_order=[], **opts)
    assert record['workflow_contract_version'] == 'native-collection/1'

    dataset(tmp_path, scene)
    annotation = prepare_recipe(annotation_doc(tmp_path), scene=scene, tasks=registry())
    # An Annotation may use a Source with an older contract. Its producer is today's engine.
    previous = SimpleNamespace(identity={'dataset': 'source'}, execution={
        'stage': 'source', 'engine': 'mujoco', 'recording': record['recording'],
        'workflow_contract_version': 'native-collection/0',
    })
    annotated = annotation_execution_contract(annotation, previous, **opts)
    assert annotated['workflow_contract_version'] == record['workflow_contract_version']
    assert annotated['workflow_code'] != record['workflow_code']
