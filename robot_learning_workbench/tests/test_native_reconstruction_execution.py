"""New synthetic Builder packages through the real Native MuJoCo loader."""
import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from real2sim_builder.export import export_revision
from real2sim_builder.files import read, write
from robot_learning_workbench.robot.calibration import JOINTS, PrecisionMapper
from test_export_registration import export_project


def native_project(tmp_path):
    from real2sim_builder.evidence import import_robot
    from test_precision_calibration import bound
    workspace,project=export_project(tmp_path)
    _,mapper=bound('follower')
    profile=copy.deepcopy(mapper.profile)
    profile.pop('runtime_model_binding',None)
    model=project.root/'input/robot.urdf'
    mesh=project.root/'input/tetra.obj'
    mesh.write_text('v 0 0 0\nv .025 0 0\nv 0 .025 0\nv 0 0 .025\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n')
    links=['base','shoulder','upper_arm','forearm','wrist','gripper','jaw']
    text=['<robot name="synthetic">']
    for name in links:
        text.append('<link name="'+name+'"><inertial><mass value=".1"/><inertia ixx=".0001" ixy="0" ixz="0" iyy=".0001" iyz="0" izz=".0001"/></inertial><visual><geometry><mesh filename="tetra.obj"/></geometry></visual><collision><geometry><mesh filename="tetra.obj"/></geometry></collision></link>')
    for i,name in enumerate(JOINTS):
        lo,hi=profile['joints'][name]['limits']
        text.append(f'<joint name="{name}" type="revolute"><parent link="{links[i]}"/><child link="{links[i+1]}"/><origin xyz="0 0 .035"/><axis xyz="0 1 0"/><limit lower="{lo}" upper="{hi}" effort="10" velocity="2"/></joint>')
    text.append('<link name="tool0"/><joint name="tool_fixed" type="fixed"><parent link="gripper"/><child link="tool0"/><origin xyz="0 0 .02"/></joint>')
    text.append('<link name="camera_optical_frame"/><joint name="optical_fixed" type="fixed"><parent link="gripper"/><child link="camera_optical_frame"/></joint></robot>')
    model.write_text(''.join(text))
    profile['urdf_sha256']=hashlib.sha256(model.read_bytes()).hexdigest()
    mapping=PrecisionMapper(profile).metadata()
    import_robot(project,model,joints=dict.fromkeys(JOINTS,0.),base=np.eye(4).tolist())
    scene=project.scene
    scene['robot_model']['mapping']=mapping
    scene['objects'][1]['physics']['mass_kg']['value']=.05
    scene['objects'][1]['pose']['value'][0][3]=.25
    scene['cameras'][1]['frame']='robot_link_gripper'
    scene['cameras'][1]['pose']['value']=np.eye(4).tolist()
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    return workspace,project,mapping


def test_native_review_without_robot_reports_blocker_and_has_no_authored_fallback(tmp_path):
    _,project=export_project(tmp_path)
    package=project.root/'exports/native-review'
    export_revision(project,destination=package,allow_unvalidated=True)
    record=read(project.root/'project.yaml')['execution_packages'][0]
    assert record['engine_config']=={}
    assert record['execution_readiness']['mujoco']['status']=='BLOCKED'
    assert any('robot' in reason.lower() for reason in record['execution_readiness']['mujoco']['needs'])
    assert read(package/'provenance.json')['validation']['passed'] is False


def test_one_wrist_mount_fits_real_urdf_fk_at_distinct_synthetic_q(tmp_path):
    from PIL import Image
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.calibration.camera import project_point
    from real2sim_builder.calibration.geometry import fit_groups
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.capture import observation_scene
    from real2sim_builder.observations import register_image, registered_images

    _,project,mapping=native_project(tmp_path)
    scene=project.scene
    scene['cameras'][1]['pose']['provenance']='estimated'
    project.save_scene(scene)
    held_id=None
    for n,pitch in enumerate((-.12,.11,.17)):
        path=tmp_path/f'wrist{n}.png'
        Image.new('RGB',(640,480),(70+n,10,20)).save(path)
        q={'q_measured':[pitch,0,0,0,0,0],'joint_names':list(JOINTS),'joint_units':['rad']*6,
           'mapping_sha256':mapping['sha256'],'robot_model_sha256':scene['robot_model']['model_sha256'],
           'image_timestamp_ns':n*10**9,'joint_timestamp_ns':n*10**9}
        image=register_image(project,path,camera='wrist',camera_type='wrist',scene_state='layout',joint_record=q,
                             split='validation' if n==2 else 'train')
        if n==2:
            held_id=image['id']
    owner=Candidate.create(project,'fit')
    scene=owner.scene
    scene['reconstruction_state']={'id':'layout','alignment_validation_image_ids':[held_id]}
    owner.save(scene)
    apply_scene_plan(owner,{'object_poses':[],'cameras':[],'needs':[]},scene_state='layout')
    truth=owner.scene
    views,_,_=registered_images(project,scene=truth)
    points=[{'point_m':[x,y,z],'frame':'world'}
            for x in (-.05,.07) for y in (-.04,.06) for z in (.48,.63)]
    measurements={}
    for view in views:
        posed=observation_scene(truth,view,project.root)
        wrist=next(c for c in posed['cameras'] if c['id']=='wrist')
        measurements[view['id']]=[]
        for point in points:
            uv,depth=project_point(posed,wrist,point)
            assert depth>0
            measurements[view['id']].append({**point,'uv':uv.tolist(),'observation':view['id'],'camera':'wrist'})
    held=next(view for view in views if view['split']=='validation')
    train=[view['id'] for view in views if view['split']=='train']
    data=project.evidence
    data['landmarks']=[row for view in train for row in measurements[view]]
    project.write_evidence(data)
    seed=copy.deepcopy(truth)
    seed['cameras'][1]['pose']['value'][0][3]+=.021
    from real2sim_builder.scene import camera_calibration_signature
    for view in seed['view_registrations'].values():
        view['camera_signature']=camera_calibration_signature(seed,seed['cameras'][1])
    fitted,report=fit_groups(project,seed,['camera:wrist'],train)
    assert report['status']=='IMPROVED' and report['before_rmse_px']>5
    assert report['after_rmse_px']<1e-5
    posed=observation_scene(fitted,held,project.root)
    wrist=next(c for c in posed['cameras'] if c['id']=='wrist')
    for point in measurements[held['id']]:
        np.testing.assert_allclose(project_point(posed,wrist,point)[0],point['uv'],atol=1e-5)
    assert seed['cameras'][1]['pose']['value'][0][3]==.021


@pytest.mark.parametrize('distorted',[False,True])
def test_new_native_pose_preserves_q_camera_identity_and_invalidates_changed_assets(tmp_path,monkeypatch,distorted):
    from robot_learning_workbench.robot.scene_render import SceneView
    from robot_learning_workbench.robot.pose_render import create_pose_renderer
    from real2sim_builder import scene as scene_module
    _,project,mapping=native_project(tmp_path)
    if distorted:
        scene=project.scene;scene['cameras'][1]['distortion']['value']=[.12,0.,0.,0.,0.]
        project.save_scene(scene)
        write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    destination=project.root/'exports/native-pose'
    export_revision(project,destination=destination,allow_unvalidated=True,
        native_options={'initial_joint_rad':[0.]*6})
    record=read(project.root/'project.yaml')['execution_packages'][0]
    assert record['execution_readiness']['mujoco']['pose']=='READY'
    if distorted:
        assert record['execution_readiness']['mujoco']['physics']=='READY'
        from scene_contract.package import load_scene
        from robot_learning_workbench.engines.mujoco.model import build_model,ModelConfig
        from real2sim_builder.cameras import mujoco_intrinsics,package_rectification
        package=load_scene(destination/'scene.json')
        params=package_rectification(package)['wrist']
        model,binding=build_model(package,ModelConfig(initial_joint_rad=[0.]*6,active_object_ids=[],object_physics={}))
        np.testing.assert_allclose(model.cam_intrinsic[binding.camera_ids['wrist']],
                                   mujoco_intrinsics(params['newCameraMatrix'],(640,480)),rtol=1e-7)
    settings=project.root/record['engine_config']['mujoco']
    assert read(settings)['simulation_mode']=='pose'
    view=SceneView(destination/'scene.json','mujoco',settings,mapping)
    with create_pose_renderer(view,tmp_path/'render') as renderer:
        import mujoco
        authored = mujoco.MjModel.from_xml_path(str(destination / 'scene.xml'))
        assert authored.nlight == renderer.model.nlight
        for attr in ('ambient', 'diffuse', 'specular'):
            np.testing.assert_array_equal(getattr(authored.vis.headlight, attr), getattr(renderer.model.vis.headlight, attr))
        monkeypatch.setattr(scene_module,'sha',lambda *_:pytest.fail('Native frame performed full Builder asset hashing'))
        first=renderer.render([0.]*6)
        second=renderer.render([0.]*6)
        moved=renderer.render([.1,0,0,0,0,0])
        assert first['physics_steps']==0 and first['state_application']=='native_measured_joint_state'
        assert first['applied_sim_joint_rad']==[0.]*6
        for name in ('side','wrist'):
            assert np.array_equal(first['images'][name],second['images'][name])
            assert first['sim_cameras'][name]==second['sim_cameras'][name]
        assert moved['sim_cameras']['wrist']['T_world_optical']!=first['sim_cameras']['wrist']['T_world_optical']
        if distorted:
            from real2sim_builder.cameras import rectification_parameters, mujoco_intrinsics
            wrist = next(c for c in project.scene['cameras'] if c['id']=='wrist')
            params = rectification_parameters(wrist['K']['value'], wrist['distortion']['value'], wrist['resolution'])
            assert first['sim_cameras']['wrist']['K']==params['raw_K']
            assert first['sim_cameras']['wrist']['distortion']==params['raw_distortion']
            pair = renderer.render([0.]*6, rectified=True)
            assert pair['comparison_projection'] == {'wrist':params}
            assert pair['sim_cameras']['wrist']['K'] == params['newCameraMatrix']
            assert not any(pair['sim_cameras']['wrist']['distortion'])
            assert pair['sim_cameras']['wrist']['T_world_optical'] == first['sim_cameras']['wrist']['T_world_optical']
            cid = renderer.binding.camera_ids['wrist']
            np.testing.assert_allclose(renderer.model.cam_intrinsic[cid], mujoco_intrinsics(
                params['newCameraMatrix'], wrist['resolution']), rtol=1e-7, atol=1e-5)
            preview = renderer.render([0.]*6)
            assert np.array_equal(preview['images']['wrist'], first['images']['wrist'])
            assert preview['sim_cameras'] == first['sim_cameras']
        with pytest.raises(ValueError,match='limit'):
            renderer.render([100.]*6)
        with pytest.raises(ValueError,match='finite'):
            renderer.render([float('nan')]*6)
        (destination/view.package.scene['robot']['asset_path']).write_text('changed synthetic URDF')
        with pytest.raises(ValueError,match='[Hh]ash|[Ss]ize|integrity|mismatch'):
            renderer.render([0.]*6)


def test_new_native_physics_has_actual_steps_gravity_contacts_and_joint_error(tmp_path):
    from robot_learning_workbench.robot.scene_render import SceneView,create_renderer
    _,project,mapping=native_project(tmp_path)
    destination=project.root/'exports/native-physics'
    export_revision(project,destination=destination,allow_unvalidated=True,
        native_options={'initial_joint_rad':[0.]*6})
    record=read(project.root/'project.yaml')['execution_packages'][0]
    assert record['execution_readiness']['mujoco']['physics']=='READY'
    settings=project.root/record['engine_profiles']['mujoco']['physics']
    view=SceneView(destination/'scene.json','mujoco',settings,mapping)
    with create_renderer(view,tmp_path/'physics')as renderer:
        qi,_=renderer.binding.object_indices['block']
        renderer.data.qpos[qi+2]+=.08
        raised=float(renderer.data.qpos[qi+2])
        for _ in range(30):
            renderer.advance([0.]*6)
        assert float(renderer.data.time)>.5
        assert renderer.data.qpos[qi+2]<raised-.04 and renderer.data.ncon>0
        result=renderer.render([.1,0,0,0,0,0])
        assert result['state_application']=='native_physics_joint_target' and result['physics_steps']>0
        assert result['sim_target_joint_rad']==[.1,0,0,0,0,0]
        assert not np.allclose(result['applied_sim_joint_rad'],result['measured_q_rad'],atol=1e-6)
    assert read(destination/'scene.json')['validation']['physics']=='UNVALIDATED'


def test_exported_native_physics_settings_feed_existing_source_consumer(tmp_path):
    from types import SimpleNamespace
    from scene_contract.package import load_scene
    from robot_learning_workbench.engines.mujoco.source import resolved_model_config
    _,project,_=native_project(tmp_path);destination=project.root/'exports/source-native'
    export_revision(project,destination=destination,allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    record=read(project.root/'project.yaml')['execution_packages'][0]
    plan=SimpleNamespace(engine='mujoco',stage='source',effective_settings={'execution':{}},object_order=('block',),
        scene=load_scene(destination/'scene.json'),input_documents={})
    plan.input_documents['engine_config']=read(project.root/record['engine_profiles']['mujoco']['physics'])
    assert resolved_model_config(plan).active_object_ids==['block']
    plan.input_documents['engine_config']=read(project.root/record['engine_profiles']['mujoco']['pose'])
    with pytest.raises(ValueError,match='[Pp]ose|[Pp]hysics'):
        resolved_model_config(plan)


def test_workspace_physics_selectors_use_physics_profile_while_realsim_keeps_pose(tmp_path):
    from robot_learning_workbench.ui.pipeline_inputs import scenes
    from robot_learning_workbench.ui.session_operations import real_sim_setup
    from robot_learning_workbench.scene_preparation import source_inputs
    from robot_learning_workbench.robot.registration import bind_configuration
    from test_scene_selection_performance import _bind_synthetic_configuration
    workspace,project,_=native_project(tmp_path);destination=project.root/'exports/physics-selection'
    export_revision(project,destination=destination,allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    record=read(project.root/'project.yaml')['execution_packages'][0]
    config=_bind_synthetic_configuration(workspace,project)
    write(config.parent/'leader.json',{'role':'leader'})
    document=read(config);document['inputs']['leader_device_profile']='leader.json';write(config,document)
    bind_configuration(project.root,config,workspace)
    physics=(project.root/record['engine_profiles']['mujoco']['physics']).resolve()
    pose=(project.root/record['engine_profiles']['mujoco']['pose']).resolve()
    assert Path(scenes(workspace)['scenes'][0]['engine_config']['mujoco'])==physics
    assert Path(source_inputs(project.root,'mujoco')['inputs']['engine_config'])==physics
    assert Path(real_sim_setup(workspace,project.root,destination/'scene.json','mujoco')['recipe']['inputs']['engine_config'])==pose


def test_missing_physics_properties_never_select_pose_or_an_older_physics_revision(tmp_path):
    from robot_learning_workbench.scene_preparation import source_inputs
    from robot_learning_workbench.ui.pipeline_inputs import scenes
    _,project,_=native_project(tmp_path)
    export_revision(project,destination=project.root/'exports/ready',allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    scene=project.scene;scene['objects'][1]['physics']['mass_kg']['value']=None;project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    export_revision(project,destination=project.root/'exports/missing-mass',allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    rows=scenes(project.root.parent.parent)['scenes']
    assert rows[-1]['engine_config']=={}
    with pytest.raises(ValueError,match='mass'):
        source_inputs(project.root,'mujoco')


def test_registered_usda_asset_in_pose_and_physics(tmp_path):
    from real2sim_builder.object_assets import register_object_asset
    from test_object_assets import asset_fixture
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.object_assets import instance_operation
    from robot_learning_workbench.robot.scene_render import SceneView,create_renderer
    from robot_learning_workbench.robot.pose_render import create_pose_renderer
    _,project,mapping=native_project(tmp_path)
    asset=register_object_asset(project,asset_fixture(tmp_path/'usda'),asset_id='adaptive')
    candidate=Candidate.create(project,'adaptive')
    pose=np.eye(4);pose[:3,3]=[.12,0,.012]
    candidate.edit([instance_operation(project,asset['manifest'],'adaptive',pose=pose)])
    scene=candidate.scene
    added=next(o for o in scene['objects'] if o['id']=='adaptive')
    added['physics']=copy.deepcopy(scene['objects'][1]['physics'])
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    package=project.root/'exports/native-adaptive'
    export_revision(project,destination=package,allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    record=read(project.root/'project.yaml')['execution_packages'][0]
    for mode,renderer_cls in [('pose',create_pose_renderer),('physics',create_renderer)]:
        path=record['engine_profiles']['mujoco'][mode]
        view=SceneView(package/'scene.json','mujoco',project.root/path,mapping)
        with renderer_cls(view,tmp_path/mode) as renderer:
            result=renderer.render([0.]*6)
            assert set(result['images'])=={'side','wrist'}
            assert (result['physics_steps']>0)==(mode=='physics')


def test_native_effective_and_ik_modes_preserve_raw_q_and_camera_identity(tmp_path):
    from dataclasses import replace
    import time
    from types import SimpleNamespace
    from real2sim_builder.cameras import rectification_parameters
    from real2sim_builder.files import sha
    from real2sim_builder.scene import frame_world
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration, effective_scene_binding, execution_urdf
    from robot_learning_workbench.robot.pose_render import create_pose_renderer
    from robot_learning_workbench.robot.render_transport import RenderProcess
    from robot_learning_workbench.robot.scene_render import SceneView

    _,project,mapping = native_project(tmp_path)
    scene = project.scene
    side,wrist = scene['cameras'][:2]
    wrist['pose']['provenance'] = 'estimated'
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    destination = project.root/'exports/effective-test'
    export_revision(project,destination=destination,allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    record = read(project.root/'project.yaml')['execution_packages'][0]
    view = SceneView(destination/'scene.json','mujoco',project.root/record['engine_config']['mujoco'],mapping)
    grids = {c['id']:rectification_parameters(c['K']['value'],c['distortion']['value'],c['resolution'])
             for c in (side,wrist)}
    profile = EffectiveJointCalibration(
        offset_rad=(.015,.012,-.008,.006,.015), mount_translation_m=(.001,0.,-.002),
        urdf_sha256=sha(execution_urdf(view.package)), mapping_sha256=mapping['sha256'],
        scene_binding_sha256=effective_scene_binding(frame_world(scene,'robot_base'),side['pose']['value'],
                                                     wrist['pose']['value'],wrist['frame'],grids),
        review_ready=True)
    path = tmp_path/'effective.json'
    profile.save(path)
    q = [.08,.03,-.04,.05,.11,0.]
    results, ee = {}, {}
    for mode in ('effective_joint','ee_ik'):
        with create_pose_renderer(view,tmp_path/mode) as renderer:
            nominal = renderer.render(q)
            with pytest.raises(ValueError,match='changed'):
                renderer.configure_effective_sync(mode,path,'0'*64)
            renderer.configure_effective_sync(mode,path,sha(path))
            result = renderer.render(q,rectified=True)
            assert result['sync_mode']==mode and result['physics_steps']==0
            assert result['measured_q_rad']==q and result['effective_calibration_sha256']==sha(path)
            assert result['effective_joint_rad']==pytest.approx(profile.apply(q,np.zeros(6)))
            if mode=='effective_joint':
                assert result['applied_sim_joint_rad']==pytest.approx(result['effective_joint_rad'],abs=1e-6)
            assert result['applied_sim_joint_rad'][5]==q[5]
            assert result['sim_cameras']['side']==nominal['sim_cameras']['side']
            assert result['sim_cameras']['wrist']!=nominal['sim_cameras']['wrist']
            results[mode] = result
            ee[mode] = renderer.data.site_xpos[renderer.binding.eef_id].copy()
    np.testing.assert_allclose(results['effective_joint']['sim_cameras']['wrist']['T_world_optical'],
                               results['ee_ik']['sim_cameras']['wrist']['T_world_optical'],atol=.001)
    np.testing.assert_allclose(ee['effective_joint'],ee['ee_ik'],atol=.001)
    output = tmp_path/'worker'
    output.mkdir()
    plan = SimpleNamespace(engine='mujoco',output_path=output,scene_identity=view.scene_identity,
        effective_settings={'execution':{'sync_mode':'effective_joint'}},resolved_inputs={
            'scene':{'path':str(view.path)},
            'engine_config':{'path':str(view.settings_path),'files':{view.settings_path.name:view.settings_sha256}},
            'effective_calibration':{'path':str(path),'files':{path.name:sha(path)}},
        })
    worker = RenderProcess(plan,mapping)
    try:
        worker.capture({'id':'effective_pair','sample':{'q_measured':q}})
        deadline = time.monotonic()+20
        while (saved := worker.poll()) is None and time.monotonic()<deadline:
            time.sleep(.02)
        assert saved is not None
        assert saved['measured_q_rad']==q
        assert saved['effective_joint_rad']==pytest.approx(results['effective_joint']['effective_joint_rad'])
        assert saved['effective_calibration_sha256']==sha(path)
        assert saved['physics_steps']==0 and set(saved['files'])=={'side','wrist'}
    finally:
        worker.close()
    replace(profile,review_ready=False).save(path)
    with create_pose_renderer(view,tmp_path/'rejected') as renderer:
        with pytest.raises(ValueError,match='holdout'):
            renderer.configure_effective_sync('effective_joint',path,sha(path))
