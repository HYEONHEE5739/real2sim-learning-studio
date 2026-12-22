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


def load_device_profile(path):
    record = json.loads(Path(path).read_bytes())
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
    selected = read_set(configuration, roles=('follower',))
    if selected is None:
        profile = load_profile(configuration.parent / inputs['calibration_profile'], role='follower')
    else:
        if 'follower' not in selected['roles']:
            raise ValueError('A Follower is required for a Scene observation mapping')
        return PrecisionMapper(selected['roles']['follower']['profile']).metadata()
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


def revision_mapping(package, authored, mapping):
    """Prove model, fixed camera, mount and projection compatibility before publishing."""
    import numpy as np
    from scene_contract.so101 import execution_urdf, profile_for_observation_model, joint_specs
    from scene_contract.transforms import resolve_transform
    from .cameras import package_rectification
    from .scene import frame_world, world_pose

    nominal = execution_urdf(package)
    model = authored['robot_model']
    from scene_contract.package import _freeze
    setup = package.scene.get('validation', {}).get('follower_setup')
    if ((package.root/model['path']).resolve() != nominal
            or setup and setup['kinematics'] != _freeze(joint_specs(nominal))):
        raise ValueError('Scene coordinate URDF differs from its authored model')
    portable = portable_mapping(mapping)
    profile = portable['profile']
    runtime = portable
    if profile['urdf_sha256'] != model['model_sha256']:
        binding = model.get('capture_kinematics') or {}
        source = next((package.root/item.path for item in package.files
                       if item.path.endswith('.urdf') and sha(package.root/item.path) == profile['urdf_sha256']), None)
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
    return runtime
