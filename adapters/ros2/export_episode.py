"""Export one sealed Native episode using the Workbench Python interpreter."""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

import numpy as np
from scipy.spatial.transform import Rotation

if __package__:
    from .contract import CAMERAS, JOINTS, SCHEMA, new_output, recorded_times, transform_digest
else:
    from contract import CAMERAS, JOINTS, SCHEMA, new_output, recorded_times, transform_digest
from real2sim_builder.calibration.geometry import compile_link_transforms
from real2sim_builder.cameras import package_rectification
from robot_learning_workbench.data.native import file_sha256, recorded_joint_correction
from robot_learning_workbench.data.review import EpisodeReview
from robot_learning_workbench.robot.calibration import execution_urdf, package_asset
from scene_contract.package import SceneIdentity, load_scene
from scene_contract.transforms import resolve_transform


def json_write(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False)+'\n', encoding='utf-8')


def tf(parent, child, matrix):
    return {'parent': parent, 'child': child, 'xyz_m': matrix[:3, 3].tolist(),
            'quat_xyzw': Rotation.from_matrix(matrix[:3, :3]).as_quat().tolist()}


def robot_description(urdf, package):
    tree = ET.parse(urdf)
    root = tree.getroot()
    for mesh in root.findall('.//mesh'):
        local = (urdf.parent / mesh.attrib['filename']).resolve().relative_to(package.root)
        mesh.set('filename', package_asset(package, local.as_posix()).as_uri())
    joints = root.findall('joint')
    edges = [(j.find('parent').attrib['link'], j.find('child').attrib['link'], j.get('type')) for j in joints]
    base, = {link.get('name') for link in root.findall('link')} - {child for _, child, _ in edges}
    return ET.tostring(root, encoding='unicode'), base, edges


def camera_layout(package, *, real):
    grids = package_rectification(package)
    frames = package.scene['frames']
    intrinsics = {}
    poses = {}
    for name in CAMERAS:
        camera = package.scene['cameras'][name]
        if camera['convention'] != 'x_right_y_down_z_forward':
            raise ValueError(f'{name}: optical frame convention required')
        grid = grids.get(name)
        raw_k = np.asarray(grid['raw_K'] if grid else camera['K'], dtype=float)
        raw_d = list(grid['raw_distortion'] if grid else camera['distortion'])
        k = raw_k if real else np.asarray(camera['K'], dtype=float)
        distortion = raw_d if real else list(camera['distortion'])
        if len(distortion) not in (4, 5, 8):
            raise ValueError(f'{name}: unsupported ROS distortion coefficients')
        width, height = camera['resolution']
        projection = np.column_stack((grid['newCameraMatrix'] if grid and real else k, np.zeros(3)))
        intrinsics[name] = dict(width=width, height=height, frame_id=f'{name}_camera_optical_frame',
                                encoding='rgb8', k=k.ravel().tolist(), d=distortion,
                                p=projection.ravel().tolist(),
                                distortion_model='rational_polynomial' if len(distortion)==8 else 'plumb_bob',
                                source_raw_k=raw_k.tolist(), source_raw_distortion=raw_d,
                                grid='sensor_raw' if real else 'execution_render')
        cursor = camera['frame_id']
        while cursor not in ('world', 'robot_base') and not cursor.startswith('robot_link_'):
            cursor = frames[cursor]['parent']
        poses[name] = (cursor, resolve_transform(frames, source=camera['frame_id'], target=cursor))
    return intrinsics, poses


def camera_timestamps(review, count, *, real):
    group = review.group
    indices = slice(review.episode.start, review.episode.start + count)
    result = {}
    for camera in CAMERAS:
        real_prefix = f'obs/camera_timing/{camera}'
        sim_field = f'obs/camera_timestamps/{camera}'
        if real and real_prefix in group:
            times = group[real_prefix+'/timestamp_s'][indices]
            result[camera] = [float(t) if available else None
                              for t, available in zip(times, group[real_prefix+'/available'][indices], strict=True)]
        elif not real and sim_field in group:
            result[camera] = group[sim_field][indices].reshape(-1).tolist()
        else:
            result[camera] = [None]*count
    return result


def _export(review, package, folder, limit):
    execution = review.catalog.execution
    recording = execution.get('recording', {})
    real = execution.get('engine') == 'real'
    if (review.group is None or tuple(recording.get('joint_order', ())) != JOINTS
            or recording.get('units') not in ('model_rad', 'm_rad_s') or set(review.episode.media) != set(CAMERAS)):
        raise ValueError('Native HDF5 with six model-radian joints and both recorded cameras required')
    if tuple(package.scene['robot']['joint_order']) != JOINTS:
        raise ValueError('Scene joint order differs from the bridge contract')
    urdf = execution_urdf(package)
    if file_sha256(urdf) != execution.get('urdf_sha256'):
        raise ValueError('Recorded execution URDF and Scene Package differ')
    description, base, edges = robot_description(urdf, package)
    description_raw = description.encode('utf-8')
    (folder/'robot.urdf').write_bytes(description_raw)
    cameras, camera_poses = camera_layout(package, real=real)
    frames = package.scene['frames']
    world_from_base = resolve_transform(frames, source='robot_base', target='world')
    static = [tf('world', 'robot_base', world_from_base)]
    if base != 'robot_base':
        static.append(tf('robot_base', base, np.eye(4)))
    if {'world', 'eef', *(c['frame_id'] for c in cameras.values())} & {child for _, child, _ in edges}:
        raise ValueError('ROS alias conflicts with a URDF link')
    dynamic_cameras = {}
    for name, (parent, pose) in camera_poses.items():
        child = cameras[name]['frame_id']
        if parent in ('world', 'robot_base'):
            static.append(tf(parent, child, pose))
        else:
            dynamic_cameras[child] = (parent.removeprefix('robot_link_'), pose)
    count = min(limit, len(review.timestamps)) if limit is not None else len(review.timestamps)
    stamps = recorded_times(review.timestamps[:count], camera_timestamps(review, count, real=real))
    measured_field = review.fields[0]
    policy_field = 'obs/evaluation/policy_observation_rad'
    correction = recorded_joint_correction(review.catalog, review.episode)
    corrected = real and correction is not None and correction.get('enabled') is True
    joint_field = policy_field if corrected else measured_field
    if corrected and policy_field not in review.group:
        raise ValueError('Real episode declares joint correction but lacks corrected policy observations')
    joint_space = 'real_model_rad' if real and not corrected else 'sim_model_rad'
    start_q = dict(zip(JOINTS, review.group[joint_field][review.episode.start], strict=True))
    link_poses = compile_link_transforms(urdf)
    first_poses = link_poses(start_q)
    for parent, child, kind in edges:
        if kind == 'fixed':
            static.append(tf(parent, child, np.linalg.solve(first_poses[parent], first_poses[child])))
    eef_records = review.group.get('obs/datagen_info/eef_pose/tool0')
    max_eef_delta_m = max_eef_angle_rad = None

    with (folder/'frames.jsonl').open('w', encoding='utf-8') as stream:
        for index, timing in enumerate(stamps):
            row = review.frame(index)
            q = row['values'][joint_field]
            if corrected:
                timing['q_measured_rad'] = row['values'][measured_field]
            poses = link_poses(dict(zip(JOINTS, q, strict=True)))
            transforms = [tf(parent, child, np.linalg.solve(poses[parent], poses[child]))
                          for parent, child, kind in edges if kind != 'fixed']
            eef_pose = poses['tool0']
            transforms.append(tf('robot_base', 'eef', eef_pose))
            if eef_records is not None and recording.get('pose_frame') == 'robot_base':
                recorded = eef_records[row['original_frame']]
                delta_m = np.linalg.norm(eef_pose[:3, 3] - recorded[:3, 3])
                delta_rad = Rotation.from_matrix(eef_pose[:3, :3].T @ recorded[:3, :3]).magnitude()
                max_eef_delta_m = max(max_eef_delta_m or 0., float(delta_m))
                max_eef_angle_rad = max(max_eef_angle_rad or 0., float(delta_rad))
            transforms.extend(tf('eef', child, np.linalg.solve(poses['tool0'], poses[parent] @ local))
                              for child, (parent, local) in dynamic_cameras.items())
            image_sha256 = {}
            for name, rgb in row['rgb'].items():
                camera = cameras[name]
                if rgb.shape != (camera['height'], camera['width'], 3) or rgb.dtype != np.uint8:
                    raise ValueError(f'{name}: video raster differs from CameraInfo')
                pixels = rgb.tobytes()
                (folder/name/f'{index:08}.rgb').write_bytes(pixels)
                image_sha256[name] = sha256(pixels).hexdigest()
            timing.update(original_frame=row['original_frame'], q_rad=q, image_sha256=image_sha256,
                          dynamic_tf_sha256=transform_digest(transforms))
            stream.write(json.dumps({'index': index, 'tf': transforms}, allow_nan=False)+'\n')

    profile = next((file for file in package.files if file.path == 'effective_calibration.json'), None)
    profile_meta = None
    if correction is not None and correction.get('enabled') is True:
        profile_meta = {'name': correction.get('profile_name'), 'sha256': correction.get('sha256')}
    elif correction is None and profile is not None and not real:
        # Historical Sim packages only identify the available profile. Leave
        # joint_correction unknown, even when this legacy reference is present.
        record = json.loads(package_asset(package, profile.path).read_text())
        profile_meta = {'name': record.get('profile_name'), 'sha256': profile.sha256}
    header = dict(schema=SCHEMA, joint_units='rad', joint_order=JOINTS, joint_space=joint_space,
                  joint_source=joint_field, cameras=cameras, static_tf=static,
                  robot_description_sha256=sha256(description_raw).hexdigest(),
                  recorded_eef_max_delta_m=max_eef_delta_m, recorded_eef_max_angle_rad=max_eef_angle_rad,
                  dynamic_edges=[[edge['parent'], edge['child']] for edge in transforms], rows=stamps,
                  source={'dataset': asdict(review.catalog.identity), 'scene': asdict(package.identity),
                          'episode': review.episode.selection_id or review.episode.episode_id,
                          'urdf_sha256': execution['urdf_sha256'], 'calibration_profile': profile_meta,
                          'joint_correction': correction},
                  clock={'ros_epoch': 'episode_relative_rebased', 'source': 'host_monotonic_relative' if real else
                         'recorded_simulation_control_time',
                         'camera_fallback': 'row_joint_stamp_for_unavailable_source_stamp',
                         'bag_order': 'joint_row_time'})
    json_write(folder/'episode.json', header)


def export_episode(dataset, episode_id, scene, output, *, limit=None):
    if limit is not None and limit < 1:
        raise ValueError('Frame limit must be positive')
    output = new_output(output, dataset, Path(scene).parent)
    review = EpisodeReview(dataset, episode_id)
    try:
        if review.group is None:
            raise ValueError('Native HDF5 with six model-radian joints and both recorded cameras required')
        recorded = review.catalog.execution.get('scene_identity')
        if not recorded:
            raise ValueError('Native recording must pin the Scene identity')
        package = load_scene(scene, expected=SceneIdentity(**recorded))
        new_output(output, review.episode.source_root, package.root)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.ros2-export-', dir=output.parent) as temporary:
            stage = Path(temporary)/'episode'
            for name in CAMERAS:
                (stage/name).mkdir(parents=True)
            _export(review, package, stage, limit)
            stage.rename(new_output(output))
    finally:
        review.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('episode_id')
    parser.add_argument('--scene', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--limit', type=int)
    options = parser.parse_args()
    export_episode(options.dataset, options.episode_id, options.scene, options.output, limit=options.limit)
