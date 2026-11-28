"""Device profile restoration, Sim-only consumption and B-10 replay."""
import copy
from pathlib import Path
from types import SimpleNamespace
import time

import numpy as np
import pytest

from real2sim_builder.agent_workspace import bind_device_joint_calibration, freeze_inputs
from real2sim_builder.capture import observation_scene
from real2sim_builder.export import export_revision
from real2sim_builder.files import read, sha, write
from robot_learning_workbench.robot.calibration import EffectiveJointCalibration, JOINTS
from robot_learning_workbench.robot.effective_profile import (
    DeviceJointAdapter, approve_device_profile, configuration_mapping, load_device_profile)
from robot_learning_workbench.robot.registration import bind_configuration, bound_configuration
from robot_learning_workbench.robot.render_transport import RenderProcess
from robot_learning_workbench.ui.session_operations import real_sim_setup
from test_native_reconstruction_execution import native_project


def test_device_profile_flows_from_binding_to_candidate_export_and_worker(tmp_path):
    from real2sim_builder.calibration.geometry import link_transforms
    from real2sim_builder.scene import local_path
    from robot_learning_workbench.run import _command

    _, project, mapping = native_project(tmp_path)
    workspace = project.workspace
    scene = project.scene
    scene['cameras'][1]['distortion']['value'] = [.12,0.,0.,0.,0.]
    urdf = local_path(project.root, scene['robot_model']['path'])
    device = workspace / 'devices/so-101-device'
    config = device / 'capture.yaml'
    write(device/'follower_precision.json', mapping['profile'])
    write(config, {'inputs':{'calibration_profile':'follower_precision.json',
                             'robot_model':str(urdf), 'device_profile':'follower.json',
                             'camera_config':'cameras.json'},
                   'execution':{'device_source':'memory'}})
    bind_configuration(project.root, config, workspace)
    fit = EffectiveJointCalibration(offset_rad=(.05,.03,0.,0.,0.), sag_rad_per_nm=(0.,-.06,-.03,0.,0.),
                                    urdf_sha256=sha(urdf), mapping_sha256=mapping['sha256'],
                                    base_delta=(.001,0,0,0,0,0))
    fit_path = tmp_path/'fit.json'
    fit.save(fit_path)
    path = approve_device_profile(config, fit_path, urdf, profile_name='B-10')
    assert bound_configuration(project.root, workspace)==config
    assert load_device_profile(path)['profile']['base_delta']==[0.]*6
    phone_only = {}
    assert bind_device_joint_calibration(project, phone_only) is None
    assert phone_only['reconstruction_state']['device_joint_calibration'] == read(path)
    assert bind_device_joint_calibration(project, scene) is None
    context = {'training_ids':[], 'comparison_ids':[], 'input_image_ids':[]}
    freeze_inputs(project, scene, context, tmp_path/'work', {})
    assert read(tmp_path/'work/inputs/effective_calibration.json') == read(path)
    measured = dict(zip(JOINTS, [.08,.03,-.04,.05,.11,0.]))
    names = scene['robot_model']['joint_names']
    sample = dict(session_id='capture', eligible=True, joint_names=names, q_measured=[measured[n] for n in names])
    original = copy.deepcopy(sample)
    adapter = DeviceJointAdapter(read(path), urdf, np.eye(4), mapping)
    q = list(measured.values())
    expected = adapter.apply(q)
    assert not np.array_equal(expected,q)
    posed = observation_scene(scene, sample, project.root, complete=False)
    for name, pose in link_transforms(urdf, dict(zip(JOINTS, expected))).items():
        np.testing.assert_allclose(posed['frames']['robot_link_'+name]['transform']['value'],pose)
    assert sample == original
    project.save_scene(scene)
    write(project.root/'working/validation/report.json', dict(passed=False,input_signature=project.signature()))
    package = project.root/'exports/device-calibration'
    export_revision(project, destination=package, allow_unvalidated=True, native_options={'initial_joint_rad':[0.]*6})
    assert read(package/path.name)==read(path)
    entry = next(f for f in read(package/'manifest.json')['files'] if f['path']==path.name)
    assert entry['sha256']==sha(package/path.name)
    setup = real_sim_setup(workspace, project.root, package/'scene.json', 'mujoco')
    assert setup['joint_correction']=={'available':True,'enabled':True,'name':'B-10'}
    assert setup['recipe']['inputs']['device_effective_calibration']==str(path)
    settings = Path(setup['recipe']['inputs']['engine_config'])
    registered = read(project.root/'project.yaml')['execution_packages'][0]
    plan = SimpleNamespace(engine='mujoco', output_path=tmp_path/'worker',
                           scene_identity={k:registered[k] for k in ('scene_id','revision','manifest_sha256')},
                           effective_settings={'execution':{}}, resolved_inputs={
                               'scene':{'path':str(package/'scene.json')},
                               'engine_config':{'path':str(settings),'files':{settings.name:sha(settings)}},
                               'device_effective_calibration':{'path':str(path),'files':{path.name:sha(path)}}})
    plan.output_path.mkdir()
    worker = RenderProcess(plan, mapping)

    def frame():
        worker.observe(q)
        old = worker.last_live
        deadline = time.monotonic()+20
        while worker.last_live is old:
            worker.poll()
            assert time.monotonic()<deadline
            time.sleep(.01)
        return worker.last_live

    try:
        enabled = frame()
        assert worker.ready['joint_correction']=={'available':True,'name':'B-10'}
        np.testing.assert_allclose(enabled['applied_sim_joint_rad'],expected)
        command = _command({'kind':'sim_joint_correction','command_id':'off','payload':{'enabled':False}})
        worker.set_correction(command['payload']['enabled'])
        disabled = frame()
        assert disabled['applied_sim_joint_rad']==disabled['measured_q_rad']==enabled['measured_q_rad']==q
        assert enabled['sim_cameras']['side']==disabled['sim_cameras']['side']
        assert enabled['sim_cameras']['wrist']!=disabled['sim_cameras']['wrist']
        assert disabled['comparison_projection']==enabled['comparison_projection']
        assert 'effective_joint_rad' not in disabled and sample==original and list(measured.values())==q
    finally:
        worker.close()
    replacement = approve_device_profile(config, fit_path, urdf, profile_name='New approved profile')
    assert real_sim_setup(workspace, project.root, package/'scene.json', 'mujoco')['joint_correction']['name']=='New approved profile'
    assert read(package/path.name)['profile_name']=='B-10' and replacement==path


def test_device_correction_only_toggles_sim_and_preserves_saved_raw_q(tmp_path):
    from robot_learning_workbench.recipe import read_recipe, prepare_recipe
    from robot_learning_workbench.robot.calibration import execution_urdf
    from robot_learning_workbench.robot.real_sim import RealSimSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_real_sim_observation import observation_recipe

    recipe, project, data = observation_recipe(tmp_path)
    initial = prepare_recipe(read_recipe(recipe))
    configuration = tmp_path/'devices/so-101-device/capture.yaml'
    write(configuration, {'inputs':data['inputs']})
    mapping = configuration_mapping(configuration)
    urdf = execution_urdf(initial.scene)
    profile = EffectiveJointCalibration(offset_rad=(.03,.02,0.,0.,0.),
        urdf_sha256=sha(urdf), mapping_sha256=mapping['sha256'])
    source = tmp_path/'fit.json'
    profile.save(source)
    path = approve_device_profile(configuration, source, urdf, profile_name='B-10')
    data['inputs']['device_effective_calibration'] = str(path)
    write(recipe, data)
    plan = prepare_recipe(read_recipe(recipe))
    devices, cameras, _ = construct(plan)
    plan.output_path.mkdir()

    def forbidden(*_args, **_kwargs):
        pytest.fail('Sim correction must never issue a Follower register write')

    devices['follower'].bus.write = devices['follower'].bus.sync_write = forbidden
    session = RealSimSession(plan, devices, cameras, events=lambda _:None)

    def wait_for(predicate):
        deadline = time.monotonic()+20
        while not predicate():
            session.observe()
            assert time.monotonic()<deadline
            time.sleep(.02)

    try:
        session.connect()
        wait_for(lambda:session.state=='OBSERVING')
        frame = session.renderer.last_live
        measured = frame['measured_q_rad']
        assert frame['sync_mode']=='effective_joint'
        assert frame['applied_sim_joint_rad']!=measured
        session.dispatch([{'kind':'session_snapshot','command_id':'corrected','payload':{}},
                          {'kind':'sim_joint_correction','command_id':'off','payload':{'enabled':False}}])
        wait_for(lambda:len(session.snapshots)==1)
        shot = Path(session.snapshots[0]['path'])
        pair = read(shot/'pair.json')
        assert pair['sync_mode']=='effective_joint'
        assert pair['measured_q_rad']==read(shot/'state.json')['q_measured']==measured
        assert read(shot/'state.json')['q_command'] is None
        wait_for(lambda:'effective_joint_rad' not in session.renderer.last_live)
        assert session.renderer.last_live['applied_sim_joint_rad']==measured
    finally:
        session.close()


def test_real_sim_qt_shows_and_toggles_device_profile(tmp_path):
    from test_ui_restoration import qt

    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app=QApplication([])
page=RealSimPage('/no/worker','modules',Path(sys.argv[1]))
sent=[]
page.client.running=True
page.client.send=lambda kind,payload=None:sent.append((kind,payload))
page.update_progress({'session_state':'TELEOP_ACTIVE','teleop_active':True,
                      'joint_correction':{'available':True,'enabled':True,'name':'b10_visual_calibration'}})
assert page.correction_toggle.isEnabled() and page.correction_toggle.isChecked()
assert 'B-10' in page.correction_status.text()
page.correction_toggle.click()
assert sent==[('sim_joint_correction',{'enabled':False})]
page.update_progress({'joint_correction':{'available':True,'enabled':False,'name':'b10_visual_calibration'}})
assert not page.correction_toggle.isChecked() and '꺼짐' in page.correction_status.text()
page.client.running=False
''',tmp_path)


def test_local_b10_real_replay_and_adapter_latency(tmp_path, record_property):
    runs = Path(__file__).resolve().parents[2]/'workbench_runs'
    project = runs/'scenes/scene-pickplace-colorblock'
    source = project/'scratch/agent/auto_005/evidence/b10_visual_calibration/attempt_001/artifacts'
    configuration = runs/'devices/so-101-device/capture.yaml'
    paths = [source/'effective_calibration.json',source/'b10_result.json',source/'calibrated_scene.yaml',
             configuration]
    if not all(path.is_file() for path in paths):
        pytest.skip('Saved auto_005 and so-101-device evidence is local')
    before = [sha(path) for path in paths]
    scene = read(source/'calibrated_scene.yaml')
    current = read(source/'b10_result.json')
    mapping = configuration_mapping(configuration)
    isolated = tmp_path/'devices/so-101-device/capture.yaml'
    config = read(configuration)
    config['inputs'] = {k:str((configuration.parent/v).resolve()) for k,v in config['inputs'].items()}
    write(isolated, config)
    urdf = project/scene['robot_model']['path']
    target = approve_device_profile(isolated, paths[0], urdf, profile_name='b10_visual_calibration',
        source_candidate='auto_005', fit_mean_px=current['fitted']['mean'], loo_mean_px=current['leave_one_pose_out']['mean'])
    model = Path(config['inputs']['robot_model'])
    adapter = DeviceJointAdapter(load_device_profile(target), model,
                                 scene['frames']['robot_base']['transform']['value'], mapping)
    rows = current['replayed']
    assert len(rows)>=10
    measured = [row['measured_rad'] for row in rows]
    for index, row in enumerate(rows):
        original = measured[index].copy()
        np.testing.assert_allclose(adapter.apply(measured[index]), row['simulation_rad'], atol=1e-12, rtol=0)
        assert adapter.apply(measured[index], enabled=False).tolist()==measured[index]==original
    timings = []
    for _ in range(100):
        for q in measured:
            start = time.perf_counter_ns()
            adapter.apply(q)
            timings.append((time.perf_counter_ns()-start)/1e6)
    record_property('adapter_p50_ms',float(np.median(timings)))
    record_property('adapter_p95_ms',float(np.percentile(timings,95)))
    record_property('adapter_max_ms',max(timings))
    assert [sha(path) for path in paths]==before
