"""Permanent selections of Native data. No payload copy and no implicit unexclude."""
from contextlib import closing
from dataclasses import asdict,replace
from pathlib import Path
import os
import uuid
from .episode_arrays import episode_chunks as _chunks, field_semantics as _field_semantics
from .io_primitives import DataError, atomic_json, read_json
from .lineage import episode_lineage, episode_origin, require_disjoint_lineage, source_reference
from .native import Catalog, DatasetIdentity, load_catalog, episode_group
from .publication import publication_pending
from .video_io import video_frames as _video_frames

EVALUATION_STAGES = {'simulation_evaluation': 'Sim Eval', 'real_evaluation': 'Real Eval'}


def discover_datasets(workspace):
    """Read published Workspace results through the existing canonical readers.

    Stop at Dataset roots; never descend into payloads, pending segments or
    linked external directories. External/custom locations can still be opened.
    """
    rows=[]
    for category,directory in (('source','source'),('annotation','annotation'),('datagen','datagen'),('lerobot','dataset'),('evaluation','evaluation')):
        base=Path(workspace).resolve()/directory
        if base.is_symlink() or not base.is_dir():continue
        for current,children,_ in os.walk(base,followlinks=False):
            root=Path(current);info=root/'meta/info.json';record=root/'run.json'
            if root.name.endswith('.staging'):children[:]=[];continue
            if not info.is_file()and not record.is_file():
                children[:]=sorted(name for name in children if not name.startswith('.')and name not in('segments','data','videos','meta','preview','media')and not(root/name).is_symlink())
                continue
            children[:]=[]
            row=dict(path=str(root),name=root.name,category=category,episodes=0,frames=0,readable=False,error='',modified_ns=0)
            try:
                row['modified_ns']=(info if info.is_file()else record).stat().st_mtime_ns
                if info.is_file()and publication_pending(root):continue
                if info.is_file():
                    data = read_json(info)
                    row.update(kind='lerobot', category='lerobot', episodes=int(data['total_episodes']),
                               frames=int(data['total_frames']), readable=True)
                else:
                    data = read_json(record)
                    counts = data['summary']
                    row.update(identity={'dataset_id': data['dataset_id']}, kind='native',
                               category=data['execution']['stage'], episodes=int(counts['episodes']),
                               frames=int(counts['frames']), readable=True)
            except FileNotFoundError:
                continue
            except Exception as error:
                row['error']=str(error)
                row['availability']='partial' if getattr(error, 'code', None) == 'DATA_PARTIAL' else 'unreadable'
            rows.append(row)
    return sorted(rows,key=lambda r:(not(r['readable']and r['episodes']),-r['modified_ns'],r['path']))


def save_curation(path, source, **selection):
    path = Path(path).absolute()
    if os.path.lexists(path):
        from ..recipe import output_conflict
        raise DataError('OUTPUT_EXISTS', 'output', output_conflict(path))
    return _publish_curation(path, _curation_document(path, _catalog(source), **selection))


def _curation_document(path,source,*,exclude=(),order=None,frame_ranges=None,splits=None,split_provenance=None,revision=None,flatten=False):
    # Validate against the active Dataset before optionally flattening its storage reference.
    by_id={e.selection_id or e.episode_id:e for e in source.episodes}
    excluded=set(exclude)
    if not excluded<=by_id.keys():raise DataError('CURATION_INVALID','exclude','not present in this revision')
    order=list(by_id) if order is None else list(order)
    if len(set(order))!=len(order) or not set(order)<=by_id.keys():raise DataError('CURATION_INVALID','order','duplicate or not in current revision')
    ranges=frame_ranges or {}
    if not set(ranges)<=set(order):raise DataError('CURATION_INVALID','ranges','range for unselected Episode')
    selections=[]
    for id_ in order:
        if id_ in excluded:continue
        ep=by_id[id_];low=ep.start;high=ep.num_frames if ep.stop is None else ep.stop
        start,stop=ranges.get(id_,(low,high))
        if type(start) is not int or type(stop) is not int or not low<=start<stop<=high:raise DataError('CURATION_INVALID',id_,'range expands parent or is empty')
        selections.append({'selection_id':id_,'episode_id':ep.episode_id,'start':start,'stop':stop})
    if not selections:raise DataError('CURATION_INVALID','selection','empty Dataset')
    ids={row['selection_id'] for row in selections}
    resolved_splits={k:[x for x in v if x in ids] for k,v in (source.splits or {}).items()} if splits is None else {k:list(v) for k,v in splits.items()}
    assigned=[]
    for name,values in resolved_splits.items():
        if name not in ('train','val','test') or not set(values)<=ids or len(set(values))!=len(values):raise DataError('CURATION_INVALID','splits','unknown split/selection or duplicate')
        assigned.extend(values)
    if len(assigned)!=len(set(assigned)):raise DataError('CURATION_INVALID','splits','membership overlaps')
    _split_origins(tuple(by_id[id_] for id_ in ids),resolved_splits)
    _check_lineage_assignments(source, resolved_splits, ids)
    document={'kind':'curated_native','schema_version':1,'view_id':uuid.uuid4().hex,
        'source':{'path':os.path.relpath(source.root,path.parent),'identity':asdict(source.identity)},
        'selections':selections,'splits':resolved_splits}
    if revision is not None:document['revision']=dict(revision)
    if split_provenance is not None:
        if not isinstance(split_provenance,dict) or split_provenance.get('splits')!=resolved_splits or split_provenance.get('selection_identity')!=asdict(source.identity):raise DataError('CURATION_INVALID','split_provenance','Generated allocation must match exact source and membership')
        _check_split_provenance(split_provenance)
        document['split_provenance']=split_provenance
    elif splits is None and (source.metadata or {}).get('split_provenance') is not None:
        document['split_provenance']=source.metadata['split_provenance']
    else:document['split_provenance']={'rule':'explicit_episode_membership','seed':None}
    if (source.metadata or {}).get('resolved_relocations'):
        document['relocations']={os.path.relpath(old,path.parent):os.path.relpath(new,path.parent) for old,new in source.metadata['resolved_relocations'].items()}
    if flatten:
        original=source
        while original.kind=='curated':original=_parent(original)
        document['source']={'path':os.path.relpath(original.root,path.parent),'identity':asdict(original.identity)}
        if split_provenance is not None and original.identity != source.identity:
            document['split_provenance'] = {
                **split_provenance, 'selection_identity': asdict(original.identity),
                'allocation_input_identity': asdict(source.identity),
            }
    document['coordinates'] = _coordinates(source)
    if source.kind == 'native' or flatten and original.kind == 'native':
        document['segments'] = sorted({by_id[item].file.parent.name for item in ids})
    return document


def _coordinates(catalog):
    return {key: catalog.execution[key] for key in ('robot_model', 'recording', 'execution_basis')
            if key in catalog.execution} or (catalog.metadata or {}).get('control_contract')


def _publish_curation(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    from ..results import _move
    staged = path.with_name(f'.{uuid.uuid4().hex}.staging')
    atomic_json(staged, document, exclusive=True)
    owned = staged.stat()
    try:
        catalog = load_curation(staged)
        if not os.path.samestat(staged.lstat(), owned):
            raise DataError('CURATION_INVALID', str(path), '선택본 임시 파일이 바뀌었습니다.')
        _move(staged, path)
        return replace(catalog, root=path)
    finally:
        if staged.exists() and os.path.samestat(staged.lstat(), owned):
            staged.unlink()


def load_curation(path,*,expected=None,relocations=None,_seen=None):
    path=Path(path).resolve();seen=set(_seen or ())
    if path in seen:raise DataError('CURATION_INVALID',str(path),'reference cycle')
    seen.add(path);document=read_json(path)
    if not isinstance(document,dict) or document.get('kind')!='curated_native' or document.get('schema_version')!=1:raise DataError('SCHEMA_UNSUPPORTED',str(path),'curated Native Metadata required')
    if (not isinstance(document.get('source'),dict) or not isinstance(document['source'].get('path'),str)
        or not isinstance(document['source'].get('identity'),dict) or set(document['source']['identity'])!={'dataset_id'}
        or not isinstance(document.get('view_id'),str) or not document['view_id']
        or not isinstance(document.get('selections'),list) or not document['selections']
        or not isinstance(document.get('splits'),dict)):
        raise DataError('CURATION_INVALID',str(path),'Invalid saved source/identity/selection/split structure')
    saved=document.get('relocations',{})
    if not isinstance(saved,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in saved.items()):raise DataError('CURATION_INVALID','relocations','Explicit path mapping required')
    resolved={str((path.parent/old).resolve()):str((path.parent/new).resolve()) for old,new in saved.items()}
    resolved.update(relocations or {})
    source=(path.parent/document['source']['path']).resolve()
    source=Path(resolved.get(str(source),source)).resolve()
    identity=DatasetIdentity(**document['source']['identity'])
    if not source.exists():
        raise DataError('CURATION_SOURCE_MISSING', 'source', f'원본 누락 · {source}')
    try:
        if source.is_file():
            parent = load_curation(source, expected=identity, relocations=resolved, _seen=seen)
        else:
            ids = {row.get('episode_id') for row in document['selections'] if isinstance(row, dict)}
            parent = load_catalog(source, expected=identity, segments=document.get('segments'), episode_ids=ids)
        if document.get('coordinates') != _coordinates(parent):
            raise DataError('CURATION_SOURCE_INVALID', str(source), '원본 좌표 계약이 변경되었습니다.')
    except (OSError, ValueError) as exc:
        if getattr(exc, 'code', None) == 'CURATION_SOURCE_MISSING':
            raise
        if getattr(exc, 'code', None) in ('DATA_MISSING', 'DATA_PARTIAL'):
            raise DataError('CURATION_SOURCE_MISSING', 'source', f'원본 누락 · {source} · {exc}') from exc
        raise DataError('CURATION_SOURCE_INVALID', str(source),
                        'source moved/deleted/changed; explicit identity-checked relocation required') from exc
    by_id={e.selection_id or e.episode_id:e for e in parent.episodes};episodes=[];selected=set()
    for row in document['selections']:
        if not isinstance(row,dict) or set(row)!={'selection_id','episode_id','start','stop'} or not isinstance(row['selection_id'],str):raise DataError('CURATION_INVALID','selections','Invalid saved selection row')
        id_=row['selection_id']
        if id_ in selected or id_ not in by_id:raise DataError('CURATION_INVALID',id_,'duplicate/absent parent selection')
        ep=by_id[id_];start=row['start'];stop=row['stop'];high=ep.num_frames if ep.stop is None else ep.stop
        if ep.episode_id!=row['episode_id'] or type(start) is not int or type(stop) is not int or not ep.start<=start<stop<=high:raise DataError('CURATION_INVALID',id_,'invalid saved Episode/range')
        selected.add(id_);episodes.append(replace(ep,start=start,stop=stop,selection_id=id_))
    if any(k not in ('train','val','test') or not isinstance(v,list) or any(not isinstance(x,str) for x in v) for k,v in document['splits'].items()):raise DataError('CURATION_INVALID','splits','Unknown split or invalid membership list')
    assigned=[x for values in document['splits'].values() for x in values]
    if len(set(assigned))!=len(assigned) or not set(assigned)<=selected:raise DataError('CURATION_INVALID','splits','overlap/unknown saved membership')
    _split_origins(episodes,document['splits'])
    _check_lineage_assignments(parent, document['splits'], selected)
    current=DatasetIdentity(document['view_id'])
    if expected is not None and current!=expected:raise DataError('INPUT_CHANGED',str(path),'Curation revision changed')
    provenance=document.get('split_provenance')
    if provenance is not None:_check_split_provenance(provenance)
    inherited=(parent.metadata or {}).get('resolved_relocations',{})
    metadata = {'parent_identity': document['source']['identity'], 'source_kind': parent.kind,
                'split_provenance': provenance, 'resolved_relocations': {**inherited, **resolved}}
    # Preserve explicit feedback and the evidence on older Real Eval promotions.
    for key in ('mix', 'source_identity', 'semantics', 'control_contract'):
        if key in (parent.metadata or {}):
            metadata[key] = parent.metadata[key]
    return Catalog(path, current, tuple(episodes), parent.execution, 'curated', document['splits'], metadata, parent)


def select_split(catalog,split=None):
    if split is None:return catalog.episodes
    if not catalog.splits or split not in catalog.splits:raise DataError('CURATION_INVALID','split','explicit saved split required')
    membership=set(catalog.splits[split])
    return tuple(e for e in catalog.episodes if (e.selection_id or e.episode_id) in membership)


def export_native(source,output,*,split=None,segment_episodes=10):
    """Independent full-Episode archive using the official HDF5 writer.

    A trimmed training range is materialized by data.lerobot instead. It is not a
    replay Episode: its new physical initial state was never measured.
    """
    from .native import NativeRun,open_native,load_catalog
    source=_catalog(source)
    episodes=select_split(source,split)
    output=Path(output).absolute()
    if not episodes or type(segment_episodes) is not int or segment_episodes<1:raise DataError('CURATION_INVALID','export','nonempty selection and positive segment size required')
    if any(e.format!='isaac_hdf5' or e.start or e.stop not in (None,e.num_frames) for e in episodes):raise DataError('REPLAY_INITIAL_UNAVAILABLE','selection','full official HDF5 Episodes required; trimmed ranges use explicit LeRobot materialization')
    if any(output.is_relative_to(e.source_root) or e.source_root.is_relative_to(output) for e in episodes):raise DataError('OUTPUT_CONFLICT','output','separate export space required')
    base=load_catalog(episodes[0].source_root)
    with NativeRun(output,{**source.execution,'archive_only':True},metadata={**(base.metadata or {}),'export_source_identity':asdict(source.identity),'independent_export':True}) as run:
        for index,ep in enumerate(episodes):
            if index%segment_episodes==0:segment=run.segment(f'export-{index:08d}')
            handler=open_native(ep)
            try:data=handler.load_episode(ep.key,'cpu')
            finally:handler.close()
            segment.write_episode(data, episode_id=ep.episode_id, media=ep.media, independent_media=True,
                                  metadata=dict(ep.metadata, source_lineage=source_reference(source, ep)))
            if (index+1)%segment_episodes==0 or index==len(episodes)-1:segment.commit()
    return load_catalog(output)


def _catalog(source):
    return source if isinstance(source, Catalog) else load_catalog(source)


def _check_split_provenance(value):
    if not isinstance(value,dict) or not isinstance(value.get('rule'),str) or (value.get('seed') is not None and (type(value['seed']) is not int or value['seed']<0)):raise DataError('CURATION_INVALID','split_provenance','Explicit rule and nonnegative seed or unknown required')


def _parent(catalog):
    return catalog.parent


def _scope(catalog,split,episodes):
    return dict(identity=asdict(catalog.identity),kind=catalog.kind,split=split,range_convention='half_open_original_frames',
                episodes=len(episodes),frames=sum((e.num_frames if e.stop is None else e.stop)-e.start for e in episodes),
                selections=[dict(id=e.selection_id or e.episode_id,start=e.start,stop=e.num_frames if e.stop is None else e.stop) for e in episodes])


def inspect_dataset(source,*,split=None):
    """Small read-only outcomes/lineage; run attempts never masquerade as selected rows."""
    import h5py
    from .native import history,recover_unlocked
    catalog=_catalog(source);episodes=select_split(catalog,split);rows=[];cache={};attempts=[];pending=[];runs=[]
    for ep in episodes:
        success=None;seed=None;metadata=ep.metadata
        if ep.format=='isaac_hdf5':
            with h5py.File(ep.file,'r') as file:
                attrs=file['data/'+ep.key].attrs
                success=bool(attrs['success']) if 'success' in attrs else None;seed=int(attrs['seed']) if 'seed' in attrs else None
        if ep.source_root not in cache:cache[ep.source_root]=load_catalog(ep.source_root)
        base=cache[ep.source_root]
        if base.execution.get('stage') in EVALUATION_STAGES and 'success' in metadata:
            success = metadata['success']
        rows.append(dict(selection_id=ep.selection_id or ep.episode_id,episode_id=ep.episode_id,selection_range=[ep.start,ep.num_frames if ep.stop is None else ep.stop],
            original_frames=ep.num_frames,env_index=metadata.get('env_index'),recorded_success=success,success_scope='original_episode_not_trimmed_task_reassessment',seed=seed,
            category=metadata.get('category') or metadata.get('status'),failure_reason=metadata.get('failure_reason'),
            success_source=metadata.get('success_source'),
            source_identity=asdict(base.identity),source_lineage=metadata.get('source_lineage'),
            historical_source_partition=metadata.get('source_partition',base.execution.get('partition')),
            split=next((name for name,ids in (catalog.splits or {}).items() if (ep.selection_id or ep.episode_id) in ids),None),
            cameras=list(ep.media),format=ep.format))
    # A cancelled/failed run can legitimately contain no completed Episodes.
    base=catalog
    while base.kind=='curated':
        base=_parent(base)
    if base.kind=='native':
        record = read_json(base.root/'run.json')
        final_eval = base.execution.get('stage') in EVALUATION_STAGES and record['closed']
        attempts = history(base.root, require_final=final_eval)
        if not final_eval:
            pending = recover_unlocked(base.root)
        runs=[dict(identity=asdict(base.identity),closed=record['closed'])]
    result = dict(scope=_scope(catalog,split,episodes),selected_frames=_scope(catalog,split,episodes)['frames'],episodes=rows,
                source_attempts=attempts,unresolved_source_intents=pending,attempt_scope='original_native_run' if base.kind=='native' else 'unavailable_in_official_projection',source_runs=runs,
                original_curated_materialized=catalog.kind,parent_identity=(catalog.metadata or {}).get('parent_identity'))
    if base.execution.get('stage') in EVALUATION_STAGES:
        labels = None
        if base.execution['stage'] == 'real_evaluation' and base.kind == 'native':
            from .real_evaluation import manual_score_eligible, read_manual_labels

            sidecar = read_manual_labels(base)
            labels = sidecar['episodes']
            result['manual_label_version'] = sidecar['version']
            eligible = {row['episode_id'] for row in attempts if manual_score_eligible(base.execution, row)}
            for row in rows:
                label = labels.get(row['episode_id'])
                row['manual_label'] = label
                if label and row['episode_id'] in eligible:
                    outcome = label['outcome']
                    row.update(recorded_success=outcome == 'success', success_source='manual_real_evaluation',
                               failure_reason=None if outcome == 'success' else outcome)
        result['evaluation'] = evaluation_summary(base.execution, attempts, labels=labels)
        if 'expert_round' in result['evaluation']:
            for row, ep in zip(rows, episodes):
                row['expert_frames'] = ep.metadata.get('expert_frames', 0)
    return result


def evaluation_summary(execution, attempts, *, labels=None):
    from collections import Counter
    counts = Counter(row['status'] for row in attempts)
    details = [row.get('diagnostics', {}) for row in attempts]
    failures = Counter(detail.get('failure_reason') or detail.get('category') or 'unknown'
                       for row, detail in zip(attempts, details) if row['status'] in ('failure', 'ik_failure'))
    stage = execution['stage']
    denominator = len(attempts) if stage == 'simulation_evaluation' else 0
    result = {
        'stage': stage, 'attempts': len(attempts), 'successes': counts['success'],
        'failures': counts['failure'] + counts['ik_failure'], 'unscored': counts['unscored'],
        'cancelled': counts['cancelled'], 'failure_reasons': dict(failures),
        'success_rate': counts['success'] / denominator if denominator else None,
        'unrecorded_attempts': sum(row.get('episode_id') is None for row in attempts),
        'engine': execution.get('engine'),
        'scene_identity': execution.get('scene_identity'),
        'policy_checkpoint': next((d['policy_checkpoint'] for d in details if d.get('policy_checkpoint')), execution.get('policy_checkpoint')),
        'policy_checkpoint_step': execution.get('policy_checkpoint_step'),
        'policy_type': next((d['policy_type'] for d in details if d.get('policy_type')), execution.get('policy_type')),
    }

    if stage == 'simulation_evaluation' and 'expert_round' not in execution:
        measured = [detail['picked_and_placed'] for row, detail in zip(attempts, details)
                    if row['status'] in ('success', 'failure') and row.get('episode_id')
                    and type(detail.get('picked_and_placed')) is bool]
        result['pick_release'] = dict(successes=sum(measured), measured=len(measured),
                                      unknown=len(attempts) - len(measured),
                                      success_rate=sum(measured) / len(measured) if measured else None)
    if stage == 'simulation_evaluation' and 'expert_round' in execution:
        # A terminal task result describes the mixed controller, never the policy alone.
        result.update(expert_round=execution['expert_round'], success_rate=None,
                      expert_frames=sum(detail.get('expert_frames', 0)
                                        for row, detail in zip(attempts, details)
                                        if row.get('episode_id') and row['status'] in ('success', 'failure')))
    if stage == 'real_evaluation':
        from .real_evaluation import manual_score_eligible

        eligible = [row for row in attempts if manual_score_eligible(execution, row)]
        outcomes = Counter((labels or {}).get(row.get('episode_id'), {}).get('outcome') for row in eligible)
        unscored = outcomes.pop(None, 0)
        scored = sum(outcomes.values())
        successes = outcomes.pop('success', 0)
        result['manual'] = dict(scored=scored, successes=successes, unscored=unscored,
                                failure_reasons=dict(outcomes), success_rate=successes / scored if scored else None)
    return result


def expert_intervals(episode, attempt, expert_round):
    """Return disjoint, applied operator ranges on the original pre-step clock."""
    import numpy as np
    from scene_contract.joint_targets import checked_target
    from .validation import _intervals

    report = attempt.get('diagnostics', {})
    if (attempt.get('status') not in ('success', 'failure')
            or report.get('category') not in ('task_success', 'task_failure', 'max_steps')):
        return []
    count = episode.num_frames

    def invalid(field):
        raise DataError('EXPERT_INVALID', field, f'{episode.episode_id} · 전문가 교정 기록과 실제 적용 증거가 다릅니다.')

    with episode_group(episode) as group:
        def read(field, width=1):
            if field not in group:
                invalid(field)
            array = group[field][()]
            if (array.shape != (count, width) and not (width == 1 and array.shape == (count,))
                    or array.dtype.kind not in 'biuf' or not np.isfinite(array).all()):
                invalid(field)
            return array.reshape(-1) if width == 1 else array

        active = read('expert/active')
        if active.dtype.kind not in 'biu' or not np.isin(active, (0, 1)).all():
            invalid('expert/active')
        for record in (report, episode.metadata):
            if (record.get('expert_round') != expert_round or record.get('steps') != count
                    or record.get('expert_frames') != int(active.sum())):
                invalid('expert_frames')
        indices = read('expert/frame_index')
        if indices.dtype.kind not in 'iu' or not np.array_equal(indices, np.arange(count)):
            invalid('expert/frame_index')
        for field in ('obs/timestamp', 'action_timestamp', 'obs/camera_timestamps/side',
                      'obs/camera_timestamps/wrist'):
            if not np.array_equal(read(field), indices / 30):
                invalid(field)
        read('obs/policy/joint_pos', 6)
        original = read('expert/policy_target_rad', 6)
        requested = read('expert/requested_rad', 6)
        commands = read('commands/requested_joint_rad', 6)
        targets = read('joint_targets', 6)
        applied = read('commands/applied_joint_rad', 6)
        mask = read('commands/saturation_mask', 6)
        delta = read('commands/saturation_delta_rad', 6)
        if (not np.array_equal(targets, applied) or not np.array_equal(requested, commands)
                or not np.array_equal(requested[active == 0], original[active == 0])):
            invalid('expert_controls')
        clips = []
        for start, stop in _intervals(active.astype(bool)):
            events = []
            for index in range(start, stop):
                diagnostics = {}
                expected = checked_target(requested[index], limits=report.get('expert_limits_rad'),
                                          applied_dtype=targets.dtype, diagnostics=diagnostics)
                if not (np.array_equal(commands[index], requested[index])
                        and np.array_equal(expected, targets[index]) and np.array_equal(expected, applied[index])
                        and np.array_equal(mask[index], diagnostics['saturation_mask'])
                        and np.array_equal(delta[index], diagnostics['delta_rad'])):
                    invalid(f'joint_targets[{index}]')
                if mask[index].any():
                    events.append(dict(frame=index, requested_rad=requested[index].tolist(),
                                       applied_rad=expected.tolist(), mask=diagnostics['saturation_mask']))
            clips.append((start, stop, events))
        return clips


def filter_episodes(source,*,recorded_success=None,category=None,split=None):
    if recorded_success is not None and type(recorded_success) is not bool:raise DataError('CURATION_INVALID','recorded_success','bool or None required')
    return tuple(row['selection_id'] for row in inspect_dataset(source,split=split)['episodes']
                 if (recorded_success is None or row['recorded_success'] is recorded_success) and
                 (category is None or category in (row['category'], row['failure_reason'])))


def _numeric(values,name):
    import numpy as np
    array=np.asarray(values)
    if array.dtype.kind not in 'biuf' or array.ndim not in (1,2,3) or not np.isfinite(array).all():raise DataError('CURATION_INVALID',name,'Finite scalar/vector or contact-matrix rows required')
    return array.reshape(len(array),-1)


def _split_origins(episodes,splits):
    """Reject known duplicate original Episode across roles; no guessed global dedup."""
    cache={};owners={}
    for ep in episodes:
        role=next((name for name,ids in splits.items() if (ep.selection_id or ep.episode_id) in ids),None)
        if role is None:continue
        key = episode_origin(ep, cache)['uid']
        if key in owners and owners[key] != role:
            raise DataError('CURATION_INVALID','splits','Known original Episode overlaps train/val/test roles')
        owners[key] = role


def _source_ancestry(catalog, episodes):

    cache = {}
    return {ep.selection_id or ep.episode_id: episode_lineage(ep, catalog.execution.get('stage'), episode_origin(ep, cache))
            for ep in episodes}


def _check_lineage_assignments(catalog, splits, selected):
    assignments = {id_: role for role, values in splits.items() for id_ in values}
    for role, members in (catalog.splits or {}).items():
        if any(assignments.get(id_) != role for id_ in members if id_ in selected):
            raise DataError('CURATION_INVALID', 'splits', 'Selected episodes must retain their saved split')
    if sum(bool(values) for values in splits.values()) < 2:
        return

    episodes = [ep for ep in catalog.episodes if (ep.selection_id or ep.episode_id) in assignments]
    ancestry = _source_ancestry(catalog, episodes)
    require_disjoint_lineage((role, *ancestry[id_]) for id_, role in assignments.items())


def split_dataset(source,*,train_fraction=.8,seed=0,assignments=None):
    """Allocate connected source lineages as indivisible groups."""
    import numpy as np
    from .lineage import closest_train_groups, lineage_groups

    catalog=_catalog(source);ids=[ep.selection_id or ep.episode_id for ep in catalog.episodes]
    if type(train_fraction) not in (float,int) or not np.isfinite(train_fraction) or not 0<train_fraction<1 or type(seed) is not int or seed<0 or len(ids)<2:raise DataError('CURATION_INVALID','split','At least two Episodes and finite ratio/seed required')
    if catalog.execution.get('stage') in EVALUATION_STAGES:
        raise DataError('EVALUATION_DATASET', 'split', 'Evaluation recordings are for review')
    ancestry = _source_ancestry(catalog, catalog.episodes)
    groups = lineage_groups({id_: keys for id_, (keys, _) in ancestry.items()})
    if assignments is None:
        if len(groups) < 2:
            raise DataError('CURATION_INVALID', 'source_lineage', 'At least two independent source lineage groups are required')
        count=max(1,min(len(ids)-1,int(len(ids)*train_fraction+.5)))
        rng = np.random.default_rng(seed)
        if len(groups) == len(ids):
            train = set(rng.choice(ids, count, replace=False))
        else:
            shuffled = [groups[index] for index in rng.permutation(len(groups))]
            train = closest_train_groups(shuffled, count, len(ids))
        assignments={id_:('train' if id_ in train else 'val') for id_ in ids}
    if not isinstance(assignments,dict) or set(assignments)!=set(ids) or any(not isinstance(role,str) for role in assignments.values()) or set(assignments.values())!={'train','val'}:raise DataError('CURATION_INVALID','assignments','Cover each selected Episode with train or val; both nonempty')
    splits={role:[id_ for id_ in ids if assignments[id_]==role] for role in ('train','val')};_split_origins(catalog.episodes,splits)
    require_disjoint_lineage((role, *ancestry[id_]) for id_, role in assignments.items())
    return dict(splits=splits,seed=seed,train_fraction=float(train_fraction),selection_identity=asdict(catalog.identity),
                rule='source_lineage_connected_components_v1', lineage_scope='recorded original source episodes and sessions',
                lineage_groups=len(groups), actual_train_fraction=len(splits['train'])/len(ids))


def _episode(catalog,selection_id):
    matches=[ep for ep in catalog.episodes if (ep.selection_id or ep.episode_id)==selection_id]
    if len(matches)!=1:raise DataError('CURATION_INVALID','selection_id','Exactly one current selection required')
    return matches[0]


def review_frame(source,selection_id,frame,*,cameras=None,fields=None):
    """UI-ready original/selection ordinal, recorded values and decoded RGB copies."""
    from dataclasses import replace
    catalog=_catalog(source);ep=_episode(catalog,selection_id);stop=ep.num_frames if ep.stop is None else ep.stop
    if type(frame) is not int or not 0<=frame<stop-ep.start:raise DataError('CURATION_INVALID','frame','Selection-relative frame outside half-open range')
    index=ep.start+frame;single=replace(ep,start=index,stop=index+1)
    fields=fields if fields is not None else ('observation.state','action') if ep.format=='lerobot' else ('obs/policy/joint_pos','joint_targets')
    values, official = {}, {}
    with episode_group(single) as group:
        for name in fields:
            with closing(_chunks((single,), name, 1, official, group=group)) as chunks:
                values[name] = next(chunks)[0].copy()
    cameras=tuple(ep.media) if cameras is None else tuple(cameras);rgb={};pts={}
    for name in cameras:
        with closing(_video_frames(ep, name, index, index+1)) as frames:
            _, pts[name], rgb[name] = next(frames)
    return dict(selection_id=selection_id,selection_frame=frame,original_frame=index,values=values,rgb=rgb,video_pts_s=pts,source_identity=asdict(catalog.identity),frame_convention='zero_based_selection_and_original_ordinals')


def rgb_statistics(source,camera,*,split=None,stride=1):
    """Streaming decoded-channel distribution; sampling is explicit, never whole-image buffering."""
    import numpy as np
    if type(stride) is not int or stride<1:raise DataError('CURATION_INVALID','stride','Positive frame stride required')
    catalog=_catalog(source);episodes=select_split(catalog,split);count=0;decoded=0;pixels=0;total=np.zeros(3);square=np.zeros(3);low=np.full(3,255);high=np.zeros(3)
    for ep in episodes:
        stop=ep.num_frames if ep.stop is None else ep.stop
        with closing(_video_frames(ep, camera, ep.start, stop)) as frames:
            for index,_,rgb in frames:
                decoded+=1
                if (index-ep.start)%stride:continue
                image=rgb.reshape(-1,3).astype(np.float64);total+=image.sum(0);square+=np.square(image).sum(0);low=np.minimum(low,image.min(0));high=np.maximum(high,image.max(0));pixels+=len(image);count+=1
    if not count:raise DataError('CURATION_VIDEO_MISSING',camera,'No selected RGB frames')
    mean=total/pixels
    return dict(scope=_scope(catalog,split,episodes),camera=camera,decoded_frames=decoded,sampled_frames=count,sampled=stride!=1,stride=stride,unit='uint8_rgb_0_255',
                pixel_count=pixels,mean_rgb_0_255=mean.tolist(),std_rgb_0_255=np.sqrt(np.maximum(square/pixels-mean**2,0)).tolist(),min_rgb=low.tolist(),max_rgb=high.tolist(),distribution_source='decoded_stored_MP4_not_original_uncompressed_sensor')


def position_distribution(source,object_id,*,scene,frame,split=None):
    """One selected-start point per Episode; reference coordinate transform, meters."""
    import numpy as np,h5py
    from scene_contract.transforms import resolve_transform,validate_transform
    catalog=_catalog(source);recording=catalog.execution.get('recording',{})
    if recording.get('pose_frame')!='robot_base' or recording.get('units')!='m_rad_s':raise DataError('CURATION_FRAME_UNKNOWN','recording','Explicit robot_base matrix pose in meters required')
    if asdict(scene.identity)!=catalog.execution.get('scene_identity'):raise DataError('CURATION_INCOMPATIBLE','scene','Exact recorded Scene Revision required')
    transform=resolve_transform(scene.scene['frames'],source='robot_base',target=frame);points=[]
    for ep in select_split(catalog,split):
        if ep.format!='isaac_hdf5':raise DataError('CURATION_FIELD_MISSING','object_pose','Official training projection has no original object pose; inspect its Native source')
        with h5py.File(ep.file,'r') as file:
            name='data/'+ep.key+'/obs/datagen_info/object_pose/'+object_id
            if name not in file:raise DataError('CURATION_FIELD_MISSING',object_id,'Recorded object matrix missing')
            matrix=validate_transform(file[name][ep.start])
        point=(transform@matrix)[:3,3]
        points.append(dict(selection_id=ep.selection_id or ep.episode_id,original_frame=ep.start,xyz_m=point.tolist(),xy_m=point[:2].tolist()))
    return dict(scope=_scope(catalog,split,select_split(catalog,split)),object_id=object_id,frame=frame,source_frame='robot_base',unit='m',
                sampling='selected_interval_first_recorded_pose_not_physics_reset_state',points=points,transform_state='reference')


def revision_history(source):
    """Current revision -> parent -> immutable original/materialized identity."""
    catalog=_catalog(source);rows=[]
    while True:
        rows.append(dict(path=str(catalog.root),identity=asdict(catalog.identity),kind=catalog.kind,episodes=len(catalog.episodes),
                         frames=sum((e.num_frames if e.stop is None else e.stop)-e.start for e in catalog.episodes)))
        if catalog.kind!='curated':return rows
        catalog=_parent(catalog)


def real_eval_export_candidates(source):
    """List original rounds that have a contiguous, recorded execute interval."""
    from .real_evaluation import COMMAND_KINDS, read_manual_labels, recorded_policy_range, require_closed_evaluation

    catalog = load_catalog(source)
    require_closed_evaluation(catalog.root)
    labels = read_manual_labels(catalog)
    rows = []
    for ep in catalog.episodes:
        record = ep.metadata
        promotion = record.get('training_promotion') or {}
        interval, reason = None, None
        if record.get('execution_mode') != 'execute' or record.get('status') != 'unscored':
            reason = 'Only completed execute episodes can be exported'
        elif catalog.execution.get('recording', {}).get('command_kinds') != COMMAND_KINDS:
            reason = '명령 종류(command_kind) 정보가 없거나 호환되지 않아 정책 동작을 확인할 수 없습니다'
        elif promotion.get('error') or not promotion.get('media'):
            reason = promotion.get('error', 'No lossless policy RGB recording')
        else:
            try:
                with episode_group(ep) as group:
                    interval = recorded_policy_range(group, ep)
            except (ValueError, KeyError, OSError) as error:
                reason = str(error)
        rows.append(dict(episode_id=ep.episode_id, reason=reason, frame_range=interval,
                         outcome=labels['episodes'].get(ep.episode_id, {}).get('outcome')))
    return dict(identity=asdict(catalog.identity), label_version=labels['version'], episodes=rows)
