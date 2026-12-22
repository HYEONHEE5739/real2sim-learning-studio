"""Native collection and continuation contracts."""

import copy
import pytest

from pathlib import Path
from robot_learning_workbench.data import native
from robot_learning_workbench.data.native import (
    DataError,
    NativeRun,
    read_json,
)
from robot_learning_workbench.engines.common import source_execution_contract
from robot_learning_workbench.recipe import prepare_recipe
from test_native_dataset import episode, execution as source_randomness_execution
from test_recipe_preparation import (
    dataset,
    recipe_preparation_registry as registry,
    scene,
    source_doc,
)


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

def continue_run(path, execution_record, append):
    if append:
        return native.NativeRun(path, execution_record, append=True)
    return native.resume_to(path, path.parent / 'continued', execution_record)


@pytest.mark.parametrize('append', [False, True], ids=['resume_to', 'append'])
def test_continue_requires_same_task_and_model(tmp_path, datagen_contract, append):
    previous = tmp_path / 'previous'
    with native.NativeRun(previous, datagen_contract):
        pass
    with continue_run(previous, datagen_contract, append) as output:
        assert native.read_json(output.root / 'run.json')['execution'] == datagen_contract
    for field in ('task_code', 'model_sha256'):
        with pytest.raises(DataError):
            native.NativeRun(previous, {**datagen_contract, field: 'different'}, append=True)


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
    previous = SimpleNamespace(identity={'dataset': 'source'}, execution={
        'stage': 'source', 'engine': 'mujoco', 'recording': record['recording'],
        'workflow_contract_version': record['workflow_contract_version'],
    })
    annotated = annotation_execution_contract(annotation, previous, **opts)
    assert annotated['workflow_contract_version'] == record['workflow_contract_version']
    assert 'workflow_code' not in annotated and 'workflow_code' not in record


def test_resume_still_pins_solver_model_and_limits(tmp_path):
    from robot_learning_workbench.generation import mimic

    original = source_randomness_execution()
    original['ik']['code_sha256'] = native.file_sha256(Path(mimic.__file__))
    original['ik']['parameters'] = dict(mimic.DLS_PARAMETERS)
    current = copy.deepcopy(original)
    with NativeRun(tmp_path/'original', original):
        pass
    with native.resume_to(tmp_path/'original', tmp_path/'next', current) as owner:
        record = read_json(owner.root/'run.json')
        assert record['execution'] == original and 'execution_history' not in record
    for index, (key, value) in enumerate([('model_sha256', 'c'*64), ('code_sha256', '1'*64),
                                           ('parameters', {}), ('safety', {})]):
        changed = copy.deepcopy(current)
        changed['ik'][key] = value
        with pytest.raises(DataError, match='ik'):
            native.resume_to(tmp_path/'original', tmp_path/str(index), changed)
