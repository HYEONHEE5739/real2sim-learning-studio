"""Advanced Codex/source-refit contracts retained alongside the default staged pipeline."""
import copy
import numpy as np
import pytest
from real2sim_builder.project import Project
from real2sim_builder.candidate import Candidate
from real2sim_builder.files import read,sha
from test_builder_export import legacy_scene


def test_partial_measured_asset_constraints_survive_geometry_estimation():
    from real2sim_builder.authoring import geometry_specs
    from real2sim_builder.scene import value
    scene=legacy_scene();paper=scene['objects'][1];paper['id']='paper'
    paper['dimensions']=value([.147,.151,.00015],'estimated',['render thickness'])
    paper['dimensions']['constraints']=value([.147,.151,None],'measured',['user outer border measurement'])
    specs=geometry_specs({'objects':{'paper':{'role':'workspace'}}},scene)
    measured=next(r for r in specs if r['id']=='paper')
    assert measured['dimensions_m']==[.147,.151,None]and measured['provenance']=='measured'
    with pytest.raises(ValueError,match='conflict'):
        geometry_specs({'objects':{'paper':{'geometry':{'kind':'box','dimensions_m':[.15,.15,.001],'provenance':'estimated'}}}},scene)


def test_default_reconstruction_dispatches_agent_without_model_worker(tmp_path,monkeypatch):
    from real2sim_builder import automation
    from real2sim_builder.project import Project
    project=Project.create(tmp_path/'scenes','scene-agent')
    called=[]
    def agent(project,**options):
        called.append(options)
        return {'status':'WAITING_FOR_CODEX_ANALYSIS'}
    monkeypatch.setattr(automation,'run_scene_agent',agent)
    assert not hasattr(automation,'_run_stage_pipeline')
    assert automation.reconstruct(project,candidate='fresh',config={'runtimes':{'da3':{'unusable':True}}})['status']=='WAITING_FOR_CODEX_ANALYSIS'
    assert called[0]['config']['agent_real2sim'] is True
    assert called[0]['config']['agent_real2sim'] is True
    assert 'runtimes' not in called[0]['config']


def test_agent_reconstruction_renders_and_reopens_native_package(tmp_path, monkeypatch):
    from dataclasses import asdict
    from real2sim_builder import agent_workspace, automation
    from real2sim_builder.export import verify_package
    from test_agent_workspace import scene_prepare_fixture

    project, _, captures=scene_prepare_fixture(tmp_path,'agent-review')
    scene=project.scene
    cameras=scene['cameras']
    project.save_scene({**scene, 'cameras': []})
    original=sha(project.root/'working/current_scene.yaml')
    def submit(owner, work, attempt, deadline, *, continuation):
        from real2sim_builder.files import write
        draft = read(work/'inputs/scene.json')
        draft['cameras'] = [{**camera, **{
            key: {**camera[key], 'provenance': 'estimated'} for key in ('pose', 'K', 'distortion')
        }} for camera in cameras]
        draft['objects'][1]['physics']['mass_kg'] = {
            'value': .05, 'provenance': 'estimated', 'evidence': ['Synthetic test estimate']}
        write(work/'submission.json', {'scene': draft})

    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    report=automation.reconstruct(project,candidate='draft',scene_state='phone_layout',config={})
    assert report['status']=='DRAFT_READY',report
    package=verify_package(report['review_package']['path'])
    assert package.root == project.root/'exports'/package.identity.revision
    assert report['review_package']['identity']==asdict(package.identity)
    assert set(package.scene['engines'])=={'mujoco','isaac'}
    assert package.scene['engines']['mujoco']['loader_validation']['status']=='PARSED'
    assert package.scene['engines']['isaac']['loader_validation']['runtime']=='NOT_TESTED'
    selected=Candidate(Project(project.root),'draft')
    assert {camera['camera_type']: camera['frame'] for camera in selected.scene['cameras']} == {
        'side': 'world', 'wrist': 'robot_link_link_5'}
    assert selected.scene['objects'][1]['physics']['mass_kg']['provenance']=='estimated'
    assert selected.scene['objects'][1]['dimensions']==scene['objects'][1]['dimensions']
    assert sha(project.root/'working/current_scene.yaml')==original
    assert {row['image_id'] for row in read(selected.root/'metrics.json')['images']}=={
        row['id'] for row in captures}
    from real2sim_builder.visual_evidence import comparison_image, selected_comparison
    source = selected_comparison(selected.root, selected.root/'fitting/final')
    assert all(comparison_image(selected.root, source, row['id'], 'sim') for row in captures)
    assert Project(project.root).info['execution_packages'][0]['manifest_sha256']==package.identity.manifest_sha256
    assert report['physical_verified'] is False


def test_agent_cup_measurements_allow_blender_authoring_before_wall_is_known():
    from real2sim_builder.initialization import measured_geometry
    from real2sim_builder.scene import empty
    scene=measured_geometry(empty('container'),[{'id':'cup','kind':'container','role':'receptacle',
        'dimensions_m':[.07,.07,.063],'wall_m':None,'evidence':['Exact Memo dimensions']}])
    cup=scene['objects'][0]
    assert cup['dimensions']['value']==[.07,.07,.063]
    assert cup['collision']=={'type':'unknown'}


@pytest.mark.parametrize('guard_previous_view',[False,True])
def test_agent_precision_reuses_source_and_rerenders_a_review_correction(tmp_path,monkeypatch,guard_previous_view):
    from real2sim_builder import agent_workspace,automation
    from real2sim_builder.calibration.camera import project_point
    from real2sim_builder.files import write
    from test_multiview_pipeline import rendered_fixture
    project, truth, source=rendered_fixture(tmp_path)
    evidence=project.evidence
    ids=[r['id'] for r in evidence['images']]
    for image in evidence['images']:
        camera=next(row for row in truth['cameras'] if row['id']==image['camera'])
        point={'object':'block','point_m':[0,0,0]}
        uv,_=project_point(truth,camera,point)
        evidence['landmarks'].append({**point,'observation':image['id'],'uv':uv.tolist()})
    project.write_evidence(evidence)
    owner=Candidate.create(project,'precision',source_scene=source,
                           source_revision={'identity':{'revision':'synthetic-source'},'execution':'saved_scene'})
    training=ids[:1] if guard_previous_view else ids
    if guard_previous_view:
        active=owner.scene
        active.setdefault('reconstruction_state',{}).update(
            alignment_image_ids=training, alignment_validation_image_ids=ids[1:])
        owner.save(active)
    baseline=sha(owner.root/'alignment_source.yaml')
    turns = []

    def review(candidate, work, attempt, deadline, *, continuation):
        evidence = read(work/'inputs/project/root/input/evidence.yaml')
        assert {view['id'] for view in evidence['images']} == set(training)
        assert deadline is None
        draft = read(work/'inputs/scene.json')
        draft['objects'][1]['pose']['value'] = copy.deepcopy(truth['objects'][1]['pose']['value'])
        if continuation:
            feedback = read(work/'feedback.json')
            assert feedback['status'] == 'REVISE_AND_RETRY'
            assert set(feedback['comparison_images']) == set(training)
            assert all(row['image_id'] in training for row in feedback['views'])
            for path in feedback['comparison_images'].values():
                from PIL import Image
                with Image.open(work/path) as image:
                    image.verify()
            assert Candidate(project, owner.name).scene['objects'] == source['objects']
        else:
            draft['objects'][1]['pose']['value'][0][3] += .65
        turns.append(continuation)
        write(work/'submission.json', {'scene': draft})

    monkeypatch.setattr(agent_workspace,'_execute_session',review)
    report=automation.run_scene_agent(project,candidate=owner.name,scene_state='layout',
        config={'agent_real2sim':True,'objects':{'block':{'role':'manipulable_object'}},
                'image_ids':ids,'scene_plan':{'object_poses':[],'cameras':[],'needs':[]}},
        refit_only=True)
    assert report['status']=='DRAFT_READY',report
    assert turns == [False, True] and report['review_calls'] == 1
    assert report['selection']['status']=='IMPROVED' and report.get('review_package'),report
    from pathlib import Path
    from html.parser import HTMLParser
    from urllib.parse import unquote
    from real2sim_builder.files import comparison_manifest, evidence_member
    from real2sim_builder.visual_evidence import selected_comparison

    final = selected_comparison(owner.root, owner.root/'fitting/final')
    manifest = comparison_manifest(owner.root, final)
    assert any(key.endswith('_overlay_sheet.png') for key in manifest['images'])
    for receipt in sorted((owner.root/'workspace/validations').glob('*/visual_review.json')):
        row = read(receipt)
        assert evidence_member(owner.root, row['manifest']).parent == owner.root/row['comparison']
    archived, = (owner.root/'workspace/validations').glob('*/feedback.json')
    assert all((archived.parent/path).resolve().is_file()
               for path in read(archived)['comparison_images'].values())

    class Images(HTMLParser):
        def __init__(self):
            super().__init__()
            self.paths = []

        def handle_starttag(self, tag, attrs):
            if tag == 'img':
                self.paths.append(dict(attrs)['src'])

    dashboard = owner.root/'evidence/index.html'
    images = Images()
    images.feed(dashboard.read_text())
    assert images.paths and all((dashboard.parent/unquote(path)).is_file() for path in images.paths)
    assert any(path.startswith('assets/') for path in images.paths)
    assert not (owner.root/'fitting/checkpoints').exists()
    assert not (owner.root/'workspace/work/inputs/scenes').exists()
    assert not list(owner.root.rglob('difference.png'))
    assert not list(owner.root.rglob('silhouette_overlay.png'))
    assert Path(report['review_package']['path']).parent == project.root/'exports'
    assert owner.scene['objects'][1]['pose']['value']==truth['objects'][1]['pose']['value']
    assert owner.scene['objects'][1]['collision']==source['objects'][1]['collision']
    assert owner.scene['cameras']==source['cameras']
    assert sha(owner.root/'alignment_source.yaml')==baseline
    metrics=read(owner.root/'metrics.json')
    assert metrics['validation_guards_selection'] is guard_previous_view
    assert {row['image_id'] for row in metrics['images']}==set(ids)
    assert {row['image_id'] for row in metrics['images'] if row['split']=='validation'}==set(ids)-set(training)
    assert len(automation.fitting_scores(metrics))==len(ids)
    for row in metrics['images']:
        assert row['mae']<=1e-6,row
