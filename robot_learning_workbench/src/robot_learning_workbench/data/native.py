"""Official HDF5 files, immutable segment lifetime and execution metadata.

No array serializer, Dataset index, per-Episode descriptor or legacy-format reader.
Isaac Lab 2.3 EpisodeData/handler are imported only when their data API is needed.
"""
from contextlib import ExitStack, closing, contextmanager, nullcontext
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import sqlite3
import uuid
import numpy as np

from .io_primitives import (
    DataError, atomic_json, decode_json, digest, encoded, file_sha256,
    link_or_copy_verified, plain, read_json, sync_directory as _sync,
    write_atomic_bytes,
)


def __getattr__(name):
    # Keep native.h5py available to tooling without importing it for hardware sessions.
    if name == 'h5py':
        import h5py
        return h5py
    raise AttributeError(name)


def _id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',value):raise DataError('DATA_INVALID','id','unsafe/empty identifier')
    return value


def _path(root,relative):
    p=Path(relative)
    if p.is_absolute() or '..' in p.parts or not p.parts:raise DataError('DATA_INVALID','path','package-relative path required')
    target=root/p
    if not target.resolve().is_relative_to(root.resolve()):raise DataError('DATA_INVALID','path','path escapes segment')
    return target


def native_api():
    from isaaclab.utils.datasets import EpisodeData,HDF5DatasetFileHandler
    return EpisodeData,HDF5DatasetFileHandler


def semantic_identity(execution):
    return digest({k:v for k,v in execution.items() if k not in ('max_attempts','target_successes','episodes')})


@dataclass(frozen=True)
class DatasetIdentity:
    dataset_id:str
    metadata_sha256:str


@dataclass(frozen=True)
class NativeEpisode:
    episode_id:str
    file:Path
    key:str
    num_frames:int
    metadata:dict
    media:dict
    source_root:Path
    start:int=0
    stop:int|None=None
    selection_id:str|None=None
    format:str='isaac_hdf5'


@dataclass(frozen=True)
class Catalog:
    root:Path
    identity:DatasetIdentity
    episodes:tuple
    execution:dict
    kind:str='native'
    splits:dict|None=None
    metadata:dict|None=None


def recorded_joint_correction(catalog: Catalog, episode: NativeEpisode) -> dict | None:
    """Keep explicit disablement and never infer a Real transform from the Scene."""
    correction = episode.metadata.get('joint_correction')
    if correction is not None:
        return correction
    # Older Sim sources sometimes only recorded the active SHA at run level.
    sha = catalog.execution.get('effective_joint_profile_sha256')
    if sha and catalog.execution.get('engine') != 'real':
        return dict(enabled=True, source='execution', sha256=sha)
    return None


def open_native(episode):
    _,Handler=native_api();handler=Handler();handler.open(str(episode.file),'r');return handler


def load_catalog(path,*,expected=None):
    root=Path(path).resolve()
    if not root.exists():
        raise DataError('DATA_MISSING', 'dataset', f'데이터 경로 누락 · {root}')
    if root.is_file():
        from .curation import load_curation
        return load_curation(root,expected=expected)
    if (root/'meta/info.json').is_file():
        from .lerobot import lerobot_catalog
        return lerobot_catalog(root,expected=expected)
    return _load_native_catalog(root, expected=expected)


def _segment_identity_record(metadata):
    """Bind media to its episode and camera using the published identity namespace.

    The physical path is derived from those two IDs. Validate it before hashing
    so changing a manifest cannot redirect a pinned recording to another file.
    """
    episodes = {}
    for key, row in metadata['episodes'].items():
        media = {}
        for camera, info in row['media'].items():
            relative = f'{_id(key)}/{_id(camera)}.mp4'
            # Older sealed runs used the identity prefix on disk as well.
            if info['path'] not in (relative, 'media/' + relative):
                raise DataError('DATA_INVALID', 'media.path', f'Expected {relative}')
            media[camera] = {**info, 'path': 'media/' + relative}
        episodes[key] = {**row, 'media': media}
    return {**metadata, 'episodes': episodes}


def _check_published_segments(root, record):
    """Use the existing run record to distinguish publication from allocation."""
    segments = root / 'segments'
    missing = []
    if not segments.is_dir():
        missing.append('segments/')
    else:
        published = record.get('published_segments', ())
        if not isinstance(published, (list, tuple)) or any(not isinstance(name, str) for name in published):
            raise DataError('DATA_INVALID', 'published_segments', f'게시 목록을 읽을 수 없습니다 · {root}')
        folders = {folder for folder in segments.iterdir() if folder.is_dir()}
        folders.update(_path(segments, name) for name in published)
        for folder in sorted(folders):
            missing.extend(f'segments/{folder.name}/{name}' for name in ('segment.json.gz', 'data.hdf5')
                           if not (folder / name).is_file())
    if missing:
        raise DataError('DATA_PARTIAL', 'dataset', f"부분 삭제 · {root} · {', '.join(missing)}")


def _record_identity(record):
    # Finalization and explicit recovery must not invalidate an episode or its labels.
    mutable = ('closed', 'published_segments', 'attempt_ledger_version', 'attempt_ledger', 'pending_ledger')
    return {key: value for key, value in record.items() if key not in mutable}


def evaluation_sources(catalog, *, record=None):
    """Return current evaluation first, inherited attempts' origins, and whether depth is uncertain."""
    from .curation import EVALUATION_STAGES

    stage = catalog.execution.get('stage')
    if catalog.kind != 'native' or stage not in EVALUATION_STAGES:
        return [], False
    if record is None:
        record = read_json(catalog.root / 'run.json')

    def invalid(reason):
        raise DataError('DATA_INVALID', 'evaluation_ancestry', reason)

    def identity(value):
        if not isinstance(value, dict):
            invalid('평가 식별자 누락')
        try:
            key = _id(value.get('dataset_id'))
        except DataError:
            invalid('잘못된 평가 ID')
        sha = value.get('metadata_sha256')
        if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha):
            invalid('잘못된 평가 SHA-256')
        return dict(dataset_id=key, metadata_sha256=sha)

    current = identity(vars(catalog.identity))
    if record.get('dataset_id') != current['dataset_id']:
        invalid('조회 중 평가 ID가 바뀌었습니다')
    if stage != 'simulation_evaluation' or not ('parent' in record or 'evaluation_ancestry' in record):
        return [current], False
    parent = identity(record.get('parent'))
    if parent['dataset_id'] == current['dataset_id']:
        invalid('자기 자신을 참조하는 평가')
    if 'evaluation_ancestry' in record:
        source = record['evaluation_ancestry']
        if (not isinstance(source, dict) or not isinstance(source.get('ancestors'), list)
                or type(source.get('partial')) is not bool):
            invalid('재개 출처 형식 오류')
        ancestors, partial = source['ancestors'], source['partial']
        count = source.get('inherited_attempts')
        if type(count) is not int or count < 0 or bool(ancestors) != bool(count):
            invalid('승계한 시도 수와 재개 출처 불일치')
        ledger = record.get('attempt_ledger')
        if isinstance(ledger, dict) and type(ledger.get('count')) is int and count > ledger['count']:
            invalid('승계한 시도 수가 기록된 평가 시도 수보다 많습니다')
        if ancestors and identity(ancestors[0]) != parent:
            invalid('직전 평가와 재개 출처 불일치')
    else:
        # Old runs retained just the immediate parent. Never search the old path.
        ancestors = [parent] if catalog.episodes or history(catalog.root) else []
        partial = True
    sources = {current['dataset_id']: current}
    for item in ancestors:
        origin = identity(item)
        key = origin['dataset_id']
        if key == current['dataset_id'] or (key in sources and sources[key] != origin):
            invalid('자기 참조 또는 동일 평가 ID의 SHA-256 충돌')
        sources[key] = origin
    return list(sources.values()), partial


def _load_native_catalog(root, *, expected=None, on_segment=None):
    if not (root/'run.json').is_file():
        raise DataError('DATA_MISSING', 'dataset', f'실행 메타데이터 누락 · {root / "run.json"}')
    record=read_json(root/'run.json')
    if record.get('kind')!='native_run' or record.get('schema_version')!=1:raise DataError('SCHEMA_UNSUPPORTED','run','Native run required')
    _check_published_segments(root, record)
    metadata_path = _path(root, record['metadata_file'])
    if not metadata_path.is_file():
        raise DataError('DATA_PARTIAL', 'dataset', f'부분 삭제 · {metadata_path}')
    metadata=read_json(metadata_path)
    rows=[];metas=[];seen=set()
    producer_identities={semantic_identity(record['execution'])}
    for previous in record.get('execution_history',[]):
        if not isinstance(previous,dict):raise DataError('DATA_INVALID','execution_history','producer execution records required')
        producer_identities.add(semantic_identity(previous))
    for folder in sorted((root/'segments').iterdir()):
        if not folder.is_dir():continue
        meta=read_json(folder/'segment.json.gz')
        if meta.get('execution_identity') not in producer_identities:raise DataError('RESUME_INCOMPATIBLE','execution','segment identity mismatch')
        if meta.get('complete') is not True:raise DataError('DATA_INCOMPLETE',str(folder),'unsealed published segment')
        import h5py
        metas.append(_segment_identity_record(meta))
        with h5py.File(folder/'data.hdf5','r') as f:
            names=set(f['data'])
            if names!=set(meta['episodes']):raise DataError('DATA_INCOMPLETE',str(folder),'published header/count mismatch')
            for key in meta['episode_order']:
                item=meta['episodes'][key]
                if item['episode_id'] in seen:raise DataError('EPISODE_CONFLICT','episode_id','duplicate completed identity')
                seen.add(item['episode_id']);count=int(f['data/'+key].attrs['num_samples'])
                if count!=item['num_frames']:raise DataError('DATA_INCOMPLETE',key,'frame count mismatch')
                media = {}
                for camera, info in item['media'].items():
                    target = _path(folder,info['path'])
                    other = folder / (info['path'][6:] if info['path'].startswith('media/') else 'media/'+info['path'])
                    if target.exists() and other.exists() and not target.samefile(other):
                        raise DataError('DATA_INVALID','media.path','Conflicting legacy and current episode media')
                    media[camera] = {**info,'path':str(target)}
                for info in media.values():
                    p=Path(info['path'])
                    if not p.is_file() or p.stat().st_size!=info['size_bytes']:raise DataError('DATA_PARTIAL' if not p.is_file() else 'DATA_INCOMPLETE', str(p), '부분 삭제 또는 영상 크기 변경')
                rows.append(NativeEpisode(item['episode_id'],folder/'data.hdf5',key,count,item['metadata'],media,root))
        if on_segment is not None:
            on_segment(folder.name, meta)
    identity=DatasetIdentity(record['dataset_id'],digest({'run':_record_identity(record),'segments':metas,'metadata':metadata}))
    if expected is not None and identity!=expected:raise DataError('INPUT_CHANGED',str(root),'Native metadata identity changed')
    return Catalog(root,identity,tuple(rows),record['execution'],metadata=metadata)


def mimic_episodes(catalog):
    return tuple(sorted(catalog.episodes,key=lambda e:e.metadata['pool_key']))


@contextmanager
def episode_group(episode):
    """Keep one official file open for the lifetime of a Native episode read."""
    if episode.format != 'isaac_hdf5':
        yield None
        return
    import h5py
    with h5py.File(episode.file, 'r') as file:
        yield file['data/'+episode.key]


def read_array(episode,name,*,frames=True,group=None):
    """Bounded official HDF5 hyperslab, avoiding a full Episode tensor copy for export."""
    if episode.format!='isaac_hdf5':raise DataError('DATA_INVALID','format','HDF5 array path required')
    with episode_group(episode) if group is None else nullcontext(group) as opened:
        d=opened[name]
        return d[episode.start:episode.stop if episode.stop is not None else episode.num_frames] if frames else d[()]


def share_file(source,target,*,independent=False):
    source=Path(source).resolve();target=Path(target);target.parent.mkdir(parents=True,exist_ok=True)
    if independent:shutil.copyfile(source,target)
    else:
        try:os.link(source,target)
        except OSError as exc:raise DataError('SHARING_UNAVAILABLE',str(source),'same-filesystem hardlink required; request independent copy explicitly') from exc


def _media_header(source, camera, count):
    import av

    try:
        with av.open(str(source)) as container:
            if not container.streams.video:
                raise DataError('DATA_INVALID', camera, 'finalized video stream required')
            stream = container.streams.video[0]
            if stream.frames != count:
                raise DataError('DATA_INVALID', camera, 'finalized video/frame count mismatch')
            if not stream.average_rate or stream.average_rate <= 0 or min(stream.height, stream.width) <= 0:
                raise DataError('DATA_INVALID', camera, 'positive video FPS and dimensions required')
            return {'frames': count, 'fps': str(stream.average_rate), 'shape': [stream.height, stream.width, 3]}
    except (av.error.FFmpegError, OSError) as exc:
        raise DataError('DATA_INVALID', camera, 'could not open finalized video') from exc


@dataclass(frozen=True)
class PublishedSegment:
    path:Path
    episodes:tuple
    published:bool=True


class _PublicationIndex:
    """Writer-local state derived only from verified, durably published segments."""

    def __init__(self, record, metadata):
        self.dataset_id = record['dataset_id']
        prefix = (b'{"metadata":' + encoded(metadata)
                  + b',"run":' + encoded(_record_identity(record))
                  + b',"segments":[')
        self.pending = {}
        self.hasher = hashlib.sha256(prefix)
        self.last = None
        self.episodes = {}
        self.attempts = set()
        self.outcomes = Counter()
        self.categories = Counter()

    def record_attempt(self, row):
        if row['attempt'] in self.attempts:
            raise DataError('DATA_INVALID','attempts','duplicate attempt history')
        self.attempts.add(row['attempt'])
        self.outcomes[row['status']] += 1
        category = row.get('diagnostics', {}).get('category')
        if category in ('initial_state_satisfied', 'action_safety_rejection'):
            self.categories[category] += 1

    def add(self, name, metadata):
        self.pending[name] = encoded(_segment_identity_record(metadata))
        self.episodes.update((row['episode_id'], name) for row in metadata['episodes'].values())
        for row in metadata['attempts']:
            self.record_attempt(row)

    def seal_before(self, earliest_open):
        # Vector workers finish out of allocation order. Keep only the tail
        # that could still change order as lower-ordinal segments finish.
        for name in sorted(self.pending):
            if earliest_open is not None and name >= earliest_open:
                break
            if self.last is not None:
                self.hasher.update(b',')
            self.hasher.update(self.pending.pop(name))
            self.last = name

    @property
    def identity(self):
        hasher = self.hasher.copy()
        for i, name in enumerate(sorted(self.pending)):
            if i or self.last is not None:
                hasher.update(b',')
            hasher.update(self.pending[name])
        hasher.update(b']}')
        return DatasetIdentity(self.dataset_id, hasher.hexdigest())


@contextmanager
def _ledger(root, *, mode='ro'):
    """One short-lived transaction per allocation. Readers never create a database."""
    path = Path(root).resolve() / 'collection.sqlite3'
    try:
        with closing(sqlite3.connect(f'{path.as_uri()}?mode={mode}', uri=True)) as db, db:
            if mode != 'ro':
                db.execute('BEGIN IMMEDIATE')
            if mode == 'rwc':
                db.execute('CREATE TABLE intents (intent_id TEXT PRIMARY KEY, record BLOB NOT NULL)')
                db.execute('CREATE TABLE attempts (attempt INTEGER PRIMARY KEY, record BLOB NOT NULL)')
            yield db
    except sqlite3.Error as exc:
        raise DataError('DATA_INVALID', str(path), str(exc)) from exc


def _ledger_record(cursor):
    row = cursor.fetchone()
    return None if row is None else decode_json(row[0])


def _last_attempt(db):
    return db.execute('SELECT COALESCE(MAX(attempt), 0) FROM attempts').fetchone()[0]


def _intent_ordinal(claim):
    return int(Path(claim['target']).name.split('-')[0])


def _ledger_seal(db, *, prefix=None):
    """Hash canonical claim records in key order, independent of SQLite page layout."""
    fingerprint = hashlib.sha256()
    # Intent IDs sort lexically, but only the segment ordinal is monotonic across runs.
    last_ordinal = -1
    for key, raw in db.execute('SELECT intent_id, record FROM intents ORDER BY intent_id'):
        claim = decode_json(raw)
        ordinal = _intent_ordinal(claim)
        if prefix is not None and ordinal > prefix['last_ordinal']:
            continue
        fingerprint.update(encoded((key, claim)))
        last_ordinal = max(last_ordinal, ordinal)
    count = last = 0
    for number, raw in db.execute('SELECT attempt, record FROM attempts ORDER BY attempt'):
        if prefix is not None and number > prefix['last_attempt']:
            break
        fingerprint.update(encoded((number, decode_json(raw))))
        last = number
        count += 1
    return {'count': count, 'last_attempt': last, 'last_ordinal': last_ordinal, 'sha256': fingerprint.hexdigest()}


def _requires_ledger_seal(record):
    # Legacy runs still undergo segment and attempt reconciliation.
    return record is not None and ('attempt_ledger' in record or 'pending_ledger' in record
                                   or ('attempt_ledger_version' in record and record.get('closed')))


def _verify_ledger(record, db, *, recovering=False):
    expected = [record.get('attempt_ledger')]
    prefix = None
    if 'pending_ledger' in record:
        if not recovering:
            raise DataError('NATIVE_STATE_UNKNOWN', 'collection.sqlite3', '평가 원장 복구가 완료되지 않았습니다')
        expected.append(record['pending_ledger'])
    elif not record.get('closed'):
        # A continuation may add new entries but cannot change the previous close.
        prefix = expected[0]
        if not isinstance(prefix, dict) or any(type(prefix.get(k)) is not int for k in ('last_ordinal', 'last_attempt')):
            raise DataError('NATIVE_STATE_UNKNOWN', 'collection.sqlite3', '이전 평가 원장의 검증 범위가 잘못되었습니다')
    if record.get('attempt_ledger_version') != 1 or _ledger_seal(db, prefix=prefix) not in expected:
        raise DataError('NATIVE_STATE_UNKNOWN', 'collection.sqlite3', '종료 시 기록한 평가 시도 원장과 일치하지 않습니다')


def _next_segment_ordinal(root):
    ordinals = [int(p.name.split('-')[0]) for p in (root / 'segments').iterdir()]
    with _ledger(root) as db:
        for (raw,) in db.execute('SELECT record FROM intents'):
            ordinals.append(_intent_ordinal(decode_json(raw)))
    return max(ordinals, default=-1) + 1


class NativeRun:
    """Own the lifetime of immutable official files, not an Episode serialization API."""
    def __init__(self,output,execution,*,metadata=None,append=False, parent=None, evaluation_ancestry=None):
        import fcntl
        from .curation import EVALUATION_STAGES
        self.root=Path(output).resolve();self.execution=read_execution=plain(execution)
        self._publications = None
        if execution.get('stage') not in ('source','annotation','datagen','simulation_evaluation','real_evaluation','teleoperation'):raise DataError('DATA_INVALID','execution.stage','recording stage required')
        if append:
            self._append_existing(metadata)
            return
        try:self.root.mkdir(parents=True,exist_ok=False)
        except FileExistsError as exc:raise DataError('OUTPUT_EXISTS',str(output),'new output required') from exc
        self._lock = (self.root / '.writer.lock').open('xb')
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for name in ('segments', '.staging'):
                (self.root / name).mkdir()
            with _ledger(self.root, mode='rwc'):
                pass
            self.metadata = plain(metadata or {})
            atomic_json(self.root / 'provenance.json.gz', self.metadata, exclusive=True)
            self.record = {'kind': 'native_run', 'schema_version': 1, 'dataset_id': uuid.uuid4().hex,
                           'execution': read_execution, 'closed': False, 'metadata_file': 'provenance.json.gz'}
            if execution['stage'] in EVALUATION_STAGES:
                self.record['attempt_ledger_version'] = 1
            if parent is not None:
                self.record['parent'] = parent
            if evaluation_ancestry is not None:
                self.record['evaluation_ancestry'] = evaluation_ancestry
            atomic_json(self.root / 'run.json', self.record, exclusive=True)
        except BaseException:
            self._lock.close()
            raise
        self._pending=[];self._ordinal=0;self._episode_ordinal=0;self._episode_ids=set();self._closed=False

    def publication_index(self):
        if self._publications is None:
            index = _PublicationIndex(self.record, self.metadata)
            _load_native_catalog(self.root, on_segment=index.add)
            for row in _interrupted_attempts(self.root):
                index.record_attempt(row)
            self._publications = index
        first_open = min((Path(segment.claim['target']).name for segment in self._pending), default=None)
        self._publications.seal_before(first_open)
        return self._publications

    def _append_existing(self,metadata):
        """Explicit same-path continuation; never reopen a published HDF5 file."""
        self._lock=_inactive(self.root)
        try:
            catalog=load_catalog(self.root);_validate_continuation(catalog,self.execution,allow_producer_update=True)
            if metadata is not None and plain(metadata)!=catalog.metadata:raise DataError('RESUME_INCOMPATIBLE','metadata','Existing provenance must be preserved')
            # The explicit append request may continue past an inactive crashed
            # attempt. Preserve its unknown outcome and consume its ID, no retry.
            _unresolved_claims(self.root, acknowledge=True)
            self.metadata=catalog.metadata;self.record=read_json(self.root/'run.json')
            self.record['published_segments'] = sorted(
                folder.name for folder in (self.root/'segments').iterdir() if folder.is_dir())
            if semantic_identity(self.record['execution'])!=semantic_identity(self.execution):
                self.record.setdefault('execution_history',[]).append(self.record['execution'])
            self.record['execution']=self.execution;self.record['closed']=False
            if self.execution['stage'] == 'simulation_evaluation':
                self.record['attempt_ledger_version'] = 1
                if 'attempt_ledger' not in self.record:
                    with _ledger(self.root) as db:
                        self.record['attempt_ledger'] = _ledger_seal(db)
            atomic_json(self.root/'run.json',self.record)
            self._pending=[];self._closed=False
            self._ordinal=_next_segment_ordinal(self.root);self._episode_ordinal=len(catalog.episodes);self._episode_ids={ep.episode_id for ep in catalog.episodes}
        except BaseException:self._lock.close();raise

    def _check_writer(self):
        # The held lock belongs to an inode, not the potentially reused path.
        try:
            owned = os.path.samestat(os.fstat(self._lock.fileno()), (self.root/'.writer.lock').lstat())
        except (FileNotFoundError, NotADirectoryError):
            owned = False
        if not owned or self.root.is_symlink():
            raise DataError('DATA_MISSING', str(self.root), '기록 중 출력 폴더가 삭제 또는 교체되었습니다.')

    def claim_attempt(self,segment):
        self._check_writer()
        if segment.owner is not self or segment.closed:raise DataError('DATA_INVALID','attempt','live owned segment required')
        with _ledger(self.root, mode='rw') as db:
            number = _last_attempt(db) + 1
            limit = self.execution.get('max_attempts')
            if limit is not None and number > limit:
                raise DataError('BUDGET_EXHAUSTED','attempt','global max attempts reached')
            claim = {'attempt':number, 'intent_id':segment.claim['intent_id'], 'state':'claimed'}
            if self.execution['stage'] not in ('source','annotation','real_evaluation'):
                base = self.execution.get('seed')
                if type(base) is not int or base < 0:
                    raise DataError('DATA_INVALID','seed','explicit seed required')
                claim['seed'] = (int(np.random.SeedSequence([base,number]).generate_state(1)[0])
                                 if self.execution['stage']=='datagen' else (base+number-1)%2**32)
            db.execute('INSERT INTO attempts VALUES (?, ?)', (number, encoded(claim)))
        return claim

    def segment(self,intent_id,*,request=None):
        self._check_writer()
        if self._closed:raise DataError('DATA_INVALID','run','closed owner')
        _id(intent_id)
        request_hash = digest(request or {})
        with _ledger(self.root, mode='rw') as db:
            claim = _ledger_record(db.execute('SELECT record FROM intents WHERE intent_id=?', (intent_id,)))
            if claim is None:
                target = f'segments/{self._ordinal:08d}-{intent_id}'
                claim = {'intent_id':intent_id, 'request_sha256':request_hash, 'target':target, 'state':'claimed'}
                db.execute('INSERT INTO intents VALUES (?, ?)', (intent_id, encoded(claim)))
                self._ordinal += 1
            elif claim['request_sha256'] != request_hash:
                raise DataError('REQUEST_CONFLICT',intent_id,'same intent with different payload')
            else:
                target = _path(self.root,claim['target'])
                if not target.is_dir():
                    raise DataError('NATIVE_STATE_UNKNOWN',intent_id,'claimed but not published; explicit recovery, never automatic retry')
                catalog = load_catalog(self.root)
                return PublishedSegment(target,tuple(e for e in catalog.episodes if e.file.parent==target))
        segment=NativeSegment(self,claim);self._pending.append(segment);return segment

    def close(self):
        if self._closed:return
        try:
            with ExitStack() as pending:
                for segment in self._pending:
                    pending.callback(segment.abort)
            self._check_writer()
            if 'attempt_ledger_version' in self.record:
                with _ledger(self.root) as db:
                    db.execute('BEGIN')
                    if _requires_ledger_seal(self.record):
                        _verify_ledger(self.record, db)
                    self.record['attempt_ledger'] = _ledger_seal(db)
                self._check_writer()
            self.record['closed']=True;atomic_json(self.root/'run.json',self.record)
        finally:self._lock.close();self._closed=True

    def __enter__(self):return self
    def __exit__(self,*args):self.close()


class NativeSegment:
    """Pending official HDF5 file(s). Only commit publishes an acknowledged segment."""
    def __init__(self,owner,claim):
        _,Handler=native_api()
        self.owner=owner;self.claim=claim;self.folder=owner.root/'.staging'/claim['intent_id'];self.folder.mkdir()
        env_args=owner.metadata.get('source_data_attrs',{}).get('env_args')
        recorded=json.loads(env_args) if isinstance(env_args,str) else {}
        self.handler=Handler();self.handler.create(str(self.folder/'data.hdf5'),env_name=owner.execution.get('env_name',recorded.get('env_name','')))
        # Original potentially large legacy env_args is losslessly retained once
        # in provenance.json.gz; each native file has the official env identity.
        self.rows={};self.attempts=[];self.failed=False;self.published=False;self.closed=False

    def record_attempt(self,claim,*,status,episode_id=None,diagnostics=None):
        if self.closed or claim['intent_id']!=self.claim['intent_id']:raise DataError('DATA_INVALID','attempt','wrong owner/closed segment')
        if status not in ('success','failure','ik_failure','cancelled','interrupted','unscored'):raise DataError('DATA_INVALID','status','unknown attempt outcome')
        if status=='unscored' and self.owner.execution['stage']!='real_evaluation':raise DataError('DATA_INVALID','status','unscored is reserved for Real Evaluation')
        if status=='success' and not any(row['episode_id']==episode_id for row in self.rows.values()):raise DataError('DATA_INVALID','attempt','success needs a pending real Episode')
        with _ledger(self.owner.root) as db:
            actual = _ledger_record(db.execute('SELECT record FROM attempts WHERE attempt=?', (claim['attempt'],)))
        if actual!=claim:raise DataError('REQUEST_CONFLICT','attempt','claim identity changed')
        record={**claim,'status':status,'episode_id':episode_id,'diagnostics':plain(diagnostics or {})}
        if any(row['attempt']==claim['attempt'] for row in self.attempts):raise DataError('REQUEST_CONFLICT','attempt','already completed')
        self.attempts.append(record)

    def write_episode(self,episode,*,episode_id=None,metadata=None,media=None,independent_media=False):
        if self.closed or self.failed:raise DataError('DATA_INVALID','segment','not writable')
        episode_id=_id(episode_id or uuid.uuid4().hex)
        if episode_id in self.owner._episode_ids:raise DataError('EPISODE_CONFLICT',episode_id,'duplicate run Episode identity')
        key = f'demo_{self.handler.demo_count}'
        media_folder = self.folder / key
        try:
            episode.pre_export()
            if 'actions' not in episode.data or len(episode.data['actions'])<1:raise DataError('DATA_INVALID','actions','nonempty official actions required')
            count=len(episode.data['actions'])
            def lengths(data,prefix=''):
                for name,value in data.items():
                    field=prefix+name
                    if isinstance(value,dict):lengths(value,field+'/')
                    elif field.split('/')[0] in ('actions','joint_targets','obs','states','collection','ik') and (not hasattr(value,'shape') or not value.shape or value.shape[0]!=count):
                        raise DataError('DATA_INVALID',field,'known time-series count mismatch')
            lengths(episode.data)
            ep_metadata={'pool_key':f'demo_{self.owner._episode_ordinal}','official_success':episode.success,**plain(metadata or {})}
            sources = {}
            for camera, item in (media or {}).items():
                _id(camera)
                source = Path(item if isinstance(item, (str, Path)) else item['path'])
                sources[camera] = (source, _media_header(source, camera, count))
            stored = {}
            for camera, (source, header) in sources.items():
                target = media_folder / (camera + '.mp4')
                share_file(source, target, independent=independent_media)
                stored[camera] = {**header, 'path': target.relative_to(self.folder).as_posix(),
                                  'size_bytes': target.stat().st_size}
            self.handler.write_episode(episode)  # Installed official gzip/Tensor implementation.
            self.owner._episode_ordinal+=1
            self.owner._episode_ids.add(episode_id)
            self.rows[key]={'episode_id':episode_id,'num_frames':count,'metadata':ep_metadata,'media':stored}
            return key  # Pending, never a completion acknowledgement.
        except BaseException:
            self.failed = True
            shutil.rmtree(media_folder, ignore_errors=True)
            raise

    def commit(self):
        if self.published:return self.result
        if self.failed or self.closed:raise DataError('DATA_INCOMPLETE','segment','failed/closed segment cannot publish')
        try:
            self.owner._check_writer()
            self.handler.flush();self.handler.close();self.closed=True
            import h5py
            with h5py.File(self.folder/'data.hdf5','r') as f:
                if set(f['data'])!=set(self.rows):raise DataError('DATA_INCOMPLETE','header','unexpected partial Episode')
                for key,row in self.rows.items():
                    if int(f['data/'+key].attrs['num_samples'])!=row['num_frames']:raise DataError('DATA_INCOMPLETE',key,'known count mismatch')
            with (self.folder/'data.hdf5').open('rb') as f:os.fsync(f.fileno())
            metadata={'complete':True,'execution_identity':semantic_identity(self.owner.execution),'intent':self.claim,'episodes':self.rows,'episode_order':list(self.rows),'attempts':self.attempts}
            atomic_json(self.folder/'segment.json.gz',metadata,exclusive=True)
            for key, row in self.rows.items():
                for info in row['media'].values():
                    with (self.folder/info['path']).open('rb') as f:os.fsync(f.fileno())
                if row['media']:
                    _sync(self.folder/key)
            _sync(self.folder)
            self.owner._check_writer()
            target=_path(self.owner.root,self.claim['target'])
            os.rename(self.folder,target)
            self.owner._check_writer()
            self.owner.record.setdefault('published_segments', []).append(target.name)
            atomic_json(self.owner.root / 'run.json', self.owner.record)
            _sync(target.parent)
            self.published=True
            refs=tuple(NativeEpisode(row['episode_id'],target/'data.hdf5',key,row['num_frames'],row['metadata'],
                       {camera:{**info,'path':str(target/info['path'])} for camera,info in row['media'].items()},self.owner.root) for key,row in self.rows.items())
            self.result=PublishedSegment(target,refs)
            self.owner._pending.remove(self)
            if self.owner._publications is not None:
                self.owner._publications.add(target.name, metadata)
        except BaseException:
            self.failed = True
            self.owner._publications = None
            raise
        if callback := getattr(self.owner, 'attempt_published', None):
            for row in self.attempts:
                callback(row)
        return self.result

    def abort(self):
        if self.published:return
        try:
            if not self.closed:
                self.handler.close()
        finally:
            self.closed = True
            self.failed = True
            if self in self.owner._pending:
                self.owner._pending.remove(self)

    def discard_source_attempt(self, claim):
        """Remove a live Source retry before any Episode or outcome is published."""
        owner = self.owner
        owner._check_writer()
        ordinal = f'{owner._ordinal-1:08d}-{self.claim["intent_id"]}'
        if (owner.execution['stage'] != 'source' or self.closed or self.rows or self.attempts
                or owner._pending[-1:] != [self] or self.claim['target'] != f'segments/{ordinal}'):
            raise DataError('DATA_INVALID', 'discard', 'latest unpublished Source recording required')
        intent_id = self.claim['intent_id']
        number = claim['attempt']
        with _ledger(owner.root, mode='rw') as db:
            intent = _ledger_record(db.execute('SELECT record FROM intents WHERE intent_id=?', (intent_id,)))
            attempt = _ledger_record(db.execute('SELECT record FROM attempts WHERE attempt=?', (number,)))
            if claim['intent_id'] != intent_id or intent != self.claim or attempt != claim:
                raise DataError('REQUEST_CONFLICT', 'discard', 'recording claim changed')
            self.abort()
            shutil.rmtree(self.folder)
            _sync(self.folder.parent)
            db.execute('DELETE FROM intents WHERE intent_id=?', (intent_id,))
            db.execute('DELETE FROM attempts WHERE attempt=?', (number,))
        owner._ordinal -= 1


def _inactive(root):
    import fcntl
    lock = (root / '.writer.lock').open('rb')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException as exc:
        lock.close()
        if isinstance(exc, BlockingIOError):
            raise DataError('RUN_ACTIVE', str(root), 'source writer is still active') from exc
        raise
    return lock


def history(root, *, require_final=False):
    root=Path(root)
    if not require_final and not root.exists():
        return []  # Progress can be queried before collection starts.
    record = read_json(root / 'run.json')
    return _history(root, record, require_final=require_final)


def _history(root, record, *, require_final=False, recovering=False):
    rows = []
    if require_final and record.get('closed') is not True:
        raise DataError('RUN_ACTIVE', str(root), '평가 기록이 아직 종료되지 않았습니다')
    _check_published_segments(root, record)
    for path in sorted((root/'segments').glob('*/segment.json.gz')):rows.extend(read_json(path)['attempts'])
    published = {row['attempt']:row['intent_id'] for row in rows} if require_final else None
    rows.extend(_interrupted_attempts(root, published=published, record=record, recovering=recovering))
    numbers=[row['attempt'] for row in rows]
    if len(set(numbers))!=len(numbers):raise DataError('DATA_INVALID','attempts','duplicate attempt history')
    return sorted(rows,key=lambda row:row['attempt'])


def _interrupted_attempts(root, *, published=None, record=None, recovering=False):
    """For final comparisons, reconcile published attempts with the allocation ledger."""
    def interrupted(claims, attempts):
        if published is not None:
            for claim in claims:
                if claim['state'] == 'claimed' and not _path(root, claim['target']).is_dir():
                    raise DataError('NATIVE_STATE_UNKNOWN', str(root), '미확정 평가 기록이 있습니다')
        for row in attempts:
            if row['state'] == 'interrupted_unknown':
                yield {**row, 'status':'interrupted_unknown'}
            elif published is not None and published.pop(row['attempt'], None) != row['intent_id']:
                raise DataError('NATIVE_STATE_UNKNOWN', str(root), '평가 시도와 게시 결과가 일치하지 않습니다')
        if published:
            raise DataError('DATA_PARTIAL', str(root), '게시된 평가 시도의 원장 기록이 없습니다')

    if not (root / 'collection.sqlite3').is_file():
        # Both directories were created at run initialization by the JSON writer.
        legacy = all((root / name).is_dir() for name in ('.claims', 'attempts'))
        if _requires_ledger_seal(record) or (published is not None and not legacy):
            raise DataError('DATA_PARTIAL', str(root), '평가 시도 원장 collection.sqlite3 누락')
        yield from interrupted((read_json(p) for p in (root/'.claims').glob('*.json')),
                               (read_json(p) for p in sorted((root/'attempts').glob('*.json'))))
        return
    with _ledger(root) as db:
        if _requires_ledger_seal(record):
            db.execute('BEGIN')
            _verify_ledger(record, db, recovering=recovering)
        claims = (decode_json(raw) for (raw,) in db.execute('SELECT record FROM intents')) if published is not None else ()
        yield from interrupted(claims, (decode_json(raw) for (raw,) in db.execute('SELECT record FROM attempts ORDER BY attempt')))


def _unresolved_claims(root, *, acknowledge=False):
    from .curation import EVALUATION_STAGES

    record = read_json(root/'run.json')
    completed = {row['attempt'] for row in _history(root, record, recovering=acknowledge)}
    finalize = False
    with _ledger(root, mode='rw' if acknowledge else 'ro') as db:
        intents = [row for (raw,) in db.execute('SELECT record FROM intents ORDER BY intent_id')
                   if (row := decode_json(raw))['state']=='claimed' and not _path(root,row['target']).is_dir()]
        attempts = [row for (raw,) in db.execute('SELECT record FROM attempts ORDER BY attempt')
                    if (row := decode_json(raw))['attempt'] not in completed]
        if acknowledge:
            finalize = (record['execution']['stage'] in EVALUATION_STAGES
                        and (bool(intents or attempts) or not record.get('closed')))
            if finalize:
                if _requires_ledger_seal(record):
                    _verify_ledger(record, db, recovering=True)
                record.update(closed=False, attempt_ledger_version=1, attempt_ledger=_ledger_seal(db))
            db.executemany('UPDATE intents SET record=? WHERE intent_id=?',
                           [(encoded({**r,'state':'interrupted_unknown'}),r['intent_id']) for r in intents])
            db.executemany('UPDATE attempts SET record=? WHERE attempt=?',
                           [(encoded({**r,'state':'interrupted_unknown'}),r['attempt']) for r in attempts])
            if finalize:
                # Publish both possible transaction states before SQLite commits.
                # Only an explicit recovery may finish an interrupted publication.
                record['pending_ledger'] = _ledger_seal(db)
                atomic_json(root/'run.json', record)
    if finalize:
        record.update(closed=True, attempt_ledger=record.pop('pending_ledger'))
        atomic_json(root/'run.json', record)
    return intents, attempts


def recover(root,*,acknowledge_interrupted=False):
    """Explicit recovery only, with no live owner and no automatic staging promotion."""
    root = Path(root).resolve()
    with _inactive(root):
        catalog = load_catalog(root)
        intents, attempts = _unresolved_claims(root, acknowledge=acknowledge_interrupted)
        return {'completed_episodes':len(catalog.episodes), 'unresolved_intents':[r['intent_id'] for r in intents],
                'interrupted_attempts':[r['attempt'] for r in attempts], 'acknowledged':acknowledge_interrupted,
                'staging_promoted':False}


def _validate_continuation(catalog,execution,*,allow_producer_update=False):
    old=catalog.execution
    required={'scene_identity','calibration','task_code','engine','recording','model_sha256','active_objects','partition','rng_policy'}
    if old.get('stage')in('datagen','simulation_evaluation'):required.add('seed')
    if old.get('stage')=='simulation_evaluation':required.update(('policy_identity','evaluation_contract'))
    if old.get('stage')=='datagen':required.update(('annotated_input','source_pool_order'))
    if not required<=old.keys() or any(old[k] is None for k in required) or old.get('archive_only') or (old['stage']=='datagen' and not old.get('ik')):raise DataError('RESUME_INCOMPATIBLE','execution','essential historical identity missing')
    if old['stage']=='source' and old.get('partition')!='unpartitioned':raise DataError('RESUME_INCOMPATIBLE','partition','partitioned Source cannot continue collection')
    if old['stage']=='datagen':
        ik=old['ik']
        if ik.get('solver')!='pinocchio_dls' or ik.get('policy')!='best_effort':raise DataError('RESUME_INCOMPATIBLE','ik','only fixed Pinocchio DLS + Best Effort continuation is supported')
        fields={'solver','policy','code_sha256','model_sha256','frame','joint_order','parameters','safety','seed_reference'}
        if not fields<=ik.keys() or any(ik[k] is None for k in fields):raise DataError('RESUME_INCOMPATIBLE','ik','complete explicit solver/code/model/frame/parameters/safety/seed binding required')
    from .workflow_migration import compatible_workflow, same_placement_after_module_move, same_ik_after_constant_move

    if not compatible_workflow(old, execution, append=allow_producer_update):
        raise DataError('RESUME_INCOMPATIBLE', 'execution',
                        'Changed collection contract fields: workflow_code / workflow_contract_version')
    # Compare the remaining execution contract separately. The original records
    # still identify their immutable producer segments through semantic_identity.
    provenance_fields = {'workflow_code', 'workflow_contract_version'}
    before = {key: value for key, value in old.items() if key not in provenance_fields}
    after = {key: value for key, value in execution.items() if key not in provenance_fields}
    if old['stage'] == 'datagen' and same_ik_after_constant_move(before['ik'], after.get('ik') or {}):
        before['ik'] = after['ik']
    if ('workflow_contract_version' not in old
            and same_placement_after_module_move(before.get('task_code'), after.get('task_code'),
                                                 execution.get('workflow_code', {}))):
        before['task_code'] = after['task_code']
    # Historical Source runners only executed Placement declarations. Unused
    # registry modules used to be hashed too; dropping those does not change
    # an identical declared placement whose actual module bytes still match.
    if old['stage']=='source'and before.get('placements')==after.get('placements')and not before.get('source_functions')and not after.get('source_functions'):
        prior=before.get('task_code',{});current=after.get('task_code',{})
        if current and set(current)<=set(prior)and all(prior[k]==v for k,v in current.items()):before['task_code']=dict(current)
    if old['stage'] not in ('source','datagen','simulation_evaluation') or semantic_identity(before)!=semantic_identity(after):raise DataError('RESUME_INCOMPATIBLE','execution','Changed collection contract fields: '+', '.join(k for k in set(before)|set(after)if k not in('max_attempts','target_successes','episodes')and before.get(k)!=after.get(k)))
    attempts=history(catalog.root)
    success_ids=[row.get('episode_id') for row in attempts if row['status']=='success' or (old['stage']=='simulation_evaluation' and row['status']=='failure' and row.get('episode_id') is not None)]
    if set(success_ids)!={ep.episode_id for ep in catalog.episodes} or len(success_ids)!=len(catalog.episodes):raise DataError('RESUME_INCOMPATIBLE','history','accepted attempts and completed Episodes disagree or history is missing')
    if execution.get('max_attempts',10**18)<max((row['attempt'] for row in attempts),default=0):raise DataError('RESUME_INCOMPATIBLE','max_attempts','budget below consumed global attempts')
    if execution.get('target_successes',execution.get('episodes',10**18))<len(catalog.episodes):raise DataError('RESUME_INCOMPATIBLE','target','cumulative target below completed Episodes')
    return attempts


def resume_to(previous,output,execution,*,independent=False):
    """Reuse closed official segments in a new run, never append to an old file."""
    previous=Path(previous).resolve();lock=_inactive(previous)
    try:
        catalog=load_catalog(previous);old=catalog.execution
        attempts = _validate_continuation(catalog,execution)
        if recover_unlocked(previous):raise DataError('NATIVE_STATE_UNKNOWN','resume','unresolved execution intent/attempt; explicit recovery acknowledgement required')
        prior_record = read_json(previous/'run.json')
        ancestry = None
        if old['stage'] == 'simulation_evaluation':
            origins, partial = evaluation_sources(catalog, record=prior_record)
            ancestry = dict(ancestors=origins if attempts else [], inherited_attempts=len(attempts),
                            partial=bool(attempts) and partial)
        run = NativeRun(output, execution, metadata=catalog.metadata, parent=vars(catalog.identity),
                        evaluation_ancestry=ancestry)
        try:
            producer_history=list(prior_record.get('execution_history', []))
            # A recognized source move changes the current producer hash.
            # Linked segment headers still identify the original producer.
            old_identity=semantic_identity(old)
            if (old_identity!=semantic_identity(execution)
                    and not any(semantic_identity(item)==old_identity for item in producer_history)):
                producer_history.append(old)
            if execution['stage'] == 'simulation_evaluation':
                with _ledger(previous) as db:
                    db.execute('BEGIN')
                    if _requires_ledger_seal(prior_record):
                        _verify_ledger(prior_record, db)
                    run.record['attempt_ledger'] = _ledger_seal(db)
            if producer_history:
                run.record['execution_history']=producer_history
            if producer_history or 'attempt_ledger' in run.record:
                atomic_json(run.root/'run.json',run.record)
            for folder in (previous/'segments').iterdir():
                if not folder.is_dir():continue
                target=run.root/'segments'/folder.name;staging=run.root/'.staging'/('clone-'+folder.name);staging.mkdir()
                for path in folder.rglob('*'):
                    if path.is_file():share_file(path,staging/path.relative_to(folder),independent=independent)
                _sync(staging);os.rename(staging,target);_sync(target.parent)
            with _ledger(previous) as source, closing(sqlite3.connect(run.root / 'collection.sqlite3')) as target_db:
                source.backup(target_db)
            run._ordinal = _next_segment_ordinal(run.root)
            run._episode_ordinal=len(catalog.episodes)
            run._episode_ids={ep.episode_id for ep in catalog.episodes}
            run.record['published_segments'] = sorted(folder.name for folder in (run.root/'segments').iterdir() if folder.is_dir())
            atomic_json(run.root/'run.json',run.record)
            return run
        except BaseException:run.close();raise
    finally:lock.close()


def recover_unlocked(root):
    intents, attempts = _unresolved_claims(root)
    return intents + attempts


def import_hdf5(source,output,*,stage,groups=None,segment_episodes=10,execution=None,independent_media=False):
    """Explicit existing official/Common HDF5 -> official Native segments.

    No Workbench A-format compatibility. Original arrays retain their native names,
    dtype and phase; unsupported Tensor leaves and attrs are provenance only.
    """
    import h5py
    import torch
    EpisodeData,_=native_api();source=Path(source).resolve()
    if source==Path(output).resolve() or Path(output).resolve().is_relative_to(source.parent):
        raise DataError('OUTPUT_CONFLICT','output','separate validation/output space required')
    if type(segment_episodes) is not int or segment_episodes<1:raise DataError('DATA_INVALID','segment_episodes','positive count required')
    with h5py.File(source,'r') as f:
        names=sorted(f['data'],key=lambda name:int(name.split('_')[-1])) if groups is None else list(groups)
        if not names or len(set(names))!=len(names) or not set(names)<=set(f['data']):raise DataError('DATA_INVALID','groups','empty/duplicate/missing native Episodes')
        root_metadata={'source_sha256':file_sha256(source),'source_root_attrs':plain(dict(f.attrs)),
                       'source_data_attrs':plain(dict(f['data'].attrs)),'source_pool_order':list(f['data'])}
        extra={}
        def external(name,node):
            if name=='data' or name.startswith('data/'):return
            extra[name]={'attrs':plain(dict(node.attrs))}
            if isinstance(node,h5py.Dataset):extra[name]['value']=plain(node[()])
        f.visititems(external);root_metadata['source_other_groups']=extra
        cfg=execution or {'stage':stage,'archive_only':True,'identity_availability':'recorded legacy Metadata only; exact runtime Resume not established'}
        with NativeRun(output,cfg,metadata=root_metadata) as run:
            segment=None
            for index,name in enumerate(names):
                if index%segment_episodes==0:segment=run.segment(f'import-{index:08d}',request={'source_sha256':root_metadata['source_sha256'],'groups':names[index:index+segment_episodes]})
                group=f['data/'+name];arrays={};unsupported={}
                def collect(key,node):
                    if not isinstance(node,h5py.Dataset):return
                    if node.is_virtual or node.external:raise DataError('DATA_INVALID',key,'external/virtual arrays require explicit resolution')
                    value=node[()]
                    if value.dtype.kind in 'biufc':arrays[key]=torch.from_numpy(value)
                    else:unsupported[key]=plain(value)
                group.visititems(collect)
                data={}
                for key,value in arrays.items():
                    target=data;parts=key.split('/')
                    for part in parts[:-1]:target=target.setdefault(part,{})
                    target[parts[-1]]=value
                ep=EpisodeData();ep.data=data
                if 'seed' in group.attrs:ep.seed=int(group.attrs['seed'])
                if 'success' in group.attrs:ep.success=bool(group.attrs['success'])
                attrs=plain(dict(group.attrs));videos=json.loads(group.attrs.get('external_videos','{}'))
                media={camera:_path(source.parent,info['file']) for camera,info in videos.items()}
                segment.write_episode(ep,episode_id=name,metadata={'pool_key':name,'legacy_attributes':attrs,'non_tensor_arrays':unsupported,
                    'requested_applied_availability':'only recorded fields; missing telemetry is not reconstructed',
                    'event_phase':'original pre-step stored boundary; post-step latch/manual mark not shifted'},media=media,independent_media=independent_media)
                if (index+1)%segment_episodes==0 or index==len(names)-1:segment.commit()
        return load_catalog(run.root)


def import_canonical(source,output,*,stage,episode_ids=None,segment_episodes=10,independent_media=False):
    """One-shot original Canonical NPY import, not a runtime compatibility reader.

    No FK, frame reinterpretation, MiniVLA model or guessed simulation initial state.
    """
    import torch
    EpisodeData,_=native_api();source=Path(source).resolve();output=Path(output).resolve()
    if output.is_relative_to(source) or source.is_relative_to(output):raise DataError('OUTPUT_CONFLICT','output','separate output space required')
    manifest=read_json(source/'manifest.json')
    if manifest.get('schema_version')!=1:raise DataError('SCHEMA_UNSUPPORTED','manifest','explicit original Canonical /1 required')
    by_id={row['id']:row for row in manifest['episodes']};ids=list(by_id) if episode_ids is None else list(episode_ids)
    if not ids or len(set(ids))!=len(ids) or not set(ids)<=by_id.keys():raise DataError('DATA_INVALID','episodes','invalid original selection')
    metadata={'canonical_manifest':manifest,'source_manifest_sha256':file_sha256(source/'manifest.json')}
    if (source/'project_provenance.json').is_file():metadata['project_provenance']=read_json(source/'project_provenance.json')
    with NativeRun(output,{'stage':stage,'archive_only':True},metadata=metadata) as run:
        for i,id_ in enumerate(ids):
            if i%segment_episodes==0:segment=run.segment(f'import-{i:08d}')
            row=by_id[id_];folder=_path(source,row['path']);arrays={p.name:np.load(p,allow_pickle=False) for p in sorted(folder.glob('*.npy'))}
            if not {'raw_state.npy','raw_action.npy','timestamp.npy'}<=arrays.keys():raise DataError('DATA_INVALID',id_,'explicit raw model arrays/time required')
            paths={'raw_state.npy':'obs/policy/joint_pos','raw_action.npy':'actions','timestamp.npy':'obs/timestamp'}
            paths.update({name:'obs/legacy/'+Path(name).stem for name in arrays if name not in paths})
            data={}
            for name,value in arrays.items():
                if value.dtype.kind not in 'biuf':raise DataError('DATA_INVALID',name,'numeric original arrays required')
                d=data;parts=paths[name].split('/')
                for part in parts[:-1]:d=d.setdefault(part,{})
                d[parts[-1]]=torch.from_numpy(value)
            extras={p.stem:read_json(p) for p in folder.glob('*.json')}
            ep=EpisodeData();ep.data=data
            success=extras.get('outcome',{}).get('success')
            if isinstance(success,bool):ep.success=success
            segment.write_episode(ep,episode_id=id_,metadata={'canonical_entry':row,'original_json':extras,'array_paths':paths,
                'recorded_policy_units':manifest.get('units'),'pool_key':id_,'replay_resume_available':False,
                'action_semantics':'original raw model joint targets; not Mimic TCP deltas; no missing datagen_info synthesized'},
                media={camera:_path(folder,info['file']) for camera,info in row.get('videos',{}).items()},independent_media=independent_media)
            if (i+1)%segment_episodes==0 or i==len(ids)-1:segment.commit()
    return load_catalog(run.root)


def collection_settings(options, output, *, stage, resume_dataset=None):
    """Resolve additional counts against the same run the writer will continue."""
    settings = dict(options)
    previous = output if settings.get('resume') else resume_dataset
    count = len(load_catalog(previous).episodes) if previous is not None else 0
    if previous is not None or 'num_episodes' in settings:
        settings['previous_episodes'] = count
    target = 'episodes' if stage == 'source' else 'target_successes'
    if 'num_episodes' not in settings:
        # Legacy targets and budgets are already cumulative.
        if previous is not None and settings[target] <= count:
            raise ValueError('Cumulative target must exceed previous completed count')
        return settings
    settings[target] = count + settings['num_episodes']
    if stage == 'datagen' and previous is not None:
        attempt = max((row['attempt'] for row in history(previous)), default=0)
        # A killed in-flight attempt also consumes its allocated number.
        with _ledger(previous) as db:
            attempt = max(attempt, _last_attempt(db))
        settings['max_attempts'] += attempt
    settings['requested_additions'] = settings['num_episodes']
    return settings


def task_object_ids(execution):
    """Recorded task targets; old recordings use their explicit placement list."""
    if 'task_objects'in execution:
        names=execution['task_objects']
        if not isinstance(names,(list,tuple))or any(not isinstance(name,str)or not name for name in names):
            raise DataError('DATA_INVALID','task_objects','Expected recorded object IDs')
        return tuple(dict.fromkeys(names))
    placements=execution.get('placements',{})
    names=[name[len('objects.'):-len('.placement')]for name in placements if name.startswith('objects.')and name.endswith('.placement')]
    return tuple(names or execution.get('active_objects',()))
