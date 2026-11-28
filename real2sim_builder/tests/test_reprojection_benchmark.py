"""Synthetic Golden geometry. No local capture, agent, or robot is required."""

import cv2
import numpy as np
import pytest

from real2sim_builder.scene import value


def test_rectified_pixels_share_one_opencv_matrix():
    from real2sim_builder.cameras import rectification_parameters, rectify_rgb, rectify_points

    size = (320, 240)
    k = np.array([[280.25, 0, 154.2], [0, 304.75, 104.6], [0, 0, 1.]])
    distortion = np.array([-.18, .035, .002, -.003, .0004])
    image = np.random.default_rng(43).integers(0, 256, (240, 320, 3), dtype=np.uint8)
    expected, _ = cv2.getOptimalNewCameraMatrix(k, distortion, size, 0, size)
    parameters = rectification_parameters(k, distortion, size)
    np.testing.assert_array_equal(parameters['newCameraMatrix'], expected)
    np.testing.assert_array_equal(rectify_rgb(image, parameters), cv2.undistort(image, k, distortion, None, expected))

    points = np.array([[-.22,.11,.72],[.27,-.18,.8],[.01,.02,.4]])
    uv, _ = cv2.projectPoints(points, np.zeros(3), np.zeros(3), k, distortion)
    homogeneous = points @ expected.T
    np.testing.assert_allclose(rectify_points(uv.reshape(-1, 2), parameters),
                               homogeneous[:, :2] / homogeneous[:, 2:], atol=1e-6)


def test_static_board_solves_only_world_camera():
    from real2sim_builder.calibration.camera import fit_static_camera
    from real2sim_builder.scene import empty

    k = np.array([[530.4,0,297.2],[0,550.6,215.8],[0,0,1.]])
    points = np.array([[x, y, 0.] for y in (.02,.05,.08) for x in (.02,.05,.08,.11)])
    board_to_camera = np.array([.18,-.25,.05])
    camera_t = np.array([-.055,-.04,.48])
    uv, _ = cv2.projectPoints(points, board_to_camera, camera_t, k, None)
    scene = empty('golden board')
    base = np.eye(4)
    base[:3, 3] = [.13, -.08, .05]
    scene['frames']['robot_base'] = {'parent':'world', 'transform':value(base.tolist(),'estimated')}
    scene['cameras'] = [{'id':'side','frame':'world','resolution':[640,480],
                         'K':value(k.tolist(),'calibrated'),'distortion':value([0.]*5,'calibrated'),
                         'pose':value(None)}]
    held = np.array([0, 3, 8, 11])
    train = np.setdiff1d(np.arange(len(points)), held)
    camera, metrics = fit_static_camera(scene['cameras'][0], points[train], uv[train, 0],
                                        (points[held], uv[held, 0]), evidence=['independent golden image'])
    expected = np.eye(4)
    expected[:3,:3] = cv2.Rodrigues(board_to_camera)[0]
    expected[:3,3] = camera_t
    assert camera['pose']['provenance'] == 'calibrated'
    np.testing.assert_allclose(camera['pose']['value'], np.linalg.inv(expected), atol=1e-7)
    assert metrics['holdout_after']['max_px'] < 1.0
    assert scene['frames']['robot_base']['transform']['value'] == base.tolist()
    with pytest.raises(ValueError, match='world'):
        fit_static_camera(dict(scene['cameras'][0], frame='robot_base'), points[train], uv[train, 0],
                          (points[held], uv[held, 0]), evidence=['golden image'])
    with pytest.raises(ValueError, match='1 px'):
        fit_static_camera(scene['cameras'][0], points[train], uv[train, 0],
                          (points[held], uv[held, 0]+[1.5,0]), evidence=['golden image'])


def test_charuco_candidate_fit_uses_real_detector_and_preserves_robot_base(tmp_path):
    from real2sim_builder.project import Candidate, Project
    from real2sim_builder.scene import empty

    project = Project.create(tmp_path, 'golden board')
    board_config = dict(dictionary='DICT_4X4_50', squares=[6, 5], square_length_m=.03,
                        marker_length_m=.021, T_world_board=np.eye(4).tolist())
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    board = cv2.aruco.CharucoBoard((6, 5), .03, .021, dictionary)
    board_image = board.generateImage((300,250))
    raster = np.full((480,640), 255, np.uint8)
    raster[108:358, 176:476] = board_image
    fit_image, check_image = 'input/board-fit.png', 'input/board-check.png'
    assert cv2.imwrite(str(project.root / fit_image), raster)
    raster[0,0] = 240
    assert cv2.imwrite(str(project.root / check_image), raster)
    scene = empty('golden board')
    base = np.eye(4)
    base[:3, 3] = [.13, -.08, .05]
    scene['frames']['robot_base'] = {'parent':'world','transform':value(base.tolist(),'estimated')}
    scene['cameras'] = [
        dict(id='side', frame='world', resolution=[640,480], pose=value(np.eye(4).tolist(),'estimated'),
             K=value([[600,0,302.5],[0,600,227.5],[0,0,1]],'calibrated'),
             distortion=value([0.]*5,'calibrated'))]
    project.save_scene(scene)
    candidate = Candidate.create(project, 'static_camera')
    options = dict(board=board_config, fit_images=[fit_image], validation_images=[check_image])
    report = candidate.fit('static-camera:side', options)
    assert report['holdout_after']['max_px'] < 1.0
    assert candidate.scene['cameras'][0]['pose']['provenance'] == 'calibrated'
    assert candidate.scene['frames'] == scene['frames']
    assert project.scene == scene
    with pytest.raises(ValueError, match='calibrated parameter locked'):
        candidate.fit('camera:side')


@pytest.mark.parametrize('sensor', ['side', 'wrist'])
def test_native_reprojection_and_ee_golden(tmp_path, sensor):
    """The pixel reference is an independent OpenCV projection and raster."""
    from real2sim_builder.calibration.camera import reprojection_metrics
    from real2sim_builder.calibration.geometry import link_transforms
    from real2sim_builder.cameras import rectification_parameters
    from real2sim_builder.rendering import Renderer
    from real2sim_builder.scene import empty

    model = tmp_path / 'golden.urdf'
    model.write_text('''<robot name="golden"><link name="root"/><link name="arm"/><link name="tip"/>
        <joint name="shoulder" type="revolute"><parent link="root"/><child link="arm"/>
        <origin xyz="0 0 1.1"/><axis xyz="0 0 1"/></joint>
        <joint name="tip_fix" type="fixed"><parent link="arm"/><child link="tip"/>
        <origin xyz=".23 0 0"/></joint></robot>''')
    size = (320,240)
    k = np.array([[303.7,0,138.15],[0,278.2,109.4],[0,0,1.]])
    distortion = [-.12,.028,.002,-.004,.0003]
    params = rectification_parameters(k, distortion, size)
    native_k = np.asarray(params['newCameraMatrix'])
    scene = empty('native benchmark')
    scene['cameras'] = [dict(id=sensor, frame='world', resolution=list(size),
                             pose=value(np.eye(4).tolist(),'calibrated'), K=value(native_k.tolist(),'derived'),
                             distortion=value([0.]*5,'derived'))]
    pose = np.eye(4)
    pose[:3,3] = [.23,0,1.1]
    scene['objects'] = [dict(id='tip', role='manipulable_object', frame='world', pose=value(pose.tolist(),'derived'),
                             dimensions=value([.053]*3,'measured'), visual={'type':'sphere'},
                             collision={'type':'sphere'}, color=value([1.,0.,0.],'measured'),
                             physics={'mass_kg':value(None),'friction':value(.1,'measured')})]
    expected_px, actual_px, rendered_px, ee_mm = [], [], [], []
    with Renderer(scene,tmp_path,tmp_path/'render') as renderer:
        for angle in (-.4, .21, .77):
            ee_reference = np.array([.23*np.cos(angle),.23*np.sin(angle),1.1])
            eye = np.eye(4)
            if sensor == 'wrist':
                eye[:3,3] = [.07*np.cos(angle),.07*np.sin(angle),.20]
            optical = ee_reference - eye[:3,3]
            uv, _ = cv2.projectPoints(optical[None], np.zeros(3), np.zeros(3), native_k, None)
            uv = uv.ravel()
            raster = np.zeros((240,320), np.uint8)
            cv2.circle(raster, tuple(np.rint(uv).astype(int)), 3, 255, -1)
            image, joint_state, camera_params = (raster, {'shoulder':angle}, params)
            actual_px.append(np.argwhere(image > 0).mean(axis=0)[::-1])
            expected_px.append(uv)
            ee_position = link_transforms(model,joint_state)['tip'][:3,3]
            ee_mm.append(1000*np.linalg.norm(ee_reference - ee_position))
            pose[:3,3] = ee_position
            scene['objects'][0]['pose']['value'] = pose.tolist()
            scene['cameras'][0]['pose']['value'] = eye.tolist()
            scene['cameras'][0]['K']['value'] = camera_params['newCameraMatrix']
            renderer.update_scene(scene)
            assert renderer.rgb(sensor).shape == (240,320,3)
            pixels = np.argwhere(renderer.visible_silhouettes(sensor)['tip'])
            rendered_px.append(pixels.mean(axis=0)[::-1])
    geometric = reprojection_metrics(expected_px, rendered_px)
    raster = reprojection_metrics(actual_px, rendered_px)
    print(f'{sensor} projection mean/max {geometric["mean_px"]:.3f}/{geometric["max_px"]:.3f} px; '
          f'Golden image mean/max {raster["mean_px"]:.3f}/{raster["max_px"]:.3f} px; EE max {max(ee_mm):.6f} mm')
    assert geometric['max_px'] < .50
    assert raster['max_px'] < 1.0
    assert max(ee_mm) < 1.0
    assert reprojection_metrics(actual_px, np.asarray(rendered_px) + [2,0])['max_px'] > 1.0
    wrong_ee = link_transforms(model, {'shoulder':angle + .01})['tip'][:3,3]
    assert 1000 * np.linalg.norm(ee_reference - wrong_ee) > 1.0
