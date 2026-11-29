"""Offline exercise of a new automatic export using the installed wrist rig."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from real2sim_builder import agent_workspace, automation
from real2sim_builder.cameras import mujoco_intrinsics, package_rectification, rectify_rgb
from real2sim_builder.candidate import Candidate
from real2sim_builder.evidence import load_robot_rig
from real2sim_builder.files import read, sha, write
from robot_learning_workbench.recipe import RecipeError, prepare_recipe, read_recipe, verify_prepared_inputs
from robot_learning_workbench.robot.calibration import EffectiveJointCalibration, GravityTorques, JOINTS, native_from_raw
from robot_learning_workbench.robot.capture import snapshot_state
from robot_learning_workbench.robot.configuration import create_leader, follower_observation
from robot_learning_workbench.robot.effective_profile import approve_device_profile, pipeline_joint_adapter, _gravity_identity
from robot_learning_workbench.robot.snapshots import SnapshotStore
from robot_learning_workbench.ui.operations import prepared
from test_export_registration import export_project
from test_precision_calibration import OLD, bound, device_profile_fixture


def test_agent_export_opens_real_sim_source_and_real_eval(tmp_path, monkeypatch):
    import time
    import mujoco
    from scene_contract.package import load_scene
    from robot_learning_workbench.engines.mujoco.model import ModelConfig, build_model
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.robot import live
    from robot_learning_workbench.robot.calibration import execution_urdf, mujoco_dynamics_urdf
    from robot_learning_workbench.robot.registration import bind_configuration
    from robot_learning_workbench.robot.scene_render import SceneView
    from robot_learning_workbench.ui.session_operations import real_sim_setup

    runs = Path(__file__).resolve().parents[2]/'workbench_runs'
    rig_path = runs/'robot_rigs/so101_wrist_cam/rig.yaml'
    if not rig_path.is_file():
        pytest.skip('This runtime integration uses the installed SO-101 Wrist Cam')
    rig = load_robot_rig(rig_path)
    nominal = rig_path.parent/rig['model']['path']
    source = rig_path.parent/rig['source_robot']
    workspace, project = export_project(tmp_path)
    device_folder = workspace/'devices/so-101-device'
    device_folder.mkdir(parents=True)
    inputs = {}
    for role, device_key, precision_key in (
        ('leader','leader_device_profile','leader_calibration_profile'),
        ('follower','device_profile','calibration_profile'),
    ):
        inputs[device_key] = device_profile_fixture(device_folder,role)
        spec = read(inputs[device_key])
        assert spec.get('calibration_id') is None
        spec.pop('usb_identity',None)
        profile=bound(role)[0]
        spec['sdk']['port']=profile['identity']['port']  # Use the pinned identity without probing USB.
        write(inputs[device_key],spec)
        profile_path = device_folder/(role+'-precision.json')
        write(profile_path,profile)
        inputs[precision_key] = str(profile_path)
    cameras = device_folder/'cameras.json'
    write(cameras,{'cameras':{name:{'index_or_path':index,'width':640,'height':480,'fps':30}
                              for index,name in enumerate(('side','wrist'),90)}})
    inputs.update(robot_model=str(source),source_robot_model=str(OLD),camera_config=str(cameras))
    configuration = device_folder/'capture.yaml'
    write(configuration,{'inputs':inputs,'execution':{'device_source':'hardware'}})
    bind_configuration(project.root,configuration,workspace)

    _, follower = bound('follower')
    mapping = follower.metadata()
    fit = tmp_path/'fit.json'
    EffectiveJointCalibration(offset_rad=(.04,0,0,0,0),sag_rad_per_nm=(0,-.04,-.1,0,0),
        urdf_sha256=sha(nominal),mapping_sha256=mapping['sha256']).save(fit)
    record_path = approve_device_profile(configuration,fit,nominal,profile_name='Fixture B-10')
    record = read(record_path)
    from real2sim_builder.export import write_wrist_camera_inertia
    probe=tmp_path/'gravity-only.urdf'
    assert write_wrist_camera_inertia(nominal,probe)
    execution_identity=_gravity_identity(GravityTorques(probe))
    record['gravity_revalidation']={'previous_identity':record['gravity_identity'],
        'execution_identity':execution_identity,'correction_torque_source':'previous_identity'}
    record['gravity_identity']=execution_identity
    write(record_path,record)

    stamp=1_000_000_000
    motors={n:entry['motor'] for n,entry in follower.profile['joints'].items()}
    raw={n:round(follower.profile['joints'][n]['anchor_raw']) for n in JOINTS}
    real={n:native_from_raw(raw[n],motors[n]) for n in JOINTS}
    interval={'start':{'monotonic_ns':stamp-1},'end':{'monotonic_ns':stamp}}
    history=[dict(timestamp_ns=stamp-i*100_000_000,native=real,raw=raw,feedback_interval=interval)
             for i in range(6,-1,-1)]
    packets={name:dict(sequence=1,read_start={'monotonic_ns':stamp-20_000_000},
                       read_end={'monotonic_ns':stamp-1_000_000}) for name in ('side','wrist')}
    snapshot=snapshot_state(SimpleNamespace(precision_mapper=follower,motor_specs=motors,
                            identity=follower.profile['identity']),history,packets,
                            {'stable':True,'window_start_ns':stamp-600_000_000,'window_end_ns':stamp})
    rgb=np.random.default_rng(22).integers(0,256,(480,640,3),dtype=np.uint8)
    store=SnapshotStore(project,session_id='native_fixture',model=source,mapping=mapping)
    capture=store.finish(store.prepare('native_sample',snapshot,{'real_side':rgb,'real_wrist':rgb},now_ns=stamp))
    assert capture['eligible_for_calibration']

    scene=project.scene
    scene['objects'][1]['physics']['mass_kg']['value']=.05
    scene['cameras'][1]['frame']='robot_link_camera_optical_frame'
    scene['cameras'][1]['pose']['value']=np.eye(4).tolist()
    for cam in scene['cameras']:
        cam['distortion']['value']=[-.16,.02,.003,-.002,0.]
    project.save_scene(scene)
    candidate=Candidate.create(project,'auto_001',pending_capture_selection=True)
    config={'robot_rig':{'path':str(rig_path),'sha256':sha(rig_path)}}
    context, needs=agent_workspace._setup(candidate,config,None,False)
    assert len(context['training_ids'])==2, (needs,context)
    scene, needs=agent_workspace.bind_observations(project,candidate.scene,context)
    assert not needs and len(scene['view_registrations'])==2
    assert agent_workspace.bind_device_joint_calibration(project,scene) is None
    draft=candidate.root/'workspace/validations/draft.json'
    write(draft,scene)
    agent_workspace._publish_draft(candidate,candidate.root/'workspace/draft.json',draft,scene,
                                  project.signature(candidate.scene),[])
    # Only the already-reviewed Agent submission is substituted.
    monkeypatch.setattr(agent_workspace,'run_workspace',lambda *_a,**_k:
        {'pipeline':'codex-workspace/1','status':'PARTIAL_DRAFT','saved_draft':True,'needs':[]})
    automatic=automation.reconstruct(project,candidate=candidate.name,config=config)
    assert automatic['export_status']=='REVIEW_PACKAGE_READY',automatic
    path=Path(automatic['review_package']['path'])/'scene.json'
    package=load_scene(path)
    readiness=automatic['review_package']['native_readiness']
    assert [readiness['mujoco'][mode] for mode in ('pose','physics')]==['READY','READY'],readiness
    assert readiness['isaac']['pose']==readiness['isaac']['physics']=='BLOCKED'
    assert set(package.calibration['records'])=={'follower_mapping'}
    assert sha(execution_urdf(package))==sha(nominal)
    dynamics=GravityTorques(mujoco_dynamics_urdf(package))
    assert _gravity_identity(dynamics)==execution_identity
    assert dynamics.model.body('wrist_camera_mount_link').mass.item()==pytest.approx(.06)
    setup=real_sim_setup(workspace,project.root,path,'mujoco')
    SceneView(path,'mujoco',setup['recipe']['inputs']['engine_config'],mapping)

    source_recipe=tmp_path/'source.yaml'
    write(source_recipe,dict(schema_version=1,stage='source',engine='mujoco',inputs={'scene':str(project.root)},
                            execution={'episodes':1},output={'directory':'new-source'}))
    plan=prepare_recipe(read_recipe(source_recipe))
    assert prepared(str(source_recipe),None)['state']=='runtime_ready'
    leader=create_leader(plan)
    assert leader.read_only and not leader.bus.is_connected and leader.profile['urdf_sha256']==sha(nominal)
    configuration_entry=plan.resolved_inputs['leader_calibration_profile']
    assert configuration_entry['files'][Path(inputs['leader_calibration_profile']).name]==sha(inputs['leader_calibration_profile'])
    adapter,_=pipeline_joint_adapter(plan)
    q=np.array(capture['q_measured'])
    np.testing.assert_allclose(adapter.sim_to_real(adapter.real_to_sim(q)),q,atol=1e-5,rtol=0)

    grids=package_rectification(package)
    model,binding=build_model(package,ModelConfig(initial_joint_rad=q.tolist(),active_object_ids=['block'],object_physics={}))
    data=mujoco.MjData(model)
    data.qpos[list(binding.q_indices)]=q
    mujoco.mj_step(model,data)
    assert data.time>0
    for name,grid in grids.items():
        np.testing.assert_allclose(model.cam_intrinsic[binding.camera_ids[name]],
                                   mujoco_intrinsics(grid['newCameraMatrix'],(640,480)),rtol=1e-7)

    policy_dir=tmp_path/'policy'
    policy_dir.mkdir()
    write(policy_dir/'config.json',{})
    eval_recipe=tmp_path/'eval.yaml'
    write(eval_recipe,dict(schema_version=1,stage='real_evaluation',
        inputs={'policy':str(policy_dir),'scene':str(path),
                **{key:inputs[key] for key in ('device_profile','calibration_profile','camera_config')}},
        execution={'episodes':1,'max_frames':1,'mode':'observe_only'},output={'directory':'eval-result'}))
    eval_plan=prepare_recipe(read_recipe(eval_recipe))
    assert eval_plan.resolved_inputs['device_observation_calibration']['value']=='follower_mapping'
    assert prepared(str(eval_recipe),None)['state']=='runtime_ready'
    with pytest.raises(ValueError,match='Expected one matching Follower'):
        follower_observation(package,{**bound('follower')[0],'urdf_sha256':'f'*64})
    ambiguous=replace(package,calibration={'records':{**package.calibration['records'],
        'duplicate':package.calibration['records']['follower_mapping']}})
    with pytest.raises(ValueError,match='Expected one matching Follower'):
        follower_observation(ambiguous,bound('follower')[0])

    # Supply RGB and encoder feedback without opening cameras or a serial port.
    def read_device():
        return real,{'end':{'monotonic_ns':time.monotonic_ns()}}
    def frame(_stamp=None):
        now=time.monotonic_ns()
        return {'rgb':rgb,'sequence':1,'read_start':{'monotonic_ns':now-1000},'read_end':{'monotonic_ns':now}}
    fake_device=SimpleNamespace(identity=follower.profile['identity'],precision_mapper=follower,
        motor_specs=motors,last_raw=raw,read=read_device,connect=lambda:None,close=lambda:None)
    fake_cameras={name:SimpleNamespace(start=lambda:None,close=lambda:None,metadata={},nearest=frame)
                  for name in ('side','wrist')}
    monkeypatch.setattr(live,'open_inputs',lambda _:(fake_device,fake_cameras))
    monkeypatch.setattr(live,'policy_bundle',lambda _:(SimpleNamespace(reset=lambda:None),None,None,{},{}))
    received=[]
    monkeypatch.setattr(policy,'observation_batch',lambda q,frames,**_:received.append(frames))
    monkeypatch.setattr(policy,'infer',lambda *_a,**_k:np.zeros((1,6)))
    monkeypatch.setattr(policy,'action_queue_depth',lambda _:0)
    result=live.run(eval_plan,events=lambda _:None,commands=lambda:())
    assert result.status=='completed'
    assert read(eval_plan.output_path/'hardware-report.json')['arm_commands']==0
    for name in ('side','wrist'):
        expected=rectify_rgb(rgb,grids[name],cached=True)
        assert not np.array_equal(rgb,expected)
        np.testing.assert_array_equal(received[0][name],expected)

    # A changed Leader axis and a post-Prepare Precision edit both fail closed.
    from robot_learning_workbench.robot.calibration import profile_for_observation_model
    changed=tmp_path/'changed-axis.urdf'
    import xml.etree.ElementTree as ET
    xml=ET.parse(nominal)
    axis=xml.find("joint[@name='shoulder_pan']/axis")
    axis.set('xyz',' '.join(str(-float(v)) for v in axis.get('xyz').split()))
    xml.write(changed)
    with pytest.raises(ValueError,match='axes, frames or topology'):
        profile_for_observation_model(bound('leader')[0],changed,OLD)
    leader_precision=Path(inputs['leader_calibration_profile'])
    leader_precision.write_bytes(leader_precision.read_bytes()+b' ')
    with pytest.raises(RecipeError,match='file bytes changed'):
        verify_prepared_inputs(plan)
