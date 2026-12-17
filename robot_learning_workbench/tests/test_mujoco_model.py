"""Mujoco model contracts and regressions."""

import copy
import hashlib
import inspect
import json
import mujoco
import numpy as np
import pytest
import shutil
import subprocess
import threading
import time
import xml.etree.ElementTree as ET

from collections import Counter
from dataclasses import replace
from pathlib import Path
from real2sim_builder import agent_workspace, automation
from real2sim_builder.agent_workspace import (
    bind_device_joint_calibration,
    compile_scene,
    freeze_inputs,
)
from real2sim_builder.cameras import mujoco_intrinsics, package_rectification, rectify_rgb
from real2sim_builder.candidate import Candidate
from real2sim_builder.capture import observation_scene
from real2sim_builder.evidence import load_robot_rig
from real2sim_builder.export import export_revision
from real2sim_builder.files import read, sha, write
from real2sim_builder.project import empty, Project, value
from robot_learning_workbench.engines.mujoco import rendering
from robot_learning_workbench.recipe import (
    prepare_recipe,
    read_recipe,
    RecipeError,
    verify_prepared_inputs,
)
from robot_learning_workbench.robot.calibration import (
    EffectiveJointCalibration,
    GravityTorques,
    JOINTS,
    PrecisionMapper,
)
from robot_learning_workbench.robot.capture import snapshot_state
from robot_learning_workbench.robot.configuration import create_leader, follower_observation
from robot_learning_workbench.robot.effective_profile import (
    _gravity_identity,
    approve_device_profile,
    configuration_mapping,
    DeviceJointAdapter,
    load_device_profile,
    pipeline_joint_adapter,
)
from robot_learning_workbench.robot.registration import bind_configuration, bound_configuration
from robot_learning_workbench.robot.render_transport import RenderProcess
from robot_learning_workbench.robot.snapshots import SnapshotStore
from robot_learning_workbench.ui.operations import prepared
from robot_learning_workbench.ui.session_operations import execution_scenes, real_sim_setup
from scene_contract import package
from scene_contract.package import load_scene
from test_calibration_contract import bound, device_profile_fixture, OLD
from test_mujoco_workflows import marker_model
from types import SimpleNamespace


# Agent mujoco pipeline

@pytest.mark.parametrize('with_isaac', [False])
def test_agent_export_opens_real_sim_source_and_real_eval(tmp_path, monkeypatch, with_isaac):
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
    workspace, project = export_project(tmp_path)
    rig_root = workspace / 'robot_rigs' / 'test-rig'
    # The test authors its own Isaac companion and checks the nominal wrist inertia path.
    shutil.copytree(rig_path.parent, rig_root, ignore=shutil.ignore_patterns('isaac', 'fingertip_pads'))
    rig_path = rig_root / 'rig.yaml'
    project.info['robot_rig'] = {'path': '../../robot_rigs/test-rig/rig.yaml', 'sha256': sha(rig_path)}
    write(project.root / 'project.yaml', project.info)
    if with_isaac:
        from real2sim_builder.export import verify_native_closure, write_wrist_camera_inertia
        from real2sim_builder.exporters.isaac_robot import author_articulation
        companion = rig_root / 'isaac'
        companion.mkdir()
        nominal = rig_root / read(rig_path)['model']['path']
        # Limit the derived dynamics URDF's lifetime to fixture asset authoring.
        dynamics_model = rig_root / 'dynamics.urdf'
        assert write_wrist_camera_inertia(nominal, dynamics_model)
        asset = author_articulation(dynamics_model, companion / 'robot.usdc', nominal_sha=sha(nominal))
        dynamics_model.unlink()
        write(companion / 'binding.json', {'schema': 'real2sim.isaac-rig-binding/1', 'rig_sha256': sha(rig_path),
            'asset_path': asset.name, 'files': {str(p.relative_to(rig_root)): sha(p)
                                             for p in verify_native_closure(rig_root, asset)}})
    rig = load_robot_rig(rig_path)
    nominal = rig_path.parent/rig['model']['path']
    source = rig_path.parent/rig['source_robot']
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
    real=follower.raw_to_observation(raw)
    interval={'start':{'monotonic_ns':stamp-1},'end':{'monotonic_ns':stamp}}
    history=[dict(timestamp_ns=stamp-i*100_000_000,q_measured=list(real.values()),raw=raw,feedback_interval=interval)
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
    assert package.root == project.root / 'exports' / package.identity.revision
    original_manifest_sha = sha(package.root / 'manifest.json')
    readiness=automatic['review_package']['native_readiness']
    assert [readiness['mujoco'][mode] for mode in ('pose','physics')]==['READY','READY'],readiness
    expected_isaac = 'READY' if with_isaac else 'BLOCKED'
    assert readiness['isaac']['pose']==readiness['isaac']['physics']==expected_isaac, readiness
    assert set(package.calibration['records'])=={'follower_mapping','follower_command'}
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

    if with_isaac:
        from dataclasses import asdict
        from pxr import Usd, UsdPhysics
        from real2sim_builder.export import export_revision, verify_package
        from robot_learning_workbench.engines.isaac.env_cfg import execution_inputs

        usd = Usd.Stage.Open(str(package.root / 'scene.usda'))
        assert usd.GetPrimAtPath('/Scene/Robot/Joints/root_joint').HasAPI(UsdPhysics.ArticulationRootAPI)
        pose_recipe = tmp_path / 'isaac-pose.yaml'
        write(pose_recipe, real_sim_setup(workspace, project.root, path, 'isaaclab')['recipe'])
        expected_pose = prepare_recipe(read_recipe(pose_recipe))
        pose_settings = dict(read(Path(expected_pose.resolved_inputs['engine_config']['path'])))
        assert execution_inputs(package, pose_settings, projection_adapter=True)['profile']['cameras']['wrist']['parent'] == 'wrist_camera_mount_link'
        with pytest.raises(ValueError, match='Task Physics'):
            execution_inputs(package, pose_settings)
        isaac_source = read(source_recipe)
        isaac_source['engine'] = 'isaaclab'
        write(tmp_path / 'isaac-source.yaml', isaac_source)
        isaac_plan = prepare_recipe(read_recipe(tmp_path / 'isaac-source.yaml'))
        assert not create_leader(isaac_plan).bus.is_connected
        isaac_adapter, _ = pipeline_joint_adapter(isaac_plan)
        np.testing.assert_allclose(isaac_adapter.real_to_sim(q), adapter.real_to_sim(q), atol=1e-12, rtol=0)

        # Refit uses the source's packaged bytes even after the companion is removed.
        source_scene, revision, code, reason = automation.pair_source(project, [], source_identity=asdict(package.identity))
        assert code is None, reason
        refit = Candidate.create(project, 'refit_001', source_scene=source_scene, source_revision=revision)
        refit_scene = refit.scene
        refit_scene['view_registrations'] = scene['view_registrations']
        refit.save(refit_scene)
        write(refit.root / 'metrics.json', {'input_signature': project.signature(refit.scene), 'passed': False})
        native_options, required_files = automation.agent_export_inputs(project, refit.scene)
        (companion / 'binding.json').unlink()
        legacy = refit.root / 'exports/review'
        with pytest.raises(ValueError, match='frozen source geometry'):
            export_revision(project, destination=legacy, candidate=refit.name, allow_unvalidated=True,
                            isaac_robot_asset=asset)
        legacy_identity = export_revision(project, destination=legacy, candidate=refit.name,
                                          revision='legacy-refit', allow_unvalidated=True,
                                          native_options=native_options, required_files=required_files)
        pinned = read(source_recipe)
        pinned['inputs']['scene_revision'] = legacy_identity.revision
        pinned_recipe = tmp_path/'legacy-source.yaml'
        write(pinned_recipe, pinned)
        pinned_plan = prepare_recipe(read_recipe(pinned_recipe))
        assert pinned_plan.scene.identity == legacy_identity
        monkeypatch.setattr(agent_workspace, 'run_workspace', lambda *_a, **_k:
            {'status': 'DRAFT_READY', 'selected_checkpoint': 'fitting/checkpoint_001', 'needs': []})
        write(refit.root / 'metrics.json', {
            'input_signature': project.signature(refit.scene), 'passed': False, 'images': []})
        stem = 'refit_001-review-checkpoint_001'
        collision = project.root/'exports'/stem
        collision.mkdir()
        (collision/'sentinel').write_text('occupied')
        automatic_refit = automation.run_scene_agent(project, candidate=refit.name, config={}, refit_only=True)
        assert automatic_refit['export_status'] == 'REVIEW_PACKAGE_READY', automatic_refit
        out = Path(automatic_refit['review_package']['path'])
        assert out == project.root/'exports'/(stem+'-02')
        assert (collision/'sentinel').read_text() == 'occupied'
        again = automation.run_scene_agent(project, candidate=refit.name, config={}, refit_only=True)
        assert again['review_package']['identity'] == automatic_refit['review_package']['identity']
        republished = verify_package(out)
        inherited = republished.scene['robot']['bindings']['isaac']['asset_path']
        assert (out / inherited).is_file()
        assert Usd.Stage.Open(str(out / inherited)).GetDefaultPrim()
        assert prepare_recipe(read_recipe(pinned_recipe)).sha256 == pinned_plan.sha256
        verify_prepared_inputs(pinned_plan)
        assert prepare_recipe(read_recipe(source_recipe)).scene.identity == republished.identity
        pinned['inputs']['scene'] = str(legacy/'scene.json')
        write(pinned_recipe, pinned)
        assert prepare_recipe(read_recipe(pinned_recipe)).scene.identity == legacy_identity
        pinned['inputs']['scene'] = str(project.root)
        pinned['inputs']['scene_revision'] = ''
        write(pinned_recipe, pinned)
        assert prepare_recipe(read_recipe(pinned_recipe)).scene.identity == republished.identity
        pinned['inputs']['scene_revision'] = 'missing-revision'
        write(pinned_recipe, pinned)
        with pytest.raises(RecipeError, match='missing-revision'):
            prepare_recipe(read_recipe(pinned_recipe))
        from robot_learning_workbench.ui.session_operations import execution_scenes
        rows = execution_scenes(workspace)['scenes']
        assert {row['revision'] for row in rows if row['valid']} >= {
            legacy_identity.revision, republished.identity.revision}
        for folder, identity in ((legacy, legacy_identity), (out, republished.identity)):
            assert real_sim_setup(workspace, project.root, folder/'scene.json', 'isaaclab')['recipe']['inputs']['scene'] == str(folder/'scene.json')
            _, source_binding, code, reason = automation.pair_source(project, [], source_identity=asdict(identity))
            assert code is None, reason
            assert source_binding['path'] == str(folder.relative_to(project.root))
        assert sha(legacy/'manifest.json') == legacy_identity.manifest_sha256
        assert sha(package.root/'manifest.json') == original_manifest_sha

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
    execute = read(eval_recipe)
    execute['execution'].update(mode='execute', enable_motion=True)
    write(tmp_path/'execute.yaml', execute)
    execute_plan = prepare_recipe(read_recipe(tmp_path/'execute.yaml'))
    assert execute_plan.resolved_inputs['device_command_calibration']['value']=='follower_command'
    with pytest.raises(ValueError,match='역변환'):
        pipeline_joint_adapter(execute_plan,precision_mapper=follower)
    from robot_learning_workbench.robot.configuration import follower_command
    _, observer = follower_observation(package, bound('follower')[0])
    commands = package.calibration['records']
    ambiguous_commands = replace(package, calibration={'records': {**commands, 'duplicate': commands['follower_command']}})
    with pytest.raises(ValueError, match='one matching six-axis'):
        follower_command(ambiguous_commands, observer)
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


# Device effective calibration

P2_CAMERA = {
    'camera_source': 'memory:side', 'resolution': [640,480],
    'K': [[678.4583967113678,0,319.5],[0,678.4583967113678,239.5],[0,0,1]],
    'distortion': [.20032733099157438,0,0,0,0],
}

@pytest.mark.parametrize('with_side_optics', (False, True), ids=('joint-only', 'side-optics'))
def test_device_profile_flows_from_binding_to_candidate_export_and_worker(tmp_path, with_side_optics):
    from real2sim_builder.calibration.geometry import link_transforms
    from real2sim_builder.scene import local_path
    from robot_learning_workbench.run import _command

    _, project, mapping = native_project(tmp_path)
    workspace = project.workspace
    scene = project.scene
    scene['cameras'][1]['distortion']['value'] = [.12,0.,0.,0.,0.]
    if with_side_optics:
        side = next(camera for camera in scene['cameras'] if camera['id']=='side')
        for field in ('K', 'distortion', 'pose'):
            side[field]['provenance'] = 'estimated'
    urdf = local_path(project.root, scene['robot_model']['path'])
    device = workspace / 'devices/so-101-device'
    config = device / 'capture.yaml'
    write(device/'follower_precision.json', mapping['profile'])
    write(device/'sdk.json', {j:joint['motor']['calibration'] for j,joint in mapping['profile']['joints'].items()})
    write(device/'follower.json', {'role':'follower', 'calibration_path':str(device/'sdk.json')})
    write(device/'cameras.json', {'cameras':{'side':{'index_or_path':'memory:side','width':640,'height':480}}})
    write(config, {'inputs':{'calibration_profile':'follower_precision.json',
                             'robot_model':str(urdf), 'device_profile':'follower.json',
                             'camera_config':'cameras.json'},
                   'execution':{'device_source':'memory'}})
    bind_configuration(project.root, config, workspace)
    sag = (0.,)*5 if with_side_optics else (0.,-.06,-.03,0.,0.)
    fit = EffectiveJointCalibration(offset_rad=(.05,.03,0.,0.,0.), sag_rad_per_nm=sag,
                                    urdf_sha256=sha(urdf), mapping_sha256=mapping['sha256'],
                                    base_delta=(.001,0,0,0,0,0))
    fit_path = tmp_path/'fit.json'
    fit.save(fit_path)
    profile_name = 'P2' if with_side_optics else 'B-10'
    path = approve_device_profile(config, fit_path, urdf, profile_name=profile_name,
                                  side_camera=P2_CAMERA if with_side_optics else None)
    assert bound_configuration(project.root, workspace)==config
    assert load_device_profile(path)['profile']['base_delta']==[0.]*6
    phone_only = {}
    assert bind_device_joint_calibration(project, phone_only) is None
    assert phone_only['reconstruction_state']['device_joint_calibration'] == read(path)
    assert bind_device_joint_calibration(project, scene) is None
    if with_side_optics:
        from real2sim_builder.cameras import rectification_parameters
        side = next(camera for camera in scene['cameras'] if camera['id']=='side')
        assert side['K']['value'] == P2_CAMERA['K']
        expected_grid = rectification_parameters(P2_CAMERA['K'], P2_CAMERA['distortion'], [640,480])
        # First submission may introduce the Side camera after input freeze.
        seed = copy.deepcopy(scene)
        seed['cameras'] = [camera for camera in seed['cameras'] if camera['id']!='side']
        proposed = copy.deepcopy(scene)
        new_side = next(camera for camera in proposed['cameras'] if camera['id']=='side')
        for field in ('K', 'distortion'):
            new_side[field]['provenance'] = 'estimated'
        proposal = tmp_path/'submission.json'
        write(proposal, {'scene':proposed})
        compiled, _, _ = compile_scene(project,seed,proposal,{},None)
        assert next(camera for camera in compiled['cameras'] if camera['id']=='side') == side
    context = {'training_ids':[], 'comparison_ids':[], 'input_image_ids':[]}
    freeze_inputs(project, scene, context, tmp_path/'work', {})
    assert read(tmp_path/'work/inputs/effective_calibration.json') == read(path)
    measured = dict(zip(JOINTS, [.08,.03,-.04,.05,.11,0.]))
    names = scene['robot_model']['joint_names']
    sample = dict(session_id='capture', eligible=True, joint_names=names, q_measured=[measured[n] for n in names])
    original = copy.deepcopy(sample)
    adapter = DeviceJointAdapter(read(path), urdf, np.eye(4), mapping)
    q = list(measured.values())
    expected = adapter.apply(q)
    assert not np.array_equal(expected,q)
    posed = observation_scene(scene, sample, project.root, complete=False)
    for name, pose in link_transforms(urdf, dict(zip(JOINTS, expected))).items():
        np.testing.assert_allclose(posed['frames']['robot_link_'+name]['transform']['value'],pose)
    assert sample == original
    project.save_scene(scene)
    write(project.root/'working/validation/report.json', dict(passed=False,input_signature=project.signature()))
    package = project.root/'exports/device-calibration'
    export_revision(project, destination=package, allow_unvalidated=True, native_options={'initial_joint_rad':[0.]*6})
    assert read(package/path.name)==read(path)
    entry = next(f for f in read(package/'manifest.json')['files'] if f['path']==path.name)
    assert entry['sha256']==sha(package/path.name)
    setup = real_sim_setup(workspace, project.root, package/'scene.json', 'mujoco')
    assert setup['joint_correction']=={'available':True,'enabled':True,'name':profile_name}
    sealed = package/path.name
    assert setup['recipe']['inputs']['device_effective_calibration']==str(sealed)
    assert sha(sealed) == entry['sha256'] and read(sealed) == read(path)
    settings = Path(setup['recipe']['inputs']['engine_config'])
    registered = read(project.root/'project.yaml')['execution_packages'][0]
    plan = SimpleNamespace(engine='mujoco', output_path=tmp_path/'worker',
                           scene_identity={k:registered[k] for k in ('scene_id','revision','manifest_sha256')},
                           effective_settings={'execution':{}}, resolved_inputs={
                               'scene':{'path':str(package/'scene.json')},
                               'engine_config':{'path':str(settings),'files':{settings.name:sha(settings)}},
                               'device_effective_calibration':{'path':str(sealed),'files':{sealed.name:sha(sealed)}}})
    plan.output_path.mkdir()
    worker = RenderProcess(plan, mapping)

    def frame():
        worker.observe(q)
        old = worker.last_live
        deadline = time.monotonic()+20
        while worker.last_live is old:
            worker.poll()
            assert time.monotonic()<deadline
            time.sleep(.01)
        return worker.last_live

    try:
        enabled = frame()
        assert worker.ready['joint_correction']=={'available':True,'name':profile_name}
        np.testing.assert_allclose(enabled['applied_sim_joint_rad'],expected)
        command = _command({'kind':'sim_joint_correction','command_id':'off','payload':{'enabled':False}})
        worker.set_correction(command['payload']['enabled'])
        disabled = frame()
        assert disabled['applied_sim_joint_rad']==disabled['measured_q_rad']==enabled['measured_q_rad']==q
        assert enabled['sim_cameras']['side']==disabled['sim_cameras']['side']
        assert enabled['sim_cameras']['wrist']!=disabled['sim_cameras']['wrist']
        assert disabled['comparison_projection']==enabled['comparison_projection']
        if with_side_optics:
            assert enabled['comparison_projection']['side']==expected_grid
            assert enabled['sim_cameras']['side']['K']==expected_grid['newCameraMatrix']
            assert enabled['sim_cameras']['side']['distortion']==[0.]*5
            assert enabled['device_side_camera_profile_sha256']==disabled['device_side_camera_profile_sha256']==sha(sealed)
        assert 'effective_joint_rad' not in disabled and sample==original and list(measured.values())==q
    finally:
        worker.close()
    replacement = approve_device_profile(config, fit_path, urdf, profile_name='New approved profile')
    assert load_device_profile(replacement)['profile_name']=='New approved profile'
    # The old revision must keep its own P2 in all three consumers. The new
    # local approval belongs to the next export, not to this sealed Scene.
    reopened = real_sim_setup(workspace, project.root, package/'scene.json', 'mujoco')
    assert reopened['joint_correction']==setup['joint_correction']
    assert reopened['recipe']['inputs']['device_effective_calibration']==str(sealed)
    before = path.read_bytes()
    path.write_bytes(b'broken local profile')
    unchanged = real_sim_setup(workspace, project.root, package/'scene.json', 'mujoco')
    assert unchanged['recipe'] == reopened['recipe']
    assert unchanged['joint_correction'] == reopened['joint_correction']
    path.write_bytes(before)
    recipe = tmp_path/'paired.yaml'
    direct = copy.deepcopy(setup['recipe'])
    del direct['inputs']['device_effective_calibration']
    write(recipe, direct)
    prepared_plan = prepare_recipe(read_recipe(recipe))
    assert prepared_plan.resolved_inputs['device_effective_calibration']['path'] == str(sealed)
    direct['inputs']['device_effective_calibration'] = str(replacement)
    write(recipe, direct)
    with pytest.raises(RecipeError, match='명시한 Sim / Real 오차 보정과 Scene 보정본이 다릅니다'):
        prepare_recipe(read_recipe(recipe))
    assert read(package/path.name)['profile_name']==profile_name and replacement==path
    if with_side_optics:
        assert load_device_profile(replacement)['side_camera']==P2_CAMERA

def test_kinematics_only_profile_survives_inertial_change_but_rejects_limit_change(tmp_path):
    import xml.etree.ElementTree as ET
    from real2sim_builder.scene import local_path
    from robot_learning_workbench.robot.effective_profile import device_side_projection

    _, project, mapping = native_project(tmp_path)
    urdf = local_path(project.root, project.scene['robot_model']['path'])
    config = tmp_path/'device'/'capture.yaml'
    write(config.parent/'precision.json', mapping['profile'])
    settings = {'index_or_path':'memory:side','width':640,'height':480}
    write(config.parent/'cameras.json', {'cameras':{'side':settings}})
    write(config, {'inputs':{'calibration_profile':'precision.json','camera_config':'cameras.json','robot_model':str(urdf)}})
    profile = EffectiveJointCalibration(offset_rad=(.01,.02,.03,.04,.05), urdf_sha256=sha(urdf),
                                        mapping_sha256=configuration_mapping(config)['sha256'])
    source = tmp_path/'fit.json'
    profile.save(source)
    path = approve_device_profile(config, source, urdf, profile_name='P2', side_camera=P2_CAMERA)
    record = load_device_profile(path)
    assert device_side_projection(record, settings)['raw_K']==P2_CAMERA['K']
    with pytest.raises(ValueError, match='selected camera source'):
        device_side_projection(record, {**settings, 'index_or_path':'memory:other'})
    model = ET.parse(urdf)
    mass = model.find('link/inertial/mass')
    mass.set('value', str(float(mass.get('value'))+.01))
    changed = tmp_path/'inertial.urdf'
    model.write(changed)
    adapter = DeviceJointAdapter(record, changed, np.eye(4), mapping)
    q = np.array([.01,.02,.03,.04,.05,.1])
    np.testing.assert_array_equal(adapter.apply(q), q+np.r_[profile.offset_rad,0.])
    np.testing.assert_allclose(adapter.sim_to_real(adapter.apply(q)), q, atol=1e-12)
    assert q[5]==adapter.apply(q)[5]
    limit = model.find("joint[@name='wrist_flex']/limit")
    limit.set('upper', str(float(limit.get('upper'))-.01))
    model.write(changed)
    with pytest.raises(ValueError, match='kinematics or limits'):
        DeviceJointAdapter(record, changed, np.eye(4), mapping)

def test_device_correction_only_toggles_sim_and_preserves_saved_raw_q(tmp_path):
    from robot_learning_workbench.recipe import read_recipe, prepare_recipe
    from robot_learning_workbench.robot.calibration import execution_urdf
    from robot_learning_workbench.robot.real_sim import RealSimSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_mujoco_workflows import observation_recipe

    recipe, project, data = observation_recipe(tmp_path)
    initial = prepare_recipe(read_recipe(recipe))
    assert 'device_effective_calibration' not in initial.resolved_inputs
    configuration = tmp_path/'devices/so-101-device/capture.yaml'
    write(configuration, {'inputs':data['inputs']})
    mapping = configuration_mapping(configuration)
    urdf = execution_urdf(initial.scene)
    profile = EffectiveJointCalibration(offset_rad=(.03,.02,0.,0.,0.),
        urdf_sha256=sha(urdf), mapping_sha256=mapping['sha256'])
    source = tmp_path/'fit.json'
    profile.save(source)
    path = approve_device_profile(configuration, source, urdf, profile_name='B-10')
    data['inputs']['device_effective_calibration'] = str(path)
    write(recipe, data)
    plan = prepare_recipe(read_recipe(recipe))
    assert plan.resolved_inputs['device_effective_calibration']['path'] == str(path)
    devices, cameras, _ = construct(plan)
    plan.output_path.mkdir()

    def forbidden(*_args, **_kwargs):
        pytest.fail('Sim correction must never issue a Follower register write')

    devices['follower'].bus.write = devices['follower'].bus.sync_write = forbidden
    session = RealSimSession(plan, devices, cameras, events=lambda _:None)

    def wait_for(predicate):
        deadline = time.monotonic()+20
        while not predicate():
            session.observe()
            assert time.monotonic()<deadline
            time.sleep(.02)

    try:
        session.connect()
        wait_for(lambda:session.state=='OBSERVING')
        frame = session.renderer.last_live
        measured = frame['measured_q_rad']
        assert frame['sync_mode']=='effective_joint'
        np.testing.assert_allclose(frame['effective_joint_rad'], np.array(measured)+[.03,.02,0.,0.,0.,0.], atol=1e-10)
        assert frame['applied_sim_joint_rad']!=measured
        session.dispatch([{'kind':'session_snapshot','command_id':'corrected','payload':{}},
                          {'kind':'sim_joint_correction','command_id':'off','payload':{'enabled':False}}])
        wait_for(lambda:len(session.snapshots)==1)
        shot = Path(session.snapshots[0]['path'])
        pair = read(shot/'pair.json')
        assert pair['sync_mode']=='effective_joint'
        assert pair['measured_q_rad']==read(shot/'state.json')['q_measured']==measured
        assert read(shot/'state.json')['q_command'] is None
        wait_for(lambda:'effective_joint_rad' not in session.renderer.last_live)
        assert session.renderer.last_live['applied_sim_joint_rad']==measured
    finally:
        session.close()


# Export registration

def export_registration_export_project(tmp_path):
    workspace=tmp_path/'workspace';project=Project.create(workspace/'scenes','Export review')
    scene=empty('Export review')
    for name,role,size,z in(('table','support_surface',[1.,.8,.04],-.02),('block','manipulable_object',[.06]*3,.03)):
        pose=np.eye(4);pose[2,3]=z
        scene['objects'].append({'id':name,'role':role,'frame':'world','pose':value(pose.tolist(),'measured'),'dimensions':value(size,'measured'),
            'visual':{'type':'box'},'collision':{'type':'box'},'color':value([.5,.2,.1],'measured'),'physics':{'mass_kg':value(None),'friction':value(.1,'measured')}})
    pose=np.eye(4);pose[:3,:3]=[[1,0,0],[0,-1,0],[0,0,-1]];pose[2,3]=1
    for name in('side','wrist'):
        scene['cameras'].append({'id':name,'camera_type':name,'frame':'world','pose':value(pose.tolist(),'calibrated'),'K':value([[640.,0,320.],[0,640.,240.],[0,0,1]],'calibrated'),
            'resolution':[640,480],'distortion':value([0.]*5,'calibrated')})
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',{'passed':False,'input_signature':project.signature(),'scope':'synthetic unvalidated review'})
    return workspace,project

def test_successful_builder_exports_register_distinct_scene_revisions_without_launching(tmp_path,monkeypatch):
    workspace,project=export_registration_export_project(tmp_path)
    def no_launch(*args,**kwargs):raise AssertionError('Export/registration must not launch simulation or devices')
    monkeypatch.setattr(subprocess,'Popen',no_launch)
    identities=[]
    for revision in('review1','review2'):
        destination=project.root/'exports'/revision
        identities.append(export_revision(project,destination=destination,revision=revision,allow_unvalidated=True))
    records=read(project.root/'project.yaml').get('execution_packages',[])
    assert len(records)==2,'Successful Builder exports never reach the Real/Sim registry'
    for record,identity in zip(records,identities):
        assert (record['scene_id'],record['revision'],record['manifest_sha256'])==(identity.scene_id,identity.revision,identity.manifest_sha256)
        assert record['source_project_id']==project.info['id']
        assert record['engine_config']=={}
        assert record['execution_readiness']['mujoco']['pose']=='BLOCKED'
        assert any('robot' in r.lower()for r in record['execution_readiness']['mujoco']['needs'])
    scenes=execution_scenes(workspace)['scenes']
    assert {r['revision']for r in scenes}=={'review1','review2'}
    assert all(r['name']=='Export review'and r['project_id']==project.info['id']and r['scene_id']==identities[0].scene_id for r in scenes)
    assert all(r['engines']==[]and r['reason']for r in scenes)

def test_failed_builder_export_does_not_register_or_replace_previous_revision(tmp_path,monkeypatch):
    from real2sim_builder import export as exporter
    workspace,project=export_registration_export_project(tmp_path)
    export_revision(project,destination=project.root/'exports/good',allow_unvalidated=True)
    before=read(project.root/'project.yaml');package_before=(project.root/'exports/good/manifest.json').read_bytes()
    def fail(*args,**kwargs):raise OSError('controlled export failure')
    monkeypatch.setattr(exporter.usd,'export',fail)
    with pytest.raises(OSError,match='controlled export failure'):
        export_revision(project,destination=project.root/'exports/broken',allow_unvalidated=True)
    assert read(project.root/'project.yaml')==before and (project.root/'exports/good/manifest.json').read_bytes()==package_before
    assert not (project.root/'exports/broken').exists()

def test_changed_registered_manifest_is_not_a_normal_selectable_scene(tmp_path):
    workspace,project=export_registration_export_project(tmp_path);out=project.root/'exports/review'
    export_revision(project,destination=out,allow_unvalidated=True)
    assert execution_scenes(workspace)['scenes'],'Exported scene did not register'
    manifest=out/'manifest.json';manifest.write_text(manifest.read_text()+'\n')
    rows=execution_scenes(workspace)['scenes']
    assert not rows or all(r.get('valid')is False and r.get('reason')for r in rows),'Changed package still appears as a normal Scene'

def test_relocated_export_keeps_historical_locators_and_manifest_identity(tmp_path):
    from real2sim_builder.files import relocated_export_path, sha
    from real2sim_builder.project import Project
    from real2sim_builder.registration import register_export
    from real2sim_builder.scene import local_path
    from robot_learning_workbench.recipe import _resolve
    from types import SimpleNamespace

    workspace, project = export_registration_export_project(tmp_path)
    old = project.root/'scratch/agent/auto_001/exports/review'
    identity = export_revision(project, destination=old, revision='auto_001-review', allow_unvalidated=True)
    current = project.root/'exports'/identity.revision
    old.rename(current)
    info = read(project.root/'project.yaml')
    entry, = info['execution_packages']
    entry.update(previous_path=entry['path'], path=current.relative_to(project.root).as_posix())
    write(project.root/'project.yaml', info)
    assert not old.exists()
    assert relocated_export_path(old/'scene.json') == current/'scene.json'
    assert local_path(project.root, str((old/'scene.json').relative_to(project.root))) == current/'scene.json'
    assert _resolve(SimpleNamespace(base_dir=project.root), str(old/'scene.json')) == current/'scene.json'
    register_export(Project(project.root), current)
    row, = execution_scenes(workspace)['scenes']
    assert row['previous_scene'] == str(old/'scene.json')
    assert row['scene'] == str(current/'scene.json')
    assert sha(current/'manifest.json') == identity.manifest_sha256
    (current/'manifest.json').write_text('{}')
    with pytest.raises(ValueError, match='identity changed'):
        relocated_export_path(old/'scene.json')


# Mujoco appearance

def test_explicit_color_transfer_leaves_collision_geometry_and_alpha_unchanged():
    from robot_learning_workbench.engines.mujoco.model import apply_visual_gamma
    root = ET.fromstring('<mujoco><worldbody><geom name="paint" group="2" rgba=".04 .16 .64 .5" contype="0"/><geom name="collision" group="3" rgba="0 0 0 0" size=".012 .012 .012"/></worldbody></mujoco>')
    collision = ET.tostring(root.find('.//geom[@name="collision"]'))
    apply_visual_gamma(root, .5)
    np.testing.assert_allclose(np.fromstring(root.find('.//geom[@name="paint"]').get('rgba'), sep=' '), [.2,.4,.8,.5])
    assert ET.tostring(root.find('.//geom[@name="collision"]')) == collision

@pytest.mark.parametrize('gamma', [0, -1, float('nan'), float('inf'), True])
def test_invalid_visual_transfer_rejected(gamma):
    from robot_learning_workbench.engines.mujoco.model import apply_visual_gamma
    with pytest.raises(ValueError):
        apply_visual_gamma(ET.Element('mujoco'), gamma)

def test_native_pose_and_source_physics_share_revision_lighting(tmp_path):
    import mujoco
    from real2sim_builder.export import export_revision, verify_package
    from real2sim_builder.files import write
    from real2sim_builder.project import value
    from robot_learning_workbench.engines.mujoco.model import ModelConfig, build_model
    from robot_learning_workbench.engines.mujoco.rendering import camera_rgb
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    native_project = native_reconstruction_execution_native_project

    _, project, _ = native_project(tmp_path)
    scene = project.scene
    scene['lights']['ambient'] = value([.15, .2, .25], 'estimated')
    light_pose = np.eye(4)
    light_pose[:3, 3] = [.4, -.2, .8]
    scene['lights']['sources'] = [{'id': 'revision_key', 'type': 'sun',
         'pose': value(light_pose.tolist(), 'estimated'),
         'color': value([.8, .9, 1.], 'estimated'), 'energy': value(700., 'estimated'),
         'size': value(.05, 'estimated')}]
    scene['objects'][1]['spawn'] = 'recipe'
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',
          {'passed': False, 'input_signature': project.signature()})
    output = project.root/'exports/lighting'
    export_revision(project, destination=output, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    package = verify_package(output)
    cfg = ModelConfig((0.,)*6, (), {})
    pose, pose_binding = build_model(package, cfg, pose_only=True)
    source, source_binding = build_model(package, ModelConfig((0.,)*6, ('block',), {}))
    empty_source, empty_binding = build_model(package, cfg)
    assert {'block'} <= pose_binding.object_body_ids.keys()
    assert source_binding.dynamic_objects == ('block',)
    assert 'block' not in empty_binding.object_body_ids
    for model in (pose, source, empty_source):
        light = model.light('light_revision_key').id
        assert model.light_castshadow[light]
        np.testing.assert_allclose(model.light_diffuse[light], [.56, .63, .7])
        np.testing.assert_allclose(model.vis.headlight.ambient, [.15, .2, .25])

    def images(model, binding):
        data = mujoco.MjData(model)
        restore_episode(model, data, binding, None)
        with mujoco.Renderer(model, height=480, width=640) as renderer:
            return [camera_rgb(renderer, data, name).copy() for name in ('side', 'wrist')]

    for preview, observation in zip(images(pose, pose_binding), images(source, source_binding)):
        np.testing.assert_array_equal(preview, observation)


# Mujoco engine

ROOT=Path(__file__).resolve().parents[2]

PACKAGE=ROOT/'docs/evidence/simulation-engine/runspace/scene'

def test_robot_compiler_keeps_calibrated_model_and_installs_finger_parts():
    from robot_learning_workbench.engines.mujoco.model import robot_xml,JOINTS
    from scipy.spatial.transform import Rotation
    import mujoco
    from xml.etree import ElementTree as ET
    old=ROOT/'docs/evidence/b01/runspace/soarm101_lab'
    urdf=old/'outputs/real2sim/environments/scene2_builder/v8/assets/SO101/urdf/so101_sim.urdf'
    convex=json.loads((old/'assets/SO101/mujoco/finger_convex_parts.json').read_text())
    pads=json.loads((old/'assets/SO101/mujoco/usd_contact_pads.json').read_text())
    node,limits,hashes=robot_xml(urdf,np.eye(4),convex,pads)
    model=mujoco.MjModel.from_xml_string(ET.tostring(node,encoding='unicode'))
    assert model.njnt==6 and model.nu==6
    assert [model.joint(n).name for n in JOINTS]==list(JOINTS)
    assert len([i for i in range(model.ngeom) if '_collision_' in (model.geom(i).name or '') and '_part_' in model.geom(i).name])==sum(len(m['parts']) for m in convex['meshes'])
    assert model.geom('gripper_contact_pad').contype==2
    assert model.geom('jaw_contact_pad').contype==2
    assert not any('snapshot' in (model.body(i).name or '') for i in range(model.nbody))
    assert len(limits)==6 and len(hashes)>6

def config_from_evidence():
    from robot_learning_workbench.engines.mujoco.model import ModelConfig,JOINTS
    settings=json.loads((ROOT/'docs/evidence/simulation-engine/runtime-inputs.json').read_text())
    physics=json.loads((PACKAGE/settings['baseline_metadata']['compiled_physics']['asset_path']).read_text())['objects']
    return ModelConfig(initial_joint_rad=tuple(settings['initial_joint_rad'][n] for n in JOINTS),active_object_ids=tuple(settings['active_object_ids']),object_physics=physics)

def test_dynamic_scene_binds_articulation_objects_and_live_wrist_camera():
    import mujoco
    from robot_learning_workbench.engines.mujoco.model import build_model,JOINTS
    package=load_scene(PACKAGE/'scene.json');model,bindings=build_model(package,config_from_evidence());data=mujoco.MjData(model)
    assert model.nu==6 and len(bindings.joint_ids)==6 and bindings.dynamic_objects==('cube_red',)
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,'robot_base_0')==-1
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,'cube_blue')==-1
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,'cube_green')==-1
    assert len(bindings.finger_geom_ids)>3 and model.camera('wrist').bodyid==model.body('robot_gripper').id
    assert model.opt.timestep==1/300 and bindings.decimation==10
    assert all(model.actuator_trnid[aid,0]==jid for jid,aid in zip(bindings.joint_ids,bindings.actuator_ids))
    assert bindings.urdf_sha256==package.calibration['records']['residual']['execution_model_sha256']
    assert bindings.scene_identity==package.identity

@pytest.fixture
def engine():
    import mujoco
    from robot_learning_workbench.engines.mujoco.model import build_model
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    model,bindings=build_model(load_scene(PACKAGE/'scene.json'),config_from_evidence());data=mujoco.MjData(model)
    restore_episode(model,data,bindings,None)
    return model,data,bindings

def test_real_step_changes_state_and_full_snapshot_restores_exact_replay(engine):
    from robot_learning_workbench.engines.mujoco.state import snapshot,restore_episode,read_sample
    from robot_learning_workbench.engines.mujoco.control import step
    model,data,b=engine;initial=snapshot(model,data,b);before=data.qpos.copy()
    target=b.initial_joint_rad.copy();target[0]+=.1
    for _ in range(5):step(model,data,b,target)
    assert data.time==pytest.approx(5/30) and not np.array_equal(before,data.qpos)
    after=snapshot(model,data,b)
    restore_episode(model,data,b,initial)
    assert snapshot(model,data,b)['integration_state']==initial['integration_state']
    for _ in range(5):step(model,data,b,target)
    np.testing.assert_array_equal(snapshot(model,data,b)['integration_state'],after['integration_state'])
    sample=read_sample(model,data,b,phase='post_step',tick=4)
    assert sample['phase']=='post_step' and sample['tick']==4 and sample['joint_order']==tuple(b.initial_joint_rad.shape[0] and __import__('robot_learning_workbench.robot.calibration',fromlist=['JOINTS']).JOINTS)
    assert not np.shares_memory(sample['joint_positions'],data.qpos)

@pytest.mark.parametrize('field,value',[('model_sha256','0'*64),('mujoco_version','0'),('state_spec',0),('integration_state',[float('nan')])])
def test_incompatible_snapshot_rejected_without_changing_state(engine,field,value):
    from robot_learning_workbench.engines.mujoco.state import snapshot,restore_episode
    model,data,b=engine;before=snapshot(model,data,b);invalid=copy.deepcopy(before);invalid[field]=value
    with pytest.raises(ValueError):restore_episode(model,data,b,invalid)
    assert snapshot(model,data,b)==before

def test_actual_finger_and_table_contacts_and_invalid_reset_rollback(engine):
    import mujoco
    from robot_learning_workbench.engines.mujoco.state import snapshot,reset_object_poses,finger_contacts
    model,data,b=engine;before=snapshot(model,data,b)
    pose=np.eye(4);pose[:3,3]=data.geom_xpos[model.geom('gripper_contact_pad').id]
    with pytest.raises(ValueError,match='penetrat'):reset_object_poses(model,data,b,[('cube_red',pose)])
    assert snapshot(model,data,b)==before
    q,v=b.object_indices['cube_red'];data.qpos[q:q+3]=pose[:3,3];mujoco.mj_forward(model,data)
    assert finger_contacts(model,data,b,'cube_red')[0]
    assert any(c.dist<0 for c in data.contact)
    force=np.empty(6)
    for _ in range(2):mujoco.mj_step(model,data)
    for i,c in enumerate(data.contact):
        mujoco.mj_contactForce(model,data,i,force)
        assert np.isfinite(force).all()

def test_camera_pose_is_live_and_rgb_uses_real_renderer(engine):
    import mujoco
    from robot_learning_workbench.engines.mujoco.state import camera_pose
    from robot_learning_workbench.engines.mujoco.control import step
    model,data,b=engine;first=camera_pose(model,data,b,'wrist');target=b.initial_joint_rad.copy();target[0]+=.1
    for _ in range(3):step(model,data,b,target)
    assert not np.array_equal(first,camera_pose(model,data,b,'wrist'))
    with mujoco.Renderer(model,height=120,width=160) as renderer:
        renderer.update_scene(data,camera='side');image=renderer.render()
        assert image.shape==(120,160,3) and image.dtype==np.uint8 and image.std()>0

def test_canonical_b01_initial_pose_velocities_and_static_identity_restore(engine):
    import h5py
    from robot_learning_workbench.engines.mujoco.state import snapshot,restore_episode,read_sample
    def arrays(group):return {key:arrays(value) if hasattr(value,'keys') else value[()] for key,value in group.items()}
    with h5py.File(ROOT/'docs/evidence/b01/runs/source_mujoco_A/data/dataset.hdf5') as f:initial=arrays(f['data/demo_0/initial_state'])
    model,data,b=engine;restore_episode(model,data,b,initial)
    sample=read_sample(model,data,b,phase='pre_step',tick=0,object_id='cube_red')
    np.testing.assert_array_equal(sample['joint_positions'],initial['articulation']['robot']['joint_position'][0])
    np.testing.assert_allclose(sample['object_poses']['cube_red'][:3,3],initial['rigid_object']['cube_red']['root_pose'][0,:3],rtol=0,atol=1e-12)
    before=snapshot(model,data,b);invalid=copy.deepcopy(initial);invalid['rigid_object']['cup_a']['root_pose'][0,0]+=1.
    with pytest.raises(ValueError,match='static'):restore_episode(model,data,b,invalid)
    assert snapshot(model,data,b)==before

@pytest.mark.parametrize('target',[[True]*6,[0]*5,[float('nan')]*6,[complex(1,2)]*6,{'shoulder_pan':0.}])
def test_invalid_command_never_changes_controller_or_physics(engine,target):
    from robot_learning_workbench.engines.mujoco.state import snapshot
    from robot_learning_workbench.engines.mujoco.control import step
    model,data,b=engine;before=snapshot(model,data,b)
    with pytest.raises(ValueError):step(model,data,b,target)
    assert snapshot(model,data,b)==before

@pytest.mark.parametrize('changes',[{'initial_joint_rad':(True,)*6},{'decimation':True},{'physics_timestep_s':float('nan')},{'active_object_ids':('no_such_object',)},{'active_object_ids':('cube_red','cube_red')}])
def test_bad_model_config_is_rejected_before_compilation(changes):
    from dataclasses import replace
    from robot_learning_workbench.engines.mujoco.model import build_model
    with pytest.raises(ValueError):build_model(load_scene(PACKAGE/'scene.json'),replace(config_from_evidence(),**changes))

def test_moved_package_preserves_model_snapshot_and_replay(tmp_path):
    import shutil,mujoco
    from robot_learning_workbench.engines.mujoco.model import build_model
    from robot_learning_workbench.engines.mujoco.state import snapshot,restore_episode
    from robot_learning_workbench.engines.mujoco.control import step
    original=tmp_path/'original';shutil.copytree(PACKAGE,original)
    p=load_scene(original/'scene.json');cfg=config_from_evidence();model,b=build_model(p,cfg);data=mujoco.MjData(model);restore_episode(model,data,b,None)
    step(model,data,b,b.initial_joint_rad);saved=snapshot(model,data,b)
    moved=tmp_path/'moved';original.rename(moved);new_model,new_b=build_model(load_scene(moved/'scene.json'),cfg);new_data=mujoco.MjData(new_model)
    assert new_b.model_sha256==b.model_sha256
    restore_episode(new_model,new_data,new_b,saved)
    for _ in range(3):step(model,data,b,b.initial_joint_rad);step(new_model,new_data,new_b,new_b.initial_joint_rad)
    np.testing.assert_array_equal(data.qpos,new_data.qpos)
    np.testing.assert_array_equal(data.qvel,new_data.qvel)

def test_task_sample_phase_and_target_are_not_invented(engine):
    from robot_learning_workbench.engines.mujoco.state import read_sample
    m,d,b=engine
    for kwargs in ({'phase':'now','tick':0},{'phase':'post_step','tick':True},{'phase':'pre_step','tick':0,'object_id':'cube_blue'}):
        with pytest.raises(ValueError):read_sample(m,d,b,**kwargs)
    plain=read_sample(m,d,b,'pre_step',0)
    assert 'contacts' not in plain and 'grasp_inputs' not in plain

def test_explicit_source_object_selection_preserves_fixed_target_semantics():
    import mujoco
    from dataclasses import replace
    from robot_learning_workbench.engines.mujoco.model import build_model
    cfg=replace(config_from_evidence(),object_ids=('cube_red','cup_a'))
    model,b=build_model(load_scene(PACKAGE/'scene.json'),cfg)
    assert 'cup_a' in b.object_body_ids and 'cup_b' not in b.object_body_ids
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_GEOM,'builder_cup_b_red_print_visual_0')==-1
    assert model.body('cup_a').jntnum==0
    with pytest.raises(ValueError):build_model(load_scene(PACKAGE/'scene.json'),replace(cfg,object_ids=('cup_a',)))

def test_canonical_restore_validates_static_pose_before_first_forward(engine):
    import h5py,mujoco
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    def arrays(group):return {key:arrays(value) if hasattr(value,'keys') else value[()] for key,value in group.items()}
    with h5py.File(ROOT/'docs/evidence/b01/runs/source_mujoco_A/data/dataset.hdf5') as f:initial=arrays(f['data/demo_0/initial_state'])
    model,_,b=engine;fresh=mujoco.MjData(model)
    restore_episode(model,fresh,b,initial)
    assert np.linalg.norm(fresh.xpos[b.object_body_ids['cup_a']])>0


# Mujoco renderer reuse

def test_workers_reuse_renderers_and_close_on_the_creating_thread(monkeypatch):
    model, _, binding = marker_model()
    states = [mujoco.MjData(model) for _ in range(2)]
    for index, data in enumerate(states):
        data.qpos[binding.q_indices[0]] = index * 0.2
        mujoco.mj_forward(model, data)
    native = mujoco.Renderer
    with native(model, height=binding.height, width=binding.width) as fresh:
        expected = [[rendering.camera_rgb(fresh, data, camera) for camera in ('side', 'wrist')]
                    for data in states]

    created, closed = [], []
    class CountedRenderer(native):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.thread_id = threading.get_ident()
            created.append(self.thread_id)

        def close(self):
            if self._gl_context is not None:
                assert self.thread_id == threading.get_ident()
                closed.append(self.thread_id)
            super().close()

    monkeypatch.setattr(mujoco, 'Renderer', CountedRenderer)

    def capture(data, *, renderer_slot):
        renderer = renderer_slot.get()
        assert renderer.thread_id == threading.get_ident()
        return [rendering.camera_rgb(renderer, data, camera) for camera in ('side', 'wrist')]

    with pytest.raises(ValueError, match='attempt failed'):
        with rendering.render_workers(model, binding, 2, 'test-render') as submit:
            for _ in range(3):
                pending = [submit(index, capture, state) for index, state in enumerate(states)]
                for i, result in enumerate(pending):
                    for rgb, reference in zip(result.result(), expected[i], strict=True):
                        np.testing.assert_array_equal(rgb, reference)
            raise ValueError('attempt failed')

    assert len(created) == 2 and len(set(created)) == 2
    assert sorted(closed) == sorted(created)

def test_source_target_fk_uses_only_kinematics(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from robot_learning_workbench.engines.mujoco.source import collect_episode

    model, data, binding = marker_model()
    requested = np.array([0.12, -0.25, 0.4, 0.02, -0.1, 0.3])
    reference = mujoco.MjData(model)
    reference.qpos[:] = requested
    mujoco.mj_forward(model, reference)
    poses = []
    kinematics = mujoco.mj_kinematics

    def observe(model, fk):
        assert fk is not data
        kinematics(model, fk)
        poses.append((fk.site_xpos.copy(), fk.site_xmat.copy()))

    monkeypatch.setattr(mujoco, 'mj_kinematics', observe)
    _, _, _, status = collect_episode(
        model, data, binding, SimpleNamespace(folder=tmp_path/'episode'),
        episode_id='first', frames=2, read_target=lambda: requested, events=lambda _: None, commands=lambda: ())
    assert status == 'completed' and len(poses) == 2
    for position, rotation in poses:
        np.testing.assert_array_equal(position, reference.site_xpos)
        np.testing.assert_array_equal(rotation, reference.site_xmat)


# Native only execution

def test_direct_export_always_publishes_native_profiles_and_keeps_scene_source(tmp_path):
    _, project, _ = native_project(tmp_path)
    destination = project.root / 'exports/direct-native'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    record = read(project.root / 'project.yaml')['execution_packages'][-1]
    assert set(record['engine_profiles']['mujoco']) == {'pose', 'physics'}
    assert record['engine_config']['mujoco'] == record['engine_profiles']['mujoco']['pose']
    assert read(destination / 'authored_scene.json')['robot_model']['model_sha256']
    assert not (project.root / 'configuration/export-authored-preview.json').exists()
    assert 'execution_mode' not in inspect.signature(export_revision).parameters
    assert 'engine_config' not in inspect.signature(export_revision).parameters

def test_action_trace_steps_articulated_native_model_without_replaying_measured_q(tmp_path):
    from dataclasses import asdict
    from real2sim_builder.export import verify_package
    from robot_learning_workbench.engines.mujoco.annotation import replay_action_trace
    from robot_learning_workbench.engines.mujoco.model import JOINTS
    _, project, _ = native_project(tmp_path)
    path = project.root/'exports'/'actions'
    export_revision(project,destination=path,allow_unvalidated=True,
                    native_options={'initial_joint_rad':[0.]*6})
    package=verify_package(path)
    settings=read(path/'execution_profiles.json')['mujoco']['physics']
    track={'scene_identity':asdict(package.identity),
           'robot_model_sha256':package.scene['robot']['source_model_sha256'],
           'joint_order':list(JOINTS),'initial_q_rad':[0.]*6,'provenance':'fixture',
           'samples':[{'time_s':n/30,'target_rad':[.08,0,0,0,0,0],'q_measured_after_rad':[0.]*6}
                      for n in range(6)]}
    result=replay_action_trace(package,settings,track)
    assert result['physics_steps']>len(track['samples'])
    assert result['records'][-1]['q_sim_rad'][0]>0
    assert result['records'][-1]['robot_q_error_rad']>0
    assert result['physical_verified'] is False
    held=replay_action_trace(package,settings,track,control_case='held_initial_targets')
    assert held['records'][-1]['target_rad']==[0.]*6
    assert held['records'][-1]['q_sim_rad'][0] < result['records'][-1]['q_sim_rad'][0]
    track['samples'][1]['time_s']=.01
    with pytest.raises(ValueError,match='clock'):
        replay_action_trace(package,settings,track)

def test_direct_export_without_robot_has_specific_blockers_and_no_executable_settings(tmp_path):
    _, project = export_project(tmp_path)
    destination = project.root / 'exports/incomplete-native'
    export_revision(project, destination=destination, allow_unvalidated=True)
    record = read(project.root / 'project.yaml')['execution_packages'][-1]
    assert record['engine_config'] == {}
    assert record['engine_profiles'] == {'mujoco': {}, 'isaac': {}}
    assert all(row['pose'] == row['physics'] == 'BLOCKED'
               and any('robot' in reason.lower() for reason in row['needs'])
               for row in record['execution_readiness'].values())

def test_scene_view_rejects_authored_settings_instead_of_loading_another_renderer(tmp_path):
    from robot_learning_workbench.robot.scene_render import SceneView
    _, project, mapping = native_project(tmp_path)
    destination = project.root / 'exports/native'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    settings = project.root / 'configuration/removed-preview.json'
    write(settings, {'render_type': 'authored'})
    with pytest.raises(ValueError, match='Native|native'):
        SceneView(destination / 'scene.json', 'mujoco', settings, mapping)

def test_old_registration_is_not_offered_as_an_executable_scene(tmp_path):
    from robot_learning_workbench.ui.session_operations import execution_scenes, real_sim_setup
    from robot_learning_workbench.ui.pipeline_inputs import scenes
    from robot_learning_workbench.scene_preparation import source_inputs
    workspace, project, _ = native_project(tmp_path)
    destination = project.root / 'exports/native'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    info = read(project.root / 'project.yaml')
    info['execution_packages'][-1].pop('engine_profiles')
    info['execution_packages'][-1].pop('execution_readiness')
    write(project.root / 'project.yaml', info)
    assert execution_scenes(workspace)['scenes'][0]['engines'] == []
    assert scenes(workspace)['scenes'][0]['engine_config'] == {}
    with pytest.raises(ValueError, match='Native'):
        real_sim_setup(workspace, project.root, destination / 'scene.json', 'mujoco')
    with pytest.raises(ValueError, match='Native'):
        source_inputs(project.root, 'mujoco')

@pytest.mark.parametrize('missing,reason', [
    ('mapping', 'Mapping'), ('initial_q', 'initial_joint_rad'),
    ('wrist_mount', 'mount'), ('sensor_resolution', '640'),
    ('robot_collision', 'Collision'), ('robot_inertial', 'inertial')])
def test_incomplete_native_inputs_are_blocked_with_a_specific_reason(tmp_path, missing, reason):
    import hashlib
    from robot_learning_workbench.robot.calibration import PrecisionMapper
    _, project, mapping = native_project(tmp_path)
    scene = project.scene
    options = {'initial_joint_rad': [0.] * 6}
    if missing == 'mapping':
        scene['robot_model'].pop('mapping')
    elif missing == 'initial_q':
        options = {}
    elif missing == 'wrist_mount':
        scene['cameras'][1]['frame'] = 'world'
    elif missing == 'sensor_resolution':
        scene['cameras'][1]['resolution'] = [320, 240]
    else:
        model = project.root / scene['robot_model']['path']
        if missing == 'robot_collision':
            model.write_text(model.read_text().replace('<collision><geometry><mesh filename="tetra.obj"/></geometry></collision>', ''))
        else:
            import xml.etree.ElementTree as ET
            tree = ET.parse(model)
            for link in tree.findall('link'):
                if link.find('inertial') is not None:link.remove(link.find('inertial'))
            tree.write(model, encoding='unicode')
        digest = hashlib.sha256(model.read_bytes()).hexdigest()
        scene['robot_model']['model_sha256'] = digest
        mapping['profile']['urdf_sha256'] = digest
        scene['robot_model']['mapping'] = PrecisionMapper(mapping['profile']).metadata()
    project.save_scene(scene)
    write(project.root / 'working/validation/report.json', dict(passed=False, input_signature=project.signature()))
    export_revision(project, destination=project.root / 'exports/blocked', allow_unvalidated=True,
                    native_options=options)
    record = read(project.root / 'project.yaml')['execution_packages'][-1]
    assert record['engine_config'] == {}
    rows = [record['execution_readiness']['mujoco']] if missing == 'robot_inertial' else record['execution_readiness'].values()
    assert all(any(reason.lower() in need.lower() for need in row['needs']) for row in rows)

def test_registered_native_pose_flows_through_recipe_and_actual_render_child(tmp_path):
    import time
    from robot_learning_workbench.recipe import read_recipe, prepare_recipe
    from robot_learning_workbench.robot.render_transport import RenderProcess
    from robot_learning_workbench.ui.session_operations import real_sim_setup
    workspace, project, mapping = native_project(tmp_path)
    destination = project.root / 'exports/capture-native'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    _bind_synthetic_configuration(workspace, project)
    data = real_sim_setup(workspace, project.root, destination / 'scene.json', 'mujoco')['recipe']
    data['output']['directory'] = str(tmp_path / 'paired')
    path = tmp_path / 'paired.yaml'; write(path, data)
    plan = prepare_recipe(read_recipe(path)); plan.output_path.mkdir()
    assert 'authored_render.py' not in {Path(p).name for p in plan.effective_settings['code_files']}
    process = RenderProcess(plan, mapping)
    try:
        deadline = time.monotonic() + 15
        process.observe([0.] * 6)
        while process.last_live is None:
            process.poll(); time.sleep(.01); assert time.monotonic() < deadline
        assert process.last_live['state_application'] == 'native_measured_joint_state'
        process.capture({'id': 'native_pair', 'sample': {'q_measured': [.1, 0., 0., 0., 0., 0.]}})
        result = None
        while result is None:
            result = process.poll(); time.sleep(.01); assert time.monotonic() < deadline
        assert result['physics_steps'] == result['total_physics_steps'] == 0
        assert result['applied_sim_joint_rad'] == [.1, 0., 0., 0., 0., 0.]
        # The Capture save process consumes the frozen PNGs without decoding
        # them in the serial/control interpreter.
        assert result['images'] == {} and set(result['files']) == {'side', 'wrist'}
        from PIL import Image
        assert all(Image.open(row['path']).size == (640, 480) for row in result['files'].values())
    finally:
        process.close()

def test_native_pose_keeps_placed_recipe_objects_without_activating_physics(tmp_path, monkeypatch):
    import mujoco
    import shutil
    import xml.etree.ElementTree as ET
    from real2sim_builder.export import verify_package
    from robot_learning_workbench.engines.mujoco.model import JOINTS, ModelConfig, build_model

    _, project, _ = native_project(tmp_path)
    scene = project.scene
    scene['objects'][1]['spawn'] = 'recipe'
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',
          {'passed': False, 'input_signature': project.signature()})
    destination = project.root/'exports/full-pose'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.]*6})
    package = verify_package(destination)
    assert package.scene['robot']['bindings']['mujoco']['asset_path'] == 'scene.xml'
    assert [node.get('file') for node in ET.parse(destination/'scene.xml').findall('include')] == [
        'scene_base.xml', 'objects/block.xml']
    moved = tmp_path/'moved-package'
    shutil.move(destination, moved)
    package = verify_package(moved)
    full = mujoco.MjModel.from_xml_path(str(moved/'scene.xml'))
    assert full.nu == len(JOINTS)
    assert all(full.joint(name).id >= 0 for name in JOINTS)
    from real2sim_builder.exporters import mjcf_articulation
    def forbid_reassembly(*args, **kwargs):
        pytest.fail('A modular package was reassembled at runtime')
    monkeypatch.setattr(mjcf_articulation, 'assemble_scene_xml', forbid_reassembly)
    config = ModelConfig((0.,)*6, (), {})
    pose, state = build_model(package, config, pose_only=True)
    block = pose.body('block').id
    assert state.dynamic_objects == ()
    assert pose.jnt_type[pose.body_jntadr[block]] == mujoco.mjtJoint.mjJNT_FREE
    data = mujoco.MjData(pose)
    before = data.qpos.copy()
    mujoco.mj_forward(pose, data)
    assert data.time == 0 and (data.qpos == before).all()
    assert any(pose.geom_bodyid[geom] == block and pose.geom_rgba[geom, 3] > 0
               for geom in range(pose.ngeom))

    physics, _ = build_model(package, config)
    assert mujoco.mj_name2id(physics, mujoco.mjtObj.mjOBJ_BODY, 'block') == -1
    selected, selected_state = build_model(package, ModelConfig((0.,)*6, ('block',), {}))
    assert selected_state.model_sha256 == state.model_sha256
    assert selected.body('block').id == block

def test_real_sim_recipe_cannot_use_registered_physics_settings(tmp_path):
    from robot_learning_workbench.recipe import read_recipe, prepare_recipe
    from robot_learning_workbench.ui.session_operations import real_sim_setup
    workspace, project, _ = native_project(tmp_path)
    destination = project.root / 'exports/mode-guard'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    _bind_synthetic_configuration(workspace, project)
    data = real_sim_setup(workspace, project.root, destination / 'scene.json', 'mujoco')['recipe']
    physics = read(project.root / 'project.yaml')['execution_packages'][-1]['engine_profiles']['mujoco']['physics']
    data['inputs']['engine_config'] = str(project.root / physics)
    data['output']['directory'] = str(tmp_path / 'unstarted')
    path = tmp_path / 'bad-physics.yaml'; write(path, data)
    with pytest.raises(ValueError, match='Native Pose'):
        prepare_recipe(read_recipe(path))
    assert not (tmp_path / 'unstarted').exists()

def test_cli_export_uses_native_profiles_without_an_execution_mode_switch(tmp_path):
    from real2sim_builder.cli import main
    _, project, _ = native_project(tmp_path)
    destination = project.root / 'exports/cli-native'
    assert main(['export', str(project.root), '--destination', str(destination), '--allow-unvalidated',
                 '--initial-joint-rad', '0', '0', '0', '0', '0', '0']) == 0
    row = read(project.root / 'project.yaml')['execution_packages'][-1]
    assert set(row['engine_profiles']['mujoco']) == {'pose', 'physics'}

@pytest.mark.parametrize('physical_accessory', [False, True])
def test_native_pose_renders_fixed_accessory_without_claiming_its_inertia(tmp_path, physical_accessory):
    import copy
    import hashlib
    import xml.etree.ElementTree as ET
    from robot_learning_workbench.robot.calibration import PrecisionMapper

    _,project,mapping=native_project(tmp_path)
    scene=project.scene
    source=project.root/scene['robot_model']['path']
    tree=ET.parse(source)
    root=tree.getroot()
    sensor=ET.SubElement(root,'link',name='fixed_sensor')
    if physical_accessory:
        base=root.find("./link[@name='base']")
        for kind in ('visual','collision'):
            sensor.append(copy.deepcopy(base.find(kind)))
    joint=ET.SubElement(root,'joint',name='fixed_sensor_mount',type='fixed')
    ET.SubElement(joint,'parent',link='base')
    ET.SubElement(joint,'child',link='fixed_sensor')
    tree.write(source,encoding='unicode')
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    scene['robot_model']['model_sha256']=digest
    mapping['profile']['urdf_sha256']=digest
    scene['robot_model']['mapping']=PrecisionMapper(mapping['profile']).metadata()
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',{'passed':False,'input_signature':project.signature()})
    export_revision(project,destination=project.root/'exports/sensor',allow_unvalidated=True,
                    native_options={'initial_joint_rad':[0.]*6})
    row=read(project.root/'project.yaml')['execution_packages'][-1]['execution_readiness']['mujoco']
    assert row['pose']=='READY'
    assert row['physics']==('BLOCKED' if physical_accessory else 'READY')
    assert any('fixed_sensor' in reason and 'inertial' in reason for reason in row['needs']) is physical_accessory

def test_builder_native_export_and_replay_without_workbench_imports(tmp_path):
    import json
    import os
    import subprocess
    import sys

    _, project, _ = native_project(tmp_path)
    script = '''
from dataclasses import asdict
from importlib.abc import MetaPathFinder
from pathlib import Path
import sys

class BlockWorkbench(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] == 'robot_learning_workbench':
            raise AssertionError(f'Builder depends on {fullname}')

sys.meta_path.insert(0, BlockWorkbench())
from real2sim_builder.cli import main
from real2sim_builder.export import export_revision, verify_package
from real2sim_builder.files import read, write
from real2sim_builder.project import Project
from scene_contract.so101 import JOINTS

project = Project(sys.argv[1])
entry = project.root / 'exports' / 'standalone'
q = [0.] * len(JOINTS)
export_revision(project, destination=entry, allow_unvalidated=True, native_options={'initial_joint_rad': q})
package = verify_package(entry)
profiles = read(entry / 'execution_profiles.json')
assert set(profiles['mujoco']) == {'pose', 'physics'}
trace = project.root / 'working' / 'standalone-actions.json'
write(trace, {
    'scene_identity': asdict(package.identity),
    'robot_model_sha256': package.scene['robot']['source_model_sha256'],
    'joint_order': list(JOINTS), 'initial_q_rad': q, 'provenance': 'fixture',
    'samples': [{'time_s': step / 30, 'target_rad': [.08, *q[1:]]} for step in range(4)],
})
assert main(['replay-actions', str(entry), str(trace)]) == 0
assert 'robot_learning_workbench' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-B', '-c', script, str(project.root)], capture_output=True,
                            text=True, timeout=45, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
    assert result.returncode == 0, result.stdout + result.stderr
    replay = json.loads(result.stdout)
    assert replay['engine'] == 'mujoco' and replay['physics_steps'] == 40
    assert replay['records'][-1]['q_sim_rad'][0] > 0


# Native reconstruction execution

def native_reconstruction_execution_native_project(tmp_path):
    from real2sim_builder.evidence import import_robot
    from test_calibration_contract import bound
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

@pytest.mark.parametrize('distorted',[False,True])
def test_new_native_pose_preserves_q_camera_identity_and_invalidates_changed_assets(tmp_path,monkeypatch,distorted):
    from robot_learning_workbench.robot.scene_render import SceneView
    from robot_learning_workbench.robot.pose_render import create_pose_renderer
    from real2sim_builder import scene as scene_module
    _,project,mapping=native_reconstruction_execution_native_project(tmp_path)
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
        baked_intrinsics = renderer.model.cam_intrinsic.copy()
        first=renderer.render([0.]*6)
        np.testing.assert_array_equal(renderer.model.cam_intrinsic, baked_intrinsics)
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
    _,project,mapping=native_reconstruction_execution_native_project(tmp_path)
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
    _,project,_=native_reconstruction_execution_native_project(tmp_path);destination=project.root/'exports/source-native'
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
    workspace,project,_=native_reconstruction_execution_native_project(tmp_path);destination=project.root/'exports/physics-selection'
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
    _,project,_=native_reconstruction_execution_native_project(tmp_path)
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
    _,project,mapping=native_reconstruction_execution_native_project(tmp_path)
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

    _,project,mapping = native_reconstruction_execution_native_project(tmp_path)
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


# Pipeline effective calibration

def test_precision_revision_reopens_same_p2_for_scene_and_workbench(tmp_path,monkeypatch):
    import os
    from dataclasses import asdict
    from real2sim_builder.export import publish_calibration_revision, verify_package
    from robot_learning_workbench.robot.registration import publish_calibration
    from robot_learning_workbench.robot.effective_profile import FILENAME, pipeline_profile
    from scene_contract.calibration_set import read_set, reference
    from scene_contract.so101 import mapper_from_scene
    from test_calibration_contract import measured_pair

    workspace, project, _ = native_project(tmp_path)
    model = project.root/project.scene['robot_model']['path']
    original = project.root/'exports'/'original'
    export_revision(project,destination=original,allow_unvalidated=True,
                    native_options={'initial_joint_rad':[0.]*6})
    package = verify_package(original)
    preserved = {file.path:sha(original/file.path) for file in package.files}
    config = measured_pair(workspace,monkeypatch,roles=('leader','follower'),model=model)
    mapping = configuration_mapping(config)
    source = workspace/'calibration'/'fit.json'
    EffectiveJointCalibration(offset_rad=(.01,0.,0.,0.,0.), review_ready=True,
        urdf_sha256=sha(model), mapping_sha256=mapping['sha256']).save(source)
    effective = approve_device_profile(config,source,model,profile_name='Fixture P2',publish=False)
    effective.update(source_scene=asdict(package.identity),inverse_approved=True)
    selected = workspace/'devices'/'approved'/'capture.yaml'
    selected.parent.mkdir()
    publish_calibration(workspace,config,selected,read(config),evidence=source,effective=effective)
    calibration = read_set(selected)
    assert calibration['parent']==reference(read_set(config))
    assert calibration['roles']==read_set(config)['roles']
    destination = project.root/'exports'/'recalibrated'
    binding = dict(path=os.path.relpath(selected,project.root),sha256=sha(selected),automatic_connect=False)
    kwargs = dict(destination=destination, source_identity=asdict(package.identity), mapping=mapping,
                  effective=calibration['effective'], calibration_ref=reference(calibration),
                  project_update={'device_configuration':binding})
    before = sha(project.root/'project.yaml')
    with pytest.raises(ValueError):
        publish_calibration_revision(project,original,**dict(kwargs,calibration_ref=reference(read_set(config))))
    assert sha(project.root/'project.yaml')==before and not destination.exists()
    identity = publish_calibration_revision(project,original,**kwargs)
    assert verify_package(original).identity==package.identity
    assert all(sha(original/path)==value for path,value in preserved.items())
    assert bound_configuration(project.root,workspace)==selected
    updated = verify_package(destination)
    assert identity==updated.identity and identity!=package.identity
    observed = mapper_from_scene(updated,'follower_mapping',role='follower',phase='device_observation')
    commanded = mapper_from_scene(updated,'follower_command',role='follower',phase='device_command')
    assert observed.metadata()==commanded.metadata()
    assert observed.profile['joints']==mapping['profile']['joints']
    assert 'port' not in observed.profile['identity']
    assert updated.scene['validation']['calibration_set']==reference(calibration)
    assert read(destination/FILENAME)==calibration['effective']
    assert sha(destination/FILENAME)==calibration['effective_sha256']
    for key in ('leader_device_profile','device_profile'):
        device = selected.parent/read(selected)['inputs'][key]
        assert pipeline_profile(updated,device,configuration=selected)==(
            destination/FILENAME,'scene',calibration['effective_sha256'])
        with pytest.raises(ValueError):
            pipeline_profile(updated,device,configuration=config)
        with pytest.raises(ValueError):
            pipeline_profile(package,device,configuration=selected)
    setup = real_sim_setup(workspace,project.root,destination/'scene.json','mujoco')
    assert setup['recipe']['inputs']['device_effective_calibration']==str(destination/FILENAME)
    assert setup['joint_correction']['enabled']
    path = tmp_path/'paired.yaml'
    write(path,setup['recipe'])
    plan = prepare_recipe(read_recipe(path))
    verify_prepared_inputs(plan)
    assert plan.scene.identity==updated.identity
    source_recipe = tmp_path/'source.yaml'
    write(source_recipe,dict(schema_version=1,stage='source',engine='mujoco',
        inputs=dict(scene=str(project.root),scene_revision=identity.revision),
        execution={'episodes':1},output={'directory':'source-run'}))
    source_plan = prepare_recipe(read_recipe(source_recipe))
    verify_prepared_inputs(source_plan)
    assert source_plan.resolved_inputs['calibration_set']['sha256']==calibration['sha256']
    from scene_contract import calibration_set
    assert str(Path(calibration_set.__file__).resolve()) in source_plan.effective_settings['code_files']
    adapter,state = pipeline_joint_adapter(source_plan)
    assert state['sha256']==calibration['effective_sha256']
    q = np.array([0.,0.,0.,0.,0.,np.pi/6])
    corrected = q.copy()
    corrected[0] = .01
    np.testing.assert_allclose(adapter.real_to_sim(q),corrected,atol=1e-9)
    np.testing.assert_allclose(adapter.sim_to_real(corrected),q,atol=1e-6)

    # Prepare contracts only. No SDK object, policy load, port or camera.
    policy = tmp_path/'policy'
    write(policy/'config.json',{})
    inputs = {k:setup['recipe']['inputs'][k] for k in ('scene','device_profile','calibration_profile','camera_config')}
    for mode in ('offline','observe_only','execute','gripper_once'):
        recipe = tmp_path/(mode+'.yaml')
        write(recipe,dict(schema_version=1,stage='real_evaluation',
            inputs=dict(inputs,policy=str(policy)),
            execution=dict(mode=mode,episodes=1,max_frames=1,enable_motion=mode=='execute'),
            output=dict(directory=mode+'-result')))
        evaluation = prepare_recipe(read_recipe(recipe))
        verify_prepared_inputs(evaluation)
        assert evaluation.resolved_inputs['calibration_set']['sha256']==calibration['sha256']
        assert evaluation.resolved_inputs['device_effective_calibration']['files'][FILENAME]==calibration['effective_sha256']
        assert evaluation.resolved_inputs['device_observation_calibration']['value']=='follower_mapping'
        if mode!='observe_only':
            assert evaluation.resolved_inputs['device_command_calibration']['value']=='follower_command'

    # The Source Leader supplies no Follower correction. Only the sealed
    # Follower mapping in this exact Scene may supply one.
    from robot_learning_workbench.robot.registration import bind_configuration
    leader_cfg = workspace/'devices/precision-leaderTrue/capture.yaml'
    leader = read_set(leader_cfg)
    assert set(leader['roles']) == {'leader'}
    bind_configuration(project.root,leader_cfg,workspace)
    leader_plan = prepare_recipe(read_recipe(source_recipe))
    verify_prepared_inputs(leader_plan)
    assert leader_plan.resolved_inputs['calibration_set']['sha256']==leader['sha256']
    adapter,state = pipeline_joint_adapter(leader_plan)
    assert state['source']=='scene' and state['sha256']==calibration['effective_sha256']
    np.testing.assert_allclose(adapter.real_to_sim(q),corrected,atol=1e-9)
    with pytest.raises(ValueError):
        pipeline_profile(updated,device,configuration=leader_cfg)


def test_pipeline_prefers_selected_configuration_and_device_profile(tmp_path):
    from types import SimpleNamespace
    from robot_learning_workbench.robot.effective_profile import FILENAME, pipeline_profile

    root = tmp_path / 'scenes/project/exports/revision'
    root.mkdir(parents=True)
    package = SimpleNamespace(root=root, files=())
    devices = tmp_path / 'devices'
    default = devices / 'so-101-device' / FILENAME
    local = devices / 'custom-follower' / FILENAME
    configured = devices / 'explicit-config' / FILENAME
    for path in (default, local, configured):
        path.parent.mkdir(parents=True)
        path.write_text('{}')
    device = local.parent / 'follower.json'
    assert pipeline_profile(package, device, configuration=configured.parent / 'capture.yaml', archived=True) == (configured, 'device', None)
    assert pipeline_profile(package, device, archived=True) == (local, 'device', None)
    local.unlink()
    assert pipeline_profile(package, device, archived=True) == (default, 'device', None)
    package.files = (SimpleNamespace(path=FILENAME, sha256='a'*64),)
    assert pipeline_profile(package, device) == (root / FILENAME, 'scene', 'a'*64)

def test_bounded_inverse_converges_with_strong_gravity_coupling():
    from types import SimpleNamespace
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    adapter = object.__new__(DeviceJointAdapter)
    adapter.profile = EffectiveJointCalibration(sag_rad_per_nm=(0., .5, .5, 0., 0.))
    adapter.gravity = SimpleNamespace(
        limits=np.tile([-1., 1.], (6, 1)),
        evaluate=lambda q, _: np.array([0., 2.8*q[1] + .4*q[2], -1.6*q[2] + .2*q[1], 0., 0., 0.]))
    adapter.base = np.eye(4)
    q = np.array([.1, .2, .32, -.1, .2, .55])
    target = adapter.real_to_sim(q)
    recovered = adapter.sim_to_real(target)
    np.testing.assert_allclose(recovered, q, atol=1e-6, rtol=0)
    bounded = adapter.gravity.limits.copy()
    bounded[1] = [-.2, .15]
    saturated = adapter.sim_to_real(target, limits=bounded)
    assert saturated[1] == .15
    free = [0, 2, 3, 4, 5]
    np.testing.assert_allclose(adapter.real_to_sim(saturated)[free], target[free], atol=1e-6, rtol=0)


# Real sim setup

def test_pose_preview_only_recolors_unspecified_legacy_visuals(tmp_path, monkeypatch):
    import xml.etree.ElementTree as ET
    from real2sim_builder import robot_appearance
    from real2sim_builder.files import sha
    from real2sim_builder.scene import value
    from real2sim_builder.exporters.mjcf_articulation import _restore_unassigned_robot_colors

    model = tmp_path/'arm.urdf'
    model.write_text('<robot><link name="base"><visual><material name="3d_printed"/></visual>'
                     '<visual><material name="sts3215"/></visual></link></robot>')
    monkeypatch.setattr(robot_appearance, 'WRIST_CAM_URDF', sha(model))
    authored = ET.fromstring('<mujoco><asset/><worldbody>'
                             '<body name="robot_base_0"><geom name="builder_robot_base_0_visual_0"/></body>'
                             '<body name="robot_base_1"><geom name="builder_robot_base_1_visual_0"/></body>'
                             '</worldbody></mujoco>')
    unspecified = {'role':'reference_robot', 'visual':{}, 'color':value([.55,.3,.8], 'estimated')}
    explicit = {**unspecified, 'color':value([.55,.3,.8], 'estimated', ['user inspection'])}
    objects = {'robot_base_0':unspecified, 'robot_base_1':explicit}
    canonical = {'robot_model':{'model_sha256':sha(model)}}
    _restore_unassigned_robot_colors(authored, objects, model, canonical)
    first, second = authored.findall('.//geom')
    assert first.get('material') and first.get('rgba')
    assert not second.get('material') and not second.get('rgba')
    assert unspecified['color']['value'] == [.55,.3,.8]


# Scene selection performance

@pytest.fixture
def exported_scene(tmp_path):
    workspace, project, _ = native_project(tmp_path)
    destination = project.root / "exports" / "selection-review"
    identity = export_revision(project, destination=destination, revision="selection_review", allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    return workspace, project, destination, identity

def _observe_full_validation(monkeypatch):
    calls = Counter()
    real_load_scene = package.load_scene
    real_verify_files = package.verify_files

    def load_scene(*args, **kwargs):
        calls["load_scene"] += 1
        return real_load_scene(*args, **kwargs)

    def verify_files(*args, **kwargs):
        calls["verify_files"] += 1
        return real_verify_files(*args, **kwargs)

    monkeypatch.setattr(package, "load_scene", load_scene)
    monkeypatch.setattr(package, "verify_files", verify_files)
    return calls

def _bind_synthetic_configuration(workspace, project):
    from robot_learning_workbench.robot.registration import bind_configuration, save_configuration

    root = workspace / "devices" / "synthetic-inputs"
    root.mkdir(parents=True)
    sdk = root / "sdk.json"
    write(sdk, {})
    device = root / "device.json"
    write(device, {"role": "follower", "calibration_path": str(sdk)})
    calibration = root / "precision.json"
    write(calibration, {"synthetic": True})
    cameras = root / "cameras.json"
    write(cameras, {"cameras": {}})
    model = root / "robot.urdf"
    model.write_text('<robot name="synthetic"><link name="base"/></robot>')
    # Selection resolves these owned paths. Device validation remains pending.
    configuration = save_configuration(workspace, "Synthetic selection", {
        "schema_version": 1, "stage": "scene_capture",
        "inputs": {"device_profile": str(device), "calibration_profile": str(calibration),
                   "camera_config": str(cameras), "robot_model": str(model)},
        "execution": {"device_source": "memory"}, "output": {"directory": "unused"},
    })
    bind_configuration(project.root, configuration, workspace)
    return configuration

def test_permanent_capture_removal_preserves_published_export(tmp_path):
    import shutil

    import mujoco
    from real2sim_builder.candidate import Candidate, require_workspace_candidate
    from real2sim_builder.capture import import_session
    from real2sim_builder.export import verify_package
    from real2sim_builder.files import sha
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench.ui.session_operations import catalog, execute
    from test_capture_sessions import snapshot

    workspace, project, _ = native_project(tmp_path)
    capture = project.root / 'input/captures/capture_001'
    capture.parent.mkdir(exist_ok=True)
    model = tmp_path / 'capture.urdf'
    model.write_text('<robot>' + ''.join(f'<joint name="{name}" type="revolute"/>' for name in JOINTS) + '</robot>')
    snapshot(capture, model)
    import_session(project, capture)
    image_ids = [row['id'] for row in project.evidence['images']]
    report = project.root / 'working/validation/report.json'
    write(report, {**read(report), 'input_signature': project.signature()})
    dest = project.root / 'exports/review'
    identity = export_revision(project, destination=dest, allow_unvalidated=True,
                               native_options={'initial_joint_rad': [0.] * 6})
    assert image_ids[0] in (dest / 'provenance.json').read_text()
    before = {path.relative_to(dest): sha(path) for path in dest.rglob('*') if path.is_file()}

    owner = Candidate.create(project, 'used_capture')
    scene = owner.scene
    scene['view_registrations'] = {name: {'camera': 'side'} for name in image_ids}
    scene.setdefault('reconstruction_state', {})['input_image_ids'] = image_ids
    write(owner.root / 'candidate_scene.yaml', scene)
    frozen = owner.root / 'workspace/work/inputs/project/root' / capture.relative_to(project.root)
    shutil.copytree(capture, frozen)
    _bind_synthetic_configuration(workspace, project)
    row, = catalog(project.root)['snapshots']
    result = execute('session_remove_captures', dict(path=project.root, workspace=workspace,
                     captures=[{'path': row['path'], 'id': row['id']}], permanent=True))
    assert result['snapshots'] == [] and result['capture_removal']['permanent']
    assert not capture.exists() and not frozen.exists()
    assert not (project.root / '_removed_captures').exists()
    assert not project.evidence['images'] and not project.evidence['capture_sessions']
    assert owner.scene['view_registrations'] == {} and owner.scene['reconstruction_state']['input_image_ids'] == []
    with pytest.raises(ValueError, match='캡처가 삭제'):
        require_workspace_candidate(owner.root)
    assert verify_package(dest).identity == identity
    assert {path.relative_to(dest): sha(path) for path in dest.rglob('*') if path.is_file()} == before
    assert mujoco.MjModel.from_xml_path(str(dest / 'scene.xml')).ngeom > 0
    recipe = workspace / 'post-deletion.yaml'
    write(recipe, real_sim_setup(workspace, project.root, dest/'scene.json', 'mujoco')['recipe'])
    assert prepare_recipe(read_recipe(recipe)).scene.identity == identity

def test_execution_scene_catalog_lists_registered_packages_without_full_validation(exported_scene, monkeypatch):
    workspace, project, first, first_identity = exported_scene
    second = project.root / "exports" / "second-review"
    second_identity = export_revision(project, destination=second, revision="second_review", allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    calls = _observe_full_validation(monkeypatch)

    rows = execution_scenes(workspace)["scenes"]

    assert {row["scene"] for row in rows} == {str(first / "scene.json"), str(second / "scene.json")}
    assert {row["revision"] for row in rows} == {first_identity.revision, second_identity.revision}
    assert all(set(row["engines"]) == {"mujoco"} for row in rows)
    assert calls == Counter(), "Catalog selection expanded the immutable asset closure"

def test_changed_manifest_is_not_a_normal_selectable_scene(exported_scene):
    workspace, _, destination, _ = exported_scene
    assert execution_scenes(workspace)["scenes"]
    manifest = destination / "manifest.json"
    manifest.write_text(manifest.read_text() + "\n")

    rows = execution_scenes(workspace)["scenes"]

    assert not rows or all(row.get("valid") is False and row.get("reason") for row in rows)

@pytest.mark.parametrize("engine", ["mujoco"])
def test_real_sim_settings_resolution_does_not_validate_asset_closure(exported_scene, monkeypatch, engine):
    workspace, project, destination, _ = exported_scene
    configuration = _bind_synthetic_configuration(workspace, project)
    calls = _observe_full_validation(monkeypatch)

    setup = real_sim_setup(workspace, project.root, destination / "scene.json", engine)

    recipe = setup["recipe"]
    assert recipe["stage"] == "paired_session" and recipe["engine"] == engine
    assert Path(recipe["inputs"]["scene"]) == destination / "scene.json"
    assert Path(recipe["inputs"]["engine_config"]).is_file()
    assert Path(setup["configuration"]) == configuration
    assert calls == Counter(), "Settings selection performed execution-time asset validation"

def test_recipe_preparation_rejects_corrupt_assets_before_device_construction(exported_scene, monkeypatch):
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot import session_devices

    workspace, project, destination, identity = exported_scene
    _bind_synthetic_configuration(workspace, project)
    recipe = real_sim_setup(workspace, project.root, destination / "scene.json", "mujoco")["recipe"]
    recipe["output"]["directory"] = str(workspace / "unstarted-real-sim")
    recipe_path = workspace / "selected-real-sim.yaml"
    write(recipe_path, recipe)
    document = read_recipe(recipe_path)

    def no_device_construction(*args, **kwargs):
        pytest.fail("Recipe preparation constructed a device")

    monkeypatch.setattr(session_devices, "construct", no_device_construction)
    monkeypatch.setattr(session_devices, "device", no_device_construction)
    prepared = prepare_recipe(document)
    assert prepared.scene.identity == identity
    # Keep the manifest unchanged and alter an asset at the same byte length.
    asset = next(row for row in read(destination / "manifest.json")["files"] if row["path"].endswith(".usda"))
    path = destination / asset["path"]
    contents = bytearray(path.read_bytes())
    contents[-1] ^= 1
    path.write_bytes(contents)

    with pytest.raises(package.SceneError) as error:
        prepare_recipe(document)

    assert error.value.code == "SCENE_INTEGRITY_MISMATCH"
    assert error.value.effect == "not_started"
    assert not (workspace / "unstarted-real-sim").exists()

def test_deleted_candidate_export_and_capture_are_isolated_by_real_catalogues(exported_scene):
    from shutil import rmtree
    from real2sim_builder.candidate import Candidate, catalog_candidates
    from real2sim_builder.capture import import_session
    from real2sim_builder.capture_archive import remove_captures
    from real2sim_builder.project import Project
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.scene_preparation import list_scenes
    from robot_learning_workbench.ui.pipeline_inputs import scenes
    from robot_learning_workbench.ui.session_operations import catalog
    from test_capture_sessions import snapshot
    from robot_learning_workbench.robot.calibration import JOINTS

    workspace, project, survivor, _ = exported_scene
    deleted = project.root / 'exports/review-draft'
    export_revision(project, destination=deleted, revision='to_delete', allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    _bind_synthetic_configuration(workspace, project)
    recipe = real_sim_setup(workspace, project.root, deleted/'scene.json', 'mujoco')['recipe']
    recipe_path = workspace/'deleted-input.yaml'
    write(recipe_path, recipe)
    assert prepare_recipe(read_recipe(recipe_path)).scene.root == deleted

    broken_project = workspace/'scenes/broken'
    broken_project.mkdir()
    (broken_project/'project.yaml').write_text('broken: [')
    gone_project = Project.create(workspace/'scenes', 'Gone')
    rmtree(gone_project.root)

    captures = project.root/'input/captures'
    captures.mkdir()
    robot = workspace/'fixture.urdf'
    robot.write_text('<robot>' + ''.join(f'<joint name="{name}" type="revolute"/>' for name in JOINTS) + '</robot>')
    for name in ('gone','damaged','free'):
        folder=captures/name
        snapshot(folder,robot)
        import_session(project,folder)
    original = catalog(project.root)['snapshots']
    free = next(row for row in original if Path(row['path']).name=='free')
    candidate = Candidate.create(project,'auto_001',pending_capture_selection=True)
    write(candidate.root/'reconstruction.json',{'capture':free['path']})
    write(deleted/'provenance.json',{'capture':free['path']})

    # Deletion leaves the original Project and Evidence index entries in place.
    rmtree(candidate.root)
    rmtree(deleted)
    rmtree(captures/'gone')
    (captures/'damaged'/'capture_manifest.yaml').write_text('broken: [')
    metadata = read(project.root/'project.yaml')
    metadata['execution_packages'].insert(0,{'broken':'stale row'})
    write(project.root/'project.yaml',metadata)
    assert list(catalog_candidates(project))==[]
    assert [row['project'] for row in list_scenes(workspace)]==[str(project.root)]
    assert [row['scene'] for row in execution_scenes(workspace)['scenes']]==[str(survivor/'scene.json')]
    assert [row['scene'] for row in scenes(workspace)['scenes']]==[str(survivor/'scene.json')]
    details = catalog(project.root,workspace)
    assert details['snapshots']==[free]
    assert details['missing_snapshots']==[str(captures/'gone')]
    assert len(details['snapshot_errors'])==1
    assert 'damaged' in details['snapshot_errors'][0]
    removed=remove_captures(Project(project.root),[{'path':free['path'],'id':free['id']}])
    assert removed['count']==1 and not (captures/'free').exists()
    assert deleted.relative_to(project.root).as_posix() in {
        row.get('path') for row in read(project.root/'project.yaml')['execution_packages']}
    with pytest.raises(package.SceneError,match='missing|No such file') as error:
        prepare_recipe(read_recipe(recipe_path))
    assert error.value.code=='SCENE_REVISION_MISSING'


# System id

def test_native_geometry_guard_checks_between_clear_endpoints():
    import mujoco
    from adapters.system_id.mujoco_replay import Clearance

    model = mujoco.MjModel.from_xml_string('''
    <mujoco><worldbody>
      <geom name="obstacle" type="sphere" size=".02" pos="0 .2 0"/>
      <body name="base"><body name="link"><joint name="spin" axis="0 0 1"/>
        <geom name="link" type="sphere" size=".02" pos=".2 0 0"/>
      </body></body>
    </worldbody></mujoco>''')
    check = Clearance(model, model.body('base').id)
    assert check.sweep([0], np.array([[1.2]]))['min_clearance_lower_bound_m'] > .01
    assert check.sweep([0], np.array([[1.9]]))['min_clearance_lower_bound_m'] > .01
    with pytest.raises(ValueError, match='Collision clearance .*obstacle'):
        check.sweep([0], np.array([[1.2], [1.9]]))

# Names used by fixtures imported from the original sections.
export_project = export_registration_export_project
native_project = native_reconstruction_execution_native_project


@pytest.mark.parametrize('native_pose',[False,True],ids=['synthetic','mujoco'])
def test_p2_video_manual_session_to_checked_publication(tmp_path,monkeypatch,native_pose):
    """No USB or network. Exercise real sealing, Prepare, two MP4 writers, consent and P2 approval."""
    import time
    from types import SimpleNamespace
    from real2sim_builder.project import Project
    from real2sim_builder.registration import register_export
    from robot_learning_workbench.scene_preparation import resolve_registered_pose
    from robot_learning_workbench.robot import p2_video as video, pose_render
    from robot_learning_workbench.robot.p2_video import run_analysis
    from scene_contract.so101 import JOINTS, PrecisionMapper
    from scene_contract.calibration_set import read_set
    from test_calibration_contract import measured_pair

    workspace, project, _ = native_project(tmp_path)
    if native_pose:
        # View the entire synthetic six-axis chain from the side, without self-occluding projections.
        authored = project.scene
        c,s = float(np.cos(.85)), float(np.sin(.85))
        authored['cameras'][0]['pose']['value'] = [[1.,0.,0.,.05],[0.,-c,s,-.35],[0.,-s,-c,.4],[0.,0.,0.,1.]]
        project.save_scene(authored)
        write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    model = project.root/project.scene['robot_model']['path']
    parent = project.root/'exports/parent'
    export_revision(project,destination=parent,allow_unvalidated=True,
                    native_options={'initial_joint_rad':[0.]*6})
    register_export(Project(project.root),parent)
    scene, settings = resolve_registered_pose(Project(project.root),parent/'scene.json','mujoco')
    cfg = measured_pair(workspace,monkeypatch,model=model)
    inputs = {k:str((cfg.parent/v).resolve()) for k,v in read(cfg)['inputs'].items() if not k.startswith('leader_')}
    inputs.update(configuration=str(cfg),project=str(project.root),scene=str(scene),engine_config=str(project.root/settings))
    folder = workspace/'calibration/p2_test'
    recipe = tmp_path/'p2.yaml'
    write(recipe,dict(schema_version=1,stage='paired_session',engine='mujoco',inputs=inputs,
                      execution=dict(device_source='hardware'),output=dict(directory=str(folder))))
    plan = prepare_recipe(read_recipe(recipe))
    mapper = PrecisionMapper(read(inputs['calibration_profile']))
    profile = mapper.profile
    specs = {j:profile['joints'][j]['motor'] for j in JOINTS}
    follower = SimpleNamespace(read_only=True,precision_mapper=mapper,motor_specs=specs,
        bus=SimpleNamespace(sync_read=lambda *a,**k:dict.fromkeys(JOINTS,0)),connect=lambda:None,close=lambda:None)
    state = dict(frame=0)
    def read_follower():
        raw = dict.fromkeys(JOINTS,2047)
        raw[JOINTS[0]] += 16*state['frame']
        follower.last_raw = raw
        measured = mapper.raw_to_observation(raw)
        state['q'] = measured[JOINTS[0]]
        stamp = dict(monotonic_ns=time.monotonic_ns())
        return measured, dict(start=stamp,end=stamp)
    follower.read = read_follower
    def frame(position):
        img = np.zeros((480,640,3),np.uint8)
        x = round(240+position*250)
        img[110:330,x:x+70] = 220
        return img
    def packet(t,**kwargs):
        state['frame'] += 1
        stamp = dict(monotonic_ns=t-10)
        rgb = frames[state['frame']-1] if native_pose else frame(state['q']+.06)
        return dict(sequence=state['frame'],read_start=stamp,read_end=stamp,rgb=rgb)
    camera = SimpleNamespace(start=lambda:None,nearest=packet,close=lambda:None)
    class Projector:
        joint_limits = np.array([[-2.,2.]]*6)
        def render(self,q):
            return dict(applied_sim_joint_rad=q,images=dict(side=frame(q[0])),sim_cameras=dict(side={}))
        def close(self):
            pass
    def project_points(_,camera,q):
        return np.array([[70+50*j+250*q[0],80+40*j] for j in range(6)])
    from contextlib import closing
    view = video.preview_view(plan,mapper.metadata())
    with closing(pose_render.create_pose_renderer(view,tmp_path/'projector')) as renderer:
        pose = np.zeros(6)
        frame_data = renderer.render(pose)
        assert frame_data['images']['side'].shape == (480,640,3) and frame_data['physics_steps']==0
        pixels = video._project(renderer,frame_data['sim_cameras']['side'],pose)
        assert pixels.shape == (6,2) and np.isfinite(pixels).any()
        if native_pose:
            frames, actual = [], []
            for index in range(25):
                angle = video.joint_angle(profile['joints'][JOINTS[0]],2047+16*index)
                pose[0] = angle+.06
                sample = renderer.render(pose)
                frames.append(sample['images']['side'].copy())
                px = video._project(renderer,sample['sim_cameras']['side'],pose)
                actual.append((px/[.64,.48]).tolist())
    if not native_pose:
        monkeypatch.setattr(pose_render,'create_pose_renderer',lambda *_:Projector())
        monkeypatch.setattr(video,'_project',project_points)
    seen = []
    def commands():
        if state['frame']==1:
            return [dict(kind='session_record_start',command_id='record')]
        if state['frame']==25:
            return [dict(kind='session_finish',command_id='end')]
        return [dict(kind='session_heartbeat',payload=dict(timestamp_ns=time.monotonic_ns()))]
    video.record(plan,{'follower':follower},{'side':camera},seen.append,commands)
    report = read(folder/'session-report.json')
    assert len(report['frames'])==24 and report['frames'][0]['raw']['gripper']==2047
    progress = [e['payload']['progress'] for e in seen if e['kind']=='status']
    assert not progress[0]['recording'] and progress[0]['p2_frames']==0
    assert progress[-1]['recording'] and progress[-1]['p2_frames']==24
    assert report['frames'][0]['sequence']==2 and report['frames'][-1]['sequence']==25
    assert all(r['sim_q']==r['q'] for r in report['frames'])
    assert set(video._decode(folder/'sim_side.mp4',range(24),24))==set(range(24))
    assert set(video._decode(folder/'side.mp4',range(24),24))==set(range(24))
    args = dict(folder=str(folder),configuration=str(cfg),workspace=str(workspace))
    history_args = dict(workspace=str(workspace),project=str(project.root))
    def history():
        return run_analysis('history',history_args)['recordings']
    row = history()[0]
    assert row['frame_count']==24 and row['status']=='complete' and row['revision']=='parent'
    assert Path(row['thumbnail']).is_file() and row['analyses']==[]
    source = folder/'session-report.json'
    original_report = source.read_bytes()
    for field in ('raw', 'q'):
        changed = copy.deepcopy(report)
        if field == 'raw':
            changed['frames'][1]['raw'].pop('gripper')
        else:
            changed['frames'][1]['q'][2] += .01
        source.write_text(json.dumps(changed))
        with pytest.raises(ValueError, match='Raw'):
            run_analysis('preview', args)
    source.write_bytes(original_report)
    args['report_sha256'] = row['report_sha256']
    calls = []
    def fake(sheet,model,*,authorized_sha256,effort,fit,checkpoint):
        assert sha(sheet)==authorized_sha256==preview['sheet_sha256']
        assert effort=='high' and fit==preview['fit'] and max(fit)<min(preview['holdout'])
        calls.append(model)
        if len(calls)==1:
            run_analysis('cancel',dict(args,output=str(sheet.parent)))
            checkpoint()
        detected = [(project_points(None,None,np.array(report['frames'][i]['q'])+.06)/[.64,.48]).tolist() for i in fit]
        if native_pose:
            detected = [actual[i+1] for i in fit]
        return dict(model=model,usable=True,reason='모의 관측 · Sim보다 오른쪽으로 이동한 관절 중심을 검출했습니다.',
                    proposal='검증 자세에서도 같은 오차가 감소하는지 확인하세요.',joints=detected)
    monkeypatch.setattr(video,'_codex',fake)
    from robot_learning_workbench.cli import main
    from contextlib import redirect_stdout
    from io import StringIO
    def cli(action,*params):
        stream = StringIO()
        with redirect_stdout(stream):
            assert main(['p2',action,str(folder),*params]) == 0
        return json.loads(stream.getvalue())
    assert cli('history')[0]['status']=='complete'
    preview = cli('preview')
    out = Path(preview['output'])
    assert not calls and out.parent==folder/'analyses'
    assert history()[0]['analyses'][0]['status']=='preview'
    accepted = dict(args | preview,model='fixture-astra',effort='high')
    consent = ['p2','analyze',str(folder),'--attempt',out.name,'--model','fixture-astra',
               '--effort','high','--review-sha256',preview['sha256']]
    assert main(consent)==2 and not calls
    assert main(consent+['--approve-sheet',preview['sheet_sha256']])==2
    assert calls==['fixture-astra']
    assert history()[0]['analyses'][0]['status']=='cancelled'
    assert (out/'index.html').is_file() and (out/'execution.log').is_file()
    retry = dict(args,output=str(out))
    retried = run_analysis('preview',retry)
    assert retried['output']==str(out)
    accepted['sha256'] = retried['sha256']
    prior_preview = (out/'review.json').read_bytes()
    original_fit = video._fit
    def fail(*a,**kw):
        raise RuntimeError('fixture interrupted')
    monkeypatch.setattr(video,'_fit',fail)
    with pytest.raises(RuntimeError,match='fixture interrupted'):
        run_analysis('analyze',accepted)
    assert 'fixture interrupted' in (out/'index.html').read_text()
    assert run_analysis('rebuild',retry)['path']==str(out/'index.html')
    cached = run_analysis('preview',retry)
    assert cached['has_response']
    accepted['sha256'] = cached['sha256']
    # A stale preview has the same recording and image hashes but no model response.
    # A cached-only resume must not send the sheet again.
    reviewed = (out/'review.json').read_bytes()
    (out/'review.json').write_bytes(prior_preview)
    with pytest.raises(ValueError,match='변경'):
        run_analysis('analyze',accepted)
    assert len(calls)==2 and (out/'review.json').read_bytes()==prior_preview
    (out/'review.json').write_bytes(reviewed)
    monkeypatch.setattr(video,'_fit',original_fit)
    result = cli('resume','--attempt',out.name)
    assert result['candidate_sha256']
    if native_pose:
        assert result['offsets'][0]==pytest.approx(.06,abs=.015)
    else:
        assert len(result['held_axes'])==4
    assert result['can_approve'] and len(calls)==2 and result['scores']['validation_stats']['count']==3
    assert result['scores']['validation_stats']['after']['p95']<result['scores']['validation_stats']['before']['p95']
    before = (out/'index.html').read_bytes()
    assert b'<script>' not in before
    escaped = tmp_path/'escaped'
    escaped.mkdir()
    video.rebuild_report(escaped,dict(result,reason='<script>never()</script>',html_sha256=None))
    assert '&lt;script&gt;' in (escaped/'index.html').read_text()
    (out/'index.html').unlink()
    assert run_analysis('rebuild',retry)['path']==str(out/'index.html')
    assert (out/'index.html').read_bytes()==before
    report_path = out/'index.html'
    original_stat = report_path.stat()
    assert run_analysis('rebuild',retry)['html_sha256']==sha(report_path)
    assert report_path.stat().st_ino==original_stat.st_ino and report_path.stat().st_mtime_ns==original_stat.st_mtime_ns
    report_path.write_bytes(b'<script>tampered()</script>')
    with pytest.raises(ValueError,match='변경'):
        run_analysis('rebuild',retry)
    assert report_path.read_bytes()==b'<script>tampered()</script>'
    report_path.write_bytes(before)
    relocated = tmp_path/'moved'
    shutil.copytree(folder,relocated)
    import re
    index = relocated/'analyses'/out.name/'index.html'
    for path in re.findall(r'(?:href|src)="([^"]+)"',index.read_text()):
        assert not Path(path).is_absolute() and (index.parent/path).is_file()
    # Legacy manifests have no session ID, unit markers or per-frame render copy.
    if not native_pose:
        legacy = folder.with_name('p2_legacy')
        legacy.mkdir()
        old = {k:v for k,v in report.items() if k in ('schema','binding','paths','mapping','scene','frames',
                                                       'joints','inputs','videos')}
        old['frames']=[{k:v for k,v in row.items() if k not in ('pair_id','skew_ms','sim_q')}
                       for row in report['frames']]
        write(legacy/'session-report.json',old)
        for name in ('side.mp4','sim_side.mp4'):
            shutil.copy2(folder/name,legacy/name)
        legacy_args = dict(args,folder=str(legacy),report_sha256=sha(legacy/'session-report.json'))
        assert run_analysis('preview',legacy_args)['fit']==preview['fit']
        for name,status in [('p2_interrupted','incomplete'),('p2_corrupt','damaged')]:
            partial = folder.with_name(name)
            partial.mkdir()
            write(partial/'session-report.json',dict(report,session_id=name,status='incomplete',
                                                    duration_s='bad' if name=='p2_corrupt' else 1.))
            assert next(r for r in history() if Path(r['folder'])==partial)['status']==status
        assert next(r for r in history() if Path(r['folder'])==folder)['status']=='complete'
    new = run_analysis('preview',args)
    assert new['output']!=str(out) and len(next(r for r in history() if Path(r['folder'])==folder)['analyses'])==2
    blocked = dict(args | new,model='fixture-astra',effort='high')
    sheet = Path(new['output'])/'fit.png'
    sheet.write_bytes(b'changed')
    with pytest.raises(ValueError,match='변경'):
        run_analysis('analyze',blocked)
    assert len(calls)==2
    assert source.read_bytes()==original_report
    with pytest.raises(ValueError,match='변경'):
        run_analysis('preview',{**args,'report_sha256':'stale'})
    assert result['sag']==[0.]*5 and len(result['scores']['validation'])==3
    check = Path(result['output'])/'check.png'
    proof = check.read_bytes()
    check.write_bytes(b'changed')
    request = dict(args,publish=True,output=result['output'],sha256=result['sha256'])
    original = sha(project.root/'project.yaml')
    with pytest.raises(ValueError,match='변경'):
        run_analysis('approve',request)
    assert sha(project.root/'project.yaml')==original
    check.write_bytes(proof)
    from robot_learning_workbench.ui.session_operations import real_sim_setup, calibration_options
    candidate = cli('approve','--attempt',out.name,'--review-sha256',result['sha256'])
    assert not candidate['published'] and sha(project.root/'project.yaml')==original
    assert any(option['p2'] and option['path']==candidate['path'] for option in calibration_options(workspace))
    assert cli('rebuild','--attempt',out.name)['path']==str(out/'index.html')
    side = folder/'side.mp4'
    original_video = side.read_bytes()
    side.write_bytes(original_video+b'x')
    with pytest.raises(ValueError,match='변경'):
        run_analysis('rebuild',retry)
    side.write_bytes(original_video)
    single = workspace/'devices/precision-followerTrue/capture.yaml'
    assert 'leader_device_profile' in read(single)['inputs'] and 'leader_calibration_profile' not in read(single)['inputs']
    observe = real_sim_setup(workspace,project.root,scene,'mujoco',calibration_configuration=single,enabled=False)
    write(recipe,observe['recipe'])
    assert 'leader_device_profile' not in prepare_recipe(read_recipe(recipe)).resolved_inputs
    for p2, enabled in [(None,False),(None,True),(candidate['path'],True)]:
        direct = real_sim_setup(workspace,project.root,scene,'mujoco',
                                calibration_configuration=str(cfg),p2_configuration=p2,enabled=enabled)
        write(recipe,direct['recipe'])
        prepared = prepare_recipe(read_recipe(recipe))
        entry = prepared.resolved_inputs['calibration_set']
        assert entry['selection']=='explicit'
        from robot_learning_workbench import cli as cli_module
        from robot_learning_workbench.ui import operations
        from robot_learning_workbench.robot import session_devices
        with monkeypatch.context() as offline:
            offline.setattr(cli_module,'prepare',lambda *a,**kw: prepared)
            offline.setattr(session_devices,'construct',lambda plan:({'follower':follower},{},None))
            assert operations.prepared(str(recipe),'')['state']=='runtime_ready'
        assert entry['correction']==('forward' if p2 else ('unselected' if enabled else 'disabled'))
        assert bool(prepared.resolved_inputs.get('device_effective_calibration'))==bool(p2)
        if not enabled and not native_pose:
            # Use the normal Teleop writer against the prepared Scene and real
            # sealed calibration fixture, then reopen it via the offline CLI.
            clock = [1_000_000_000]
            rec = video.TeleopRecording(prepared,wrist=False,clock=lambda:clock[0])
            try:
                for i,row in enumerate(report['frames']):
                    clock[0] += 800_000_000
                    stamp = dict(monotonic_ns=clock[0])
                    q = row['q']
                    feedback = dict(q_measured=q,raw=row['raw'],timestamp_ns=clock[0],
                                    feedback_interval=dict(start=stamp,end=stamp))
                    packet = dict(sequence=i,read_start=stamp,read_end=stamp,rgb=frame(q[0]+.06))
                    live = dict(id=str(i),generation=i+1,applied_sim_joint_rad=q)
                    render = SimpleNamespace(last_live=live,last_live_images={'side':frame(q[0])})
                    until = time.monotonic()+5
                    while rec.queue.full() and rec.worker.is_alive() and time.monotonic()<until:
                        time.sleep(.002)
                    rec.capture(str(i),feedback,{'side':packet},None,render)
                clock[0] = rec.start+20_000_000_000
                rec.capture(None,None,None,None,None)
            finally:
                rec.finish('incomplete')
                rec.worker.join(20)
            assert rec.status=='completed' and len(rec.frames)==24,rec.error
            stream = StringIO()
            with redirect_stdout(stream):
                assert main(['p2','preview',str(rec.folder)])==0,stream.getvalue()
            chosen = json.loads(stream.getvalue())
            assert len(chosen['fit'])==6 and len(chosen['holdout'])==3
            assert max(chosen['fit'])<16<=min(chosen['holdout']) and len(calls)==2
    assert sha(project.root/'project.yaml')==original
    if not native_pose:
        from robot_learning_workbench.recipe import verify_prepared_inputs, RecipeError
        policy = tmp_path/'policy'
        write(policy/'config.json',{})
        def direct_plan(mode, p2_path):
            execution = dict(episodes=1)
            fields = dict(scene=str(scene),calibration_configuration=str(cfg))
            if p2_path:
                fields['p2_configuration'] = p2_path
            if mode=='source':
                write(recipe,dict(schema_version=1,stage='source',engine='mujoco',inputs=fields,
                                  execution=execution,output=dict(directory=mode)))
            else:
                write(recipe,dict(schema_version=1,stage='real_evaluation',inputs=dict(fields,policy=str(policy)),
                      execution=dict(execution,mode=mode,enable_motion=mode=='execute'),output=dict(directory=mode)))
            plan = prepare_recipe(read_recipe(recipe))
            verify_prepared_inputs(plan)
            return plan
        source = direct_plan('source',candidate['path'])
        assert pipeline_joint_adapter(source)[1]['enabled']
        assert direct_plan('observe_only',None).resolved_inputs['calibration_set']['correction']=='unselected'
        for mode in ('gripper_once','execute'):
            with pytest.raises(RecipeError,match='역변환'):
                direct_plan(mode,candidate['path'])
            with pytest.raises(RecipeError,match='승인된'):
                direct_plan(mode,None)
        checked = cli('approve','--attempt',out.name,'--review-sha256',result['sha256'],'--approve-inverse')
        for mode in ('gripper_once','execute'):
            live_plan = direct_plan(mode,checked['path'])
            assert live_plan.resolved_inputs['calibration_set']['correction']=='forward_inverse'
            if mode=='gripper_once':
                from robot_learning_workbench.robot.configuration import prepare_gripper_command
                assert not prepare_gripper_command(follower,live_plan)['motion_approved']
        assert sha(project.root/'project.yaml')==original
    from real2sim_builder import export as builder_export
    def broken_publish(*a,**kw):
        raise RuntimeError('sealing interrupted')
    with monkeypatch.context() as ctx:
        ctx.setattr(builder_export,'publish_calibration_revision',broken_publish)
        with pytest.raises(RuntimeError,match='sealing interrupted'):
            run_analysis('approve',request)
        assert sha(project.root/'project.yaml')==original
    saved = run_analysis('approve',request)
    assert bound_configuration(project.root,workspace)==Path(saved['path'])
    from robot_learning_workbench.robot.registration import recent_device_configuration
    assert recent_device_configuration(workspace)==Path(saved['path'])
    assert not read_set(saved['path'])['effective']['inverse_approved']
    assert (project.root/'exports'/saved['revision']/'scene.json').is_file()
    reopened = resolve_registered_pose(Project(project.root),project.root/'exports'/saved['revision']/'scene.json',
                                       'mujoco',with_calibration=True)
    assert reopened[2]==saved['calibration'] and reopened[3]==read_set(saved['path'])['effective_sha256']
    published = [a for r in history() for a in r['analyses'] if a.get('status')=='published']
    assert len(published)==1 and not published[0]['can_approve'] and not published[0]['can_resume']
    with pytest.raises(ValueError,match='변경'):
        run_analysis('approve',request)


def test_calibration_review_rejects_returned_poses_mislabeled_frames_and_camera_motion():
    from robot_learning_workbench.robot import p2_video as video
    rows = [dict(frame=i, sequence=i+1, camera_ns=i, position_ns=i+1, q=[i*.03]+[0.]*5) for i in range(24)]
    for i in range(16,24):
        rows[i]['q'] = rows[0]['q']
    with pytest.raises(ValueError,match='중복'):
        video._samples(rows)
    fit = [0,3,6,9,12,15]
    frames = [dict(frame=i,joints=[[500,500]]*6,confidence=[1.]*6) for i in fit]
    response = dict(usable=True,alignment='camera',reason='stationary base moved',proposal='refit camera',frames=frames)
    assert not video._read_model_observations(response,'mock',fit)['usable']
    with pytest.raises(ValueError,match='프레임'):
        video._read_model_observations(dict(response,frames=frames[::-1]),'mock',fit)
    frames[3]['confidence'][0] = 1.01
    with pytest.raises(ValueError,match='신뢰도'):
        video._read_model_observations(response,'mock',fit)
    marks = {i:[[320.,240.]] for i in fit}
    observations = {i:{0:np.array([332.,240.])} for i in fit}
    assert video._base_alignment(marks,observations)['mismatch']
    from robot_learning_workbench.ui.session_operations import execute
    with pytest.raises(ValueError,match='Unknown session'):
        execute('session_effective_profile_approve',{})


def test_calibration_review_folder_replacement_cannot_publish_late_results(tmp_path):
    from robot_learning_workbench.robot import p2_video as video
    attempt = tmp_path/'analyses'/'trial'
    attempt.mkdir(parents=True)
    with pytest.raises(ValueError,match='교체'):
        with video._attempt(attempt,{}) as checkpoint:
            attempt.rename(attempt.with_name('old'))
            attempt.mkdir()
            checkpoint()
    assert not list(attempt.iterdir())
