"""Offline trajectory and dynamic-identification tests."""
import json
import numpy as np
import pytest


def test_system_id_prefers_manifest_p2_over_newer_local_profile(tmp_path):
    from adapters.system_id.mujoco_replay import load_rig
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import read, sha, write
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration
    from robot_learning_workbench.robot.effective_profile import approve_device_profile
    from test_native_reconstruction_execution import native_project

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


def test_native_geometry_guard_checks_between_clear_endpoints():
    import mujoco
    from adapters.system_id.mujoco_replay import Clearance

    model = mujoco.MjModel.from_xml_string('''
    <mujoco><worldbody>
      <geom name="obstacle" type="sphere" size=".02" pos="0 .2 0"/>
      <body name="base"><body name="link"><joint name="spin" axis="0 0 1"/>
        <geom name="link" type="sphere" size=".02" pos=".2 0 0"/>
      </body></body>
    </worldbody></mujoco>''')
    check = Clearance(model, model.body('base').id)
    assert check.sweep([0], np.array([[1.2]]))['min_clearance_lower_bound_m'] > .01
    assert check.sweep([0], np.array([[1.9]]))['min_clearance_lower_bound_m'] > .01
    with pytest.raises(ValueError, match='Collision clearance .*obstacle'):
        check.sweep([0], np.array([[1.2], [1.9]]))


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
