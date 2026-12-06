"""C02 independent and official export reuse; exact video/frame review."""
from fractions import Fraction
import numpy as np
from pathlib import Path
import pytest
from test_native_dataset import episode,execution
from robot_learning_workbench.data import native as n,curation as c

@pytest.fixture
def video_source(tmp_path):
    from robot_learning_workbench.data.video import AsyncVideoWriter
    video=tmp_path/'camera.mp4';writer=AsyncVideoWriter(video,width=64,height=48)
    for i in range(6):writer.write(np.full((48,64,3),i*30,np.uint8))
    writer.close()
    with n.NativeRun(tmp_path/'source',execution()) as run:
        segment=run.segment('one');segment.write_episode(episode(6),episode_id='e0',media={'side':video});segment.commit()
    return n.load_catalog(run.root)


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
    before=n.file_sha256(video_source.episodes[0].file)
    archive=c.export_native(v2,tmp_path/'archive')
    assert archive.execution['archive_only'] is True
    assert archive.episodes[0].file.stat().st_ino!=video_source.episodes[0].file.stat().st_ino
    assert Path(archive.episodes[0].media['side']['path']).stat().st_ino!=Path(video_source.episodes[0].media['side']['path']).stat().st_ino
    np.testing.assert_array_equal(n.read_array(archive.episodes[0],'joint_targets'),n.read_array(video_source.episodes[0],'joint_targets'))
    assert n.file_sha256(video_source.episodes[0].file)==before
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
        def remember(*args, original=original):
            stream = original(*args)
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
    from test_lerobot_dataset import source
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.run import _run_stage
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    src=source(tmp_path);path=tmp_path/'convert.yaml'
    path.write_text(yaml.safe_dump(dict(schema_version=1,stage='convert',inputs={'dataset':str(src.root)},execution={'task_instruction':'pick red cube'},output={'directory':str(tmp_path/'official')})))
    result=_run_stage(prepare_recipe(read_recipe(path)),events=lambda _:None,commands=lambda:())
    assert result.status=='completed'
    d=LeRobotDataset('workbench/native',root=tmp_path/'official',video_backend='pyav')
    assert len(d)==6 and tuple(d[0]['action'].shape)==(6,)
