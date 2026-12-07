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

from .editing import PROTECTED, apply, preserve, primitive_trial, remodelable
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
        elif (dimensions is None and obj['dimensions'].get('provenance') == 'estimated'
              and obj['dimensions'].get('value') and obj['dimensions'].get('evidence')):
            dimensions = obj['dimensions']
        generation = 'review_' + digest([name, closure, dimensions, sha(blend) if blend else None])
        record = register_object_asset(project, source, asset_id=identifier(spec.get('asset_id', name)),
                                       dimensions=dimensions, blend=blend, generation_id=generation,
                                       require_collision=not draft)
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


def compile_scene(project, seed, submission, catalogue, memo, *, draft=False, previous_draft=None):
    """Use the existing Scene data model without prescribing how it was made."""
    bundle = read(submission)
    if not isinstance(bundle, dict) or set(bundle) - {'scene', 'assets', 'needs', 'decision', 'landmarks',
                                                    'remove_objects', 'side_lock', 'wrist_lock'}:
        raise ValueError('Unexpected Scene submission fields')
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
    apply_device_side_intrinsics(scene)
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
            if old is None:
                physics = obj.setdefault('physics', {})
                for field in ('mass_kg', 'friction'):
                    physics.setdefault(field, value(None))
            _protect_provenance(old, obj, name)
            if old == obj and spec is None:
                built.append(obj)
                continue
            if old is None and spec is None and not primitive_trial(obj):
                raise ValueError('New objects need a registered asset or a draft primitive with matching or unresolved Collision')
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
                if discrepancy := operation['dimension_record'].get('estimate_discrepancy'):
                    needs.append(f'Object {name}: {discrepancy["warning"]}')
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
    removals = check_trial_removals(seed, previous_draft, {obj['id'] for obj in built}, bundle.get('remove_objects', {}))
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
    needs.extend(f'Trial removal {name}: {reason}' for name, reason in removals.items())
    return scene, needs, receipts


def check_trial_removals(seed, prior, proposed, removals):
    if not isinstance(removals, dict) or any(not isinstance(reason, str) or not reason.strip()
                                            for reason in removals.values()):
        raise ValueError('Remove each temporary object with an explicit reason')
    if prior is None:
        # Local previews always start from the frozen seed. The host checks the
        # claimed removal against its saved draft before publishing.
        if removals.keys() & ({obj['id'] for obj in seed['objects']} | proposed):
            raise ValueError('Only prior temporary instances can be removed')
        return removals
    original = {obj['id'] for obj in seed['objects']}
    temporary = {obj['id']:obj for obj in prior['objects'] if obj['id'] not in original}
    missing = temporary.keys() - proposed
    if missing != removals.keys():
        raise ValueError('List omitted temporary instances and their reasons in remove_objects')
    from .scene import support_relations
    support = support_relations(prior)
    confirmed = {name for name, row in support.items() if row['status'] == 'CONFIRMED'} | {
        row['support'] for row in support.values() if row['status'] == 'CONFIRMED'}
    workflow = prior.get('workflow', {})
    task_objects = {workflow.get('support_surface'), workflow.get('reset', {}).get('support_object')}
    task_objects.update(workflow.get('object_physics', {}))
    task_objects.update(workflow.get('roles', {}))
    task_objects.update(task.get(key) for task in workflow.get('tasks', []) for key in ('pick', 'place'))
    for name, obj in temporary.items():
        if name not in missing:
            continue
        if (not remodelable(prior, obj) or obj.get('object_asset', {}).get('user_selected')
                or name in confirmed or name in task_objects):
            raise ValueError('Cannot remove a protected or task-referenced instance: ' + name)
        preserve(obj, None, name)
    return removals


def bind_trial_landmarks(project, scene, context, proposals, *, prior=None):
    """Bind Agent correspondences to original training pixels and a fixed geometry basis."""
    import numpy as np
    from .observations import landmark_geometry_digest, landmark_in_scope, source_record_digest

    if not isinstance(proposals, list):
        raise ValueError('landmarks must be a list of training correspondences')
    layer = copy.deepcopy((prior or scene).get('derived_observations', {}))
    if not proposals:
        if layer:
            scene['derived_observations'] = layer
        return
    images = {row['id']:row for row in project.read_evidence(image_ids=set(context['training_ids']))['images']}
    objects = {obj['id']:obj for obj in scene['objects']}
    points = layer.setdefault('landmarks', [])
    sources = layer.setdefault('sources', [])
    for proposal in proposals:
        if not isinstance(proposal, dict) or proposal.keys() - {
            'image_id', 'source_image_sha256', 'uv_px', 'point_m', 'object_id', 'frame', 'description', 'sigma_px'
        }:
            raise ValueError('Unexpected landmark fields')
        name = proposal.get('image_id')
        image = images.get(name)
        binding = scene['view_registrations'].get(name)
        if not image or image.get('split') != 'train' or not binding:
            raise ValueError('Landmark requires a registered training image')
        if (image['sha256'] != proposal.get('source_image_sha256')
                or sha(local_path(project.root, image['path'])) != image['sha256']):
            raise ValueError('Landmark source RGB SHA differs')
        reason = proposal.get('description')
        uv, point = (np.asarray(proposal.get(key), float) for key in ('uv_px', 'point_m'))
        sigma = float(proposal.get('sigma_px', 3))
        if (not isinstance(reason, str) or not reason.strip() or uv.shape != (2,) or not np.isfinite(uv).all()
                or np.any(uv < 0) or np.any(uv >= image['resolution']) or point.shape != (3,)
                or not np.isfinite(point).all() or not np.isfinite(sigma) or sigma <= 0):
            raise ValueError('Landmark needs original-grid pixels, finite local coordinates and an evidence description')
        row = {'observation':name, 'camera':image['camera'], 'split':'train', 'provenance':'derived',
               'source_image_sha256':image['sha256'], 'uv':uv.tolist(), 'point_m':point.tolist(),
               'geometry_basis':'agent_visual_model', 'evidence':[reason], 'sigma_px':sigma,
               'weight':1., 'physical_verified':False}
        if 'object_id' in proposal and 'frame' not in proposal:
            obj = objects.get(proposal['object_id'])
            if not obj or obj['dimensions']['value'] is None or obj['pose']['value'] is None or obj['visual']['type'] == 'unknown':
                raise ValueError('Landmark requires an existing, placed Object model')
            row.update(object=obj['id'], geometry_sha256=landmark_geometry_digest(obj))
        elif 'object_id' not in proposal and proposal.get('frame') in scene['frames']:
            row['frame'] = proposal['frame']
        else:
            raise ValueError('Landmark requires one Object or one local frame')
        if not landmark_in_scope(scene, {**image, 'comparison_scope':binding['comparison_scope']}, row):
            raise ValueError('Landmark is outside the observation layout scope')
        source = {'image_id':name, 'scene_state_id':image['scene_state_id'], 'source_image_sha256':image['sha256'],
                  'image_record_sha256':source_record_digest(image)}
        if source not in sources:
            sources.append(source)
        identity = ('observation', 'object', 'frame', 'point_m', 'geometry_sha256')
        old = next((item for item in points if all(item.get(key) == row.get(key) for key in identity)), None)
        if old is not None and old['uv'] != row['uv']:
            raise ValueError('Existing landmark correspondence is immutable')
        if old is None:
            points.append(row)
    scene['derived_observations'] = layer


def bind_observations(project, scene, context, *, training_only=False):
    from .authoring import bind_scene_views
    from .observations import alignment_observation, camera_type, rechecked_blur_images, view_quality_reasons
    from .scene import camera_is_mounted

    scene = copy.deepcopy(scene)
    scene['view_registrations'] = {}
    selected = set(context['training_ids'])
    if not training_only:
        selected.update(context['comparison_ids'])
    cameras = {camera['id']: camera for camera in scene['cameras']}
    needs = []
    images = project.read_evidence(image_ids=selected, raw_image_ids=context.get('fresh_render_image_ids', ()))['images']
    rechecked = rechecked_blur_images(project, images)
    for image in images:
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
        reasons = view_quality_reasons(image, rechecked=rechecked)
        if reasons:
            needs.append(image['id'] + ': ' + ', '.join(reasons))
            continue
        if not context['refit']:
            if kind == 'external':
                camera['purpose'] = 'inspection'
            else:
                camera['camera_type'] = kind
        try:
            bind_scene_views(scene, [image], context['scene_state'], context['capture_layouts'], rechecked=rechecked)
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
    """Explain missing objects and close-up views in Native comparisons."""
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
        width, height = row['resolution']
        if not any(counts.values()) or max(counts.values()) == width * height:
            needs.append(name + ': full Scene view is empty or entirely occluded by one surface')
    return needs


def _freeze_capture_sessions(project, trial, sessions, images, freeze):
    """Copy the sealed validation dependencies for whole, authorized snapshots."""
    from .capture import snapshot_metadata

    allowed = {}
    for image in images:
        if image.get('capture_manifest') and image.get('snapshot_id'):
            snapshots = allowed.setdefault(image['capture_manifest'], {})
            snapshots.setdefault(image['snapshot_id'], set()).add(image['path'])

    frozen = []
    for session in sessions:
        relative = session['path']
        if relative not in allowed:
            continue
        source = local_path(project.root, relative)
        manifest = read(source)
        if sha(source) != session['sha256']:
            raise ValueError('Capture manifest SHA changed: ' + relative)
        if manifest.get('schema') != 'real2sim.snapshot/1':
            continue

        selected = []
        for entry in manifest['snapshots']:
            paths = allowed[relative].get(entry['id'])
            if not paths:
                continue
            folder = local_path(source.parent, entry['path'])
            metadata = snapshot_metadata(folder)
            raw_paths = {local_path(folder, row['path']).relative_to(project.root).as_posix()
                         for row in metadata['images']}
            if not raw_paths.issubset(paths):
                continue
            freeze((folder / 'COMPLETE').relative_to(project.root).as_posix())
            freeze((folder / 'metadata.json').relative_to(project.root).as_posix(), entry['metadata_sha256'])
            for name, expected in metadata['files'].items():
                member = local_path(folder, name).relative_to(project.root).as_posix()
                freeze(member, expected)
            selected.append(entry)

        if not selected:
            continue
        freeze((source.parent / 'COMPLETE').relative_to(project.root).as_posix())
        for name, expected in manifest['files'].items():
            member = local_path(source.parent, name).relative_to(project.root).as_posix()
            freeze(member, expected)
        if len(selected) == len(manifest['snapshots']):
            freeze(relative, session['sha256'])
        else:
            # A shared manifest can contain held-out IDs and file hashes.
            # The Preview index pins a projection of the authorized members.
            write(trial / relative, {**manifest, 'snapshots': selected})
        frozen.append({'id': session['id'], 'schema': manifest['schema'], 'path': relative,
                       'sha256': sha(trial / relative)})
    return frozen


def freeze_inputs(project, seed, context, workspace, catalogue):
    """Copy verified bytes into a portable, read-only input Project for trials."""
    from mimetypes import guess_type
    from .export import verify_native_closure
    from .object_assets import list_object_assets

    inputs = workspace / 'inputs'
    trial = inputs / 'scenes' / 'experiment'
    copied = {}
    from .evidence import sdk_reference_image
    registered = project.read_evidence(resolve=False)
    registered['images'] = [sdk_reference_image(row) for row in registered['images']]
    reserved = set(context.get('reserved_reference_ids', ())) | set(context.get('comparison_ids', ()))
    private = [row for row in registered['images'] if row.get('id') in reserved or row.get('split') == 'validation']
    private_rgb = {row['sha256'] for row in private if row.get('sha256')}
    private_groups = {row['group_id'] for row in private if row.get('group_id')}
    private.extend(row for row in registered['images'] if row.get('sha256') in private_rgb
                   or row.get('group_id') in private_groups)
    private_paths = {row[key] for row in private for key in ('path', 'original_path', 'source_video') if row.get(key)}
    private_shas = {row[key] for row in private for key in ('sha256', 'source_video_sha256') if row.get(key)}

    def freeze(relative, expected=None):
        source = local_path(project.root, relative)
        actual = sha(source)
        if relative in private_paths or actual in private_shas:
            raise ValueError('Reference overlaps reserved imagery')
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
    if capture_sessions := _freeze_capture_sessions(project, trial, registered.get('capture_sessions', []),
                                                    (row for row in images if row['id'] in training), freeze):
        subset['capture_sessions'] = capture_sessions
    optional_issues = []
    for kind in ('documents', 'robot_inputs', 'videos'):
        for row in registered.get(kind, []):
            if row.get('split', 'train') != 'train' or row.get('role') == 'unbound_sdk_camera_observation':
                continue
            relative = row['path']
            try:
                source = local_path(project.root, relative)
                if not source.is_relative_to(project.root / 'input'):
                    raise ValueError('Optional references must be registered Project inputs')
                if relative in private_paths or (row.get('sha256') or sha(source)) in private_shas:
                    continue
                if source.suffix.lower() in ('.urdf', '.obj', '.usd', '.usda', '.usdc', '.mjcf', '.xml'):
                    closure = verify_native_closure(project.root, source)
                    if any(os.path.relpath(path, project.root) in private_paths or sha(path) in private_shas
                           for path in closure):
                        continue
                    freeze_native(row)
                else:
                    freeze(relative, row.get('sha256'))
            except (ValueError, OSError, RuntimeError) as error:
                optional_issues.append(f'{Path(relative).name}: {error}')
                continue
            record = {**row, 'sha256':copied[relative], 'source':row.get('source') or relative,
                      'file_type':source.suffix.lower().lstrip('.'),
                      'media_type':guess_type(relative)[0] or 'application/octet-stream'}
            if kind == 'videos':
                frame_ids = []
                for frame in registered['images']:
                    if not (frame.get('source_video') == relative or frame.get('source_video_sha256') == copied[relative]):
                        continue
                    if frame.get('id') in reserved or frame.get('split', 'train') != 'train':
                        continue
                    try:
                        freeze(frame['path'], frame['sha256'])
                    except (ValueError, OSError) as error:
                        optional_issues.append(f'{Path(frame["path"]).name}: {error}')
                        continue
                    frame_ids.append(frame['id'])
                    if all(image['id'] != frame['id'] for image in images):
                        images.append({k:frame[k] for k in ('id','path','sha256','resolution','camera','split',
                                       'scene_state_id','timestamp','video_frame_index') if k in frame}
                                      | {'role':'scene_video_frame', 'source_video':relative})
                record['frame_ids'] = frame_ids
            subset.setdefault(kind, []).append(record)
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
    exposed = {key:item for key,item in context.items() if key != 'reserved_reference_ids'}
    write(inputs / 'context.json', {**exposed, 'comparison_ids': [], 'reference_issues':optional_issues,
          'input_image_ids': [row['id'] for row in images], 'catalogue': catalogue,
          'references': {kind:subset.get(kind, []) for kind in ('documents','robot_inputs','videos')}})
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


def _workspace_files(folder, *, exclude_dirs=()):
    result = {}
    for root, dirs, files in os.walk(folder, followlinks=False):
        root = Path(root)
        # A directory symlink was rejected by the original ownership check,
        # including when its name happens to match an excluded root directory.
        for name in dirs:
            path = root / name
            if path.is_symlink():
                owned_file(folder, path.relative_to(folder).as_posix())
        if root == folder and exclude_dirs:
            dirs[:] = [name for name in dirs if name not in exclude_dirs]
        for name in files:
            key = (root/name).relative_to(folder).as_posix()
            result[key] = sha(owned_file(folder, key))
    return result


def _initial_captures(images, requested, layout, layouts, held, *, project=None):
    from .observations import camera_type, rechecked_blur_images, view_quality_reasons

    groups, eligible, excluded = {}, {}, {}
    rechecked = rechecked_blur_images(project, [
        row for row in images if row.get('split') == 'train' and row['id'] not in held
        and not (row.get('runtime_baseline') or row.get('runtime_baseline_ref'))
    ]) if project is not None else set()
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
        elif any(row.get('q_measured') is None or view_quality_reasons(row, rechecked=rechecked) for row in rows):
            reason = 'Missing measured q or Capture quality: ' + ', '.join(sorted({
                issue for row in rows for issue in view_quality_reasons(row, rechecked=rechecked)}))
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

    registered = project.read_evidence(resolve=False, live_only=True)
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
        _initial_photo_state(evidence, config.get('scene_state_id')), config.get('capture_layouts', []), reserved, project=project)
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
    from .evidence import import_robot_rig, scene_memo, sdk_reference_image
    from .initialization import measured_geometry
    from .observations import input_images

    project = candidate.project
    state = scene_state or config.get('scene_state_id')
    held = set(candidate.scene.get('reconstruction_state', {}).get('alignment_validation_image_ids', []))
    layouts = config.get('capture_layouts', [])
    initial = {}
    evidence = [row for item in project.read_evidence(resolve=False)['images']
                if (row := sdk_reference_image(item)).get('id')]
    independent = _independent_capture_views(config, evidence)
    if independent:
        from .reconstruction import _independent_inputs
        identities = [{**row, 'split':'validation', 'eligible':True} for row in independent]
        if not _independent_inputs(project, identities):
            raise ValueError('Independent evaluation Capture has already been used or lacks a stable identity')
    independent_views = {row['id'] for row in independent}
    if refit:
        refit_ids = config.get('image_ids')
        if refit_ids is None and independent_views:
            refit_ids = [row['id'] for row in evidence if row['id'] not in independent_views]
        selected = set(refit_ids) if refit_ids is not None else None
        if selected is not None and selected & independent_views:
            raise ValueError('Independent evaluation Capture cannot be selected for fitting or comparison')
        images, state, needs = input_images(project, state, image_ids=selected,
                                            raw_image_ids=config.get('fresh_render_image_ids', ()))
    else:
        photo_state = _initial_photo_state(evidence, state)
        # Exclude evaluation groups (including aliases of their RGB) before opening any file.
        usable, unreadable = _usable_initial_images(project, evidence, held | independent_views)
        photos = [r for r in usable if r.get('role') == 'scene_photo' and r.get('scene_state_id') == photo_state]
        groups, excluded = _initial_captures(
            evidence, config.get('initial_capture_id'), photo_state, layouts, held | independent_views, project=project)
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
        appearance = [row for row in usable if row['id'] not in bound
                      and row.get('role') in ('capture', 'scene_photo', 'scene_video_frame', 'sdk_reference')]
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
        'fresh_render_image_ids': list(config.get('fresh_render_image_ids', ())),
        'reserved_reference_ids': sorted(held | independent_views),
        'input_image_ids': sorted({row['id'] for row in related}),
        'attachments': [row['path'] for row in training] or ([row['path'] for row in appearance] if not refit else []),
        'render_options': {key: config.get('fitting', {})[key] for key in ('engine', 'renderer', 'camera_quality')
                           if key in config.get('fitting', {})},
        'memo': scene_memo(project),
        'reconstruction_memo': config.get('reconstruction_memo'),
    }, []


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
    from .automation import FITTING_SCORE_BASIS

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


def apply_device_side_intrinsics(scene):
    """Apply approved device optics to a newly proposed or estimated Side camera."""
    record = scene.get('reconstruction_state', {}).get('device_joint_calibration', {})
    optics = record.get('side_camera')
    camera = next((row for row in scene['cameras'] if row['id'] == 'side'), None)
    if not optics or camera is None:
        return
    if (camera.get('calibration_quality', {}).get('state') == 'CALIBRATED'
            or any(camera[key]['provenance'] in PROTECTED for key in ('K', 'distortion'))):
        return
    evidence = [f"Device {record['device_id']} approved lens profile {record['profile_name']}",
                'Profile SHA-256 ' + digest(record)]
    camera.update(resolution=list(optics['resolution']),
                  K=value(copy.deepcopy(optics['K']), 'calibrated', evidence),
                  distortion=value(list(optics['distortion']), 'calibrated', evidence))
    for key in ('original_K', 'original_distortion'):
        camera.pop(key, None)


def _seed_with_alignment_locks(seed, locks):
    if not locks:
        return seed
    locked = copy.deepcopy(seed)
    locked['frames']['robot_base'] = copy.deepcopy(locks['base'])
    locked['cameras'] = [camera for camera in locked['cameras']
                         if camera['id'] not in ('side', 'wrist') or camera['id'] not in locks]
    locked['cameras'].extend(copy.deepcopy(locks[name]) for name in ('side', 'wrist') if name in locks)
    return locked


def _inherited_alignment_locks(scene):
    """Bind existing, usable camera definitions to the immutable Refit source."""
    from .scene import camera_is_mounted, frame_world, world_pose
    import numpy as np

    if not scene.get('robot_model') or 'robot_base' not in scene['frames']:
        return None
    cameras = {camera['id']: camera for camera in scene['cameras']}
    side, wrist = cameras.get('side'), cameras.get('wrist')
    if not all(camera and all(camera[key]['value'] is not None for key in ('K', 'distortion', 'pose'))
               for camera in (side, wrist)):
        return None
    if scene['frames']['robot_base']['transform']['value'] is None:
        return None
    if not camera_is_mounted(scene, wrist['frame']):
        return None
    optical = scene.get('robot_rig', {}).get('optical_frame')
    if optical and wrist['frame'] != 'robot_link_' + optical:
        return None
    frame = side['frame']
    while frame is not None:
        if frame == 'robot_base' or frame.startswith('robot_link_'):
            return None
        frame = scene['frames'][frame]['parent']
    definitions = {'base': scene['frames']['robot_base'], 'side': side, 'wrist': wrist,
                   'T_world_base': frame_world(scene, 'robot_base').tolist(),
                   'T_world_side': world_pose(scene, side).tolist()}
    saved = scene.get('reconstruction_state', {}).get('alignment_locks', {})
    if all(key in saved for key in definitions):
        if (any(saved[key] != definitions[key] for key in ('base', 'side', 'wrist'))
                or any(not np.allclose(saved[key], definitions[key], atol=1e-9, rtol=0)
                       for key in ('T_world_base', 'T_world_side'))):
            raise ValueError('Source camera locks differ from its Scene definitions')
        return copy.deepcopy(saved)
    return copy.deepcopy(definitions)


def _alignment_gate(project, seed, prior, draft, bundle, context, folder):
    """Advance calibration checkpoints before the environment enters comparison."""
    from .calibration.side_lock import align_side, robot_view
    from .scene import camera_is_mounted, frame_world, world_pose
    from .observations import camera_type, rechecked_blur_images, view_quality_reasons
    from .validation import alignment_metrics
    import numpy as np

    state = copy.deepcopy(prior.get('reconstruction_state', {}).get('alignment_locks', {}))
    cameras = {row['id']: row for row in draft['cameras']}
    if 'side' in state:
        if (draft['frames'].get('robot_base') != state['base'] or cameras.get('side') != state['side']
                or not np.allclose(frame_world(draft, 'robot_base'), state['T_world_base'], atol=1e-9, rtol=0)
                or not np.allclose(world_pose(draft, cameras['side']), state['T_world_side'], atol=1e-9, rtol=0)):
            raise ValueError('Stage 1 Robot Base and Side camera are locked')
    if 'wrist' in state:
        if (cameras.get('wrist') != state['wrist']
                or not np.allclose(world_pose(draft, cameras['wrist']), world_pose(prior, state['wrist']),
                                   atol=1e-9, rtol=0)):
            raise ValueError('Stage 2 Wrist optical camera is locked')
        draft['reconstruction_state']['alignment_locks'] = state
        return 'objects', None
    # Existing objects keep the original placement, including parent frames.
    environment = lambda scene: [obj for obj in scene['objects'] if remodelable(scene, obj)]
    if environment(draft) != environment(prior):
        raise ValueError('Lock Stage 1 Side TF and Stage 2 Wrist before changing environment objects')
    for obj in environment(prior):
        if (obj['pose']['value'] is not None
                and not np.allclose(world_pose(prior, obj), world_pose(draft, obj), atol=1e-9, rtol=0)):
            raise ValueError('Environment parent frames cannot move before the camera locks')
    if 'side' not in state:
        previous_wrist = next((cam for cam in prior['cameras'] if cam['id'] == 'wrist'), None)
        if cameras.get('wrist') != previous_wrist:
            raise ValueError('Lock Stage 1 Side TF before editing the Wrist camera')
        submission = bundle.get('side_lock', {})
        if (not isinstance(submission, dict) or set(submission) != {'landmarks', 'reviewed'}
                or submission['reviewed'] is not True):
            raise ValueError('Stage 1 requires Side CAD landmarks and visual review of the native overlays')
        fit = align_side(project, seed, context, submission['landmarks'], folder/'side_lock')
        if fit['status'] != 'READY_FOR_VISUAL_LOCK':
            raise ValueError('Stage 1 Side TF remains unresolved: ' + '; '.join(fit['needs']))
        old_base = draft['frames']['robot_base']
        preserve(old_base, fit['base'])
        draft['frames']['robot_base'] = fit['base']
        if old_side := cameras.get('side'):
            preserve(old_side, fit['side'])
            if old_side.get('calibration_quality', {}).get('state') == 'CALIBRATED' and old_side != fit['side']:
                raise ValueError('Cannot replace independently calibrated Side camera')
        draft['cameras'] = [cam for cam in draft['cameras'] if cam['id'] != 'side'] + [fit['side']]
        for obj in environment(prior):
            if (obj['pose']['value'] is not None
                    and not np.allclose(world_pose(prior, obj), world_pose(draft, obj), atol=1e-9, rtol=0)):
                raise ValueError('Leveling the base would move a previously placed environment object')
        state = {'base': fit['base'], 'side': fit['side'], 'T_world_base': frame_world(draft, 'robot_base').tolist(),
                 'T_world_side': world_pose(draft, fit['side']).tolist(),
                 'side_fit': {key: fit[key] for key in ('fit', 'before', 'loo_mean_px', 'loo_max_px',
                             'source_images', 'profile_sha256')}}
        next_stage = 'wrist'
    else:
        if bundle.get('wrist_lock') is not True:
            raise ValueError('Stage 2 requires visual approval of the FK-mounted Wrist optical camera')
        wrist = cameras.get('wrist')
        if not wrist or not camera_is_mounted(draft, wrist['frame']):
            raise ValueError('Stage 2 requires a Wrist camera attached to the active Rig')
        selected = set(context['training_ids']) - set(context.get('reserved_reference_ids', ()))
        images = project.read_evidence(image_ids=selected, raw_image_ids=context.get('fresh_render_image_ids', ()))['images']
        rechecked = rechecked_blur_images(project, images)
        wrist_ids = [row['id'] for row in images if camera_type(row) == 'wrist'
                     and row.get('q_measured') is not None and not view_quality_reasons(row, rechecked=rechecked)]
        wrist_context = {**context, 'training_ids': wrist_ids}
        wrist_trial = robot_view(draft)
        wrist_trial['cameras'] = [wrist]
        trial, _ = bind_observations(project, wrist_trial, wrist_context, training_only=True)
        metrics = alignment_metrics(project, trial, folder/'wrist_lock', {
            **context['render_options'], 'training_only': True, 'partial_views': True,
            'silhouette_diagnostics': True})
        observed = {row['image_id'] for row in metrics['images'] if row['camera_type'] == 'wrist'}
        if not observed or observed != set(wrist_ids):
            raise ValueError('Stage 2 Wrist lock needs a valid Native render for each eligible Wrist view')
        state.update(wrist=wrist, wrist_views=sorted(observed))
        next_stage = 'objects'
    draft['reconstruction_state']['alignment_locks'] = state
    return next_stage, state


def bind_device_joint_calibration(project, seed):
    """Pin the selected device's correction and optional Side lens when creating a Scene."""
    from robot_learning_workbench.robot.effective_profile import (
        DeviceJointAdapter, configuration_mapping, device_profile_path, device_side_projection,
        load_device_profile)
    from robot_learning_workbench.robot.registration import bound_configuration
    import numpy as np

    state = seed.setdefault('reconstruction_state', {})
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
        if 'side_camera' in record:
            camera_config = configuration.parent / read(configuration)['inputs']['camera_config']
            device_side_projection(record, read(camera_config)['cameras']['side'])
    except (ImportError, OSError, ValueError, KeyError, TypeError) as error:
        return str(error)
    state['device_joint_calibration'] = record
    if seed.get('cameras'):
        apply_device_side_intrinsics(seed)
    return None


def run_workspace(project, *, candidate, config, scene_state, refit_only):
    from scene_contract.naming import numbered_path

    from .automation import FITTING_SCORE_BASIS, compare_fitting_scores, fitting_scores, retain_fitting
    from .candidate import Candidate, WORKSPACE_PIPELINE, require_workspace_candidate, source_revision_at_current_path
    from .object_assets import list_object_assets
    from .validation import alignment_metrics
    from .visual_evidence import rebuild_index, record

    root = project.root / 'scratch/agent' / candidate
    report_path = root / 'reconstruction.json'
    require_workspace_candidate(root)
    owner = (Candidate(project, candidate) if (root / 'candidate.json').exists()
             else Candidate.create(project, candidate, pending_capture_selection=True))
    owner.require_open()
    project.control('resume')
    session = root / 'workspace'
    work = session / 'work'
    state_path = session / 'run.json'
    report = {'candidate': candidate, 'pipeline': WORKSPACE_PIPELINE, 'stages': {}, 'needs': [],
              'physical_verified': False, 'export_status': 'NOT_RUN'}
    if refit_only:
        report['fitting_iterations'] = sum(1 for _ in (session/'validations').glob('review_*/visual_review.json'))

    def refresh_evidence(*, finished=False):
        try:
            rebuild_index(root, report=report if finished else {**report, 'status': 'RUNNING'})
        except (OSError, ValueError, KeyError, TypeError) as error:
            # Evidence presentation can be rebuilt without rerunning the Agent.
            report['visual_evidence_error'] = str(error)
        else:
            report.pop('visual_evidence_error', None)

    previous = read(state_path) if state_path.is_file() else {}
    config = dict(config)
    recover_from_files = config.pop('_recover_codex_from_files', False)
    validator = digest({name: sha(Path(__file__).with_name(name)) for name in (
        'agent_workspace.py', 'authoring.py', 'validation.py', 'scene.py', 'editing.py', 'object_assets.py',
        'observations.py', 'rendering.py', 'automation.py', 'candidate.py')})
    commit = session / 'validated.json'
    draft_receipt = session / 'draft.json'
    baseline_results = None
    baseline_comparison = None
    recovering_submission = False
    try:
        fitting = config.get('fitting', {})
        if fitting.get('engine', 'mujoco') == 'mujoco':
            from .rendering import DEFAULT_MUJOCO_RENDERER, configure_if_compatible
            # Device calibration can load MuJoCo before any RGB rendering.
            configure_if_compatible(fitting.get('renderer', DEFAULT_MUJOCO_RENDERER))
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
            previous = {'context': context, 'catalogue': catalogue, 'seed_signature': seed_signature,
                        'source_revision': owner.info['source_revision'],
                        'inputs': _workspace_files(work / 'inputs'), 'attempts': 0,
                        'config': digest(config)}
            write(state_path, previous)
        if (source_revision_at_current_path(project, previous['source_revision'])
                != source_revision_at_current_path(project, owner.info['source_revision'])
                or previous['config'] != digest(config)):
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
        reviewed = set()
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
        session_error = None
        comparison_cache = {}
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
                        'files': list(_workspace_files(work, exclude_dirs=('inputs', 'preview'))),
                        'latest_feedback': 'feedback.json', 'agent_notes': 'WORKLOG.md',
                    })
                recovery = {'recover_from_files': True} if recover_from_files else {}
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
                    recovering_submission = True
                recover_from_files = False
                project.checkpoint()
                if not (work / 'submission.json').is_file():
                    raise ValueError('Codex finished without a Scene submission; see the recorded Agent response')
                submission = owned_file(work, 'submission.json')
                previous['submission'] = sha(submission)
                previous['turn_pending'] = False
                previous['submitted_by'] = attempt.name
                shutil.copyfile(submission, attempt / 'submission.json')
                write(state_path, previous)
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
                        return report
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
                        refresh_evidence()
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
                            return report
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
                    return report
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
                refresh_evidence()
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
                    return report
                continue
            break
        final = root / 'fitting/final'
        _replace_final_comparison(project, comparison, final)
        comparison = final
        project.checkpoint()
        # The Agent workspace is untrusted. Record output hashes but never
        # execute submitted scripts on the host during publication.
        previous['outputs'] = outputs
        write(state_path, previous)
        write(receipts_path, receipts)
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
            return report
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
        _publish_scene_receipt(owner, commit, {'scene': staged.relative_to(project.root).as_posix(),
                               'scene_sha256': sha(staged), 'signature': project.signature(draft), 'report': report,
                               'validator': validator}, draft)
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
        if previous.get('submission') and not recovering_submission and not (session / 'validated.json').is_file():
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
            except InterruptedError:
                report.update(status='STOPPED')
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
                report.update(status='FAILED', error='Could not retain the validated checkpoint: ' + str(error),
                              error_code='CHECKPOINT_FAILED')
        refresh_evidence(finished=True)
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
