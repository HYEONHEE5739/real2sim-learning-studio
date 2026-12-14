"""Bind and freeze the authorized sources of an Agent workspace."""
import os
from pathlib import Path
import shutil

from .editing import PROTECTED, apply
from .files import frozen_project_path, read, sha, write
from .object_assets import instance_operation
from .scene import local_path
from .submission_compiler import apply_device_side_intrinsics, owned_file


def captured_robot(candidate,images,*,scene=None):
    """Reuse archived URDF/FK/Mapping in the Candidate without editing Current."""
    from .scene import local_path,value
    from .calibration.geometry import reference_geometry,reference_model
    from .evidence import asset_importer
    from .capture import load_snapshots
    import numpy as np
    publish = scene is None
    if publish:
        scene=candidate.scene
    if scene.get('robot_model'):return {'status':'EXISTING_MODEL'}
    image=next((i for i in images if i.get('capture_manifest')and i.get('q_measured')is not None),None)
    if image is None:return {'status':'UNRESOLVED','needs':['No mapped Robot Capture; relative RGB analysis remains available']}
    root=local_path(candidate.project.root,image['capture_manifest']).parent
    manifest,_,_=load_snapshots(root,scene_state=image['scene_state_id'],snapshot_ids={image['snapshot_id']})
    model=root/manifest['robot']['path'];joints=dict(zip(image['joint_names'],image['q_measured']))
    scene['frames']['robot_base']={'parent':'world','transform':value(np.eye(4).tolist(),'estimated',['robot-base coordinate gauge, not measured World registration'])}
    importer=asset_importer(candidate.project,scene)
    if model.suffix.lower()=='.urdf':objects,fk=reference_geometry(model,joints,importer)
    else:objects,fk=reference_model(model,joints,importer,candidate.root/'robot_reference')
    scene['objects'].extend(objects)
    for name,pose in fk.items():scene['frames']['robot_link_'+name]={'parent':'robot_base','transform':value(pose.tolist(),'derived',['recorded measured-q FK'])}
    scene['robot_model']={'format':'urdf'if model.suffix.lower()=='.urdf'else'mjcf','path':model.relative_to(candidate.project.root).as_posix(),
        'model_sha256':sha(model),'source_robot_sha256':manifest.get('source_robot_sha256'),'joint_names':image['joint_names'],
        'mapping':manifest['joint_mapping'],'mapping_verified':False,'joint_coordinate_status':'RECORDED_MODEL_RAD; physical verification unchanged'}
    if publish:
        candidate.save(scene)
    return {'status':'IMPORTED_REFERENCE','model_sha256':sha(model),'physical_verified':False,'scope':'recorded model/mapping; no control or Calibration approval'}

def bind_agent_captures(candidate, captures, rig_path=None):
    """Verify that the Scene Robot can replay each sealed image at recorded q."""
    from .evidence import load_robot_rig
    scene=candidate.scene
    rig=load_robot_rig(rig_path) if rig_path else None
    accepted, model=check_agent_captures(candidate.project,scene,captures,rig)
    if accepted and not scene.get('robot_model') and not rig:
        captured_robot(candidate,[image for image in captures if image['id'] in accepted],scene=scene)
    if scene.get('robot_model'):
        scene['robot_model'].update(model)
    candidate.save(scene)
    return accepted

def check_agent_captures(project, scene, captures, rig=None, *, target_model_path=None):
    """Check measured-q, archive and Rig identity without importing or saving."""
    from .scene import local_path
    from .capture import alignment_rig_binding, load_snapshots
    from .observations import camera_type, rechecked_blur_images, view_quality_reasons
    model=dict(scene.get('robot_model') or {})
    sessions={row['path']:row['sha256'] for row in project.read_evidence(resolve=False).get('capture_sessions', [])}
    archives={}
    accepted=[]
    rechecked = rechecked_blur_images(project, [image for image in captures if image.get('split') == 'train'])
    for image in captures:
        if image.get('split')!='train' or view_quality_reasons(image, rechecked=rechecked):
            continue
        key = image['capture_manifest'], image['scene_state_id'], image['snapshot_id']
        if key not in archives:
            path=local_path(project.root,image['capture_manifest'])
            if sha(path)!=sessions.get(image['capture_manifest']):
                raise ValueError('Initial Capture manifest differs from registered evidence')
            folder=path.parent
            # Sibling snapshots are independently eligible. Keep the shared
            # manifest, Robot, mapping and selected per-frame hashes mandatory.
            manifest, samples, _ = load_snapshots(folder, scene_state=image['scene_state_id'],
                                                   snapshot_ids={image['snapshot_id']})
            if manifest.get('pair_scene_identity'):
                raise ValueError('Choose an original Scene Prepare Capture for initial placement')
            source_sha=manifest['files'][manifest['robot']['path']]
            mapping=manifest['joint_mapping']
            if not model and not rig:
                model={'model_sha256':source_sha,'joint_names':manifest['joint_names']}
            if model.get('mapping',mapping)!=mapping:
                raise ValueError('Agent Capture set mixes different Robot coordinate bindings')
            if source_sha!=model['model_sha256']:
                if not rig:
                    raise ValueError('Initial Capture requires the archived Robot or a verified Rig')
                binding=alignment_rig_binding(project,scene,manifest,folder,rig,target_model_path=target_model_path)
                if model.get('capture_kinematics',binding)!=binding:
                    raise ValueError('Agent Capture set mixes different Robot models')
                model['capture_kinematics']=binding
            elif model.get('capture_kinematics') or manifest['joint_names']!=model['joint_names']:
                raise ValueError('Agent Capture set differs from the selected Robot coordinate binding')
            model['mapping']=mapping
            archives[key]=(folder,source_sha,mapping['sha256'],manifest['joint_names'],manifest['joint_units'],
                           {row['id']:row for row in manifest['cameras']},
                           {(sample['id'],row['camera']):row for sample in samples for row in sample['images']})
        folder, source_sha, mapping_sha, names, units, cameras, rows=archives[key]
        row=rows.get((image['snapshot_id'],image['camera']))
        if (not row or image['q_measured']!=row['q_measured'] or sha(folder/row['path'])!=image['sha256']
                or image['mapping_sha256']!=mapping_sha or image['robot_model_sha256']!=source_sha
                or image['joint_names']!=names or image['joint_units']!=units or units!=['rad']*len(names)
                or camera_type(image)!=camera_type({**cameras[image['camera']], 'camera':image['camera']})
                or image['resolution']!=row['resolution'] or image['timestamp_ns']!=row['timestamp_ns']):
            raise ValueError('Agent Capture RGB or measured q differs from the sealed record')
        accepted.append(image['id'])
    return accepted,model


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
    trial = frozen_project_path(inputs, new=True)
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
          'project_path': trial.relative_to(workspace).as_posix(),
          'input_image_ids': [row['id'] for row in images], 'catalogue': catalogue,
          'references': {kind:subset.get(kind, []) for kind in ('documents','robot_inputs','videos')}})
    write(inputs / 'library.json', [
        {key: row[key] for key in ('manifest', 'asset_id', 'version', 'entry', 'dimensions', 'collision_status')}
        for row in list_object_assets(project) if row['manifest'] in catalogue])
    return images, copied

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
    from .evidence import load_robot_rig, resolve_robot_rig_manifest
    from .observations import input_images

    registered = project.read_evidence(resolve=False, live_only=True)
    from .evidence import sdk_reference_image
    evidence = [row for item in registered['images'] if (row := sdk_reference_image(item)).get('id')]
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
                      and row.get('role') in ('capture', 'scene_photo', 'scene_video_frame', 'sdk_reference', 'appearance_reference')]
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

def bind_device_joint_calibration(project, seed):
    """Pin the selected device's correction and optional Side lens when creating a Scene."""
    from scene_contract.calibration_set import read_set, reference
    from scene_contract.effective_calibration import DeviceJointAdapter, _mapping_identity

    from .device_calibration import (
        configuration_mapping, device_profile_path, device_side_projection, load_device_profile,
    )
    from .project import bound_configuration
    import numpy as np

    state = seed.setdefault('reconstruction_state', {})
    model = seed.get('robot_model') or {}
    try:
        configuration = bound_configuration(project.root, project.workspace)
        if not configuration:
            return None
        selected = read_set(configuration)
        if selected is not None:
            state.pop('device_joint_calibration', None)
            state.pop('calibration_set', None)
            if 'follower' not in selected['roles']:
                return None
            configured = configuration_mapping(configuration)
            if model.get('mapping') and _mapping_identity(model['mapping']) != _mapping_identity(configured):
                raise ValueError('Capture and selected Follower coordinates differ')
            record = selected.get('effective')
            if record is None:
                if model.get('mapping'):
                    state['calibration_set'] = reference(selected)
                return None
        else:
            if not device_profile_path(configuration).is_file():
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
    if selected is not None and model.get('mapping'):
        state['calibration_set'] = reference(selected)
    state['device_joint_calibration'] = record
    if seed.get('cameras'):
        apply_device_side_intrinsics(seed)
    return None
