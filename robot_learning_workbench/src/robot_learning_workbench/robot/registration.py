"""Local SO101 configuration ownership and USB identity discovery, never activation."""
from pathlib import Path
import copy,re,uuid
from ..data.native import file_sha256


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
    mapper_from_metadata(a);mapper_from_metadata(b)
    from real2sim_builder.capture import mapping_coordinates_equal as coordinates_equal
    return coordinates_equal(a,b)


def save_configuration(workspace,name,recipe):
    from real2sim_builder.files import write
    workspace=Path(workspace).resolve();slug=re.sub('[^a-z0-9]+','-',name.lower()).strip('-')or'so101'
    from scene_contract.naming import reserve_directory
    root=reserve_directory(workspace/'devices',slug)
    write(root/'capture.yaml',recipe);return root/'capture.yaml'


def bind_configuration(project,path,workspace):
    from real2sim_builder.project import Project
    from real2sim_builder.files import read,write
    import os
    project=Project(project);project.require_writable();path=Path(path).resolve();workspace=Path(workspace).resolve()
    if not path.is_relative_to(workspace/'devices')or not path.is_file():raise ValueError('Device configuration must be owned by workspace/devices')
    from real2sim_builder.candidate import exclusive
    binding = {'path':os.path.relpath(path,project.root),'sha256':file_sha256(path),'automatic_connect':False}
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
    if missing := required - inputs.keys():
        raise ValueError('장치 구성 필수 입력 누락: ' + ', '.join(sorted(missing)))
    for key, value in inputs.items():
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
        role = {'device_profile':'follower', 'leader_device_profile':'leader'}.get(key)
        if role:
            spec = read(dependency)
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

    devices = Path(workspace).resolve() / 'devices'
    try:
        recent = devices / read(devices/'.active_configuration.json')['path']
    except (OSError, ValueError, KeyError, TypeError):
        recent = None
    for path in (preferred, recent, devices/'so-101-device/capture.yaml'):
        if path:
            try:
                return validate_device_configuration(workspace, path)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError):
                continue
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
    slug = re.sub('[^a-z0-9]+','-',name.lower()).strip('-') or 'so101'
    root = devices / slug
    existing = Path(existing).resolve() if existing else None
    previous=read(existing)if existing else None;unchanged={}
    if choices['robot']=='so101':
        serials=[]
        for role,key in(('follower','device_profile'),('leader','leader_device_profile')):
            selected=choices.get(role)
            if not selected or not selected.get('serial'):raise ValueError(role+': choose a device with stable USB identity')
            serials.append(selected['serial'])
            if previous and key in previous['inputs']:
                source=(existing.parent/previous['inputs'][key]).resolve();spec=read(source);identity=spec.get('usb_identity',{})
                if spec.get('role')==role and identity.get('serial')==selected['serial']and all(identity.get(k)is None or selected.get(k)==identity[k]for k in('vid','pid')):unchanged[key]=str(source)
        if len(set(serials))!=2:raise ValueError('Leader and Follower must be different USB devices')
    same_pair = len(unchanged) == 2
    same_cameras_only = (previous is not None and choices['robot'] == 'cameras'
                         and not {'device_profile', 'leader_device_profile'} & previous['inputs'].keys())
    same_devices = same_pair or same_cameras_only
    path = root / 'capture.yaml'
    updating = existing == path
    if updating and not same_devices:
        raise ValueError('로봇 구성이 바뀌면 새 이름으로 저장하고 해당 장치의 보정을 준비하세요.')
    recipe={'schema_version':1,'stage':'scene_capture','inputs':{},'execution':{'device_source':'hardware'},'output':{'directory':str(Path(workspace).resolve()/'capture/new-session')}}
    copied_profile = None
    if updating:
        recipe = copy.deepcopy(previous)
    elif same_pair:
        recipe=copy.deepcopy(previous);recipe.pop('engine',None);recipe['inputs'].pop('project',None);recipe['inputs'].pop('candidate',None)
        recipe['stage']='capture_session'if previous['stage']!='scene_capture'else'scene_capture'
        recipe['inputs']={k:str((existing.parent/v).resolve())for k,v in recipe['inputs'].items()}
        from .effective_profile import device_profile_path, load_device_profile
        old_profile = device_profile_path(existing)
        if old_profile.is_file():
            copied_profile = load_device_profile(old_profile)
            copied_profile['device_id'] = root.name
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
        if updating and not destination.resolve().is_relative_to(root):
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
    if not updating:
        try:
            root.mkdir(parents=True, exist_ok=False)
        except FileExistsError as error:
            raise ValueError('이미 있는 구성 이름입니다. 저장 구성에서 선택하거나 새 이름을 입력하세요.') from error
    if not direct and (not destination.is_file() or read(destination) != cameras):
        write(destination, cameras)
    if not updating and choices['robot']=='so101':
        for role,key in(('follower','device_profile'),('leader','leader_device_profile')):
            if key in unchanged:recipe['inputs'][key]=unchanged[key];continue
            selected=choices[role];identifier='so101_'+role+'_'+re.sub('[^a-zA-Z0-9_-]','_',selected['serial'])
            calibration=root/'calibration'/role/(identifier+'.json');calibration.parent.mkdir(parents=True)
            spec={'role':role,'usb_identity':{k:selected.get(k)for k in('serial','vid','pid')},'calibration_path':str(calibration),'sdk':{'id':identifier,'port':selected['path'],'use_degrees':True,'calibration_dir':str(calibration.parent)}}
            write(root/(role+'.json'),spec);recipe['inputs'][key]=str(root/(role+'.json'))
    if copied_profile is not None:
        write(device_profile_path(path), copied_profile)
    if not updating or recipe != previous:
        write(path, recipe)
    return path
