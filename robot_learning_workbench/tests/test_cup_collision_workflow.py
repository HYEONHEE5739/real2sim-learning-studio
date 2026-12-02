"""Read-only tests using the registered refit and an isolated re-export."""
from pathlib import Path

import numpy as np
import pytest

from real2sim_builder.files import read, sha, write
from scene_contract.package import load_scene, verify_files

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / 'workbench_runs/scenes/colorblock-pickplace'
PACKAGE = PROJECT / 'exports/refit_001-modular-isaac-mujoco'


@pytest.fixture
def actual_refit():
    manifest = PACKAGE / 'manifest.json'
    if not manifest.is_file():
        pytest.skip('The saved refit is available only in the local Studio workspace')
    protected = {path: sha(path) for path in (manifest, PROJECT / 'project.yaml')}
    package = load_scene(PACKAGE / 'scene.json')
    yield package
    verify_files(package.root, package.files)
    assert {path: sha(path) for path in protected} == protected


def test_registered_refit_prepares_default_cup_predicate_and_detects_mujoco_seating(actual_refit, tmp_path):
    import mujoco

    from robot_learning_workbench.cli import prepare
    from robot_learning_workbench.engines.mujoco.model import build_model
    from robot_learning_workbench.engines.mujoco.source import resolved_model_config
    from robot_learning_workbench.engines.mujoco.state import read_sample, restore_episode
    from robot_learning_workbench.tasks import pick_place
    from robot_learning_workbench.tasks.execution import add_placement_points, predicate
    from robot_learning_workbench.tasks.registry import validate_params

    assert 'wall_m' not in actual_refit.scene['objects']['cup_far']['task_geometry']
    policy = tmp_path / 'policy'
    policy.mkdir()
    write(policy / 'config.json', {'type': 'act'})
    params = {'object': 'red_block', 'target': 'cup_far'}
    recipe = tmp_path / 'eval.yaml'
    write(recipe, {'schema_version': 1, 'stage': 'simulation_evaluation', 'engine': 'mujoco',
                   'inputs': {'scene': str(PROJECT), 'scene_revision': actual_refit.identity.revision,
                              'policy': str(policy)},
                   'execution': {'episodes': 1, 'seed': 1},
                   'objects': {'red_block': {'placement': {'function': 'placement.fixed_xy',
                               'params': {'frame': 'world', 'support': 'desk', 'xy_m': [-.019, -.264]}}}},
                   'functions': {'success': {'function': 'pick_place.v8_evaluation', 'params': params}},
                   'output': {'directory': str(tmp_path / 'output')}})
    plan = prepare(recipe, task_modules=str(ROOT / 'robot_learning_workbench/task_modules.yaml'))
    assert plan.scene.identity == actual_refit.identity
    binding = plan.function_bindings['success'].params
    assert binding.relation == 'contained_and_settled'
    geo = binding._geometry
    assert .0011 < geo.wall_m < .0015
    assert geo.floor_z_m == pytest.approx(-.0288, abs=1e-7)
    assert geo.rim_z_m == pytest.approx(.0315, abs=1e-7)
    # These Prepare bindings use the same sealed cavity in both engines.
    for stage, fn in [('annotation', 'annotation'), ('datagen', 'v8_datagen')]:
        for engine in ('mujoco', 'isaac'):
            acceptance = validate_params(plan.tasks, 'pick_place.' + fn, params, kind='acceptance',
                                         stage=stage, engine=engine, scene=actual_refit)
            assert acceptance._geometry == geo

    model, bindings = build_model(plan.scene, resolved_model_config(plan))
    data = mujoco.MjData(model)
    index, _ = bindings.object_indices['red_block']

    def settle(*, over_cup):
        restore_episode(model, data, bindings, None)
        if over_cup:
            cup = model.body('cup_far')
            data.qpos[index:index + 3] = data.xpos[cup.id] + data.xmat[cup.id].reshape(3, 3) @ np.array([0., 0., .06])
            data.qpos[index + 3:index + 7] = model.body_quat[cup.id]
        mujoco.mj_forward(model, data)
        for _ in range(600):
            mujoco.mj_step(model, data)
        sample = add_placement_points(plan, read_sample(model, data, bindings, 'post_step', 60))
        return sample, predicate(plan, 'success', sample)

    seated, success = settle(over_cup=True)
    assert success
    points = seated['placement_points']['red_block']['points']
    assert points[:, 2].min() == pytest.approx(geo.floor_z_m, abs=.001)
    outside, success = settle(over_cup=False)
    assert not success
    assert pick_place.v8_metrics(outside, params=binding)['speed_ok']

    torch = pytest.importorskip('torch')
    result = pick_place.placement_details(torch.as_tensor(points, dtype=torch.float32),
        torch.as_tensor(seated['linear_velocities']['red_block'], dtype=torch.float32), geo)
    assert result['success']


def test_temporary_refit_export_records_inferred_geometry_without_rewriting_original(actual_refit, tmp_path):
    from real2sim_builder.automation import agent_export_inputs
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.export import export_revision, verify_package
    from real2sim_builder.project import Project

    project = Project(PROJECT, read_only=True)
    candidate = Candidate(project, 'refit_001')
    protected = [candidate.root / name for name in ('candidate.json', 'metrics.json', 'candidate_scene.yaml')]
    before = [sha(path) for path in protected]
    native, required = agent_export_inputs(project, candidate.scene)
    destination = tmp_path / 'cup-geometry-export'
    identity = export_revision(project, destination=destination, candidate=candidate.name,
                               allow_unvalidated=True, native_options=native, required_files=required)
    exported = verify_package(destination)
    assert exported.identity == identity
    authored = {row['id']: row for row in read(destination / 'authored_scene.json')['objects']}
    for name in ('cup_far', 'cup_near'):
        geometry = read(destination / 'scene.json')['objects'][name]['task_geometry']
        assert geometry == authored[name]['task_geometry']
        assert geometry['wall_m'] == pytest.approx(.00124446, abs=1e-7)
        assert geometry['floor_thickness_m'] == pytest.approx(.0027, abs=1e-7)
        assert geometry['radial_sections_m'][-1][1] > geometry['radial_sections_m'][0][1]
        assert exported.scene['objects'][name]['collision'] == actual_refit.scene['objects'][name]['collision']
    assert [sha(path) for path in protected] == before


def test_export_preserves_explicit_cup_geometry(tmp_path, monkeypatch):
    from copy import deepcopy
    from test_export_registration import export_project
    from real2sim_builder.export import export_revision

    _, project = export_project(tmp_path)
    scene = project.scene
    cup = deepcopy(scene['objects'][1])
    explicit = {'dimensions_m': [.060, .060, .060], 'wall_m': .002,
                'bottom_diameter_m': .050, 'floor_z_m': -.026, 'rim_z_m': .030}
    cup.update(id='cup', role='receptacle', task_geometry=explicit)
    cup['collision'] = {'type': 'container', 'wall': {'value': .003, 'provenance': 'measured', 'evidence': []}}
    scene['objects'].append(cup)
    project.save_scene(scene)
    write(project.root / 'working/validation/report.json',
          {'passed': False, 'input_signature': project.signature()})

    def no_inference(*args, **kwargs):
        pytest.fail('Explicit wall geometry must bypass inference')
    monkeypatch.setattr('scene_contract.container_geometry.infer_container_geometry', no_inference)
    destination = project.root / 'exports/review'
    export_revision(project, destination=destination, allow_unvalidated=True)
    assert read(destination / 'scene.json')['objects']['cup']['task_geometry'] == explicit
    authored = next(row for row in read(destination / 'authored_scene.json')['objects'] if row['id'] == 'cup')
    assert authored['task_geometry'] == explicit
