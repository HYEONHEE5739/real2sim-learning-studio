import numpy as np
import pytest
from real2sim_builder.scene import value


def test_actual_cpu_physics_records_poses_motion_and_stable_window(tmp_path):
    from test_support_constraints import supported
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.project import Project
    from real2sim_builder.validation import physics_probe
    scene,_=project_supports(supported());scene['objects'][1]['physics']['mass_kg']=value(.03,'estimated',['synthetic'])
    p=Project.create(tmp_path/'projects','synthetic physics')
    result=physics_probe(p,scene,tmp_path/'probe',steps=300)
    row=result['mujoco']['objects']['block']
    assert row['T_world_before'] and row['T_world_after'] and row['sample_count']==301
    assert row['stable_window'] and row['position_delta_last_m']<1e-4
    assert np.isfinite(row['orientation_delta_total_rad'])
    assert 'tangential_displacement_m'in row and 'up_axis_change_rad'in row
    contacts = result['mujoco']['dynamic_contact_pairs']
    assert any('block_collision_0' in item['geometries'] and item['peak_normal_force_n'] > 0
               and 1 <= item['first_step'] <= item['last_step'] <= 300 for item in contacts)
    assert result['physical_verified']is False


def test_stabilized_pose_requires_matching_review_and_protects_measured_values():
    from real2sim_builder.validation import reviewed_stabilized_scene
    from test_support_constraints import supported
    from real2sim_builder.files import digest
    s=supported();target=np.eye(4);target[:3,3]=[.02,0,.5]
    proposals={'block':{'T_world_after':target.tolist(),'stable_window':True}}
    with pytest.raises(ValueError,match='review'):
        reviewed_stabilized_scene(s,proposals,{})
    approval={'approved':True,'source_scene_sha256':digest(s),'evidence':['synthetic explicit review']}
    s['objects'][1]['pose']['provenance']='measured';approval['source_scene_sha256']=digest(s)
    with pytest.raises(ValueError,match='Protected'):
        reviewed_stabilized_scene(s,proposals,approval)


def test_passive_probe_fk_preserves_pose_history_and_final_contact_report(tmp_path, monkeypatch):
    from copy import deepcopy
    import mujoco

    from real2sim_builder.initialization import project_supports
    from real2sim_builder.project import Project
    from real2sim_builder.validation import physics_probe
    from test_support_constraints import supported

    scene, _ = project_supports(supported())
    scene['objects'][1]['physics']['mass_kg'] = value(0.03, 'estimated', ['synthetic'])
    project = Project.create(tmp_path/'projects', 'passive probe')
    forward = mujoco.mj_forward
    calls = []

    def counted(*args):
        calls.append(1)
        forward(*args)

    monkeypatch.setattr(mujoco, 'mj_forward', counted)
    actual = physics_probe(project, deepcopy(scene), tmp_path/'fast', steps=300)
    assert len(calls) == 2
    monkeypatch.setattr(mujoco, 'mj_kinematics', forward)
    expected = physics_probe(project, deepcopy(scene), tmp_path/'reference', steps=300)
    actual_path = actual['mujoco'].pop('pose_history')
    expected_path = expected['mujoco'].pop('pose_history')
    assert actual == expected
    with np.load(actual_path) as a, np.load(expected_path) as b:
        assert a.files == b.files
        for key in a.files:
            np.testing.assert_array_equal(a[key], b[key])
