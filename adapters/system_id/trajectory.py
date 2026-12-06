"""Small, one-axis excitation about an explicitly supplied measured pose."""
import numpy as np

# The plan stays below the live control ceilings and is never sent by this tool.
MAX_AMPLITUDE = .04
MAX_SPEED = .15
MAX_ACCELERATION = 1.
SAMPLE_HZ = 30
JOINT_MARGIN = .02
COLLISION_CLEARANCE_M = .010


def trajectory(neutral, *, axis, shape, amplitude):
    neutral = np.asarray(neutral, dtype=float)
    if neutral.shape != (6,) or not np.isfinite(neutral).all():
        raise ValueError('Six finite neutral positions in real model radians are required')
    if type(axis) is not int or not 0 <= axis < 6 or not np.isfinite(amplitude) or not 0 < abs(amplitude) <= MAX_AMPLITUDE:
        raise ValueError(f'Choose one SO-101 axis and 0 < |amplitude| <= {MAX_AMPLITUDE:g} rad')
    if shape not in ('step', 'ramp', 'sine'):
        raise ValueError(f'Unknown excitation shape: {shape}')
    if shape == 'sine':
        # Four periods with a one-period rise/fall envelope. The two middle
        # periods retain a pure sinusoid at the stated frequency.
        t = np.arange(12*SAMPLE_HZ+1)/SAMPLE_HZ
        phase = np.clip(t-1., 0., 10.)
        envelope = np.sin(np.pi/2*np.minimum(1., np.minimum(phase, 10.-phase)/2.5))**2
        value = np.sin(2*np.pi*.4*phase)*envelope
    else:
        rise = .6 if shape == 'step' else 1.6
        t = np.arange(round((3.8+2*rise)*SAMPLE_HZ)+1)/SAMPLE_HZ

        def transition(elapsed):
            x = np.clip(elapsed/rise, 0., 1.)
            if shape == 'step':
                return .5 - .5*np.cos(np.pi*x)
            # Linear center with rounded ends so command velocity stays bounded.
            shoulder = .2
            return np.where(x < shoulder, x*x/(2*shoulder),
                            np.where(x > 1-shoulder, 1-shoulder-(1-x)**2/(2*shoulder), x-shoulder/2))/(1-shoulder)

        value = transition(t-1.) - transition(t-2.8-rise)
    q = np.repeat(neutral[None], len(t), axis=0)
    q[:, axis] += amplitude*value
    q[0] = q[-1] = neutral
    velocity = np.diff(q, axis=0)*SAMPLE_HZ
    if np.max(np.abs(velocity)) > MAX_SPEED or np.max(np.abs(np.diff(velocity, axis=0)))*SAMPLE_HZ > MAX_ACCELERATION:
        raise ValueError('Trajectory exceeds velocity or acceleration limits')
    return t, q


def require_margin(poses, limits, label):
    values = np.asarray(poses, dtype=float)
    if not np.isfinite(values).all() or np.any(values < limits[:, 0]+JOINT_MARGIN) or np.any(values > limits[:, 1]-JOINT_MARGIN):
        raise ValueError(f'{label}: trajectory violates the {JOINT_MARGIN:g} rad joint-limit margin')
