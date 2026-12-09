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
from robot_learning_workbench.robot.precision import PrecisionSession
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
    assert not Path(spec['calibration_path']).exists()  # User must perform official calibration, never invented.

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
    first = execute('session_new_project', {'directory': str(tmp_path/'scenes'), 'name': 'First'})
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
    assert third['configuration_path'] == str(default)

def test_basic_save_keeps_existing_binding_and_named_copy_reuses_calibration(tmp_path):
    from real2sim_builder.files import read, write
    from robot_learning_workbench.robot.registration import configure_selected
    from robot_learning_workbench.ui.session_operations import execute
    from dataclasses import asdict
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    saved, choices = _owned_camera_pair(tmp_path)
    b10 = saved.parent/'effective_calibration.json'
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
    profile = read(clone.parent/b10.name)
    assert profile['device_id'] == clone.parent.name and profile['profile'] == read(b10)['profile']
    assert b10.read_bytes() == original[1]


# Experiment evidence

def test_active_p2_round_trip_on_saved_capture_poses(record_property):
    from real2sim_builder.files import read, sha
    from robot_learning_workbench.robot.calibration import mapper_from_metadata
    from robot_learning_workbench.robot.effective_profile import DeviceJointAdapter, RealPolicyCalibrationAdapter, load_device_profile

    runs = Path(__file__).resolve().parents[2] / 'workbench_runs'
    session = runs / 'scenes/colorblock-pickplace/input/captures/session_20261130_05'
    profile_path = runs / 'devices/so-101-device/effective_calibration.json'
    states = sorted(session.glob('capture_*/state.json'))
    if not states or not profile_path.is_file():
        pytest.skip('Active P2 and saved poses are local workspace evidence')
    manifest = read(states[0].parent / 'capture_manifest.yaml')
    model = states[0].parent / manifest['robot']['path']
    protected = [profile_path, model, *states]
    original = [sha(path) for path in protected]
    profile = load_device_profile(profile_path)
    mapper = mapper_from_metadata(manifest['joint_mapping'])
    assert profile['profile_name'] == 'P2'
    adapter = RealPolicyCalibrationAdapter(
        DeviceJointAdapter(profile, model, np.eye(4), mapper.metadata()), mapper)
    measured = np.array([read(path)['q_measured'] for path in states])
    bounded = measured.clip(*adapter.limits.T)
    recovered = np.array([adapter.sim_to_real(adapter.real_to_sim(q)) for q in measured])
    error = float(np.max(np.abs(recovered - bounded)))
    assert error < 1e-5
    np.testing.assert_allclose(adapter.sim_to_real(np.full(6, 10.)), adapter.limits[:, 1])
    assert [sha(path) for path in protected] == original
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

def test_applied_role_contract_is_distinct_from_historical_requested(tmp_path):
    from robot_learning_workbench.data.lerobot import control_contract
    from robot_learning_workbench.data.native import load_catalog
    from dataclasses import replace
    from pathlib import Path
    root=Path(__file__).resolve().parents[2]
    old=load_catalog(root/'docs/evidence/random-placement/release/mujoco-fixed')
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

def test_resume_cannot_reinterpret_historical_requested_as_applied(tmp_path):
    from pathlib import Path
    from robot_learning_workbench.data.native import load_catalog,resume_to,DataError
    old=Path(__file__).resolve().parents[2]/'docs/evidence/random-placement/release/mujoco-fixed'
    execution=load_catalog(old).execution
    changed={**execution,'recording':{**execution['recording'],'position_target_policy':'saturation_inward_v1','joint_targets_role':'applied'}}
    with pytest.raises(DataError) as error:resume_to(old,tmp_path/'changed',changed)
    assert error.value.code=='RESUME_INCOMPATIBLE' and not (tmp_path/'changed').exists()


# Precision calibration

ROOT=Path(__file__).resolve().parents[2]

B03=ROOT/'docs/evidence/b03'

INV=json.loads((B03/'inventory.json').read_text())

OLD=ROOT/'docs/evidence/b01/runspace/soarm101_lab/outputs/b01_historical_models/3b676464eb11410752707021f9d07b988439b46e37d5605cdbfe9508de14e5dd.urdf'

REFERENCE=ROOT/'docs/evidence/b01/runspace/soarm101_lab'

CURRENT=REFERENCE/'outputs/real2sim/environments/scene2_builder/v8/assets/SO101/urdf/so101_isaaclab.urdf'

for _role,_record in INV['roles'].items():
    _record['profile_path']=str(REFERENCE/'outputs/real2sim/joint_calibration'/_role/'profiles'/Path(_record['profile_path']).name)

def device_profile_fixture(directory,role,*,port=None):
    """Frozen device metadata with checkout-owned calibration; never hardware IO."""
    record=json.loads((ROOT/'docs/evidence/hardware-read-gripper'/(role+'-device.json')).read_text())
    profile=json.loads(Path(INV['roles'][role]['profile_path']).read_text())
    fields=('id','drive_mode','homing_offset','range_min','range_max')
    values={name:{key:profile['joints'][name]['motor']['calibration'][key]for key in fields}for name in c.JOINTS}
    formatted=json.dumps(values,indent=4)
    candidates=[formatted.encode(),(formatted+'\n').encode()]
    data=next((value for value in candidates if hashlib.sha256(value).hexdigest()==profile['identity']['calibration_sha256']),None)
    if data is None:raise ValueError('Frozen test calibration metadata does not reconstruct its expected hash')
    folder=directory/(role+'-sdk-calibration');folder.mkdir(exist_ok=True)
    calibration=folder/Path(record['calibration_path']).name;calibration.write_bytes(data)
    record['calibration_path']=str(calibration)
    record['sdk']['calibration_dir']=str(calibration.parent)
    if port is not None:
        record['sdk']['port'] = str(port)
    path=directory/(role+'-device.json');path.write_text(json.dumps(record));return str(path)

def fake_device_inputs(directory, role):
    """Return a device and Precision profile bound to the same test-local port."""
    port = (directory / f'{role}-mock-port').resolve()
    device_path = device_profile_fixture(directory, role, port=port)
    profile = json.loads(Path(INV['roles'][role]['profile_path']).read_text())
    profile['identity']['port'] = str(port)
    profile_path = directory / f'{role}-precision.json'
    profile_path.write_text(json.dumps(profile))
    return device_path, str(profile_path)

def bound(role):
    saved=json.loads(Path(INV['roles'][role]['profile_path']).read_text())
    effective=c.profile_for_model(saved,INV['roles'][role]['effective_model_sha256'],source_model=OLD.read_bytes(),execution_model=CURRENT.read_bytes())
    return saved,c.PrecisionMapper(effective)

@pytest.mark.parametrize('role',['leader','follower'])
def test_b03_sixty_samples_and_mapping_identity_exact(role):
    saved,mapper=bound(role); before=copy.deepcopy(saved)
    rows=json.loads((B03/'calibration-probes.json').read_text())['roles'][role]
    for fraction in (.05,.25,.5,.75,.95):
        selected=[s for s in rows['samples'] if s['fraction']==fraction]
        q={s['joint']:s['requested_rad'] for s in selected}
        native=mapper.urdf_to_calibrated(q); measured=mapper.calibrated_to_urdf(native)
        assert list(measured)==list(c.JOINTS)
        for s in selected:
            assert measured[s['joint']]==s['actual_rad']
            assert c.raw_from_native(native[s['joint']],mapper.profile['joints'][s['joint']]['motor'])==s['raw']
    assert saved==before
    assert mapper.metadata()['sha256']==INV['roles'][role]['mapping_sha256']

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
    meta={**m.profile,'joints':{'shoulder_pan':reviewed}}
    c.PrecisionMapper(meta)
    meta=copy.deepcopy(meta);meta['joints']['shoulder_pan']['anchor_raw']+=1
    with pytest.raises(ValueError):c.PrecisionMapper(meta)

def test_review_revision_preserves_original_and_never_claims_physical_accuracy(tmp_path):
    profile=Path(INV['roles']['follower']['profile_path']);original=profile.read_bytes()
    target=tmp_path/'reviewed.json'
    result=c.review_revision(profile,target)
    saved=c.load_profile(target)
    assert result['physical_verified'] is False and saved['physical_verified'] is False
    assert saved['parent_sha256']==hashlib.sha256(original).hexdigest()
    assert profile.read_bytes()==original and all(e['status']=='REVIEWED_MANUAL'for e in saved['joints'].values())
    assert result['new_independent_reference'] is False
    with pytest.raises(FileExistsError):c.review_revision(profile,target)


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
    session = PrecisionSession(workspace, configuration, 'follower', model, device, events=lambda event: None)
    references = [
        {'joint': 'shoulder_pan', 'raw': raw, 'angle_rad': angle, 'split': split,
         'calibration_hash': device.identity['calibration_sha256']}
        for raw, angle, split in ((1500, 0., 'train'), (2500, math.pi / 2, 'train'))
    ]
    if status == 'VALIDATED_MANUAL':
        references.append({**references[0], 'raw': 2000, 'angle_rad': math.pi / 4, 'split': 'validation'})
    candidate = session.calculate('shoulder_pan', references)
    assert candidate['status'] == 'CALIBRATED_MANUAL' and candidate['physical_verified'] is False
    if status == 'REVIEWED_MANUAL':
        candidate = review_joint(candidate)
    elif status == 'VALIDATED_MANUAL':
        candidate = validate_joint(candidate)
    session.candidates['shoulder_pan'] = candidate
    path = workspace / 'calibration' / 'manual.json'
    result = session.save(str(path), False)
    profile = load_profile(path, expected_sha256=result['sha256'], role='follower', identity=device.identity)
    assert result['automatically_applied'] and result['physical_verified'] is False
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
    native = dict.fromkeys(JOINTS, 0.)
    native['shoulder_pan'] = native_from_raw(2000, mapping['profile']['joints']['shoulder_pan']['motor'])
    stability = capture.Stability()
    history = []
    for timestamp in range(300_000_000, 1_000_000_001, 100_000_000):
        stability.add(timestamp, native)
        history.append({'timestamp_ns': timestamp, 'native': dict(native)})
    packet = lambda timestamp: {'monotonic_ns': timestamp, 'unix_ns': timestamp + 1_000_000_000}
    state = {
        'joint_names': list(JOINTS), 'sim_joint_mapping': mapping,
        'physical_follower_measured_joint_state': native, 'measured_samples': history,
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
    pinned = output / 'effective_calibration.json'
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
    path=INV['roles']['follower']['profile_path'];before=file_sha256(path)
    result=execute({'operation':'precision_profile','arguments':{'path':path}})
    assert result['role']=='follower' and len(result['joints'])==6
    assert result['physical_verified'] is False and result['source_sha256']==before
    assert result['references'] and all('joint'in row and 'raw'in row for row in result['references'])
    assert file_sha256(path)==before
