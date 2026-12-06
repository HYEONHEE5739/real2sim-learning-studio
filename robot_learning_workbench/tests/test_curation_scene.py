"""Review uses the recorded model and joint/object poses, without simulation."""
import numpy as np
from robot_learning_workbench.data.native import file_sha256


def test_robot_visual_moves_with_recorded_joint_and_preserves_model_bytes(tmp_path):
    from real2sim_builder.calibration.geometry import write_stl
    from robot_learning_workbench.data.review_scene import RobotVisual,box_triangles
    triangles=box_triangles(np.array([.02,.01,.01]));vertices=triangles.reshape(-1,3)
    write_stl(tmp_path/'link.stl',vertices,np.arange(len(vertices)).reshape(-1,3))
    urdf=tmp_path/'robot.urdf';urdf.write_text('''<robot name="review"><link name="base"/><link name="arm"><visual><origin xyz=".02 0 0"/><geometry><mesh filename="link.stl"/></geometry></visual></link><joint name="turn" type="revolute"><parent link="base"/><child link="arm"/><axis xyz="0 0 1"/></joint></robot>''')
    before=file_sha256(urdf);model=RobotVisual(urdf)
    zero=np.array(model.poses({'turn':0.})['arm']);turned=np.array(model.poses({'turn':np.pi/2})['arm'])
    point=np.array(model.parts[0]['triangles'])[0,0]
    p0=zero[:3,:3]@point+zero[:3,3];p1=turned[:3,:3]@point+turned[:3,3]
    assert not np.allclose(p0,p1)
    np.testing.assert_allclose(np.linalg.norm(p0),np.linalg.norm(p1),rtol=0,atol=1e-12)
    assert file_sha256(urdf)==before


def test_review_scene_uses_all_parts_of_exported_compound_visual(tmp_path):
    from dataclasses import asdict
    from types import SimpleNamespace

    from real2sim_builder.export import export_revision
    from real2sim_builder.files import write
    from robot_learning_workbench.data.review_scene import ReviewScene
    from robot_learning_workbench.robot.calibration import execution_urdf, JOINTS
    from scene_contract.package import load_scene
    from test_native_reconstruction_execution import native_project

    workspace, project, _ = native_project(tmp_path)
    scene = project.scene
    block = next(row for row in scene['objects'] if row['id'] == 'block')
    block['visual'] = {'type': 'compound', 'parts': [
        {'type': 'box', 'pose': np.eye(4).tolist(), 'dimensions': [.02, .02, .02]},
        {'type': 'box', 'pose': [[1, 0, 0, .05], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
         'dimensions': [.04, .02, .02]},
    ]}
    project.save_scene(scene)
    write(project.root / 'working/validation/report.json',
          {'passed': False, 'input_signature': project.signature()})
    destination = project.root / 'exports' / 'compound'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    package = load_scene(destination / 'scene.json')
    catalog = SimpleNamespace(execution={
        'scene_identity': asdict(package.identity), 'urdf_sha256': file_sha256(execution_urdf(package)),
        'recording': {'pose_frame': 'robot_base', 'units': 'm_rad_s', 'joint_order': list(JOINTS)},
    })
    review = ReviewScene(catalog, workspace)
    triangles = np.asarray(review.objects['block']['triangles'])
    assert triangles.shape == (24, 3, 3)
    np.testing.assert_allclose(triangles[:, :, 0].min(axis=1)[[0, 12]], [-.01, .03])
