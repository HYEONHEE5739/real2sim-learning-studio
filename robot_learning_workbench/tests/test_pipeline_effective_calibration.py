"""B-10 at the Source and real Policy model-radian boundaries."""
from pathlib import Path
from time import perf_counter_ns

import numpy as np
import pytest

from real2sim_builder.files import read, sha
from robot_learning_workbench.robot.effective_profile import DeviceJointAdapter


def test_pipeline_prefers_selected_configuration_and_device_profile(tmp_path):
    from types import SimpleNamespace
    from robot_learning_workbench.robot.effective_profile import FILENAME, pipeline_profile

    root = tmp_path / 'scenes/project/exports/revision'
    root.mkdir(parents=True)
    package = SimpleNamespace(root=root, files=())
    devices = tmp_path / 'devices'
    default = devices / 'so-101-device' / FILENAME
    local = devices / 'custom-follower' / FILENAME
    configured = devices / 'explicit-config' / FILENAME
    for path in (default, local, configured):
        path.parent.mkdir(parents=True)
        path.write_text('{}')
    device = local.parent / 'follower.json'
    assert pipeline_profile(package, device, configuration=configured.parent / 'capture.yaml') == (configured, 'device', None)
    assert pipeline_profile(package, device) == (local, 'device', None)
    local.unlink()
    assert pipeline_profile(package, device) == (default, 'device', None)
    package.files = (SimpleNamespace(path=FILENAME, sha256='a'*64),)
    assert pipeline_profile(package, device) == (root / FILENAME, 'scene', 'a'*64)


def test_bounded_inverse_converges_with_strong_gravity_coupling():
    from types import SimpleNamespace
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    adapter = object.__new__(DeviceJointAdapter)
    adapter.profile = EffectiveJointCalibration(sag_rad_per_nm=(0., .5, .5, 0., 0.))
    adapter.gravity = SimpleNamespace(
        limits=np.tile([-1., 1.], (6, 1)),
        evaluate=lambda q, _: np.array([0., 2.8*q[1] + .4*q[2], -1.6*q[2] + .2*q[1], 0., 0., 0.]))
    adapter.base = np.eye(4)
    q = np.array([.1, .2, .32, -.1, .2, .55])
    target = adapter.real_to_sim(q)
    recovered = adapter.sim_to_real(target)
    np.testing.assert_allclose(recovered, q, atol=1e-6, rtol=0)
    bounded = adapter.gravity.limits.copy()
    bounded[1] = [-.2, .15]
    saturated = adapter.sim_to_real(target, limits=bounded)
    assert saturated[1] == .15
    free = [0, 2, 3, 4, 5]
    np.testing.assert_allclose(adapter.real_to_sim(saturated)[free], target[free], atol=1e-6, rtol=0)


def test_saved_b10_inverse_round_trip_and_limits(record_property):
    from dataclasses import asdict, replace
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration, GravityTorques
    from robot_learning_workbench.robot.effective_profile import SCHEMA, _gravity_identity, _mapping_identity

    runs = Path(__file__).resolve().parents[2] / 'workbench_runs'
    project = runs / 'scenes/scene-pickplace-colorblock'
    bundle_candidates = [project / 'scratch/agent/auto_005/evidence/b10_visual_calibration/attempt_001/artifacts',
                         *sorted((runs / 'diagnostics').glob('publish-auto005-b10.*'))]
    fit_files = ('b10_result.json', 'calibrated_scene.yaml', 'effective_calibration.json')
    artifacts = next((folder for folder in bundle_candidates if all((folder / name).is_file() for name in fit_files)), None)
    if artifacts is None:
        pytest.skip('Archived auto_005 B-10 replay evidence is local')
    result, scene, profile = (artifacts / name for name in fit_files)
    report, authored = read(result), read(scene)
    fit = EffectiveJointCalibration.load(profile)
    robot = authored['robot_model']
    model_candidates = (project / robot['path'],
                        runs / 'diagnostics/auto005-robot-kinematics/isaac-probe/rig' / Path(robot['path']).name)
    model = next((path for path in model_candidates if path.is_file() and sha(path) == fit.urdf_sha256), None)
    if model is None:
        pytest.skip('Archived B-10 inference URDF is local')
    assert (report['candidate'], report['model']) == ('auto_005', 'B-10')
    assert {path.name: sha(path) for path in (scene, profile)} == report['files']
    mapping = robot['mapping']
    assert mapping['sha256'] == fit.mapping_sha256 and robot['model_sha256'] == fit.urdf_sha256
    joint_fit = replace(fit, base_delta=(0.,)*6, side_delta=(0.,)*6,
                        mount_translation_m=(0.,)*3, mount_rotation_rad=(0.,)*3, scene_binding_sha256='')
    record = {'schema': SCHEMA, 'device_id': 'archived-follower', 'profile_name': 'B-10',
              'mapping_identity': _mapping_identity(mapping), 'gravity_identity': _gravity_identity(GravityTorques(model)),
              'profile': asdict(joint_fit)}
    protected = (result, scene, profile, model)
    before = [sha(path) for path in protected]
    base = authored['frames']['robot_base']['transform']['value']
    adapter = DeviceJointAdapter(record, model, base, mapping)
    rows = report['replayed'][:10]
    assert len(rows) == 10
    errors, forward_ms, inverse_ms = [], [], []
    for _ in range(30):
        for row in rows:
            measured = np.array(row['measured_rad'])
            start = perf_counter_ns()
            target = adapter.apply(measured)
            elapsed = perf_counter_ns()
            recovered = adapter.sim_to_real(target)
            inverse_ms.append((perf_counter_ns() - elapsed) / 1e6)
            forward_ms.append((elapsed - start) / 1e6)
            errors.append(float(np.max(np.abs(recovered - measured))))
            np.testing.assert_allclose(target, row['simulation_rad'], atol=1e-12, rtol=0)
            np.testing.assert_array_equal(measured, row['measured_rad'])
    assert max(errors) < 1e-5
    lower, upper = adapter.gravity.limits.T
    np.testing.assert_array_equal(adapter.sim_to_real(np.full(6, 10.)), upper)
    np.testing.assert_array_equal(adapter.sim_to_real(np.full(6, -10.)), lower)
    near_limit = np.where(np.arange(6) % 2, upper - 1e-4, lower + 1e-4)
    np.testing.assert_allclose(adapter.sim_to_real(adapter.apply(near_limit)), near_limit, atol=1e-6)
    with pytest.raises(ValueError, match='finite'):
        adapter.sim_to_real([float('nan')]*6)
    record_property('auto005_round_trip_max_rad', max(errors))
    for name, series in (('forward_ms', forward_ms), ('inverse_ms', inverse_ms)):
        record_property(name + '_median', float(np.median(series)))
        record_property(name + '_p95', float(np.percentile(series, 95)))
    assert [sha(path) for path in protected] == before


@pytest.fixture
def pipeline_scene(tmp_path):
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import write
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration
    from robot_learning_workbench.robot.effective_profile import approve_device_profile
    from robot_learning_workbench.robot.registration import bind_configuration
    from test_native_reconstruction_execution import native_project

    workspace, project, mapping = native_project(tmp_path)
    scene = project.scene
    robot = project.root / scene['robot_model']['path']
    selected_device = workspace / 'devices/fixture'
    selected_device.mkdir(parents=True)
    write(selected_device / 'leader.json', {'role': 'leader'}, json_format=True)
    write(selected_device / 'capture.yaml', {'inputs': {'leader_device_profile': 'leader.json'}})
    bind_configuration(project.root, selected_device / 'capture.yaml', workspace)
    default_device = workspace / 'devices/so-101-device'
    default_device.mkdir()
    write(default_device / 'capture.yaml',
          {'inputs': {'robot_model': str(robot), 'calibration_profile': 'precision.json'}})
    write(default_device / 'precision.json', mapping['profile'], json_format=True)

    def approve(offset, name):
        fit = tmp_path / 'fit.json'
        EffectiveJointCalibration(offset_rad=(offset, 0., 0., 0., 0.),
                                  urdf_sha256=sha(robot), mapping_sha256=mapping['sha256']).save(fit)
        return approve_device_profile(default_device / 'capture.yaml', fit, robot, profile_name=name)

    def export(name, *, profile=None):
        if profile:
            scene.setdefault('reconstruction_state', {})['device_joint_calibration'] = read(profile)
        project.save_scene(scene)
        write(project.root / 'working/validation/report.json',
              {'passed': False, 'input_signature': project.signature()})
        destination = project.root / 'exports' / name
        export_revision(project, destination=destination, revision=name, allow_unvalidated=True,
                        native_options={'initial_joint_rad': [0.]*6})
        return destination / 'scene.json'

    return project, mapping, approve, export


def test_source_demo_native_targets_prefer_pinned_profile_and_preserve_leader(tmp_path, pipeline_scene):
    from types import SimpleNamespace

    from real2sim_builder.files import write
    from robot_learning_workbench.data.native import load_catalog, read_array
    from robot_learning_workbench.engines.mujoco import source
    from robot_learning_workbench.recipe import RecipeError, prepare_recipe, read_recipe, verify_prepared_inputs
    from robot_learning_workbench.robot.calibration import JOINTS

    project, _, approve, export = pipeline_scene
    export('without-profile')
    leader_q = [.1, .05, -.06, .04, .1, -.12]

    class LeaderFixture:
        last_raw = {}
        precision_mapper = SimpleNamespace(
            calibrated_to_observation=lambda native, raw: dict(zip(JOINTS, native)),
            calibrated_to_urdf=lambda native: dict(zip(JOINTS, native)))

        def connect(self): pass

        def activate(self): pass

        def read(self): return leader_q, None

        def close(self): pass

    def run(label, reason, offset=0., expected_profile=None, enabled=True, exercise_retry=False):
        recipe = tmp_path / (label + '.yaml')
        execution = {'episodes': 1, 'episode_time_s': .3, 'reset_time_s': 0.}
        if not enabled:
            execution['device_effective_enabled'] = False
        write(recipe, dict(schema_version=1, stage='source', engine='mujoco',
                           inputs={'scene': str(project.root)},
                           execution=execution,
                           output={'directory': label}))
        plan = prepare_recipe(read_recipe(recipe))
        if expected_profile is not None:
            entry = plan.resolved_inputs['device_effective_calibration']
            assert entry['path'] == str(expected_profile)
            assert entry['files'][expected_profile.name] == sha(expected_profile)
        else:
            assert 'device_effective_calibration' not in plan.resolved_inputs
        events = []
        discarded_id = None
        sent_stale_save = False
        def commands():
            nonlocal discarded_id, sent_stale_save
            payload = events[-1]['payload']
            if exercise_retry and discarded_id is None and payload.get('tick') == 1:
                discarded_id = payload['episode_id']
                return ({'kind':'discard','command_id':'retry','episode_id':discarded_id,'payload':{'reason':'user'}},)
            if discarded_id is not None and not sent_stale_save and payload.get('tick') == 0:
                sent_stale_save = True
                return ({'kind':'save','command_id':'stale-save','episode_id':discarded_id},)
            return ()
        result = source.run(plan, events=events.append, commands=commands, leader=LeaderFixture())
        assert result.completed_episodes == 1
        phases = [(progress['source_phase'], progress['source_episode_number'])
                  for event in events if 'source_phase' in (progress := event['payload'].get('progress', {}))]
        assert phases == ([('resetting',1),('recording',1),('discarded',1)] if exercise_retry else []) + [
            ('resetting',1),('recording',1)]
        assert events[-1]['kind'] == 'episode_committed'
        catalog = load_catalog(plan.output_path)
        episode = catalog.episodes[0]
        assert episode.episode_id == 'source-1'
        assert len(list((plan.output_path / 'segments').iterdir())) == 1
        assert len(list((plan.output_path / 'attempts').iterdir())) == 1
        assert len(list((plan.output_path / '.claims').iterdir())) == 1
        assert not list((plan.output_path / '.staging').iterdir())
        if exercise_retry:
            assert any(event['kind'] == 'command_ack' and event['payload']['command_id'] == 'stale-save'
                       and event['payload']['status'] == 'rejected' for event in events)
        correction = episode.metadata['joint_correction']
        assert correction['enabled'] == bool(offset)
        if expected_profile is not None:
            assert correction['source'] == reason and correction['sha256'] == sha(expected_profile)
            assert catalog.execution['effective_joint_profile_sha256'] == correction['sha256']
        else:
            assert correction['reason'] == reason
        assert any('Sim 관절 보정' in event['payload']['message']
                   for event in events if event['kind'] == 'log')
        raw = read_array(episode, 'collection/requested_action')
        np.testing.assert_array_equal(raw, np.tile(leader_q, (len(raw), 1)))
        command = read_array(episode, 'commands/requested_joint_rad')
        expected = np.tile(leader_q, (len(raw), 1))
        expected[:, 0] += offset
        np.testing.assert_allclose(command, expected, atol=1e-12, rtol=0)
        np.testing.assert_allclose(read_array(episode, 'joint_targets'), expected, atol=1e-7, rtol=0)
        assert leader_q == [.1, .05, -.06, .04, .1, -.12]
        return plan

    run('missing', 'profile_missing', exercise_retry=True)
    device_profile = approve(.04, 'Fixture B-10')
    pinned_device = run('device', 'device', .04, device_profile)
    scene_entry = export('with-profile', profile=device_profile)
    approve(.09, 'Newer fixture profile')
    with pytest.raises(RecipeError, match='file bytes changed'):
        verify_prepared_inputs(pinned_device)
    run('packaged', 'scene', .04, scene_entry.parent / device_profile.name)
    run('disabled', 'disabled', enabled=False)
    assert (scene_entry.parent / device_profile.name).is_file()


def test_real_evaluation_converts_policy_io_and_never_sends(tmp_path, pipeline_scene, monkeypatch,
                                                         record_property):
    from types import SimpleNamespace

    from real2sim_builder.files import write
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot import live
    from robot_learning_workbench.robot.calibration import JOINTS, mapper_from_metadata, native_from_raw
    from robot_learning_workbench.robot.effective_profile import RealPolicyCalibrationAdapter, pipeline_joint_adapter

    _, mapping, approve, export = pipeline_scene
    profile = approve(.05, 'Fixture B-10')
    scene_entry = export('real-evaluation', profile=profile)
    default_device = profile.parent
    follower_path = default_device / 'follower.json'
    write(follower_path, {'role': 'follower', 'calibration_id': 'follower_mapping'}, json_format=True)
    checkpoint = tmp_path / 'policy'
    checkpoint.mkdir()
    write(checkpoint / 'config.json', {}, json_format=True)
    recipe = tmp_path / 'evaluation.yaml'
    write(recipe, dict(schema_version=1, stage='real_evaluation',
                       inputs={'policy': str(checkpoint), 'scene': str(scene_entry),
                               'device_profile': str(follower_path),
                               'calibration_profile': str(default_device / 'precision.json')},
                       execution={'episodes': 1, 'mode': 'observe_only'}, output={'directory': 'eval'}))
    plan = prepare_recipe(read_recipe(recipe))
    assert plan.resolved_inputs['device_effective_calibration']['source'] == 'scene'
    mapper = mapper_from_metadata(mapping)

    class MemoryFollower:
        precision_mapper = mapper
        identity = mapper.profile['identity']
        motor_specs = {name: entry['motor'] for name, entry in mapper.profile['joints'].items()}
        last_raw = {name: round(entry['anchor_raw']) for name, entry in mapper.profile['joints'].items()}

        def connect(self): pass

        def close(self): pass

        def read(self):
            from time import monotonic_ns

            native = {name: native_from_raw(self.last_raw[name], self.motor_specs[name]) for name in JOINTS}
            return native, {'end': {'monotonic_ns': monotonic_ns()}}

        def send(self, *_): pytest.fail('Observation-only Real Evaluation sent a command')

    device = MemoryFollower()
    monkeypatch.setattr(live, 'open_inputs', lambda _: (device, {}))
    monkeypatch.setattr(policy, 'policy_inputs', lambda *args: (
        SimpleNamespace(reset=lambda: None), None, None, {'step': 1}, {'joint_order': list(JOINTS)}))
    monkeypatch.setattr(policy, 'observation_batch', lambda joints, *args, **kwargs: joints)
    seen = []
    target = np.array([3., .13, -.15, .2, -.2, .3])

    def infer(_, pre, post, batch, **kwargs):
        seen.append(batch)
        return target[None]

    monkeypatch.setattr(policy, 'infer', infer)
    result = live.run(plan, events=lambda _: None, commands=lambda: ())
    report = read(plan.output_path / 'hardware-report.json')
    row, = report['observations']
    assert result.status == 'completed' and report['arm_commands'] == 0 and not report['command_sent']
    assert not row['command_sent'] and not row['command_applied']
    packaged_profile = scene_entry.parent / profile.name
    assert read(packaged_profile) == read(profile)
    assert report['joint_correction']['sha256'] == sha(packaged_profile)
    assert row['raw'] == device.last_raw
    native, _ = device.read()
    decoded = mapper.calibrated_to_observation(native, raw=device.last_raw)
    np.testing.assert_array_equal(row['q_measured'], [decoded[name] for name in JOINTS])
    expected_observation = np.array(row['q_measured'])
    expected_observation[0] += .05
    np.testing.assert_allclose(seen[0], expected_observation, atol=1e-12, rtol=0)
    np.testing.assert_array_equal(row['policy_observation_model_rad'], seen[0])
    np.testing.assert_array_equal(row['policy_action_model_rad'], target)
    joint_adapter, _ = pipeline_joint_adapter(plan, precision_mapper=mapper)
    adapter = RealPolicyCalibrationAdapter(joint_adapter, mapper)
    cmd = np.array(row['real_command_preview_rad'])
    assert cmd[0] == adapter.limits[0, 1]
    assert np.all(cmd >= adapter.limits[:, 0]) and np.all(cmd <= adapter.limits[:, 1])
    np.testing.assert_allclose(adapter.real_to_sim(cmd)[1:], target[1:], atol=1e-6, rtol=0)
    elapsed = []
    for _ in range(100):
        start = perf_counter_ns()
        adapter.real_to_sim(row['q_measured'])
        adapter.sim_to_real(target)
        elapsed.append((perf_counter_ns() - start) / 1e6)
    record_property('policy_adapter_io_pair_median_ms', float(np.median(elapsed)))


def test_workspace_controls_save_source_opt_out_and_offer_real_eval_scene(tmp_path):
    from test_pipeline_scripts import qt

    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication, QComboBox, QFileDialog
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings
from robot_learning_workbench.ui.source_settings import SourceSettings

app = QApplication([])
workspace = Path(sys.argv[1])
BackendJob.start = lambda *args, **kwargs: None
engine = QComboBox()
engine.addItem('mujoco')
source = SourceSettings(sys.executable, workspace, engine)
assert source.joint_correction.isChecked()
source.joint_correction.click()
assert source.editor.data()['execution']['device_effective_enabled'] is False
source.editor.text.setPlainText(source.default_script())
assert source.joint_correction.isChecked()
source.set_busy(True)
assert not source.joint_correction.isEnabled()
evaluate = PipelineSettings('real_evaluation', sys.executable, workspace, engine)
scene = str(workspace / 'exports/scene.json')
QFileDialog.getOpenFileName = lambda *args, **kwargs: (scene, '')
evaluate.selectors['scene'].click()
assert evaluate.editor.data()['inputs']['scene'] == scene
''', tmp_path)


def test_offline_policy_uses_b10_without_opening_any_device(tmp_path, pipeline_scene, monkeypatch):
    from types import SimpleNamespace

    from PIL import Image
    from real2sim_builder import capture
    from real2sim_builder.files import write
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot import offline
    from robot_learning_workbench.robot.effective_profile import pipeline_policy_adapter
    from robot_learning_workbench.robot.calibration import mapper_from_metadata

    _, mapping, approve, export = pipeline_scene
    profile = approve(.05, 'Fixture B-10')
    scene_entry = export('offline-eval', profile=profile)
    follower = profile.parent / 'follower.json'
    write(follower, {'role': 'follower', 'calibration_id': 'follower_mapping'}, json_format=True)
    checkpoint = tmp_path / 'policy'
    checkpoint.mkdir()
    write(checkpoint / 'config.json', {}, json_format=True)
    session = tmp_path / 'capture'
    session.mkdir()
    recipe = tmp_path / 'offline.yaml'
    write(recipe, dict(schema_version=1, stage='real_evaluation',
                       inputs={'scene': str(scene_entry), 'policy': str(checkpoint),
                               'device_profile': str(follower), 'capture_session': str(session)},
                       execution={'episodes': 1, 'mode': 'offline'}, output={'directory': 'out'}))
    measured = [.33, -.16, .11, .02, -.14, .3]
    target = np.array([.21, .12, -.23, .04, .05, .1])
    from robot_learning_workbench.robot.calibration import JOINTS
    manifest = {'joint_names': list(JOINTS), 'clock': {}, 'schema': 'fixture',
                'cameras': [{'id': name, 'resolution': [640, 480]} for name in ('side', 'wrist')]}
    images = []
    for camera in ('side', 'wrist'):
        filename = f'{camera}.png'
        Image.new('RGB', (640, 480)).save(session / filename)
        images.append({'camera': camera, 'path': filename, 'timestamp_ns': 1})
    sample = {'q_measured': measured, 'images': images, 'timestamp_ns': 1}
    plan = prepare_recipe(read_recipe(recipe))
    assert plan.resolved_inputs['device_effective_calibration']['source'] == 'scene'
    monkeypatch.setattr(capture, 'load_session', lambda _: (manifest, [sample], []))
    monkeypatch.setattr(offline, 'capture_binding', lambda *_: [])
    monkeypatch.setattr(offline, 'sdk_configuration', lambda *_: SimpleNamespace())
    monkeypatch.setattr(policy, 'policy_inputs', lambda *_: (None, None, None, {'step': 1}, {}))
    monkeypatch.setattr(policy, 'observation_batch', lambda joints, *args, **kwargs: joints)
    seen = []
    def infer(_, pre, post, batch, **kwargs):
        seen.append(batch)
        return target[None]
    monkeypatch.setattr(policy, 'infer', infer)
    offline.run(plan, events=lambda _: None, commands=lambda: ())
    report = read(plan.output_path / 'offline-inspection.json')
    assert not report['hardware_connected'] and not report['policy']['command_sent']
    assert report['policy']['q_measured'] == measured
    adapter, _ = pipeline_policy_adapter(plan, mapper_from_metadata(mapping))
    np.testing.assert_allclose(seen[0], adapter.real_to_sim(measured), atol=1e-12)
    np.testing.assert_allclose(report['policy']['real_command_preview_rad'], adapter.sim_to_real(target))
