"""Read-only SO-101 calibration revision shared by Builder and Workbench."""
import hashlib
import json
from pathlib import Path

from .so101 import JOINTS, PrecisionMapper
from .effective_calibration import FILENAME, joint_profile, _mapping_identity

# Hardware measurements have their own schema. A new Scene, run or
# implementation revision does not change the saved encoder coordinates.
SCHEMA = 'so101.calibration-set/1'
HARDWARE_FILENAME = 'calibration.json'


def reference(record):
    return {key: record[key] for key in ('set_id', 'revision', 'sha256')}


def _checked(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f'보정 파일 지문 불일치 · {path}')
    return raw


def device_spec(path, spec):
    """Expand relocatable SDK paths only for explicitly versioned devices."""
    if 'calibration_set' not in spec:
        return spec
    root = Path(path).parent
    return dict(spec, calibration_path=str((root/spec['calibration_path']).resolve()),
                sdk=dict(spec['sdk'], calibration_dir=str((root/spec['sdk']['calibration_dir']).resolve())))


def read_set(configuration):
    """Read the hardware recipe and validate the selected device before use."""
    return _read(configuration, summary=False)


def calibration_summary(configuration):
    """Only return list fields. A summary cannot be passed to a device."""
    return _read(configuration, summary=True)


def _read(configuration, *, summary):
    import yaml  # Only the application readers use capture.yaml.
    config = Path(configuration).resolve()
    try:
        data = yaml.safe_load(config.read_bytes())
        if 'calibration_set' not in data:
            return None
        ref = data['calibration_set']
        master = (config.parent/ref['path']).resolve()
        workspace = config.parents[2]
        root = master.parent
        if (config.parent.parent != workspace/'devices' or master.name != HARDWARE_FILENAME
                or root.parent.parent != workspace/'calibration'
                or (root.parent.name, root.name) != (ref['set_id'], ref['revision'])):
            raise ValueError('선택한 보정본 경로가 작업공간과 다릅니다.')
        record = json.loads(master.read_bytes() if summary else _checked(master, ref['sha256']))
        if (record['schema'] != SCHEMA or record['revision'] != ref['revision']
                or record['set_id'] != ref['set_id'] or tuple(record['joint_order']) != JOINTS
                or record['units'] != 'rad' or record['coordinates'] != 'real_model_rad'
                or record['command'] != 'absolute_position' or record['physical_verified'] is not False
                or not record['roles']):
            raise ValueError('보정 ID, 버전 또는 관절 계약이 다릅니다.')
        correction = root / FILENAME
        if summary:
            return dict(revision=record['revision'], roles=tuple(record['roles']),
                        effective=bool(record['effective_sha256'] and correction.is_file()))
        inputs = data['inputs']
        for key, sha in record['input_sha256'].items():
            _checked(config.parent/inputs[key], sha)
        for role, row in record['roles'].items():
            prefix = {'leader':'leader_', 'follower':''}[role]
            spec_path = (config.parent/inputs[prefix+'device_profile']).resolve()
            spec = device_spec(spec_path, json.loads(spec_path.read_bytes()))
            profile_path = (config.parent/inputs[prefix+'calibration_profile']).resolve()
            sdk_path = root/'sdk'/role/(row['device']['id']+'.json')
            if (spec['role'] != role or spec['sdk']['id'] != row['device']['id']
                    or spec['usb_identity'] != row['device']['usb_identity']
                    or spec['sdk'].get('use_degrees') is not True
                    or spec['calibration_set'] != ref or Path(spec['calibration_path']) != sdk_path
                    or Path(spec['sdk']['calibration_dir']) != sdk_path.parent
                    or profile_path != root/'precision'/(role+'.json')):
                raise ValueError(f'{role} 장치 구성과 보정본이 다릅니다.')
            if (json.loads(_checked(sdk_path, row['sdk_sha256'])) != row['sdk']
                    or json.loads(_checked(profile_path, row['profile_sha256'])) != row['profile']
                    or row['profile']['identity']['calibration_sha256'] != row['sdk_sha256']
                    or row['profile']['urdf_sha256'] != record['input_sha256']['robot_model']
                    or row['profile']['role'] != role or set(row['sdk']) != set(JOINTS)
                    or any(row['profile']['joints'][n]['motor']['calibration'] != row['sdk'][n] for n in JOINTS)
                    or PrecisionMapper(row['profile']).metadata()['legacy_joints']):
                raise ValueError(f'{role} 모터 또는 하드웨어 캘리브레이션 파생 파일이 다릅니다.')
        record['effective'] = None
        if record['effective_sha256'] is not None:
            effective = json.loads(_checked(correction, record['effective_sha256']))
            mapping = PrecisionMapper(record['roles']['follower']['profile']).metadata()
            if not joint_profile(effective).review_ready or effective['mapping_identity'] != _mapping_identity(mapping):
                raise ValueError('Real/Sim 보정 캘리브레이션과 Follower 관절 기준이 다릅니다.')
            record['effective'] = effective
        return dict(record, path=str(master), sha256=ref['sha256'])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as exc:
        raise ValueError(f'보정본을 확인하세요 · {config} · {exc}') from exc
