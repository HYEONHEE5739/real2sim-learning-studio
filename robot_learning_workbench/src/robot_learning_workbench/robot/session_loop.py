"""Common command, liveness and observation order for supervised sessions."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import time

from .devices import DeviceError, wait_for_cameras


STOP_COMMANDS = ('cancel', 'session_disconnect', 'session_finish', 'teleop_stop')


def await_session_cameras(session, commands=None):
    def cancelled():
        if commands:
            session.dispatch(commands())
        return session.terminal

    def progress(message):
        session.emit(connection_phase='cameras', capture_reason=message)

    return wait_for_cameras(session.cameras, cancelled=cancelled, progress=progress)


def start_control(session, command):
    if session.state != 'OBSERVING' or session.closing:
        raise ValueError('Wait for observation before starting Teleop')
    control = session.teleoperation
    request = command['payload']
    action = control.requested_action(request)
    if action == 'move':
        if (queue := getattr(session,'capture_queue', None)) and queue.jobs:
            raise ValueError('기존 캡처 저장 완료 후 이동을 요청하세요')
        if hasattr(session, 'recorder'):
            session.record_control()
            pending = session.recorder.end_segment()
            if pending:
                session.control.incomplete_records.append(pending)
    if getattr(session, 'record_enabled', False) and not hasattr(session, 'recorder'):
        from .telemetry import Recorder
        session.recorder = Recorder(session.plan, session.devices['follower'])
    session.control.start(command['command_id'], request=request)
    if control.motion:
        session.state = 'ALIGNING'
    elif control.active:
        session.state = 'TELEOP_ACTIVE'
    session.emit()


def control_progress(session, progress):
    control = session.teleoperation
    active = bool(control and control.active and not control.cancelled())
    if session.state == 'ALIGNING' and active:
        session.state = 'TELEOP_ACTIVE'
    offer = getattr(control, 'offer', None)
    if session.control and session.control.stop_unconfirmed:
        offer = dict(action='blocked', reason='정지 미확인 · 재시작 금지')
    elif (offer or {}).get('action') == 'move' and (queue := getattr(session,'capture_queue', None)) and queue.jobs:
        offer = dict(action='blocked', reason='기존 캡처 저장 완료 후 이동을 요청하세요.')
    if queue := getattr(session,'capture_queue', None):
        progress = {**queue.progress(), **progress}
    attempt = getattr(session.control, 'last_attempt', None) or {}
    progress['teleop_notice'] = ''
    if active and 'target_payload_rad' in attempt and not attempt.get('alignment'):
        from .supervised import pose_notice
        pose = pose_notice(
            attempt['measured_model_rad'], attempt['requested_model_rad'], attempt['target_payload_rad'],
            clipped_only=True)
        progress['teleop_notice'] = ' · '.join(filter(None, (pose, attempt.get('limit_notice'))))
    if session.state == 'ALIGNING':
        progress.update(capture_request_allowed=False, capture_ready=False,
                        capture_reason='저속 이동 중에는 캡처와 제어 기록을 중지합니다.')
    return dict(progress, session_state=session.state, teleop_offer=offer, teleop_active=active)


def session_commands(session, commands):
    """IPC appends liveness at the end of a batch. Stop before any other ACK."""
    rows = list(commands)
    stops = [c for c in rows if c['kind'] in STOP_COMMANDS]
    if stops and session.control:
        session.control.request_stop()
    now = time.monotonic_ns()
    pending = []
    for command in rows:
        if command['kind'] == 'session_heartbeat':
            stamp = command['payload']['timestamp_ns']
            if (type(stamp) is int and 0 <= now - stamp <= 1_000_000_000 and
                    (session.last_heartbeat is None or stamp > session.last_heartbeat)):
                session.last_heartbeat = stamp
                if session.teleoperation:
                    session.teleoperation.heartbeat(stamp)
        elif command['kind'] not in STOP_COMMANDS:
            pending.append(command)
    if not stops:
        yield from pending
        return
    for command in sorted(stops, key=lambda c: c['kind'] != 'cancel'):
        if command['kind'] == 'teleop_stop' and session.state == 'CONNECTING':
            # An early stop must never promote the session to OBSERVING.
            session.ack(command)
        else:
            yield command
    for command in pending:
        if command['command_id'] not in session.seen:
            session.seen.add(command['command_id'])
            session.ack(command, 'rejected', 'Stop/cancel takes precedence')


def run_observation_loop(session, commands, *, heartbeat_stage, heartbeat_message, after_observe=None):
    while not session.terminal:
        begin = time.monotonic()
        session.dispatch(commands())
        if session.terminal:
            break
        last = session.last_heartbeat if session.last_heartbeat is not None else session.created_ns
        if time.monotonic_ns() - last > 3_000_000_000:
            raise DeviceError(heartbeat_stage, heartbeat_message, effect='not_applied')
        session.observe()
        if after_observe is not None:
            after_observe()
        time.sleep(max(0, 1/30 - (time.monotonic() - begin)))


def close_capture_writer(queue, writer):
    try:
        queue.close()
    finally:
        if writer is not None:
            writer.shutdown(wait=True)


@contextmanager
def cleanup_step():
    """Preserve the primary fault even when a subsequent shutdown step fails."""
    original = sys.exc_info()[1]
    try:
        yield
    except Exception as error:
        if original is None:
            raise
        original.add_note(f'종료 처리 오류 · {error}')


def stop_session(session):
    session.closing = True
    session.state = 'DISCONNECTING'
    errors = []
    loop = session.control
    if loop:
        loop.request_stop()
        try:
            stop = loop.stop()
            if stop and stop['state'] == 'unknown':
                errors.append('Follower stop not confirmed: ' + '; '.join(stop['errors']))
        except Exception as error:
            errors.append(str(error))
    stopped = not (loop and loop.thread and loop.thread.is_alive())
    if not stopped:
        errors.append('제어 스레드 정지 미확인 · 포트 사용 금지')
    try:
        session.emit()
    except Exception as error:
        errors.append(str(error))
    return stopped, errors


def finish_session(session, errors, stage):
    session.terminal = True
    session.state = 'FAILED' if errors else 'DISCONNECTED'
    try:
        session.emit(cleanup_errors=list(errors))
    except Exception as error:
        session.state = 'FAILED'
        errors.append(str(error))
    if errors:
        raise DeviceError(stage, '; '.join(errors), effect='unknown')


@contextmanager
def session_output(plan, events):
    """Pin the created directory, including when an external unlink reuses its name."""
    check = getattr(events, 'check_ownership', lambda: None)
    check()
    plan.output_path.mkdir(parents=True)
    fd = os.open(plan.output_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        def destination():
            check()
            if not os.path.samestat(os.fstat(fd), plan.output_path.lstat()):
                raise RuntimeError('세션 출력 폴더가 교체되었습니다.')
            return Path('/proc/self/fd') / str(fd) / 'session-report.json'
        destination()
        yield destination
    finally:
        os.close(fd)
