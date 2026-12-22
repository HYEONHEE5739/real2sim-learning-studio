"""Curation lineage contracts and regressions."""

import json
import numpy as np
import pytest
import subprocess
import sys

from dataclasses import asdict
from pathlib import Path
from robot_learning_workbench.data import curation, curation as c, native, native as n, revisions
from robot_learning_workbench.data.curation import load_curation, save_curation, split_dataset
from robot_learning_workbench.data.native import (
    atomic_json,
    DataError,
    file_sha256,
    load_catalog,
    NativeRun,
    read_json,
)
from robot_learning_workbench.data.quality import motion_quality
from robot_learning_workbench.ui.operations import execute
from scene_contract.package import SceneIdentity
from test_native_dataset import episode, execution
from types import SimpleNamespace


# Curation

def test_expert_curation_does_not_score_intervened_rollouts():
    settings = execution('simulation_evaluation')
    attempts = [dict(status='success', episode_id='evaluation-1', diagnostics={'expert_frames': 3}),
                dict(status='cancelled', episode_id=None, diagnostics={'expert_frames': 1})]
    assert c.evaluation_summary(settings, attempts)['success_rate'] == .5
    report = c.evaluation_summary(dict(settings, expert_round=2), attempts)
    assert report['expert_round'] == 2 and report['expert_frames'] == 3
    assert report['success_rate'] is None and report['cancelled'] == 1


@pytest.fixture
def source(tmp_path):
    import torch
    cfg=execution('simulation_evaluation');cfg['recording'].update(units='m_rad_s',pose_frame='robot_base')
    with n.NativeRun(tmp_path/'source',cfg) as run:
        for i in range(2):
            seg=run.segment('ep'+str(i));claim=run.claim_attempt(seg);ep=episode(6)
            ep.data['joint_targets']=torch.arange(i*36,(i+1)*36,dtype=torch.float64).reshape(6,6)
            ep.data['obs']['policy']['joint_pos']=ep.data['joint_targets']*.5
            ep.data['obs']['events']={'grasp':torch.tensor([[0],[0],[1],[1],[1],[1]],dtype=torch.uint8)}
            ep.success=bool(i);seg.write_episode(ep,episode_id='e'+str(i),metadata={'category':'max_steps' if not i else 'placement_success','source_lineage':{'id':'original'}})
            seg.record_attempt(claim,status='success' if i else 'failure',episode_id='e'+str(i));seg.commit()
        seg=run.segment('cancel');claim=run.claim_attempt(seg);seg.record_attempt(claim,status='cancelled');seg.commit()
    return n.load_catalog(run.root)

def test_review_keeps_completed_failure_and_attempt_scope(source,tmp_path):
    view=c.save_curation(tmp_path/'v1.json',source,order=['e0'],frame_ranges={'e0':(2,5)})
    review=c.inspect_dataset(view)
    assert review['selected_frames']==3 and len(review['episodes'])==1
    assert review['episodes'][0]['recorded_success'] is False
    assert review['episodes'][0]['selection_range']==[2,5]
    assert len(review['source_attempts'])==3 and review['attempt_scope']=='original_native_run'
    assert c.filter_episodes(source,recorded_success=False)==('e0',)
    assert c.filter_episodes(source,category='placement_success')==('e1',)

def test_legacy_execute_preserves_first_frame_and_reports_missing_command_kind(tmp_path):
    import torch
    root = tmp_path / 'legacy'
    with NativeRun(root, dict(stage='real_evaluation', mode='execute')) as run:
        segment = run.segment('legacy')
        data = episode(2)
        data.data['obs']['events'] = {'command_sent': torch.ones(2, dtype=torch.bool)}
        data.data['obs']['evaluation'] = {'encoded_follower_target_rad_available': torch.ones(2, dtype=torch.bool)}
        segment.write_episode(data, episode_id='old', metadata=dict(
            execution_mode='execute', status='unscored', training_promotion={'media': {'side': {}, 'wrist': {}}}))
        segment.commit()
    before = {p: file_sha256(p) for p in root.rglob('*') if p.is_file()}
    row, = c.real_eval_export_candidates(root)['episodes']
    assert row['frame_range'] is None
    assert 'command_kind' in row['reason']
    assert n.read_array(load_catalog(root).episodes[0], 'obs/events/command_sent').tolist() == [True, True]
    assert before == {p: file_sha256(p) for p in before}


def test_selected_half_open_rows_and_split_stream_only_selected_frames(source,tmp_path):
    view=c.save_curation(tmp_path/'view.json',source,frame_ranges={'e0':(1,4),'e1':(2,6)},splits={'train':['e0'],'val':['e1']})
    selected=c.select_split(view,'train')
    actual=n.read_array(view.episodes[0],'joint_targets')
    np.testing.assert_array_equal(np.concatenate(list(c._chunks(selected,'joint_targets',2,{}))),actual)
    assert actual.shape==(3,6) and actual.dtype==np.float64
    assert c._field_semantics(view,'joint_targets')['unit']=='rad'

def test_missing_review_field_and_nonfinite_values_are_explicit(source):
    with pytest.raises(n.DataError):list(c._chunks(source.episodes,'missing',2,{}))
    with pytest.raises(n.DataError):c._numeric(np.array([[float('nan')]]),'joint_targets')

def test_saved_revision_rejects_unknown_split_and_empty_or_malformed_rows(source,tmp_path):
    import json
    view=c.save_curation(tmp_path/'v.json',source)
    doc=n.read_json(view.root)
    for key,value in [('splits',{'typo':['e0']}),('selections',[]),('source',{'path':3})]:
        broken={**doc,key:value};path=tmp_path/(key+'.json');path.write_text(json.dumps(broken))
        with pytest.raises(n.DataError):c.load_curation(path)

def test_split_algorithm_preserves_original_order_and_global_rng(tmp_path):
    source = dataset(tmp_path/'source', count=2)
    before=np.random.get_state();result=c.split_dataset(source,train_fraction=.5,seed=7)
    expected=np.random.default_rng(7).choice(['e0','e1'],1,replace=False).tolist()
    assert result['splits']['train']==expected
    assert result['splits']['val']==[id_ for id_ in ['e0','e1'] if id_ not in expected]
    np.testing.assert_array_equal(before[1],np.random.get_state()[1])

def test_position_distribution_uses_reference_scene_frame_and_selected_start(source,tmp_path):
    import h5py
    from types import SimpleNamespace
    for ep in source.episodes:
        with h5py.File(ep.file,'r+') as f:
            matrices=np.repeat(np.eye(4)[None],6,axis=0);matrices[:,0,3]=np.arange(6)
            f['data/'+ep.key].create_dataset('obs/datagen_info/object_pose/cube',data=matrices)
    # Explicit synthetic frame fixture, independent of live/dynamic engine state.
    scene=SimpleNamespace(scene={'frames':{'world':{'parent':None,'T_parent_from_frame':np.eye(4).tolist(),'state':'reference'},'robot_base':{'parent':'world','T_parent_from_frame':np.eye(4).tolist(),'state':'reference'},'workspace':{'parent':'world','T_parent_from_frame':np.array([[0.,-1,0,10],[1,0,0,0],[0,0,1,0],[0,0,0,1]]).tolist(),'state':'reference'}}},identity=__import__('scene_contract.package',fromlist=['SceneIdentity']).SceneIdentity(**source.execution['scene_identity']))
    view=c.save_curation(tmp_path/'view.json',n.load_catalog(source.root),order=['e0'],frame_ranges={'e0':(2,5)})
    result=c.position_distribution(view,'cube',scene=scene,frame='workspace')
    assert result['frame']=='workspace' and result['unit']=='m'
    np.testing.assert_array_equal(result['points'][0]['xyz_m'],[0,8,0])
    assert result['points'][0]['original_frame']==2

def test_split_seed_and_rule_survive_revision_reload(tmp_path):
    source = dataset(tmp_path/'source', count=2)
    generated=c.split_dataset(source,seed=17,train_fraction=.5)
    v1=c.save_curation(tmp_path/'v1.json',source,splits=generated['splits'],split_provenance=generated)
    loaded=n.load_catalog(v1.root)
    assert loaded.metadata['split_provenance']['seed']==17
    assert loaded.metadata['split_provenance']['rule']==generated['rule']
    v2=c.save_curation(tmp_path/'v2.json',loaded)
    assert v2.metadata['split_provenance']==loaded.metadata['split_provenance']

def test_unknown_velocity_units_are_not_labelled_rad_s(source):
    from dataclasses import replace
    unknown=replace(source,execution={**source.execution,'recording':{**source.execution['recording'],'units':'degree'}})
    assert c._field_semantics(unknown,'states/joint_vel')['unit']=='unknown'

def test_malformed_json_root_is_structured_error(tmp_path):
    p=tmp_path/'bad.json';p.write_text('[]')
    with pytest.raises(n.DataError):c.load_curation(p)

def test_invalid_assignments_return_structured_error(source):
    with pytest.raises(n.DataError):c.split_dataset(source,assignments={'e0':[],'e1':'val'})

def test_identity_checked_relocation_is_usable_and_new_revision_persists_it(source,tmp_path):
    view=c.save_curation(tmp_path/'v1.json',source)
    moved=tmp_path/'moved';source.root.rename(moved)
    loaded=c.load_curation(view.root,relocations={str(source.root):str(moved)})
    assert c.inspect_dataset(loaded)['selected_frames']==12
    next_view=c.save_curation(tmp_path/'v2.json',loaded,order=['e1'])
    assert c.inspect_dataset(n.load_catalog(next_view.root))['selected_frames']==6
    assert c.revision_history(next_view)[-1]['path']==str(moved)

def test_curated_merged_official_review_keeps_known_policy_units(tmp_path):
    from test_dataset_publication import lerobot_dataset_source as create
    from robot_learning_workbench.data import lerobot
    one=create(tmp_path,'one');two=create(tmp_path,'two')
    merged=lerobot.merge([one,two],tmp_path/'merged',task='Pick red cube')
    view=c.save_curation(tmp_path/'view.json',merged)
    semantics=c._field_semantics(view,'action')
    assert semantics['unit']=='rad'
    assert semantics['joint_order']==one.execution['recording']['joint_order']

def test_review_force_rows_preserve_values_and_units():
    from types import SimpleNamespace
    rows=np.ones((6,2,3),dtype=np.float32)
    actual=c._numeric(rows,'states/contact_force_w')
    assert actual.shape==(6,6) and actual.dtype==np.float32
    assert c._field_semantics(SimpleNamespace(execution={},metadata={},episodes=[]),'states/contact_force_w')['unit']=='N'


# Curation lineage

def ancestor(episode_id):
    return {'dataset': {'dataset_id': 'source-A'}, 'episode_id': episode_id}

def test_split_keeps_transitively_related_demonstrations_on_one_side(tmp_path):
    output = tmp_path / 'mimic'
    with NativeRun(output, {'stage': 'datagen', 'seed': 3}) as run:
        segment = run.segment('fixture')
        for index, origins in enumerate((['a'], ['a', 'b'], ['b'], ['c'], ['d'])):
            segment.write_episode(episode(2), episode_id=f'e{index}',
                                  metadata={'source_lineage': [
                                      {'dataset': {'dataset_id': 'annotation-A'}, 'episode_id': f'annotated-{key}',
                                       'source_lineage': ancestor(key)} for key in origins
                                  ]})
        segment.commit()

    allocation = split_dataset(output, seed=7)
    assert allocation == split_dataset(output, seed=7)
    memberships = {name: role for role, names in allocation['splits'].items() for name in names}
    assert memberships['e0'] == memberships['e1'] == memberships['e2']
    assert set(memberships.values()) == {'train', 'val'}
    assert allocation['actual_train_fraction'] == .8
    with pytest.raises(DataError, match='lineage|ancestry'):
        save_curation(tmp_path / 'bad.json', output, splits={'train': ['e0', 'e2'], 'val': ['e1']})
    assert not (tmp_path / 'bad.json').exists()

def test_source_references_link_distinct_curated_views_to_the_original_episode(tmp_path):
    from robot_learning_workbench.data.lineage import source_reference

    with NativeRun(tmp_path / 'source', {'stage': 'source'}) as run:
        segment = run.segment('fixture')
        segment.write_episode(episode(2), episode_id='first', metadata={'source_session_id': 'session-A'})
        segment.commit()
    original = load_catalog(run.root)
    refs = []
    for name in ('one', 'two'):
        view = save_curation(tmp_path / (name+'.json'), original)
        refs.append(source_reference(view, view.episodes[0]))
    assert refs[0]['dataset'] != refs[1]['dataset']
    assert all(ref['original_dataset_id'] == original.identity.dataset_id and
               ref['original_episode_id'] == 'first' and ref['source_session_id'] == 'session-A' for ref in refs)
    with NativeRun(tmp_path / 'annotation', {'stage': 'annotation'}) as derived:
        segment = derived.segment('fixture')
        for index, ref in enumerate(refs):
            segment.write_episode(episode(2), episode_id=f'a{index}', metadata={'source_lineage': ref})
        segment.commit()
    with pytest.raises(DataError, match='two independent'):
        split_dataset(derived.root)

def test_missing_derived_lineage_cannot_be_saved_as_a_verified_split(tmp_path):
    with NativeRun(tmp_path / 'unknown', {'stage': 'datagen', 'seed': 1}) as run:
        segment = run.segment('fixture')
        segment.write_episode(episode(2), episode_id='known', metadata={'source_lineage': ancestor('original')})
        segment.write_episode(episode(2), episode_id='unknown')
        segment.commit()
    with pytest.raises(DataError, match='Complete source lineage'):
        split_dataset(run.root, assignments={'known': 'train', 'unknown': 'val'})

@pytest.mark.parametrize('lineage, reason', [
    ({'source_lineage': ancestor('a')}, 'Shared source ancestry'),
    ({'source_session_id': 'session-A'}, 'Shared source ancestry'),
    ({}, 'Complete source lineage'),
])
def test_reopen_rechecks_lineage_for_saved_multi_role_selection(tmp_path, lineage, reason):
    with NativeRun(tmp_path / 'mimic', {'stage': 'datagen', 'seed': 3}) as run:
        segment = run.segment('fixture')
        segment.write_episode(episode(2), episode_id='first',
                              metadata={'source_lineage': ancestor('a'), 'source_session_id': 'session-A'})
        segment.write_episode(episode(2), episode_id='second', metadata=lineage)
        segment.commit()
    path = tmp_path / 'legacy.json'
    save_curation(path, run.root)
    atomic_json(path, {**read_json(path), 'splits': {'train': ['first'], 'val': ['second']}})
    with pytest.raises(DataError, match=reason):
        load_curation(path)

def test_group_allocation_uses_closest_ratio_without_breaking_groups():
    from robot_learning_workbench.data.lineage import closest_train_groups

    groups = [list(range(16)), list(range(16, 32)), list(range(32, 50))]
    train = closest_train_groups(groups, target=40, total=50)
    assert len(train) == 34
    assert all(not (train & set(group)) or set(group) <= train for group in groups)


# Curation quality

def test_catalog_marks_relative_idle_and_jitter_outliers_without_excluding(tmp_path):
    import torch
    settings=execution('source');settings['recording'].update(units='m_rad_s',pose_frame='robot_base',fps=30)
    with NativeRun(tmp_path/'source',settings)as run:
        segment=run.segment('batch')
        for i in range(6):
            ep=episode(90);times=np.arange(90)/30;q=np.tile(times[:,None]*.1,(1,6));eef=np.tile(np.eye(4),(90,1,1));eef[:,0,3]=times*.01
            if i==5:q[:,0]=np.where(np.arange(90)%2,.2,-.2);eef[:,0,3]=0
            ep.data['joint_targets']=torch.from_numpy(q);ep.data['obs']['datagen_info']={'eef_pose':{'tool0':torch.from_numpy(eef)},'object_pose':{'cube_red':torch.from_numpy(np.tile(np.eye(4),(90,1,1)))}}
            segment.write_episode(ep,episode_id='e'+str(i),metadata={'success_source':'recording_only'})
        segment.commit()
    before=file_sha256(load_catalog(run.root).episodes[0].file)
    result=execute({'operation':'catalog','arguments':{'path':str(run.root)}})
    rows=result['inspection']['episodes'];quality=rows[-1]['quality']
    assert 'EE 정지 비율 높음'in quality['flags'] and '명령 Jitter 높음'in quality['flags']
    assert quality['stop_fraction']==1 and quality['jitter']>100
    assert not rows[0]['quality']['flags']
    assert len(rows)==6 and all(row['success_source']=='recording_only'for row in rows)
    assert file_sha256(load_catalog(run.root).episodes[0].file)==before

def test_excluding_short_episodes_does_not_reclassify_unchanged_motion(tmp_path):
    import torch
    from robot_learning_workbench.data.revisions import save_revision,editor_catalog
    from robot_learning_workbench.data.quality import motion_quality
    settings=execution('source');settings['recording'].update(units='m_rad_s',pose_frame='robot_base',fps=30)
    workspace=tmp_path/'space'
    with NativeRun(workspace/'source/demo',settings)as run:
        segment=run.segment('batch')
        for index,stationary in enumerate((.7,.7,.2,.75,.75,.2,.2,.2,.2,.4),1):
            frames=5 if index in(4,5)else 90
            ep=episode(frames);distance=np.maximum(0,np.arange(frames)-round(stationary*(frames-1)))/30
            ep.data['joint_targets']=torch.from_numpy(np.tile((distance*.1)[:,None],(1,6)))
            eef=np.tile(np.eye(4),(frames,1,1));eef[:,0,3]=distance*.01
            ep.data['obs']['datagen_info']={'eef_pose':{'tool0':torch.from_numpy(eef)}}
            segment.write_episode(ep,episode_id=f'source-{index}')
        segment.commit()
    original=load_catalog(run.root);before=file_sha256(original.episodes[0].file)
    full=motion_quality(original)
    assert full['source-1']['flags']==full['source-2']['flags']==[]
    assert all('짧은 시간'in full[key]['flags']for key in('source-4','source-5'))
    revision=save_revision(workspace,original,'selected',exclude=['source-4','source-5'])['all']
    rows=editor_catalog(workspace,revision.root)['inspection']['episodes']
    assert len(rows)==8
    for row in rows:assert row['quality']==full[row['selection_id']]
    second=save_revision(workspace,revision,'selected',exclude=['source-10'])['all']
    assert motion_quality(second)['source-1']==full['source-1']
    assert file_sha256(original.episodes[0].file)==before

def test_triage_trim_uses_original_indices_and_keeps_evaluation_ineligible():
    from robot_learning_workbench.data.validation import classify_episode

    commands = np.repeat(np.r_[np.zeros(20), np.linspace(0, 1, 55), np.ones(20)][:, None], 6, axis=1)
    signals = dict(target=commands, measured=commands, timestamps=np.arange(len(commands)) / 30,
                   start=71, fps=30, evaluation=True)
    report = classify_episode(signals, profile='sim')
    assert report['grade'] == 'SALVAGE'
    start, end = report['trim']
    assert 71 + 19 <= start <= 71 + 22
    assert 71 + 72 <= end <= 71 + 76
    selection = slice(start - 71, end - 71)
    report = classify_episode({**signals, **{key: signals[key][selection]
                              for key in ('target', 'measured', 'timestamps')}}, profile='sim')
    assert report['grade'] == 'PASS'
    assert report['training_eligible'] is False


def test_trim_recomputes_metrics_against_the_original_quality_reference(tmp_path):
    from robot_learning_workbench.data.curation import save_curation
    from robot_learning_workbench.data.quality import motion_quality
    with NativeRun(tmp_path/'source',execution('source'))as run:
        segment=run.segment('batch')
        for i in range(5):segment.write_episode(episode(90),episode_id=f'e{i}')
        segment.commit()
    revision=save_curation(tmp_path/'trim.json',run.root,order=['e0'],frame_ranges={'e0':(0,15)})
    quality=motion_quality(revision)['e0']
    assert quality['duration']==.5
    assert '짧은 시간'in quality['flags']
    detail=next(row for row in quality['flag_details']if row['metric']=='duration')
    assert detail['group_size']==5 and detail['median']==3.


# Curation revisions

def dataset(root,stage='source', *, count=3):
    with native.NativeRun(root,execution(stage))as owner:
        segment=owner.segment('one')
        for i in range(count):segment.write_episode(episode(6),episode_id='e'+str(i))
        segment.commit()
    return native.load_catalog(root)

def test_managed_versions_use_original_root_and_require_opened_revision(tmp_path):
    from robot_learning_workbench.data.revisions import save_revision,editor_state,list_revisions
    workspace=tmp_path/'space';source=dataset(workspace/'source/demo1')
    before={p:native.file_sha256(p)for p in source.root.rglob('*')if p.is_file()}
    first=save_revision(workspace,source.root,'기본선별',exclude=['e1'],frame_ranges={'e0':(1,4)})['all']
    assert first.root==workspace/'curation/source-demo1/기본선별_r001.json'
    state=editor_state(first.root)
    assert len(state['original'].episodes)==3 and len(state['selection'].episodes)==2
    assert state['original'].root==source.root
    assert state['name']=='기본선별' and state['number']==1
    with pytest.raises(native.DataError, match='이미 있는 이름입니다'):
        save_revision(workspace, source.root, state['name'], exclude=['e2'])
    second=save_revision(workspace,first.root,state['name'],exclude=['e2'],frame_ranges={'e0':(2,4)})['all']
    assert second.root.name=='기본선별_r002.json'
    document=json.loads(second.root.read_text())
    assert (second.root.parent/document['source']['path']).resolve()==source.root
    assert document['revision']['parent_id']==first.identity.dataset_id
    assert [r['number']for r in list_revisions(workspace,source.root)]==[2,1]
    first.root.unlink()  # The next revision never needs the previous JSON to read data.
    reopened=native.load_catalog(second.root)
    assert [ep.episode_id for ep in reopened.episodes]==['e0']
    assert reopened.episodes[0].start==2 and reopened.episodes[0].stop==4
    fresh = save_revision(workspace, source.root, '새선별', exclude=['e2'])['all']
    assert [ep.episode_id for ep in fresh.episodes] == ['e0', 'e1']
    assert fresh.episodes[0].start == 0
    assert before=={p:native.file_sha256(p)for p in source.root.rglob('*')if p.is_file()}

@pytest.mark.parametrize('stage',['source','annotation','datagen','lerobot'])
def test_revisions_are_grouped_by_original_dataset_kind(tmp_path,stage):
    from robot_learning_workbench.data.revisions import save_revision
    workspace=tmp_path/'space'
    source=dataset(workspace/(stage if stage!='lerobot'else'source')/'demo1',stage if stage!='lerobot'else'source')
    if stage=='lerobot':
        from robot_learning_workbench.data.lerobot import materialize
        source=native.load_catalog(materialize(source,workspace/'dataset/official'))
    revision=save_revision(workspace,source.root,'clean')['all']
    assert revision.root.parent==workspace/'curation'/f'{stage}-{source.root.name}'
    assert native.load_catalog(revision.root).kind=='curated'

def test_same_named_external_datasets_do_not_mix_revision_lists(tmp_path):
    from robot_learning_workbench.data.revisions import save_revision,list_revisions
    workspace=tmp_path/'space';one=dataset(tmp_path/'a/demo');two=dataset(tmp_path/'b/demo')
    first=save_revision(workspace,one.root,'clean')['all'];second=save_revision(workspace,two.root,'clean')['all']
    assert first.root.parent!=second.root.parent
    assert [r['path']for r in list_revisions(workspace,one.root)]==[str(first.root)]
    assert [r['path']for r in list_revisions(workspace,two.root)]==[str(second.root)]
    for bad in ('','..','../escape','a/b','a\\b'):
        with pytest.raises(ValueError):save_revision(workspace,one.root,bad)['all']

def test_concurrent_saves_never_overwrite_a_version(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from robot_learning_workbench.data.revisions import save_revision
    workspace=tmp_path/'space';source=dataset(workspace/'datagen/demo','datagen')
    def save(_):
        try:
            return save_revision(workspace,source.root,'clean')['all'].root
        except native.DataError as error:
            assert error.code == 'OUTPUT_EXISTS'
    with ThreadPoolExecutor(max_workers=3)as pool:
        first, = filter(None, pool.map(save,range(3)))
    assert first.name == 'clean_r001.json' and len(native.load_catalog(first).episodes) == 3
    assert list(first.parent.iterdir()) == [first]
    first.unlink()
    assert save(0) == first

def test_recreated_revision_rejects_stale_editor_and_broken_links(tmp_path):
    workspace = tmp_path/'space'
    source = dataset(workspace/'source/demo')
    with pytest.raises(native.DataError):
        revisions.save_revision(workspace, source, ' .hidden')
    original = revisions.save_revision(workspace, source, 'clean')['all']
    expected = revisions.revision_choices(workspace, original)['revision']['identity']
    original.root.unlink()
    original.root.symlink_to(tmp_path/'missing')
    with pytest.raises(native.DataError, match='이미 있는 이름입니다') as conflict:
        revisions.save_revision(workspace, source, 'clean')
    assert str(original.root) in str(conflict.value) and not (tmp_path/'missing').exists()
    original.root.unlink()
    current = revisions.save_revision(workspace, source, 'clean')['all']
    with pytest.raises(native.DataError, match='변경'):
        revisions.save_revision(workspace, current.root, 'clean', expected_selection=expected)
    assert list(current.root.parent.iterdir()) == [current.root]


def test_new_revision_cannot_reuse_a_split_or_empty_folder(tmp_path):
    workspace=tmp_path/'space';source=dataset(workspace/'source/demo')
    folder=workspace/'curation/source-demo/clean_r001'
    folder.mkdir(parents=True)
    with pytest.raises(native.DataError,match='이미 있는 이름입니다'):
        revisions.save_revision(workspace,source,'clean')
    folder.rmdir()
    first = revisions.save_revision(workspace,source,'clean')['all']
    with pytest.raises(native.DataError,match='이미 있는 이름입니다'):
        revisions.save_revision(workspace,source,'clean',splits={'train':['e0','e1'],'val':['e2']})
    assert list(first.root.parent.iterdir()) == [first.root]

def test_editor_opens_only_the_selected_dataset(tmp_path):
    from robot_learning_workbench.data.revisions import save_revision,editor_catalog
    workspace=tmp_path/'space';source=dataset(workspace/'source/demo')
    revision=save_revision(workspace,source.root,'clean',exclude=['e1'],frame_ranges={'e0':(1,4)})['all']
    result=editor_catalog(workspace,revision.root)
    assert result['original_path']==str(source.root) and result['path']==str(revision.root)
    rows=result['inspection']['episodes']
    assert [row['episode_id']for row in rows]==['e0','e2']
    assert rows[0]['selection_range']==rows[0]['edit_range']==[1,4]
    assert all(row['included']for row in rows)
    assert result['original']['episodes']==3 and result['original']['frames']==18
    assert len(result['revisions'])==1 and result['revision']['name']=='clean'

def test_ten_to_eight_to_seven_is_a_subset_dataset_without_payload_changes(tmp_path):
    from robot_learning_workbench.data.revisions import save_revision,editor_catalog
    workspace=tmp_path/'space';root=workspace/'source/demo'
    with native.NativeRun(root,execution('source'))as owner:
        segment=owner.segment('one')
        for i in range(1,11):segment.write_episode(episode(6),episode_id=f'source-{i}')
        segment.commit()
    before={p:native.file_sha256(p)for p in root.rglob('*')if p.is_file()}
    first=save_revision(workspace,root,'selected',exclude=['source-4','source-5'])['all']
    assert len(editor_catalog(workspace,first.root)['inspection']['episodes'])==8
    second=save_revision(workspace,first.root,'selected',exclude=['source-8'])['all']
    ids=[ep.episode_id for ep in native.load_catalog(second.root).episodes]
    assert ids==['source-1','source-2','source-3','source-6','source-7','source-9','source-10']
    assert len(editor_catalog(workspace,second.root)['inspection']['episodes'])==7
    doc=json.loads(second.root.read_text())
    assert(second.root.parent/doc['source']['path']).resolve()==root
    assert doc['revision']['parent_id']==first.identity.dataset_id
    assert 'excluded'not in doc['revision']
    assert len(editor_catalog(workspace,root)['inspection']['episodes'])==10
    with pytest.raises(native.DataError):save_revision(workspace,first.root,'invalid',order=['source-4'])['all']
    first.root.unlink()
    assert len(native.load_catalog(second.root).episodes)==7
    assert before=={p:native.file_sha256(p)for p in root.rglob('*')if p.is_file()}

def test_child_revision_preserves_parent_trim_and_splits_and_cannot_expand_them(tmp_path):
    from robot_learning_workbench.data.revisions import save_revision
    workspace=tmp_path/'space';source=dataset(workspace/'source/demo')
    first=save_revision(workspace,source.root,'clean',exclude=['e1'],frame_ranges={'e0':(1,4)},splits={'train':['e0','e2']})['train']
    second=save_revision(workspace,first.root,'clean',exclude=['e2'])['train']
    assert [(e.episode_id,e.start,e.stop)for e in second.episodes]==[('e0',1,4)]
    assert second.splits=={'train':['e0']}
    with pytest.raises(native.DataError):save_revision(workspace,first.root,'invalid',frame_ranges={'e0':(0,6)})['all']

def test_broken_revision_is_visible_and_changed_original_is_not_silently_rebound(tmp_path):
    from dataclasses import asdict
    from robot_learning_workbench.data.revisions import save_revision,list_revisions,editor_state
    workspace=tmp_path/'space';source=dataset(workspace/'source/demo')
    revision=save_revision(workspace,source.root,'clean')['all'];broken=revision.root.with_name('broken.json');broken.write_text('[]')
    entries=list_revisions(workspace,source.root)
    assert len(entries)==2 and next(r for r in entries if r['path']==str(broken))['readable']is False
    doc=json.loads((source.root/'run.json').read_text());doc['test_changed_original']=True;(source.root/'run.json').write_text(json.dumps(doc))
    entries=list_revisions(workspace,source.root)
    assert next(r for r in entries if r['path']==str(revision.root))['readable']is False
    with pytest.raises(native.DataError):editor_state(revision.root)
    with pytest.raises(native.DataError):save_revision(workspace,source.root,'clean',expected_original=asdict(source.identity))['all']
    assert not revision.root.with_name('clean_r002.json').exists()


# Curation scene

def test_robot_visual_moves_with_recorded_joint_and_preserves_model_bytes(tmp_path):
    from real2sim_builder.calibration.geometry import write_stl
    from robot_learning_workbench.data.review_scene import RobotVisual,box_triangles
    triangles=box_triangles(np.array([.02,.01,.01]));vertices=triangles.reshape(-1,3)
    write_stl(tmp_path/'link.stl',vertices,np.arange(len(vertices)).reshape(-1,3))
    urdf=tmp_path/'robot.urdf';urdf.write_text('''<robot name="review"><link name="base"/><link name="arm"><visual><origin xyz=".02 0 0"/><geometry><mesh filename="link.stl"/></geometry></visual></link><joint name="turn" type="revolute"><parent link="base"/><child link="arm"/><axis xyz="0 0 1"/></joint></robot>''')
    before=file_sha256(urdf);model=RobotVisual(urdf)
    zero=np.array(model.poses({'turn':0.})['arm']);turned=np.array(model.poses({'turn':np.pi/2})['arm'])
    point=np.array(model.parts[0]['triangles'])[0,0]
    p0=zero[:3,:3]@point+zero[:3,3];p1=turned[:3,:3]@point+turned[:3,3]
    assert not np.allclose(p0,p1)
    np.testing.assert_allclose(np.linalg.norm(p0),np.linalg.norm(p1),rtol=0,atol=1e-12)
    assert file_sha256(urdf)==before

def test_review_scene_uses_all_parts_of_exported_compound_visual(tmp_path):
    from dataclasses import asdict
    from types import SimpleNamespace

    from real2sim_builder.export import export_revision
    from real2sim_builder.files import write
    from robot_learning_workbench.data.review_scene import ReviewScene
    from robot_learning_workbench.robot.calibration import execution_urdf, JOINTS
    from scene_contract.package import load_scene
    from test_mujoco_model import native_reconstruction_execution_native_project as native_project

    workspace, project, _ = native_project(tmp_path)
    scene = project.scene
    block = next(row for row in scene['objects'] if row['id'] == 'block')
    block['visual'] = {'type': 'compound', 'parts': [
        {'type': 'box', 'pose': np.eye(4).tolist(), 'dimensions': [.02, .02, .02]},
        {'type': 'box', 'pose': [[1, 0, 0, .05], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
         'dimensions': [.04, .02, .02]},
    ]}
    project.save_scene(scene)
    write(project.root / 'working/validation/report.json',
          {'passed': False, 'input_signature': project.signature()})
    destination = project.root / 'exports' / 'compound'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    package = load_scene(destination / 'scene.json')
    catalog = SimpleNamespace(execution={
        'scene_identity': asdict(package.identity), 'urdf_sha256': file_sha256(execution_urdf(package)),
        'recording': {'pose_frame': 'robot_base', 'units': 'm_rad_s', 'joint_order': list(JOINTS)},
    })
    review = ReviewScene(catalog, workspace)
    triangles = np.asarray(review.objects['block']['triangles'])
    assert triangles.shape == (24, 3, 3)
    np.testing.assert_allclose(triangles[:, :, 0].min(axis=1)[[0, 12]], [-.01, .03])


# Native curation

@pytest.fixture
def hundred(tmp_path):
    with n.NativeRun(tmp_path/'source',execution('source')) as run:
        for batch in range(10):
            seg=run.segment('batch'+str(batch))
            for i in range(batch*10,(batch+1)*10):seg.write_episode(episode(5),episode_id=f'e{i}')
            seg.commit()
    return n.load_catalog(run.root)

def test_v1_80_exit_reload_v2_70_and_unchanged_source(hundred,tmp_path):
    source=hundred;before={p:n.file_sha256(p) for p in source.root.rglob('*') if p.is_file()}
    v1=c.save_curation(tmp_path/'v1.json',source,exclude=[f'e{i}' for i in range(20)])
    assert v1.kind=='curated' and len(v1.episodes)==80 and len(n.load_catalog(source.root).episodes)==100
    code='from robot_learning_workbench.data.native import load_catalog;import sys,json;d=load_catalog(sys.argv[1]);print(json.dumps([e.episode_id for e in d.episodes]))'
    result=subprocess.run([sys.executable,'-B','-c',code,str(tmp_path/'v1.json')],capture_output=True,text=True,check=True)
    assert json.loads(result.stdout)==[f'e{i}' for i in range(20,100)]
    loaded=n.load_catalog(tmp_path/'v1.json');v2=c.save_curation(tmp_path/'v2.json',loaded,exclude=[f'e{i}' for i in range(20,30)])
    assert [e.episode_id for e in v2.episodes]==[f'e{i}' for i in range(30,100)]
    assert before=={p:n.file_sha256(p) for p in source.root.rglob('*') if p.is_file()}
    from robot_learning_workbench.data.lerobot import materialize
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    for view,count in [(v1,80),(v2,70)]:
        out=materialize(view,tmp_path/('training-'+str(count)))
        ds=LeRobotDataset('workbench/native',root=out,video_backend='pyav')
        assert ds.num_episodes==count and len(ds)==count*5
        assert set(ds.hf_dataset.unique('source.episode_id'))=={e.episode_id for e in view.episodes}
    assert not list(tmp_path.glob('v*/*.hdf5')) and (tmp_path/'v2.json').stat().st_size<30000

def test_order_ranges_splits_and_invalid_expansion(hundred,tmp_path):
    selected=[hundred.episodes[4].episode_id,hundred.episodes[2].episode_id]
    v=c.save_curation(tmp_path/'v1.json',hundred,order=selected,frame_ranges={selected[0]:(1,4)},splits={'train':[selected[0]],'val':[selected[1]]})
    assert [(e.episode_id,e.start,e.stop) for e in v.episodes]==[(selected[0],1,4),(selected[1],0,5)]
    assert [e.episode_id for e in c.select_split(v,'train')]==[selected[0]]
    with pytest.raises(n.DataError):c.save_curation(tmp_path/'bad.json',v,order=['e99'])
    with pytest.raises(n.DataError):c.save_curation(tmp_path/'bad2.json',v,frame_ranges={selected[0]:(0,5)})
    with pytest.raises(n.DataError):c.save_curation(tmp_path/'bad3.json',v,splits={'train':selected,'val':[selected[0]]})

def test_missing_moved_source_is_explicit_and_relocation_checks_identity(hundred,tmp_path):
    view=c.save_curation(tmp_path/'view.json',hundred,order=['e1'])
    moved=tmp_path/'moved';hundred.root.rename(moved)
    with pytest.raises(n.DataError):n.load_catalog(view.root)
    resolved=c.load_curation(view.root,relocations={str(hundred.root):str(moved)})
    assert [e.episode_id for e in resolved.episodes]==['e1']
    (moved/'run.json').write_text('{}')
    with pytest.raises(n.DataError):c.load_curation(view.root,relocations={str(hundred.root):str(moved)})


# Quality target identity

@pytest.mark.parametrize('order',[['distractor','target'],['target','distractor']])
def test_lift_and_movement_follow_explicit_target_independent_of_active_order(tmp_path,order):
    import torch
    config=execution('source');config.update(active_objects=order,task_objects=['target']);config['recording'].update(units='m_rad_s',pose_frame='robot_base',fps=30)
    with n.NativeRun(tmp_path/'data',config)as owner:
        ep=episode(4);fixed=np.tile(np.eye(4),(4,1,1));moving=fixed.copy();moving[:,2,3]=[0,.1,.2,.2]
        ep.data['obs']['datagen_info']={'object_pose':{'distractor':torch.from_numpy(fixed),'target':torch.from_numpy(moving)}}
        segment=owner.segment('one');segment.write_episode(ep,episode_id='one');segment.commit()
    before={p:n.file_sha256(p)for p in owner.root.rglob('*')if p.is_file()}
    quality=motion_quality(n.load_catalog(owner.root))['one']
    assert quality['lift_height_m']==pytest.approx(.2)and quality['target_movement_m']==pytest.approx(.2)
    assert quality['target_object_id']=='target'and quality['target_metric_status']=='AVAILABLE'
    assert set(quality['initial_objects'])=={'target'}
    assert before=={p:n.file_sha256(p)for p in owner.root.rglob('*')if p.is_file()}

@pytest.mark.parametrize('targets,status',[([], 'NO_TASK_OBJECT'),(['one','two'],'MULTIPLE_TASK_OBJECTS'),(['missing'],'NOT_RECORDED')])
def test_unavailable_task_target_is_explicit_without_inventing_scalar_motion(tmp_path,targets,status):
    import torch
    config=execution('source');config.update(active_objects=['one','two'],task_objects=targets);config['recording'].update(units='m_rad_s',pose_frame='robot_base',fps=30)
    with n.NativeRun(tmp_path/'data',config)as owner:
        ep=episode();poses=np.tile(np.eye(4),(3,1,1));ep.data['obs']['datagen_info']={'object_pose':{'one':torch.from_numpy(poses),'two':torch.from_numpy(poses)}}
        segment=owner.segment('one');segment.write_episode(ep,episode_id='one');segment.commit()
    quality=motion_quality(n.load_catalog(owner.root))['one']
    assert quality['target_movement_m']is None and quality['lift_height_m']is None
    assert quality['target_metric_status']==status

def test_legacy_single_object_keeps_its_previous_motion_hint(tmp_path):
    import torch
    config=execution('source');config['recording'].update(units='m_rad_s',pose_frame='robot_base',fps=30)
    with n.NativeRun(tmp_path/'data',config)as owner:
        ep=episode();poses=np.tile(np.eye(4),(3,1,1));poses[:,2,3]=[0,.05,.1]
        ep.data['obs']['datagen_info']={'object_pose':{'cube_red':torch.from_numpy(poses)}}
        segment=owner.segment('one');segment.write_episode(ep,episode_id='one');segment.commit()
    assert motion_quality(n.load_catalog(owner.root))['one']['lift_height_m']==pytest.approx(.1)

def test_quality_closes_pose_chunks_after_final_matched_time_row(tmp_path, monkeypatch):
    import torch
    from robot_learning_workbench.data import quality

    config = execution('source')
    config['recording'].update(units='m_rad_s', pose_frame='robot_base', fps=30)
    with n.NativeRun(tmp_path / 'data', config) as run:
        sample = episode()
        poses = np.tile(np.eye(4), (3, 1, 1))
        sample.data['obs']['datagen_info'] = {
            'eef_pose': {'tool0': torch.from_numpy(poses)},
            'object_pose': {'cube_red': torch.from_numpy(poses)},
        }
        segment = run.segment('one')
        segment.write_episode(sample, episode_id='one')
        segment.commit()
    streams = {}
    original = quality._chunks
    def remember(episodes, name, size, official, **kwargs):
        streams[name] = original(episodes, name, size, official, **kwargs)
        return streams[name]
    monkeypatch.setattr(quality, '_chunks', remember)
    assert quality.motion_quality(n.load_catalog(run.root))['one']['target_metric_status'] == 'AVAILABLE'
    assert len(streams) == 4 and all(stream.gi_frame is None for stream in streams.values())


# Reset spawn batch

def test_saved_spawn_coverage_uses_observed_initial_pose_and_scene_frame(tmp_path):
    h5py = pytest.importorskip('h5py')
    from dataclasses import asdict
    from robot_learning_workbench.data.placement_coverage import start_position_coverage

    identity = SceneIdentity('fixture', 'spawn', '0'*64)
    package = SimpleNamespace(identity=identity, scene={'objects': {'red': {}}, 'frames': {
        'world': {'parent': None, 'T_parent_from_frame': np.eye(4).tolist(), 'state': 'reference'},
        'robot_base': {'parent': 'world', 'T_parent_from_frame': np.eye(4).tolist(), 'state': 'reference'},
        'paper': {'parent': 'world', 'T_parent_from_frame': [[1, 0, 0, .1], [0, 1, 0, .1],
                                                           [0, 0, 1, 0], [0, 0, 0, 1]], 'state': 'reference'},
    }})
    episodes = []
    path = tmp_path / 'positions.hdf5'
    with h5py.File(path, 'w') as file:
        for key, xy in [('a', (.1, .1)), ('b', (.15, .13)), ('c', (.5, .1)), ('missing', None)]:
            file.create_group(f'data/{key}')
            if xy is not None:
                poses = np.repeat(np.eye(4)[None], 2, axis=0)
                poses[0, :2, 3] = xy
                poses[1, :2, 3] = [1., 1.]
                file[f'data/{key}/obs/datagen_info/object_pose/red'] = poses
            episodes.append(SimpleNamespace(key=key, episode_id=key, file=path, format='isaac_hdf5', start=1))
    catalog = SimpleNamespace(episodes=episodes, execution={'scene_identity': asdict(identity), 'active_objects': ['red'], 'task_objects': [],
                              'recording': {'pose_frame': 'robot_base', 'units': 'm_rad_s'}})
    result = start_position_coverage(catalog, package, 'red', 'paper', [[-.1, -.1], [.1, .1]], bins=2)
    assert result['samples'] == 3
    assert result['missing_episodes'] == ['missing']
    assert result['outside_bounds'] == 1
    assert result['grid_y_low_to_high'] == [[0, 0], [0, 2]]
    assert result['identical_xy'] is False
    catalog.episodes = [episodes[0], episodes[0]]
    catalog.execution.update(seed=54, rng_policy='attempt_seed_mimic_entropy_placement_v1')
    repeated = start_position_coverage(catalog, package, 'red', 'paper', [[-.1, -.1], [.1, .1]], bins=2)
    assert repeated['identical_xy'] is True and repeated['seed'] == 54
    assert repeated['rng_policy'] == catalog.execution['rng_policy']


# Split revision datasets

def test_split_saves_only_each_role_and_preserves_trim_original_and_input_contract(tmp_path):
    workspace=tmp_path/'space';source=split_revision_datasets_dataset(workspace/'source/demo')
    before={p:native.file_sha256(p)for p in source.root.rglob('*')if p.is_file()}
    saved=revisions.save_revision(workspace,source,'selected',exclude=['e1'],frame_ranges={'e0':(1,4)},splits={'train':['e0'],'val':['e2']})
    assert set(saved)=={'train','val'}
    for role,id_,interval in [('train','e0',(1,4)),('val','e2',(0,6))]:
        catalog=native.load_catalog(saved[role].root)
        assert saved[role].root==workspace/f'curation/source-demo/selected_r001/{role}.json'
        assert [(ep.episode_id,ep.start,ep.stop)for ep in catalog.episodes]==[(id_,*interval)]
        assert catalog.splits=={role:[id_]}
        assert revisions.editor_catalog(workspace,catalog)['inspection']['episodes'][0]['episode_id']==id_
        assert revisions.editor_state(catalog)['original'].root==source.root
    assert len(revisions.list_revisions(workspace,source))==2
    assert before=={p:native.file_sha256(p)for p in source.root.rglob('*')if p.is_file()}

def test_mixed_assigned_and_blank_split_is_not_silently_dropped(tmp_path):
    workspace=tmp_path/'space';source=split_revision_datasets_dataset(workspace/'source/demo')
    with pytest.raises(native.DataError,match='Split'):
        revisions.save_revision(workspace,source,'selected',splits={'train':['e0'],'val':['e1']})
    assert not revisions.list_revisions(workspace,source)

def test_failed_second_split_never_publishes_the_first(tmp_path,monkeypatch):
    workspace=tmp_path/'space';source=split_revision_datasets_dataset(workspace/'source/demo');write=curation._publish_curation
    def fail(path,*args,**kwargs):
        if Path(path).name=='val.json':raise OSError('controlled full disk')
        return write(path,*args,**kwargs)
    monkeypatch.setattr(curation,'_publish_curation',fail)
    with pytest.raises(OSError,match='controlled full disk'):
        revisions.save_revision(workspace,source,'selected',splits={'train':['e0','e1'],'val':['e2']})
    assert not revisions.list_revisions(workspace,source)
    folder=workspace/'curation/source-demo'
    assert not list(folder.glob('.pending-*')) and not(folder/'selected_r001').exists()

def test_split_child_does_not_depend_on_previous_revision_and_keeps_one_role(tmp_path):
    workspace=tmp_path/'space';source=split_revision_datasets_dataset(workspace/'source/demo')
    saved=revisions.save_revision(workspace,source,'selected',splits={'train':['e0','e1'],'val':['e2']})
    child=revisions.save_revision(workspace,saved['train'],'selected',exclude=['e1'])
    assert set(child)=={'train'} and child['train'].root.parent.name=='selected_r002'
    parent_id=saved['train'].identity.dataset_id
    for catalog in saved.values():catalog.root.unlink()
    reloaded=native.load_catalog(child['train'].root)
    assert [ep.episode_id for ep in reloaded.episodes]==['e0']
    assert json.loads(child['train'].root.read_text())['revision']['parent_id']==parent_id
    with pytest.raises(native.DataError):revisions.save_revision(workspace,reloaded,'bad',order=['e2'])

def test_concurrent_split_saves_publish_distinct_complete_versions(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    workspace=tmp_path/'space';source=split_revision_datasets_dataset(workspace/'source/demo')
    parent=revisions.save_revision(workspace,source,'selected')['all']
    def save(_):return revisions.save_revision(workspace,parent,'selected',splits={'train':['e0','e1'],'val':['e2']})
    with ThreadPoolExecutor(max_workers=3)as pool:groups=list(pool.map(save,range(3)))
    assert {saved['train'].root.parent.name for saved in groups}=={'selected_r002','selected_r003','selected_r004'}
    assert all(len(saved['train'].episodes)==2 and len(saved['val'].episodes)==1 for saved in groups)

def test_legacy_combined_revision_remains_readable_and_resaves_as_two_files(tmp_path):
    workspace=tmp_path/'space';source=split_revision_datasets_dataset(workspace/'source/demo')
    old_path=workspace/'curation/source-demo/selected_r001.json'
    old=curation.save_curation(old_path,source,splits={'train':['e0','e1'],'val':['e2']},revision={'name':'selected','number':1})
    before=native.file_sha256(old_path)
    saved=revisions.save_revision(workspace,old,'selected')
    assert all(catalog.root.parent.name=='selected_r002'for catalog in saved.values())
    assert [len(saved[role].episodes)for role in('train','val')]==[2,1]
    assert native.file_sha256(old_path)==before and len(native.load_catalog(old_path).episodes)==3

@pytest.mark.parametrize('selected_view', [False, True])
def test_split_provenance_keeps_a_real_input_identity_and_labels_group_ratio(tmp_path, selected_view):
    workspace = tmp_path / 'space'
    original = split_revision_datasets_dataset(workspace / 'source/demo')
    source = curation.save_curation(tmp_path / 'chosen.json', original, exclude=['e1']) if selected_view else original
    allocation = curation.split_dataset(source, seed=4)
    saved = revisions.save_revision(workspace, source, 'generated', splits=allocation['splits'],
                                    split_provenance=allocation)
    if selected_view:
        source.root.unlink()

    for role, catalog in saved.items():
        result = native.load_catalog(catalog.root)
        provenance = result.metadata['split_provenance']
        assert provenance['selection_identity'] == asdict(original.identity)
        assert provenance.get('allocation_input_identity', asdict(original.identity)) == asdict(source.identity)
        assert provenance['splits'] == {role: allocation['splits'][role]}
        assert provenance['group_actual_train_fraction'] == allocation['actual_train_fraction']
        assert 'actual_train_fraction' not in provenance

def test_split_folder_has_normal_workspace_directory_permissions(tmp_path):
    workspace = tmp_path / 'space'
    source = split_revision_datasets_dataset(workspace / 'source/demo')
    ordinary = tmp_path / 'ordinary'
    ordinary.mkdir()
    saved = revisions.save_revision(workspace, source, 'selected', splits={'train': ['e0', 'e1'], 'val': ['e2']})
    assert saved['train'].root.parent.stat().st_mode == ordinary.stat().st_mode


# Ui restoration

def test_episode_plot_is_bounded_and_uses_recorded_targets_and_selection(tmp_path):
    import numpy as np
    from test_native_dataset import execution
    from test_native_dataset import episode
    from robot_learning_workbench.data.native import NativeRun
    from robot_learning_workbench.data.curation import save_curation
    from robot_learning_workbench.ui.operations import execute
    with NativeRun(tmp_path/'original',execution())as owner:
        segment=owner.segment('one');segment.write_episode(episode(700),episode_id='ep');segment.commit()
    save_curation(tmp_path/'view.json',owner.root,frame_ranges={'ep':(20,650)})
    result=execute({'operation':'episode_plot','arguments':{'source':str(tmp_path/'view.json'),'selection_id':'ep'}})
    assert result['frames']==630 and result['original_range']==[20,650]
    assert 1<=len(result['indices'])<=512 and result['indices'][0]==0 and result['indices'][-1]==629
    np.testing.assert_array_equal(result['targets'],np.ones((len(result['indices']),6)))
    assert result['target_unit']=='rad' and result['eef'] is None and result['events']=={}

# Names used by fixtures imported from the original sections.
split_revision_datasets_dataset = dataset


def test_failure_grid_keeps_counts_reasons_and_unmeasured_rows():
    from robot_learning_workbench.data.placement_coverage import outcome_grid

    rows = [
        {'episode_id': 'a', 'xy_m': [0., 0.], 'outcome': 'success'},
        {'episode_id': 'b', 'xy_m': [1., 1.], 'outcome': 'drop_failure'},
        {'episode_id': 'c', 'xy_m': [1., 1.], 'outcome': None},
        {'episode_id': 'd', 'xy_m': None, 'outcome': 'place_failure'},
        {'episode_id': 'e', 'xy_m': [2., 2.], 'outcome': 'other'},
    ]
    grid = outcome_grid(rows, bounds_m=[[0., 0.], [1., 1.]], bins=2)
    assert grid['cells'][1][1]['failure_reasons'] == {'drop_failure': 1}
    assert grid['cells'][1][0]['failure_rate'] is None
    assert grid['successes'] == grid['failures'] == grid['outside_bounds'] == 1
    assert grid['missing_position'] == grid['unscored'] == 1


def test_manual_label_updates_review_without_rewriting_native_result(tmp_path):
    from robot_learning_workbench.data.real_evaluation import save_manual_label

    with NativeRun(tmp_path / 'real', {**execution('real_evaluation'), 'mode': 'execute'}) as run:
        section = run.segment('real')
        claim = run.claim_attempt(section)
        section.write_episode(episode(), episode_id='observed', metadata={'success': None})
        section.record_attempt(claim, status='unscored', episode_id='observed', diagnostics={'execution_mode': 'execute', 'command_sent': True, 'policy_actions': 1})
        section.commit()
    before = {p: p.read_bytes() for p in run.root.rglob('*') if p.is_file()}
    changed = save_manual_label(run.root, 'observed', outcome='drop_failure', note='Reviewed', expected_version=0)
    assert changed['version'] == 1
    result = curation.inspect_dataset(run.root)
    assert result['episodes'][0]['failure_reason'] == 'drop_failure'
    assert result['evaluation']['manual']['scored'] == 1
    assert result['evaluation']['manual']['failure_reasons'] == {'drop_failure': 1}
    assert result['evaluation']['unscored'] == 1
    with pytest.raises(ValueError, match='version'):
        save_manual_label(run.root, 'observed', outcome='success', note='', expected_version=0)
    save_manual_label(run.root, 'observed', outcome=None, expected_version=1)
    assert curation.inspect_dataset(run.root)['evaluation']['manual']['scored'] == 0
    assert all(p.read_bytes() == content for p, content in before.items())


def test_replaced_real_run_rejects_stale_label_and_grid_even_at_equal_version(tmp_path):
    from robot_learning_workbench.data.real_evaluation import save_manual_label
    from robot_learning_workbench.data.placement_coverage import save_target_drafts

    root = tmp_path / 'real'
    def build_run():
        with NativeRun(root, {**execution('real_evaluation'), 'mode': 'execute'}) as run:
            section = run.segment('real')
            claim = run.claim_attempt(section)
            section.write_episode(episode(), episode_id='observed', metadata={'success': None})
            section.record_attempt(claim, status='unscored', episode_id='observed', diagnostics={'execution_mode': 'execute', 'command_sent': True, 'policy_actions': 1})
            section.commit()
        return save_manual_label(root, 'observed', outcome='drop_failure', expected_version=0)

    old = build_run()
    root.rename(tmp_path / 'old')
    current = build_run()
    assert current['dataset_identity'] != old['dataset_identity']
    before = {p: file_sha256(p) for p in tmp_path.rglob('*') if p.is_file()}
    for verdict in ('success', None):
        with pytest.raises(ValueError, match='identity'):
            save_manual_label(root, 'observed', outcome=verdict, expected_version=1,
                              expected_identity=old['dataset_identity'])
    for identity, version in [(old['dataset_identity'], 1), (current['dataset_identity'], 0)]:
        with pytest.raises(ValueError, match='identity|version'):
            save_target_drafts(root, None, None, object_id='red', frame='world', bounds_m=None, bins=2,
                               regions=[dict(cell=[0, 0], radius_m=.01)], destination=tmp_path / 'new.yaml', task_modules=None,
                               expected_identity=identity, expected_label_version=version)
    assert before == {p: file_sha256(p) for p in tmp_path.rglob('*') if p.is_file()}


def test_child_selection_cannot_reassign_or_erase_held_out_episodes(source, tmp_path):
    parent = save_curation(tmp_path / 'split.json', source, splits={'train': ['e0'], 'val': ['e1']})
    for splits in ({}, {'train': ['e1']}):
        with pytest.raises(DataError, match='split'):
            save_curation(tmp_path / 'unsafe.json', parent, order=['e1'], splits=splits)
    selected = save_curation(tmp_path / 'subset.json', parent, order=['e0'])
    assert selected.splits['train'] == ['e0'] and not selected.splits['val']


def test_missing_final_ledger_is_isolated_in_curation(source, tmp_path):
    folder = tmp_path / 'evaluation'
    folder.mkdir()
    root = source.root.rename(folder / 'evaluation')
    (root / 'collection.sqlite3').rename(tmp_path / 'detached')
    row, = c.discover_datasets(tmp_path)
    assert not row['readable'] and row['availability'] == 'partial'
    assert 'collection.sqlite3' in row['error']
    with pytest.raises(DataError, match='collection.sqlite3'):
        c.inspect_dataset(root)
    assert not (root / 'collection.sqlite3').exists()


def test_real_scores_share_dispatch_evidence_and_preserve_manual_notes(tmp_path):
    import torch
    from robot_learning_workbench.data.placement_coverage import read_eval_starts
    from robot_learning_workbench.data.real_evaluation import COMMAND_KINDS, save_manual_label

    cfg = {**execution('real_evaluation'), 'mode': 'execute'}
    cfg['recording']['command_kinds'] = COMMAND_KINDS
    with NativeRun(tmp_path / 'real', cfg) as run:
        segment = run.segment('manual')
        for name, status, kinds in [('held', 'unscored', ['initial_hold']),
                                    ('normal', 'unscored', ['initial_hold', 'policy']),
                                    ('failed', 'failure', ['initial_hold', 'policy'])]:
            claim = run.claim_attempt(segment)
            sample = episode(len(kinds))
            sample.data['obs']['events'] = {
                'command_sent': torch.ones(len(kinds), dtype=torch.bool),
                'command_kind': torch.tensor([COMMAND_KINDS[key] for key in kinds], dtype=torch.uint8),
            }
            detail = {'success': None, 'command_sent': True, 'execution_mode': 'execute',
                      'policy_actions': kinds.count('policy')}
            if status == 'failure':
                detail.update(success=False, failure_reason='serial_timeout')
            segment.write_episode(sample, episode_id=name, metadata=detail)
            segment.record_attempt(claim, status=status, episode_id=name, diagnostics=detail)
        segment.commit()
    for version, name in enumerate(('held', 'normal', 'failed')):
        save_manual_label(run.root, name, outcome='success', note=name, expected_version=version)

    review = curation.inspect_dataset(run.root)
    rows = {row['episode_id']: row for row in review['episodes']}
    assert all(row['manual_label']['note'] == name for name, row in rows.items())
    assert rows['held']['recorded_success'] is None
    assert rows['failed']['failure_reason'] == 'serial_timeout'
    assert curation.filter_episodes(run.root, recorded_success=True) == ('normal',)
    assert review['evaluation']['manual']['scored'] == 1
    original = n.history(run.root)
    assert [row['diagnostics']['policy_actions'] for row in original] == [0, 1, 1]
    assert curation.evaluation_summary(cfg, original, labels={key: row['manual_label'] for key, row in rows.items()}) == review['evaluation']
    scene = SimpleNamespace(identity=SceneIdentity(**cfg['scene_identity']), scene={
        'objects': {'red': {}}, 'frames': {'world': {'parent': None, 'state': 'reference',
                                                    'T_parent_from_frame': np.eye(4).tolist()}}})
    starts = read_eval_starts(run.root, scene, object_id='red', frame='world')
    assert {row['episode_id']: row['outcome'] for row in starts['rows']} == {
        'held': None, 'failed': None, 'normal': 'success'}


@pytest.mark.parametrize('status, outcome, eligible', [
    ('EXECUTION_COMPLETED', 'policy_actions_sent', True),
    ('EXECUTION_COMPLETED', 'no_policy_action', False),
    ('UNKNOWN', 'policy_actions_sent', False),
])
def test_real_scoring_uses_recorded_completion_and_round_outcome(tmp_path, status, outcome, eligible):
    from robot_learning_workbench.data.real_evaluation import RealEvaluationRecording, manual_score_eligible

    recording = RealEvaluationRecording(SimpleNamespace(output_path=tmp_path/'eval', effective_settings={'execution': {}}))
    try:
        recording.add(dict(timestamp_ns=1, q_measured=[0.] * 6, command_sent=True, command_kind='policy',
                           policy_action_model_rad=[.1] * 6, policy_observation_model_rad=[0.] * 6), {})
        recording.save(dict(mode='execute', status=status, command_sent=True, execution_outcome=outcome))
    finally:
        recording.close()
    attempt, = n.history(tmp_path/'eval', require_final=True)
    assert attempt['diagnostics']['execution_outcome'] == outcome
    assert manual_score_eligible(n.load_catalog(tmp_path/'eval').execution, attempt) is eligible


def test_real_score_requires_positive_policy_action_count():
    sent = {'execution_mode': 'execute', 'command_sent': True, 'policy_actions': 2}
    evidence = {'sent': sent, 'invalid': dict(sent, policy_actions=True), 'held': dict(sent, policy_actions=0),
                'missing_mode': {'policy_actions': 1, 'command_sent': True},
                'missing_command': {'execution_mode': 'execute', 'policy_actions': 1},
                'observe': dict(sent, execution_mode='observe_only'), 'idle': dict(sent, command_sent=False),
                'dry': dict(sent, execution_outcome='no_policy_action')}
    attempts = [dict(episode_id=key, status='unscored', diagnostics=detail) for key, detail in evidence.items()]
    labels = {key: {'outcome': 'success'} for key in evidence}
    summary = curation.evaluation_summary({'stage': 'real_evaluation', 'mode': 'execute'}, attempts, labels=labels)
    assert summary['manual']['scored'] == summary['manual']['successes'] == 1
    dry = curation.evaluation_summary({'stage': 'real_evaluation', 'mode': 'observe_only'}, attempts, labels=labels)
    assert dry['manual']['scored'] == 0


def test_far_failure_cells_make_distinct_drafts_with_original_annotation():
    from robot_learning_workbench.data.placement_coverage import target_datagen_drafts

    template = {'stage': 'datagen', 'inputs': {'dataset': '/annotation', 'resume_dataset': '/old'},
                'execution': {'resume': True}, 'output': {'directory': '/old'},
                'objects': {'red': {'placement': {'function': 'placement.fixed_xy',
                  'params': {'xy_m': [0., 0.], 'frame': 'paper', 'support': 'desk', 'yaw_rad': .4}}}},
                'functions': {'acceptance': {'function': 'pick_place.v8_datagen'}}}
    drafts = target_datagen_drafts(template, [[{'xy_m': [0., 0.]}], [{'xy_m': [.2, .15]}]],
        placement={'object_id': 'red', 'frame': 'paper'}, radius_m=.01, output_root='/temp/runs')
    assert len({draft['output']['directory'] for draft in drafts}) == 2
    assert all(draft['inputs'] == {'dataset': '/annotation'} and not draft['execution']['resume'] for draft in drafts)
    assert drafts[0]['objects']['red']['placement']['params']['bounds_m'] == [[-.01, -.01], [.01, .01]]
    assert drafts[1]['objects']['red']['placement']['params']['bounds_m'][0][0] == pytest.approx(.19)
    assert template['objects']['red']['placement']['params']['xy_m'] == [0., 0.]


@pytest.mark.parametrize('previous', ['resume_dataset', 'append_dataset'])
@pytest.mark.parametrize('pin_annotation', [True, False])
def test_target_datagen_draft_retains_only_active_input_identities(tmp_path, previous, pin_annotation):
    import yaml
    from robot_learning_workbench.data.placement_coverage import target_datagen_drafts
    from robot_learning_workbench.recipe import read_recipe

    annotation = {'dataset_id': 'annotation', 'generation': 'gen-a', 'sha256': 'a' * 64}
    pins = {previous: {'dataset_id': 'old-run', 'sha256': 'b' * 64}}
    if pin_annotation:
        pins['dataset'] = annotation
    template = {
        'schema_version': 1, 'stage': 'datagen', 'engine': 'mujoco',
        'inputs': {'scene': 'scene.json', 'dataset': 'annotation'}, 'input_identities': pins,
        'execution': {'seed': 1, 'max_attempts': 5, 'num_episodes': 2, 'resume': previous == 'append_dataset'},
        'output': {'directory': 'previous-output'},
        'objects': {'red': {'placement': {'function': 'placement.fixed_xy',
                                         'params': {'frame': 'paper', 'xy_m': [0., 0.]}}}},
        'functions': {'acceptance': {'function': 'pick_place.v8_datagen'}},
    }
    if previous == 'resume_dataset':
        template['inputs']['resume_dataset'] = 'old-input'
    source = tmp_path / 'template.yaml'
    source.write_text(yaml.safe_dump(template))
    original = read_recipe(source, expected_stage='datagen')

    draft, = target_datagen_drafts(template, [[{'xy_m': [0., 0.]}]],
        placement={'object_id': 'red', 'frame': 'paper'}, radius_m=.01, output_root=tmp_path)
    assert template == yaml.safe_load(original.raw)
    assert 'resume_dataset' not in draft['inputs'] and not draft['execution']['resume']
    assert ('input_identities' in draft) == pin_annotation
    target = tmp_path / 'draft.yaml'
    target.write_text(yaml.safe_dump(draft))
    parsed = read_recipe(target, expected_stage='datagen')
    assert parsed.spec.input_identities == ({'dataset': annotation} if pin_annotation else {})


def test_manual_outcome_summary_keeps_observation_and_infrastructure_results_separate():
    attempts = [
        {'episode_id': 'a', 'status': 'unscored', 'diagnostics': {'execution_mode': 'execute', 'command_sent': True, 'policy_actions': 1}},
        {'episode_id': 'b', 'status': 'unscored', 'diagnostics': {'execution_mode': 'execute', 'command_sent': True, 'policy_actions': 1}},
        {'episode_id': 'dry', 'status': 'unscored', 'diagnostics': {'execution_mode': 'observe_only'}},
        {'episode_id': 'err', 'status': 'failure', 'diagnostics': {'failure_reason': 'serial_timeout'}},
    ]
    labels = {'a': {'outcome': 'success'}, 'dry': {'outcome': 'success'}, 'err': {'outcome': 'other'}}
    summary = curation.evaluation_summary({'stage': 'real_evaluation', 'mode': 'execute'}, attempts, labels=labels)
    assert summary['manual'] == {'scored': 1, 'successes': 1, 'unscored': 1,
                                  'failure_reasons': {}, 'success_rate': 1.}
    assert summary['unscored'] == 3
    assert summary['failure_reasons'] == {'serial_timeout': 1}


def target_batch(tmp_path, *, positions=(-.09, .09)):
    from test_recipe_preparation import inputs, source_doc, targeted_scene
    from robot_learning_workbench.data.placement_coverage import read_eval_starts

    scene = targeted_scene(tmp_path)
    inputs(tmp_path, scene, 'mujoco', None)
    doc = source_doc(tmp_path, stage='datagen', inputs=dict(scene='scene/scene.json', dataset='annotation'),
        functions={'acceptance': {'function': 'pick_place.v8_datagen', 'params': {'object': 'cube_red', 'target': 'cup'}}},
        objects={'cube_red': {'placement': {'function': 'placement.random_xy', 'params': {
            'frame': 'workspace', 'support': 'marker_top', 'rules': 'collision_contact',
            'bounds_m': [[-.1, -.1], [.1, .1]]}}}},
        execution=dict(seed=17, num_episodes=1, max_attempts=4))
    cfg = dict(execution('simulation_evaluation'), scene_identity=asdict(scene.identity),
               source_functions={'success': {'name': 'pick_place.success'}}, placements={}, max_steps=300,
               evaluation_contract='sim', policy_identity='1' * 64,
               policy_training_dataset={'dataset_id': 'training', 'metadata_sha256': '2' * 64})
    root = target_evaluation(tmp_path / 'evaluation', cfg, positions)
    starts = read_eval_starts(root, scene, object_id='cube_red', frame='workspace')
    return dict(source=root, scene=scene.root / 'scene.json', template=doc.path,
                object_id='cube_red', frame='workspace', bins=2, bounds_m=[[-.1, -.1], [.1, .1]],
                destination=tmp_path / 'target.yaml', output_root=tmp_path / 'datagen',
                task_modules=Path(__file__).parents[1] / 'task_modules.yaml',
                expected_identity=starts['dataset_identity'], expected_label_version=0,
                expected_starts_sha256=starts['starts_sha256'],
                regions=[dict(cell=[0, 0], radius_m=.02), dict(cell=[1, 1], radius_m=.03,
                                                           num_episodes=3, max_attempts=8)])


def target_evaluation(root, cfg, positions, *, successes=()):
    import torch

    with NativeRun(root, cfg) as run:
        segment = run.segment('grid')
        for index, x in enumerate(positions):
            claim = run.claim_attempt(segment)
            sample = episode(3)
            sample.success = index in successes
            sample.data['initial_state'] = {'rigid_object': {'cube_red': {
                'root_pose': torch.tensor([[x, x, .1, 1., 0., 0., 0.]], dtype=torch.float64)}}}
            key = f'episode-{index}'
            category = 'task_success' if sample.success else 'max_steps'
            segment.write_episode(sample, episode_id=key, metadata={'category': category})
            segment.record_attempt(claim, status='success' if sample.success else 'failure',
                                   episode_id=key, diagnostics={'task_instruction': 'pick red'})
        segment.commit()
    return root


def test_multiple_failure_cells_preview_save_and_recheck(tmp_path):
    import yaml
    from robot_learning_workbench.data.placement_coverage import save_target_drafts

    args = target_batch(tmp_path)
    plan = save_target_drafts(**args, preview=True)
    assert plan['ready'], plan
    first, second = plan['regions']
    assert first['bounds_m'][0] == [-.1, -.1] and second['bounds_m'][1] == [.1, .1]
    assert first['bounds_m'][1][0] < second['bounds_m'][0][0]
    assert first['output'] != second['output']
    assert (first['num_episodes'], second['num_episodes'], second['max_attempts']) == (1, 3, 8)
    assert not any(Path(row['path']).exists() for row in plan['regions'])
    args['template'].write_bytes(args['template'].read_bytes() + b'\n')
    with pytest.raises(ValueError, match='변경'):
        save_target_drafts(**args, expected_plan=plan)
    with pytest.raises(ValueError, match='시작 위치'):
        save_target_drafts(**dict(args, expected_starts_sha256='a' * 64), preview=True)
    plan = save_target_drafts(**args, preview=True)
    collision = Path(second['path'])
    collision.write_text('existing')
    blocked = save_target_drafts(**args, expected_plan=plan)
    assert not any(row['saved'] for row in blocked['regions'])
    assert str(collision) in blocked['regions'][1]['error']
    assert collision.read_text() == 'existing' and not Path(first['path']).exists()
    collision.unlink()
    result = save_target_drafts(**args, expected_plan=plan)
    for row in result['regions']:
        assert row['saved'] and not Path(row['output']).exists()
        draft = yaml.safe_load(Path(row['path']).read_text())
        assert draft['input_identities']['dataset']['dataset_id'] == load_catalog(tmp_path / 'annotation').identity.dataset_id
        assert draft['execution']['target_feedback'] == dict(plan['feedback'], cell=row['cell'])
        assert draft['execution']['target_feedback']['evaluations'] == [args['expected_identity']]
        assert draft['execution']['seed'] == row['seed'] == 17
        assert draft['objects']['cube_red']['placement']['params']['bounds_m'] == row['bounds_m']


def test_target_batch_preserves_partial_history_and_rejects_conflicting_sha(tmp_path):
    import yaml
    from robot_learning_workbench.data.placement_coverage import save_target_drafts

    args = target_batch(tmp_path)
    args['regions'] = args['regions'][:1]
    template = yaml.safe_load(args['template'].read_bytes())
    identity = args['expected_identity']
    previous = dict(evaluations=[identity], partial=True, label_version=3,
                    object_id='cube_red', frame='world', cell=[7, 2])
    template['execution']['target_feedback'] = previous
    args['template'].write_text(yaml.safe_dump(template))
    preview = save_target_drafts(**args, preview=True)
    result, = save_target_drafts(**args, expected_plan=preview)['regions']
    assert result['saved']
    history = yaml.safe_load(Path(result['path']).read_bytes())['execution']['target_feedback']
    assert history['partial'] is True and history['evaluations'] == [identity]
    assert [(r['label_version'], r['frame'], r['cell']) for r in history['regions']] == [
        (3, 'world', [7, 2]), (0, 'workspace', [0, 0])]
    args.update(template=result['path'], destination=tmp_path/'third.yaml')
    preview = save_target_drafts(**args, preview=True)
    third, = save_target_drafts(**args, expected_plan=preview)['regions']
    assert yaml.safe_load(Path(third['path']).read_bytes())['execution']['target_feedback'] == history

    args.update(template=tmp_path/'tampered.yaml', destination=tmp_path/'conflict.yaml')
    previous['evaluations'] = [dict(identity, metadata_sha256='0'*64)]
    args['template'].write_text(yaml.safe_dump(template))
    preview = save_target_drafts(**args, preview=True)
    assert not preview['ready'] and 'SHA' in preview['regions'][0]['error']
    assert not args['destination'].exists()


def test_target_batch_keeps_exact_partial_write_results(tmp_path, monkeypatch):
    from robot_learning_workbench.data import io_primitives
    from robot_learning_workbench.data.placement_coverage import save_target_drafts

    args = target_batch(tmp_path)
    plan = save_target_drafts(**args, preview=True)
    empty = [dict(cell=[0, 1], radius_m=.01)]
    assert not save_target_drafts(**dict(args, regions=empty), preview=True)['ready']
    with pytest.raises(ValueError, match='좌표계'):
        save_target_drafts(**dict(args, frame='world'), preview=True)

    original_write = io_primitives.write_atomic_bytes
    def write(path, raw, **kwargs):
        if str(path) == plan['regions'][1]['path']:
            raise OSError('disk full')
        return original_write(path, raw, **kwargs)
    monkeypatch.setattr(io_primitives, 'write_atomic_bytes', write)
    first, second = save_target_drafts(**args, expected_plan=plan)['regions']
    assert first['saved'] and file_sha256(Path(first['path'])) == first['recipe_sha256']
    assert not second['saved'] and not Path(second['path']).exists() and second['error'] == 'disk full'


def test_annotation_curation_flags_allow_explicit_selection_without_mutating_markers(tmp_path):
    import torch
    from robot_learning_workbench.data.curation import save_curation
    from robot_learning_workbench.data.quality import motion_quality
    from robot_learning_workbench.data.recording import validate_generation_episodes

    with NativeRun(tmp_path/'annotated', execution('annotation')) as run:
        segment = run.segment('batch')
        for name, mark in [('ok', 5), ('late', 27)]:
            demo = episode(30)
            info = demo.data.setdefault('obs', {}).setdefault('datagen_info', {})
            info['subtask_term_signals'] = {'grasp': (torch.arange(30) >= mark).to(torch.uint8)}
            segment.write_episode(demo, episode_id=name)
        segment.commit()
    catalog = native.load_catalog(run.root)
    before = catalog.identity
    flags = motion_quality(catalog)
    assert any('grasp=27' in issue for issue in flags['late']['flags'])
    assert not flags['ok']['flags']
    chosen = save_curation(tmp_path/'selection.json', run.root, order=['ok'])
    validate_generation_episodes(chosen)
    assert native.load_catalog(run.root).identity == before
    assert [e.episode_id for e in catalog.episodes] == ['ok', 'late']
