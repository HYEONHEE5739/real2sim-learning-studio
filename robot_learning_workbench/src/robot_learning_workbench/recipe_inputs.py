"""Resolve declared Recipe inputs without starting an engine or device."""
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from .recipe import (
    STAGE_SPECS, _artifact, _fail, _freeze, _json_input, _plain,
    _resolve, _scene_project_binding, _official_dataset, policy_model_path,
)


def _source_binding(project, revision, engine, resolved):
    from .scene_preparation import source_inputs

    binding = source_inputs(project, engine, revision)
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
    if revision and root is None and selected is not None and selected.name == 'scene.json':
        root = next((parent for parent in selected.parents if (parent/'project.yaml').is_file()), None)
    if revision and root is None:
        if selected is not None and not selected.exists():
            _fail('inputs.scene', f'Scene 입력 경로 누락 · {selected}', doc.path, code='INPUT_MISSING')
        _fail('inputs.scene_revision',f'Scene 프로젝트 메타데이터 누락 · {selected}',doc.path,code='INPUT_MISSING')
    if root is not None:
        from real2sim_builder.project import Project
        try:
            project = Project(root, read_only=True)
            resolver = _source_binding if binding == 'source' else _registered_binding
            bound = resolver(project, revision, spec.engine, resolved)
        except FileNotFoundError as error:
            _fail('inputs.scene_revision' if revision else 'inputs.scene',
                  f'Scene 등록 파일 누락 · {error.filename or error}', doc.path, code='INPUT_MISSING')
        except (OSError, ValueError, KeyError, TypeError) as error:
            _fail('inputs.scene_revision' if revision else 'inputs.scene',str(error),doc.path)
        if selected != root and str(selected) != bound['scene']:
            _fail('inputs.scene_revision','Revision and explicit scene.json path differ',doc.path)
        for key,value in bound.items():
            if binding == 'recorded' and key == 'engine_config' and key not in expanded:
                # The registered profile establishes readiness. DataGen uses
                # the engine configuration recorded with the Annotation.
                continue
            if key != 'scene' and key in expanded and _resolve(doc,expanded[key])!=Path(value):
                _fail('inputs.'+key,'differs from the selected Scene binding',doc.path)
            expanded[key]=value
        resolved['source_project_binding' if binding == 'source' else 'scene_project_binding']=_freeze(
            _scene_project_binding(project, revision, source=binding == 'source'))
    spec=replace(spec,inputs=_freeze(expanded))
    return spec


def resolve_recipe_inputs(doc, scene, catalog):
    from scene_contract.package import load_scene
    from .data.native import load_catalog

    spec = doc.spec
    stage_spec = STAGE_SPECS[spec.stage]
    resolved = {}
    documents = {}
    dataset = None
    if spec.engine in ('isaac', 'isaaclab') and stage_spec.native_mode == 'physics':
        from .engines.isaac.env_cfg import prepare_camera_schema

        prepare_camera_schema()  # Before any Package parser opens the first USD Stage.
    if stage_spec.scene_binding:
        spec = _expand_registered_scene(doc, spec, resolved, stage_spec.scene_binding)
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
            if not path.exists():
                _fail('inputs.'+key, f'필수 입력 경로 누락 · {path}', doc.path, code='INPUT_MISSING')
            if key in ('policy', 'dataset', 'datasets', 'resume_dataset', 'source_dataset', 'checkpoint', 'artifact'):
                from .results import verify_result_input
                try:
                    verify_result_input(path)
                except (ValueError, OSError, KeyError, TypeError, RuntimeError) as error:
                    _fail('inputs.'+key, str(error), doc.path, code='INPUT_CHANGED')
            if key=='project':
                # Pin Project identity, not its intentionally mutable Evidence.
                from real2sim_builder.project import Project
                project=Project(path);project.require_writable();entry=_artifact(path/'project.yaml');entry['root']=str(path)
                items.append(_freeze(entry));continue
            if key=='policy':
                folder=policy_model_path(path)
                if folder.name=='pretrained_model' and (folder.parent/'workbench-checkpoint.json').is_file():path=folder.parent
            if key=='scene':
                actual=load_scene(path,expected=scene.identity if scene is not None else None,check_evidence=False);scene=actual
                identity=_plain(actual.identity);entry={'kind':'scene','path':str(path),'identity':identity}
            elif key in ('dataset','datasets','resume_dataset','source_dataset') and ((path/'run.json').is_file() or (path.is_file() and path.suffix=='.json' and _json_input(path)[0].get('kind')=='curated_native')):
                try:
                    data=load_catalog(path)
                except ValueError as error:
                    if getattr(error, 'code', None) in ('DATA_MISSING', 'DATA_PARTIAL', 'CURATION_SOURCE_MISSING'):
                        _fail('inputs.'+key, str(error), doc.path, code='INPUT_MISSING')
                    raise
                if stage_spec.dataset_format == 'publication' and data.execution.get('stage') in ('simulation_evaluation', 'real_evaluation'):
                    _fail('inputs.'+key,'Evaluation recordings are review-only',doc.path,code='EVALUATION_DATASET')
                if stage_spec.dataset_format == 'official':_fail('inputs.'+key,'explicit exact Native LeRobot materialization required; no episodes= selection fallback',doc.path,code='MATERIALIZATION_REQUIRED')
                if key=='dataset':dataset=data
                entry={'kind':'native_dataset','path':str(data.root),'identity':_plain(data.identity)}
            else:
                if key in ('dataset','datasets'):
                    if stage_spec.dataset_format == 'replay' or not path.is_dir() or not (path/'meta/info.json').is_file():
                        _fail('inputs.'+key,'Native recording required for replay; policy inputs require official LeRobot Metadata, with explicit conversion and no retired-format fallback',doc.path,code='INPUT_FORMAT_UNSUPPORTED')
                entry=_official_dataset(path) if (key=='dataset' and stage_spec.dataset_format == 'official' or key=='artifact' and stage_spec.hub_transfer and spec.execution['repo_type']=='dataset') and (path/'meta/tasks.parquet').is_file() else _artifact(path)
                if path.is_file() and path.suffix=='.json':
                    data,digest=_json_input(path)
                    if entry['files'][path.name]!=digest:_fail('inputs.'+key,'changed during read',doc.path,code='INPUT_CHANGED')
                    documents[key]=_freeze(data)
                if key=='policy':
                    folder=policy_model_path(path);config_path=folder/'config.json'
                    config,digest=_json_input(config_path)
                    if entry['files'][config_path.relative_to(path).as_posix()]!=digest:_fail('inputs.policy','changed config',doc.path,code='INPUT_CHANGED')
                    if (config.get('type') in ('simvla','smolvla') and spec.stage in ('simulation_evaluation','real_evaluation')
                            and not spec.execution.get('task_instruction')):
                        _fail('execution.task_instruction',('SimVLA' if config['type']=='simvla' else 'SmolVLA') + ' requires a task instruction',doc.path)
                    documents['policy_config']=_freeze(config)
                if key=='dataset' and stage_spec.dataset_format == 'official' and (not path.is_dir() or not (path/'meta/info.json').is_file()):
                    _fail('inputs.dataset','official Dataset metadata required; legacy inputs need explicit conversion',doc.path)
            if pinned is not None:entry.update(source_uri=item,revision=pinned['revision'],resolution='caller_pinned_snapshot')
            provided=catalog.get(key)
            if provided is not None:
                identity=_plain(getattr(provided,'identity',provided.get('identity',provided) if isinstance(provided,Mapping) else provided))
                if identity!=entry['identity']:_fail('inputs.'+key,'catalog identity differs from saved input',doc.path,code='INPUT_CHANGED')
            items.append(_freeze(entry))
        resolved[key]=tuple(items) if key=='datasets' else items[0]
    if stage_spec.sdk_calibration == 'motor' and (calibration:=documents.get('device_profile',{}).get('calibration_path')):
        path=Path(calibration)
        if not path.is_absolute():_fail('inputs.device_profile.calibration_path','explicit absolute SDK calibration path required',doc.path)
        resolved['motor_calibration']=_freeze(_artifact(path.resolve()))
    if stage_spec.sdk_calibration == 'session':
        for name in('device_profile','leader_device_profile'):
            if name not in documents:continue
            path=Path(documents[name]['calibration_path'])
            if not path.is_absolute():_fail('inputs.'+name,'explicit SDK calibration path required',doc.path)
            resolved[name+'_sdk_calibration']=_freeze(_artifact(path.resolve()))
    if spec.stage=='paired_session':
        from real2sim_builder.project import Project
        project=Project(resolved['project']['root'],read_only=True)
        rows=[r for r in project.info.get('execution_packages',[])if(project.root/r['path']/'scene.json').resolve()==scene.root/'scene.json']
        if len(rows)!=1:_fail('inputs.scene','registered Scene Package required for Real/Sim',doc.path)
        if any(rows[0].get(k)!=getattr(scene.identity,k)for k in('scene_id','revision','manifest_sha256')):_fail('inputs.scene','registered Scene Revision/Manifest identity differs',doc.path,code='SCENE_INTEGRITY_MISMATCH')
        key='isaac'if spec.engine=='isaaclab'else spec.engine
        settings=rows[0].get('engine_profiles',{}).get(key,{}).get('pose')
        if not settings or not(project.root/settings).resolve().is_relative_to(project.root)or(project.root/settings).resolve()!=Path(resolved['engine_config']['path']):_fail('inputs.engine_config','registered Native Pose configuration required for Real/Sim',doc.path)
        sync_mode = spec.execution.get('sync_mode')
        if bool(sync_mode) != ('effective_calibration' in resolved) or (sync_mode and key!='mujoco'):
            _fail('execution.sync_mode','Effective sync requires an explicit calibration input and Native MuJoCo Pose',doc.path)
        if sync_mode and resolved['effective_calibration']['kind']!='file':
            _fail('inputs.effective_calibration','One verified calibration JSON file is required',doc.path)
        if 'device_effective_calibration' in resolved and (
                sync_mode or resolved['device_effective_calibration']['kind'] != 'file'):
            _fail('inputs.device_effective_calibration','One device profile file without a Scene-specific sync mode is required',doc.path)
        if profile := resolved.get('device_effective_calibration'):
            from .robot.effective_profile import device_side_projection, load_device_profile
            try:
                path = Path(profile['path'])
                record = load_device_profile(path, expected_sha256=profile['files'][path.name])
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
        scene=load_scene(scene.root/'scene.json',expected=scene.identity,check_evidence=False)
        resolved['scene']=_freeze({'kind':'scene','path':str(scene.root/'scene.json'),'identity':_plain(scene.identity)})
    if (spec.stage=='real_evaluation' and spec.execution.get('mode') in ('observe_only', 'execute')
            and scene is not None and 'calibration_profile' in resolved):
        from .robot.calibration import load_profile
        from .robot.configuration import follower_command, follower_observation
        try:
            local=resolved['calibration_profile']
            path=Path(local['path'])
            profile=load_profile(path,expected_sha256=local['files'][path.name],role='follower')
            device=documents['device_profile']
            if device.get('role')!='follower':
                raise ValueError('Real Evaluation requires a Follower observation device')
            observation_id, observation = follower_observation(scene,profile,device.get('calibration_id'))
            if spec.execution['mode'] == 'execute':
                command_id, _ = follower_command(scene, observation, device.get('command_calibration_id'))
                resolved['device_command_calibration'] = _freeze({'kind':'identifier','value':command_id})
        except (OSError,ValueError,KeyError,TypeError) as error:
            _fail('inputs.calibration_profile',str(error),doc.path)
        resolved['device_observation_calibration']=_freeze({'kind':'identifier','value':observation_id})
    if (scene is not None and spec.execution.get('device_effective_enabled', True)
            and (spec.stage == 'source' and 'source_dataset' not in resolved
                 or spec.stage == 'real_evaluation' and spec.execution.get('mode') in ('observe_only', 'execute', 'offline', 'gripper_once'))):
        from .robot.effective_profile import pipeline_profile, load_device_profile
        selection = pipeline_profile(scene, resolved['device_profile']['path'],
                                     configuration=resolved.get('source_device_configuration', {}).get('path'))
        if selection:
            path, origin, expected = selection
            try:
                entry = _artifact(path)
                sha256 = entry['files'][path.name]
                if expected is not None and sha256 != expected:
                    raise ValueError('Packaged profile does not match the Scene manifest')
                load_device_profile(path, expected_sha256=sha256)
            except (OSError, ValueError, KeyError, TypeError) as error:
                _fail('inputs.device_effective_calibration', str(error), doc.path)
            resolved['device_effective_calibration'] = _freeze({**entry, 'source': origin})
    return spec, scene, dataset, resolved, documents
