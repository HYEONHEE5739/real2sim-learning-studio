"""Mujoco model contracts and regressions."""

from mujoco_fixture import task_package, task_config
from authoring_fixture import export_project, native_project, _bind_synthetic_configuration
import copy
import hashlib
import inspect
import json
import mujoco
import os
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
from real2sim_builder.agent_workspace import bind_device_joint_calibration
from real2sim_builder.cameras import mujoco_intrinsics, package_rectification
from real2sim_builder.candidate import Candidate
from real2sim_builder.export import export_revision
from real2sim_builder.files import read, sha, write
from real2sim_builder.project import Project, value
from robot_learning_workbench.engines.mujoco import rendering
from robot_learning_workbench.recipe import (
    prepare_recipe,
    read_recipe,
    RecipeError,
)
from robot_learning_workbench.robot.calibration import EffectiveJointCalibration, JOINTS, PrecisionMapper
from robot_learning_workbench.robot.effective_profile import configuration_mapping, DeviceJointAdapter, pipeline_joint_adapter
from robot_learning_workbench.robot.registration import bind_configuration
from robot_learning_workbench.robot.render_transport import RenderProcess
from robot_learning_workbench.ui.operations import prepared
from robot_learning_workbench.ui.session_operations import execution_scenes, real_sim_setup
from scene_contract import package
from scene_contract.package import load_scene, execution_profile
from test_mujoco_workflows import marker_model
from types import SimpleNamespace


# Agent mujoco pipeline

# Export registration


def test_successful_builder_exports_register_distinct_scene_revisions_without_launching(tmp_path,monkeypatch):
    workspace,project=export_project(tmp_path)
    def no_launch(*args,**kwargs):raise AssertionError('Export/registration must not launch simulation or devices')
    monkeypatch.setattr(subprocess,'Popen',no_launch)
    identities=[]
    for revision in('review1','review2'):
        destination=project.root/'exports'/revision
        identities.append(export_revision(project,destination=destination,revision=revision,allow_unvalidated=True))
    records=read(project.root/'project.yaml').get('execution_packages',[])
    assert len(records)==2,'Successful Builder exports never reach the Real/Sim registry'
    for record,identity in zip(records,identities):
        assert (record['scene_id'],record['revision'])==(identity.scene_id,identity.revision)
        assert record['source_project_id']==project.info['id']
        assert not any(record['engine_profiles'].values())
        assert record['execution_readiness']['mujoco']['pose']=='BLOCKED'
        assert any('robot' in r.lower()for r in record['execution_readiness']['mujoco']['needs'])
    scenes=execution_scenes(workspace)['scenes']
    assert {r['revision']for r in scenes}=={'review1','review2'}
    assert all(r['name']=='Export review'and r['project_id']==project.info['id']and r['scene_id']==identities[0].scene_id for r in scenes)
    assert all(r['engines']==[]and r['reason']for r in scenes)

def test_failed_builder_export_does_not_register_or_replace_previous_revision(tmp_path,monkeypatch):
    from real2sim_builder import export as exporter
    workspace,project=export_project(tmp_path)
    export_revision(project,destination=project.root/'exports/good',allow_unvalidated=True)
    before=read(project.root/'project.yaml');package_before=(project.root/'exports/good/manifest.json').read_bytes()
    def fail(*args,**kwargs):raise OSError('controlled export failure')
    monkeypatch.setattr(exporter.usd,'export',fail)
    with pytest.raises(OSError,match='controlled export failure'):
        export_revision(project,destination=project.root/'exports/broken',allow_unvalidated=True)
    assert read(project.root/'project.yaml')==before and (project.root/'exports/good/manifest.json').read_bytes()==package_before
    assert not (project.root/'exports/broken').exists()

def test_catalog_checks_metadata_and_prepare_checks_the_selected_scene(tmp_path):
    from robot_learning_workbench.scene_preparation import registered_scene
    workspace, project = export_project(tmp_path)
    root = project.root / 'exports/review'
    identity = export_revision(project, destination=root, allow_unvalidated=True)
    manifest = root / 'manifest.json'
    manifest.write_text(manifest.read_text()+'\n')
    row, = execution_scenes(workspace)['scenes']
    assert row['asset_integrity'] == 'CHECKED_AT_PREPARE'
    assert registered_scene(project, identity.revision)[0].identity == identity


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

@pytest.mark.parametrize("external", [pytest.param(False, id="synthetic")] + (
    [pytest.param(True, id="local-model")] if os.getenv("REAL2SIM_MODEL_URDF") else []
))
def test_robot_compiler_keeps_calibrated_model_and_installs_finger_parts(tmp_path, external):
    from robot_learning_workbench.engines.mujoco.model import robot_xml,JOINTS
    fingers = ('gripper','jaw')
    if external:
        urdf = Path(os.environ['REAL2SIM_MODEL_URDF'])
        parts = Path(os.environ['REAL2SIM_FINGER_ASSETS'])
        convex = json.loads((parts/'finger_convex_parts.json').read_text())
        pads = json.loads((parts/'usd_contact_pads.json').read_text())
    else:
        _, project, _ = native_project(tmp_path)
        urdf = project.root/'input/robot.urdf'
        tetra = dict(vertices=[[0,0,0],[.025,.001,.001],[.001,.025,.001],[.001,.001,.025]],
                     faces=[[0,2,1],[0,1,3],[0,3,2],[1,2,3]])
        convex = dict(schema='so101.finger-convex-parts/1',meshes=[dict(link=n,collision_index=0,
                      source_sha256=sha(urdf.parent/'tetra.obj'),parts=[tetra]) for n in fingers])
        pads = dict(schema='so101.usd-contact-pads/1',pads=[dict(link=n,dimensions_m=[.01]*3,
                    T_link=np.eye(4),rgba=[1]*4,collision=True,dynamic_friction=.5) for n in fingers])
    node,limits=robot_xml(urdf,np.eye(4),convex,pads)
    model=mujoco.MjModel.from_xml_string(ET.tostring(node,encoding='unicode'))
    assert model.njnt==6 and model.nu==6 and len(limits)==6
    assert [model.joint(n).name for n in JOINTS]==list(JOINTS)
    parts = [model.geom(i) for i in range(model.ngeom) if '_part_' in model.geom(i).name and '_collision_' in model.geom(i).name]
    assert len(parts) == sum(len(mesh['parts']) for mesh in convex['meshes']) > 0
    assert all(part.contype == 2 for part in parts)
    for name in fingers:
        assert model.geom(name+'_contact_pad').contype==2
    assert not any('snapshot' in model.body(i).name for i in range(model.nbody))


def physics_config():
    from robot_learning_workbench.engines.mujoco.model import ModelConfig
    return ModelConfig(**task_config())


def test_dynamic_scene_binds_articulation_objects_and_live_wrist_camera():
    import mujoco
    from robot_learning_workbench.engines.mujoco.model import build_model,JOINTS
    package=load_scene(task_package()/'scene.json');model,bindings=build_model(package,physics_config());data=mujoco.MjData(model)
    assert model.nu==6 and len(bindings.joint_ids)==6 and bindings.dynamic_objects==('cube_red',)
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,'robot_base_0')==-1
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,'cube_blue')==-1
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,'cube_green')==-1
    assert len(bindings.finger_geom_ids)>=2 and model.camera('wrist').bodyid==model.body('robot_gripper').id
    assert model.opt.timestep==1/300 and bindings.decimation==10
    assert all(model.actuator_trnid[aid,0]==jid for jid,aid in zip(bindings.joint_ids,bindings.actuator_ids))
    assert bindings.urdf_path.is_relative_to(package.root)
    assert bindings.scene_identity==package.identity

@pytest.fixture
def engine():
    import mujoco
    from robot_learning_workbench.engines.mujoco.model import build_model
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    model,bindings=build_model(load_scene(task_package()/'scene.json'),physics_config());data=mujoco.MjData(model)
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

@pytest.mark.parametrize('field,value',[('model',{}),('mujoco_version','0'),('state_spec',0),('integration_state',[float('nan')])])
def test_incompatible_snapshot_rejected_without_changing_state(engine,field,value):
    from robot_learning_workbench.engines.mujoco.state import snapshot,restore_episode
    model,data,b=engine;before=snapshot(model,data,b);invalid=copy.deepcopy(before);invalid[field]=value
    with pytest.raises(ValueError):restore_episode(model,data,b,invalid)
    assert snapshot(model,data,b)==before

def test_actual_finger_and_table_contacts_and_invalid_reset_rollback(engine):
    import mujoco
    from robot_learning_workbench.engines.mujoco.state import snapshot,reset_object_poses,finger_contacts
    model,data,b=engine;before=snapshot(model,data,b)
    pose=np.eye(4);pose[:3,3]=data.geom_xpos[b.finger_geom_ids[0]]
    # Avoid coincident centres in mesh/box GJK.
    pose[0,3] += .008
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

def test_canonical_initial_pose_velocities_and_static_identity_restore(engine):
    from robot_learning_workbench.engines.mujoco.state import snapshot,restore_episode,read_sample
    from robot_learning_workbench.engines.mujoco.source import initial_arrays
    initial=initial_arrays(*engine)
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
    with pytest.raises(ValueError):build_model(load_scene(task_package()/'scene.json'),replace(physics_config(),**changes))

def test_moved_package_preserves_model_snapshot_and_replay(tmp_path):
    import shutil,mujoco
    from robot_learning_workbench.engines.mujoco.model import build_model
    from robot_learning_workbench.engines.mujoco.state import snapshot,restore_episode
    from robot_learning_workbench.engines.mujoco.control import step
    original=tmp_path/'original';shutil.copytree(task_package(),original)
    p=load_scene(original/'scene.json');cfg=physics_config();model,b=build_model(p,cfg);data=mujoco.MjData(model);restore_episode(model,data,b,None)
    step(model,data,b,b.initial_joint_rad);saved=snapshot(model,data,b)
    moved=tmp_path/'moved';original.rename(moved);new_model,new_b=build_model(load_scene(moved/'scene.json'),cfg);new_data=mujoco.MjData(new_model)
    assert new_b.urdf_path.relative_to(moved) == b.urdf_path.relative_to(original)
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
    cfg=replace(physics_config(),object_ids=('cube_red','cup_a'))
    package=load_scene(task_package()/'scene.json')
    with pytest.raises(ValueError,match='receptacles'):
        build_model(package,cfg)
    model,b=build_model(package,replace(cfg,object_ids=('cube_red','cup_a','cup_b')))
    assert 'cup_a' in b.object_body_ids and 'cup_b' in b.object_body_ids
    assert model.body('cup_a').jntnum==0
    with pytest.raises(ValueError):build_model(load_scene(task_package()/'scene.json'),replace(cfg,object_ids=('cup_a',)))

def test_canonical_restore_validates_static_pose_before_first_forward(engine):
    import mujoco
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    from robot_learning_workbench.engines.mujoco.source import initial_arrays
    initial=initial_arrays(*engine)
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
    assert set(record['engine_profiles']['mujoco'].values()) == {record['path']+'/execution_profiles.json'}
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
    from scene_contract.so101 import execution_urdf, joint_specs
    track={'scene_identity':asdict(package.identity),
           'kinematics':joint_specs(execution_urdf(package)),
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
    assert not any(record['engine_profiles'].values())
    assert record['engine_profiles'] == {}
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
    assert not any(record['engine_profiles'].values())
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
    assert 'code_files' not in plan.effective_settings
    process = RenderProcess(plan, mapping)
    try:
        deadline = time.monotonic() + 15
        process.observe([0.] * 6)
        while process.last_live is None:
            process.poll(); time.sleep(.01); assert time.monotonic() < deadline
        assert process.last_live['state_application'] == 'native_measured_joint_state'
        previous = process.last_live['id']
        process.observe([.1, 0., 0., 0., 0., 0.])
        while process.last_live['id'] == previous:
            process.poll(); time.sleep(.01); assert time.monotonic() < deadline
        assert process.last_live['applied_sim_joint_rad'] == [.1, 0., 0., 0., 0., 0.]
        assert set(process.last_live_images) == {'side','wrist'}
        assert all(image.shape == (480,640,3) for image in process.last_live_images.values())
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
    assert selected_state.scene_identity == state.scene_identity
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
    settings = tmp_path/'physics.json'
    write(settings, execution_profile(project.root/physics,'mujoco','physics'))
    data['inputs']['engine_config'] = str(settings)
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
from scene_contract.so101 import JOINTS, execution_urdf, joint_specs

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
    'kinematics': joint_specs(execution_urdf(package)),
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


def test_native_review_without_robot_reports_blocker_and_has_no_authored_fallback(tmp_path):
    _,project=export_project(tmp_path)
    package=project.root/'exports/native-review'
    export_revision(project,destination=package,allow_unvalidated=True)
    record=read(project.root/'project.yaml')['execution_packages'][0]
    assert not any(record['engine_profiles'].values())
    assert record['execution_readiness']['mujoco']['status']=='BLOCKED'
    assert any('robot' in reason.lower() for reason in record['execution_readiness']['mujoco']['needs'])
    assert read(package/'provenance.json')['validation']['passed'] is False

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
    settings=project.root/record['engine_profiles']['mujoco']['pose']
    assert execution_profile(settings, 'mujoco', 'pose')['simulation_mode']=='pose'
    view=SceneView(destination/'scene.json','mujoco',settings,mapping)
    with create_pose_renderer(view,tmp_path/'render') as renderer:
        import mujoco
        authored = mujoco.MjModel.from_xml_path(str(destination / 'scene.xml'))
        assert authored.nlight == renderer.model.nlight
        for attr in ('ambient', 'diffuse', 'specular'):
            np.testing.assert_array_equal(getattr(authored.vis.headlight, attr), getattr(renderer.model.vis.headlight, attr))
        monkeypatch.setattr(scene_module,'_convex_mesh',lambda *_:pytest.fail('Native frame performed full Builder asset hashing'))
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
        # A live renderer uses its loaded model. The next preparation checks presence.
        (destination/view.package.scene['robot']['asset_path']).unlink()
        renderer.render([0.]*6)
    with pytest.raises(ValueError, match='missing'):
        SceneView(destination/'scene.json','mujoco',settings,mapping)

def test_new_native_physics_has_actual_steps_gravity_contacts_and_joint_error(tmp_path):
    from robot_learning_workbench.robot.scene_render import SceneView,create_renderer
    _,project,mapping=native_project(tmp_path)
    destination=project.root/'exports/native-physics'
    export_revision(project,destination=destination,allow_unvalidated=True,
        native_options={'initial_joint_rad':[0.]*6})
    record=read(project.root/'project.yaml')['execution_packages'][0]
    assert record['execution_readiness']['mujoco']['physics']=='READY'
    settings=project.root/record['engine_profiles']['mujoco']['physics']
    view=SceneView(destination/'scene.json','mujoco',settings,mapping,mode='physics')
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
    plan.input_documents['engine_config']=execution_profile(project.root/record['engine_profiles']['mujoco']['physics'],'mujoco','physics')
    assert resolved_model_config(plan).active_object_ids==['block']
    plan.input_documents['engine_config']=execution_profile(project.root/record['engine_profiles']['mujoco']['pose'],'mujoco','pose')
    with pytest.raises(ValueError,match='[Pp]ose|[Pp]hysics'):
        resolved_model_config(plan)

def test_workspace_physics_selectors_use_physics_profile_while_realsim_keeps_pose(tmp_path):
    from robot_learning_workbench.ui.pipeline_inputs import scenes
    from robot_learning_workbench.ui.session_operations import real_sim_setup
    from robot_learning_workbench.scene_preparation import source_inputs
    from robot_learning_workbench.robot.registration import bind_configuration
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

def test_registered_usda_asset_in_pose_and_physics(tmp_path, monkeypatch):
    from real2sim_builder.object_assets import register_object_asset
    monkeypatch.syspath_prepend(Path(__file__).resolve().parents[2]/'real2sim_builder/tests')
    from scene_fixture import asset_fixture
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
        view=SceneView(package/'scene.json','mujoco',project.root/path,mapping,mode=mode)
        with renderer_cls(view,tmp_path/mode) as renderer:
            result=renderer.render([0.]*6)
            assert set(result['images'])=={'side','wrist'}
            assert (result['physics_steps']>0)==(mode=='physics')



# Pipeline effective calibration


def test_pipeline_uses_only_declared_scene_correction(tmp_path):
    from types import SimpleNamespace
    from robot_learning_workbench.robot.effective_profile import FILENAME, pipeline_profile

    package = SimpleNamespace(root=tmp_path, scene={}, files=())
    (tmp_path / FILENAME).write_text('{}')
    assert pipeline_profile(package) is None
    package.files = (SimpleNamespace(path=FILENAME),)
    assert pipeline_profile(package) == (tmp_path / FILENAME, 'scene')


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
    from authoring_fixture import snapshot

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
    referenced = read(dest/'provenance.json')['input_signature']['files']
    for image in project.evidence['images']:
        assert referenced[image['path']] == image['sha256']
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

def test_invalid_manifest_does_not_poison_the_list(exported_scene):
    workspace, _, destination, _ = exported_scene
    assert execution_scenes(workspace)["scenes"]
    (destination / "manifest.json").write_text("{")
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
    # Remove one required asset while leaving catalog metadata intact.
    asset = next(row for row in read(destination / "manifest.json")["files"] if row["path"].endswith(".usda"))
    path = destination / asset["path"]
    path.unlink()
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
    from authoring_fixture import snapshot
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


def _p2_checkpoint(source, root, monkeypatch):
    """Persist the same proof through Native, official Dataset and a sealed, untrained Policy."""
    from types import SimpleNamespace
    from checkpoint_fixture import _write_native
    from checkpoint_fixture import _tiny_checkpoint, _ui_config, _official_validate
    from robot_learning_workbench.data import lerobot
    from robot_learning_workbench.data.video import AsyncVideoWriter
    from robot_learning_workbench.engines import common
    from robot_learning_workbench.learning.policy import checkpoint_record, seal_checkpoint
    from robot_learning_workbench.recipe import _plain

    from scene_contract.so101 import execution_urdf
    urdf = execution_urdf(source.scene)
    model = dict(engine='mujoco', robot_model=urdf, model_config={})
    execution = common.source_execution_contract(source, **model, active_objects=(), joint_order=JOINTS)
    source_data = _write_native(root/'source-data',execution)
    options = _plain(source.effective_settings)
    options['execution']['mode'] = 'automatic'
    annotated = common.annotation_execution_contract(replace(source, effective_settings=options), source_data, **model)
    demos = _write_native(root/'annotations',annotated)
    pool = SimpleNamespace(episode_ids=['ep0','ep1'], env_cfg=SimpleNamespace(subtask_configs={}))
    base = dict(execution)
    base['execution_basis'] = {**base['execution_basis'], 'device': 'new'}
    generated = common.generation_execution(source, base, demos, pool, SimpleNamespace(identity={'solver':'pinocchio_dls'}),
                                            dict(seed=3,target_successes=2,max_attempts=2))
    media = {}
    for name in ('side','wrist'):
        media[name] = root/(name+'.mp4')
        writer = AsyncVideoWriter(media[name],width=640,height=480)
        try:
            for i in range(3):
                writer.write(np.full((480,640,3),10+i,np.uint8))
        finally:
            writer.close()
    generated_data = _write_native(root/'generated',generated,media=media)
    dataset = lerobot.materialize(generated_data.root,root/'dataset',task='pick red cube')
    requested = _ui_config(dataset,root/'training')
    resolved = _official_validate(requested,root/'request/train_config.json',monkeypatch)
    checkpoint = _tiny_checkpoint(root/'model/000001',resolved)
    seal_checkpoint(checkpoint,dataset=dataset,config=requested)
    contract = checkpoint_record(checkpoint)['control_contract']
    assert contract == lerobot.control_contract(dataset)
    for catalog in (source_data,demos,generated_data):
        assert catalog.execution['execution_basis'] == contract['execution_basis']
    return contract


def _teleop_take(plan, rows, images, *, interval_ns):
    """Pass measured packets and already-rendered views through the actual video writers."""
    from robot_learning_workbench.robot import p2_video as video

    clock = [1_000_000_000]
    rec = video.TeleopRecording(plan,clock=lambda:clock[0])
    try:
        for i,row in enumerate(rows):
            clock[0] += interval_ns
            stamp = dict(monotonic_ns=clock[0])
            q = row['q']
            feedback = dict(q_measured=q,raw=row['raw'],timestamp_ns=clock[0],
                            feedback_interval=dict(start=stamp,end=stamp))
            real, sim = images(i,q)
            packets = {k:dict(sequence=i,read_start=stamp,read_end=stamp,rgb=image)
                       for k,image in real.items()}
            live = dict(id=str(i),generation=i+1,applied_sim_joint_rad=q)
            render = SimpleNamespace(last_live=live,last_live_images=sim)
            until = time.monotonic()+5
            while rec.queue.full() and rec.worker.is_alive() and time.monotonic()<until:
                time.sleep(.002)
            rec.capture(str(i),feedback,packets,None,render)
        assert rec.progress()['seconds']==len(rows)*interval_ns/1e9
        clock[0] += 100_000_000
        rec.finish('completed')
    finally:
        rec.finish('incomplete')
        rec.worker.join(20)
    assert rec.status=='completed' and len(rec.frames)==len(rows),rec.error
    return rec


def test_calibration_review_rejects_returned_poses_mislabeled_frames_and_camera_motion():
    from robot_learning_workbench.robot import p2_video as video
    from robot_learning_workbench.robot import recording_refit as refit
    rows = [dict(frame=i, sequence=i+1, camera_ns=i, position_ns=i+1, q=[i*.03]+[0.]*5) for i in range(24)]
    for i in range(16,24):
        rows[i]['q'] = rows[0]['q']
    with pytest.raises(ValueError,match='검증 자세'):
        video._samples(rows)
    fit = [0,3,6,9,12,15]
    frames = [dict(frame=i,joints=[[500,500]]*6,confidence=[1.]*6) for i in fit]
    response = dict(usable=True,alignment='camera',reason='stationary base moved',proposal='refit camera',frames=frames)
    assert not refit._read_model_observations(response,'mock',fit)['usable']
    with pytest.raises(ValueError,match='프레임'):
        refit._read_model_observations(dict(response,frames=frames[::-1]),'mock',fit)
    frames[3]['confidence'][0] = 1.01
    with pytest.raises(ValueError,match='신뢰도'):
        refit._read_model_observations(response,'mock',fit)
    marks = {i:[[320.,240.]] for i in fit}
    observations = {i:{0:np.array([332.,240.])} for i in fit}
    assert refit._base_alignment(marks,observations)['mismatch']
    from robot_learning_workbench.ui.session_operations import execute
    with pytest.raises(ValueError,match='Unknown session'):
        execute('session_effective_profile_approve',{})


def test_calibration_review_folder_replacement_cannot_publish_late_results(tmp_path):
    from robot_learning_workbench.robot import recording_refit as refit
    attempt = tmp_path/'recordings'/'take'
    attempt.mkdir(parents=True)
    with pytest.raises(ValueError,match='교체'):
        with refit._exclusive(attempt) as checkpoint:
            attempt.rename(attempt.with_name('old'))
            attempt.mkdir()
            checkpoint()
    assert not list(attempt.iterdir())


def test_recording_refit_reexports_cameras_and_only_forward_correction(tmp_path, monkeypatch):
    """Synthetic rig, real export, revised poses and optical offsets in both readers."""
    from contextlib import closing
    from real2sim_builder import codex_cli
    from real2sim_builder.calibration import markerless
    from real2sim_builder.export import publish_recording_revision, verify_package
    from robot_learning_workbench.robot import p2_video as video, pose_render
    from robot_learning_workbench.robot.effective_profile import pipeline_profile
    from robot_learning_workbench.scene_preparation import resolve_registered_pose
    from robot_learning_workbench.ui.session_operations import execute
    from scene_contract.effective_calibration import FILENAME
    from authoring_fixture import measured_pair

    workspace, project, _ = native_project(tmp_path, articulated=True)
    model = project.root/project.scene['robot_model']['path']
    cfg = measured_pair(workspace, monkeypatch, model=model)
    bind_configuration(project.root, cfg, workspace)
    project = Project(project.root)
    scene = project.scene
    mapping = configuration_mapping(cfg)
    scene['robot_model']['mapping'] = mapping
    for camera in scene['cameras']:
        camera['pose']['provenance'] = 'estimated'
    eye = np.array([.46,-.64,.40])
    forward = np.array([.32,0,.27])-eye
    forward /= np.linalg.norm(forward)
    right = np.cross(forward,[0.,0.,1.])
    right /= np.linalg.norm(right)
    side = np.eye(4)
    side[:3,:3] = np.column_stack([right,np.cross(forward,right),forward])
    side[:3,3] = eye
    wrist = np.diag([1.,-1.,-1.,1.])
    wrist[:3,3] = [.05,0,-.025]
    scene['cameras'][0]['pose']['value'] = side.tolist()
    scene['cameras'][0]['K']['value'] = [[615.,0,70.],[0,586.,197.],[0,0,1.]]
    scene['cameras'][1]['pose']['value'] = wrist.tolist()
    scene['cameras'][1]['K']['value'] = [[254.,0,306.],[0,272.,240.],[0,0,1.]]
    assert bind_device_joint_calibration(project, scene) is None
    project.save_scene(scene)
    write(project.root/'working/validation/report.json', dict(passed=False, input_signature=project.signature()))
    parent = project.root/'exports'/'initial'
    export_revision(project, destination=parent, allow_unvalidated=True,
                    native_options={'initial_joint_rad':[0.]*6})
    source = verify_package(parent)
    assert len(list(parent.rglob('tetra.obj'))) == 1
    assert len(list((project.root/'input/assets').rglob('tetra.obj'))) == 1
    preserved = {item.path:sha(parent/item.path) for item in source.files}
    recipe = tmp_path/'teleop.yaml'
    write(recipe,real_sim_setup(workspace, project.root, parent/'scene.json', 'mujoco',
                                calibration_configuration=cfg, enabled=False)['recipe'])
    plan = prepare_recipe(read_recipe(recipe))
    mapper = PrecisionMapper(mapping['profile'])
    from robot_learning_workbench.robot.scene_render import SceneView
    view = SceneView(parent/'scene.json','mujoco',plan.resolved_inputs['engine_config']['path'],mapper.metadata(),explicit=True)
    import cv2
    rng = np.random.default_rng(771)
    rows = []
    for i in range(24):
        raw = dict(zip(JOINTS, map(int,2047+rng.integers([-245,-140,-140,-120,-180,80],
                                                       [245,125,150,150,190,220]))))
        # Sweep the shoulder through the field of view so the background is observable.
        raw['shoulder_lift'] = 2047 + int(np.interp(i, [0,3,6,9,12,15,16,19,23],
                                                    [-240,150,-155,55,-50,245,-120,0,119]))
        rows.append(dict(raw=raw, q=list(mapper.raw_to_observation(raw).values())))
    known = EffectiveJointCalibration(offset_rad=(.009,-.008,.006,-.005,.007),
                 side_delta=(.0004,0.,0.,0.,.0004,0.),mount_translation_m=(.001,-.001,.001),
                 mount_rotation_rad=(.003,-.004,.003))
    blank = np.zeros((480,640,3),np.uint8)
    samples = [dict(id=str(i),group='fixture',q=[row['q']]*2,side=blank,wrist=blank)
               for i,row in enumerate(rows)]
    generator = markerless.MarkerlessFit(scene,project.root,tmp_path/'truth',samples)
    with closing(generator), closing(pose_render.create_pose_renderer(view,tmp_path/'renderer')) as renderer:
        camera,links,cameras,_=generator.poses(known)
        texture = np.full((680,900,3),113,np.uint8)
        for _ in range(800):
            xy = tuple(map(int,rng.integers([7,7],[893,673])))
            cv2.circle(texture,xy,int(rng.integers(3,12)),tuple(map(int,rng.integers(20,245,3))),-1)
        corners = np.array([[-.20,-.40,0],[1.,-.40,0],[1.,.50,0],[-.20,.50,0]])
        def images(i,q):
            sim = renderer.render(q)['images']
            mask,_,_ = generator.render_side(camera,links[i])
            arm = np.full_like(blank,210)
            arm[mask] = [42,36,46]
            w = cameras[i]
            pixels = ((corners-w[:3,3])@w[:3,:3])@generator.K['wrist'].T
            warp = cv2.getPerspectiveTransform(np.float32([[0,0],[899,0],[899,679],[0,679]]),
                                                np.float32(pixels[:,:2]/pixels[:,2:]))
            return dict(side=arm,wrist=cv2.warpPerspective(texture,warp,(640,480))),sim
        take = _teleop_take(plan,rows,images,interval_ns=1_000_000_000)
    # The review is portable after closing capture. Use only the selected take and initial scene.
    take.folder = take.folder.rename(take.folder.with_name('renamed'))
    args = dict(project=str(project.root),scene=str(parent/'scene.json'),recording=str(take.folder))
    monkeypatch.setattr(codex_cli, 'cached_models', lambda: [])
    monkeypatch.setattr(codex_cli, 'snapshot', lambda: pytest.fail('unexpected CLI call'))
    originals = {f.name:sha(f) for f in take.folder.iterdir()}
    assert len(originals)==5 and take.progress()['seconds']==24.1
    session = take.folder/'session-report.json'
    intact = session.read_bytes()
    assert not Path(json.loads(intact)['paths']['scene']).is_absolute()
    recorded = json.loads(intact)
    assert set(recorded['geometry']['cameras']) == {'side','wrist'}
    for role in ('side','wrist','base'):
        changed = json.loads(intact)
        rig = changed['geometry']
        if role == 'base':
            rig['base'][0][3] += .01
        else:
            rig['cameras'][role]['raw_K'][0][0] += 1.
        session.write_text(json.dumps(changed))
        with pytest.raises(ValueError,match='카메라 구성'):
            video._verified(take.folder)
    session.write_bytes(intact)
    setup = recorded['follower_setup']
    assert not video.recording_blocker(setup, None, setup, isaac_scene=parent/'scene.json')
    profiles = parent/'execution_profiles.json'
    previous = profiles.read_bytes()
    missing_pose = json.loads(previous)
    del missing_pose['mujoco']['pose']
    write(profiles, missing_pose)
    assert 'MuJoCo Pose' in video.recording_blocker(setup, None, setup, isaac_scene=parent/'scene.json')
    profiles.write_bytes(previous)
    video_path = take.folder/'sim_wrist.mp4'
    renamed = video_path.rename(take.folder/'missing.mp4')
    with pytest.raises(ValueError, match='녹화 정보'):
        video._verified(take.folder)
    renamed.rename(video_path)
    for key in ('session_id','raw','q','stop_monotonic_ns','sim_q','render_id'):
        damaged = json.loads(intact)
        if key=='session_id':
            del damaged[key]
        elif key=='stop_monotonic_ns':
            damaged[key] -= 1
        elif key=='raw':
            damaged['frames'][1]['raw'].pop('gripper')
        elif key=='render_id':
            damaged['frames'][1][key] = damaged['frames'][0][key]
        else:
            damaged['frames'][1][key][2] += .01
        session.write_text(json.dumps(damaged))
        with pytest.raises(ValueError):
            video._verified(take.folder)
    session.write_bytes(intact)
    def refine():
        preview = execute('session_refine_preview',args)
        assert 'sheet' in preview, preview
        assert {f.name for f in take.folder.iterdir()} == set(originals)|{'preview.png'}|(
            {'refinement.html'} if (take.folder/'refinement.html').exists() else set())
        return execute('session_refine_scene',dict(args,**preview,model=None))
    decodes = []
    with monkeypatch.context() as scoped:
        original_decode = video._decode
        def count_decode(path, indices, count):
            decodes.append((path.name,len(indices)))
            return original_decode(path,indices,count)
        scoped.setattr(video,'_decode',count_decode)
        with_cfg = cfg.read_bytes()
        cfg.write_text('unavailable')
        try:
            publication = refine()
        finally:
            cfg.write_bytes(with_cfg)
    assert decodes == [('side.mp4',6),('sim_side.mp4',6),('side.mp4',9),('wrist.mp4',9)]
    summary = publication['summary']
    assert max(map(int,summary['train']))<16<=min(map(int,summary['holdout']))
    assert publication['status']=='PUBLISHED', {k:summary.get(k) for k in ('reason','before','after','observability','camera_observability','signals')}
    assert Path(publication['report']).read_text().count('data:image/png;base64,')==2
    assert {f.name:sha(f) for f in take.folder.iterdir() if f.name!='refinement.html'} == originals
    directory = Path(publication['scene']).parent
    result = verify_package(directory)
    assert len(list(directory.rglob('tetra.obj'))) == 1
    assert next(parent.rglob('tetra.obj')).samefile(next(directory.rglob('tetra.obj')))
    assert not (parent/'scene_memo.txt').exists() and not (directory/'scene_memo.txt').exists()
    correction = read(directory/FILENAME)
    revised = read(directory/'authored_scene.json')
    with pytest.raises(ValueError):
        publish_recording_revision(project, source, revised, dict(correction, inverse_approved=True), 'a'*64)
    assert directory != parent and not (parent/FILENAME).exists()
    assert not (project.root/'scratch').exists()
    assert all(sha(parent/name) == digest for name,digest in preserved.items())
    assert correction['inverse_approved'] is False
    np.testing.assert_allclose(correction['profile']['offset_rad'],known.offset_rad,atol=.01)
    assert pipeline_profile(result,configuration=cfg)[0] == directory/FILENAME
    setup = real_sim_setup(workspace, project.root, directory/'scene.json', 'mujoco')
    write(recipe,setup['recipe'])
    reopened = prepare_recipe(read_recipe(recipe))
    with pytest.raises(ValueError, match='보정'):
        video.TeleopRecording(reopened)
    pose = np.array(rows[2]['q'])
    corrected = pose + np.array([*correction['profile']['offset_rad'],0.])
    new_view = SceneView(directory/'scene.json','mujoco',reopened.resolved_inputs['engine_config']['path'],
                         mapper.metadata(),explicit=True)
    with closing(pose_render.create_pose_renderer(new_view,tmp_path/'reopened')) as renderer:
        renderer.configure_device_sync(directory/FILENAME,True)
        sample = renderer.render(pose)
        np.testing.assert_allclose(sample['applied_sim_joint_rad'],corrected)
        assert set(sample['images'])=={'side','wrist'}
    fields = dict(scene=str(directory/'scene.json'), calibration_configuration=str(cfg))
    write(recipe,dict(schema_version=1,stage='source',engine='mujoco',inputs=fields,
                      execution=dict(episodes=1),output=dict(directory='source')))
    source_plan = prepare_recipe(read_recipe(recipe))
    adapter, state = pipeline_joint_adapter(source_plan)
    assert state['enabled']
    np.testing.assert_allclose(adapter.apply(pose), corrected)
    from robot_learning_workbench.data.control_contract import execution_semantics
    sealed = _p2_checkpoint(source_plan, tmp_path, monkeypatch)
    assert sealed['execution_basis'] == execution_semantics(source_plan)
    policy = tmp_path/'model/000001'
    def evaluation(mode):
        options = dict(episodes=1,mode=mode,max_frames=2)
        if mode == 'execute':
            options.update(enable_motion=True,max_joint_delta_rad=.05,max_joint_speed_rad_s=.5,
                           inference_timeout_s=.1)
        if mode == 'gripper_once':
            options.update(max_gripper_delta_raw=5)
        write(recipe,dict(schema_version=1,stage='real_evaluation',inputs=dict(fields,policy=str(policy)),
                          execution=options, output=dict(directory=mode)))
        return prepare_recipe(read_recipe(recipe))

    observed = evaluation('observe_only')
    assert execution_semantics(observed) == sealed['execution_basis']
    np.testing.assert_allclose(pipeline_joint_adapter(observed)[0].apply(pose),corrected)
    modes = ('gripper_once', 'execute')
    for mode in modes:
        with pytest.raises(RecipeError,match='승인'):
            evaluation(mode)
    from robot_learning_workbench.robot.effective_profile import (
        inverse_review, set_inverse_approval, require_inverse_approval,
    )
    target = inverse_review(cfg, result)
    evidence = dict(setup=target['target'],inspection='Synthetic rig, held-out encoder samples',
                    measurements=[dict(raw=list(rows[int(i)]['raw'].values()),
                                       model_q=known.apply(rows[int(i)]['q'],np.zeros(6)).tolist())
                                  for i in summary['holdout']])
    review = inverse_review(cfg, result, evidence=evidence)
    assert review['valid'], review['issues']
    set_inverse_approval(cfg, result, review=review, reviewer='Offline bench')
    approved = [evaluation(mode) for mode in modes]
    from test_real_policy import exercise_approved_memory
    for plan in approved:
        require_inverse_approval(plan)
        exercise_approved_memory(plan,mapper,pose)
    assert execution_semantics(evaluation('observe_only')) == sealed['execution_basis']
    changed = copy.deepcopy(correction)
    changed['profile']['offset_rad'][0] += .002
    write(directory/FILENAME,changed)
    for mode in modes:
        with pytest.raises(RecipeError):
            evaluation(mode)
    write(directory/FILENAME,correction)
    set_inverse_approval(cfg,result)
    for plan in approved:
        with pytest.raises(ValueError,match='승인'):
            require_inverse_approval(plan)
    for mode in modes:
        with pytest.raises(RecipeError,match='승인'):
            evaluation(mode)
    assert resolve_registered_pose(Project(project.root),directory/'scene.json','mujoco')[0] == directory/'scene.json'
    for camera,original in zip(revised['cameras'],read(parent/'authored_scene.json')['cameras'],strict=True):
        frame = result.scene['cameras'][camera['id']]['frame_id']
        np.testing.assert_allclose(result.scene['frames'][frame]['T_parent_from_frame'],camera['pose']['value'])
        assert not np.array_equal(camera['pose']['value'], original['pose']['value']), summary['stages']
        expected = known.delta_pose(known.side_delta) if camera['id']=='side' else known.mount
        np.testing.assert_allclose(camera['pose']['value'], original['pose']['value'] @ expected, atol=.02)
