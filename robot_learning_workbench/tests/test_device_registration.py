from pathlib import Path
import json
import pytest


def test_usb_resolution_requires_unique_serial_identity_not_tty_number(tmp_path):
    from robot_learning_workbench.robot.registration import resolve_serial
    inventory=[{'path':'/dev/ttyACM7','serial':'leader123','vid':6790,'pid':21972},{'path':'/dev/ttyACM3','serial':'follower456','vid':6790,'pid':21972}]
    assert resolve_serial({'serial':'leader123','vid':6790,'pid':21972},inventory)=='/dev/ttyACM7'
    with pytest.raises(ValueError,match='identity|Identity'):resolve_serial({'serial':'missing'},inventory)
    with pytest.raises(ValueError,match='ambiguous|unique'):resolve_serial({'serial':'leader123'},inventory+[inventory[0]])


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
    from test_precision_calibration import bound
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
