"""Native collection and continuation contracts."""

import copy
import pytest

from robot_learning_workbench.data import native
from robot_learning_workbench.data.native import (
    DataError,
    NativeRun,
    read_json,
)
from robot_learning_workbench.engines.common import source_execution_contract
from robot_learning_workbench.recipe import prepare_recipe
from checkpoint_fixture import episode, execution as source_randomness_execution
from dataclasses import replace
from authoring_fixture import (
    dataset,
    recipe_preparation_registry as registry,
    scene,
    source_doc,
)


# Source randomness

@pytest.mark.parametrize('stage',['source','annotation'])
def test_source_and_annotation_claims_do_not_fabricate_seed_and_source_can_resume(tmp_path,stage):
    cfg=copy.deepcopy(source_randomness_execution(stage));cfg.pop('seed');cfg['rng_policy']='entropy_placement_per_call_v1'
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
    from authoring_fixture import source_yaml
    from authoring_fixture import save
    from robot_learning_workbench.recipe import read_recipe,RecipeError
    doc=read_recipe(save(tmp_path,source_yaml()))
    assert 'seed'not in doc.spec.execution
    with pytest.raises(RecipeError):read_recipe(save(tmp_path,source_yaml().replace('episodes: 2','episodes: 2, seed: 1047')))

def with_cameras(plan):
    cameras = {name: {'frame_id': 'world', 'fx': 500} for name in ('side', 'wrist')}
    package = replace(plan.scene, scene=dict(plan.scene.scene, cameras=cameras))
    return replace(plan, scene=package)


@pytest.fixture
def model(tmp_path):
    path = tmp_path/'robot.urdf'
    path.write_text('<robot name="fixture"><joint type="revolute" name="arm">'
                    '<axis xyz="1 0 0"/><parent link="base"/><child link="tool"/></joint></robot>')
    return path


@pytest.fixture
def datagen_contract(tmp_path, scene, model):
    dataset(tmp_path, scene)
    options = {'seed': 1047, 'target_successes': 2, 'max_attempts': 4}
    doc = source_doc(
        tmp_path, stage='datagen', inputs={'scene': 'scene/scene.json', 'dataset': 'data'},
        functions={'acceptance': {'function': 'pick_place.v8_datagen',
                                  'params': {'object': 'cube_red', 'target': 'cup'}}},
        execution=options,
    )
    plan = prepare_recipe(doc, scene=scene, tasks=registry(), inputs={})
    plan = with_cameras(plan)
    # Both engines use this builder before adding Datagen's IK identity and source pool.
    base = source_execution_contract(
        plan, engine='mujoco', robot_model=model,
        model_config={}, active_objects=plan.object_order,
        joint_order=['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper'],
    )
    return {**source_randomness_execution('datagen'), **base, **options}

def continue_run(path, execution_record, append, name='continued'):
    if append:
        return native.NativeRun(path, execution_record, append=True)
    return native.resume_to(path, path.parent / name, execution_record)


@pytest.mark.parametrize('append', [False, True], ids=['resume_to', 'append'])
def test_continue_requires_same_task_and_model(tmp_path, datagen_contract, append):
    previous = tmp_path / 'previous'
    with native.NativeRun(previous, datagen_contract):
        pass
    with continue_run(previous, datagen_contract, append) as output:
        assert native.read_json(output.root / 'run.json')['execution'] == datagen_contract
    before = {p: p.read_bytes() for p in previous.rglob('*') if p.is_file()}
    for field, replacement in [('source_functions', {'acceptance': {'name': 'different'}}),
                               ('robot_model', {'arm': {'axis': {'xyz': [0., 1., 0.]}}})]:
        assert field in datagen_contract
        with pytest.raises(DataError, match=field) as error:
            continue_run(previous, {**datagen_contract, field: replacement}, append, name='bad-'+field)
        assert error.value.code == 'RESUME_INCOMPATIBLE'
        assert not (tmp_path / ('bad-'+field)).exists()
        assert before == {p: p.read_bytes() for p in previous.rglob('*') if p.is_file()}


@pytest.mark.parametrize('field,changed', [('workflow_contract_version', 'native-collection/999'),
                                          ('execution_basis', {'units': 'deg'})])
def test_incompatible_execution_contract_cannot_continue(tmp_path, datagen_contract, field, changed):
    previous = tmp_path / 'previous'
    with native.NativeRun(previous, datagen_contract):
        pass

    with pytest.raises(native.DataError) as error:
        native.resume_to(previous, tmp_path / 'continued', {**datagen_contract, field: changed})
    assert error.value.code == 'RESUME_INCOMPATIBLE'

def test_source_and_annotation_record_current_contract_separately_from_input(tmp_path, scene, model):
    from types import SimpleNamespace
    from robot_learning_workbench.engines.common import annotation_execution_contract
    from authoring_fixture import annotation_doc

    source = prepare_recipe(source_doc(tmp_path), scene=scene, tasks=registry())
    source = with_cameras(source)
    opts = dict(engine='mujoco', robot_model=model, model_config={})
    record = source_execution_contract(source, active_objects=source.object_order, joint_order=[], **opts)
    assert record['workflow_contract_version'] == 'native-collection/1'

    dataset(tmp_path, scene)
    annotation = prepare_recipe(annotation_doc(tmp_path), scene=scene, tasks=registry())
    annotation = with_cameras(annotation)
    previous = SimpleNamespace(identity={'dataset': 'source'}, execution={
        **record, 'stage': 'source', 'engine': 'mujoco', 'recording': record['recording'],
        'workflow_contract_version': record['workflow_contract_version'],
    })
    annotated = annotation_execution_contract(annotation, previous, **opts)
    assert annotated['workflow_contract_version'] == record['workflow_contract_version']
    assert 'workflow_code' not in annotated and 'workflow_code' not in record


@pytest.mark.parametrize('engine', ['mujoco', 'isaac'])
def test_annotation_prepares_source_once_and_reads_existing_payload(tmp_path, scene, monkeypatch, engine):
    from dataclasses import asdict
    from importlib import import_module
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock
    from authoring_fixture import annotation_doc
    from checkpoint_fixture import labelled_execution
    from robot_learning_workbench.data import recording
    from robot_learning_workbench.engines import common

    cfg = labelled_execution('pick red cube')
    cfg.update(stage='source', scene_identity=asdict(scene.identity), active_objects=['cube_red'])
    cfg['recording']['resolution'] = [640,480]
    with NativeRun(tmp_path/'data', cfg) as owner:
        seg = owner.segment('a')
        seg.write_episode(episode(3), episode_id='source')
        seg.commit()
    load = Mock(wraps=native.load_catalog)
    monkeypatch.setattr(native, 'load_catalog', load)
    monkeypatch.setattr(common, 'load_catalog', load)
    doc = annotation_doc(tmp_path)
    plan = prepare_recipe(doc, scene=scene, tasks=registry())
    annotation = import_module('robot_learning_workbench.engines.' + engine + '.annotation')
    if engine == 'isaac':
        monkeypatch.setitem(sys.modules, 'isaaclab.envs', SimpleNamespace(ManagerBasedEnv=None))
    source = plan.catalogs['dataset'].episodes[0]
    source.file.unlink()
    def replay(_plan, catalog):
        assert catalog is plan.catalogs['dataset']
        common.load_recorded_episode(catalog.episodes[0])
    monkeypatch.setattr(recording, 'replay_settings', replay)
    with pytest.raises((OSError, FileNotFoundError)):
        annotation.run(plan, events=lambda _:None, commands=lambda:())
    load.assert_called_once()
    with pytest.raises(native.DataError):
        common.input_catalog(SimpleNamespace(resolved_inputs=plan.resolved_inputs))
    assert load.call_count == 2


def test_resume_still_pins_solver_model_and_limits(tmp_path):
    from robot_learning_workbench.generation import mimic

    original = source_randomness_execution()
    original['ik']['parameters'] = dict(mimic.DLS_PARAMETERS)
    current = copy.deepcopy(original)
    with NativeRun(tmp_path/'original', original):
        pass
    with native.resume_to(tmp_path/'original', tmp_path/'next', current) as owner:
        record = read_json(owner.root/'run.json')
        assert record['execution'] == original and 'execution_history' not in record
    for index, (key, value) in enumerate([('frame', 'world'), ('joint_order', ['wrong']),
                                           ('parameters', {}), ('safety', {})]):
        changed = copy.deepcopy(current)
        changed['ik'][key] = value
        with pytest.raises(DataError, match='ik'):
            native.resume_to(tmp_path/'original', tmp_path/str(index), changed)


def test_generation_skips_only_short_recordings_and_bounds_source_streams(tmp_path):
    import torch
    from robot_learning_workbench.data.recording import validate_generation_episodes, validate_source_stream_count

    def make(name, frames):
        with NativeRun(tmp_path/name, source_randomness_execution('annotation')) as owner:
            segment = owner.segment('recordings')
            for count in frames:
                sample = episode(count)
                signal = (torch.arange(count) >= 3).int()
                if name == 'invalid':
                    signal[-1] = 0
                sample.data['obs']['datagen_info'] = {'subtask_term_signals':{'grasp': signal}}
                segment.write_episode(sample, episode_id='demo-'+str(count))
            segment.commit()
        return native.load_catalog(owner.root)

    notices = []
    chosen = validate_generation_episodes(make('mixed', [24,8]), notices=notices)
    assert [ep.episode_id for ep in chosen] == ['demo-24']
    assert 'demo-8' in notices[0] and '1/2' in notices[0]
    with pytest.raises(ValueError, match='0/1'):
        validate_generation_episodes(make('short', [8]))
    with pytest.raises(ValueError, match='마커 순서'):
        validate_generation_episodes(make('invalid', [24]))
    assert validate_source_stream_count(live=False, available=2, requested=8) == 2
    assert validate_source_stream_count(live=True, available=2, requested=8) == 1


def test_generation_summary_keeps_cancel_and_shortfall_separate(tmp_path):
    import json
    from types import SimpleNamespace
    from robot_learning_workbench.engines.common import generation_result
    from robot_learning_workbench.attempt_progress import _attempt_book

    opts = dict(target_successes=3, max_attempts=1000, previous_episodes=1)
    rows = [dict(status='success', episode_id='success') for _ in range(2)]
    rows += [dict(status='failure', episode_id=None) for _ in range(997)]
    rows.append(dict(status='cancelled',episode_id=None))
    owner = SimpleNamespace(root=tmp_path, attempt_progress=_attempt_book(rows,1,opts))
    result = generation_result(owner, opts, 2, 1000, True)
    assert result.status == 'cancelled' and result.completed_episodes == 2
    summary = result.attempt_summary
    assert summary['added_episodes'] == 1 and summary['failures'] == 997
    assert not summary['target_reached'] and summary['budget_exhausted'] and summary['shortfall'] == 1
    assert len(json.dumps(summary)) < 1500
