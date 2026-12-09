"""Placement geometry contracts and regressions."""

import hashlib
import json
import numpy as np
import pytest

from dataclasses import replace
from pathlib import Path
from robot_learning_workbench.tasks import placement, placement as p
from robot_learning_workbench.tasks.placement import (
    PlacementParams,
    PlacementRequest,
    sample_uniform_xy,
    validate_params as placement_validate_params,
    validate_v8_pose,
)
from robot_learning_workbench.tasks.registry import (
    load_registry,
    read_module_names,
    resolve,
    TaskError,
    validate_params,
    validate_params as checked_params,
)
from scene_contract.package import load_scene
from unittest.mock import patch


# Contact placement

def box(size=(2.,4.,6.), offset=(0.,0.,0.)):
    return np.array([[x,y,z] for x in (-size[0]/2,size[0]/2) for y in (-size[1]/2,size[1]/2) for z in (-size[2]/2,size[2]/2)])+offset

def rx(a):
    return np.array([[1,0,0],[0,np.cos(a),-np.sin(a)],[0,np.sin(a),np.cos(a)]])

@pytest.mark.parametrize('offset,z',[(0.,3.),(3.,0.),(-2.,5.)])
def test_contact_center_bottom_eccentric_origins(offset,z):
    pose,parts=p.contact_pose((box(offset=(0,0,offset)),),np.eye(3),[.2,.3],np.eye(4))
    np.testing.assert_array_equal(pose[:3,3],[.2,.3,z])
    assert parts[0][:,2].min()==0

def test_contact_rotated_object_and_tilted_support_keeps_input_xy():
    support=np.eye(4);support[:3,:3]=rx(.3);support[:3,3]=[1,2,3]
    vertices=box();rotation=rx(.8)
    pose,parts=p.contact_pose((vertices,),rotation,[.2,.7],support)
    n=support[:3,2]
    expected=(n@support[:3,3]-min((vertices@rotation.T+[.2,.7,0])@n))/n[2]
    assert pose[0,3]==.2 and pose[1,3]==.7
    assert pose[2,3]==pytest.approx(expected,abs=1e-12)
    assert min(parts[0][:,2])==pytest.approx(0,abs=1e-12)

def test_contact_compound_uses_lowest_part():
    pose,parts=p.contact_pose((box(),box((1,1,2),offset=(4,0,-5))),np.eye(3),[0,0],np.eye(4))
    assert pose[2,3]==6
    assert min(x[:,2].min() for x in parts)==0

@pytest.mark.parametrize('a',[np.pi/2,np.pi, np.arccos(1e-10)])
def test_parallel_or_downward_input_z_rejected(a):
    t=np.eye(4);t[:3,:3]=rx(a)
    with pytest.raises(TaskError):p.contact_pose((box(),),np.eye(3),[0,0],t)

def test_projected_geometry_distance_respects_shape_not_bbox():
    a=np.array([[0,0],[2,0],[0,2]])
    b=np.array([[2,2],[2,.5],[.5,2]])
    assert p.polygon_distance(a,b)==pytest.approx(.5/np.sqrt(2))
    assert p.polygon_distance(a,a)==0
    assert p.polygon_distance(a,np.array([[2,0],[3,0],[3,1]]))==0

def spec_box(size=(.2,.2,.4),offset=(0,0,0)):
    t=np.eye(4);t[:3,3]=offset
    return {'kind':'primitive','primitive':'box','dimensions_m':list(size),'scale':[1,1,1],'local_transform':t.tolist()}

def write_scene(tmp_path, *, collision=None, support=None, frames=None, extra_objects=None, assets=None):
    graph={name:{'parent':None if name=='world' else 'world','T_parent_from_frame':np.eye(4).tolist(),'state':'reference'} for name in ('world','object','surface','input')}
    graph.update(frames or {})
    objects={'red':{'role':'task_object','frame_id':'object','collision':collision or [spec_box()]},
             'blue':{'role':'task_object','frame_id':'object','collision':[spec_box()]}}
    objects.update(extra_objects or {})
    scene=dict(schema_version=1,scene_id='contact_fixture',revision='1',units={'length':'m','angle':'rad','time':'s','mass':'kg'},frames=graph,objects=objects,robot={},cameras={},engines={},validation={},supports={'top':support or {'frame_id':'surface','region_xy_m':[[-1,-1],[1,-1],[1,1],[-1,1]]}},calibration='calibration.json',manifest='manifest.json')
    files={'scene.json':json.dumps(scene),'calibration.json':json.dumps({'schema_version':1,'records':{},'evidence':{}}),**(assets or {})}
    entries=[]
    for name,value in files.items():
        path=tmp_path/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(value)
        entries.append({'path':name,'size_bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    (tmp_path/'manifest.json').write_text(json.dumps({'schema_version':1,'files':entries}))
    return load_scene(tmp_path/'scene.json')

def bind(scene, **kw):
    r=load_registry(('robot_learning_workbench.tasks.placement',))
    return validate_params(r,'placement.contact_fixed_xy',{'object':'red','frame':'input','support':'top',**kw},kind='placement',stage='source',scene=scene)

def req(**kw):return p.PlacementRequest('red','input','top',rules_id='collision_contact',**kw)

def test_registered_geometry_binding_scale_offset_and_default_pose(tmp_path):
    part=spec_box(offset=(0,0,.4));part['scale']=[2,1,3]
    params=bind(write_scene(tmp_path,collision=[part]))
    vertices=params._context['parts'][0]
    np.testing.assert_allclose(vertices.min(axis=0),[-.2,-.1,-.2])
    np.testing.assert_allclose(vertices.max(axis=0),[.2,.1,1.])
    assert not vertices.flags.writeable

def tetra_mesh():
    return {'schema_version':1,'vertices_m':[[0,0,0],[.2,0,0],[0,.2,0],[0,0,.4]],'triangles':[[0,2,1],[0,1,3],[1,2,3],[2,0,3]]}

def test_manifest_convex_mesh_and_named_part_frame(tmp_path):
    t=np.eye(4);t[2,3]=-.3
    mesh={'kind':'mesh','asset_path':'assets/tetra.json','frame_id':'part','scale':[1,1,1]}
    scene=write_scene(tmp_path,collision=[mesh],assets={'assets/tetra.json':json.dumps(tetra_mesh())},frames={'part':{'parent':'object','T_parent_from_frame':t.tolist(),'state':'reference'}})
    params=bind(scene)
    assert params._context['parts'][0][:,2].min()==-.3
    (tmp_path/'assets/tetra.json').write_text('{}')
    with pytest.raises((TaskError,ValueError)):bind(scene)

@pytest.mark.parametrize('change',['open','nonfinite','bad_index','flat','duplicate_key'])
def test_invalid_mesh_fails_preparation(tmp_path,change):
    m=tetra_mesh()
    if change=='open':m['triangles'].pop()
    if change=='nonfinite':m['vertices_m'][0][0]=float('nan')
    if change=='bad_index':m['triangles'][0][0]=99
    if change=='flat':m['vertices_m'][3][2]=0
    text=json.dumps(m)
    if change=='duplicate_key':text=text.replace('"schema_version": 1','"schema_version": 1, "schema_version": 1')
    scene=write_scene(tmp_path,collision=[{'kind':'mesh','asset_path':'m.json','local_transform':np.eye(4).tolist()}],assets={'m.json':text})
    with pytest.raises(TaskError):bind(scene)

@pytest.mark.parametrize('part',[dict(kind='primitive',primitive='sphere',radius_m=.1,local_transform=np.eye(4).tolist()),spec_box((0,.2,.3)),dict(spec_box(),scale=[-1,1,1])])
def test_unsupported_or_invalid_geometry_does_not_fallback_to_bbox(tmp_path,part):
    scene=write_scene(tmp_path,collision=[part])
    with pytest.raises(TaskError):bind(scene)

def test_fixed_contact_uses_geometry_not_task_dimensions(tmp_path):
    params=bind(write_scene(tmp_path));r=p.contact_fixed_xy(req(xy_m=(.3,.4)),params=params)
    np.testing.assert_array_equal(r.pose[:3,3],[.3,.4,.2])
    assert r.attempts==0 and r.rules_id=='collision_contact'
    assert r.diagnostics['physical_collision_checked'] is False
    assert not r.pose.flags.writeable

def test_default_and_explicit_rotations_recompute_height(tmp_path):
    t=np.eye(4);t[:3,:3]=rx(np.pi/2)
    scene=write_scene(tmp_path,frames={'object':{'parent':'world','T_parent_from_frame':t.tolist(),'state':'reference'}})
    params=bind(scene)
    assert p.contact_fixed_xy(req(xy_m=(0,0)),params=params).pose[2,3]==pytest.approx(.1)
    assert p.contact_fixed_xy(req(xy_m=(0,0),orientation=np.eye(3)),params=params).pose[2,3]==.2

def test_input_frame_changes_numeric_xy_not_physical_placement(tmp_path):
    support=np.eye(4);support[:3,:3]=rx(.35);support[:3,3]=[.5,-.2,1.]
    frame={'parent':'world','T_parent_from_frame':support.tolist(),'state':'reference'}
    scene=write_scene(tmp_path,frames={'surface':frame,'input':frame})
    local=bind(scene)
    a=p.contact_fixed_xy(req(xy_m=(.2,.3)),params=local)
    expected=support@a.pose
    world=bind(scene,frame='world')
    r=replace(req(xy_m=tuple(expected[:2,3])),frame_id='world')
    b=p.contact_fixed_xy(r,params=world)
    np.testing.assert_allclose(b.pose,expected,atol=1e-12)
    assert tuple(b.pose[:2,3])==tuple(expected[:2,3])

@pytest.mark.parametrize('xy',[(1.,0.),(float('nan'),0.),(0.,),('x',0.)])
def test_fixed_invalid_region_or_input_is_not_corrected(tmp_path,xy):
    with pytest.raises(TaskError):p.contact_fixed_xy(req(xy_m=xy),params=bind(write_scene(tmp_path)))

def test_compound_gap_is_not_replaced_by_whole_object_bbox(tmp_path):
    parts=[spec_box((.1,.1,.2),(-.4,0,0)),spec_box((.1,.1,.2),(.4,0,0))]
    params=bind(write_scene(tmp_path,collision=parts))
    obstacle=np.eye(4);obstacle[2,3]=.2
    r=p.contact_fixed_xy(req(xy_m=(0,0),occupied_poses={'blue':obstacle}),params=params)
    assert r.pose[2,3]==.1
    obstacle[0,3]=.4
    with pytest.raises(TaskError):p.contact_fixed_xy(req(xy_m=(0,0),occupied_poses={'blue':obstacle}),params=params)

@pytest.mark.parametrize('delta,allowed',[(-1e-6,False),(0,False),(1e-6,True)])
def test_projected_separation_boundary(tmp_path,delta,allowed):
    params=bind(write_scene(tmp_path),separation_m=.05)
    obstacle=np.eye(4);obstacle[:3,3]=[.25+delta,0,.2]
    if allowed:p.contact_fixed_xy(req(xy_m=(0,0),occupied_poses={'blue':obstacle}),params=params)
    else:
        with pytest.raises(TaskError):p.contact_fixed_xy(req(xy_m=(0,0),occupied_poses={'blue':obstacle}),params=params)

@pytest.mark.parametrize('direction', [(1., 0.), (2**-.5, 2**-.5)])
@pytest.mark.parametrize('distance_m', [.0499, .05])
def test_minimum_center_distance_is_radial_for_parallel_blocks(tmp_path, direction, distance_m):
    block = spec_box((.024, .024, .024))
    scene = write_scene(tmp_path, collision=[block], extra_objects={
        'blue': {'role': 'task_object', 'frame_id': 'object', 'collision': [block]},
    })
    params = bind(scene, min_center_distance_m=.05)
    obstacle = np.eye(4)
    obstacle[:2, 3] = np.asarray(direction) * distance_m
    obstacle[2, 3] = .012
    request = req(xy_m=(0., 0.), occupied_poses={'blue': obstacle})
    if distance_m < .05:
        with pytest.raises(TaskError, match='center_distance_below_minimum'):
            p.contact_fixed_xy(request, params=params)
    else:
        assert p.contact_fixed_xy(request, params=params).diagnostics['min_center_distance_m'] == .05

def test_random_center_distance_uses_collision_center_and_retries(tmp_path, monkeypatch):
    block = spec_box((.024, .024, .024))
    scene = write_scene(tmp_path, collision=[spec_box((.024, .024, .024), (.01, 0., 0.))], extra_objects={
        'blue': {'role': 'task_object', 'frame_id': 'object', 'collision': [block]},
    })
    params = bind(scene, min_center_distance_m=.05)
    obstacle = np.eye(4)
    obstacle[:3, 3] = [.06, 0., .012]
    draws = iter(([.0001, 0.], [0., 0.]))

    class Samples:
        def uniform(self, low, high):
            return next(draws)

    monkeypatch.setattr(p.np.random, 'default_rng', Samples)
    result = p.contact_random_xy(req(occupied_poses={'blue': obstacle}), params=params)
    assert result.attempts == 2
    np.testing.assert_array_equal(result.pose[:2, 3], [0., 0.])

def test_random_budget_and_consumption(monkeypatch,tmp_path):
    class Zero:
        calls=0
        def uniform(self,low,high):self.calls+=1;return np.zeros(2)
    params=bind(write_scene(tmp_path));rng=Zero();obstacle=np.eye(4)
    monkeypatch.setattr(p.np.random,'default_rng',lambda:rng)
    with pytest.raises(TaskError) as e:p.contact_random_xy(req(occupied_poses={'blue': obstacle}),params=params)
    assert rng.calls==1000 and e.value.code=='PLACEMENT_EXHAUSTED'
    assert e.value.diagnostics['attempts']==1000 and e.value.diagnostics['support_id']=='top'
    assert e.value.diagnostics['last_reason']=='projected_overlap_or_separation'

def test_random_fit_bounds_and_exact_rng_consumption(monkeypatch,tmp_path):
    params=bind(write_scene(tmp_path),margin_m=.05)
    rng=np.random.default_rng(1047);control=np.random.default_rng(1047)
    expected=control.uniform([-.85,-.85],[.85,.85])
    monkeypatch.setattr(p.np.random,'default_rng',lambda:rng)
    r=p.contact_random_xy(req(),params=params)
    np.testing.assert_allclose(r.pose[:2,3],expected,atol=1e-15)
    assert r.pose[2,3]==.2 and r.attempts==1
    assert rng.bit_generator.state==control.bit_generator.state

def test_impossible_footprint_and_bad_input_fail_before_draw(monkeypatch,tmp_path):
    class Never:
        def uniform(self,*a):raise AssertionError('must not draw')
    monkeypatch.setattr(p.np.random,'default_rng',Never)
    params=bind(write_scene(tmp_path,collision=[spec_box((3,3,1))]))
    with pytest.raises(TaskError) as e:p.contact_random_xy(req(),params=params)
    assert e.value.code=='INVALID_PLACEMENT' and e.value.diagnostics['attempts']==0
    params=bind(write_scene(tmp_path))
    with pytest.raises(TaskError):p.contact_random_xy(req(occupied_poses={'missing': np.eye(4)}),params=params)

def test_random_retains_explicit_orientation_and_no_legacy_clearance(monkeypatch,tmp_path):
    params=bind(write_scene(tmp_path));rot=rx(.7)
    r=p.contact_random_xy(req(orientation=rot),params=params)
    np.testing.assert_array_equal(r.pose[:3,:3],rot)
    assert r.pose[2,3]==pytest.approx(.1*np.sin(.7)+.2*np.cos(.7))

@pytest.mark.parametrize('angle',[0.,.4,1.2])
def test_random_rotated_support_and_input_frames_have_valid_contact(monkeypatch,tmp_path,angle):
    support=np.eye(4);support[:3,:3]=rx(.5);support[:3,3]=[.3,-.1,.8]
    rz=np.array([[np.cos(angle),-np.sin(angle),0],[np.sin(angle),np.cos(angle),0],[0,0,1.]])
    input_pose=np.eye(4);input_pose[:3,:3]=rz;input_pose[:3,3]=[-.2,.3,-.5]
    frames={name:{'parent':'world','T_parent_from_frame':value.tolist(),'state':'reference'} for name,value in [('surface',support),('input',input_pose)]}
    params=bind(write_scene(tmp_path,frames=frames),margin_m=.03)
    rng=np.random.default_rng(6)
    monkeypatch.setattr(p.np.random,'default_rng',lambda:rng)
    for _ in range(12):
        result=p.contact_random_xy(req(orientation=rx(0.7)),params=params)
        actual=(np.linalg.inv(support)@input_pose@result.pose)
        vertices=box((.2,.2,.4))@actual[:3,:3].T+actual[:3,3]
        assert vertices[:,2].min()==pytest.approx(0.,abs=1e-12)
        assert np.abs(vertices[:,:2]).max()<=.97+1e-12
        assert 1<=result.attempts<=1000

@pytest.mark.parametrize('delta,ok',[(0,True),(1e-10,True),(2e-9,False)])
def test_new_support_tolerance_separate_from_v8(tmp_path,delta,ok):
    params=bind(write_scene(tmp_path))
    if ok:p.contact_fixed_xy(req(xy_m=(.9+delta,0)),params=params)
    else:
        with pytest.raises(TaskError):p.contact_fixed_xy(req(xy_m=(.9+delta,0)),params=params)

def test_mesh_placement_triangle_footprint_and_compound_height(tmp_path):
    part={'kind':'mesh','asset_path':'m.json','local_transform':np.eye(4).tolist()}
    params=bind(write_scene(tmp_path,collision=[part],assets={'m.json':json.dumps(tetra_mesh())}))
    result=p.contact_fixed_xy(req(xy_m=(0,0)),params=params)
    assert result.pose[2,3]==0
    # Each convex part's projection is used, not the global AABB.
    other=np.eye(4);other[:3,3]=[.25,.25,.2]
    assert p.contact_fixed_xy(req(xy_m=(0,0),occupied_poses={'blue':other}),params=params).attempts==0

@pytest.mark.parametrize('change',['self_intersect','concave','clockwise','nonfinite','nonplanar_field'])
def test_invalid_support_is_preparation_error(tmp_path,change):
    region=[[-1,-1],[1,-1],[1,1],[-1,1]]
    if change=='self_intersect':
        angles=np.linspace(0,2*np.pi,5,endpoint=False);pts=np.column_stack((np.cos(angles),np.sin(angles)));region=pts[[0,2,4,1,3]].tolist()
    if change=='concave':region=[[-1,-1],[1,-1],[0,0],[1,1],[-1,1]]
    if change=='clockwise':region.reverse()
    if change=='nonfinite':region[0][0]=float('inf')
    support={'frame_id':'surface','region_xy_m':region}
    if change=='nonplanar_field':support['heightfield']='ignored?'
    with pytest.raises(ValueError):bind(write_scene(tmp_path,support=support))

@pytest.mark.parametrize('draw',[[float('nan'),0],[10.,0],[0.],True])
def test_invalid_rng_never_retries(monkeypatch,tmp_path,draw):
    class Bad:
        calls=0
        def uniform(self,*args):self.calls+=1;return draw
    rng=Bad()
    monkeypatch.setattr(p.np.random,'default_rng',lambda:rng)
    with pytest.raises(TaskError) as error:p.contact_random_xy(req(),params=bind(write_scene(tmp_path)))
    assert error.value.code=='INVALID_PLACEMENT' and rng.calls==1
    assert error.value.diagnostics['attempts']==1

def test_fixed_then_random_obeys_supplied_occupied_order_and_rng(monkeypatch,tmp_path):
    params=bind(write_scene(tmp_path))
    class Sequence:
        calls=0
        def uniform(self,*args):
            self.calls+=1
            return np.array([0,0] if self.calls==1 else [.5,.5])
    rng=Sequence();other=np.eye(4);other[2,3]=.2
    monkeypatch.setattr(p.np.random,'default_rng',lambda:rng)
    r=p.contact_random_xy(req(occupied_poses={'blue': other}),params=params)
    assert r.attempts==2 and rng.calls==2
    np.testing.assert_array_equal(r.pose[:2,3],[.5,.5])
    np.testing.assert_array_equal(other[:3,3],[0,0,.2])

def test_geometry_part_ambiguity_is_not_silently_ignored(tmp_path):
    part=spec_box();part['radius_m']=999
    with pytest.raises(TaskError) as e:bind(write_scene(tmp_path,collision=[part]))
    assert e.value.code=='TASK_PARAMS_INVALID'

def test_contact_registration_has_no_annotation_or_success_gate(tmp_path):
    from robot_learning_workbench.tasks.registry import resolve
    registry=load_registry(('robot_learning_workbench.tasks.placement',))
    for name in ('placement.contact_fixed_xy','placement.contact_random_xy'):
        assert resolve(registry,name,kind='placement',stage='source',engine='mujoco').kind=='placement'
        with pytest.raises(TaskError):resolve(registry,name,kind='placement',stage='annotation')
    with pytest.raises(TaskError):bind(write_scene(tmp_path),clearance_m=.003)


# Placement

ROOT=Path(__file__).resolve().parents[2]

B01=ROOT/'docs/evidence/b01'

W=B01/'runspace/soarm101_lab/outputs/real2sim/environments/scene2_builder/v8'

PROFILE=json.loads((W/'profile.json').read_text());TASK=json.loads((W/'task.json').read_text())

SUPPORT=PROFILE['objects']['marker'];POSE=np.array(SUPPORT['T_workspace']);DIMS=SUPPORT['dimensions_m']

SIZE=PROFILE['objects']['cube_red']['dimensions_m']

def test_uniform_xy_replays_seed_and_consumes_rejected_draw():
    rng = np.random.default_rng(7)
    reference = np.random.default_rng(7)
    size = np.array([.04, .04, .04])
    limit = np.array([.28, .23]) - .02 - .01
    occupied_xy = reference.uniform(-limit, limit)
    expected_xy = reference.uniform(-limit, limit)
    xyz, attempts = sample_uniform_xy(
        np.eye(4), [.56, .46, .02], size, rng,
        {'occupied': (*occupied_xy, .033)}, {'occupied': size},
        margin_m=.01, separation_m=.005, clearance_m=.003, object_id='block',
    )
    assert attempts == 2
    np.testing.assert_array_equal(xyz[:2], expected_xy)
    assert xyz[2] == pytest.approx(.033)
    assert rng.bit_generator.state == reference.bit_generator.state

def test_one_thousand_draw_exhaustion_is_structured_and_does_not_mutate_occupied():
    class Constant:
        def __init__(self):self.calls=0
        def uniform(self,lo,hi):self.calls+=1;return np.zeros(2)
    rng=Constant();occupied={'cube_blue':POSE[:3,3].copy()};before=occupied['cube_blue'].copy()
    with pytest.raises(TaskError) as raised:
        sample_uniform_xy(POSE,DIMS,SIZE,rng,occupied,{'cube_blue':np.array(SIZE)},margin_m=.01,separation_m=.005,clearance_m=.003,object_id='cube_red')
    assert rng.calls==1000
    assert raised.value.code=='PLACEMENT_EXHAUSTED'
    assert raised.value.diagnostics['object_id']=='cube_red'
    assert raised.value.diagnostics['attempts']==1000
    np.testing.assert_array_equal(occupied['cube_blue'],before)

def test_pose_check_old_tolerances_and_rotated_footprint():
    pose=POSE.copy();pose[:3,3]=[POSE[0,3],POSE[1,3],POSE[2,3]+DIMS[2]/2+SIZE[2]/2+.003]
    validate_v8_pose(pose,SIZE,POSE,DIMS,object_id='cube_red')
    bad=pose.copy();bad[0,3]+=1
    with pytest.raises(TaskError):validate_v8_pose(bad,SIZE,POSE,DIMS,object_id='cube_red')
    bad=pose.copy();bad[2,3]=POSE[2,3]+DIMS[2]/2+SIZE[2]/2-2e-6
    with pytest.raises(TaskError):validate_v8_pose(bad,SIZE,POSE,DIMS,object_id='cube_red')

@pytest.fixture
def scene(tmp_path):
    import hashlib
    from scene_contract.package import load_scene
    frames={'world':{'parent':None,'T_parent_from_frame':np.eye(4).tolist(),'state':'reference'},
        'workspace':{'parent':'world','T_parent_from_frame':PROFILE['workspace']['T_world'],'state':'reference'}}
    objects={}
    for name in ['marker',*TASK['dynamic']]:
        p=PROFILE['objects'][name]
        frames[name]={'parent':'workspace','T_parent_from_frame':p['T_workspace'],'state':'reference'}
        objects[name]={'frame_id':name,'role':'environment' if name=='marker' else 'task_object','task_geometry':{'dimensions_m':p['dimensions_m']}}
    data=dict(schema_version=1,scene_id='v8_numeric_fixture',revision='r1',units={'length':'m','angle':'rad','time':'s','mass':'kg'},frames=frames,objects=objects,
        robot={},cameras={},engines={},validation={},supports={'marker_top':{'object_id':'marker','placement_frame_id':'workspace'}},calibration='calibration.json',manifest='manifest.json')
    (tmp_path/'scene.json').write_text(json.dumps(data));(tmp_path/'calibration.json').write_text(json.dumps({'schema_version':1,'records':{},'evidence':{}}))
    entries=[dict(path=p.name,size_bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in (tmp_path/'scene.json',tmp_path/'calibration.json')]
    (tmp_path/'manifest.json').write_text(json.dumps({'schema_version':1,'files':entries}))
    return load_scene(tmp_path/'scene.json')

def params(scene,name='cube_red',**overrides):
    p=PlacementParams(name,'workspace','marker_top',**overrides);placement_validate_params(p,scene);return p

def request(name='cube_red',**values):
    return PlacementRequest(name,'workspace','marker_top',**values)

def test_fixed_exact_xy_old_height_default_orientation_and_no_rng(scene):
    p=params(scene);xy=tuple(POSE[:2,3])
    r=placement.fixed_xy(request(xy_m=xy),params=p)
    assert tuple(r.pose[:2,3])==xy
    assert r.pose[2,3]==POSE[2,3]+DIMS[2]/2+SIZE[2]/2+.003
    np.testing.assert_array_equal(r.pose[:3,:3],np.array(PROFILE['objects']['cube_red']['T_workspace'])[:3,:3])
    assert r.attempts==0 and r.rules_id=='v8_preserved'
    with pytest.raises(ValueError):r.pose[0,3]=99

def test_registered_random_preserves_sampling_order_and_rng(monkeypatch, scene):
    registry=load_registry(read_module_names(ROOT/'robot_learning_workbench/task_modules.yaml'))
    fn=resolve(registry,'placement.random_xy',kind='placement',stage='source',engine='isaac').callable
    rng = np.random.default_rng(19)
    reference = np.random.default_rng(19)
    monkeypatch.setattr(placement.np.random, 'default_rng', lambda: rng)
    for _ in range(3):
        occupied, expected, sizes = {}, {}, {}
        for name in TASK['dynamic']:
            p=checked_params(registry,'placement.random_xy',{'object':name,'frame':'workspace','support':'marker_top'},kind='placement',stage='source',engine='isaac',scene=scene)
            result = fn(request(name, occupied_poses=occupied), params=p)
            size = np.array(PROFILE['objects'][name]['dimensions_m'])
            xyz, attempts = sample_uniform_xy(
                POSE, DIMS, size, reference, expected, sizes,
                margin_m=.01, separation_m=.005, clearance_m=.003, object_id=name,
            )
            np.testing.assert_array_equal(result.pose[:3, 3], xyz)
            assert result.attempts == attempts
            occupied[name] = result.pose
            expected[name] = xyz
            sizes[name] = size
    assert rng.bit_generator.state == reference.bit_generator.state

@pytest.mark.parametrize('xy',[(100.,0.),(float('nan'),0.),(0.,),('x',0.)])
def test_fixed_invalid_does_not_adjust(scene,xy):
    with pytest.raises(TaskError) as error:placement.fixed_xy(request(xy_m=xy),params=params(scene))
    assert error.value.code=='INVALID_PLACEMENT'

def test_fixed_overlap_and_random_explicit_orientation_are_not_corrected(scene):
    p=params(scene);r=placement.fixed_xy(request(xy_m=tuple(POSE[:2,3])),params=p)
    with pytest.raises(TaskError):placement.fixed_xy(request(xy_m=tuple(POSE[:2,3]),occupied_poses={'cube_blue':r.pose}),params=p)
    rot=np.array([[0.,-1.,0.],[1.,0.,0.],[0.,0.,1.]])
    result=placement.random_xy(request(orientation=rot),params=p)
    np.testing.assert_array_equal(result.pose[:3,:3],rot)

def test_geometry_binding_uses_exact_parent_relative_values(scene):
    p=params(scene)
    np.testing.assert_array_equal(p._context['support_pose'],POSE)
    np.testing.assert_array_equal(p._context['object_pose'],PROFILE['objects']['cube_red']['T_workspace'])
    with pytest.raises(ValueError):p._context['support_pose'][0,3]=0

@pytest.mark.parametrize('delta,allowed',[(-1e-12,False),(0.,False),(1e-12,True)])
def test_strict_separation_equality_and_single_axis_escape(delta,allowed):
    class Rng:
        def __init__(self):self.calls=0
        def uniform(self,lo,hi):self.calls+=1;return np.array([0.,.029+delta])
    rng=Rng();kwargs=dict(margin_m=.01,separation_m=.005,clearance_m=.003,object_id='red')
    if allowed:
        _,count=sample_uniform_xy(np.eye(4),DIMS,SIZE,rng,{'blue':np.zeros(3)},{'blue':np.array(SIZE)},**kwargs)
        assert count==rng.calls==1
    else:
        with pytest.raises(TaskError) as e:sample_uniform_xy(np.eye(4),DIMS,SIZE,rng,{'blue':np.zeros(3)},{'blue':np.array(SIZE)},**kwargs)
        assert e.value.code=='PLACEMENT_EXHAUSTED' and rng.calls==1000

@pytest.mark.parametrize('draw',[np.array([np.nan,0]),np.array([np.inf,0]),np.array([0.]),True,np.array([1e3,0.])])
def test_bad_rng_response_is_not_retryable(draw):
    class Bad:
        calls=0
        def uniform(self,lo,hi):self.calls+=1;return draw
    rng=Bad()
    with pytest.raises(TaskError) as e:sample_uniform_xy(POSE,DIMS,SIZE,rng,{}, {},margin_m=.01,separation_m=.005,clearance_m=.003,object_id='red')
    assert e.value.code=='INVALID_PLACEMENT' and rng.calls==1

def test_no_fit_fails_before_drawing_and_seed_never_restored_on_exhaustion(monkeypatch,scene):
    class NoDraw:
        def uniform(self,*args):raise AssertionError('invalid geometry must not consume RNG')
    with pytest.raises(TaskError) as e:sample_uniform_xy(POSE,DIMS,DIMS,NoDraw(),{}, {},margin_m=0,separation_m=0,clearance_m=.003,object_id='red')
    assert e.value.diagnostics['attempts']==0
    rng=np.random.default_rng(1047);reference=np.random.default_rng(1047)
    monkeypatch.setattr(placement.np.random,'default_rng',lambda:rng)
    fixed=placement.fixed_xy(request(xy_m=tuple(POSE[:2,3])),params=params(scene))
    with pytest.raises(TaskError) as e:placement.random_xy(request(occupied_poses={'cube_blue': fixed.pose}),params=params(scene,separation_m=1.))
    for _ in range(1000):reference.uniform(-np.array([.053,.053]),np.array([.053,.053]))
    assert rng.bit_generator.state==reference.bit_generator.state
    assert e.value.diagnostics['support_id']=='marker_top' and e.value.diagnostics['rules_id']=='v8_preserved'

@pytest.mark.parametrize('override',[{'object_id':'wrong'},{'frame_id':'world'},{'rules_id':'collision_contact'},{'orientation':np.zeros((3,3))}])
def test_request_identity_rotation_or_rule_errors_before_rng(monkeypatch,scene,override):
    from dataclasses import replace
    class NoDraw:
        def uniform(self,*args):raise AssertionError('must reject before drawing')
    monkeypatch.setattr(placement.np.random,'default_rng',NoDraw)
    req=replace(request(),**override)
    with pytest.raises(TaskError):placement.random_xy(req,params=params(scene))

def test_v8_sampler_does_not_retry_a_later_rotated_support_pose_failure(monkeypatch,scene):
    class Once:
        calls=0
        def uniform(self,lo,hi):self.calls+=1;return np.zeros(2)
    rng=Once();a=np.pi/4;rot=np.array([[1,0,0],[0,np.cos(a),-np.sin(a)],[0,np.sin(a),np.cos(a)]])
    monkeypatch.setattr(placement.np.random,'default_rng',lambda:rng)
    result=placement.random_xy(request(orientation=rot),params=params(scene))
    with pytest.raises(TaskError):validate_v8_pose(result.pose,SIZE,POSE,DIMS,object_id='cube_red')
    assert rng.calls==result.attempts==1

@pytest.mark.parametrize('overrides',[{'rules':'four_anchors'},{'rules':'collision_contact'},{'clearance_m':.004},{'margin_m':-1},{'separation_m':float('nan')},{'frame':'world'}])
def test_only_approved_rules_and_placement_frame_supported(scene,overrides):
    registry=load_registry(('robot_learning_workbench.tasks.placement',))
    with pytest.raises(TaskError):checked_params(registry,'placement.random_xy',{'object':'cube_red','frame':'workspace','support':'marker_top'}|overrides,kind='placement',stage='source',scene=scene)

def test_annotation_restore_is_not_a_random_reset_stage():
    registry=load_registry(('robot_learning_workbench.tasks.placement',))
    with pytest.raises(TaskError) as error:resolve(registry,'placement.random_xy',kind='placement',stage='annotation',engine='mujoco')
    assert error.value.code=='TASK_UNSUPPORTED'


# Random workspace

@pytest.fixture(scope='module')
def random_workspace_scene():
    return load_scene(Path(__file__).resolve().parents[2]/'docs/evidence/e01-v8-collision/runspace/relocated/scene-v8-native/scene.json')

def random_workspace_params(scene, **kw):
    obj=p.WorkspaceParams('cube_red','object_marker','table','marker',**kw)
    p.validate_params(obj,scene)
    return obj

def random_workspace_request(q, **kw):
    return p.PlacementRequest(q.object,q.frame,q.support,rules_id=q.rules,**kw)

def test_geometry_limits_are_derived_from_150mm_and_24mm(random_workspace_scene):
    q=random_workspace_params(random_workspace_scene);lo,hi=q._context['bounds']
    np.testing.assert_allclose(lo,[-.063,-.063],rtol=0,atol=1e-15)
    np.testing.assert_allclose(hi,[.063,.063],rtol=0,atol=1e-15)
    with patch.object(np.random,'default_rng',return_value=np.random.Generator(np.random.PCG64(4))) as factory:
        result=p.random_workspace(random_workspace_request(q),params=q)
    factory.assert_called_once_with()
    assert result.diagnostics['valid'] and not result.diagnostics['physical_collision_checked']
    assert 'seed' not in result.diagnostics
    # The physical marker's top is +0.25mm in its frame, above the table.
    assert result.pose[2,3]==pytest.approx(.01225,abs=1e-15)
    np.testing.assert_array_equal(result.pose[:3,:3],np.eye(3))

def test_yaw_uses_rotated_footprint(random_workspace_scene):
    q=random_workspace_params(random_workspace_scene,yaw_rad=np.pi/4)
    np.testing.assert_allclose(q._context['bounds'][1],[.075-.012*np.sqrt(2)]*2,rtol=0,atol=1e-15)

def test_gap_is_surface_distance_including_diagonal():
    square=np.array([[-.012,-.012],[.012,-.012],[.012,.012],[-.012,.012]])
    assert p.polygon_distance(square,square+[.048,0])==pytest.approx(.024)
    assert p.polygon_distance(square,square+[.04,.04])==pytest.approx(np.sqrt(2)*.016)
    assert p.polygon_distance(square,square+[.042,.042])>.024

def test_random_rejects_explicit_rng_or_orientation(random_workspace_scene):
    q=random_workspace_params(random_workspace_scene)
    for extra in ({'rng':np.random.default_rng(3)},{'orientation':np.eye(3)},{'xy_m':(0,0)}):
        with pytest.raises(TaskError,match='Seed|RNG|orientation|XY'):p.random_workspace(random_workspace_request(q,**extra),params=q)

def test_occupied_identical_candidate_exhausts_without_effect(random_workspace_scene):
    q=random_workspace_params(random_workspace_scene);center=np.eye(4);center[2,3]=.01175
    class Constant:
        def uniform(self,lo,hi):return np.zeros(2)
    with patch.object(np.random,'default_rng',return_value=Constant()):
        with pytest.raises(TaskError) as caught:p.random_workspace(random_workspace_request(q,occupied_poses={'cube_blue':center}),params=q)
    assert caught.value.code=='INVALID_PLACEMENT'
    assert caught.value.diagnostics['attempts']==p.MAX_ATTEMPTS
    np.testing.assert_array_equal(center[:2,3],[0,0])

def test_batch_builds_all_before_effect_and_records_local_world(random_workspace_scene):
    from types import SimpleNamespace
    bindings={}
    for name in ('cube_red','cube_blue','cube_green'):
        q=p.WorkspaceParams(name,'object_marker','table','marker');p.validate_params(q,random_workspace_scene)
        bindings['objects.'+name+'.placement']=SimpleNamespace(name='placement.random_workspace',kind='placement',params=q,request_fields={})
    from robot_learning_workbench.tasks.registry import load_registry
    plan=SimpleNamespace(scene=random_workspace_scene,object_order=('cube_red','cube_blue','cube_green'),function_bindings=bindings,tasks=load_registry(('robot_learning_workbench.tasks.placement',)))
    with patch.object(np.random,'default_rng',return_value=np.random.Generator(np.random.PCG64(9))):
        poses,records=p.workspace_reset_poses(plan,{})
    assert len(poses)==len(records)==3
    inverse=np.linalg.inv(p._reference_pose(random_workspace_scene,'object_marker','world'))
    polygons=[]
    for name,pose in poses:
        local=inverse@pose
        np.testing.assert_allclose(local,records[name]['local_pose'],atol=1e-15)
        v=np.concatenate(p._workspace_parts(random_workspace_scene,name))@local[:3,:3].T+local[:3,3]
        assert np.max(abs(v[:,:2]))<=.075+1e-16
        polygons.append(p._hull(v[:,:2]))
    assert all(p.polygon_distance(a,b)>=.024 for i,a in enumerate(polygons) for b in polygons[i+1:])

def test_batch_rejects_recipe_overrides_instead_of_ignoring(random_workspace_scene):
    from types import SimpleNamespace
    q=random_workspace_params(random_workspace_scene)
    b=SimpleNamespace(name='placement.random_workspace',kind='placement',params=q,request_fields={'xy_m':[0,0]})
    plan=SimpleNamespace(scene=random_workspace_scene,object_order=('cube_red',),function_bindings={'objects.cube_red.placement':b})
    with pytest.raises(TaskError,match='override'):p.workspace_reset_poses(plan,{})

@pytest.mark.parametrize('dimensions',[(0,.024,.024),(-.024,.024,.024),(.024,np.inf,.024)])
def test_geometry_rejects_invalid_dimensions(random_workspace_scene,dimensions):
    from types import SimpleNamespace
    objects=dict(random_workspace_scene.scene['objects']);obj=dict(objects['cube_red']);obj['collision']={**obj['collision'],'dimensions_m':dimensions};objects['cube_red']=obj
    s=SimpleNamespace(scene={**random_workspace_scene.scene,'objects':objects})
    with pytest.raises(ValueError):p._workspace_parts(s,'cube_red')

def test_result_evidence_is_deeply_immutable(random_workspace_scene):
    q=random_workspace_params(random_workspace_scene)
    with patch.object(np.random,'default_rng',return_value=np.random.Generator(np.random.PCG64(9))):
        result=p.random_workspace(random_workspace_request(q),params=q)
    with pytest.raises(TypeError):result.diagnostics['bounds_m'][0][0]=99
    with pytest.raises(TypeError):result.diagnostics['surface_distances_m']['invented']=0

def test_float32_native_pose_cannot_reduce_minimum_surface_gap(random_workspace_scene):
    from scipy.spatial.transform import Rotation
    from types import SimpleNamespace
    bindings={};poses=[]
    for name,x in [('cube_red',-.06),('cube_blue',-.012)]:
        q=p.WorkspaceParams(name,'object_marker','table','marker');p.validate_params(q,random_workspace_scene)
        bindings['objects.'+name+'.placement']=SimpleNamespace(name='placement.random_workspace',params=q)
        pose,_=p.contact_pose(q._context['parts'],np.eye(3),[x,-.04105263157894737],q._context['support_pose'])
        w=p._reference_pose(random_workspace_scene,'object_marker','world')@pose
        quat=Rotation.from_matrix(w[:3,:3]).as_quat()[[3,0,1,2]];payload=np.r_[w[:3,3],quat].astype(np.float32)
        w=np.eye(4);w[:3,3]=payload[:3];w[:3,:3]=Rotation.from_quat(payload[[4,5,6,3]]).as_matrix();poses.append((name,w))
    plan=SimpleNamespace(scene=random_workspace_scene,object_order=tuple(n for n,_ in poses),function_bindings=bindings)
    with pytest.raises(TaskError,match='payload'):p.validate_workspace_payload(plan,poses,{})

def test_changed_geometry_and_workspace_recompute_bounds(random_workspace_scene):
    from types import SimpleNamespace
    objects=dict(random_workspace_scene.scene['objects'])
    for name,dims in [('cube_red',[.03,.04,.05]),('marker',[.2,.18,.0005])]:
        obj=dict(objects[name]);obj['collision']={**obj['collision'],'dimensions_m':dims};objects[name]=obj
    q=random_workspace_params(SimpleNamespace(scene={**random_workspace_scene.scene,'objects':objects}))
    np.testing.assert_allclose(q._context['bounds'][1],[.085,.07],rtol=0,atol=1e-15)

def test_less_than_24mm_gap_and_pose_seed_are_not_supported(random_workspace_scene):
    with pytest.raises(ValueError):random_workspace_params(random_workspace_scene,separation_m=.023)
    with pytest.raises(TypeError):p.WorkspaceParams('cube_red','object_marker','table','marker',seed=1047)


# Source randomness

def test_random_xy_creates_a_new_unseeded_generator_per_call(source_randomness_scene,monkeypatch):
    generators=[np.random.default_rng(7),np.random.default_rng(8)];calls=[]
    def fresh(*args,**kwargs):
        calls.append((args,kwargs));return generators[len(calls)-1]
    monkeypatch.setattr(placement.np.random,'default_rng',fresh)
    first=placement.random_xy(source_randomness_request(),params=source_randomness_params(source_randomness_scene));second=placement.random_xy(source_randomness_request(),params=source_randomness_params(source_randomness_scene))
    assert calls==[((),{}),((),{})]
    assert not np.array_equal(first.pose,second.pose)
    with pytest.raises(placement.TaskError):placement.random_xy(source_randomness_request(rng=generators[0]),params=source_randomness_params(source_randomness_scene))

# Names used by fixtures imported from the original sections.
source_randomness_params = params
source_randomness_request = request
source_randomness_scene = scene
