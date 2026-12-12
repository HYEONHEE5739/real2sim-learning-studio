"""Mujoco placement contracts and regressions."""

import hashlib
import json
import mujoco
import numpy as np
import pytest
import yaml

from authoring_fixture import contact_placement_plan
from copy import deepcopy
from pathlib import Path
from real2sim_builder.files import read, sha, write
from robot_learning_workbench.engines.mujoco.placement_preview import (
    load_revision,
    PlacementPreview,
)
from robot_learning_workbench.engines.mujoco.source import reset_placements
from robot_learning_workbench.engines.mujoco.state import snapshot
from robot_learning_workbench.tasks import placement
from robot_learning_workbench.tasks.placement import (
    PlacementParams,
    SurfaceParams,
    validate_params,
    WorkspaceParams,
)
from robot_learning_workbench.tasks.registry import load_registry, TaskError
from scene_contract.package import load_scene, SceneIdentity, verify_files
from types import SimpleNamespace
from unittest.mock import patch


# Cup collision workflow

ROOT = Path(__file__).resolve().parents[2]

PROJECT = ROOT / 'workbench_runs/scenes/colorblock-pickplace'



def registered_cup_revision(project, revision):
    if not (project / 'project.yaml').is_file():
        pytest.skip('The colorblock-pickplace project is available in the local Studio workspace')
    package = load_revision(project, revision)
    assert package.identity.revision == revision
    verify_files(package.root, package.files)
    return package


def test_registered_refit_prepares_default_cup_predicate_and_detects_mujoco_seating(tmp_path):
    import mujoco

    from robot_learning_workbench.cli import prepare
    from robot_learning_workbench.engines.mujoco.model import build_model
    from robot_learning_workbench.engines.mujoco.source import resolved_model_config
    from robot_learning_workbench.engines.mujoco.state import read_sample, restore_episode
    from robot_learning_workbench.tasks import pick_place
    from robot_learning_workbench.tasks.execution import add_placement_points, predicate
    from robot_learning_workbench.tasks.registry import validate_params

    actual_refit = registered_cup_revision(PROJECT, 'refit_001-cup-ids')
    target = 'cup_2'
    protected = [PROJECT / 'project.yaml', actual_refit.root / 'manifest.json']
    original = [sha(path) for path in protected]
    assert 'wall_m' not in actual_refit.scene['objects'][target]['task_geometry']
    policy = tmp_path / 'policy'
    policy.mkdir()
    write(policy / 'config.json', {'type': 'act'})
    params = {'object': 'red_block', 'target': target}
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
            cup = model.body(target)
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
    verify_files(actual_refit.root, actual_refit.files)
    assert [sha(path) for path in protected] == original


def test_temporary_refit_export_records_inferred_geometry_without_rewriting_original(tmp_path):
    from shutil import copytree

    from real2sim_builder.export import export_revision, verify_package
    from real2sim_builder.project import Project

    actual_refit = registered_cup_revision(PROJECT, 'refit_001-cup-ids')
    candidate = PROJECT / 'scratch/agent/refit_001'
    protected = [candidate / name for name in ('candidate.json', 'metrics.json', 'candidate_scene.yaml')]
    protected += [PROJECT / 'project.yaml', actual_refit.root / 'manifest.json']
    before = [sha(path) for path in protected]

    # The sealed authored scene owns its mesh closure. The historical Candidate
    # still points at an earlier checkpoint whose export was relocated.
    project = Project.create(tmp_path / 'scenes', 'cup-geometry-replay')
    copytree(actual_refit.root / 'assets', project.root / 'assets')
    project.save_scene(read(actual_refit.root / 'authored_scene.json'))
    write(project.root / 'working/validation/report.json',
          {'passed': False, 'input_signature': project.signature()})
    destination = tmp_path / 'cup-geometry-export'
    identity = export_revision(project, destination=destination, allow_unvalidated=True)
    exported = verify_package(destination)
    assert exported.identity == identity
    authored = {row['id']: row for row in read(destination / 'authored_scene.json')['objects']}
    for name in ('cup_2', 'cup_1'):
        geometry = read(destination / 'scene.json')['objects'][name]['task_geometry']
        assert geometry == authored[name]['task_geometry']
        assert geometry['wall_m'] == pytest.approx(.00124446, abs=1e-7)
        assert geometry['floor_thickness_m'] == pytest.approx(.0027, abs=1e-7)
        assert geometry['radial_sections_m'][-1][1] > geometry['radial_sections_m'][0][1]
        assert exported.scene['objects'][name]['collision'] == actual_refit.scene['objects'][name]['collision']
    verify_files(actual_refit.root, actual_refit.files)
    assert [sha(path) for path in protected] == before

def test_export_preserves_explicit_cup_geometry(tmp_path, monkeypatch):
    from copy import deepcopy
    from test_mujoco_model import export_registration_export_project as export_project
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


# Placement editor

@pytest.fixture
def package(tmp_path):
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import write
    from test_mujoco_model import native_reconstruction_execution_native_project as native_project

    _,project,_=native_project(tmp_path)
    scene=project.scene
    scene['objects'][1].update(id='red_block',spawn='recipe')
    for name,role,position,size in (
        ('paper','workspace',(.10,.20,.0012),(.18,.16,.0024)),
        ('cup_far','receptacle',(-.185,-.20,.04),(.05,.05,.08)),
    ):
        obj=deepcopy(scene['objects'][0])
        obj.update(id=name,role=role)
        matrix=np.eye(4)
        matrix[:3,3]=position
        if name=='paper':
            matrix[:3,:3]=placement.yaw_matrix(np.deg2rad(17.))
        obj['pose']['value']=matrix.tolist()
        obj['dimensions']['value']=list(size)
        scene['objects'].append(obj)
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    export_revision(project,destination=project.root/'exports/ui-placement',revision='ui-placement',
                    allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    return load_revision(project.root,'ui-placement')

def screen_point(view,world):
    camera=view.mj.mjv_averageCamera(*view.renderer.scene.camera)
    forward,up=camera.forward,camera.up
    right=np.cross(forward,up)
    delta=world-camera.pos
    factor=1 if camera.orthographic else camera.frustum_near/(delta@forward)
    height=camera.frustum_top-camera.frustum_bottom
    return (.5+(delta@right*factor-camera.frustum_center)/(height*4/3),
            (camera.frustum_top-delta@up*factor)/height)

@pytest.mark.parametrize('draw_fails', [False, True])
def test_worker_reopening_releases_first_context_before_drawing_next(monkeypatch, capsys, draw_fails):
    from io import StringIO
    from types import SimpleNamespace
    from robot_learning_workbench.engines.mujoco import placement_worker as worker

    lifecycle = []

    class Preview:
        def __init__(self, name, _objects):
            self.name = name
            self.package = SimpleNamespace(identity=SimpleNamespace(revision=name))
            self.surfaces = self.specs = {}

        def draw(self):
            lifecycle.append(('draw', self.name))
            if draw_fails and self.name == 'next':
                raise RuntimeError('fixture EGL failure')
            return np.zeros((1, 1, 3), dtype=np.uint8)

        def state(self):
            return {}

        def close(self):
            lifecycle.append(('close', self.name))

    monkeypatch.setattr(worker, 'PlacementPreview', Preview)
    monkeypatch.setattr(worker, 'load_revision', lambda path, _revision: path)
    names = ('first', 'next', 'recovered') if draw_fails else ('first', 'next')
    requests = [dict(op='open', args=dict(path=name, revision=name, project='fixture', objects={}))
                for name in names]
    monkeypatch.setattr(worker.sys, 'stdin', StringIO('\n'.join(map(json.dumps, requests))))
    worker.main()

    replies = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    expected = [(True, name) for name in names]
    if draw_fails:
        expected[1] = (False, None)
        assert replies[1]['message'] == 'fixture EGL failure'
    assert [(reply['ok'], reply.get('revision')) for reply in replies] == expected
    assert lifecycle == [(operation, name) for name in names for operation in ('draw', 'close')]

def test_render_pick_drag_and_contact_use_the_registered_model(package):
    view=PlacementPreview(package,{})
    try:
        assert 'red_block' not in view.bindings.object_body_ids
        view.toggle('red_block',True)
        images=[]
        for name in ('3D Free','Side Cam','Top-Down'):
            view.view=name
            image=view.draw().copy()
            assert image.shape==(480,640,3) and image.std()>10
            images.append(image)
        assert len({hashlib.sha256(image).digest() for image in images})==3
        assert view.renderer.scene.camera[0].orthographic
        eye=screen_point(view,view.poses['red_block'][:3,3])
        assert view.pick(*eye)=='red_block'
        target=screen_point(view,np.array([.1,.13,view.poses['red_block'][2,3]]))
        view.pointer('press',*eye,button='left')
        view.pointer('move',*target,button='left')
        view.pointer('release',*target,button='left')
        params=view.contact('red_block')
        np.testing.assert_allclose(view.poses['red_block'][:2,3],[.1,.13],atol=1e-7)
        local=np.linalg.solve(view.frame(params.frame)@params._context['support_pose'],view.poses['red_block'])
        bottom=min((part@local[:3,:3].T+local[:3,3])[:,2].min() for part in params._context['parts'])
        assert bottom==pytest.approx(0.,abs=1e-10)
        state=view.data.qpos.copy()
        view.check_settling()
        np.testing.assert_array_equal(view.data.qpos,state)
        view.pointer('press',*target,button='left')
        view.pointer('move',1.,0.,button='left')
        view.pointer('release',1.,0.,button='left')
        assert abs(view.poses['red_block'][1,3])<=.4-.03+1e-9
        moved=view.poses['red_block'].copy()
        view.toggle('red_block',False)
        assert 'red_block' not in view.bindings.object_body_ids
        view.toggle('red_block',True)
        np.testing.assert_array_equal(view.poses['red_block'],moved)
    finally:
        view.close()

def test_side_preview_matches_mujoco_observation_for_the_same_state(package):
    from robot_learning_workbench.engines.mujoco.rendering import camera_rgb

    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.select(None)
        initial_view=view.view
        view.view='Side Cam'
        shown=view.draw().copy()
        expected=camera_rgb(view.renderer,view.data,'side')
        np.testing.assert_array_equal(shown,expected)
        assert initial_view=='Side Cam'
        assert shown.shape==(480,640,3)
    finally:
        view.close()

def test_yaw_snap_aligns_to_rotated_paper_without_rotating_the_camera(package,tmp_path):
    from robot_learning_workbench.recipe import _function_bindings,read_recipe
    from robot_learning_workbench.tasks.registry import load_registry

    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.edit('red_block',surface='table / paper',xy=[0.,0.])
        view.objects['red_block']['placement']['params']['min_center_distance_m'] = .05
        paper=view.frame('object_paper')
        body=view.bindings.object_body_ids['red_block']
        initial_xy=view.data.xpos[body,:2].copy()
        view.draw()
        camera=view.renderer.scene.camera[0].pos.copy()
        for expected in (0.,90.,180.,270.):
            view.rotate(degrees=expected+12.)
            view.rotate(snap=True)
            params=view.objects['red_block']['placement']['params']
            assert params['frame']=='object_paper'
            assert params['min_center_distance_m'] == .05
            assert params['yaw_rad']==pytest.approx(np.deg2rad(expected))
            np.testing.assert_allclose(view.data.xmat[body].reshape(3,3),
                                       paper[:3,:3]@placement.yaw_matrix(np.deg2rad(expected)),atol=1e-12)
            np.testing.assert_allclose(view.data.xpos[body,:2],initial_xy,atol=1e-12)
        view.draw()
        np.testing.assert_array_equal(view.renderer.scene.camera[0].pos,camera)
        data=dict(schema_version=1,stage='source',engine='mujoco',inputs={'scene':str(package.root/'scene.json')},
                  execution={'single_task':'Place the red block.','num_episodes':1,'episode_time_s':10.},
                  output={'directory':str(tmp_path/'source')},objects=view.objects,functions={})
        recipe=tmp_path/'source.yaml'
        recipe.write_text(yaml.safe_dump(data))
        registry=load_registry(('robot_learning_workbench.tasks.placement',))
        for engine in ('mujoco','isaac'):
            binding=_function_bindings(read_recipe(recipe),package,registry,('red_block',),engine)['objects.red_block.placement']
            np.testing.assert_allclose(binding.request_fields['orientation'],placement.yaw_matrix(1.5*np.pi),atol=1e-12)
            assert binding.params.min_center_distance_m == .05
        reopened=PlacementPreview(package,yaml.safe_load(recipe.read_text())['objects'])
        try:np.testing.assert_allclose(reopened.poses['red_block'],view.poses['red_block'],atol=1e-12)
        finally:reopened.close()
    finally:
        view.close()

def test_selected_cup_and_block_have_cyan_overlay_and_clear_back_to_native_rgb(package):
    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.select(None)
        original=view.draw().copy()
        rgba=view.model.geom_rgba.copy()
        qpos=view.data.qpos.copy()
        for name in ('red_block','cup_far','paper'):
            # A click and the list use the same selection state.
            if name=='red_block':
                pixel=screen_point(view,view.poses[name][:3,3])
                view.pointer('press',*pixel,button='left')
                view.pointer('release',*pixel,button='left')
            else:
                view.select(name)
            assert view.selected==name
            image=view.draw()
            cyan=(image[:,:,2]>image[:,:,0])&(image[:,:,1]>image[:,:,0])
            assert np.count_nonzero(cyan & np.any(image!=original,axis=2))>20
            view.select(None)
            np.testing.assert_array_equal(view.draw(),original)
        np.testing.assert_array_equal(view.model.geom_rgba,rgba)
        np.testing.assert_array_equal(view.data.qpos,qpos)
    finally:
        view.close()

def test_empty_click_clears_selection_and_camera_drag_keeps_it(package):
    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.view='3D Free'
        view.draw()
        point=next((u,v) for u in (.01,.99) for v in (.01,.99) if view.pick(u,v) is None)
        u,v=point
        end=u+(.10 if u<.5 else -.10)
        camera=view.cameras['3D Free']
        before=camera.azimuth
        view.pointer('press',u,v,button='left')
        view.pointer('move',end,v,button='left')
        view.pointer('move',u,v,button='left')
        view.pointer('release',u,v,button='left')
        assert view.selected=='red_block'
        view.pointer('press',u,v,button='left')
        view.pointer('move',end,v,button='left')
        view.pointer('release',end,v,button='left')
        assert camera.azimuth!=before
        view.draw()
        u,v=next((u,v) for u in (.01,.99) for v in (.01,.99) if view.pick(u,v) is None)
        view.pointer('press',u,v,button='left')
        view.pointer('release',u,v,button='left')
        assert view.selected is None
    finally:
        view.close()

def test_random_area_uses_published_bounds_and_round_trips(package,tmp_path):
    from robot_learning_workbench.recipe import _function_bindings, read_recipe
    from robot_learning_workbench.tasks.registry import load_registry

    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.edit('red_block',mode='random',bounds=[[.05,.08],[.15,.18]])
        original=view.poses['red_block'].copy()
        data=dict(schema_version=1,stage='source',engine='mujoco',inputs={'scene':str(package.root/'scene.json')},
                  execution={'single_task':'Place the red block.','num_episodes':1,'episode_time_s':10.},
                  output={'directory':str(tmp_path/'source')},objects=view.objects,functions={})
        recipe=tmp_path/'source.yaml'
        recipe.write_text(yaml.safe_dump(data))
        tasks=load_registry(('robot_learning_workbench.tasks.placement',))
        bindings=_function_bindings(read_recipe(recipe),package,tasks,('red_block',),'mujoco')
        binding=bindings['objects.red_block.placement']
        lo,hi=binding.params.bounds_m
        for _ in range(12):
            draw=placement.contact_random_xy(placement.PlacementRequest('red_block','world','table',
                         rules_id=placement.CONTACT_RULE),params=binding.params)
            assert np.all(draw.pose[:2,3]>=lo) and np.all(draw.pose[:2,3]<=hi)
        reopened=PlacementPreview(package,yaml.safe_load(recipe.read_text())['objects'])
        try:np.testing.assert_allclose(reopened.poses['red_block'],original,atol=1e-12)
        finally:reopened.close()
    finally:
        view.close()


# Random workspace

def test_actual_mujoco_reset_uses_entropy_and_applies_whole_batch(tmp_path):
    import yaml,mujoco
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    from robot_learning_workbench.engines.mujoco.source import resolved_model_config
    from robot_learning_workbench.engines.mujoco.model import build_model
    from robot_learning_workbench.engines.mujoco.source import reset_placements
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    root=Path(__file__).resolve().parents[2]
    spec=yaml.safe_load((root/'docs/evidence/simulation-workflows/mujoco-worker-final.yaml').read_text())
    # Placement reset needs the recorded model settings, not a replay of its videos.
    recording = json.loads((Path(spec['inputs'].pop('dataset'))/'run.json').read_text())
    settings = tmp_path/'physics.json'
    settings.write_text(json.dumps(recording['execution']['model_config']))
    spec['inputs']['engine_config'] = str(settings)
    policy = tmp_path/'policy'
    policy.mkdir()
    write(policy/'config.json', {'type': 'act'})
    spec['inputs']['policy'] = str(policy)
    spec.update(stage='simulation_evaluation', execution={'episodes': 1, 'seed': 1047},
                functions={'success': {'function': 'pick_place.v8_evaluation',
                                       'params': {'object': 'cube_red', 'target': 'cup_a'}}})
    spec['output']['directory']=str(tmp_path/'dataset')
    for item in spec['objects'].values():item['placement']={'function':'placement.random_workspace','params':{'frame':'object_marker','support':'table','workspace':'marker'}}
    path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(spec,sort_keys=False));plan=prepare_recipe(read_recipe(path),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))
    model,b=build_model(plan.scene,resolved_model_config(plan));data=mujoco.MjData(model);restore_episode(model,data,b,None)
    with patch.object(np.random,'default_rng',side_effect=lambda *a,**kw:np.random.Generator(np.random.PCG64(9))) as rng:
        records=reset_placements(plan,model,data,b)
    assert all(call.args==() and call.kwargs=={} for call in rng.call_args_list)
    assert set(records)==set(spec['objects'])
    for name,row in records.items():
        assert row['applied'] and row['validation']['valid']
        np.testing.assert_array_equal(row['applied_world_pose'],row['observed_world_pose'])
    assert not any(c.dist<-1e-6 and (model.geom_bodyid[c.geom1] in [b.object_body_ids[n] for n in spec['objects']] or model.geom_bodyid[c.geom2] in [b.object_body_ids[n] for n in spec['objects']]) for c in data.contact)


# Reset spawn batch

def contact_batch(second_xy, *, include_fixed=True):
    plan = contact_placement_plan(second_xy)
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

@pytest.mark.parametrize('engine_name', ['mujoco'])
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
    before = snapshot(model, simulation, engine)
    with pytest.raises(TaskError, match='objects.blue.placement: projected_overlap_or_separation'):
        reset_placements(plan, model, simulation, engine)
    assert snapshot(model, simulation, engine) == before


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


# Task objects

def test_native_mujoco_removes_optional_bodies_instead_of_only_hiding_them(tmp_path):
    import hashlib
    import numpy as np
    import mujoco
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench.engines.mujoco.model import ModelConfig,build_native_model
    root=tmp_path;xml=['<mujoco><compiler angle="radian"/><worldbody><body name="base">']
    for name in JOINTS:xml.append(f'<body name="link_{name}"><joint name="{name}" type="hinge" range="-2 2"/><geom type="sphere" size=".01" mass=".1"/>')
    xml.append('<site name="tool0"/>');xml.extend('</body>'for _ in JOINTS);xml.append('</body>')
    for name in('red','blue','green'):xml.append(f'<body name="{name}" pos="0 0 .1"><freejoint/><geom name="{name}_collider" type="box" size=".01 .01 .01" mass=".02"/></body>')
    xml.append('</worldbody><actuator>')
    for name in JOINTS:xml.append(f'<position name="motor_{name}" joint="{name}" kp="10"/>')
    xml.append('</actuator></mujoco>');path=root/'native.xml';path.write_text(''.join(xml));(root/'robot.urdf').write_text('<robot name="fixture"/>')
    entries=[SimpleNamespace(path=p.name,sha256=hashlib.sha256(p.read_bytes()).hexdigest())for p in root.iterdir()]
    objects={name:dict(role='task_object',spawn='recipe')for name in('red','blue','green')}
    frames={'world':dict(parent=None,state='reference',T_parent_from_frame=np.eye(4).tolist()),'robot_base':dict(parent='world',state='reference',T_parent_from_frame=np.eye(4).tolist())}
    package=SimpleNamespace(root=root,files=entries,identity=SimpleNamespace(manifest_sha256='a'*64),calibration={'records':{}},scene=dict(objects=objects,frames=frames,cameras={},robot=dict(asset_path='robot.urdf',bindings={'mujoco':dict(asset_path='native.xml',base_body='base')})))
    cfg=ModelConfig((0.,)*6,('blue',),{})
    # Native binding also needs the two named recording cameras.
    path.write_text(path.read_text().replace('</worldbody>','<camera name="side"/><camera name="wrist"/></worldbody>'))
    entries[0].sha256=hashlib.sha256(path.read_bytes()).hexdigest()if entries[0].path=='native.xml'else entries[0].sha256
    for entry in entries:
        if entry.path=='native.xml':entry.sha256=hashlib.sha256(path.read_bytes()).hexdigest()
    before=path.read_bytes();model,binding=build_native_model(package,cfg)
    assert binding.dynamic_objects==('blue',) and set(binding.object_body_ids)=={'blue'}
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,'red')==-1
    assert mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_GEOM,'green_collider')==-1
    preview,pose_binding=build_native_model(package,ModelConfig((0.,)*6,(),{}),pose_only=True)
    assert set(pose_binding.object_body_ids)=={'red','blue','green'}
    assert pose_binding.dynamic_objects==()
    assert preview.body('red').id>=0
    assert path.read_bytes()==before


# Workspace contact surface

def workspace_scene(sheet_z):
    def frame(z):
        pose=np.eye(4);pose[2,3]=z
        return {'parent':'world','T_parent_from_frame':pose.tolist(),'state':'reference'}
    def box(role,frame_id,dimensions):
        return {'role':role,'frame_id':frame_id,'collision':{'kind':'primitive','primitive':'box','dimensions_m':dimensions}}
    return SimpleNamespace(scene={
        'frames':{'world':{'parent':None,'T_parent_from_frame':np.eye(4).tolist(),'state':'reference'},
                  'table_frame':frame(.025),'object_marker':frame(sheet_z),'red_frame':frame(.08)},
        'objects':{'table':box('support','table_frame',[1.,.8,.05]),
                   'marker':box('workspace','object_marker',[.15,.15,.0005]),
                   'cube_red':box('task_object','red_frame',[.024,.024,.024])},
        'supports':{'table':{'object_id':'table'}}})

@pytest.mark.parametrize('sheet_z', [.05,.049])
def test_random_reset_clears_sheet_and_table_and_rests_on_highest_surface(sheet_z):
    scene=workspace_scene(sheet_z)
    params=placement.WorkspaceParams('cube_red','object_marker','table','marker')
    placement.validate_params(params,scene)
    plan=SimpleNamespace(scene=scene,object_order=('cube_red',),
        tasks=load_registry(('robot_learning_workbench.tasks.placement',)),
        function_bindings={'objects.cube_red.placement':SimpleNamespace(
            name='placement.random_workspace',kind='placement',params=params,request_fields={})})
    model=mujoco.MjModel.from_xml_string(f'''<mujoco><worldbody>
        <body name="table" pos="0 0 .025"><geom name="table" type="box" size=".5 .4 .025"/></body>
        <body name="marker" pos="0 0 {sheet_z}"><geom name="paper" type="box" size=".075 .075 .00025"/></body>
        <body name="cube_red" pos="0 0 .08"><freejoint/><geom name="red" type="box" size=".012 .012 .012" mass=".02"/></body>
        </worldbody></mujoco>''')
    data=mujoco.MjData(model);mujoco.mj_forward(model,data)
    bindings=SimpleNamespace(model_sha256='0'*64,scene_identity=SceneIdentity('fixture','sheet','0'*64),
        object_body_ids={name:model.body(name).id for name in scene.scene['objects']},
        object_indices={'cube_red':(0,0)})
    with patch.object(np.random,'default_rng',return_value=np.random.Generator(np.random.PCG64(0))):
        records=reset_placements(plan,model,data,bindings)
    assert records['cube_red']['applied']
    bottom=data.xpos[model.body('cube_red').id,2]-.012
    assert bottom==pytest.approx(max(.05,sheet_z+.00025),abs=1e-12)
    assert min((c.dist for c in data.contact),default=0)>=-1e-12
    assert data.time==0  # No settling step or arbitrary lift replaces geometry.

def test_real_penetration_is_still_rejected_and_reset_is_rolled_back():
    from robot_learning_workbench.engines.mujoco.state import reset_object_poses
    model=mujoco.MjModel.from_xml_string('''<mujoco><worldbody>
        <geom name="table" type="box" size=".5 .4 .025" pos="0 0 .025"/>
        <body name="cube_red" pos="0 0 .08"><freejoint/><geom type="box" size=".012 .012 .012" mass=".02"/></body>
        </worldbody></mujoco>''')
    data=mujoco.MjData(model);mujoco.mj_forward(model,data)
    bindings=SimpleNamespace(model_sha256='0'*64,scene_identity=SceneIdentity('fixture','sheet','0'*64),
        object_body_ids={'cube_red':model.body('cube_red').id},object_indices={'cube_red':(0,0)})
    before=snapshot(model,data,bindings);pose=np.eye(4);pose[2,3]=.05
    with pytest.raises(ValueError,match='penetrates'):
        reset_object_poses(model,data,bindings,[('cube_red',pose)])
    assert snapshot(model,data,bindings)==before
