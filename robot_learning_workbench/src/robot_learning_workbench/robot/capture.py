"""Host receipt-time Capture calculations. No acquisition, engine or writer loop."""
from collections import deque
from pathlib import Path
import math
from collections.abc import Mapping
import copy
import time
import numpy as np
from .calibration import JOINTS, LEGACY_MAPPER, mapper_from_metadata, values

def to_sim(native): return LEGACY_MAPPER.calibrated_to_urdf(values(native))

def observed_positions(mapper, native, raw=None, motor_specs=None):
    """Decode real feedback without clipping; preserve raw SDK saturation evidence."""
    convert = getattr(mapper, 'calibrated_to_observation', mapper.calibrated_to_urdf)
    q = convert(native, raw=raw) if raw is not None and hasattr(mapper,'calibrated_to_observation') else convert(native)
    if raw is not None and motor_specs is not None:
        from .calibration import native_from_raw
        if set(raw) != set(JOINTS) or not np.isfinite(list(raw.values())).all():
            raise ValueError("Invalid raw feedback packet")
        entries=getattr(mapper,'profile',{}).get('joints',{})
        legacy=LEGACY_MAPPER if entries else mapper
        for n in JOINTS:
            if n in entries: continue
            spec=motor_specs[n];cal=spec['calibration']
            expected=native_from_raw(np.clip(raw[n],cal['range_min'],cal['range_max'])
                if spec['mode']=='RANGE_0_100' else raw[n],spec)
            if abs(expected-native[n])>1e-6: raise ValueError(n+': raw/native packet mismatch')
            unbounded=dict(native);unbounded[n]=native_from_raw(raw[n],spec)
            q[n]=legacy.calibrated_to_urdf(unbounded)[n]
    if set(q) != set(JOINTS) or not np.isfinite(list(q.values())).all():
        raise ValueError('Non-finite or invalid observed joint coordinates')
    return {n:float(q[n]) for n in JOINTS}

def measured_vector(q):
    """Six physical joint angles in JOINTS order, before Sim/Real correction."""
    if isinstance(q, Mapping):
        q = list(values(q).values())
    if isinstance(q, (list, tuple)) and any(isinstance(v, (bool, np.bool_)) for v in q):
        raise ValueError('Invalid boolean in q_measured(rad)')
    vector = np.asarray(q)
    if vector.shape != (6,) or vector.dtype.kind not in 'fiu' or not np.isfinite(vector).all():
        raise ValueError('6축 실측 관절각 q_measured(rad)가 없거나 올바르지 않습니다.')
    return vector.astype(float, copy=True)


class Stability:
    def __init__(self, window_s=0.6, span_deg=1.0, max_gap_s=0.2, *, missing_joints=()):
        self.missing_joints = tuple(missing_joints)
        self.window_s = window_s
        self.span_rad = math.radians(span_deg)
        self.max_gap_s = max_gap_s
        self.history = deque(maxlen=600)

    @classmethod
    def for_device(cls, device):
        # Old partial profiles remain usable for viewing, never as six measured axes.
        entries = getattr(device.precision_mapper, 'profile', {}).get('joints', {})
        return cls(missing_joints=[n for n in JOINTS if n not in entries])

    def add(self, t_ns, q_measured, tip=None):
        if not isinstance(t_ns,(int,np.integer)) or isinstance(t_ns,bool):raise ValueError('Integer host timestamp required')
        q = measured_vector(q_measured)
        if tip is not None:
            tip=np.array(tip,dtype=float,copy=True)
            if tip.shape!=(3,) or not np.isfinite(tip).all():raise ValueError('Invalid measured tip')
        if self.history and t_ns <= self.history[-1][0]:
            raise ValueError("History timestamps must increase")
        self.history.append((int(t_ns), q, tip))
        start = t_ns - round(self.window_s * 1e9)
        # Keep one boundary sample to prove coverage and the first sampling gap.
        while len(self.history) > 1 and self.history[1][0] <= start:
            self.history.popleft()

    def assess(self):
        if self.missing_joints:
            return dict(stable=False, reason='missing_calibration', missing_joints=list(self.missing_joints))
        if len(self.history) < 3:
            elapsed = (self.history[-1][0]-self.history[0][0])/1e9 if self.history else 0.
            return {"stable": False, "reason": "insufficient_history", "remaining_s": max(0., self.window_s-elapsed)}
        end = self.history[-1][0]
        start = end - round(self.window_s * 1e9)
        if self.history[0][0] > start:
            return {"stable": False, "reason": "warming_up", "remaining_s": (self.history[0][0]-start)/1e9}
        rows = [row for row in self.history if row[0] >= start]
        gap = max(np.diff([r[0] for r in self.history])) / 1e9
        angles = np.stack([r[1] for r in rows])
        low, high = angles.min(axis=0), angles.max(axis=0)
        span = high - low
        # Only account for subtraction roundoff at nonzero poses.
        resolution = np.where((low == 0) | (high == 0), 0., np.spacing(np.maximum(abs(low), abs(high))))
        failed = [n for n, delta, eps in zip(JOINTS, span, resolution) if delta > self.span_rad + eps]
        tips = [r[2] for r in rows if r[2] is not None]
        tip_span = max(np.linalg.norm(np.asarray(tips) - np.median(tips, axis=0), axis=1)) * 1000 if tips else None
        stable = bool(gap <= self.max_gap_s and not failed)
        # Estimate recovery from the longest continuous still suffix. Calibration
        # requires <=100 ms even when generic observation allows a wider gap.
        remaining = 0.
        if failed or gap > min(.1, self.max_gap_s):
            newest = self.history[-1]
            low = high = newest[1]
            since = end
            for stamp, angles, _ in reversed(self.history):
                low, high = np.minimum(low, angles), np.maximum(high, angles)
                if since - stamp > min(.1, self.max_gap_s) * 1e9 or np.any(high-low > self.span_rad + resolution):
                    break
                since = stamp
            remaining = max(0., (since-start)/1e9)
        return {
            "stable": stable, "window_start_ns": start, "window_end_ns": end,
            "max_gap_ms": float(gap * 1000),
            "joint_span_deg": dict(zip(JOINTS, np.degrees(span).tolist())),
            "failed_joints": failed,
            "remaining_s": remaining,
            "sim_tip_spread_mm": float(tip_span) if tip_span is not None else None,
            "thresholds": {"window_s": self.window_s, "span_deg": math.degrees(self.span_rad),
                           "max_gap_s": self.max_gap_s},
            "reason": "stable" if stable else "motion_or_sampling_gap",
        }

    def at_click(self, history):
        sampled = Stability(self.window_s, math.degrees(self.span_rad), self.max_gap_s, missing_joints=self.missing_joints)
        for row in history:
            sampled.add(row['timestamp_ns'], row.get('q_measured'))
        return sampled.assess()


def read_feedback(device, control, history, stability):
    """Capture and Real/Sim consume the same physical samples exactly once."""
    if control:
        samples = control.samples(history[-1]['timestamp_ns'] if history else 0)
    else:
        q, interval = device.read()
        samples = [dict(interval=interval, raw=dict(device.last_raw), q_measured=[q[n] for n in JOINTS])]
    boundary = getattr(getattr(control, 'control', None), 'alignment_end_ns', 0)
    if boundary and samples[-1]['interval']['end']['monotonic_ns'] <= boundary:
        # Render the most recent pose until a new post-handoff sample arrives.
        boundary = 0
    if boundary and history and history[0]['timestamp_ns'] <= boundary:
        history.clear()
        stability.history.clear()
    for sample in samples:
        interval = sample['interval']
        if boundary and interval['end']['monotonic_ns'] <= boundary:
            continue
        t = interval['end']['monotonic_ns']
        if history and t == history[-1]['timestamp_ns']:
            continue  # The control thread may return the same latest sample.
        stability.add(t, sample.get('q_measured'))
        history.append(dict(timestamp_ns=t, raw=sample['raw'], q_measured=sample['q_measured'],
                            feedback_interval=interval))
    if not history:
        raise ValueError('Follower 실측 관절각 q_measured(rad)가 없습니다.')
    return history[-1]['timestamp_ns']


def stability_reason(assessment):
    """Render current angle diagnostics and archived percentage-point records."""
    try:
        return _format_stability(assessment)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        # An incomplete diagnostic in an old archive must not hide other captures.
        return '안정성 기록 불완전'


def _format_stability(assessment):
    thresholds = assessment.get('thresholds', {})
    reasons = []
    if assessment.get('missing_joints'):
        reasons.append('실측 관절 보정 누락 · ' + ', '.join(assessment['missing_joints']))
    for name in assessment.get('failed_joints', []):
        span = assessment['joint_span_deg'][name]
        label = '그리퍼(gripper)' if name == 'gripper' else name
        limit = thresholds['span_deg']
        if not math.isfinite(span) or not math.isfinite(limit):
            raise ValueError('Invalid stability diagnostic')
        shown = f'{span:.2f}' if round(span, 2) > limit else str(span)
        reasons.append(f'{label} {shown}° > {limit:.2f}°')
    if 'arm_span_deg' in assessment:
        span, limit = assessment['arm_span_deg'], thresholds.get('arm_span_deg', 1.)
        if span > limit:
            reasons.append(f'팔 움직임 {span:.2f}° > {limit:.2f}°')
    if 'gripper_span_percentage_points' in assessment:
        span, limit = assessment['gripper_span_percentage_points'], thresholds.get('gripper_span', 2.)
        if span > limit:
            reasons.append(f'그리퍼 {span:.2f}%p > {limit:.2f}%p')
    if assessment.get('max_gap_ms', 0) > 100:
        reasons.append(f"관절 측정 간격 {assessment['max_gap_ms']:.1f}ms > 100ms")
    if assessment.get('reason') in ('insufficient_history', 'warming_up'):
        reasons.append('최소0.6초의 연속 관측이 필요합니다')
    if assessment.get('remaining_s', 0) > 0:
        reasons.append(f"정지 유지 시 약 {assessment['remaining_s']:.2f}초 남음")
    return ', '.join(reasons) or '자세 안정성 미충족'


def _sample_angles(sample, mapper, motor_specs):
    if 'q_measured' in sample:
        q = measured_vector(sample['q_measured'])
        if mapper and sample.get('raw') is not None:
            decoded = mapper.raw_to_observation(sample['raw'], motor_specs=motor_specs)
            if not np.allclose(q, [decoded[n] for n in JOINTS], rtol=0, atol=1e-10):
                raise ValueError('Measured RAW/radian history mismatch')
        return q.tolist()
    if 'native' not in sample:
        raise ValueError('실측 관절각 q_measured(rad)가 없습니다.')
    # Pre-RAW snapshots stored the SDK-native packet.
    decoded = (observed_positions(mapper, sample['native'], raw=sample.get('raw'), motor_specs=motor_specs)
               if mapper else to_sim(sample['native']))
    return [decoded[n] for n in JOINTS]


def align_measured(samples, timestamp, max_skew_ns=100_000_000, mapper=None, motor_specs=None):
    """Interpolate measured arm values; gripper is held from the last sample."""
    if not samples:
        raise ValueError('Measured joint history missing')
    times = np.asarray([s['timestamp_ns'] for s in samples], dtype=np.int64)
    if np.any(np.diff(times) <= 0):
        raise ValueError('Measured timestamps must increase')
    positions = np.asarray([_sample_angles(sample, mapper, motor_specs) for sample in samples])
    right = int(np.searchsorted(times, timestamp))
    if right < len(times) and times[right] == timestamp:
        return positions[right].tolist()
    if right == 0 or right == len(times):
        index = 0 if right == 0 else len(times) - 1
        if abs(int(times[index]) - timestamp) > max_skew_ns:
            raise ValueError('Image/joint timestamp skew exceeds 100 ms')
        return positions[index].tolist()
    left = right - 1
    if max(timestamp - int(times[left]), int(times[right]) - timestamp) > max_skew_ns:
        raise ValueError('Measured interpolation gap exceeds 100 ms')
    alpha = (timestamp - times[left]) / float(times[right] - times[left])
    q = positions[left] * (1 - alpha) + positions[right] * alpha
    q[-1] = positions[left, -1]
    return q.tolist()

def render_k(camera):
    # Isaac Lab 2.3 pinhole limitation: use centred square-pixel virtual camera.
    # Real images are rectified to this same K for appearance comparisons.
    w, h = camera["resolution"]
    k = np.asarray(camera["K"], float)
    f = float((k[0, 0] + k[1, 1]) / 2)
    return np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.0]])

def assess_pair(
    frames,
    sim_stamp,
    follower_interval,
    real_stability,
    sim_stability,
    error,
    now_ns,
    max_skew_ms=100.0,
    max_age_ms=200.0,
    max_arm_error_rad=0.035,
    max_gripper_error=2.0,
):
    """Read the legacy pair-error heuristic. New stability uses measured radians."""
    numeric=[max_skew_ms,max_age_ms,max_arm_error_rad,max_gripper_error]
    if error is not None:numeric += [error['max_arm_error_rad'],error['gripper_error_percentage_points']]
    if not np.isfinite(numeric).all() or min(numeric)<0:raise ValueError('Finite nonnegative pairing values required')
    for packet in frames.values():
        if packet is not None and not packet['read_start']['monotonic_ns']<=packet['read_end']['monotonic_ns']<=now_ns:
            raise ValueError('Invalid camera read interval')
    reasons = []
    timing = {}
    stamps = [sim_stamp["monotonic_ns"]]
    for name in ("real_side", "real_wrist"):
        f = frames.get(name)
        if f is None:
            reasons.append("missing_" + name)
            continue
        t = f["read_end"]["monotonic_ns"]
        stamps.append(t)
        timing[name] = {
            "receive_minus_sim_ms": (t - sim_stamp["monotonic_ns"]) / 1e6,
            "age_ms": (now_ns - t) / 1e6,
            "timestamp_kind": "host_read_completion_not_exposure",
            "exposure_timestamp": None,
        }
        if now_ns - t > max_age_ms * 1e6:
            reasons.append("stale_" + name)
        if abs(t - sim_stamp["monotonic_ns"]) > max_skew_ms * 1e6:
            reasons.append("skew_" + name)
        if (
            real_stability.get("window_start_ns", now_ns) > f["read_start"]["monotonic_ns"]
            or real_stability.get("window_end_ns", 0) < t
        ):
            reasons.append("frame_not_covered_by_stability_" + name)
    if follower_interval:
        rt = follower_interval["end"]["monotonic_ns"]
        stamps.append(rt)
        timing["follower_read_minus_sim_ms"] = (rt - sim_stamp["monotonic_ns"]) / 1e6
        timing["follower_read_duration_ms"] = (rt - follower_interval["start"]["monotonic_ns"]) / 1e6
        if now_ns - rt > max_age_ms * 1e6 or timing["follower_read_duration_ms"] > max_skew_ms:
            reasons.append("follower_measurement_stale_or_slow")
    else:
        reasons.append("no_physical_follower_measurement")
    spread = (max(stamps) - min(stamps)) / 1e6
    if spread > max_skew_ms:
        reasons.append("observation_time_spread")
    if now_ns - sim_stamp["monotonic_ns"] > max_age_ms * 1e6:
        reasons.append("stale_sim")
    if not real_stability.get("stable"):
        reasons.append("physical_follower_not_stable")
    if not sim_stability.get("stable"):
        reasons.append("sim_not_stable")
    if error is None:
        reasons.append("joint_error_unavailable")
    elif error["max_arm_error_rad"] > max_arm_error_rad or error["gripper_error_percentage_points"] > max_gripper_error:
        reasons.append("real_sim_joint_error")
    return {
        "hardware_synchronized": False,
        "eligible_for_calibration": not reasons,
        "reasons": reasons,
        "observation_time_spread_ms": spread,
        "timing": timing,
        "thresholds": {
            "max_skew_ms": max_skew_ms,
            "max_age_ms": max_age_ms,
            "max_arm_error_rad": max_arm_error_rad,
            "max_gripper_error_percentage_points": max_gripper_error,
        },
        "limitation": "Software pairing of host receipt times only; USB exposure/buffering latency is unknown. Eligibility is a heuristic, not proof of geometric calibration.",
    }

def blur_variance(rgb: np.ndarray) -> float:
    """Existing Laplacian texture heuristic; never a Calibration approval."""
    import cv2
    return float(cv2.Laplacian(cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY),cv2.CV_64F).var())

def prepare_snapshot(state, images, profile, now_ns=None):
    """Validate and freeze one whole observation before publishing any files."""
    state=copy.deepcopy(state)
    now_ns = state.get('captured_host_ns', time.monotonic_ns()) if now_ns is None else now_ns
    if set(images) != {'real_side', 'real_wrist'}:
        raise ValueError('Both real Side/Wrist frames are required; retry Capture')
    if state.get('joint_names') != list(JOINTS):
        raise ValueError('Measured joint names/order mismatch')
    if not state.get('sim_joint_mapping'):
        raise ValueError('Snapshot requires explicit joint mapping metadata')
    mapper = mapper_from_metadata(state['sim_joint_mapping'])
    convert = mapper.calibrated_to_urdf
    observation_only = state.get('precision_observation_only') is True
    if observation_only:
        if state.get('sent_target') is not None: raise ValueError('Passive capture must not contain a motor command')
    raw=(state.get('precision_raw_feedback') or {}).get('follower')
    motor_specs=state.get('hardware',{}).get('follower',{}).get('motor_specs')
    if 'physical_q_measured' in state:
        q = dict(zip(JOINTS, _sample_angles(dict(q_measured=state['physical_q_measured'], raw=raw), mapper, motor_specs)))
    else:
        q = observed_positions(mapper,state['physical_follower_measured_joint_state'],raw=raw,motor_specs=motor_specs)
    samples = state.get('measured_samples', [])
    for sample in samples:
        sample['q_measured'] = _sample_angles(sample, mapper, motor_specs)
    feedback_time = state['timestamps']['follower']['end']['monotonic_ns']
    if not samples or samples[-1]['timestamp_ns'] != feedback_time:
        raise ValueError('Latest measured feedback missing from history')
    if any(b['timestamp_ns'] <= a['timestamp_ns'] for a, b in zip(samples,samples[1:])):
        raise ValueError('Measured timestamps must increase')
    if not np.allclose([q[n] for n in JOINTS], samples[-1]['q_measured'], rtol=0, atol=1e-8):
        raise ValueError('Measured feedback/history mismatch')
    if now_ns - feedback_time > 200_000_000 or feedback_time > now_ns:
        raise ValueError('Measured joint feedback is stale')
    stability = state.get('real_stability', {})
    policy=state.get('capture_policy','calibration')
    if policy not in('observation','calibration'):raise ValueError('Unknown capture policy')
    if not stability.get('stable')and policy=='calibration':
        raise ValueError('Robot pose is moving or feedback is warming up; hold still and retry · ' + stability_reason(stability))
    warnings = []if stability.get('stable')else['Moving or warming-up observation; excluded from calibration']
    sampling_ok=all(b['timestamp_ns']-a['timestamp_ns']<=100_000_000 for a,b in zip(samples,samples[1:]))
    if not sampling_ok and policy=='calibration':raise ValueError('Calibration measured feedback gap exceeds 100 ms')
    joint_limit_warnings = copy.deepcopy(state.get('joint_limit_warnings', {})) or {n: {'measured_rad':q[n], 'limits_rad':entry['limits']}
                           for n,entry in getattr(mapper, 'profile', {}).get('joints', {}).items()
                           if not entry['limits'][0]-1e-6 <= q[n] <= entry['limits'][1]+1e-6}
    for n,detail in joint_limit_warnings.items():
        warnings.append(f'{n}: measured {np.degrees(detail["measured_rad"]):.2f} deg outside URDF limits; original measurement retained')
    observed = []
    for name in ('side', 'wrist'):
        rgb = images['real_' + name]
        if rgb.dtype != np.uint8 or rgb.ndim != 3 or rgb.shape[2] != 3:
            raise ValueError('Real camera must provide RGB uint8')
        if list(rgb.shape[1::-1]) != profile['cameras'][name]['resolution']:
            raise ValueError('Original image resolution differs from pixel calibration')
        packet = state['timestamps']['real_cameras']['real_' + name]
        t = packet['read_end']['monotonic_ns']
        start = packet['read_start']['monotonic_ns']
        if not start <= t <= now_ns or now_ns - t > 200_000_000:
            raise ValueError(name + ' camera frame is stale; retry Capture')
        if abs(t - feedback_time) > 100_000_000:
            raise ValueError(name + ' image/joint timestamp skew exceeds 100 ms')
        covered=bool(stability.get('stable')and sampling_ok and start>=stability.get('window_start_ns',now_ns+1)and t<=stability.get('window_end_ns',0))
        if not covered and policy=='calibration':
            raise ValueError(name + ' frame is not covered by stable measured feedback')
        if not covered:warnings.append(name+': stable measured coverage unavailable; excluded from calibration')
        blur = blur_variance(rgb)
        observed.append({'camera': name, 'path': name + '.png', 'timestamp_ns': t,
                         'read_start_ns': start, 'sequence': packet['sequence'],
                         'resolution': list(rgb.shape[1::-1]), 'blur_variance': blur,
                         'q_measured': align_measured(samples, t),
                         'joint_skew_ns': t - feedback_time, 'eligible': covered,
                         'timestamp_kind': 'host_read_interval_not_exposure'})
    # Read the recorded applied q of historical snapshots, without generating
    # that retired controller's metadata in new snapshots.
    command = (state.get('joint_control',{}).get('applied_joint_rad') or convert(state['sent_target'])) if state.get('sent_target') is not None else None
    measured = {'timestamp_ns': feedback_time, 'q_measured': [q[n] for n in JOINTS],
                **({'q_native':state['physical_follower_measured_joint_state']} if 'physical_follower_measured_joint_state' in state else {}),
                'q_command': [command[n] for n in JOINTS] if command else None,
                'command_timestamp_ns': state['timestamps']['send']['end']['monotonic_ns'] if command else None,
                'captured_host_ns': now_ns,
                'measured_samples': samples, 'timestamps': state['timestamps'], 'real_stability': stability,
                'precision_raw_feedback': state.get('precision_raw_feedback'), 'tracking': state.get('tracking'),
                'precision_run_configuration': state.get('precision_run_configuration', {})}
    measured.update(precision_observation_only=observation_only, joint_limit_warnings=joint_limit_warnings,
                    sim_pose_matches_measured=state.get('sim_pose_matches_measured'))
    measured.update(mapping_sha256=state['sim_joint_mapping']['sha256'],
                    model_sha256=mapper.profile['urdf_sha256'],joint_order=list(JOINTS),
                    model_units=['rad']*6,hardware_synchronized=False)
    measured.update(capture_policy=policy,capture_request=copy.deepcopy(state.get('capture_request')))
    return measured, observed, warnings


def snapshot_state(device, history, packets, stability):
    """Project an owned feedback window into the existing Snapshot contract."""
    start = stability.get('window_start_ns', history[0]['timestamp_ns'])
    first = max((i for i, row in enumerate(history) if row['timestamp_ns'] <= start), default=0)
    history = history[first:]
    last = history[-1]
    samples = []
    for row in history:
        q = row.get('q_measured')
        if q is None:
            # Builder can also freeze a pre-migration native/raw history.
            q = _sample_angles(row, device.precision_mapper, device.motor_specs)
        samples.append(dict(timestamp_ns=row['timestamp_ns'], raw=row['raw'], q_measured=q))
    return dict(captured_host_ns=time.monotonic_ns(),joint_names=list(JOINTS),sim_joint_mapping=device.precision_mapper.metadata(),precision_observation_only=True,sent_target=None,
        physical_q_measured=samples[-1]['q_measured'],precision_raw_feedback={'follower':last['raw']},
        hardware={'follower':{'motor_specs':device.motor_specs,'identity':device.identity}},measured_samples=samples,
        real_stability=stability,timestamps={'follower':last['feedback_interval'],'real_cameras':{'real_'+n:{k:p[k]for k in('read_start','read_end','sequence')}for n,p in packets.items()}})


def freeze_capture(session,command,sequences):
    """Copy receipt-time observations from existing bounded camera/q buffers."""
    received=time.monotonic_ns();payload=command.get('payload',{})
    requested=payload.get('requested_ns',received);policy=payload.get('policy','observation')
    if type(requested)is not int or not 0<requested<=received or received-requested>1_000_000_000:
        raise ValueError('Capture request timestamp is invalid or older than the retained request window')
    boundary = getattr(getattr(session, 'teleoperation', None), 'alignment_end_ns', 0)
    if getattr(session, 'state', None) == 'ALIGNING' or requested <= boundary:
        raise ValueError('이동 및 대기 구간은 캡처할 수 없습니다')
    if policy not in('observation','calibration'):raise ValueError('Unknown capture policy')
    session.read_observation()
    history=[r for r in session.history if boundary < r['timestamp_ns'] <= requested]
    if not history or requested-history[-1]['timestamp_ns']>200_000_000:
        raise ValueError('No fresh measured feedback at the requested instant')
    assessed = session.stability.at_click(history)
    if set(session.cameras)!={'side','wrist'}:raise ValueError('Both Side/Wrist observations are required')
    feedback_time=history[-1]['timestamp_ns']

    def fresh(packet):
        end=packet['read_end']['monotonic_ns']
        return (requested-end<=200_000_000 and abs(end-feedback_time)<=100_000_000
                and (not boundary or packet['read_start']['monotonic_ns'] > boundary))

    packets={}
    for name,camera in session.cameras.items():
        last_sequence=sequences.get(name,-1)
        if assessed.get('stable') and assessed['max_gap_ms']<=100:
            # The latest frame before the click can be newer than the last
            # feedback sample. Search the covered buffer first.
            packet=camera.nearest(assessed['window_end_ns'],not_after=True)
            if (packet is not None and packet['sequence']>last_sequence and fresh(packet)
                    and packet['read_start']['monotonic_ns']>=assessed['window_start_ns']):
                packets[name]=packet
                continue
        # Preserve the requested observation for appearance when a new
        # covered frame is unavailable. The writer still checks eligibility.
        packet=camera.nearest(requested,not_after=True)
        if packet is None:raise ValueError(name+': no camera receipt before Capture request')
        if not fresh(packet):
            raise ValueError(name+': requested camera/q observation is stale or misaligned')
        if packet['sequence']<=last_sequence:raise ValueError(name+': a new frame is not available yet')
        packets[name]=packet
    if policy == 'calibration' and (not assessed.get('stable') or assessed['max_gap_ms'] > 100):
        raise ValueError('Calibration capture needs an already stable 0.6s observation · ' + stability_reason(assessed))
    state=snapshot_state(session.devices['follower'],history,packets,assessed)
    state.update(captured_host_ns=requested,capture_policy=policy,camera_metadata={n:c.metadata for n,c in session.cameras.items()},
        device_source=session.plan.effective_settings['execution']['device_source'],
        capture_request=dict(command_id=command['command_id'],requested_ns=requested,received_ns=received,observed_ns=time.monotonic_ns(),
            request_time_source='ui_monotonic'if 'requested_ns'in payload else'session_receipt_legacy',
            clock_domain='host_monotonic_ns',timestamp_kind='host_receipt_not_exposure',
            frame_age_at_request_ms={n:(requested-p['read_end']['monotonic_ns'])/1e6 for n,p in packets.items()}))
    return state,{'real_'+n:p['rgb']for n,p in packets.items()},{n:p['sequence']for n,p in packets.items()}


def share_model(root, model):
    """Share the existing portable model closure; never mutate source assets."""
    import os
    from real2sim_builder.export import verify_native_closure
    from ..data.native import link_or_copy_verified,file_sha256
    root=Path(root);model=Path(model).resolve()
    dependencies=verify_native_closure(Path(model.anchor),model)
    common=Path(os.path.commonpath([str(p.parent)for p in dependencies]));files={}
    for source in dependencies:
        relative=Path("model")/source.relative_to(common);target=root/relative;target.parent.mkdir(parents=True,exist_ok=True)
        expected=file_sha256(source)
        link_or_copy_verified(source,target,expected);files[relative.as_posix()]=expected
    return (Path("model")/model.relative_to(common)).as_posix(),files


def save_session(root: Path|str, *, model: Path|str, mapping: dict, samples: list, images: list, metadata: dict, scene=None) -> Path:
    """Publish the existing Builder real2sim.capture/1 format, not a second Dataset.

    Only measured observations are written. No action labels are inferred from q.
    Model dependencies share immutable files; original model bytes stay unchanged.
    """
    from pathlib import Path
    import os,hashlib
    import xml.etree.ElementTree as ET
    from PIL import Image
    from ..data.native import atomic_json
    from real2sim_builder.capture import load_session
    root=Path(root);model=Path(model).resolve()
    reserved={'schema','session_id','group_id','split','purpose','clock','joint_names','joint_units','q_measured_source','joint_mapping','source_robot_sha256','robot','cameras','samples','events','files','quality'}
    if reserved&metadata.keys():raise ValueError('Capture metadata cannot override reserved measurement/identity fields')
    if not samples or len(samples)!=len(images):raise ValueError('Aligned nonempty samples/images required')
    root.mkdir();destination=root;root=destination/'.pending';root.mkdir()
    model_relative,files=share_model(root,model);rows=copy.deepcopy(samples)
    previous=-1
    for index,(row,frames)in enumerate(zip(rows,images)):
        q=np.asarray(row['q_measured']);t=row['timestamp_ns']
        if q.shape!=(6,) or not np.isfinite(q).all() or t<=previous or set(frames)!={'side','wrist'}:raise ValueError('Invalid measured sample/image ordering')
        previous=t;row['images']=[]
        row['quality']={'eligible_for_calibration':False,'reason':'observation recording; independent static/calibration approval absent'}
        for camera,rgb in frames.items():
            if rgb.dtype!=np.uint8 or rgb.shape!=(480,640,3):raise ValueError('640x480 uint8 original RGB required')
            relative=f'images/{index:08d}-{camera}.png';target=root/relative;target.parent.mkdir(exist_ok=True)
            Image.fromarray(rgb).save(target);files[relative]=hashlib.sha256(target.read_bytes()).hexdigest()
            timing=row.get('camera_timing',{}).get(camera,{})
            row['images'].append(dict(camera=camera,blur_variance=blur_variance(rgb),path=relative,resolution=[640,480],sequence=timing.get('sequence',index),timestamp_ns=timing.get('timestamp_ns',t),eligible=timing.get('eligible',True) and row.get('stability',{}).get('stable',True),joint_skew_ns=timing.get('joint_skew_ns',0)))
    atomic_json(root/'samples.json',rows);atomic_json(root/'events.json',[])
    for name in ('samples.json','events.json'):files[name]=hashlib.sha256((root/name).read_bytes()).hexdigest()
    manifest=dict(schema='real2sim.capture/1',session_id=destination.name.replace('-','_'),group_id=destination.name.replace('-','_'),split='train',purpose='demonstration',
        clock=dict(domain='host_monotonic_ns',hardware_synchronized=False,timestamp_kind='host_receipt_not_exposure'),
        joint_names=list(JOINTS),joint_units=['rad']*6,q_measured_source='physical_follower_feedback_converted_to_model',
        joint_mapping=mapping,source_robot_sha256=hashlib.sha256(model.read_bytes()).hexdigest(),
        robot=dict(path=model_relative,mapping_verified=False),
        cameras=[dict(id=n,camera_type=n,resolution=[640,480],color='rgb')for n in ('side','wrist')],samples='samples.json',events='events.json',files=files,
        quality=dict(incomplete=False),**metadata)
    if scene is not None:
        from scene_contract.transforms import resolve_transform
        frames=scene.scene['frames']
        manifest['robot'].update(format='urdf',T_world_base=resolve_transform(frames,source='robot_base',target='world').tolist(),base_provenance={'T_world':'inherited_scene_unverified'})
        manifest['cameras']=[]
        for name in ('side','wrist'):
            camera=scene.scene['cameras'][name];frame=frames[camera['frame_id']];parent=frame['parent']
            if parent not in ('world','robot_base') and not parent.startswith('robot_link_'):raise ValueError('Explicit Scene camera mount link required')
            manifest['cameras'].append(dict(id=name,camera_type=name,parent=parent.removeprefix('robot_link_'),resolution=list(camera['resolution']),K=copy.deepcopy(camera['K']),
                distortion=copy.deepcopy(camera.get('distortion')),T_parent_camera=copy.deepcopy(frame['T_parent_from_frame']),
                provenance={key:'inherited_scene_unverified'for key in ('K','distortion','T_parent_camera')}))
    atomic_json(root/'capture_manifest.yaml',manifest)
    (root/'COMPLETE').write_text('complete\n')
    try:load_session(root)
    except BaseException:
        (root/'COMPLETE').unlink()
        raise
    for child in root.iterdir():
        if child.name!='COMPLETE':os.replace(child,destination/child.name)
    os.replace(root/'COMPLETE',destination/'COMPLETE');root.rmdir()
    return destination


def capture_reason(history,stability,packets,sequences,*,busy=False):
    """Current observation eligibility; accepting a capture request is a separate state."""
    if busy: return 'Pair 렌더/저장 중'
    assessment=stability.assess()
    if not history:
        return 'Follower 실측 관절각 q_measured(rad) 대기'
    if not assessment.get('stable') or assessment.get('max_gap_ms', 0) > 100:
        return 'Follower 자세 안정 대기 · ' + stability_reason(assessment)
    t=history[-1]['timestamp_ns'];now=time.monotonic_ns()
    if not 0 <= now-t <= 200_000_000:
        return 'Follower 실측 관절값 최신성 미충족 · 200ms 이내 필요'
    if set(packets) != {'side','wrist'}:
        return 'Side/Wrist 영상 수신 대기'
    for name,p in packets.items():
        label=name.title()
        if p is None:return label+' 영상 수신 대기'
        age=now-p['read_end']['monotonic_ns'];skew=abs(t-p['read_end']['monotonic_ns'])
        if age < 0:return label+': 카메라 시각 오류'
        if age>200_000_000:return f'{label} 영상 age {age/1e6:.0f}ms >200ms · 새 프레임 대기'
        if skew>100_000_000:return f'{label} 영상↔관절 시간차 {skew/1e6:.0f}ms >100ms · 새 프레임 대기'
        if p['sequence']<=sequences.get(name,-1):return label+': 새 프레임 대기'
    return ''
