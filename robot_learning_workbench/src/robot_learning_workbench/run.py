"""Local worker lifecycle, durable claims and JSON IPC; no launcher/service layer."""
from dataclasses import dataclass,field,replace
from pathlib import Path
from types import MappingProxyType
import fcntl
import importlib
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import uuid
from .recipe import RecipeError,Issue,read_recipe,verify_prepared_inputs,_plain,_bytes,_sha,_resolve


class RunError(RecipeError):pass

def _fail(code,field,reason):raise RunError(code,field,reason)
def _identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}',value) or value in ('.','..'):_fail('REQUEST_INVALID','id','safe non-path identifier required')
    return value

def _sync(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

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
    except (OSError,ValueError,TypeError) as exc:raise RunError('RUN_STATE_UNKNOWN',str(path),'missing/incomplete state') from exc


@dataclass(frozen=True)
class StartRequest:
    request_id:str
    recipe_path:Path
    expected_recipe_sha256:str
    expected_stage:str
    output_path:Path
    task_modules_path:Path|None=None
    expected_modules_sha256:str|None=None
    expected_prepared_sha256:str|None=None


@dataclass(frozen=True)
class WorkerRequest:
    request:StartRequest
    run_id:str
    run_dir:Path
    python_executable:str
    worker_token:str


@dataclass(frozen=True)
class RunHandle:
    run_id:str
    request_id:str
    run_dir:Path


@dataclass(frozen=True)
class RunStatus:
    status:str
    phase:str
    progress:object
    last_event_seq:int
    error:object=None
    exit_code:int|None=None
    process_error:object=None


@dataclass(frozen=True)
class StageResult:
    status:str
    output_refs:tuple=()
    completed_episodes:int=0
    attempt_summary:object=field(default_factory=dict)


@dataclass(frozen=True)
class RunResult:
    run_id:str
    status:str
    output_refs:tuple=()
    error:object=None


def _error(exc,effect=None):
    return {'code':getattr(exc,'code','WORKER_ERROR'),'message':str(exc),'issues':_plain(getattr(exc,'issues',())),
        'effect':effect or getattr(exc,'effect','unknown')}


def _status(path,status,phase,*,error=None,**extra):
    data=_read(path/'run.json') if (path/'run.json').exists() else {'progress':{},'last_event_seq':0}
    _atomic(path/'run.json',{**data,**extra,'status':status,'phase':phase,'error':error})


def _worker_identity():
    raw=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()
    return {'pid':os.getpid(),'start_ticks':raw[19],'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}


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


def _monitor(process,run_dir,*,execution_child=True):
    code=process.wait()
    try:
        current=_read(run_dir/'run.json')
        if not execution_child:
            worker_pid = (current.get('worker_identity') or {}).get('pid')
            # After the durable handoff, the launcher cannot report the child's
            # exit even if the child has not saved its identity yet.
            if worker_pid != process.pid and (worker_pid is not None or any(
                (run_dir / name).exists() for name in ('execution.launch', 'worker.claim', 'process_exit.json')
            )):
                return code
        if current['status'] not in ('completed','cancelled','failed'):
            _status(run_dir,'failed','terminal',error={'code':'WORKER_EXITED','message':f'worker exited with {code} before terminal record','issues':[],'effect':'unknown'})
    except (RunError,OSError):
        if not execution_child:return code
    # Shutdown is a separate fact; never rewrite a published terminal task result.
    if type(code) is int:
        _atomic(run_dir/'process_exit.json',{'exit_code':code,'pid':process.pid,'observed_at_ns':time.time_ns()})
    return code


def output_reservation_path(output):
    """Locate the durable reservation shared by CLI and session setup."""
    output = Path(output).resolve()
    return output.parent / ('.workbench-output-' + _sha(str(output).encode()) + '.json')


def _validate_output_boundaries(doc, output, run_root):
    for key, value in doc.spec.inputs.items():
        if key in ('repo_id', 'revision', 'scene_revision'):
            continue
        for item in value if isinstance(value, tuple) else (value,):
            if item.startswith('hf://'):
                continue
            source = _resolve(doc, item)
            boundary = source.parent if key == 'scene' and source.is_file() else source
            if output.is_relative_to(boundary) or run_root.is_relative_to(boundary):
                _fail('OUTPUT_EXISTS', 'output', 'immutable input boundary')


def _validate_resume_reservation(reservation, output):
    previous = Path(reservation['run_dir'])
    try:
        status = read_status(previous)
    except RunError:
        if previous.exists():
            raise
        from .data.native import DataError, _inactive
        try:
            with _inactive(output):
                pass
        except DataError as error:
            if error.code != 'RUN_ACTIVE':
                raise
            _fail('OUTPUT_EXISTS', 'output', 'previous Native writer is still active')
        except OSError as error:
            raise RunError('RUN_STATE_UNKNOWN', str(output), 'cannot verify that the Native writer is inactive') from error
    else:
        if status.status not in ('completed', 'cancelled', 'failed', 'unknown'):
            _fail('OUTPUT_EXISTS', 'output', 'reserved by another active run')


def start(request,*,run_root=None):
    _identifier(request.request_id)
    req=replace(request,recipe_path=Path(request.recipe_path).resolve(),output_path=Path(request.output_path).absolute(),
        task_modules_path=Path(request.task_modules_path).resolve() if request.task_modules_path else None)
    root=Path(run_root).resolve() if run_root else req.output_path.resolve().parent/'.workbench-runs'
    claim=root/'requests'/(_sha(req.request_id.encode())+'.json');pre_doc=None
    if not claim.exists():
        pre_doc=read_recipe(req.recipe_path,expected_stage=req.expected_stage)
        _validate_output_boundaries(pre_doc, req.output_path.resolve(), root)
    (root/'requests').mkdir(parents=True,exist_ok=True)
    payload=_sha(_bytes(req));run_id=uuid.uuid4().hex;run_dir=root/run_id
    try:fd=os.open(claim,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    except FileExistsError:
        old=_read(claim)
        if old.get('payload_sha256')!=payload:_fail('REQUEST_CONFLICT','request_id','same ID with different payload')
        if not old.get('run_id') or not old.get('run_dir') or not (Path(old['run_dir'])/'run.json').is_file():_fail('RUN_STATE_UNKNOWN','request_id','claim incomplete; no automatic restart')
        known=Path(old['run_dir']);status=_read(known/'run.json')
        if status['status'] not in ('completed','failed','cancelled') and not (known/'spawn.json').exists() and not (known/'worker.claim').exists():_fail('RUN_STATE_UNKNOWN','request_id','spawn acknowledgement missing; no automatic restart')
        return RunHandle(old['run_id'],req.request_id,Path(old['run_dir']))
    run_dir.mkdir();info={'run_id':run_id,'run_dir':str(run_dir),'payload_sha256':payload}
    with os.fdopen(fd,'wb') as f:f.write(_bytes(info));f.flush();os.fsync(f.fileno())
    _sync(claim.parent);_status(run_dir,'prepared','preparing',request_id=req.request_id,run_id=run_id,stage=req.expected_stage,claim_path=str(claim))
    try:
        doc=pre_doc or read_recipe(req.recipe_path,expected_stage=req.expected_stage)
        if doc.sha256!=req.expected_recipe_sha256:_fail('INPUT_CHANGED','recipe','saved YAML changed')
        output=(doc.base_dir/doc.spec.output['directory']).resolve()
        if output!=req.output_path.resolve():_fail('REQUEST_CONFLICT','output','must match saved Recipe')
        appending=doc.spec.stage in ('source','datagen') and doc.spec.execution.get('resume',False)
        if output.exists() and not appending:_fail('OUTPUT_EXISTS','output','new output required')
        if appending:
            from .data.native import load_catalog
            existing=load_catalog(output)
            expected_engine='isaac' if doc.spec.engine=='isaaclab' else doc.spec.engine
            if existing.kind!='native' or existing.execution.get('stage')!=doc.spec.stage or existing.execution.get('engine')!=expected_engine:_fail('RESUME_INCOMPATIBLE','output','matching recording stage/engine required')
        if (doc.spec.objects or doc.spec.functions) and (req.task_modules_path is None or req.expected_modules_sha256 is None):_fail('TASK_MODULES_INVALID','task_modules','explicit list and expected bytes SHA required')
        output.parent.mkdir(parents=True,exist_ok=True)
        reservation=output_reservation_path(output)
        with reservation.with_suffix('.lock').open('a+b') as reservation_lock:
            fcntl.flock(reservation_lock,fcntl.LOCK_EX)
            if reservation.exists():
                old=_read(reservation)
                if not appending:
                    _fail('OUTPUT_EXISTS','output','already reserved; choose a new output directory')
                _validate_resume_reservation(old, output)
                _atomic(reservation,info)
            else:_exclusive(reservation,info)
        for folder in ('commands','acks'):(run_dir/folder).mkdir()
        wire=WorkerRequest(req,run_id,run_dir,sys.executable,uuid.uuid4().hex);_atomic(run_dir/'worker_request.json',_plain(wire))
        info['worker_request_sha256']=_sha((run_dir/'worker_request.json').read_bytes());_atomic(claim,info)
        with (run_dir/'stdout.log').open('ab',buffering=0) as log:
            process=subprocess.Popen([sys.executable,'-B','-m','robot_learning_workbench.cli','worker','--monitor',str(run_dir)],env=_worker_environment(doc.spec),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,close_fds=True)
        spawn={'worker_token':wire.worker_token,'process_spawn_returned':True,'exit_monitored':True}
        if type(getattr(process,'pid',None)) is int:
            try:
                stat=Path(f'/proc/{process.pid}/stat').read_text().rsplit(')',1)[1].split()
                spawn['process_identity']={'pid':process.pid,'start_ticks':stat[19],'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
            except OSError:spawn['identity_unobservable']=True
        _atomic(run_dir/'spawn.json',spawn)
        # The existing CLI worker owns the exit monitor; this starter may exit first.
        if hasattr(process,'wait'):threading.Thread(target=_monitor,args=(process,run_dir),kwargs={'execution_child':False},daemon=True).start()
        return RunHandle(run_id,req.request_id,run_dir)
    except Exception as exc:
        _status(run_dir,'failed','terminal',error=_error(exc,'not_started'));raise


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


def load_worker_request(run_dir):
    path=Path(run_dir).resolve();data=_read(path/'worker_request.json');req=data['request']
    for key in ('recipe_path','output_path','task_modules_path'):
        if req.get(key) is not None:req[key]=Path(req[key])
    return WorkerRequest(StartRequest(**req),data['run_id'],Path(data['run_dir']),data['python_executable'],data['worker_token'])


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


def read_preview(run_dir):return _read(Path(run_dir)/'run.json').get('latest_preview')


def _ack(run_dir,state,command_id,status,*,applied_tick=None,reason=None):
    path=run_dir/'acks'/(_identifier(command_id)+'.json');receipt=CommandReceipt(command_id,status,applied_tick,reason)
    if path.exists():
        old=_read(path)
        if old['status'] in ('completed','rejected'):
            if old!=_plain(receipt):_fail('REQUEST_CONFLICT','command_ack','different terminal acknowledgement')
            return CommandReceipt(**old)
    _atomic(path,_plain(receipt));_append_event(run_dir,state,'command_ack',_plain(receipt));return receipt


_COMMANDS={'gripper_approve':{'proposal_sha256','target_raw','supervised','clear','stop_ready'},'cancel':{'reason'},'pause':set(),'resume':set(),'step':{'count'},'mark':{'event','frame'},'skip':{'reason'},'save':set(),'discard':{'reason'}}
_SESSION_COMMANDS={'session_snapshot':{'requested_ns','policy'},'session_disconnect':set(),'session_finish':set(),'teleop_stop':set(),
                   'teleop_start':set(),'session_import':{'snapshot_id'},'sim_joint_correction':{'enabled'}}
_COMMANDS.update(_SESSION_COMMANDS)
_COMMANDS['policy_approve'] = {'workspace_clear', 'emergency_stop_ready'}
_PRECISION_COMMANDS={'precision_select':{'joint'},'precision_record':{'joint','angle_rad'},'precision_save':{'path','overwrite'},'precision_remove':{'reference_id'}}
_COMMANDS.update(_PRECISION_COMMANDS)
_COMMANDS['calibration_response']={'prompt_id','response'}


def _command(command):
    if not isinstance(command,dict) or set(command)-{'command_id','kind','payload','episode_id','env_index'}:_fail('PROTOCOL_INVALID','command','unknown envelope fields')
    _identifier(command.get('command_id'));kind=command.get('kind');payload=command.get('payload',{})
    if kind not in _COMMANDS or not isinstance(payload,dict) or set(payload)-_COMMANDS[kind]:_fail('PROTOCOL_INVALID','command','unsupported kind/payload fields')
    if kind=='calibration_response'and(set(payload)!={'prompt_id','response'}or not all(isinstance(payload[k],str)for k in payload)):_fail('PROTOCOL_INVALID',kind,'current prompt ID and text response required')
    if kind in _SESSION_COMMANDS and kind!='session_snapshot'and set(payload)!=_SESSION_COMMANDS[kind]:_fail('PROTOCOL_INVALID',kind,'exact session command fields required')
    if kind=='session_snapshot':
        if 'requested_ns'in payload and(type(payload['requested_ns'])is not int or payload['requested_ns']<=0):_fail('PROTOCOL_INVALID',kind,'positive integer request timestamp required')
        if 'policy'in payload and payload['policy']not in('observation','calibration'):_fail('PROTOCOL_INVALID',kind,'unknown capture policy')
    if kind=='session_import':_identifier(payload['snapshot_id'])
    if kind=='sim_joint_correction' and type(payload['enabled']) is not bool:
        _fail('PROTOCOL_INVALID',kind,'boolean enabled flag required')
    if kind in _PRECISION_COMMANDS:
        import math
        from .robot.calibration import JOINTS
        if set(payload)!=_PRECISION_COMMANDS[kind]:_fail('PROTOCOL_INVALID',kind,'exact Precision command fields required')
        if 'joint'in payload and payload['joint']not in JOINTS:_fail('PROTOCOL_INVALID',kind,'named joint required')
        if 'angle_rad'in payload and(type(payload['angle_rad'])not in(int,float)or not math.isfinite(payload['angle_rad'])):_fail('PROTOCOL_INVALID',kind,'finite reference angle required')
        if kind=='precision_save'and(not isinstance(payload['path'],str)or not payload['path'].strip()or type(payload['overwrite'])is not bool):_fail('PROTOCOL_INVALID',kind,'Precision file path and explicit overwrite flag required')
        if kind=='precision_remove':_identifier(payload['reference_id'])
    if kind=='gripper_approve' and (set(payload)!=_COMMANDS[kind] or not isinstance(payload.get('proposal_sha256'),str) or len(payload['proposal_sha256'])!=64 or type(payload.get('target_raw'))is not int or any(type(payload.get(k))is not bool for k in ('supervised','clear','stop_ready'))):_fail('PROTOCOL_INVALID','gripper_approve','Exact SHA/target and explicit safety confirmations required')
    if kind == 'policy_approve' and (set(payload) != _COMMANDS[kind] or any(type(value) is not bool for value in payload.values())):
        _fail('PROTOCOL_INVALID', kind, 'Explicit workspace and emergency-stop confirmations required')
    if kind=='step' and (type(payload.get('count')) is not int or not 1<=payload['count']<=1000):_fail('PROTOCOL_INVALID','step.count','expected 1..1000')
    if kind=='mark' and (not isinstance(payload.get('event'),str) or type(payload.get('frame')) is not int or payload['frame']<0):_fail('PROTOCOL_INVALID','mark','event and nonnegative frame required')
    if kind in ('mark','skip','save','discard') and not command.get('episode_id'):_fail('PROTOCOL_INVALID','episode_id','explicit target required')
    if 'episode_id' in command:_identifier(command['episode_id'])
    if 'env_index' in command and (type(command['env_index']) is not int or command['env_index']<0):_fail('PROTOCOL_INVALID','env_index','nonnegative integer required')
    if len(_bytes(command))>65536:_fail('PROTOCOL_INVALID','command','control payload exceeds 64KiB')
    if 'reason' in payload and not isinstance(payload['reason'],str):_fail('PROTOCOL_INVALID','reason','string required')
    return command


def send_command(handle,command):
    command=_command(_plain(command));root=Path(handle.run_dir)
    record=_read(root/'run.json')
    if handle.run_id!=root.name or handle.request_id!=record.get('request_id'):_fail('REQUEST_CONFLICT','handle','run identity mismatch')
    command_id=command['command_id'];path=root/'commands'/(command_id+'.json')
    with (root/'control.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if path.exists():
            old=_read(path)
            if old['payload']!=command:_fail('REQUEST_CONFLICT','command_id','same ID with different command')
        else:
            counter=root/'commands.seq';seq=(_read(counter) if counter.exists() else 0)+1;_atomic(counter,seq)
            envelope={'protocol_version':1,'run_id':handle.run_id,'seq':seq,'kind':'command','payload':command};_exclusive(path,envelope)
        ack=root/'acks'/(command_id+'.json')
        if ack.exists():return CommandReceipt(**_read(ack))
        if read_status(root).status in ('completed','failed','cancelled','unknown'):
            receipt=CommandReceipt(command_id,'rejected',reason='run is terminal or unknown');_atomic(ack,_plain(receipt));return receipt
    return CommandReceipt(command_id,'queued')


def touch_session(handle,timestamp_ns):
    """Latest UI liveness only. User commands still use durable ACK transactions."""
    root=Path(handle.run_dir);record=_read(root/'run.json')
    if type(timestamp_ns)is not int or timestamp_ns<=0 or handle.run_id!=root.name or handle.request_id!=record.get('request_id') or record.get('stage')not in('scene_capture','capture_session','paired_session','precision_session'):
        _fail('PROTOCOL_INVALID','heartbeat','Current session handle and monotonic timestamp required')
    _atomic(root/'session-heartbeat.json',{'run_id':handle.run_id,'timestamp_ns':timestamp_ns})


def _poll_commands(root,state,stage,*,plan=None):
    with (root/'control.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        rows=[]
        for path in (root/'commands').glob('*.json'):
            if path.stem in state['seen_commands']:continue
            row=_read(path)
            if row.get('payload',{}).get('command_id')!=path.stem:_fail('PROTOCOL_INVALID','command_id','file identity mismatch')
            rows.append(row)
    rows.sort(key=lambda row:row['seq']);out=[]
    allowed={'cancel'}|({'pause','resume','step'} if stage in ('source','annotation','datagen','simulation_evaluation','real_sim') else set())|({'mark','skip'} if stage=='annotation' else set())|({'save','discard'} if stage=='source' else set())
    if stage in('scene_capture','capture_session','paired_session'):allowed|=set(_SESSION_COMMANDS)
    if stage!='paired_session':allowed.discard('sim_joint_correction')
    if stage=='precision_session':allowed|=set(_PRECISION_COMMANDS)|{'session_disconnect','session_finish'}
    if stage=='sdk_calibration':allowed.add('calibration_response')
    if plan is not None and plan.stage==stage and stage in('teleoperation','real_evaluation'):
        opts=plan.effective_settings['execution'];device=plan.input_documents.get('device_profile',{})
        if stage == 'real_evaluation' and opts.get('mode') == 'execute' and opts.get('enable_motion') is True:
            allowed.add('policy_approve')
        if (opts.get('mode')=='gripper_once'and not opts.get('enable_motion')and plan.scene is not None
                and isinstance(device.get('command_calibration_id'),str)and device['command_calibration_id']
                and type(opts.get('max_gripper_delta_raw'))is int and opts['max_gripper_delta_raw']>0):
            # Dispatch only. The runner still validates the current proposal,
            # exact command mapping, device TTL and one-shot hardware capability.
            allowed.add('gripper_approve')
    for row in rows:
        if type(row.get('protocol_version')) is not int or row['protocol_version']!=1 or row.get('run_id')!=root.name or type(row.get('seq')) is not int or row['seq']<1:_fail('PROTOCOL_INVALID','command','stream identity/sequence mismatch')
        command=_command(row['payload']);cid=command['command_id']
        if cid in state['seen_commands']:continue
        if row['seq']<=state['command_seq']:_fail('PROTOCOL_INVALID','command','duplicate/out-of-order sequence')
        state['seen_commands'].add(cid);state['command_seq']=row['seq']
        reason=None
        if command['kind'] not in allowed:reason='command unsupported by this stage'
        target_context=(state['env_contexts'].get(command.get('env_index'),{}) if 'env_contexts' in state and 'env_index' in command else state['context'])
        for key in ('episode_id','env_index'):
            if key in command and command[key]!=target_context.get(key):reason='command target is not the current Episode/environment'
        if reason:_ack(root,state,cid,'rejected',reason=reason);continue
        _ack(root,state,cid,'accepted');out.append(command)
        if command['kind']=='cancel':_append_event(root,state,'status',{'status':'running','phase':'stopping'})
    if stage in('scene_capture','capture_session','paired_session','precision_session')and(root/'session-heartbeat.json').is_file():
        heartbeat=_read(root/'session-heartbeat.json')
        if heartbeat.get('run_id')!=root.name or type(heartbeat.get('timestamp_ns'))is not int:_fail('PROTOCOL_INVALID','heartbeat','Invalid session liveness')
        out.append({'kind':'session_heartbeat','command_id':'liveness','payload':{'timestamp_ns':heartbeat['timestamp_ns']}})
    return tuple(out)


_FRAME_PROGRESS_INTERVAL_S = .25
_NATIVE_SIMULATION_STAGES = ('source', 'annotation', 'datagen', 'simulation_evaluation')


def _stage_event(root,state,event):
    if not isinstance(event,dict) or set(event)!={'kind','payload'} or not isinstance(event['payload'],dict):_fail('PROTOCOL_INVALID','event','kind/payload required')
    kind=event['kind'];payload=event['payload'];_validate_event_payload(kind,payload);_bytes(payload)
    if kind=='command_ack':
        cid=payload.get('command_id');_identifier(cid);ack=root/'acks'/(cid+'.json')
        if not ack.exists() or _read(ack)['status'] not in ('accepted','completed'):_fail('PROTOCOL_INVALID','command_ack','command must be accepted first')
        if payload.get('status')=='rejected':
            if set(payload)!={'command_id','status','reason'} or not isinstance(payload['reason'],str) or not payload['reason']:_fail('PROTOCOL_INVALID','command_ack','rejection reason required')
            return _ack(root,state,cid,'rejected',reason=payload['reason'])
        command=_read(root/'commands'/(cid+'.json'))['payload'];tick=payload.get('applied_tick')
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
        if (env in progress and episode==progress[env]
                and now-state['last_frame_progress']<_FRAME_PROGRESS_INTERVAL_S):
            # Command validation still sees the current frame.
            from .attempt_progress import observe_frame
            _update_event_context(state,payload)
            observe_frame(state, payload)
            return
        # The status snapshot includes all observed environments. Lifecycle
        # edges (including each new episode or a manual step) stay immediate.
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


def _run_stage(plan,*,events,commands,runtime=None):
    package=Path(__file__).parent
    if plan.stage in _NATIVE_SIMULATION_STAGES:
        filename='evaluation' if plan.stage=='simulation_evaluation' else plan.stage
        module=f'engines.{plan.engine}.{filename}';function='run'
    elif plan.stage=='paired_session':module='robot.real_sim';function='run'
    elif plan.stage=='scene_capture':module='robot.scene_observation';function='run'
    elif plan.stage=='sdk_calibration':module='robot.sdk_calibration';function='run'
    elif plan.stage=='capture_session':module='robot.session';function='run'
    elif plan.stage=='precision_session':module='robot.precision';function='run'
    elif plan.stage in ('capture','precision_calibration','real_evaluation','real_sim'):
        module='robot.offline' if plan.effective_settings['execution'].get('mode')=='offline' else 'robot.teleoperation' if plan.effective_settings['execution'].get('mode')=='fake_all' else 'robot.live';function='run'
    elif plan.stage=='teleoperation':module='robot.teleoperation';function='run'
    elif plan.stage in ('hub_download','hub_upload'):module='learning.hub';function='run'
    elif plan.stage in ('convert','merge'):module='data.lerobot';function='run'
    elif plan.stage=='train':module='learning.train';function='train'
    elif plan.stage=='offline_validation':module='learning.validate';function='evaluate'
    else:_fail('STAGE_UNAVAILABLE','stage','this stage runner has not been implemented')
    if not (package/Path(*module.split('.'))).with_suffix('.py').is_file():_fail('STAGE_UNAVAILABLE','stage',module+' is not implemented')
    launcher=None
    try:
        if plan.engine=='isaac' and plan.stage in _NATIVE_SIMULATION_STAGES:
            from isaaclab.app import AppLauncher
            # Kit may exit inside close(). Supervised workers persist their
            # outcome after the stage closes its datasets, videos and devices.
            deferred=runtime is not None
            launcher=AppLauncher(headless=plan.effective_settings['execution'].get('headless',False),enable_cameras=True,device='cuda:0',fast_shutdown=deferred)
            if deferred:
                runtime.callback(launcher.app.close)
                launcher=None
        return getattr(importlib.import_module('.'+module,package='robot_learning_workbench'),function)(plan,events=events,commands=commands)
    finally:
        if launcher is not None:launcher.app.close()


def execute(request,*,_runner=None):
    from contextlib import ExitStack
    with ExitStack() as runtime:
        result=_execute(request,_runner=_runner,runtime=runtime)
        if result.status=='failed' and 'carb.settings' in sys.modules:
            # Fast Kit shutdown exits with code zero. Let the CLI return the
            # failure code after a normal close when the stage failed.
            sys.modules['carb.settings'].get_settings().set_bool('/app/fastShutdown',False)
        return result


def _execute(request,*,_runner,runtime):
    root=Path(request.run_dir).resolve();_identifier(request.run_id)
    if Path(request.python_executable).resolve()!=Path(sys.executable).resolve():_fail('REQUEST_CONFLICT','python_executable','different worker interpreter')
    if root.name!=request.run_id or _plain(load_worker_request(root))!=_plain(request):_fail('REQUEST_CONFLICT','worker','worker request differs from saved intent')
    initial=_read(root/'run.json');claim=_read(Path(initial['claim_path']))
    if _sha((root/'worker_request.json').read_bytes())!=claim.get('worker_request_sha256') or _sha(_bytes(request.request))!=claim['payload_sha256']:
        _fail('INPUT_CHANGED','worker_request','saved request identity changed')
    try:_exclusive(root/'worker.claim',{'worker_token':request.worker_token,'identity':_worker_identity()})
    except FileExistsError:_fail('RUN_STATE_UNKNOWN','worker','worker claim already exists; no restart/replay')
    state={'seq':0,'context':{},'seen_commands':set(),'command_seq':0,'preview_seq':0,'preview':None,'frame_progress':{},
           'stage':request.request.expected_stage}
    lock=threading.RLock();started=False
    _status(root,'prepared','preparing',worker_identity=_worker_identity(),fixture_runner=_runner is not None)
    def events(event):
        with lock:return _stage_event(root,state,event)
    def commands():
        with lock:return _poll_commands(root,state,request.request.expected_stage,plan=plan)
    try:
        from .recipe import _parse_recipe,prepare_recipe
        raw=request.request.recipe_path.read_bytes()
        if _sha(raw)!=request.request.expected_recipe_sha256:_fail('INPUT_CHANGED','recipe','saved YAML changed before worker read')
        doc=_parse_recipe(request.request.recipe_path,raw,request.request.expected_stage)
        if str(request.request.output_path.resolve())!=str((doc.base_dir/doc.spec.output['directory']).resolve()):_fail('REQUEST_CONFLICT','output','worker output differs from Recipe')
        tasks=None;module_path=request.request.task_modules_path
        if module_path is not None:
            raw_modules=module_path.read_bytes()
            if _sha(raw_modules)!=request.request.expected_modules_sha256:_fail('INPUT_CHANGED','task_modules','module list changed')
            from .tasks.registry import read_module_names,load_registry
            tasks=load_registry(read_module_names(module_path))
            if _sha(module_path.read_bytes())!=_sha(raw_modules):_fail('INPUT_CHANGED','task_modules','module list changed during import')
            with (root/'task_modules.yaml').open('xb') as f:f.write(raw_modules);f.flush();os.fsync(f.fileno())
        plan=prepare_recipe(doc,scene=None,tasks=tasks,inputs={})
        state['vector_pause'] = (plan.engine == 'isaac' and doc.spec.stage in ('annotation','datagen','simulation_evaluation')
                                 and doc.spec.execution.get('env_num', doc.spec.execution.get('num_envs', 1)) > 1)
        if request.request.expected_prepared_sha256 is not None and request.request.expected_prepared_sha256!=plan.sha256:_fail('INPUT_CHANGED','prepared','validated plan/input identities changed')
        with (root/'recipe.yaml').open('xb') as f:f.write(doc.raw);f.flush();os.fsync(f.fileno())
        _atomic(root/'prepared.json',plan.summary());_sync(root)
        _append_event(root,state,'status',{'status':'prepared','phase':'preparing'})
        verify_prepared_inputs(plan)
        if _runner is None and _parallel_mujoco(doc.spec) and os.environ.get('MUJOCO_GL','').strip().lower()=='egl':
            # Initialize MuJoCo's process-wide EGL display before renderer
            # threads create their own contexts. The contexts still render in parallel.
            from mujoco import GLContext
            GLContext(16,16).free()
        _append_event(root,state,'status',{'status':'running','phase':'running'})
        started=True
        with preview_session(root,events):
            if _runner is None:
                result=_run_stage(plan,events=events,commands=commands,runtime=runtime)
            else:
                result=_runner(plan,events=events,commands=commands)
        if not isinstance(result,StageResult) or not isinstance(result.output_refs,(tuple,list)) or result.status not in ('completed','cancelled') or type(result.completed_episodes) is not int or result.completed_episodes<0 or not isinstance(result.attempt_summary,dict):
            _fail('STAGE_RESULT_INVALID','stage','concrete StageResult with valid counters required')
        for ref in result.output_refs:
            path=Path(ref['path'] if isinstance(ref,dict) else ref)
            if not path.is_absolute():path=plan.output_path/path
            if not path.exists():_fail('STAGE_RESULT_INVALID','output_refs','returned artifact does not exist')
        if result.completed_episodes:
            from .data.native import load_catalog
            dataset=load_catalog(plan.output_path)
            if len(dataset.episodes)<result.completed_episodes:_fail('STAGE_RESULT_INVALID','completed_episodes','more than published Native Episodes')
        outcome=RunResult(request.run_id,result.status,tuple(result.output_refs));_atomic(root/'result.json',_plain(outcome))
        from .attempt_progress import finish_progress
        result.attempt_summary.update(finish_progress(state, root))
        _status(root,result.status,'terminal',output_refs=_plain(result.output_refs),completed_episodes=result.completed_episodes,attempt_summary=result.attempt_summary)
        _append_event(root,state,'status',{'status':result.status,'phase':'terminal'});return outcome
    except Exception as exc:
        import traceback
        traceback.print_exc()
        error=_error(exc,'unknown' if started and getattr(exc,'code',None)!='STAGE_UNAVAILABLE' else 'not_started')
        result=RunResult(request.run_id,'failed',error=error)
        from .attempt_progress import finish_progress
        final_progress = finish_progress(state, root)
        _atomic(root/'result.json',_plain(result));_status(root,'failed','terminal',error=error,**({'attempt_summary': final_progress} if final_progress else {}))
        try:_append_event(root,state,'error',error);_append_event(root,state,'status',{'status':'failed','phase':'terminal'})
        except (OSError,RunError):pass
        return result


def _parallel_mujoco(recipe):
    return (sys.platform=='linux' and recipe is not None and recipe.engine=='mujoco'
            and recipe.stage in ('source','annotation','datagen','simulation_evaluation')
            and recipe.execution.get('env_num',recipe.execution.get('num_envs',1))>1)


_EGL_VENDOR_DIRS = (Path('/etc/glvnd/egl_vendor.d'),Path('/usr/share/glvnd/egl_vendor.d'))


def _probe_nvidia_egl(environment):
    # Driver initialization can fail or crash even when the ICD is installed.
    # Exercise a real frame in a disposable interpreter before the worker starts.
    probe = """import mujoco
from OpenGL import EGL
model = mujoco.MjModel.from_xml_string('<mujoco/>')
with mujoco.Renderer(model, width=16, height=16) as renderer:
    renderer.update_scene(mujoco.MjData(model))
    renderer.render()
    vendor = EGL.eglQueryString(EGL.eglGetCurrentDisplay(), EGL.EGL_VENDOR)
    if not vendor or b'NVIDIA' not in vendor:
        raise SystemExit(1)
"""
    try:
        result = subprocess.run([sys.executable,'-B','-c',probe],env=environment,
                                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,timeout=10)
    except (OSError,subprocess.TimeoutExpired):
        return False
    return result.returncode==0


def _parallel_egl_environment(environment):
    from real2sim_builder.rendering import DEFAULT_MUJOCO_RENDERER,mujoco_environment

    environment.update(MUJOCO_GL='egl',PYOPENGL_PLATFORM='egl')
    if any(environment.get(key) for key in
           ('__EGL_VENDOR_LIBRARY_FILENAMES','__EGL_VENDOR_LIBRARY_DIRS','MUJOCO_EGL_DEVICE_ID')):
        return environment
    if environment.get('LIBGL_ALWAYS_SOFTWARE','').strip().lower() not in ('1','true'):
        for directory in _EGL_VENDOR_DIRS:
            for icd in sorted(directory.glob('*nvidia*.json')):
                candidate = mujoco_environment('egl')
                candidate['__EGL_VENDOR_LIBRARY_FILENAMES'] = str(icd)
                if _probe_nvidia_egl(candidate):
                    return candidate
    return mujoco_environment(DEFAULT_MUJOCO_RENDERER)


def _worker_environment(recipe=None):
    # Source checkouts and installed packages use the same interpreter/environment.
    # Propagate only the two project package locations, not arbitrary UI sys.path entries.
    import importlib.util
    environment=os.environ.copy()
    if _parallel_mujoco(recipe):
        backend=environment.get('MUJOCO_GL','').lower().strip()
        if backend=='osmesa':
            environment['PYOPENGL_PLATFORM']=backend
        elif backend in ('','egl','glfw','glx','enable','enabled','on','true','1'):
            # Concurrent renderer creation races GLFW's global X11 error handler.
            environment=_parallel_egl_environment(environment)
    roots=[str(Path(__file__).parent.parent)]
    spec=importlib.util.find_spec('scene_contract')
    if spec is not None and spec.origin:roots.append(str(Path(spec.origin).parent.parent))
    current=environment.get('PYTHONPATH')
    if current:roots.append(current)
    return {**environment,'PYTHONPATH':os.pathsep.join(roots),'PYTHONDONTWRITEBYTECODE':'1'}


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


from contextlib import contextmanager


@contextmanager
def preview_session(run_dir,events,*,interval_s=1/30):
    """Two owned PPM slots per camera, process-local sink, no recording dependency."""
    import shutil,mmap
    import numpy as np
    from .data import video
    root=Path(run_dir);folder=root/'preview'
    try:folder.mkdir(exist_ok=False)
    except OSError as error:
        events({'kind':'log','payload':{'level':'warning','message':'Preview setup unavailable: '+str(error)}})
        yield
        return
    previous=video._preview_sink;generation={};last={};warned=False;preview_lock=threading.RLock();slots={}
    def publish_frame(camera,image,frame_index,time_s,env_index=0):
        nonlocal warned
        if camera not in ('side','wrist','sim_side','sim_wrist'):return
        selection=folder/'selection.json'
        selected=_read(selection).get('env_index',0) if selection.is_file() else 0
        if selected!=env_index:return
        now=time.monotonic()
        if now-last.get(camera,-float('inf'))<interval_s:return
        last[camera]=now;number=generation.get(camera,0)+1;generation[camera]=number;slot=number%2
        try:
            rgb=np.ascontiguousarray(image);height,width=rgb.shape[:2]
            stamp=f'{root.name} {camera} {number:020d}'
            header=f'P6\n# {stamp}\n{width} {height}\n255\n'.encode()
            path=folder/f'{camera}-{slot}.ppm'
            if path not in slots:
                size=len(header)+rgb.nbytes
                file=path.open('w+b');file.truncate(size);slots[path]=(file,mmap.mmap(file.fileno(),size))
            mapping=slots[path][1]
            mapping[0:1]=b'X'  # Invalidate before touching payload; commit the header last.
            mapping[len(header):]=memoryview(rgb).cast('B')
            mapping[1:len(header)]=header[1:];mapping[0:1]=b'P'
            metadata=dict(run_id=root.name,camera=camera,slot=slot,generation=number,frame_index=frame_index,time_s=time_s,env_index=env_index,shape=list(rgb.shape),published_monotonic_ns=time.monotonic_ns())
            # Existing IPC preview envelope stays metadata-only.
            target=folder/(camera+'.json');temporary=folder/(camera+'.json.tmp')
            temporary.write_bytes(_bytes(metadata));os.replace(temporary,target)
            events({'kind':'preview','payload':{k:v for k,v in metadata.items() if k!='run_id'}})
        except Exception as error:
            if not warned:
                warned=True;events({'kind':'log','payload':{'level':'warning','message':'Preview unavailable: '+str(error)}})
    def publish(*args):
        if not preview_lock.acquire(blocking=False):return
        try:publish_frame(*args)
        except Exception as error:
            nonlocal warned
            if not warned:
                warned=True;events({'kind':'log','payload':{'level':'warning','message':'Preview unavailable: '+str(error)}})
        finally:preview_lock.release()
    video._preview_sink=publish
    try:yield
    finally:
        video._preview_sink=previous
        for file,mapping in slots.values():
            mapping.close();file.close()
        try:
            if folder.is_dir():shutil.rmtree(folder)
            else:folder.unlink(missing_ok=True)
        except OSError as error:events({'kind':'log','payload':{'level':'warning','message':'Preview cleanup unavailable: '+str(error)}})


def read_preview_frame(run_dir,camera):
    """Latest self-identifying PPM bytes; mismatch during overwrite is a dropped preview."""
    if camera not in ('side','wrist','sim_side','sim_wrist'):raise ValueError('Known Real/Sim Side/Wrist preview required')
    root=Path(run_dir);folder=root/'preview'
    try:
        meta=_read(folder/(camera+'.json'))
        if meta['run_id']!=root.name or meta['camera']!=camera or meta['slot'] not in (0,1):return None
        raw=(folder/f'{camera}-{meta["slot"]}.ppm').read_bytes()
        prefix=f'P6\n# {root.name} {camera} {meta["generation"]:020d}\n'.encode()
        if not raw.startswith(prefix):return None
        with (folder/f'{camera}-{meta["slot"]}.ppm').open('rb') as current:
            if current.read(len(prefix))!=prefix:return None
        return meta,raw
    except (OSError,ValueError,KeyError,RunError):return None


def select_preview_env(run_dir,env_index):
    if type(env_index) is not int or env_index<0:raise ValueError('Nonnegative preview env required')
    folder=Path(run_dir)/'preview'
    if folder.is_dir():_atomic(folder/'selection.json',{'env_index':env_index})


def execution_failure(error,*,phase,steps,applying=False):
    import traceback
    traceback.print_exception(type(error),error,error.__traceback__)
    effect='unknown' if applying or phase in ('task','reset') else getattr(error,'effect','not_applied')
    error.effect=effect  # Propagate the observed execution effect with the same error/cause.
    return dict(success=False,category='engine_error' if phase in ('physics','reset') else 'camera_error' if phase=='camera' else 'policy_error' if phase=='policy' else 'execution_error',
                error={'phase':phase,**_error(error,effect=effect)},steps=steps,_exception=error)



def abort_videos(videos,report):
    errors=[]
    for writer in videos.values():
        if writer._closed:continue
        try:writer.abort()
        except Exception as error:errors.append(error)
    if errors:report.update(execution_failure(ExceptionGroup('Video cleanup failed',errors),phase='recording_cleanup',steps=report.get('steps',0),applying=True))

