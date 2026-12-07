"""Existing Builder cameras responsibilities; authoring schemas unchanged."""
from pathlib import Path
from collections import OrderedDict
from functools import lru_cache
from threading import Lock
import numpy as np
from .scene import world_pose


OPTICAL_TO_RENDER = np.diag([1.0, -1.0, -1.0, 1.0])


CLIP = (0.001, 1000.0)


CONVENTIONS = {'canonical': '+X right, +Y down, +Z forward', 'render': '+X right, +Y up, -Z forward', 'conversion': OPTICAL_TO_RENDER.tolist(), 'clip_m': list(CLIP)}


def usd_pinhole_properties(k, resolution, focal_length):
    """USD apertures in focal-length units for +Y-up, -Z-forward cameras."""
    k = np.asarray(k, float)
    w, h = resolution
    x_scale, y_scale = focal_length / k[0, 0], focal_length / k[1, 1]
    return {
        'focal_length': focal_length,
        'horizontal_aperture': w * x_scale,
        'vertical_aperture': h * y_scale,
        'horizontal_aperture_offset': -(k[0, 2] - w / 2) * x_scale,
        'vertical_aperture_offset': (k[1, 2] - h / 2) * y_scale,
    }


_PINHOLE_SCHEMA='OmniLensDistortionOpenCvPinholeAPI'
_PINHOLE_PREFIX='omni:lensdistortion:opencvPinhole:'
_PINHOLE_COEFFICIENTS=('k1','k2','p1','p2','k3','k4','k5','k6','s1','s2','s3','s4')


def _isaac_extension_cache():
    from importlib.metadata import distribution, PackageNotFoundError

    try:
        return Path(distribution('isaacsim').locate_file('isaacsim/extscache'))
    except PackageNotFoundError as error:
        raise RuntimeError('NEEDS_RUNTIME: Isaac Sim is not installed in the backend Python') from error


def isaac_usd_environment():
    """Give a new native worker the USD Python and library paths from its Isaac SDK."""
    import os

    roots = [path for path in _isaac_extension_cache().glob('omni.usd.libs-*')
             if (path / 'pxr').is_dir() and (path / 'bin').is_dir()]
    if len(roots) != 1:
        raise RuntimeError('NEEDS_RUNTIME: expected one complete OpenUSD runtime in the installed Isaac Sim')
    env = os.environ.copy()
    for name, directory in (('PYTHONPATH', roots[0]), ('LD_LIBRARY_PATH', roots[0] / 'bin')):
        path = str(directory)
        existing = env.get(name, '').split(os.pathsep)
        env[name] = os.pathsep.join([path, *(entry for entry in existing if entry and entry != path)])
    return env


def prepare_camera_schema():
    """Register installed lens/PhysX schemas before Kit/the first USD Stage.

    SchemaRegistry is process-local and caches its initial schema definitions.
    Registering after a Package parser or Kit has opened a Stage is too late.
    This is Child bootstrap only: no Kit import, install or calibration edits.
    https://docs.omniverse.nvidia.com/kit/docs/omni.usd.schema.omni_lens_distortion/latest/index.html
    """
    root = _isaac_extension_cache()
    plugins=list(root.glob('omni.usd.schema.omni_lens_distortion-*/usd_plugins'))
    if len(plugins)!=1 or not(plugins[0]/'plugInfo.json').is_file():
        raise RuntimeError('NEEDS_RUNTIME: one installed omni.usd.schema.omni_lens_distortion USD resource plugin is required')
    physics=list(root.glob('omni.usd.schema.physx-*/plugins/PhysxSchema/resources'))
    if len(physics)!=1 or not(physics[0]/'plugInfo.json').is_file():
        raise RuntimeError('NEEDS_RUNTIME: one installed omni.usd.schema.physx resource plugin is required')
    from pxr import Plug
    Plug.Registry().RegisterPlugins(str(plugins[0]))
    for resource in physics[0].parent.parent.glob('*/resources'):
        Plug.Registry().RegisterPlugins(str(resource))


def set_usd_pinhole(prim, matrix, resolution, properties, *, schema=_PINHOLE_SCHEMA):
    """Same schema/attributes as Isaac Sim5.1 Camera.set_opencv_pinhole_properties.

    Author the camera in its runtime USD session layer.
    """
    from pxr import Gf,Usd,Tf
    stage=prim.GetStage()
    try:can_apply=prim.CanApplyAPI(schema)
    except Tf.ErrorException as error:raise NotImplementedError('NOT_SUPPORTED: native OpenCV pinhole schema unavailable')from error
    if not can_apply:raise NotImplementedError('NOT_SUPPORTED: native OpenCV pinhole schema unavailable')
    with Usd.EditContext(stage,stage.GetSessionLayer()):
        if not prim.ApplyAPI(schema):raise NotImplementedError('NOT_SUPPORTED: cannot apply native OpenCV pinhole schema')
        attributes={'omni:lensdistortion:model':'opencvPinhole',
            _PINHOLE_PREFIX+'imageSize':Gf.Vec2i(*resolution)}
        attributes.update({_PINHOLE_PREFIX+name:float(value)for name,value in
            [('fx',matrix[0,0]),('fy',matrix[1,1]),('cx',matrix[0,2]),('cy',matrix[1,2])]})
        attributes.update({_PINHOLE_PREFIX+name:0. for name in _PINHOLE_COEFFICIENTS})
        # Physical USD attributes remain consistent for downstream inspection;
        # RTX projection is driven by the lens schema, not aperture offsets.
        for name,value in properties.items():
            first,*rest=name.split('_')
            attributes[first+''.join(word.capitalize()for word in rest)]=float(value)
        for name,value in attributes.items():
            attr=prim.GetAttribute(name)
            if not attr or not attr.Set(value):raise NotImplementedError('NOT_SUPPORTED: cannot set Camera attribute '+name)


def mujoco_intrinsics(k, resolution):
    """OpenCV pixel centers are integers. OpenGL's first center is at 0.5."""
    k = np.asarray(k, float)
    w, h = resolution
    return [k[0, 0], k[1, 1], w / 2 - (k[0, 2] + .5), (k[1, 2] + .5) - h / 2]


def isaac_raster_intrinsics(k, resolution):
    """Render Isaac Sim 5.1 with square pixels, covering the full target grid.

    RTX uses fx for both raster axes even with separate OpenCV schema fx/fy.
    Keep a larger field of view, then resample RGB, labels and depth to target K.
    The native raster indexes its first pixel center at (0.5, 0.5).
    """
    k = np.asarray(k, float)
    center = (np.asarray(resolution) - 1) / 2
    focal = min(k[0, 0], k[1, 1])
    principal = center + (k[:2, 2] - center) * (focal / k.diagonal()[:2])
    raster_k = np.array([[focal, 0., principal[0]], [0., focal, principal[1]], [0., 0., 1.]])
    schema_k = raster_k.copy()
    schema_k[:2, 2] += .5
    return schema_k, raster_k


def rectification_parameters(k, distortion, resolution):
    """Compute a full-resolution OpenCV comparison grid once per camera."""
    import cv2
    k, distortion = np.asarray(k, float), np.asarray(distortion, float)
    size = tuple(resolution)
    if (len(size) != 2 or any(not isinstance(n, (int, np.integer)) or n <= 0 for n in size)
            or k.shape != (3, 3) or not np.isfinite(k).all() or min(k[0, 0], k[1, 1]) <= 0
            or k[0, 1] != 0 or k[1, 0] != 0 or not np.array_equal(k[2], [0, 0, 1])
            or distortion.shape not in ((4,), (5,), (8,), (12,), (14,))
            or not np.isfinite(distortion).all()):
        raise ValueError('Rectification requires valid OpenCV K, distortion and sensor resolution')
    new_k = cv2.getOptimalNewCameraMatrix(k, distortion, size, 0, size)[0] if distortion.any() else k
    if not np.isfinite(new_k).all() or min(new_k[0, 0], new_k[1, 1]) <= 0:
        raise ValueError('Invalid rectified camera matrix')
    return dict(resolution=list(size), raw_K=k.tolist(), raw_distortion=distortion.tolist(),
                newCameraMatrix=new_k.tolist())


@lru_cache(maxsize=8)
def _rectify_maps(size, k, d, new_k):
    import cv2
    return cv2.initUndistortRectifyMap(np.reshape(k,(3,3)), np.asarray(d), None,
                                      np.reshape(new_k,(3,3)), size, cv2.CV_32FC1)


def rectify_rgb(pixels, parameters, *, nearest=False, cached=False):
    """Apply persisted rectification parameters to RGB or discrete labels."""
    import cv2
    size = tuple(parameters['resolution'])
    if pixels.shape[:2][::-1] != size:
        raise ValueError('Lens calibration and source image resolutions differ')
    k, d, new_k = (np.asarray(parameters[key], float)
                   for key in ('raw_K', 'raw_distortion', 'newCameraMatrix'))
    if not d.any() and np.array_equal(k, new_k):
        return pixels
    if nearest or cached:
        maps = _rectify_maps(size,tuple(k.ravel()),tuple(d),tuple(new_k.ravel()))
        return cv2.remap(pixels, *maps, cv2.INTER_NEAREST if nearest else cv2.INTER_LINEAR)
    return cv2.undistort(pixels, k, d, None, new_k)


def rectify_points(pixels, parameters):
    """Use the same output K as RGB when transferring detected pixel landmarks."""
    import cv2
    pixels = np.asarray(pixels, float).reshape(-1, 2)
    k, d, new_k = (np.asarray(parameters[key], float)
                   for key in ('raw_K', 'raw_distortion', 'newCameraMatrix'))
    if not len(pixels) or (not d.any() and np.array_equal(k, new_k)):
        return pixels
    criteria = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 40, 1e-12)
    return cv2.undistortPointsIter(pixels.reshape(-1, 1, 2), k, d, None, new_k, criteria).reshape(-1, 2)


def package_rectification(package):
    """Read the camera grids pinned by the Package manifest."""
    from .files import read, sha

    entry = next((file for file in package.files if file.path == 'camera_projection.json'), None)
    if entry is None:
        return {}
    path = package.root / entry.path
    if sha(path) != entry.sha256:
        raise ValueError('Packaged camera projection changed')
    record = read(path)
    if record.get('schema') != 'real2sim.camera-projection/1':
        raise ValueError('Unsupported packaged camera projection')
    grids = record.get('rectification', {})
    for name, grid in grids.items():
        camera = package.scene['cameras'][name]
        if (list(camera['resolution']) != grid['resolution']
                or not np.array_equal(camera['K'], grid['newCameraMatrix'])
                or any(camera['distortion'])):
            raise ValueError(name + ': rectification grid differs from the execution camera')
    return grids


def camera_roles(scene,image_records=()):
    """Resolve render roles from recorded metadata, never Camera IDs.

    View registrations also cover imported Captures whose image rows predate
    camera_type. An observation purpose alone does not identify a robot sensor.
    Model-reference images supply appearance context, not placement cameras.
    """
    kinds={'side':'side','wrist':'wrist','external':'reference'}
    evidence={c['id']:set()for c in scene['cameras']}
    def add(name,kind):
        if name in evidence and kind is not None:
            if kind not in kinds:raise ValueError('Unknown Camera role metadata: '+str(kind))
            evidence[name].add(kinds[kind])
    for camera in scene['cameras']:
        add(camera['id'],camera.get('camera_type'))
        if camera.get('purpose')=='inspection':evidence[camera['id']].add('reference')
    for row in scene.get('view_registrations',{}).values():add(row.get('camera'),row.get('camera_type'))
    for image in image_records:
        name=image.get('camera')
        if name not in evidence:continue
        if image.get('role')=='model_reference':evidence[name].add('context');continue
        # Explicit capture type is authoritative even in older image rows that
        # use the generic scene_photo role for a Side/Wrist observation.
        if image.get('camera_type')is not None:add(name,image['camera_type'])
        elif image.get('role')=='scene_photo':evidence[name].add('reference')
    result={}
    for name,roles in evidence.items():
        observed=roles-{'context'}
        if len(observed)>1:raise ValueError('Conflicting Camera role metadata: '+name)
        result[name]=next(iter(observed))if observed else('context'if roles else'unknown')
    return result


def select_render_cameras(scene,*,image_records=(),camera_ids=None):
    """Transient descriptor: sensors by default, explicit reference on demand.

    The complete source Scene, calibrated values and image bindings are retained
    by the caller. Only this independent render description is filtered.
    """
    import copy
    roles=camera_roles(scene,image_records)
    names=[n for n,k in roles.items()if k in('side','wrist')]if camera_ids is None else list(camera_ids)
    if not names:raise ValueError('Camera role metadata required to select robot sensors')
    for name in names:
        if name not in roles:raise ValueError('Unknown render Camera: '+name)
        if roles[name]in('unknown','context'):raise ValueError('Camera role metadata required; context/reference image is not a render Camera: '+name)
    selected=set(names);result=copy.deepcopy(scene)
    result['cameras']=[c for c in result['cameras']if c['id']in selected]
    if 'view_registrations'in result:
        result['view_registrations']={key:row for key,row in result['view_registrations'].items()if row['camera']in selected}
    return result


def pinhole_scene(scene):
    """Transient native projection; RGB/mask/depth use the original lens warp.

    This descriptor is never a saved Camera calibration or an exported Package.
    Collision probes also need no lens distortion in their native model.
    """
    import copy
    result=copy.deepcopy(scene)
    for camera in result['cameras']:camera['distortion']['value']=[0.]*5
    return result


def render_pose(scene, camera):
    return world_pose(scene, camera) @ OPTICAL_TO_RENDER


def blender_intrinsics(camera):
    k = np.asarray(camera['K']['value'], float)
    w, h = camera['resolution']
    ratio = k[0, 0] / k[1, 1]
    return {'sensor_fit': 'HORIZONTAL', 'sensor_width': 36.0, 'lens': float(k[0, 0] * 36 / w), 'shift_x': float((w / 2 - k[0, 2]) / w), 'shift_y': float((k[1, 2] - h / 2) * ratio / w), 'pixel_aspect_x': 1.0, 'pixel_aspect_y': float(ratio)}



def camera_pixels(camera,image):
    """Shared sensor pixels -> upright image pixels and optical axes.

    EXIF rotation is explicit; a crop needs its recorded affine. Scaling alone
    never silently explains an unknown aspect-ratio/lens change.
    """
    w,h=camera['resolution'];iw,ih=image['resolution']
    orientation={1:0,6:1,3:2,8:3}
    old=camera.get('reference_orientation',1);new=image.get('exif_orientation',old)
    if old not in orientation or new not in orientation:raise ValueError('Mirrored EXIF views require explicit unmirrored RGB')
    quarter=(orientation[new]-orientation[old])%4
    affines=[np.eye(3),np.array([[0,-1,h-1],[1,0,0],[0,0,1]]),np.array([[-1,0,w-1],[0,-1,h-1],[0,0,1]]),np.array([[0,1,0],[-1,0,w-1],[0,0,1]])]
    rotations=[np.eye(3),np.array([[0,-1,0],[1,0,0],[0,0,1]]),np.diag([-1,-1,1]),np.array([[0,1,0],[-1,0,0],[0,0,1]])]
    rw,rh=(h,w)if quarter%2 else(w,h)
    if image.get('pixel_from_camera')is not None:
        matrix=np.asarray(image['pixel_from_camera'],float)
        if matrix.shape!=(3,3)or not np.isfinite(matrix).all()or not np.allclose(matrix[2],[0,0,1])or min(matrix[0,0],matrix[1,1])<=0 or matrix[0,1]!=0 or matrix[1,0]!=0:
            raise ValueError('Resize/crop needs a finite axis-aligned pixel affine')
    else:
        if not np.isclose(iw/rw,ih/rh,rtol=.005):raise ValueError('Unknown crop or lens orientation: supply original upright RGB or its crop transform')
        matrix=np.diag([iw/rw,ih/rh,1.])
    return matrix@affines[quarter],rotations[quarter]


def optical_rays(camera,pixels):
    """Observed OpenCV pinhole pixels -> undistorted optical rays, z=1.

    EXIF rotates optical axes, not the original lens coefficients. The runtime
    observation carries that rotation while the stored Calibration stays intact.
    https://docs.opencv.org/4.x/d9/d0c/group__calib3d.html
    """
    import cv2
    pixels=np.asarray(pixels,float).reshape(-1,2)
    if not np.isfinite(pixels).all():raise ValueError('Finite pixel coordinates required')
    k=np.asarray(camera['K']['value'],float);d=np.asarray(camera['distortion']['value'],float)
    rays=np.linalg.solve(k,np.c_[pixels,np.ones(len(pixels))].T).T
    if not len(pixels)or not d.any():return rays
    rotation=np.asarray(camera.get('distortion_rotation',np.eye(3)),float)
    sensor=rays@rotation;sensor=sensor[:,:2]/sensor[:,2:]
    clean=cv2.undistortPointsIter(sensor.reshape(-1,1,2),np.eye(3),d,None,None,
        (cv2.TERM_CRITERIA_COUNT|cv2.TERM_CRITERIA_EPS,40,1e-12)).reshape(-1,2)
    result=np.c_[clean,np.ones(len(clean))]@rotation.T
    if not np.isfinite(result).all():raise ValueError('Lens inversion produced invalid rays')
    return result/result[:,2:]


def project_pixels(camera,points):
    """Optical points -> original observed pixels, retaining lens distortion."""
    import cv2
    points=np.asarray(points,float).reshape(-1,3);k=np.asarray(camera['K']['value'],float)
    d=np.asarray(camera['distortion']['value'],float)
    if not len(points):return np.empty((0,2),float)
    if not d.any():pixels=points@k.T;return pixels[:,:2]/pixels[:,2:]
    rotation=np.asarray(camera.get('distortion_rotation',np.eye(3)),float)
    pixels,_=cv2.projectPoints(points@rotation,np.zeros(3),np.zeros(3),np.eye(3),d)
    projected=np.c_[pixels.reshape(-1,2),np.ones(len(points))]@rotation.T@k.T
    return projected[:,:2]/projected[:,2:]


def _build_distortion_map(width,height,k,distortion,rotation,source_k):
    camera={'K':{'value':np.asarray(k).reshape(3,3)},'distortion':{'value':distortion},
            'distortion_rotation':np.asarray(rotation).reshape(3,3)}
    y,x=np.indices((height,width));rays=optical_rays(camera,np.c_[x.ravel(),y.ravel()])
    pinhole=rays@np.asarray(source_k).reshape(3,3).T
    pixels=(pinhole[:,:2]/pinhole[:,2:]).reshape(height,width,2).astype(np.float32)
    return pixels[:,:,0],pixels[:,:,1]


_DISTORTION_MAX_BYTES = 64 * 1024 * 1024
_distortion_maps = OrderedDict()
_distortion_lock = Lock()
_distortion_bytes = 0


def _distortion_map(width, height, k, distortion, rotation, source_k):
    global _distortion_bytes
    key = width, height, k, distortion, rotation, source_k
    size = width * height * 8  # Two float32 maps sharing their backing array.
    with _distortion_lock:
        if key in _distortion_maps:
            _distortion_maps.move_to_end(key)
            return _distortion_maps[key]
    built = _build_distortion_map(*key)
    if size > _DISTORTION_MAX_BYTES:
        return built
    with _distortion_lock:
        if key in _distortion_maps:
            _distortion_maps.move_to_end(key)
            return _distortion_maps[key]
        while _distortion_bytes + size > _DISTORTION_MAX_BYTES or len(_distortion_maps) >= 32:
            oldest, _ = _distortion_maps.popitem(last=False)
            _distortion_bytes -= oldest[0] * oldest[1] * 8
        _distortion_maps[key] = built
        _distortion_bytes += size
    return built


def distort_render(camera,pixels,*,nearest=False,source_K=None):
    """Resample a pinhole render onto the observed lens grid; no second render.

    Labels and optical-Z depth use nearest neighbours to avoid mixing surfaces.
    Outside the native field of view is zero/invalid, never extrapolated geometry.
    """
    import cv2
    d=camera['distortion']['value']
    k=tuple(np.asarray(camera['K']['value']).ravel())
    source_k=k if source_K is None else tuple(np.asarray(source_K).ravel())
    if not any(d) and k==source_k:return pixels
    w,h=camera['resolution']
    maps=_distortion_map(w,h,k,tuple(d),
        tuple(np.asarray(camera.get('distortion_rotation',np.eye(3))).ravel()),source_k)
    boolean=pixels.dtype==bool
    result=cv2.remap(pixels.astype(np.uint8)if boolean else pixels,*maps,
        interpolation=cv2.INTER_NEAREST if nearest else cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT,borderValue=0)
    return result.astype(bool)if boolean else result
