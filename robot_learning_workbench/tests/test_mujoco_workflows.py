"""Mujoco workflows contracts and regressions."""

import av
import json
import mujoco
import numpy as np
import pytest
import shutil
import yaml

from concurrent.futures import as_completed, ThreadPoolExecutor
from authoring_fixture import observation_recipe
from dataclasses import replace
from pathlib import Path
from real2sim_builder.files import read, sha
from real2sim_builder.project import Project
from robot_learning_workbench import recipe
from robot_learning_workbench.data import native as n
from robot_learning_workbench.data.native import load_catalog, NativeRun, read_array
from robot_learning_workbench.engines.mujoco import source
from robot_learning_workbench.engines.mujoco.model import build_model, JOINTS, ModelConfig
from robot_learning_workbench.engines.mujoco.source import collect_episode
from robot_learning_workbench.engines.mujoco.state import read_sample, restore_episode
from robot_learning_workbench.recipe import prepare_recipe, read_recipe
from robot_learning_workbench.robot.control import checked_target
from robot_learning_workbench.run import preview_session, read_preview_frame
from scene_contract.package import load_scene, SceneIdentity
from test_recipe_preparation import recipe_preparation_registry as registry, scene, source_doc
from types import SimpleNamespace, SimpleNamespace as NS


# Joint data contract

def test_source_and_diagnostics_keep_distinct_gripper_ranges():
    from robot_learning_workbench.data.recording import collection_coordinates
    from robot_learning_workbench.engines.mujoco.source import source_target

    bounds = np.array([[-1., 1.]]*5 + [[-.174533, 1.74533]])
    binding = SimpleNamespace(limits=bounds)
    q = np.array([.11, -.22, .33, -.44, .55, -.12])
    np.testing.assert_array_equal(source_target(q, binding), q)
    np.testing.assert_allclose(collection_coordinates(q), [*q[:5], 0.], atol=1e-7)
    assert q[5] == -.12


# Mujoco multi env

ROOT=Path(__file__).resolve().parents[2]

def actual_model():
    s=json.loads((ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text());p=Path(s['package_root'])
    cfg=ModelConfig(tuple(s['initial_joint_rad'][n] for n in JOINTS),('cube_red',),json.loads((p/s['baseline_metadata']['compiled_physics']['asset_path']).read_text())['objects'])
    return build_model(load_scene(p/'scene.json'),cfg)

def test_four_actual_independent_states_render_contexts_and_single_native_publisher(tmp_path):
    import mujoco,threading
    model,b=actual_model();states=[mujoco.MjData(model) for _ in range(4)];threads=set();barrier=threading.Barrier(4);events=[]
    for i,d in enumerate(states):
        restore_episode(model,d,b,None);d.qpos[b.q_indices[0]]+=i*.01;mujoco.mj_forward(model,d)
    before=[d.qpos.copy() for d in states]
    with NativeRun(tmp_path/'out',{'stage':'source','seed':7}) as owner:
        segments=[owner.segment('env-'+str(i)) for i in range(4)]
        def collect(i):
            threads.add(threading.get_ident());barrier.wait(timeout=10)
            target=states[i].qpos[list(b.q_indices)].copy();target[0]+=.005
            result=collect_episode(model,states[i],b,segments[i],episode_id='e'+str(i),env_index=i,frames=2,read_target=lambda:target,events=events.append,commands=lambda:())
            return i,result
        with ThreadPoolExecutor(max_workers=4) as pool:
            for future in as_completed([pool.submit(collect,i) for i in range(4)]):
                i,(ep,media,snapshot,status)=future.result();assert status=='completed'
                segments[i].write_episode(ep,episode_id='e'+str(i),metadata={'env_index':i},media=media);segments[i].commit()
        untouched=states[1].qpos.copy();restore_episode(model,states[0],b,None)
        np.testing.assert_array_equal(states[1].qpos,untouched)
    catalog=load_catalog(tmp_path/'out');assert len(catalog.episodes)==4 and len(threads)==4
    for ep in catalog.episodes:
        i=ep.metadata['env_index'];np.testing.assert_array_equal(read_array(ep,'obs/policy/joint_pos')[0],before[i][list(b.q_indices)])
        assert {m['frames'] for m in ep.media.values()}=={2}
        assert read_sample(model,states[i],b,'post_step',1,env_index=i)['env_index']==i
    assert {e['payload']['env_index'] for e in events}==set(range(4))

def test_manual_commands_are_targeted_and_cancel_reaches_all_envs():
    from robot_learning_workbench.engines.mujoco.source import command_channels
    rows=iter([[{'command_id':'m','kind':'mark','env_index':3,'episode_id':'e3','payload':{'frame':2,'event':'grasp'}}],[{'command_id':'c','kind':'cancel'}]])
    channels,send=command_channels(lambda:next(rows,[]),lambda e:None,4)
    assert channels[0]()==[] and channels[3]()[0]['kind']=='cancel'
    assert {r['kind'] for r in channels[3]()}=={'cancel'}
    assert channels[1]()[0]['kind']=='cancel'

def test_peer_failure_interrupts_paused_loop_without_fake_cancel_ack():
    import pytest
    from robot_learning_workbench.engines.mujoco.source import command_channels
    events=[];polls,send=command_channels(lambda:(),events.append,4);send.stop()
    with pytest.raises(RuntimeError,match='Sibling'):polls[3]()
    assert events==[]

def test_vector_pause_is_global_and_step_is_explicitly_rejected():
    from robot_learning_workbench.engines.mujoco.source import command_channels
    queue=[{'command_id':'pause','kind':'pause','env_index':2,'episode_id':'e2'},{'command_id':'step','kind':'step','env_index':2,'payload':{'count':1}}];events=[]
    polls,send=command_channels(lambda:queue.copy() if not events else (),events.append,4,vector=True)
    send.refresh();assert send.paused() and events[0]['payload']['status']=='rejected'
    for poll in polls:
        rows=poll();assert rows==[{'command_id':'pause','kind':'pause'}]

def test_annotation_refuses_trimmed_source_without_fabricating_new_initial_state():
    import pytest
    from types import SimpleNamespace as NS
    from robot_learning_workbench.engines.mujoco.annotation import validate_source_ranges
    validate_source_ranges(NS(episodes=[NS(start=0,stop=None,num_frames=10),NS(start=0,stop=10,num_frames=10)]))
    with pytest.raises(ValueError,match='complete Source'):validate_source_ranges(NS(episodes=[NS(start=2,stop=8,num_frames=10)]))


# Mujoco workflows

MUJOCO_WORKFLOWS_ROOT=Path(__file__).resolve().parents[2]

def test_recorded_episode_keeps_pre_state_and_requested_command():
    from robot_learning_workbench.data.native import native_api
    before={'joint_positions':np.array([0.,1.,2.,3.,4.,1.]), 'eef_pose':np.eye(4), 'object_poses':{'cube_red':np.eye(4)}}
    after=dict(before,joint_positions=np.arange(6,dtype=float)+.01)
    episode=native_api()[0]();source.record_frame(episode,before,np.eye(4),np.ones(6),time_s=0.,requested=np.ones(6)*2,signals={})
    episode.pre_export()
    np.testing.assert_array_equal(episode.data['obs']['policy']['joint_pos'][0],before['joint_positions'])
    np.testing.assert_array_equal(episode.data['collection']['requested_action'][0],np.ones(6)*2)
    assert not np.array_equal(episode.data['obs']['policy']['joint_pos'][0],after['joint_positions'])
    assert episode.data['obs']['datagen_info']['eef_pose']['tool0'].dtype.__str__()=='torch.float32'

def test_control_cancel_and_stale_mark():
    events=[];state={'paused':False,'steps':0,'cancelled':False,'marks':[],'skipped':False}
    source.control_commands([{'command_id':'c','kind':'cancel','payload':{}}],state,events.append,tick=8,episode_id='a')
    assert state['cancelled'] and events[-1]['payload']['status']=='completed'
    source.control_commands([{'command_id':'m','kind':'mark','episode_id':'old','payload':{'frame':2,'event':'grasp'}}],state,events.append,tick=8,episode_id='a')
    assert events[-1]['payload']['status']=='rejected' and not state['marks']

def test_source_recipe_accepts_explicit_engine_input_and_duration(tmp_path):
    import yaml
    from robot_learning_workbench.recipe import read_recipe
    recipe={'schema_version':1,'stage':'source','engine':'mujoco','inputs':{'scene':'scene.json','device_profile':'leader.json','engine_config':'engine.json'},'execution':{'episodes':1,'episode_time_s':1.,'reset_time_s':0.},'output':{'directory':'out'},'objects':{'cube_red':{'placement':{'function':'placement.fixed_xy','params':{'frame':'workspace','support':'table','xy_m':[0,0]}}}}}
    p=tmp_path/'r.yaml';p.write_text(yaml.safe_dump(recipe));doc=read_recipe(p)
    assert doc.spec.execution['episode_time_s']==1.
    recipe['execution']['episode_time_s']=0;p.write_text(yaml.safe_dump(recipe))
    with pytest.raises(ValueError):read_recipe(p)

def test_actual_source_collect_publish_and_cancel(tmp_path):
    import mujoco
    from scene_contract.package import load_scene
    from robot_learning_workbench.engines.mujoco.model import build_model,ModelConfig,JOINTS
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    from robot_learning_workbench.data.native import NativeRun
    settings=json.loads((MUJOCO_WORKFLOWS_ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text());root=Path(settings['package_root'])
    cfg=ModelConfig(tuple(settings['initial_joint_rad'][n] for n in JOINTS),('cube_red',),json.loads((root/settings['baseline_metadata']['compiled_physics']['asset_path']).read_text())['objects'])
    model,b=build_model(load_scene(root/'scene.json'),cfg);data=mujoco.MjData(model);restore_episode(model,data,b,None)
    initial=data.qpos[list(b.q_indices)].copy();target=initial.copy();target[0]+=.01
    with NativeRun(tmp_path/'out',{'stage':'source','seed':4}) as run:
        segment=run.segment('a');ep,media,snapshot,status=source.collect_episode(model,data,b,segment,episode_id='one',frames=2,read_target=lambda:target,events=lambda e:None,commands=lambda:())
        assert status=='completed' and data.time==pytest.approx(2/30)
        segment.write_episode(ep,episode_id='one',metadata={'initial_snapshot':snapshot,'success_source':'recording_only'},media=media);segment.commit()
    saved=load_catalog(tmp_path/'out').episodes[0]
    np.testing.assert_array_equal(read_array(saved,'obs/policy/joint_pos')[0],initial)
    np.testing.assert_array_equal(read_array(saved,'joint_targets'),np.tile(target,(2,1)))
    assert all(v['shape']==[480,640,3] and v['frames']==2 for v in saved.media.values())
    with NativeRun(tmp_path/'cancel',{'stage':'source','seed':4}) as run:
        seg=run.segment('c');ep,media,_,status=source.collect_episode(model,data,b,seg,episode_id='two',frames=2,read_target=lambda:target,events=lambda e:None,commands=lambda:({'command_id':'cancel','kind':'cancel'},))
        assert status=='cancelled' and media=={}
        for kind in ('save','discard'):
            ep,media,_,status=source.collect_episode(model,data,b,seg,episode_id='two',frames=2,read_target=lambda:target,events=lambda e:None,commands=lambda:({'command_id':kind,'kind':kind},))
            assert status=='discarded' and not media
    assert not load_catalog(tmp_path/'cancel').episodes

def test_engine_recipe_rejects_missing_config_before_output(tmp_path):
    from types import SimpleNamespace
    plan=SimpleNamespace(engine='mujoco',stage='source',effective_settings={'execution':{'episodes':1,'seed':1}},input_documents={})
    with pytest.raises(ValueError,match='engine_config'):source.resolved_model_config(plan)

def test_manual_boundary_requires_physical_success_and_one_interior_mark():
    from robot_learning_workbench.engines.mujoco.annotation import accept_annotation
    assert accept_annotation(True,388,'manual',[203])==(True,203)
    assert accept_annotation(False,388,'manual',[203])==(False,None)
    for marks in ([],[0],[387],[203,204]):assert accept_annotation(True,388,'manual',marks)==(False,None)
    assert accept_annotation(True,388,'auto',[])==(True,None)

def test_step_ack_waits_for_actual_physics_steps():
    events=[];state=dict(paused=True,steps=0,cancelled=False,marks=[],skipped=False)
    source.control_commands([{'command_id':'two','kind':'step','payload':{'count':2}}],state,events.append,tick=7,episode_id='a')
    assert events==[]
    source.step_completed(state,events.append,7);assert events==[]
    source.step_completed(state,events.append,8)
    assert events[-1]['payload']=={'command_id':'two','status':'completed','applied_tick':8}

def test_source_collection_coordinate_retains_b02_float32_fraction():
    from robot_learning_workbench.data.recording import collection_coordinates
    from robot_learning_workbench.robot.calibration import LEGACY_MAPPER
    q=np.array([0.,.1,.2,.3,.4,LEGACY_MAPPER.gripper_zero_offset_rad
                +90*LEGACY_MAPPER.gripper_rad_per_percent])
    measured=q.copy()
    state=collection_coordinates(q)
    np.testing.assert_array_equal(state,np.array([0.,.1,.2,.3,.4,.9],dtype=np.float32))
    np.testing.assert_array_equal(q,measured)
    with pytest.raises(ValueError,match='finite'):
        collection_coordinates(np.array([0.,0,0,0,0,np.nan]))

def test_source_target_preserves_requested_and_rejects_outside_canonical_gripper():
    from types import SimpleNamespace
    b=SimpleNamespace(limits=np.tile([-4.,4.],(6,1)))
    raw=np.array([0.,0.,0.,0.,0.,-1.])
    assert np.all(source.source_target(raw,b)>=b.limits[:,0]) and np.all(source.source_target(raw,b)<=b.limits[:,1])
    assert raw[5]==-1.
    raw[5]=3.
    assert np.all(source.source_target(raw,b)>=b.limits[:,0]) and np.all(source.source_target(raw,b)<=b.limits[:,1])

def test_source_save_discard_commands_require_actual_recorded_frames():
    events=[];state=dict(paused=False,steps=0,cancelled=False,marks=[],skipped=False)
    source.control_commands([dict(command_id='save',kind='save')],state,events.append,tick=0,episode_id='a')
    assert state['save']  # Empty save ends the attempt; collector must never publish zero frames.
    source.control_commands([dict(command_id='save2',kind='save')],state,events.append,tick=3,episode_id='a')
    assert state['save']
    source.control_commands([dict(command_id='discard',kind='discard')],state,events.append,tick=3,episode_id='a')
    assert state['discard']

def test_annotation_requires_recorded_units_phase_and_order():
    from robot_learning_workbench.engines.mujoco.annotation import validate_recording
    from robot_learning_workbench.engines.mujoco.model import JOINTS
    recording=dict(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30,resolution=[640,480])
    validate_recording(recording)
    for key,value in [('units','degrees'),('observation_phase','post_step'),('joint_order',list(reversed(JOINTS)))]:
        with pytest.raises(ValueError):validate_recording({**recording,key:value})

def test_real_runner_source_resume_cancel_and_device_cleanup(tmp_path):
    import yaml
    from scene_contract.package import load_scene
    from scene_contract.transforms import resolve_transform
    from robot_learning_workbench.robot.calibration import mapper_from_scene,native_from_raw
    from robot_learning_workbench.recipe import prepare_recipe,read_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    from robot_learning_workbench.engines.mujoco.model import JOINTS
    from robot_learning_workbench.data.native import history
    settings=json.loads((MUJOCO_WORKFLOWS_ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text());root=Path(settings['package_root']);scene=load_scene(root/'scene.json')
    mapper=mapper_from_scene(scene,'leader',role='leader',phase='device_observation')
    class RecordedLeader:
        # Fake input device only; state/steps/cameras/Native writer remain real.
        precision_mapper=mapper
        last_raw={n:r['anchor_raw'] for n,r in mapper.profile['joints'].items()}
        closed=False;activated=False
        def connect(self):pass
        def activate(self):self.activated=True
        def read(self):return {n:native_from_raw(self.last_raw[n],mapper.profile['joints'][n]['motor']) for n in JOINTS},(0,0)
        def close(self):self.closed=True
    config=dict(initial_joint_rad=[settings['initial_joint_rad'][n] for n in JOINTS],active_object_ids=['cube_red'],object_physics=json.loads((root/settings['baseline_metadata']['compiled_physics']['asset_path']).read_text())['objects'])
    (tmp_path/'engine.json').write_text(json.dumps(config));(tmp_path/'leader.json').write_text(json.dumps({'calibration_id':'leader'}))
    pose=resolve_transform(scene.scene['frames'],source=scene.scene['objects']['table']['frame_id'],target='world')
    spec=dict(schema_version=1,stage='source',engine='mujoco',inputs={'scene':str(root/'scene.json'),'engine_config':'engine.json','device_profile':'leader.json'},execution={'episodes':1,'episode_time_s':.067,'reset_time_s':0.},output={'directory':'out'},objects={'cube_red':{'placement':{'function':'placement.fixed_xy','params':{'frame':'world','support':'table','xy_m':pose[:2,3].tolist()}}}})
    registry=load_registry(('robot_learning_workbench.tasks.placement',));path=tmp_path/'source.yaml'
    def prepare():path.write_text(yaml.safe_dump(spec));return prepare_recipe(read_recipe(path),tasks=registry)
    device=RecordedLeader();events=[];result=source.run(prepare(),leader=device,events=events.append,commands=lambda:())
    assert result.completed_episodes==1 and device.closed and device.activated
    first=load_catalog(tmp_path/'out');assert 1<=len(read_array(first.episodes[0],'joint_targets'))<=3
    assert events[-1]['kind']=='episode_committed'
    spec['inputs']['resume_dataset']=str(tmp_path/'out');spec['output']['directory']='resumed';spec['execution']['episodes']=2
    device=RecordedLeader();result=source.run(prepare(),leader=device,events=lambda e:None,commands=lambda:())
    assert result.completed_episodes==2 and device.closed
    assert all('seed'not in r for r in history(tmp_path/'resumed'))
    assert load_catalog(tmp_path/'out').identity==first.identity
    spec['inputs'].pop('resume_dataset');spec['output']['directory']='cancelled'
    device=RecordedLeader();result=source.run(prepare(),leader=device,events=lambda e:None,commands=lambda:({'command_id':'c','kind':'cancel'},))
    assert result.status=='cancelled' and not load_catalog(tmp_path/'cancelled').episodes and device.closed

def test_actual_annotation_cancel_never_publishes_partial_episode(tmp_path):
    import yaml
    from robot_learning_workbench.engines.mujoco import annotation
    from robot_learning_workbench.recipe import prepare_recipe,read_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    from robot_learning_workbench.data.native import history
    settings=json.loads((MUJOCO_WORKFLOWS_ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text())
    from mujoco_fixture import current_recordings
    original=current_recordings()[0]
    spec=dict(schema_version=1,stage='annotation',engine='mujoco',inputs={'scene':str(Path(settings['package_root'])/'scene.json'),'dataset':str(original)},execution={'mode':'auto'},functions={'acceptance':{'function':'pick_place.annotation','params':{'object':'cube_red','target':'cup_a'}}},output={'directory':str(tmp_path/'cancelled')})
    path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(spec));registry=load_registry(('robot_learning_workbench.tasks.pick_place',));plan=prepare_recipe(read_recipe(path),tasks=registry)
    events=[]
    def commands():
        if events[-1]['payload']['tick']==2:return ({'command_id':'c','kind':'cancel','episode_id':'recorded-input'},)
        return ()
    result=annotation.run(plan,events=events.append,commands=commands)
    assert result.status=='cancelled' and result.completed_episodes==0
    assert not load_catalog(plan.output_path).episodes
    assert history(plan.output_path)[0]['status']=='cancelled'
    assert not any(e['kind']=='episode_committed' for e in events)

def test_reset_cooldown_rejects_step_without_fake_completion():
    events=[];state=dict(paused=False,steps=0,cancelled=False,marks=[],skipped=False,inactive=True)
    source.control_commands([dict(command_id='s',kind='step',payload={'count':1})],state,events.append,tick=3,episode_id='old')
    assert events[-1]['payload']['status']=='rejected' and state['steps']==0


# Pipeline effective calibration

@pytest.fixture
def pipeline_scene(tmp_path):
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import write
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration
    from robot_learning_workbench.robot.effective_profile import approve_device_profile
    from robot_learning_workbench.robot.registration import bind_configuration
    from test_mujoco_model import native_reconstruction_execution_native_project as native_project

    workspace, project, mapping = native_project(tmp_path)
    scene = project.scene
    robot = project.root / scene['robot_model']['path']
    selected_device = workspace / 'devices/fixture'
    selected_device.mkdir(parents=True)
    write(selected_device / 'leader.json', {'role': 'leader'}, json_format=True)
    write(selected_device / 'capture.yaml', {'inputs': {'leader_device_profile': 'leader.json'}})
    bind_configuration(project.root, selected_device / 'capture.yaml', workspace)
    default_device = selected_device
    write(default_device / 'capture.yaml',
          {'inputs': {'robot_model': str(robot), 'calibration_profile': 'precision.json',
                      'leader_device_profile': 'leader.json'}})
    bind_configuration(project.root, selected_device / 'capture.yaml', workspace)
    write(default_device / 'precision.json', mapping['profile'], json_format=True)

    def approve(offset, name):
        fit = tmp_path / 'fit.json'
        EffectiveJointCalibration(offset_rad=(offset, 0., 0., 0., 0.),
                                  urdf_sha256=sha(robot), mapping_sha256=mapping['sha256']).save(fit)
        return approve_device_profile(default_device / 'capture.yaml', fit, robot, profile_name=name)

    def export(name, *, profile=None):
        if profile:
            scene.setdefault('reconstruction_state', {})['device_joint_calibration'] = read(profile)
        project.save_scene(scene)
        write(project.root / 'working/validation/report.json',
              {'passed': False, 'input_signature': project.signature()})
        destination = project.root / 'exports' / name
        export_revision(project, destination=destination, revision=name, allow_unvalidated=True,
                        native_options={'initial_joint_rad': [0.]*6})
        return destination / 'scene.json'

    return project, mapping, approve, export

def test_source_demo_native_targets_prefer_pinned_profile_and_preserve_leader(tmp_path, pipeline_scene):
    from types import SimpleNamespace

    from real2sim_builder.files import write
    from robot_learning_workbench.data.native import load_catalog, read_array
    from robot_learning_workbench.engines.mujoco import source
    from robot_learning_workbench.recipe import RecipeError, prepare_recipe, read_recipe, verify_prepared_inputs
    from robot_learning_workbench.robot.calibration import JOINTS

    project, _, approve, export = pipeline_scene
    export('without-profile')
    leader_q = [.1, .05, -.06, .04, .1, -.12]
    trajectories = {}

    class LeaderFixture:
        last_raw = {}
        precision_mapper = SimpleNamespace(
            calibrated_to_observation=lambda native, raw: dict(zip(JOINTS, native)),
            calibrated_to_urdf=lambda native: dict(zip(JOINTS, native)))

        def connect(self): pass

        def activate(self): pass

        def read(self): return leader_q, None

        def close(self): pass

    def run(label, reason, offset=0., expected_profile=None, enabled=True, exercise_retry=False):
        recipe = tmp_path / (label + '.yaml')
        execution = {'episodes': 1, 'episode_time_s': .3, 'reset_time_s': 0.}
        if not enabled:
            execution['device_effective_enabled'] = False
        write(recipe, dict(schema_version=1, stage='source', engine='mujoco',
                           inputs={'scene': str(project.root)},
                           execution=execution,
                           output={'directory': label}))
        plan = prepare_recipe(read_recipe(recipe))
        if expected_profile is not None:
            entry = plan.resolved_inputs['device_effective_calibration']
            assert entry['path'] == str(expected_profile)
            assert entry['files'][expected_profile.name] == sha(expected_profile)
        else:
            assert 'device_effective_calibration' not in plan.resolved_inputs
        events = []
        discarded_id = None
        sent_stale_save = False
        def commands():
            nonlocal discarded_id, sent_stale_save
            payload = events[-1]['payload']
            if exercise_retry and discarded_id is None and payload.get('tick') == 1:
                discarded_id = payload['episode_id']
                return ({'kind':'discard','command_id':'retry','episode_id':discarded_id,'payload':{'reason':'user'}},)
            if discarded_id is not None and not sent_stale_save and payload.get('tick') == 0:
                sent_stale_save = True
                return ({'kind':'save','command_id':'stale-save','episode_id':discarded_id},)
            return ()
        result = source.run(plan, events=events.append, commands=commands, leader=LeaderFixture())
        assert result.completed_episodes == 1
        phases = [(progress['source_phase'], progress['source_episode_number'])
                  for event in events if 'source_phase' in (progress := event['payload'].get('progress', {}))]
        assert phases == ([('resetting',1),('recording',1),('discarded',1)] if exercise_retry else []) + [
            ('resetting',1),('recording',1)]
        assert events[-1]['kind'] == 'episode_committed'
        catalog = load_catalog(plan.output_path)
        episode = catalog.episodes[0]
        assert episode.episode_id == 'source-1'
        assert len(list((plan.output_path / 'segments').iterdir())) == 1
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect((plan.output_path / 'collection.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
            assert db.execute('SELECT attempt FROM attempts').fetchall() == [(1,)]
            assert db.execute('SELECT count(*) FROM intents').fetchone() == (1,)
        assert not list((plan.output_path / '.staging').iterdir())
        if exercise_retry:
            assert any(event['kind'] == 'command_ack' and event['payload']['command_id'] == 'stale-save'
                       and event['payload']['status'] == 'rejected' for event in events)
        correction = episode.metadata['joint_correction']
        assert correction['enabled'] == bool(offset)
        if expected_profile is not None:
            assert correction['source'] == reason and correction['sha256'] == sha(expected_profile)
            assert catalog.execution['effective_joint_profile_sha256'] == correction['sha256']
        else:
            assert correction['reason'] == reason
        assert any('Sim 관절 보정' in event['payload']['message']
                   for event in events if event['kind'] == 'log')
        raw = read_array(episode, 'collection/requested_action')
        np.testing.assert_array_equal(raw, np.tile(leader_q, (len(raw), 1)))
        command = read_array(episode, 'commands/requested_joint_rad')
        expected = np.tile(leader_q, (len(raw), 1))
        expected[:, 0] += offset
        np.testing.assert_allclose(command, expected, atol=1e-12, rtol=0)
        np.testing.assert_allclose(read_array(episode, 'joint_targets'), expected, atol=1e-7, rtol=0)
        measured = read_array(episode, 'obs/policy/joint_pos')
        assert measured.shape == expected.shape and np.isfinite(measured).all()
        trajectories[label] = measured
        assert leader_q == [.1, .05, -.06, .04, .1, -.12]
        return plan

    run('missing', 'profile_missing', exercise_retry=True)
    device_profile = approve(.04, 'Fixture B-10')
    pinned_device = run('device', 'device', .04, device_profile)
    scene_entry = export('with-profile', profile=device_profile)
    approve(.09, 'Newer fixture profile')
    with pytest.raises(RecipeError, match='file bytes changed'):
        verify_prepared_inputs(pinned_device)
    run('packaged', 'scene', .04, scene_entry.parent / device_profile.name)
    run('disabled', 'disabled', enabled=False)
    np.testing.assert_array_equal(trajectories['disabled'],trajectories['missing'])
    np.testing.assert_array_equal(trajectories['packaged'],trajectories['device'])
    assert not np.allclose(trajectories['packaged'][:,0],trajectories['disabled'][:,0])
    assert (scene_entry.parent / device_profile.name).is_file()


# Position saturation

UPPER=1.7453264625997165

def bounds():
    b=np.tile([-3.,3.],(6,1));b[3]=[-UPPER,UPPER];return b

def test_recording_uses_applied_training_target_and_preserves_requested():
    from robot_learning_workbench.engines.mujoco.source import record_frame
    from robot_learning_workbench.data.native import native_api
    raw=np.zeros(6);raw[3]=UPPER;target=checked_target(raw,limits=bounds(),applied_dtype=np.float32)
    ep=native_api()[0]();sample={'eef_pose':np.eye(4),'joint_positions':np.zeros(6),'object_poses':{}}
    record_frame(ep,sample,np.eye(4),target,time_s=0,command_requested=raw,command_limits=bounds())
    ep.pre_export()
    np.testing.assert_array_equal(ep.data['joint_targets'][0].numpy(),target)
    np.testing.assert_array_equal(ep.data['commands']['requested_joint_rad'][0].numpy(),raw)
    assert ep.data['commands']['saturation_mask'][0,3]
    assert ep.data['commands']['saturation_delta_rad'][0,3]<0


# Real sim observation

def test_candidate_rerender_recipe_is_retired(tmp_path):
    p=tmp_path/'old.yaml';p.write_text(yaml.safe_dump({'schema_version':1,'stage':'paired_rerender','engine':'mujoco','inputs':{},'execution':{},'output':{'directory':'old'}}))
    with pytest.raises(ValueError,match='stage'):read_recipe(p)

def test_offline_pose_renderer_projects_measured_follower_state_without_physics_step(tmp_path):
    import numpy as np
    from robot_learning_workbench.robot.scene_render import SceneView
    from robot_learning_workbench.robot.pose_render import PoseRenderer
    from robot_learning_workbench.robot.session_devices import construct
    path,project,_=observation_recipe(tmp_path);plan=prepare_recipe(read_recipe(path));devices,_,_=construct(plan)
    view=SceneView(plan.scene.root/'scene.json',plan.engine,plan.resolved_inputs['engine_config']['path'],devices['follower'].precision_mapper.metadata())
    q=[0.,-1.5,1.4,1.1,0.,0.]
    with PoseRenderer(view,tmp_path/'render')as renderer:
        first=renderer.render(q);q[0]=.2;second=renderer.render(q)
    assert first['physics_steps']==second['physics_steps']==0
    np.testing.assert_array_equal(second['applied_sim_joint_rad'],q)
    assert second['scene_identity']['manifest_sha256']==plan.scene_identity['manifest_sha256']
    assert all(rgb.shape==(480,640,3)for rgb in second['images'].values())
    assert not np.array_equal(first['images']['side'],second['images']['side'])

def test_interactive_renderer_advances_physics_and_does_not_teleport_joints(tmp_path):
    import numpy as np
    from robot_learning_workbench.robot.scene_render import SceneView,create_renderer
    from robot_learning_workbench.robot.session_devices import construct
    path,project,_=observation_recipe(tmp_path);plan=prepare_recipe(read_recipe(path));devices,_,_=construct(plan)
    (registration,) = project.info['execution_packages']
    settings = project.root / registration['engine_profiles']['mujoco']['physics']
    view=SceneView(plan.scene.root/'scene.json',plan.engine,settings,devices['follower'].precision_mapper.metadata())
    with create_renderer(view,tmp_path/'physics') as renderer:
        q=np.array(renderer.binding.initial_joint_rad)
        qi,_=renderer.binding.object_indices['red_block']
        renderer.data.qpos[qi+2]+=.03
        raised=float(renderer.data.qpos[qi+2]);initial_time=float(renderer.data.time)
        first=renderer.render(q)
        assert first['physics_steps']>0,'Native Physics did not advance collision physics'
        for _ in range(11):last=renderer.render(q)
        assert float(renderer.data.time)>initial_time+.3
        assert float(renderer.data.qpos[qi+2])<raised-.02,'The block fell through neither time nor gravity: dynamics were skipped'
        target=q.copy();target[0]+=.2;response=renderer.render(target)
        assert not np.allclose(response['applied_sim_joint_rad'],target,rtol=0,atol=1e-6),'Measured q was teleported into the robot'
        assert response['sim_target_joint_rad']==pytest.approx(target)
        assert response['state_application']=='native_physics_joint_target'
        assert response['total_physics_steps']>first['total_physics_steps']
        assert response['sim_object_poses_world']['red_block']
        assert np.isfinite(response['sim_joint_delta_rad']).all()

@pytest.mark.parametrize('capture', [False, True])
def test_paired_session_starts_without_output_and_publishes_only_capture_reports(tmp_path, capture):
    import time
    from robot_learning_workbench.robot import real_sim
    path, _, _ = observation_recipe(tmp_path)
    plan = prepare_recipe(read_recipe(path))
    assert plan.effective_settings['execution']['device_source'] == 'memory'
    assert not plan.output_path.exists()
    progress = {}
    def record(event):
        if event['kind'] == 'status':
            progress.update(event['payload']['progress'])
        if event['kind'] == 'command_ack':
            assert event['payload']['status'] != 'rejected', event

    requested = False
    deadline = time.monotonic() + 30
    def commands():
        nonlocal requested
        assert time.monotonic() < deadline, progress
        assert not plan.output_path.exists()
        if progress.get('connection_phase') == 'ready':
            if not capture or progress.get('snapshots'):
                return [dict(kind='cancel', command_id='stop', payload={})]
            if not requested and progress.get('capture_ready'):
                requested = True
                return [dict(kind='session_snapshot', command_id='pair', payload={})]
        return [dict(kind='session_heartbeat', payload=dict(timestamp_ns=time.monotonic_ns()))]

    real_sim.run(plan, events=record, commands=commands)
    assert progress['session_state'] == 'DISCONNECTED'
    assert progress['snapshots'] == int(capture)
    if capture:
        assert [file.name for file in plan.output_path.iterdir()] == ['session-report.json']
        report = read(plan.output_path/'session-report.json')
        assert report['error'] is None and len(report['snapshots']) == 1
        images = report['snapshots'][0]['images']
        assert set(images) == {'side', 'wrist', 'sim_side', 'sim_wrist'}
        from PIL import Image
        for path in images.values():
            with Image.open(path) as image:
                assert image.size == (640, 480) and image.mode == 'RGB'
                image.verify()
    else:
        assert not plan.output_path.exists()


def test_real_sim_worker_keeps_native_pose_without_physics_between_previews(tmp_path):
    import time
    from robot_learning_workbench.robot.render_transport import RenderProcess
    from robot_learning_workbench.robot.session_devices import construct
    path,project,_=observation_recipe(tmp_path);plan=prepare_recipe(read_recipe(path));devices,_,_=construct(plan)
    plan.output_path.mkdir();mapping=devices['follower'].precision_mapper.metadata()
    q=[0.,-1.5,1.4,1.1,0.,0.]
    renderer=RenderProcess(plan,mapping)
    def wait_for(predicate):
        deadline=time.monotonic()+20
        while not predicate():
            renderer.poll();time.sleep(.01)
            assert time.monotonic()<deadline
    try:
        renderer.observe(q);wait_for(lambda:renderer.last_live is not None)
        first=renderer.last_live.copy()
        time.sleep(.2)
        renderer.capture({'id':'pair_tick','sample':{'q_measured':q}})
        result=None;deadline=time.monotonic()+20
        while result is None:
            result=renderer.poll();time.sleep(.01);assert time.monotonic()<deadline
        assert result['total_physics_steps']==first['total_physics_steps']==0
        assert result['simulation_time_s']==first['simulation_time_s']==0
        assert result['state_application']=='native_measured_joint_state'
    finally:renderer.close()
    assert not renderer.root.exists()

def test_scene_observation_rejects_changed_mapping_and_manifest(tmp_path):
    import copy,shutil,os
    from robot_learning_workbench.robot.scene_render import SceneView
    from robot_learning_workbench.robot.session_devices import construct
    path,project,_=observation_recipe(tmp_path);plan=prepare_recipe(read_recipe(path));devices,_,_=construct(plan);mapping=devices['follower'].precision_mapper.metadata()
    wrong=copy.deepcopy(mapping);wrong['sha256']='0'*64
    with pytest.raises(ValueError,match='hash|mapping'):SceneView(plan.scene.root/'scene.json',plan.engine,plan.resolved_inputs['engine_config']['path'],wrong)
    def owned_file(source,target):
        if Path(source).name=='manifest.json':return shutil.copyfile(source,target)
        os.link(source,target);return target
    root=tmp_path/'closed-scene';shutil.copytree(plan.scene.root,root,copy_function=owned_file)
    view=SceneView(root/'scene.json',plan.engine,plan.resolved_inputs['engine_config']['path'],mapping)
    manifest=root/'manifest.json';manifest.write_text(json.dumps(json.loads(manifest.read_text()),indent=3))
    with pytest.raises(ValueError,match='[Ii]dentity|[Mm]anifest|[Rr]evision'):view.verify()

def test_follower_motion_updates_native_scene_and_pair_uses_four_images_without_writes(tmp_path, monkeypatch):
    import time,numpy as np
    from robot_learning_workbench.robot.real_sim import RealSimSession
    from robot_learning_workbench.robot.session_devices import construct
    from robot_learning_workbench.robot.calibration import JOINTS,raw_from_native
    from robot_learning_workbench.data import video
    from real2sim_builder.capture import load_session
    path,project,_=observation_recipe(tmp_path);plan=prepare_recipe(read_recipe(path));devices,cameras,_=construct(plan);plan.output_path.mkdir();events=[]
    follower=devices['follower']
    preview = {}
    monkeypatch.setattr(video, '_preview_sink', lambda name, rgb, *_: preview.__setitem__(name, rgb))
    def forbidden(*args,**kwargs):raise AssertionError('Real/Sim must not write any motor register')
    follower.bus.sync_write=forbidden;follower.bus.write=forbidden
    s=RealSimSession(plan,devices,cameras,events=events.append)
    def until(predicate,seconds=20):
        deadline=time.monotonic()+seconds
        while not predicate():
            s.observe();time.sleep(.035)
            assert time.monotonic()<deadline,(s.state,[e['payload']for e in events if e['kind']=='command_ack'or e['kind']=='status'and e['payload'].get('progress',{}).get('error')][-3:])
    try:
        s.connect();until(lambda:s.state=='OBSERVING')
        statuses = [event['payload'] for event in events if event['kind'] == 'status']
        assert any('tick' in row and 'q_measured' in row['progress'] for row in statuses)
        assert any('tick' not in row and row['progress'].get('connection_phase') == 'ready'
                   for row in statuses)
        before = preview['sim_side']
        q=dict(zip(JOINTS,s.history[-1]['q_measured']));q['shoulder_pan']+=.15
        native=follower.precision_mapper.urdf_to_calibrated(q)
        measured_raw={n:round(raw_from_native(native[n],follower.motor_specs[n]))for n in JOINTS};original_read=follower.bus.sync_read
        follower.bus.sync_read=lambda name,normalize=False,**kwargs:dict(measured_raw)if name=='Present_Position'else original_read(name,normalize=normalize,**kwargs)
        until(lambda:abs(s.renderer.last_live['measured_q_rad'][0]-q['shoulder_pan'])<.01)
        assert not np.array_equal(before, preview['sim_side'])
        s.dispatch([{'kind':'session_snapshot','command_id':'pair','payload':{}}]);until(lambda:len(s.snapshots)==1)
        saved=s.snapshots[0];assert set(saved['images'])=={'side','wrist','sim_side','sim_wrist'}
        manifest,rows,_=load_session(saved['path']);assert manifest['command_source']=='measured_observation_no_training_action'
        shot=Path(saved['path']);pair=json.loads((shot/'pair.json').read_text());state=json.loads((shot/'state.json').read_text())
        assert state['q_command']is None and pair['physics_steps']==0
        assert pair['state_application']=='native_measured_joint_state'
        np.testing.assert_array_equal(pair['measured_q_rad'],saved['q_measured'])
        np.testing.assert_allclose(pair['sim_target_joint_rad'],saved['q_measured'],rtol=0,atol=1e-6)
        np.testing.assert_allclose(np.array(pair['applied_sim_joint_rad'])-pair['measured_q_rad'],pair['sim_joint_delta_rad'])
        assert pair['sim_object_poses_world'] and pair['simulation_time_s']==0
        assert 'scene_identity'in pair and 'candidate_identity'not in pair
        assert s.teleoperation is None
        s.dispatch([{'kind':'session_snapshot','command_id':'late','payload':{}},{'kind':'cancel','command_id':'stop','payload':{}}])
        assert s.terminal and s.cancelled and len(s.snapshots)==1
        assert any(e['kind']=='command_ack'and e['payload']['command_id']=='late'and e['payload']['status']=='rejected'for e in events)
        assert all(not d._connected for d in devices.values())
    finally:s.close()

def test_renderer_rejects_settings_changed_after_prepare_before_spawn(tmp_path,monkeypatch):
    from robot_learning_workbench.robot.render_transport import RenderProcess
    from robot_learning_workbench.robot.session_devices import construct
    import subprocess
    path,project,_=observation_recipe(tmp_path);plan=prepare_recipe(read_recipe(path));devices,_,_=construct(plan);plan.output_path.mkdir()
    settings=Path(plan.resolved_inputs['engine_config']['path']);settings.write_text(json.dumps(json.loads(settings.read_text()),indent=3))
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('Changed Prepared inputs must be rejected before spawning a render child'))
    with pytest.raises(ValueError,match='[Pp]repared|settings|changed'):RenderProcess(plan,devices['follower'].precision_mapper.metadata())

def test_legacy_finite_real_sim_is_inspection_only(tmp_path):
    path,project,data=observation_recipe(tmp_path);data['stage']='real_sim';data['inputs']={'scene':data['inputs']['scene'],'device_profile':data['inputs']['device_profile']};data['execution']={'mode':'observe_only','max_frames':3};path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError,match='mode|unknown'):read_recipe(path)


# Single task

TASK='Pick the red cube and place it in cup 1.'

def test_source_yaml_accepts_task_and_execution_contract_records_it(tmp_path,scene):
    doc=source_doc(tmp_path,execution={'num_episodes': 1, 'single_task': TASK})
    plan=recipe.prepare_recipe(doc,scene=scene,tasks=registry())
    from robot_learning_workbench.engines.mujoco.source import execution_contract
    from robot_learning_workbench.engines.mujoco.model import ModelConfig
    binding=SimpleNamespace(model_sha256='a'*64,urdf_sha256='d'*64,dynamic_objects=('cube_red',))
    result=execution_contract(plan,binding,ModelConfig((0,)*6,('cube_red',),{}))
    assert result['single_task']==TASK and 'seed'not in result
    for value in ('', '   ',123):
        with pytest.raises(recipe.RecipeError):source_doc(tmp_path,execution={'num_episodes': 1, 'single_task': value})


# Source function contract

@pytest.fixture
def plans(tmp_path,monkeypatch,scene):
    import uuid,sys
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

def _contract(plan,engine,tmp_path,monkeypatch):
    from robot_learning_workbench.engines.mujoco.source import execution_contract
    from robot_learning_workbench.engines.mujoco.model import ModelConfig
    return execution_contract(plan,NS(model_sha256='a'*64,urdf_sha256='b'*64,dynamic_objects=('cube_red',)),ModelConfig((0.,)*6,('cube_red',),{}))


@pytest.mark.parametrize('engine',['mujoco'])
def test_source_execution_binds_actual_function_parameters_for_every_input_kind(tmp_path,monkeypatch,plans,engine):
    plan=plans(.2);other=plans(.9);one=_contract(plan,engine,tmp_path,monkeypatch);two=_contract(other,engine,tmp_path,monkeypatch)
    assert one['source_functions']['metrics']['params']['threshold']==.2
    assert one['source_functions']['signals.seen']['params']['threshold']==.2
    assert n.semantic_identity(one)!=n.semantic_identity(two)
    # Real Source append accepts the identical producer, but never parameter drift.
    from test_native_dataset import episode
    root=tmp_path/'native'
    with n.NativeRun(root,one)as run:
        seg=run.segment('first');claim=run.claim_attempt(seg);seg.write_episode(episode(),episode_id='one');seg.record_attempt(claim,status='success',episode_id='one');seg.commit()
    before={p:n.file_sha256(p)for p in root.rglob('*')if p.is_file()}
    with pytest.raises(n.DataError,match='source_functions'):n.NativeRun(root,two,append=True)
    assert before=={p:n.file_sha256(p)for p in root.rglob('*')if p.is_file()}
    with n.NativeRun(root,one,append=True)as run:assert len(n.load_catalog(run.root).episodes)==1

def test_single_mujoco_source_records_the_same_task_metrics_and_signals(tmp_path,plans):
    import mujoco
    from scene_contract.package import load_scene
    from robot_learning_workbench.engines.mujoco import source
    from robot_learning_workbench.engines.mujoco.model import ModelConfig,build_model,JOINTS
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    root=Path(__file__).resolve().parents[2]
    settings=json.loads((root/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text());package=Path(settings['package_root'])
    physics=json.loads((package/settings['baseline_metadata']['compiled_physics']['asset_path']).read_text())['objects']
    cfg=ModelConfig(tuple(settings['initial_joint_rad'][name]for name in JOINTS),('cube_red',),physics,
                    physics_timestep_s=1/210,decimation=7)
    model,b=build_model(load_scene(package/'scene.json'),cfg);data=mujoco.MjData(model);restore_episode(model,data,b,None)
    target=data.qpos[list(b.q_indices)].copy();plan=plans(.2)
    with n.NativeRun(tmp_path/'single',{'stage':'source','seed':4})as owner:
        segment=owner.segment('one')
        ep,media,initial,status=source.collect_episode(model,data,b,segment,plan=plan,episode_id='single',frames=3,
            read_target=lambda:target,events=lambda _:None,commands=lambda:())
        assert status=='completed';segment.write_episode(ep,episode_id='one',media=media);segment.commit()
    ep=n.load_catalog(owner.root).episodes[0]
    np.testing.assert_array_equal(n.read_array(ep,'metrics/pre_step/metrics/threshold'),[.2]*3)
    np.testing.assert_array_equal(n.read_array(ep,'obs/events/seen').reshape(-1),[0,1,1])
    assert n.read_array(ep,'obs/policy/joint_vel').shape==(3,6)

def test_mujoco_accepts_30_hz_with_a_one_ulp_rounding_difference(plans):
    from robot_learning_workbench.engines.mujoco.source import resolved_model_config

    settings=dict(initial_joint_rad=[0.]*6,active_object_ids=['cube_red'],object_physics={},
                  physics_timestep_s=1/210,decimation=7)
    cfg=resolved_model_config(plans(.2),settings)
    assert cfg.physics_timestep_s==1/210 and cfg.decimation==7
    with pytest.raises(ValueError,match='30Hz'):
        resolved_model_config(plans(.2),{**settings,'physics_timestep_s':1/211})


# Source preview marker

def marker_model():
    bodies=''.join(f'''<body name="link{i}" pos="{i*.1} 0 .15">
        <joint name="{name}" axis="0 0 1" range="-2 2"/>
        <geom type="sphere" size=".01" mass=".1" rgba=".2 .2 .2 1" contype="0" conaffinity="0"/>
        {('<site name="tool0" size=".04" pos="0 0 .05" rgba="0 1 0 1"/>' if i==0 else '')}
        </body>''' for i,name in enumerate(JOINTS))
    actuators=''.join(f'<position joint="{name}" kp="10"/>'for name in JOINTS)
    model=mujoco.MjModel.from_xml_string(f'''<mujoco><option timestep="{1/30}" gravity="0 0 0"/>
        <worldbody><light pos="0 0 2"/><geom type="plane" size="1 1 .1" rgba=".5 .5 .5 1"/>
        <camera name="side" pos="0 0 1"/><camera name="wrist" pos="0 0 1"/>{bodies}</worldbody>
        <actuator>{actuators}</actuator></mujoco>''')
    data=mujoco.MjData(model);mujoco.mj_forward(model,data)
    binding=SimpleNamespace(model_sha256='0'*64,scene_identity=SceneIdentity('fixture','marker','0'*64),
        q_indices=tuple(range(6)),v_indices=tuple(range(6)),actuator_ids=tuple(range(6)),
        limits=np.tile([-2.,2.],(6,1)),world_from_robot_base=np.eye(4),object_body_ids={},
        eef_id=model.site('tool0').id,decimation=1,width=640,height=480)
    return model,data,binding

def green_pixels(rgb):
    rgb=rgb.astype(int)
    return int(((rgb[:,:,1]>150)&(rgb[:,:,1]>rgb[:,:,0]+70)&(rgb[:,:,1]>rgb[:,:,2]+70)).sum())

def test_source_preview_and_mp4_hide_tool_marker_with_one_render_per_camera(tmp_path,monkeypatch):
    model,data,binding=marker_model();before=data.site_xpos[binding.eef_id].copy()
    from real2sim_builder.rendering import mujoco_display_rgb
    option = mujoco.MjvOption()
    option.sitegroup[:] = 0
    with mujoco.Renderer(model, height=480, width=640) as renderer:
        renderer.update_scene(data, camera='wrist', scene_option=option)
        expected = mujoco_display_rgb(renderer.render())
    rgba=model.site_rgba.copy();run=tmp_path/'run';run.mkdir()
    renders=[];render=mujoco.Renderer.render
    def counted(renderer,*args,**kwargs):renders.append(True);return render(renderer,*args,**kwargs)
    monkeypatch.setattr(mujoco.Renderer,'render',counted)
    with preview_session(run,lambda _:None,interval_s=0):
        episode,media,_,status=collect_episode(model,data,binding,SimpleNamespace(folder=tmp_path/'media'),
            episode_id='source-1',frames=2,read_target=lambda:np.zeros(6),events=lambda _:None,commands=lambda:())
        assert status=='completed' and episode.seed is None
        for camera,path in media.items():
            metadata,ppm=read_preview_frame(run,camera)
            preview=np.frombuffer(ppm.split(b'\n255\n',1)[1],np.uint8).reshape(480,640,3)
            assert green_pixels(preview)==0,'tool0 leaked into the Source preview'
            if camera == 'wrist':
                np.testing.assert_array_equal(preview, expected)
            assert metadata['frame_index']==1
            with av.open(str(path))as container:frames=list(container.decode(video=0))
            assert len(frames)==2
            assert all(green_pixels(frame.to_ndarray(format='rgb24'))==0 for frame in frames), 'tool0 leaked into training MP4'
    np.testing.assert_array_equal(data.site_xpos[binding.eef_id],before)
    np.testing.assert_array_equal(model.site_rgba,rgba)
    assert data.time==2/30  # Preview drawing cannot advance the simulation.
    assert len(renders)==4  # Two cameras * two frames, with no extra preview render.
    assert episode.data['initial_state']

def test_clean_camera_retains_green_object_material_and_tool_coordinates():
    from robot_learning_workbench.engines.mujoco.rendering import camera_rgb
    model,data,binding=marker_model()
    # A green physical object is not a debug marker and must stay in the RGB.
    model.geom_rgba[model.body('link2').geomadr[0]]=[0,1,0,1]
    before=data.site_xpos[binding.eef_id].copy()
    with mujoco.Renderer(model,height=480,width=640)as renderer:
        clean=camera_rgb(renderer,data,'wrist')
        repeated=camera_rgb(renderer,data,'wrist')
    assert green_pixels(clean)>0
    np.testing.assert_array_equal(clean,repeated)
    np.testing.assert_array_equal(data.site_xpos[binding.eef_id],before)
    assert data.time==0


# Source safety ui

def test_source_saturates_gripper_without_changing_requested():
    limits=np.tile([-4.,4.],(6,1));limits[5]=[-0.17,0.9]
    b=SimpleNamespace(limits=limits)
    raw=np.array([0.,0.,0.,0.,0.,-1.]);target=source.source_target(raw,b)
    assert target[5]==limits[5,0] and raw[5]==-1.

def test_normal_source_target_is_byte_preserved():
    b=SimpleNamespace(limits=np.tile([-3.,3.],(6,1)));target=np.array([.1,-.2,.3,-.4,.5,.6])
    np.testing.assert_array_equal(source.source_target(target,b),target)


# Task objects

def test_source_task_flags_are_boolean_and_recorded_separately_from_creation_list(tmp_path,scene):
    from robot_learning_workbench.engines.mujoco.source import execution_contract
    from robot_learning_workbench.engines.mujoco.model import ModelConfig
    objects={name:{'task_object':task,'placement':{'function':'placement.fixed_xy','params':{'frame':'workspace','support':'marker_top','xy_m':[.02,-.24]}}}for name,task in [('cube_red',False),('cube_blue',True)]}
    plan=recipe.prepare_recipe(source_doc(tmp_path,objects),scene=scene,tasks=registry())
    assert plan.object_order==('cube_red','cube_blue')
    assert list(plan.effective_settings['task_objects'])==['cube_blue']
    b=SimpleNamespace(model_sha256='a'*64,urdf_sha256='b'*64,dynamic_objects=plan.object_order)
    recorded=execution_contract(plan,b,ModelConfig((0,)*6,plan.object_order,{}))
    assert recorded['task_objects']==['cube_blue'] and recorded['active_objects']==['cube_red','cube_blue']
    objects['cube_red'].pop('task_object')
    only_blue=recipe.prepare_recipe(source_doc(tmp_path,objects),scene=scene,tasks=registry())
    assert list(only_blue.effective_settings['task_objects'])==['cube_blue']
    objects['cube_blue']['task_object']='true'
    with pytest.raises(recipe.RecipeError):source_doc(tmp_path,objects)


def test_mujoco_recorded_resume_keeps_previous_episodes_before_vector_dispatch(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from test_native_dataset import recorded_continuation

    plan, cfg = recorded_continuation(tmp_path, 'mujoco')
    model = mujoco.MjModel.from_xml_string('<mujoco/>')
    monkeypatch.setattr(source, 'resolved_model_config', lambda *_:{})
    monkeypatch.setattr(source, 'build_model', lambda *_:(model, SimpleNamespace(model_sha256='model')))
    monkeypatch.setattr(source, 'execution_contract', lambda *_:dict(cfg))
    monkeypatch.setattr(source, 'collect_streams', lambda *args, **kw:args[-1])
    opts = source.run_recorded(plan, events=lambda _:None, commands=lambda:())
    assert opts['episodes'] == 3 and opts['previous_episodes'] == 1
    assert [row.episode_id for row in load_catalog(plan.output_path).episodes] == ['source-1']
