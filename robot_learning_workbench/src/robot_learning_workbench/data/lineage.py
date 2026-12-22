"""Group selected episodes by documented source ancestry before assigning roles."""
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path

from .io_primitives import DataError, read_json
from .native import Catalog, NativeEpisode, load_catalog


def source_reference(catalog, episode):
    result = dict(dataset=asdict(catalog.identity), episode_id=episode.episode_id, key=episode.key,
                  frame_range=[episode.start, episode.stop if episode.stop is not None else episode.num_frames])
    metadata = episode.metadata.get('official_episode_metadata', {})
    if metadata.get('workbench/source_dataset_id') and metadata.get('workbench/source_original_episode_id'):
        result.update(original_dataset_id=metadata['workbench/source_dataset_id'],
                      original_episode_id=metadata['workbench/source_original_episode_id'])
    elif episode.format == 'isaac_hdf5':
        # A resumed run owns its directory but inherits the original episode.
        origin = episode.metadata['origin_dataset_id']
        if origin != catalog.identity.dataset_id:
            result.update(original_dataset_id=origin, original_episode_id=episode.episode_id)
    for key in ('source_session_id', 'session_id', 'source_lineage'):
        if episode.metadata.get(key):
            result[key] = episode.metadata[key]
    return result


def _declared_keys(row):
    if isinstance(row, (tuple, list)):
        children = [_declared_keys(item) for item in row]
        return set().union(*(keys for keys, _ in children)), bool(children) and all(known for _, known in children)
    if not isinstance(row, Mapping):
        return set(), False
    keys = set()
    dataset = row.get('dataset')
    dataset_id = dataset.get('dataset_id') if isinstance(dataset, Mapping) else row.get('dataset_id')
    episode_id = row.get('episode_id')
    if isinstance(dataset_id, str) and dataset_id and isinstance(episode_id, str) and episode_id:
        keys.add(('episode', dataset_id, episode_id))
    original = row.get('original_dataset_id'), row.get('original_episode_id')
    if all(isinstance(value, str) and value for value in original):
        keys.add(('episode', *original))
    for name in ('source_session_id', 'session_id'):
        if isinstance(row.get(name), str) and row[name]:
            keys.add(('session', row[name]))
    if 'source_lineage' in row:
        ancestors, known = _declared_keys(row['source_lineage'])
        return keys | ancestors, known or any(key[0] == 'session' for key in keys)
    return keys, bool(keys)


def episode_lineage(episode, stage, origin):
    metadata = episode.metadata
    source_stage = metadata.get('lineage_stage') or stage
    keys, known = _declared_keys(metadata.get('source_lineage'))
    session_keys, _ = _declared_keys({key: metadata.get(key) for key in ('source_session_id', 'session_id')})
    keys.update(session_keys)
    keys.add(('episode', origin['dataset_id'], origin['episode_id']))
    return keys, known or bool(session_keys) or source_stage not in ('annotation', 'datagen', 'learning_dataset')


def require_disjoint_lineage(rows):
    """Rows are (role, keys, provenance complete); nothing is written on failure."""
    rows = [(role, keys, known) for role, keys, known in rows if role]
    if len({role for role, _, _ in rows}) < 2:
        return
    owners = {}
    for role, keys, known in rows:
        if not known:
            raise DataError('CURATION_INVALID', 'source_lineage', 'Complete source lineage is required to verify a leakage-safe split')
        for key in keys:
            if key in owners and owners[key] != role:
                raise DataError('CURATION_INVALID', 'source_lineage', 'Shared source ancestry crosses train/val/test roles')
            owners[key] = role


def lineage_groups(keys_by_id):
    """Connected components across all origins, including multi-source episodes."""
    representative = {name: name for name in keys_by_id}
    owners = {}

    def root(name):
        while name != representative[name]:
            representative[name] = representative[representative[name]]
            name = representative[name]
        return name

    for name, keys in keys_by_id.items():
        for key in keys:
            previous = owners.setdefault(key, name)
            representative[root(previous)] = root(name)
    groups = {}
    for name in keys_by_id:
        groups.setdefault(root(name), []).append(name)
    return list(groups.values())


def closest_train_groups(groups, target, total):
    """Choose the closest attainable train size, using group order to resolve ties."""
    sizes = 1  # Bit zero represents the empty selection.
    last_group = {}
    for index, group in enumerate(groups):
        added = (sizes << len(group)) & ~sizes
        sizes |= added
        while added:
            bit = added & -added
            last_group[bit.bit_length()-1] = index
            added ^= bit
    remaining = min((size for size in last_group if size < total), key=lambda size: abs(size-target))
    selected = set()
    while remaining:
        group = groups[last_group[remaining]]
        selected.update(group)
        remaining -= len(group)
    return selected


def episode_origin(episode: NativeEpisode,cache: dict[Path,Catalog]) -> dict:
    """Small provenance identity survives Curation and hardlinked Native Resume."""
    if episode.format == 'lerobot':
        row = episode.metadata['official_episode_metadata']
        uid = row.get('workbench/source_episode_uid')
        dataset = row.get('workbench/source_dataset_id')
        if not dataset:
            if episode.source_root not in cache:
                cache[episode.source_root] = load_catalog(episode.source_root)
            dataset = cache[episode.source_root].identity.dataset_id
        return dict(dataset_id=dataset, episode_id=row.get('workbench/source_original_episode_id', episode.episode_id),
                    uid=uid or f'{dataset}/{episode.episode_id}', engine=row.get('workbench/source_engine'),
                    lineage_known=bool(uid and row.get('workbench/source_dataset_id') and row.get('workbench/source_original_episode_id')))
    if episode.source_root not in cache:
        cache[episode.source_root] = read_json(episode.source_root/'run.json')
    base = cache[episode.source_root]
    dataset = episode.metadata['origin_dataset_id']
    return dict(dataset_id=dataset, episode_id=episode.episode_id, uid=f'{dataset}/{episode.episode_id}',
                engine=base['execution'].get('engine'), lineage_known=True)


def episode_keys(catalog):
    """Compact validation evidence independent of original dataset locations."""
    keys, cache = set(), {}
    complete = bool(catalog.episodes)
    for ep in catalog.episodes:
        origin = episode_origin(ep, cache)
        ancestry, known = episode_lineage(ep, catalog.execution.get('stage'), origin)
        keys.update(ancestry)
        complete &= bool(known and origin['lineage_known'] and origin['engine'])
    return keys, complete
