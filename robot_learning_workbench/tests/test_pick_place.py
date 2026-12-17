"""Offline grasp and placement contracts without engine or device execution."""
import json
from pathlib import Path
import numpy as np
import pytest
from robot_learning_workbench.tasks.pick_place import StableGrasp

ROOT = Path(__file__).resolve().parents[2]

@pytest.mark.parametrize(('gate', 'value', 'completed'), [
    ('contact', False, False), ('motion', 0., False),
    ('motion', .005 - 1e-10, False), ('motion', .005, True), ('motion', .005 + 1e-10, True),
    ('drift', .006 - 1e-10, True), ('drift', .006, True), ('drift', .006 + 1e-10, False),
    ('angle', 10. - 1e-7, True), ('angle', 10., True), ('angle', 10. + 1e-7, False),
    ('period', .05 - 1e-8, False), ('period', .05, True), ('period', .05 + 1e-8, True),
])
def test_stable_grasp_boundaries_and_latch(gate, value, completed):
    tracker = StableGrasp(value if gate == 'period' else .05, [.024] * 3)
    right = value if gate == 'contact' else True
    for tick in range(5):
        motion = (value if gate == 'motion' else .008) * tick / 4
        drift = value if gate == 'drift' and tick == 4 else 0.
        half_angle = np.deg2rad(value / 2) if gate == 'angle' and tick == 4 else 0.
        result = tracker.observe(
            tick, [drift, 0, .02], [np.cos(half_angle), 0, 0, np.sin(half_angle)],
            [motion, 0, 0], [motion, 0, .02], True, right,
        )
        assert result is (completed and tick == 4)
    assert tracker.details['stable'] is completed
    details = tracker.details.copy()
    lost_contact = ([1, 0, 0], [1, 0, 0, 0], [0, 0, 0], [0, 0, 0], False, False)
    assert tracker.observe(4, *lost_contact) is completed
    assert tracker.details == details
    assert tracker.observe(5, *lost_contact) is completed
    assert not tracker.samples


def feed(t,i):
    return t.observe(i,[0,0,.02],[1,0,0,0],[i*.002,0,0],[i*.002,0,.02],True,True)


def test_gap_clears_window_without_cancelling_latch_and_new_episode_is_fresh():
    tracker=StableGrasp(.05,None)
    for i in range(4):assert not feed(tracker,i)
    assert not feed(tracker,5)
    assert len(tracker.samples)==1
    for i in range(6,9):assert not feed(tracker,i)
    assert feed(tracker,9)
    assert feed(tracker,15)
    assert tracker.completed and len(tracker.samples)==1
    assert not feed(StableGrasp(.05,None),0)


def test_window_owns_copies_and_size_does_not_change_detection():
    tracker=StableGrasp(.05,[1e6]*3)
    a=np.array([0.,0.,.02]);tracker.observe(0,a,[1,0,0,0],[0,0,0],a,True,True)
    a[:]=99
    assert tracker.samples[0][0].tolist()==[0,0,.02]
    assert tracker.samples[0][3].tolist()==[0,0,.02]
    for i in range(1,12):feed(tracker,i)
    assert tracker.completed
    assert len(tracker.samples)<=int(np.ceil(.2/.05))+1

from robot_learning_workbench.tasks.pick_place import PlacementGeometry, numpy_corners, placement_details

GEOMETRY = PlacementGeometry((.024,) * 3, (.10, .10, .10), .002, .08)

@pytest.mark.parametrize('delta', [-1e-9, 0., 1e-9])
def test_tapered_cup_placement_checks_floor_rim_wall_and_speed(delta):
    points = numpy_corners(np.eye(4), np.eye(4), GEOMETRY.object_dimensions_m)
    for gate, axis, corner, boundary, accepts in (
        ('height_ok', 2, 0, -.05 + .002 - .002, delta > 0),
        ('height_ok', 2, 1, .05, delta < 0),
        ('wall_ok', 0, 1, .043 + .001, delta <= 0),
    ):
        candidate = points.copy()
        # At mid-height this taper has a 43 mm inner radius (+1 mm wall tolerance).
        candidate[corner] = 0.
        candidate[corner, axis] = boundary + delta
        actual = placement_details(candidate, np.zeros(3), GEOMETRY)
        if gate == 'wall_ok':
            assert actual['radial_excess_m'] == pytest.approx(.001 + delta)
            if delta == 0:
                # A rounded nominal boundary may land one ULP outside.
                candidate[corner, axis] = np.nextafter(boundary, 0.)
                actual = placement_details(candidate, np.zeros(3), GEOMETRY)
        assert actual[gate] is accepts
        assert actual['success'] is accepts
    speed = .03 + delta
    actual = placement_details(points, np.array([speed, 0., 0.]), GEOMETRY)
    assert actual['speed_m_s'] == speed
    assert actual['success'] is (delta < 0)


def test_region_inclusive_and_speed_strict_and_rotated_corners():
    points=np.array([[x,y,z] for x in (-1,1) for y in (-1,1) for z in (-1,1)],dtype=float)
    assert placement_details(points,np.zeros(3),GEOMETRY,relation='inside_region_and_settled',bounds_m=((-1,-1,-1),(1,1,1)))['success']
    assert not placement_details(points,np.array([.03,0,0]),GEOMETRY,relation='inside_region_and_settled',bounds_m=((-1,-1,-1),(1,1,1)))['success']
    pose=np.eye(4);pose[:2,:2]=[[0,-1],[1,0]]
    result=numpy_corners(pose,np.eye(4),(.02,.04,.06))
    np.testing.assert_array_equal(result[0],[.02,-.01,-.03])

from robot_learning_workbench.tasks.registry import TaskError


def test_tensor_speed_equality_uses_tensor_threshold_rounding():
    import torch
    points=torch.zeros((8,3),dtype=torch.float32)
    # float32(.03) is below Python float(.03), but original Tensor comparison is equal.
    result=placement_details(points,torch.tensor([.03,0,0],dtype=torch.float32),GEOMETRY)
    assert result['speed_ok'] is False


@pytest.mark.parametrize('relation',['unknown','',None])
def test_unknown_placement_relation_does_not_fall_back(relation):
    with pytest.raises(TaskError):placement_details(np.zeros((8,3)),np.zeros(3),GEOMETRY,relation=relation)


from robot_learning_workbench.tasks.pick_place import create_stable_grasp, GraspParams


def sample(tick,params=None):
    return dict(episode_id='episode',env_index=0,tick=tick,phase='post_step',dt_s=.05,
        grasp_inputs=dict(object_id='red',relative=[0,0,.02],relative_quat=[1,0,0,0],
            ee_position=[tick*.002,0,0],object_position=[tick*.002,0,.02],quaternion_order='wxyz'),
        contacts=dict(left=True,right=True,source_definition='mujoco_body_pair_dist_le_0'))


def test_factory_post_step_update_and_pre_step_snapshot_are_distinct():
    tracker=create_stable_grasp(params=GraspParams('red'),episode=dict(episode_id='episode',env_index=0,control_dt_s=.05))
    stored=[];signals=[]
    for tick in range(7):
        stored.append(tracker.completed)
        signals.append(tracker.update(sample(tick)))
    assert next(i for i,x in enumerate(signals) if x.value)==4
    assert next(i for i,x in enumerate(stored) if x)==5
    assert signals[0].value is False
    assert signals[4].phase=='post_step' and signals[4].tick==4
    assert signals[4].diagnostics['object_id']=='red'
    with pytest.raises(TypeError):signals[4].diagnostics['stable']=False
    other=create_stable_grasp(params=GraspParams('red'),episode=dict(episode_id='other',env_index=1,control_dt_s=.05))
    assert other.completed is False


def test_stable_grasp_accepts_ulp_difference_in_30_hz_control_period():
    tracker=create_stable_grasp(params=GraspParams('red'),episode=dict(episode_id='episode',env_index=0,control_dt_s=1/30))
    signals=[tracker.update(sample(tick)|{'dt_s':(1/210)*7}).value for tick in range(7)]
    assert signals==[False]*6+[True]


@pytest.mark.parametrize('change',[
    {'phase':'pre_step'},{'tick':True},{'episode_id':'wrong'},{'env_index':1},{'dt_s':.01},
    {'contacts':{'left':None,'right':True,'source_definition':'mujoco_body_pair_dist_le_0'}},
    {'contacts':{'left':True,'right':True,'source_definition':''}},
    {'grasp_inputs':{'object_id':'red'}},
])
def test_tracker_bad_live_inputs_do_not_advance_state(change):
    tracker=create_stable_grasp(params=GraspParams('red'),episode=dict(episode_id='episode',env_index=0,control_dt_s=.05))
    with pytest.raises(TaskError):tracker.update(sample(0)|change)
    assert tracker.last_tick is None and not tracker.samples

from robot_learning_workbench.tasks.registry import load_registry,read_module_names,resolve,validate_params
from robot_learning_workbench.tasks.pick_place import PickPlaceParams,SignalValue,grasp_and_placement,v8_placement
from test_task_registry import scene

@pytest.fixture
def task_scene(scene):
    import hashlib
    from scene_contract.package import load_scene
    root=scene.root;data=json.loads((root/'scene.json').read_text())
    data['objects']['red']['task_geometry']={'dimensions_m':list(GEOMETRY.object_dimensions_m)}
    data['objects']['cup']['task_geometry']={'dimensions_m':list(GEOMETRY.target_dimensions_m),
        'wall_m':GEOMETRY.wall_m,'bottom_diameter_m':GEOMETRY.bottom_diameter_m}
    (root/'scene.json').write_text(json.dumps(data))
    manifest=json.loads((root/'manifest.json').read_text())
    for entry in manifest['files']:
        path=root/entry['path'];entry.update(size_bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (root/'manifest.json').write_text(json.dumps(manifest))
    return load_scene(root/'scene.json')


def prepared(registry,scene,name='pick_place.annotation',stage='annotation'):
    spec=resolve(registry,name,kind='acceptance' if stage!='simulation_evaluation' else 'predicate',stage=stage,engine='mujoco')
    p=validate_params(registry,name,{'object':'red','target':'cup'},kind=spec.kind,stage=stage,engine='mujoco',scene=scene,selected_objects=('red',))
    return spec,p


def final_sample(grasp=True,placed=True):
    points=np.zeros((8,3))
    if not placed:points[:,0]=1
    return dict(tick=10,phase='episode_end',placement_points={'red':{'target_id':'cup','points':points}},
        linear_velocities={'red':np.zeros(3)},signals={'grasp':SignalValue(grasp,9,'post_step',{'object_id':'red'})})


def test_default_list_registers_plain_functions_without_engine_import(task_scene):
    r=load_registry(read_module_names(ROOT/'robot_learning_workbench/task_modules.yaml'))
    spec,p=prepared(r,task_scene)
    assert spec.callable is grasp_and_placement
    assert "pick_place.v8_annotation" not in r.functions
    assert p._geometry==GEOMETRY
    assert spec.callable(final_sample(),params=p) is True
    assert not spec.callable(final_sample(grasp=False),params=p)
    assert not spec.callable(final_sample(placed=False),params=p)
    evaluation,e=prepared(r,task_scene,'pick_place.v8_evaluation','simulation_evaluation')
    s=final_sample(grasp=False);s['phase']='post_step'
    assert evaluation.callable(s,params=e) is True  # Placement-only, regardless of grasp.
    with pytest.raises(TaskError):resolve(r,'pick_place.annotation',kind='acceptance',stage='source',engine='mujoco')
    assert not any('source' in spec.stages for name,spec in r.functions.items() if name.startswith('pick_place.'))


@pytest.mark.parametrize('stage,name',[('annotation','pick_place.annotation'),('datagen','pick_place.v8_datagen')])
@pytest.mark.parametrize('grasp,placed',[(False,False),(False,True),(True,False),(True,True)])
def test_physical_acceptance_truth_table(task_scene,stage,name,grasp,placed):
    r=load_registry(('robot_learning_workbench.tasks.pick_place',));spec,p=prepared(r,task_scene,name,stage)
    assert spec.callable(final_sample(grasp,placed),params=p)==(grasp and placed)


def test_missing_or_unbound_input_is_not_false_success(task_scene):
    r=load_registry(('robot_learning_workbench.tasks.pick_place',));spec,p=prepared(r,task_scene)
    for changed in ({'signals':{}},{'signals':{'grasp':None}},{'signals':{'grasp':SignalValue(True,11,'post_step',{'object_id':'red'})}}):
        with pytest.raises(TaskError):spec.callable(final_sample()|changed,params=p)
    with pytest.raises(TaskError):v8_placement(final_sample(),params=PickPlaceParams('red','cup'))


@pytest.mark.parametrize('points,velocity',[(np.zeros((7,3)),np.zeros(3)),(np.full((8,3),np.nan),np.zeros(3)),(np.zeros((8,3)),np.full(3,np.inf))])
def test_bad_placement_arrays_rejected(points,velocity):
    with pytest.raises(TaskError):placement_details(points,velocity,GEOMETRY)

@pytest.mark.parametrize('dt',[0,-1,float('nan'),float('inf'),'0.05',True])
def test_invalid_factory_period(dt):
    with pytest.raises(TaskError):create_stable_grasp(params=GraspParams('red'),episode=dict(episode_id='episode',env_index=0,control_dt_s=dt))


def test_invalid_signal_is_not_coerced_to_boolean(task_scene):
    r=load_registry(('robot_learning_workbench.tasks.pick_place',));spec,p=prepared(r,task_scene)
    s=final_sample();s['signals']['grasp']=SignalValue(None,9,'post_step',{'object_id':'red'})
    with pytest.raises(TaskError):spec.callable(s,params=p)


def test_geometry_is_not_recipe_input_and_conventions_do_not_change_mid_episode(task_scene):
    r=load_registry(('robot_learning_workbench.tasks.pick_place',))
    with pytest.raises(TaskError):validate_params(r,'pick_place.annotation',{'object':'red','target':'cup','_geometry':{}},kind='acceptance',stage='annotation',scene=task_scene)
    tracker=create_stable_grasp(params=GraspParams('red'),episode=dict(episode_id='episode',env_index=0,control_dt_s=.05))
    tracker.update(sample(0));s=sample(1);s['grasp_inputs']['quaternion_order']='xyzw'
    with pytest.raises(TaskError):tracker.update(s)
    assert tracker.last_tick==0


from robot_learning_workbench.tasks.pick_place import release_evidence


def test_release_and_drop_diagnostics_never_cancel_completed_grasp():
    tracker=StableGrasp(.05,None)
    for i in range(5):feed(tracker,i)
    state=(None,None,False,0,None)
    state=release_evidence(tracker,[0,0,0],[True,True],[0]*6,4,20,*state)
    for i in range(5,9):state=release_evidence(tracker,[.01,0,0],[False,False],[0]*6,i,20,*state)
    assert state[-1]==8 and tracker.completed
    opened=release_evidence(tracker,[.01,0,0],[False,False],[0]*5+[.001],9,20,*state)
    assert opened[2] and opened[3]==0 and tracker.completed

from robot_learning_workbench.tasks.pick_place import object_metrics

@pytest.mark.parametrize('movement',[.04-1e-9,.04,.04+1e-9])
def test_evaluation_transport_remains_separate_from_placement(movement):
    state={};p={'red':np.array([movement,0.,0.])}
    result=object_metrics(['red'],'red',p,np.zeros(3),state,grasp=True,place=True,initial_positions={'red':np.zeros(3)})
    assert result['place_success'] is True
    assert result['transport_success']==(movement>.04)
    assert result['full_task_success']==(movement>.04)
    assert result['target_selection_accuracy'] is None
    assert result['wrong_object_approach'] is None


def test_wrong_target_corner_input_rejected(task_scene):
    r=load_registry(('robot_learning_workbench.tasks.pick_place',));spec,p=prepared(r,task_scene)
    s=final_sample();s['placement_points']['red']={'target_id':'another_cup','points':np.zeros((8,3))}
    with pytest.raises(TaskError):spec.callable(s,params=p)


def test_explicit_target_corner_input_accepted(task_scene):
    r=load_registry(('robot_learning_workbench.tasks.pick_place',));spec,p=prepared(r,task_scene)
    s=final_sample();s['placement_points']['red']={'target_id':'cup','points':np.zeros((8,3))}
    assert spec.callable(s,params=p) is True


@pytest.mark.parametrize('metric_target,limit', [('cup', .01), ('other_cup', .03)])
@pytest.mark.parametrize('metrics_first', [True, False])
def test_placement_signal_follows_decision_without_overwriting_metrics(metric_target, limit, metrics_first):
    from types import SimpleNamespace
    from robot_learning_workbench.recipe import _function_bindings
    from robot_learning_workbench.tasks.evaluation import post_evaluation
    from robot_learning_workbench.tasks.execution import add_placement_points, placement_signal

    cup = {'task_geometry': {'dimensions_m': GEOMETRY.target_dimensions_m, 'wall_m': GEOMETRY.wall_m}}
    scene = SimpleNamespace(scene={'objects': {
        'red': {'role': 'task_object', 'task_geometry': {'dimensions_m': GEOMETRY.object_dimensions_m}},
        'cup': cup, 'other_cup': cup,
    }})
    functions = {
        'success': {'function': 'pick_place.v8_evaluation', 'params': {'object': 'red', 'target': 'cup'}},
        'metrics': {'function': 'pick_place.v8_metrics',
                    'params': {'object': 'red', 'target': metric_target, 'max_speed_m_s': limit}},
    }
    if metrics_first:
        functions = dict(reversed(functions.items()))
    registry = load_registry(('robot_learning_workbench.tasks.pick_place',))
    spec = SimpleNamespace(objects={}, stage='simulation_evaluation', functions=functions)
    bindings = _function_bindings(SimpleNamespace(spec=spec), scene, registry, ('red',), 'mujoco')
    plan = SimpleNamespace(function_bindings=bindings, scene=scene, tasks=registry, object_order=('red',))
    poses = {name: np.eye(4) for name in scene.scene['objects']}
    poses['other_cup'][0, 3] = .2
    row = add_placement_points(plan, dict(
        tick=0, phase='post_step', object_poses=poses, eef_pose=np.eye(4),
        linear_velocities={'red': np.array([.02, 0., 0.])},
    ))
    report = {}
    placed, _ = post_evaluation(plan, row, {}, {}, {}, {}, report)
    assert placed is True and placement_signal(plan, row) is True
    metric = report['declared_metrics']['metrics']
    assert metric['success'] is False
    assert metric['wall_ok'] is (metric_target == 'cup')
    assert metric['speed_ok'] is (limit > .02)


def test_bound_geometry_parameters_cannot_change_object_after_validation(task_scene):
    from dataclasses import FrozenInstanceError
    r=load_registry(('robot_learning_workbench.tasks.pick_place',));_,params=prepared(r,task_scene)
    with pytest.raises(FrozenInstanceError):params.object='blue'


@pytest.mark.parametrize('angle_deg',[10,45,80])
@pytest.mark.parametrize('both',[True,False])
def test_gripper_angle_does_not_replace_physical_contact(task_scene,angle_deg,both):
    registry=load_registry(('robot_learning_workbench.tasks.pick_place',))
    tracker=create_stable_grasp(params=GraspParams('red'),episode=dict(episode_id='episode',env_index=0,control_dt_s=.05))
    q=np.array([0.]*5+[np.deg2rad(angle_deg)])
    for tick in range(5):
        row=sample(tick)
        row['contacts']['right']=both
        signal=tracker.update(dict(row,joint_positions=q))
    assert signal.value is both
    final=dict(final_sample(),joint_positions=q,signals={'grasp':signal})
    for name,stage in [('pick_place.annotation','annotation'),('pick_place.v8_datagen','datagen')]:
        spec,p=prepared(registry,task_scene,name,stage)
        assert spec.callable(final,params=p) is both
    spec,p=prepared(registry,task_scene,'pick_place.v8_evaluation','simulation_evaluation')
    assert spec.callable(dict(final,phase='post_step'),params=p) is True


def test_release_delta_uses_radians_and_does_not_clear_grasp():
    tracker=StableGrasp(.05,None)
    for i in range(5):
        feed(tracker,i)
    base=[0.]*5+[np.deg2rad(30.)]
    args=(tracker,[0,0,0],[True,True])
    state=release_evidence(*args,base,4,20,None,None,False,0,None)
    for delta,expected in [(0.,False),(5e-5,False),(2e-4,True)]:
        actual=release_evidence(*args,[0.]*5+[base[5]+delta],5,20,*state)
        assert actual[2] is expected and tracker.completed


def test_picked_and_placed_distinguishes_push_drop_and_unknown():
    from robot_learning_workbench.tasks.evaluation import measured_pick_release
    from robot_learning_workbench.data.curation import evaluation_summary

    def sample(tick, grip, held):
        return dict(tick=tick, joint_positions=[0]*5 + [grip], contacts={'left': held, 'right': held},
                    grasp_inputs={'relative': np.array([0., 0., 0. if held else .02])})
    opened = [0]*5 + [1.]
    closed = [0]*6
    assert measured_pick_release(sample(1, 1., False), {}, {}, grasp=False, placed=True, command=opened) is False
    assert measured_pick_release({}, {}, {}, grasp=True, placed=True, command=opened) is None
    for grip, applied, expected in [(1., opened, True), (0., opened, False), (1., closed, False)]:
        report, state = {}, {}
        assert not measured_pick_release(sample(1, 0., True), report, state, grasp=True, placed=False, command=closed)
        assert measured_pick_release(sample(2, grip, False), report, state, grasp=True,
                                     placed=True, command=applied) is expected
        assert report['first_separation_post_tick'] == 2
        assert (report.get('first_release_post_tick') == 2) is expected
        assert measured_pick_release(sample(3, 1., False), report, state, grasp=True,
                                     placed=True, command=opened) is expected
    execution = dict(stage='simulation_evaluation')
    rows = [dict(status='success', episode_id=str(i), diagnostics=dict(picked_and_placed=value))
            for i, value in enumerate((True, False, None))]
    summary = evaluation_summary(execution, rows)
    assert summary['success_rate'] == 1.
    assert summary['pick_release'] == dict(measured=2, successes=1, unknown=1, success_rate=.5)
    assert 'pick_release' not in evaluation_summary(dict(execution, expert_round=1), rows)
