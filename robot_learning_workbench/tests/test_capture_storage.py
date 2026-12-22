"""Capture storage contracts and regressions."""

import copy
import json
import numpy as np
import pytest
import time

from PIL import Image
from pathlib import Path
from real2sim_builder import files
from real2sim_builder.candidate import Candidate
from real2sim_builder.files import read, sha, write
from real2sim_builder.project import Project
from robot_learning_workbench.data.io_primitives import atomic_json, file_sha256
from robot_learning_workbench.robot import capture, capture as c, pairs, scene_observation
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.robot.render_transport import RenderProcess
from robot_learning_workbench.ui.session_operations import catalog, execute
from authoring_fixture import bound, pair_fixture, project_with_captures
from types import SimpleNamespace


# Capture contract

@pytest.mark.parametrize('times,stable',[( [0,200000000,400000000,600000000],True),([0,200000001,400000001,600000001],False)])
def test_b03_stability_time_boundaries(times,stable):
    s=c.Stability()
    for t in times:s.add(t,dict.fromkeys(JOINTS,0.))
    assert s.assess()['stable'] is stable
    with pytest.raises(ValueError):s.add(times[-1],dict.fromkeys(JOINTS,0.))

@pytest.mark.parametrize('interval', [100,150,201])
def test_capture_stability_uses_the_same_clock_for_ready_and_remaining(interval):
    stability = c.Stability()
    for i in range(7 if interval==100 else 5):
        stability.add(i*interval*1_000_000, dict.fromkeys(JOINTS,0.))
    for policy, limit in [('observation',200),('calibration',100)]:
        state = stability.assess(policy)
        assert state['stable'] is (interval<=limit)
        assert state['stable'] == (state['remaining_s']==0) == (state['reason']=='stable')


def test_b03_arm_interpolation_and_gripper_left_hold():
    samples=[{'timestamp_ns':0,'q_measured':[0.]*6},
             {'timestamp_ns':100000000,'q_measured':[np.deg2rad(20),0.,0.,0.,0.,np.deg2rad(80)]}]
    q=c.align_measured(samples,50000000)
    assert abs(q[0]-np.deg2rad(10))<1e-12 and q[-1]==0
    assert len(c.align_measured(samples,200000000))==6
    with pytest.raises(ValueError):c.align_measured(samples,200000001)

def pair(now=200000000,arm=.035,gripper=2.,camera_time=0):
    stability={'stable':True,'window_start_ns':-1000000000,'window_end_ns':1000000000}
    frame={'read_start':{'monotonic_ns':camera_time},'read_end':{'monotonic_ns':camera_time}}
    return c.assess_pair({'real_side':frame,'real_wrist':frame},{'monotonic_ns':0},
      {'start':{'monotonic_ns':0},'end':{'monotonic_ns':0}},stability,stability,
      {'max_arm_error_rad':arm,'gripper_error_percentage_points':gripper},now)

def test_b03_pair_boundaries_are_heuristics_not_hardware_sync():
    assert pair()['eligible_for_calibration'] and pair()['hardware_synchronized'] is False
    assert not pair(now=200000001)['eligible_for_calibration']
    assert not pair(arm=np.nextafter(.035,np.inf))['eligible_for_calibration']
    assert pair(camera_time=100000000)['eligible_for_calibration']
    assert not pair(camera_time=100000001)['eligible_for_calibration']

def test_b03_camera_geometry_and_raw_k_are_separate():
    raw = {'K': [[910,0,630],[0,926,360],[0,0,1]], 'resolution': [1280,720]}
    np.testing.assert_array_equal(c.render_k(raw), [[918,0,640],[0,918,360],[0,0,1]])
    assert raw['K'][0] == [910,0,630]
    np.testing.assert_array_equal(c.render_k({'K':[[800,0,301],[0,820,211],[0,0,1]],'resolution':[640,480]}),[[810,0,320],[0,810,240],[0,0,1]])

def test_stability_owns_tip_samples_and_rejects_nonfinite():
    s=c.Stability();tip=np.ones(3);s.add(0,dict.fromkeys(JOINTS,0.),tip);tip[:]=0
    assert s.history[-1][2].all()
    with pytest.raises(ValueError):s.add(1,dict.fromkeys(JOINTS,np.nan))


# Capture evidence batch

def test_legacy_inline_evidence_is_not_migrated_by_new_writes(tmp_path):
    from real2sim_builder.project import Project
    from real2sim_builder.files import write,read
    project=Project.create(tmp_path,'legacy')
    legacy={'images':[{'id':'legacy','runtime_baseline':{'runtime_profile':{'any':'original'},'custom':'retained'}}]}
    write(project.root/'input/evidence.yaml',legacy)
    assert project.evidence==legacy
    project.write_evidence(project.evidence)
    assert read(project.root/'input/evidence.yaml')==legacy

def test_safe_yaml_parser_retains_aliases_scalars_and_rejects_python_objects(tmp_path):
    from real2sim_builder.files import read,write
    path=tmp_path/'index.yaml'
    path.write_text("base: &b {flag: true, text: 'yes', count: 3, empty: null}\nother: *b\n")
    value=read(path);assert value['base']=={'flag':True,'text':'yes','count':3,'empty':None}
    write(path,value);assert read(path)==value
    path.write_text('!!python/object/apply:os.system ["echo prohibited"]')
    with pytest.raises(Exception):read(path)

def test_new_evidence_writes_use_the_existing_json_fastpath_and_keep_legacy_types(tmp_path,monkeypatch):
    import datetime
    from real2sim_builder.project import Project
    from real2sim_builder import files
    project=Project.create(tmp_path,'index')
    expected={'images':[],'note':'원본 텍스트·단위 보존','nested':{'empty':None,'boolean':True}}
    project.write_evidence(expected)
    with monkeypatch.context()as scoped:
        scoped.setattr(files.yaml,'load',lambda *a,**k:pytest.fail('Growing Capture index still needs YAML parsing'))
        assert project.read_evidence(resolve=False)==expected
    legacy={**expected,'legacy_date':datetime.date(2026,1,2)}
    project.write_evidence(legacy)
    assert project.read_evidence(resolve=False)==legacy

def selection(row):
    return {'path': row['path'], 'id': row['id']}

@pytest.mark.parametrize('origin', ['candidate', 'export'])
def test_referenced_capture_blocks_untouched_batch(project_with_captures, origin):
    project, workspace = project_with_captures
    rows = catalog(project.root)['snapshots']
    capture = Path(rows[0]['path'])
    if origin == 'candidate':
        Candidate.create(project, 'protected', pending_capture_selection=True)
        image_id = project.evidence['images'][0]['id']
        write(project.root / 'scratch/agent/protected/workspace/work/inputs/context.json', {'training_ids': [image_id]})
    else:
        write(project.root / 'exports/protected/provenance.json',
              {'input_signature': {'files': {str(capture / 'capture_manifest.yaml'): 'fixture-sha'}}})
    before = sha(project.root / 'input/evidence.yaml')
    with pytest.raises(ValueError, match='protected'):
        execute('session_remove_captures', dict(path=project.root, workspace=workspace,
                                               captures=list(map(selection, rows))))
    assert sha(project.root / 'input/evidence.yaml') == before
    assert all(Path(row['path']).is_dir() for row in rows)
    assert not (project.root / '_removed_captures').exists()

def test_missing_cleanup_only_removes_absent_directories(project_with_captures, tmp_path):
    project, workspace = project_with_captures
    first, second, third = catalog(project.root)['snapshots']
    evidence = project.read_evidence(resolve=False)
    for row in evidence['images'][:2]:
        prefix = Path(first['path']).relative_to(project.root)
        row['runtime_baseline_ref'] = {
            'schema': 'real2sim.runtime-baseline-ref/1', 'camera': row['camera'],
            'path': str(prefix / 'sim.png'), 'sha256': 'a' * 64,
            'pair_path': str(prefix / 'pair.json'), 'pair_sha256': 'b' * 64,
        }
    project.write_evidence(evidence)
    Path(first['path']).rename(tmp_path / 'externally_moved')
    Path(second['images']['side']).rename(tmp_path / 'externally_moved_side.png')
    bad = catalog(project.root)
    assert bad['snapshot_errors'] == []
    assert bad['missing_snapshots'] == [str(Path(first['path']))]
    clean = execute('session_remove_captures', dict(path=project.root, workspace=workspace, missing=True))
    assert clean['capture_removal']['count'] == 1 and clean['missing_snapshots'] == []
    assert clean['snapshot_errors'] == []
    assert clean['snapshots'] == [third]
    assert {r['id'] for r in project.evidence['capture_sessions']} == {'capture_002', 'capture_003'}
    assert len(project.evidence['images']) == 4 and Path(second['path']).is_dir()

@pytest.mark.parametrize('permanent', [False, True])
def test_removal_rolls_back_when_index_write_fails(project_with_captures, monkeypatch, permanent):
    project, workspace = project_with_captures
    rows = catalog(project.root)['snapshots']
    index = project.root / 'input/evidence.yaml'
    before = sha(index)

    def fail_write(self, data):
        raise OSError('injected index failure')

    monkeypatch.setattr(Project, 'write_evidence', fail_write)
    with pytest.raises(OSError, match='injected index failure'):
        execute('session_remove_captures', dict(path=project.root, workspace=workspace,
                                               captures=list(map(selection, rows)), permanent=permanent))
    assert sha(index) == before and all(Path(row['path']).is_dir() for row in rows)


# Capture render timing

def test_worker_live_timing_survives_ppm_transport(tmp_path, monkeypatch):
    from robot_learning_workbench.robot import scene_render, pose_render, render_worker
    identity = {'scene_id':'fixture','revision':'test'}
    view = SimpleNamespace(identity=identity, render_type='native',simulation_mode='pose')
    monkeypatch.setattr(scene_render, 'SceneView', lambda *args, explicit: view)
    atomic_json(tmp_path / 'config.json', dict(engine='mujoco', scene='unused',
        settings='unused', mapping={}, identity=identity))
    atomic_json(tmp_path / 'latest.json', dict(id='live_1', q=[0.] * 6,
        requested_ns=time.monotonic_ns()))
    requests = []

    class Renderer:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def render(self, q):
            requests.append(list(q))
            if len(requests) == 1:
                # Arrival during a live render, not a new worker or parallel engine.
                atomic_json(tmp_path / 'latest.json', dict(id='live_2', q=q,
                    requested_ns=time.monotonic_ns()))
            else:
                (tmp_path / 'stop').touch()
            return dict(images={n:np.full((48,64,3),90,np.uint8) for n in ('side','wrist')},
                measured_q_rad=q, applied_sim_joint_rad=q, scene_identity=identity,
                sim_timestamp={'monotonic_ns':time.monotonic_ns()}, render_ms=0.)

    monkeypatch.setattr(pose_render, 'create_pose_renderer', lambda *args: Renderer())
    render_worker.run(tmp_path)
    raw = json.loads((tmp_path / 'live-result.json').read_text())
    assert raw['id'] == 'live_2'
    times = raw['render_transport_times_ns']
    assert times['requested'] <= times['request_read'] <= times['render_started'] <= times['render_completed'] <= times['result_ready']
    assert times['previous_job']['id'] == 'live_1'
    assert times['previous_job']['render_started'] <= times['requested'] <= times['previous_job']['render_completed']
    for camera in ('side','wrist'):
        row = times['ppm'][camera]
        assert times['render_completed'] <= row['encode_started'] <= row['encoded'] <= times['result_ready']
    owner = RenderProcess.__new__(RenderProcess)
    owner.root = tmp_path
    assert owner._read('live-result.json', previous_id='live_2') is None
    live = owner._read('live-result.json')
    times = live['render_transport_times_ns']
    assert times['result_ready'] <= times['parent_read_started'] <= times['parent_verified']
    assert all(np.array_equal(image, np.full((48,64,3),90,np.uint8)) for image in live['images'].values())
    live_meta = json.loads((tmp_path / 'live-result.json').read_text())
    atomic_json(tmp_path / 'live-result.json', {**live_meta, 'generation': live_meta['generation'] + 2})
    assert owner._read('live-result.json') is None
    atomic_json(tmp_path / 'live-result.json', live_meta)
    rgb = Path(live_meta['files']['side']['path'])
    rgb.write_bytes(rgb.read_bytes()[:-1])
    assert owner._read('live-result.json') is None


# Capture storage performance

def test_json_capture_manifest_uses_json_parser_even_with_yaml_extension(tmp_path,monkeypatch):
    path=tmp_path/'capture_manifest.yaml'
    expected={'joint_mapping':{'values':[1.0,1e-20,None,True],'id':'yes'},'schema':'real2sim.snapshot/1'}
    path.write_text(json.dumps(expected))
    monkeypatch.setattr(files.yaml,'safe_load',lambda *_:pytest.fail('Capture JSON was needlessly parsed as YAML'))
    assert files.read(path)==expected

def test_yaml_block_and_flow_configuration_remain_supported(tmp_path):
    for text in ['role: follower\nids: [1, 2]\n','{role: follower, ids: [1, 2]}\n']:
        path=tmp_path/'settings.yaml';path.write_text(text)
        assert files.read(path)=={'role':'follower','ids':[1,2]}

def test_paired_capture_uses_fast_lossless_png_for_generated_diagnostics(tmp_path,monkeypatch):
    import numpy as np
    from pathlib import Path
    from PIL import Image
    from robot_learning_workbench.robot.pairs import write_pair
    from robot_learning_workbench.data.native import atomic_json
    root=tmp_path/'shot';root.mkdir();rgb=np.full((48,64,3),90,np.uint8)
    for camera in('side','wrist'):Image.fromarray(rgb).save(root/(camera+'.png'))
    atomic_json(root/'metadata.json',{'files':{},'images':[{'camera':n,'path':n+'.png'}for n in('side','wrist')]})
    manifest={'project_id':'test','snapshots':[{'path':'.'}]};pending={'sample':{'q_measured':[0.]*6,'timestamp_ns':1},'quality':[]}
    rendered={'images':dict.fromkeys(('side','wrist'),rgb),'measured_q_rad':[0.]*6,'applied_sim_joint_rad':[0.]*6,'scene_identity':{'scene_id':'fixture','revision':'initial'}}
    options=[];save=Image.Image.save
    def encode(image,path,*args,**kwargs):options.append((Path(path),kwargs.get('compress_level',6)));return save(image,path,*args,**kwargs)
    monkeypatch.setattr(Image.Image,'save',encode)
    write_pair(root,manifest,pending,rendered)
    assert len(options)==8 and all(level==1 for _,level in options),'Pair diagnostics still use slow default PNG compression'
    assert np.array_equal(np.asarray(Image.open(root/'comparison/side/side_by_side.png')),np.concatenate([rgb,rgb],axis=1))


# Deferred pair diagnostics

def test_deferred_comparisons_keep_metrics_and_leave_originals_unchanged(tmp_path):
    import json
    root,real,sim=pair_fixture(tmp_path)
    pair=json.loads((root/'pair.json').read_text())
    assert pair['comparison_images']['status']=='DEFERRED'
    assert all({'mae','rmse','edge_iou'}<=set(row)for row in pair['comparison'].values())
    assert len(list(root.rglob('*.png')))==4
    before={str(p.relative_to(root)):file_sha256(p)for p in root.rglob('*')if p.is_file()}
    paths=pairs.render_comparisons(root,tmp_path/'derived')
    assert len(paths)==6
    assert np.array_equal(np.asarray(Image.open(tmp_path/'derived/side/overlay.png')),np.rint((real.astype(float)+sim)/2).astype(np.uint8))
    assert before=={str(p.relative_to(root)):file_sha256(p)for p in root.rglob('*')if p.is_file()}

def test_deferred_comparisons_reject_changed_source_and_capture_destination(tmp_path):
    root,_,_=pair_fixture(tmp_path)
    with pytest.raises(ValueError,match='original|outside|immutable'):
        pairs.render_comparisons(root,root/'bad')
    path=root/'sim_side.png';path.write_bytes(b'changed')
    with pytest.raises(ValueError,match='changed|hash'):
        pairs.render_comparisons(root,tmp_path/'derived')

def test_pair_is_separate_from_raw_metadata(tmp_path):
    import json
    root,_,_=pair_fixture(tmp_path)
    assert set(json.loads((root/'metadata.json').read_text())['files'])=={'side.png','wrist.png'}
    assert (root/'pair-manifest.json').is_file()


# Live capture

def test_capture_writer_reuses_builder_reader_and_preserves_model_and_measurements(tmp_path):
    _,mapper=bound('follower')
    from robot_learning_workbench.robot.calibration import JOINTS
    samples=[{'id':'sample1','timestamp_ns':100,'q_measured':[0.]*6,'images':[],'joint_skew_ns':0,'command_applied':False}]
    images={'side':np.repeat((np.indices((480,640)).sum(0)%2*255).astype(np.uint8)[:,:,None],3,axis=2),'wrist':np.full((480,640,3),17,np.uint8)}
    source=tmp_path/'source';source.mkdir();model=source/'robot.urdf'
    # A fixture with exact six-joint unit declarations, no external mesh deps.
    model.write_text('<robot name="fixture">'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    mapping={'joint_order':list(JOINTS),'description':'controlled fixture; no robot approval'}
    output=tmp_path/'capture'
    capture.save_session(output,model=model,mapping=mapping,samples=samples,images=[images],metadata={'hardware_connected':False})
    from real2sim_builder.capture import load_session
    m,rows,_=load_session(output)
    assert rows[0]['q_measured']==[0.]*6 and rows[0]['command_applied'] is False
    assert len(rows[0]['images'])==2 and m['clock']['hardware_synchronized'] is False
    assert rows[0]['images'][0]['blur_variance']>10 and rows[0]['images'][1]['blur_variance']==0
    assert model.read_bytes()==(output/m['robot']['path']).read_bytes()
    assert samples[0]['images']==[]
    with pytest.raises(FileExistsError):capture.save_session(output,model=model,mapping=mapping,samples=samples,images=[images],metadata={})

def test_capture_rejects_metadata_that_relabels_measured_data(tmp_path):
    from robot_learning_workbench.robot.calibration import JOINTS
    model=tmp_path/'robot.urdf';model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    with pytest.raises(ValueError,match='reserved'):
        capture.save_session(tmp_path/'bad',model=model,mapping={},samples=[{'id':'s','timestamp_ns':1,'q_measured':[0.]*6}],images=[{n:np.zeros((480,640,3),np.uint8)for n in ('side','wrist')}],metadata={'q_measured_source':'policy_prediction'})

def test_capture_completion_is_not_public_during_reader_validation(tmp_path,monkeypatch):
    from real2sim_builder import capture as reader
    from robot_learning_workbench.robot.calibration import JOINTS
    model=tmp_path/'robot.urdf';model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    output=tmp_path/'capture';load=reader.load_session
    def validate(staging):
        assert not (output/'COMPLETE').exists()
        return load(staging)
    monkeypatch.setattr(reader,'load_session',validate)
    capture.save_session(output,model=model,mapping={},samples=[{'id':'s','timestamp_ns':1,'q_measured':[0.]*6}],images=[{n:np.zeros((480,640,3),np.uint8)for n in ('side','wrist')}],metadata={})
    assert (output/'COMPLETE').is_file() and not (output/'.pending').exists()

def test_scene_bound_capture_imports_into_new_builder_without_approving_calibration(tmp_path):
    from scene_contract.package import load_scene
    from robot_learning_workbench.robot.calibration import mapper_from_scene
    from real2sim_builder.capture import import_session
    from real2sim_builder.project import Project
    from authoring_fixture import observation_recipe
    _, _, recipe = observation_recipe(tmp_path)
    scene = load_scene(Path(recipe['inputs']['scene']))
    mapper=mapper_from_scene(scene,'follower_mapping',role='follower',phase='device_observation')
    from scene_contract.so101 import execution_urdf
    model=execution_urdf(scene)
    output=tmp_path/'capture'
    capture.save_session(output,model=model,mapping=mapper.metadata(),samples=[{'id':'s','timestamp_ns':1,'q_measured':[0.]*6}],images=[{n:np.zeros((480,640,3),np.uint8)for n in ('side','wrist')}],metadata={},scene=scene)
    project=Project.create(tmp_path/'projects','Capture import')
    import_session(project,output)
    assert project.scene['robot_model']['mapping_verified'] is False
    assert len(project.scene['cameras'])==2
    assert all(c['calibration_quality']['physical_verified'] is False for c in project.scene['cameras'])


# Scene materials transaction

@pytest.fixture
def project(tmp_path):
    project = Project.create(tmp_path / "scenes", "Synthetic materials")
    evidence = project.read_evidence(resolve=False)
    evidence["notes"] = ["Existing Evidence must survive registration and failure"]
    project.write_evidence(evidence)
    return project

@pytest.fixture
def observation():
    frozen_ns = 10_000_000_000
    packets = {}
    for index, name in enumerate(("side", "wrist")):
        end_ns = frozen_ns - (30 + index * 5) * 1_000_000
        packets[name] = {
            "rgb": np.full((480, 640, 3), 40 + index * 80, np.uint8),
            "sequence": 11 + index,
            "read_start": {"monotonic_ns": end_ns - 2_000_000, "unix_ns": 1_800_000_000_000_000_000 + end_ns - 2_000_000},
            "read_end": {"monotonic_ns": end_ns, "unix_ns": 1_800_000_000_000_000_000 + end_ns},
        }
    request = {"requested_ns": frozen_ns - 20_000_000,
               "received_ns": frozen_ns - 10_000_000, "observed_ns": frozen_ns}
    return frozen_ns, packets, request

def _observation_root(project):
    return project.root / "input" / "observations" / "synthetic_session" / "observation_one"

def _saved_originals(root):
    return {name: (root / name).read_bytes() for name in ("side.png", "wrist.png", "observation.json")}

def _assert_registered(project, row):
    evidence = files.read(project.root / "input" / "evidence.yaml")
    root = Path(row["path"])
    assert evidence["notes"] == ["Existing Evidence must survive registration and failure"]
    assert len(evidence["images"]) == 2 and len(evidence["documents"]) == 1
    assert {image["camera"] for image in evidence["images"]} == {"side", "wrist"}
    for image in evidence["images"]:
        path = project.root / image["path"]
        assert path == root / (image["camera"] + ".png")
        assert image["sha256"] == files.sha(path)
        assert image["resolution"] == [640, 480]
        assert image["eligible"] is False
    document = evidence["documents"][0]
    assert project.root / document["path"] == root / "observation.json"
    assert document["sha256"] == files.sha(root / "observation.json")
    assert document["role"] == "unbound_sdk_camera_observation"
    assert not list((project.root / "input" / "scene_photos").rglob("*.png"))

def test_material_registration_uses_one_unresolved_read_and_one_complete_evidence_write(project, observation, monkeypatch):
    frozen_ns, packets, _ = observation
    reads, writes = [], []
    real_read, real_write = project.read_evidence, project.write_evidence

    def read_evidence(*, resolve=True):
        reads.append(resolve)
        return real_read(resolve=resolve)

    def write_evidence(data):
        writes.append(copy.deepcopy(data))
        return real_write(data)

    monkeypatch.setattr(project, "read_evidence", read_evidence)
    monkeypatch.setattr(project, "write_evidence", write_evidence)

    row = scene_observation.save_materials(project, "synthetic_session", "observation_one", packets, None, now_ns=frozen_ns)

    assert reads == [False], "One observation expanded or repeatedly parsed the Evidence index"
    assert len(writes) == 1, "Side/Wrist images and their document were published separately"
    assert len(writes[0]["images"]) == 2 and len(writes[0]["documents"]) == 1
    _assert_registered(project, row)

def test_material_pngs_are_registered_in_place_without_scene_photo_duplicates(project, observation):
    frozen_ns, packets, _ = observation

    row = scene_observation.save_materials(project, "synthetic_session", "observation_one", packets, None, now_ns=frozen_ns)

    root = _observation_root(project)
    assert Path(row["path"]) == root
    assert {name: Path(path) for name, path in row["images"].items()} == {name: root / (name + ".png") for name in packets}
    for name, packet in packets.items():
        with Image.open(root / (name + ".png")) as image:
            np.testing.assert_array_equal(np.asarray(image), packet["rgb"])
    _assert_registered(project, row)

@pytest.mark.parametrize("with_request", [False, True])
def test_repeated_completed_observation_reuses_originals_without_duplicate_evidence(project, observation, with_request):
    frozen_ns, packets, request = observation
    kwargs = {"now_ns": frozen_ns, **({"request": request} if with_request else {})}
    first = scene_observation.save_materials(project, "synthetic_session", "observation_one", packets, None, **kwargs)
    originals = _saved_originals(Path(first["path"]))
    evidence_bytes = (project.root / "input" / "evidence.yaml").read_bytes()

    second = scene_observation.save_materials(project, "synthetic_session", "observation_one", packets, None, **kwargs)

    assert (second["id"], second["path"], second["images"]) == (first["id"], first["path"], first["images"])
    assert _saved_originals(Path(second["path"])) == originals
    assert (project.root / "input" / "evidence.yaml").read_bytes() == evidence_bytes
    _assert_registered(project, second)

@pytest.mark.parametrize("changed", ["pixels", "request"])
def test_existing_observation_key_rejects_different_original_inputs(project, observation, changed):
    frozen_ns, packets, request = observation
    row = scene_observation.save_materials(project, "synthetic_session", "observation_one", packets, None, now_ns=frozen_ns, request=request)
    originals = _saved_originals(Path(row["path"]))
    evidence_bytes = (project.root / "input" / "evidence.yaml").read_bytes()
    changed_packets, changed_request = copy.deepcopy(packets), copy.deepcopy(request)
    if changed == "pixels":
        changed_packets["side"]["rgb"][0, 0, 0] ^= 1
    else:
        changed_request["requested_ns"] -= 1_000_000

    with pytest.raises(ValueError):
        scene_observation.save_materials(project, "synthetic_session", "observation_one", changed_packets, None, now_ns=frozen_ns, request=changed_request)

    assert _saved_originals(Path(row["path"])) == originals
    assert (project.root / "input" / "evidence.yaml").read_bytes() == evidence_bytes

@pytest.mark.parametrize("camera", ["side", "wrist"])
def test_camera_frame_received_after_requested_instant_is_rejected(project, observation, camera):
    frozen_ns, packets, request = observation
    # Fresh at observation time, but too late to represent the requested instant.
    end_ns = request["requested_ns"] + 1_000_000
    packets[camera]["read_start"]["monotonic_ns"] = end_ns - 500_000
    packets[camera]["read_end"]["monotonic_ns"] = end_ns
    evidence_bytes = (project.root / "input" / "evidence.yaml").read_bytes()

    with pytest.raises(ValueError):
        scene_observation.save_materials(project, "synthetic_session", "observation_one", packets, None, now_ns=frozen_ns, request=request)

    assert not _observation_root(project).exists()
    assert (project.root / "input" / "evidence.yaml").read_bytes() == evidence_bytes

def test_deferred_writer_uses_frozen_observation_time_and_preserves_request_without_model_state(project, observation, monkeypatch):
    frozen_ns, packets, request = observation
    monkeypatch.setattr(scene_observation.time, "monotonic_ns", lambda: frozen_ns + 5_000_000_000)

    row = scene_observation.save_materials(project, "synthetic_session", "observation_one", packets, None, now_ns=frozen_ns, request=request)

    record = files.read(Path(row["path"]) / "observation.json")
    assert all(record["capture_request"][key] == value for key, value in request.items())
    for name, packet in packets.items():
        assert record["camera_timing"][name]["read_end"] == packet["read_end"]
        assert packet["read_end"]["monotonic_ns"] <= record["capture_request"]["requested_ns"]
    assert row["q_measured"] == []
    assert record["model_state"] is None and record["action"] is None
    assert record.get("q_measured") in (None, [])
    assert record["eligible_for_calibration"] is False
    _assert_registered(project, row)

def test_failed_atomic_evidence_write_preserves_sealed_originals_for_explicit_retry(project, observation, monkeypatch):
    frozen_ns, packets, _ = observation
    evidence_path = project.root / "input" / "evidence.yaml"
    before = evidence_path.read_bytes()
    real_replace = files.os.replace

    def fail_evidence_replace(source, destination):
        if Path(destination) == evidence_path:
            raise OSError("injected Evidence write failure")
        return real_replace(source, destination)

    with monkeypatch.context() as scoped:
        scoped.setattr(files.os, "replace", fail_evidence_replace)
        with pytest.raises(OSError, match="injected Evidence write failure"):
            scene_observation.save_materials(project, "synthetic_session", "observation_one", packets, None, now_ns=frozen_ns)

    root = _observation_root(project)
    originals = _saved_originals(root)
    assert (root / "COMPLETE").is_file(), "Registration failure left the original observation unsealed"
    assert evidence_path.read_bytes() == before
    for name, packet in packets.items():
        with Image.open(root / (name + ".png")) as image:
            np.testing.assert_array_equal(np.asarray(image), packet["rgb"])

    # Retry through a newly opened Project, without any in-memory recovery state.
    reopened = Project(project.root)
    row = scene_observation.save_materials(reopened, "synthetic_session", "observation_one", packets, None, now_ns=frozen_ns)

    assert _saved_originals(root) == originals
    _assert_registered(reopened, row)


# Scene observation

def test_camera_only_material_capture_owns_original_rgb_without_robot_state(tmp_path):
    from robot_learning_workbench.robot.scene_observation import save_materials
    project=Project.create(tmp_path,'Camera Scene');now=time.monotonic_ns()
    packets={name:{'rgb':np.zeros((480,640,3),np.uint8),'sequence':3,'read_start':{'monotonic_ns':now-1000000,'unix_ns':time.time_ns()},'read_end':{'monotonic_ns':now,'unix_ns':time.time_ns()}}for name in('side','wrist')}
    row=save_materials(project,'run_one','shot_one',packets,None,now_ns=now)
    assert row['path']==str(project.root/'input/observations/run_one/shot_one')
    assert row['q_measured']==[]and row['images'].keys()=={'side','wrist'}
    record=read(row['path']+'/observation.json');assert record['model_state']is None and record['action']is None and not record['eligible_for_calibration']
    assert len(project.evidence['images'])==2 and len(project.evidence['documents'])==1
    from robot_learning_workbench.ui.session_operations import catalog
    saved=catalog(project.root)['snapshots']
    assert len(saved)==1 and saved[0]['id']==row['id']and saved[0]['unix_ns']==row['unix_ns']
    assert saved[0]['q_measured']==[]and all(__import__('pathlib').Path(p).is_file()for p in saved[0]['images'].values())
    packets['wrist']['read_end']['monotonic_ns']-=300000000
    with pytest.raises(ValueError,match='stale|skew'):save_materials(project,'run_one','shot_two',packets,None,now_ns=now)

def test_raw_sdk_observer_has_no_motor_write_or_precision_requirement(tmp_path):
    from robot_learning_workbench.robot.scene_observation import SDKObservation
    from robot_learning_workbench.robot.calibration import JOINTS
    class Bus:
        port='/fixture/port';motors={n:SimpleNamespace(id=i+1)for i,n in enumerate(JOINTS)}
        def sync_read(self,register,normalize):assert register=='Present_Position'and not normalize;return {n:2048 for n in JOINTS}
        def _normalize(self,values):pytest.fail('RAW-only observation')
    device=SimpleNamespace(bus=Bus());o=SDKObservation(device,{'role':'follower'},tmp_path/'cal.json');o.connected=True
    raw,interval=o.read();assert raw==o.last_raw==dict.fromkeys(JOINTS,2048)
    assert not hasattr(o,'send')and not hasattr(o,'activate')

@pytest.mark.parametrize('wrist',[0,'/dev/video0'])
def test_camera_only_session_rejects_index_and_device_alias(tmp_path,monkeypatch,wrist):
    from pathlib import Path
    from robot_learning_workbench.robot import scene_observation
    from robot_learning_workbench.robot.devices import CameraReader

    alias=tmp_path/'camera-by-id'
    alias.symlink_to(Path('/dev/video0'))
    settings={'width':640,'height':480,'fps':30}
    config={'cameras':{'side':{**settings,'index_or_path':str(alias)},
                       'wrist':{**settings,'index_or_path':wrist}}}
    plan=SimpleNamespace(input_documents={'camera_config':config})
    monkeypatch.setattr(CameraReader,'from_config',lambda _ : object())
    with pytest.raises(ValueError,match='distinct cameras'):
        scene_observation.construct(plan)


@pytest.mark.parametrize('width', [600, 900])
@pytest.mark.parametrize('counts,stable', [(15,False), (10,True)])
def test_gripper_stability_independent_of_range_and_click(width,counts,stable):
    from scene_contract.so101 import fit_joint, review_joint, PrecisionMapper, SCHEMA
    joints = {}
    for name in JOINTS:
        spec = dict(resolution=4096, calibration_hash='fixture',
                    mode='RANGE_0_100' if name=='gripper' else 'DEGREES', apply_drive_mode=False,
                    calibration=dict(range_min=2047, range_max=2047+width, drive_mode=0))
        ref = dict(joint=name, raw=2047, angle_rad=0., split='train', calibration_hash='fixture')
        joints[name] = review_joint(fit_joint([ref], spec, name, [-1.,2.], 'encoder_zero'))
    mapper = PrecisionMapper(dict(schema=SCHEMA, joints=joints))
    history = []
    live = c.Stability()
    for index in range(7):
        raw = dict(dict.fromkeys(JOINTS,2047), gripper=2347+index%2*counts)
        q = mapper.raw_to_observation(raw)
        t = index*100_000_000
        live.add(t,q)
        history.append(dict(timestamp_ns=t, raw=raw, q_measured=list(q.values())))
    result = live.assess()
    assert result == live.at_click(history)
    assert result['stable'] is stable
    assert result['joint_span_deg']['gripper'] == pytest.approx(counts*360/4095)
    assert result['failed_joints'] == ([] if stable else ['gripper'])
    assert 'gripper_span_percentage_points' not in result
    with pytest.raises(ValueError,match='q_measured'):
        live.at_click([{'timestamp_ns':0, 'raw':raw}])


@pytest.mark.parametrize('axis', ['elbow_flex','gripper'])
@pytest.mark.parametrize('lo,hi,stable', [(0.,1.,True),(30.,31.,True),(0.,1.00001,False),(-.6,.6,False)])
def test_stability_peak_to_peak_radians(axis, lo, hi, stable):
    stability = c.Stability()
    assert not stability.assess()['stable']
    for i, angle in enumerate(np.linspace(lo,hi,7)):
        stability.add(i*100_000_000, {**dict.fromkeys(JOINTS,0.),axis:np.deg2rad(angle)})
    result = stability.assess()
    assert result['stable'] is stable
    assert result['joint_span_deg'][axis] == pytest.approx(hi-lo)
    assert result['failed_joints'] == ([] if stable else [axis])
    with pytest.raises(ValueError,match='increase'):
        stability.add(500_000_000, np.zeros(6))


def test_partial_calibration_cannot_grant_six_axis_stability():
    from types import SimpleNamespace
    mapper = SimpleNamespace(profile=dict(joints=dict.fromkeys(JOINTS[:-1])))
    stability = c.Stability.for_device(SimpleNamespace(precision_mapper=mapper))
    history = [dict(timestamp_ns=i*100_000_000, q_measured=[.1]*6) for i in range(7)]
    for row in history:
        stability.add(row['timestamp_ns'], row['q_measured'])
    result = stability.assess()
    assert not result['stable'] and result == stability.at_click(history)
    assert 'gripper' in c.stability_reason(result) and '누락' in c.stability_reason(result)
