"""Workspace revision names/versions and selected Dataset editing context.

The existing Curation reader/writer owns selection semantics and identity checks.
Managed revisions reference the original Dataset; prior JSONs are provenance only.
"""
from dataclasses import asdict, replace
from datetime import datetime,timezone
from pathlib import Path
from real2sim_builder.files import CATALOG_ERRORS
import re, shutil, uuid
from ..ipc import _directory_lock
from . import curation
from .native import DataError,load_catalog,read_json,task_object_ids


def _metadata(document):
    if not isinstance(document,dict):raise DataError('CURATION_INVALID','revision','Revision JSON 객체가 필요합니다.')
    meta=document.get('revision',{})
    if not isinstance(meta,dict):raise DataError('CURATION_INVALID','revision','잘못된 Revision 편집 정보입니다.')
    if 'name'in meta:_label(meta['name'])
    if meta.get('split')not in(None,'train','val'):raise DataError('CURATION_INVALID','revision','잘못된 Split 역할입니다.')
    if 'number'in meta and(type(meta['number'])is not int or meta['number']<1):raise DataError('CURATION_INVALID','revision','잘못된 Revision 번호입니다.')
    return meta


def editor_state(source):
    selection=curation._catalog(source);original=selection
    while original.kind=='curated':original=curation._parent(original)
    meta=_metadata(read_json(selection.root))if selection.kind=='curated'else{}
    return dict(original=original,selection=selection,name=meta.get('name',selection.root.stem if selection.kind=='curated'else None),number=meta.get('number'))


def category(original):return 'lerobot'if original.kind=='lerobot'else original.execution.get('stage','other')


def _label(name):
    if not isinstance(name,str)or not name.strip()or name.strip().startswith('.')or any(c in name for c in('/','\\'))or any(ord(c)<32 for c in name):
        raise DataError('CURATION_INVALID','name','폴더 경로 대신 Revision 이름을 입력하세요.')
    return name.strip()


def _directory(workspace,original):
    workspace=Path(workspace).resolve();kind=_label(category(original));name=original.root.name
    expected=workspace/('dataset'if kind=='lerobot'else kind)
    # Keep external sources from different parent directories identifiable.
    if original.root.parent != expected:
        name = f'{original.root.parent.name}-{name}'
    folder = workspace/'curation'/f'{kind}-{name}'
    if folder.resolve() != folder or folder.is_relative_to(original.root):
        raise DataError('OUTPUT_CONFLICT','curation','Revision은 원본 밖의 Workspace curation 경로에 저장해야 합니다.')
    return folder


def list_revisions(workspace,source):
    original=editor_state(source)['original'];root=Path(workspace).resolve()/'curation';rows=[];expected=_directory(workspace,original)
    for path in expected.rglob('*.json'):
        if any(part.startswith('.')for part in path.relative_to(root).parts):continue
        belongs=False
        try:
            resolved=path.resolve()
            if not resolved.is_relative_to(root):continue
            document=read_json(path);meta=_metadata(document);reference=document.get('source',{})
            if not isinstance(reference,dict)or not isinstance(reference.get('identity'),dict):raise DataError('CURATION_INVALID','source','원본 참조가 없습니다.')
            if reference['identity'].get('dataset_id')!=original.identity.dataset_id:continue
            belongs=True;selection=load_catalog(path)
            rows.append(dict(path=str(resolved),name=meta.get('name',path.stem),number=meta.get('number'),title=(f"{meta['name']}_{meta['split']}_r{meta['number']:03d}"if meta.get('split')else path.stem),
                             episodes=len(selection.episodes),total=len(original.episodes),readable=True,error=''))
        except FileNotFoundError:
            continue
        except (*CATALOG_ERRORS,RuntimeError) as error:
            if isinstance(error.__cause__, FileNotFoundError):
                continue
            if path.is_file() and (belongs or path.parent==expected or path.parent.parent==expected):
                rows.append(dict(path=str(path),name=path.stem,number=None,title=path.stem,episodes=0,total=len(original.episodes),readable=False,error=str(error)))
    return sorted(rows,key=lambda row:(-int(row['number']or 0),row['title']),reverse=False)


def save_revision(workspace,source,name,*,expected_original=None,expected_selection=None,**selection):
    """Publish one unsplit Dataset or a group of independent train/val Datasets."""
    from ..recipe import output_conflict
    from ..results import _move

    state=editor_state(source);original=state['original'];selected=state['selection'];name=_label(name)
    if ((expected_original is not None and expected_original != asdict(original.identity)) or
            (expected_selection is not None and expected_selection != asdict(selected.identity))):
        raise DataError('INPUT_CHANGED', 'source', '원본 또는 선별이 변경되었습니다. 다시 열어 주세요.')
    parent_id=selected.identity.dataset_id if selected.kind=='curated'else None
    folder=_directory(workspace,original);folder.mkdir(parents=True,exist_ok=True)
    pattern=re.compile(re.escape(name)+r'_r(\d+)(?:\.json)?$')
    with _directory_lock(folder):
        latest, occupied = max(((int(match[1]), path) for path in folder.iterdir()
                                if (match := pattern.fullmatch(path.name))), default=(0, None))
        if occupied and name != state['name']:
            raise DataError('OUTPUT_EXISTS', 'name', output_conflict(occupied))
        number = latest + 1
        meta = dict(name=name, number=number, created_at=datetime.now(timezone.utc).isoformat(), parent_id=parent_id)
        target = folder / f'{name}_r{number:03d}'
        splits = selection.get('splits')
        if not (selected.splits if splits is None else splits):
            return {'all': curation.save_curation(target.with_name(target.name+'.json'), selected,
                                                 revision=meta, flatten=True, **selection)}

        document = curation._curation_document(target/'train.json', selected, revision=meta, flatten=True, **selection)
        groups = {role: ids for role, ids in document['splits'].items() if ids}
        rows = {row['selection_id']: row for row in document['selections']}
        if set(groups) - {'train', 'val'} or {id_ for values in groups.values() for id_ in values} != rows.keys():
            raise DataError('CURATION_INVALID','Split','포함 Episode의 Split을 모두 train 또는 val로 지정하세요. 모두 빈칸이면 일반 Revision으로 저장합니다.')
        provenance = dict(document['split_provenance'])
        for field in ('train_fraction', 'actual_train_fraction'):
            if field in provenance:
                provenance['group_'+field] = provenance.pop(field)
        staging = folder / f'.pending-{uuid.uuid4().hex}'
        staging.mkdir()
        saved = {}
        try:
            for role, ids in groups.items():
                membership = {role: ids}
                part = dict(document, view_id=uuid.uuid4().hex, revision=dict(meta, split=role),
                            selections=[rows[id_] for id_ in ids], splits=membership,
                            split_provenance=dict(provenance, splits=membership))
                part_path = staging/f'{role}.json'
                catalog = curation._publish_curation(part_path, part)
                saved[role] = replace(catalog, root=target/part_path.name)
            try:
                _move(staging, target)
            except FileExistsError as exc:
                raise DataError('OUTPUT_EXISTS', 'name', output_conflict(target)) from exc
            return saved
        finally:
            if staging.exists():
                shutil.rmtree(staging)


def revision_choices(workspace,path):
    state=editor_state(path);original=state['original'];selected=state['selection']
    descriptor=dict(path=str(original.root),name=original.root.name,category=category(original),readable=True,error='',episodes=len(original.episodes),
                    frames=sum((ep.num_frames if ep.stop is None else ep.stop)-ep.start for ep in original.episodes))
    return dict(path=str(selected.root),original_path=str(original.root),original_identity=asdict(original.identity),original=descriptor,
                revision=dict(name=state['name'],number=state['number'],path=str(selected.root),identity=asdict(selected.identity))if selected.kind=='curated'else None,
                revisions=list_revisions(workspace,original))


def editor_catalog(workspace,path):
    """The active Revision is a Dataset containing only its selected Episodes."""
    from .quality import motion_quality
    from .lerobot import recorded_task
    try:
        selected=curation._catalog(path)
    except DataError as error:
        if error.code != 'CURATION_SOURCE_MISSING':
            raise
        path = Path(path).resolve()
        document = read_json(path)
        meta = _metadata(document)
        return dict(path=str(path), kind='curated', source_missing=str(error),
                    saved_selections=len(document['selections']),
                    revision=dict(path=str(path), name=meta.get('name', path.stem), number=meta.get('number')))
    inspection=curation.inspect_dataset(selected);quality=motion_quality(selected)
    for row in inspection['episodes']:
        row.update(included=True,edit_range=row['selection_range'],edit_split=row['split']or'',quality=quality[row['selection_id']])
    descriptions=list(dict.fromkeys(recorded_task(selected,ep)for ep in selected.episodes))
    payloads = sorted({str(ep.file) for ep in selected.episodes}
                      | {info['path'] for ep in selected.episodes for info in ep.media.values()})
    return dict(**revision_choices(workspace,selected),kind=selected.kind,inspection=inspection,task_descriptions=descriptions,
                payloads=payloads,
                active_objects=selected.execution.get('active_objects',[]),task_objects=list(task_object_ids(selected.execution)))
