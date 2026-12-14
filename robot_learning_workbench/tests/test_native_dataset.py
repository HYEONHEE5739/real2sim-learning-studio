"""Native dataset contracts and regressions."""

import av
import errno
import json
import numpy as np
import os
import pytest
import subprocess
import sys
import time

from pathlib import Path
from robot_learning_workbench import run
from robot_learning_workbench.data import lerobot as l, native as n, video
from robot_learning_workbench.data.native import (
    DataError,
    history,
    load_catalog,
    native_api,
    NativeRun,
)
from robot_learning_workbench.data.video import AsyncVideoWriter
from types import SimpleNamespace


# Dataset append

def dataset_append_execution():
    return dict(stage='source',engine='mujoco',scene_identity={'revision':'r'},model_sha256='model',calibration={},task_code={},seed=7,recording={'joint_order':['q'],'position_target_policy':'saturation_inward_v1'},active_objects=['cube'],partition='unpartitioned',rng_policy='source_base_seed_plus_attempt_minus_one',episodes=2)

def add(owner):
    import torch
    number=max((r['attempt'] for r in history(owner.root)),default=0)+1
    segment=owner.segment('source-'+str(number));claim=owner.claim_attempt(segment);ep=native_api()[0]();ep.data={'actions':torch.zeros((2,7))};ep.success=True
    segment.write_episode(ep,episode_id='source-'+str(number));segment.record_attempt(claim,status='success',episode_id='source-'+str(number));segment.commit()

def test_same_path_append_keeps_old_official_bytes_and_unique_ids(tmp_path):
    path=tmp_path/'data';cfg=dataset_append_execution()
    with NativeRun(path,cfg) as run:add(run);add(run)
    before=load_catalog(path);original={ep.file:ep.file.read_bytes() for ep in before.episodes};dataset_id=before.identity.dataset_id
    with NativeRun(path,{**cfg,'episodes':4},append=True) as run:add(run);add(run)
    after=load_catalog(path);assert after.identity.dataset_id==dataset_id
    assert [e.episode_id for e in after.episodes]==['source-1','source-2','source-3','source-4']
    assert all(p.read_bytes()==data for p,data in original.items()) and len(history(path))==4

def test_collection_ledger_is_bounded_and_copied_independently_on_resume(tmp_path):
    cfg = dataset_append_execution()
    source = tmp_path / 'source'
    with NativeRun(source, cfg) as writer:
        initial_files = set(source.iterdir())
        add(writer)
        add(writer)
        abandoned = writer.segment('unfinished')
        writer.claim_attempt(abandoned)
    assert set(source.iterdir()) == initial_files
    assert source / 'collection.sqlite3' in initial_files
    assert not ({'.claims', 'attempts'} & {p.name for p in initial_files})
    n.recover(source, acknowledge_interrupted=True)
    with n.resume_to(source, tmp_path/'next', {**cfg, 'episodes':4}) as writer:
        assert writer.segment('source-1').episodes[0].episode_id == 'source-1'
        with pytest.raises(DataError, match='claimed but not published'):
            writer.segment('unfinished')
        next_segment = writer.segment('next')
        assert next_segment.claim['target'].startswith('segments/00000003-')
        assert writer.claim_attempt(next_segment)['attempt'] == 4
    assert [r['attempt'] for r in history(source)] == [1,2,3]
    assert n.recover_unlocked(source) == []


def test_append_mismatch_and_concurrent_owner_cannot_modify_dataset(tmp_path):
    path=tmp_path/'data';cfg=dataset_append_execution()
    with NativeRun(path,cfg) as owner:
        add(owner)
        with pytest.raises(DataError):NativeRun(path,cfg,append=True)
    raw=(path/'run.json').read_bytes()
    for field in ['scene_identity','model_sha256','recording','stage']:
        with pytest.raises(DataError):NativeRun(path,{**cfg,field:'different'},append=True)
        assert (path/'run.json').read_bytes()==raw
    with pytest.raises(DataError):NativeRun(path,cfg)

def test_explicit_append_marks_dead_incomplete_attempt_unknown_never_promotes(tmp_path):
    path=tmp_path/'data';cfg=dataset_append_execution()
    with NativeRun(path,cfg) as run:
        add(run);segment=run.segment('source-2');run.claim_attempt(segment)
    with NativeRun(path,cfg,append=True) as run:add(run)
    assert [e.episode_id for e in load_catalog(path).episodes]==['source-1','source-3']
    assert [r['status'] for r in history(path)]==['success','interrupted_unknown','success']
    assert not (path/'segments/00000001-source-2').exists()

def test_additional_success_goal_and_attempt_budget_are_separate(tmp_path):
    from robot_learning_workbench.data.native import collection_settings
    cfg=dataset_append_execution();path=tmp_path/'data'
    with NativeRun(path,cfg) as run:
        add(run);add(run)
        s=run.segment('source-3');c=run.claim_attempt(s);s.record_attempt(c,status='failure');s.commit()
    settings=collection_settings({'num_episodes':2,'resume':True,'max_attempts':5},path,stage='datagen')
    assert settings['target_successes']==4 and settings['max_attempts']==8
    assert settings['previous_episodes']==2 and settings['requested_additions']==2

def test_recorded_source_can_use_its_original_initial_without_placement_override(tmp_path):
    import yaml
    from robot_learning_workbench.recipe import read_recipe
    spec={'schema_version':1,'stage':'source','engine':'mujoco','inputs':{'scene':'scene.json','source_dataset':'original'},'execution':{'num_episodes':2},'output':{'directory':'new'}}
    path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(spec));assert not read_recipe(path).spec.objects
    spec['inputs'].pop('source_dataset');spec['inputs']['device_profile']='leader.json';path.write_text(yaml.safe_dump(spec))
    assert not read_recipe(path).spec.objects  # Live input may keep the Scene's default layout.
    spec['inputs']['source_dataset']='original';path.write_text(yaml.safe_dump(spec))
    with pytest.raises(ValueError,match='cannot be combined'):read_recipe(path)


# Live preview

def test_real_video_writer_publishes_bounded_current_rgb_and_cleans(tmp_path):
    root=tmp_path/'run-a';root.mkdir();events=[];image=np.zeros((480,640,3),np.uint8);image[:,:,1]=177
    with run.preview_session(root,events.append,interval_s=0):
        with_writer=video.AsyncVideoWriter(tmp_path/'side.mp4')
        for _ in range(7):with_writer.write(image)
        with_writer.close()
        meta,ppm=run.read_preview_frame(root,'side')
        assert meta['run_id']=='run-a' and meta['generation']==7 and meta['frame_index']==6
        assert ppm.endswith(image.tobytes())
        assert len(list((root/'preview').glob('side-*.ppm')))==2
        assert len(events)==7
    assert not (root/'preview').exists()
    assert run.read_preview_frame(root,'side') is None

def test_preview_generation_and_run_identity_prevent_stale_mixing(tmp_path):
    root=tmp_path/'one';root.mkdir();image=np.zeros((480,640,3),np.uint8)
    with run.preview_session(root,lambda _:None,interval_s=0):
        with_writer=video.AsyncVideoWriter(tmp_path/'wrist.mp4');with_writer.write(image);with_writer.close()
        meta,ppm=run.read_preview_frame(root,'wrist');path=root/'preview'/('wrist-'+str(meta['slot'])+'.ppm')
        path.write_bytes(ppm.replace(b'one ',b'old ',1))
        assert run.read_preview_frame(root,'wrist') is None

def test_display_failure_does_not_drop_recording(tmp_path):
    root=tmp_path/'test';root.mkdir();events=[]
    with run.preview_session(root,events.append,interval_s=0):
        (root/'preview').rmdir();(root/'preview').write_text('controlled IO failure')
        writer=video.AsyncVideoWriter(tmp_path/'side.mp4');writer.write(np.zeros((480,640,3),np.uint8));writer.close()
        assert writer.frames==1 and any(e['kind']=='log' for e in events)
    assert (tmp_path/'side.mp4').is_file()

def test_preview_setup_failure_never_prevents_stage(tmp_path):
    root=tmp_path/'test';root.mkdir();(root/'preview').write_text('existing path')
    events=[];ran=False
    with run.preview_session(root,events.append):ran=True
    assert ran and (root/'preview').read_text()=='existing path'
    assert any(e['kind']=='log' for e in events)

def test_preview_selected_env_has_full_resolution_and_bounded_storage(tmp_path):
    root=tmp_path/'run';root.mkdir();events=[];image=np.zeros((480,640,3),np.uint8)
    with run.preview_session(root,events.append,interval_s=0):
        run.select_preview_env(root,3)
        a=video.AsyncVideoWriter(tmp_path/'a/side.mp4',env_index=0);b=video.AsyncVideoWriter(tmp_path/'b/side.mp4',env_index=3)
        a.write(image);assert run.read_preview_frame(root,'side') is None
        image[:,:,2]=200;b.write(image);b.close();a.close()
        meta,raw=run.read_preview_frame(root,'side');assert meta['env_index']==3 and meta['shape']==[480,640,3]
        assert raw.endswith(image.tobytes()) and meta['published_monotonic_ns']>0
    assert not (root/'preview').exists()

def test_pair_preview_has_four_bounded_channels(tmp_path):
    root=tmp_path/'pair';root.mkdir();rgb=np.full((480,640,3),77,np.uint8)
    with run.preview_session(root,lambda _:None,interval_s=0):
        for name in('side','wrist','sim_side','sim_wrist'):
            video._preview_sink(name,rgb,1,0,0)
            assert run.read_preview_frame(root,name)[0]['camera']==name
        assert len(list((root/'preview').glob('*.ppm')))==4


# Native crash

def kill_at_marker(code,root):
    marker=root/'ready'
    child=subprocess.Popen([sys.executable,'-B','-c',code,str(root)],env=os.environ.copy(),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        deadline=time.monotonic()+30
        while not marker.exists():
            if child.poll() is not None:raise AssertionError(child.communicate())
            if time.monotonic()>deadline:raise AssertionError('child did not reach controlled boundary')
            time.sleep(.02)
        child.kill();child.communicate(timeout=10)
        assert child.returncode==-9
    finally:
        if child.poll() is None:child.kill();child.wait(timeout=10)

def test_killed_hdf5_child_only_exposes_prior_sealed_segment(tmp_path):
    code='''
import sys,time,json,torch
from pathlib import Path
from robot_learning_workbench.data import native as n
root=Path(sys.argv[1]);cfg=json.loads((root/'execution.json').read_text())
r=n.NativeRun(root/'run',cfg)
def episode():
 e=n.native_api()[0]();e.data={'actions':torch.zeros((3,7))};e.success=True;return e
s=r.segment('sealed');a=r.claim_attempt(s);s.write_episode(episode(),episode_id='first');s.record_attempt(a,status='success',episode_id='first');s.commit()
s=r.segment('unfinished');r.claim_attempt(s);s.write_episode(episode(),episode_id='partial');s.handler.flush()
(root/'ready').write_text('ready');time.sleep(300)
'''
    import json
    (tmp_path/'execution.json').write_text(json.dumps(native_crash_execution()))
    kill_at_marker(code,tmp_path)
    catalog=n.load_catalog(tmp_path/'run');assert [e.episode_id for e in catalog.episodes]==['first']
    handler=n.open_native(catalog.episodes[0]);assert len(handler.load_episode('demo_0','cpu').data['actions'])==3;handler.close()
    before=n.file_sha256(catalog.episodes[0].file)
    with pytest.raises(n.DataError):n.resume_to(tmp_path/'run',tmp_path/'blocked',native_crash_execution())
    report=n.recover(tmp_path/'run',acknowledge_interrupted=True)
    assert report['interrupted_attempts']==[2] and not report['staging_promoted']
    with n.resume_to(tmp_path/'run',tmp_path/'resumed',native_crash_execution()) as run:
        s=run.segment('next');assert run.claim_attempt(s)['attempt']==3
    assert n.file_sha256(catalog.episodes[0].file)==before

def test_killed_lerobot_child_cannot_invalidate_prior_finalized_dataset(tmp_path):
    import json
    with n.NativeRun(tmp_path/'source',native_crash_execution()) as run:
        s=run.segment('one');s.write_episode(native_crash_episode(),episode_id='first');s.commit()
    good=l.materialize(run.root,tmp_path/'good')
    before={str(p.relative_to(good)):n.file_sha256(p) for p in good.rglob('*') if p.is_file()}
    code='''
import sys,time,numpy as np
from pathlib import Path
from robot_learning_workbench.data import lerobot as l
root=Path(sys.argv[1]);d=l.create_staging(root/'pending',features={'action':{'dtype':'float64','shape':(6,),'names':None}},fps=30)
for i in range(3):d.add_frame({'action':np.zeros(6,dtype=np.float64),'task':'hold'})
d.save_episode();(root/'ready').write_text('ready');time.sleep(300)
'''
    kill_at_marker(code,tmp_path)
    assert not (tmp_path/'pending').exists()
    with pytest.raises(n.DataError):l.create_staging(tmp_path/'pending',features={},fps=30)
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    assert len(LeRobotDataset('workbench/native',root=good,video_backend='pyav'))==3
    assert before=={str(p.relative_to(good)):n.file_sha256(p) for p in good.rglob('*') if p.is_file()}


# Native dataset

def episode(frames=3):
    from isaaclab.utils.datasets import EpisodeData
    import torch
    e=EpisodeData();e.data={'actions':torch.arange(frames*7,dtype=torch.float64).reshape(frames,7),'joint_targets':torch.ones((frames,6),dtype=torch.float64),'obs':{'policy':{'joint_pos':torch.zeros((frames,6),dtype=torch.float64)},'timestamp':torch.arange(frames,dtype=torch.float64).reshape(-1,1)/30}}
    e.seed=1047;e.success=True;return e

def execution(stage='datagen'):
    return {'stage':stage,'seed':1047,'scene_identity':{'scene_id':'scene','revision':'v8','manifest_sha256':'a'*64},'calibration':'cal1','task_code':'b'*64,'ik':{'solver':'pinocchio_dls','policy':'best_effort','code_sha256':'c'*64,'model_sha256':'d'*64,'frame':'robot_base/tool0','joint_order':['a','b','c','d','e'],'parameters':{'damping':.001},'safety':{'max_arm_command_jump_rad':.5},'seed_reference':'measured_model_q'},'max_attempts':10,'target_successes':3,'engine':'mujoco','recording':{'phase':'pre_step','joint_order':['a','b','c','d','e','gripper'],'units':'model_rad'},'model_sha256':'d'*64,'active_objects':['cube_red'],'partition':'unpartitioned','rng_policy':'attempt_seed_v1','annotated_input':{'sha256':'e'*64},'source_pool_order':['demo_0']}

def test_official_segment_multi_episode_pending_then_atomic_publish(tmp_path):
    run=n.NativeRun(tmp_path/'data',execution())
    segment=run.segment('batch-1',request={'input':'one'})
    a=segment.write_episode(episode(),episode_id='one',metadata={'phase':'pre_step','lineage':['source1']})
    segment.write_episode(episode(4),episode_id='two')
    assert not n.load_catalog(run.root).episodes
    published=segment.commit();assert len(published.episodes)==2
    run.close();catalog=n.load_catalog(run.root)
    assert catalog.kind=='native' and [e.episode_id for e in catalog.episodes]==['one','two']
    assert catalog.episodes[0].num_frames==3 and catalog.episodes[0].metadata['phase']=='pre_step'
    reader=n.open_native(catalog.episodes[0]);loaded=reader.load_episode(a,'cpu');reader.close()
    assert loaded.data['actions'].numpy().dtype==np.float64
    assert len(list(run.root.rglob('*.hdf5')))==1
    assert not list(run.root.rglob('*descriptor*')) and not (run.root/'dataset.json').exists()

def test_same_intent_is_idempotent_but_unknown_intent_not_restarted(tmp_path):
    run=n.NativeRun(tmp_path/'data',execution());seg=run.segment('batch',request={'x':1});seg.write_episode(episode(),episode_id='a');seg.commit()
    assert run.segment('batch',request={'x':1}).published
    with pytest.raises(n.DataError):run.segment('batch',request={'x':2})
    pending=run.segment('unknown',request={})
    with pytest.raises(n.DataError):run.segment('unknown',request={})
    pending.abort();run.close()

def test_partial_official_write_cannot_publish_or_hide_prior_commits(tmp_path,monkeypatch):
    run=n.NativeRun(tmp_path/'data',execution());first=run.segment('first');first.write_episode(episode(),episode_id='one');first.commit()
    before=(run.root/'segments/00000000-first/data.hdf5').read_bytes()
    segment=run.segment('broken');original=__import__('h5py').Group.create_dataset
    def fail(group,name,*args,**kw):
        if group.name.endswith('/obs'):raise OSError('disk full')
        return original(group,name,*args,**kw)
    with monkeypatch.context() as patch:
        patch.setattr(__import__('h5py').Group,'create_dataset',fail)
        with pytest.raises(OSError):segment.write_episode(episode(),episode_id='bad')
    with pytest.raises(n.DataError):segment.commit()
    run.close();assert [e.episode_id for e in n.load_catalog(run.root).episodes]==['one']
    assert (run.root/'segments/00000000-first/data.hdf5').read_bytes()==before

def test_new_run_releases_writer_lock_when_initialization_fails(tmp_path, monkeypatch):
    root = tmp_path / 'run'

    def fail(*args, **kwargs):
        raise OSError('provenance write failed')

    monkeypatch.setattr(n, 'atomic_json', fail)
    with pytest.raises(OSError, match='provenance write failed') as error:
        n.NativeRun(root, execution())
    # Keep the failed constructor and its lock reachable through the traceback.
    with n._inactive(root) as lock:
        assert not lock.closed and error.traceback

def test_published_segments_are_no_longer_pending(tmp_path):
    with n.NativeRun(tmp_path / 'run', execution()) as run:
        pending = run.segment('pending')
        for number in range(3):
            segment = run.segment(f'batch-{number}')
            segment.write_episode(episode())
            assert segment.commit() is segment.commit()
            assert run._pending == [pending]
    assert pending.closed
    assert len(n.load_catalog(run.root).episodes) == 3

def test_episode_media_location_preserves_catalog_and_publication_identity(tmp_path):
    path = tmp_path / 'side.mp4'
    writer = AsyncVideoWriter(path, width=16, height=16)
    for _ in range(3):
        writer.write(np.zeros((16, 16, 3), dtype=np.uint8))
    writer.close()
    with NativeRun(tmp_path / 'run', execution()) as owner:
        segment = owner.segment('batch')
        for i in range(2):
            segment.write_episode(episode(), episode_id=f'ep-{i}', media={'side': path})
        published = segment.commit()
        catalog = load_catalog(owner.root)
        assert owner.publication_index().identity == catalog.identity
        header = published.path / 'segment.json.gz'
        manifest = n.read_json(header)
        for i, ep in enumerate(catalog.episodes):
            stored = published.path / f'demo_{i}/side.mp4'
            assert Path(ep.media['side']['path']) == stored
            assert stored.samefile(path)
            manifest['episodes'][ep.key]['media']['side']['path'] = f'media/{ep.key}/side.mp4'
        assert not (published.path / 'media').exists()
        # Closure and the publication inventory can change without changing content.
        run_fields = {k:v for k,v in owner.record.items() if k not in ('closed', 'published_segments')}
        assert catalog.identity.metadata_sha256 == n.digest(
            {'run': run_fields, 'segments': [manifest], 'metadata': owner.metadata})
        # A historical segment physically used media/<episode>/<view>.mp4.
        (published.path/'media').mkdir()
        for ep in catalog.episodes:
            (published.path/ep.key).rename(published.path/'media'/ep.key)
        n.atomic_json(header,manifest)
        restored = load_catalog(owner.root)
        assert restored.identity == catalog.identity
        assert all(Path(ep.media['side']['path']).samefile(path) for ep in restored.episodes)
        manifest['episodes']['demo_0']['media']['side']['path'] = 'media/demo_1/side.mp4'
        n.atomic_json(header,manifest)
        with pytest.raises(DataError, match='media.path'):
            load_catalog(owner.root)
        manifest['episodes']['demo_0']['media']['side']['path'] = 'demo_1/side.mp4'
        n.atomic_json(header, manifest)
        with pytest.raises(DataError, match='media.path'):
            load_catalog(owner.root)


@pytest.mark.parametrize('failure', ['frame_count', 'cross_mount'])
def test_invalid_or_unstageable_media_cannot_mutate_hdf5(tmp_path, monkeypatch, failure):
    from robot_learning_workbench.data.video import AsyncVideoWriter

    media = {}
    for camera, frames in [('side', 3), ('wrist', 2 if failure == 'frame_count' else 3)]:
        path = tmp_path / f'{camera}.mp4'
        writer = AsyncVideoWriter(path, width=16, height=16)
        for _ in range(frames):
            writer.write(np.zeros((16, 16, 3), dtype=np.uint8))
        writer.close()
        media[camera] = path

    link = os.link

    def link_side_only(source, target):
        if Path(source).stem == 'wrist':
            raise OSError(errno.EXDEV, 'simulated filesystem boundary')
        return link(source, target)

    with n.NativeRun(tmp_path / 'run', execution()) as run:
        segment = run.segment('batch')
        segment.write_episode(episode(), episode_id='good')
        if failure == 'cross_mount':
            monkeypatch.setattr(os, 'link', link_side_only)
        with pytest.raises(n.DataError) as error:
            segment.write_episode(episode(), episode_id='bad', media=media)
        assert error.value.code == ('DATA_INVALID' if failure == 'frame_count' else 'SHARING_UNAVAILABLE')
        assert segment.handler.demo_count == 1
        assert not list(segment.folder.rglob('*.mp4'))
        with pytest.raises(n.DataError, match='failed/closed segment'):
            segment.commit()

def test_real_evaluation_publishes_camera_media_across_filesystems(tmp_path, monkeypatch):
    from robot_learning_workbench.data.real_evaluation import RealEvaluationRecording

    def cross_mount(*args, **kwargs):
        raise OSError(errno.EXDEV, 'simulated filesystem boundary')

    # Other Native callers retain their same-filesystem hardlink contract.
    monkeypatch.setattr(os, 'link', cross_mount)
    plan = SimpleNamespace(output_path=tmp_path / 'real-run', effective_settings={'execution': {}})
    recording = RealEvaluationRecording(plan)
    row = dict(timestamp_ns=0, q_measured=[0.] * 6, policy_action_model_rad=[0.] * 6,
               policy_observation_model_rad=[0.] * 6)
    try:
        recording.add(row, {'side': np.zeros((16, 16, 3), dtype=np.uint8)})
        assert recording.save({'status': 'COMPLETE', 'mode': 'observe_only'}) == 1
        temporary_media = Path(recording.temp.name) / 'side.mp4'
        media = n.load_catalog(plan.output_path).episodes[0].media['side']
        assert media['frames'] == 1 and media['fps'] == '30'
        assert n.file_sha256(media['path']) == n.file_sha256(temporary_media)
    finally:
        recording.close()
    assert not temporary_media.exists() and Path(media['path']).is_file()

def test_attempt_seed_budget_and_resume_share_closed_native_files(tmp_path):
    run=n.NativeRun(tmp_path/'original',execution());seg=run.segment('batch')
    claim=run.claim_attempt(seg);assert claim['attempt']==1 and claim['seed']==892243098
    seg.write_episode(episode(),episode_id='saved');seg.record_attempt(claim,status='success',episode_id='saved');seg.commit();run.close()
    requested={**execution(),'max_attempts':12,'target_successes':4}
    resumed=n.resume_to(run.root,tmp_path/'resumed',requested)
    assert len(n.load_catalog(resumed.root).episodes)==1
    seg=resumed.segment('next');claim=resumed.claim_attempt(seg);assert claim['attempt']==2
    assert claim['seed']==int(np.random.SeedSequence([1047,2]).generate_state(1)[0])
    seg.record_attempt(claim,status='ik_failure');seg.commit();resumed.close()
    a=n.load_catalog(run.root).episodes[0].file;b=n.load_catalog(tmp_path/'resumed').episodes[0].file
    assert a.stat().st_ino==b.stat().st_ino
    for key,value in [('seed',2),('calibration','other'),('task_code','other'),('ik',{'solver':'scipy_ls','policy':'strict'})]:
        with pytest.raises(n.DataError):n.resume_to(run.root,tmp_path/('bad-'+key),{**requested,key:value})

def test_final_comparison_never_drops_an_interrupted_evaluation(tmp_path):
    from robot_learning_workbench.learning.experiment import read_comparison_run

    root = tmp_path/'eval'
    with NativeRun(root, execution('simulation_evaluation')) as run:
        segment = run.segment('finished')
        claim = run.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='e1')
        segment.record_attempt(claim, status='success', episode_id='e1')
        segment.commit()
        assert read_comparison_run(root)['outcomes'] is None
        run.claim_attempt(run.segment('unknown'))
    assert read_comparison_run(root)['outcomes'] is None
    n.recover(root, acknowledge_interrupted=True)
    assert read_comparison_run(root)['outcomes']['success_rate'] == .5
    ledger = root/'collection.sqlite3'
    ledger.rename(tmp_path/'detached.sqlite3')
    assert read_comparison_run(root)['outcomes'] is None
    assert not ledger.exists()


def test_recovered_evaluation_rejects_ledger_rollback_without_changing_identity(tmp_path):
    import shutil
    from robot_learning_workbench.learning.experiment import read_comparison_run

    root = tmp_path/'eval'
    settings = dict(execution('simulation_evaluation'), policy_identity='policy', evaluation_contract='task')
    saved = tmp_path/'first.sqlite3'
    with NativeRun(root, settings) as run:
        add(run)
        identity = run.publication_index().identity
        shutil.copyfile(root/'collection.sqlite3', saved)
        run.claim_attempt(run.segment('not-published'))
    assert read_comparison_run(root)['outcomes'] is None
    assert n.recover(root, acknowledge_interrupted=True)['interrupted_attempts'] == [2]
    assert load_catalog(root).identity == identity
    assert read_comparison_run(root)['outcomes']['success_rate'] == .5
    broken = shutil.copytree(root, tmp_path/'broken')
    with n.resume_to(root, tmp_path/'resumed', settings) as resumed:
        add(resumed)
    assert read_comparison_run(resumed.root)['outcomes']['success_rate'] == pytest.approx(2/3)
    with NativeRun(root, settings, append=True) as resumed:
        add(resumed)
    assert read_comparison_run(root)['outcomes']['success_rate'] == pytest.approx(2/3)

    shutil.copyfile(saved, broken/'collection.sqlite3')
    before = (broken/'run.json').read_bytes()
    assert read_comparison_run(broken)['outcomes'] is None
    for check in (lambda: n.recover(broken, acknowledge_interrupted=True),
                  lambda: n.resume_to(broken, tmp_path/'blocked', settings),
                  lambda: NativeRun(broken, settings, append=True)):
        with pytest.raises(DataError, match='원장'):
            check()
    assert not (tmp_path/'blocked').exists()
    assert (broken/'run.json').read_bytes() == before
    assert (broken/'collection.sqlite3').read_bytes() == saved.read_bytes()


@pytest.mark.parametrize('continuation', ['append', 'resume_to'])
def test_evaluation_continuation_retains_sealed_prefix_after_crash(tmp_path, continuation):
    import shutil

    root = tmp_path/'evaluation'
    settings = dict(execution('simulation_evaluation'), policy_identity='policy', evaluation_contract='task')
    saved = tmp_path/'first.sqlite3'
    with NativeRun(root, settings) as owner:
        add(owner)
        shutil.copyfile(root/'collection.sqlite3', saved)
        owner.claim_attempt(owner.segment('unknown'))
    n.recover(root, acknowledge_interrupted=True)
    run = (NativeRun(root, settings, append=True) if continuation == 'append'
           else n.resume_to(root, tmp_path/'continued', settings))
    # An active writer can add attempts whose IDs sort before the sealed ones.
    pending = run.segment('a-next')
    assert run.claim_attempt(pending)['attempt'] == 3
    pending.abort()
    assert len(history(run.root)) == 2
    crashed = shutil.copytree(run.root, tmp_path/'crashed')
    rollback = shutil.copytree(crashed, tmp_path/'rollback')
    assert n.recover(crashed, acknowledge_interrupted=True)['interrupted_attempts'] == [3]
    assert [r['attempt'] for r in history(crashed, require_final=True)] == [1, 2, 3]
    shutil.copyfile(saved, rollback/'collection.sqlite3')
    before = (rollback/'run.json').read_bytes()
    with pytest.raises(DataError, match='원장'):
        n.recover(rollback, acknowledge_interrupted=True)
    assert (rollback/'run.json').read_bytes() == before
    shutil.copyfile(saved, run.root/'collection.sqlite3')
    with pytest.raises(DataError, match='원장'):
        run.close()
    with pytest.raises(DataError):
        history(run.root, require_final=True)


def test_evaluation_ledger_seal_and_legacy_reader_are_read_only(tmp_path):
    root = tmp_path/'eval'
    with NativeRun(root, execution('simulation_evaluation')) as run:
        add(run)
    meta = root/'run.json'
    record = n.read_json(meta)
    identity = load_catalog(root).identity
    record.pop('attempt_ledger', None)
    n.atomic_json(meta, record)
    with pytest.raises(DataError, match='원장'):
        history(root, require_final=True)
    record.pop('attempt_ledger_version')
    n.atomic_json(meta, record)
    before = meta.read_bytes()
    assert history(root, require_final=True)[0]['status'] == 'success'
    assert load_catalog(root).identity == identity
    assert meta.read_bytes() == before


def test_same_count_ledger_with_different_claims_is_not_the_same_evaluation(tmp_path):
    root = tmp_path/'real'
    with NativeRun(root, execution('real_evaluation')) as run:
        segment = run.segment('discarded')
        claim = run.claim_attempt(segment)
        segment.record_attempt(claim, status='cancelled', diagnostics={'discarded': True})
        segment.commit()
    assert history(root, require_final=True)[0]['status'] == 'cancelled'
    with n._ledger(root, mode='rw') as db:
        db.execute('UPDATE intents SET record=? WHERE intent_id=?',
                   (n.encoded({**segment.claim, 'request_sha256': '0'*64}), 'discarded'))
    with pytest.raises(DataError, match='원장'):
        history(root, require_final=True)


@pytest.mark.parametrize('before_commit', [True, False])
def test_interrupted_recovery_needs_explicit_completion(tmp_path, monkeypatch, before_commit):
    root = tmp_path/'eval'
    with NativeRun(root, execution('simulation_evaluation')) as run:
        add(run)
        run.claim_attempt(run.segment('pending'))
    original = n.atomic_json

    def interrupt(path, record, **kw):
        if path == root/'run.json':
            if before_commit and 'pending_ledger' in record:
                original(path, record, **kw)
                raise OSError('pre-commit recovery write interrupted')
            if not before_commit and record.get('closed'):
                raise OSError('final recovery write interrupted')
        return original(path, record, **kw)

    with monkeypatch.context() as m:
        m.setattr(n, 'atomic_json', interrupt)
        with pytest.raises(OSError, match='recovery write interrupted'):
            n.recover(root, acknowledge_interrupted=True)
    with pytest.raises(DataError):
        history(root, require_final=True)
    n.recover(root, acknowledge_interrupted=True)
    assert [r['status'] for r in history(root, require_final=True)] == ['success', 'interrupted_unknown']


def test_interrupted_attempt_requires_explicit_recovery_and_never_repeats_seed(tmp_path):
    run=n.NativeRun(tmp_path/'data',execution());seg=run.segment('pending');claim=run.claim_attempt(seg);run.close()
    with pytest.raises(n.DataError):n.resume_to(run.root,tmp_path/'blocked',execution())
    assert not (tmp_path/'blocked').exists()
    report=n.recover(run.root,acknowledge_interrupted=True)
    assert report['interrupted_attempts']==[1]
    resumed=n.resume_to(run.root,tmp_path/'next',execution());seg=resumed.segment('new');new=resumed.claim_attempt(seg)
    assert new['attempt']==2 and new['seed']!=claim['seed'];resumed.close()

def test_dataset_order_is_numeric_record_order_and_mimic_pool_order_is_explicit(tmp_path):
    with n.NativeRun(tmp_path/'data',execution()) as run:
        seg=run.segment('many')
        for i in range(12):seg.write_episode(episode(),episode_id=f'ep{i}')
        seg.commit()
    catalog=n.load_catalog(run.root)
    assert [e.episode_id for e in catalog.episodes]==[f'ep{i}' for i in range(12)]
    assert [e.episode_id for e in n.mimic_episodes(catalog)]==['ep0','ep1','ep10','ep11','ep2','ep3','ep4','ep5','ep6','ep7','ep8','ep9']

@pytest.mark.parametrize('name',['source_mujoco','source_isaac','annotation_mujoco','annotation_isaac','datagen_mujoco','evaluation_mujoco','evaluation_isaac','historical_source','historical_annotation','historical_datagen','manual_annotation'])
def test_original_hdf5_import_keeps_arrays_and_non_tensor_diagnostics(tmp_path,name):
    import h5py,base64
    samples=json.loads((Path(__file__).resolve().parents[2]/'docs/evidence/b02/samples.json').read_text());path=Path(samples[name]['path'])
    catalog=n.import_hdf5(path,tmp_path/'native',stage='datagen' if 'datagen' in name else 'annotation' if 'annotation' in name else 'source',groups=['demo_0'])
    ep=catalog.episodes[0]
    with h5py.File(path,'r') as f:
        def check(key,node):
            if not isinstance(node,h5py.Dataset):return
            original=node[()]
            if original.dtype.kind in 'biufc':
                actual=n.read_array(ep,key,frames=False);assert actual.dtype==original.dtype and actual.shape==original.shape and actual.tobytes()==original.tobytes()
            else:
                saved=ep.metadata['non_tensor_arrays'][key]
                assert saved['dtype']==original.dtype.str and saved['shape']==list(original.shape) and base64.b64decode(saved['base64'])==original.tobytes()
        f['data/demo_0'].visititems(check)
    for camera,info in ep.media.items():
        original=path.parent/json.loads(__import__('h5py').File(path,'r')['data/demo_0'].attrs['external_videos'])[camera]['file']
        assert n.file_sha256(info['path'])==n.file_sha256(original)
    with pytest.raises(n.DataError):n.resume_to(catalog.root,tmp_path/'invalid-resume',catalog.execution)

def test_normal_commit_never_hashes_arrays_or_decodes_video(tmp_path,monkeypatch):
    with n.NativeRun(tmp_path/'run',execution()) as run:
        seg=run.segment('fast')
        def expensive(*args,**kwargs):raise AssertionError('normal path must not hash payload')
        monkeypatch.setattr(n,'file_sha256',expensive)
        seg.write_episode(episode(),episode_id='e');seg.commit()
    assert len(n.load_catalog(run.root).episodes)==1

def test_known_series_length_mismatch_blocks_publish(tmp_path):
    with n.NativeRun(tmp_path/'run',execution()) as run:
        seg=run.segment('broken');ep=episode();ep.data['obs']['policy']['joint_pos']=ep.data['obs']['policy']['joint_pos'][:1]
        with pytest.raises(n.DataError):seg.write_episode(ep)
        with pytest.raises(n.DataError):seg.commit()
    assert not n.load_catalog(run.root).episodes

CANONICAL=json.loads((Path(__file__).resolve().parents[2]/'docs/evidence/b02/legacy-rng.json').read_text())['legacy_folders']

@pytest.mark.parametrize('row',CANONICAL,ids=[str(i) for i in range(len(CANONICAL))])
def test_original_canonical_arrays_are_explicitly_imported_not_legacy_reader_fallback(tmp_path,row):
    source=Path(row['path']);catalog=n.import_canonical(source,tmp_path/'native',stage='source',episode_ids=[row['first_episode']]);ep=catalog.episodes[0]
    entry=next(v for v in json.loads((source/'manifest.json').read_text())['episodes'] if v['id']==row['first_episode'])
    for filename in row['fields']:
        original=np.load(source/entry['path']/filename,allow_pickle=False)
        value=n.read_array(ep,ep.metadata['array_paths'][filename],frames=False)
        assert original.dtype==value.dtype and original.shape==value.shape and original.tobytes()==value.tobytes()
    assert ep.metadata['replay_resume_available'] is False

def test_duplicate_episode_identity_and_inconsistent_attempt_history_cannot_poison_run(tmp_path):
    run=n.NativeRun(tmp_path/'run',execution());a=run.segment('one');a.write_episode(episode(),episode_id='same');a.commit()
    b=run.segment('two')
    with pytest.raises(n.DataError):b.write_episode(episode(),episode_id='same')
    run.close()
    assert [e.episode_id for e in n.load_catalog(run.root).episodes]==['same']
    n.recover(run.root,acknowledge_interrupted=True)
    with pytest.raises(n.DataError):n.resume_to(run.root,tmp_path/'bad',execution())  # no recorded attempt history

def test_resume_requires_complete_explicit_ik_binding_and_cumulative_budget(tmp_path):
    cfg=execution();cfg['ik']={'solver':'pinocchio_dls','policy':'best_effort'}
    with n.NativeRun(tmp_path/'run',cfg) as run:
        s=run.segment('one');a=run.claim_attempt(s);s.write_episode(episode(),episode_id='one');s.record_attempt(a,status='success',episode_id='one');s.commit()
    with pytest.raises(n.DataError):n.resume_to(run.root,tmp_path/'bad',cfg)

def test_independent_export_of_full_native_selection_keeps_arrays_and_original_untouched(tmp_path):
    from robot_learning_workbench.data.curation import save_curation,export_native
    with n.NativeRun(tmp_path/'source',execution(),metadata={'original_global_evidence':'recorded seed/history/units'}) as run:
        s=run.segment('one')
        for i in range(4):s.write_episode(episode(),episode_id=f'e{i}')
        s.commit()
    view=save_curation(tmp_path/'view.json',run.root,order=['e3','e1'])
    output=export_native(view,tmp_path/'independent')
    assert [e.episode_id for e in output.episodes]==['e3','e1']
    assert output.metadata['original_global_evidence']=='recorded seed/history/units'
    assert n.read_array(output.episodes[0],'actions').tobytes()==n.read_array(view.episodes[0],'actions').tobytes()
    assert len(n.load_catalog(run.root).episodes)==4
    trimmed=save_curation(tmp_path/'trim.json',view,frame_ranges={'e3':(1,3)})
    with pytest.raises(n.DataError):export_native(trimmed,tmp_path/'invalid')
    assert not (tmp_path/'invalid').exists()  # no fabricated mid-trajectory initial state

def test_owner_close_does_not_change_already_published_data_identity(tmp_path):
    run=n.NativeRun(tmp_path/'run',execution());s=run.segment('one');s.write_episode(episode());s.commit()
    identity=n.load_catalog(run.root).identity;run.close()
    assert n.load_catalog(run.root,expected=identity).identity==identity

@pytest.mark.parametrize('missing',['engine','recording','model_sha256','active_objects','partition','rng_policy','annotated_input','source_pool_order'])
def test_incomplete_runtime_identity_never_claims_exact_resume(tmp_path,missing):
    cfg=execution();cfg.pop(missing)
    with n.NativeRun(tmp_path/'run',cfg) as run:
        s=run.segment('one');a=run.claim_attempt(s);s.write_episode(episode(),episode_id='e');s.record_attempt(a,status='success',episode_id='e');s.commit()
    with pytest.raises(n.DataError):n.resume_to(run.root,tmp_path/'next',cfg)
    assert not (tmp_path/'next').exists()

def test_original_provenance_is_compressed_once_not_duplicated_in_every_native_segment(tmp_path):
    metadata={'source_data_attrs':{'env_args':json.dumps({'env_name':'SO101','legacy_long_evidence':'abc'*100000})}}
    with n.NativeRun(tmp_path/'run',execution(),metadata=metadata) as run:
        for i in range(2):
            s=run.segment(str(i));s.write_episode(episode(),episode_id=str(i));s.commit()
    assert n.load_catalog(run.root).metadata==metadata
    assert (run.root/'run.json').stat().st_size<5000
    assert sum(e.file.stat().st_size for e in n.load_catalog(run.root).episodes)<100000
    h=n.open_native(n.load_catalog(run.root).episodes[0]);assert h.get_env_name()=='SO101';h.close()

def test_seedless_source_attempts_and_partition_lock(tmp_path):
    cfg=execution('source');cfg.pop('seed');cfg['task_code']={'placement.py':'b'*64}
    with n.NativeRun(tmp_path/'source',cfg) as run:
        s=run.segment('first');a=run.claim_attempt(s);assert 'seed'not in a
        s.write_episode(episode(),episode_id='first');s.record_attempt(a,status='success',episode_id='first');s.commit()
    with n.resume_to(run.root,tmp_path/'next',cfg) as resumed:
        s=resumed.segment('second');assert 'seed'not in resumed.claim_attempt(s)
    signed={**cfg,'partition':{'locked':True,'membership':['first']}}
    with n.NativeRun(tmp_path/'signed',signed) as run:
        s=run.segment('first');a=run.claim_attempt(s);s.write_episode(episode(),episode_id='first');s.record_attempt(a,status='success',episode_id='first');s.commit()
    with pytest.raises(n.DataError):n.resume_to(run.root,tmp_path/'wrong',signed)

def test_publish_response_loss_is_resolved_by_same_intent_without_duplicate_write(tmp_path,monkeypatch):
    with n.NativeRun(tmp_path/'run',execution()) as run:
        s=run.segment('same',request={'input':'a'});s.write_episode(episode(),episode_id='one')
        sync=n._sync
        def fail_after_publish(directory):
            if Path(directory)==run.root/'segments':raise OSError('publish succeeded, acknowledgement lost')
            sync(directory)
        with monkeypatch.context() as patch:
            patch.setattr(n,'_sync',fail_after_publish)
            with pytest.raises(OSError):s.commit()
        result=run.segment('same',request={'input':'a'})
        assert result.published and [e.episode_id for e in result.episodes]==['one']
        assert len(n.load_catalog(run.root).episodes)==1

def test_completed_evaluation_failure_is_complete_without_becoming_task_success(tmp_path):
    with n.NativeRun(tmp_path/'evaluation',execution('simulation_evaluation')) as run:
        s=run.segment('evaluation');e=episode();e.success=False;s.write_episode(e,episode_id='failure',metadata={'outcome':'task_failure'});s.commit()
    ep=n.load_catalog(run.root).episodes[0];handler=n.open_native(ep)
    assert not handler.load_episode(ep.key,'cpu').success and ep.metadata['outcome']=='task_failure';handler.close()
    with pytest.raises(n.DataError):n.resume_to(run.root,tmp_path/'wrong',execution('simulation_evaluation'))


# Native video

def test_streaming_rgb_owned_copy_and_pts(tmp_path):
    path=tmp_path/'video.mp4';writer=AsyncVideoWriter(path,width=64,height=48,fps=30,queue_size=2)
    image=np.zeros((48,64,3),np.uint8)
    for i in range(12):image[:]=i*10;writer.write(image)
    image[:]=255;writer.close();writer.close()
    with av.open(path) as container:frames=list(container.decode(video=0))
    assert len(frames)==12 and writer.queue_peak<=3
    assert [float(f.pts*f.time_base) for f in frames]==pytest.approx([i/30 for i in range(12)])
    assert frames[0].to_ndarray(format='rgb24').mean()<2 and 107<frames[-1].to_ndarray(format='rgb24').mean()<113

def test_abort_and_invalid_rgb_never_appear_as_closed_media(tmp_path):
    path=tmp_path/'video.mp4';writer=AsyncVideoWriter(path,width=64,height=48)
    with pytest.raises(ValueError):writer.write(np.zeros((48,64,3),np.float32))
    writer.abort();writer.abort();assert not path.exists()


# Simulation evaluation

def test_empty_evaluation_and_non_eval_resume_do_not_add_feedback(tmp_path):
    cfg = dict(execution('simulation_evaluation'), policy_identity='same', evaluation_contract='same')
    with NativeRun(tmp_path/'empty', cfg):
        pass
    with n.resume_to(tmp_path/'empty', tmp_path/'next', cfg) as run:
        add(run)
    catalog = load_catalog(run.root)
    assert n.read_json(run.root/'run.json')['parent'] == vars(load_catalog(tmp_path/'empty').identity)
    assert n.evaluation_sources(catalog) == ([vars(catalog.identity)], False)
    for stage in ('source', 'datagen'):
        with NativeRun(tmp_path/stage, dataset_append_execution() if stage == 'source' else execution(stage)) as original:
            add(original)
        with n.resume_to(original.root, tmp_path/(stage+'-next'), original.execution) as child:
            assert 'evaluation_ancestry' not in child.record
        assert n.evaluation_sources(load_catalog(child.root)) == ([], False)


def test_parent_only_sim_history_remains_read_only_and_marks_unknown_depth(tmp_path):
    from robot_learning_workbench.learning.experiment import read_experiment_run, compare_experiments

    cfg = dict(execution('simulation_evaluation'), policy_identity='same', evaluation_contract='same',
               source_functions={'success': {'name': 'placed'}})
    with NativeRun(tmp_path/'a', cfg) as owner:
        add(owner)
    with n.resume_to(owner.root, tmp_path/'b', cfg) as child:
        pass
    file = child.root/'run.json'
    old = n.read_json(file)
    old.pop('evaluation_ancestry', None)
    n.atomic_json(file, old)
    before = n.file_sha256(file)
    legacy = read_experiment_run(child.root)
    parent = vars(load_catalog(owner.root).identity)
    assert legacy['conditions']['evaluation_ancestors'] == [parent]
    assert any('직전' in warning for warning in legacy['warnings'])
    with n.resume_to(child.root, tmp_path/'c', cfg) as grandchild:
        pass
    nested = read_experiment_run(grandchild.root)
    assert nested['conditions']['evaluation_ancestors'] == [vars(load_catalog(child.root).identity), parent]
    assert nested['warnings']
    with NativeRun(tmp_path/'independent', cfg) as other:
        add(other)
    control = read_experiment_run(other.root)
    control['conditions']['mix'] = {'feedback_evaluations': [parent]}
    for row in (legacy, nested):
        result, = compare_experiments([row, control], baseline=row['path'])['comparisons']
        assert 'feedback_retest' in result['incomparable_conditions']
    assert n.file_sha256(file) == before


@pytest.mark.parametrize('fault', ['self', 'sha', 'conflict', 'invalid_id', 'missing_parent', 'erased', 'excess'])
def test_corrupt_evaluation_ancestry_keeps_scores_but_not_deltas(tmp_path, fault):
    from robot_learning_workbench.learning.experiment import read_comparison_run, compare_experiments

    cfg = dict(execution('simulation_evaluation'), policy_identity='same', evaluation_contract='same',
               source_functions={'success': {'name': 'placed'}})
    with NativeRun(tmp_path/'a', cfg) as owner:
        add(owner)
    with n.resume_to(owner.root, tmp_path/'b', cfg) as child:
        pass
    file = child.root/'run.json'
    record = n.read_json(file)
    parent = record['parent']
    sources = [parent]
    if fault == 'self':
        sources.append(vars(load_catalog(child.root).identity))
    elif fault == 'conflict':
        sources.append(dict(parent, metadata_sha256='1'*64))
    elif fault == 'missing_parent':
        del record['parent']
    elif fault == 'erased':
        sources.clear()
    elif fault == 'sha':
        parent['metadata_sha256'] = 'xyz'
    elif fault == 'invalid_id':
        parent['dataset_id'] = '../bad'
    record['evaluation_ancestry'] = {'ancestors': sources, 'partial': False,
                                     'inherited_attempts': 2 if fault == 'excess' else 1}
    n.atomic_json(file, record)
    broken, control = map(read_comparison_run, (child.root, owner.root))
    assert broken['outcomes']['success_rate'] == 1.
    pair, = compare_experiments([broken, control], baseline=control['path'])['comparisons']
    assert 'evaluation_lineage_invalid' in pair['incomparable_conditions']
    assert pair['success_rate_delta_pp'] is None and broken['warnings']
    with pytest.raises(DataError, match='evaluation_ancestry'):
        n.resume_to(child.root, tmp_path/'rejected', cfg)
    assert not (tmp_path/'rejected').exists()


def test_completed_failure_episode_resumes_but_unknown_and_changed_policy_do_not(tmp_path):
    import torch
    from robot_learning_workbench.data.native import NativeRun,native_api,resume_to,load_catalog,history
    execution=dict(stage='simulation_evaluation',scene_identity={'revision':'one'},calibration={},task_code={},seed=7,engine='mujoco',recording={},model_sha256='model',active_objects=['cube'],partition='unpartitioned',rng_policy='fixed',policy_identity='policy-a',evaluation_contract='recipe-a',episodes=1)
    ep=native_api()[0]();ep.data={'actions':torch.zeros((2,7)),'obs':{'policy':{'joint_pos':torch.zeros((2,6))}}};ep.success=False
    with NativeRun(tmp_path/'old',execution) as run:
        segment=run.segment('evaluation-1');claim=run.claim_attempt(segment)
        segment.write_episode(ep,episode_id='evaluation-1');segment.record_attempt(claim,status='failure',episode_id='evaluation-1',diagnostics={'category':'max_steps'});segment.commit()
    for key in ('policy_identity','model_sha256','scene_identity','evaluation_contract'):
        wrong={**execution,key:'different','episodes':2}
        with pytest.raises(ValueError):resume_to(tmp_path/'old',tmp_path/key,wrong)
        assert not (tmp_path/key).exists()
    with resume_to(tmp_path/'old',tmp_path/'new',{**execution,'episodes':2}) as run:
        assert len(load_catalog(run.root).episodes)==1 and history(run.root)[0]['status']=='failure'
    with NativeRun(tmp_path/'unknown',execution) as run:
        run.claim_attempt(run.segment('evaluation-1'))
    with pytest.raises(ValueError):resume_to(tmp_path/'unknown',tmp_path/'no-auto',execution)
    assert not (tmp_path/'no-auto').exists()

# Names used by fixtures imported from the original sections.
native_crash_episode = episode
native_crash_execution = execution


def test_deleted_published_segment_is_distinct_from_unfinished_attempt(tmp_path):
    import shutil

    root = tmp_path / 'collection'
    with n.NativeRun(root, execution()) as owner:
        segment = owner.segment('published')
        claim = owner.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='good')
        segment.record_attempt(claim, status='success', episode_id='good')
        published = segment.commit().path
        unknown = owner.segment('unfinished')
        owner.claim_attempt(unknown)
        unknown.abort()
        assert len(n.load_catalog(root).episodes) == 1
    shutil.rmtree(published)
    for query in (n.load_catalog, n.history):
        with pytest.raises(n.DataError, match='부분 삭제') as raised:
            query(root)
        assert raised.value.code == 'DATA_PARTIAL'
        assert published.name in str(raised.value)
    with pytest.raises(n.DataError, match='부분 삭제'):
        n.NativeRun(root, execution(), append=True)
    assert not published.exists()


def test_native_close_cannot_publish_into_a_replaced_folder(tmp_path):
    root = tmp_path/'source'
    writer = NativeRun(root, dataset_append_execution())
    root.rename(tmp_path/'moved')
    root.mkdir()
    sentinel = root/'run.json'
    sentinel.write_bytes(b'not ours')
    with pytest.raises(DataError, match='교체'):
        writer.close()
    assert sentinel.read_bytes() == b'not ours' and writer._lock.closed


@pytest.mark.parametrize('engine', ['mujoco', 'isaac'])
@pytest.mark.parametrize('stage', ['source', 'datagen'])
def test_collection_continuation_preserves_previous_and_counts_additions(tmp_path, engine, stage):
    from robot_learning_workbench.engines.common import collection_options, open_collection

    cfg = dict(dataset_append_execution() if stage == 'source' else execution(), engine=engine)
    goal = 'episodes' if stage == 'source' else 'target_successes'
    cfg[goal] = 3
    source = tmp_path / 'first'
    with NativeRun(source, cfg) as owner:
        for _ in range(3):
            add(owner)
        if stage == 'datagen':
            failed = owner.segment('failed')
            failed.record_attempt(owner.claim_attempt(failed), status='failure')
            failed.commit()
    plan = SimpleNamespace(stage=stage, output_path=tmp_path/'next',
                           effective_settings={'execution':{'num_episodes':5,'max_attempts':10}},
                           resolved_inputs={'resume_dataset':{'path':str(source)}})
    opts = collection_options(plan)
    assert opts[goal] == 8 and opts['previous_episodes'] == 3
    if stage == 'datagen':
        assert opts['max_attempts'] == 14
        cfg['max_attempts'] = opts['max_attempts']
    with open_collection(plan, {**cfg, goal:8}) as resumed:
        assert len(load_catalog(resumed.root).episodes) == 3
        add(resumed)
    assert len(load_catalog(source).episodes) == 3
    plan.effective_settings['execution'] = {goal:5,'max_attempts':10}
    assert collection_options(plan) == {goal:5,'max_attempts':10,'previous_episodes':3}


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
