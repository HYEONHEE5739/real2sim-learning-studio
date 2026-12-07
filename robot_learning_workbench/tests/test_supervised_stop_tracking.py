"""No serial ports. Exercise SDK register arithmetic and session failure reporting."""
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from robot_learning_workbench.robot.devices import DeviceError
from robot_learning_workbench.robot.real_sim import RealSimSession
from robot_learning_workbench.robot.session import HardwareSession
from robot_learning_workbench.robot.teleop_loop import TeleoperationLoop
from test_supervised_session import controller, policy_measure


@pytest.mark.parametrize("already_powered", [False, True])
def test_stationary_leader_preserves_goal_with_gravity_sag(tmp_path, already_powered):
    control, leader, follower, _, trace, registers = controller(tmp_path)
    try:
        initial = policy_measure(follower)
        if already_powered:
            registers['Torque_Enable']['shoulder_pan'] = 1
            policy_measure(follower, initial[0] - .06)
        control.start(command_id='start')
        for _ in range(4):
            # A steady load holds the arm 0.06 rad behind its latest command.
            measured = policy_measure(follower, control.last_goal_rad[0] - .06)
            row = control.tick()
            assert initial[0] - measured[0] == pytest.approx(.06, abs=.002)
            np.testing.assert_array_equal(row['applied_model_rad'], initial)
            assert row['duplicate_suppressed']
        assert 'send' not in trace
    finally:
        leader.close()
        follower.close()


def test_excessive_teleop_tracking_error_explains_stop_before_send(tmp_path):
    control, leader, follower, _, trace, _ = controller(tmp_path)
    try:
        control.start(command_id='start')
        policy_measure(follower, control.last_goal_rad[0] - .17)
        with pytest.raises(DeviceError, match=r'(?i)tracking.*0\.15') as failure:
            control.tick()
        assert failure.value.effect == 'not_applied'
        assert not control.active and 'send' not in trace
    finally:
        leader.close()
        follower.close()


def test_restart_after_activation_failure_returns_new_unknown_stop(tmp_path, monkeypatch):
    control, leader, follower, _, _, _ = controller(tmp_path)
    loop = TeleoperationLoop(control)
    try:
        loop.start('first')
        assert loop.stop()['state'] == 'held'

        def fail_restart(*, command_id):
            follower.supervised_stop = {'state': 'unknown', 'errors': ['hold readback lost']}
            raise DeviceError('activate', 'second activation failed', effect='unknown')

        monkeypatch.setattr(control, 'start', fail_restart)
        with pytest.raises(DeviceError, match='second activation failed'):
            loop.start('second')
        assert loop.stop() == follower.supervised_stop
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
        assert 'send' not in trace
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


@pytest.mark.parametrize("session_type", [HardwareSession, RealSimSession])
def test_capture_failure_reports_unconfirmed_stop_and_enters_observation(session_type):
    session = session_type.__new__(session_type)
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
        return {'state': 'unknown', 'errors': ['hold readback lost']}

    session.capture_queue = SimpleNamespace(request=capture_failed, progress=lambda: {}, pending_records=lambda: [])
    session.control = SimpleNamespace(request_stop=lambda: None, stop=stop)
    session.dispatch([{'kind': 'session_snapshot', 'command_id': 'snapshot', 'payload': {}}])
    assert session.state == 'OBSERVING'
    reported = [event['payload']['progress']['error'] for event in events if event['kind'] == 'status']
    assert any('feedback failed' in message and 'hold readback lost' in message for message in reported)
