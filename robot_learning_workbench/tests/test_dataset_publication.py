"""Dataset publication contracts and regressions."""

import copy
import json
import numpy as np
import pytest
from checkpoint_fixture import _mix_fixture, _write_native
from robot_learning_workbench.data.io_primitives import file_sha256
import shutil
import yaml

from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from robot_learning_workbench import run as worker
from robot_learning_workbench.data import (
    curation,
    curation as c,
    lerobot,
    lerobot as l,
    native,
    native as n,
    publication,
    quality,
    review,
    validation,
)
from robot_learning_workbench.data.native import Catalog, DatasetIdentity, NativeRun
from robot_learning_workbench.data.video import AsyncVideoWriter
from robot_learning_workbench.learning import validate
from robot_learning_workbench.recipe import prepare_recipe, read_recipe
from robot_learning_workbench.ui.operations import execute
from checkpoint_fixture import episode, execution, video_source, labelled_execution, lerobot_dataset_source, _three_frame_video
from types import SimpleNamespace


@pytest.mark.parametrize('delay', [0, 1, 2, 6])
def test_triage_recovers_command_response_delay(delay):
    rng = np.random.default_rng(71)
    target = np.cumsum(rng.normal(0, .025, (120, 6)), axis=0)
    measured = target[np.maximum(np.arange(len(target)) - delay, 0)]
    times = np.arange(len(target)) / 30
    result = validation.estimate_joint_lag(target, measured, times)
    assert result['lag_ticks'] == delay
    report = validation.classify_episode(
        dict(target=target, measured=measured, timestamps=times, fps=30), profile='sim')
    assert report['grade'] == ('RECOLLECT' if delay == 6 else 'PASS')


def test_external_schema_does_not_infer_rad_from_six_small_values():
    from robot_learning_workbench.data.recording import policy_joint_contract

    contract = policy_joint_contract()
    features = {key: dict(dtype='float32', shape=[6], names=contract['joint_order'])
                for key in ('action', 'observation.state')}
    features['observation.images.side'] = dict(dtype='video', shape=[480, 640, 3])
    metadata = dict(codebase_version='v3.0', fps=30, features=features, robot_type=None)
    sample = dict(values={'action': [[0.] * 6], 'observation.state': [[0.] * 6]},
                  cameras={'observation.images.side': dict(shape=[480, 640, 3], fps=30)})
    assert lerobot.compare_external_schema(metadata, sample, target_views=('side',))['grade'] == 'ADAPTER_REQUIRED'
    metadata['control_contract'] = contract
    assert lerobot.compare_external_schema(metadata, sample, target_views=('side',))['grade'] == 'COMPATIBLE'
    contract['action']['units'] = ['degree'] * 6
    assert lerobot.compare_external_schema(metadata, sample, target_views=('side',))['required_adapters'] == [
        'convert_degrees_to_radians']
    contract['action']['meaning'] = 'eef_pose'
    assert lerobot.compare_external_schema(metadata, sample, target_views=('side',))['grade'] == 'INCOMPATIBLE'
    metadata['codebase_version'] = 'v2.1'
    assert lerobot.compare_external_schema(metadata, sample)['findings'][0]['code'] == 'unsupported_format'


def test_triage_rejects_interior_drop_and_does_not_invent_stationary_lag():
    rng = np.random.default_rng(31)
    moving = np.cumsum(rng.normal(size=(90, 6)), axis=0)
    missing = np.zeros(90, dtype=bool)
    missing[31] = True
    report = validation.classify_episode(
        dict(target=moving, measured=moving, timestamps=np.arange(90) / 30,
             fps=30, missing=missing), profile='sim')
    assert report['grade'] == 'RECOLLECT' and report['trim'] is None
    assert report['intervals']['missing_or_invalid_frame'] == [(31, 32)]
    stationary = np.zeros_like(moving)
    assert validation.estimate_joint_lag(stationary, stationary, np.arange(90)/30)['lag_ticks'] is None


def test_real_observe_only_triage_leaves_lag_unmeasured(tmp_path):
    import torch

    path = tmp_path / 'evaluation'
    profile = {'stage': 'real_evaluation', 'engine': 'real', 'mode': 'observe_only',
               'recording': {'fps': 30, 'units': 'model_rad', 'joint_targets_role': 'policy_preview'}}
    with NativeRun(path, profile) as run:
        segment = run.segment('fixture')
        ep = episode(60)
        ep.data['obs']['events'] = {'command_sent': torch.zeros(60, dtype=torch.bool)}
        segment.write_episode(ep, episode_id='observed')
        segment.commit()
    row = validation.triage_dataset(path)['episodes'][0]
    assert row['lag']['reason'] == 'no_dispatched_command'
    assert row['lag_ticks'] is None and row['training_eligible'] is False


def test_real_execute_triage_uses_sent_encoded_targets(tmp_path):
    import torch

    path = tmp_path / 'evaluation'
    profile = {'stage': 'real_evaluation', 'engine': 'real', 'mode': 'execute',
               'recording': {'fps': 30, 'units': 'model_rad', 'joint_targets_role': 'policy_preview'}}
    rng = np.random.default_rng(19)
    targets = np.cumsum(rng.normal(0, .05, (90, 6)), axis=0)
    with NativeRun(path, profile) as run:
        segment = run.segment('fixture')
        ep = episode(90)
        ep.data['obs']['events'] = {'command_sent': torch.ones(90, dtype=torch.bool)}
        ep.data['obs']['evaluation'] = {'encoded_follower_target_rad': torch.from_numpy(targets),
                                      'encoded_follower_target_rad_available': torch.ones(90, dtype=torch.bool)}
        ep.data['obs']['policy']['joint_pos'] = torch.from_numpy(targets[np.maximum(np.arange(90) - 2, 0)])
        segment.write_episode(ep, episode_id='executed')
        segment.commit()
    row = validation.triage_dataset(path)['episodes'][0]
    assert row['lag_ticks'] == 2 and row['training_eligible'] is False
    assert row['coverage']['command_field'] == 'obs/evaluation/encoded_follower_target_rad'


def test_triage_ignores_two_skew_outliers_but_flags_a_sustained_middle_run():
    rng = np.random.default_rng(7)
    target = np.cumsum(rng.normal(0, .01, (90, 6)), axis=0)
    skew = np.zeros(90)
    signals = dict(target=target, measured=target, timestamps=np.arange(90) / 30, fps=30, skew={'side': skew})
    skew[34:36] = .09
    assert validation.classify_episode(signals, profile='sim')['grade'] == 'PASS'
    skew[36] = .09
    report = validation.classify_episode(signals, profile='sim')
    assert report['grade'] == 'RECOLLECT'
    assert report['intervals']['sustained_skew'] == [(34, 37)]


@pytest.mark.parametrize('command,output_flag', [
    ('inspect-dataloader', '--contact-sheet'), ('triage-dataset', '--out'), ('audit-external-dataset', '--out'),
])
def test_inspection_cli_refuses_outputs_in_input_or_workspace(tmp_path, command, output_flag):
    from robot_learning_workbench.cli import main

    root = tmp_path / 'input'
    root.mkdir()
    for output in (root / 'report.json', tmp_path / 'workbench_runs' / 'report.json'):
        assert main([command, str(root), output_flag, str(output)]) == 2
        assert not output.exists()


# Conversion cancel

@pytest.mark.parametrize('stage',['convert','merge'])
def test_cancel_after_first_episode_closes_writer_and_releases_owned_staging(tmp_path,monkeypatch,stage):
    from lerobot.datasets.lerobot_dataset import LeRobotDatasetMetadata,LeRobotDataset
    roots=[source(tmp_path,'one').root]
    if stage=='merge':roots.append(source(tmp_path,'two','isaac').root)
    before={p:file_sha256(p)for root in roots for p in root.rglob('*')if p.is_file()}
    output=tmp_path/'out';path=tmp_path/'job.yaml'
    path.write_text(yaml.safe_dump(dict(schema_version=1,stage=stage,
        inputs={'datasets':[str(p)for p in roots]}if stage=='merge'else{'dataset':str(roots[0])},
        execution={'task_instruction':'pick cube'},output={'directory':str(output)})))
    plan=prepare_recipe(read_recipe(path));saved=[];closed=[];events=[]
    save=LeRobotDatasetMetadata.save_episode;finalize=LeRobotDataset.finalize
    def track_save(self,*args,**kwargs):
        result=save(self,*args,**kwargs);saved.append(self.root);return result
    def track_close(self,*args,**kwargs):
        result=finalize(self,*args,**kwargs);closed.append(self.root);return result
    monkeypatch.setattr(LeRobotDatasetMetadata,'save_episode',track_save)
    monkeypatch.setattr(LeRobotDataset,'finalize',track_close)
    def commands():
        return ({'command_id':'stop','kind':'cancel'},)if saved else ()
    result=l.run(plan,events=events.append,commands=commands)
    assert result.status=='cancelled'and not result.output_refs
    assert len(saved)==1 and output.with_name('out.staging')in closed
    assert not output.exists() and not output.with_name('out.staging').exists()
    assert [r['payload']['status']for r in events if r['kind']=='command_ack']==['completed']
    assert before=={p:file_sha256(p)for root in roots for p in root.rglob('*')if p.is_file()}
    assert l.materialize(roots[0], output, task='pick cube') == output

def test_cancel_is_polled_during_video_decode(tmp_path,monkeypatch):
    """A single long video must not postpone Cancel until the Episode ends."""
    import av
    import numpy as np
    path=tmp_path/'small.mp4'
    with av.open(str(path),'w')as output:
        stream=output.add_stream('libx264',rate=30);stream.width=32;stream.height=32;stream.pix_fmt='yuv420p'
        for _ in range(16):
            for packet in stream.encode(av.VideoFrame.from_ndarray(np.zeros((32,32,3),np.uint8),format='rgb24')):output.mux(packet)
        for packet in stream.encode():output.mux(packet)
    count=0
    def checkpoint():
        nonlocal count
        count+=1
        if count==3:raise InterruptedError('Synthetic cancellation')
    with pytest.raises(InterruptedError,match='Synthetic cancellation'):
        l._video_window({'path':path,'fps':30,'shape':[32,32,3]},0,16,checkpoint=checkpoint)
    assert count==3

def test_normal_convert_still_completes_and_failure_is_not_cancelled(tmp_path,monkeypatch):
    root=source(tmp_path).root;path=tmp_path/'job.yaml'
    path.write_text(yaml.safe_dump(dict(schema_version=1,stage='convert',inputs={'dataset':str(root)},
        execution={'task_instruction':'pick cube'},output={'directory':str(tmp_path/'out')})))
    plan=prepare_recipe(read_recipe(path));result=l.run(plan,events=lambda _:None,commands=lambda:())
    assert result.status=='completed'and len(n.load_catalog(tmp_path/'out').episodes)==2
    def failed(*args,**kwargs):raise OSError('disk full')
    monkeypatch.setattr(l,'materialize',failed)
    with pytest.raises(OSError,match='disk full'):l.run(plan,events=lambda _:None,commands=lambda:())


# Curation export



def test_selected_video_review_uses_absolute_frame_without_previous_fallback(video_source,tmp_path):
    view=c.save_curation(tmp_path/'view.json',video_source,frame_ranges={'e0':(2,5)})
    item=c.review_frame(view,'e0',0,cameras=('side',))
    assert item['original_frame']==2 and item['selection_frame']==0
    assert abs(item['rgb']['side'].mean()-60)<3 and item['video_pts_s']['side']==pytest.approx(2/30)
    np.testing.assert_array_equal(item['values']['joint_targets'],n.read_array(view.episodes[0],'joint_targets')[0])
    with pytest.raises(n.DataError):c.review_frame(view,'e0',3)
    with pytest.raises(n.DataError):c.review_frame(view,'e0',0,cameras=('missing',))

def test_rgb_statistics_state_sampling_scope(video_source,tmp_path):
    view=c.save_curation(tmp_path/'view.json',video_source,frame_ranges={'e0':(2,5)})
    stats=c.rgb_statistics(view,'side',stride=1)
    assert stats['decoded_frames']==3 and stats['scope']['frames']==3
    assert len(stats['mean_rgb_0_255'])==3 and abs(stats['mean_rgb_0_255'][0]-90)<3
    assert stats['sampled'] is False and stats['unit']=='uint8_rgb_0_255'

def test_revision_lineage_reload_and_independent_export_are_unchanged(video_source,tmp_path):
    v1=c.save_curation(tmp_path/'v1.json',video_source)
    v2=c.save_curation(tmp_path/'v2.json',n.load_catalog(v1.root))
    before=file_sha256(video_source.episodes[0].file)
    archive=c.export_native(v2,tmp_path/'archive')
    assert archive.execution['archive_only'] is True
    assert archive.episodes[0].file.stat().st_ino!=video_source.episodes[0].file.stat().st_ino
    assert Path(archive.episodes[0].media['side']['path']).stat().st_ino!=Path(video_source.episodes[0].media['side']['path']).stat().st_ino
    np.testing.assert_array_equal(n.read_array(archive.episodes[0],'joint_targets'),n.read_array(video_source.episodes[0],'joint_targets'))
    assert file_sha256(video_source.episodes[0].file)==before
    history=c.revision_history(v2)
    assert [r['kind'] for r in history]==['curated','curated','native']
    assert history[0]['identity']==__import__('dataclasses').asdict(v2.identity)

def test_rgb_stride_counts_actual_decoded_and_used_frames_separately(video_source):
    stats=c.rgb_statistics(video_source,'side',stride=2)
    assert stats['decoded_frames']==6 and stats['sampled_frames']==3

@pytest.mark.parametrize(('fps', 'timescale'), [(Fraction(30000, 1001), '30000'), (30, '1000')])
def test_review_accepts_fractional_rates_and_quantized_cfr_timestamps(tmp_path, fps, timescale):
    import av
    from robot_learning_workbench.data.review import EpisodeReview

    video = tmp_path / 'camera.mp4'
    with av.open(str(video), 'w', options={'video_track_timescale': timescale}) as output:
        stream = output.add_stream('libx264', rate=fps)
        stream.width = 64
        stream.height = 48
        stream.pix_fmt = 'yuv420p'
        for i in range(6):
            frame = av.VideoFrame.from_ndarray(np.full((48, 64, 3), i * 30, np.uint8), format='rgb24')
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    with n.NativeRun(tmp_path / 'source', execution()) as run:
        segment = run.segment('one')
        segment.write_episode(episode(6), episode_id='e0', media={'side': video})
        segment.commit()
    with av.open(str(video)) as decoded:
        frames = list(decoded.decode(video=0))
    if timescale == '30000':
        assert n.load_catalog(run.root).episodes[0].media['side']['fps'] == '30000/1001'
    else:
        assert frames[1].time_base == Fraction(1, 1000)
        assert abs(float(frames[1].pts * frames[1].time_base) - 1 / 30) > 1e-5

    item = c.review_frame(run.root, 'e0', 1, cameras=('side',))
    assert abs(item['rgb']['side'].mean() - 30) < 3
    assert item['video_pts_s']['side'] == pytest.approx(1 / float(fps), abs=1 / int(timescale))
    with EpisodeReview(run.root, 'e0') as reader:
        assert abs(reader.frame(2)['rgb']['side'].mean() - 60) < 3
        assert abs(reader.frame(1)['rgb']['side'].mean() - 30) < 3

def test_review_frame_closes_partially_read_hdf5_and_video_generators(video_source, monkeypatch):
    opened = []
    for name in ('_chunks', '_video_frames'):
        original = getattr(c, name)
        def remember(*args, original=original, **kwargs):
            stream = original(*args, **kwargs)
            opened.append(stream)
            return stream
        monkeypatch.setattr(c, name, remember)
    c.review_frame(video_source, 'e0', 2)
    assert len(opened) == 3
    assert all(stream.gi_frame is None for stream in opened)

def test_review_releases_handles_on_context_exit(video_source):
    from robot_learning_workbench.data.review import EpisodeReview

    with EpisodeReview(video_source.root, 'e0') as reader:
        reader.frame(2)
        decoder = reader.decoders['side']
        file = reader.file
        assert file.id.valid and decoder.gi_frame is not None
    assert not file.id.valid and decoder.gi_frame is None

def test_review_closes_hdf5_on_constructor_failure(video_source, monkeypatch):
    import h5py
    from robot_learning_workbench.data import review

    original_getitem = h5py.File.__getitem__
    opened = []
    def fail_group_lookup(file, key):
        if key == 'data/'+video_source.episodes[0].key:
            opened.append(file)
            raise RuntimeError('failed to open Episode group')
        return original_getitem(file, key)
    monkeypatch.setattr(review, 'load_catalog', lambda source: video_source)
    monkeypatch.setattr(h5py.File, '__getitem__', fail_group_lookup)
    with pytest.raises(RuntimeError, match='failed to open Episode group'):
        review.EpisodeReview(video_source.root, 'e0')
    assert len(opened) == 1 and not opened[0].id.valid

def test_recipe_worker_convert_reuses_materialize_and_official_consumer(tmp_path):
    import yaml
    source = lerobot_dataset_source
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.run import _run_stage
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    src=source(tmp_path);path=tmp_path/'convert.yaml'
    path.write_text(yaml.safe_dump(dict(schema_version=1,stage='convert',inputs={'dataset':str(src.root)},execution={'task_instruction':'pick red cube'},output={'directory':str(tmp_path/'official')})))
    result=_run_stage(prepare_recipe(read_recipe(path)),events=lambda _:None,commands=lambda:())
    assert result.status=='completed'
    d=LeRobotDataset('workbench/native',root=tmp_path/'official',video_backend='pyav')
    assert len(d)==6 and tuple(d[0]['action'].shape)==(6,)


# Curation library

from checkpoint_fixture import library

def test_catalog_discovers_source_annotation_datagen_and_official_and_reviews_each(library,tmp_path):
    workspace,paths=library
    before={p:file_sha256(p)for p in workspace.rglob('*')if p.is_file()}
    rows=execute({'operation':'curation_datasets','arguments':{'workspace':str(workspace)}})['datasets']
    assert {r['category']for r in rows}=={'source','annotation','datagen','lerobot'}
    assert {r['path']for r in rows}=={str(p)for p in paths.values()}
    for row in rows:
        assert row['episodes']==1 and row['frames']==4 and row['readable']
        catalog=execute({'operation':'catalog','arguments':{'path':row['path']}})
        selection=catalog['inspection']['episodes'][0]['selection_id']
        review=execute({'operation':'frame','arguments':{'source':row['path'],'selection_id':selection,'frame':2,'preview_directory':str(tmp_path/'preview')}})
        assert review['original_frame']==2 and set(review['images'])=={'side','wrist'}
        for image in review['images'].values():
            header,pixels=Path(image).read_bytes().split(b'\n255\n',1)
            assert b'64 48'in header  # Review retains the stored camera resolution.
            assert abs(np.frombuffer(pixels,np.uint8).mean()-90)<3
        plot=execute({'operation':'episode_plot','arguments':{'source':row['path'],'selection_id':selection}})
        assert plot['frames']==4 and len(plot['targets'])==4
    assert before=={p:file_sha256(p)for p in workspace.rglob('*')if p.is_file()}

def test_library_reports_broken_and_empty_runs_without_hiding_good_results(library):
    workspace,paths=library
    broken=workspace/'source'/'broken';broken.mkdir();(broken/'run.json').write_text('{}')
    with native.NativeRun(workspace/'source'/'empty',execution('source')):pass
    rows=execute({'operation':'curation_datasets','arguments':{'workspace':str(workspace)}})['datasets']
    by_path={r['path']:r for r in rows}
    assert all(by_path[str(path)]['readable']for path in paths.values())
    assert not by_path[str(broken)]['readable'] and by_path[str(broken)]['error']
    assert by_path[str(workspace/'source'/'empty')]['episodes']==0

def test_persistent_reader_seeks_exact_recorded_frames_for_all_four_types(library):
    from robot_learning_workbench.data.review import EpisodeReview
    workspace,paths=library
    before={p:file_sha256(p)for p in workspace.rglob('*')if p.is_file()}
    for source in paths.values():
        ep=native.load_catalog(source).episodes[0]
        reader=EpisodeReview(source,ep.selection_id or ep.episode_id)
        try:
            first=reader.frame(0);decoder=reader.decoders['side']
            second=reader.frame(1)
            assert reader.decoders['side']is decoder  # Sequential playback reuses the codec.
            assert second['timestamp_s']>first['timestamp_s']
            for index in (3,2,2,0,1):
                result=reader.frame(index)
                assert result['original_frame']==index
                assert abs(result['rgb']['side'].mean()-(30+index*30))<3
                assert abs(result['video_pts_s']['side']-index/30)<1e-6
        finally:reader.close()
        assert not reader.decoders and reader.file is None
    assert before=={p:file_sha256(p)for p in workspace.rglob('*')if p.is_file()}

def test_manual_deletion_isolated_in_dataset_picker_and_stale_recipe_blocks(library):
    from shutil import rmtree
    from real2sim_builder.files import write
    from robot_learning_workbench.data.curation import discover_datasets
    from robot_learning_workbench.recipe import RecipeError, prepare_recipe, read_recipe

    workspace, paths = library
    recipe = workspace/'annotation.yaml'
    write(recipe, {'schema_version':1,'stage':'annotation','engine':'mujoco',
                   'inputs':{'dataset':str(paths['source']), 'scene':str(workspace/'missing-scene.json')},
                   'execution':{'mode':'manual'}, 'output':{'directory':'unstarted'},
                   'functions':{'acceptance':{'function':'acceptance.manual','params':{}}}})
    doc = read_recipe(recipe)
    rmtree(paths['source'])
    (paths['annotation']/'run.json').write_text('[')
    rows = {row['category']:row for row in discover_datasets(workspace)}
    assert 'source' not in rows
    assert rows['datagen']['readable'] and rows['lerobot']['readable']
    assert not rows['annotation']['readable'] and rows['annotation']['error']
    with pytest.raises(RecipeError,match='inputs.dataset') as error:
        prepare_recipe(doc)
    assert error.value.effect=='not_started' and not (workspace/'unstarted').exists()


# Dataset io performance

def test_owned_publication_reuses_commits_with_canonical_identity(tmp_path, monkeypatch):
    event_dir = tmp_path / 'worker'
    event_dir.mkdir()
    (event_dir / 'run.json').write_text('{}')
    state = {'seq': 0, 'context': {}}
    observed = []
    opens = []
    import h5py
    real_open = h5py.File

    def file(path, *args, **kwargs):
        if '/segments/' in str(path):
            opens.append(path.parent.name)
        return real_open(path, *args, **kwargs)

    def events(event):
        worker._stage_event(event_dir, state, event)
        observed.append(event['payload']['dataset_identity']['dataset_id'])

    with native.NativeRun(tmp_path / 'native', execution('simulation_evaluation')) as owner:
        segments = [owner.segment(f'ep-{i}') for i in range(4)]
        claims = [owner.claim_attempt(segment) for segment in segments]
        for ordinal in (1, 0, 2, 3):
            with monkeypatch.context() as patch:
                patch.setattr(h5py, 'File', file)
                summary = publication.publish_attempt(
                    owner, segments[ordinal], claims[ordinal], episode(), {},
                    {'category': 'max_steps', 'success': False}, events)
            catalog = native.load_catalog(owner.root)
            assert observed[-1] == catalog.identity.dataset_id
            assert summary['completed_episodes'] == summary['failures'] == len(observed)
        assert [ep.episode_id for ep in catalog.episodes] == [f'evaluation-{i}' for i in range(1, 5)]
    assert opens == ['00000001-ep-1']

def test_resumed_publication_revalidates_unknown_events(tmp_path):
    config = execution('source')
    config['task_code'] = {'placement.py': 'b'*64}
    with native.NativeRun(tmp_path / 'dataset', config) as owner:
        segment = owner.segment('old')
        claim = owner.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='old')
        segment.record_attempt(claim, status='success', episode_id='old')
        segment.commit()
    with native.NativeRun(owner.root, config, append=True) as resumed:
        segment = resumed.segment('new')
        claim = resumed.claim_attempt(segment)
        segment.write_episode(episode(), episode_id='new')
        segment.record_attempt(claim, status='success', episode_id='new')
        segment.commit()
        events = []
        publication.publish_event(resumed, 'new', events.append)
        full = native.load_catalog(owner.root)
        assert events[0]['payload']['dataset_identity']['dataset_id'] == full.identity.dataset_id
        # Plain protocol input cannot use writer-local proof. An old segment
        # disappearing after the event was sent changes the verified identity.
        import shutil
        event_dir = tmp_path / 'worker'
        event_dir.mkdir()
        (event_dir / 'run.json').write_text('{}')
        metadata = owner.root / 'run.json'
        original = metadata.read_bytes()
        native.atomic_json(metadata, dict(native.read_json(metadata), dataset_id='different-source'))
        with pytest.raises(native.DataError, match='metadata identity changed'):
            worker._stage_event(event_dir, {'seq': 0, 'context': {}}, dict(events[0]))
        metadata.write_bytes(original)
        old_segment = full.episodes[0].file.parent
        shutil.rmtree(old_segment)
        with pytest.raises(native.DataError, match='부분 삭제') as partial:
            worker._stage_event(event_dir, {'seq': 0, 'context': {}}, dict(events[0]))
        assert partial.value.code == 'DATA_PARTIAL'
        for name in ('segment.json.gz', 'data.hdf5'):
            assert f'segments/{old_segment.name}/{name}' in str(partial.value)

@pytest.mark.parametrize('initial_pts', [0, 3])
def test_late_video_window_preserves_the_index_and_uses_seek_on_bound_clock(tmp_path, initial_pts):
    import av
    from lerobot.datasets.compute_stats import sample_indices, auto_downsample_height_width, get_feature_stats
    from robot_learning_workbench.data.lerobot import _video_window

    path = tmp_path / 'shard.mp4'
    with av.open(path, 'w') as output:
        stream = output.add_stream('libx264', rate=30)
        stream.width, stream.height, stream.pix_fmt = 64, 48, 'yuv420p'
        stream.options = {'g': '12', 'sc_threshold': '0'}
        for index in range(180):
            rgb = np.full((48, 64, 3), index, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format='rgb24')
            frame.pts = index + initial_pts
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    with av.open(path) as source:
        frames = list(source.decode(video=0))
    window = 132 if initial_pts == 0 else 132 + initial_pts
    indices = [window - initial_pts + i for i in sample_indices(8)]
    pixels = [auto_downsample_height_width(frames[i].to_ndarray(format='rgb24').transpose(2, 0, 1)) for i in indices]
    expected = get_feature_stats(np.stack(pixels), axis=(0, 2, 3), keepdims=True)
    decoded = []
    offset, start_frame = (4., 12) if initial_pts == 0 else (0., 132)
    start, stop, stats = _video_window(dict(path=path, fps=30, shape=[48, 64, 3], from_timestamp=offset),
                                       start_frame, start_frame + 8, checkpoint=lambda: decoded.append(1))
    assert (start, stop) == pytest.approx((window / 30, (window + 8) / 30))
    for key, value in expected.items():
        np.testing.assert_array_equal(stats[key], value if key == 'count' else np.squeeze(value / 255., axis=0))
    assert len(decoded) <= 20 if initial_pts == 0 else len(decoded) == 140

@pytest.mark.parametrize('operation', ['quality', 'review', 'validation'])
def test_trimmed_analysis_reuses_one_hdf5_handle(tmp_path, monkeypatch, operation):
    with native.NativeRun(tmp_path / 'native', execution()) as owner:
        segment = owner.segment('one')
        segment.write_episode(episode(8), episode_id='original')
        segment.commit()
    catalog = native.load_catalog(owner.root)
    ep = replace(catalog.episodes[0], start=2, stop=7)
    catalog = replace(catalog, episodes=(ep,))
    monkeypatch.setattr(review, 'load_catalog', lambda _: catalog)
    monkeypatch.setattr(curation, '_catalog', lambda _: catalog)
    import h5py
    original = h5py.File
    opened = []

    def file(*args, **kwargs):
        handle = original(*args, **kwargs)
        opened.append(handle)
        return handle

    monkeypatch.setattr(h5py, 'File', file)
    if operation == 'quality':
        result = quality.episode_quality(catalog, ep, {})
        assert result['duration'] == pytest.approx(5 / 30)
    elif operation == 'review':
        with review.EpisodeReview(catalog.root, 'original') as reader:
            info = reader.info()
            assert info['plot']['original_range'] == [2, 7]
            assert reader.frame(0)['original_frame'] == 2
    else:
        assert validation.validate_dataset(catalog, inspect_video=False)['episodes'][0]['frames'] == 5
    assert len(opened) == 1
    assert not opened[0].id.valid

@pytest.mark.parametrize('dtype', [np.float32, np.float64])
def test_motion_metrics_match_framewise_reference_across_chunk_boundaries(tmp_path, dtype):
    import torch

    frames = 4300
    rng = np.random.default_rng(41)
    times = np.cumsum(rng.uniform(.025, .047, frames))
    targets = (2e-4*rng.normal(size=(frames, 6))).astype(dtype)
    positions = np.cumsum(rng.normal(0., 4e-5, (frames, 3)), axis=0).astype(dtype)
    poses = np.repeat(np.eye(4, dtype=dtype)[None], frames, axis=0)
    poses[:, :3, 3] = positions
    sample = episode(frames)
    sample.data['joint_targets'] = torch.from_numpy(targets)
    sample.data['obs']['timestamp'] = torch.from_numpy(times[:, None])
    sample.data['obs']['datagen_info'] = {
        'eef_pose': {'tool0': torch.from_numpy(poses)}, 'object_pose': {'cube_red': torch.from_numpy(poses)}}
    config = execution('source')
    config['recording'].update(pose_frame='robot_base', units='m_rad_s')
    with native.NativeRun(tmp_path / 'native', config) as owner:
        segment = owner.segment('curve')
        segment.write_episode(sample, episode_id='curve')
        segment.commit()
    catalog = native.load_catalog(owner.root)
    first, stop = 7, 4231
    ep = replace(catalog.episodes[0], start=first, stop=stop)
    old_velocity = None
    acceleration = np.zeros(6)
    idle = cmd_idle = 0
    distance = 0.
    for index in range(first+1, stop):
        dt = float(times[index] - times[index-1])
        velocity = (targets[index] - targets[index-1]) / dt
        if old_velocity is not None:
            acceleration += ((velocity - old_velocity) / dt)**2
        old_velocity = velocity
        step = np.linalg.norm(positions[index] - positions[index-1])
        cmd_idle += np.max(np.abs(velocity)) < np.deg2rad(1)
        idle += step / dt < .002
        distance += float(step)
    result = quality.episode_quality(catalog, ep, {})
    intervals = stop-first-1
    assert result['command_stop_fraction'] == cmd_idle / intervals
    assert result['stop_fraction'] == idle / intervals
    assert result['jitter'] == pytest.approx(np.sqrt(acceleration[:5].mean() / (intervals-1)), rel=1e-12)
    assert result['gripper_jitter'] == pytest.approx(np.sqrt(acceleration[5] / (intervals-1)), rel=1e-12)
    assert result['target_movement_m'] == pytest.approx(distance, rel=2e-8)
    assert result['lift_height_m'] == float(positions[first:stop, 2].max()) - float(positions[first, 2])
    assert result['initial_objects']['cube_red'] == positions[0].tolist()


# Dataset merge

@pytest.mark.parametrize('operation', ['merge', 'materialize', 'export_real_eval', 'export_expert_corrections'])
@pytest.mark.parametrize('folder', ['scenes', 'devices', 'runtime', '.assets'])
def test_publication_refuses_protected_output_before_loading_dataset(tmp_path, operation, folder):
    parent = tmp_path/folder/'original'
    parent.mkdir(parents=True)
    with pytest.raises(ValueError, match='새 Dataset 위치'):
        execute(dict(operation=operation, arguments=dict(workspace=str(tmp_path), output=str(parent/'new'))))
    assert not list(parent.iterdir())


def test_ui_operation_merges_three_official_datasets_with_exact_actions_and_unchanged_inputs(tmp_path):
    source = lerobot_dataset_source
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    originals=[source(tmp_path,'source'+str(i))for i in range(3)]
    roots=[lerobot.materialize(cat,tmp_path/f'dataset{i}',task='Pick the red cube')for i,cat in enumerate(originals)]
    before={p:file_sha256(p)for root in roots for p in root.rglob('*')if p.is_file()}
    result=execute({'operation':'merge','arguments':{'workspace':str(tmp_path),'sources':[str(root)for root in roots],'output':str(tmp_path/'merged')}})
    ds=LeRobotDataset('workbench/native',root=result['path'],video_backend='pyav')
    assert ds.num_episodes==6 and len(ds)==18
    expected=np.concatenate([native.read_array(ep,'joint_targets')for cat in originals for ep in cat.episodes])
    np.testing.assert_array_equal(np.asarray(ds.hf_dataset.with_format(None)[:]['action']),expected)
    assert before=={p:file_sha256(p)for root in roots for p in root.rglob('*')if p.is_file()}
    with pytest.raises(native.DataError):
        execute({'operation':'merge','arguments':{'workspace':str(tmp_path),'sources':[str(roots[0]),str(roots[0])],'output':str(tmp_path/'duplicate')}})
    assert not(tmp_path/'duplicate').exists()

def test_ui_merge_requires_official_folders_before_creating_output(tmp_path):
    source = lerobot_dataset_source
    one=source(tmp_path,'one');two=source(tmp_path,'two')
    with pytest.raises(native.DataError,match='LeRobot'):
        execute({'operation':'merge','arguments':{'workspace':str(tmp_path),'sources':[str(one.root),str(two.root)],'output':str(tmp_path/'bad')}})
    assert not(tmp_path/'bad').exists() and not(tmp_path/'bad.staging').exists()


# Dataset publication visibility

def test_failure_after_one_official_episode_is_not_discoverable_or_directly_readable(tmp_path,monkeypatch):
    from lerobot.datasets.lerobot_dataset import LeRobotDataset,LeRobotDatasetMetadata
    cat=source(tmp_path,'source');base=tmp_path/'workspace/dataset';base.mkdir(parents=True)
    good=l.materialize(cat,base/'good',task='pick cube');before={p:file_sha256(p)for p in good.rglob('*')if p.is_file()}
    save=LeRobotDatasetMetadata.save_episode;write=LeRobotDataset._save_episode_data;count=0;during=[]
    def observed(self,*args,**kwargs):
        result=save(self,*args,**kwargs);during.extend(c.discover_datasets(base.parent));return result
    def failed(self,*args,**kwargs):
        nonlocal count
        count+=1
        if count==2:raise OSError('second Episode disk failure')
        return write(self,*args,**kwargs)
    monkeypatch.setattr(LeRobotDatasetMetadata,'save_episode',observed);monkeypatch.setattr(LeRobotDataset,'_save_episode_data',failed)
    with pytest.raises(OSError,match='second Episode'):l.materialize(cat,base/'failed',task='pick cube')
    pending=base/'failed.staging';assert not pending.exists() and not(base/'failed').exists()
    assert all(Path(row['path'])!=pending for row in during)
    assert all(Path(row['path'])!=pending for row in c.discover_datasets(base.parent))
    with pytest.raises(n.DataError):n.load_catalog(pending)
    assert before=={p:file_sha256(p)for p in good.rglob('*')if p.is_file()}

def test_failed_final_rename_cannot_be_read_even_after_writers_are_closed(tmp_path,monkeypatch):
    cat=source(tmp_path);output=tmp_path/'workspace/dataset/final';output.parent.mkdir(parents=True)
    rename=l._move
    def failed(a,b):
        if Path(b)==output:raise OSError('publish rename denied')
        return rename(a,b)
    monkeypatch.setattr(l,'_move',failed)
    with pytest.raises(OSError,match='publish rename denied'):l.materialize(cat,output,task='pick cube')
    pending=output.with_name('final.staging')
    assert not output.exists() and not pending.exists()
    with pytest.raises(n.DataError):n.load_catalog(pending)
    assert c.discover_datasets(tmp_path/'workspace')==[]

def test_publication_rejects_dangling_link_and_concurrent_empty_directory(tmp_path, monkeypatch):
    catalog = source(tmp_path)
    output = tmp_path/'final'
    output.symlink_to(tmp_path/'missing')
    with pytest.raises(n.DataError) as conflict:
        l.materialize(catalog, output, task='pick cube')
    assert str(output) in str(conflict.value) and not (tmp_path/'missing').exists()
    output.unlink()
    move = l._move

    def reserve(old, new):
        new.mkdir()
        move(old, new)

    monkeypatch.setattr(l, '_move', reserve)
    with pytest.raises(n.DataError) as conflict:
        l.materialize(catalog, output, task='pick cube')
    assert str(output) in str(conflict.value) and list(output.iterdir()) == []


def test_atomic_publish_is_readable_at_the_rename_boundary(tmp_path, monkeypatch):
    catalog = source(tmp_path)
    output = tmp_path / 'final'
    original_rename = l._move

    def publication_boundary(old, new):
        if Path(new) != output:
            return original_rename(old, new)
        assert not (Path(old) / 'workbench-publication.json').exists()
        with pytest.raises(n.DataError, match='publication is incomplete'):
            l.lerobot_catalog(old)
        original_rename(old, new)
        assert len(l.lerobot_catalog(new).episodes) == 2
        raise SystemExit('worker stopped directly after rename')

    monkeypatch.setattr(l, '_move', publication_boundary)
    with pytest.raises(SystemExit, match='directly after rename'):
        l.materialize(catalog, output, task='pick cube')
    assert len(l.lerobot_catalog(output).episodes) == 2

def test_retried_conversion_publishes_without_touching_old_staging(tmp_path, monkeypatch):
    from dataclasses import replace
    from robot_learning_workbench import run

    catalog = source(tmp_path)
    output = tmp_path / 'converted'
    script = tmp_path / 'convert.yaml'
    script.write_text(yaml.safe_dump(dict(schema_version=1, stage='convert', inputs={'dataset': str(catalog.root)},
                                          execution={'task_instruction': 'pick cube'}, output={'directory': str(output)})))
    req = run.start_request(script, 'convert-first', expected_stage='convert')
    with monkeypatch.context() as worker:
        worker.setattr(run.subprocess, 'Popen', lambda *a, **kw: None)
        first = run.start(req)
        pending = run.output_auxiliary_path(output, '.staging')
        pending.mkdir()
        (pending / 'unfinished').write_text('old worker')
        run._status(first.run_dir, 'failed', 'terminal')
        run.start(replace(req, request_id='convert-again'))
    assert l.materialize(catalog, output, task='pick cube') == output
    assert len(l.lerobot_catalog(output).episodes) == 2
    assert (pending / 'unfinished').read_text() == 'old worker'
    assert not run.output_auxiliary_path(output, '.staging').exists()

def test_published_and_external_legacy_official_datasets_remain_readable(tmp_path):
    cat=source(tmp_path);base=tmp_path/'workspace/dataset';base.mkdir(parents=True)
    good=l.materialize(cat,base/'good',task='pick cube')
    legacy=base/'external';shutil.copytree(good,legacy)
    assert not (good/'workbench-publication.json').exists()
    (legacy/'workbench.json').unlink()
    assert len(n.load_catalog(good).episodes)==2 and len(n.load_catalog(legacy).episodes)==2
    assert {row['name']for row in c.discover_datasets(base.parent)if row['readable']}=={'good','external'}

def test_failed_publication_intent_write_closes_official_dataset(tmp_path,monkeypatch):
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    close=LeRobotDataset.finalize;closed=[];atomic=l.atomic_json
    def tracked(self):closed.append(self.root);return close(self)
    def fail(path,*args,**kwargs):
        if Path(path).name=='workbench-publication.json':raise OSError('intent write failed')
        return atomic(path,*args,**kwargs)
    monkeypatch.setattr(LeRobotDataset,'finalize',tracked);monkeypatch.setattr(l,'atomic_json',fail)
    with pytest.raises(OSError,match='intent write failed'):
        l.create_staging(tmp_path/'out',features={'action':{'dtype':'float32','shape':(6,),'names':None}},fps=30)
    assert tmp_path/'out.staging'in closed
    assert not(tmp_path/'out').exists() and not(tmp_path/'out.staging').exists()


# Dataset validation

def test_recorded_quality_reports_clock_nonfinite_and_saturation_without_writes(tmp_path):
    import torch
    from robot_learning_workbench.data.validation import validate_dataset

    path = tmp_path / 'dataset'
    execution = {'stage': 'source', 'engine': 'mujoco', 'recording': {'fps': 30, 'units': 'model_rad'}}
    with NativeRun(path, execution) as run:
        segment = run.segment('fixture')
        ep = episode(5)
        ep.data['obs']['timestamp'] = torch.tensor([0., 1/30, 1/30, 3/30, 4/30])
        ep.data['obs']['policy'] = {'joint_pos': torch.zeros(5, 6)}
        ep.data['obs']['policy']['joint_pos'][-1, 0] = float('nan')
        ep.data['joint_targets'] = torch.tensor([[0.]*6, [0.]*6, [0.]*6, [1.]*6, [1.]*6])
        ep.data['commands'] = {'saturation_mask': torch.tensor([[False]*6]*4 + [[True] + [False]*5])}
        segment.write_episode(ep, episode_id='e0')
        segment.commit()
    original = {p: p.read_bytes() for p in path.rglob('*') if p.is_file()}
    report = validate_dataset(path)
    row = report['episodes'][0]
    assert row['clock']['duplicates'] == row['clock']['estimated_missing'] == 1
    assert row['nonfinite']['obs/policy/joint_pos'] == 1
    assert row['saturation']['saturated_frames'] == 1
    assert row['timing_coverage']['missing_views'] == ['side', 'wrist']
    assert report['summary']['episode_length_frames']['min'] == 5
    assert original == {p: p.read_bytes() for p in path.rglob('*') if p.is_file()}

def test_lerobot_original_frame_indices_are_used_for_drops_and_duplicates(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.data import validation

    values = {'timestamp': np.arange(4) / 30, 'source.timestamp': np.array([0., 1/30, 1/30, 4/30]),
              'source.frame_index': np.array([0, 1, 1, 4]), 'observation.state': np.zeros((4, 6)),
              'action': np.zeros((4, 6))}
    ep = SimpleNamespace(format='lerobot', episode_id='e0', selection_id=None, start=0, stop=None,
                         num_frames=4, metadata={}, media={})
    dataset = Catalog(Path(tmp_path), DatasetIdentity('fixture'), (ep,),
                      {'recording': {'fps': 30, 'units': 'model_rad'}}, kind='lerobot')
    monkeypatch.setattr(curation, '_catalog', lambda source: dataset)

    def chunks(episode, name, size, official, **kwargs):
        if name not in values:
            raise validation.DataError('CURATION_FIELD_MISSING', name, 'test fixture field is not recorded')
        yield values[name]

    monkeypatch.setattr(validation, '_chunks', chunks)
    row = validation.validate_dataset(dataset)['episodes'][0]
    assert row['clock']['frame_indices'] == 'source.frame_index'
    assert row['clock']['estimated_missing'] == 2
    assert row['clock']['duplicates'] == 1

def test_video_skew_uses_original_joint_clock_and_reports_additional_camera(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.data import validation

    info = _millisecond_video(tmp_path / 'overhead.mp4', [0, 33, 67])
    values = {'timestamp': np.arange(3) / 30, 'source.timestamp': np.array([12., 12.05, 12.1]),
              'observation.state': np.zeros((3, 6)), 'action': np.zeros((3, 6))}
    ep = SimpleNamespace(format='lerobot', episode_id='e0', selection_id=None, start=0, stop=None,
                         num_frames=3, metadata={}, media={'overhead': info})
    dataset = Catalog(tmp_path, DatasetIdentity('fixture'), (ep,), {'recording': {'fps': 30}}, kind='lerobot')
    monkeypatch.setattr(curation, '_catalog', lambda source: dataset)
    monkeypatch.setattr(validation, '_read', lambda episode, name, official, group: values.get(name))

    row = validation.validate_dataset(dataset)['episodes'][0]['timing_coverage']
    assert row['missing_views'] == ['side', 'wrist']
    video = row['cameras']['overhead']['video']
    assert video['off_grid_frames'] == video['missing_frames'] == 0
    np.testing.assert_allclose(video['video_to_joint_clock_skew_ms']['max'], 33.)


# Hub transfer

def test_upload_only_selects_model_processors_tokenizer_and_explicit_extras(tmp_path, monkeypatch):
    from robot_learning_workbench.learning import hub

    (tmp_path / 'shots').mkdir()
    files = {'config.json', 'model.safetensors', 'tokenizer.json', 'policy_preprocessor.json',
             'policy_postprocessor.json', 'normalization.safetensors'}
    for name in files | {'notes.txt', 'shots/raw.mp4', 'execution.log'}:
        (tmp_path / name).write_text('{"steps":[{"state_file":"normalization.safetensors"}]}')
    assert hub.upload_files(tmp_path, 'model') == sorted(files)
    assert hub.upload_files(tmp_path, 'model', extra_files=['notes.txt']) == sorted(files | {'notes.txt'})
    expected = hub.approved_files(tmp_path, {'repo_type': 'model'})
    calls = []
    class API:
        def repo_info(self, *a, **kw):
            return SimpleNamespace(sha=None, private=True, siblings=[])
        def upload_folder(self, **kw):
            calls.append(kw)
            assert {path.name for path in kw['folder_path'].iterdir()} == files
            return SimpleNamespace(oid='a' * 40, commit_url='fake')
    monkeypatch.setattr(hub, 'api', API)
    opts = dict(parent=None, private=True, initial=True, confirm=True, expected_files=expected)
    (tmp_path / 'notes.txt').write_text('changed')
    hub.upload(tmp_path, 'owner/model', 'model', **opts)
    assert len(calls) == 1 and calls[0]['parent_commit'] is None
    (tmp_path / 'tokenizer.json').write_text('changed')
    with pytest.raises(ValueError, match='Approved artifact files changed'):
        hub.upload(tmp_path, 'owner/model', 'model', **opts)
    assert len(calls) == 1


def test_resolve_pins_commit_and_download_reuses_official_cache(tmp_path,monkeypatch):
    from robot_learning_workbench.learning import hub
    calls=[]
    class API:
        def repo_info(self,repo_id,**kw):calls.append(kw);return SimpleNamespace(sha='a'*40,private=False)
    monkeypatch.setattr(hub,'api',lambda:API())
    monkeypatch.setattr(hub,'snapshot_download',lambda **kw:(calls.append(kw) or str(tmp_path)))
    resolved=hub.resolve('owner/data','dataset','main')
    assert resolved['commit']=='a'*40
    assert hub.download(resolved)==str(tmp_path)
    assert calls[-1]['revision']=='a'*40 and 'local_dir' not in calls[-1]

def test_upload_needs_explicit_scope_parent_and_confirmation(tmp_path,monkeypatch):
    from robot_learning_workbench.learning import hub
    (tmp_path/'meta').mkdir();(tmp_path/'meta/info.json').write_text('{}')
    calls=[]
    class API:
        def repo_info(self,*args,**kw):return SimpleNamespace(sha='a'*40,private=True)
        def upload_folder(self,**kw):calls.append(kw);return SimpleNamespace(oid='b'*40,commit_url='https://huggingface.co/owner/data/commit/'+ 'b'*40)
    monkeypatch.setattr(hub,'api',lambda:API())
    with pytest.raises(ValueError):hub.upload(tmp_path,'owner/data','dataset',parent='a'*40,private=True,confirm=False)
    with pytest.raises(ValueError):hub.upload(tmp_path,'owner/data','dataset',parent='c'*40,private=True,confirm=True)
    assert not calls
    with pytest.raises(ValueError, match='Approved artifact files changed'):
        hub.upload(tmp_path, 'owner/data', 'dataset', parent='a'*40, private=True, confirm=True,
                   expected_files={'meta/info.json': 'e'*64})
    assert not calls
    result=hub.upload(tmp_path,'owner/data','dataset',parent='a'*40,private=True,confirm=True)
    assert result['commit']=='b'*40 and calls[0]['parent_commit']=='a'*40
    assert 'token' not in calls[0] and 'delete_patterns' not in calls[0]

def test_upload_rejects_disguised_external_credential_symlink(tmp_path,monkeypatch):
    from robot_learning_workbench.learning import hub
    artifact=tmp_path/'artifact';(artifact/'meta').mkdir(parents=True);(artifact/'meta/info.json').write_text('{}')
    secret=tmp_path/'token';secret.write_text('controlled-fixture-secret');(artifact/'notes.bin').symlink_to(secret)
    monkeypatch.setattr(hub,'api',lambda:pytest.fail('Must reject before any remote call'))
    with pytest.raises(ValueError,match='symlink'):hub.upload(artifact,'owner/data','dataset',parent='a'*40,private=True,confirm=True)

def test_create_repository_needs_explicit_approval_and_never_reuses_existing(tmp_path,monkeypatch):
    from robot_learning_workbench.learning import hub
    calls=[]
    class API:
        def create_repo(self,**kw):calls.append(kw);return 'https://huggingface.co/datasets/owner/new-data'
    monkeypatch.setattr(hub,'api',lambda:API())
    with pytest.raises(ValueError):hub.create_repository('owner/new-data','dataset',private=True,confirm=False)
    assert calls==[]
    out=hub.create_repository('owner/new-data','dataset',private=True,confirm=True)
    assert out['private'] is True and calls==[{'repo_id':'owner/new-data','repo_type':'dataset','private':True,'exist_ok':False}]

def test_first_upload_requires_empty_remote_and_confirmation(tmp_path, monkeypatch):
    from robot_learning_workbench.learning import hub
    remote = SimpleNamespace(sha=None, private=True, siblings=[])
    monkeypatch.setattr(hub, 'api', lambda: SimpleNamespace(repo_info=lambda *a, **kw: remote))
    assert hub.resolve('owner/empty', 'dataset', 'main')['commit'] is None
    with pytest.raises(ValueError, match='first upload'):
        hub.upload(tmp_path, 'owner/empty', 'dataset', parent=None, private=True, confirm=True)
    (tmp_path/'meta').mkdir()
    (tmp_path/'meta/info.json').write_text('{}')
    remote.sha = 'b' * 40
    with pytest.raises(ValueError, match='Remote parent'):
        hub.upload(tmp_path, 'owner/empty', 'dataset', parent=None, private=True, confirm=True, initial=True)
    def forbidden(*args, **kwargs):
        raise PermissionError('private')
    monkeypatch.setattr(hub, 'api', lambda: SimpleNamespace(repo_info=forbidden))
    with pytest.raises(PermissionError):
        hub.resolve('owner/empty', 'dataset', 'main')


# Lerobot dataset

ROOT=Path(__file__).resolve().parents[2]



def test_materialization_preserves_lineage_and_saturation_without_training_features(tmp_path):
    from robot_learning_workbench.data.validation import validate_dataset

    metadata = {'source_lineage': {'dataset': {'dataset_id': 'original'}, 'episode_id': 'one'},
                'saturation': {'steps': 3, 'saturated_steps': 1, 'joint_events': 2}}
    original = lerobot_dataset_source(tmp_path, episode_metadata=metadata)
    official = l.materialize(original, tmp_path/'official', task='Pick and place')
    output = n.load_catalog(official)
    assert all(ep.metadata['source_lineage'] == metadata['source_lineage'] for ep in output.episodes)
    with pytest.raises(n.DataError, match='two independent'):
        c.split_dataset(output)
    report = validate_dataset(official, inspect_video=False)
    assert all(row['saturation']['saturated_frames'] == 1 for row in report['episodes'])
    info = json.loads((official/'meta/info.json').read_text())
    assert 'commands/saturation_mask' not in info['features']

    train = c.save_curation(tmp_path/'train.json', original, order=['ep0'], splits={'train': ['ep0']})
    val = c.save_curation(tmp_path/'val.json', original, order=['ep1'], splits={'val': ['ep1']})
    with pytest.raises(n.DataError, match='Shared source ancestry'):
        l.merge([train, val], tmp_path/'merged')

def test_control_contract_is_measured_pre_state_and_recorded_absolute_model_rad(tmp_path):
    src=lerobot_dataset_source(tmp_path)
    contract=l.control_contract(src)
    assert contract['joint_order']==src.execution['recording']['joint_order']
    assert contract['observation']['source']=='obs/policy/joint_pos'
    assert contract['observation']['phase']=='pre_step'
    assert contract['action']['source']=='joint_targets'
    assert contract['action']['meaning']=='absolute_model_joint_position_target'
    assert contract['action']['units']==['rad']*6
    assert contract['policy_tensor_dtype']=='float32'

@pytest.mark.parametrize('wrong',['ik/applied_joint_rad','states/joint_pos','actions'])
def test_diagnostic_or_post_step_action_never_silently_replaces_target(tmp_path,wrong):
    src=lerobot_dataset_source(tmp_path)
    with pytest.raises(n.DataError):l.materialize(src,tmp_path/'out',feature_map={'observation.state':'obs/policy/joint_pos','action':wrong})
    assert not (tmp_path/'out.staging').exists()

def test_named_features_and_projection_keep_raw_precision_and_exclude_diagnostics(tmp_path):
    src=lerobot_dataset_source(tmp_path);out=l.materialize(src,tmp_path/'out',task='pick red cube')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    d=LeRobotDataset('workbench/native',root=out,video_backend='pyav');raw=d.hf_dataset.with_format(None)[:]
    np.testing.assert_array_equal(np.asarray(raw['action']),n.read_array(src.episodes[0],'joint_targets').tolist()+n.read_array(src.episodes[1],'joint_targets').tolist())
    assert d.features['action']['dtype']=='float64'
    assert d.features['action']['names']==src.execution['recording']['joint_order']
    assert set(k for k in d.features if k.startswith(('ik','states'))) == set()
    assert json.loads((out/'workbench.json').read_text())['control_contract']['action']['source']=='joint_targets'

def test_cross_engine_merge_promotes_storage_without_changing_policy_units(tmp_path):
    a=lerobot_dataset_source(tmp_path,'mj','mujoco');b=lerobot_dataset_source(tmp_path,'isaac','isaac','float32')
    out=l.merge([a,b],tmp_path/'merged',task='pick red cube')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    d=LeRobotDataset('workbench/native',root=out,video_backend='pyav');raw=d.hf_dataset.with_format(None)[:]
    assert len(d)==12 and d.num_episodes==4 and d.features['observation.state']['dtype']=='float64'
    expected=np.concatenate([n.read_array(ep,'obs/policy/joint_pos') for cat in (a,b) for ep in cat.episodes])
    np.testing.assert_array_equal(np.asarray(raw['observation.state']),expected)
    assert len(set(e.episode_id for e in n.load_catalog(out).episodes))==4
    assert len(set(raw['source.dataset_id']))==2 and len(set(raw['source.episode_uid']))==4

def test_merge_rejects_unproven_control_spaces_and_duplicate_samples_before_creation(tmp_path):
    from dataclasses import replace
    a=lerobot_dataset_source(tmp_path)
    altered=copy.deepcopy(a.execution);altered['recording']['units']='degree'
    with pytest.raises(n.DataError):l.merge([a,replace(a,execution=altered)],tmp_path/'bad')
    with pytest.raises(n.DataError):l.merge([a,a],tmp_path/'duplicate')
    assert not (tmp_path/'bad.staging').exists() and not (tmp_path/'duplicate.staging').exists()

def test_merge_detects_episode_leakage_between_independently_saved_views(tmp_path):
    a=lerobot_dataset_source(tmp_path)
    train=c.save_curation(tmp_path/'train.json',a,order=['ep0'],frame_ranges={'ep0':(0,2)},splits={'train':['ep0']})
    val=c.save_curation(tmp_path/'val.json',a,order=['ep0'],frame_ranges={'ep0':(1,3)},splits={'val':['ep0']})
    with pytest.raises(n.DataError):l.merge([train,val],tmp_path/'leaked')
    assert not (tmp_path/'leaked.staging').exists()

def test_policy_dataset_requires_language_instruction_not_code_hash_as_task(tmp_path):
    src=lerobot_dataset_source(tmp_path)
    with pytest.raises(n.DataError):l.materialize(src,tmp_path/'unlabelled')
    assert not (tmp_path/'unlabelled.staging').exists()

def test_official_merge_and_rematerialized_split_keep_original_ids(tmp_path):
    a=lerobot_dataset_source(tmp_path,'mj','mujoco');b=lerobot_dataset_source(tmp_path,'isaac','isaac','float32')
    views=[c.save_curation(tmp_path/(name+'.json'),cat,frame_ranges={'ep0':(1,3)},splits={'train':['ep0'],'val':['ep1']}) for name,cat in [('mj',a),('isaac',b)]]
    merged=l.merge(views,tmp_path/'all',task='pick red cube')
    cat=n.load_catalog(merged)
    assert sorted(map(len,cat.splits.values()))==[2,2]
    train=l.materialize(cat,tmp_path/'train',split='train')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    d=LeRobotDataset('workbench/native',root=train,video_backend='pyav');raw=d.hf_dataset.with_format(None)[:]
    assert len(d)==4 and raw['source.frame_index']==[1,2,1,2]
    assert set(raw['source.episode_id'])=={'ep0'}
    # No dtype/units special case for official inputs.
    left=l.materialize(a,tmp_path/'left',task='pick red cube');right=l.materialize(b,tmp_path/'right',task='pick red cube')
    out=l.merge([left,right],tmp_path/'official-merge')
    assert len(n.load_catalog(out).episodes)==4

def test_same_engine_independent_datasets_are_supported_and_saved_contract_cannot_change_phase(tmp_path):
    a=lerobot_dataset_source(tmp_path,'a');b=lerobot_dataset_source(tmp_path,'b')
    out=l.merge([a,b],tmp_path/'same-engine',task='pick red cube')
    assert len(n.load_catalog(out).episodes)==4
    doc=json.loads((out/'workbench.json').read_text());doc['control_contract']['observation']['phase']='post_step';(out/'workbench.json').write_text(json.dumps(doc))
    with pytest.raises(n.DataError):l.materialize(out,tmp_path/'mislabelled',task='pick red cube')
    assert not (tmp_path/'mislabelled.staging').exists()

def test_curation_of_merged_official_dataset_preserves_verified_control_contract(tmp_path):
    a=lerobot_dataset_source(tmp_path,'a');b=lerobot_dataset_source(tmp_path,'b','isaac','float32')
    out=l.merge([a,b],tmp_path/'merged',task='pick red cube');cat=n.load_catalog(out)
    view=c.save_curation(tmp_path/'selected.json',cat,order=[cat.episodes[0].episode_id])
    selected=l.materialize(view,tmp_path/'selected')
    assert n.load_catalog(selected).metadata['control_contract']==cat.metadata['control_contract']

def test_merge_checks_second_official_joint_order_before_relabelling(tmp_path):
    left=l.materialize(lerobot_dataset_source(tmp_path,'a'),tmp_path/'left',task='pick red cube')
    right=l.materialize(lerobot_dataset_source(tmp_path,'b','isaac','float32'),tmp_path/'right',task='pick red cube')
    p=right/'meta/info.json';doc=json.loads(p.read_text());doc['features']['action']['names'].reverse();p.write_text(json.dumps(doc))
    with pytest.raises(n.DataError):l.merge([left,right],tmp_path/'wrong-order')
    assert not (tmp_path/'wrong-order.staging').exists()

@pytest.mark.parametrize('key,value',[('pose_frame','world'),('control_hz',60),('cameras',{'side':{'shape':[480,640,3],'fps':30,'color':'rgb'}})])
def test_saved_contract_must_match_frame_clock_and_official_camera_metadata(tmp_path,key,value):
    out=l.materialize(lerobot_dataset_source(tmp_path),tmp_path/'original',task='pick red cube')
    p=out/'workbench.json';doc=json.loads(p.read_text());doc['control_contract'][key]=value;p.write_text(json.dumps(doc))
    with pytest.raises(n.DataError):l.materialize(out,tmp_path/'wrong',task='pick red cube')
    assert not (tmp_path/'wrong.staging').exists()

def test_unknown_curated_archive_origin_is_not_automatically_merged(tmp_path):
    src=lerobot_dataset_source(tmp_path)
    view=c.save_curation(tmp_path/'v.json',src,order=['ep0'])
    archive=c.export_native(view,tmp_path/'archive')
    with pytest.raises(n.DataError):l.merge([src,archive],tmp_path/'duplicate-archive',task='pick red cube')
    assert not (tmp_path/'duplicate-archive.staging').exists()

def test_original_nan_timestamp_never_publishes(tmp_path):
    import h5py
    src=lerobot_dataset_source(tmp_path)
    with h5py.File(src.episodes[0].file,'r+') as f:f['data/'+src.episodes[0].key+'/obs/timestamp'][1]=np.nan
    with pytest.raises(n.DataError):l.materialize(src,tmp_path/'bad-time',task='pick red cube')
    assert not (tmp_path/'bad-time').exists()

def test_copied_resume_cannot_bypass_episode_duplicate_checks_via_official_conversion(tmp_path):
    src=lerobot_dataset_source(tmp_path,'fixture');reader=n.open_native(src.episodes[0])
    try:data=reader.load_episode(src.episodes[0].key,'cpu')
    finally:reader.close()
    with n.NativeRun(tmp_path/'original',src.execution) as owner:
        seg=owner.segment('one');claim=owner.claim_attempt(seg);seg.write_episode(data,episode_id='e0');seg.record_attempt(claim,status='success',episode_id='e0');seg.commit()
    with n.resume_to(owner.root,tmp_path/'copy',src.execution,independent=True):pass
    with pytest.raises(n.DataError):l.merge([owner.root,tmp_path/'copy'],tmp_path/'raw-duplicate',task='pick red cube')
    first=l.materialize(owner.root,tmp_path/'official-original',task='pick red cube');second=l.materialize(tmp_path/'copy',tmp_path/'official-copy',task='pick red cube')
    with pytest.raises(n.DataError):l.merge([first,second],tmp_path/'official-duplicate')

def test_known_workbench_recording_with_reversed_order_cannot_become_generic_projection(tmp_path):
    from dataclasses import replace
    src=lerobot_dataset_source(tmp_path);bad=copy.deepcopy(src.execution);bad['recording']['joint_order'].reverse()
    with pytest.raises(n.DataError):l.materialize(replace(src,execution=bad),tmp_path/'bad-order',task='pick red cube')
    assert not (tmp_path/'bad-order.staging').exists()

def lerobot_dataset__millisecond_video(path, ticks, *, rate=30):
    from fractions import Fraction
    import av

    with av.open(str(path), 'w', options={'video_track_timescale': '1000'}) as container:
        stream = container.add_stream('libx264', rate=rate)
        stream.width = stream.height = 32
        stream.pix_fmt = 'yuv420p'
        stream.codec_context.time_base = Fraction(1, 1000)
        for index, tick in enumerate(ticks):
            frame = av.VideoFrame.from_ndarray(np.full((32, 32, 3), 30 * index, np.uint8), format='rgb24')
            frame.pts = tick
            frame.time_base = Fraction(1, 1000)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return {'path': str(path), 'fps': str(rate), 'shape': [32, 32, 3]}

@pytest.mark.parametrize('fps', ['30', '30000/1001'])
def test_video_window_parses_fractional_rate_and_accepts_millisecond_cfr(tmp_path, fps):
    from fractions import Fraction
    import av

    rate = Fraction(fps)
    info = lerobot_dataset__millisecond_video(tmp_path / 'cfr.mp4', [round(i * 1000 / rate) for i in range(5)], rate=rate)
    with av.open(info['path']) as container:
        assert container.streams.video[0].time_base == Fraction(1, 1000)
    first, end, stats = l._video_window(info, 0, 5)
    assert first == 0.
    assert end == pytest.approx(.133 + 1 / float(rate))
    assert stats['count'].item() == 5

def test_video_window_rejects_variable_rate_and_missing_pts(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from fractions import Fraction
    from types import SimpleNamespace

    info = lerobot_dataset__millisecond_video(tmp_path / 'vfr.mp4', [0, 33, 67, 111, 144])
    with pytest.raises(n.DataError, match='non-CFR'):
        l._video_window(info, 0, 5)
    container = SimpleNamespace(streams=SimpleNamespace(video=[SimpleNamespace(time_base=Fraction(1, 1000))]),
                                decode=lambda **kwargs: iter([SimpleNamespace(pts=None)]))
    monkeypatch.setattr(l.av, 'open', lambda path: nullcontext(container))
    with pytest.raises(n.DataError, match='PTS'):
        l._video_window(info, 0, 5)

def test_materialize_accepts_reordered_cameras_and_equivalent_rate_metadata(tmp_path):
    from dataclasses import replace

    catalog = lerobot_dataset_source(tmp_path)
    side = lerobot_dataset__millisecond_video(tmp_path / 'side.mp4', [0, 33, 67])
    wrist = lerobot_dataset__millisecond_video(tmp_path / 'wrist.mp4', [0, 33, 67])
    ep0, ep1 = catalog.episodes
    reordered = replace(catalog, episodes=(replace(ep0, media={'side': side, 'wrist': wrist}),
        replace(ep1, media={'wrist': {**wrist, 'fps': '30/1'}, 'side': {**side, 'fps': '60/2'}})))
    output = l.materialize(reordered, tmp_path / 'official', task='pick red cube')
    reopened = l.lerobot_catalog(output)
    assert all(set(episode.media) == {'side', 'wrist'} for episode in reopened.episodes)


# Native lerobot

def test_exact_train_val_and_frame_range_through_official_factory(tmp_path):
    with n.NativeRun(tmp_path/'source',execution('source')) as run:
        seg=run.segment('source')
        for i in range(6):seg.write_episode(episode(5),episode_id=f'e{i}')
        seg.commit()
    view=c.save_curation(tmp_path/'view.json',n.load_catalog(run.root),order=['e4','e2','e5'],frame_ranges={'e4':(1,4)},splits={'train':['e4','e2'],'val':['e5']})
    train=l.materialize(view,tmp_path/'train',split='train');val=l.materialize(view,tmp_path/'val',split='val')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    a=LeRobotDataset('workbench/native',root=train,video_backend='pyav');b=LeRobotDataset('workbench/native',root=val,video_backend='pyav')
    assert len(a)==8 and len(b)==5 and a.num_episodes==2 and b.num_episodes==1
    assert set(a.hf_dataset.unique('source.episode_id'))=={'e4','e2'} and set(b.hf_dataset.unique('source.episode_id'))=={'e5'}
    raw=a.hf_dataset.with_format(None)[:]
    assert raw['source.frame_index']==[1,2,3,0,1,2,3,4]
    assert raw['source.timestamp']==pytest.approx([1/30,2/30,3/30,0,1/30,2/30,3/30,4/30])
    from lerobot.datasets.factory import make_dataset
    from lerobot.datasets.transforms import ImageTransformsConfig
    from types import SimpleNamespace as NS
    cfg=NS(dataset=NS(repo_id='workbench/native',root=train,revision=None,episodes=None,streaming=False,image_transforms=ImageTransformsConfig(enable=False),video_backend='pyav',use_imagenet_stats=False),policy=NS(reward_delta_indices=None,action_delta_indices=None,observation_delta_indices=None))
    official=make_dataset(cfg)
    from torch.utils.data import DataLoader
    actual=[]
    for batch in DataLoader(official,batch_size=3,shuffle=False,num_workers=0):actual.extend(batch['source.episode_id'])
    assert actual==['e4']*3+['e2']*5

def test_synthetic_video_is_linked_and_clip_offsets_decode_exactly(tmp_path):
    media = {}
    for i, camera in enumerate(('side', 'wrist')):
        media[camera] = tmp_path / f'{camera}.mp4'
        writer = AsyncVideoWriter(media[camera], width=64, height=48)
        for frame in range(20):
            writer.write(np.full((48, 64, 3), 10*frame + i*30, np.uint8))
        writer.close()
    with NativeRun(tmp_path / 'source', labelled_execution(TASK)) as run:
        segment = run.segment('one')
        segment.write_episode(episode(20), episode_id='demo_0', media=media)
        segment.commit()
    _assert_linked_clip(n.load_catalog(run.root), tmp_path)


def _assert_linked_clip(source, tmp_path):
    view=c.save_curation(tmp_path/'clip.json',source,frame_ranges={'demo_0':(10,18)})
    output=l.materialize(view,tmp_path/'training')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    ds=LeRobotDataset('workbench/native',root=output,video_backend='pyav')
    assert len(ds)==8 and len(ds.meta.video_keys)==2
    import av
    for camera,info in source.episodes[0].media.items():
        key='observation.images.'+camera;video_path=output/ds.meta.get_video_file_path(0,key)
        assert video_path.stat().st_ino==Path(info['path']).stat().st_ino
        assert file_sha256(video_path)==file_sha256(info['path'])
        frames=[]
        with av.open(info['path']) as container:
            for i,frame in enumerate(container.decode(video=0)):
                if 10<=i<18:frames.append(frame.to_ndarray(format='rgb24'))
                if i>=18:break
        for i in (0,3,7):
            actual=(ds[i][key].permute(1,2,0).numpy()*255).round().astype(np.uint8)
            np.testing.assert_array_equal(actual,frames[i])

    # Re-edit an already materialized official video Dataset, retaining offsets.
    official_view=c.save_curation(tmp_path/'second-clip.json',n.load_catalog(output),frame_ranges={'demo_0':(1,4)})
    second=l.materialize(official_view,tmp_path/'second-training')
    data=LeRobotDataset('workbench/native',root=second,video_backend='pyav')
    assert len(data)==3 and data.hf_dataset.with_format(None)[:]['source.frame_index']==[11,12,13]
    for camera,info in source.episodes[0].media.items():
        key='observation.images.'+camera
        with av.open(info['path']) as container:
            expected=next(frame.to_ndarray(format='rgb24') for i,frame in enumerate(container.decode(video=0)) if i==11)
        actual=(data[0][key].permute(1,2,0).numpy()*255).round().astype(np.uint8)
        np.testing.assert_array_equal(actual,expected)

def test_official_dataset_can_be_curated_and_rematerialized_without_sdk_selection(tmp_path):
    with n.NativeRun(tmp_path/'source',execution()) as run:
        seg=run.segment('initial')
        for i in range(4):seg.write_episode(episode(5),episode_id=f'e{i}')
        seg.commit()
    first=l.materialize(run.root,tmp_path/'first')
    official=n.load_catalog(first)
    view=c.save_curation(tmp_path/'curated.json',official,order=['e3','e1'],frame_ranges={'e3':(1,4)})
    output=l.materialize(view,tmp_path/'second')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    data=LeRobotDataset('workbench/native',root=output,video_backend='pyav')
    assert len(data)==8 and list(data.hf_dataset.unique('source.episode_id'))==['e3','e1']
    assert data.hf_dataset.with_format(None)[:]['source.frame_index']==[1,2,3,0,1,2,3,4]

def test_failed_official_parquet_write_never_publishes_and_does_not_change_prior(tmp_path,monkeypatch):
    with n.NativeRun(tmp_path/'source',execution()) as run:
        seg=run.segment('first');seg.write_episode(episode(),episode_id='e');seg.commit()
    first=l.materialize(run.root,tmp_path/'good');before={p:file_sha256(p) for p in first.rglob('*') if p.is_file()}
    import pyarrow.parquet as pq
    def fail(*args,**kwargs):raise OSError('disk full')
    with monkeypatch.context() as patch:
        patch.setattr(pq,'ParquetWriter',fail)
        with pytest.raises(OSError):l.materialize(run.root,tmp_path/'broken')
    assert not (tmp_path/'broken').exists()
    assert before=={p:file_sha256(p) for p in first.rglob('*') if p.is_file()}
    assert l.materialize(run.root,tmp_path/'broken') == tmp_path/'broken'

def test_materialization_refuses_writing_inside_original_native_dataset(tmp_path):
    with n.NativeRun(tmp_path/'source',execution()) as run:
        s=run.segment('one');s.write_episode(episode(),episode_id='first');s.commit()
    before=set(run.root.rglob('*'))
    with pytest.raises(n.DataError):l.materialize(run.root,run.root/'training')
    assert before==set(run.root.rglob('*'))

def test_no_video_dataset_uses_recorded_clock_instead_of_assuming_30hz(tmp_path):
    import torch
    cfg=execution();cfg['recording']['fps']=50
    with n.NativeRun(tmp_path/'source',cfg) as run:
        s=run.segment('one');e=episode(4);e.data['obs']['timestamp']=torch.arange(4,dtype=torch.float64).reshape(-1,1)/50;s.write_episode(e,episode_id='e');s.commit()
    out=l.materialize(run.root,tmp_path/'training')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    d=LeRobotDataset('workbench/native',root=out,video_backend='pyav')
    assert d.meta.fps==50
    assert d.hf_dataset.with_format(None)[:]['timestamp']==pytest.approx([0,.02,.04,.06])

@pytest.mark.parametrize('fps',[0,-1,True])
def test_invalid_recorded_fps_is_rejected_before_official_creation(tmp_path,fps):
    cfg=execution();cfg['recording']['fps']=fps
    with n.NativeRun(tmp_path/'source',cfg) as run:
        s=run.segment('one');s.write_episode(episode());s.commit()
    with pytest.raises(n.DataError):l.materialize(run.root,tmp_path/'invalid')
    assert not (tmp_path/'invalid.staging').exists()


# Single task

TASK='Pick the red cube and place it in cup 1.'



def labelled_source(root,task=TASK):
    with native.NativeRun(root,labelled_execution(task))as run:
        segment=run.segment('one');segment.write_episode(episode(4),episode_id='demo');segment.commit()
    return native.load_catalog(root)

def test_revision_export_and_merge_preserve_each_recorded_task(tmp_path):
    left=labelled_source(tmp_path/'left');right=labelled_source(tmp_path/'right',TASK.replace('cup 1','cup 2'))
    before={ep.file:file_sha256(ep.file)for cat in(left,right)for ep in cat.episodes}
    view=curation.save_curation(tmp_path/'view.json',left,frame_ranges={'demo':(1,4)})
    output=lerobot.materialize(view,tmp_path/'official')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    ds=LeRobotDataset('workbench/native',root=output,video_backend='pyav')
    assert ds[0]['task']==TASK and len(ds)==3
    merged=lerobot.merge([view,right],tmp_path/'merged')
    again=lerobot.materialize(merged,tmp_path/'again')
    final=LeRobotDataset('workbench/native',root=again,video_backend='pyav')
    assert [final[i]['task']for i in(0,3)]==[TASK,TASK.replace('cup 1','cup 2')]
    with pytest.raises(native.DataError):lerobot.materialize(left,tmp_path/'wrong',task='Different task')
    assert before=={ep.file:file_sha256(ep.file)for cat in(left,right)for ep in cat.episodes}


def test_official_multitask_episode_rejects_label_overwrite(tmp_path):
    source = tmp_path / 'multi'
    features = {'action': dict(dtype='float32', shape=(6,), names=None)}
    dataset = l.create_staging(source, features=features, fps=30)
    for task in ('pick', 'place'):
        dataset.add_frame({'action': np.zeros(6, dtype=np.float32), 'task': task})
    dataset.save_episode()
    l.publish(dataset, source)

    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    result = l.materialize(source, tmp_path / 'preserved')
    ds = LeRobotDataset('workbench/native', root=result)
    assert [ds[i]['task'] for i in range(2)] == ['pick', 'place']
    for task in ('pick', 'different'):
        with pytest.raises(n.DataError, match='multiple recorded tasks'):
            l.materialize(source, tmp_path / 'flattened', task=task)
    assert not (tmp_path / 'flattened').exists()


# Source randomness

def test_seedless_source_converts_without_inventing_episode_seed(tmp_path):
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench.data.lerobot import materialize
    from robot_learning_workbench.data.curation import inspect_dataset
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    cfg=copy.deepcopy(execution('source'));cfg.pop('seed')
    cfg.update(single_task='Pick the red cube.')
    cfg['recording'].update(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30)
    with native.NativeRun(tmp_path/'source',cfg)as run:
        segment=run.segment('one');claim=run.claim_attempt(segment);ep=episode(4);ep.seed=None
        segment.write_episode(ep,episode_id='one');segment.record_attempt(claim,status='success',episode_id='one');segment.commit()
    assert inspect_dataset(run.root)['episodes'][0]['seed']is None
    root=materialize(run.root,tmp_path/'official');dataset=LeRobotDataset('workbench/native',root=root,video_backend='pyav')
    assert dataset.num_episodes==1 and len(dataset)==4 and dataset[0]['task']=='Pick the red cube.'


# Task objects

def test_task_distribution_survives_lerobot_conversion_without_native_file_access(tmp_path):
    import numpy as np,torch,shutil
    from robot_learning_workbench.data.lerobot import materialize
    from robot_learning_workbench.data.quality import motion_quality
    from robot_learning_workbench.data.curation import save_curation
    settings=execution('source');settings.update(task_objects=['cube_blue'],single_task='Pick blue')
    settings['recording'].update(units='m_rad_s',pose_frame='robot_base')
    with native.NativeRun(tmp_path/'source',settings)as run:
        segment=run.segment('one');e=episode(6);poses=np.tile(np.eye(4),(6,1,1));poses[:,0,3]=np.arange(6)*.01
        e.data['obs']['datagen_info']={'object_pose':{'cube_blue':torch.from_numpy(poses),'cube_red':torch.from_numpy(poses)}}
        segment.write_episode(e,episode_id='e');segment.commit()
    selected=save_curation(tmp_path/'trimmed.json',run.root,frame_ranges={'e':(3,6)})
    output=materialize(selected,tmp_path/'official')
    shutil.rmtree(run.root)
    catalog=native.load_catalog(output)
    assert catalog.execution['task_objects']==['cube_blue']
    assert motion_quality(catalog)['e']['initial_objects']=={'cube_blue':[0.,0.,0.]}


# Validation episode lineage


@pytest.fixture(scope='module')
def lineage_data(tmp_path_factory):
    root=tmp_path_factory.mktemp('real-native-lineage')
    execution = labelled_execution(None)
    execution.update(stage='source',partition='unpartitioned',rng_policy='source_base_seed_plus_attempt_minus_one',episodes=2)
    media = {'side': _three_frame_video(root)}
    original=_write_native(root/'original',execution,media=media)
    original_files={path:file_sha256(path)for path in original.root.rglob('*')if path.is_file()}
    with native.resume_to(original.root,root/'resume-hardlink',execution):pass
    with native.resume_to(original.root,root/'resume-copy',execution,independent=True):pass
    hardlink=native.load_catalog(root/'resume-hardlink');copied=native.load_catalog(root/'resume-copy')
    independent=_write_native(root/'independent',execution,media=media)
    def export(label,catalog,episode='ep0',window=None):
        view=curation.save_curation(root/(label+'.json'),catalog,order=[episode],
            frame_ranges={}if window is None else{episode:window})
        return lerobot.materialize(view,root/label,task='pick red cube')
    rows={'root':root,'original_native':original,'hardlink_native':hardlink,'copy_native':copied,
        'independent_native':independent,'train':export('train',original),
        'hardlink':export('hardlink',hardlink),'copy':export('copy',copied),
        'trim':export('trim',hardlink,window=(1,3)),
        'repeat_export':export('repeat-export',original),
        'independent':export('independent-export',independent),
        'new_episode':export('new-episode',original,episode='ep1')}
    rows['official_rematerialize']=lerobot.materialize(rows['hardlink'],root/'official-again')
    yield rows
    assert original_files=={path:file_sha256(path)for path in original.root.rglob('*')if path.is_file()}

def _origin(path):
    row=native.load_catalog(path).episodes[0].metadata['official_episode_metadata']
    return {name:row.get('workbench/source_'+name)for name in
        ('episode_uid','dataset_id','original_episode_id','start','stop')}

def _evaluate(monkeypatch,tmp_path,training,validation,*,external=False,checkpoint=None):
    from lerobot.datasets.utils import dataset_to_policy_features
    training=native.load_catalog(training);dataset=native.load_catalog(validation)
    features=dataset_to_policy_features(native.read_json(dataset.root/'meta/info.json')['features'])
    config=SimpleNamespace(input_features={'observation.state':features['observation.state']},
        output_features={'action':features['action']})
    policy=SimpleNamespace(config=config,reset=lambda:None)
    record={'dataset_path':str(training.root),'dataset_identity':vars(training.identity), 'dataset_history_complete':not external,
        'control_contract':lerobot.control_contract(training),'step':1,'external_official':external}
    if checkpoint is not None:
        from robot_learning_workbench.learning.policy import checkpoint_record
        record=checkpoint_record(checkpoint)
    monkeypatch.setattr(validate,'load_policy',lambda *args,**kwargs:(policy,None,None,record))
    import robot_learning_workbench.recipe as recipe
    from robot_learning_workbench.data.lineage import episode_keys
    if not external and checkpoint is None:
        record['episode_keys'] = sorted(episode_keys(training)[0])
    calls=[]
    def inference(policy,pre,post,batch,**kwargs):
        calls.append(int(batch['episode_index'][0]));return np.zeros(tuple(batch['action'].shape))
    monkeypatch.setattr(validate,'infer',inference);monkeypatch.setattr(validate,'predict',inference)
    plan=SimpleNamespace(catalogs={'dataset':dataset},input_documents={},resolved_inputs={'dataset':{'path':str(dataset.root)},
        'policy':{'path':'inference-is-replaced'}},output_path=tmp_path/'validation',
        effective_settings={'execution':{'max_batches':1,'batch_size':1}})
    return plan,calls

def test_archived_selection_keeps_training_ancestry_in_validation(tmp_path, monkeypatch, lineage_data):
    selected = curation.save_curation(tmp_path/'selection.json', lineage_data['original_native'], order=['ep0'])
    archive = curation.export_native(selected, tmp_path/'archive')
    validation = lerobot.materialize(archive, tmp_path/'validation-input', task='pick red cube')
    plan, calls = _evaluate(monkeypatch, tmp_path, lineage_data['train'], validation)
    with pytest.raises(native.DataError) as error:
        validate.evaluate(plan, events=lambda _:None, commands=lambda:())
    assert error.value.code == 'DATA_LEAKAGE' and not calls


@pytest.mark.parametrize('first_step', ['resume', 'replay'])
def test_replayed_source_keeps_training_ancestry_in_validation(tmp_path, monkeypatch, first_step):
    import mujoco
    from robot_learning_workbench.engines.mujoco import source

    cfg = labelled_execution('pick red cube')
    cfg['recording']['resolution'] = [640, 480]
    original = _write_native(tmp_path/'original', cfg)
    train = lerobot.materialize(original, tmp_path/'train')
    model = mujoco.MjModel.from_xml_string('<mujoco/>')
    monkeypatch.setattr(source, 'resolved_model_config', lambda *_:{})
    monkeypatch.setattr(source, 'build_model', lambda *_:(model, None))
    monkeypatch.setattr(source, 'execution_contract', lambda *_:dict(cfg))
    monkeypatch.setattr(source, 'restore_episode', lambda *_:None)
    monkeypatch.setattr(source, 'recorded_initial', lambda _:None)

    def collect(*args, frames, read_target, **kwargs):
        replay = episode(frames)
        for target in replay.data['joint_targets']:
            target[:] = target.new_tensor(read_target())
        return replay, {}, None, 'completed'

    monkeypatch.setattr(source, 'collect_episode', collect)
    def replay(previous, destination, environments):
        plan = SimpleNamespace(stage='source', scene=None, object_order=(), output_path=destination,
            resolved_inputs={'source_dataset':{'path':str(previous)}},
            effective_settings={'execution':{'num_episodes':2, 'num_envs':environments}})
        result = source.run_recorded(plan, events=lambda _:None, commands=lambda:())
        assert result.status == 'completed' and result.completed_episodes == 2

    intermediate = tmp_path/'intermediate'
    if first_step == 'resume':
        with native.resume_to(original.root, intermediate, cfg):
            pass
    else:
        replay(original.root, intermediate, 1)
    replay(intermediate, tmp_path/'replayed', 2)
    validation = lerobot.materialize(tmp_path/'replayed', tmp_path/'validation-input')
    plan, calls = _evaluate(monkeypatch, tmp_path, train, validation)
    with pytest.raises(native.DataError) as error:
        validate.evaluate(plan, events=lambda _:None, commands=lambda:())
    assert error.value.code == 'DATA_LEAKAGE' and not calls


@pytest.mark.parametrize('evidence',[
    {'source_lineage':[{'dataset_id':'source-run','episode_id':'original-demo'}]},
    {'source_session_id':'source-session'},
])
def test_distinct_datagen_episodes_with_shared_ancestry_are_blocked(tmp_path,monkeypatch,lineage_data,evidence):
    execution=copy.deepcopy(lineage_data['original_native'].execution)
    execution['stage']='datagen'
    left=_write_native(tmp_path/'generated-a',execution,metadata=evidence)
    right=_write_native(tmp_path/'generated-b',execution,metadata=evidence)
    training=lerobot.materialize(left,tmp_path/'train-derived',task='pick red cube')
    validation=lerobot.materialize(right,tmp_path/'val-derived',task='pick red cube')
    assert _origin(training)['episode_uid']!=_origin(validation)['episode_uid']
    plan,calls=_evaluate(monkeypatch,tmp_path,training,validation)
    with pytest.raises(native.DataError) as error:
        validate.evaluate(plan,events=lambda _:None,commands=lambda:())
    assert error.value.code=='DATA_LEAKAGE'
    assert calls==[]

@pytest.mark.parametrize('variant',['hardlink','copy','trim','repeat_export','official_rematerialize'])
def test_inherited_or_reexported_episode_is_rejected_before_inference(tmp_path,monkeypatch,lineage_data,variant):
    training=_origin(lineage_data['train']);validation=_origin(lineage_data[variant])
    assert training['original_episode_id']==validation['original_episode_id']=='ep0'
    original=lineage_data['original_native'].episodes[0]
    resumed=lineage_data['hardlink_native'if variant!='copy'else'copy_native'].episodes[0]
    if variant in('hardlink','trim','official_rematerialize'):
        assert training['episode_uid']==validation['episode_uid']
        assert(original.file.stat().st_dev,original.file.stat().st_ino)==(resumed.file.stat().st_dev,resumed.file.stat().st_ino)
    if variant=='copy':
        assert original.file.stat().st_ino!=resumed.file.stat().st_ino
        assert training['episode_uid']==validation['episode_uid']
        np.testing.assert_array_equal(native.read_array(original,'joint_targets'),native.read_array(resumed,'joint_targets'))
    if variant=='trim':assert(validation['start'],validation['stop'])==(1,3)
    plan,calls=_evaluate(monkeypatch,tmp_path,lineage_data['train'],lineage_data[variant])
    with pytest.raises(native.DataError)as error:validate.evaluate(plan,events=lambda _:None,commands=lambda:())
    assert error.value.code=='DATA_LEAKAGE'
    assert not calls and not plan.output_path.exists()

@pytest.mark.parametrize('variant',['independent','new_episode'])
def test_proven_independent_episodes_allow_validation_even_with_equal_names_or_arrays(tmp_path,monkeypatch,lineage_data,variant):
    before=_origin(lineage_data['train']);after=_origin(lineage_data[variant])
    assert before['episode_uid']!=after['episode_uid']
    if variant=='independent':
        assert before['original_episode_id']==after['original_episode_id']=='ep0'
        # Payload equality is not lineage: independently recorded fixtures may
        # contain the same numbers and Episode ID without sharing an origin.
        np.testing.assert_array_equal(native.read_array(lineage_data['original_native'].episodes[0],'joint_targets'),
            native.read_array(lineage_data['independent_native'].episodes[0],'joint_targets'))
    plan,calls=_evaluate(monkeypatch,tmp_path,lineage_data['train'],lineage_data[variant])
    result=validate.evaluate(plan,events=lambda _:None,commands=lambda:())
    assert result.status=='completed'and calls==[0]
    report=native.read_json(plan.output_path/'validation.json')
    assert report['lineage_status']=='verified'and report['train_val_episode_overlap']==0
    assert report['contract_source'] == 'checkpoint'
    assert str(lineage_data['train']) not in json.dumps(report)
    assert report['robot_control_approved']is False

@pytest.mark.parametrize('external',[False,True])
def test_incomplete_legacy_origin_is_never_certified_independent(tmp_path,monkeypatch,lineage_data,external):
    import pyarrow.parquet as pq
    copied=tmp_path/'legacy';shutil.copytree(lineage_data['independent'],copied)
    for path in(copied/'meta/episodes').glob('*/*.parquet'):
        table=pq.read_table(path)
        table=table.drop([key for key in ('workbench/source_episode_uid','workbench/source_dataset_id')if key in table.column_names])
        pq.write_table(table,path)
    plan,calls=_evaluate(monkeypatch,tmp_path,lineage_data['train'],copied,external=external)
    validate.evaluate(plan,events=lambda _:None,commands=lambda:())
    report = native.read_json(plan.output_path/'validation.json')
    assert report['lineage_status'] != 'verified' and report['reference_only']


def test_copy_with_same_saved_lineage_is_still_the_original_episode(tmp_path,monkeypatch,lineage_data):
    copied=tmp_path/'copied-native';shutil.copytree(lineage_data['original_native'].root,copied)
    catalog=native.load_catalog(copied)
    original=lineage_data['original_native'].episodes[0]
    assert catalog.identity==lineage_data['original_native'].identity
    assert catalog.episodes[0].file.stat().st_ino!=original.file.stat().st_ino
    view=curation.save_curation(tmp_path/'selection.json',catalog,order=['ep0'])
    exported=lerobot.materialize(view,tmp_path/'copied-export',task='pick red cube')
    assert _origin(exported)['episode_uid']==_origin(lineage_data['train'])['episode_uid']
    plan,calls=_evaluate(monkeypatch,tmp_path,lineage_data['train'],exported)
    with pytest.raises(native.DataError,match='overlap'):validate.evaluate(plan,events=lambda _:None,commands=lambda:())
    assert not calls and not plan.output_path.exists()

def test_mixed_validation_is_rejected_before_even_the_first_independent_batch(tmp_path,monkeypatch,lineage_data):
    view=curation.save_curation(tmp_path/'mixed.json',lineage_data['hardlink_native'],order=['ep1','ep0'])
    exported=lerobot.materialize(view,tmp_path/'mixed-export',task='pick red cube')
    assert len(native.load_catalog(exported).episodes)==2
    plan,calls=_evaluate(monkeypatch,tmp_path,lineage_data['train'],exported)
    with pytest.raises(native.DataError,match='overlap'):validate.evaluate(plan,events=lambda _:None,commands=lambda:())
    assert not calls and not plan.output_path.exists()

def test_new_episode_after_resume_is_independent_in_canonical_run_selections(tmp_path,monkeypatch,lineage_data):
    import torch
    original=lineage_data['original_native'];execution=copy.deepcopy(original.execution)
    execution['episodes']=3
    with native.resume_to(original.root,tmp_path/'canonical-resume',execution)as owner:
        segment=owner.segment('new-after-resume');claim=owner.claim_attempt(segment)
        episode=native.native_api()[0]();q=torch.zeros((3,6),dtype=torch.float64)
        episode.data={'actions':torch.zeros((3,7),dtype=torch.float64),'joint_targets':q+.5,
            'obs':{'policy':{'joint_pos':q},'timestamp':torch.arange(3,dtype=torch.float64).reshape(-1,1)/30}}
        episode.success=True
        segment.write_episode(episode, episode_id='new-ep', media={'side': _three_frame_video(tmp_path)})
        segment.record_attempt(claim,status='success',episode_id='new-ep');segment.commit()
    canonical=native.load_catalog(owner.root)
    assert len(canonical.episodes)==3
    exports=[]
    for name,identifier in [('train','ep0'),('val','new-ep')]:
        view=curation.save_curation(tmp_path/(name+'.json'),canonical,order=[identifier])
        exports.append(lerobot.materialize(view,tmp_path/(name+'-export'),task='pick red cube'))
    assert _origin(exports[0])['dataset_id'] != _origin(exports[1])['dataset_id']
    plan,calls=_evaluate(monkeypatch,tmp_path,*exports)
    assert validate.evaluate(plan,events=lambda _:None,commands=lambda:()).status=='completed'
    assert calls==[0]and native.read_json(plan.output_path/'validation.json')['lineage_status']=='verified'

@pytest.mark.parametrize('variant',['hardlink','independent'])
def test_official_sealed_training_record_feeds_real_validation_recipe(tmp_path,monkeypatch,lineage_data,variant):
    import yaml
    import robot_learning_workbench.recipe as recipe
    from checkpoint_fixture import _ui_config
    from checkpoint_fixture import _official_validate
    from checkpoint_fixture import _tiny_checkpoint
    from robot_learning_workbench.learning.policy import seal_checkpoint
    requested=_ui_config(lineage_data['train'],tmp_path/'training-output')
    resolved=_official_validate(requested,tmp_path/'request/train_config.json',monkeypatch)
    checkpoint=_tiny_checkpoint(tmp_path/'checkpoint/000001',resolved)
    seal_checkpoint(checkpoint,dataset=lineage_data['train'],config=requested)
    _,calls=_evaluate(monkeypatch,tmp_path,lineage_data['train'],lineage_data[variant],checkpoint=checkpoint)
    path=tmp_path/'validation.yaml'
    path.write_text(yaml.safe_dump({'schema_version':1,'stage':'offline_validation',
        'inputs':{'dataset':str(lineage_data[variant]),'policy':str(checkpoint)},
        'execution':{'batch_size':1,'max_batches':1},'output':{'directory':str(tmp_path/'validation')}}))
    plan=recipe.prepare_recipe(recipe.read_recipe(path))
    if variant=='hardlink':
        with pytest.raises(native.DataError)as error:validate.evaluate(plan,events=lambda _:None,commands=lambda:())
        assert error.value.code=='DATA_LEAKAGE'and not calls and not plan.output_path.exists()
    else:
        assert validate.evaluate(plan,events=lambda _:None,commands=lambda:()).status=='completed'
        assert calls==[0]and native.read_json(plan.output_path/'validation.json')['lineage_status']=='verified'

# Names used by fixtures imported from the original sections.
_millisecond_video = lerobot_dataset__millisecond_video
source = lerobot_dataset_source


def test_mix_plans_original_episodes_and_keeps_contiguous_segments():
    from robot_learning_workbench.data.lerobot import plan_mix

    spec = dict(schema_version=1, kind='lerobot_mix', seed=42,
                sampling={'unit': 'source_episode', 'total': 3},
                sources=[{'id': 'base', 'dataset': 'b', 'weight': 2},
                         {'id': 'target', 'dataset': 't', 'weight': 1}],
                cameras=['side'], quality={'exclude_saturated_frames': True},
                output={'directory': 'mix'})
    candidates = {
        name: [dict(uid=f'{name}-{i}', selection_id=str(i), start=2, stop=7,
                    saturated=[False, True, True, False, False]) for i in range(4)]
        for name in ('base', 'target')
    }
    planned = plan_mix(spec, candidates)
    assert planned['counts'] == {'base': 2, 'target': 1}
    assert planned['published_episodes'] == 6
    assert all(row['ranges'] == [[2, 3], [5, 7]] for row in planned['selected'])
    assert planned == plan_mix(spec, {key: list(reversed(rows)) for key, rows in candidates.items()})
    with pytest.raises(n.DataError, match=r'base: .*2.*1'):
        plan_mix(spec, dict(candidates, base=candidates['base'][:1]))







def test_mix_preview_pins_selected_data_and_destination(tmp_path):
    spec = _mix_fixture(tmp_path)
    preview = l.materialize_mix(spec, dry_run=True)
    assert preview['selected'] == l.materialize_mix(spec, dry_run=True)['selected']
    assert preview['requested_episodes'] == 1 and preview['cameras'] == ['side']
    assert preview['published_frames'] == 3 and preview['published_episodes'] == 1
    assert preview['disk']['copy_bytes'] == 0 and preview['source_identities']['base']['dataset_id']
    with pytest.raises(n.DataError, match='미리보기'):
        l.materialize_mix(spec, output=tmp_path / 'other', expected_plan=preview)
    with pytest.raises(n.DataError, match='미리보기'):
        l.materialize_mix(spec, expected_plan=dict(preview, selected=[]))
    original = tmp_path / 'native'
    original.rename(tmp_path / 'old')
    shutil.copytree(tmp_path / 'old', original)
    n.atomic_json(original/'run.json', dict(n.read_json(original/'run.json'), dataset_id='replacement'))
    with pytest.raises(n.DataError, match='미리보기'):
        l.materialize_mix(spec, expected_plan=preview)
    assert not (tmp_path / 'mixed').exists()
    assert not (tmp_path / 'mixed.staging').exists()


@pytest.mark.parametrize('curated', [False, True])
@pytest.mark.parametrize('change', ['none', 'before', 'during'])
def test_mix_pins_multitask_mapping_from_selected_official_origin(tmp_path, curated, change):
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    spec = _mix_fixture(tmp_path)
    source = spec['sources'][0]
    root = l.materialize(source['dataset'], tmp_path/'official')
    tasks_path = root/'meta/tasks.parquet'
    tasks = pd.DataFrame({'task_index': [0, 1]}, index=['pick', 'place'])
    tasks.to_parquet(tasks_path)
    info_path = root/'meta/info.json'
    n.atomic_json(info_path, dict(n.read_json(info_path), total_tasks=2))
    for directory, key, values in [('data', 'task_index', [0, 1, 0]),
                                   ('meta/episodes', 'tasks', [['pick', 'place']])]:
        path, = (root/directory).rglob('*.parquet')
        table = pq.read_table(path)
        field = table.schema.field(key)
        pq.write_table(table.set_column(table.schema.get_field_index(key), field,
                                        pa.array(values, type=field.type)), path)
    identity = n.load_catalog(root).identity
    view = curation.save_curation(tmp_path/'view.json', root, frame_ranges={'demo': (1, 3)}) if curated else None
    source['dataset'] = str(view.root if curated else root)
    preview = l.materialize_mix(spec, dry_run=True)
    if change == 'none':
        output = l.materialize_mix(spec, expected_plan=preview)
        dataset = LeRobotDataset('workbench/native', root=output, video_backend='pyav')
        expected = ['place', 'pick'] if curated else ['pick', 'place', 'pick']
        assert [dataset[i]['task'] for i in range(len(dataset))] == expected
        return

    staging = tmp_path/'mixed.staging'
    changed = False

    def swap_tasks():
        nonlocal changed
        if not changed and (change == 'before' or staging.exists()):
            tasks.index = ['place', 'pick']
            tasks.to_parquet(tasks_path)
            changed = True

    swap_tasks()
    with pytest.raises(n.DataError) as exc:
        l.materialize_mix(spec, expected_plan=preview, checkpoint=swap_tasks)
    assert changed and exc.value.code == 'INPUT_CHANGED'
    assert n.load_catalog(root).identity == identity
    assert not (tmp_path/'mixed').exists() and not staging.exists()


def test_mix_cancel_during_write_and_retry_exact_preview(tmp_path):
    spec = _mix_fixture(tmp_path)
    preview = l.materialize_mix(spec, dry_run=True)
    staging = tmp_path / 'mixed.staging'
    def cancel():
        if staging.exists():
            raise RuntimeError('operator cancelled')
    with pytest.raises(RuntimeError, match='operator cancelled'):
        l.materialize_mix(spec, expected_plan=preview, checkpoint=cancel)
    assert not (tmp_path / 'mixed').exists() and not staging.exists()
    published = l.materialize_mix(spec, expected_plan=json.loads(json.dumps(preview)))
    actual = n.load_catalog(published)
    assert actual.metadata['mix']['plan'] == {k: v for k, v in preview.items() if k not in ('output','disk')}
    with pytest.raises(n.DataError, match='이미 있는 이름'):
        l.materialize_mix(spec, dry_run=True)
    with pytest.raises(n.DataError) as conflict:
        l.materialize_mix(spec, expected_plan=preview)
    assert conflict.value.code == 'OUTPUT_EXISTS'
    assert n.load_catalog(published).identity == actual.identity


def test_mix_rechecks_feedback_labels_during_write(tmp_path):
    from robot_learning_workbench.data.real_evaluation import save_manual_label
    from checkpoint_fixture import _evaluation_run

    evaluation = _evaluation_run(tmp_path / 'eval', real=True)
    spec = dict(_mix_fixture(tmp_path), feedback_evaluations=[str(evaluation)])
    preview = l.materialize_mix(spec, dry_run=True)
    staging = tmp_path / 'mixed.staging'
    updated = False

    def change_label():
        nonlocal updated
        if staging.exists() and not updated:
            save_manual_label(evaluation, 'e0', outcome='other', expected_version=1)
            updated = True

    with pytest.raises(n.DataError, match='미리보기'):
        l.materialize_mix(spec, expected_plan=preview, checkpoint=change_label)
    assert updated and not staging.exists() and not (tmp_path / 'mixed').exists()
    with pytest.raises(n.DataError, match='미리보기'):
        l.materialize_mix(spec, expected_plan=preview)


def test_mix_zero_allocation_does_not_inherit_unselected_feedback(tmp_path):
    from checkpoint_fixture import _evaluation_run

    specs = []
    for name in ('unused', 'selected'):
        (tmp_path / name).mkdir()
        specs.append(_mix_fixture(tmp_path / name))
    specs[0]['feedback_evaluations'] = [str(_evaluation_run(tmp_path / 'evaluation', outcomes=('failure',)))]
    unused, selected = (l.materialize_mix(spec) for spec in specs)
    spec = dict(specs[1], sampling={'unit': 'source_episode', 'total': 1},
                output={'directory': str(tmp_path / 'combined')},
                sources=[dict(id='unused', dataset=str(unused), weight=1),
                         dict(id='selected', dataset=str(selected), weight=2)])
    preview = l.materialize_mix(spec, dry_run=True)
    assert preview['counts'] == {'unused': 0, 'selected': 1}
    unused.rename(tmp_path/'removed-unused')
    assert l.materialize_mix(spec, dry_run=True)['selected'] == preview['selected']
    assert preview['feedback_evaluations'] == []
    result = n.load_catalog(l.materialize_mix(spec, expected_plan=preview))
    assert result.metadata['mix']['plan']['feedback_evaluations'] == []
    assert result.metadata['source_identity']['dataset_id'] == n.load_catalog(selected).identity.dataset_id
    assert len(result.metadata['source_locations']) == 1


@pytest.mark.parametrize('chained', [False, True])
def test_targeted_draft_to_mixed_checkpoint_flags_only_feedback_evaluation(tmp_path, monkeypatch, chained):
    """Use the production preparation, publication, sealing and comparison APIs, no simulator or trainer."""
    from types import SimpleNamespace
    from checkpoint_fixture import target_batch, target_evaluation
    from checkpoint_fixture import _official_validate, _plan, _tiny_checkpoint, _ui_config
    from robot_learning_workbench.cli import prepare
    from robot_learning_workbench.data.placement_coverage import read_eval_starts, save_target_drafts
    from robot_learning_workbench.engines.common import generation_execution
    from robot_learning_workbench.learning.experiment import (
        compare_experiments, read_experiment_run, write_experiment_manifest,
    )
    from robot_learning_workbench.learning.policy import seal_checkpoint
    from robot_learning_workbench.learning.train import training_preflight

    args = target_batch(tmp_path, positions=(0., -.09)) if chained else target_batch(tmp_path)
    if chained:
        args['regions'] = [dict(cell=[1, 1], radius_m=.02)]
    originals = [args['source']]
    identities = [args['expected_identity']]
    protocol = n.load_catalog(args['source']).execution
    control = target_evaluation(tmp_path/'independent', protocol, (-.09, .09), successes=(0,))
    # A saved draft that never supplied training rows must not contaminate the control.
    starts = read_eval_starts(control, args['scene'], object_id='cube_red', frame='workspace')
    unused = dict(args, source=control, destination=tmp_path/'unused.yaml',
                  expected_identity=starts['dataset_identity'], expected_starts=starts['rows'],
                  regions=[dict(cell=[1, 1], radius_m=.02)])
    unused_plan = save_target_drafts(**unused, preview=True)
    unused_row, = save_target_drafts(**unused, expected_plan=unused_plan)['regions']
    assert unused_row['saved'] and not Path(unused_row['output']).exists()
    preview = save_target_drafts(**args, preview=True)
    region = save_target_drafts(**args, expected_plan=preview)['regions'][0]
    assert region['saved'] and not Path(region['output']).exists()
    if chained:
        second = target_evaluation(tmp_path/'B', protocol, (.015, -.09))
        starts = read_eval_starts(second, args['scene'], object_id='cube_red', frame='workspace')
        args.update(source=second, expected_identity=starts['dataset_identity'], template=region['path'],
                    expected_starts=starts['rows'], destination=tmp_path/'second.yaml',
                    bins=4, regions=[dict(cell=[2, 2], radius_m=.04)])
        preview = save_target_drafts(**args, preview=True)
        region, = save_target_drafts(**args, expected_plan=preview)['regions']
        assert region['saved'] and region['bounds_m'] == [[-.02, -.02], [.02, .02]]
        originals.append(second)
        identities.append(starts['dataset_identity'])
    plan = prepare(region['path'], stage='datagen', task_modules=args['task_modules'])
    annotation = n.load_catalog(plan.resolved_inputs['dataset']['path'])
    base = labelled_execution('pick red')
    base['scene_identity'] = n.plain(plan.scene_identity)
    for key in ('robot_model','execution_basis'):
        base[key] = annotation.execution[key]
    pool = SimpleNamespace(episode_ids=['demo'], env_cfg=SimpleNamespace(subtask_configs={}))
    config = generation_execution(plan, base, annotation, pool, SimpleNamespace(identity=base['ik']),
                                  n.collection_settings(plan.effective_settings['execution'], plan.output_path,
                                                        stage='datagen'))
    assert config['target_feedback']['evaluations'] == identities
    assert config['target_feedback']['bounds_m'] == region['bounds_m']
    assert config['target_feedback']['seed'] == 17
    video = tmp_path / 'camera.mp4'
    writer = AsyncVideoWriter(video, width=64, height=48)
    for value in (30, 70, 120):
        writer.write(np.full((48, 64, 3), value, np.uint8))
    writer.close()
    with NativeRun(plan.output_path, config) as run:
        segment = run.segment('result')
        segment.write_episode(episode(), episode_id='generated', media={'side': video})
        segment.commit()
    curated = curation.save_curation(tmp_path/'picked.json', run.root)
    converted = l.materialize(curated, tmp_path/'converted')
    spec = dict(schema_version=1, kind='lerobot_mix', seed=5, sampling={'unit': 'source_episode'},
                sources=[dict(id='target', dataset=str(converted), count=1)],
                cameras=['side'], output={'directory': str(tmp_path / 'mixed')})
    intended = l.materialize_mix(spec, dry_run=True)
    expected = sorted(identities, key=lambda item: item['dataset_id'])
    assert intended['feedback_evaluations'] == expected
    recorded = intended['target_sources'][run.record['dataset_id']]
    if chained:
        assert recorded['regions'] == [
            dict(evaluation_ids=[identity['dataset_id']], cell=[i, i], frame='workspace',
                 object_id='cube_red', label_version=0)
            for i, identity in enumerate(identities, 1)]
    else:
        assert recorded['cell'] == [0, 0]
    result = l.materialize_mix(spec, expected_plan=intended)
    requested = _ui_config(result, tmp_path/'train')
    request = _plan(tmp_path, requested)
    assert training_preflight(request)['status'] in ('pass', 'warning')
    resolved = _official_validate(requested, tmp_path/'parsed.json', monkeypatch)
    checkpoint = _tiny_checkpoint(tmp_path/'train/checkpoints/000001', resolved)
    seal = seal_checkpoint(checkpoint, dataset=result, config=requested)
    assert seal['training_lineage']['feedback_evaluations'] == expected

    settings = dict(protocol, policy_identity=seal['checkpoint_id'], policy_training_dataset=seal['dataset_identity'])
    following = target_evaluation(tmp_path/'successor', settings, (-.09, .09), successes=(0, 1))
    for folder in [*originals, control, following]:
        successor = folder == following
        manifest = SimpleNamespace(stage='simulation_evaluation', engine='mujoco', output_path=folder,
            resolved_inputs={'policy': {'path': str(checkpoint)}} if successor else {}, input_documents={},
            scene_identity=protocol['scene_identity'], function_bindings=protocol['source_functions'],
            effective_settings={'execution': dict(timeout_s=10, task_instruction='pick red', seed=protocol['seed'])})
        write_experiment_manifest(manifest, policy_record=seal if successor else None)
    independent, child = map(read_experiment_run, (control, following))
    def pair(a, b):
        return compare_experiments([a, b], baseline=a['path'])['comparisons'][0]
    assert pair(independent, child)['success_rate_delta_pp'] == 50
    for original in originals:
        parent = read_experiment_run(original)
        for blocked in (pair(parent, child), pair(child, parent)):
            assert blocked['success_rate_delta_pp'] is None
            assert blocked['incomparable_conditions'] == ['feedback_retest']


def test_targeted_feedback_follows_generated_origin_after_merge_and_selection(tmp_path):
    from checkpoint_fixture import _evaluation_run, _resume_evaluation
    from robot_learning_workbench.learning.experiment import training_lineage

    original = _evaluation_run(tmp_path/'A', outcomes=('failure',))
    resumed = _resume_evaluation(original, tmp_path/'A1')
    ancestry = n.evaluation_sources(n.load_catalog(resumed))
    target = dict(evaluations=ancestry, partial=False, label_version=0, object_id='cube_red',
                  frame='workspace', cell=[1,1], seed=17, bounds_m=[[0,0],[.1,.1]])
    inputs = []
    for name, feedback in [('original', None), ('augmented', target)]:
        (tmp_path / name).mkdir()
        spec = _mix_fixture(tmp_path/name, target_feedback=feedback)
        inputs.append(spec['sources'][0]['dataset'])
    merged = n.load_catalog(l.merge(inputs, tmp_path/'combined'))
    assert len(training_lineage(merged)['feedback_evaluations']) == 2
    for index, label in enumerate(('clean', 'target')):
        view = curation.save_curation(tmp_path/f'{label}.json', merged, order=[merged.episodes[index].episode_id])
        exported = n.load_catalog(l.materialize(view, tmp_path/label))
        expected = sorted(ancestry, key=lambda item: item['dataset_id']) if index else []
        assert training_lineage(exported)['feedback_evaluations'] == expected
    spec = dict(schema_version=1, kind='lerobot_mix', seed=5, sampling={'unit': 'source_episode', 'total': 1},
                sources=[dict(id='clean', dataset=str(inputs[0]), weight=3),
                         dict(id='target', dataset=str(inputs[1]), weight=1)],
                cameras=['side'], output={'directory': str(tmp_path / 'zero-target')})
    preview = l.materialize_mix(spec, dry_run=True)
    assert preview['counts'] == {'clean': 1, 'target': 0} and preview['feedback_evaluations'] == []
    output = l.materialize_mix(spec, expected_plan=preview)
    assert training_lineage(n.load_catalog(output))['feedback_evaluations'] == []


def test_mix_projects_requested_cameras_without_relaxing_merge_or_calibration(tmp_path):
    video = tmp_path / 'camera.mp4'
    writer = AsyncVideoWriter(video, width=64, height=48)
    for value in (20, 55, 90, 125):
        writer.write(np.full((48, 64, 3), value, np.uint8))
    writer.close()

    corrections = {'paired': dict(enabled=True, source='device', profile_name='P2', sha256='a' * 64),
                   'single': dict(enabled=False, reason='disabled')}

    def source(name, cameras, *, changed_calibration=False):
        settings = labelled_execution(TASK)
        if changed_calibration:
            settings['execution_basis']['correction'] = {'offset_rad': [.1] * 5}
        with NativeRun(tmp_path / name, settings) as run:
            segment = run.segment('one')
            segment.write_episode(episode(4), episode_id='demo', media={key: video for key in cameras},
                                  metadata={'joint_correction': corrections.get(name)})
            segment.commit()
        return dict(id=name, dataset=str(run.root), count=1)

    paired = source('paired', ['side', 'wrist'])
    single = source('single', ['side'])
    spec = dict(schema_version=1, kind='lerobot_mix', seed=42, sampling={'unit': 'source_episode'},
                sources=[paired, single], cameras=['side'], output={'directory': str(tmp_path / 'mix')})
    assert l.materialize_mix(spec, dry_run=True)['published_frames'] == 8
    mixed = n.load_catalog(l.materialize_mix(spec))
    assert len(mixed.episodes) == 2
    assert all(set(ep.media) == {'side'} for ep in mixed.episodes)
    trace = [ep.metadata['joint_correction'] for ep in mixed.episodes]
    assert sorted(trace, key=lambda row: row['enabled']) == [corrections['single'], corrections['paired']]
    curated = c.save_curation(tmp_path / 'curated.json', mixed)
    rematerialized = n.load_catalog(l.materialize(curated, tmp_path / 'published'))
    assert [ep.metadata['joint_correction'] for ep in rematerialized.episodes] == trace
    assert l.control_contract(mixed) == l.control_contract(single['dataset'])
    assert set(l.control_contract(paired['dataset'])['cameras']) == {'side', 'wrist'}

    with pytest.raises(n.DataError, match='control_contract'):
        l.merge([paired['dataset'], single['dataset']], tmp_path / 'merge')
    spec['output']['directory'] = str(tmp_path / 'another')
    with pytest.raises(n.DataError, match='Requested camera subset'):
        l.materialize_mix({**spec, 'cameras': ['side', 'wrist']}, dry_run=True)
    other = source('different', ['side'], changed_calibration=True)
    with pytest.raises(n.DataError, match='control_contract'):
        l.materialize_mix({**spec, 'sources': [paired, other]}, dry_run=True)


def test_mix_preserves_resumed_feedback_on_both_sides_of_comparison(tmp_path):
    from robot_learning_workbench.learning.experiment import (
        compare_experiments, read_experiment_run, training_lineage,
    )
    from checkpoint_fixture import _evaluation_run, _resume_evaluation

    original = _evaluation_run(tmp_path / 'A', outcomes=('failure',))
    resumed = _resume_evaluation(original, tmp_path / 'A1')
    video = tmp_path / 'side.mp4'
    writer = AsyncVideoWriter(video, width=64, height=48)
    for value in (20, 55, 90):
        writer.write(np.full((48, 64, 3), value, np.uint8))
    writer.close()
    with NativeRun(tmp_path / 'source', labelled_execution('pick red')) as run:
        segment = run.segment('one')
        segment.write_episode(episode(), episode_id='demo', media={'side': video})
        segment.commit()
    spec = dict(schema_version=1, kind='lerobot_mix', seed=42, sampling={'unit': 'source_episode'},
                sources=[dict(id='source', dataset=str(run.root), count=1)], cameras=['side'],
                feedback_evaluations=[str(resumed), str(resumed)], output={'directory': str(tmp_path / 'mix')})
    with pytest.raises(native.DataError, match='Evaluation recordings'):
        lerobot.materialize_mix({**spec, 'sources': [dict(id='eval', dataset=str(resumed), count=1)]}, dry_run=True)
    plan = lerobot.materialize_mix(spec, dry_run=True)
    published = native.load_catalog(lerobot.materialize_mix(spec))
    lineage = training_lineage(published)
    assert plan['feedback_evaluations'] == published.metadata['mix']['plan']['feedback_evaluations']
    assert plan['feedback_evaluations'] == lineage['feedback_evaluations']

    # D's synthetic model inherited the mix. A1 is intentionally absent from the comparison.
    candidate = _evaluation_run(tmp_path / 'D', outcomes=('success', 'success'), policy_sha='3' * 64)
    path = candidate / 'experiment_manifest.json'
    manifest = native.read_json(path)
    manifest['dataset_mix'] = {'feedback_evaluations': lineage['feedback_evaluations']}
    path.write_text(json.dumps(manifest))
    rows = [read_experiment_run(root) for root in (original, candidate)]
    assert [row['outcomes']['success_rate'] for row in rows] == [0., 1.]
    pairs = [compare_experiments(rows, baseline=baseline['path'])['comparisons'][0] for baseline in rows]
    assert [pair['success_rate_delta_pp'] for pair in pairs] == [None, None]
    assert all(not pair['outcome_comparable'] and pair['incomparable_conditions'] == ['feedback_retest']
               for pair in pairs)
    assert lineage['feedback_evaluations'] == sorted(
        [vars(native.load_catalog(root).identity) for root in (original, resumed)], key=lambda item: item['dataset_id'])
    assert lineage['feedback_history_status'] == 'recorded'

    damaged = _resume_evaluation(resumed, tmp_path / 'damaged')
    record = native.read_json(damaged / 'run.json')
    record.pop('evaluation_ancestry')
    native.atomic_json(damaged / 'run.json', record)
    partial = dict(spec, feedback_evaluations=[str(damaged)], output={'directory': str(tmp_path / 'partial')})
    for dry_run in (True, False):
        with pytest.raises(native.DataError, match='evaluation_ancestry'):
            lerobot.materialize_mix(partial, dry_run=dry_run)
    assert not (tmp_path/'partial').exists()


def test_mix_materializes_side_video_with_aligned_saturation_fragments(tmp_path):
    import torch

    execution = labelled_execution('Place in cup')
    video = tmp_path / 'camera.mp4'
    writer = AsyncVideoWriter(video, width=64, height=48)
    for value in (20, 55, 90, 125, 160):
        writer.write(np.full((48, 64, 3), value, np.uint8))
    writer.close()
    with NativeRun(tmp_path / 'native', execution) as run:
        segment = run.segment('one')
        data = episode(5)
        data.data['commands'] = {'saturation_mask': torch.tensor([[False]*6, [False]*6,
                                                                  [True]*6, [False]*6, [False]*6])}
        segment.write_episode(data, episode_id='e0', media={'side': video, 'wrist': video},
                              metadata={'source_lineage': {'dataset_id': 'original', 'episode_id': 'source-0'}})
        segment.commit()
    before = {p: file_sha256(p) for p in run.root.rglob('*') if p.is_file()}
    spec = dict(schema_version=1, kind='lerobot_mix', seed=42, sampling={'unit': 'source_episode'},
                sources=[{'id': 'base', 'dataset': str(run.root), 'count': 1}],
                cameras=['side'], quality={'exclude_saturated_frames': True},
                output={'directory': str(tmp_path / 'mixed')})
    plan = l.materialize_mix(spec, dry_run=True)
    assert plan['selected'][0]['ranges'] == [[0, 2], [3, 5]]
    assert not Path(plan['output']).exists()
    ds_root = l.materialize_mix(spec)
    ds = n.load_catalog(ds_root)
    assert len(ds.episodes) == 2
    assert all(set(row.media) == {'side'} and row.num_frames == 2 for row in ds.episodes)
    assert set(l.control_contract(ds)['cameras']) == {'side'}
    again = {**spec, 'sources':[dict(id='base', dataset=str(ds_root), count=1)]}
    preview = l.materialize_mix(again, dry_run=True, output=tmp_path / 'remixed')
    assert preview['counts'] == {'base': 1}
    assert preview['split_counts'] == {'train': 0, 'val': 0, 'test': 0, 'unassigned': 2}
    remixed = n.load_catalog(l.materialize_mix(again, output=tmp_path / 'remixed'))
    assert [(ep.metadata['official_episode_metadata']['workbench/source_start'],
             ep.metadata['official_episode_metadata']['workbench/source_stop']) for ep in remixed.episodes] == [(0, 2), (3, 5)]
    assert ds.metadata['mix']['plan'] == {k: v for k, v in plan.items() if k not in ('output','disk')}
    assert ds.episodes[0].metadata['source_lineage'] == ds.episodes[1].metadata['source_lineage']
    frame = c.review_frame(ds, ds.episodes[1].episode_id, 0, cameras=('side',))
    assert abs(frame['rgb']['side'].mean() - 125) < 10
    assert before == {p: file_sha256(p) for p in before}

    import pyarrow as pa
    import pyarrow.parquet as pq
    path = ds.episodes[1].file
    table = pq.read_table(path)
    frames = table['source.frame_index'].to_pylist()
    frames[-2:] = [1, 2]
    pq.write_table(table.set_column(table.schema.get_field_index('source.frame_index'), 'source.frame_index',
                                    pa.array(frames)), path)
    with pytest.raises(n.DataError, match='overlapping frame ranges'):
        l.materialize_mix(again, dry_run=True, output=tmp_path/'overlap')


def test_expert_export_applied_clips_only(tmp_path, monkeypatch):
    import pyarrow.parquet as pq
    from mujoco_fixture import _expert_rollout_fixture

    catalog = _expert_rollout_fixture(tmp_path / 'corrections', monkeypatch)
    before = {p: file_sha256(p) for p in catalog.root.rglob('*') if p.is_file()}
    review = c.inspect_dataset(catalog)
    assert review['evaluation']['success_rate'] is None
    assert review['episodes'][0]['expert_frames'] == review['evaluation']['expert_frames'] == 4
    with pytest.raises(n.DataError, match='review'):
        l.materialize(catalog, tmp_path / 'ordinary')
    with pytest.raises(n.DataError, match='review'):
        l.materialize(replace(catalog, execution={'stage':'source'}), tmp_path / 'relabeled')
    with pytest.raises(n.DataError, match='원본이 변경'):
        l.export_expert_corrections(catalog.root, tmp_path/'changed',
                                  expected_identity=dict(vars(catalog.identity), dataset_id='other'))
    path = l.export_expert_corrections(catalog.root, tmp_path/'official',
                                      expected_identity=review['source_runs'][0]['identity'])
    assert before == {p: file_sha256(p) for p in before}
    ds = n.load_catalog(path)
    assert len(ds.episodes) == 2 and ds.execution['stage'] == 'learning_dataset'
    assert len(ds.splits['train']) == 2
    for ep, first in zip(ds.episodes, [0, 3]):
        reference = ep.metadata['source_lineage']
        assert reference['dataset'] == vars(catalog.identity)
        assert reference['episode_id'] == 'evaluation-1' and reference['frame_range'] == [first, first+2]
        assert reference['expert_round'] == 1 and reference['policy_checkpoint_id'] == 'a'*64
        table = pq.read_table(ep.file, filters=[('episode_index','=',ep.metadata['official_episode_index'])])
        frames = np.arange(first, first + 2)
        np.testing.assert_array_equal(table['source.frame_index'].to_numpy(), frames)
        np.testing.assert_allclose(table['source.timestamp'].to_numpy(), frames / 30)
        np.testing.assert_allclose(np.asarray(table['observation.state'].to_pylist())[:,0], frames * .01)
        np.testing.assert_allclose(np.asarray(table['action'].to_pylist())[:,0], .3 + frames * .02)
        for i in (0, 1):
            rgb = c.review_frame(ds, ep.episode_id, i, cameras=('side','wrist'))['rgb']
            assert abs(rgb['side'].mean() - (first + i)*20) < 8
            assert abs(rgb['wrist'].mean() - (first + i)*20 - 60) < 8


def test_saturated_expert_request_retains_applied_target_and_mix_cutoff(tmp_path, monkeypatch):
    import pyarrow.parquet as pq
    from mujoco_fixture import _expert_rollout_fixture

    native = _expert_rollout_fixture(tmp_path/'raw', monkeypatch, saturate=True)
    output = l.export_expert_corrections(native.root, tmp_path/'clips', expected_identity=vars(native.identity))
    first, _ = n.load_catalog(output).episodes
    assert first.metadata['saturation']['events'] == [
        dict(frame=1, requested_rad=[2.0]*6, applied_rad=[1.0]*6, mask=[True]*6)]
    assert pq.read_table(first.file)['action'].to_pylist()[1] == [1.0]*6
    spec = dict(schema_version=1, kind='lerobot_mix', seed=17, sampling={'unit':'source_episode'},
                sources=[dict(id='clips', dataset=str(output), count=1)],
                quality=dict(exclude_saturated_frames=True), cameras=['side','wrist'],
                output={'directory':str(tmp_path/'cut')})
    cut = n.load_catalog(l.materialize_mix(spec))
    assert [row.num_frames for row in cut.episodes] == [1,2]
    assert all(row.metadata['saturation']['saturated_frames'] == 0 for row in cut.episodes)
    assert pq.read_table(cut.episodes[0].file)['source.frame_index'].to_pylist() == [0,3,4]


def test_expert_two_rounds_through_curation_mix_and_finetune_preparation(tmp_path, monkeypatch):
    """Offline ACT training and re-evaluation with synthetic images, operator and physics."""
    from mujoco_fixture import _expert_rollout_fixture
    from checkpoint_fixture import _plan, _ui_config
    from authoring_fixture import scene, source_doc, recipe_preparation_registry
    from robot_learning_workbench.learning.policy import load_policy
    from robot_learning_workbench.learning.train import training_preflight, train
    from robot_learning_workbench.tasks.evaluation import evaluation_execution

    from scene_contract.effective_calibration import SCHEMA, FILENAME
    from robot_learning_workbench.data.control_contract import execution_semantics, correction_semantics
    from robot_learning_workbench.engines.common import generation_execution

    board = scene.__wrapped__(tmp_path)
    follower = {'axis_order':['joint1'], 'joints':{'joint1':{'anchor_raw':512, 'rad_per_count':.002}}}
    fitted = dict(schema=SCHEMA, device_id='fixture', profile_name='joint fitted', mapping_identity=follower,
                  gravity_identity={'axis':'z'}, profile={'offset_rad':[.01]*5})
    n.atomic_json(tmp_path / FILENAME, fitted)
    package = SimpleNamespace(root=tmp_path, files=[{'path':FILENAME}], scene=dict(
        units='m_rad_s', frames={'robot_base':{}}, cameras={'side':{'x':1},'wrist':{'x':2}},
        validation={'follower_setup':follower}))
    simulation = SimpleNamespace(scene=package, stage='simulation_evaluation', resolved_inputs={})
    source = SimpleNamespace(scene=package, stage='source', resolved_inputs={
        'device_effective_calibration':{'coefficients':correction_semantics(fitted)}})
    settings = labelled_execution(None)
    settings['execution_basis'] = execution_semantics(source)
    settings.update(stage='source', scene_identity=vars(board.identity), single_task='pick red cube')
    settings['recording'].update(position_target_policy='saturation_inward_v1', joint_targets_role='applied')
    camera = tmp_path/'demo.mp4'
    writer = AsyncVideoWriter(camera)
    for value in (40, 80, 120):
        writer.write(np.full((480,640,3), value, np.uint8))
    writer.close()
    with NativeRun(tmp_path/'source', settings) as owner:
        segment = owner.segment('demo')
        segment.write_episode(episode(3), episode_id='demo', media={'side':camera, 'wrist':camera})
        segment.commit()
    current = dict(settings, execution_basis=execution_semantics(simulation))
    generated = generation_execution(SimpleNamespace(function_bindings={}), current, n.load_catalog(owner.root),
        SimpleNamespace(episode_ids=['demo'], env_cfg=SimpleNamespace(subtask_configs={})),
        SimpleNamespace(identity=settings['ik']), dict(seed=7,target_successes=1,max_attempts=1))
    assert generated['execution_basis'] == settings['execution_basis']
    prior = {'dataset_id':'prior'}
    generated['target_feedback'] = dict(evaluations=[prior], partial=False)
    with NativeRun(tmp_path/'generated', generated) as owner:
        segment = owner.segment('synthetic')
        generated_demo = episode(3)
        generated_demo.data['joint_targets'].fill_(.4)
        segment.write_episode(generated_demo, episode_id='generated', media={'side':camera, 'wrist':camera})
        segment.commit()
    demos = l.materialize(owner.root, tmp_path/'demos')

    def op(operation, **args):
        return execute(dict(operation=operation, arguments=dict(workspace=str(tmp_path), **args)))

    corrections = {}
    def project(number, bundle):
        native = _expert_rollout_fixture(tmp_path/f'round-{number}', monkeypatch, expert_round=number,
            loaded_policy=bundle,
            scene_identity=settings['scene_identity'], execution_basis=execution_semantics(simulation))
        corrections[number] = native.identity.dataset_id
        return Path(op('export_expert_corrections', source=str(native.root),
                       output=str(tmp_path/f'clips-{number}'), expected_identity=vars(native.identity))['path'])

    def mix(name, sources):
        spec = dict(schema_version=1, kind='lerobot_mix', seed=17, sampling={'unit':'source_episode'},
                    sources=[dict(id=str(i), dataset=str(path), count=count)
                             for i,(path,count) in enumerate(sources)],
                    cameras=['side','wrist'], output={'directory':name})
        preview = op('mix_preview', recipe=spec, base_dir=str(tmp_path))
        return Path(op('mix_publish', recipe=spec, base_dir=str(tmp_path), expected_plan=preview)['output'])

    def train_step(name, dataset, parent=None):
        output = tmp_path/name
        config = _ui_config(dataset, output)
        config.update(steps=1, seed=17)
        config['dataset']['video_backend'] = 'pyav'
        config['policy'].update(dim_model=32, dim_feedforward=64, n_heads=4, n_encoder_layers=1,
                                use_vae=False, chunk_size=2, n_action_steps=1)
        request = _plan(tmp_path, config, mode='finetune' if parent else 'scratch', policy=parent)
        assert training_preflight(request)['status'] in ('pass','warning')
        try:
            result = train(request, events=lambda _: None, commands=lambda: ())
        except Exception:
            log = worker.output_auxiliary_path(output, '.official.log')
            if log.is_file():
                print(log.read_text()[-3000:])
            raise
        assert result.status == 'completed'
        checkpoint = Path(result.output_refs[0])
        loaded = load_policy(checkpoint, device='cpu')
        assert loaded[3]['step'] == 1
        return checkpoint, loaded

    monkeypatch.setenv('OMP_NUM_THREADS', '2')
    monkeypatch.setenv('MKL_NUM_THREADS', '2')
    parent, initial_bundle = train_step('base', demos)
    initial = initial_bundle[3]
    first = project(1, initial_bundle)
    mixed = mix('mixed-1', [(demos,1),(first,1)])
    assert len(n.load_catalog(mixed).episodes) == 3
    package.scene['cameras']['side']['x'] = 3
    altered = project(3, initial_bundle)
    with pytest.raises(n.DataError, match='control_contract'):
        mix('different-camera', [(demos,1),(altered,1)])
    package.scene['cameras']['side']['x'] = 1
    with pytest.raises(n.DataError, match='Duplicate original'):
        mix('duplicate', [(mixed,2),(first,1)])
    with pytest.raises(n.DataError, match='retain their saved split'):
        c.save_curation(tmp_path/'val.json', first, splits={'val':[e.episode_id for e in n.load_catalog(first).episodes]})
    successor, learned = train_step('finetune', mixed, parent)
    seal2 = learned[3]
    fresh = _expert_rollout_fixture(tmp_path/'fresh', monkeypatch, expert_round=None, loaded_policy=learned,
        scene_identity=settings['scene_identity'], execution_basis=execution_semantics(simulation))
    assert fresh.execution['policy_identity'] == seal2['checkpoint_id']
    feedback = {row['dataset_id'] for row in seal2['training_lineage']['feedback_evaluations']}
    assert feedback == {'prior', corrections[1]} and fresh.identity.dataset_id not in feedback
    assert seal2['training_lineage']['input_checkpoint_id'] == initial['checkpoint_id']
    doc = source_doc(tmp_path, stage='simulation_evaluation',
        inputs=dict(scene='scene/scene.json', policy=str(successor)),
        execution=dict(expert_round=2, seed=1, episodes=1, task_instruction='pick red cube'),
        functions={'success':dict(function='pick_place.v8_evaluation',params=dict(object='cube_red',target='cup'))})
    plan = prepare_recipe(doc, scene=board, tasks=recipe_preparation_registry(), inputs={})
    prepared = evaluation_execution(plan, copy.deepcopy(settings), seal2)
    assert prepared['expert_round'] == 2 and prepared['policy_identity'] == seal2['checkpoint_id']
    second = project(2, learned)
    cumulative = n.load_catalog(mix('mixed-2', [(mixed,2),(second,1)]))
    assert len(cumulative.episodes) == 5
    recorded = cumulative.metadata['mix']['plan']
    assert {row['dataset_id'] for row in recorded['feedback_evaluations']} == {'prior', corrections[1], corrections[2]}
    assert {row['expert_round']: row['policy_checkpoint_id'] for row in recorded['expert_sources'].values()
            } == {1:initial['checkpoint_id'], 2:seal2['checkpoint_id']}


@pytest.mark.parametrize('change', ['cancel', 'empty', 'frame', 'target', 'clock'])
def test_expert_export_rejects_incomplete_and_misaligned_corrections(tmp_path, monkeypatch, change):
    import h5py
    from mujoco_fixture import _expert_rollout_fixture

    catalog = _expert_rollout_fixture(tmp_path/'run', monkeypatch, cancel=change == 'cancel',
                                      intervene=change != 'empty')
    if change == 'cancel':
        attempt, = n.history(catalog.root, require_final=True)
        assert attempt['diagnostics']['expert_frames'] == 1
        assert not catalog.episodes
    if change in ('frame', 'target', 'clock'):
        episode, = catalog.episodes
        with h5py.File(episode.file, 'r+') as h5:
            payload = h5['data/'+episode.key]
            key = {'frame':'expert/frame_index','target':'joint_targets','clock':'obs/camera_timestamps/wrist'}[change]
            payload[key][0] = payload[key][1]
    with pytest.raises(n.DataError, match='교정'):
        l.export_expert_corrections(catalog.root, tmp_path/'invalid', expected_identity=vars(catalog.identity))
    assert not (tmp_path/'invalid').exists()


@pytest.mark.parametrize('change', ['actor', 'commands', 'order'])
def test_expert_export_checks_actor_request_and_frame_alignment(tmp_path, monkeypatch, change):
    import h5py
    from mujoco_fixture import _expert_rollout_fixture

    catalog = _expert_rollout_fixture(tmp_path/'run', monkeypatch)
    episode, = catalog.episodes
    with h5py.File(episode.file, 'r+') as h5:
        group = h5['data/'+episode.key]
        if change == 'actor':
            active = group['expert/active'][()]
            active[[0, 2]] = active[[2, 0]]
            group['expert/active'][...] = active
        elif change == 'commands':
            group['expert/requested_rad'][0, 0] += .01
        else:
            indices = group['expert/frame_index']
            indices[...] = indices[()][[3, 4, 2, 0, 1, 5]]
    before = {p: file_sha256(p) for p in catalog.root.rglob('*') if p.is_file()}
    assert c.inspect_dataset(catalog)['episodes'][0]['expert_frames'] == 4
    with pytest.raises(n.DataError, match='교정'):
        l.export_expert_corrections(catalog.root, tmp_path/'invalid', expected_identity=vars(catalog.identity))
    assert not (tmp_path/'invalid').exists()
    assert before == {p: file_sha256(p) for p in catalog.root.rglob('*') if p.is_file()}


def test_expert_export_accepts_equal_policy_and_operator_commands(tmp_path, monkeypatch):
    from mujoco_fixture import _expert_rollout_fixture

    catalog = _expert_rollout_fixture(tmp_path/'run', monkeypatch, same_target=True)
    episode, = catalog.episodes
    np.testing.assert_array_equal(n.read_array(episode, 'expert/requested_rad'),
                                  n.read_array(episode, 'expert/policy_target_rad'))
    output = l.export_expert_corrections(catalog.root, tmp_path/'valid', expected_identity=vars(catalog.identity))
    ranges = [ep.metadata['source_lineage']['frame_range'] for ep in n.load_catalog(output).episodes]
    assert ranges == [[0, 2], [3, 5]]


def test_execute_promotion_only_trims_unsent_edges():
    from robot_learning_workbench.data.real_evaluation import promotion_frame_range, validate_training_targets

    assert promotion_frame_range([False, True, True, False], [False, True, True, False]) == (1, 3)
    for sent, available in (([True, False, True], [True]*3), ([True], [False]), ([False], [False])):
        with pytest.raises(ValueError):
            promotion_frame_range(sent, available)
    with pytest.raises(ValueError):
        validate_training_targets([[np.nan]*6], lambda row: row)
    with pytest.raises(ValueError):
        validate_training_targets([[0]*6], lambda row: row[:4])


@pytest.mark.parametrize('kinds, expected', [
    (['initial_hold'], None),
    (['initial_hold', 'policy', 'policy'], (1, 3)),
    (['policy', 'policy'], (0, 2)),
    (['initial_hold', 'policy', 'none', 'policy'], None),
    (['initial_hold', 'policy', 'initial_hold', 'policy'], None),
])
def test_execute_promotes_only_contiguous_policy_frames(tmp_path, kinds, expected):
    import pyarrow.parquet as pq
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    from robot_learning_workbench.data.real_evaluation import RealEvaluationRecording
    from robot_learning_workbench.data.recording import policy_joint_contract

    source = tmp_path / 'real-eval'
    views = ('side', 'wrist')
    contract = dict(l.control_contract(labelled_source(tmp_path / 'template')),
                    cameras={view: {'shape': [480, 640, 3], 'fps': 30., 'color': 'rgb'} for view in views})
    assert all(contract[key] == value for key, value in policy_joint_contract().items())
    record = RealEvaluationRecording(SimpleNamespace(output_path=source,
        effective_settings={'execution': {'task_instruction': 'Pick up the cube'}}))
    correction = dict(enabled=True, source='scene', profile_name='P2', sha256='b' * 64)
    record.real_to_sim = lambda q: q + .25
    try:
        for i, kind in enumerate(kinds):
            sent = kind != 'none'
            rgb = {view: np.full((480, 640, 3), 40 * i + offset, np.uint8) for offset, view in enumerate(views)}
            record.offer_policy_rgb(rgb)
            record.add(dict(timestamp_ns=i * 33_333_333, q_measured=[0.] * 6,
                            policy_action_model_rad=[9.] * 6, policy_observation_model_rad=[i + .5] * 6,
                            command_sent=sent, command_kind=kind,
                            encoded_follower_target_rad=[i + .125] * 6 if sent else None), {})
        record.save(dict(mode='execute', status='EXECUTION_COMPLETED', command_sent=True, joint_correction=correction,
                         policy={'control_contract': contract}))
    finally:
        record.close()
    catalog = n.load_catalog(source)
    ep, = catalog.episodes
    assert n.read_array(ep, 'obs/events/command_sent').tolist() == [kind != 'none' for kind in kinds]
    choices = c.real_eval_export_candidates(source)
    row, = choices['episodes']
    assert row['frame_range'] == expected
    codes = catalog.execution['recording']['command_kinds']
    assert n.read_array(ep, 'obs/events/command_kind').tolist() == [codes[kind] for kind in kinds]
    output = tmp_path / 'dataset'

    def export():
        return l.export_real_eval_episodes(source, output, episode_ids=[ep.episode_id],
                                           expected_identity=choices['identity'], expected_label_version=0, deep=kinds[0] == 'initial_hold')

    if expected is None:
        assert 'policy' in row['reason']
        with pytest.raises(ValueError, match='ineligible'):
            export()
        assert not output.exists()
        return

    indices = list(range(*expected))
    assert row['reason'] is None
    signals = [[[i + offset] * 6 for offset in (.5, .125, .375)] for i in indices]
    assert ep.metadata['training_promotion']['frame_range'] == list(expected)
    export()
    data = pq.read_table(next((output / 'data').rglob('*.parquet')))
    assert data['source.frame_index'].to_pylist() == indices
    assert data['source.timestamp'].to_pylist() == [i * 33_333_333 / 1e9 for i in indices]
    assert data['action'].to_pylist() == [signal[2] for signal in signals]
    assert data['observation.state'].to_pylist() == [signal[0] for signal in signals]
    dataset = LeRobotDataset('workbench/native', root=output, video_backend='pyav')
    assert len(dataset) == len(indices)
    for frame, original in enumerate(indices):
        for offset, view in enumerate(views):
            image = dataset[frame]['observation.images.' + view]
            assert (image.mul(255).round() == 40 * original + offset).all()

    converted = l.materialize(output, tmp_path / 'converted')
    assert n.load_catalog(output).episodes[0].metadata['joint_correction'] == correction
    assert n.load_catalog(converted).episodes[0].metadata['joint_correction'] == correction
    remixed = LeRobotDataset('workbench/native', root=converted, video_backend='pyav')
    assert n.load_catalog(converted).metadata['mix']['plan']['feedback_evaluations'] == [choices['identity']]
    for frame in range(len(dataset)):
        for view in views:
            key = 'observation.images.' + view
            assert remixed.features[key]['info']['video.channels'] == 3
            assert (dataset[frame][key] == remixed[frame][key]).all()

    if kinds[0] == 'initial_hold':
        video = tmp_path / 'sim.mp4'
        writer = AsyncVideoWriter(video)
        for i in range(2):
            writer.write(np.full((480, 640, 3), 190+i, np.uint8))
        writer.close()
        with NativeRun(tmp_path / 'sim', labelled_execution(TASK)) as run:
            segment = run.segment('one')
            segment.write_episode(episode(2), episode_id='sim', media={view: video for view in views})
            segment.commit()
        sim = l.materialize(run.root, tmp_path / 'sim-official')
        for i, order in enumerate(((output, sim), (sim, output))):
            merged = l.merge(order, tmp_path / f'merged-{i}')
            reader = LeRobotDataset('workbench/native', root=merged, video_backend='pyav')
            assert len(reader) == 4
            assert n.load_catalog(merged).metadata['mix']['plan']['feedback_evaluations'] == [choices['identity']]
            for view in views:
                key = 'observation.images.' + view
                assert reader.features[key]['info']['video.channels'] == 3
                assert (reader[2*i][key] == dataset[0][key]).all()
                assert abs(reader[2*(1-i)][key].mean().item()*255 - 190) < 6

    # The HDF5 payload can change without changing the catalog metadata.
    import h5py
    with h5py.File(ep.file, 'r+') as hdf5:
        group = hdf5['data/' + ep.key]
        if kinds[0] == 'initial_hold':
            group['obs/events/command_kind'][0] = codes['policy']
            failure = 'ineligible'
        else:
            group['obs/evaluation/sent_target_sim_rad'][0, 0] = 123.
            failure = 'delivered target changed'
    output = tmp_path / 'changed'
    with pytest.raises(ValueError, match=failure):
        export()
    assert not output.exists()


def test_deleted_parquet_is_reported_and_blocks_training_inspection(library, tmp_path):
    workspace, paths = library
    root = paths['lerobot']
    shard = next((root / 'data').rglob('*.parquet'))
    shard.unlink()
    with pytest.raises(native.DataError, match='부분 삭제') as raised:
        lerobot.lerobot_catalog(root)
    assert shard.relative_to(root).as_posix() in str(raised.value)
    rows = {row['path']: row for row in curation.discover_datasets(workspace)}
    assert str(root) in rows  # Enumeration is metadata-only. Loading checks shards.
    assert rows[str(paths['source'])]['readable']
    assert not shard.exists()


def test_missing_parent_revision_remains_readable_and_child_dataset_is_independent(library, tmp_path):
    from robot_learning_workbench.data.revisions import editor_catalog

    workspace, paths = library
    source = paths['source']
    revision = workspace / 'curation' / 'selection.json'
    curation.save_curation(revision, source)
    child_identity = native.load_catalog(paths['lerobot']).identity
    shutil.rmtree(source)
    before = revision.read_bytes()
    result = editor_catalog(workspace, revision)
    assert result['source_missing'].startswith('source: 원본 누락')
    assert result['saved_selections'] == 1
    with pytest.raises(native.DataError, match='원본 누락'):
        lerobot.materialize(revision, tmp_path / 'blocked', task='pick')
    assert native.load_catalog(paths['lerobot']).identity == child_identity
    assert revision.read_bytes() == before
    assert not source.exists()


def test_hub_upload_only_selected_frames_on_shared_video(tmp_path, monkeypatch):
    import av
    import torch
    from robot_learning_workbench.learning import hub
    from robot_learning_workbench.recipe import _artifact

    path = tmp_path / 'private.mp4'
    writer = AsyncVideoWriter(path, width=64, height=48, codec='libx264rgb', crf=0)
    for value in (10, 30, 40, 255, 60, 70, 240):
        writer.write(np.full((48, 64, 3), value, np.uint8))
    writer.close()
    with NativeRun(tmp_path / 'native', labelled_execution(TASK)) as run:
        segment = run.segment('one')
        data = episode(7)
        data.data['commands'] = {'saturation_mask': torch.tensor([[v]*6 for v in [True,False,False,True,False,False,True]])}
        segment.write_episode(data, episode_id='e0', media={'side': path})
        segment.commit()
    spec = dict(schema_version=1, kind='lerobot_mix', seed=42, sampling={'unit':'source_episode'},
                sources=[dict(id='base', dataset=str(run.root), count=1)],
                cameras=['side'], quality={'exclude_saturated_frames': True},
                output={'directory': str(tmp_path / 'mixed')})
    root = l.materialize_mix(spec)
    expected = hub.approved_files(root, {'repo_type': 'dataset'})
    calls = []
    class API:
        def repo_info(self, *args, **kwargs):
            return SimpleNamespace(sha='a'*40, private=True)
        def upload_folder(self, **kwargs):
            calls.append(kwargs)
            folder = Path(kwargs['folder_path'])
            files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file())
            assert files == sorted(expected)
            assert 'workbench.json' not in files
            assert all(str(tmp_path).encode() not in (folder / f).read_bytes() for f in files)
            video, = (folder / 'videos').rglob('*.mp4')
            with av.open(str(video)) as stream:
                assert [int(frame.to_ndarray(format='rgb24').mean()) for frame in stream.decode(video=0)] == [30, 40, 60, 70]
            ds = n.load_catalog(folder)
            assert [e.media['side']['from_timestamp'] for e in ds.episodes] == pytest.approx([0, 2/30])
            return SimpleNamespace(oid='b'*40, commit_url='fake')
    monkeypatch.setattr(hub, 'api', API)
    def send():
        hub.upload(root, 'owner/data', 'dataset', parent='a'*40, private=True, confirm=True, expected_files=expected)
    send()
    assert hub.approved_files(root, {'repo_type': 'dataset'}) == expected
    (root / 'data/surprise.parquet').write_bytes(b'not approved')
    with pytest.raises(ValueError, match='changed'):
        send()
    assert len(calls) == 1
    (root / 'data/surprise.parquet').unlink()
    import pyarrow as pa
    import pyarrow.parquet as pq
    shard = next((root / 'data').rglob('*.parquet'))
    original = pq.read_table(shard)
    for changed, reason in ((original.replace_schema_metadata({b'path': str(tmp_path).encode()}), 'local path'),
                            (pa.concat_tables([original, original.slice(0, 1)]), 'Unselected Parquet')):
        pq.write_table(changed, shard)
        expected = hub.approved_files(root, {'repo_type': 'dataset'})
        with pytest.raises(ValueError, match=reason):
            send()
    assert len(calls) == 1


@pytest.mark.parametrize('change', ['unused_task', 'prefixed_path', 'image'])
def test_hub_rejects_unused_task_or_local_path_but_not_embedded_image(tmp_path, change):
    import io
    import pyarrow.parquet as pq
    from PIL import Image
    import pyarrow as pa

    root = tmp_path / 'published'
    features = {'action': dict(dtype='float32', shape=(6,), names=None)}
    ds = l.create_staging(root, features=features, fps=30)
    ds.add_frame({'action': np.zeros(6, dtype=np.float32), 'task': 'selected'})
    ds.save_episode()
    l.publish(ds, root)
    info_path = root / 'meta/info.json'
    info = n.read_json(info_path)
    if change == 'unused_task':
        task_path = root / 'meta/tasks.parquet'
        tasks = pq.read_table(task_path).to_pandas()
        tasks.loc['unselected private task'] = 1
        tasks.to_parquet(task_path)
        info['total_tasks'] = 2
        n.atomic_json(info_path, info)
        with pytest.raises(ValueError, match='Unselected task'):
            l.prepare_upload_dataset(root)
    elif change == 'prefixed_path':
        n.atomic_json(info_path, {**info, 'capture': 'source:/home/operator/private'})
        with pytest.raises(ValueError, match='local path'):
            l.prepare_upload_dataset(root)
    else:
        key = 'observation.images.side'
        info['features'][key] = dict(dtype='image', shape=[12, 16, 3])
        n.atomic_json(info_path, info)
        buffer = io.BytesIO()
        Image.new('RGB', (16, 12)).save(buffer, format='PNG')
        shard = next((root / 'data').rglob('*.parquet'))
        table = pq.read_table(shard)
        for path in ('frame.png', '/home/operator/private/frame.png'):
            images = pa.array([dict(bytes=buffer.getvalue(), path=path)])
            pq.write_table(table.append_column(key, images), shard)
            if path == 'frame.png':
                l.prepare_upload_dataset(root)
            else:
                with pytest.raises(ValueError, match='local path'):
                    l.prepare_upload_dataset(root)


@pytest.mark.parametrize('damaged_file', ['meta/info.json', 'videos/later.mp4'])
def test_hub_download_and_audit_share_snapshot_blob_boundary(tmp_path, monkeypatch, damaged_file):
    from robot_learning_workbench.learning import hub
    cache = tmp_path / 'datasets--owner--dataset'
    root = cache / 'snapshots' / ('a' * 40)
    (root / 'meta').mkdir(parents=True)
    blob = cache / 'blobs' / ('b'*40)
    blob.parent.mkdir()
    blob.write_text('{"codebase_version":"v2.0"}')
    link = root / 'meta/info.json'
    monkeypatch.setattr(hub, 'snapshot_download', lambda **kw: str(root))
    resolved = dict(repo_type='dataset', repo_id='owner/dataset', commit=root.name)
    link.symlink_to(blob)
    assert hub.download(resolved) == str(root)
    assert l.audit_external_dataset(root)['grade'] == 'INCOMPATIBLE'
    other = tmp_path / 'datasets--other--dataset/blobs/data'
    other.parent.mkdir(parents=True)
    other.write_bytes(blob.read_bytes())
    link = root / damaged_file
    link.parent.mkdir(exist_ok=True)
    for bad in (other, blob.with_name('missing')):
        link.unlink(missing_ok=True)
        link.symlink_to(bad)
        with pytest.raises(ValueError):
            hub.download(resolved)
        with pytest.raises(ValueError):
            l.audit_external_dataset(root)


def test_merge_across_scene_revisions_requires_positive_execution_evidence(tmp_path):
    def source(name, basis):
        settings = labelled_execution(TASK)
        settings['scene_identity'] = dict(settings['scene_identity'], revision=name)
        settings.pop('execution_basis', None)
        if basis is not None:
            settings['execution_basis'] = basis
        with native.NativeRun(tmp_path / name, settings) as run:
            segment = run.segment('one')
            segment.write_episode(episode(4), episode_id='demo')
            segment.commit()
        return native.load_catalog(run.root)
    a, b = source('a', {'units': 'm'}), source('b', {'units': 'm'})
    out = l.merge([a, b], tmp_path/'merged')
    assert l.control_contract(out)['execution_basis'] == {'units': 'm'}
    assert len(native.load_catalog(out).episodes) == 2
    for other in [source('different', {'units': 'mm'}), source('missing', None)]:
        with pytest.raises(native.DataError, match='execution_basis'):
            l.merge([a, other], tmp_path/'invalid')
        assert not (tmp_path/'invalid').exists()


def test_mix_skips_full_video_digest_and_copies_only_on_exdev(tmp_path, monkeypatch):
    import av
    import errno
    import os
    import shutil
    from robot_learning_workbench.data import io_primitives

    spec = _mix_fixture(tmp_path)
    source = Path(n.load_catalog(tmp_path/'native').episodes[0].media['side']['path'])
    monkeypatch.setattr(io_primitives, 'file_sha256', lambda *a: pytest.fail('preview hashed file'))
    plan = l.materialize_mix(spec, dry_run=True)
    replacement = tmp_path/'replacement.mp4'
    shutil.copyfile(source, replacement)
    replacement.replace(source)
    link = os.link
    def fail(error):
        def attempt(a, b, *args, **kwargs):
            if Path(a) == source:
                raise OSError(error, 'synthetic link failure')
            return link(a, b, *args, **kwargs)
        return attempt
    monkeypatch.setattr(os, 'link', fail(errno.EACCES))
    with pytest.raises(PermissionError):
        l.materialize_mix(spec, expected_plan=plan)
    assert not (tmp_path/'mixed.staging').exists()
    monkeypatch.setattr(os, 'link', fail(errno.EXDEV))
    with monkeypatch.context() as patch:
        def full(*args):
            raise OSError(errno.ENOSPC, 'no space')
        patch.setattr(shutil, 'copyfileobj', full)
        with pytest.raises(OSError, match='no space'):
            l.materialize_mix(spec, expected_plan=plan)
    assert not (tmp_path/'mixed.staging').exists()
    output = l.materialize_mix(spec, expected_plan=plan)
    target = next((output/'videos').rglob('*.mp4'))
    assert not target.samefile(source)
    source.unlink()
    assert n.load_catalog(output).episodes[0].num_frames == 3
    with av.open(str(target)) as video:
        assert sum(1 for _ in video.decode(video=0)) == 3


@pytest.mark.parametrize('status', ['COMPLETED', 'CANCELLED', 'FAILED'])
def test_record_real_result_once_and_keep_first_error(tmp_path, status):
    from robot_learning_workbench.data.real_evaluation import save_real_evaluation
    calls = []
    def save(report):
        calls.append('native')
        if status != 'COMPLETED':
            raise ValueError('native failed')
        return 1
    def writer(*args, **options):
        calls.append('manifest')
        if status != 'COMPLETED':
            raise ValueError('manifest failed')
    recording = SimpleNamespace(plan=SimpleNamespace(output_path=tmp_path/'out'), finalized=False,
                                save=save, check_output=lambda:None, directory_identity=None,
                                close=lambda:calls.append('close'))
    report = dict(status=status)
    def publish():
        return save_real_evaluation(recording, report, 'summary.json', manifest_writer=writer)
    if status == 'CANCELLED':
        with pytest.raises(ValueError, match='native failed'):
            publish()
    else:
        assert publish() == int(status == 'COMPLETED')
    assert publish() == 0
    assert calls == ['native','manifest','close']
    assert n.read_json(tmp_path/'out/summary.json')['status'] == status
