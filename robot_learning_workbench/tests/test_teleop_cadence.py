"""Camera/render/storage waits must not suspend the motor control cadence."""
import time,yaml
from test_capture_session_protocol import session_recipe
from test_precision_calibration import OLD
from robot_learning_workbench.recipe import read_recipe,prepare_recipe
from robot_learning_workbench.robot.session_devices import construct
from robot_learning_workbench.robot.session import HardwareSession
from robot_learning_workbench.robot.calibration import JOINTS,raw_from_native


def test_capture_observation_delay_does_not_suspend_approved_leader_control(tmp_path):
    path,_,data=session_recipe(tmp_path);data['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(data));plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);s=HardwareSession(plan,devices,cameras,bounds,events=lambda e:None)
    try:
        s.connect();s.command({'kind':'teleop_start','command_id':'start','payload':{}});assert s.teleoperation.active
        follower=devices['follower'];native,_=follower.read();before=follower.precision_mapper.calibrated_to_urdf(native);target=before.copy();target['shoulder_pan']+=.03
        leader=devices['leader'];native=leader.precision_mapper.urdf_to_calibrated(target);raw={n:round(raw_from_native(native[n],leader.motor_specs[n]))for n in JOINTS};read=leader.bus.sync_read
        leader.bus.sync_read=lambda name,**kw:raw.copy()if name=='Present_Position'else read(name,**kw)
        # No Session.observe calls while Camera/Pair/preview publication is busy.
        time.sleep(.28)
        measured,_=follower.read();after=follower.precision_mapper.calibrated_to_urdf(measured)
        assert after['shoulder_pan']-before['shoulder_pan']>.02,'Leader control stalled behind the observation loop'
        assert s.teleoperation.active and s.teleoperation.sequence>=3
        s.command({'kind':'teleop_stop','command_id':'stop','payload':{}});count=s.teleoperation.sequence;time.sleep(.08);assert s.teleoperation.sequence==count
    finally:s.close()


def test_stop_during_leader_read_blocks_goal_before_transmission(tmp_path):
    import threading
    from test_supervised_session import controller
    from robot_learning_workbench.robot.teleop_loop import TeleoperationLoop
    c,l,f,_,trace,_=controller(tmp_path);loop=TeleoperationLoop(c);entered=threading.Event();release=threading.Event();read=l.read
    def blocked():
        if threading.current_thread().name=='leader-follower-control':entered.set();assert release.wait(1)
        return read()
    l.read=blocked
    try:
        loop.start('start');assert entered.wait(1)
        loop.stopped.set();release.set();loop.stop()
        assert not c.active and 'send'not in trace
    finally:release.set();loop.stop();l.close();f.close()


def test_undrained_command_record_queue_stops_without_silent_loss(tmp_path):
    from test_supervised_session import controller
    from robot_learning_workbench.robot.teleop_loop import TeleoperationLoop
    c,l,f,_,trace,_=controller(tmp_path);loop=TeleoperationLoop(c)
    try:
        loop.rows.extend([{'preserved':True}for _ in range(300)]);loop.start('start')
        deadline=time.monotonic()+1
        while loop.thread.is_alive():time.sleep(.01);assert time.monotonic()<deadline
        from types import SimpleNamespace
        rows=[];error=loop.record_to(SimpleNamespace(append=rows.append));assert len(rows)==300 and 'queue full'in error and not c.active and 'send'not in trace
    finally:loop.stop();l.close();f.close()


import pytest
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

        def start(self,*,command_id):pass

        def tick(self):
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
    from test_supervised_session import controller

    control,leader,follower,*_=controller(tmp_path)
    try:
        latest=control.last_heartbeat_ns+10
        control.heartbeat(latest);control.heartbeat(latest-1)
        assert control.last_heartbeat_ns==latest
    finally:leader.close();follower.close()


def test_active_tick_keeps_one_fresh_identity_check_per_device(tmp_path, monkeypatch):
    from pathlib import Path
    from test_supervised_session import controller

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
    from test_supervised_session import controller
    from robot_learning_workbench.robot.devices import DeviceError

    control, leader, follower, _, trace, _ = controller(tmp_path)
    try:
        control.start(command_id='verified')
        path = follower.calibration_path
        start = path.stat()
        data = path.read_bytes()
        path.write_bytes((b' ' if data[0] != ord(' ') else b'!') + data[1:])
        os.utime(path, ns=(start.st_atime_ns, start.st_mtime_ns))
        with pytest.raises(DeviceError, match='Motor calibration file identity changed'):
            control.tick()
        assert not control.active and 'send' not in trace
    finally:
        control.stop()
        leader.close()
        follower.close()
