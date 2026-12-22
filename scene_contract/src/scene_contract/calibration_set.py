"""Read only the selected roles of a hardware measurement, never a video fit."""
import json
from pathlib import Path

from .so101 import JOINTS, PrecisionMapper, joint_specs
from .effective_calibration import mapping_coordinates

SCHEMA = 'so101.calibration-set/1'
HARDWARE_FILENAME = 'calibration.json'


def reference(record):
    return {key: record[key] for key in ('set_id', 'revision')}


def device_spec(path, spec):
    """The SDK needs a local directory and ID even with in-memory registers."""
    if 'calibration_set' not in spec:
        return spec
    root = Path(path).parent
    return dict(spec, calibration_path=str((root/spec['calibration_path']).resolve()),
                sdk=dict(spec['sdk'], calibration_dir=str((root/spec['sdk']['calibration_dir']).resolve())))


def _header(config):
    import yaml
    try:
        data = yaml.safe_load(config.read_bytes())
        if 'calibration_set' not in data:
            return data, None
        ref = data['calibration_set']
        master = (config.parent/ref['path']).resolve()
        workspace = config.parents[2]
        root = master.parent
        if (config.parent.parent != workspace/'devices' or master.name != HARDWARE_FILENAME
                or root.parent.parent != workspace/'calibration'
                or (root.parent.name, root.name) != (ref['set_id'], ref['revision'])):
            raise ValueError('선택한 보정본 경로가 작업공간과 다릅니다.')
        record = json.loads(master.read_bytes())
        if (record['schema'] != SCHEMA or reference(record) != reference(ref)
                or tuple(record['joint_order']) != JOINTS or record['units'] != 'rad'
                or record['coordinates'] != 'real_model_rad' or record['command'] != 'absolute_position'
                or record['physical_verified'] is not False or not record['roles']
                or not set(record['roles']) <= {'leader','follower'}):
            raise ValueError('보정 ID, 버전 또는 관절 계약이 다릅니다.')
        return data, dict(record, path=str(master))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as exc:
        raise ValueError(f'보정본을 확인하세요 · {config} · {exc}') from exc


def calibration_summary(configuration):
    _, record = _header(Path(configuration).resolve())
    return dict(revision=record['revision'], roles=tuple(record['roles'])) if record else None


def _camera_setup(path):
    import yaml
    cameras = yaml.safe_load(path.read_bytes())['cameras']
    result = {}
    for role in ('side', 'wrist'):
        row = cameras[role]
        if not isinstance(row, dict) or row.get('index_or_path') in ('', None):
            raise ValueError(f'{role} 카메라 식별 정보가 없습니다.')
        result[role] = {k:v for k,v in row.items() if k not in ('name','label','memo','description')}
    if result['side']['index_or_path'] == result['wrist']['index_or_path']:
        raise ValueError('Side/Wrist 카메라는 다른 장치여야 합니다.')
    return result


def read_set(configuration, *, roles=None, cameras=False):
    """The recorded profile owns the zeros and all six motor register values."""
    import yaml
    config = Path(configuration).resolve()
    data, record = _header(config)
    if not record:
        return None
    try:
        inputs = data['inputs']
        selected = {}
        for role in (record['roles'] if roles is None else roles):
            prefix = {'leader':'leader_', 'follower':''}[role]
            if role not in record['roles']:
                raise ValueError(f'{role} 하드웨어 캘리브레이션이 없습니다.')
            row = record['roles'][role]
            profile, device = row['profile'], row['device']
            spec_path = (config.parent/inputs[prefix+'device_profile']).resolve()
            spec = json.loads(spec_path.read_bytes())
            identifier = device['id'] + ('.json' if prefix else '')
            if (spec['role'] != role or spec['sdk']['id'] != device['id']
                    or not spec['usb_identity'].get('serial') or spec['usb_identity'] != device['usb_identity']
                    or spec['sdk'].get('use_degrees') is not True
                    or reference(spec['calibration_set']) != reference(record)
                    or profile['role'] != role or profile['identity']['role'] != role
                    or profile['identity']['id'] != identifier):
                raise ValueError(f'{role} 장치 구성과 보정본이 다릅니다.')
            mapper = PrecisionMapper(profile)
            sdk = {name:profile['joints'][name]['motor']['calibration'] for name in JOINTS}
            if row.get('sdk', sdk) != sdk or set(mapper.profile['joints']) != set(JOINTS):
                raise ValueError(f'{role} 모터 또는 하드웨어 캘리브레이션 측정값이 다릅니다.')
            selected[role] = dict(profile=profile, device=device, sdk=sdk)
        model = joint_specs(config.parent/inputs['robot_model'])
        if any(row['profile']['joints'][n]['limits'] != model[n]['limits']
               for row in selected.values() for n in JOINTS):
            raise ValueError('선택 모델의 관절 범위와 보정값이 다릅니다.')
        if record.get('kinematics', model) != model:
            raise ValueError('선택한 로봇 모델의 기구학이 다릅니다.')
        if cameras:
            record['cameras'] = _camera_setup(config.parent/inputs['camera_config'])
        record['kinematics'] = model
        record['roles'] = selected
        return record
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as exc:
        raise ValueError(f'보정본을 확인하세요 · {config} · {exc}') from exc


def follower_setup(configuration, selected=None):
    """Comparable physical values, independent of a Leader or revision label."""
    if selected is None:
        selected = read_set(configuration, roles=('follower',), cameras=True)
    if not selected or 'follower' not in selected['roles']:
        raise ValueError('Follower 하드웨어 캘리브레이션을 선택하세요.')
    row = selected['roles']['follower']
    cameras = selected.get('cameras')
    if not cameras:
        import yaml
        config = Path(configuration)
        cameras = _camera_setup(config.parent/yaml.safe_load(config.read_bytes())['inputs']['camera_config'])
    return dict(device_id=row['device']['id'], usb_identity=row['device']['usb_identity'],
                kinematics=selected['kinematics'], cameras=cameras, **mapping_coordinates(row['profile']))
