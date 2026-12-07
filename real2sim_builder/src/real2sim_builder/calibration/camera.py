"""Measured-world and FK landmarks drive bounded camera fitting, never scale guessing."""
# OpenCV 4.11 pinhole/PnP: https://docs.opencv.org/4.11.0/d9/d0c/group__calib3d.html
# Bounded robust fit: https://docs.scipy.org/doc/scipy-1.15.3/reference/generated/scipy.optimize.least_squares.html
import copy
import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation
from real2sim_builder.scene import transform, world_pose, frame_world, value
from ..cameras import CLIP, project_pixels
from ..editing import PROTECTED


def point_world(scene,row,*,allow_partial_model=False):
    point=np.asarray(row.get('point_m',[0,0,0]),float)
    if row.get('point_fraction') is not None:
        obj=next(o for o in scene['objects'] if o['id']==row['object'])
        point=np.asarray(row['point_fraction'],float)*np.asarray(obj['dimensions']['value'])
    if point.shape!=(3,) or not np.isfinite(point).all():raise ValueError('Invalid metric landmark')
    if row.get('object'):
        obj=next(o for o in scene['objects'] if o['id']==row['object'])
        if row.get('point_fraction') is None and obj['dimensions']['provenance'] in ('unknown','estimated'):
            from ..observations import landmark_geometry_basis
            basis = row.get('geometry_basis')
            if not (allow_partial_model and (basis == 'agent_visual_model' or (
                    basis == 'partially_measured_model' and landmark_geometry_basis(obj) == basis))):
                raise ValueError('Estimated geometry cannot anchor metric calibration')
        t=world_pose(scene,obj)
    else:t=frame_world(scene,row.get('frame','world'))
    return (t@np.r_[point,1])[:3]


def project_point(scene,camera,row,*,allow_partial_model=False,minimum_depth=None):
    p=(np.linalg.inv(world_pose(scene,camera))@np.r_[point_world(scene,row,allow_partial_model=allow_partial_model),1])[:3]
    depth = p[2]
    if minimum_depth is not None:
        # Keep trial projections finite without turning an invalid depth into an observable point.
        p[2] = max(depth, minimum_depth)
    uv=project_pixels(camera,p.reshape(1,3))
    return uv.ravel(),depth


def landmark_metrics(scene,rows):
    errors=[];behind=0
    for row in rows:
        camera=next(c for c in scene['cameras'] if c['id']==row['camera'])
        uv,z=project_point(scene,camera,row,minimum_depth=CLIP[0]);actual=np.asarray(row['uv'],float)
        if actual.shape!=(2,) or not np.isfinite(actual).all():raise ValueError('Invalid pixel landmark')
        errors.append(float(np.linalg.norm(uv-actual)));behind+=int(z<=0)
    return {'count':len(errors),'rmse_px':float(np.sqrt(np.mean(np.square(errors)))) if errors else None,
        'max_px':max(errors) if errors else None,'behind_camera':behind}


def reprojection_metrics(expected, observed):
    expected, observed = np.asarray(expected, float), np.asarray(observed, float)
    if (expected.shape != observed.shape or expected.ndim != 2 or expected.shape[1] != 2
            or not len(expected) or not np.isfinite(expected).all() or not np.isfinite(observed).all()):
        raise ValueError('Matching finite (N,2) pixel coordinates required')
    errors = np.linalg.norm(expected - observed, axis=1)
    return dict(count=len(errors), mean_px=float(errors.mean()), max_px=float(errors.max()))


def fit_static_camera(camera, points, pixels, holdout, *, evidence):
    """Lock a world-fixed optical pose using independently surveyed static points."""
    from ..cameras import rectification_parameters, rectify_points

    if camera['frame'] != 'world' or camera.get('camera_type') == 'wrist':
        raise ValueError('A static camera must be mounted directly in world')
    if camera['pose']['provenance'] in PROTECTED:
        raise ValueError('Measured/calibrated camera pose locked')
    if camera['K']['value'] is None or camera['distortion']['value'] is None:
        raise ValueError('Known lens intrinsics and distortion required')

    def validate(observations):
        xyz, uv = (np.asarray(v, float) for v in observations)
        if (xyz.ndim != 2 or xyz.shape[1] != 3 or uv.shape != (len(xyz), 2) or len(xyz) < 4
                or not np.isfinite(xyz).all() or not np.isfinite(uv).all()
                or np.linalg.matrix_rank(xyz - xyz.mean(axis=0)) < 2):
            raise ValueError('At least four non-collinear static world correspondences required')
        return xyz, uv

    points, pixels = validate((points, pixels))
    held_xyz, held_pixels = validate(holdout)
    params = rectification_parameters(camera['K']['value'], camera['distortion']['value'], camera['resolution'])
    k = np.asarray(params['newCameraMatrix'])
    pixels = rectify_points(pixels, params)
    held_pixels = rectify_points(held_pixels, params)
    ok, rvec, tvec = cv2.solvePnP(points, pixels, k, None, flags=cv2.SOLVEPNP_SQPNP)
    if not ok:
        raise ValueError('Static world camera PnP failed')
    rvec, tvec = cv2.solvePnPRefineLM(points, pixels, k, None, rvec, tvec)
    optical_from_world = np.eye(4)
    optical_from_world[:3, :3] = cv2.Rodrigues(rvec)[0]
    optical_from_world[:3, 3] = tvec.ravel()

    def errors(xyz, uv):
        optical = xyz @ optical_from_world[:3, :3].T + tvec.ravel()
        if np.any(optical[:, 2] <= 0):
            raise ValueError('Static world points must lie in front of the camera')
        expected, _ = cv2.projectPoints(xyz, rvec, tvec, k, None)
        return reprojection_metrics(expected.reshape(-1, 2), uv)

    train = errors(points, pixels)
    validation = errors(held_xyz, held_pixels)
    if max(train['max_px'], validation['max_px']) >= 1.0:
        raise ValueError(f'Static camera exceeds the 1 px limit (fit {train["max_px"]:.3f}, holdout {validation["max_px"]:.3f})')
    result = copy.deepcopy(camera)
    result['pose'] = value(np.linalg.inv(optical_from_world).tolist(), 'calibrated', list(evidence))
    return result, dict(status='IMPROVED', scope='STATIC_WORLD_CHARUCO', train_after=train,
                        holdout_after=validation, newCameraMatrix=params['newCameraMatrix'],
                        physical_verified=False)


def calibrate_static_charuco(project, scene, name, options):
    """Detect the same surveyed board in disjoint fit and holdout images."""
    from ..scene import camera_calibration_signature, local_path
    from ..files import sha

    config = options['board']
    square, marker = config['square_length_m'], config['marker_length_m']
    if not 0 < marker < square:
        raise ValueError('ChArUco requires 0 < marker_length_m < square_length_m')
    board_world = transform(config['T_world_board'])
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, config['dictionary']))
    board = cv2.aruco.CharucoBoard(tuple(config['squares']), square, marker, dictionary)
    if config.get('legacy_pattern', False):
        board.setLegacyPattern(True)
    trial = copy.deepcopy(scene)
    camera = next(c for c in trial['cameras'] if c['id'] == name)
    detector = cv2.aruco.CharucoDetector(board)
    corners_world = board.getChessboardCorners().astype(float) @ board_world[:3, :3].T + board_world[:3, 3]
    sources = set()

    def detect(paths):
        if not isinstance(paths, list) or not paths:
            raise ValueError('Static calibration requires fit_images and independent validation_images')
        xyz, uv = [], []
        for relative in paths:
            path = local_path(project.root, relative)
            digest = sha(path)
            if digest in sources:
                raise ValueError('Static ChArUco fit/validation images must be independent')
            sources.add(digest)
            pixels = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
            if pixels is None or pixels.shape[::-1] != tuple(camera['resolution']):
                raise ValueError('ChArUco image must use the camera calibration resolution')
            corners, ids, _, _ = detector.detectBoard(pixels)
            if ids is None or len(ids) < 4:
                raise ValueError('At least four visible ChArUco corners per image required')
            xyz.extend(corners_world[ids.ravel()])
            uv.extend(corners.reshape(-1, 2))
        return np.asarray(xyz), np.asarray(uv)

    train = detect(options['fit_images'])
    held = detect(options['validation_images'])
    # Use a stable description of the surveyed anchor with the verified image IDs.
    import hashlib
    import json
    board_sha = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    fitted, report = fit_static_camera(camera, *train, held, evidence=[
        'static world ChArUco board SHA256 ' + board_sha, *sorted(sources)])
    trial['cameras'][trial['cameras'].index(camera)] = fitted
    for row in trial.get('view_registrations', {}).values():
        if row['camera'] != name:
            continue
        if row['camera_type'] != 'side':
            raise ValueError('Static Side calibration requires this sensor to have Side observation bindings')
        row.update(camera_signature=camera_calibration_signature(trial, fitted), T_world_camera=None,
                   pose_binding='shared_camera', status='REGISTERED_CALIBRATED',
                   calibration_evidence=fitted['pose']['evidence'])
    return trial, {**report, 'target': 'static-camera:' + name, 'board': config,
                   'T_world_cam': fitted['pose']['value'], 'image_sha256': sorted(sources),
                   'holdout_observations': options['validation_images']}


def fit_cameras(scene,landmarks):
    candidate=copy.deepcopy(scene);report=[]
    for camera in candidate['cameras']:
        if camera['pose']['provenance'] in PROTECTED:continue
        rows=[r for r in landmarks if r['camera']==camera['id'] and r.get('split','train')=='train']
        if len(rows)<4 or camera['K']['value'] is None or camera['distortion']['value'] is None:continue
        original_pose = copy.deepcopy(camera['pose'])
        points=np.array([point_world(candidate,r) for r in rows]);uv=np.array([r['uv'] for r in rows],float)
        if np.linalg.matrix_rank(points-points.mean(0))<2:raise ValueError('Camera landmarks are collinear')
        if camera['pose']['value'] is None:
            ok,rvec,tvec=cv2.solvePnP(points,uv,np.asarray(camera['K']['value'],float),np.asarray(camera['distortion']['value'],float),flags=cv2.SOLVEPNP_SQPNP)
            if not ok:continue
            optical_world=np.eye(4);optical_world[:3,:3]=cv2.Rodrigues(rvec)[0];optical_world[:3,3]=tvec.ravel()
            t=np.linalg.inv(frame_world(candidate,camera['frame']))@np.linalg.inv(optical_world)
            camera['pose']=value(t.tolist(),'derived',['measured 3D/2D correspondences'])
        original=transform(camera['pose']['value']);seed=np.r_[original[:3,3],Rotation.from_matrix(original[:3,:3]).as_rotvec()]
        def set_pose(x):
            t=np.eye(4);t[:3,3]=x[:3];t[:3,:3]=Rotation.from_rotvec(x[3:]).as_matrix();camera['pose']['value']=t.tolist()
        def residual(x):
            set_pose(x);values=[]
            for row in rows:
                projected,z=project_point(candidate,camera,row,minimum_depth=CLIP[0])
                values.extend(projected-row['uv']);values.append(max(0,CLIP[0]-z)*1e4)
            return values
        fit=least_squares(residual,seed,bounds=(seed-np.r_[[.25]*3,[.8]*3],seed+np.r_[[.25]*3,[.8]*3]),loss='soft_l1',max_nfev=100)
        set_pose(fit.x)
        if landmark_metrics(candidate, rows)['behind_camera']:
            camera['pose']=original_pose
            report.append({'camera':camera['id'],'decision':'REJECTED','reason':'Camera fit needs positive optical depth'})
            continue
        if np.linalg.matrix_rank(fit.jac)<6:
            camera['pose']['value']=original.tolist();report.append({'camera':camera['id'],'decision':'NEEDS_MORE_DATA','reason':'camera pose is unobservable'});continue
        camera['pose']['provenance']='optimized';camera['pose']['evidence'].append('bounded least-squares measured-landmark fit')
        report.append({'camera':camera['id'],'decision':'CONTINUE','points':len(rows),'cost':float(fit.cost)})
    return candidate,report


def fit_geometry(scene,landmarks):
    """Recover object pose from measured local geometry and calibrated image corners."""
    candidate=copy.deepcopy(scene);report=[]
    for obj in candidate['objects']:
        if obj['pose']['provenance'] in ('measured','calibrated'):continue
        rows=[r for r in landmarks if r.get('object')==obj['id'] and r.get('split','train')=='train']
        if not rows or obj['dimensions']['value'] is None or obj['dimensions']['provenance'] in ('unknown','estimated'):continue
        camera_ids={r['camera'] for r in rows}
        for camera_id in sorted(camera_ids):
            camera=next(c for c in candidate['cameras'] if c['id']==camera_id)
            if any(camera[field]['value'] is None for field in ('pose','K','distortion')):continue
            observed=[r for r in rows if r['camera']==camera_id]
            if len(observed)<4:continue
            points=np.array([r['point_m'] for r in observed],float);uv=np.array([r['uv'] for r in observed],float)
            if np.linalg.matrix_rank(points-points.mean(0))<2:raise ValueError('Object corners must be non-collinear')
            ok,rvec,tvec=cv2.solvePnP(points,uv,np.asarray(camera['K']['value'],float),np.asarray(camera['distortion']['value'],float),flags=cv2.SOLVEPNP_SQPNP)
            if not ok:continue
            camera_obj=np.eye(4);camera_obj[:3,:3]=cv2.Rodrigues(rvec)[0];camera_obj[:3,3]=tvec.ravel()
            if np.any(points@camera_obj[2,:3]+camera_obj[2,3]<=0):continue
            parent_obj=np.linalg.inv(frame_world(candidate,obj['frame']))@world_pose(candidate,camera)@camera_obj
            obj['pose']=value(parent_obj.tolist(),'derived',['measured local corners and calibrated pixel observations'])
            report.append({'object':obj['id'],'camera':camera_id,'points':len(observed)})
            break
    return candidate,report
