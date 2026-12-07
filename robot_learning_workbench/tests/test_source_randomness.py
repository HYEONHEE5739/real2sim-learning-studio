"""Source has no user/placeholder Seed; placement owns fresh entropy."""
import copy
import numpy as np
import pytest
from test_placement import scene,params,request
from test_native_dataset import execution,episode
from robot_learning_workbench.tasks import placement
from robot_learning_workbench.data import native


def test_random_xy_creates_a_new_unseeded_generator_per_call(scene,monkeypatch):
    generators=[np.random.default_rng(7),np.random.default_rng(8)];calls=[]
    def fresh(*args,**kwargs):
        calls.append((args,kwargs));return generators[len(calls)-1]
    monkeypatch.setattr(placement.np.random,'default_rng',fresh)
    first=placement.random_xy(request(),params=params(scene));second=placement.random_xy(request(),params=params(scene))
    assert calls==[((),{}),((),{})]
    assert not np.array_equal(first.pose,second.pose)
    with pytest.raises(placement.TaskError):placement.random_xy(request(rng=generators[0]),params=params(scene))


@pytest.mark.parametrize('stage',['source','annotation'])
def test_source_and_annotation_claims_do_not_fabricate_seed_and_source_can_resume(tmp_path,stage):
    cfg=copy.deepcopy(execution(stage));cfg.pop('seed');cfg['rng_policy']='entropy_placement_per_call_v1';cfg['task_code']={'placement.py':'b'*64}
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
    from test_recipe import source_yaml,save
    from robot_learning_workbench.recipe import read_recipe,RecipeError
    doc=read_recipe(save(tmp_path,source_yaml()))
    assert 'seed'not in doc.spec.execution
    with pytest.raises(RecipeError):read_recipe(save(tmp_path,source_yaml().replace('episodes: 2','episodes: 2, seed: 1047')))


def test_seedless_source_converts_without_inventing_episode_seed(tmp_path):
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench.data.lerobot import materialize
    from robot_learning_workbench.data.curation import inspect_dataset
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    cfg=copy.deepcopy(execution('source'));cfg.pop('seed')
    cfg.update(single_task='Pick the red cube.',calibration={'records':{}},urdf_sha256='d'*64)
    cfg['recording'].update(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30)
    with native.NativeRun(tmp_path/'source',cfg)as run:
        segment=run.segment('one');claim=run.claim_attempt(segment);ep=episode(4);ep.seed=None
        segment.write_episode(ep,episode_id='one');segment.record_attempt(claim,status='success',episode_id='one');segment.commit()
    assert inspect_dataset(run.root)['episodes'][0]['seed']is None
    root=materialize(run.root,tmp_path/'official');dataset=LeRobotDataset('workbench/native',root=root,video_backend='pyav')
    assert dataset.num_episodes==1 and len(dataset)==4 and dataset[0]['task']=='Pick the red cube.'


@pytest.mark.parametrize('prior_release', ['before_package_split', 'before_extraction', 'current_package_split'])
def test_source_can_append_with_exact_code_moves_only(tmp_path, prior_release):
    from robot_learning_workbench.data.workflow_migration import _ENGINE_COMMON, _PACKAGE_SPLIT

    workspace = tmp_path / 'source'
    cfg = copy.deepcopy(execution('source'))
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
                    else 'robot_learning_workbench/engines/common.py')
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
    cfg = copy.deepcopy(execution('source'))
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
    cfg = {**copy.deepcopy(execution('source')), 'task_code': {'placement.py': 'b' * 64}, 'workflow_code': before}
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
