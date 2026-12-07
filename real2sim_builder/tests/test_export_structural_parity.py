import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from real2sim_builder.exporters import mjcf, usd
from real2sim_builder.validation import check
from test_builder_export import legacy_scene, project_fixture


def _export_pair(scene, root, folder):
    xml = folder / 'scene.xml'
    usda = folder / 'scene.usda'
    mjcf.export(scene, root, xml)
    usd.export(scene, root, usda)
    return xml, usda


def test_structural_camera_parity_uses_exported_pixel_centers(tmp_path):
    scene = legacy_scene()
    scene['cameras'][0]['K']['value'][0][2] = 72.
    scene['cameras'][0]['K']['value'][1][2] = 54.
    xml, usda = _export_pair(scene, tmp_path, tmp_path)

    report = check(scene, tmp_path, xml, usda)
    assert report['status'] == 'PASS', report['failures']
    tree = ET.parse(xml)
    camera = tree.find('worldbody/camera')
    assert np.fromstring(camera.get('principal'), sep=' ').tolist() == [7.5, -5.5]
    del camera.attrib['principal']
    tree.write(xml, encoding='unicode')
    broken = check(scene, tmp_path, xml, usda)
    assert broken['status'] == 'FAIL'
    assert 'side MJCF principal pixels' in broken['failures']


def test_structural_parity_verifies_object_library_reference(tmp_path):
    from pxr import Usd
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.object_assets import register_object_asset, instance_operation
    from test_object_assets import asset_fixture

    project = project_fixture(tmp_path)
    source = asset_fixture(tmp_path/'asset')
    library = register_object_asset(project, source, asset_id='small_block')
    owner = Candidate.create(project, 'placed')
    pose = np.eye(4)
    pose[:3, 3] = [.25, 0., .015]
    owner.edit([instance_operation(project, library['manifest'], 'library_block', pose=pose.tolist())])
    scene = owner.scene
    xml, usda = _export_pair(scene, project.root, tmp_path)

    report = check(scene, project.root, xml, usda)
    assert report['status'] == 'PASS', report['failures']
    stage = Usd.Stage.Open(str(usda))
    reference = stage.GetPrimAtPath('/Scene/library_block/Asset')
    reference.GetReferences().ClearReferences()
    stage.GetRootLayer().Save()
    broken = check(scene, project.root, xml, usda)
    assert broken['status'] == 'FAIL'
    assert any('library_block USD asset reference' in failure for failure in broken['failures'])


def test_evaluate_project_checks_pinhole_exports_without_changing_lens_evidence(tmp_path):
    from real2sim_builder.reconstruction import evaluate_project

    project = project_fixture(tmp_path)
    scene = project.scene
    scene['cameras'][0]['distortion']['value'][0] = .1
    project.save_scene(scene)

    report = evaluate_project(project, engine='mujoco')
    assert report['physics']['finite']
    assert report['cross_engine_parity']['status'] == 'PASS', report['cross_engine_parity']
    assert project.scene['cameras'][0]['distortion']['value'][0] == .1
    assert not report['independent_verification']


def test_modular_mujoco_framebuffer_covers_largest_authored_camera(tmp_path):
    import mujoco
    from real2sim_builder.evidence import import_robot
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import sha, write
    from robot_learning_workbench.robot.calibration import JOINTS, PrecisionMapper
    from test_capture_sensor_contract import _robot

    project = project_fixture(tmp_path)
    model_source, mapper = _robot(tmp_path, inertial=True)
    text = model_source.read_text().replace('<link name="base"/>', '<link name="base"><inertial><mass value=".1"/>'
            '<inertia ixx=".0001" ixy="0" ixz="0" iyy=".0001" iyz="0" izz=".0001"/></inertial></link>')
    model_source.write_text(text)
    import_robot(project, model_source, joints=dict.fromkeys(JOINTS, 0.), base=np.eye(4).tolist())
    scene = project.scene
    scene['robot_model']['mapping'] = PrecisionMapper({**mapper.profile, 'urdf_sha256': sha(model_source)}).metadata()
    scene['objects'][1]['physics']['mass_kg']['value'] = .03
    scene['cameras'][0]['resolution'] = [1280, 720]
    scene['cameras'][0]['K']['value'] = [[905., 0., 623.], [0., 910., 360.], [0., 0., 1.]]
    project.save_scene(scene)
    write(project.root/'working/validation/report.json', {'passed': False, 'input_signature': project.signature()})
    output = tmp_path/'revision'
    export_revision(project, destination=output, allow_unvalidated=True)
    assert (output/'scene_base.xml').is_file()
    model = mujoco.MjModel.from_xml_path(str(output/'scene.xml'))
    assert (model.vis.global_.offwidth, model.vis.global_.offheight) == (1280, 720)
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    with mujoco.Renderer(model, height=720, width=1280) as render:
        render.update_scene(data, camera='side')
        rgb = render.render()
    assert rgb.shape == (720, 1280, 3) and np.ptp(rgb) > 0


def test_diagnosis_flags_confirmed_joint_mismatch_from_paired_identity():
    from real2sim_builder.reconstruction import diagnose
    from real2sim_builder.validation import paired_identity

    scene = legacy_scene()
    observation = {'camera': 'side', 'q_measured': [0.] * 6,
                   'runtime_baseline': {'sim_q_measured_rad': [.1] + [0.] * 5}}
    identity = paired_identity(scene, observation)
    assert identity['checks']['same_q'] is False
    report = diagnose({'images': [{'paired_diagnostics': {'identity': identity}}]})
    assert report['hypotheses'][0]['cause'] == 'tracking_or_timing'
    observation['q_measured'] = None
    missing = paired_identity(scene, observation)
    report = diagnose({'images': [{'paired_diagnostics': {'identity': missing}}]})
    assert all(row['cause'] != 'tracking_or_timing' for row in report['hypotheses'])


def test_usd_compound_visual_preserves_local_color_texture_and_material(tmp_path):
    import trimesh
    from PIL import Image
    from pxr import Usd, UsdShade
    from real2sim_builder.files import sha

    scene = legacy_scene()
    obj = scene['objects'][1]
    mesh = tmp_path/'block.obj'
    trimesh.creation.box(extents=[.04, .04, .04]).export(mesh)
    texture = tmp_path/'print.png'
    Image.new('RGB', (8, 8), (250, 20, 20)).save(texture)
    scene['assets'] = {name: {'path': file.name, 'sha256': sha(file)}
                       for name, file in [('mesh', mesh), ('print', texture)]}
    identity = np.eye(4).tolist()
    obj['visual'] = {'type': 'compound', 'parts': [
        {'type': 'mesh', 'asset': 'mesh', 'dimensions': [.04]*3, 'pose': identity,
         'texture': 'print', 'color': [.15, .25, .35], 'roughness': .24, 'metallic': .7},
        {'type': 'box', 'dimensions': [.02]*3, 'pose': identity, 'color': [.4, .5, .6]},
    ]}

    xml, usda = _export_pair(scene, tmp_path, tmp_path)
    stage = Usd.Stage.Open(str(usda))
    painted, untextured = [stage.GetPrimAtPath(f'/Scene/block/visual_{index}') for index in range(2)]
    np.testing.assert_allclose(painted.GetAttribute('primvars:displayColor').Get()[0], [.15, .25, .35])
    np.testing.assert_allclose(untextured.GetAttribute('primvars:displayColor').Get()[0], [.4, .5, .6])
    binding, _ = UsdShade.MaterialBindingAPI(painted).ComputeBoundMaterial()
    surface = UsdShade.Shader(binding.GetPrim().GetChild('Surface'))
    assert surface.GetInput('roughness').Get() == pytest.approx(.24)
    assert surface.GetInput('metallic').Get() == pytest.approx(.7)
    sampler = UsdShade.Shader(binding.GetPrim().GetChild('Image'))
    assert Path(sampler.GetInput('file').Get().resolvedPath) == texture
    assert painted.GetAttribute('primvars:st').HasAuthoredValueOpinion()
    assert check(scene, tmp_path, xml, usda)['status'] == 'PASS'


def test_baked_calibration_path_is_checked_before_external_rel_asset_copy(tmp_path):
    from real2sim_builder.export import export_revision
    from scene_contract.package import load_scene

    project = project_fixture(tmp_path)
    source = project.root/'input/calibrated_geometry.json'
    source.write_text('{"geometry": "fixture"}\n')
    output = tmp_path/'valid'
    cal = {'schema_version': 1, 'evidence': {}, 'records': {'test': {
        'kind': 'geometry', 'target': 'block', 'algorithm_id': 'fixture',
        'parameters': {}, 'validation': {}, 'evidence_ids': [],
        'application': {'mode': 'baked', 'asset_paths': ['input/'+source.name], 'input_calibration_ids': [], 'order_index': 0},
    }}}
    export_revision(project, destination=output, calibration=cal, allow_unvalidated=True)
    package = load_scene(output/'scene.json')
    stored, = package.calibration['records']['test']['application']['asset_paths']
    assert (output/stored).read_bytes() == source.read_bytes()

    external = project.root.parent/'external_geometry.json'
    external.write_text('{"gate": "outside the project"}\n')
    cal['records']['test']['application']['asset_paths'] = ['../'+external.name]
    destination = tmp_path/'invalid'
    with pytest.raises(ValueError, match='Asset path escapes package'):
        export_revision(project, destination=destination, calibration=cal, allow_unvalidated=True)
    assert not destination.exists()
