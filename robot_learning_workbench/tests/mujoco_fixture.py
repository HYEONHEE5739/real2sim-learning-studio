"""Fresh physics recordings for runner tests, never relabel historical data."""
import pytest
import atexit
from functools import lru_cache
from pathlib import Path
import tempfile


def task_project(root, *, isaac=False):
    """Publish a new measured arm, three independent blocks, two open cups and a workspace."""
    from authoring_fixture import native_project
    from real2sim_builder.files import write
    from real2sim_builder.export import export_revision
    from real2sim_builder.scene import value
    import copy
    import numpy as np
    _, project, _ = native_project(root)
    scene = project.scene
    template = scene['objects'].pop(1)
    def add(name, role, pos, dimensions, geometry=None):
        item = copy.deepcopy(template)
        transform = np.eye(4)
        transform[:3,3] = pos
        item.update(id=name, role=role, pose=value(transform.tolist(),'measured'),
                    dimensions=value(dimensions,'measured'))
        if geometry:
            item.update(visual=geometry,collision=copy.deepcopy(geometry))
        if role != 'manipulable_object':
            item['physics']['mass_kg'] = value(None)
        scene['objects'].append(item)
    for i,color in enumerate(('red','blue','green')):
        add('cube_'+color,'manipulable_object',[i*.055,-.22,.012],[.024]*3)
    add('marker','workspace',[.12,-.22,.00025],[.25,.18,.0005])
    for i,name in enumerate(('cup_a','cup_b')):
        add(name,'receptacle',[.20+.11*i,.16,.0315],[.07,.07,.063],
            dict(type='container',round=True,wall=value(.0027,'measured'),bottom_diameter_m=.058))
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    asset = None
    if isaac:
        from real2sim_builder.exporters.isaac_robot import author_articulation
        asset = author_articulation(project.root/scene['robot_model']['path'], root/'arm.usdc',
                                    nominal_sha=scene['robot_model']['model_sha256'])
    folder = project.root/'exports'/'blocks'
    export_revision(project,destination=folder,allow_unvalidated=True,isaac_robot_asset=asset,
                    native_options={'initial_joint_rad':[0.]*6})
    return folder


@lru_cache(maxsize=2)
def task_package(isaac=False):
    tmp = tempfile.TemporaryDirectory(prefix='workbench-physics-')
    atexit.register(tmp.cleanup)
    return task_project(Path(tmp.name),isaac=isaac)


def task_config(*, isaac=False):
    config = dict(initial_joint_rad=[0.]*6, active_object_ids=['cube_red'], object_physics={})
    if isaac:
        config['isaac'] = {'physics_timestep_s':1/240, 'decimation':8}
    return config


def task_recipe(stage='datagen', *, isaac=False):
    from checkpoint_fixture import official_checkpoint
    root = task_package(isaac)
    inputs = dict(scene=str(root/'scene.json'))
    objects = {'cube_'+color:dict(placement=dict(function='placement.fixed_xy',
               params=dict(frame='world',support='table',xy_m=[i*.055,-.22])))
               for i,color in enumerate(('red','blue','green'))}
    functions = {}
    if stage == 'datagen':
        inputs.update(dataset=str(current_recordings(isaac)[1]))
        execution = dict(seed=1047, target_successes=1, max_attempts=2)
        functions['acceptance'] = dict(function='pick_place.v8_datagen', params=dict(object='cube_red',target='cup_a'))
    else:
        inputs.update(policy=str(official_checkpoint()), engine_config=str(root/'execution_profiles.json'))
        execution = dict(seed=1047,episodes=1,timeout_s=1.,task_instruction='pick red cube')
        functions['success'] = dict(function='pick_place.v8_evaluation',params=dict(object='cube_red',target='cup_a'))
    return dict(schema_version=1,stage=stage,engine='isaaclab' if isaac else 'mujoco',inputs=inputs,
                execution=execution,objects=objects,functions=functions,output=dict(directory='new'))


@lru_cache(maxsize=2)
def current_recordings(isaac=False):
    """Run the real local recorder. Supply a synthetic labelled interval for the Mimic loader."""
    import mujoco, yaml, torch
    from robot_learning_workbench.data.native import NativeRun
    from robot_learning_workbench.engines.mujoco import source
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    temporary=tempfile.TemporaryDirectory(prefix='workbench-mujoco-fixture-')
    atexit.register(temporary.cleanup)
    folder=Path(temporary.name)
    package=task_package(isaac)
    from authoring_fixture import fake_device_inputs
    device, profile = fake_device_inputs(folder, 'leader')
    placements = {'cube_'+color:dict(placement=dict(function='placement.fixed_xy',
                  params=dict(frame='world',support='table',xy_m=[i*.055,-.22])))
                  for i,color in enumerate(('red','blue','green'))}
    spec=dict(schema_version=1,stage='source',objects=placements,engine='mujoco',
        inputs=dict(scene=str(package/'scene.json'),device_profile=device,leader_calibration_profile=profile,engine_config=str(package/'execution_profiles.json')),
        execution=dict(episodes=1,episode_time_s=1.,reset_time_s=0.),output=dict(directory=str(folder/'source')))
    path=folder/'source.yaml'
    path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path),tasks=load_registry(('robot_learning_workbench.tasks.placement',)))
    cfg=source.resolved_model_config(plan)
    model,b=source.build_model(plan.scene,cfg)
    data=mujoco.MjData(model)
    restore_episode(model,data,b,None)
    execution=source.execution_contract(plan,b,cfg)
    with NativeRun(folder/'source',execution) as owner:
        segment=owner.segment('recorded-input')
        claim=owner.claim_attempt(segment)
        episode,media,snapshot,status=source.collect_episode(model,data,b,segment,
            episode_id='recorded-input',frames=40,read_target=lambda:b.initial_joint_rad.copy(),
            events=lambda _:None,commands=lambda:())
        assert status=='completed'
        segment.write_episode(episode,episode_id='recorded-input',metadata={'success_source':'recording_only','initial_snapshot':snapshot},media=media)
        segment.record_attempt(claim,status='success',episode_id='recorded-input')
        segment.commit()
    labels = episode.data['obs']['datagen_info'].setdefault('subtask_term_signals',{})
    labels['grasp'] = (torch.arange(40)>=19).unsqueeze(1)
    annotation = dict(execution, stage='annotation',annotation_mode='manual')
    if isaac:
        annotation.update(engine='isaac',model_config={**task_config(isaac=True),'active_object_ids':list(b.dynamic_objects)})
    with NativeRun(folder/'annotation',annotation) as owner:
        segment = owner.segment('synthetic-label')
        claim = owner.claim_attempt(segment)
        segment.write_episode(episode,episode_id='labelled',metadata={'success_source':'synthetic interval'})
        segment.record_attempt(claim,status='success',episode_id='labelled')
        segment.commit()
    return folder/'source',folder/'annotation'


def workspace_scene(sheet_z):
    from types import SimpleNamespace
    import numpy as np
    def frame(z):
        pose=np.eye(4);pose[2,3]=z
        return {'parent':'world','T_parent_from_frame':pose.tolist(),'state':'reference'}
    def box(role,frame_id,dimensions):
        return {'role':role,'frame_id':frame_id,'collision':{'kind':'primitive','primitive':'box','dimensions_m':dimensions}}
    return SimpleNamespace(scene={
        'frames':{'world':{'parent':None,'T_parent_from_frame':np.eye(4).tolist(),'state':'reference'},
                  'table_frame':frame(.025),'object_marker':frame(sheet_z),'red_frame':frame(.08)},
        'objects':{'table':box('support','table_frame',[1.,.8,.05]),
                   'marker':box('workspace','object_marker',[.15,.15,.0005]),
                   **{'cube_'+color:box('task_object','red_frame',[.024,.024,.024]) for color in ('red','blue','green')}},
        'supports':{'table':{'object_id':'table'}}})


def _random_plan(tmp_path):
    import yaml
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    root=Path(__file__).resolve().parents[2]
    spec=task_recipe()
    for item in spec['objects'].values():item['placement']={'function':'placement.random_workspace','params':{'frame':'object_marker','support':'table','workspace':'marker'}}
    from mujoco_fixture import current_recordings
    spec['inputs']['dataset']=str(current_recordings()[1])
    spec['output']['directory']=str(tmp_path/'dataset');spec['execution']['max_attempts']=1
    path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(spec,sort_keys=False))
    return prepare_recipe(read_recipe(path),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))


def prepared_evaluation(tmp_path, *, envs=None):
    import yaml
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    root=Path(__file__).resolve().parents[2]
    spec=task_recipe('simulation_evaluation');spec['output']['directory']=str(tmp_path/'out')
    spec['execution']['timeout_s']=.1
    if envs is not None:
        spec['execution'].update(env_num=envs, episodes=2)
    from checkpoint_fixture import official_checkpoint
    spec['inputs']['policy'] = str(official_checkpoint(scene_path=spec['inputs']['scene']))
    p=tmp_path/'evaluation.yaml';p.write_text(yaml.safe_dump(spec,sort_keys=False))
    return prepare_recipe(read_recipe(p),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))


@pytest.fixture
def plans(tmp_path,monkeypatch,scene):
    import uuid,sys
    from robot_learning_workbench import recipe
    from authoring_fixture import source_doc
    from robot_learning_workbench.tasks.registry import load_registry
    name='source_contract_'+uuid.uuid4().hex;path=tmp_path/(name+'.py')
    path.write_text('''from dataclasses import dataclass
from robot_learning_workbench.tasks.registry import FunctionSpec
from robot_learning_workbench.tasks.pick_place import SignalValue
@dataclass(frozen=True)
class Params:
 threshold:float=.2
def metric(sample,*,params):return {'threshold':params.threshold,'tick':sample['tick']}
class Tracker:
 def __init__(self,p,dt):self.p=p;self.dt=dt
 def update(self,sample):
  assert self.dt==sample['dt_s']
  return SignalValue(sample['tick']>=self.p.threshold,sample['tick'],sample['phase'],{})
def tracker(*,params,episode):return Tracker(params,episode['control_dt_s'])
FUNCTIONS={'contract.metric':FunctionSpec(kind='metrics',stages={'source'},engines={'independent'},params_type=Params,callable=metric),
 'contract.tracker':FunctionSpec(kind='tracker',stages={'source'},engines={'independent'},params_type=Params,callable=tracker,bindings={'source':{'phase':'pre_step'}})}
''')
    monkeypatch.syspath_prepend(str(tmp_path));tasks=load_registry(('robot_learning_workbench.tasks.placement',name))
    def build(threshold):
        functions={'metrics':{'function':'contract.metric','params':{'threshold':threshold}},
                   'signals':{'seen':{'function':'contract.tracker','params':{'threshold':threshold}}}}
        return recipe.prepare_recipe(source_doc(tmp_path,functions=functions),scene=scene,tasks=tasks,inputs={})
    yield build
    sys.modules.pop(name,None)


def _expert_rollout_fixture(root, monkeypatch, *, expert_round=1, policy_identity='a'*64,
                            training_lineage=None, scene_identity=None, execution_basis=None, cancel=False, intervene=True,
                            saturate=False, same_target=False, first_step_failure=None, loaded_policy=None):
    """Actual worker rollout and Native publication, synthetic model, camera, policy and operator."""
    import numpy as np
    from types import SimpleNamespace as NS
    from robot_learning_workbench.data import native as n
    from contextlib import nullcontext
    from robot_learning_workbench.engines.mujoco import evaluation, source, state, control
    from robot_learning_workbench.preview import preview_session, read_preview_frame
    from robot_learning_workbench.recipe import FunctionBinding
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench import ipc, run
    from robot_learning_workbench.tasks.evaluation import evaluation_execution

    binding = FunctionBinding('success','fixture.success','predicate',None,'post_step',{},())
    opts = dict(expert_round=expert_round, episodes=1, seed=1, timeout_s=.2, task_instruction='pick red cube')
    if expert_round is None:
        del opts["expert_round"]
    if first_step_failure:
        opts['episodes'] = 2
    plan = NS(stage='simulation_evaluation', engine='mujoco',
               function_bindings={'success':binding}, input_documents={},
              tasks=NS(functions={'fixture.success':NS(callable=lambda row,params:False)}),
              effective_settings={'execution':opts})
    record = dict(step=20,checkpoint_id=policy_identity,training_lineage=training_lineage or dict(
        feedback_evaluations=[], feedback_history_status='recorded', input_checkpoint_id=None))
    from checkpoint_fixture import labelled_execution
    cfg = labelled_execution(None)
    cfg.update(stage='simulation_evaluation', partition='unpartitioned')
    if scene_identity is not None:
        cfg['scene_identity'] = scene_identity
    if execution_basis:
        cfg['execution_basis'] = execution_basis
    cfg['recording'].update(position_target_policy='saturation_inward_v1', joint_targets_role='applied')
    if loaded_policy:
        record = loaded_policy[3]
    execution = evaluation_execution(plan,cfg,record)
    data = NS(time=0., qvel=np.zeros(6), frame=0)
    b = NS(world_from_robot_base=np.eye(4), limits=np.tile([-1.,1.],(6,1)), v_indices=range(6),decimation=1)
    model = NS(opt=NS(timestep=1/30))
    kin = NS(forward_kinematics=lambda _:np.eye(4))
    actions, queue, pending, previewed, final = [], [], [], [], []
    resets = [[], [], []]
    journal = root.with_name(root.name+'-ipc')
    sent = []
    if first_step_failure:
        journal.mkdir()
        run._status(journal, 'running', 'running', request_id='one')
        worker = dict(seq=0, context={}, seen_commands=set(), command_seq=0, frame_progress={})
        handle = run.RunHandle(journal.name, 'one', journal)

    def sample(model, data, b, phase, tick, **kwargs):
        if first_step_failure == 'after' and phase == 'post_step':
            raise RuntimeError('post-step failed')
        return dict(phase=phase,tick=tick,object_poses={},joint_order=JOINTS,
                    joint_positions=np.full(6,data.frame*.01),eef_pose=np.eye(4))

    def step(model, data, b, target):
        actions.append(target.copy())
        if first_step_failure == 'unknown':
            raise RuntimeError('physics failed')
        data.frame += 1
        data.time = data.frame/30

    def policy_reset():
        queue.clear()
        resets[0].append(data.frame)

    def infer(policy, pre, post, batch, **kwargs):
        t = data.frame
        if first_step_failure == 'reject' and polls == 1:
            raise evaluation.ActionRejected('unsafe policy action', {})
        assert abs(float(batch['observation.state'][0,0]) - t*.01) < 1e-6
        assert abs(float(batch['observation.images.side'][0,0,0,0])*255 - t*20) < 1e-4
        if t in (2, 5) and intervene:
            assert not queue and all(t in called for called in resets)
        queue.append(t)
        return np.full((1,6), .1+t*.01)

    bundle = (NS(reset=policy_reset, config=NS(n_action_steps=2)),
              NS(reset=lambda:resets[1].append(data.frame)), NS(reset=lambda:resets[2].append(data.frame)),
              record, {'joint_order':JOINTS})
    polls = 0
    def commands():
        nonlocal polls
        polls += 1
        assert polls < 60, 'No progress at paused correction boundary'
        rows, pending[:] = pending.copy(), []
        if first_step_failure:
            for row in rows:
                assert ipc.send_command(handle, row).status == 'queued'
                sent.append(row)
            routed = ipc._poll_commands(journal, worker, plan.stage, plan=plan)
            if rows:
                assert ipc.send_command(handle, rows[0]).status == 'accepted'
            return routed
        return rows

    def events(event):
        if first_step_failure and event['kind'] in ('status', 'command_ack'):
            ipc._stage_event(journal, worker, event)
        if event['kind'] != 'status' or expert_round is None:
            return
        progress = event['payload']['progress']
        t = event['payload']['tick']
        command = dict(command_id='request-'+str(polls), episode_id=event['payload']['episode_id'], env_index=0)
        if progress.get('expert_paused'):
            assert progress['expert_tick'] == t
            assert progress['expert_joint_rad'] == [t*.01]*6
            for view in ('side','wrist'):
                meta, _ = read_preview_frame(root, view)
                assert meta['frame_index'] == t and meta['generation'] == progress['expert_preview'][view]
            previewed.append(t)
            if cancel and t == 1:
                pending.append(dict(command,kind='cancel'))
            elif not intervene or t in (2,5):
                pending.append(dict(command,kind='resume'))
            else:
                requested = [2.0]*6 if saturate and t == 1 else [.3+t*.02]*6
                if same_target:
                    requested = [.1+t*.01]*6
                pending.append(dict(command,kind='step',payload=dict(count=1,tick=t,target_rad=requested)))
                if first_step_failure == 'cancel':
                    pending.append(dict(kind='cancel', command_id='stop'))
        elif progress['expert_paused'] is None:
            final.append((progress['expert_tick'],progress['expert_frames']))
        elif t == 3 and intervene:
            pending.append(dict(command,kind='pause'))

    with n.NativeRun(root,execution) as owner, monkeypatch.context() as patch:
        patch.setattr(evaluation,'episode_renderer',lambda *args:nullcontext(None))
        patch.setattr(evaluation,'camera_rgb',lambda r,d,k:np.full((480,640,3),d.frame*20+60*(k=='wrist'),np.uint8))
        patch.setattr(source,'initial_arrays',lambda *a:dict(articulation={},rigid_object={}))
        patch.setattr(state,'snapshot',lambda *a:{})
        patch.setattr(state,'read_sample',sample)
        if loaded_policy:
            bundle = (*loaded_policy, record['control_contract'])
        else:
            patch.setattr(evaluation,'infer',infer)
        patch.setattr(control,'step',step)
        fatal = first_step_failure in ('unknown','after')

        def rollout(segment, claim):
            episode,media,report = evaluation.rollout(plan,model,data,b,kin,bundle,segment,claim,
                                                      events=events,commands=commands)
            if not fatal:
                assert '_exception' not in report, report.get('_exception')
            return episode,media,report

        expectation = pytest.raises(RuntimeError, match='failed') if fatal else nullcontext()
        with preview_session(root,events,interval_s=100), expectation as failure:
            evaluation.run_evaluation_attempts(owner,execution,reset=lambda:None,rollout=rollout,events=events)
        if fatal:
            assert failure.value.effect == 'unknown' and len(actions) == 1
        if first_step_failure:
            def receipts(row):
                return [e['payload'] for e in ipc.read_events(journal).items
                        if e['kind']=='command_ack' and e['payload']['command_id']==row['command_id']]
            first = receipts(sent[0])
            expected = {'unknown':['accepted'], 'after':['accepted','completed']}.get(
                first_step_failure, ['accepted','rejected'])
            assert [r['status'] for r in first] == expected
            assert ipc.send_command(handle, sent[0]).status == expected[-1]
            if first_step_failure in ('cancel','reject'):
                assert first[-1]['reason']
                assert len(actions) == (0 if first_step_failure == 'cancel' else 6)
            if first_step_failure == 'after':
                assert first[-1]['applied_tick'] == 0
            if first_step_failure != 'reject':
                assert previewed == [0] and len(n.history(root)) == 1
                return n.load_catalog(root)
            assert sent[1]['episode_id'] == 'evaluation-2'
            assert [r['status'] for r in receipts(sent[1])] == ['accepted','completed']
            assert ipc.send_command(handle, sent[1]).applied_tick == 0
            assert not ipc._poll_commands(journal, worker, plan.stage, plan=plan)
            assert previewed.pop(0) == 0
            assert final.pop(0) == (0, 0)
        if expert_round is None:
            assert len(actions) == 6 and np.isfinite(actions).all()
        else:
            assert previewed == ([0,1] if cancel else list(range(6)) if intervene else [0])
        if not cancel and expert_round:
            assert final == [(6, 4 if intervene else 0)]
    catalog = n.load_catalog(root)
    if not cancel:
        np.testing.assert_array_equal(n.read_array(catalog.episodes[0],'joint_targets'), actions)
    return catalog
