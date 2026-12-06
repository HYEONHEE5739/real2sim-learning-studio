"""Plan and telemetry formats with explicit source and acquisition clocks."""
from pathlib import Path

import numpy as np

from robot_learning_workbench.data.native import file_sha256, read_json
from robot_learning_workbench.robot.calibration import JOINTS

from .trajectory import MAX_AMPLITUDE, MAX_SPEED

PLAN_SCHEMA = 'so101.system-id.trajectory/1'
LOG_SCHEMA = 'so101.system-id.telemetry/1'
SIM_SCHEMA = 'so101.system-id.replay/1'
NANOSECONDS = 1_000_000_000


def new_output(path, *inputs):
    out = Path(path).resolve()
    protected = Path(__file__).resolve().parents[2]/'workbench_runs'
    if out.exists() or Path(path).is_symlink():
        raise ValueError(f'New output path required: {out}')
    if out.is_relative_to(protected) or any(out.is_relative_to(Path(p).resolve()) for p in inputs):
        raise ValueError(f'Output overlaps protected experiment inputs: {out}')
    return out


def _stream(rows):
    if not isinstance(rows, list) or not 2 <= len(rows) <= 25_000:
        raise ValueError('At least two and at most 25,000 rows per stream are required')
    time_ns = [row['time_ns'] for row in rows]
    if (any(type(t) is not int or not 0 <= t <= 2**63-1 for t in time_ns)
            or any(a >= b for a, b in zip(time_ns, time_ns[1:]))):
        raise ValueError('Timestamps must be strictly increasing nonnegative int64 nanoseconds')
    return np.array(time_ns, dtype=np.int64), _values([row['q_rad'] for row in rows])


def _values(values):
    array = np.asarray(values)
    if array.dtype.kind not in 'fiu' or array.ndim != 2 or array.shape[1] != 6 or not np.isfinite(array).all():
        raise ValueError('Expected one finite numeric value per SO-101 axis in every row')
    return array.astype(float)


def read_plan(path, rig):
    plan = read_json(path)
    if (plan.get('schema') != PLAN_SCHEMA or tuple(plan.get('joint_order', ())) != JOINTS
            or plan.get('identity') != rig.identity or plan.get('joint_space') != 'real_model_rad'
            or plan.get('axis') not in JOINTS or plan.get('shape') not in ('step', 'ramp', 'sine')):
        raise ValueError('Trajectory does not bind the loaded Scene, P2, axis and joint contract')
    if type(plan.get('amplitude_rad')) not in (float, int) or not 0 < abs(plan['amplitude_rad']) <= MAX_AMPLITUDE:
        raise ValueError('Trajectory amplitude is outside the preflight envelope')
    _stream(plan['commands'])
    return plan


def read_telemetry(path, plan_path, plan):
    """Return rebased timestamps and raw calibrated Follower model radians."""
    data = read_json(path)
    source = data.get('source')
    if (data.get('schema') != LOG_SCHEMA or data.get('trajectory_sha256') != file_sha256(plan_path)
            or tuple(data.get('joint_order', ())) != JOINTS or data.get('joint_space') != 'real_model_rad'
            or source not in ('synthetic', 'hardware')
            or data.get('clock') != ('host_monotonic_ns' if source == 'hardware' else 'synthetic_monotonic_ns')):
        raise ValueError('Telemetry needs an explicit common clock, pinned trajectory SHA, source and joint contract')
    cn, command = _stream(data['commands'])
    fn, measured = _stream(data['feedback'])
    # Compare only the interval covered by both streams. Require a common
    # initial baseline instead of shifting any stream to hide latency.
    if not cn[0] <= fn[0] <= cn[0]+100_000_000 or fn[-1] > cn[-1] or fn[-1] <= cn[0]+1_000_000_000:
        raise ValueError('Need feedback from the initial hold through the commanded interval')
    if cn[-1]-cn[0] > 60*NANOSECONDS or np.max(np.diff(fn)) > 200_000_000:
        raise ValueError('Telemetry exceeds 60 s or contains a feedback gap over 200 ms')
    tc = (cn-cn[0])/NANOSECONDS
    tf = (fn-cn[0])/NANOSECONDS
    axis = JOINTS.index(plan['axis'])
    offsets = command - np.asarray(plan['neutral_real_rad'])
    inactive = [i for i in range(6) if i != axis]
    if (np.max(np.abs(offsets[:, inactive])) > .002 or np.max(np.abs(offsets[:, axis])) > abs(plan['amplitude_rad'])+.002
            or np.ptp(command[:, axis]) < .006 or np.max(np.abs(offsets[0])) > .002):
        raise ValueError('Logged targets depart from the planned single-axis excitation or initial hold')
    if np.any(np.abs(np.diff(command, axis=0)) > MAX_SPEED*np.diff(tc)[:, None]+.002):
        raise ValueError('Logged targets exceed the safe slew envelope')
    baseline = tf < .25
    if np.count_nonzero(baseline) < 4 or np.max(np.ptp(measured[baseline], axis=0)) > .005:
        raise ValueError('Need at least four quiet feedback rows in the first 250 ms')
    if np.max(np.abs(measured[0]-np.asarray(plan['neutral_real_rad']))) > .01:
        raise ValueError('Measured initial pose differs from the preflighted neutral pose')
    optional = {}
    for name in ('velocity_rad_s', 'servo_load_raw', 'servo_current_a'):
        values = [row.get(name) for row in data['feedback']]
        available = np.array([value is not None for value in values])
        if available.any():
            sample = _values([value for value in values if value is not None])
            optional[name] = {'available': available, 'values': sample}
    return data, tc, command, tf, measured, optional
