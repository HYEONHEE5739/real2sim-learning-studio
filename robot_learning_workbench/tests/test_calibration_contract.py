"""Calibration contract contracts and regressions."""

import copy
import hashlib
import json
import math
import numpy as np
import pytest
import yaml

from pathlib import Path
from real2sim_builder.capture import load_session
from real2sim_builder.files import read, write
from real2sim_builder.project import Project
from robot_learning_workbench.data.native import file_sha256
from robot_learning_workbench.robot import calibration as c, capture, control
from robot_learning_workbench.robot.calibration import (
    fingerprint,
    JOINTS,
    load_profile,
    mapper_from_metadata,
    native_from_raw,
    PrecisionMapper,
    review_joint,
    validate_joint,
)
from robot_learning_workbench.robot.control import checked_target, TargetRejected
from robot_learning_workbench.robot.snapshots import SnapshotStore


# Device registration

def test_scene_device_binding_is_owned_and_reloads_without_old_profile_locations(tmp_path):
    from robot_learning_workbench.robot.registration import save_configuration,bind_configuration,bound_configuration
    from robot_learning_workbench.scene_preparation import create_scene
    spec={'schema_version':1,'stage':'capture_session','inputs':{},'execution':{'device_source':'hardware'},'output':{'directory':'new-session'}}
    file=save_configuration(tmp_path,'my SO101',spec);p=create_scene(tmp_path,'new Scene');bind_configuration(p['project'],file,tmp_path)
    assert bound_configuration(p['project'],tmp_path)==file
    file.unlink()
    with pytest.raises(ValueError,match='missing|changed'):bound_configuration(p['project'],tmp_path)

def test_registration_never_reuses_a_different_units_or_geometry_precision_mapping():
    from robot_learning_workbench.robot.registration import mapping_coordinates_equal
    _,mapper=bound('follower');a=mapper.metadata();import copy
    b=copy.deepcopy(a);b['profile']['identity']['port']='/dev/ttyACM8'
    from robot_learning_workbench.robot.calibration import PrecisionMapper
    b=PrecisionMapper(b['profile']).metadata();assert mapping_coordinates_equal(a,b)
    b['profile']['joints']['wrist_flex']['rad_per_count']*=1.01
    with pytest.raises(ValueError,match='coefficients|review'):PrecisionMapper(b['profile'])
    b=copy.deepcopy(a);b['profile']['urdf_sha256']='0'*64;b=PrecisionMapper(b['profile']).metadata();assert not mapping_coordinates_equal(a,b)

def test_new_so101_setup_needs_device_choices_not_handwritten_profiles(tmp_path):
    from robot_learning_workbench.robot.registration import configure_selected
    from real2sim_builder.files import read
    choices={'robot':'so101','leader':{'path':'/dev/ttyACM9','serial':'newleader','vid':6790,'pid':21972},'follower':{'path':'/dev/ttyACM8','serial':'newfollower','vid':6790,'pid':21972},'side':'/dev/v4l/by-id/side','wrist':'/dev/v4l/by-id/wrist'}
    file=configure_selected(tmp_path,'new pair',choices)
    recipe=read(file);assert recipe['stage']=='scene_capture'and 'calibration_profile'not in recipe['inputs']
    assert 'max_command_step_rad'not in recipe['execution']
    spec=read(recipe['inputs']['device_profile']);assert spec['usb_identity']['serial']=='newfollower'
    assert not Path(spec['calibration_path']).parent.exists()

@pytest.mark.parametrize('kind', ['folder', 'file', 'link'])
def test_new_device_name_conflict_preserves_occupied_path(tmp_path, kind):
    from robot_learning_workbench.robot.registration import configure_selected, save_configuration
    root = tmp_path / 'devices' / 'demo'
    root.parent.mkdir()
    if kind == 'folder':
        root.mkdir()
    elif kind == 'file':
        root.write_text('original')
    else:
        root.symlink_to('missing')
    choices = {'robot': 'cameras', 'side': '/fixture/side', 'wrist': '/fixture/wrist'}
    for create in (configure_selected, save_configuration):
        with pytest.raises(ValueError, match='이미 있는 이름입니다') as collision:
            create(tmp_path, 'demo', choices)
        assert str(root) in str(collision.value)
    if kind == 'folder':
        assert not list(root.iterdir())
    elif kind == 'file':
        assert root.read_text() == 'original'
    else:
        assert root.readlink() == Path('missing')


def test_camera_only_setup_does_not_require_robot_or_urdf(tmp_path):
    from robot_learning_workbench.robot.registration import configure_selected
    from real2sim_builder.files import read
    file=configure_selected(tmp_path,'cameras',{'robot':'cameras','side':'/fixture/side','wrist':'/fixture/wrist'})
    data=read(file);assert set(data['inputs'])=={'camera_config'}and data['stage']=='scene_capture'

def test_edit_camera_keeps_same_usb_pair_calibration_and_precision(tmp_path):
    from robot_learning_workbench.robot.registration import configure_selected
    from real2sim_builder.files import read,write
    choices={'robot':'so101','leader':{'path':'/dev/ttyACM9','serial':'sameleader'},'follower':{'path':'/dev/ttyACM8','serial':'samefollower'},'side':'/fixture/side','wrist':'/fixture/wrist'}
    file=configure_selected(tmp_path,'original',choices);data=read(file)
    profile=tmp_path/'verified-profile.json';write(profile,{'source':'verified fixture'});data['inputs'].update(calibration_profile=str(profile),robot_model='/owned/model.urdf');data['stage']='capture_session';write(file,data)
    for key in('device_profile','leader_device_profile'):write(read(data['inputs'][key])['calibration_path'],{'verified_sdk':'fixture'})
    choices['side']='/fixture/new-side';changed=configure_selected(tmp_path,'camera edit',choices,existing=file);new=read(changed)
    assert new['stage']=='capture_session'and new['inputs']['calibration_profile']==str(profile)and new['inputs']['device_profile']==data['inputs']['device_profile']
    assert read(new['inputs']['camera_config'])['cameras']['side']['index_or_path']=='/fixture/new-side'
    choices['follower']['serial']='different-unit';fresh=read(configure_selected(tmp_path,'different hardware',choices,existing=file))
    assert fresh['stage']=='scene_capture'and 'calibration_profile'not in fresh['inputs']
    assert not Path(read(fresh['inputs']['device_profile'])['calibration_path']).exists()

def _owned_camera_pair(workspace, name='so-101-device'):
    from real2sim_builder.files import read, write
    from robot_learning_workbench.robot.registration import configure_selected

    choices = {'robot': 'so101', 'leader': {'path': '/dev/ttyACM9', 'serial': 'leader'},
               'follower': {'path': '/dev/ttyACM8', 'serial': 'follower'},
               'side': '/fixture/side', 'wrist': '/fixture/wrist'}
    path = configure_selected(workspace, name, choices)
    inputs = read(path)['inputs']
    for key in ('device_profile', 'leader_device_profile'):
        write(read(inputs[key])['calibration_path'], {})
    return path, choices

def test_apply_existing_and_new_project_reuse_only_valid_configuration(tmp_path):
    from real2sim_builder.files import read
    from robot_learning_workbench.ui.session_operations import execute

    default, _ = _owned_camera_pair(tmp_path)
    other, _ = _owned_camera_pair(tmp_path, 'other-device')
    args = {'directory': str(tmp_path/'scenes'), 'name': 'First'}
    first = execute('session_new_project', dict(args, configuration=str(default)))
    assert first['configuration_path'] == str(default)
    before = {p: p.read_bytes() for p in other.parent.rglob('*') if p.is_file()}
    applied = execute('session_device_apply', dict(workspace=str(tmp_path), configuration=str(other),
                                                   project=first['project']))
    assert applied['path'] == str(other)
    assert {p: p.read_bytes() for p in other.parent.rglob('*') if p.is_file()} == before
    second = execute('session_new_project', {'directory': str(tmp_path/'scenes'), 'name': 'Second'})
    assert second['configuration_path'] == str(other)
    missing = Path(read(read(other)['inputs']['device_profile'])['calibration_path'])
    missing.unlink()
    with pytest.raises(ValueError, match='calibration.*json'):
        execute('session_device_apply', dict(workspace=str(tmp_path), configuration=str(other)))
    third = execute('session_new_project', {'directory': str(tmp_path/'scenes'), 'name': 'Third'})
    assert third['configuration_path'] is None
    with pytest.raises(ValueError, match='calibration.*json'):
        execute('session_new_project', dict(args, name='Invalid', configuration=str(other)))
    assert not (tmp_path/'scenes/invalid').exists()

def test_named_copy_reuses_device_and_leaves_old_video_profile_in_place(tmp_path):
    from real2sim_builder.files import read, write
    from robot_learning_workbench.robot.registration import configure_selected
    from robot_learning_workbench.ui.session_operations import execute
    from dataclasses import asdict
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    saved, choices = _owned_camera_pair(tmp_path)
    b10 = saved.parent/'real_sim_calibration.json'
    write(b10, {'schema':'so101.device-effective-calibration/1', 'device_id':saved.parent.name,
                'profile_name':'B-10', 'mapping_identity':'mapping', 'gravity_identity':'gravity',
                'profile':asdict(EffectiveJointCalibration(offset_rad=(.01,0,0,0,0)))})
    original = saved.read_bytes(), b10.read_bytes()
    choices['side'] = '/fixture/updated-side'
    assert configure_selected(tmp_path, saved.parent.name, choices, existing=saved) == saved
    assert (saved.read_bytes(), b10.read_bytes()) == original
    assert read(read(saved)['inputs']['camera_config'])['cameras']['side']['index_or_path'] == choices['side']
    clone = configure_selected(tmp_path, 'new-name', choices, existing=saved)
    assert execute('session_device_apply', dict(workspace=str(tmp_path), configuration=str(clone)))['path'] == str(clone)
    assert read(clone)['inputs']['device_profile'] == read(saved)['inputs']['device_profile']
    assert not (clone.parent/b10.name).exists()
    assert b10.read_bytes() == original[1]


# Experiment evidence

def test_policy_round_trip_on_synthetic_poses(record_property):
    from dataclasses import asdict
    from scene_contract.effective_calibration import SCHEMA, _gravity_identity, _mapping_identity
    from robot_learning_workbench.robot.effective_profile import DeviceJointAdapter, RealPolicyCalibrationAdapter

    _, mapper = bound('follower')
    mapping = mapper.metadata()
    fit = c.EffectiveJointCalibration(offset_rad=(.03,-.02,.01,.01,-.02), sag_rad_per_nm=(0.,-.01,0.,0.,0.))
    profile = dict(schema=SCHEMA, device_id='fixture', profile_name='Synthetic', profile=asdict(fit),
                   mapping_identity=_mapping_identity(mapping), gravity_identity=_gravity_identity(c.GravityTorques(CURRENT)))
    adapter = RealPolicyCalibrationAdapter(DeviceJointAdapter(profile, CURRENT, np.eye(4), mapping), mapper)
    measured = np.linspace(adapter.limits[:,0]-.01, adapter.limits[:,1]+.01, 30)
    bounded = measured.clip(*adapter.limits.T)
    recovered = np.array([adapter.sim_to_real(adapter.real_to_sim(q)) for q in measured])
    error = float(np.max(np.abs(recovered - bounded)))
    assert error < 1e-5
    np.testing.assert_allclose(adapter.sim_to_real(np.full(6, 10.)), adapter.limits[:, 1])
    assert mapper.metadata() == mapping
    record_property('p2_round_trip_max_rad', error)
    record_property('p2_poses_tested', len(measured))
    record_property('p2_poses_clamped', int(np.any(bounded != measured, axis=1).sum()))


# Position saturation

UPPER=1.7453264625997165

def bounds():
    b=np.tile([-3.,3.],(6,1));b[3]=[-UPPER,UPPER];return b

@pytest.mark.parametrize('dtype',[np.float32,np.float64])
def test_interior_command_is_unchanged_in_native_dtype(dtype):
    raw=np.array([.1,-.2,.3,-.4,.5,.6],dtype=dtype);copy=raw.copy()
    np.testing.assert_array_equal(checked_target(raw,limits=bounds(),applied_dtype=dtype),copy)
    np.testing.assert_array_equal(raw,copy)

@pytest.mark.parametrize('sign',[-1,1])
def test_limit_saturation_is_inward_representable_and_idempotent(sign):
    raw=np.zeros(6);raw[3]=sign*100.;info={}
    q=checked_target(raw,limits=bounds(),applied_dtype=np.float32,diagnostics=info)
    assert q[3]==sign*1.7453263998031616 and np.all(q>=bounds()[:,0]) and np.all(q<=bounds()[:,1])
    assert info['saturation_mask'][3] and info['saturated_joints']==['wrist_flex']
    np.testing.assert_array_equal(checked_target(q,limits=bounds(),applied_dtype=np.float32),q)
    assert raw[3]==sign*100.

def test_rounding_overshoot_is_saturated_not_accepted_or_rejected():
    raw=np.zeros(6);raw[3]=UPPER
    q=checked_target(raw,limits=bounds(),applied_dtype=np.float32)
    assert q[3]==1.7453263998031616
    np.testing.assert_array_equal(checked_target(raw,limits=bounds(),applied_dtype=np.float64),raw)

@pytest.mark.parametrize('bad',[np.full(6,np.nan),np.full(6,np.inf),np.zeros(5),np.array(['1']*6),np.ones(6,dtype=complex)])
def test_invalid_input_cannot_be_repaired_by_saturation(bad):
    with pytest.raises(TargetRejected):checked_target(bad,limits=bounds(),applied_dtype=np.float32)

@pytest.mark.parametrize('kwargs',[{'units':'degree'},{'joint_order':JOINTS[::-1]}])
def test_units_and_mapping_remain_explicit_errors(kwargs):
    with pytest.raises(TargetRejected):checked_target(np.zeros(6),limits=bounds(),applied_dtype=np.float32,**kwargs)

def test_no_representable_value_is_rejected():
    b=bounds();b[0]=[1.+1e-10,1.+2e-10]
    with pytest.raises(TargetRejected):checked_target(np.zeros(6),limits=b,applied_dtype=np.float32)

def test_huge_finite_request_is_bounded_before_native_cast():
    q=checked_target(np.full(6,1e300),limits=bounds(),applied_dtype=np.float32)
    assert np.isfinite(q).all() and np.all(q<=bounds()[:,1])

@pytest.fixture
def requested_targets(tmp_path):
    from robot_learning_workbench.data.native import NativeRun, load_catalog
    from test_native_dataset import dataset_append_execution

    contract = dict(joint_order=list(JOINTS), units='m_rad_s', observation_phase='pre_step',
                    task_phase='post_step', pose_frame='robot_base', fps=30)
    execution = dict(dataset_append_execution(), recording=contract, urdf_sha256='a'*64,
                     scene_identity=dict(scene_id='test', revision='r1', manifest_sha256='b'*64))
    with NativeRun(tmp_path/'requested', execution):
        pass
    return load_catalog(tmp_path/'requested')


def test_applied_role_contract_is_distinct_from_requested(requested_targets):
    from robot_learning_workbench.data.lerobot import control_contract
    from dataclasses import replace
    old=requested_targets
    recording={**old.execution['recording'],'position_target_policy':'saturation_inward_v1','joint_targets_role':'applied'}
    new=replace(old,execution={**old.execution,'recording':recording})
    contract=control_contract(new)
    assert contract['command_processing']=={'position_target_policy':'saturation_inward_v1','training_target':'applied'}
    assert 'command_processing' not in control_contract(old)

def test_curation_names_requested_and_delta_as_command_radians():
    from robot_learning_workbench.data.curation import _field_semantics
    from types import SimpleNamespace
    catalog=SimpleNamespace(execution={'recording':{'units':'m_rad_s','joint_order':list(JOINTS)}},metadata={},episodes=[])
    for name in ['commands/requested_joint_rad','commands/saturation_delta_rad']:
        info=_field_semantics(catalog,name)
        assert info['unit']=='rad' and info['phase']=='command_for_step_t' and info['joint_order']==list(JOINTS)

def test_resume_cannot_reinterpret_requested_as_applied(tmp_path, requested_targets):
    from robot_learning_workbench.data.native import resume_to,DataError
    old=requested_targets.root
    execution=requested_targets.execution
    changed={**execution,'recording':{**execution['recording'],'position_target_policy':'saturation_inward_v1','joint_targets_role':'applied'}}
    with pytest.raises(DataError) as error:resume_to(old,tmp_path/'changed',changed)
    assert error.value.code=='RESUME_INCOMPATIBLE' and not (tmp_path/'changed').exists()


# Precision calibration

ROOT=Path(__file__).resolve().parents[2]

B03=ROOT/'docs/evidence/b03'

OLD=ROOT/'docs/evidence/b01/runspace/soarm101_lab/outputs/b01_historical_models/3b676464eb11410752707021f9d07b988439b46e37d5605cdbfe9508de14e5dd.urdf'

REFERENCE=ROOT/'docs/evidence/b01/runspace/soarm101_lab'

CURRENT=REFERENCE/'outputs/real2sim/environments/scene2_builder/v8/assets/SO101/urdf/so101_isaaclab.urdf'

def _sdk_bytes(role):
    # Deterministic, asymmetric, in-memory motor settings. The two arms have
    # different registers even when both use the same zero-based coordinate.
    table = {n: dict(id=i, drive_mode=0, homing_offset=i if role == 'leader' else -i,
                     range_min=1790 if n == 'gripper' else 600+i,
                     range_max=3220 if n == 'gripper' else 3490-i)
             for i, n in enumerate(JOINTS, 1)}
    if role == 'leader':
        table['wrist_roll'].update(range_min=100, range_max=3950)
        table['gripper'].update(range_min=1800, range_max=3000)
    return json.dumps(table, sort_keys=True).encode()


def device_profile_fixture(directory, role, *, port=None):
    calibration = directory/(role+'-sdk-calibration')/(role+'.json')
    calibration.parent.mkdir(exist_ok=True)
    calibration.write_bytes(_sdk_bytes(role))
    record = dict(role=role, calibration_path=str(calibration),
                  sdk=dict(port=str(port or '/memory/'+role), id=role,
                           use_degrees=True, calibration_dir=str(calibration.parent)))
    path = directory/(role+'-device.json')
    write(path, record)
    return str(path)


def fake_device_inputs(directory, role):
    """Return a device and Precision profile bound to the same test-local port."""
    port = (directory / f'{role}-mock-port').resolve()
    device_path = device_profile_fixture(directory, role, port=port)
    profile = bound(role)[0]
    profile['identity']['port'] = str(port)
    profile_path = directory / f'{role}-precision.json'
    write(profile_path, profile)
    return device_path, str(profile_path)


def bound(role):
    """Six synthetic encoder zeros, bound to the two static URDF fixtures."""
    from scene_contract.so101 import RAW_SWEEP
    raw = _sdk_bytes(role)
    digest = hashlib.sha256(raw).hexdigest()
    motors = {name:dict(id=i, model='sts3215') for i,name in enumerate(JOINTS, 1)}
    identity = dict(role=role, port='/memory/'+role, calibration_sha256=digest,
                    id='leader.json' if role == 'leader' else role, motors=motors)
    saved = dict(schema=c.SCHEMA, procedure=RAW_SWEEP, id='fixture_'+role, role=role, identity=identity,
                 urdf_sha256=file_sha256(OLD), joints={}, physical_verified=False)
    records = json.loads(raw)
    for name, entry in c.joint_specs(OLD).items():
        ref = dict(joint=name, raw=2047, angle_rad=0., split='train', reference_kind='encoder_zero',
                   calibration_hash=digest, reference_id='fixture_'+name, evidence='manual')
        motor = dict(calibration_hash=digest, calibration=records[name], resolution=4096, apply_drive_mode=True,
                     mode='RANGE_0_100' if name=='gripper' else 'DEGREES')
        saved['joints'][name] = review_joint(c.fit_joint([ref], motor, name, entry['limits'], 'encoder_zero'))
    effective = c.profile_for_model(saved, file_sha256(CURRENT), source_model=OLD.read_bytes(), execution_model=CURRENT.read_bytes())
    return saved, c.PrecisionMapper(effective)


@pytest.mark.parametrize('role',['leader','follower'])
def test_sixty_samples_and_mapping_identity_exact(role):
    saved,mapper=bound(role)
    before=copy.deepcopy(saved)
    limits=mapper.command_limits({n:e['limits'] for n,e in mapper.profile['joints'].items()})
    for fraction in (.05,.25,.5,.75,.95):
        q={n:low+(high-low)*fraction for n,(low, high) in limits.items()}
        native=mapper.urdf_to_calibrated(q)
        measured=mapper.calibrated_to_urdf(native)
        assert list(measured)==list(c.JOINTS)
        for name in JOINTS:
            expected = round(2047 + q[name]*4095/math.tau)
            assert measured[name] == pytest.approx((expected-2047)*math.tau/4095, abs=1e-12)
            assert c.raw_from_native(native[name],mapper.profile['joints'][name]['motor']) == pytest.approx(expected)
    assert saved==before
    assert mapper_from_metadata(mapper.metadata()).metadata() == bound(role)[1].metadata()


@pytest.mark.parametrize('mode',['DEGREES','RANGE_0_100'])
@pytest.mark.parametrize('drive',[0,1])
def test_raw_native_homing_not_applied_twice(mode,drive):
    spec={'calibration':{'range_min':200,'range_max':3800,'drive_mode':drive,'homing_offset':1133},'resolution':4096,'mode':mode,'apply_drive_mode':True}
    for raw in (200,2050,3800):
        native=c.native_from_raw(raw,spec)
        assert c.raw_from_native(native,spec)==pytest.approx(raw,abs=1e-12)
        if mode=='DEGREES': assert native==(raw-2000)*360/4095

def test_half_turn_branch_and_invalid_normalization():
    with pytest.raises(ValueError,match='half-turn'):c.unwrap(2048,0,4096)
    with pytest.raises(ValueError):c.native_from_raw(1,{'calibration':{'range_min':0,'range_max':100},'resolution':4096,'mode':'UNKNOWN','apply_drive_mode':False})

@pytest.mark.parametrize('role',['leader','follower'])
def test_observation_outside_limits_is_retained_but_command_rejected(role):
    _,mapper=bound(role); native=mapper.urdf_to_calibrated({n:sum(v)/2 for n,v in mapper.command_limits({n:e['limits'] for n,e in mapper.profile['joints'].items()}).items()})
    entry=mapper.profile['joints']['shoulder_pan']; raw={n:round(c.raw_from_native(native[n],e['motor'])) for n,e in mapper.profile['joints'].items()}
    raw['shoulder_pan']=round(entry['anchor_raw']+(entry['limits'][1]+.01-entry['reference_angle_rad'])/entry['rad_per_count'])
    native['shoulder_pan']=c.native_from_raw(raw['shoulder_pan'],entry['motor'])
    observed=mapper.calibrated_to_observation(native,raw=raw)
    assert observed['shoulder_pan']>entry['limits'][1]
    assert mapper.raw_to_observation(raw) == pytest.approx(observed)
    with pytest.raises(ValueError):mapper.urdf_to_raw(observed)
    with pytest.raises(ValueError):mapper.urdf_to_calibrated(observed)
    with pytest.raises(ValueError,match='mismatch'):mapper.calibrated_to_observation({**native,'shoulder_pan':native['shoulder_pan']+1},raw=raw)

@pytest.fixture(params=[1, -1], ids=['upper-limit', 'lower-limit'])
def wrist_roll_reference_branch(request):
    direction = request.param
    name = 'wrist_roll'
    period = 4096
    radians_per_count = math.tau / period
    anchor_raw = 2048 - 340 * direction
    anchor_angle = math.radians(-30 * direction)
    limits = [-math.radians(160), math.radians(160)]
    motor = {
        'resolution': period, 'mode': 'DEGREES', 'apply_drive_mode': True,
        'calibration_hash': 'wrist-roll-fixture',
        'calibration': {'range_min': 0, 'range_max': period - 1},
    }
    references = [
        {
            'joint': name, 'split': 'train', 'raw': anchor_raw + offset,
            'angle_rad': anchor_angle + offset * radians_per_count,
            'calibration_hash': motor['calibration_hash'],
        }
        for offset in (0, 1000)
    ]
    reviewed = c.review_joint(c.fit_joint(references, motor, name, limits))
    return direction, c.PrecisionMapper({'schema': c.SCHEMA, 'joints': {name: reviewed}})

@pytest.mark.parametrize('include_raw', [True, False], ids=['raw-and-native', 'native-only'])
def test_wrist_roll_overtravel_keeps_the_correct_limit_side(wrist_roll_reference_branch, include_raw):
    from robot_learning_workbench.robot.control import checked_target

    direction, mapper = wrist_roll_reference_branch
    name = 'wrist_roll'
    entry = mapper.profile['joints'][name]
    target_angle = math.radians(161 * direction)
    position = round(entry['anchor_raw'] + (target_angle - entry['reference_angle_rad']) / entry['rad_per_count'])
    raw = {**dict.fromkeys(c.JOINTS, 0), name: position}
    native = {**dict.fromkeys(c.JOINTS, 0.), name: c.native_from_raw(position, entry['motor'])}

    observed = mapper.calibrated_to_observation(native, raw=raw if include_raw else None)

    assert observed[name] == pytest.approx(target_angle, abs=abs(entry['rad_per_count']) / 2)
    bounds = mapper.command_limits({joint: entry['limits'] for joint in c.JOINTS})
    encoded = checked_target(
        [observed[joint] for joint in c.JOINTS], limits=[bounds[joint] for joint in c.JOINTS],
        applied_dtype=np.float64)
    assert encoded[c.JOINTS.index(name)] == bounds[name][int(direction > 0)]
    with pytest.raises(ValueError, match='command outside URDF limits'):
        mapper.urdf_to_calibrated(observed)

def test_wrist_roll_rejects_near_half_turn_from_urdf_midpoint(wrist_roll_reference_branch):
    _, mapper = wrist_roll_reference_branch
    name = 'wrist_roll'
    entry = mapper.profile['joints'][name]
    period = entry['motor']['resolution']
    midpoint = sum(c.joint_raw_limits(entry)) / 2
    position = round(midpoint + period / 2) % period
    raw = {**dict.fromkeys(c.JOINTS, 0), name: position}
    native = {**dict.fromkeys(c.JOINTS, 0.), name: c.native_from_raw(position, entry['motor'])}

    with pytest.raises(ValueError, match='half-turn'):
        mapper.calibrated_to_observation(native, raw=raw)

@pytest.mark.parametrize('bad',['schema','joint_order','profile','hash'])
def test_tampered_mapping_is_never_defaulted(bad):
    _,m=bound('follower'); meta=m.metadata()
    if bad=='schema':meta['schema']='future/2'
    elif bad=='joint_order':meta['joint_order'].reverse();meta['sha256']=c.fingerprint({k:v for k,v in meta.items() if k!='sha256'})
    elif bad=='profile':meta['profile']['joints']['gripper']['rad_per_count']+=.1;meta['sha256']=c.fingerprint({k:v for k,v in meta.items() if k!='sha256'})
    else:meta['sha256']='0'*64
    with pytest.raises(ValueError):c.mapper_from_metadata(meta)

@pytest.mark.parametrize('bad',['missing','hash','axis','limits'])
def test_model_binding_needs_full_correct_evidence(bad):
    saved,_=bound('follower');old=OLD.read_bytes();new=CURRENT.read_bytes();h=hashlib.sha256(new).hexdigest()
    if bad=='missing':old=None
    if bad=='hash':h='0'*64
    if bad=='axis':new=new.replace(b'axis xyz="0 0 1"',b'axis xyz="0 1 0"',1);h=hashlib.sha256(new).hexdigest()
    if bad=='limits':saved['joints']['gripper']['limits'][0]-=.1
    with pytest.raises(ValueError):c.profile_for_model(saved,h,source_model=old,execution_model=new)

@pytest.mark.parametrize('bad',[math.nan,math.inf,True,'1'])
def test_external_joint_packets_reject_non_numeric_values(bad):
    _,mapper=bound('follower');q=dict.fromkeys(c.JOINTS,0.);q['elbow_flex']=bad
    with pytest.raises(ValueError):mapper.calibrated_to_observation(q)
    with pytest.raises(ValueError):mapper.urdf_to_calibrated(q)

def test_profile_load_identity_and_no_implicit_active_pointer(tmp_path):
    saved,_=bound('follower');path=tmp_path/'profile.json';path.write_text(json.dumps(saved))
    loaded=c.load_profile(path,expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),role='follower',identity=saved['identity'])
    assert loaded==saved
    with pytest.raises(ValueError):c.load_profile(path,role='leader')
    with pytest.raises(ValueError):c.load_profile(path,expected_sha256='0'*64)
    with pytest.raises(ValueError):c.load_profile(path,identity={**saved['identity'],'port':'other'})
    path.write_text('{"schema":1,"schema":2}')
    with pytest.raises(ValueError):c.load_profile(path)

def test_scene_encoder_binding_uses_registered_evidence_and_rejects_baked(tmp_path):
    from dataclasses import asdict
    from scene_contract.package import load_scene,FileEntry
    saved,m=bound('follower')
    for name,raw in [('old.urdf',OLD.read_bytes()),('current.urdf',CURRENT.read_bytes()),('follower.json',json.dumps(m.metadata()).encode())]:(tmp_path/name).write_bytes(raw)
    record={'kind':'encoder_mapping','target':'robot','algorithm_id':'so101_precision_v1','joint_order':list(c.JOINTS),
      'source_model_sha256':saved['urdf_sha256'],'execution_model_sha256':m.profile['urdf_sha256'],'parameters_file':'follower.json',
      'application':{'mode':'runtime','phase':'device_observation','input_space':'follower_homed_count','output_space':'model_rad','order_index':0},
      'validation':{'physical_verified':False},'evidence_ids':[]}
    scene={'schema_version':1,'scene_id':'ro_fixture','revision':'test','units':{'length':'m','angle':'rad','time':'s','mass':'kg'},
      'frames':{'world':{'parent':None,'state':'reference','T_parent_from_frame':np.eye(4).tolist()}},'objects':{},'robot':{'frame_id':'world','joint_order':list(c.JOINTS)},
      'cameras':{},'supports':{},'engines':{},'validation':{},'calibration':'calibration.json','manifest':'manifest.json'}
    (tmp_path/'scene.json').write_text(json.dumps(scene));(tmp_path/'calibration.json').write_text(json.dumps({'schema_version':1,'records':{'encoder':record},'evidence':{}}))
    entries=[asdict(FileEntry(p.name,p.stat().st_size,hashlib.sha256(p.read_bytes()).hexdigest())) for p in sorted(tmp_path.iterdir())]
    (tmp_path/'manifest.json').write_text(json.dumps({'schema_version':1,'files':entries}))
    package=load_scene(tmp_path/'scene.json')
    new=c.mapper_from_scene(package,'encoder',role='follower',phase='device_observation')
    assert new.metadata()==m.metadata()
    with pytest.raises(ValueError):c.mapper_from_scene(package,'encoder',role='leader',phase='device_observation')
    with pytest.raises(ValueError):c.mapper_from_scene(package,'encoder',role='follower',phase='device_command')
    (tmp_path/'current.urdf').write_bytes(b'changed')
    with pytest.raises(ValueError):c.mapper_from_scene(package,'encoder',role='follower',phase='device_observation')

@pytest.mark.parametrize('slope_sign',[1,-1])
def test_fit_review_validation_are_separate_and_coefficients_checked(slope_sign):
    _,m=bound('follower');spec=m.profile['joints']['shoulder_pan']['motor']
    refs=[{'joint':'shoulder_pan','raw':raw,'angle_rad':math.radians(angle*slope_sign),'split':split,'calibration_hash':spec['calibration_hash']} for raw,angle,split in [(1500,0,'train'),(2500,90,'train'),(2000,45,'validation')]]
    fitted=c.fit_joint(refs,spec,'shoulder_pan',[-2,2]);assert fitted['status']=='CANDIDATE_NEEDS_VALIDATION'
    reviewed=c.review_joint(fitted);assert reviewed['status']=='REVIEWED_MANUAL' and not reviewed['physical_verified']
    validated=c.validate_joint(fitted);assert validated['status']=='VALIDATED_MANUAL'
    assert not validated['physical_verified']
    one=c.fit_joint(refs[:1],spec,'shoulder_pan',[-2,2]);assert one['status']=='OFFSET_ONLY_NEEDS_MORE_DATA'
    assert c.validate_joint(one)['status']=='NEEDS_MORE_DATA'
    meta=dict(schema=c.SCHEMA, joints={'shoulder_pan':reviewed})
    c.PrecisionMapper(meta)
    meta=copy.deepcopy(meta);meta['joints']['shoulder_pan']['anchor_raw']+=1
    with pytest.raises(ValueError):c.PrecisionMapper(meta)

def test_profile_load_preserves_original_without_editor_write_entrypoint(tmp_path):
    from importlib.util import find_spec
    from robot_learning_workbench.recipe import STAGE_SPECS
    assert find_spec('robot_learning_workbench.robot.precision') is None
    assert not hasattr(c, 'review_revision') and 'precision_session' not in STAGE_SPECS
    profile = tmp_path/'profile.json'
    write(profile, bound('follower')[0])
    original = profile.read_bytes()
    c.load_profile(profile, expected_sha256=hashlib.sha256(original).hexdigest())
    assert original == profile.read_bytes() and list(tmp_path.iterdir()) == [profile]


# Precision capture contract

class CalculationDevice:
    """Only identity and motor arithmetic are available to this offline test."""

    def __init__(self, directory):
        self.calibration_path = directory / 'synthetic-sdk.json'
        self.calibration_path.write_text('{"synthetic":true}\n')
        self.identity = {
            'role': 'follower', 'id': 'synthetic_follower',
            'port': str(directory / 'unused-serial'),
            'calibration_sha256': file_sha256(self.calibration_path),
            'motors': {n: {'id': i, 'model': 'synthetic'} for i, n in enumerate(JOINTS, 1)},
        }

    def unchanged(self):
        return file_sha256(self.calibration_path) == self.identity['calibration_sha256']

    def motor_spec(self, joint):
        return {
            'resolution': 4096, 'mode': 'DEGREES', 'apply_drive_mode': False,
            'calibration_hash': self.identity['calibration_sha256'],
            'calibration': {'range_min': 200, 'range_max': 3800, 'drive_mode': 0, 'homing_offset': 0},
        }

    def connect(self):
        raise AssertionError('Offline calculation must never connect a device')

    def release_for_calibration(self, **kwargs):
        raise AssertionError('Offline calculation must never change Torque')

    def sample(self, *args, **kwargs):
        raise AssertionError('References must be synthetic, not acquired from a device')

def saved_precision(tmp_path, status='CALIBRATED_MANUAL'):
    workspace = tmp_path / 'workspace'
    directory = workspace / 'devices' / 'synthetic'
    directory.mkdir(parents=True)
    model = directory / 'robot.urdf'
    links = '<link name="base"/>' + ''.join(f'<link name="link_{i}"/>' for i in range(6))
    joints = ''.join(
        f'<joint name="{name}" type="revolute"><parent link="{parent}"/>'
        f'<child link="link_{i}"/><origin xyz="0 0 0.1" rpy="0 0 0"/>'
        '<axis xyz="0 0 1"/><limit lower="-2" upper="2" effort="1" velocity="1"/></joint>'
        for i, (name, parent) in enumerate(zip(JOINTS, ['base', *[f'link_{j}' for j in range(5)]]))
    )
    model.write_text('<robot name="synthetic">' + links + joints + '</robot>')
    configuration = directory / 'capture.yaml'
    configuration.write_text(yaml.safe_dump({'schema_version': 1, 'stage': 'scene_capture', 'inputs': {'robot_model': str(model)}}))
    device = CalculationDevice(directory)
    inputs = {p: p.read_bytes() for p in (model, configuration, device.calibration_path)}
    references = [
        {'joint': 'shoulder_pan', 'raw': raw, 'angle_rad': angle, 'split': split,
         'calibration_hash': device.identity['calibration_sha256']}
        for raw, angle, split in ((1500, 0., 'train'), (2500, math.pi / 2, 'train'))
    ]
    if status == 'VALIDATED_MANUAL':
        references.append({**references[0], 'raw': 2000, 'angle_rad': math.pi / 4, 'split': 'validation'})
    # Historical files are read-only compatibility fixtures, not a live editor session.
    candidate = dict(c.fit_joint(references, device.motor_spec('shoulder_pan'), 'shoulder_pan', [-2.,2.]),
                     status='CALIBRATED_MANUAL')
    assert candidate['status'] == 'CALIBRATED_MANUAL' and candidate['physical_verified'] is False
    if status == 'REVIEWED_MANUAL':
        candidate = review_joint(candidate)
    elif status == 'VALIDATED_MANUAL':
        candidate = validate_joint(candidate)
    path = workspace / 'calibration' / 'manual.json'
    write(path, dict(schema=c.SCHEMA, id='historical', role='follower', identity=device.identity,
                     urdf_sha256=file_sha256(model), physical_verified=False,
                     joints={'shoulder_pan':candidate}), json_format=True)
    profile = load_profile(path, expected_sha256=file_sha256(path), role='follower', identity=device.identity)
    assert profile['physical_verified'] is False
    assert profile['joints']['shoulder_pan']['status'] == status
    assert profile['joints']['shoulder_pan']['physical_verified'] is False
    mapping = PrecisionMapper(profile).metadata()
    assert mapper_from_metadata(mapping).metadata() == mapping
    assert mapping['physical_verified'] is False
    assert mapping['legacy_joints'] == list(JOINTS[1:])
    assert all(p.read_bytes() == raw for p, raw in inputs.items())
    return workspace, model, path, mapping

def write_observation(tmp_path, kind, workspace, model, mapping):
    image = np.repeat(((np.indices((480, 640)).sum(0) % 2) * 255).astype(np.uint8)[:, :, None], 3, axis=2)
    expected_q = [math.pi / 4, 0., 0., 0., 0., 0.]
    if kind == 'capture':
        destination = tmp_path / 'capture'
        capture.save_session(
            destination, model=model, mapping=mapping,
            samples=[{'id': 'sample_1', 'timestamp_ns': 1_000_000_000, 'q_measured': expected_q, 'command_applied': False}],
            images=[{'side': image, 'wrist': image.copy()}], metadata={'device_source': 'synthetic'},
        )
        return destination
    stability = capture.Stability()
    history = []
    for timestamp in range(300_000_000, 1_000_000_001, 100_000_000):
        stability.add(timestamp, expected_q)
        history.append({'timestamp_ns': timestamp, 'q_measured': expected_q.copy()})
    packet = lambda timestamp: {'monotonic_ns': timestamp, 'unix_ns': timestamp + 1_000_000_000}
    state = {
        'joint_names': list(JOINTS), 'sim_joint_mapping': mapping,
        'physical_q_measured': expected_q, 'measured_samples': history,
        'real_stability': stability.assess(), 'precision_observation_only': True, 'sent_target': None,
        'hardware': {'follower': {'identity': mapping['profile']['identity']}}, 'device_source': 'synthetic',
        'timestamps': {'follower': {'start': packet(999_000_000), 'end': packet(1_000_000_000)},
                       'real_cameras': {'real_' + n: {'read_start': packet(973_000_000), 'read_end': packet(975_000_000), 'sequence': 1}
                                        for n in ('side', 'wrist')}},
    }
    project = Project.create(workspace / 'scenes', 'Precision contract')
    store = SnapshotStore(project, session_id='synthetic_session', model=model, mapping=mapping)
    pending = store.prepare('snapshot_1', state, {'real_side': image, 'real_wrist': image.copy()}, now_ns=1_010_000_000)
    return Path(pending['staging'])

@pytest.mark.parametrize('kind', ['capture', 'snapshot'])
@pytest.mark.parametrize('status', ['CALIBRATED_MANUAL', 'REVIEWED_MANUAL', 'VALIDATED_MANUAL'])
def test_precision_calculate_save_metadata_reaches_capture_reader(tmp_path, kind, status):
    workspace, model, profile_path, mapping = saved_precision(tmp_path, status)
    originals = {p: p.read_bytes() for p in (model, profile_path)}
    original_mapping = copy.deepcopy(mapping)
    destination = write_observation(tmp_path, kind, workspace, model, mapping)
    manifest, samples, events = load_session(destination)
    assert manifest['joint_mapping'] == original_mapping == mapping
    assert manifest['source_robot_sha256'] == file_sha256(model)
    assert manifest['joint_names'] == list(JOINTS) and manifest['joint_units'] == ['rad'] * 6
    assert manifest['robot']['mapping_verified'] is False
    assert manifest['joint_mapping']['physical_verified'] is False
    assert samples[0]['q_measured'] == pytest.approx([math.pi / 4, 0., 0., 0., 0., 0.])
    assert events == [] and {image['camera'] for image in samples[0]['images']} == {'side', 'wrist'}
    if kind == 'snapshot':
        assert manifest['physical_verified'] is False
        metadata_path = destination / samples[0]['metadata_path']
        measured = read(metadata_path.parent / 'state.json')
        assert measured['q_command'] is None and measured['mapping_sha256'] == mapping['sha256']
        assert measured['model_sha256'] == file_sha256(model)
    assert all(p.read_bytes() == raw for p, raw in originals.items())

@pytest.mark.parametrize('kind', ['capture', 'snapshot'])
@pytest.mark.parametrize('bad', ['mapping_hash', 'model_hash', 'urdf', 'coefficient', 'boolean_coefficient', 'order', 'units', 'physical_verified', 'joint_physical_verified', 'mapping_verified', 'unknown_status'])
def test_precision_capture_reader_keeps_identity_and_numeric_guards(tmp_path, kind, bad):
    workspace, model, _, mapping = saved_precision(tmp_path, 'REVIEWED_MANUAL')
    destination = write_observation(tmp_path, kind, workspace, model, mapping)
    manifest_path = destination / 'capture_manifest.yaml'
    manifest = read(manifest_path)
    changed = manifest['joint_mapping']
    if bad == 'mapping_hash':
        changed['sha256'] = '0' * 64
    elif bad == 'model_hash':
        manifest['files'][manifest['robot']['path']] = '0' * 64
    elif bad == 'urdf':
        changed['profile']['urdf_sha256'] = '0' * 64
    elif bad == 'coefficient':
        changed['profile']['joints']['shoulder_pan']['rad_per_count'] = 0.
    elif bad == 'boolean_coefficient':
        changed['profile']['joints']['shoulder_pan']['rad_per_count'] = True
    elif bad == 'order':
        changed['joint_order'].reverse()
    elif bad == 'units':
        manifest['joint_units'][0] = 'm'
    elif bad == 'physical_verified':
        changed['physical_verified'] = True
    elif bad == 'joint_physical_verified':
        changed['profile']['joints']['shoulder_pan']['physical_verified'] = True
    elif bad == 'unknown_status':
        changed['profile']['joints']['shoulder_pan']['status'] = 'UNREVIEWED'
    else:
        manifest['robot']['mapping_verified'] = True
    if bad != 'mapping_hash':
        changed['sha256'] = fingerprint({k: v for k, v in changed.items() if k != 'sha256'})
    write(manifest_path, manifest)
    with pytest.raises(ValueError):
        load_session(destination)

def test_saved_manual_coefficients_must_still_match_reference_evidence(tmp_path):
    _, _, path, mapping = saved_precision(tmp_path)
    profile = read(path)
    profile['joints']['shoulder_pan']['rad_per_count'] += .001
    write(path, profile)
    with pytest.raises(ValueError, match='coefficients'):
        load_profile(path)
    mapping['profile'] = profile
    mapping['sha256'] = fingerprint({k: v for k, v in mapping.items() if k != 'sha256'})
    with pytest.raises(ValueError, match='coefficients'):
        mapper_from_metadata(mapping)


# Source safety ui

@pytest.mark.parametrize('value',[float('nan'),float('inf'),-float('inf')])
def test_bad_target_never_becomes_a_valid_command(value):
    target=np.zeros(6);target[0]=value
    with pytest.raises(control.TargetRejected):control.checked_target(target,limits=np.tile([-3.,3.],(6,1)),applied_dtype=np.float64)


# System id

def test_system_id_prefers_manifest_p2_over_newer_local_profile(tmp_path):
    from adapters.system_id.mujoco_replay import load_rig
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import read, sha, write
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration
    from robot_learning_workbench.robot.effective_profile import approve_device_profile
    from test_mujoco_model import native_reconstruction_execution_native_project as native_project

    workspace, project, mapping = native_project(tmp_path)
    scene = project.scene
    model = project.root / scene['robot_model']['path']
    device = workspace / 'devices/custom-follower'
    device.mkdir(parents=True)
    config = device / 'capture.yaml'
    write(config, {'inputs': {'robot_model': str(model), 'calibration_profile': 'precision.json'}})
    write(device / 'precision.json', mapping['profile'], json_format=True)

    def approve(offset):
        fit = tmp_path / 'fit.json'
        EffectiveJointCalibration(offset_rad=(offset, 0., 0., 0., 0.),
                                  urdf_sha256=sha(model), mapping_sha256=mapping['sha256']).save(fit)
        return approve_device_profile(config, fit, model, profile_name='P2')

    scene.setdefault('reconstruction_state', {})['device_joint_calibration'] = read(approve(.04))
    project.save_scene(scene)
    write(project.root / 'working/validation/report.json', {'passed': False, 'input_signature': project.signature()})
    output = project.root / 'exports' / 'pinned'
    export_revision(project, destination=output, revision='pinned', allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.]*6})
    pinned = output / 'real_sim_calibration.json'
    newer = approve(.09)
    assert sha(newer) != sha(pinned)
    rig = load_rig(project.root, 'pinned', config)
    assert rig.identity['device_profile_sha256'] == sha(pinned)
    np.testing.assert_allclose(rig.adapter.real_to_sim(np.zeros(6)), [.04, 0., 0., 0., 0., 0.])

@pytest.mark.parametrize('shape', ['step', 'ramp', 'sine'])
def test_excitation_is_slow_single_axis_and_returns_to_start(shape):
    from adapters.system_id.trajectory import trajectory, MAX_SPEED, MAX_ACCELERATION

    neutral = np.array([.1, -.4, .6, .2, -.3, .5])
    t, q = trajectory(neutral, axis=2, shape=shape, amplitude=.035)
    np.testing.assert_array_equal(q[[0, -1]], [neutral, neutral])
    np.testing.assert_array_equal(q[:, [0, 1, 3, 4, 5]], np.broadcast_to(neutral[[0, 1, 3, 4, 5]], (len(t), 5)))
    assert np.max(np.abs(q[:, 2] - neutral[2])) == pytest.approx(.035, abs=1e-5)
    assert np.max(np.abs(np.diff(q[:, 2]) / np.diff(t))) <= MAX_SPEED
    assert np.max(np.abs(np.diff(q[:, 2], n=2) / np.diff(t)[0]**2)) <= MAX_ACCELERATION

@pytest.mark.parametrize('shape', ['step', 'ramp', 'sine'])
def test_delayed_response_recovers_delay_rise_time_gain_and_rmse(shape):
    from adapters.system_id.analysis import fit_response, compare_responses, held_target
    from adapters.system_id.trajectory import trajectory

    tc, q = trajectory(np.zeros(6), axis=1, shape=shape, amplitude=.035)
    tf = np.arange(0., tc[-1], .016)
    dt = .0005
    dense = np.arange(0., tc[-1]+dt, dt)
    # Independent exact first-order integration, with gain and a constant bias.
    def response(delay, tau, gain, bias):
        target = gain * held_target(tc, q[:, 1], dense - delay) + bias
        y = np.empty_like(dense)
        y[0] = bias
        weight = -np.expm1(-dt/tau)
        for i in range(len(dense)-1):
            y[i+1] = y[i] + weight*(target[i] - y[i])
        return np.interp(tf, dense, y)

    measured = response(.082, .117, .89, -.001)
    sim = response(.013, .053, 1., 0.)
    fit = fit_response(tc, q[:, 1], tf, measured)
    assert fit['status'] == 'identified'
    assert fit['delay_ms'] == pytest.approx(82., abs=4)
    assert fit['rise_10_90_ms'] == pytest.approx(117*np.log(9), abs=7)
    assert fit['gain'] == pytest.approx(.89, abs=.015)
    report = compare_responses(tc, q, tf, np.tile(measured[:, None], (1, 6)),
                               np.tile(sim[:, None], (1, 6)), shape=shape)
    joint = report['axes']['shoulder_lift']
    assert joint['trajectory_rmse_rad'] == pytest.approx(np.sqrt(np.mean((measured-sim)**2)), abs=1e-12)
    if shape == 'sine':
        assert joint['real']['steady_state_error_rad'] is None
    else:
        assert joint['real']['steady_state_error_rad'] == pytest.approx(.00485, abs=.001)
    assert report['axes']['shoulder_pan']['real']['status'] == 'unexcited'

def test_zero_order_hold_does_not_apply_future_command():
    from adapters.system_id.analysis import held_target

    np.testing.assert_array_equal(held_target([0., .08, .21], [0., 2., -1.], [-.1, .079, .08, .2, .21]),
                                  [0., 0., 2., 2., -1.])

def test_preflight_rejects_radian_limit_margin():
    from adapters.system_id.trajectory import require_margin

    limits = np.tile([-1., 1.], (6, 1))
    require_margin(np.zeros((1, 6)), limits, 'test')
    with pytest.raises(ValueError, match='joint-limit margin'):
        require_margin(np.full((1, 6), .991), limits, 'test')

@pytest.mark.parametrize('mutation', ['clock', 'pin', 'feedback_gap', 'another_axis'])
def test_telemetry_preserves_two_clocks_and_rejects_invalid_stream(tmp_path, mutation):
    from adapters.system_id.records import PLAN_SCHEMA, LOG_SCHEMA, read_telemetry
    from adapters.system_id.trajectory import trajectory
    from robot_learning_workbench.data.native import file_sha256
    from robot_learning_workbench.robot.calibration import JOINTS

    t, q = trajectory(np.zeros(6), axis=0, shape='step', amplitude=.025)
    epoch = 1794000000123000000
    plan = {'schema': PLAN_SCHEMA, 'neutral_real_rad': [0.]*6, 'axis': 'shoulder_pan', 'amplitude_rad': .025}
    path = tmp_path/'plan.json'
    path.write_text(json.dumps(plan))
    commands = [{'time_ns': epoch+round(float(ts)*1e9), 'q_rad': position.tolist()} for ts, position in zip(t, q)]
    feedback = [{'time_ns': row['time_ns']+7_000_000, 'q_rad': row['q_rad'].copy()} for row in commands[:-1]]
    doc = {'schema': LOG_SCHEMA, 'source': 'hardware', 'clock': 'host_monotonic_ns',
           'trajectory_sha256': file_sha256(path), 'joint_order': JOINTS, 'joint_space': 'real_model_rad',
           'commands': commands, 'feedback': feedback}
    log = tmp_path/'log.json'
    log.write_text(json.dumps(doc))
    _, tc, _, tf, _, _ = read_telemetry(log, path, plan)
    assert tc[0] == 0.
    assert tf[0] == .007
    if mutation == 'clock':
        doc['clock'] = 'mixed'
    elif mutation == 'pin':
        doc['trajectory_sha256'] = 'wrong'
    elif mutation == 'feedback_gap':
        del feedback[20:35]
    else:
        commands[20]['q_rad'][4] = .02
    log.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        read_telemetry(log, path, plan)


# Ui restoration

def test_precision_presentation_is_a_read_only_projection_of_existing_profile(tmp_path):
    from robot_learning_workbench.ui.operations import execute
    from robot_learning_workbench.data.native import file_sha256
    path = str(tmp_path/'precision.json')
    write(path, bound('follower')[0])
    before = file_sha256(path)
    result=execute({'operation':'precision_profile','arguments':{'path':path}})
    assert result['role']=='follower' and len(result['joints'])==6
    assert result['physical_verified'] is False and result['source_sha256']==before
    assert result['references'] and all('joint'in row and 'raw'in row for row in result['references'])
    assert file_sha256(path)==before


@pytest.mark.parametrize('roles',[('follower','leader'), ('leader','follower')])
def test_per_axis_zero_before_range_is_independent_of_previous_sdk(tmp_path, monkeypatch, roles):
    from scene_contract.calibration_set import read_set
    from robot_learning_workbench.robot import registration
    root = tmp_path/'workspace'
    cfg = measured_pair(root, monkeypatch, roles)
    original = read_set(cfg)
    assert original['revision']=='r003' and set(original['roles'])==set(roles)
    # A software refactor cannot silently invalidate a measured set.
    assert original['schema'] == 'so101.calibration-set/1'
    assert Path(original['path']).name == 'calibration.json'
    assert all(item['profile']['procedure'] == 'manual_zero_sweep/4'
               for item in original['roles'].values())
    assert original['parent']['revision']=='r002' and len(original['evidence'])==3
    moved = tmp_path/'relocated'
    root.rename(moved)
    cfg = moved/cfg.relative_to(root)
    assert registration.validate_device_configuration(moved,cfg)==cfg
    assert read_set(cfg)['sha256']==original['sha256']
    for key, value in (('direction',-1), ('physical_verified',True), ('status','CALIBRATED_MANUAL')):
        altered = copy.deepcopy(original['roles']['follower']['profile'])
        altered['joints']['gripper'][key] = value
        with pytest.raises(ValueError):
            PrecisionMapper(altered)
    spec_file = cfg.parent/read(cfg)['inputs']['device_profile']
    sdk = spec_file.parent/read(spec_file)['calibration_path']
    prior = sdk.read_bytes()
    try:
        sdk.write_bytes(b'{}')
        with pytest.raises(ValueError):
            read_set(cfg)
    finally:
        sdk.write_bytes(prior)
    assert read_set(cfg)['sha256']==original['sha256']


@pytest.mark.parametrize('key,value,reason', [
    ('coordinates','sim_model_rad','관절 계약'), ('command','delta_position','관절 계약'),
    ('physical_verified',True,'관절 계약'), ('effective_sha256','a'*64,'real_sim_calibration.json'),
])
def test_calibration_set_rejects_wrong_semantics_with_consistent_hashes(tmp_path, monkeypatch, key, value, reason):
    from scene_contract.calibration_set import read_set

    cfg = measured_pair(tmp_path, monkeypatch)
    data = read(cfg)
    master = Path(read_set(cfg)['path'])
    write(master, {**read(master), key: value})
    data['calibration_set']['sha256'] = file_sha256(master)
    for name in ('device_profile', 'leader_device_profile'):
        device = cfg.parent/data['inputs'][name]
        write(device, dict(read(device), calibration_set=data['calibration_set']))
    write(cfg, data)
    with pytest.raises(ValueError, match=reason):
        read_set(cfg)


def measured_pair(tmp_path, monkeypatch, roles=('follower','leader'), *, model=None, failed_sample=None):
    from dataclasses import dataclass
    from types import SimpleNamespace
    from robot_learning_workbench.recipe import read_recipe, prepare_recipe
    from robot_learning_workbench.robot import devices, registration, sdk_calibration as sdk

    @dataclass
    class MotorRecord:
        id: int
        drive_mode: int = 0
        homing_offset: int = 100
        range_min: int = 964
        range_max: int = 3053

    class Bus:
        port = '/fake'
        model_resolution_table = {'sts3215':4096}
        is_connected = False
        apply_drive_mode = True  # Match the Feetech bus declaration for reopening the saved pair.

        def __init__(self):
            self.motors = {n:SimpleNamespace(id=i,model='sts3215',norm_mode=SimpleNamespace(
                name='RANGE_0_100' if n=='gripper' else 'DEGREES')) for i,n in enumerate(JOINTS,1)}
            self.saved = {n:MotorRecord(m.id) for n,m in self.motors.items()}
            self.positions = {n:iter([2000,2047]) for n in JOINTS}
            self.live = dict.fromkeys(JOINTS,2000)
            self.writes = 0
            self.written = []
            self.locks = dict.fromkeys(JOINTS,1)
            self.locks['gripper'] = 0
            self.original_locks = dict(self.locks)
            self.lock_changes = []
            self.torque = dict.fromkeys(JOINTS,1)
            self.exclusive = []

        def read(self, reg, name, normalize):
            assert not normalize
            return next(self.positions[name]) if reg=='Present_Position' else 0

        def sync_read(self, reg, normalize):
            assert not normalize
            if reg == 'Present_Position':
                return dict(self.live)
            return {'Torque_Enable':self.torque, 'Lock':self.locks,
                    'Operating_Mode':dict.fromkeys(JOINTS,0)}[reg]

        def write(self, reg, name, value, normalize):
            assert not normalize
            if reg=='Lock':
                self.lock_changes.append((name,value))
                self.locks[name] = value
            else:
                assert reg=='Torque_Enable' and value==0
                self.torque[name] = value

        def read_calibration(self):
            return self.saved

        def write_calibration(self, data):
            assert not any(self.locks[n] for n in data)
            self.writes += 1
            self.written.append(set(data))
            self.saved.update(data)

        def connect(self):
            self.is_connected = True

        def disconnect(self, disable_torque):
            assert not disable_torque and self.exclusive[-2:]==[True,False]
            assert self.locks==self.original_locks
            self.is_connected = False

    monkeypatch.setattr(devices,'set_serial_exclusive',lambda bus, flag:bus.exclusive.append(flag))
    monkeypatch.setattr(registration,'verify_serial',lambda *_:None)
    cfg = registration.configure_selected(tmp_path,'pair',{'robot':'so101','side':'side','wrist':'wrist',
        'follower':dict(path='/fake',serial='F'),'leader':dict(path='/leader',serial='L')})
    if model is None:
        model = tmp_path/'model.urdf'
        model.write_text('<robot>'+''.join(f'<joint name="{n}" type="revolute"><parent link="a"/>'
            '<child link="b"/><origin/><axis xyz="1 0 0"/><limit lower="-2" upper="2"/></joint>' for n in JOINTS)+'</robot>')
    for role in roles:
        prior = cfg.read_bytes()
        device = (cfg.parent / read(cfg)['inputs']['leader_device_profile' if role=='leader' else 'device_profile']).resolve()
        old = (device.parent / read(device)['calibration_path']).resolve()
        assert not old.exists()
        if role=='leader':
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_text('deliberately invalid legacy content')
        path = tmp_path/(role+'.yaml')
        write(path,dict(schema_version=1,stage='sdk_calibration',execution=dict(confirm_on_site=True),
             inputs=dict(configuration=str(cfg),device_profile=str(device),robot_model=str(model)),
             output=dict(directory=str(tmp_path/role))))
        plan = prepare_recipe(read_recipe(path),inputs={})
        plan.output_path.mkdir()
        for approve in (False, True):
            spec = sdk.validate(plan)
            root = tmp_path/'devices'/('precision-'+role+str(approve))
            cal = root/'calibration'/role/(spec['sdk']['id']+'.json')
            cal.parent.mkdir(parents=True)
            spec['sdk']['calibration_dir'] = str(cal.parent)
            spec['calibration_path'] = str(cal)
            bus = Bus()
            order = []
            def prompt(text, **details):
                if details.get('step')=='start':
                    return json.dumps(dict(selected=list(JOINTS)))
                return 'APPLY' if approve else 'no'
            def drive(axes,zero,lo,hi):
                for name in reversed(axes):
                    order.append(('zero',name))
                    yield dict(action='zero',joint=name)
                    for value in (lo,zero,hi):
                        bus.live[name] = value
                        yield None
                    order.append(('range',name))
                    bus.live[name] = zero-100
                    yield None
                    yield dict(action='save',joint=name)
                    bus.live[name] = zero
                yield dict(action='finish')
            seq = drive(JOINTS,2000,1200,3011)
            def poll(text, **details):
                if details.get('notify_only'):
                    row = details['rows'][details['active']]
                    assert row['min_raw']==row['max_raw']==row['current_raw']==row['zero_raw']
                    return
                cmd = next(seq)
                return json.dumps(cmd) if cmd else None
            def collect():
                return sdk._fresh(plan,bus,spec,root,cfg,prompt,poll)
            if not approve:
                with pytest.raises(InterruptedError):
                    collect()
                assert bus.writes==0 and not cal.exists() and not (root/'capture.yaml').exists()
                assert bus.lock_changes==[] and not bus.is_connected
                continue
            result = collect()
            assert order==[(step,n) for n in reversed(JOINTS) for step in ('zero','range')]
            assert not bus.is_connected and bus.writes==1
            assert cfg.read_bytes()==prior
            assert read(cal)['elbow_flex']==dict(id=3,drive_mode=0,homing_offset=53,range_min=1247,range_max=3058)
            profile = load_profile(result['path'],role=role)
            assert profile['identity']['calibration_sha256']==file_sha256(cal)
            mapper = PrecisionMapper(profile)
            assert mapper.raw_to_urdf(dict.fromkeys(JOINTS,2047))==dict.fromkeys(JOINTS,0.)
            assert native_from_raw(2047,profile['joints']['elbow_flex']['motor'])!=0
            grip=profile['joints']['gripper']
            assert profile['procedure']=='manual_zero_sweep/4'
            assert all(j['reference_mode']=='encoder_zero' for j in profile['joints'].values())
            assert mapper.urdf_to_raw(dict.fromkeys(JOINTS,0.))==dict.fromkeys(JOINTS,2047)
            for delta in (-10, 0, 10):
                raw = dict.fromkeys(JOINTS, 2047 + delta)
                q = mapper.raw_to_observation(raw)
                assert q == pytest.approx(dict.fromkeys(JOINTS, delta*math.tau/4095))
            # Reread the same poses after homing. Even out-of-model samples retain their sign.
            for displacement in (-1750, -10, 0, 10, 600):
                homed = (sdk._position(2000 + displacement, 100) - 53) % 4096
                packet = dict(dict.fromkeys(JOINTS, 2047), gripper=homed)
                assert mapper.raw_to_observation(packet)['gripper'] == pytest.approx(displacement * math.tau / 4095)
            with pytest.raises(ValueError, match='half-turn'):
                mapper.raw_to_observation(dict(dict.fromkeys(JOINTS, 2047), gripper=4095))
            assert grip['status']=='REVIEWED_MANUAL' and not grip['review']['independent_validation']
            assert grip['reference_mode']=='encoder_zero'
            assert grip['motor']['mode']=='RANGE_0_100'
            assert [r['raw'] for r in grip['references']]==[2047]
            assert all(math.degrees(entry['rad_per_count'])==pytest.approx(360/4095)
                       for entry in profile['joints'].values())
            target = dict.fromkeys(JOINTS,0.)
            target['gripper'] = 600*math.tau/4095
            native = mapper.urdf_to_calibrated(target)
            assert native['gripper']==pytest.approx(native_from_raw(2647,grip['motor']))
            assert mapper.calibrated_to_urdf(native)==pytest.approx(target)
            assert profile['physical_verified'] is False
            cfg = Path(result['configuration_path'])
            if role == 'leader':
                leader_bus = bus
                leader_profile = profile
        if role=='leader':
            assert old.read_text()=='deliberately invalid legacy content'
    profile, bus = leader_profile, leader_bus
    assert read(cfg)['stage']=='capture_session' and result['active']
    project = Project.create(tmp_path/'scenes','demo')
    assert sdk.bind_project(tmp_path,cfg,project.root,file_sha256(cfg))==cfg
    assert registration.bound_configuration(project.root,tmp_path)==cfg
    with pytest.raises(ValueError):
        sdk.bind_project(tmp_path,cfg,project.root,'0'*64)

    # A repeat of one axis never synthesizes new reference IDs for the others
    # and must not rewrite their registers, even when the SDK digest changes.
    parent = cfg.read_bytes()
    device = (cfg.parent/read(cfg)['inputs']['leader_device_profile']).resolve()
    path = tmp_path/'repeat.yaml'
    write(path,dict(schema_version=1,stage='sdk_calibration',execution=dict(confirm_on_site=True),
        inputs=dict(configuration=str(cfg),device_profile=str(device),robot_model=str(model)),
        output=dict(directory=str(tmp_path/'repeat'))))
    plan = prepare_recipe(read_recipe(path),inputs={})
    plan.output_path.mkdir()
    spec = sdk.validate(plan)
    root = tmp_path/'devices'/'repeat'
    cal = root/'calibration'/'leader'/(spec['sdk']['id']+'.json')
    cal.parent.mkdir(parents=True)
    spec['sdk']['calibration_dir'] = str(cal.parent)
    spec['calibration_path'] = str(cal)
    bus.positions = {name:iter([2047,2047]) for name in JOINTS}
    bus.positions['elbow_flex'] = iter([2050,2047])
    bus.live = dict.fromkeys(JOINTS,2047)
    bus.live['elbow_flex'] = 2050
    bus.lock_changes.clear()
    seq = drive(('elbow_flex',),2050,1400,3000)
    order = []
    prompts = []
    if failed_sample is not None:
        idle_sample = sdk._idle_sample
        samples_read = []
        def fault_once(bus, mapper, **kwargs):
            samples_read.append(kwargs)
            if len(samples_read)!=failed_sample:
                return idle_sample(bus, mapper, **kwargs)
            with monkeypatch.context() as fault:
                read_registers = bus.sync_read
                def packet(reg, normalize):
                    values = read_registers(reg, normalize)
                    if reg=='Present_Position':
                        if failed_sample==1:
                            del values['wrist_flex']
                        else:
                            values['gripper']=mapper.profile['joints']['gripper']['motor']['calibration']['range_min']-12
                    return values
                fault.setattr(bus,'sync_read',packet)
                return idle_sample(bus, mapper, **kwargs)
        monkeypatch.setattr(sdk,'_idle_sample',fault_once)

    def repeat(text, **details):
        prompts.append(details['step'])
        if details.get('retry'):
            assert '누락' in text or '허용 범위 초과' in text
            assert details['rows']['elbow_flex']['saved']
            assert not (root/'capture.yaml').exists()
            assert bus.saved['elbow_flex'].homing_offset==53
            return json.dumps(dict(action='finish'))
        if details.get('step')=='start':
            return json.dumps(dict(selected=['elbow_flex']))
        if text.startswith('APPLY'):
            assert 'elbow_flex' in text and '53' in text and '56' in text
            assert len(details['rows'])==6
        return prompt(text,**details)
    activate = registration.activate_device_configuration
    def after_disconnect(*args,**kwargs):
        assert not bus.is_connected
        return activate(*args,**kwargs)
    monkeypatch.setattr(registration,'activate_device_configuration',after_disconnect)
    result = sdk._fresh(plan,bus,spec,root,cfg,repeat,poll)
    assert order==[('zero','elbow_flex'),('range','elbow_flex')]
    assert bus.written[-1]=={'elbow_flex'} and cfg.read_bytes()==parent
    assert prompts==['start']+(['apply'] if failed_sample in (2,3) else [])+(['measure'] if failed_sample else [])+['apply']
    # A rejected post-write packet requires a verified rollback before reapproval.
    assert bus.lock_changes==[('elbow_flex',0),('elbow_flex',1)]*(3 if failed_sample==3 else 1)
    assert registration.bound_configuration(project.root,tmp_path)==cfg
    child = load_profile(result['path'],role='leader')
    assert child['joints']['elbow_flex']['motor']['calibration']['homing_offset']==56
    for name in set(JOINTS)-{'elbow_flex'}:
        old_entry = profile['joints'][name]
        new_entry = child['joints'][name]
        assert new_entry['motor']['calibration']==old_entry['motor']['calibration']
        assert new_entry['rad_per_count']==old_entry['rad_per_count']
        assert [r['reference_id'] for r in new_entry['references']]==[r['reference_id'] for r in old_entry['references']]
    evidence = read(plan.output_path/'measurement.json')
    assert evidence['changed']==['elbow_flex'] and evidence['before']!=evidence['readback']
    assert evidence['samples']['elbow_flex']['zero_raw']==2050
    assert evidence['physical_verified'] is False
    sdk.require_recovered(tmp_path,spec)
    return Path(result['configuration_path'])


@pytest.mark.parametrize('replacement', [False, True])
def test_reconcile_interrupted_publication_hides_only_the_owned_configuration(tmp_path, monkeypatch, replacement):
    from robot_learning_workbench.robot import sdk_calibration as sdk

    transaction = {}
    write_verified = sdk._write_verified
    def remember(bus, previous, target, publish, **kwargs):
        path, spec = kwargs['journal']
        transaction.update(bus=bus, previous=previous, path=path, spec=spec)
        return write_verified(bus, previous, target, publish, **kwargs)

    with monkeypatch.context() as failure:
        failure.setattr(sdk, '_write_verified', remember)
        failure.setattr(sdk, '_clear_journal', lambda _: (_ for _ in ()).throw(OSError('power loss')))
        with pytest.raises(OSError, match='power loss'):
            measured_pair(tmp_path, failure)
    bus, spec = transaction['bus'], transaction['spec']
    path = transaction['path']
    published = tmp_path/'devices'/'precision-followerTrue'/'capture.yaml'
    assert published.is_file() and path.is_file()
    if replacement:
        published.unlink()
        published.write_bytes(b'other configuration')
    with pytest.raises(InterruptedError, match='대조 완료'):
        sdk._reconcile(bus, spec, dict(bus.saved), path, lambda *a, **k:'RESTORE', lambda:None)
    assert not path.exists() and bus.saved==transaction['previous']
    assert (tmp_path/'devices'/'pair'/'capture.yaml').is_file()
    if replacement:
        assert published.read_bytes()==b'other configuration'
    else:
        assert not published.exists()


def test_per_axis_restore_failed_write_and_reject_changed_mode():
    from robot_learning_workbench.robot.sdk_calibration import _write_verified
    previous = dict.fromkeys(JOINTS,'before')
    target = dict.fromkeys(JOINTS,'new')
    class Bus:
        value = previous
        torque = 0
        missing_lock = True
        def sync_read(self, register, normalize):
            if register=='Lock' and self.missing_lock:
                return {}
            return dict.fromkeys(JOINTS,self.torque)
        def read_calibration(self):
            return self.value
        def write_calibration(self,value):
            self.value = value
            if 'bad' in value.values():
                raise OSError('partial write')
    bus = Bus()
    with pytest.raises(ValueError,match='Lock'):
        _write_verified(bus,previous,target,lambda:pytest.fail('invalid publish'))
    assert bus.value==previous
    bus.missing_lock = False
    with pytest.raises(OSError,match='partial write'):
        _write_verified(bus,previous,dict.fromkeys(JOINTS,'bad'),lambda:pytest.fail('invalid publish'))
    assert bus.value==previous
    with pytest.raises(RuntimeError,match='disk'):
        _write_verified(bus,previous,target,lambda:(_ for _ in ()).throw(RuntimeError('disk')))
    assert bus.value==previous
    bus.torque = 1
    with pytest.raises(ValueError,match='Torque'):
        _write_verified(bus,previous,target,lambda:pytest.fail('invalid publish'))
    assert bus.value==previous


def test_per_axis_journal_blocks_motion_until_hardware_is_reconciled(tmp_path):
    from dataclasses import replace
    from lerobot.motors import Motor, MotorCalibration, MotorNormMode
    from robot_learning_workbench.robot import sdk_calibration as sdk

    class Bus:
        model_resolution_table = {'sts3215':4096}
        motors = {name:Motor(i, 'sts3215', MotorNormMode.RANGE_0_100 if name=='gripper' else MotorNormMode.DEGREES)
                  for i,name in enumerate(JOINTS,1)}
        registers = {name:MotorCalibration(i,0,100,900,3100) for i,name in enumerate(JOINTS,1)}
        writes = 0
        fail = True
        locks = dict.fromkeys(JOINTS,1)
        def sync_read(self, reg, normalize):
            if reg=='Lock':
                return dict(self.locks)
            return dict.fromkeys(JOINTS,0)
        def write(self, reg, name, value, normalize):
            assert reg=='Lock' and name=='wrist_roll' and not normalize
            self.locks[name] = value
        def read_calibration(self):
            return dict(self.registers)
        def write_calibration(self, items):
            assert self.locks['wrist_roll']==0
            self.writes += 1
            assert set(items)=={'wrist_roll'}
            if self.fail:
                if self.writes==1:
                    self.registers.update(items)
                raise OSError('simulated outage')
            self.registers.update(items)

    bus = Bus()
    previous = bus.read_calibration()
    target = dict(previous,wrist_roll=replace(previous['wrist_roll'],homing_offset=-55))
    spec = dict(role='leader', sdk={'id':'SO_L'}, usb_identity={'serial':'stable'},
                calibration_path=str(tmp_path/'calibration'/'family'/'r001'/'sdk'/'leader'/'SO_L.json'))
    pending = sdk._journal_path(tmp_path,spec)
    with pytest.raises(RuntimeError,match='복구 미확인'):
        sdk._write_verified(bus,previous,target,lambda:pytest.fail('unverified publish'),
                            changed=['wrist_roll'],journal=(pending,spec))
    assert pending.is_file() and bus.read_calibration()==target
    assert bus.locks==dict.fromkeys(JOINTS,1)
    with pytest.raises(ValueError,match='구동 금지'):
        sdk.require_recovered(None,spec)
    sdk.require_recovered(tmp_path,dict(spec,usb_identity={'serial':'other'}))
    def restart(device=spec, approval='RESTORE'):
        sdk._reconcile(bus,device,bus.read_calibration(),pending,lambda *a,**k:approval,lambda:None)
    with pytest.raises(ValueError,match='ID'):
        restart(dict(spec,sdk={'id':'wrong'}))
    with pytest.raises(InterruptedError,match='구동 금지'):
        restart(approval='no')
    assert bus.writes==2 and pending.exists()
    with pytest.raises(OSError,match='outage'):
        restart()
    assert bus.writes==3 and pending.exists()
    bus.fail = False
    with pytest.raises(InterruptedError,match='대조 완료'):
        restart()
    assert not pending.exists() and bus.read_calibration()==previous
    sdk.require_recovered(None,spec)
    bus.registers['gripper'] = replace(previous['gripper'],drive_mode=1)
    with pytest.raises(ValueError,match='gripper'):
        sdk._check_table(bus, bus.read_calibration())
    bus.registers['gripper'] = replace(previous['gripper'],id=1)
    with pytest.raises(ValueError,match='gripper'):
        sdk._check_table(bus, bus.read_calibration())
    bus.registers = dict(previous)
    # A mismatching readback must prevent publication and restore raw values.
    def interfere():
        if bus.writes==5:
            bus.registers['wrist_roll'] = replace(previous['wrist_roll'],homing_offset=-54)
    with pytest.raises(ValueError,match='readback mismatch'):
        sdk._write_verified(bus,previous,target,lambda:pytest.fail('unverified publish'),
                            changed=['wrist_roll'],verify=interfere,journal=(pending,spec))
    assert bus.read_calibration()==previous and not pending.exists()

    # A power loss after EEPROM unlock or after Min changed but before Max.
    target = dict(previous,wrist_roll=replace(previous['wrist_roll'],range_min=3200,range_max=3800))
    for mixed in (False, True):
        bus.fail = True
        with pytest.raises(RuntimeError,match='복구 미확인'):
            sdk._write_verified(bus,previous,target,lambda:pytest.fail('invalid publish'),
                                changed=['wrist_roll'],journal=(pending,spec))
        bus.fail = False
        bus.locks['wrist_roll'] = 0
        if mixed:
            bus.registers['wrist_roll'] = replace(previous['wrist_roll'],range_min=3200)
            with pytest.raises(ValueError,match='wrist_roll'):
                sdk._check_table(bus,bus.read_calibration())
            sdk._check_table(bus,bus.read_calibration(),interrupted=True)
        writes = bus.writes
        with pytest.raises(InterruptedError,match='대조 완료'):
            restart()
        assert bus.writes==writes+int(mixed)
        assert bus.locks==dict.fromkeys(JOINTS,1)
        assert bus.read_calibration()==previous and not pending.exists()


def test_actual_lerobot_041_normalization_with_asymmetric_ranges_and_partial_gripper():
    from importlib.metadata import version
    from lerobot.motors import Motor, MotorCalibration, MotorNormMode
    from lerobot.motors.motors_bus import MotorsBus
    from lerobot.motors.feetech.feetech import FeetechMotorsBus
    assert version('lerobot')=='0.4.1'
    motors = {n:Motor(i,'sts3215',MotorNormMode.RANGE_0_100 if n=='gripper' else MotorNormMode.DEGREES)
              for i,n in enumerate(JOINTS,1)}
    table = {n:MotorCalibration(i, 0, -50+i, 1000+10*i, 3060+8*i) for i,n in enumerate(JOINTS,1)}
    # Only the base table initializer is used. No serial constructor or I/O.
    bus = object.__new__(FeetechMotorsBus)
    MotorsBus.__init__(bus,'/fixture',motors,table)
    for reverse in (False,True):
        bus.apply_drive_mode = True
        table['gripper'].drive_mode = int(reverse)
        for name, cal in table.items():
            spec = dict(calibration=vars(cal), resolution=4096, apply_drive_mode=True,
                        mode=motors[name].norm_mode.name)
            for raw in (cal.range_min, 1800, 2047, 2200, cal.range_max):
                native = bus._normalize({cal.id:raw})[cal.id]
                assert native==pytest.approx(c.native_from_raw(raw,spec))
                assert c.raw_from_native(native,spec)==pytest.approx(raw)
                assert bus._unnormalize({cal.id:native})[cal.id] in (raw-1,raw)
                if raw==2047:
                    assert native!=0
        assert bus._unnormalize({6:.5}) != bus._unnormalize({6:50.})
    assert math.radians(30)==pytest.approx(math.pi/6)
    assert math.radians(.5) != pytest.approx(.5)


@pytest.mark.parametrize('direction', [1,-1])
@pytest.mark.parametrize('positive_first', [False,True])
def test_measured_extrema_are_signed_samples_not_last_pose(direction, positive_first):
    from robot_learning_workbench.robot.sdk_calibration import _Sweep
    sweep = _Sweep(2000, 0, 4096, direction * math.tau / 4095)
    raw = [1033,988,2000,3024,1636]
    if positive_first:
        raw = [3024,2000,1033,988,1636]
    observed = [2000]
    for i, value in enumerate([2000,*raw]):
        if i:
            sweep.observe(value, i)
            observed.append(value)
        row = sweep.row(value)
        assert row['zero_raw'] == 2000
        lo, hi = min(observed,key=lambda r:direction*r), max(observed,key=lambda r:direction*r)
        assert [row['min_raw'],row['max_raw']] == [lo,hi]
        assert row['current_rad'] == pytest.approx((value-2000)*direction*math.tau/4095)
    assert sorted(sweep.bounds()) == [1035,3071]
    assert abs(math.degrees(row['current_rad'])) == pytest.approx(32., abs=.01)
    assert sweep.row(2000)['current_rad'] == 0.
    assert sweep.row(3030)['max_raw'] == hi


def test_gripper_reports_signed_degrees_from_first_motion():
    from robot_learning_workbench.robot.sdk_calibration import _Sweep
    sweep = _Sweep(2021, 0, 4096, None)
    for ns, raw in enumerate((2025, 1990, 2022), 1):
        sweep.observe(raw, ns)
        row = sweep.row(raw)
        assert row['zero_raw'] == 2021 and row['current_raw'] == raw
        assert row['current_rad'] == pytest.approx((raw-2021)*math.tau/4095)
    assert row['min_raw'] == 1990 and row['max_raw'] == 2025
    assert math.degrees(row['min_rad']) == pytest.approx(-31*360/4095)
    assert math.degrees(row['max_rad']) == pytest.approx(4*360/4095)
    assert sweep.incomplete(gripper=True)
    sweep.observe(2600, 4)
    assert sweep.bounds(gripper=True) == (2047-31,2047+579)
    wrapped = _Sweep(4094, 0, 4096, None)
    wrapped.observe(2, 1)
    assert wrapped.row(2)['current_rad'] == pytest.approx(4*math.tau/4095)


def test_gripper_closed_zero_keeps_degrees_when_travel_changes():
    from robot_learning_workbench.robot.sdk_calibration import _Sweep
    zero = dict(joint='gripper', raw=2047, angle_rad=0., split='train', calibration_hash='fixture')
    for travel in (600,900):
        sweep = _Sweep(2021, 0, 4096)
        for ns,delta in enumerate((4, 40, travel, 300), 1):
            sweep.observe(2021+delta, ns)
        lo,hi = sweep.bounds(gripper=True)
        assert (lo,hi) == (2047,2047+travel)
        motor = dict(mode='RANGE_0_100',calibration_hash='fixture',apply_drive_mode=False,
                     resolution=4096,calibration=dict(range_min=lo,range_max=hi,drive_mode=0))
        entry = review_joint(c.fit_joint([zero], motor, 'gripper', [-.1,1.6], 'encoder_zero'))
        native = native_from_raw(2347,motor)
        assert native == pytest.approx(30000/travel)
        assert c.joint_angle(entry,c.raw_from_native(native,motor)) == sweep.row(2321)['current_rad']
        assert math.degrees(sweep.row(2321)['current_rad']) == pytest.approx(300*360/4095)
        with pytest.raises(ValueError,match='one encoder zero'):
            c.fit_joint([zero,zero], motor, 'gripper', [-.1,1.6], 'encoder_zero')


@pytest.mark.parametrize('failed_sample',[1,2,3])
def test_retry_idle_observation_retains_sweep_and_renews_approval(tmp_path,monkeypatch,failed_sample):
    measured_pair(tmp_path,monkeypatch,failed_sample=failed_sample)


def test_torque_off_save_tolerance_preserves_real_positions_and_strict_goals(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from scene_contract.calibration_set import read_set
    from robot_learning_workbench.robot import sdk_calibration as sdk

    profile = read_set(measured_pair(tmp_path, monkeypatch))['roles']['follower']['profile']
    mapper = PrecisionMapper(profile)
    original = copy.deepcopy(mapper.profile)
    raw = dict.fromkeys(JOINTS, 2047)
    idle = dict.fromkeys(JOINTS, 0)

    def read_bus(key, normalize):
        assert normalize is False
        return dict(raw if key == 'Present_Position' else idle)

    bus = SimpleNamespace(sync_read=read_bus)
    for name in JOINTS:
        cal = profile['joints'][name]['motor']['calibration']
        for edge, sign in [(cal['range_min'], -1), (cal['range_max'], 1)]:
            raw[name] = edge
            assert sdk._idle_sample(bus, mapper) == (raw, {})
            for gap in [1, 3, 11]:
                raw[name] = edge + sign * gap
                saved, warning = sdk._idle_sample(bus, mapper)
                assert saved == raw and warning[name]['homed_raw'] == raw[name]
                assert warning[name]['delta_raw'] == sign * gap
                assert warning[name]['delta_deg'] == pytest.approx(sign * gap * 360 / 4095)
                with pytest.raises(ValueError):
                    mapper.urdf_to_raw(mapper.raw_to_observation(raw))
            raw[name] = edge + sign * 12
            with pytest.raises(ValueError, match=name):
                sdk._idle_sample(bus, mapper)
        raw[name] = 2047
    assert mapper.profile == original

    # Old homing differs by 30 counts. Convert exactly once before writing.
    old = {n: SimpleNamespace(homing_offset=entry['motor']['calibration']['homing_offset'])
           for n, entry in profile['joints'].items()}
    old['elbow_flex'].homing_offset -= 30
    raw.update(elbow_flex=3058 + 3 + 30, gripper=1247 - 1)
    saved, pre = sdk._idle_sample(bus, mapper, previous=old)
    assert saved['elbow_flex'] == 3091
    raw['elbow_flex'] -= 30
    assert pre == sdk._idle_sample(bus, mapper)[1]
    assert pre['elbow_flex']['delta_raw'] == 3 and pre['gripper']['delta_raw'] == -1
    assert 'elbow_flex' in sdk._idle_summary(pre)
    idle['elbow_flex'] = 1
    with pytest.raises(ValueError, match='Torque'):
        sdk._idle_sample(bus, mapper)
    idle['elbow_flex'] = 0
    for bad in (True, -1, 4096, 2047.0):
        raw['gripper'] = bad
        with pytest.raises(ValueError):
            sdk._idle_sample(bus, mapper)
    del raw['gripper']
    with pytest.raises(ValueError):
        sdk._idle_sample(bus, mapper)


def test_per_axis_rejects_wrap_and_incomplete_sweeps():
    from robot_learning_workbench.robot.sdk_calibration import _position, _Sweep
    assert _position(50,-100)==4046
    with pytest.raises(ValueError):
        _position(4096,0)
    for readings in ([4050,1],[2047,2100],[2047,2047],[1800,2300]):
        sweep = _Sweep(2047,0,4096,math.tau / 4095)
        with pytest.raises(ValueError):
            for i,v in enumerate(readings,1):
                sweep.observe(v,i)
            sweep.bounds()
    sweep = _Sweep(50,0,4096,math.tau / 4095)
    sweep.observe(4090,1)
    assert sweep.row(4090)['min_raw'] == 4090
    for invalid,ns in [(4096,2),(None,2),(50,1),(2098,2)]:
        with pytest.raises(ValueError):
            sweep.observe(invalid,ns)
    assert sweep.row(50)['min_raw'] == 4090 and sweep.row(50)['max_raw'] == 50


def test_only_teleop_recordings_can_start_refinement(tmp_path):
    from robot_learning_workbench.recipe import read_recipe, RecipeError
    file = tmp_path/'paired.yaml'
    inputs = {k:k for k in ('project','scene','configuration','device_profile','calibration_profile',
                             'engine_config','robot_model','camera_config')}
    write(file,dict(schema_version=1,stage='paired_session',engine='mujoco',inputs=inputs,
                    execution={'device_source':'hardware'},output={'directory':'out'}))
    with pytest.raises(RecipeError):
        read_recipe(file)


def test_p2_astra_only_and_joint_pixel_fit_ignore_occlusion(monkeypatch,tmp_path):
    from contextlib import nullcontext
    from real2sim_builder import codex_cli
    from robot_learning_workbench.robot import recording_refit as video
    rows = [dict(model='generic',inputModalities=['image']),
            dict(model='astra-text',inputModalities=['text']),
            dict(model='demo-vision',displayName='Astra demo',inputModalities=['image'],
                 supportedReasoningEfforts=[dict(reasoningEffort='high')])]
    monkeypatch.setattr(codex_cli,'snapshot',lambda:dict(logged_in=True,models=rows))
    monkeypatch.setattr(codex_cli,'executable',lambda:'fake')
    monkeypatch.setattr(codex_cli,'auth_lock',nullcontext)
    monkeypatch.setattr(codex_cli,'sandbox_args',lambda *a,**kw:[])
    assert codex_cli.image_supported('demo-vision',rows)
    assert not codex_cli.image_supported('astra-text',rows)
    fit = list(range(6))
    q = np.array([[i*.1,0,0,0,0,0] for i in fit])
    def project(pose):
        return np.array([[60+60*j+100*pose[0],100+j*25+100*pose[1]] for j in range(6)])
    marks = {i:project(q[i]).tolist() for i in fit}
    detected = [(project(row+np.array([.05,-.03,0,0,0,0]))/[.64,.48]).tolist() for row in q]
    detected[0] = [None]*6
    calls = []
    def fake(cmd,*a):
        calls.append(cmd[cmd.index('--model')+1])
        Path(cmd[cmd.index('--output-last-message')+1]).write_text(
            json.dumps(dict(usable=True,reason='fixture',proposal='check',alignment='consistent',
                            frames=[dict(frame=i,joints=row,confidence=[1.]*6) for i,row in enumerate(detected)])))
        if calls[-1]=='demo-vision':
            assert 'model_reasoning_effort="high"' in cmd
        assert cmd.count('--image')==1 and '--ephemeral' in cmd
    monkeypatch.setattr(codex_cli,'execute',fake)
    sheet = tmp_path/'fit.png'
    sheet.write_bytes(b'demo')
    with pytest.raises(ValueError,match='Astra'):
        video._codex(sheet,'astra-text',authorized_sha256=video.file_sha256(sheet),fit=fit)
    with pytest.raises(ValueError,match='Astra'):
        video._codex(sheet,'missing',authorized_sha256=video.file_sha256(sheet),fit=fit)
    result = video._codex(sheet,'demo-vision',authorized_sha256=video.file_sha256(sheet),fit=fit,effort='high')
    assert calls==['demo-vision']
    video._codex(sheet,'generic',authorized_sha256=video.file_sha256(sheet),fit=fit)
    assert calls==['demo-vision','generic']  # Explicit choice, never an automatic fallback.
    obs = video._observations(result['joints'],marks,fit)
    assert list(obs)==[1,2,3,4,5]
    offset = video._proposal(project,q,obs)
    assert np.allclose(offset,[.05,-.03,0,0,0],atol=.001)


@pytest.mark.parametrize('joint', c.JOINTS)
def test_hardware_sweep_uses_one_encoder_scale_for_every_joint(joint):
    from scene_contract.so101 import fit_joint, joint_angle

    zero = dict(joint=joint, raw=2047, angle_rad=0., split='train', calibration_hash='fixture')
    for lo, hi in ((1000, 3000), (1100, 3100)):
        motor = dict(mode='RANGE_0_100' if joint == 'gripper' else 'DEGREES', calibration_hash='fixture',
                     resolution=4096, calibration=dict(range_min=lo, range_max=hi, drive_mode=0))
        entry = fit_joint([zero], motor, joint, [-2., 2.], 'encoder_zero')
        assert joint_angle(entry, 2047) == 0
        for delta in (-100, 100):
            assert joint_angle(entry, 2047+delta) == pytest.approx(delta*math.tau/4095)
        with pytest.raises(ValueError, match='reference mode'):
            fit_joint([zero], motor, joint, [-2., 2.], 'gripper_zero_angle')


def test_p2_distinct_packets_require_increasing_camera_times():
    from robot_learning_workbench.robot import p2_video as video
    rows = [dict(frame=i,sequence=i+1,camera_ns=i,position_ns=i+1,q=[i*.03]+[0.]*5) for i in range(24)]
    rows[3]['camera_ns'] = rows[2]['camera_ns']
    with pytest.raises(ValueError, match='시간'):
        video._samples(rows)


@pytest.mark.parametrize('point', [[True, 120], [1000, 120], [120, 1000]])
def test_p2_rejects_invalid_normalized_coordinates(point):
    from robot_learning_workbench.robot import recording_refit as video
    with pytest.raises(ValueError, match='Astra'):
        video._observations([[point]+[None]*5], {0:[[600.,100.]]*6}, [0])


def test_p2_rejects_mismatched_video_grid(tmp_path):
    import av
    from robot_learning_workbench.robot import p2_video as video
    path = tmp_path/'side.mp4'
    with av.open(str(path), 'w') as out:
        stream = out.add_stream('mpeg4', rate=10)
        stream.width,stream.height = 320,240
        frame = av.VideoFrame.from_ndarray(np.zeros((240,320,3),np.uint8), format='rgb24')
        for packet in (*stream.encode(frame), *stream.encode()):
            out.mux(packet)
    with pytest.raises(ValueError, match='640'):
        video._decode(path, [0], 1)


def test_p2_observability_holds_unseen_and_coupled_joints():
    from robot_learning_workbench.robot import recording_refit as video
    q = np.zeros((6,6))
    def projection(pose):
        return np.tile([100*pose[0], 100*(pose[1]+pose[2])],(6,1))
    observations = {i:{j:np.zeros(2) for j in range(6)} for i in range(6)}
    assert video._observable(projection,q,observations).tolist() == [True,False,False,False,False]


def test_p2_camera_grid_is_not_a_joint_offset():
    from robot_learning_workbench.robot import p2_video as video
    settings = dict(width=640,height=480,fps=30)
    grid = dict(resolution=[640,480],K=np.eye(3).tolist(),distortion=[0.]*5)
    video._check_camera(settings,grid)
    for change in ({'width':1280},{'distortion':[.1]*5},{'K':(2*np.eye(3)).tolist()}):
        with pytest.raises(ValueError,match='카메라'):
            video._check_camera({**settings,**change},grid)


def test_p2_preview_must_match_authorized_sheet(tmp_path,monkeypatch):
    from robot_learning_workbench.robot import recording_refit as video
    from robot_learning_workbench.data.native import file_sha256
    from real2sim_builder import codex_cli
    monkeypatch.setattr(codex_cli,'execute',lambda *a:pytest.fail('no external call'))
    sheet = tmp_path/'fit.png'
    sheet.write_bytes(b'approved')
    approved = file_sha256(sheet)
    sheet.write_bytes(b'replaced')
    with pytest.raises(ValueError,match='전송'):
        video._codex(sheet,'astra',authorized_sha256=approved)


def test_calibration_revision_owns_its_camera_snapshot(tmp_path, monkeypatch):
    from robot_learning_workbench.robot.registration import configure_selected
    from scene_contract.calibration_set import read_set

    config = measured_pair(tmp_path, monkeypatch)
    expected = read_set(config)
    draft = tmp_path/'devices/pair/capture.yaml'
    configure_selected(tmp_path, 'pair', dict(robot='so101', side='side-edited', wrist='wrist',
                       follower=dict(path='/fake', serial='F'), leader=dict(path='/leader', serial='L')),
                       existing=draft)
    assert read(read(draft)['inputs']['camera_config'])['cameras']['side']['index_or_path']=='side-edited'
    assert read_set(config)==expected
    snapshot = (config.parent/read(config)['inputs']['camera_config']).resolve()
    assert snapshot.parent == Path(expected['path']).parent
    assert read(snapshot)['cameras']['side']['index_or_path']=='side'
    snapshot.write_bytes(b'{}')
    with pytest.raises(ValueError, match='지문 불일치'):
        read_set(config)


@pytest.mark.parametrize('replacement', [False, True])
def test_calibration_sync_failure_withdraws_only_owned_configuration(tmp_path, monkeypatch, replacement):
    import scene_contract.atomic as atomic
    from robot_learning_workbench.robot.registration import publish_calibration

    config = measured_pair(tmp_path, monkeypatch)
    target = tmp_path/'devices/retry/capture.yaml'
    target.parent.mkdir()
    sync = atomic.sync_directory

    def fail_after_link(directory):
        if directory == target.parent and target.is_file():
            if replacement:
                target.unlink()
                target.write_bytes(b'other writer')
            raise OSError('injected directory sync failure')
        sync(directory)

    monkeypatch.setattr(atomic, 'sync_directory', fail_after_link)
    with pytest.raises(OSError, match='injected directory sync failure'):
        publish_calibration(tmp_path, config, target, read(config))
    if replacement:
        assert target.read_bytes()==b'other writer'
    else:
        assert not target.exists()
    assert not list(target.parent.glob('.*.yaml'))


def test_fresh_leader_pins_measured_model_instead_of_legacy_source(tmp_path, monkeypatch):
    from robot_learning_workbench import scene_preparation
    from robot_learning_workbench.robot import registration
    from scene_contract.calibration_set import read_set

    original = tmp_path/'legacy.urdf'
    original.write_text('<robot name="earlier"/>')
    configure = registration.configure_selected

    def legacy_configuration(*args, **kwargs):
        path = configure(*args, **kwargs)
        settings = read(path)
        settings['inputs']['source_robot_model'] = str(original)
        write(path, settings)
        return path

    monkeypatch.setattr(registration, 'configure_selected', legacy_configuration)
    config = measured_pair(tmp_path, monkeypatch)
    assert read(tmp_path/'devices/pair/capture.yaml')['inputs']['source_robot_model'] == str(original)
    monkeypatch.setattr(scene_preparation, 'registered_scene', lambda *a, **kw: (None, {}))
    project = Project.create(tmp_path/'scenes', 'leader-source')
    registration.bind_configuration(project.root, config, tmp_path)
    inputs = scene_preparation.source_inputs(project, 'mujoco')['inputs']
    profile = read_set(config)['roles']['leader']['profile']
    assert file_sha256(inputs['source_robot_model']) == profile['urdf_sha256']
    original.unlink()
    assert registration.validate_device_configuration(tmp_path, config) == config


def test_worker_measurement_reselect_rezero_freeze_and_partial_keep(monkeypatch):
    from dataclasses import dataclass
    from types import SimpleNamespace
    from robot_learning_workbench.robot import sdk_calibration as sdk

    @dataclass
    class Record:
        homing_offset: int = 0
        range_min: int = 800
        range_max: int = 3300

    a,b,c = JOINTS[:3]
    entry = dict(anchor_raw=2047,rad_per_count=math.tau/4095,motor=dict(
                 resolution=4096,calibration=dict(range_min=800,range_max=3300)))
    baseline = dict.fromkeys(JOINTS,entry)
    before = {n:Record() for n in JOINTS}
    live = dict.fromkeys(JOINTS,2047)

    def sync_read(key, normalize):
        assert not normalize
        return dict(live) if key=='Present_Position' else dict.fromkeys(JOINTS,0)
    bus = SimpleNamespace(motors={n:SimpleNamespace(model='sts3215') for n in JOINTS},
                          sync_read=sync_read,model_resolution_table={'sts3215':4096})
    def drive():
        yield dict(action='zero',joint=a)
        live[a] = 1400
        live[b] = 1300
        yield None
        yield dict(action='save',joint=a)  # insufficient measurements
        live[a] = 2047
        yield None
        yield dict(action='zero',joint=a)
        for name in (a,b,c):
            if name!=a:
                live[name] = 2047
                yield None
                yield dict(action='zero',joint=name)
            for value in (2400,1500,2001):
                live[name] = value
                yield None
            yield dict(action='save',joint=name)
            live[name] = 2500
        yield dict(action='select',selected=[a,c])
        yield dict(action='finish')

    commands = drive()
    snapshots = []
    def poll(text,**details):
        snapshots.append(details['rows'])
        if not details.get('notify_only'):
            command = next(commands)
            if command:
                return json.dumps(command)

    monkeypatch.setattr(sdk.time,'sleep',lambda duration:None)
    replies = []
    saved,evidence = sdk._measure(bus,before,baseline,{a,b,c},poll,
                                   lambda reason=None:replies.append(reason))
    assert len([r for r in replies if r])==1
    assert set(saved)==set(evidence)=={a,c}
    for name in saved:
        assert evidence[name]['min_raw']==1500 and evidence[name]['max_raw']==2400
        assert snapshots[-1][name]['current_raw']==2500 and snapshots[-1][name]['saved']
    assert not snapshots[-1][b]['selected'] and snapshots[-1][b]['min_raw']==800
    assert not any('zero_raw' in row[b] for row in snapshots if row[b]['current_raw']==1300)


def test_measurement_stale_read_and_cleanup_preserve_first_error(monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.robot import sdk_calibration as sdk
    stamps = iter([10,200_000_011])
    monkeypatch.setattr(sdk.time,'monotonic_ns',lambda:next(stamps))
    bus = SimpleNamespace(sync_read=lambda *a,**kw:dict.fromkeys(JOINTS,0))
    with pytest.raises(ValueError,match='200ms') as err:
        try:
            sdk._measure(bus,{}, {},set(JOINTS),None,None)
        finally:
            with sdk._cleanup():
                raise RuntimeError('disconnect')
    assert 'disconnect' in err.value.__notes__[0]


@pytest.mark.parametrize('disconnected', [True, False])
def test_register_write_failure_retains_primary_error_and_lock_failure(disconnected):
    from robot_learning_workbench.robot import sdk_calibration as sdk

    class Bus:
        writes = []

        def sync_read(self, *args, **kwargs):
            return dict.fromkeys(JOINTS, 0)

        def write(self, register, axis, value, **kwargs):
            self.writes.append((register, axis, value))
            raise OSError('cannot restore lock')

        def write_calibration(self, rows):
            raise ValueError('original EEPROM failure')

    def verify():
        if disconnected:
            raise OSError('ownership lost')

    bus = Bus()
    axis = JOINTS[0]
    locks = {**dict.fromkeys(JOINTS, 0), axis:1}
    with pytest.raises(ValueError, match='original EEPROM failure') as error:
        sdk._write_registers(bus, {axis: object()}, locks, (axis,), verify)
    assert ('ownership lost' if disconnected else 'cannot restore lock') in error.value.__notes__[0]
    assert bus.writes == ([] if disconnected else [('Lock', axis, 1)])
    with pytest.raises(OSError, match='ownership lost|cannot restore lock'):
        sdk._write_registers(bus, {}, locks, (axis,), verify)


def test_measurement_worker_acknowledges_applied_actions_and_rejects_stale_prompts(tmp_path, monkeypatch):
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace
    from robot_learning_workbench import recipe
    from robot_learning_workbench.robot import registration, sdk_calibration as sdk, offline

    source = tmp_path/'devices'/'test'/'capture.yaml'
    source.parent.mkdir(parents=True)
    plan = SimpleNamespace(resolved_inputs={'configuration':{'path':str(source)}},
                           output_path=tmp_path/'result',effective_settings={'execution':{}})
    spec = dict(role='follower',usb_identity={'serial':'fixture'},sdk={'id':'mock'})
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setattr(sdk,'validate',lambda _:spec)
    monkeypatch.setattr(registration,'resolve_serial',lambda _:'memory')
    monkeypatch.setattr(offline,'sdk_configuration',lambda _:SimpleNamespace(port='memory'))
    monkeypatch.setattr(sdk,'serial_lease',lambda _:nullcontext())
    monkeypatch.setitem(sys.modules,'lerobot.robots.so101_follower.so101_follower',
                        SimpleNamespace(SO101Follower=lambda _: SimpleNamespace(bus=object())))
    prompts, acknowledgements, batch = [], [], []
    def events(event):
        payload = event['payload']
        if event['kind']=='command_ack':
            acknowledgements.append((payload['command_id'],payload['status']))
        elif 'calibration_prompt' in payload['progress']:
            prompts.append(payload['progress']['calibration_prompt']['id'])
    def command(key,identity):
        return dict(kind='calibration_response',command_id=key,payload=dict(prompt_id=identity,response='ok'))
    def commands():
        queued = batch[:]
        batch.clear()
        return queued
    def measure(plan,bus,spec,root,source,prompt,poll,*,checkpoint,reply):
        poll('live',step='measure',notify_only=True)
        batch.extend([command('wrong','stale'),command('first',prompts[-1]),command('double',prompts[-1])])
        assert poll('live',step='measure')=='ok'
        assert acknowledgements==[('wrong','rejected'),('double','rejected')]
        reply('양쪽 범위 미측정')
        assert acknowledgements[-1]==('first','rejected')
        batch.append(command('late',prompts[-1]))
        assert poll('live',step='measure') is None
        assert acknowledgements[-1]==('late','rejected') and len(set(prompts))==2
        batch.append(command('retry',prompts[-1]))
        assert poll('live',step='measure')=='ok'
        reply()
        assert acknowledgements[-1]==('retry','completed')
        Path(spec['calibration_path']).write_text('{}')
        return {}
    monkeypatch.setattr(sdk,'_fresh',measure)
    sdk.run(plan,events=events,commands=commands)


def test_p2_screening_keeps_original_holdout_and_replaces_blur_and_delay():
    from robot_learning_workbench.robot import p2_video as video
    rows = [dict(frame=i,sequence=i+1,camera_ns=i*100_000_000,position_ns=i*100_000_000+100,
                 q=[.03*i]+[0.]*5) for i in range(30)]
    rows[3]['camera_ns'] -= 55_000_000
    quality = dict.fromkeys(range(30),(30.,40.))
    quality[20] = (1.,40.)
    quality[1] = (1.,.1)
    reasons = {}
    fit, test = video._samples(rows,excluded=reasons,quality=quality)
    assert len(fit)==6 and len(test)==3 and max(fit)<20<=min(test)
    assert set(i for group in reasons.values() for i in group)=={1,3,20}
    assert not {1,3,20}.intersection(fit+test)
    # The only sufficiently distinct pose can sit between uniformly spaced targets.
    varied = [dict(r,q=[.001*i,0.,0.,0.,0.,0.]) for i,r in enumerate(rows)]
    varied[7]['q'][0] = .15
    varied[23]['q'][0] = -.15
    early,held = video._samples(varied,excluded={},quality=quality)
    assert 7 in early and 23 in held
    # Relative blur in the provisional holdout must be replaced before approval.
    bright = dict(quality)
    bright[21] = bright[29] = (500.,40.)
    bright[24] = (10.,40.)
    with pytest.raises(ValueError,match='검증 자세 2/3'):
        video._samples(rows,excluded={},quality=bright)
    bright[25] = (100.,40.)
    _, held = video._samples(rows,excluded={},quality=bright)
    assert 24 not in held and 25 in held
    # Even when the initial 4 seconds were dropped, no late frame enters fit.
    late = [dict(r,position_ns=4_000_000_001+i*500_000_000,camera_ns=4_000_000_000+i*500_000_000)
            for i,r in enumerate(rows)]
    early, held = video._samples(late,start_ns=0, stop_ns=20_000_000_000)
    assert max(early) < 19 <= min(held)
    for row in rows[20:]:
        row['q'] = rows[9]['q']
    with pytest.raises(ValueError,match='검증 자세'):
        video._samples(rows,excluded={},quality=quality)
    rows[2]['sequence'] = rows[1]['sequence']
    with pytest.raises(ValueError,match='시간'):
        video._samples(rows,excluded={},quality=quality)


def test_p2_live_capture_uses_measured_frames_and_independent_clock_without_device_io(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.robot import p2_video as video
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data.io_primitives import atomic_json,decode_json
    from scene_contract.so101 import JOINTS

    (tmp_path/'calibration').mkdir()
    cfg = tmp_path/'devices/fake/capture.yaml'
    cfg.parent.mkdir(parents=True)
    atomic_json(cfg,{})
    inputs = {k:dict(path=cfg) for k in ('scene','engine_config','calibration_configuration','robot_model',
                  'device_profile','calibration_profile','device_profile_sdk_calibration','camera_config','calibration_set')}
    ref = dict(set_id='synthetic',revision='r1',sha256='a'*64)
    inputs['calibration_set'].update(ref,configuration=cfg)
    scene = SimpleNamespace(scene=dict(validation=dict(calibration_set=ref)),files=[])
    plan = SimpleNamespace(engine='mujoco',resolved_inputs=inputs,scene_identity={},scene=scene)
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda p:None)
    monkeypatch.setattr(video,'_mapping',lambda p:(dict(sha256='test'),ref))
    now = [10**9]
    def start():
        return video.TeleopRecording(plan,clock=lambda:now[0])
    inputs['device_effective_calibration'] = {}
    with pytest.raises(ValueError,match='Real/Sim'):
        start()
    del inputs['device_effective_calibration']
    inputs['calibration_set']['sha256'] = 'b'*64
    with pytest.raises(ValueError,match='같은 하드웨어'):
        start()
    inputs['calibration_set'].update(ref)
    scene.files = [dict(path='real_sim_calibration.json',sha256='b'*64)]
    with pytest.raises(ValueError,match='초기 Scene'):
        start()
    scene.files.clear()
    image = np.zeros((480,640,3),np.uint8)
    render = SimpleNamespace(last_live_images={'side':image,'wrist':image})
    def observe(rec, i, *, pose=None, missing_wrist=False):
        now[0] += 100_000_000
        def stamp(d):
            return dict(monotonic_ns=now[0]-d)
        interval = dict(start=stamp(10),end=stamp(0))
        feedback = dict(feedback_interval=interval,timestamp_ns=now[0],raw=dict.fromkeys(JOINTS,2047),q_measured=pose or [.01*i]*6)
        control = dict(feedback_interval=interval,requested_model_rad=[-.7]*6,applied_model_rad=[-.5]*6)
        packets = {n:dict(sequence=i,read_start=stamp(800),read_end=stamp(delay),rgb=image)
                   for n,delay in [('side',40),('wrist',410)]}
        if missing_wrist:
            packets.pop('wrist')
        render.last_live = dict(id=str(i),generation=i,applied_sim_joint_rad=feedback['q_measured'])
        rec.capture(str(i),feedback,packets,control,render)
    rec = start()
    try:
        import time
        # Advance the simulated camera only when the real encoder has consumed
        # the previous burst. Storage backpressure is exercised separately.
        for i in range(1,202):
            deadline = time.monotonic()+5
            while rec.queue.full() and rec.worker.is_alive() and time.monotonic()<deadline:
                time.sleep(.002)
            observe(rec,i,missing_wrist=i==3)
        assert rec.progress()['seconds']==20.1 and rec.status=='recording'
        rec.finish('completed')
        now[0]+=10**9
        assert rec.progress()['seconds']==20.1
    finally:
        rec.finish('incomplete')
        rec.worker.join(timeout=20)
    assert rec.progress()['status']=='completed',rec.error
    report = decode_json((rec.folder/'session-report.json').read_bytes())
    assert report['duration_s']==20.1 and len(report['frames'])==200 and not report['dropped'].get('storage_busy')
    assert report['stop_monotonic_ns']-report['start_monotonic_ns']==20_100_000_000
    assert report['dropped']['wrist_missing_duplicate_or_late']==1
    assert set(report['videos'])=={'side.mp4','sim_side.mp4','wrist.mp4','sim_wrist.mp4'}
    for i,row in enumerate(report['frames']):
        assert row['q']==row['sim_q']==[.01*row['sequence']]*6
        assert row['control']['requested_model_rad']!=row['q']!=row['control']['applied_model_rad']
        assert row['frame']==i
        assert row['sequence']!=3
        assert row['wrist']['camera_ns']<row['camera_ns'] and row['wrist']['frame']==i
    assert '화질' in rec.progress()['analysis_hint'] == report['analysis_hint']
    for count, reason in ((10,'10/18'), (24,'검증 자세'), (25,'분석 자세')):
        rec = start()
        for i in range(1,count+1):
            now[0] = rec.start + int((i-.5)*6e9/count) - 100_000_000
            q = [.02*(i%16)]*5 if count==24 else [0.]*5
            until = time.monotonic()+5
            while rec.queue.full() and time.monotonic()<until:
                time.sleep(.002)
            observe(rec,i,pose=q+[.01*i])
        now[0] = rec.start + 6_000_000_000
        rec.finish('completed')
        rec.worker.join(timeout=10)
        state = rec.progress()
        assert state['status']=='completed' and state['count']==count and state['folder']==str(rec.folder)
        assert reason in state['analysis_hint'] and '다시 녹화' in state['analysis_hint']
        assert (rec.folder/'side.mp4').is_file() and not state['error']
        assert rec.folder.parent == tmp_path/'recordings'
        assert {p.name for p in rec.folder.iterdir()} == {
            'side.mp4','sim_side.mp4','wrist.mp4','sim_wrist.mp4','session-report.json'}
    rec = start()
    observe(rec,1)
    rec.finish('cancelled')
    rec.worker.join(timeout=10)
    assert decode_json((rec.folder/'session-report.json').read_bytes())['status']=='cancelled'
    assert not rec.progress()['analysis_hint']
    with monkeypatch.context() as broken:
        broken.setattr(video, '_decode', lambda *a,**kw: (_ for _ in ()).throw(ValueError('저장 실패')))
        rec = start()
        observe(rec,1)
        rec.finish('completed')
        rec.worker.join(timeout=10)
        assert rec.status=='incomplete' and '저장 실패' in rec.error and not rec.analysis_hint
    rec = start()
    now[0]+=6_000_000_000
    observe(rec,2)
    rec.worker.join(timeout=10)
    assert rec.status=='incomplete' and '5초' in rec.error
    rec = start()
    observe(rec,1)
    now[0]+=6_000_000_000
    rec.finish('completed')
    rec.worker.join(timeout=10)
    assert rec.status=='incomplete' and '5초' in rec.error
    import queue
    rec = start()
    def full(*args):
        raise queue.Full
    with monkeypatch.context() as slow:
        slow.setattr(rec.queue,'put_nowait',full)
        observe(rec,1)
    assert rec.drops['storage_busy']==1 and not rec.frames
    observe(rec,2)
    rec.finish('incomplete','camera disconnected')
    rec.worker.join(timeout=10)
    assert rec.status=='incomplete' and rec.frames[0]['sequence']==2
    assert decode_json((rec.folder/'session-report.json').read_bytes())['error']=='camera disconnected'


def test_p2_dispatch_is_exclusive_cancel_keeps_tracking_and_stop_wins(monkeypatch):
    from types import SimpleNamespace as NS
    from robot_learning_workbench.robot import p2_video, real_sim
    calls = []
    class Recording:
        def __init__(self, plan):
            calls.append('record')
            self.status = 'recording'
            self.worker = NS(is_alive=lambda:self.status=='recording')
        def finish(self,status,reason=''):
            calls.append(('finish',status))
            self.status = status
    monkeypatch.setattr(p2_video,'TeleopRecording',Recording)
    session = real_sim.RealSimSession.__new__(real_sim.RealSimSession)
    session.seen = set()
    session.terminal = session.closing = False
    session.plan = object()
    session.capture_queue = NS(jobs=[],render_error=None)
    session.renderer = NS(correction_enabled=True,last_live={'id':'frame'})
    session.state = 'TELEOP_ACTIVE'
    session.teleoperation = NS(active=True, cancelled=lambda:False)
    session.cameras = {'side':NS(error=None),'wrist':NS(error=None)}
    session.control = NS(request_stop=lambda:calls.append('request_stop'),stop=lambda:calls.append('stop'))
    session.collect_control = lambda:None
    session.emit = lambda **kw:None
    acks = {}
    session.ack = lambda cmd,status='completed',reason=None:acks.update({cmd['command_id']:status})
    def cmd(n,kind='p2_start'):
        return dict(command_id=str(n),kind=kind,payload={})
    session.dispatch([cmd(1)])
    assert acks['1']=='rejected' and not calls
    session.renderer.correction_enabled = False
    session.dispatch([cmd(2),cmd(2),cmd(3),cmd(4,'p2_cancel')])
    assert acks['2']==acks['4']=='completed' and acks['3']=='rejected'
    assert calls==['record',('finish','cancelled')] and session.state=='TELEOP_ACTIVE'
    session.dispatch([cmd(8),cmd(9,'p2_stop'),cmd(10,'p2_stop')])
    assert calls[-2:]==['record',('finish','completed')] and session.state=='TELEOP_ACTIVE'
    assert acks['9']=='completed' and acks['10']=='rejected'
    session.dispatch([cmd(11)])
    session.cameras['wrist'].error = 'disconnected'
    session.dispatch([cmd(12,'p2_stop')])
    assert acks['12']=='rejected' and calls[-1]==('finish','incomplete')
    session.dispatch([cmd(13)])
    assert acks['13']=='rejected'
    session.cameras['wrist'].error = None
    session.dispatch([cmd(5)])
    session.dispatch([cmd(6),cmd(7,'teleop_stop')])
    assert calls[-3:]==['request_stop','stop',('finish','cancelled')]
    assert session.state=='OBSERVING' and acks['6']=='rejected'


def test_scene_calibration_names_and_explicit_disable(tmp_path):
    from scene_contract.effective_calibration import scene_correction
    from robot_learning_workbench.robot.effective_profile import resolve_scene_profile

    row = {'path': 'real_sim_calibration.json', 'sha256': 'a'*64}
    selected = dict(roles={'follower': {}}, effective={'profile_name': 'approved'}, effective_sha256=row['sha256'])
    snap = scene_correction([row])
    assert scene_correction([]) is None
    assert resolve_scene_profile(tmp_path, None, snap, selected=selected) == (tmp_path/row['path'], 'scene', row['sha256'])
    assert resolve_scene_profile(tmp_path, None, snap, selected=selected, enabled=False) is None
    with pytest.raises(ValueError, match='중복'):
        scene_correction([row, row])


def test_hardware_list_reads_only_current_header(tmp_path):
    import json
    from scene_contract.calibration_set import HARDWARE_FILENAME, SCHEMA, calibration_summary, read_set
    from scene_contract.so101 import JOINTS
    config = tmp_path/'devices/arm/capture.yaml'
    config.parent.mkdir(parents=True)
    master = tmp_path/'calibration/arm/r001'/HARDWARE_FILENAME
    master.parent.mkdir(parents=True)
    ref = dict(path='../../calibration/arm/r001/'+HARDWARE_FILENAME,
               set_id='arm', revision='r001', sha256='0'*64)
    config.write_text(json.dumps(dict(calibration_set=ref)))
    master.write_text(json.dumps(dict(schema=SCHEMA, set_id='arm', revision='r001', joint_order=list(JOINTS),
        coordinates='real_model_rad', units='rad', command='absolute_position', physical_verified=False,
        roles=dict(follower={}), effective_sha256=None)))
    assert calibration_summary(config) == dict(roles=('follower',), revision='r001', effective=False)
    with pytest.raises(ValueError):
        read_set(config)
    master.unlink()
    with pytest.raises(ValueError):
        calibration_summary(config)


def test_recording_refit_uses_same_frames_and_preserves_holdout(tmp_path):
    from robot_learning_workbench.robot.recording_refit import _rows
    from types import SimpleNamespace

    frames = [dict(q=[i*.04]*6, wrist=dict(frame=i)) for i in range(30)]
    fit, held = [1,3,5,7,9,13], [21,23,27]
    side = {i:('side',i) for i in fit + held}
    wrist = {i:('wrist',i) for i in fit + held}
    inputs = (dict(frames=frames), 'digest', SimpleNamespace(), fit, held, side, {}, [])
    approved = dict(fit=fit, report_sha256='digest')
    rows = _rows(tmp_path,inputs,wrist,approved)
    assert [int(r['id']) for r in rows if r['holdout']] == held
    assert [r['q'] for r in rows] == [[frames[i]['q']]*2 for i in fit+held]
    assert [(r['side'],r['wrist']) for r in rows] == [(side[i],wrist[i]) for i in fit+held]
    with pytest.raises(ValueError):
        _rows(tmp_path,inputs,wrist,dict(approved, fit=fit[:-1]+held[:1]))
    with pytest.raises(ValueError):
        _rows(tmp_path,inputs,wrist,dict(approved, report_sha256='other'))
    frames[held[0]]['wrist']['frame'] += 1
    with pytest.raises(ValueError):
        _rows(tmp_path,inputs,wrist,None)

def test_real_sim_review_uses_only_approved_fit_frames(tmp_path):
    """Exercise the actual preview, local solver seed and consent boundary without services."""
    from unittest.mock import patch
    from types import SimpleNamespace
    from robot_learning_workbench.robot import pose_render, recording_refit as refit
    from real2sim_builder import codex_cli
    from robot_learning_workbench.ui.session_operations import execute

    folder = tmp_path/'recordings'/'test'
    folder.mkdir(parents=True)
    source = folder/'session-report.json'
    source.write_bytes(b'{}')
    data = dict(scene={'revision':'initial'},excluded={})
    view = SimpleNamespace(package=SimpleNamespace(root=tmp_path/'scenes'/'test'/'exports'/'initial'))
    verified = data, refit.file_sha256(source), view
    fit, held = list(range(6)), list(range(6,9))
    rgb = {i: np.full((480,640,3), i+1 if i<6 else 210, dtype=np.uint8) for i in range(9)}
    q = np.zeros((9,6))
    q[:,0] = np.arange(9)*.01
    inputs = (*verified,fit,held,rgb,rgb,q,rgb)
    calls = []
    def callback(project,folder,inputs,wrist,assistance,check):
        return assistance
    def project(renderer,camera,pose):
        return np.column_stack((150. + np.arange(6)*30 + pose*200, np.full(6,120.)))
    def read_image(path, model, *, fit, authorized_sha256, **kwargs):
        from PIL import Image
        with Image.open(path) as sheet:
            assert sheet.size == (800,326*6)
            assert [sheet.getpixel((12,40+326*i))[0] for i in range(6)] == list(range(1,7))
        assert refit.file_sha256(path)==authorized_sha256
        calls.append(list(fit))
        points = []
        for i in fit:
            xy=project(None,None,q[i])
            xy[2,0]+=4
            points.append((xy/[.64,.48]).tolist())
        return dict(usable=True, reason='ok', joints=points,confidence=[[1]*6 for i in fit],alignment='consistent')
    args = dict(project=str(tmp_path),scene='initial',recording=str(folder))
    model = dict(slug='image-fixture',input_modalities=['image'])
    renderer = SimpleNamespace(render=lambda q: {'sim_cameras':{'side':{}}},close=lambda:None)
    with (patch.object(refit,'recording_inputs',return_value=(None,folder,verified)),
          patch.object(refit,'_solve',side_effect=callback),
          patch.object(refit,'_analysis_inputs',return_value=inputs),
          patch.object(pose_render,'create_pose_renderer',return_value=renderer),
          patch.object(refit,'_project',side_effect=project),
          patch.object(codex_cli,'cached_models',return_value=[model]),
          patch.object(codex_cli,'snapshot',side_effect=AssertionError('unexpected CLI call')),
          patch.object(refit,'_codex',side_effect=read_image)):
        preview=execute('session_refine_preview',args)
        request = dict(args,**preview,model=None)
        assert preview['models']==['image-fixture'] and not calls
        assert {p.name for p in folder.iterdir()} == {'session-report.json','preview.png'}
        assert execute('session_refine_scene',request) is None and not calls
        assert not Path(preview['sheet']).exists()
        request.update(execute('session_refine_preview',args))
        request['model']='image-fixture'
        sheet=Path(preview['sheet'])
        original=sheet.read_bytes()
        sheet.write_bytes(b'changed')
        with pytest.raises(ValueError,match='변경'):
            execute('session_refine_scene',request)
        assert not calls
        sheet.write_bytes(original)
        # Even a byte-identical replacement requires a new preview.
        replacement = execute('session_refine_preview',args)
        with pytest.raises(ValueError,match='변경'):
            execute('session_refine_scene',request)
        assert not calls
        request.update(replacement)
        seed=execute('session_refine_scene',request)
        assert [p.name for p in folder.iterdir()] == ['session-report.json']
        assert calls==[fit] and seed['fit']==fit and seed['observations']==6
        assert abs(seed['seed'][2]-.02)<.001 and max(np.abs(seed['seed']))<=.15
        assert not set(held)&set(seed['fit'])
        with pytest.raises(ValueError,match='변경'):
            execute('session_refine_scene',request)
        with patch.object(refit,'_analysis_inputs',side_effect=ValueError('유효 영상 쌍 5/18')):
            rejected = execute('session_refine_preview',args)
        assert rejected['status']=='NEEDS_REVIEW' and not rejected['scene']
        assert '5/18' in Path(rejected['report']).read_text()
        assert not sheet.exists()
        assert calls==[fit]


def test_recording_refit_keeps_only_latest_report_and_two_overlays(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import patch
    from real2sim_builder import export
    from real2sim_builder.calibration import markerless
    from robot_learning_workbench.robot import recording_refit as refit
    from scene_contract.package import FileEntry

    project = Project.create(tmp_path/'scenes', 'synthetic')
    initial = project.root/'exports'/'initial'
    authored = initial/'authored_scene.json'
    write(authored, {'name':'original'})
    record = tmp_path/'recordings'/'take_1'
    streams = ['side','sim_side','wrist','sim_wrist']
    frames = [dict(q=[i*.04]*6, wrist=dict(frame=i)) for i in range(9)]
    selected = {'revision':'r002'}
    data = dict(source='teleop', session_id=record.name, streams=streams, frames=frames,
                scene={'revision':'initial'}, paths={'scene':str(initial/'scene.json')},
                calibration_set=selected, videos={})
    report = record/'session-report.json'
    write(report, data)
    package = SimpleNamespace(root=initial, scene={'validation':{'calibration_set':selected}},
        files=[FileEntry(authored.name, authored.stat().st_size, file_sha256(authored))])
    verified = (data, file_sha256(report), SimpleNamespace(package=package, verify=lambda:None))
    rgb = {i:i for i in range(9)}
    inputs = (*verified, list(range(6)), [6,7,8], rgb, {}, [], rgb)
    caches = []

    def solve(scene, root, temp, rows, *, assistance=None):
        assert root == initial and [r['id'] for r in rows if r['holdout']] == ['6','7','8']
        caches.append(temp)
        write(temp/'optimizer'/'scratch.json', {'iteration':len(caches)})
        overlays = dict(before='holdout-before.png', after='holdout-after.png')
        for name in overlays.values():
            (temp/name).write_bytes(bytes([len(caches)]))
        if len(caches) == 1:
            return None, dict(status='NO_VALIDATED_GAIN', overlays=overlays)
        fit = dict(inverse_approved=False, profile={'offset_rad':[.01]*5})
        return scene, dict(status='FORWARD_ONLY', overlays=overlays, scene_fit=fit)

    with (patch.object(markerless,'fit_recorded_scene', side_effect=solve),
          patch.object(export,'publish_recording_revision', return_value=initial.parent/'refined') as publish):
        first = refit._solve(project,record,inputs[:-1],rgb,None,lambda:None)
        assert first['status']=='NO_VALIDATED_GAIN' and not publish.called
        final = refit._solve(project,record,inputs[:-1],rgb,None,lambda:None)
        assert final['status']=='PUBLISHED' and publish.call_count==1
    assert all(not temp.exists() for temp in caches)
    assert {p.name for p in record.iterdir()} == {'session-report.json','refinement.html'}
    assert file_sha256(report)==verified[1] and read(authored)=={'name':'original'}
    html = (record/'refinement.html').read_text()
    assert html.count('data:image/png;base64,Ag==') == 2
    assert 'AQ==' not in html and '실물 역변환 미승인' in html and '새 Scene 발행' in html
