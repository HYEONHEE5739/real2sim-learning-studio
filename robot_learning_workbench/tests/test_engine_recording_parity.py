"""Cross-engine recording and native package integration contracts."""

from robot_learning_workbench.data import native as n
from mujoco_fixture import plans
import numpy as np
import pytest

from dataclasses import replace
from pathlib import Path
from real2sim_builder import agent_workspace, automation
from real2sim_builder.cameras import mujoco_intrinsics, package_rectification
from real2sim_builder.candidate import Candidate
from real2sim_builder.files import read, sha, write
from robot_learning_workbench import recipe
from robot_learning_workbench.recipe import (
    prepare_recipe,
    read_recipe,
    RecipeError,
)
from robot_learning_workbench.robot.calibration import JOINTS
from authoring_fixture import CURRENT
from authoring_fixture import scene
from types import SimpleNamespace, SimpleNamespace as NS


# Agent mujoco pipeline

@pytest.mark.parametrize('with_isaac', [False,True])
def test_agent_export_opens_real_sim_source_and_real_eval(tmp_path, monkeypatch, with_isaac):
    import mujoco
    from authoring_fixture import native_project, measured_pair
    from real2sim_builder import export
    from real2sim_builder.project import Project
    from real2sim_builder.device_calibration import configuration_mapping
    from scene_contract.package import load_scene, execution_profile
    from robot_learning_workbench.engines.mujoco.model import ModelConfig, build_model
    from robot_learning_workbench.robot.registration import bind_configuration
    from robot_learning_workbench.robot.scene_render import SceneView
    from robot_learning_workbench.ui.session_operations import real_sim_setup

    workspace, project, _ = native_project(tmp_path)
    nominal = project.root/project.scene['robot_model']['path']
    configuration = measured_pair(workspace,monkeypatch,model=nominal)
    bind_configuration(project.root,configuration,workspace)
    project = Project(project.root)
    scene = project.scene
    mapping = configuration_mapping(configuration)
    scene['robot_model']['mapping'] = mapping
    for cam in scene['cameras']:
        cam['distortion']['value']=[-.16,.02,.003,-.002,0.]
    assert agent_workspace.bind_device_joint_calibration(project,scene) is None
    project.save_scene(scene)
    candidate = Candidate.create(project,'auto_001')
    write(candidate.root/'metrics.json',dict(images=[],input_signature=project.signature(scene),passed=False))
    q = np.zeros(6)
    if with_isaac:
        from real2sim_builder.exporters.isaac_robot import author_articulation
        asset = author_articulation(nominal,tmp_path/'arm.usdc',nominal_sha=sha(nominal))
        resolver = export.resolve_isaac_robot_asset
        monkeypatch.setattr(export,'resolve_isaac_robot_asset',
            lambda p,s,r=None: resolver(p,s,r) if r else asset)
    monkeypatch.setattr(agent_workspace,'run_workspace',lambda *args,**kwargs:
        dict(status='DRAFT_READY',selected_checkpoint='fitting/checkpoint_001',needs=[]))
    monkeypatch.setattr(automation,'agent_export_inputs',lambda *args:({'initial_joint_rad':q.tolist()},()))
    automatic = automation.reconstruct(project,candidate=candidate.name,config={})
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
    setup=real_sim_setup(workspace,project.root,path,'mujoco')
    SceneView(path,'mujoco',setup['recipe']['inputs']['engine_config'],mapping)

    source_recipe=tmp_path/'source.yaml'
    write(source_recipe,dict(schema_version=1,stage='source',engine='mujoco',inputs={'scene':str(project.root)},
                            execution={'episodes':1},output={'directory':'new-source'}))
    plan=prepare_recipe(read_recipe(source_recipe))
    assert plan.scene.identity == package.identity
    assert 'leader_calibration_profile' in plan.resolved_inputs
    assert 'device_effective_calibration' not in plan.resolved_inputs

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
        pose_settings = execution_profile(Path(expected_pose.resolved_inputs['engine_config']['path']),'isaac','pose')
        assert execution_inputs(package,pose_settings,projection_adapter=True)['profile']['cameras']['wrist']
        with pytest.raises(ValueError, match='Task Physics'):
            execution_inputs(package, pose_settings)
        isaac_source = read(source_recipe)
        isaac_source['engine'] = 'isaaclab'
        write(tmp_path / 'isaac-source.yaml', isaac_source)
        isaac_plan = prepare_recipe(read_recipe(tmp_path / 'isaac-source.yaml'))
        assert isaac_plan.scene.identity == package.identity

        # Refit uses the source's packaged bytes even after the companion is removed.
        source_scene, revision, code, reason = automation.pair_source(project, [], source_identity=asdict(package.identity))
        assert code is None, reason
        refit = Candidate.create(project, 'refit_001', source_scene=source_scene, source_revision=revision)
        refit_scene = refit.scene
        refit.save(refit_scene)
        write(refit.root / 'metrics.json', {'input_signature': project.signature(refit.scene), 'passed': False})
        native_options, required_files = automation.agent_export_inputs(project, refit.scene)
        asset.unlink()
        legacy = project.root/'exports/legacy-refit'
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
        assert prepare_recipe(read_recipe(pinned_recipe)).scene.identity == pinned_plan.scene.identity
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
        assert verify_package(legacy).identity == legacy_identity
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

    from checkpoint_fixture import official_checkpoint
    eval_recipe=tmp_path/'eval.yaml'
    for mode in ('observe_only','execute','gripper_once'):
        write(eval_recipe,dict(schema_version=1,stage='real_evaluation',
            inputs=dict(policy=str(official_checkpoint()),scene=str(path),calibration_configuration=str(configuration)),
            execution=dict(episodes=1,max_frames=1,mode=mode,enable_motion=mode=='execute'),
            output=dict(directory=mode)))
        if mode == 'observe_only':
            assert prepare_recipe(read_recipe(eval_recipe)).scene.identity == package.identity
        else:
            with pytest.raises(RecipeError,match='승인|보정'):
                prepare_recipe(read_recipe(eval_recipe))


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


def _contract(plan,engine,tmp_path,monkeypatch):
    if engine=='mujoco':
        from robot_learning_workbench.engines.mujoco.source import execution_contract
        from robot_learning_workbench.engines.mujoco.model import ModelConfig
        return execution_contract(plan,NS(urdf_path=CURRENT,dynamic_objects=('cube_red',)),ModelConfig((0.,)*6,('cube_red',),{}))
    from robot_learning_workbench.engines.isaac import source,env_cfg
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *a:{'robot_urdf':CURRENT})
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


@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_source_execution_binds_actual_function_parameters_for_every_input_kind(tmp_path,monkeypatch,plans,engine):
    plan=plans(.2);other=plans(.9);one=_contract(plan,engine,tmp_path,monkeypatch);two=_contract(other,engine,tmp_path,monkeypatch)
    assert one['source_functions']['metrics']['params']['threshold']==.2
    assert one['source_functions']['signals.seen']['params']['threshold']==.2
    assert n.semantic_identity(one)!=n.semantic_identity(two)
    # Real Source append accepts the identical producer, but never parameter drift.
    from checkpoint_fixture import episode
    root=tmp_path/'native'
    with n.NativeRun(root,one)as run:
        seg=run.segment('first');claim=run.claim_attempt(seg);seg.write_episode(episode(),episode_id='one');seg.record_attempt(claim,status='success',episode_id='one');seg.commit()
    before={p:p.read_bytes()for p in root.rglob('*')if p.is_file()}
    with pytest.raises(n.DataError,match='source_functions'):n.NativeRun(root,two,append=True)
    assert before=={p:p.read_bytes()for p in root.rglob('*')if p.is_file()}
    with n.NativeRun(root,one,append=True)as run:assert len(n.load_catalog(run.root).episodes)==1
