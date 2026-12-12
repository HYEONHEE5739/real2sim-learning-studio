"""Artifact handoff and trust boundary for the Studio coding session."""
import copy

import pytest

from real2sim_builder.files import write
from real2sim_builder.project import Project
from real2sim_builder.scene import empty, value
from test_builder_export import legacy_scene


def test_submission_protects_measured_values_and_asset_paths(tmp_path):
    from real2sim_builder.agent_workspace import compile_scene

    project = Project.create(tmp_path, 'protected')
    seed = legacy_scene()
    scene = copy.deepcopy(seed)
    scene['objects'][0]['dimensions']['value'][0] *= 2
    path = tmp_path / 'submission.json'
    write(path, {'scene': scene})
    with pytest.raises(ValueError, match='Protected'):
        compile_scene(project, seed, path, {}, {})

    scene = empty('protected')
    scene['assets']['illicit'] = {'path': '/etc/passwd'}
    write(path, {'scene': scene})
    with pytest.raises(ValueError, match='authoritative assets'):
        compile_scene(project, empty('protected'), path, {}, {})


def test_submission_accepts_existing_scene_with_unconstrained_script_outputs(tmp_path):
    from real2sim_builder.agent_workspace import compile_scene

    project = Project.create(tmp_path, 'scene')
    seed = legacy_scene()
    seed['objects'][1]['pose']['provenance'] = 'estimated'
    scene = copy.deepcopy(seed)
    scene['objects'][1]['pose']['value'][0][3] += .025
    scene['objects'][1]['pose']['evidence'] = ['measured a pixel offset in my experiment']
    path = tmp_path / 'submission.json'
    write(path, {'scene': scene, 'needs': ['occluded surface']})
    result, needs, receipts = compile_scene(project, seed, path, {}, {})
    assert result == scene
    assert needs == ['occluded surface']
    assert receipts == []


def test_full_scene_view_does_not_pass_when_one_surface_hides_everything():
    from real2sim_builder.agent_workspace import view_coverage_issues

    row = {'image_id': 'photo', 'camera_type': 'external', 'comparison_scope': 'full_scene',
           'resolution': [40, 30], 'sim_silhouettes': {
               'mount': {'visible_sim_pixels': 1200}, 'cup': {'visible_sim_pixels': 0}}}
    assert view_coverage_issues([row], {'photo': []})
    row['sim_silhouettes']['mount']['visible_sim_pixels'] = 600
    assert not view_coverage_issues([row], {'photo': []})
    assert view_coverage_issues([row], {'photo': ['cup']})


def phone_inputs(project, folder):
    from PIL import Image
    from real2sim_builder.observations import register_image

    photos = []
    for index, color in enumerate(('white', 'gray')):
        path = folder / f'angle_{index}.jpg'
        Image.new('RGB', (160, 120), color).save(path)
        photos.append(register_image(project, path, camera=f'phone_{index}',
                                     camera_type='external', scene_state='phone_layout'))
    return photos


def test_workspace_freezes_registered_reference_files_and_video_frames(tmp_path):
    from PIL import Image
    from real2sim_builder.agent_workspace import freeze_inputs
    from real2sim_builder.files import read, sha

    project = Project.create(tmp_path / 'scenes', 'references')
    photos = phone_inputs(project, tmp_path)
    records = project.evidence
    mesh = project.root/'input/models/body.stl'
    mesh.parent.mkdir(parents=True)
    mesh.write_text('solid body\nendsolid body\n')
    for section, name in [('documents','metadata/dimensions.csv'), ('documents','metadata/manual.pdf'),
                          ('documents','metadata/notes.txt'), ('robot_inputs','models/robot.urdf'),
                          ('videos','media/walkaround.mp4'), ('videos','media/held.mp4')]:
        path = project.root / 'input' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('<robot name="rig"><link name="base"><visual><geometry><mesh filename="body.stl"/>'
                        '</geometry></visual></link></robot>' if name.endswith('.urdf') else name)
        records.setdefault(section, []).append({'path':path.relative_to(project.root).as_posix(),
            'sha256':sha(path), 'source':name, 'split':'train'})
    for video in records['videos']:
        path = project.root / 'input' / (video['sha256'][:10]+'.png')
        Image.new('RGB', (10,10), 'red' if 'held' in video['path'] else 'green').save(path)
        records['images'].append({**photos[0], 'id':path.stem, 'path':path.relative_to(project.root).as_posix(),
            'resolution':[10,10], 'role':'scene_video_frame', 'sha256':sha(path),
            'group_id':'video_'+video['sha256'], 'source_video':video['path'], 'source_video_sha256':video['sha256']})
    project.write_evidence(records)
    context = {'training_ids':[], 'input_image_ids':[photos[0]['id']],
               'phone_reference_ids':[photos[0]['id']], 'reserved_reference_ids':[records['images'][-1]['id']]}
    work = tmp_path / 'work'
    freeze_inputs(project, empty('references'), context, work, {})
    trial = work / 'inputs/project/root'
    frozen = read(trial / 'input/evidence.yaml')
    for section, count in [('documents',3), ('robot_inputs',1), ('videos',1)]:
        assert len(frozen[section]) == count
        for row in frozen[section]:
            assert sha(trial / row['path']) == row['sha256'] and row['source'] and row['media_type']
    assert sha(trial / 'input/models/body.stl') == sha(mesh)
    frame = records['images'][-2]
    assert frozen['videos'][0]['frame_ids'] == [frame['id']]
    assert sha(trial / frame['path']) == frame['sha256']
    assert not (trial / records['videos'][1]['path']).exists()
    assert records['images'][-1]['id'] not in str(read(work / 'inputs/context.json'))


def test_phone_only_proposal_is_saved_without_native_alignment(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read

    project = Project.create(tmp_path / 'scenes', 'reference only')
    seed = legacy_scene()
    project.save_scene(seed)
    photos = phone_inputs(project, tmp_path)

    def submit(owner, work, attempt, deadline, *, continuation):
        context = read(work / 'inputs/context.json')
        assert context['phone_reference_ids'] == [row['id'] for row in photos]
        assert not context['training_ids']
        assert (work / 'inputs/phone_views.png').is_file()
        scene = read(work / 'inputs/scene.json')
        write(work / 'submission.json', {'scene': scene})

    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    report = automation.reconstruct(project, candidate='visual')
    assert report['status'] == 'PARTIAL_DRAFT', report
    assert not report.get('selected_checkpoint')
    package = report['review_package']
    assert package['native_readiness']['mujoco']['pose'] == 'BLOCKED'
    from pathlib import Path
    provenance = read(Path(package['path']) / 'provenance.json')
    assert not provenance['validation']['passed'] and not provenance['validation']['images']
    assert Candidate(project, 'visual').scene['objects'] == seed['objects']
    resumed = automation.reconstruct(project, candidate='visual')
    assert resumed['modeling_calls'] == 2 and resumed['review_package'] == package


def scene_prepare_fixture(tmp_path, name, *, multiple=False, inertial=False):
    import numpy as np
    from real2sim_builder.capture import import_snapshots, load_snapshots
    from test_capture_sensor_contract import _existing_scene, _robot, _write_snapshot

    model, mapper = _robot(tmp_path, inertial=inertial)
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    source = Project.create(tmp_path / 'writer', 'snapshot producer')
    store = SnapshotStore(source, session_id='session', model=model, mapping=mapper.metadata())
    raw = _write_snapshot(tmp_path, model, mapper, paired=False, bound=False, store=store)
    layout = load_snapshots(raw)[0]['scene_state_id']
    project = Project.create(tmp_path / 'scenes', name)
    _existing_scene(project, model, mapper, layout)
    scene = project.scene
    seed = legacy_scene()
    scene['objects'].extend(seed['objects'])
    scene['cameras'][0]['pose'] = seed['cameras'][0]['pose']
    wrist = scene['cameras'][1]
    wrist_pose = np.asarray(wrist['pose']['value'])
    wrist_pose[:3, :3] = np.diag([1., -1., -1.])
    wrist['pose']['value'] = wrist_pose.tolist()
    project.save_scene(scene)
    import_snapshots(project, raw)
    if multiple:
        extra = _write_snapshot(tmp_path, model, mapper, paired=False, bound=False,
                                store=store, sequence=2, position=2100)
        import_snapshots(project, extra)
    captures = project.evidence['images']
    photos = phone_inputs(project, tmp_path)
    return project, photos, captures


def test_initial_capture_uses_all_same_layout_and_excludes_other_pairs(tmp_path):
    from real2sim_builder.agent_workspace import _initial_captures

    _, _, primary = scene_prepare_fixture(tmp_path, 'capture selection')
    second = [{**row, 'id': 'b_' + row['id'], 'snapshot_id': 'other', 'scene_state_id': 'other_layout'}
              for row in primary]
    assert not _initial_captures(primary + second, None, 'phone_layout', [], set())[0]
    assert list(_initial_captures(primary + second, 'other', 'phone_layout', [], set())[0].values()) == [second]
    for row in second:
        row['scene_state_id'] = primary[0]['scene_state_id']
    groups, excluded = _initial_captures(primary + second, None, 'phone_layout', [], set())
    assert list(groups.values()) == [primary, second]
    assert not excluded
    for row in second:
        row['runtime_baseline_ref'] = {'path': 'input/pair.json'}
    groups, excluded = _initial_captures(primary + second, None, 'phone_layout', [], set())
    assert list(groups.values()) == [primary]
    assert 'Real/Sim' in excluded['other']


def test_initial_capture_rejects_measured_q_different_from_archive(tmp_path):
    from real2sim_builder.agent_workspace import _setup
    from real2sim_builder.candidate import Candidate

    project, _, captures = scene_prepare_fixture(tmp_path, 'capture integrity')
    evidence = project.evidence
    row = next(row for row in evidence['images'] if row['id'] == captures[0]['id'])
    row['q_measured'][0] += .1
    project.write_evidence(evidence)
    from real2sim_builder.scene import empty
    project.save_scene(empty('without selected rig'))
    owner = Candidate.create(project, 'test')
    context, _ = _setup(owner, {}, 'phone_layout', False)
    assert not owner.scene.get('robot_model')
    assert context['training_ids'] == []
    assert 'differs from the sealed record' in context['excluded_captures'][captures[0]['snapshot_id']]


def _seal_legacy_wrist_blur(project, captures, *, covered=True):
    from real2sim_builder.files import read, sha

    manifest_path = project.root / captures[0]['capture_manifest']
    manifest = read(manifest_path)
    sample, = manifest['snapshots']
    folder = manifest_path.parent / sample['path']
    state_path, metadata_path = folder / 'state.json', folder / 'metadata.json'
    state, metadata = read(state_path), read(metadata_path)
    wrist = next(image for image in metadata['images'] if image['camera'] == 'wrist')
    wrist.update(blur_variance=8.47, eligible=False)
    metadata['quality_warnings'] = ['wrist: blurred or textureless image; excluded from calibration']
    manifest['capture_policy'] = state['capture_policy'] = 'observation'
    if not covered:
        state['real_stability']['window_end_ns'] = wrist['timestamp_ns'] - 1
    write(state_path, state)
    metadata['files']['state.json'] = sha(state_path)
    write(metadata_path, metadata)
    sample['metadata_sha256'] = sha(metadata_path)
    write(manifest_path, manifest)
    evidence = project.read_evidence(resolve=False)
    for record in evidence['capture_sessions']:
        if record['path'] == captures[0]['capture_manifest']:
            record['sha256'] = sha(manifest_path)
            for file in record.get('input_files', []):
                file['sha256'] = sha(project.root / file['path'])
    for image in evidence['images']:
        if image.get('capture_manifest') == captures[0]['capture_manifest']:
            reasons = ['capture_quality_not_static']
            if image['camera'] == 'wrist':
                reasons.append('blur_or_textureless_image')
            image['capture_quality_reasons'] = reasons
            image['exclusion_reasons'] = ['unbound_capture_calibration', *reasons]
    project.write_evidence(evidence)
    return manifest_path, metadata_path, state_path, project.root/'input/evidence.yaml'


@pytest.mark.parametrize('covered', [True, False])
def test_legacy_wrist_blur_is_rechecked_from_sealed_capture(tmp_path, covered):
    from real2sim_builder.agent_workspace import _setup, bind_observations, initial_capture_availability
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import sha
    from robot_learning_workbench.ui.session_operations import saved_snapshots

    project, _, captures = scene_prepare_fixture(tmp_path, 'sealed legacy quality')
    protected = _seal_legacy_wrist_blur(project, captures, covered=covered)
    before = [sha(file) for file in protected]

    rows, errors = saved_snapshots(project)
    assert not errors and rows[0]['eligible_for_calibration'] is covered
    assert initial_capture_availability(project, {}) == (True, covered)
    candidate = Candidate.create(project, 'test')
    context, _ = _setup(candidate, {}, 'phone_layout', False)
    assert set(context['training_ids']) == ({image['id'] for image in captures} if covered else set())
    if covered:
        bound, issues = bind_observations(project, candidate.scene, context)
        assert not issues and set(bound['view_registrations']) == set(context['training_ids'])
    assert [sha(file) for file in protected] == before


@pytest.mark.parametrize('shared_archive', [False, True])
def test_workspace_freezes_legacy_capture_proof_without_holdout(tmp_path, monkeypatch, shared_archive):
    from shutil import copytree
    from pathlib import Path
    from real2sim_builder.agent_workspace import bind_observations, freeze_inputs
    from real2sim_builder.capture import import_snapshots
    from real2sim_builder.files import read, sha
    from real2sim_builder.observations import rechecked_blur_images, registered_images
    import test_capture_sensor_contract as sensor

    project, _, captures = scene_prepare_fixture(tmp_path, 'capture proof')
    manifest_path, *_ = _seal_legacy_wrist_blur(project, captures)
    rgb = sensor._rgb()
    monkeypatch.setattr(sensor, '_rgb', lambda: 255 - rgb)
    model, mapper = sensor._robot(tmp_path)
    independent = sensor._write_snapshot(tmp_path, model, mapper, paired=False, bound=False,
                                         sequence=2, position=2100)
    import_snapshots(project, independent)
    evidence = project.read_evidence(resolve=False)
    training = {row['id'] for row in captures}
    holdout = [row for row in evidence['images'] if row.get('snapshot_id') and row['id'] not in training]
    assert len(holdout) == 2
    withheld = project.root / holdout[0]['capture_manifest']
    withheld_sha = sha(withheld)
    if shared_archive:
        manifest = read(manifest_path)
        entry, = read(withheld)['snapshots']
        copytree(withheld.parent, manifest_path.parent/'held_member')
        manifest['snapshots'].append({**entry, 'path':'held_member'})
        write(manifest_path, manifest)
        for record in evidence['capture_sessions']:
            if record['path'] == captures[0]['capture_manifest']:
                record['sha256'] = sha(manifest_path)
        for row in holdout:
            row['capture_manifest'] = captures[0]['capture_manifest']
            row['path'] = (manifest_path.parent/'held_member'/Path(row['path']).name).relative_to(project.root).as_posix()
    for row in holdout:
        row['split'] = 'validation'
    project.write_evidence(evidence)
    current = [row for row in project.evidence['images'] if row['id'] in training]
    assert rechecked_blur_images(project, current) == training
    context = {'refit': False, 'training_ids': sorted(training), 'comparison_ids': [],
               'reserved_reference_ids': [row['id'] for row in holdout],
               'scene_state': captures[0]['scene_state_id'], 'capture_layouts': [],
               'input_image_ids': [*training, *(row['id'] for row in holdout)]}
    workspace = tmp_path/'work'
    freeze_inputs(project, project.scene, context, workspace, {})
    frozen = Project(workspace/'inputs/project/root', read_only=True)
    record, = frozen.evidence['capture_sessions']
    assert record['path'] == captures[0]['capture_manifest']
    assert record['sha256'] == sha(frozen.root/record['path'])
    assert (record['sha256'] == sha(manifest_path)) is not shared_archive
    assert read(frozen.root/record['path'])['snapshots'] == read(manifest_path)['snapshots'][:1]
    images = frozen.evidence['images']
    assert {row['id'] for row in images} == training
    assert rechecked_blur_images(frozen, images) == training
    bound, needs = bind_observations(frozen, project.scene, context, training_only=True)
    rows, _, _ = registered_images(frozen, scene=bound)
    assert not needs and {row['id'] for row in rows} == training
    assert all(not (frozen.root/row['path']).exists() for row in holdout)
    assert not (frozen.root/withheld.relative_to(project.root)).exists()
    assert withheld_sha not in str(frozen.evidence)
    if shared_archive:
        assert sha(manifest_path) not in str(frozen.evidence)


@pytest.mark.parametrize('preloaded', [True, False], ids=['gravity-first', 'fresh'])
def test_b10_native_comparison_with_clean_gl_environment(tmp_path, preloaded):
    import os
    import subprocess
    import sys

    project, _, captures = scene_prepare_fixture(tmp_path, 'B-10 comparison', inertial=True)
    inputs = tmp_path/'inputs.json'
    write(inputs, {'root': str(project.root), 'captures': captures, 'output': str(tmp_path/'comparison'),
                   'preloaded': preloaded})
    script = """
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

import numpy as np
from real2sim_builder.agent_workspace import bind_observations
from real2sim_builder.calibration.geometry import link_transforms
from real2sim_builder.project import Project
from real2sim_builder.scene import local_path
from real2sim_builder.validation import alignment_metrics
from robot_learning_workbench.robot.calibration import EffectiveJointCalibration, GravityTorques, JOINTS
from robot_learning_workbench.robot.effective_profile import (
    SCHEMA, DeviceJointAdapter, _gravity_identity, _mapping_identity,
)

assert 'mujoco' not in sys.modules and os.getenv('MUJOCO_GL') is None
request = json.loads(Path(sys.argv[1]).read_text())
project = Project(request['root'])
scene = project.scene
model = scene['robot_model']
urdf = local_path(project.root, model['path'])
if not request['preloaded']:
    # Obtain the identity in a separate process so the local renderer must
    # initialize before the first import in observation_scene().
    import subprocess
    identity = subprocess.check_output([sys.executable, '-B', '-c',
        'import sys; from robot_learning_workbench.robot.calibration import GravityTorques; '
        'from robot_learning_workbench.robot.effective_profile import _gravity_identity; '
        'print(_gravity_identity(GravityTorques(sys.argv[1])))', str(urdf)], text=True).strip()
else:
    identity = _gravity_identity(GravityTorques(urdf))
profile = {'schema': SCHEMA, 'device_id': 'fixture', 'profile_name': 'B-10',
           'mapping_identity': _mapping_identity(model['mapping']), 'gravity_identity': identity,
           'profile': asdict(EffectiveJointCalibration(
               offset_rad=(.06,.03,0.,0.,0.), sag_rad_per_nm=(0.,-.06,-.03,0.,0.)))}
scene['reconstruction_state']['device_joint_calibration'] = profile
captures = request['captures']
if request['preloaded']:
    adapter = DeviceJointAdapter(profile, urdf, np.eye(4), model['mapping'])
    adapter.apply(captures[0]['q_measured'])
    assert 'mujoco' in sys.modules and os.getenv('MUJOCO_GL') is None
context = {'refit': False, 'training_ids': [row['id'] for row in captures], 'comparison_ids': [],
           'scene_state': captures[0]['scene_state_id'], 'capture_layouts': []}
bound, issues = bind_observations(project, scene, context)
assert not issues, issues
folder = Path(request['output'])
result = alignment_metrics(project, bound, folder, {'partial_views': True})
assert {row['camera_type'] for row in result['images']} == {'side', 'wrist'}, result['needs']
assert not result['needs']
adapter = DeviceJointAdapter(profile, urdf, np.eye(4), model['mapping'])
for row in result['images']:
    original = next(item for item in captures if item['id'] == row['image_id'])
    measured = original['q_measured']
    assert row['q_measured'] == measured
    corrected = adapter.apply(measured)
    assert not np.allclose(corrected, measured)
    pose = link_transforms(urdf, dict(zip(JOINTS, corrected)))['link_5']
    np.testing.assert_allclose(row['render_context']['T_world_robot_links']['robot_link_link_5'], pose)
    assert np.isfinite([row['mae'], row['rmse'], row['edge_iou']]).all()
    for name in ('sim.png', 'side_by_side.png', 'overlay.png'):
        assert (folder/'previews'/row['image_id']/name).stat().st_size > 0
if request['preloaded']:
    assert os.getenv('MUJOCO_GL') is None
assert (folder/'metrics.json').is_file()
"""
    env = {key: value for key, value in os.environ.items() if key not in (
        'MUJOCO_GL', 'PYOPENGL_PLATFORM', 'LIBGL_ALWAYS_SOFTWARE', '__EGL_VENDOR_LIBRARY_FILENAMES')}
    child = subprocess.run([sys.executable, '-B', '-c', script, str(inputs)],
                           env=env, capture_output=True, text=True, timeout=60)
    assert child.returncode == 0, child.stdout + child.stderr


@pytest.mark.parametrize('refit', [False, True])
@pytest.mark.parametrize('legacy_inputs', [False, True])
def test_workspace_prompt_and_image_arguments_reach_codex_exec(tmp_path, monkeypatch, refit, legacy_inputs):
    from types import SimpleNamespace
    from real2sim_builder import agent_workspace, codex_cli

    work = tmp_path / 'work'
    inputs = work / 'inputs'
    inputs.mkdir(parents=True)
    (inputs / 'AGENTS.md').write_text('Agent guide')
    context = {'refit': refit, 'attachments': ['side.png', 'wrist.png']}
    portable = inputs / ('scenes/experiment' if legacy_inputs else 'project/root')
    attached = [portable / 'side.png']
    if not refit:
        context.update(phone_reference_ids=['phone_a', 'phone_b'], initial_capture_id='capture')
        attached = [inputs / 'phone_views.png', *attached, portable / 'wrist.png']
    for path in attached:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    write(inputs / 'context.json', context)
    attempt = tmp_path / 'attempt'
    attempt.mkdir()
    monkeypatch.setenv('REAL2SIM_CODEX_HOME', str(tmp_path / 'auth'))
    monkeypatch.setenv('REAL2SIM_CODEX_MODEL', 'test-model')
    monkeypatch.delenv('REAL2SIM_CODEX_EFFORT', raising=False)
    monkeypatch.setattr(agent_workspace, '_runtime', lambda: ({'blender': '/blender', 'preview': 'preview'}, []))
    monkeypatch.setattr(codex_cli, 'executable', lambda: str(tmp_path / 'codex'))
    monkeypatch.setattr(codex_cli, 'snapshot', lambda program: {
        'logged_in': True, 'version': 'test', 'models': [{'model': 'test-model', 'inputModalities': ['image']}]})

    def execute(command, work, attempt, deadline, checkpoint, runtime, *, trace, prompt_file, completed_output,
                on_thread_started, resume_thread_id):
        prompt = prompt_file.read_text()
        expected = 'selected Real/Sim Captures' if refit else 'Use all phone views and the Memo'
        assert expected in prompt
        assert [command[i + 1] for i, arg in enumerate(command) if arg == '--image'] == list(map(str, attached))
        assert 'model_instructions_file=' in ' '.join(command)
        assert f'"{inputs}"="read"' in ' '.join(command)
        assert '--ephemeral' not in command and resume_thread_id is None
        on_thread_started('14ca2d2c-a752-4c50-b0d4-c0a99c101440')
        write(attempt / 'events.json', {'turn_completed': True})
        write(work / 'submission.json', {})
        assert completed_output()

    monkeypatch.setattr(codex_cli, 'execute', execute)
    candidate = SimpleNamespace(project=SimpleNamespace(checkpoint=lambda: None))
    agent_workspace._execute_session(candidate, work, attempt, 30)


@pytest.mark.parametrize('first_result', ['quota', 'stop', 'missing', 'explicit_recovery', 'changed_home',
                                         'auth_failure'])
def test_workspace_reuses_codex_thread_until_file_recovery_is_needed(tmp_path, monkeypatch, first_result):
    from types import SimpleNamespace
    from real2sim_builder import agent_workspace, codex_cli
    from real2sim_builder.files import read

    work = tmp_path / 'workspace/work'
    inputs = work / 'inputs'
    inputs.mkdir(parents=True)
    (inputs / 'AGENTS.md').write_text('Persistent workspace guidance')
    write(inputs / 'context.json', {'refit': True, 'attachments': []})
    home = tmp_path / 'auth'
    monkeypatch.setenv('REAL2SIM_CODEX_HOME', str(home))
    monkeypatch.setenv('REAL2SIM_CODEX_MODEL', 'test-model')
    monkeypatch.delenv('REAL2SIM_CODEX_EFFORT', raising=False)
    monkeypatch.setattr(agent_workspace, '_runtime', lambda: ({'blender': '/blender', 'preview': 'preview'}, []))
    monkeypatch.setattr(codex_cli, 'executable', lambda: str(tmp_path / 'codex'))
    account = {'logged_in': True, 'version': 'test', 'models': [{'model': 'test-model', 'inputModalities': ['image']}]}
    monkeypatch.setattr(codex_cli, 'snapshot', lambda program: account)
    first_id = 'cbd393c5-0ef1-41b7-9f8b-43f5ff6bb028'
    other_id = 'f161294a-ddeb-4a34-bc55-b946cc0f9ba5'
    history = []
    pointer = work.parent / 'codex-session.json'

    def execute(command, work, attempt, deadline, checkpoint, runtime, *, trace, prompt_file, completed_output,
                on_thread_started, resume_thread_id):
        history.append(resume_thread_id)
        assert '--ephemeral' not in command and '--last' not in command
        if resume_thread_id:
            assert command[-3:] == ['resume', first_id, '-']
        if len(history) == 1:
            on_thread_started(first_id)
            assert read(pointer)['thread_id'] == first_id
            (work / 'WORKLOG.md').write_text('Work kept across the interrupted turn.')
            if first_result == 'quota':
                raise codex_cli.CodexExecutionError('USAGE_LIMIT')
            raise InterruptedError('User stopped')
        if first_result == 'missing' and resume_thread_id:
            raise codex_cli.CodexExecutionError('SESSION_NOT_FOUND')
        if first_result == 'auth_failure':
            raise codex_cli.CodexExecutionError('AUTHENTICATION_FAILED')
        assert (work / 'WORKLOG.md').is_file()
        on_thread_started(resume_thread_id or other_id)
        write(work / 'submission.json', {'scene': {}})
        write(attempt / 'events.json', {'turn_completed': True})

    monkeypatch.setattr(codex_cli, 'execute', execute)
    first = work.parent / 'attempt1'
    first.mkdir()
    expected = codex_cli.CodexExecutionError if first_result == 'quota' else InterruptedError
    with pytest.raises(expected):
        agent_workspace._execute_session(SimpleNamespace(project=SimpleNamespace(checkpoint=lambda: None)), work, first, None)
    assert history == [None]
    second = work.parent / 'attempt2'
    second.mkdir()
    account['account'] = {'email': 'another-account@example.invalid' if first_result == 'stop' else
                          'same-account@example.invalid'}
    if first_result == 'changed_home':
        monkeypatch.setenv('REAL2SIM_CODEX_HOME', str(tmp_path / 'another-home'))
    reopened = SimpleNamespace(project=SimpleNamespace(checkpoint=lambda: None))
    if first_result == 'auth_failure':
        with pytest.raises(codex_cli.CodexExecutionError, match='로그인'):
            agent_workspace._execute_session(reopened, work, second, None, continuation=True)
        assert history == [None, first_id] and read(pointer)['thread_id'] == first_id
        return
    agent_workspace._execute_session(reopened, work, second, None, continuation=True,
                                     recover_from_files=first_result == 'explicit_recovery')
    mode = read(second / 'runtime.json')['session_mode']
    if first_result in ('quota', 'stop'):
        assert history == [None, first_id] and mode == 'RESUMED_THREAD'
        assert read(pointer)['thread_id'] == first_id
    else:
        assert history == ([None, first_id, None] if first_result == 'missing' else [None, None])
        assert mode == 'FILES_RECOVERY' and read(pointer)['thread_id'] == other_id


def test_usage_limit_resumes_same_durable_workspace_with_new_login_home(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation, codex_cli
    from real2sim_builder.files import read, sha

    project, _, captures = scene_prepare_fixture(tmp_path, 'pause and resume')
    original = {name: sha(project.root / name) for row in captures
                for name in (row['path'], row['capture_manifest'])}
    homes = []

    def execute(owner, work, attempt, deadline, *, continuation):
        assert deadline is None
        homes.append(codex_cli.environment()['CODEX_HOME'])
        if not continuation:
            (work / 'WORKLOG.md').write_text('A second wrist pose is needed to constrain the lens.')
            (work / 'modeling.py').write_text('# already written by the Agent')
            raise codex_cli.CodexExecutionError('USAGE_LIMIT')
        assert (work / 'WORKLOG.md').is_file() and (work / 'modeling.py').is_file()
        resume = read(work / 'continuation.json')
        assert resume['previous_error_code'] == 'USAGE_LIMIT'
        assert resume['previous_status'] == 'PAUSED'
        write(work / 'submission.json', {'scene': read(work / 'inputs/scene.json')})

    monkeypatch.setattr(agent_workspace, '_execute_session', execute)
    monkeypatch.setenv('REAL2SIM_CODEX_HOME', str(tmp_path / 'first_login'))
    paused = automation.reconstruct(project, candidate='kept')
    assert paused['status'] == 'PAUSED' and paused['error_code'] == 'USAGE_LIMIT'
    assert not paused.get('review_package')
    monkeypatch.setenv('REAL2SIM_CODEX_HOME', str(tmp_path / 'another_login'))
    resumed = automation.reconstruct(Project(project.root), candidate='kept')
    assert resumed['status'] == 'DRAFT_READY' and resumed['workspace'] == paused['workspace']
    assert homes == [str(tmp_path / name) for name in ('first_login', 'another_login')]
    assert {name: sha(project.root / name) for name in original} == original


def test_independent_capture_is_outside_fit_and_evidence_signature(tmp_path):
    from real2sim_builder.agent_workspace import _setup
    from real2sim_builder.candidate import Candidate

    project, _, captures = scene_prepare_fixture(tmp_path, 'reserved evaluation', multiple=True)
    evidence = project.evidence
    independent = captures[-1]['snapshot_id']
    for row in evidence['images']:
        if row.get('snapshot_id') == independent:
            # The excluded set can even have an unavailable path. The
            # Builder must not open or fingerprint it during fitting.
            row.update(path=row['path']+'-excluded', sha256='a'*64)
    project.write_evidence(evidence)
    candidate = Candidate.create(project, 'draft', pending_capture_selection=True)
    context, _ = _setup(candidate, {'independent_capture_ids': [independent]}, None, False)
    assert len(context['training_ids']) == 2 and context['comparison_ids'] == []
    assert independent in context['excluded_captures']
    scene = candidate.scene
    scene['reconstruction_state']['input_image_ids'] = context['input_image_ids']
    assert not any(path.endswith('-excluded') for path in project.signature(scene)['files'])


def test_renderer_failure_retains_submission_and_resume_feedback(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation, validation
    from real2sim_builder.files import read

    project, _, _ = scene_prepare_fixture(tmp_path, 'renderer recovery')
    render = validation.alignment_metrics
    calls = []

    def submit(owner, work, attempt, deadline, *, continuation):
        if continuation:
            assert 'Renderer disconnected' in read(work / 'feedback.json')['error']
            assert (work / 'submission.json').is_file()
        calls.append(continuation)
        write(work / 'submission.json', {'scene': read(work / 'inputs/scene.json')})

    def broken(*args, **kwargs):
        raise RuntimeError('Renderer disconnected')

    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    monkeypatch.setattr(validation, 'alignment_metrics', broken)
    failed = automation.reconstruct(project, candidate='lost_renderer')
    assert failed['status'] == 'PARTIAL_DRAFT' and failed['saved_draft']
    assert 'Renderer disconnected' in failed['needs']
    monkeypatch.setattr(validation, 'alignment_metrics', render)
    resumed = automation.reconstruct(Project(project.root), candidate='lost_renderer')
    assert resumed['status'] == 'DRAFT_READY' and calls == [False, True, True]


@pytest.mark.parametrize('interrupted', [False, True])
def test_workspace_executes_experiment_then_publishes_and_resumes(tmp_path, monkeypatch, interrupted):
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.export import verify_package
    from real2sim_builder.files import read, sha

    project, photos, captures = scene_prepare_fixture(tmp_path, 'workspace', multiple=True)
    before = sha(project.root / 'working/current_scene.yaml')
    calls = []

    def fake_session(owner, work, attempt, deadline, *, continuation):
        calls.append(attempt)
        # This fake only substitutes for Codex. The script, Native preview,
        # authoritative render, Scene save and export all execute.
        scene = read(work / 'inputs/scene.json')
        script = work / 'inspect_fixture.py'
        script.write_text(
            'from pathlib import Path\n'
            'Path("custom-evidence.txt").write_text("Agent chose a custom analysis")\n')
        import subprocess
        import sys
        subprocess.run([sys.executable, str(script)], cwd=work, check=True)
        assert (work / 'custom-evidence.txt').is_file()
        if interrupted and len(calls) == 1:
            project.control('stop')
            project.checkpoint()
        if interrupted:
            assert continuation
        context = read(work / 'inputs/context.json')
        assert context['phone_reference_ids'] == [row['id'] for row in photos]
        assert set(context['training_ids']) == {row['id'] for row in captures}
        assert context['scene_state'] == captures[0]['scene_state_id']
        assert context['scene_state'] != context['phone_reference_state']
        write(work / 'submission.json', {'scene': scene})
        assert agent_workspace.trial_result(work, 'submission.json', 'first_trial')['views'] == 4
        if not interrupted:
            import copy
            virtual = copy.deepcopy(scene['cameras'][0])
            virtual.update(id=photos[0]['camera'], camera_type='external')
            scene['cameras'].append(virtual)
            # The same geometry can be inspected against a phone image with a
            # separately estimated virtual camera and no substituted joint q.
            virtual['pose']['provenance'] = 'estimated'
            for key in ('K', 'distortion'):
                virtual[key]['provenance'] = 'estimated'
            write(work / 'phone_trial.json', {'scene': scene})
            phone = agent_workspace.trial_result(work, 'phone_trial.json', 'phone_trial',
                                                   phone_views=[photos[0]['id']])
            assert phone['views'] == 1
            assert read(phone['result'])['metrics']['images'][0]['q_measured'] is None

    monkeypatch.setattr(agent_workspace, '_execute_session', fake_session)
    args = dict(candidate='draft', config={}, scene_state='phone_layout')
    if interrupted:
        stopped = automation.reconstruct(project, **args)
        assert stopped['status'] == 'STOPPED', stopped
        assert not stopped.get('review_package')
        assert sha(project.root / 'working/current_scene.yaml') == before
    report = automation.reconstruct(project, **args)
    assert report['status'] == 'DRAFT_READY', report
    assert report['pipeline'] == 'codex-workspace/1'
    assert report['physical_verified'] is False
    package = verify_package(report['review_package']['path'])
    assert set(package.scene['engines']) == {'isaac', 'mujoco'}
    assert automation.reconstruct(project, **args)['review_package'] == report['review_package']
    assert len(calls) == (2 if interrupted else 1)
    owner = Candidate(Project(project.root), 'draft')
    assert sha(project.root / 'working/current_scene.yaml') == before
    native = read(owner.root / 'metrics.json')['images']
    assert {row['image_id']: row['q_measured'] for row in native} == {
        row['id']: row['q_measured'] for row in captures}
    side = [row for row in native if row['camera_type'] == 'side']
    wrist = [row for row in native if row['camera_type'] == 'wrist']
    assert side[0]['render_context']['T_world_camera'] == side[1]['render_context']['T_world_camera']
    assert wrist[0]['render_context']['T_world_camera'] != wrist[1]['render_context']['T_world_camera']
    assert wrist[0]['render_context']['T_parent_camera'] == wrist[1]['render_context']['T_parent_camera']
    from real2sim_builder.visual_evidence import comparison_image, selected_comparison
    source = selected_comparison(owner.root, owner.root/'fitting/final')
    assert all(comparison_image(owner.root, source, row['id'], 'sim') for row in captures)
    assert read(owner.root / 'workspace/run.json')['outputs']['inspect_fixture.py']


def test_initial_requests_data_but_keeps_scene_before_stop(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read

    project = Project.create(tmp_path / 'scenes', 'single image')
    photos = phone_inputs(project, tmp_path)
    evidence = project.evidence
    evidence['images'] = [photos[0]]
    project.write_evidence(evidence)
    seed = legacy_scene()
    project.save_scene(seed)
    def submit(owner, work, attempt, deadline, *, continuation):
        scene = read(work / 'inputs/scene.json')
        if continuation:
            assert owner.scene['lights']['ambient']['value'] == [.32] * 3
            raise InterruptedError('stop during further revision')
        scene['lights']['ambient'] = value([.32] * 3, 'estimated')
        write(work / 'submission.json', {'scene': scene, 'decision': 'needs_data', 'needs': ['depth ambiguous']})
    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    report = automation.reconstruct(project, candidate='single')
    assert report['status'] == 'STOPPED' and report['saved_draft']
    assert Candidate(Project(project.root), 'single').scene['lights']['ambient']['value'] == [.32] * 3


def test_unbound_capture_can_be_the_only_visual_reference(tmp_path):
    from real2sim_builder.agent_workspace import _setup, freeze_inputs
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read

    project, _, captures = scene_prepare_fixture(tmp_path, 'appearance')
    evidence = project.evidence
    row = {**captures[1], 'q_measured': None}
    evidence['images'] = [row]
    evidence['masks'] = [{'image_id': row['id'], 'path': 'input/unavailable-fit-mask.png'}]
    project.write_evidence(evidence)
    candidate = Candidate.create(project, 'draft', pending_capture_selection=True)
    context, _ = _setup(candidate, {}, None, False)
    assert context and context['appearance_ids'] == [row['id']]
    assert context['training_ids'] == []
    seed = {**candidate.scene, 'reconstruction_state': context}
    assert not project.scene_evidence(seed)['masks']
    project.signature(seed)
    work = tmp_path / 'work'
    freeze_inputs(project, candidate.scene, context, work, {})
    image, = read(work / 'inputs/project/root/input/evidence.yaml')['images']
    assert image['role'] == 'appearance_reference' and 'q_measured' not in image


def test_initial_saves_visual_asset_with_unfinished_sibling_and_no_camera(tmp_path, monkeypatch):
    from shutil import rmtree
    from pxr import Usd
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.asset_view import library_action
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read
    from real2sim_builder.object_assets import list_object_assets
    from real2sim_builder.rendering import partial_render_scene
    from test_object_assets import asset_fixture

    project = Project.create(tmp_path/'scenes', 'visual mesh')
    phone_inputs(project, tmp_path)
    index = project.root/'input/evidence.yaml'
    evidence = read(index)
    deleted = 'input/captures/deleted/capture_manifest.yaml'
    write(index, {**evidence, 'capture_sessions': [{'id': 'deleted', 'path': deleted}]})
    assert agent_workspace.initial_capture_availability(project, {}) == (False, False)
    assert read(index)['capture_sessions']
    def submit(owner, work, attempt, deadline, *, continuation):
        scene = read(work/'inputs/scene.json')
        if not continuation:
            # A missing geometry proposal should elicit a working turn.
            write(work/'submission.json', {'decision': 'needs_data', 'needs': ['size unknown']})
            return
        assert (work/'feedback.json').is_file()
        path = asset_fixture(work/'geometry')
        stage = Usd.Stage.Open(str(path))
        stage.RemovePrim('/Object/Collision')
        stage.GetRootLayer().Save()
        obj = copy.deepcopy(legacy_scene()['objects'][1])
        for key in ('dimensions', 'pose', 'color'):
            obj[key]['provenance'] = 'estimated'
        obj['physics'] = {'mass_kg':value(None), 'friction':value(None)}
        obj['visual'] = obj['collision'] = {'type':'unknown'}
        scene['objects'] = [obj, {**obj, 'id':'unfinished'}]
        write(work/'submission.json', {'scene':scene,'decision':'finish',
              'assets':{'block':{'usda':'geometry/block.usda','measurement':{'subject':'unconfirmed'}}, 'unfinished':{'usda':'missing.usda'}}})
    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    report = automation.reconstruct(project, candidate='draft')
    assert read(index)['capture_sessions'] == []
    assert report['status'] == 'PARTIAL_DRAFT' and report['modeling_calls'] == 2, report
    scene = Candidate(Project(project.root), 'draft').scene
    obj, = scene['objects']
    assert obj['id'] == 'block' and obj['collision']['type'] == 'unknown'
    assert not scene['cameras'] and report['export_status'] == 'FAILED'
    assert any('unfinished' in need for need in report['needs'])
    asset, = list_object_assets(project)
    assert asset['asset_id'] == 'block' and asset['manifest'].startswith('../../object_assets/')
    assert asset['dimensions']['provenance'] != 'measured'
    assert any('Unverified Memo claim' in need for need in report['needs'])
    visual, omitted = partial_render_scene(scene, visual_only=True)
    assert not omitted and visual['objects'][0]['collision_enabled'] is False
    assert scene['objects'][0].get('collision_enabled', True)
    rmtree(project.root)
    other = Project.create(tmp_path/'scenes', 'reuse after deletion')
    assert library_action(other, 'list')['assets'] == [{**asset, 'scope': 'shared'}]
    library_action(other, 'instantiate', manifest=asset['manifest'], candidate='reuse', object_id='from_library')
    reused, = Candidate(other, 'reuse').scene['objects']
    assert reused['object_asset']['version'] == asset['version']
    assert reused['object_asset']['user_selected'] is True


@pytest.mark.parametrize('failure,status', [('quota','PAUSED'),('stop','STOPPED'),('network','FAILED')])
def test_completed_submission_survives_interrupted_turn(tmp_path, monkeypatch, failure, status):
    from real2sim_builder import agent_workspace, automation, codex_cli
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read
    project = Project.create(tmp_path/'scenes', failure)
    project.save_scene(legacy_scene())
    phone_inputs(project, tmp_path)
    def submit(owner, work, attempt, deadline, *, continuation):
        scene = read(work/'inputs/scene.json')
        scene['lights']['ambient'] = value([.34]*3,'estimated')
        write(work/'submission.json', {'decision':'finish','scene':scene})
        if not continuation:
            (work/'kept.py').write_text('# geometry experiment')
            if failure == 'stop':
                owner.project.control('stop')
                owner.project.checkpoint()
            raise codex_cli.CodexExecutionError('USAGE_LIMIT' if failure == 'quota' else 'NETWORK_FAILED')
        assert (work/'kept.py').read_text() == '# geometry experiment'
    monkeypatch.setattr(agent_workspace,'_execute_session',submit)
    report = automation.reconstruct(project,candidate='saved')
    owner = Candidate(Project(project.root), 'saved')
    assert report['status'] == status, report
    if failure == 'stop':
        assert not report.get('scene_saved') and not report.get('review_package'), report
        assert not (owner.root/'workspace/draft.json').exists()
        assert owner.scene['lights']['ambient']['value'] != [.34]*3
        proposal = read(owner.root/'workspace/work/submission.json')
        assert proposal['scene']['lights']['ambient']['value'] == [.34]*3
    else:
        assert report['scene_saved'] and owner.scene['lights']['ambient']['value'] == [.34]*3
    resumed = automation.reconstruct(Project(project.root),candidate='saved')
    assert resumed['status'] == 'PARTIAL_DRAFT' and resumed['scene_saved']
    assert owner.scene['lights']['ambient']['value'] == [.34]*3


def test_rejected_draft_leaves_previous_receipt_and_scene_intact(tmp_path, monkeypatch):
    from real2sim_builder.agent_workspace import _publish_draft
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import sha

    project = Project.create(tmp_path/'scenes', 'draft transaction')
    project.save_scene(legacy_scene())
    owner = Candidate.create(project, 'candidate')
    prior = owner.scene
    prior['lights']['ambient'] = value([.22]*3, 'estimated')
    root = owner.root/'workspace'
    receipt, first, second = (root/name for name in ('draft.json', 'first.json', 'second.json'))
    write(first, prior)
    _publish_draft(owner, receipt, first, prior, project.signature(owner.scene), [])
    original = sha(receipt)
    scene_sha = sha(owner.root/'candidate_scene.yaml')
    proposal = owner.scene
    proposal['lights']['ambient'] = value([.42]*3, 'estimated')
    write(second, proposal)

    def reject(_):
        raise ValueError('CALIBRATION_CONFLICT: Candidate save refused')

    with monkeypatch.context() as patch:
        patch.setattr(owner, 'save', reject)
        with pytest.raises(ValueError, match='CALIBRATION_CONFLICT'):
            _publish_draft(owner, receipt, second, proposal, project.signature(prior), [])
    assert sha(receipt) == original and sha(owner.root/'candidate_scene.yaml') == scene_sha
    _publish_draft(owner, receipt, second, proposal, project.signature(prior), [])
    assert owner.scene == proposal


def test_rejected_validated_scene_can_resume_without_a_poisoned_receipt(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read

    project, _, _ = scene_prepare_fixture(tmp_path, 'validated transaction')
    turns = []

    def submit(owner, work, attempt, deadline, *, continuation):
        turns.append(attempt.name)
        write(work/'submission.json', {'decision': 'finish', 'scene': read(work/'inputs/scene.json')})

    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    original_save = Candidate.save

    def reject_publication(owner, scene):
        if (owner.root/'workspace/validated.json').is_file():
            raise ValueError('CALIBRATION_CONFLICT: final Scene validation refused')
        original_save(owner, scene)

    with monkeypatch.context() as patch:
        patch.setattr(Candidate, 'save', reject_publication)
        first = automation.reconstruct(project, candidate='retry')
    owner = Candidate(project, 'retry')
    assert first['status'] == 'FAILED' and 'CALIBRATION_CONFLICT' in first['error'], first
    assert not (owner.root/'workspace/validated.json').exists()
    assert not first.get('review_package')
    second = automation.reconstruct(Project(project.root), candidate='retry')
    assert second['status'] == 'DRAFT_READY' and len(turns) == 2, second


def test_failed_checkpoint_retention_persists_status_and_can_resume_offline(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation, visual_evidence
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read

    project, _, _ = scene_prepare_fixture(tmp_path, 'retain checkpoint')
    turns = []

    def submit(owner, work, attempt, deadline, *, continuation):
        turns.append(attempt.name)
        assert len(turns) == 1
        write(work/'submission.json', {'decision': 'finish', 'scene': read(work/'inputs/scene.json')})

    def fail(*_):
        raise ValueError('Checkpoint metrics no longer match')

    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    with monkeypatch.context() as patch:
        patch.setattr(visual_evidence, 'retain_fitting', fail)
        failure = automation.reconstruct(project, candidate='retry')
    assert failure['status'] == 'FAILED' and 'Checkpoint metrics' in failure['error'], failure
    owner = Candidate(project, 'retry')
    assert read(owner.root/'reconstruction.json')['status'] == Project(project.root).state['status'] == 'FAILED'
    assert (owner.root/'workspace/validated.json').is_file()
    resumed = automation.reconstruct(Project(project.root), candidate='retry')
    assert resumed['status'] == 'DRAFT_READY' and resumed.get('selected_checkpoint'), resumed


def test_final_comparison_does_not_inherit_previous_preview_files(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read

    project, _, _ = scene_prepare_fixture(tmp_path, 'replace comparison')

    def submit(owner, work, attempt, deadline, *, continuation):
        stale = owner.root/'workspace/validations/review_000/comparison/previews/old-camera/stale.png'
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b'old render')
        write(work/'submission.json', {'decision': 'finish', 'scene': read(work/'inputs/scene.json')})

    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    report = automation.reconstruct(project, candidate='current')
    assert report['status'] == 'DRAFT_READY', report
    owner = Candidate(project, 'current')
    from real2sim_builder.visual_evidence import comparison_image, selected_comparison
    source = selected_comparison(owner.root, owner.root/'fitting/final')
    assert source.parent.name == 'review_001'
    assert not comparison_image(owner.root, source, 'old-camera', 'stale')
    assert read(source/'metrics.json')['images']


def test_one_camera_failure_keeps_other_native_preview(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation, rendering
    from real2sim_builder.files import read
    project, _, _ = scene_prepare_fixture(tmp_path,'one view fails')
    def submit(owner,work,attempt,deadline,*,continuation):
        assert not continuation
        scene = read(work/'inputs/scene.json')
        obj = copy.deepcopy(scene['objects'][1])
        obj.update(id='unfinished', pose=value(None), dimensions=value(None),
                   visual={'type':'unknown'}, collision={'type':'unknown'},
                   color=value(None), physics={})
        scene['objects'].append(obj)
        write(work/'submission.json', {'scene':scene, 'decision':'finish'})
    rgb=rendering.Renderer.rgb
    def fail_wrist(self, camera):
        if camera == 'wrist':
            raise RuntimeError('wrist offline')
        return rgb(self, camera)
    monkeypatch.setattr(agent_workspace,'_execute_session',submit)
    monkeypatch.setattr(rendering.Renderer,'rgb',fail_wrist)
    report=automation.reconstruct(project,candidate='view_fail')
    assert report['status'] == 'PARTIAL_DRAFT' and report['scene_saved'], report
    assert any('wrist offline' in need for need in report['needs'])
    from real2sim_builder.candidate import Candidate
    owner = Candidate(project,'view_fail')
    metrics = read(owner.root/'metrics.json')
    assert [row['camera_type'] for row in metrics['images']] == ['side']
    assert metrics['omitted_objects'] == ['unfinished']
    assert any(obj['id']=='unfinished' for obj in owner.scene['objects'])
    assert 'review_package' not in report


def test_invalid_wrist_mount_only_excludes_that_view_from_initial_fit(tmp_path):
    from real2sim_builder.agent_workspace import _setup, bind_observations
    from real2sim_builder.candidate import Candidate

    project, _, captures = scene_prepare_fixture(tmp_path, 'one camera binding')
    owner = Candidate.create(project, 'initial')
    context, _ = _setup(owner, {}, None, False)
    scene = owner.scene
    wrist = next(camera for camera in scene['cameras'] if camera['id'] == 'wrist')
    wrist['frame'] = 'world'
    bound, needs = bind_observations(project, scene, context)
    side = next(image['id'] for image in captures if image['camera'] == 'side')
    assert list(bound['view_registrations']) == [side]
    assert bound['reconstruction_state']['alignment_image_ids'] == [side]
    assert any('Wrist' in reason for reason in needs)
    with pytest.raises(ValueError, match='Wrist'):
        bind_observations(project, scene, {**context, 'refit': True})


@pytest.mark.parametrize(('side', 'wrist', 'expected'), [
    (1.0, 8.0, 'REGRESSED'),
    (1.0, 4.5, 'IMPROVED'),
    (3.8, 4.0, 'NO_CHANGE'),
])
def test_second_trial_candidate_selection(tmp_path, monkeypatch, side, wrist, expected):
    from PIL import Image
    from real2sim_builder import agent_workspace, automation, validation
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read
    project, _, _ = scene_prepare_fixture(tmp_path, 'keep best')
    turns = []
    def submit(owner,work,attempt,deadline,*,continuation):
        turns.append(attempt.name)
        scene = read(work/'inputs/scene.json')
        scene['lights']['ambient'] = value(([.25] if len(turns)==1 else [.65])*3,'estimated')
        write(work/'submission.json',{'decision':'checkpoint' if len(turns)==1 else 'finish','scene':scene})
    # Fixed per-camera scores isolate the selection rule from the renderer.
    def scores(project,scene,folder,options):
        bright = scene['lights']['ambient']['value'][0] > .5
        rows = [{'image_id':im['id'], 'camera':im['camera'], 'camera_type':im['camera_type'],
                 'split':'train', 'mae':.1, 'rmse':.1, 'edge_iou':.9,
                 'objects':[{'object_id':'block','center_error_px':(
                     wrist if im['camera_type']=='wrist' else side) if bright else 4.0}],
                 'q_measured':im['q_measured']}
                for im in project.scene_evidence(scene)['images'] if im.get('q_measured') is not None]
        result = {'images':rows,'needs':[], 'input_signature':project.signature(scene)}
        write(folder/'metrics.json', result)
        for row in rows:
            preview = folder/'previews'/row['image_id']/'side_by_side.png'
            preview.parent.mkdir(parents=True)
            Image.new('RGB', (4, 4)).save(preview)
        return result
    monkeypatch.setattr(agent_workspace,'_execute_session',submit)
    monkeypatch.setattr(validation,'alignment_metrics',scores)
    report=automation.reconstruct(project,candidate='guarded')
    assert report['status'] == ('PARTIAL_DRAFT' if expected == 'REGRESSED' else 'DRAFT_READY'), report
    assert len(turns) == 2
    assert report['selection']['status'] == expected
    owner=Candidate(project,'guarded')
    assert owner.scene['lights']['ambient']['value'] == ([.65] if expected == 'IMPROVED' else [.25])*3
    review = owner.root/'workspace/validations/review_002'
    assert read(review/'draft.json')['lights']['ambient']['value'] == [.65]*3
    assert (review/'comparison/metrics.json').is_file()
    feedback = read(owner.root/'workspace/work/feedback.json')['selection']
    assert feedback['status'] == expected
    if expected == 'IMPROVED':
        assert feedback['local_tradeoffs_px'][0]['camera_type'] == 'wrist'
        assert '+0.50 px' in feedback['warnings'][0]
    if expected == 'NO_CHANGE':
        assert report['retained_previous_scene']
        assert all(row['objects'][0]['center_error_px'] == 4 for row in read(owner.root/'metrics.json')['images'])


def test_added_landmark_rechecks_previous_checkpoint_on_same_original_pixels(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.calibration.camera import project_point
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read, sha
    from real2sim_builder.observations import annotation_evidence

    project, _, captures = scene_prepare_fixture(tmp_path, 'add a landmark')
    scene = project.scene
    scene['objects'][1]['pose']['provenance'] = 'estimated'
    project.save_scene(scene)
    index = project.root/'input/evidence.yaml'
    original = sha(index)
    side = next(row for row in captures if row['camera'] == 'side')

    def submit(owner, work, attempt, deadline, *, continuation):
        scene = read(work/'inputs/scene.json')
        bundle = {'scene':scene, 'decision':'checkpoint'}
        if continuation:
            scene['objects'][1]['pose']['value'][0][3] += .02
            uv, _ = project_point(scene, scene['cameras'][0], {'object':'block', 'point_m':[0,0,0]})
            bundle.update(decision='finish', landmarks=[{'image_id':side['id'], 'source_image_sha256':side['sha256'],
                'object_id':'block', 'point_m':[0,0,0], 'uv_px':uv.tolist(), 'description':'visible reference on block'}])
        write(work/'submission.json', bundle)
    monkeypatch.setattr(agent_workspace,'_execute_session',submit)
    report = automation.reconstruct(project, candidate='fit')
    assert report['status'] == 'DRAFT_READY', report
    assert report['selection']['status'] == 'IMPROVED' and report['selection']['geometry_evaluated']
    owner = Candidate(project, 'fit')
    baseline = read(owner.root/'workspace/validations/review_002/baseline/metrics.json')
    assert any(obj['landmark_count'] == 1 for row in baseline['images'] for obj in row['objects'])
    assert not annotation_evidence(project, owner.scene)['landmarks']
    assert len(annotation_evidence(project, owner.scene, include_partial_model=True)['landmarks']) == 1
    assert sha(index) == original


def test_landmark_rejects_reserved_or_invalid_original_pixels(tmp_path):
    from real2sim_builder.agent_workspace import _setup, bind_observations, bind_trial_landmarks
    from real2sim_builder.candidate import Candidate

    project, _, captures = scene_prepare_fixture(tmp_path, 'landmark source')
    owner = Candidate.create(project, 'fit')
    context, _ = _setup(owner, {}, None, False)
    scene, _ = bind_observations(project, owner.scene, context)
    side = next(row for row in captures if row['camera'] == 'side')
    row = {'image_id':side['id'], 'source_image_sha256':side['sha256'], 'object_id':'block',
           'point_m':[0,0,0], 'uv_px':[20,30], 'description':'visible feature'}
    with pytest.raises(ValueError, match='training'):
        bind_trial_landmarks(project, scene, {**context, 'training_ids':[]}, [row])
    with pytest.raises(ValueError, match='original-grid'):
        bind_trial_landmarks(project, scene, context, [{**row, 'uv_px':side['resolution']}])
    with pytest.raises(ValueError, match='SHA differs'):
        bind_trial_landmarks(project, scene, context, [{**row, 'source_image_sha256':'0'*64}])


def test_refit_can_render_and_adopt_structure_from_frozen_catalogue(tmp_path, monkeypatch):
    import numpy as np
    from real2sim_builder import agent_workspace, automation, rendering
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.editing import apply
    from real2sim_builder.files import read, sha
    from real2sim_builder.object_assets import instance_operation, register_object_asset
    from test_object_assets import asset_fixture

    project, _, captures = scene_prepare_fixture(tmp_path, 'structure')
    evidence = project.read_evidence(resolve=False)
    wrist, = (row for row in evidence['images'] if row['camera'] == 'wrist')
    wrist['observed_objects'] = ['block']
    project.write_evidence(evidence)
    silhouettes = rendering.Renderer.visible_silhouettes
    def occluded_wrist(renderer, camera):
        if camera == 'wrist':
            width, height = wrist['resolution']
            return {'table':np.ones((height,width),bool), 'block':np.zeros((height,width),bool)}
        return silhouettes(renderer,camera)
    monkeypatch.setattr(rendering.Renderer,'visible_silhouettes',occluded_wrist)
    original = register_object_asset(project, asset_fixture(tmp_path/'first'), asset_id='prop')
    replacement = register_object_asset(project, asset_fixture(tmp_path/'second'), asset_id='prop', origin='refit origin')
    scene = apply(project.scene, [instance_operation(project, original['manifest'], 'prop')], project.root)
    prop = next(obj for obj in scene['objects'] if obj['id'] == 'prop')
    prop['pose'] = value(copy.deepcopy(scene['objects'][1]['pose']['value']), 'estimated')
    project.save_scene(scene)
    source_before = sha(project.root/'working/current_scene.yaml')
    owner = Candidate.create(project, 'refit', source_scene=scene, source_revision={'identity':{}})
    bound_before = sha(owner.root/'alignment_source.yaml')

    def submit(owner, work, attempt, deadline, *, continuation):
        assert not continuation
        scene = read(work/'inputs/scene.json')
        missing = copy.deepcopy(scene['objects'][1])
        missing.update(id='missing_cup', pose=value(copy.deepcopy(missing['pose']['value']), 'estimated'),
                       dimensions=value([.03]*3, 'estimated'), color=value([.4]*3,'estimated'),
                       physics={}, visual={'type':'sphere'}, collision={'type':'sphere'})
        scene['objects'].append(missing)
        scene['lights']['ambient'] = value([.23]*3,'estimated')
        write(work/'submission.json', {'scene':scene,'assets':{'prop':{'library':replacement['manifest']}},'decision':'finish'})
    monkeypatch.setattr(agent_workspace,'_execute_session',submit)
    report = automation.run_scene_agent(project, candidate='refit', scene_state=captures[0]['scene_state_id'],
                                       config={'image_ids':[row['id'] for row in captures]}, refit_only=True)
    assert report['status'] == 'DRAFT_READY', report
    assert len(read(owner.root/'metrics.json')['images']) == 2
    assert any('occluded by one surface' in need for need in report['needs'])
    assert any('observed objects absent in the render: block' in need for need in report['needs'])
    assert owner.scene['lights']['ambient']['value'] == [.23]*3
    assert {obj['id'] for obj in owner.scene['objects']} >= {'missing_cup', 'prop'}
    assert next(obj for obj in owner.scene['objects'] if obj['id']=='prop')['object_asset']['version']==replacement['version']
    assert sha(owner.root/'alignment_source.yaml') == bound_before
    assert sha(project.root/'working/current_scene.yaml') == source_before


def test_estimated_primitives_and_explicit_temporary_removal(tmp_path):
    from real2sim_builder.agent_workspace import compile_scene

    project = Project.create(tmp_path, 'temporary objects')
    seed = legacy_scene()
    scene = copy.deepcopy(seed)
    primitive = copy.deepcopy(scene['objects'][1])
    primitive.update(id='temporary', visual={'type':'cylinder'}, collision={'type':'unknown'},
                     dimensions=value([.03]*3,'estimated'), pose=value(primitive['pose']['value'],'estimated'),
                     color=value([.5]*3, 'estimated'), physics={})
    scene['objects'].append(primitive)
    submission = tmp_path/'submission.json'
    write(submission, {'scene':scene})
    prior, _, _ = compile_scene(project, seed, submission, {}, {})
    assert prior['objects'][-1]['visual']['type']=='cylinder'
    write(submission, {'scene':seed})
    with pytest.raises(ValueError, match='remove_objects'):
        compile_scene(project, seed, submission, {}, {}, previous_draft=prior)
    write(submission, {'scene':seed, 'remove_objects':{'temporary':'duplicate reflection'}})
    result, needs, _ = compile_scene(project, seed, submission, {}, {}, previous_draft=prior)
    assert result == seed and any('duplicate reflection' in need for need in needs)
    prior['objects'][-1]['object_asset'] = {'user_selected':True}
    with pytest.raises(ValueError, match='protected'):
        compile_scene(project, seed, submission, {}, {}, previous_draft=prior)
    prior['objects'][-1].pop('object_asset')
    prior['workflow'] = {'tasks':[{'pick':'temporary'}]}
    with pytest.raises(ValueError, match='task-referenced'):
        compile_scene(project, seed, submission, {}, {}, previous_draft=prior)


def test_first_draft_recovers_after_process_exit_between_receipt_and_scene(tmp_path, monkeypatch):
    import subprocess
    import sys
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read

    project = Project.create(tmp_path/'scenes', 'crash at publication')
    project.save_scene(legacy_scene())
    phone_inputs(project, tmp_path)
    child = """
import os, sys
from real2sim_builder import agent_workspace, automation
from real2sim_builder.candidate import Candidate
from real2sim_builder.project import Project
from real2sim_builder.files import read, write
def submit(owner, work, attempt, deadline, *, continuation):
    scene = read(work / 'inputs/scene.json')
    scene['lights']['ambient']['value'] = [.37]*3
    write(work/'submission.json', {'decision':'finish','scene':scene})
save = Candidate.save
def kill_at_publication(self, scene):
    if (self.root/'workspace/draft.json').is_file():
        os._exit(71)
    return save(self, scene)
Candidate.save = kill_at_publication
agent_workspace._execute_session = submit
automation.reconstruct(Project(sys.argv[1]), candidate='recover')
"""
    child_result = subprocess.run([sys.executable, '-B', '-c', child, str(project.root)], timeout=30)
    assert child_result.returncode == 71
    owner = Candidate(project, 'recover')
    assert (owner.root/'workspace/draft.json').is_file()
    assert owner.scene['lights']['ambient']['value'] != [.37]*3
    def unexpected_turn(*args, **kwargs):
        pytest.fail('A verified draft and its pending submission already exist')
    monkeypatch.setattr(agent_workspace, '_execute_session', unexpected_turn)
    report = automation.reconstruct(Project(project.root), candidate='recover')
    assert report['scene_saved'] and report['status'] == 'PARTIAL_DRAFT', report
    assert read(project.root/report['saved_draft'])['lights']['ambient']['value'] == [.37]*3
    assert owner.scene['lights']['ambient']['value'] == [.37]*3


def test_workspace_can_start_without_optional_usd_preview(monkeypatch):
    import sys
    from real2sim_builder.agent_workspace import _runtime
    monkeypatch.setitem(sys.modules, 'pxr', None)
    runtime, _ = _runtime()
    assert runtime['python'] and runtime['preview'] is None


def test_legacy_sdk_rgb_is_frozen_as_appearance_without_measured_q(tmp_path):
    from PIL import Image
    from real2sim_builder.agent_workspace import _setup, freeze_inputs
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read, sha
    from real2sim_builder.observations import input_images

    project = Project.create(tmp_path/'scenes', 'SDK reference')
    owner = Candidate.create(project, 'sdk')
    path = project.root/'input/observations/first/side.png'
    path.parent.mkdir(parents=True)
    Image.new('RGB', (40, 30), 'white').save(path)
    raw = project.read_evidence(resolve=False)
    raw['images'] = [{'path':path.relative_to(project.root).as_posix(), 'sha256':sha(path),
                      'camera':'side', 'role':'scene_photo', 'split':'train',
                      'resolution':[40, 30], 'q_measured':[.1]}]
    project.write_evidence(raw)
    original = sha(project.root/'input/evidence.yaml')
    context, _ = _setup(owner, {}, None, False)
    reference, = context['appearance_ids']
    assert reference.startswith('sdk_rgb_')
    assert not context['training_ids']
    assert not input_images(project, 'sdk_appearance')[0]
    assert project.evidence['images'][0]['id'] == reference
    assert 'q_measured' not in project.evidence['images'][0]
    workspace = owner.root/'work'
    workspace.mkdir()
    freeze_inputs(project, owner.scene, context, workspace, {})
    assert any(sha(image) == sha(path) for image in (workspace/'inputs').rglob('*.png'))
    assert sha(project.root/'input/evidence.yaml') == original


def test_refit_retry_reuses_render_and_keeps_crashed_trial(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation, validation
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read, sha

    project, _, captures = scene_prepare_fixture(tmp_path, 'recover refit')
    source = project.scene
    owner = Candidate.create(project, 'refit', source_scene=source, source_revision={'identity':{}})
    sealed = sha(owner.root/'alignment_source.yaml')
    original = validation.alignment_metrics
    renders = []
    calls = []

    def count_renders(project, scene, folder, options):
        renders.append(folder.name)
        return original(project, scene, folder, options)

    def submit(owner, work, attempt, deadline, *, continuation):
        calls.append(attempt.name)
        trial = read(work/'inputs/scene.json')
        trial['lights']['ambient'] = value([.23]*3, 'estimated')
        step = len(calls)
        bundle = {'scene':trial, 'needs':['initial note' if step < 3 else 'updated note'], 'decision':'checkpoint'}
        if step == 2:
            write(work/'experiments/extra.json', {'result':'more visual evidence'})
        if step == 4:
            bundle['decision'] = 'finish'
        write(work/'submission.json', bundle)
        if step == 4:
            raise RuntimeError('interrupted after proposal')

    monkeypatch.setattr(validation, 'alignment_metrics', count_renders)
    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    options = {'candidate':'refit','scene_state':captures[0]['scene_state_id'],
               'config':{'image_ids':[row['id'] for row in captures]},'refit_only':True}
    first = automation.run_scene_agent(project, **options)
    assert len(calls) == 4 and renders.count('comparison') == 1
    assert first['status'] == 'FAILED' and read(project.root/first['trial_draft'])['lights']['ambient']['value'] == [.23]*3
    assert sha(owner.root/'alignment_source.yaml') == sealed
    restored = automation.run_scene_agent(Project(project.root), **options)
    assert restored['status'] == 'DRAFT_READY' and len(calls) == 4, restored
    assert owner.scene['lights']['ambient']['value'] == [.23]*3


def test_labelled_memo_tuple_preserves_axis_and_measurement_provenance():
    from real2sim_builder.agent_workspace import _measurement

    statement = 'block 가로×세로×높이 24×30×42 mm'
    memo = {'text': statement, 'sha256': 'a'*64}
    row = {'id':'block', 'prompt':'block'}
    claims = [{'field':axis, 'object_id':'block', 'subject_quote':'block', 'axis_quote':label,
               'statement_quote':statement, 'value_quote':'24×30×42 mm', 'value':number, 'unit':'mm'}
              for axis,label,number in zip('xyz', ('가로','세로','높이'), ('24','30','42'))]
    geometry = {'evidence_quote':statement, 'dimensions_m':[.024,.030,.042], 'wall_m':None,
                'measurement_claims':claims, 'provenance':'measured'}
    from real2sim_builder.authoring import memo_dimension_claims
    assert memo_dimension_claims(geometry, row, memo, {})
    certified = _measurement({'measurement':{'dimensions_m':geometry['dimensions_m'],'quote':statement,
                          'claims':claims,'subject':'block'}}, 'block', memo, {})
    assert certified['provenance'] == 'measured' and certified['value'] == [.024,.030,.042]
    wrong = copy.deepcopy(geometry)
    wrong['measurement_claims'][1]['value'] = '42'
    with pytest.raises(ValueError, match='contradicts'):
        memo_dimension_claims(wrong, row, memo, {})


def test_workspace_imports_keep_the_public_symbols_after_extraction():
    from real2sim_builder import (
        agent_workspace, automation, fitting_scores, mujoco_renderer, rendering,
        submission_compiler, workspace_inputs,
    )

    assert automation.fitting_scores is fitting_scores.fitting_scores
    assert automation.compare_fitting_scores is fitting_scores.compare_fitting_scores
    assert agent_workspace.compile_scene is submission_compiler.compile_scene
    assert agent_workspace.freeze_inputs is workspace_inputs.freeze_inputs
    assert rendering.Renderer is mujoco_renderer.Renderer
    assert rendering.configure_if_compatible is mujoco_renderer.configure_if_compatible


def _completed_validation(tmp_path, monkeypatch):
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.files import read

    project, _, _ = scene_prepare_fixture(tmp_path, 'workspace validator')
    calls = []

    def submit(owner, work, attempt, deadline, *, continuation):
        calls.append(attempt)
        write(work/'submission.json', {'decision': 'finish', 'scene': read(work/'inputs/scene.json')})

    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    report = automation.reconstruct(project, candidate='draft')
    assert report['status'] == 'DRAFT_READY', report
    receipt_path = project.root/'scratch/agent/draft/workspace/validated.json'
    return project, report, receipt_path, calls


# SHA-256 written by the Builder at each release. These are receipt fixtures,
# independent of today's validator source and its migration implementation.
@pytest.mark.parametrize('previous_validator, accepted', [
    pytest.param('d4cb0ac629e2a4b3ab20b495f0354e8a00754fc2fbe883a6b199e09fb2e68a6b', True, id='d91712f-pre-p2'),
    pytest.param('c117c6b044722f91650e091cb564bb85b5f4d78a1cddacb3fc6a6ac382956375', True, id='b37869a'),
    pytest.param('e2a685f86dab8a37b64ae80ba1c373638d10e30da50659579ca4bc2ac3334030', True, id='0c63516'),
    pytest.param('c9f24309318cd3f4ab2841e8a89764a7fe7be3414a4700f4cc2b3fcdd0b2292a', True, id='9f15eba'),
    pytest.param('4e026a2cf1a6d8c8817daa405b458ba78a059977549886d3ebd1f67d4ddea990', True, id='0005729'),
    pytest.param('fa6a87a366db0174a0a452071f69f4da067cda20579731a7dca561e039e74b0f', True, id='ed7e9cb'),
    pytest.param('0' * 64, False, id='unknown'),
])
def test_validated_workspace_receipt_accepts_only_audited_versions(tmp_path, monkeypatch, previous_validator, accepted):
    from real2sim_builder import automation
    from real2sim_builder.files import read

    project, report, receipt_path, calls = _completed_validation(tmp_path, monkeypatch)
    receipt = read(receipt_path)
    # Completed legacy receipts also recorded the published checkpoint.
    del receipt['validation_contract_version']
    write(receipt_path, {**receipt, 'validator': previous_validator})
    resumed = automation.reconstruct(Project(project.root), candidate='draft')
    assert len(calls) == 1
    if accepted:
        assert resumed['status'] == 'DRAFT_READY', resumed.get('error')
        assert resumed['review_package'] == report['review_package']
    else:
        assert resumed['status'] == 'FAILED'
        assert 'Validation code changed' in resumed['error']


@pytest.mark.parametrize('contract_change', ['unchanged', 'newer', 'malformed'])
def test_validated_workspace_receipt_uses_semantic_contract(tmp_path, monkeypatch, contract_change):
    from real2sim_builder import automation
    from real2sim_builder.files import read
    from real2sim_builder.workspace_fingerprints import validation_identity

    project, report, receipt_path, calls = _completed_validation(tmp_path, monkeypatch)
    receipt = read(receipt_path)
    assert receipt['validator'] == validation_identity()
    version = receipt['validation_contract_version']
    assert isinstance(version, str) and version
    if contract_change == 'unchanged':
        # A release with only implementation changes recorded a different source SHA.
        receipt['validator'] = 'e' * 64
    elif contract_change == 'newer':
        receipt['validation_contract_version'] = 'unsupported-version'
    else:
        receipt['validation_contract_version'] = None
    write(receipt_path, receipt)

    resumed = automation.reconstruct(Project(project.root), candidate='draft')
    assert len(calls) == 1
    if contract_change == 'unchanged':
        assert resumed['status'] == 'DRAFT_READY', resumed.get('error')
        assert resumed['review_package'] == report['review_package']
    else:
        assert resumed['status'] == 'FAILED'
        assert 'Validation' in resumed['error']


def test_shared_archive_keeps_two_valid_pairs_when_third_state_is_damaged(tmp_path):
    from pathlib import Path
    from shutil import copytree
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.capture import import_snapshots
    from real2sim_builder.files import read, sha
    from real2sim_builder.workspace_inputs import _setup, initial_capture_availability
    import test_capture_sensor_contract as sensor

    project, _, captures = scene_prepare_fixture(tmp_path, 'shared archive', multiple=True)
    model, mapper = sensor._robot(tmp_path)
    third = sensor._write_snapshot(tmp_path, model, mapper, paired=False, bound=False, sequence=3)
    import_snapshots(project, third)
    evidence = project.read_evidence(resolve=False)
    target = captures[0]['capture_manifest']
    manifest_path = project.root / target
    manifest = read(manifest_path)
    for session in evidence['capture_sessions']:
        if session['path'] == target:
            continue
        source = project.root / session['path']
        entry, = read(source)['snapshots']
        folder = manifest_path.parent / entry['id']
        copytree(source.parent, folder)
        # A shared session may contain multiple views of the same layout.
        layout = manifest['snapshots'][0]['scene_state_id']
        metadata = folder / 'metadata.json'
        write(metadata, {**read(metadata), 'scene_state_id':layout})
        manifest['snapshots'].append({**entry, 'path': entry['id'], 'scene_state_id': layout,
                                      'metadata_sha256': sha(metadata)})
        for row in evidence['images']:
            if row.get('capture_manifest') == session['path']:
                row['capture_manifest'] = target
                row['scene_state_id'] = layout
                row['path'] = (folder / Path(row['path']).name).relative_to(project.root).as_posix()
    assert len(manifest['snapshots']) == 3
    write(manifest_path, manifest)
    evidence['capture_sessions'] = [dict(evidence['capture_sessions'][0], path=target, sha256=sha(manifest_path))]
    project.write_evidence(evidence)
    bad = manifest['snapshots'][-1]
    (manifest_path.parent / bad['path'] / 'state.json').write_text('{}')
    project.save_scene(empty('without selected rig'))
    candidate = Candidate.create(project, 'draft', pending_capture_selection=True)
    context, _ = _setup(candidate, {}, None, False)
    assert set(context['training_ids']) == {row['id'] for row in captures}, context['excluded_captures']
    assert 'hash mismatch' in context['excluded_captures'][bad['id']]
    assert initial_capture_availability(project, {}) == (True, True)

    from real2sim_builder.automation import agent_export_inputs
    scene = candidate.scene
    scene['view_registrations'] = {name: {} for name in context['training_ids']}
    model_sha = scene['robot_model']['model_sha256']
    scene['robot_model']['capture_kinematics'] = {
        'source_model_sha256':model_sha, 'target_model_sha256':model_sha}
    native, required = agent_export_inputs(project, scene)
    assert len(native['initial_joint_rad']) == 6 and required[0]['usage'] == 'identity_evidence'
