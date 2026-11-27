import copy

import numpy as np
import pytest
from PIL import Image

from real2sim_builder.calibration import geometry
from real2sim_builder.calibration.camera import project_point
from real2sim_builder.files import write
from real2sim_builder.observations import register_image
from real2sim_builder.project import Project
from real2sim_builder.scene import value
from test_builder_export import legacy_scene


@pytest.mark.parametrize('anchors', [True, False])
def test_joint_fit_keeps_one_object_and_one_shared_camera(tmp_path, anchors):
    project = Project.create(tmp_path, 'joint fit')
    truth = legacy_scene()
    left = truth['cameras'][0]
    right = copy.deepcopy(left)
    right.update(id='other', pose=value(copy.deepcopy(left['pose']['value']), 'estimated'))
    right['pose']['value'][0][3] += .12
    truth['cameras'].append(right)
    truth['objects'][1]['pose']['provenance'] = 'estimated'
    training = []
    landmarks = []
    for camera in truth['cameras']:
        if not anchors and camera is left:
            continue
        path = tmp_path / f"{camera['id']}.png"
        Image.new('RGB', (160, 120), (110 if camera is left else 112, 100, 90)).save(path)
        image = register_image(project, path, camera=camera['id'], camera_type='side', scene_state='layout')
        training.append(image['id'])
        points = [[x, y, z] for x in (-.03, .03) for y in (-.03, .03) for z in (-.03, .03)]
        features = [{'point_m': point, 'object': 'block'} for point in points]
        if anchors:
            features += [{'point_m': [3*x, 4*y, 2*z], 'frame': 'world'} for x,y,z in points]
        for feature in features:
            uv, depth = project_point(truth, camera, feature)
            assert depth > 0
            landmarks.append({**feature, 'observation': image['id'], 'camera': camera['id'],
                              'uv': uv.tolist(), 'weight': 1.})
    data = project.evidence
    for image in data['images']:
        image['eligible'] = True
    data['landmarks'] = landmarks
    write(project.root/'input/evidence.yaml', data)
    seed = copy.deepcopy(truth)
    seed['cameras'][1]['pose']['value'][0][3] += .027
    seed['objects'][1]['pose']['value'][1][3] += .018
    before = copy.deepcopy(seed)
    fitted, report = geometry.fit_groups(project, seed, ['camera:other', 'object:block'], training)
    assert seed == before
    if anchors:
        assert report['status'] == 'IMPROVED'
        assert report['after_rmse_px'] < 1e-4
        np.testing.assert_allclose(fitted['cameras'][1]['pose']['value'], right['pose']['value'], atol=1e-5)
        np.testing.assert_allclose(fitted['objects'][1]['pose']['value'], truth['objects'][1]['pose']['value'], atol=1e-5)
    else:
        assert report['status'] == 'NEEDS_MORE_DATA'
        assert fitted == before


def test_agent_binds_rgb_proposal_without_rewriting_source_evidence(tmp_path):
    from PIL import ImageDraw
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.automation import _bind_observations, _inspect_scene
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import sha
    from real2sim_builder.observations import annotation_evidence

    project=Project.create(tmp_path,'image proposal')
    scene=legacy_scene()
    scene['objects'][1]['color']=value([.8,.04,.04],'estimated')
    project.save_scene(scene)
    picture=Image.new('RGB',(160,120),'white')
    ImageDraw.Draw(picture).rectangle((34,45,53,64),fill=(204,10,10))
    rgb=tmp_path/'camera.png';picture.save(rgb)
    view=register_image(project,rgb,camera='side',camera_type='side',scene_state='layout')
    candidate=Candidate.create(project,'observe')
    apply_scene_plan(candidate,{'object_poses':[],'cameras':[],'needs':[]},scene_state='layout')
    frozen=sha(project.root/'input/evidence.yaml')
    request={'action':'observe','objects':['block'],'evidence':[view['id']]}
    result=_inspect_scene(candidate,request,candidate.root,{})
    selection=next(row for row in result['proposals'] if row['object_hint']=='block' and row.get('mask_path'))
    bind={'action':'bind_observations','objects':['block'],'evidence':[view['id']],
          'scene_plan':{'selections':[{'object_id':'block','proposal_id':selection['id'],'occluded':False}]}}
    _bind_observations(candidate,bind,[{**request,'experiment_result':result},bind])
    derived=annotation_evidence(project,candidate.scene)['masks']
    assert len(derived)==1 and derived[0]['observation']==view['id'] and derived[0]['mask_kind']=='silhouette'
    assert derived[0]['provenance']=='derived'
    assert sha(project.root/'input/evidence.yaml')==frozen


def test_direct_landmark_uses_observation_and_shape_identity(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import sha
    from real2sim_builder.observations import annotation_evidence, bind_landmarks

    project = Project.create(tmp_path, 'direct landmark')
    project.save_scene(legacy_scene())
    rgb = tmp_path/'photo.png'
    Image.new('RGB',(160,120)).save(rgb)
    image = register_image(project,rgb,camera='side',camera_type='side',scene_state='layout')
    selected = Candidate.create(project,'draft')
    apply_scene_plan(selected,{'object_poses':[],'cameras':[],'needs':[]},scene_state='layout')
    frozen = sha(project.root/'input/evidence.yaml')
    annotation = {'image_id':image['id'],'object_id':'block','uv_px':[70,57],'point_m':[.013,.013,.013],
                  'sigma_px':1.8,'reason':'A visible corner with corresponding CAD vertex'}
    with pytest.raises(ValueError,match='inside the original image'):
        bind_landmarks(selected,[{**annotation,'uv_px':[160,57]}],[image['id']])
    assert not annotation_evidence(project,selected.scene)['landmarks']
    bind_landmarks(selected,[annotation],[image['id']])
    measured = annotation_evidence(project,selected.scene)['landmarks'][0]
    assert measured['sigma_px']==1.8 and measured['detector']=='agent_visual_annotation'
    revised = selected.scene
    revised['objects'][1]['visual']={'type':'cylinder'}
    assert not annotation_evidence(project,revised)['landmarks']
    assert sha(project.root/'input/evidence.yaml')==frozen


def test_other_layout_fit_keeps_static_objects_out_of_robot_residuals(tmp_path):
    from real2sim_builder.observations import landmark_in_scope
    from real2sim_builder.validation import frame_landmark_metrics
    from real2sim_builder.automation import fitting_scores

    scene = legacy_scene()
    scene['frames']['robot_base'] = {'parent':'world','transform': value(np.eye(4).tolist(),'estimated')}
    camera = scene['cameras'][0]
    view = {'id':'off_layout','image_id':'off_layout','comparison_scope':'robot_context_only',
            'split':'train','resolution':[160,120],'q_measured':[0.]}
    points = [{'frame':'world','point_m':[0.,0.,0.]},
              {'object':'block','point_m':[0.,0.,0.]},
              {'frame':'robot_base','point_m':[0.,0.,0.]}]
    for point in points:
        point.update(observation=view['id'],uv=[36,44])
    assert [landmark_in_scope(scene,view,row) for row in points]==[False,False,True]
    residuals=frame_landmark_metrics(scene,camera,view,{'landmarks':points})
    assert len(residuals)==1 and residuals[0]['object_id']=='frame:robot_base'
    assert list(fitting_scores({'images':[{**view,'frame_landmarks':residuals}]}).values())==[
        [residuals[0]['landmark_rmse_px']]]


def test_pose_plan_preserves_unchanged_camera_parameter_evidence(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.candidate import Candidate

    project = Project.create(tmp_path, 'camera provenance')
    scene = legacy_scene()
    camera = scene['cameras'][0]
    camera['K'] = value(camera['K']['value'], 'estimated', ['original intrinsic estimate'])
    camera['distortion'] = value(camera['distortion']['value'], 'estimated', ['original lens estimate'])
    camera['pose']['provenance'] = 'estimated'
    project.save_scene(scene)
    rgb = tmp_path/'side.png'
    Image.new('RGB', tuple(camera['resolution'])).save(rgb)
    image = register_image(project, rgb, camera=camera['id'], camera_type='side', scene_state='layout')
    candidate = Candidate.create(project, 'pose_only')
    pose = copy.deepcopy(camera['pose']['value'])
    pose[0][3] += .02
    plan = {'object_poses': [], 'needs': [], 'lighting': None, 'cameras': [{
        'id': camera['id'], 'frame': camera['frame'], 'resolution': camera['resolution'],
        'pose': pose, 'K': camera['K']['value'], 'distortion': camera['distortion']['value'],
        'image_ids': [image['id']], 'evidence': ['pose landmarks only'],
    }]}
    apply_scene_plan(candidate, plan, scene_state='layout')
    updated = candidate.scene['cameras'][0]
    assert updated['pose'] == value(pose, 'estimated', ['pose landmarks only'])
    assert updated['K'] == camera['K']
    assert updated['distortion'] == camera['distortion']


def test_declared_mask_is_bound_to_the_observation_not_image_path():
    from real2sim_builder.validation import mask_matches_view

    mask={'observation':'one','image':'input/shared.png'}
    assert mask_matches_view(mask,{'id':'one','path':mask['image']})
    assert not mask_matches_view(mask,{'id':'two','path':mask['image']})
    assert mask_matches_view({'image':mask['image']},{'id':'two','path':mask['image']})


def test_partial_model_landmark_can_support_pose_but_not_calibration(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.observations import annotation_evidence,bind_landmarks
    from real2sim_builder.calibration.camera import point_world

    project=Project.create(tmp_path,'partial metric basis')
    scene=legacy_scene()
    obj=scene['objects'][1]
    size=obj['dimensions']['value']
    obj['dimensions']={**value(size,'estimated'),
                       'constraints':value([size[0],size[1],None],'measured',['length and width only'])}
    obj['object_asset']={'asset_id':'block'}
    project.save_scene(scene)
    rgb=tmp_path/'photo.png'
    Image.new('RGB',(160,120)).save(rgb)
    image=register_image(project,rgb,camera='side',camera_type='side',scene_state='layout')
    owner=Candidate.create(project,'draft')
    apply_scene_plan(owner,{'object_poses':[],'cameras':[],'needs':[]},scene_state='layout')
    row={'image_id':image['id'],'object_id':'block','uv_px':[70,57],'point_m':[.01,.01,0.],
         'sigma_px':3,'reason':'Visible corner on authored surface'}
    bind_landmarks(owner,[row],[image['id']])
    assert not annotation_evidence(project,owner.scene)['landmarks']
    point=annotation_evidence(project,owner.scene,include_partial_model=True)['landmarks'][0]
    assert point['geometry_basis']=='partially_measured_model'
    with pytest.raises(ValueError,match='cannot anchor metric calibration'):
        point_world(owner.scene,point)
    assert np.isfinite(point_world(owner.scene,point,allow_partial_model=True)).all()
