"""Resolve the approved joint and lens inputs for a Builder device configuration."""
import json
from pathlib import Path

from scene_contract.effective_calibration import device_profile_path as device_profile_path, joint_profile

from .files import read, sha


def device_side_projection(record, camera_settings=None):
    """Resolve the approved lens grid for this device's configured Side input."""
    from .cameras import rectification_parameters

    if 'side_camera' not in record:
        return None
    side = record['side_camera']
    if (not isinstance(side, dict) or set(side) != {'camera_source', 'resolution', 'K', 'distortion'}
            or type(side['camera_source']) not in (str, int) or side['camera_source'] == ''
            or side['resolution'] != [640, 480]):
        raise ValueError('Invalid device Side camera calibration')
    if camera_settings is not None and (
            [camera_settings['width'], camera_settings['height']] != side['resolution']
            or camera_settings['index_or_path'] != side['camera_source']):
        raise ValueError('Device Side calibration does not match the selected camera source or resolution')
    return rectification_parameters(side['K'], side['distortion'], side['resolution'])


def load_device_profile(path, *, expected_sha256=None):
    raw = Path(path).read_bytes()
    if expected_sha256:
        import hashlib
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise ValueError('Device effective profile changed after Prepare')
    record = json.loads(raw)
    joint_profile(record)
    device_side_projection(record)
    return record


def configuration_mapping(configuration):
    """Resolve the exact Follower coordinate mapping used by the session, offline."""
    from scene_contract.calibration_set import read_set
    from scene_contract.so101 import PrecisionMapper, load_profile, profile_for_model

    configuration = Path(configuration).resolve()
    inputs = read(configuration)['inputs']
    urdf = configuration.parent / inputs['robot_model']
    selected = read_set(configuration)
    if selected is None:
        profile = load_profile(configuration.parent / inputs['calibration_profile'], role='follower')
    else:
        if 'follower' not in selected['roles']:
            raise ValueError('A Follower is required for a Scene observation mapping')
        profile = selected['roles']['follower']['profile']
    digest = sha(urdf)
    if profile['urdf_sha256'] != digest:
        source = configuration.parent / inputs['source_robot_model']
        profile = profile_for_model(profile, digest, source_model=source.read_bytes(),
                                    execution_model=urdf.read_bytes())
    return PrecisionMapper(profile).metadata()


def portable_mapping(mapping):
    from scene_contract.so101 import PrecisionMapper, mapper_from_metadata

    profile = mapper_from_metadata(mapping).profile
    if profile['role'] != 'follower':
        raise ValueError('Scene encoder mapping requires the Follower')
    profile['identity'].pop('port', None)
    for entry in profile['joints'].values():
        for ref in entry['references']:
            ref.get('device_identity', {}).pop('port', None)
    return PrecisionMapper(profile).metadata()


def fixed_camera_mapping(mapping, model_sha256):
    """Preserve the original capture model alongside its verified fixed-camera derivative."""
    from scene_contract.so101 import PrecisionMapper, mapper_from_metadata

    profile = mapper_from_metadata(mapping).profile
    profile['runtime_model_binding'] = {
        'saved_urdf_sha256': profile['urdf_sha256'], 'change':'verified_fixed_camera_links_only',
        'persisted': False, 'capture_runtime_model_binding': profile.get('runtime_model_binding')}
    profile['urdf_sha256'] = model_sha256
    return PrecisionMapper(profile).metadata()


def revision_mapping(package, authored, mapping, effective):
    """Prove model, fixed camera, mount and projection compatibility before publishing."""
    import numpy as np
    from scene_contract.effective_calibration import DeviceJointAdapter, joint_profile
    from scene_contract.so101 import execution_urdf, mujoco_dynamics_urdf, profile_for_observation_model
    from scene_contract.transforms import resolve_transform
    from .cameras import package_rectification
    from .scene import frame_world, world_pose

    nominal = execution_urdf(package)
    model = authored['robot_model']
    if model['model_sha256'] != sha(nominal) or (package.root/model['path']).resolve() != nominal:
        raise ValueError('Scene coordinate URDF differs from its authored model')
    portable = portable_mapping(mapping)
    profile = portable['profile']
    runtime = portable
    if profile['urdf_sha256'] != model['model_sha256']:
        binding = model.get('capture_kinematics') or {}
        source = next((package.root/item.path for item in package.files
                       if item.sha256 == profile['urdf_sha256']), None)
        if (source is None or binding.get('status') != 'KINEMATICS_COMPATIBLE'
                or binding.get('source_model_sha256') != profile['urdf_sha256']
                or binding.get('target_model_sha256') != model['model_sha256']
                or binding.get('rig_sha256') != authored.get('robot_rig', {}).get('rig_sha256')
                or profile_for_observation_model(profile, nominal, source)['joints'] != profile['joints']):
            raise ValueError('Follower model requires a verified fixed-camera Rig with unchanged joint limits')
        runtime = fixed_camera_mapping(portable, model['model_sha256'])
    else:
        model.pop('capture_kinematics', None)
    model.update(mapping=portable, mapping_verified=False)
    frames = package.scene['frames']
    base = resolve_transform(frames, source='robot_base', target='world')
    if not np.allclose(base, frame_world(authored, 'robot_base'), atol=1e-9, rtol=0):
        raise ValueError('Robot base mount differs from the authored Scene')
    grids = package_rectification(package)
    cameras = {camera['id']:camera for camera in authored['cameras']}
    for name in ('side', 'wrist'):
        camera = cameras.get(name)
        spec = package.scene['cameras'].get(name)
        if not camera or not spec or camera.get('camera_type') != name:
            raise ValueError('Scene requires explicit Side and Wrist cameras')
        grid = grids.get(name, {})
        if (camera['resolution'] != list(spec['resolution'])
                or not np.array_equal(camera.get('original_K', camera['K'])['value'], grid.get('raw_K', spec['K']))
                or not np.array_equal(camera.get('original_distortion', camera['distortion'])['value'],
                                      grid.get('raw_distortion', spec['distortion']))
                or not np.allclose(world_pose(authored, camera),
                                   resolve_transform(frames, source=spec['frame_id'], target='world'),
                                   atol=1e-9, rtol=0)):
            raise ValueError(name + ' camera mount or projection differs from authored Scene')
    if effective is not None:
        fit = joint_profile(effective)
        if (not fit.review_ready or effective['device_id'] != profile['identity']['id']
                or fit.urdf_sha256 != profile['urdf_sha256']
                or fit.mapping_sha256 != mapping['sha256']):
            raise ValueError('P2 approval requires the exact measured Follower mapping and model')
        if 'side_camera' in effective:
            lens = device_side_projection(effective)
            if any(not np.array_equal(lens[key], grids.get('side', {}).get(key))
                   for key in ('resolution','raw_K','raw_distortion','newCameraMatrix')):
                raise ValueError('Approved Side camera differs from the Scene lens')
        for urdf in {nominal, mujoco_dynamics_urdf(package)}:
            DeviceJointAdapter(effective, urdf, base, runtime, gravity_reference=nominal)
    return runtime


def capture_fk_evidence(images, original_mapping, authored, root):
    """Replay only observations whose historical encoder reference is still proven."""
    from scene_contract.so101 import JOINTS
    from .capture import ObservationKinematics
    from .files import digest
    from .scene import frame_world

    model = authored['robot_model']
    record = authored['reconstruction_state'].get('device_joint_calibration')
    base = frame_world(authored, 'robot_base')
    mapping = model['mapping']
    compatible = original_mapping and portable_mapping(original_mapping) == mapping
    poses = ObservationKinematics()
    results = []
    for image in images:
        if image.get('q_measured') is None:
            continue
        result = {'image_id':image.get('id'), 'mapping_sha256':image.get('mapping_sha256')}
        results.append(result)
        if (not compatible or image.get('mapping_sha256') != original_mapping['sha256']
                or image.get('robot_model_sha256') != mapping['profile']['urdf_sha256']):
            result.update(status='HELD', reason='Original homing and encoder samples required for remapping')
            continue
        if image.get('joint_names') != list(JOINTS) or image.get('joint_units') != ['rad']*6:
            result.update(status='HELD', reason='Unverified measured joint order or units')
            continue
        try:
            joints = dict(zip(JOINTS, image['q_measured'], strict=True))
            fk = poses.corrected_poses(root/model['path'], joints, record, base, mapping)
            result.update(status='RECOMPUTED', fk_sha256=digest({k:v.tolist() for k,v in fk.items()}))
        except (ValueError, TypeError, KeyError) as error:
            result.update(status='HELD', reason=str(error))
    return results
