"""Image-only drafts keep unresolved geometry explicit; no retired Scan route."""
from PIL import Image
from real2sim_builder.project import Project




def test_validation_report_completes_with_no_images_and_no_fake_pass(tmp_path):
    from real2sim_builder.reconstruction import validate_scene
    from scene_fixture import table_scene
    p=Project.create(tmp_path/'projects','validation');p.save_scene(table_scene())
    report,rendered=validate_scene(p,p.scene,None,tmp_path/'review',{'mae':.1,'silhouette_iou':.8,'reprojection_px':3.})
    assert report['passed'] is False and report['physics_status']=='PHYSICS_NOT_VALIDATED'
    assert report['input_signature']==p.signature() and 'diagnosis' in report and 'coverage' in report
    assert rendered=={}


def test_review_promotes_draft_even_when_scores_fail_but_independent_approval_requires_unused_evidence(tmp_path):
    import pytest
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import write
    from real2sim_builder.observations import _record_holdout_usage
    from real2sim_builder.reconstruction import _independent_inputs
    from scene_fixture import table_scene

    project = Project.create(tmp_path, 'review policy')
    project.save_scene(table_scene())
    owner = Candidate.create(project, 'review')
    write(owner.root/'metrics.json', {'input_signature':project.signature(owner.scene),'images':[{'mae':.5}],
                                   'evaluation_policy':'review','passed':False,'threshold_passed':False})
    with pytest.raises(ValueError, match='fresh independent'):
        owner.promote(policy='independent')
    assert owner.promote(policy='review')['acceptance'] == 'DRAFT'

    held = {'id':'held','group_id':'new_group','sha256':'a'*64,'split':'validation','eligible':True}
    assert _independent_inputs(project,[held])
    _record_holdout_usage(project,[held],project.scene,'candidate_comparison')
    assert not _independent_inputs(project,[held])
    assert not _independent_inputs(project,[{**held,'id':'same_capture_relabelled','group_id':'renamed'}])


def test_independent_evaluate_uses_a_fresh_holdout_once(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    import numpy as np
    from real2sim_builder import rendering, validation
    from real2sim_builder.files import sha
    from real2sim_builder.reconstruction import validate_scene
    from scene_fixture import table_scene

    project = Project.create(tmp_path/'scenes', 'independent policy')
    scene = table_scene()
    project.save_scene(scene)
    rgb_path = project.root/'input/held.png'
    rgb = np.full((120,160,3),100,np.uint8)
    Image.fromarray(rgb).save(rgb_path)
    data = project.read_evidence(resolve=False)
    data['images'].append({'id':'held','split':'validation','camera':'side','resolution':[160,120],
                           'path':'input/held.png','sha256':sha(rgb_path),'group_id':'held_group','eligible':True})
    project.write_evidence(data)

    @contextmanager
    def for_observation(*args):
        yield SimpleNamespace(scene=scene, rgb=lambda _:rgb)

    monkeypatch.setattr(rendering, 'for_observation', for_observation)
    monkeypatch.setattr(validation,'view_object_metrics',lambda *a:(
        [{'object':obj['id'],'iou':1.,'center_error_px':0.} for obj in scene['objects']],{}))
    report, _ = validate_scene(project, scene, None, tmp_path/'review', policy='review')
    assert report['validation_scope'] == 'REVIEW_DRAFT' and not report['images']
    report, _ = validate_scene(project, scene, None, tmp_path/'first', policy='independent')
    assert report['passed'] and report['independent_verification'], report
    report, _ = validate_scene(project, scene, None, tmp_path/'repeat', policy='independent')
    assert not report['passed'] and report['final_independent_test'] == 'FAILED'


def test_mujoco_validation_uses_current_camera_pose_for_each_observations_landmarks(tmp_path, monkeypatch):
    from copy import deepcopy
    import numpy as np
    from real2sim_builder import validation
    from real2sim_builder.calibration.camera import project_point
    from real2sim_builder.files import sha
    from real2sim_builder.observations import observation_frame
    from real2sim_builder.reconstruction import validate_scene
    from real2sim_builder.rendering import Renderer
    from real2sim_builder.scene import camera_calibration_signature, world_pose
    from scene_fixture import table_scene

    project = Project.create(tmp_path, 'multiview validation')
    scene = table_scene()
    camera = scene['cameras'][0]
    evidence = project.read_evidence(resolve=False)
    expected_poses = {}
    fresh_images = {}
    pixels = []
    for index, offset in enumerate((0., .12)):
        identity = f'pose_{index}'
        posed = deepcopy(scene)
        posed_camera = posed['cameras'][0]
        posed_camera['pose']['value'][0][3] += offset
        pose = posed_camera['pose']['value']
        expected_poses[identity] = pose
        with Renderer(posed, project.root, tmp_path / identity) as fresh:
            fresh_images[identity] = fresh.rgb('side')
        path = project.root / 'input' / (identity + '.png')
        Image.fromarray(fresh_images[identity]).save(path)
        image = {'id': identity, 'scene_state_id': 'layout', 'group_id': identity, 'camera': 'side',
                 'camera_type': 'side', 'role': 'scene_photo', 'split': 'train', 'eligible': True,
                 'resolution': camera['resolution'], 'path': path.relative_to(project.root).as_posix(),
                 'sha256': sha(path)}
        evidence['images'].append(image)
        scene.setdefault('view_registrations', {})[identity] = {
            'camera': 'side', 'camera_type': 'side', 'scene_state_id': 'layout',
            'source_image_sha256': image['sha256'], 'capture_frame': observation_frame(image),
            'camera_signature': camera_calibration_signature(scene, camera),
            'T_world_camera': pose, 'status': 'REGISTERED_ESTIMATED', 'calibration_evidence': ['synthetic fixture'],
        }
        point = {'object': 'block', 'camera': 'side', 'observation': identity, 'point_m': [0., 0., .03]}
        uv, depth = project_point(posed, posed_camera, point)
        assert depth > 0
        pixels.append(uv)
        evidence['landmarks'].append({**point, 'uv': uv.tolist()})
    project.write_evidence(evidence)
    assert np.linalg.norm(pixels[1] - pixels[0]) > 5

    actual_poses = {}
    paired_diagnostics = validation.paired_diagnostics

    def record_pose(project, image, real, sim, folder, posed_scene, engine):
        actual_poses[image['id']] = world_pose(posed_scene, posed_scene['cameras'][0])
        return paired_diagnostics(project, image, real, sim, folder, posed_scene, engine)

    monkeypatch.setattr(validation, 'paired_diagnostics', record_pose)
    with Renderer(scene, project.root, tmp_path / 'default') as renderer:
        report, rendered = validate_scene(project, scene, renderer, tmp_path / 'review', policy='review')

    assert [row['observation'] for row in report['images']] == list(expected_poses)
    for row in report['images']:
        identity = row['observation']
        np.testing.assert_array_equal(rendered[row['image']], fresh_images[identity])
        block = next(obj for obj in row['objects'] if obj['object'] == 'block')
        assert block['landmark_count'] == 1
        assert block['landmark_rmse_px'] < 1e-8, identity
        np.testing.assert_allclose(actual_poses[identity], expected_poses[identity], rtol=0, atol=1e-12)
