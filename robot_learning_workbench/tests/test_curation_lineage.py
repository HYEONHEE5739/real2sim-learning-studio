import pytest

from robot_learning_workbench.data.curation import load_curation, save_curation, split_dataset
from robot_learning_workbench.data.native import DataError, NativeRun, atomic_json, load_catalog, read_json
from test_native_dataset import episode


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
