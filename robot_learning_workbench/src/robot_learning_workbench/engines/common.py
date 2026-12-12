"""Shared workflow contracts for the native MuJoCo and Isaac stages."""

import time
from pathlib import Path

import numpy as np
from scene_contract.objects import present_objects

from ..attempt_progress import attempt_result_summary
from ..data.native import NativeRun, collection_settings, history, load_catalog, open_native, resume_to
from ..data.workflow_migration import WORKFLOW_CONTRACT_VERSION
from ..data.publication import publish_attempt, publish_generation
from ..recipe import _plain, target_feedback_regions, workflow_sources
from ..tasks.registry import TaskError


def collection_options(plan):
    previous = plan.resolved_inputs.get('resume_dataset')
    return collection_settings(plan.effective_settings['execution'], plan.output_path,
                               stage=plan.stage, resume_dataset=previous['path'] if previous else None)


def open_collection(plan, execution):
    previous = plan.resolved_inputs.get('resume_dataset')
    if previous:
        return resume_to(previous['path'], plan.output_path, execution)
    return NativeRun(plan.output_path, execution, append=plan.effective_settings['execution'].get('resume', False))


def source_execution_contract(plan, *, engine, model_sha256, urdf_sha256,
                              model_config, active_objects, joint_order):
    bindings = {role: _plain(binding) for role, binding in plan.function_bindings.items()
                if binding.kind != 'placement'}
    task = plan.effective_settings['execution'].get('single_task')
    active = list(active_objects)
    recording = dict(
        position_target_policy='saturation_inward_v1', joint_targets_role='applied',
        joint_order=list(joint_order), units='m_rad_s', pose_frame='robot_base',
        observation_phase='pre_step', task_phase='post_step',
    )
    if engine == 'mujoco' or plan.stage == 'source':
        recording.update(collection_units=['rad'] * 5 + ['fraction'],
                         collection_gripper_endpoints_rad=[0., float(np.deg2rad(100))])
    if plan.stage == 'source':
        recording['collection_gripper_projection'] = 'legacy_clipped_fraction'
    recording.update(fps=30, resolution=[640, 480], codec='libx264', crf=18)
    return dict(
        **({'single_task': task} if task else {}),
        **({'source_functions': bindings} if bindings else {}),
        task_objects=list(plan.effective_settings.get('task_objects', plan.object_order)),
        stage=plan.stage, engine=engine, scene_identity=_plain(plan.scene_identity),
        calibration=_plain(plan.scene.calibration), model_sha256=model_sha256, urdf_sha256=urdf_sha256,
        model_config=model_config, active_objects=active,
        static_environment=[name for name in present_objects(plan.scene.scene, active) if name not in active],
        partition='unpartitioned',
        placements={role: _plain(binding) for role, binding in plan.function_bindings.items()
                    if binding.kind == 'placement'},
        task_code=_plain(plan.effective_settings['task_modules_sha256']),
        workflow_contract_version=WORKFLOW_CONTRACT_VERSION,
        workflow_code=workflow_sources(plan.effective_settings['code_files']),
        rng_policy='entropy_placement_per_call_v1', recording=recording,
    )


def placement_obstacles(plan, colliding_names, world_pose):
    objects = plan.scene.scene['objects']
    return {name: world_pose(name) for name in colliding_names
            if name not in plan.object_order and objects[name]['role'] != 'reference_robot'}


def plan_placement_reset(plan, occupied):
    from ..tasks.placement import plan_reset_poses, uses_workspace_random, workspace_reset_poses

    workspace = uses_workspace_random(plan)
    planner = workspace_reset_poses if workspace else plan_reset_poses
    poses, records = planner(plan, occupied)
    return poses, records, workspace


def validate_reset_payload(plan, payloads, occupied, *, workspace):
    from ..tasks.placement import validate_placement_payload, validate_workspace_payload

    validate_placement_payload(plan, payloads, occupied)
    if workspace:
        validate_workspace_payload(plan, payloads, occupied)


def mark_placements_applied(records, poses, *, physical_collision_checked):
    for name, pose in poses:
        actual = pose.tolist()
        records[name].update(applied=True, applied_world_pose=actual, observed_world_pose=actual,
                             physical_collision_checked=physical_collision_checked)


def load_recorded_episode(source):
    reader = open_native(source)
    try:
        return reader.load_episode(source.key, 'cpu')
    finally:
        reader.close()


def recorded_source_targets(source, episode):
    stop = source.stop if source.stop is not None else source.num_frames
    return episode.data['joint_targets'].numpy()[source.start:stop].copy()


def record_source_success(segment, claim, episode, *, episode_id, metadata, media):
    segment.write_episode(episode, episode_id=episode_id, metadata=metadata, media=media)
    for path in media.values():
        Path(path).unlink()
    segment.record_attempt(claim, status='success', episode_id=episode_id)


def load_generation_pool(catalog, config):
    """Check usable annotation tails without changing the event or the pinned IK module."""
    from ..generation import mimic

    grasp, place = config.subtask_configs['tool0']
    records = []
    for row in catalog.episodes:
        if row.start or row.stop not in (None, row.num_frames):
            raise ValueError('Mimic needs complete annotated Episode boundaries')
        episode = load_recorded_episode(row)
        records.append((row.episode_id, episode))
        signals = episode.data.get('obs', {}).get('datagen_info', {}).get('subtask_term_signals', {})
        signal = np.asarray(signals.get(grasp.subtask_term_signal, ())).reshape(-1)
        # Leave malformed or non-sequential signal diagnostics to the official pool.
        if (len(signal) != row.num_frames or len(signal) < 2 or signal[0] != 0 or signal[-1] != 1
                or not np.all((signal == 0) | (signal == 1)) or np.any(signal[1:] < signal[:-1])):
            continue
        end = int(np.argmax(signal)) + 1  # The marked frame belongs to the first subtask.
        limit = row.num_frames + place.subtask_term_offset_range[0]
        maximum = limit - end - 1
        if grasp.subtask_term_offset_range[1] > maximum:
            hint = f'{end} + {maximum} < {limit}' if maximum >= 0 else '남은 프레임 없음'
            raise ValueError(
                f'{row.episode_id}: Mimic 생성 부적합 · {grasp.subtask_term_signal}={end-1} · '
                f'offset {grasp.subtask_term_offset_range} · 최대 허용 {hint}. '
                '작업 판정은 유지됩니다. 생성 입력에서 해당 회차를 제외하거나 여유 프레임을 확보하세요.')
    return mimic.source_pool(records, config)


def generation_execution(plan, base, catalog, pool, kin, opts):
    execution = dict(
        base, stage='datagen', seed=opts['seed'], task_bindings=_plain(plan.function_bindings),
        partition=_plain(catalog.execution['partition']), ik=kin.identity,
        annotated_input=_plain(catalog.identity), source_pool_order=list(pool.episode_ids),
        target_successes=opts['target_successes'], max_attempts=opts['max_attempts'],
        max_episode_steps=opts.get('max_episode_steps', 2000),
        rng_policy='attempt_seed_mimic_entropy_placement_v1',
        mimic_configuration=_plain(pool.env_cfg.subtask_configs),
    )
    if feedback := opts.get('target_feedback'):
        current = target_feedback_regions(feedback)[-1]
        placement = plan.function_bindings[f"objects.{current['object_id']}.placement"]
        execution['target_feedback'] = dict(_plain(feedback), bounds_m=_plain(placement.params.bounds_m),
                                            seed=opts['seed'])
    return execution


def run_generation_attempts(owner, catalog, kin, opts, *, reset, place, generate,
                            events, commands, random_poses, legacy_random_worker=None):
    from ..commands import command_channels
    from ..run import StageResult

    count = len(load_catalog(owner.root).episodes)
    attempt = max((row['attempt'] for row in history(owner.root)), default=0)
    cancelled = False
    # Route commands even when no episode generator starts (failed placement).
    polls, send = command_channels(lambda: ({'env_index': 0, **row} for row in commands()), events, 1)
    while count < opts['target_successes'] and attempt < opts['max_attempts']:
        send.refresh()
        if send.cancelled():
            send.ack_cancel()
            cancelled = True
            break
        attempt += 1
        segment = owner.segment('datagen-' + str(attempt))
        claim = owner.claim_attempt(segment)
        phase = 'reset'
        placements = None
        try:
            reset()
            phase = 'placement'
            placements = place()
            phase = 'generate_attempt'
            episode, media, report = generate(segment, claim, polls[0])
        except Exception as error:
            if phase == 'placement' and random_poses and isinstance(error, TaskError):
                segment.record_attempt(claim, status='failure', diagnostics={
                    'category': 'invalid_placement', 'code': 'INVALID_PLACEMENT', 'reason': str(error),
                    'placement': _plain(getattr(error, 'diagnostics', {})),
                    'planned_placements': _plain(getattr(error, 'placement_records', {})), 'steps': 0,
                })
                segment.commit()
                if legacy_random_worker:
                    break
                continue
            segment.record_attempt(claim, status='failure', diagnostics={
                'category': 'execution_error' if phase == 'generate_attempt' else 'engine_reset_error',
                'phase': getattr(error, 'datagen_phase', phase), 'reason': str(error),
                'placements': _plain(getattr(error, 'placement_records', placements or {})),
                'effect': 'unknown', 'steps': getattr(error, 'datagen_steps', 0),
            })
            segment.commit()
            raise
        report['placements'] = placements
        count += int(publish_generation(owner, segment, claim, episode, media, report, catalog, kin, events))
        if report['status'] == 'cancelled':
            cancelled = True
            break
        if legacy_random_worker:
            break
    target_reached = count >= opts['target_successes']
    budget_exhausted = attempt >= opts['max_attempts']
    existing = opts.get('previous_episodes', 0)
    summary = dict(existing_episodes=existing, added_episodes=count - existing, attempts=attempt,
                   target_reached=target_reached, budget_exhausted=budget_exhausted)
    if legacy_random_worker is not None:
        summary['fresh_worker_required'] = not cancelled and legacy_random_worker and not target_reached and not budget_exhausted
    summary['history'] = history(owner.root)
    return StageResult('cancelled' if cancelled else 'completed', (str(owner.root),), count,
                       attempt_result_summary(owner, summary))


def require_evaluation_budget(owner, execution):
    if len(history(owner.root)) >= execution['episodes']:
        raise ValueError('Cumulative evaluation attempts must exceed prior attempts')


def run_evaluation_attempts(owner, execution, *, reset, rollout, events):
    from ..run import StageResult, execution_failure

    summary = {}
    cancelled = False
    while len(history(owner.root)) < execution['episodes']:
        number = max((row['attempt'] for row in history(owner.root)), default=0) + 1
        segment = owner.segment('evaluation-' + str(number))
        claim = owner.claim_attempt(segment)
        started = time.perf_counter()
        try:
            reset()
        except Exception as error:
            episode, media, report = None, {}, execution_failure(error, phase='reset', steps=0)
        else:
            episode, media, report = rollout(segment, claim)
        fatal = report.pop('_exception', None)
        report.update(elapsed_s=time.perf_counter() - started, actual_fps=report['steps'] / (time.perf_counter() - started))
        summary = publish_attempt(owner, segment, claim, episode, media, report, events)
        if fatal is not None:
            raise fatal
        if report['category'] == 'cancelled':
            cancelled = True
            break
    return StageResult('cancelled' if cancelled else 'completed', (str(owner.root),),
                       len(load_catalog(owner.root).episodes), attempt_result_summary(owner, summary))


def annotation_execution_contract(plan, catalog, *, engine, model_sha256, urdf_sha256, model_config):
    return dict(
        catalog.execution, engine=engine, model_sha256=model_sha256, urdf_sha256=urdf_sha256,
        model_config=model_config, replay_source_engine=catalog.execution.get('engine'),
        physics_equivalence_verified=False, stage='annotation', source_dataset=_plain(catalog.identity),
        task_code=_plain(plan.effective_settings['task_modules_sha256']),
        annotation_mode=plan.effective_settings['execution']['mode'],
        workflow_contract_version=WORKFLOW_CONTRACT_VERSION,
        workflow_code=workflow_sources(plan.effective_settings['code_files']),
        recording=dict(catalog.execution['recording'], position_target_policy='saturation_inward_v1',
                       joint_targets_role='applied'),
    )


def finish_annotation(plan, episode, *, frames, controls, passed, report):
    from ..data.recording import command_summary
    from ..tasks.evaluation import accept_annotation
    from ..tasks.execution import annotation_events

    mode = plan.effective_settings['execution']['mode']
    acceptance = plan.function_bindings['acceptance'].name
    manual_events = controls.get('event_marks')
    accepted, mark = accept_annotation(passed, frames, mode, controls['marks'])
    if mode == 'manual' and acceptance != 'pick_place.annotation':
        accepted = passed and bool(manual_events) and all(0 < value < frames - 1 for value in manual_events.values())
        mark = None
    report.update(status='success' if accepted else 'failure', physical_replay_passed=passed,
                  saturation=command_summary(episode))
    if not accepted:
        return False

    episode.pre_export()
    episode.success = True
    if acceptance == 'pick_place.annotation':
        episode.data['obs']['events']['place'][-1] = 1
    if mark is not None:
        import torch

        signal = torch.from_numpy((np.arange(frames) >= mark).astype(np.uint8)[:, None])
        episode.data['obs']['events']['grasp'] = signal
        episode.data['obs']['datagen_info']['subtask_term_signals']['grasp'] = signal
    report['annotation'] = {
        **annotation_events(episode, manual_frame=mark, manual_events=manual_events),
        'method': mode, 'acceptance_function': acceptance,
    }
    return True
