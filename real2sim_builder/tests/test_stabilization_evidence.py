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
