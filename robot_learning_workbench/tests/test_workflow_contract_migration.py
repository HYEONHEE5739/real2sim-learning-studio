"""Workflow contract migration contracts and regressions."""

import copy
import json
import pytest

from pathlib import Path
from robot_learning_workbench.data import native
from robot_learning_workbench.data.native import (
    DataError,
    history,
    load_catalog,
    native_api,
    NativeRun,
    read_json,
)
from robot_learning_workbench.data.workflow_migration import same_workflow_after_package_split
from robot_learning_workbench.engines.common import source_execution_contract
from robot_learning_workbench.recipe import prepare_recipe
from test_native_dataset import episode, execution as source_randomness_execution
from test_recipe_preparation import (
    dataset,
    recipe_preparation_registry as registry,
    scene,
    source_doc,
)


# Dataset append

def execution():
    return dict(stage='source',engine='mujoco',scene_identity={'revision':'r'},model_sha256='model',calibration={},task_code={},seed=7,recording={'joint_order':['q'],'position_target_policy':'saturation_inward_v1'},active_objects=['cube'],partition='unpartitioned',rng_policy='source_base_seed_plus_attempt_minus_one',episodes=2)

def add(owner):
    import torch
    number=max((r['attempt'] for r in history(owner.root)),default=0)+1
    segment=owner.segment('source-'+str(number));claim=owner.claim_attempt(segment);ep=native_api()[0]();ep.data={'actions':torch.zeros((2,7))};ep.success=True
    segment.write_episode(ep,episode_id='source-'+str(number));segment.record_attempt(claim,status='success',episode_id='source-'+str(number));segment.commit()

def test_append_records_new_producer_code_without_relabeling_old_closed_segments(tmp_path):
    cfg={**execution(),'workflow_code':{'source.py':'version-one'}};path=tmp_path/'data'
    with NativeRun(path,cfg) as owner:add(owner)
    old=load_catalog(path).episodes[0];header=old.file.parent/'segment.json.gz';raw=header.read_bytes()
    with NativeRun(path,{**cfg,'workflow_code':{'source.py':'version-two'},'episodes':2},append=True) as owner:add(owner)
    assert header.read_bytes()==raw and len(load_catalog(path).episodes)==2
    record=read_json(path/'run.json')
    assert record['execution']['workflow_code']['source.py']=='version-two'
    assert record['execution_history'][0]['workflow_code']['source.py']=='version-one'
    with pytest.raises(DataError):NativeRun(path,{**cfg,'task_code':{'task':'different'}},append=True)

def test_append_does_not_ignore_changed_control_kinematics_or_state_code(tmp_path):
    cfg={**execution(),'workflow_code':{'source.py':'one','robot/control.py':'safe','state.py':'state'}};path=tmp_path/'data'
    with NativeRun(path,cfg) as owner:add(owner)
    for changed in ({'source.py':'two','robot/control.py':'unsafe','state.py':'state'},{'source.py':'two','robot/control.py':'safe','state.py':'other'}):
        with pytest.raises(DataError):NativeRun(path,{**cfg,'workflow_code':changed},append=True)

def test_append_only_exempts_known_producer_paths(tmp_path):
    producer = 'robot_learning_workbench/engines/mujoco/evaluation.py'
    task = 'robot_learning_workbench/tasks/evaluation.py'
    cfg = {**execution(), 'workflow_code': {producer: 'old', task: 'same'}}
    root = tmp_path / 'data'
    with NativeRun(root, cfg) as owner:
        add(owner)
    with NativeRun(root, {**cfg, 'workflow_code': {producer: 'new', task: 'same'}}, append=True):
        pass
    with pytest.raises(DataError, match='workflow_code'):
        NativeRun(root, {**cfg, 'workflow_code': {producer: 'new', task: 'changed'}}, append=True)

def test_data_module_move_keeps_old_source_resume_and_pins_new_helper(tmp_path):
    from robot_learning_workbench.data.native import file_sha256, resume_to

    recipe = 'robot_learning_workbench/recipe.py'
    helper = 'robot_learning_workbench/data/io_primitives.py'
    prior = {recipe: 'b742a0a93a2ac38116b57fec2f881b4d36b1853ba5da64fc6179eacaa9ee8249'}
    # Both digests come from f3caf6c. Pairing that recipe with a later helper
    # would describe a producer that never shipped, not the original move.
    updated = {recipe: '853ebe75b528d3450c668c92e7fbe94a5bd6d4cf0113c064314505f0e49915b2',
               helper: '8ae5bc613a6f3950646c610382a4552ba24e9e0c55196e6f962ab12c97178dcb'}
    source = tmp_path / 'old'
    initial = {**execution(), 'workflow_code': prior}
    with NativeRun(source, initial) as owner:
        add(owner)
    episode = load_catalog(source).episodes[0]
    original = file_sha256(episode.file)
    revised = {**initial, 'workflow_code': updated}
    with resume_to(source, tmp_path / 'resumed', revised) as owner:
        assert file_sha256(load_catalog(owner.root).episodes[0].file) == original
    with pytest.raises(DataError, match='workflow_code'):
        resume_to(source, tmp_path / 'rejected', {
            **revised, 'workflow_code': {**updated, helper: '0' * 64},
        })
    # 3ec0259 added report destination checks after the migration.
    later = 'e29ebfcea1a3c0dddbe3c828c2ebcd3e5383b0f23f6bc24e96f5642a1bc9666c'
    with pytest.raises(DataError, match='workflow_code'):
        resume_to(source, tmp_path / 'mixed', {
            **revised, 'workflow_code': {**updated, helper: later},
        })

def test_new_output_resume_preserves_validated_mixed_producer_history(tmp_path):
    from robot_learning_workbench.data.native import resume_to
    cfg={**execution(),'workflow_code':{'source.py':'one'}};path=tmp_path/'data'
    with NativeRun(path,cfg) as owner:add(owner)
    cfg={**cfg,'workflow_code':{'source.py':'two'}}
    with NativeRun(path,cfg,append=True) as owner:add(owner)
    headers={e.episode_id:(e.file.parent/'segment.json.gz').read_bytes() for e in load_catalog(path).episodes}
    with resume_to(path,tmp_path/'clone',{**cfg,'episodes':3}) as owner:
        assert len(load_catalog(owner.root).episodes)==2
        add(owner)
    after=load_catalog(tmp_path/'clone');assert len(after.episodes)==3
    for e in after.episodes[:2]:assert (e.file.parent/'segment.json.gz').read_bytes()==headers[e.episode_id]


# Source randomness

@pytest.mark.parametrize('stage',['source','annotation'])
def test_source_and_annotation_claims_do_not_fabricate_seed_and_source_can_resume(tmp_path,stage):
    cfg=copy.deepcopy(source_randomness_execution(stage));cfg.pop('seed');cfg['rng_policy']='entropy_placement_per_call_v1';cfg['task_code']={'placement.py':'b'*64}
    with native.NativeRun(tmp_path/'data',cfg)as run:
        seg=run.segment('one');claim=run.claim_attempt(seg);assert 'seed'not in claim
        ep=episode();ep.seed=None;seg.write_episode(ep,episode_id='one');seg.record_attempt(claim,status='success',episode_id='one');seg.commit()
    record=native.load_catalog(run.root).episodes[0];reader=native.open_native(record)
    try:assert reader.load_episode(record.key,'cpu').seed is None
    finally:reader.close()
    if stage=='source':
        with native.NativeRun(run.root,cfg,append=True)as resumed:
            claim=resumed.claim_attempt(resumed.segment('two'));assert claim['attempt']==2 and 'seed'not in claim

def test_source_recipe_requires_no_seed_and_rejects_the_retired_field(tmp_path):
    from test_recipe_preparation import source_yaml
    from test_recipe_preparation import save
    from robot_learning_workbench.recipe import read_recipe,RecipeError
    doc=read_recipe(save(tmp_path,source_yaml()))
    assert 'seed'not in doc.spec.execution
    with pytest.raises(RecipeError):read_recipe(save(tmp_path,source_yaml().replace('episodes: 2','episodes: 2, seed: 1047')))

@pytest.mark.parametrize('prior_release', ['before_package_split', 'before_extraction', 'current_package_split'])
def test_source_can_append_with_exact_code_moves_only(tmp_path, prior_release):
    from robot_learning_workbench.data.workflow_migration import _ENGINE_COMMON, _PACKAGE_SPLIT

    workspace = tmp_path / 'source'
    cfg = copy.deepcopy(source_randomness_execution('source'))
    cfg.update(partition='unpartitioned', task_code={'placement.py': 'b' * 64})
    before, after = {}, {}
    for name, (previous, current) in _PACKAGE_SPLIT.items():
        if previous is not None:
            before[name] = previous
        after[name] = current
    if prior_release != 'current_package_split':
        if prior_release == 'before_extraction':
            before = dict(after)
        for name, (previous, current) in _ENGINE_COMMON.items():
            if previous is not None:
                before.setdefault(name, previous)
            after[name] = current
    cfg['workflow_code'] = before
    with native.NativeRun(workspace, cfg) as run:
        segment = run.segment('one')
        claim = run.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='one')
        segment.record_attempt(claim, status='success', episode_id='one')
        segment.commit()
    moved = {**cfg, 'workflow_code': after}
    altered_path = ('scene_contract/so101.py' if prior_release == 'current_package_split'
                    else 'scene_contract/joint_targets.py')
    with pytest.raises(native.DataError, match='Changed collection contract fields'):
        with native.NativeRun(workspace, {**moved, 'workflow_code': {
                **after, altered_path: 'f' * 64}}, append=True):
            pass
    with native.NativeRun(workspace, moved, append=True):
        pass
    manifest = native.read_json(workspace / 'run.json')
    assert manifest['execution']['workflow_code'] == after
    assert manifest['execution_history'][-1]['workflow_code'] == before
    assert [row.episode_id for row in native.load_catalog(workspace).episodes] == ['one']

@pytest.mark.parametrize('changed', ['none', 'geometry', 'task', 'calibration'])
def test_source_append_preserves_only_the_exact_placement_extraction(tmp_path, changed):
    from robot_learning_workbench.data.workflow_migration import _MODULE_EXTRACTION

    placement_source = 'robot_learning_workbench/tasks/placement.py'
    placement_path = '/installed/' + placement_source
    geometry = 'robot_learning_workbench/tasks/geometry2d.py'
    prior, current = _MODULE_EXTRACTION[placement_source]
    previous_workflow = {name: old for name, (old, _) in _MODULE_EXTRACTION.items() if old is not None}
    current_workflow = {name: new for name, (_, new) in _MODULE_EXTRACTION.items()}
    other_task = {'/installed/tasks/custom.py': 'b' * 64}
    cfg = copy.deepcopy(source_randomness_execution('source'))
    cfg.update(workflow_code=previous_workflow, task_code={**other_task, placement_path: prior})
    root = tmp_path/'data'
    with native.NativeRun(root, cfg) as owner:
        segment = owner.segment('initial')
        claim = owner.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='one')
        segment.record_attempt(claim, status='success', episode_id='one')
        segment.commit()

    moved = {**cfg, 'workflow_code': current_workflow, 'task_code': {**other_task, placement_path: current}}
    if changed == 'geometry':
        current_workflow[geometry] = 'f' * 64
    elif changed == 'task':
        moved['task_code']['/installed/tasks/custom.py'] = 'f' * 64
    elif changed == 'calibration':
        moved['calibration'] = 'different'
    if changed != 'none':
        with pytest.raises(native.DataError, match='Changed collection contract fields'):
            native.NativeRun(root, moved, append=True)
        assert native.read_json(root/'run.json')['execution'] == cfg
    else:
        with native.NativeRun(root, moved, append=True):
            pass
        manifest = native.read_json(root/'run.json')
        assert manifest['execution_history'][-1]['task_code'] == cfg['task_code']
        assert manifest['execution'] == moved
        assert [row.episode_id for row in native.load_catalog(root).episodes] == ['one']

@pytest.mark.parametrize('tampered', [False, True])
def test_verified_utility_move_keeps_source_reopen_compatible(tmp_path, tampered):
    from robot_learning_workbench.data.workflow_migration import _UTILITY_SHARED

    before = {name: old for name, (old, _) in _UTILITY_SHARED.items() if old is not None}
    after = {name: new for name, (_, new) in _UTILITY_SHARED.items()}
    cfg = {**copy.deepcopy(source_randomness_execution('source')), 'task_code': {'placement.py': 'b' * 64}, 'workflow_code': before}
    root = tmp_path/'data'
    with native.NativeRun(root, cfg) as owner:
        segment = owner.segment('one')
        claim = owner.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='one')
        segment.record_attempt(claim, status='success', episode_id='one')
        segment.commit()
    if tampered:
        after['real2sim_builder/exporters/mjcf_articulation.py'] = 'f' * 64
        with pytest.raises(native.DataError, match='Changed collection contract fields'):
            native.NativeRun(root, {**cfg, 'workflow_code': after}, append=True)
    else:
        with native.NativeRun(root, {**cfg, 'workflow_code': after}, append=True):
            pass
        assert native.read_json(root/'run.json')['execution_history'][-1]['workflow_code'] == before
        assert [row.episode_id for row in native.load_catalog(root).episodes] == ['one']


# Workflow contract migration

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
    return {**source_randomness_execution('datagen'), **base, **options}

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


def test_resume_after_constant_move_still_pins_solver_model_and_limits(tmp_path):
    from robot_learning_workbench.generation import mimic

    original = source_randomness_execution()
    original['ik']['code_sha256'] = 'd2805867001621be4e6834626ea8dacd399990b6476f6b7e24ae8c59a9a102dc'
    original['ik']['parameters'] = dict(mimic.DLS_PARAMETERS)
    current = copy.deepcopy(original)
    current['ik']['code_sha256'] = native.file_sha256(Path(mimic.__file__))
    with NativeRun(tmp_path/'original', original):
        pass
    with native.resume_to(tmp_path/'original', tmp_path/'next', current) as owner:
        assert read_json(owner.root/'run.json')['execution_history'][-1] == original
    for index, (key, value) in enumerate([('model_sha256', 'c'*64), ('code_sha256', '1'*64),
                                           ('parameters', {}), ('safety', {})]):
        changed = copy.deepcopy(current)
        changed['ik'][key] = value
        with pytest.raises(DataError, match='ik'):
            native.resume_to(tmp_path/'original', tmp_path/str(index), changed)
