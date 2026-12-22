"""Offline official fixtures with synthetic recordings and untrained weights."""
import atexit
import copy
import json
import os
import sys
from dataclasses import asdict
from types import SimpleNamespace

import yaml
from functools import lru_cache
from pathlib import Path
import tempfile
import pytest
import numpy as np
from robot_learning_workbench.data import native, lerobot
from robot_learning_workbench.data.native import NativeRun, load_catalog, history, native_api
from robot_learning_workbench.data.video import AsyncVideoWriter
from robot_learning_workbench.recipe import read_recipe, prepare_recipe

TASK = 'Pick the red cube and place it in cup 1.'


def _temporary_root():
    directory = tempfile.TemporaryDirectory(prefix='workbench-policy-fixture-')
    atexit.register(directory.cleanup)
    return Path(directory.name)


@lru_cache(maxsize=None)
def official_datasets(scene_path=None):
    import numpy as np
    from robot_learning_workbench.data import curation, lerobot
    from robot_learning_workbench.data.video import AsyncVideoWriter

    root = _temporary_root()
    media = {}
    for name, offset in [('side', 0), ('wrist', 35)]:
        media[name] = root / f'{name}.mp4'
        writer = AsyncVideoWriter(media[name])
        for value in (30, 80, 130):
            writer.write(np.full((480, 640, 3), value + offset, np.uint8))
        writer.close()
    source = lerobot_dataset_source(root, media=media, scene_path=scene_path)
    view = curation.save_curation(root/'split.json', source, splits={'train': ['ep0'], 'val': ['ep1']})
    return {role: lerobot.materialize(view, root/role, split=role, task='pick red cube')
            for role in ('train', 'val')}


@lru_cache(maxsize=None)
def official_checkpoint(policy_type='act', step=2, *, scene_path=None):
    """The step is a fixture label. No optimizer update or download is performed."""
    import torch
    import draccus
    from lerobot.configs.train import TrainPipelineConfig
    from lerobot.datasets.lerobot_dataset import LeRobotDatasetMetadata
    from lerobot.policies.factory import get_policy_class, make_pre_post_processors
    from lerobot.utils.train_utils import save_training_state
    from robot_learning_workbench.learning.policy import _resolved_request, seal_checkpoint

    root = _temporary_root()
    dataset = official_datasets(scene_path)['train']
    options = (dict(dim_model=32, n_heads=4, dim_feedforward=64, n_encoder_layers=1, n_decoder_layers=1,
                    n_vae_encoder_layers=1, chunk_size=2, n_action_steps=2)
               if policy_type == 'act' else dict(down_dims=[32, 64], diffusion_step_embed_dim=32))
    request = dict(dataset=dict(repo_id='workbench/native', root=str(dataset), video_backend='pyav',
                                use_imagenet_stats=False), output_dir=str(root/'out'),
                   policy=dict(type=policy_type, device='cpu', pretrained_backbone_weights=None,
                               push_to_hub=False, **options), steps=step, batch_size=1,
                   num_workers=0, eval_freq=0, log_freq=1, save_freq=1, wandb=dict(enable=False))
    config = draccus.decode(TrainPipelineConfig, _resolved_request(request, features=True))
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(17)
        policy = get_policy_class(policy_type)(config.policy)
        meta = LeRobotDatasetMetadata(config.dataset.repo_id, root=dataset)
        pre, post = make_pre_post_processors(config.policy, dataset_stats=meta.stats)
        folder = root/'pretrained_model'
        policy.save_pretrained(folder)
        pre.save_pretrained(folder)
        post.save_pretrained(folder)
        config.save_pretrained(folder)
        optimizer = config.optimizer.build(policy.parameters())
        scheduler = config.scheduler.build(optimizer, step) if config.scheduler else None
        save_training_state(root, step, optimizer, scheduler)
    seal_checkpoint(root, dataset=dataset, config=request)
    return root



def episode(frames=3):
    from isaaclab.utils.datasets import EpisodeData
    import torch
    e=EpisodeData();e.data={'actions':torch.arange(frames*7,dtype=torch.float64).reshape(frames,7),'joint_targets':torch.ones((frames,6),dtype=torch.float64),'obs':{'policy':{'joint_pos':torch.zeros((frames,6),dtype=torch.float64)},'timestamp':torch.arange(frames,dtype=torch.float64).reshape(-1,1)/30}}
    e.seed=1047;e.success=True;return e

def execution(stage='datagen'):
    return {'stage':stage,'seed':1047,'scene_identity':{'scene_id':'scene','revision':'v8'},'execution_basis':{'units':'m_rad_s'},'model_config':{},'ik':{'solver':'pinocchio_dls','policy':'best_effort','frame':'robot_base/tool0','joint_order':['a','b','c','d','e'],'parameters':{'damping':.001},'safety':{'max_arm_command_jump_rad':.5},'seed_reference':'measured_model_q'},'max_attempts':10,'target_successes':3,'engine':'mujoco','recording':{'phase':'pre_step','joint_order':['a','b','c','d','e','gripper'],'units':'model_rad'},'robot_model':{'axis':'x'},'active_objects':['cube_red'],'partition':'unpartitioned','rng_policy':'attempt_seed_v1','annotated_input':{'dataset_id':'source'},'source_pool_order':['demo_0']}

@pytest.fixture
def library(tmp_path):
    workspace=tmp_path/'workspace';video=tmp_path/'camera.mp4'
    writer=AsyncVideoWriter(video,width=64,height=48)
    for value in (30,60,90,120):writer.write(np.full((48,64,3),value,np.uint8))
    writer.close();paths={}
    for stage in ('source','annotation','datagen'):
        with native.NativeRun(workspace/stage/('my-'+stage),execution(stage))as run:
            segment=run.segment('one');segment.write_episode(episode(4),episode_id='source-11' if stage=='source' else 'episode-1',
                metadata={'success_source':'recording_only'if stage=='source'else'physical_task'},media={'side':video,'wrist':video});segment.commit()
        paths[stage]=run.root
    paths['lerobot']=lerobot.materialize(paths['source'],workspace/'dataset'/'official',task='Pick the red cube')
    return workspace,paths


@pytest.fixture
def video_source(tmp_path):
    from robot_learning_workbench.data.video import AsyncVideoWriter
    video=tmp_path/'camera.mp4';writer=AsyncVideoWriter(video,width=64,height=48)
    for i in range(6):writer.write(np.full((48,64,3),i*30,np.uint8))
    writer.close()
    with native.NativeRun(tmp_path/'source',execution()) as run:
        segment=run.segment('one');segment.write_episode(episode(6),episode_id='e0',media={'side':video});segment.commit()
    return native.load_catalog(run.root)


def labelled_execution(task):
    from robot_learning_workbench.robot.calibration import JOINTS
    settings=execution('source');settings.update(single_task=task,execution_basis={'units':'m_rad_s','cameras':{'side':{},'wrist':{}}})
    settings['recording'].update(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30)
    return settings


def lerobot_dataset_source(tmp_path,name='source',engine='mujoco',dtype='float64',episode_metadata=None,media=None,scene_path=None):
    import torch
    # Declared synthetic numerical fixture, not a physical robot/simulation trial.
    meta = dict(labelled_execution(None), engine=engine)
    if scene_path:
        from dataclasses import asdict
        from types import SimpleNamespace
        from scene_contract.package import load_scene
        from scene_contract.so101 import execution_urdf
        from robot_learning_workbench.data.control_contract import execution_semantics, kinematic_model

        scene = load_scene(scene_path)
        meta.update(scene_identity=asdict(scene.identity), robot_model=kinematic_model(execution_urdf(scene)),
                    execution_basis=execution_semantics(SimpleNamespace(scene=scene, resolved_inputs={}, stage='source')))
    with native.NativeRun(tmp_path/name,meta) as run:
        seg=run.segment('batch')
        for i in range(2):
            e=native.native_api()[0]();q=np.arange(18,dtype=dtype).reshape(3,6)/100+i
            e.data={'actions':torch.zeros((3,7),dtype=torch.float64),'obs':{'policy':{'joint_pos':torch.from_numpy(q)},'timestamp':torch.arange(3,dtype=torch.float64).reshape(-1,1)/30},'joint_targets':torch.from_numpy(q.astype('float64')+.25),'states':{'joint_pos':torch.from_numpy(q+10)},'ik':{'applied_joint_rad':torch.from_numpy(q+.5)}}
            metadata = episode_metadata if episode_metadata is not None else {
                'source_lineage': {'dataset': {'dataset_id': f'fixture-{name}'}, 'episode_id': f'source-{i}'}}
            e.success=True;seg.write_episode(e,episode_id='ep'+str(i),metadata=metadata,media=media)
        seg.commit()
    return native.load_catalog(run.root)


def _three_frame_video(root):
    video = root / 'video.mp4'
    writer = AsyncVideoWriter(video, width=64, height=48)
    for value in (40, 80, 120):
        writer.write(np.full((48, 64, 3), value, np.uint8))
    writer.close()
    return video


def validation(tmp_path,policy,meaning=None):
    inputs={'policy':str(policy),'dataset':str(official_datasets()['val'])}
    if meaning is not None:
        p=tmp_path/'meaning.json';p.write_text(json.dumps(meaning));inputs['policy_contract']=str(p)
    path=tmp_path/'recipe.yaml';path.write_text(yaml.safe_dump(dict(schema_version=1,stage='offline_validation',inputs=inputs,execution={'max_batches':1},output={'directory':str(tmp_path/'out')})))
    return prepare_recipe(read_recipe(path))


def official(tmp_path):
    p=tmp_path/'external';p.mkdir()
    for source in (official_checkpoint()/'pretrained_model').iterdir():
        if source.is_file():os.link(source,p/source.name)
    return p


def _live_policy_contract():
    from robot_learning_workbench.data.recording import policy_joint_contract

    return dict(schema_version=1, scene_identity={'scene_id': 'fixture', 'revision': 'r1'},
                execution_basis={'units':'m_rad_s'}, robot_model={'joint':'fixture'},
                pose_frame='robot_base', control_hz=30, policy_tensor_dtype='float32',
                cameras={name: dict(color='rgb', fps=30., shape=[480, 640, 3]) for name in ('side', 'wrist')},
                **policy_joint_contract())


def _bind_test_coordinates(monkeypatch, contract):
    from robot_learning_workbench.data import control_contract
    monkeypatch.setattr(control_contract, 'kinematic_model', lambda _: contract['robot_model'])
    monkeypatch.setattr(control_contract, 'execution_semantics', lambda _: contract['execution_basis'])


def _ui_config(dataset,output):
    from robot_learning_workbench.ui.operations import execute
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


def config(output):
    return dict(dataset={'repo_id':'workbench/native','root':str(official_datasets()['train']),'video_backend':'pyav','use_imagenet_stats':False},output_dir=str(output),policy={'type':'act','device':'cuda','push_to_hub':False,'pretrained_backbone_weights':None},steps=2,batch_size=1,num_workers=0,eval_freq=0,log_freq=1,save_freq=1,wandb={'enable':False})


def _evaluation_run(root, *, task='pick red', real=False, outcomes=('success',), expert_round=None,
                    max_frames=60, timeout_s=10, profile='a', device='cpu', policy_sha='1' * 64):
    from robot_learning_workbench.data.real_evaluation import save_manual_label
    from robot_learning_workbench.learning.experiment import write_experiment_manifest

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
        correction = {'enabled': True, 'coefficients': {'scale':profile}}
    else:
        bindings['success'] = {'name': 'pick_place.success'}
        options.update(seed=cfg['seed'])
        cfg.update(source_functions=bindings, placements={}, max_steps=timeout_s * 30,
                   evaluation_contract='sim', policy_identity=policy_sha,
                   policy_training_dataset={'dataset_id': 'training'})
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

    with native.resume_to(previous, root, load_catalog(previous).execution) as owner:
        segment = owner.segment('continuation-' + root.name)
        claim = owner.claim_attempt(segment)
        segment.write_episode(episode(), episode_id=root.name)
        segment.record_attempt(claim, status='success', episode_id=root.name, diagnostics={'task_instruction': 'pick red'})
        segment.commit()
    (root / 'experiment_manifest.json').write_bytes((previous / 'experiment_manifest.json').read_bytes())
    return root


def _comparison_fixture(root, successes=1, *, attempts=4, cancelled=0, engine='mujoco', task='pick red', latest=None):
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


def ancestor(episode_id):
    return {'dataset': {'dataset_id': 'source-A'}, 'episode_id': episode_id}


def dataset(root,stage='source', *, count=3):
    with native.NativeRun(root,execution(stage))as owner:
        segment=owner.segment('one')
        for i in range(count):segment.write_episode(episode(6),episode_id='e'+str(i))
        segment.commit()
    return native.load_catalog(root)


def target_batch(tmp_path, *, positions=(-.09, .09)):
    from authoring_fixture import inputs, source_doc, targeted_scene
    from robot_learning_workbench.data.placement_coverage import read_eval_starts

    scene = targeted_scene(tmp_path)
    inputs(tmp_path, scene, 'mujoco', None)
    doc = source_doc(tmp_path, stage='datagen', inputs=dict(scene='scene/scene.json', dataset='annotation'),
        functions={'acceptance': {'function': 'pick_place.v8_datagen', 'params': {'object': 'cube_red', 'target': 'cup'}}},
        objects={'cube_red': {'placement': {'function': 'placement.random_xy', 'params': {
            'frame': 'workspace', 'support': 'marker_top', 'rules': 'collision_contact',
            'bounds_m': [[-.1, -.1], [.1, .1]]}}}},
        execution=dict(seed=17, num_episodes=1, max_attempts=4))
    cfg = dict(execution('simulation_evaluation'), scene_identity=asdict(scene.identity),
               source_functions={'success': {'name': 'pick_place.success'}}, placements={}, max_steps=300,
               evaluation_contract='sim', policy_identity='1' * 64,
               policy_training_dataset={'dataset_id': 'training'})
    root = target_evaluation(tmp_path / 'evaluation', cfg, positions)
    starts = read_eval_starts(root, scene, object_id='cube_red', frame='workspace')
    return dict(source=root, scene=scene.root / 'scene.json', template=doc.path,
                object_id='cube_red', frame='workspace', bins=2, bounds_m=[[-.1, -.1], [.1, .1]],
                destination=tmp_path / 'target.yaml', output_root=tmp_path / 'datagen',
                task_modules=Path(__file__).parents[1] / 'task_modules.yaml',
                expected_identity=starts['dataset_identity'], expected_label_version=0,
                expected_starts=starts['rows'],
                regions=[dict(cell=[0, 0], radius_m=.02), dict(cell=[1, 1], radius_m=.03,
                                                           num_episodes=3, max_attempts=8)])


def target_evaluation(root, cfg, positions, *, successes=()):
    import torch

    with NativeRun(root, cfg) as run:
        segment = run.segment('grid')
        for index, x in enumerate(positions):
            claim = run.claim_attempt(segment)
            sample = episode(3)
            sample.success = index in successes
            sample.data['initial_state'] = {'rigid_object': {'cube_red': {
                'root_pose': torch.tensor([[x, x, .1, 1., 0., 0., 0.]], dtype=torch.float64)}}}
            key = f'episode-{index}'
            category = 'task_success' if sample.success else 'max_steps'
            segment.write_episode(sample, episode_id=key, metadata={'category': category})
            segment.record_attempt(claim, status='success' if sample.success else 'failure',
                                   episode_id=key, diagnostics={'task_instruction': 'pick red'})
        segment.commit()
    return root


def _write_native(path,execution,*,metadata=None,media=None):
    import torch
    with native.NativeRun(path,copy.deepcopy(execution))as owner:
        for number in range(2):
            segment=owner.segment('batch-'+str(number));claim=owner.claim_attempt(segment)
            episode=native.native_api()[0]()
            q=torch.arange(18,dtype=torch.float64).reshape(3,6)/100+number
            episode.data={'actions':torch.zeros((3,7),dtype=torch.float64),
                'obs':{'policy':{'joint_pos':q},'timestamp':torch.arange(3,dtype=torch.float64).reshape(-1,1)/30},
                'joint_targets':q+.25}
            episode.success=True;identifier='ep'+str(number)
            segment.write_episode(episode,episode_id=identifier,metadata=metadata,media=media)
            segment.record_attempt(claim,status='success',episode_id=identifier);segment.commit()
    return native.load_catalog(path)


def _mix_fixture(root, *, target_feedback=None):
    video = _three_frame_video(root)
    settings = labelled_execution(TASK)
    if target_feedback is not None:
        settings.update(stage='datagen', target_feedback=target_feedback)
    with NativeRun(root / 'native', settings) as run:
        segment = run.segment('one')
        segment.write_episode(episode(3), episode_id='demo', media={'side': video})
        segment.commit()
    return dict(schema_version=1, kind='lerobot_mix', seed=42, sampling={'unit': 'source_episode'},
                sources=[dict(id='base', dataset=str(run.root), count=1)],
                cameras=['side'], output={'directory': str(root / 'mixed')})


def dataset_append_execution():
    return dict(stage='source',engine='mujoco',scene_identity={'revision':'r'},robot_model={'joint':'model'},execution_basis={'units':'m_rad_s'},model_config={},seed=7,recording={'joint_order':['q'],'position_target_policy':'saturation_inward_v1'},active_objects=['cube'],partition='unpartitioned',rng_policy='source_base_seed_plus_attempt_minus_one',episodes=2)


def add(owner):
    import torch
    number=max((r['attempt'] for r in history(owner.root)),default=0)+1
    segment=owner.segment('source-'+str(number));claim=owner.claim_attempt(segment);ep=native_api()[0]();ep.data={'actions':torch.zeros((2,7))};ep.success=True
    segment.write_episode(ep,episode_id='source-'+str(number));segment.record_attempt(claim,status='success',episode_id='source-'+str(number));segment.commit()


def recorded_continuation(tmp_path, engine):
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench.recipe import _plain

    cfg = dict(dataset_append_execution(), engine=engine, model_config={})
    cfg['recording'].update(joint_order=list(JOINTS), units='m_rad_s', pose_frame='robot_base',
                            observation_phase='pre_step', task_phase='post_step', fps=30, resolution=[640,480])
    source, previous = tmp_path/'stream', tmp_path/'first'
    with NativeRun(source, cfg) as owner:
        add(owner)
        add(owner)
    first = dict(cfg, source_stream_identity=_plain(load_catalog(source).identity),
                 source_input_kind='recorded_target_stream')
    with NativeRun(previous, first) as owner:
        add(owner)
    plan = SimpleNamespace(stage='source', scene=None, output_path=tmp_path/'next',
                           effective_settings={'execution':{'num_episodes':2,'num_envs':2}},
                           resolved_inputs={'resume_dataset':{'path':str(previous)},'source_dataset':{'path':str(source)}})
    return plan, cfg
