"""Report-only checks of recorded clocks, frame alignment and joint telemetry."""
import numpy as np

from .curation import select_split
from .episode_arrays import episode_chunks as _chunks, field_semantics as _field_semantics
from .native import DataError, episode_group, read_array
from .video import frame_seconds, parse_fps


def _read(episode, name, official, group):
    try:
        return np.concatenate(list(_chunks((episode,), name, 4096, official, group=group)))
    except DataError as error:
        if error.code == 'CURATION_FIELD_MISSING':
            return None
        raise


def _distribution(values):
    return dict(min=float(np.min(values)), median=float(np.median(values)),
                p95=float(np.percentile(values, 95)), max=float(np.max(values))) if len(values) else None


def recorded_saturation(episode, mask=None):
    count = (episode.num_frames if episode.stop is None else episode.stop) - episode.start
    if mask is not None and mask.shape == (count, 6):
        return dict(steps=count, saturated_frames=int((mask == 1).any(axis=1).sum()),
                    joint_events=int((mask == 1).sum()))
    stored = episode.metadata.get('saturation')
    if episode.start == 0 and count == episode.num_frames and isinstance(stored, dict) and stored.get('steps') == count:
        frames = stored.get('saturated_frames', stored.get('saturated_steps'))
        joints = stored.get('joint_events')
        if type(frames) is int and type(joints) is int and 0 <= frames <= count and frames <= joints <= 6*count:
            return dict(steps=count, saturated_frames=frames, joint_events=joints)
    return None


def saturation_for_export(episode, *, group=None):
    mask = None
    if episode.format == 'isaac_hdf5':
        try:
            mask = read_array(episode, 'commands/saturation_mask', group=group)
        except KeyError:
            pass  # Optional in historical Native recordings.
    return recorded_saturation(episode, mask)


def _clock(times, indices, fps, expected, index_field):
    steps = np.diff(times) if times is not None else np.array([])
    valid = steps[np.isfinite(steps)]
    if indices is not None and indices.dtype.kind in 'iu' and len(indices) == expected:
        delta = np.diff(indices.astype(np.int64))
        missing = sum(max(0, int(step) - 1) for step in delta)
        duplicates = int((delta == 0).sum())
        backwards = int((delta < 0).sum())
    else:
        missing = (sum(max(0, round(float(step) * fps) - 1) for step in valid if step * fps > 1.5)
                   if fps is not None and times is not None else None)
        duplicates, backwards = int((valid == 0).sum()), int((valid < 0).sum())
        index_field = None
    return dict(expected_frames=expected, clock_frames=len(times) if times is not None else 0,
                estimated_missing=missing, duplicates=duplicates, backwards=backwards, frame_indices=index_field,
                step_error_ms=_distribution(abs(valid - 1/fps)*1000) if fps is not None else None)


def _video_clock(info, start, count, timestamps):
    """Compare decoded presentation timestamps by ordinal, without decoding to RGB."""
    import av

    fps = float(parse_fps(info['fps']))
    offset = float(info.get('from_timestamp', 0.))
    if not np.isfinite(offset):
        raise ValueError('Video clock requires finite FPS and starting PTS')
    first, last = offset + start/fps, offset + (start + count)/fps
    seen, skew = set(), []
    duplicate = off_grid = missing_pts = 0
    with av.open(str(info['path'])) as container:
        stream = container.streams.video[0]
        container.seek(int(first / float(stream.time_base)), stream=stream, backward=True)
        for frame in container.decode(video=0):
            pts = frame_seconds(frame)
            if pts is None:
                missing_pts += 1
                continue
            if pts < first - .5/fps:
                continue
            if pts >= last - .5/fps:
                break
            index = round((pts-first)*fps)
            duplicate += index in seen
            seen.add(index)
            off_grid += abs(pts - (first + index/fps)) > .25/fps
            if timestamps is not None and 0 <= index < len(timestamps) and np.isfinite(timestamps[[0, index]]).all():
                skew.append(abs(pts-first - (timestamps[index]-timestamps[0]))*1000)
    return dict(expected_frames=count, missing_frames=count-len(seen), duplicate_frames=duplicate,
                off_grid_frames=off_grid, missing_pts=missing_pts, video_to_joint_clock_skew_ms=_distribution(skew))


def _episode_report(catalog, episode, official, *, group, inspect_video, velocity_jump):
    native = episode.format == 'isaac_hdf5'
    clock_field, state_field, command_field = (('obs/timestamp', 'obs/policy/joint_pos', 'joint_targets')
                                               if native else ('timestamp', 'observation.state', 'action'))
    expected = (episode.num_frames if episode.stop is None else episode.stop) - episode.start
    measured, missing_fields, bad_shapes, nonfinite = {}, [], {}, {}

    def read(field, width, *, optional=False):
        values = _read(episode, field, official, group)
        if values is None:
            if not optional:
                missing_fields.append(field)
            return None
        if values.shape != (expected, width) and not (width == 1 and values.shape == (expected,)):
            bad_shapes[field] = list(values.shape)
            return None
        if values.dtype.kind not in 'biuf':
            bad_shapes[field] = list(values.shape)
            return None
        nonfinite[field] = int((~np.isfinite(values)).sum())
        return values.reshape(expected) if width == 1 else values

    times = read(clock_field, 1)
    source_time = None if native else read('source.timestamp', 1, optional=True)
    clock = times if source_time is None else source_time
    rate = catalog.execution.get('recording', {}).get('fps') or (catalog.metadata or {}).get('fps')
    if not rate and episode.media:
        rate = next(iter(episode.media.values())).get('fps')
    try:
        fps = float(parse_fps(rate))
    except ValueError:
        fps = None
    index_field = None
    indices = None
    if not native:
        index_field = 'source.frame_index'
        indices = read(index_field, 1, optional=True)
        if indices is None:
            index_field = 'frame_index'
            indices = read(index_field, 1, optional=True)
    for field in (state_field, command_field):
        values = read(field, 6)
        if values is None or clock is None:
            continue
        try:
            if _field_semantics(catalog, field)['unit'] != 'rad':
                continue
        except DataError:
            continue  # Unknown control units do not invalidate the timing report.
        dt = np.diff(clock)
        valid = np.isfinite(dt) & (dt > 0) & np.isfinite(values[:-1]).all(axis=1) & np.isfinite(values[1:]).all(axis=1)
        velocity = np.full((len(dt), 6), np.nan)
        with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
            velocity[valid] = np.diff(values.astype(float), axis=0)[valid]/dt[valid, None]
            valid &= np.isfinite(velocity).all(axis=1)
            jumps = np.abs(np.diff(velocity, axis=0)[valid[:-1] & valid[1:]])
        measured[field] = dict(peak_abs_velocity_rad_s=float(np.max(abs(velocity[valid]))) if valid.any() else None,
                               velocity_jump_events=int((jumps > velocity_jump).any(axis=1).sum()))
    timing = {}
    for camera in dict.fromkeys(('side', 'wrist', *episode.media)):
        prefix = 'obs/camera_timing/' + camera
        captures = read(prefix + '/timestamp_s', 1, optional=True) if native else None
        available = read(prefix + '/available', 1, optional=True) if captures is not None else None
        shared = None if captures is None or times is None else abs(captures-times)*1000
        repeated_capture = None
        if shared is not None:
            mask = np.isfinite(shared)
            if available is not None:
                mask &= available == 1
            shared = _distribution(shared[mask])
            if mask.any():
                repeated_capture = int(((np.diff(captures) == 0) & mask[1:] & mask[:-1]).sum())
        video = None
        if inspect_video and camera in episode.media:
            try:
                video = _video_clock(episode.media[camera], episode.start, expected, clock)
            except (OSError, ValueError, TypeError, ZeroDivisionError, IndexError, KeyError) as error:
                video = {'error': str(error)}
        timing[camera] = dict(measured_capture_skew_ms=shared, repeated_capture_timestamps=repeated_capture, video=video)
    mask = read('commands/saturation_mask', 6, optional=True) if native else None
    return dict(episode_id=episode.selection_id or episode.episode_id, frames=expected,
                clock=_clock(clock, indices, fps, expected, index_field),
                duration_s=float(clock[-1]-clock[0]) if clock is not None and np.isfinite(clock[[0, -1]]).all() else None,
                nonfinite=nonfinite, missing_fields=missing_fields, bad_shapes=bad_shapes, joint_motion=measured,
                saturation=recorded_saturation(episode, mask), timing_coverage=dict(cameras=timing,
                    missing_views=[camera for camera in timing if camera not in episode.media]))


def validate_dataset(source, *, split=None, inspect_video=True, velocity_jump_rad_s=5.):
    """Return independent diagnostic observations. Never edit, filter or resplit inputs."""
    from .curation import _catalog

    if not np.isfinite(velocity_jump_rad_s) or velocity_jump_rad_s <= 0:
        raise ValueError('Velocity jump threshold must be positive and finite')
    catalog = _catalog(source)
    rows, official = [], {}
    for episode in select_split(catalog, split):
        try:
            with episode_group(episode) as group:
                rows.append(_episode_report(catalog, episode, official, group=group, inspect_video=inspect_video,
                                            velocity_jump=velocity_jump_rad_s))
        except (OSError, ValueError, KeyError) as error:
            rows.append(dict(episode_id=episode.selection_id or episode.episode_id,
                             frames=(episode.num_frames if episode.stop is None else episode.stop)-episode.start,
                             error=str(error)))
    summary = dict(episodes=len(rows), unreadable=sum('error' in row for row in rows),
                   episode_length_frames=_distribution([row['frames'] for row in rows]),
                   episode_duration_s=_distribution([row['duration_s'] for row in rows if row.get('duration_s') is not None]),
                   nonfinite_values=sum(sum(row.get('nonfinite', {}).values()) for row in rows))
    return dict(report_only=True, dataset=str(catalog.root), split=split,
                velocity_jump_threshold_rad_s=velocity_jump_rad_s, summary=summary, episodes=rows)
