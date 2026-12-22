"""Integer encoder goals and explicit model/Teleop targets; no engine or bus writes."""
import numpy as np
from dataclasses import dataclass
from collections.abc import Mapping,Sequence
from typing import TYPE_CHECKING
from scene_contract.joint_targets import TargetRejected as TargetRejected, checked_target as checked_target
from .calibration import JOINTS,values
if TYPE_CHECKING:
    from .devices import Follower


def command_target(measured, *, leader_mapper, follower, model_bounds, engine_bounds=None):
    """Bound a measured Leader pose in radians using the Follower's own calibration."""
    requested = values(measured)
    if leader_mapper.profile['urdf_sha256'] != follower.precision_mapper.profile['urdf_sha256']: raise ValueError('Leader/Follower model mismatch')
    return encode_model_target([requested[n] for n in JOINTS],follower=follower,model_bounds=model_bounds,engine_bounds=engine_bounds)


def encode_model_target(requested: Sequence[float]|np.ndarray, *, follower: 'Follower', model_bounds: Mapping[str,Sequence[float]], engine_bounds: np.ndarray|None=None, joint_order: Sequence[str]=JOINTS, units: str='model_rad') -> tuple[np.ndarray,dict,dict]:
    """Shared pure preflight for model targets; never connect, activate or send."""
    mapper=follower.precision_mapper
    bounds=np.array([model_bounds[n] for n in JOINTS],dtype=float)
    if bounds.shape!=(6,2) or not np.isfinite(bounds).all(): raise ValueError('Expected finite model bounds')
    if engine_bounds is not None:
        engine=np.asarray(engine_bounds,dtype=float)
        if engine.shape!=(6,2) or not np.isfinite(engine).all(): raise ValueError('Expected finite engine bounds')
        bounds[:,0]=np.maximum(bounds[:,0],engine[:,0]);bounds[:,1]=np.minimum(bounds[:,1],engine[:,1])
    if np.any(bounds[:,0]>bounds[:,1]): raise ValueError('No common model/engine/motor range')
    motor_bounds=mapper.command_limits(dict(zip(JOINTS,bounds.tolist())))
    bounds=np.array([motor_bounds[n] for n in JOINTS])
    saturation={};goal=checked_target(requested,limits=bounds,applied_dtype=np.float64,joint_order=joint_order,units=units,diagnostics=saturation)
    diagnostics={'requested_model_rad':dict(zip(JOINTS,np.asarray(requested).tolist())),'bounds_rad':bounds.tolist(),'hardware_measured':False,'saturation':saturation}
    try:
        command, actual = follower.encode_goal(dict(zip(JOINTS, goal.tolist())))
        q = np.array([actual[n] for n in JOINTS])
        if np.any(q<bounds[:,0]) or np.any(q>bounds[:,1]):raise ValueError('Encoded motor target outside approved bounds')
    except Exception as error:
        error.command_preflight={**diagnostics,'encoding_possible':False,'reason':str(error)}
        raise
    return q,command,{**diagnostics,'encoded_model_rad':actual,'encoding_possible':True}


@dataclass(frozen=True)
class MemoryAlignmentPath:
    """Synthetic joint-space fixture. Never a clearance or drive rating for hardware.

    Each forbidden region is a closed box in JOINTS order. Reject even an
    intersection with the bounding box of the sweep, including its interior.
    """
    velocity: tuple = (.40, .35, .35, .40, .45, .35)
    acceleration: tuple = (10., 10., 10., 10., 12., 10.)
    forbidden: tuple = ()  # (hazard, lower_rad6, upper_rad6)
    tracking: float = .15
    settled_error: float = np.deg2rad(1.)
    settled_speed: float = .025
    settle_ns: int = 600_000_000

    def check(self, start, end):
        limits = np.asarray((self.velocity, self.acceleration), dtype=float)
        if (limits.shape != (2, 6) or not np.isfinite(limits).all() or np.any(limits <= 0)
                or not 0 < self.settled_error < .15 or not 0 < self.settled_speed < min(self.velocity)
                or type(self.settle_ns) is not int or self.settle_ns <= 0):
            raise ValueError('정렬 속도·가속도 또는 안정 허용치 확인 불가')
        low, high = np.minimum(start, end), np.maximum(start, end)
        for hazard, lower, upper in self.forbidden:
            box = np.asarray((lower, upper), dtype=float)
            if box.shape != (2, 6) or not np.isfinite(box).all() or np.any(box[0] > box[1]):
                raise ValueError('정렬 경로 형상 확인 불가')
            if np.all((low <= box[1]) & (high >= box[0])):
                raise ValueError(f'정렬 경로 충돌 또는 끼임 위험 · {hazard}')


class AlignmentMotion:
    """One rest-to-rest move to a fixed, already quantized Follower goal."""

    def __init__(self, path, start, target, now, *, binding, measured, quantum):
        self.path, self.binding = path, binding
        self.start, self.end = start.copy(), target.copy()
        self.low = np.minimum(np.minimum(start, target), measured)
        self.high = np.maximum(np.maximum(start, target), measured)
        path.check(start, target)
        self.quantum = quantum + 1e-12
        self.best_error = np.abs(measured - target)
        # Quintic smoothstep has peak |s'|=1.875 and |s''|<6. Reserve
        # headroom for encoder rounding and check every integer goal too.
        distance = np.abs(target - start)
        self.duration = max(.25, float(np.max(3 * distance / path.velocity)),
                            float(np.max(np.sqrt(12 * distance / path.acceleration))))
        self.deadline = now + int((2 * self.duration + 3) * 1e9)
        self.elapsed = 0.
        self.last_ns = self.sample_ns = now
        self.sample, self.previous = measured.copy(), start.copy()
        self.velocity = np.zeros(6)
        self.stalled_since = np.full(6, now, dtype=np.int64)
        self.stable_since = None
        self.settled = False

    def check(self, q):
        if not np.isfinite(q).all() or np.any((q < self.low) | (q > self.high)):
            raise ValueError('저속 이동 경로 이탈')

    def check_measured(self, measured):
        # One count of feedback dither is not extra command travel.
        if not np.isfinite(measured).all() or np.any(
                (measured < self.low - self.quantum) | (measured > self.high + self.quantum)):
            raise ValueError('저속 이동 경로 이탈')
        if np.any(np.abs(measured - self.previous) > self.path.tracking):
            raise ValueError('저속 이동 추종 오차 초과 · tracking error')

    def advance(self, now, sample_ns, measured):
        self.check_measured(measured)
        if now > self.deadline:
            raise ValueError('저속 이동 시간 초과')
        if sample_ns < self.sample_ns or now < self.last_ns:
            raise ValueError('저속 이동 시각 역행')
        # Never catch up missed ticks.
        self.elapsed += min((now - self.last_ns) / 1e9, 1 / 30)
        u = min(1., self.elapsed / self.duration)
        weight = u**3 * (10 + u * (-15 + 6 * u))
        error = np.abs(measured - self.end)
        delta = np.abs(measured - self.sample)
        if self.stable_since is not None and np.any(error > self.path.settled_error):
            raise ValueError('정착 중 Follower 유지 자세 이탈')
        # Completion tolerance must not mask a stall on the way to the target.
        progressing = error < self.best_error - self.quantum
        self.best_error[progressing] = error[progressing]
        progressing |= (error <= self.path.settled_error) | (np.abs(measured - self.previous) <= .005)
        self.stalled_since[progressing] = now
        if np.any(now - self.stalled_since > 800_000_000):
            raise ValueError('Follower 저속 이동 추종 정체')
        dt = (sample_ns - self.sample_ns) / 1e9
        # Exact equality belongs to the encoded endpoint only. Compare speed
        # over the whole window too, so a one-count-per-tick drift cannot settle.
        if (u == 1 and np.array_equal(self.previous, self.end) and 0 < dt <= .2
                and np.all(error <= self.path.settled_error)
                and np.all(delta <= self.quantum + self.path.settled_speed * dt)):
            if self.stable_since is None:
                self.stable_since = sample_ns
                self.stable_origin = measured.copy()
            age = sample_ns - self.stable_since
            if np.any(abs(measured - self.stable_origin) > self.quantum + self.path.settled_speed * (age / 1e9)):
                self.stable_since = None
            elif age >= self.path.settle_ns:
                self.settled = True
        else:
            self.stable_since = None
        self.sample, self.sample_ns = measured.copy(), sample_ns
        return self.end if u == 1 else self.start + (self.end - self.start) * weight

    def check_encoded(self, encoded, now):
        self.check(encoded)
        if np.any(np.abs(self.sample - encoded) > self.path.tracking):
            raise ValueError('저속 목표가 검증된 추종 오차 초과')
        seconds = (now - self.last_ns) / 1e9
        if seconds <= 0:
            if not np.array_equal(encoded, self.previous):
                raise ValueError('정렬 명령 시간 간격 없음')
            return
        velocity = (encoded - self.previous) / seconds
        acceleration = (velocity - self.velocity) / seconds
        if np.any(np.abs(velocity) > self.path.velocity) or np.any(np.abs(acceleration) > self.path.acceleration):
            raise ValueError('정수 RAW 정렬 목표 속도·가속도 초과')
        self.last_ns, self.previous, self.velocity = now, encoded.copy(), velocity
