"""Scene artifacts exchanged with a Codex coding session.

Scene files are proposals. The trusted Builder reconstructs asset references,
observation bindings and verification state before accepting their contents.
"""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess

from .editing import preserve, remodelable
from .files import digest, read, sha, write
from .scene import identifier, local_path, validate
from .fitting_scores import FITTING_SCORE_BASIS, compare_fitting_scores, fitting_scores
from .submission_compiler import (
    _alignment_gate, _asset_operation, _inherited_alignment_locks, _measurement,
    _protect_provenance, _seed_with_alignment_locks,
    apply_device_side_intrinsics, bind_observations, bind_trial_landmarks,
    check_trial_removals, compile_scene, owned_file, view_coverage_issues,
)
from .workspace_inputs import (
    _freeze_capture_sessions, _independent_capture_views, _initial_captures,
    _initial_photo_state, _setup, _usable_initial_images, _workspace_files,
    bind_device_joint_calibration, freeze_inputs, initial_capture_availability,
)
from .workspace_fingerprints import VALIDATION_CONTRACT_VERSION, accepts_validation_receipt, validation_identity


def trial_result(workspace, submission, label, *, physics_steps=0, phone_views=()):
    """Optional Native preview callable from the Agent's own Python or shell."""
    from .project import Project
    from .rendering import partial_render_scene
    from .validation import alignment_metrics

    label = identifier(label)
    work = Path(workspace).resolve()
    inputs = work / 'inputs'
    context = read(inputs / 'context.json')
    trial = work / 'preview'
    if not trial.exists():
        shutil.copytree(inputs, trial)
    project = Project(trial / 'scenes/experiment', read_only=False)
    submission = owned_file(work, submission)
    seed = read(inputs / 'scene.json')
    checkpoint = work / 'alignment_checkpoint.json'
    if context.get('device_alignment_workflow') and checkpoint.is_file():
        seed = _seed_with_alignment_locks(seed, read(owned_file(work, checkpoint.name))['locks'])
    draft, needs, assets = compile_scene(project, seed, submission,
                                        context['catalogue'], context['memo'], draft=True)
    if phone_views:
        if set(phone_views) - set(context.get('phone_reference_ids', ())):
            raise ValueError('Phone preview requires a frozen phone image ID')
        context = {**context, 'scene_state': context['phone_reference_state'],
                   'training_ids': list(phone_views), 'capture_layouts': []}
    draft, missing = bind_observations(project, draft, context, training_only=True)
    bind_trial_landmarks(project, draft, context, read(submission).get('landmarks', []))
    renderable, omitted = partial_render_scene(draft, visual_only=True)
    folder = work / 'experiments' / label
    folder.mkdir(parents=True, exist_ok=False)
    write(folder / 'scene.json', draft)
    metrics = alignment_metrics(project, renderable, folder, {
        **context['render_options'], 'silhouette_diagnostics': True, 'training_only': True,
        'native_timeout_s': None, 'worker_uses_parent_group': True, 'partial_views': True,
    })
    report = {'metrics': metrics, 'needs': [*needs, *missing, *metrics.get('needs', [])], 'omitted_objects': omitted,
              'visual_only_objects': [o['id'] for o in renderable['objects'] if o['collision']['type'] == 'unknown'],
              'asset_versions': assets, 'physics_steps': 0}
    if physics_steps:
        from .validation import physics_probe
        validate(draft, project.root, complete=True)
        report['physics'] = physics_probe(project, draft, folder / 'physics', steps=physics_steps,
                                        engine=context['render_options'].get('engine', 'mujoco'))
    write(folder / 'result.json', report)
    return {'views': len(metrics['images']), 'result': str(folder / 'result.json')}



def _runtime():
    """Give the session paths to the installed tools, without host configuration."""
    import shlex
    import sys

    from .rendering import capability
    import scene_contract

    module_roots = [
        Path(__file__).resolve().parents[1],
        Path(scene_contract.__file__).resolve().parents[1],
    ]
    try:
        from pxr import Usd
    except (ImportError, OSError):
        usd_root = None
    else:
        usd_root = Path(Usd.__file__).resolve().parents[1].parent
        module_roots.append(usd_root)
    blender = capability()
    snap = {
        'python': sys.executable,
        'blender': blender.get('executable') if blender['available'] else None,
        'preview': shlex.join([
            'env', 'PYTHONPATH=' + os.pathsep.join(map(str, module_roots)),
            'LD_LIBRARY_PATH=' + str(usd_root / 'bin'),
            'PYTHONDONTWRITEBYTECODE=1', 'MUJOCO_GL=egl', 'PYOPENGL_PLATFORM=egl',
            'LIBGL_ALWAYS_SOFTWARE=1', sys.executable, '-B', '-m', 'real2sim_builder.agent_workspace',
        ]) if usd_root else None,
    }
    snap['side_lock'] = shlex.join([
        'env', 'PYTHONPATH=' + os.pathsep.join(map(str, module_roots)),
        'PYTHONDONTWRITEBYTECODE=1', 'MUJOCO_GL=egl', 'PYOPENGL_PLATFORM=egl',
        'LIBGL_ALWAYS_SOFTWARE=1', sys.executable, '-B', '-m', 'real2sim_builder.calibration.side_lock',
    ])
    paths = [Path(sys.prefix), *module_roots, '/usr', '/etc/ld.so.cache', '/etc/fonts']
    if snap['blender']:
        paths.append(Path(snap['blender']).resolve().parent)
        # Background Blender can write its outputs and then hang on teardown
        # under the Codex profile. Finish after the script and its operators return.
        batch_script = (
            'import os, runpy, sys; sys.argv = sys.argv[sys.argv.index("--") + 1:]; '
            'runpy.run_path(sys.argv[0], run_name="__main__"); '
            'sys.stdout.flush(); sys.stderr.flush(); os._exit(0)'
        )
        snap['blender_batch'] = shlex.join([
            'env', '-u', 'DISPLAY', '-u', 'WAYLAND_DISPLAY', '-u', 'DBUS_SESSION_BUS_ADDRESS',
            'OMP_NUM_THREADS=2', 'OPENBLAS_NUM_THREADS=2', snap['blender'],
            '--background', '-noaudio', '--factory-startup', '--disable-autoexec', '--threads', '2',
            '--python-exit-code', '1', '--python-expr', batch_script, '--',
        ])
    return snap, [path for path in paths if Path(path).exists()]


def _execute_session(candidate, work, attempt, deadline, *, continuation=False, recover_from_files=False):
    from . import codex_cli

    with codex_cli.auth_lock():
        runtime, paths = _runtime()
        program = codex_cli.executable()
        account = codex_cli.snapshot(program)
        if not account['logged_in']:
            raise codex_cli.CodexExecutionError('AUTHENTICATION_FAILED')
        model = os.environ.get('REAL2SIM_CODEX_MODEL')
        effort = os.environ.get('REAL2SIM_CODEX_EFFORT') or None
        if not model:
            default = next((row for row in account['models'] if row.get('isDefault')), None)
            if not default:
                raise ValueError('Codex 모델을 선택하세요.')
            model, effort = default['model'], default['defaultReasoningEffort']
        options = codex_cli.selection_args(model, effort, account['models'])
        if not codex_cli.image_supported(model, account['models']):
            raise ValueError('Selected Codex model needs confirmed image input support')
        runtime.update(model=model, reasoning_effort=effort, cli_version=account['version'])
        inputs = work / 'inputs'
        guide = inputs / 'AGENTS.md'
        prompt = attempt / 'prompt.txt'
        context = read(inputs / 'context.json')
        if context['refit']:
            objective = ('Refine the immutable source Revision from the selected Real/Sim Captures. '
                         'Compare the Sim sensor images and correct the shared Scene across recorded poses. ')
        elif 'phone_reference_ids' in context:
            objective = (
                'Use all phone views and the Memo together to model objects and estimate the rough layout. '
                'Each phone photo shows the same setup from a different viewpoint, with its own perspective. '
                'Inspect the originals identified by phone_reference_ids, using the contact sheet as an index. '
                'Phone viewpoints are optional for shape experiments. '
                'For Scene placement use all recorded Side/Wrist Captures in training_ids across measured poses. '
                'Define shared Side and FK-mounted Wrist cameras with K, distortion and optical pose, '
                'render at the measured q for each image, and refine the Scene within its calibration constraints. '
                'Use the physical Capture for arrangement when it differs from the phone reference and report the difference. '
                'Keep calibrated inputs, sensor mount and recorded q unchanged. Use appearance_ids only to understand '
                'shape and environment; exclude them from shared-layout, camera and measured-q fitting. '
                'With one image, estimate the unseen geometry and layout and compare any available perspectives. '
            )
        else:
            objective = 'Continue the saved Scene Prepare experiment with its frozen inputs. '
        if context.get('inherited_alignment_locks'):
            objective += (
                'Start at Stage 3. The source Robot Base, Side and FK-mounted Wrist transforms and optics '
                'are locked. Keep them fixed, along with the joint profile. Use the new paired captures to '
                'refine environment object placement and geometry. Report any evidence of physical camera movement. ')
        elif context.get('device_alignment_workflow'):
            objective += (
                'Required order for this device: lock the robot base on the horizontal World XY plane and solve Side '
                'camera 6-DoF first, using fixed approved K, lens distortion and joint correction. Then align the '
                'FK-mounted Wrist optical camera. Only then place or move table and objects on the support plane. '
                'Use the Stage 1 utility with visually verified CAD landmarks for every eligible Side training pose: '
                + runtime.get('side_lock', 'python -m real2sim_builder.calibration.side_lock')
                + ' landmarks.json LABEL. Inspect the overlays and LOO report. Submit side_lock with landmarks and '
                'reviewed=true and decision=checkpoint. Follow feedback.json and alignment_checkpoint.json for the '
                'accepted camera and base, then submit wrist_lock=true with decision=checkpoint after reviewing Wrist '
                'renders. Keep the locked base, Side and Wrist fixed during object placement. If observations are '
                'insufficient, finish with needs so Studio retains the unresolved draft. '
            )
        prompt.write_text(
            'Produce a Scene proposal from the attached images and the immutable inputs/. '
            'You control the modeling, execution and comparison strategy. Use shell and image viewing. '
            'Create, run, and revise your own stage-independent scripts here. '
            'Read inputs/context.json, inputs/scene.json and inputs/library.json. '
            'Use the registered documents, robot/model references and videos in context.references when relevant. '
            'Their paths are relative to inputs/scenes/experiment. Video frames are appearance evidence. '
            + ('Read continuation.json, WORKLOG.md and feedback.json when present. Resume from the existing scripts, '
               'geometry, renders and hypotheses. Reuse checked work and continue the open experiments. ' if continuation else '')
            + 'Open available experiment images and use the evidence to revise the proposal. '
            + 'Blender executable: ' + str(runtime['blender']) + '\n'
            + ('Blender batch command (append your script path and arguments): '
               + runtime['blender_batch'] + '\n' if 'blender_batch' in runtime else '')
            + ('Native preview command (append submission.json and a new trial label): ' + runtime['preview']
               if runtime['preview'] else 'Native USD preview unavailable. Continue modeling with available tools and save your work.') + '\n'
            + 'Update WORKLOG.md during work with what you built, tested, ruled out and plan next. '
            + ('Compare environment updates against the inherited locked source. ' if context.get('inherited_alignment_locks') else
               'Save each accepted camera lock before the next alignment stage. ' if context.get('device_alignment_workflow') else
               'Submit candidate refinements for comparison with the immutable source. ' if context['refit'] else
               'Publish a first usable submission.json atomically with decision=checkpoint and end that turn so '
               'Studio can save it and continue the same session. Improve it using your renders and Builder feedback. ')
            + 'Submit your best Scene with decision=finish after useful experiments are exhausted. '
            + 'List uncertain estimates and useful extra observations in needs together with the Scene. '
            + objective
            + 'End with a concise report of experiments and unresolved issues.\n', encoding='utf-8')
        command = [
            program, '--no-daemon', '--ask-for-approval', 'never', 'exec',
            '--ignore-user-config', '--skip-git-repo-check', '--cd', str(work),
            *codex_cli.sandbox_args(work, read_paths=[*paths, inputs]),
            '-c', 'project_doc_max_bytes=0', '-c', 'model_instructions_file=' + json.dumps(str(guide)),
            '--json', '--output-last-message', str(attempt / 'answer.txt'),
            '--enable', 'shell_tool', '--enable', 'view_image', *options,
        ]
        for feature in codex_cli.WORKSPACE_DISABLED_FEATURES:
            command.extend(('--disable', feature))
        images = []
        attachments = context['attachments']
        if (inputs / 'phone_views.png').is_file():
            images.extend(('--image', str(inputs / 'phone_views.png')))
        representative_count = 2 if context.get('initial_capture_ids') or context.get('initial_capture_id') else 1
        for path in attachments[:representative_count]:
            images.extend(('--image', str(inputs / 'scenes/experiment' / path)))
        submission = work / 'submission.json'
        before = owned_file(work, submission.name).stat().st_mtime_ns if submission.exists() else None

        def fresh_submission():
            return submission.is_file() and owned_file(work, submission.name).stat().st_mtime_ns != before

        pointer = work.parent / 'codex-session.json'
        saved = {}
        invalid_record = False
        if pointer.exists() or pointer.is_symlink():
            verified_pointer = owned_file(work.parent, pointer.name)
            try:
                saved = read(verified_pointer)
            except ValueError:
                saved = None
            invalid_record = not isinstance(saved, dict)
            if invalid_record:
                saved = {}
        run_state = work.parent / 'run.json'
        frozen = read(run_state)['inputs'] if run_state.is_file() else _workspace_files(inputs)
        binding = {'schema': 'real2sim.codex-session/1', 'work': str(work.resolve()),
                   'codex_home': codex_cli.environment()['CODEX_HOME'],
                   'inputs_sha256': digest(frozen)}
        saved_id = codex_cli.thread_uuid(saved.get('thread_id'))
        same_storage = all(saved.get(key) == item for key, item in binding.items())
        thread_id = saved_id if same_storage and not recover_from_files else None
        if recover_from_files:
            reason = 'USER_REQUESTED'
        elif invalid_record:
            reason = 'INVALID_SESSION_RECORD'
        elif saved and not same_storage:
            reason = 'SESSION_STORAGE_CHANGED'
        elif saved and not saved_id:
            reason = 'INVALID_SESSION_ID'
        elif not thread_id and continuation:
            reason = 'NO_SAVED_THREAD'
        else:
            reason = None
        observed = None

        def persist_thread(actual):
            nonlocal observed
            observed = actual
            write(pointer, {**binding, 'thread_id': actual})
            runtime['thread_id'] = actual
            write(attempt / 'runtime.json', runtime)

        def run_turn(resume_id, fallback_reason):
            mode = 'RESUMED_THREAD' if resume_id else 'FILES_RECOVERY' if fallback_reason else 'NEW_THREAD'
            runtime.update(session_mode=mode)
            if fallback_reason:
                runtime['session_fallback_reason'] = fallback_reason
            if saved_id:
                runtime['previous_thread_id'] = saved_id
            write(attempt / 'runtime.json', runtime)
            if resume_id:
                args = [*command, 'resume', resume_id, '-']
            else:
                args = [*command, *images, '--', '-']
            codex_cli.execute(args, work, attempt, deadline, candidate.project.checkpoint, runtime,
                              trace=True, prompt_file=prompt, completed_output=fresh_submission,
                              on_thread_started=persist_thread, resume_thread_id=resume_id)

        try:
            run_turn(thread_id, reason)
        except codex_cli.CodexExecutionError as error:
            if error.code != 'SESSION_NOT_FOUND' or not thread_id or observed:
                raise
            run_turn(None, error.code)
        if not observed or not read(attempt / 'events.json').get('turn_completed') or not fresh_submission():
            raise ValueError('Codex did not complete a fresh submission in this turn; see its recorded response')


def _publish_scene_receipt(owner, path, receipt, scene):
    # Only a valid transition may become replayable. Keep the receipt-first
    # order so a killed process can finish an already validated replacement.
    owner.project.require_writable()
    owner.require_open()
    validate(scene, owner.project.root)
    owner.check_scope(scene)
    preserve(owner.scene, scene)
    owner.project.checkpoint()
    previous = read(path) if path.is_file() else None
    write(path, receipt)
    try:
        owner.save(scene)
    except (InterruptedError, ValueError, KeyError, TypeError):
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            write(path, previous)
        raise


def _publish_draft(owner, receipt_path, staged, scene, parent, needs, scores=None):

    receipt = {'scene': staged.relative_to(owner.project.root).as_posix(), 'scene_sha256': sha(staged),
               'parent': parent, 'signature': owner.project.signature(scene), 'needs': list(needs)}
    if scores:
        receipt['scores'] = scores
        receipt['score_basis'] = FITTING_SCORE_BASIS
    _publish_scene_receipt(owner, receipt_path, receipt, scene)
    return receipt


def _replace_final_comparison(project, source, final):
    from tempfile import TemporaryDirectory

    if final.parent.is_symlink() or final.is_symlink() or (final.exists() and not final.is_dir()):
        raise ValueError('Final comparison must be a local directory')
    final.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=final.parent, prefix='.comparison-') as directory:
        staged = Path(directory) / 'new'
        backup = Path(directory + '-previous')
        shutil.copytree(source, staged)
        project.checkpoint()
        if final.exists():
            final.rename(backup)
        try:
            staged.rename(final)
        except OSError:
            if backup.exists():
                backup.rename(final)
            raise
        if backup.exists():
            shutil.rmtree(backup)


def run_workspace(project, *, candidate, config, scene_state, refit_only):
    workspace = _WorkspaceRun(project, candidate, config, refit_only)
    try:
        if workspace._prepare_inputs(scene_state):
            resumed = workspace._resume_checkpoint()
            if resumed is not None:
                workspace._review_submissions(*resumed)
    except InterruptedError:
        workspace.report.update(status='STOPPED')
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as error:
        workspace._record_failure(error)
    finally:
        workspace._finalize_report()
    return workspace.report


class _WorkspaceRun:
    """Own one Builder run and its durable state across preparation, review and publication."""

    def __init__(self, project, candidate, config, refit_only):
        from .candidate import Candidate, WORKSPACE_PIPELINE, require_workspace_candidate

        self.project = project
        self.candidate = candidate
        self.refit_only = refit_only
        self.root = project.root / 'scratch/agent' / candidate
        self.report_path = self.root / 'reconstruction.json'
        require_workspace_candidate(self.root)
        self.owner = (Candidate(project, candidate) if (self.root / 'candidate.json').exists()
                      else Candidate.create(project, candidate, pending_capture_selection=True))
        self.owner.require_open()
        project.control('resume')
        self.session = self.root / 'workspace'
        self.work = self.session / 'work'
        self.state_path = self.session / 'run.json'
        self.report = {'candidate': candidate, 'pipeline': WORKSPACE_PIPELINE, 'stages': {}, 'needs': [],
                       'physical_verified': False, 'export_status': 'NOT_RUN'}
        if refit_only:
            self.report['fitting_iterations'] = sum(
                1 for _ in (self.session / 'validations').glob('review_*/visual_review.json'))
        self.previous = read(self.state_path) if self.state_path.is_file() else {}
        self.config = dict(config)
        self.recover_from_files = self.config.pop('_recover_codex_from_files', False)
        self.validator = validation_identity()
        self.validated_receipt = self.session / 'validated.json'
        self.draft_receipt = self.session / 'draft.json'
        self.recovering_submission = False

    def _prepare_inputs(self, scene_state):
        from .object_assets import list_object_assets

        project, owner, config, report = self.project, self.owner, self.config, self.report
        root, work = self.root, self.work
        candidate, refit_only, report_path = self.candidate, self.refit_only, self.report_path
        fitting = config.get('fitting', {})
        if fitting.get('engine', 'mujoco') == 'mujoco':
            from .rendering import DEFAULT_MUJOCO_RENDERER, configure_if_compatible
            # Device calibration can load MuJoCo before any RGB rendering.
            configure_if_compatible(fitting.get('renderer', DEFAULT_MUJOCO_RENDERER))
        if self.previous:
            return True
        write(root / 'reconstruction-config.yaml', {**config, 'agent_real2sim': True})
        write(report_path, {**report, 'status': 'RUNNING',
                            'resume': {'candidate': candidate, 'available': True}})
        project.update(status='RUNNING', stage='AGENT_INPUTS', candidate=candidate,
                       codex_calls=0, review_calls=0, task='Freeze Scene experiment inputs')
        context, needs = _setup(owner, config, scene_state, refit_only)
        if context is None:
            report.update(status='NEEDS_MORE_DATA', needs=needs)
            return False
        seed = owner.scene
        seed.setdefault('reconstruction_state', {})['input_image_ids'] = context['input_image_ids']
        if context.get('fresh_render_image_ids'):
            seed['reconstruction_state']['fresh_render_image_ids'] = context['fresh_render_image_ids']
        training_ids = set(context['training_ids'])
        if 'derived_observations' in seed:
            layer = seed['derived_observations']
            for key in ('landmarks', 'masks', 'sources'):
                if key in layer:
                    layer[key] = [row for row in layer[key]
                                  if (row.get('observation') or row.get('image_id')) in training_ids]
        if 'view_registrations' in seed:
            seed['view_registrations'] = {name: row for name, row in seed['view_registrations'].items()
                                          if name in training_ids}
        if context.get('appearance_ids'):
            seed['reconstruction_state']['appearance_ids'] = context['appearance_ids']
        reconstruction = seed['reconstruction_state']
        relock = config.get('relock_cameras', False)
        if type(relock) is not bool:
            raise ValueError('relock_cameras must be true or false')
        inherited = _inherited_alignment_locks(seed) if refit_only and not relock else None
        if inherited:
            reconstruction['alignment_locks'] = inherited
            context['inherited_alignment_locks'] = True
        else:
            reconstruction.pop('alignment_locks', None)
            if issue := bind_device_joint_calibration(project, seed):
                context['device_joint_calibration_issue'] = issue
        profiled = bool(reconstruction.get('device_joint_calibration', {}).get('side_camera')
                        and seed.get('robot_model'))
        if refit_only and relock and not profiled:
            raise ValueError('Relocking Side and Wrist requires an approved Side lens and robot profile')
        context['device_alignment_workflow'] = bool(inherited or profiled)
        owner.save(seed)
        seed_signature = project.signature(seed)
        catalogue = {row['manifest']: sha(local_path(project.root, row['manifest']))
                     for row in list_object_assets(project) if 'error' not in row}
        work.mkdir(parents=True, exist_ok=True)
        # Preparation never edits the authoritative Scene or existing assets.
        # An interrupted copy is rebuilt from the verified inputs.
        if (work / 'inputs').exists():
            shutil.rmtree(work / 'inputs')
        freeze_inputs(project, seed, context, work, catalogue)
        from .observations import _record_observation_usage
        exposed = project.scene_evidence(seed)['images']
        _record_observation_usage(project, exposed, seed, 'agent_workspace_inputs')
        source_guide = Path(__file__).resolve().parents[2] / 'agent/WORKSPACE.md'
        if not source_guide.is_file():
            from sysconfig import get_path
            source_guide = Path(get_path('data')) / 'share/real2sim_builder/agent/WORKSPACE.md'
        shutil.copyfile(source_guide, work / 'inputs/AGENTS.md')
        self.previous = {
            'context': context, 'catalogue': catalogue, 'seed_signature': seed_signature,
            'source_revision': owner.info['source_revision'],
            'inputs': _workspace_files(work / 'inputs'), 'attempts': 0, 'config': digest(config),
        }
        write(self.state_path, self.previous)
        return True

    def _resume_checkpoint(self):
        """Check the frozen inputs and replay a durable receipt or an interrupted turn."""
        from .candidate import source_revision_at_current_path

        project, owner, previous, report = self.project, self.owner, self.previous, self.report
        session, work = self.session, self.work
        draft_receipt, validated_receipt = self.draft_receipt, self.validated_receipt
        report_path, state_path = self.report_path, self.state_path
        refit_only = self.refit_only
        if (source_revision_at_current_path(project, previous['source_revision'])
                != source_revision_at_current_path(project, owner.info['source_revision'])
                or previous['config'] != digest(self.config)):
            raise ValueError('Frozen Candidate inputs/configuration changed; use a new Candidate')
        if _workspace_files(work / 'inputs') != previous['inputs']:
            raise ValueError('Immutable experiment inputs changed')
        seed = read(work / 'inputs/scene.json')
        if project.signature(seed) != previous['seed_signature']:
            raise ValueError('Original Scene, RGB or Memo changed; use a new Candidate')
        current = project.signature(owner.scene)
        checkpoint = read(draft_receipt) if draft_receipt.is_file() else None
        if checkpoint:
            report['saved_draft'] = checkpoint['scene']
            report['needs'] = list(dict.fromkeys([*checkpoint['needs'], *read(report_path).get('needs', [])]))
            if not validated_receipt.exists() and current == checkpoint['parent'] and current != checkpoint['signature']:
                # The receipt was published just before the atomic Candidate replacement.
                staged = local_path(project.root, checkpoint['scene'])
                if sha(staged) != checkpoint['scene_sha256'] or project.signature(read(staged)) != checkpoint['signature']:
                    raise ValueError('Draft checkpoint changed')
                owner.save(read(staged))
                current = checkpoint['signature']
        if validated_receipt.is_file():
            saved = read(validated_receipt)
            if not accepts_validation_receipt(saved):
                raise ValueError('Validation code changed; the saved Scene remains available for review in a new Candidate')
            if project.signature(owner.scene) == saved['signature']:
                report.update(saved['report'])
                return None
            if current not in (previous['seed_signature'], (checkpoint or {}).get('signature')):
                raise ValueError('Candidate changed after workspace validation')
            # Validation is durable. An interrupted publication can replay it.
            sealed = local_path(project.root, saved['scene'])
            if sha(sealed) != saved['scene_sha256']:
                raise ValueError('Validated Scene receipt changed')
            owner.save(read(sealed))
            report.update(saved['report'])
            return None
        if current != (checkpoint['signature'] if checkpoint else previous['seed_signature']):
            raise ValueError('Candidate changed during its autonomous session')
        saved_locks = owner.scene.get('reconstruction_state', {}).get('alignment_locks')
        if previous['context'].get('device_alignment_workflow') and saved_locks:
            inherited = previous['context'].get('inherited_alignment_locks')
            if inherited:
                report['alignment_locks'] = saved_locks
                report['stages'].update(side_tf={'status': 'INHERITED'}, wrist_alignment={'status': 'INHERITED'})
            write(work / 'alignment_checkpoint.json', {
                'next_stage': 'objects' if 'wrist' in saved_locks else 'wrist',
                'locks': saved_locks, 'source': ('Inherited from source Revision' if inherited
                                                 else 'Builder-verified alignment checkpoint')})
        # Older sessions cleared the pending pointer on needs_data. Replay only
        # the exact archived submission that still matches the working file.
        if (not refit_only and not checkpoint and not previous.get('submission') and
                previous.get('last_attempt') and read(report_path).get('status') == 'NEEDS_MORE_DATA'):
            archived = session / 'attempts' / identifier(previous['last_attempt']) / 'submission.json'
            if (archived.is_file() and (work / 'submission.json').is_file() and
                    sha(archived) == sha(owned_file(work, 'submission.json'))):
                previous.update(submission=sha(archived), submitted_by=previous['last_attempt'])
                write(state_path, previous)
        # A terminated Studio may leave an atomically written submission before it
        # could collect the turn. Offer these untrusted bytes to normal validation.
        live_file = work / 'submission.json'
        if previous.get('turn_pending') and not previous.get('submission') and live_file.is_file():
            actual = sha(owned_file(work, 'submission.json'))
            if actual != previous.get('turn_input_sha'):
                try:
                    orphan = read(live_file)
                except (ValueError, OSError):
                    orphan = None
                if isinstance(orphan, dict) and isinstance(orphan.get('scene'), dict):
                    previous.update(submission=actual, submitted_by=previous['last_attempt'], turn_pending=False)
                    shutil.copyfile(live_file, session / 'attempts' / identifier(previous['last_attempt']) / 'submission.json')
                    write(state_path, previous)
        return seed, checkpoint, current

    def _review_submissions(self, seed, checkpoint, current):
        """Validate successive proposals against the current candidate and its evidence."""
        from scene_contract.naming import numbered_path

        from .validation import alignment_metrics
        from .visual_evidence import record

        project, owner, previous, report = self.project, self.owner, self.previous, self.report
        root, session, work = self.root, self.session, self.work
        report_path, state_path = self.report_path, self.state_path
        candidate, refit_only, draft_receipt = self.candidate, self.refit_only, self.draft_receipt
        live_file = work / 'submission.json'
        reviewed = set()
        baseline_results = None
        baseline_comparison = None
        session_error = None
        comparison_cache = {}
        while True:
            if not previous.get('submission'):
                interrupted = self._request_submission(live_file)
                if interrupted is not None:
                    session_error = interrupted
            project.checkpoint()
            submission = owned_file(work, 'submission.json')
            if sha(submission) != previous['submission']:
                raise ValueError('Completed Scene submission was changed')
            outputs = _workspace_files(work, exclude_dirs=('inputs', 'preview'))
            bundle = read(submission)
            decision = bundle.get('decision')
            if decision not in (None, 'checkpoint', 'finish', 'needs_data'):
                raise ValueError('Unknown submission decision')
            # File hashes include modified geometry and material dependencies, even
            # if the JSON was resubmitted verbatim. Exclude logs and render outputs.
            asset_files = {name: checksum for name, checksum in outputs.items()
                           if Path(name).suffix.lower() in ('.usda','.usdc','.usd','.obj','.mtl','.blend',
                                                            '.png','.jpg','.jpeg','.exr')
                           and not name.startswith(('experiments/', 'review_images/'))}
            experiments = {name: checksum for name, checksum in outputs.items() if name.startswith('experiments/') or name == 'WORKLOG.md'}
            proposal_key = digest([bundle.get('scene'), bundle.get('assets'), bundle.get('landmarks'),
                                   bundle.get('remove_objects'), bundle.get('needs'), bundle.get('side_lock'),
                                   bundle.get('wrist_lock'), asset_files, experiments, decision])
            if proposal_key in reviewed:
                if session_error:
                    raise session_error
                if checkpoint:
                    report.update(status='PARTIAL_DRAFT', saved_draft=checkpoint['scene'])
                    report['needs'] = list(dict.fromkeys([*checkpoint['needs'], *report['needs']]))
                elif refit_only:
                    report.update(status='NEEDS_MORE_DATA')
                else:
                    report.update(status='FAILED', error='Repeated submission contained no usable Scene changes')
                previous.pop('submission', None)
                previous.pop('submitted_by', None)
                write(state_path, previous)
                return
            reviewed.add(proposal_key)
            context = previous['context']
            project.update(status='RUNNING', stage='WORKSPACE_VALIDATION', candidate=candidate,
                           task='Verify Scene, Asset Versions and original Native observations')
            validation_folder = numbered_path(session / 'validations', 'review')
            validation_folder.mkdir(parents=True)
            write(validation_folder / 'submission.json', bundle)
            metrics = comparison = None
            report.pop('selection', None)
            report.pop('trial_comparison', None)
            selection_feedback = None
            try:
                if not context.get('device_alignment_workflow') and not (bundle.get('scene') or {}).get('objects'):
                    raise ValueError('Create the visible objects and propose a Scene using the supplied RGB; record estimates in needs')
                prior = owner.scene
                locks = prior.get('reconstruction_state', {}).get('alignment_locks', {})
                trusted_seed = _seed_with_alignment_locks(seed, locks) if context.get('device_alignment_workflow') else seed
                draft, needs, assets = compile_scene(project, trusted_seed, submission, previous['catalogue'], context['memo'],
                                                     draft=True, previous_draft=prior)
                if context.get('device_alignment_workflow'):
                    try:
                        next_stage, new_lock = _alignment_gate(project, seed, prior, draft, bundle, context, validation_folder)
                    except ValueError as error:
                        if decision not in ('finish', 'needs_data') or session_error:
                            raise
                        staged = validation_folder / 'unresolved_alignment_draft.json'
                        preserve(prior, draft)
                        write(staged, draft)
                        relative = staged.relative_to(project.root).as_posix()
                        report.update(status='PARTIAL_DRAFT', trial_draft=relative, workspace=str(work),
                                      needs=[*needs, str(error)])
                        if not (checkpoint or {}).get('signature') and not locks:
                            checkpoint = _publish_draft(owner, draft_receipt, staged, draft, current, report['needs'])
                            report['saved_draft'] = checkpoint['scene']
                        previous.pop('submission', None)
                        previous.pop('submitted_by', None)
                        write(state_path, previous)
                        return
                    report['alignment_locks'] = draft['reconstruction_state']['alignment_locks']
                    if new_lock is not None:
                        stage = 'side_tf' if next_stage == 'wrist' else 'wrist_alignment'
                        report['stages'][stage] = {'status':'LOCKED', 'review':validation_folder.name}
                        preserve(prior, draft)
                        staged = validation_folder / 'alignment_checkpoint.json'
                        write(staged, draft)
                        checkpoint = _publish_draft(owner, draft_receipt, staged, draft, current, needs)
                        current = checkpoint['signature']
                        report['saved_draft'] = checkpoint['scene']
                        self._refresh_evidence()
                        if decision in ('finish', 'needs_data') and next_stage == 'wrist':
                            report.update(status='PARTIAL_DRAFT', workspace=str(work),
                                          needs=[*needs, 'Complete Wrist optical alignment before placing objects'])
                        alignment_feedback = {'next_stage': next_stage, 'locks': new_lock,
                                              'source': 'Builder-verified alignment checkpoint'}
                        write(work / 'alignment_checkpoint.json', alignment_feedback)
                        write(work / 'feedback.json', {'status':'ALIGNMENT_CHECKPOINT', **alignment_feedback})
                        previous.pop('submission', None)
                        previous.pop('submitted_by', None)
                        write(state_path, previous)
                        if session_error:
                            raise session_error
                        if report.get('status') == 'PARTIAL_DRAFT':
                            return
                        continue
                if not any(remodelable(draft, obj) and obj['visual']['type'] != 'unknown' for obj in draft['objects']):
                    raise ValueError('Submit usable visual geometry for at least one environment object')
                report['needs'] = needs
                report['asset_versions'] = assets
                receipts_path = root / 'modeling/results.json'
                receipts = read(receipts_path) if receipts_path.is_file() else {}
                receipts.setdefault('history', [])
                receipts['history'].extend(row for row in assets if row not in receipts['history'])
                owner.check_scope(draft, modeling_results=receipts)
                preserve(prior, draft)
                staged = validation_folder / 'draft.json'
                write(staged, draft)
                if refit_only and session_error:
                    report.update(trial_draft=staged.relative_to(project.root).as_posix(),
                                  trial_validation='NOT_RUN')
                    record(owner, '03_first_scene', 'NOT_VERIFIED', files=[staged],
                           summary='Recovered Refit trial before Native comparison')
                if not refit_only:
                    report['initial_inputs'] = {key: context[key] for key in (
                        'phone_reference_ids', 'phone_reference_state', 'initial_capture_ids', 'appearance_ids',
                        'unreadable_images', 'excluded_captures') if key in context}
                    # Publish a reopenable Scene before any Camera binding, render or quality gate.
                    write(receipts_path, receipts)
                    # After a checkpoint has comparable metrics, keep later trials
                    # independently reopenable until their observations support selection.
                    if not (checkpoint or {}).get('scores'):
                        checkpoint = _publish_draft(owner, draft_receipt, staged, draft, current, needs)
                        current = checkpoint['signature']
                    report.update(saved_draft=checkpoint['scene'])
                    report['stages']['first_scene'] = {'status': 'SAVED', 'views': 0}
                    write(report_path, {**report, 'status': 'RUNNING'})
                    record(owner, '03_first_scene', 'NOT_VERIFIED', files=[staged],
                           summary='Scene trial saved before Native comparison')
                if session_error:
                    raise session_error
                project.checkpoint()
                draft, missing = bind_observations(project, draft, context)
                bind_trial_landmarks(project, draft, context, bundle.get('landmarks', []), prior=prior)
                report['needs'] = [*needs, *missing]
                if context.get('initial_capture_need'):
                    report['needs'].append(context['initial_capture_need'])
                    if decision in ('needs_data', 'checkpoint') or (decision != 'finish' and any(x.startswith('Object ') for x in needs)):
                        raise ValueError('Review the current draft using the available images; refine it or finish with the remaining uncertainties.')
                    report.update(status='PARTIAL_DRAFT', workspace=str(work))
                    previous.pop('submission', None)
                    previous.pop('submitted_by', None)
                    write(state_path, previous)
                    return
                incomplete = False
                try:
                    validate(draft, project.root, complete=True)
                except ValueError as error:
                    incomplete = True
                    report['needs'].append('Native package readiness: ' + str(error))
                incomplete |= any({row['id'] for row in draft[section]} != {
                    row['id'] for row in bundle['scene'][section] if isinstance(row, dict) and 'id' in row}
                    for section in ('objects', 'cameras'))
                options = {**context['render_options'], 'silhouette_diagnostics': True, 'native_timeout_s': None,
                           'partial_views': True, 'partial_scene': True}
                comparison = validation_folder / 'comparison'
                render_key = digest([project.signature(draft), options])
                if render_key in comparison_cache:
                    comparison, cached = comparison_cache[render_key]
                    metrics = copy.deepcopy(cached)
                    render_reused = True
                else:
                    metrics = alignment_metrics(project, draft, comparison, options)
                    comparison_cache[render_key] = (comparison, copy.deepcopy(metrics))
                    render_reused = False
                metrics['validation_guards_selection'] = bool(context['comparison_ids'])
                rendered = {row['image_id'] for row in metrics['images']}
                required = set(context['training_ids']) | set(context['comparison_ids'])
                report['stages']['native_comparison'] = {
                    'views': len(rendered), 'requested': len(required), 'review': validation_folder.name,
                    'render_reused': render_reused, 'comparison': comparison.relative_to(owner.root).as_posix()}
                report['needs'] += metrics.get('needs', [])
                issues = []
                if required - rendered:
                    report['needs'].append('Missing Native observation views: ' + ', '.join(sorted(required - rendered)))
                report['needs'].extend(view_coverage_issues(metrics['images'], {
                    row['id']: row.get('observed_objects') or [] for row in project.read_evidence(resolve=False)['images']}))
                scores = fitting_scores(metrics)
                prior_scores = (checkpoint or {}).get('scores')
                before_scene = prior if prior_scores or not refit_only else trusted_seed
                if (refit_only and not prior_scores) or (prior_scores and (
                        checkpoint.get('score_basis') != FITTING_SCORE_BASIS
                        or draft.get('derived_observations') != before_scene.get('derived_observations'))):
                    baseline, _ = bind_observations(project, before_scene, context)
                    if 'derived_observations' in draft:
                        baseline['derived_observations'] = draft['derived_observations']
                    signature = project.signature(baseline)
                    if baseline_results is None or baseline_results.get('input_signature') != signature:
                        baseline_comparison = validation_folder / 'baseline'
                        baseline_results = alignment_metrics(project, baseline, baseline_comparison, options)
                    baseline_results['validation_guards_selection'] = metrics['validation_guards_selection']
                    prior_scores = fitting_scores(baseline_results)
                retain_previous = False
                if prior_scores:
                    from .observations import landmark_geometry_digest
                    current_geometry = {obj['id']:landmark_geometry_digest(obj) for obj in draft['objects']}
                    changed_geometry = {obj['id'] for obj in before_scene['objects']
                                        if current_geometry.get(obj['id']) != landmark_geometry_digest(obj)}
                    report['selection'] = compare_fitting_scores(scores, prior_scores, changed_object_geometry=changed_geometry)
                    report['needs'].extend(report['selection']['warnings'])
                    if report['selection']['status'] in ('REGRESSED', 'INCOMPARABLE'):
                        issues.append(report['selection']['reason'])
                    retain_previous = report['selection']['status'] == 'NO_CHANGE'
                    selection_feedback = {key: report['selection'][key] for key in (
                        'status', 'reason', 'summary', 'warnings', 'local_tradeoffs_px', 'train_pixels', 'comparison_pixels')}
                    feedback = {'status': report['selection']['status'], 'review': validation_folder.name,
                                'selection': selection_feedback}
                    write(validation_folder / 'selection.json', report['selection'])
                    write(work / 'feedback.json', feedback)
                write(validation_folder/'visual_review.json', {
                    'comparison': comparison.relative_to(root).as_posix(),
                    'status': report.get('selection', {}).get('status', 'BASELINE' if scores else 'NOT_VERIFIED'),
                })
                if refit_only:
                    report['fitting_iterations'] += 1
                    write(report_path, {**report, 'status': 'RUNNING'})
                self._refresh_evidence()
                if not scores:
                    report['needs'].append('No comparable Native observation; saved as a visual draft')
                partial = incomplete or bool(required - rendered) or not scores
                if (issues and partial) or retain_previous:
                    write(validation_folder / 'bound_draft.json', draft)
                    report['trial_draft'] = (validation_folder / 'bound_draft.json').relative_to(project.root).as_posix()
                if (not issues and not retain_previous
                        and (not refit_only or partial or decision in ('checkpoint', 'needs_data'))):
                    staged = validation_folder / 'bound_draft.json'
                    write(staged, draft)
                    write(receipts_path, receipts)
                    checkpoint = _publish_draft(owner, draft_receipt, staged, draft, current, report['needs'], scores)
                    current = checkpoint['signature']
                    report['saved_draft'] = checkpoint['scene']
                if decision == 'checkpoint':
                    issues.append('Continue improving the saved trial using its Native comparison.')
                if decision == 'needs_data':
                    issues.append('Inspect the Builder feedback and refine the saved Scene or finish with remaining uncertainty.')
                if issues:
                    raise ValueError(' | '.join(issues))
                if retain_previous:
                    # Preserve the trial images in its review directory and finish with
                    # the previous Scene and the metrics that actually belong to it.
                    report['trial_comparison'] = comparison.relative_to(owner.root).as_posix()
                    draft, retained_needs = bind_observations(project, before_scene, context)
                    signature = project.signature(draft)
                    retained_key = digest([signature, options])
                    reused = True
                    if baseline_results is not None and baseline_results.get('input_signature') == signature:
                        metrics, comparison = baseline_results, baseline_comparison
                    elif retained_key in comparison_cache:
                        comparison, cached = comparison_cache[retained_key]
                        metrics = copy.deepcopy(cached)
                    else:
                        reused = False
                        comparison = validation_folder / 'retained'
                        metrics = alignment_metrics(project, draft, comparison, options)
                    metrics['validation_guards_selection'] = bool(context['comparison_ids'])
                    rendered = {row['image_id'] for row in metrics['images']}
                    report['stages']['native_comparison'].update(
                        views=len(rendered), comparison=comparison.relative_to(owner.root).as_posix(),
                        render_reused=reused)
                    report['retained_previous_scene'] = True
                    report['needs'].extend([*retained_needs, *metrics.get('needs', [])])
                    partial = bool(required - rendered) or not fitting_scores(metrics)
                    if partial:
                        report['needs'].append('Retained Scene has incomplete Native observations')
                    try:
                        validate(draft, project.root, complete=True)
                    except ValueError as error:
                        partial = True
                        report['needs'].append('Retained Scene Native package readiness: ' + str(error))
            except InterruptedError:
                raise
            except (ValueError, KeyError, TypeError, RuntimeError, OSError, ImportError, subprocess.SubprocessError) as error:
                if session_error:
                    raise session_error
                self._save_review_feedback(
                    error, validation_folder, context, metrics, comparison, selection_feedback)
                finish_partial = decision == 'finish' and (
                    (not refit_only and checkpoint and previous.get('reviews', 0) > 0
                     and (validation_folder / 'draft.json').is_file())
                    or (refit_only and report.get('trial_draft') and metrics is not None))
                previous.pop('submission', None)
                previous.pop('submitted_by', None)
                previous['reviews'] = previous.get('reviews', 0) + 1
                write(state_path, previous)
                if finish_partial:
                    report['status'] = 'PARTIAL_DRAFT'
                    return
                continue
            break
        self._publish_review(draft, metrics, comparison=comparison, rendered=rendered,
                             partial=partial, outputs=outputs, receipts=receipts)

    def _request_submission(self, live_file):
        """Collect an Agent turn, keeping newly written output available on execution failure."""
        from scene_contract.naming import numbered_path

        project, owner, previous = self.project, self.owner, self.previous
        session, work, state_path = self.session, self.work, self.state_path
        candidate, report_path = self.candidate, self.report_path
        session_error = None
        attempt = numbered_path(session / 'attempts', 'attempt')
        attempt.mkdir(parents=True)
        previous['attempts'] += 1
        previous['last_attempt'] = attempt.name
        previous['turn_pending'] = True
        previous['turn_input_sha'] = sha(owned_file(work, 'submission.json')) if live_file.is_file() else None
        write(state_path, previous)
        project.update(status='RUNNING', stage='AGENT_WORKSPACE', candidate=candidate,
                       codex_calls=previous['attempts'], review_calls=previous.get('reviews', 0),
                       task='Codex coding and rendering in the experiment workspace')
        if previous['attempts'] > 1:
            write(work / 'continuation.json', {
                'previous_status': read(report_path).get('status'),
                'previous_error_code': read(report_path).get('error_code'),
                'files': list(_workspace_files(work, exclude_dirs=('inputs', 'preview'))),
                'latest_feedback': 'feedback.json', 'agent_notes': 'WORKLOG.md',
            })
        recovery = {'recover_from_files': True} if self.recover_from_files else {}
        try:
            _execute_session(owner, work, attempt, None, continuation=previous['attempts'] > 1, **recovery)
        except InterruptedError:
            raise
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            if (not live_file.is_file()
                    or sha(owned_file(work, 'submission.json')) == previous.get('turn_input_sha')):
                raise
            try:
                interrupted_bundle = read(live_file)
            except (ValueError, OSError):
                raise error
            if not isinstance(interrupted_bundle, dict) or not interrupted_bundle.get('scene'):
                raise
            session_error = error
            self.recovering_submission = True
        self.recover_from_files = False
        project.checkpoint()
        if not (work / 'submission.json').is_file():
            raise ValueError('Codex finished without a Scene submission; see the recorded Agent response')
        submission = owned_file(work, 'submission.json')
        previous['submission'] = sha(submission)
        previous['turn_pending'] = False
        previous['submitted_by'] = attempt.name
        shutil.copyfile(submission, attempt / 'submission.json')
        write(state_path, previous)
        return session_error

    def _save_review_feedback(self, error, validation_folder, context, metrics, comparison, selection_feedback):
        """Publish retry feedback containing only Agent-visible training views."""
        from scene_contract.naming import numbered_path

        from .visual_evidence import record

        owner, work, report = self.owner, self.work, self.report
        if str(error) not in report['needs']:
            report['needs'].append(str(error))
        feedback = {'needs': report['needs'], 'error': str(error), 'status': 'REVISE_AND_RETRY',
                    'review': validation_folder.name}
        if metrics is not None:
            training = set(context['training_ids'])
            feedback['views'] = [row for row in metrics['images'] if row['image_id'] in training]
            if 'selection' in report:
                feedback['changes'] = {
                    kind: {name: [delta for delta in rows if delta['image_id'] in training]
                           for name, rows in outcomes.items()}
                    for kind, outcomes in report['selection'].get('changes', {}).items()}
                feedback['comparison_status'] = report['selection']['status']
                if selection_feedback:
                    feedback['selection'] = selection_feedback
            previews = {}
            for row in feedback['views']:
                name = identifier(row['image_id'])
                source = comparison / 'previews' / name / 'side_by_side.png'
                if source.is_file():
                    target = numbered_path(work / 'review_images', 'image', suffix='.png')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
                    previews[name] = target.relative_to(work).as_posix()
            feedback['comparison_images'] = previews
            if previews:
                record(owner, '04_observation_comparison', 'NOT_VERIFIED',
                       images=[work / name for name in previews.values()],
                       summary=f'{validation_folder.name}: Native views available for revision',
                       details={'issues': feedback['needs'], 'image_ids': list(previews)})
        write(validation_folder / 'feedback.json', feedback)
        write(work / 'feedback.json', feedback)

    def _publish_review(self, draft, metrics, *, comparison, rendered, partial, outputs, receipts):
        from .visual_evidence import record

        project, owner, previous, report = self.project, self.owner, self.previous, self.report
        root, session, work = self.root, self.session, self.work
        state_path, validated_receipt = self.state_path, self.validated_receipt
        final = root / 'fitting/final'
        _replace_final_comparison(project, comparison, final)
        comparison = final
        project.checkpoint()
        # The Agent workspace is untrusted. Record output hashes but never
        # execute submitted scripts on the host during publication.
        previous['outputs'] = outputs
        write(state_path, previous)
        write(root / 'modeling/results.json', receipts)
        write(root / 'metrics.json', metrics)
        if partial:
            report.update(status='PARTIAL_DRAFT', workspace=str(work))
            record(owner, '04_observation_comparison', 'NOT_VERIFIED', files=[root/'metrics.json'],
                   images=[comparison/'previews'/name/'side_by_side.png' for name in sorted(rendered)
                           if (comparison/'previews'/name/'side_by_side.png').is_file()],
                   summary='Partial Native comparison saved', details={'issues':report['needs']})
            previous.pop('submission', None)
            previous.pop('submitted_by', None)
            write(state_path, previous)
            return
        staged = session / 'validated_scene.json'
        write(staged, draft)
        report.update(status='DRAFT_READY', modeling_calls=previous['attempts'], review_calls=previous.get('reviews', 0),
                      input_signature=metrics['input_signature'], workspace=str(work),
                      camera_quality=metrics.get('camera_quality', {}),
                      observation_metrics=[{k: row[k] for k in ('image_id', 'camera', 'split', 'objects')}
                                           for row in metrics['images']])
        report['stages']['first_scene'] = {'status': 'RENDERED', 'views': len(rendered)}
        # The validated receipt precedes Candidate publication. A completed
        # submission and validation never require another online call.
        _publish_scene_receipt(owner, validated_receipt, {
            'scene': staged.relative_to(project.root).as_posix(), 'scene_sha256': sha(staged),
            'signature': project.signature(draft), 'report': report,
            'validator': self.validator, 'validation_contract_version': VALIDATION_CONTRACT_VERSION,
        }, draft)
        images = [comparison / 'previews' / name / 'side_by_side.png' for name in sorted(rendered)]
        record(owner, '03_first_scene', 'COMPLETE', images=images, files=[root / 'metrics.json'],
               summary='Native comparisons of the validated Agent Scene')

    def _record_failure(self, error):
        report, previous, work, state_path = self.report, self.previous, self.work, self.state_path
        code = 'TIMEOUT' if isinstance(error, TimeoutError) else getattr(error, 'code', None)
        report.update(status='PAUSED' if code == 'USAGE_LIMIT' else 'FAILED', error=str(error),
                      error_code=code, workspace=str(work))
        if previous.get('submission') and not self.recovering_submission and not self.validated_receipt.is_file():
            previous.pop('submission')
            previous.pop('submitted_by', None)
            write(state_path, previous)
            write(work / 'feedback.json', {'error': str(error)})

    def _refresh_evidence(self, *, finished=False):
        from .visual_evidence import rebuild_index

        report = self.report
        try:
            rebuild_index(self.root, report=report if finished else {**report, 'status': 'RUNNING'})
        except (OSError, ValueError, KeyError, TypeError) as error:
            # Evidence presentation can be rebuilt without rerunning the Agent.
            report['visual_evidence_error'] = str(error)
        else:
            report.pop('visual_evidence_error', None)

    def _finalize_report(self):
        from .visual_evidence import retain_fitting

        project, owner, previous, report = self.project, self.owner, self.previous, self.report
        session, validated_receipt, report_path = self.session, self.validated_receipt, self.report_path
        candidate = self.candidate
        report.setdefault('modeling_calls', previous.get('attempts', 0))
        report.setdefault('review_calls', previous.get('reviews', 0))
        report['resume'] = {'candidate': candidate, 'available': True}
        if previous.get('last_attempt'):
            try:
                latest_runtime = session / 'attempts' / identifier(previous['last_attempt']) / 'runtime.json'
                if latest_runtime.is_file():
                    runtime = read(latest_runtime)
                    if not isinstance(runtime, dict):
                        raise ValueError('Expected a runtime metadata mapping')
                    report['codex_session'] = {key: runtime[key] for key in (
                        'session_mode', 'session_fallback_reason', 'thread_id', 'previous_thread_id') if key in runtime}
            except (OSError, ValueError, TypeError) as error:
                report['runtime_metadata_error'] = str(error)
        if report.get('saved_draft'):
            report['scene_saved'] = True
        if report.get('status') == 'DRAFT_READY':
            try:
                project.checkpoint()
                receipt = read(validated_receipt)
                selected = receipt.get('checkpoint')
                if selected:
                    best = local_path(project.root, selected)
                    manifest = read(best / 'manifest.json')
                    if (manifest['signature'] != receipt['signature']
                            or sha(best / 'scene.yaml') != manifest['scene_sha256']):
                        raise ValueError('Retained checkpoint diverged from the validated Scene')
                else:
                    best = retain_fitting(owner, None, report)
                    if best:
                        receipt['checkpoint'] = best.relative_to(project.root).as_posix()
                        write(validated_receipt, receipt)
                if best:
                    report['selected_checkpoint'] = str(best)
            except InterruptedError:
                report.update(status='STOPPED')
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
                report.update(status='FAILED', error='Could not retain the validated checkpoint: ' + str(error),
                              error_code='CHECKPOINT_FAILED')
        self._refresh_evidence(finished=True)
        status = report.get('status', 'FAILED')
        try:
            write(report_path, report)
        finally:
            project.update(status=status, stage='CHECKPOINT' if status == 'DRAFT_READY' else project.state.get('stage'),
                           candidate=candidate, task='Agent workspace retained',
                           error=report.get('error'), error_code=report.get('error_code'), needs=report['needs'])


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Native trial of a workspace submission')
    parser.add_argument('submission')
    parser.add_argument('label')
    parser.add_argument('--physics-steps', type=int, default=0)
    parser.add_argument('--phone-view', action='append', default=[], metavar='IMAGE_ID')
    args = parser.parse_args()
    if not 0 <= args.physics_steps <= 2500:
        parser.error('physics steps must be in 0..2500')
    print(json.dumps(trial_result(Path.cwd(), args.submission, args.label,
                                  physics_steps=args.physics_steps, phone_views=args.phone_view), ensure_ascii=False))
