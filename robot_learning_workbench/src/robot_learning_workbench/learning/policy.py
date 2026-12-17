"""Official local checkpoint/processor loading and explicit model-radian output.

https://github.com/huggingface/lerobot/blob/v0.4.1/src/lerobot/policies/pretrained.py
"""
from pathlib import Path
import numpy as np
from ..data.native import DataError,DatasetIdentity,atomic_json,read_json,file_sha256,digest,load_catalog
from ..data.lerobot import control_contract,_pinned
from ..robot.calibration import JOINTS


def register_policy_type(name):
    if name == 'simvla':
        try:
            import lerobot_policy_simvla
        except ModuleNotFoundError as error:
            if error.name != 'lerobot_policy_simvla':
                raise
            raise DataError('POLICY_UNSUPPORTED','policy','Install lerobot_policy_simvla in the Workbench backend environment') from error

        return lerobot_policy_simvla.SimVLAConfig
    return None


def make_policy_config(name, *, variant=None):
    config = register_policy_type(name)
    if config:
        variant = variant or 'v1_small'
        cache = Path.home()/'.cache/lerobot-policy-simvla'
        backbone = cache/('siglip2' if variant=='v2' else 'smolvlm')
        tokenizer = cache/'bert'
        return config(variant=variant, inference_device="cuda",
                      backbone_path=str(backbone) if (backbone/'config.json').is_file() else '',
                      tokenizer_path=str(tokenizer) if variant=='v2' and (tokenizer/'tokenizer_config.json').is_file() else '')
    from lerobot.policies.factory import make_policy_config as official_config

    return official_config(name)


def fork_policy_bundle(bundle):
    from copy import copy, deepcopy

    policy, pre, post, record, contract = bundle
    fork = getattr(policy, 'fork_for_rollout', None)
    if fork:
        replica = fork()
    elif not getattr(policy, 'training', True) and type(policy).__module__ in (
            'lerobot.policies.act.modeling_act', 'lerobot.policies.smolvla.modeling_smolvla'):
        # These pinned official policies keep rollout state on the wrapper.
        replica = copy(policy)
        if hasattr(policy, 'temporal_ensembler'):
            replica.temporal_ensembler = copy(policy.temporal_ensembler)
        replica.reset()
    else:
        return deepcopy(bundle)
    return replica, deepcopy(pre), deepcopy(post), record, contract


def _training_config(config,*,config_path=None,validate=True,features=False,dataset_features=None):
    """Official0.4.1 config semantics, without constructing a Policy/Trainer.

    validate() consults argv for Resume. Scope that context to our owned input,
    restoring it even on errors. Historical sealing must not try to create or
    reject the already-existing run output: only validate against a temporary
    nonexistent output, then retain the declared output in the returned config.
    """
    from ..run import output_auxiliary_path
    _pinned()
    register_policy_type(config.get('policy', {}).get('type'))
    import sys,tempfile,json
    from draccus.utils import ParsingError
    from lerobot.policies import factory
    from lerobot.configs.train import TrainPipelineConfig
    with tempfile.TemporaryDirectory(prefix='workbench-train-config-')as directory:
        path=Path(directory)/'train_config.json';path.write_text(json.dumps(config,allow_nan=False))
        try:
            parsed=TrainPipelineConfig.from_pretrained(path,local_files_only=True)
        except ParsingError as error:
            # Keep the actual policy constraint (e.g. chunk_size) nested by draccus.
            reason = error
            while isinstance(reason, ParsingError) and reason.__cause__ is not None:
                reason = reason.__cause__
            raise DataError('TRAIN_CONFIG_INVALID', 'training_config',
                            f'공식 학습 설정 해석 실패 · {reason}') from error
        if validate:
            context=Path(config_path)if config_path else output_auxiliary_path(str(config['output_dir']), '.resume-input')/'pretrained_model/train_config.json'
            previous=sys.argv;output=parsed.output_dir
            try:
                sys.argv=['lerobot_train','--config_path='+str(context)]
                parsed.output_dir=Path(directory)/'output'
                parsed.validate()
            finally:sys.argv=previous;parsed.output_dir=output
        if features or dataset_features is not None:
            from lerobot.datasets.utils import dataset_to_policy_features
            from lerobot.configs.types import FeatureType
            available = dataset_features
            if available is None:
                available = dataset_to_policy_features(read_json(Path(parsed.dataset.root)/'meta/info.json')['features'])
            if not parsed.policy.output_features:parsed.policy.output_features={k:v for k,v in available.items()if v.type is FeatureType.ACTION}
            if not parsed.policy.input_features:parsed.policy.input_features={k:v for k,v in available.items()if k not in parsed.policy.output_features}
            try:
                parsed.policy.validate_features()
            except ValueError as error:
                raise DataError('TRAIN_CONFIG_INVALID', 'policy.input_features',
                                f"{parsed.policy.type} 입력 조건을 확인하세요 · {error}") from error
        return parsed.to_dict()


def _resolved_request(config,*,config_path=None,features=False):
    """Normalize requested presets, then apply only official Resume relocation."""
    if not config.get('resume'):return _training_config(config,features=features)
    import copy
    scratch=copy.deepcopy(config);scratch.update(resume=False,checkpoint_path=None)
    normalized=_training_config(scratch)
    normalized['resume']=True
    return _training_config(normalized,config_path=config_path,features=features)


def _resume_config_matches(old,new,*,resolved=None,checkpoint=None):
    """Allow only official defaults plus cumulative steps/output/resume changes."""
    import copy
    left=copy.deepcopy(old);right=copy.deepcopy(new)
    # A UI may load either the original request or the previous resolved JSON.
    # Only the previously bound path is equivalent; arbitrary new weights fail.
    previous=(resolved or{}).get('policy',{}).get('pretrained_path')
    relocations={str(path)for path in (previous,Path(checkpoint)/'pretrained_model'if checkpoint else None)if path is not None}
    if right.get('policy',{}).get('pretrained_path')in relocations:
        right['policy']['pretrained_path']=left.get('policy',{}).get('pretrained_path')
    # Compare parser defaults, not literal key presence. Validate the scratch
    # projection of each request so null presets become official defaults.
    for doc in (left,right):doc.update(output_dir='unused',resume=False,checkpoint_path=None,steps=1)
    canonical=_training_config(left,features=True)
    requested=_training_config(right,validate=False)
    for key in ('optimizer','scheduler'):
        if right.get(key)is not None and requested[key]!=canonical[key]:return False
    return canonical==_training_config(right,features=True)


def reset_inference(policy, pre, post):
    """Clear queued actions and any stateful processor steps at a rollout boundary."""
    policy.reset()
    for processor in (pre, post):
        reset = getattr(processor, 'reset', None)
        if callable(reset):
            reset()


def action_queue_depth(policy: object) -> int | None:
    """Known official ACT/SmolVLA/Diffusion queues; unknown is not empty."""
    queue=getattr(policy,'_action_queue',None)
    if queue is None:queue=getattr(policy,'_queues',{}).get('action')
    return len(queue) if queue is not None else None


class ActionRejected(ValueError):
    def __init__(self,message,diagnostics):
        super().__init__(message);self.diagnostics=diagnostics


def action_diagnostics(action,*,applied_dtype=None):
    value=np.asarray(action)
    original=[float(x) if np.isfinite(x) else str(x) for x in value.reshape(-1)] if value.dtype.kind in 'fiu' else repr(action)
    return dict(original_action=original,original_shape=list(value.shape),original_dtype=str(value.dtype),
                applied_dtype=str(np.dtype(applied_dtype)) if applied_dtype is not None else None,
                joint_order=list(JOINTS),units='model_rad',command_applied=False,violations=[])


def preflight_action(action,*,limits,applied_dtype,diagnostics=None):
    """Position saturation inside exact limits; invalid Policy output still fails."""
    diagnostic=action_diagnostics(action,applied_dtype=applied_dtype)
    try:
        original=validate_action(action,joint_order=JOINTS,units='model_rad')
        from ..robot.control import checked_target
        payload=checked_target(original,limits=limits,applied_dtype=applied_dtype,diagnostics=diagnostic)
        if diagnostics is not None:diagnostics.update(diagnostic)
        return payload
    except ValueError as error:raise ActionRejected('POLICY_ACTION_UNSAFE: '+str(error),diagnostic) from error


def observation_batch(joints,cameras,*,joint_order,task=None):
    """Official Dataset-equivalent live RGB [0,1] BCHW and pre-step state."""
    import torch
    q=validate_action(joints,joint_order=joint_order,units='model_rad')
    if q.shape!=(6,) or set(cameras)!= {'side','wrist'}:raise ValueError('One measured state and Side/Wrist RGB required')
    batch={'observation.state':torch.from_numpy(q.astype(np.float32)[None])}
    for name,rgb in cameras.items():
        image=np.asarray(rgb)
        if image.shape!=(480,640,3) or image.dtype!=np.uint8:raise ValueError('Live camera requires finite RGB uint8 640x480')
        batch['observation.images.'+name]=torch.from_numpy(image.copy()).permute(2,0,1).unsqueeze(0).float()/255
    if task is not None:
        if not isinstance(task,str) or not task.strip():raise ValueError('Explicit task instruction required')
        batch['task']=[task]
    return batch


def validate_action(action,*,joint_order,units,limits=None):
    if tuple(joint_order)!=JOINTS or units!='model_rad':raise ValueError('Policy output must be absolute SO101 model radians in declared joint order')
    value=np.asarray(action)
    if value.shape[-1:]!=(6,) or value.dtype.kind not in 'fiu' or not np.isfinite(value).all():raise ValueError('Finite six-joint Policy output required')
    if limits is not None:
        bounds=np.asarray(limits)
        if bounds.shape!=(6,2) or not np.isfinite(bounds).all() or np.any(bounds[:,0]>bounds[:,1]):raise ValueError('Finite model limits required')
        from ..robot.control import checked_target
        shape=value.shape;rows=value.reshape(-1,6);dtype=value.dtype if value.dtype.kind=='f' else np.float64
        return np.stack([checked_target(row,limits=bounds,applied_dtype=dtype) for row in rows]).reshape(shape)
    return value.copy()


def checkpoint_record(path: Path|str,*,expected: str|None=None) -> dict:
    root=Path(path).resolve();root=root.parent if root.name=='pretrained_model' else root
    record=read_json(root/'workbench-checkpoint.json')
    if record.get('schema_version')!=1 or record.get('complete') is not True:raise DataError('CHECKPOINT_INCOMPLETE','checkpoint','Closed checkpoint record required')
    if expected is not None and digest(record)!=expected:raise DataError('INPUT_CHANGED','checkpoint','Checkpoint identity differs')
    required={'pretrained_model/model.safetensors','pretrained_model/config.json','pretrained_model/train_config.json','pretrained_model/policy_preprocessor.json','pretrained_model/policy_postprocessor.json','training_state/training_step.json','training_state/optimizer_state.safetensors','training_state/optimizer_param_groups.json','training_state/rng_state.safetensors'}
    if not required<=record.get('files',{}).keys():raise DataError('CHECKPOINT_INCOMPLETE','checkpoint','Essential official files missing from identity')
    for name,sha in record['files'].items():
        p=root/name
        if not p.resolve().is_relative_to(root) or not p.is_file() or file_sha256(p)!=sha:raise DataError('CHECKPOINT_INTEGRITY_MISMATCH',name,'Saved checkpoint bytes changed/missing')
    step=read_json(root/'training_state/training_step.json')['step']
    if type(step)is not int or step<=0 or type(record.get('step'))is not int or step!=record['step']:raise DataError('CHECKPOINT_INTEGRITY_MISMATCH','step','Sealed record and official training step differ')
    return record


def _policy_coordinates_match(contract):
    # Older Workbench contracts already expressed both tensors in Sim model radians.
    return contract.get('coordinate_space', 'sim_model_rad') == 'sim_model_rad'


def training_control_evidence(contract, *, inherited, parent=None):
    """Preserve gaps across fine-tune and resume. This never grants motion approval."""
    from ..data.control_contract import contract_differences

    reasons = [] if contract else ['dataset_contract']
    if contract and not _policy_coordinates_match(contract):
        reasons.append('coordinate_space')
    previous = (parent or {}).get('control_contract')
    if inherited:
        if not parent or real_control_blockers(parent):
            reasons.append('parent_contract')
        elif contract:
            if not _policy_coordinates_match(previous):
                reasons.append('parent.coordinate_space')
            reasons.extend('parent.' + name for name in contract_differences(contract, previous)
                           if name != 'coordinate_space')
    return dict(verified=not reasons, reasons=reasons,
                parent_contract_sha256=digest(previous) if previous else None,
                parent_calibration_sha256=(previous or {}).get('calibration_sha256'))


def verified_parent_record(path, lineage):
    """Reuse the exact seal already verified when collecting the training lineage."""
    if not lineage.get('input_checkpoint_sha256'):
        return None
    folder = Path(path).resolve()
    root = folder.parent if folder.name == 'pretrained_model' else folder
    record = read_json(root/'workbench-checkpoint.json')
    if digest(record) != lineage['input_checkpoint_sha256']:
        raise DataError('INPUT_CHANGED', 'checkpoint', 'Input checkpoint changed after lineage verification')
    return record


def training_datasets(record):
    """Pinned validation dependencies stay local to the checkpoint, outside public manifests."""
    history = list(record.get('ancestor_datasets', ()))
    if record.get('dataset_path') and record.get('dataset_identity'):
        history.append({key: record[key] for key in ('dataset_path','dataset_identity')})
    return history


def dataset_history_known(record):
    if 'dataset_history_complete' in record:
        return record['dataset_history_complete'] is True
    config = record.get('config') or {}
    return bool(record.get('dataset_path') and record.get('dataset_identity')
                and not (config.get('resume') or (config.get('policy') or {}).get('pretrained_path')
                         or (record.get('training_lineage') or {}).get('input_checkpoint_sha256')))


def seal_checkpoint(path: Path|str,*,dataset,config: dict,recipe_sha256: str,expected_dataset: dict|None=None,resolved_config: dict|None=None,lineage=None,parent_record=None) -> dict:
    """Called only after official child closes; never append to source checkpoints."""
    root=Path(path);policy=root/'pretrained_model';state=root/'training_state'
    required=[policy/'model.safetensors',policy/'config.json',policy/'train_config.json',policy/'policy_preprocessor.json',policy/'policy_postprocessor.json',state/'training_step.json',state/'optimizer_state.safetensors',state/'optimizer_param_groups.json',state/'rng_state.safetensors']
    if config.get('scheduler') is not None:required.append(state/'scheduler_state.json')
    if any(not p.is_file() for p in required):raise DataError('CHECKPOINT_INCOMPLETE','checkpoint','Official Policy/processor/optimizer/RNG/state files incomplete')
    from safetensors import safe_open
    import torch
    for p in root.rglob('*.safetensors'):
        try:
            with safe_open(p,framework='pt',device='cpu') as tensors:
                if any(not torch.isfinite(tensors.get_tensor(key)).all() for key in tensors.keys()):raise ValueError('Nonfinite checkpoint tensors')
        except Exception as error:raise DataError('CHECKPOINT_INCOMPLETE',str(p),'Invalid/nonfinite official tensor file') from error
    step=read_json(state/'training_step.json')['step']
    if type(step)is not int or not 0<step<=config['steps']:raise DataError('CHECKPOINT_INCOMPLETE','step','Positive saved step within the requested cumulative target required')
    saved=read_json(policy/'train_config.json')
    resolved=_resolved_request(config)if resolved_config is None else resolved_config
    if resolved_config is not None and _resolved_request(config,features=True)!=resolved_config:
        raise DataError('CHECKPOINT_INCOMPLETE','config','Resolved configuration changes the declared training semantics')
    if resolved.get('scheduler')is not None and not(state/'scheduler_state.json').is_file():raise DataError('CHECKPOINT_INCOMPLETE','scheduler','Official scheduler state missing')
    actual=_training_config(saved,validate=False)
    # Do not validate the saved optimizer again: the preset would overwrite
    # tampered values and hide a real training-semantics mismatch.
    expected_features=_training_config(resolved,validate=False,features=True)
    legacy=_training_config(config,validate=False)
    accepted=(resolved,)
    if resolved_config is None:
        accepted+=(expected_features,)
        # Historical partial configs may omit display/default feature fields,
        # but an unresolved/null optimizer cannot stand in for the preset.
        if all(legacy[key]==resolved[key]for key in ('optimizer','scheduler')):accepted+=(legacy,)
    if actual not in accepted:raise DataError('CHECKPOINT_INCOMPLETE','config','Official saved configuration differs from resolved training request')
    for key in ('optimizer','scheduler'):
        if config.get(key)is not None and legacy[key]!=actual[key]:raise DataError('CHECKPOINT_INCOMPLETE',key,'Explicit optimizer/scheduler differs from saved configuration')
    files={p.relative_to(root).as_posix():file_sha256(p) for p in root.rglob('*') if p.is_file() and not p.is_symlink() and p.name!='workbench-checkpoint.json'}
    catalog=load_catalog(dataset,expected=DatasetIdentity(**expected_dataset) if expected_dataset else None)
    if Path(resolved['dataset']['root']).resolve()!=catalog.root:raise DataError('CHECKPOINT_INCOMPLETE','dataset','Resolved training Dataset and checkpoint identity differ')
    record={'schema_version':1,'complete':True,'step':step,'files':files,'dataset_identity':vars(catalog.identity),'dataset_path':str(catalog.root),'control_contract':control_contract(catalog),'config':config,'resolved_config':resolved,'recipe_sha256':recipe_sha256}
    if lineage is None:
        from .experiment import training_lineage

        # For direct sealing a resumed config can still name an earlier
        # fine-tune base, not the checkpoint that supplied optimizer state.
        parent = None if config.get('resume') else config['policy'].get('pretrained_path')
        lineage = training_lineage(catalog, parent=parent, resume=config.get('resume'))
        parent_record = verified_parent_record(parent, lineage)
    record['training_lineage'] = lineage
    if parent_record and digest(parent_record) != lineage.get('input_checkpoint_sha256'):
        raise DataError('INPUT_CHANGED', 'checkpoint', 'Parent checkpoint differs from verified training lineage')
    inherited = bool(config.get('resume') or config['policy'].get('pretrained_path')
                     or lineage.get('input_checkpoint_sha256'))
    record['ancestor_datasets'] = [row for row in training_datasets(parent_record or {})
                                   if row['dataset_identity'] != record['dataset_identity']]
    record['dataset_history_complete'] = not inherited or dataset_history_known(parent_record or {})
    record['real_control_evidence'] = training_control_evidence(
        record['control_contract'], inherited=inherited, parent=parent_record)
    if config.get('policy',{}).get('type')=='smolvla':
        from .smol_compat import identity
        record['smol_compatibility']=identity()
    atomic_json(root/'workbench-checkpoint.json',record,exclusive=True);return record


def policy_catalog() -> list[dict]:
    """Installed official config registry, without importing optional model weights."""
    from dataclasses import fields
    import draccus
    from lerobot.configs.policies import PreTrainedConfig
    from lerobot.policies import factory  # noqa: F401  Registers the built-in configs.
    from importlib.util import find_spec
    if find_spec('lerobot_policy_simvla') is not None:
        register_policy_type('simvla')
    rows=[]
    for name in sorted(PreTrainedConfig.get_known_choices()):
        try:
            config=make_policy_config(name)
            rows.append({'type':name,'config':draccus.encode(config),
                         'fields':{f.name:str(f.type) for f in fields(config)},'error':None})
        except Exception as error:
            rows.append({'type':name,'config':None,'fields':{},'error':str(error)})
    return rows


def check_device(device, config, *, training=False):
    import os
    import torch
    requested = torch.device(device)
    if requested.type == 'cuda':
        if training and os.environ.get('ACCELERATE_USE_CPU', '').lower() in ('1','true','yes','on'):
            raise ValueError('GPU 학습 요청과 ACCELERATE_USE_CPU 충돌 · CPU 강제 설정을 해제하세요')
        if not torch.cuda.is_available() or (requested.index or 0) >= torch.cuda.device_count():
            raise ValueError(f'CUDA 장치 {device} 사용 불가 · GPU 번호와 드라이버를 확인하거나 CPU를 명시하세요')
        if config.get('precision') == 'bf16' or (training and os.getenv('ACCELERATE_MIXED_PRECISION') == 'bf16'):
            with torch.cuda.device(requested.index or 0):
                if not torch.cuda.is_bf16_supported():
                    raise ValueError(f'{device} BF16 미지원 · float32를 선택하세요')
    elif requested.type == 'mps' and not torch.backends.mps.is_available():
        raise ValueError('Requested MPS device is unavailable')
    return requested


def device_report(requested, model, batch):
    """Check actual policy tensors after preprocessing, independent of the renderer."""
    import torch
    expected = torch.device(requested)
    if expected.type == 'cuda' and expected.index is None:
        expected = torch.device('cuda', torch.cuda.current_device())
    devices = {p.device for p in model.parameters()}
    inputs = {value.device for key, value in batch.items()
              if key.startswith('observation.') and torch.is_tensor(value)}
    if devices != {expected} or inputs != {expected}:
        raise ValueError(f'정책 장치 불일치 · 요청 {expected} · 모델 {devices} · 입력 {inputs}')
    return dict(requested=str(requested), model=str(expected), inputs=str(expected),
                gpu=torch.cuda.get_device_name(expected) if expected.type == 'cuda' else None)


def load_policy(path: Path|str,*,expected: str|None=None,device: str|None=None):
    from ..recipe import policy_model_path
    _pinned();folder=policy_model_path(path);root=folder.parent if folder.name=='pretrained_model' and (folder.parent/'workbench-checkpoint.json').is_file() else folder
    if (root/'workbench-checkpoint.json').is_file():
        record=checkpoint_record(root,expected=expected);folder=root/'pretrained_model'
    else:
        required=['config.json','model.safetensors','policy_preprocessor.json','policy_postprocessor.json']
        if any(not (folder/name).is_file() for name in required):raise DataError('CHECKPOINT_INCOMPLETE','policy','Official local model/config/processors required')
        paths=folder.rglob('*') if read_json(folder/'config.json').get('type')=='simvla' else folder.iterdir()
        files={p.relative_to(folder).as_posix():file_sha256(p) for p in paths if p.is_file()}
        if expected is not None and digest(files)!=expected:raise DataError('INPUT_CHANGED','policy','Official artifact identity differs')
        record={'external_official':True,'control_contract':None,'files':files,'step':None}
    config=read_json(folder/'config.json')
    register_policy_type(config.get('type'))
    if config.get('type')=='smolvla' and not record.get('external_official'):
        from .smol_compat import matches_identity
        if not matches_identity(record.get('smol_compatibility')):raise DataError('POLICY_INCOMPATIBLE','smol_compatibility','Pinned loss patch identity differs or missing')
    from lerobot.configs.policies import PreTrainedConfig
    from lerobot.policies.factory import make_pre_post_processors,get_policy_class
    cfg=PreTrainedConfig.from_pretrained(folder,local_files_only=True)
    # Omitted in an existing file means the historical inference preference.
    device = str(check_device(device or config.get('inference_device', 'cpu'), config))
    cfg.device=device
    # Official config argument avoids redundant backbone downloads; all trained
    # parameters are then restored from the local model.safetensors.
    if config['type']=='smolvla':
        from .smol_compat import enable
        enable()
        cfg.load_vlm_weights=False
    if hasattr(cfg,'pretrained_backbone_weights'):cfg.pretrained_backbone_weights=None
    if config['type']=='simvla':
        from lerobot_policy_simvla.modeling_simvla import SimVLAPolicy
        policy=SimVLAPolicy.from_pretrained(folder,config=cfg,load_ema=True)
    else:
        policy=get_policy_class(config['type']).from_pretrained(folder,config=cfg,local_files_only=True)
    policy.to(device).eval();policy.reset()
    policy._workbench_device = device
    contract=record.get('control_contract')
    if contract:
        expected_features={'observation.state':(6,)}
        expected_features.update({'observation.images.'+name:(shape['shape'][2],shape['shape'][0],shape['shape'][1]) for name,shape in contract['cameras'].items()})
        if {k:tuple(v.shape) for k,v in policy.config.input_features.items()}!=expected_features or tuple(policy.config.output_features['action'].shape)!=(6,):raise DataError('POLICY_INCOMPATIBLE','features','Checkpoint model and recorded Dataset features differ')
    pre,post=make_pre_post_processors(policy_cfg=policy.config,pretrained_path=folder,preprocessor_overrides={'device_processor':{'device':device}})
    return policy,pre,post,record


def predict(policy,pre,post,batch: dict,*,timing=None):
    """Official inference without granting any robot command binding."""
    import torch
    with torch.inference_mode():
        if timing is None:
            inputs = pre(batch)
        else:
            with timing.measure('preprocessing'):
                inputs = pre(batch)
        requested = getattr(policy, '_workbench_device', None)
        if requested and not getattr(policy, '_workbench_devices', None):
            policy._workbench_devices = device_report(requested, policy, inputs)
        if timing is None:
            action=post(policy.select_action(inputs))
            result=action.detach().cpu().numpy()
        else:
            index = timing.benchmark.watch_cuda(getattr(getattr(policy, 'config', None), 'device', None))
            timing.benchmark.policy_devices = getattr(policy, '_workbench_devices', None)
            depth = action_queue_depth(policy)
            stage = 'action_selection_unknown' if depth is None else 'queued_action' if depth else 'model_forward'
            completed = torch.cuda.Event() if index is not None and stage == 'model_forward' else None
            with timing.measure(stage, synchronize=completed.synchronize if completed is not None else None):
                action = policy.select_action(inputs)
                if completed is not None:
                    completed.record(torch.cuda.current_stream(index))
            with timing.measure('postprocessing'):
                result = post(action).detach().cpu().numpy()
    if result.ndim!=2 or result.dtype.kind not in 'fiu' or not np.isfinite(result).all():raise ValueError('Finite batched official Policy output required')
    return result


def infer(policy,pre,post,batch: dict,*,contract: dict,limits=None,timing=None):
    if contract is None:raise ValueError('Explicit Policy control contract required')
    from ..data.recording import policy_joint_contract

    for name, expected in policy_joint_contract().items():
        if name != 'joint_order' and name in contract and contract[name] != expected:
            raise DataError('POLICY_INCOMPATIBLE', name, 'Expected pre-step state and absolute model-radian action for step t')
    expected = contract.get('cameras')
    if expected and set(expected) == {'side'}:
        wrist = 'observation.images.wrist'
        batch = {key: value for key, value in batch.items() if key != wrist}
    result=predict(policy,pre,post,batch,timing=timing)
    try:return validate_action(result,joint_order=contract['joint_order'],units='model_rad',limits=limits)
    except ValueError as error:raise ActionRejected(str(error),action_diagnostics(result)) from error


def inference_device(plan):
    """An explicit inference preference, independent of the training device."""
    execution = plan.effective_settings['execution']
    return execution.get('inference_device', plan.input_documents.get('policy_config', {}).get('inference_device', 'cpu'))


def _compare_control(contract, *, scene_identity, calibration_sha256, robot_model_sha256, simulation=False, execution_basis_sha256=None):
    """Use identical IO checks for the calibration preview and execution."""
    from ..data.recording import policy_joint_contract

    if contract is not None and not isinstance(contract, dict):
        raise DataError('POLICY_INCOMPATIBLE', 'policy_contract', 'Expected a policy control contract object')
    expected=dict(schema_version=1,scene_identity=scene_identity,calibration_sha256=calibration_sha256,robot_model_sha256=robot_model_sha256,
        pose_frame='robot_base',control_hz=30,policy_tensor_dtype='float32',
        cameras={n:dict(color='rgb',fps=30.,shape=[480,640,3]) for n in ('side','wrist')},
        **policy_joint_contract())
    if (simulation and contract
            and contract.get('cameras') == {'side': expected['cameras']['side']}):
        expected['cameras'] = {'side': expected['cameras']['side']}
    if contract and 'command_processing' in contract:expected['command_processing']={'position_target_policy':'saturation_inward_v1','training_target':'applied'}
    from ..data.control_contract import contract_differences
    if execution_basis_sha256:
        expected['execution_basis_sha256'] = execution_basis_sha256
    differing = [key for key in contract_differences(expected, contract, simulation=simulation)
                 if key != 'coordinate_space']
    for key in ('scene_identity', 'calibration_sha256', 'robot_model_sha256'):
        if expected[key] is None and (not simulation or key == 'robot_model_sha256') and key not in differing:
            differing.append(key)
    if contract and not _policy_coordinates_match(contract):
        differing.append('coordinate_space')
    return expected, differing


def real_control_blockers(record):
    """Report provenance gaps independently of model and Scene compatibility."""
    if record.get('external_official') or not record.get('control_contract'):
        return ['unverified_control_contract']
    # Older Workbench seals already carry the exact order, unit and timing.
    if 'real_control_evidence' in record:
        evidence = record['real_control_evidence']
        if not isinstance(evidence, dict) or evidence.get('verified') is not True or evidence.get('reasons'):
            return ['unverified_training_lineage']
    return []


def _policy_features_match(config, cameras):
    def shapes(group):
        features = config.get(group) if isinstance(config, dict) else getattr(config, group)
        return {key: tuple(value['shape'] if isinstance(value, dict) else value.shape)
                for key, value in (features or {}).items()}

    inputs = {'observation.state': (6,), **{'observation.images.'+name: (3,480,640) for name in cameras}}
    return shapes('input_features') == inputs and shapes('output_features') == {'action': (6,)}


def calibration_policy_review(workspace, *, scene_identity, calibration_sha256, robot_model_sha256, execution_basis_sha256=None):
    """Read closed local checkpoints, without inference, device access or execution approval."""
    rows = []
    policy_root = Path(workspace) / 'policy'
    for root in sorted(policy_root.glob('*/checkpoints/*')):
        if root.is_symlink() or not (root/'workbench-checkpoint.json').is_file():
            continue
        label = f'{root.parent.parent.name} / {root.name}'
        try:
            if not root.resolve().is_relative_to(policy_root.resolve()):
                raise ValueError('체크포인트 경로가 작업 공간 밖을 가리킵니다.')
            record = checkpoint_record(root)
            contract = record.get('control_contract')
            expected, differences = _compare_control(
                contract, scene_identity=scene_identity, calibration_sha256=calibration_sha256,
                robot_model_sha256=robot_model_sha256, execution_basis_sha256=execution_basis_sha256)
            differences.extend(real_control_blockers(record))
            config = read_json(root/'pretrained_model/config.json')
            if not _policy_features_match(config, expected['cameras']):
                differences.append('features')
            if any(config.get(key) for key in ('adapt_to_pi_aloha', 'use_delta_joint_actions_aloha')):
                differences.append('delta_action')
            processors = digest({key: value for key, value in record['files'].items()
                                 if key.startswith(('pretrained_model/policy_preprocessor',
                                                    'pretrained_model/policy_postprocessor'))})
            # A new Scene cannot prove identical camera extrinsics from image shape alone.
            uncertain = []
            if 'calibration_sha256' in differences or 'execution_basis_sha256' in differences:
                uncertain.append('부호·영점·Sim / Real 오차 보정')
            if 'scene_identity' in differences:
                uncertain.append('카메라 배치')
            status = '실물 보류 · ' + ', '.join(differences) if differences else '계약 일치 · 구동 승인 별도'
            unresolved = scene_identity is None and calibration_sha256 is None
            if unresolved:
                status = '대상 미확정 · Scene과 사용할 보정본을 선택하세요.'
            elif uncertain:
                status += ' · ' + ', '.join(uncertain) + ' 재검증 필요'
            io = '6축 rad · 명령 전 상태 → 절대 목표 · 30 Hz' if not set(differences).intersection(
                ('joint_order', 'action', 'observation', 'control_hz', 'features', 'delta_action', 'coordinate_space')
            ) else '관절·제어 계약 확인 필요'
            rows.append(dict(path=str(root), step=record['step'], contract=contract,
                             processor_sha256=processors, differences=differences,
                             real_status='unresolved' if unresolved else 'blocked' if differences else 'contract_match',
                             summary=f'{label} · {record["step"]:,} step · {io} · 처리기 {processors[:12]} · {status}'))
        except (ValueError, OSError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            rows.append(dict(path=str(root), step=None, contract=None, processor_sha256=None,
                             differences=['checkpoint_integrity'], real_status='blocked',
                             summary=f'{label} · 실물 보류 · {error}'))
    return rows


def policy_inputs(plan,urdf_sha256):
    """Offline/Sim can use a declaration. Live Real needs a matching sealed training contract."""
    from ..recipe import _plain

    from ..data.control_contract import execution_semantics
    policy,pre,post,record=load_policy(plan.resolved_inputs['policy']['path'],device=inference_device(plan))
    if (hasattr(policy.config,'tokenizer_max_length') or hasattr(policy.config,'vlm_model_name') or hasattr(policy.config,'tokenizer_assets_repo')) and not plan.effective_settings['execution'].get('task_instruction'):raise DataError('POLICY_INCOMPATIBLE','task_instruction','Language-conditioned Policy needs explicit instruction')
    declared = _plain(plan.input_documents.get('policy_contract'))
    saved = record.get('control_contract')
    if saved is not None and declared is not None and saved != declared:
        raise DataError('POLICY_INCOMPATIBLE', 'policy_contract', 'Declared and sealed Policy contracts differ')
    contract = saved if saved is not None else declared
    expected, differing = _compare_control(
        contract, scene_identity=_plain(plan.scene_identity), calibration_sha256=digest(_plain(plan.scene.calibration)),
        robot_model_sha256=urdf_sha256, simulation=plan.stage == 'simulation_evaluation',
        execution_basis_sha256=execution_semantics(plan))
    if plan.stage == 'real_evaluation' and plan.effective_settings['execution'].get('mode') not in ('offline', 'fake_all'):
        blockers = real_control_blockers(record)
        if blockers:
            raise DataError('POLICY_INCOMPATIBLE', 'policy', ', '.join(blockers) +
                            ' · 관절 순서, 단위와 명령 시점이 검증된 학습 기록이 필요합니다. 실물 적용을 보류합니다.')
    if differing:
        detail = ''
        if 'execution_basis_sha256' in differing:
            detail = ' · Follower 보정, P2 또는 카메라의 동등성 근거가 없습니다. 학습에 사용한 장치와 보정본을 확인하세요.'
        if 'scene_identity' in differing:
            detail += f" · 정책 Scene {(contract or {}).get('scene_identity')} · 선택 Scene {expected['scene_identity']} · Sim / Real 오차 보정과 카메라 동등성을 확인할 수 없습니다"
        raise DataError('POLICY_INCOMPATIBLE','policy','Policy/live input contracts differ in: '+', '.join(differing)+'. Select a matching Scene/Policy. Action units are never inferred.' + detail)
    if any(getattr(policy.config,k,False) for k in ('adapt_to_pi_aloha','use_delta_joint_actions_aloha')):raise DataError('POLICY_INCOMPATIBLE','policy.action','Absolute model-radian targets required; Aloha/delta remapping is incompatible')
    if not _policy_features_match(policy.config, expected['cameras']):
        raise DataError('POLICY_INCOMPATIBLE','features','Policy features differ from actual live inputs')
    return policy,pre,post,record,contract
