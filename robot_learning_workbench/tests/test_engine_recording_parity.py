"""Cross-engine recording and native package integration contracts."""

import numpy as np
import pytest
import shutil

from dataclasses import replace
from pathlib import Path
from real2sim_builder import agent_workspace, automation
from real2sim_builder.cameras import mujoco_intrinsics, package_rectification, rectify_rgb
from real2sim_builder.candidate import Candidate
from real2sim_builder.evidence import load_robot_rig
from real2sim_builder.files import read, sha, write
from robot_learning_workbench import recipe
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
    native_from_raw,
)
from robot_learning_workbench.robot.capture import snapshot_state
from robot_learning_workbench.robot.configuration import create_leader, follower_observation
from robot_learning_workbench.robot.effective_profile import (
    _gravity_identity,
    approve_device_profile,
    pipeline_joint_adapter,
)
from robot_learning_workbench.robot.snapshots import SnapshotStore
from robot_learning_workbench.ui.operations import prepared
from test_calibration_contract import bound, device_profile_fixture, OLD
from test_mujoco_model import export_registration_export_project as export_project
from test_recipe_preparation import scene, source_doc
from types import SimpleNamespace, SimpleNamespace as NS


# Agent mujoco pipeline

@pytest.mark.parametrize('with_isaac', [True])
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


# Isaac workflows

def test_native_camera_steps_store_equal_observation_keys_in_both_engines(tmp_path):
    from robot_learning_workbench.data import native
    from robot_learning_workbench.engines.isaac import source as isaac
    from robot_learning_workbench.engines.mujoco import source as mujoco

    policy_keys=[]
    for name,source,dtype in [('mujoco',mujoco,np.float64),('isaac',isaac,np.float32)]:
        with native.NativeRun(tmp_path/name,{'stage':'source','engine':name}) as owner:
            segment=owner.segment('two-steps')
            episode=native.native_api()[0]()
            q=np.arange(6,dtype=dtype)
            for tick in range(2):
                source.record_frame(episode,dict(joint_positions=q,joint_velocities=q+tick+.5,
                    eef_pose=np.eye(4),object_poses={}),np.eye(4),q,time_s=tick/30,base=np.eye(4))
            segment.write_episode(episode,episode_id='demo');segment.commit()
        saved=native.load_catalog(owner.root).episodes[0]
        handler=native.open_native(saved)
        try:policy=handler.load_episode(saved.key,'cpu').data['obs']['policy']
        finally:handler.close()
        policy_keys.append(set(policy))
        velocities=policy['joint_vel'].numpy()
        assert velocities.dtype==dtype
        np.testing.assert_array_equal(velocities,np.stack([q+.5,q+1.5]))
    assert policy_keys[0]==policy_keys[1]=={'ee_state','joint_pos','joint_vel'}


# Source function contract

@pytest.fixture
def plans(tmp_path,monkeypatch,scene):
    import uuid,sys
    from robot_learning_workbench.tasks.registry import load_registry
    name='source_contract_'+uuid.uuid4().hex;path=tmp_path/(name+'.py')
    path.write_text('''from dataclasses import dataclass
from robot_learning_workbench.tasks.registry import FunctionSpec
from robot_learning_workbench.tasks.pick_place import SignalValue
@dataclass(frozen=True)
class Params:
 threshold:float=.2
def metric(sample,*,params):return {'threshold':params.threshold,'tick':sample['tick']}
class Tracker:
 def __init__(self,p,dt):self.p=p;self.dt=dt
 def update(self,sample):
  assert self.dt==sample['dt_s']
  return SignalValue(sample['tick']>=self.p.threshold,sample['tick'],sample['phase'],{})
def tracker(*,params,episode):return Tracker(params,episode['control_dt_s'])
FUNCTIONS={'contract.metric':FunctionSpec(kind='metrics',stages={'source'},engines={'independent'},params_type=Params,callable=metric),
 'contract.tracker':FunctionSpec(kind='tracker',stages={'source'},engines={'independent'},params_type=Params,callable=tracker,bindings={'source':{'phase':'pre_step'}})}
''')
    monkeypatch.syspath_prepend(str(tmp_path));tasks=load_registry(('robot_learning_workbench.tasks.placement',name))
    def build(threshold):
        functions={'metrics':{'function':'contract.metric','params':{'threshold':threshold}},
                   'signals':{'seen':{'function':'contract.tracker','params':{'threshold':threshold}}}}
        return recipe.prepare_recipe(source_doc(tmp_path,functions=functions),scene=scene,tasks=tasks,inputs={})
    yield build
    sys.modules.pop(name,None)

def _contract(plan,engine,tmp_path,monkeypatch):
    if engine=='mujoco':
        from robot_learning_workbench.engines.mujoco.source import execution_contract
        from robot_learning_workbench.engines.mujoco.model import ModelConfig
        return execution_contract(plan,NS(model_sha256='a'*64,urdf_sha256='b'*64,dynamic_objects=('cube_red',)),ModelConfig((0.,)*6,('cube_red',),{}))
    from robot_learning_workbench.engines.isaac import source,env_cfg
    urdf=tmp_path/'model.urdf';urdf.write_text('<robot name="synthetic"><link name="base"/></robot>')
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *a:{'robot_urdf':urdf})
    monkeypatch.setattr(source,'model_identity',lambda *a:'a'*64)
    from robot_learning_workbench.robot.calibration import JOINTS
    package=NS(scene={**plan.scene.scene,'robot':{**plan.scene.scene['robot'],'joint_order':list(JOINTS)}},calibration=plan.scene.calibration)
    return source.execution_contract(replace(plan,engine='isaac',scene=package),{'active_object_ids':['cube_red']})

def test_shared_source_contract_keeps_legacy_gripper_units_per_stage(tmp_path, monkeypatch, plans):
    source = plans(.2)
    mujoco = _contract(source, 'mujoco', tmp_path, monkeypatch)
    isaac = _contract(source, 'isaac', tmp_path, monkeypatch)
    assert mujoco['recording'] == isaac['recording']
    assert mujoco['recording']['collection_units'] == ['rad'] * 5 + ['fraction']
    assert mujoco['recording']['joint_targets_role'] == 'applied'
    assert mujoco['recording']['collection_gripper_projection'] == 'legacy_clipped_fraction'

    downstream = replace(source, stage='datagen')
    mujoco = _contract(downstream, 'mujoco', tmp_path, monkeypatch)
    isaac = _contract(downstream, 'isaac', tmp_path, monkeypatch)
    assert 'collection_gripper_projection' not in mujoco['recording']
    assert 'collection_gripper_projection' not in isaac['recording']
    assert {key: value for key, value in mujoco['recording'].items()
            if not key.startswith('collection_')} == isaac['recording']


# Task objects

def test_script_creation_list_overrides_engine_template_in_both_engines():
    from robot_learning_workbench.engines.mujoco.source import resolved_model_config
    from robot_learning_workbench.engines.isaac.source import settings_for
    objects={name:{'role':'task_object','spawn':'recipe'}for name in('red','blue','green')}
    for engine in('mujoco','isaac'):
        settings=dict(active_object_ids=['red','blue','green'],initial_joint_rad=[0.]*6,object_physics={})
        if engine=='isaac':settings['isaac']=dict(physics_timestep_s=1/300,decimation=10)
        plan=SimpleNamespace(engine=engine,stage='source',scene=SimpleNamespace(scene={'objects':objects}),object_order=('blue',),input_documents={'engine_config':settings},effective_settings={'execution':{}})
        resolved=resolved_model_config(plan)if engine=='mujoco'else settings_for(plan)
        assert list(resolved.active_object_ids if engine=='mujoco'else resolved['active_object_ids'])==['blue']
        replay=resolved_model_config(plan,settings)if engine=='mujoco'else settings_for(plan,settings)
        assert list(replay.active_object_ids if engine=='mujoco'else replay['active_object_ids'])==['red','blue','green']
        settings['active_object_ids'].append('unknown')
        with pytest.raises(ValueError):resolved_model_config(plan)if engine=='mujoco'else settings_for(plan)
