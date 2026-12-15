"""SO101 encoder/model arithmetic and explicit immutable model evidence.

Homed raw positions already include Homing_Offset; no device, Git, engine or active
profile lookup is performed by this module. Source: original Precision Calibration.
"""
import copy
import gzip
import hashlib
import json
import math
from numbers import Real
from pathlib import Path
from dataclasses import dataclass, asdict
from collections.abc import Mapping
import xml.etree.ElementTree as ET
import numpy as np

from .atomic import write_atomic_bytes

JOINTS = ('shoulder_pan','shoulder_lift','elbow_flex','wrist_flex','wrist_roll','gripper')
SCHEMA = 'so101.precision-calibration/1'
MAPPING = 'so101.precision-joint-mapping/1'
LEGACY_ANGLE_SWEEP = 'manual_zero_sweep/2'
ENCODER_SWEEP = 'manual_zero_sweep/3'
RAW_SWEEP = 'manual_zero_sweep/4'
MANUAL_SWEEPS = (LEGACY_ANGLE_SWEEP, ENCODER_SWEEP, RAW_SWEEP)


@dataclass(frozen=True)
class EffectiveJointCalibration:
    """Opt-in simulation correction in model radians after encoder mapping."""

    scale: tuple = (1.,)*5
    offset_rad: tuple = (0.,)*5
    sag_rad_per_nm: tuple = (0.,)*5
    mount_translation_m: tuple = (0.,)*3
    mount_rotation_rad: tuple = (0.,)*3
    base_delta: tuple = (0.,)*6
    side_delta: tuple = (0.,)*6
    urdf_sha256: str = ''
    mapping_sha256: str = ''
    scene_binding_sha256: str = ''
    review_ready: bool = False

    def __post_init__(self):
        for name, n in (('scale',5),('offset_rad',5),('sag_rad_per_nm',5),
                        ('mount_translation_m',3),('mount_rotation_rad',3),('base_delta',6),('side_delta',6)):
            vector = np.asarray(getattr(self, name))
            if vector.shape != (n,) or vector.dtype.kind not in 'fiu' or not np.isfinite(vector).all():
                raise ValueError('Invalid effective calibration '+name)
            object.__setattr__(self, name, tuple(float(v) for v in vector))
        if any(not .95 <= v <= 1.05 for v in self.scale):
            raise ValueError('Effective scale outside 0.95–1.05')
        if np.max(np.abs(self.offset_rad)) > .15:
            raise ValueError('Effective joint offset outside ±0.15 rad')
        if self.sag_rad_per_nm[0] or self.sag_rad_per_nm[4]:
            raise ValueError('Effective sag is pitch-only')
        if np.max(np.abs(self.mount_translation_m)) > .005 or np.max(np.abs(self.mount_rotation_rad)) > np.deg2rad(3):
            raise ValueError('Effective mount correction outside bounds')
        if (type(self.review_ready) is not bool or np.max(np.abs(self.sag_rad_per_nm))>.5
                or np.max(np.abs(self.base_delta[:3]))>.04 or np.max(np.abs(self.base_delta[3:]))>.12
                or np.max(np.abs(self.side_delta[:3]))>.08 or np.max(np.abs(self.side_delta[3:]))>.17):
            raise ValueError('Effective calibration exceeds supported fit bounds')

    def apply(self, measured, gravity_torque):
        q, torque = (np.asarray(v, float) for v in (measured, gravity_torque))
        if q.shape != (6,) or torque.shape != (6,) or not np.isfinite([q, torque]).all():
            raise ValueError('Six measured model radians and finite gravity torques required')
        return np.r_[np.asarray(self.scale)*q[:5] + self.offset_rad + np.asarray(self.sag_rad_per_nm)*torque[:5], q[5]]

    @staticmethod
    def delta_pose(delta):
        from scipy.spatial.transform import Rotation
        result = np.eye(4)
        result[:3, 3] = delta[:3]
        result[:3, :3] = Rotation.from_rotvec(delta[3:]).as_matrix()
        return result

    @property
    def mount(self):
        return self.delta_pose(self.mount_translation_m + self.mount_rotation_rad)

    def save(self, path):
        path = Path(path)
        value = {'schema': 'so101.effective-joint-calibration/1', **asdict(self)}
        raw = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        if path.suffix == '.gz':
            raw = gzip.compress(raw, mtime=0)
        write_atomic_bytes(path, raw)

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_bytes())
        if data.pop('schema', None) != 'so101.effective-joint-calibration/1':
            raise ValueError('Invalid EffectiveJointCalibration schema')
        return cls(**data)


def effective_scene_binding(base, side, wrist_local, wrist_parent, rectification):
    """Pin the nominal FK frames and the pixel grids used in the fit."""
    transforms = [np.asarray(matrix, float).round(9).tolist() for matrix in (base, side, wrist_local)]
    grids = {name:{key:np.asarray(params[key],float).round(9).tolist()
                   for key in ('resolution','raw_K','raw_distortion','newCameraMatrix')}
             for name,params in rectification.items()}
    return fingerprint([wrist_parent,transforms,grids])


class GravityTorques:
    """Compile URDF inertials once and evaluate bias with zero velocity."""

    def __init__(self, urdf):
        import mujoco

        root = ET.parse(urdf).getroot()
        for link in root.findall('link'):
            for node in list(link):
                if node.tag in ('visual', 'collision'):
                    link.remove(node)
        runtime = root.find('mujoco')
        if runtime is not None:
            root.remove(runtime)
        ET.SubElement(ET.SubElement(root,'mujoco'),'compiler',fusestatic='false')
        self.model = mujoco.MjModel.from_xml_string(ET.tostring(root,encoding='unicode'))
        self.data = mujoco.MjData(self.model)
        self.mj = mujoco
        self.q_indices = [self.model.joint(n).qposadr.item() for n in JOINTS]
        self.v_indices = [self.model.joint(n).dofadr.item() for n in JOINTS]
        self.limits = np.asarray([self.model.joint(n).range for n in JOINTS])

    def forward(self, q, base):
        self.model.opt.gravity[:] = base[:3,:3].T @ [0.,0.,-9.81]
        self.data.qpos[self.q_indices] = q
        self.data.qvel[:] = 0.
        self.mj.mj_forward(self.model,self.data)

    def evaluate(self, q, base):
        self.forward(q, base)
        return self.data.qfrc_bias[self.v_indices].copy()

    def link_pose(self, index):
        pose = np.eye(4)
        pose[:3,:3] = self.data.xmat[index].reshape(3,3)
        pose[:3,3] = self.data.xpos[index]
        return pose


def values(data):
    """A complete finite scalar packet in authoritative joint order."""
    if not isinstance(data, Mapping) or set(data) != set(JOINTS): raise ValueError('Expected exact SO101 joints')
    if any(isinstance(v, (str, bool, np.bool_)) or not np.isscalar(v) or not np.isreal(v) for v in data.values()):
        raise ValueError('Expected real numeric joint values')
    out = {n:float(data[n]) for n in JOINTS}
    if not all(math.isfinite(v) for v in out.values()): raise ValueError('Nonfinite joint packet')
    return out

@dataclass(frozen=True)
class SO101SimJointMapper:
    arm_sign: tuple = (1, 1, 1, 1, 1)
    arm_zero_offset_rad: tuple = (0., 0., 0., 0., 0.)
    # Separate percent coordinate: preserve the legacy 0% -> 0rad, 100% -> 100deg.
    gripper_rad_per_percent: float = math.pi / 180
    gripper_zero_offset_rad: float = 0.
    evidence: str = 'legacy_unverified'
    version: str = 'so101.sim-joint-mapping/1'

    def __post_init__(self):
        object.__setattr__(self, 'arm_sign', tuple(self.arm_sign))
        object.__setattr__(self, 'arm_zero_offset_rad', tuple(self.arm_zero_offset_rad))
        if len(self.arm_sign) != 5 or any(s not in (-1, 1) for s in self.arm_sign):
            raise ValueError('Exactly five arm signs (+1/-1) required')
        if len(self.arm_zero_offset_rad) != 5 or not np.isfinite(self.arm_zero_offset_rad).all():
            raise ValueError('Exactly five finite arm offsets required')
        if not math.isfinite(self.gripper_rad_per_percent) or self.gripper_rad_per_percent == 0:
            raise ValueError('Gripper percent mapping must be finite and invertible')
        if not math.isfinite(self.gripper_zero_offset_rad):
            raise ValueError('Finite gripper offset required')
        if not self.evidence:
            raise ValueError('Mapping evidence/status required')

    def _input(self, values):
        named = isinstance(values, Mapping)
        if named:
            if set(values) != set(JOINTS):
                raise ValueError('Expected exact SO101 joint names')
            values = [values[n] for n in JOINTS]
        a = np.asarray(values, dtype=np.float64)
        if a.ndim < 1 or a.shape[-1] != 6 or not np.isfinite(a).all():
            raise ValueError('Expected finite (..., 6) joint coordinates')
        return a, named

    @staticmethod
    def _output(a, named):
        return dict(zip(JOINTS, a.tolist())) if named else a

    def calibrated_to_urdf(self, values):
        a, named = self._input(values)
        out = np.empty_like(a)
        out[..., :5] = a[..., :5] * (math.pi / 180) * self.arm_sign + self.arm_zero_offset_rad
        out[..., 5] = a[..., 5] * self.gripper_rad_per_percent + self.gripper_zero_offset_rad
        return self._output(out, named)

    def urdf_to_calibrated(self, values):
        a, named = self._input(values)
        out = np.empty_like(a)
        out[..., :5] = (a[..., :5] - self.arm_zero_offset_rad) / self.arm_sign * (180 / math.pi)
        out[..., 5] = (a[..., 5] - self.gripper_zero_offset_rad) / self.gripper_rad_per_percent
        return self._output(out, named)

    def metadata(self):
        spec = {**asdict(self), 'joint_order': list(JOINTS),
                'input': 'arm_calibration_relative_degree; gripper_percent', 'output': 'urdf_joint_radian'}
        encoded = json.dumps(spec, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        return {**json.loads(encoded), 'sha256': hashlib.sha256(encoded).hexdigest()}

LEGACY_MAPPER = SO101SimJointMapper()

def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()

def joint_specs(urdf):
    result = {}
    for joint in ET.parse(urdf).findall('joint'):
        name = joint.get('name')
        if name not in JOINTS: continue
        origin, limit = joint.find('origin'), joint.find('limit')
        result[name] = dict(parent=joint.find('parent').get('link'), child=joint.find('child').get('link'),
            axis=list(map(float, joint.find('axis').get('xyz').split())),
            origin_xyz=list(map(float, origin.get('xyz', '0 0 0').split())),
            origin_rpy=list(map(float, origin.get('rpy', '0 0 0').split())),
            limits=[float(limit.get('lower')), float(limit.get('upper'))])
    if set(result) != set(JOINTS): raise ValueError('Expected the six named SO-101 URDF joints')
    return result

def raw_from_native(native, spec):
    cal = spec['calibration']; lo, hi = cal['range_min'], cal['range_max']
    if hi <= lo: raise ValueError('Invalid motor range')
    if spec['mode'] == 'DEGREES': return native * (spec['resolution'] - 1) / 360 + (lo + hi) / 2
    if spec['mode'] != 'RANGE_0_100': raise ValueError('Unsupported normalization')
    value = 100 - native if spec['apply_drive_mode'] and cal['drive_mode'] else native
    return lo + value * (hi - lo) / 100

def native_from_raw(raw, spec):
    cal = spec['calibration']; lo, hi = cal['range_min'], cal['range_max']
    if hi <= lo: raise ValueError('Invalid motor range')
    if spec['mode'] == 'DEGREES': return (raw - (lo + hi) / 2) * 360 / (spec['resolution'] - 1)
    if spec['mode'] != 'RANGE_0_100': raise ValueError('Unsupported normalization')
    value = (raw - lo) * 100 / (hi - lo)
    return 100 - value if spec['apply_drive_mode'] and cal['drive_mode'] else value

def unwrap(raw, anchor, period):
    delta = (raw - anchor + period / 2) % period - period / 2
    if abs(abs(delta) - period / 2) < 2: raise ValueError('Ambiguous half-turn encoder wrap; add closer references')
    return anchor + delta

def joint_raw_limits(entry):
    """Inverse URDF bounds, separate from the observed reference raw_domain."""
    return sorted(entry['anchor_raw'] + (q-entry['reference_angle_rad'])/entry['rad_per_count']
                  for q in entry['limits'])

def joint_raw_coordinate(entry, raw, *, observation=False):
    """Resolve the encoder branch using URDF bounds, never the taught interval."""
    raw = float(raw)
    if not math.isfinite(raw): raise ValueError('Nonfinite motor position')
    lo, hi = joint_raw_limits(entry)
    period = entry['motor']['resolution']
    margin = 1e-6 / abs(entry['rad_per_count'])
    first = math.ceil((lo-margin-raw)/period)
    last = math.floor((hi+margin-raw)/period)
    if first > last:
        if not observation:
            raise ValueError('Position outside URDF limits')
        # Preserve the side of an overtravel. A taught encoder zero defines
        # the same branch as the sweep. Older references can lie near one end.
        # /3 grippers used the URDF midpoint. The reference kind travels with
        # each retained joint across partial recalibrations.
        taught_zero = entry['references'][0].get('reference_kind') == 'encoder_zero'
        center = entry['anchor_raw'] if taught_zero else (lo + hi) / 2
        return unwrap(raw, center, period)
    if first != last: raise ValueError('Ambiguous encoder branch within URDF limits')
    return raw + first*period

def joint_angle(entry, raw, *, observation=False):
    x = joint_raw_coordinate(entry, raw, observation=observation)
    return entry['rad_per_count']*(x-entry['anchor_raw']) + entry['reference_angle_rad']

def encoder_rad_per_count(resolution):
    """SO-101 radians per count, independent of the taught travel range."""
    return math.tau / (resolution - 1)

def fit_joint(references, spec, joint, limits, reference_mode='angle'):
    if not references: raise ValueError('Record a reference first')
    if reference_mode not in ('angle', 'legacy_endpoints', 'gripper_zero_angle', 'encoder_zero'): raise ValueError('Unknown reference mode')
    if len(limits) != 2 or not np.isfinite(limits).all() or limits[0] >= limits[1]:
        raise ValueError('Invalid URDF joint limits')
    if spec['resolution']<=1 or spec['calibration']['range_max']<=spec['calibration']['range_min']:
        raise ValueError('Invalid encoder resolution/range')
    for ref in references:
        if ref['joint']!=joint or ref['split'] not in ('train','validation'): raise ValueError('Reference joint/split mismatch')
        if not np.isfinite([ref['raw'], ref['angle_rad']]).all(): raise ValueError('Nonfinite reference')
        if not limits[0] <= ref['angle_rad'] <= limits[1]: raise ValueError('Reference outside URDF limit')
        if ref['calibration_hash'] != spec['calibration_hash']: raise ValueError('Motor calibration changed')
    train = [r for r in references if r['split'] == 'train']
    if not train: raise ValueError('Training references missing')
    if reference_mode == 'gripper_zero_angle':
        if (joint != 'gripper' or spec['mode'] != 'RANGE_0_100' or spec['resolution'] != 4096 or len(train) != 2
                or train[0]['angle_rad'] != 0 or train[0]['raw'] != 2047):
            raise ValueError('Expected a gripper zero and one measured angular reference')
        cal = spec['calibration']
        if any(type(r['raw']) is not int or type(r['angle_rad']) not in (float,int)
               or not cal['range_min'] <= r['raw'] <= cal['range_max'] for r in references):
            raise ValueError('Gripper reference outside measured travel')
    anchor = train[0]['raw']; period = spec['resolution']
    x = np.array([unwrap(r['raw'], anchor, period) for r in train], float)
    y = np.array([r['angle_rad'] for r in train], float)
    if reference_mode == 'encoder_zero':
        cal = spec['calibration']
        if (len(references) != 1 or type(anchor) is not int or y[0] != 0
                or not 0 <= cal['range_min'] <= anchor <= cal['range_max'] < period):
            raise ValueError('Expected one encoder zero within measured travel')
        slope = encoder_rad_per_count(period)
    elif reference_mode != 'gripper_zero_angle':
        fallback = math.pi / 180 if joint != 'gripper' else LEGACY_MAPPER.gripper_rad_per_percent
        slope = fallback * (native_from_raw(anchor + 1, spec) - native_from_raw(anchor, spec))
    status = 'OFFSET_ONLY_NEEDS_MORE_DATA'
    if len(train) >= 2:
        if np.ptp(x) < 20 or np.ptp(y) < math.radians(5): raise ValueError('References are not distinct enough')
        if np.ptp(x) >= period / 2: raise ValueError('Encoder branch ambiguous; use closer references')
        if reference_mode == 'gripper_zero_angle':
            # Pin the taught zero exactly, including on reload. Use neither the
            # normalized opening nor the mechanical endpoints to infer the slope.
            slope, intercept = y[1] / (x[1] - anchor), 0.
        else:
            slope, intercept = np.linalg.lstsq(np.c_[x - anchor, np.ones(len(x))], y, rcond=None)[0]
        if abs(slope) < 1e-8 or not .1 <= abs(slope) / (2 * math.pi / period) <= 5:
            raise ValueError('Implausible angle scale')
        status = 'CANDIDATE_NEEDS_VALIDATION'
    else: intercept = float(y[0])
    if joint == 'gripper' and reference_mode == 'legacy_endpoints':
        labels = {r.get('reference_kind') for r in train}
        openings = [r.get('opening_m') for r in train]
        if not {'closed', 'open'} <= labels or any(v is None or not np.isfinite(v) or v < 0 for v in openings):
            status = 'NEEDS_MORE_DATA_GRIPPER_ENDPOINTS'
        elif max(openings) - min(openings) < .002: raise ValueError('Distinct measured opening endpoints required')
    errors = [float(slope * (unwrap(r['raw'], anchor, period) - anchor) + intercept - r['angle_rad']) for r in references]
    unwrapped = [unwrap(r['raw'], anchor, period) for r in references]
    if max(unwrapped) - min(unwrapped) >= period / 2: raise ValueError('Wrap branch spans half-turn; ambiguous')
    return dict(status=status, anchor_raw=anchor, reference_angle_rad=float(intercept), rad_per_count=float(slope),
        direction=1 if slope > 0 else -1, raw_domain=[float(min(unwrapped)), float(max(unwrapped))],
        zero_raw_unwrapped=float(anchor - intercept / slope), limits=list(limits),
        train_rmse_rad=float(np.sqrt(np.mean(np.square([e for r, e in zip(references, errors) if r['split'] == 'train'])))),
        errors_rad=errors, references=copy.deepcopy(references), motor=copy.deepcopy(spec),
        reference_mode=reference_mode, evidence='estimated/manual', physical_verified=False)

def validate_joint(entry, tolerance_deg=2.):
    """Recheck evidence in existing VALIDATED_MANUAL profiles, not a worker action."""
    tolerance = math.radians(float(tolerance_deg))
    if not 0 < tolerance <= math.radians(5): raise ValueError('Tolerance must be >0 and <=5 degrees')
    rebuilt = fit_joint(entry['references'], entry['motor'], entry['references'][0]['joint'], entry['limits'],
                        entry.get('reference_mode','legacy_endpoints'))
    if rebuilt['status'] != 'CANDIDATE_NEEDS_VALIDATION': return {**rebuilt, 'status': 'NEEDS_MORE_DATA'}
    held = [r for r in rebuilt['references'] if r['split'] == 'validation']
    train = [r for r in rebuilt['references'] if r['split'] == 'train']
    if not held or any(min(abs(unwrap(r['raw'], t['raw'], entry['motor']['resolution']) - t['raw']) for t in train) < 10
                       or min(abs(r['angle_rad']-t['angle_rad']) for t in train)<math.radians(2) for r in held):
        return {**rebuilt, 'status': 'NEEDS_MORE_DATA', 'reason': 'Record a separate, distinct validation pose'}
    held_errors = [abs(e) for r, e in zip(rebuilt['references'], rebuilt['errors_rad']) if r['split'] == 'validation']
    passed = max(held_errors) <= tolerance and rebuilt['train_rmse_rad'] <= tolerance
    return {**rebuilt, 'status': 'VALIDATED_MANUAL' if passed else 'NEEDS_MORE_DATA',
        'validation': dict(passed=passed, tolerance_deg=tolerance_deg, max_error_deg=math.degrees(max(held_errors)),
                           scope='held-out manual reference; HARDWARE_NOT_TESTED by automated suite')}

def review_joint(entry, tolerance_deg=.5):
    """Enable manual live review; check fit residuals, not independent accuracy."""
    tolerance = float(tolerance_deg)
    if not np.isfinite(tolerance) or not 0 < tolerance <= 5:
        raise ValueError('Tolerance must be >0 and <=5 degrees')
    rebuilt = fit_joint(entry['references'], entry['motor'], entry['references'][0]['joint'], entry['limits'],
                        entry.get('reference_mode','legacy_endpoints'))
    errors = [abs(math.degrees(e)) for r,e in zip(rebuilt['references'], rebuilt['errors_rad']) if r['split']=='train']
    maximum = max(errors)
    supported = rebuilt['status'] in ('CANDIDATE_NEEDS_VALIDATION', 'OFFSET_ONLY_NEEDS_MORE_DATA')
    passed = supported and maximum <= tolerance
    return {**rebuilt, 'status': 'REVIEWED_MANUAL' if passed else 'NEEDS_MORE_DATA',
            'review': dict(passed=passed, tolerance_deg=tolerance, max_error_deg=maximum,
                          scope='recorded-reference fit and live display; no independent validation',
                          independent_validation=False)}

class PrecisionMapper:
    """Partial profiles retain legacy mapping on untouched joints, explicitly labelled."""
    def __init__(self, profile):
        self.profile = copy.deepcopy(profile)
        if profile.get('schema') != SCHEMA: raise ValueError('Unknown precision profile')
        if not profile.get('joints'):raise ValueError('Profile must contain a calibrated joint')
        procedure = profile.get('procedure')
        swept = procedure in MANUAL_SWEEPS
        if str(procedure).startswith('manual_zero_sweep/') and not swept:
            raise ValueError('Unknown manual sweep procedure')
        retained = profile.get('retained_joints', [])
        if procedure == RAW_SWEEP and (not isinstance(retained, list) or
                retained != [n for n in JOINTS if n in retained] or len(retained) == len(JOINTS)):
            raise ValueError('Invalid retained sweep joints')
        if swept and (set(profile['joints']) != set(JOINTS) or profile.get('physical_verified') is not False):
            raise ValueError('Manual sweeps require all six axes and cannot establish physical verification')
        for joint, entry in profile['joints'].items():
            if joint not in JOINTS or entry['status'] not in ('CALIBRATED_MANUAL', 'VALIDATED_MANUAL', 'REVIEWED_MANUAL'): raise ValueError('Unknown profile joint status')
            if any(r['joint']!=joint for r in entry['references']):raise ValueError('Profile joint/reference mismatch')
            if entry['status']=='CALIBRATED_MANUAL':
                checked=fit_joint(entry['references'],entry['motor'],joint,entry['limits'],entry.get('reference_mode','angle'))
                if checked['status']not in('OFFSET_ONLY_NEEDS_MORE_DATA','CANDIDATE_NEEDS_VALIDATION'):raise ValueError('Manual reference calculation failed')
                if entry.get('physical_verified')is not False:raise ValueError('Manual calculation does not establish physical verification')
            elif entry['status']=='REVIEWED_MANUAL':
                checked = review_joint(entry, entry['review']['tolerance_deg'])
                if entry['review'] != checked['review']: raise ValueError('Manual review evidence differs')
            else: checked = validate_joint(entry, entry['validation']['tolerance_deg'])
            if entry['status']!='CALIBRATED_MANUAL'and checked['status'] != entry['status']: raise ValueError('Validation no longer passes')
            if swept:
                motor = entry['motor']
                cal = motor['calibration']
                hand = joint == 'gripper'
                legacy_hand = hand and (procedure == LEGACY_ANGLE_SWEEP or
                    (procedure == RAW_SWEEP and joint in retained and entry['reference_mode'] == 'gripper_zero_angle'))
                if hand:
                    mode = 'gripper_zero_angle' if legacy_hand else 'encoder_zero'
                elif procedure == RAW_SWEEP and (joint not in retained or entry['reference_mode'] != 'angle'):
                    mode = 'encoder_zero'
                else:
                    mode = 'angle'
                if (any(type(cal[k]) is not int for k in ('id','homing_offset','drive_mode','range_min','range_max'))
                        or not -2047 <= cal['homing_offset'] <= 2047 or cal['drive_mode'] != 0
                        or entry.get('physical_verified') is not False or entry['direction'] != checked['direction']
                        or entry['anchor_raw'] != 2047 or entry['reference_angle_rad'] != 0
                        or motor['resolution'] != 4096 or motor['calibration_hash'] != profile['identity']['calibration_sha256']
                        or motor['mode'] != ('RANGE_0_100' if hand else 'DEGREES')
                        or cal['id'] != JOINTS.index(joint)+1 or not 0 <= cal['range_min'] <= 2047 <= cal['range_max'] <= 4095
                        or entry['status'] != ('VALIDATED_MANUAL' if legacy_hand else 'REVIEWED_MANUAL')
                        or entry['reference_mode'] != mode
                        or (procedure == RAW_SWEEP and joint not in retained
                            and entry['references'][0].get('reference_kind') != 'encoder_zero')
                        or [r['split'] for r in entry['references']] != (['train','train','validation'] if legacy_hand else ['train'])
                        or entry.get('validation') != checked.get('validation')):
                    raise ValueError(joint + ': manual sweep evidence, direction or verification mismatch')
            for key in ('anchor_raw', 'reference_angle_rad', 'rad_per_count', 'raw_domain'):
                if entry[key] != checked[key]: raise ValueError('Profile coefficients disagree with reference evidence')

    def _forward(self, raw, joint, *, observation=False):
        entry = self.profile['joints'][joint]
        try: return joint_angle(entry, raw, observation=observation)
        except ValueError as exc: raise ValueError(joint + ': ' + str(exc)) from exc

    def raw_to_urdf(self, raw, native=None):
        """Strict model coordinates. Native values are only for old partial profiles."""
        raw = values(raw)
        q = {} if len(self.profile['joints']) == len(JOINTS) else LEGACY_MAPPER.calibrated_to_urdf(values(native))
        for joint in JOINTS:
            if joint in self.profile['joints']:
                q[joint] = self._forward(raw[joint], joint)
        return q

    def raw_to_observation(self, raw, *, motor_specs=None):
        """Decode homed integer registers, retaining out-of-travel measurements."""
        if not isinstance(raw, Mapping) or set(raw) != set(JOINTS):
            raise ValueError('Expected exact SO101 joints in raw feedback')
        joints = self.profile['joints']
        q = {}
        for joint in JOINTS:
            position = raw[joint]
            entry = joints.get(joint)
            if entry is None and (motor_specs is None or joint not in motor_specs):
                raise ValueError(joint + ': missing measured calibration')
            spec = entry['motor'] if entry else motor_specs[joint]
            period = spec['resolution']
            if type(position) is not int or not 0 <= position < period:
                raise ValueError(f'{joint}: invalid integer Present_Position raw={position!r}')
            if entry is None:
                # Historical partial observation profiles alone use the old convention.
                native = native_from_raw(position, spec)
                q[joint] = (native * LEGACY_MAPPER.gripper_rad_per_percent if joint == 'gripper'
                            else math.radians(native))
                continue
            angle = self._forward(position, joint, observation=True)
            recovered = entry['anchor_raw'] + (angle-entry['reference_angle_rad']) / entry['rad_per_count']
            if not math.isfinite(angle) or abs(math.remainder(recovered-position, period)) > 1e-7:
                raise ValueError(f'{joint}: RAW/radian feedback roundtrip failed at {position}')
            q[joint] = angle
        return q

    def calibrated_to_urdf(self, native):
        native = values(native)
        q = LEGACY_MAPPER.calibrated_to_urdf(native)
        for joint, entry in self.profile['joints'].items(): q[joint] = self._forward(raw_from_native(native[joint], entry['motor']), joint)
        return q

    def calibrated_to_observation(self, native, raw=None):
        """Decode observations/leader requests beyond model limits; never authorize a goal."""
        native = values(native)
        if raw is not None: raw = values(raw)
        q = LEGACY_MAPPER.calibrated_to_urdf(native)
        for joint, entry in self.profile['joints'].items():
            position = raw_from_native(native[joint], entry['motor']) if raw is None else float(raw[joint])
            if raw is not None:
                spec=entry['motor']; cal=spec['calibration']
                normalized = native_from_raw(np.clip(position,cal['range_min'],cal['range_max'])
                    if spec['mode']=='RANGE_0_100' else position, spec)
                if abs(normalized-native[joint])>1e-6: raise ValueError(joint+': raw/native packet mismatch')
            q[joint] = self._forward(position, joint, observation=True)
        return q

    def command_limits(self, bounds):
        """Representable integer goals for Teleop; never change measured angles.

        Keep the inverse strict for policy/replay. Reject disconnected or ambiguous
        encoder intervals rather than treating a gap as a commandable range.
        """
        result = dict(bounds)
        for joint, entry in self.profile['joints'].items():
            low, high = max(bounds[joint][0], entry['limits'][0]), min(bounds[joint][1], entry['limits'][1])
            if low > high: raise ValueError(joint + ': no common model/motor command range')
            slope = entry['rad_per_count']; anchor = entry['anchor_raw']; zero = entry['reference_angle_rad']
            lo, hi = sorted(anchor + (q-zero)/slope for q in (low, high))
            cal = entry['motor']['calibration']; period = entry['motor']['resolution']
            if cal['range_max']-cal['range_min'] >= period:
                raise ValueError(joint + ': ambiguous command encoder branch')
            intervals = []
            for branch in range(math.ceil((cal['range_min']-hi)/period), math.floor((cal['range_max']-lo)/period)+1):
                first = math.ceil(max(cal['range_min'], lo+branch*period))
                last = math.floor(min(cal['range_max'], hi+branch*period))
                if first > last: continue
                # Reuse the same branch checks as forward/inverse, including wraps.
                angles = sorted(joint_angle(entry, raw) for raw in (first, last))
                intervals.append(angles)
            if len(intervals) != 1:
                raise ValueError(joint + ': no single unambiguous model/motor command range')
            result[joint] = intervals[0]
        return result

    def joint_goal_raw(self, joint, angle):
        """Select one integer on the measured and model-approved branch."""
        entry = self.profile['joints'][joint]
        if not isinstance(angle, Real) or isinstance(angle, bool) or not math.isfinite(angle):
            raise ValueError(joint + ': finite target angle required')
        if not entry['limits'][0] <= angle <= entry['limits'][1]: raise ValueError(joint + ': command outside URDF limits')
        x = entry['anchor_raw'] + (angle - entry['reference_angle_rad']) / entry['rad_per_count']
        cal = entry['motor']['calibration']; period = entry['motor']['resolution']
        # Float round-trip at an integer boundary is not a different branch.
        first = math.ceil((cal['range_min']-x-1e-7)/period)
        last = math.floor((cal['range_max']-x+1e-7)/period)
        if first > last:
            raise ValueError(
                f'{joint}: command outside calibrated motor range; '
                f'requested={math.degrees(angle):+.2f} deg, '
                f'reference-branch raw={x:.2f}, '
                f'calibrated raw=[{cal["range_min"]}, {cal["range_max"]}]; '
                'no goal sent. Move Leader toward its calibrated neutral pose before Start.'
            )
        if first != last: raise ValueError(joint + ': ambiguous command encoder branch')
        # Quantize at the URDF boundary without rounding a valid goal beyond it.
        lo, hi = joint_raw_limits(entry)
        lower = math.ceil(max(cal['range_min'], lo+first*period))
        upper = math.floor(min(cal['range_max'], hi+first*period))
        if lower > upper: raise ValueError(joint + ': no representable motor goal inside URDF limits')
        raw = min(upper, max(lower, round(x+first*period)))
        resolved = joint_raw_coordinate(entry, raw)
        if abs(resolved-(raw-first*period)) > 1e-6:
            raise ValueError(joint + ': command encoder branch does not roundtrip')
        actual = joint_angle(entry, raw)
        if (not 0 <= raw < period or not cal['range_min'] <= raw <= cal['range_max']
                or not entry['limits'][0] <= actual <= entry['limits'][1]):
            raise ValueError(joint + ': integer goal outside measured or URDF limits')
        return raw

    def urdf_to_raw(self, q):
        q = values(q)
        if set(self.profile['joints']) != set(JOINTS):
            raise ValueError('Six measured axes required for RAW goals')
        return {joint: self.joint_goal_raw(joint, q[joint]) for joint in JOINTS}

    def urdf_to_calibrated(self, q):
        """Compatibility for archived SDK-native targets."""
        q = values(q)
        native = LEGACY_MAPPER.urdf_to_calibrated(q)
        for joint, entry in self.profile['joints'].items():
            native[joint] = native_from_raw(self.joint_goal_raw(joint, q[joint]), entry['motor'])
        return native

    def metadata(self):
        spec = {'schema': MAPPING, 'profile': self.profile, 'joint_order': list(JOINTS),
            'input': 'original LeRobot degrees/percent; homed Present_Position before normalization',
            'output': 'urdf_joint_radian', 'evidence': 'partial_manual_calibration', 'physical_verified': False,
            'operational_range': 'URDF limits; goals also require calibrated motor range and an unambiguous encoder branch',
            'legacy_joints': [n for n in JOINTS if n not in self.profile['joints']]}
        if self.profile.get('procedure') == RAW_SWEEP:
            spec['input'] = 'homed Present_Position integer counts'
            spec['evidence'] = 'manual_zero_sweep'
        return {**spec, 'sha256': fingerprint(spec)}


def model_without_limits(urdf):
    """Compare full XML contents; only six named lower/upper limits may differ."""
    tree = ET.fromstring(urdf)
    for joint in tree.findall('joint'):
        if joint.get('name') in JOINTS:
            for key in ('lower', 'upper'): joint.find('limit').attrib.pop(key)
    def node(e):
        return (e.tag, sorted(e.attrib.items()), (e.text or '').strip(), [node(child) for child in e])
    return node(tree)


def profile_for_model(profile, model_hash, *, source_model=None, execution_model=None):
    """Bind only an in-memory copy, using supplied hash-checked model bytes.

    Unlike the historical repository lookup, no active pointer or Git is consulted.
    S01/S02 package callers can supply the registered source/execution assets.
    """
    if profile['urdf_sha256'] == model_hash: return copy.deepcopy(profile)
    if not isinstance(source_model, bytes) or not isinstance(execution_model, bytes):
        raise ValueError('Exact source and execution model evidence required')
    if hashlib.sha256(source_model).hexdigest() != profile['urdf_sha256'] or hashlib.sha256(execution_model).hexdigest() != model_hash:
        raise ValueError('Model evidence SHA-256 mismatch')
    if model_without_limits(source_model) != model_without_limits(execution_model):
        raise ValueError('Precision profile URDF identity conflict: geometry/origin/axis/topology changed')
    return _profile_with_model_limits(profile, model_hash, source_model, execution_model, 'lower_upper_limits_only')


def profile_for_observation_model(profile, execution, source):
    """Prove model-radian coordinates across limit edits and a fixed wrist camera."""
    execution=Path(execution).read_bytes()
    model_hash=hashlib.sha256(execution).hexdigest()
    if model_hash==profile['urdf_sha256']:
        return copy.deepcopy(profile)
    if source is None:
        raise ValueError('Leader Precision needs its exact source URDF evidence')
    source=Path(source).read_bytes()
    if hashlib.sha256(source).hexdigest()!=profile['urdf_sha256']:
        raise ValueError('Leader Precision source URDF SHA-256 mismatch')

    def coordinates(raw):
        root=ET.fromstring(raw)
        joints={}
        for joint in root.findall('joint'):
            name=joint.get('name')
            if name in joints:
                raise ValueError('Duplicate URDF joint in Leader coordinate evidence')
            if name in JOINTS:
                if joint.get('type')!='revolute':
                    raise ValueError('Leader arm and gripper coordinates must be revolute')
                limit=joint.find('limit')
                for key in ('lower','upper'):
                    limit.attrib.pop(key)
            elif joint.get('type')!='fixed':
                raise ValueError('Unexpected actuated joint in Leader coordinate evidence')
            joints[name]=ET.canonicalize(ET.tostring(joint,encoding='unicode'),strip_text=True)
        if not set(JOINTS)<=joints.keys():
            raise ValueError('Leader and execution URDF require six named model-radian joints')
        children={joint.find('child').get('link') for joint in root.findall('joint')}
        return joints,{link.get('name') for link in root.findall('link')}-children

    original,roots=coordinates(source)
    selected,target_roots=coordinates(execution)
    accessory={'wrist_camera_mount_joint','camera_optical_joint'}
    if (len(roots)!=1 or roots!=target_roots or selected.keys()-original.keys()-accessory
            or any(selected.get(name)!=record for name,record in original.items())):
        raise ValueError('Leader and Scene URDF joint axes, frames or topology differ')
    return _profile_with_model_limits(profile, model_hash, source, execution, 'same_joints_and_fixed_camera')


def capture_coordinate_profile(profile):
    """Recover the archived Precision identity from a fixed-camera binding."""
    binding=profile.get('runtime_model_binding',{})
    if binding.get('change')!='verified_fixed_camera_links_only':
        return profile
    original=copy.deepcopy(profile)
    original['urdf_sha256']=binding['saved_urdf_sha256']
    previous=binding.get('capture_runtime_model_binding')
    if previous is None:
        original.pop('runtime_model_binding')
    else:
        original['runtime_model_binding']=previous
    return original


def _profile_with_model_limits(profile, model_hash, source_model, execution_model, change):
    before = {j.get('name'): j.find('limit') for j in ET.fromstring(source_model).findall('joint')}
    after = {j.get('name'): j.find('limit') for j in ET.fromstring(execution_model).findall('joint')}
    result = copy.deepcopy(profile)
    for name in JOINTS:
        bounds = [float(after[name].get(k)) for k in ('lower', 'upper')]
        if not np.isfinite(bounds).all() or bounds[0] >= bounds[1]: raise ValueError(name + ': invalid current URDF limits')
    for name, entry in result['joints'].items():
        if entry['limits'] != [float(before[name].get(k)) for k in ('lower','upper')]:
            raise ValueError(name + ': saved profile/model limits disagree')
        entry['limits'] = [float(after[name].get(k)) for k in ('lower','upper')]
    result['urdf_sha256'] = model_hash
    result['runtime_model_binding'] = {'saved_profile_sha256':fingerprint(profile),
        'saved_urdf_sha256':profile['urdf_sha256'], 'change':change, 'persisted':False}
    return result


def mapper_from_metadata(metadata):
    if metadata.get('schema') != MAPPING: raise ValueError('Unknown precision mapping schema')
    spec = {k:v for k,v in metadata.items() if k != 'sha256'}
    if fingerprint(spec) != metadata.get('sha256'): raise ValueError('Precision mapping hash mismatch')
    if tuple(metadata.get('joint_order', ())) != JOINTS: raise ValueError('Mapping joint order mismatch')
    mapper = PrecisionMapper(metadata['profile'])
    if mapper.metadata() != dict(metadata): raise ValueError('Precision mapping content mismatch')
    return mapper


def _json(raw):
    def pairs(rows):
        result = {}
        for key, value in rows:
            if key in result: raise ValueError('Duplicate JSON key: ' + key)
            result[key] = value
        return result
    def invalid(value): raise ValueError('Nonfinite JSON number: ' + value)
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    fingerprint(value)  # Reject overflow as well as NaN/Infinity.
    return value


def load_profile(path, *, expected_sha256=None, role=None, identity=None):
    """Read a chosen profile. expected_sha256 is the file-byte hash, not mapping hash."""
    raw = Path(path).read_bytes()
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('Profile file SHA-256 mismatch')
    profile = _json(raw)
    if role is not None and profile.get('role') != role: raise ValueError('Profile role mismatch')
    if identity is not None and profile.get('identity') != identity: raise ValueError('Profile device identity mismatch')
    PrecisionMapper(profile)
    return profile


def mapper_from_scene(package, calibration_id, *, role, phase):
    """Bind a declared Encoder record; baked geometry is never an encoder command."""
    from scene_contract.package import verify_files
    verify_files(package.root, package.files)
    record = package.calibration['records'][calibration_id]
    application = record['application']
    if record['kind'] != 'encoder_mapping' or application['mode'] != 'runtime' or application['phase'] != phase:
        raise ValueError('Expected encoder runtime record at the requested phase; baked transforms must not be reapplied')
    def plain(value):
        if isinstance(value, Mapping): return {k:plain(v) for k,v in value.items()}
        if isinstance(value, (tuple,list)): return [plain(v) for v in value]
        return value
    parameters = (_json((package.root / record['parameters_file']).read_bytes())
                  if 'parameters_file' in record else plain(record['parameters']))
    profile = parameters['profile'] if parameters.get('schema') == MAPPING else parameters
    if profile.get('role') != role: raise ValueError('Encoder role mismatch')
    original_hash = profile.get('runtime_model_binding', {}).get('saved_urdf_sha256', profile['urdf_sha256'])
    if original_hash != record['source_model_sha256']: raise ValueError('Source model binding mismatch')
    assets = {entry.sha256: package.root / entry.path for entry in package.files}
    source_hash = profile['urdf_sha256']; target_hash = record['execution_model_sha256']
    if profile.get('runtime_model_binding',{}).get('change')=='verified_fixed_camera_links_only':
        archived=capture_coordinate_profile(profile)
        checked=profile_for_observation_model(archived,assets[target_hash],assets[original_hash])
        if checked['joints']!=profile['joints']:
            raise ValueError('Fixed-camera derivative changes Precision coordinates or limits')
    effective = profile_for_model(profile, target_hash, source_model=assets[source_hash].read_bytes(), execution_model=assets[target_hash].read_bytes())
    mapper = mapper_from_metadata(parameters) if parameters.get('schema') == MAPPING else PrecisionMapper(effective)
    if mapper.profile != effective: raise ValueError('Execution model mapping mismatch')
    return mapper


def package_asset(package, path):
    """Resolve a Manifest-owned robot input without loading a physics backend."""
    root=Path(package.root).resolve();candidate=Path(path)
    if candidate.is_absolute() or '..' in candidate.parts or '\\' in str(path):raise ValueError('Package-relative asset path required')
    target=(root/candidate).resolve()
    if not target.is_relative_to(root) or not target.is_file():raise ValueError('Missing/escaping package Asset: '+str(path))
    entry=next((f for f in package.files if f.path==candidate.as_posix()),None)
    if entry is None or hashlib.sha256(target.read_bytes()).hexdigest()!=entry.sha256:raise ValueError('Unregistered/changed package Asset: '+str(path))
    return target


def execution_urdf(package):
    records=[record for record in package.calibration['records'].values() if record['kind']=='robot_residual' and record['application']['mode']=='baked']
    if not records:
        path=package.scene['robot'].get('asset_path')
        if not path or Path(path).suffix.lower()!='.urdf':raise ValueError('Scene must declare a six-axis execution URDF in robot.asset_path or a baked Calibration binding')
        return package_asset(package,path)
    if len(records)!=1:raise ValueError('Ambiguous baked execution robot bindings')
    record=records[0]
    paths=[p for p in record['application']['asset_paths'] if str(p).endswith('.urdf')]
    if len(paths)!=1:raise ValueError('One calibrated URDF Asset required')
    path=package_asset(package,paths[0])
    if hashlib.sha256(path.read_bytes()).hexdigest()!=record['execution_model_sha256']:raise ValueError('Execution model identity mismatch')
    return path


def mujoco_dynamics_urdf(package):
    """Validate the fixed-link inertial derivative of the coordinate URDF."""
    nominal=execution_urdf(package)
    binding=package.scene['engines'].get('mujoco',{}).get('robot_dynamics')
    if not binding:
        return nominal
    if hashlib.sha256(nominal.read_bytes()).hexdigest()!=binding['source_model_sha256']:
        raise ValueError('MuJoCo dynamics source URDF differs from the coordinate model')
    derived=package_asset(package,binding['asset_path'])
    model=ET.parse(derived)
    mount=model.find("link[@name='wrist_camera_mount_link']")
    inertial=mount.find('inertial') if mount is not None else None
    if inertial is None:
        raise ValueError('MuJoCo dynamics derivative must declare wrist camera inertia')
    mount.remove(inertial)
    def structure(root):
        return ET.canonicalize(ET.tostring(root,encoding='unicode'),strip_text=True)
    if structure(model.getroot())!=structure(ET.parse(nominal).getroot()):
        raise ValueError('MuJoCo dynamics URDF may only add wrist camera inertials')
    return derived


def execution_command_bounds(mapper, bounds):
    """Require reviewed references and a single reversible motor interval per axis."""
    joints = mapper.profile['joints']
    if set(joints) != set(JOINTS) or any(joint['status'] not in ('REVIEWED_MANUAL', 'VALIDATED_MANUAL')
                                         for joint in joints.values()):
        raise ValueError('Command calibration needs reviewed references for all six joints')
    return mapper.command_limits(bounds)
