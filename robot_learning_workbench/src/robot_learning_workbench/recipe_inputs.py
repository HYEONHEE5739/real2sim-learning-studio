"""Resolve declared Recipe inputs without starting an engine or device."""
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from .recipe import (
    RESULT_INPUTS, STAGE_SPECS, TRAIN_MODEL_INPUT, _artifact, _bytes, _fail, _freeze, _json_input, _plain, _sha,
    _resolve, _scene_project_binding, _official_dataset, policy_model_path, result_input_paths,
)


def _policy_root(path):
    """Pin a selected Workbench model leaf with its checkpoint and training state."""
    folder = policy_model_path(path)
    if folder.name == 'pretrained_model' and (folder.parent/'workbench-checkpoint.json').is_file():
        return folder.parent
    return path


def _selection_identity(path, generation, *, files=None):
    """Read immutable selection evidence without importing a model or dataset backend."""
    from .results import _document
    from .data.io_primitives import file_sha256 as _hash

    pin = {'generation': generation} if generation else {}
    if path.is_file():  # Curation revision
        pin['sha256'] = _hash(path)
        if path.suffix == '.json' and (view := _document(path)).get('kind') == 'curated_native':
            pin['dataset_id'] = view['view_id']
    elif (path/'run.json').is_file():
        # Appending segments preserves the original dataset and its metadata.
        record = _document(path/'run.json')
        pin.update(dataset_id=record['dataset_id'], sha256=_sha(_bytes(record['metadata'])))
    elif (path/'meta/info.json').is_file():
        manifest = path/'workbench.json'
        if manifest.is_file():
            dataset_id = _document(manifest).get('dataset_id')
            if dataset_id:
                pin['dataset_id'] = dataset_id
        if files is None:
            files = {p.relative_to(path).as_posix():_hash(p) for p in (path/'meta').rglob('*') if p.is_file()}
            if manifest.is_file():
                files['workbench.json'] = _hash(manifest)
        pin['sha256'] = _sha(_bytes({k:v for k,v in files.items() if k.startswith('meta/') or k == 'workbench.json'}))
    else:
        checkpoint = path/'workbench-checkpoint.json'
        if checkpoint.is_file():
            pin['sha256'] = _hash(checkpoint)
            if files is not None and any(files.get(name) != sha for name, sha in _document(checkpoint).get('files', {}).items()):
                raise ValueError(f'저장된 체크포인트 파일의 SHA-256 불일치 · {path}')
        else:
            if files is None:
                if not ((path/'config.json').is_file() or (path/'pretrained_model/config.json').is_file()):
                    raise ValueError(f'Dataset 또는 정책 메타데이터가 없습니다 · {path}')
                files = _artifact(path)['files']
            pin['sha256'] = _sha(_bytes(files))
    return pin


def mixed_dataset_selection(path, *, expected=None, bound=None):
    """Keep the temporary publication generation separate from the portable Recipe pin."""
    from .results import SelectionRequired, verify_result_input
    from .run import _path_identity

    path = Path(path)
    if bound is None:
        bound = _selection_identity(path, verify_result_input(path))
    current = dict(directory=list(_path_identity(path)), pin=bound)
    if (not bound.get('dataset_id') or path.resolve() != path or
            expected is not None and any(expected.get(k) != v for k, v in current.items())):
        raise SelectionRequired(f'발행한 Dataset이 변경되었습니다. 학습 입력에서 다시 선택하세요 · {path}')
    return current


def _needs_selection(key, execution):
    return key in ('append_dataset', 'resume_dataset') or (
        key in ('checkpoint', 'policy', 'dataset') and execution.get('mode') in ('resume', 'execute', 'gripper_once'))


def result_generation(doc, key, path, *, index=0, files=None):
    """Apply identical path and generation checks in Prepare, the worker and append reservation."""
    from .results import verify_result_input

    expected = (doc.spec.input_identities or {}).get(key)
    if expected and key == 'datasets':
        expected = expected[index]
    try:
        generation = verify_result_input(path, require_selection=expected is None and _needs_selection(key, doc.spec.execution))
        if expected is not None and _selection_identity(path, generation, files=files) != expected:
            raise ValueError(f'원본이 교체됨 · 새 결과 사용 시 입력을 다시 선택하세요 · {path}')
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, AttributeError) as error:
        field = 'output.directory' if key == 'append_dataset' else 'inputs.'+key
        _fail(field, str(error), doc.path, code='INPUT_CHANGED')
    # A deliberate selection can pin the artifact by ID and hash even when
    # the reservation is gone. It must never recreate a missing owner.
    return {'output_generation':generation} if generation or expected is not None else {}


def bind_result_inputs(data, base, *, selected=None, reselect_append=None):
    """Pin an explicit picker choice or fill unambiguous missing pins on save."""
    from .results import SelectionRequired, verify_result_input

    inputs = result_input_paths(data)
    pins = {k:v for k,v in data.get('input_identities', {}).items() if k in inputs}
    for key, value in inputs.items():
        if (selected is None and data['stage'] == 'train' and key in TRAIN_MODEL_INPUT.values()
                and key != TRAIN_MODEL_INPUT.get(data['execution'].get('mode'))):
            continue  # Never inspect an inactive saved selection when saving the draft.
        if selected is not None and key not in selected:
            continue
        if selected is None and key in pins and key != 'append_dataset':
            continue
        values = value if key == 'datasets' else [value]
        if not values or not all(isinstance(v, str) and v and not v.startswith('hf://') and (base/v).exists() for v in values):
            continue  # Incomplete drafts are allowed. Prepare enforces required files.
        identities = []
        for value in values:
            path = (base/value).resolve()
            if key in ('policy', 'checkpoint'):
                path = _policy_root(path)
            try:
                generation = verify_result_input(path, require_selection=(
                    selected is None and key not in pins and _needs_selection(key, data.get('execution', {}))))
                identity = _selection_identity(path, generation)
                if selected is None and key in pins and identity != pins[key]:
                    raise SelectionRequired(f'이어쓰기 원본이 변경되었습니다. 다시 선택하세요 · {path}')
            except SelectionRequired:
                if key != 'append_dataset' or not reselect_append or not reselect_append(path):
                    raise
                identity = _selection_identity(path, verify_result_input(path))
            identities.append(identity)
        pins[key] = identities if key == 'datasets' else identities[0]
    if pins:
        data['input_identities'] = pins
    else:
        data.pop('input_identities', None)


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
                if 'leader_calibration_profile' in config['inputs']:
                    fields.update(('leader_device_profile','leader_calibration_profile'))
                if spec.execution['device_source'] != config['execution']['device_source']:
                    _fail('execution.device_source','선택한 장치 구성의 실행 방식과 다릅니다.',doc.path)
            for key in fields:
                if key not in config['inputs']:
                    _fail('inputs.'+key,'선택한 장치 구성에 필수 입력이 없습니다.',doc.path)
                actual = (path.parent/config['inputs'][key]).resolve()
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
        for index, item in enumerate(values):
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
                actual = scene = load_scene(path, expected=scene.identity if scene is not None else None,
                                            check_evidence=False, check_payloads=spec.stage in ('real_evaluation', 'paired_session'))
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
                # External transfer pins the bytes of every file, including shared video shards.
                if key == 'dataset' and stage_spec.dataset_format == 'official' and (path/'meta/tasks.parquet').is_file():
                    entry = _official_dataset(path)
                else:
                    entry = _artifact(path)
                if path.is_file() and path.suffix=='.json':
                    data,digest=_json_input(path)
                    if entry['files'][path.name]!=digest:_fail('inputs.'+key,'changed during read',doc.path,code='INPUT_CHANGED')
                    if key in ('device_profile','leader_device_profile'):
                        from scene_contract.calibration_set import device_spec
                        data = device_spec(path, data)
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
            if key in RESULT_INPUTS:
                entry.update(result_generation(doc, key, path, index=index, files=entry.get('files')))
            if pinned is not None:entry.update(source_uri=item,revision=pinned['revision'],resolution='caller_pinned_snapshot')
            provided=catalog.get(key)
            if provided is not None:
                identity=_plain(getattr(provided,'identity',provided.get('identity',provided) if isinstance(provided,Mapping) else provided))
                if identity!=entry['identity']:_fail('inputs.'+key,'catalog identity differs from saved input',doc.path,code='INPUT_CHANGED')
            items.append(_freeze(entry))
        resolved[key]=tuple(items) if key=='datasets' else items[0]
    try:
        configuration, selected = _pin_devices(spec, resolved, documents, scene)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        _fail('inputs.calibration_profile', str(exc), doc.path)
    if stage_spec.sdk_calibration == 'motor' and (calibration:=documents.get('device_profile',{}).get('calibration_path')):
        path=Path(calibration)
        if not path.is_absolute():_fail('inputs.device_profile.calibration_path','explicit absolute SDK calibration path required',doc.path)
        resolved['motor_calibration']=_freeze(_artifact(path.resolve()))
    if (spec.stage in ('capture_session', 'paired_session') and spec.execution.get('device_source') == 'hardware'
            and 'leader_device_profile' in resolved):
        installation = Path(resolved['device_profile']['path']).with_name('teleop-alignment.json')
        if installation.is_file() and not installation.is_symlink():
            resolved['teleop_alignment'] = _freeze(_artifact(installation))
    if stage_spec.sdk_calibration == 'session':
        for name in('device_profile','leader_device_profile'):
            if name not in documents:continue
            path=Path(documents[name]['calibration_path'])
            if not path.is_absolute():_fail('inputs.'+name,'explicit SDK calibration path required',doc.path)
            resolved[name+'_sdk_calibration']=_freeze(_artifact(path.resolve()))
    if spec.stage=='paired_session':
        if selected and 'effective_calibration' in resolved:
            _fail('inputs.effective_calibration','통합 보정본과 다른 보정을 중복 적용할 수 없습니다.',doc.path)
        standalone = configuration is None and spec.execution['device_source'] == 'memory'
        if not standalone and 'effective_calibration' not in resolved:
            _resolve_correction(doc, spec, scene, configuration, selected, resolved)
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
        scene=load_scene(scene.root/'scene.json', expected=scene.identity, check_evidence=False,
                         check_payloads=spec.stage in ('real_evaluation', 'paired_session'))
        resolved['scene']=_freeze({'kind':'scene','path':str(scene.root/'scene.json'),'identity':_plain(scene.identity)})
    if (spec.stage=='real_evaluation' and selected and scene is None
            and spec.execution.get('mode') in ('execute','gripper_once')):
        _fail('inputs.scene','실물 명령에는 승인된 보정과 Scene이 필요합니다.',doc.path)
    if ((spec.stage=='real_evaluation' and spec.execution.get('mode') in ('observe_only', 'execute')
         or selected and spec.execution.get('mode') in ('gripper_once','offline'))
            and scene is not None and 'calibration_profile' in resolved):
        from .robot.calibration import load_profile
        from .robot.configuration import follower_command, follower_observation, follower_view
        try:
            local=resolved['calibration_profile']
            path=Path(local['path'])
            profile=load_profile(path,expected_sha256=local['files'][path.name],role='follower')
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
    return spec, scene, dataset, resolved, documents


def _resolve_correction(doc, spec, scene, configuration, selected, resolved):
    from scene_contract.calibration_set import read_set, reference
    from .robot.effective_profile import pipeline_profile, load_device_profile

    enabled = spec.execution.get('device_effective_enabled',True)
    direct = 'calibration_configuration' in resolved
    approved = None
    try:
        if choice := resolved.get('p2_configuration'):
            path = Path(choice['path'])
            if not selected or path.name != 'capture.yaml' or path.parents[2] != configuration.parents[2]:
                raise ValueError('선택한 장치와 같은 작업공간의 승인된 Real/Sim 보정 캘리브레이션을 선택하세요.')
            approved = selected if configuration == path else read_set(path)
            if not approved or not approved['effective']:
                raise ValueError('선택한 보정본에는 승인된 Real/Sim 보정 캘리브레이션이 없습니다.')
            resolved['p2_set'] = _freeze({**_artifact(Path(approved['path'])), **reference(approved),
                                          'configuration':str(path)})
        selection = pipeline_profile(scene, configuration=configuration,
                      source=spec.stage=='source', selected=selected, explicit=direct, enabled=enabled, correction=approved)
        requested = resolved.pop('device_effective_calibration',None)
        if selection:
            path, origin, expected = selection
            entry = _artifact(path)
            if entry['files'][path.name] != expected:
                raise ValueError('오차 보정 파일이 변경되었습니다.')
            profile = None
            if spec.stage != 'paired_session':
                from .data.control_contract import correction_semantics
                profile = load_device_profile(path, expected_sha256=expected)
                entry['transform_sha256'] = correction_semantics(profile)
            if requested:
                supplied = Path(requested['path'])
                digest = requested['files'].get(supplied.name)
                if digest != expected and (selected or load_device_profile(supplied, expected_sha256=digest)
                                           != (profile or load_device_profile(path, expected_sha256=expected))):
                    raise ValueError('명시한 Sim / Real 오차 보정과 Scene 보정본이 다릅니다. 승인된 파일을 다시 선택하세요.')
            resolved['device_effective_calibration'] = _freeze({**entry,'source':origin})
        elif enabled and requested:
            raise ValueError('선택한 Scene에 사용할 수 있는 Real/Sim 보정 캘리브레이션이 없습니다.')
        live = spec.stage=='real_evaluation' and spec.execution.get('mode') in ('execute','gripper_once')
        if live and selected:
            if not selection or not (approved or selected)['effective']:
                raise ValueError('실물 실행에는 승인된 보정본을 적용하세요.')
            if profile.get('inverse_approved') is not True:
                raise ValueError('영상 검토 전용 보정입니다. 실물 역변환 승인이 필요합니다.')
        if selected:
            state = ('forward_inverse' if live else 'forward') if selection else ('disabled' if not enabled else 'unselected')
            resolved['calibration_set'] = _freeze({**resolved['calibration_set'],'correction':state})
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
    selected = read_set(config) if config else None
    if config and not direct and 'source_device_configuration' not in resolved:
        resolved['device_configuration'] = _freeze(_artifact(config))
    if direct and not selected:
        raise ValueError('선택한 장치 설정에 발행된 관절 보정본이 없습니다.')
    if not selected:
        if any('calibration_set' in documents[key] for key in devices):
            raise ValueError('장치의 통합 보정본 연결이 사라졌습니다.')
        return config, None

    for key in devices:
        device = documents[key]
        role = device['role']
        row = selected['roles'].get(role)
        if (not row or device.get('calibration_set',{}).get('sha256') != selected['sha256']
                or device['sdk']['id'] != row['device']['id'] or device['usb_identity'] != row['device']['usb_identity']):
            raise ValueError(f'{role} 장치와 선택된 보정본이 다릅니다. Scene의 장치 설정을 다시 연결하세요.')
        profile_key = 'leader_calibration_profile' if role=='leader' and spec.stage!='precision_calibration' else 'calibration_profile'
        if profile_key in resolved:
            entry = resolved[profile_key]
            if entry['files'][Path(entry['path']).name] != row['profile_sha256']:
                raise ValueError(f'{role} · 기존 YAML의 하드웨어 캘리브레이션과 선택한 보정본이 다릅니다.')
        elif spec.stage not in ('precision_calibration','scene_capture'):
            raise ValueError(f'{role} · 하드웨어 캘리브레이션을 선택하세요.')
        sdk = Path(device['calibration_path'])
        if _artifact(sdk)['files'][sdk.name] != row['sdk_sha256']:
            raise ValueError(f'{role} · SDK 파일 지문이 보정본과 다릅니다.')
    for name, expected in selected['input_sha256'].items():
        if name in resolved and resolved[name]['files'][Path(resolved[name]['path']).name] != expected:
            raise ValueError(f'{name} · 보정 때 사용한 파일과 다릅니다.')
    roles = {documents[k]['role'] for k in devices}
    if spec.stage == 'source' and 'follower' in selected['roles']:
        roles.add('follower')
    if direct and scene is not None and 'follower' in selected['roles'] and spec.stage in ('paired_session','source','real_evaluation'):
        from types import SimpleNamespace
        from .robot.scene_render import verify_pose_mapping
        from .robot.p2_video import _check_rig
        from scene_contract.so101 import PrecisionMapper
        if spec.stage != 'real_evaluation':
            verify_pose_mapping(scene, PrecisionMapper(selected['roles']['follower']['profile']).metadata())
        if 'camera_config' in resolved:
            _check_rig(SimpleNamespace(package=scene), {'camera_config':resolved['camera_config']['path']})
    resolved['calibration_set'] = _freeze({**_artifact(Path(selected['path'])), **reference(selected),
        'configuration':str(config), 'selection':'explicit' if direct else 'bound',
        'roles':{role:{k:selected['roles'][role][k] for k in ('profile_sha256','sdk_sha256')} for role in roles}})
    return config, selected
