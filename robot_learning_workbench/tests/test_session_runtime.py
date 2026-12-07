import json,time
from pathlib import Path
import pytest
from test_capture_session_protocol import session_recipe
from robot_learning_workbench.recipe import read_recipe,prepare_recipe
from robot_learning_workbench.robot.devices import close_devices


def test_capture_session_persists_observations_at_most_every_250_ms(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import yaml
    from robot_learning_workbench import ipc, run as worker
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_precision_calibration import OLD

    path, _, spec = session_recipe(tmp_path)
    spec['inputs']['source_robot_model'] = str(OLD)
    path.write_text(yaml.safe_dump(spec))
    plan = prepare_recipe(read_recipe(path))
    devices, cameras, bounds = construct(plan)
    root = tmp_path / 'worker'
    root.mkdir()
    (root / 'run.json').write_text('{}')
    state = {'seq': 0, 'context': {}, 'frame_progress': {}}
    clock = SimpleNamespace(now=10.)
    monkeypatch.setattr(ipc, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    observed = []

    def publish(event):
        observed.append(event)
        worker._stage_event(root, state, event)

    session = HardwareSession(plan, devices, cameras, bounds, events=publish)
    try:
        session.connect()
        for frame in range(8):
            clock.now = 10. + frame / 32
            session.observe()
        clock.now = 10.25
        session.observe()
    finally:
        session.close()

    durable = [event['payload'] for event in worker.read_events(root).items]
    samples = [payload for payload in durable if 'q_measured' in payload['progress']]
    ticks = [event['payload'].get('tick') for event in observed if 'q_measured' in event['payload']['progress']]
    assert len(samples) == 2
    assert ticks == list(range(ticks[0], ticks[0] + 9))
    assert [sample['tick'] for sample in samples] == [ticks[0], ticks[-1]]
    assert [payload['progress']['session_state'] for payload in durable if 'tick' not in payload] == [
        'CONNECTING', 'OBSERVING', 'DISCONNECTING', 'DISCONNECTED']


def test_precision_measurement_is_ticked_but_command_result_is_immediate(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench import recipe
    from robot_learning_workbench.robot import precision

    events = []
    joint = precision.JOINTS[1]
    batches = iter([[], [{'kind': 'precision_select', 'command_id': 'select', 'payload': {'joint': joint}}],
                    [], [{'kind': 'session_finish', 'command_id': 'finish', 'payload': {}}]])
    session = SimpleNamespace(role='follower', references={joint: []}, candidates={}, saved=[],
                              device=SimpleNamespace(calibration_release=None),
                              connect=lambda **_: True, close=lambda: None, unchanged=lambda: None,
                              measure=lambda name: {'joint': name})
    monkeypatch.setattr(recipe, 'verify_prepared_inputs', lambda _: None)
    monkeypatch.setattr(precision, 'construct', lambda *_, **__: session)
    monkeypatch.setattr(precision, 'time', SimpleNamespace(monotonic=lambda: 1., monotonic_ns=lambda: 1_000_000_000,
                                                         sleep=lambda _: None))
    plan = SimpleNamespace(output_path=tmp_path/'precision')
    assert precision.run(plan, events=events.append, commands=lambda: next(batches)).status == 'completed'
    statuses = [event['payload'] for event in events if event['kind'] == 'status']
    samples = [payload for payload in statuses if 'current_measurement' in payload['progress']]
    assert len(samples) == 3
    assert [sample.get('tick') for sample in samples] == [0, 1, 2]
    select = next(payload for payload in statuses if 'precision_result' in payload['progress'])
    assert 'tick' not in select and select['progress']['precision_result']['joint'] == joint
    assert [event['payload']['command_id'] for event in events if event['kind'] == 'command_ack'] == ['select', 'finish']


def test_persistent_session_connects_once_and_capture_commands_leave_it_observing(tmp_path):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_precision_calibration import OLD
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD)
    import yaml
    path.write_text(yaml.safe_dump(spec));plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan)
    events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    try:
        s.connect();assert s.state=='OBSERVING'and not s.teleoperation.active
        deadline=time.monotonic()+5
        while not s.capture_ready():
            s.observe();time.sleep(.035)
            assert time.monotonic()<deadline
        for name in('one','two'):
            requested=time.monotonic_ns();s.command({'kind':'session_snapshot','command_id':name,'payload':{'requested_ns':requested}})
            assert s.state=='OBSERVING' and s.capture_queue.progress()['capture_pending']
            deadline=time.monotonic()+5
            while s.capture_queue.progress()['capture_pending']:
                s.observe();s.poll_capture();time.sleep(.035)
                assert time.monotonic()<deadline
            assert s.state=='OBSERVING'
            assert s.snapshots[-1]['request']['requested_ns']==requested
            assert s.snapshots[-1]['timestamp_ns']<=requested
            if name=='one':time.sleep(.05);s.observe()
        assert len(project.evidence['capture_sessions'])==2 and all(e['status']=='SAVED'for e in s.snapshots)
        assert all(not row['calibration_approved']for row in s.snapshots)
        s.command({'kind':'session_disconnect','command_id':'bye','payload':{}})
        assert s.state=='DISCONNECTED'and s.terminal and not s.teleoperation.active
        assert all(not d.bus.is_connected for d in devices.values())
    finally:s.close()


def test_session_cancel_in_same_batch_precedes_snapshot_or_motion(tmp_path):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_precision_calibration import OLD
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD)
    import yaml
    path.write_text(yaml.safe_dump(spec));plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan)
    events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    try:
        s.connect();s.dispatch([{'kind':'session_snapshot','command_id':'bad','payload':{}},{'kind':'cancel','command_id':'stop','payload':{}}])
        assert s.terminal and not s.snapshots and s.cancelled
        assert any(e['kind']=='command_ack'and e['payload']['command_id']=='bad'and e['payload']['status']=='rejected'for e in events)
    finally:s.close()


@pytest.mark.parametrize('registration_started', [False, True])
def test_disconnect_drains_one_started_snapshot_after_stopping_devices(tmp_path, registration_started):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_precision_calibration import OLD
    import yaml
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    try:
        s.connect();deadline=time.monotonic()+5
        while not s.capture_ready():
            s.observe();time.sleep(.035);assert time.monotonic()<deadline
        s.command({'kind':'session_snapshot','command_id':'one','payload':{}})
        assert s.capture_queue.progress()['capture_pending']
        if registration_started:
            deadline=time.monotonic()+5
            while s.capture_queue.progress()['capture_phase']!='registering':
                s.poll_capture();time.sleep(.01);assert time.monotonic()<deadline
        s.close()
        assert s.state=='DISCONNECTED'
        assert all(not d.bus.is_connected for d in devices.values())
        registered=project.evidence.get('capture_sessions',[])
        if registration_started:
            assert len(registered)==1
        else:
            assert not registered
            failed=s.capture_queue.failed['snapshot_one']
            assert (Path(failed['pending']['staging'])/'COMPLETE').is_file()
            assert 'sealed observation retained' in failed['error']
    finally:s.close()


def test_fake_supervised_cycle_records_native_targets_and_next_feedback(tmp_path):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from robot_learning_workbench.data.native import load_catalog,read_array
    from test_precision_calibration import OLD
    import yaml
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec));plan=prepare_recipe(read_recipe(path))
    devices,cameras,bounds=construct(plan);events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    try:
        s.connect();s.command({'kind':'teleop_start','command_id':'start','payload':{}})
        assert s.teleoperation.active
        for _ in range(4):s.observe();time.sleep(.035)
        s.command({'kind':'teleop_stop','command_id':'stop','payload':{}});assert not s.teleoperation.active
    finally:s.close()
    catalog=load_catalog(plan.output_path/'teleoperation');assert len(catalog.episodes)==1
    targets=read_array(catalog.episodes[0],'joint_targets');post=read_array(catalog.episodes[0],'states/joint_pos');pre=read_array(catalog.episodes[0],'obs/policy/joint_pos')
    assert targets.shape==post.shape==pre.shape and targets.shape[0]>=3 and targets.shape[1]==6
    import numpy as np
    np.testing.assert_array_equal(post[:-1],pre[1:])
    assert catalog.execution['hardware_connected']is False and catalog.execution['training_ready']is False


def test_disconnect_cleanup_failure_is_not_normal_worker_completion(tmp_path,monkeypatch):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_precision_calibration import OLD
    import yaml
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);s=HardwareSession(plan,devices,cameras,bounds,events=lambda e:None)
    s.connect();real=devices['leader'].close
    def fail():real();raise RuntimeError('cleanup failed')
    monkeypatch.setattr(devices['leader'],'close',fail)
    with pytest.raises(Exception,match='cleanup failed'):s.command({'kind':'session_disconnect','command_id':'badclose','payload':{}})
    assert s.state=='FAILED'and s.terminal


@pytest.mark.parametrize('paired',[False,True])
def test_cancel_ack_confirms_intent_even_when_stop_effect_is_unknown(paired):
    from types import SimpleNamespace
    from threading import Event
    from robot_learning_workbench.robot.devices import DeviceError
    from robot_learning_workbench.robot.real_sim import RealSimSession
    from robot_learning_workbench.robot.session import HardwareSession

    cls=RealSimSession if paired else HardwareSession
    session=cls.__new__(cls)
    session.cancelled=False;session.terminal=False;session.closing=False
    session.seen=set();session.state='TELEOP_ACTIVE';session.teleoperation=None
    session.devices={};session.cameras={};session.renderer=None
    session.capture_queue=SimpleNamespace(close=lambda:None)
    session.writer=SimpleNamespace(shutdown=lambda **_:None)
    requested=Event()
    error=DeviceError('teleop_stop','SDK timed out',effect='unknown')

    def stop():
        assert requested.is_set()
        raise error

    session.control=SimpleNamespace(request_stop=requested.set,stop=stop,
                                    thread=SimpleNamespace(is_alive=lambda:True),recording_error=None)
    events=[]
    def receive(event):
        assert requested.is_set() and not session.terminal
        events.append(event)
    session.events=receive;session.emit=lambda **_:None
    command={'kind':'cancel','command_id':'stop-during-io','payload':{}}
    with pytest.raises(DeviceError) as report:
        session.dispatch([command])
    assert report.value.effect=='unknown'
    assert session.terminal and session.cancelled and session.state=='FAILED'
    assert len(events)==1 and events[0]['payload']['status']=='completed'


def test_retry_cannot_replace_pending_snapshot_command_during_save(tmp_path):
    from concurrent.futures import Future
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_precision_calibration import OLD
    import yaml
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    future=Future();s.pending={'id':'shot'};s.pending_command={'command_id':'original'};s.saving=future;s.save_phase='finish'
    s.command({'kind':'session_import','command_id':'retry','payload':{'snapshot_id':'shot'}})
    assert s.saving is future and s.pending_command['command_id']=='original'
    assert events[-2]['payload']['status']=='rejected'
    s.saving=None;s.close()
