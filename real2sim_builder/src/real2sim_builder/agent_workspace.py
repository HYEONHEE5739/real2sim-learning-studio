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

from .editing import PROTECTED, apply, preserve, remodelable
from .files import digest, read, sha, write
from .object_assets import instance_operation, register_object_asset
from .scene import identifier, local_path, validate, value


def owned_file(root, name):
    if not isinstance(name, str):
        raise ValueError('Experiment file needs a relative name')
    path = root / name
    if (Path(name).is_absolute()
            or '..' in Path(name).parts or path.resolve() != path
            or not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError('Expected a regular owned experiment file: ' + str(name))
    return path


def _protect_provenance(before, after, path):
    if isinstance(after, dict):
        before = before if isinstance(before, dict) else {}
        if any(after.get(key) in ('measured', 'calibrated') for key in ('provenance', 'source')) and before != after:
            raise ValueError('Use verified Memo or Library data for measured/calibrated values: ' + path)
        for key, item in after.items():
            _protect_provenance(before.get(key), item, path + '.' + key)
    elif isinstance(after, list):
        before = before if isinstance(before, list) else []
        by_id = {row.get('id'): row for row in before if isinstance(row, dict) and 'id' in row}
        for index, row in enumerate(after):
            old = (by_id.get(row['id']) if isinstance(row, dict) and 'id' in row
                   else before[index] if index < len(before) else None)
            _protect_provenance(old, row, path + '.' + str(index))


def _measurement(entry, name, memo, used):
    from .authoring import memo_dimension_claims

    claims = entry.get('measurement')
    if claims is None:
        return None
    if not isinstance(claims['dimensions_m'], list) or len(claims['dimensions_m']) != 3:
        raise ValueError('Memo measurement requires three axes, with null for unknown')
    measured = memo_dimension_claims(
        {'dimensions_m': claims['dimensions_m'], 'wall_m': None,
         'evidence_quote': claims['quote'], 'measurement_claims': claims['claims']},
        {'id': name, 'prompt': claims['subject']}, memo, used)
    if not measured:
        raise ValueError('Every measured axis needs a verified literal Memo witness')
    return value(claims['dimensions_m'], 'measured',
                 ['Scene Memo SHA ' + memo['sha256'] + ' quote: ' + claims['quote']])


def _asset_operation(project, submission, catalogue, memo, used_witnesses, name, obj, old, spec, draft):
    measurement_issue = None
    if 'library' in spec:
        manifest = spec['library']
        expected = catalogue.get(manifest)
        if expected is None or sha(local_path(project.root, manifest)) != expected:
            raise ValueError('Library version was not present in the frozen catalogue')
        selection = 'agent_suggested_reuse'
    else:
        source = owned_file(submission.parent, spec['usda'])
        blend = owned_file(submission.parent, spec['blend']) if spec.get('blend') else None
        # Native closure validation precedes immutable registration.
        from .export import verify_native_closure
        closure = {path.relative_to(source.parent).as_posix(): sha(owned_file(
            submission.parent, path.relative_to(submission.parent).as_posix()))
            for path in verify_native_closure(source.parent, source)}
        witnesses = copy.deepcopy(used_witnesses)
        try:
            dimensions = _measurement(spec, name, memo, witnesses)
        except (KeyError, TypeError, ValueError) as error:
            if not draft:
                raise
            dimensions = None
            measurement_issue = f'Object {name}: dimensions use mesh bounds. Unverified Memo claim: {error}'
        else:
            used_witnesses.update(witnesses)
        prior_dimensions = old.get('dimensions', {})
        if prior_dimensions.get('provenance') not in PROTECTED:
            prior_dimensions = prior_dimensions.get('constraints', {})
        if prior_dimensions.get('provenance') in PROTECTED and prior_dimensions.get('evidence'):
            if dimensions and dimensions['value'] != prior_dimensions['value']:
                raise ValueError('Conflicting existing measured axes: ' + name)
            dimensions = prior_dimensions
        generation = 'review_' + digest([name, closure, dimensions, sha(blend) if blend else None])
        record = register_object_asset(project, source, asset_id=identifier(spec.get('asset_id', name)),
                                       dimensions=dimensions, blend=blend, generation_id=generation,
                                       project_only=True, require_collision=not draft)
        manifest = record['manifest']
        selection = 'agent_authored'
    operation = instance_operation(project, manifest, name, role=obj['role'])
    operation['op'] = 'use_object_asset'
    if operation['collision']['type'] == 'unknown' and not draft:
        raise ValueError('Selected Asset Version has no Collision: ' + name)
    receipt = {'manifest': manifest, 'manifest_sha256': sha(local_path(project.root, manifest)),
               'request_id': record.get('generation_request_id') if selection == 'agent_authored' else None,
               'request_status': 'REGISTERED', 'members': [name], 'selection': selection,
               'geometry_basis': 'VALIDATED_USDA_SUBMISSION' if selection == 'agent_authored' else 'EXACT_LIBRARY_VERSION'}
    if measurement_issue:
        receipt['measurement_issue'] = measurement_issue
    return operation, receipt


def compile_scene(project, seed, submission, catalogue, memo, *, draft=False):
    """Use the existing Scene data model without prescribing how it was made."""
    bundle = read(submission)
    if not isinstance(bundle, dict) or set(bundle) - {'scene', 'assets', 'needs', 'decision'}:
        raise ValueError('Submit a mapping with scene, optional assets and needs')
    scene = bundle['scene']
    if not isinstance(scene, dict):
        raise ValueError('Submit one canonical Scene object')
    if scene.get('assets') != seed['assets']:
        raise ValueError('Keep authoritative assets unchanged; declare new inputs in submission.assets')
    editable = {'objects', 'cameras', 'frames', 'lights', 'uncertainties', 'geometry_constraints'}
    if ({k: v for k, v in scene.items() if k not in editable}
            != {k: v for k, v in seed.items() if k not in editable}):
        raise ValueError('Scene identity, Rig, workflow and evidence bindings are Builder-owned')
    if scene['frames'].get('world') != seed['frames']['world']:
        raise ValueError('World frame is immutable')
    for name in set(seed['frames']) | set(scene['frames']):
        if name.startswith('robot_link_') and seed['frames'].get(name) != scene['frames'].get(name):
            raise ValueError('URDF-derived FK frames are immutable')
    previous = {obj['id']: obj for obj in seed['objects']}
    needs = bundle.get('needs', [])
    if not isinstance(needs, list) or any(not isinstance(item, str) for item in needs):
        raise ValueError('needs must list unresolved observations')
    needs = list(needs)
    proposed = {}
    ambiguous = set()
    for index, obj in enumerate(scene['objects']):
        try:
            name = identifier(obj['id'])
            if name in proposed or name in ambiguous:
                ambiguous.add(name)
                proposed.pop(name, None)
                raise ValueError('Duplicate Scene object ID ' + name)
            proposed[name] = obj
        except (ValueError, TypeError, KeyError) as error:
            if not draft:
                raise
            needs.append(f'Object at index {index}: {error}')
    from .scene import empty, support_relations
    global_fields = {key: data for key, data in seed.items()
                     if key not in ('objects', 'cameras', 'geometry_constraints')}
    preserve(global_fields, scene)
    _protect_provenance(global_fields, {key: scene[key] for key in global_fields}, 'scene')
    cameras = []
    original_cameras = {cam['id']: cam for cam in seed['cameras']}
    for row in scene['cameras']:
        old = None
        try:
            old = original_cameras.get(row['id'])
            if any(cam['id'] == row['id'] for cam in cameras):
                raise ValueError('Duplicate Camera')
            if old and old.get('calibration_quality', {}).get('state') == 'CALIBRATED' and old != row:
                raise ValueError('Protected calibrated Camera')
            if row.get('calibration_quality') != (old or {}).get('calibration_quality'):
                raise ValueError('Camera calibration certification is Builder-owned')
            if old:
                preserve(old, row)
            _protect_provenance(old, row, 'camera')
            validate({**empty('camera'), 'frames': scene['frames'], 'cameras': [row]}, project.root)
            cameras.append(row)
        except (ValueError, TypeError, KeyError) as error:
            if not draft:
                raise
            needs.append(f'Camera {row.get("id", "?") if isinstance(row, dict) else "?"}: {error}')
    for old in seed['cameras']:
        if not any(cam['id'] == old['id'] for cam in cameras):
            if draft:
                cameras.append(old)
            else:
                preserve(old, None)
    scene['cameras'] = cameras
    specs = bundle.get('assets', {})
    if not isinstance(specs, dict):
        raise ValueError('Asset submissions must map instance IDs to assets')
    for name in specs.keys() - proposed.keys():
        if not draft:
            raise ValueError('Each asset submission must name a Scene instance')
        needs.append(f'Object {name}: asset has no unambiguous instance')
    receipts, built, used_witnesses = [], [], {}
    for name in dict.fromkeys([*proposed, *previous]):
        old, obj, spec = previous.get(name), proposed.get(name), specs.get(name)
        try:
            if obj is None:
                raise ValueError('Keep existing Scene instance')
            if old is not None:
                if not remodelable(seed, old) and obj != old:
                    raise ValueError('Robot or Camera housing is immutable')
                if old.get('collision_enabled', True) and not obj.get('collision_enabled', True):
                    raise ValueError('Preserve enabled Collision')
                if old.get('object_asset') and any(obj.get(k) != old.get(k) for k in
                                                    ('object_asset', 'dimensions', 'visual', 'collision')):
                    raise ValueError('Declare immutable asset replacements in submission.assets')
                preserve(old, obj, name)
            elif not remodelable(scene, obj) or obj.get('object_asset') or not obj.get('collision_enabled', True):
                raise ValueError('New objects require owned geometry with explicit Collision intent')
            _protect_provenance(old, obj, name)
            if old == obj and spec is None:
                built.append(obj)
                continue
            if old is None and spec is None:
                raise ValueError('Object geometry has not been submitted')
            # Validate each editable instance with its actual frames and asset namespace.
            one = {**empty(name), 'frames': scene['frames'], 'assets': scene['assets'], 'objects': [obj]}
            if spec is not None:
                if old and old.get('object_asset', {}).get('user_selected'):
                    raise ValueError('User-selected Asset Version is immutable')
                witnesses = copy.deepcopy(used_witnesses)
                operation, receipt = _asset_operation(project, submission, catalogue, memo, witnesses,
                                                       name, obj, old or {}, spec, draft)
                one = apply(one, [operation], project.root)
                used_witnesses = witnesses
                receipts.append(receipt)
                if receipt.get('measurement_issue'):
                    needs.append(receipt['measurement_issue'])
                if operation['collision']['type'] == 'unknown':
                    needs.append(f'Object {name}: Visual saved. Native Physics requires Collision geometry.')
            else:
                validate(one, project.root)
            built.extend(one['objects'])
            scene['assets'] = one['assets']
        except (ValueError, OSError, ImportError, KeyError, TypeError) as error:
            if not draft:
                raise
            needs.append(f'Object {name}: {error}')
            if old is not None:
                built.append(old)
    scene['objects'] = built
    if scene.get('geometry_constraints') != seed.get('geometry_constraints'):
        original = seed.get('geometry_constraints', {})
        try:
            preserve(original, scene.get('geometry_constraints', {}), 'scene.geometry_constraints')
            _protect_provenance(original, scene.get('geometry_constraints', {}), 'scene.geometry_constraints')
            existing = support_relations(seed)
            for name, row in support_relations(scene).items():
                if row['status'] == 'CONFIRMED' and existing.get(name, {}).get('status') != 'CONFIRMED':
                    raise ValueError('New support hypotheses must stay PROPOSED')
            validate(scene, project.root)
        except (ValueError, KeyError, TypeError) as error:
            if not draft:
                raise
            needs.append('Proposed constraints require revision: ' + str(error))
            scene.pop('geometry_constraints', None)
            if original:
                scene['geometry_constraints'] = original
    validate(scene, project.root)
    return scene, needs, receipts


def bind_observations(project, scene, context, *, training_only=False):
    from .authoring import bind_scene_views
    from .observations import alignment_observation, camera_type, view_quality_reasons
    from .scene import camera_is_mounted

    scene = copy.deepcopy(scene)
    scene['view_registrations'] = {}
    selected = set(context['training_ids'])
    if not training_only:
        selected.update(context['comparison_ids'])
    cameras = {camera['id']: camera for camera in scene['cameras']}
    needs = []
    for image in project.read_evidence(image_ids=selected)['images']:
        if image['id'] not in selected:
            continue
        camera = cameras.get(image['camera'])
        if not camera or any(camera[key]['value'] is None for key in ('K', 'pose', 'distortion')):
            needs.append(image['id'] + ': Camera pose and K required')
            continue
        if sha(local_path(project.root, image['path'])) != image['sha256']:
            raise ValueError('Observation RGB SHA changed')
        kind = camera_type(image)
        mounted = camera_is_mounted(scene, camera['frame'])
        mount_error = None
        if (kind == 'wrist' and not mounted) or (kind == 'side' and mounted):
            mount_error = 'Capture requires the shared fixed Side or FK-mounted Wrist camera'
        if kind == 'side':
            frame = camera['frame']
            while frame is not None:
                if frame == 'robot_base':
                    mount_error = 'Fixed Side Camera cannot follow Robot Base adjustments'
                    break
                frame = scene['frames'][frame]['parent']
        optical = scene.get('robot_rig', {}).get('optical_frame')
        if kind == 'wrist' and optical and camera['frame'] != 'robot_link_' + optical:
            mount_error = 'Wrist Camera must remain on the selected Rig optical frame'
        if mount_error:
            if context['refit']:
                raise ValueError(mount_error)
            needs.append(f"{image['id']}: {mount_error}")
            continue
        if image.get('q_measured') is not None:
            row = alignment_observation(scene, image)
            model = scene.get('robot_model', {})
            if (row['joint_names'] != model.get('joint_names')
                    or row.get('robot_model_sha256') != model.get('model_sha256')
                    or row.get('mapping_sha256') != model.get('mapping', {}).get('sha256')):
                needs.append(image['id'] + ': Capture Robot/Mapping differs')
                continue
        if view_quality_reasons(image):
            needs.append(image['id'] + ': ' + ', '.join(view_quality_reasons(image)))
            continue
        if not context['refit']:
            if kind == 'external':
                camera['purpose'] = 'inspection'
            else:
                camera['camera_type'] = kind
        try:
            bind_scene_views(scene, [image], context['scene_state'], context['capture_layouts'])
        except ValueError as error:
            if context['refit']:
                raise
            needs.append(f"{image['id']}: {error}")
    registrations = scene['view_registrations']
    scene['reconstruction_state'] = {
        **scene.get('reconstruction_state', {}), 'id': context['scene_state'],
        'static_layout_verified': False,
        'alignment_image_ids': [i for i in context['training_ids'] if i in registrations],
        'alignment_validation_image_ids': [i for i in context['comparison_ids'] if i in registrations],
    }
    return scene, needs


def view_coverage_issues(images, observed):
    """Flag unusable full Scene renders before any photometric comparison."""
    needs = []
    for row in images:
        masks = row.get('sim_silhouettes')
        if not masks or row.get('comparison_scope') != 'full_scene':
            continue
        name = row['image_id']
        counts = {key: mask['visible_sim_pixels'] for key, mask in masks.items()}
        missing = set(observed.get(name, ())) - {key for key, count in counts.items() if count}
        if missing:
            needs.append(name + ': observed objects absent in the render: ' + ', '.join(sorted(missing)))
        if len(counts) > 1:
            width, height = row['resolution']
            if not any(counts.values()) or max(counts.values()) == width * height:
                needs.append(name + ': full Scene view is empty or entirely occluded by one surface')
    return needs


def freeze_inputs(project, seed, context, workspace, catalogue):
    """Copy verified bytes into a portable, read-only input Project for trials."""
    from .export import verify_native_closure
    from .object_assets import list_object_assets

    inputs = workspace / 'inputs'
    trial = inputs / 'scenes' / 'experiment'
    copied = {}

    def freeze(relative, expected=None):
        source = local_path(project.root, relative)
        actual = sha(source)
        if expected and actual != expected:
            raise ValueError('Frozen source SHA differs: ' + relative)
        if copied.get(relative) == actual:
            return
        target = (trial / relative).resolve()
        if not target.is_relative_to(inputs):
            raise ValueError('Input dependency escapes experiment')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if sha(target) != actual:
            raise ValueError('Source changed while freezing: ' + relative)
        copied[relative] = actual

    def freeze_native(record):
        path = local_path(project.root, record['path'])
        freeze(record['path'], record.get('sha256'))
        if path.suffix.lower() in ('.urdf', '.mjcf', '.xml', '.obj', '.mtl', '.usd', '.usda', '.usdc'):
            root = project.root if path.is_relative_to(project.root) else project.workspace / 'object_assets'
            for dependency in verify_native_closure(root, path):
                freeze(os.path.relpath(dependency, project.root))

    training = set(context['training_ids'])
    evidence = project.scene_evidence({**seed, 'reconstruction_state': context})
    phone_ids = set(context.get('phone_reference_ids', ()))
    phones = [row for row in evidence['images'] if row['id'] in phone_ids]
    references = [row for row in evidence['images'] if row.get('role') == 'model_reference' and
                  row['id'] in context['input_image_ids']]
    appearance = [row for row in evidence['images'] if row['id'] in context.get('appearance_ids', ())]
    images = [row for row in evidence['images'] if row['id'] in training] + phones + references + appearance
    for row in images:
        freeze(row['path'], row['sha256'])
        if row.get('capture_manifest'):
            freeze(row['capture_manifest'])
        baseline = row.get('runtime_baseline_ref')
        if baseline:
            freeze(baseline['path'], baseline['sha256'])
            freeze(baseline['pair_path'], baseline['pair_sha256'])
    if phones:
        from PIL import Image, ImageDraw, ImageOps

        columns = min(3, len(phones))
        rows = (len(phones) + columns - 1) // columns
        sheet = Image.new('RGB', (columns * 320, rows * 260), '#18212d')
        draw = ImageDraw.Draw(sheet)
        for index, row in enumerate(phones):
            x, y = (index % columns) * 320, (index // columns) * 260
            with Image.open(trial / row['path']) as image:
                thumb = ImageOps.exif_transpose(image).convert('RGB')
            thumb.thumbnail((312, 230))
            sheet.paste(thumb, (x + (320 - thumb.width) // 2, y + (232 - thumb.height) // 2))
            draw.text((x + 8, y + 237), f'View {index + 1}: {row["camera"]}', fill='white')
        sheet.save(inputs / 'phone_views.png')
    subset = {'images': images, 'motions': [], 'videos': [], 'landmarks': [], 'masks': []}
    # Capture comparison guards belong to the host verifier only.
    training_paths = {row['path'] for row in images if row['id'] in training}
    for key in ('landmarks', 'masks'):
        for row in evidence.get(key, []):
            source = row.get('image_id') or row.get('observation')
            if source in training or (source is None and row.get('image') in training_paths):
                if key == 'masks':
                    freeze(row['path'], row.get('sha256'))
                subset[key].append(row)
    unavailable = {}
    for relative in list(catalogue):
        try:
            record = read(local_path(project.root, relative))
            members = {(Path(relative).parent / name).as_posix(): checksum for name, checksum in record['files'].items()}
            for name, expected in members.items():
                if sha(local_path(project.root, name)) != expected:
                    raise ValueError('Catalogue member changed: ' + name)
        except (KeyError, ValueError, TypeError, OSError) as error:
            unavailable[relative] = str(error)
            del catalogue[relative]
            continue
        freeze(relative, catalogue[relative])
        for name, expected in members.items():
            freeze(name, expected)
    if unavailable:
        context['unavailable_library_versions'] = unavailable
    for record in seed['assets'].values():
        freeze_native(record)
    model = seed.get('robot_model')
    if model:
        freeze_native({'path': model['path'], 'sha256': model['model_sha256']})
    if profile := seed.get('reconstruction_state', {}).get('device_joint_calibration'):
        write(inputs / 'effective_calibration.json', profile)
    write(trial / 'project.yaml', {'schema': 'real2sim.project/1', 'id': 'agent_experiment',
                                  'name': project.info['name']})
    write(trial / 'working/owner.json', {'schema': 'real2sim.builder-owner/1', 'project_id': 'agent_experiment'})
    write(trial / 'working/state.json', {'status': 'DRAFT', 'stage': None, 'iteration': 0})
    write(trial / 'input/evidence.yaml', subset)
    write(inputs / 'scene.json', seed)
    write(inputs / 'context.json', {**context, 'comparison_ids': [],
          'input_image_ids': [row['id'] for row in images], 'catalogue': catalogue})
    write(inputs / 'library.json', [
        {key: row[key] for key in ('manifest', 'asset_id', 'version', 'entry', 'dimensions', 'collision_status')}
        for row in list_object_assets(project) if row['manifest'] in catalogue])
    return images, copied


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
    draft, needs, assets = compile_scene(project, read(inputs / 'scene.json'),
                                        owned_file(work, submission), context['catalogue'], context['memo'],
                                        draft=not context['refit'])
    if phone_views:
        if set(phone_views) - set(context.get('phone_reference_ids', ())):
            raise ValueError('Phone preview requires a frozen phone image ID')
        context = {**context, 'scene_state': context['phone_reference_state'],
                   'training_ids': list(phone_views), 'capture_layouts': []}
    draft, missing = bind_observations(project, draft, context, training_only=True)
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
    import robot_learning_workbench

    module_roots = [
        Path(__file__).resolve().parents[1],
        Path(scene_contract.__file__).resolve().parents[1],
        Path(robot_learning_workbench.__file__).resolve().parents[1],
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
                'render at the measured q for each image, and revise shared Robot Base, optics and objects against the views. '
                'Use the physical Capture for arrangement when it differs from the phone reference and report the difference. '
                'Keep calibrated inputs, sensor mount and recorded q unchanged. Use appearance_ids only to understand '
                'shape and environment; exclude them from shared-layout, camera and measured-q fitting. '
                'With one image, estimate the unseen geometry and layout and compare any available perspectives. '
            )
        else:
            objective = 'Continue the saved Scene Prepare experiment with its frozen inputs. '
        prompt.write_text(
            'Produce a Scene proposal from the attached images and the immutable inputs/. '
            'You control the modeling, execution and comparison strategy. Use shell and image viewing. '
            'Create, run, and revise your own stage-independent scripts here. '
            'Read inputs/context.json, inputs/scene.json and inputs/library.json. '
            + ('Read continuation.json, WORKLOG.md and feedback.json when present. Resume from the existing scripts, '
               'geometry, renders and hypotheses. Reuse checked work and continue the open experiments. ' if continuation else '')
            + 'Open available experiment images and use the evidence to revise the proposal. '
            + 'Blender executable: ' + str(runtime['blender']) + '\n'
            + ('Blender batch command (append your script path and arguments): '
               + runtime['blender_batch'] + '\n' if 'blender_batch' in runtime else '')
            + ('Native preview command (append submission.json and a new trial label): ' + runtime['preview']
               if runtime['preview'] else 'Native USD preview unavailable. Continue modeling with available tools and save your work.') + '\n'
            + 'Update WORKLOG.md during work with what you built, tested, ruled out and plan next. '
            + ('Submit candidate refinements for comparison with the immutable source. ' if context['refit'] else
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
        for feature in codex_cli.VISUAL_DISABLED_FEATURES:
            if feature not in ('shell_tool', 'view_image', 'code_mode_host'):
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


def _workspace_files(folder):
    result = {}
    for path in folder.rglob('*'):
        if path.is_dir() and not path.is_symlink():
            continue
        key = path.relative_to(folder).as_posix()
        result[key] = sha(owned_file(folder, key))
    return result


def _initial_captures(images, requested, layout, layouts, held):
    from .observations import camera_type, view_quality_reasons

    groups, eligible, excluded = {}, {}, {}
    declared = {entry['scene_state_id']: entry['status'] for entry in layouts}
    for row in images:
        if row.get('capture_manifest') and row.get('snapshot_id'):
            groups.setdefault(row['snapshot_id'], []).append(row)
    for key, rows in groups.items():
        reason = None
        if any(row.get('runtime_baseline') or row.get('runtime_baseline_ref') for row in rows):
            reason = 'Real/Sim Pair belongs to refinement'
        elif any(row['split'] != 'train' or row['id'] in held for row in rows):
            reason = 'Reserved evaluation Capture'
        elif (len(rows) != 2 or {camera_type(row) for row in rows} != {'side', 'wrist'}
              or len({row['camera'] for row in rows}) != 2
              or len({row['capture_manifest'] for row in rows}) != 1
              or not rows[0].get('scene_state_id') or len({row.get('scene_state_id') for row in rows}) != 1):
            reason = 'Incomplete or inconsistent Scene Prepare Side/Wrist pair'
        elif any(row.get('q_measured') is None or view_quality_reasons(row) for row in rows):
            reason = 'Missing measured q or Capture quality: ' + ', '.join(sorted({
                issue for row in rows for issue in view_quality_reasons(row)}))
        elif declared.get(rows[0]['scene_state_id'], 'SAME_LAYOUT') != 'SAME_LAYOUT':
            reason = 'Different or unconfirmed physical layout'
        if reason:
            excluded[key] = reason
        else:
            eligible[key] = sorted(rows, key=camera_type)

    available = {rows[0]['scene_state_id'] for rows in eligible.values()}
    if requested:
        primary = eligible[requested][0]['scene_state_id'] if requested in eligible else None
    elif layout in available:
        primary = layout
    else:
        known = available & {key for key, status in declared.items() if status == 'SAME_LAYOUT'}
        pool = known or available
        primary = next(iter(sorted(pool))) if len(pool) == 1 or known else None

    selected = {}
    for key, rows in eligible.items():
        state = rows[0]['scene_state_id']
        if primary is not None and (state == primary or declared.get(state) == 'SAME_LAYOUT'):
            selected[key] = rows
        else:
            excluded[key] = 'Other or ambiguous physical layout; identify it with initial_capture_id'
    return selected, excluded


def _usable_initial_images(project, evidence, reserved_ids, *, only=None):
    from PIL import Image

    reserved = [row for row in evidence if row.get('split') != 'train' or row['id'] in reserved_ids]
    private_rgb = {row.get('sha256') for row in reserved}
    private_groups = {row['group_id'] for row in reserved if row.get('group_id')}
    usable, unreadable = [], {}
    for row in evidence:
        if only is not None and row['id'] not in only:
            continue
        if (row.get('split', 'train') != 'train' or row['id'] in reserved_ids
                or row.get('sha256') in private_rgb or row.get('group_id') in private_groups
                or row.get('runtime_baseline') or row.get('runtime_baseline_ref')):
            continue
        try:
            path = local_path(project.root, row['path'])
            if sha(path) != row['sha256']:
                raise ValueError('RGB SHA mismatch')
            with Image.open(path) as image:
                image.load()
        except (ValueError, KeyError, OSError) as error:
            unreadable[row['id']] = str(error)
            continue
        usable.append(row)
    return usable, unreadable


def _initial_photo_state(evidence, state):
    return state or next((row['scene_state_id'] for row in reversed(evidence)
                          if row.get('scene_state_id') and row.get('role') == 'scene_photo'
                          and row['split'] == 'train'), None)


def _independent_capture_views(config, evidence):
    snapshots = set(config.get('independent_capture_ids', ()))
    selected = [row for row in evidence if row.get('snapshot_id') in snapshots]
    if snapshots != {row['snapshot_id'] for row in selected}:
        raise ValueError('Unknown independent evaluation Capture')
    return selected


def initial_capture_availability(project, config):
    """Report saved Captures and whether a fresh Candidate can use any for alignment."""
    from .automation import check_agent_captures
    from .evidence import load_robot_rig, resolve_robot_rig_manifest
    from .observations import input_images

    registered = project.read_evidence(resolve=False)
    evidence = registered['images']
    has_captures = (any(row.get('capture_manifest') for row in evidence)
                    or bool(registered.get('capture_sessions'))
                    or any(row.get('role') == 'unbound_sdk_camera_observation'
                           for row in registered.get('documents', [])))
    if not has_captures:
        return False, False
    scene = project.scene if (project.root / 'working/current_scene.yaml').is_file() else {}
    held = set(scene.get('reconstruction_state', {}).get('alignment_validation_image_ids', []))
    reserved = held | {row['id'] for row in _independent_capture_views(config, evidence)}
    groups, _ = _initial_captures(evidence, config.get('initial_capture_id'),
        _initial_photo_state(evidence, config.get('scene_state_id')), config.get('capture_layouts', []), reserved)
    if not groups:
        return True, False

    binding = config.get('robot_rig', project.info.get('robot_rig'))
    rig, target = None, None
    if binding:
        if isinstance(binding, dict):
            path = resolve_robot_rig_manifest(project, binding['path'], binding.get('sha256'))
        else:
            path = (project.root / binding).resolve()
        rig = load_robot_rig(path)
        model = scene.get('robot_model')
        if model:
            if (model.get('model_sha256') != rig['model']['sha256']
                    or scene.get('robot_rig', {}).get('rig_sha256') != sha(path)):
                raise ValueError('Existing Robot differs from the selected Robot Rig')
        else:
            target = local_path(path.parent, rig['model']['path'])
            scene = {'robot_model': {'model_sha256': rig['model']['sha256'],
                                     'source_robot_sha256': rig['source_robot_sha256'],
                                     'joint_names': rig['joint_names']},
                     'robot_rig': {**rig, 'rig_sha256': sha(path)}}
    for pair in groups.values():
        ids = {row['id'] for row in pair}
        usable, _ = _usable_initial_images(project, evidence, reserved, only=ids)
        if {row['id'] for row in usable} != ids:
            continue
        try:
            input_images(project, pair[0]['scene_state_id'], image_ids=ids)
            accepted, _ = check_agent_captures(project, scene, pair, rig, target_model_path=target)
            if set(accepted) == ids:
                return True, True
        except (ValueError, OSError, KeyError, TypeError):
            continue
    return True, False


def _setup(candidate, config, scene_state, refit):
    """Bind the same validated inputs used by both Studio entry points."""
    from .automation import bind_agent_captures
    from .authoring import geometry_specs
    from .evidence import import_robot_rig, scene_memo
    from .initialization import measured_geometry
    from .observations import input_images

    project = candidate.project
    state = scene_state or config.get('scene_state_id')
    held = set(candidate.scene.get('reconstruction_state', {}).get('alignment_validation_image_ids', []))
    layouts = config.get('capture_layouts', [])
    initial = {}
    evidence = project.read_evidence(resolve=False)['images']
    independent = _independent_capture_views(config, evidence)
    independent_views = {row['id'] for row in independent}
    if refit:
        refit_ids = config.get('image_ids')
        if refit_ids is None and independent_views:
            refit_ids = [row['id'] for row in evidence if row['id'] not in independent_views]
        selected = set(refit_ids) if refit_ids is not None else None
        if selected is not None and selected & independent_views:
            raise ValueError('Independent evaluation Capture cannot be selected for fitting or comparison')
        images, state, needs = input_images(project, state, image_ids=selected)
    else:
        photo_state = _initial_photo_state(evidence, state)
        # Exclude evaluation groups (including aliases of their RGB) before opening any file.
        usable, unreadable = _usable_initial_images(project, evidence, held | independent_views)
        photos = [r for r in usable if r.get('role') == 'scene_photo' and r.get('scene_state_id') == photo_state]
        groups, excluded = _initial_captures(
            evidence, config.get('initial_capture_id'), photo_state, layouts, held | independent_views)
        rig = config.get('robot_rig')
        path = None
        if rig:
            path = (project.root / (rig['path'] if isinstance(rig, dict) else rig)).resolve()
            if isinstance(rig, dict) and rig.get('sha256') and sha(path) != rig['sha256']:
                raise ValueError('Selected Robot Rig manifest changed')
            import_robot_rig(candidate, path)
        captures, capture_ids, grid = [], [], None
        usable_ids = {row['id'] for row in usable}
        for capture_id, pair in groups.items():
            try:
                if not all(row['id'] in usable_ids for row in pair):
                    raise ValueError('RGB unavailable or shares reserved evidence')
                input_images(project, pair[0]['scene_state_id'], image_ids={row['id'] for row in pair})
                pair_grid = [(row['camera'], row['resolution']) for row in pair]
                if grid is not None and pair_grid != grid:
                    raise ValueError('Shared sensor IDs or image grids changed')
                if set(bind_agent_captures(candidate, pair, path)) != {row['id'] for row in pair}:
                    raise ValueError('Both views must match the sealed Capture and Scene Rig')
            except (ValueError, OSError, KeyError, TypeError) as error:
                excluded[capture_id] = str(error)
                continue
            captures.extend(pair)
            capture_ids.append(capture_id)
            grid = pair_grid
        capture_need = None if captures else (
            'Select a matching Capture layout or record eligible Side/Wrist RGB and measured q')
        bound = {row['id'] for row in [*photos, *captures]}
        appearance = [row for row in usable if row['id'] not in bound and row.get('role') in ('capture', 'scene_photo')]
        if not photos and not captures and not appearance:
            return None, ['No readable Scene image in the supplied creation inputs', *unreadable.values()]
        state = captures[0]['scene_state_id'] if captures else photo_state
        initial = {'phone_reference_ids': [row['id'] for row in photos],
                   'phone_reference_state': photo_state if photos else None,
                   'appearance_ids': [row['id'] for row in appearance], 'unreadable_images': unreadable,
                   'initial_capture_ids': capture_ids, 'excluded_captures': excluded,
                   'initial_capture_need': capture_need}
        images = captures
        if config.get('measurements'):
            measured = geometry_specs(config, candidate.scene)
            candidate.save(measured_geometry(candidate.scene, [
                {'kind': 'mesh', **row} for row in measured
                if row['provenance'] in PROTECTED]))
        explicit = []
        for name, spec in config.get('objects', {}).items():
            if not spec.get('asset_manifest') or spec.get('asset_selection') == 'agent':
                continue
            current = next((obj for obj in candidate.scene['objects'] if obj['id'] == name), None)
            operation = instance_operation(project, spec['asset_manifest'], name,
                                           role=spec.get('role', 'manipulable_object'), user_selected=True)
            if current:
                if current.get('object_asset') == operation['object_asset']:
                    continue
                if current.get('object_asset', {}).get('user_selected'):
                    raise ValueError('Existing user-selected Asset Version differs: ' + name)
                operation['op'] = 'use_object_asset'
            explicit.append(operation)
        if explicit:
            candidate.save(apply(candidate.scene, explicit, project.root))
    training = [row for row in images if row['split'] == 'train' and row['id'] not in held]
    comparison = [row for row in images if row['split'] == 'validation' or row['id'] in held]
    if not training and refit:
        return None, needs or ['Select at least one training Capture']
    if {row['sha256'] for row in training} & {row['sha256'] for row in comparison}:
        raise ValueError('Comparison image also supplied as training input')
    if {row['group_id'] for row in training} & {row['group_id'] for row in comparison}:
        raise ValueError('Comparison and training observations share a group')
    compare_shas = {row['sha256'] for row in comparison}
    references = [row for row in (evidence if refit else usable) if row.get('role') == 'model_reference']
    phone_ids = set(initial.get('phone_reference_ids', ())) | set(initial.get('appearance_ids', ()))
    related = [*training, *comparison, *references, *(row for row in evidence if row['id'] in phone_ids)]
    if {row['sha256'] for row in related} & {row['sha256'] for row in independent} or (
            {row.get('group_id') for row in related if row.get('group_id')}
            & {row.get('group_id') for row in independent if row.get('group_id')}):
        raise ValueError('Independent evaluation evidence overlaps the scene inputs')
    if compare_shas & {row['sha256'] for row in references}:
        raise ValueError('Comparison image also supplied as a Model Reference')
    return {
        **initial, 'refit': refit, 'scene_state': state, 'capture_layouts': layouts,
        'training_ids': [row['id'] for row in training],
        'comparison_ids': [row['id'] for row in comparison],
        'input_image_ids': sorted({row['id'] for row in related}),
        'attachments': [row['path'] for row in training] or ([row['path'] for row in appearance] if not refit else []),
        'render_options': {key: config.get('fitting', {})[key] for key in ('engine', 'renderer', 'camera_quality')
                           if key in config.get('fitting', {})},
        'memo': scene_memo(project),
        'reconstruction_memo': config.get('reconstruction_memo'),
    }, []


def _publish_draft(owner, receipt_path, staged, scene, parent, needs, scores=None):
    receipt = {'scene': staged.relative_to(owner.project.root).as_posix(), 'scene_sha256': sha(staged),
               'parent': parent, 'signature': owner.project.signature(scene), 'needs': list(needs)}
    if scores:
        receipt['scores'] = scores
    # On interruption the reader can finish this replacement from the sealed scene.
    write(receipt_path, receipt)
    owner.save(scene)
    return receipt


def bind_device_joint_calibration(project, seed):
    """Pin the selected device's joint-only correction when creating a Scene."""
    from robot_learning_workbench.robot.effective_profile import (
        DeviceJointAdapter, configuration_mapping, device_profile_path, load_device_profile)
    from robot_learning_workbench.robot.registration import bound_configuration
    import numpy as np

    state = seed.setdefault('reconstruction_state', {})
    state.pop('device_joint_calibration', None)
    model = seed.get('robot_model') or {}
    try:
        configuration = bound_configuration(project.root, project.workspace)
        if not configuration or not device_profile_path(configuration).is_file():
            return None
        record = load_device_profile(device_profile_path(configuration))
        if record['device_id'] != configuration.parent.name:
            raise ValueError('Device effective calibration belongs to a different device')
        urdf = (local_path(project.root, model['path']) if model
                else configuration.parent / read(configuration)['inputs']['robot_model'])
        mapping = model.get('mapping') or configuration_mapping(configuration)
        DeviceJointAdapter(record, urdf, np.eye(4), mapping)
    except (ImportError, OSError, ValueError, KeyError, TypeError) as error:
        return str(error)
    state['device_joint_calibration'] = record
    return None


def run_workspace(project, *, candidate, config, scene_state, refit_only):
    from scene_contract.naming import numbered_path

    from .automation import compare_fitting_scores, fitting_scores, retain_fitting
    from .candidate import Candidate
    from .object_assets import list_object_assets
    from .validation import alignment_metrics
    from .visual_evidence import record

    root = project.root / 'scratch/agent' / candidate
    owner = (Candidate(project, candidate) if (root / 'candidate.json').exists()
             else Candidate.create(project, candidate, pending_capture_selection=True))
    owner.require_open()
    project.control('resume')
    session = root / 'workspace'
    work = session / 'work'
    state_path = session / 'run.json'
    report_path = root / 'reconstruction.json'
    report = {'candidate': candidate, 'pipeline': 'codex-workspace/1', 'stages': {}, 'needs': [],
              'physical_verified': False, 'export_status': 'NOT_RUN'}
    previous = read(state_path) if state_path.is_file() else {}
    config = dict(config)
    recover_from_files = config.pop('_recover_codex_from_files', False)
    input_config = {key: item for key, item in config.items()
                    if key not in ('max_modeling_calls', 'modeling_timeout_s')}
    validator = digest({name: sha(Path(__file__).with_name(name)) for name in (
        'agent_workspace.py', 'authoring.py', 'validation.py', 'scene.py', 'editing.py', 'object_assets.py')})
    commit = session / 'validated.json'
    draft_receipt = session / 'draft.json'
    try:
        if not previous:
            write(root / 'reconstruction-config.yaml', {**config, 'agent_real2sim': True})
            write(report_path, {**report, 'status': 'RUNNING',
                                'resume': {'candidate': candidate, 'available': True}})
            project.update(status='RUNNING', stage='AGENT_INPUTS', candidate=candidate,
                           codex_calls=0, review_calls=0, task='Freeze Scene experiment inputs')
            context, needs = _setup(owner, config, scene_state, refit_only)
            if context is None:
                report.update(status='NEEDS_MORE_DATA', needs=needs)
                return report
            seed = owner.scene
            seed.setdefault('reconstruction_state', {})['input_image_ids'] = context['input_image_ids']
            if context.get('appearance_ids'):
                seed['reconstruction_state']['appearance_ids'] = context['appearance_ids']
            if not refit_only:
                if issue := bind_device_joint_calibration(project, seed):
                    context['device_joint_calibration_issue'] = issue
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
            source_guide = Path(__file__).resolve().parents[2] / 'agent/WORKSPACE.md'
            if not source_guide.is_file():
                from sysconfig import get_path
                source_guide = Path(get_path('data')) / 'share/real2sim_builder/agent/WORKSPACE.md'
            shutil.copyfile(source_guide, work / 'inputs/AGENTS.md')
            previous = {'context': context, 'catalogue': catalogue, 'seed_signature': seed_signature,
                        'source_revision': owner.info['source_revision'],
                        'inputs': _workspace_files(work / 'inputs'), 'attempts': 0,
                        'config': digest(input_config)}
            write(state_path, previous)
        if previous['source_revision'] != owner.info['source_revision'] or previous['config'] != digest(input_config):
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
            if not commit.exists() and current == checkpoint['parent'] and current != checkpoint['signature']:
                # The receipt was published just before the atomic Candidate replacement.
                staged = local_path(project.root, checkpoint['scene'])
                if sha(staged) != checkpoint['scene_sha256'] or project.signature(read(staged)) != checkpoint['signature']:
                    raise ValueError('Draft checkpoint changed')
                owner.save(read(staged))
                current = checkpoint['signature']
        if commit.is_file():
            saved = read(commit)
            if saved.get('validator') != validator:
                raise ValueError('Validation code changed; the saved Scene remains available for review in a new Candidate')
            if project.signature(owner.scene) == saved['signature']:
                report.update(saved['report'])
                return report
            if current not in (previous['seed_signature'], (checkpoint or {}).get('signature')):
                raise ValueError('Candidate changed after workspace validation')
            # Validation is durable. An interrupted publication can replay it.
            sealed = local_path(project.root, saved['scene'])
            if sha(sealed) != saved['scene_sha256']:
                raise ValueError('Validated Scene receipt changed')
            owner.save(read(sealed))
            report.update(saved['report'])
            return report
        if current != (checkpoint['signature'] if checkpoint else previous['seed_signature']):
            raise ValueError('Candidate changed during its autonomous session')
        # Older sessions cleared the pending pointer on needs_data. Replay only
        # the exact archived submission that still matches the working file.
        if (not refit_only and not checkpoint and not previous.get('submission') and
                previous.get('last_attempt') and read(report_path).get('status') == 'NEEDS_MORE_DATA'):
            archived = session / 'attempts' / identifier(previous['last_attempt']) / 'submission.json'
            if (archived.is_file() and (work / 'submission.json').is_file() and
                    sha(archived) == sha(owned_file(work, 'submission.json'))):
                previous.update(submission=sha(archived), submitted_by=previous['last_attempt'])
                write(state_path, previous)
        reviewed = set()
        # A terminated Studio may leave an atomically written submission before it
        # could collect the turn. Offer these untrusted bytes to normal validation.
        live_file = work / 'submission.json'
        if not refit_only and previous.get('turn_pending') and not previous.get('submission') and live_file.is_file():
            actual = sha(owned_file(work, 'submission.json'))
            if actual != previous.get('turn_input_sha'):
                try:
                    orphan = read(live_file)
                except (ValueError, OSError):
                    orphan = None
                if isinstance(orphan, dict) and isinstance(orphan.get('scene'), dict):
                    previous.update(submission=actual, submitted_by=previous['last_attempt'])
                    shutil.copyfile(live_file, session / 'attempts' / identifier(previous['last_attempt']) / 'submission.json')
        before = None
        session_error = None
        while True:
            if not previous.get('submission'):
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
                        'files': [path for path in _workspace_files(work)
                                  if not path.startswith(('inputs/', 'preview/'))],
                        'latest_feedback': 'feedback.json', 'agent_notes': 'WORKLOG.md',
                    })
                recovery = {'recover_from_files': True} if recover_from_files else {}
                try:
                    _execute_session(owner, work, attempt, None, continuation=previous['attempts'] > 1, **recovery)
                except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
                    if (refit_only or not live_file.is_file()
                            or sha(owned_file(work, 'submission.json')) == previous.get('turn_input_sha')):
                        raise
                    try:
                        interrupted_bundle = read(live_file)
                    except (ValueError, OSError):
                        raise error
                    if not isinstance(interrupted_bundle, dict) or not interrupted_bundle.get('scene'):
                        raise
                    session_error = error
                recover_from_files = False
                if not (work / 'submission.json').is_file():
                    raise ValueError('Codex finished without a Scene submission; see the recorded Agent response')
                submission = owned_file(work, 'submission.json')
                previous['submission'] = sha(submission)
                previous['turn_pending'] = False
                previous['submitted_by'] = attempt.name
                shutil.copyfile(submission, attempt / 'submission.json')
                write(state_path, previous)
            submission = owned_file(work, 'submission.json')
            if sha(submission) != previous['submission']:
                raise ValueError('Completed Scene submission was changed')
            outputs = {key: val for key, val in _workspace_files(work).items()
                       if not key.startswith(('inputs/', 'preview/'))}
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
            proposal_key = digest([bundle.get('scene'), bundle.get('assets'), asset_files, decision])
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
                return report
            reviewed.add(proposal_key)
            context = previous['context']
            project.update(status='RUNNING', stage='WORKSPACE_VALIDATION', candidate=candidate,
                           task='Verify Scene, Asset Versions and original Native observations')
            validation_folder = numbered_path(session / 'validations', 'review')
            validation_folder.mkdir(parents=True)
            write(validation_folder / 'submission.json', bundle)
            metrics = None
            report.pop('selection', None)
            try:
                if not (bundle.get('scene') or {}).get('objects'):
                    raise ValueError('Create the visible objects and propose a Scene using the supplied RGB; record estimates in needs')
                draft, needs, assets = compile_scene(project, seed, submission, previous['catalogue'], context['memo'],
                                                     draft=not refit_only)
                if not any(remodelable(draft, obj) and obj['visual']['type'] != 'unknown' for obj in draft['objects']):
                    raise ValueError('Submit usable visual geometry for at least one environment object')
                report['needs'] = needs
                report['asset_versions'] = assets
                receipts_path = root / 'modeling/results.json'
                receipts = read(receipts_path) if receipts_path.is_file() else {}
                receipts.setdefault('history', [])
                receipts['history'].extend(row for row in assets if row not in receipts['history'])
                owner.check_scope(draft, modeling_results=receipts)
                if not refit_only:
                    report['initial_inputs'] = {key: context[key] for key in (
                        'phone_reference_ids', 'phone_reference_state', 'initial_capture_ids', 'appearance_ids',
                        'unreadable_images', 'excluded_captures') if key in context}
                    # Publish a reopenable Scene before any Camera binding, render or quality gate.
                    prior = owner.scene
                    preserve(prior, draft)
                    if checkpoint:
                        visible = {o['id'] for o in draft['objects'] if o['visual']['type'] != 'unknown'}
                        lost = {o['id'] for o in prior['objects'] if o['visual']['type'] != 'unknown'} - visible
                        if lost:
                            raise ValueError('Keep previously modeled objects: ' + ', '.join(sorted(lost)))
                    staged = validation_folder / 'draft.json'
                    write(staged, draft)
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
                report['needs'] = [*needs, *missing]
                if context.get('initial_capture_need'):
                    report['needs'].append(context['initial_capture_need'])
                    if decision in ('needs_data', 'checkpoint') or (decision != 'finish' and any(x.startswith('Object ') for x in needs)):
                        raise ValueError('Review the current draft using the available images; refine it or finish with the remaining uncertainties.')
                    report.update(status='PARTIAL_DRAFT', workspace=str(work))
                    previous.pop('submission', None)
                    previous.pop('submitted_by', None)
                    write(state_path, previous)
                    return report
                validate(draft, project.root, complete=True)
                options = {**context['render_options'], 'silhouette_diagnostics': True, 'native_timeout_s': None, 'partial_views': True}
                comparison = validation_folder / 'comparison'
                metrics = alignment_metrics(project, draft, comparison, options)
                metrics['validation_guards_selection'] = bool(context['comparison_ids'])
                rendered = {row['image_id'] for row in metrics['images']}
                required = set(context['training_ids']) | set(context['comparison_ids'])
                report['stages']['native_comparison'] = {
                    'views': len(rendered), 'requested': len(required), 'review': validation_folder.name}
                report['needs'] += metrics.get('needs', [])
                issues = []
                if required - rendered:
                    issues.append('Missing Native observation views: ' + ', '.join(sorted(required - rendered)))
                issues.extend(view_coverage_issues(metrics['images'], {
                    row['id']: row.get('observed_objects') or [] for row in project.read_evidence(resolve=False)['images']}))
                if refit_only and not issues:
                    if before is None:
                        baseline, _ = bind_observations(project, seed, context)
                        baseline_folder = root / 'fitting/baseline'
                        saved_baseline = baseline_folder / 'metrics.json'
                        before = read(saved_baseline) if saved_baseline.is_file() else {}
                        if (before.get('input_signature') != project.signature(baseline)
                                or before.get('validator') != validator):
                            before = alignment_metrics(project, baseline, baseline_folder, options)
                            before['validator'] = validator
                            write(saved_baseline, before)
                        before['validation_guards_selection'] = metrics['validation_guards_selection']
                    report['selection'] = compare_fitting_scores(fitting_scores(metrics), fitting_scores(before))
                    if report['selection']['status'] != 'IMPROVED':
                        issues.append(report['selection']['reason'])
                    elif decision == 'needs_data':
                        issues.append('Inspect the remaining uncertainty and submit the refinement for selection when ready.')
                scores = fitting_scores(metrics)
                if not scores:
                    issues.append('No comparable Native observation')
                if not refit_only and scores and not issues:
                    prior_scores = checkpoint.get('scores')
                    if prior_scores:
                        report['selection'] = compare_fitting_scores(scores, prior_scores)
                        if report['selection']['status'] not in ('IMPROVED', 'NO_CHANGE'):
                            issues.append(report['selection']['reason'])
                    if not issues:
                        checkpoint = _publish_draft(owner, draft_receipt, staged, read(staged), current,
                                                    report['needs'], scores)
                        current = checkpoint['signature']
                        report['saved_draft'] = checkpoint['scene']
                if decision == 'checkpoint':
                    issues.append('Continue improving the saved trial using its Native comparison.')
                if not refit_only and (any(x.startswith(('Object ', 'Camera ', 'Proposed constraints')) for x in needs)
                                       or decision == 'needs_data'):
                    issues.append('Inspect the Builder feedback and refine the saved Scene or finish with remaining uncertainty.')
                if issues:
                    raise ValueError(' | '.join(issues))
            except InterruptedError:
                raise
            except (ValueError, KeyError, TypeError, RuntimeError, OSError, ImportError, subprocess.SubprocessError) as error:
                if session_error:
                    raise session_error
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
                finish_partial = (not refit_only and checkpoint and decision == 'finish'
                                  and previous.get('reviews', 0) > 0 and (validation_folder / 'draft.json').is_file())
                previous.pop('submission', None)
                previous.pop('submitted_by', None)
                previous['reviews'] = previous.get('reviews', 0) + 1
                write(state_path, previous)
                if finish_partial:
                    report['status'] = 'PARTIAL_DRAFT'
                    return report
                continue
            break
        final = root / 'fitting/final'
        shutil.copytree(comparison, final, dirs_exist_ok=True)
        comparison = final
        project.checkpoint()
        # The Agent workspace is untrusted. Record output hashes but never
        # execute submitted scripts on the host during publication.
        previous['outputs'] = outputs
        write(state_path, previous)
        write(receipts_path, receipts)
        write(root / 'metrics.json', metrics)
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
        write(commit, {'scene': staged.relative_to(project.root).as_posix(),
                       'scene_sha256': sha(staged), 'signature': project.signature(draft), 'report': report,
                       'validator': validator})
        owner.save(draft)
        images = [comparison / 'previews' / name / 'side_by_side.png' for name in sorted(rendered)]
        record(owner, '03_first_scene', 'COMPLETE', images=images, files=[root / 'metrics.json'],
               summary='Native comparisons of the validated Agent Scene')
        return report
    except InterruptedError:
        report.update(status='STOPPED')
        return report
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as error:
        code = 'TIMEOUT' if isinstance(error, TimeoutError) else getattr(error, 'code', None)
        report.update(status='PAUSED' if code == 'USAGE_LIMIT' else 'FAILED', error=str(error),
                      error_code=code, workspace=str(work))
        if previous.get('submission') and not (session / 'validated.json').is_file():
            previous.pop('submission')
            previous.pop('submitted_by', None)
            write(state_path, previous)
            write(work / 'feedback.json', {'error': str(error)})
        return report
    finally:
        report.setdefault('modeling_calls', previous.get('attempts', 0))
        report.setdefault('review_calls', previous.get('reviews', 0))
        report['resume'] = {'candidate': candidate, 'available': True}
        if previous.get('last_attempt'):
            latest_runtime = session / 'attempts' / identifier(previous['last_attempt']) / 'runtime.json'
            if latest_runtime.is_file():
                runtime = read(latest_runtime)
                report['codex_session'] = {key: runtime[key] for key in (
                    'session_mode', 'session_fallback_reason', 'thread_id', 'previous_thread_id') if key in runtime}
        if report.get('saved_draft'):
            report['scene_saved'] = True
        if report.get('status') == 'DRAFT_READY':
            receipt = read(commit)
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
                    write(commit, receipt)
            if best:
                report['selected_checkpoint'] = str(best)
        write(report_path, report)
        status = report.get('status', 'FAILED')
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
