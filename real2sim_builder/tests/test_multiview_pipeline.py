"""Multiview identity and reconstruction contracts; data are synthetic."""
import copy
from pathlib import Path
import numpy as np
from PIL import Image
from real2sim_builder.files import sha,write,read
from real2sim_builder.project import Project,Candidate


def test_isaac_parent_leaves_control_consumption_to_worker(tmp_path,monkeypatch):
    import subprocess
    from real2sim_builder.isaac_render import run_job
    project=Project.create(tmp_path/'scenes','single control owner')
    monkeypatch.setattr(project,'checkpoint',lambda:(_ for _ in()).throw(AssertionError('Parent consumed worker control')))
    class Child:
        returncode=0
        def __init__(self,args,**kwargs):
            self.folder=Path(args[-1]);self.polls=0
            write(self.folder/'report.json',{'images':[]})
        def poll(self):
            self.polls+=1
            return None if self.polls==1 else 0
    monkeypatch.setattr(subprocess,'Popen',Child)
    assert run_job(project,{},tmp_path/'jobs',{},'compare')=={'images':[]}


def test_isaac_fast_exit_cannot_hide_worker_error(tmp_path,monkeypatch):
    import subprocess,pytest
    from real2sim_builder.isaac_render import run_job
    project=Project.create(tmp_path/'scenes','failed worker')
    class Child:
        returncode=0
        def __init__(self,args,**kwargs):write(Path(args[-1])/'error.json',{'error':'render failed','stopped':False})
        def poll(self):return 0
    monkeypatch.setattr(subprocess,'Popen',Child)
    with pytest.raises(RuntimeError,match='render failed'):
        run_job(project,{},tmp_path/'jobs',{},'compare')




def observations_fixture(tmp_path):
    images=[];segments=[];depth=[];extrinsics=[]
    for index,centers in enumerate(((30,70),(20,60),(25,65))):
        key='v'+str(index);images.append({'id':key,'camera':'phone','resolution':[100,80],'split':'train','path':key+'.png'})
        Image.new('RGB',(100,80),(index,0,0)).save(tmp_path/(key+'.png'))
        masks=[]
        for n,x in enumerate(centers):
            if index==2 and n==0:continue  # Left object occluded in one view.
            mask=np.zeros((80,100),np.uint8);mask[30:50,x-5:x+5]=255
            path=tmp_path/(key+'_'+str(n)+'.png');Image.fromarray(mask).save(path);masks.append({'path':str(path),'sha256':sha(path)})
        if index==1:masks.reverse()  # SAM ordering is not physical identity.
        segments.extend({'image_id':key,'object_id':name,'masks':copy.deepcopy(masks),'status':'AMBIGUOUS'}for name in('left','right'))
        depth.append(np.ones((80,100)))
        ext=np.eye(4);ext[0,3]=-(0,.1,.05)[index];extrinsics.append(ext)
    file=tmp_path/'depth.npz';np.savez(file,depth=depth,conf=np.ones_like(depth),extrinsics=extrinsics,
        intrinsics=np.repeat(np.array([[[100.,0,50],[0,100,40],[0,0,1]]]),3,axis=0),original_to_processed=np.repeat(np.eye(3)[None],3,axis=0))
    return {'images':images,'segments':segments,'depth_batches':[{'path':str(file),'image_ids':[i['id']for i in images],'metadata':{'sha256':sha(file)}}]}










def test_native_renderer_updates_camera_intrinsics_and_returns_optical_depth(tmp_path):
    from real2sim_builder.rendering import Renderer
    from test_builder_export import legacy_scene
    scene=legacy_scene();trial=copy.deepcopy(scene)
    trial['cameras'][0]['pose']['value'][0][3]+=.02
    trial['cameras'][0]['K']['value'][0][0]*=1.05
    trial['cameras'][0]['K']['value'][0][2]+=3
    with Renderer(scene,tmp_path,tmp_path/'initial')as r:
        r.update_scene(trial);rgb=r.rgb('side');mask=r.mask('side','block');depth=r.depth('side')
        assert depth.shape==mask.shape and np.isfinite(depth[mask]).all()and np.min(depth[mask])>0
    with Renderer(trial,tmp_path,tmp_path/'fresh')as r:
        np.testing.assert_array_equal(rgb,r.rgb('side'))
        np.testing.assert_allclose(depth,r.depth('side'),atol=1e-5)


def test_native_renderer_updates_appearance_and_lighting_like_fresh_export(tmp_path):
    from real2sim_builder.rendering import Renderer
    from real2sim_builder.scene import value
    from test_builder_export import legacy_scene
    scene=legacy_scene();scene['objects'][1]['material']={'roughness':value(.2),'metallic':value(.1)}
    trial=copy.deepcopy(scene);trial['objects'][1]['color']=value([.1,.6,.2])
    trial['objects'][1]['material']={'roughness':value(.8),'metallic':value(.6)}
    trial['lights']['ambient']=value([.12,.2,.17])
    with Renderer(scene,tmp_path,tmp_path/'initial')as renderer:
        before=renderer.rgb('side');renderer.update_scene(trial);after=renderer.rgb('side')
        assert np.mean(abs(after.astype(float)-before))>1
    with Renderer(trial,tmp_path,tmp_path/'fresh')as renderer:
        np.testing.assert_array_equal(after,renderer.rgb('side'))






def rendered_fixture(tmp_path):
    from test_builder_export import legacy_scene
    from real2sim_builder.rendering import Renderer
    from real2sim_builder.observations import register_image,register_views
    from real2sim_builder.scene import value,world_pose
    p=Project.create(tmp_path/'scenes','closed loop');truth=legacy_scene()
    second=copy.deepcopy(truth['cameras'][0]);second['id']='other';second['pose']['value'][1][3]*=-1
    # Look at the same workpiece from the other side.
    eye=np.array([.6,-.4,.5]);forward=-eye/np.linalg.norm(eye);right=np.cross(forward,[0,0,1]);right/=np.linalg.norm(right)
    pose=np.eye(4);pose[:3,:3]=np.column_stack([right,np.cross(forward,right),forward]);pose[:3,3]=eye
    second['pose']=value(pose.tolist(),'calibrated');truth['cameras'].append(second);p.save_scene(truth)
    with Renderer(truth,p.root,tmp_path/'truth')as renderer:
        for camera in ('side','other'):
            file=tmp_path/(camera+'.png');Image.fromarray(renderer.rgb(camera)).save(file)
            image=register_image(p,file,camera=camera,camera_type='side',scene_state='layout')
    c=Candidate.create(p,'fit');register_views(c,scene_state='layout');scene=c.scene
    scene['objects'][1]['pose']['provenance']='estimated';scene['objects'][1]['pose']['value'][0][3]+=.018
    return p,truth,scene










def test_shared_lens_intrinsics_follow_explicit_resize_crop_without_changing_base_camera(tmp_path):
    from real2sim_builder.cameras import camera_pixels
    from real2sim_builder.capture import observation_scene
    from real2sim_builder.scene import value
    from test_builder_export import legacy_scene
    scene=legacy_scene();camera=scene['cameras'][0];before=copy.deepcopy(camera)
    image={'id':'half','camera':'side','camera_type':'external','resolution':[80,60],'sha256':'x','scene_state_id':'layout'}
    matrix,_=camera_pixels(camera,image)
    np.testing.assert_allclose(matrix,np.diag([.5,.5,1]))
    scene['view_registrations']={'half':{'source_image_sha256':'x','scene_state_id':'layout','status':'REGISTERED_ESTIMATED',
        'T_world_camera':camera['pose']['value'],'calibration_evidence':['same lens resize'],'pixel_from_camera':matrix.tolist()}}
    posed=observation_scene(scene,image,tmp_path,complete=False)
    np.testing.assert_allclose(posed['cameras'][0]['K']['value'],matrix@np.asarray(before['K']['value']))
    assert posed['cameras'][0]['resolution']==[80,60]and scene['cameras'][0]==before
    crop={**image,'resolution':[70,50],'pixel_from_camera':[[.5,0,-5],[0,.5,-5],[0,0,1]]}
    np.testing.assert_allclose(camera_pixels(camera,crop)[0],crop['pixel_from_camera'])
    import pytest
    with pytest.raises(ValueError,match='crop'):camera_pixels(camera,{**image,'resolution':[70,50]})


def test_exif_rotation_shares_one_physical_lens_in_original_pixel_coordinates(tmp_path):
    from real2sim_builder.cameras import camera_pixels
    from test_builder_export import legacy_scene
    camera=legacy_scene()['cameras'][0];k=np.asarray(camera['K']['value']);k[0,0]=150;k[1,1]=170;k[0,2]=73;k[1,2]=51
    camera['K']['value']=k.tolist()
    image={'resolution':[120,160],'exif_orientation':6}
    affine,optical=camera_pixels(camera,image)
    upright=affine@k@optical.T
    np.testing.assert_allclose(upright,[[170,0,119-51],[0,150,73],[0,0,1]])
    points=np.array([[.1,.05,1],[.2,-.1,2]])
    before=points@k.T;before/=before[:,2:3]
    rotated=(points@optical.T)@upright.T;rotated/=rotated[:,2:3]
    np.testing.assert_allclose(rotated,before@affine.T)




def test_fixed_side_pose_is_shared_across_exif_rotated_observations(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.capture import observation_scene
    from real2sim_builder.observations import register_image, registered_images
    from test_builder_export import legacy_scene
    p=Project.create(tmp_path/'scenes','same physical side')
    scene=legacy_scene()
    cam=scene['cameras'][0]
    p.save_scene(scene)
    for orientation in (1,6):
        exif=Image.Exif()
        exif[274]=orientation
        path=tmp_path/f'side_{orientation}.jpg'
        Image.new('RGB',(160,120),(20*orientation,0,0)).save(path,exif=exif)
        register_image(p,path,camera='side',camera_type='side',scene_state='layout')
    c=Candidate.create(p,'camera')
    apply_scene_plan(c,{'object_poses':[],'cameras':[],'needs':[]},scene_state='layout')
    fitted=c.scene
    assert len(fitted['cameras'])==1
    np.testing.assert_allclose(fitted['cameras'][0]['pose']['value'],cam['pose']['value'])
    images,_,_=registered_images(p,scene=fitted)
    assert len(images)==2
    for image in images:
        binding=fitted['view_registrations'][image['id']]
        assert binding['T_world_camera'] is None
        posed=observation_scene(fitted,image,p.root)['cameras'][0]
        assert posed['resolution']==image['resolution']
        rot=np.asarray(binding['optical_from_camera'])
        np.testing.assert_allclose(np.asarray(posed['pose']['value'])[:3,:3]@rot,
                                   np.asarray(cam['pose']['value'])[:3,:3],atol=1e-8)


def test_passive_probe_rejects_final_penetration_even_with_zero_velocity(tmp_path,monkeypatch):
    import mujoco
    from real2sim_builder.validation import physics_probe
    from real2sim_builder.scene import value
    from test_builder_export import legacy_scene
    p=Project.create(tmp_path/'scenes','penetration check');scene=legacy_scene();scene['objects'][1]['physics']['mass_kg']=value(.03,'estimated')
    def jammed_step(model,data):
        data.qpos[2]=.027;data.qvel[:]=0
        mujoco.mj_forward(model,data)
    monkeypatch.setattr(mujoco,'mj_step',jammed_step)
    report=physics_probe(p,scene,p.root/'scratch/probe',steps=1)
    assert not report['mujoco']['settled']
    assert report['mujoco']['final_penetrations']and any('Final inter-object penetration'in r for r in report['needs'])


def test_sensor_images_join_registered_photo_views_without_merging_source_layout_ids(tmp_path):
    from real2sim_builder.observations import registered_images,register_image,source_record_digest
    from real2sim_builder.scene import camera_calibration_signature
    from PIL import Image
    project,truth,observed=rendered_fixture(tmp_path)
    path=tmp_path/'sensor.png';Image.new('RGB',(128,96),'blue').save(path)
    sensor=register_image(project,path,camera='sensor',camera_type='side',scene_state='capture')
    scene=observed;cam=__import__('copy').deepcopy(scene['cameras'][0]);cam['id']='sensor';scene['cameras'].append(cam)
    scene['view_registrations'][sensor['id']]={'source_image_sha256':sensor['sha256'],
        'image_record_sha256':source_record_digest(sensor),'camera_signature':camera_calibration_signature(scene,cam),
        'status':'REGISTERED_ESTIMATED','scene_state_id':'capture','use_for_joint_fitting':True}
    images,_,_=registered_images(project,scene=scene)
    assert sensor['id']in{i['id']for i in images}
    assert next(i for i in images if i['id']==sensor['id'])['scene_state_id']=='capture'




def test_registered_virtual_camera_renders_while_sensor_mount_remains_unknown(tmp_path):
    from real2sim_builder.scene import value
    from real2sim_builder.rendering import Renderer,render_scene
    from real2sim_builder.capture import observation_scene
    project,truth,observed=rendered_fixture(tmp_path)
    unknown=copy.deepcopy(observed['cameras'][0]);unknown.update(id='unresolved_sensor',pose=value(None))
    observed['cameras'].append(unknown)
    original=copy.deepcopy(observed)
    image=project.evidence['images'][0];posed=observation_scene(observed,image,project.root,complete=False)
    with Renderer(posed,project.root,tmp_path/'render')as renderer:
        assert renderer.rgb(image['camera']).shape==(*image['resolution'][::-1],3)
    assert observed==original and 'unresolved_sensor'not in{c['id']for c in render_scene(observed)['cameras']}
