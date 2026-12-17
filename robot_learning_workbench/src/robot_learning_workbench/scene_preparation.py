"""Scene material preparation using the existing Builder Project/Evidence contract."""
from pathlib import Path
from real2sim_builder.project import Project
from real2sim_builder.files import CATALOG_ERRORS,catalog_rows,read,write,sha
from real2sim_builder.candidate import exclusive
from real2sim_builder.scene import local_path


def list_scenes(workspace):
    return [{'project': str(project.root), 'id': project.info['id'], 'name': project.info['name']}
            for project in catalog_projects(workspace)]


def catalog_projects(workspace):
    """Share the Project-item boundary across the Studio selectors."""
    root = Path(workspace).resolve() / 'scenes'
    for path in sorted(root.glob('*/project.yaml')):
        if path.parent.name.startswith(('.', '_')) or path.is_symlink() or path.parent.is_symlink():
            continue
        try:
            project = Project(path.parent, read_only=True)
            if all(isinstance(project.info.get(key), str) and project.info[key] for key in ('id', 'name')):
                yield project
        except CATALOG_ERRORS:
            continue


def create_scene(workspace,name):
    return scene_details(Project.create(Path(workspace)/'scenes',name).root)


def robot_variants(workspace):
    """Discover named and versioned Workspace Rigs; no new database/loader."""
    rows=[];sources=set();workspace=Path(workspace).resolve()
    rigs=workspace/'robot_rigs'
    paths=set(rigs.glob('*/rig.yaml'))|set(rigs.glob('*/v*/rig.yaml'))
    for path in sorted(paths):
        if any(part.startswith(('.', '_')) for part in path.relative_to(rigs).parts):continue
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(rigs):continue
            record=read(path)
            if record.get('schema')!='real2sim.robot-rig/1':continue
            source=local_path(path.parent,record['source_robot'])
            model=local_path(path.parent,record['model']['path'])
            if not source.is_file() or not model.is_file() or not record['files'] or any(
                    not local_path(path.parent,name).is_file() for name in record['files']):
                continue
            version=path.parent.name if path.parent.parent!=rigs else None
            label=record['name']if version is None or record.get('status')=='FINAL_VISUAL_MODEL'else record['name']+' · '+version+' · '+record['mount_status']
            rig={'name':record['name'],'version':version,'label':label,'rig':str(path.resolve()),'path':str(model),
                 'model_sha256':record['model']['sha256'],'mount_status':record['mount_status'],'calibration_status':record['calibration_status']}
            source_hash=record['source_robot_sha256']
            if not all(isinstance(value,str) and value for value in (rig['name'],rig['model_sha256'],source_hash)):
                continue
        except (*CATALOG_ERRORS, RuntimeError):
            continue
        if source_hash not in sources:
            rows.append({'name':'SO-ARM101','rig':None,'path':str(source),'model_sha256':source_hash})
            sources.add(source_hash)
        rows.append(rig)
    return rows


def select_robot_rig(path,rig_path):
    """An explicit Scene preparation choice; existing Candidates are unchanged."""
    import os
    from real2sim_builder.evidence import load_robot_rig
    project=Project(path);project.require_writable()
    selected=None
    if rig_path:
        rig_path=Path(rig_path).resolve()
        if not rig_path.is_relative_to(project.workspace/'robot_rigs'):raise ValueError('Select a Workspace-owned Robot Rig')
        load_robot_rig(rig_path)
        selected={'path':os.path.relpath(rig_path,project.root),'sha256':sha(rig_path)}
    with exclusive(project):
        project.prune_missing_inputs()
        info=project.info
        if selected:info['robot_rig']=selected
        else:info.pop('robot_rig',None)
        write(project.root/'project.yaml',info)
    return scene_details(project.root)


def scene_details(path):
    project=Project(path,read_only=True);inputs=[];errors=[]
    try:
        evidence=project.read_evidence(resolve=False)
        if not isinstance(evidence,dict):raise ValueError('Evidence index must be a mapping')
    except FileNotFoundError:
        evidence={}
    except CATALOG_ERRORS as error:
        evidence={};errors.append('Evidence: '+str(error))
    for kind,key in [('image','images'),('video','videos'),('document','documents'),('robot','robot_inputs'),('capture','capture_sessions')]:
        for row in catalog_rows(evidence,key):
            try:
                file=local_path(project.root,row['path'])
                file.stat()
                if not file.is_file():raise ValueError('Indexed input is not a file')
                status='CHANGED'if row.get('sha256')and sha(file)!=row['sha256']else'REGISTERED'
                inputs.append({'kind':kind,'path':row['path'],'sha256':row.get('sha256'),'status':status,'role':row.get('role'),'name':row.get('original_name')or Path(row.get('source')or row['path']).name,
                               'removable':_editable_input(kind,row)})
            except FileNotFoundError:
                continue
            except (*CATALOG_ERRORS,RuntimeError) as error:
                errors.append(f'{key}: {error}')
    from real2sim_builder.evidence import scene_memo
    try:
        memo=scene_memo(project)
    except FileNotFoundError:
        memo={'text':'','saved':False}
    except CATALOG_ERRORS as error:
        memo={'text':'','saved':False};errors.append('Scene Memo: '+str(error))
    ready=False;needs=['Scene/Candidate not created; inputs may be saved independently']
    current=project.root/'working/current_scene.yaml'
    if current.is_file():
        from real2sim_builder.scene import validate
        try:validate(read(current),project.root,complete=True);ready=True;needs=[]
        except FileNotFoundError:needs=['Scene 실행에 필요한 파일이 누락되었습니다.']
        except CATALOG_ERRORS as error:needs=[str(error)]
    return {'project':str(project.root),'id':project.info['id'],'name':project.info['name'],'inputs':inputs,'notes':memo['text'],'notes_saved':memo['saved'],'scene_memo':{k:v for k,v in memo.items()if k!='text'},'reconstruction_ready':ready,'needs':needs+errors,'catalog_errors':errors,'device_configuration':project.info.get('device_configuration'),'execution_packages':project.existing_package_records(catalog_rows(project.info,'execution_packages')),
        'robot_variants':robot_variants(project.workspace),'robot_rig':project.info.get('robot_rig')}


def save_inputs(path,files,notes,*,scene_state=None):
    """No input is required. Store context first; geometry import is explicit later."""
    from real2sim_builder.evidence import add_video,copy_input,save_scene_memo
    project=Project(path);project.require_writable()
    if notes is not None and not isinstance(notes,str):raise ValueError('Scene notes must be text')
    entries=[(Path(p['path']).resolve(),p.get('role','scene_photo'))if isinstance(p,dict)else(Path(p).resolve(),'scene_photo')for p in files]
    files=[file for file,role in entries]
    for file in files:
        if not file.is_file():raise FileNotFoundError(file)
        if file.suffix.lower() in ('.glb','.gltf'):raise ValueError('LEGACY_UNSUPPORTED: GLB/glTF 입력은 제거되었습니다. 실측 치수와 RGB 또는 OBJ/STL을 사용하세요.')
    # A single upload declares one static layout. Later uploads remain separate
    # unless the caller explicitly selects the same layout; Capture is never relabelled.
    from uuid import uuid4
    from real2sim_builder.observations import register_image
    from real2sim_builder.scene import identifier
    state=identifier(scene_state)if scene_state else 'photos_'+uuid4().hex[:12]
    if entries:
        project.prune_missing_inputs()
    for file,role in entries:
        with exclusive(project):
            suffix=file.suffix.lower()
            if role!='attachment' and suffix in('.png','.jpg','.jpeg','.webp','.tif','.tiff'):
                digest=sha(file)
                images=project.read_evidence(resolve=False)['images']
                existing=next((i for i in images if i.get('sha256')==digest and i.get('scene_state_id')and i.get('role')==role),None)
                if existing:
                    if scene_state and existing['scene_state_id']!=scene_state:raise ValueError('Existing RGB belongs to another static layout')
                else:
                    used={row['camera'] for row in images}
                    index=len(images)+1
                    while f'external_view_{index:03d}' in used:index+=1
                    row=register_image(project,file,camera=f'external_view_{index:03d}',camera_type='external',scene_state=state,role=role)
                    evidence=project.read_evidence(resolve=False)
                    next(i for i in evidence['images']if i['id']==row['id'])['physical_camera_id']=None
                    project.write_evidence(evidence)
                    project.invalidate()
            elif suffix in('.mp4','.mov','.avi'):
                if role=='model_reference':raise ValueError('Scene Video belongs in Scene inputs, not Model Reference images')
                digest=sha(file)
                existing=next((row for row in project.read_evidence(resolve=False)['videos']
                               if row.get('sha256')==digest and row.get('role')=='scene_video'),None)
                if existing and scene_state and existing['scene_state_id']!=scene_state:
                    raise ValueError('Existing video belongs to another static layout')
                if not existing:
                    add_video(project,file,camera='reference',max_frames=15,role='scene_video',scene_state=state)
            else:
                if suffix in('.urdf','.obj','.usd','.usda','.usdc'):
                    from real2sim_builder.export import copy_native_asset,verify_native_closure
                    stored=copy_native_asset(file,project.root/'input/models');verify_native_closure(project.root,stored.relative_to(project.root).as_posix());relative=stored.relative_to(project.root).as_posix()
                else:relative=copy_input(project,file,'models'if suffix=='.stl'else'metadata')
                evidence=project.read_evidence(resolve=False);key='robot_inputs'if suffix=='.urdf'else'documents'
                rows=evidence.setdefault(key,[])
                if not any(row['path']==relative for row in rows):rows.append({'path':relative,'sha256':sha(project.root/relative),'source':str(file),'status':'UNVERIFIED_INPUT'})
                project.write_evidence(evidence);project.invalidate()
    if notes is not None:save_scene_memo(project,notes)
    return scene_details(project.root)


def _editable_input(kind, row):
    directories = {'image': {'scene_photos', 'model_references'}, 'video': {'media'},
                   'document': {'metadata', 'models'}, 'robot': {'models'}}
    parts = Path(row['path']).parts
    return (len(parts) >= 3 and parts[0] == 'input' and '..' not in parts
            and parts[1] in directories.get(kind, ())
            and not (row.get('capture_manifest') or row.get('session_id') or row.get('source_video')))


def exclude_input(project, item):
    """Remove a manually supplied input from the evidence index, keeping its bytes."""
    with exclusive(project):
        evidence = project.read_evidence(resolve=False)
        kind, path = item['kind'], item['path']
        key = {'image': 'images', 'video': 'videos', 'document': 'documents', 'robot': 'robot_inputs'}.get(kind)
        rows = evidence.get(key, [])
        removed = [row for row in rows if row['path'] == path and _editable_input(kind, row)]
        if not removed:
            raise ValueError('제외할 수 있는 Scene 자료를 찾지 못했습니다.')
        if key == 'videos':
            frames = [row for row in evidence['images'] if row.get('source_video') == path
                      and not (row.get('capture_manifest') or row.get('session_id'))]
            evidence['images'] = [row for row in evidence['images'] if row not in frames]
        else:
            frames = removed if key == 'images' else []
        ids = {row['id'] for row in frames if row.get('id')}
        paths = {row['path'] for row in frames}
        for field in ('landmarks', 'masks'):
            if field in evidence:
                evidence[field] = [row for row in evidence[field] if (row.get('image_id') or row.get('observation')) not in ids
                                   and row.get('image') not in paths]
        evidence[key] = [row for row in rows if row not in removed]
        project.write_evidence(evidence)
        project.prune_missing_packages()
        project.invalidate()


def _registered_scene_path(project, record):
    path = record.get('path')
    if not isinstance(path, str) or not path:
        return None
    try:
        return (project.root / path / 'scene.json').resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def _read_registered_scene_metadata(scene, record):
    """Check the index, manifest and scene metadata without reading mesh/media files."""
    manifest = scene.parent / 'manifest.json'
    if sha(manifest) != record['manifest_sha256']:
        raise ValueError('Registered Manifest hash changed')
    files = read(manifest)['files']
    scene_files = [row for row in files if row['path'] == 'scene.json']
    if len(scene_files) != 1 or sha(scene) != scene_files[0]['sha256']:
        raise ValueError('Registered scene.json hash changed or is missing from Manifest')
    metadata = read(scene)
    if any(metadata[key] != record[key] for key in ('scene_id', 'revision')):
        raise ValueError('Registered Scene identity changed')
    return metadata, files


def _catalog_engine_profiles(project, record, engines, mode):
    profiles = {}
    reason = None
    for engine in engines:
        try:
            relative = record.get('engine_profiles', {}).get(engine, {}).get(mode)
            if relative is None:
                continue
            path = (project.root / relative).resolve()
            if not path.is_relative_to(project.root):
                raise ValueError('Native settings outside Project')
            settings = read(path)
            if settings['render_type'] != 'native' or settings['simulation_mode'] != mode or any(
                settings['scene_identity'][key] != record[key]
                for key in ('scene_id', 'revision', 'manifest_sha256')
            ):
                raise ValueError('Native settings identity changed')
            profiles[engine] = relative if mode == 'pose' else str(path)
        except FileNotFoundError:
            reason = f'{engine}: Native 실행 설정 누락'
        except (*CATALOG_ERRORS, RuntimeError) as error:
            reason = f'{engine}: {error}'
    if not profiles and reason is None:
        readiness = record.get('execution_readiness') or {}
        needs = [
            note for status in readiness.values() for note in status.get('needs', [])
            if isinstance(note, str)
        ]
        reason = '; '.join(needs) or f'Native {mode.title()} profile required; this Package is not executable'
    return profiles, reason


def execution_scenes(workspace, *, mode='pose', project_path=None):
    """List registered Native revisions for the requested mode without a full asset scan."""
    import time

    begin = time.monotonic_ns()
    if project_path is None:
        projects = catalog_projects(workspace)
    else:
        try:
            projects = (Project(project_path, read_only=True),)
        except FileNotFoundError:
            projects = ()
    rows = []
    for project in projects:
        registrations = list(catalog_rows(project.info, 'execution_packages'))
        for record in registrations:
            try:
                scene = _registered_scene_path(project, record)
                if scene is None or not scene.parent.is_dir():
                    continue
                if mode == 'physics' and not scene.is_relative_to(project.root):
                    continue
                if not all(isinstance(record.get(key), str) and record[key]
                           for key in ('scene_id', 'revision', 'manifest_sha256')):
                    continue
            except (*CATALOG_ERRORS, RuntimeError):
                continue

            valid = True
            try:
                metadata, _ = _read_registered_scene_metadata(scene, record)
                profiles, reason = _catalog_engine_profiles(project, record, metadata['engines'], mode)
            except FileNotFoundError:
                continue
            except (*CATALOG_ERRORS, RuntimeError) as error:
                valid, reason, profiles = False, str(error), {}
            row = {
                'name': project.info['name'], 'revision': record['revision'],
                'last_registered': registrations[-1].get('revision'),
                'project': str(project.root), 'project_id': project.info['id'],
                'scene_id': record['scene_id'], 'scene': str(scene),
                'engines': sorted(profiles), 'engine_config': profiles,
                'manifest_sha256': record['manifest_sha256'], 'valid': valid, 'reason': reason,
                'readiness': record.get('execution_readiness', {}),
                'asset_integrity': 'CHECKED_AT_PREPARE',
            }
            if valid and (ref := metadata.get('validation',{}).get('calibration_set')):
                row['calibration_set'] = ref
                try:
                    row['calibration_inputs'] = evaluation_device_inputs(project, ref)
                except (*CATALOG_ERRORS,RuntimeError) as exc:
                    # Keep old revisions usable for independent, simulation-only work.
                    row['calibration_error'] = str(exc)
            former = record.get('previous_path')
            if isinstance(former, str) and former:
                row['previous_scene'] = str(project.root / former / 'scene.json')
            rows.append(row)
    return {'scenes': rows, 'catalog_ms': (time.monotonic_ns() - begin) / 1e6}


def resolve_registered_pose(project, scene, engine, *, with_calibration=False):
    """Bind a chosen package to its registered Pose profile before device setup."""
    from real2sim_builder.files import relocated_export_path

    scene = relocated_export_path(Path(scene).resolve()).resolve()
    matches = [
        record for record in catalog_rows(project.info, 'execution_packages')
        if _registered_scene_path(project, record) == scene
    ]
    if len(matches) != 1:
        raise ValueError('Choose a registered executable Scene Package')
    record = matches[0]
    metadata, files = _read_registered_scene_metadata(scene, record)
    engine_key = 'isaac' if engine == 'isaaclab' else engine
    settings_path = record.get('engine_profiles', {}).get(engine_key, {}).get('pose')
    if engine_key not in ('isaac', 'mujoco') or not settings_path:
        needs = record.get('execution_readiness', {}).get(engine_key, {}).get('needs', [])
        raise ValueError(f'Native Pose is unavailable for {engine_key}: ' +
                         '; '.join(needs or ['No registered Native Pose profile']))
    if with_calibration:
        from scene_contract.effective_calibration import FILENAME
        profile = next((row['sha256'] for row in files if row['path'] == FILENAME), None)
        return scene, settings_path, metadata.get('validation', {}).get('calibration_set'), profile
    return scene, settings_path


def scene_registration(project, revision=None):
    records=project.info.get('execution_packages',[])
    if not records:raise ValueError('선택한 Scene에 이 엔진의 실행 Package가 등록되지 않았습니다.')
    if revision:
        matches = [row for row in catalog_rows(project.info, 'execution_packages') if row.get('revision') == revision]
        if len(matches) != 1:
            raise ValueError(f'등록된 Scene 버전이 없거나 모호합니다: {revision}')
        return matches[0]
    return records[-1]


def registered_scene(project, revision=None, *, engine=None):
    """Resolve a Project registration to its exact Package and Physics settings."""
    from scene_contract.package import load_scene, SceneIdentity

    record = scene_registration(project, revision)
    scene = (project.root / record['path'] / 'scene.json').resolve()
    if not scene.is_relative_to(project.root):
        raise ValueError('Scene 실행 자산은 선택 Project 내부에 있어야 합니다.')
    if not scene.is_file():
        raise FileNotFoundError(f'등록된 Scene 패키지 누락 · {scene}')
    identity = SceneIdentity(record['scene_id'], record['revision'], record['manifest_sha256'])
    package = load_scene(scene, expected=identity, check_evidence=False)
    if engine is None:
        return package, {'scene': str(scene)}
    engine_key = 'isaac' if engine == 'isaaclab' else engine
    if engine_key not in ('mujoco', 'isaac'):
        raise ValueError('MuJoCo 또는 Isaac을 선택하세요.')
    settings_path=record.get('engine_profiles',{}).get(engine_key,{}).get('physics')
    if not settings_path:
        needs=record.get('execution_readiness',{}).get(engine_key,{}).get('needs',[])
        raise ValueError(f"{record['revision']} · {engine_key}: Native Physics 실행 준비가 부족합니다. "
                         + '; '.join(needs))
    settings=(project.root/settings_path).resolve()
    if not settings.is_relative_to(project.root):raise ValueError('Scene 실행 설정은 선택 Project 내부에 있어야 합니다.')
    if engine_key not in package.scene['engines']:raise ValueError('Scene Package가 선택 엔진을 지원하지 않습니다.')
    config=read(settings)
    if config.get('render_type')!='native'or config.get('simulation_mode')!='physics':raise ValueError('Source에는 Native Physics 설정이 필요합니다. Native Pose는 영상 비교용입니다.')
    if config.get('scene_identity') != {'scene_id': identity.scene_id, 'revision': identity.revision,
                                        'manifest_sha256': identity.manifest_sha256}:
        raise ValueError('Native Physics 실행 설정의 Scene identity가 다릅니다.')
    return package, {'scene': str(scene), 'engine_config': str(settings)}


def evaluation_device_inputs(project, ref):
    """Catalog projection only. Prepare still checks all selected bytes."""
    from .robot.registration import bound_configuration
    cfg = bound_configuration(project.root, project.root.parent.parent)
    if not cfg:
        raise ValueError('프로젝트에 장치 보정본을 연결하세요.')
    data = read(cfg)
    if any(data.get('calibration_set',{}).get(k)!=ref[k] for k in ('sha256','revision','set_id')):
        raise ValueError('프로젝트의 보정 버전과 다릅니다.')
    return {key:str((cfg.parent/data['inputs'][key]).resolve())
            for key in ('device_profile','calibration_profile','camera_config')}


def source_inputs(path,engine,revision=None, *, configuration=None):
    """Resolve the registered Physics Package and the Project's Leader settings."""
    from .robot.registration import bound_configuration

    project = path if isinstance(path, Project) else Project(path, read_only=True)
    _, inputs = registered_scene(project, revision, engine=engine)
    workspace=project.root.parent.parent;configuration=configuration or bound_configuration(project.root,workspace)
    if configuration is None:raise ValueError('이 Scene에 장치 설정이 없습니다. Scene Prepare에서 Leader 장치 구성을 저장하세요.')
    config = read(configuration)
    selected = config.get('inputs',{})
    if config.get('calibration_set') and not selected.get('leader_calibration_profile'):
        raise ValueError('Source 입력에는 Leader 관절 보정이 필요합니다.')
    device=selected.get('leader_device_profile')
    if not device:raise ValueError('이 Scene의 장치 설정에 Leader가 없습니다.')
    leader=(configuration.parent/device).resolve()
    if read(leader).get('role')!='leader':raise ValueError('Source는 Leader만 읽으며 실제 Follower를 제어하지 않습니다.')
    inputs['device_profile'] = str(leader)
    if profile := selected.get('leader_calibration_profile'):
        inputs['leader_calibration_profile']=str((configuration.parent/profile).resolve())
        if source := selected.get('source_robot_model') or (config.get('calibration_set') and selected.get('robot_model')):
            inputs['source_robot_model']=str((configuration.parent/source).resolve())
    return {'name':project.info['name'],'project':str(project.root),'configuration':str(configuration),
            'inputs':inputs}
