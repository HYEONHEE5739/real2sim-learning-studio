"""Short Builder calls used by the two session screens; no device connections."""
from pathlib import Path
from real2sim_builder.files import CATALOG_ERRORS, catalog_mapping, catalog_rows
from ..scene_preparation import execution_scenes as execution_scenes, resolve_registered_pose


def saved_snapshots(project):
    """Restore registered captures through the existing readers, without device IO."""
    from real2sim_builder.capture import catalog_snapshots
    from real2sim_builder.files import read
    from real2sim_builder.scene import local_path
    rows=[];errors=[];seen=set()
    evidence=catalog_mapping(project.root/'input/evidence.yaml')
    for record in catalog_rows(evidence,'capture_sessions'):
        try:
            root=local_path(project.root,record['path']).parent
            if root in seen:continue
            seen.add(root)
            manifest,samples,_=catalog_snapshots(root,errors)
        except FileNotFoundError:
            continue
        except (*CATALOG_ERRORS, RuntimeError) as error:
            errors.append(f"{record.get('path', '?')}: {error}")
            continue
        for sample in samples:
            try:
                images={i['camera']:str(local_path(root,i['path']))for i in sample['images']}
                for image in sample['images']:
                    if image.get('runtime_baseline'):images['sim_'+image['camera']]=str(local_path(root,image['runtime_baseline']['path']))
                metadata_path=local_path(root,sample['metadata_path']) if sample.get('metadata_path') else None
                state=read(metadata_path.parent/'state.json') if metadata_path else sample
                unix_ns=state.get('timestamps',{}).get('follower',{}).get('end',{}).get('unix_ns',state.get('unix_ns'))
                warnings=read(metadata_path).get('quality_warnings',[]) if metadata_path else []
                rows.append(dict(id=sample['id'],path=str(root),images=images,q_measured=sample['q_measured'],unix_ns=unix_ns,
                    eligible_for_calibration=sample.get('quality',{}).get('eligible_for_calibration'),
                    quality=warnings,stability=state.get('real_stability',state.get('stability',{})),
                    timestamp_ns=sample['timestamp_ns'],session_id=manifest.get('session_identity',manifest['session_id']),paired=any(n.startswith('sim_')for n in images)))
            except FileNotFoundError:
                continue
            except (*CATALOG_ERRORS, RuntimeError) as error:
                errors.append(f"{root}/{sample.get('id', '?')}: {error}")
    for record in catalog_rows(evidence,'documents'):
        if record.get('role')!='unbound_sdk_camera_observation':continue
        try:
            path=local_path(project.root,record['path']);root=path.parent
            data=read(path)
            if not(root/'COMPLETE').is_file():raise ValueError('Incomplete observation')
            images={n:str(local_path(root,n+'.png'))for n in data['camera_timing']}
            for image in images.values():Path(image).stat()
            rows.append(dict(id=root.name,path=str(root),images=images,q_measured=[],unix_ns=data['camera_timing']['side']['read_end']['unix_ns'],
                session_id=data['session_id'],paired=False,kind='scene_materials'))
        except FileNotFoundError:
            continue
        except (*CATALOG_ERRORS, RuntimeError) as error:errors.append(f"{record.get('path', '?')}: {error}")
    return sorted(rows,key=lambda row:(row.get('unix_ns')or 0,row['path'],row['id'])),errors


def catalog(path,workspace=None):
    from real2sim_builder.project import Project
    from real2sim_builder.capture_archive import missing_capture_folders
    project=Project(path,read_only=True)
    from ..scene_preparation import scene_details
    details=scene_details(project.root)
    details['inputs']=_scene_materials(project,details['inputs'])
    evidence=catalog_mapping(project.root/'input/evidence.yaml')
    details['snapshots'],details['snapshot_errors']=saved_snapshots(project)
    details['missing_snapshots']=missing_capture_folders(project,evidence)
    if workspace:
        from ..robot.registration import bound_configuration
        try:
            binding=bound_configuration(project.root,workspace)
            details['configuration_path']=str(binding)if binding else None
        except FileNotFoundError:
            pass
        except (*CATALOG_ERRORS, RuntimeError) as error:
            details['catalog_errors'].append(str(error))
    return {**details,'project':str(project.root),'name':project.info['name'],'id':project.info['id']}


def _scene_materials(project,rows):
    evidence=catalog_mapping(project.root/'input/evidence.yaml');observations=project.root/'input/observations'
    capture_paths={row['path'] for row in catalog_rows(evidence,'images')
                   if isinstance(row.get('path'),str) and (row.get('capture_manifest') or
                      Path(row['source'] if isinstance(row.get('source'),str) else '').is_relative_to(observations))}
    capture_paths.update(row['path'] for row in catalog_rows(evidence,'documents')
                         if isinstance(row.get('path'),str) and row.get('role')=='unbound_sdk_camera_observation')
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


def _resolve_device_model(project, configured):
    """Recover a missing content-addressed export from the pinned rig's verified source."""
    from real2sim_builder.evidence import load_robot_rig, resolve_robot_rig_manifest
    path = Path(configured)
    selection = project.info.get('robot_rig') or {}
    if path.exists() or not selection.get('sha256'):
        return configured
    asset = next((parent for parent in path.parents if parent.parent.name == 'assets'), None)
    if asset is None or len(asset.name) != 64:
        return configured
    manifest = resolve_robot_rig_manifest(project, selection['path'], selection['sha256'])
    rig = load_robot_rig(manifest)
    if rig['source_robot_sha256'] == asset.name:
        return str(manifest.parent / rig['source_robot'])
    return configured


def real_sim_setup(workspace,project,scene,engine):
    import time
    begin=time.monotonic_ns()
    from real2sim_builder.project import Project
    from real2sim_builder.files import read
    from ..robot.registration import bound_configuration
    project = Project(project, read_only=True)
    scene, settings_path, bound, profile_sha = resolve_registered_pose(project, scene, engine, with_calibration=True)
    config=bound_configuration(project.root,workspace)
    if config is None:raise ValueError('장치 구성이 없습니다. Scene Prepare의 장치 설정을 먼저 저장하세요.')
    data=read(config);keys=('device_profile','calibration_profile','leader_device_profile','leader_calibration_profile','camera_config','robot_model','source_robot_model');inputs={k:str((config.parent/v).resolve())for k,v in data['inputs'].items()if k in keys}
    required={'device_profile','calibration_profile','camera_config','robot_model'}
    if not required<=inputs.keys():raise ValueError('Follower의 Model/Precision/Camera 구성을 확인하세요.')
    inputs['robot_model'] = _resolve_device_model(project, inputs['robot_model'])
    settings=(project.root/settings_path).resolve()
    if not settings.is_relative_to(project.root):raise ValueError('Scene engine settings escaped selected Project')
    values=read(settings)
    if values.get('render_type')!='native'or values.get('simulation_mode')!='pose':raise ValueError('Real/Sim requires Native Pose settings')
    inputs.update(project=str(project.root),scene=str(scene),engine_config=str(settings))
    recipe={'schema_version':1,'stage':'paired_session','engine':engine,'inputs':inputs,'execution':{'device_source':data['execution']['device_source']},'output':{'directory':'new-real-sim'}}
    from ..robot.effective_profile import resolve_scene_profile, load_device_profile
    if data.get('calibration_set') and 'leader_calibration_profile' not in inputs:
        inputs.pop('leader_device_profile',None)
    selection = resolve_scene_profile(scene.parent, bound, profile_sha, configuration=config)
    correction = {'available': False}
    if selection:
        profile_path, _, expected = selection
        profile = load_device_profile(profile_path,expected_sha256=expected)
        inputs['device_effective_calibration'] = str(profile_path)
        correction = {'available': True, 'enabled': True, 'name': profile['profile_name']}
    if ref := data.get('calibration_set'):
        correction['calibration_set'] = ref
    return {'project':str(project.root),'name':project.info['name'],'recipe':recipe,'configuration':str(config),
        'joint_correction':correction,'setup_ms':(time.monotonic_ns()-begin)/1e6,'asset_integrity':'CHECKED_AT_PREPARE'}


def execute(operation,arguments):
    if operation=='session_precision_bind':
        from ..robot.sdk_calibration import bind_project
        return {'path':str(bind_project(**arguments)), 'project':arguments['project']}
    if operation=='session_p2_history':
        from ..robot.p2_video import recording_history
        return {'recordings':recording_history(Path(arguments['workspace']).resolve(), arguments.get('project'))}
    if operation in ('session_p2_preview','session_p2_analyze','session_p2_cancel','session_p2_rebuild','session_p2_approve'):
        from ..robot.p2_video import analyze, approve, preview_analysis, cancel_analysis, restore_report
        workspace = Path(arguments['workspace']).resolve()
        configuration = Path(arguments['configuration']).resolve()
        folder = Path(arguments['folder']).resolve()
        if (configuration.parent.parent != workspace/'devices' or configuration.name != 'capture.yaml'
                or folder.parent != workspace/'calibration' or not folder.name.startswith('p2_')
                or folder != Path(arguments['folder']).absolute()):
            raise ValueError('현재 작업공간의 오차 보정 녹화와 장치를 선택하세요.')
        output = Path(arguments['output']).absolute() if arguments.get('output') else None
        if output and (output.parent != folder/'analyses' or output.resolve()!=output or not output.is_dir()):
            raise ValueError('선택한 녹화에 속한 분석 시도를 확인하세요.')
        if operation=='session_p2_preview':
            return preview_analysis(folder,configuration,output,report_sha256=arguments.get('report_sha256'))
        if not output:
            raise ValueError('분석 시도를 선택하세요.')
        if operation=='session_p2_rebuild':
            return restore_report(output,arguments['report_sha256'],expected_review_sha256=arguments.get('sha256'))
        if operation=='session_p2_cancel':
            return cancel_analysis(output, arguments['report_sha256'])
        if operation=='session_p2_analyze':
            return analyze(folder,configuration,output,arguments['model'],effort=arguments.get('effort'),
                           expected_review_sha256=arguments['sha256'],
                           sheet_sha256=arguments['sheet_sha256'],report_sha256=arguments['report_sha256'])
        return approve(output,configuration,folder,arguments['sha256'],
                       approve_inverse=arguments.get('approve_inverse',False))
    if operation=='session_execution_scenes':return execution_scenes(arguments['workspace'])
    if operation=='session_real_setup':return real_sim_setup(**arguments)
    if operation=='session_project':return catalog(arguments['path'],arguments.get('workspace'))
    if operation=='session_remove_captures':
        from real2sim_builder.capture_archive import remove_captures
        from real2sim_builder.project import Project
        project=Project(arguments['path'])
        removed=remove_captures(project,arguments.get('captures',()),missing=arguments.get('missing',False),
                               permanent=arguments.get('permanent',False))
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
