from pathlib import Path
from types import SimpleNamespace
import json,yaml
import pytest
from test_precision_calibration import bound
from robot_learning_workbench.recipe import read_recipe,prepare_recipe


def plan(tmp_path,stage,*,mode='offline'):
    profile,_=bound('follower');p=tmp_path/'precision.json';p.write_text(json.dumps(profile))
    device=tmp_path/'device.json';device.write_text(json.dumps({'role':'follower','sdk':{'port':profile['identity']['port'],'id':profile['identity']['id'],'use_degrees':True}}))
    recipe=tmp_path/'recipe.yaml';recipe.write_text(yaml.safe_dump(dict(schema_version=1,stage=stage,inputs={'device_profile':str(device),'calibration_profile':str(p)},execution={'mode':mode},output={'directory':str(tmp_path/'out')})))
    return prepare_recipe(read_recipe(recipe))


def test_precision_offline_runner_rechecks_existing_evidence_not_devices(tmp_path):
    from robot_learning_workbench.robot.offline import run
    p=plan(tmp_path,'precision_calibration');result=run(p,events=lambda _:None,commands=lambda:())
    record=json.loads((p.output_path/'offline-inspection.json').read_text())
    assert result.status=='completed' and record['hardware_connected'] is False
    assert record['physical_verified'] is False and record['joint_reviews']
    assert record['sdk_config_class'].endswith('SO101FollowerConfig')


def test_offline_runner_does_not_activate_live_motion_or_publish_on_cancel(tmp_path):
    from robot_learning_workbench.robot.offline import run
    p=plan(tmp_path,'precision_calibration');events=[]
    result=run(p,events=events.append,commands=lambda:({'kind':'cancel','command_id':'cancel'},))
    assert result.status=='cancelled' and not p.output_path.exists()
    p=SimpleNamespace(effective_settings={'execution':{'mode':'live'}})
    with pytest.raises(ValueError,match='offline inspection'):run(p,events=lambda _:None,commands=lambda:())


def test_actual_policy_to_fake_follower_encoding_uses_safe_mapping(tmp_path):
    import numpy as np
    from test_robot_lifecycle import make
    from robot_learning_workbench.learning.policy import load_policy,predict
    from robot_learning_workbench.robot.control import checked_target
    from robot_learning_workbench.robot.calibration import JOINTS
    import torch
    root=Path(__file__).resolve().parents[2]
    from checkpoint_fixture import official_checkpoint
    model=official_checkpoint(root/'docs/evidence/workbench-expansion/integrated-learning/act-resume/checkpoints/000004')/'pretrained_model'
    policy,pre,post,record=load_policy(model)
    follower,sdk,trace=make(tmp_path);follower.connect()
    try:
        native,_=follower.read();mapper=follower.precision_mapper
        q=mapper.calibrated_to_urdf(native)
        batch={'observation.state':torch.tensor([[q[n]for n in JOINTS]],dtype=torch.float32),**{'observation.images.'+n:torch.zeros(1,3,480,640)for n in ('side','wrist')}}
        requested=predict(policy,pre,post,batch)[0]
        limits=mapper.command_limits({n:e['limits']for n,e in mapper.profile['joints'].items()})
        applied=checked_target(requested,limits=[limits[n]for n in JOINTS],applied_dtype=np.float64)
        encoded,quantized=follower.encode_goal(mapper.urdf_to_calibrated(dict(zip(JOINTS,applied))))
        assert set(encoded)==set(JOINTS)
        follower.activate();follower.send(encoded)
        policy.reset()
    finally:follower.close()
    assert trace.count('send')==1 and not sdk.bus.is_connected


def test_capture_coordinates_require_explicit_model_mapping_and_radians():
    from robot_learning_workbench.robot.offline import capture_binding
    from robot_learning_workbench.robot.calibration import JOINTS
    assert capture_binding({'joint_names':list(JOINTS),'joint_units':['m']*6},None,None)
    assert capture_binding({'joint_names':list(JOINTS),'joint_units':['rad']*6},None,None)


def test_device_profile_identity_mismatch_is_not_approved(tmp_path):
    from robot_learning_workbench.robot.offline import run
    p=plan(tmp_path,'precision_calibration');device=tmp_path/'device.json';data=json.loads(device.read_text());data['sdk']['id']='different';device.write_text(json.dumps(data))
    # Re-prepare actual altered input, rather than merely testing input SHA race.
    p=prepare_recipe(read_recipe(tmp_path/'recipe.yaml'))
    with pytest.raises(ValueError,match='identity'):run(p,events=lambda _:None,commands=lambda:())
    assert not p.output_path.exists()


def test_precision_offline_leader_uses_saved_calibration_filename_identity(tmp_path):
    from robot_learning_workbench.robot.offline import run
    from test_precision_calibration import device_profile_fixture

    profile, _ = bound('leader')
    precision = tmp_path / 'precision.json'
    precision.write_text(json.dumps(profile))
    device_path = Path(device_profile_fixture(tmp_path, 'leader'))
    spec = json.loads(device_path.read_text())
    assert profile['identity']['id'] == spec['sdk']['id'] + '.json'
    assert Path(spec['calibration_path']).name == profile['identity']['id']
    path = tmp_path / 'recipe.yaml'
    output = tmp_path / 'out'
    path.write_text(yaml.safe_dump({
        'schema_version': 1, 'stage': 'precision_calibration',
        'inputs': {'device_profile': str(device_path), 'calibration_profile': str(precision)},
        'execution': {'mode': 'offline'}, 'output': {'directory': str(output)},
    }))

    result = run(prepare_recipe(read_recipe(path)), events=lambda _: None, commands=lambda: ())
    report = json.loads((output / 'offline-inspection.json').read_text())
    assert result.status == 'completed' and report['hardware_connected'] is False
    assert report['sdk_config_class'].endswith('SO101LeaderConfig')
    assert set(report['joint_reviews']) == set(profile['joints'])


def test_follower_scene_observation_survives_port_change_without_relaxing_identity(tmp_path, monkeypatch):
    from copy import deepcopy
    from hashlib import sha256

    from real2sim_builder.export import export_revision
    from robot_learning_workbench.robot import configuration, live
    from scene_contract.package import load_scene
    from test_native_reconstruction_execution import native_project

    _, project, mapping = native_project(tmp_path)
    destination = project.root / 'exports' / 'observation'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    package = load_scene(destination / 'scene.json')
    original = mapping['profile']
    local_port = '/dev/ttyACM90'
    assert original['identity']['port'] != local_port
    local = deepcopy(original)
    local['identity']['port'] = local_port

    calibration_id, mapper = configuration.follower_observation(package, local)
    assert mapper.profile['identity'] == original['identity']
    assert mapper.profile['joints'] == local['joints']
    for identity_change in ('id', 'calibration_sha256', 'motors'):
        incompatible = deepcopy(local)
        if identity_change == 'motors':
            incompatible['identity']['motors']['gripper']['id'] = 8
        else:
            incompatible['identity'][identity_change] = 'a' * 64
        with pytest.raises(ValueError, match='matching Follower'):
            configuration.follower_observation(package, incompatible, calibration_id)

    path = tmp_path / 'precision.json'
    path.write_text(json.dumps(local))
    spec = {'role': 'follower', 'sdk': {'port': local_port}}
    camera_config = {'cameras': {
        name: {'index_or_path': index, 'width': 640, 'height': 480, 'fps': 30}
        for index, name in enumerate(('side', 'wrist'))
    }}
    live_plan = SimpleNamespace(
        scene=package,
        input_documents={'device_profile': spec, 'camera_config': camera_config},
        resolved_inputs={
            'calibration_profile': {'path': str(path), 'files': {path.name: sha256(path.read_bytes()).hexdigest()}},
            'device_observation_calibration': {'value': calibration_id},
        },
    )
    monkeypatch.setattr(live.CameraReader, 'from_config', lambda cfg: cfg)
    monkeypatch.setattr(live, 'create_observer', lambda device, profile: (device, profile))
    (selected, applied), cameras = live.open_inputs(live_plan)
    assert selected['sdk']['port'] == applied['identity']['port'] == local_port
    assert applied['joints'] == mapper.profile['joints']
    assert set(cameras) == {'side', 'wrist'}
    assert mapper.profile['identity'] == original['identity']


def test_offline_command_encoding_does_not_require_historical_serial_endpoint(tmp_path, monkeypatch):
    from lerobot.motors.feetech.feetech import FeetechMotorsBus
    from robot_learning_workbench.robot.offline import _encoding_follower, sdk_configuration
    from test_precision_calibration import device_profile_fixture

    profile, _ = bound('follower')
    spec = json.loads(Path(device_profile_fixture(tmp_path, 'follower')).read_text())
    spec['sdk']['port'] = '/dev/ttyACM90'
    original_identity = profile['identity'].copy()
    assert spec['sdk']['port'] != original_identity['port']

    def unexpected_connection(*_args, **_kwargs):
        pytest.fail('Offline encoding must not connect to a serial endpoint')

    monkeypatch.setattr(FeetechMotorsBus, 'connect', unexpected_connection)

    encoder = _encoding_follower(profile, sdk_configuration(spec), Path(spec['calibration_path']))
    assert encoder.identity == {**original_identity, 'port': spec['sdk']['port']}
    assert profile['identity'] == original_identity
    assert set(encoder.limits) == set(profile['joints'])


@pytest.mark.parametrize('camera_offset_ns', [0, 201_000_000], ids=['recorded-pair', 'stale-pair'])
def test_offline_real_policy_creates_review_only_native_catalog(tmp_path, monkeypatch, camera_offset_ns):
    from types import SimpleNamespace as NS
    import numpy as np
    import pytest
    from PIL import Image
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data.curation import discover_datasets, inspect_dataset
    from robot_learning_workbench.data.lerobot import materialize
    from robot_learning_workbench.data.review import EpisodeReview
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.robot import effective_profile, live, offline
    from real2sim_builder.cameras import rectification_parameters, rectify_rgb
    from robot_learning_workbench.robot.calibration import JOINTS

    captured = tmp_path / 'capture'
    captured.mkdir()
    images = []
    raw_image = np.tile(np.arange(64, dtype=np.uint8) * 4, (48, 1))
    raw_image = np.repeat(raw_image[:, :, None], 3, axis=2)
    grid = rectification_parameters([[38, 0, 31.5], [0, 38, 23.5], [0, 0, 1]], [.25, 0, 0, 0, 0], (64, 48))
    rectified = rectify_rgb(raw_image, grid, cached=True)
    assert not np.array_equal(raw_image, rectified)
    for camera in ('side', 'wrist'):
        Image.fromarray(raw_image).save(captured / f'{camera}.png')
        images.append({'camera': 'real_' + camera, 'path': f'{camera}.png',
                       'timestamp_ns': 100 + (camera_offset_ns if camera == 'wrist' else 0)})
    manifest = {'clock': 'monotonic', 'joint_names': list(JOINTS), 'schema': 'capture',
                'cameras': [{'id': name, 'resolution': [64, 48]} for name in ('side', 'wrist')]}
    sample = {'timestamp_ns': 100, 'q_measured': [0.1] * 6, 'images': images}
    monkeypatch.setattr(recipe, 'verify_prepared_inputs', lambda _: None)
    monkeypatch.setattr(offline, 'capture_reader', lambda: NS(load_session=lambda _: (manifest, [sample], None)))
    monkeypatch.setattr(offline, 'sdk_configuration', lambda _: NS())
    monkeypatch.setattr(offline, 'capture_binding', lambda *args: [])
    monkeypatch.setattr(offline, 'mapper_from_scene', lambda *a, **kw: NS(metadata=lambda: {}))
    monkeypatch.setattr(effective_profile, 'pipeline_policy_adapter', lambda *a: (None, {'enabled': False, 'reason': 'profile_missing'}))
    monkeypatch.setattr(policy, 'policy_inputs', lambda *a: (None, None, None, {'step': 42}, {}))
    monkeypatch.setattr(live, 'policy_camera_grids', lambda _: dict.fromkeys(('side', 'wrist'), grid))
    used_pixels = []
    monkeypatch.setattr(policy, 'observation_batch', lambda q, pixels, **kw: used_pixels.append(pixels) or {})
    monkeypatch.setattr(policy, 'infer', lambda *a, **kw: np.full((1, 6), 0.2))
    output = tmp_path / 'evaluation' / 'offline'
    plan = NS(stage='real_evaluation', output_path=output, scene_identity=None,
              scene=NS(scene={'robot': {'model_sha256': '0'*64, 'joint_order': list(JOINTS)}}),
              effective_settings={'execution': {'mode': 'offline'}},
              input_documents={'device_profile': {'calibration_id': 'mapping'}, 'policy_config': {'type': 'act'}},
              resolved_inputs={'capture_session': {'path': str(captured)}, 'policy': {'path': '/models/act'}})
    if camera_offset_ns:
        with pytest.raises((ValueError, TimeoutError), match='[Ss]kew'):
            offline.run(plan, events=lambda _: None, commands=lambda: ())
        assert not used_pixels
        return
    result = offline.run(plan, events=lambda _: None, commands=lambda: ())
    for pixels in used_pixels[0].values():
        np.testing.assert_array_equal(pixels, rectified)
    np.testing.assert_array_equal(np.asarray(Image.open(captured / 'side.png')), raw_image)
    assert result.completed_episodes == 1
    assert [row['category'] for row in discover_datasets(tmp_path)] == ['real_evaluation']
    inspection = inspect_dataset(output)
    assert inspection['evaluation']['unscored'] == 1
    assert inspection['evaluation']['policy_checkpoint'] == '/models/act'
    review = EpisodeReview(output, inspection['episodes'][0]['selection_id'])
    try:
        frame = review.frame(0)
        assert frame['values']['joint_targets'] == [0.2] * 6
        assert frame['signals']['obs/events/command_sent'] is False
        assert set(frame['rgb']) == {'side', 'wrist'}
    finally:
        review.close()
    with pytest.raises(ValueError, match='Evaluation recordings'):
        materialize(output, tmp_path/'train')
