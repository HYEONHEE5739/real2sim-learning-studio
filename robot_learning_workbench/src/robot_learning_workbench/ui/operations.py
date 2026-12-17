"""Short-lived backend operations for Qt. No Qt, device activation or new config store."""
from pathlib import Path
import json
import sys


_READ_ONLY = {
    'capture_comparisons', 'catalog', 'curation_datasets', 'curation_editor', 'curation_revisions',
    'episode_plot', 'eval_grid', 'target_datagen_preview', 'frame', 'hardware_result', 'pipeline_dataset', 'pipeline_scenes',
    'policy_catalog', 'positions', 'precision_profile', 'quality_report', 'refit_captures',
    'device_configurations', 'session_devices', 'session_execution_scenes', 'session_project', 'session_real_setup',
    'source_scenes', 'real_export_candidates', 'result_history', 'inspect_result',
    'comparison_choices', 'compare_runs', 'mix_preview', 'auto_compare_evaluation',
}

def read_only_operation(operation, arguments):
    return operation in _READ_ONLY or (
        operation == 'object_library' and arguments.get('action') in ('preview', 'list'))


def object_library_environment(project_path, environment):
    """Compose the Builder runtime only in the backend interpreter."""
    import os
    from .builder_facade import library_runtime_source

    source = library_runtime_source(project_path)
    if not source:
        return None
    prefixes = {'PYTHONPATH': str(source), 'LD_LIBRARY_PATH': str(Path(source)/'bin')}
    if all(environment.get(key, '').split(os.pathsep)[0] == prefix for key, prefix in prefixes.items()):
        return None
    return {**environment, **{key: os.pathsep.join(filter(None, (prefix, environment.get(key))))
                              for key, prefix in prefixes.items()}}


def stage_support(stage: str) -> dict:
    if stage in ('scene_capture','sdk_calibration','capture_session','paired_session','teleoperation','annotation','datagen','simulation_evaluation','train','offline_validation','hub_download','hub_upload'):
        return {'runnable':True,'reason':'지원 입력 검증 후 실행; 엔진 초기화는 실행 시 확인'}
    if stage=='real_evaluation':return {'runnable':True,'reason':'실물 관측과 정책 추론 · execute 모드는 명령 매핑과 명시 시작이 필요합니다'}
    if stage in ('capture','precision_calibration','real_sim'):return {'runnable':True,'reason':'오프라인 보존 자료/SDK 설정 검사만 실행합니다. 실제 장치/모터/카메라를 연결하지 않습니다.'}
    if stage=='source':return {'runnable':True,'reason':'Recorded Target Stream 또는 Live Leader 읽기 → Simulation Source. 실제 Follower 명령 없음.'}
    return {'runnable':False,'reason':'이 단계의 실행 Runner는 구현·검증되지 않았습니다. 직접 API 기능과 구분합니다.'}


def run_outcome(record: dict) -> dict:
    summary=record.get('attempt_summary') or {};status=record.get('status','unknown')
    rows=summary.get('history')
    successes=summary.get('successes',sum(r['status']=='success' for r in rows) if rows is not None else None)
    failures=summary.get('failures',sum(r['status'] in ('failure','ik_failure') for r in rows) if rows is not None else None)
    progress = summary.get('summary') or record.get('progress', {}).get('summary', {})
    goal = summary.get('target_reached', progress.get('goal_reached'))
    message = None
    if goal is False and status == 'completed' and progress.get('shortfall'):
        message = (f"목표 미달 · {progress['successes']}/{progress['target_successes']}, {progress['shortfall']}개 부족"
                   f" · 시도 {progress['attempts']}/{progress['max_attempts']} · 남은 예산 {progress['remaining_attempts']}회"
                   + (" · 이어쓰려면 누적 최대 시도 수를 늘리세요." if not progress['remaining_attempts']
                      else " · 기존 결과에서 이어쓰기 하세요."))
    return {'existing_episodes':summary.get('existing_episodes'),'added_episodes':summary.get('added_episodes'),'successes':successes,'failures':failures,'attempts':summary.get('attempts'),'success_rate':summary.get('success_rate'),'worker_status':status,'worker_finished':status in ('completed','failed','cancelled'),
        'completed_episodes':record.get('completed_episodes'),
        'goal_reached':goal,'goal_message':message,'budget_exhausted':summary.get('budget_exhausted'),
        'needs_resume':summary.get('fresh_worker_required',False),'task_success':summary.get('latest',{}).get('success'),
        'error':record.get('error'),'summary':summary,
        'exit_code':record.get('exit_code'),'process_finished':record.get('exit_code') is not None,'process_error':record.get('process_error')}


def prepared(path: str,modules: str) -> dict:
    from ..cli import prepare
    plan=prepare(path,task_modules=modules);support=stage_support(plan.stage)
    if not support['runnable']:return {**support,'state':'prepared','plan':plan.summary()}
    if plan.stage=='scene_capture':
        from ..robot.scene_observation import construct
        construct(plan)  # Identity resolution and constructors only, never connect.
        return {**support,'state':'runtime_ready','plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
    if plan.stage=='sdk_calibration':
        from ..robot.sdk_calibration import validate
        validate(plan)
        return {**support,'state':'runtime_ready','plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
    if plan.stage=='paired_session':
        from ..robot.session_devices import construct
        from ..robot.scene_render import SceneView
        devices,cameras,_=construct(plan)
        if 'configuration' in plan.resolved_inputs:
            from ..robot.p2_video import preview_view
            preview_view(plan,devices['follower'].precision_mapper.metadata())
            return {**support,'state':'runtime_ready','reason':'Sim / Real 오차 보정 · 관측 전용 · 모터 명령 없음',
                    'plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
        SceneView(plan.resolved_inputs['scene']['path'],plan.engine,plan.resolved_inputs['engine_config']['path'],
                  devices['follower'].precision_mapper.metadata(),explicit='calibration_configuration' in plan.resolved_inputs)
        return {**support,'state':'runtime_ready','reason':'연결 후 Follower 실측 자세를 Sim에 반영합니다. Leader 추종은 Teleop 시작을 따로 누르세요.','plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
    if plan.stage=='capture_session':
        from ..robot.session_devices import construct
        construct(plan)
        return {**support,'state':'runtime_ready','reason':'지속 관측 준비 · Teleoperation 시작 버튼으로 실물 Leader 추종','plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
    if plan.stage in ('teleoperation','real_evaluation') and plan.effective_settings['execution'].get('mode')=='gripper_once':
        from ..robot.live import open_inputs
        from ..robot.configuration import prepare_gripper_command
        opts=plan.effective_settings['execution']
        if 'max_gripper_delta_raw'not in opts or plan.stage=='teleoperation' and 'gripper_target_rad'not in opts:raise ValueError('실행 YAML에 허용할 최대 이동량 execution.max_gripper_delta_raw를 입력하세요. Teleoperation에는 gripper_target_rad도 필요합니다.')
        device,_=open_inputs(plan)
        prepare_gripper_command(device,plan)
        if plan.stage == 'real_evaluation':
            from ..robot.effective_profile import pipeline_joint_adapter
            pipeline_joint_adapter(plan, precision_mapper=device.precision_mapper)
        return {**support,'state':'runtime_ready','reason':'그리퍼 전용 사전검사 → 별도 현장 승인 후 Goal 1회. 팔 5축/모든 Torque 쓰기 금지.','plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
    if plan.stage=='real_evaluation' and plan.effective_settings['execution'].get('mode')=='fake_all':
        from ..robot.teleoperation import fake_device
        from ..robot.calibration import load_profile
        from ..recipe import _plain
        fake_device(_plain(plan.input_documents['device_profile']),load_profile(plan.resolved_inputs['calibration_profile']['path'],role='follower'))
        return {**support,'state':'runtime_ready','reason':'Fake 6축 Policy · 메모리 장치/합성 RGB만 사용 · 실물 포트/명령 없음','plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
    if plan.stage in ('capture','precision_calibration','real_evaluation','real_sim') and plan.effective_settings['execution'].get('mode')!='offline':
        from ..robot.live import open_inputs
        execute = plan.stage == 'real_evaluation' and plan.effective_settings['execution'].get('mode') == 'execute'
        if plan.effective_settings['execution'].get('max_frames',1)<1:raise ValueError('양수 max_frames를 지정하세요')
        if 'calibration_profile'not in plan.resolved_inputs:raise ValueError('선택한 Precision Profile이 필요합니다')
        if execute and 'device_effective_calibration' not in plan.resolved_inputs:
            raise ValueError('실물 자율 구동에는 활성 관절 보정 프로필이 필요합니다.')
        if plan.stage=='real_evaluation' and plan.scene is None:
            raise ValueError('Policy 관측 실행에 사용할 Scene Package(scene.json)를 선택하세요.')
        if plan.stage=='real_evaluation' and plan.input_documents.get('policy_config',{}).get('type')=='simvla':
            from ..learning.policy import register_policy_type
            register_policy_type('simvla')
        device,_=open_inputs(plan)  # Constructors only: no connection, camera start or motor writes.
        if 'device_effective_calibration' in plan.resolved_inputs:
            from ..robot.effective_profile import RealPolicyCalibrationAdapter, pipeline_joint_adapter

            adapter,_=pipeline_joint_adapter(plan, precision_mapper=device.precision_mapper)
            RealPolicyCalibrationAdapter(adapter, device.precision_mapper)
        reason = ('실물 정책 명령 매핑 확인 · 시작 전 현장 안전 확인 필요' if execute
                  else '실물 읽기 전용 · Goal/Torque 쓰기 없음')
        return {**support,'state':'runtime_ready','reason':reason,'plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
    if plan.stage=='teleoperation':
        if plan.effective_settings['execution']['mode']=='fake_all':
            from ..robot.teleoperation import fake_device
            from ..robot.calibration import load_profile
            for key,profile in (('device_profile','calibration_profile'),('leader_device_profile','leader_calibration_profile')):
                if key not in plan.input_documents or profile not in plan.resolved_inputs:raise ValueError('Fake full-axis Teleoperation needs explicit Leader and Follower profiles')
                from ..recipe import _plain
                fake_device(_plain(plan.input_documents[key]),load_profile(plan.resolved_inputs[profile]['path']))
        else:
            from ..robot.live import open_inputs
            open_inputs(plan)
    if plan.stage=='source':
        if 'source_dataset' in plan.resolved_inputs:
            from ..data.native import load_catalog
            from robot_learning_workbench.data.recording import validate_recording
            source=load_catalog(plan.resolved_inputs['source_dataset']['path']);validate_recording(source.execution.get('recording',{}))
            if source.execution.get('stage')!='source' or source.execution.get('engine')!=plan.engine or not source.episodes:raise ValueError('엔진이 일치하는 Source target stream이 필요합니다')
        else:
            if plan.engine=='mujoco':
                from ..engines.mujoco.source import resolved_model_config
                resolved_model_config(plan)
            if plan.effective_settings['execution'].get('num_envs',1)!=1:raise ValueError('Live Leader Source는 현재 env_num: 1을 사용합니다. 독립 다중 환경 Live 입력은 아직 지원하지 않습니다.')
            if 'device_effective_calibration' in plan.resolved_inputs:
                from ..robot.effective_profile import pipeline_joint_adapter

                pipeline_joint_adapter(plan)
            from ..robot.configuration import create_leader
            device=create_leader(plan)
            if not device.read_only:raise ValueError('Live Leader must preserve torque and never send motor commands')
    if plan.stage=='datagen':
        from importlib import import_module
        import_module('robot_learning_workbench.engines.'+plan.engine+'.datagen').load_inputs(plan)
    elif plan.stage=='annotation':
        from ..data.native import load_catalog
        from robot_learning_workbench.data.recording import validate_recording
        catalog=load_catalog(plan.resolved_inputs['dataset']['path']);validate_recording(catalog.execution.get('recording',{}))
        from robot_learning_workbench.data.recording import validate_source_ranges
        validate_source_ranges(catalog)
        if catalog.execution.get('stage')!='source':raise ValueError('원본 Source Dataset이 필요합니다')
        from ..data.recording import replay_settings
        replay_settings(plan,catalog)
        if plan.engine=='isaac':
            from ..engines.isaac.annotation import validate_source
            validate_source(catalog)
    elif plan.stage=='train':
        from ..learning.train import training_preflight
        checks = training_preflight(plan)
    elif plan.stage=='simulation_evaluation':
        from ..learning.policy import checkpoint_record,register_policy_type
        path=Path(plan.resolved_inputs['policy']['path'])
        if (path/'workbench-checkpoint.json').is_file():checkpoint_record(path)
        from lerobot.configs.policies import PreTrainedConfig
        from lerobot.policies import factory
        name=plan.input_documents['policy_config'].get('type')
        register_policy_type(name)
        if name not in PreTrainedConfig.get_known_choices():raise ValueError('설치된 LeRobot에 등록되지 않은 Policy입니다')
    result = {**support,'state':'runtime_ready','plan':plan.summary(),'prepared_sha256':plan.sha256,'recipe_sha256':plan.recipe_sha256}
    if plan.stage == 'train':
        result['training_preflight'] = checks
    if plan.stage == 'hub_upload':
        from ..learning.hub import upload_files
        result['upload_files'] = upload_files(plan.resolved_inputs['artifact']['files'],
                                              plan.effective_settings['execution']['repo_type'])
    return result


def episode_plot(source: str, selection_id: str) -> dict:
    from ..data.review import episode_plot as project
    return project(source,selection_id)


def _evaluation_scene(workspace, catalog):
    from dataclasses import asdict
    from ..scene_preparation import catalog_projects, registered_scene

    identity = catalog.execution.get('scene_identity') or {}
    for project in catalog_projects(workspace):
        if project.info['id'] == identity.get('scene_id'):
            scene, settings = registered_scene(project, identity.get('revision'))
            if asdict(scene.identity) == identity:
                return scene, settings['scene']
    raise ValueError('The exact registered Scene used for this evaluation is unavailable')


def execute(request: dict) -> dict:
    """Explicit existing function calls, not an extensible operation registry."""
    op=request['operation'];args=request.get('arguments',{})
    if op in ('mix_preview', 'mix_publish'):
        from ..data.lerobot import materialize_mix
        from .paths import protected_destination
        recipe, base = args['recipe'], Path(args['base_dir'])
        target = base / recipe['output']['directory']
        if protected_destination(target, workspace=args.get('workspace')):
            raise ValueError('원본·자산·런타임 폴더를 피해 새 Dataset 경로를 선택하세요.')
        if op == 'mix_preview':
            return materialize_mix(recipe, base_dir=base, dry_run=True)
        if not args.get('expected_plan'):
            raise ValueError('혼합 계획을 먼저 확인하세요.')
        from ..data.native import load_catalog
        from ..recipe_inputs import mixed_dataset_selection

        publication = {}
        def pin(staging):
            publication.update(mixed_dataset_selection(staging))

        path = materialize_mix(recipe, base_dir=base, expected_plan=args['expected_plan'], on_staged=pin)
        catalog = load_catalog(path)
        mixed_dataset_selection(path, expected=publication)
        publication.update(identity=vars(catalog.identity), plan_sha256=catalog.metadata['mix']['plan_sha256'])
        return {'output': str(path), 'publication': publication}
    if op == 'auto_compare_evaluation':
        from ..learning.experiment import auto_compare_evaluation
        return auto_compare_evaluation(**args)
    if op == 'comparison_choices':
        from ..results import comparison_choices
        return {'items': comparison_choices(**args)}
    if op == 'compare_runs':
        from ..learning.experiment import compare_saved_runs
        selected = {item['path']: item for item in args['items']}
        return compare_saved_runs(selected, baseline=args['baseline'], selections=selected)
    if op in ('result_history', 'inspect_result', 'change_result'):
        from ..results import result_history, inspect_result, change_result
        if op == 'result_history':
            return {'items': result_history(**args)}
        return (inspect_result if op == 'inspect_result' else change_result)(**args)
    if op=='object_library':
        from .builder_facade import library_operation
        arguments=dict(args);project_path=arguments.pop('project');action=arguments.pop('action')
        return library_operation(project_path,action,**arguments)
    if op=='precision_profile':
        from ..robot.calibration import load_profile,JOINTS
        from ..data.native import file_sha256
        profile=load_profile(args['path']);joints=[];references=[]
        for name in JOINTS:
            entry=profile['joints'][name]
            joints.append({'joint':name,'anchor_raw':entry['anchor_raw'],'rad_per_count':entry['rad_per_count'],'reference_angle_rad':entry['reference_angle_rad'],'max_error_deg':entry.get('review',{}).get('max_error_deg'),'status':entry['status']})
            references.extend({'joint':name,'raw':ref['raw'],'angle_rad':ref.get('angle_rad'),'split':ref.get('split'),'evidence':ref.get('evidence'),'reference_id':ref.get('reference_id')}for ref in entry.get('references',[]))
        return {'path':str(Path(args['path']).resolve()),'source_sha256':file_sha256(args['path']),'role':profile['role'],'urdf_sha256':profile['urdf_sha256'],'physical_verified':profile.get('physical_verified',False),'joints':joints,'references':references}
    if op=='episode_plot':return episode_plot(**args)
    if op=='positions':
        from scene_contract.package import load_scene
        from ..data.curation import position_distribution
        return position_distribution(args['source'],args['object_id'],scene=load_scene(args['scene']),frame=args['frame'],split=args.get('split'))
    if op=='training_config':
        from ..learning.policy import make_policy_config
        from lerobot.configs.train import TrainPipelineConfig
        from lerobot.configs.default import DatasetConfig
        cfg=TrainPipelineConfig(dataset=DatasetConfig(repo_id='local/dataset',root=Path(args['dataset'])),policy=make_policy_config(args['policy_type'],variant=args.get('variant')),output_dir=Path(args['output']),eval_freq=0)
        cfg.policy.device = 'cuda'
        cfg.policy.push_to_hub=False
        if hasattr(cfg.policy,'pretrained_backbone_weights'):cfg.policy.pretrained_backbone_weights=None
        return {'config':cfg.to_dict()}
    if op=='policy_catalog':
        from ..learning.policy import policy_catalog
        return {'policies':policy_catalog()}
    if op=='hub_resolve':
        from ..learning.hub import resolve
        return resolve(**args)
    if op.startswith('session_'):
        from .session_operations import execute as session_operation
        return session_operation(op,args)
    if op=='hardware_result':
        root=Path(args['path']);file=root/'hardware-report.json'if(root/'hardware-report.json').is_file()else root/'gripper-report.json'
        result=json.loads(file.read_text())
        small={k:result[k]for k in ('status','frames','command_sent','physical_verified','snapshot_quality','policy','precision','real_sim','motion','arm_commands','control_ticks','holds','policy_actions','slow_inferences','measured_hz','torque_commands','effect','error','proposal','failure_diagnostic','motion_stop','stop_diagnostic','native_recording_error')if k in result}
        for key in ('execution_outcome', 'inference_discards', 'drive_checks_not_run', 'activation_retries'):
            if key in result:
                small[key] = result[key]
        benchmark = result.get('inference_benchmark') or {}
        latency = (benchmark.get('latency_ms') or {}).get('policy_input_to_action') or {}
        skip = (result.get('skipped_ticks') or {}).get('last') or {}
        failure = result.get('failure_diagnostic') or {}
        small.update(inference_p95_ms=latency.get('p95'), inference_deadline_ms=benchmark.get('inference_deadline_ms'),
                     remaining_control_ms=failure.get('remaining_control_ms', skip.get('remaining_control_ms')))
        observations=result.get('observations',[])
        if observations:
            row=observations[-1];small['last_observation']={k:row[k]for k in ('timestamp_ns','q_measured','raw','native')if k in row};small['last_observation']['joint_order']=result.get('mapping',{}).get('joint_order',[])
        if (root/'COMPLETE').is_file() and (root/'capture_manifest.yaml').is_file():
            from real2sim_builder.capture import load_session
            manifest,samples,_=load_session(root);small['verified_capture_frames']=len(samples)
        small['images']={kind:{n:str(root/(kind+'-'+n+'.png'))for n in ('side','wrist')if(root/(kind+'-'+n+'.png')).is_file()}for kind in ('real','sim')}
        return small
    if op=='hub_create':
        from ..learning.hub import create_repository
        return create_repository(**args)
    if op=='source_scenes':
        from ..scene_preparation import list_scenes
        from .session_operations import calibration_options
        result = {'scenes': list_scenes(args['workspace']), 'calibration_options':calibration_options(args['workspace'])}
        if args.get('include_revisions'):
            from .pipeline_inputs import scenes
            result['revisions'] = scenes(args['workspace'])['scenes']
        return result
    if op=='pipeline_task':
        from .pipeline_inputs import scene_task
        return scene_task(**args)
    if op=='capture_comparisons':
        from ..robot.pairs import render_comparisons
        return {'images':render_comparisons(**args)}
    if op=='refit_captures':
        from real2sim_builder.refit_catalog import capture_catalog
        return capture_catalog(**args)
    if op=='device_configurations':
        from ..robot.registration import catalog_configurations
        return {'configurations':list(catalog_configurations(**args))}
    if op in ('pipeline_scenes','pipeline_dataset'):
        from .pipeline_inputs import scenes,dataset_inputs
        if op == 'pipeline_dataset':return dataset_inputs(**args)
        from .session_operations import calibration_options
        return {**scenes(**args),'calibration_options':calibration_options(args['workspace'])}
    if op=='prepare':return prepared(**args)
    if op=='start':
        from ..run import start,StartRequest
        from ..recipe import read_recipe
        from ..data.native import file_sha256
        doc=read_recipe(args['path'])
        if doc.sha256!=args['expected_recipe_sha256']:raise ValueError('검사 후 Recipe가 변경되었습니다. 다시 검사하세요.')
        modules=Path(args['modules']);ready=prepared(args['path'],str(modules))
        if ready['prepared_sha256']!=args['expected_prepared_sha256']:raise ValueError('검사 후 입력이 변경되었습니다. 다시 검사하세요.')
        if not ready['runnable']:raise ValueError(ready['reason'])
        output=(doc.base_dir/doc.spec.output['directory']).resolve()
        needs_tasks=bool(doc.spec.objects or doc.spec.functions)
        handle=start(StartRequest(args['request_id'],doc.path,doc.sha256,doc.spec.stage,output,modules if needs_tasks else None,file_sha256(modules) if needs_tasks else None,ready['prepared_sha256']))
        return {'run_id':handle.run_id,'request_id':handle.request_id,'run_dir':str(handle.run_dir),'output_path':str(output)}
    if op == 'real_export_candidates':
        from ..data.curation import real_eval_export_candidates
        return real_eval_export_candidates(**args)
    if op == 'export_real_eval':
        from ..data.lerobot import export_real_eval_episodes
        return {'path': str(export_real_eval_episodes(**args))}
    if op == 'export_expert_corrections':
        from ..data.lerobot import export_expert_corrections
        from .paths import protected_destination
        if protected_destination(args['output'], workspace=args['workspace']):
            raise ValueError('원본과 런타임 밖의 새 Dataset 위치를 선택하세요.')
        path = export_expert_corrections(args['source'], args['output'], expected_identity=args['expected_identity'])
        return {'path': str(path)}
    if op == 'manual_eval_label':
        from ..data.real_evaluation import save_manual_label
        from ..results import label_comparison_tokens

        if not args.get('expected_identity'):
            raise ValueError('평가 원본 ID가 없습니다. 다시 열어 주세요.')
        workspace = args.get('workspace')
        if workspace is not None and args.get('initial_position') is not None:
            from ..data.native import load_catalog

            scene, _ = _evaluation_scene(workspace, load_catalog(args['run']))
            position = args['initial_position']
            if position['object_id'] not in scene.scene['objects'] or position['frame'] not in scene.scene['frames']:
                raise ValueError('Select an object and coordinate frame from the recorded Scene')
        root = Path(args['run']).resolve()
        before, original = label_comparison_tokens(root)
        labels = save_manual_label(**{key: value for key, value in args.items() if key != 'workspace'})
        after, current = label_comparison_tokens(root)
        change = dict(path=str(root), identity=labels['dataset_identity'], before=before,
                      after=after if original and original == current else None)
        return dict(labels, comparison_change=change)
    if op in ('eval_grid', 'target_datagen_preview', 'target_datagen_draft'):
        from ..data.native import load_catalog, task_object_ids
        from ..data.placement_coverage import outcome_grid, read_eval_starts, save_target_drafts

        catalog = load_catalog(args['source'])
        scene, scene_path = _evaluation_scene(args['workspace'], catalog)
        object_ids = list(task_object_ids(catalog.execution)) or [
            name for name, spec in scene.scene['objects'].items() if spec['role'] == 'task_object'
        ]
        if not object_ids:
            raise ValueError('The evaluation has no Scene task objects')
        if op != 'eval_grid':
            from .paths import protected_destination
            workspace = args['workspace']
            root = Path(workspace) / 'datagen'
            if any(protected_destination(path, workspace=workspace) for path in (args['destination'], root)):
                raise ValueError('원본·자산·런타임 밖에 초안을 저장하세요.')
            if op == 'target_datagen_draft' and 'regions' in args and not args.get('expected_plan'):
                raise ValueError('저장 전에 구역별 계획을 확인하세요.')
            return save_target_drafts(scene=scene_path, preview=op == 'target_datagen_preview',
                                      output_root=root, **{k: v for k, v in args.items() if k != 'workspace'})
        object_id = args.get('object_id') or object_ids[0]
        frame = args.get('frame') or 'world'
        starts = read_eval_starts(catalog, scene, object_id=object_id, frame=frame)
        if (args.get('expected_identity') != starts['dataset_identity']
                or args.get('expected_label_version') != starts['label_version']):
            raise ValueError('평가 원본 또는 수동 판정이 변경되었습니다. 다시 열어 주세요.')
        grid = outcome_grid(starts.pop('rows'), bins=args.get('bins', 8))
        return {**starts, **grid, 'objects': object_ids, 'frames': sorted(scene.scene['frames'])}
    if op=='curation_datasets':
        from ..data.curation import discover_datasets
        return {'datasets':discover_datasets(args['workspace'])}
    if op=='curation_editor':
        from ..data.revisions import editor_catalog
        return editor_catalog(**args)
    if op=='quality_report':
        from ..data.validation import validate_dataset
        return validate_dataset(**args)
    if op=='curation_revisions':
        from ..data.revisions import revision_choices
        return revision_choices(**args)
    if op=='save_revision':
        from ..data.revisions import save_revision
        saved=save_revision(**args)
        return {'datasets':[{'role':role,'path':str(catalog.root),'episodes':len(catalog.episodes)}for role,catalog in saved.items()]}
    if op=='catalog':
        from ..attempt_progress import saved_attempt_progress
        from ..data.curation import inspect_dataset
        from ..data.native import load_catalog,task_object_ids
        catalog=load_catalog(args['path'])
        from ..data.quality import motion_quality
        from ..data.lerobot import recorded_task
        descriptions=list(dict.fromkeys(recorded_task(catalog,ep)for ep in catalog.episodes))
        inspection=inspect_dataset(catalog);quality=motion_quality(catalog)
        for row in inspection['episodes']:row['quality']=quality[row['selection_id']]
        return {'path':str(catalog.root),'kind':catalog.kind,'inspection':inspection,'task_descriptions':descriptions,
                'active_objects':catalog.execution.get('active_objects',[]),'task_objects':list(task_object_ids(catalog.execution)),'engine':catalog.execution.get('engine'),
                'attempt_progress':saved_attempt_progress(inspection['source_attempts'], catalog.execution)}
    if op=='frame':
        from ..data.curation import review_frame
        from ..data.native import load_catalog
        result=review_frame(args['source'],args['selection_id'],args['frame']);result['values']={k:v.tolist() for k,v in result['values'].items()};folder=Path(args['preview_directory']).resolve()
        catalog=load_catalog(args['source'])
        if any(folder.is_relative_to(ep.source_root) for ep in catalog.episodes):raise ValueError('Preview must be outside immutable inputs')
        folder.mkdir(parents=True,exist_ok=True);images={}
        for camera,rgb in result.pop('rgb').items():
            # Only this single reviewed frame; no MP4 decode in the Qt thread.
            h,w=rgb.shape[:2];target=folder/(camera+'.ppm')
            target.write_bytes(f'P6\n{w} {h}\n255\n'.encode()+rgb.tobytes());images[camera]=str(target)
        return {**result,'images':images}
    if op in ('split','save_curation','materialize','merge'):
        from ..data import curation
        if op=='split':return curation.split_dataset(**args)
        if op=='save_curation':
            curation.save_curation(**args);return {'path':str(Path(args['path']).resolve())}
        from ..data import lerobot
        if op=='merge':
            from ..data.native import load_catalog,DataError
            catalogs=[load_catalog(path)for path in args['sources']]
            if any(catalog.kind!='lerobot'for catalog in catalogs):raise DataError('MERGE_INCOMPATIBLE','sources','Dataset Merge는 LeRobot Dataset 폴더를 선택하세요.')
            output=lerobot.merge(**{**args,'sources':catalogs})
        else:output=lerobot.materialize(**args)
        return {'path':str(output)}
    raise ValueError('지원하지 않는 UI operation: '+op)


def _exec_runtime(raw, environment):
    """Keep Qt's process handle and replay the consumed request on the new stdin."""
    import os
    from tempfile import TemporaryFile

    with TemporaryFile() as request:
        request.write(raw.encode('utf-8'))
        request.seek(0)
        os.dup2(request.fileno(), 0, inheritable=True)
        os.execve(sys.executable, [sys.executable, '-B', '-m', 'robot_learning_workbench.ui.operations'], environment)


def main():
    import contextlib
    import importlib.util
    import os
    from ..data.native import plain
    try:
        raw = sys.stdin.read()
        request = json.loads(raw)
        if request.get('operation') == 'object_library':
            environment = object_library_environment(request['arguments']['project'], os.environ)
            if environment is not None:
                _exec_runtime(raw, environment)
        if request.get('operation') in ('prepare', 'start', 'pipeline_task') and importlib.util.find_spec('pxr') is None:
            op = request['operation']
            arguments = request['arguments']
            if op == 'pipeline_task':
                isaac = arguments['engine'] == 'isaaclab'
            else:
                from ..recipe import STAGE_SPECS, read_recipe
                spec = read_recipe(arguments['path']).spec
                isaac = spec.engine == 'isaaclab' and STAGE_SPECS[spec.stage].native_mode == 'physics'
            if isaac:
                from real2sim_builder.cameras import isaac_usd_environment
                # USD shared-library paths are read when the interpreter starts.
                env = isaac_usd_environment()
                if env.get('PYTHONPATH') == os.environ.get('PYTHONPATH'):
                    raise RuntimeError('NEEDS_RUNTIME: Isaac OpenUSD could not be loaded')
                _exec_runtime(raw, env)
        with contextlib.redirect_stdout(sys.stderr):result=execute(request)
        print(json.dumps({'ok':True,'result':plain(result)},ensure_ascii=False));return 0
    except Exception as error:
        from ..recipe import _plain
        print(json.dumps({'ok':False,'error':{'code':getattr(error,'code','INPUT_INVALID'),'message':str(error),
            'issues':_plain(getattr(error,'issues',()))}},ensure_ascii=False));return 2


if __name__=='__main__':raise SystemExit(main())
