"""Compile Agent Scene proposals and enforce evidence and alignment contracts."""
import copy
from pathlib import Path

from .editing import PROTECTED, apply, preserve, primitive_trial, remodelable
from .files import digest, is_owned_path, read, sha
from .object_assets import instance_operation, register_object_asset
from .scene import identifier, local_path, validate, value


def owned_file(root, name):
    if not isinstance(name, str):
        raise ValueError('Experiment file needs a relative name')
    path = root / name
    if (Path(name).is_absolute()
            or '..' in Path(name).parts or not is_owned_path(root, path)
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
