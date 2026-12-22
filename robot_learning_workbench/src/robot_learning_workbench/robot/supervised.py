"""A session-local six-axis command capability; RO device APIs stay RO.

SDK: LeRobot0.4.1 MotorsBus.sync_write(num_retry=0).
One explicit request authorizes a checked, fixed approach and live following.
Policy control uses a separate capability after the Real Evaluation preflight.
"""

import time
import uuid
from threading import Lock
import numpy as np
from .calibration import JOINTS, joint_angle
from .configuration import execution_command_bounds
from .control import AlignmentMotion, MemoryAlignmentPath, command_target
from .devices import DeviceError, describe_motor_margin, motor_margin, teleop_endpoint


class _RefreshBeforeWrite(Exception):
    """The first read expired before any SDK write."""


def _require_active_bus(bus):
    """Check powered position mode before the final freshness guard."""
    if (not bus.is_connected or bus.sync_read('Operating_Mode', normalize=False) != dict.fromkeys(JOINTS, 0)
            or bus.sync_read('Torque_Enable', normalize=False) != dict.fromkeys(JOINTS, 1)):
        raise ValueError('Follower disconnected or position mode/torque changed before Goal transmission')


def _require_tracking(goal, measured, limit):
    error = np.abs(goal - measured)
    index = np.argmax(error)
    if error[index] > limit:
        raise ValueError(f'Follower tracking error exceeds {limit:.2f} rad · {JOINTS[index]} '
                         f'실측 {measured[index]:.4f}, 이전 목표 {goal[index]:.4f}, 차이 {error[index]:.4f} rad')


def pose_notice(measured, requested, target, *, clipped_only=False):
    delta = np.abs(np.asarray(target) - measured)
    clipped = np.abs(np.asarray(target) - [requested[n] for n in JOINTS])
    # Do not show a warning for sub-count quantization.
    if clipped_only and max(clipped) < np.radians(.1):
        return ''
    index = np.argmax(clipped if clipped_only else delta)
    name = JOINTS[index]
    return (f'{name} 현재 {np.degrees(measured[index]):.2f}° · 요청 {np.degrees(requested[name]):.2f}° · '
            f'도달 가능 {np.degrees(target[index]):.2f}° · 현재와 차이 {np.degrees(delta[index]):.2f}°')


def _limit_notice(feedback):
    if not feedback['near_limit']:
        return ''
    return ', '.join(
        ('실측 끝점 밖 · Teleop 허용 ' if 'endpoint_raw' in feedback['joints'][n] else '끝점 근접 ')
        + describe_motor_margin(n, feedback['joints'][n]) for n in feedback['near_limit'])


def _check_feedback(follower, raw, measured, bounds, step_limit, *, teleop_bounds=None):
    """Check the unmodified encoder packet and mapped pose independently."""
    if set(raw) != set(JOINTS) or np.shape(measured) != (len(JOINTS),) or not np.isfinite(measured).all():
        raise ValueError('Invalid six-axis Follower feedback')
    if np.shape(bounds) != (len(JOINTS), 2) or not np.isfinite(bounds).all():
        raise ValueError('Invalid six-axis command limits')
    joints = {}
    invalid, near = [], []
    for name, angle, limits in zip(JOINTS, measured, bounds):
        detail = motor_margin(follower.bus.calibration[name], raw[name])
        low, high = map(float, limits)
        angle = float(angle)
        margin = min(angle - low, high - angle)
        detail.update(real_model_rad=angle, bounds_rad=[low, high], margin_rad=margin)
        joints[name] = detail
        if margin < 0 or detail['margin_raw'] < 0:
            if teleop_bounds is not None:
                endpoint = teleop_endpoint(follower, name, detail, teleop_bounds, measured=angle)
                if endpoint is not None:
                    detail['endpoint_raw'] = endpoint
                    near.append(name)
                    continue
            invalid.append(describe_motor_margin(name, detail) +
                           f' · {angle:.6f} rad [{low:.6f}, {high:.6f}] margin={margin:+.6f} rad')
        elif margin <= step_limit:
            # One configured step is a warning band only. It does not change either limit.
            near.append(name)
    diagnostic = dict(joints=joints, near_limit=near, warning_margin_rad=step_limit)
    if invalid:
        error = ValueError('Follower feedback is outside the safe command range · ' + ', '.join(invalid))
        error.feedback_failure = diagnostic
        raise error
    return diagnostic


class Teleoperation:
    heartbeat_timeout_ns = 1_500_000_000
    max_initial_displacement_rad = 0.35
    max_joint_delta_rad = 0.05
    max_tracking_error_rad = 0.15

    def __init__(self, leader, follower, *, model_bounds, session_id, device_source=None, plan=None):
        self.leader = leader
        self.follower = follower
        self.bounds = model_bounds
        self.session_id = session_id
        self.active = False
        self.consumed = set()
        self._heartbeat_lock = Lock()
        self._heartbeat_ns = None
        self.last_tick_ns = None
        self.last_write_ns = None
        self.check_view = lambda: None
        self.last_raw_goal = None
        self.sequence = 0
        self.last_attempt = None
        self.last_activation = None
        self.last_feedback = None
        self.cancelled = lambda: False
        self.last_goal_rad = None
        self.path = None
        self.device_source = device_source
        self.path_error = 'Follower 설정 옆 teleop-alignment.json 설치 점검 자료가 필요합니다.'
        if device_source == 'memory':
            self.path = MemoryAlignmentPath()
        elif device_source == 'hardware' and plan and 'teleop_alignment' in plan.resolved_inputs:
            from .alignment import InstalledPath
            try:
                self.path = InstalledPath(plan, follower)
            except Exception as exc:
                # Failed physical clearance only disables the approach, never observation.
                self.path_error = f'teleop-alignment.json 확인 필요 · {exc}'
        self.offer = self._offered_binding = None
        self.motion = None
        self.alignment_end_ns = 0

    def _binding(self):
        return (self.session_id, self.path, tuple(tuple(self.bounds[n]) for n in JOINTS), *(
            (id(device), id(device.bus), device._sdk_bus, repr(getattr(device, 'usb_identity', None)),
             device.precision_mapper.metadata()['sha256'])
            for device in (self.leader, self.follower)))

    def _verify_path(self, start, end):
        from .alignment import InstalledPath
        if self.path is None:
            raise ValueError('실물 저속 이동 차단 · ' + self.path_error)
        if isinstance(self.path, InstalledPath):
            if self.device_source != 'hardware' or self.path.usb != self.follower.usb_identity:
                raise ValueError('설치 점검과 현재 장치 불일치')
        elif (self.device_source != 'memory' or not isinstance(self.path, MemoryAlignmentPath)
              or any(d._sdk_bus or getattr(d, 'usb_identity', None) for d in (self.leader, self.follower))):
            raise ValueError('실물 저속 이동 차단 · 실제 설치 검증 자료 필요')
        self.path.check(start, end)

    def _far(self, measured, target):
        return bool(np.any(np.abs(target - measured) > self.max_initial_displacement_rad))

    def preview(self, measured, target=None, requested=None):
        """Only the serial owner reads poses. An offer never activates a device."""
        notice = ''
        margin = ''
        try:
            if target is None:
                target, _, details, _ = self._target()
                requested = details['requested_model_rad']
                feedback = _check_feedback(self.follower, self.follower.last_raw, measured,
                                           details['bounds_rad'], self.max_joint_delta_rad, teleop_bounds=self.bounds)
                margin = _limit_notice(feedback)
            far = self._far(measured, target)
            if requested is not None:
                notice = pose_notice(measured, requested, target, clipped_only=not far)
            if far:
                self._verify_path(measured, target)
            binding = self._binding()
            action = 'move' if far else 'follow'
            if (self.offer or {}).get('action') != action or self._offered_binding != binding:
                self._offered_binding = binding
                self.offer = dict(action=action, request_id=uuid.uuid4().hex)
            warning = '시작 시 토크가 꺼진 축은 측정 범위 안쪽으로 최대 1° 이동할 수 있습니다.'
            self.offer = dict(self.offer, notice=' · '.join(filter(None, (notice, margin, warning))))
        except (ValueError, DeviceError) as error:
            self.offer = dict(action='blocked', reason=' · '.join(filter(None, (str(error), notice))))
        return self.offer

    def requested_action(self, payload):
        self.require_heartbeat()
        offer = self.offer or {}
        stamp = payload.get('requested_ns')
        if (not offer.get('request_id') or payload.get('request_id') != offer['request_id']
                or type(stamp) is not int or not 0 <= time.monotonic_ns() - stamp <= 1_000_000_000):
            raise ValueError('동작 제안 변경 또는 클릭 유효 시간(1초) 만료 · 현재 자세를 확인한 뒤 Teleop 버튼을 다시 눌러주세요.')
        return offer['action']

    @property
    def last_heartbeat_ns(self):
        with self._heartbeat_lock:
            return self._heartbeat_ns

    @last_heartbeat_ns.setter
    def last_heartbeat_ns(self, timestamp_ns):
        with self._heartbeat_lock:
            self._heartbeat_ns = timestamp_ns

    def heartbeat(self, timestamp_ns):
        with self._heartbeat_lock:
            if self._heartbeat_ns is None or timestamp_ns > self._heartbeat_ns:
                self._heartbeat_ns = timestamp_ns

    def require_heartbeat(self):
        stamp = self.last_heartbeat_ns
        if stamp is None or not 0 <= time.monotonic_ns() - stamp <= self.heartbeat_timeout_ns:
            raise ValueError(f'Missing or stale UI heartbeat · {self.heartbeat_timeout_ns/1e9:g}초 이내 화면 응답 필요 · Teleoperation 시작 불가')

    def _check_activation(self):
        self.require_heartbeat()
        if not self.leader.bus.is_connected or not self.follower.bus.is_connected:
            raise ValueError('Teleoperation device disconnected')
        if self.cancelled():
            raise ValueError('Teleoperation stopped before activation')

    def feedback(self):
        q, interval = self.follower.read()
        self.last_feedback = {
            'interval': interval,
            'raw': dict(self.follower.last_raw),
            'q_measured': [q[n] for n in JOINTS],
        }
        return q, interval, np.array([q[n] for n in JOINTS])

    def _check_leader_range(self):
        # Keep the measured request intact. Only the Follower goal is saturated.
        for name in JOINTS:
            margin = motor_margin(self.leader.bus.calibration[name], self.leader.last_raw[name])
            if margin['margin_raw'] < 0 and teleop_endpoint(self.leader, name, margin, self.bounds) is None:
                raise ValueError('Leader 실측 범위 이탈 · ' + describe_motor_margin(name, margin))

    def _target(self, *, step_bounds=None):
        if not self.leader.bus.is_connected:
            raise ValueError('Leader disconnected')
        measured, interval = self.leader.read()
        self._check_leader_range()
        target, command, details = command_target(
            measured,
            leader_mapper=self.leader.precision_mapper,
            follower=self.follower,
            model_bounds=self.bounds,
            engine_bounds=step_bounds,
        )
        return target, command, details, interval

    def _start_state(self):
        self.leader._check_identity(hardware=True)
        self.follower._check_identity(hardware=True)
        _, interval, q = self.feedback()
        bus = self.follower.bus
        raw = dict(self.follower.last_raw)
        goal = bus.sync_read('Goal_Position', normalize=False)
        mode = bus.sync_read('Operating_Mode', normalize=False)
        torque = bus.sync_read('Torque_Enable', normalize=False)
        leader_torque = self.leader.bus.sync_read('Torque_Enable', normalize=False)
        if set(leader_torque) != set(JOINTS) or any(v not in (0, 1) for v in leader_torque.values()):
            raise ValueError('Unknown Leader Torque state')
        if any(type(raw[n]) is not int or type(goal[n]) is not int for n in JOINTS):
            raise ValueError('Invalid raw feedback/Goal registers')
        if set(mode) != set(JOINTS) or any(mode[n] != 0 for n in JOINTS):
            raise DeviceError(
                'teleop_preflight', 'All joints must already be in position mode', effect='not_applied'
            )
        if set(torque) != set(JOINTS) or any(torque[n] not in (0, 1) for n in JOINTS):
            raise ValueError('Unknown Torque state')
        target, target_raw, details, leader_interval = self._target()
        return dict(
            raw=raw,
            initial_target_raw=target_raw,
            goal=goal,
            mode=mode,
            torque=torque,
            leader_torque=leader_torque,
            feedback_end_ns=interval['end']['monotonic_ns'],
            leader_end_ns=leader_interval['end']['monotonic_ns'],
            measured_model_rad=q.tolist(),
            initial_target_rad=target.tolist(),
            requested_model_rad=details['requested_model_rad'],
            bounds_rad=details['bounds_rad'],
            initial_displacement_rad=(target - q).tolist(),
            follower_identity=self.follower.identity,
            leader_identity=self.leader.identity,
            follower_mapping=self.follower.precision_mapper.metadata()['sha256'],
            leader_mapping=self.leader.precision_mapper.metadata()['sha256'],
        )

    def _activation_feedback(self):
        _, interval, q = self.feedback()
        if interval['end']['monotonic_ns'] - interval['start']['monotonic_ns'] > 100_000_000:
            raise ValueError('Activation feedback read exceeded100ms')
        return q

    def _check_start_pose(self, current, measured, *, preflight=False):
        current['feedback_limits'] = _check_feedback(
            self.follower, self.follower.last_raw, measured, current['bounds_rad'], self.max_joint_delta_rad,
            teleop_bounds=self.bounds)
        target = np.asarray(current['initial_target_rad'])
        if preflight:
            goals, _ = self._activation_goals(current, measured, current['raw'])
            if current['slow_move'] and goals != current['raw']:
                raise ValueError('저속 이동은 초기 목표와 실측 RAW가 같아야 합니다. 측정 범위 안의 정지 자세를 확인하세요.')
        if current['slow_move']:
            if self._offered_binding != self._binding() or current['raw'] != self.follower.last_raw:
                raise ValueError('저속 이동 승인 이후 Follower 자세·장치·보정 변경')
            self._verify_path(measured, target)
        elif self._far(measured, target):
            axes = ', '.join(f'{name} {delta:+.4f} rad' for name, delta in zip(JOINTS, target - measured)
                             if abs(delta) > self.max_initial_displacement_rad)
            raise ValueError(f'Initial Leader/Follower displacement · {axes} · limit {self.max_initial_displacement_rad:.2f} rad')

    def _refresh_start_pose(self, current):
        if current['slow_move']:
            self.leader._check_identity()
            if self.leader.bus.sync_read('Torque_Enable', normalize=False) != dict.fromkeys(JOINTS, 0):
                raise ValueError('Leader Torque changed during alignment')
            # Continue monitoring the Leader without replacing the click-time goal.
            _, interval = self.leader.read()
            self._check_leader_range()
            target = np.asarray(current['initial_target_rad'])
        else:
            target, target_raw, details, interval = self._target()
            current.update(initial_target_rad=target.tolist(), initial_target_raw=target_raw,
                           requested_model_rad=details['requested_model_rad'], initial_target_saturation=details['saturation'])
        measured = self._activation_feedback()
        if not current['slow_move']:
            current['raw'] = dict(self.follower.last_raw)
        current.update(leader_end_ns=interval['end']['monotonic_ns'],
                       measured_model_rad=measured.tolist(), initial_displacement_rad=(target - measured).tolist(),
                       feedback_end_ns=self.last_feedback['interval']['end']['monotonic_ns'])
        self._check_start_pose(current, measured)
        return measured, target

    def _activation_goals(self, current, measured, present):
        # Only a user-requested start can initialize a new goal at the nearest
        # verified endpoint. Preserve already powered goals and actual feedback.
        joints = current['feedback_limits']['joints']
        goals = {n: current['goal'][n] if current['torque'][n]
                 else joints[n].get('endpoint_raw', present[n]) for n in JOINTS}
        entries = self.follower.precision_mapper.profile['joints']
        goal_rad = []
        for name, raw in goals.items():
            entry = entries[name]
            cal = entry['motor']['calibration']
            if type(raw) is not int or not cal['range_min'] <= raw <= cal['range_max']:
                raise ValueError(f'{name}: unsafe activation motor goal · 토크 {current["torque"][name]} '
                                 f'· 목표 RAW {raw}, 실측 RAW {present[name]} '
                                 f'· 허용 [{cal["range_min"]}, {cal["range_max"]}]')
            goal_rad.append(joint_angle(entry, raw))
        goal_rad = np.asarray(goal_rad)
        self._check_activation_goal(current, measured, goal_rad)
        return goals, goal_rad

    def _check_activation_goal(self, current, measured, goal):
        low, high = np.asarray(current['bounds_rad']).T
        # Powered joints retain their load-bearing goal; newly powered joints
        # must still be within one small step of the freshly measured pose.
        limits = [
            self.max_tracking_error_rad if current['torque'][name] else self.max_joint_delta_rad for name in JOINTS
        ]
        invalid = np.flatnonzero((goal < low) | (goal > high) | (np.abs(goal-measured) > limits))
        if invalid.size:
            i = invalid[0]
            name = JOINTS[i]
            raise ValueError(f'Activation Goal is outside a safe step from Follower feedback · {name} '
                             f'토크 {current["torque"][name]} · 목표 {goal[i]:.4f}, 실측 {measured[i]:.4f} rad '
                             f'· 허용 [{low[i]:.4f}, {high[i]:.4f}], 차이 한도 {limits[i]:.4f} rad')

    def _enable_unpowered_joints(self, current, initialize, goals, goal_rad, begin):
        initial_goal = {n: goals[n] for n in initialize}
        self._check_activation()
        self.last_activation['effect'] = 'unknown'
        self.follower.bus.sync_write('Goal_Position', initial_goal, normalize=False, num_retry=0)
        readback = self.follower.bus.sync_read('Goal_Position', normalize=False)
        if readback != goals:
            raise ValueError('Initial Goal readback differs; torque remains unchanged')
        self.last_activation['goal_initialized'] = True
        if time.monotonic_ns() - begin > 200_000_000:
            raise ValueError('Initial Goal deadline exceeded; torque remains unchanged')
        if current['slow_move']:
            measured, _ = self._refresh_start_pose(current)
        else:
            measured = self._activation_feedback()
            self._check_start_pose(current, measured)
        self._check_activation_goal(current, measured, goal_rad)
        if self.follower.bus.sync_read('Torque_Enable', normalize=False) != current['torque']:
            raise ValueError('Follower Torque changed during activation')
        if self.follower.bus.sync_read('Operating_Mode', normalize=False) != current['mode']:
            raise ValueError('Follower position mode changed during activation')
        self.check_view()
        self._check_activation()
        now = time.monotonic_ns()
        if current['slow_move'] and any(not 0 <= now - current[k] <= 100_000_000 for k in ('feedback_end_ns','leader_end_ns')):
            raise ValueError('Stale alignment feedback before torque activation')
        if now - begin > 200_000_000:
            raise ValueError('Activation cancelled or deadline exceeded; torque remains unchanged')
        self.last_activation['effect'] = 'unknown'
        self.follower._enable_supervised_torque(initialize)
        if self.follower.bus.sync_read('Torque_Enable', normalize=False) != dict.fromkeys(JOINTS, 1):
            raise ValueError('Torque activation readback differs')
        self.last_activation['follower_torque_enabled'] = True

    def start(self, *, command_id, request=None):
        if self.active or self.motion:
            raise ValueError('Teleoperation already active')
        if not isinstance(command_id, str) or not command_id:
            raise ValueError('Explicit teleop_start command required')
        if command_id in self.consumed:
            raise ValueError('Start command already consumed')
        if self.follower.supervised_stop and self.follower.supervised_stop['state'] == 'unknown':
            raise ValueError('Follower stop was not verified; reconnect before starting motion')
        move = request is not None and self.requested_action(request) == 'move'
        self.offer = None
        self._check_activation()
        for device in (self.leader, self.follower):
            try:
                execution_command_bounds(device.precision_mapper, self.bounds)
            except ValueError as error:
                raise ValueError(f'{device.role} Teleoperation: {error}') from error
        self.check_view()
        current = self._start_state()
        self.consumed.add(command_id)
        initialize = [n for n in JOINTS if not current['torque'][n]]
        release = [n for n in JOINTS if current['leader_torque'][n]]
        self.last_activation = {
            'command_id': command_id,
            'session_id': self.session_id,
            'authorization': 'slow_move' if move else 'explicit_teleop_start',
            'goal_initialized': False,
            'leader_torque_released': False,
            'follower_torque_enabled': False,
            'effect': 'not_applied',
            'state': current,
        }
        try:
            begin = time.monotonic_ns()
            if self.cancelled():
                raise ValueError('Teleoperation stopped before activation')
            fields = ('feedback_end_ns', 'leader_end_ns')
            if any(begin - current[k] > 100_000_000 for k in fields):
                # No write yet. Discard both samples and re-read the complete activation state once.
                current = self._start_state()
                self.last_activation['state'] = current
                initialize = [n for n in JOINTS if not current['torque'][n]]
                release = [n for n in JOINTS if current['leader_torque'][n]]
            now = time.monotonic_ns()
            if self.cancelled() or now - begin > 200_000_000 or any(not 0 <= now - current[k] <= 100_000_000 for k in fields):
                raise ValueError('Stale activation feedback (100 ms, preparation 200 ms); no register writes')
            measured = np.asarray(current['measured_model_rad'])
            target = np.asarray(current['initial_target_rad'])
            if request is not None:
                if self._offered_binding != self._binding():
                    raise ValueError('Teleop 세션·장치·보정 변경')
                if move != self._far(measured, target):
                    self.preview(measured, target, current['requested_model_rad'])
                    return  # Different action now. Do not reuse the click.
            current['slow_move'] = move
            self._check_start_pose(current, measured, preflight=True)
            if release:
                self._check_activation()
                self.last_activation['effect'] = 'unknown'
                self.leader.bus.sync_write('Torque_Enable', dict.fromkeys(release, 0), normalize=False, num_retry=0)
                if any(self.leader.bus.sync_read('Torque_Enable', normalize=False).values()):
                    raise ValueError('Leader torque release readback differs')
                self.last_activation['leader_torque_released'] = True
                if time.monotonic_ns() - begin > 200_000_000:
                    raise ValueError('Leader activation deadline exceeded; no Follower commands')
            # Recheck the Leader after any torque release, then sample the hold pose.
            measured, target = self._refresh_start_pose(current)
            if move and (self.follower.bus.sync_read('Torque_Enable', normalize=False) != current['torque']
                         or self.follower.bus.sync_read('Operating_Mode', normalize=False) != current['mode']):
                raise ValueError('Follower mode/torque changed before alignment hold')
            goals, goal_rad = self._activation_goals(current, measured, current['raw'])
            if self.cancelled() or time.monotonic_ns() - begin > 200_000_000:
                raise ValueError('Initial Goal cancelled or deadline exceeded; no Follower commands')
            self.check_view()
            now = time.monotonic_ns()
            if any(not 0 <= now - current[k] <= 100_000_000 for k in fields):
                raise ValueError('Stale activation feedback (100 ms); no Follower commands')
            self._check_activation()
            self.follower._begin_supervised_motion()
            if initialize:
                self._enable_unpowered_joints(current, initialize, goals, goal_rad, begin)
            if move:
                _require_active_bus(self.follower.bus)
                measured, target = self._refresh_start_pose(current)
                self.check_view()
                now = time.monotonic_ns()
                if any(not 0 <= now - current[k] <= 100_000_000 for k in fields):
                    raise ValueError('Stale alignment feedback after torque activation')
            if time.monotonic_ns() - begin > 200_000_000:
                raise ValueError('Torque activation deadline exceeded; no Goal commands')
            self.last_raw_goal = {self.follower.bus.motors[n].id: goals[n] for n in JOINTS}
            self.last_goal_rad = goal_rad
            self.last_tick_ns = time.monotonic_ns()
            self._check_activation()
            if move:
                self.motion = AlignmentMotion(self.path, goal_rad, target, self.last_tick_ns,
                                              binding=self._offered_binding, measured=measured,
                                              quantum=np.abs([self.follower.profile['joints'][n]['rad_per_count']
                                                              for n in JOINTS]))
            else:
                self._offered_binding = None
                self.active = True
            self.last_activation['effect'] = 'sdk_returned'
        except Exception as error:
            self.last_activation['error'] = str(error)
            self.stop()
            raise DeviceError('teleop_activate', str(error), effect=self.last_activation['effect']) from error

    def stop(self):
        self.active = False
        self.offer = self._offered_binding = None
        if self.motion:
            self.alignment_end_ns = time.monotonic_ns()
            self.motion = None
        return self.follower.stop(teleop_bounds=self.bounds)

    def _step_bounds(self, q):
        # Intersect measured and previous-goal windows before integer RAW
        # encoding so rounding cannot step outside either safety bound.
        step = self.max_joint_delta_rad
        tracking = self.max_tracking_error_rad
        _require_tracking(self.last_goal_rad, q, tracking)
        return np.column_stack(
            (
                np.maximum(q - tracking, self.last_goal_rad - step),
                np.minimum(q + tracking, self.last_goal_rad + step),
            )
        )

    def tick(self):
        try:
            return self._tick(retried=False)
        except _RefreshBeforeWrite:
            return self._tick(retried=True)

    def _alignment_target(self, q, feedback, step_bounds):
        from .control import encode_model_target
        if self.motion.binding != self._binding():
            raise ValueError('저속 이동 중 장치 또는 보정 변경')
        if self.leader.bus.sync_read('Torque_Enable', normalize=False) != dict.fromkeys(JOINTS, 0):
            raise ValueError('Leader Torque changed during alignment')
        _, _, details, interval = self._target()
        self._alignment_deadline(feedback, interval)
        motion = self.motion
        requested = motion.advance(time.monotonic_ns(), feedback['end']['monotonic_ns'], q)
        target, command, _ = encode_model_target(requested, follower=self.follower, model_bounds=self.bounds)
        if np.any((target < step_bounds[:, 0]) | (target > step_bounds[:, 1])):
            raise ValueError('저속 목표가 이전 명령 또는 실측 기준 한계 초과')
        if motion.settled and self.follower.bus.sync_read('Goal_Position', normalize=False) != command:
            raise ValueError('이동 완료 후 Follower 유지 목표 재독 불일치')
        self.last_attempt.update(reachable_model_rad=motion.end.tolist(), alignment=True)
        return target, command, details, interval

    def _alignment_deadline(self, feedback, leader_interval):
        now = time.monotonic_ns()
        self._check_activation()
        if (now > self.motion.deadline or any(
                not 0 <= now - read['end']['monotonic_ns'] <= 100_000_000 or
                not 0 <= read['end']['monotonic_ns'] - read['start']['monotonic_ns'] <= 100_000_000
                for read in (feedback, leader_interval))):
            raise ValueError('저속 이동 명령 또는 피드백 기한 초과')

    def _handoff(self, tick_begin):
        # Still on the serial owner. Keep the last encoded goal for the first
        # following step, with no new offer or write on this transition tick.
        motion = self.motion
        for device in (self.leader, self.follower):
            device._check_identity(hardware=True)
        _require_active_bus(self.follower.bus)
        if self.leader.bus.sync_read('Torque_Enable', normalize=False) != dict.fromkeys(JOINTS, 0):
            raise ValueError('Leader Torque changed before following')
        live, _, _, leader_interval = self._target()
        _, feedback, measured = self.feedback()
        _check_feedback(self.follower, self.follower.last_raw, measured,
                        self.last_activation['state']['bounds_rad'], self.max_joint_delta_rad, teleop_bounds=self.bounds)
        motion.check_measured(measured)
        dt = (feedback['end']['monotonic_ns'] - motion.sample_ns) / 1e9
        if (not 0 <= dt <= .2 or np.any(abs(measured - motion.end) > self.path.settled_error)
                or np.any(abs(measured - motion.sample) > motion.quantum + self.path.settled_speed * dt)):
            raise ValueError('자동 추종 전 Follower 정착 이탈')
        if self._far(measured, live) or self._far(motion.end, live):
            raise ValueError('정렬 중 Leader 자세가 크게 변경되었습니다. 정지 확인 후 다시 시작하세요.')
        self.check_view()
        self._verify_path(motion.start, motion.end)
        if motion.binding != self._binding() or time.monotonic_ns() - tick_begin > 200_000_000:
            raise ValueError('자동 추종 전 장치·보정 변경 또는 제어 기한 초과')
        self._alignment_deadline(feedback, leader_interval)
        self.alignment_end_ns = time.monotonic_ns()
        self.motion = self._offered_binding = None
        self.active = True

    def _tick(self, *, retried):
        if not self.active and not self.motion:
            raise DeviceError('teleoperation', 'Teleoperation start command is required', effect='not_applied')
        send_attempted = False
        attempt = None
        try:
            now = time.monotonic_ns()
            heartbeat_age = now - self.last_heartbeat_ns
            attempt = dict(
                sequence=self.sequence + 1,
                tick_begin_ns=now, retried=retried, last_write_ns=self.last_write_ns,
                command_sent=False,
                effect='not_applied',
                timing_ms={'heartbeat_age': heartbeat_age / 1e6, 'control_gap': (now - self.last_tick_ns) / 1e6},
            )
            self.last_attempt = attempt
            if heartbeat_age > self.heartbeat_timeout_ns or now - self.last_tick_ns > 200_000_000:
                raise ValueError(f'Stale session heartbeat/control cycle · UI {heartbeat_age/1e6:.1f}ms '
                                 f'/ {self.heartbeat_timeout_ns/1e6:g}ms · 제어 {(now-self.last_tick_ns)/1e6:.1f}ms / 200ms')
            self.check_view()
            self.leader._check_identity()
            checked = time.monotonic_ns()
            _, feedback, q = self.feedback()
            limits = _check_feedback(self.follower, self.follower.last_raw, q,
                                     self.last_activation['state']['bounds_rad'], self.max_joint_delta_rad,
                                     teleop_bounds=self.bounds)
            attempt['limit_notice'] = _limit_notice(limits)
            # Follower.encode_goal verifies the Follower before encoding, after the
            # current feedback read. Keep the check closest to the goal boundary.
            step_bounds = self._step_bounds(q)
            aligning = self.motion is not None
            if aligning:
                target, command, details, leader_interval = self._alignment_target(q, feedback, step_bounds)
                self._verify_path(self.motion.start, self.motion.end)
            else:
                target, command, details, leader_interval = self._target(step_bounds=step_bounds)
            raw = {self.follower.bus.motors[n].id: command[n] for n in JOINTS}
            duplicate = raw == self.last_raw_goal
            if aligning or not duplicate:
                _require_active_bus(self.follower.bus)
            self.check_view()
            begin = time.monotonic_ns()
            attempt.update(
                requested_model_rad=details['requested_model_rad'],
                target_payload_rad=target.tolist(),
                sdk_goal_raw=raw,
                measured_model_rad=q.tolist(),
                feedback_interval=feedback,
                leader_interval=leader_interval,
                send_begin_ns=begin,
            )
            attempt['timing_ms'].update(
                identity=(checked - now) / 1e6,
                feedback_age=(begin - feedback['end']['monotonic_ns']) / 1e6,
                leader_age=(begin - leader_interval['end']['monotonic_ns']) / 1e6,
                preflight=(begin - now) / 1e6,
            )
            if min(attempt['timing_ms'][key] for key in ('leader_age', 'feedback_age')) < 0:
                raise ValueError('Future Teleop sample before Goal transmission')
            if (
                begin - feedback['end']['monotonic_ns'] > 100_000_000
                or begin - leader_interval['end']['monotonic_ns'] > 100_000_000
            ):
                timing = attempt['timing_ms']
                if not aligning and not retried and not self.cancelled() and begin - self.last_tick_ns < 200_000_000:
                    raise _RefreshBeforeWrite
                raise ValueError(
                    f"Stale feedback/Leader command (Follower {timing['feedback_age']:.1f} ms, Leader {timing['leader_age']:.1f} ms; limit 100 ms)"
                )
            if aligning:
                self.motion.check_encoded(target, begin)
                self._alignment_deadline(feedback, leader_interval)
            if self.cancelled():
                raise ValueError('Teleoperation stopped before Goal transmission')
            if begin - self.last_heartbeat_ns > self.heartbeat_timeout_ns or begin - self.last_tick_ns > 200_000_000:
                raise ValueError('Control deadline exceeded before Goal transmission '
                                 f'· 제어 {(begin-self.last_tick_ns)/1e6:.1f}ms / 200ms '
                                 f'· UI {(begin-self.last_heartbeat_ns)/1e6:.1f}ms / {self.heartbeat_timeout_ns/1e6:g}ms')
            if not duplicate:
                send_attempted = True
                self.follower.bus.sync_write('Goal_Position', command, normalize=False, num_retry=0)
            end = time.monotonic_ns()
            attempt.update(
                send_end_ns=end,
                send_latency_s=(end - begin) / 1e9,
                command_sent=not duplicate,
                effect='sdk_returned' if not duplicate else 'not_applied',
            )
            if end - now > 200_000_000:
                raise ValueError('Control/send deadline exceeded; no further goals '
                                 f'· 제어 {(end-now)/1e6:.1f}ms / 200ms · 송신 {(end-begin)/1e6:.1f}ms')
            if not duplicate:
                self.last_write_ns = end
            self.last_tick_ns = end
            self.last_raw_goal = raw
            self.last_goal_rad = target
            if aligning:
                self.check_view()
                self._alignment_deadline(feedback, leader_interval)
                if self.motion.settled:
                    self._handoff(now)
                return None  # never a control record, including the handoff tick
            self.sequence += 1
            return dict(
                sequence=self.sequence,
                timestamp_ns=feedback['end']['monotonic_ns'],
                measured_model_rad=q.tolist(),
                requested_model_rad=details['requested_model_rad'],
                applied_model_rad=target.tolist(),
                saturation=details['saturation'],
                sdk_goal_raw=raw,
                command_sent=not duplicate,
                duplicate_suppressed=duplicate,
                feedback_interval=feedback,
                leader_interval=leader_interval,
                send_latency_s=(end - begin) / 1e9,
                follow_error_rad=(q - target).tolist(),
            )
        except _RefreshBeforeWrite:
            raise
        except Exception as error:
            if attempt is not None:
                attempt.update(
                    command_sent='unknown' if send_attempted else False,
                    effect='unknown' if send_attempted else 'not_applied',
                    error=str(error),
                    send_end_ns=time.monotonic_ns(),
                )
            self.stop()
            raise DeviceError(
                'teleoperation', str(error), effect='unknown' if send_attempted else 'not_applied'
            ) from error


class ActivationUnstable(ValueError):
    """No hold target or torque write has been attempted."""


class PolicyFeedbackExpired(TimeoutError):
    """The pre-write guard rejected one goal while retaining the verified hold."""

    def __init__(self, message, diagnostic):
        super().__init__(message)
        self.diagnostic = diagnostic


class PolicyActuation:
    """Write preflighted raw goals with the existing read-only SDK connection."""

    ramp_s = 0.25
    max_tracking_error_rad = 0.15

    def __init__(self, follower, bounds, step_limit):
        self.follower = follower
        self.bounds = np.array([bounds[name] for name in JOINTS])
        self.step_limit = step_limit
        self.previous = None
        self.ramp_started = None
        self.activation_hold = None
        self.activation_pending = False
        self.active = False
        self.stopped = False

    def check_feedback(self, measured, *, raw=None):
        return _check_feedback(self.follower, self.follower.last_raw if raw is None else raw,
                               measured, self.bounds, self.step_limit)

    def _activation_position(self):
        raw = self.follower.bus.sync_read('Present_Position', normalize=False)
        if set(raw) != set(JOINTS) or any(type(raw[name]) is not int for name in JOINTS):
            raise ValueError('Invalid six-axis Present_Position during policy activation')
        measured = self.follower.precision_mapper.raw_to_observation(raw)
        angles = np.array([measured[name] for name in JOINTS])
        self.check_feedback(angles, raw=raw)
        return raw, angles

    def stop(self):
        self.stopped = True
        self.active = False
        return self.follower.stop()

    def send(self, target, measured, guard):
        try:
            return self._send(target, measured, guard)
        except (PolicyFeedbackExpired, ActivationUnstable):
            # Every guard runs before its write. An activation already in
            # progress can only have written and verified the current hold.
            raise
        except BaseException:
            self.stop()
            raise

    def _send(self, target, measured, guard):
        from .control import encode_model_target

        follower = self.follower
        if self.stopped or not follower._connected:
            raise ValueError('Policy command channel is stopped or disconnected')
        measured = np.asarray(measured, dtype=float)
        target = np.asarray(target, dtype=float)
        previous = measured if self.previous is None else self.previous
        low, high = self.bounds.T
        self.check_feedback(measured)
        if target.shape != measured.shape or not np.isfinite(target).all():
            raise ValueError('Invalid six-axis policy target')
        outside = np.flatnonzero((target < low) | (target > high))
        if outside.size:
            i = outside[0]
            raise ValueError(f'{JOINTS[i]}: policy target {target[i]} rad outside approved [{low[i]}, {high[i]}]')
        tracking = self.max_tracking_error_rad
        _require_tracking(previous, measured, tracking)
        # Hold the observed pose on the first tick, then ramp the command budget.
        fraction = (
            0.0 if self.ramp_started is None else min(1.0, (time.monotonic() - self.ramp_started) / self.ramp_s)
        )
        step = self.step_limit * fraction
        lower = np.maximum.reduce([low, measured - tracking, previous - step])
        upper = np.minimum.reduce([high, measured + tracking, previous + step])
        # Reserve half an encoder count before encoder quantization, then check the
        # actual integer payload against the full interval.
        margin = np.array([abs(follower.profile['joints'][name]['rad_per_count']) / 2 for name in JOINTS])
        inset = np.minimum(margin, (upper - lower) / 2)
        requested = np.clip(target, lower + inset, upper - inset)
        encoded, raw, _ = encode_model_target(
            requested, follower=follower, model_bounds=dict(zip(JOINTS, self.bounds))
        )
        if np.any((encoded < lower - 1e-10) | (encoded > upper + 1e-10)):
            raise ValueError('Quantized goal falls outside the joint or step limit')
        bus = follower.bus
        if not self.active:
            follower._check_identity(hardware=True)
            mode = bus.sync_read('Operating_Mode', normalize=False)
            torque = bus.sync_read('Torque_Enable', normalize=False)
            if (
                mode != dict.fromkeys(JOINTS, 0)
                or set(torque) != set(JOINTS)
                or any(value not in (0, 1) for value in torque.values())
            ):
                raise ValueError('Policy needs known torque state and position mode on every motor')
            present = dict(follower.last_raw)
            latest, hold = self._activation_position()
            movement = {name: latest[name] - present[name] for name in JOINTS
                        if abs(latest[name] - present[name]) > 3}
            if movement:
                details = ', '.join(f'{name} {delta:+d} raw counts' for name, delta in movement.items())
                raise ActivationUnstable('Follower moved during policy activation · ' + details)
            if np.any(np.abs(hold - measured) > tracking):
                raise ValueError('Latest Follower hold is outside the safe command range')
            guard()
            follower._begin_supervised_motion()
            hold_started = time.monotonic()
            self.activation_pending = True
            bus.sync_write('Goal_Position', latest, normalize=False, num_retry=0)
            if bus.sync_read('Goal_Position', normalize=False) != latest:
                raise ValueError('Policy hold target readback differs')
            self.activation_hold = (hold_started, hold)
            initialize = [n for n in JOINTS if not torque[n]]
            if initialize:
                # The hold was written while these joints were unpowered. A
                # change after readback must never trigger an activation retry.
                if (bus.sync_read('Operating_Mode', normalize=False) != mode or
                        bus.sync_read('Torque_Enable', normalize=False) != torque):
                    raise ValueError('Follower position mode or torque changed before policy torque activation')
                fresh, _ = self._activation_position()
                for name in JOINTS:
                    if abs(fresh[name] - latest[name]) > 3:
                        raise ValueError('Follower moved after hold readback; torque activation blocked '
                                         f'· {name} RAW {latest[name]} → {fresh[name]} · 허용 ±3')
                guard()
                follower._enable_supervised_torque(initialize)
                if bus.sync_read('Torque_Enable', normalize=False) != dict.fromkeys(JOINTS, 1):
                    raise ValueError('Policy torque activation readback differs')
            self.active = True
            self.activation_pending = False
            self.previous = hold
            encoded = hold
        else:
            _require_active_bus(bus)
        try:
            guard()
        except PolicyFeedbackExpired:
            if self.ramp_started is None:
                self.ramp_started = time.monotonic()
            raise
        # The checked activation hold is the entire first tick. Do not resend it.
        if self.ramp_started is None:
            self.ramp_started = time.monotonic()
            return encoded
        try:
            bus.sync_write('Goal_Position', raw, normalize=False, num_retry=0)
        except Exception as error:
            raise DeviceError('policy_goal', str(error), effect='unknown') from error
        self.previous = encoded
        return encoded
