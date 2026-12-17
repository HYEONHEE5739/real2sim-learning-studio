"""Learning policy contracts and regressions."""

import hashlib
import json
import numpy as np
import os
import pytest
import shutil
import torch
import yaml

from checkpoint_fixture import official_checkpoint
from dataclasses import asdict, replace
from importlib.util import find_spec
from lerobot.configs.policies import PreTrainedConfig
from lerobot.configs.types import FeatureType, PolicyFeature
from pathlib import Path
from robot_learning_workbench.data import lerobot, native
from robot_learning_workbench.data.native import file_sha256
from robot_learning_workbench.learning import policy, train
from robot_learning_workbench.learning.policy import (
    fork_policy_bundle,
    load_policy,
    observation_batch,
)
from robot_learning_workbench.recipe import prepare_recipe, read_recipe, verify_prepared_inputs
from robot_learning_workbench.robot.calibration import JOINTS
from threading import Lock
from types import SimpleNamespace, SimpleNamespace as NS


# Joint data contract

def test_inspector_applies_local_act_processor_once(tmp_path):
    from lerobot.policies.act.configuration_act import ACTConfig
    from lerobot.policies.act.processor_act import make_act_pre_post_processors
    from robot_learning_workbench.data.lerobot import materialize
    from robot_learning_workbench.learning.validate import inspect_dataloader
    from test_dataset_publication import video_source

    dataset = materialize(video_source.__wrapped__(tmp_path), tmp_path / 'official', task='pick')
    checkpoint = tmp_path / 'local_act'
    checkpoint.mkdir()
    state = 'observation.state'
    side = 'observation.images.side'
    cfg = ACTConfig(device='cpu', chunk_size=3, n_action_steps=3,
                    input_features={state: PolicyFeature(FeatureType.STATE, (6,)),
                                    side: PolicyFeature(FeatureType.VISUAL, (3, 48, 64))},
                    output_features={'action': PolicyFeature(FeatureType.ACTION, (6,))})
    cfg.save_pretrained(checkpoint)
    stats = {state: dict(mean=torch.full((6,), 2.), std=torch.full((6,), 2.)),
             'action': dict(mean=torch.zeros(6), std=torch.ones(6)),
             side: dict(mean=torch.full((3, 1, 1), .5), std=torch.full((3, 1, 1), .25))}
    pre, _ = make_act_pre_post_processors(cfg, stats)
    pre.save_pretrained(checkpoint, config_filename='policy_preprocessor.json')
    report = inspect_dataloader(dataset, checkpoint=checkpoint, samples=3)
    assert report['alignment']['offsets']['action'] == [0, 1, 2]
    assert report['features']['loader'][state]['max'] == 0
    assert report['features']['processed'][state][0]['max'] == pytest.approx(-1.)
    assert report['normalization']['processor'][state]['mean'] == [2.] * 6


def test_declared_dataset_contract_checks_real_feature_axis_order(tmp_path):
    from test_dataset_publication import lerobot_dataset_source as source

    catalog = source(tmp_path)
    contract = lerobot.control_contract(catalog)
    meta = tmp_path / 'meta'
    meta.mkdir()
    features = {key: {'dtype': 'float32', 'shape': [6], 'names': list(JOINTS)}
                for key in ('observation.state', 'action')}
    official = replace(catalog, root=tmp_path, kind='lerobot', metadata={'control_contract': contract})
    native.atomic_json(meta / 'info.json', {'fps': 30, 'features': features})
    assert lerobot.control_contract(official) == contract
    features['observation.state']['names'][3:5] = reversed(features['observation.state']['names'][3:5])
    native.atomic_json(meta / 'info.json', {'fps': 30, 'features': features})
    with pytest.raises(native.DataError, match='observation.state'):
        lerobot.control_contract(official)

def test_mimic_gripper_uses_the_same_model_target_as_policy_dataset():
    import torch
    from test_mimic_numerics import episode
    from robot_learning_workbench.generation import mimic

    annotated = episode()
    frames = len(annotated['actions'])
    annotated['joint_targets'] = torch.zeros(frames, 6)
    annotated['joint_targets'][:, 5] = -.12
    annotated['actions'][:, 6] = -.12
    config = mimic.configuration('block', 'cup')
    pool = mimic.source_pool([('demo', annotated)], config)
    np.testing.assert_allclose(pool.datagen_infos[0].gripper_action['tool0'], -.12, atol=1e-7)
    annotated['actions'][:, 6] = .5  # e.g. a fraction placed in the radians field
    with pytest.raises(ValueError, match='Gripper action differs'):
        mimic.source_pool([('demo', annotated)], config)

def test_native_target_to_lerobot_and_act_processor_keeps_signed_six_axis_model_rad(tmp_path):
    import json
    from pathlib import Path
    import torch
    from lerobot.configs.types import FeatureType, PolicyFeature
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    from lerobot.policies.act.configuration_act import ACTConfig
    from lerobot.policies.act.processor_act import make_act_pre_post_processors
    from robot_learning_workbench.data.recording import record_frame
    from robot_learning_workbench.learning.policy import infer, observation_batch, preflight_action
    from robot_learning_workbench.robot.calibration import SO101SimJointMapper

    # Separate SDK arm-degree/sign and gripper-percent decoding from the rig's
    # model-radian contract. Give each slot a distinguishable signed value.
    encoder = SO101SimJointMapper(arm_sign=(-1, 1, -1, 1, -1))
    q = encoder.calibrated_to_urdf([21., 17., 13., -23., -31., 37.])
    np.testing.assert_allclose(np.rad2deg(q), [-21., 17., -13., -23., 31., 37.])
    dataset_doc = Path(__file__).resolve().parents[2] / 'docs/evidence/l03-lerobot/input-contracts.json'
    execution = json.loads(dataset_doc.read_text())['mujoco']['execution']
    bounds = np.array([[-2., 2.]]*5 + [[-.174533, 1.74533]])
    request = np.array([.12, -.26, .34, -.48, .57, -.12])
    ee = np.eye(4)
    with native.NativeRun(tmp_path / 'native', execution) as run:
        segment = run.segment('demo')
        episode = native.native_api()[0]()
        for tick in range(3):
            measured, target = q + tick*.01, request + tick*.02
            record_frame(episode, {'eef_pose': ee, 'joint_positions': measured, 'object_poses': {}},
                         ee, target, time_s=tick/30, command_requested=target, command_limits=bounds)
        episode.success = True
        segment.write_episode(episode, episode_id='demo')
        segment.commit()
    out = lerobot.materialize(run.root, tmp_path / 'lerobot', task='Place the block.')
    dataset = LeRobotDataset('workbench/native', root=out, video_backend='pyav')
    contract = lerobot.control_contract(out)
    assert contract['joint_order'] == list(JOINTS)
    assert contract['observation']['units'] == contract['action']['units'] == ['rad']*6
    row = dataset.hf_dataset.with_format(None)[0]
    np.testing.assert_allclose(row['observation.state'], q, atol=1e-7)
    np.testing.assert_allclose(row['action'], request, atol=1e-7)

    # Exercise the installed official pre/postprocessing with local Dataset stats.
    # The policy double emits a known normalized action. No training/model IO.
    cameras = {name: np.zeros((480, 640, 3), np.uint8) for name in ('side', 'wrist')}
    config = ACTConfig(
        device='cpu',
        input_features={'observation.state': PolicyFeature(FeatureType.STATE, (6,))},
        output_features={'action': PolicyFeature(FeatureType.ACTION, (6,))},
    )
    stats = dataset.meta.stats
    pre, post = make_act_pre_post_processors(config, stats)
    batch = observation_batch(q, cameras, joint_order=JOINTS)
    normalizer = pre.steps[-1]
    assert normalizer.__class__.__name__ == 'NormalizerProcessorStep'
    action_stats = stats['action']
    normalized_action = (torch.tensor(request, dtype=torch.float32)
                         - torch.as_tensor(action_stats['mean'], dtype=torch.float32)) / (
                             torch.as_tensor(action_stats['std'], dtype=torch.float32) + 1e-8)
    assert not np.allclose(normalized_action, request)

    def select_action(processed):
        assert torch.all(processed['observation.state'].abs() > .5)
        return normalized_action[None]

    result = infer(SimpleNamespace(select_action=select_action), pre, post, batch, contract=contract)[0]
    np.testing.assert_allclose(result, request, atol=1e-6)
    for dtype in (np.float32, np.float64):
        np.testing.assert_allclose(preflight_action(result, limits=bounds, applied_dtype=dtype),
                                   request, atol=1e-6)


# Official policy factory

def test_registered_configs_come_from_official_factory():
    from lerobot.configs.policies import PreTrainedConfig
    from lerobot.policies import factory
    rows=policy.policy_catalog()
    assert {r['type'] for r in rows}==set(PreTrainedConfig.get_known_choices())
    assert {'act','smolvla','diffusion','pi0','pi05'} <= {r['type'] for r in rows}
    diffusion=next(r for r in rows if r['type']=='diffusion')
    assert diffusion['config']['n_obs_steps']==factory.make_policy_config('diffusion').n_obs_steps
    assert 'horizon' in diffusion['fields']

def test_policy_catalog_registers_official_configs_in_a_fresh_backend():
    import json
    import subprocess
    import sys

    command = [sys.executable, '-B', '-c',
               'import json; from robot_learning_workbench.learning.policy import policy_catalog; '
               'print(json.dumps({row["type"]: row["error"] for row in policy_catalog()}))']
    choices = json.loads(subprocess.check_output(command, text=True))
    assert choices['act'] is None
    assert choices['smolvla'] is None
    assert choices['diffusion'] is None

def test_diffusion_training_not_rejected_as_unknown(tmp_path):
    config=dict(policy=dict(type='diffusion',push_to_hub=False,pretrained_backbone_weights=None),dataset=dict(root=str(tmp_path/'data'),repo_id='local/data'),output_dir=str(tmp_path/'out'),steps=1,batch_size=1,save_freq=1,log_freq=1,eval_freq=0)
    train.validate_config(config,dataset=tmp_path/'data',output=tmp_path/'out',mode='scratch')
    config['policy']['type']='invented'
    with pytest.raises(ValueError,match='not registered'):
        train.validate_config(config,dataset=tmp_path/'data',output=tmp_path/'out',mode='scratch')

def test_finetune_requires_matching_local_checkpoint(tmp_path):
    import json
    config=dict(policy=dict(type='diffusion',push_to_hub=False),dataset=dict(root=str(tmp_path/'data'),repo_id='local/data'),output_dir=str(tmp_path/'out'),steps=1,batch_size=1,save_freq=1,log_freq=1,eval_freq=0)
    with pytest.raises(ValueError,match='pretrained_path'):train.validate_config(config,dataset=tmp_path/'data',output=tmp_path/'out',mode='finetune')
    model=tmp_path/'model';model.mkdir();(model/'model.safetensors').write_bytes(b'fixture');(model/'config.json').write_text(json.dumps({'type':'act'}));config['policy']['pretrained_path']=str(model)
    with pytest.raises(ValueError,match='type'):train.validate_config(config,dataset=tmp_path/'data',output=tmp_path/'out',mode='finetune')

def test_scratch_never_silently_uses_policy_pretrained_path(tmp_path):
    config=dict(policy=dict(type='act',push_to_hub=False,pretrained_path=str(tmp_path)),dataset=dict(root=str(tmp_path/'data'),repo_id='local/data'),output_dir=str(tmp_path/'out'),steps=1,batch_size=1,save_freq=1,log_freq=1,eval_freq=0)
    (tmp_path/'model.safetensors').write_bytes(b'fixture')
    with pytest.raises(ValueError,match='Scratch'):train.validate_config(config,dataset=tmp_path/'data',output=tmp_path/'out',mode='scratch')

def test_prediction_preserves_external_action_shape_without_scene_approval():
    import torch
    class Policy:
        def select_action(self,batch):return torch.tensor([[1.,2.]])
    result=policy.predict(Policy(),lambda b:b,lambda a:a,{})
    assert result.shape==(1,2)
    with pytest.raises(ValueError):policy.infer(Policy(),lambda b:b,lambda a:a,{},contract=None)


# Policy contract

def test_policy_output_uses_absolute_radians_and_position_saturation():
    from robot_learning_workbench.learning.policy import validate_action
    from robot_learning_workbench.robot.calibration import JOINTS
    bounds=np.tile([-1.,1.],(6,1));q=np.array([0,.1,.2,.3,.4,.5],dtype=np.float32)
    np.testing.assert_array_equal(validate_action(q,joint_order=JOINTS,units='model_rad',limits=bounds),q)
    for bad in (np.full(6,np.nan),np.full(6,np.inf),np.zeros(7)):
        with pytest.raises(ValueError):validate_action(bad,joint_order=JOINTS,units='model_rad',limits=bounds)
    with pytest.raises(ValueError):validate_action(q,joint_order=JOINTS,units='degree',limits=bounds)
    with pytest.raises(ValueError):validate_action(q,joint_order=tuple(reversed(JOINTS)),units='model_rad',limits=bounds)

def test_float32_limit_saturation_preserves_exact_input():
    from robot_learning_workbench.learning.policy import validate_action
    from robot_learning_workbench.robot.calibration import JOINTS
    upper=1.7453264625997165;q=np.zeros(6);q[3]=upper
    bounds=np.tile([-2.,2.],(6,1));bounds[3,1]=upper
    np.testing.assert_array_equal(validate_action(q,joint_order=JOINTS,units='model_rad',limits=bounds),q)
    assert validate_action(q.astype(np.float32),joint_order=JOINTS,units='model_rad',limits=bounds)[3]==1.7453263998031616

def test_inference_returns_postprocessed_saturated_position_target():
    import torch
    from robot_learning_workbench.learning.policy import infer
    from robot_learning_workbench.robot.calibration import JOINTS
    from types import SimpleNamespace
    policy=SimpleNamespace(select_action=lambda batch:torch.zeros((1,6)))
    actual=infer(policy,lambda b:b,lambda x:x+.25,{},contract={'joint_order':JOINTS},limits=np.tile([-1,1],(6,1)))
    np.testing.assert_array_equal(actual,np.full((1,6),.25))
    np.testing.assert_array_equal(infer(policy,lambda b:b,lambda x:x+2,{},contract={'joint_order':JOINTS},limits=np.tile([-1,1],(6,1))),np.ones((1,6)))

def test_checkpoint_missing_and_tampered_manifest_are_not_loaded(tmp_path):
    from robot_learning_workbench.learning.policy import checkpoint_record
    import json
    with pytest.raises(ValueError):checkpoint_record(tmp_path)
    (tmp_path/'workbench-checkpoint.json').write_text(json.dumps({'schema_version':1,'complete':True,'files':{'pretrained_model/model.safetensors':'0'*64}}))
    with pytest.raises(ValueError):checkpoint_record(tmp_path)

def test_checkpoint_seal_requires_valid_finite_safetensors(tmp_path):
    # Synthetic incomplete official-file fixture, not a trained Policy.
    from robot_learning_workbench.learning.policy import seal_checkpoint
    import json
    p=tmp_path/'pretrained_model';p.mkdir();s=tmp_path/'training_state';s.mkdir()
    for name in ('config.json','train_config.json','policy_preprocessor.json','policy_postprocessor.json'):(p/name).write_text('{}')
    for name in ('optimizer_param_groups.json',):(s/name).write_text('{}')
    (s/'training_step.json').write_text('{"step":1}')
    for path in (p/'model.safetensors',s/'optimizer_state.safetensors',s/'rng_state.safetensors'):path.write_bytes(b'broken')
    from pathlib import Path
    root=Path(__file__).resolve().parents[2]
    with pytest.raises(ValueError):seal_checkpoint(tmp_path,dataset=root/'docs/evidence/l03-lerobot/outputs-final/train',config={},recipe_sha256='0'*64)
    assert not (tmp_path/'workbench-checkpoint.json').exists()

def test_external_official_act_checkpoint_does_not_require_project_manifest(tmp_path):
    from pathlib import Path
    from robot_learning_workbench.learning.policy import load_policy
    from checkpoint_fixture import official_checkpoint
    root=official_checkpoint(Path(__file__).resolve().parents[2]/'docs/evidence/learning-bundle/runs/act-second/checkpoints/000002')/'pretrained_model'
    for p in root.iterdir():
        if p.is_file():(tmp_path/p.name).symlink_to(p)
    policy,pre,post,record=load_policy(tmp_path)
    assert record['external_official'] is True and record['control_contract'] is None
    assert policy.config.type=='act'

def test_queue_diagnostics_do_not_report_missing_queues_as_zero():
    from collections import deque
    from types import SimpleNamespace as NS
    from robot_learning_workbench.learning.policy import action_queue_depth
    assert action_queue_depth(NS(_action_queue=deque([1])))==1
    assert action_queue_depth(NS(_queues={'action':deque([1,2])}))==2
    assert action_queue_depth(NS()) is None

def test_gpu_diagnostics_only_wait_for_a_model_forward_stream_event(monkeypatch):
    from collections import deque
    from types import SimpleNamespace
    import torch
    from robot_learning_workbench.learning.benchmark import InferenceBenchmark
    from robot_learning_workbench.learning.policy import predict

    operations = []
    class Event:
        def record(self, stream):
            operations.append(('record', stream))
        def synchronize(self):
            operations.append('event_wait')

    class Policy:
        _action_queue = deque()
        config = SimpleNamespace(device='cuda:2')

        def select_action(self, batch):
            if self._action_queue:
                return self._action_queue.popleft()
            self._action_queue.append(torch.ones((1, 6)))
            return torch.zeros((1, 6))

    monkeypatch.setattr(torch.cuda, 'is_initialized', lambda: True)
    monkeypatch.setattr(torch.cuda, 'synchronize', lambda *_: operations.append('global_wait'))
    monkeypatch.setattr(torch.cuda, 'current_stream', lambda index: f'stream-{index}')
    monkeypatch.setattr(torch.cuda, 'Event', Event)
    benchmark = InferenceBenchmark()
    policy = Policy()
    first, second = benchmark.frame(), benchmark.frame()
    np.testing.assert_array_equal(predict(policy, lambda x:x, lambda x:x, {}, timing=first), np.zeros((1, 6)))
    np.testing.assert_array_equal(predict(policy, lambda x:x, lambda x:x, {}, timing=second), np.ones((1, 6)))
    assert operations == [('record', 'stream-2'), 'event_wait']
    assert 'model_forward' in first.times and 'queued_action' in second.times

def test_act_rollout_shares_eval_weights_and_owns_temporal_ensemble():
    from types import SimpleNamespace
    import torch
    from lerobot.policies.act.modeling_act import ACTPolicy, ACTTemporalEnsembler
    from robot_learning_workbench.learning.policy import fork_policy_bundle

    policy = ACTPolicy.__new__(ACTPolicy)
    torch.nn.Module.__init__(policy)
    policy.config = SimpleNamespace(temporal_ensemble_coeff=.01)
    policy.model = torch.nn.Linear(6, 6)
    policy.temporal_ensembler = ACTTemporalEnsembler(.01, 4)
    policy.eval()
    identity = object()
    bundle = policy, None, None, identity, identity
    first, second = [fork_policy_bundle(bundle)[0] for _ in range(2)]
    assert first.model is second.model is policy.model
    assert first.temporal_ensembler is not second.temporal_ensembler
    first.temporal_ensembler.update(torch.zeros(1, 4, 6))
    reference = second.temporal_ensembler.update(torch.ones(1, 4, 6))
    torch.testing.assert_close(reference, torch.ones(1, 6))
    assert policy.temporal_ensembler.ensembled_actions is None


# Policy paths

ROOT=Path(__file__).resolve().parents[2]

MODEL=official_checkpoint(ROOT/'docs/evidence/architecture-completion/final-workspace/policy/act-resume/checkpoints/000004')

VAL=ROOT/'docs/evidence/architecture-completion/final-workspace/dataset/val'

def validation(tmp_path,policy,meaning=None):
    inputs={'policy':str(policy),'dataset':str(VAL)}
    if meaning is not None:
        p=tmp_path/'meaning.json';p.write_text(json.dumps(meaning));inputs['policy_contract']=str(p)
    path=tmp_path/'recipe.yaml';path.write_text(yaml.safe_dump(dict(schema_version=1,stage='offline_validation',inputs=inputs,execution={'max_batches':1},output={'directory':str(tmp_path/'out')})))
    return prepare_recipe(read_recipe(path))

def official(tmp_path):
    p=tmp_path/'external';p.mkdir()
    for source in (MODEL/'pretrained_model').iterdir():
        if source.is_file():(p/source.name).symlink_to(source)
    return p

@pytest.mark.parametrize('kind',['root','leaf','official'])
def test_policy_paths_preserve_owner_and_official_structure(tmp_path,kind):
    policy=official(tmp_path) if kind=='official' else MODEL/ 'pretrained_model' if kind=='leaf' else MODEL
    plan=validation(tmp_path,policy)
    assert plan.input_documents['policy_config']['type']=='act'
    if kind!='official':
        assert Path(plan.resolved_inputs['policy']['path'])==MODEL
        assert 'workbench-checkpoint.json' in plan.resolved_inputs['policy']['files']
    verify_prepared_inputs(plan)

@pytest.mark.parametrize('leaf',[False,True])
def test_finetune_cannot_bypass_owned_processor_integrity(tmp_path,leaf):
    from robot_learning_workbench.learning.train import training_command
    root=tmp_path/'owned';shutil.copytree(MODEL,root,copy_function=os.link)
    (root/'pretrained_model/policy_preprocessor.json').unlink()
    config=json.loads((root/'workbench-checkpoint.json').read_text())['config']
    config.update(resume=False,output_dir=str(tmp_path/'out'),steps=1);config['policy']['pretrained_path']=str(root/'pretrained_model')
    cfg=tmp_path/'train.json';cfg.write_text(json.dumps(config))
    p=tmp_path/'fine.yaml';p.write_text(yaml.safe_dump(dict(schema_version=1,stage='train',inputs={'policy':str(root/'pretrained_model' if leaf else root),'dataset':config['dataset']['root'],'training_config':str(cfg)},execution={'mode':'finetune'},output={'directory':str(tmp_path/'out')})))
    with pytest.raises(ValueError)as error:training_command(prepare_recipe(read_recipe(p)))
    assert error.value.code=='CHECKPOINT_INTEGRITY_MISMATCH'

def test_invalid_path_and_missing_official_processor_are_clear(tmp_path):
    from robot_learning_workbench.recipe import policy_model_path
    from robot_learning_workbench.learning.policy import load_policy
    with pytest.raises(ValueError,match='pretrained_model'):policy_model_path(tmp_path/'not-a-model')
    path=official(tmp_path);(path/'policy_postprocessor.json').unlink()
    with pytest.raises(ValueError)as error:load_policy(path)
    assert error.value.code=='CHECKPOINT_INCOMPLETE'

@pytest.mark.parametrize('leaf',[False,True])
def test_owned_metadata_and_processor_tampering_are_pinned(tmp_path,leaf):
    from robot_learning_workbench.learning.policy import load_policy
    root=tmp_path/'owned';shutil.copytree(MODEL,root,copy_function=os.link)
    policy=root/'pretrained_model'if leaf else root;plan=validation(tmp_path,policy)
    processor=root/'pretrained_model/policy_preprocessor.json';processor.unlink();processor.write_text('{}')
    with pytest.raises(ValueError):verify_prepared_inputs(plan)
    with pytest.raises(ValueError)as error:load_policy(policy)
    assert error.value.code=='CHECKPOINT_INTEGRITY_MISMATCH'

def test_external_model_inside_checkpoint_does_not_select_parent_policy(tmp_path):
    from robot_learning_workbench.learning.policy import load_policy
    root=tmp_path/'owned';shutil.copytree(MODEL,root,copy_function=os.link)
    source=official_checkpoint(ROOT/'docs/evidence/architecture-completion/phase3-learning/diffusion-resume/checkpoints/000002')/'pretrained_model'
    external=root/'downloaded_diffusion';external.mkdir()
    for p in source.iterdir():
        if p.is_file():(external/p.name).symlink_to(p)
    p=validation(tmp_path,external)
    assert p.input_documents['policy_config']['type']=='diffusion'
    assert Path(p.resolved_inputs['policy']['path'])==external
    model,_,_,record=load_policy(external)
    assert model.config.type=='diffusion' and record['external_official'] is True


# Policy requested device

@pytest.mark.parametrize('requested,saved',[('cpu','cuda'),('cuda:0','cpu')])
def test_requested_device_reaches_official_loader_and_input_processor_first(tmp_path,monkeypatch,requested,saved):
    import torch
    from lerobot.configs.policies import PreTrainedConfig
    from lerobot.policies import factory
    for name in ('config.json','policy_preprocessor.json','policy_postprocessor.json'):(tmp_path/name).write_text(json.dumps({'type':'act','device':saved}))
    (tmp_path/'model.safetensors').write_bytes(b'Loader boundary fixture; not model weights')
    before={p:file_sha256(p)for p in tmp_path.iterdir()}
    cfg=NS(device=saved,type='act');seen={}
    monkeypatch.setattr(PreTrainedConfig,'from_pretrained',lambda *a,**k:cfg)
    monkeypatch.setattr(torch.cuda,'is_available',lambda:True);monkeypatch.setattr(torch.cuda,'device_count',lambda:1)
    class Policy:
        config=cfg
        @classmethod
        def from_pretrained(cls,*args,config,**kwargs):
            seen['loaded_device']=config.device
            assert config.device==requested,'Official loader received the saved device before the request was applied'
            return cls()
        def to(self,device):seen['to']=str(device);return self
        def eval(self):return self
        def reset(self):pass
    monkeypatch.setattr(factory,'get_policy_class',lambda _:Policy)
    def processors(**kwargs):seen['processor']=kwargs['preprocessor_overrides']['device_processor']['device'];return None,None
    monkeypatch.setattr(factory,'make_pre_post_processors',processors)
    load_policy(tmp_path,device=requested)
    assert seen=={'loaded_device':requested,'to':requested,'processor':requested}
    assert before=={p:file_sha256(p)for p in tmp_path.iterdir()}

def test_cuda_request_is_rejected_before_official_loader_when_not_available(tmp_path,monkeypatch):
    import torch
    from lerobot.configs.policies import PreTrainedConfig
    from lerobot.policies import factory
    for name in ('config.json','policy_preprocessor.json','policy_postprocessor.json'):(tmp_path/name).write_text(json.dumps({'type':'act','device':'cpu'}))
    (tmp_path/'model.safetensors').write_bytes(b'boundary')
    monkeypatch.setattr(torch.cuda,'is_available',lambda:False)
    monkeypatch.setattr(PreTrainedConfig,'from_pretrained',lambda *a,**k:NS(device='cpu'))
    class Policy:
        @classmethod
        def from_pretrained(cls,*args,**kwargs):pytest.fail('Unsupported CUDA request reached model loading')
    monkeypatch.setattr(factory,'get_policy_class',lambda _:Policy)
    with pytest.raises(ValueError,match='CUDA|cuda'):load_policy(tmp_path,device='cuda:0')

def test_actual_tiny_official_act_saved_as_cuda_loads_on_cpu_without_cuda(tmp_path,monkeypatch):
    import torch
    from lerobot.configs.types import PolicyFeature,FeatureType,NormalizationMode
    from lerobot.policies.act.configuration_act import ACTConfig
    from lerobot.policies.act.modeling_act import ACTPolicy
    from lerobot.policies.factory import make_pre_post_processors
    cfg=ACTConfig(device='cpu',input_features={'observation.state':PolicyFeature(FeatureType.STATE,(6,)),
        'observation.environment_state':PolicyFeature(FeatureType.ENV,(6,))},output_features={'action':PolicyFeature(FeatureType.ACTION,(6,))},
        normalization_mapping={kind:NormalizationMode.IDENTITY for kind in (FeatureType.STATE,FeatureType.ENV,FeatureType.ACTION)},
        dim_model=16,n_heads=2,dim_feedforward=32,n_encoder_layers=1,n_decoder_layers=1,n_vae_encoder_layers=1,
        latent_dim=4,use_vae=False,chunk_size=2,n_action_steps=1,pretrained_backbone_weights=None)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(23)
        policy=ACTPolicy(cfg)
    pre,post=make_pre_post_processors(cfg)
    policy.save_pretrained(tmp_path);pre.save_pretrained(tmp_path);post.save_pretrained(tmp_path)
    config=json.loads((tmp_path/'config.json').read_text());config['device']='cuda';(tmp_path/'config.json').write_text(json.dumps(config))
    before={p:file_sha256(p)for p in tmp_path.iterdir()if p.is_file()}
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','');monkeypatch.setattr(torch.cuda,'is_available',lambda:False)
    loaded,pre,post,record=load_policy(tmp_path,device='cpu')
    assert all(p.device.type=='cpu'for p in loaded.parameters())and loaded.config.device=='cpu'
    assert any(getattr(step,'device',None)in('cpu',torch.device('cpu'))for step in pre.steps)
    assert before=={p:file_sha256(p)for p in tmp_path.iterdir()if p.is_file()}

def test_inference_device_is_an_explicit_recipe_option(tmp_path):
    from robot_learning_workbench.recipe import read_recipe
    path = tmp_path / 'validation.yaml'
    path.write_text('''
schema_version: 1
stage: offline_validation
inputs: {dataset: dataset, policy: policy}
execution: {inference_device: 'cuda:0'}
output: {directory: out}
''')
    read_recipe(path)

def test_policy_device_prefers_recipe_and_keeps_legacy_cpu_default():
    from robot_learning_workbench.learning.policy import inference_device

    plan = NS(effective_settings={'execution': {'inference_device':'cuda:0'}},
              input_documents={'policy_config':{'type':'act','device':'cuda:1'}})
    assert inference_device(plan) == 'cuda:0'
    plan.effective_settings = {'execution': {}}
    assert inference_device(plan) == 'cpu'
    plan.input_documents['policy_config']['inference_device'] = 'cuda:1'
    assert inference_device(plan) == 'cuda:1'

def test_evaluation_resume_identity_pins_inference_device():
    from robot_learning_workbench.tasks.evaluation import evaluation_execution

    plan = NS(effective_settings={'execution': {'episodes': 2, 'seed': 3}},
              input_documents={}, function_bindings={})
    record = {'step': 10, 'files': {}}

    def identity():
        return evaluation_execution(plan, {'recording': {}}, record)['evaluation_contract']

    baseline = identity()
    plan.effective_settings['execution']['inference_device'] = 'cpu'
    assert baseline == identity()
    plan.effective_settings['execution']['inference_device'] = 'cuda:0'
    assert baseline != identity()


# Simulation evaluation

def test_policy_payload_saturates_inside_exact_model_bounds():
    from robot_learning_workbench.learning.policy import preflight_action
    bounds=np.array([[-2.,2.]]*6);bounds[3,1]=1.7453264625997165
    target=np.zeros(6);target[3]=bounds[3,1];diagnostics={}
    np.testing.assert_array_equal(preflight_action(target,limits=bounds,applied_dtype=np.float64),target)
    payload=preflight_action(target,limits=bounds,applied_dtype=np.float32,diagnostics=diagnostics)
    assert payload[3]==1.7453263998031616 and diagnostics['saturated_joints']==['wrist_flex']
    assert target[3]==bounds[3,1]

@pytest.mark.parametrize('kind',['large','tiny','nan','shape'])
def test_policy_distinguishes_finite_saturation_from_invalid_input(kind):
    from robot_learning_workbench.learning.policy import preflight_action,ActionRejected
    value=np.zeros(6);bounds=np.array([[-1.,1.]]*6)
    if kind=='large':value[0]=5
    elif kind=='tiny':value[0]=np.nextafter(1.,2.)
    elif kind=='nan':value[0]=np.nan
    else:value=np.zeros(7)
    if kind in ('nan','shape'):
        with pytest.raises(ActionRejected) as error:preflight_action(value,limits=bounds,applied_dtype=np.float64)
        assert error.value.diagnostics['command_applied'] is False
    else:
        q=preflight_action(value,limits=bounds,applied_dtype=np.float64)
        assert q[0]==1. and value[0]>1.

def test_live_policy_batch_preserves_rgb_order_and_pre_state():
    from robot_learning_workbench.learning.policy import observation_batch
    rgb=np.arange(480*640*3,dtype=np.uint8).reshape(480,640,3);q=np.arange(6,dtype=np.float64)
    b=observation_batch(q,{'side':rgb,'wrist':rgb},joint_order=JOINTS)
    assert b['observation.state'].shape==(1,6)
    assert b['observation.images.side'].shape==(1,3,480,640)
    np.testing.assert_array_equal(b['observation.state'].numpy()[0],q.astype(np.float32))
    np.testing.assert_array_equal((b['observation.images.side'].numpy()[0].transpose(1,2,0)*255).round().astype(np.uint8),rgb)


# SimVLA policy

if find_spec("lerobot_policy_simvla") is not None:
    from lerobot_policy_simvla import SimVLAConfig
    from lerobot_policy_simvla.configuration_simvla import ARCHITECTURES
    from lerobot_policy_simvla.configuration_simvla import CAMERAS
    from lerobot_policy_simvla.modeling_simvla import SimVLAPolicy
    from lerobot_policy_simvla.processor_simvla import make_simvla_pre_post_processors
else:
    ARCHITECTURES = {}

requires_simvla = pytest.mark.skipif(not ARCHITECTURES, reason="SimVLA plugin is unavailable")

def features():
    return {
        'input_features': {
            'observation.state': PolicyFeature(FeatureType.STATE, (6,)),
            **{key: PolicyFeature(FeatureType.VISUAL, (3, 480, 640)) for key in CAMERAS},
        },
        'output_features': {'action': PolicyFeature(FeatureType.ACTION, (6,))},
    }

@pytest.mark.parametrize('variant', list(ARCHITECTURES))
@requires_simvla
def test_action_transformer_preserves_checkpoint_parameter_paths(variant):
    from lerobot_policy_simvla.upstream.transformer_v1 import SmolVLMActionTransformer
    from lerobot_policy_simvla.upstream.transformer_v2 import ActionTransformer

    cls = ActionTransformer if variant == 'v2' else SmolVLMActionTransformer
    settings = dict(hidden_size=16, vlm_hidden_size=12, depth=2, num_heads=4,
                    dim_action=6, dim_propio=6, dim_time=8, max_len_seq=12)
    original, restored = cls(**settings).eval(), cls(**settings).eval()
    head_keys = ['pos_emb', 'vlm_proj', 'norm', 'action_encoder', 'action_decoder']
    block_keys = ['norm1', 'norm2', 'attn.qkv', 'attn.proj', 'mlp.fc1', 'mlp.fc2']
    expected = {'pos_emb'}
    expected.update(f'{key}.{suffix}' for key in head_keys[1:] for suffix in ('weight', 'bias'))
    expected.update(f'blocks.{index}.{key}.{suffix}' for index in range(2)
                    for key in block_keys for suffix in ('weight', 'bias'))
    assert set(original.state_dict()) == expected
    restored.load_state_dict(original.state_dict(), strict=True)
    inputs = dict(vlm_features=torch.ones(1, 3, 12), action_with_noise=torch.zeros(1, 4, 6),
                  proprio=torch.zeros(1, 6), t=torch.ones(1))
    if variant == 'v2':
        inputs['vlm_attention_mask'] = torch.tensor([[True, False, True]])
    torch.testing.assert_close(restored(**inputs), original(**inputs), rtol=0, atol=0)

@pytest.mark.parametrize('variant', list(ARCHITECTURES))
@requires_simvla
def test_simvla_config_and_single_normalization(tmp_path, variant):
    config = SimVLAConfig(variant=variant, device='cpu', **features())
    config.save_pretrained(tmp_path)
    restored = PreTrainedConfig.from_pretrained(tmp_path, local_files_only=True)
    assert asdict(restored) == asdict(config)
    stats = {name: {'mean': torch.linspace(-0.5, 0.5, 6), 'std': torch.arange(1, 7).float()}
             for name in ('observation.state', 'action')}
    pre, post = make_simvla_pre_post_processors(restored, stats)
    joints = np.arange(6, dtype=np.float32) / 10
    rgb = np.full((480, 640, 3), 128, dtype=np.uint8)
    task = 'Place the red block in the cup.'
    batch = observation_batch(joints, {'side': rgb, 'wrist': rgb // 2}, joint_order=JOINTS, task=task)
    action = torch.arange(60).reshape(1, 10, 6).float() / 10
    processed = pre({**batch, 'action': action})
    assert processed['task'] == [task]
    for camera in CAMERAS:
        torch.testing.assert_close(processed[camera], batch[camera])
    torch.testing.assert_close(processed['observation.state'],
                               (batch['observation.state'] - stats['observation.state']['mean'])
                               / stats['observation.state']['std'])
    torch.testing.assert_close(post(processed['action']), action)

@requires_simvla
def test_parallel_simvla_forks_share_model_and_keep_distinct_action_queues():
    config = SimVLAConfig(device='cpu', n_action_steps=3, freeze_backbone=False, **features())
    policy = SimVLAPolicy.__new__(SimVLAPolicy)
    torch.nn.Module.__init__(policy)
    policy.config = config
    policy.core = torch.nn.Linear(6, 6)
    policy._rollout_lock = Lock()
    policy.eval()
    policy.reset()
    policy.predict_action_chunk = lambda batch: batch['mock_chunk']
    bundle = (policy, SimpleNamespace(), SimpleNamespace(), {}, {})
    first, second = [fork_policy_bundle(bundle)[0] for _ in range(2)]
    assert first.core is second.core is policy.core
    assert first._rollout_lock is second._rollout_lock
    chunk = torch.arange(18).reshape(1, 3, 6)
    torch.testing.assert_close(first.select_action({'mock_chunk': chunk}), chunk[:, 0])
    torch.testing.assert_close(second.select_action({'mock_chunk': chunk+100}), chunk[:, 0]+100)
    torch.testing.assert_close(first.select_action({}), chunk[:, 1])
    first.reset()
    torch.testing.assert_close(second.select_action({}), chunk[:, 1]+100)
    assert not first._action_queue

@requires_simvla
def test_v2_ema_updates_only_trainable_parameters_on_cpu():
    policy = SimVLAPolicy.__new__(SimVLAPolicy)
    torch.nn.Module.__init__(policy)
    policy.config = SimVLAConfig(variant='v2', device='cpu', ema_decay=.75, **features())
    policy.core = torch.nn.Linear(6, 6)
    policy.core.bias.requires_grad_(False)
    policy._ema = {}
    with torch.no_grad():
        policy.core.weight.fill_(2)
        policy.update()
        policy.core.weight.fill_(6)
        policy.update()
    assert set(policy._ema) == {'core.weight'}
    torch.testing.assert_close(policy._ema['core.weight'], torch.full((6, 6), 3.0))

@requires_simvla
def test_workbench_creates_distinct_simvla_recipe_defaults(tmp_path):
    from robot_learning_workbench.ui.operations import execute

    for variant in ARCHITECTURES:
        created = execute({'operation': 'training_config', 'arguments': {
            'policy_type': 'simvla', 'variant': variant,
            'dataset': str(tmp_path/'dataset'), 'output': str(tmp_path/'output'),
        }})['config']
        assert created['policy']['variant'] == variant
        assert created['policy']['type'] == 'simvla'
        assert not created['policy']['push_to_hub']

@pytest.fixture(params=['v1', 'v2'])
def encode_views(request):
    from lerobot_policy_simvla.upstream.flow_v1 import FlowV1
    from lerobot_policy_simvla.upstream.flow_v2 import FlowV2

    def vision(*, pixel_values, **_):
        view = pixel_values[:, 0, 0, 0]
        patches = pixel_values.new_tensor([[1., 2.], [3., 4.]])
        return SimpleNamespace(last_hidden_state=view[:, None, None] * patches)

    def embed(input_ids):
        return torch.stack((input_ids, -input_ids), dim=-1).float()

    if request.param == 'v2':
        encoder = FlowV2()
        encoder.vision_model = vision
        encoder.text_embedding = embed
        return lambda images, mask, words: encoder.forward_vlm(
            images, mask, words, words.ne(0))

    class TextEncoder:
        def get_input_embeddings(self):
            return embed

        def __call__(self, *, inputs_embeds, attention_mask, **_):
            self.attention_mask = attention_mask
            return SimpleNamespace(last_hidden_state=inputs_embeds)

    encoder = FlowV1()
    lm = TextEncoder()
    encoder.vlm = SimpleNamespace(model=SimpleNamespace(vision_model=vision, text_model=lm))

    def encode(images, mask, words):
        encoded = encoder.forward_vlm_efficient(images, mask, words)
        return {**encoded, 'vlm_attention_mask': lm.attention_mask.bool()}

    return encode

@requires_simvla
def test_simvla_packs_only_selected_camera_slots_in_batch_order(encode_views):
    images = torch.arange(1., 10.).reshape(3, 3, 1, 1, 1).requires_grad_()
    mask = torch.tensor([[False, True, False], [True, False, True], [False, False, False]])
    words = torch.tensor([[10], [11], [12]])

    encoded = encode_views(images, mask, words)
    torch.testing.assert_close(encoded['vlm_features'], torch.tensor([
        [[2., 4.], [6., 8.], [10., -10.], [0., 0.], [0., 0.]],
        [[4., 8.], [12., 16.], [6., 12.], [18., 24.], [11., -11.]],
        [[12., -12.], [0., 0.], [0., 0.], [0., 0.], [0., 0.]],
    ]))
    torch.testing.assert_close(encoded['vlm_attention_mask'], torch.tensor([
        [True, True, True, False, False],
        [True, True, True, True, True],
        [True, False, False, False, False],
    ]))
    encoded['vlm_features'].sum().backward()
    torch.testing.assert_close(images.grad.reshape(3, 3), mask.float() * 10.)

@requires_simvla
def test_simvla_rejects_batch_without_any_valid_camera(encode_views):
    with pytest.raises(ValueError, match='At least one image view'):
        encode_views(torch.zeros(2, 3, 1, 1, 1), torch.zeros(2, 3, dtype=torch.bool),
                     torch.ones(2, 1, dtype=torch.long))

@requires_simvla
def test_dense_simvla_camera_path_matches_all_valid_mask(encode_views):
    image = torch.arange(1., 7.).reshape(2, 3, 1, 1, 1).requires_grad_()
    words = torch.tensor([[11, 0], [12, 13]])
    dense = encode_views(image, None, words)
    masked = encode_views(image, torch.ones(2, 3, dtype=torch.bool), words)
    torch.testing.assert_close(dense, masked, atol=0, rtol=0)
    grad = torch.autograd.grad(dense['vlm_features'].sum(), image)[0]
    torch.testing.assert_close(grad, torch.full_like(image, 10))

@requires_simvla
def test_simvla_tokenization_is_reused_across_batch_orders():
    calls = []

    def tokenize(texts, *, max_length, **kwargs):
        calls.append((texts, max_length))
        ids = torch.tensor([[len(text), 0] for text in texts])
        return {'input_ids': ids, 'attention_mask': ids.ne(0)}

    policy = SimVLAPolicy.__new__(SimVLAPolicy)
    torch.nn.Module.__init__(policy)
    policy.config = SimpleNamespace(tokenizer_max_length=8)
    policy.tokenizer = tokenize

    ids, attention = policy._task_tokens(('red block', 'cup', 'cup'))
    swapped, swapped_attention = policy._task_tokens(('cup', 'red block'))
    assert calls == [(['red block', 'cup'], 8)]
    torch.testing.assert_close(swapped, ids[[1, 0]])
    torch.testing.assert_close(swapped_attention, attention[[1, 0]])
    policy.config.tokenizer_max_length = 16
    policy._task_tokens(('cup',))
    assert calls[-1] == (['cup'], 16)

@requires_simvla
def test_accumulated_update_preprocesses_one_microbatch_at_a_time():
    from contextlib import nullcontext
    from lerobot_policy_simvla import train

    events = []
    class Policy(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.weight = torch.nn.Parameter(torch.tensor(2.))

        def forward(self, data, *, scalar_metrics=True):
            assert not scalar_metrics
            events.append(('forward', data['task']))
            keep = ~data['action_is_pad']
            loss = ((self.weight - data['action']).square() * keep).sum() / keep.sum().clamp_min(1)
            return loss, {}

        def update(self):
            events.append('ema')

    policy = Policy()
    optimizer = torch.optim.SGD(policy.parameters(), lr=.25)
    scheduler = SimpleNamespace(step=lambda: events.append('scheduler'))
    accelerator = SimpleNamespace(autocast=nullcontext, backward=lambda loss: loss.backward(),
        clip_grad_norm_=torch.nn.utils.clip_grad_norm_, unwrap_model=lambda policy, **_: policy)

    def process(data):
        events.append(('pre', data['task']))
        return data

    def sample(values, padding, labels):
        return dict(action=torch.tensor(values), action_is_pad=torch.tensor(padding), task=labels)

    raw = (sample([[3., 40.]], [[False, True]], ['first']),
           sample([[4., 5.], [7., 80.]], [[False, False], [False, True]], ['second', 'third']))
    metrics, log = train.update_accumulated(2, SimpleNamespace(), policy,
        train.Microbatches(raw, process), optimizer, 0., accelerator, lr_scheduler=scheduler)
    assert events == [('pre', ['first', 'second']), ('forward', ['first', 'second']),
                      ('pre', ['third']), ('forward', ['third']), 'scheduler', 'ema']
    # Four valid action rows: residuals -1, -2, -3 and -5. Padding contributes nothing.
    torch.testing.assert_close(policy.weight, torch.tensor(3.375))
    assert metrics.loss == pytest.approx(39 / 4)
    assert log['velocity_loss'] == metrics.loss


# Smol compat

def test_fixed_smol_patch_is_scoped_and_refuses_unknown_upstream_bytes():
    from robot_learning_workbench.learning.smol_compat import patched_source,UPSTREAM_SHA256
    import importlib.util
    path=Path(importlib.util.find_spec('lerobot').origin).parent/'policies/smolvla/modeling_smolvla.py';raw=path.read_bytes()
    assert hashlib.sha256(raw).hexdigest()==UPSTREAM_SHA256
    result=patched_source(raw);assert 'batch.get("action_is_pad")' in result and 'num_valid' in result
    assert 'masked_fill' in result and path.read_bytes()==raw
    with pytest.raises(ValueError,match='source identity'):patched_source(raw+b'\n')

def test_semantic_patch_identity_accepts_only_current_and_reviewed_legacy_record():
    from robot_learning_workbench.learning.smol_compat import identity, matches_identity

    current = identity()
    assert current['patch_sha256'] == hashlib.sha256(
        f"{current['patch_id']}:{current['upstream_sha256']}".encode()).hexdigest()
    assert matches_identity(current)
    assert matches_identity({
        **current, 'patch_sha256': '924ba710f6500f83957d94c5693f4d793355d03e1adfa600ffe24c219dc98c8c',
    })
    assert not matches_identity({**current, 'patch_sha256': '0' * 64})
    assert not matches_identity({**current, 'upstream_sha256': '0' * 64})
    assert not matches_identity(None)


def test_policy_inference_projects_side_only_from_a_full_sim_observation(monkeypatch):
    camera = {'color': 'rgb', 'fps': 30., 'shape': [480, 640, 3]}
    rgb = np.zeros((480, 640, 3), dtype=np.uint8)
    batch = observation_batch(np.zeros(6), {'side': rgb, 'wrist': rgb}, joint_order=JOINTS)
    received = []
    monkeypatch.setattr(policy, 'predict', lambda *args, **kwargs: received.append(args[-1]) or np.zeros((1, 6)))
    policy.infer(None, None, None, batch, contract={'joint_order': JOINTS, 'cameras': {'side': camera}})
    assert set(received[0]) == {'observation.state', 'observation.images.side'}
    policy.infer(None, None, None, batch, contract={'joint_order': JOINTS, 'cameras': {'side': camera, 'wrist': camera}})
    assert received[1] is batch


def _live_policy_contract():
    from robot_learning_workbench.data.recording import policy_joint_contract

    return dict(schema_version=1, scene_identity={'scene_id': 'fixture', 'revision': 'r1', 'manifest_sha256': 'a'*64},
                calibration_sha256=native.digest({}), robot_model_sha256='b'*64,
                pose_frame='robot_base', control_hz=30, policy_tensor_dtype='float32',
                cameras={name: dict(color='rgb', fps=30., shape=[480, 640, 3]) for name in ('side', 'wrist')},
                **policy_joint_contract())


@pytest.mark.parametrize('feature, bad', [
    ('action', {'units': ['rad']*5 + ['%']}),
    ('observation.state', {'unit': 'DEGREES'}),
    ('action', {'names': list(JOINTS[:-1])}),
    ('action', {'names': list(JOINTS[:-1]) + ['velocity']}),
    ('observation.state', {'phase': 'post_step'}),
    ('action', {'phase': 'unknown'}),
    ('action', {'meaning': 'delta'}),
])
def test_training_rejects_conflicting_feature_semantics_before_loading(tmp_path, monkeypatch, feature, bad):
    catalog = NS(root=tmp_path, episodes=[{}], splits={})
    (tmp_path/'meta').mkdir()
    features = {key: dict(dtype='float32', shape=[6], names=list(JOINTS)) for key in ('observation.state', 'action')}
    features[feature].update(bad)
    native.atomic_json(tmp_path/'meta/info.json', dict(features=features, fps=30))
    monkeypatch.setattr(train, 'control_contract', lambda _: None)
    monkeypatch.setattr(train, '_training_config', lambda *a, **kw: pytest.fail('Training config parsed too early'))
    with pytest.raises(native.DataError, match=feature):
        train._training_checks({}, catalog, 'scratch', None)


def test_calibration_policy_review_is_read_only_and_isolates_bad_steps(tmp_path):
    contract = _live_policy_contract()
    checkpoints = tmp_path/'policy'/'experiment'/'checkpoints'
    config = dict(input_features={'observation.state': {'shape': [6]}, **{
                      'observation.images.'+name: {'shape': [3, 480, 640]} for name in ('side', 'wrist')}},
                  output_features={'action': {'shape': [6]}})
    for step in (10000, 20000, 30000, 40000):
        root = checkpoints / f'{step:06}'
        model = root/'pretrained_model'
        state = root/'training_state'
        model.mkdir(parents=True)
        state.mkdir()
        native.atomic_json(model/'config.json', config)
        native.atomic_json(state/'training_step.json', {'step': step})
        for path in (model/'train_config.json', model/'model.safetensors', model/'policy_preprocessor.json',
                     model/'policy_postprocessor.json', state/'optimizer_state.safetensors',
                     state/'optimizer_param_groups.json', state/'rng_state.safetensors'):
            path.write_bytes(b'{}')
        files = {path.relative_to(root).as_posix(): file_sha256(path) for path in root.rglob('*') if path.is_file()}
        native.atomic_json(root/'workbench-checkpoint.json', dict(schema_version=1, complete=True,
                           step=step, files=files, control_contract=contract))
    (checkpoints/'last').symlink_to('040000')
    (checkpoints/'030000/pretrained_model/policy_postprocessor.json').write_bytes(b'changed')
    before = {p: file_sha256(p) for p in tmp_path.rglob('*') if p.is_file()}
    current = {k: contract[k] for k in ('scene_identity', 'calibration_sha256', 'robot_model_sha256')}
    rows = policy.calibration_policy_review(tmp_path, **current)
    assert [row['step'] for row in rows] == [10000, 20000, None, 40000]
    assert rows[2]['differences'] == ['checkpoint_integrity']
    assert rows[0]['real_status'] == 'contract_match' and rows[0]['processor_sha256'] == rows[3]['processor_sha256']
    pending = policy.calibration_policy_review(tmp_path, **dict(current, scene_identity=None, calibration_sha256=None))
    assert pending[0]['real_status'] == 'unresolved' and '대상 미확정' in pending[0]['summary']
    assert pending[2]['differences'] == ['checkpoint_integrity']
    changed = policy.calibration_policy_review(tmp_path, **dict(current, scene_identity=None, calibration_sha256='f'*64))
    assert all(row['real_status'] == 'blocked' for row in changed)
    assert set(changed[3]['differences']) == {'scene_identity', 'calibration_sha256'}
    assert '영점' in changed[0]['summary'] and '카메라' in changed[0]['summary']
    assert before == {p: file_sha256(p) for p in tmp_path.rglob('*') if p.is_file()}


def test_real_control_evidence_preserves_unverified_parent_and_calibration_changes():
    contract = _live_policy_contract()
    old = dict(contract, calibration_sha256='f'*64)
    missing = policy.training_control_evidence(contract, inherited=True)
    assert not missing['verified'] and 'parent_contract' in missing['reasons']
    inherited = policy.training_control_evidence(contract, inherited=True,
                    parent=dict(control_contract=contract, real_control_evidence=missing))
    assert not inherited['verified']
    changed = policy.training_control_evidence(contract, inherited=True, parent=dict(control_contract=old))
    assert changed['reasons'] == ['parent.calibration_sha256']
    assert changed['parent_calibration_sha256'] == old['calibration_sha256']
    assert policy.training_control_evidence(contract, inherited=True, parent=dict(control_contract=contract))['verified']
    assert not policy.training_control_evidence(None, inherited=False)['verified']


@pytest.mark.parametrize('previous,current,verified', [
    ('real_model_rad', None, False), (None, 'real_model_rad', False),
    (None, 'sim_model_rad', True), ('sim_model_rad', None, True),
])
def test_inherited_coordinate_space_matches_legacy_policy_semantics(previous, current, verified):
    parent, child = _live_policy_contract(), _live_policy_contract()
    if previous:
        parent['coordinate_space'] = previous
    if current:
        child['coordinate_space'] = current
    evidence = policy.training_control_evidence(child, inherited=True, parent=dict(control_contract=parent))
    assert evidence['verified'] is verified
    assert policy.training_control_evidence(child, inherited=False)['verified'] is (current != 'real_model_rad')


def test_training_preserves_only_the_pinned_parent_contract(tmp_path):
    record = {'control_contract': _live_policy_contract()}
    lineage = {'input_checkpoint_sha256': native.digest(record)}
    native.atomic_json(tmp_path/'workbench-checkpoint.json', record)
    assert policy.verified_parent_record(tmp_path/'pretrained_model', lineage) == record
    assert policy.verified_parent_record(tmp_path, {}) is None
    native.atomic_json(tmp_path/'workbench-checkpoint.json', {'control_contract': None})
    with pytest.raises(native.DataError, match='changed'):
        policy.verified_parent_record(tmp_path, lineage)


@pytest.mark.parametrize('case', ['sealed', 'external', 'unproven_parent', 'override', 'degrees',
                                  'post_step', 'delta', 'missing_joint', 'wrong_order', 'no_action_time'])
def test_real_policy_requires_sealed_absolute_six_axis_timing(monkeypatch, case):
    contract = _live_policy_contract()
    inputs = {'observation.state': NS(shape=(6,)), **{
        'observation.images.'+name: NS(shape=(3, 480, 640)) for name in ('side', 'wrist')}}
    model = NS(config=NS(input_features=inputs, output_features={'action': NS(shape=(6,))}))
    record = {'control_contract': contract}
    docs = {}
    if case == 'external':
        record = {'external_official': True, 'control_contract': None}
        docs['policy_contract'] = contract
    elif case == 'unproven_parent':
        record['real_control_evidence'] = {'verified': False, 'reasons': ['parent_contract']}
    elif case == 'override':
        docs['policy_contract'] = dict(contract, control_hz=10)
    elif case == 'degrees':
        contract['action']['units'][-1] = 'degree'
    elif case == 'post_step':
        contract['observation']['phase'] = 'post_step'
    elif case == 'delta':
        contract['action']['meaning'] = 'delta'
    elif case == 'missing_joint':
        contract['joint_order'].pop()
    elif case == 'wrong_order':
        contract['joint_order'].reverse()
    elif case == 'no_action_time':
        contract['action'].pop('phase')
    monkeypatch.setattr(policy, 'load_policy', lambda *a, **kw: (model, None, None, record))
    plan = NS(stage='real_evaluation', scene=NS(calibration={}), scene_identity=contract['scene_identity'],
              effective_settings={'execution': {'mode': 'execute'}}, resolved_inputs={'policy': {'path': 'memory'}},
              input_documents=docs)
    if case == 'sealed':
        assert policy.policy_inputs(plan, 'b'*64)[-1] == contract
    else:
        with pytest.raises(native.DataError):
            policy.policy_inputs(plan, 'b'*64)
    if case == 'external':
        plan.stage = 'simulation_evaluation'
        assert policy.policy_inputs(plan, 'b'*64)[-1] == contract


def test_side_only_policy_binding_is_specific_to_simulation(monkeypatch):
    from robot_learning_workbench.data.io_primitives import digest
    from robot_learning_workbench.data.recording import policy_joint_contract

    identity = {'scene_id': 'scene', 'revision': 'r1', 'manifest_sha256': 'a' * 64}
    scene = NS(calibration={})
    contract = dict(schema_version=1, scene_identity=identity, calibration_sha256=digest({}), robot_model_sha256='urdf',
                    pose_frame='robot_base', control_hz=30, policy_tensor_dtype='float32',
                    cameras={'side': {'color': 'rgb', 'fps': 30., 'shape': [480, 640, 3]}},
                    **policy_joint_contract())
    model = NS(config=NS(input_features={'observation.state': NS(shape=(6,)),
                                        'observation.images.side': NS(shape=(3, 480, 640))},
                         output_features={'action': NS(shape=(6,))}))
    monkeypatch.setattr(policy, 'load_policy', lambda *args, **kwargs: (model, None, None, {'control_contract': contract}))
    prepared = NS(stage='simulation_evaluation', scene=scene, scene_identity=identity,
                  effective_settings={'execution': {}}, resolved_inputs={'policy': {'path': 'sealed'}}, input_documents={})
    assert policy.policy_inputs(prepared, 'urdf')[-1] == contract
    prepared.stage = 'real_evaluation'
    with pytest.raises(ValueError, match='cameras'):
        policy.policy_inputs(prepared, 'urdf')


def test_device_validation_and_evaluation_draft_defaults(monkeypatch, tmp_path):
    import torch
    from robot_learning_workbench.learning.policy import check_device, device_report
    from robot_learning_workbench.ui.pipeline_scripts import recipe_draft
    for stage in ('simulation_evaluation', 'offline_validation', 'real_evaluation'):
        assert recipe_draft(stage, tmp_path, 'mujoco')['execution']['inference_device'] == 'cuda:0'
    monkeypatch.setattr(torch.cuda, 'is_available', lambda: True)
    monkeypatch.setattr(torch.cuda, 'device_count', lambda: 1)
    with pytest.raises(ValueError, match='CUDA'):
        check_device('cuda:2', {})
    monkeypatch.setenv('ACCELERATE_USE_CPU', '1')
    with pytest.raises(ValueError, match='ACCELERATE_USE_CPU'):
        check_device('cuda', {}, training=True)
    model = NS(parameters=lambda: iter([torch.zeros(1)]))
    batch = {'observation.state': torch.zeros(1, 6)}
    assert device_report('cpu', model, batch)['inputs'] == 'cpu'
    with pytest.raises(ValueError, match='불일치'):
        device_report('cuda:0', model, batch)


def test_verified_execution_semantics_across_revisions_and_parent_chain():
    from robot_learning_workbench.data.control_contract import contract_differences, execution_semantics

    scene = dict(revision='r1', units='m_rad_s', robot={'model': 'so101'}, frames={'robot_base': [1, 2, 3]},
                 cameras={'wrist': {'translation': [0, 0, 1]}, 'side': {'translation': [1, 1, 1]}})
    roles = {'leader': {'sdk_sha256': '1'*64}, 'follower': {'sdk_sha256': '2'*64, 'profile_sha256': '3'*64}}
    inputs = {'calibration_set': {'roles': roles},
              'device_effective_calibration': {'path': '/mount/p2.json', 'files': {'p2.json': '4'*64}}}
    plan = NS(scene=NS(scene=scene, calibration={'records': {}}, files=()), resolved_inputs=inputs)
    basis = execution_semantics(plan)
    assert basis and len(basis) == 64
    scene['revision'] = 'r2'
    roles['leader']['sdk_sha256'] = '5'*64
    inputs['device_effective_calibration']['path'] = '/other/p2.json'
    assert execution_semantics(plan) == basis
    current = dict(_live_policy_contract(), execution_basis_sha256=basis)
    previous = dict(current, scene_identity={'revision': 'r1', 'manifest_sha256': 'e'*64}, calibration_sha256='d'*64)
    assert not contract_differences(current, previous)
    assert policy.training_control_evidence(current, inherited=True, parent={'control_contract': previous})['verified']
    target = {k: current[k] for k in ('scene_identity', 'calibration_sha256', 'robot_model_sha256', 'execution_basis_sha256')}
    assert not policy._compare_control(previous, **target)[1]
    for mapping, key, value in [(roles['follower'], 'sdk_sha256', '6'*64),
                                (scene['cameras']['wrist'], 'translation', [1, 0, 1]),
                                (inputs['device_effective_calibration']['files'], 'p2.json', '7'*64)]:
        original, mapping[key] = mapping[key], value
        changed = dict(current, execution_basis_sha256=execution_semantics(plan))
        assert 'execution_basis_sha256' in contract_differences(current, changed)
        assert not policy.training_control_evidence(changed, inherited=True, parent={'control_contract': current})['verified']
        assert 'execution_basis_sha256' in policy._compare_control(changed, **target)[1]
        assert not policy._compare_control(changed, **target, simulation=True)[1]
        mapping[key] = original
    assert contract_differences(current, dict(previous, control_hz=60)) == ['control_hz']
    assert contract_differences(dict(current, execution_basis_sha256=''), dict(previous, execution_basis_sha256=''))
    del roles['follower']
    assert execution_semantics(plan) is None
