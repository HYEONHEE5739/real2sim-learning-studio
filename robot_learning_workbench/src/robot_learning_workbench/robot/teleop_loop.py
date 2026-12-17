"""One serial owner at 30Hz; Camera/render/filesystem work stays outside this loop."""

from collections import deque
import copy
import threading
import time
from .devices import DeviceError


class TeleoperationLoop:
    def __init__(self, control, *, record=True, cameras=None, keep_diagnostics=False):
        self.control = control
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.thread = None
        self.record = record
        self.rows = deque(maxlen=None if record else (300 if keep_diagnostics else 0))
        if cameras:
            def check_view():
                for name, camera in cameras.items():
                    frame = camera.nearest(copy_rgb=False)
                    if not frame or not 0 <= time.monotonic_ns() - frame['read_end']['monotonic_ns'] <= 200_000_000:
                        raise DeviceError('camera_read', f'{name} 시야 미확인 · 200 ms 이내 영상 필요', effect='not_applied')
            control.check_view = check_view
        self.feedback_history = deque(maxlen=180)
        self.error = None
        self.recording_error = None
        self.latest = None
        control.cancelled = self.stopped.is_set
        self.last_attempt = None
        self.stop_result = None
        self.stop_error = None

        self.pending_start = None
        self.incomplete_records = deque(maxlen=32)

    @property
    def stop_unconfirmed(self):
        return self.stop_error is not None or (self.stop_result or {}).get('state') == 'unknown'

    def start(self, command_id, *, request=None):
        with self.lock:
            if self.stop_unconfirmed:
                raise ValueError('이전 정지 미확인 · 재시작 금지')
            if self.recording_error:
                raise ValueError('Control recording failed; close this session before reconnecting')
            if self.thread and self.thread.is_alive():
                # During the hold only the owner thread may read the two devices.
                motion = self.control.motion
                if (request is None or not motion or not motion.settled
                        or self.pending_start or self.stopped.is_set()):
                    raise ValueError('Teleoperation already active')
                self.pending_start = request
                return
            self.thread = self.pending_start = None
            self.stop_result = None
            self.stop_error = None
            self.error = None
            self.stopped.clear()
            try:
                self.control.start(command_id=command_id, request=request)
                if not self.control.active and not self.control.motion:
                    return  # the action changed before activation
            except BaseException:
                self.stopped.set()
                stop = getattr(getattr(self.control, 'follower', None), 'supervised_stop', None)
                if stop and stop.get('state') == 'unknown':
                    self.stop_result = stop
                raise
            try:
                self.latest = copy.deepcopy(self.control.last_feedback)
                self.feedback_history.append(self.latest)
                thread = threading.Thread(target=self._run, name='leader-follower-control', daemon=True)
                thread.start()
                self.thread = thread
            except BaseException:
                self.stopped.set()
                self.stop_result = self.control.stop()
                raise

    def _run(self):
        try:
            while not self.stopped.is_set():
                begin = time.monotonic()
                with self.lock:
                    if self.stopped.is_set():
                        break
                    if self.record and len(self.rows) >= 300:
                        raise DeviceError(
                            'teleoperation', 'Control record queue full; no further goals', effect='not_applied'
                        )
                    request, self.pending_start = self.pending_start, None
                # Only this thread owns active serial I/O. The observation lock
                # protects published data, never a potentially blocking SDK call.
                row = self.control.tick(request)
                feedback = copy.deepcopy(self.control.last_feedback)
                with self.lock:
                    self.latest = feedback
                    self.feedback_history.append(feedback)
                    if row is not None:
                        self.rows.append(row)
                    self.last_attempt = copy.deepcopy(self.control.last_attempt)
                self.stopped.wait(max(0, 1 / 30 - (time.monotonic() - begin)))
        except Exception as error:
            with self.lock:
                if not self.stopped.is_set():
                    self.error = str(error)
        finally:
            with self.lock:
                self.last_attempt = copy.deepcopy(self.control.last_attempt)
            self._stop_control()

    def _stop_control(self):
        try:
            stop = self.control.stop()
        except Exception as error:
            with self.lock:
                self.stop_error = error
                self.error = f'{self.error}; {error}' if self.error else str(error)
        else:
            with self.lock:
                self.stop_result = stop
                if stop and stop['state'] == 'unknown':
                    reason = 'Follower stop not confirmed: ' + '; '.join(stop['errors'])
                    self.error = f'{self.error}; {reason}' if self.error else reason

    def sample(self):
        with self.lock:
            running = self.thread and self.thread.is_alive()
            if running or self.error:
                if self.latest is None:
                    raise ValueError('First control feedback is not available')
                return copy.deepcopy(self.latest)
        # A joined/dead control thread has released serial ownership. Preserve
        # read-only observations after Teleop stops; never read alongside tick.
        _, _, measured = self.control.feedback()
        self.control.preview(measured)
        feedback = copy.deepcopy(self.control.last_feedback)
        with self.lock:
            self.latest = feedback
            self.feedback_history.append(feedback)
        return copy.deepcopy(feedback)

    def samples(self, after_ns=0):
        latest = self.sample()
        end = latest['interval']['end']['monotonic_ns']
        with self.lock:
            rows = [
                copy.deepcopy(row)
                for row in self.feedback_history
                if after_ns < row['interval']['end']['monotonic_ns'] <= end
            ]
        return rows or [latest]

    def record_to(self, recorder):
        with self.lock:
            if self.recording_error:
                return None
            rows = list(self.rows)
            error = self.error
            self.error = None
        written = 0
        try:
            for row in rows:
                recorder.append(row)
                written += 1
        except Exception as failure:
            with self.lock:
                self.recording_error = str(failure)
            try:
                self.stop()
            except Exception as cleanup:
                failure.add_note(f'Teleoperation stop also failed: {cleanup}')
            raise
        finally:
            with self.lock:
                for _ in range(written):
                    self.rows.popleft()
        return error

    def drain(self):
        """Consume live-session diagnostics without creating a recorded Dataset."""
        with self.lock:
            rows = list(self.rows)
            self.rows.clear()
            error = self.error
            self.error = None
        return rows, error

    def request_stop(self):
        self.stopped.set()
        with self.lock:
            self.pending_start = None
            if not self.thread or not self.thread.is_alive():
                self.control.offer = None

    def stop(self):
        self.request_stop()
        with self.lock:
            thread = self.thread
        if thread is None:
            with self.lock:
                if self.stop_error is not None:
                    raise self.stop_error
                if self.stop_result is None:
                    try:
                        self.stop_result = self.control.stop()
                    except Exception as error:
                        self.stop_error = error
                        raise
                return self.stop_result
        thread.join(timeout=1)
        if thread.is_alive():
            self.stop_error = DeviceError('teleop_stop', 'SDK cycle did not stop; command effect unknown', effect='unknown')
            raise self.stop_error
        with self.lock:
            if self.stop_error is not None:
                raise self.stop_error
            if self.stop_result is not None:
                return self.stop_result
        return self.control.stop()


def control_diagnostics(loop):
    """Return a coherent copy of the last published diagnostics for session reports."""
    if loop is None:
        return dict(
            pending_control_rows=0,
            unwritten_control_records=[],
            control_record_error=None,
            teleoperation_activation=None,
            teleoperation_last_attempt=None,
        )
    with loop.lock:
        return dict(
            incomplete_control_records=copy.deepcopy(list(loop.incomplete_records)),
            pending_control_rows=len(loop.rows),
            unwritten_control_records=copy.deepcopy(list(loop.rows)),
            control_record_error=loop.recording_error,
            teleoperation_activation=copy.deepcopy(loop.control.last_activation),
            teleoperation_last_attempt=copy.deepcopy(loop.last_attempt),
        )
