import copy
import numpy as np
import pytest

from real2sim_builder.candidate import Candidate
from real2sim_builder.files import read, sha
from real2sim_builder.scene import value




def test_shared_optical_pose_constraints():
    from real2sim_builder.editing import preserve_alignment
    from real2sim_builder.scene import empty
    src=empty('pair');T=np.eye(4).tolist()
    for name,frame in [('side','world'),('wrist','robot_link_optical')]:
        src['cameras'].append({'id':name,'frame':frame,'pose':value(T,'estimated')})
    src['cameras'][1]['optical_pose_bounds']={'nominal_link_to_sensor':copy.deepcopy(T),'translation_m':.003,
        'rotation_rad':.02,'provenance':'measured','evidence':['synthetic optical tolerance fixture']}
    scene=copy.deepcopy(src)
    for cam in scene['cameras']:cam['pose']['value'][0][3]=.001
    preserve_alignment(src,scene)
    scene['view_registrations']={'q1':{'camera':'wrist','T_world_camera':T}}
    with pytest.raises(ValueError,match='independent sensor'):preserve_alignment(src,scene)
    scene.pop('view_registrations')
    scene['cameras'][1]['pose']['value'][0][3]=.03
    with pytest.raises(ValueError,match='CALIBRATION_CONFLICT'):preserve_alignment(src,scene)


def test_refit_accepts_uncalibrated_wrist_estimate_without_altering_fixed_link():
    from real2sim_builder.editing import preserve_alignment
    from real2sim_builder.scene import empty

    source = empty('unmeasured')
    source['cameras'].append({'id': 'wrist', 'frame': 'robot_link_optical',
                              'pose': value(np.eye(4).tolist(), 'estimated')})
    proposal = copy.deepcopy(source)
    camera = proposal['cameras'][0]
    camera['pose']['value'][0][3] = .012
    with pytest.raises(ValueError, match='optical tolerance'):
        preserve_alignment(source, proposal)
    camera['pose']['evidence'] = ['Wrist RGB at two measured q with matched gripper points']
    preserve_alignment(source, proposal)
    camera['frame'] = 'robot_link_alternative'
    with pytest.raises(ValueError, match='immutable'):
        preserve_alignment(source, proposal)
    camera['frame'] = 'robot_link_optical'
    source['cameras'][0]['pose']['provenance'] = 'calibrated'
    with pytest.raises(ValueError, match='Protected'):
        preserve_alignment(source, proposal)




def test_unseen_rendered_object_keeps_a_comparable_baseline():
    from real2sim_builder.automation import fitting_scores
    image = {
        'image_id': 'side_1', 'split': 'train', 'resolution': [640, 480],
        'mae': .1, 'rmse': .2, 'edge_iou': .3,
        'objects': [{'object_id': 'block', 'iou': 0., 'center_error_px': None}],
    }
    baseline = fitting_scores({'images': [image]})
    assert list(baseline.values())[0][-2:] == [1., 800.]
    assert image['objects'][0]['center_error_px'] is None




def test_alignment_edit_and_native_export_reject_alternate_geometry(tmp_path):
    from test_refit_capture_selection import _fixture
    from real2sim_builder.export import export_revision,ExportError
    from real2sim_builder.files import write
    p,package,identity,_=_fixture(tmp_path,source_robot=True)
    c=Candidate.create(p,'frozen',source_scene=p.scene,
                       source_revision={'identity':identity, 'path':package.relative_to(p.root).as_posix()})
    source=c.scene
    obj=next(o for o in source['objects'] if o['role']=='manipulable_object')
    for field in ('scale','vertices','collision'):
        with pytest.raises(ValueError,match='RECONSTRUCTION_REVIEW'):
            c.edit([{'op':'update_pose','id':obj['id'],'value':obj['pose']['value'],field:2}])
    write(c.root/'metrics.json',{'passed':False,'input_signature':p.signature(c.scene)})
    with pytest.raises(ExportError):
        export_revision(p,candidate=c.name,destination=p.root/'exports/substitute',allow_unvalidated=True,
                        mujoco_robot_asset=p.root/'input/model.urdf')
    out=p.root/'exports/review'
    export_revision(p,candidate=c.name,destination=out,allow_unvalidated=True)
    reloaded=read(out/'authored_scene.json')
    assert reloaded['objects']==source['objects'] and reloaded['robot_model']['model_sha256']==source['robot_model']['model_sha256']


def test_archived_candidate_reuses_saved_scene_and_sealed_capture(tmp_path):
    from test_capture_sensor_contract import _robot, _write_snapshot, _existing_scene, _source_hashes
    from real2sim_builder.automation import initial_alignment_source
    from real2sim_builder.capture import import_snapshots, load_snapshots
    from real2sim_builder.editing import apply
    from real2sim_builder.files import write
    from real2sim_builder.project import Project

    model, mapper = _robot(tmp_path)
    raw = _write_snapshot(tmp_path, model, mapper, paired=False, bound=False)
    project = Project.create(tmp_path / 'projects', 'saved scene')
    layout = load_snapshots(raw)[0]['scene_state_id']
    _existing_scene(project, model, mapper, layout)
    scene = apply(project.scene, [{'op': 'add_object', 'id': 'fixture',
                                   'dimensions': [.1, .2, .3]}], project.root)
    project.save_scene(scene)
    import_snapshots(project, raw)
    source = Candidate.create(project, 'archived')
    write(source.root / 'reconstruction.json', {'pipeline': 'simfoundry/1'})
    before = _source_hashes(source.root), _source_hashes(raw)
    measurements = {im['id']: im['q_measured'] for im in project.evidence['images']}
    snapshot = project.evidence['images'][0]['snapshot_id']

    scene, revision, images = initial_alignment_source(project, source.name, [snapshot], layout)
    assert revision['execution'] == 'saved_scene'
    assert scene['objects'] == source.scene['objects']
    assert scene['cameras'] == source.scene['cameras']
    assert {im['id']: im['q_measured'] for im in images} == measurements
    assert before == (_source_hashes(source.root), _source_hashes(raw))


def test_alignment_can_apply_only_a_registered_agent_remodel(tmp_path):
    from test_object_assets import asset_fixture
    from real2sim_builder.agent_workspace import compile_scene
    from real2sim_builder.automation import retain_fitting
    from real2sim_builder.editing import apply
    from real2sim_builder.files import write
    from real2sim_builder.object_assets import instance_operation, register_object_asset
    from real2sim_builder.project import Project
    from real2sim_builder.scene import empty

    project = Project.create(tmp_path / 'projects', 'remodel')
    original = register_object_asset(project, asset_fixture(tmp_path / 'original'), asset_id='item')
    scene = apply(empty('remodel'), [instance_operation(project, original['manifest'], 'item',
                                                    pose=np.eye(4).tolist())], project.root)
    candidate = Candidate.create(project, 'draft', source_scene=scene, source_revision={'identity': {}})
    second = asset_fixture(tmp_path / 'replacement')
    from pxr import Usd, UsdGeom
    stage = Usd.Stage.Open(str(second))
    mesh = next(UsdGeom.Mesh(prim) for prim in stage.Traverse() if prim.IsA(UsdGeom.Mesh))
    mesh.CreateDisplayColorAttr([(0.8, 0.2, 0.1)])
    stage.GetRootLayer().Save()
    proposal = register_object_asset(project, second, asset_id='item', generation_id='review_test')
    original_sha = sha(project.root / original['manifest'])
    operation = instance_operation(project, proposal['manifest'], 'item')
    operation['op'] = 'use_object_asset'
    with pytest.raises(ValueError, match='RECONSTRUCTION_REVIEW'):
        candidate.edit([operation])

    def checkpoint(error, best=None):
        write(candidate.root / 'metrics.json', {
            'images': [{'image_id': 'side', 'split': 'train', 'mae': error, 'rmse': error, 'edge_iou': .8}],
            'input_signature': project.signature(candidate.scene),
        })
        return retain_fitting(candidate, best, {'status': 'DRAFT_READY'})

    base = checkpoint(.3)
    work = candidate.root / 'workspace/work'
    work.mkdir(parents=True)
    source = work / 'wrist-free-object.usda'
    source.write_bytes(second.read_bytes())
    (work / 'texture.png').write_bytes((second.parent / 'texture.png').read_bytes())
    submission = work / 'submission.json'
    write(submission, {'scene': scene, 'assets': {'item': {'usda': source.name}}})
    draft, _, receipts = compile_scene(project, scene, submission, {}, {'text': ''})
    write(candidate.root / 'modeling/results.json', {'history': receipts})
    candidate.save(draft)
    assert candidate.scene['objects'][0]['object_asset'] != scene['objects'][0]['object_asset']
    assert candidate.scene['objects'][0]['pose'] == scene['objects'][0]['pose']
    assert checkpoint(.4, base) == base
    improved = checkpoint(.2, base)
    assert improved != base
    assert read(base / 'scene.yaml') == scene
    assert read(improved / 'scene.yaml') == candidate.scene
    assert sha(project.root / original['manifest']) == original_sha
