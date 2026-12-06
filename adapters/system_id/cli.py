"""Plan and compare an SO-101 excitation entirely offline."""
import argparse
from pathlib import Path
import tempfile

import numpy as np

from robot_learning_workbench.data.native import atomic_json, file_sha256
from robot_learning_workbench.robot.calibration import JOINTS

from .analysis import compare_responses, held_target
from .mujoco_replay import load_rig, replay
from .records import LOG_SCHEMA, NANOSECONDS, PLAN_SCHEMA, SIM_SCHEMA, new_output, read_plan, read_telemetry
from .trajectory import JOINT_MARGIN, MAX_ACCELERATION, MAX_SPEED, SAMPLE_HZ, trajectory


def save_plan(args, rig):
    t, q = trajectory(args.neutral_rad, axis=JOINTS.index(args.axis), shape=args.shape,
                      amplitude=args.amplitude_rad)
    clearance = rig.preflight(q)
    payload = dict(schema=PLAN_SCHEMA, identity=rig.identity, joint_order=list(JOINTS),
                   joint_space='real_model_rad', axis=args.axis, shape=args.shape,
                   amplitude_rad=args.amplitude_rad, neutral_real_rad=args.neutral_rad,
                   timing='relative_to_start_ns', scope='offline_collision_preflight',
                   constraints={'sample_hz': SAMPLE_HZ, 'max_speed_rad_s': MAX_SPEED,
                                'max_acceleration_rad_s2': MAX_ACCELERATION, 'joint_margin_rad': JOINT_MARGIN,
                                **clearance},
                   commands=[{'time_ns': round(float(stamp)*NANOSECONDS), 'q_rad': row.tolist()}
                             for stamp, row in zip(t, q)])
    output = new_output(args.output, args.project, args.device.parent)
    output.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(output, payload, exclusive=True)


def make_synthetic(plan, plan_path, output, *, delay_ms, tau_ms, gain):
    from scipy.signal import StateSpace, lsim

    if not 0 <= delay_ms <= 500 or not 5 <= tau_ms <= 1000 or not .5 <= gain <= 1.25:
        raise ValueError('Synthetic delay, lag and gain are outside the test range')
    commands = plan['commands']
    tc = np.array([row['time_ns'] for row in commands])/NANOSECONDS
    q = np.array([row['q_rad'] for row in commands])
    t = np.arange(0., tc[-1], .02)
    fast_t = np.arange(0., tc[-1]+.001, .001)
    axis = JOINTS.index(plan['axis'])
    neutral = q[0]
    shifted = held_target(tc, q[:, axis]-neutral[axis], fast_t-delay_ms/1000)
    tau = tau_ms/1000
    system = StateSpace([[-1./tau]], [[gain/tau]], [[1.]], [[0.]])
    _, response, _ = lsim(system, U=shifted, T=fast_t, interp=False)
    measured = np.repeat(neutral[None], len(t), axis=0)
    measured[:, axis] += np.interp(t, fast_t, response)
    speed = np.gradient(measured, t, axis=0)
    log = dict(schema=LOG_SCHEMA, source='synthetic', clock='synthetic_monotonic_ns',
               trajectory_sha256=file_sha256(plan_path), joint_order=list(JOINTS), joint_space='real_model_rad',
               injection={'delay_ms': delay_ms, 'time_constant_ms': tau_ms, 'gain': gain},
               commands=commands, feedback=[dict(time_ns=round(float(stamp)*NANOSECONDS),
                                                 q_rad=position.tolist(), velocity_rad_s=velocity.tolist())
                                            for stamp, position, velocity in zip(t, measured, speed)])
    output.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(output, log, exclusive=True)


def run_comparison(args, rig, plan):
    from .report import save_report

    data, tc, raw_command, tf, raw_real, optional = read_telemetry(args.telemetry, args.plan, plan)
    output = new_output(args.output, args.project, args.device.parent, args.plan, args.telemetry)
    speed = optional.get('velocity_rad_s')
    # P2 currently has unit scale and zero sag, so its positional offset does
    # not change velocities. Initialize a quiet hold at the first measured pose.
    initial_velocity = speed['values'][0] if speed is not None and speed['available'][0] else np.zeros(6)
    if np.max(np.abs(initial_velocity)) > .10:
        raise ValueError('First measured velocity is too high for a quiet-start replay')
    virtual = replay(rig, tc, raw_command, tf, raw_real[0], initial_velocity)
    real = rig.map_positions(raw_real)
    result = compare_responses(tc, virtual['target_rad'], tf, real, virtual['q_rad'], shape=plan['shape'])
    result.update(schema='so101.system-id.report/1', identity=rig.identity, source=data['source'],
                  clock=data['clock'], excited_axis=plan['axis'], waveform=plan['shape'],
                  trajectory_sha256=file_sha256(args.plan), telemetry_sha256=file_sha256(args.telemetry),
                  n_feedback=len(tf), n_commands=len(tc), physics_timestep_s=virtual['physics_timestep_s'],
                  max_command_tick_delay_ms=virtual['max_command_tick_delay_ms'],
                  replay_min_sampled_clearance_lower_bound_m=virtual['replay_min_sampled_clearance_lower_bound_m'],
                  initial_state='first measured pose during the initial hold',
                  initial_velocity_source='recorded' if speed is not None and speed['available'][0] else 'quiet_hold_zero',
                  optional_feedback={key: {'rows': int(values['available'].sum()),
                                            'peak_abs_by_axis': np.max(np.abs(values['values']), axis=0).tolist()}
                                     for key, values in optional.items()})
    trace = dict(schema=SIM_SCHEMA, identity=rig.identity, time_base='nanoseconds_from_first_command',
                 joint_order=list(JOINTS), joint_space='p2_sim_model_rad',
                 commands=[dict(time_ns=round(float(stamp)*NANOSECONDS), q_target_real_rad=raw.tolist(),
                                q_target_sim_rad=target.tolist())
                           for stamp, raw, target in zip(tc, raw_command, virtual['target_rad'])],
                 samples=[dict(time_ns=round(float(stamp)*NANOSECONDS), q_rad=q.tolist(), velocity_rad_s=v.tolist())
                          for stamp, q, v in zip(tf, virtual['q_rad'], virtual['velocity_rad_s'])])
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.system-id-', dir=output.parent) as temp:
        stage = Path(temp)/'report'
        stage.mkdir()
        atomic_json(stage/'sim_replay.json', trace)
        save_report(stage, result, tc, virtual['target_rad'], tf, real, virtual['q_rad'])
        stage.rename(new_output(output))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--project', required=True, type=Path)
    common.add_argument('--revision', required=True)
    common.add_argument('--device', required=True, type=Path, help='Device capture.yaml')
    common.add_argument('--output', required=True, type=Path)
    commands = parser.add_subparsers(dest='command', required=True)
    generate = commands.add_parser('plan', parents=[common], help='preflight a low-amplitude single-axis trajectory')
    generate.add_argument('--axis', choices=JOINTS, required=True)
    generate.add_argument('--shape', choices=('step', 'ramp', 'sine'), required=True)
    generate.add_argument('--neutral-rad', type=float, nargs=6, required=True)
    generate.add_argument('--amplitude-rad', type=float, default=.025)
    fake = commands.add_parser('synthetic', parents=[common], help='make a delayed and damped simulation fixture')
    fake.add_argument('--plan', required=True, type=Path)
    fake.add_argument('--delay-ms', type=float, default=82.)
    fake.add_argument('--tau-ms', type=float, default=117.)
    fake.add_argument('--gain', type=float, default=.89)
    compare = commands.add_parser('compare', parents=[common], help='replay measured commands with MuJoCo')
    compare.add_argument('--plan', required=True, type=Path)
    compare.add_argument('--telemetry', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        rig = load_rig(args.project, args.revision, args.device)
        if args.command == 'plan':
            save_plan(args, rig)
        else:
            plan = read_plan(args.plan, rig)
            if args.command == 'synthetic':
                out = new_output(args.output, args.project, args.device.parent, args.plan)
                make_synthetic(plan, args.plan, out, delay_ms=args.delay_ms, tau_ms=args.tau_ms, gain=args.gain)
            else:
                run_comparison(args, rig, plan)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        parser.exit(2, f'System ID blocked: {error}\n')
    print(args.output.resolve())


if __name__ == '__main__':
    main()
