"""Versioned, ROS-independent file boundary for one recorded episode."""
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import median

SCHEMA = 'workbench.ros2-episode/1'
JOINTS = ('shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper')
CAMERAS = ('side', 'wrist')
NANOSECONDS = 1_000_000_000


def transform_digest(edges):
    return sha256(json.dumps(edges, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def recorded_times(joint_times, camera_times):
    """Rebase onto one episode clock, preserving signed capture skew."""
    joints = [float(value) for value in joint_times]
    if not joints or not all(map(math.isfinite, joints)):
        raise ValueError('Finite recorded joint times required')
    if any(len(values) != len(joints) for values in camera_times.values()):
        raise ValueError('Camera timestamps must use the joint-row indexing')
    # A nonzero ROS epoch leaves room for a camera that preceded the first joint.
    origin = min([joints[0], *(float(value) for stamps in camera_times.values()
                                for value in stamps if value is not None)])
    def stamp(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('Finite recorded camera times required')
        return NANOSECONDS + round((number - origin) * NANOSECONDS)
    stamps = [stamp(value) for value in joints]
    if any(a >= b for a, b in zip(stamps, stamps[1:])):
        raise ValueError('Recorded joint timestamps must be strictly increasing')
    return [{'joint_ns': joint, 'camera_ns': {camera: stamp(values[i]) if values[i] is not None else None
                                            for camera, values in camera_times.items()}}
            for i, joint in enumerate(stamps)]


def timing_report(rows, stream, observed, *, tolerance_ns):
    """Match by recorded row, preserving negative skew and quantifying loss."""
    counts = Counter(index for index, _ in observed)
    stamps = [stamp for _, stamp in observed]
    issues = missing = mismatches = outliers = unknown = 0
    skew = []
    for index, row in enumerate(rows):
        missing += int(not counts[index])
        if stream != 'joint' and row['camera_ns'].get(stream) is None:
            unknown += 1
    for index, stamp in observed:
        if index is None or not 0 <= index < len(rows):
            issues += 1
            continue
        row = rows[index]
        expected = row['joint_ns'] if stream == 'joint' else row['camera_ns'].get(stream)
        mismatches += stamp != (expected if expected is not None else row['joint_ns'])
        if expected is not None:
            delta_ns = stamp - row['joint_ns']
            skew.append(delta_ns)
            outliers += abs(delta_ns) > tolerance_ns
    absolute_ms = sorted(abs(value) / 1e6 for value in skew)
    return dict(expected_frames=len(rows), received_frames=len(observed), missing_frames=missing,
                missing_rate=missing / len(rows), duplicate_rows=sum(n-1 for i, n in counts.items() if i is not None),
                unexpected_rows=issues, stamp_mismatches=mismatches, unavailable_source_stamps=unknown,
                nonincreasing_stamps=sum(a >= b for a, b in zip(stamps, stamps[1:])),
                median_signed_skew_ms=median(skew) / 1e6 if skew else None,
                p95_abs_skew_ms=absolute_ms[math.ceil(.95 * len(skew))-1] if skew else None,
                max_abs_skew_ms=max(absolute_ms, default=None), out_of_tolerance=outliers)


def new_output(path, *protected):
    """Reject existing outputs and destinations under immutable inputs."""
    out = Path(path).resolve()
    if out.exists() or Path(path).is_symlink():
        raise ValueError(f'New output path required: {out}')
    if any(out.is_relative_to(Path(root).resolve()) for root in protected):
        raise ValueError(f'Output is inside an input: {out}')
    return out


def validate_header(header):
    if header.get('schema') != SCHEMA or tuple(header.get('joint_order', ())) != JOINTS:
        raise ValueError('Unsupported bridge schema or joint order')
    if header.get('joint_units') != 'rad' or set(header['cameras']) != set(CAMERAS):
        raise ValueError('Six radian joints and Side/Wrist camera metadata required')
    rows = header.get('rows', [])
    stamps = [row['joint_ns'] for row in rows]
    if (not stamps or any(type(value) is not int or value < 0 for value in stamps)
            or any(a >= b for a, b in zip(stamps, stamps[1:]))):
        raise ValueError('Strictly increasing nonnegative joint nanoseconds required')
    for row in rows:
        if len(row['q_rad']) != len(JOINTS) or not all(math.isfinite(q) for q in row['q_rad']):
            raise ValueError('Six finite model-radian positions required')
        if (set(row['camera_ns']) != set(CAMERAS)
                or any(value is not None and (type(value) is not int or value < 0) for value in row['camera_ns'].values())):
            raise ValueError('Expected Side/Wrist camera nanoseconds or explicit nulls')
