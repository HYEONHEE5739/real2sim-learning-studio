"""Explicit Native materialization using installed LeRobot 0.4.1 APIs.

No Dataset subclass, monkeypatch, intermediate payload format or Trainer hook.
The pinned _save_episode_data boundary is used because save_episode re-encodes
existing MP4. Metadata.save_episode and feature statistics remain official.
"""
from dataclasses import asdict, replace
from collections.abc import Sequence,Callable,Iterable
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from ..recipe import PreparedRun
    from ..run import StageResult
from pathlib import Path
import uuid,json
from importlib.metadata import version
import os
import av
import numpy as np
from ..recipe import output_conflict
from ..results import _move
from .native import (Catalog,DatasetIdentity,NativeEpisode,DataError,load_catalog,read_array,episode_group,recorded_joint_correction,
                     atomic_json,read_json,share_file,_sync,task_object_ids,evaluation_sources)
from .control_contract import control_contract, contract_differences
from .curation import EVALUATION_STAGES, select_split
from .lineage import (
    episode_lineage, episode_origin,
    require_disjoint_lineage, source_reference,
)
from .publication import publication_pending as _publication_pending

_origin = episode_origin
from .video import frame_seconds, parse_fps, timestamp_tolerance


def _pinned():
    if version('lerobot')!='0.4.1':raise DataError('VERSION_UNSUPPORTED','lerobot','pinned explicit converter requires 0.4.1')


def local_lerobot_metadata(root):
    """Use the pinned official loader without its constructor's Hub fallback."""
    from lerobot.datasets.lerobot_dataset import LeRobotDatasetMetadata

    meta = LeRobotDatasetMetadata.__new__(LeRobotDatasetMetadata)
    meta.root, meta.repo_id = Path(root), 'workbench/native'
    meta.writer = None
    try:
        meta.load_metadata()
    except FileNotFoundError as error:
        raise DataError('DATA_PARTIAL', 'dataset', f'부분 삭제 · {meta.root} · {error.filename or error}') from error
    return meta


def lerobot_catalog(root,*,expected=None):
    root=Path(root).resolve()
    if not (root/'meta/info.json').is_file():
        raise DataError('DATA_MISSING', 'dataset', f'공식 메타데이터 누락 · {root / "meta/info.json"}')
    _pinned()
    if _publication_pending(root):raise DataError('DATA_INCOMPLETE',str(root),'Dataset publication is incomplete; staging is diagnostic evidence only')
    if not list((root/'meta/episodes').glob('*/*.parquet')) or not (root/'meta/tasks.parquet').is_file():raise DataError('DATA_PARTIAL', 'dataset', f'부분 삭제 · {root} · meta/episodes 또는 meta/tasks.parquet 누락')
    meta=local_lerobot_metadata(root)
    if len(meta.episodes) != meta.total_episodes:
        raise DataError('DATA_PARTIAL', 'dataset', f'부분 삭제 · 메타데이터 에피소드 수 불일치 · {root / "meta/episodes"}')
    rows=[meta.episodes[i] for i in range(meta.total_episodes)]
    shards = set()
    for index in range(len(rows)):
        shards.add(meta.get_data_file_path(index))
        shards.update(meta.get_video_file_path(index, key) for key in meta.video_keys)
    missing = [str(path) for path in sorted(shards) if not (root / path).is_file()]
    if missing:
        raise DataError('DATA_PARTIAL', 'dataset', f"부분 삭제 · {root} · {', '.join(missing)}")
    provenance=read_json(root/'workbench.json') if (root/'workbench.json').is_file() else {}
    identity=DatasetIdentity(provenance.get('dataset_id') or f'lerobot:{root.name}')
    if expected is not None and identity!=expected:raise DataError('INPUT_CHANGED',str(root),'official Native Metadata changed')
    episodes=[];ids=set();splits={}
    for index,row in enumerate(rows):
        id_=row.get('workbench/source_episode_id',f'episode_{index}')
        if id_ in ids:id_=f'episode_{index}'
        ids.add(id_);media={}
        role=row.get('workbench/source_split')
        if role:
            if role not in ('train','val','test'):raise DataError('CURATION_INVALID','split','Unknown saved role')
            splits.setdefault(role,[]).append(id_)
        for key in meta.video_keys:
            path=root/meta.get_video_file_path(index,key)
            if not path.is_file():raise DataError('DATA_MISSING',str(path),'video missing')
            camera=key.removeprefix('observation.images.')
            media[camera]={'path':str(path),'feature_key':key,'frames':row['length'],'fps':str(meta.fps),'shape':meta.features[key]['shape'],
                          'from_timestamp':row[f'videos/{key}/from_timestamp'],'to_timestamp':row[f'videos/{key}/to_timestamp'],'size_bytes':path.stat().st_size}
        metadata={'official_episode_index':index,'dataset_from_index':row['dataset_from_index'],'official_episode_metadata':row,
                  'initial_objects':json.loads(row.get('workbench/initial_objects_json','{}')),
                  'task_objects':json.loads(row.get('workbench/task_objects_json','[]')),
                  'source_lineage':json.loads(row.get('workbench/source_lineage_json') or 'null'),
                  'joint_correction':json.loads(row.get('workbench/joint_correction_json') or 'null'),
                  'lineage_stage':row.get('workbench/lineage_stage'),
                  'source_session_id':row.get('workbench/source_session_id'),
                  'saturation':json.loads(row.get('workbench/saturation_json') or 'null')}
        episodes.append(NativeEpisode(id_,root/meta.get_data_file_path(index),str(index),row['length'],metadata,media,root,format='lerobot'))
    return Catalog(root,identity,tuple(episodes),provenance.get('execution',{}),'lerobot',splits=splits or None,
                   metadata={**provenance, 'fps':meta.fps})


def _new_output(path):
    path = Path(path).absolute()
    if os.path.lexists(path):
        raise DataError('OUTPUT_EXISTS', 'output', output_conflict(path))
    return path.parent.resolve() / path.name


def create_staging(output,*,features,fps,repo_id='workbench/native'):
    """Return the unmodified official Dataset; only publish makes it visible."""
    from ..run import output_auxiliary_path
    _pinned();output=_new_output(output);staging=output_auxiliary_path(output, '.staging')
    if os.path.lexists(staging):raise DataError('NATIVE_STATE_UNKNOWN','staging',output_conflict(staging))
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    dataset=LeRobotDataset.create(repo_id,fps=fps,features=features,root=staging,video_backend='pyav')
    owned = staging.stat()
    try:atomic_json(staging/'workbench-publication.json',{'schema_version':1,'state':'staging'})
    except BaseException:
        _finish_staging(dataset, owned)
        raise
    return dataset


def _finish_staging(dataset, owned):
    import shutil

    try:
        dataset.finalize()
    finally:
        path = dataset.root
        if path.is_dir() and os.path.samestat(owned, path.lstat()):
            shutil.rmtree(path)


def publish(dataset,output,*,checkpoint=None,before_publish=None):
    """Close official writers and check footers/counts, not full arrays/video decode."""
    import pyarrow.parquet as pq
    output=Path(output).absolute();staging=dataset.root
    from ..run import output_auxiliary_path
    if staging!=output_auxiliary_path(output, '.staging'):raise DataError('DATA_INVALID','staging','wrong owned output')
    dataset.finalize()
    if checkpoint:checkpoint()
    info=read_json(staging/'meta/info.json')
    frames=sum(pq.read_metadata(p).num_rows for p in (staging/'data').rglob('*.parquet'))
    episodes=sum(pq.read_metadata(p).num_rows for p in (staging/'meta/episodes').rglob('*.parquet'))
    if frames!=info['total_frames'] or episodes!=info['total_episodes']:raise DataError('DATA_INCOMPLETE','footer','official counts/footers disagree')
    directories = []
    for path in staging.rglob('*'):
        if checkpoint:checkpoint()
        if path.is_file():
            with path.open('rb') as f:os.fsync(f.fileno())
        elif path.is_dir():
            directories.append(path)
    for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        if checkpoint:checkpoint()
        _sync(directory)
    if checkpoint:checkpoint()
    if before_publish:
        before_publish()
    marker=staging/'workbench-publication.json'
    marker.unlink()
    _sync(staging)
    try:
        _move(staging,output)
    except OSError as error:
        # A reported rename failure leaves diagnostic staging, even if copied elsewhere.
        if staging.is_dir():
            try:
                atomic_json(marker,{'schema_version':1,'state':'staging'})
            except OSError as cleanup_error:
                error.add_note(f'Cannot restore staging marker: {cleanup_error}')
        if isinstance(error, FileExistsError):
            raise DataError('OUTPUT_EXISTS', 'output', output_conflict(output)) from error
        raise
    _sync(output.parent);return output


def _video_info(path):
    """LeRobot 0.4.1's metadata probe cannot count planar GBR channels."""
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        if stream.pix_fmt == 'gbrp':
            return {'video.height': stream.height, 'video.width': stream.width,
                    'video.codec': stream.codec.canonical_name, 'video.pix_fmt': stream.pix_fmt,
                    'video.is_depth_map': False, 'video.fps': int(stream.base_rate),
                    'video.channels': len(stream.format.components), 'has_audio': False}
    from lerobot.datasets.video_utils import get_video_info
    return get_video_info(path)


def _video_window(info,start,stop,*,checkpoint=None,emit=None):
    """Decode through the selected interval and sample official stats; never encode packets."""
    from lerobot.datasets.compute_stats import sample_indices,auto_downsample_height_width,get_feature_stats
    rate = parse_fps(info['fps'])
    period = 1 / float(rate)
    offset = float(info.get('from_timestamp', 0.))
    if not np.isfinite(offset):
        raise DataError('DATA_INVALID', 'video', 'Finite starting PTS required')
    sampled = set(sample_indices(stop-start))

    def decode(*, seek):
        images = []
        first = previous = None
        index, start_pts = 0, offset
        with av.open(str(info['path'])) as container:
            stream = container.streams.video[0]
            tolerance = timestamp_tolerance(stream)
            margin = min(tolerance, period / 2)
            if seek:
                if (stream.average_rate != rate or stream.base_rate != rate or not stream.frames
                        or stream.start_time is None or stream.duration is None
                        or abs(float(stream.duration * stream.time_base) - stream.frames * period) > tolerance):
                    return None
                stream_start = float(stream.start_time * stream.time_base)
                anchor = round((offset - stream_start) / period)
                if anchor < 0 or abs(offset - stream_start - anchor * period) > margin:
                    return None
                index, start_pts = start, offset + start * period
                try:
                    container.seek(int((start_pts - margin) / float(stream.time_base)),
                                   stream=stream, backward=True)
                except av.error.FFmpegError:
                    return None
            for frame in container.decode(video=0):
                if checkpoint:
                    checkpoint()
                seconds = frame_seconds(frame)
                if seconds is None:
                    if seek:
                        return None
                    raise DataError('DATA_INVALID', 'PTS', 'Decoded frame PTS unavailable')
                if seconds < start_pts - margin and (not seek or first is None):
                    continue
                if index >= start:
                    if seek and abs(seconds - (offset + index * period)) > margin:
                        return None
                    if (frame.height, frame.width, 3) != tuple(info['shape']):
                        raise DataError('DATA_INVALID', 'video', 'Decoded frame and declared RGB shape differ')
                    if first is None:
                        first = seconds
                    elif (seconds <= previous or abs(seconds - previous - period) > tolerance or
                          abs(seconds - first - (index-start)*period) > tolerance):
                        raise DataError('VIDEO_UNSUPPORTED', 'PTS', 'non-CFR selection needs an explicit timing conversion')
                    previous = seconds
                    if emit is not None or index-start in sampled:
                        rgb = frame.to_ndarray(format='rgb24')
                        if emit is not None:
                            emit(rgb)
                        if index-start in sampled:
                            images.append(auto_downsample_height_width(rgb.transpose(2,0,1)))
                index += 1
                if index >= stop:
                    return first, previous, images
        if seek:
            return None
        raise DataError('DATA_INCOMPLETE', 'video', 'selected frame range missing')

    selected = decode(seek=True) if emit is None and offset + start * period > period else None
    first, previous, images = selected if selected is not None else decode(seek=False)
    stats=get_feature_stats(np.stack(images),axis=(0,2,3),keepdims=True)
    stats={k:v if k=='count' else np.squeeze(v/255.,axis=0) for k,v in stats.items()}
    return first, previous + period, stats


def _check_publishable_text(value):
    import re

    if isinstance(value, bytes):
        value = value.decode('utf-8', errors='replace')
    if isinstance(value, dict):
        for key, item in value.items():
            _check_publishable_text(key)
            _check_publishable_text(item)
    elif isinstance(value, list):
        for item in value:
            _check_publishable_text(item)
    elif isinstance(value, str) and re.search(r':/(?!/)|(?:^|[\s"\'=])(?:/|[A-Za-z]:[\\/]|file:|~\/|\.\./)', value):
        raise ValueError('Dataset contains a local path in its public metadata')


def _upload_table(path, image_keys=()):
    import pyarrow as pa
    import pyarrow.parquet as pq

    parquet = pq.ParquetFile(path)
    _check_publishable_text(parquet.schema_arrow.metadata)
    table = parquet.read()
    for field in table.schema:
        _check_publishable_text(field.metadata)
        _check_publishable_text(field.name)
        if field.name in image_keys:
            # Embedded image bytes are not strings. Keep checking their path
            # and any other text fields, without materializing the PNG payload.
            if pa.types.is_struct(field.type):
                for child, column in zip(field.type, table[field.name].flatten()):
                    _check_publishable_text(child.metadata)
                    _check_publishable_text(child.name)
                    if child.name != 'bytes' or not (pa.types.is_binary(child.type) or pa.types.is_large_binary(child.type)):
                        _check_publishable_text(column.to_pylist())
                continue
            if pa.types.is_binary(field.type) or pa.types.is_large_binary(field.type):
                continue
        if not (pa.types.is_integer(field.type) or pa.types.is_floating(field.type)):
            _check_publishable_text(table[field.name].to_pylist())
    return table


def prepare_upload_dataset(root):
    """Rewrite only the Hub worker's private staging copy. No raw MP4 is published."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from lerobot.datasets.compute_stats import aggregate_stats
    from lerobot.datasets.utils import load_stats, write_info, write_stats
    from .video import AsyncVideoWriter

    info = read_json(root / 'meta/info.json')
    _check_publishable_text(info)
    if (root / 'meta/stats.json').is_file():
        _check_publishable_text(read_json(root / 'meta/stats.json'))
    tasks = {}
    if (root / 'meta/tasks.parquet').is_file():
        frame = _upload_table(root / 'meta/tasks.parquet').to_pandas()
        if (list(frame.columns) != ['task_index'] or not frame.index.is_unique
                or list(frame['task_index']) != list(range(len(frame))) or info['total_tasks'] != len(frame)):
            raise ValueError('Unexpected task index or count')
        tasks = dict(enumerate(frame.index))
    tables, episodes = {}, []
    for path in sorted((root / 'meta/episodes').rglob('*.parquet')):
        table = _upload_table(path)
        rows = table.to_pylist()
        tables[path] = table.schema, rows
        episodes.extend(rows)
    videos = set((root / 'videos').rglob('*.mp4'))
    shards = set((root / 'data').rglob('*.parquet'))
    keys = [key for key, feature in info.get('features', {}).items() if feature.get('dtype') == 'video']
    if not tasks and not episodes and not shards and not videos and not info.get('total_episodes'):
        return
    if not episodes or len(episodes) != info['total_episodes']:
        raise ValueError('Missing episode metadata')
    data, groups, stats = {}, {}, []
    fps, index = info['fps'], 0
    for i, row in enumerate(episodes):
        if (row['episode_index'] != i or row['dataset_from_index'] != index or row['length'] <= 0
                or row['dataset_to_index'] != index + row['length']):
            raise ValueError('Unexpected dataset frame range')
        path = root / info['data_path'].format(chunk_index=row['data/chunk_index'], file_index=row['data/file_index'])
        data.setdefault(path, []).append(row)
        index += row['length']
        stats.append({})
        for key in keys:
            prefix = f'videos/{key}/'
            path = root / info['video_path'].format(video_key=key, chunk_index=row[prefix+'chunk_index'],
                                                    file_index=row[prefix+'file_index'])
            groups.setdefault(path, []).append((key, i, row))
    if index != info['total_frames'] or set(groups) != videos or set(data) != shards:
        raise ValueError('Shard list or frame count differs from selected episodes')
    # Never send extra rows, even in a referenced shared Parquet shard.
    used_tasks = set()
    image_keys = {key for key, feature in info['features'].items() if feature.get('dtype') == 'image'}
    for path, rows in data.items():
        table = _upload_table(path, image_keys)
        cursor = 0
        for row in rows:
            length = row['length']
            window = table.slice(cursor, length)
            frames = np.arange(length)
            if (not np.array_equal(window['index'], frames + row['dataset_from_index'])
                    or not np.array_equal(window['frame_index'], frames)
                    or not np.all(np.asarray(window['episode_index']) == row['episode_index'])
                    or not np.allclose(window['timestamp'], frames / fps, atol=.1/fps, rtol=0)):
                raise ValueError('Unexpected Parquet frame indices or timestamps')
            indices = set(window['task_index'].to_pylist())
            if not indices <= tasks.keys() or {tasks[i] for i in indices} != set(row['tasks']):
                raise ValueError('Unselected task or inconsistent episode task indices')
            used_tasks.update(indices)
            cursor += length
        if cursor != table.num_rows:
            raise ValueError('Unselected Parquet rows')
    if used_tasks != tasks.keys():
        raise ValueError('Unselected task metadata')
    if not videos:
        return
    for path, windows in groups.items():
        key = windows[0][0]
        prefix = f'videos/{key}/'
        feature = info['features'][key]
        height, width, _ = feature['shape']
        temporary = path.with_suffix('.staged.mp4')
        writer = AsyncVideoWriter(temporary, codec='libx264rgb', crf=0, fps=fps, width=width, height=height)
        try:
            for camera, i, row in windows:
                if camera != key:
                    raise ValueError('Ambiguous shared camera shard')
                start = row[prefix+'from_timestamp']
                first = writer.frames
                window = dict(path=path, fps=fps, shape=feature['shape'], from_timestamp=start)
                actual, end, measures = _video_window(window, 0, row['length'], emit=writer.write)
                if (not np.isfinite(row[prefix+'to_timestamp']) or abs(actual-start) > .1 / fps
                        or abs(row[prefix+'to_timestamp']-end) > .1 / fps
                        or writer.frames - first != row['length']):
                    raise ValueError('Selected video interval does not match frame timestamps')
                row[prefix+'from_timestamp'] = first / fps
                row[prefix+'to_timestamp'] = writer.frames / fps
                stats[i][key] = measures
                for name, values in measures.items():
                    row[f'stats/{key}/{name}'] = values.tolist()
            writer.close()
        finally:
            if not writer._closed:
                writer.abort()
        os.replace(temporary, path)
        feature['info'] = _video_info(path)
    for path, (schema, rows) in tables.items():
        pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)
    write_stats({**(load_stats(root) or {}), **aggregate_stats(stats)}, root)
    write_info(info, root)


def _split_name(catalog: Catalog,ep: NativeEpisode) -> str|None:
    if catalog.splits:
        return next((name for name,ids in catalog.splits.items() if (ep.selection_id or ep.episode_id) in ids),None)
    return ep.metadata.get('official_episode_metadata',{}).get('workbench/source_split') or None


def recorded_task(catalog: Catalog,ep: NativeEpisode) -> str|None:
    """Official Episode labels or the Source-owned single-task collection label."""
    if ep.format=='lerobot':
        tasks=ep.metadata.get('official_episode_metadata',{}).get('tasks',[])
        return tasks[0]if len(tasks)==1 else None
    value=catalog.execution.get('single_task')
    return value if isinstance(value,str)and value.strip()else None


def _task_text(catalog: Catalog,ep: NativeEpisode,explicit: str|None,requires_language: bool) -> str|None:
    if ep.format == 'lerobot' and len(ep.metadata.get('official_episode_metadata', {}).get('tasks', [])) > 1:
        if explicit is not None:
            raise DataError('DATA_INVALID', 'task',
                            f'{ep.episode_id}: multiple recorded tasks require per-frame task_index preservation')
        return None  # The official per-frame task indices are remapped during publication.
    value=recorded_task(catalog,ep)
    if value is not None and explicit is not None and explicit!=value:
        raise DataError('DATA_INVALID','task','Export task differs from the recorded Source/Episode instruction')
    value=value or explicit
    if value is None and not requires_language:value='unnamed task'
    if value is None or (requires_language and (not isinstance(value,str) or not value.strip())):
        raise DataError('DATA_INVALID','task','Source에 기록된 execution.single_task가 없습니다. 기존 자료는 명시 task_instruction을 지정한 변환 Recipe를 사용하세요.')
    return value if isinstance(value,str) else str(value)


def merge(sources: Sequence[Catalog|Path|str],output: Path|str,*,split: str|None=None,independent: bool=False,task: str|None=None,checkpoint: Callable[[],None]|None=None) -> Path:
    """Explicit compatible Native/official sources, same materialization writer.

    Official aggregate_datasets copies/concatenates videos and requires identical
    storage dtype. Reuse the pinned native writer boundary instead: promote only
    numeric storage and share unchanged MP4 with official episode offsets.
    """
    catalogs=[s if isinstance(s,Catalog) else load_catalog(s) for s in sources]
    if len(catalogs)<2:raise DataError('MERGE_INCOMPATIBLE','sources','At least two explicit sources required')
    return materialize(catalogs,output,split=split,independent=independent,task=task,checkpoint=checkpoint)


def _verified_fragment(ep, origin):
    import pyarrow.parquet as pq

    if ep.format != 'lerobot' or not origin['lineage_known']:
        raise DataError('MERGE_INCOMPATIBLE', 'episodes', 'Duplicate original Episode without recorded frame provenance')
    fields = {'source.episode_uid': origin['uid'], 'source.dataset_id': origin['dataset_id'],
              'source.episode_id': origin['episode_id']}
    table = pq.read_table(ep.file, columns=[*fields, 'source.frame_index'],
                          filters=[('episode_index', '=', ep.metadata['official_episode_index'])])
    selected = table.slice(ep.start, (ep.num_frames if ep.stop is None else ep.stop) - ep.start)
    frames = selected['source.frame_index'].to_pylist()
    if (table.num_rows != ep.num_frames or not frames or type(frames[0]) is not int or frames[0] < 0
            or frames != list(range(frames[0], frames[0] + len(frames)))
            or any(set(selected[field].to_pylist()) != {value} for field, value in fields.items())):
        raise DataError('MERGE_INCOMPATIBLE', 'episodes', 'Unverified original frame range')
    return frames[0], frames[-1] + 1


def _publication_inputs(catalogs, split, *, mix=None):
    if not catalogs:raise DataError('MERGE_INCOMPATIBLE','sources','Empty source list')
    origins = {}
    for cat in catalogs:
        if cat.kind == 'native':
            origins[cat.root] = read_json(cat.root/'run.json')
            if origins[cat.root]['dataset_id'] != cat.identity.dataset_id:
                raise DataError('INPUT_CHANGED', 'dataset', '원본 데이터가 교체되었습니다.')
        if (cat.execution.get('stage') in EVALUATION_STAGES or
                cat.kind == 'native' and origins[cat.root]['execution']['stage'] in EVALUATION_STAGES):
            raise DataError('EVALUATION_DATASET', 'dataset', 'Evaluation recordings are for review and cannot be converted or merged into training data')
    merged = len(catalogs) > 1
    contracts = [control_contract(cat) for cat in catalogs]
    if merged and any(cat.execution.get('archive_only') for cat in catalogs):raise DataError('MERGE_INCOMPATIBLE','origin','Archive per-Episode origin is unproven; use the original saved selection')
    if mix is not None:
        # Validate each full recording first. Only an explicit mix projects its output views.
        if any(contract is None for contract in contracts):
            raise DataError('MIX_INVALID', 'sources', 'Verified control contracts required')
        cameras = _mix_cameras(mix)
        if any(not set(cameras) <= contract['cameras'].keys() for contract in contracts):
            raise DataError('MIX_INVALID', 'cameras', 'Requested camera subset must exist in every source')
        contracts = [{**contract, 'cameras': {name: contract['cameras'][name] for name in cameras}}
                     for contract in contracts]
    for other in contracts[1:]:
        if differences := contract_differences(contracts[0], other):
            raise DataError('MERGE_INCOMPATIBLE', 'control_contract',
                            'Scene/Calibration/model/state/action/camera/control meanings differ or are unproven: '
                            + ', '.join(differences) + '. 같은 관절·카메라·보정 조건으로 기록한 데이터를 선택하거나 원본에서 다시 발행하세요.')
    pairs=[(cat,ep) for cat in catalogs for ep in select_split(cat,split)]
    chosen=[ep for _,ep in pairs];memberships={};groups={}
    lineage_memberships = []
    for cat in catalogs:
        for ep in cat.episodes:
            origin=episode_origin(ep,origins);role=_split_name(cat,ep)
            if merged:
                if not origin['lineage_known'] or not origin['engine']:raise DataError('MERGE_INCOMPATIBLE','origin','Explicit original domain and Resume lineage required')
            if role:
                lineage_memberships.append((role, *episode_lineage(ep, cat.execution.get('stage'), origin)))
                identity = origin['uid']
                if identity in memberships and memberships[identity] != role:
                    raise DataError('CURATION_INVALID','splits','Same original Episode crosses saved splits')
                memberships[identity] = role
    require_disjoint_lineage(lineage_memberships)
    for cat, ep in pairs:
        origin = episode_origin(ep, origins)
        uid = origin['uid']
        groups.setdefault(uid, []).append((cat, ep, origin))
    verified_ranges = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        catalog, first, initial = group[0]
        if any(cat is not catalog or origin != initial or _split_name(cat, ep) != _split_name(catalog, first)
               for cat, ep, origin in group):
            raise DataError('MERGE_INCOMPATIBLE', 'episodes', 'Duplicate original Episode crosses sources or splits')
        fragments = {id(ep): _verified_fragment(ep, origin) for _, ep, origin in group}
        if len(fragments) != len(group):
            raise DataError('MERGE_INCOMPATIBLE', 'episodes', 'Duplicate original Episode')
        verified_ranges.update(fragments)
        ranges = sorted(fragments.values())
        if any(end > start for (_, end), (start, _) in zip(ranges, ranges[1:])):
            raise DataError('MERGE_INCOMPATIBLE', 'episodes', 'Duplicate original Episode has overlapping frame ranges')
    if chosen and len({ep.format for ep in chosen}) != 1:
        raise DataError('MERGE_INCOMPATIBLE', 'format',
                        'Native와 LeRobot 형식을 섞을 수 없습니다. 먼저 Data Curation에서 Native를 LeRobot으로 변환하세요.')
    return pairs, contracts[0], origins, verified_ranges


def _mix_cameras(spec):
    cameras = spec.get('cameras')
    if not isinstance(cameras, list) or cameras not in (['side'], ['side', 'wrist'], ['wrist', 'side']):
        raise DataError('MIX_INVALID', 'cameras', 'Select Side or both Side and Wrist')
    return tuple(sorted(cameras))


def plan_mix(spec, candidates=None):
    """Select original episodes reproducibly from measured, eligible candidates."""
    from fractions import Fraction
    from random import Random

    def invalid(field, reason):
        raise DataError('MIX_INVALID', field, reason)

    if (not isinstance(spec, dict) or set(spec) - {'schema_version', 'kind', 'seed', 'sampling', 'sources', 'cameras', 'quality', 'output', 'feedback_evaluations'}
            or type(spec.get('schema_version')) is not int or spec['schema_version'] != 1 or spec.get('kind') != 'lerobot_mix'):
        invalid('recipe', 'Expected a schema_version: 1 lerobot_mix recipe')
    seed = spec.get('seed')
    sources = spec.get('sources')
    _mix_cameras(spec)
    quality = spec.get('quality', {})
    sampling = spec.get('sampling')
    if type(seed) is not int or seed < 0 or not isinstance(sources, list) or not sources:
        invalid('sources', 'Provide a nonnegative integer seed and named sources')
    if (not isinstance(sampling, dict) or set(sampling) - {'unit', 'total'}
            or sampling.get('unit') != 'source_episode'):
        invalid('sampling', 'Expected source_episode sampling')
    if not isinstance(quality, dict) or set(quality) - {'max_command_idle_fraction', 'exclude_saturated_frames'}:
        invalid('quality', 'Unsupported quality cutoff')
    idle_cap = quality.get('max_command_idle_fraction')
    if 'max_command_idle_fraction' in quality and (type(idle_cap) not in (int, float) or not 0 <= idle_cap <= 1):
        invalid('max_command_idle_fraction', 'Expected a fraction between 0 and 1')
    cut_saturation = quality.get('exclude_saturated_frames', False)
    if type(cut_saturation) is not bool:
        invalid('exclude_saturated_frames', 'Expected a boolean')
    if any(not isinstance(row, dict) or set(row) not in ({'id', 'dataset', 'count'}, {'id', 'dataset', 'weight'})
           or any(not isinstance(row[key], str) or not row[key].strip() for key in ('id', 'dataset')) for row in sources):
        invalid('sources', 'Each source requires an id, dataset and exactly one of count or weight')
    ids = [source['id'] for source in sources]
    if len(set(ids)) != len(ids) or candidates is not None and set(ids) != set(candidates):
        invalid('sources', 'Source IDs must be unique and match the candidates')
    counts = {}
    if all('count' in row for row in sources):
        if 'total' in sampling or any(type(row['count']) is not int or row['count'] <= 0 for row in sources):
            invalid('count', 'Use positive fixed counts without a sampling total')
        counts = {row['id']: row['count'] for row in sources}
    elif all('weight' in row for row in sources):
        total = sampling.get('total')
        if (type(total) is not int or total <= 0
                or any(type(row['weight']) not in (int, float) or not 0 < row['weight'] < float('inf') for row in sources)):
            invalid('weight', 'Use finite positive weights and a positive integer sampling total')
        weights = [Fraction(str(row['weight'])) for row in sources]
        shares = dict(zip(ids, (total * weight / sum(weights) for weight in weights)))
        counts = {name: int(share) for name, share in shares.items()}
        remainder = total - sum(counts.values())
        for name in sorted(ids, key=lambda name: (counts[name] - shares[name], name))[:remainder]:
            counts[name] += 1
    else:
        invalid('sources', 'Use weights or counts for every source')
    if candidates is None:
        return counts
    rng, selected, excluded, seen = Random(seed), [], [], set()
    for name in sorted(ids):
        eligible, fragments = {}, {}
        for row in sorted(candidates[name], key=lambda row: (row['uid'], row['selection_id'])):
            uid = row['uid']
            previous = fragments.setdefault(uid, [])
            if uid in seen:
                if (not previous or row.get('verified_range') is None or any(
                        entry.get('verified_range') is None or entry.get('split') != row.get('split')
                        or entry['selection_id'] == row['selection_id']
                        or max(entry['verified_range'][0], row['verified_range'][0])
                        < min(entry['verified_range'][1], row['verified_range'][1]) for entry in previous)):
                    invalid('sources', f'Duplicate original episode {uid}')
            previous.append(row)
            seen.add(uid)
            reason = None
            if idle_cap is not None:
                idle = row.get('idle_fraction')
                if idle is None or not np.isfinite(idle):
                    reason = 'idle_unmeasured'
                elif idle > idle_cap:
                    reason = 'idle_above_limit'
            start, stop = row['start'], row['stop']
            if type(start) is not int or type(stop) is not int or not 0 <= start < stop:
                invalid('selection', 'Candidates require a nonempty original frame range')
            ranges = [[start, stop]]
            if not reason and cut_saturation:
                mask = row.get('saturated')
                if mask is None:
                    reason = 'saturation_mask_unavailable'
                elif len(mask) != stop - start or any(type(value) is not bool for value in mask):
                    invalid('quality', 'Saturation mask must align to the source range')
                else:
                    edges = [index for index in range(len(mask) + 1)
                             if (index > 0 and not mask[index - 1]) != (index < len(mask) and not mask[index])]
                    ranges = [[start + lo, start + hi] for lo, hi in zip(edges[::2], edges[1::2])]
                    if not ranges:
                        reason = 'all_frames_saturated'
            entry = dict(source=name, uid=uid, selection_id=row['selection_id'])
            if reason:
                excluded.append({**entry, 'reason': reason})
            else:
                eligible.setdefault(uid, []).append({**entry, 'ranges': ranges})
        if len(eligible) < counts[name]:
            invalid(name, f'Requested {counts[name]} original episodes but only {len(eligible)} qualify')
        for group in rng.sample(list(eligible.values()), counts[name]):
            selected.extend(group)
    return dict(counts=counts, selected=selected, excluded=excluded,
                published_episodes=sum(len(row['ranges']) for row in selected),
                published_frames=sum(hi - lo for row in selected for lo, hi in row['ranges']))


def _expert_saturation(ep):
    """Keep sparse correction diagnostics on the original clock through trims and remixing."""
    if ep.metadata.get('lineage_stage') != 'expert_corrections':
        return None
    events = (ep.metadata.get('saturation') or {}).get('events')
    if events is None:
        return None
    start = ep.metadata.get('official_episode_metadata', {}).get('workbench/source_start', 0) + ep.start
    size = (ep.stop or ep.num_frames) - ep.start
    kept = [event for event in events if start <= event['frame'] < start + size]
    return dict(steps=size, saturated_frames=len(kept), joint_events=sum(sum(e['mask']) for e in kept),
                events=kept)


def _mix_candidates(pairs, catalogs, spec, origins, verified):
    from .quality import episode_quality
    from .validation import recorded_saturation

    quality = spec.get('quality', {})
    names = {id(catalog): name for name, catalog in catalogs.items()}
    candidates = {row['id']: [] for row in spec['sources']}
    official = {}
    for catalog, ep in pairs:
        start, stop = ep.start, ep.num_frames if ep.stop is None else ep.stop
        row = dict(uid=episode_origin(ep, origins)['uid'], selection_id=ep.selection_id or ep.episode_id,
                   start=start, stop=stop)
        if id(ep) in verified:
            row.update(verified_range=verified[id(ep)], split=_split_name(catalog, ep))
        if isinstance(quality, dict) and 'max_command_idle_fraction' in quality:
            row['idle_fraction'] = episode_quality(catalog, ep, official).get('command_stop_fraction')
        if isinstance(quality, dict) and quality.get('exclude_saturated_frames') is True:
            if ep.format == 'isaac_hdf5':
                try:
                    mask = read_array(ep, 'commands/saturation_mask')
                except KeyError:
                    mask = None
                if mask is not None and (mask.shape != (stop - start, 6) or not np.isin(mask, [0, 1]).all()):
                    raise DataError('MIX_INVALID', ep.episode_id, 'Invalid recorded saturation mask')
                row['saturated'] = (mask == 1).any(axis=1).tolist() if mask is not None else None
            elif recorded := _expert_saturation(ep):
                first = ep.metadata['official_episode_metadata']['workbench/source_start']
                saturated = {event['frame'] for event in recorded['events']}
                row['saturated'] = [first + frame in saturated for frame in range(start, stop)]
            if row.get('saturated') is None:
                full = replace(ep, start=0, stop=None)
                summary = recorded_saturation(full)
                if summary and summary['saturated_frames'] == 0:
                    row['saturated'] = [False] * (stop - start)
        candidates[names[id(catalog)]].append(row)
    return candidates


def _feedback_ids(catalogs, additional=()):
    return _feedback_plan(catalogs, additional)['feedback_evaluations']


def _feedback_plan(catalogs, additional=(), *, partial=False, pairs=None, origins=None):
    """Keep explicit feedback global and bind derived feedback to selected origins."""
    ids = list(additional)
    targets = {}
    corrections = {}
    selected = {}
    if pairs is not None:
        for catalog, ep in pairs:
            source_id = episode_origin(ep, origins)['dataset_id']
            selected.setdefault(id(catalog), set()).add(source_id)
            if ep.format == 'isaac_hdf5' and (feedback := catalog.execution.get('target_feedback')):
                targets[source_id] = feedback
            if ep.format == 'isaac_hdf5' and ep.metadata.get('lineage_stage') == 'expert_corrections':
                execution = origins[ep.source_root]['execution']
                lineage = execution['training_lineage']
                corrections[source_id] = dict(
                    expert_round=execution['expert_round'], policy_checkpoint_id=execution['policy_identity'],
                    evaluations=[*catalog.execution['correction_evaluations'], *lineage['feedback_evaluations']],
                    partial=lineage['feedback_history_status'] != 'recorded')
    for catalog in catalogs:
        if pairs is not None and id(catalog) not in selected:
            continue
        metadata = catalog.metadata or {}
        previous = (metadata.get('mix') or {}).get('plan', {})
        if pairs is not None and (previous.get('target_sources') or previous.get('expert_sources')):
            for kind, collected in (('target_sources', targets), ('expert_sources', corrections)):
                collected.update({key: value for key, value in previous.get(kind, {}).items()
                                  if key in selected[id(catalog)]})
            previous = previous.get('shared_feedback', {})
        ids.extend(previous.get('feedback_evaluations', []))
        partial |= previous.get('feedback_history_status') == 'unknown'
        # Promotions published before the mixer carried feedback already have
        # a direct source identity and a recorded policy-command contract.
        if (catalog.execution.get('engine') == 'real' and metadata.get('semantics', {}).get('command_kind') == 'policy'
                and metadata.get('source_identity')):
            ids.append(metadata['source_identity'])
    def summary():
        unique = {value['dataset_id']: value for value in ids}
        result = {'feedback_evaluations': [unique[key] for key in sorted(unique)]}
        if partial:
            result['feedback_history_status'] = 'unknown'
        return result

    plan = {}
    if targets or corrections:
        plan['shared_feedback'] = summary()
        if targets:
            plan['target_sources'] = targets
        if corrections:
            plan['expert_sources'] = corrections
        for target in (*targets.values(), *corrections.values()):
            ids.extend(target['evaluations'])
            partial |= target['partial']
    plan.update(summary())
    return plan


def _feedback_record(plan):
    if plan['feedback_evaluations'] or plan.get('expert_sources') or plan.get('feedback_history_status') == 'unknown':
        return {'mix': {'plan': plan}}
    return {}


def _disk_estimate(target, selected, cameras):
    import shutil

    parent = next(path for path in target.parents if path.is_dir())
    device = parent.stat().st_dev
    media = {Path(ep.media[camera]['path']) for _, ep in selected for camera in cameras}
    copy_bytes = sum(stat.st_size for path in media if (stat := path.stat()).st_dev != device)
    return dict(copy_bytes=copy_bytes, free_bytes=shutil.disk_usage(parent).free)


def materialize_mix(recipe, *, output=None, base_dir=None, dry_run=False, expected_plan=None,
                    checkpoint=None):
    """Preview, or publish exactly the approved selection using the standard writer."""
    import yaml
    from ..run import output_auxiliary_path

    if isinstance(recipe, (str, Path)):
        path = Path(recipe).resolve()
        spec = yaml.safe_load(path.read_text())
        base_dir = path.parent
    else:
        spec = recipe
    if not isinstance(spec, dict) or not isinstance(spec.get('sources'), list):
        raise DataError('MIX_INVALID', 'recipe', 'Expected a mix recipe and a source list')
    if any(not isinstance(row, dict) or not isinstance(row.get('id'), str) or not isinstance(row.get('dataset'), str)
           for row in spec['sources']):
        raise DataError('MIX_INVALID', 'sources', 'Each source requires an id and dataset path')
    directory = spec.get('output')
    if not isinstance(directory, dict) or set(directory) != {'directory'} or not isinstance(directory['directory'], str) or not directory['directory'].strip():
        raise DataError('MIX_INVALID', 'output', 'Specify a new output directory')
    base = Path(base_dir or Path.cwd())
    destination = Path(output) if output is not None else base / directory['directory']
    target = destination.resolve()
    stage = output_auxiliary_path(target, '.staging')
    for path in (destination, stage):
        if os.path.lexists(path):
            raise DataError('OUTPUT_EXISTS', 'output', output_conflict(path.absolute()))
    counts = plan_mix(spec)
    paths = {row['id']: base / row['dataset'] for row in spec['sources'] if counts[row['id']]}
    catalogs = {name: load_catalog(path) for name, path in paths.items()}
    used = list(catalogs.values())
    feedback = spec.get('feedback_evaluations', [])
    if not isinstance(feedback, list) or any(not isinstance(path, str) or not path.strip() for path in feedback):
        raise DataError('MIX_INVALID', 'feedback_evaluations', 'Expected a list of evaluation run folders')
    exposures, evaluations = [], []
    for path in feedback:
        evaluation = load_catalog(base / path)
        if evaluation.kind != 'native' or evaluation.execution.get('stage') not in EVALUATION_STAGES:
            raise DataError('MIX_INVALID', 'feedback_evaluations', 'Feedback must identify original evaluation runs')
        evaluations.append(evaluation)
        exposures.extend(evaluation_sources(evaluation))
    pairs, contract, origins, verified = _publication_inputs(used, None, mix=spec)
    plan, selected = _plan_materialization(spec, catalogs, pairs, origins, verified)
    plan.update(_feedback_plan(used, exposures, pairs=selected, origins=origins))
    plan['control_contract'] = contract
    plan['tasks'] = [_task_text(cat, ep, None, True) for cat, ep in selected]

    def labels():
        from .real_evaluation import read_manual_labels
        import pyarrow.parquet as pq

        versions = {item.identity.dataset_id: read_manual_labels(item)['version']
                    for item in evaluations if item.execution.get('stage') == 'real_evaluation'}
        mappings = {}
        for cat, ep in selected:
            if ep.format == 'lerobot' and cat.identity.dataset_id not in mappings:
                tasks = pq.read_table(ep.source_root/'meta/tasks.parquet').to_pandas()
                mappings[cat.identity.dataset_id] = [str(value) for value in tasks.sort_values('task_index').index]
        return dict(versions=versions, tasks=mappings)

    plan['labels'] = labels()
    roots = {cat.root for cat in used + evaluations} | {ep.source_root for _, ep in pairs}
    if any(target.is_relative_to(root) for root in roots):
        raise DataError('OUTPUT_CONFLICT', 'output', '원본과 분리된 새 폴더를 선택하세요.')
    preview = {**plan, 'output': str(target)}
    disk = _disk_estimate(target, selected, plan['cameras'])
    if dry_run:
        return dict(preview, disk=disk)
    if disk['copy_bytes'] > disk['free_bytes']:
        raise DataError('OUTPUT_SPACE', 'output', '다른 디스크의 영상을 복사할 공간이 부족합니다.')
    if expected_plan is not None and {k:v for k,v in expected_plan.items() if k != 'disk'} != preview:
        raise DataError('INPUT_CHANGED', 'mix', '미리보기와 입력·선택·출력이 다릅니다. 혼합 계획을 다시 확인하세요.')

    def verify_inputs():
        if destination.resolve() != target or destination.is_symlink() or labels() != plan['labels']:
            raise DataError('INPUT_CHANGED', 'mix', '미리보기 이후 경로가 바뀌었습니다.')
        for name, catalog in catalogs.items():
            path = paths[name]
            if path.resolve() != catalog.root:
                raise DataError('INPUT_CHANGED', 'mix', '원본 경로가 바뀌었습니다.')
            if path.is_file():
                current = load_catalog(path, expected=catalog.identity)
                if [(ep.episode_id, ep.start, ep.stop) for ep in current.episodes] != [
                        (ep.episode_id, ep.start, ep.stop) for ep in catalog.episodes]:
                    raise DataError('INPUT_CHANGED', 'mix', '선택 구간이 바뀌었습니다.')
            elif read_json(path / ('run.json' if catalog.kind == 'native' else 'workbench.json'))['dataset_id'] != catalog.identity.dataset_id:
                raise DataError('INPUT_CHANGED', 'mix', '원본 ID가 바뀌었습니다.')

    return _write_materialization(used, target, selected, contract, origins, checkpoint=checkpoint,
                                  mix=spec, mix_plan=plan, verify_inputs=verify_inputs)


def _plan_materialization(spec, catalogs, pairs, origins, verified):
    if not pairs:
        raise DataError('MIX_INVALID', 'sources', 'Nonempty datasets required')
    plan = plan_mix(spec, _mix_candidates(pairs, catalogs, spec, origins, verified))
    name_by_catalog = {id(cat): name for name, cat in catalogs.items()}
    by_id = {(name_by_catalog[id(cat)], ep.selection_id or ep.episode_id): (cat, ep) for cat, ep in pairs}
    selected = []
    for row in plan['selected']:
        cat, ep = by_id[row['source'], row['selection_id']]
        selected.extend((cat, replace(ep, start=lo, stop=hi)) for lo, hi in row['ranges'])
    split_counts = dict(train=0, val=0, test=0, unassigned=0)
    for cat, ep in selected:
        split_counts[_split_name(cat, ep) or 'unassigned'] += 1
    return {**plan, 'split_counts': split_counts, 'source_identities': {name: asdict(cat.identity) for name, cat in catalogs.items()},
            'requested_episodes': sum(plan['counts'].values()),
            'cameras': list(_mix_cameras(spec))}, selected


def materialize(source: Catalog|Path|str|Sequence[Catalog|Path|str],output: Path|str,*,split: str|None=None,feature_map: dict[str,str]|None=None,independent: bool=False,task: str|None=None,checkpoint: Callable[[],None]|None=None) -> Path:
    """Build exactly the chosen rows in an official Dataset."""
    catalogs=source if isinstance(source,Sequence) and not isinstance(source,str) else [source]
    catalogs=[s if isinstance(s,Catalog) else load_catalog(s) for s in catalogs]
    if checkpoint:
        checkpoint()
    pairs, contract, origins, verified = _publication_inputs(catalogs, split)
    return _write_materialization(catalogs, output, pairs, contract, origins, verified=verified,
                                  split=split, feature_map=feature_map, independent=independent,
                                  task=task, checkpoint=checkpoint)


def export_expert_corrections(source, output, *, expected_identity):
    """Project only proven MuJoCo interventions. Raw evaluation publication stays blocked."""
    from .curation import expert_intervals
    from .native import _inactive, history

    root = Path(source).resolve()
    destination = Path(output)
    target = _new_output(destination)
    if target.is_relative_to(root):
        raise DataError('OUTPUT_CONFLICT', 'output', '원본과 분리된 새 폴더를 선택하세요.')
    if not (root / 'run.json').is_file():
        raise DataError('EXPERT_INVALID', 'source', '종료된 전문가 교정 원본을 선택하세요.')
    with _inactive(root):
        catalog = load_catalog(root)
        if asdict(catalog.identity) != expected_identity:
            raise DataError('INPUT_CHANGED', 'source', '교정 원본이 변경되었습니다. 다시 선택하세요.')
        settings = catalog.execution
        number = settings.get('expert_round')
        if (catalog.kind != 'native' or settings.get('stage') != 'simulation_evaluation'
                or settings.get('engine') != 'mujoco' or settings.get('archive_only')
                or type(number) is not int or number < 1
                or settings.get('partition') not in (None, 'unpartitioned', 'train')):
            raise DataError('EXPERT_INVALID', 'source', 'MuJoCo 전문가 교정 원본만 학습용으로 내보낼 수 있습니다.')
        attempts = {a['episode_id']: a for a in history(root, require_final=True) if a.get('episode_id')}
        rows = [(catalog, ep) for ep in catalog.episodes if ep.episode_id in attempts]
        contract = control_contract(catalog)
        if rows and (not contract or contract.get('command_processing', {}).get('training_target') != 'applied'
                     or contract['control_hz'] != 30 or set(contract['cameras']) != {'side', 'wrist'}
                     or any(view['shape'] != [480, 640, 3] for view in contract['cameras'].values())):
            raise DataError('CONTROL_CONTRACT_INVALID', 'source', '30 Hz Side/Wrist 영상 및 6축 적용 목표가 필요합니다.')
        # Keep the raw catalogue in origins. Only these checked clips get a training projection.
        execution = dict(stage='learning_dataset', engine='mujoco', recording=settings['recording'],
                         correction_evaluations=evaluation_sources(catalog),
                         single_task=settings.get('single_task'), task_objects=list(task_object_ids(settings)))
        projected = replace(catalog, execution=execution, splits={'train': [ep.episode_id for _, ep in rows]})
        pairs = []
        for _, ep in rows:
            for start, stop, events in expert_intervals(ep, attempts[ep.episode_id], number):
                lineage = dict(source_reference(catalog, ep), frame_range=[start, stop],
                               expert_round=number, policy_checkpoint_id=settings['policy_identity'])
                metadata = dict(ep.metadata, source_lineage=lineage, lineage_stage='expert_corrections',
                                saturation={'events': events})
                pairs.append((projected, replace(ep, start=start, stop=stop, metadata=metadata)))
        if not pairs:
            raise DataError('EXPERT_EMPTY', 'source', '실제 적용이 확인된 전문가 교정 구간이 없습니다.')
        if not recorded_task(projected, pairs[0][1]):
            raise DataError('EXPERT_INVALID', 'task_instruction', '교정 수집 시 작업 문장을 입력해야 합니다.')

        def verify():
            if (destination.resolve() != target or destination.is_symlink()
                    or read_json(root/'run.json')['dataset_id'] != catalog.identity.dataset_id):
                raise DataError('INPUT_CHANGED', 'source', '게시 중 교정 원본이나 경로가 변경되었습니다.')

        return _write_materialization([projected], target, pairs, contract, {root: read_json(root/'run.json')},
                                      split='train', verify_inputs=verify)


def _write_materialization(catalogs, output, pairs, contract, origins, *, verified=(), split=None,
                           feature_map=None, independent=False, task=None, checkpoint=None,
                           mix=None, mix_plan=None, verify_inputs=None):
    """Write only the validated rows. Never resample a mix while publishing it."""
    catalog, merged = catalogs[0], len(catalogs) > 1
    chosen = [ep for _, ep in pairs]
    output=_new_output(output)
    if any(output.is_relative_to(ep.source_root) or ep.source_root.is_relative_to(output) for ep in chosen):raise DataError('OUTPUT_CONFLICT','output','separate materialization space required')
    if not chosen:raise DataError('CURATION_INVALID','selection','empty requested split')
    labels = [_task_text(cat, ep, task, contract is not None) for cat, ep in pairs]
    official={}
    if chosen[0].format=='lerobot':
        from lerobot.datasets.lerobot_dataset import LeRobotDataset
        for ep in chosen:
            if ep.source_root not in official:official[ep.source_root]=LeRobotDataset('workbench/native',root=ep.source_root,video_backend='pyav')
        original=official[chosen[0].source_root]
        if any(ft['dtype']=='image' for ft in original.features.values()):raise DataError('VIDEO_UNSUPPORTED','image','embedded-image import requires an explicit conversion; never omit a feature silently')
        defaults={'timestamp','frame_index','episode_index','index','task_index'}
        mapping=feature_map or {key:key for key,ft in original.features.items() if key not in defaults and ft['dtype'] not in ('video','image') and not key.startswith('source.')}
        features={key:original.features[name].copy() for key,name in mapping.items()}
    else:
        mapping=feature_map or {'observation.state':'obs/policy/joint_pos','action':'joint_targets'}
        features={}
    if contract is not None:
        expected={'observation.state':'observation.state','action':'action'} if chosen[0].format=='lerobot' else {
            'observation.state': contract['observation']['source'], 'action': contract['action']['source']}
        if mapping!=expected:raise DataError('CONTROL_CONTRACT_INVALID','feature_map','Recorded state/target only; diagnostics and post-step telemetry are not policy targets')
    import h5py
    if chosen[0].format=='isaac_hdf5':
        with h5py.File(chosen[0].file,'r') as f:
            for key,name in mapping.items():
                d=f['data/'+chosen[0].key+'/'+name]
                features[key]={'dtype':d.dtype.name,'shape':d.shape[1:],'names':None}
        if merged:
            for ep in chosen[1:]:
                with h5py.File(ep.file,'r') as f:
                    for key,name in mapping.items():
                        d=f['data/'+ep.key+'/'+name]
                        if tuple(d.shape[1:])!=tuple(features[key]['shape']) or d.dtype.kind!='f':raise DataError('MERGE_INCOMPATIBLE',key,'Numeric joint feature shapes differ')
                        features[key]['dtype']=np.result_type(features[key]['dtype'],d.dtype).name
    elif merged:
        for ep in chosen[1:]:
            for key,name in mapping.items():
                ft=official[ep.source_root].features[name]
                if tuple(ft['shape'])!=tuple(features[key]['shape']) or np.dtype(ft['dtype']).kind!='f' or ft['names']!=contract['joint_order']:raise DataError('MERGE_INCOMPATIBLE',key,'Joint feature shape/dtype/order differs')
                features[key]['dtype']=np.result_type(features[key]['dtype'],ft['dtype']).name
    if contract is not None:
        for key in ('observation.state','action'):
            if tuple(features[key]['shape'])!=(6,):raise DataError('CONTROL_CONTRACT_INVALID',key,'Six model joints required')
            if features[key]['dtype'] not in ('float32','float64'):raise DataError('CONTROL_CONTRACT_INVALID',key,'Recorded floating joint values required')
            if chosen[0].format=='lerobot' and features[key]['names']!=contract['joint_order']:raise DataError('CONTROL_CONTRACT_INVALID',key,'Official feature joint order differs')
            features[key]['names']=contract['joint_order']
    for key,dtype in [('source.episode_id','string'),('source.dataset_id','string'),('source.episode_uid','string'),('source.frame_index','int64'),('source.timestamp','float64')]:features[key]={'dtype':dtype,'shape':(1,),'names':None}
    cameras = tuple(chosen[0].media) if mix is None else tuple(contract['cameras'])
    if cameras:fps_value=chosen[0].media[cameras[0]]['fps']
    elif chosen[0].format=='lerobot':fps_value=original.meta.fps
    else:
        fps_value=catalog.execution.get('recording',{}).get('fps')
        if fps_value is None:
            times=read_array(chosen[0],'obs/timestamp',frames=False).reshape(-1)
            if len(times)<2 or not np.isfinite(times).all() or not np.allclose(np.diff(times),times[1]-times[0],rtol=1e-6,atol=1e-9) or times[1]<=times[0]:raise DataError('DATA_INVALID','fps','recorded FPS or uniform original clock required')
            rate=1./float(times[1]-times[0]);rounded=round(rate)
            if abs(rate-rounded)>1e-5:raise DataError('VIDEO_UNSUPPORTED','fps','integer official FPS requires an explicit timing conversion')
            fps_value=rounded
    try:
        fps_value=parse_fps(fps_value)
    except ValueError as error:
        raise DataError('DATA_INVALID','fps','finite positive recorded FPS required') from error
    if fps_value.denominator!=1:raise DataError('VIDEO_UNSUPPORTED','fps','official integer FPS needs an explicit timing conversion')
    fps=int(fps_value)
    camera_ids=set(cameras)
    for camera in cameras:features[chosen[0].media[camera].get('feature_key','observation.images.'+camera)]={'dtype':'video','shape':tuple(chosen[0].media[camera]['shape']),'names':['height','width','channels']}
    if verify_inputs:
        if checkpoint:
            checkpoint()
        verify_inputs()
    ds=create_staging(output,features=features,fps=fps)
    staging = ds.root
    owned = staging.stat()
    try:
        from lerobot.datasets.compute_stats import compute_episode_stats
        from lerobot.datasets.utils import write_info
        from .quality import initial_positions
        from .validation import saturation_for_export
        videos={camera:{} for camera in cameras}
        for index,(source_catalog,ep) in enumerate(pairs):
            if checkpoint:checkpoint()
            origin=episode_origin(ep,origins)
            stop=ep.num_frames if ep.stop is None else ep.stop;nframes=stop-ep.start
            if (mix is None and set(ep.media) != camera_ids) or not camera_ids <= ep.media.keys():raise DataError('DATA_INVALID','cameras','mixed camera contracts')
            if any(parse_fps(info['fps'])!=fps or list(info['shape'])!=list(chosen[0].media[camera]['shape']) for camera,info in ep.media.items() if camera in camera_ids):raise DataError('DATA_INVALID','video','mixed camera FPS/shape')
            if ep.format=='isaac_hdf5':
                with episode_group(ep) as group:
                    payload={key:read_array(ep,name,group=group) for key,name in mapping.items()}
                    source_time=read_array(ep,'obs/timestamp',group=group).reshape(-1)
                    initial_objects=initial_positions(source_catalog,ep,group=group)
                    saturation=_expert_saturation(ep) or saturation_for_export(ep,group=group)
                source_frames=np.arange(ep.start,stop)
                source_ids=np.array([origin['episode_id']]*nframes);dataset_ids=np.array([origin['dataset_id']]*nframes);episode_uids=np.array([origin['uid']]*nframes)
            elif ep.format=='lerobot':
                initial_objects=initial_positions(source_catalog,ep)
                saturation=_expert_saturation(ep) or saturation_for_export(ep)
                original=official[ep.source_root];offset=ep.metadata['dataset_from_index'];data=original.hf_dataset.with_format(None)[offset+ep.start:offset+stop]
                payload={key:np.asarray(data[name],dtype=features[key]['dtype']) for key,name in mapping.items()}
                source_frames=np.asarray(data.get('source.frame_index',np.arange(ep.start,stop)),dtype=np.int64)
                source_time=np.asarray(data.get('source.timestamp',data['timestamp']),dtype=np.float64)
                source_ids=np.asarray(data.get('source.episode_id',[origin['episode_id']]*nframes));dataset_ids=np.asarray(data.get('source.dataset_id',[origin['dataset_id']]*nframes));episode_uids=np.asarray(data.get('source.episode_uid',[origin['uid']]*nframes))
            else:raise DataError('DATA_INVALID','format','mixed unsupported data formats')
            if source_time.shape!=(nframes,) or not np.isfinite(source_time).all():raise DataError('DATA_INVALID','source.timestamp','Finite original frame timestamps required')
            if source_frames.shape!=(nframes,) or source_frames.dtype.kind not in 'iu' or np.any(source_frames<0):raise DataError('DATA_INVALID','source.frame_index','Nonnegative integer original frame indices required')
            # Preserve original v8 converter clock validation, without resampling.
            if nframes>1 and (np.any(np.diff(source_frames)<=0) or not np.allclose(np.diff(source_time),1/fps,rtol=0,atol=.2/fps)):
                raise DataError('DATA_INVALID','source.timestamp','Original frame clock differs from recorded FPS')
            if merged:
                payload={key:value.astype(features[key]['dtype']) for key,value in payload.items()}
            for key,value in payload.items():
                if features[key]['dtype']!='string' and (value.dtype.name!=features[key]['dtype'] or (value.shape!=(nframes,*features[key]['shape']) and not (features[key]['shape'] in ((1,),[1]) and value.shape==(nframes,)))):raise DataError('DATA_INVALID',key,'mixed dtype/shape or phase contract')
                if value.dtype.kind in 'fiu' and not np.isfinite(value).all():raise DataError('DATA_INVALID',key,'Nonfinite numeric feature')
            payload.update({'source.episode_id':source_ids,'source.dataset_id':dataset_ids,'source.episode_uid':episode_uids,'source.frame_index':source_frames,
                'source.timestamp':source_time,'timestamp':np.arange(nframes,dtype=np.float64)/fps,
                'frame_index':np.arange(nframes),'index':np.arange(ds.meta.total_frames,ds.meta.total_frames+nframes),'episode_index':np.full(nframes,index)})
            task_text=labels[index]
            if task_text is None:
                lookup = {int(i): text for text, i in original.meta.tasks.task_index.items()}
                frame_tasks = [lookup.get(i) for i in data['task_index']]
                tasks = list(dict.fromkeys(frame_tasks))
                if any(not text or text not in ep.metadata['official_episode_metadata']['tasks'] for text in tasks):
                    raise DataError('DATA_INVALID', 'task_index', 'Task index differs from recorded episode tasks')
            else:
                tasks, frame_tasks = [task_text], [task_text] * nframes
            ds.meta.save_episode_tasks(tasks)
            indices = {text: ds.meta.get_task_index(text) for text in tasks}
            payload['task_index'] = np.asarray([indices[text] for text in frame_tasks], dtype=np.int64)
            numeric_features={key:value for key,value in ds.features.items() if value['dtype']!='video'}
            stats=compute_episode_stats(payload,numeric_features)
            ep_meta=ds._save_episode_data(payload)  # Pinned official Parquet/shard writer.
            for camera in cameras:
                info=ep.media[camera];key=info.get('feature_key','observation.images.'+camera);cache=videos[camera];source_path=str(Path(info['path']).resolve())
                if source_path not in cache:
                    number=len(cache);chunk,file=divmod(number,ds.meta.chunks_size)
                    target=ds.root/ds.meta.video_path.format(video_key=key,chunk_index=chunk,file_index=file)
                    share_file(source_path,target,independent=independent);cache[source_path]=(chunk,file)
                chunk,file=cache[source_path];first,last,video_stats=_video_window(info,ep.start,stop,checkpoint=checkpoint)
                stats[key]=video_stats
                ep_meta.update({f'videos/{key}/chunk_index':chunk,f'videos/{key}/file_index':file,
                                f'videos/{key}/from_timestamp':first,f'videos/{key}/to_timestamp':last})
                if index==0:ds.meta.info['features'][key]['info'] = _video_info(target)
            output_id=origin['uid'] if merged else ep.episode_id
            if (mix is not None or (merged and id(ep) in verified)
                    or (ep.format == 'isaac_hdf5' and ep.metadata.get('lineage_stage') == 'expert_corrections')):
                output_id = f'{output_id}:{source_frames[0]}-{source_frames[-1]+1}'
            ep_meta.update({'workbench/source_episode_id':output_id,'workbench/source_original_episode_id':str(source_ids[0]),'workbench/source_dataset_id':str(dataset_ids[0]),'workbench/source_episode_uid':str(episode_uids[0]),'workbench/source_engine':origin.get('engine') or '', 'workbench/source_split':_split_name(source_catalog,ep) or '', 'workbench/source_start':int(source_frames[0]),'workbench/source_stop':int(source_frames[-1])+1})
            ep_meta['workbench/initial_objects_json']=json.dumps(initial_objects,allow_nan=False)
            ep_meta['workbench/task_objects_json']=json.dumps(ep.metadata.get('task_objects',task_object_ids(source_catalog.execution)))
            ep_meta['workbench/source_lineage_json'] = json.dumps(ep.metadata.get('source_lineage'), allow_nan=False)
            ep_meta['workbench/joint_correction_json'] = json.dumps(recorded_joint_correction(source_catalog, ep), allow_nan=False)
            ep_meta['workbench/lineage_stage'] = ep.metadata.get('lineage_stage') or source_catalog.execution.get('stage') or ''
            ep_meta['workbench/source_session_id'] = ep.metadata.get('source_session_id') or ep.metadata.get('session_id') or ''
            ep_meta['workbench/saturation_json'] = json.dumps(saturation, allow_nan=False)
            ds.meta.save_episode(index,nframes,tasks,stats,ep_meta)
            if checkpoint:checkpoint()
        write_info(ds.meta.info,ds.root)
        atomic_json(ds.root/'workbench.json',{'schema_version':1,'dataset_id':uuid.uuid4().hex,'source_identity':asdict(catalog.identity),'split':split,
            'execution':catalog.execution if not merged else {'stage':'learning_dataset','domains':[cat.execution.get('engine','unknown') for cat in catalogs],
                'task_objects':list(dict.fromkeys(name for cat in catalogs for name in task_object_ids(cat.execution)))},'feature_map':mapping,'control_contract':contract,
            'source_identities':[asdict(cat.identity) for cat in catalogs],'merged':merged,
            **({'mix': {'recipe': mix, 'plan': mix_plan}} if mix is not None else
               _feedback_record(_feedback_plan(catalogs, pairs=pairs, origins=origins))),
            'source_locations':[{'identity':asdict(cat.identity),'path':os.path.relpath(cat.root,ds.root)} for cat in catalogs],
            'semantics':{'observation':'recorded measured model rad' if contract else 'unverified explicit projection','action':'recorded joint target, not separately measured applied telemetry' if contract else 'unverified explicit projection','timestamp':'official relative clock; original in source.timestamp'},'independent':independent})
        return publish(ds,output,checkpoint=checkpoint,before_publish=verify_inputs)
    finally:
        _finish_staging(ds, owned)


class _ConversionCancelled(Exception):
    """Only an explicit owned R03 Cancel produces a cancelled Stage result."""


def run(plan: 'PreparedRun', *, events: Callable[[dict],None], commands: Callable[[],Iterable[dict]]) -> 'StageResult':
    """Recipe/R03 entry to the existing atomic materialization and Merge APIs."""
    from ..recipe import _plain
    from ..run import StageResult
    def checkpoint():
        for command in commands():
            if command['kind']=='cancel':
                raise _ConversionCancelled(command['command_id'])
    task=plan.effective_settings['execution'].get('task_instruction')
    try:
        checkpoint()
        if plan.stage=='merge':
            output=merge(plan.catalogs['datasets'],plan.output_path,task=task,checkpoint=checkpoint)
        else:
            mapping=_plain(plan.input_documents.get('feature_mapping'))
            output=materialize(plan.catalogs['dataset'],plan.output_path,feature_map=mapping,task=task,checkpoint=checkpoint)
    except _ConversionCancelled as cancelled:
        # materialize's finally has closed the official writers before this ACK.
        events({'kind':'command_ack','payload':{'command_id':cancelled.args[0],'status':'completed'}})
        return StageResult('cancelled',(),0,{})
    return StageResult('completed',(str(output),),0,{'official_dataset':str(output)})


def _rgb_shape(shape, names=None):
    if not isinstance(shape, (list, tuple)) or len(shape) != 3:
        return None
    if shape[-1] == 3:
        return list(shape)
    if shape[0] == 3 and (not names or str(names[0]).lower() in ('c', 'channel', 'channels')):
        return [shape[1], shape[2], 3]
    return None


def compare_external_schema(metadata, sample, *, target_views=('side', 'wrist')) -> dict:
    """Compare observed local evidence with the SO-101 policy input contract."""
    from .recording import policy_joint_contract

    target_views = tuple(target_views)
    if len(set(target_views)) != len(target_views) or set(target_views) not in ({'side'}, {'side', 'wrist'}):
        raise ValueError('Target views must be side or side,wrist')
    expected = policy_joint_contract()
    report = dict(schema_version=1, kind='external_dataset_audit', scope='first_episode_sample',
                  target_contract={**expected, 'fps': 30, 'cameras': {
                      name: dict(shape=[480, 640, 3], color='rgb') for name in target_views}},
                  observed={key: metadata.get(key) for key in ('robot_type', 'fps', 'license')},
                  required_adapters=[], unknowns=[], findings=[])
    observed = report['observed']
    observed.update(version=metadata.get('codebase_version'), task=sample.get('task'))
    if observed['license'] is None:
        report['unknowns'].append('license')
    if not observed['task']:
        report['unknowns'].append('language_task')

    def finding(code, field, *, incompatible=False, evidence=None):
        report['findings'].append(dict(code=code, field=field, severity='ERROR' if incompatible else 'WARN',
                                       evidence=evidence))
        if not incompatible and code not in report['required_adapters']:
            report['required_adapters'].append(code)

    if metadata.get('codebase_version') != 'v3.0':
        finding('unsupported_format', 'codebase_version', incompatible=True)
    else:
        features = metadata.get('features', {})
        if not isinstance(features, dict) or any(not isinstance(value, dict) for value in features.values()):
            finding('invalid_metadata', 'features', incompatible=True)
            features = {}
        eef = [key for key in features if any(token in key.lower() for token in ('eef', 'ee_pose', 'end_effector'))]
        observed['eef_fields'] = eef
        saved = metadata.get('control_contract')
        contract = saved if isinstance(saved, dict) else {}
        observed['joint_order'] = contract.get('joint_order')
        robot = str(observed['robot_type']).lower().replace('-', '').replace('_', '')
        if observed['robot_type'] and robot not in ('so101', 'so101follower', 'so101wristcam'):
            finding('different_embodiment', 'robot_type',
                    incompatible=not bool(contract.get('joint_order')))
        if observed['fps'] != 30:
            invalid_fps = type(observed['fps']) not in (float, int) or not (
                np.isfinite(observed['fps']) and observed['fps'] > 0)
            if invalid_fps:
                observed['fps'] = None
            finding('invalid_fps' if invalid_fps else 'resample_to_30fps', 'fps', incompatible=invalid_fps)
        for key, role in (('observation.state', 'observation'), ('action', 'action')):
            feature = features.get(key, {})
            try:
                rows = np.asarray(sample.get('values', {}).get(key), dtype=float)
            except (ValueError, TypeError):
                rows = np.array([])
            valid = rows.ndim == 2 and rows.size > 0 and np.isfinite(rows).all()
            axes = feature.get('names') or contract.get('joint_order')
            semantic = contract.get(role)
            semantic = semantic if isinstance(semantic, dict) else {}
            units = semantic.get('units') or feature.get('units') or feature.get('unit')
            if isinstance(units, str):
                units = [units] * 6
            meaning = semantic.get('meaning') or feature.get('meaning') or feature.get('representation')
            if isinstance(units, (list, tuple)):
                units = [{'radian': 'rad', 'radians': 'rad', 'deg': 'degree', 'degrees': 'degree'}.get(
                    str(unit).lower(), str(unit).lower()) for unit in units]
            observed[key] = dict(shape=feature.get('shape'), dtype=feature.get('dtype'), names=axes,
                                 units=units, meaning=meaning, range=[float(rows.min()), float(rows.max())] if valid else None,
                                 unit_hint=('angular_scale_unconfirmed' if valid and abs(rows).max() <= 2*np.pi
                                            else 'check_units_and_joint_limits' if valid else None))
            if not valid or feature.get('shape') != [6] or rows.shape[1] != 6:
                finding('joint_vector_unavailable', key, incompatible=True)
                continue
            if feature.get('dtype') not in ('float32', 'float64'):
                finding('convert_numeric_dtype', key)
            if axes != expected['joint_order']:
                if isinstance(axes, list) and all(isinstance(axis, str) for axis in axes) and set(axes) == set(expected['joint_order']):
                    finding('reorder_joints', key)
                else:
                    finding('confirm_joint_mapping', key)
                    report['unknowns'].append(f'{key}.joint_order')
            if contract.get('joint_order') is not None and feature.get('names') not in (None, contract['joint_order']):
                finding('conflicting_joint_metadata', key, incompatible=True)
            if units != ['rad'] * 6:
                if units == ['degree'] * 6 or (isinstance(units, list) and len(units) == 6
                                              and set(units) <= {'rad', 'degree'}):
                    finding('convert_degrees_to_radians', key)
                else:
                    finding('confirm_model_radian_units', key)
                    report['unknowns'].append(f'{key}.units')
            if meaning != expected[role]['meaning']:
                if isinstance(meaning, str) and any(token in meaning.lower() for token in ('eef', 'end_effector')):
                    finding('eef_to_joint_mapping_unavailable', key, incompatible=True)
                elif isinstance(meaning, str) and 'delta' in meaning.lower():
                    finding('convert_delta_to_absolute_joints', key)
                else:
                    finding('confirm_joint_representation', key)
                    report['unknowns'].append(f'{key}.meaning')
        cameras = {key: feature for key, feature in features.items() if feature.get('dtype') in ('video', 'image')}
        actual_cameras = sample.get('cameras', {})
        observed['cameras'] = {}
        for key, feature in cameras.items():
            actual = actual_cameras.get(key, {})
            shape = _rgb_shape(feature.get('shape'), feature.get('names'))
            video_info = feature.get('info') or {}
            rate = video_info.get('video.fps', observed['fps'])
            observed['cameras'][key] = dict(shape=shape, sampled_shape=actual.get('shape'), fps=rate,
                                             sampled_fps=actual.get('fps'), error=actual.get('error'))
            if actual.get('error') or shape is None or actual.get('shape') != shape:
                finding('camera_sample_unavailable_or_invalid', key, incompatible=True, evidence=actual.get('error'))
            elif shape != [480, 640, 3]:
                finding('resize_rgb', key)
            if rate != 30 or actual.get('fps') not in (None, 30):
                finding('resample_camera', key)
            if actual.get('fps') is not None and rate != actual['fps']:
                finding('camera_fps_metadata_differs', key)
        missing = [name for name in target_views if f'observation.images.{name}' not in cameras]
        extras = [key for key in cameras if key not in {f'observation.images.{name}' for name in target_views}]
        if missing:
            if len(cameras) < len(target_views):
                finding('required_camera_view_unavailable', 'cameras', incompatible=True, evidence=missing)
            else:
                finding('map_camera_keys', 'cameras', evidence=missing)
        if extras and not missing:
            finding('project_camera_subset', 'cameras', evidence=extras)
    report['grade'] = ('INCOMPATIBLE' if any(item['severity'] == 'ERROR' for item in report['findings'])
                       else 'ADAPTER_REQUIRED' if report['required_adapters'] else 'COMPATIBLE')
    report['summary'] = dict(grade=report['grade'], adapters=len(report['required_adapters']))
    return report


def local_artifact_file(root, relative):
    """Allow a file inside the artifact or a snapshot link to its own repository's blob."""
    relative = Path(relative)
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError(f'Artifact path outside dataset: {relative}')
    path = root / relative
    resolved = path.resolve()
    if path.is_file():
        if resolved.is_relative_to(root):
            return resolved
        blobs = root.parent.parent / 'blobs'
        if (path.is_symlink() and root.parent.name == 'snapshots' and len(root.name) == 40
                and all(c in '0123456789abcdef' for c in root.name)
                and root.parent.parent.name.startswith(('datasets--', 'models--'))
                and resolved.parent == blobs and not blobs.is_symlink()):
            return resolved
    raise ValueError(f'Artifact symlink or file missing or outside dataset: {relative}')


def check_artifact_links(root):
    """Validate every link, even when the reader samples just the first episode."""
    for path in root.rglob('*'):
        if path.is_symlink():
            local_artifact_file(root, path.relative_to(root))


def _external_sample(root, info):
    import io
    from PIL import Image
    import pyarrow.parquet as pq

    def local(relative):
        return local_artifact_file(root, relative)

    files = sorted((root / 'meta/episodes').glob('*/*.parquet'))
    if not files:
        raise ValueError('Local episode metadata missing')
    ep = next(pq.ParquetFile(local(files[0].relative_to(root))).iter_batches(batch_size=1)).to_pylist()[0]
    relative = info['data_path'].format(chunk_index=ep['data/chunk_index'], file_index=ep['data/file_index'])
    features = info['features']
    image_keys = [key for key, feature in features.items() if feature.get('dtype') == 'image']
    columns = ('episode_index', 'frame_index', 'observation.state', 'action', *image_keys)
    parquet = pq.ParquetFile(local(relative))
    rows = []
    for batch in parquet.iter_batches(batch_size=128, columns=[key for key in columns if key in parquet.schema_arrow.names]):
        rows.extend(row for row in batch.to_pylist() if row.get('episode_index') == ep['episode_index'])
        if len(rows) >= 32:
            break
    rows = rows[:32]
    if not rows or rows[0].get('frame_index') != 0:
        raise ValueError('First episode rows missing or out of sequence')
    cameras = {}
    sources = ['meta/info.json', str(files[0].relative_to(root)), relative]
    for key, feature in features.items():
        try:
            if feature.get('dtype') == 'video':
                prefix = f'videos/{key}/'
                video = info['video_path'].format(video_key=key, chunk_index=ep[prefix + 'chunk_index'],
                                                  file_index=ep[prefix + 'file_index'])
                path = local(video)
                with av.open(str(path)) as container:
                    stream = container.streams.video[0]
                    start = float(ep[prefix + 'from_timestamp'])
                    fps = float(stream.average_rate)
                    container.seek(int(start / float(stream.time_base)), stream=stream, backward=True)
                    frame = next(frame for frame in container.decode(video=0)
                                 if frame.time is not None and frame.time >= start - .5/fps)
                    if abs(frame.time - start) > .5/fps:
                        raise ValueError('First episode frame is outside its declared PTS')
                    cameras[key] = dict(shape=list(frame.to_ndarray(format='rgb24').shape), fps=fps)
                sources.append(video)
            elif feature.get('dtype') == 'image':
                item = rows[0][key]
                with Image.open(io.BytesIO(item['bytes']) if item.get('bytes') else local(item['path'])) as im:
                    if im.mode != 'RGB':
                        raise ValueError(f'Expected RGB image, found {im.mode}')
                    cameras[key] = dict(shape=[im.height, im.width, 3], fps=None)
        except (ValueError, KeyError, OSError, IndexError, TypeError, StopIteration, ZeroDivisionError) as error:
            cameras[key] = {'error': str(error) or 'Missing first camera frame'}
    tasks = ep.get('tasks')
    task = (next((value for value in tasks if isinstance(value, str) and value.strip()), None)
            if isinstance(tasks, list) else None)
    return dict(values={key: [row.get(key) for row in rows] for key in ('observation.state', 'action')},
                cameras=cameras, task=task, frames=len(rows), episode_index=ep['episode_index']), sources


def audit_external_dataset(root, *, target_views=('side', 'wrist')) -> dict:
    """Audit local metadata and a first-episode sample without using the Hub."""
    import yaml

    root = Path(root).resolve()
    if _publication_pending(root):
        raise DataError('DATA_INCOMPLETE', str(root), 'Finalize dataset publication before auditing')
    check_artifact_links(root)
    info = read_json(local_artifact_file(root, 'meta/info.json'))
    if not isinstance(info, dict):
        raise DataError('DATA_INVALID', 'meta/info.json', 'Expected metadata object')
    sample, sources = {}, ['meta/info.json']
    license_source = None
    sample_error = None
    if info.get('codebase_version') == 'v3.0':
        provenance = root / 'workbench.json'
        if provenance.is_file() or provenance.is_symlink():
            record = read_json(local_artifact_file(root, 'workbench.json'))
            if isinstance(record, dict) and record.get('control_contract'):
                info['control_contract'] = record['control_contract']
                sources.append('workbench.json')
        try:
            sample, sampled_sources = _external_sample(root, info)
            sources.extend(sampled_sources)
        except (ValueError, KeyError, OSError, TypeError, StopIteration) as error:
            sample_error = str(error) or 'First episode is empty'
    card = root / 'README.md'
    if info.get('license'):
        license_source = 'meta/info.json'
    elif card.is_file() or card.is_symlink():
        with local_artifact_file(root, 'README.md').open(encoding='utf-8') as stream:
            payload = stream.read(65536)
        if payload.startswith('---\n'):
            remaining = payload[4:]
            frontmatter, separator, _ = remaining.partition('\n---')
            try:
                card_meta = yaml.safe_load(frontmatter) if separator else None
            except yaml.YAMLError:
                card_meta = None
            if isinstance(card_meta, dict) and isinstance(card_meta.get('license'), (str, list)):
                info['license'], license_source = card_meta['license'], 'README.md'
    if license_source:
        sources.append(license_source)
    result = compare_external_schema(info, sample, target_views=target_views)
    if sample_error:
        result['findings'].append(dict(code='sample_unreadable', field='first_episode',
                                       severity='ERROR', evidence=sample_error))
    result['observed']['license_source'] = license_source
    return {**result, 'dataset': str(root), 'evidence_sources': list(dict.fromkeys(sources)),
            'sample': {key: sample.get(key) for key in ('episode_index', 'frames')}}


def export_real_eval_episodes(source, output, *, episode_ids, expected_identity, expected_label_version, deep=False):
    """Explicitly promote operator-selected execute episodes. Pin labels until publication."""
    import fcntl
    from .curation import real_eval_export_candidates
    from .native import _inactive

    _pinned()
    root, output = Path(source).resolve(), _new_output(output)
    if root.is_relative_to(output) or output.is_relative_to(root):
        raise ValueError('Select a separate, new output directory')
    if not episode_ids or len(set(episode_ids)) != len(episode_ids):
        raise ValueError('Choose distinct execute episodes')
    with _inactive(root):
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            candidates = real_eval_export_candidates(root)
            if (candidates['identity'] != expected_identity or type(expected_label_version) is not int
                    or candidates['label_version'] != expected_label_version):
                raise ValueError('Evaluation or labels changed; reload the selection')
            ranges = {row['episode_id']: row['frame_range'] for row in candidates['episodes'] if not row['reason']}
            if not set(episode_ids) <= ranges.keys():
                raise ValueError('Selection includes an ineligible Real Eval episode')
            catalog = load_catalog(root, expected=DatasetIdentity(**expected_identity))
            selected = [(ep, ranges[ep.episode_id]) for ep in catalog.episodes if ep.episode_id in episode_ids]
            return _publish_execute_dataset(catalog, output, selected, expected_label_version, deep=deep)
        finally:
            os.close(fd)


def _publish_execute_dataset(catalog, output, selected, label_version, *, deep):
    from lerobot.datasets.compute_stats import compute_episode_stats
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    from lerobot.datasets.utils import write_info
    from .real_evaluation import recorded_policy_range, rgb_sample
    from .recording import policy_joint_contract
    from .video import AsyncVideoWriter

    views = ('side', 'wrist')
    contract = selected[0][0].metadata['training_promotion']['control_contract']
    if (any(contract.get(k) != v for k, v in policy_joint_contract().items()) or
            contract.get('control_hz') != 30 or set(contract.get('cameras', {})) != set(views)):
        raise ValueError('Validated six-axis, two-camera policy contract required')
    features = {key: dict(dtype='float64', shape=(6,), names=contract['joint_order'])
                for key in ('observation.state', 'action')}
    for key, dtype in (('source.timestamp', 'float64'), ('source.frame_index', 'int64'),
                       ('source.episode_id', 'string'), ('source.dataset_id', 'string'), ('source.episode_uid', 'string')):
        features[key] = dict(dtype=dtype, shape=(1,), names=None)
    for view in views:
        features['observation.images.' + view] = dict(dtype='video', shape=(480, 640, 3),
                                                       names=['height', 'width', 'channels'])
    ds = create_staging(output, features=features, fps=30)
    checks = {}
    owned = ds.root.stat()
    identity = asdict(catalog.identity)
    selections = []
    try:
        for index, (ep, (start, stop)) in enumerate(selected):
            promotion = ep.metadata['training_promotion']
            if promotion['control_contract'] != contract:
                raise ValueError('Selected episodes used different policy contracts')
            frames = stop - start
            task = _task_text(catalog, ep, None, True)
            origin = dict(dataset=identity, episode_id=ep.episode_id)
            uid = f"{identity['dataset_id']}/{ep.episode_id}"
            selections.append(dict(**origin, start=start, stop=stop))
            ds.meta.save_episode_tasks([task])
            with episode_group(ep) as group:
                if recorded_policy_range(group, ep) != (start, stop):
                    raise ValueError('Selected policy frame range changed before export')
                def field(key):
                    return np.asarray(group[key][start:stop])
                state = field('obs/evaluation/policy_observation_rad')
                action = field('obs/evaluation/sent_target_sim_rad')
                encoded = field('obs/evaluation/encoded_follower_target_rad')
                if (not field('obs/evaluation/sent_target_sim_rad_available').all() or
                        any(a.shape != (frames, 6) or not np.isfinite(a).all() for a in (state, action, encoded))):
                    raise ValueError('Incomplete or nonfinite policy-coordinate rows')
                for i in (start, (start + stop) // 2, stop - 1):
                    if not np.array_equal(action[i-start], promotion['delivered_targets'].get(str(i))):
                        raise ValueError('Recorded delivered target changed')
                timestamps = field('obs/timestamp').reshape(-1)
                if not np.isfinite(timestamps).all() or np.any(np.diff(timestamps) <= 0):
                    raise ValueError('Invalid measured episode clock')
            payload = {'observation.state': state, 'action': action,
                       'source.timestamp': timestamps, 'source.frame_index': np.arange(start, stop),
                       'source.episode_id': np.repeat(ep.episode_id, frames),
                       'source.dataset_id': np.repeat(identity['dataset_id'], frames),
                       'source.episode_uid': np.repeat(uid, frames),
                       'timestamp': np.arange(frames) / 30., 'frame_index': np.arange(frames),
                       'index': np.arange(ds.meta.total_frames, ds.meta.total_frames + frames),
                       'episode_index': np.full(frames, index), 'task_index': np.full(frames, ds.meta.get_task_index(task))}
            stats = compute_episode_stats(payload, {k: v for k, v in ds.features.items() if v['dtype'] != 'video'})
            metadata = ds._save_episode_data(payload)
            for view in views:
                key = 'observation.images.' + view
                media = promotion['media'][view]
                source = ep.file.parent / ('policy-' + view + '.mp4')
                if (source.is_symlink() or source.name != media['file'] or media['frames'] != ep.num_frames
                        or set(media['samples']) != {str(i) for i in (start, (start + stop) // 2, stop - 1)}):
                    raise ValueError('Rectified policy video role or count mismatch')
                with av.open(str(source)) as video:
                    stream = video.streams.video[0]
                    if (stream.frames != ep.num_frames or stream.average_rate != 30 or stream.start_time != 0
                            or abs(float(stream.duration * stream.time_base) - ep.num_frames/30) > timestamp_tolerance(stream)):
                        raise ValueError('Rectified policy video frame count or timing mismatch')
                chunk, file = divmod(index, ds.meta.chunks_size)
                dest = ds.root / ds.meta.video_path.format(video_key=key, chunk_index=chunk, file_index=file)
                if start == 0 and stop == ep.num_frames:
                    share_file(source, dest, independent=True)
                else:
                    writer = AsyncVideoWriter(dest, codec='libx264rgb', crf=0)
                    try:
                        with av.open(str(source)) as container:
                            for i, frame in enumerate(container.decode(video=0)):
                                if i >= stop:
                                    break
                                if i >= start:
                                    writer.write(frame.to_ndarray(format='rgb24'))
                        writer.close()
                    finally:
                        if not writer._closed:
                            writer.abort()
                first, last, stats[key] = _video_window(dict(path=dest, fps=30, shape=(480, 640, 3)), 0, frames)
                metadata.update({f'videos/{key}/chunk_index': chunk, f'videos/{key}/file_index': file,
                                 f'videos/{key}/from_timestamp': first, f'videos/{key}/to_timestamp': last})
                for i, sample in media['samples'].items():
                    checks.setdefault(int(payload['index'][0])+int(i)-start, {})[view] = sample
                if index == 0:
                    ds.meta.info['features'][key]['info'] = _video_info(dest)
            metadata.update({'workbench/source_episode_id': ep.episode_id, 'workbench/source_original_episode_id': ep.episode_id,
                             'workbench/source_dataset_id': identity['dataset_id'], 'workbench/source_engine': 'real',
                             'workbench/source_episode_uid': uid,
                             'workbench/source_start': start, 'workbench/source_stop': stop,
                             'workbench/joint_correction_json': json.dumps(recorded_joint_correction(catalog, ep), allow_nan=False),
                             'workbench/source_lineage_json': json.dumps(origin), 'workbench/lineage_stage': 'learning_dataset'})
            ds.meta.save_episode(index, frames, [task], stats, metadata)
        # Weighted means in LeRobot 0.4.1 can round outside even a constant
        # joint's exact range. Preserve the measured extrema and original rows.
        from lerobot.datasets.utils import write_stats
        for key in ('action', 'observation.state', *('observation.images.' + v for v in views)):
            stats = ds.meta.stats[key]
            mean = stats['mean']
            bounded = np.clip(mean, stats['min'], stats['max'])
            if not np.allclose(mean, bounded, rtol=1e-12, atol=1e-15):
                raise ValueError('Inconsistent aggregate training statistics: ' + key)
            stats['mean'] = bounded
        write_stats(ds.meta.stats, ds.root)
        write_info(ds.meta.info, ds.root)
        atomic_json(ds.root / 'workbench.json', dict(schema_version=1, dataset_id=uuid.uuid4().hex,
                    execution=dict(stage='learning_dataset', engine='real'), control_contract=contract,
                    source_identity=identity, source_identities=[identity], source_lineage=selections,
                    **_feedback_record(_feedback_plan([], [identity])),
                    manual_label_version=label_version, source_locations=[dict(identity=identity, path=os.path.relpath(catalog.root, output))],
                    semantics=dict(observation='policy_observation_rad', action='real_to_sim(encoded_follower_target_rad)',
                                   command_kind='policy',
                                   images='rectified policy RGB')))
        ds.finalize()
        # Verify through the same official video decoder used for training before publishing.
        check = LeRobotDataset('workbench/native', root=ds.root, video_backend='pyav')
        if len(check) != sum(stop-start for _, (start, stop) in selected):
            raise ValueError('Official dataset length differs from selected frames')
        for i, views_at_frame in checks.items():
            row = check[i]
            for view in views:
                rgb = row['observation.images.' + view].permute(1, 2, 0).mul(255).round().byte().numpy()
                if rgb_sample(rgb) != views_at_frame[view]:
                    raise ValueError(f'Official decoder RGB mismatch at frame {i} ({view})')
        if deep:
            frame_offset = 0
            for ep, (start, stop) in selected:
                for view in views:
                    with av.open(str(ep.file.parent / ('policy-' + view + '.mp4'))) as source:
                        for i, frame in enumerate(source.decode(video=0)):
                            if i >= stop:
                                break
                            if i >= start:
                                actual = check[frame_offset + i - start]['observation.images.' + view]
                                rgb = actual.permute(1, 2, 0).mul(255).round().byte().numpy()
                                if not np.array_equal(rgb, frame.to_ndarray(format='rgb24')):
                                    raise ValueError(f'Official decoder RGB mismatch at frame {i} ({view})')
                frame_offset += stop - start
        return publish(ds, output)
    finally:
        _finish_staging(ds, owned)
