"""Device lifecycle contracts and regressions."""

import copy
import hashlib
import math
import pytest
import time
import yaml

from dataclasses import dataclass
from pathlib import Path
from robot_learning_workbench.robot import devices as d, registration
from robot_learning_workbench.robot.calibration import (
    JOINTS,
)
from robot_learning_workbench.robot.devices import DeviceError
from test_calibration_contract import bound
from types import SimpleNamespace, SimpleNamespace as NS


# Control identity latency

def metadata_reader(monkeypatch,follower):
    from serial.tools import list_ports_linux
    follower.usb_identity={'serial':'memory-serial','vid':0x1234,'pid':0x5678}
    actual=SimpleNamespace(device=follower.bus.port,serial_number='memory-serial',vid=0x1234,pid=0x5678)
    calls=[]
    def selected(port):
        calls.append(str(port))
        return actual
    def inventory():
        pytest.fail('A control-cycle identity check enumerated unrelated serial devices and cameras')
    monkeypatch.setattr(list_ports_linux,'SysFS',selected)
    monkeypatch.setattr(registration,'discover',inventory)
    return actual,calls

def test_control_identity_reads_only_the_selected_port_without_connecting(tmp_path,monkeypatch):
    follower,_,trace=make(tmp_path)
    _,calls=metadata_reader(monkeypatch,follower)
    follower._check_identity()
    assert calls==[str(Path(follower.bus.port).resolve())]
    assert not trace and not follower.bus.is_connected

@pytest.mark.parametrize('field,replacement',[
    ('serial_number','changed-device'),('vid',0x9999),('pid',0x9999),('serial_number',None),
])
def test_selected_port_identity_is_fresh_and_fail_closed(tmp_path,monkeypatch,field,replacement):
    follower,_,trace=make(tmp_path)
    actual,calls=metadata_reader(monkeypatch,follower)
    follower._check_identity()
    setattr(actual,field,replacement)
    with pytest.raises(ValueError,match='USB identity'):
        follower._check_identity()
    assert len(calls)==2, 'Identity changes must not be hidden by a time-based cache'
    assert not trace and not follower.bus.is_connected

def test_selection_still_rejects_ambiguous_usb_identity():
    identity={'serial':'same','vid':1,'pid':2}
    rows=[dict(path=port,**identity)for port in('/memory/a','/memory/b')]
    with pytest.raises(ValueError,match='not unique'):
        registration.resolve_serial(identity,inventory=rows)

def test_unrelated_device_inventory_latency_cannot_stall_an_active_control_cycle(tmp_path,monkeypatch):
    """Replay a 220ms inventory stall with a deterministic clock, never sleeping.

    The currently connected ports stay unchanged. A fresh selected-port check
    still works while unrelated global device discovery is expensive.
    """
    import time
    from serial.tools import list_ports_linux
    from test_supervised_teleop import supervised_session_controller as controller
    control,leader,follower,_,_,_=controller(tmp_path)
    try:
        control.start(command_id='explicit_start')
        clock=[time.monotonic_ns()];inventories=[];ports={}
        for number,device in enumerate((leader,follower)):
            device.usb_identity={'serial':'memory-'+str(number),'vid':1,'pid':2}
            ports[str(Path(device.bus.port).resolve())]=SimpleNamespace(
                device=device.bus.port,serial_number=device.usb_identity['serial'],vid=1,pid=2)
        def expensive_inventory():
            if not inventories:clock[0]+=220_000_000
            inventories.append(True)
            return {'serial':[dict(path=p.device,serial=p.serial_number,vid=p.vid,pid=p.pid)for p in ports.values()],
                    'cameras':[]}
        monkeypatch.setattr(registration,'discover',expensive_inventory)
        monkeypatch.setattr(list_ports_linux,'SysFS',lambda port:ports[str(port)])
        monkeypatch.setattr(time,'monotonic_ns',lambda:clock[0])
        row=control.tick()
        assert row['sequence']==1 and control.active
        assert not inventories,'An already-selected device must not enumerate unrelated hardware during control'
    finally:
        control.stop();leader.close();follower.close()


# Device registration

def test_direct_sight_first_save_and_resave_require_calibration_before_use(tmp_path):
    from real2sim_builder.files import read
    from robot_learning_workbench.ui.session_operations import execute

    choices = dict(robot='so101', direct_sight=True,
                   leader=dict(serial='l', path='/memory/leader'), follower=dict(serial='f', path='/memory/follower'))
    arguments = dict(workspace=str(tmp_path), name='direct', choices=choices)
    path = Path(execute('session_device_configure', arguments)['path'])
    data = read(path)
    assert data['stage'] == 'capture_session'
    assert data['execution'] == dict(device_source='hardware', purpose='manual', direct_sight=True, record_control=False)
    assert set(data['inputs']) == {'device_profile', 'leader_device_profile'}
    assert not (path.parent/'cameras.json').exists()
    for spec in data['inputs'].values():
        assert not Path(read(spec)['calibration_path']).exists()
    before = path.read_bytes()
    assert execute('session_device_configure', dict(arguments, existing=str(path)))['path'] == str(path)
    assert path.read_bytes() == before
    with pytest.raises(ValueError, match='calibration_profile.*leader_calibration_profile.*robot_model'):
        registration.activate_device_configuration(tmp_path, path)
    with pytest.raises(ValueError, match='Leader'):
        registration.configure_selected(tmp_path, 'invalid', dict(choices, robot='cameras'))
    for pair in [(None, None), ('side', None), ('same', 'same')]:
        with pytest.raises(ValueError, match='Side/Wrist'):
            registration.configure_selected(tmp_path, 'invalid', dict(choices, direct_sight=False,
                                                                        side=pair[0], wrist=pair[1]))
    assert not (tmp_path/'devices/invalid').exists()


def test_direct_sight_switch_restores_camera_inputs_without_replacing_robot_files(tmp_path):
    from real2sim_builder.files import read, write
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from test_calibration_contract import OLD
    from test_runner_protocol import session_recipe

    _, _, data = session_recipe(tmp_path)
    inputs = data['inputs']
    inputs.pop('project')
    inputs.pop('camera_config')
    inputs['source_robot_model'] = str(OLD)
    data['execution'].update(purpose='manual', direct_sight=True, record_control=False)
    choices = dict(robot='so101', side='/memory/side', wrist='/memory/wrist')
    for role, key in [('leader', 'leader_device_profile'), ('follower', 'device_profile')]:
        spec = read(inputs[key])
        spec['usb_identity'] = {'serial': role}
        write(inputs[key], spec)
        choices[role] = dict(serial=role, path=spec['sdk']['port'])
    saved = registration.save_configuration(tmp_path, 'direct', data)
    assert registration.activate_device_configuration(tmp_path, saved) == saved
    assert 'camera_config' not in prepare_recipe(read_recipe(saved)).resolved_inputs
    protected = {Path(path): Path(path).read_bytes() for path in inputs.values()}
    camera = registration.configure_selected(tmp_path, saved.parent.name, choices, existing=saved)
    assert camera == saved
    assert registration.validate_device_configuration(tmp_path, camera) == saved
    config = read(camera)
    assert not config['execution'].get('direct_sight')
    camera_path = Path(config['inputs'].pop('camera_config'))
    assert config['inputs'] == inputs
    assert read(camera_path)['cameras']['side']['index_or_path'] == choices['side']
    original = camera_path.read_bytes()
    direct = dict(choices, direct_sight=True, side=None, wrist=None)
    clone = registration.configure_selected(tmp_path, 'without-cameras', direct, existing=camera)
    assert read(clone)['inputs'] == inputs and not (clone.parent/'cameras.json').exists()
    assert registration.validate_device_configuration(tmp_path, clone) == clone
    registration.configure_selected(tmp_path, saved.parent.name, direct, existing=camera)
    assert read(saved)['inputs'] == inputs and read(saved)['execution'] == data['execution']
    assert camera_path.read_bytes() == original
    assert all(path.read_bytes() == raw for path, raw in protected.items())


def test_usb_resolution_requires_unique_serial_identity_not_tty_number(tmp_path):
    from robot_learning_workbench.robot.registration import resolve_serial
    inventory=[{'path':'/dev/ttyACM7','serial':'leader123','vid':6790,'pid':21972},{'path':'/dev/ttyACM3','serial':'follower456','vid':6790,'pid':21972}]
    assert resolve_serial({'serial':'leader123','vid':6790,'pid':21972},inventory)=='/dev/ttyACM7'
    with pytest.raises(ValueError,match='identity|Identity'):resolve_serial({'serial':'missing'},inventory)
    with pytest.raises(ValueError,match='ambiguous|unique'):resolve_serial({'serial':'leader123'},inventory+[inventory[0]])


# Hardware read only

@pytest.mark.parametrize('role',['leader','follower'])
def test_read_only_device_connect_feedback_cancel_close_never_writes(tmp_path,role):
    device,sdk,trace=make(tmp_path,role);device.read_only=True
    device.connect();device.read();device.stop()
    if role=='leader':device.activate()  # Source's existing activation must remain passive.
    else:
        with pytest.raises(DeviceError,match='ARM_MOTION_NOT_APPROVED'):device.activate()
    with pytest.raises(DeviceError):device.send(dict.fromkeys(sdk.bus.motors,0.))
    device.close()
    assert not any(t in ('disable','configure','enable','send','write_Goal_Position')for t in trace)
    assert ('disconnect',False) in trace and sdk.bus.torque==1

def test_read_only_connect_failure_preserves_torque(tmp_path):
    device,sdk,trace=make(tmp_path);device.read_only=True;sdk.bus.is_calibrated=False
    with pytest.raises(DeviceError):device.connect()
    assert ('disconnect',False) in trace and 'disable' not in trace

def test_observer_factory_checks_calibration_before_sdk_construction(tmp_path,monkeypatch):
    from robot_learning_workbench.robot.configuration import create_observer
    from test_calibration_contract import bound
    saved,_=bound('follower');p=tmp_path/'wrong.json';p.write_text('{}')
    with pytest.raises(ValueError,match='calibration'):
        create_observer({'role':'follower','calibration_path':str(p),'sdk':{'port':saved['identity']['port'],'id':saved['identity']['id'],'use_degrees':True}},saved)

def test_direct_official_device_cannot_enable_full_arm_motion(tmp_path):
    device,sdk,_=make(tmp_path)
    class OfficialBus(type(sdk.bus)):
        __module__='lerobot.motors.feetech.feetech'
    sdk.bus.__class__=OfficialBus
    from robot_learning_workbench.robot.devices import Follower
    same=Follower(sdk,profile=device.profile,calibration_path=device.calibration_path,identity=device.identity,model_hash=device.profile['urdf_sha256'])
    assert same.read_only is True
    with pytest.raises(DeviceError,match='ARM_MOTION_NOT_APPROVED'):same.activate()

def test_calibration_observation_rejects_powered_motor_without_releasing_it(tmp_path):
    from robot_learning_workbench.robot.sdk_calibration import _check_idle
    trace = []
    def read(register, normalize):
        trace.append(register)
        return dict.fromkeys(JOINTS, int(register == 'Torque_Enable'))
    with pytest.raises(ValueError, match='Torque_Enable'):
        _check_idle(NS(sync_read=read))
    assert trace == ['Torque_Enable']
    assert not hasattr(d, 'CalibrationDevice')


def test_second_observer_cannot_share_an_active_serial_identity(tmp_path):
    port=tmp_path/'shared-memory-follower';one,_,_=make(tmp_path,port=port)
    # Separate file/profile fixture, same canonical serial identity.
    other_dir=tmp_path/'other';other_dir.mkdir();two,_,_=make(other_dir,port=port)
    one.read_only=two.read_only=True
    one.connect()
    try:
        with pytest.raises(DeviceError):two.connect()
    finally:one.close();two.close()

def test_sdk_follower_holds_kernel_exclusivity_on_a_pseudoterminal(tmp_path):
    import errno
    import os
    import pty
    from types import SimpleNamespace
    from robot_learning_workbench.robot.devices import Follower

    master,slave=pty.openpty()
    port=os.ttyname(slave)
    os.close(slave)
    observer=None
    try:
        device,sdk,trace=make(tmp_path,port=port)

        class SerialBus(type(sdk.bus)):
            __module__='lerobot.motors.feetech.fixture'

            def connect(self):
                self.fd=os.open(self.port,os.O_RDWR|os.O_NOCTTY)
                self.is_connected=True

            def close_port(self):
                os.close(self.fd)
                super().close_port()

        sdk.bus.__class__=SerialBus
        sdk.bus.port_handler=SimpleNamespace(ser=SimpleNamespace(fileno=lambda:sdk.bus.fd),
                                              closePort=sdk.bus.close_port)
        observer=Follower(sdk,profile=device.profile,calibration_path=device.calibration_path,
                          identity=device.identity,model_hash=device.profile['urdf_sha256'])
        observer.connect()
        with pytest.raises(OSError) as error:
            peer=os.open(port,os.O_RDWR|os.O_NOCTTY)
            os.close(peer)
        assert error.value.errno==errno.EBUSY
        observer.close()
        os.close(os.open(port,os.O_RDWR|os.O_NOCTTY))
        assert ('disconnect',False) in trace and 'disable' not in trace
    finally:
        if observer is not None:observer.close()
        os.close(master)


# Calibration entry points

def test_retired_reference_editor_has_no_runner_or_profile_writer(tmp_path):
    from importlib.util import find_spec
    from robot_learning_workbench import recipe
    from robot_learning_workbench.ui import operations
    path = tmp_path / 'old.yaml'
    path.write_text(yaml.safe_dump(dict(schema_version=1, stage='precision_session',
        inputs=dict(configuration='capture.yaml', device_profile='device.json', robot_model='rig.urdf'),
        execution=dict(device_source='memory', role='follower'), output=dict(directory='calibration/old'))))
    with pytest.raises(recipe.RecipeError, match='unknown stage'):
        recipe.read_recipe(path)
    assert not operations.stage_support('precision_session')['runnable']
    with pytest.raises(ValueError, match='지원하지 않는'):
        operations.execute(dict(operation='precision_revision', arguments={}))
    for name in ('precision', 'precision_storage'):
        assert find_spec('robot_learning_workbench.robot.' + name) is None
    assert not (tmp_path / 'calibration').exists()
    assert operations.stage_support('precision_calibration')['runnable']


@pytest.mark.parametrize('kind,payload', [
    ('precision_select', {'joint': 'shoulder_pan'}),
    ('precision_record', {'joint': 'shoulder_pan', 'angle_rad': 0.}),
    ('precision_save', {'path': 'profile.json', 'overwrite': True}),
    ('precision_remove', {'reference_id': 'old'}),
])
def test_retired_editor_commands_cannot_reach_worker(kind, payload):
    from robot_learning_workbench.ipc import _command, RunError
    with pytest.raises(RunError, match='unsupported kind'):
        _command(dict(kind=kind, command_id='old', payload=payload))


def test_calibration_sessions_reserve_distinct_execution_paths(tmp_path):
    from robot_learning_workbench.ui.paths import save_session_recipe

    recipe = {'stage': 'sdk_calibration'}
    first = save_session_recipe(tmp_path, 'fresh', recipe)
    output = Path(yaml.safe_load(first.read_text())['output']['directory'])
    assert output == first.with_suffix('')
    assert not output.exists()
    second = save_session_recipe(tmp_path, 'fresh', recipe)
    assert second != first and Path(yaml.safe_load(second.read_text())['output']['directory']) != output
    capture = save_session_recipe(tmp_path, 'session', {'stage': 'capture_session'})
    assert Path(yaml.safe_load(capture.read_text())['output']['directory']) == capture.with_suffix('')


# Robot lifecycle

@dataclass
class Cal:
    id:int
    drive_mode:int
    homing_offset:int
    range_min:int
    range_max:int

class Bus:
    def __init__(self,profile,trace):
        self.trace=trace;self.port=profile['identity']['port'];self.is_connected=False;self.is_calibrated=True;self.apply_drive_mode=True
        self.motors={n:NS(id=e['motor']['calibration']['id'],model='sts3215',norm_mode=NS(name=e['motor']['mode'])) for n,e in profile['joints'].items()}
        self.calibration={n:Cal(**e['motor']['calibration']) for n,e in profile['joints'].items()}
        self.specs={n:e['motor'] for n,e in profile['joints'].items()};self.model_resolution_table={'sts3215':4096}
        self.present={n:round(e['anchor_raw']) for n,e in profile['joints'].items()};self.goal=dict(self.present)
        self.port_handler=NS(closePort=self.close_port);self.torque=1;self.fault=None
    def close_port(self):self.trace.append('port_close');self.is_connected=False
    def connect(self):self.trace.append('connect');self.is_connected=True
    def disconnect(self,disable_torque=True):
        self.trace.append(('disconnect',disable_torque))
        if disable_torque:self.disable_torque()
        self.close_port()
    def disable_torque(self,*args):
        self.trace.append('disable')
        if self.fault=='disable':raise TimeoutError('torque response lost')
        self.torque=0
    def sync_read(self,name,**kw):
        self.trace.append('read_'+name)
        if name=='Present_Position':return dict(self.present)
        if name=='Goal_Position':return dict(self.goal) if self.fault!='readback' else dict.fromkeys(JOINTS,-1)
        return dict.fromkeys(JOINTS,0)
    def sync_write(self,name,packet,**kw):
        self.trace.append('write_'+name)
        assert kw.get('normalize') is False and kw.get('num_retry', 0) == 0
        assert all(type(value) is int for value in packet.values())
        if self.fault == 'send' and name == 'Goal_Position':
            self.fault = None
            raise TimeoutError('sent but response lost')
        self.goal=dict(packet)
    def _normalize(self,raw):pytest.fail('SDK normalization reached during RAW observation')
    def _unnormalize(self,native):pytest.fail('SDK normalization reached during RAW goal encoding')

class SDK:
    def __init__(self,profile,trace):
        self.id=profile['identity']['id'];self.bus=Bus(profile,trace);self.trace=trace;self.action_features={n+'.pos':float for n in JOINTS}
    @property
    def is_calibrated(self):return self.bus.is_calibrated
    def configure(self):
        self.trace.append('configure');self.bus.disable_torque()
        try:
            if self.bus.fault=='configure':raise OSError('configure failed after register writes')
        finally:self.bus.torque=1;self.trace.append('enable')
    def send_action(self,packet):
        pytest.fail('SDK send_action would renormalize the verified integer packet')

def robot_lifecycle_make(tmp_path,role='follower',*,port=None,profile=None):
    saved = profile if profile is not None else bound(role)[1].profile
    trace = []
    path=tmp_path/(saved['identity']['id'] if role=='leader' else role+'.json');path.write_text('{}')
    # Distinct, controlled file identity; profile fit evidence remains untouched.
    profile=copy.deepcopy(saved);identity=copy.deepcopy(profile['identity']);identity['calibration_sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
    identity['port']=str(port or tmp_path/('memory-'+role));profile['identity']=identity
    for e in profile['joints'].values():
        e['motor']['calibration_hash']=identity['calibration_sha256']
        for ref in e['references']:ref['calibration_hash']=identity['calibration_sha256']
    sdk=SDK(profile,trace)
    cls=d.Follower if role=='follower' else d.Leader
    obj=cls(sdk,profile=profile,calibration_path=path,identity=identity,model_hash=profile['urdf_sha256'])
    return obj,sdk,trace

def test_connect_read_activate_hold_stop_and_duplicate_close(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect()
    assert 'configure' not in t and 'send' not in t
    q,interval=f.read();assert list(q)==list(JOINTS) and interval['start']['monotonic_ns']<=interval['end']['monotonic_ns']
    raw, restored = f.encode_goal(q)
    assert raw == f.last_raw and restored == q
    start=len(t);f.activate()
    assert t[start:start+5]==['disable','read_Present_Position','write_Goal_Position','read_Goal_Position','configure']
    assert sdk.bus.torque==1
    before=list(t);f.stop();assert t==before
    with pytest.raises(d.DeviceError) as e:f.send(raw)
    assert e.value.effect=='not_applied'
    f.activate();f.send(raw)
    f.close();after=list(t);f.close();assert t==after and not sdk.bus.is_connected

@pytest.mark.parametrize('role',['follower','leader'])
def test_connect_identity_mismatch_cleans_partial_port(tmp_path,role):
    f,sdk,t=robot_lifecycle_make(tmp_path,role);sdk.bus.is_calibrated=False
    with pytest.raises(d.DeviceError):f.connect()
    assert not sdk.bus.is_connected and 'configure' not in t

def test_configure_failure_can_enable_torque_then_cleanup_requests_release(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect();sdk.bus.fault='configure'
    with pytest.raises(d.DeviceError) as e:f.activate()
    assert e.value.effect=='unknown' and 'enable' in t
    assert t.index('enable')<t.index(('disconnect',True)) and not sdk.bus.is_connected
    assert sdk.bus.torque==0

def test_disconnect_torque_failure_still_closes_port_and_reports_unknown(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect();sdk.bus.fault='disable'
    with pytest.raises(d.DeviceError) as e:f.close()
    assert e.value.effect=='unknown' and not sdk.bus.is_connected
    assert e.value.cleanup.port_closed and e.value.cleanup.torque_state=='unknown'
    before=list(t);f.close();assert before==t

def test_all_owned_devices_are_attempted_even_when_first_close_raises():
    trace=[]
    def bad():trace.append('precision');raise OSError('close failed')
    with pytest.raises(d.DeviceError) as e:d.close_devices({'precision':NS(close=bad),'leader':NS(close=lambda:trace.append('leader')),'camera':NS(close=lambda:trace.append('camera'))})
    assert trace==['precision','leader','camera'] and 'precision' in str(e.value)

def test_send_timeout_effect_unknown_is_not_replayed(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect();q,_=f.read();raw,_=f.encode_goal(q);f.activate();sdk.bus.fault='send'
    with pytest.raises(d.DeviceError) as e:f.send(raw)
    assert e.value.effect=='unknown' and t.count('write_Goal_Position')==2
    with pytest.raises(d.DeviceError) as again:f.send(raw)
    assert again.value.effect=='not_applied' and t.count('write_Goal_Position')==2

@pytest.mark.parametrize('fault',['readback','disable'])
def test_failed_hold_never_calls_configure_and_cleanup_is_explicit(tmp_path,fault):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect();sdk.bus.fault=fault
    with pytest.raises(d.DeviceError) as e:f.activate()
    assert e.value.effect=='unknown' and 'configure' not in t and not sdk.bus.is_connected

@pytest.mark.parametrize('fault',['file','mapping','register','motor','nonfinite','bounds'])
def test_pre_send_changes_are_rejected_before_goal(tmp_path,fault):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect();q,_=f.read();raw,_=f.encode_goal(q);f.activate()
    if fault=='file':f.calibration_path.write_text('changed')
    elif fault=='mapping':f.precision_mapper.profile['role']='wrong'
    elif fault=='register':sdk.bus.calibration['gripper'].homing_offset+=1
    elif fault=='motor':sdk.bus.motors['gripper'].id=999
    elif fault=='nonfinite':raw['gripper']=math.nan
    else:raw['gripper']=10**9
    with pytest.raises(d.DeviceError) as e:f.send(raw)
    assert e.value.effect=='not_applied' and t.count('write_Goal_Position')==1

def test_sdk_integer_encoding_and_teleop_model_quantization(tmp_path):
    from robot_learning_workbench.robot.control import command_target
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect();_,leader=bound('leader')
    limits={n:e['limits'] for n,e in f.profile['joints'].items()}
    leader_q=leader.raw_to_observation(leader.urdf_to_raw({n:sum(pair)/2 for n,pair in leader.command_limits(limits).items()}))
    q,command,diagnostics=command_target(leader_q,leader_mapper=leader,follower=f,model_bounds=limits)
    assert q.dtype.name=='float64' and q.shape==(6,) and 'send' not in t
    assert all(type(v) is int for v in command.values())
    measured=f.precision_mapper.raw_to_urdf(command)
    assert not any(name.startswith('write_') for name in t)
    assert q.tolist()==[measured[n] for n in JOINTS]
    assert diagnostics['hardware_measured'] is False
    with pytest.raises(ValueError):command_target(leader_q,leader_mapper=leader,follower=f,model_bounds=limits,engine_bounds=[[10,11]]*6)

def test_leader_activation_only_releases_torque_and_has_no_send(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path,'leader');f.connect();start=len(t);f.activate()
    assert t[start:]==['disable'] and 'configure' not in t
    with pytest.raises(d.DeviceError):f.send(dict.fromkeys(JOINTS,0))

def test_readonly_calibration_exclusive_lease_and_close_preserve_torque(tmp_path,monkeypatch):
    import fcntl
    f,sdk,t=robot_lifecycle_make(tmp_path);sdk.bus.port_handler.ser=NS(fileno=lambda:999999)
    locks=[];monkeypatch.setattr(fcntl,'ioctl',lambda fd,op:locks.append(op))
    f._sdk_bus = f.read_only = True
    f.connect()
    f.read()
    assert set(f.last_raw) == set(JOINTS)
    with pytest.raises(d.DeviceError, match='ARM_MOTION_NOT_APPROVED'):
        f.activate()
    f.close()
    assert ('disconnect',False) in t and len(locks)==2
    assert not any(x in t for x in ('enable', 'disable', 'configure', 'send', 'write_Goal_Position'))
    assert sdk.bus.torque==1 and f.cleanup.torque_state=='preserved'


def test_calibration_unlock_failure_still_closes_port_without_torque_write(tmp_path,monkeypatch):
    import fcntl
    f,sdk,t=robot_lifecycle_make(tmp_path);sdk.bus.port_handler.ser=NS(fileno=lambda:999999)
    def ioctl(fd,op):
        if op==__import__('termios').TIOCNXCL:raise OSError('unlock failed')
    monkeypatch.setattr(fcntl,'ioctl',ioctl)
    f._sdk_bus = f.read_only = True
    f.connect()
    with pytest.raises(d.DeviceError, match='unlock failed') as e:f.close()
    assert ('disconnect',False) in t and not sdk.bus.is_connected and 'disable' not in t
    assert e.value.effect=='unknown'

@pytest.mark.parametrize('change',['port','id'])
def test_actual_sdk_endpoint_cannot_be_relabelled_by_profile(tmp_path,change):
    f,sdk,t=robot_lifecycle_make(tmp_path)
    if change=='port':sdk.bus.port='other-port'
    else:sdk.id='other-id'
    with pytest.raises(d.DeviceError):f.connect()
    assert 'configure' not in t and not sdk.bus.is_connected

def test_leader_identity_uses_selected_calibration_filename_like_b03(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path,'leader');sdk.id='official_identifier_without_json_extension'
    f.connect();assert f._connected

def official_functions(file,class_name,names):
    import ast,logging
    from enum import Enum
    from pathlib import Path
    root=Path('/home/hyeonhee/miniconda3/envs/lerobot-arena/lib/python3.11/site-packages/lerobot')
    source=(root/file).read_text();tree=ast.parse(source)
    enum=Enum('MotorNormMode',{n:n for n in ('DEGREES','RANGE_0_100','RANGE_M100_100')},type=str)
    ns={'contextmanager':__import__('contextlib').contextmanager,'MotorNormMode':enum,'logger':logging.getLogger('sdk_fixture')}
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==class_name)
    nodes=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in names]
    exec(compile('from __future__ import annotations\n'+ '\n'.join(ast.unparse(n) for n in nodes),str(root/file),'exec'),ns)
    return ns

def test_actual_official_configure_finally_and_disconnect_failure_cleanup(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect()
    motors=official_functions('motors/motors_bus.py','MotorsBus',{'torque_disabled','disconnect'})
    follower=official_functions('robots/so101_follower/so101_follower.py','SO101Follower',{'configure'})
    def enable(*args):sdk.bus.torque=1;t.append('official_enable')
    def fail():t.append('official_configure_failed');raise OSError('register failure')
    sdk.bus.enable_torque=enable;sdk.bus.torque_disabled=lambda:motors['torque_disabled'](sdk.bus)
    sdk.bus.configure_motors=fail;sdk.configure=lambda:follower['configure'](sdk)
    with pytest.raises(d.DeviceError):f.activate()
    assert 'official_enable' in t and t.index('official_enable')<t.index(('disconnect',True))
    assert sdk.bus.torque==0 and not sdk.bus.is_connected
    # Second actual SDK path fails before its own closePort; the owner still closes it.
    g,other,trace=robot_lifecycle_make(tmp_path);g.connect()
    other.bus.port_handler.clearPort=lambda:trace.append('clear')
    def timeout(*args,**kwargs):raise TimeoutError('release timeout')
    other.bus.disable_torque=timeout
    other.bus.disconnect=lambda **kwargs:motors['disconnect'](other.bus,**kwargs)
    with pytest.raises(d.DeviceError) as e:g.close()
    assert e.value.cleanup.torque_state=='unknown' and not other.bus.is_connected and 'port_close' in trace

def test_actual_official_integer_encoder_over_sixty_b03_targets(tmp_path):
    from types import MethodType
    functions=official_functions('motors/motors_bus.py','MotorsBus',{'_normalize','_unnormalize'})
    f,sdk,t=robot_lifecycle_make(tmp_path);bus=sdk.bus
    for n,motor in bus.motors.items():motor.norm_mode=functions['MotorNormMode'][motor.norm_mode.name]
    bus._id_to_name=lambda id_:next(n for n,m in bus.motors.items() if m.id==id_)
    bus._id_to_model=lambda id_:bus.motors[bus._id_to_name(id_)].model
    bus._normalize=MethodType(functions['_normalize'],bus);bus._unnormalize=MethodType(functions['_unnormalize'],bus)
    f.connect();mapper=f.precision_mapper;bounds=mapper.command_limits({n:e['limits'] for n,e in mapper.profile['joints'].items()})
    for fraction in (.05,.25,.5,.75,.95):
        q={n:v[0]+fraction*(v[1]-v[0]) for n,v in bounds.items()}
        command,encoded=f.encode_goal(q)
        assert command == mapper.urdf_to_raw(q)
        assert encoded == mapper.raw_to_urdf(command)
        # Legacy SDK coordinates remain readable, even where truncation would
        # discard one count. They are not an intermediate motor command.
        by_id = {bus.motors[n].id:command[n] for n in JOINTS}
        legacy = bus._normalize(by_id)
        truncated = bus._unnormalize(legacy)
        assert all(truncated[i] in (v-1,v) for i,v in by_id.items())
        assert mapper.calibrated_to_urdf({n:legacy[bus.motors[n].id] for n in JOINTS}) == pytest.approx(encoded)

@pytest.mark.parametrize('bad', [None, True, 0.5, float('nan'), -1, 4096])
def test_invalid_feedback_packet_stops_before_encoding(tmp_path, bad):
    device, sdk, trace = robot_lifecycle_make(tmp_path)
    device.read_only = True
    device.connect()
    try:
        if bad is None:
            del sdk.bus.present['gripper']
        else:
            sdk.bus.present['gripper'] = bad
        with pytest.raises(d.DeviceError, match='raw feedback|Present_Position'):
            device.read()
        assert not any(op.startswith('write_') for op in trace)
    finally:
        device.close()


def test_homed_raw_packet_is_not_cast_before_hold_write_or_saved_feedback(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect();f.read()
    assert all(isinstance(v,int) for v in f.last_raw.values())
    original=sdk.bus.sync_write
    def write(name,packet,**kw):
        assert all(isinstance(v,int) for v in packet.values())
        original(name,packet,**kw)
    sdk.bus.sync_write=write;f.activate()

def test_interrupted_partial_connect_and_cleanup_still_visit_remaining_resources(tmp_path):
    f,sdk,t=robot_lifecycle_make(tmp_path)
    def interrupt():sdk.bus.is_connected=True;raise KeyboardInterrupt('interrupted handshake')
    sdk.bus.connect=interrupt
    with pytest.raises(d.DeviceError):f.connect()
    assert not sdk.bus.is_connected
    trace=[]
    def interrupted_close():trace.append('first');raise KeyboardInterrupt('interrupted close')
    with pytest.raises(d.DeviceError):d.close_devices({'first':NS(close=interrupted_close),'second':NS(close=lambda:trace.append('second'))})
    assert trace==['first','second']

def test_feedback_and_sdk_encoding_do_not_add_hardware_calibration_reads(tmp_path,monkeypatch):
    f,sdk,t=robot_lifecycle_make(tmp_path);f.connect()
    def unexpected_check(_):raise AssertionError('Unexpected extra hardware calibration read')
    monkeypatch.setattr(type(sdk),'is_calibrated',property(unexpected_check))
    measured,_=f.read();f.encode_goal(measured)

def test_camera_close_waits_for_blocked_read_before_disconnect():
    from threading import Event

    import numpy as np

    reading = Event()
    unblock = Event()
    disconnect_calls = []
    camera = NS(is_connected=False)

    def connect():
        camera.is_connected = True

    def read():
        reading.set()
        if not unblock.wait(timeout=10):
            raise TimeoutError('Test did not unblock camera read')
        reading.clear()
        return np.zeros((1, 1, 3), dtype=np.uint8)

    def disconnect():
        disconnect_calls.append(reading.is_set())
        camera.is_connected = False

    camera.connect = connect
    camera.read = read
    camera.disconnect = disconnect
    reader = d.CameraReader(camera, device='blocked-test', resolution=(1, 1))
    reader.start()
    try:
        assert reading.wait(timeout=2)
        with pytest.raises(d.DeviceError, match='Camera thread is still alive'):
            reader.close()
        assert reader.thread.is_alive()
        assert disconnect_calls == []
    finally:
        unblock.set()
        reader.thread.join(timeout=2)

    assert not reader.thread.is_alive()
    assert disconnect_calls == [False]
    assert not camera.is_connected


# Sdk setup

def test_official_calibration_requires_onsite_confirmation_and_preserves_existing_file(tmp_path):
    from robot_learning_workbench.robot.sdk_calibration import validate_spec
    config=tmp_path/'devices/new';config.mkdir(parents=True);cal=config/'calibration/follower/new.json';cal.parent.mkdir(parents=True)
    spec={'role':'follower','usb_identity':{'serial':'new'},'calibration_path':str(cal),'sdk':{'id':'new','port':'/fixture','use_degrees':True,'calibration_dir':str(cal.parent)}}
    with pytest.raises(ValueError,match='approval'):validate_spec(spec,config,False)
    validate_spec(spec,config,True)
    cal.write_text('{}')
    with pytest.raises(ValueError,match='existing'):validate_spec(spec,config,True)

def test_sdk_calibration_calls_official_procedure_only_after_gate_and_never_configures(monkeypatch,tmp_path):
    from robot_learning_workbench.robot.sdk_calibration import calibrate
    calls=[]
    class Bus:
        is_connected=False
        def connect(self):calls.append('connect');self.is_connected=True
        def disconnect(self,disable_torque):assert disable_torque is False;calls.append('close');self.is_connected=False
    class SDK:
        bus=Bus()
        def calibrate(self):
            calls.append('calibrate');assert input('Move manually then continue')==''
        def configure(self):raise AssertionError('No automatic configure/torque')
    calibrate(SDK(),lambda text:'',lambda:True)
    assert calls==['connect','calibrate','close']
    calls.clear()
    with pytest.raises(InterruptedError):calibrate(SDK(),lambda text:(_ for _ in()).throw(InterruptedError('cancel')),lambda:True)
    assert calls==['connect','calibrate','close']

def test_official_range_loop_is_driven_by_r03_enter_and_can_cancel():
    from robot_learning_workbench.robot.sdk_calibration import calibrate
    from lerobot.motors.motors_bus import MotorsBus
    calls=[]
    class Bus:
        motors={'joint':None};count=0;is_connected=False
        def connect(self):calls.append('open');self.is_connected=True
        def disconnect(self,disable_torque):assert disable_torque is False;calls.append('close');self.is_connected=False
        def sync_read(self,*args,**kwargs):self.count+=1;return {'joint':self.count}
        def record_ranges_of_motion(self):return MotorsBus.record_ranges_of_motion(self,display_values=False)
    class SDK:
        bus=Bus()
        def calibrate(self):self.result=self.bus.record_ranges_of_motion()
    device=SDK();polls=[]
    def enter():polls.append(1);return len(polls)>2
    calibrate(device,lambda text:'',enter)
    assert len(polls)==3 and device.result==({'joint':1},{'joint':4})and calls==['open','close']
    calls.clear()
    with pytest.raises(InterruptedError):calibrate(SDK(),lambda text:'',lambda:(_ for _ in()).throw(InterruptedError('cancel')))
    assert calls==['open','close']

@pytest.mark.parametrize('partially_open',[False,True])
def test_sdk_connection_error_survives_port_cleanup(partially_open):
    from types import SimpleNamespace
    from robot_learning_workbench.robot.sdk_calibration import calibrate

    failure = ConnectionError('primary SDK handshake failure')
    closed = []

    class Bus:
        is_connected = False

        def connect(self):
            self.is_connected = partially_open
            raise failure

        def disconnect(self, *, disable_torque):
            assert disable_torque is False
            raise RuntimeError('secondary disconnect failure')

        def close_port(self):
            self.is_connected = False
            closed.append(True)

    bus = Bus()
    bus.port_handler = SimpleNamespace(closePort=bus.close_port)
    with pytest.raises(ConnectionError) as error:
        calibrate(SimpleNamespace(bus=bus), lambda _: '', lambda: True)
    assert error.value is failure
    assert not bus.is_connected
    assert closed == ([True] if partially_open else [])


# Shared application boundaries

def test_stereo_camera_configuration_rejects_normalized_aliases():
    from robot_learning_workbench.robot.devices import stereo_camera_configs

    format_args = {'width': 640, 'height': 480, 'fps': 30}
    configs = {'side': {'index_or_path': 0, **format_args},
               'wrist': {'index_or_path': Path('/dev/video0'), **format_args}}
    errors = dict(names_error='missing sides', resolution_error='invalid format', distinct_error='same V4L2 device')
    with pytest.raises(ValueError, match='same V4L2 device'):
        stereo_camera_configs(configs, **errors)
    configs['wrist']['index_or_path'] = Path('/dev/video1')
    assert tuple(stereo_camera_configs(configs, **errors)) == ('side', 'wrist')
    configs['wrist']['fps'] = 29
    with pytest.raises(ValueError, match='invalid format'):
        stereo_camera_configs(configs, **errors)

# Names used by fixtures imported from the original sections.
make = robot_lifecycle_make
