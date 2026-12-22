"""Durable Worker command and event journals."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import fcntl
import json
import os
import re
import sqlite3
import struct
import time
import uuid

from .recipe import RecipeError, _bytes, _plain


class RunError(RecipeError):pass

def _fail(code,field,reason):raise RunError(code,field,reason)

def _identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}',value) or value in ('.','..'):_fail('REQUEST_INVALID','id','safe non-path identifier required')
    return value

def _sync(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

@contextmanager
def _directory_lock(path):
    """Serialize short journal transactions on a stable directory inode."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        bound = os.fstat(fd)
        current = Path(path).stat()
        if (bound.st_dev, bound.st_ino) != (current.st_dev, current.st_ino):
            _fail('RUN_STATE_UNKNOWN', 'run', f'실행 디렉터리가 교체되었습니다 · {path}')
        yield
    finally:
        os.close(fd)


def _atomic(path,value):
    temp=path.with_name('.'+path.name+'.'+uuid.uuid4().hex)
    try:
        with temp.open('xb') as f:f.write(_bytes(value));f.flush();os.fsync(f.fileno())
        os.replace(temp,path);_sync(path.parent)
    finally:temp.unlink(missing_ok=True)

def _exclusive(path,value):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,'wb') as f:f.write(_bytes(value));f.flush();os.fsync(f.fileno())
    finally:_sync(path.parent)

def _decode(raw):
    def unique(pairs):
        out={}
        for key,value in pairs:
            if key in out:raise ValueError('duplicate JSON key')
            out[key]=value
        return out
    data=json.loads(raw,object_pairs_hook=unique);_bytes(data);return data

def _read(path):
    try:
        return _decode(path.read_bytes())
    except FileNotFoundError as exc:
        raise RunError('RUN_STATE_UNKNOWN', 'run', f'실행 기록 누락 · {path}') from exc
    except (OSError,ValueError,TypeError) as exc:raise RunError('RUN_STATE_UNKNOWN',str(path),'missing/incomplete state') from exc

@dataclass(frozen=True)
class RunStatus:
    status:str
    phase:str
    progress:object
    last_event_seq:int
    error:object=None
    exit_code:int|None=None
    process_error:object=None


def read_status(run_dir):
    path=Path(run_dir);data=_read(path/'run.json');error=data.get('error');status=data['status'];phase=data['phase']
    exit_code=None;process_error=None
    if (path/'process_exit.json').is_file():
        try:
            observed=_read(path/'process_exit.json')
            if not isinstance(observed,dict) or type(observed.get('exit_code')) is not int:raise ValueError('unobserved exit')
            exit_code=observed['exit_code']
            if exit_code!=0:process_error={'code':'WORKER_EXIT_NONZERO','message':f'worker process exited with {exit_code}'}
        except (RunError,ValueError):process_error={'code':'WORKER_EXIT_UNKNOWN','message':'worker process exit record is incomplete/invalid'}
    identity=data.get('worker_identity')
    spawn=_read(path/'spawn.json') if (path/'spawn.json').is_file() else {}
    if identity is None:identity=spawn.get('process_identity')
    if status not in ('completed','cancelled','failed') and identity is None and spawn.get('identity_unobservable'):
        return RunStatus('unknown','unknown',data.get('progress',{}),data.get('last_event_seq',0),{'code':'RUN_STATE_UNKNOWN','message':'spawned process identity was not observable','effect':'unknown','issues':[]},exit_code,process_error)
    if status not in ('completed','cancelled','failed') and identity:
        try:
            raw=Path(f"/proc/{identity['pid']}/stat").read_text().rsplit(')',1)[1].split()
            alive=raw[0]!='Z' and raw[19]==identity['start_ticks'] and Path('/proc/sys/kernel/random/boot_id').read_text().strip()==identity['boot_id']
        except (OSError,KeyError,IndexError):alive=False
        if not alive:status='unknown';phase='unknown';error={'code':'RUN_STATE_UNKNOWN','message':'worker identity no longer observable','effect':'unknown','issues':[]}
    return RunStatus(status,phase,data.get('progress',{}),data.get('last_event_seq',0),error,exit_code,process_error)


@dataclass(frozen=True)
class EventPage:
    items:tuple
    next_seq:int

@dataclass(frozen=True)
class CommandReceipt:
    command_id:str
    status:str
    applied_tick:int|None=None
    reason:str|None=None

def _update_event_context(state,payload):
    context={k:payload[k] for k in ('episode_id','env_index','tick') if k in payload}
    state['context'].update(context)
    if 'env_index' in context:
        state.setdefault('env_contexts',{}).setdefault(context['env_index'],{}).update(context)

def _append_event(run_dir,state,kind,payload):
    seq=state['seq']+1;event={'protocol_version':1,'run_id':run_dir.name,'seq':seq,'kind':kind,'payload':_plain(payload)}
    raw=_bytes(event)
    if len(raw)>65536 and kind=='status' and 'per_env' in payload.get('progress', {}):
        # Large vectors expose the complete snapshot through run.json.
        progress = {k: v for k,v in event['payload']['progress'].items() if k!='per_env'}
        event['payload']['progress'] = {**progress, 'per_env_in_run_record': True}
        raw = _bytes(event)
    if len(raw)>65536:_fail('PROTOCOL_INVALID','event','control message exceeds 64KiB; images use Preview channel')
    with (run_dir/'events.jsonl').open('ab') as stream:
        offset=stream.tell();stream.write(raw+b'\n');stream.flush();os.fsync(stream.fileno())
    with (run_dir/'events.idx').open('ab') as index:index.write(struct.pack('<Q',offset));index.flush();os.fsync(index.fileno())
    with _directory_lock(run_dir):
        state['seq']=seq;current=_read(run_dir/'run.json');current['last_event_seq']=seq
        if kind=='status':
            for key in ('status','phase','progress'):
                if key in payload:current[key]=_plain(payload[key])
            _update_event_context(state,payload)
        if state.get('preview') is not None:current['latest_preview']=state['preview']
        _atomic(run_dir/'run.json',current)
    return event

def read_events(run_dir,after_seq=0,limit=200):
    if type(after_seq) is not int or after_seq<0 or type(limit) is not int or not 1<=limit<=1000:_fail('PROTOCOL_INVALID','page','invalid seq/limit')
    root=Path(run_dir);path=root/'events.idx'
    if not path.exists():return EventPage((),after_seq)
    size=path.stat().st_size
    if size%8:_fail('RUN_STATE_UNKNOWN','events.idx','incomplete event index')
    count=size//8
    if after_seq>count:_fail('PROTOCOL_INVALID','after_seq','beyond recorded stream')
    if after_seq==count:return EventPage((),after_seq)
    rows=[]
    with path.open('rb') as index,(root/'events.jsonl').open('rb') as stream:
        index.seek(after_seq*8);offset=struct.unpack('<Q',index.read(8))[0];stream.seek(offset)
        for expected in range(after_seq+1,min(count,after_seq+limit)+1):
            raw=stream.readline(65538)
            try:row=json.loads(raw)
            except ValueError as exc:raise RunError('RUN_STATE_UNKNOWN','events','incomplete event') from exc
            if type(row.get('protocol_version')) is not int or row['protocol_version']!=1 or type(row.get('seq')) is not int or row['seq']!=expected or row['run_id']!=root.name:_fail('PROTOCOL_INVALID','event','stream identity/sequence mismatch')
            rows.append(row)
    return EventPage(tuple(rows),after_seq+len(rows))

def _journal_file(path):
    if path.is_symlink():
        _fail('RUN_STATE_UNKNOWN', 'control.sqlite3', '명령 저장소 링크로 교체됨')
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return [stat.st_dev, stat.st_ino]


@contextmanager
def _command_store(root, *, create=False, update=False):
    """Under the directory lock, bind this run to one journal and its latest commit."""
    path = Path(root) / 'control.sqlite3'
    record_path = Path(root) / 'run.json'
    record = _read(record_path)
    expected = record.get('command_store')
    identity = _journal_file(path)
    if 'command_store' in record and (not isinstance(expected, dict) or not expected.get('id')
                                      or type(expected.get('revision')) is not int):
        _fail('RUN_STATE_UNKNOWN', 'control.sqlite3', '명령 저장소 소유 정보가 잘못되었습니다')
    if expected is not None and (not identity or identity != expected.get('file')):
        _fail('RUN_STATE_UNKNOWN', 'control.sqlite3', '명령 저장소가 삭제되거나 교체되었습니다')
    if not create and identity is None:
        yield None
        return
    mode = 'rwc' if create and identity is None else 'rw' if create or update else 'ro'
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=' + mode, uri=True)) as db:
            identity = identity or _journal_file(path)
            with db:
                db.execute('BEGIN IMMEDIATE' if create or update else 'BEGIN')
                if expected is None:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                        _fail('RUN_STATE_UNKNOWN', 'control.sqlite3', '실행에 연결되지 않은 명령 저장소')
                    if not create:  # Interrupted first transaction, no command committed.
                        yield None
                        return
                    db.execute('CREATE TABLE commands (seq INTEGER PRIMARY KEY, command_id TEXT UNIQUE NOT NULL, '
                               'envelope BLOB NOT NULL, receipt BLOB)')
                    db.execute('CREATE TABLE journal (id TEXT PRIMARY KEY, revision INTEGER NOT NULL)')
                    store_id, revision = uuid.uuid4().hex, 0
                    db.execute('INSERT INTO journal VALUES (?, ?)', (store_id, revision))
                else:
                    store_id, revision = expected['id'], expected['revision']
                    if db.execute('SELECT id, revision FROM journal').fetchall() != [(store_id, revision)]:
                        _fail('RUN_STATE_UNKNOWN', 'control.sqlite3', '명령 저장소 ID 또는 커밋 순번 불일치')
                yield db
                if identity != _journal_file(path):
                    _fail('RUN_STATE_UNKNOWN', 'control.sqlite3', '명령 처리 중 저장소가 교체되었습니다')
                if db.total_changes:
                    db.execute('UPDATE journal SET revision = revision + 1')
            if db.total_changes:
                # A crash between commits leaves a detectable mismatch, never a fresh empty queue.
                record['command_store'] = dict(file=identity, id=store_id, revision=revision + 1)
                _atomic(record_path, record)
                if identity != _journal_file(path):
                    _fail('RUN_STATE_UNKNOWN', 'control.sqlite3', '명령 게시 중 저장소가 교체되었습니다')
    except sqlite3.Error as exc:
        raise RunError('RUN_STATE_UNKNOWN', 'control.sqlite3', f'명령 저장소 확인 실패 · {exc}') from exc


def commands_finished(root):
    """Check terminal receipts under the caller's journal lock, without creating a queue."""
    with _command_store(root) as db:
        if db is None:
            return not (root/'control.sqlite3').exists()
        for key, raw in db.execute('SELECT command_id, receipt FROM commands'):
            if raw is None:
                return False
            receipt = CommandReceipt(**_decode(raw))
            if receipt.command_id != key or receipt.status not in ('completed', 'rejected'):
                return False
        return True


def command_rows(root, after=0):
    """Read committed command envelopes in issue order without creating a store."""
    with _directory_lock(root), _command_store(root) as db:
        if after and (db is None or db.execute('SELECT COALESCE(MAX(seq),0) FROM commands').fetchone()[0] < after):
            _fail('RUN_STATE_UNKNOWN', 'control.sqlite3', '이미 읽은 명령 순번이 사라졌습니다')
        if db is None:
            return []
        rows = []
        for seq, key, data in db.execute(
                'SELECT seq, command_id, envelope FROM commands WHERE seq > ? ORDER BY seq', (after,)):
            row = _decode(data)
            if row.get('payload', {}).get('command_id') != key or row.get('seq') != seq:
                _fail('PROTOCOL_INVALID', 'command_id', 'stored command identity or sequence mismatch')
            rows.append(row)
        return rows


def _command_entry(db, command_id):
    row = db.execute('SELECT envelope, receipt FROM commands WHERE command_id = ?', (command_id,)).fetchone()
    if row is None:
        return None, None
    return _decode(row[0])['payload'], CommandReceipt(**_decode(row[1])) if row[1] else None


def _save_receipt(db, receipt):
    db.execute('UPDATE commands SET receipt = ? WHERE command_id = ?',
               (_bytes(_plain(receipt)), receipt.command_id))


def reject_undelivered(root, state):
    """Close the gap between the final poll and terminal status without inferring effects."""
    with _directory_lock(root), _command_store(root, update=True) as db:
        if db is None:
            return
        receipts = [CommandReceipt(_identifier(key), 'rejected', reason='run ended before delivery')
                    for key, in db.execute('SELECT command_id FROM commands '
                                           'WHERE seq > ? AND receipt IS NULL ORDER BY seq',
                                           (state['command_seq'],))]
        for receipt in receipts:
            _save_receipt(db, receipt)
    for receipt in receipts:
        _append_event(root, state, 'command_ack', _plain(receipt))


def _ack(run_dir,state,command_id,status,*,applied_tick=None,reason=None):
    receipt = CommandReceipt(_identifier(command_id),status,applied_tick,reason)
    with _directory_lock(run_dir), _command_store(run_dir, create=True) as db:
        command, previous = _command_entry(db, command_id)
        if command is None:
            _fail('PROTOCOL_INVALID','command_ack','unknown command')
        if previous and previous.status in ('completed', 'rejected'):
            if previous != receipt:
                _fail('REQUEST_CONFLICT','command_ack','different terminal acknowledgement')
            return previous
        _save_receipt(db, receipt)
    _append_event(run_dir,state,'command_ack',_plain(receipt))
    return receipt

_COMMANDS={'gripper_approve':{'proposal_sha256','target_raw','supervised','clear','stop_ready'},'cancel':{'reason'},'pause':set(),'resume':set(),'step':{'count','tick','target_rad'},'mark':{'event','frame'},'skip':{'reason'},'save':set(),'discard':{'reason'}}
_SESSION_COMMANDS={'session_snapshot':{'requested_ns','policy'},'session_disconnect':set(),'session_finish':set(),'teleop_stop':set(),
                   'teleop_start':{'request_id','requested_ns'},'session_import':{'snapshot_id'},'sim_joint_correction':{'enabled'}}
_SESSION_COMMANDS.update(p2_start=set(), p2_stop=set(), p2_cancel=set())
_COMMANDS.update(_SESSION_COMMANDS)
_COMMANDS['policy_approve'] = {'workspace_clear', 'emergency_stop_ready'}
_COMMANDS['calibration_response']={'prompt_id','response'}

_FRAME_PROGRESS_INTERVAL_S = .25


def _command(command):
    if not isinstance(command,dict) or set(command)-{'command_id','kind','payload','episode_id','env_index'}:_fail('PROTOCOL_INVALID','command','unknown envelope fields')
    _identifier(command.get('command_id'));kind=command.get('kind');payload=command.get('payload',{})
    if kind not in _COMMANDS or not isinstance(payload,dict) or set(payload)-_COMMANDS[kind]:_fail('PROTOCOL_INVALID','command','unsupported kind/payload fields')
    if kind=='calibration_response'and(set(payload)!={'prompt_id','response'}or not all(isinstance(payload[k],str)for k in payload)):_fail('PROTOCOL_INVALID',kind,'current prompt ID and text response required')
    if kind in _SESSION_COMMANDS and kind!='session_snapshot'and set(payload)!=_SESSION_COMMANDS[kind]:_fail('PROTOCOL_INVALID',kind,'exact session command fields required')
    if kind=='session_snapshot':
        if 'requested_ns'in payload and(type(payload['requested_ns'])is not int or payload['requested_ns']<=0):_fail('PROTOCOL_INVALID',kind,'positive integer request timestamp required')
        if 'policy'in payload and payload['policy']not in('observation','calibration'):_fail('PROTOCOL_INVALID',kind,'unknown capture policy')
    if kind=='teleop_start':
        _identifier(payload['request_id'])
        if type(payload['requested_ns']) is not int or payload['requested_ns'] <= 0:
            _fail('PROTOCOL_INVALID',kind,'Current Teleop click timestamp required')
    if kind=='session_import':_identifier(payload['snapshot_id'])
    if kind=='sim_joint_correction' and type(payload['enabled']) is not bool:
        _fail('PROTOCOL_INVALID',kind,'boolean enabled flag required')
    if kind=='gripper_approve' and (set(payload)!=_COMMANDS[kind] or not isinstance(payload.get('proposal_sha256'),str) or len(payload['proposal_sha256'])!=64 or type(payload.get('target_raw'))is not int or any(type(payload.get(k))is not bool for k in ('supervised','clear','stop_ready'))):_fail('PROTOCOL_INVALID','gripper_approve','Exact SHA/target and explicit safety confirmations required')
    if kind == 'policy_approve' and (set(payload) != _COMMANDS[kind] or any(type(value) is not bool for value in payload.values())):
        _fail('PROTOCOL_INVALID', kind, 'Explicit workspace and emergency-stop confirmations required')
    if kind=='step' and (type(payload.get('count')) is not int or not 1<=payload['count']<=1000):_fail('PROTOCOL_INVALID','step.count','expected 1..1000')
    if kind=='step' and payload.keys() != {'count'}:
        from .commands import valid_expert_step
        if not valid_expert_step(command):
            _fail('PROTOCOL_INVALID','step','교정에는 회차, 환경 0, 현재 tick, 유한한 6축 목표(rad)가 필요합니다.')
    if kind=='mark' and (not isinstance(payload.get('event'),str) or type(payload.get('frame')) is not int or payload['frame']<0):_fail('PROTOCOL_INVALID','mark','event and nonnegative frame required')
    if kind in ('mark','skip','save','discard') and not command.get('episode_id'):_fail('PROTOCOL_INVALID','episode_id','explicit target required')
    if 'episode_id' in command:_identifier(command['episode_id'])
    if 'env_index' in command and (type(command['env_index']) is not int or command['env_index']<0):_fail('PROTOCOL_INVALID','env_index','nonnegative integer required')
    if len(_bytes(command))>65536:_fail('PROTOCOL_INVALID','command','control payload exceeds 64KiB')
    if 'reason' in payload and not isinstance(payload['reason'],str):_fail('PROTOCOL_INVALID','reason','string required')
    return command

def verify_run_handle(handle):
    root = Path(handle.run_dir)
    record = _read(root / 'run.json')
    if (handle.run_id != root.name or handle.run_id != record.get('run_id', root.name)
            or handle.request_id != record.get('request_id')):
        _fail('REQUEST_CONFLICT', 'handle', '실행 식별자가 일치하지 않습니다')
    return record


def send_command(handle,command):
    command=_command(_plain(command));root=Path(handle.run_dir)
    verify_run_handle(handle)
    command_id = command['command_id']
    with _directory_lock(root):
        verify_run_handle(handle)
        return _enqueue_command(handle, root, command, command_id)


def _enqueue_command(handle, root, command, command_id):
    with _command_store(root, create=True) as db:
        previous, receipt = _command_entry(db, command_id)
        if previous is None:
            seq = db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM commands').fetchone()[0]
            envelope = {'protocol_version':1,'run_id':handle.run_id,'seq':seq,'kind':'command','payload':command}
            db.execute('INSERT INTO commands(seq,command_id,envelope) VALUES (?,?,?)',
                       (seq, command_id, _bytes(envelope)))
        elif previous != command:
            _fail('REQUEST_CONFLICT','command_id','same ID with different command')
        if receipt:
            return receipt
        if read_status(root).status in ('completed','failed','cancelled','unknown'):
            receipt = CommandReceipt(command_id,'rejected',reason='run is terminal or unknown')
            _save_receipt(db, receipt)
            return receipt
    return CommandReceipt(command_id,'queued')

def touch_session(handle,timestamp_ns):
    """Latest UI liveness only. User commands still use durable ACK transactions."""
    root=Path(handle.run_dir);record=_read(root/'run.json')
    stage = record.get('stage')
    if type(timestamp_ns)is not int or timestamp_ns<=0 or handle.run_id!=root.name or handle.request_id!=record.get('request_id') or stage not in('scene_capture','capture_session','paired_session','real_evaluation'):
        _fail('PROTOCOL_INVALID','heartbeat','Current session handle and monotonic timestamp required')
    verify_run_handle(handle)
    _atomic(root/'session-heartbeat.json',{'run_id':handle.run_id,'timestamp_ns':timestamp_ns})

def _poll_commands(root,state,stage,*,plan=None):
    # The worker owns a cursor even before its first command. Never gate reads on DB existence.
    rows = command_rows(root, state.get('command_seq', 0)) if 'command_seq' in state or (root / 'run.json').exists() else ()
    out = []
    allowed={'cancel'}|({'pause','resume','step'} if stage in ('source','annotation','datagen','simulation_evaluation','real_sim') else set())|({'mark','skip'} if stage=='annotation' else set())|({'save','discard'} if stage=='source' else set())
    if stage in('scene_capture','capture_session','paired_session'):allowed|=set(_SESSION_COMMANDS)
    if stage not in ('capture_session','paired_session'):
        allowed.discard('teleop_start')
    if stage == 'paired_session':
        allowed.difference_update(('session_snapshot', 'session_import'))
    else:
        allowed.difference_update(('sim_joint_correction','p2_start','p2_stop','p2_cancel'))
    if stage=='sdk_calibration':allowed.add('calibration_response')
    if plan is not None and plan.stage==stage and stage in('teleoperation','real_evaluation'):
        opts=plan.effective_settings['execution']
        if stage == 'real_evaluation' and opts.get('strategy') != 'base' and opts.get('mode') in ('execute', 'observe_only'):
            allowed.update(('save', 'discard', 'resume'))
        if stage == 'real_evaluation' and opts.get('mode') == 'execute' and opts.get('enable_motion') is True:
            allowed.add('policy_approve')
        if (opts.get('mode')=='gripper_once'and not opts.get('enable_motion')and plan.scene is not None
                and type(opts.get('max_gripper_delta_raw'))is int and opts['max_gripper_delta_raw']>0):
            # Dispatch only. The runner still validates the current proposal,
            # exact command mapping, device TTL and one-shot hardware capability.
            from .robot.configuration import gripper_command_id
            try:
                gripper_command_id(plan)
            except (KeyError, ValueError):
                pass  # Keep stop/cancel available even without a valid command binding.
            else:
                allowed.add('gripper_approve')
    for row in rows:
        if type(row.get('protocol_version')) is not int or row['protocol_version']!=1 or row.get('run_id')!=root.name or type(row.get('seq')) is not int or row['seq']<1:_fail('PROTOCOL_INVALID','command','stream identity/sequence mismatch')
        command=_command(row['payload']);cid=command['command_id']
        if cid in state['seen_commands']:continue
        if row['seq']<=state['command_seq']:_fail('PROTOCOL_INVALID','command','duplicate/out-of-order sequence')
        state['seen_commands'].add(cid);state['command_seq']=row['seq']
        reason=None
        if command['kind'] not in allowed:reason='command unsupported by this stage'
        if command['kind'] == 'step':
            opts = getattr(plan, 'effective_settings', {}).get('execution', {})
            expert = stage == 'simulation_evaluation' and 'expert_round' in opts
            if expert != ('target_rad' in command['payload']):
                reason = '전문가 목표는 교정 수집의 한 프레임에만 지정할 수 있습니다.'
        target_context=(state['env_contexts'].get(command.get('env_index'),{}) if 'env_contexts' in state and 'env_index' in command else state['context'])
        for key in ('episode_id','env_index'):
            if key in command and command[key]!=target_context.get(key):reason='command target is not the current Episode/environment'
        if stage == 'real_evaluation' and command['kind'] == 'resume' and not command.get('episode_id'):
            reason = 'resume requires the current Real Eval episode'
        if reason:_ack(root,state,cid,'rejected',reason=reason);continue
        _ack(root,state,cid,'accepted');out.append(command)
        if command['kind']=='cancel':_append_event(root,state,'status',{'status':'running','phase':'stopping'})
    # Only Studio sends the heartbeat before issuing its first approval.
    if allowed.intersection(('policy_approve','gripper_approve')) and not any(c['kind']=='cancel' for c in out):
        path = root / 'session-heartbeat.json'
        if path.exists() or state.get('supervised_ui'):
            state['supervised_ui'] = True
            heartbeat = _read(path) if path.is_file() else {}
            stamp = heartbeat.get('timestamp_ns')
            if (heartbeat.get('run_id') != root.name or type(stamp) is not int
                    or not 0 <= time.monotonic_ns() - stamp <= 3_000_000_000):
                _fail('SUPERVISION_LOST', 'heartbeat', '실물 실행 UI 연결 유실 · 추가 명령 차단')
    if stage in('scene_capture','capture_session','paired_session')and(root/'session-heartbeat.json').is_file():
        heartbeat=_read(root/'session-heartbeat.json')
        if heartbeat.get('run_id')!=root.name or type(heartbeat.get('timestamp_ns'))is not int:_fail('PROTOCOL_INVALID','heartbeat','Invalid session liveness')
        out.append({'kind':'session_heartbeat','command_id':'liveness','payload':{'timestamp_ns':heartbeat['timestamp_ns']}})
    return tuple(out)

def _stage_event(root,state,event):
    if not isinstance(event,dict) or set(event)!={'kind','payload'} or not isinstance(event['payload'],dict):_fail('PROTOCOL_INVALID','event','kind/payload required')
    kind=event['kind'];payload=event['payload'];_validate_event_payload(kind,payload);_bytes(payload)
    if kind=='command_ack':
        cid = _identifier(payload.get('command_id'))
        with _directory_lock(root), _command_store(root) as db:
            command, receipt = _command_entry(db, cid) if db is not None else (None, None)
        if receipt is None or receipt.status not in ('accepted','completed'):_fail('PROTOCOL_INVALID','command_ack','command must be accepted first')
        if payload.get('status')=='rejected':
            if set(payload)!={'command_id','status','reason'} or not isinstance(payload['reason'],str) or not payload['reason']:_fail('PROTOCOL_INVALID','command_ack','rejection reason required')
            return _ack(root,state,cid,'rejected',reason=payload['reason'])
        tick=payload.get('applied_tick')
        if payload.get('status')=='accepted'and command['kind']in('session_snapshot','session_import')and set(payload)=={'command_id','status'}:
            return _ack(root,state,cid,'accepted')
        if payload.get('status')!='completed' or (command['kind'] in ('mark','skip','step','save','discard') and (type(tick) is not int or tick<0)):_fail('PROTOCOL_INVALID','command_ack','completion/applied tick required')
        receipt = _ack(root,state,cid,'completed',applied_tick=tick)
        if command['kind'] == 'step' and state.get('stage') == 'annotation':
            # A manual step completes while playback is paused. Publish its
            # next status immediately, then resume coalescing that environment.
            env = command.get('env_index', state['context'].get('env_index'))
            state['frame_progress'].pop(env, None)
        book = state.get('attempt_progress')
        if book is not None and command['kind'] in ('pause', 'resume'):
            from .attempt_progress import update_progress
            target = command.get('env_index')
            for index, row in book['per_env'].items():
                if row['state'] in ('running', 'paused') and (target is None or index == target or state.get('vector_pause')):
                    row['state'] = 'paused' if command['kind'] == 'pause' else 'running'
            _append_event(root,state,'status',update_progress(state, {}))
        return receipt
    if kind=='preview':
        if set(payload)-{'camera','slot','generation','frame_index','time_s','env_index','shape','published_monotonic_ns'} or not {'camera','slot','generation','frame_index','time_s'}<=set(payload) or any(type(payload[k]) is not int or payload[k]<0 for k in ('slot','generation','frame_index')):_fail('PROTOCOL_INVALID','preview','metadata only; slot/generation/frame required')
        state['preview_seq']+=1;state['preview']={'protocol_version':1,'run_id':root.name,'seq':state['preview_seq'],'kind':kind,'payload':payload};return
    if kind not in ('status','log','error','episode_committed'):_fail('PROTOCOL_INVALID','kind','unknown worker event')
    if kind=='status' and (set(payload)-{'status','phase','progress','episode_id','env_index','tick'} or payload.get('status','running')!='running' or payload.get('phase','running') not in ('running','stopping')):_fail('PROTOCOL_INVALID','status','stage may report progress, not terminal completion')
    progress=state.get('frame_progress')
    if (progress is not None and kind=='status' and payload.get('phase','running')=='running'
            and {'progress','tick'}<=payload.keys()):
        # Only ticked telemetry is coalesced. Missing IDs denote a single
        # observation stream; unticked lifecycle transitions stay durable.
        env=payload.get('env_index')
        episode=payload.get('episode_id')
        now=time.monotonic()
        # Publish each manual frame, its policy handoff and the closing count.
        boundary = payload['progress'].get('expert_paused', False) is not False
        if (not boundary and env in progress and episode==progress[env]
                and now-state['last_frame_progress']<_FRAME_PROGRESS_INTERVAL_S):
            # Command validation still sees the current frame.
            from .attempt_progress import observe_frame
            _update_event_context(state,payload)
            observe_frame(state, payload)
            return
        # The status snapshot includes all observed environments. Lifecycle
        # edges (including each new episode or a manual step) stay immediate.
        if boundary:
            progress.pop(env,None)
        else:
            progress[env]=episode
        state['last_frame_progress']=now
    if kind=='episode_committed':
        from .data.publication import EpisodeCommitEvent
        if type(event) is not EpisodeCommitEvent or not event.verified():
            from .data.native import load_catalog,DatasetIdentity
            dataset=load_catalog(payload['dataset_path'],expected=DatasetIdentity(**payload['dataset_identity']))
            if not any(e.episode_id==payload['episode_id'] for e in dataset.episodes):_fail('PROTOCOL_INVALID','episode_id','not in a published Native segment')
    if kind=='status':
        from .attempt_progress import update_progress
        payload=update_progress(state,payload)
    return _append_event(root,state,kind,payload)

def _validate_event_payload(kind,payload):
    if kind=='log':
        if set(payload)-{'level','message','source'} or payload.get('level') not in ('debug','info','warning','error') or not isinstance(payload.get('message'),str):
            _fail('PROTOCOL_INVALID','log','level and string message required')
    elif kind=='status':
        if 'progress' in payload and not isinstance(payload['progress'],dict):_fail('PROTOCOL_INVALID','progress','counter mapping required')
        for key in ('env_index','tick'):
            if key in payload and (type(payload[key]) is not int or payload[key]<0):_fail('PROTOCOL_INVALID',key,'nonnegative integer required')
        if 'episode_id' in payload:_identifier(payload['episode_id'])
    elif kind=='preview':
        import math
        if not isinstance(payload.get('camera'),str) or not payload['camera'] or type(payload.get('time_s')) not in (int,float) or not math.isfinite(payload['time_s']):
            _fail('PROTOCOL_INVALID','preview','camera and finite recorded time required')
    elif kind=='error':
        if not isinstance(payload.get('code'),str) or not isinstance(payload.get('message'),str) or payload.get('effect') not in ('not_started','not_applied','applied','unknown'):
            _fail('PROTOCOL_INVALID','error','structured code/message/effect required')
    elif kind=='episode_committed':
        if set(payload)!={'dataset_path','dataset_identity','episode_id'} or not isinstance(payload['dataset_identity'],dict):
            _fail('PROTOCOL_INVALID','episode_committed','completed Dataset index identity required')
