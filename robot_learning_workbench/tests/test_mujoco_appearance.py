import xml.etree.ElementTree as ET
import numpy as np
import pytest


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
    from test_native_reconstruction_execution import native_project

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
