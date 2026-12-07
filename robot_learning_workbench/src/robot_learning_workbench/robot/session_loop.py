"""Common command, liveness and observation order for supervised sessions."""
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
