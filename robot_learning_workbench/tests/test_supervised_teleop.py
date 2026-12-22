"""Supervised teleop contracts and regressions."""

import copy
import json
import numpy as np
import pytest
import threading
import time
import yaml

from pathlib import Path
from robot_learning_workbench.recipe import prepare_recipe, read_recipe
from robot_learning_workbench.robot import teleoperation
from robot_learning_workbench.robot.calibration import (
    joint_angle,
    JOINTS,
    PrecisionMapper,
)
from robot_learning_workbench.robot.devices import DeviceError
from robot_learning_workbench.robot.real_sim import RealSimSession
from robot_learning_workbench.robot.registration import bind_configuration, save_configuration
from robot_learning_workbench.robot.session import HardwareSession
from robot_learning_workbench.robot.session_devices import construct
from robot_learning_workbench.robot.teleop_loop import TeleoperationLoop
from robot_learning_workbench.ui.session_operations import real_sim_setup
from authoring_fixture import fake_device_inputs, OLD
from authoring_fixture import robot_lifecycle_make as make
from authoring_fixture import observation_recipe
from authoring_fixture import session_recipe
from types import SimpleNamespace


# Leader teleop activation

def test_activation_holds_fresh_follower_position_when_it_changes(tmp_path,monkeypatch):
    import robot_learning_workbench.robot.control as control
    c,leader,follower,_,trace,_=controller(tmp_path)
    try:
        encode=control.encode_model_target;calls=0
        def arm_moves_during_encoding(*args,**kwargs):
            nonlocal calls
            calls+=1;result=encode(*args,**kwargs)
            if calls==2:follower.bus.present['shoulder_pan']+=100
            return result
        monkeypatch.setattr(control,'encode_model_target',arm_moves_during_encoding)
        c.start(command_id='start')
        assert c.active
        assert follower.bus.goal==follower.bus.present
        assert follower.bus.goal['shoulder_pan']!=c.last_activation['state']['initial_target_raw']['shoulder_pan']
        assert trace.index('write_Goal_Position') < trace.index('write_Torque_Enable')
    finally:c.stop();leader.close();follower.close()

def test_mode_change_after_goal_initialization_cannot_enable_torque(tmp_path,monkeypatch):
    c,leader,follower,_,trace,registers=controller(tmp_path)
    try:
        state=c._start_state();write=follower.bus.sync_write
        def mode_changes_after_initial_goal(name,packet,**kwargs):
            result=write(name,packet,**kwargs)
            if name=='Goal_Position':registers['Operating_Mode']['shoulder_pan']=1
            return result
        monkeypatch.setattr(follower.bus,'sync_write',mode_changes_after_initial_goal)
        with pytest.raises(Exception,match='position mode'):c.start(command_id='start')
        assert not c.active and not any(registers['Torque_Enable'].values())
        assert trace.count('write_Goal_Position')==1 and 'write_Torque_Enable'not in trace
    finally:c.stop();leader.close();follower.close()

def test_follower_motion_after_hold_write_prevents_torque_enable(tmp_path, monkeypatch):
    control, leader, follower, _, trace, registers = controller(tmp_path)
    try:
        write = follower.bus.sync_write

        def move_after_hold(name, packet, **kwargs):
            write(name, packet, **kwargs)
            if name == 'Goal_Position':
                follower.bus.present['shoulder_pan'] += 100

        monkeypatch.setattr(follower.bus, 'sync_write', move_after_hold)
        with pytest.raises(Exception, match='Activation Goal is outside a safe step'):
            control.start(command_id='start')
        assert not control.active and not any(registers['Torque_Enable'].values())
        assert trace.count('write_Goal_Position') == 1 and 'write_Torque_Enable' not in trace
    finally:
        leader.close()
        follower.close()


# Leader teleop workflow

R=Path(__file__).resolve().parents[2]

def configured_scene(tmp_path):
    path,project,data=observation_recipe(tmp_path,with_leader=True)
    config=yaml.safe_load((project.root/project.info['device_configuration']['path']).read_text())
    return path,project,data,config

def test_real_sim_setup_preserves_reviewed_leader_mapping(tmp_path):
    _,project,data,config=configured_scene(tmp_path)
    result=real_sim_setup(project.workspace,project.root,data['inputs']['scene'],'mujoco')['recipe']
    for name in('leader_device_profile','leader_calibration_profile'):
        assert result['inputs'].get(name)==config['inputs'][name],f'Real/Sim discarded {name}; Leader cannot drive Follower'
    assert result['execution']==config['execution'],'Real/Sim discarded the explicitly reviewed motion limits'
    assert 'candidate'not in result['inputs']

def test_paired_recipe_prepares_leader_without_connecting_devices(tmp_path):
    path,project,data,config=configured_scene(tmp_path)
    for name in('leader_device_profile','leader_calibration_profile'):data['inputs'][name]=config['inputs'][name]
    data['execution']=copy.deepcopy(config['execution']);path.write_text(yaml.safe_dump(data))
    plan=prepare_recipe(read_recipe(path))
    assert plan.resolved_inputs['leader_device_profile']['path']
    assert plan.resolved_inputs['leader_calibration_profile']['path']
    assert plan.effective_settings['execution']=={'device_source':'memory'}

def test_paired_worker_accepts_current_session_teleoperation_commands(tmp_path,monkeypatch):
    from robot_learning_workbench import ipc, run
    root=tmp_path/'paired-worker';root.mkdir()
    ipc._atomic(root/'run.json',dict(request_id='pair',stage='paired_session',status='running',phase='running'))
    commands=[{'command_id':'start','kind':'teleop_start','payload':dict(request_id='near',requested_ns=1)},
              {'command_id':'stop','kind':'teleop_stop','payload':{}}]
    for command in commands:
        run.send_command(run.RunHandle(root.name,'pair',root),command)
    acknowledgements=[]
    monkeypatch.setattr(ipc,'_ack',lambda root,state,cid,status,**kwargs:acknowledgements.append((cid,status)))
    actual=run._poll_commands(root,{'seen_commands':set(),'command_seq':0,'context':{}},'paired_session')
    assert list(actual)==commands,'The paired Worker discarded Leader teleoperation commands before execution'
    assert acknowledgements==[(command['command_id'],'accepted')for command in commands]

def memory_controller(tmp_path,monkeypatch):
    controller = supervised_session_controller
    import robot_learning_workbench.robot.devices as devices
    serial_lease=devices.serial_lease
    monkeypatch.setattr(devices,'serial_lease',lambda port:serial_lease(str(tmp_path/('memory-'+Path(port).name))))
    return controller(tmp_path)

def test_unpowered_stale_goal_can_be_reviewed_without_any_motion_or_torque_write(tmp_path,monkeypatch):
    c,leader,follower,_,trace,registers=memory_controller(tmp_path,monkeypatch)
    try:
        follower.bus.goal['wrist_flex']+=20
        assert not any(registers['Torque_Enable'].values())
        state=c._start_state()
        assert state['goal']['wrist_flex']!=state['raw']['wrist_flex']
        assert not c.active and not any(item.startswith('write_')or item=='send'for item in trace)
    finally:leader.close();follower.close()

def test_single_encoder_count_jitter_keeps_explicit_approval_usable(tmp_path,monkeypatch):
    c,leader,follower,_,trace,_=memory_controller(tmp_path,monkeypatch)
    try:
        state=c._start_state()
        follower.bus.present['shoulder_pan']+=1
        c.start(command_id='start')
        assert c.active
        assert trace.count('write_Goal_Position')==1,'Starting must not issue an unrequested Leader target'
    finally:c.stop();leader.close();follower.close()

def test_powered_tracking_gap_does_not_block_read_only_proposal(tmp_path,monkeypatch):
    c,leader,follower,_,trace,registers=memory_controller(tmp_path,monkeypatch)
    try:
        follower.bus.goal['wrist_flex']+=20
        registers['Torque_Enable']['wrist_flex']=1
        state=c._start_state()
        assert state['goal']['wrist_flex']!=state['raw']['wrist_flex']
        assert not c.active and not any(item.startswith('write_')or item=='send'for item in trace)
    finally:leader.close();follower.close()

@pytest.mark.parametrize('corrected', [False, True])
def test_started_leader_motion_reaches_follower_and_live_native_sim(tmp_path, corrected):
    import time,numpy as np
    from robot_learning_workbench.robot.real_sim import RealSimSession
    from robot_learning_workbench.robot.session_devices import construct
    from robot_learning_workbench.robot.calibration import JOINTS
    path,project,data,config=configured_scene(tmp_path)
    for name in('leader_device_profile','leader_calibration_profile'):data['inputs'][name]=config['inputs'][name]
    data['execution'] = dict(config['execution'], device_effective_enabled=corrected)
    path.write_text(yaml.safe_dump(data))
    plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);plan.output_path.mkdir();events=[]
    s=RealSimSession(plan,devices,cameras,bounds=bounds,events=events.append)
    def until(predicate):
        deadline=time.monotonic()+20
        while not predicate():
            s.observe();time.sleep(.02)
            assert time.monotonic()<deadline,(s.state,events[-2:])
    try:
        s.connect();until(lambda:s.state=='OBSERVING')
        assert not s.teleoperation.active
        s.dispatch([click(s), ui_heartbeat()]);assert s.teleoperation.active
        q=dict(zip(JOINTS,s.history[-1]['q_measured']));q['shoulder_pan']+=.03
        leader=devices['leader'];changed=leader.precision_mapper.urdf_to_raw(q);read=leader.bus.sync_read
        leader.bus.sync_read=lambda name,**kwargs:dict(changed)if name=='Present_Position'else read(name,**kwargs)
        until(lambda:abs(s.renderer.last_live['measured_q_rad'][0]-q['shoulder_pan'])<.005)
        assert abs(s.history[-1]['q_measured'][0]-q['shoulder_pan'])<.005
        assert set(s.renderer.last_live_images) == {'side','wrist'}
        assert not list(plan.output_path.rglob('*.png'))
        assert not hasattr(s, 'capture_queue')
        view = s.renderer.last_live
        if s.renderer.correction_enabled:
            assert view['effective_joint_rad'][:5] != view['measured_q_rad'][:5]
            assert view['effective_joint_rad'][5] == view['measured_q_rad'][5]
        else:
            np.testing.assert_allclose(view['measured_q_rad'],view['applied_sim_joint_rad'])
        s.dispatch([{'kind':'teleop_start','command_id':'late','payload':{}},{'kind':'cancel','command_id':'stop','payload':{}}]);assert s.terminal and not s.teleoperation.active
    finally:s.close()

def test_explicit_unpowered_start_initializes_goal_before_torque_and_records_attempt(tmp_path,monkeypatch):
    c,leader,follower,_,trace,registers=memory_controller(tmp_path,monkeypatch)
    try:
        follower.bus.goal['wrist_flex']+=20
        import pytest
        with pytest.raises(Exception,match='Explicit teleop_start'):c.start(command_id='')
        assert not any(t.startswith('write_')for t in trace)
        c.start(command_id='start')
        assert follower.bus.goal==follower.bus.present and c.active
        assert trace.index('write_Goal_Position')<trace.index('write_Torque_Enable')
        assert c.last_activation['effect']=='sdk_returned'and c.last_activation['goal_initialized']
    finally:c.stop();leader.close();follower.close()

def test_leader_torque_is_released_only_by_explicit_start_command(tmp_path,monkeypatch):
    c,leader,follower,trace,_,_=memory_controller(tmp_path,monkeypatch);torque=dict.fromkeys(c.leader.profile['joints'],1)
    read=leader.bus.sync_read;write=leader.bus.sync_write
    def read_register(name,**kwargs):return dict(torque)if name=='Torque_Enable'else read(name,**kwargs)
    def write_register(name,packet,**kwargs):
        if name=='Torque_Enable':trace.append('approved_leader_release');torque.update(packet)
        else:write(name,packet,**kwargs)
    leader.bus.sync_read=read_register;leader.bus.sync_write=write_register
    try:
        state=c._start_state();assert all(torque.values())and 'approved_leader_release'not in trace
        c.start(command_id='start');assert not any(torque.values())and trace.count('approved_leader_release')==1
    finally:c.stop();leader.close();follower.close()

def test_capture_can_start_and_follow_leader(tmp_path):
    import time
    from authoring_fixture import OLD
    from robot_learning_workbench.robot.session_devices import construct
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.calibration import JOINTS
    path,_,data=session_recipe(tmp_path);data['inputs']['source_robot_model']=str(OLD);data['execution']={'device_source':'memory'};path.write_text(yaml.safe_dump(data))
    plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);s=HardwareSession(plan,devices,cameras,bounds,events=lambda e:None)
    try:
        s.connect();s.dispatch([ui_heartbeat(), click(s)]);assert s.teleoperation.active
        s.read_observation();before=s.history[-1]['q_measured'][0];target=dict(zip(JOINTS,s.history[-1]['q_measured']));target['shoulder_pan']+=.03
        l=devices['leader'];raw=l.precision_mapper.urdf_to_raw(target);read=l.bus.sync_read
        l.bus.sync_read=lambda name,**kw:raw.copy()if name=='Present_Position'else read(name,**kw)
        deadline=time.monotonic()+1
        while abs(s.history[-1]['q_measured'][0]-before)<=.02:
            s.observe();time.sleep(.02);assert time.monotonic()<deadline
        s.command({'kind':'teleop_stop','command_id':'stop','payload':{}});assert not s.teleoperation.active and s.state=='OBSERVING'
    finally:s.close()

def test_ui_production_prepare_reaches_real_sim_runtime_without_device_connections(tmp_path):
    from robot_learning_workbench.ui.operations import prepared
    path,project,data,config=configured_scene(tmp_path)
    data['inputs'].update({k:config['inputs'][k]for k in('leader_device_profile','leader_calibration_profile')});data['execution']=config['execution'];path.write_text(yaml.safe_dump(data))
    result=prepared(str(path),str(R/'robot_learning_workbench/task_modules.yaml'))
    assert result['runnable']and result['state']=='runtime_ready'


# Position saturation

def test_teleop_saturates_only_within_approved_motor_model_intersection(tmp_path):
    from authoring_fixture import bound
    from robot_learning_workbench.robot.control import command_target
    f,sdk,trace=make(tmp_path);f.connect();_,leader=bound('leader')
    limits={n:e['limits'] for n,e in f.profile['joints'].items()}
    requested={n:sum(pair)/2 for n,pair in leader.command_limits(limits).items()}
    measured=leader.raw_to_observation(leader.urdf_to_raw(requested))
    engine=np.array([limits[n] for n in JOINTS]);engine[3,1]=requested['wrist_flex']-.1
    q,goal,info=command_target(measured,leader_mapper=leader,follower=f,model_bounds=limits,engine_bounds=engine)
    assert info['saturation']['saturation_mask'][3] and q[3]<=engine[3,1]
    assert 'write_Goal_Position' not in trace and not info['hardware_measured']


# Supervised session

def devices(tmp_path, inputs=None):
    def arm(role, prefix):
        profile = json.loads(Path(inputs[prefix+'calibration_profile']).read_text()) if inputs else None
        return make(tmp_path, role, profile=profile)
    leader,ls,lt=arm('leader','leader_')
    follower,fs,ft=arm('follower','')
    leader.read_only=True;follower.read_only=True;leader.connect();follower.connect()
    q,_=follower.read()
    ls.bus.present=leader.precision_mapper.urdf_to_raw(q)
    registers={'Torque_Enable':dict.fromkeys(JOINTS,0),'Operating_Mode':dict.fromkeys(JOINTS,0)}
    read=fs.bus.sync_read;write=fs.bus.sync_write
    fs.bus.sync_read=lambda name,**kw:dict(registers[name])if name in registers else read(name,**kw)
    def update(name,packet,**kw):
        if name in registers:ft.append('write_'+name);registers[name].update(packet)
        elif name == 'Goal_Position':write(name,{**fs.bus.goal,**packet},**kw)
        else:write(name,packet,**kw)
    fs.bus.sync_write=update
    return leader,follower,lt,ft,registers

def supervised_session_controller(tmp_path):
    from robot_learning_workbench.robot.supervised import Teleoperation
    l,f,lt,ft,registers=devices(tmp_path)
    control=Teleoperation(l,f,model_bounds={n:e['limits']for n,e in f.profile['joints'].items()},session_id='session')
    control.heartbeat(time.monotonic_ns())
    return control,l,f,lt,ft,registers


def click(session, command_id='start'):
    session.control.sample()
    return dict(kind='teleop_start',command_id=command_id,payload=ticket(session.teleoperation.offer))


def ticket(offer):
    return dict(request_id=offer['request_id'],requested_ns=time.monotonic_ns())


def ui_heartbeat(timestamp_ns=None):
    return dict(kind='session_heartbeat', command_id='liveness',
                payload={'timestamp_ns': time.monotonic_ns() if timestamp_ns is None else timestamp_ns})


def installed_plan(pair, tmp_path, monkeypatch, *, plan=None, **changes):
    """Real URDF/mesh chain, synthetic clearance and drive ratings, no serial discovery."""
    import xml.etree.ElementTree as ET
    from robot_learning_workbench.recipe import _artifact
    from robot_learning_workbench.data.io_primitives import file_sha256
    from scene_contract.effective_calibration import _mapping_identity

    if plan is None:
        from authoring_fixture import CURRENT
        plan = SimpleNamespace(resolved_inputs={'robot_model':dict(path=CURRENT)}, effective_settings={'execution':{}})
    model = Path(plan.resolved_inputs['robot_model']['path'])
    meshes = {node.get('filename') for node in ET.parse(model).findall('.//collision/geometry/mesh')}
    identities = {device.bus.port: {'serial': 'fixture-' + role} for role, device in pair.items()}
    def verify(usb, port):
        assert usb == identities[port]
    monkeypatch.setattr('robot_learning_workbench.robot.registration.verify_serial', verify)
    for device in pair.values():
        device._sdk_bus = True
        device.usb_identity = identities[device.bus.port]
    follower = pair['follower']
    record = dict(schema='so101.teleop-alignment/1', joint_order=list(JOINTS),
                  inspection='Synthetic fixture only', valid_until_unix_s=time.time()+3600,
                  guarded_empty_workspace=True, unloaded_gripper=True,
                  follower_usb_identity=follower.usb_identity,
                  mapping_identity=_mapping_identity(follower.precision_mapper.metadata()),
                  urdf_sha256=file_sha256(model), mesh_sha256={s:file_sha256(model.parent/s) for s in meshes},
                  velocity_rad_s=[.36]*6, acceleration_rad_s2=[8.]*6,
                  tracking_error_rad=[.012]*6, settled_error_rad=[.009]*6,
                  settled_speed_rad_s=[.025]*6, settle_s=.6, adjacent_clearance_rad=[[-3,3]]*6,
                  table_z_m=-.1, clearance_m=.001, obstacles_m=[[[1,1,1],[2,2,2]]],
                  tool_envelope_m=[[-.01]*3,[.01]*3])
    record.update(changes)
    path = tmp_path/'teleop-alignment.json'
    path.write_text(json.dumps(record))
    plan.resolved_inputs['teleop_alignment'] = dict(_artifact(path),approved_content=file_sha256(path))
    plan.effective_settings['execution']['device_source'] = 'hardware'
    return plan


@pytest.fixture(params=['manual', 'capture', 'paired'])
def supervised_worker(request, tmp_path, monkeypatch):
    from real2sim_builder.project import Project
    from authoring_fixture import CURRENT

    now = [10_000_000_000]
    monkeypatch.setattr(time, 'monotonic_ns', lambda: now[0])
    leader, follower, lt, ft, registers = devices(tmp_path)
    pair = {'leader': leader, 'follower': follower}
    bounds = {name: entry['limits'] for name, entry in follower.profile['joints'].items()}
    purpose = request.param.removeprefix('installed_')
    execution = dict(device_source='memory', purpose=purpose, record_control=False)
    plan = SimpleNamespace(output_path=tmp_path/'session', effective_settings={'execution': execution},
                           resolved_inputs={'project': {'root': Project.create(tmp_path/'projects', 'Test').root},
                                            'robot_model': {'path': CURRENT}})
    if purpose != request.param:
        installed_plan(pair, tmp_path, monkeypatch, plan=plan)
    cameras = {} if purpose == 'manual' else {
        key: SimpleNamespace(nearest=lambda **_: {'read_end': {'monotonic_ns': now[0]}}, close=lambda: None)
        for key in ('side', 'wrist')}
    events = []
    session = (RealSimSession(plan, pair, cameras, bounds=bounds, events=events.append) if purpose == 'paired'
               else HardwareSession(plan, pair, cameras, bounds, events=events.append))
    session.state = 'OBSERVING'
    try:
        yield session, now, events, lt, ft, registers
    finally:
        session.close()


@pytest.mark.parametrize('age', [None, 3_100_000_000, -1])
def test_session_start_requires_real_ui_heartbeat(supervised_worker, age):
    session, now, events, lt, ft, _ = supervised_worker
    batch = [click(session, 'start')]
    if age is not None:
        batch.append(ui_heartbeat(now[0] - age))
    session.dispatch(batch)
    assert [e for e in lt + ft if e in ('write_Goal_Position', 'write_Torque_Enable', 'send')] == []
    assert not session.teleoperation.active
    ack, = [e['payload'] for e in events if e['kind'] == 'command_ack']
    assert ack['status'] == 'rejected' and 'heartbeat' in ack['reason']


def test_delayed_ipc_start_is_rejected_before_lost_ui_disconnect(supervised_worker, tmp_path):
    from robot_learning_workbench import ipc, run
    from robot_learning_workbench.robot.session_loop import run_observation_loop

    session, now, _, lt, ft, _ = supervised_worker
    stage = 'paired_session' if isinstance(session, RealSimSession) else 'capture_session'
    root = tmp_path/'delayed-start'
    root.mkdir()
    (root/'commands').mkdir()
    (root/'acks').mkdir()
    ipc._atomic(root/'run.json', dict(request_id='req', stage=stage, status='running', phase='running'))
    handle = run.RunHandle(root.name, 'req', root)
    state = dict(seq=0, seen_commands=set(), command_seq=0, context={})
    session.events = lambda event: run._stage_event(root, state, event)
    command = click(session, 'start')
    run.touch_session(handle, now[0])
    assert run.send_command(handle, command).status == 'queued'
    now[0] += 3_100_000_000
    with pytest.raises(DeviceError, match='UI heartbeat lost'):
        run_observation_loop(session, lambda: run._poll_commands(root, state, stage),
                             heartbeat_stage=stage, heartbeat_message='UI heartbeat lost')
    assert run.send_command(handle, command).status == 'rejected'
    assert [e for e in lt + ft if e in ('write_Goal_Position', 'write_Torque_Enable', 'send')] == []


@pytest.mark.parametrize('heartbeat_first', [False, True])
def test_batch_heartbeat_authorizes_start_but_expires_before_restart(supervised_worker, heartbeat_first):
    session, now, events, lt, ft, registers = supervised_worker
    stamp = now[0] - 500_000_000
    batch = [click(session, 'first'), ui_heartbeat(stamp)]
    session.dispatch(batch[::-1] if heartbeat_first else batch)
    assert session.teleoperation.active
    assert ft.count('write_Goal_Position') == ft.count('write_Torque_Enable') == 1
    session.dispatch([dict(kind='teleop_stop', command_id='stop', payload={})])
    registers['Torque_Enable'].update(dict.fromkeys(JOINTS, 0))
    lt.clear()
    ft.clear()
    now[0] += 1_100_000_000
    session.dispatch([click(session, 'again'), ui_heartbeat(stamp)])
    assert [e for e in lt + ft if e in ('write_Goal_Position', 'write_Torque_Enable', 'send')] == []
    assert not session.teleoperation.active and session.teleoperation.last_heartbeat_ns == stamp
    assert [e['payload']['status'] for e in events if e['kind'] == 'command_ack'] == [
        'completed', 'completed', 'rejected']
    session.dispatch([click(session, 'fresh'), ui_heartbeat()])
    assert session.teleoperation.active
    assert ft.count('write_Goal_Position') == ft.count('write_Torque_Enable') == 1


@pytest.mark.parametrize('kind', ['teleop_stop', 'cancel'])
def test_session_stop_precedes_start_rejection(supervised_worker, kind):
    session, now, events, lt, ft, _ = supervised_worker
    session.dispatch([click(session, 'first'),
                      dict(kind=kind, command_id='stop', payload={}), ui_heartbeat()])
    assert [e for e in lt + ft if e in ('write_Goal_Position', 'write_Torque_Enable', 'send')] == []
    assert not session.teleoperation.active and session.control.stopped.is_set()
    assert [(e['payload']['command_id'], e['payload']['status']) for e in events
            if e['kind'] == 'command_ack'] == [('stop', 'completed'), ('first', 'rejected')]


@pytest.mark.parametrize('boundary', ['leader', 'goal', 'torque'])
def test_heartbeat_expiry_during_activation_blocks_next_write(supervised_worker, monkeypatch, boundary):
    session, now, events, lt, ft, _ = supervised_worker
    control = session.teleoperation
    if boundary == 'leader':
        read = control.leader.bus.sync_read
        monkeypatch.setattr(control.leader.bus, 'sync_read',
                            lambda name, **kw: dict.fromkeys(JOINTS, 1) if name == 'Torque_Enable' else read(name, **kw))
    view = control.check_view
    calls = []

    def delayed_view():
        calls.append(1)
        if len(calls) == 1:
            now[0] += 480_000_000 if boundary == 'torque' else 510_000_000
        elif len(calls) == 3:
            now[0] += 40_000_000
        view()

    monkeypatch.setattr(control, 'check_view', delayed_view)
    session.dispatch([click(session, 'start'),
                      ui_heartbeat(now[0] - 1_000_000_000)])
    assert [e for e in lt + ft if e in ('write_Goal_Position', 'write_Torque_Enable', 'send')] == (
        ['write_Goal_Position'] if boundary == 'torque' else [])
    assert not control.active
    ack, = [e['payload'] for e in events if e['kind'] == 'command_ack']
    assert ack['status'] == 'rejected' and 'heartbeat' in ack['reason']


def move_leader_pan(leader, delta_rad):
    q, _ = leader.read()
    q['shoulder_pan'] += delta_rad
    leader.bus.present['shoulder_pan'] = leader.precision_mapper.urdf_to_raw(q)['shoulder_pan']

def test_start_rejects_large_leader_follower_gap_before_any_write(tmp_path):
    control, leader, follower, leader_trace, follower_trace, _ = supervised_session_controller(tmp_path)
    try:
        move_leader_pan(leader, .60)
        with pytest.raises(Exception, match=r'Initial Leader/Follower displacement .*shoulder_pan.*0.35'):
            control.start(command_id='start')
        assert not control.active
        assert not any(entry.startswith('write_') for entry in (*leader_trace, *follower_trace))
    finally:
        leader.close()
        follower.close()

def test_tick_limiter_caps_encoded_goals_from_feedback_and_previous_goal(tmp_path):
    control, leader, follower, _, trace, _ = supervised_session_controller(tmp_path)
    try:
        control.start(command_id='start')
        move_leader_pan(leader, .45)
        first = control.tick()
        assert trace.count('write_Goal_Position') == 2  # activation hold + one new request
        assert follower.bus.goal == {n:first['sdk_goal_raw'][follower.bus.motors[n].id] for n in JOINTS}
        assert first['requested_model_rad']['shoulder_pan'] - first['measured_model_rad'][0] > .40
        for name, measured, applied in zip(JOINTS, first['measured_model_rad'], first['applied_model_rad']):
            motor_id = follower.bus.motors[name].id
            entry = follower.precision_mapper.profile['joints'][name]
            assert joint_angle(entry, first['sdk_goal_raw'][motor_id]) == applied
            assert abs(applied - measured) <= .05
        assert first['saturation']['delta_rad'][0] < -.39
        # Keep feedback stationary, then reverse Leader input before the servo
        # catches up. Goals may neither run ahead nor jump between SDK writes.
        move_leader_pan(leader, -.90)
        reverse = control.tick()
        assert reverse['requested_model_rad']['shoulder_pan'] < reverse['measured_model_rad'][0] - .40
        for measured, applied, last in zip(reverse['measured_model_rad'], reverse['applied_model_rad'], first['applied_model_rad']):
            assert abs(applied - measured) <= .05
            assert abs(applied - last) <= .05
    finally:
        leader.close()
        follower.close()

@pytest.mark.parametrize('role', ['leader', 'follower'])
@pytest.mark.parametrize('fault', ['missing_joint', 'unreviewed_joint'])
def test_teleoperation_requires_reviewed_precision_on_all_axes_before_actuation(tmp_path, role, fault):
    control, leader, follower, leader_trace, follower_trace, _ = supervised_session_controller(tmp_path)
    try:
        device = leader if role == 'leader' else follower
        profile = copy.deepcopy(device.precision_mapper.profile)
        if fault == 'missing_joint':
            del profile['joints']['gripper']
        else:
            profile['joints']['shoulder_pan']['status'] = 'CALIBRATED_MANUAL'
        with pytest.raises(ValueError, match='(?i)manual sweep'):
            PrecisionMapper(profile)
        # A partial manual profile can be inspected, but must never authorize motion.
        profile.pop('procedure')
        device.profile = profile
        device.precision_mapper = PrecisionMapper(profile)
        device._mapping_hash = device.precision_mapper.metadata()['sha256']
        device._bound_profile = copy.deepcopy(profile)  # Simulate connection with this partial profile.
        with pytest.raises(Exception, match='reviewed references for all six joints|missing measured calibration'):
            control.start(command_id='start')
        assert not control.active
        assert not any(entry.startswith('write_') for entry in (*leader_trace, *follower_trace))
    finally:
        leader.close()
        follower.close()

def test_observing_does_not_activate_and_start_command_is_one_use(tmp_path):
    c,l,f,lt,ft,_=supervised_session_controller(tmp_path)
    try:
        with pytest.raises(Exception,match='start command'):c.tick()
        assert not any(t.startswith('write_')or t=='send'for t in ft)
        with pytest.raises(ValueError,match='Explicit teleop_start'):c.start(command_id='')
        assert not any(t.startswith('write_')for t in ft)
        c.start(command_id='start');assert c.active and f.read_only
        with pytest.raises(Exception,match='consumed|active'):c.start(command_id='start')
        assert ft.count('write_Torque_Enable')==1 and 'configure'not in ft
        row=c.tick();assert len(row['measured_model_rad'])==6 and len(row['applied_model_rad'])==6
        before=len(ft);c.stop();f.close();assert ft[before:].count('write_Goal_Position') == 1 and 'disable'not in ft
    finally:l.close();f.close()

@pytest.mark.parametrize('fault',['mode','missing_start','heartbeat','send'])
def test_unsafe_start_stale_session_or_unknown_send_blocks_further_commands(tmp_path,fault):
    c,l,f,lt,ft,registers=supervised_session_controller(tmp_path)
    try:
        if fault=='mode':
            registers['Operating_Mode']['gripper']=1
            with pytest.raises(Exception,match='mode'):c.start(command_id='start')
        else:
            if fault=='missing_start':
                with pytest.raises(Exception,match='Explicit teleop_start'):c.start(command_id='')
            else:
                c.start(command_id='start')
                if fault=='heartbeat':c.last_heartbeat_ns=0
                else:f.bus.fault='send';c.last_raw_goal={}
                with pytest.raises(Exception):c.tick()
                assert not c.active
                sends=ft.count('write_Goal_Position')
                with pytest.raises(Exception):c.tick()
                assert ft.count('write_Goal_Position')==sends
    finally:l.close();f.close()

def test_changed_identity_or_mapping_cannot_start_motion(tmp_path):
    c,l,f,_,ft,_=supervised_session_controller(tmp_path)
    try:
        f.profile['identity']['id']='changed'
        with pytest.raises(Exception):c.start(command_id='start')
        assert not any(x.startswith('write_')for x in ft)
    finally:l.close();f.close()

def test_delayed_sdk_send_blocks_subsequent_goals_even_after_fresh_heartbeat(tmp_path,monkeypatch):
    c,l,f,lt,ft,_=supervised_session_controller(tmp_path)
    try:
        c.start(command_id='start');c.last_raw_goal={};real=f.bus.sync_write
        def slow(name, packet, **kwargs):
            if name=='Goal_Position' and c.active:
                time.sleep(.21)
            return real(name, packet, **kwargs)
        monkeypatch.setattr(f.bus,'sync_write',slow)
        with pytest.raises(Exception,match='deadline|delay'):c.tick()
        assert not c.active
        assert c.last_attempt['effect']=='unknown'and c.last_attempt['command_sent']=='unknown'and len(c.last_attempt['target_payload_rad'])==6
        c.heartbeat(time.monotonic_ns())
        with pytest.raises(Exception,match='start command'):c.tick()
        assert ft.count('write_Goal_Position')==3  # activation, late command, stop hold
    finally:l.close();f.close()

def test_fresh_studio_pair_drives_memory_bus_without_native_conversion(tmp_path, monkeypatch):
    from scene_contract import so101
    from scene_contract.calibration_set import read_set
    from real2sim_builder.files import read
    from authoring_fixture import CURRENT, measured_pair
    from robot_learning_workbench.robot.session_devices import device
    from robot_learning_workbench.robot.supervised import Teleoperation

    # The generic +/-2 rad fixture permits this gripper position. Use the
    # selected SO-101 limits to exercise the actual URDF rejection.
    model = tmp_path/'workspace'/'model.urdf'
    model.parent.mkdir()
    model.write_bytes(CURRENT.read_bytes())
    cfg = measured_pair(model.parent, monkeypatch, model=model)
    def forbidden(*args, **kwargs):
        pytest.fail('Fresh sweep must not decode or encode SDK coordinates')
    monkeypatch.setattr(so101, 'native_from_raw', forbidden)
    monkeypatch.setattr(so101, 'raw_from_native', forbidden)
    pair = read_set(cfg)['roles']
    devices = {}
    for role, key in [('leader', 'leader_device_profile'), ('follower', 'device_profile')]:
        path = cfg.parent/read(cfg)['inputs'][key]
        spec = read(path)
        spec['calibration_path'] = str((path.parent/spec['calibration_path']).resolve())
        q = dict.fromkeys(JOINTS, 0.)
        if role == 'leader':
            q['gripper'] = 10 * so101.encoder_rad_per_count(4096)
        devices[role] = device(spec, pair[role]['profile'], True, q, memory_port=tmp_path/role)
    leader, follower = devices['leader'], devices['follower']
    writes = []
    write = follower.bus.sync_write
    def track(name, packet, **options):
        assert options == dict(normalize=False, num_retry=0)
        if name == 'Goal_Position':
            writes.append(dict(packet))
        write(name, packet, **options)
    follower.bus.sync_write = track
    bounds = {name: entry['limits'] for name, entry in follower.profile['joints'].items()}
    control = Teleoperation(leader, follower, model_bounds=bounds, session_id='fresh')
    try:
        leader.connect()
        follower.connect()
        control.feedback()
        assert not writes
        control.heartbeat(time.monotonic_ns())
        # This fixture's gripper minimum is already below the URDF lower limit.
        read_registers = follower.bus.sync_read
        outside = follower.bus.calibration['gripper'].range_min - 1
        def idle_feedback(reg, **kwargs):
            packet = read_registers(reg, **kwargs)
            if reg=='Present_Position':
                packet['gripper'] = outside
            return packet
        with monkeypatch.context() as fault:
            fault.setattr(follower.bus,'sync_read',idle_feedback)
            offer=control.preview(control.feedback()[2])
            assert offer['action']=='blocked' and 'gripper' in offer['reason']
            with pytest.raises(DeviceError,match='outside the safe command range'):
                control.start(command_id='out_of_range')
            assert not writes and follower.last_raw['gripper']==outside
        control.start(command_id='start')
        assert control.tick()['command_sent']
        assert control.tick()['duplicate_suppressed']
        assert writes == [dict.fromkeys(JOINTS, 2047), dict(dict.fromkeys(JOINTS, 2047), gripper=2057)]
    finally:
        leader.close()
        follower.close()


def test_teleop_gripper_matches_angle_across_different_homing_offsets_and_travels(tmp_path):
    control, leader, follower, lt, ft, _ = supervised_session_controller(tmp_path)
    try:
        left, right = [device.profile['joints']['gripper'] for device in (leader, follower)]
        assert left['anchor_raw'] == right['anchor_raw'] == 2047
        assert left['motor']['calibration']['homing_offset'] != right['motor']['calibration']['homing_offset']
        assert len({c['range_max'] - c['range_min'] for c in
                    (left['motor']['calibration'], right['motor']['calibration'])}) == 2
        control.feedback()
        assert not any(op.startswith('write_') for op in lt + ft)
        control.start(command_id='start')
        leader.bus.present['gripper'] += 10
        requested = joint_angle(left, leader.bus.present['gripper'])
        row = control.tick()
        expected = follower.precision_mapper.joint_goal_raw('gripper', requested)
        assert row['requested_model_rad']['gripper'] == requested
        assert row['applied_model_rad'][-1] == pytest.approx(requested, abs=abs(right['rad_per_count'])/2)
        assert expected == row['sdk_goal_raw'][6] == follower.bus.goal['gripper']
        assert expected == leader.bus.present['gripper']
        assert row['command_sent'] and control.tick()['duplicate_suppressed']
        assert ft.count('write_Goal_Position') == 2  # initial hold and one new target
    finally:
        leader.close()
        follower.close()


@pytest.mark.parametrize('register', ['Operating_Mode', 'Torque_Enable'])
def test_changed_position_mode_or_power_blocks_new_goal(tmp_path, register):
    control, leader, follower, _, trace, registers = supervised_session_controller(tmp_path)
    try:
        control.start(command_id='start')
        leader.bus.present['gripper'] += 10
        registers[register]['gripper'] ^= 1
        with pytest.raises(DeviceError, match='position mode/torque changed'):
            control.tick()
        assert not control.last_attempt['command_sent']
        assert follower.bus.goal['gripper'] == follower.bus.present['gripper']
    finally:
        leader.close()
        follower.close()


def test_initial_unchanged_sdk_target_is_suppressed(tmp_path):
    c,l,f,lt,ft,_=supervised_session_controller(tmp_path)
    try:
        c.start(command_id='start');r=c.tick();assert r['duplicate_suppressed']and not r['command_sent'] and ft.count('write_Goal_Position')==1
    finally:l.close();f.close()

def test_slow_torque_activation_never_proceeds_to_goal_commands(tmp_path,monkeypatch):
    c,l,f,lt,ft,_=supervised_session_controller(tmp_path)
    try:
        write=f.bus.sync_write
        def delayed(register,packet,**kwargs):
            result=write(register,packet,**kwargs)
            if register=='Torque_Enable':time.sleep(.21)
            return result
        monkeypatch.setattr(f.bus,'sync_write',delayed)
        with pytest.raises(Exception,match='deadline'):c.start(command_id='start')
        assert not c.active and ft.count('write_Goal_Position') == 2
    finally:l.close();f.close()

@pytest.fixture
def endpoint_pair(tmp_path):
    import hashlib
    from robot_learning_workbench.robot.devices import offline_motor_tables
    from robot_learning_workbench.robot.sdk_calibration import _profile
    from robot_learning_workbench.robot.supervised import Teleoperation
    from authoring_fixture import CURRENT

    def arm(role):
        records = {n: dict(id=i+1, drive_mode=0, homing_offset=0, range_min=966, range_max=3080)
                   for i, n in enumerate(JOINTS)}
        records['gripper'].update(range_min=1935)
        if role == 'leader':
            records['wrist_flex'].update(range_max=3060)
        data = json.dumps(records).encode()
        path = tmp_path/(role+'.json')
        path.write_bytes(data)
        spec = dict(role=role, sdk=dict(id=role, port=str(tmp_path/role)),
                    calibration_path=str(path), usb_identity={})
        profile = _profile(spec, offline_motor_tables(spec['sdk']['port'], data), records,
                           CURRENT, hashlib.sha256(data).hexdigest())
        device = teleoperation.fake_device(spec, profile)
        device.read_only = True
        device.connect()
        readings = {}
        read = device.bus.sync_read
        def sample(name, **kw):
            packet = read(name, **kw)
            return {**packet, **readings} if name == 'Present_Position' else packet
        device.bus.sync_read = sample
        return device, readings

    leader, source = arm('leader')
    follower, measured = arm('follower')
    bounds = {n: e['limits'] for n, e in follower.profile['joints'].items()}
    control = Teleoperation(leader, follower, model_bounds=bounds, session_id='endpoint')
    control.heartbeat(time.monotonic_ns())
    try:
        yield control, source, measured
    finally:
        control.stop()
        leader.close()
        follower.close()


@pytest.mark.parametrize('role', ['leader', 'follower'])
def test_six_axis_teleop_margin_preserves_model_and_encoder_boundaries(endpoint_pair, role):
    from robot_learning_workbench.robot.devices import motor_margin, teleop_endpoint
    control, _, _ = endpoint_pair
    device = getattr(control, role)
    for name in JOINTS:
        calibration = device.bus.calibration[name]
        lower, upper = control.bounds[name]
        for edge, direction in ((calibration.range_min, -1), (calibration.range_max, 1)):
            for counts in (0, 1, 3, 10, 11, 12):
                raw = edge + direction * counts
                angle = (raw - 2047) * (2*np.pi/4095)
                accepted = 0 < counts <= 11 and lower <= angle <= upper
                actual = teleop_endpoint(device, name, motor_margin(calibration, raw),
                                         control.bounds, measured=angle)
                assert actual == (edge if accepted else None), (role, name, raw, angle)
                if accepted:
                    narrower = dict(control.bounds)
                    narrower[name] = [(calibration.range_min-2047)*2*np.pi/4095,
                                      (calibration.range_max-2047)*2*np.pi/4095]
                    assert teleop_endpoint(device, name, motor_margin(calibration, raw), narrower) is None
        for invalid in (-1, 4096):
            assert teleop_endpoint(device, name, motor_margin(calibration, invalid), control.bounds) is None


def test_start_pose_explains_block_and_recovery_never_reuses_approval(endpoint_pair):
    control, source, measured = endpoint_pair
    measured['elbow_flex'] = source['elbow_flex'] = 3081
    q = control.feedback()[2]
    first = control.preview(q)
    assert '1°' in first['notice'] and '끝점 밖' in first['notice']
    source['elbow_flex'] = 2047
    blocked = control.preview(q)
    assert blocked['action'] == 'blocked'
    assert all(label in blocked['reason'] for label in ('elbow_flex', '현재', '요청', '도달 가능', '차이'))
    measured['elbow_flex'] = 2047
    recovered = control.preview(control.feedback()[2])
    assert recovered['action'] == 'follow' and recovered['request_id'] != first['request_id']
    assert not control.active and not any(control.follower.bus.sync_read('Torque_Enable').values())


@pytest.mark.parametrize('edge,sign', [(966, -1), (3080, 1)])
@pytest.mark.parametrize('counts', [1, 3, 11])
def test_teleop_endpoint_keeps_measurement_and_bounds_goals(endpoint_pair, edge, sign, counts):
    from robot_learning_workbench.robot.supervised import PolicyActuation
    control, source, measured = endpoint_pair
    joint = 'elbow_flex'
    raw = edge + sign * counts
    measured[joint] = source[joint] = raw
    q = control.feedback()[2]
    assert control.preview(q)['action'] == 'follow'
    control.start(command_id='follow')
    row = control.tick()
    assert control.active and control.follower.last_raw[joint] == raw
    assert row['measured_model_rad'][2] == row['requested_model_rad'][joint] == q[2]
    assert row['sdk_goal_raw'][3] == edge
    assert control.follower.bus.sync_read('Goal_Position')[joint] == edge
    bounds = control.follower.precision_mapper.command_limits(control.bounds)
    with pytest.raises(ValueError, match='outside the safe command range'):
        PolicyActuation(control.follower, bounds, .05).check_feedback(q)
    assert control.stop()['state'] == 'held'
    assert control.follower.bus.sync_read('Goal_Position')[joint] == edge


@pytest.mark.parametrize('leader', [True, False])
@pytest.mark.parametrize('joint,edge,invalid', [
    ('elbow_flex', 886, 874), ('elbow_flex', 3080, 3092),
    ('gripper', 1935, 1933), ('gripper', 1935, 1925),  # both exceed the URDF limit
])
def test_teleop_endpoint_rejects_larger_or_urdf_excursions(endpoint_pair, leader, joint, edge, invalid):
    control, source, measured = endpoint_pair
    source[joint] = measured[joint] = edge
    (source if leader else measured)[joint] = invalid
    assert control.preview(control.feedback()[2])['action'] == 'blocked'
    assert not any(control.follower.bus.sync_read('Torque_Enable').values())


def test_teleop_keeps_leader_angle_within_follower_reach(endpoint_pair):
    control, source, measured = endpoint_pair
    source['wrist_flex'] = 3063
    measured['wrist_flex'] = 3060
    control.start(command_id='follow')
    assert control.tick()['sdk_goal_raw'][4] == 3063


def test_teleop_endpoint_while_following_returns_inward(endpoint_pair):
    control, source, measured = endpoint_pair
    source['elbow_flex'] = measured['elbow_flex'] = 3080
    control.start(command_id='start')
    measured['elbow_flex'] = 3083
    source['elbow_flex'] = 3074
    row = control.tick()
    assert control.active and row['command_sent'] and row['sdk_goal_raw'][3] == 3074
    assert control.follower.last_raw['elbow_flex'] == 3083
    measured['elbow_flex'] = 3074
    assert control.stop()['state'] == 'held'


def test_teleop_stop_does_not_move_to_a_different_endpoint(endpoint_pair):
    control, source, measured = endpoint_pair
    source['elbow_flex'] = measured['elbow_flex'] = 3074
    control.start(command_id='start')
    measured['elbow_flex'] = 3083
    assert control.stop()['state'] == 'released'
    assert control.follower.bus.sync_read('Goal_Position')['elbow_flex'] == 3074


def test_initial_feedback_outside_command_range_stays_observation(tmp_path,monkeypatch):
    c,l,f,lt,ft,_=supervised_session_controller(tmp_path)
    try:
        target,command,details,interval=c._target();bounds=np.array(details['bounds_rad']);q=target.copy();q[0]=bounds[0,1]+.001;target[0]=bounds[0,1]
        monkeypatch.setattr(c,'feedback',lambda:(None,interval,q));monkeypatch.setattr(c,'_target',lambda:(target,command,details,interval))
        state=c._start_state()
        assert state['measured_model_rad']==q.tolist()
        assert state['initial_target_rad']==target.tolist()
        assert not any(x.startswith('write_')for x in ft)
    finally:l.close();f.close()

def test_stale_feedback_reports_each_age_before_send(tmp_path, monkeypatch):
    control, leader, follower, _, trace, _ = supervised_session_controller(tmp_path)
    try:
        control.start(command_id='start')
        feedback = control.feedback
        def delayed_feedback():
            sample, interval, q = feedback()
            interval['end']['monotonic_ns'] -= 120_000_000
            return sample, interval, q
        monkeypatch.setattr(control, 'feedback', delayed_feedback)
        sends = trace.count('write_Goal_Position')
        with pytest.raises(Exception, match=r'Stale feedback/Leader command .*Follower .*Leader .*100 ms'):
            control.tick()
        assert not control.active and trace.count('write_Goal_Position') == sends+1  # stop hold only
    finally:
        leader.close()
        follower.close()

def test_teleoperation_stop_holds_present_and_close_releases_only_torque_it_enabled(tmp_path):
    control, leader, follower, _, trace, registers = supervised_session_controller(tmp_path)
    bus = follower.bus
    registers['Torque_Enable']['gripper'] = 1
    try:
        control.start(command_id='start')
        bus.present['shoulder_pan'] += 5
        bus.goal['shoulder_pan'] += 20

        control.stop()

        assert bus.goal == bus.present
        assert not control.active and all(registers['Torque_Enable'].values())
        after_stop = tuple(trace)
        control.stop()
        assert tuple(trace) == after_stop
        follower.close()
        assert registers['Torque_Enable'] == {**dict.fromkeys(JOINTS, 0), 'gripper': 1}
    finally:
        leader.close()
        follower.close()

def test_teleoperation_enable_timeout_holds_before_disconnect(tmp_path, monkeypatch):
    control, leader, follower, _, _, registers = supervised_session_controller(tmp_path)
    bus = follower.bus
    registers['Torque_Enable']['gripper'] = 1
    write = bus.sync_write

    def lose_enable_response(name, packet, **kwargs):
        write(name, packet, **kwargs)
        if name == 'Torque_Enable' and all(packet.values()):
            bus.present['shoulder_pan'] += 5
            raise TimeoutError('simulated torque enable response loss')

    monkeypatch.setattr(bus, 'sync_write', lose_enable_response)
    try:
        with pytest.raises(DeviceError, match='torque enable response loss') as failure:
            control.start(command_id='start')
        assert failure.value.effect == 'unknown'
        assert not control.active and bus.goal == bus.present
        follower.close()
        assert registers['Torque_Enable'] == {**dict.fromkeys(JOINTS, 0), 'gripper': 1}
    finally:
        leader.close()
        follower.close()

@pytest.mark.parametrize('hold_failure', ['write', 'readback'])
def test_teleoperation_failed_hold_releases_only_owned_torque(tmp_path, monkeypatch, hold_failure):
    control, leader, follower, _, _, registers = supervised_session_controller(tmp_path)
    bus = follower.bus
    registers['Torque_Enable']['gripper'] = 1
    try:
        control.start(command_id='start')
        bus.present['shoulder_pan'] += 5
        write = bus.sync_write

        def lose_hold_write(name, packet, **kwargs):
            if name == 'Goal_Position':
                raise TimeoutError('simulated hold response loss')
            write(name, packet, **kwargs)

        if hold_failure == 'write':
            monkeypatch.setattr(bus, 'sync_write', lose_hold_write)
        else:
            bus.fault = 'readback'
        stop = control.stop()
        assert stop['state'] == 'unknown'
        assert set(stop['released_joints']) == set(JOINTS) - {'gripper'}
        assert not control.active
        assert registers['Torque_Enable'] == {**dict.fromkeys(JOINTS, 0), 'gripper': 1}
        with pytest.raises(DeviceError) as failure:
            follower.close()
        assert failure.value.cleanup.port_closed
        assert failure.value.cleanup.torque_state == 'unknown'
    finally:
        leader.close()
        follower.close()

def test_stop_keeps_out_of_range_feedback_and_preexisting_torque(tmp_path):
    control, leader, follower, _, trace, registers = supervised_session_controller(tmp_path)
    registers['Torque_Enable'].update(dict.fromkeys(JOINTS, 1))
    try:
        control.start(command_id='start')
        start = len(trace)
        maximum = follower.profile['joints']['elbow_flex']['motor']['calibration']['range_max']
        follower.bus.present['elbow_flex'] = maximum + 5
        stop = control.stop()
        assert stop['state'] == 'unknown' and stop['released_joints'] == []
        assert not any(item.startswith('write_') for item in trace[start:])
        assert registers['Torque_Enable'] == dict.fromkeys(JOINTS, 1)
        assert 'elbow_flex' in stop['errors'][0] and str(maximum + 5) in stop['errors'][0] and str(maximum) in stop['errors'][0]
        assert stop['invalid_feedback']['elbow_flex']['margin_raw'] == -5
        with pytest.raises(DeviceError, match='elbow_flex'):
            follower.close()
        assert follower.cleanup.port_closed and follower.cleanup.torque_state == 'unknown'
    finally:
        leader.close()
        if not follower._closed:
            with pytest.raises(DeviceError):
                follower.close()


def policy_measure(follower, pan_rad=None):
    if pan_rad is not None:
        q, _ = follower.read()
        q['shoulder_pan'] = pan_rad
        follower.bus.present['shoulder_pan'] = follower.precision_mapper.urdf_to_raw(q)['shoulder_pan']
    q, _ = follower.read()
    return np.array([q[name] for name in JOINTS])

def test_policy_slew_quantization_with_lag_and_reversal(tmp_path, monkeypatch):
    from robot_learning_workbench.robot import supervised

    leader, follower, _, _, _ = devices(tmp_path)
    tick = 1.0
    monkeypatch.setattr(supervised, 'time', SimpleNamespace(
        monotonic=lambda: tick, monotonic_ns=lambda: round(tick * 1e9)))
    limits = {name: entry['limits'] for name, entry in follower.profile['joints'].items()}
    step = .5 / 30
    policy = supervised.PolicyActuation(follower, limits, step)
    try:
        initial = policy_measure(follower)
        target = initial.copy()
        target[0] += .10
        def guard():
            pass

        previous = policy.send(target, initial, guard)
        np.testing.assert_array_equal(previous, initial)
        previous_raw = dict(follower.bus.goal)

        # The first nonzero ramp budget is below one encoder count.
        tick += .002
        measured = policy_measure(follower, previous[0] - .04)
        held = policy.send(target, measured, guard)
        np.testing.assert_array_equal(held, previous)
        assert follower.bus.goal == previous_raw

        for _ in range(10):
            tick += 1 / 30
            measured = policy_measure(follower, previous[0] - .04)
            applied = policy.send(target, measured, guard)
            budget = step * min(1, (tick - 1) / .25)
            assert previous[0] <= applied[0] <= previous[0] + budget + 1e-10
            assert joint_angle(follower.profile['joints']['shoulder_pan'], follower.bus.goal['shoulder_pan']) == applied[0]
            previous = applied
        assert previous[0] - initial[0] > .08

        tick += 1 / 30
        measured = policy_measure(follower, previous[0] - .04)
        target[0] = initial[0] - .035
        reversed_goal = policy.send(target, measured, guard)
        assert previous[0] - step - 1e-10 <= reversed_goal[0] < previous[0]
    finally:
        leader.close()
        follower.close()

@pytest.mark.parametrize('bad', [4., float('nan'), float('inf')])
def test_invalid_physical_policy_goal_never_activates(tmp_path, bad):
    from robot_learning_workbench.robot.supervised import PolicyActuation
    leader, follower, _, trace, _ = devices(tmp_path)
    try:
        limits = {name: entry['limits'] for name, entry in follower.profile['joints'].items()}
        policy = PolicyActuation(follower, limits, .5 / 30)
        measured = policy_measure(follower)
        target = measured.copy()
        target[-1] = bad
        with pytest.raises(ValueError, match='policy target'):
            policy.send(target, measured, lambda: None)
        assert not any(op.startswith('write_') for op in trace)
    finally:
        leader.close()
        follower.close()


def test_policy_rejects_feedback_beyond_the_tracking_limit(tmp_path):
    from robot_learning_workbench.robot.supervised import PolicyActuation

    leader, follower, _, _, _ = devices(tmp_path)
    limits = {name: entry['limits'] for name, entry in follower.profile['joints'].items()}
    policy = PolicyActuation(follower, limits, .5 / 30)
    try:
        requested = policy_measure(follower)
        policy.send(requested, requested, lambda: None)
        measured = policy_measure(follower, requested[0] - .20)
        assert requested[0] - measured[0] > .15

        with pytest.raises((DeviceError, ValueError), match='[Tt]racking|[Ff]ollowing'):
            policy.send(requested, measured, lambda: None)
    finally:
        leader.close()
        follower.close()


# Supervised stop tracking

@pytest.mark.parametrize("already_powered", [False, True])
def test_stationary_leader_preserves_goal_with_gravity_sag(tmp_path, already_powered):
    control, leader, follower, _, trace, registers = controller(tmp_path)
    try:
        initial = supervised_stop_tracking_policy_measure(follower)
        if already_powered:
            registers['Torque_Enable']['shoulder_pan'] = 1
            supervised_stop_tracking_policy_measure(follower, initial[0] - .06)
        control.start(command_id='start')
        for _ in range(4):
            # A steady load holds the arm 0.06 rad behind its latest command.
            measured = supervised_stop_tracking_policy_measure(follower, control.last_goal_rad[0] - .06)
            row = control.tick()
            assert initial[0] - measured[0] == pytest.approx(.06, abs=.002)
            np.testing.assert_array_equal(row['applied_model_rad'], initial)
            assert row['duplicate_suppressed']
        assert trace.count('write_Goal_Position') == 1
    finally:
        leader.close()
        follower.close()

def test_excessive_teleop_tracking_error_explains_stop_before_send(tmp_path):
    control, leader, follower, _, trace, _ = controller(tmp_path)
    try:
        control.start(command_id='start')
        supervised_stop_tracking_policy_measure(follower, control.last_goal_rad[0] - .17)
        with pytest.raises(DeviceError, match=r'(?i)tracking.*0\.15') as failure:
            control.tick()
        assert failure.value.effect == 'not_applied'
        assert not control.active and trace.count('write_Goal_Position') == 2
    finally:
        leader.close()
        follower.close()

def test_restart_after_activation_failure_returns_new_unknown_stop(tmp_path, monkeypatch):
    control, leader, follower, _, _, _ = controller(tmp_path)
    loop = TeleoperationLoop(control)
    try:
        loop.start('first')
        assert loop.stop()['state'] == 'held'

        def fail_restart(*, command_id, request=None):
            assert command_id=='second' and request is None
            follower.supervised_stop = {'state': 'unknown', 'errors': ['hold readback lost']}
            raise DeviceError('activate', 'second activation failed', effect='unknown')

        monkeypatch.setattr(control, 'start', fail_restart)
        with pytest.raises(DeviceError, match='second activation failed'):
            loop.start('second')
        assert loop.stop() == follower.supervised_stop
        with pytest.raises(ValueError, match='정지 미확인'):
            loop.start('third')
    finally:
        leader.close()
        with pytest.raises(DeviceError, match='hold readback lost'):
            follower.close()

def test_thread_start_failure_immediately_ends_serial_authority(tmp_path, monkeypatch):
    control, leader, follower, _, trace, _ = controller(tmp_path)
    loop = TeleoperationLoop(control)

    def fail_thread_start(self):
        raise RuntimeError('no thread available')

    monkeypatch.setattr(threading.Thread, 'start', fail_thread_start)
    try:
        with pytest.raises(RuntimeError, match='no thread available'):
            loop.start('start')
        assert not control.active
        assert follower.supervised_stop['state'] == 'held'
        assert loop.stop() == follower.supervised_stop
        assert trace.count('write_Goal_Position') == 2
    finally:
        leader.close()
        follower.close()

@pytest.mark.parametrize("stop_first", [False, True])
def test_close_reports_torque_released_during_stop(tmp_path, stop_first):
    control, leader, follower, _, _, registers = controller(tmp_path)
    try:
        control.start(command_id='start')
        follower.bus.fault = 'readback'
        if stop_first:
            assert control.stop()['state'] == 'released'
        cleanup = follower.close()
        assert cleanup.port_closed
        assert not any(registers['Torque_Enable'].values())
        assert cleanup.torque_state == 'released_owned'
    finally:
        leader.close()
        follower.close()

def test_capture_failure_reports_unconfirmed_stop_and_enters_observation():
    session = HardwareSession.__new__(HardwareSession)
    session.terminal = False
    session.closing = False
    session.seen = set()
    session.state = 'TELEOP_ACTIVE'
    session.snapshots = []
    session.teleoperation = SimpleNamespace(active=True)
    session.plan = SimpleNamespace(effective_settings={'execution': {'device_source': 'mock'}})
    events = []
    session.events = events.append

    def capture_failed(_command):
        raise DeviceError('capture', 'feedback failed', effect='not_applied')

    def stop():
        session.teleoperation.active = False
        session.control.stop_unconfirmed = True
        return {'state': 'unknown', 'errors': ['hold readback lost']}

    session.capture_queue = SimpleNamespace(request=capture_failed, progress=lambda: {}, pending_records=lambda: [])
    session.control = SimpleNamespace(request_stop=lambda: None, stop=stop, stop_unconfirmed=False)
    session.dispatch([{'kind': 'session_snapshot', 'command_id': 'snapshot', 'payload': {}}])
    assert session.state == 'OBSERVING'
    reported = [event['payload']['progress']['error'] for event in events if event['kind'] == 'status']
    assert any('feedback failed' in message and 'hold readback lost' in message for message in reported)
    assert events[-1]['payload']['progress']['teleop_offer']['action']=='blocked'


# Teleop cadence

def test_capture_observation_delay_does_not_suspend_approved_leader_control(tmp_path):
    path,_,data=session_recipe(tmp_path);data['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(data));plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);s=HardwareSession(plan,devices,cameras,bounds,events=lambda e:None)
    try:
        s.connect();s.dispatch([ui_heartbeat(), click(s)]);assert s.teleoperation.active
        follower=devices['follower'];before,_=follower.read();target=before.copy();target['shoulder_pan']+=.03
        leader=devices['leader'];raw=leader.precision_mapper.urdf_to_raw(target);read=leader.bus.sync_read
        leader.bus.sync_read=lambda name,**kw:raw.copy()if name=='Present_Position'else read(name,**kw)
        # No Session.observe calls while Camera/Pair/preview publication is busy.
        time.sleep(.28)
        after,_=follower.read()
        assert after['shoulder_pan']-before['shoulder_pan']>.02,'Leader control stalled behind the observation loop'
        assert s.teleoperation.active and s.teleoperation.sequence>=3
        s.command({'kind':'teleop_stop','command_id':'stop','payload':{}});count=s.teleoperation.sequence;time.sleep(.08);assert s.teleoperation.sequence==count
    finally:s.close()

def test_stop_during_leader_read_blocks_goal_before_transmission(tmp_path):
    import threading
    controller = supervised_session_controller
    from robot_learning_workbench.robot.teleop_loop import TeleoperationLoop
    c,l,f,_,trace,_=controller(tmp_path);loop=TeleoperationLoop(c);entered=threading.Event();release=threading.Event();read=l.read
    def blocked():
        if threading.current_thread().name=='leader-follower-control':entered.set();assert release.wait(1)
        return read()
    l.read=blocked
    try:
        loop.start('start');assert entered.wait(1)
        loop.stopped.set();release.set();loop.stop()
        assert not c.active and trace.count('write_Goal_Position') == 2
    finally:release.set();loop.stop();l.close();f.close()

def test_undrained_command_record_queue_stops_without_silent_loss(tmp_path):
    controller = supervised_session_controller
    from robot_learning_workbench.robot.teleop_loop import TeleoperationLoop
    c,l,f,_,trace,_=controller(tmp_path);loop=TeleoperationLoop(c)
    try:
        loop.rows.extend([{'preserved':True}for _ in range(300)]);loop.start('start')
        deadline=time.monotonic()+1
        while loop.thread.is_alive():time.sleep(.01);assert time.monotonic()<deadline
        from types import SimpleNamespace
        rows=[];error=loop.record_to(SimpleNamespace(append=rows.append));assert len(rows)==300 and 'queue full'in error and not c.active and trace.count('write_Goal_Position') == 2
    finally:loop.stop();l.close();f.close()

def test_capture_control_record_failure_during_close_still_closes_all_owned_resources(tmp_path):
    from types import SimpleNamespace
    path,_,data=session_recipe(tmp_path);data['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(data));plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);s=HardwareSession(plan,devices,cameras,bounds,events=lambda e:None)
    trace=[]
    for d in devices.values():d.connect()
    for c in cameras.values():c.start()
    def fail(row):raise RuntimeError('injected control recorder write failure')
    s.recorder=SimpleNamespace(append=fail,close=lambda:trace.append('recorder_closed'));s.control.rows.append({'recorded':False})
    try:
        with pytest.raises(Exception,match='recorder write failure'):s.record_control()
        with pytest.raises(Exception,match='recorder write failure'):s.close()
        assert s.terminal and s.state=='FAILED'
        assert len(s.control.rows)==1,'Unwritten control record must remain visible after failure'
        assert all(not d._connected for d in devices.values())
        assert 'recorder_closed'in trace
    finally:
        s.control.rows.clear();s.close()

def test_failed_capture_worker_report_preserves_unwritten_control_payloads(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    import robot_learning_workbench.robot.session as runner
    name='HardwareSession';path,_,data=session_recipe(tmp_path);data['inputs']['source_robot_model']=str(OLD)
    path.write_text(yaml.safe_dump(data));plan=prepare_recipe(read_recipe(path));original=getattr(runner,name)
    row={'requested_model_rad':dict.fromkeys(JOINTS,.1),'applied_model_rad':[.1]*6,'sdk_goal_raw':dict.fromkeys(JOINTS,2048),'timestamp_ns':12345}
    class RecordingFault(original):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            def fail(_):raise RuntimeError('injected terminal recording failure')
            self.recorder=SimpleNamespace(append=fail,close=lambda:None);self.control.rows.append(row)
    monkeypatch.setattr(runner,name,RecordingFault)
    with pytest.raises(Exception,match='terminal recording failure'):runner.run(plan,events=lambda e:None,commands=lambda:[{'command_id':'stop','kind':'cancel','payload':{}}])
    report=json.loads((plan.output_path/'session-report.json').read_text())
    assert report['state']=='FAILED'and report['pending_control_rows']==1
    assert report['unwritten_control_records']==[row],'Worker exit must retain attempted target/SDK/timing diagnostics'

def test_session_report_snapshots_only_completed_control_diagnostics():
    from threading import Event
    from robot_learning_workbench.robot.teleop_loop import TeleoperationLoop,control_diagnostics

    entered,release=Event(),Event()

    class Controller:
        last_feedback={}
        last_activation={'started':True}
        last_attempt=None

        def start(self,*,command_id,request=None):
            self.active=True

        def tick(self,request=None):
            self.last_attempt={'effect':'pending-sdk-result'}
            entered.set()
            assert release.wait(3)
            self.last_attempt['effect']='sdk_returned'
            return {'target':[.1]*6}

        def stop(self):
            return {'state':'held'}

    loop=TeleoperationLoop(Controller())
    loop.start('start')
    try:
        assert entered.wait(3)
        before=control_diagnostics(loop)
        assert before['teleoperation_last_attempt'] is None and before['pending_control_rows']==0
    finally:
        loop.request_stop();release.set();loop.stop()
    complete=control_diagnostics(loop)
    assert complete['teleoperation_last_attempt']=={'effect':'sdk_returned'}
    assert complete['pending_control_rows']==1
    complete['unwritten_control_records'][0]['target'].clear()
    assert control_diagnostics(loop)['unwritten_control_records']==[{'target':[.1]*6}]

def test_heartbeat_preserves_latest_accepted_timestamp(tmp_path):
    controller = supervised_session_controller

    control,leader,follower,*_=controller(tmp_path)
    try:
        latest=control.last_heartbeat_ns+10
        control.heartbeat(latest);control.heartbeat(latest-1)
        assert control.last_heartbeat_ns==latest
    finally:leader.close();follower.close()

def test_active_tick_keeps_one_fresh_identity_check_per_device(tmp_path, monkeypatch):
    from pathlib import Path
    controller = supervised_session_controller

    control, leader, follower, _, _, _ = controller(tmp_path)
    try:
        control.start(command_id='verified')
        calls = []
        for name, device in (('leader', leader), ('follower', follower)):
            original = device._check_identity
            def check(*, hardware=False, name=name, original=original):
                calls.append((name, hardware))
                return original(hardware=hardware)
            monkeypatch.setattr(device, '_check_identity', check)
        read_bytes = Path.read_bytes
        protected = {leader.calibration_path, follower.calibration_path}

        def read(path):
            assert path not in protected, 'Unchanged motor calibration was rehashed inside a tick'
            return read_bytes(path)

        monkeypatch.setattr(Path, 'read_bytes', read)
        row = control.tick()
        assert row['sequence'] == 1
        assert calls == [('leader', False), ('follower', False)]
    finally:
        control.stop()
        leader.close()
        follower.close()

def test_goal_guard_detects_same_size_calibration_edit_with_preserved_mtime(tmp_path):
    import os
    controller = supervised_session_controller
    from robot_learning_workbench.robot.devices import DeviceError

    control, leader, follower, _, trace, _ = controller(tmp_path)
    try:
        control.start(command_id='verified')
        path = follower.calibration_path
        start = path.stat()
        data = path.read_bytes()
        path.write_bytes((b' ' if data[0] != ord(' ') else b'!') + data[1:])
        os.utime(path, ns=(start.st_atime_ns, start.st_mtime_ns))
        with pytest.raises(DeviceError, match='Motor calibration measurement changed'):
            control.tick()
        assert not control.active and trace.count('write_Goal_Position') == 2
    finally:
        control.stop()
        leader.close()
        follower.close()


# Teleop contract

def test_teleop_uses_start_command_without_checklist(tmp_path):
    controller = supervised_session_controller
    control,leader,follower,_,trace,_=controller(tmp_path)
    try:
        with pytest.raises(ValueError,match='Explicit teleop_start'):control.start(command_id='')
        assert not any(x.startswith('write_')or x=='send'for x in trace)
        control.start(command_id='start');assert control.active
    finally:control.stop();leader.close();follower.close()


# Teleoperation

def test_fake_full_axis_loop_records_requested_applied_and_measured_separately(tmp_path):
    leader,_,lt=make(tmp_path,'leader');follower,_,ft=make(tmp_path,'follower')
    bounds={n:e['limits']for n,e in follower.profile['joints'].items()}
    rows,cancelled=teleoperation.collect(leader,follower,model_bounds=bounds,frames=3,commands=lambda:())
    assert not cancelled
    assert len(rows)==3 and all(len(row['applied_model_rad'])==6 for row in rows)
    assert ft.count('write_Goal_Position')==4 and all(row['hardware_verified'] is False for row in rows)
    assert all(row['pre_measured_model_rad'] is not row['applied_model_rad']for row in rows)
    assert lt[-1]=='port_close'and ft[-1]=='port_close'

def test_real_full_axis_loop_is_blocked_before_connection(tmp_path):
    leader,_,lt=make(tmp_path,'leader');follower,_,ft=make(tmp_path,'follower');follower.read_only=True
    with pytest.raises(DeviceError,match='ARM_MOTION_NOT_APPROVED'):teleoperation.collect(leader,follower,model_bounds={},frames=1,commands=lambda:())
    assert lt==[]and ft==[]

def fake_teleoperation_plan(tmp_path):
    follower, follower_precision = fake_device_inputs(tmp_path, 'follower')
    leader, leader_precision = fake_device_inputs(tmp_path, 'leader')
    path = tmp_path / 'teleop.yaml'
    path.write_text(yaml.safe_dump({
        'schema_version': 1,
        'stage': 'teleoperation',
        'inputs': {
            'device_profile': follower, 'calibration_profile': follower_precision,
            'leader_device_profile': leader, 'leader_calibration_profile': leader_precision,
        },
        'execution': {'mode': 'fake_all', 'max_frames': 3},
        'output': {'directory': str(tmp_path / 'native')},
    }))
    return prepare_recipe(read_recipe(path))


def test_native_fake_teleoperation_roundtrip_never_constructs_serial_port(tmp_path,monkeypatch):
    from robot_learning_workbench.data.native import load_catalog,read_array
    from lerobot.motors.feetech.feetech import FeetechMotorsBus
    monkeypatch.setattr(FeetechMotorsBus,'__init__',lambda *a,**kw:pytest.fail('Fake must not construct a serial bus'))
    result=teleoperation.run(fake_teleoperation_plan(tmp_path),events=lambda _:None,commands=lambda:())
    assert result.status=='completed'
    catalog=load_catalog(tmp_path/'native');assert len(catalog.episodes)==1 and catalog.execution['engine']=='fake'
    q=read_array(catalog.episodes[0],'joint_targets');assert q.shape==(3,6)

def test_cancelled_fake_recording_never_publishes_partial_episode(tmp_path):
    from robot_learning_workbench.data.native import load_catalog,history
    calls=[]
    def commands():
        calls.append(1)
        return ({'kind':'cancel','command_id':'cancel'},)if len(calls)==2 else ()
    result=teleoperation.run(fake_teleoperation_plan(tmp_path),events=lambda _:None,commands=commands)
    catalog=load_catalog(tmp_path/'native')
    assert result.status=='cancelled' and len(catalog.episodes)==0
    assert history(tmp_path/'native')[0]['status']=='cancelled'

def test_full_fake_policy_loop_preserves_action_queue_reset_and_applied_readback(tmp_path):
    from types import SimpleNamespace as NS
    import torch
    f,_,trace=make(tmp_path);calls=[]
    class Policy:
        def reset(self):calls.append('reset');self.i=0
        def select_action(self,batch):
            calls.append('select');self.i+=1
            # Model-radian q at motor-neutral mapping, within the approved range.
            return torch.tensor([[sum(f.precision_mapper.command_limits({n:e['limits']for n,e in f.profile['joints'].items()})[n])/2 for n in f.profile['joints']]])
    p=Policy();bounds={n:e['limits']for n,e in f.profile['joints'].items()}
    rgb={n:np.zeros((480,640,3),np.uint8)for n in ('side','wrist')}
    from robot_learning_workbench.robot.calibration import JOINTS
    rows,cancelled=teleoperation.collect_policy(p,lambda b:b,lambda a:a,follower=f,contract={'joint_order':JOINTS},model_bounds=bounds,images=rgb,frames=3,commands=lambda:())
    assert calls==['reset','select','select','select','reset'] and not cancelled
    assert len(rows)==3 and trace.count('write_Goal_Position')==4
    assert all(row['hardware_verified'] is False and len(row['applied_model_rad'])==6 for row in rows)

# Names used by fixtures imported from the original sections.
controller = supervised_session_controller
supervised_stop_tracking_policy_measure = policy_measure


def test_fresh_tick_replaces_one_stale_sample_before_write(tmp_path, monkeypatch):
    control, leader, follower, _, trace, _ = supervised_session_controller(tmp_path)
    try:
        control.start(command_id='start')
        move_leader_pan(leader, .10)
        read = control.feedback
        calls = []
        def delayed_once():
            sample, interval, q = read()
            if not calls:
                interval['end']['monotonic_ns'] -= 120_000_000
            calls.append(trace.count('write_Goal_Position'))
            return sample, interval, q
        monkeypatch.setattr(control, 'feedback', delayed_once)
        control.tick()
        assert calls == [1, 1] and trace.count('write_Goal_Position') == 2
        assert control.last_attempt['retried'] and control.active
    finally:
        control.stop()
        leader.close()
        follower.close()


def test_view_loss_stops_unrecorded_control_without_more_writes(tmp_path):
    control, leader, follower, _, trace, _ = supervised_session_controller(tmp_path)
    visible = threading.Event()
    visible.set()
    def nearest(**kwargs):
        return {'read_end': {'monotonic_ns': time.monotonic_ns()}} if visible.is_set() else None
    loop = TeleoperationLoop(control, record=False, cameras={'side': SimpleNamespace(nearest=nearest)})
    try:
        loop.start('explicit')
        visible.clear()
        loop.thread.join(1.)
        assert not loop.thread.is_alive() and not control.active
        assert '시야 미확인' in loop.error and not loop.rows and trace.count('write_Goal_Position') == 2
    finally:
        loop.stop()
        leader.close()
        follower.close()


# Single request covering a fixed move and the handoff to following.
@pytest.fixture
def alignment_rig(tmp_path, monkeypatch, request):
    from robot_learning_workbench.robot.supervised import Teleoperation
    now = [10_000_000_000]
    monkeypatch.setattr(time, 'monotonic_ns', lambda: now[0])
    leader, follower, lt, ft, registers = devices(tmp_path)
    bounds = {n: e['limits'] for n, e in follower.profile['joints'].items()}
    source = getattr(request, 'param', 'memory')
    plan = None
    if source == 'hardware':
        plan = installed_plan(dict(leader=leader, follower=follower), tmp_path, monkeypatch)
    c = Teleoperation(leader, follower, model_bounds=bounds, session_id='test', device_source=source, plan=plan)
    c.heartbeat(now[0])
    try:
        yield c, now, lt, ft, registers
    finally:
        c.stop()
        leader.close()
        follower.close()


def request_alignment(c, **degrees):
    for joint, angle in degrees.items():
        c.leader.bus.present[joint] = c.leader.precision_mapper.joint_goal_raw(joint, np.radians(angle))
    return c.preview(c.feedback()[2])


def press_alignment(c, offer):
    payload = ticket(offer)
    c.start(command_id='align', request=payload)
    assert not c.active and c.motion and c.follower.bus.goal == c.follower.bus.present
    return payload


def advance_alignment(c, now, *, follow=True, step=33_333_333):
    now[0] += step
    if follow:
        c.follower.bus.present = dict(c.follower.bus.goal)
    c.heartbeat(now[0])
    return c.tick()


@pytest.mark.parametrize('angles', [dict(shoulder_pan=60), dict(gripper=40),
                                    dict(shoulder_pan=60, wrist_flex=-35, gripper=30)])
@pytest.mark.parametrize('alignment_rig', ['memory','hardware'], indirect=True)
def test_alignment_measured_handoff_and_follow(alignment_rig, angles):
    c, now, lt, ft, _ = alignment_rig
    offer = request_alignment(c, **angles)
    assert offer['action']=='move' and not any(item.startswith('write_') for item in lt+ft), offer
    press_alignment(c, offer)
    initial = c.last_goal_rad.copy()
    final = np.asarray(c.last_activation['state']['initial_target_rad'])
    previous, speed = initial, np.zeros(6)
    for i in range(480):
        dt = 130_000_000 if i == 99 else 33_333_333
        assert advance_alignment(c, now, step=dt) is None and c.sequence==0
        velocity = (c.last_goal_rad-previous)*1e9/dt
        assert np.all(abs(velocity)<=c.path.velocity)
        assert np.all(abs(velocity-speed)*1e9/dt<=c.path.acceleration)
        previous, speed = c.last_goal_rad, velocity
        if i == 0:
            assert max(abs(c.last_goal_rad - initial)) < .01
        if c.active:
            break
    assert c.active and not c.motion and not c.offer
    np.testing.assert_array_equal(c.last_goal_rad, final)
    np.testing.assert_array_equal(c.last_feedback['q_measured'], final)
    move_leader_pan(c.leader, -.1)
    assert c.active and not c.motion and c.sequence==0
    assert advance_alignment(c,now)['command_sent'] and c.sequence==1
    assert .04 < abs(c.last_goal_rad[0]-final[0]) <= c.max_joint_delta_rad


@pytest.mark.parametrize('start,requested,expected,align', [(0, 150, 133.89, True),
                                                            (120, 150, 133.89, False),
                                                            (0, -140, -77.63, True)])
@pytest.mark.parametrize('source', ['memory','hardware'])
def test_alignment_wrist_uses_same_reachable_goal(alignment_rig, tmp_path, request, start, requested, expected,
                                                 align, source, monkeypatch):
    import hashlib
    from robot_learning_workbench.robot.devices import offline_motor_tables
    from robot_learning_workbench.robot.sdk_calibration import _profile
    from authoring_fixture import CURRENT

    c, now, _, _, _ = alignment_rig
    # Use the measured motor interval itself, keeping the wider URDF limits.
    records = {n: dict(id=i+1, drive_mode=0, homing_offset=0, range_min=500, range_max=3600)
               for i, n in enumerate(JOINTS)}
    records['wrist_roll'].update(range_min=1164, range_max=3570)
    calibration = tmp_path/'test-wrist.json'
    data = json.dumps(records).encode()
    calibration.write_bytes(data)
    spec = dict(role='follower', sdk=dict(id='test', port=str(tmp_path/'wrist-port')),
                calibration_path=str(calibration), usb_identity={})
    profile = _profile(spec, offline_motor_tables(spec['sdk']['port'], data), records, CURRENT,
                       hashlib.sha256(data).hexdigest())
    pose = dict.fromkeys(JOINTS, 0.)
    pose['wrist_roll'] = np.radians(start)
    c.follower = teleoperation.fake_device(spec, profile, initial_model_q=pose)
    c.follower.read_only = True
    c.follower.connect()
    request.addfinalizer(c.follower.close)
    if source == 'hardware':
        from robot_learning_workbench.robot.supervised import Teleoperation
        pair = dict(leader=c.leader, follower=c.follower)
        plan = installed_plan(pair, tmp_path, monkeypatch)
        c = Teleoperation(**pair, model_bounds=c.bounds, session_id='wrist', plan=plan, device_source=source)
        c.heartbeat(now[0])
        request.addfinalizer(c.stop)
    c.leader.bus.present['wrist_roll'] = c.leader.precision_mapper.joint_goal_raw('wrist_roll', np.radians(requested))
    if align:
        offer = request_alignment(c)
        assert offer['action']=='move'
        c.start(command_id='align', request=ticket(offer))
        assert np.degrees(c.last_activation['state']['requested_model_rad']['wrist_roll']) == pytest.approx(requested, abs=.1)
        assert np.degrees(c.motion.end[4]) == pytest.approx(expected, abs=.1)
        for _ in range(690):
            advance_alignment(c, now, follow=False)
            if c.active:
                break
        assert c.active and c.motion is None
    else:
        c.start(command_id='near')
        for _ in range(9):
            c.tick()
    assert c.active and np.degrees(c.last_goal_rad[4]) == pytest.approx(expected, abs=.01)
    assert c.follower.bus.sync_read('Goal_Position')['wrist_roll'] == (3570 if requested > 0 else 1164)


@pytest.mark.parametrize('fault', ['hardware','collision','speed','missing','expired','future','foreign',
                                   'near','mapping','stop','reconnect'])
def test_alignment_approval_faults_are_write_free(alignment_rig, fault):
    from dataclasses import replace
    c, now, lt, ft, _ = alignment_rig
    if fault == 'hardware':
        c.path = None
    if fault == 'speed':
        c.path = replace(c.path, acceleration=(0.,) * 6)
    if fault == 'collision':
        c.path = replace(c.path, forbidden=(('table', [.4] + [-3]*5, [.5] + [3]*5),))
    offer = request_alignment(c, shoulder_pan=60)
    if fault in ('hardware', 'collision', 'speed'):
        assert offer['action']=='blocked' and offer['reason'] and 'request_id' not in offer
    else:
        approval = ticket(offer)
        if fault == 'expired':
            now[0] += 1_000_000_001
            c.heartbeat(now[0])
        if fault == 'future':
            approval['requested_ns']+=1
        if fault == 'missing':
            approval={}
        if fault == 'foreign':
            approval['request_id']='other'
        if fault == 'mapping':
            c.leader.precision_mapper.profile['role'] = 'wrong'
        if fault == 'stop':
            c.stop()
        if fault == 'reconnect':
            c.session_id = 'new-session'
        if fault == 'near':
            move_leader_pan(c.leader, -1.)
            c.start(command_id='changed', request=approval)
            assert c.offer['action']=='follow' and c.offer['request_id']!=offer['request_id']
        else:
            with pytest.raises((ValueError, DeviceError)):
                c.start(command_id='late', request=approval)
    assert not c.active and not c.motion and not any(op.startswith('write_') for op in lt + ft)


@pytest.mark.parametrize('fault', ['path_exit', 'stalled', 'cancel', 'late', 'camera', 'heartbeat', 'torque',
                                   'raw', 'leader_raw', 'unknown_send', 'unconfirmed_stop', 'wait_camera', 'wait_torque', 'wait_feedback', 'wait_goal', 'timeout'])
def test_alignment_interruption_and_stop(alignment_rig, fault, record_property):
    c, now, _, ft, registers = alignment_rig
    offer = request_alignment(c, shoulder_pan=60)
    approval = press_alignment(c, offer)
    for _ in range(38):
        advance_alignment(c, now)
    if fault.startswith('wait_'):
        while c.motion.stable_since is None or now[0]+33_333_333-c.motion.stable_since < c.path.settle_ns:
            advance_alignment(c, now)
        now[0] += 33_333_333
        assert not c.active
    before = ft.count('write_Goal_Position')
    if fault == 'path_exit':
        c.follower.bus.present['elbow_flex']+=2
    elif fault == 'wait_goal':
        c.follower.bus.goal['shoulder_pan']-=1
    elif fault == 'wait_feedback':
        c.follower.bus.present['shoulder_pan']-=40
    elif fault in ('camera','wait_camera'):
        c.check_view = lambda: (_ for _ in ()).throw(ValueError('view lost'))
    elif fault == 'heartbeat':
        c.last_heartbeat_ns -= 2_000_000_000
    elif fault in ('torque','wait_torque'):
        registers['Torque_Enable']['shoulder_pan'] = 0
    elif fault == 'raw':
        c.follower.bus.present['elbow_flex'] = c.follower.bus.calibration['elbow_flex'].range_max + 5
    elif fault == 'leader_raw':
        c.leader.bus.present['elbow_flex'] = c.leader.bus.calibration['elbow_flex'].range_max + 12
    elif fault == 'unknown_send':
        c.follower.bus.fault = 'send'
    elif fault == 'unconfirmed_stop':
        c.follower._torque_enabled_by_session.clear()
        c.follower.bus.fault = 'readback'
        c.cancelled=lambda:True
    elif fault == 'cancel':
        c.cancelled=lambda:True
    elif fault == 'late':
        now[0] += 201_000_000
    elif fault == 'timeout':
        c.motion.deadline = now[0] - 1
    with pytest.raises(DeviceError) as exc:
        if fault == 'stalled':
            for _ in range(40):
                advance_alignment(c, now, follow=False)
        elif fault == 'unknown_send':
            advance_alignment(c, now)
        else:
            c.tick()
    assert not c.active and not c.motion and c.offer is None
    if fault == 'leader_raw':
        assert 'Leader 실측 범위' in str(exc.value) and 'margin=-12' in str(exc.value)
    if fault == 'unknown_send':
        assert exc.value.effect == 'unknown' and ft.count('write_Goal_Position') == before + 2
    elif fault != 'stalled':
        assert ft.count('write_Goal_Position') <= before + 1  # stop hold only
    if fault == 'unconfirmed_stop':
        assert c.follower.supervised_stop['state'] == 'unknown'
        with pytest.raises(ValueError, match='not verified'):
            c.start(command_id='restart')
    if fault == 'stalled':
        assert '정체' in str(exc.value) or 'tracking error' in str(exc.value)
    record_property('last_goal_rad', c.last_goal_rad[0])
    record_property('stop', c.follower.supervised_stop['state'])
    with pytest.raises((DeviceError, ValueError)):
        c.start(command_id='replay', request=approval)
    assert not c.active
    if fault == 'unconfirmed_stop':
        with pytest.raises(DeviceError, match='Stop hold Goal readback differs'):
            c.follower.close()


@pytest.mark.parametrize('new_gap',[False,True])
@pytest.mark.parametrize('alignment_rig', ['memory','hardware'], indirect=True)
def test_fixed_target_settles_short_and_checks_latest_leader(alignment_rig,new_gap):
    c, now, *_ = alignment_rig
    offer = request_alignment(c,shoulder_pan=55)
    move_leader_pan(c.leader,np.radians(5))
    press_alignment(c,offer)
    assert np.degrees(c.motion.end[0])==pytest.approx(60,abs=.15)
    move_leader_pan(c.leader,-1.25 if new_gap else -.1)
    stopped = c.follower.precision_mapper.joint_goal_raw('shoulder_pan',np.radians(59.6))
    final = c.motion.end.copy()
    for i in range(380):
        c.follower.bus.present = dict(c.follower.bus.goal)
        c.follower.bus.present['shoulder_pan'] = min(stopped, c.follower.bus.present['shoulder_pan'])
        c.follower.bus.present['elbow_flex'] += i % 2
        try:
            advance_alignment(c, now, follow=False, step=4_000_000 if i==252 else 33_333_333)
        except DeviceError as error:
            assert new_gap and 'Leader 자세가 크게 변경' in str(error)
            break
        if c.active:
            break
    assert np.degrees(c.last_feedback['q_measured'][0])==pytest.approx(59.6,abs=.1)
    np.testing.assert_array_equal(c.last_goal_rad,final)
    assert not c.motion and not c.offer
    if new_gap:
        assert not c.active and c.follower.supervised_stop['state']=='held'
    else:
        assert c.active
        assert advance_alignment(c,now,follow=False)['command_sent']
        assert .04 < final[0]-c.last_goal_rad[0] <= c.max_joint_delta_rad


@pytest.mark.parametrize('supervised_worker', ['manual', 'capture', 'paired', 'installed_capture', 'installed_paired'],
                         indirect=True)
def test_alignment_session_handoff_excludes_motion(supervised_worker, monkeypatch, record_property):
    """Run the serial owner one turn at a time without sleeping on a fake clock."""
    from robot_learning_workbench.robot.capture import freeze_capture, read_feedback
    session, now, events, lt, ft, _ = supervised_worker
    loop, c = session.control, session.teleoperation
    physical = c.device_source == 'hardware'
    if physical:
        from robot_learning_workbench.robot.alignment import InstalledPath
        assert isinstance(c.path, InstalledPath), c.path_error
        assert c.leader._sdk_bus and c.follower.usb_identity
    move_leader_pan(c.leader, np.pi/3 if physical else .45)
    loop.sample()
    assert c.offer['action'] == 'move', c.offer
    approval=click(session,'move')
    session.emit()
    assert session.state=='OBSERVING' and c.offer['action']=='move'
    assert not any(op.startswith('write_') for op in lt + ft)
    turn, done = threading.Event(), threading.Event()
    def wait(seconds):
        done.set()
        while not loop.stopped.is_set():
            if turn.wait(.01):
                turn.clear()
                break
    monkeypatch.setattr(loop.stopped, 'wait', wait)
    def step():
        now[0] += 33_333_333
        c.follower.bus.present = dict(c.follower.bus.goal)
        session.dispatch([ui_heartbeat()])
        done.clear()
        turn.set()
        assert done.wait(2), loop.error
    if not isinstance(session, RealSimSession) and not session.manual:
        session.record_enabled = loop.record = True
        loop.rows = type(loop.rows)()
    session.dispatch([approval, ui_heartbeat()])
    assert done.wait(2) and session.state == 'ALIGNING'
    progress = [e['payload']['progress'] for e in events if e['kind'] == 'status'][-1]
    assert not progress['teleop_active'] and not progress['capture_request_allowed']
    p2 = dict(kind='p2_start', command_id='early-p2', payload={})
    if isinstance(session, RealSimSession):
        session.dispatch([p2])
        assert not session.recording
        assert [e['payload']['status'] for e in events if e['kind']=='command_ack'][-1]=='rejected'
    snapshot = dict(kind='session_snapshot', command_id='early',payload=dict(requested_ns=now[0]))
    session.dispatch([dict(approval,command_id='replay'), snapshot, ui_heartbeat()])
    assert [e['payload']['status'] for e in events if e['kind']=='command_ack'][-2:] == ['rejected','rejected']
    if isinstance(session, HardwareSession):
        assert not session.capture_queue.jobs
    owner=loop.thread
    motion = c.motion
    goals = [c.last_goal_rad.copy()]
    assert np.array_equal(goals[0], motion.start)
    for _ in range(380):
        step()
        goals.append(c.last_goal_rad.copy())
        assert not loop.rows and not c.sequence
        if c.active:
            break
    assert c.motion is None and not c.offer
    dt = 33_333_333/1e9
    steps = np.diff(goals, axis=0)
    speed = steps/dt
    acceleration = np.diff(speed, axis=0)/dt
    assert np.all(abs(steps) <= .05) and np.all(abs(speed) <= c.path.velocity)
    assert np.all(abs(acceleration) <= c.path.acceleration)
    assert np.array_equal(goals[-1], motion.end) and not np.any(steps[-1])
    assert c.alignment_end_ns-motion.stable_since >= c.path.settle_ns
    assert c.consumed == {'move'}
    record_property('motion',json.dumps(dict(seconds=len(steps)*dt, settle_s=(c.alignment_end_ns-motion.stable_since)/1e9,
        first_step=abs(steps[0]).max(), max_step=abs(steps).max(), max_speed=abs(speed).max(),
        max_acceleration=abs(acceleration).max(), transition_step=abs(steps[-1]).max())))
    assert c.active and owner is loop.thread and not loop.rows
    session.emit()
    assert session.state == 'TELEOP_ACTIVE'
    snapshot['payload']['requested_ns'] = c.alignment_end_ns
    with pytest.raises(ValueError,match='전환 구간'):
        freeze_capture(session,snapshot,{})
    move_leader_pan(c.leader, -.12)
    step()
    assert .04 < motion.end[0] - c.last_goal_rad[0] <= .05
    record_property('follow_step', motion.end[0] - c.last_goal_rad[0])
    read_feedback(c.follower, loop, session.history, getattr(session,'stability',None))
    assert len(session.history) == 1 and session.history[0]['timestamp_ns'] > c.alignment_end_ns
    if getattr(session, 'record_enabled', False):
        assert hasattr(session, 'recorder')
        session.record_control()
        assert session.recorder.pending['sequence']==1 and not session.recorder.rows
        step()
        session.record_control()
        assert session.recorder.rows[0]['sequence']==1 and session.recorder.pending['sequence']==2
    rows, error = loop.drain()
    assert not error and len(rows) == int(isinstance(session, RealSimSession))
    if rows:
        assert rows[0]['sequence'] == 1 and rows[0]['timestamp_ns'] > c.alignment_end_ns
        assert not session.recording
        # The operator can now start P2 separately. Substitute the storage worker.
        recording = SimpleNamespace(progress=lambda: {}, finish=lambda *args: None,
                                    worker=SimpleNamespace(join=lambda: None))
        monkeypatch.setattr('robot_learning_workbench.robot.p2_video.TeleopRecording',lambda *a,**k: recording)
        session.renderer = SimpleNamespace(correction_enabled=False, last_live={'id':'frame'}, close=lambda: None)
        session.dispatch([dict(p2, command_id='record')])
        assert session.recording is recording and c.active
    session.dispatch([dict(kind='teleop_stop',command_id='stop',payload={})])
    assert session.state == 'OBSERVING' and loop.stop_result['state'] == 'held'


def test_operator_selects_and_clears_checked_installation_on_measured_follower(tmp_path,monkeypatch):
    from shutil import copytree
    from authoring_fixture import measured_pair, CURRENT
    from scene_contract.calibration_set import read_set
    from robot_learning_workbench.ui.operations import execute
    from real2sim_builder.files import read
    from robot_learning_workbench.data.io_primitives import file_sha256
    from real2sim_builder.project import Project

    model = copytree(CURRENT.parent,tmp_path/'model')/CURRENT.name
    config = measured_pair(tmp_path,monkeypatch,model=model)
    measured = read_set(config)
    role = measured['roles']['follower']
    master = Path(measured['path'])
    initial = master.read_bytes()
    pair = dict(follower=SimpleNamespace(bus=SimpleNamespace(port='/memory/follower'),
                                        precision_mapper=PrecisionMapper(role['profile'])))
    setup = SimpleNamespace(resolved_inputs={'robot_model':dict(path=model)},effective_settings={'execution':{}})
    installed_plan(pair,tmp_path,monkeypatch,plan=setup,follower_usb_identity=role['device']['usb_identity'])
    path = tmp_path/'teleop-alignment.json'

    def choose(**kw):
        return execute(dict(operation='set_alignment',arguments=dict(workspace=str(tmp_path),
                           configuration=str(config),**kw)))
    args = dict(path=str(path),approved_content=file_sha256(path))
    path.write_bytes(path.read_bytes()+b' ')
    with pytest.raises(ValueError,match='지문'):
        choose(**args)
    assert 'teleop_alignment' not in read(config)
    args['approved_content'] = file_sha256(path)
    choose(**args)
    recipe = read(config)
    assert recipe.pop('teleop_alignment')['approved_content']==args['approved_content']
    recipe.pop('calibration_set')
    recipe['inputs'] = {k:str((config.parent/v).resolve()) for k,v in recipe['inputs'].items()}
    recipe['inputs']['project'] = str(Project.create(tmp_path/'scenes','Fixture').root)
    recipe['output']['directory'] = str(tmp_path/'recording')
    run = tmp_path/'session.yaml'
    run.write_text(yaml.safe_dump(recipe))
    plan = prepare_recipe(read_recipe(run))
    assert Path(plan.resolved_inputs['teleop_alignment']['path']).resolve()==path
    from robot_learning_workbench.robot.alignment import InstalledPath
    active = InstalledPath(plan,SimpleNamespace(profile=role['profile'],usb_identity=role['device']['usb_identity'],
                                               precision_mapper=PrecisionMapper(role['profile'])))
    active.verify()
    choose()
    with pytest.raises(ValueError,match='해제'):
        active.verify()
    assert 'teleop_alignment' not in prepare_recipe(read_recipe(run)).resolved_inputs
    assert master.read_bytes()==initial


@pytest.mark.parametrize('paired', [False, True])
def test_installed_recipe_pins_evidence_and_connect_is_passive(tmp_path, monkeypatch, paired):
    from robot_learning_workbench.robot import real_sim, session, session_devices
    if paired:
        recipe, _, data, config = configured_scene(tmp_path)
        for name in ('leader_device_profile', 'leader_calibration_profile'):
            data['inputs'][name] = config['inputs'][name]
    else:
        recipe, _, data = session_recipe(tmp_path)
        data['inputs']['source_robot_model'] = str(OLD)
    data['execution'] = {'device_source':'hardware'}
    recipe.write_text(yaml.safe_dump(data))
    assert 'teleop_alignment' not in prepare_recipe(read_recipe(recipe)).resolved_inputs
    previous = None
    for index in range(2):
        leader, follower, lt, ft, _ = devices(tmp_path, data['inputs'] if paired else None)
        pair = dict(leader=leader, follower=follower)
        setup = SimpleNamespace(resolved_inputs={'robot_model': {'path': data['inputs']['robot_model']}},
                                effective_settings={'execution': {}})
        installed_plan(pair, tmp_path, monkeypatch, plan=setup)
        path = tmp_path/'teleop-alignment.json'
        plan = prepare_recipe(read_recipe(recipe))
        # The legacy filename alone never grants authority. Bind explicitly.
        assert 'teleop_alignment' not in plan.resolved_inputs
        from dataclasses import replace
        plan = replace(plan, resolved_inputs=dict(plan.resolved_inputs,
                       teleop_alignment=setup.resolved_inputs['teleop_alignment']))
        # Fake bus and camera boundary: never instantiate serial ports or renderer.
        for d in pair.values():
            monkeypatch.setattr(d, 'connect', lambda: None)  # already connected above
        monkeypatch.setattr(session_devices, 'create_observer', lambda spec, profile: pair[spec['role']])
        monkeypatch.setattr(session_devices, 'construct_cameras', lambda plan: {})
        monkeypatch.setattr(real_sim, 'RenderProcess', lambda *a: SimpleNamespace(close=lambda: None))
        if not paired:
            monkeypatch.setattr(session, 'start_snapshot_writer', lambda writer: writer)
        chosen, cameras, bounds = construct(plan)
        assert chosen == pair
        worker = (RealSimSession(plan, chosen, cameras, bounds=bounds, events=lambda e: None) if paired else
                  HardwareSession(plan, chosen, cameras, bounds, events=lambda e: None))
        try:
            worker.connect()
            move_leader_pan(leader, .6)
            worker.control.sample()
            c = worker.teleoperation
            assert c.offer['action']=='move', c.offer
            if previous:
                c.heartbeat(time.monotonic_ns())
                with pytest.raises(ValueError, match='제안 변경'):
                    c.start(command_id='old', request=previous)
            previous = ticket(c.offer)
            assert not c.active and not c.motion and not any(op.startswith('write_') for op in lt+ft)
            path.write_bytes(path.read_bytes()+b' ')
            with pytest.raises(ValueError,match='설치 근거'):
                c.path.verify()
            worker.control.sample()
            assert c.offer['action']=='blocked'
        finally:
            worker.close()


@pytest.mark.parametrize('fault', ['missing', 'expired', 'identity', 'model', 'mesh', 'empty', 'rating',
                                   'table', 'gripper', 'middle', 'self', 'memory'])
def test_installed_sweep_blocks_unsafe_or_unknown_before_writes(alignment_rig, tmp_path, monkeypatch, fault):
    from authoring_fixture import CURRENT
    from robot_learning_workbench.robot.supervised import Teleoperation
    from real2sim_builder.calibration.geometry import compile_link_transforms
    c, now, lt, ft, _ = alignment_rig
    pair = dict(leader=c.leader, follower=c.follower)
    changes = {'expired':dict(valid_until_unix_s=1), 'identity':dict(mapping_identity='bad'),
               'model':dict(urdf_sha256='bad'), 'mesh':dict(mesh_sha256={}), 'empty':dict(obstacles_m=[]),
               'rating':dict(acceleration_rad_s2=[0]*6), 'table':dict(table_z_m=2),
               'gripper':dict(adjacent_clearance_rad=[[-3,3]]*5+[[1.5,1.6]])}.get(fault,{})
    if fault == 'self':
        changes.update(tool_envelope_m=[[-.7]*3, [.7]*3], table_z_m=-3,
                       obstacles_m=[[[3,3,3],[4,4,4]]])
    if fault == 'middle':
        # Put a small obstacle only at the exact mid-sweep gripper.
        point = compile_link_transforms(CURRENT)(dict.fromkeys(JOINTS,0.))['gripper'][:3,3]
        changes['obstacles_m'] = [[(point-.003).tolist(), (point+.003).tolist()]]
    plan = installed_plan(pair, tmp_path, monkeypatch, **changes)
    if fault == 'missing':
        del plan.resolved_inputs['teleop_alignment']
    ctl = Teleoperation(**pair, model_bounds=c.bounds, session_id='checked', plan=plan,
                        device_source='memory' if fault == 'memory' else 'hardware')
    if fault == 'middle':
        ctl.follower.bus.present['shoulder_pan'] = ctl.follower.precision_mapper.joint_goal_raw('shoulder_pan',-1.)
        start = ctl.feedback()[2]
        end = start.copy()
        end[0] = 1.
        ctl.path.check(start,start)
        ctl.path.check(end,end)
        with pytest.raises(ValueError,match='장애물'):
            ctl.path.check(start,end)
    offer = request_alignment(ctl, shoulder_pan=60)
    assert offer['action']=='blocked' and offer['reason'] and not offer.get('request_id')
    assert not any(s.startswith('write_') for s in lt+ft)
    assert not ctl.active and not ctl.motion
    if fault == 'self':
        assert '자체 충돌' in offer['reason']
    if fault == 'missing':
        assert request_alignment(ctl, shoulder_pan=4)['action']=='follow'


@pytest.mark.parametrize('gap', [.10, .348, .352])
def test_installed_near_boundary_and_initial_hold(alignment_rig, tmp_path, monkeypatch, gap):
    from robot_learning_workbench.robot.supervised import Teleoperation
    c, now, _, _, _ = alignment_rig
    pair = dict(leader=c.leader, follower=c.follower)
    plan = installed_plan(pair, tmp_path, monkeypatch)
    ctl = Teleoperation(**pair, model_bounds=c.bounds, session_id='checked', plan=plan, device_source='hardware')
    ctl.heartbeat(now[0])
    assert not ctl._far(np.zeros(6), np.full(6,.35))
    offer = request_alignment(ctl, shoulder_pan=np.degrees(gap))
    assert offer['action'] == ('move' if gap > .35 else 'follow')
    ctl.start(command_id='once', request=ticket(offer))
    assert ctl.follower.bus.goal == ctl.follower.bus.present and ctl.active == (gap <= .35)
    first = ctl.last_goal_rad.copy()
    advance_alignment(ctl, now)
    assert max(abs(ctl.last_goal_rad-first)) <= .05
    ctl.stop()


@pytest.mark.parametrize('alignment_rig', ['hardware'], indirect=True)
@pytest.mark.parametrize('fault', ['cancel', 'disconnect', 'installation_change', 'stalled', 'unconfirmed_stop'])
def test_installed_loss_cannot_enter_following(alignment_rig, tmp_path, monkeypatch, fault):
    c, now, _, ft, _ = alignment_rig
    request = press_alignment(c, request_alignment(c, shoulder_pan=60))
    for _ in range(70):
        advance_alignment(c, now)
    if fault in ('cancel', 'unconfirmed_stop'):
        # Stop arrives at the last hardware recheck, after settling.
        check = c.leader._check_identity
        def cancel(*, hardware=False):
            check(hardware=hardware)
            if hardware and c.motion and c.motion.settled:
                c.cancelled = lambda: True
                if fault == 'unconfirmed_stop':
                    c.follower._torque_enabled_by_session.clear()
                    c.follower.bus.fault = 'readback'
        monkeypatch.setattr(c.leader,'_check_identity',cancel)
    elif fault == 'installation_change':
        (tmp_path/'teleop-alignment.json').write_text('{}')
    elif fault == 'disconnect':
        c.leader.bus.is_connected = False
    with pytest.raises(DeviceError) as failure:
        for i in range(340):
            if fault == 'stalled':
                c.follower.bus.present['shoulder_pan'] += 1 if i % 2 else -1
            advance_alignment(c, now, follow=fault!='stalled')
            assert not c.active
    assert not c.active and not c.motion and c.sequence==0
    if fault in ('cancel', 'unconfirmed_stop'):
        assert c.cancelled()
    if fault == 'installation_change':
        assert '설치 근거' in str(failure.value)
    if fault == 'unconfirmed_stop':
        assert c.follower.supervised_stop['state']=='unknown'
        with pytest.raises(DeviceError, match='Stop hold Goal readback differs'):
            c.follower.close()
    with pytest.raises((ValueError, DeviceError)):
        c.start(command_id='late',request=request)


def test_near_preview_and_delayed_command_cannot_authorize_a_large_move(supervised_worker):
    session,now,events,lt,ft,_=supervised_worker
    c=session.teleoperation
    start=click(session)
    assert c.offer['action']=='follow'
    move_leader_pan(c.leader,.6)
    session.dispatch([ui_heartbeat(),start])
    assert session.state=='OBSERVING' and c.offer['action']=='move'
    assert not c.motion and not c.active and not any(x.startswith('write_') for x in lt+ft)
    delayed=click(session,'delayed')
    now[0]+=1_000_000_001
    session.dispatch([ui_heartbeat(),delayed])
    assert [e['payload']['status'] for e in events if e['kind']=='command_ack'][-1]=='rejected'
    assert not c.motion and not c.active and not any(x.startswith('write_') for x in lt+ft)


def test_alignment_stop_preempts_approval_and_delayed_replay(supervised_worker):
    session, now, events, lt, ft, _ = supervised_worker
    c = session.teleoperation
    move_leader_pan(c.leader, .65)
    approve=click(session,'press')
    pulse=ui_heartbeat()
    session.dispatch([approve, pulse, dict(kind='teleop_stop', command_id='stop', payload={})])
    session.dispatch([dict(approve,command_id='late'),pulse])
    assert session.state == 'OBSERVING' and not c.motion and not c.active
    assert not any(op.startswith('write_') for op in lt + ft)
    assert [e['payload']['status'] for e in events if e['kind']=='command_ack'][-3:] == [
        'completed','rejected','rejected']


@pytest.mark.parametrize('stage', ['capture_session','paired_session'])
def test_teleop_ipc_needs_a_fresh_offer_separate_from_heartbeat(tmp_path, monkeypatch, stage):
    from robot_learning_workbench import ipc, run
    root = tmp_path/'worker'
    root.mkdir()
    ipc._atomic(root/'run.json', dict(request_id='req',stage=stage,status='running',phase='running'))
    handle = run.RunHandle(root.name,'req',root)
    state = dict(seq=0, seen_commands=set(), command_seq=0, context={})
    command = dict(command_id='press',kind='teleop_start',payload=dict(request_id='ticket',requested_ns=time.monotonic_ns()))
    for extra in (dict(workspace_clear=False), dict(target_rad=[0.]*6), dict(speed=1.)):
        with pytest.raises(ipc.RunError):
            run.send_command(handle, dict(command,payload={**command['payload'],**extra}))
    assert run.send_command(handle,command).status == 'queued'
    stamp = time.monotonic_ns()
    run.touch_session(handle,stamp)
    row, liveness = run._poll_commands(root,state,stage)
    assert row == command and liveness == ui_heartbeat(stamp)
    assert run.send_command(handle,command).status == 'accepted'
    run.touch_session(handle,stamp+1)
    heartbeat, = run._poll_commands(root,state,stage)
    assert heartbeat == ui_heartbeat(stamp+1)
    assert len(ipc.command_rows(root)) == 1


@pytest.mark.parametrize('change', ['after_hold','after_enable','during_send_guard','replaced_bus','replaced_mapper'])
def test_alignment_rechecks_approval_at_each_write(alignment_rig, monkeypatch, change):
    c, now, _, ft, registers = alignment_rig
    offer = request_alignment(c, shoulder_pan=60)
    original = c.follower.bus.sync_write
    def write(register, packet, **kwargs):
        original(register, packet, **kwargs)
        if ((register == 'Goal_Position' and change == 'after_hold')
                or (register == 'Torque_Enable' and any(packet.values()) and change == 'after_enable')):
            c.follower.bus.present['shoulder_pan']+=1
    monkeypatch.setattr(c.follower.bus, 'sync_write', write)
    if change in ('after_hold','after_enable'):
        with pytest.raises(DeviceError, match='승인 이후'):
            press_alignment(c, offer)
        assert all(registers['Torque_Enable'].values()) == (change=='after_enable')
    else:
        press_alignment(c, offer)
        monkeypatch.setattr(PrecisionMapper, 'metadata', lambda self: pytest.fail('Per-tick calibration serialization'))
        for _ in range(40):
            advance_alignment(c, now)
        if change == 'replaced_mapper':
            monkeypatch.setattr(c.leader, 'precision_mapper', copy.copy(c.leader.precision_mapper))
        elif change == 'replaced_bus':
            monkeypatch.setattr(c.leader, 'bus', copy.copy(c.leader.bus))
        else:
            read = c.follower.bus.sync_read
            def release(name, **kwargs):
                result = read(name, **kwargs)
                if name == 'Torque_Enable':
                    c.cancelled=lambda: True
                return result
            monkeypatch.setattr(c.follower.bus, 'sync_read', release)
        before = ft.count('write_Goal_Position')
        with pytest.raises(DeviceError):
            advance_alignment(c, now)
        assert ft.count('write_Goal_Position') == before + 1  # only the verified stop hold
    assert not c.active and not c.motion
    if change=='after_hold':
        # Feedback moved after Goal initialization. Never power on or write another goal.
        assert ft.count('write_Goal_Position')==1 and 'write_Torque_Enable' not in ft
        assert c.follower.supervised_stop['state']=='unpowered'
        assert c.follower.bus.goal==c.last_activation['state']['raw']
    else:
        assert c.follower.bus.goal == c.follower.bus.present


@pytest.mark.parametrize('alignment_rig', ['memory','hardware'], indirect=True)
def test_alignment_does_not_complete_on_a_near_but_unsettled_sample(alignment_rig):
    c, now, *_ = alignment_rig
    press_alignment(c, request_alignment(c, shoulder_pan=60))
    for _ in range(240):
        advance_alignment(c, now)
    assert not c.active
    for i in range(26):
        c.follower.bus.present = dict(c.follower.bus.goal)
        c.follower.bus.present['shoulder_pan'] -= 3 * (i % 2)  # under angle tolerance, still moving
        advance_alignment(c, now, follow=False)
    assert not c.active and not c.motion.settled
    for _ in range(25):
        advance_alignment(c, now)
        if c.active:
            break
    assert c.active and not c.motion


def test_alignment_recording_break_never_pairs_pre_and_post_motion():
    from robot_learning_workbench.robot.telemetry import Recorder
    recorder = Recorder.__new__(Recorder)
    recorder.rows = []
    recorder.saving = None
    recorder.pending = dict(sequence=1, measured_model_rad=[0.] * 6)
    assert recorder.end_segment()['sequence'] == 1
    recorder.append(dict(sequence=2, measured_model_rad=[.6] * 6))
    assert not recorder.rows
    recorder.append(dict(sequence=3, measured_model_rad=[.61] * 6))
    row, = recorder.rows
    assert row['sequence'] == 2 and row['post_measured_model_rad'] == [.61] * 6


def test_alignment_stall_inside_tracking_window(alignment_rig):
    c, now, *_ = alignment_rig
    press_alignment(c, request_alignment(c, shoulder_pan=60))
    for _ in range(205):
        advance_alignment(c, now)
    gap = c.motion.end[0] - c.motion.sample[0]
    assert c.path.settled_error < gap < c.max_tracking_error_rad
    with pytest.raises(DeviceError, match='추종 정체'):
        for _ in range(40):
            advance_alignment(c, now, follow=False)
    assert not c.active and c.follower.supervised_stop['state'] == 'held'
