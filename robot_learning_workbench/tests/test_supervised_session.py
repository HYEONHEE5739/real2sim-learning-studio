"""No serial devices: approved command lifecycle over the existing SDK arithmetic double."""
import copy,time
import numpy as np
import pytest
from test_robot_lifecycle import make
from robot_learning_workbench.robot.calibration import JOINTS,PrecisionMapper,joint_angle,raw_from_native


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
