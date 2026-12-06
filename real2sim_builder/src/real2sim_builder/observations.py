"""Candidate-local image proposals reviewed by Codex, never measured evidence."""
import copy
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps

from .files import CATALOG_ERRORS, read, sha, write
from .scene import identifier, local_path


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _scene_digest(scene):
    return _digest({k: v for k, v in scene.items() if k != 'derived_observations'})


def _record_observation_usage(project, rows, scene, purpose, *, holdout=False):
    rows = [row for row in rows if row.get('id')]
    if rows:
        identities = sorted({row['id'] for row in rows})
        journal = project.root/'working/calibration_holdout_usage.jsonl'
        with journal.open('a') as stream:
            stream.write(json.dumps({
                'target':purpose, 'holdout_observations':identities if holdout else [],
                'exposed_observations':identities,
                'exposed_groups':sorted({row['group_id'] for row in rows if row.get('group_id')}),
                'exposed_image_sha256':sorted({row['sha256'] for row in rows if row.get('sha256')}),
                'scene_sha256':_scene_digest(scene), 'independent_verification':False,
            },allow_nan=False)+'\n')


def _record_holdout_usage(project, images, scene, purpose):
    """Track comparison inputs before their evaluation can influence fitting."""
    _record_observation_usage(project, (
        row for row in images if row.get('eligible') is not False and row.get('split') == 'validation'
    ), scene, purpose, holdout=True)


def input_images(project,scene_state=None,*,image_ids=None,raw_image_ids=()):
    """Identity-checked RGB inputs, including unregistered external views."""
    images=[i for i in project.read_evidence(resolve=False,raw_image_ids=raw_image_ids)['images']
            if i.get('id') and i.get('scene_state_id') and i.get('role') not in ('model_reference','sdk_reference')
            and (image_ids is None or i['id'] in image_ids)]
    states = {i.get('scene_state_id') for i in images if i.get('scene_state_id')}
    if scene_state is None:
        if len(states) != 1:
            return [], None, ['Choose one scene_state_id from registered RGB inputs']
        scene_state = next(iter(states))
    identifier(scene_state)
    images = [i for i in images if i.get('scene_state_id') == scene_state
              and (image_ids is None or i['id'] in image_ids)]
    from .capture import resolve_baseline_references
    images = resolve_baseline_references(project, {'images': images})['images']
    for image in images:
        path = local_path(project.root, image['path'])
        if not image.get('sha256') or sha(path) != image['sha256']:
            raise ValueError('Registered image SHA mismatch: ' + image['id'])
        if image.get('q_measured')is not None:
            q=np.asarray(image['q_measured'],float)
            if q.shape!=(len(image['joint_names']),)or not np.isfinite(q).all():raise ValueError('Invalid measured joints: '+image['id'])
        if camera_type(image)=='wrist'and image.get('q_measured')is None:raise ValueError('Wrist image requires measured q: '+image['id'])
    train={i['sha256']for i in images if i.get('split')=='train'}
    held={i['sha256']for i in images if i.get('split')=='validation'}
    if train&held:raise ValueError('Train/holdout source-image leakage')
    if {i['group_id']for i in images if i.get('split')=='train'}&{i['group_id']for i in images if i.get('split')=='validation'}:
        raise ValueError('Train/holdout observation-group leakage')
    return images,scene_state,[]if images else['No registered RGB inputs in this layout']


def camera_type(image):
    kind=image['camera_type']if 'camera_type'in image else 'wrist'if image['camera']=='wrist'else'side'if image['camera']=='side'else'external'
    if kind not in('side','wrist','external'):raise ValueError('Camera type must be side, wrist or external')
    return kind


def source_record_digest(image):
    return image.get('_source_record_sha256')or _digest(image)


def alignment_observation(scene, original):
    """A per-fit observation view. Archived q, model identity and split remain immutable."""
    model=(scene or {}).get('robot_model') or {}
    binding=model.get('capture_kinematics')
    held=(scene or {}).get('reconstruction_state',{}).get('alignment_validation_image_ids',[])
    if not binding and original.get('id') not in held:
        return original
    row=dict(original, _source_record_sha256=source_record_digest(original))
    if row.get('id') in held:
        row['split']='validation'
    if not binding or row.get('q_measured') is None:
        return row
    names=row['joint_names']
    target_names=model['joint_names']
    if (row.get('robot_model_sha256')!=binding['source_model_sha256']
            or model['model_sha256']!=binding['target_model_sha256']
            or row.get('mapping_sha256')!=binding['mapping_sha256']
            or model.get('mapping',{}).get('sha256')!=binding['mapping_sha256']
            or names!=binding['source_joint_names'] or target_names!=binding['target_joint_names']
            or len(set(names))!=len(names) or sorted(names)!=sorted(target_names)
            or row.get('joint_units')!=['rad']*len(names)):
        raise ValueError('Capture does not match verified named-radian Rig binding')
    named=dict(zip(names,row['q_measured'],strict=True))
    row.update(q_measured=[named[n] for n in target_names],joint_names=list(target_names),
               robot_model_sha256=model['model_sha256'],capture_robot_model_sha256=binding['source_model_sha256'])
    return row


def rechecked_blur_images(project, images):
    """Resolve the legacy combined quality flag against the registered snapshot."""
    from .capture import load_snapshots

    pending = [image for image in images
               if image.get('capture_manifest') and image.get('snapshot_id')
               and 'capture_quality_not_static' in view_quality_reasons(image)]
    if not pending:
        return set()
    sessions = {row['path']: row['sha256'] for row in
                project.read_evidence(resolve=False).get('capture_sessions', [])}
    archives = {}
    verified = set()
    for image in pending:
        key = image['capture_manifest'], image['scene_state_id'], image['snapshot_id']
        if key not in archives:
            archives[key] = {}
            try:
                manifest = local_path(project.root, key[0])
                if sha(manifest) != sessions.get(key[0]):
                    continue
                _, samples, _ = load_snapshots(manifest.parent, scene_state=key[1], snapshot_ids={key[2]})
            except (*CATALOG_ERRORS, RuntimeError, StopIteration):
                continue
            archives[key] = {
                (sample['id'], row['camera']): (
                    (manifest.parent / row['path']).relative_to(project.root).as_posix(),
                    row['timestamp_ns'], row['q_measured'])
                for sample in samples if sample['quality'].get('legacy_blur_rechecked')
                for row in sample['images']
            }
        archived = archives[key].get((image['snapshot_id'], image['camera']))
        if archived == (image['path'], image['timestamp_ns'], image.get('q_measured')):
            verified.add(image['id'])
    return verified


def view_quality_reasons(image, *, rechecked=()):
    """Return blocking reasons for a view whose camera can be registered."""
    if image.get('quality_override'):return []
    ignored = {'unbound_capture_calibration', 'Camera-to-World registration required',
               'blur_or_textureless_image'}
    if image.get('id') in rechecked:
        ignored.add('capture_quality_not_static')
    return [r for r in image.get('capture_quality_reasons', image.get('exclusion_reasons', []))
            if r not in ignored]


def registered_images(project,scene_state=None,*,scene=None):
    joint=scene_state is None
    scene_state=scene_state or(scene or{}).get('reconstruction_state',{}).get('id')
    scope = (scene or {}).get('reconstruction_state', {})
    selected = scope.get('alignment_image_ids')
    if selected is not None:
        selected = set(selected) | set(scope.get('alignment_validation_image_ids', []))
    images,state,needs=input_images(project,scene_state,image_ids=selected,
                                   raw_image_ids=scope.get('fresh_render_image_ids', ()));result=[]
    registrations=(scene or{}).get('view_registrations',{})
    if joint:
        extra={key for key,r in registrations.items()if r.get('use_for_joint_fitting')}
        for layout in sorted({i['scene_state_id']for i in project.read_evidence(resolve=False)['images']if i.get('id')in extra}):
            rows,_,_=input_images(project,layout,image_ids=extra)
            images.extend(i for i in rows if i['id']in extra and i['id']not in{r['id']for r in images})
        if {i['sha256']for i in images if i['split']=='train'}&{i['sha256']for i in images if i['split']=='validation'}or {i['group_id']for i in images if i['split']=='train'}&{i['group_id']for i in images if i['split']=='validation'}:
            raise ValueError('Joint photo/sensor train/holdout leakage')
    rechecked = rechecked_blur_images(project, images)
    for original in images:
        if selected is not None and original['id'] not in selected:continue
        image=copy.deepcopy(original);registration=registrations.get(image['id'])
        if registration:
            if registration['source_image_sha256']!=image['sha256']or registration['image_record_sha256']!=_digest(original):raise ValueError('View registration source changed')
            from .scene import camera_calibration_signature
            cam=next(c for c in scene['cameras']if c['id']==image['camera'])
            if registration.get('camera_signature')!=camera_calibration_signature(scene,cam):raise ValueError('View registration Camera calibration changed; register again')
            image['_source_record_sha256']=_digest(original)
            image['eligible']=registration['status']in('REGISTERED_ESTIMATED','REGISTERED_CALIBRATED')and not view_quality_reasons(original,rechecked=rechecked)
            image['registration_status']=registration['status']
            image['comparison_scope']=registration.get('comparison_scope','full_scene')
        if image.get('eligible')is True:result.append(alignment_observation(scene,image))
    return result,state,needs or([]if result else['No World-registered eligible views in this layout'])


def landmark_in_scope(scene, image, landmark):
    """Other layouts can constrain the robot, never the static prop poses."""
    if image.get('comparison_scope')!='robot_context_only':
        return True
    if landmark.get('object'):
        obj=next((obj for obj in scene['objects'] if obj['id']==landmark['object']), {})
        return bool(obj.get('link') or obj.get('robot_attachment') or obj.get('role')=='reference_robot')
    frame=landmark.get('frame','world')
    return frame=='robot_base' or frame.startswith('robot_link_')


def register_image(project,path,*,camera,camera_type,scene_state,split='train',timestamp=None,observed_objects=(),joint_record=None,role='scene_photo'):
    """Register RGB identity and its declared static layout; never synthesize q/pose."""
    from .evidence import add_image
    identifier(camera);identifier(scene_state)
    if camera_type not in('side','wrist','external'):raise ValueError('Unknown camera type')
    if split not in('train','validation'):raise ValueError('Invalid image split')
    if timestamp is not None and not np.isfinite(timestamp):raise ValueError('Finite image timestamp required')
    if camera_type=='wrist':
        if not joint_record or any(k not in joint_record for k in('q_measured','joint_names','mapping_sha256','robot_model_sha256','image_timestamp_ns','joint_timestamp_ns')):
            raise ValueError('Wrist requires measured q, mapping identity and image/joint timestamps; use Capture import')
        q=np.asarray(joint_record['q_measured'],float)
        if q.shape!=(len(joint_record['joint_names']),)or not np.isfinite(q).all()or joint_record.get('joint_units')!=['rad']*len(q):raise ValueError('Wrist measured model-radian mapping required')
        if abs(joint_record['image_timestamp_ns']-joint_record['joint_timestamp_ns'])>100_000_000:raise ValueError('Wrist image/joint skew exceeds 100ms')
        import re
        if any(not re.fullmatch('[0-9a-f]{64}',str(joint_record[key]))for key in('mapping_sha256','robot_model_sha256')):
            raise ValueError('Wrist requires actual model and mapping SHA256 identities')
    path=Path(path).resolve();digest=sha(path)
    evidence=project.read_evidence(resolve=False, live_only=True)
    sampled = next((row for row in evidence['images']
                    if row.get('source_video_sha256') and row['camera'] == camera
                    and project.root / row['path'] == path), None)
    old = sampled or next((i for i in evidence['images']if i.get('sha256')==digest and i['camera']==camera),None)
    if old and old.get('scene_state_id')and old['scene_state_id']!=scene_state:raise ValueError('The same image cannot be relabelled into another layout')
    if old and(old.get('session_id')or old.get('snapshot_id')):
        if old['split']!=split:raise ValueError('Image already registered as Capture; retain its original split/metadata')
        return copy.deepcopy(old)
    if old and old.get('camera_type'):
        if old['camera_type']!=camera_type or old['split']!=split or old.get('observed_objects',[])!=list(observed_objects):
            raise ValueError('Image already registered with different metadata; keep the original registration')
        if joint_record and any(old.get(key)!=val for key,val in joint_record.items()):
            raise ValueError('Image already registered with different measured joints; retain original metadata')
        return copy.deepcopy(old)
    row = sampled or add_image(project,path,camera,split,timestamp,context_only=True,role=role)
    evidence=project.read_evidence(resolve=False)
    record=next(i for i in evidence['images']if i['path']==row['path']and i['camera']==camera)
    from PIL import Image
    with Image.open(path)as raw:orientation=raw.getexif().get(274,1)
    video_sha = record.get('source_video_sha256')
    image_id = f"{camera}_video_{video_sha[:16]}_{record['video_frame_index']}" if video_sha else camera+'_'+digest[:20]
    record.update(exif_orientation=orientation,id=image_id,camera_type=camera_type,physical_camera_id=camera,scene_state_id=scene_state,
                  group_id='video_'+video_sha if video_sha else image_id,observed_objects=list(observed_objects),q_measured=None,
                  registration_status='UNREGISTERED',eligible=False,exclusion_reasons=['Camera-to-World registration required'])
    if joint_record:
        for key in('q_measured','joint_names','joint_units','mapping_sha256','robot_model_sha256','image_timestamp_ns','joint_timestamp_ns'):
            record[key]=copy.deepcopy(joint_record[key])
    project.write_evidence(evidence)
    return copy.deepcopy(record)


def register_sources(project,paths,**metadata):
    """Register photos or sampled external video with one shared video group."""
    from .evidence import copy_input,add_video,extract_videos
    from .candidate import exclusive
    rows=[]
    with exclusive(project):
        for path in paths:
            path=Path(path)
            if path.suffix.lower()not in('.mp4','.mov','.avi'):
                rows.append(register_image(project,path,**metadata));continue
            if metadata['camera_type']=='wrist':raise ValueError('Wrist video requires synchronized measured-q Capture import')
            relative=copy_input(project,path);digest=sha(project.root/relative)
            if not any(v['path']==relative and v['camera']==metadata['camera']for v in project.evidence['videos']):
                add_video(project,path,camera=metadata['camera'],split=metadata.get('split','train'))
            extract_videos(project,paths={relative})
            frames=[r for r in project.evidence['images']if r.get('source_video_sha256')==digest and r['camera']==metadata['camera']]
            for frame in frames:rows.append(register_image(project,project.root/frame['path'],**metadata))
    return rows


def register_views(candidate,anchors=None,*,scene_state=None,scene=None,persist=True):
    """Metric PnP for external views; calibrated fixed/mounted cameras stay fixed."""
    from .candidate import exclusive
    from .calibration.registration import camera_from_anchors
    from .scene import frame_world,value,world_pose
    anchors=anchors or{}
    with exclusive(candidate.project):
        candidate.require_open();scene=copy.deepcopy(scene)if scene is not None else candidate.scene;images,state,needs=input_images(candidate.project,scene_state)
        if scene.get('reconstruction_state',{}).get('id',state)!=state:raise ValueError('Use one Candidate per static layout')
        cameras={c['id']:c for c in scene['cameras']};registrations=copy.deepcopy(scene.get('view_registrations',{}));rows=[]
        for image in images:
            cam=cameras.get(image['camera']);binding=anchors.get(image['id'],{})
            if cam is None or any(cam[k]['value']is None for k in('K','distortion')):
                needs.append(image['id']+': known Camera Intrinsics/distortion or a separately assessed intrinsic estimate required');continue
            from .cameras import camera_pixels
            try:pixel_affine,optical_rotation=camera_pixels(cam,image)
            except ValueError as error:needs.append(image['id']+': '+str(error));continue
            kind=camera_type(image)
            prior=registrations.get(image['id'])
            if not binding and prior and prior['status']in('REGISTERED_ESTIMATED','REGISTERED_CALIBRATED'):
                from .scene import camera_calibration_signature
                if prior['source_image_sha256']!=image['sha256']or prior['image_record_sha256']!=_digest(image)or prior['camera_signature']!=camera_calibration_signature(scene,cam):
                    raise ValueError('Camera registration is stale; initialize again')
                rows.append(prior);continue
            calibrated=all(cam[k]['provenance']in('measured','calibrated')for k in('K','pose','distortion'))
            if kind in('side','wrist'):
                if not calibrated:
                    needs.append(image['id']+': verified fixed Camera or Wrist mount calibration required');continue
                if kind=='wrist':
                    model=scene.get('robot_model',{})
                    if image.get('joint_names')!=model.get('joint_names')or not model.get('mapping',{}).get('sha256'):
                        needs.append(image['id']+': verified measured-q model mapping required');continue
                    from .capture import mapping_contract
                    mapping_contract({'joint_mapping':model['mapping'],'joint_names':model['joint_names'],
                        'joint_units':['rad']*len(model['joint_names']),'robot':model,'source_robot_sha256':model.get('source_robot_sha256')})
                    if sha(local_path(candidate.project.root,model['path']))!=model['model_sha256']:raise ValueError('Wrist Robot model changed')
                    if image.get('mapping_sha256',model['mapping']['sha256'])!=model['mapping']['sha256']or image.get('robot_model_sha256',model['model_sha256'])!=model['model_sha256']:
                        raise ValueError('Wrist measured q belongs to a different model or mapping')
                pose=None;status='REGISTERED_CALIBRATED';report={'source':'existing Camera calibration'}
            else:
                if binding.get('source')not in('measured','calibrated')or not binding.get('evidence'):
                    needs.append(image['id']+': metric World anchors are required; Geometry pose alone is not registration');continue
                pixels=np.asarray(binding.get('uv_px',[]),float).reshape(-1,2)
                sensor=np.c_[pixels,np.ones(len(pixels))]@np.linalg.inv(pixel_affine).T
                report=camera_from_anchors(binding.get('world_points_m',[]),(sensor[:,:2]/sensor[:,2:]).tolist(),cam['K']['value'],cam['distortion']['value'])
                if report['status']!='ESTIMATED':needs.extend(image['id']+': '+n for n in report['needs']);continue
                pose=np.asarray(report['T_world_camera']);pose[:3,:3]=pose[:3,:3]@optical_rotation.T
                pose=pose.tolist();status='REGISTERED_ESTIMATED'
            from .scene import camera_calibration_signature
            row={'image_id':image['id'],'source_image_sha256':image['sha256'],'image_record_sha256':_digest(image),
                 'scene_state_id':state,'camera_type':kind,'camera':image['camera'],'status':status,'T_world_camera':pose,
                 'camera_signature':camera_calibration_signature(scene,cam),'pixel_from_camera':pixel_affine.tolist(),'optical_from_camera':optical_rotation.tolist(),'metric_anchors':copy.deepcopy(binding),
                 'calibration_evidence':binding.get('evidence',cam['pose'].get('evidence',[])),
                 'metric_scale_verified':True,'provenance':'derived','physical_verified':False,'report':report}
            registrations[image['id']]=row;rows.append(row)
        if rows:
            scene['view_registrations']=registrations;scene['reconstruction_state']={'id':state,'static_layout_verified':False}
            if persist:candidate.save(scene)
        report={'status':'REGISTERED_ESTIMATED'if rows and not needs else'NEEDS_MORE_DATA','views':rows,'needs':needs,'scene_state_id':state,'physical_verified':False}
        if not persist:report['scene']=scene
        return report


def annotation_evidence(project, scene, *, include_selection_guards=False, include_partial_model=False):
    """Merge an approved Candidate layer for readers; leave input/evidence.yaml intact."""
    result = copy.deepcopy(project.scene_evidence(scene))
    layer = scene.get('derived_observations', {})
    images = {i.get('id'): i for i in result['images'] if i.get('id')}
    for row in layer.get('sources', []):
        image = images.get(row['image_id'])
        if image is None or image['sha256'] != row['source_image_sha256']:
            raise ValueError('Approved observation source identity changed')
        if (image.get('scene_state_id') != row['scene_state_id']
                or _digest(image) != row['image_record_sha256']
                or sha(local_path(project.root, image['path'])) != image['sha256']):
            raise ValueError('Approved observation layout/image changed')
    for row in layer.get('masks', []):
        if sha(local_path(project.root, row['path'])) != row['sha256']:
            raise ValueError('Approved mask changed')
    for kind in ('landmarks', 'masks'):
        geometry = {obj['id']:landmark_geometry_digest(obj)
                    for obj in scene['objects']} if kind=='landmarks' else {}
        annotations = [r for r in layer.get(kind, [])
                       if (include_partial_model or r.get('geometry_basis') not in ('partially_measured_model','agent_visual_model'))
                       and ('geometry_sha256' not in r or r['geometry_sha256']==geometry.get(r['object']))]
        result.setdefault(kind, []).extend(copy.deepcopy(annotations))
    if scene.get('view_registrations'):
        registered,_,_=registered_images(project,scene=scene)
        active={i['id']:i for i in registered}
        result['images']=[active.get(i.get('id'),i)for i in result['images']]
    selected = scene.get('reconstruction_state',{}).get('alignment_image_ids')
    if selected is not None:
        if include_selection_guards:
            selected = set(selected) | set(scene['reconstruction_state'].get('alignment_validation_image_ids', []))
        result['images']=[i for i in result['images'] if i.get('id') in selected]
        selected_paths={i['path'] for i in result['images']}
        result['landmarks']=[r for r in result['landmarks'] if r.get('observation') in selected]
        result['masks']=[r for r in result.get('masks',[])
                         if (r['observation'] in selected if r.get('observation') else r['image'] in selected_paths)]
    return result


def _patterns(gray, config):
    if not config:
        return []
    aruco = getattr(cv2, 'aruco', None)
    if aruco is None:
        return []
    dictionary = aruco.getPredefinedDictionary(getattr(aruco, config['dictionary']))
    if config['type'] == 'aruco':
        corners, ids, _ = aruco.ArucoDetector(dictionary).detectMarkers(gray)
        return [] if ids is None else [(f'aruco_{int(n)}_corner_{j}', p.tolist(),
                                        config.get('object_ids', {}).get(str(int(n))))
                                       for points, n in zip(corners, ids.ravel())
                                       for j, p in enumerate(points.reshape(-1, 2))]
    if config['type'] == 'charuco':
        board = aruco.CharucoBoard(tuple(config['squares']), config['square_length_m'],
                                  config['marker_length_m'], dictionary)
        corners, ids, _, _ = aruco.CharucoDetector(board).detectBoard(gray)
        return [] if ids is None else [(f'charuco_corner_{int(n)}', p.tolist(), config.get('object_id'))
                                       for p, n in zip(corners.reshape(-1, 2), ids.ravel())]
    raise ValueError('Pattern must explicitly be aruco or charuco')


def _image_proposals(rgb, scene, options):
    """Color components and rim/quad suggestions carry hints, not semantic certainty."""
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    rows = []
    for obj in scene['objects']:
        if obj['role'] not in ('manipulable_object', 'receptacle', 'workspace', 'reference_robot'):
            continue
        spec = options.get('objects', {}).get(obj['id'], {})
        roi = np.zeros(rgb.shape[:2], np.uint8)
        x, y, w, h = spec.get('roi_xywh', [0, 0, rgb.shape[1], rgb.shape[0]])
        if not (0 <= x < x + w <= rgb.shape[1] and 0 <= y < y + h <= rgb.shape[0]):
            raise ValueError('ROI must be inside the original image')
        roi[y:y+h, x:x+w] = 1
        color = obj.get('color', {}).get('value')
        if color is not None:
            sample = np.uint8(np.clip(np.array(color) * 255, 0, 255)).reshape(1, 1, 3)
            hue, saturation, _ = cv2.cvtColor(sample, cv2.COLOR_RGB2HSV)[0, 0]
            if saturation > 50:
                delta = abs(hsv[:, :, 0].astype(int) - int(hue))
                mask = ((np.minimum(delta, 180-delta) <= spec.get('hue_radius', 12))
                        & (hsv[:, :, 1] > 50) & (hsv[:, :, 2] > 35) & (roi > 0)).astype('uint8')
                mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
                mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
                count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
                indices = sorted(range(1, count), key=lambda i: int(stats[i, 4]), reverse=True)
                for index in indices[:options.get('max_components', 3)]:
                    if stats[index, 4] < options.get('min_area_px', 50):
                        continue
                    component = np.uint8(labels == index)
                    contour, _ = cv2.findContours(component, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                    contour = max(contour, key=cv2.contourArea)
                    quad = cv2.approxPolyDP(contour, .025 * cv2.arcLength(contour, True), True)
                    rows.append({'object_hint': obj['id'], 'feature_id': 'visible_color_component',
                                 'mask': component, 'mask_kind': 'silhouette',
                                 'bbox_xywh': stats[index, :4].tolist(), 'detector': 'hsv_component',
                                 'confidence': .5, 'corner_candidates_px': quad[:, 0].tolist()
                                 if len(quad) == 4 else [], 'corner_order_verified': False})
        if obj['role'] not in ('receptacle', 'workspace'):
            continue
        edges = cv2.Canny(rgb, 70, 160) * roi
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:options.get('max_components', 3)]:
            if cv2.contourArea(contour) < options.get('min_area_px', 50):
                continue
            if obj['role'] == 'receptacle' and len(contour) >= 12:
                ellipse = cv2.fitEllipse(contour)
                mask = np.zeros(rgb.shape[:2], np.uint8)
                cv2.ellipse(mask, ellipse, 1, 2)
                mask *= roi
                rows.append({'object_hint': obj['id'], 'feature_id': 'rim_candidate', 'mask': mask,
                             'mask_kind': 'visible_rim', 'ellipse': ellipse, 'detector': 'edge_ellipse',
                             'confidence': .3, 'inspection_only': True})
            elif obj['role'] == 'workspace':
                quad = cv2.approxPolyDP(contour, .02 * cv2.arcLength(contour, True), True)
                if len(quad) == 4:
                    rows.append({'object_hint': obj['id'], 'feature_id': 'paper_quad_candidate',
                                 'corner_candidates_px': quad[:, 0].tolist(), 'detector': 'edge_quad',
                                 'confidence': .3, 'corner_order_verified': False, 'inspection_only': True})
    return rows


def propose_observations(project, *, scene_state=None, options=None, candidate=None):
    from .candidate import Candidate, exclusive
    options = copy.deepcopy(options or {})
    name = candidate or 'auto_observations'
    identifier(name)
    c = Candidate(project, name) if (project.root/'scratch/agent'/name/'candidate.json').exists() else Candidate.create(project, name)
    with exclusive(project):
        c.require_open()
        images, state, needs = registered_images(project, scene_state,scene=c.scene)
        images = [row for row in images if row['split'] == 'train']
        if 'observation_ids' in options:
            requested=set(options['observation_ids'])
            images=[row for row in images if row['id'] in requested and row['split']=='train']
            if {row['id'] for row in images}!=requested:
                raise ValueError('Feature proposals require eligible training observations')
        scene = c.scene
        payload = {'images': images, 'options': options, 'scene': _scene_digest(scene), 'scene_state_id': state,
                   'rgb_grid': 'exif_transposed'}
        digest = _digest(payload)
        folder = c.root/'observations'/digest[:20]
        path = folder/'proposals.json'
        if path.exists():
            return read(path)
        proposals = []
        for image in images:
            with Image.open(local_path(project.root, image['path'])) as source:
                rgb = np.asarray(ImageOps.exif_transpose(source).convert('RGB'))
            if list(rgb.shape[1::-1]) != image['resolution']:
                raise ValueError('Image resolution changed')
            preview = Image.fromarray(rgb)
            draw = ImageDraw.Draw(preview)
            image_options = copy.deepcopy(options)
            image_options['objects'] = {**options.get('objects', {}),
                                        **options.get('images', {}).get(image['id'], {}).get('objects', {})}
            raw = _image_proposals(rgb, scene, image_options) if options.get('automatic_diagnostics') else []
            corners = []
            for row in raw:
                for index, uv in enumerate(row.get('corner_candidates_px', [])):
                    corners.append({'object_hint': row['object_hint'], 'feature_id': row['feature_id']+f'_corner_{index}',
                                    'uv_px': uv, 'detector': row['detector'], 'confidence': row['confidence'],
                                    'corner_order_verified': False})
            raw.extend(corners)
            pattern = options.get('pattern')
            if pattern and getattr(cv2, 'aruco', None) is None:
                needs.append('OpenCV aruco module unavailable; no pattern detector was run')
            raw.extend({'feature_id': feature, 'uv_px': uv, 'object_hint': hint,
                        'detector': pattern['type'], 'confidence': .9}
                       for feature, uv, hint in _patterns(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), pattern))
            for index, row in enumerate(raw):
                key = hashlib.sha256(f"{digest}:{image['id']}:{index}".encode()).hexdigest()[:24]
                mask = row.pop('mask', None)
                row.update(id=key, image_id=image['id'], scene_state_id=state, camera=image['camera'],
                           object_id=None, occluded=None, source_image_sha256=image['sha256'],
                           image_record_sha256=source_record_digest(image),
                           provenance='derived', correspondence_verified=False)
                if mask is not None:
                    target = folder/(key+'.png')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    Image.fromarray(mask*255).save(target)
                    row.update(mask_path=target.relative_to(project.root).as_posix(), mask_sha256=sha(target))
                    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                    for contour in contours:
                        points = [tuple(map(int, p)) for p in contour[:, 0]]
                        if len(points) > 1:
                            draw.line(points+[points[0]], fill='red', width=2)
                            draw.text(points[0], key[:8], fill='red')
                if row.get('corner_candidates_px'):
                    points = [tuple(p) for p in row['corner_candidates_px']]
                    draw.line(points+[points[0]], fill='orange', width=2)
                if row.get('bbox_xywh'):
                    x, y, w, h = row['bbox_xywh']
                    draw.rectangle((x, y, x+w, y+h), outline='red', width=2)
                    draw.text((x, y), key[:8], fill='red')
                if row.get('uv_px'):
                    x, y = row['uv_px']
                    draw.ellipse((x-3, y-3, x+3, y+3), fill='red')
                proposals.append(row)
            folder.mkdir(parents=True, exist_ok=True)
            preview.save(folder/(hashlib.sha256(image['id'].encode()).hexdigest()[:20]+'_preview.png'))
        report = {'schema': 'real2sim.observation-proposals/1', 'candidate': name,
                  'scene_state_id': state, 'project_id': project.info['id'], 'input_digest': digest,
                  'scene_sha256': _scene_digest(scene),
                  'proposal_file': path.relative_to(project.root).as_posix(), 'proposals': proposals,
                  'needs': needs or ([] if proposals else ['No reliable feature proposed; retain the Scene draft']),
                  'status': 'PROPOSED' if proposals else 'NEEDS_MORE_DATA', 'physical_verified': False}
        write(path, report)
        return report


def landmark_geometry_digest(obj):
    return _digest({key:obj[key] for key in ('dimensions','visual')})


def landmark_geometry_basis(obj):
    dims=obj['dimensions']
    if dims['value'] is None:
        return None
    if dims['provenance'] in ('measured','calibrated','derived','optimized'):
        return 'supported_metric_model'
    constraint=dims.get('constraints',{})
    if (obj.get('object_asset') and constraint.get('provenance') in ('measured','calibrated')
            and sum(axis is not None for axis in constraint.get('value',[]))>=2):
        return 'partially_measured_model'
    return None



def commit_observation_proposals(project, proposal_file, *, selections=None):
    """Codex explicitly binds proposal IDs to objects/CAD points, not a user checklist."""
    from .candidate import Candidate, exclusive

    path = Path(proposal_file)
    path = local_path(project.root, path.relative_to(project.root).as_posix()) if path.is_absolute() else local_path(project.root, str(path))
    proposal = read(path)
    if proposal.get('schema') != 'real2sim.observation-proposals/1' or proposal.get('project_id') != project.info['id']:
        raise ValueError('Proposal belongs to another Project/schema')
    c = Candidate(project, proposal['candidate'])
    if not path.is_relative_to(c.root/'observations') or selections is None:
        raise ValueError('Candidate-local proposal and explicit Codex selections are required')
    with exclusive(project):
        c.require_open()
        scene = c.scene
        if _scene_digest(scene) != proposal['scene_sha256']:
            raise ValueError('Candidate geometry changed; generate proposals again')
        objects = {o['id']: o for o in scene['objects']}
        images, state, _ = registered_images(project, proposal['scene_state_id'],scene=scene)
        images = {i['id']: i for i in images}
        proposals = {r['id']: r for r in proposal['proposals']}
        layer = copy.deepcopy(scene.get('derived_observations', {'landmarks': [], 'masks': [], 'sources': []}))
        if any(s['scene_state_id'] != state for s in layer['sources']):
            raise ValueError('Use a separate Candidate for a different static layout')
        for selection in selections:
            row = proposals[selection['proposal_id']]
            image = images[row['image_id']]
            if image['sha256'] != row['source_image_sha256'] or source_record_digest(image) != row['image_record_sha256']:
                raise ValueError('Proposal image changed')
            object_id = selection.get('object_id')
            if object_id not in objects:
                raise ValueError('Codex must identify an existing object explicitly')
            common = {'proposal_id': row['id'], 'observation': image['id'], 'object': object_id,
                      'camera': image['camera'], 'split': image['split'], 'scene_state_id': state,
                      'provenance': 'derived', 'source_image_sha256': image['sha256'],
                      'confidence': row['confidence'], 'occluded': selection.get('occluded', row['occluded']),
                      'detector': row['detector'], 'physical_verified': False}
            common['feature_id'] = row['feature_id']
            if row['detector']=='agent_visual_annotation':
                common['evidence'] = [row['description']]
                common['geometry_sha256'] = landmark_geometry_digest(objects[object_id])
                common['geometry_basis'] = landmark_geometry_basis(objects[object_id])
            uv = selection.get('uv_px', row.get('uv_px'))
            point = {k: selection[k] for k in ('point_m', 'point_fraction') if k in selection}
            if point:
                if len(point) != 1 or uv is None or selection.get('correspondence_verified') is not True:
                    raise ValueError('A visible CAD-to-pixel correspondence must be explicitly reviewed')
                if np.asarray(uv).shape != (2,) or not np.isfinite(uv).all() or not (0 <= uv[0] < image['resolution'][0] and 0 <= uv[1] < image['resolution'][1]):
                    raise ValueError('Pixel must be finite and inside the original image')
                coordinates = np.asarray(next(iter(point.values())), float)
                if coordinates.shape != (3,) or not np.isfinite(coordinates).all():
                    raise ValueError('CAD point must contain three finite coordinates')
                if 'point_fraction' in point and objects[object_id]['dimensions']['value'] is None:
                    raise ValueError('Initialize CAD dimensions before binding a fractional point')
                sigma = float(selection.get('sigma_px', 3))
                if not np.isfinite(sigma) or sigma <= 0:
                    raise ValueError('Pixel uncertainty must be finite and positive')
                record = {**common, **point, 'uv': list(uv), 'visible': common['occluded'] is not True,
                          'sigma_px': sigma, 'weight': 1.}
                kind = 'landmarks'
            elif row.get('mask_path'):
                mask = local_path(project.root, row['mask_path'])
                if not mask.is_relative_to(c.root/'observations') or sha(mask) != row['mask_sha256']:
                    raise ValueError('Proposal mask changed or is outside this Candidate')
                record = {**common, 'image': image['path'], 'path': row['mask_path'],
                          'sha256': row['mask_sha256'], 'mask_kind': row['mask_kind']}
                if record['mask_kind'] == 'silhouette' and common['occluded'] is not False:
                    record['mask_kind'] = 'visible_fragment'
                kind = 'masks'
            else:
                raise ValueError('Inspection-only corners need an explicit uv_px and CAD point')
            def same_feature(existing):
                if existing.get('proposal_id') == row['id']:
                    return True
                if existing['observation'] != image['id'] or existing['object'] != object_id:
                    return False
                if kind == 'masks':
                    return existing.get('mask_kind') == record.get('mask_kind')
                return any(k in record and existing.get(k) == record[k] for k in ('point_m', 'point_fraction'))
            layer[kind] = [r for r in layer[kind] if not same_feature(r)]+[record]
            source = {'image_id': image['id'], 'scene_state_id': state, 'source_image_sha256': image['sha256'],
                      'image_record_sha256': source_record_digest(image)}
            if source not in layer['sources']:
                layer['sources'].append(source)
        scene['derived_observations'] = layer
        c.save(scene)
        return {'status': 'COMMITTED_DERIVED', 'candidate': c.name,
                'landmarks': len(layer['landmarks']), 'masks': len(layer['masks']), 'physical_verified': False}
