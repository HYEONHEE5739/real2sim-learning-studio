"""Report-only checks of recorded clocks, frame alignment and joint telemetry."""
from pathlib import Path

import numpy as np

from .curation import EVALUATION_STAGES, select_split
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


def _video_clock(info, start, count, timestamps, *, locations=None, clock_skew=None):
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
            if locations is not None and (index in seen or abs(pts - (first + index/fps)) > .25/fps):
                locations.add(index)
            duplicate += index in seen
            seen.add(index)
            off_grid += abs(pts - (first + index/fps)) > .25/fps
            if timestamps is not None and 0 <= index < len(timestamps) and np.isfinite(timestamps[[0, index]]).all():
                delta = abs(pts-first - (timestamps[index]-timestamps[0]))
                skew.append(delta * 1000)
                if clock_skew is not None:
                    clock_skew[index] = delta
    if locations is not None:
        locations.update(set(range(count)) - seen)
        if missing_pts:
            locations.update(range(count))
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


_TRIAGE_DEFAULTS = dict(window_frames=30, max_lag_ticks=8, min_pairs=20, min_correlation=.60,
                        peak_margin=.10, sim_lag_limit=3, real_lag_limit=4, min_stop_frames=15,
                        min_usable_frames=30, min_bad_frames=3, sim_skew_ticks=2, real_skew_ticks=3,
                        initial_error_rad=.15)


def _triage_settings(overrides):
    settings = {**_TRIAGE_DEFAULTS, **(overrides or {})}
    if (settings.keys() != _TRIAGE_DEFAULTS.keys()
            or any(type(value) not in (int, float) or not np.isfinite(value) or value <= 0
                   for value in settings.values())
            or any(type(settings[key]) is not int for key, value in _TRIAGE_DEFAULTS.items()
                   if type(value) is int)
            or settings['max_lag_ticks'] >= settings['window_frames'] - 1
            or settings['min_pairs'] >= settings['window_frames']
            or settings['min_correlation'] > 1 or settings['peak_margin'] > 1
            or any(settings[key] < 2 or settings[key] > settings['max_lag_ticks']
                   for key in ('sim_lag_limit', 'real_lag_limit'))):
        raise ValueError('Invalid Triage thresholds')
    return settings


def _lag_peak(scores, settings):
    ranked = sorted(((score, lag) for lag, score in enumerate(scores) if score is not None),
                    key=lambda item: (-item[0], item[1]))
    empty = dict(lag_ticks=None, correlation=None, margin=None, reason='insufficient_motion_or_pairs')
    if not ranked:
        return empty
    score, lag = ranked[0]
    rivals = [rival for rival, alternative in ranked if abs(alternative - lag) > 1]
    margin = float(score - max(rivals)) if rivals else None
    confident = score >= settings['min_correlation'] and (margin is None or margin >= settings['peak_margin'])
    return dict(lag_ticks=lag if confident else None, correlation=score, margin=margin,
                reason=None if confident else 'weak_or_ambiguous_peak')


def _lag_window(command, response, settings):
    scores, gripper = [], []
    for lag in range(settings['max_lag_ticks'] + 1):
        if len(command) - lag < settings['min_pairs']:
            scores.append(None)
            gripper.append(None)
            continue
        pair = command[:len(command) - lag], response[lag:]
        correlations = []
        for x, y in zip(pair[0].T, pair[1].T):
            valid = np.isfinite(x) & np.isfinite(y)
            if valid.sum() < settings['min_pairs'] or min(x[valid].std(), y[valid].std()) <= 1e-6:
                correlations.append(None)
            else:
                correlations.append(float(np.corrcoef(x[valid], y[valid])[0, 1]))
        arms = [value for value in correlations[:5] if value is not None]
        scores.append(float(np.median(arms)) if arms else None)
        gripper.append(correlations[5])
    return {**_lag_peak(scores, settings), 'gripper': _lag_peak(gripper, settings)}


def estimate_joint_lag(target, measured, timestamps, *, max_lag_ticks=8, _settings=None) -> dict:
    """Estimate response lag from joint increments on the intact recorded time axis."""
    settings = _settings or {**_TRIAGE_DEFAULTS, 'max_lag_ticks': max_lag_ticks}
    if type(settings['max_lag_ticks']) is not int or not 0 <= settings['max_lag_ticks'] < settings['window_frames'] - 1:
        raise ValueError('max_lag_ticks must be a nonnegative integer smaller than the window')
    target, measured, timestamps = (np.asarray(value, dtype=float) for value in (target, measured, timestamps))
    if timestamps.ndim != 1 or target.shape != (len(timestamps), 6) or measured.shape != target.shape:
        raise ValueError('Aligned timestamp and six-axis command and response arrays required')
    ticks = np.diff(timestamps)
    valid = ticks[np.isfinite(ticks) & (ticks > 0)]
    nominal = float(np.median(valid)) if len(valid) else None
    if nominal is None:
        return dict(lag_ticks=None, lag_ms=None, windows=[], reason='no_valid_clock')
    width = settings['window_frames']
    windows = []
    for start in range(0, len(timestamps), width):
        stop = min(start + width, len(timestamps))
        if stop - start <= settings['min_pairs']:
            break
        intervals = ticks[start:stop - 1]
        if not (np.isfinite(intervals) & (intervals > 0) & (intervals <= 1.5 * nominal)).all():
            windows.append(dict(start=start, end=stop, lag_ticks=None, reason='broken_clock'))
            continue
        command, response = np.diff(target[start:stop], axis=0), np.diff(measured[start:stop], axis=0)
        windows.append(dict(start=start, end=stop, **_lag_window(command, response, settings)))
    confident = [row for row in windows if row['lag_ticks'] is not None]
    delays = [row['lag_ticks'] for row in confident]
    lag = sorted(delays)[(len(delays) - 1) // 2] if delays else None
    return dict(lag_ticks=lag, lag_ms=lag * nominal * 1000 if lag is not None else None, windows=windows,
                confidence=float(np.median([row['correlation'] for row in confident])) if confident else None,
                reason=None if confident else 'no_confident_window')


def _intervals(mask, minimum=1):
    transitions = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(start), int(end)) for start, end in zip(transitions[::2], transitions[1::2])
            if end - start >= minimum]


def _triage_range(signals, profile, settings, start, end):
    from .quality import _command_idle

    times = signals['timestamps'][start:end]
    target = signals['target'][start:end]
    measured = signals['measured'][start:end]
    count = end - start
    fps = signals['fps']
    period = 1 / fps
    dt = np.diff(times)
    missing = signals['missing'][start:end].copy()
    missing |= ~np.isfinite(times) | ~np.isfinite(measured).all(axis=1)
    if signals['lag_unavailable'] is None and not signals['dispatch_sparse']:
        missing |= ~np.isfinite(target).all(axis=1)
    broken = ~np.isfinite(dt) | (dt <= 0)
    broken |= dt > 1.5 * period
    if signals['indices'] is not None:
        broken |= np.diff(signals['indices'][start:end]) != 1
    # A broken edge affects the later observation. Dropping the edge itself
    # suffices when the remaining selection starts there with a valid row.
    clock_breaks = np.r_[False, broken]
    saturated = signals['saturated'][start:end]
    bad = {}
    for key, mask, minimum in (
        ('missing_or_invalid_frame', missing, 1),
        ('broken_frame_clock', clock_breaks, 1),
        ('sustained_saturation', saturated, settings['min_bad_frames']),
    ):
        bad[key] = _intervals(mask, minimum)
    lag = (estimate_joint_lag(target, measured, times, _settings=settings)
           if signals['lag_unavailable'] is None else
           dict(lag_ticks=None, lag_ms=None, windows=[], confidence=None, reason=signals['lag_unavailable']))
    lag_limit = settings[profile + '_lag_limit']
    high_lag = np.zeros(count, dtype=bool)
    for before, after in zip(lag['windows'], lag['windows'][1:]):
        if all(row['lag_ticks'] is not None and row['lag_ticks'] > lag_limit for row in (before, after)):
            high_lag[before['start']:after['end']] = True
    bad['sustained_lag'] = _intervals(high_lag)
    bad['sustained_skew'] = []
    skew = {}
    for name, values in signals['skew'].items():
        selected = values[start:end]
        skew[name] = _distribution(selected[np.isfinite(selected)] * 1000)
        bad['sustained_skew'].extend(_intervals(selected > period * settings[profile + '_skew_ticks'],
                                                settings['min_bad_frames']))
    with np.errstate(divide='ignore', invalid='ignore'):
        velocity = np.diff(target, axis=0) / dt[:, None]
    usable = np.isfinite(velocity).all(axis=1) & ~broken
    idle = _command_idle(velocity) & usable
    moving = np.r_[False, usable & ~idle]
    stop_runs = _intervals(idle, settings['min_stop_frames'])
    if moving.any():
        bad['edge_idle'] = [(lo, min(count, hi + 1)) for lo, hi in stop_runs if lo == 0 or hi == count - 1]
        tracking = abs(target - measured).max(axis=1) > settings['initial_error_rad']
        tracking_runs = _intervals(tracking, settings['min_bad_frames'])
        if tracking_runs and tracking_runs[0][0] == 0:
            bad['initial_tracking_error'] = tracking_runs[:1]
    elif usable.sum() >= settings['min_stop_frames']:
        bad['no_usable_motion'] = [(0, count)]
    warnings = []
    if saturated.any() and not bad['sustained_saturation']:
        warnings.append('isolated_saturation')
    if any(row['lag_ticks'] is not None and row['lag_ticks'] > 2 for row in lag['windows']):
        warnings.append('lag_above_two_ticks')
    if any(row and row['max'] > period * 1000 for row in skew.values()):
        warnings.append('skew_above_one_tick')
    return {key: runs for key, runs in bad.items() if runs}, moving, lag, skew, warnings, (
        float(idle.sum() / usable.sum()) if usable.any() else None)


def classify_episode(signals, *, profile, thresholds=None) -> dict:
    """Classify aligned arrays and recommend an original-index half-open range."""
    settings = _triage_settings(thresholds)
    if profile not in ('sim', 'real'):
        raise ValueError('Episode profile must be sim or real')
    times = np.asarray(signals['timestamps'], dtype=float)
    count = len(times)
    target = np.asarray(signals['target'], dtype=float)
    measured = np.asarray(signals['measured'], dtype=float)
    fps = float(signals['fps'])
    if (times.shape != (count,) or target.shape != (count, 6) or measured.shape != (count, 6)
            or count == 0 or not np.isfinite(fps) or fps <= 0):
        raise ValueError('Nonempty aligned six-axis arrays and positive FPS required')
    source_start = signals.get('start', 0)
    indices = signals.get('indices')
    arrays = dict(signals, fps=fps, target=target, measured=measured, timestamps=times,
                  indices=np.asarray(indices) if indices is not None else None,
                  missing=np.asarray(signals.get('missing', np.zeros(count)), dtype=bool),
                  saturated=np.asarray(signals.get('saturated', np.zeros(count)), dtype=bool),
                  skew={key: np.asarray(value, dtype=float) for key, value in signals.get('skew', {}).items()},
                  lag_unavailable=signals.get('lag_unavailable'),
                  dispatch_sparse=signals.get('dispatch_sparse', False))
    aligned = [arrays['missing'], arrays['saturated'], *arrays['skew'].values()]
    if arrays['indices'] is not None:
        aligned.append(arrays['indices'])
    if any(value.shape != (count,) for value in aligned):
        raise ValueError('Triage masks and timestamps must have the same length')
    bad, moving, lag, skew, warnings, idle_fraction = _triage_range(arrays, profile, settings, 0, count)
    grade, trim = 'PASS', None
    candidate = None
    if bad:
        # A defect between usable movements cannot be removed by clipping
        # the leading/trailing edges without dropping part of the task.
        blocked = np.zeros(count, dtype=bool)
        for intervals in bad.values():
            for lo, hi in intervals:
                blocked[lo:hi] = True
        active = np.flatnonzero(moving & ~blocked)
        if len(active) and not blocked[active[0]:active[-1] + 1].any():
            before = np.flatnonzero(blocked[:active[0]])
            after = np.flatnonzero(blocked[active[-1] + 1:]) + active[-1] + 1
            lo = int(before[-1] + 1) if len(before) else 0
            hi = int(after[0]) if len(after) else count
            if hi - lo >= settings['min_usable_frames']:
                remaining, _, _, _, _, _ = _triage_range(arrays, profile, settings, lo, hi)
                if not remaining:
                    candidate = [lo + source_start, hi + source_start]
        grade, trim = ('SALVAGE', candidate) if candidate else ('RECOLLECT', None)
    if signals.get('unlocalized_saturation'):
        warnings.append('saturation_locations_unavailable')
        grade, trim = 'RECOLLECT', None
    for window in lag['windows']:
        window['start'] += source_start
        window['end'] += source_start
    return dict(grade=grade, training_eligible=grade == 'PASS' and not signals.get('evaluation', False),
                reasons=list(bad) + warnings, lag_ticks=lag['lag_ticks'], lag_ms=lag['lag_ms'],
                confidence=lag.get('confidence'), lag=lag, skew_ms=skew, trim=trim,
                command_idle_fraction=idle_fraction,
                intervals={key: sorted({(source_start + lo, source_start + hi) for lo, hi in intervals})
                           for key, intervals in bad.items()})


def _triage_episode(catalog, episode, official, profile, settings, *, group):
    native = episode.format == 'isaac_hdf5'
    recording = catalog.execution.get('recording', {})
    stage = catalog.execution.get('stage')
    clock, state, command = (('obs/timestamp', 'obs/policy/joint_pos', 'joint_targets') if native else
                             ('timestamp', 'observation.state', 'action'))
    real_eval = stage == 'real_evaluation' or recording.get('joint_targets_role') == 'policy_preview'
    real_dispatch = real_eval and (episode.metadata.get('execution_mode') or catalog.execution.get('mode')) == 'execute'
    prefix = 'obs/evaluation/encoded_follower_target_rad'
    if real_eval:
        command = prefix
    count = (episode.num_frames if episode.stop is None else episode.stop) - episode.start

    def read(name, shape, required=False):
        values = _read(episode, name, official, group)
        if values is None and not required:
            return None
        if values is not None and values.dtype.kind in 'biuf' and (values.shape == shape or
                (len(shape) == 1 and values.shape == (shape[0], 1))):
            return values.reshape(shape)
        raise ValueError(f'Missing or malformed recording field {name}')

    times = read(clock, (count,), required=True)
    state_values = read(state, (count, 6), required=True)
    source_times = read('source.timestamp', (count,)) if not native else None
    if source_times is not None:
        times = source_times
    indices = None
    if not native:
        indices = read('source.frame_index', (count,))
        if indices is None:
            indices = read('frame_index', (count,))
        if indices is not None and indices.dtype.kind not in 'iu':
            raise ValueError('Noninteger frame indices')
    fps = float(parse_fps(recording.get('fps') or (catalog.metadata or {}).get('fps') or
                          next(iter(episode.media.values()), {}).get('fps')))
    target = read(command, (count, 6), required=not real_eval)
    lag_unavailable = None
    missing = set()
    if real_eval:
        sent = read('obs/events/command_sent', (count,))
        available = read(prefix + '_available', (count,))
        if not real_dispatch or sent is None or not (sent == 1).any():
            target, lag_unavailable = np.full((count, 6), np.nan), 'no_dispatched_command'
        elif target is None or available is None:
            missing.update(np.flatnonzero(sent == 1).tolist())
            target, lag_unavailable = np.full((count, 6), np.nan), 'dispatched_target_unavailable'
        else:
            missing.update(np.flatnonzero((sent == 1) & ((available != 1) |
                                                         ~np.isfinite(target).all(axis=1))).tolist())
            target = np.where(((sent == 1) & (available == 1))[:, None], target, np.nan)
    elif _field_semantics(catalog, command)['unit'] != 'rad':
        lag_unavailable = 'joint_semantics_unconfirmed'
    if native and not real_eval:
        action_time = read('action_timestamp', (count,))
        if action_time is not None:
            mismatch = ~np.isfinite(action_time) | (abs(action_time - times) > .25 / fps)
            missing.update(np.flatnonzero(mismatch).tolist())
    capture, measured_skew, logical_skew, pts_skew = {}, {}, {}, {}
    video_details = {}
    views = {key for key in recording.get('streams', {}) if key in ('side', 'wrist')}
    views |= set(((catalog.metadata or {}).get('control_contract') or {}).get('cameras', {}))
    if not views and (stage in EVALUATION_STAGES or recording.get('resolution') == [640, 480]):
        views = {'side', 'wrist'}
    for name in sorted(views | episode.media.keys()):
        if name not in episode.media:
            missing.update(range(count))
            video_details[name] = {'error': 'Required view missing'}
        else:
            pts_skew[name] = np.full(count, np.nan)
            video_details[name] = _video_clock(episode.media[name], episode.start, count, times,
                                               locations=missing, clock_skew=pts_skew[name])
        if native:
            prefix = 'obs/camera_timing/' + name
            timestamps = read(prefix + '/timestamp_s', (count,))
            available = read(prefix + '/available', (count,))
            if timestamps is not None and available is not None:
                capture[name] = np.where(available == 1, timestamps, np.nan)
                missing.update(np.flatnonzero((available != 1) | ~np.isfinite(timestamps)).tolist())
                backwards = np.diff(capture[name]) < 0
                repeated = np.diff(capture[name]) == 0
                missing.update((np.flatnonzero(backwards) + 1).tolist())
                for lo, hi in _intervals(repeated, settings['min_bad_frames']):
                    missing.update(range(lo + 1, hi + 1))
                measured_skew[name] = abs(capture[name] - times)
            else:
                logical = read('obs/camera_timestamps/' + name, (count,))
                if logical is not None:
                    logical_skew[name] = abs(logical - times)
    if 'side' in capture and 'wrist' in capture:
        measured_skew['side_to_wrist'] = abs(capture['side'] - capture['wrist'])
    saturation = read('commands/saturation_mask', (count, 6)) if native else None
    stored = recorded_saturation(episode, saturation)
    signals = dict(target=target, measured=state_values, timestamps=times, indices=indices, fps=fps,
                   start=episode.start, missing=np.isin(np.arange(count), list(missing)),
                   skew={**{f'pts:{name}': value for name, value in pts_skew.items()},
                         **{f'logical:{name}': value for name, value in logical_skew.items()}, **measured_skew},
                   lag_unavailable=lag_unavailable, dispatch_sparse=real_eval,
                   evaluation=stage in EVALUATION_STAGES or episode.metadata.get('lineage_stage') in EVALUATION_STAGES
                   or catalog.execution.get('review_only') is True)
    if saturation is not None:
        if not np.isin(saturation, (0, 1)).all():
            raise ValueError('Invalid saturation mask')
        signals['saturated'] = (saturation == 1).any(axis=1)
    elif stored and stored['saturated_frames']:
        signals['unlocalized_saturation'] = True
    row = classify_episode(signals, profile=profile, thresholds=settings)
    row.update(saturation=stored, coverage=dict(
        measured_skew_ms={name: row['skew_ms'].get(name) if name in measured_skew else None
                          for name in sorted(set(views) | episode.media.keys() | {'side_to_wrist'})},
        logical_skew_ms={name: row['skew_ms'][f'logical:{name}'] for name in logical_skew},
        video_pts=video_details, command_field=command, state_field=state,
        clock=recording.get('timestamp_clock') or ('simulation_tick' if profile == 'sim' else 'recorded_observation')))
    return row


def triage_dataset(source, *, split=None, profile='auto', thresholds=None) -> dict:
    """Read recorded episodes and report diagnostics without saving a selection."""
    from collections import Counter
    from .curation import _catalog

    if profile not in ('auto', 'sim', 'real'):
        raise ValueError('Triage profile must be auto, sim or real')
    settings = _triage_settings(thresholds)
    if not Path(source).exists():
        raise ValueError(f'dataset · 데이터 경로 누락 · {Path(source).resolve()}')
    catalog = _catalog(source)
    if profile == 'auto':
        profile = ('real' if catalog.execution.get('engine') == 'real' or
                   catalog.execution.get('stage') == 'real_evaluation' else 'sim')
    rows, official = [], {}
    for episode in select_split(catalog, split):
        identity = dict(episode_id=episode.selection_id or episode.episode_id,
                        frames=(episode.num_frames if episode.stop is None else episode.stop) - episode.start)
        try:
            with episode_group(episode) as group:
                row = _triage_episode(catalog, episode, official, profile, settings, group=group)
        except (OSError, ValueError, KeyError, DataError) as error:
            row = dict(grade='RECOLLECT', training_eligible=False, reasons=['unreadable_required_data'],
                       trim=None, lag_ticks=None, lag_ms=None, confidence=None, skew_ms={}, coverage={},
                       intervals={}, error=str(error))
        rows.append({**identity, **row})
    counts = dict.fromkeys(('PASS', 'SALVAGE', 'RECOLLECT'), 0)
    counts.update(Counter(row['grade'] for row in rows))
    return dict(schema_version=1, kind='dataset_triage', dataset=str(catalog.root), scope='selected_episodes',
                report_only=True, settings=dict(profile=profile, split=split, thresholds=settings),
                summary=dict(episodes=len(rows), reason_counts=dict(Counter(
                    reason for row in rows for reason in row['reasons']))),
                grade_counts=counts, episodes=rows, findings=[])
