"""Existing Builder capture responsibilities; authoring schemas unchanged."""
from .evidence import PROVENANCE, import_robot
from pathlib import Path
import copy
from .scene import empty, identifier, local_path, validate, value
import numpy as np
from .files import CATALOG_ERRORS, catalog_rows, digest, read, sha, write
import shutil


CAPTURE_SCHEMA = 'real2sim.capture/1'


def load_rectified_capture(path, parameters):
    """Read a sensor-grid image without changing the sealed source."""
    from PIL import Image
    from .cameras import rectify_rgb

    with Image.open(path) as image:
        if image.getexif().get(274, 1) != 1:
            raise ValueError('Rectification requires the original unrotated sensor grid')
        return rectify_rgb(np.asarray(image.convert('RGB')), parameters)


def pair_rectification(pair, camera, resolution):
    """Use the published real/Sim comparison grid, if the Pair declares one."""
    params = pair.get('comparison_projection', {}).get(camera)
    if params is None:
        return None
    sim = pair['sim_cameras'][camera]
    if (params['resolution'] != list(resolution) or sim['resolution'] != list(resolution)
            or params['newCameraMatrix'] != sim['K'] or any(sim['distortion'])):
        raise ValueError('Pair Camera and rectified pixel grid differ')
    return params


def baseline_reference(baseline,camera):
    return dict(schema='real2sim.runtime-baseline-ref/1',camera=camera,
                **{key:baseline[key]for key in('path','sha256','pair_path','pair_sha256')})


def baseline_from_pair(pair,*,path,sha256,pair_path,pair_sha256):
    if pair.get('schema')!='real2sim.paired-observation/1'or pair.get('meaning')!='historical_runtime_baseline_not_ground_truth':
        raise ValueError('Invalid paired observation')
    result=dict(path=path,sha256=sha256,pair_path=pair_path,pair_sha256=pair_sha256,
        **{k:pair[k]for k in('engine','workspace_context','quality','sim_q_measured_rad','sim_timestamp','sim_cameras')},
        joint_mapping=pair.get('joint_mapping'),runtime_profile=pair.get('runtime_profile'))
    result.update({k:pair[k]for k in('scene_identity','source_scene','physics_steps','total_physics_steps','simulation_time_s','state_application','sim_target_joint_rad','sim_joint_delta_rad','sim_object_poses_world','comparison_projection','sync_mode','effective_joint_rad','effective_calibration_sha256','device_side_camera_profile_sha256')if k in pair})
    return result


def blur_advisory(warning):
    return isinstance(warning, str) and (warning == 'blur_or_textureless_image'
        or warning.endswith(': blurred or textureless image; excluded from calibration')
        or warning.endswith(': low Laplacian variance; visual review delegated to Codex'))


def pair_quality_eligible(quality, *, raw_eligible):
    if quality.get('eligible') is True:
        return raw_eligible
    warnings = quality.get('warnings')
    return bool(raw_eligible and quality.get('eligible') is False and isinstance(warnings, list)
                and warnings and all(blur_advisory(warning) for warning in warnings))


def resolve_baseline_references(project,data):
    """Expose the existing full observation contract from hashed Pair context."""
    pairs={};images=[]
    for original in data.get('images',[]):
        ref=original.get('runtime_baseline_ref')
        if ref is None:images.append(original);continue
        fields={'schema','camera','path','sha256','pair_path','pair_sha256'}
        if set(ref)!=fields or ref['schema']!='real2sim.runtime-baseline-ref/1'or ref['camera']!=original.get('camera'):
            raise ValueError('Invalid runtime baseline reference')
        for key in('path','pair_path'):
            if not local_path(project.root,ref[key]).is_relative_to(project.root):raise ValueError('Runtime baseline reference escaped Project')
        key=(ref['pair_path'],ref['pair_sha256'])
        if key not in pairs:
            path=local_path(project.root,ref['pair_path'])
            if sha(path)!=ref['pair_sha256']:raise ValueError('Runtime Pair context hash mismatch')
            pairs[key]=read(path)
        pair=pairs[key];expected=(Path(ref['pair_path']).parent/pair['sim_images'][ref['camera']]).as_posix()
        if expected!=ref['path']:raise ValueError('Runtime baseline image differs from Pair')
        if sha(local_path(project.root,ref['path']))!=ref['sha256']:raise ValueError('Runtime baseline image hash mismatch')
        baseline=baseline_from_pair(pair,**{k:ref[k]for k in('path','sha256','pair_path','pair_sha256')})
        if 'runtime_baseline'in original and original['runtime_baseline']!=baseline:raise ValueError('Immutable runtime baseline context changed')
        images.append({**original,'runtime_baseline':baseline})
    return {**data,'images':images}


def compact_baseline_references(project,data):
    # Validate expanded contexts before dropping them. Old inline records have
    # no reference marker and are never migrated as a side effect of this save.
    expanded=[row for row in data.get('images',[])if row.get('runtime_baseline_ref')and 'runtime_baseline'in row]
    if expanded:resolve_baseline_references(project,{'images':expanded})
    return {**data,'images':[{k:v for k,v in row.items()if k!='runtime_baseline'or not row.get('runtime_baseline_ref')}for row in data.get('images',[])]}


def _sensor_fields(manifest, camera):
    """Carry the validated archive's observation identity, without inventing it."""
    from .observations import camera_type
    stream = {'camera': camera['id']}
    if 'camera_type' in camera:
        stream['camera_type'] = camera['camera_type']
    # Old capture writers had fixed side/wrist stream IDs. Arbitrary IDs need
    # an explicit role; an image filename or a mount guess is never evidence.
    kind = camera_type(stream)
    if kind not in ('side', 'wrist'):
        raise ValueError('Capture sensor requires an explicit side/wrist camera_type')
    return dict(camera_type=kind, robot_model_sha256=manifest['files'][manifest['robot']['path']],
                mapping_sha256=manifest['joint_mapping'].get('sha256'),
                joint_units=copy.deepcopy(manifest['joint_units']))


def image_quality_reasons(sample,image):
    reasons=[]
    if image.get('stale'):reasons.append('stale_camera_sample')
    if not sample.get('quality',{}).get('eligible_for_calibration',False):reasons.append('capture_quality_not_static')
    return reasons


def snapshot_files(manifest, samples):
    """The closure checked by load_snapshots, including already verified sidecars."""
    files = dict(manifest['files'])
    for sample in samples:
        files.update(sample['files'])
    return files


def _snapshot_archive_index(project, destination, manifest, samples):
    return {'schema': manifest['schema'], 'dataset_id': manifest['source_dataset_id'],
            'scene_state_id': manifest['scene_state_id'], 'snapshot_ids': [sample['id'] for sample in samples],
            'input_files': [{'path': (destination / path).relative_to(project.root).as_posix(),
                             'sha256': digest} for path, digest in sorted(snapshot_files(manifest, samples).items())]}


def _capture_view_id(dataset, snapshot, camera):
    prefix = snapshot if dataset == snapshot else f'{dataset}_{snapshot}'
    return f'{prefix}_{camera}'


def register_unbound(project, destination, manifest, samples, *, evidence=None):
    """Archive measured input before a base/camera calibration exists.

    Registration is intentionally not robot import or calibration approval.
    """
    evidence=project.read_evidence(resolve=False)if evidence is None else evidence;observed=[]
    sensors={c['id']:_sensor_fields(manifest,c)for c in manifest['cameras']}
    for sample in samples:
        for image in sample['images']:
            relative=(destination/image['path']).relative_to(project.root).as_posix()
            quality=image_quality_reasons(sample,image)
            dataset = manifest.get('source_dataset_id', manifest['session_id'])
            row=dict(role='capture',id=_capture_view_id(dataset, sample['id'], image['camera']),path=relative,camera=image['camera'],
                     split=sample.get('split',manifest['split']),group_id=sample.get('group_id',manifest['group_id']),session_id=manifest['session_id'],
                     sha256=sample.get('files', manifest['files'])[image['path']],timestamp_ns=image['timestamp_ns'],resolution=image['resolution'],
                     scene_state_id=manifest.get('scene_state_id'),snapshot_id=sample['id'],
                     joint_names=manifest['joint_names'],q_measured=image.get('q_measured',sample['q_measured']),eligible=False,
                     exclusion_reasons=['unbound_capture_calibration',*quality],capture_quality_reasons=quality,quality_override=manifest.get('quality_override'),
                     capture_manifest=(destination/'capture_manifest.yaml').relative_to(project.root).as_posix())
            row.update(sensors[image['camera']])
            if sample.get('metadata_path'):
                row.update(source_dataset_id=dataset, snapshot_metadata=(destination / sample['metadata_path']).relative_to(project.root).as_posix())
            if image.get('runtime_baseline'):
                row['runtime_baseline']=copy.deepcopy(image['runtime_baseline'])
                for key in ('path','pair_path'):row['runtime_baseline'][key]=(destination/image['runtime_baseline'][key]).relative_to(project.root).as_posix()
                row['runtime_baseline_ref']=baseline_reference(row['runtime_baseline'],image['camera'])
            evidence['images'].append(row);observed.append(row)
    source=dict(id=manifest['session_id'],path=(destination/'capture_manifest.yaml').relative_to(project.root).as_posix(),sha256=sha(destination/'capture_manifest.yaml'),
        status='NEEDS_MORE_DATA',needs=['robot_base','camera_intrinsics','camera_extrinsics'],source_robot_sha256=manifest['source_robot_sha256'],schema=manifest['schema'],dataset_id=manifest.get('source_dataset_id'))
    if manifest['purpose'] == 'snapshot':
        source.update(_snapshot_archive_index(project, destination, manifest, samples))
    else:
        source['input_files'] = [{'path': (destination / path).relative_to(project.root).as_posix(),
                                  'sha256': digest} for path, digest in sorted(manifest['files'].items())]
    evidence.setdefault('capture_sessions',[]).append(source)
    project.write_evidence(evidence);project.invalidate()
    report=dict(imported=len(observed),eligible=0,status='NEEDS_MORE_DATA',scope='ARCHIVED_OBSERVATIONS_ONLY',physical_verified=False)
    write(project.root/'working/capture_import.json',report);return report


def alignment_rig_binding(project, scene, manifest, folder, rig, *, target_model_path=None):
    """Bind a sealed source to its verified, fixed-camera-only derivative by name."""
    source=Path(folder)/manifest['robot']['path']
    model=scene['robot_model']
    target=Path(target_model_path) if target_model_path is not None else local_path(project.root,model['path'])
    record=scene.get('robot_rig',{})
    source_sha=sha(source)
    target_sha=sha(target)
    names=manifest['joint_names']
    target_names=model['joint_names']
    mapping=manifest['joint_mapping']
    mapping_contract(manifest)
    recognized=(mapping.get('schema')=='so101.precision-joint-mapping/1'
                or mapping.get('version')=='so101.sim-joint-mapping/1')
    if (not recognized or manifest.get('source_robot_sha256',source_sha)!=source_sha
            or not rig or record.get('rig_sha256')!=sha(rig['path'])
            or any(record.get(key)!=rig[key] for key in ('mount_link','mount_frame','optical_frame','T_link_mount','T_mount_optical'))
            or source_sha!=rig['source_robot_sha256'] or source_sha!=model.get('source_robot_sha256')
            or source_sha!=manifest['files'][manifest['robot']['path']]
            or target_sha!=rig['model']['sha256'] or target_sha!=model.get('model_sha256')
            or rig['joint_names']!=target_names or sorted(names)!=sorted(target_names)
            or len(names)!=len(set(names)) or manifest['joint_units']!=['rad']*len(names)
            or mapping.get('joint_order')!=names or mapping.get('output')!='urdf_joint_radian'
            or not mapping_coordinates_equal(mapping,model.get('mapping',mapping))):
        raise ValueError('Capture and Scene require the same Robot Rig and mapping or a verified fixed-camera derivative')
    validate_joint_units(target,names,manifest['joint_units'])
    return {'status':'KINEMATICS_COMPATIBLE','rig_sha256':record['rig_sha256'],
            'source_model_sha256':source_sha,'target_model_sha256':target_sha,
            'mapping_sha256':mapping['sha256'],'source_joint_names':names,'target_joint_names':target_names,
            'frame_mapping':'identity on original links','camera_calibration':'UNVERIFIED'}


def mapping_coordinates_equal(a,b):
    """Portable coordinate identity; a local connection port is not calibration."""
    import copy
    normalized=[]
    for mapping in (a,b):
        if not isinstance(mapping,dict):return False
        data=copy.deepcopy(mapping);expected=data.pop('sha256',None)
        if digest(data)!=expected:return False
        data.get('profile',{}).get('identity',{}).pop('port',None)
        normalized.append(data)
    return normalized[0]==normalized[1]


def mapping_contract(manifest):
    """Validate portable mapping evidence without importing SO-101 or motor SDKs."""
    mapping = manifest.get('joint_mapping', {})
    precision = mapping.get('schema') == 'so101.precision-joint-mapping/1'
    legacy = mapping.get('version') == 'so101.sim-joint-mapping/1'
    if not precision and (not legacy):
        return
    payload = {k: v for k, v in mapping.items() if k != 'sha256'}
    if digest(payload) != mapping.get('sha256'):
        raise ValueError('Precision mapping hash mismatch' if precision else 'Legacy mapping hash mismatch')
    if mapping.get('joint_order') != manifest['joint_names'] or mapping.get('output') != 'urdf_joint_radian' or any((u != 'rad' for u in manifest['joint_units'])):
        raise ValueError('Precision observations must already be named URDF radians')
    if legacy:
        return
    profile = mapping.get('profile', {})
    if profile.get('schema') != 'so101.precision-calibration/1':
        raise ValueError('Unsupported precision profile')
    source_hash = manifest.get('source_robot_sha256')
    if not source_hash or profile.get('urdf_sha256') != source_hash:
        raise ValueError('Precision profile/source URDF identity differs or is missing')
    if not profile.get('joints'):
        raise ValueError('Precision profile requires joint evidence')
    for name, entry in profile.get('joints', {}).items():
        # Capture and Snapshot accept all three manual review states.
        # None grants independent physical approval.
        if name not in manifest['joint_names'] or entry.get('status') not in ('CALIBRATED_MANUAL', 'REVIEWED_MANUAL', 'VALIDATED_MANUAL'):
            raise ValueError('Unsupported precision joint review state')
        if entry.get('physical_verified', False) is not False:
            raise ValueError('Manual precision joint is not externally physically verified')
        coefficient = entry.get('rad_per_count')
        if type(coefficient) not in (int, float) or not np.isfinite(coefficient) or coefficient == 0:
            raise ValueError('Invalid precision mapping coefficient')
    if manifest['robot'].get('mapping_verified') and (not mapping.get('physical_verified', False)):
        raise ValueError('Manual precision mapping cannot be relabelled physically verified')
    if mapping.get('physical_verified', False):
        raise ValueError('Manual precision mapping is not externally physically verified')


def load_session(root, *, catalog_errors=None):
    root = Path(root).resolve()
    m = read(root / 'capture_manifest.yaml')
    if m.get('schema') == 'real2sim.snapshot/1':
        return _load_snapshots(root, (), None, errors=catalog_errors, manifest=m)
    if m.get('schema') != CAPTURE_SCHEMA or not (root / 'COMPLETE').exists():
        raise ValueError('Incomplete/unsupported capture dataset')
    identifier(m['session_id'])
    identifier(m['group_id'])
    if m['split'] not in ('train', 'validation'):
        raise ValueError('Invalid capture split')
    if m['clock']['domain'] != 'host_monotonic_ns' or len(m['joint_units']) != len(m['joint_names']) or any((u not in ('rad', 'm') for u in m['joint_units'])):
        raise ValueError('Explicit monotonic-ns / model-radian contract required')
    if len(set(m['joint_names'])) != len(m['joint_names']) or m['q_measured_source'] != 'physical_follower_feedback_converted_to_model':
        raise ValueError('Invalid measured joint contract')
    if m.get('quality', {}).get('incomplete'):
        raise ValueError('Capture marked incomplete')
    for relative, digest in m['files'].items():
        path = local_path(root,relative)
        if catalog_errors is not None:
            path.stat()
        elif sha(path) != digest:
            raise ValueError('Immutable capture hash mismatch: ' + relative)
    for key in ('samples', 'events'):
        if m[key] not in m['files']:
            raise ValueError('Unhashed capture data')
    if m['robot']['path'] not in m['files']:
        raise ValueError('Unhashed robot model')
    if catalog_errors is None:
        validate_model_files(root, m)
    mapping_contract(m)
    samples = read(local_path(root, m['samples']))
    events = read(local_path(root, m['events']))
    previous = -1
    for row in samples:
        q = np.asarray(row['q_measured'], float)
        if q.shape != (len(m['joint_names']),) or not np.isfinite(q).all() or row['timestamp_ns'] <= previous:
            raise ValueError('Invalid measured joints or timestamps')
        previous = row['timestamp_ns']
        if {i['camera'] for i in row['images']} != {c['id'] for c in m['cameras']}:
            raise ValueError('Missing camera stream')
        for image in row['images']:
            if image['path'] not in m['files']:
                raise ValueError('Unhashed camera image')
    return (m, samples, events)


def align(samples, timestamp, names, discrete=(), max_skew_ns=100000000):
    times = np.array([s['timestamp_ns'] for s in samples], dtype=np.int64)
    right = int(np.searchsorted(times, timestamp))
    if right < len(times) and times[right] == timestamp:
        return np.asarray(samples[right]['q_measured'], float)
    if right == 0 or right == len(times):
        index = 0 if right == 0 else len(times) - 1
        if abs(int(times[index]) - timestamp) > max_skew_ns:
            raise ValueError('Joint sample outside maximum skew')
        return np.asarray(samples[index]['q_measured'], float)
    left = right - 1
    if max(timestamp - int(times[left]), int(times[right]) - timestamp) > max_skew_ns:
        raise ValueError('Joint interpolation gap exceeds maximum skew')
    a = np.asarray(samples[left]['q_measured'])
    b = np.asarray(samples[right]['q_measured'])
    alpha = (timestamp - times[left]) / float(times[right] - times[left])
    q = a * (1 - alpha) + b * alpha
    for name in discrete:
        index = names.index(name)
        q[index] = a[index]
    return q


def _capture_destination(project,root,session_id):
    base=(project.root/'input/captures').resolve();source=Path(root).resolve()
    # A closed dataset may already belong to a run folder in this Project.
    # Register it in place rather than copying the images/model a second time.
    if source.is_relative_to(base):return source
    from scene_contract.naming import numbered_path
    return numbered_path(base,'capture')


def _import_session(project, root, max_skew_ns=100000000, loaded=None, *, evidence=None):
    project.require_writable()
    m, samples, events = loaded or load_session(root)
    if not samples:
        raise ValueError('Capture has no measured samples')
    sensors={c['id']:_sensor_fields(m,c)for c in m['cameras']}
    evidence=project.read_evidence(resolve=False)if evidence is None else evidence
    known_groups = {i.get('group_id'): i['split'] for i in evidence['images'] if i.get('group_id')}
    if m['group_id'] in known_groups and known_groups[m['group_id']] != m['split']:
        raise ValueError('Train/holdout group leakage')
    destination = _capture_destination(project,root,m['session_id'])
    in_place=root.resolve()==destination.resolve()
    if any(s['id']==m['session_id']for s in evidence.get('capture_sessions',[]))or(destination.exists()and not in_place):
        raise ValueError('Capture session already imported')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not in_place:shutil.copytree(root, destination)
    bound=all(m['robot'].get(k)is not None for k in('format','T_world_base'))and all(all(c.get(k)is not None for k in('parent','K','T_parent_camera'))for c in m['cameras'])
    if not bound:return register_unbound(project,destination,m,samples,evidence=evidence)
    if not (project.root / 'working/current_scene.yaml').exists():
        project.save_scene(empty(project.info['name']))
    scene = project.scene
    if m.get('scene_state_id'):
        existing_state = scene.get('reconstruction_state')
        if existing_state and existing_state['id'] != m['scene_state_id']:
            raise ValueError('Different static object layouts require separate reconstruction projects')
        scene['reconstruction_state'] = {'id': m['scene_state_id'], 'assumption': 'fixed objects/base; varying measured robot pose'}
        project.save_scene(scene)
    if scene.get('robot_model'):
        if scene['robot_model']['model_sha256'] != m['files'][m['robot']['path']]:
            raise ValueError('Robot model differs across capture sessions')
        if scene['robot_model']['joint_names'] != m['joint_names'] or scene['robot_model']['mapping'] != m['joint_mapping']:
            raise ValueError('Joint mapping/order differs across capture sessions')
    else:
        if m['robot']['format'] not in ('urdf', 'mjcf'):
            raise ValueError('Capture articulation requires URDF or scalar-joint MJCF')
        import_robot(project, destination / m['robot']['path'], dict(zip(m['joint_names'], samples[0]['q_measured'])), m['robot']['T_world_base'])
        scene = project.scene
        from real2sim_builder.calibration.geometry import link_transforms
        fk = link_transforms(destination / m['robot']['path'], dict(zip(m['joint_names'], samples[0]['q_measured'])))
        for obj in scene['objects']:
            if obj.get('link'):
                obj['link_local_pose'] = (np.linalg.inv(fk[obj['link']]) @ np.asarray(obj['pose']['value'])).tolist()
        scene['robot_model'] = {'format': m['robot']['format'], 'path': (destination / m['robot']['path']).relative_to(project.root).as_posix(), 'model_sha256': m['files'][m['robot']['path']], 'joint_names': m['joint_names'], 'mapping': m['joint_mapping'], 'mapping_verified': m['robot'].get('mapping_verified', False)}
        scene['robot_model']['source_robot_sha256'] = m.get('source_robot_sha256')
        scene['robot_model']['joint_coordinate_status'] = 'URDF_RAD_MANUAL_PRECISION' if m['joint_mapping'].get('schema') == 'so101.precision-joint-mapping/1' else 'LEGACY_OR_GENERIC_RECORDED_MAPPING'
        for name, content in m['files'].items():
            if name.startswith('robot_model/'):
                scene['assets']['robot_input_' + content[:16]] = {'path': (destination / name).relative_to(project.root).as_posix(), 'sha256': content, 'source': 'immutable_capture_robot'}
        base_source = m['robot'].get('base_provenance', {})
        if isinstance(base_source, dict):
            base_source = base_source.get('T_world', 'estimated')
        scene['frames']['robot_base']['transform'] = value(m['robot']['T_world_base'], PROVENANCE.get(base_source, 'estimated'), ['capture robot base'])
    validate_joint_units(destination / m['robot']['path'], m['joint_names'], m['joint_units'])
    sessions = evidence.get('capture_sessions', [])
    if sessions:
        original = read(local_path(project.root, sessions[0]['path']))
        if {c['id']:_sensor_fields(original,c)['camera_type']for c in original['cameras']} != {n:s['camera_type']for n,s in sensors.items()}:
            raise ValueError('Recorded sensor Camera role changed between sessions')
        if original['cameras'] != m['cameras']:
            keys = ('id', 'parent', 'resolution', 'K', 'distortion')
            same_sensor = sorted([{k: c[k] for k in keys} for c in original['cameras']], key=lambda c: c['id']) == sorted([{k: c[k] for k in keys} for c in m['cameras']], key=lambda c: c['id'])
            if m.get('calibration_reconciliation') and m.get('paired_evidence'):
                keys = ('id', 'parent', 'resolution', 'distortion')
                compatible = sorted([{k: c[k] for k in keys} for c in original['cameras']], key=lambda c: c['id']) == sorted([{k: c[k] for k in keys} for c in m['cameras']], key=lambda c: c['id'])
                for camera in m['cameras']:
                    canonical = next((c for c in scene['cameras'] if c['id'] == camera['id']))
                    prior = next((c for c in original['cameras'] if c['id'] == camera['id']))
                    protected = prior.get('provenance', {}).get('K') in ('measured', 'calibrated', 'user_measured') and (not np.allclose(prior['K'], camera['K']))
                    compatible = compatible and (not protected) and (canonical['K']['provenance'] not in ('measured', 'calibrated')) and np.allclose(camera['K'], canonical['K']['value'])
                same_sensor = compatible
            if not m.get('paired_evidence') or not same_sensor:
                raise ValueError('Recorded sensor calibration changed; explicit calibration reconciliation is required')
    for row in m['cameras']:
        frame = 'world' if row['parent'] == 'world' else 'robot_base' if row['parent'] == 'robot_base' else 'robot_link_' + row['parent']
        if frame not in scene['frames']:
            raise ValueError('Unknown camera mount link ' + frame)

        def calibration_field(key):
            data = row[key]
            origin = row.get('provenance', {}).get(key)
            return value(data, 'unknown' if data is None else 'calibrated' if origin in ('calibrated', 'measured', 'user_measured') else 'optimized' if origin == 'numerically_fitted' else 'estimated')
        camera = {'id': row['id'], 'frame': frame, 'resolution': row['resolution'], 'pose': calibration_field('T_parent_camera'), 'K': calibration_field('K'), 'distortion': calibration_field('distortion')}
        camera['calibration_quality'] = {'state': 'UNKNOWN' if row['K'] is None or row['T_parent_camera'] is None else 'ESTIMATED', 'scope': 'inherited capture metadata; numerical fitting does not prove metric calibration', 'physical_verified': False}
        existing = next((c for c in scene['cameras'] if c['id'] == row['id']), None)
        if existing is None:
            scene['cameras'].append(camera)
        elif existing['frame'] != frame or existing['resolution'] != row['resolution']:
            raise ValueError('Camera mount/resolution changed between sessions')
    project.save_scene(scene)
    observed = []
    seen = {}
    for sample in samples:
        for image in sample['images']:
            key = (image['camera'], image['sequence'])
            if key in seen:
                continue
            seen[key] = True
            t = int(image['timestamp_ns'])
            reasons = []
            if m['purpose'] != 'snapshot':
                reasons.extend(legacy_static_reasons(m, events, t))
            reasons.extend(image_quality_reasons(sample,image))
            try:
                q = align(sample.get('measured_history', samples), t, m['joint_names'], m.get('discrete_joints', []), max_skew_ns).tolist()
            except ValueError as exc:
                reasons.append(str(exc))
                q = None
            relative = (destination / image['path']).relative_to(project.root).as_posix()
            observation = {'role':'capture','id': _capture_view_id(m.get('source_dataset_id', m['session_id']), sample['id'], image['camera']), 'path': relative, 'camera': image['camera'], 'split': sample.get('split', m['split']), 'snapshot_id': sample['id'] if m['purpose'] == 'snapshot' else None, 'scene_state_id': m.get('scene_state_id'), 'resolution': image['resolution'], 'sha256': sample.get('files', m['files'])[image['path']], 'timestamp_ns': t, 'group_id': sample.get('group_id', m['group_id']), 'session_id': m['session_id'], 'q_measured': q, 'joint_names': m['joint_names'], 'eligible': not reasons or bool(m.get('quality_override')), 'exclusion_reasons': [] if m.get('quality_override') else reasons, 'capture_quality_reasons': reasons, 'quality_override': m.get('quality_override'), 'capture_manifest': (destination / 'capture_manifest.yaml').relative_to(project.root).as_posix()}
            observation.update(sensors[image['camera']])
            if image.get('runtime_baseline'):
                observation['runtime_baseline'] = copy.deepcopy(image['runtime_baseline'])
                observation['runtime_baseline']['path'] = (destination / image['runtime_baseline']['path']).relative_to(project.root).as_posix()
                observation['runtime_baseline']['pair_path'] = (destination / image['runtime_baseline']['pair_path']).relative_to(project.root).as_posix()
                observation['runtime_baseline_ref']=baseline_reference(observation['runtime_baseline'],image['camera'])
            if sample.get('metadata_path'):
                observation['source_dataset_id'] = m['source_dataset_id']
                observation['snapshot_metadata'] = (destination / sample['metadata_path']).relative_to(project.root).as_posix()
            evidence['images'].append(observation)
            observed.append(observation)
    source = {'id': m['session_id'], 'path': (destination / 'capture_manifest.yaml').relative_to(project.root).as_posix(), 'sha256': sha(destination / 'capture_manifest.yaml')}
    if m['purpose'] == 'snapshot':
        source.update(_snapshot_archive_index(project, destination, m, samples))
    if m.get('quality_override'):
        source['quality_override'] = m['quality_override']
    if m.get('calibration_reconciliation'):
        source['calibration_reconciliation'] = m['calibration_reconciliation']
    evidence.setdefault('capture_sessions', []).append(source)
    project.write_evidence(evidence)
    project.invalidate()
    report = {'imported': len(observed), 'eligible': sum((o['eligible'] for o in observed)), 'excluded': [{'id': o['id'], 'reasons': o['exclusion_reasons']} for o in observed if not o['eligible']], 'physics_status': 'PHYSICS_NOT_VALIDATED', 'scope': 'KINEMATIC_REPLAY_ONLY'}
    write(project.root / 'working/capture_import.json', report)
    return report


class ObservationKinematics:
    """Operation-local FK and calibration models for immutable capture inputs."""

    def __init__(self):
        self._model = None
        self._forward = None
        self._adapter = None
        self._record = None
        self._mapping = None

    def corrected_poses(self, path, joints, record, base, mapping):
        from functools import lru_cache
        from .calibration.geometry import compile_link_transforms

        if path != self._model:
            forward = compile_link_transforms(path)

            @lru_cache(maxsize=128)
            def evaluate(values):
                return forward(dict(values))

            self._model, self._forward, self._adapter = path, evaluate, None
        if record:
            from scene_contract.so101 import JOINTS
            from scene_contract.effective_calibration import DeviceJointAdapter
            if self._adapter is None or self._record != record or self._mapping != mapping:
                self._adapter = DeviceJointAdapter(record, path, base, mapping)
                self._record, self._mapping = copy.deepcopy(record), copy.deepcopy(mapping)
            # Gravity depends on the current base rotation when the solver
            # changes it. This adapter and MjData belong to this operation.
            self._adapter.base = np.asarray(base, dtype=float)
            corrected = self._adapter.apply([joints[name] for name in JOINTS])
            limits = self._adapter.gravity.limits
            joints = dict(zip(JOINTS, np.clip(corrected, limits[:,0], limits[:,1]), strict=True))
        return self._forward(tuple(joints.items()))


def observation_scene(scene, image, root, complete=True, *, validate_static=True, optimize_camera=False,
                      kinematics=None):
    from .scene import frame_world, validate_pose_state, world_pose
    registration=scene.get('view_registrations',{}).get(image.get('id'))
    if not image.get('session_id')and not registration:
        return scene
    # Runtime owners already checked static package identity. Copy only the
    # fields a measured observation can change; preserve the source description.
    result = copy.deepcopy(scene) if validate_static else {
        **scene, 'frames':copy.deepcopy(scene['frames']),
        'objects':[dict(obj) for obj in scene['objects']],
        'cameras':copy.deepcopy(scene['cameras'])}
    if registration:
        if registration['source_image_sha256']!=image['sha256']or registration['scene_state_id']!=image['scene_state_id']:
            raise ValueError('View registration identity differs')
        if registration['status']not in('REGISTERED_ESTIMATED','REGISTERED_CALIBRATED'):raise ValueError('View is not World registered')
        if registration.get('pixel_from_camera')is not None:
            camera=next(c for c in result['cameras']if c['id']==image['camera'])
            camera['K']=value((np.asarray(registration['pixel_from_camera'])@np.asarray(camera['K']['value'])@np.asarray(registration.get('optical_from_camera',np.eye(3))).T).tolist(),camera['K']['provenance'],camera['K'].get('evidence',[]))
            camera['resolution']=image['resolution']
            camera['distortion_rotation']=registration.get('optical_from_camera',np.eye(3).tolist())
            if registration.get('T_world_camera')is None and registration.get('optical_from_camera')is not None:
                pose=np.asarray(camera['pose']['value']);pose[:3,:3]=pose[:3,:3]@np.asarray(registration['optical_from_camera']).T;camera['pose']=value(pose.tolist(),camera['pose']['provenance'],camera['pose'].get('evidence',[]))
        if registration.get('T_world_camera')is not None:
            camera=next(c for c in result['cameras']if c['id']==image['camera'])
            pose=registration['T_world_camera']
            if optimize_camera and (registration.get('pose_binding')=='shared_camera'
                    or registration.get('report',{}).get('source')=='Codex image-based Scene composition; no Depth/metric reconstruction'):
                matrix=world_pose(result,camera)
                matrix[:3,:3]=matrix[:3,:3]@np.asarray(registration.get('optical_from_camera',np.eye(3))).T
                pose=matrix.tolist()
            camera['frame']='world';camera['pose']=value(pose,'optimized',registration['calibration_evidence'])
    if not image.get('session_id')and image.get('camera_type')!='wrist':
        if validate_static:validate(result,root,complete=complete)
        else:validate_pose_state(result)
        return result
    if (not image.get('eligible')and not registration) or image.get('q_measured') is None:
        raise ValueError('Observation excluded: ' + str(image.get('exclusion_reasons')))
    model = result['robot_model']
    if image['joint_names'] != model['joint_names']:
        raise ValueError('Observation joint order differs')
    if 'simulation_joint_offsets_rad'in model:raise ValueError('historical runtime joint offsets are unsupported; measured q is never adjusted')
    model_path = local_path(root, model['path'])
    joints = dict(zip(image['joint_names'], image['q_measured'], strict=True))
    provenance = 'measured joint FK'
    record = scene.get('reconstruction_state', {}).get('device_joint_calibration')
    base = mapping = None
    if record:
        base, mapping = frame_world(result, 'robot_base'), model['mapping']
        provenance = 'measured joint FK with device Sim correction ' + record['profile_name']
    kinematics = ObservationKinematics() if kinematics is None else kinematics
    fk = kinematics.corrected_poses(model_path, joints, record, base, mapping)
    for link, pose in fk.items():
        result['frames']['robot_link_' + link] = {'parent': 'robot_base', 'transform': value(pose.tolist(), 'derived', [provenance])}
    for obj in result['objects']:
        if obj.get('link'):
            if 'link_local_pose' not in obj:
                raise ValueError('Missing reference geometry link-local transform')
            obj['frame'] = 'robot_base'
            obj['pose'] = value((fk[obj['link']] @ np.asarray(obj['link_local_pose'])).tolist(), 'derived', [provenance])
    if validate_static:validate(result, root, complete=complete)
    else:validate_pose_state(result)
    return result


def import_session(project, root, max_skew_ns=100000000, loaded=None, *, evidence=None):
    from .candidate import exclusive
    with exclusive(project):
        result = _import_session_transaction(project,root,max_skew_ns,loaded,evidence=evidence)
        project.prune_missing_packages()
        return result


def _import_session_transaction(project, root, max_skew_ns=100000000, loaded=None, *, evidence=None):
    project.require_writable()
    'Restore project metadata on failed import; never alter immutable source input.'
    loaded = loaded or load_session(root)
    m, _, _ = loaded
    evidence=project.read_evidence(resolve=False, live_only=True)if evidence is None else evidence
    destination = _capture_destination(project,root,m['session_id'])
    in_place=root.resolve()==destination.resolve()
    if any(s['id']==m['session_id']for s in evidence.get('capture_sessions',[]))or(destination.exists()and not in_place):
        raise ValueError('Capture session already imported')
    paths = [project.root / p for p in ('working/current_scene.yaml', 'input/evidence.yaml', 'working/state.json')]
    paths.append(project.root / 'working/capture_import.json')
    previous = {p: p.read_bytes() if p.exists() else None for p in paths}
    try:
        return _import_session(project, root, max_skew_ns, loaded, evidence=evidence)
    except Exception:
        for p, data in previous.items():
            if data is None:
                p.unlink(missing_ok=True)
            else:
                p.write_bytes(data)
        if destination.exists()and not in_place:
            shutil.rmtree(destination)
        raise


def validate_joint_units(path, names, units):
    if Path(path).suffix.lower() == '.urdf':
        import xml.etree.ElementTree as ET
        kinds = {j.get('name'): 'm' if j.get('type') == 'prismatic' else 'rad' for j in ET.parse(path).findall('joint') if j.get('type') != 'fixed'}
    else:
        import mujoco
        model = mujoco.MjModel.from_xml_path(str(path))
        kinds = {mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, i): 'm' if model.jnt_type[i] == mujoco.mjtJoint.mjJNT_SLIDE else 'rad' for i in range(model.njnt)}
    if dict(zip(names, units)) != kinds:
        raise ValueError('Measured joint names/units do not match kinematic model')


def validate_model_files(root, manifest):
    """Every file the model can load must stay within the hashed dataset."""
    import xml.etree.ElementTree as ET
    root = Path(root).resolve()
    visited = set()

    def inspect(path, meshdir='', texturedir=''):
        path = Path(path).resolve()
        if not path.is_relative_to(root) or path.relative_to(root).as_posix() not in manifest['files']:
            raise ValueError('Unhashed or external robot dependency')
        if path in visited:
            return
        visited.add(path)
        tree = ET.parse(path)
        compiler = tree.find('compiler')
        if compiler is not None:
            meshdir = compiler.get('meshdir', compiler.get('assetdir', meshdir))
            texturedir = compiler.get('texturedir', compiler.get('assetdir', texturedir))
        for node in tree.iter():
            name = node.get('filename') or node.get('file')
            if not name:
                continue
            if Path(name).is_absolute() or '://' in name:
                raise ValueError('Absolute/URI robot dependencies are not portable')
            prefix = meshdir if node.tag == 'mesh' else texturedir if node.tag == 'texture' else ''
            dependency = (path.parent / prefix / name).resolve()
            if not dependency.is_relative_to(root) or dependency.relative_to(root).as_posix() not in manifest['files']:
                raise ValueError('Unhashed or external robot dependency')
            if dependency.suffix.lower() in ('.obj','.mtl'):
                from .export import verify_native_closure
                for part in verify_native_closure(root,dependency):
                    if part.relative_to(root).as_posix() not in manifest['files']:
                        raise ValueError('Unhashed robot material dependency')
            if node.tag == 'include':
                inspect(dependency, meshdir, texturedir)
    inspect(root / manifest['robot']['path'])


def legacy_static_reasons(manifest, events, timestamp):
    """Old continuous captures only; snapshots never require grasp/event annotations."""
    active = [e for e in events if e['timestamp_ns'] <= timestamp]
    moving = False
    reasons = []
    for event in active:
        if event['event'] in ('grasp', 'lift', 'place', 'release', 'object_moved'):
            moving = True
        if event['event'] == 'scene_reset':
            moving = False
    if moving:
        reasons.append('object_moved_without_tracked_object_state')
    if manifest['purpose'] == 'demonstration' and (not any((e['event'] in ('static_hold', 'pre_grasp') for e in active))):
        reasons.append('no_explicit_static_or_pregrasp_interval')
    return reasons


def snapshot_metadata(folder, *, metadata_sha=None):
    """Resolve a sealed Pair sidecar without altering the raw observation."""
    folder = Path(folder)
    raw = read(folder / 'metadata.json')
    marker = folder / 'pair-manifest.json'
    if marker.exists():
        record = read(marker)
        files = record['files']
        if (record.get('schema') != 'real2sim.capture-pair/1'
                or record['raw_metadata_sha256'] != (metadata_sha or sha(folder / 'metadata.json'))
                or 'pair.json' not in files or set(files).intersection(raw['files'])):
            raise ValueError('Changed or invalid Pair manifest')
        for name, digest in files.items():
            if sha(local_path(folder, name)) != digest:
                raise ValueError('Pair file hash changed: ' + name)
        raw['files'].update(files)
        raw['files'][marker.name] = sha(marker)
    return raw


def catalog_snapshot_metadata(folder, errors, *, metadata_sha=None):
    """A damaged optional Pair must not hide the sealed raw capture in a list."""
    try:
        return snapshot_metadata(folder, metadata_sha=metadata_sha)
    except FileNotFoundError:
        return read(folder/'metadata.json')
    except (*CATALOG_ERRORS,RuntimeError) as error:
        if not (folder/'pair-manifest.json').exists():
            raise
        errors.append(f'{folder}/pair-manifest.json: {error}')
        return read(folder/'metadata.json')


def load_snapshots(root, validation=(), scene_state=None, *, snapshot_ids=None, raw_only=False):
    """Read a committed dataset prefix. Its common assets and each snapshot are hashed."""
    return _load_snapshots(root, validation, scene_state, snapshot_ids=snapshot_ids, raw_only=raw_only)


def catalog_snapshots(root, errors):
    """List each observation independently, leaving model contents to load_session."""
    return load_session(root, catalog_errors=errors)


def _load_snapshots(root, validation, scene_state, *, errors=None, snapshot_ids=None, raw_only=False, manifest=None):
    root = Path(root).resolve()
    if manifest is None:
        manifest = read(root / 'capture_manifest.yaml')
    if manifest.get('schema') != 'real2sim.snapshot/1' or not (root / 'COMPLETE').is_file():
        raise ValueError('Incomplete snapshot dataset')
    policy=manifest.get('capture_policy','calibration')
    if policy not in('calibration','observation'):raise ValueError('Unknown snapshot capture policy')
    identifier(manifest['dataset_id'])
    if manifest['clock']['domain'] != 'host_monotonic_ns':
        raise ValueError('Explicit host monotonic timestamps required')
    names = manifest['joint_names']
    if len(set(names)) != len(names) or len(manifest['joint_units']) != len(names) or any((u not in ('rad', 'm') for u in manifest['joint_units'])):
        raise ValueError('Invalid measured joint units/order')
    if manifest['q_measured_source'] != 'physical_follower_feedback_converted_to_model':
        raise ValueError('Snapshot must contain actual measured feedback')
    for path, digest in manifest['files'].items():
        target = local_path(root,path)
        if errors is not None:
            target.stat()
        elif sha(target) != digest:
            raise ValueError('Snapshot common file hash mismatch: ' + path)
    if errors is None:
        validate_model_files(root, manifest)
        validate_joint_units(root / manifest['robot']['path'], names, manifest['joint_units'])
    mapping_contract(manifest)
    if errors is None:
        states = {row['scene_state_id'] for row in manifest['snapshots']}
        if not states:
            raise ValueError('Snapshot dataset has no committed observations')
        if scene_state is None:
            if len(states) != 1:
                raise ValueError('Choose --scene-state; different object layouts cannot share one static scene')
            scene_state = next(iter(states))
        identifier(scene_state)
        ids = [row['id'] for row in manifest['snapshots']]
        if len(set(ids)) != len(ids):
            raise ValueError('Duplicate snapshot IDs')
        selected = [row for row in manifest['snapshots'] if row['scene_state_id'] == scene_state]
        if not selected:
            raise ValueError('No snapshots in selected scene state')
        validation = set(validation)
        if validation - {r['id'] for r in selected}:
            raise ValueError('Unknown validation snapshot IDs')
    else:
        selected = list(catalog_rows(manifest, 'snapshots'))
        if not selected:
            raise ValueError('Snapshot dataset has no readable observations')
    if snapshot_ids is not None:
        selected = [row for row in selected if row['id'] in snapshot_ids]
        if {row['id'] for row in selected} != set(snapshot_ids):
            raise ValueError('Selected snapshot is missing from the archive')
    samples = []
    seen = set()
    for row in selected:
        try:
            if errors is not None:
                local_path(root, row['path']).stat()
            sample = _load_snapshot(root, manifest, row, scene_state, validation, policy, errors, raw_only=raw_only)
            if sample['id'] in seen:
                raise ValueError('Duplicate snapshot ID')
            seen.add(sample['id'])
            samples.append(sample)
        except FileNotFoundError:
            if errors is None:
                raise
        except (*CATALOG_ERRORS, RuntimeError, StopIteration) as error:
            if errors is None:
                raise
            errors.append(f"{root}/{row.get('path', '?')}: {error}")
    normalized = {**manifest, 'source_dataset_id': manifest['dataset_id'], 'session_id': manifest.get('session_id') or manifest['dataset_id'], 'group_id': manifest['dataset_id'], 'scene_state_id': scene_state, 'purpose': 'snapshot', 'split': 'train'}
    return (normalized, samples, [])



def _load_snapshot(root, manifest, row, scene_state, validation, policy, errors, *, raw_only=False):
    names = manifest['joint_names']
    if scene_state is None:
        scene_state = identifier(row['scene_state_id'])
    identifier(row['id'])
    folder = local_path(root, row['path'])
    metadata_sha = sha(folder / 'metadata.json')
    if not (folder / 'COMPLETE').is_file() or metadata_sha != row['metadata_sha256']:
        raise ValueError('Incomplete or changed snapshot metadata')
    raw = read(folder/'metadata.json')
    metadata = raw
    if not raw_only and (folder/'pair-manifest.json').exists():
        metadata = (snapshot_metadata(folder, metadata_sha=metadata_sha) if errors is None
                    else catalog_snapshot_metadata(folder, errors, metadata_sha=metadata_sha))
    if metadata['id'] != row['id'] or metadata['scene_state_id'] != scene_state:
        raise ValueError('Snapshot identity/state mismatch')
    for path, digest in raw['files'].items():
        if sha(local_path(folder, path)) != digest:
            raise ValueError('Snapshot file hash mismatch: ' + path)
    if 'state.json' not in metadata['files']:
        raise ValueError('Unhashed measured state')
    state = read(folder / 'state.json')
    if state.get('capture_policy','calibration')!=policy:raise ValueError('Snapshot observation policy changed')
    history = state['measured_samples']
    previous = -1
    for measured in history:
        q = np.asarray(measured['q_measured'], float)
        if q.shape != (len(names),) or not np.isfinite(q).all() or measured['timestamp_ns'] <= previous:
            raise ValueError('Invalid measured history')
        previous = measured['timestamp_ns']
    if not history:
        raise ValueError('Missing measured history')
    if not np.allclose(state['q_measured'], align(history, state['timestamp_ns'], names, manifest.get('discrete_joints', []))):
        raise ValueError('Snapshot feedback/history mismatch')
    if {i['camera'] for i in metadata['images']} != {c['id'] for c in manifest['cameras']}:
        raise ValueError('Missing snapshot camera stream')
    images = []
    sampling_ok = all(b['timestamp_ns'] - a['timestamp_ns'] <= 100_000_000
                      for a, b in zip(history, history[1:]))
    legacy_blur_rechecked = False
    quality_warnings = metadata.get('quality_warnings', [])
    blur_only = bool(quality_warnings and all(blur_advisory(warning) for warning in quality_warnings))
    for image in metadata['images']:
        image = copy.deepcopy(image)
        if image['path'] not in metadata['files']:
            raise ValueError('Unhashed snapshot image')
        camera = next((c for c in manifest['cameras'] if c['id'] == image['camera']))
        from PIL import Image
        with Image.open(local_path(folder, image['path'])) as rgb:
            if list(rgb.size) != image['resolution'] or image['resolution'] != camera['resolution']:
                raise ValueError('Snapshot image/calibration resolution mismatch')
        stamp = int(image['timestamp_ns'])
        if image['read_start_ns'] > stamp or abs(stamp - state['timestamp_ns']) > 100000000:
            raise ValueError('Snapshot camera timestamp skew exceeds limit')
        stability = state.get('real_stability', {})
        covered=bool(stability.get('stable')and image['read_start_ns']>=stability.get('window_start_ns',stamp+1)and stamp<=stability.get('window_end_ns',0))
        if not covered and policy=='calibration':
            raise ValueError('Snapshot not covered by stable measured feedback')
        if not covered:
            image['eligible'] = False
        elif (sampling_ok and blur_only and image.get('eligible') is False and not image.get('stale')
              and f"{image['camera']}: blurred or textureless image; excluded from calibration"
              in metadata.get('quality_warnings', [])):
            # The old writer stored a single eligibility bit for both coverage and blur.
            image['eligible'] = True
            legacy_blur_rechecked = True
        q = align(history, image['timestamp_ns'], names, manifest.get('discrete_joints', []))
        if not np.allclose(q, image['q_measured'], atol=1e-08):
            raise ValueError('Camera-aligned measured q changed')
        image['path'] = (folder / image['path']).relative_to(root).as_posix()
        image['sequence'] = row['id']
        if not raw_only and 'pair.json' in metadata['files']:
            pair = read(folder / 'pair.json')
            if pair.get('schema') != 'real2sim.paired-observation/1' or pair.get('meaning') != 'historical_runtime_baseline_not_ground_truth':
                raise ValueError('Invalid paired observation')
            if (folder/'pair-manifest.json').exists() and (
                    pair.get('measured_q_rad') != state['q_measured']
                    or pair.get('source_capture_timestamp_ns') != state['timestamp_ns']
                    or (manifest.get('pair_scene_identity') is not None and pair.get('scene_identity') != manifest['pair_scene_identity'])):
                raise ValueError('Pair differs from original observation or Scene')
            baseline = pair['sim_images'][image['camera']]
            if baseline not in metadata['files']:
                raise ValueError('Unhashed runtime baseline')
            if pair_rectification(pair, image['camera'], image['resolution']) is not None:
                real_rectified = pair.get('rectified_real_images', {}).get(image['camera'])
                if real_rectified not in metadata['files']:
                    raise ValueError('Unhashed rectified Real image')
                with Image.open(local_path(folder, real_rectified)) as rgb:
                    if list(rgb.size) != image['resolution']:
                        raise ValueError('Rectified Real image resolution mismatch')
            with Image.open(local_path(folder, baseline)) as rgb:
                if list(rgb.size) != image['resolution']:
                    raise ValueError('Runtime baseline resolution mismatch')
            image['runtime_baseline']=baseline_from_pair(pair,path=(folder/baseline).relative_to(root).as_posix(),sha256=metadata['files'][baseline],
                pair_path=(folder/'pair.json').relative_to(root).as_posix(),pair_sha256=metadata['files']['pair.json'])
        images.append(image)
    raw_eligible = sampling_ok and all(i.get('eligible', False) and not i.get('stale') for i in images)
    eligible = raw_eligible
    for image in images:
        baseline = image.get('runtime_baseline')
        if baseline:
            quality = baseline['quality']
            pair_eligible = pair_quality_eligible(quality, raw_eligible=raw_eligible)
            legacy_blur_rechecked |= pair_eligible and quality['eligible'] is False
            eligible &= pair_eligible
    quality = {'eligible_for_calibration': eligible}
    if eligible and legacy_blur_rechecked:
        quality['legacy_blur_rechecked'] = True
    files = {(folder / key).relative_to(root).as_posix(): value
             for key, value in {**metadata['files'], 'metadata.json':metadata_sha}.items()}
    return {'id': row['id'], 'files':files, 'timestamp_ns': state['timestamp_ns'], 'q_measured': state['q_measured'], 'measured_history': history, 'quality': quality, 'images': images, 'metadata_path': (folder / 'metadata.json').relative_to(root).as_posix(), 'split': 'validation' if row['id'] in validation else 'train', 'group_id': manifest['dataset_id'] + '_' + row['id'],
            'historical_pair_present': (folder/'pair.json').exists() or (folder/'pair-manifest.json').exists()}


def import_snapshots(project, root, validation=(), scene_state=None, paired=False, reconciliation=None, include_flagged_reason=None, *, evidence=None):
    """Import snapshots. Supplied evidence must be pruned under the caller's current Project lock."""
    from .candidate import exclusive
    with exclusive(project):
        return _import_snapshots_transaction(
            project, root, validation, scene_state, paired, reconciliation, include_flagged_reason,
            evidence=evidence,
        )


def _import_snapshots_transaction(project, root, validation=(), scene_state=None, paired=False, reconciliation=None, include_flagged_reason=None, *, evidence=None):
    project.require_writable()
    import fcntl
    root = Path(root).resolve()
    lock = root / '.capture.lock'
    from contextlib import nullcontext
    with lock.open('r') if lock.exists() else nullcontext(None) as stream:
        if stream is not None:
            fcntl.flock(stream, fcntl.LOCK_SH)
        m, samples, events = load_snapshots(root, validation, scene_state)
        if paired:
            if not all(i.get('runtime_baseline') for sample in samples for i in sample['images']):
                raise ValueError('Selected observations must all contain paired runtime baselines')
            m['paired_evidence'] = True
        if include_flagged_reason:
            if not paired:
                raise ValueError('Flag override is only for explicit paired evidence review')
            m['quality_override'] = str(include_flagged_reason)
        if reconciliation:
            m['calibration_reconciliation'] = str(reconciliation)
        if evidence is None:
            evidence = project.read_evidence(resolve=False, live_only=True)
        existing = evidence['images']
        dataset = m['source_dataset_id']
        sessions = evidence.get('capture_sessions', [])
        archive_datasets = {row['path']: row.get('dataset_id') for row in sessions}
        by_snapshot = {}
        used_ids = {row.get('id') for row in existing}
        for row in existing:
            snapshot, camera = row.get('snapshot_id'), row.get('camera')
            if not snapshot or not camera:
                continue
            source = archive_datasets.get(row.get('capture_manifest')) or row.get('source_dataset_id')
            known_ids = {_capture_view_id(dataset, snapshot, camera), f'{dataset}_{snapshot}_{camera}'}
            if source == dataset or (source is None and row.get('id') in known_ids):
                by_snapshot.setdefault(snapshot, []).append(row)
        new = []
        for sample in samples:
            snapshot = sample['id']
            previous = by_snapshot.get(snapshot, ())
            if previous:
                if any((i['split'] != sample['split'] for i in previous)):
                    raise ValueError('Cannot reassign imported snapshot split; use a new project before fitting')
                incoming = {image['camera']: sample['files'][image['path']] for image in sample['images']}
                if any(row['sha256'] != incoming.get(row['camera']) for row in previous):
                    raise ValueError('Imported snapshot RGB identity changed')
                continue
            ids = {_capture_view_id(dataset, snapshot, image['camera']) for image in sample['images']}
            if ids & used_ids:
                raise ValueError('Capture view ID collides with a different snapshot identity')
            used_ids.update(ids)
            new.append(sample)
        if not new:
            raise ValueError('No new snapshots to import')
        prior = [row for row in sessions if row['id'] == m['session_id']]
        if prior and all(row.get('dataset_id') == dataset for row in prior):
            # A newer external archive may declare the same session ID. Keep
            # the original copied manifest and give this import its own record.
            if root.is_relative_to((project.root / 'input/captures').resolve()):
                raise ValueError('Registered snapshot archive has changed; import from a separate source directory')
            names = {row['id'] for row in sessions}
            number = 2
            while f"{m['session_id']}_{number}" in names:
                number += 1
            m['session_id'] += f'_{number}'
        representatives = [(np.asarray(i['q_measured']), i['group_id'], i['split']) for i in existing if i.get('eligible') and i.get('q_measured')]
        for sample in new:
            q = np.asarray(sample['q_measured'])
            for pose, group, split in representatives:
                if pose.shape == q.shape and np.max(np.abs(pose - q)) < 0.01:
                    if split != sample['split']:
                        raise ValueError('Train/validation contains the same or near-identical measured pose')
                    sample['group_id'] = group
            representatives.append((q, sample['group_id'], sample['split']))
        return import_session(project, root, loaded=(m, new, events),evidence=evidence)


def import_paired(project, root, validation=(), scene_state=None, reconciliation=None, include_flagged_reason=None):
    project.require_writable()
    'Reuse Snapshot ingestion; runtime RGB is diagnostic evidence, never truth.'
    if not project.scene.get('robot_model'):
        raise ValueError('Import paired evidence into the existing reconstructed project')
    return import_snapshots(project, root, validation, scene_state, paired=True, reconciliation=reconciliation, include_flagged_reason=include_flagged_reason)

