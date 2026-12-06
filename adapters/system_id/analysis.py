"""Time-aligned position response diagnostics in radians."""
import numpy as np
from scipy.optimize import least_squares
from scipy.signal import lfilter

from robot_learning_workbench.robot.calibration import JOINTS


def held_target(times, value, query):
    """Sample a target stream with the actual command hold semantics."""
    i = np.searchsorted(times, query, side='right') - 1
    return np.asarray(value)[np.maximum(i, 0)]


def fit_response(command_t, command, feedback_t, feedback):
    """Approximate one axis by effective delay, first-order lag, gain and bias."""
    command = np.asarray(command, dtype=float)
    amplitude = float(np.ptp(command))
    if amplitude < .006:
        return {'status': 'unexcited'}
    if len(feedback_t) < 24 or np.ptp(feedback) < .001:
        return {'status': 'insufficient_response'}
    dt = .001
    grid = np.arange(0., max(command_t[-1], feedback_t[-1])+2*dt, dt)
    # A one-sample ramp at the zero-order hold edge gives a smooth delay
    # objective while limiting numerical timing bias to the 1 ms grid.
    excitation = (held_target(command_t, command, grid) - command[0])/amplitude
    measured = (feedback - command[0])/amplitude

    def residual(params):
        delay, tau, gain, bias = params
        shifted = np.interp(grid-delay, grid, excitation)
        pole = np.exp(-dt/tau)
        state = lfilter([0., 1.-pole], [1., -pole], shifted)
        return gain*np.interp(feedback_t, grid, state) + bias - measured

    fit = least_squares(residual, [.04, .12, 1., float(np.clip(measured[0], -4., 4.))],
                        bounds=([0., .003, 0., -5.], [.6, 1.5, 3., 5.]),
                        x_scale=[.05, .1, 1., 1.], max_nfev=100)
    delay, tau, gain, bias = map(float, fit.x)
    r_squared = 1 - float(np.sum(fit.fun**2)/np.sum((measured-measured.mean())**2))
    # True zero delay is a valid boundary solution.
    usable = bool(fit.success and r_squared >= .85 and not any(fit.active_mask[1:]) and fit.active_mask[0] != 1)
    return dict(status='identified' if usable else 'poor_fit',
                delay_ms=delay*1000, time_constant_ms=tau*1000, rise_10_90_ms=tau*np.log(9)*1000,
                gain=gain, bias_rad=bias*amplitude, fit_r_squared=r_squared,
                fit_rmse_rad=float(np.sqrt(np.mean(fit.fun**2))*amplitude))


def _steady_error(tc, command, tf, measured, shape):
    # A sine has no stationary excited plateau. Choose the longest constant
    # dwell close to the highest excursion for step and ramp.
    span = float(np.max(np.abs(command-command[0])))
    if shape == 'sine' or span < .006:
        return None
    level = command[np.argmax(np.abs(command-command[0]))]
    boundaries = np.flatnonzero(np.diff(np.r_[False, np.abs(command-level) <= .0001, False]))
    start, stop = max(zip(boundaries[::2], boundaries[1::2]), key=lambda pair: tc[pair[1]-1]-tc[pair[0]])
    begin, end = tc[start], min(tc[stop] if stop < len(tc) else tf[-1], tf[-1])
    if end-begin < .45:
        return None
    window = (tf >= end-.25*(end-begin)) & (tf < end)
    return float(np.mean(level-measured[window])) if np.count_nonzero(window) >= 4 else None


def _randomization(real, sim, sample_ms):
    """Observable response ranges for subsequent simulation experiments only."""
    if real['status'] != 'identified' or sim['status'] != 'identified' or sim['gain'] <= .1:
        return None
    delay = real['delay_ms'] - sim['delay_ms']
    tau = real['time_constant_ms'] - sim['time_constant_ms']
    ratio = real['gain']/sim['gain']
    # Span the two responses with at least one observed sample of time
    # resolution. These are exploration ranges, not population bounds.
    return dict(additional_delay_ms=[max(0., delay-sample_ms), max(0., delay+sample_ms)],
                time_constant_delta_ms=[tau-sample_ms, tau+sample_ms],
                response_gain_ratio=[min(1., ratio*.95), max(1., ratio*1.05)],
                timing_resolution_ms=sample_ms)


def compare_responses(tc, commands, tf, real, simulated, *, shape):
    commands, real, simulated = map(np.asarray, (commands, real, simulated))
    sample_ms = float(np.median(np.diff(tf))*1000)
    axes = {}
    for index, name in enumerate(JOINTS):
        command, actual, virtual = commands[:, index], real[:, index], simulated[:, index]
        reports = {}
        for label, values in (('real', actual), ('sim', virtual)):
            fit = fit_response(tc, command, tf, values)
            fit['steady_state_error_rad'] = _steady_error(tc, command, tf, values, shape)
            reports[label] = fit
        axes[name] = dict(**reports, trajectory_rmse_rad=float(np.sqrt(np.mean((actual-virtual)**2))),
                          domain_randomization=_randomization(reports['real'], reports['sim'], sample_ms))
    return dict(axes=axes, feedback_sample_median_ms=sample_ms,
                limits_of_identification=[
                    'Position-only data cannot uniquely identify mass, inertia, friction, damping or PD gains.',
                    'Fitted delay combines actuation, feedback and timestamp effects; test additional poses and directions.',
                    'Response rise time is fitted 10–90%; steady-state error is signed target minus feedback during a dwell.',
                    'Randomization ranges describe effective response in simulation and need independent physical repetitions.'])
