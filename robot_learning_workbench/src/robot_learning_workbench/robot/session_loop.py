"""Common command, liveness and observation order for supervised sessions."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import time

from .devices import DeviceError


def run_observation_loop(session, commands, *, heartbeat_stage, heartbeat_message, after_observe=None):
    while not session.terminal:
        begin = time.monotonic()
        session.dispatch(commands())
        if session.terminal:
            break
        if time.monotonic_ns() - session.last_heartbeat > 3_000_000_000:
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
    plan.output_path.mkdir()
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
