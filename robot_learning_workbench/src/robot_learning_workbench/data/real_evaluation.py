"""Reviewable Native recordings of real observations and policy outputs."""
from pathlib import Path
from tempfile import TemporaryDirectory

from .native import NativeRun, atomic_json, native_api, plain


MANUAL_OUTCOMES = ('success', 'grasp_failure', 'drop_failure', 'place_failure', 'other')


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
    from dataclasses import asdict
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


def save_manual_label(run, episode_id, *, outcome, note='', initial_position=None, expected_version):
    """Serialize writers using the run directory itself and atomically publish the sidecar."""
    import fcntl
    import os
    from .native import load_catalog

    root = Path(run).resolve()
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        catalog = load_catalog(root)
        current = read_manual_labels(catalog)
        if type(expected_version) is not int or expected_version != current['version']:
            raise ValueError('Manual label version changed. Reload the run before saving.')
        if episode_id not in {ep.episode_id for ep in catalog.episodes}:
            raise ValueError('Manual label requires a saved episode from this run')
        labels = current['episodes']
        if outcome is None:
            if episode_id not in labels:
                return current
            del labels[episode_id]
        else:
            labels[episode_id] = _manual_label(outcome, note, initial_position,
                                              catalog.execution.get('scene_identity'))
        current['version'] += 1
        atomic_json(root / 'manual-labels.json', current)
        return current
    finally:
        os.close(fd)


class RealEvaluationRecording:
    def __init__(self, plan):
        self.plan = plan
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
        for writer in self.writers.values():
            if not writer._closed:
                writer.abort()
        if self.temp is not None:
            self.temp.cleanup()

    def save(self, report):
        import torch
        from ..robot.calibration import JOINTS

        plan = self.plan
        policy = report.get('policy', {})
        instruction = plan.effective_settings['execution'].get('task_instruction')
        checkpoint = getattr(plan, 'resolved_inputs', {}).get('policy', {}).get('path')
        policy_type = getattr(plan, 'input_documents', {}).get('policy_config', {}).get('type')
        execution = dict(stage='real_evaluation', engine='real', review_only=True, single_task=instruction,
                         scene_identity=plain(getattr(plan, 'scene_identity', None)),
                         urdf_sha256=(policy.get('control_contract') or {}).get('robot_model_sha256'),
                         policy_checkpoint=checkpoint, policy_checkpoint_step=policy.get('step'),
                         policy_type=policy_type, mode=report.get('mode'),
                         recording=dict(units='model_rad', fps=30, joint_order=list(JOINTS),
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
        with NativeRun(plan.output_path, execution) as owner:
            segment = owner.segment('real-evaluation-1')
            claim = owner.claim_attempt(segment)
            episode_id = None
            if self.rows:
                episode, _ = native_api()
                ep = episode()
                ep.success = False  # Native HDF5 stores a bool; diagnostics.success preserves unknown.
                start_ns = self.rows[0]['timestamp_ns']
                for row in self.rows:
                    def tensor(key):
                        return torch.tensor(row[key], dtype=torch.float64)
                    ep.add('actions', tensor('policy_action_model_rad'))
                    ep.add('joint_targets', tensor('policy_action_model_rad'))
                    ep.add('obs/policy/joint_pos', tensor('q_measured'))
                    ep.add('obs/timestamp', torch.tensor((row['timestamp_ns'] - start_ns) / 1e9, dtype=torch.float64))
                    ep.add('obs/evaluation/policy_observation_rad', tensor('policy_observation_model_rad'))
                    ep.add('obs/events/command_sent', torch.tensor(row.get('command_sent') is True))
                    for name in ('side', 'wrist'):
                        prefix = 'obs/camera_timing/' + name
                        stamp = row.get('camera_timing', {}).get(name, {}).get('timestamp_ns')
                        ep.add(prefix + '/available', torch.tensor(type(stamp) is int))
                        ep.add(prefix + '/timestamp_s',
                               torch.tensor((stamp-start_ns)/1e9 if type(stamp) is int else 0., dtype=torch.float64))
                    for key in ('real_command_preview_rad', 'encoded_follower_target_rad'):
                        values = row.get(key)
                        ep.add('obs/evaluation/' + key, torch.tensor(values or [0.] * 6, dtype=torch.float64))
                        ep.add('obs/evaluation/' + key + '_available', torch.tensor(values is not None))
                episode_id = 'real-evaluation-1'
                segment.write_episode(ep, episode_id=episode_id, metadata=diagnostics,
                                      media=media, independent_media=True)
            segment.record_attempt(claim, status=status, episode_id=episode_id, diagnostics=diagnostics)
            segment.commit()
        return int(episode_id is not None)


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

            output.mkdir(parents=True, exist_ok=True)
            atomic_json(output / filename, report)
            if 'inference_benchmark' in report:
                atomic_json(output / 'inference_benchmark.json', report['inference_benchmark'])
            manifest_writer(recording.plan, policy_record=policy_record, correction=report.get('joint_correction'))
        finally:
            recording.close()
