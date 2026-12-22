import json
import subprocess
import sys

import numpy as np
import pytest


def test_workspace_result_scan_never_hashes_inputs_or_preview(tmp_path, monkeypatch):
    from real2sim_builder import workspace_inputs as workspace

    for folder in ('inputs', 'preview', 'experiments'):
        (tmp_path/folder).mkdir()
        (tmp_path/folder/'data.bin').write_bytes(folder.encode())
    paths = []
    original = workspace.sha

    def measured(path):
        paths.append(path.relative_to(tmp_path).as_posix())
        return original(path)

    monkeypatch.setattr(workspace, 'sha', measured)
    assert set(workspace._workspace_files(tmp_path, exclude_dirs=('inputs', 'preview'))) == {'experiments/data.bin'}
    assert paths == ['experiments/data.bin']
    assert set(workspace._workspace_files(tmp_path/'inputs')) == {'data.bin'}


def test_cli_persists_stream_events_once_per_drain(tmp_path, monkeypatch):
    from real2sim_builder import codex_cli, files

    writes = []
    original = files.write

    def measured(path, value, *args, **kwargs):
        if path.name == 'events.json':
            writes.append(len(value['events']))
        return original(path, value, *args, **kwargs)

    def finished_child(command, **kwargs):
        child = subprocess.Popen(command, **kwargs)
        child.wait(timeout=5)
        return child

    monkeypatch.setattr(files, 'write', measured)
    code = "import json\nfor i in range(100):\n print(json.dumps({'type':'item.completed','item':{'id':f'item_{i}'}}))\nprint(json.dumps({'type':'turn.completed','usage':{'input_tokens':7}}))"
    codex_cli.execute([sys.executable, '-c', code], tmp_path, tmp_path, 10,
                      lambda: None, {}, launcher=finished_child, trace=True)
    result = json.loads((tmp_path/'events.json').read_text())
    assert [event['item_id'] for event in result['events'] if event['event'] == 'item.completed'] == [f'item_{i}' for i in range(100)]
    assert result['turn_completed'] and result['usage'] == {'input_tokens': 7}
    assert writes[-1] == len(result['events'])
    assert len(writes) <= 3


def test_prepared_urdf_fk_uses_one_parse_and_preserves_transform(tmp_path, monkeypatch):
    from real2sim_builder.calibration import geometry

    path = tmp_path/'robot.urdf'
    path.write_text('''<robot name="fixture">
      <link name="base"/><link name="arm"/><link name="tool"/>
      <joint name="slide" type="prismatic"><parent link="arm"/><child link="tool"/>
        <origin xyz="1 0 0"/><axis xyz="1 0 0"/></joint>
      <joint name="bend" type="revolute"><parent link="base"/><child link="arm"/>
        <origin xyz="0 0 1"/><axis xyz="0 0 2"/></joint></robot>''')
    original = geometry.ET.parse
    reads = []

    def measured(*args, **kwargs):
        reads.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(geometry.ET, 'parse', measured)
    poses = geometry.compile_link_transforms(path)
    for angle, expected in [(0., [1.2, 0., 1.]), (np.pi/2, [0., 1.2, 1.])]:
        np.testing.assert_allclose(poses({'bend': angle, 'slide': .2})['tool'][:3, 3], expected, atol=1e-12)
    with pytest.raises(ValueError, match='joint names'):
        poses({'bend': 0.})
    assert reads == [path]


def test_distortion_map_reuses_nine_views_with_a_bounded_cache(monkeypatch):
    from collections import OrderedDict
    from real2sim_builder import cameras

    monkeypatch.setattr(cameras, '_distortion_maps', OrderedDict())
    monkeypatch.setattr(cameras, '_distortion_bytes', 0)
    monkeypatch.setattr(cameras, '_DISTORTION_MAX_BYTES', 9*32*24*8)
    calls = []
    original = cameras._build_distortion_map

    def measured(*key):
        calls.append(key)
        return original(*key)

    monkeypatch.setattr(cameras, '_build_distortion_map', measured)
    images = np.arange(32*24, dtype=np.int32).reshape(24,32)
    views = [{'K': {'value': [[35.+i,0,15.5],[0,37.,11.5],[0,0,1]]},
              'distortion': {'value': [.12,0.,0.,0.,0.]}, 'resolution': [32,24]} for i in range(10)]
    expected = [cameras.distort_render(view, images, nearest=True) for view in views[:9]]
    for view, before in zip(views, expected):
        np.testing.assert_array_equal(cameras.distort_render(view, images, nearest=True), before)
    assert len(calls) == 9
    cameras.distort_render(views[9], images, nearest=True)
    assert len(cameras._distortion_maps) == 9
    assert cameras._distortion_bytes == cameras._DISTORTION_MAX_BYTES
    cameras.distort_render(views[0], images, nearest=True)
    assert len(calls) == 11


def test_isaac_label_remap_matches_individual_masks_at_the_border(monkeypatch):
    from real2sim_builder import cameras
    from real2sim_builder.isaac_render import IsaacRenderer

    renderer = IsaacRenderer.__new__(IsaacRenderer)
    renderer.scene = {'objects': [{'id':'block','role':'manipulable_object'}, {'id':'cup','role':'receptacle'}]}
    target = [[2.,0,2.5],[0,2.,2.5],[0,0,1]]
    renderer.camera_views = {'side': {'K':{'value':target},'distortion':{'value':[.1,0,0,0,0]},
                                      'resolution':[6,6]}}
    renderer.raster_intrinsics = {'side':np.array([[4.,0,2.5],[0,4.,2.5],[0,0,1]])}
    labels = np.zeros((6,6,1), dtype=np.uint32)
    labels[2:4,2:4,0] = 3_000_000_005
    renderer._frame = lambda _: ({'semantic_segmentation':labels},
                                  {'idToLabels':{'0':{'class':'block'},'3000000005':{'class':'block,cup'}}})
    before = [renderer.mask('side', name) for name in ('block','cup')]
    originals = cameras.distort_render
    calls = []

    def measured(*args, **kwargs):
        calls.append(1)
        return originals(*args, **kwargs)

    monkeypatch.setattr(cameras, 'distort_render', measured)
    masks = renderer.visible_silhouettes('side')
    assert calls == [1]
    for name, expected in zip(('block','cup'), before, strict=True):
        np.testing.assert_array_equal(masks[name], expected)


def test_collision_cache_rechecks_changed_contents_even_with_same_mtime(tmp_path, monkeypatch):
    import os
    from real2sim_builder import scene
    from real2sim_builder.calibration import geometry

    path = tmp_path/'points.obj'
    path.write_text('A')
    calls = []

    def mesh_data(file):
        calls.append(file.read_text())
        vertices = [[0.,0,0],[1.,0,0],[0.,1,0],[.2,.2,1.]]
        if calls[-1] == 'B':
            vertices.append([.2,.2,-1.])
        return np.array(vertices), np.array([[0,1,2]])

    monkeypatch.setattr(geometry, 'mesh_data', mesh_data)
    mesh = {'asset':'points'}
    assets = {'points':{'path':path.name}}
    validated = set()
    for _ in range(2):
        scene._validate_mesh(mesh, assets, tmp_path, collision=True, validated=validated)
    original = path.stat()
    path.write_text('B')
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    with pytest.raises(ValueError, match='Concave collision mesh'):
        scene._validate_mesh(mesh, assets, tmp_path, collision=True,validated=set())
    assert calls == ['A','B']


def test_mujoco_validation_reuses_pose_renderer_and_matches_fresh_renders(tmp_path, monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace
    from real2sim_builder import capture, rendering
    from scene_fixture import table_scene

    scene = table_scene()
    camera = scene['cameras'][0]
    camera['camera_type'] = 'side'
    camera['distortion']['value'] = [.1,0.,0.,0.,0.]
    posed = [deepcopy(scene), deepcopy(scene)]
    posed[1]['objects'][0]['pose']['value'][0][3] += .02
    rows = [{'id': str(index), 'camera': camera['id'], 'role': 'capture', 'camera_type': 'side',
             'session_id': str(index)} for index in range(2)]

    def original_renderer(description, path):
        with rendering.Renderer(description, tmp_path, tmp_path/path) as model:
            return model.rgb(camera['id']), model.visible_silhouettes(camera['id'])

    baseline = [original_renderer(description, f'fresh-{index}') for index,description in enumerate(posed)]
    initialized = []
    original = rendering.Renderer.__init__

    def counted(self, *args, **kwargs):
        initialized.append(self)
        original(self, *args, **kwargs)

    monkeypatch.setattr(rendering.Renderer, '__init__', counted)
    monkeypatch.setattr(capture, 'observation_scene', lambda _s, row, *_a, **_k: posed[int(row['id'])])
    project = SimpleNamespace(root=tmp_path)
    with rendering.Renderer(scene, tmp_path, tmp_path/'default') as default:
        with rendering.observation_renderers(project, scene, default, tmp_path/'posed', rows) as render:
            for index, row in enumerate(rows):
                with render(row, index) as model:
                    np.testing.assert_array_equal(model.rgb(camera['id']), baseline[index][0])
                    actual = model.visible_silhouettes(camera['id'])
                    for name in actual:
                        np.testing.assert_array_equal(actual[name], baseline[index][1][name])
    assert len(initialized) == 2  # Default and one shared measured-pose renderer.
