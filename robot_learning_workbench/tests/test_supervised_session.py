"""No serial devices: approved command lifecycle over the existing SDK arithmetic double."""
import copy,time
from types import SimpleNamespace

import numpy as np
import pytest
from test_robot_lifecycle import make
from robot_learning_workbench.robot.calibration import JOINTS,PrecisionMapper,joint_angle,raw_from_native
from robot_learning_workbench.robot.devices import DeviceError


def devices(tmp_path):
    leader,ls,lt=make(tmp_path,'leader');follower,fs,ft=make(tmp_path,'follower')
    leader.read_only=True;follower.read_only=True;leader.connect();follower.connect()
    q=follower.precision_mapper.calibrated_to_urdf(follower.read()[0])
    native=leader.precision_mapper.urdf_to_calibrated(q)
    ls.bus.present={n:round(raw_from_native(native[n],leader.motor_specs[n]))for n in JOINTS}
    registers={'Torque_Enable':dict.fromkeys(JOINTS,0),'Operating_Mode':dict.fromkeys(JOINTS,0)}
    read=fs.bus.sync_read;write=fs.bus.sync_write
    fs.bus.sync_read=lambda name,**kw:dict(registers[name])if name in registers else read(name,**kw)
    def update(name,packet,**kw):
        if name in registers:ft.append('write_'+name);registers[name].update(packet)
        elif name == 'Goal_Position':write(name,{**fs.bus.goal,**packet},**kw)
        else:write(name,packet,**kw)
    fs.bus.sync_write=update
    return leader,follower,lt,ft,registers


def controller(tmp_path):
    from robot_learning_workbench.robot.supervised import Teleoperation
    l,f,lt,ft,registers=devices(tmp_path)
    control=Teleoperation(l,f,model_bounds={n:e['limits']for n,e in f.profile['joints'].items()},session_id='session')
    return control,l,f,lt,ft,registers


def move_leader_pan(leader, delta_rad):
    native, _ = leader.read()
    q = leader.precision_mapper.calibrated_to_urdf(native)
    q['shoulder_pan'] += delta_rad
    new_native = leader.precision_mapper.urdf_to_calibrated(q)
    leader.bus.present['shoulder_pan'] = round(
        raw_from_native(new_native['shoulder_pan'], leader.motor_specs['shoulder_pan']))


def test_start_rejects_large_leader_follower_gap_before_any_write(tmp_path):
    control, leader, follower, leader_trace, follower_trace, _ = controller(tmp_path)
    try:
        move_leader_pan(leader, .60)
        with pytest.raises(Exception, match='Initial Leader/Follower displacement'):
            control.start(command_id='start')
        assert not control.active
        assert not any(entry.startswith('write_') for entry in (*leader_trace, *follower_trace))
    finally:
        leader.close()
        follower.close()


def test_tick_limiter_caps_encoded_goals_from_feedback_and_previous_goal(tmp_path):
    control, leader, follower, _, trace, _ = controller(tmp_path)
    try:
        control.start(command_id='start')
        move_leader_pan(leader, .45)
        first = control.tick()
        assert trace.count('send') == 1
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
    control, leader, follower, leader_trace, follower_trace, _ = controller(tmp_path)
    try:
        device = leader if role == 'leader' else follower
        profile = copy.deepcopy(device.precision_mapper.profile)
        if fault == 'missing_joint':
            del profile['joints']['gripper']
        else:
            profile['joints']['shoulder_pan']['status'] = 'CALIBRATED_MANUAL'
        device.profile = profile
        device.precision_mapper = PrecisionMapper(profile)
        device._mapping_hash = device.precision_mapper.metadata()['sha256']
        assert len(control.feedback()[2]) == 6
        with pytest.raises(Exception, match='reviewed references for all six joints'):
            control.start(command_id='start')
        assert not control.active
        assert not any(entry.startswith('write_') for entry in (*leader_trace, *follower_trace))
    finally:
        leader.close()
        follower.close()


def test_observing_does_not_activate_and_start_command_is_one_use(tmp_path):
    c,l,f,lt,ft,_=controller(tmp_path)
    try:
        with pytest.raises(Exception,match='start command'):c.tick()
        assert not any(t.startswith('write_')or t=='send'for t in ft)
        with pytest.raises(ValueError,match='Explicit teleop_start'):c.start(command_id='')
        assert not any(t.startswith('write_')for t in ft)
        c.start(command_id='start');assert c.active and f.read_only
        with pytest.raises(Exception,match='consumed|active'):c.start(command_id='start')
        assert ft.count('write_Torque_Enable')==1 and 'configure'not in ft
        row=c.tick();assert len(row['measured_model_rad'])==6 and len(row['applied_model_rad'])==6
        before=len(ft);c.stop();f.close();assert 'send'not in ft[before:]and 'disable'not in ft
    finally:l.close();f.close()


@pytest.mark.parametrize('fault',['mode','missing_start','heartbeat','send'])
def test_unsafe_start_stale_session_or_unknown_send_blocks_further_commands(tmp_path,fault):
    c,l,f,lt,ft,registers=controller(tmp_path)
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
                sends=ft.count('send')
                with pytest.raises(Exception):c.tick()
                assert ft.count('send')==sends
    finally:l.close();f.close()


def test_changed_identity_or_mapping_cannot_start_motion(tmp_path):
    c,l,f,_,ft,_=controller(tmp_path)
    try:
        f.profile['identity']['id']='changed'
        with pytest.raises(Exception):c.start(command_id='start')
        assert not any(x.startswith('write_')for x in ft)
    finally:l.close();f.close()


def test_delayed_sdk_send_blocks_subsequent_goals_even_after_fresh_heartbeat(tmp_path,monkeypatch):
    c,l,f,lt,ft,_=controller(tmp_path)
    try:
        c.start(command_id='start');c.last_raw_goal={};real=f.device.send_action
        def slow(packet):time.sleep(.21);return real(packet)
        monkeypatch.setattr(f.device,'send_action',slow)
        with pytest.raises(Exception,match='deadline|delay'):c.tick()
        assert not c.active
        assert c.last_attempt['effect']=='unknown'and c.last_attempt['command_sent']=='unknown'and len(c.last_attempt['target_payload_rad'])==6
        c.heartbeat()
        with pytest.raises(Exception,match='start command'):c.tick()
        assert ft.count('send')==1
    finally:l.close();f.close()


def test_initial_unchanged_sdk_target_is_suppressed(tmp_path):
    c,l,f,lt,ft,_=controller(tmp_path)
    try:
        c.start(command_id='start');r=c.tick();assert r['duplicate_suppressed']and not r['command_sent']and 'send'not in ft
    finally:l.close();f.close()


def test_slow_torque_activation_never_proceeds_to_goal_commands(tmp_path,monkeypatch):
    c,l,f,lt,ft,_=controller(tmp_path)
    try:
        write=f.bus.sync_write
        def delayed(register,packet,**kwargs):
            result=write(register,packet,**kwargs)
            if register=='Torque_Enable':time.sleep(.21)
            return result
        monkeypatch.setattr(f.bus,'sync_write',delayed)
        with pytest.raises(Exception,match='deadline'):c.start(command_id='start')
        assert not c.active and 'send'not in ft
    finally:l.close();f.close()


def test_initial_feedback_outside_command_range_stays_observation(tmp_path,monkeypatch):
    c,l,f,lt,ft,_=controller(tmp_path)
    try:
        target,command,details,interval=c._target();bounds=np.array(details['bounds_rad']);q=target.copy();q[0]=bounds[0,1]+.001;target[0]=bounds[0,1]
        monkeypatch.setattr(c,'feedback',lambda:(None,interval,q));monkeypatch.setattr(c,'_target',lambda:(target,command,details,interval))
        state=c._start_state()
        assert state['measured_model_rad']==q.tolist()
        assert state['initial_target_rad']==target.tolist()
        assert not any(x.startswith('write_')for x in ft)
    finally:l.close();f.close()



def test_stale_feedback_reports_each_age_before_send(tmp_path, monkeypatch):
    control, leader, follower, _, trace, _ = controller(tmp_path)
    try:
        control.start(command_id='start')
        feedback = control.feedback
        def delayed_feedback():
            sample, interval, q = feedback()
            interval['end']['monotonic_ns'] -= 120_000_000
            return sample, interval, q
        monkeypatch.setattr(control, 'feedback', delayed_feedback)
        sends = trace.count('send')
        with pytest.raises(Exception, match=r'Stale feedback/Leader command .*Follower .*Leader .*100 ms'):
            control.tick()
        assert not control.active and trace.count('send') == sends
    finally:
        leader.close()
        follower.close()


def test_teleoperation_stop_holds_present_and_close_releases_only_torque_it_enabled(tmp_path):
    control, leader, follower, _, trace, registers = controller(tmp_path)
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
    control, leader, follower, _, _, registers = controller(tmp_path)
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
    control, leader, follower, _, _, registers = controller(tmp_path)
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


def policy_measure(follower, pan_rad=None):
    if pan_rad is not None:
        native, _ = follower.read()
        q = follower.precision_mapper.calibrated_to_urdf(native)
        q['shoulder_pan'] = pan_rad
        native = follower.precision_mapper.urdf_to_calibrated(q)
        follower.bus.present['shoulder_pan'] = round(
            raw_from_native(native['shoulder_pan'], follower.motor_specs['shoulder_pan']))
    native, _ = follower.read()
    q = follower.precision_mapper.calibrated_to_observation(native, raw=follower.last_raw)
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
