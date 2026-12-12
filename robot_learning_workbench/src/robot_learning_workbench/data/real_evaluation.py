"""Reviewable Native recordings of real observations and policy outputs."""
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .native import NativeRun, atomic_json, native_api, plain


MANUAL_OUTCOMES = ('success', 'grasp_failure', 'drop_failure', 'place_failure', 'other')
COMMAND_KINDS = {'none': 0, 'initial_hold': 1, 'policy': 2, 'gripper': 3, 'unknown': 4}


def rollout_limits(options):
    """Persist the live worker's actual defaults, including an explicitly uncapped timeout."""
    if options.get('strategy') == 'base':
        return {'strategy': 'base', 'duration_s': options['duration_s']}
    return {'strategy': 'episodic', 'max_frames': options.get('max_frames', 1),
            'timeout_s': options.get('timeout_s')}


def manual_score_eligible(execution, attempt):
    """Older execute attempts may lack a count. Only explicit evidence rules out action."""
    detail = attempt.get('diagnostics', {})
    return (bool(attempt.get('episode_id')) and attempt.get('status') == 'unscored'
            and detail.get('execution_mode', execution.get('mode')) == 'execute'
            and detail.get('command_sent') is not False
            and detail.get('execution_outcome') != 'no_policy_action'
            and detail.get('policy_actions') != 0)


def _policy_action_count(sent, kinds):
    """Count confirmed policy dispatches, keeping ambiguous legacy commands unknown."""
    import numpy as np

    sent, kinds = np.asarray(sent).reshape(-1), np.asarray(kinds).reshape(-1)
    if (sent.dtype.kind != 'b' or kinds.dtype.kind not in 'iu' or sent.shape != kinds.shape
            or not np.array_equal(sent, kinds != COMMAND_KINDS['none'])
            or not np.isin(kinds, [COMMAND_KINDS[k] for k in ('none', 'initial_hold', 'policy', 'gripper')]).all()):
        return None
    return int(np.count_nonzero(kinds == COMMAND_KINDS['policy']))


def _legacy_policy_count(episode):
    from .native import episode_group

    # A successful promotion already established a nonempty policy interval.
    if (episode.metadata.get('training_promotion') or {}).get('frame_range'):
        return None
    with episode_group(episode) as group:
        events = group.get('obs/events') if group is not None else None
        shapes = ((episode.num_frames,), (episode.num_frames, 1))
        if events is None or any(key not in events or events[key].shape not in shapes
                                 for key in ('command_sent', 'command_kind')):
            return None
        return _policy_action_count(events['command_sent'][()], events['command_kind'][()])


def attempts_with_policy_counts(catalog, attempts):
    """Recover missing per-episode counts in memory from older typed recordings."""
    if catalog.execution.get('recording', {}).get('command_kinds') != COMMAND_KINDS:
        return attempts
    episodes = {ep.episode_id: ep for ep in catalog.episodes}
    result = []
    for attempt in attempts:
        detail = attempt.get('diagnostics', {})
        ep = episodes.get(attempt.get('episode_id'))
        if (ep is not None and detail.get('policy_actions') is None
                and manual_score_eligible(catalog.execution, attempt)):
            count = _legacy_policy_count(ep)
            if count is not None:
                attempt = dict(attempt, diagnostics=dict(detail, policy_actions=count))
        result.append(attempt)
    return result


def _manual_label(outcome, note, position, scene_identity):
    import math

    if outcome not in MANUAL_OUTCOMES or not isinstance(note, str):
        raise ValueError('Invalid manual outcome or note')
    label = {'outcome': outcome, 'note': note}
    if position is not None:
        if not isinstance(position, dict) or set(position) != {
            'object_id', 'frame', 'xy_m', 'scene_manifest_sha256', 'source'
        }:
            raise ValueError('Initial position requires object, frame, XY, Scene SHA and source')
        xy = position['xy_m']
        scene_sha = (scene_identity or {}).get('manifest_sha256')
        if (not scene_sha or position['scene_manifest_sha256'] != scene_sha
                or position['source'] != 'operator_measured'
                or any(not isinstance(position[key], str) or not position[key].strip() for key in ('object_id', 'frame'))
                or not isinstance(xy, (tuple, list)) or len(xy) != 2
                or not all(type(value) in (int, float) and math.isfinite(value) for value in xy)):
            raise ValueError('Expected measured XY in the recorded Scene frame and metres')
        label['initial_position'] = {**position, 'xy_m': list(xy)}
    return label


def read_manual_labels(run):
    """Read the sidecar against the exact original Native catalog."""
    from .native import Catalog, load_catalog, read_json

    catalog = run if isinstance(run, Catalog) else load_catalog(run)
    if catalog.kind != 'native' or catalog.execution.get('stage') != 'real_evaluation':
        raise ValueError('Manual labels require an original Real Eval run')
    path = catalog.root / 'manual-labels.json'
    identity = asdict(catalog.identity)
    if not path.exists():
        return dict(schema_version=1, dataset_identity=identity, version=0, episodes={})
    doc = read_json(path)
    if (not isinstance(doc, dict) or doc.get('schema_version') != 1 or doc.get('dataset_identity') != identity
            or type(doc.get('version')) is not int or doc['version'] < 1 or not isinstance(doc.get('episodes'), dict)):
        raise ValueError('Manual label sidecar schema or Native dataset identity mismatch')
    valid_ids = {ep.episode_id for ep in catalog.episodes}
    for episode_id, row in doc['episodes'].items():
        if episode_id not in valid_ids or not isinstance(row, dict):
            raise ValueError('Manual label references an unknown episode')
        _manual_label(row.get('outcome'), row.get('note'), row.get('initial_position'),
                      catalog.execution.get('scene_identity'))
    return doc


@contextmanager
def locked_evaluation(source, *, expected_identity, expected_version):
    """Lock the underlying run even for a curated selection, then recheck both bindings."""
    import fcntl
    from .curation import _parent
    from .native import _inactive, load_catalog

    selected = base = load_catalog(source)
    while base.kind == 'curated':
        base = _parent(base)
    root = base.root
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        require_closed_evaluation(root)
        with _inactive(root):
            current = load_catalog(source, expected=selected.identity)
            original = load_catalog(root, expected=base.identity) if selected.kind == 'curated' else current
            require_closed_evaluation(root)
            if (not os.path.samestat(os.fstat(fd), root.stat())
                    or expected_identity is not None and asdict(current.identity) != expected_identity):
                raise ValueError('Evaluation identity changed. Reload the run before saving.')
            labels = read_manual_labels(original) if original.execution.get('stage') == 'real_evaluation' else None
            if type(expected_version) is not int or expected_version != (labels['version'] if labels else 0):
                raise ValueError('Manual label version changed. Reload the run before saving.')
            # Keep the write on the locked inode even if the directory is renamed on Linux.
            directory = Path('/proc/self/fd') / str(fd)
            yield current, labels, directory if directory.is_dir() else root
    finally:
        os.close(fd)


def save_manual_label(run, episode_id, *, outcome, note='', initial_position=None, expected_version,
                      expected_identity=None):
    """Serialize writers using the run directory itself and atomically publish the sidecar."""
    with locked_evaluation(run, expected_identity=expected_identity, expected_version=expected_version) as locked:
        catalog, current, directory = locked
        if catalog.kind != 'native' or current is None:
            raise ValueError('Manual labels require an original Real Eval run')
        if episode_id not in {ep.episode_id for ep in catalog.episodes}:
            raise ValueError('Manual label requires a saved episode from this run')
        labels = current['episodes']
        if outcome is None:
            if episode_id not in labels:
                return current
            del labels[episode_id]
        else:
            labels[episode_id] = _manual_label(outcome, note, initial_position, catalog.execution.get('scene_identity'))
        current['version'] += 1
        atomic_json(directory / 'manual-labels.json', current)
        return current


def require_closed_evaluation(root):
    from .native import read_json

    if read_json(Path(root) / 'run.json').get('closed') is not True:
        raise ValueError('Finish the Real Evaluation before labeling or exporting it')


def promotion_frame_range(sent, available):
    """Return one contiguous interval of confirmed commands, in frame coordinates."""
    import numpy as np

    masks = (np.asarray(sent), np.asarray(available))
    if any(mask.ndim != 1 and not (mask.ndim == 2 and mask.shape[1] == 1) for mask in masks):
        raise ValueError('One command flag per frame required')
    sent, available = (mask.reshape(-1) for mask in masks)
    if sent.dtype != bool or available.dtype != bool or sent.shape != available.shape:
        raise ValueError('Aligned boolean command masks required')
    indices = np.flatnonzero(sent)
    if not len(indices):
        raise ValueError('No confirmed Follower command')
    start, stop = int(indices[0]), int(indices[-1]) + 1
    if not sent[start:stop].all() or not available[start:stop].all():
        raise ValueError('Missing command or encoded target inside the selected policy episode')
    return start, stop


def _policy_frame_range(sent, available, command_kind):
    """Keep a leading hold for review and require an uninterrupted policy interval."""
    import numpy as np

    start, stop = promotion_frame_range(sent, available)
    sent = np.asarray(sent).reshape(-1)
    kinds = np.asarray(command_kind)
    if kinds.shape not in (sent.shape, (len(sent), 1)) or kinds.dtype.kind not in 'iu':
        raise ValueError('One integer command_kind per frame required')
    kinds = kinds.reshape(-1)
    if not np.array_equal(sent, kinds != COMMAND_KINDS['none']):
        raise ValueError('command_kind and command_sent disagree')
    while start < stop and kinds[start] == COMMAND_KINDS['initial_hold']:
        start += 1
    if start == stop:
        raise ValueError('정책 동작 0건 · initial_hold만 송신하여 policy 학습 대상에서 제외')
    if not (kinds[start:stop] == COMMAND_KINDS['policy']).all():
        raise ValueError('Unknown or non-policy command_kind inside the selected interval')
    return start, stop


def recorded_policy_range(group, episode):
    """Revalidate the original HDF5 flags against the interval sealed at recording."""
    if 'obs/events/command_kind' not in group:
        raise ValueError('명령 종류(command_kind)가 없어 정책 동작을 확인할 수 없습니다')
    sent = group['obs/events/command_sent'][()]
    if sent.size != episode.num_frames:
        raise ValueError('Recorded command count differs from the episode')
    interval = _policy_frame_range(sent, group['obs/evaluation/encoded_follower_target_rad_available'][()],
                                   group['obs/events/command_kind'][()])
    if list(interval) != episode.metadata['training_promotion'].get('frame_range'):
        raise ValueError('Policy frame range changed since recording')
    return interval


def validate_training_targets(encoded, real_to_sim):
    """Project the delivered encoder targets through the observation calibration."""
    import numpy as np

    values = np.asarray(encoded, dtype=float)
    if values.ndim != 2 or values.shape[1] != 6 or not len(values) or not np.isfinite(values).all():
        raise ValueError('Finite six-axis encoded Follower targets required')
    corrected = np.asarray([real_to_sim(row) for row in values])
    if corrected.shape != values.shape or not np.isfinite(corrected).all():
        raise ValueError('Invalid calibrated Follower target')
    return corrected


class RealEvaluationRecording:
    def __init__(self, plan):
        self.plan = plan
        self.owner = None
        self.check_ownership = lambda: None
        self.directory_identity = None
        self.real_to_sim = None
        self.saved = 0
        self.attempt = 1
        self.new_attempt()

    def check_output(self):
        self.check_ownership()
        path = self.plan.output_path
        if self.directory_identity is None:
            if os.path.lexists(path):
                raise FileExistsError(f'다른 실행의 출력 경로입니다 · {path}')
        elif not os.path.samestat(self.directory_identity, path.lstat()):
            raise RuntimeError(f'평가 출력이 교체되었습니다 · {path}')

    def new_attempt(self):
        self.rgb_writers = {}
        self.rgb_hashes = {}
        self.promotion_error = None
        self.rows = []
        self.writers = {}
        self.media_error = None
        self.temp = None
        self.finalized = False

    def add(self, row, images):
        self.rows.append(row)
        if not images or self.media_error:
            return
        try:
            from .video import AsyncVideoWriter
            if not self.writers:
                if self.temp is None:
                    self.temp = TemporaryDirectory(prefix='workbench-real-eval-video-')
                for name, image in images.items():
                    height, width = image.shape[:2]
                    self.writers[name] = AsyncVideoWriter(
                        Path(self.temp.name) / (name + '.mp4'), width=width, height=height)
            if set(self.writers) != set(images):
                raise ValueError('Camera selection changed during recording')
            for name, writer in self.writers.items():
                if not writer.offer(images[name]):
                    raise RuntimeError('Live video encoder did not keep up')
        except Exception as error:
            self.media_error = str(error)

    def offer_policy_rgb(self, pixels):
        """A full or failed promotion stream disqualifies only this attempt."""
        if self.promotion_error:
            return
        from .video import AsyncVideoWriter
        try:
            if set(pixels) != {'side', 'wrist'}:
                raise ValueError('Both rectified cameras required')
            if self.temp is None:
                self.temp = TemporaryDirectory(prefix='workbench-real-eval-video-')
            for name, image in pixels.items():
                if name not in self.rgb_writers:
                    path = Path(self.temp.name) / ('policy-' + name + '.mp4')
                    self.rgb_writers[name] = AsyncVideoWriter(path, codec='libx264rgb', crf=0)
                    self.rgb_hashes[name] = []
                if not self.rgb_writers[name].offer(image):
                    raise ValueError('Corrected RGB queue full')
                self.rgb_hashes[name].append(sha256(image.tobytes()).hexdigest())
        except Exception as error:
            self.promotion_error = str(error)

    def _promotion(self, segment, report, command_kinds):
        import numpy as np
        import shutil
        from .native import file_sha256

        try:
            if self.promotion_error:
                raise ValueError(self.promotion_error)
            start, stop = _policy_frame_range(
                [row.get('command_sent') is True for row in self.rows],
                [row.get('encoded_follower_target_rad') is not None for row in self.rows],
                command_kinds)
            if set(self.rgb_writers) != {'side', 'wrist'}:
                raise ValueError('Missing lossless policy images')
            selected = self.rows[start:stop]
            encoded = [row['encoded_follower_target_rad'] for row in selected]
            for row, action in zip(selected, validate_training_targets(encoded, self.real_to_sim), strict=True):
                row['sent_target_sim_rad'] = action.tolist()
            media = {}
            for name, writer in self.rgb_writers.items():
                writer.close()
                if writer.frames != len(self.rows):
                    raise ValueError('Policy RGB count differs from recorded frames')
                path = segment.folder / writer.video_path.name
                shutil.copyfile(writer.video_path, path)
                with path.open('rb') as stream:
                    os.fsync(stream.fileno())
                media[name] = dict(file=path.name, sha256=file_sha256(path),
                                   frame_sha256=self.rgb_hashes[name])
            from .native import digest
            signals = [[row[key] for key in ('policy_observation_model_rad', 'encoded_follower_target_rad',
                                             'sent_target_sim_rad')] for row in selected]
            return dict(media=media, control_contract=report['policy']['control_contract'],
                        frame_range=[start, stop], signals_sha256=digest(np.asarray(signals, dtype=np.float64).tolist()))
        except Exception as error:
            for view in ('side', 'wrist'):
                (segment.folder / ('policy-' + view + '.mp4')).unlink(missing_ok=True)
            return dict(error=str(error))

    def _media(self):
        if self.media_error:
            return {}
        try:
            for writer in self.writers.values():
                writer.close()
                if writer.frames != len(self.rows):
                    raise ValueError('Recorded camera and joint counts differ')
        except Exception as error:
            self.media_error = str(error)
            return {}
        return {name: writer.video_path for name, writer in self.writers.items()}

    def close(self):
        try:
            self.close_media()
        finally:
            if self.owner is not None:
                self.owner.close()

    def close_media(self):
        for writer in (*self.writers.values(), *self.rgb_writers.values()):
            if not writer._closed:
                writer.abort()
        if self.temp is not None:
            self.temp.cleanup()

    def save(self, report):
        if self.attempt > 1 and not self.rows and report['status'] in ('cancelled', 'FAILED'):
            return self.saved
        return self.commit_episode(report, partial=(
            self.plan.effective_settings['execution'].get('episodes', 1) > 1
            and report['status'] in ('FAILED', 'cancelled')
        ))

    def commit_episode(self, report, *, discard=False, partial=False):
        import torch
        from ..robot.calibration import JOINTS

        plan = self.plan
        policy = report.get('policy', {})
        instruction = plan.effective_settings['execution'].get('task_instruction')
        checkpoint = getattr(plan, 'resolved_inputs', {}).get('policy', {}).get('path')
        policy_type = getattr(plan, 'input_documents', {}).get('policy_config', {}).get('type')
        execution = dict(stage='real_evaluation', engine='real', review_only=True, training_eligible=False, single_task=instruction,
                         scene_identity=plain(getattr(plan, 'scene_identity', None)),
                         urdf_sha256=(policy.get('control_contract') or {}).get('robot_model_sha256'),
                         policy_checkpoint=checkpoint, policy_checkpoint_step=policy.get('step'),
                         policy_type=policy_type, mode=report.get('mode'),
                         **rollout_limits(plan.effective_settings['execution']),
                         recording=dict(units='model_rad', fps=30, joint_order=list(JOINTS), command_kinds=COMMAND_KINDS,
                                        joint_targets_role='policy_preview', timestamp_clock='measured_monotonic_relative'))
        source_status = report['status']
        failed = source_status in ('FAILED', 'REJECTED')
        cancelled = source_status in ('cancelled', 'CANCELLED', 'APPROVAL_TIMEOUT')
        status = 'failure' if failed else 'cancelled' if cancelled else 'unscored'
        category = (report.get('failure_reason', 'execution_error') if failed else 'approval_timeout' if source_status == 'APPROVAL_TIMEOUT' else
                    'cancelled' if cancelled else 'observation_only' if report.get('mode') in ('observe_only', 'offline') else 'task_not_scored')
        media = self._media()
        diagnostics = dict(status=status, success=False if failed else None, task_success=None,
                           category=category, success_source='no_measured_task_verdict',
                           policy_checkpoint=checkpoint, policy_type=policy_type, engine='real',
                           task_instruction=instruction, steps=len(self.rows), command_sent=report.get('command_sent', False),
                           execution_mode=report.get('mode'), gripper_command=report.get('motion'),
                           device_identity=report.get('identity'), calibration=report.get('mapping'),
                           joint_correction=report.get('joint_correction'), camera_metadata=report.get('camera_metadata'),
                           policy_camera_projection_sha256=report.get('policy_camera_projection_sha256'))
        if failed:
            diagnostics.update(failure_reason=category, error=report.get('error'))
        if self.media_error:
            diagnostics['media_error'] = self.media_error
            report['native_media_error'] = self.media_error
        if self.owner is None:
            self.check_output()
            self.owner = NativeRun(plan.output_path, execution)
            self.directory_identity = plan.output_path.lstat()
        self.check_output()
        owner = self.owner
        public_id = f'real-evaluation-{self.saved + 1}'
        intent = public_id if self.attempt == self.saved + 1 else f'{public_id}-attempt-{self.attempt}'
        segment = owner.segment(intent)
        claim = owner.claim_attempt(segment)
        episode_id = None
        if discard:
            diagnostics.update(category='operator_discard', attempt=self.attempt)
            status = 'cancelled'
        if self.rows and not discard:
            command_kinds = [COMMAND_KINDS.get(row.get('command_kind', 'unknown' if row.get('command_sent') else 'none'),
                                               COMMAND_KINDS['unknown']) for row in self.rows]
            if report.get('mode') == 'execute' and status == 'unscored' and not partial:
                diagnostics['policy_actions'] = _policy_action_count(
                    [row.get('command_sent') is True for row in self.rows], command_kinds)
                diagnostics['training_promotion'] = self._promotion(segment, report, command_kinds)
            episode, _ = native_api()
            ep = episode()
            ep.success = False  # Native HDF5 stores a bool; diagnostics.success preserves unknown.
            start_ns = self.rows[0]['timestamp_ns']
            for row, kind in zip(self.rows, command_kinds, strict=True):
                def tensor(key):
                    return torch.tensor(row[key], dtype=torch.float64)
                ep.add('actions', tensor('policy_action_model_rad'))
                ep.add('joint_targets', tensor('policy_action_model_rad'))
                ep.add('obs/policy/joint_pos', tensor('q_measured'))
                ep.add('obs/timestamp', torch.tensor((row['timestamp_ns'] - start_ns) / 1e9, dtype=torch.float64))
                ep.add('obs/evaluation/policy_observation_rad', tensor('policy_observation_model_rad'))
                ep.add('obs/events/command_sent', torch.tensor(row.get('command_sent') is True))
                ep.add('obs/events/command_kind', torch.tensor(kind, dtype=torch.uint8))
                for name in ('side', 'wrist'):
                    prefix = 'obs/camera_timing/' + name
                    stamp = row.get('camera_timing', {}).get(name, {}).get('timestamp_ns')
                    ep.add(prefix + '/available', torch.tensor(type(stamp) is int))
                    ep.add(prefix + '/timestamp_s',
                           torch.tensor((stamp-start_ns)/1e9 if type(stamp) is int else 0., dtype=torch.float64))
                for key in ('real_command_preview_rad', 'encoded_follower_target_rad', 'sent_target_sim_rad'):
                    values = row.get(key)
                    ep.add('obs/evaluation/' + key, torch.tensor(values or [0.] * 6, dtype=torch.float64))
                    ep.add('obs/evaluation/' + key + '_available', torch.tensor(values is not None))
            episode_id = f'partial-attempt-{self.attempt}' if partial else public_id
            segment.write_episode(ep, episode_id=episode_id, metadata=diagnostics,
                                  media=media, independent_media=True)
        segment.record_attempt(claim, status=status, episode_id=episode_id,
                               diagnostics={k: v for k, v in diagnostics.items() if k != 'training_promotion'})
        segment.commit()
        self.attempt += 1
        if episode_id is not None and not partial:
            self.saved += 1
        return self.saved


def save_real_evaluation(recording, report, filename, *, policy_record=None, manifest_writer=None):
    """Keep the existing hardware report available even if Native publication fails."""
    output = recording.plan.output_path
    try:
        if recording.finalized:
            return 0
        recording.finalized = True
        return recording.save(report)
    except Exception as error:
        report['native_recording_error'] = str(error)
        if report.get('status') not in ('FAILED', 'REJECTED'):
            raise
        return 0
    finally:
        try:
            if manifest_writer is None:
                from ..learning.experiment import write_experiment_manifest as manifest_writer

            recording.check_output()
            if recording.directory_identity is None:
                output.mkdir(parents=True)
                recording.directory_identity = output.lstat()
            atomic_json(output / filename, report)
            if 'inference_benchmark' in report:
                atomic_json(output / 'inference_benchmark.json', report['inference_benchmark'])
            manifest_writer(recording.plan, policy_record=policy_record, correction=report.get('joint_correction'))
        finally:
            recording.close()
