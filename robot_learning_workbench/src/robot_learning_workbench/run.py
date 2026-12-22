"""Local worker lifecycle, durable claims and JSON IPC; no launcher/service layer."""
from dataclasses import dataclass,field
from pathlib import Path
import errno
import socket
import importlib
import os
import subprocess
import sys
import threading
import time
import uuid
from .recipe import PROJECT_ROOT, output_conflict, RecipeError,Issue,STAGE_SPECS,read_recipe,recipe_document,_plain,_bytes,_sha,_resolve
from .ipc import (
    CommandReceipt, EventPage, RunError, RunStatus, _ack, _append_event, _atomic, _command,
    _decode, _directory_lock, _exclusive, _fail, _identifier, _poll_commands, _read, _stage_event,
    _sync, _update_event_context, _validate_event_payload, read_events, read_status, reject_undelivered, send_command, touch_session,
)
from .preview import preview_session, read_preview, read_preview_frame, select_preview_env



@dataclass(frozen=True)
class StartRequest:
    request_id:str
    recipe_path:Path
    expected_stage:str
    output_path:Path
    recipe:dict
    task_modules:tuple = ()
    upload_approval:dict|None = None
    append_owner:tuple|None = None


def append_owner(output):
    """Only explicit in-place recording requires ownership of this exact directory."""
    output = Path(output)
    if output.is_symlink() or not output.is_dir():
        _fail('RESUME_INCOMPATIBLE', 'output', '이어 쓸 Native 원본 폴더를 선택하세요.')
    current = _path_identity(output)
    from .run_archive import read_archive
    item = read_archive(output)
    if item and tuple(item['output_file_identity']) != current:
        _fail('RESUME_INCOMPATIBLE', 'output', '사본에는 이어 쓸 수 없습니다. 새 출력 이름을 선택하세요.')
    return current


def start_request(path, request_id, *, modules=None, expected_stage=None, upload_approval=None):
    """Read the saved Recipe once and pin declarative values, never Python code."""
    doc = read_recipe(path, expected_stage=expected_stage)
    spec = doc.spec
    destination = doc.base_dir / spec.output['directory']
    output = destination.parent.resolve() / destination.name
    names = ()
    if spec.objects or spec.functions:
        if not modules:
            _fail('TASK_MODULES_INVALID', 'task_modules', '작업 모듈 목록을 선택하세요.')
        from .tasks.registry import read_module_names, selected_modules
        names = selected_modules(spec, read_module_names(Path(modules)))
    appending = STAGE_SPECS[spec.stage].append_counter and spec.execution.get('resume')
    return StartRequest(request_id, doc.path, spec.stage, output, _plain(doc.data), names, upload_approval,
                        append_owner(output) if appending else None)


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


def _output_lease(output, inherited=None):
    """Hold the output name in the kernel even if both on-disk records disappear."""
    name = b'\0robot-learning-workbench-output-' + _sha(os.fsencode(Path(output).resolve())).encode()
    if inherited is not None:
        lease = socket.socket(fileno=inherited)
        lease.set_inheritable(False)
        if lease.getsockname() != name:
            lease.close()
            _fail('REQUEST_CONFLICT', 'output', f'출력 경로와 워커가 일치하지 않습니다 · {output}')
        return lease
    lease = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        lease.bind(name)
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
    """Only an occupied name or a live worker prevents fresh creation."""
    if os.path.lexists(output):
        _fail('OUTPUT_EXISTS', 'output', output_conflict(output))
    with _output_lease(output):
        pass


def output_matches_run(output, run_dir=None, *, run_id=None):
    """Keep historical result links within one dataset generation, including its appends."""
    try:
        previous = Path(run_dir) if run_dir else None
        if previous and run_id and run_id != previous.name:
            return False
        marker = output_reservation_path(output)
        if not os.path.lexists(marker):
            from .run_archive import read_archive
            record = read_archive(output)
            return bool(record and record['run_id'] == (previous.name if previous else run_id)
                        and record.get('output_file_identity') == list(_path_identity(Path(output))))
        if not previous or not (previous/'run.json').is_file():
            return False
        owner = _read(marker)
        generation = owner.get('output_generation')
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
        return bool(generation and _read(Path(record['claim_path'])).get('output_generation') == generation)
    except (RunError, OSError, KeyError, ValueError, RuntimeError, TypeError, AttributeError):
        return False


def _validate_output_boundaries(doc, output, run_root):
    if any(path.is_relative_to(PROJECT_ROOT / 'docs')
           for path in (output, run_root, (run_root / 'requests').resolve())):
        _fail('INPUT_INVALID', 'output', '문서 폴더 밖에 실행 결과를 저장하세요.')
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


def _validate_resume_reservation(output, reservation):
    from .data.native import DataError, _inactive

    if reservation is not None:
        previous = Path(reservation['run_dir'])
        if previous.exists() and read_status(previous).status not in ('completed', 'cancelled', 'failed', 'unknown'):
            _fail('OUTPUT_EXISTS', 'output', 'reserved by another active run')
    # A direct Native writer does not own an IPC journal or a worker lease.
    try:
        with _inactive(output):
            pass
    except DataError as error:
        if error.code != 'RUN_ACTIVE':
            raise
        _fail('OUTPUT_EXISTS', 'output', 'previous Native writer is still active')
    except OSError as error:
        raise RunError('RUN_STATE_UNKNOWN', str(output), 'cannot verify that the Native writer is inactive') from error


def _create_claim(claim):
    # Serialize creating the first request with removing empty temporary directories.
    parent = claim.parents[2]
    parent.mkdir(parents=True, exist_ok=True)
    with _directory_lock(parent):
        claim.parent.mkdir(parents=True, exist_ok=True)
        return os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def start(request,*,run_root=None):
    _identifier(request.request_id)
    req = request
    if req.expected_stage == 'hub_upload' and not req.upload_approval:
        _fail('INPUT_INVALID', 'artifact', '업로드 대상과 전송 파일을 확인하세요.')
    doc = recipe_document(req.recipe_path, req.recipe, req.expected_stage)
    destination = doc.base_dir/doc.spec.output['directory']
    output = destination.parent.resolve()/destination.name
    if (not req.recipe_path.is_absolute() or not output.is_absolute() or output != req.output_path
            or req.recipe_path.parent != req.recipe_path.parent.resolve()):
        _fail('REQUEST_CONFLICT','output','실행 요청과 저장 위치가 다릅니다.')
    appending = bool(STAGE_SPECS[doc.spec.stage].append_counter and doc.spec.execution.get('resume'))
    root = (Path(run_root) if run_root else output.parent / '.workbench-runs').resolve()
    claim=root/'requests'/(_sha(req.request_id.encode())+'.json')
    if not claim.exists():
        _validate_output_boundaries(doc, output, root)
        if not appending and os.path.lexists(destination):
            _fail('OUTPUT_EXISTS','output',output_conflict(destination))
    payload=_sha(_bytes(req));run_id=uuid.uuid4().hex;run_dir=root/run_id
    try:fd=_create_claim(claim)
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
        output.parent.mkdir(parents=True,exist_ok=True)
        reservation=output_reservation_path(output)
        # The same live socket covers launch, monitor and worker, including
        # the handoff before the worker can create its output directory.
        with _output_lease(output) as lease:
            if appending:
                previous = _read(reservation) if os.path.lexists(reservation) else None
                _validate_resume_reservation(output, previous)
                if previous is None:
                    from .run_archive import read_archive
                    previous = read_archive(output)
                if req.append_owner != append_owner(output):
                    _fail('RESUME_INCOMPATIBLE', 'output', '이어 쓸 결과가 변경되었습니다.')
                info['output_generation'] = (previous or {}).get('output_generation') or run_id
            else:
                if os.path.lexists(destination):
                    _fail('OUTPUT_EXISTS', 'output', output_conflict(destination))
                info.update(output_generation=run_id, isolated_auxiliaries=True)
            _atomic(reservation, info)
            wire=WorkerRequest(req,run_id,run_dir,sys.executable,uuid.uuid4().hex);_atomic(run_dir/'worker_request.json',_plain(wire))
            info['worker_request_sha256']=_sha((run_dir/'worker_request.json').read_bytes());_atomic(claim,info)
            with (run_dir/'stdout.log').open('ab',buffering=0) as log:
                process=subprocess.Popen([sys.executable,'-B','-m','robot_learning_workbench.cli','worker','--monitor','--output-lease',str(lease.fileno()),str(run_dir)],env=_worker_environment(doc.spec),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,pass_fds=(lease.fileno(),))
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
    req['task_modules'] = tuple(req['task_modules'])
    if req.get('append_owner') is not None:
        req['append_owner'] = tuple(req['append_owner'])
    for key in ('recipe_path','output_path'):
        if req.get(key) is not None:req[key]=Path(req[key])
    return WorkerRequest(StartRequest(**req),data['run_id'],Path(data['run_dir']),data['python_executable'],data['worker_token'])


def _run_stage(plan,*,events,commands,runtime=None,upload_approval=None):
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
        runner = getattr(importlib.import_module('.'+module,package='robot_learning_workbench'),function)
        extra = {'approval':upload_approval} if plan.stage == 'hub_upload' else {}
        return runner(plan,events=events,commands=commands,**extra)
    finally:
        if launcher is not None:launcher.app.close()


def execute(request,*,_runner=None, _lease_fd=None):
    from contextlib import ExitStack
    with ExitStack() as runtime:
        runtime.enter_context(_output_lease(request.request.output_path, _lease_fd))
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
        from .recipe import prepare_recipe
        req = request.request
        doc = recipe_document(req.recipe_path, req.recipe, req.expected_stage)
        if (not req.recipe_path.is_absolute() or not req.output_path.is_absolute()
                or (doc.base_dir/doc.spec.output['directory']).resolve() != req.output_path):
            _fail('REQUEST_CONFLICT', 'output', 'worker output differs from Recipe')
        if req.append_owner is not None and req.append_owner != append_owner(req.output_path):
            _fail('RESUME_INCOMPATIBLE', 'output', '이어 쓸 결과가 변경되었습니다.')
        tasks = None
        if req.task_modules:
            from .tasks.registry import load_registry, selected_modules
            tasks = load_registry(selected_modules(doc.spec, req.task_modules))
        plan = prepare_recipe(doc, tasks=tasks)
        state['vector_pause'] = (plan.engine == 'isaac' and STAGE_SPECS[doc.spec.stage].vector_pause
                                 and doc.spec.execution.get('env_num', doc.spec.execution.get('num_envs', 1)) > 1)
        _atomic(root/'prepared.json', plan.summary())
        _append_event(root,state,'status',{'status':'prepared','phase':'preparing'})
        for message in getattr(plan,'effective_settings',{}).get('notices', ()):
            events({'kind':'log', 'payload':{'level':'info','message':message}})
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
                result=_run_stage(plan,events=events,commands=commands,runtime=runtime,upload_approval=req.upload_approval)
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
        reject_undelivered(root, state)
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
    if (recipe is not None and recipe.engine == 'isaaclab'
            and STAGE_SPECS[recipe.stage].native_mode == 'physics'
            and importlib.util.find_spec('pxr') is None):
        from real2sim_builder.cameras import isaac_usd_environment
        environment = isaac_usd_environment()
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

