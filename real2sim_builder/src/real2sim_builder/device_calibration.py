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
    from scene_contract.so101 import PrecisionMapper, load_profile, profile_for_model

    configuration = Path(configuration).resolve()
    inputs = read(configuration)['inputs']
    urdf = configuration.parent / inputs['robot_model']
    profile = load_profile(configuration.parent / inputs['calibration_profile'], role='follower')
    digest = sha(urdf)
    if profile['urdf_sha256'] != digest:
        source = configuration.parent / inputs['source_robot_model']
        profile = profile_for_model(profile, digest, source_model=source.read_bytes(),
                                    execution_model=urdf.read_bytes())
    return PrecisionMapper(profile).metadata()
