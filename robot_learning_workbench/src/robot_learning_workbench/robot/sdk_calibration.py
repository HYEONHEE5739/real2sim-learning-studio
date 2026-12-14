"""User-supervised official SDK setup, separate from read-only Capture Sessions."""
from pathlib import Path
import time,uuid,builtins
from dataclasses import asdict, replace
import copy
import math
import json
import sys
from contextlib import contextmanager
from scene_contract.so101 import JOINTS, PrecisionMapper, joint_specs, load_profile, unwrap
from ..data.native import atomic_json, file_sha256, digest, read_json
from .devices import disconnect_read_only_bus, serial_lease


def validate_spec(spec,config_root,approved):
    if approved is not True:raise ValueError('Explicit on-site calibration approval required')
    root=Path(config_root).resolve();cal=Path(spec['calibration_path']).resolve()
    if root.parent.name!='devices'or not cal.is_relative_to(root/'calibration'):raise ValueError('Calibration must belong to the selected local device configuration')
    if cal.exists():raise ValueError('Preserve existing SDK Calibration; select a new device configuration to create a new revision')
    if spec.get('role')not in('leader','follower')or not spec.get('usb_identity',{}).get('serial'):raise ValueError('SO101 role and stable USB identity required')
    sdk=spec['sdk']
    if Path(sdk['calibration_dir']).resolve()!=cal.parent or cal.name!=sdk['id']+'.json':raise ValueError('SDK calibration location mismatch')


def validate(plan):
    from ..recipe import _plain
    file=Path(plan.resolved_inputs['device_profile']['path']);spec=_plain(plan.input_documents['device_profile'])
    if 'configuration' in plan.resolved_inputs:
        import re
        from real2sim_builder.files import read
        source = Path(plan.resolved_inputs['configuration']['path']).resolve()
        data = read(source)
        role = spec['role']
        key = 'leader_device_profile' if role == 'leader' else 'device_profile'
        if (plan.effective_settings['execution']['confirm_on_site'] is not True
                or role not in ('leader','follower') or not spec.get('usb_identity',{}).get('serial')
                or not re.fullmatch(r'[a-zA-Z0-9_-]+', spec['sdk']['id'])
                or source.name != 'capture.yaml' or source.parent.parent.name != 'devices'
                or data['execution']['device_source'] != 'hardware'
                or (source.parent / data['inputs'][key]).resolve() != file.resolve()):
            raise ValueError('Select a registered physical SO101 with a stable USB identity')
        model = Path(plan.resolved_inputs['robot_model']['path'])
        if ('robot_model' in data['inputs'] and
                (source.parent / data['inputs']['robot_model']).resolve() != model.resolve()):
            raise ValueError('Use the registered URDF for this configuration')
        if not model.resolve().is_relative_to(source.parent.parent.parent):
            raise ValueError('Choose a workspace-owned URDF')
        if any(not math.isfinite(lo) or not math.isfinite(hi) or lo >= hi or not lo <= 0 <= hi
               for lo, hi in (info['limits'] for info in joint_specs(model).values())):
            raise ValueError('The selected URDF must allow zero on all six joints')
        for key in ('calibration_id', 'command_calibration_id', 'calibration_set'):
            spec.pop(key, None)
        return spec
    validate_spec(spec,file.parent,plan.effective_settings['execution']['confirm_on_site']);return spec


def calibrate(device,prompt,range_enter):
    """Adapt official interactive prompts to R03; SDK procedure itself stays unchanged."""
    from unittest.mock import patch
    try:
        device.bus.connect()  # Do not call official connect/configure.
        import lerobot.motors.motors_bus as official_bus
        with patch.object(builtins,'input',prompt),patch.object(official_bus,'enter_pressed',range_enter):device.calibrate()
    except BaseException as error:
        try:
            disconnect_read_only_bus(device.bus)
        except BaseException as cleanup:
            error.add_note(f'SDK bus cleanup failed: {cleanup}')
        raise
    else:
        disconnect_read_only_bus(device.bus)


def run(plan,*,events,commands):
    from ..recipe import verify_prepared_inputs
    from ..run import StageResult
    from .offline import sdk_configuration
    from .registration import resolve_serial
    verify_prepared_inputs(plan);spec=validate(plan);spec['sdk']['port']=resolve_serial(spec['usb_identity'])
    fresh = 'configuration' in plan.resolved_inputs
    if fresh:
        from scene_contract.naming import reserve_directory
        source = Path(plan.resolved_inputs['configuration']['path'])
        root = reserve_directory(source.parent.parent, 'precision-'+spec['role'])
        folder = root/'calibration'/spec['role']
        folder.mkdir(parents=True)
        spec['sdk']['calibration_dir'] = str(folder)
        spec['calibration_path'] = str(folder/(spec['sdk']['id']+'.json'))
        validate_spec(spec,root,True)
    cfg=sdk_configuration(spec)
    cfg.calibration_dir=Path(spec['calibration_path']).parent
    if fresh:
        from importlib.metadata import version
        if version('lerobot') != '0.4.1':
            raise ValueError('LeRobot 0.4.1 required for per-axis calibration')
    if spec['role']=='follower':
        from lerobot.robots.so101_follower.so101_follower import SO101Follower
        device=SO101Follower(cfg)
    else:
        from lerobot.teleoperators.so101_leader.so101_leader import SO101Leader
        device=SO101Leader(cfg)
    plan.output_path.mkdir();deadline=time.monotonic()+plan.effective_settings['execution'].get('timeout_s',600);cancelled=False;error=None
    def ack(c,status,reason=None):events({'kind':'command_ack','payload':{'command_id':c['command_id'],'status':status,**({'reason':reason}if reason else{})}})
    current = pending = None
    last_update = 0.
    def reply(reason=None):
        nonlocal pending
        if pending:
            ack(pending, 'rejected' if reason else 'completed', reason)
            pending = None
    def check_commands():
        if time.monotonic()>=deadline:raise TimeoutError('On-site calibration prompt timed out')
        batch=list(commands())
        if any(c['kind']=='cancel'for c in batch):
            for c in batch:ack(c,'completed'if c['kind']=='cancel'else'rejected','Calibration cancelled')
            raise InterruptedError('User cancelled calibration; inspect hardware before retry')
        return batch
    def checkpoint():
        for c in check_commands():
            ack(c,'rejected','No pending calibration prompt')
    def poll(text, *, notify_only=False, **details):
        nonlocal current, last_update, pending
        # Each action consumes a unique prompt. Display updates never consume it.
        if current is None or (details.get('step') == 'measure' and time.monotonic()-last_update >= .10):
            current = current or uuid.uuid4().hex
            events({'kind':'status','payload':{'progress':{'calibration_prompt':{
                    'id':current,'text':text,'role':spec['role'],**details}}}})
            last_update = time.monotonic()
        if notify_only:
            return
        result=None
        for c in check_commands():
            if c['kind']=='calibration_response'and c['payload']['prompt_id']==current and result is None:
                result = c['payload']['response']
                if details.get('step') == 'measure':
                    pending = c
                else:
                    ack(c, 'completed')
            else:ack(c,'rejected','Respond to the current calibration prompt')
        if result is not None:current=None
        return result
    def prompt(text,**details):
        while True:
            response=poll(text,**details)
            if response is not None:return response
            time.sleep(.05)
    def range_enter():return poll('Torque is disabled. Move each joint manually through its safe range. Finish recording only after all ranges have been observed; press Continue to finish.')is not None
    try:
        with serial_lease(cfg.port):
            if fresh:
                saved = _fresh(plan, device.bus, spec, root, source, prompt, poll, checkpoint=checkpoint, reply=reply)
                events({'kind':'status','payload':{'progress':{'fresh_saved':saved}}})
            else:
                require_recovered(None, spec)
                prompt('직접 감독하며 공식 SDK Calibration을 시작할 준비가 됐으면 계속하세요. Torque Disable 및 Homing/Range 레지스터 쓰기가 이어집니다.')
                calibrate(device,prompt,range_enter)
        cal=Path(spec['calibration_path'])
        if not cal.is_file():raise ValueError('Official SDK did not save its Calibration file')
        digest=file_sha256(cal)
    except InterruptedError as exc:
        cancelled=True
        error=' · '.join([str(exc),*getattr(exc,'__notes__',[])])
        digest=None
        if fresh:
            events({'kind':'status','payload':{'progress':{'calibration_notice':error}}})
    except Exception as exc:
        error = ' · '.join([str(exc), *getattr(exc,'__notes__',[])])
        with _cleanup():
            reply(error)
            events({'kind':'status','payload':{'progress':{'calibration_notice':error}}})
        raise
    finally:
        with _cleanup():
            atomic_json(plan.output_path/'sdk-calibration-report.json',{'role':spec['role'],'error':error,'calibration_path':spec['calibration_path'],'calibration_sha256':file_sha256(spec['calibration_path'])if Path(spec['calibration_path']).is_file()else None,'physical_verified':False,'procedure':'per-axis manual zero and measured ranges' if fresh else 'official SDK calibrate; manually supervised; torque may be disabled and calibration registers written'})
    return StageResult('cancelled'if cancelled else'completed',(str(plan.output_path),),0,{'sdk_calibration_created':not cancelled,'sha256':digest,'physical_verified':False})


def _position(value, old_offset):
    """Recover the absolute 12-bit position before changing the stored homing."""
    if (type(value) is not int or not 0 <= value < 4096 or
            type(old_offset) is not int or not -2047 <= old_offset <= 2047):
        raise ValueError('Invalid STS3215 position or homing')
    return (value + old_offset) % 4096


@contextmanager
def _cleanup():
    """A disconnect or report failure must not replace the original cause."""
    error = sys.exception()
    try:
        yield
    except Exception as cleanup:
        if error is None:
            raise
        error.add_note(f'정리 실패 · {cleanup}')


class _Sweep:
    """Signed displacement from the actual zero, before changing motor homing."""

    def __init__(self, raw, ns, resolution, slope):
        self.zero = raw
        self.period = resolution
        self.center = (resolution - 1) // 2  # SDK half-turn homing frame only
        self.slope = slope
        self.samples = [[ns, raw]]
        self.low = self.high = (0, raw)

    def delta(self, raw):
        if type(raw) is not int or not 0 <= raw < self.period:
            raise ValueError('관절 RAW 누락 또는 유효 범위 이탈')
        return int(unwrap(raw, self.zero, self.period) - self.zero)

    def observe(self, raw, ns):
        last_ns, last = self.samples[-1]
        delta = self.delta(raw)
        if ns <= last_ns or abs(delta-self.delta(last)) >= self.period/2:
            raise ValueError('엔코더 경계 통과 또는 시각 역행 · 다시 측정하세요.')
        self.samples.append([ns, raw])
        self.low = min(self.low, (delta,raw))
        self.high = max(self.high, (delta,raw))

    def incomplete(self, gripper):
        if len(self.samples) < 4:
            return '측정 샘플이 부족합니다. 천천히 움직인 뒤 다시 저장하세요.'
        if gripper:
            if self.high[0] == self.low[0]:
                return '그리퍼 가동 범위를 측정하세요.'
        elif self.low[0] > -10 or self.high[0] < 10:
            return '영점 양쪽을 모두 측정하세요. 이동 순서와 저장 위치는 자유입니다.'

    def bounds(self, *, gripper=False):
        if reason := self.incomplete(gripper):
            raise ValueError(reason)
        return self.center+self.low[0], self.center+self.high[0]

    def row(self, raw):
        low, high = self.low, self.high
        if self.slope is not None and self.slope < 0:
            low, high = high, low
        def angle(delta):
            return delta*self.slope if self.slope is not None else (0. if not delta else None)
        return dict(zero_raw=self.zero, current_raw=raw, current_rad=angle(self.delta(raw)),
                    min_raw=low[1], min_rad=angle(low[0]), max_raw=high[1], max_rad=angle(high[0]),
                    span_rad=abs(self.slope)*self.period/2 if self.slope is not None else None)


def baseline_row(entry, raw=None):
    """Previously published rows are in the post-homing encoder frame."""
    cal = entry['motor']['calibration']
    sweep = _Sweep(entry['anchor_raw'], 0, entry['motor']['resolution'], entry['rad_per_count'])
    sweep.low = cal['range_min']-sweep.zero, cal['range_min']
    sweep.high = cal['range_max']-sweep.zero, cal['range_max']
    row = sweep.row(sweep.zero if raw is None else raw)
    if raw is None:
        row.update(current_raw=None, current_rad=None)
    return row


def _measure(bus, previous, baseline, axes, limits, poll, reply):
    """Sample all six registers together. Only one explicitly armed sweep accumulates."""
    selected = set(axes)
    sweeps, saved, grip = {}, {}, []
    active = None
    message = '보정할 관절을 0°에 맞춘 후 영점을 저장하세요.'
    while True:
        try:
            _check_idle(bus)
            start = time.monotonic_ns()
            raw = bus.sync_read('Present_Position', normalize=False)
            now = time.monotonic_ns()
            if now-start > 200_000_000:
                raise ValueError('관절 샘플이 200ms보다 오래되었습니다. 연결을 확인하세요.')
            rows = {}
            for name in JOINTS:
                value = raw[name]
                _position(value, previous[name].homing_offset)
                if name == active:
                    sweeps[name].observe(value, now)
                if name in sweeps:
                    row = sweeps[name].row(value)
                    row['incomplete'] = sweeps[name].incomplete(name=='gripper')
                    if name=='gripper':
                        row['angles'] = [r['angle_rad'] for r in grip]
                elif name not in selected:
                    row = baseline_row(baseline[name],value)
                else:
                    row = {'current_raw':value}
                rows[name] = dict(row, selected=name in selected, saved=name in saved)
        except Exception as exc:
            raise ValueError(f'관절 측정 · {active or "6축"} · {exc}') from exc
        answer = poll(message, step='measure', active=active, rows=rows, gripper_samples=len(grip),
                      limits_deg=list(map(math.degrees, limits)),partial=bool(baseline))
        if answer is None:
            time.sleep(.015)
            continue
        try:
            event = json.loads(answer)
            if not isinstance(event,dict):
                raise ValueError('관절 보정 명령 형식 오류')
            action, name = event.get('action'), event.get('joint')
            if action in ('zero','train','validation') and time.monotonic_ns()-now > 200_000_000:
                raise ValueError('응답 중 관절 샘플 만료 · 자세를 유지하고 다시 누르세요.')
            message = '영점과 범위를 확인하세요.'
            if action == 'select' and baseline:
                requested = _selection(event['selected'])
                for axis in selected - requested:
                    sweeps.pop(axis,None)
                    saved.pop(axis,None)
                    if axis == 'gripper':
                        grip.clear()
                    if axis == active:
                        active = None
                selected = requested
            elif action == 'finish' and selected and selected == saved.keys():
                reply()
                break
            elif name not in selected or active not in (None,name):
                raise ValueError('현재 측정 중인 관절과 선택을 확인하세요.')
            elif action == 'zero':
                period = bus.model_resolution_table[bus.motors[name].model]
                offset = _position(raw[name], previous[name].homing_offset) - (period-1)//2
                if abs(offset) > 2047:
                    raise ValueError('이 자세의 호밍 오프셋을 기록할 수 없습니다.')
                slope = None if name=='gripper' else math.tau/(period-1)
                sweeps[name] = _Sweep(raw[name],now,period,slope)
                active = name
                saved.pop(name,None)
                if name=='gripper':
                    grip.clear()
                message = f'{name} · 영점 확정. 움직일 수 있는 범위를 천천히 측정하세요.'
            elif name != active:
                raise ValueError('현재 위치에서 영점을 먼저 설정하세요.')
            elif action in ('train','validation') and name=='gripper':
                sweep = sweeps[name]
                angle = math.radians(float(event['degrees']))
                if not limits[0] <= angle <= limits[1] or not angle:
                    raise ValueError('0° 이외의 URDF 범위 내 실측 각도가 필요합니다.')
                delta = sweep.delta(raw[name])
                row = dict(raw=sweep.center+delta, angle_rad=angle, split=action,
                           observed_raw=raw[name], monotonic_ns=now)
                if action == 'train':
                    if abs(delta)<20 or abs(angle)<math.radians(5):
                        raise ValueError('영점에서 5° 및 20 RAW 이상 떨어진 기준 자세가 필요합니다.')
                    grip[:] = [row]
                    sweep.slope = angle / delta
                    message = '기준각 기록 · 다른 자세에서 검증각을 측정하세요. 표시 각도는 검증 전입니다.'
                elif grip:
                    grip[1:] = [row]
                    message = '검증각 기록 · 범위 저장 시 두 자세의 일치 여부를 검증합니다.'
                else:
                    raise ValueError('기준각을 먼저 기록하세요.')
            elif action == 'save':
                sweep = sweeps[name]
                lo, hi = sweep.bounds(gripper=name=='gripper')
                offset = _position(sweep.zero, previous[name].homing_offset) - sweep.center
                item = replace(previous[name], homing_offset=offset, range_min=lo, range_max=hi)
                if name == 'gripper':
                    motor = dict(calibration_hash='draft',calibration=asdict(item),resolution=sweep.period,
                                 mode=bus.motors[name].norm_mode.name,apply_drive_mode=bool(bus.apply_drive_mode))
                    zero = dict(joint=name,raw=sweep.center,angle_rad=0.,split='train',calibration_hash='draft')
                    sweep.slope = _gripper_joint(zero,grip,motor,limits)['rad_per_count']
                saved[name] = item
                active = None
                message = name + ' · 범위 저장 완료. 보정 완료 후 승인해야 장치에 기록됩니다.'
            else:
                raise ValueError('관절 보정 명령을 확인하세요.')
        except (ValueError,KeyError,TypeError) as exc:
            message = f'{active or "관절 선택"} · {exc}'
            reply(message)
        else:
            reply()
            # Present the exact confirmed zero before sampling the next frame.
            if action == 'zero':
                rows[name] = dict(sweeps[name].row(raw[name]), selected=True, saved=False,
                                  incomplete=sweeps[name].incomplete(name=='gripper'))
                poll(message, step='measure', active=name, rows=rows, gripper_samples=len(grip),
                     limits_deg=list(map(math.degrees, limits)),partial=bool(baseline),notify_only=True)

    samples = {}
    for name,sweep in sweeps.items():
        samples[name] = dict(zero_raw=sweep.zero, zero_ns=sweep.samples[0][0],
                             sweep=sweep.samples, zero_after_homing=sweep.center,
                             min_raw=sweep.row(sweep.zero)['min_raw'],max_raw=sweep.row(sweep.zero)['max_raw'])
    if grip:
        samples['gripper']['angles'] = grip
    return saved, samples, grip


def _selection(names):
    if not isinstance(names,list) or any(n not in JOINTS for n in names) or len(names)!=len(set(names)):
        raise ValueError('관절 선택을 다시 확인하세요.')
    return set(names)


def _gripper_joint(zero, samples, motor, limits):
    from scene_contract.so101 import fit_joint, validate_joint
    if motor['mode'] != 'RANGE_0_100' or [r['split'] for r in samples] != ['train','validation']:
        raise ValueError('Expected LeRobot gripper and two distinct degree measurements')
    references = [zero, *[dict(zero, **r, reference_id=uuid.uuid4().hex) for r in samples]]
    result = validate_joint(fit_joint(references, motor, 'gripper', limits, 'gripper_zero_angle'))
    if result['status'] != 'VALIDATED_MANUAL':
        raise ValueError('그리퍼 기준·검증 각도와 영점이 일치하지 않습니다. 측정 자세와 각도를 확인하세요.')
    return result


def _profile(spec, bus, records, model, sdk_hash, gripper_samples, *, retained=None):
    from scene_contract.so101 import SCHEMA, fit_joint, review_joint
    bounds = joint_specs(model)
    entries = {}
    for name, motor in bus.motors.items():
        evidence = dict(joint=name, raw=2047, angle_rad=0., split='train', reference_kind='angle',
                        calibration_hash=sdk_hash, reference_id=uuid.uuid4().hex, evidence='manual')
        motor_spec = dict(calibration_hash=sdk_hash, calibration=records[name], resolution=4096,
                          mode=motor.norm_mode.name, apply_drive_mode=bool(bus.apply_drive_mode))
        if retained and name in retained:
            # Only the digest of the whole SDK file changes for a retained motor.
            entry = copy.deepcopy(retained[name])
            entry['motor']['calibration_hash'] = sdk_hash
            if entry['motor'] != motor_spec or entry['limits'] != bounds[name]['limits']:
                raise ValueError(name + ' 이전 보정과 모터 또는 URDF 정보가 다릅니다.')
            for ref in entry['references']:
                ref['calibration_hash'] = sdk_hash
            entries[name] = entry
        elif name == 'gripper':
            entries[name] = _gripper_joint(evidence, gripper_samples, motor_spec, bounds[name]['limits'])
        else:
            entries[name] = review_joint(fit_joint([evidence], motor_spec, name, bounds[name]['limits']))
    identity = dict(role=spec['role'], port=str(Path(bus.port).resolve()), calibration_sha256=sdk_hash,
                    id=Path(spec['calibration_path']).name if spec['role']=='leader' else spec['sdk']['id'],
                    motors={k:dict(id=m.id,model=m.model) for k,m in bus.motors.items()})
    profile = dict(schema=SCHEMA, procedure='manual_zero_sweep/2', id='profile_'+uuid.uuid4().hex, role=spec['role'],
                   identity=identity, usb_identity_sha256=digest(spec['usb_identity']),
                   urdf_sha256=file_sha256(model), joints=entries,
                   physical_verified=False, created_ns=time.time_ns())
    PrecisionMapper(profile)
    return profile


def _check_idle(bus):
    for register in ('Torque_Enable', 'Operating_Mode'):
        states = bus.sync_read(register, normalize=False)
        if set(states) != set(JOINTS) or any(type(v) is not int or v != 0 for v in states.values()):
            raise ValueError('Torque must be off and all motors in position mode: '+register)


def _journal_path(workspace, spec):
    serial = spec['usb_identity']['serial']
    return Path(workspace).resolve()/'calibration'/('.pending-'+digest(serial)+'.json')


def require_recovered(workspace, spec):
    """Call after obtaining the serial lease, before using a device for execution."""
    if not (spec.get('usb_identity') or {}).get('serial'):
        return
    if workspace is None:
        # Older installations kept the SDK file in devices/<name>/calibration.
        parents = Path(spec['calibration_path']).resolve().parents
        workspace = next((p.parent for p in parents if p.name == 'devices'), None)
        if workspace is None:
            workspace = next((p.parent for p in parents if p.name == 'calibration'), None)
    if workspace is not None:
        path = _journal_path(workspace, spec)
        if path.exists() or path.is_symlink():
            raise ValueError('모터 보정 복구 미확인 · 구동 금지. Precision에서 같은 장치의 레지스터를 대조하세요.')


def _records(table):
    return {key:asdict(table[key]) for key in JOINTS}


def _check_table(bus, table, *, interrupted=False):
    if set(table) != set(JOINTS) or set(bus.motors) != set(JOINTS):
        raise ValueError('Expected six SO101 STS3215 motors')
    for index, name in enumerate(JOINTS, 1):
        motor = bus.motors[name]
        record = table[name]
        if (motor.model != 'sts3215' or motor.id != index or record.id != index
                or bus.model_resolution_table[motor.model] != 4096
                or motor.norm_mode.name != ('RANGE_0_100' if name=='gripper' else 'DEGREES')
                or any(type(v) is not int for v in asdict(record).values())
                or record.drive_mode != 0 or not -2047 <= record.homing_offset <= 2047
                or not 0 <= record.range_min <= 4095 or not 0 <= record.range_max <= 4095
                or (not interrupted and record.range_min >= record.range_max)):
            raise ValueError(name + ' SO101 모터 ID, 방향, 해상도 또는 레지스터를 확인하세요.')


def _binary_register(bus, name):
    values = bus.sync_read(name, normalize=False)
    if set(values) != set(JOINTS) or any(type(v) is not int or v not in (0,1) for v in values.values()):
        raise ValueError(name + ' 레지스터 확인 실패 · 구동 금지')
    return dict(values)


def _write_registers(bus, records, locks, selected, verify):
    """Unlock only approved EEPROM rows. Verify restoration even after partial writes."""
    def set_locks(expected):
        current = _binary_register(bus, 'Lock')
        for name in selected:
            if current[name] != expected[name]:
                bus.write('Lock', name, expected[name], normalize=False)
        if _binary_register(bus, 'Lock') != expected:
            raise ValueError('Lock readback mismatch')

    def restore():
        verify()
        set_locks(locks)

    try:
        if records:
            set_locks({**locks, **dict.fromkeys(records, 0)})
            bus.write_calibration(records)
    except BaseException:
        with _cleanup():
            restore()
        raise
    # Rollback may itself run in an except block. A restore-only error must
    # still propagate, even when sys.exception() sees that earlier failure.
    restore()


def _clear_journal(path, *, rolled_back=False):
    from scene_contract.atomic import sync_directory
    # The process may have died after linking capture.yaml but before committing
    # the register transaction. Never leave that revision selectable after RESTORE.
    publication = read_json(path).get('publication') if rolled_back else None
    if publication:
        devices = path.parent.parent/'devices'
        root = devices/publication['directory']
        if root.parent != devices or root.name in ('', '..') or root.resolve() != root:
            raise ValueError('복구 대상 장치 구성 경로를 확인하세요.')
        destination = root/'capture.yaml'
        if destination.is_file() and not destination.is_symlink():
            stat = destination.stat()
            if ([stat.st_dev, stat.st_ino] == publication['identity']
                    and file_sha256(destination) == publication['sha256']):
                destination.rename(root/('.rolled-back-'+uuid.uuid4().hex+'.yaml'))
                sync_directory(root)
    path.unlink()
    sync_directory(path.parent)


def _reconcile(bus, spec, previous, journal, prompt, verify):
    """An interrupted write is never cleared by selecting an older file."""
    if not journal.exists() and not journal.is_symlink():
        return
    pending = read_json(journal)
    if (pending.get('schema') != 'so101.pending-register-write/2' or journal.is_symlink()
            or pending['usb_identity'] != spec['usb_identity'] or pending['role'] != spec['role']
            or pending['device_id'] != spec['sdk']['id']):
        raise ValueError('복구 대상 장치 ID 불일치 · 구동 금지')
    before = {name:replace(previous[name], **pending['before'][name]) for name in JOINTS}
    _check_table(bus, before)
    target = {name:replace(previous[name], **pending['target'][name]) for name in JOINTS}
    _check_table(bus, target)
    selected = pending['changed']
    locks = pending['locks']
    current = _binary_register(bus, 'Lock')
    if (not selected or not set(selected) <= set(JOINTS) or set(locks) != set(JOINTS)
            or any(type(v) is not int or v not in (0,1) for v in locks.values())
            or any((current[n] != locks[n] and (n not in selected or current[n] != 0))
                   or (n not in selected and target[n] != before[n]) for n in JOINTS)):
        raise ValueError('복구 대상 Lock 또는 관절 불일치 · 구동 금지')
    if previous != before or current != locks:
        # Do not write onto unrelated replacement hardware. A partial update
        # can only have old or proposed values for each individual register.
        for name, record in _records(previous).items():
            if any(v not in (pending['before'][name][k], pending['target'][name][k])
                   for k, v in record.items()):
                raise ValueError(name + ' 보정 중단 이후 다른 레지스터 변경 감지 · 구동 금지')
        changed = [name for name in JOINTS if previous[name] != before[name]]
        details = '\n'.join([_changes(name, previous[name], before[name]) for name in changed] +
                            [f'{n} Lock {current[n]} → {locks[n]}' for n in selected if current[n]!=locks[n]])
        response = prompt('RESTORE · ' + spec['role'] + ' · ' + spec['usb_identity']['serial']
                          + '\n이전 쓰기가 중단됐습니다. 아래 레지스터를 쓰기 전 값으로 복구합니다.\n'
                          + details, step='restore')
        if response != 'RESTORE':
            raise InterruptedError('복구 취소 · 구동 금지')
        verify()
        _check_idle(bus)
        if (read_json(journal) != pending or bus.read_calibration() != previous
                or _binary_register(bus, 'Lock') != current):
            raise ValueError('복구 승인 중 장치 또는 기록 변경 · 구동 금지')
        _write_registers(bus, {name:before[name] for name in changed}, locks, selected, verify)
    verify()
    _check_idle(bus)
    if bus.read_calibration() != before or _binary_register(bus, 'Lock') != locks:
        raise ValueError('모터 보정 복구 미확인 · 구동 금지')
    _clear_journal(journal, rolled_back=True)
    raise InterruptedError('이전 레지스터 대조 완료 · 장치 설정을 확인한 후 보정을 다시 시작하세요.')


def _write_verified(bus, previous, target, publish, *, changed=None, verify=lambda:None, journal=None):
    """No motion command. Restore the observed register values on partial failure."""
    axes = JOINTS if changed is None else changed
    def selected(table):
        return {name:table[name] for name in axes}
    verify()
    _check_idle(bus)
    if bus.read_calibration() != previous:
        raise ValueError('Motor calibration changed during measurement')
    locks = _binary_register(bus, 'Lock')
    if journal:
        path, spec = journal
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, dict(schema='so101.pending-register-write/2', role=spec['role'],
                    usb_identity=spec['usb_identity'], device_id=spec['sdk']['id'],
                    locks=locks, changed=list(axes),
                    before=_records(previous), target=_records(target), started_ns=time.time_ns()), exclusive=True)
    try:
        _write_registers(bus, selected(target), locks, axes, verify)
        verify()
        _check_idle(bus)
        if bus.read_calibration() != target:
            raise ValueError('Calibration readback mismatch')
        publish()
    except BaseException as exc:
        try:
            verify()
            _check_idle(bus)
            _write_registers(bus, selected(previous), locks, axes, verify)
            verify()
            _check_idle(bus)
            if bus.read_calibration() != previous:
                raise ValueError('Rollback readback mismatch')
            if journal:
                _clear_journal(path, rolled_back=True)
        except BaseException as rollback:
            raise RuntimeError(f'모터 보정 복구 미확인 · 구동 금지. {exc} / {rollback}') from rollback
        raise
    if journal:
        _clear_journal(path)


def _measured(inputs,prefix):
    from real2sim_builder.files import read
    try:
        role = 'leader' if prefix else 'follower'
        profile = load_profile(inputs[prefix+'calibration_profile'],role=role)
        if profile.get('procedure') != 'manual_zero_sweep/2' or set(profile['joints'])!=set(JOINTS):
            return False
        grip = profile['joints']['gripper']
        if (grip.get('status') != 'VALIDATED_MANUAL' or grip.get('reference_mode') != 'gripper_zero_angle'
                or grip['motor']['mode'] != 'RANGE_0_100'
                or [r['split'] for r in grip['references']] != ['train','train','validation']
                or any(not grip['motor']['calibration']['range_min'] <= r['raw'] <= grip['motor']['calibration']['range_max']
                       for r in grip['references'])):
            return False
        spec = read(inputs[prefix+'device_profile'])
        calibration = (Path(inputs[prefix+'device_profile']).parent/spec['calibration_path']).resolve()
        records = read_json(calibration)
        identity = profile['identity']
        return (spec['role']==role==identity['role'] and identity['id']==(calibration.name if prefix else spec['sdk']['id'])
                and calibration.name==spec['sdk']['id']+'.json'
                and profile.get('usb_identity_sha256')==digest(spec['usb_identity'])
                and identity['calibration_sha256']==file_sha256(calibration)
                and profile['urdf_sha256']==file_sha256(inputs['robot_model'])
                and all(entry['anchor_raw']==2047 and entry['reference_angle_rad']==0.
                        and entry['motor']['calibration']==records[name]
                        and entry['motor']['calibration_hash']==identity['calibration_sha256']
                        for name,entry in profile['joints'].items()))
    except (KeyError,TypeError,ValueError,OSError,AttributeError):
        return False


def bind_project(workspace,configuration,project,expected_sha256):
    from real2sim_builder.files import read
    from .registration import activate_device_configuration
    workspace = Path(workspace).resolve()
    config = Path(configuration).resolve()
    if (config.parent.parent!=workspace/'devices' or config.name!='capture.yaml'
            or Path(project).resolve().parent!=workspace/'scenes' or file_sha256(config)!=expected_sha256):
        raise ValueError('선택한 프로젝트와 보정 구성을 다시 확인하세요.')
    inputs = {k:str((config.parent/v).resolve()) for k,v in read(config)['inputs'].items()}
    roles = [p for p in ('','leader_') if p+'calibration_profile' in inputs]
    if not roles or any(not _measured(inputs,p) for p in roles):
        raise ValueError('사용할 로봇의 영점·범위와 그리퍼 기준·검증 각도(°)를 먼저 저장하세요.')
    for prefix in roles:
        require_recovered(workspace, read(inputs[prefix+'device_profile']))
    return activate_device_configuration(workspace,config,project=project)


def review_rows(profile):
    """Display the common, representable interval without altering measured limits."""
    mapper = PrecisionMapper(profile)
    bounds = {name:profile['joints'][name]['limits'] for name in JOINTS}
    allowed = mapper.command_limits(bounds)
    rows = []
    for name in JOINTS:
        entry = profile['joints'][name]
        record = entry['motor']['calibration']
        low, high = allowed[name]
        if low >= high or not low <= 0 <= high:
            raise ValueError(name + ' 영점을 포함한 사용 가능 구간이 없습니다.')
        measured = sorted((raw-entry['anchor_raw'])*entry['rad_per_count']
                          for raw in (record['range_min'], record['range_max']))
        reason = ['URDF' if measured[0] < bounds[name][0] else '실측',
                  'URDF' if measured[1] > bounds[name][1] else '실측']
        rows.append(dict(joint=name, zero=entry['anchor_raw'], low=record['range_min'],
                         high=record['range_max'], direction=entry['direction'],
                         usable_deg=[math.degrees(low),math.degrees(high)],
                         status=entry['status'], limits=reason))
    return rows


def _changes(name, old, new):
    return (f'{name}  ID {old.id}  H {old.homing_offset} → {new.homing_offset}  '
            f'Raw [{old.range_min}, {old.range_max}] → [{new.range_min}, {new.range_max}]')


def _fresh(plan, bus, spec, root, source, prompt, poll, *, checkpoint=lambda:None, reply=lambda reason=None:None):
    from real2sim_builder.files import read
    from scene_contract.calibration_set import read_set
    from .devices import set_serial_exclusive
    from .registration import activate_device_configuration, publish_calibration, verify_serial
    from ..recipe import verify_prepared_inputs

    role = spec['role']
    prefix = 'leader_' if role=='leader' else ''
    workspace = source.parents[2]
    journal = _journal_path(workspace, spec)
    model = Path(plan.resolved_inputs['robot_model']['path'])
    data = read(source)
    parent = read_set(source)
    inputs = data['inputs'] = {k:str((source.parent/v).resolve()) for k,v in data['inputs'].items()}
    inputs['robot_model'] = str(model.resolve())
    start = prompt(role + ' · ' + spec['usb_identity']['serial'] +
                   ' · 정지 상태와 지지대를 확인하세요. 확인 시 토크를 해제합니다. 모터 보정 쓰기는 마지막 승인 후 진행됩니다.',
                   step='start')
    try:
        request = json.loads(start)
        axes = _selection(request['selected'])
    except (KeyError,ValueError,TypeError) as error:
        raise ValueError('현장 승인과 관절 선택을 다시 확인하세요.') from error
    if not axes:
        raise ValueError('보정할 관절을 선택하세요.')
    baseline = {}
    if parent and role in parent['roles'] and _measured(inputs,prefix):
        baseline = parent['roles'][role]['profile']['joints']
    if not baseline and len(axes)!=len(JOINTS):
        raise ValueError('부분 보정에는 동일한 장치·모델의 기준 보정본이 필요합니다.')
    project = request.get('project')
    def verify_source():
        verify_prepared_inputs(plan)
        if (read_set(source) != parent or
                ('source_sha256' in request and file_sha256(source)!=request['source_sha256'])):
            raise ValueError('기준 보정본 변경 · 장치 설정을 다시 선택하세요.')
        if project:
            folder = Path(project).resolve()
            if (folder.parent != workspace/'scenes' or
                    file_sha256(folder/'project.yaml') != request.get('project_sha256')):
                raise ValueError('프로젝트 또는 연결 장치 변경 · 장치 설정을 다시 선택하세요.')

    verify_source()
    interrupted = journal.exists()
    exclusive = False
    def verify():
        verify_serial(spec['usb_identity'], bus.port)
        _check_table(bus, previous, interrupted=interrupted)

    try:
        bus.connect()
        set_serial_exclusive(bus, True)
        exclusive = True
        verify_serial(spec['usb_identity'], bus.port)
        previous = copy.deepcopy(bus.read_calibration())
        verify()
        checkpoint()
        # Feetech.disable_torque also unlocks the EEPROM on every selected motor.
        _binary_register(bus, 'Lock')
        torque = _binary_register(bus, 'Torque_Enable')
        if any(value and name not in axes for name,value in torque.items()):
            raise ValueError('기존 유지 관절의 토크가 켜져 있습니다. 팔을 지지하고 토크 상태를 먼저 확인하세요.')
        for name, enabled in torque.items():
            if enabled:
                bus.write('Torque_Enable', name, 0, normalize=False)
        _check_idle(bus)
        _reconcile(bus, spec, previous, journal, prompt, verify)
        _check_table(bus, previous)
        if baseline and _records(previous) != parent['roles'][role]['sdk']:
            if len(axes)!=len(JOINTS):
                raise ValueError('기존 보정본과 장치 레지스터가 다릅니다. 여섯 축을 다시 측정하세요.')
            baseline = {}
        saved, samples, gripper_samples = _measure(
            bus, previous, baseline, axes, joint_specs(model)['gripper']['limits'], poll, reply)
        axes = tuple(n for n in JOINTS if n in saved)
        retained = {n:baseline[n] for n in JOINTS if n not in axes}
        target = {**previous, **saved}
        records = _records(target)
        cal = Path(spec['calibration_path'])
        profile = _profile(spec, bus, records, model, digest(records), gripper_samples, retained=retained)
        rows = review_rows(profile)
        precision = root/(role+'-precision.json')
        device = root/(role+'.json')
        hashes = {cal:digest(records), precision:digest(profile), device:digest(spec)}
        inputs[prefix+'device_profile'] = str(device)
        inputs[prefix+'calibration_profile'] = str(precision)
        other = 'leader_' if role=='follower' else ''
        if other+'device_profile' in inputs and not _measured(inputs,other):
            inputs.pop(other+'calibration_profile',None)
            data['stage'] = 'scene_capture'
        if ({'device_profile','calibration_profile'} <= inputs.keys() and ('camera_config' in inputs or
                (data['execution'].get('direct_sight') is True and 'leader_calibration_profile' in inputs))):
            data['stage'] = 'capture_session'
        destination = root/'capture.yaml'
        review = '기준 보정본 · ' + (parent['revision'] if parent else '없음')
        review += '\n프로젝트 · ' + (Path(project).name+' (발행 후 별도 적용)' if project else '선택 안 함')
        review += '\n기존 유지 · ' + (', '.join(retained) or '없음')
        if parent and parent['effective']:
            review += '\nSim / Real 오차 보정 · ' + ('Follower 기준 변경으로 재검토 필요' if role=='follower' else '기존 유지')
        review += '\n' + '\n'.join(_changes(k, previous[k], target[k]) +
            f" · 영점 RAW {samples[k]['zero_raw']} → 호밍 후 {samples[k]['zero_after_homing']}" for k in axes)
        grip = profile['joints']['gripper']
        review += '\n그리퍼 URDF 기준 · ' + ', '.join(
            f"Raw {r['raw']} = {math.degrees(r['angle_rad']):.3f}°" for r in grip['references'])
        review += f"  · 검증 오차 {grip['validation']['max_error_deg']:.3f}°"
        response = prompt('APPLY · '+role+' · '+spec['usb_identity']['serial']+' · 수동 영점 및 범위 검토\n'+review+
                          '\n승인하면 위 관절의 모터 레지스터에 기록합니다. 기존 장치 구성과 달라질 수 있습니다.',
                          step='apply', rows=rows)
        if response != 'APPLY':
            raise InterruptedError('Calibration write declined')
        verify_source()
        if destination.exists():
            raise ValueError('Calibration selection changed during review')
        for file, payload in ((cal,records),(precision,profile),(device,spec)):
            atomic_json(file,payload,exclusive=True)
        before = {}
        for name, item in target.items():
            raw = before[name] = bus.read('Present_Position', name, normalize=False)
            pos = (_position(raw, previous[name].homing_offset) - item.homing_offset) % 4096
            if not item.range_min <= pos <= item.range_max:
                raise ValueError(f'{name} 현재 Raw {pos}가 새 측정 범위 [{item.range_min}, {item.range_max}] 밖입니다.')

        def record_publication(draft):
            verify_source()
            # The publisher links this exact inode. Record ownership before that
            # link becomes visible so recovery cannot hide a replacement file.
            stat = draft.stat()
            pending = read_json(journal)
            pending['publication'] = dict(directory=root.name, identity=[stat.st_dev, stat.st_ino],
                                          sha256=file_sha256(draft))
            atomic_json(journal, pending)

        def publish():
            if any(file_sha256(p) != h for p,h in hashes.items()):
                raise ValueError('Calibration files changed before publication')
            feedback = {}
            for name, item in target.items():
                raw = feedback[name] = bus.read('Present_Position',name,normalize=False)
                if type(raw) is not int or not item.range_min <= raw <= item.range_max:
                    raise ValueError(f'{name} 새 호밍 후 Raw {raw}가 측정 범위 [{item.range_min}, {item.range_max}] 밖입니다.')
            verify_source()
            checkpoint()
            verify()
            _check_idle(bus)
            readback = _records(bus.read_calibration())
            if readback != records:
                raise ValueError('Calibration readback changed before publication')
            evidence = plan.output_path/'measurement.json'
            atomic_json(evidence, dict(schema='so101.manual-measurement/1', procedure=profile['procedure'],
                role=role, usb_identity=spec['usb_identity'], device_id=spec['sdk']['id'],
                changed=list(axes), before=_records(previous), readback=readback,
                samples=samples, sweep_columns=['monotonic_ns','raw_before_homing'],
                raw_before=before, raw_after=feedback, readback_ns=time.monotonic_ns(),
                physical_verified=False, profile_sha256=hashes[precision]), exclusive=True)
            publish_calibration(workspace=workspace, source=source, destination=destination,
                                data=data, evidence=evidence, before_publish=record_publication)

        checkpoint()
        _write_verified(bus, previous, target, publish, changed=axes, verify=verify, journal=(journal,spec))
    finally:
        with _cleanup():
            try:
                if exclusive and bus.is_connected:
                    set_serial_exclusive(bus, False)
            finally:
                with _cleanup():
                    disconnect_read_only_bus(bus)

    activation_error = None
    try:
        activate_device_configuration(workspace, destination)
    except (OSError, ValueError, KeyError) as exc:
        activation_error = str(exc)
    return dict(active=activation_error is None, activation_error=activation_error,
                configuration_path=str(destination), source_configuration_path=str(source),
                profile_path=str(precision), path=str(precision), sdk_calibration_changed=True,
                physical_verified=False, sha256=hashes[precision])
