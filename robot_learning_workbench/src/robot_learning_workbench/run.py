"""Local worker lifecycle, durable claims and JSON IPC; no launcher/service layer."""
from dataclasses import dataclass,field,replace
from pathlib import Path
from types import MappingProxyType
import base64
import errno
import socket
import importlib
import os
import subprocess
import sys
import threading
import time
import uuid
from .recipe import RecipeError,Issue,STAGE_SPECS,read_recipe,verify_prepared_inputs,_plain,_bytes,_sha,_resolve
from .ipc import (
    CommandReceipt, EventPage, RunError, RunStatus, _ack, _append_event, _atomic, _command,
    _decode, _directory_lock, _exclusive, _fail, _identifier, _poll_commands, _read, _stage_event,
    _sync, _update_event_context, _validate_event_payload, read_events, read_status, send_command, touch_session,
)
from .preview import preview_session, read_preview, read_preview_frame, select_preview_env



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
    return {'code':getattr(exc,'code','WORKER_ERROR'),'message':' · '.join([str(exc), *getattr(exc, '__notes__', ())]),'issues':_plain(getattr(exc,'issues',())),
        'effect':effect or getattr(exc,'effect','unknown')}


def _status(path,status,phase,*,error=None,**extra):
    with _directory_lock(path):
        data=_read(path/'run.json') if (path/'run.json').exists() else {'progress':{},'last_event_seq':0}
        _atomic(path/'run.json',{**data,**extra,'status':status,'phase':phase,'error':error})


def _yaml_snapshot(raw):
    """Preserve byte identity including BOM and CRLF, keeping normal UTF-8 readable."""
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return {'base64':base64.b64encode(raw).decode('ascii')}


def saved_recipe_bytes(root, original):
    prepared = root / 'prepared.json'
    if not prepared.exists():  # Worker stopped before capturing its inputs.
        return original.read_bytes(), original
    value = _read(prepared)['saved_yaml']['recipe']
    raw = value.encode('utf-8') if isinstance(value,str) else base64.b64decode(value['base64'],validate=True)
    return raw, prepared


def _worker_identity():
    raw=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()
    return {'pid':os.getpid(),'start_ticks':raw[19],'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}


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
    except (RunError, OSError):
        return code
    # Shutdown is a separate fact; never rewrite a published terminal task result.
    if type(code) is int:
        try:
            _atomic(run_dir/'process_exit.json',{'exit_code':code,'pid':process.pid,'observed_at_ns':time.time_ns()})
        except FileNotFoundError:
            pass
    return code


def output_reservation_path(output):
    """Locate the durable reservation shared by CLI and session setup."""
    output = Path(output).resolve()
    return output.parent / ('.workbench-output-' + _sha(str(output).encode()) + '.json')


def output_auxiliary_path(output, suffix):
    """Keep retry logs and snapshots separate from files belonging to the previous result."""
    output = Path(output)
    marker = output_reservation_path(output)
    if marker.is_file():
        owner = _read(marker)
        if owner.get('isolated_auxiliaries'):
            run_id = _identifier(owner['run_id'])
            if suffix == '.staging':
                # Dataset publication needs a sibling for same-filesystem atomic rename.
                return output.with_name(f'.workbench-{run_id}.staging')
            return Path(owner['run_dir']) / suffix.lstrip('.')
    return output.with_name(output.name + suffix)


def _output_lease(output):
    """Hold the output name in the kernel even if both on-disk records disappear."""
    lease = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        key = _sha(os.fsencode(Path(output).resolve()))
        lease.bind('\0robot-learning-workbench-output-' + key)
        return lease
    except OSError as error:
        lease.close()
        if error.errno != errno.EADDRINUSE:
            raise
        _fail('OUTPUT_EXISTS', 'output', f'출력 경로를 사용 중인 워커가 있습니다 · {output}')


def _path_identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def check_new_output(output):
    """Check a fresh destination without changing its reservation or run history."""
    output = Path(output)
    if output.exists() or output.is_symlink():
        _fail('OUTPUT_EXISTS', 'output', 'new output required')
    with _output_lease(output):
        pass
    marker = output_reservation_path(output)
    if not os.path.lexists(marker):
        return
    previous = _read(marker)
    if not isinstance(previous, dict) or not isinstance(previous.get('run_dir'), str):
        _fail('RUN_STATE_UNKNOWN', str(marker), 'missing reservation owner')
    # A completed trash move has its own receipt and immutable journal claim.
    # Never strand a payload if the original rename was interrupted.
    journal = Path(previous['run_dir'])
    slot = output.parent.parent/'.workbench-trash'/journal.name
    if os.path.lexists(slot/'result'):
        if (slot.resolve() != slot or not (slot/'result').is_dir() or (slot/'result').is_symlink()
                or (slot/'receipt.json').is_symlink() or not (slot/'receipt.json').is_file()):
            _fail('RUN_STATE_UNKNOWN', 'output.directory', '휴지통 원본 또는 이동 기록을 확인하세요.')
        receipt = _read(slot/'receipt.json')
        if (not isinstance(receipt, dict)
                or receipt.get('state') != 'trashed' or receipt.get('path') != str(output)
                or receipt.get('generation') != previous.get('output_generation')
                or receipt.get('run_id') != previous.get('run_id') or journal.name != previous.get('run_id')):
            _fail('RUN_STATE_UNKNOWN', 'output.directory', '휴지통 이동 미확인 · 다른 출력 이름을 사용하세요.')
    try:
        status = read_status(previous['run_dir'])
    except RunError:
        if previous.get('lifetime_guard') and not (Path(previous['run_dir']) / 'run.json').exists():
            return
        raise
    except (KeyError, TypeError, AttributeError) as error:
        raise RunError('RUN_STATE_UNKNOWN', str(marker), 'incomplete reservation owner record') from error
    if status.status in ('completed', 'cancelled', 'failed') or status.exit_code is not None:
        return
    if status.status == 'unknown':
        _fail('RUN_STATE_UNKNOWN', 'output', '이전 작업 종료 미확인 · 다른 출력 이름을 사용하세요.')
    _fail('OUTPUT_EXISTS', 'output', '다른 작업이 실행 중입니다 · 다른 출력 이름을 사용하세요.')


def output_matches_run(output, run_dir):
    """Keep historical result links within one dataset generation, including its appends."""
    marker = output_reservation_path(output)
    if not run_dir or not (Path(run_dir)/'run.json').is_file():
        return False
    if not os.path.lexists(marker):
        return False

    try:
        owner = _read(marker)
        generation = owner.get('output_generation')
        previous = Path(run_dir)
        if generation is None:
            return previous.name == owner.get('run_id')
        record = _read(previous / 'run.json')
        output_id = record.get('output_file_identity')
        if previous.name == owner.get('run_id') and record.get('result_seal'):
            from .results import anchor_matches
            if not anchor_matches(output, record['result_seal']):
                return False
        if output_id is not None and (not Path(output).exists() or tuple(output_id) != _path_identity(Path(output))):
            return False
        if previous.name in (owner['run_id'], generation):
            return True
        claim = _read(previous / 'run.json')['claim_path']
        return _read(Path(claim)).get('output_generation') == generation
    except (RunError, OSError, KeyError, ValueError, RuntimeError, TypeError, AttributeError):
        return False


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
        appending=STAGE_SPECS[doc.spec.stage].append_counter is not None and doc.spec.execution.get('resume',False)
        if appending:
            from .data.native import load_catalog
            existing=load_catalog(output)
            expected_engine='isaac' if doc.spec.engine=='isaaclab' else doc.spec.engine
            if existing.kind!='native' or existing.execution.get('stage')!=doc.spec.stage or existing.execution.get('engine')!=expected_engine:_fail('RESUME_INCOMPATIBLE','output','matching recording stage/engine required')
        if (doc.spec.objects or doc.spec.functions) and (req.task_modules_path is None or req.expected_modules_sha256 is None):_fail('TASK_MODULES_INVALID','task_modules','explicit list and expected bytes SHA required')
        output.parent.mkdir(parents=True,exist_ok=True)
        reservation=output_reservation_path(output)
        with _directory_lock(output.parent):
            info['lifetime_guard'] = True
            if appending:
                with _output_lease(output):
                    pass
                if os.path.lexists(reservation):
                    previous = _read(reservation)
                    _validate_resume_reservation(previous, output)
                    if 'output_reused' in previous:
                        info['output_reused'] = previous['output_reused']
                from .recipe_inputs import result_generation
                try:
                    info.update(result_generation(doc, 'append_dataset', output))
                except RecipeError as error:
                    _fail('INPUT_CHANGED', 'output', str(error))
            else:
                check_new_output(output)
                info['output_generation'] = run_id
                info['output_reused'] = reservation.exists()
                if info['output_reused'] or any(
                        os.path.lexists(output.with_name(output.name + suffix)) for suffix in (
                            '.staging', '.official.log', '.official-config.json', '.training-intent.json',
                            '.resume-input', '.hub.log', '.hub-result.json')):
                    info['isolated_auxiliaries'] = True
            _atomic(reservation, info)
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


def load_worker_request(run_dir):
    path=Path(run_dir).resolve();data=_read(path/'worker_request.json');req=data['request']
    for key in ('recipe_path','output_path','task_modules_path'):
        if req.get(key) is not None:req[key]=Path(req[key])
    return WorkerRequest(StartRequest(**req),data['run_id'],Path(data['run_dir']),data['python_executable'],data['worker_token'])


def _run_stage(plan,*,events,commands,runtime=None):
    package=Path(__file__).parent
    stage_spec = STAGE_SPECS.get(plan.stage)
    if stage_spec is None:
        _fail('STAGE_UNAVAILABLE','stage','this stage runner has not been implemented')
    target = stage_spec.runner
    if stage_spec.mode_runners:
        mode = plan.effective_settings['execution'].get('mode')
        target = dict(stage_spec.mode_runners).get(mode, target)
    if stage_spec.native_mode == 'physics':
        target = target.format(engine=plan.engine)
    module, function = target.rsplit('.', 1)
    if not (package/Path(*module.split('.'))).with_suffix('.py').is_file():_fail('STAGE_UNAVAILABLE','stage',module+' is not implemented')
    launcher=None
    try:
        if plan.engine=='isaac' and stage_spec.native_mode == 'physics':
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
        runtime.enter_context(_output_lease(request.request.output_path))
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
    output = Path(request.request.output_path).resolve()
    reservation = output_reservation_path(output)
    owner = _read(reservation)
    if owner.get('run_id') != request.run_id or owner.get('run_dir') != str(root):
        _fail('RUN_STATE_UNKNOWN', 'output', f'이 실행의 출력 예약이 아닙니다 · {output}')
    root_id, reservation_id = _path_identity(root), _path_identity(reservation)
    output_id = _path_identity(output) if output.exists() else None
    new_output = output_id is None and owner.get('output_generation') == request.run_id
    failure_closed = False

    def check_ownership():
        nonlocal output_id
        try:
            intact = (_path_identity(root) == root_id and (root / 'run.json').is_file()
                      and _path_identity(reservation) == reservation_id)
            current_output = _path_identity(output) if output.exists() else None
        except OSError:
            intact, current_output = False, None
        if not intact or (output_id is not None and output_id != current_output):
            _fail('RUN_STATE_UNKNOWN', 'output', f'실행 중 출력 또는 실행 기록이 삭제·교체되었습니다 · {output}')
        output_id = current_output

    state={'seq':0,'context':{},'seen_commands':set(),'command_seq':0,'preview_seq':0,'preview':None,'frame_progress':{},
           'stage':request.request.expected_stage}
    lock=threading.RLock();started=False
    _status(root,'prepared','preparing',worker_identity=_worker_identity(),fixture_runner=_runner is not None)
    def events(event):
        with lock:
            check_ownership()
            return _stage_event(root,state,event)
    events.check_ownership = check_ownership

    def confirm_failed_output():
        # Only the stage knows when its report, shutdown and cleanup all finished.
        # Never adopt a directory first discovered while handling an exception.
        nonlocal failure_closed
        if started and new_output and output_id and request.request.expected_stage == 'real_evaluation':
            check_ownership()
            failure_closed = True
    events.confirm_failed_output = confirm_failed_output
    def commands():
        with lock:
            check_ownership()
            return _poll_commands(root,state,request.request.expected_stage,plan=plan)
    try:
        from .recipe import _parse_recipe,prepare_recipe
        raw=request.request.recipe_path.read_bytes()
        if _sha(raw)!=request.request.expected_recipe_sha256:_fail('INPUT_CHANGED','recipe','saved YAML changed before worker read')
        doc=_parse_recipe(request.request.recipe_path,raw,request.request.expected_stage)
        if str(request.request.output_path.resolve())!=str((doc.base_dir/doc.spec.output['directory']).resolve()):_fail('REQUEST_CONFLICT','output','worker output differs from Recipe')
        saved_yaml = {'recipe':_yaml_snapshot(raw)}
        tasks=None;module_path=request.request.task_modules_path
        if module_path is not None:
            raw_modules=module_path.read_bytes()
            if _sha(raw_modules)!=request.request.expected_modules_sha256:_fail('INPUT_CHANGED','task_modules','module list changed')
            from .tasks.registry import read_module_names,load_registry
            tasks=load_registry(read_module_names(module_path))
            if _sha(module_path.read_bytes())!=_sha(raw_modules):_fail('INPUT_CHANGED','task_modules','module list changed during import')
            saved_yaml['task_modules'] = _yaml_snapshot(raw_modules)
        _atomic(root/'prepared.json', {'saved_yaml':saved_yaml})
        plan=prepare_recipe(doc,scene=None,tasks=tasks,inputs={})
        state['vector_pause'] = (plan.engine == 'isaac' and STAGE_SPECS[doc.spec.stage].vector_pause
                                 and doc.spec.execution.get('env_num', doc.spec.execution.get('num_envs', 1)) > 1)
        if request.request.expected_prepared_sha256 is not None and request.request.expected_prepared_sha256!=plan.sha256:_fail('INPUT_CHANGED','prepared','validated plan/input identities changed')
        _atomic(root/'prepared.json', {**plan.summary(), 'saved_yaml':saved_yaml})
        _append_event(root,state,'status',{'status':'prepared','phase':'preparing'})
        verify_prepared_inputs(plan)
        if _runner is None and _parallel_mujoco(doc.spec) and os.environ.get('MUJOCO_GL','').strip().lower()=='egl':
            # Initialize MuJoCo's process-wide EGL display before renderer
            # threads create their own contexts. The contexts still render in parallel.
            from mujoco import GLContext
            GLContext(16,16).free()
        check_ownership()
        _append_event(root,state,'status',{'status':'running','phase':'running'})
        started=True
        with preview_session(root,events):
            if _runner is None:
                result=_run_stage(plan,events=events,commands=commands,runtime=runtime)
            else:
                result=_runner(plan,events=events,commands=commands)
        check_ownership()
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
        outcome=RunResult(request.run_id,result.status,tuple(result.output_refs))
        from .attempt_progress import finish_progress
        with _directory_lock(root):
            result.attempt_summary.update(finish_progress(state, root))
        from .results import MANAGED_STAGES, seal_result
        seal = {}
        if output_id and plan.stage in MANAGED_STAGES:
            try:
                seal['result_seal'] = seal_result(output)
            except (ValueError, RuntimeError, OSError) as error:
                # Optional result management cannot invalidate a completed stage.
                seal['result_seal_error'] = str(error)
            check_ownership()
        _status(root,result.status,'terminal',**seal,output_refs=_plain(result.output_refs),completed_episodes=result.completed_episodes,attempt_summary=result.attempt_summary,
                output_file_identity=output_id)
        _append_event(root,state,'status',{'status':result.status,'phase':'terminal'});return outcome
    except Exception as exc:
        import traceback
        traceback.print_exc()
        error=_error(exc,'unknown' if started and getattr(exc,'code',None)!='STAGE_UNAVAILABLE' else 'not_started')
        result=RunResult(request.run_id,'failed',error=error)
        from .attempt_progress import finish_progress
        try:
            if _path_identity(root) == root_id and (root / 'run.json').is_file():
                with _directory_lock(root):
                    final_progress = finish_progress(state, root)
                failure = {}
                if failure_closed:
                    from .results import seal_failed_report
                    try:
                        check_ownership()
                        seal = seal_failed_report(output)
                        check_ownership()
                        failure.update(result_seal=seal, output_file_identity=output_id, failure_cleanup_confirmed=True)
                    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as seal_error:
                        failure['result_seal_error'] = str(seal_error)
                _status(root,'failed','terminal',error=error,output_refs=[],
                        **failure,
                        **({'attempt_summary': final_progress} if final_progress else {}))
                _append_event(root,state,'error',error)
                _append_event(root,state,'status',{'status':'failed','phase':'terminal'})
        except (OSError, RunError):
            pass
        return result


def _parallel_mujoco(recipe):
    if sys.platform != 'linux' or recipe is None or recipe.engine != 'mujoco':
        return False
    stage_spec = STAGE_SPECS.get(recipe.stage)
    return (stage_spec is not None and stage_spec.native_mode == 'physics'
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

