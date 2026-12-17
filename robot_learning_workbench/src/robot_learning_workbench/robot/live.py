"""Real capture, read-only inference and supervised policy execution."""

from pathlib import Path
from typing import TYPE_CHECKING
from collections.abc import Callable, Iterable
from concurrent.futures import Future, wait
from contextlib import nullcontext
from functools import partial
from queue import Empty, Queue
from threading import Thread
import time
import uuid
import numpy as np
from ..data.native import DataError, atomic_json
from ..learning.experiment import write_experiment_manifest
from .session_loop import cleanup_step, session_output
from .calibration import JOINTS, load_profile, mapper_from_scene
from .devices import CameraReader, stereo_camera_configs, close_devices, DeviceError, wait_for_cameras
from .configuration import create_observer, execution_command_bounds, follower_observation, follower_view, same_precision_device
from .capture import Stability

if TYPE_CHECKING:
    from ..recipe import PreparedRun
    from ..run import StageResult
    from .devices import Follower


def policy_bundle(plan: 'PreparedRun') -> tuple:
    """Reuse official Policy loading with the selected execution model contract."""
    from ..learning.policy import policy_inputs

    if plan.scene is None:
        raise ValueError('Explicit Scene and Policy control binding required before live inference')
    urdf = plan.scene.scene['robot'].get('model_sha256')
    if not urdf:
        from ..data.native import file_sha256
        from .calibration import execution_urdf

        urdf = file_sha256(execution_urdf(plan.scene))
    return policy_inputs(plan, urdf)


def open_inputs(plan: 'PreparedRun') -> tuple['Follower', dict[str, CameraReader]]:
    """Construct explicit pinned devices; SDK constructors do not connect."""
    from ..recipe import _plain

    spec = _plain(plan.input_documents['device_profile'])
    selected = plan.resolved_inputs['calibration_profile']
    path = Path(selected['path'])
    profile = load_profile(path, expected_sha256=selected['files'][path.name], role=spec['role'])
    if plan.scene is not None:
        if binding := plan.resolved_inputs.get('device_observation_calibration'):
            if spec.get('calibration_id') and spec['calibration_id'] != binding['value']:
                raise ValueError('Prepared and explicit observation Calibration IDs differ')
            view = follower_view(plan.scene,profile,plan.resolved_inputs)
            _, mapper = follower_observation(view, profile, binding['value'])
            policy_camera_grids(plan.scene)
            if 'camera_config' not in plan.input_documents:
                raise ValueError('Real Evaluation requires explicit Side/Wrist cameras')
        else:
            if not spec.get('calibration_id'):
                raise ValueError('Explicit observation Calibration ID required')
            mapper = mapper_from_scene(
                plan.scene, spec['calibration_id'], role=spec['role'], phase='device_observation'
            )
        if not same_precision_device(mapper.profile['identity'], profile['identity']):
            raise ValueError('Selected profile and Scene observation identity differ')
        profile = {
            **mapper.profile,
            'identity': {**mapper.profile['identity'], 'port': profile['identity']['port']},
        }
    device = create_observer(spec, profile)
    cameras = {}
    if 'camera_config' in plan.input_documents:
        configs = stereo_camera_configs(
            _plain(plan.input_documents['camera_config'])['cameras'],
            names_error='Explicit Side/Wrist cameras required',
            resolution_error='Original RGB640x480/30FPS required',
            distinct_error='Side/Wrist cannot be the same camera',
        )
        cameras = {name: CameraReader.from_config(config) for name, config in configs.items()}
    return device, cameras


def policy_camera_grids(package):
    """Use the same manifest-bound pinhole grid as the simulated Policy inputs."""
    from real2sim_builder.cameras import package_rectification, rectification_parameters

    saved = package_rectification(package)
    grids = {}
    for name in ('side', 'wrist'):
        camera = package.scene['cameras'][name]
        if any(camera['distortion']) or tuple(camera['resolution']) != (640, 480):
            raise ValueError(name + ': Real Evaluation requires a 640×480 rectified execution camera')
        grids[name] = saved.get(name) or rectification_parameters(
            camera['K'], camera['distortion'], camera['resolution']
        )
    return grids


_CONTROL_PERIOD_S = 1 / 30
_CAMERA_JOINT_SKEW_NS = 100_000_000
_LIVE_FRAME_AGE_NS = 200_000_000
_COMMAND_FEEDBACK_AGE_NS = 100_000_000
_CAMERA_SKIP_LIMIT = 5
_COMMAND_SKIP_LIMIT = 3
_INFERENCE_WARNING_S = .1
_STOP_SAMPLE_LIMIT = 45
_STOP_SPAN_RAD = .005
_WARMUP_PROBE_TIMEOUT_S = 15
_POLICY_APPROVAL_TIMEOUT_S = 15
_POLICY_APPROVAL_FIELDS = ('workspace_clear', 'emergency_stop_ready')


class _LateInference(TimeoutError):
    def __init__(self, stage, message, diagnostic):
        super().__init__(message)
        self.stage = stage
        self.diagnostic = diagnostic


class _DurationReached(Exception):
    pass


class _InferenceWorker:
    """Run policy calls on one daemon. Only the control loop may send goals."""

    def __init__(self):
        self.jobs = Queue(maxsize=1)
        self.thread = Thread(target=self._run, name='real-policy-inference', daemon=True)
        self.thread.start()

    def submit(self, predict):
        result = Future()
        self.jobs.put_nowait((predict, result))
        return result

    def _run(self):
        while (job := self.jobs.get()) is not None:
            call, result = job
            try:
                result.set_result(call())
            except BaseException as error:
                result.set_exception(error)

    def close(self):
        # The caller owns submissions. Discard a job still waiting to be taken.
        try:
            _, pending = self.jobs.get_nowait()
        except Empty:
            pass
        else:
            pending.cancel()
        self.jobs.put_nowait(None)
        self.thread.join(timeout=1.0)
        return not self.thread.is_alive()


class _PolicyCancelled(Exception):
    pass


class _RoundEnd(Exception):
    def __init__(self, command):
        self.command = command


def _episode_transition(state, kind):
    if kind == 'cancel':
        return 'ending'
    return {('recording', 'save'): 'saving', ('recording', 'discard'): 'discarding',
            ('waiting', 'resume'): 'starting'}.get((state, kind))


def _await_policy_approval(events, commands, episode_id):
    """Accept only a confirmation scoped to the current prepared connection or attempt."""
    deadline = time.monotonic() + _POLICY_APPROVAL_TIMEOUT_S
    events({'kind': 'log', 'payload': {'level': 'info', 'message': 'Waiting for Real Eval operator approval'}})
    while time.monotonic() < deadline:
        approval = None
        pending = list(commands())
        cancelled = any(command['kind'] == 'cancel' for command in pending)
        for command in pending:
            kind = command['kind']
            payload = {'command_id': command['command_id']}
            if kind == 'cancel':
                payload['status'] = 'completed'
            elif (
                not cancelled
                and approval is None
                and kind == 'policy_approve'
                and command.get('episode_id') == episode_id
                and time.monotonic() < deadline
                and all(command.get('payload', {}).get(key) is True for key in _POLICY_APPROVAL_FIELDS)
            ):
                approval = dict.fromkeys(_POLICY_APPROVAL_FIELDS, True)
                approval.update(target=episode_id, command_id=command['command_id'], approved_monotonic_ns=time.monotonic_ns())
                payload['status'] = 'completed'
            else:
                reason = (
                    'Cancel takes priority'
                    if cancelled
                    else 'One explicit workspace and emergency-stop confirmation required'
                )
                payload.update(status='rejected', reason=reason)
            events({'kind': 'command_ack', 'payload': payload})
        if cancelled or approval is not None:
            return None if cancelled else approval
        time.sleep(0.003)
    raise DataError('ARM_MOTION_NOT_APPROVED', 'execution', 'Real Eval requires operator approval for this run')


class _CameraTimingError(TimeoutError):
    def __init__(self, message, *, camera, reason, signed_skew_ms=None, age_ms=None, limit_ms=None):
        super().__init__(message)
        self.diagnostic = dict(camera=camera, reason=reason, signed_skew_ms=signed_skew_ms,
                               age_ms=age_ms, limit_ms=limit_ms)


class _CameraFramePending(_CameraTimingError):
    """A later camera packet may supply a valid observation."""


def require_policy_camera_time(name, stamp, joint_stamp, *, now=None):
    """Validate the camera/joint pair in its clock domain, plus freshness for live input."""
    if type(stamp) is not int or type(joint_stamp) is not int:
        raise _CameraTimingError(f'{name}: invalid Camera/Joint timestamp; no inference',
                                 camera=name, reason='invalid_timestamp')
    skew = stamp - joint_stamp
    age = None if now is None else now - stamp
    metrics = dict(camera=name, signed_skew_ms=skew / 1e6, age_ms=None if age is None else age / 1e6)
    if age is not None and (age < 0 or joint_stamp > now):
        raise _CameraTimingError(f'{name}: Camera/Joint timestamp is in the future; no inference',
                                 reason='future_timestamp', **metrics)
    if abs(skew) > _CAMERA_JOINT_SKEW_NS:
        raise _CameraFramePending(f'{name}: skewed Camera/Joint observations ({skew / 1e6:+.1f} ms, '
                                  f'limit {_CAMERA_JOINT_SKEW_NS / 1e6:g} ms); no inference',
                                  reason='skew', limit_ms=_CAMERA_JOINT_SKEW_NS / 1e6, **metrics)
    if age is not None and age > _LIVE_FRAME_AGE_NS:
        raise _CameraFramePending(f'{name}: stale Camera frame ({age / 1e6:.1f} ms); no inference',
                                  reason='stale', limit_ms=_LIVE_FRAME_AGE_NS / 1e6, **metrics)


def run(
    plan: 'PreparedRun', *, events: Callable[[dict], None], commands: Callable[[], Iterable[dict]]
) -> 'StageResult':
    from ..recipe import verify_prepared_inputs
    from ..run import StageResult

    opts = plan.effective_settings['execution']
    mode = opts.get('mode')
    execute = mode == 'execute' and opts.get('enable_motion') is True and plan.stage == 'real_evaluation'
    if mode == 'gripper_once' and not opts.get('enable_motion'):
        return gripper_trial(plan, events=events, commands=commands)
    if not execute and (opts.get('enable_motion') or mode not in ('observe_only', 'live_capture')):
        raise DataError(
            'ARM_MOTION_NOT_APPROVED',
            'execution',
            'ARM_MOTION_NOT_APPROVED: live workers collect observations only',
        )
    if plan.stage not in ('capture', 'real_evaluation') and not (plan.stage == 'teleoperation' and mode == 'observe_only'):
        raise ValueError('Live Real/Sim uses paired_session; real_sim is offline inspection only')
    episodes = opts.get('episodes', 1)
    if type(episodes) is not int or episodes < 1:
        raise ValueError('Positive episodes required')
    verify_prepared_inputs(plan)
    frames = opts.get('max_frames', 1)
    if type(frames) is not int or frames < 1:
        raise ValueError('Positive observation max_frames required')
    try:
        session = _LiveSession(plan, events, commands, execute)
    except Exception as error:
        error.add_note('정책·장치 초기화 실패 · command_sent=False · 구동 시작 전')
        raise
    failed_report = False
    try:
        session.connect()
        if execute:
            # A command queued before this connection was ready cannot approve motion.
            verify_prepared_inputs(plan)
            session.check_deadline()
            session.phase = 'operator_approval'
            target = 'approval-' + uuid.uuid4().hex
            events({'kind': 'status', 'payload': {'episode_id': target,
                    'progress': {'policy_approval_target': target}}})
            approval = _await_policy_approval(events, commands, target)
            if approval is None:
                return StageResult('cancelled', (), 0, {'frames': 0, 'arm_commands': 0, 'command_sent': False})
            verify_prepared_inputs(plan)
            session.report['operator_approval'] = approval
            session.phase = 'policy_ready'
        if plan.stage == 'real_evaluation':
            return session.rollout(frames)
        for index in range(frames):
            if not session.tick(index, last_frame=index + 1 == frames):
                break
        return session.finish()
    except _PolicyCancelled:
        return session.cancel()
    except Exception as error:
        if session.phase == 'operator_approval' and getattr(error, 'code', None) == 'ARM_MOTION_NOT_APPROVED':
            raise  # No rollout started, leave the output path unused.
        with cleanup_step():
            session.record_failure(error)
            failed_report = plan.stage == 'real_evaluation'
        error.add_note(f"{session.phase} · command_sent={session.report['command_sent']} · "
                       f"정지={session.report.get('motion_stop', '확인 정보 없음')}")
        raise
    finally:
        with cleanup_step():
            closed = session.close()
            if failed_report and closed and session.report.get('command_effect') != 'unknown':
                stop = session.report.get('motion_stop')
                if (not stop and not session.report['command_sent'] and not session.report['torque_commands']
                        or stop and stop['state'] in ('held', 'unpowered')):
                    getattr(events, 'confirm_failed_output', lambda: None)()


class _LiveSession:
    """Own hardware, inference and recording for one approved or observation-only run."""

    def __init__(self, plan, events, commands, execute):
        self.plan = plan
        self.options = plan.effective_settings['execution']
        self.mode = self.options.get('mode')
        self.base = plan.stage == 'real_evaluation' and self.options.get('strategy') == 'base'
        self.measured_frames = 0
        self.control_ticks = 0
        self.holds = 0
        self.policy_actions = 0
        self.round_start_actions = 0
        self.events = events
        self.commands = commands
        self.execute = execute
        self.inference_limit = self.options.get('inference_timeout_s', 0.1)
        self.policy = None
        if plan.stage == 'real_evaluation':
            from ..learning.benchmark import InferenceBenchmark

            self.policy, self.pre, self.post, self.policy_record, self.contract = policy_bundle(plan)
            self.policy.reset()
            self.benchmark = InferenceBenchmark(window=1800 if self.base else None)
        self.device, self.cameras = open_inputs(plan)
        self.rows = []
        self.images = []
        self.stopped = False
        self.round_state = None
        self.episode_count = self.options.get('episodes', 1)
        self.resume_after_ns = None
        self.round_history = []
        self.publishing = False
        self.report = dict(
            mode=self.mode,
            hardware_connected=False,
            physical_verified=False,
            arm_commands=0,
            torque_commands=0,
            command_sent=False,
            frames=0,
        )
        self.connected_started = time.monotonic()
        self.started = None if plan.stage == 'real_evaluation' else self.connected_started
        self.warmup = None
        self.pending_inference = None
        self.inference_streak = self.activation_attempts = 0
        self.activation_wait = None
        self.skip_counts = {}
        self.round_skips = {}
        self.last_skip = None
        self.camera_streak = self.expiry_streak = 0
        self.camera_gap_after_send = False
        self.limit = self.options.get('timeout_s') if plan.stage == 'real_evaluation' else None
        self.recording = None
        self.policy_calibration = None
        self.actuation = None
        self.inference_worker = None
        self.last_goal_dispatch = None
        self.timing_span = None
        self.phase = 'device'
        if self.policy is not None:
            self.report.update(slow_inferences=0, inference_discards=0)
            if not self.execute:
                self.report['drive_checks_not_run'] = [
                    'operator_approval', 'command_calibration', 'warmup', 'activation',
                    'dispatch_freshness', 'tracking', 'stop_verification']

    def connect(self):
        if self.policy is not None:
            self._prepare_policy()
            self.inference_worker = _InferenceWorker()
        if self.execute:
            self._prepare_actuation()
        self.device.connect()
        self.report['hardware_connected'] = True
        for camera in self.cameras.values():
            camera.start()
        self.stability = Stability.for_device(self.device)
        wait_for_cameras(self.cameras, cancelled=self.check_deadline, timeout_s=self.limit or 6.,
                         progress=lambda message: self.events({'kind': 'log', 'payload': {'message': message}}))
        if self.execute:
            self._warm_policy()
            self._initial_feedback()

    def _initial_feedback(self):
        """Take a read-only, pre-approval sample, separate from the later dispatch read."""
        self.phase = 'initial_feedback'
        positions, interval = self.device.read()
        self.report['initial_feedback'] = dict(interval=interval, raw=dict(self.device.last_raw))
        feedback = self.actuation.check_feedback([positions[name] for name in JOINTS])
        self.report['initial_feedback'] = dict(feedback, interval=interval)
        if feedback['near_limit']:
            from .devices import describe_motor_margin

            warning = ', '.join(describe_motor_margin(name, feedback['joints'][name]) +
                                f" · 명령 여유 {feedback['joints'][name]['margin_rad']:.6f} rad"
                                for name in feedback['near_limit'])
            self.events({'kind': 'log', 'payload': {'level': 'warning', 'message':
                '승인 전 관절 한계 확인 · 한 제어 주기 이동량 이내 · ' + warning}})

    def _warm_policy(self):
        from ..learning.policy import infer, reset_inference

        self.phase = 'policy_warmup'
        self.warmup = dict(cold_ms=None, warm_chunk_ms=None, deadline_ms=self.inference_limit * 1000)
        dummy = {name: np.zeros((480, 640, 3), dtype=np.uint8) for name in ('side', 'wrist')}

        def probe():
            reset_inference(self.policy, self.pre, self.post)
            before = time.monotonic()
            _, _, batch = self._policy_input(np.zeros(len(JOINTS)), dummy)
            infer(self.policy, self.pre, self.post, batch, contract=self.contract)
            return (time.monotonic() - before) * 1000

        self.warmup['warm_probes_ms'] = []
        for sample in ('cold_ms', 'warm_chunk_ms', 'warm_chunk_ms'):
            before = time.monotonic()
            pending = self.inference_worker.submit(probe)
            while not pending.done():
                self.check_deadline()
                if time.monotonic() - before >= _WARMUP_PROBE_TIMEOUT_S:
                    raise self._timing_failure('policy_warmup', '정책 워밍업 응답 기한 초과',
                                               before, _WARMUP_PROBE_TIMEOUT_S * 1000)
                time.sleep(.003)
            self.check_deadline()
            self.warmup[sample] = pending.result()
            if sample == 'warm_chunk_ms':
                self.warmup['warm_probes_ms'].append(self.warmup[sample])
                if self.warmup[sample] <= self.warmup['deadline_ms']:
                    break
                self.events({'kind':'log', 'payload':{'level':'warning', 'message':
                    f"워밍업 {self.warmup[sample]:.1f} ms · 구동 전 빈 큐 재검사"}})
        reset_inference(self.policy, self.pre, self.post)
        warm, limit = self.warmup['warm_chunk_ms'], self.warmup['deadline_ms']
        if warm > limit:
            raise self._timing_failure('policy_warmup', f'warm 빈 큐 추론 {warm:.1f}ms > 기한 {limit:.1f}ms',
                                       None, limit, elapsed_ms=warm)

    def _prepare_policy(self):
        from ..data.real_evaluation import RealEvaluationRecording
        from ..data.native import digest
        from .effective_profile import pipeline_policy_adapter, log_pipeline_correction

        if not self.base:
            self.recording = RealEvaluationRecording(self.plan)
            self.recording.check_ownership = getattr(self.events, 'check_ownership', lambda: None)
        self.report['policy'] = {
            'identity': digest(self.policy_record),
            'step': self.policy_record.get('step'),
            'control_contract': self.contract,
        }
        self.grids = policy_camera_grids(self.plan.scene)
        self.report['policy_camera_projection_sha256'] = digest(self.grids)
        self.policy_calibration, correction = pipeline_policy_adapter(self.plan, self.device.precision_mapper)
        if self.recording is not None and self.execute and self.policy_calibration is not None:
            self.recording.real_to_sim = self.policy_calibration.real_to_sim
        self.report['joint_correction'] = correction
        log_pipeline_correction(self.events, correction)

    def _prepare_actuation(self):
        if self.policy_calibration is None:
            raise ValueError('Six-axis policy execution requires the active joint calibration')
        from .calibration import execution_urdf, joint_specs
        from .configuration import follower_command
        from .supervised import PolicyActuation

        command_id, mapper = follower_command(
            follower_view(self.plan.scene,self.device.precision_mapper.profile,self.plan.resolved_inputs)
            if 'calibration_configuration' in self.plan.resolved_inputs else self.plan.scene,
            self.device.precision_mapper,
            self.plan.resolved_inputs['device_command_calibration']['value'],
        )
        bounds = execution_command_bounds(
            mapper, {name: joint['limits'] for name, joint in joint_specs(execution_urdf(self.plan.scene)).items()}
        )
        delta = self.options.get('max_joint_delta_rad', 0.05)
        speed = self.options.get('max_joint_speed_rad_s', 0.5)
        step_limit = min(delta, speed * _CONTROL_PERIOD_S)
        self.actuation = PolicyActuation(self.device, bounds, step_limit)
        if set(self.cameras) != {'side', 'wrist'}:
            raise ValueError('Policy execution requires both live cameras')
        self.report['motion_limits'] = {
            'command_calibration_id': command_id,
            'joint_rad': bounds,
            'max_joint_delta_rad': delta,
            'max_joint_speed_rad_s': speed,
            'effective_delta_rad': step_limit,
            'inference_timeout_s': self.inference_limit,
            'initial_ramp_s': self.actuation.ramp_s,
            'max_tracking_error_rad': self.actuation.max_tracking_error_rad,
            'stop_behavior': 'hold_present_release_session_torque_on_disconnect',
        }
        self.check_deadline()

    @property
    def attempt_id(self):
        return f'real-evaluation-{self.recording.saved + 1}-attempt-{self.recording.attempt}'

    def _progress(self):
        return dict(real_eval_state=self.round_state, round=self.recording.saved + 1,
                    episodes=self.episode_count, attempt=self.recording.attempt,
                    target=self.attempt_id)

    def _round_status(self, state):
        self.round_state = state
        progress = self._progress()
        if state == 'approval':
            # A command issued with the waiting target cannot authorize motion.
            progress.update(attempt_id=self.attempt_id, target='approval-' + uuid.uuid4().hex)
        self.events({'kind': 'status', 'payload': {
            'episode_id': progress['target'], 'progress': progress}})
        return progress['target']

    def _acknowledge(self, command, *, reason=None, tick=None):
        if command is None:
            return
        payload = dict(command_id=command['command_id'], status='rejected' if reason else 'completed')
        if reason:
            payload['reason'] = reason
        elif tick is not None:
            payload['applied_tick'] = tick
        self.events({'kind': 'command_ack', 'payload': payload})

    def _diagnostic(self, stage, started=None, deadline_ms=None, **detail):
        if getattr(self, 'last_goal_dispatch', None) is not None:
            gap = (time.monotonic() - self.last_goal_dispatch) * 1000
            limit = _LIVE_FRAME_AGE_NS / 1e6
            detail.update(control_gap_ms=gap, control_gap_limit_ms=limit, remaining_control_ms=max(0., limit - gap))
        return dict(stage=stage, round=None if getattr(self, 'base', False) else self.recording.saved + 1, episodes=None if getattr(self, 'base', False) else self.episode_count,
                    elapsed_ms=None if started is None else (time.monotonic() - started) * 1000,
                    deadline_ms=deadline_ms, signed_skew_ms=None, age_ms=None,
                    consecutive_skips=max(self.camera_streak, self.expiry_streak, getattr(self, 'inference_streak', 0)),
                    round_arm_commands=self.report['arm_commands']) | detail

    @staticmethod
    def _diagnostic_message(message, diagnostic):
        elapsed, deadline = diagnostic['elapsed_ms'], diagnostic['deadline_ms']
        timing = '' if elapsed is None else f' · 경과 {elapsed:.1f}ms' + (
            '' if deadline is None else f' / 기한 {deadline:g}ms')
        packet = ''.join(f' · {name} {diagnostic[name]:+.1f}ms'
                         for name in ('signed_skew_ms', 'age_ms') if diagnostic[name] is not None)
        if 'remaining_control_ms' in diagnostic:
            timing += (f" · 제어 공백 {diagnostic['control_gap_ms']:.1f}ms"
                       f" · 복구 잔여 {diagnostic['remaining_control_ms']:.1f}ms")
        if trigger := diagnostic.get('stop_trigger'):
            timing += f" · 중단 {trigger}"
        if diagnostic.get('skip_limit'):
            timing += f" · 연속 한도 {diagnostic['skip_limit']}회"
        scope = 'Base' if diagnostic['round'] is None else f"회차 {diagnostic['round']}/{diagnostic['episodes']}"
        return (f"{scope} · {diagnostic['stage']} · {message}"
                f"{timing}{packet} · 연속 스킵 {diagnostic['consecutive_skips']} · 전송 {diagnostic['round_arm_commands']}")

    def _timing_failure(self, stage, message, started=None, deadline_ms=None, **detail):
        diagnostic = self._diagnostic(stage, started, deadline_ms, **detail)
        self.report['failure_diagnostic'] = diagnostic
        return TimeoutError(self._diagnostic_message(message, diagnostic))

    def _confirm_rest(self):
        started = time.monotonic()
        result = self.stop_actuation()
        if not self.execute:
            return
        self.phase = 'policy_stop'
        detail = dict(samples=0, span_rad=None)

        def diagnostic():
            result = self._diagnostic('S03', started, _STOP_SAMPLE_LIMIT * _CONTROL_PERIOD_S * 1000,
                                      sample_limit=_STOP_SAMPLE_LIMIT, span_limit_rad=_STOP_SPAN_RAD, **detail)
            self.report['stop_diagnostic'] = result
            return result

        def stop_error(message):
            evidence = diagnostic()
            evidence['error'] = message
            self.report.setdefault('failure_diagnostic', evidence)
            span = evidence['span_rad']
            return DeviceError('policy_stop', self._diagnostic_message(
                f'정지 미확인 · {message} · 축별 span(rad) {span}', evidence), effect='unknown')
        if (result and result['state'] not in ('held', 'unpowered')) or (
                self.report['command_sent'] and not result):
            raise stop_error('Follower hold unconfirmed: ' + '; '.join((result or {}).get('errors', [])))
        # A hold register acknowledges a goal. Require three distinct, stationary
        # encoder samples over two control periods before authorizing rearrangement.
        samples = []
        before = -1
        for index in range(_STOP_SAMPLE_LIMIT):
            if index:
                time.sleep(_CONTROL_PERIOD_S)
            try:
                positions, interval = self.device.read()
                sample = [positions[key] for key in JOINTS]
                stamp = interval['end']['monotonic_ns']
                if type(stamp) is not int or stamp <= before or not np.isfinite(sample).all():
                    raise ValueError('Invalid stop feedback')
            except Exception as error:
                raise stop_error(str(error)) from error
            samples.append(sample)
            before = stamp
            detail['samples'] = index + 1
            if len(samples) >= 3:
                span = np.ptp(samples[-3:], axis=0)
                detail['span_rad'] = dict(zip(JOINTS, span.tolist()))
                if np.all(span <= _STOP_SPAN_RAD):
                    self.report['stop_verified'] = True
                    diagnostic()
                    return
        raise stop_error('Follower is not stationary')

    def _await_next_round(self):
        self._round_status('waiting')
        while True:
            batch = list(self.commands())
            chosen = next((c for c in batch if c['kind'] == 'cancel'), None)
            if chosen is None:
                chosen = next((c for c in batch if c.get('episode_id') == self.attempt_id
                               and _episode_transition('waiting', c['kind']) == 'starting'), None)
            for command in batch:
                if command is not chosen:
                    self._acknowledge(command, reason='Waiting for a new episode start')
            if chosen is not None:
                self._acknowledge(chosen)
                if chosen['kind'] == 'cancel':
                    return False
                if self.execute:
                    from ..recipe import verify_prepared_inputs

                    # Later failures still need to finalize the already published run.
                    self.phase = 'round_approval'
                    self.report.pop('operator_approval', None)
                    verify_prepared_inputs(self.plan)
                    self._initial_feedback()
                    self.check_deadline()
                    target = self._round_status('approval')
                    approval = _await_policy_approval(self.events, self.commands, target)
                    if approval is None:
                        return False
                    verify_prepared_inputs(self.plan)
                    self.report['operator_approval'] = approval
                    self.phase = 'policy_ready'
                return True
            time.sleep(.015)

    def rollout(self, frames):
        if self.base:
            self.started = time.monotonic()
            try:
                while True:
                    self.check_deadline()
                    if not self.tick(self.control_ticks, last_frame=False):
                        break
            except _DurationReached:
                self.base_elapsed = time.monotonic() - self.started
                self._confirm_rest()
            self.update_report()
            return self._result('cancelled' if self.stopped else 'completed')
        while True:
            self.started = time.monotonic()
            self._round_status('recording')
            command = None
            try:
                index = 0
                while index < frames:
                    if not self.tick(index, last_frame=index + 1 == frames):
                        return self.cancel()
                    if not self.inference_streak:
                        index += 1
                if self.poll_stop():
                    return self.cancel()
            except _RoundEnd as end:
                command = end.command
                # A command can arrive while inference is pending. Only complete
                # rows have synchronized recording data and policy outputs.
                self.rows = list(self.recording.rows)
            discard = command is not None and command['kind'] == 'discard'
            try:
                self._confirm_rest()
                self._round_status('discarding' if discard else 'saving')
                self.update_report()
                if not discard and self.recording.saved + 1 == self.episode_count:
                    result = self._result('completed')
                    self._acknowledge(command, tick=max(0, len(self.rows)-1))
                    return result
                self.publishing = True
                self.recording.commit_episode(self.report, discard=discard)
                self.publishing = False
                if not discard:
                    from ..data.publication import publish_event
                    publish_event(self.recording.owner, f'real-evaluation-{self.recording.saved}', self.events)
                self._acknowledge(command, tick=max(0, len(self.rows)-1))
            except Exception as error:
                self._acknowledge(command, reason=str(error))
                raise
            self.round_history.append(dict(frames=len(self.recording.rows), discarded=discard,
                                           arm_commands=self.report['arm_commands'],
                                           policy_actions=self.policy_actions - self.round_start_actions,
                                           execution_outcome=self.report.pop('execution_outcome', None),
                                           initial_feedback=self.report.pop('initial_feedback', None),
                                           stop_diagnostic=self.report.get('stop_diagnostic'),
                                           inference_benchmark=self._benchmark_summary()))
            self.recording.close_media()
            self.recording.new_attempt()
            self.rows = []
            self.round_start_actions = self.policy_actions
            self.report.update(frames=0, observations=[], arm_commands=0, command_sent=False)
            self.report['prior_attempts'] = self.round_history
            self.report.pop('stop_verified', None)
            self.report.pop('motion_stop', None)
            self.report.pop('stop_diagnostic', None)
            self.started = None
            if self.pending_inference is not None and wait([self.pending_inference], timeout=1).not_done:
                raise TimeoutError('Prior episode inference has not stopped')
            self.pending_inference = None
            if not self._await_next_round():
                self.stopped = True
                return self.cancel()
            from ..learning.benchmark import InferenceBenchmark
            from ..learning.policy import reset_inference

            reset_inference(self.policy, self.pre, self.post)
            self.benchmark = InferenceBenchmark()
            self.resume_after_ns = time.monotonic_ns()
            self.last_goal_dispatch = self.timing_span = None
            self.stability = Stability.for_device(self.device)
            self.round_skips = {}
            self.camera_streak = self.expiry_streak = 0
            self.last_skip = None
            self.camera_gap_after_send = False
            self.inference_streak = self.activation_attempts = 0
            self.activation_wait = None
            self.round_state = 'starting'
            if self.execute:
                self._prepare_actuation()

    def stop_actuation(self):
        if self.actuation is None:
            return None
        result = self.actuation.stop()
        self.report['torque_commands'] = self.device.torque_commands
        if result is not None:
            self.report['motion_stop'] = result
            if result['state'] not in ('held', 'unpowered'):
                self.report['command_effect'] = 'unknown'
                self.report.pop('stop_verified', None)
                self.report.setdefault('stop_diagnostic', self._diagnostic(
                    'S03', samples=0, error='정지 미확인 · ' + ', '.join(result['errors'])))
        return result

    def poll_stop(self):
        pending = list(self.commands())
        cancel = any(c['kind'] == 'cancel' for c in pending)
        ending = None
        for command in pending:
            kind = command['kind']
            if cancel and kind != 'cancel':
                self._acknowledge(command, reason='Cancel takes priority')
                continue
            if (self.round_state == 'recording' and command.get('episode_id') == self.attempt_id
                    and _episode_transition(self.round_state, kind) in ('saving', 'discarding')):
                if ending is None and (kind == 'discard' or self.recording.rows):
                    ending = command
                else:
                    self._acknowledge(command, reason='No completed frame or transition already pending')
                continue
            if kind == 'cancel':
                self.stopped = True
                try:
                    if self.execute and self.report['hardware_connected']:
                        self._confirm_rest()
                    else:
                        self.stop_actuation()
                except Exception as error:
                    self._acknowledge(command, reason=str(error))
                    raise
                self._acknowledge(command)
            else:
                self.events(
                    {
                        'kind': 'command_ack',
                        'payload': {
                            'command_id': command['command_id'],
                            'status': 'rejected',
                            'reason': 'Only cancel is accepted during live operation',
                        },
                    }
                )
        if ending is not None:
            raise _RoundEnd(ending)
        return self.stopped

    def check_deadline(self):
        if self.poll_stop():
            raise _PolicyCancelled
        if getattr(self, 'base', False) and self.started is not None and time.monotonic() - self.started >= self.options['duration_s']:
            raise _DurationReached
        if self.started is not None and self.limit is not None and time.monotonic() - self.started >= self.limit:
            raise TimeoutError('Real Evaluation session deadline exceeded')
        if (self.execute and self.actuation.active and self.last_goal_dispatch is not None
                and time.monotonic() >= self.last_goal_dispatch + _LIVE_FRAME_AGE_NS / 1e9):
            pending = self.pending_inference
            last = self.last_skip or {}
            stage = 'L06' if pending is not None and not pending.done() else 'L08'
            if self.phase == 'camera':
                stage = 'L03'
            error = self._timing_failure(
                stage, '마지막 유효 제어 이후 복구 기한 초과', self.last_goal_dispatch,
                _LIVE_FRAME_AGE_NS / 1e6, stop_trigger='K21', phase=self.phase,
                last_skip_stage=last.get('stage'), last_skip_reason=last.get('reason'),
                skip_limit=last.get('skip_limit'))
            self.stop_actuation()
            raise error

    def wait_until(self, deadline):
        while (remaining := deadline - time.monotonic()) > 0:
            self.check_deadline()
            time.sleep(min(0.003, remaining))

    def tick(self, index, *, last_frame):
        if self.limit is not None and time.monotonic() - self.started >= self.limit:
            raise TimeoutError('Observation timeout before requested frame count')
        begin = time.monotonic()
        if self.policy is not None:
            self.timing_span = self.benchmark.frame()
        if self.poll_stop():
            return False
        try:
            row, rgb = self._observe(index)
        except _CameraFramePending as error:
            if not self.execute or not self.actuation.active:
                raise
            self.expiry_streak = 0
            self.camera_streak += 1
            self.camera_gap_after_send |= self.report['command_sent']
            self._skip('L03', error, begin, self.camera_streak, _CAMERA_SKIP_LIMIT)
            self._publish_tick(index)
            self.wait_until(begin + _CONTROL_PERIOD_S)
            return True
        self.camera_streak = 0
        self.measured_frames += 1
        if not self.base or not self.rows:
            self.rows.append(row)
        if self.policy is not None:
            try:
                self._policy_tick(row, rgb)
            except _LateInference as late:
                self.inference_streak += 1
                self.camera_gap_after_send |= self.report['command_sent']
                self.timing_span.finish()
                self._skip(late.stage, late, begin, self.inference_streak, 2)
                if not self.base:
                    self.rows.pop()  # No usable policy output.
                self._publish_tick(index)
                self.wait_until(begin + _CONTROL_PERIOD_S)
                return True
        if self.recording is not None:
            self.recording.add(row, rgb)
        if rgb:
            if self.mode == 'live_capture':
                self.images.append(rgb)
            from ..data import video

            if video._preview_sink is not None:
                elapsed = (row['timestamp_ns'] - self.rows[0]['timestamp_ns']) / 1e9
                for name, image in rgb.items():
                    video._preview_sink(name, image, index, elapsed, 0)
        self._publish_tick(index)
        if self.limit is not None and time.monotonic() - self.started >= self.limit:
            raise TimeoutError('Observation exceeded requested timeout')
        if not last_frame:
            if self.execute:
                if (row['policy_queue_depth'] or row.get('command_kind') == 'initial_hold') and self.last_goal_dispatch is not None:
                    begin = max(begin, self.last_goal_dispatch)
                self.wait_until(begin + _CONTROL_PERIOD_S)
            else:
                time.sleep(max(0, _CONTROL_PERIOD_S - (time.monotonic() - begin)))
        return True

    def _publish_tick(self, index):
        self.control_ticks += 1
        self.events(
            {
                'kind': 'status',
                'payload': {
                    'tick': index,
                    **({'episode_id': self.attempt_id} if self.round_state else {}),
                    'progress': {**(self._progress() if self.round_state else {}), 'measured_frames': self.measured_frames if self.base else len(self.rows),
                                 'arm_commands': self.report['arm_commands'], 'holds': self.holds,
                                 'policy_actions': self.policy_actions},
                },
            }
        )

    def _skip(self, stage, error, started, streak, limit):
        from ..learning.policy import reset_inference

        details = error.diagnostic
        reason = details['reason']
        self.round_skips[reason] = self.round_skips.get(reason, 0) + 1
        self.skip_counts[reason] = self.skip_counts.get(reason, 0) + 1
        self.last_skip = self._diagnostic(stage, started, details.get('limit_ms'),
                                          consecutive_skips=streak, skip_limit=limit, **details)
        # Alternating L03/L08 failures must not restart the recovery budget.
        if self.last_goal_dispatch is None and self.actuation.active:
            self.stop_actuation()
            raise self._timing_failure(stage, '활성화 이후 유효한 목표 전송 시각을 확인할 수 없습니다')
        if streak >= limit or self.last_skip.get('remaining_control_ms') == 0:
            self.last_skip['stop_trigger'] = (
                'K21' if self.last_skip.get('remaining_control_ms') == 0 else 'consecutive_skips')
            self.report['failure_diagnostic'] = self.last_skip
            self.stop_actuation()
            raise TimeoutError(self._diagnostic_message(str(error), self.last_skip)) from error
        # The next goal must be inferred from a fresh observation, including
        # for policies that would otherwise consume a cached action chunk.
        reset_inference(self.policy, self.pre, self.post)
        if stage != 'L03':
            # A rejected prediction must not consume the same camera pair on retry.
            self.resume_after_ns = time.monotonic_ns()

    def _observe(self, index):
        if self.policy is None:
            return self._read_observation(index)
        started = time.monotonic()
        deadline = started + _LIVE_FRAME_AGE_NS / 1e9
        may_resample = not self.execute or not self.actuation.active
        retry = None
        while True:
            try:
                result = self._read_observation(index)
            except _CameraFramePending as error:
                if not may_resample:
                    raise
                now = time.monotonic()
                if now >= deadline:
                    raise self._timing_failure('L03', str(error), started, _LIVE_FRAME_AGE_NS / 1e6,
                                               **error.diagnostic) from error
                retry = error
                self.wait_until(min(deadline, now + _CONTROL_PERIOD_S))
            except _CameraTimingError as error:
                raise self._timing_failure('L03', str(error), started, error.diagnostic['limit_ms'],
                                           **error.diagnostic) from error
            except DeviceError as error:
                if error.phase != 'camera_read':
                    raise
                diagnostic = self._diagnostic('L03', started, reason='camera_read', camera=getattr(error, 'camera', None))
                self.report['failure_diagnostic'] = diagnostic
                raise DeviceError(error.phase, self._diagnostic_message(error.message, diagnostic),
                                  effect=error.effect, cleanup=error.cleanup) from error
            else:
                if retry is not None and time.monotonic() > deadline:
                    raise self._timing_failure('L03', str(retry), started, _LIVE_FRAME_AGE_NS / 1e6,
                                               **retry.diagnostic) from retry
                return result

    def _read_observation(self, index):
        self.phase = 'device'
        q, interval = self.device.read()
        t = interval['end']['monotonic_ns']
        if self.execute and not np.isfinite([q[name] for name in JOINTS]).all():
            raise ValueError('Nonfinite Follower joint observation')
        rgb = {}
        timing = {}
        pending = None
        self.phase = 'camera'
        for name, camera in self.cameras.items():
            try:
                packet = camera.nearest(t)
                if packet is None:
                    raise _CameraFramePending(name + ': no frame', camera=name, reason='missing_frame')
                stamp = packet['read_end']['monotonic_ns']
                now = time.monotonic_ns()
                if self.policy is not None:
                    require_policy_camera_time(name, stamp, t, now=now)
                    if self.resume_after_ns is not None and stamp <= self.resume_after_ns:
                        raise _CameraFramePending(name + ': camera frame predates episode start', camera=name,
                                                  reason='pre_episode_frame', signed_skew_ms=(stamp-t)/1e6,
                                                  age_ms=(now-stamp)/1e6)
            except _CameraFramePending as error:
                pending = pending or error
                continue
            except DeviceError as error:
                error.camera = name
                raise
            eligible = abs(stamp - t) <= _CAMERA_JOINT_SKEW_NS and 0 <= now - stamp <= _LIVE_FRAME_AGE_NS
            if self.execute and (packet['rgb'].shape != (480, 640, 3) or packet['rgb'].dtype != np.uint8):
                raise ValueError(name + ': invalid live RGB frame')
            rgb[name] = packet['rgb']
            timing[name] = {
                'timestamp_ns': stamp,
                'read_start_ns': packet['read_start']['monotonic_ns'],
                'sequence': packet['sequence'],
                'joint_skew_ns': stamp - t,
                'eligible': eligible,
            }
        if pending is not None:
            raise pending
        self.stability.add(t, q)
        row = dict(
            id='sample_' + str(index),
            timestamp_ns=t,
            q_measured=[q[n] for n in JOINTS],
            raw=dict(self.device.last_raw),
            camera_timing=timing,
            feedback_interval=interval,
            command_sent=False,
            command_applied=False,
            stability=self.stability.assess(),
        )
        return row, rgb

    def _policy_input(self, measured, rgb):
        from real2sim_builder.cameras import rectify_rgb
        from ..learning.policy import observation_batch

        observation = self.policy_calibration.real_to_sim(measured).tolist() if self.policy_calibration else measured
        pixels = {name: rectify_rgb(image, self.grids[name], cached=True) for name, image in rgb.items()}
        batch = observation_batch(observation, pixels, joint_order=JOINTS, task=self.options.get('task_instruction'))
        return observation, pixels, batch

    @staticmethod
    def _packet_diagnostic(row, now):
        cameras = {name: dict(signed_skew_ms=camera['joint_skew_ns'] / 1e6,
                              age_ms=(now - camera['timestamp_ns']) / 1e6)
                   for name, camera in row['camera_timing'].items()}
        name = max(cameras, key=lambda key: cameras[key]['age_ms'], default=None)
        return dict(camera_timing=cameras, policy_joint_age_ms=(now - row['timestamp_ns']) / 1e6,
                    **cameras.get(name, {}))

    def _policy_tick(self, row, rgb):
        from ..learning.policy import action_queue_depth, infer
        from .supervised import ActivationUnstable, PolicyFeedbackExpired

        self.phase = 'policy'
        inference_start = time.monotonic()
        with self.timing_span.measure('preprocessing'):
            observation, pixels, batch = self._policy_input(row['q_measured'], rgb)
        row['policy_observation_model_rad'] = observation
        predict = partial(
            infer, self.policy, self.pre, self.post, batch, contract=self.contract, timing=self.timing_span
        )
        try:
            action = self._await_action(predict, inference_start, row)
        except TimeoutError as error:
            if isinstance(error, _LateInference) or self.report.get('failure_diagnostic', {}).get('stage') in ('L06', 'L08'):
                self.report['inference_discards'] += 1
                self.report['slow_inferences'] += int(time.monotonic() - inference_start >= _INFERENCE_WARNING_S)
            raise
        self.inference_streak = 0
        elapsed = time.monotonic() - inference_start
        self.report['slow_inferences'] += int(elapsed >= _INFERENCE_WARNING_S)
        self.timing_span.record_ms('policy_input_to_action', elapsed * 1000)
        row.update(
            policy_action_model_rad=action.tolist(),
            inference_s=elapsed,
            observation_latency_s=(time.monotonic_ns() - row['timestamp_ns']) / 1e9,
            policy_queue_depth=action_queue_depth(self.policy),
        )
        if self.policy_calibration:
            with self.timing_span.measure('postprocessing'):
                row['real_command_preview_rad'] = self.policy_calibration.sim_to_real(action).tolist()
        if self.execute:
            dispatch_started = time.monotonic()
            expired = None
            try:
                self._dispatch_goal(row)
            except PolicyFeedbackExpired as error:
                expired = error
            except (TimeoutError, _RoundEnd, _PolicyCancelled, DeviceError):
                if self.recording is not None and row['command_sent']:
                    self.recording.offer_policy_rgb(pixels)
                    self.recording.add(row, rgb)
                raise
            except ActivationUnstable as error:
                self.activation_attempts += 1
                if self.activation_wait is None:
                    self.activation_wait = dispatch_started
                if self.activation_attempts >= 3 or time.monotonic() - self.activation_wait >= .2:
                    raise self._timing_failure('L11', str(error), self.activation_wait, 200) from error
                self.report['activation_retry'] = str(error)
                self.report['activation_retries'] = self.report.get('activation_retries', 0) + 1
                from ..learning.policy import reset_inference
                reset_inference(self.policy, self.pre, self.post)
                row['policy_queue_depth'] = 0
                self.timing_span.finish()
                if self.recording is not None:
                    self.recording.offer_policy_rgb(pixels)
                return
            try:
                if expired is None:
                    self.expiry_streak = 0
                    if row.get('command_kind') == 'initial_hold':
                        # The first real observation was a dry inference.
                        from ..learning.policy import reset_inference
                        reset_inference(self.policy, self.pre, self.post)
                        row['policy_queue_depth'] = 0
                        self.resume_after_ns = time.monotonic_ns()
                    if self.camera_gap_after_send:
                        if self.recording is not None and not self.recording.promotion_error:
                            self.recording.promotion_error = '전송 사이 누락된 카메라 틱 · 연속 전송 구간 아님'
                        self.camera_gap_after_send = False
                else:
                    self.expiry_streak += 1
                    self._skip('L08', expired, dispatch_started, self.expiry_streak, _COMMAND_SKIP_LIMIT)
                    row['policy_queue_depth'] = action_queue_depth(self.policy)
                if self.recording is not None:
                    self.recording.offer_policy_rgb(pixels)
                self.check_deadline()
            except (_RoundEnd, _PolicyCancelled, TimeoutError, DeviceError):
                self.timing_span.finish()
                if self.recording is not None:
                    self.recording.add(row, rgb)
                raise
        self.timing_span.finish()

    def _await_action(self, predict, inference_start, row):
        # Observing has a session deadline and cancellation, but no motor deadline.
        inference_deadline = inference_start + self.inference_limit if self.execute else None

        def expired(stage, message):
            details = self._packet_diagnostic(row, time.monotonic_ns())
            details.update(reason='inference_expired', limit_ms=self.inference_limit * 1000)
            return _LateInference(stage, message, details)

        self.check_deadline()
        if self.execute and time.monotonic() >= inference_deadline:
            raise expired('L05', 'Policy preprocessing deadline exceeded')
        pending = self.pending_inference = self.inference_worker.submit(predict)
        # Drain a late call before reset. This never extends action validity.
        drain_deadline = inference_start + _LIVE_FRAME_AGE_NS / 1e9
        if self.last_goal_dispatch is not None:
            drain_deadline = min(drain_deadline, self.last_goal_dispatch + _LIVE_FRAME_AGE_NS / 1e9)
        while not pending.done():
            self.check_deadline()
            if self.execute and time.monotonic() >= drain_deadline:
                raise self._timing_failure('L06', 'Policy inference deadline exceeded', inference_start,
                                           self.inference_limit * 1000, stop_trigger='inference_not_responding',
                                           recovery_limit_ms=(drain_deadline-inference_start)*1000,
                                           **self._packet_diagnostic(row, time.monotonic_ns()))
            time.sleep(.003)
        self.check_deadline()
        self.pending_inference = None
        action = np.asarray(pending.result()[0])
        if action.shape != (6,) or action.dtype.kind not in 'fiu' or not np.isfinite(action).all():
            raise ValueError('Nonfinite or invalid six-axis Policy action')
        if self.execute and time.monotonic() >= inference_deadline:
            raise expired('L06', 'Policy inference deadline exceeded')
        return action

    def _dispatch_goal(self, row):
        from .supervised import PolicyFeedbackExpired

        target = np.asarray(row['real_command_preview_rad'], dtype=float)
        if target.shape != (6,) or not np.isfinite(target).all():
            raise ValueError('Nonfinite or invalid inverse-calibrated Follower target')
        self.check_deadline()
        self.phase = 'command'
        if self.last_goal_dispatch is not None:
            self.wait_until(self.last_goal_dispatch + _CONTROL_PERIOD_S)
        self.check_deadline()
        decoded, command_feedback = self.device.read()
        command_q = np.array([decoded[name] for name in JOINTS])
        if not np.isfinite(command_q).all():
            raise ValueError('Nonfinite Follower command feedback')
        command_end = command_feedback['end']['monotonic_ns']
        if type(command_end) is not int:
            raise ValueError('Invalid Follower command feedback timestamp')
        dispatch_started = None
        holding = not self.actuation.active

        def confirmed(started, goal):
            self.last_goal_dispatch = started
            self.holds += int(holding)
            self.policy_actions += int(not holding)
            self.activation_wait = None
            self.benchmark.command_dispatched()
            row.update(command_kind='initial_hold' if holding else 'policy',
                       command_feedback_model_rad=command_q.tolist(), command_feedback_interval=command_feedback,
                       encoded_follower_target_rad=goal.tolist(), command_sent=True, command_applied='unverified')
            self.report.update(arm_commands=self.report['arm_commands'] + 1, command_sent=True)

        def check_freshness():
            nonlocal dispatch_started
            self.check_deadline()
            now = time.monotonic_ns()
            if self.activation_wait is not None and not self.actuation.active and time.monotonic() - self.activation_wait >= .2:
                raise self._timing_failure('L11', '활성화 전 안정 자세 확인 기한 초과', self.activation_wait, 200)
            ages = {'command_joint': now - command_end, 'policy_joint': now - row['timestamp_ns']}
            ages.update({name: now - camera['timestamp_ns'] for name, camera in row['camera_timing'].items()})
            expired = next((name for name, age in ages.items()
                            if age > (_COMMAND_FEEDBACK_AGE_NS if name == 'command_joint' else _LIVE_FRAME_AGE_NS)), None)
            if min(ages.values()) < 0 or expired is not None:
                diagnostic = self._packet_diagnostic(row, now)
                diagnostic['input_age_ms'] = {name: age / 1e6 for name, age in ages.items()}
                if min(ages.values()) < 0:
                    raise self._timing_failure('L08', 'Future Camera or Follower timestamp before Policy goal',
                                               reason='future_timestamp', **diagnostic)
                limit = _COMMAND_FEEDBACK_AGE_NS if expired == 'command_joint' else _LIVE_FRAME_AGE_NS
                diagnostic.update(reason='command_feedback_expired', expired_input=expired,
                                  age_ms=ages[expired] / 1e6, limit_ms=limit / 1e6)
                raise PolicyFeedbackExpired(f'{expired}: Camera or Follower feedback expired before Policy goal',
                                            diagnostic)
            dispatch_started = time.monotonic()

        def guard():
            # A verified hold precedes torque enable. Count it once at activation,
            # or when a guard interrupts activation before the torque write.
            hold = self.actuation.activation_hold if holding and not row['command_sent'] else None
            if hold and self.actuation.active:
                confirmed(*hold)
            try:
                check_freshness()
            except Exception as error:
                # Base expiry and lost UI supervision also interrupt this guard.
                # Account only for a verified readback, then propagate the stop.
                if hold and self.actuation.activation_pending:
                    confirmed(*hold)
                    if isinstance(error, PolicyFeedbackExpired):
                        # Never retry a partially activated bus. PolicyActuation.send stops on this error.
                        raise self._timing_failure('L08', '홀드 확인 후 활성화 중 관측 만료 · 재시도 중단',
                                                   hold[0], error.diagnostic['limit_ms'], **error.diagnostic) from error
                raise

        with self.timing_span.measure('command_delivery'):
            guard()
            goal = self.actuation.send(target, command_q, guard)
        if not holding:
            confirmed(dispatch_started, goal)

    def finish(self):
        stop_result = self.stop_actuation()
        if stop_result and stop_result['state'] == 'unknown':
            raise DeviceError('policy_stop', '; '.join(stop_result['errors']), effect='unknown')
        self.update_report()
        if self.mode == 'live_capture' and not self.stopped:
            self._save_capture()
        elif self.recording is None:
            self.plan.output_path.mkdir()
        return self._result('cancelled' if self.stopped else 'completed')

    def update_report(self):
        elapsed = time.monotonic() - self.started
        if self.execute:
            self.report['execution_outcome'] = (
                'policy_actions_sent' if self.policy_actions > self.round_start_actions else 'no_policy_action')
        self.report.update(
            frames=len(self.rows),
            observations=self.rows,
            identity=self.device.identity,
            mapping=self.device.precision_mapper.metadata(),
            camera_metadata={n: c.metadata for n, c in self.cameras.items()},
            elapsed_s=elapsed,
            measured_hz=len(self.rows) / elapsed if elapsed > 0 else None,
            status='cancelled'
            if self.stopped
            else ('EXECUTION_COMPLETED' if self.execute else 'HARDWARE_READ_VERIFIED'),
        )
    def _save_capture(self):
        from ..recipe import _plain
        from .capture import save_session, prepare_snapshot

        if set(self.cameras) != {'side', 'wrist'}:
            raise ValueError('Live Capture requires both cameras')
        if 'robot_model' not in self.plan.resolved_inputs:
            raise ValueError('Explicit portable robot_model required')
        model = Path(self.plan.resolved_inputs['robot_model']['path'])
        from ..data.native import file_sha256

        if file_sha256(model) != self.device.profile['urdf_sha256']:
            raise ValueError('Capture model differs from Precision mapping')
        last = self.rows[-1]
        state = {
            'joint_names': list(JOINTS),
            'sim_joint_mapping': self.device.precision_mapper.metadata(),
            'precision_observation_only': True,
            'sent_target': None,
            'physical_q_measured': last['q_measured'],
            'precision_raw_feedback': {'follower': last['raw']},
            'hardware': {'follower': {'motor_specs': self.device.motor_specs}},
            'measured_samples': [
                {'timestamp_ns': r['timestamp_ns'], 'q_measured': r['q_measured'], 'raw': r['raw']} for r in self.rows
            ],
            'real_stability': last['stability'],
            'timestamps': {
                'follower': last['feedback_interval'],
                'real_cameras': {
                    'real_' + n: {
                        'read_start': {'monotonic_ns': p['read_start_ns']},
                        'read_end': {'monotonic_ns': p['timestamp_ns']},
                        'sequence': p['sequence'],
                    }
                    for n, p in last['camera_timing'].items()
                },
            },
        }
        try:
            _, _, warnings = prepare_snapshot(
                state,
                {'real_' + n: rgb for n, rgb in self.images[-1].items()},
                {'cameras': {n: {'resolution': [640, 480]} for n in self.cameras}},
            )
            self.report['snapshot_quality'] = {
                'eligible': not warnings,
                'warnings': warnings,
                'physical_calibration_verified': False,
            }
        except ValueError as error:
            self.report['snapshot_quality'] = {
                'eligible': False,
                'reason': str(error),
                'physical_calibration_verified': False,
            }
        metadata = {
            'hardware_identity': self.device.identity,
            'hardware_synchronized': False,
            'command_source': 'observation_only_no_training_action',
            'camera_metadata': self.report['camera_metadata'],
        }
        if self.plan.scene is not None:
            from ..data.native import digest

            metadata.update(
                scene_identity=_plain(self.plan.scene_identity),
                calibration_sha256=digest(_plain(self.plan.scene.calibration)),
            )
        save_session(
            self.plan.output_path,
            model=model,
            mapping=self.device.precision_mapper.metadata(),
            samples=self.rows,
            images=self.images,
            metadata=metadata,
            scene=self.plan.scene,
        )

    def cancel(self):
        self.stop_actuation()
        self.report.update(status='cancelled', frames=len(self.rows), observations=self.rows)
        if self.recording is None and not self.base:
            getattr(self.events, 'check_ownership', lambda: None)()
            self.plan.output_path.mkdir()
        return self._result('cancelled')

    def record_failure(self, error):
        self.stop_actuation()
        if hasattr(error, 'feedback_failure'):
            self.report['feedback_failure'] = dict(error.feedback_failure, phase=self.phase,
                                                   reported_monotonic_ns=time.monotonic_ns())
        if getattr(self.actuation, 'activation_pending', False) and self.actuation.activation_hold:
            self.report['activation_hold_readback_rad'] = self.actuation.activation_hold[1].tolist()
        if getattr(error, 'effect', None) == 'unknown' or getattr(self.actuation, 'activation_pending', False):
            self.report['command_effect'] = 'unknown'
        self.report.update(
            status='FAILED',
            frames=len(self.rows),
            elapsed_s=time.monotonic() - (self.connected_started if self.started is None else self.started),
            observations=self.rows,
            error=str(error),
            failure_reason='timeout' if isinstance(error, TimeoutError) else self.phase + '_error',
        )
        if self.publishing:
            self.recording.check_output()
            self._report_benchmark()
            atomic_json(self.plan.output_path / 'hardware-report.json', self.report)
            atomic_json(self.plan.output_path / 'inference_benchmark.json', self.report['inference_benchmark'])
            return
        if self.recording is None and not self.base:
            getattr(self.events, 'check_ownership', lambda: None)()
            self.plan.output_path.mkdir()
            # A failure before recorder construction still owns this newly created directory.
            getattr(self.events, 'check_ownership', lambda: None)()
        self._save_report()

    def _result(self, status):
        from ..run import StageResult

        saved = self._save_report()
        if self.round_history or self.episode_count > 1:
            self.recording.check_output()
            self.report.update(completed_episodes=saved, requested_episodes=self.episode_count)
            atomic_json(self.plan.output_path / 'hardware-report.json', self.report)
        summary = {key: self.report[key] for key in ('frames', 'arm_commands', 'command_sent', 'control_ticks', 'holds', 'policy_actions')}
        if self.round_history:
            summary.update(completed_episodes=saved, requested_episodes=self.episode_count,
                           frames=sum(row['frames'] for row in self.round_history) + self.report['frames'],
                           arm_commands=sum(row['arm_commands'] for row in self.round_history) + self.report['arm_commands'])
            summary['command_sent'] = summary['arm_commands'] > 0
        return StageResult(status, (str(self.plan.output_path),), saved, summary)

    def _benchmark_summary(self):
        result = self.benchmark.summary()
        result.update(inference_warning_ms=_INFERENCE_WARNING_S * 1000,
                      inference_deadline_ms=self.inference_limit * 1000 if self.execute else None,
                      slow_inferences=self.report['slow_inferences'],
                      inference_discards=self.report['inference_discards'])
        if self.execute:
            result.update(warmup=self.warmup,
                          skipped_ticks=dict(total=sum(self.skip_counts.values()), by_reason=dict(self.skip_counts),
                                             round_by_reason=dict(self.round_skips), last=self.last_skip),
                          stop_diagnostic=self.report.get('stop_diagnostic'),
                          failure_diagnostic=self.report.get('failure_diagnostic'))
        else:
            result['drive_checks_not_run'] = self.report['drive_checks_not_run']
        return result

    def _report_benchmark(self):
        summary = self._benchmark_summary()
        self.report['inference_benchmark'] = summary
        if self.execute:
            self.report.update(warmup=summary['warmup'], skipped_ticks=summary['skipped_ticks'])

    def _save_report(self):
        self.report.update(control_ticks=self.control_ticks, holds=self.holds, policy_actions=self.policy_actions)
        if self.base:
            self.report.pop('observations', None)
            self.report.update(strategy='base', frames=self.measured_frames, completed_episodes=0)
            if self.started is not None:
                elapsed = getattr(self, 'base_elapsed', time.monotonic() - self.started)
                self.report.update(elapsed_s=elapsed, measured_hz=self.measured_frames / elapsed if elapsed else None)
            self._report_benchmark()
            with session_output(self.plan, self.events) as destination:
                atomic_json(destination().with_name('hardware-report.json'), self.report)
                atomic_json(destination().with_name('inference_benchmark.json'), self.report['inference_benchmark'])
            return 0
        if self.recording is None:
            atomic_json(self.plan.output_path / 'hardware-report.json', self.report)
            return 0
        from ..data.real_evaluation import save_real_evaluation

        if self.timing_span is not None:
            self.timing_span.finish()
        self._report_benchmark()
        return save_real_evaluation(
            self.recording,
            self.report,
            'hardware-report.json',
            policy_record=self.policy_record,
            manifest_writer=write_experiment_manifest,
        )

    def close(self):
        devices_closed = False
        try:
            try:
                if self.actuation is not None and not self.actuation.stopped:
                    self.stop_actuation()
            finally:
                with cleanup_step():
                    close_devices({'device': self.device, **self.cameras})
                    devices_closed = True
        finally:
            try:
                if self.recording is not None and not self.recording.finalized:
                    self.recording.close()
            finally:
                # Retire devices and recording before waiting for abandoned inference.
                # The worker never owns the motor channel and only its caller uses results.
                inference_finished = self.inference_worker is None or self.inference_worker.close()
                if inference_finished and self.policy is not None:
                    self.policy.reset()
        return devices_closed and inference_finished


def gripper_trial(
    plan: 'PreparedRun', *, events: Callable[[dict], None], commands: Callable[[], Iterable[dict]]
) -> 'StageResult':
    """R03 one-shot preflight, supervised approval, exactly one motor6 goal."""
    from ..recipe import verify_prepared_inputs
    from ..run import StageResult
    from .configuration import prepare_gripper_command
    from .devices import GripperPoseChanged, gripper_proposal, send_gripper_once
    from .calibration import joint_specs, fingerprint

    verify_prepared_inputs(plan)
    opts = plan.effective_settings['execution']
    if plan.stage not in ('teleoperation', 'real_evaluation'):
        raise DataError('ARM_MOTION_NOT_APPROVED', 'stage', 'Gripper-only Teleoperation/Policy stage required')
    if (plan.stage == 'teleoperation' and 'gripper_target_rad' not in opts) or 'max_gripper_delta_raw' not in opts:
        raise ValueError('Explicit direction/target and small displacement budget required; no default motion')
    device, cameras = open_inputs(plan)
    report = {'command_sent': False, 'arm_commands': 0, 'torque_commands': 0, 'status': 'BLOCKED'}
    policy = None
    record = None
    from ..data.real_evaluation import RealEvaluationRecording, save_real_evaluation

    recording = RealEvaluationRecording(plan) if plan.stage == 'real_evaluation' else None
    try:
        prepare_gripper_command(device, plan)
        if plan.stage == 'real_evaluation':
            from .effective_profile import pipeline_joint_adapter, log_pipeline_correction

            joint_adapter, correction = pipeline_joint_adapter(plan, precision_mapper=device.precision_mapper)
            report['joint_correction'] = correction
            log_pipeline_correction(events, correction)
            policy, pre, post, record, contract = policy_bundle(plan)
        if not device._connected:
            device.connect()
        models = [
            plan.scene.root / f.path
            for f in plan.scene.files
            if f.sha256 == device.profile['urdf_sha256'] and f.path.endswith('.urdf')
        ]
        if len(models) != 1:
            raise ValueError('Exact command mapping URDF required')
        requested = opts.get('gripper_target_rad')
        if plan.stage == 'real_evaluation':
            from real2sim_builder.cameras import rectify_rgb
            from ..data.native import digest
            from ..learning.benchmark import InferenceBenchmark
            from ..learning.policy import observation_batch, infer
            policy.reset()
            if set(cameras) != {'side', 'wrist'}:
                raise ValueError('Real Policy needs both physical cameras')
            grids = policy_camera_grids(plan.scene)
            report['policy_camera_projection_sha256'] = digest(grids)
            for c in cameras.values():
                c.start()
            def cancelled():
                pending = list(commands())
                for command in pending:
                    ack = dict(command_id=command['command_id'], status='completed')
                    if command['kind'] != 'cancel':
                        ack.update(status='rejected', reason='카메라 준비 중 · 새 제안을 기다리세요.')
                    events({'kind': 'command_ack', 'payload': ack})
                return any(c['kind'] == 'cancel' for c in pending)

            if not wait_for_cameras(cameras, cancelled=cancelled, timeout_s=opts.get('timeout_s') or 6.,
                                    progress=lambda message: events({'kind': 'log', 'payload': {'message': message}})):
                report['status'] = 'CANCELLED'
                return StageResult('cancelled', (), 0, report)
            q, interval = device.read()
            stamp = interval['end']['monotonic_ns']
            packets = {name: camera.nearest(stamp) for name, camera in cameras.items()}
            now = time.monotonic_ns()
            for name, packet in packets.items():
                if packet is None:
                    raise TimeoutError(f'{name}: no frame; no inference')
                require_policy_camera_time(name, packet['read_end']['monotonic_ns'], stamp, now=now)
            measured = [q[n] for n in JOINTS]
            benchmark = InferenceBenchmark()
            timing = benchmark.frame()
            with timing.measure('preprocessing'):
                observation = joint_adapter.real_to_sim(measured).tolist()
                pixels = {
                    name: rectify_rgb(packet['rgb'], grids[name], cached=True) for name, packet in packets.items()
                }
                batch = observation_batch(
                    observation, pixels, joint_order=JOINTS, task=opts.get('task_instruction')
                )
            action = infer(policy, pre, post, batch, contract=contract, timing=timing)[0]
            timing.finish()
            report['inference_benchmark'] = benchmark.summary()
            report.update(
                mode='gripper_once',
                q_measured=measured,
                policy_observation_model_rad=observation,
                policy={'step': record.get('step'), 'control_contract': contract},
                identity=device.identity,
                mapping=device.precision_mapper.metadata(),
                camera_metadata={name: getattr(camera, 'metadata', None) for name, camera in cameras.items()},
            )
            # Device joint calibration leaves the gripper unchanged. The one-shot path
            # bounds and encodes only this coordinate for supervised approval.
            report['policy_action_model_rad'] = action.tolist()
            requested = float(action[5])
            observation_row = dict(
                timestamp_ns=interval['end']['monotonic_ns'],
                q_measured=measured,
                policy_observation_model_rad=observation,
                policy_action_model_rad=action.tolist(),
                command_sent=False,
                camera_timing={
                    name: {'timestamp_ns': packet['read_end']['monotonic_ns']} for name, packet in packets.items()
                },
            )
            recording.add(observation_row, {name: packet['rgb'] for name, packet in packets.items()})
        bounds = {n: s['limits'] for n, s in joint_specs(models[0]).items()}

        def propose():
            current = gripper_proposal(device, requested, model_bounds=bounds,
                                       max_delta_raw=opts['max_gripper_delta_raw'])
            report['proposal'] = current
            events({'kind': 'status', 'payload': {
                'progress': {'gripper_proposal': current}, 'episode_id': 'gripper-once'}})
            return current

        def acknowledge(command, reason=None):
            ack = dict(command_id=command['command_id'], status='rejected' if reason else 'completed')
            if reason:
                ack['reason'] = reason
            events({'kind': 'command_ack', 'payload': ack})

        proposal = propose()
        deadline = time.monotonic() + 30
        approved = cancelled = False
        while time.monotonic() < deadline and not approved and not cancelled:
            pending = list(commands())
            cancelled = any(command['kind'] == 'cancel' for command in pending)
            if cancelled:
                device.stop()
            for command in pending:
                payload = command.get('payload', {})
                if cancelled:
                    acknowledge(command, None if command['kind'] == 'cancel' else
                                'Cancel takes priority over approval in the same command batch')
                    continue
                if approved:
                    acknowledge(command, 'One-shot approval already consumed; no second send')
                    continue
                if (command['kind'] != 'gripper_approve'
                        or payload.get('proposal_sha256') != fingerprint(proposal)
                        or payload.get('target_raw') != proposal['target_raw']
                        or not all(payload.get(k) is True for k in ('supervised', 'clear', 'stop_ready'))):
                    acknowledge(command, 'Exact current proposal and explicit supervised/clear/stop-ready approval required')
                    continue
                verify_prepared_inputs(plan)
                delivery = benchmark.frame() if recording is not None else None
                try:
                    with delivery.measure('command_delivery') if delivery is not None else nullcontext():
                        motion = send_gripper_once(device, proposal, approved=True)
                except GripperPoseChanged as error:
                    acknowledge(command, str(error))
                    proposal = propose()
                    continue
                report.update(motion=motion, command_sent=True)
                approved = True
                if delivery is not None:
                    delivery.finish(active_cycle=False)
                    report['inference_benchmark'] = benchmark.summary()
                    observation_row.update(command_sent=True, command_kind='gripper')
                acknowledge(command)
            if not approved and not cancelled:
                time.sleep(0.05)
        report['status'] = (
            'SINGLE_COMMAND_VERIFIED' if approved else 'CANCELLED' if cancelled else 'APPROVAL_TIMEOUT'
        )
        if recording is not None:
            saved = save_real_evaluation(
                recording,
                report,
                'gripper-report.json',
                policy_record=record,
                manifest_writer=write_experiment_manifest,
            )
        else:
            plan.output_path.mkdir()
            atomic_json(plan.output_path / 'gripper-report.json', report)
            saved = 0
        return StageResult('completed' if approved else 'cancelled', (str(plan.output_path),), saved, report)
    except (DeviceError, TimeoutError, ValueError) as error:
        effect = getattr(error, 'effect', 'not_applied')
        report.update(
            status='FAILED',
            effect=effect,
            command_sent='unknown' if effect == 'unknown' else report['command_sent'],
            error=str(error),
        )
        if recording is not None:
            save_real_evaluation(
                recording,
                report,
                'gripper-report.json',
                policy_record=record,
                manifest_writer=write_experiment_manifest,
            )
        else:
            plan.output_path.mkdir(exist_ok=True)
            atomic_json(plan.output_path / 'gripper-report.json', report)
        raise
    finally:
        if recording is not None:
            recording.close()
        try:
            if policy is not None:
                policy.reset()
        finally:
            close_devices({'device': device, **cameras})
