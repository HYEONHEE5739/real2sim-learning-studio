import copy
import numpy as np
import pytest
from scipy.spatial.transform import Rotation
from real2sim_builder.scene import value,world_pose,frame_world,validate
from test_builder_export import legacy_scene


def supported(tilt=0.):
    s=legacy_scene();table,block=s['objects'];table['pose']['value']=np.eye(4).tolist()
    table['pose']['value'][:3]= (np.c_[Rotation.from_euler('y',tilt).as_matrix(),[.1,-.2,.3]]).tolist()
    block['pose']=value(np.eye(4).tolist(),'estimated',['bad initialization'])
    s['geometry_constraints']={'schema':'real2sim.geometry-constraints/1','units':'m','distances':[],
        'supports':{'block':{'support':'table','source':'user_declared','status':'CONFIRMED','evidence':['on table and upright']}}}
    return s


def test_explicit_support_corrects_bad_pose_in_support_coordinates():
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.scene import support_metrics
    scene=supported(.3);before=copy.deepcopy(scene)
    scene['objects'][1]['pose']['value'][2][3]=2
    fixed,report=project_supports(scene)
    row=support_metrics(fixed)['relations'][0]
    assert abs(row['gap_m'])<1e-9 and row['normal_error_rad']<1e-8
    assert report['status']=='SATISFIED'
    assert np.allclose(world_pose(fixed,fixed['objects'][1])[:3,2],world_pose(fixed,fixed['objects'][0])[:3,2])
    assert fixed['objects'][0]==before['objects'][0] and scene['objects'][1]['pose']['value'][2][3]==2


def test_nested_supports_recompute_contact_after_dimension_change():
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.scene import support_metrics
    s=supported(.25);board=copy.deepcopy(s['objects'][1]);board.update(id='board',role='workspace');board['dimensions']=value([.3,.3,.005],'estimated',['test'])
    s['objects'].append(board);s['geometry_constraints']['supports']['board']={'support':'table','source':'user_declared','evidence':['board on table']}
    s['geometry_constraints']['supports']['block']['support']='board'
    fixed,_=project_supports(s);fixed['objects'][1]['dimensions']=value([.06,.06,.12],'optimized',['size fit'])
    result,_=project_supports(fixed)
    assert support_metrics(result)['status']=='SATISFIED'
    assert len(support_metrics(result)['relations'])==2


def test_attached_object_uses_already_projected_reference_frame():
    from real2sim_builder.initialization import project_supports

    scene = supported()
    head = copy.deepcopy(scene['objects'][1])
    head['pose']['value'][2][3] = .1
    head.update(id='attached', parent_object='block', frame='robot_base')
    scene['objects'].append(head)
    scene['frames']['robot_base'] = {'parent': 'world', 'transform': value(np.eye(4).tolist(), 'estimated')}
    support = scene['geometry_constraints']['supports']['block']
    scene['geometry_constraints']['supports'] = {
        'robot_base': {**support, 'contact_anchor': {'point_m': [0, 0, 0], 'normal': [0, 0, 1]}},
        'block': support,
    }

    fixed, report = project_supports(scene)
    fixed_by_id = {obj['id']: obj for obj in fixed['objects']}
    assert report['status'] == 'SATISFIED'
    assert world_pose(fixed, fixed_by_id['attached'])[2, 3] == pytest.approx(.77)
    assert head['pose']['value'][2][3] == .1


def test_validation_rejects_floating_and_tilted_confirmed_support():
    from real2sim_builder.initialization import project_supports
    s,_=project_supports(supported());validate(s)
    s['objects'][1]['pose']['value'][2][3]+=.02
    with pytest.raises(ValueError,match='CONSTRAINT_CONFLICT'):validate(s)


def test_estimated_relation_does_not_snap_or_become_confirmed():
    from real2sim_builder.initialization import project_supports
    s=supported();s['geometry_constraints']['supports']['block'].update(source='estimated',status='PROPOSED')
    fixed,report=project_supports(s)
    assert fixed['objects']==s['objects'] and report['status']=='NEEDS_REVIEW'
    assert fixed['geometry_constraints']['supports']['block']['source']=='estimated'


def test_robot_base_contact_anchor_is_not_frame_origin():
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.scene import support_metrics
    s=supported(.2);s['geometry_constraints']['supports']={'robot_base':{'support':'table','source':'user_declared','evidence':['mount surface'],
        'contact_anchor':{'point_m':[0,0,-.08],'normal':[0,0,1]}}}
    s['frames']['robot_base']={'parent':'world','transform':value(np.eye(4).tolist(),'estimated',['base fit'])}
    fixed,_=project_supports(s);t=frame_world(fixed,'robot_base');table=world_pose(fixed,fixed['objects'][0])
    contact=(t@np.array([0,0,-.08,1]))[:3];top=(table@np.array([0,0,.02,1]))[:3]
    assert abs((contact-top)@table[:3,2])<1e-10
    assert abs((t[:3,3]-contact)@table[:3,2]-.08)<1e-10
    assert support_metrics(fixed)['status']=='SATISFIED'


def test_tilted_contact_orientation_is_explicitly_preserved():
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.scene import support_metrics
    s=supported(.2);r=Rotation.from_euler('x',.12).as_matrix()
    s['geometry_constraints']['supports']['block'].update(parallel=False,relative_rotation=r.tolist())
    fixed,_=project_supports(s);relative=world_pose(fixed,fixed['objects'][0])[:3,:3].T@world_pose(fixed,fixed['objects'][1])[:3,:3]
    assert np.allclose(relative,r) and support_metrics(fixed)['status']=='SATISFIED'


def test_support_diagnostic_measures_true_tilted_collision_penetration():
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.scene import support_metrics,collision_extent
    s,_=project_supports(supported());obj=s['objects'][1]
    obj['pose']['value'][:3]=np.c_[Rotation.from_euler('x',.5).as_matrix(),world_pose(s,obj)[:3,3]].tolist()
    row=support_metrics(s)['relations'][0]
    actual_gap=world_pose(s,obj)[2,3]-.32+collision_extent(s,obj,world_pose(s,obj)[:3,:3].T@[0,0,1])
    assert row['gap_m']==pytest.approx(actual_gap) and row['penetration_m']>0


def test_mesh_contact_uses_displaced_collision_not_visual_bounds(tmp_path):
    import trimesh
    from real2sim_builder.files import sha
    from real2sim_builder.initialization import project_supports
    s=supported();mesh=trimesh.creation.box(extents=[.06,.06,.06]);mesh.apply_translation([0,0,.12])
    path=tmp_path/'offset.stl';mesh.export(path)
    s['assets']['offset']={'path':'offset.stl','sha256':sha(path)}
    s['objects'][1]['collision']={'type':'mesh','asset':'offset'}
    result,_=project_supports(s,root=tmp_path)
    assert world_pose(result,result['objects'][1])[2,3]==pytest.approx(.32-.09,abs=1e-8)
    validate(result,tmp_path)


def test_confirmed_constraint_conflicts_and_cycles_are_rejected():
    from real2sim_builder.initialization import project_supports
    s=supported();s['objects'][1]['pose']['provenance']='measured'
    with pytest.raises(ValueError,match='CONSTRAINT_CONFLICT'):project_supports(s)
    s=supported();s['geometry_constraints']['supports']['table']={'support':'block','source':'measured','evidence':['bad cycle']}
    with pytest.raises(ValueError,match='cyclic'):project_supports(s)


def test_replayed_support_preserves_saved_anchor_and_evidence():
    from real2sim_builder.scene import support_relations

    scene = supported()
    saved = scene['geometry_constraints']['supports']['block']
    anchor = {'point_m': [.01, .02, .02], 'normal': [0, 0, 1]}
    saved['support_anchor'] = anchor
    replayed = {key: val for key, val in saved.items() if key != 'support_anchor'}
    replayed['evidence'] = ['independent description of the same declared support']
    assert support_relations(scene, {'block': replayed}) == support_relations(scene)

    replayed['support_anchor'] = {'point_m': [0, 0, .02], 'normal': [0, 0, 1]}
    with pytest.raises(ValueError, match='CONSTRAINT_CONFLICT'):
        support_relations(scene, {'block': replayed})


def test_mujoco_passive_contact_of_projected_geometry(tmp_path):
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.validation import physics_probe
    from real2sim_builder.project import Project
    s,_=project_supports(supported());s['objects'][1]['physics']['mass_kg']=value(.03,'estimated',['synthetic probe'])
    p=Project.create(tmp_path/'projects','contact')
    report=physics_probe(p,s,tmp_path/'native',steps=300)
    mj=report['mujoco']
    assert mj['steps']==300 and mj['finite']and mj['contact_count']>0
    assert mj['settled']and not mj['initial_penetrations']and not mj['final_penetrations']
    assert report['physical_verified']is False


def test_new_asset_contact_is_recalculated_before_candidate_validation(tmp_path):
    from real2sim_builder.project import Project,Candidate
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.object_assets import register_object_asset,instance_operation
    from real2sim_builder.scene import support_metrics
    from test_object_assets import asset_fixture
    p=Project.create(tmp_path/'projects','new asset');s,_=project_supports(supported())
    s['objects'][1]['dimensions']['provenance']='estimated';p.save_scene(s);c=Candidate.create(p,'contact')
    record=register_object_asset(p,asset_fixture(tmp_path/'asset'),asset_id='small_block')
    operation=instance_operation(p,record['manifest'],'block');operation['op']='use_object_asset'
    before=copy.deepcopy(c.scene);c.edit([operation])
    assert support_metrics(c.scene,root=p.root)['status']=='SATISFIED'
    assert world_pose(c.scene,c.scene['objects'][1])[2,3]!=world_pose(before,before['objects'][1])[2,3]
    assert p.scene==s


def test_candidate_cannot_remove_or_weaken_confirmed_constraints(tmp_path):
    from real2sim_builder.project import Project,Candidate
    from real2sim_builder.initialization import project_supports
    p=Project.create(tmp_path,'preserve contact');scene,_=project_supports(supported());p.save_scene(scene);c=Candidate.create(p,'guard')
    for change in ('remove','relax'):
        trial=copy.deepcopy(c.scene)
        if change=='remove':trial.pop('geometry_constraints')
        else:trial['geometry_constraints']['supports']['block']['tolerance_m']=.2
        with pytest.raises(ValueError,match='[Pp]rotected|CONSTRAINT_CONFLICT'):c.save(trial)
    assert c.scene==scene


def test_contact_anchor_cannot_hide_known_collision_penetration():
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.scene import support_metrics
    s=supported();s['geometry_constraints']['supports']['block']['contact_anchor']=dict(point_m=[0,0,.03],normal=[0,0,1])
    fixed,report=project_supports(s)
    assert report['status']=='CONSTRAINT_CONFLICT'
    assert support_metrics(fixed)['relations'][0]['collision_penetration_m']>.05
    with pytest.raises(ValueError,match='CONSTRAINT_CONFLICT'):validate(fixed)


def test_yaw_limit_violation_is_not_reported_as_normal_or_roll_pitch_error():
    from real2sim_builder.initialization import project_supports
    from real2sim_builder.scene import support_metrics
    s=supported();s['geometry_constraints']['supports']['block']['yaw_bound_rad']=.1;s,_=project_supports(s)
    s['objects'][1]['pose']['value'][:3]=np.c_[Rotation.from_euler('z',.3).as_matrix(),world_pose(s,s['objects'][1])[:3,3]].tolist()
    report=support_metrics(s);row=report['relations'][0]
    assert report['status']=='CONSTRAINT_CONFLICT'
    assert row['normal_error_rad']<1e-8 and row['relative_roll_pitch_error_rad']<1e-8


def test_support_hypothesis_and_local_contact_patch_tolerance():
    from real2sim_builder.scene import support_metrics, support_relations

    from real2sim_builder.initialization import project_supports

    scene, _ = project_supports(supported())
    row = scene['geometry_constraints']['supports']['block']
    row.update(status='PROPOSED', source='estimated')
    scene['objects'][1]['pose']['value'][2][3] += .05
    assert support_metrics(scene)['status'] == 'NEEDS_REVIEW'
    scene['objects'][1]['pose']['value'][2][3] -= .0495
    row.update(status='CONFIRMED', source='measured',
               support_anchor={'point_m':[0,0,.02], 'normal':[0,0,1]})
    report = support_metrics(scene)
    assert report['status'] == 'SATISFIED' and not report['physical_verified'], report
    row.pop('parallel', None)
    assert support_relations(scene)['block']['parallel'] is False
    row['tolerance_m'] = .0001
    assert support_metrics(scene)['status'] == 'CONSTRAINT_CONFLICT'


def test_declared_support_transitions_to_native_contact_check(tmp_path):
    from real2sim_builder.project import Project
    from real2sim_builder.validation import physics_probe

    project = Project.create(tmp_path/'scenes', 'support dynamics')
    scene = legacy_scene()
    scene['objects'][1]['physics']['mass_kg'] = value(.03, 'estimated')
    scene['geometry_constraints'] = {'schema':'real2sim.geometry-constraints/1','units':'m','distances':[],
        'supports':{'block':{'support':'table','source':'measured','evidence':['fixture contact']}}}
    report = physics_probe(project, scene, tmp_path/'output', steps=120)
    assert report['mujoco']['steps'] == 120
    contact, = report['support_contacts']
    assert contact['status'] == 'CONTACT_OBSERVED', contact
    assert not report['physical_verified']
