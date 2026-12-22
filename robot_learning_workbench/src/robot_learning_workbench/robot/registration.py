"""Local SO101 configuration ownership and USB identity discovery, never activation."""
from pathlib import Path
import copy,re,uuid
from scene_contract.naming import readable_name
from ..recipe import output_conflict


def discover():
    # pySerial3.5 comports reports USB identity through OS metadata, without opening a bus.
    # https://pyserial.readthedocs.io/en/latest/tools.html#serial.tools.list_ports.comports
    from serial.tools.list_ports import comports
    serial=[{'path':p.device,'serial':p.serial_number,'vid':p.vid,'pid':p.pid,'description':p.description}for p in comports()]
    cameras=[{'path':str(p),'resolved':str(p.resolve()),'id':p.name}for p in sorted(Path('/dev/v4l/by-id').glob('*-video-index0'))]
    return {'serial':serial,'cameras':cameras}


def resolve_serial(identity,inventory=None):
    if not identity.get('serial'):raise ValueError('Stable USB serial identity required; tty number does not establish role')
    rows=discover()['serial']if inventory is None else inventory
    matches=[p for p in rows if p.get('serial')==identity['serial']and all(identity.get(k)is None or p.get(k)==identity[k]for k in('vid','pid'))]
    if len(matches)!=1:raise ValueError('USB identity missing or not unique (ambiguous); select the actual device')
    return matches[0]['path']


def verify_serial(identity,port):
    """Fresh identity of the connected Linux port; selection still checks uniqueness.

    PySerial 3.5 SysFS reads only this tty's OS metadata, without opening the bus.
    Keep full discovery outside the time-bounded control loop.
    """
    if not identity.get('serial'):raise ValueError('Stable USB identity required')
    try:
        from serial.tools.list_ports_linux import SysFS
        observed=SysFS(str(Path(port).resolve()))
        valid=observed.serial_number==identity['serial']and all(
            identity.get(key)is None or getattr(observed,key,None)==identity[key]for key in('vid','pid'))
    except (ImportError,OSError,AttributeError)as error:
        raise ValueError('Connected USB identity cannot be verified')from error
    if not valid:raise ValueError('Connected USB identity changed')


def mapping_coordinates_equal(a,b):
    """Connection port is local metadata; all measured coordinate/motor parameters stay exact."""
    from .calibration import mapper_from_metadata
    left, right = (mapper_from_metadata(mapping).profile for mapping in (a,b))
    for profile in (left, right):
        profile['identity'].pop('port',None)
    return left==right


def _create_device_directory(root):
    try:
        root.mkdir(parents=True)
    except FileExistsError as error:
        raise ValueError(output_conflict(root)) from error


def update_device_consent(config, field, value, previous):
    """Commit one local decision without reviving a concurrent revocation."""
    import fcntl
    import os
    from real2sim_builder.files import read, write

    lock = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = read(config)
        if value is None:
            data.pop(field,None)
        elif (data.get(field) != previous.get(field)
              or data.get('calibration_set') != previous.get('calibration_set')):
            raise ValueError('검토 중 장치 또는 승인이 변경되었습니다. 다시 확인하세요.')
        else:
            data[field] = value
        write(config, data, json_format=True)
    finally:
        os.close(lock)


def set_alignment(workspace, configuration, *, path=None, approved_content=None):
    """Attach only the file the operator inspected to the current Follower."""
    from types import SimpleNamespace
    from scene_contract.calibration_set import read_set
    from scene_contract.so101 import PrecisionMapper
    from real2sim_builder.files import read
    from .alignment import InstalledPath
    import os

    config = Path(configuration).resolve()
    if config.name != 'capture.yaml' or config.parent.parent != Path(workspace).resolve()/'devices':
        raise ValueError('작업공간에서 저장한 장치 구성을 선택하세요.')
    data = read(config)
    selection = None
    if path is not None:
        selected = read_set(config, roles=('follower',))
        if not selected:
            raise ValueError('Follower 하드웨어 캘리브레이션을 먼저 선택하세요.')
        role = selected['roles']['follower']
        follower = SimpleNamespace(usb_identity=role['device']['usb_identity'],
                                   profile=role['profile'], precision_mapper=PrecisionMapper(role['profile']))
        entry = dict(path=str(Path(path).resolve()), approved_content=approved_content)
        InstalledPath(SimpleNamespace(resolved_inputs=dict(
            robot_model=dict(path=config.parent/data['inputs']['robot_model']), teleop_alignment=entry)), follower)
        selection = dict(entry,path=os.path.relpath(entry['path'],config.parent))
    update_device_consent(config,'teleop_alignment',selection,data)
    return dict(path=str(config))


def save_configuration(workspace,name,recipe):
    from real2sim_builder.files import write
    root = Path(workspace).resolve()/'devices'/readable_name(name)
    _create_device_directory(root)
    write(root/'capture.yaml',recipe);return root/'capture.yaml'


def bind_configuration(project,path,workspace):
    from real2sim_builder.project import Project
    from real2sim_builder.files import read,write
    import os
    project=Project(project);project.require_writable();path=Path(path).resolve();workspace=Path(workspace).resolve()
    if not path.is_relative_to(workspace/'devices')or not path.is_file():raise ValueError('Device configuration must be owned by workspace/devices')
    from real2sim_builder.candidate import exclusive
    binding = {'path':os.path.relpath(path,project.root),'automatic_connect':False}
    with exclusive(project):
        info=read(project.root/'project.yaml')
        if info.get('device_configuration') != binding:
            info['device_configuration'] = binding
            write(project.root/'project.yaml',info)


def bound_configuration(project, workspace):
    from real2sim_builder.project import bound_configuration as resolve

    return resolve(project, workspace)


def catalog_configurations(workspace, *, check_inputs=True):
    """Keep readable setup drafts selectable, and diagnose their missing inputs."""
    from real2sim_builder.files import CATALOG_ERRORS, catalog_mapping

    devices=Path(workspace).resolve()/'devices'
    for path in sorted(devices.glob('*/capture.yaml')):
        if path.parent.name.startswith(('.', '_')) or path.is_symlink() or path.parent.is_symlink():
            continue
        recipe=catalog_mapping(path)
        if recipe.get('stage') not in ('scene_capture','capture_session') or not isinstance(recipe.get('inputs'),dict):
            continue
        if not check_inputs:
            yield path, None
            continue
        try:
            validate_device_configuration(workspace,path)
        except (*CATALOG_ERRORS,RuntimeError) as error:
            yield path, str(error)
        else:
            yield path, None


def validate_device_configuration(workspace, path):
    """Check saved Recipe and its file dependencies without opening devices."""
    from real2sim_builder.files import read

    devices = Path(workspace).resolve() / 'devices'
    path = Path(path).resolve()
    if path.name != 'capture.yaml' or path.parent.parent != devices or path.parent.name.startswith('_'):
        raise ValueError('워크스페이스의 저장 장치 구성(capture.yaml)을 선택하세요.')
    recipe = read(path)
    if not isinstance(recipe, dict) or recipe.get('stage') not in ('scene_capture', 'capture_session'):
        raise ValueError(f'{path}: Scene Prepare 장치 구성이 필요합니다.')
    from scene_contract.calibration_set import read_set, device_spec
    selected = read_set(path)
    inputs = recipe.get('inputs')
    if not isinstance(inputs, dict) or any(not isinstance(value, str) or not value for value in inputs.values()):
        raise ValueError(f'{path}: 입력의 저장 파일 경로를 확인하세요.')
    opts = recipe.get('execution', {})
    direct = (recipe['stage'] == 'capture_session' and opts.get('purpose') == 'manual'
              and opts.get('direct_sight') is True)
    required = {'leader_device_profile', 'leader_calibration_profile'} if direct else {'camera_config'}
    if recipe['stage'] == 'capture_session':
        required |= {'device_profile', 'calibration_profile', 'robot_model'}
        if 'leader_device_profile' in inputs:
            required.add('leader_calibration_profile')
    if selected and not direct:
        if 'leader' not in selected['roles']:
            required.discard('leader_calibration_profile')
        if 'follower' not in selected['roles'] and not inputs.get('camera_config'):
            required.discard('camera_config')
    if missing := required - inputs.keys():
        raise ValueError('장치 구성 필수 입력 누락: ' + ', '.join(sorted(missing)))
    for key, value in inputs.items():
        role = {'device_profile':'follower', 'leader_device_profile':'leader'}.get(key)
        if selected and (role or key in ('calibration_profile','leader_calibration_profile')):
            continue
        dependency = (path.parent / value).resolve()
        if key == 'project':
            continue  # Scene Prepare supplies the selected Project for each session.
        if not dependency.is_file():
            raise ValueError(f'{key}: 저장 파일이 없습니다 ({dependency})')
        if key in ('calibration_profile','leader_calibration_profile') and not isinstance(read(dependency),dict):
            raise ValueError(f'{key}: Precision 보정 파일이 손상되었습니다 ({dependency})')
        if key == 'camera_config':
            camera_data = read(dependency)
            cameras = camera_data.get('cameras', {}) if isinstance(camera_data, dict) else {}
            if not isinstance(cameras, dict) or any(
                    not isinstance(cameras.get(name), dict) or cameras[name].get('index_or_path') in (None, '')
                    for name in ('side', 'wrist')) or cameras['side']['index_or_path'] == cameras['wrist']['index_or_path']:
                raise ValueError(f'{dependency}: 서로 다른 Side/Wrist 카메라가 필요합니다.')
        if role:
            spec = device_spec(dependency, read(dependency))
            calibration = Path(spec['calibration_path'])
            sdk = spec['sdk']
            if (spec['role'] != role or not calibration.is_absolute()
                    or calibration.name != sdk['id'] + '.json'
                    or Path(sdk['calibration_dir']).resolve() != calibration.parent.resolve()):
                raise ValueError(f'{dependency}: SDK 장치 ID와 보정 경로가 일치해야 합니다.')
            if not calibration.is_file():
                raise ValueError(f'{role} SDK 보정 파일이 없습니다 ({calibration}). 보정된 구성을 선택하세요.')
            if not isinstance(read(calibration),dict):
                raise ValueError(f'{role} SDK 보정 파일이 손상되었습니다 ({calibration}).')
    return path


def recent_device_configuration(workspace, *, preferred=None):
    from real2sim_builder.files import read
    import yaml

    if preferred:
        return validate_device_configuration(workspace, preferred)
    devices = Path(workspace).resolve() / 'devices'
    try:
        recent = devices / read(devices/'.active_configuration.json')['path']
        return validate_device_configuration(workspace, recent)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError):
        return None


def activate_device_configuration(workspace, configuration, *, project=None):
    from real2sim_builder.files import read, write

    path = validate_device_configuration(workspace, configuration)
    if project:
        bind_configuration(project, path, workspace)
    state = path.parent.parent / '.active_configuration.json'
    choice = {'path': path.relative_to(state.parent).as_posix()}
    try:
        previous = read(state)
    except (OSError, ValueError):
        previous = None
    if choice != previous:
        write(state, choice)
    return path


def configure_selected(workspace,name,choices,*,existing=None):
    """Persist explicit device choices; never invent motor/Precision calibration."""
    from real2sim_builder.files import write,read
    if choices.get('robot')not in('so101','cameras'):raise ValueError('Unsupported robot; register its model and SDK before use')
    direct = choices.get('direct_sight') is True
    if direct:
        if choices['robot'] != 'so101':
            raise ValueError('직접 시야 Teleop에는 Leader와 Follower가 필요합니다.')
    elif any(choices.get(key) in (None, '') for key in ('side', 'wrist')) or choices['side'] == choices['wrist']:
        raise ValueError('Choose distinct Side/Wrist cameras')
    devices = Path(workspace).resolve() / 'devices'
    slug = readable_name(name)
    root = devices / slug
    existing = Path(existing).resolve() if existing else None
    path = root / 'capture.yaml'
    updating = existing == path
    if not updating and (root.exists() or root.is_symlink()):
        raise ValueError(output_conflict(root))
    previous=read(existing)if existing else None;unchanged={}
    selected_roles = [role for role in ('leader','follower') if choices.get(role)]
    if choices['robot']=='so101':
        if not selected_roles or direct and len(selected_roles)!=2:
            raise ValueError('사용할 로봇을 선택하세요. 직접 시야 Teleop에는 두 역할이 모두 필요합니다.')
        serials=[]
        for role,key in(('follower','device_profile'),('leader','leader_device_profile')):
            if role not in selected_roles:continue
            selected=choices.get(role)
            if not selected or not selected.get('serial'):raise ValueError(role+': choose a device with stable USB identity')
            serials.append(selected['serial'])
            if previous and key in previous['inputs']:
                source=(existing.parent/previous['inputs'][key]).resolve();spec=read(source);identity=spec.get('usb_identity',{})
                if spec.get('role')==role and identity.get('serial')==selected['serial']and all(identity.get(k)is None or selected.get(k)==identity[k]for k in('vid','pid')):unchanged[key]=str(source)
        if len(set(serials))!=len(serials):raise ValueError('Leader and Follower must be different USB devices')
    same_pair = bool(unchanged) and len(unchanged)==len(selected_roles)==sum(
        k in previous['inputs'] for k in ('device_profile','leader_device_profile'))
    same_cameras_only = (previous is not None and choices['robot'] == 'cameras'
                         and not {'device_profile', 'leader_device_profile'} & previous['inputs'].keys())
    same_devices = same_pair or same_cameras_only
    if updating and not same_devices:
        raise ValueError('로봇 구성이 바뀌면 새 이름으로 저장하고 해당 장치의 보정을 준비하세요.')
    recipe={'schema_version':1,'stage':'scene_capture','inputs':{},'execution':{'device_source':'hardware'},'output':{'directory':str(Path(workspace).resolve()/'capture/new-session')}}
    if updating:
        recipe = copy.deepcopy(previous)
    elif same_pair:
        recipe=copy.deepcopy(previous);recipe.pop('inverse_approval',None);recipe.pop('teleop_alignment',None);recipe.pop('engine',None);recipe['inputs'].pop('project',None);recipe['inputs'].pop('candidate',None)
        recipe['stage']='capture_session'if previous['stage']!='scene_capture'else'scene_capture'
        recipe['inputs']={k:str((existing.parent/v).resolve())for k,v in recipe['inputs'].items()}
    if direct:
        # A fresh pair is a calibration draft. Apply and Prepare still require
        # both SDK/Precision profiles and the selected model.
        recipe['stage'] = 'capture_session'
        recipe['inputs'].pop('camera_config', None)
        recipe['execution'].update(purpose='manual', direct_sight=True, record_control=False)
    else:
        old_camera = previous['inputs'].get('camera_config') if same_devices else None
        source = (existing.parent / old_camera).resolve() if old_camera else None
        destination = source if updating and source else root / 'cameras.json'
        if updating and not previous.get('calibration_set') and not destination.resolve().is_relative_to(root):
            raise ValueError('공유 카메라 설정을 분리하려면 새 이름으로 저장하세요.')
        if updating and not source:
            source = destination
        cameras = (read(source) if source and source.is_file() else
                   {'cameras': {key: {'width':640, 'height':480, 'fps':30} for key in ('side', 'wrist')}})
        for key in ('side', 'wrist'):
            cameras['cameras'][key]['index_or_path'] = choices[key]
        if not updating or not old_camera:
            recipe['inputs']['camera_config'] = str(destination)
        if recipe['execution'].get('direct_sight') is True:
            recipe['execution']['direct_sight'] = False
    if choices.get('robot_model'):
        model = Path(choices['robot_model']).resolve()
        if not model.is_relative_to(devices.parent) or not model.is_file():
            raise ValueError('작업공간의 로봇 URDF를 선택하세요.')
        if not updating or not previous.get('calibration_set') or (
                existing.parent/previous['inputs']['robot_model']).resolve()!=model:
            recipe['inputs']['robot_model'] = str(model)
    if previous and previous.get('calibration_set') and (same_devices or updating):
        if not updating or recipe!=previous or not direct and cameras!=read(destination):
            raise ValueError('발행된 보정본의 모델·카메라는 고정됩니다. 새 장치 설정으로 등록하세요.')
        return existing
    if not updating:
        _create_device_directory(root)
    if not direct and (not destination.is_file() or read(destination) != cameras):
        write(destination, cameras)
    if not updating and choices['robot']=='so101':
        for role,key in(('follower','device_profile'),('leader','leader_device_profile')):
            if role not in selected_roles:continue
            if key in unchanged:recipe['inputs'][key]=unchanged[key];continue
            selected=choices[role];identifier='so101_'+role+'_'+re.sub('[^a-zA-Z0-9_-]','_',selected['serial'])
            calibration=root/'calibration'/role/(identifier+'.json')
            spec={'role':role,'usb_identity':{k:selected.get(k)for k in('serial','vid','pid')},'calibration_path':str(calibration),'sdk':{'id':identifier,'port':selected['path'],'use_degrees':True,'calibration_dir':str(calibration.parent)}}
            write(root/(role+'.json'),spec);recipe['inputs'][key]=str(root/(role+'.json'))
    if not updating or recipe != previous:
        write(path, recipe)
    return path


def publish_calibration(workspace, source, destination, data, *, evidence=None, measured=None, before_publish=None):
    """Expose the device only after the single immutable measurement is complete."""
    import os
    import shutil
    from tempfile import TemporaryDirectory
    from datetime import datetime, timezone
    from real2sim_builder.files import read
    from scene_contract.calibration_set import HARDWARE_FILENAME, SCHEMA, read_set, reference
    from scene_contract.so101 import JOINTS, joint_specs
    from scene_contract.atomic import sync_directory, write_atomic_bytes
    from ..data.io_primitives import atomic_json

    workspace, source, destination = (Path(p).resolve() for p in (workspace, source, destination))
    base = destination.parent
    if (base.parent != workspace/'devices' or destination.name != 'capture.yaml' or destination.exists()
            or source.parent.parent != workspace/'devices' or source == destination):
        raise ValueError('새 장치 구성에만 보정본을 발행할 수 있습니다.')
    parent = read_set(source)
    set_id = parent['set_id'] if parent else 'so101-'+uuid.uuid4().hex
    family = workspace/'calibration'/set_id
    family.mkdir(parents=True, exist_ok=True)
    if family.resolve().parent != workspace/'calibration':
        raise ValueError('보정본 발행 경로를 확인하세요.')
    number = max((int(p.name[1:]) for p in family.glob('r*') if p.name[1:].isdigit()), default=0)+1
    revision = f'r{number:03d}'
    root = family/revision
    config = copy.deepcopy(data)
    config.pop('inverse_approval', None)
    inputs = {k:str((source.parent/v).resolve()) for k,v in config['inputs'].items()
              if k not in ('candidate','project','source_robot_model')}
    roles, specs = {}, {}
    proof = list(parent['evidence']) if parent else []
    if evidence:
        proof.append(Path(evidence).resolve().relative_to(workspace).as_posix())
    master = root/HARDWARE_FILENAME
    ref = dict(set_id=set_id, revision=revision, path=os.path.relpath(master,base))
    for role, prefix in (('follower',''),('leader','leader_')):
        key = prefix+'device_profile'
        if measured and role == measured[0]['role']:
            spec, profile = copy.deepcopy(measured)
        elif parent and role in parent['roles']:
            spec = read(inputs[key])
            profile = parent['roles'][role]['profile']
        else:
            continue
        ident = spec['sdk']['id']
        if not re.fullmatch(r'[A-Za-z0-9_-]+',ident) or not spec['usb_identity'].get('serial'):
            raise ValueError('SDK ID와 USB 식별 정보를 확인하세요.')
        roles[role] = dict(profile=profile, device=dict(id=ident,usb_identity=spec['usb_identity']))
        inputs[prefix+'calibration_profile'] = str(master)
        inputs[key] = str(base/(role+'.json'))
        spec['calibration_path'] = f'sdk/{role}/{ident}.json'
        spec['sdk']['calibration_dir'] = f'sdk/{role}'
        specs[role] = dict(spec, calibration_set=ref)
    if not roles:
        raise ValueError('저장할 관절 보정이 없습니다.')
    record = dict(schema=SCHEMA, set_id=set_id, revision=revision, parent=reference(parent) if parent else None,
                  created_at=datetime.now(timezone.utc).isoformat(), joint_order=list(JOINTS), units='rad',
                  coordinates='real_model_rad', command='absolute_position', physical_verified=False,
                  roles=roles, kinematics=joint_specs(inputs['robot_model']), evidence=proof)
    draft = base/('.'+uuid.uuid4().hex+'.yaml')
    created = []
    try:
        with TemporaryDirectory(dir=family, prefix='.publishing-') as tmp:
            pending = Path(tmp)
            if 'camera_config' in inputs:
                camera = Path(inputs['camera_config'])
                if camera.is_file() and not parent:
                    snapshot = 'cameras' + camera.suffix
                    write_atomic_bytes(pending/snapshot, camera.read_bytes(), exclusive=True)
                    inputs['camera_config'] = str(root/snapshot)
            config['calibration_set'] = ref
            config['inputs'] = {k:os.path.relpath(v,base) for k,v in inputs.items()}
            config['output'] = {'directory':'../../capture/new-session'}
            if alignment := config.get('teleop_alignment'):
                if measured and measured[0]['role'] == 'follower':
                    config.pop('teleop_alignment')
                else:
                    alignment['path'] = os.path.relpath(source.parent/alignment['path'],base)
            atomic_json(pending/HARDWARE_FILENAME,record,exclusive=True)
            for role, spec in specs.items():
                path = base/(role+'.json')
                atomic_json(path,spec,exclusive=True)
                created.append((path,path.lstat()))
            atomic_json(draft,config,exclusive=True)
            pending.rename(root)
            created.append((root,root.lstat()))
            sync_directory(family)
        read_set(draft)
        if before_publish:
            before_publish(draft)
        os.link(draft,destination)
        created.append((destination,draft.lstat()))
        sync_directory(base)
    except BaseException:
        for path, stamp in reversed(created):
            try:
                if os.path.samestat(stamp,path.lstat()):
                    if path == root:
                        shutil.rmtree(path)
                    else:
                        path.unlink()
            except FileNotFoundError:
                pass
        if not any(family.iterdir()):
            family.rmdir()
        raise
    finally:
        draft.unlink(missing_ok=True)
    return destination
