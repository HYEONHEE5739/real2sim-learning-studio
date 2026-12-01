import copy,os,shutil
from pathlib import Path
import pytest
from real2sim_builder.project import Project
from real2sim_builder.files import read,write
from robot_learning_workbench.robot.registration import save_configuration,bind_configuration
from robot_learning_workbench.ui.session_operations import real_sim_setup
from test_real_sim_observation import saved_device_recipe,saved_pose_project


def test_real_sim_setup_checks_registered_manifest_before_selecting_scene(tmp_path):
    source=saved_pose_project();p=Project.create(tmp_path/'scenes','Chosen Scene')
    shutil.copytree(source/'exports/scene-v8-native',p.root/'exports/scene-v8-native',copy_function=os.link)
    for engine in('mujoco','isaac'):write(p.root/'configuration'/(engine+'.json'),read(source/'configuration'/(engine+'.json')))
    record=copy.deepcopy(read(source/'project.yaml')['execution_packages'][0]);record['manifest_sha256']='0'*64;info=read(p.root/'project.yaml');info['execution_packages']=[record];write(p.root/'project.yaml',info)
    config=save_configuration(tmp_path,'devices',saved_device_recipe());bind_configuration(p.root,config,tmp_path)
    with pytest.raises(ValueError,match='[Ii]dentity|[Mm]anifest|[Rr]evision'):real_sim_setup(tmp_path,p.root,p.root/'exports/scene-v8-native/scene.json','mujoco')


def test_missing_content_addressed_model_resolves_only_from_pinned_identical_rig(tmp_path, monkeypatch):
    from real2sim_builder import evidence
    from real2sim_builder.files import sha
    from robot_learning_workbench.ui.session_operations import _resolve_device_model

    project = Project.create(tmp_path/'scenes', 'Device')
    rig = tmp_path/'robot_rigs'/'camera'
    rig.mkdir(parents=True)
    model = rig/'base.urdf'
    model.write_text('<robot name="fixture"/>')
    manifest = rig/'rig.yaml'
    manifest.write_text('fixture')
    project.info['robot_rig'] = {'path': str(manifest), 'sha256': sha(manifest)}
    monkeypatch.setattr(evidence, 'load_robot_rig', lambda path: {
        'source_robot': model.name, 'source_robot_sha256': sha(model)})
    old_path = str(tmp_path/'deleted'/'assets'/sha(model)/'urdf'/'base.urdf')
    assert _resolve_device_model(project, old_path) == str(model)
    model.write_text('<robot name="different"/>')
    assert _resolve_device_model(project, old_path) == old_path
    manifest.write_text('different selection')
    with pytest.raises(ValueError, match='manifest changed'):
        _resolve_device_model(project, old_path)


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
