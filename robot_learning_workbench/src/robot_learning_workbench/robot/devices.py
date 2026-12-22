"""Concrete SO101 device boundaries. Construction/import never opens a port.

The supplied SDK object is an official device or a fake of that same concrete API.
No automatic calibration, scanning, command retry or implicit active profile lookup.
"""
from dataclasses import dataclass, asdict, is_dataclass
from pathlib import Path
from collections import deque
from threading import Event,Lock,Thread
import copy
import hashlib
import math
import time
from .calibration import (JOINTS, PrecisionMapper, profile_for_model, values,
                          joint_angle, fingerprint)


@dataclass(frozen=True)
class DeviceIssue:
    field: str
    reason: str


class DeviceError(RuntimeError):
    def __init__(self, phase, message, *, effect='unknown', cleanup=None):
        self.code='DEVICE_ERROR'; self.phase=phase; self.message=str(message)
        self.effect=effect; self.cleanup=cleanup; self.issues=(DeviceIssue(phase,str(message)),)
        super().__init__(phase + ': ' + str(message))


@dataclass(frozen=True)
class CleanupResult:
    port_closed: bool
    torque_release_requested: bool
    torque_state: str
    errors: tuple[str,...]=()


def stamp(): return {'monotonic_ns':time.monotonic_ns(), 'unix_ns':time.time_ns()}
def _record(value): return asdict(value) if is_dataclass(value) else dict(value)


def motor_margin(calibration, raw):
    """Signed distance to the closer SDK register limit, without clamping."""
    low, high = calibration.range_min, calibration.range_max
    if type(raw) is not int:
        raise ValueError(f'Expected integer Present_Position, received {raw!r}')
    return dict(raw=raw, range_min=low, range_max=high, margin_raw=min(raw-low, high-raw))


def describe_motor_margin(name, detail):
    return (f"{name} raw={detail['raw']} [{detail['range_min']}, {detail['range_max']}] "
            f"margin={detail['margin_raw']:+d} counts")


def teleop_endpoint(device, name, detail, model_bounds, *, measured=None):
    """Nearest taught endpoint for a small Teleop observation overrun, else None."""
    entry = device.precision_mapper.profile['joints'][name]
    raw = detail['raw']
    if (entry.get('reference_mode') != 'encoder_zero' or detail['margin_raw'] >= 0
            or not 0 <= raw < entry['motor']['resolution']):
        return None
    endpoint = detail['range_min'] if raw < detail['range_min'] else detail['range_max']
    tolerance = math.radians(1.0)
    if abs((raw - endpoint) * entry['rad_per_count']) > tolerance:
        return None
    angle = joint_angle(entry, raw, observation=True)
    edge = joint_angle(entry, endpoint, observation=True)
    low, high = model_bounds[name]
    if (not low <= angle <= high or not low <= edge <= high
            or not entry['limits'][0] <= angle <= entry['limits'][1]
            or not entry['limits'][0] <= edge <= entry['limits'][1]
            or not abs(angle - edge) <= tolerance
            or (measured is not None and not math.isclose(angle, measured, rel_tol=0., abs_tol=1e-9))):
        return None
    return endpoint


def _file_stamp(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def close_devices(devices):
    """Attempt every owned resource once; retain all errors instead of masking them."""
    results={}; errors=[]
    for name, device in devices.items():
        if device is None: continue
        try: results[name]=device.close()
        except BaseException as exc: errors.append((name,exc));results[name]=getattr(exc,'cleanup',None)
    if errors:
        error=DeviceError('close_devices','; '.join(name+': '+str(exc) for name,exc in errors))
        error.results=results
        raise error from errors[0][1]
    return results


def serial_lease(port):
    """Process-scoped OS lock shared by all concrete SDK connection paths."""
    import os,fcntl
    key=hashlib.sha256(str(Path(port).resolve()).encode()).hexdigest()
    fd=os.open('/tmp/rlw-'+str(os.getuid())+'-serial-'+key+'.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    lock=os.fdopen(fd,'r+b')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BaseException:lock.close();raise
    return lock


def disconnect_read_only_bus(bus):
    """Close even a partially opened SDK connection without writing torque."""
    if not bus.is_connected:
        return
    try:
        bus.disconnect(disable_torque=False)
    except BaseException as error:
        if bus.is_connected:
            try:
                bus.port_handler.closePort()
            except BaseException as fallback:
                error.add_note(f'Closing the serial port also failed: {fallback}')
        raise


def camera_device_path(index_or_path):
    """Identify V4L2 index and symlink aliases without opening the camera."""
    path = Path(f'/dev/video{index_or_path}') if isinstance(index_or_path, int) else Path(index_or_path)
    return path.resolve()


def stereo_camera_configs(configs, *, names_error, resolution_error, distinct_error):
    """Validate the capture rig before constructing SDK readers."""

    if set(configs) != {'side', 'wrist'}:
        raise ValueError(names_error)
    from lerobot.cameras.opencv.configuration_opencv import OpenCVCameraConfig

    checked = {}
    paths = set()
    for name, settings in configs.items():
        # Lens metadata belongs to the Scene raster check, not the OpenCV device constructor.
        config = OpenCVCameraConfig(**{k:v for k,v in settings.items() if k not in ('K','distortion')})
        if (config.width, config.height, config.fps) != (640, 480, 30):
            raise ValueError(resolution_error)
        paths.add(camera_device_path(config.index_or_path))
        checked[name] = config
    if len(paths) != len(checked):
        raise ValueError(distinct_error)
    return checked


def set_serial_exclusive(bus, enabled):
    import fcntl,termios
    fcntl.ioctl(bus.port_handler.ser.fileno(),termios.TIOCEXCL if enabled else termios.TIOCNXCL)


def offline_motor_tables(port, calibration_bytes):
    """Build SDK declarations only. Neither fake nor offline devices open a port."""
    import json
    from lerobot.motors import Motor, MotorCalibration, MotorNormMode
    from lerobot.motors.motors_bus import MotorsBus
    from lerobot.motors.feetech.feetech import FeetechMotorsBus

    motors = {n: Motor(i+1, 'sts3215', MotorNormMode.RANGE_0_100 if n == 'gripper' else MotorNormMode.DEGREES)
              for i, n in enumerate(JOINTS)}
    data = json.loads(calibration_bytes)
    if set(data) != set(JOINTS):
        raise ValueError('Six SDK motor calibration records required')
    for n, c in data.items():
        if set(c) != {'id','drive_mode','homing_offset','range_min','range_max'} or any(type(v) is not int for v in c.values()):
            raise ValueError('Invalid integer SDK calibration')
        if c['id'] != motors[n].id or c['drive_mode'] not in (0,1) or not 0 <= c['range_min'] < c['range_max'] < 4096:
            raise ValueError('Invalid SDK motor ID/range')
    # The base initializer only builds tables. Feetech.__init__ creates serial handles.
    bus = object.__new__(FeetechMotorsBus)
    MotorsBus.__init__(bus, port, motors, {n: MotorCalibration(**c) for n, c in data.items()})
    return bus


def raw_sdk(spec, profile):
    """Only the selected hardware measurement supplies homing and register ranges."""
    if 'calibration_set' in spec:
        return {n:profile['joints'][n]['motor']['calibration'] for n in JOINTS}
    import json
    saved = json.loads(Path(spec['calibration_path']).read_bytes())
    if not isinstance(saved,dict) or any(saved.get(n) != joint['motor']['calibration'] for n,joint in profile['joints'].items()):
        raise ValueError('Motor calibration differs from Precision measurement')
    return saved


class Follower:
    """Read-only connect, explicit hold/configure activation and RAW commands."""
    role='follower'
    @classmethod
    def from_config(cls, config, **binding):
        """Construct the installed official SDK device; connection remains explicit."""
        from importlib.metadata import version
        if version('lerobot') != '0.4.1': raise ValueError('LeRobot 0.4.1 required')
        if cls.role=='leader':
            from lerobot.teleoperators.so101_leader.so101_leader import SO101Leader as sdk_type
        else:
            from lerobot.robots.so101_follower.so101_follower import SO101Follower as sdk_type
            if config.cameras or config.max_relative_target is not None or not config.use_degrees or not config.disable_torque_on_disconnect:
                raise ValueError('Expected degree-mode SO101 without cameras/relative target rewrite')
        if binding.get('measured'):
            from tempfile import TemporaryDirectory
            from lerobot.motors import MotorCalibration
            # SDK constructors can auto-load a calibration directory. Keep them
            # isolated from any stale sidecar before installing measured values.
            config = copy.copy(config)
            with TemporaryDirectory(prefix='so101-registers-') as scratch:
                config.calibration_dir = Path(scratch)
                device = sdk_type(config)
            profile = binding['profile']
            registers = {n:MotorCalibration(**profile['joints'][n]['motor']['calibration']) for n in JOINTS}
            device.calibration = device.bus.calibration = registers
        else:
            device = sdk_type(config)
        # Production SDK devices are observation-only. Full-axis activation/send
        # remains available only to explicit in-memory devices in tests.
        binding['read_only']=True
        return cls(device,**binding)
    def __init__(self, device, *, profile, calibration_path, identity, model_hash,
                 source_model=None, execution_model=None, read_only=False, measured=False):
        self.device=device; self.bus=device.bus; self.identity=copy.deepcopy(identity)
        self.calibration_path=Path(calibration_path)
        self.profile=profile_for_model(profile,model_hash,source_model=source_model,execution_model=execution_model)
        self.precision_mapper=PrecisionMapper(self.profile)
        self._mapping_hash=self.precision_mapper.metadata()['sha256']
        self._bound_profile = copy.deepcopy(self.profile)
        self.measured = measured
        self._sdk_stamp = None
        self._bound_motor_specs = None
        self._closed=False; self._connected=False; self._activated=False; self._sending=False
        self.last_raw=None; self._last_goal_ns=None
        self.cleanup=None; self.metadata={'joint_units':['rad']*6, 'joint_order':list(JOINTS), 'raw_units':'homed_counts'}
        self._sdk_bus=any(c.__module__.startswith('lerobot.') for c in type(self.bus).__mro__)
        self.read_only=bool(read_only or self._sdk_bus)
        self._port_lock=None;self._kernel_lock=False
        self._supervised_hold_pending = False
        self._torque_enabled_by_session = set()
        self.torque_commands = 0
        self.supervised_stop = None

    def _check_identity(self, *, hardware=False):
        if getattr(self,'usb_identity',None):
            from .registration import verify_serial
            verify_serial(self.usb_identity,self.bus.port)
        if self.identity != self.profile['identity'] or self.identity.get('role') != self.role or self.profile.get('role') != self.role:
            raise ValueError('Precision device/role identity mismatch')
        if getattr(getattr(self.device, 'config', None), 'max_relative_target', None) is not None:
            raise ValueError('Relative target rewriting is not supported')
        identifier=self.calibration_path.name if self.role=='leader' else self.device.id
        if str(Path(self.bus.port).resolve()) != self.identity['port'] or identifier != self.identity['id']:
            raise ValueError('SDK port/device id mismatch')
        if not self.measured:
            stamp = _file_stamp(self.calibration_path)
            if stamp != self._sdk_stamp:
                try:
                    raw_sdk({'calibration_path':self.calibration_path}, self.profile)
                except ValueError as exc:
                    raise ValueError('Motor calibration measurement changed') from exc
                self._sdk_stamp = stamp
        if hardware and not self.device.is_calibrated:
            raise ValueError('Motor calibration registers mismatch')
        self._verify_motor_specs()

    def _verify_motor_specs(self):
        if self.precision_mapper.profile != self._bound_profile or self.profile != self._bound_profile:
            raise ValueError('Precision mapping changed')
        bus = self.bus
        identities = self.identity['motors']
        if bus.motors.keys() != identities.keys():
            raise ValueError('Motor identity mismatch')
        if self._bound_motor_specs is not None:
            if self.motor_specs != self._bound_motor_specs:
                raise ValueError('Verified motor specifications changed')
            drive_mode = bool(bus.apply_drive_mode)
            for name in JOINTS:
                motor, bound, spec = bus.motors[name], identities[name], self._bound_motor_specs[name]
                if motor.id != bound['id'] or motor.model != bound['model']:
                    raise ValueError('Motor identity mismatch')
                if motor.norm_mode.name != spec['mode']:
                    raise ValueError('Motor normalization mismatch')
                if (bus.calibration[name] != self._bound_motor_calibration[name]
                        or bus.model_resolution_table[motor.model] != spec['resolution']
                        or drive_mode != spec['apply_drive_mode']):
                    raise ValueError('Profile motor spec mismatch')
            return
        motor_specs={}
        for n in JOINTS:
            motor=bus.motors[n]
            if motor.id != identities[n]['id'] or motor.model != identities[n]['model']:
                raise ValueError('Motor identity mismatch')
            spec={'calibration_hash':self.identity['calibration_sha256'],'calibration':_record(bus.calibration[n]),
                  'resolution':bus.model_resolution_table[motor.model], 'mode':motor.norm_mode.name,'apply_drive_mode':bool(bus.apply_drive_mode)}
            if spec['mode'] != ('RANGE_0_100' if n=='gripper' else 'DEGREES'): raise ValueError('Motor normalization mismatch')
            if n in self.profile['joints'] and spec != self.profile['joints'][n]['motor']: raise ValueError('Profile motor spec mismatch')
            motor_specs[n]=spec
        self.motor_specs=motor_specs
        self._bound_motor_specs = copy.deepcopy(motor_specs)
        self._bound_motor_calibration = {name: copy.deepcopy(bus.calibration[name]) for name in JOINTS}

    def connect(self):
        if self._connected or self._closed: raise DeviceError('connect','Already connected or closed',effect='not_applied')
        try:
            if self.read_only:
                self._port_lock=serial_lease(self.bus.port)
                if getattr(self, 'usb_identity', None):
                    from .sdk_calibration import require_recovered

                    require_recovered(None, dict(usb_identity=self.usb_identity,
                                                 calibration_path=str(self.calibration_path)))
            self.bus.connect()  # Official device.connect would configure/calibrate.
            if self._sdk_bus:
                set_serial_exclusive(self.bus,True)
                self._kernel_lock=True
            self._check_identity(hardware=True)
            if self.role=='follower' and set(self.device.action_features) != {n+'.pos' for n in JOINTS}: raise ValueError('Unexpected action schema')
            self._connected=True
        except BaseException as exc:
            try: self.close()
            except DeviceError: pass
            raise DeviceError('connect',str(exc),effect='unknown',cleanup=self.cleanup) from exc

    def read(self):
        if not self._connected: raise DeviceError('read','Not connected',effect='not_applied')
        try:
            # Keep the full identity check at connect and at the command boundary.
            self._verify_motor_specs()
            start = stamp()
            raw = self.bus.sync_read('Present_Position', normalize=False)
            end = stamp()
            self.last_raw = dict(raw)
            measured = self.precision_mapper.raw_to_observation(raw)
            return measured, {'start':start, 'end':end}
        except BaseException as exc: raise DeviceError('read',str(exc),effect='not_applied') from exc

    def activate(self):
        if self.read_only:raise DeviceError('activate','ARM_MOTION_NOT_APPROVED: real device is observation-only',effect='not_applied')
        if not self._connected: raise DeviceError('activate','Not connected',effect='not_applied')
        try: self._check_identity(hardware=True)
        except BaseException as exc: raise DeviceError('activate',str(exc),effect='not_applied') from exc
        if self._activated:
            self._sending=True
            return
        try:
            self.bus.disable_torque()
            present=self.bus.sync_read('Present_Position',normalize=False)
            values(present)
            self.bus.sync_write('Goal_Position',present,normalize=False)
            if values(self.bus.sync_read('Goal_Position',normalize=False)) != present:
                raise ValueError('Hold target readback mismatch; configure not called')
            self.device.configure()  # SDK may enable torque even when configure raises.
            self._activated=True; self._sending=True
        except BaseException as exc:
            try: self.close()
            except DeviceError: pass
            raise DeviceError('activate',str(exc),effect='unknown',cleanup=self.cleanup) from exc

    def _begin_supervised_motion(self):
        if self.role != 'follower' or not self._connected:
            raise ValueError('Supervised motion requires a connected Follower')
        if self.supervised_stop and self.supervised_stop['state'] == 'unknown':
            raise ValueError('Follower stop was not verified; reconnect before starting motion')
        self.supervised_stop = None
        self._supervised_hold_pending = True

    def _enable_supervised_torque(self, joints):
        if not self._supervised_hold_pending:
            raise ValueError('Supervised goal authority is not active')
        # A write can reach the motor even when its acknowledgement is lost.
        self._torque_enabled_by_session.update(joints)
        self.torque_commands += len(joints)
        self.bus.sync_write('Torque_Enable', dict.fromkeys(joints, 1), normalize=False, num_retry=0)

    def _release_supervised_torque(self):
        owned = [n for n in JOINTS if n in self._torque_enabled_by_session]
        if owned:
            if not self.bus.is_connected:
                raise ValueError('Follower disconnected before session-owned torque release')
            self.bus.sync_write('Torque_Enable', dict.fromkeys(owned, 0), normalize=False, num_retry=0)
            torque = self.bus.sync_read('Torque_Enable', normalize=False)
            if any(torque.get(n) != 0 for n in owned):
                raise ValueError('Session-owned Follower torque release not confirmed')
            self._torque_enabled_by_session.difference_update(owned)
        return owned

    def stop(self, *, teleop_bounds=None):
        """End goal authority and attempt a verified hold for supervised motion."""
        self._sending=False; self._last_goal_ns=None
        self._gripper_proposal=None
        if not self._supervised_hold_pending:
            return self.supervised_stop
        self._supervised_hold_pending = False
        powered = set(JOINTS)
        held = []
        released = []
        errors = []
        invalid = {}
        try:
            if not self.bus.is_connected:
                raise ValueError('Follower disconnected before stop hold')
            torque = self.bus.sync_read('Torque_Enable', normalize=False)
            if set(torque) != set(JOINTS) or any(v not in (0, 1) for v in torque.values()):
                raise ValueError('Unknown Follower torque state at stop')
            powered = {n for n in JOINTS if torque[n]}
            if powered:
                mode = self.bus.sync_read('Operating_Mode', normalize=False)
                present = self.bus.sync_read('Present_Position', normalize=False)
                goal = {n: present[n] for n in JOINTS if n in powered}
                existing = None
                for name, raw in goal.items():
                    detail = motor_margin(self.bus.calibration[name], raw)
                    if detail['margin_raw'] < 0:
                        # A stop must never request a new return-to-limit movement.
                        endpoint = (teleop_endpoint(self, name, detail, teleop_bounds)
                                    if teleop_bounds is not None else None)
                        if endpoint is not None:
                            if existing is None:
                                existing = self.bus.sync_read('Goal_Position', normalize=False)
                            if existing.get(name) == endpoint:
                                goal[name] = endpoint
                                continue
                        invalid[name] = detail
                    elif teleop_bounds is not None:
                        entry = self.precision_mapper.profile['joints'][name]
                        angle = joint_angle(entry, raw, observation=True)
                        low, high = teleop_bounds[name]
                        if not (low <= angle <= high and entry['limits'][0] <= angle <= entry['limits'][1]):
                            raise ValueError(f'{name}: stop hold outside URDF limits')
                if invalid:
                    raise ValueError('Invalid raw Follower feedback at stop · ' + ', '.join(
                        describe_motor_margin(name, detail) for name, detail in invalid.items()))
                if any(mode.get(name) != 0 for name in goal):
                    raise ValueError('Invalid Follower position mode at stop')
                self.bus.sync_write('Goal_Position', goal, normalize=False, num_retry=0)
                readback = self.bus.sync_read('Goal_Position', normalize=False)
                if any(readback.get(n) != raw for n, raw in goal.items()):
                    raise ValueError('Stop hold Goal readback differs')
                held = list(goal)
            state = 'held' if held else 'unpowered'
        except Exception as error:
            errors.append(str(error))
            try:
                released = self._release_supervised_torque()
            except Exception as release_error:
                errors.append(str(release_error))
            state = 'released' if powered.issubset(released) else 'unknown'
        self.supervised_stop = {'state': state, 'held_joints': held,
                                'released_joints': released, 'errors': errors}
        if invalid:
            self.supervised_stop['invalid_feedback'] = invalid
        return self.supervised_stop

    def encode_goal(self, target):
        """From six physical radians to the exact named register packet and its pose."""
        try:
            self._check_identity()
            raw = self.precision_mapper.urdf_to_raw(target)
            actual = self.precision_mapper.raw_to_urdf(raw)
            for name in JOINTS:
                detail = motor_margin(self.bus.calibration[name], raw[name])
                if detail['margin_raw'] < 0:
                    raise ValueError(describe_motor_margin(name, detail))
            if self.precision_mapper.urdf_to_raw(actual) != raw:
                raise ValueError('Integer motor target failed RAW/radian roundtrip')
            return raw, actual
        except BaseException as exc:
            raise DeviceError('encode_goal',str(exc),effect='not_applied') from exc

    def send(self,target):
        if self.read_only:raise DeviceError('send','ARM_MOTION_NOT_APPROVED: full-axis hardware send is prohibited',effect='not_applied')
        if not self._connected or not self._sending: raise DeviceError('send','Not activated or stopped',effect='not_applied')
        try:
            self._check_identity()
            target = dict(target)
            if set(target) != set(JOINTS) or any(type(v) is not int for v in target.values()):
                raise ValueError('Expected six integer RAW goals')
            if self.precision_mapper.urdf_to_raw(self.precision_mapper.raw_to_urdf(target)) != target:
                raise ValueError('Invalid Follower goal')
        except BaseException as exc: raise DeviceError('send',str(exc),effect='not_applied') from exc
        try:
            start = stamp()
            self.bus.sync_write('Goal_Position', target, normalize=False, num_retry=0)
            end = stamp()
            self.metadata['command_timing']={'send_ms':(end['monotonic_ns']-start['monotonic_ns'])/1e6,
                'interval_ms':None if self._last_goal_ns is None else (end['monotonic_ns']-self._last_goal_ns)/1e6}
            self._last_goal_ns=end['monotonic_ns']
            return target,{'start':start,'end':end}
        except BaseException as exc:
            self.stop()  # No replay of a command whose physical effect is unknown.
            raise DeviceError('send',str(exc),effect='unknown') from exc

    def _unlock_port(self,errors):
        if not self._kernel_lock:
            return
        try:
            set_serial_exclusive(self.bus,False)
        except BaseException as error:
            errors.append(str(error))
        finally:
            self._kernel_lock=False

    def close(self):
        if self._closed: return self.cleanup
        errors=[]; self._sending=False; self._activated=False
        supervised = self._supervised_hold_pending or self.supervised_stop is not None
        legacy_release=self.role!='calibration' and not self.read_only and not supervised
        release = legacy_release or bool(self._torque_enabled_by_session)
        released = []
        try:
            stop = self.stop()
            if stop:
                released.extend(stop.get('released_joints', ()))
                if stop['state'] == 'unknown':
                    errors.extend(stop['errors'])
            if self.bus.is_connected:
                try:
                    released.extend(self._release_supervised_torque())
                except Exception as exc:
                    errors.append(str(exc))
                self._unlock_port(errors)
                self.bus.disconnect(disable_torque=legacy_release)
            elif self._torque_enabled_by_session and not errors:
                errors.append('Follower disconnected before session-owned torque release')
        except BaseException as exc: errors.append(str(exc))
        finally:
            # Official disconnect may fail before closePort after torque timeout.
            try:
                if self.bus.is_connected:
                    self._unlock_port(errors)
                    self.bus.port_handler.closePort()
            except BaseException as exc: errors.append(str(exc))
            self._closed=True; self._connected=False
            if self._port_lock is not None:self._port_lock.close();self._port_lock=None
        closed=not self.bus.is_connected
        torque_state = ('unknown' if errors or self._torque_enabled_by_session else
                        'released_owned' if released else 'unmeasured' if legacy_release else 'preserved')
        self.cleanup=CleanupResult(closed,release or bool(released),torque_state,tuple(errors))
        if errors or not closed: raise DeviceError('disconnect','; '.join(errors) or 'Port state unknown',cleanup=self.cleanup)
        return self.cleanup


class Leader(Follower):
    """Same concrete bus/read ownership, with torque-release-only activation."""
    role='leader'

    def activate(self):
        if not self._connected: raise DeviceError('activate','Not connected',effect='not_applied')
        if self.read_only:
            self._check_identity(hardware=True)
            return  # Preserve Leader torque; no automatic release.
        try:
            self._check_identity(hardware=True); self.bus.disable_torque(); self._activated=True
        except BaseException as exc:
            try: self.close()
            except DeviceError: pass
            raise DeviceError('activate',str(exc),cleanup=self.cleanup) from exc

    def send(self,target): raise DeviceError('send','Leader has no follower goal API',effect='not_applied')


class GripperPoseChanged(DeviceError):
    """Only a pre-write pose change can prompt a new one-shot proposal."""


def gripper_proposal(follower: Follower, requested_rad: float, *, model_bounds: dict, max_delta_raw: int) -> dict:
    """Calculate a single-motor command; explicit displacement budget has no default."""
    from .control import checked_target
    import numpy as np
    follower._gripper_proposal = None
    if any(c.__module__.startswith('lerobot.')for c in type(follower.bus).__mro__) and not getattr(follower,'_command_binding_verified',False):
        raise DeviceError('gripper_preflight','Explicit command Calibration binding required; observation mapping alone cannot authorize motion',effect='not_applied')
    if not follower.read_only or follower.role!='follower' or not follower._connected or getattr(follower,'_gripper_consumed',False):
        raise DeviceError('gripper_preflight','Connected observation-only Follower required; one shot per connection',effect='not_applied')
    if type(max_delta_raw)is not int or max_delta_raw<=0 or isinstance(requested_rad,bool) or not math.isfinite(requested_rad):
        raise DeviceError('gripper_preflight','Explicit finite target and positive integer displacement budget required',effect='not_applied')
    bus = follower.bus
    for attempt in range(2):
        follower._check_identity(hardware=True)
        measured, interval = follower.read()
        current = follower.last_raw['gripper']
        if bus.motors['gripper'].id!=6 or bus.read('Operating_Mode','gripper',normalize=False)!=0 or bus.read('Torque_Enable','gripper',normalize=False)!=1:
            raise DeviceError('gripper_preflight','Expected motor6 in existing position mode with torque already on; no automatic torque change',effect='not_applied')
        goal = bus.read('Goal_Position','gripper',normalize=False)
        start, end = interval['start']['monotonic_ns'], interval['end']['monotonic_ns']
        if not start <= end <= time.monotonic_ns() <= start + 200_000_000:
            raise DeviceError('gripper_preflight','Stale or slow feedback',effect='not_applied')
        if goal == current:
            break
        if attempt or abs(goal - current) != 1:
            raise DeviceError('gripper_preflight', f'Existing gripper goal differs from feedback; motion state unclear '
                              f'· 목표 RAW {goal}, 실측 RAW {current} · 정지 확인 후 다시 시도하세요.', effect='not_applied')
        time.sleep(.02)
    # Only the gripper inverse is needed: arm feedback is never an arm goal.
    mapper = follower.precision_mapper
    if 'gripper' not in mapper.profile['joints']:
        raise DeviceError('gripper_preflight','Approved gripper Precision mapping missing',effect='not_applied')
    bounds = mapper.command_limits(model_bounds)
    low, high = bounds['gripper']
    margin = motor_margin(bus.calibration['gripper'], current)
    if margin['margin_raw'] < 0 or not low <= measured['gripper'] <= high:
        raise DeviceError('gripper_preflight', describe_motor_margin('gripper', margin) +
                          f" · {measured['gripper']} rad outside [{low}, {high}]", effect='not_applied')
    request = np.array([measured[n] for n in JOINTS])
    request[-1] = requested_rad
    diagnostic = {}
    target = checked_target(request, limits=[bounds[n] for n in JOINTS], applied_dtype=np.float64,
                            diagnostics=diagnostic)
    raw = mapper.joint_goal_raw('gripper', target[-1])
    actual = joint_angle(mapper.profile['joints']['gripper'], raw)
    delta = raw-current
    if not low<=requested_rad<=high or not low<=actual<=high or not 0<abs(delta)<=max_delta_raw:
        raise DeviceError('gripper_preflight','Target exceeds the explicitly approved single-step displacement or has no displacement',effect='not_applied')
    proposal=dict(identity=copy.deepcopy(follower.identity),mapping_sha256=follower._mapping_hash,motor_id=6,joint='gripper',
        current_raw=current,target_raw=raw,raw_delta=delta,max_delta_raw=max_delta_raw,requested_model_rad=requested_rad,
        applied_model_rad=actual,saturation=diagnostic,created_ns=time.monotonic_ns(),command_sent=False,
        hold_goal_raw=goal, feedback_reads=attempt+1)
    follower._gripper_proposal=fingerprint(proposal)
    return proposal


def send_gripper_once(follower: Follower, proposal: dict, *, approved: bool=False, guard=None) -> dict:
    """One explicit Goal_Position write to motor6; no arm/torque/configuration writes.

    Approval must be supplied by a supervised user after reviewing this proposal.
    A timeout/unknown send consumes the authorization; it is never retried.
    """
    if approved is not True or not follower.read_only or not follower._connected or getattr(follower,'_gripper_consumed',False):
        raise DeviceError('gripper_send','Explicit one-shot approval and unchanged connection required',effect='not_applied')
    if fingerprint(proposal)!=getattr(follower,'_gripper_proposal',None) or proposal['identity']!=follower.identity or proposal['mapping_sha256']!=follower._mapping_hash or proposal['motor_id']!=6 or proposal['joint']!='gripper':
        raise DeviceError('gripper_send','Proposal/Device identity changed',effect='not_applied')
    if not 0<=time.monotonic_ns()-proposal['created_ns']<=30_000_000_000:
        raise DeviceError('gripper_send','Proposal expired; new read and approval required',effect='not_applied')
    follower._gripper_consumed=True
    check_start=time.monotonic_ns();follower._check_identity(hardware=True);bus=follower.bus
    present = bus.read('Present_Position','gripper',normalize=False)
    goal = bus.read('Goal_Position','gripper',normalize=False)
    if bus.read('Torque_Enable','gripper',normalize=False)!=1 or bus.read('Operating_Mode','gripper',normalize=False)!=0:
        raise DeviceError('gripper_send','Feedback/torque/mode changed; authorization invalid',effect='not_applied')
    if guard:
        guard()
    if time.monotonic_ns()-check_start>200_000_000:raise DeviceError('gripper_send','Pre-send reads exceeded 200ms; authorization consumed without sending',effect='not_applied')
    if fingerprint(proposal)!=getattr(follower,'_gripper_proposal',None):raise DeviceError('gripper_send','Stop invalidated authorization during pre-send reads',effect='not_applied')
    if present != proposal['current_raw'] or goal != present:
        follower._gripper_proposal = None
        follower._gripper_consumed = False  # no write attempted, old proposal invalidated
        raise GripperPoseChanged('gripper_send', f"승인 당시 RAW {proposal['current_raw']} → 실측 RAW {present}, "
                                 f"목표 RAW {goal} · 기존 승인 폐기", effect='not_applied')
    try:
        start=stamp();bus.write('Goal_Position','gripper',proposal['target_raw'],normalize=False,num_retry=0);end=stamp()
        feedback=bus.read('Present_Position','gripper',normalize=False)
        return dict(sent_joint='gripper',motor_id=6,command_count=1,start=start,end=end,feedback_raw=feedback,
                    target_raw=proposal['target_raw'],reached=feedback==proposal['target_raw'],arm_commands=0,torque_commands=0)
    except BaseException as error:raise DeviceError('gripper_send',str(error),effect='unknown')from error


def wait_for_cameras(cameras, *, cancelled, progress, timeout_s=6.):
    """Wait only for the first valid images. Active control owns its own freshness deadlines."""
    started = time.monotonic()
    deadline = started + max(6., timeout_s)
    previous = None
    while True:
        missing = []
        for name, camera in cameras.items():
            try:
                if camera.nearest() is None:
                    missing.append(name)
            except DeviceError as error:
                raise DeviceError('camera_read', f'{name}: {error} · 카메라를 확인하고 다시 연결하세요.',
                                  effect='not_applied') from error
        if not missing:
            return True
        if cancelled():
            return False
        names = ', '.join(missing)
        if time.monotonic() >= deadline:
            raise DeviceError('camera_read', f'{names} 첫 영상 대기 시간 초과 · 연결을 확인하고 재시도하세요.',
                              effect='not_applied')
        if missing != previous and time.monotonic() - started >= .15:
            progress(f'{names} 카메라 준비 중 · 첫 영상 대기 · 종료로 취소 가능')
            previous = missing
        time.sleep(.02)


class CameraReader:
    """Official camera.read in an owned thread; frames have host receipt times."""
    def __init__(self,camera,*,device,resolution=(640,480)):
        self.camera=camera;self.resolution=tuple(resolution)
        self.frames=deque(maxlen=90);self.lock=Lock();self.stop=Event()
        self.thread=None;self.error=None;self._closed=False;self._close_error=None
        self.metadata={'device':str(device),'requested_size':list(resolution),'color':'RGB',
            'timestamp_kind':'host_read_interval','hardware_exposure_timestamp_available':False}

    @classmethod
    def from_config(cls,config):
        from lerobot.cameras.opencv.camera_opencv import OpenCVCamera
        from lerobot.cameras.opencv.configuration_opencv import ColorMode,Cv2Rotation
        if config.color_mode!=ColorMode.RGB or config.rotation!=Cv2Rotation.NO_ROTATION:raise ValueError('Original unrotated RGB camera required')
        return cls(OpenCVCamera(config),device=config.index_or_path,resolution=(config.width,config.height))

    def start(self):
        if self.thread is not None or self._closed:raise DeviceError('camera_start','Already started or closed',effect='not_applied')
        try:
            self.camera.connect()
            cap=getattr(self.camera,'videocapture',None)
            if cap is not None:
                import cv2
                self.metadata['buffer_size_request_accepted']=bool(cap.set(cv2.CAP_PROP_BUFFERSIZE,1))
                self.metadata['reported']={name:float(cap.get(key)) for name,key in (
                    ('width',cv2.CAP_PROP_FRAME_WIDTH),('height',cv2.CAP_PROP_FRAME_HEIGHT),('fps',cv2.CAP_PROP_FPS),
                    ('exposure',cv2.CAP_PROP_EXPOSURE),('auto_exposure',cv2.CAP_PROP_AUTO_EXPOSURE))}
                self.metadata['reported']={k:v if math.isfinite(v) else None for k,v in self.metadata['reported'].items()}
            self.thread=Thread(target=self._run,daemon=True,name='capture-camera-'+self.metadata['device'])
            self.thread.start()
        except BaseException as exc:
            try:self.close()
            except DeviceError:pass
            raise DeviceError('camera_start',str(exc),effect='unknown') from exc

    def _run(self):
        import numpy as np
        seq=0
        try:
            while not self.stop.is_set():
                begin=stamp()
                try:
                    rgb=self.camera.read()
                except TimeoutError:
                    if seq:
                        raise
                    self.stop.wait(.02)
                    continue
                end=stamp()
                if not isinstance(rgb,np.ndarray) or rgb.dtype!=np.uint8 or rgb.shape!=(self.resolution[1],self.resolution[0],3):
                    raise ValueError('Original RGB uint8 camera resolution mismatch')
                owned = np.frombuffer(rgb.tobytes(), dtype=np.uint8).reshape(rgb.shape)
                seq+=1;packet={'rgb':owned,'sequence':seq,'read_start':begin,'read_end':end}
                with self.lock:self.frames.append(packet)
        except BaseException as exc:
            if not self.stop.is_set():self.error=repr(exc)
        finally:
            self._disconnect_camera()

    def _disconnect_camera(self):
        try:
            if self.camera.is_connected:
                self.camera.disconnect()
        except BaseException as error:
            self._close_error = DeviceError('camera_close', str(error), effect='unknown')

    def statistics(self):
        with self.lock:
            times=[f['read_end']['monotonic_ns']for f in self.frames]
        return {'received_frames':len(times),'received_fps':(len(times)-1)*1e9/(times[-1]-times[0])if len(times)>1 else None}

    def nearest(self,target_ns=None,*,not_after=False,copy_rgb=True):
        if self.error:raise DeviceError('camera_read',self.error,effect='not_applied')
        with self.lock:
            frames=[f for f in self.frames if not not_after or target_ns is None or f['read_end']['monotonic_ns']<=target_ns]
            if not frames:return None
            frame=frames[-1] if target_ns is None else min(frames,key=lambda f:abs(f['read_end']['monotonic_ns']-target_ns))
        rgb = frame['rgb']
        return {**copy.deepcopy({k:v for k,v in frame.items() if k!='rgb'}), 'rgb':rgb.copy() if copy_rgb else rgb}

    def close(self):
        self.stop.set()
        first_close = not self._closed
        self._closed = True
        if self.thread is not None and self.thread.ident is not None:
            self.thread.join(timeout=1.5)
            if self.thread.is_alive():
                raise DeviceError('camera_close', 'Camera thread is still alive; release deferred until read returns', effect='unknown')
        elif first_close:
            # A thread that never started cannot own the connected camera.
            self._disconnect_camera()
        if self._close_error:
            raise self._close_error
