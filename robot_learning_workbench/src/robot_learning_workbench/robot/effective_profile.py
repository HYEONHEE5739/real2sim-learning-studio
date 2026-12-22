"""Scene-owned forward correction and explicit local inverse review."""
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np

from .calibration import EffectiveJointCalibration, GravityTorques, JOINTS, fingerprint
from ..data.io_primitives import plain

from scene_contract.effective_calibration import (
    DeviceJointAdapter as DeviceJointAdapter,
    FILENAME as FILENAME, scene_correction,
    SCHEMA as SCHEMA,
    _gravity_identity as _gravity_identity,
    _kinematics_identity as _kinematics_identity,
    _mapping_identity as _mapping_identity,
    device_profile_path as device_profile_path,
    joint_profile as joint_profile,
)


__all__ = [
    'DeviceJointAdapter', 'EffectiveJointCalibration', 'FILENAME', 'GravityTorques', 'JOINTS',
    'RealPolicyCalibrationAdapter', 'SCHEMA', 'inverse_review', 'set_inverse_approval', 'configuration_mapping',
    'device_profile_path', 'device_side_projection', 'fingerprint', 'joint_profile',
    'load_device_profile', 'log_pipeline_correction', 'pipeline_joint_adapter',
    'pipeline_policy_adapter', 'pipeline_profile',
]


def __getattr__(name):
    # Keep the Builder optional for code that only uses the portable profile.
    if name in ('configuration_mapping', 'device_side_projection', 'load_device_profile'):
        from real2sim_builder import device_calibration

        return getattr(device_calibration, name)
    raise AttributeError(name)


def resolve_scene_profile(root, bound, snapshot, *, configuration=None, source=False,
                          selected=..., enabled=True):
    """Select one declared forward fit. A mismatch is never an implicit opt-out."""
    from scene_contract.calibration_set import follower_setup, read_set
    if not enabled:
        return None
    if selected is ...:
        selected = read_set(configuration, roles=None if source else ('follower',)) if configuration else None
    if bound and configuration and not selected:
        raise ValueError('Scene에 사용할 하드웨어 캘리브레이션을 선택하세요.')
    if selected and not (source and 'follower' not in selected['roles']):
        current = follower_setup(configuration, selected)
        if bound and plain(bound) != current:
            raise ValueError('Scene과 Follower, 영점·범위 또는 카메라/모델이 다릅니다.')
        if snapshot and not bound:
            raise ValueError('정합한 Scene에 Follower 설치 근거가 없습니다.')
    if snapshot:
        return Path(root)/snapshot, 'scene'
    return None


def pipeline_profile(package, *, configuration=None, source=False, **choices):
    bound = package.scene.get('validation', {}).get('follower_setup')
    return resolve_scene_profile(package.root, bound, scene_correction(package.files),
                                 configuration=configuration, source=source, **choices)


def correction_status(selection, *, configuration=None, enabled=True, reason=None, approved=False):
    if not enabled:
        return '사용자가 보정을 끔 · 실물 구동 불가'
    if reason:
        return '승인 무효 · ' + reason
    if approved:
        return '역변환 승인 유효 · 매 실행 현장 동의 필요'
    if not selection:
        return 'Scene 정합 미선택 · 실물 구동 불가'
    if not configuration:
        return 'Scene 정방향 가능 · Follower 미선택'
    return 'Scene 정방향 가능 · 역변환 승인 필요'


def _adapter(package, record, precision_mapper, engine='mujoco'):
    from scene_contract.transforms import resolve_transform
    from .calibration import execution_urdf, mujoco_dynamics_urdf

    base = resolve_transform(package.scene['frames'], source='robot_base', target='world')
    nominal = execution_urdf(package)
    urdf = nominal if engine in ('isaac','isaaclab') else mujoco_dynamics_urdf(package)
    return DeviceJointAdapter(record, urdf, base, precision_mapper.metadata(), gravity_reference=nominal)


def pipeline_joint_adapter(plan, *, precision_mapper=None):
    """Build the selected Scene correction once for Source or Real Evaluation."""
    from .calibration import mapper_from_scene
    from real2sim_builder.device_calibration import load_device_profile

    execution = plan.effective_settings['execution']
    physical = execution.get('mode') in ('execute', 'gripper_once')
    enabled = execution.get('device_effective_enabled', True)
    entry = plan.resolved_inputs.get('device_effective_calibration')
    if not enabled or entry is None:
        if physical:
            raise ValueError('실물 정책 명령에는 역변환을 승인한 Real/Sim 보정을 선택하세요.')
        return None, {'enabled': False, 'reason': 'profile_missing' if enabled else 'disabled'}
    package = plan.scene
    if Path(entry['path']).resolve() != (package.root/FILENAME).resolve() or not scene_correction(package.files):
        raise ValueError('선택한 Scene의 정방향 보정 원본을 사용하세요.')
    record = load_device_profile(entry['path'])
    if physical:
        require_inverse_approval(plan)
        config = plan.resolved_inputs['calibration_set']['configuration']
        if check_inverse_approval(config, package) != plan.resolved_inputs['calibration_set']['inverse_approval']:
            raise ValueError('실물 역변환 승인이 변경되었습니다.')
        from ..data.control_contract import correction_semantics
        if correction_semantics(record) != plain(entry.get('coefficients')):
            raise ValueError('검증한 Scene 정합 계수가 달라졌습니다.')
    if precision_mapper is None:
        # The physical correction belongs to the Scene's Follower even though
        # Source only reads its separately calibrated Leader.
        mapping_ids = []
        for name, item in package.calibration['records'].items():
            if item['kind'] != 'encoder_mapping' or item['application'].get('phase') != 'device_observation':
                continue
            parameters = (json.loads((package.root / item['parameters_file']).read_bytes())
                          if 'parameters_file' in item else item['parameters'])
            if parameters.get('profile', parameters).get('role') == 'follower':
                mapping_ids.append(name)
        if len(mapping_ids) != 1:
            raise ValueError('Source joint correction requires one Scene Follower observation mapping')
        precision_mapper = mapper_from_scene(package, mapping_ids[0], role='follower',
                                            phase='device_observation')
    adapter = _adapter(package, record, precision_mapper, plan.engine)
    return adapter, {'enabled': True, 'source': 'scene', 'device_id':record['device_id'],
                     'profile_name':record['profile_name']}


def log_pipeline_correction(events, state):
    if state['enabled']:
        message = f"Sim 관절 보정: {state['profile_name']} 적용 중 ({state['source']})"
    else:
        reason = {'disabled': '사용자 설정', 'profile_missing': '프로필 없음'}[state['reason']]
        message = f'Sim 관절 보정: 미적용 ({reason})'
    events({'kind': 'log', 'payload': {'level': 'info', 'message': message}})


def pipeline_policy_adapter(plan, precision_mapper):
    joint_adapter, state = pipeline_joint_adapter(plan, precision_mapper=precision_mapper)
    return (RealPolicyCalibrationAdapter(joint_adapter, precision_mapper) if joint_adapter else None), state


class RealPolicyCalibrationAdapter:
    """Translate absolute model-radian policy I/O without accessing a device."""

    def __init__(self, joint_adapter, precision_mapper):
        self.joint_adapter = joint_adapter
        real_ranges = dict(zip(JOINTS, joint_adapter.gravity.limits))
        self.mapper = precision_mapper
        from scene_contract.so101 import execution_command_bounds
        limits = execution_command_bounds(precision_mapper, real_ranges)
        self.limits = np.array([limits[name] for name in JOINTS])

    def real_to_sim(self, measured):
        return self.joint_adapter.real_to_sim(measured)

    def sim_to_real(self, target):
        return self.joint_adapter.sim_to_real(target, limits=self.limits)

    def preview(self, target):
        """Expose projection and quantization separately from bounded convergence."""
        target = np.asarray(target)
        if target.dtype.kind not in 'fiu' or target.shape != (6,) or not np.isfinite(target).all():
            raise ValueError('Six finite model targets in rad required')
        bounded = self.sim_to_real(target)
        profile = self.joint_adapter.profile
        scale = np.r_[profile.scale, 1.]
        if any(profile.sag_rad_per_nm):
            candidate = bounded + (target-self.joint_adapter.real_to_sim(bounded))/scale
        else:
            candidate = (target-np.r_[profile.offset_rad,0.])/scale
        blocked = [n for n,q,(low,high) in zip(JOINTS,candidate,self.limits)
                   if q < low-1e-12 or q > high+1e-12]
        raw = self.mapper.urdf_to_raw(dict(zip(JOINTS,bounded)))
        actual = self.mapper.raw_to_urdf(raw)
        encoded = np.array([actual[n] for n in JOINTS])
        if np.any(encoded < self.limits[:,0]) or np.any(encoded > self.limits[:,1]):
            raise ValueError('양자화한 관절 목표가 실물 구동 범위를 벗어납니다.')
        residual = self.joint_adapter.real_to_sim(encoded) - target
        return dict(model_q=target.tolist(), inverse_q=candidate.tolist(), limited_q=bounded.tolist(),
                    quantized_q=encoded.tolist(), residual_rad=residual.tolist(), blocked_axes=blocked)


def _package(scene):
    if hasattr(scene, 'scene'):
        return scene
    from scene_contract.package import load_scene
    path = Path(scene)
    return load_scene(path/'scene.json' if path.is_dir() else path)


def scene_geometry(package):
    """Physical camera frames, original sensor grids and the robot mounting pose."""
    from scene_contract.transforms import resolve_transform
    from real2sim_builder.cameras import package_rectification
    frames = package.scene['frames']
    rectification = package_rectification(package)
    cameras = {}
    for role in ('side','wrist'):
        camera = package.scene['cameras'][role]
        frame = camera['frame_id']
        parent = 'world' if role == 'side' else frames[frame]['parent']
        grid = rectification.get(role)
        cameras[role] = dict(parent=parent,pose=resolve_transform(frames,source=frame,target=parent).tolist(),
                             raw_K=grid['raw_K'] if grid else plain(camera['K']),
                             raw_distortion=grid['raw_distortion'] if grid else plain(camera['distortion']),
                             **{k:plain(camera[k]) for k in ('K','resolution','distortion')})
    return dict(cameras=cameras, base=resolve_transform(frames,source='robot_base',target='world').tolist())


def _context(configuration, scene, selected=None):
    from scene_contract.calibration_set import follower_setup, read_set
    from real2sim_builder.device_calibration import load_device_profile
    from .calibration import PrecisionMapper

    package = _package(scene)
    selected = selected or read_set(configuration, roles=('follower',), cameras=True)
    choice = pipeline_profile(package, configuration=configuration, selected=selected)
    if not choice or not selected:
        raise ValueError('정밀 정합한 최종 Scene과 Follower 보정을 선택하세요.')
    record = load_device_profile(choice[0])
    profile = joint_profile(record)
    fit = record.get('scene_fit', {})
    if record.get('inverse_approved') is not False or not profile.review_ready:
        raise ValueError('정방향 전용으로 발행한 독립 검증 완료 Scene이 필요합니다.')
    from real2sim_builder.calibration.markerless import recording_issue
    if reason := recording_issue(profile,fit):
        raise ValueError(reason)
    held = np.asarray(fit.get('holdout_q', []))
    if (held.ndim != 2 or held.shape[1] != 6 or held.dtype.kind not in 'fiu' or not np.isfinite(held).all()
            or len(np.unique(held[:,:5],axis=0)) < 3 or len(held) != len(fit.get('holdout', []))
            or set(fit['holdout']) & set(fit.get('train', []))):
        raise ValueError('정합에 사용하지 않은 독립 검증 자세 3개 이상이 필요합니다.')
    setup = follower_setup(configuration, selected)
    if record['device_id'] != setup['device_id']:
        raise ValueError('정합 대상 Follower가 다릅니다.')
    mapper = PrecisionMapper(selected['roles']['follower']['profile'])
    adapter = RealPolicyCalibrationAdapter(_adapter(package, record, mapper), mapper)
    joint = adapter.joint_adapter
    target = dict(setup=setup, gravity=_gravity_identity(joint.gravity), **scene_geometry(package),
                  execution=_kinematics_identity(joint.gravity), limits=adapter.limits.tolist(),
                  coefficients={k:list(getattr(profile,k)) for k in ('scale','offset_rad','sag_rad_per_nm')})
    return target, held, adapter


def inverse_review(configuration, scene, *, evidence=None):
    """Review independent measured poses without constructing or contacting a device."""
    context = _context(configuration, scene)
    if evidence is None:
        from real2sim_builder.files import read
        saved = read(_device_path(configuration)).get('inverse_approval')
        if saved:
            try:
                approved, _ = _verify(saved, context)
                return dict(approved, status=correction_status(True,approved=True),
                            reviewer=saved['reviewer'], approved_at=saved['approved_at'])
            except (ValueError,KeyError,TypeError) as exc:
                return dict(_review(context,None), status=correction_status(True,reason=str(exc)))
    return _review(context,evidence)


def _review(context, evidence):
    target, held, adapter = context
    result = dict(target=target, holdout_q=held.tolist(), rows=[], issues=[], valid=False)
    if evidence is None:
        result['issues'].append('검증한 설치 조건, 현장 점검 근거와 독립 자세별 실측 RAW·기준 모델 각도가 필요합니다.')
        result['status'] = correction_status(True,configuration=target['setup'])
        return result
    if isinstance(evidence, (str,Path)):
        from ..data.io_primitives import read_json
        evidence = read_json(evidence)
    if not isinstance(evidence, dict) or evidence.get('setup') != target:
        raise ValueError('검증한 Follower·설치·카메라·정합 대상과 현재 선택이 다릅니다.')
    inspection = evidence.get('inspection')
    samples = evidence.get('measurements')
    if not isinstance(inspection, str) or not inspection.strip():
        result['issues'].append('현장 설치 점검 근거가 필요합니다.')
    if not isinstance(samples, list) or len(samples) != len(held):
        result['issues'].append('독립 검증 자세마다 현장 실측값을 한 번씩 입력하세요.')
        return result
    joints = adapter.mapper.profile['joints']
    tolerance = np.deg2rad([(joints[n].get('review') or joints[n]['validation'])['tolerance_deg'] for n in JOINTS])
    for i,(sample,q) in enumerate(zip(samples,held),1):
        try:
            raw = sample['raw']
            if len(raw)!=6 or any(type(v) is not int for v in raw):
                raise ValueError('6축 실측 RAW 정수가 필요합니다.')
            for n,v in zip(JOINTS,raw):
                motor = joints[n]['motor']['calibration']
                if not motor['range_min'] <= v <= motor['range_max']:
                    raise ValueError(n+' 실측 RAW가 하드웨어 범위를 벗어납니다.')
            measured = adapter.mapper.raw_to_urdf(dict(zip(JOINTS,raw)))
            observed = np.array([measured[n] for n in JOINTS])
            row = adapter.preview(sample['model_q'])
            row['measured_q'] = observed.tolist()
            row['observation_error_rad'] = (adapter.real_to_sim(observed)-row['model_q']).tolist()
            result['rows'].append(row)
            errors = np.maximum.reduce([abs(observed-q), np.abs(row['observation_error_rad']),
                                        np.abs(row['residual_rad'])])
            if row['blocked_axes']:
                raise ValueError('목표가 관절 한계를 초과합니다 · '+', '.join(row['blocked_axes']))
            if np.any(errors>tolerance):
                raise ValueError('실측 또는 왕복 오차 초과 · '+', '.join(np.asarray(JOINTS)[errors>tolerance]))
        except (ValueError, KeyError, TypeError) as exc:
            result['issues'].append(f'독립 자세 {i} · {exc}')
    result.update(valid=not result['issues'], evidence=dict(inspection=inspection,measurements=samples))
    return result


def _device_path(configuration):
    path = Path(configuration)
    if (path.name != 'capture.yaml' or path.parent.parent.name != 'devices' or path.is_symlink()
            or path.parent.is_symlink() or not path.is_file()):
        raise ValueError('로컬 devices 폴더의 장치 설정을 선택하세요.')
    return path.resolve()


def set_inverse_approval(configuration, scene, *, review=None, reviewer=''):
    """Atomically change only local consent. The published Scene remains forward-only."""
    from real2sim_builder.files import read
    from .registration import update_device_consent
    config = _device_path(configuration)
    data = read(config)
    if review is None:
        decision = None
        status = '역변환 승인 취소 · 실물 구동 불가'
    else:
        if not isinstance(reviewer,str) or not reviewer.strip() or not review.get('valid'):
            raise ValueError('독립 자세와 현장 근거를 확인하고 검토자 이름을 입력하세요.')
        checked = inverse_review(config, scene, evidence=dict(review['evidence'],setup=review['target']))
        if checked != review:
            raise ValueError('검토 후 대상 또는 검증 근거가 변경되었습니다.')
        approval = dict(reviewer=reviewer.strip(), approved_at=datetime.now(timezone.utc).isoformat(),
                        target=checked['target'], holdout=checked['holdout_q'],
                        evidence=checked['evidence'], rows=checked['rows'])
        decision = dict(approval,seal=fingerprint(approval))
        status = correction_status(True,approved=True)
    update_device_consent(config,'inverse_approval',decision,data)
    return dict(status=status, approved=review is not None)


def check_inverse_approval(configuration, scene, *, selected=None):
    from real2sim_builder.files import read
    approval = read(_device_path(configuration)).get('inverse_approval')
    if not approval:
        raise ValueError('실물 역변환 승인이 필요합니다.')
    _, seal = _verify(approval, _context(configuration, scene, selected))
    return seal


def _verify(approval, context):
    target, held, _ = context
    unsigned = dict(approval)
    seal = unsigned.pop('seal',None)
    if not seal or fingerprint(unsigned) != seal or not str(approval.get('reviewer','')).strip():
        raise ValueError('역변환 승인 근거가 변경되었습니다.')
    if approval['target'] != target or approval['holdout'] != held.tolist():
        raise ValueError('승인한 Follower, 기구학, 정합 계수 또는 설치 조건이 다릅니다.')
    checked = _review(context,dict(approval['evidence'],setup=target))
    if not checked['valid'] or checked['rows'] != approval['rows']:
        raise ValueError('현장 측정값과 저장된 역변환 검증 결과가 다릅니다.')
    return checked, seal


def require_inverse_approval(plan):
    """The active device may revoke or supersede a reviewed command between ticks."""
    from real2sim_builder.files import read
    entry = plan.resolved_inputs.get('calibration_set') or {}
    seal = entry.get('inverse_approval')
    if not entry.get('configuration') or not seal:
        raise ValueError('실물 역변환 승인이 필요합니다.')
    approval = read(_device_path(entry['configuration'])).get('inverse_approval') or {}
    if approval.pop('seal',None) != seal or fingerprint(approval) != seal:
        raise ValueError('역변환 승인이 취소되었거나 근거가 변경되었습니다.')
