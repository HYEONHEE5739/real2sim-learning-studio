"""Episode-start placement against final poses and fixed collision geometry."""
from types import SimpleNamespace

import mujoco
import numpy as np
import pytest

from scene_contract.package import SceneIdentity
from robot_learning_workbench.engines.mujoco.source import reset_placements
from robot_learning_workbench.engines.mujoco.state import snapshot
from robot_learning_workbench.tasks.placement import PlacementParams, SurfaceParams, WorkspaceParams, validate_params
from robot_learning_workbench.tasks.registry import TaskError, load_registry


def contact_batch(second_xy, *, include_fixed=True):
    def frame(x, y, z, parent='world'):
        pose = np.eye(4)
        pose[:3, 3] = [x, y, z]
        return {'parent': parent, 'T_parent_from_frame': pose.tolist(), 'state': 'reference'}

    def box(name, role, size):
        return {'role': role, 'frame_id': name, 'task_geometry': {'dimensions_m': size}, 'collision': {
            'kind': 'primitive', 'primitive': 'box', 'dimensions_m': size,
        }}

    scene = SimpleNamespace(scene={
        'frames': {'world': frame(0, 0, 0, None), 'desk': frame(0, 0, 0),
                   'red': frame(-.12, 0, .022), 'blue': frame(0, 0, .022), 'cup': frame(0, .11, .05)},
        'objects': {'desk': box('desk', 'support_surface', [.4, .4, .02]),
                    'red': box('red', 'task_object', [.024]*3),
                    'blue': box('blue', 'task_object', [.024]*3),
                    'cup': box('cup', 'receptacle', [.05, .05, .08])},
        'supports': {'desk': {'object_id': 'desk', 'placement_frame_id': 'world'}},
    })
    tasks = load_registry(('robot_learning_workbench.tasks.placement',))
    bindings = {}
    for name, xy in [('red', (0., 0.)), ('blue', second_xy)]:
        params = SurfaceParams(name, 'world', 'desk', min_center_distance_m=.05)
        validate_params(params, scene)
        bindings[f'objects.{name}.placement'] = SimpleNamespace(
            name='placement.surface_random_xy' if name == 'red' else 'placement.surface_fixed_xy',
            kind='placement', params=params, request_fields={} if name == 'red' else {'xy_m': xy},
        )
    # A fixed obstacle may be a Scene object or native-only (e.g. a robot geom).
    cup = '<body name="cup" pos="0 .11 .05"><geom type="box" size=".025 .025 .04"/></body>'
    if not include_fixed:
        cup = '<geom name="native_only" type="box" pos="0 .11 .05" size=".025 .025 .04"/>'
    model = mujoco.MjModel.from_xml_string(f'''<mujoco><worldbody>
        <body name="desk"><geom type="box" size=".2 .2 .01"/></body>
        <body name="red" pos="-.12 0 .022"><freejoint/><geom size=".012 .012 .012" type="box"/></body>
        <body name="blue" pos="0 0 .022"><freejoint/><geom size=".012 .012 .012" type="box"/></body>
        {cup}</worldbody></mujoco>''')
    state = mujoco.MjData(model)
    mujoco.mj_forward(model, state)
    body_names = ('desk', 'red', 'blue', 'cup') if include_fixed else ('desk', 'red', 'blue')
    engine = SimpleNamespace(
        model_sha256='0'*64, scene_identity=SceneIdentity('fixture', 'spawn', '0'*64),
        object_body_ids={name: model.body(name).id for name in body_names},
        object_indices={'red': (0, 0), 'blue': (7, 6)},
    )
    plan = SimpleNamespace(scene=scene, object_order=('red', 'blue'), tasks=tasks, function_bindings=bindings)
    return plan, model, state, engine


def test_red_can_spawn_at_blues_previous_pose_and_batch_is_applied_once(monkeypatch):
    plan, model, state, engine = contact_batch((.12, 0.))
    draws = iter(([0., 0.],))
    monkeypatch.setattr(np.random, 'default_rng', lambda: SimpleNamespace(uniform=lambda *args: next(draws)))
    original_forward = mujoco.mj_forward
    forwards = []

    def forward(model, data):
        forwards.append(data.qpos.copy())
        original_forward(model, data)

    monkeypatch.setattr(mujoco, 'mj_forward', forward)
    records = reset_placements(plan, model, state, engine)
    assert list(records) == ['red', 'blue']
    assert len(forwards) == 1
    np.testing.assert_allclose(state.xpos[model.body('red').id], [0., 0., .022], atol=1e-12)
    np.testing.assert_allclose(state.xpos[model.body('blue').id], [.12, 0., .022], atol=1e-12)


def test_fixed_cup_stays_occupied_without_reusing_moving_positions(monkeypatch):
    plan, model, state, engine = contact_batch((.12, 0.))
    draws = iter(([0., .11], [0., 0.]))
    monkeypatch.setattr(np.random, 'default_rng', lambda: SimpleNamespace(uniform=lambda *args: next(draws)))
    records = reset_placements(plan, model, state, engine)
    assert records['red']['validation']['attempts'] == 2
    np.testing.assert_allclose(state.xpos[model.body('cup').id], [0., .11, .05])


def test_legacy_random_avoids_fixed_cup_and_preserves_clearance(monkeypatch):
    plan, model, state, engine = contact_batch((.12, 0.))
    red = plan.function_bindings['objects.red.placement']
    red.name = 'placement.random_xy'
    red.params = PlacementParams('red', 'world', 'desk')
    validate_params(red.params, plan.scene)
    draws = iter(([0., .11], [0., 0.]))
    monkeypatch.setattr(np.random, 'default_rng', lambda: SimpleNamespace(uniform=lambda *args: next(draws)))
    records = reset_placements(plan, model, state, engine)
    assert records['red']['validation']['attempts'] == 2
    np.testing.assert_allclose(state.xpos[model.body('red').id], [0., 0., .025])


@pytest.mark.parametrize('engine_name', ['mujoco', 'isaac'])
@pytest.mark.parametrize('obstacle_role', ['background', 'workspace'])
def test_mixed_placement_checks_colliders_for_fixed_siblings(monkeypatch, engine_name, obstacle_role):
    plan, model, simulation, engine = contact_batch((0., .11))
    scene = plan.scene.scene
    scene['objects']['cup']['role'] = obstacle_role
    scene['objects']['paper'] = {'role': 'workspace', 'frame_id': 'paper', 'collision': {
        'kind': 'primitive', 'primitive': 'box', 'dimensions_m': [.4, .4, .0005],
    }}
    scene['frames']['paper'] = {**scene['frames']['world'], 'parent': 'world'}
    red = plan.function_bindings['objects.red.placement']
    red.params = WorkspaceParams('red', 'paper', 'desk', 'paper')
    red.name = 'placement.random_workspace'
    validate_params(red.params, plan.scene)
    validate_params(plan.function_bindings['objects.blue.placement'].params, plan.scene)
    monkeypatch.setattr(np.random, 'default_rng', lambda: SimpleNamespace(uniform=lambda *args: [0., 0.]))
    if engine_name == 'mujoco':
        before = snapshot(model, simulation, engine)
        with pytest.raises(TaskError, match='objects.blue.placement: projected_overlap_or_separation'):
            reset_placements(plan, model, simulation, engine)
        assert snapshot(model, simulation, engine) == before
    else:
        import torch
        from robot_learning_workbench.engines.isaac import source, state

        env = SimpleNamespace(scene=SimpleNamespace(env_origins=torch.zeros((1, 3))),
                              cfg=SimpleNamespace(workbench_inputs={'active_object_ids': plan.object_order,
                                  'compiled_physics': {'objects': {
                                      name: {'collision': True} for name in scene['objects']
                                  }}}))
        initial = {'rigid_object': {
            name: {'root_pose': np.array([[*simulation.xpos[model.body(name).id], 1., 0., 0., 0.]]),
                   'root_velocity': np.zeros((1, 6))}
            for name in plan.object_order
        }}
        writes = []
        monkeypatch.setattr(source, 'initial_state', lambda *args: writes[-1] if writes else initial)
        monkeypatch.setattr(state, 'restore_episode', lambda _env, _ids, payload, **_: writes.append(payload))
        with pytest.raises(TaskError, match='objects.blue.placement: projected_overlap_or_separation'):
            source.reset_placements(plan, env)
        assert not writes


@pytest.mark.parametrize('collider', ['planned_block', 'native_only'])
def test_rejected_batch_preserves_entire_mujoco_state(monkeypatch, collider):
    second = (.04, 0.) if collider == 'planned_block' else (0., .11)
    plan, model, state, engine = contact_batch(second, include_fixed=False)
    monkeypatch.setattr(np.random, 'default_rng', lambda: SimpleNamespace(uniform=lambda *args: [0., 0.]))
    before = snapshot(model, state, engine)
    reason = 'center_distance_below_minimum' if collider == 'planned_block' else 'Native collision query rejected batch'
    with pytest.raises(TaskError, match=reason):
        reset_placements(plan, model, state, engine)
    assert snapshot(model, state, engine) == before


@pytest.mark.parametrize('fail_write, expect_writes', [(False, 1), (True, 2)])
def test_isaac_plan_writes_one_environment_and_restores_snapshot_on_error(monkeypatch, fail_write, expect_writes):
    from robot_learning_workbench.engines.isaac import source, state
    import torch

    plan, _, _, _ = contact_batch((.12, 0.))
    origins = torch.tensor([[0., 0., 0.], [1.25, .75, 0.]])
    env = SimpleNamespace(scene=SimpleNamespace(env_origins=origins),
                          cfg=SimpleNamespace(workbench_inputs={'active_object_ids': plan.object_order, 'compiled_physics': {'objects': {
                              name: {'collision': True} for name in plan.scene.scene['objects']
                          }}}))
    origin = origins[1].numpy()
    initial = {'rigid_object': {
        name: {'root_pose': np.array([np.r_[np.asarray(pos) + origin, [1., 0., 0., 0.]]]),
               'root_velocity': np.ones((1, 6))}
        for name, pos in [('red', (-.12, 0., .022)), ('blue', (0., 0., .022)), ('cup', (0., .11, .05))]
    }}
    writes = []

    resets = []

    def restore(engine, ids, payload, *, reset_first=True):
        assert engine is env and ids == [1]
        resets.append(reset_first)
        writes.append(payload)
        if fail_write and len(writes) == 1:
            raise RuntimeError('fixture partial write')

    monkeypatch.setattr(source, 'initial_state', lambda env, index: writes[-1] if writes else initial)
    monkeypatch.setattr(state, 'restore_episode', restore)
    draws = iter(([0., .11], [0., 0.]))
    monkeypatch.setattr(np.random, 'default_rng', lambda: SimpleNamespace(uniform=lambda *args: next(draws)))
    if fail_write:
        with pytest.raises(RuntimeError, match='partial write') as error:
            source.reset_placements(plan, env, env_index=1, reset_first=False)
        assert writes[-1] is initial
        assert all(row['applied'] is False for row in error.value.placement_records.values())
    else:
        records = source.reset_placements(plan, env, env_index=1, reset_first=False)
        assert records['red']['validation']['attempts'] == 2
        assert all(row['applied'] and not row['physical_collision_checked'] for row in records.values())
    assert len(writes) == expect_writes
    assert resets == ([False, True] if fail_write else [False])
    assert writes[0]['rigid_object']['cup'] is initial['rigid_object']['cup']
    np.testing.assert_allclose(writes[0]['rigid_object']['red']['root_pose'][0, :3], origin + [0., 0., .022])
    np.testing.assert_array_equal(initial['rigid_object']['red']['root_velocity'], np.ones((1, 6)))


def test_saved_spawn_coverage_uses_observed_initial_pose_and_scene_frame(tmp_path):
    h5py = pytest.importorskip('h5py')
    from dataclasses import asdict
    from robot_learning_workbench.data.placement_coverage import start_position_coverage

    identity = SceneIdentity('fixture', 'spawn', '0'*64)
    package = SimpleNamespace(identity=identity, scene={'objects': {'red': {}}, 'frames': {
        'world': {'parent': None, 'T_parent_from_frame': np.eye(4).tolist(), 'state': 'reference'},
        'robot_base': {'parent': 'world', 'T_parent_from_frame': np.eye(4).tolist(), 'state': 'reference'},
        'paper': {'parent': 'world', 'T_parent_from_frame': [[1, 0, 0, .1], [0, 1, 0, .1],
                                                           [0, 0, 1, 0], [0, 0, 0, 1]], 'state': 'reference'},
    }})
    episodes = []
    path = tmp_path / 'positions.hdf5'
    with h5py.File(path, 'w') as file:
        for key, xy in [('a', (.1, .1)), ('b', (.15, .13)), ('c', (.5, .1)), ('missing', None)]:
            file.create_group(f'data/{key}')
            if xy is not None:
                poses = np.repeat(np.eye(4)[None], 2, axis=0)
                poses[0, :2, 3] = xy
                poses[1, :2, 3] = [1., 1.]
                file[f'data/{key}/obs/datagen_info/object_pose/red'] = poses
            episodes.append(SimpleNamespace(key=key, episode_id=key, file=path, format='isaac_hdf5', start=1))
    catalog = SimpleNamespace(episodes=episodes, execution={'scene_identity': asdict(identity), 'active_objects': ['red'], 'task_objects': [],
                              'recording': {'pose_frame': 'robot_base', 'units': 'm_rad_s'}})
    result = start_position_coverage(catalog, package, 'red', 'paper', [[-.1, -.1], [.1, .1]], bins=2)
    assert result['samples'] == 3
    assert result['missing_episodes'] == ['missing']
    assert result['outside_bounds'] == 1
    assert result['grid_y_low_to_high'] == [[0, 0], [0, 2]]
