"""Official Trainer subprocess lifetime and a one-shot device check before the first forward pass.

https://github.com/huggingface/lerobot/blob/v0.4.1/src/lerobot/scripts/lerobot_train.py
"""
import math,os,sys,re,time,subprocess,signal
from decimal import Decimal
from pathlib import Path
from ..data.native import DataError,atomic_json,load_catalog,read_json
from ..data.lerobot import _pinned,control_contract
from ..run import output_auxiliary_path
from .experiment import training_lineage, write_experiment_manifest
from .policy import checkpoint_record,seal_checkpoint,_training_config,_resolved_request,_resume_config_matches,register_policy_type


def _validate_finetune(config: dict) -> None:
    policy = config['policy']
    if not policy.get('pretrained_path'):
        raise DataError('TRAIN_CONFIG_INVALID', 'weights', 'Fine-tuning needs explicit local pretrained_path')
    folder = Path(policy['pretrained_path'])
    if not (folder / 'model.safetensors').is_file():
        raise DataError('TRAIN_CONFIG_INVALID', 'weights', 'Local pretrained Policy weights required')
    saved = read_json(folder / 'config.json')
    if saved.get('type') != policy['type']:
        raise DataError('TRAIN_CONFIG_INVALID', 'policy.type', 'Fine-tune Policy type differs from pretrained config')

    # LeRobot fills empty feature maps from this run's dataset before saving a
    # model. Never fill them from the checkpoint being checked against it.
    infer = any(saved.get(key) and not policy.get(key) for key in ('input_features', 'output_features'))
    parsed = _training_config(config, validate=False, features=infer)
    requested = parsed['policy']
    previous = _training_config({**config, 'policy': saved}, validate=False)['policy']
    adjustable = {'device', 'use_amp', 'push_to_hub', 'repo_id', 'private', 'tags', 'license',
                  'pretrained_path', 'pretrained_backbone_weights', 'load_vlm_weights'}
    if policy['type'] == 'act' and config.get('use_policy_training_preset', True):
        # An exported train_config can still contain the previous resolved
        # optimizer. The preset would overwrite it and sealing would fail late.
        if parsed.get('optimizer') is not None and parsed['optimizer'].get('lr') != requested['optimizer_lr']:
            raise DataError('TRAIN_CONFIG_INVALID', 'optimizer.lr', 'Match policy.optimizer_lr or use a null optimizer for the ACT preset')
        adjustable.add('optimizer_lr')
    for key in sorted(requested.keys() - adjustable):
        if previous.get(key) != requested[key]:
            raise DataError('TRAIN_CONFIG_INVALID', f'policy.{key}', 'Fine-tune architecture/features must match pretrained config')


def validate_config(config: dict,*,dataset: Path,output: Path,mode: str) -> None:
    _pinned();p=config.get('policy',{});d=config.get('dataset',{})
    if not isinstance(p,dict) or not isinstance(p.get('type'),str):raise DataError('TRAIN_CONFIG_INVALID','policy','Explicit official Policy configuration required')
    if p.get('type')=='smolvla':
        if not p.get('vlm_model_name') or not (Path(p['vlm_model_name'])/'config.json').is_file():raise DataError('TRAIN_CONFIG_INVALID','vlm_model_name','Explicit cached local VLM snapshot required; no network fallback')
        if p.get('adapt_to_pi_aloha',False) or p.get('use_delta_joint_actions_aloha',False):raise DataError('TRAIN_CONFIG_INVALID','action','Absolute model-rad contract required')
    if p.get('type')=='simvla':
        register_policy_type('simvla')
        if not config.get('use_policy_training_preset',True):
            raise DataError('TRAIN_CONFIG_INVALID','optimizer','SimVLA requires the grouped policy optimizer preset')
        if mode=='scratch':
            backbone=Path(p.get('backbone_path') or '')
            if not backbone.is_absolute() or not (backbone/'config.json').is_file() or not list(backbone.glob('model*.safetensors')):
                raise DataError('TRAIN_CONFIG_INVALID','backbone_path','Select an absolute local SimVLA backbone snapshot')
            tokenizer=Path(p.get('tokenizer_path') or ('' if p.get('variant')=='v2' else backbone))
            if not tokenizer.is_absolute() or not (tokenizer/'tokenizer_config.json').is_file():
                raise DataError('TRAIN_CONFIG_INVALID','tokenizer_path','Select an absolute local tokenizer snapshot')
    if not config.get('output_dir') or Path(config['output_dir']).resolve()!=output.resolve():raise DataError('TRAIN_CONFIG_INVALID','output_dir','Explicit new output must match Recipe')
    if not d.get('root') or Path(d['root']).resolve()!=dataset.resolve() or not isinstance(d.get('repo_id'),str):raise DataError('TRAIN_CONFIG_INVALID','dataset','Explicit local Dataset must match Recipe')
    if d.get('episodes') is not None or d.get('streaming') or d.get('revision'):raise DataError('TRAIN_CONFIG_INVALID','dataset','Use exact local materialization; no episodes filter/network revision')
    if p.get('push_to_hub', False) is not False or config.get('wandb',{}).get('enable',False) is not False:raise DataError('TRAIN_CONFIG_INVALID','external','Hub and WandB disabled in this runner')
    if p.get('pretrained_backbone_weights') is not None:raise DataError('TRAIN_CONFIG_INVALID','weights','Use provisioned local pretrained Policy; no implicit backbone download')
    if mode=='scratch' and p.get('pretrained_path'):raise DataError('TRAIN_CONFIG_INVALID','weights','Scratch must not load Policy pretrained_path; select finetune')
    # On Resume the official parser replaces the historical base model with
    # the closed checkpoint verified by training_command and freeze_inputs.
    if mode=='finetune':
        _validate_finetune(config)
    if config.get('env') is not None:raise DataError('TRAIN_CONFIG_INVALID','evaluation','No automatic physical/evaluation environment')
    if type(config.get('eval_freq', 0)) is not int or config.get('eval_freq', 0) < 0:
        raise DataError('TRAIN_CONFIG_INVALID', 'eval_freq', 'Nonnegative evaluation frequency required')
    if bool(config.get('resume',False))!=(mode=='resume'):raise DataError('TRAIN_CONFIG_INVALID','resume','Recipe and official config differ')
    if any(type(config.get(k)) is not int or config[k]<1 for k in ('steps','batch_size','save_freq','log_freq')):raise DataError('TRAIN_CONFIG_INVALID','steps','Explicit positive steps/batch/save/log required')
    if not config.get('save_checkpoint',True):raise DataError('TRAIN_CONFIG_INVALID','save_checkpoint','Closed checkpoints required')

    from lerobot.configs.policies import PreTrainedConfig
    from lerobot.policies import factory
    if p.get('type') not in PreTrainedConfig.get_known_choices():raise DataError('POLICY_UNSUPPORTED','policy','Policy is not registered in installed LeRobot')
    if 'pretrained_backbone_weights' not in p:
        # An omitted ACT field resolves to ImageNet weights in the pinned release.
        if _training_config(config, validate=False)['policy'].get('pretrained_backbone_weights') is not None:
            raise DataError('TRAIN_CONFIG_INVALID', 'weights', 'Set policy.pretrained_backbone_weights to null to avoid an implicit download')


def _observation_sources(features, rename_map, processor_folder):
    """LeRobot 0.4.1 injects rename_map only into a loaded observation processor."""
    from lerobot.processor.rename_processor import RenameObservationsProcessorStep

    raw = {key: key for key in features if key.startswith('observation.')}
    if not processor_folder or not rename_map:
        return raw
    sources = RenameObservationsProcessorStep(rename_map=rename_map).observation(raw)
    if len(sources) != len(raw) or not all(key.startswith('observation.') for key in sources):
        raise DataError('TRAIN_CONFIG_INVALID', 'rename_map', '변환 후 관측 키가 중복되거나 관측 영역을 벗어납니다.')
    if sources.get('observation.state') != 'observation.state':
        raise DataError('TRAIN_CONFIG_INVALID', 'rename_map', '6축 관절 상태의 의미를 바꿀 수 없습니다.')
    return sources


def _check_mapped_inputs(parsed, root, folder, mapped, features):
    """The trainer renames observations but passes dataset statistics under their original keys."""
    import numpy as np
    from lerobot.datasets.factory import IMAGENET_STATS
    from lerobot.datasets.utils import load_stats

    steps = read_json(folder/'policy_preprocessor.json').get('steps', [])
    names = [step.get('registry_name') for step in steps]
    rename, normalize = 'rename_observations_processor', 'normalizer_processor'
    if (names.count(rename) != 1 or normalize not in names or 'device_processor' not in names
            or names.index(rename) > names.index(normalize)):
        raise DataError('TRAIN_CONFIG_INVALID', 'policy_preprocessor', '관측 이름 변환과 정규화 순서를 확인하세요.')
    keys = steps[names.index(normalize)].get('config', {}).get('normalize_observation_keys')
    stats = load_stats(root) or {}
    if parsed['dataset']['use_imagenet_stats']:
        for name, feature in features.items():
            if feature['dtype'] in ('video', 'image'):
                if not isinstance(stats.get(name), dict):
                    raise DataError('TRAIN_CONFIG_INVALID', 'dataset.stats',
                                    f'{name} · ImageNet 통계를 적용할 원본 카메라 통계가 없습니다.')
                stats[name].update(IMAGENET_STATS)
    normalization = parsed['policy'].get('normalization_mapping', {})
    fields = {'MEAN_STD': ('mean','std'), 'MIN_MAX': ('min','max'),
              'QUANTILES': ('q01','q99'), 'QUANTILE10': ('q10','q90')}
    for dest, source in mapped.items():
        spec = parsed['policy']['input_features'][dest]
        mode = normalization.get(spec['type'], 'IDENTITY')
        if mode == 'IDENTITY':
            continue
        if keys is not None and dest not in keys:
            raise DataError('TRAIN_CONFIG_INVALID', 'policy_preprocessor', f'{dest} 정규화가 비활성화되어 있습니다.')
        for field in fields[mode]:
            try:
                value = np.asarray(stats[dest][field], dtype=np.float32)
                expected = np.asarray(stats[source][field], dtype=np.float32)
                shape = spec['shape']
                if (not np.isfinite(value).all() or (field == 'std' and (value < 0).any())
                        or not np.array_equal(np.broadcast_to(value, shape), np.broadcast_to(expected, shape))):
                    raise ValueError
            except (KeyError, TypeError, ValueError) as error:
                raise DataError('TRAIN_CONFIG_INVALID', 'dataset.stats',
                                f'{source} → {dest} · 정규화 통계 {field} 누락 또는 불일치') from error


def _training_checks(config, catalog, mode, record, *, processor_folder=None):
    """Mirror the local trainer's feature inference without building a model or dataset."""
    from lerobot.datasets.utils import dataset_to_policy_features
    from ..data.recording import policy_joint_contract
    from .policy import training_control_evidence

    rows = []

    def report(name, expected, actual, fix=''):
        rows.append(dict(name=name, expected=str(expected), actual=str(actual), fix=fix,
                         status='warning' if fix else 'pass'))

    def mismatch(field, expected, actual, fix):
        raise DataError('TRAIN_CONFIG_INVALID', field, f'예상 {expected} · 실제 {actual} · {fix}')

    info = read_json(catalog.root/'meta/info.json')
    for role in ('val', 'validation', 'test'):
        # External official datasets may only declare split ranges in info.json.
        selection = (info.get('splits') or {}).get(role)
        span = re.fullmatch(r'(\d+):(\d+)', str(selection))
        if (catalog.splits or {}).get(role) or (selection and not (span and span[1] == span[2])):
            mismatch('dataset', 'train', f'val/test 회차 포함 ({role})', 'train 분할만 발행해 주세요.')
    report('Dataset · 분할', 'val/test 제외', f'{catalog.root} · {len(catalog.episodes)}회')
    contract = control_contract(catalog)
    previous = (record or {}).get('control_contract') or {}
    joints = policy_joint_contract()
    features = info['features']
    for key in ('observation.state', 'action'):
        feature = features.get(key, {})
        if feature.get('shape') != [6]:
            mismatch(key, '[6]', feature.get('shape'), 'SO-101의 상태와 명령 6축을 확인하세요.')
        names = feature.get('names')
        if names is not None and names != joints['joint_order']:
            mismatch(key, joints['joint_order'], names, '관절 이름과 순서를 맞춰 다시 발행하세요.')
        for field in ('unit', 'units'):
            if field in feature:
                units = feature[field]
                units = [units]*6 if isinstance(units, str) else units
                if (not isinstance(units, list) or len(units) != 6 or
                        any(str(unit).strip().lower() not in ('rad', 'radian', 'radians', 'model_rad', 'sim_model_rad')
                            for unit in units)):
                    mismatch(key, 'model rad', units, '6축의 관절 단위를 변환하세요.')
        meaning = joints['action' if key == 'action' else 'observation']
        for field in ('phase', 'meaning'):
            if field in feature and feature[field] != meaning[field]:
                mismatch(key+'.'+field, meaning[field], feature[field], '명령 전 상태와 같은 시점의 절대 위치 목표를 확인하세요.')
    if contract:
        for key in (*joints, 'robot_model', 'pose_frame'):
            if key in previous and previous[key] != contract[key]:
                mismatch(key, previous[key], contract[key], '같은 로봇과 관절 의미의 데이터를 선택하세요.')
        revision = contract['scene_identity'].get('revision') or '미기록'
        report('학습 데이터 보정', '기록된 Sim 절대 rad · 추가 변환 없음',
               f"Scene {revision} · 기록된 제어 좌표 · 추가 변환 없음")
    report('관절 순서 · 단위', 'SO-101 · 절대 model rad',
           ', '.join(joints['joint_order']) + ' · rad' if contract else '제어 출처 미기록',
           '' if contract else '원본의 관절 순서와 절대 위치 단위를 확인하세요.')
    evidence = training_control_evidence(contract, inherited=mode != 'scratch', parent=record)
    report('실물 적용 근거', '명령 전 측정 및 같은 시점의 절대 위치 목표 · 보정 계보',
           '학습 계약 확인 · 구동 승인 별도' if evidence['verified'] else ', '.join(evidence['reasons']),
           '' if evidence['verified'] else '실물 적용 보류 · 데이터와 이전 모델의 단위, 제어 시점과 보정본을 확인하세요.')

    # The model infers features from raw metadata before the batch is renamed.
    raw_features = dataset_to_policy_features(features)
    parsed = _training_config(config, validate=False, dataset_features=raw_features)
    policy = parsed['policy']
    sources = _observation_sources(features, parsed.get('rename_map'), processor_folder)
    available = {key: dict(type=value.type.value, shape=list(value.shape))
                 for key, value in raw_features.items()}
    model = policy['type']
    # SmolVLAConfig.validate_features adds synthetic slots. prepare_images
    # pads those slots only after finding at least one image in the batch.
    padding = {f'observation.images.empty_camera_{i}' for i in range(policy.get('empty_cameras', 0))}
    declared = {}
    for role, required in (('input_features', 'observation.state'), ('output_features', 'action')):
        group = policy.get(role) or {}
        if group and required not in group:
            mismatch(role, required, list(group), '필수 관절 feature를 추가하세요.')
        for key, expected in group.items():
            source = sources.get(key) if role == 'input_features' else key
            if model == 'smolvla' and source is None and key in padding:
                continue
            if expected != available.get(source) or (role == 'output_features') != (expected['type'] == 'ACTION'):
                mismatch(key, expected, available.get(source, '키 누락'), '모델과 데이터의 키, 종류 및 형상을 맞추세요.')
            declared[key] = expected
    mapped = {key: src for key, src in sources.items() if key in declared and key != src}
    if mapped:
        roles = {'observation.images.side', 'observation.images.wrist'}
        if contract and any({dest, source} == roles for dest, source in mapped.items()):
            raise DataError('TRAIN_CONFIG_INVALID', 'rename_map', '기록된 Side와 Wrist 시점은 서로 바꿀 수 없습니다.')
        _check_mapped_inputs(parsed, catalog.root, processor_folder, mapped, features)
    cameras = {key: available[src]['shape'] for key, src in sources.items()
               if src in available and available[src]['type'] == 'VISUAL'}
    if model == 'smolvla' and not cameras.keys() & declared.keys():
        mismatch('input_features', 'SmolVLA 영상 한 뷰 이상', list(cameras), '실제 카메라 입력을 확인하세요.')
    if not config.get('rename_map'):
        # make_policy() in the pinned version rejects unlisted visuals even
        # though it accepts additional non-visual fields.
        extra = cameras.keys() - declared.keys()
        if extra:
            mismatch('input_features', 'LeRobot 0.4.1 카메라 목록 일치', sorted(extra),
                     '믹서로 필요한 뷰만 발행하거나 입력 목록을 맞추세요.')
    fps = info['fps']
    if not isinstance(fps, (float, int)) or not math.isfinite(fps) or fps <= 0:
        mismatch('fps', '양수', fps, '데이터의 기록 주기를 확인하세요.')
    if previous.get('control_hz', fps) != fps:
        mismatch('fps', previous['control_hz'], fps, '모델의 기록 주기에 맞게 재표본화하세요.')
    for name, shape in cameras.items():
        if policy.get('input_features') and name not in declared:
            continue
        video = features[sources[name]].get('info') or {}
        for field, expected in zip(('video.channels','video.height','video.width','video.fps'), (*shape, fps)):
            if field in video and video[field] != expected:
                mismatch(name+'.'+field, expected, video[field], '카메라 격자와 영상 주기를 확인하세요.')
    report('상태 · 행동', 'observation.state → action', '6축 → 6축')
    report('카메라 · CHW', '모델 선언 또는 데이터에서 추론', cameras or '영상 없음')
    window = {k: policy[k] for k in ('n_obs_steps', 'chunk_size', 'n_action_steps') if k in policy}
    for key, value in window.items():
        if type(value) is not int or value < 1:
            mismatch(key, '양의 정수', value, '정책의 시간 설정을 확인하세요.')
    report('시간 설정', '정책 시간 창 · 기록 주기', f'{fps} Hz · {window}')
    if mode == 'scratch':
        report('새 학습', '초기 정책 없음', model)
    else:
        detail = (f"누적 {record['step']} → {config['steps']} step · 추가 {config['steps']-record['step']} step" if mode=='resume'
                  else f"초기 가중치 · 새 학습 {config['steps']} step")
        report('체크포인트', f'{mode} · {model}', detail,
               '' if previous else '기존 모델의 관절·제어 계약 기록이 없어 호환성을 직접 확인하세요.')
    return rows


def training_command(plan, *, checks=None, prepared=None) -> tuple[list[str],dict]:
    from ..recipe import _plain,policy_model_path
    config=_plain(plan.input_documents['training_config']);dataset=Path(plan.resolved_inputs['dataset']['path']);mode=plan.effective_settings['execution']['mode']
    config.update(output_dir=str(plan.output_path), resume=mode == 'resume')
    if 'checkpoint_path' in config:
        config['checkpoint_path'] = None
    config.setdefault('dataset', {})['root'] = str(dataset)
    policy = config.get('policy')
    if not isinstance(policy, dict):
        raise DataError('TRAIN_CONFIG_INVALID', 'policy', 'Policy configuration required')
    policy.setdefault('push_to_hub', False)
    if 'pretrained_path' in policy:
        policy['pretrained_path'] = None
    catalog = getattr(plan, 'catalogs', {}).get('dataset') or load_catalog(dataset)
    record = None
    folder = None
    if mode == 'finetune':
        folder = policy_model_path(plan.resolved_inputs['policy']['path'])
        policy['pretrained_path'] = str(folder)
        if folder.name == 'pretrained_model' and (folder.parent/'workbench-checkpoint.json').is_file():
            record = checkpoint_record(folder.parent)
    validate_config(config,dataset=dataset,output=plan.output_path,mode=mode)
    path=Path(plan.resolved_inputs['training_config']['path'])
    module={'smolvla':'robot_learning_workbench.learning.smol_compat','simvla':'lerobot_policy_simvla.train'}.get(config['policy']['type'],'lerobot.scripts.lerobot_train')
    args=[sys.executable,'-B','-m',module,'--config_path='+str(path)]
    if mode=='resume':
        if 'checkpoint' not in plan.resolved_inputs:raise DataError('RESUME_INCOMPATIBLE','checkpoint','Explicit closed local checkpoint required')
        root=Path(plan.resolved_inputs['checkpoint']['path']);record=checkpoint_record(root, resume=checks is not None)
        folder = root/'pretrained_model'
        config['policy']['pretrained_path'] = record['config']['policy'].get('pretrained_path')
        if record['dataset_identity']!=vars(catalog.identity):raise DataError('RESUME_INCOMPATIBLE','dataset','Dataset identity differs from checkpoint')
        if config['policy']['type']=='smolvla':
            from .smol_compat import PATCH_ID
            if record.get('loss_patch') != PATCH_ID:raise DataError('RESUME_INCOMPATIBLE','loss_patch','SmolVLA loss implementation differs or missing')
        if not _resume_config_matches(record['config'],config,resolved=record.get('resolved_config'),checkpoint=root):raise DataError('RESUME_INCOMPATIBLE','config','Only cumulative steps/new output/resume and official defaults may change')
        if config['steps']<=record['step']:raise DataError('RESUME_INCOMPATIBLE','steps',f"New cumulative step target required · 현재 {record['step']}, 목표 {config['steps']}. 추가할 스텝을 현재 값에 더해 입력하세요.")
        args[-1]='--config_path='+str(root/'pretrained_model/train_config.json')
        args+=['--resume=true','--output_dir='+str(plan.output_path),'--steps='+str(config['steps'])]
    if prepared is not None:
        prepared.update(catalog=catalog, record=record)
        if mode == 'resume':
            prepared['weights'] = (folder/'model.safetensors').stat()
    rows = _training_checks(config, catalog, mode, record, processor_folder=folder)
    if checks is not None:
        checks.extend(rows)
    return args,config


def training_preflight(plan):
    """Read-only Studio preparation. The worker rechecks identities before freezing inputs."""
    from .policy import check_device

    checks = []
    try:
        _, config = training_command(plan, checks=checks)
        policy = config['policy']
        device = policy.get('device')
        actual = check_device(device, policy, training=True) if device else None
        checks.append(dict(name='학습 기기', expected=str(device or '자동'), actual=str(actual or '자동 선택'),
                           fix='' if actual else '실행 시 첫 배치의 기기를 확인하세요.',
                           status='pass' if actual else 'warning'))
    except DataError as error:
        field = error.issues[0]['field']
        fix = ('같은 데이터와 저장 상태를 선택하세요. 데이터가 늘었다면 Fine-tune을 사용하세요.'
               if error.code == 'RESUME_INCOMPATIBLE' else 'Recipe 입력과 학습 JSON, 모델 구성을 대조하세요.')
        raise DataError(error.code, field, f"학습 입력 불일치 · {error.issues[0]['reason']} · {fix}") from error
    except (ValueError, RuntimeError, KeyError, TypeError, OSError) as error:
        raise DataError('TRAIN_CONFIG_INVALID', 'training_config',
                        f'학습 설정 확인 실패 · {error} · 입력 데이터와 정책의 시간 설정 및 기기를 확인하세요.') from error
    return dict(status='warning' if any(row['status']=='warning' for row in checks) else 'pass', checks=checks)


def freeze_inputs(plan, args, config, *, record=None, copied=None, weights=None):
    """Own only the files read by the official resume command."""
    if plan.effective_settings['execution']['mode']=='resume':
        import tempfile
        import shutil
        from ..results import _move
        from .policy import resume_files

        source = Path(plan.resolved_inputs['checkpoint']['path']).resolve()
        current = read_json(source/'workbench-checkpoint.json')
        if record is not None and current != record:
            raise DataError('INPUT_CHANGED', 'checkpoint', 'Selected checkpoint changed before resume')
        root = output_auxiliary_path(plan.output_path, '.resume-input')
        with tempfile.TemporaryDirectory(dir=root.parent, prefix='.resume-') as tmp:
            stage = Path(tmp)/'input'
            names = sorted(resume_files(source, current))
            for name in names:
                target = stage/name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source/name, target)
            if config.get('dataset'):
                path = stage/'pretrained_model/train_config.json'
                saved = read_json(path)
                if saved['dataset']['root'] != config['dataset']['root']:
                    saved['dataset']['root'] = config['dataset']['root']
                    atomic_json(path, saved)
            if weights is not None:
                actual = (source/'pretrained_model/model.safetensors').stat()
                if not os.path.samestat(weights, actual) or weights.st_size != actual.st_size:
                    raise DataError('INPUT_CHANGED', 'checkpoint', 'Selected weights replaced during resume')
            if read_json(source/'workbench-checkpoint.json') != current:
                raise DataError('INPUT_CHANGED', 'checkpoint', 'Selected checkpoint changed during resume')
            _move(stage, root)
            if copied is not None:
                copied.extend(names)
        path = root/'pretrained_model/train_config.json'
    else:
        path=output_auxiliary_path(plan.output_path, '.official-config.json')
        atomic_json(path, config, exclusive=True)
    return ['--config_path='+str(path) if arg.startswith('--config_path=') else arg for arg in args]


def stop_child(process) -> int:
    if process.poll() is not None:return process.wait()
    os.killpg(process.pid,signal.SIGTERM)
    try:return process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid,signal.SIGKILL);return process.wait()


_STEP_SCALES = {suffix: 1000 ** power for power, suffix in enumerate('KMBTQ', 1)}
_STEP_ENTRY = re.compile(r'\bstep:(\d[\d,]*(?:(?:\.\d+)?[KMBTQ])?)[ \t]+([^\n]*?\b(?:loss|grdn):[^\n]*)', re.I)
_LOSS = re.compile(r'\bloss:(\S+)', re.I)
_NONFINITE = re.compile(r'\b(?:loss|grdn):[+-]?(?:nan|inf(?:inity)?)\b', re.I)


def _cadence_steps(entries,log_freq,initial_step):
    if type(log_freq) is not int or log_freq<=0 or type(initial_step) is not int or initial_step<0:
        return []
    first=(initial_step//log_freq+1)*log_freq
    steps=[first+index*log_freq for index in range(len(entries))]
    for (label,_),step in zip(entries,steps):
        scale=_STEP_SCALES.get(label[-1].upper())
        if scale:
            number=label[:-1].replace(',','')
            precision=len(number.partition('.')[2])
            matches=scale<=step<1000*scale and float(number)==round(step/scale,precision)
        else:
            matches=label.replace(',','')==str(step)
        if not matches:return []
    return steps


def _displayed_step(label,*,conservative=False):
    scale=_STEP_SCALES.get(label[-1].upper())
    if scale is None:return int(label.replace(',',''))
    number=label[:-1].replace(',','')
    step=Decimal(number)*scale
    if conservative:
        precision=len(number.partition('.')[2])
        half_label_unit=Decimal(scale).scaleb(-precision)/2
        return max(scale,math.ceil(step-half_label_unit))
    return int(step)


def loss_log_entries(text: str) -> list[tuple[str, str]]:
    return _STEP_ENTRY.findall(text)


def metrics_from_entries(entries, *, log_freq=None, initial_step=0) -> list[dict]:
    steps = _cadence_steps(entries,log_freq,initial_step)
    metrics = []
    for index, (label, fields) in enumerate(entries):
        match=_LOSS.search(fields)
        if not match:continue
        try:
            loss = float(match[1])
            if not math.isfinite(loss):
                continue
            if steps:
                metrics.append({'step': steps[index], 'loss': loss})
            else:
                point={'step':_displayed_step(label),'loss':loss}
                if label[-1].upper() in _STEP_SCALES:point['approximate']=True
                metrics.append(point)
        except (ValueError, OverflowError):
            continue
    return metrics


def read_training_metrics(output: Path, *, text: str | None = None, entries=None) -> list[dict]:
    if entries is None:
        if text is None:
            # The final result already contains the exact (including resumed)
            # step numbers. The worker log and its frozen inputs are temporary.
            result = output / 'training-result.json'
            if result.is_file():
                report = read_json(result)
                rows = report.get('metrics') if isinstance(report, dict) else None
                if not isinstance(rows, list):
                    return []
                return [row for row in rows if isinstance(row, dict)
                        and type(row.get('step')) is int and row['step'] >= 0
                        and type(row.get('loss')) in (float, int) and math.isfinite(row['loss'])]
            if (output / 'execution.log').is_file():
                return []  # No published metrics. Never borrow a previous job's curve.
            log = output_auxiliary_path(output, '.official.log')
            text = log.read_text(errors='replace')
        entries = loss_log_entries(text)
    try:
        config = read_json(output_auxiliary_path(output, '.training-intent.json'))['config']
        log_freq = config['log_freq']
        initial_step = 0
        if config.get('resume'):
            state = output_auxiliary_path(output, '.resume-input') / 'training_state/training_step.json'
            initial_step = read_json(state)['step']
    except (ValueError, TypeError, KeyError, AttributeError):
        return metrics_from_entries(entries)
    return metrics_from_entries(entries, log_freq=log_freq, initial_step=initial_step)


def nonfinite_step(text: str,*,log_freq=None,initial_step=0,conservative=False) -> int|None:
    entries=_STEP_ENTRY.findall(text)
    steps=_cadence_steps(entries,log_freq,initial_step)
    bad=[steps[index] if steps else _displayed_step(label,conservative=conservative)
         for index,(label,fields) in enumerate(entries) if _NONFINITE.search(fields)]
    return min(bad,default=None)


def _device_check_marker(requested):
    return f'[Workbench] 첫 배치 학습 장치 확인 ({requested})'


def train(plan,*,events,commands):
    from ..run import StageResult
    prepared = {}
    args,config=training_command(plan, prepared=prepared)
    from .policy import check_device
    requested = config['policy'].get('device')
    if requested:
        check_device(requested, config['policy'], training=True)
    if plan.output_path.exists():raise DataError('OUTPUT_EXISTS','output','New training output required')
    dataset = prepared['catalog']
    parent_record = prepared['record']
    parent = plan.resolved_inputs.get('checkpoint') or plan.resolved_inputs.get('policy') or {}
    lineage = training_lineage(dataset, parent=parent.get('path'), resume=config.get('resume'),
                               parent_record=parent_record)
    copied = []
    args = freeze_inputs(plan, args, config, record=parent_record, copied=copied, weights=prepared.get('weights'))
    # Validate through official parser before starting any optimization process.
    config_path=Path(next(a.split('=',1)[1] for a in args if a.startswith('--config_path=')))
    effective=read_json(config_path)
    if config.get('resume'):effective.update(resume=True,steps=config['steps'],output_dir=config['output_dir'])
    resolved=_training_config(effective,config_path=config_path,features=True)
    if resolved!=_resolved_request(config,config_path=config_path,features=True):raise DataError('TRAIN_CONFIG_INVALID','config','Frozen checkpoint and requested training semantics differ')
    log=output_auxiliary_path(plan.output_path, '.official.log');intent=output_auxiliary_path(plan.output_path, '.training-intent.json')
    if requested and args[2:3] == ['-m']:
        args[3:3] = ['robot_learning_workbench.learning.train', requested]
    # A child can create checkpoints before exiting. Wait for the first-batch
    # check in this run's exclusive log before sealing even an interim checkpoint.
    marker = _device_check_marker(requested)
    device_ready = not requested
    atomic_json(intent,{'argv':args,'config':config,'resolved_config':resolved,'dataset':dict(plan.resolved_inputs['dataset']),'resume_files':copied},exclusive=True)
    env=os.environ.copy();env.update(HF_HUB_OFFLINE='1',HF_DATASETS_OFFLINE='1',TRANSFORMERS_OFFLINE='1',WANDB_MODE='disabled',TOKENIZERS_PARALLELISM='false')
    if config['policy'].get('device')=='cpu':env['ACCELERATE_USE_CPU']='true'
    cancelled=False;offset=0;pending=b'';nonfinite=False;checkpoints=[];peak_rss_kib=0;started=time.perf_counter()
    folders=plan.output_path/'checkpoints';last=folders/'last'
    initial_step=0
    if config.get('resume'):
        initial_step=read_json(config_path.parents[1]/'training_state/training_step.json')['step']

    def completed_checkpoint():
        return last.resolve() if last.is_symlink() else None

    def publish_checkpoint(folder):
        record = seal_checkpoint(folder, dataset=dataset, config=config,
                                 resolved_config=resolved, lineage=lineage, parent_record=parent_record)
        checkpoints.append({'path': str(folder.relative_to(plan.output_path)), 'step': record['step'], 'checkpoint_id': record['checkpoint_id']})

    def seal_finished(cutoff,maximum=None):
        if cutoff is None or not device_ready:return
        for folder in sorted(folders.glob('[0-9]*')):
            if folder.name>cutoff.name or (maximum is not None and int(folder.name)>maximum) or (folder/'workbench-checkpoint.json').exists():continue
            publish_checkpoint(folder)
    with log.open('xb',buffering=0) as stream:
        process=subprocess.Popen(args,stdout=stream,stderr=subprocess.STDOUT,env=env,start_new_session=True)
        try:
            while process.poll() is None:
                for command in commands():
                    if command['kind']=='cancel':
                        cancelled=True
                        events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':'completed'}})
                if cancelled:break
                # The official Trainer logs before publishing its last checkpoint.
                cutoff=completed_checkpoint()
                with log.open('rb') as reader:
                    reader.seek(offset)
                    complete,_,pending=(pending+reader.read()).rpartition(b'\n')
                    offset=reader.tell()
                chunk=complete.decode(errors='replace')
                if chunk:
                    device_ready = device_ready or any(line.startswith(marker) for line in chunk.splitlines())
                    if _NONFINITE.search(chunk):
                        nonfinite=True
                        break
                    events({'kind':'log','payload':{'level':'info','message':chunk[-16000:]}})
                if not pending:seal_finished(cutoff)
                try:
                    match=re.search(r'VmHWM:\s+(\d+)',Path(f'/proc/{process.pid}/status').read_text())
                    if match:peak_rss_kib=max(peak_rss_kib,int(match[1]))
                except FileNotFoundError:pass
                time.sleep(.1)
            code=stop_child(process) if cancelled or nonfinite else process.wait()
        finally:
            if process.poll() is None:
                stop_child(process)
    text=log.read_text(errors='replace')
    device_ready = device_ready or any(line.startswith(marker) for line in text.splitlines())
    metrics=read_training_metrics(plan.output_path,text=text)
    nonfinite=nonfinite or bool(_NONFINITE.search(text))
    if nonfinite:
        bad=nonfinite_step(text,log_freq=resolved['log_freq'],initial_step=initial_step,conservative=True)
        if bad is not None:seal_finished(completed_checkpoint(),maximum=bad-1)
        if plan.output_path.exists():
            write_experiment_manifest(plan, dataset=dataset, training_config=resolved, checkpoints=checkpoints, lineage=lineage)
        raise DataError('TRAIN_NONFINITE','loss','Nonfinite official metric; previously sealed finite checkpoints preserved',effect='unknown')
    if not device_ready and not cancelled and not code:
        raise DataError('TRAIN_DEVICE_UNVERIFIED', 'policy.device', f'첫 배치 장치 검사를 확인할 수 없습니다 · {log}')
    # Editable source config is for the next run; this child used frozen bytes.
    dataset = load_catalog(dataset.root, expected=dataset.identity)
    finished = sorted(folders.glob('[0-9]*')) if device_ready else ()
    for folder in finished:
        if folder.is_dir():
            if (folder/'workbench-checkpoint.json').exists():continue
            try:publish_checkpoint(folder)
            except (OSError,ValueError):
                if code==0 and not cancelled:raise
                continue
    if plan.output_path.exists():
        write_experiment_manifest(plan, dataset=dataset, training_config=resolved, checkpoints=checkpoints, lineage=lineage)
    if not cancelled and code:raise DataError('TRAIN_PROCESS_FAILED','official_trainer',f'Exit {code}; see {log}',effect='unknown')
    if not cancelled and (not checkpoints or checkpoints[-1]['step']!=config['steps']):raise DataError('CHECKPOINT_INCOMPLETE','training','Final closed checkpoint missing')
    if plan.output_path.exists():
        atomic_json(plan.output_path/'training-result.json', {
            'cancelled': cancelled, 'exit_code': code, 'metrics': metrics, 'checkpoints': checkpoints, 'argv': args,
            'elapsed_s': time.perf_counter() - started, 'child_peak_rss_mib': peak_rss_kib / 1024,
            'first_batch_device_verified': device_ready if requested else None,
        })
    return StageResult('cancelled' if cancelled else 'completed',tuple(str(plan.output_path/c['path']) for c in checkpoints),0,{'metrics':metrics,'checkpoints':checkpoints,'official_exit_code':code})


def _checked_launcher():
    """Check Accelerate and the first prepared batch inside the real Trainer child."""
    import runpy
    import torch
    from contextlib import ExitStack
    from accelerate import Accelerator
    from unittest.mock import patch
    from .policy import device_report

    requested, module = sys.argv[1:3]
    sys.argv = [module, *sys.argv[3:]]
    target = torch.device(requested)
    if target.type == 'cuda':
        target = torch.device('cuda', target.index or 0)
        torch.cuda.set_device(target)
    prepare = Accelerator.prepare
    verified = False

    def checked(accelerator, *objects, **kwargs):
        if accelerator.device != target:
            raise ValueError(f'Accelerate 장치 충돌 · 요청 {target} · 실제 {accelerator.device}')
        prepared = prepare(accelerator, *objects, **kwargs)
        if not verified and objects and isinstance(objects[0], torch.nn.Module):
            model = prepared[0] if isinstance(prepared, tuple) else prepared
            forward = model.forward

            def first_forward(batch, *args, **kwargs):
                nonlocal verified
                details = device_report(requested, model, batch)
                restore.close()
                verified = True
                print(f'\n{_device_check_marker(requested)} · Accelerate {accelerator.device} · {details}', flush=True)
                return forward(batch, *args, **kwargs)

            # LeRobot 0.4.1 calls policy.forward(batch) directly. SimVLA's
            # policy(piece, scalar_metrics=False) enters the same prepared method.
            restore.enter_context(patch.object(model, 'forward', first_forward))
        return prepared

    with ExitStack() as restore, patch.object(Accelerator, 'prepare', checked):
        runpy.run_module(module, run_name='__main__')
    if not verified:
        raise ValueError('첫 배치 장치 검사가 실행되지 않았습니다')


if __name__ == '__main__':
    _checked_launcher()
