"""Short Builder calls used by the two session screens; no device connections."""
from pathlib import Path


def saved_snapshots(project):
    """Restore registered captures through the existing readers, without device IO."""
    from real2sim_builder.capture import load_session
    from real2sim_builder.files import read
    from real2sim_builder.scene import local_path
    rows=[];errors=[];seen=set()
    evidence=project.read_evidence(resolve=False)
    for record in evidence.get('capture_sessions',[]):
        try:
            root=local_path(project.root,record['path']).parent
            if root in seen:continue
            seen.add(root);stored=read(root/'capture_manifest.yaml')
            layouts={s.get('scene_state_id')for s in stored.get('snapshots',[])}
            if stored.get('schema')=='real2sim.snapshot/1'and len(layouts)>1:
                from real2sim_builder.capture import load_snapshots
                batches=[load_snapshots(root,scene_state=layout)for layout in sorted(layouts)]
                manifest=batches[0][0];samples=[sample for _,rows,_ in batches for sample in rows]
            else:manifest,samples,_=load_session(root)
            for sample in samples:
                images={i['camera']:str(local_path(root,i['path']))for i in sample['images']}
                for image in sample['images']:
                    if image.get('runtime_baseline'):images['sim_'+image['camera']]=str(local_path(root,image['runtime_baseline']['path']))
                metadata_path=local_path(root,sample['metadata_path']) if sample.get('metadata_path') else None
                state=read(metadata_path.parent/'state.json') if metadata_path else sample
                warnings=read(metadata_path).get('quality_warnings',[]) if metadata_path else []
                unix_ns=state.get('timestamps',{}).get('follower',{}).get('end',{}).get('unix_ns',state.get('unix_ns'))
                rows.append(dict(id=sample['id'],path=str(root),images=images,q_measured=sample['q_measured'],unix_ns=unix_ns,
                    eligible_for_calibration=sample.get('quality',{}).get('eligible_for_calibration'),
                    quality=warnings,stability=state.get('real_stability',{}),
                    timestamp_ns=sample['timestamp_ns'],session_id=manifest.get('session_identity',manifest['session_id']),paired=any(n.startswith('sim_')for n in images)))
        except (OSError,ValueError,KeyError,TypeError)as error:errors.append(record['path']+': '+str(error))
    for record in evidence.get('documents',[]):
        if record.get('role')!='unbound_sdk_camera_observation':continue
        try:
            path=local_path(project.root,record['path']);root=path.parent
            if not(root/'COMPLETE').is_file():raise ValueError('Incomplete observation')
            data=read(path);images={n:str(local_path(root,n+'.png'))for n in data['camera_timing']}
            if any(not Path(p).is_file()for p in images.values()):raise ValueError('Missing observation image')
            rows.append(dict(id=root.name,path=str(root),images=images,q_measured=[],unix_ns=data['camera_timing']['side']['read_end']['unix_ns'],
                session_id=data['session_id'],paired=False,kind='scene_materials'))
        except (OSError,ValueError,KeyError,TypeError)as error:errors.append(record['path']+': '+str(error))
    return sorted(rows,key=lambda row:(row.get('unix_ns')or 0,row['path'],row['id'])),errors


def catalog(path,workspace=None):
    from real2sim_builder.project import Project
    from real2sim_builder.capture_archive import missing_capture_folders
    project=Project(path,read_only=True)
    from ..scene_preparation import scene_details
    details=scene_details(project.root)
    details['inputs']=_scene_materials(project,details['inputs'])
    evidence=project.read_evidence(resolve=False)
    details['snapshots'],details['snapshot_errors']=saved_snapshots(project)
    details['missing_snapshots']=missing_capture_folders(project,evidence)
    if workspace:
        from ..robot.registration import bound_configuration
        binding=bound_configuration(project.root,workspace);details['configuration_path']=str(binding)if binding else None
    return {**details,'project':str(project.root),'name':project.info['name'],'id':project.info['id']}


def _scene_materials(project,rows):
    evidence=project.read_evidence(resolve=False);observations=project.root/'input/observations'
    capture_paths={row['path']for row in evidence.get('images',[])if row.get('capture_manifest')or Path(row.get('source')or'').is_relative_to(observations)}
    capture_paths.update(row['path']for row in evidence.get('documents',[])if row.get('role')=='unbound_sdk_camera_observation')
    # The preparation sidebar edits supplied materials, not the capture archive.
    return [row for row in rows if row['kind']!='capture'and row['path']not in capture_paths]


def save_materials(arguments):
    from real2sim_builder.candidate import exclusive
    from real2sim_builder.evidence import save_scene_memo
    from real2sim_builder.project import Project
    from ..scene_preparation import exclude_input, save_inputs, scene_details, select_robot_rig

    project=Project(arguments['path'])
    result={'project':str(project.root)}
    notes=arguments.get('notes')
    with exclusive(project):
        if 'rig_path' in arguments:
            result['robot_rig']=select_robot_rig(project.root,arguments['rig_path'])['robot_rig']
        if notes is not None:
            memo=save_scene_memo(project,notes)
            result.update(notes=memo['text'],notes_saved=memo['saved'],
                          scene_memo={k:v for k,v in memo.items() if k!='text'})
        details=None
        if arguments.get('files'):
            details=save_inputs(project.root,arguments['files'],None)
        if arguments.get('exclude'):
            exclude_input(project,arguments['exclude'])
            details=scene_details(project.root)
        if details is not None:
            result['inputs']=_scene_materials(project,details['inputs'])
    return result


def _execution_metadata(project,record):
    """Catalog integrity is limited to metadata; Prepare verifies all assets."""
    from ..data.native import file_sha256
    from real2sim_builder.files import read
    scene=(project.root/record['path']/'scene.json').resolve()
    if file_sha256(scene.parent/'manifest.json')!=record['manifest_sha256']:raise ValueError('Registered Manifest hash changed')
    metadata=read(scene)
    if (metadata['scene_id'],metadata['revision'])!=(record['scene_id'],record['revision']):raise ValueError('Registered Scene identity changed')
    return scene,metadata


def execution_scenes(workspace):
    import time
    begin=time.monotonic_ns()
    from ..scene_preparation import list_scenes
    from real2sim_builder.project import Project
    rows=[]
    for item in list_scenes(workspace):
        project=Project(item['project'],read_only=True);registered=project.info.get('execution_packages',[])
        for record in registered:
            scene=(project.root/record['path']/'scene.json').resolve()
            try:
                scene,metadata=_execution_metadata(project,record);valid=True;reason=None
                configs={key:modes['pose']for key,modes in record.get('engine_profiles',{}).items()if 'pose'in modes}
                engines=sorted(set(configs)&set(metadata['engines']))
                if not engines:
                    reason='; '.join(n for r in record.get('execution_readiness',{}).values()for n in r.get('needs',[]))or'Native Pose profile required; this Package is not executable'
            except (ValueError,OSError,KeyError)as error:
                valid=False;reason=str(error);engines=[];configs={}
            rows.append({'name':item['name'],'revision':record['revision'],'project':item['project'],'project_id':project.info['id'],'scene_id':record['scene_id'],'scene':str(scene),
                'engines':engines,'engine_config':configs,'manifest_sha256':record['manifest_sha256'],
                'valid':valid,'reason':reason,'asset_integrity':'CHECKED_AT_PREPARE'})
    return {'scenes':rows,'catalog_ms':(time.monotonic_ns()-begin)/1e6}


def real_sim_setup(workspace,project,scene,engine):
    import time
    begin=time.monotonic_ns()
    from real2sim_builder.project import Project
    from real2sim_builder.files import read
    from ..robot.registration import bound_configuration
    project=Project(project,read_only=True);scene=Path(scene).resolve();engine_key='isaac'if engine=='isaaclab'else engine
    matches=[r for r in project.info.get('execution_packages',[])if(project.root/r['path']/'scene.json').resolve()==scene]
    if len(matches)!=1:raise ValueError('Choose a registered executable Scene Package')
    registered=matches[0];_execution_metadata(project,registered)
    settings_path=registered.get('engine_profiles',{}).get(engine_key,{}).get('pose')
    if engine_key not in('isaac','mujoco')or not settings_path:
        needs=registered.get('execution_readiness',{}).get(engine_key,{}).get('needs',[])
        raise ValueError('Native Pose is unavailable for '+engine_key+': '+'; '.join(needs or ['No registered Native Pose profile']))
    config=bound_configuration(project.root,workspace)
    if config is None:raise ValueError('장치 구성이 없습니다. Scene Prepare의 장치 설정을 먼저 저장하세요.')
    data=read(config);keys=('device_profile','calibration_profile','leader_device_profile','leader_calibration_profile','camera_config','robot_model','source_robot_model');inputs={k:str((config.parent/v).resolve())for k,v in data['inputs'].items()if k in keys}
    required={'device_profile','calibration_profile','camera_config','robot_model'}
    if not required<=inputs.keys():raise ValueError('Follower의 Model/Precision/Camera 구성을 확인하세요.')
    settings=(project.root/settings_path).resolve()
    if not settings.is_relative_to(project.root):raise ValueError('Scene engine settings escaped selected Project')
    values=read(settings)
    if values.get('render_type')!='native'or values.get('simulation_mode')!='pose':raise ValueError('Real/Sim requires Native Pose settings')
    inputs.update(project=str(project.root),scene=str(scene),engine_config=str(settings))
    recipe={'schema_version':1,'stage':'paired_session','engine':engine,'inputs':inputs,'execution':{'device_source':data['execution']['device_source']},'output':{'directory':'new-real-sim'}}
    from ..robot.effective_profile import FILENAME, device_profile_path, load_device_profile
    profile_path = device_profile_path(config)
    package_hash = None
    if not profile_path.is_file():
        profile_path = scene.parent / FILENAME
        package_hash = next((row['sha256'] for row in read(scene.parent/'manifest.json')['files']
                             if row['path'] == FILENAME), None)
    correction = {'available': False}
    if profile_path.is_file() and (profile_path.parent == config.parent or package_hash):
        try:
            profile = load_device_profile(profile_path, expected_sha256=package_hash)
            if profile['device_id'] != config.parent.name:
                raise ValueError('다른 장치의 Sim 관절 보정입니다.')
            inputs['device_effective_calibration'] = str(profile_path)
            correction = {'available': True, 'enabled': True, 'name': profile['profile_name']}
        except (OSError, ValueError, KeyError, TypeError) as error:
            correction['reason'] = str(error)
    return {'project':str(project.root),'name':project.info['name'],'recipe':recipe,'configuration':str(config),
        'joint_correction':correction,'setup_ms':(time.monotonic_ns()-begin)/1e6,'asset_integrity':'CHECKED_AT_PREPARE'}


def execute(operation,arguments):
    if operation=='session_execution_scenes':return execution_scenes(arguments['workspace'])
    if operation=='session_real_setup':return real_sim_setup(**arguments)
    if operation=='session_effective_profile_approve':
        from ..robot.effective_profile import approve_device_profile
        configuration = Path(arguments['configuration']).resolve()
        devices = Path(arguments['workspace']).resolve() / 'devices'
        if not configuration.is_relative_to(devices) or configuration.name != 'capture.yaml':
            raise ValueError('워크스페이스의 장치 설정을 선택하세요.')
        return {'effective_profile': str(approve_device_profile(
            configuration, arguments['profile'], arguments['urdf'], profile_name=arguments['name']))}
    if operation=='session_project':return catalog(arguments['path'],arguments.get('workspace'))
    if operation=='session_remove_captures':
        from real2sim_builder.capture_archive import remove_captures
        from real2sim_builder.project import Project
        project=Project(arguments['path'])
        removed=remove_captures(project,arguments.get('captures',()),missing=arguments.get('missing',False))
        return {**catalog(project.root,arguments.get('workspace')),'capture_removal':removed}
    if operation=='session_materials':return save_materials(arguments)
    if operation=='session_robot_rig':
        from ..scene_preparation import select_robot_rig
        select_robot_rig(arguments['path'],arguments.get('rig_path'));return catalog(arguments['path'],arguments['workspace'])
    if operation=='session_devices':
        from ..robot.registration import discover
        return discover()
    if operation=='session_device_configure':
        from ..robot.registration import configure_selected
        return {'path':str(configure_selected(arguments['workspace'],arguments['name'],arguments['choices'],existing=arguments.get('existing')))}
    if operation=='session_device_apply':
        from ..robot.registration import activate_device_configuration
        return {'path': str(activate_device_configuration(**arguments))}
    if operation=='session_device_save':
        from ..robot.registration import save_configuration
        return {'path':str(save_configuration(arguments['workspace'],arguments['name'],arguments['recipe']))}
    if operation=='session_bind':
        from ..robot.registration import bind_configuration
        bind_configuration(arguments['path'],arguments['configuration'],arguments['workspace']);return catalog(arguments['path'],arguments['workspace'])
    if operation=='session_new_project':
        from real2sim_builder.project import Project
        from ..robot.registration import activate_device_configuration, recent_device_configuration

        workspace = Path(arguments['directory']).parent
        configuration = recent_device_configuration(workspace, preferred=arguments.get('configuration'))
        project = Project.create(arguments['directory'],arguments['name'])
        if configuration:
            activate_device_configuration(workspace, configuration, project=project.root)
        return catalog(project.root, workspace)
    if operation=='session_snapshots':
        from real2sim_builder.capture import load_snapshots
        manifest,rows,_=load_snapshots(arguments['path']);return {'manifest':manifest,'rows':rows}
    raise ValueError('Unknown session operation')
