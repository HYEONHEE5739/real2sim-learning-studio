"""Align a shared Side camera using only visually identified robot CAD points."""
import copy
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from ..capture import observation_scene
from ..cameras import project_pixels
from ..files import digest, read, sha, write
from ..observations import alignment_observation, camera_type, rechecked_blur_images, view_quality_reasons
from ..scene import frame_world, identifier, local_path, value, world_pose


def robot_view(scene):
    view = copy.deepcopy(scene)
    view['objects'] = [obj for obj in view['objects'] if obj['role'] == 'reference_robot' or obj.get('link')]
    for name in ('geometry_constraints', 'workflow', 'view_registrations'):
        view.pop(name, None)
    return view


def _level_scene(scene):
    from ..editing import preserve

    result = robot_view(scene)
    old = result['frames']['robot_base']
    base = frame_world(result, 'robot_base')
    if np.allclose(base[:3, 2], [0, 0, 1], atol=1e-8, rtol=0):
        return result
    yaw = np.arctan2(base[1, 0], base[0, 0])
    base[:3, :3] = Rotation.from_euler('z', yaw).as_matrix()
    local = np.linalg.inv(frame_world(result, old['parent'])) @ base if old['parent'] else base
    new = {**old, 'transform': value(local.tolist(), 'derived', ['Level base for Side TF fit'])}
    preserve(old, new)
    result['frames']['robot_base'] = new
    return result


def _projection(camera, points, parameters):
    optical = points @ Rotation.from_rotvec(parameters[:3]).as_matrix().T + parameters[3:]
    projected = optical.copy()
    projected[:, 2] = np.maximum(projected[:, 2], .005)
    return project_pixels(camera, projected), optical[:, 2]


def _fit(camera, points, pixels, initial=None):
    if len(points) < 4 or np.linalg.matrix_rank(points - points.mean(axis=0)) < 2:
        raise ValueError('Side TF needs at least four non-collinear CAD observations')
    ok, rvec, tvec = cv2.solvePnP(points, pixels, np.array(camera['K']['value'], float),
                                  np.array(camera['distortion']['value'], float), flags=cv2.SOLVEPNP_SQPNP)
    seeds = [np.r_[rvec.ravel(), tvec.ravel()]] if ok else []
    if initial is not None:
        seeds.append(initial)
    if not seeds:
        raise ValueError('No forward Side camera solution from the CAD points')

    def residual(v):
        uv, depth = _projection(camera, points, v)
        return np.r_[(uv - pixels).ravel(), np.minimum(depth - .02, 0) * 2000]

    solutions = [least_squares(residual, v, loss='soft_l1', f_scale=4., max_nfev=200) for v in seeds]
    usable = [sol for sol in solutions if sol.success and np.linalg.matrix_rank(sol.jac) == 6
              and np.all(_projection(camera, points, sol.x)[1] > .02)]
    if not usable:
        raise ValueError('Side TF is underdetermined or places correspondences behind the camera')
    best = min(usable, key=lambda sol: sol.cost)
    column_norms = np.linalg.norm(best.jac, axis=0)
    return best.x, float(np.linalg.cond(best.jac / column_norms))


def _errors(camera, points, pixels, params):
    uv, depth = _projection(camera, points, params)
    error = np.linalg.norm(uv - pixels, axis=1)
    return {'mean_px': float(error.mean()), 'max_px': float(error.max()), 'count': len(error),
            'all_in_front': bool(np.all(depth > .02))}, uv


def align_side(project, scene, context, landmarks, output, *, render=True):
    """Fit 6-DoF in the original Side grid, with frozen q correction and optics."""
    from ..device_calibration import device_side_projection
    from ..rendering import DEFAULT_MUJOCO_RENDERER, configure_if_compatible

    output = Path(output)
    record = scene['reconstruction_state']['device_joint_calibration']
    optics = device_side_projection(record)
    if optics is None:
        raise ValueError('An approved device Side lens is required')
    mode = context['render_options'].get('renderer', DEFAULT_MUJOCO_RENDERER)
    if render and not configure_if_compatible(mode):
        raise ValueError('Run side_lock in a fresh MuJoCo render process')
    leveled = _level_scene(scene)
    source_camera = next((cam for cam in scene['cameras'] if cam['id'] == 'side'), None)
    evidence = [f"Device {record['device_id']} approved lens profile {record['profile_name']}",
                'Profile SHA-256 ' + digest(record)]
    camera = copy.deepcopy(source_camera) if source_camera else {'id':'side', 'camera_type':'side', 'frame':'world'}
    camera.update(resolution=optics['resolution'], K=value(optics['raw_K'], 'calibrated', evidence),
                  distortion=value(optics['raw_distortion'], 'calibrated', evidence),
                  pose=value(np.eye(4).tolist(), 'derived'))
    if source_camera:
        for key in ('K', 'distortion'):
            if source_camera[key]['value'] == camera[key]['value']:
                camera[key] = copy.deepcopy(source_camera[key])
    leveled['cameras'] = [camera]
    selected = set(context['training_ids']) - set(context.get('reserved_reference_ids', ()))
    originals = project.read_evidence(image_ids=selected, raw_image_ids=context.get('fresh_render_image_ids', ()))['images']
    rechecked = rechecked_blur_images(project, originals)
    frames = {}
    seen = set()
    for image in originals:
        name = image['id']
        if (name not in selected or image.get('split') != 'train' or camera_type(image) != 'side'
                or not image.get('session_id')
                or image.get('q_measured') is None or view_quality_reasons(image, rechecked=rechecked)):
            continue
        if name in seen:
            raise ValueError('Duplicate Side observation ID')
        seen.add(name)
        if (image['resolution'] != optics['resolution'] or image.get('exif_orientation', 1) != 1
                or (image.get('pixel_from_camera') is not None
                    and not np.allclose(image['pixel_from_camera'], np.eye(3)))):
            raise ValueError(name + ': Side TF requires the original calibrated sensor grid')
        path = local_path(project.root, image['path'])
        if sha(path) != image['sha256']:
            raise ValueError(name + ': Side capture SHA changed')
        aligned = alignment_observation(scene, image)
        model = scene['robot_model']
        if (aligned['joint_names'] != model['joint_names'] or aligned.get('robot_model_sha256') != model['model_sha256']
                or aligned.get('mapping_sha256') != model['mapping']['sha256']):
            raise ValueError(name + ': Side capture model or encoder mapping differs')
        posed = observation_scene(leveled, {**aligned, 'eligible': True}, project.root, complete=False)
        frames[name] = (path, posed, tuple(aligned['q_measured']))

    if not isinstance(landmarks, list):
        raise ValueError('Side landmarks must be a JSON list')
    points, pixels, ids, base_points, keys = [], [], [], [], set()
    for row in landmarks:
        if not isinstance(row, dict) or set(row) != {'image_id', 'link', 'point_m', 'uv_px'}:
            raise ValueError('Use image_id, link, point_m and uv_px for each Side CAD landmark')
        name = identifier(row['image_id'])
        if name not in frames:
            raise ValueError('Side landmark must reference an eligible training image: ' + name)
        link = identifier(row['link'])
        frame = 'robot_base' if link == 'robot_base' else 'robot_link_' + link
        point, uv = np.asarray(row['point_m'], float), np.asarray(row['uv_px'], float)
        if (point.shape != (3,) or uv.shape != (2,) or not np.isfinite(point).all() or not np.isfinite(uv).all()
                or (uv < 0).any() or (uv >= optics['resolution']).any()):
            raise ValueError('Invalid Side CAD local point or original image pixel')
        if (name, frame, tuple(point)) in keys:
            raise ValueError('Duplicate Side CAD correspondence')
        keys.add((name, frame, tuple(point)))
        posed = frames[name][1]
        if frame not in posed['frames']:
            raise ValueError('Unknown Side landmark URDF link: ' + link)
        points.append((frame_world(posed, frame) @ np.r_[point, 1.])[:3])
        pixels.append(uv)
        ids.append(name)
        base_points.append(frame == 'robot_base')

    if not points:
        raise ValueError('Mark robot base and moving CAD landmarks in the eligible Side training captures')
    xyz, uv, ids = np.asarray(points), np.asarray(pixels), np.asarray(ids)
    groups = {}
    for i, name in enumerate(ids):
        groups.setdefault(frames[name][2], []).append(i)
    initial = None
    if source_camera and source_camera['pose']['value'] is not None:
        transform = np.linalg.inv(world_pose(scene, source_camera))
        initial = np.r_[Rotation.from_matrix(transform[:3, :3]).as_rotvec(), transform[:3, 3]]
    params, condition = _fit(camera, xyz, uv, initial)
    optical = np.eye(4)
    optical[:3, :3] = Rotation.from_rotvec(params[:3]).as_matrix()
    optical[:3, 3] = params[3:]
    solved_local = np.linalg.inv(frame_world(leveled, camera['frame'])) @ np.linalg.inv(optical)
    camera['pose'] = value(solved_local.tolist(), 'optimized', ['Side CAD landmarks and measured q'])
    fixed_pose = source_camera and (source_camera['pose']['provenance'] in ('measured', 'calibrated')
                                    or source_camera.get('calibration_quality', {}).get('state') == 'CALIBRATED')
    if fixed_pose:
        if any(source_camera[key]['value'] != camera[key]['value'] for key in ('K', 'distortion')):
            raise ValueError('Stage 1 fit must preserve the independently calibrated Side pose and optics')
        camera, params = copy.deepcopy(source_camera), initial
    fit, projected = _errors(camera, xyz, uv, params)
    loo = []
    for pose, indices in groups.items():
        train = np.ones(len(ids), dtype=bool)
        train[indices] = False
        # Initialize folds only from their training points. The full-fit pose
        # and the previous Scene may both have seen these held-out captures.
        try:
            held_params = params if fixed_pose else _fit(camera, xyz[train], uv[train])[0]
            held, _ = _errors(camera, xyz[indices], uv[indices], held_params)
            loo.append({'images': sorted(set(ids[indices])), 'status': 'EVALUATED', **held})
        except (ValueError, cv2.error) as error:
            loo.append({'images': sorted(set(ids[indices])), 'status': 'NEEDS_DATA', 'reason': str(error)})
    usable = [row for row in loo if row['status'] == 'EVALUATED' and row['all_in_front']]
    need = []
    if not any(base_points) or all(base_points):
        need.append('Identify both stationary robot base and moving arm CAD landmarks')
    if len(groups) < 2 or len(usable) != len(groups):
        need.append('More observable measured poses are needed for leave-one-pose-out verification')
    if missing := frames.keys() - set(ids):
        need.append('Side CAD correspondences missing for: ' + ', '.join(sorted(missing)))
    report = {
        'status': 'REVIEW_REQUIRED' if need else 'READY_FOR_VISUAL_LOCK', 'needs': need,
        'pose_source': 'protected_preexisting_pose' if fixed_pose else 'fitted_pose',
        'profile_sha256': digest(record), 'base': leveled['frames']['robot_base'], 'side': camera,
        'fit': fit, 'loo': loo, 'condition_number': condition,
        'before': _errors(camera, xyz, uv, initial)[0] if initial is not None else None,
        'loo_mean_px': sum(row['mean_px'] * row['count'] for row in usable) / sum(row['count'] for row in usable) if usable else None,
        'loo_max_px': max((row['max_px'] for row in usable), default=None),
        'poses': {name: _errors(camera, xyz[ids == name], uv[ids == name], params)[0]
                  for name in sorted(set(ids))},
        'source_images': sorted(frames), 'physical_verified': False,
    }
    if render:
        _render_side(project, mode, frames, camera, ids, uv, projected, output)
        from ..validation import comparison_sheets
        comparison_sheets([{'image_id': name, 'camera_type': 'side', 'fit': fit}
                           for name, fit in report['poses'].items()], output, output)
    write(output / 'report.json', report)
    return report


def _render_side(project, mode, frames, camera, ids, observed, projected, output):
    from ..rendering import Renderer, render_views
    from ..validation import compare, silhouette_overlay

    with render_views(Renderer, project.root, output/'native', mode=mode) as render_view:
        for name, (path, posed, _) in frames.items():
            posed['cameras'] = [camera]
            with Image.open(path) as image:
                real = np.asarray(image.convert('RGB'))
            folder = output / name
            with render_view(posed, 'side') as renderer:
                compare(real, renderer.rgb('side'), folder)
                masks = renderer.visible_silhouettes('side')
                if masks:
                    outline = np.logical_or.reduce(list(masks.values()))
                    silhouette_overlay(real, {'robot': outline}, folder/'outline.png')
            annotated = real.copy()
            for a, b in zip(observed[ids == name], projected[ids == name]):
                uv = tuple(np.rint(a).astype(int))
                xy = tuple(np.rint(np.clip(b, -10000, 10000)).astype(int))
                cv2.line(annotated, uv, xy, (255,255,255), 1)
                cv2.circle(annotated, uv, 3, (255,178,55), 1)
                cv2.circle(annotated, xy, 3, (30,230,240), 1)
            Image.fromarray(annotated).save(folder/'landmarks.png')


def main():
    import argparse
    import json
    from ..submission_compiler import owned_file
    from ..project import Project

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('landmarks', help='Workspace-relative JSON list of Side CAD points')
    parser.add_argument('label', help='New experiment label')
    args = parser.parse_args()
    work = Path.cwd().resolve()
    inputs = work / 'inputs'
    from ..files import frozen_project_path

    project = Project(frozen_project_path(inputs), read_only=True)
    output = work / 'experiments' / identifier(args.label)
    if not output.resolve().is_relative_to(work):
        raise ValueError('Stage 1 output must stay inside the workspace')
    output.mkdir(parents=True, exist_ok=False)
    report = align_side(project, read(inputs/'scene.json'), read(inputs/'context.json'),
                        read(owned_file(work, args.landmarks)), output)
    print(json.dumps({'report': str(output/'report.json'), 'status': report['status']}))


if __name__ == '__main__':
    main()
