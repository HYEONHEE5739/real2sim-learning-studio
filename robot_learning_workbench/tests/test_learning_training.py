"""Learning training contracts and regressions."""

import copy
import json
import pytest
import sys
import torch
import yaml

from pathlib import Path
from robot_learning_workbench.data import native
from robot_learning_workbench.data.lerobot import control_contract
from robot_learning_workbench.data.native import load_catalog
from robot_learning_workbench.learning.policy import checkpoint_record, seal_checkpoint
from robot_learning_workbench.learning.train import freeze_inputs, training_command
from robot_learning_workbench.learning.validate import evaluate
from robot_learning_workbench.recipe import prepare_recipe, read_recipe
from robot_learning_workbench.ui.operations import execute
from checkpoint_fixture import official_checkpoint, official_datasets
from test_learning_policy import official, validation
from types import SimpleNamespace


def test_dataloader_inspector_checks_official_episode_padding(tmp_path):
    from robot_learning_workbench.learning.validate import inspect_dataloader

    from test_dataset_publication import video_source
    from robot_learning_workbench.data.lerobot import materialize

    source = video_source.__wrapped__(tmp_path)
    dataset = materialize(source, tmp_path / 'official', task='pick')
    sheet = tmp_path / 'samples.png'
    report = inspect_dataloader(dataset, chunk_size=4, contact_sheet=sheet)
    assert report['alignment']['mismatches'] == []
    assert any(row['action_is_pad'] == [False, True, True, True]
               for row in report['alignment']['pad_checks'])
    assert report['features']['loader']['action']['shape'][-2:] == [4, 6]
    assert sheet.read_bytes().startswith(b'\x89PNG')


# Checkpoint config resolution

@pytest.fixture
def training_data(tmp_path):
    from test_dataset_publication import lerobot_dataset_source as source, _three_frame_video
    from robot_learning_workbench.data.lerobot import materialize
    return materialize(source(tmp_path, media={'side': _three_frame_video(tmp_path)}),
                       tmp_path/'dataset',task='pick red cube')

def _ui_config(dataset,output):
    cfg=execute({'operation':'training_config','arguments':{
        'policy_type':'act','dataset':str(dataset),'output':str(output)}})['config']
    assert cfg['policy']['device'] == 'cuda'
    # Preserve the complete UI JSON including null/default fields. Restrict
    # runtime to CPU and tiny steps; neither optimization nor model init runs.
    cfg['policy']['device']='cpu'
    cfg.update(steps=2,batch_size=1,num_workers=0,save_freq=1,log_freq=1)
    return cfg

def _official_validate(config,path,monkeypatch,*,overrides=()):
    from lerobot.configs.train import TrainPipelineConfig
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(config))
    args=['--config_path='+str(path),*overrides]
    with monkeypatch.context()as context:
        context.setattr(sys,'argv',['lerobot-train',*args])
        resolved=TrainPipelineConfig.from_pretrained(path,local_files_only=True,cli_args=list(overrides))
        resolved.validate()
    return resolved

def _tiny_checkpoint(root,resolved,step=1):
    import torch
    from safetensors.torch import save_file
    from lerobot.utils.train_utils import save_training_state
    policy=root/'pretrained_model';policy.mkdir(parents=True)
    resolved.save_pretrained(policy)
    resolved.policy.save_pretrained(policy)
    save_file({'fixture_only':torch.ones(1)},str(policy/'model.safetensors'))
    for name in ('policy_preprocessor.json','policy_postprocessor.json'):
        (policy/name).write_text(json.dumps({'fixture_only':True}))
    optimizer=resolved.optimizer.build([torch.nn.Parameter(torch.ones(1))])
    scheduler=resolved.scheduler.build(optimizer,resolved.steps)if resolved.scheduler else None
    save_training_state(root,step,optimizer,scheduler)
    return root

def _plan(path,config,*,mode='scratch',checkpoint=None,policy=None):
    cfg_path=path/'request.json';cfg_path.write_text(json.dumps(config))
    inputs={'dataset':config['dataset']['root'],'training_config':str(cfg_path)}
    if checkpoint is not None:inputs['checkpoint']=str(checkpoint)
    if policy is not None:inputs['policy']=str(policy)
    recipe=path/'recipe.yaml'
    recipe.write_text(yaml.safe_dump({'schema_version':1,'stage':'train','inputs':inputs,
        'execution':{'mode':mode},'output':{'directory':config['output_dir']}}))
    return prepare_recipe(read_recipe(recipe))

def test_full_ui_act_defaults_seal_after_official_normalization(tmp_path,training_data,monkeypatch):
    requested=_ui_config(training_data,tmp_path/'run')
    assert requested['job_name']is None and requested['optimizer']is None
    before=copy.deepcopy(requested)
    resolved=_official_validate(requested,tmp_path/'parsed/train_config.json',monkeypatch)
    actual=resolved.to_dict()
    assert actual['job_name']=='act'and actual['optimizer']['type']=='adamw'
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    record=seal_checkpoint(checkpoint,dataset=training_data,config=requested,recipe_sha256='1'*64)
    assert record['complete']is True and record['step']==1
    assert checkpoint_record(checkpoint)['dataset_identity']==vars(native.load_catalog(training_data).identity)
    assert requested==before


@pytest.mark.parametrize('verified', [False, True])
def test_trainer_requires_batch_check_before_publishing_checkpoint(tmp_path, training_data, monkeypatch, verified):
    from robot_learning_workbench.learning import train

    config = _ui_config(training_data, tmp_path / 'training')
    plan = _plan(tmp_path, config)
    checkpoint = plan.output_path / 'checkpoints/000002'
    sealed = []

    def seal(folder, **kwargs):
        sealed.append(folder)
        (folder / 'workbench-checkpoint.json').touch()
        return {'step': 2}

    class TrainerChild:
        pid = 0

        def __init__(self, args, *, stdout, **kwargs):
            assert args[3:6] == ['robot_learning_workbench.learning.train', 'cpu', 'lerobot.scripts.lerobot_train']
            checkpoint.mkdir(parents=True)
            (checkpoint.parent / 'last').symlink_to(checkpoint.name)
            if verified:
                stdout.write((train._device_check_marker('cpu') + '\n').encode())
            else:
                stdout.write(('job_name=' + train._device_check_marker('cpu') + '\n').encode())
            stdout.write(b'step:2 loss:0.1\n')
            self.running = True

        def poll(self):
            if self.running:
                self.running = False
                return None
            return 0

        def wait(self):
            return 0

    monkeypatch.setattr(train.subprocess, 'Popen', TrainerChild)
    monkeypatch.setattr(train, 'seal_checkpoint', seal)
    monkeypatch.setattr(train, 'write_experiment_manifest', lambda *args, **kwargs: None)
    result = plan.output_path / 'training-result.json'
    if verified:
        assert train.train(plan, events=lambda _: None, commands=lambda: ()).status == 'completed'
        assert sealed == [checkpoint]
        assert json.loads(result.read_text())['first_batch_device_verified'] is True
    else:
        with pytest.raises(native.DataError, match='첫 배치'):
            train.train(plan, events=lambda _: None, commands=lambda: ())
        assert not sealed and not (checkpoint / 'workbench-checkpoint.json').exists()
        assert not result.exists()


@pytest.mark.parametrize('held_out', ['val', 'test'])
def test_training_rejects_held_out_episodes(tmp_path, training_data, monkeypatch, held_out):
    from dataclasses import replace
    from robot_learning_workbench.learning import train

    plan = _plan(tmp_path, _ui_config(training_data, tmp_path / 'scratch'))
    catalog = native.load_catalog(training_data)
    held = replace(catalog, splits={held_out: [catalog.episodes[0].episode_id]})
    monkeypatch.setattr(train, 'load_catalog', lambda path: held)
    with pytest.raises(native.DataError, match='val/test'):
        training_command(plan)


@pytest.mark.parametrize('route', ['studio', 'command', 'cli', 'frozen'])
def test_act_requires_images_or_environment_state_before_training(tmp_path, route, capsys):
    from robot_learning_workbench import cli
    from robot_learning_workbench.learning import train
    from robot_learning_workbench.data.lerobot import materialize
    from test_dataset_publication import lerobot_dataset_source

    dataset = materialize(lerobot_dataset_source(tmp_path), tmp_path/'data', task='pick')
    cfg = _ui_config(dataset, tmp_path/'out')
    plan = _plan(tmp_path, cfg)
    if route == 'cli':
        assert cli.main(['prepare', str(tmp_path/'recipe.yaml')]) == 2
        assert 'environment state' in capsys.readouterr().err
    else:
        call = {'studio':train.training_preflight, 'command':training_command,
                'frozen':lambda _: train._training_config(cfg, features=True)}[route]
        with pytest.raises(native.DataError, match='environment state'):
            call(plan)
    assert not plan.output_path.exists()


def test_act_metadata_can_supply_environment_state_without_a_camera(tmp_path):
    from robot_learning_workbench.learning import train
    from robot_learning_workbench.data.lerobot import materialize
    from test_dataset_publication import lerobot_dataset_source

    dataset = materialize(lerobot_dataset_source(tmp_path), tmp_path/'data', task='pick')
    info = native.read_json(dataset/'meta/info.json')
    info['features']['observation.environment_state'] = dict(dtype='float32', shape=[3], names=None)
    native.atomic_json(dataset/'meta/info.json', info)
    cfg = _ui_config(dataset, tmp_path/'out')
    assert train.training_preflight(_plan(tmp_path, cfg))['status'] in ('pass', 'warning')
    cfg['policy']['input_features'] = {'observation.state':dict(type='STATE', shape=[6])}
    with pytest.raises(native.DataError, match='environment state'):
        training_command(_plan(tmp_path, cfg))


@pytest.mark.parametrize('view', [True, False])
def test_smolvla_padding_views_do_not_replace_a_recorded_camera(tmp_path, view):
    from robot_learning_workbench.data.lerobot import materialize
    from test_dataset_publication import lerobot_dataset_source, _three_frame_video

    source = lerobot_dataset_source(tmp_path, media={'side': _three_frame_video(tmp_path)} if view else None)
    dataset = materialize(source, tmp_path/'data', task='pick')
    cfg = _ui_config(dataset, tmp_path/'out')
    vlm = tmp_path/'local-config'
    vlm.mkdir()
    (vlm/'config.json').write_text('{}')
    cfg['policy'] = dict(type='smolvla', device='cpu', push_to_hub=False,
                         vlm_model_name=str(vlm), empty_cameras=1)
    plan = _plan(tmp_path, cfg)
    if view:
        assert training_command(plan)[1] == cfg
    else:
        with pytest.raises(native.DataError, match='SmolVLA'):
            training_command(plan)


@pytest.mark.parametrize('case', ['identity', 'removed', 'mapped', 'missing_stats', 'wrong_stats', 'imagenet_source',
                                  'collision', 'processor', 'shape', 'scratch', 'no_normalization', 'role_swap'])
def test_training_uses_actual_processor_camera_keys_and_stats(tmp_path, monkeypatch, case):
    from lerobot.datasets.utils import load_stats
    from lerobot.policies.factory import make_pre_post_processors
    from lerobot.processor.rename_processor import RenameObservationsProcessorStep
    from robot_learning_workbench.data.lerobot import materialize
    from test_dataset_publication import lerobot_dataset_source, _three_frame_video

    name = 'side' if case in ('identity', 'removed', 'collision') else 'front'
    if case == 'role_swap':
        name = 'wrist'
    raw = 'observation.images.' + name
    source = lerobot_dataset_source(tmp_path, media={name: _three_frame_video(tmp_path)})
    dataset = materialize(source, tmp_path/'camera-data', task='pick')
    if case != 'role_swap':
        (dataset/'workbench.json').unlink()  # External dataset without Workbench camera provenance.
    cfg = _ui_config(dataset, tmp_path/'fine')
    side, front = 'observation.images.side', 'observation.images.front'
    cfg['policy']['input_features'] = {
        'observation.state':dict(type='STATE', shape=[6]),
        side:dict(type='VISUAL', shape=[3,64,48] if case == 'shape' else [3,48,64])}
    cfg['policy']['output_features'] = {'action':dict(type='ACTION', shape=[6])}
    cfg['dataset']['use_imagenet_stats'] = case == 'imagenet_source'
    cfg['rename_map'] = {raw: {'removed':front, 'collision':'observation.state'}.get(case, side)}
    if case == 'no_normalization':
        cfg['policy']['normalization_mapping']['VISUAL'] = 'IDENTITY'
    if case == 'scratch':
        with pytest.raises(native.DataError, match=side):
            training_command(_plan(tmp_path, cfg))
        return
    parsed = _official_validate(cfg, tmp_path/'input/train_config.json', monkeypatch)
    folder = _tiny_checkpoint(tmp_path/'base', parsed)/'pretrained_model'
    pre, post = make_pre_post_processors(parsed.policy)
    if case != 'processor':
        pre.save_pretrained(folder)
    post.save_pretrained(folder)
    cfg['policy']['pretrained_path'] = str(folder)
    stats = native.read_json(dataset/'meta/stats.json')
    if raw != side and case not in ('missing_stats', 'no_normalization'):
        stats[side] = copy.deepcopy(stats[raw])
        if case == 'wrong_stats':
            stats[side]['mean'] = [[[-1.]]] * 3
        if case == 'imagenet_source':
            from lerobot.datasets.factory import IMAGENET_STATS
            del stats[raw]
            stats[side].update(IMAGENET_STATS)
        native.atomic_json(dataset/'meta/stats.json', stats)
    plan = _plan(tmp_path, cfg, mode='finetune', policy=folder)
    mapped = RenameObservationsProcessorStep(rename_map=cfg['rename_map']).observation({raw:1})
    if case in ('identity', 'mapped', 'no_normalization'):
        assert mapped == {side:1}
        assert training_command(plan)[1] == cfg
        # Exercise the actual 0.4.1 overrides with a CPU batch, without creating a policy.
        processor, _ = make_pre_post_processors(
            policy_cfg=parsed.policy, pretrained_path=str(folder), preprocessor_overrides={
                'device_processor': {'device':'cpu'},
                'rename_observations_processor': {'rename_map':cfg['rename_map']},
                'normalizer_processor': {'stats':load_stats(dataset),
                    'features':{**parsed.policy.input_features, **parsed.policy.output_features},
                    'norm_map':parsed.policy.normalization_mapping}})
        batch = processor({raw:torch.zeros(1,3,48,64), 'observation.state':torch.zeros(1,6)})
        assert front not in batch and batch[side].shape == (1,3,48,64)
        assert torch.isfinite(batch[side]).all()
        assert (batch[side].count_nonzero().item() == 0) == (case == 'no_normalization')
    else:
        expected = dict(removed=side, collision='rename_map', processor='processor', shape=side, role_swap='rename_map',
                        missing_stats='stats', wrong_stats='stats', imagenet_source='stats')
        with pytest.raises(native.DataError, match=expected[case]):
            training_command(plan)
    assert not plan.output_path.exists()


def test_preflight_compares_official_shapes_cameras_and_time_before_freezing(tmp_path, monkeypatch):
    from robot_learning_workbench.learning import train
    from robot_learning_workbench.data.lerobot import materialize
    from test_dataset_publication import video_source

    dataset = materialize(video_source.__wrapped__(tmp_path), tmp_path/'video', task='pick')
    cfg = _ui_config(dataset, tmp_path/'new')
    inputs = cfg['policy']['input_features'] = {
        'observation.state': {'type':'STATE', 'shape':[6]},
        'observation.images.side': {'type':'VISUAL', 'shape':[3, 48, 64]},
    }
    cfg['policy']['output_features'] = {'action': {'type':'ACTION', 'shape':[6]}}
    monkeypatch.setattr(train, 'freeze_inputs', lambda *_: pytest.fail('frozen during preview'))
    monkeypatch.setattr(train.subprocess, 'Popen', lambda *_a, **_k: pytest.fail('trainer started'))
    for key, feature, shape in (
        ('input_features', 'observation.images.side', [3, 64, 48]),
        ('input_features', 'observation.state', [7]),
        ('output_features', 'action', [7]),
    ):
        invalid = copy.deepcopy(cfg)
        invalid['policy'][key][feature]['shape'] = shape
        with pytest.raises(native.DataError, match=feature):
            training_command(_plan(tmp_path, invalid))
    inputs['observation.images.wrist'] = inputs['observation.images.side']
    with pytest.raises(native.DataError, match='wrist'):
        training_command(_plan(tmp_path, cfg))
    del inputs['observation.images.wrist']
    from robot_learning_workbench.ui.operations import prepared

    _plan(tmp_path, cfg)
    report = prepared(str(tmp_path/'recipe.yaml'), None)['training_preflight']
    assert any('3, 48, 64' in row['actual'] for row in report['checks'])
    assert any('cpu' in row['actual'] for row in report['checks'])
    cfg['policy']['n_action_steps'] = cfg['policy']['chunk_size'] + 1
    with pytest.raises(native.DataError, match='n_action_steps'):
        train.training_preflight(_plan(tmp_path, cfg))
    cfg['policy']['n_action_steps'] = cfg['policy']['chunk_size']
    metadata = native.read_json(dataset/'meta/info.json')
    metadata['features']['observation.images.side']['info']['video.fps'] = 15
    (dataset/'meta/info.json').write_text(json.dumps(metadata))
    with pytest.raises(native.DataError, match='video.fps'):
        train.training_preflight(_plan(tmp_path, cfg))
    assert not (tmp_path/'new').exists()


def test_preflight_external_provenance_unknown_and_declared_conflicts(tmp_path, training_data, monkeypatch):
    from robot_learning_workbench.learning import train
    cfg = _ui_config(training_data, tmp_path/'new')
    source = native.read_json(training_data/'workbench.json')['control_contract']
    report = train.training_preflight(_plan(tmp_path, cfg))
    row, = [row for row in report['checks'] if row['name'] == '학습 데이터 보정']
    assert source['scene_identity']['revision'] in row['actual']
    assert source['calibration_sha256'] in row['actual'] and '추가 변환 없음' in row['actual']
    (training_data/'workbench.json').unlink()
    report = train.training_preflight(_plan(tmp_path, cfg))
    assert report['status'] == 'warning'
    assert any(row['status'] == 'warning' and '단위' in row['name'] and row['fix']
               for row in report['checks'])
    info = training_data/'meta/info.json'
    metadata = native.read_json(info)
    metadata['features']['action']['names'].reverse()
    info.write_text(json.dumps(metadata))
    with pytest.raises(native.DataError, match='관절'):
        train.training_preflight(_plan(tmp_path, cfg))
    metadata['features']['action']['names'].reverse()
    metadata['splits'] = {'train':'0:1', 'val':'1:2'}
    info.write_text(json.dumps(metadata))
    with pytest.raises(native.DataError, match='val/test'):
        train.training_preflight(_plan(tmp_path, cfg))
    metadata['splits'] = {'train':'0:2'}
    info.write_text(json.dumps(metadata))
    cfg['policy']['device'] = 'cuda'
    monkeypatch.setattr(torch.cuda, 'is_available', lambda: False)
    with pytest.raises(native.DataError, match='CUDA'):
        train.training_preflight(_plan(tmp_path, cfg))


@pytest.mark.parametrize('leaf', [False, True])
def test_full_ui_request_reaches_training_command_and_owned_frozen_resume_seals(tmp_path,training_data,monkeypatch,leaf):
    requested=_ui_config(training_data,tmp_path/'scratch')
    scratch_plan=_plan(tmp_path,requested)
    argv,config=training_command(scratch_plan)
    assert config==requested
    scratch=_official_validate(requested,tmp_path/'scratch-input/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',scratch)
    # Seed an already-normalized valid checkpoint so this test independently
    # reaches the Resume path even before the separate null/default bug is fixed.
    seal_checkpoint(checkpoint,dataset=training_data,config=scratch.to_dict(),recipe_sha256='2'*64)
    new=copy.deepcopy(scratch.to_dict());new.update(resume=True,steps=4,output_dir=str(tmp_path/'resumed'))
    resume_dir=tmp_path/'resume-request';resume_dir.mkdir()
    plan=_plan(resume_dir,new,mode='resume',checkpoint=checkpoint/'pretrained_model' if leaf else checkpoint)
    assert Path(plan.resolved_inputs['checkpoint']['path']) == checkpoint
    assert 'training_state/optimizer_state.safetensors' in plan.resolved_inputs['checkpoint']['files']
    args,raw=training_command(plan)
    frozen=freeze_inputs(plan,args,raw)
    config_path=Path(next(arg.split('=',1)[1]for arg in frozen if arg.startswith('--config_path=')))
    assert config_path.is_relative_to(tmp_path)and config_path!=checkpoint/'pretrained_model/train_config.json'
    overrides=[arg for arg in frozen if arg.startswith(('--resume=','--output_dir=','--steps='))]
    source=json.loads(config_path.read_text())
    resolved=_official_validate(source,config_path,monkeypatch,overrides=overrides)
    assert resolved.policy.pretrained_path==config_path.parent
    assert resolved.output_dir==plan.output_path and resolved.steps==4 and resolved.resume
    out=_tiny_checkpoint(tmp_path/'resumed/checkpoints/000004',resolved,step=4)
    result=seal_checkpoint(out,dataset=training_data,config=raw,recipe_sha256='3'*64)
    assert result['step']==4 and result['complete']is True
    assert checkpoint_record(checkpoint)['step']==1

@pytest.mark.parametrize('change',['architecture','optimizer','dataset','steps'])
def test_normalization_does_not_accept_actual_saved_training_changes(tmp_path,training_data,monkeypatch,change):
    requested=_ui_config(training_data,tmp_path/'run')
    # Use the complete resolved request for negative tests so the existing
    # null bug cannot be the reason a malicious saved config is rejected.
    resolved=_official_validate(requested,tmp_path/'parsed/train_config.json',monkeypatch)
    wanted=resolved.to_dict()
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    path=checkpoint/'pretrained_model/train_config.json';saved=json.loads(path.read_text())
    if change=='architecture':saved['policy']['dim_model']+=8
    elif change=='optimizer':saved['optimizer']['lr']*=2
    elif change=='dataset':saved['dataset']['repo_id']='other/dataset'
    else:saved['steps']+=1
    path.write_text(json.dumps(saved))
    with pytest.raises(native.DataError):seal_checkpoint(checkpoint,dataset=training_data,config=wanted,recipe_sha256='4'*64)
    assert not(checkpoint/'workbench-checkpoint.json').exists()

@pytest.mark.parametrize('damage',['sha','incomplete'])
def test_finite_checkpoint_integrity_guards_survive_config_resolution(tmp_path,training_data,monkeypatch,damage):
    requested=_ui_config(training_data,tmp_path/'run')
    resolved=_official_validate(requested,tmp_path/'parsed/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    wanted=resolved.to_dict()
    if damage=='incomplete':
        (checkpoint/'training_state/rng_state.safetensors').unlink()
        with pytest.raises(native.DataError):seal_checkpoint(checkpoint,dataset=training_data,config=wanted,recipe_sha256='5'*64)
        assert not(checkpoint/'workbench-checkpoint.json').exists()
    else:
        seal_checkpoint(checkpoint,dataset=training_data,config=wanted,recipe_sha256='6'*64)
        path=checkpoint/'pretrained_model/model.safetensors';path.write_bytes(path.read_bytes()+b'tamper')
        with pytest.raises(native.DataError,match='changed/missing'):checkpoint_record(checkpoint)

@pytest.mark.parametrize('change',['architecture','optimizer','policy_lr','seed','batch','dataset','path'])
def test_resume_rejects_real_semantic_changes_before_freezing(tmp_path,training_data,monkeypatch,change):
    requested=_ui_config(training_data,tmp_path/'scratch')
    resolved=_official_validate(requested,tmp_path/'input/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    seal_checkpoint(checkpoint,dataset=training_data,config=requested,recipe_sha256='7'*64)
    new=copy.deepcopy(requested);new.update(resume=True,steps=4,output_dir=str(tmp_path/'resumed'))
    if change=='architecture':new['policy']['dim_model']+=8
    elif change=='optimizer':new['optimizer']=resolved.to_dict()['optimizer'];new['optimizer']['lr']*=2
    elif change=='policy_lr':new['policy']['optimizer_lr']*=2
    elif change=='seed':new['seed']+=1
    elif change=='batch':new['batch_size']+=1
    elif change=='dataset':new['dataset']['repo_id']='other/dataset'
    else:new['policy']['pretrained_path']=str(checkpoint/'pretrained_model')+'-unowned'
    plan=_plan(tmp_path,new,mode='resume',checkpoint=checkpoint)
    with pytest.raises(native.DataError):training_command(plan)
    assert not Path(new['output_dir']).exists()
    assert not Path(new['output_dir']+'.resume-input').exists()

def test_finetune_and_resume_use_saved_resolved_configuration(tmp_path,training_data,monkeypatch):
    requested=_ui_config(training_data,tmp_path/'scratch')
    scratch=_official_validate(requested,tmp_path/'input/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',scratch)
    old=seal_checkpoint(checkpoint,dataset=training_data,config=requested,recipe_sha256='8'*64)
    assert old['resolved_config']
    assert checkpoint_record(checkpoint)==old
    new=copy.deepcopy(requested);new['output_dir']=str(tmp_path/'finetune')
    new['policy']['pretrained_path']=str(checkpoint/'pretrained_model')
    plan=_plan(tmp_path,new,mode='finetune',policy=checkpoint/'pretrained_model')
    argv,raw=training_command(plan)
    assert raw==new and '--resume=true'not in argv
    resolved=_official_validate(raw,tmp_path/'finetune-input/train_config.json',monkeypatch)
    sealed=_tiny_checkpoint(tmp_path/'finetune/checkpoints/000001',resolved)
    assert seal_checkpoint(sealed,dataset=training_data,config=raw,recipe_sha256='9'*64)['complete']
    new=copy.deepcopy(requested);new.update(resume=True,steps=4,output_dir=str(tmp_path/'resume-scratch'))
    argv,_=training_command(_plan(tmp_path,new,mode='resume',checkpoint=checkpoint))
    assert '--resume=true'in argv

    # Continuing the fine-tune reads its own closed weights and optimizer.
    checkpoint.rename(tmp_path / 'moved-original')
    continued = dict(raw, resume=True, steps=4, output_dir=str(tmp_path / 'continued'))
    plan = _plan(tmp_path, continued, mode='resume', checkpoint=sealed)
    args, config = training_command(plan)
    frozen = freeze_inputs(plan, args, config)
    path = Path(next(arg.split('=', 1)[1] for arg in frozen if arg.startswith('--config_path=')))
    assert (path.parent / 'model.safetensors').is_file()
    assert (path.parents[1] / 'training_state/optimizer_state.safetensors').is_file()
    from robot_learning_workbench.learning.train import validate_config
    with pytest.raises(native.DataError, match='weights'):
        validate_config(raw, dataset=training_data, output=tmp_path/'finetune', mode='finetune')


def test_act_finetune_resolves_ui_features_and_allows_new_lr(tmp_path, monkeypatch):
    from lerobot.datasets.utils import dataset_to_policy_features
    from robot_learning_workbench.data.lerobot import materialize
    from robot_learning_workbench.learning.train import validate_config
    from test_dataset_publication import video_source

    dataset = materialize(video_source.__wrapped__(tmp_path), tmp_path / 'official', task='pick')
    output = tmp_path / 'fine'
    config = _ui_config(dataset, output)
    saved = _official_validate(config, tmp_path / 'input/train_config.json', monkeypatch)
    # Model construction fills the checkpoint from metadata, unlike a blank UI template.
    features = dataset_to_policy_features(native.read_json(dataset / 'meta/info.json')['features'])
    saved.policy.output_features = {'action': features.pop('action')}
    saved.policy.input_features = features
    folder = _tiny_checkpoint(tmp_path / 'base', saved) / 'pretrained_model'
    config['policy']['pretrained_path'] = str(folder)
    config['policy']['optimizer_lr'] *= .5
    assert not config['policy']['input_features'] and not config['policy']['output_features']
    _, raw = training_command(_plan(tmp_path, config, mode='finetune', policy=folder))
    assert raw == config
    actual = _official_validate(raw, tmp_path / 'next/train_config.json', monkeypatch)
    assert actual.optimizer.lr == config['policy']['optimizer_lr']

    with pytest.raises(native.DataError, match='optimizer.lr'):
        validate_config(dict(config, optimizer=saved.to_dict()['optimizer']), dataset=dataset, output=output, mode='finetune')
    bad = copy.deepcopy(config)
    bad['policy']['dim_model'] += 8
    with pytest.raises(native.DataError, match='dim_model'):
        validate_config(bad, dataset=dataset, output=output, mode='finetune')
    # An explicit conflict must fail, as must an inferred conflict with the saved model.
    bad = copy.deepcopy(config)
    bad['policy']['output_features'] = {'action': {'type': 'ACTION', 'shape': [7]}}
    with pytest.raises(native.DataError, match='output_features'):
        validate_config(bad, dataset=dataset, output=output, mode='finetune')
    incompatible = native.read_json(folder / 'config.json')
    incompatible['input_features']['observation.state']['shape'] = [7]
    (folder / 'config.json').write_text(json.dumps(incompatible))
    with pytest.raises(native.DataError, match='input_features'):
        validate_config(config, dataset=dataset, output=output, mode='finetune')


@pytest.mark.parametrize('step',[0,-1,True,3])
def test_invalid_or_beyond_target_checkpoint_step_is_not_sealed(tmp_path,training_data,monkeypatch,step):
    requested=_ui_config(training_data,tmp_path/'run')
    resolved=_official_validate(requested,tmp_path/'input/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    (checkpoint/'training_state/training_step.json').write_text(json.dumps({'step':step}))
    with pytest.raises(native.DataError):seal_checkpoint(checkpoint,dataset=training_data,config=requested,recipe_sha256='a'*64)
    assert not(checkpoint/'workbench-checkpoint.json').exists()

def test_checkpoint_record_step_and_requested_dataset_are_bound(tmp_path,training_data,monkeypatch):
    from robot_learning_workbench.data.lerobot import materialize
    from test_dataset_publication import lerobot_dataset_source as source
    requested=_ui_config(training_data,tmp_path/'run')
    resolved=_official_validate(requested,tmp_path/'input/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    other=materialize(source(tmp_path,'other-source'),tmp_path/'other-dataset',task='pick red cube')
    with pytest.raises(native.DataError):seal_checkpoint(checkpoint,dataset=other,config=requested,recipe_sha256='b'*64)
    record=seal_checkpoint(checkpoint,dataset=training_data,config=requested,recipe_sha256='b'*64)
    record['step']=2
    (checkpoint/'workbench-checkpoint.json').write_text(json.dumps(record))
    with pytest.raises(native.DataError):checkpoint_record(checkpoint)

def test_raw_null_optimizer_is_not_a_saved_official_preset(tmp_path,training_data,monkeypatch):
    requested=_ui_config(training_data,tmp_path/'run')
    resolved=_official_validate(requested,tmp_path/'input/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    (checkpoint/'pretrained_model/train_config.json').write_text(json.dumps(requested))
    with pytest.raises(native.DataError):seal_checkpoint(checkpoint,dataset=training_data,config=requested,recipe_sha256='c'*64)
    assert not(checkpoint/'workbench-checkpoint.json').exists()

@pytest.mark.parametrize('change',['architecture','dataset','steps','optimizer'])
def test_resolved_snapshot_cannot_hide_a_different_request(tmp_path,training_data,monkeypatch,change):
    requested=_ui_config(training_data,tmp_path/'run')
    resolved=_official_validate(requested,tmp_path/'input/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    wrong=copy.deepcopy(requested)
    if change=='architecture':wrong['policy']['dim_model']+=8
    elif change=='dataset':wrong['dataset']['repo_id']='different/dataset'
    elif change=='steps':wrong['steps']+=1
    else:wrong['optimizer']=resolved.to_dict()['optimizer'];wrong['optimizer']['lr']*=2
    with pytest.raises(native.DataError):
        seal_checkpoint(checkpoint,dataset=training_data,config=wrong,resolved_config=resolved.to_dict(),recipe_sha256='e'*64)
    assert not(checkpoint/'workbench-checkpoint.json').exists()

def test_resume_rechecks_request_against_frozen_official_config_before_child(tmp_path,training_data,monkeypatch):
    from robot_learning_workbench.learning import train as module
    requested=_ui_config(training_data,tmp_path/'scratch')
    resolved=_official_validate(requested,tmp_path/'input/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'closed/000001',resolved)
    record=seal_checkpoint(checkpoint,dataset=training_data,config=requested,recipe_sha256='f'*64)
    record['config']['policy']['dim_model']+=8
    (checkpoint/'workbench-checkpoint.json').write_text(json.dumps(record))
    new=copy.deepcopy(record['config']);new.update(resume=True,steps=4,output_dir=str(tmp_path/'resume'))
    plan=_plan(tmp_path,new,mode='resume',checkpoint=checkpoint)
    def forbidden(*args,**kwargs):raise AssertionError('Invalid request reached optimization process')
    monkeypatch.setattr(module.subprocess,'Popen',forbidden)
    with pytest.raises(native.DataError,match='Frozen checkpoint'):
        module.train(plan,events=lambda _:None,commands=lambda:())
    assert not plan.output_path.exists()


# Experiment evidence

def test_inference_breakdown_separates_action_queue_and_counts_deadline_misses(monkeypatch):
    from robot_learning_workbench.learning import benchmark, policy

    ticks = iter([0, 1, 3, 3, 8, 8, 10, 10, 14, 36,
                  40, 41, 43, 43, 44, 44, 46, 46, 49, 60])
    monkeypatch.setattr(benchmark.time, 'perf_counter_ns', lambda: next(ticks) * 1_000_000)
    stats = benchmark.InferenceBenchmark()
    queue = []
    def select_action(batch):
        if queue:
            return queue.pop()
        queue.append(batch)
        return batch
    model = SimpleNamespace(select_action=select_action, _action_queue=queue)
    batch = torch.arange(6, dtype=torch.float32)[None]
    for _ in range(2):
        frame = stats.frame()
        result = policy.infer(model, lambda x: x, lambda x: x, batch,
                              contract={'joint_order': policy.JOINTS}, timing=frame)
        assert result.tolist() == [list(range(6))]
        with frame.measure('command_delivery'):
            pass
        frame.finish()
    report = stats.summary()
    assert report['latency_ms']['preprocessing']['p50'] == 2
    assert report['latency_ms']['model_forward']['samples'] == 1
    assert report['latency_ms']['model_forward']['max'] == 5
    assert report['latency_ms']['queued_action']['p95'] == 1
    assert report['latency_ms']['postprocessing']['p50'] == 2
    assert report['latency_ms']['command_delivery']['p95'] == pytest.approx(3.95)
    assert report['control_deadline_misses'] == 1
    assert report['peak_vram_mb'] is None

def test_experiment_manifest_tracks_checkpoint_lineage_and_actual_calibration(tmp_path):
    from robot_learning_workbench.learning.experiment import write_experiment_manifest

    dataset_path = tmp_path / 'dataset'
    (dataset_path / 'meta').mkdir(parents=True)
    (dataset_path / 'meta/info.json').write_text('{"codebase_version": "v3.0"}')
    dataset = SimpleNamespace(root=dataset_path, kind='lerobot',
                              identity=SimpleNamespace(dataset_id='dataset', metadata_sha256='a'*64),
                              execution={'scene_identity': {'revision': 'source-revision'},
                                         'effective_joint_profile_sha256': 'b'*64})
    train_dir = tmp_path / 'train'
    checkpoints = []
    for step in (10, 20):
        path = train_dir / 'checkpoints' / str(step)
        path.mkdir(parents=True)
        checkpoints.append({'step': step, 'path': str(path)})
    record = {'dataset_identity': vars(dataset.identity), 'step': 20}
    checkpoints[-1]['sha256'] = native.digest(record)
    train_plan = SimpleNamespace(stage='train', engine=None, output_path=train_dir, scene_identity=None,
                                 resolved_inputs={}, input_documents={}, effective_settings={'execution': {}})
    write_experiment_manifest(train_plan, dataset=dataset, training_config={'seed': 37, 'policy': {'type': 'act'}},
                              checkpoints=checkpoints)
    training = json.loads((train_dir / 'experiment_manifest.json').read_text())
    assert training['dataset_version'] == 'v3.0'
    assert training['dataset_sha256'] == 'a'*64
    assert training['scene_revision'] == 'source-revision'
    assert training['calibration_profile']['sha256'] == 'b'*64
    assert training['seed'] == 37
    assert training['previous_checkpoint'] == checkpoints[0]['path']
    assert 'git_commit' not in training and 'code_identity' not in training and len(training['config_hash']) == 64

    eval_dir = tmp_path / 'eval'
    eval_dir.mkdir()
    evaluation = SimpleNamespace(stage='real_evaluation', engine=None, output_path=eval_dir,
                                 scene_identity={'revision': 'evaluation-revision'},
                                 resolved_inputs={'policy': {'path': checkpoints[1]['path']}},
                                 input_documents={'policy_config': {'type': 'act'}},
                                 effective_settings={'execution': {'mode': 'observe_only'}})
    write_experiment_manifest(evaluation, policy_record=record,
                              correction={'profile_name': 'P2', 'sha256': 'c'*64, 'enabled': True, 'source': 'scene'})
    result = json.loads((eval_dir / 'experiment_manifest.json').read_text())
    assert result['scene_revision'] == 'evaluation-revision'
    assert result['calibration_profile']['profile_name'] == 'P2'
    assert result['dataset_version'] == 'v3.0'
    assert result['previous_checkpoint'] == checkpoints[0]['path']
    assert result['checkpoint_path'] == checkpoints[1]['path']
    assert result['seed'] is None

def test_dataset_scene_calibration_requires_matching_manifest(tmp_path, monkeypatch):
    from collections import namedtuple
    from hashlib import sha256
    from robot_learning_workbench import scene_preparation
    from robot_learning_workbench.learning.experiment import write_experiment_manifest

    root = tmp_path/'workbench_runs'
    published = root/'scene'
    published.mkdir(parents=True)
    raw = b'{"profile_name": "P2"}'
    (published/'real_sim_calibration.json').write_bytes(raw)
    Identity = namedtuple('Identity', 'scene_id revision manifest_sha256')
    identity = Identity('studio-project', 'rev-one', 'a'*64)
    package = SimpleNamespace(root=published, identity=identity,
                              files=[SimpleNamespace(path='real_sim_calibration.json', sha256=sha256(raw).hexdigest())])
    project = SimpleNamespace(info={'id': identity.scene_id})
    monkeypatch.setattr(scene_preparation, 'catalog_projects', lambda path: [project] if path == root else [])
    monkeypatch.setattr(scene_preparation, 'scene_registration', lambda *_: {'manifest_sha256': identity.manifest_sha256})
    monkeypatch.setattr(scene_preparation, 'registered_scene', lambda *_: (package, {}))
    dataset = SimpleNamespace(root=root/'data', kind='lerobot',
                              identity=SimpleNamespace(dataset_id='d', metadata_sha256='b'*64), execution={})
    (dataset.root/'meta').mkdir(parents=True)
    (dataset.root/'meta/info.json').write_text('{"codebase_version": "v3.0"}')
    plan = SimpleNamespace(stage='train', output_path=tmp_path, resolved_inputs={}, input_documents={},
                           effective_settings={'execution': {}})
    config = {'policy': {'type': 'act'}}
    dataset.execution['scene_identity'] = identity._asdict()
    assert write_experiment_manifest(plan, dataset=dataset, training_config=config)['calibration_profile']['profile_name'] == 'P2'
    dataset.execution['scene_identity']['manifest_sha256'] = 'c'*64
    assert write_experiment_manifest(plan, dataset=dataset, training_config=config)['calibration_profile'] is None


# External validation

@pytest.mark.parametrize('declared',[False,True])
def test_external_validation_separates_numerical_metrics_from_control_approval(tmp_path,declared):
    meaning=control_contract(load_catalog(official_datasets()['val'])) if declared else None
    p=validation(tmp_path,official(tmp_path),meaning)
    assert evaluate(p,events=lambda _:None,commands=lambda:()).status=='completed'
    report=json.loads((p.output_path/'validation.json').read_text())
    assert report['robot_control_approved'] is False and report['lineage_status']=='unverified_external_provenance'
    assert ('mae_rad' in report)==declared
    assert report['units']==('rad' if declared else 'unspecified_dataset_units')

@pytest.mark.parametrize('bad',['unit','order','feature'])
def test_inconsistent_declared_meaning_or_feature_is_rejected(tmp_path,monkeypatch,bad):
    meaning=control_contract(load_catalog(official_datasets()['val']))
    if bad=='unit':meaning['action']['units']=['degree']*6
    if bad=='order':meaning['joint_order'].reverse()
    if bad=='feature':
        from lerobot.configs.policies import PreTrainedConfig
        from lerobot.policies import factory
        from types import SimpleNamespace
        from robot_learning_workbench.learning import validate
        cfg=PreTrainedConfig.from_pretrained(official_checkpoint()/'pretrained_model',local_files_only=True)
        cfg.input_features['observation.state'].shape=(7,)
        monkeypatch.setattr(validate,'load_policy',lambda *a,**kw:(SimpleNamespace(config=cfg),None,None,{'external_official':True,'control_contract':None,'step':None}))
    p=validation(tmp_path,official(tmp_path),meaning)
    with pytest.raises(ValueError):evaluate(p,events=lambda _:None,commands=lambda:())
    assert not p.output_path.exists()

@pytest.mark.parametrize('case',['verified','absent','degree','order','delta'])
def test_simulation_binding_stays_stricter_than_offline_comparison(tmp_path,monkeypatch,case):
    from types import SimpleNamespace as NS
    from scene_contract.package import load_scene
    from lerobot.configs.policies import PreTrainedConfig
    from lerobot.policies import factory
    from robot_learning_workbench.learning import policy
    from test_learning_policy import ROOT
    cfg=PreTrainedConfig.from_pretrained(official_checkpoint()/'pretrained_model',local_files_only=True)
    if case=='delta':cfg.use_delta_joint_actions_aloha=True
    monkeypatch.setattr(policy,'load_policy',lambda *a,**kw:(NS(config=cfg),None,None,{'external_official':True,'control_contract':None}))
    meaning=control_contract(load_catalog(official_datasets()['val']));model=meaning['robot_model_sha256']
    scene=NS(calibration={'records':{}})
    if case=='degree':meaning['action']['units']=['degree']*6
    if case=='order':meaning['joint_order'].reverse()
    p=NS(stage='simulation_evaluation',resolved_inputs={'policy':{'path':'controlled official fixture'}},input_documents={} if case=='absent' else {'policy_contract':meaning},scene=scene,scene_identity=meaning['scene_identity'],effective_settings={'execution':{}})
    if case=='verified':assert policy.policy_inputs(p,model)[-1]==meaning
    else:
        with pytest.raises(ValueError):policy.policy_inputs(p,model)


# Official training

ROOT=Path(__file__).resolve().parents[2]

def config(output):
    return dict(dataset={'repo_id':'workbench/native','root':str(official_datasets()['train']),'video_backend':'pyav','use_imagenet_stats':False},output_dir=str(output),policy={'type':'act','device':'cuda','push_to_hub':False,'pretrained_backbone_weights':None},steps=2,batch_size=1,num_workers=0,eval_freq=0,log_freq=1,save_freq=1,wandb={'enable':False})

def test_training_plan_is_official_and_refuses_side_effecting_options(tmp_path):
    from robot_learning_workbench.learning.train import validate_config
    cfg=config(tmp_path/'out');validate_config(cfg,dataset=Path(cfg['dataset']['root']),output=tmp_path/'out',mode='scratch')
    location = dict(dataset=Path(cfg['dataset']['root']), output=tmp_path/'out', mode='scratch')
    validate_config(dict(cfg, eval_freq=20000), **location)
    with pytest.raises(ValueError, match='environment'):
        validate_config(dict(cfg, eval_freq=20000, env={'type':'test'}), **location)
    implicit = copy.deepcopy(cfg)
    implicit['policy'].pop('pretrained_backbone_weights')
    with pytest.raises(ValueError, match='pretrained_backbone_weights'):
        validate_config(implicit, **location)
    for key,value in [('push_to_hub',True),('pretrained_backbone_weights','ResNet18_Weights.IMAGENET1K_V1'),('type','smolvla')]:
        bad=copy.deepcopy(cfg);bad['policy'][key]=value
        with pytest.raises(ValueError):validate_config(bad,dataset=Path(cfg['dataset']['root']),output=tmp_path/'out',mode='scratch')
    bad=copy.deepcopy(cfg);bad['dataset']['episodes']=[0]
    with pytest.raises(ValueError):validate_config(bad,dataset=Path(cfg['dataset']['root']),output=tmp_path/'out',mode='scratch')
    bad=copy.deepcopy(cfg);bad['log_freq']=100
    validate_config(bad,dataset=Path(cfg['dataset']['root']),output=tmp_path/'out',mode='scratch')  # Sparse logging is a supported official setting.

def test_prepare_training_checks_official_metadata_without_rehashing_shared_video(tmp_path,monkeypatch):
    import json,yaml
    from robot_learning_workbench.data import native
    from robot_learning_workbench.recipe import prepare_recipe,read_recipe,verify_prepared_inputs
    cfg=config(tmp_path/'out');c=tmp_path/'train.json';c.write_text(json.dumps(cfg));p=tmp_path/'r.yaml';p.write_text(yaml.safe_dump(dict(schema_version=1,stage='train',inputs={'dataset':cfg['dataset']['root'],'training_config':str(c)},execution={'mode':'scratch'},output={'directory':str(tmp_path/'out')})))
    original=native.file_sha256;seen=[]
    def capture(path):seen.append(str(path));return original(path)
    monkeypatch.setattr(native,'file_sha256',capture)
    plan=prepare_recipe(read_recipe(p));verify_prepared_inputs(plan)
    assert not any(name.endswith('.mp4') for name in seen)
    assert plan.resolved_inputs['dataset']['kind']=='lerobot_dataset'

def test_cancel_ignoring_child_gets_bounded_kill(monkeypatch):
    import subprocess
    from robot_learning_workbench.learning.train import stop_child
    import robot_learning_workbench.learning.train as module
    calls=[]
    class Child:
        pid=123
        def poll(self):return None
        def wait(self,timeout=None):
            calls.append(timeout)
            if len(calls)==1:raise subprocess.TimeoutExpired('owned child',timeout)
            return -9
    monkeypatch.setattr(module.os,'killpg',lambda *args:calls.append(('signal',args[1])))
    # Track wait calls separately from signal tracing.
    class Child2(Child):
        count=0
        def wait(self,timeout=None):
            self.count+=1
            if self.count==1:raise subprocess.TimeoutExpired('owned child',timeout)
            return -9
    assert stop_child(Child2())==-9
    assert calls[0][1]==module.signal.SIGTERM and calls[-1][1]==module.signal.SIGKILL

def test_scratch_official_config_is_frozen_before_subprocess(tmp_path):
    from robot_learning_workbench.learning.train import freeze_inputs
    from types import SimpleNamespace
    from robot_learning_workbench.data.native import read_json
    import json
    cfg=config(tmp_path/'out');path=tmp_path/'mutable.json';path.write_text(json.dumps(cfg))
    plan=SimpleNamespace(output_path=tmp_path/'out',effective_settings={'execution':{'mode':'scratch'}},resolved_inputs={})
    argv=freeze_inputs(plan,['python','--config_path='+str(path)],cfg)
    snapshot=Path(argv[-1].split('=',1)[1]);path.write_text('{}')
    assert snapshot!=path and read_json(snapshot)==cfg

def test_reused_training_output_keeps_previous_sidecars_and_reads_its_own_loss(tmp_path, monkeypatch):
    from robot_learning_workbench import run
    from robot_learning_workbench.learning.train import read_training_metrics
    from test_runner_protocol import request
    from dataclasses import replace
    from types import SimpleNamespace

    monkeypatch.setattr(run.subprocess, 'Popen', lambda *args, **kwargs: None)
    req = request(tmp_path)
    output = req.output_path
    first = run.start(req)
    plan = SimpleNamespace(output_path=output, effective_settings={'execution': {'mode': 'scratch'}})
    [old_arg] = freeze_inputs(plan, ['--config_path=input'], {'steps': 25})
    old_log = output.with_name(output.name + '.official.log')
    old_log.write_text('step:1 loss:8.0\n')
    old_intent = output.with_name(output.name + '.training-intent.json')
    old_intent.write_text('{"config": {"log_freq": 1}}')
    run._status(first.run_dir, 'failed', 'terminal')
    second = run.start(replace(req, request_id='retry'))
    [new_arg] = freeze_inputs(plan, ['--config_path=input'], {'steps': 100})
    assert new_arg != old_arg and json.loads(Path(old_arg.split('=', 1)[1]).read_text()) == {'steps': 25}
    assert Path(new_arg.split('=', 1)[1]).parent == second.run_dir
    run.output_auxiliary_path(output, '.official.log').write_text('step:1 loss:2.0\n')
    run.output_auxiliary_path(output, '.training-intent.json').write_text(old_intent.read_text())
    assert read_training_metrics(output) == [{'step': 1, 'loss': 2.0}]
    assert old_log.read_text() == 'step:1 loss:8.0\n'

@pytest.mark.parametrize('nonfinite',[True,False])
def test_final_log_preserves_closed_checkpoint_and_frozen_config(tmp_path,monkeypatch,nonfinite):
    """Child can exit between polls; its final log must not hide earlier output."""
    import json,os,yaml
    from robot_learning_workbench.learning import train as module
    from robot_learning_workbench.recipe import prepare_recipe,read_recipe
    from checkpoint_fixture import official_checkpoint
    source=official_checkpoint(step=1)
    cfg=json.loads((source/'workbench-checkpoint.json').read_text())['config'];cfg['output_dir']=str(tmp_path/'out');cfg['steps']=2 if nonfinite else 1
    config_file=tmp_path/'train.json';config_file.write_text(json.dumps(cfg))
    recipe=tmp_path/'r.yaml';recipe.write_text(yaml.safe_dump(dict(schema_version=1,stage='train',inputs={'dataset':cfg['dataset']['root'],'training_config':str(config_file)},execution={'mode':'scratch'},output={'directory':cfg['output_dir']})))
    plan=prepare_recipe(read_recipe(recipe))
    class ExitedChild:
        pid=123
        def __init__(self,*args,stdout,**kwargs):
            import sys
            from lerobot.configs.policies import PreTrainedConfig
            argv=args[0];snapshot=Path(next(a.split('=',1)[1]for a in argv if a.startswith('--config_path=')))
            parsed=TrainPipelineConfig.from_pretrained(snapshot,local_files_only=True)
            with monkeypatch.context()as context:
                context.setattr(sys,'argv',['lerobot_train',*argv])
                parsed.validate()  # Official Trainer validates before mkdir.
            target=plan.output_path/'checkpoints/000001'
            for p in source.rglob('*'):
                if not p.is_file() or p.name=='workbench-checkpoint.json':continue
                dest=target/p.relative_to(source);dest.parent.mkdir(parents=True,exist_ok=True)
                if p.name=='train_config.json':
                    # Match official validate/save semantics, including filled
                    # defaults/features; this fake child does no optimization.
                    saved_policy=PreTrainedConfig.from_pretrained(source/'pretrained_model',local_files_only=True)
                    parsed.policy.input_features=saved_policy.input_features;parsed.policy.output_features=saved_policy.output_features
                    parsed.save_pretrained(dest.parent)
                else:os.link(p,dest)
            (target.parent/'last').symlink_to('000001')
            stdout.write((module._device_check_marker('cpu') + '\n').encode())
            stdout.write(b'step:1 loss:1.0\n'+(b'step:2 loss:nan\n' if nonfinite else b''))
            config_file.write_text('{}')  # Next run's editable config, not this run's frozen bytes.
        def poll(self):return int(nonfinite)
        def wait(self):return int(nonfinite)
    from lerobot.policies.act.configuration_act import ACTConfig
    from lerobot.configs.train import TrainPipelineConfig
    monkeypatch.setattr(module.subprocess,'Popen',ExitedChild)
    if nonfinite:
        with pytest.raises(ValueError,match='Nonfinite'):module.train(plan,events=lambda row:None,commands=lambda:())
    else:
        assert module.train(plan,events=lambda row:None,commands=lambda:()).status=='completed'
    evidence = json.loads((plan.output_path/'experiment_manifest.json').read_text())
    assert evidence['policy_type'] == 'act' and evidence['dataset_version'] == 'v3.0'
    assert evidence['checkpoint_path'] == str(plan.output_path/'checkpoints/000001')
    assert evidence['dataset_sha256'] == plan.resolved_inputs['dataset']['identity']
    assert (plan.output_path/'checkpoints/000001/workbench-checkpoint.json').is_file()

def test_log_parsing_and_nonfinite_step_are_separate():
    from robot_learning_workbench.learning.train import parse_metrics,nonfinite_step
    assert parse_metrics('step:1 loss:1e\nstep:2 loss:2.0')==[{'step':2,'loss':2.0}]
    assert nonfinite_step('step:1,003 loss:nan\nstep:1,002 loss:inf')==1002

def test_training_metrics_keep_all_rounded_log_steps(tmp_path):
    import json
    from robot_learning_workbench.learning.train import read_training_metrics

    output = tmp_path / 'run'
    output.with_suffix('.training-intent.json').write_text(json.dumps({'config': {'log_freq': 200}}))
    output.with_suffix('.official.log').write_text('\n'.join(
        f'step:{label} loss:{loss}\n'
        for label, loss in [('200', 6.29), ('400', 2.88), ('600', 2.45), ('800', 2.14),
                            ('1K', 1.83), ('1K', 1.64), ('1K', 1.48), ('2K', 1.32)]
    ))
    rows = read_training_metrics(output)
    assert [row['step'] for row in rows] == list(range(200, 1601, 200))
    assert [row['loss'] for row in rows[-3:]] == [1.64, 1.48, 1.32]

def test_saved_training_metrics_survive_worker_cleanup_and_ignore_stale_logs(tmp_path):
    from robot_learning_workbench.learning.train import read_training_metrics

    output = tmp_path/'run'
    output.mkdir()
    rows = [{'step': 10200, 'loss': .5}, {'step': 10400, 'loss': .4}]
    (output/'training-result.json').write_text(json.dumps({'metrics': rows}))
    assert read_training_metrics(output) == rows
    output.with_suffix('.official.log').write_text('step:1 loss:7.5\n')
    assert read_training_metrics(output) == rows
    (output/'training-result.json').unlink()
    (output/'execution.log').write_text('{"schema":"studio.execution/1","status":"cancelled"}')
    assert read_training_metrics(output) == []

def test_resumed_training_metrics_use_frozen_checkpoint_step(tmp_path):
    import json
    from robot_learning_workbench.learning.train import read_training_metrics

    output = tmp_path / 'run'
    output.with_suffix('.training-intent.json').write_text(json.dumps({'config': {'log_freq': 200, 'resume': True}}))
    state = output.with_suffix('.resume-input') / 'training_state'
    state.mkdir(parents=True)
    (state / 'training_step.json').write_text('{"step": 10010}')
    output.with_suffix('.official.log').write_text('step:10K loss:0.41\nstep:10K loss:0.40\nstep:11K loss:0.37\n')
    assert [row['step'] for row in read_training_metrics(output)] == [10200, 10400, 10600]

def test_known_bad_control_meaning_rejected_before_official_training(tmp_path):
    import json,shutil,yaml
    from robot_learning_workbench.recipe import prepare_recipe,read_recipe
    from robot_learning_workbench.learning.train import training_command
    cfg=config(tmp_path/'out');src=Path(cfg['dataset']['root']);dst=tmp_path/'data'
    shutil.copytree(src,dst)
    p=dst/'workbench.json';doc=json.loads(p.read_text());doc['control_contract']['joint_order'].reverse();p.unlink();p.write_text(json.dumps(doc))
    cfg['dataset']['root']=str(dst);c=tmp_path/'train.json';c.write_text(json.dumps(cfg));r=tmp_path/'r.yaml'
    r.write_text(yaml.safe_dump(dict(schema_version=1,stage='train',inputs={'dataset':str(dst),'training_config':str(c)},execution={'mode':'scratch'},output={'directory':str(tmp_path/'out')})))
    with pytest.raises(ValueError,match='meaning'):training_command(prepare_recipe(read_recipe(r)))
    assert not (tmp_path/'out').exists()


# Offline validation

def test_validation_rejects_training_dataset_overlap_before_output(tmp_path):
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.learning.validate import evaluate
    p=tmp_path/'v.yaml'
    p.write_text(yaml.safe_dump(dict(schema_version=1,stage='offline_validation',inputs={'dataset':str(official_datasets()['train']),'policy':str(official_checkpoint()/'pretrained_model')},execution={'batch_size':1,'max_batches':1},output={'directory':str(tmp_path/'out')})))
    with pytest.raises(ValueError):evaluate(prepare_recipe(read_recipe(p)),events=lambda row:None,commands=lambda:())
    assert not (tmp_path/'out').exists()

def test_changed_training_metadata_is_rejected_before_leakage_claim(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from test_dataset_publication import lerobot_dataset_source as source
    from robot_learning_workbench.data import lerobot,native
    from robot_learning_workbench.learning import validate
    import json
    src=source(tmp_path);train=lerobot.materialize(src,tmp_path/'train',task='pick red cube');val=lerobot.materialize(src,tmp_path/'val',task='pick red cube')
    original=native.load_catalog(train);record={'dataset_path':str(train),'dataset_identity':vars(original.identity),'control_contract':lerobot.control_contract(native.load_catalog(val))}
    p=train/'workbench.json';doc=json.loads(p.read_text());doc['note']='changed after checkpoint';p.write_text(json.dumps(doc))
    def load_policy(path, *, device):
        assert path == 'unused' and device == 'cuda:0'
        return None,None,None,record
    monkeypatch.setattr(validate,'load_policy',load_policy);monkeypatch.setattr(__import__('robot_learning_workbench.recipe',fromlist=['verify_prepared_inputs']),'verify_prepared_inputs',lambda plan:None)
    plan=SimpleNamespace(input_documents={},resolved_inputs={'dataset':{'path':str(val)},'policy':{'path':'unused'}},
                         output_path=tmp_path/'out',effective_settings={'execution':{'inference_device':'cuda:0'}})
    with pytest.raises(ValueError):validate.evaluate(plan,events=lambda row:None,commands=lambda:())
    assert not plan.output_path.exists()


# Training resume

def test_closed_official_resume_prepares_new_output_with_explicit_checkpoint(tmp_path):
    from checkpoint_fixture import official_checkpoint
    checkpoint=official_checkpoint()
    cfg=json.loads((checkpoint/'workbench-checkpoint.json').read_text())['config'];cfg.update(resume=True,steps=4,output_dir=str(tmp_path/'new'))
    c=tmp_path/'config.json';c.write_text(json.dumps(cfg));path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(dict(schema_version=1,stage='train',inputs={'dataset':cfg['dataset']['root'],'training_config':str(c),'checkpoint':str(checkpoint)},execution={'mode':'resume'},output={'directory':str(tmp_path/'new')})))
    plan=prepare_recipe(read_recipe(path))
    from robot_learning_workbench.learning.train import training_command
    argv,config=training_command(plan)
    assert '--resume=true' in argv and '--steps=4' in argv
    assert argv[argv.index('--resume=true')-1].endswith(str(checkpoint/'pretrained_model/train_config.json'))
    assert not (tmp_path/'new').exists()

def test_cross_device_checkpoint_retry(tmp_path,monkeypatch):
    import os,tempfile
    from types import SimpleNamespace
    from robot_learning_workbench.learning import train
    from robot_learning_workbench.data.native import file_sha256
    with tempfile.TemporaryDirectory(dir='/dev/shm') as source:
        root=Path(source)
        assert root.stat().st_dev!=tmp_path.stat().st_dev
        cfg=root/'pretrained_model/train_config.json';cfg.parent.mkdir();cfg.write_text('{}')
        weights=root/'weights';weights.write_bytes(b'measured fixture')
        files={p.relative_to(root).as_posix():file_sha256(p) for p in (cfg,weights)}
        monkeypatch.setattr(train,'checkpoint_record',lambda _:dict(files=files))
        plan=SimpleNamespace(output_path=tmp_path/'train',effective_settings={'execution':{'mode':'resume'}},resolved_inputs={'checkpoint':{'path':root}})
        files['weights']='invalid'
        with pytest.raises(ValueError):train.freeze_inputs(plan,['--config_path=initial'],{})
        assert not (tmp_path/'train.resume-input').exists()
        files['weights']=file_sha256(weights)
        args=train.freeze_inputs(plan,['--config_path=initial'],{})
        assert Path(args[0].split('=',1)[1]).read_text()=='{}'
        assert file_sha256(tmp_path/'train.resume-input/weights')==files['weights']

def test_nonfinite_step_uses_official_abbreviations_and_cadence():
    from robot_learning_workbench.learning.train import nonfinite_step

    assert nonfinite_step('step:2K loss:nan') == 2000
    assert nonfinite_step('step:1.001K loss:nan') == 1001
    assert nonfinite_step('step:1.5K grdn:-Inf') == 1500
    assert nonfinite_step('step:1.25M loss:+inf') == 1_250_000
    assert nonfinite_step('step:1K loss:0.4\nstep:1K loss:nan',log_freq=100,initial_step=900) == 1100

def test_trainer_stops_when_nonfinite_metric_spans_reads(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data.native import DataError
    from robot_learning_workbench.learning import train

    output=tmp_path/'train'
    config={'policy':{'device':'cpu'},'steps':2000,'log_freq':1000}
    saved_config=tmp_path/'config.json'
    saved_config.write_text(json.dumps(config))
    argv=['--config_path='+str(saved_config)]
    dataset=SimpleNamespace(identity=SimpleNamespace(dataset_id='example'))
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setattr(train,'load_catalog',lambda _:dataset)
    monkeypatch.setattr(train,'training_command',lambda _:(argv,config))
    monkeypatch.setattr(train,'freeze_inputs',lambda *args:argv)
    monkeypatch.setattr(train,'_training_config',lambda *args,**kwargs:config)
    monkeypatch.setattr(train,'_resolved_request',lambda *args,**kwargs:config)
    monkeypatch.setattr(train,'write_experiment_manifest',lambda *args,**kwargs:None)
    sealed=[]

    def seal(folder,**kwargs):
        sealed.append(int(folder.name))
        (folder/'workbench-checkpoint.json').touch()
        return {'step':int(folder.name)}

    monkeypatch.setattr(train,'seal_checkpoint',seal)

    class Trainer:
        pid=0
        code=None
        poll_count=0

        def __init__(self,*args,stdout,**kwargs):
            self.stdout=stdout
            stdout.write((train._device_check_marker('cpu') + '\n').encode())
            stdout.write(b'step:1K loss:0.65\nstep:2K lo')
            self.checkpoints=output/'checkpoints'
            self.checkpoints.mkdir(parents=True)
            for folder in ('001000','002000'):
                (self.checkpoints/folder).mkdir()
            (self.checkpoints/'last').symlink_to('002000')

        def poll(self):
            self.poll_count+=1
            assert self.poll_count<=4, 'nonfinite metric did not stop the trainer'
            return self.code

        def wait(self):
            return self.code

    stopped=[]

    def stop_child(child):
        stopped.append(True)
        child.code=-15
        return child.code

    def next_chunk(_):
        process.stdout.write(b'ss:nan grdn:0.9\n')

    def launch(*args,**kwargs):
        nonlocal process
        process=Trainer(*args,**kwargs)
        return process

    process=None
    monkeypatch.setattr(train.subprocess,'Popen',launch)
    monkeypatch.setattr(train.time,'sleep',next_chunk)
    monkeypatch.setattr(train,'stop_child',stop_child)
    plan=SimpleNamespace(output_path=output,resolved_inputs={'dataset':{'path':tmp_path}},
        recipe_sha256='d'*64)
    with pytest.raises(DataError) as error:
        train.train(plan,events=lambda _:None,commands=lambda:())
    assert error.value.code=='TRAIN_NONFINITE'
    assert stopped==[True]
    assert sealed==[1000]


def _evaluation_run(root, *, task='pick red', real=False, outcomes=('success',), expert_round=None,
                    max_frames=60, timeout_s=10, profile='a', device='cpu', policy_sha='1' * 64):
    from robot_learning_workbench.data.real_evaluation import save_manual_label
    from robot_learning_workbench.learning.experiment import write_experiment_manifest
    from test_native_dataset import episode, execution

    cfg = execution('real_evaluation' if real else 'simulation_evaluation')
    options = {'timeout_s': timeout_s, 'inference_device': device}
    if expert_round is not None:
        options['expert_round'] = cfg['expert_round'] = expert_round
    if task is not None:
        options['task_instruction'] = task
    bindings = {}
    correction = None
    if real:
        cfg.update(engine='real', mode='execute', single_task=task)
        options.update(mode='execute', max_frames=max_frames, episodes=len(outcomes))
        correction = {'enabled': True, 'sha256': profile * 64}
    else:
        bindings['success'] = {'name': 'pick_place.success'}
        options.update(seed=cfg['seed'])
        cfg.update(source_functions=bindings, placements={}, max_steps=timeout_s * 30,
                   evaluation_contract='sim', policy_identity=policy_sha,
                   policy_training_dataset={'dataset_id': 'training', 'metadata_sha256': '2' * 64})
    with native.NativeRun(root, cfg) as owner:
        segment = owner.segment('batch')
        for i, outcome in enumerate(outcomes):
            eid = f'e{i}'
            claim = owner.claim_attempt(segment)
            sample = episode()
            sample.success = outcome == 'success'
            segment.write_episode(sample, episode_id=eid)
            detail = {'task_instruction': task}
            if real:
                detail.update(execution_mode='execute', command_sent=True, policy_actions=1, joint_correction=correction)
            segment.record_attempt(claim, status='unscored' if real else outcome,
                                   episode_id=eid, diagnostics=detail)
        segment.commit()
    if real:
        for i, outcome in enumerate(outcomes):
            if outcome:
                save_manual_label(root, f'e{i}', outcome=outcome, expected_version=i)
    plan = SimpleNamespace(stage=cfg['stage'], engine=cfg['engine'], output_path=root,
                           resolved_inputs={}, input_documents={}, scene_identity=cfg['scene_identity'],
                           effective_settings={'execution': options}, function_bindings=bindings)
    write_experiment_manifest(plan, correction=correction)
    return root


def _resume_evaluation(previous, root):
    from test_native_dataset import episode

    with native.resume_to(previous, root, load_catalog(previous).execution) as owner:
        segment = owner.segment('continuation-' + root.name)
        claim = owner.claim_attempt(segment)
        segment.write_episode(episode(), episode_id=root.name)
        segment.record_attempt(claim, status='success', episode_id=root.name, diagnostics={'task_instruction': 'pick red'})
        segment.commit()
    (root / 'experiment_manifest.json').write_bytes((previous / 'experiment_manifest.json').read_bytes())
    return root


def test_resumed_sim_feedback_pairs_and_independent_controls(tmp_path):
    from robot_learning_workbench.learning.experiment import compare_experiments, read_experiment_run

    a = _evaluation_run(tmp_path/'A', outcomes=('failure',))
    a1 = _resume_evaluation(a, tmp_path/'A1')
    a2 = _resume_evaluation(a1, tmp_path/'A2')
    b = _evaluation_run(tmp_path/'B', outcomes=('success', 'success'), policy_sha='b'*64)
    c = _evaluation_run(tmp_path/'C', outcomes=('failure', 'success'))
    manifest = b/'experiment_manifest.json'
    seen = vars(load_catalog(a).identity)
    assert native.read_json(a1/'run.json')['parent'] == seen
    assert native.read_json(a2/'run.json')['parent'] == vars(load_catalog(a1).identity)
    native.atomic_json(manifest, dict(native.read_json(manifest), dataset_mix={'feedback_evaluations': [seen]}))
    runs = {p.name: read_experiment_run(p) for p in (a, a1, a2, b, c)}
    assert [(r['outcomes']['successes'], r['outcomes']['attempts']) for r in runs.values()] == [
        (0, 1), (1, 2), (2, 3), (2, 2), (1, 2)]

    def compare(left, right, *others):
        report = compare_experiments([runs[name] for name in (left, right, *others)], baseline=runs[left]['path'])
        return report['comparisons'][0]

    assert compare('A1', 'C')['success_rate_delta_pp'] == 0
    # The old apparent gain of 100/6 pp reuses the same attempts.
    sibling = _resume_evaluation(a, tmp_path/'sibling')
    runs['sibling'] = read_experiment_run(sibling)
    for other in ('A2','sibling'):
        pair = compare('A1', other)
        assert not pair['outcome_comparable'] and 'same_evaluation' in pair['incomparable_conditions']
        assert all(v is None for k,v in pair.items() if '_delta_' in k)
    assert compare('C', 'B', 'A', 'A1')['success_rate_delta_pp'] == 50
    assert compare('B', 'C', 'A1')['success_rate_delta_pp'] == -50
    pairs = [compare(*pair) for name in ('A', 'A1', 'A2') for pair in ((name, 'B'), ('B', name))]
    deltas = [row['success_rate_delta_pp'] for row in pairs]
    assert deltas == [None] * 6, deltas
    assert all(not row['outcome_comparable'] and row['incomparable_conditions'] == ['feedback_retest'] for row in pairs)


def test_sim_comparison_preserves_task_instruction(tmp_path):
    from robot_learning_workbench.learning.experiment import (
        compare_experiments, read_comparison_run, read_experiment_run, render_comparison_markdown,
    )

    baseline = _evaluation_run(tmp_path / 'before', outcomes=('failure',))
    candidate = _evaluation_run(tmp_path / 'other', task='pick blue')
    control = _evaluation_run(tmp_path / 'same', device='cuda:0')
    rows = [read_experiment_run(path) for path in (baseline, candidate, control)]
    report = compare_experiments([*rows, read_comparison_run(tmp_path / 'missing')], baseline=str(baseline))
    other, same, missing = report['comparisons']
    assert missing['incomparable_conditions'] == ['run_unavailable']
    table = render_comparison_markdown(report).split('## 기준 대비 차이')[1].split('## 실행 조건')[0]
    assert f'| {control} | 100.000 |' in table
    assert f'| {candidate} | 미측정 |' in table and 'task' in table
    assert f"| {tmp_path / 'missing'} | 미측정 |" in table and 'run_unavailable' in table
    assert other['success_rate_delta_pp'] is None and not other['outcome_comparable']
    assert 'task' in other['incomparable_conditions']
    assert same['success_rate_delta_pp'] == 100.
    assert rows[1]['outcomes']['success_rate'] == 1.
    path = candidate / 'experiment_manifest.json'
    doc = json.loads(path.read_bytes())
    doc['evaluation_protocol']['task'] = 'pick red'
    path.write_text(json.dumps(doc))
    conflict = compare_experiments([rows[0], read_experiment_run(candidate)], baseline=str(baseline))
    assert 'task_conflict' in conflict['comparisons'][0]['incomparable_conditions']
    assert conflict['comparisons'][0]['success_rate_delta_pp'] is None
    path.unlink()
    assert read_experiment_run(candidate)['conditions']['protocol']['task'] == 'pick blue'
    language_free = [read_experiment_run(_evaluation_run(tmp_path / tag, task=None)) for tag in ('x', 'y')]
    assert compare_experiments(language_free, baseline=str(tmp_path / 'x'))['comparisons'][0]['outcome_comparable']


def test_cli_and_studio_share_scores_and_recognize_only_explicit_real_base(tmp_path, capsys):
    from robot_learning_workbench.cli import main
    from robot_learning_workbench.ui.operations import read_only_operation

    def operation(name, **args):
        assert read_only_operation(name, args)
        return execute(dict(operation=name, arguments=args))

    a, b = [_comparison_fixture(tmp_path/key, n) for n, key in enumerate(('a', 'b'), 1)]
    base = tmp_path/'base'
    base.mkdir()
    native.atomic_json(base/'hardware-report.json', dict(strategy='base', mode='execute', frames=25))
    native.atomic_json(base/'inference_benchmark.json', dict(latency_ms={'model_forward': {'p50': -1, 'p95': 0}}))
    other = tmp_path/'capture'
    other.mkdir()
    native.atomic_json(other/'hardware-report.json', dict(frames=1))
    alias = tmp_path/'alias'
    alias.symlink_to(b)
    paths = [str(p) for p in (a, b, alias, base, other)]
    before = {p: native.file_sha256(p) for p in tmp_path.rglob('*') if p.is_file()}
    items = operation('comparison_choices', workspace=str(tmp_path), extra_paths=paths)['items']
    assert len(items) == 4
    selected = {row['path']: row for row in items}
    assert main(['compare-runs', *paths, '--baseline', str(alias)]) == 0
    cli = json.loads(capsys.readouterr().out)
    report = operation('compare_runs', items=list(selected.values()), baseline=str(b))
    for key, field in [('runs', 'path'), ('comparisons', 'run')]:
        assert {r[field]: r for r in cli[key]} == {r[field]: r for r in report[key]}
    assert report['baseline'] == cli['baseline'] == str(b)
    runs = {r['path']:r for r in report['runs']}
    assert runs[str(a)]['outcomes']['success_rate'] == .25
    assert runs[str(other)]['availability'] == 'unreadable'
    real = runs[str(base)]
    assert real['stage'] == 'real_evaluation' and real['conditions']['protocol']['strategy'] == 'base'
    assert real['outcomes'] is None and real['warnings']
    assert real['performance']['model_forward_ms'] == {'p50': None, 'p95': 0, 'samples': None}
    assert before == {p: native.file_sha256(p) for p in tmp_path.rglob('*') if p.is_file()}
    loop = tmp_path/'loop'
    loop.symlink_to(loop)
    assert main(['compare-runs', str(a), str(loop), '--baseline', str(a)]) == 0
    isolated = json.loads(capsys.readouterr().out)
    assert isolated['runs'][0]['outcomes'] == runs[str(a)]['outcomes']
    assert isolated['runs'][1]['availability'] in ('missing', 'unreadable')
    b.rename(tmp_path/'gone')
    missing = operation('compare_runs', items=items, baseline=str(b))
    assert all(row['incomparable_conditions'] == ['baseline_unavailable'] for row in missing['comparisons'])
    assert not b.exists()
    b.symlink_to(a)
    replaced = operation('compare_runs', items=items, baseline=str(b))
    assert next(row for row in replaced['runs'] if row['path']==str(b))['outcomes'] is None
    assert replaced['baseline'] == str(b)


@pytest.mark.parametrize('field,changed', [
    ('max_frames', {'max_frames': 600}), ('timeout_s', {'timeout_s': 30}),
    ('calibration', {'profile': 'b'}), (None, {}),
])
def test_real_comparison_checks_eval_limits_and_calibration(tmp_path, field, changed):
    from robot_learning_workbench.learning.experiment import read_experiment_run, compare_experiments

    a = _evaluation_run(tmp_path / 'a', real=True, outcomes=('success', 'other'))
    b = _evaluation_run(tmp_path / 'b', real=True, outcomes=('success', 'success'), **changed)
    rows = [read_experiment_run(root) for root in (a, b)]
    delta = compare_experiments(rows, baseline=str(a))['comparisons'][0]
    assert [row['outcomes']['success_rate'] for row in rows] == [.5, 1.]
    if field:
        assert not delta['outcome_comparable'] and delta['success_rate_delta_pp'] is None
        assert field in delta['incomparable_conditions']
    else:
        assert delta['outcome_comparable'] and delta['success_rate_delta_pp'] == 50.
        legacy = b / 'experiment_manifest.json'
        doc = json.loads(legacy.read_bytes())
        doc['evaluation_protocol'] = {'task': 'pick red', 'mode': 'execute'}
        legacy.write_text(json.dumps(doc))
        older = compare_experiments([rows[0], read_experiment_run(b)], baseline=str(a))
        assert 'max_frames_unknown' in older['comparisons'][0]['incomparable_conditions']
        assert older['comparisons'][0]['success_rate_delta_pp'] is None


def test_real_comparison_requires_scored_episodes(tmp_path):
    from robot_learning_workbench.learning.experiment import read_experiment_run, compare_experiments

    a = _evaluation_run(tmp_path / 'a', real=True, outcomes=('success', 'other'))
    b = _evaluation_run(tmp_path / 'b', real=True, outcomes=(None,))
    c = _evaluation_run(tmp_path / 'c', real=True, outcomes=('success',))
    rows = [read_experiment_run(root) for root in (a, b, c)]
    missing, same = compare_experiments(rows, baseline=str(a))['comparisons']
    assert not missing['outcome_comparable'] and missing['success_rate_delta_pp'] is None
    assert 'no_scored_episodes' in missing['incomparable_conditions']
    assert same['success_rate_delta_pp'] == 50.


def test_comparison_protocol_distinguishes_missing_limits_and_conflicting_records():
    from robot_learning_workbench.learning.experiment import evaluation_protocol

    real = {'strategy': 'episodic', 'mode': 'execute', 'timeout_s': None, 'max_frames': 1}
    active = {'enabled': True, 'sha256': 'a' * 64}
    manifest = {'evaluation_protocol': real, 'calibration_profile': active}
    protocol, issues = evaluation_protocol('real_evaluation', manifest, {}, [])
    assert not issues and protocol['timeout_s'] is None and protocol['calibration'] == 'a' * 64
    _, issues = evaluation_protocol('real_evaluation', manifest, {'max_frames': True},
                                    [{'diagnostics': {'joint_correction': {'enabled': False}}}])
    assert 'max_frames_invalid' in issues and 'calibration_conflict' in issues
    _, issues = evaluation_protocol('real_evaluation', {'evaluation_protocol': real}, {}, [])
    assert 'calibration_unknown' in issues
    sim = {'task': None, 'success': {'name': 'placed'}, 'timeout_s': None}
    protocol, issues = evaluation_protocol('simulation_evaluation', {'evaluation_protocol': sim}, {}, [])
    assert not issues and protocol['task'] is None and protocol['max_steps'] == 300
    _, issues = evaluation_protocol('simulation_evaluation', {'evaluation_protocol': {'timeout_s': '3'}}, {}, [])
    assert 'timeout_s_invalid' in issues
    base = {'mode': 'execute', 'strategy': 'base', 'duration_s': 8.5}
    protocol, issues = evaluation_protocol('real_evaluation', {'evaluation_protocol': base}, {},
                                           [{'diagnostics': {'joint_correction': {'enabled': False}}}])
    assert not issues and protocol == dict(base, calibration='disabled')


def test_native_evaluation_rejects_foreign_manifest_conditions_but_preserves_score(tmp_path):
    from robot_learning_workbench.learning.experiment import compare_experiments, read_experiment_run

    base = read_experiment_run(_evaluation_run(tmp_path/'base'))
    root = _evaluation_run(tmp_path/'other')
    path = root/'experiment_manifest.json'
    manifest = json.loads(path.read_text())
    manifest.update(engine='isaaclab', scene_identity={'revision': 'wrong'}, dataset_id='foreign',
                    checkpoint_sha256='3' * 64, dataset_mix={'feedback_evaluations': [{'dataset_id': 'foreign'}]})
    path.write_text(json.dumps(manifest))
    row = read_experiment_run(root)
    assert row['outcomes']['success_rate'] == 1.
    assert row['conditions']['checkpoint_sha256'] == '1' * 64
    assert row['conditions']['dataset_identity']['dataset_id'] == 'training'
    assert row['conditions']['mix'] is None
    pair, = compare_experiments([base, row], baseline=base['path'])['comparisons']
    assert pair['success_rate_delta_pp'] is None
    assert {'engine_conflict', 'scene_conflict', 'checkpoint_conflict', 'dataset_conflict'} <= set(pair['incomparable_conditions'])


def test_experiment_comparison_requires_matching_scoring_and_keeps_missing_metrics(tmp_path):
    from robot_learning_workbench.learning.experiment import compare_experiments, read_experiment_run, render_comparison_markdown

    runs = []
    for name, engine, successes in [('a', 'mujoco', 2), ('b', 'mujoco', 3), ('c', 'isaac', 4)]:
        folder = _comparison_fixture(tmp_path/name, successes, engine=engine, task='red to cup')
        runs.append(read_experiment_run(folder))
    report = compare_experiments(runs, baseline=runs[0]['path'])
    assert report['comparisons'][0]['success_rate_delta_pp'] == 25.
    assert report['comparisons'][1]['success_rate_delta_pp'] is None
    assert report['runs'][0]['performance']['peak_vram_mb'] is None
    assert '미측정' in render_comparison_markdown(report)
    evaluation = {'dataset_id': 'seen-eval', 'metadata_sha256': 'f' * 64}
    runs[1]['conditions'].update(evaluation_identity=evaluation, mix={'feedback_evaluations': [evaluation]})
    report = compare_experiments(runs, baseline=runs[0]['path'])
    assert report['runs'][1]['evaluation_use'] == 'feedback_retest'
    assert report['comparisons'][0]['success_rate_delta_pp'] is None


    # B used A for feedback. Neither evaluated its own feedback set.
    runs[0]['conditions']['evaluation_identity'] = evaluation
    runs[1]['conditions']['evaluation_identity'] = {'dataset_id':'fresh', 'metadata_sha256':'a'*64}
    runs[2]['conditions']['engine'] = 'mujoco'
    for baseline, candidate in [(0, 1), (1, 0)]:
        report = compare_experiments(runs, baseline=runs[baseline]['path'])
        pair = next(row for row in report['comparisons'] if row['run'] == runs[candidate]['path'])
        assert pair['incomparable_conditions'] == ['feedback_retest']
        assert not pair['outcome_comparable'] and pair['success_rate_delta_pp'] is None
        assert report['runs'][candidate]['outcomes']['success_rate'] == (2+candidate)/4
    assert report['comparisons'][1]['success_rate_delta_pp'] == 25.


def _comparison_fixture(root, successes=1, *, attempts=4, cancelled=0, engine='mujoco', task='pick red', latest=None):
    from test_native_dataset import episode
    with native.NativeRun(root, dict(stage='simulation_evaluation', seed=1, engine=engine)) as run:
        segment = run.segment('rollout')
        for index in range(attempts):
            claim = run.claim_attempt(segment)
            status = 'success' if index < successes else 'cancelled' if index >= attempts - cancelled else 'failure'
            eid = f'e{index}' if status != 'cancelled' else None
            if eid:
                sample = episode()
                sample.success = status == 'success'
                segment.write_episode(sample, episode_id=eid)
            segment.record_attempt(claim, status=status, episode_id=eid,
                                   diagnostics=latest if index == attempts - 1 else None)
        segment.commit()
    native.atomic_json(root/'experiment_manifest.json', dict(stage='simulation_evaluation', engine=engine,
                       scene_revision='scene', evaluation_protocol={'task': task, 'success': {'name': 'placed'}}))
    return root


def test_expert_collection_cannot_supply_an_independent_evaluation_score(tmp_path):
    from robot_learning_workbench.learning.experiment import auto_compare_evaluation, compare_saved_runs
    from robot_learning_workbench.results import comparison_choices

    root = tmp_path/'evaluation'
    correction = _evaluation_run(root/'correction', expert_round=2)
    successor = _evaluation_run(root/'successor', policy_sha='2'*64)
    manifest = successor/'experiment_manifest.json'
    native.atomic_json(manifest, {**native.read_json(manifest), 'input_checkpoint_sha256':'1'*64})
    assert native.read_json(correction/'experiment_manifest.json')['expert_round'] == 2
    assert all(item['path'] != str(correction) for item in comparison_choices(tmp_path, [correction]))
    assert auto_compare_evaluation(tmp_path, successor)['report'] is None
    report = compare_saved_runs([correction,successor],baseline=successor)
    excluded = next(run for run in report['runs'] if run['path'] == str(correction))
    assert '교정' in excluded['error'] and excluded['outcomes'] is None
    assert report['comparisons'][0]['success_rate_delta_pp'] is None


def test_auto_comparison_matches_parent_not_previous_path_and_pins_selection(tmp_path, monkeypatch):
    from robot_learning_workbench.learning import experiment

    workspace = tmp_path/'evaluation'
    workspace.mkdir()
    before = _comparison_fixture(workspace/'parent')
    after = _comparison_fixture(workspace/'current', 3)
    unrelated = _comparison_fixture(workspace/'latest', 2)

    def update(path, **changes):
        manifest = path/'experiment_manifest.json'
        native.atomic_json(manifest, {**native.read_json(manifest), **changes})

    def compare(**options):
        return experiment.auto_compare_evaluation(tmp_path, after, **options)

    update(before, checkpoint_sha256='a'*64)
    update(unrelated, checkpoint_sha256='c'*64)
    update(after, checkpoint_sha256='b'*64, previous_checkpoint=str(unrelated))
    assert compare()['report'] is None
    update(after, input_checkpoint_sha256='a'*64)
    opened = []
    original = experiment.read_comparison_run

    def observe(path, **kwargs):
        opened.append(str(path))
        return original(path, **kwargs)

    monkeypatch.setattr(experiment, 'read_comparison_run', observe)
    first = compare()
    assert first['status'] == 'compared' and first['report']['baseline'] == str(before)
    assert first['report']['comparisons'][0]['success_rate_delta_pp'] == 50
    assert sorted(opened) == sorted(map(str, (before, after)))
    stale = compare(expected_run_id='different')
    assert stale['status'] == 'unavailable' and not stale['current']
    assert compare(expected=first['current'])['report'] == first['report']
    twin = _comparison_fixture(workspace/'other', 2)
    update(twin, checkpoint_sha256='a'*64)
    multiple = compare()
    assert multiple['status'] == 'choose' and multiple['report'] is None
    picked = next(row for row in multiple['candidates'] if row['path'] == str(twin))
    assert compare(baseline=picked)['report']['comparisons'][0]['success_rate_delta_pp'] == 25
    assert compare(baseline=first['current'])['report'] is None
    twin.rename(tmp_path/'old')
    update(_comparison_fixture(twin, engine='isaac'), checkpoint_sha256='a'*64)
    assert compare(baseline=picked)['status'] == 'unavailable'
    assert compare()['report']['baseline'] == str(before)
    before.rename(tmp_path/'moved')
    blocked = compare()['report']['comparisons'][0]
    assert 'engine' in blocked['incomparable_conditions'] and blocked['success_rate_delta_pp'] is None
    update(after, input_checkpoint_sha256='x'*64)
    assert compare(expected=first['current'])['status'] == 'unavailable'
    assert compare()['report'] is None


@pytest.mark.parametrize('explicit_parent', [True, False])
def test_auto_compare_preserves_feedback_recorded_only_in_seal(tmp_path, explicit_parent):
    from robot_learning_workbench.learning.experiment import auto_compare_evaluation

    source = _evaluation_run(tmp_path / "evaluation/A", outcomes=("failure",))
    train = tmp_path / "policy/train"
    folder = train / "checkpoints/20"
    folder.mkdir(parents=True)
    seal = dict(
        complete=True, step=20,
        dataset_identity={"dataset_id": "training", "metadata_sha256": "2" * 64},
        training_lineage=dict(
            input_checkpoint_sha256="1" * 64,
            feedback_history_status="recorded",
            feedback_evaluations=[vars(load_catalog(source).identity)],
        ),
    )
    sha = native.digest(seal)
    native.atomic_json(folder / "workbench-checkpoint.json", seal)
    native.atomic_json(train / "training-result.json", {
        "checkpoints": [dict(path=str(folder), sha256=sha, step=20)]
    })
    child = _evaluation_run(tmp_path / "evaluation/B", policy_sha=sha)
    file = child / "experiment_manifest.json"
    manifest = native.read_json(file)
    for key in ("input_checkpoint_sha256", "dataset_mix"):
        manifest.pop(key, None)
    native.atomic_json(file, manifest)
    if explicit_parent:
        native.atomic_json(file, dict(manifest, input_checkpoint_sha256='1'*64))
    offer = auto_compare_evaluation(tmp_path, child)
    report = offer["report"]
    assert report["baseline"] == str(source)
    pair = report["comparisons"][0]
    assert "feedback_retest" in pair["incomparable_conditions"]
    assert pair["outcome_comparable"] is False
    assert pair["success_rate_delta_pp"] is None

    assert [entry['path'] for entry in offer['evidence']] == [str(train)]
    reopened = execute(dict(operation='compare_runs', arguments=dict(
        items=[*offer['candidates'], offer['current'], *offer['evidence']], baseline=str(source))))
    assert reopened['comparisons'][0] == pair
    reverse = auto_compare_evaluation(tmp_path, source, baseline=offer['current'])['report']
    assert reverse['comparisons'][0]['incomparable_conditions'] == ['feedback_retest']
    assert reverse['comparisons'][0]['success_rate_delta_pp'] is None


def test_sibling_step_feedback_cannot_contaminate_earlier_checkpoint(tmp_path):
    from robot_learning_workbench.learning.experiment import auto_compare_evaluation, compare_saved_runs

    source = _evaluation_run(tmp_path/'evaluation/A', outcomes=('failure',))
    train = tmp_path/'policy/train'
    entries = []
    for step in (10, 20):
        folder = train/f'checkpoints/{step}'
        folder.mkdir(parents=True)
        seal = dict(complete=True, step=step, dataset_identity=dict(dataset_id='training', metadata_sha256='2'*64),
                    training_lineage=dict(input_checkpoint_sha256='1'*64, feedback_history_status='recorded',
                                          feedback_evaluations=[]))
        native.atomic_json(folder/'workbench-checkpoint.json', seal)
        entries.append(dict(path=str(folder), sha256=native.digest(seal), step=step))
    native.atomic_json(train/'training-result.json', dict(checkpoints=entries))
    native.atomic_json(train/'experiment_manifest.json', dict(
        stage='train', dataset_id='training', dataset_metadata_sha256='2'*64,
        checkpoint_path=str(folder), checkpoint_sha256=entries[-1]['sha256'],
        dataset_mix={'feedback_evaluations':[vars(load_catalog(source).identity)]}))
    child = _evaluation_run(tmp_path/'evaluation/B', policy_sha=entries[0]['sha256'])
    manifest = child/'experiment_manifest.json'
    native.atomic_json(manifest, dict(native.read_json(manifest), input_checkpoint_sha256='1'*64))
    for report in (auto_compare_evaluation(tmp_path, child)['report'],
                   compare_saved_runs([source, child, train], baseline=source)):
        assert report['comparisons'][0]['success_rate_delta_pp'] == 100


def test_invalid_step_history_is_isolated_to_training_row(tmp_path):
    from robot_learning_workbench.learning.experiment import compare_saved_runs

    train = tmp_path/'train'
    folder = train/'checkpoints/20'
    folder.mkdir(parents=True)
    seal = dict(complete=True, step=20, dataset_identity=dict(dataset_id='training', metadata_sha256='2'*64),
                training_lineage=dict(feedback_evaluations=[{}]))
    sha = native.digest(seal)
    native.atomic_json(folder/'workbench-checkpoint.json', seal)
    native.atomic_json(train/'training-result.json', dict(checkpoints=[dict(path=str(folder), sha256=sha, step=20)]))
    child = _evaluation_run(tmp_path/'evaluation/B', policy_sha=sha)
    rows = compare_saved_runs([child, train], baseline=child)['runs']
    assert rows[0]['outcomes']['success_rate'] == 1
    assert rows[1]['availability'] == 'unreadable'


def test_manual_compare_separates_relabelled_copy_from_independent_eval(tmp_path):
    import shutil
    from robot_learning_workbench.data.real_evaluation import save_manual_label
    from robot_learning_workbench.learning.experiment import compare_saved_runs

    a = _evaluation_run(tmp_path / "A", real=True, outcomes=("drop_failure",))
    b = shutil.copytree(a, tmp_path / "B")
    save_manual_label(b, "e0", outcome="success", expected_version=1)
    c = _evaluation_run(tmp_path / "C", real=True, outcomes=("success",))
    assert load_catalog(a).identity == load_catalog(b).identity
    for left, right in ((a, b), (b, a)):
        pair = compare_saved_runs([left, right], baseline=left)["comparisons"][0]
        assert "same_evaluation" in pair["incomparable_conditions"]
        assert pair["success_rate_delta_pp"] is None
    normal = compare_saved_runs([a, c], baseline=a)["comparisons"][0]
    assert normal["success_rate_delta_pp"] == 100


def test_auto_comparison_requires_a_sealed_training_match_and_preserves_feedback(tmp_path):
    from robot_learning_workbench.learning.experiment import auto_compare_evaluation

    source = _evaluation_run(tmp_path/'evaluation/parent', outcomes=('failure',))
    train = tmp_path/'policy/train'
    folder = train/'checkpoints/20'
    folder.mkdir(parents=True)
    dataset = dict(dataset_id='training', metadata_sha256='2'*64)
    seal = dict(complete=True, dataset_identity=dataset, step=20,
                training_lineage=dict(input_checkpoint_sha256='1'*64))
    sha = native.digest(seal)
    evaluation = _evaluation_run(tmp_path/'evaluation/child', policy_sha=sha)
    path = evaluation/'experiment_manifest.json'
    manifest = native.read_json(path)
    manifest.pop('input_checkpoint_sha256')
    native.atomic_json(path, manifest)
    native.atomic_json(train/'training-result.json',
                       dict(checkpoints=[dict(path=str(folder), sha256=sha, step=20)]))
    native.atomic_json(train/'experiment_manifest.json', dict(
        stage='train', dataset_id='training', dataset_metadata_sha256='2'*64,
        checkpoint_path=str(folder), checkpoint_sha256=sha, input_checkpoint_sha256='1'*64,
        dataset_mix={'feedback_evaluations': [vars(load_catalog(source).identity)]}))
    assert auto_compare_evaluation(tmp_path, evaluation)['report'] is None
    native.atomic_json(folder/'workbench-checkpoint.json', seal)
    offer = auto_compare_evaluation(tmp_path, evaluation)
    report = offer['report']
    assert report['baseline'] == str(source)
    assert [r['path'] for r in report['runs']] == [str(source), str(evaluation)]
    assert [r['path'] for r in offer['evidence']] == [str(train)]
    reopened = execute({'operation':'compare_runs', 'arguments':{
        'items':[*offer['candidates'], offer['current'], *offer['evidence']], 'baseline':str(source)}})
    assert report['comparisons'][0] == reopened['comparisons'][0]
    assert report['comparisons'][0]['incomparable_conditions'] == ['feedback_retest']
    assert report['comparisons'][0]['success_rate_delta_pp'] is None
    copy_root = tmp_path/'policy/z-copy'
    copy_step = copy_root/'checkpoints/20'
    copy_step.mkdir(parents=True)
    native.atomic_json(copy_step/'workbench-checkpoint.json', seal)
    native.atomic_json(copy_root/'training-result.json',
                       dict(checkpoints=[dict(path=str(copy_step), sha256=sha, step=20)]))
    original = native.read_json(train/'experiment_manifest.json')
    native.atomic_json(copy_root/'experiment_manifest.json', dict(original, checkpoint_path=str(copy_step),
                                                                 dataset_mix=None))
    assert auto_compare_evaluation(tmp_path, evaluation)['report'] is None
    # A known parent resolves the baseline, not the conflicting history. Keep every proven use.
    native.atomic_json(path, dict(manifest, input_checkpoint_sha256='1'*64))
    pair, = auto_compare_evaluation(tmp_path, evaluation)['report']['comparisons']
    assert pair['incomparable_conditions'] == ['feedback_retest']
    assert pair['success_rate_delta_pp'] is None
    native.atomic_json(path, manifest)
    copy_root.rename(tmp_path/'archive')
    native.atomic_json(folder/'workbench-checkpoint.json', dict(seal, step=21))
    assert auto_compare_evaluation(tmp_path, evaluation)['report'] is None
    native.atomic_json(path, dict(manifest, input_checkpoint_sha256='1'*64))
    report = auto_compare_evaluation(tmp_path, evaluation)['report']
    assert report['comparisons'][0]['success_rate_delta_pp'] == 100


@pytest.mark.parametrize('key,reason', [('task_instruction', 'task_conflict'), ('success_function', 'success_conflict')])
def test_native_sim_checks_last_attempt_even_if_summary_disagrees(tmp_path, key, reason):
    from robot_learning_workbench.learning.experiment import compare_experiments, read_experiment_run

    first = _comparison_fixture(tmp_path/'first')
    for conflict in (False, True):
        detail = {'task_instruction': 'pick red', 'success_function': 'placed'}
        if conflict:
            detail[key] = 'different'
        second = _comparison_fixture(tmp_path/str(conflict), 2, latest=detail)
        native.atomic_json(second/'evaluation-summary.json', {'attempts': 4, 'successes': 4})
        rows = [read_experiment_run(root) for root in (first, second)]
        delta, = compare_experiments(rows, baseline=str(first))['comparisons']
        assert rows[1]['outcomes']['success_rate'] == .5
        assert delta['success_rate_delta_pp'] == (None if conflict else 25.)
        assert (reason in delta['incomparable_conditions']) == conflict


def test_feedback_link_needs_checkpoint_evidence_not_matching_path(tmp_path):
    from robot_learning_workbench.learning.experiment import compare_experiments, read_experiment_run

    a, b = [_comparison_fixture(tmp_path/name, n) for n, name in enumerate(('a', 'b'), 1)]
    original, candidate = map(read_experiment_run, (a, b))
    train = tmp_path/'training'
    train.mkdir()
    seen = {'dataset_id': 'evaluation-A', 'metadata_sha256': 'a'*64}
    original['conditions']['evaluation_identity'] = seen
    saved = dict(stage='train', dataset_id='data', dataset_metadata_sha256='b'*64,
                 checkpoint_path=str(train/'checkpoints/100'), checkpoint_sha256='c'*64,
                 dataset_mix={'feedback_evaluations': [seen]})
    (train/'experiment_manifest.json').write_text(json.dumps(saved))
    training = read_experiment_run(train)
    candidate['conditions'].update(checkpoint=saved['checkpoint_path'],
                                   dataset_identity=training['conditions']['dataset_identity'])
    for sha, linked in [(None, False), ('d'*64, False), ('c'*64, True)]:
        candidate['conditions']['checkpoint_sha256'] = sha
        report = compare_experiments([original, candidate, training], baseline=str(a))
        assert report['runs'][1]['training_runs'] == ([str(train)] if linked else [])
        delta = report['comparisons'][0]
        assert delta['success_rate_delta_pp'] == (None if linked else 25.)
        assert ('feedback_retest' in delta['incomparable_conditions']) == linked


@pytest.mark.parametrize('benchmark,field', [
    ({'latency_ms': ['bad']}, 'latency_ms'),
    ({'latency_ms': {'model_forward': {'p50': 'fast', 'p95': 12}}}, 'model_forward.p50'),
    ({'latency_ms': {'control_cycle': [2]}}, 'control_cycle'),
    ({'peak_vram_mb': -1}, 'peak_vram_mb'),
    ({'peak_vram_mb': float('inf')}, 'inference_benchmark.json'),
])
def test_compare_keeps_scores_when_benchmark_is_damaged(tmp_path, capsys, benchmark, field):
    from robot_learning_workbench.cli import main

    a = _comparison_fixture(tmp_path/'baseline')
    b = _comparison_fixture(tmp_path/'candidate', 2)
    c = _comparison_fixture(tmp_path/'other', 3)
    good = {'latency_ms': {'model_forward': {'p50': 5, 'p95': 7}}}
    for run, data in ((a, good), (b, benchmark), (c, good)):
        (run/'inference_benchmark.json').write_text(json.dumps(data))
    args = ['compare-runs', str(a), str(b), str(c), '--baseline', str(a)]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert [r['success_rate_delta_pp'] for r in report['comparisons']] == [25., 50.]
    assert report['comparisons'][0]['model_forward_p50_delta_ms'] is None
    assert report['comparisons'][1]['model_forward_p50_delta_ms'] == 0
    row = report['runs'][1]
    assert field in ' '.join(row['warnings'])
    assert row['performance']['peak_vram_mb'] is None
    if field == 'model_forward.p50':
        assert report['comparisons'][0]['model_forward_p95_delta_ms'] == 5
    assert main([*args, '--format', 'md']) == 0
    md = capsys.readouterr().out
    assert field in md and '미측정' in md and '25.000' in md and '50.000' in md


@pytest.mark.parametrize('summary', [dict(attempts=4, successes=4), dict(attempts=4, successes=5)])
def test_compare_isolates_orphan_summary_including_baseline(tmp_path, capsys, summary):
    from robot_learning_workbench.cli import main

    a = _comparison_fixture(tmp_path/'baseline')
    b = tmp_path/'broken'
    b.mkdir()
    native.atomic_json(b/'evaluation-summary.json', summary)
    native.atomic_json(b/'experiment_manifest.json', native.read_json(a/'experiment_manifest.json'))
    c = _comparison_fixture(tmp_path/'other', 2)
    for baseline in (a, b):
        args = ['compare-runs', str(a), str(b), str(c), '--baseline', str(baseline)]
        assert main(args) == 0
        report = json.loads(capsys.readouterr().out)
        assert report['baseline'] == str(baseline)
        assert report['runs'][1]['availability'] == 'unreadable'
        assert report['runs'][1]['outcomes'] is None
        assert report['runs'][2]['outcomes']['success_rate'] == .5
        assert [r['success_rate_delta_pp'] for r in report['comparisons']] == [
            None, 25. if baseline == a else None]
        assert main([*args, '--format', 'md']) == 0
        md = capsys.readouterr().out
        assert '실행 결과 읽기 불가' in md and '2 / 4' in md


def test_comparison_does_not_bind_training_feedback_to_replaced_seal(tmp_path):
    from robot_learning_workbench.learning.experiment import read_comparison_run

    train = tmp_path/'training'
    checkpoint = train/'checkpoints/1'
    checkpoint.mkdir(parents=True)
    dataset = {'dataset_id': 'D', 'metadata_sha256': 'a'*64}
    seal = dict(step=1, complete=True, dataset_identity=dataset, files={'model': '1'*64})
    candidate = dict(path=str(checkpoint), step=1, sha256=native.digest(seal))
    (train/'training-result.json').write_text(json.dumps({'checkpoints': [candidate]}))
    (train/'experiment_manifest.json').write_text(json.dumps(dict(
        stage='train', checkpoint_path=str(checkpoint), checkpoint_sha256=candidate['sha256'],
        dataset_id='D', dataset_metadata_sha256='a'*64,
        dataset_mix={'feedback_evaluations': [{'dataset_id': 'A'}]})))
    path = checkpoint/'workbench-checkpoint.json'
    path.write_text(json.dumps(seal))
    assert read_comparison_run(train)['conditions']['checkpoint_sha256'] == candidate['sha256']
    path.write_text(json.dumps(dict(seal, files={'model': '2'*64})))
    assert read_comparison_run(train)['availability'] == 'unreadable'
    # A legacy path and step are useful display hints but cannot authenticate a different seal.
    manifest = json.loads((train/'experiment_manifest.json').read_text())
    del manifest['checkpoint_sha256'], candidate['sha256']
    (train/'experiment_manifest.json').write_text(json.dumps(manifest))
    (train/'training-result.json').write_text(json.dumps({'checkpoints': [candidate]}))
    assert read_comparison_run(train)['conditions']['checkpoint_sha256'] is None


def test_compare_handles_invalid_nested_training_and_validation_metrics(tmp_path, capsys):
    from robot_learning_workbench.cli import main

    good = _comparison_fixture(tmp_path/'valid')
    invalid = tmp_path/'broken'
    invalid.mkdir()
    (invalid/'training-result.json').write_text('{"checkpoints": ["bad"]}')
    result = tmp_path/'offline'
    result.mkdir()
    (result/'validation.json').write_text('{"mae_rad": [0.1], "rmse_rad": [-2]}')
    args = ['compare-runs', str(good), str(invalid), str(result), '--baseline', str(good)]
    assert main(args) == 0
    run, bad, metrics = json.loads(capsys.readouterr().out)['runs']
    assert run['outcomes']['success_rate'] == .25
    assert bad['availability'] == 'unreadable'
    assert metrics['offline_validation']['mae_rad'] == [.1]
    assert metrics['offline_validation']['rmse_rad'] is None
    assert 'rmse_rad' in ' '.join(metrics['warnings'])
    assert main([*args, '--format', 'md']) == 0
    assert 'MAE [0.1] · RMSE 미측정' in capsys.readouterr().out


def test_legacy_training_identity_without_metadata_hash_is_display_only(tmp_path, capsys):
    from robot_learning_workbench.cli import main

    good = _comparison_fixture(tmp_path/'good')
    root = tmp_path/'legacy'
    folder = root/'checkpoints/1'
    folder.mkdir(parents=True)
    native.atomic_json(root/'training-result.json', {'checkpoints': [{'path': str(folder), 'step': 1}]})
    native.atomic_json(folder/'workbench-checkpoint.json', dict(step=1, complete=True, dataset_identity={'dataset_id': 'D'}))
    args = ['compare-runs', str(good), str(root), '--baseline', str(good)]
    assert main(args) == 0
    row = json.loads(capsys.readouterr().out)['runs'][1]
    assert row['conditions']['dataset_identity'] == {'dataset_id': 'D', 'metadata_sha256': None}
    assert main([*args, '--format', 'md']) == 0
    assert '데이터 D · SHA 미기록' in capsys.readouterr().out


@pytest.mark.parametrize('damage', ['gzip', 'reason'])
def test_compare_isolates_damaged_native_segment(tmp_path, capsys, damage):
    from robot_learning_workbench.cli import main

    good = _comparison_fixture(tmp_path/'good')
    bad = _evaluation_run(tmp_path/'bad', outcomes=('failure', 'failure'))
    segment = next((bad/'segments').glob('*/segment.json.gz'))
    if damage == 'gzip':
        # Reserved DEFLATE block type after an intact gzip header.
        segment.write_bytes(segment.read_bytes()[:10] + b'\x07' * 10)
    else:
        doc = native.read_json(segment)
        for row, category in zip(doc['attempts'], [123, 'drop'], strict=True):
            row['diagnostics']['category'] = category
        native.atomic_json(segment, doc)
    args = ['compare-runs', str(good), str(bad), '--baseline', str(good)]
    assert main(args) == 0
    rows = json.loads(capsys.readouterr().out)['runs']
    assert rows[0]['outcomes']['success_rate'] == .25
    assert rows[1]['availability'] == 'unreadable'
    assert main([*args, '--format', 'md']) == 0
    assert 'run_unavailable' in capsys.readouterr().out


@pytest.mark.parametrize('field', ['dataset_id', 'execution'])
def test_compare_isolates_malformed_native_identity(tmp_path, capsys, field):
    from robot_learning_workbench.cli import main

    good = _comparison_fixture(tmp_path/'good')
    broken = _evaluation_run(tmp_path/'broken')
    path = broken/'run.json'
    record = json.loads(path.read_text())
    record[field] = ['bad']
    path.write_text(json.dumps(record))
    args = ['compare-runs', str(good), str(broken), '--baseline', str(good)]
    assert main(args) == 0
    valid, invalid = json.loads(capsys.readouterr().out)['runs']
    assert valid['outcomes']['success_rate'] == .25
    assert invalid['availability'] == 'unreadable'
    assert main([*args, '--format', 'md']) == 0
    assert 'run_unavailable' in capsys.readouterr().out


def test_compare_reports_preserve_input_seals_and_units(tmp_path, capsys):
    from robot_learning_workbench.cli import main
    from robot_learning_workbench.results import seal_result

    a, b = tmp_path/'a', tmp_path/'b'
    for folder, metrics in [(a, dict(mae=[.5], rmse=[.63], units='unspecified_dataset_units')),
                            (b, dict(mae_rad=[.2], rmse_rad=[.4], units='rad'))]:
        folder.mkdir()
        (folder/'validation.json').write_text(json.dumps(dict(metrics, checkpoint_step=42)))
    before = [seal_result(folder) for folder in (a,b)]
    argv = ['compare-runs', str(a), str(b), '--baseline', str(a)]
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out)['runs'][0]['conditions']['checkpoint_step'] == 42
    alias = tmp_path/'alias'
    alias.symlink_to(b, target_is_directory=True)
    for parent in (a, alias, tmp_path/'workbench_runs'):
        assert main([*argv, '--out', str(parent/'report.md')]) == 2
        assert not (parent/'report.md').exists()
    dest = tmp_path/'report.md'
    assert main([*argv, '--out', str(dest), '--format', 'md']) == 0
    assert 'MAE [0.5] · RMSE [0.63] (단위 미확인)' in dest.read_text()
    assert 'MAE [0.2] · RMSE [0.4] (rad)' in dest.read_text()
    assert [seal_result(folder) for folder in (a,b)] == before


@pytest.mark.parametrize('missing_baseline', [False, True])
def test_compare_runs_cli_keeps_saved_row_when_other_result_is_deleted(tmp_path, capsys, missing_baseline):
    from robot_learning_workbench.cli import main

    good = tmp_path / 'train'
    good.mkdir()
    (good / 'training-result.json').write_text('{"checkpoints": []}')
    missing = tmp_path / 'deleted'
    argv = ['compare-runs', str(good), str(missing), '--baseline', str(missing if missing_baseline else good)]
    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['runs'][0]['stage'] == 'train'
    assert report['runs'][1]['availability'] == 'missing'
    assert report['comparisons'][0]['success_rate_delta_pp'] is None
    assert report['comparisons'][0]['model_forward_p95_delta_ms'] is None
    assert main([*argv, '--format', 'md']) == 0
    assert '실행 결과 누락' in capsys.readouterr().out
    assert not missing.exists()


@pytest.mark.parametrize('command', ['inspect-dataloader', 'triage-dataset'])
def test_read_only_commands_report_missing_inputs_without_recreating(tmp_path, command, capsys):
    from robot_learning_workbench.cli import main

    dataset = tmp_path/'deleted'
    report = tmp_path/'report.json'
    assert main([command, str(dataset), '--out', str(report)]) == 2
    error = json.loads(capsys.readouterr().err)
    assert '누락' in error['message'] and str(dataset) in error['message']
    assert not report.exists()
    assert not dataset.exists()


@pytest.mark.parametrize('call', ['forward', 'microbatch', 'missing', 'model_mismatch', 'input_mismatch'])
def test_trainer_child_checks_actual_accelerator_and_batch_device(monkeypatch, capsys, call):
    import accelerate
    import runpy
    from robot_learning_workbench.learning.train import _checked_launcher, _device_check_marker

    class Trainer:
        device = torch.device('cpu')

        def prepare(self, *objects):
            return objects

    forwarded = []

    class Policy(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.weight = torch.nn.Parameter(torch.empty(1, device='meta' if call == 'model_mismatch' else 'cpu'))

        def forward(self, batch, *, scalar_metrics=True):
            forwarded.append((batch, scalar_metrics))
            return 'fixture'

    batch = {'observation.state': torch.zeros(1, 6, device='meta' if call == 'input_mismatch' else 'cpu')}

    def train(module, run_name):
        assert run_name == '__main__' and module == 'local.trainer'
        model, _ = Trainer().prepare(Policy(), object())
        if call != 'missing':
            for _ in range(2):
                if call == 'microbatch':
                    assert model(batch, scalar_metrics=False) == 'fixture'
                else:
                    assert model.forward(batch) == 'fixture'

    monkeypatch.setattr(accelerate, 'Accelerator', Trainer)
    monkeypatch.setattr(runpy, 'run_module', train)
    monkeypatch.setattr(sys, 'argv', ['launcher', 'cpu', 'local.trainer'])
    if call in ('missing', 'model_mismatch', 'input_mismatch'):
        with pytest.raises(ValueError, match='첫 배치' if call == 'missing' else '정책 장치 불일치'):
            _checked_launcher()
        assert not forwarded and '학습 장치' not in capsys.readouterr().out
        return
    _checked_launcher()
    assert capsys.readouterr().out.count(_device_check_marker('cpu')) == 1
    assert forwarded == [(batch, call != 'microbatch')] * 2
    Trainer.device = torch.device('cuda:0')
    monkeypatch.setattr(sys, 'argv', ['launcher', 'cpu', 'local.trainer'])
    with pytest.raises(ValueError, match='Accelerate 장치 충돌'):
        _checked_launcher()


@pytest.mark.parametrize('available, device', [(False, 'cuda'), (True, 'cuda:1')])
def test_training_rejects_unavailable_cuda_before_launch(monkeypatch, available, device):
    from robot_learning_workbench.learning.policy import check_device
    monkeypatch.delenv('ACCELERATE_USE_CPU', raising=False)
    monkeypatch.setattr(torch.cuda, 'is_available', lambda: available)
    monkeypatch.setattr(torch.cuda, 'device_count', lambda: 1)
    with pytest.raises(ValueError, match='CUDA 장치 .* 사용 불가'):
        check_device(device, {}, training=True)


def test_finetune_feedback_survives_detached_checkpoint_and_blocks_only_related_pairs(tmp_path, training_data, monkeypatch):
    from robot_learning_workbench.learning.experiment import (
        compare_experiments, read_experiment_run, write_experiment_manifest,
    )

    seen = {'dataset_id': 'A', 'metadata_sha256': 'a' * 64}
    shared = {'dataset_id': 'X', 'metadata_sha256': 'b' * 64}
    fresh = {'dataset_id': 'Y', 'metadata_sha256': 'c' * 64}
    metadata = training_data / 'workbench.json'
    base = native.read_json(metadata)

    def publish(name, feedback, parent=None):
        mix = {'feedback_evaluations': feedback}
        metadata.write_text(json.dumps(dict(base, mix={'plan': mix, 'plan_sha256': native.digest(mix)})))
        root = tmp_path / name
        config = _ui_config(training_data, root)
        if parent:
            config['policy']['pretrained_path'] = str(parent / 'pretrained_model')
        plan = _plan(tmp_path, config, mode='finetune' if parent else 'scratch', policy=parent)
        _, requested = training_command(plan)
        parsed = _official_validate(requested, tmp_path / 'input' / name / 'train_config.json', monkeypatch)
        checkpoints = []
        for step in (1, 2):
            folder = _tiny_checkpoint(root / 'checkpoints' / f'{step:06}', parsed, step)
            seal_checkpoint(folder, dataset=training_data, config=requested, recipe_sha256=plan.recipe_sha256)
            checkpoints.append({'path': str(folder), 'step': step})
        manifest = write_experiment_manifest(plan, dataset=load_catalog(training_data),
                                             training_config=requested, checkpoints=checkpoints)
        return folder, manifest

    parent, _ = publish('parent', [seen, shared])
    parent_record = checkpoint_record(parent)
    parent_sha = native.digest(parent_record)
    child, manifest = publish('child', [shared, fresh], parent)
    detached = child.rename(tmp_path / 'detached')
    record = checkpoint_record(detached)
    rows = []
    for name, successes in [('A', 1), ('B', 2), ('independent', 2)]:
        path = _comparison_fixture(tmp_path/name, successes, attempts=2)
        plan = SimpleNamespace(stage='simulation_evaluation', engine='mujoco', output_path=path,
                               resolved_inputs={'policy': {'path': str(detached)}} if name == 'B' else {},
                               input_documents={}, scene_identity={'revision': 'scene'},
                               effective_settings={'execution': {'seed': 1, 'timeout_s': 10, 'task_instruction': 'pick'}},
                               function_bindings={'success': {'name': 'placed'}})
        write_experiment_manifest(plan, policy_record=record if name == 'B' else {})
        row = read_experiment_run(path)
        row['conditions']['evaluation_identity'] = dict(seen, dataset_id=name)
        rows.append(row)
    for baseline, candidate in ((0, 1), (1, 0)):
        report = compare_experiments(rows, baseline=rows[baseline]['path'])
        pair = next(diff for diff in report['comparisons'] if diff['run'] == rows[candidate]['path'])
        assert pair['success_rate_delta_pp'] is None, pair
        assert pair['incomparable_conditions'] == ['feedback_retest']
        assert report['comparisons'][1]['success_rate_delta_pp'] == (50. if baseline == 0 else 0.)
    assert manifest['previous_checkpoint'] == str(child.parent / '000001')
    assert manifest['input_checkpoint_sha256'] == parent_sha
    assert record['dataset_history_complete']
    expected = {k:parent_record[k] for k in ('dataset_identity','dataset_path')}
    assert record['ancestor_datasets'] == ([expected] if record['dataset_identity']!=expected['dataset_identity'] else [])
    assert manifest['checkpoint_sha256'] == native.digest(record)
    assert manifest['dataset_mix']['feedback_evaluations'] == [seen, shared, fresh]
    assert record['training_lineage']['feedback_evaluations'] == [seen, shared, fresh]
    assert rows[1]['conditions']['mix']['feedback_evaluations'] == [seen, shared, fresh]


def test_same_path_manifest_cannot_lend_feedback_to_unverified_checkpoint(tmp_path):
    from robot_learning_workbench.learning.experiment import write_experiment_manifest

    root = tmp_path / 'train'
    folder = root / 'checkpoints/000001'
    folder.mkdir(parents=True)
    old = {'step': 1, 'dataset_identity': {'dataset_id': 'train', 'metadata_sha256': 'c'*64},
           'recipe_sha256': 'b'*64, 'files': {'model': 'd'*64}}
    stale = dict(stage='train', checkpoint_path=str(folder), dataset_metadata_sha256='c'*64,
                 recipe_sha256='b'*64, checkpoint_sha256=native.digest(dict(old, files={'model': 'a'*64})),
                 dataset_mix={'feedback_evaluations': [{'dataset_id': 'seen', 'metadata_sha256': 'e'*64}]})
    (root / 'experiment_manifest.json').write_text(json.dumps(stale))
    plan = SimpleNamespace(stage='offline_validation', output_path=tmp_path,
                           resolved_inputs={'policy': {'path': str(folder)}}, input_documents={},
                           effective_settings={'execution': {}})
    result = write_experiment_manifest(plan, policy_record=old)
    assert not result.get('dataset_mix')
    assert result['feedback_history_status'] == 'unknown'
    stale.update(checkpoint_sha256=native.digest(old), dataset_id='another-dataset')
    (root / 'experiment_manifest.json').write_text(json.dumps(stale))
    assert not write_experiment_manifest(plan, policy_record=old).get('dataset_mix')


def test_legacy_expert_feedback_reaches_scratch_after_mix(tmp_path, monkeypatch):
    from test_mujoco_evaluation import _expert_rollout_fixture
    from robot_learning_workbench.data import lerobot
    from robot_learning_workbench.learning.experiment import training_lineage, write_experiment_manifest
    from robot_learning_workbench.tasks.evaluation import evaluation_execution

    folder = tmp_path/'train/checkpoints/20'
    folder.mkdir(parents=True)
    prior = dict(dataset_id='prior', metadata_sha256='b'*64)
    record = dict(step=20, files={}, dataset_identity=dict(dataset_id='train', metadata_sha256='2'*64))
    origin = dict(stage='train', checkpoint_sha256=native.digest(record), checkpoint_path=str(folder),
                  dataset_id='train', dataset_metadata_sha256='2'*64, dataset_mix={'feedback_evaluations':[prior]})
    path = folder.parents[1]/'experiment_manifest.json'
    path.write_text(json.dumps(origin))
    plan = SimpleNamespace(stage='simulation_evaluation', engine='mujoco', output_path=tmp_path,
        resolved_inputs={'policy':{'path':str(folder)}}, input_documents={}, function_bindings={},
        effective_settings={'execution':dict(expert_round=1, seed=1, episodes=1, task_instruction='pick red cube')})

    def read():
        return evaluation_execution(plan, {'recording':{}}, record)['training_lineage']

    lineage = read()
    manifest = write_experiment_manifest(plan, policy_record=record)
    assert lineage['feedback_evaluations'] == manifest['dataset_mix']['feedback_evaluations'] == [prior]
    assert lineage['feedback_history_status'] == manifest['feedback_history_status'] == 'unknown'
    assert native.digest(record) == origin['checkpoint_sha256']
    for change in (dict(checkpoint_sha256='c'*64), dict(dataset_id='different')):
        path.write_text(json.dumps({**origin, **change}))
        assert read()['feedback_evaluations'] == []
    evaluation = _expert_rollout_fixture(tmp_path/'run', monkeypatch, training_lineage=lineage,
                                         policy_identity=native.digest(record))
    clips = lerobot.export_expert_corrections(evaluation.root, tmp_path/'clips',
                                              expected_identity=vars(evaluation.identity))
    spec = dict(schema_version=1, kind='lerobot_mix', seed=17, sampling={'unit':'source_episode'},
                sources=[dict(id='clips', dataset=str(clips), count=1)], cameras=['side','wrist'],
                output={'directory':'mixed'})
    lerobot.materialize_mix(spec, base_dir=tmp_path)
    scratch = training_lineage(native.load_catalog(tmp_path/'mixed'))
    assert scratch['feedback_evaluations'] == [prior]
    assert scratch['feedback_history_status'] == 'unknown'
    # ID-only legacy evidence is still enough to prevent a retest.
    origin['dataset_mix']['feedback_evaluations'] = [{'dataset_id':'prior'}]
    path.write_text(json.dumps(origin))
    assert read()['feedback_evaluations'] == [{'dataset_id':'prior'}]
    assert read()['feedback_history_status'] == 'unknown'


def test_training_lineage_pins_prepared_parent_across_resume_and_legacy(tmp_path):
    from robot_learning_workbench.learning.experiment import training_lineage

    def catalog(name):
        identity = {'dataset_id': name, 'metadata_sha256': native.digest(name)}
        return SimpleNamespace(metadata={'mix': {'plan': {'feedback_evaluations': [identity]}}}, execution={})

    external = SimpleNamespace(metadata={'fps': 30}, execution={})
    assert training_lineage(external)['feedback_history_status'] == 'unknown'
    seal = tmp_path / 'workbench-checkpoint.json'
    source = training_lineage(catalog('A'))
    assert source['feedback_history_status'] == 'recorded'
    # Model files were verified before the training worker snapshots this seal.
    parent = {'training_lineage': source}
    seal.write_text(json.dumps(parent))
    files = {seal.name: native.file_sha256(seal)}
    child = training_lineage(catalog('B'), parent=tmp_path, resume=True, prepared_files=files)
    assert [row['dataset_id'] for row in child['feedback_evaluations']] == ['A', 'B']
    assert child['input_checkpoint_sha256'] == native.digest(parent)
    seal.write_text('{}')
    with pytest.raises(ValueError, match='checkpoint changed'):
        training_lineage(catalog('B'), parent=tmp_path, prepared_files=files)
    for legacy_files in ({seal.name: native.file_sha256(seal)}, {}):
        partial = training_lineage(catalog('B'), parent=tmp_path, prepared_files=legacy_files)
        assert partial['feedback_history_status'] == 'unknown'
        assert [row['dataset_id'] for row in partial['feedback_evaluations']] == ['B']


def test_external_training_json_defaults_to_local_copy(tmp_path, training_data):
    cfg = _ui_config(training_data, tmp_path / 'out')
    assert cfg['policy'].pop('push_to_hub') is False
    plan = _plan(tmp_path, cfg)
    args, actual = training_command(plan)
    assert 'push_to_hub' not in cfg['policy'] and actual['policy']['push_to_hub'] is False
    frozen = freeze_inputs(plan, args, actual)
    path = Path(next(arg.split('=', 1)[1] for arg in frozen if arg.startswith('--config_path=')))
    assert json.loads(path.read_text())['policy']['push_to_hub'] is False


def test_mixed_verdict_versions_keep_individual_results_and_suppress_all_deltas(tmp_path):
    from robot_learning_workbench.learning.experiment import compare_experiments, read_experiment_run

    paths = [_comparison_fixture(tmp_path/'before'), _comparison_fixture(tmp_path/'after', 2)]
    for version, root in enumerate(paths):
        path = root/'experiment_manifest.json'
        data = json.loads(path.read_text())
        data['evaluation_protocol']['verdict_version'] = f'goal/{version}'
        path.write_text(json.dumps(data))
        (root/'inference_benchmark.json').write_text(json.dumps(
            {'latency_ms': {'model_forward': {'p50': 5 + version, 'p95': 7 + version}}}))
    rows = [read_experiment_run(path) for path in paths]
    result = compare_experiments(rows, baseline=rows[0]['path'])
    assert [row['outcomes']['success_rate'] for row in rows] == [.25, .5]
    pair = result['comparisons'][0]
    assert 'verdict_version' in pair['incomparable_conditions']
    assert pair['success_rate_delta_pp'] is None and pair['model_forward_p50_delta_ms'] is None


def test_offline_validation_ignores_physical_revision_only_and_preserves_leakage_guard(tmp_path, monkeypatch):
    from robot_learning_workbench.learning import validate
    from robot_learning_workbench import recipe
    from test_learning_policy import _live_policy_contract
    current = _live_policy_contract()
    sealed = dict(current, calibration_sha256='e'*64, scene_identity={'revision': 'old'})
    dataset = SimpleNamespace(identity=native.DatasetIdentity(dataset_id='same', metadata_sha256='1'*64))
    plan = SimpleNamespace(effective_settings={'execution': {}}, input_documents={},
                           resolved_inputs={name: {'path': 'unused'} for name in ('policy', 'dataset')})
    record = dict(dataset_path='training', dataset_identity=vars(dataset.identity), control_contract=sealed)
    monkeypatch.setattr(recipe, 'verify_prepared_inputs', lambda p: None)
    monkeypatch.setattr(validate, 'load_catalog', lambda *a, **kw: dataset)
    monkeypatch.setattr(validate, 'control_contract', lambda c: current)
    monkeypatch.setattr(validate, 'load_policy', lambda *a, **kw: (None, None, None, record))
    def run():
        return validate.evaluate(plan, events=None, commands=None)
    with pytest.raises(native.DataError) as error:
        run()
    assert error.value.code == 'DATA_LEAKAGE'
    record['ancestor_datasets'] = [dict(dataset_path='parent',dataset_identity=vars(dataset.identity))]
    child = SimpleNamespace(identity=native.DatasetIdentity(dataset_id='child', metadata_sha256='2'*64))
    record['dataset_identity'] = vars(child.identity)
    monkeypatch.setattr(validate,'load_catalog',lambda path, **kw: child if path=='training' else dataset)
    monkeypatch.setattr(validate,'episode_overlap',lambda *a: 0)
    with pytest.raises(native.DataError) as error:
        run()
    assert error.value.code == 'DATA_LEAKAGE'
    assert not validate.dataset_history_known(dict(record,config=dict(resume=True)))
    sealed['control_hz'] = 60
    with pytest.raises(native.DataError) as error:
        run()
    assert error.value.code == 'POLICY_INCOMPATIBLE'
    plan.effective_settings['execution']['batch_size'] = 2
    with pytest.raises(ValueError, match='batch_size=1'):
        run()
