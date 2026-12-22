"""Resolve declared Recipe inputs without starting an engine or device."""
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from .recipe import (
    STAGE_SPECS, TRAIN_MODEL_INPUT, _artifact, _fail, _freeze, _json_input, _plain,
    _resolve, _scene_project_binding, policy_model_path,
)


def _policy_root(path):
    """Pin a selected Workbench model leaf with its checkpoint and training state."""
    folder = policy_model_path(path)
    if folder.name == 'pretrained_model' and (folder.parent/'workbench-checkpoint.json').is_file():
        return folder.parent
    return path


def _source_binding(project, revision, engine, resolved, configuration=None):
    from .scene_preparation import source_inputs

    binding = source_inputs(project, engine, revision, configuration=configuration)
    resolved['source_device_configuration'] = _freeze(_artifact(Path(binding['configuration'])))
    return binding['inputs']


def _registered_binding(project, revision, engine, resolved):
    from .scene_preparation import registered_scene

    _, inputs = registered_scene(project, revision, engine=engine)
    return inputs


def _expand_registered_scene(doc, spec, resolved, binding):
    revision = spec.inputs.get('scene_revision')
    expanded = {key: value for key, value in spec.inputs.items() if key != 'scene_revision'}
    selected = _resolve(doc, expanded['scene']) if 'scene' in expanded else None
    root = selected if selected is not None and (selected/'project.yaml').is_file() else None
    if (revision or binding=='source' and 'calibration_configuration' in expanded) and root is None and selected is not None and selected.name == 'scene.json':
        root = next((parent for parent in selected.parents if (parent/'project.yaml').is_file()), None)
        if root and not revision:
            from real2sim_builder.files import read
            revision = read(selected)['revision']
    if revision and root is None:
        if selected is not None and not selected.exists():
            _fail('inputs.scene', f'Scene 입력 경로 누락 · {selected}', doc.path, code='INPUT_MISSING')
        _fail('inputs.scene_revision',f'Scene 프로젝트 메타데이터 누락 · {selected}',doc.path,code='INPUT_MISSING')
    if root is not None:
        from real2sim_builder.project import Project
        try:
            project = Project(root, read_only=True)
            direct = expanded.get('calibration_configuration')
            if binding == 'source':
                bound = _source_binding(project, revision, spec.engine, resolved,
                                        _resolve(doc,direct) if direct else None)
            else:
                bound = _registered_binding(project, revision, spec.engine, resolved)
        except FileNotFoundError as error:
            _fail('inputs.scene_revision' if revision else 'inputs.scene',
                  f'Scene 등록 파일 누락 · {error.filename or error}', doc.path, code='INPUT_MISSING')
        except (OSError, ValueError, KeyError, TypeError) as error:
            _fail('inputs.scene_revision' if revision else 'inputs.scene',str(error),doc.path)
        if selected != root and str(selected) != bound['scene']:
            _fail('inputs.scene_revision','Revision and explicit scene.json path differ',doc.path)
        for key,value in bound.items():
            if binding == 'recorded' and key == 'engine_config' and key not in expanded:
                # The registered profile establishes readiness. Replay and DataGen
                # use the engine configuration recorded with the dataset.
                continue
            if key != 'scene' and key in expanded and _resolve(doc,expanded[key])!=Path(value):
                _fail('inputs.'+key,'differs from the selected Scene binding',doc.path)
            expanded[key]=value
        resolved['source_project_binding' if binding == 'source' else 'scene_project_binding']=_freeze(
            _scene_project_binding(project, revision, source=binding == 'source' and not direct))
    spec=replace(spec,inputs=_freeze(expanded))
    return spec


def resolve_recipe_inputs(doc, scene, catalog):
    from scene_contract.package import load_scene
    from .data.native import load_catalog

    spec = doc.spec
    stage_spec = STAGE_SPECS[spec.stage]
    resolved = {}
    documents = {}
    catalogs = {}
    dataset = None
    if spec.stage == 'hub_download':
        revision = spec.inputs.get('revision', '')
        if len(revision) != 40 or any(c not in '0123456789abcdef' for c in revision):
            _fail('inputs.revision', 'Revision 조회 후 다운로드할 커밋 SHA를 저장하세요.', doc.path)
    if spec.engine in ('isaac', 'isaaclab') and stage_spec.native_mode == 'physics':
        from .engines.isaac.env_cfg import prepare_camera_schema

        prepare_camera_schema()  # Before any Package parser opens the first USD Stage.
    if spec.stage == 'train':
        # Preserve both selections in the editor. Only the active one is a runtime dependency.
        active = TRAIN_MODEL_INPUT[spec.execution['mode']]
        spec = replace(spec, inputs=_freeze({k:v for k,v in spec.inputs.items()
                                             if k not in TRAIN_MODEL_INPUT.values() or k == active}))
    if choice := spec.inputs.get('calibration_configuration'):
        from real2sim_builder.files import read
        path = _resolve(doc, choice)
        if path.name != 'capture.yaml' or path.parent.parent.name != 'devices':
            _fail('inputs.calibration_configuration','저장된 장치의 capture.yaml을 선택하세요.',doc.path)
        config = read(path)
        expanded = dict(spec.inputs)
        if spec.stage != 'source':
            fields = {'device_profile','calibration_profile','camera_config'}
            if spec.stage == 'paired_session':
                fields.add('robot_model')
                if not spec.execution.get('observe_only') and 'leader_calibration_profile' in config['inputs']:
                    fields.update(('leader_device_profile','leader_calibration_profile'))
                if spec.execution['device_source'] != config['execution']['device_source']:
                    _fail('execution.device_source','선택한 장치 구성의 실행 방식과 다릅니다.',doc.path)
            for key in fields:
                if key not in config['inputs']:
                    _fail('inputs.'+key,'선택한 장치 구성에 필수 입력이 없습니다.',doc.path)
                location = config['inputs'][key]
                if key in ('calibration_profile','leader_calibration_profile') and 'calibration_set' in config:
                    location = config['calibration_set']['path']
                actual = (path.parent/location).resolve()
                if key in expanded and _resolve(doc,expanded[key]) != actual:
                    _fail('inputs.'+key,'선택한 관절 보정본과 다릅니다. 이전 입력을 해제하세요.',doc.path)
                expanded[key] = str(actual)
        spec = replace(spec, inputs=_freeze(expanded))
    if stage_spec.scene_binding:
        binding = stage_spec.scene_binding
        if binding == 'source' and 'source_dataset' in spec.inputs:
            binding = 'recorded'
        spec = _expand_registered_scene(doc, spec, resolved, binding)
    if stage_spec.scene_binding == 'source':
        if ('device_profile'in spec.inputs)==('source_dataset'in spec.inputs):
            _fail('inputs.scene','Scene Project에서 Leader 연결을 찾을 수 없습니다. 등록된 Scene 최상위 폴더를 선택하세요.',doc.path)
    for key,value in spec.inputs.items():
        if key in ('repo_id','revision'):
            resolved[key]=_freeze({'kind':'identifier','value':value});continue
        values=value if key=='datasets' else (value,);items=[]
        for item in values:
            pinned=None
            if item.startswith('hf://'):
                pinned=catalog.get(key)
                if (not isinstance(pinned,Mapping) or pinned.get('source_uri')!=item or not isinstance(pinned.get('revision'),str)
                        or len(pinned['revision'])!=40 or any(c not in '0123456789abcdef' for c in pinned['revision'])
                        or not isinstance(pinned.get('path'),str) or not Path(pinned['path']).is_absolute()):
                    _fail('inputs.'+key,'official resolver must supply a pinned local snapshot; no implicit network/cache write',doc.path,code='INPUT_UNRESOLVED')
            path=Path(pinned['path']).resolve() if pinned is not None else _resolve(doc,item)
            # An explicit Scene entry has its own missing-revision error and
            # identity checks in load_scene, also used by the Studio catalog.
            if key != 'scene' and not path.exists():
                _fail('inputs.'+key, f'필수 입력 경로 누락 · {path}', doc.path, code='INPUT_MISSING')
            if key in ('dataset','datasets','resume_dataset','source_dataset','checkpoint','policy','artifact'):
                from .results import verify_result_input
                verify_result_input(path)
            if key == 'resume_dataset' and not (path / 'run.json').is_file():
                _fail('inputs.resume_dataset', '이어갈 Native 원본 실행 폴더를 선택하세요.', doc.path,
                      code='RESUME_INCOMPATIBLE')
            if key=='project':
                # Pin Project identity, not its intentionally mutable Evidence.
                from real2sim_builder.project import Project
                project=Project(path);project.require_writable();entry=_artifact(path/'project.yaml');entry['root']=str(path)
                items.append(_freeze(entry));continue
            if key in ('policy', 'checkpoint'):
                path = _policy_root(path)
            if key=='scene':
                actual = scene = load_scene(path, expected=scene.identity if scene is not None else None)
                identity=_plain(actual.identity);entry={'kind':'scene','path':str(path),'identity':identity}
            elif key in ('dataset','datasets','resume_dataset','source_dataset') and ((path/'run.json').is_file() or (path.is_file() and path.suffix=='.json')):
                try:
                    data=load_catalog(path)
                except ValueError as error:
                    if getattr(error, 'code', None) in ('DATA_MISSING', 'DATA_PARTIAL', 'CURATION_SOURCE_MISSING'):
                        _fail('inputs.'+key, str(error), doc.path, code='INPUT_MISSING')
                    raise
                if stage_spec.dataset_format == 'publication' and data.execution.get('stage') in ('simulation_evaluation', 'real_evaluation'):
                    _fail('inputs.'+key,'Evaluation recordings are review-only',doc.path,code='EVALUATION_DATASET')
                if stage_spec.dataset_format == 'official':_fail('inputs.'+key,'explicit exact Native LeRobot materialization required; no episodes= selection fallback',doc.path,code='MATERIALIZATION_REQUIRED')
                if key == 'datasets':
                    catalogs.setdefault(key, []).append(data)
                else:
                    catalogs[key] = data
                if key=='dataset':dataset=data
                if key == 'resume_dataset':
                    if data.execution.get('expert_round'):
                        _fail('inputs.resume_dataset', '전문가 교정 기록은 평가로 재개할 수 없습니다.',
                              doc.path, code='RESUME_INCOMPATIBLE')
                    engine = 'isaac' if spec.engine == 'isaaclab' else spec.engine
                    if (data.kind != 'native' or data.execution.get('stage') != spec.stage
                            or data.execution.get('engine') != engine):
                        _fail('inputs.resume_dataset', '이어갈 실행의 단계와 엔진이 일치해야 합니다.',
                              doc.path, code='RESUME_INCOMPATIBLE')
                entry={'kind':'native_dataset','path':str(data.root),'identity':_plain(data.identity)}
            else:
                if key in ('dataset','datasets'):
                    if stage_spec.dataset_format == 'replay' or not path.is_dir() or not (path/'meta/info.json').is_file():
                        _fail('inputs.'+key,'Native recording required for replay; policy inputs require official LeRobot Metadata, with explicit conversion and no retired-format fallback',doc.path,code='INPUT_FORMAT_UNSUPPORTED')
                if key == 'artifact' and spec.stage == 'hub_upload' and spec.execution['repo_type'] == 'dataset':
                    load_catalog(path)
                entry = _artifact(path)
                if key == 'artifact' and spec.stage == 'hub_upload':
                    from .learning.hub import approved_files
                    entry['files'] = approved_files(path, spec.execution)
                if key == 'dataset' and stage_spec.dataset_format == 'official' and (path/'meta/tasks.parquet').is_file():
                    try:
                        catalogs[key] = load_catalog(path)
                    except ValueError as error:
                        if getattr(error, 'code', None) in ('DATA_MISSING', 'DATA_PARTIAL'):
                            _fail('inputs.dataset', str(error), doc.path, code='INPUT_MISSING')
                        raise
                    entry.update(kind='lerobot_dataset',identity=_plain(catalogs[key].identity))
                if path.is_file() and path.suffix=='.json':
                    if key == 'engine_config':
                        from scene_contract.package import execution_profile
                        data = execution_profile(path, spec.engine, stage_spec.native_mode or 'physics')
                    else:
                        data = _json_input(path)
                    if key in ('device_profile','leader_device_profile'):
                        from scene_contract.calibration_set import device_spec
                        data = device_spec(path, data)
                    documents[key]=_freeze(data)
                if key=='policy':
                    folder=policy_model_path(path);config_path=folder/'config.json'
                    config = _json_input(config_path)
                    if (config.get('type') in ('simvla','smolvla') and spec.stage in ('simulation_evaluation','real_evaluation')
                            and not spec.execution.get('task_instruction')):
                        _fail('execution.task_instruction',('SimVLA' if config['type']=='simvla' else 'SmolVLA') + ' requires a task instruction',doc.path)
                    documents['policy_config']=_freeze(config)
                if key=='dataset' and stage_spec.dataset_format == 'official' and (not path.is_dir() or not (path/'meta/info.json').is_file()):
                    _fail('inputs.dataset','official Dataset metadata required; legacy inputs need explicit conversion',doc.path)
            if pinned is not None:entry.update(source_uri=item,revision=pinned['revision'],resolution='caller_pinned_snapshot')
            provided=catalog.get(key)
            if provided is not None and pinned is None and 'identity' in entry:
                identity=_plain(getattr(provided,'identity',provided.get('identity',provided) if isinstance(provided,Mapping) else provided))
                if identity!=entry['identity']:_fail('inputs.'+key,'catalog identity differs from saved input',doc.path,code='INPUT_CHANGED')
            items.append(_freeze(entry))
        resolved[key]=tuple(items) if key=='datasets' else items[0]
    try:
        configuration, selected = _pin_devices(spec, resolved, documents, scene)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        _fail('inputs.calibration_profile', str(exc), doc.path)
    if stage_spec.sdk_calibration == 'motor' and not selected and (calibration:=documents.get('device_profile',{}).get('calibration_path')):
        path=Path(calibration)
        if not path.is_absolute():_fail('inputs.device_profile.calibration_path','explicit absolute SDK calibration path required',doc.path)
        resolved['motor_calibration']=_freeze(_artifact(path.resolve()))
    if (spec.stage in ('capture_session', 'paired_session') and spec.execution.get('device_source') == 'hardware'
            and 'leader_device_profile' in resolved):
        from real2sim_builder.files import read
        installation = read(configuration).get('teleop_alignment') if configuration else None
        if installation:
            resolved['teleop_alignment'] = _freeze(dict(installation,kind='file',configuration=str(configuration),
                path=str(configuration.parent/installation['path'])))
    if stage_spec.sdk_calibration == 'session' and not selected:
        for name in('device_profile','leader_device_profile'):
            if name not in documents:continue
            path=Path(documents[name]['calibration_path'])
            if not path.is_absolute():_fail('inputs.'+name,'explicit SDK calibration path required',doc.path)
            resolved[name+'_sdk_calibration']=_freeze(_artifact(path.resolve()))
    if spec.stage=='paired_session':
        standalone = configuration is None and spec.execution['device_source'] == 'memory'
        record = None if standalone else _resolve_correction(doc, spec, scene, configuration, selected, resolved)
        from real2sim_builder.project import Project
        project=Project(resolved['project']['root'],read_only=True)
        rows = [row for row in project.existing_package_records(project.info.get('execution_packages'))
                if (project.root/row['path']/'scene.json').resolve() == scene.root/'scene.json']
        if len(rows)!=1:_fail('inputs.scene','registered Scene Package required for Real/Sim',doc.path)
        if any(rows[0].get(k)!=getattr(scene.identity,k)for k in('scene_id','revision')):_fail('inputs.scene','registered Scene ID or revision differs',doc.path,code='SCENE_INTEGRITY_MISMATCH')
        key='isaac'if spec.engine=='isaaclab'else spec.engine
        settings=rows[0].get('engine_profiles',{}).get(key,{}).get('pose')
        if not settings or not(project.root/settings).resolve().is_relative_to(project.root)or(project.root/settings).resolve()!=Path(resolved['engine_config']['path']):_fail('inputs.engine_config','registered Native Pose configuration required for Real/Sim',doc.path)
        if record is not None:
            from .robot.effective_profile import device_side_projection
            try:
                grid = device_side_projection(record, documents['camera_config']['cameras']['side'])
                if grid and grid['resolution'] != list(scene.scene['cameras']['side']['resolution']):
                    raise ValueError('Device Side calibration resolution differs from the Scene camera')
            except (OSError, ValueError, KeyError, TypeError) as error:
                _fail('inputs.device_effective_calibration',str(error),doc.path)
    if required_mode := stage_spec.native_mode:
        config=documents.get('engine_config')
        # Annotation/DataGen may consume the Dataset's already pinned Native
        # physics model_config. Their engine loader validates that recorded
        # contract; do not require an unrelated second settings file.
        if config is not None and(config.get('render_type','native')!='native'or config.get('simulation_mode',None if required_mode=='pose'else'physics')!=required_mode):
            _fail('inputs.engine_config','Native '+required_mode+' configuration required',doc.path)
    if scene is not None and 'scene' not in resolved:
        scene=load_scene(scene.root/'scene.json', expected=scene.identity)
        resolved['scene']=_freeze({'kind':'scene','path':str(scene.root/'scene.json'),'identity':_plain(scene.identity)})
    if (spec.stage=='real_evaluation' and selected and scene is None
            and spec.execution.get('mode') in ('execute','gripper_once')):
        _fail('inputs.scene','실물 명령에는 승인된 보정과 Scene이 필요합니다.',doc.path)
    if ((spec.stage=='real_evaluation' and spec.execution.get('mode') in ('observe_only', 'execute')
         or selected and spec.execution.get('mode') in ('gripper_once','offline'))
            and scene is not None and 'calibration_profile' in resolved):
        from .robot.configuration import follower_command, follower_observation, follower_view
        try:
            profile=_plain(documents['calibration_profile'])
            device=documents['device_profile']
            if device.get('role')!='follower':
                raise ValueError('Real Evaluation requires a Follower observation device')
            view = scene if spec.execution['mode']=='offline' else follower_view(scene,profile,resolved)
            observation_id, observation = follower_observation(view,profile,device.get('calibration_id'))
            if spec.execution['mode'] in ('execute','gripper_once','offline'):
                command_id, _ = follower_command(view, observation, device.get('command_calibration_id'))
                resolved['device_command_calibration'] = _freeze({'kind':'identifier','value':command_id})
                if spec.execution['mode']=='offline':
                    documents['device_profile'] = _freeze(dict(device,calibration_id=observation_id,
                                                               command_calibration_id=command_id))
        except (OSError,ValueError,KeyError,TypeError) as error:
            _fail('inputs.calibration_profile',str(error),doc.path)
        resolved['device_observation_calibration']=_freeze({'kind':'identifier','value':observation_id})
    if scene is not None and (spec.stage=='source' and 'source_dataset' not in resolved
            or spec.stage=='real_evaluation' and spec.execution.get('mode') in ('observe_only','execute','offline','gripper_once')):
        _resolve_correction(doc, spec, scene, configuration, selected, resolved)
    return spec, scene, dataset, resolved, documents, catalogs


def _resolve_correction(doc, spec, scene, configuration, selected, resolved):
    from .robot.effective_profile import pipeline_profile, load_device_profile, check_inverse_approval, correction_status
    from .data.control_contract import correction_semantics

    enabled = spec.execution.get('device_effective_enabled', True)
    live = spec.stage=='real_evaluation' and spec.execution.get('mode') in ('execute','gripper_once')
    try:
        selection = pipeline_profile(scene, configuration=configuration,
                                     source=spec.stage=='source', selected=selected, enabled=enabled)
        requested = resolved.pop('device_effective_calibration',None)
        if selection:
            path, origin = selection
            if requested and Path(requested['path']).resolve() != path.resolve():
                raise ValueError('선택한 Scene의 Real/Sim 정합 원본과 다릅니다.')
            profile = load_device_profile(path)
            resolved['device_effective_calibration'] = _freeze(dict(_artifact(path),source=origin,
                                                        coefficients=correction_semantics(profile)))
        elif enabled and requested:
            raise ValueError('선택한 Scene에 사용할 수 있는 Real/Sim 보정이 없습니다.')
        if live:
            if not selection or not selected:
                raise ValueError('실물 역변환 승인에는 Follower와 정밀 정합 Scene이 필요합니다.')
            resolved['calibration_set'] = _freeze(dict(resolved['calibration_set'],
                inverse_approval=check_inverse_approval(configuration,scene,selected=selected)))
        if selected:
            state = correction_status(selection,configuration=configuration,enabled=enabled,approved=live)
            if selection and not live and spec.stage=='real_evaluation':
                from real2sim_builder.files import read
                if read(configuration).get('inverse_approval'):
                    try:
                        check_inverse_approval(configuration,scene,selected=selected)
                        state = correction_status(selection,approved=True)
                    except (ValueError,OSError,KeyError,TypeError) as exc:
                        state = correction_status(selection,reason=str(exc))
            resolved['calibration_set'] = _freeze({**resolved['calibration_set'],'correction':state})
        return profile if selection else None
    except (OSError,ValueError,KeyError,TypeError) as error:
        _fail('inputs.device_effective_calibration',str(error),doc.path)


def _pin_devices(spec, resolved, documents, scene):
    """Join the explicit hardware inputs to one Project/Revision before any device I/O."""
    from scene_contract.calibration_set import read_set, reference
    from .robot.registration import bound_configuration

    devices = [k for k in ('device_profile','leader_device_profile') if k in documents]
    if not devices or spec.stage == 'sdk_calibration':
        return None, None
    from .robot.sdk_calibration import require_recovered
    project = resolved.get('project') or resolved.get('scene_project_binding')
    if 'calibration_configuration' in resolved:
        project = project or resolved.get('source_project_binding')
    configs = set()
    direct = resolved.get('calibration_configuration')
    if direct:
        cfg = Path(direct['path'])
        if project and cfg.parents[2] != Path(project['root']).parent.parent:
            raise ValueError('보정본과 프로젝트의 작업공간이 다릅니다.')
        configs.add(cfg)
    if project and not direct and spec.execution.get('mode') != 'offline':
        root = Path(project['root'])
        bound = bound_configuration(root,root.parent.parent)
        if bound:
            configs.add(bound)
            if project.get('kind') == 'scene_project_registration':
                from real2sim_builder.project import Project
                resolved['scene_project_binding'] = _freeze(_scene_project_binding(
                    Project(root,read_only=True),project['revision'],source=True))
    if 'source_device_configuration' in resolved:
        configs.add(Path(resolved['source_device_configuration']['path']))
    for key in devices:
        spec_data = documents[key]
        if spec.execution.get('mode') not in ('offline','fake_all') and spec.execution.get('device_source')!='memory':
            require_recovered(None,spec_data)
        if 'calibration_set' in spec_data:
            configs.add(Path(resolved[key]['path']).parent/'capture.yaml')
    if len(configs)>1:
        raise ValueError('프로젝트와 Recipe 장치 구성이 다릅니다. Scene 버전과 장치를 다시 선택하세요.')
    config = next(iter(configs),None)
    roles = {documents[k]['role'] for k in devices}
    selected = read_set(config, roles=roles, cameras='camera_config' in resolved) if config else None
    if config and not direct and 'source_device_configuration' not in resolved:
        resolved['device_configuration'] = _freeze(_artifact(config))
    if direct and not selected:
        raise ValueError('선택한 장치 설정에 발행된 관절 보정본이 없습니다.')
    from real2sim_builder.files import read
    from scene_contract.so101 import joint_specs
    inputs = read(config)['inputs'] if selected else {}
    if spec.stage in ('capture_session','paired_session') and 'robot_model' in resolved:
        specs = (selected['kinematics'] if selected and
                 (config.parent/inputs['robot_model']).resolve()==Path(resolved['robot_model']['path'])
                 else joint_specs(resolved['robot_model']['path']))
        documents['robot_joints'] = _freeze(specs)
    if selected and 'leader' in roles and 'leader_calibration_profile' in resolved and 'robot_model' not in resolved:
        documents['robot_joints'] = _freeze(selected['kinematics'])
    if not selected:
        if any('calibration_set' in documents[key] for key in devices):
            raise ValueError('장치의 통합 보정본 연결이 사라졌습니다.')
        return config, None

    from scene_contract.effective_calibration import mapping_coordinates
    for key in devices:
        device = documents[key]
        role = device['role']
        row = selected['roles'][role]
        if (device['sdk']['id'] != row['device']['id']
                or _plain(device['usb_identity']) != row['device']['usb_identity']):
            raise ValueError(f'{role} 장치와 선택된 보정본이 다릅니다.')
        profile_key = 'leader_calibration_profile' if role=='leader' and spec.stage!='precision_calibration' else 'calibration_profile'
        if profile_key in resolved:
            path = Path(resolved[profile_key]['path']).resolve()
            expected = (config.parent/inputs[profile_key]).resolve()
            if path not in (expected,Path(selected['path'])):
                raise ValueError(f'{role} 하드웨어 캘리브레이션과 선택한 보정본이 다릅니다.')
            documents[profile_key] = _freeze(row['profile'])
        elif spec.stage not in ('precision_calibration','scene_capture'):
            raise ValueError(f'{role} · 하드웨어 캘리브레이션을 선택하세요.')
    if ('robot_model' in resolved and (config.parent/inputs['robot_model']).resolve()!=Path(resolved['robot_model']['path'])
            and (_plain(documents.get('robot_joints')) or joint_specs(resolved['robot_model']['path'])) != selected['kinematics']):
        raise ValueError('선택한 하드웨어의 관절 모델이 다릅니다.')
    if 'camera_config' in resolved and (config.parent/inputs['camera_config']).resolve()!=Path(resolved['camera_config']['path']):
        from scene_contract.calibration_set import _camera_setup
        if selected['cameras'] != _camera_setup(Path(resolved['camera_config']['path'])):
            raise ValueError('보정한 카메라 설정이 다릅니다.')
    if direct and scene is not None and 'follower' in roles and spec.stage=='paired_session':
        from .robot.scene_render import verify_pose_mapping
        from scene_contract.so101 import PrecisionMapper
        verify_pose_mapping(scene, PrecisionMapper(selected['roles']['follower']['profile']).metadata())
    resolved['calibration_set'] = _freeze({**_artifact(Path(selected['path'])), **reference(selected),
        'configuration':str(config), 'selection':'explicit' if direct else 'bound',
        'roles':{role:mapping_coordinates(selected['roles'][role]['profile']) for role in roles}})
    return config, selected
