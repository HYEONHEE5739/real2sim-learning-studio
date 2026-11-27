"""Advanced Codex/source-refit contracts retained alongside the default staged pipeline."""
import copy
import numpy as np
import pytest
from real2sim_builder.project import Project
from real2sim_builder.candidate import Candidate
from real2sim_builder.files import read,sha
from test_builder_export import legacy_scene


def test_scene_plan_places_assets_and_estimated_photo_camera_without_depth(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.observations import register_image,registered_images
    from PIL import Image
    p=Project.create(tmp_path,'Codex scene');scene=legacy_scene();scene['objects'][1]['pose']['provenance']='estimated';p.save_scene(scene);c=Candidate.create(p,'auto')
    rgb=tmp_path/'photo.png';Image.new('RGB',(160,120)).save(rgb)
    image=register_image(p,rgb,camera='photo_cam',camera_type='external',scene_state='layout')
    pose=np.eye(4);pose[:3,3]=[.1,0,.1]
    cam=np.eye(4);cam[:3,:3]=[[1,0,0],[0,-1,0],[0,0,-1]];cam[2,3]=1
    plan={'object_poses':[{'id':'block','pose':pose.tolist(),'evidence':['visible block'],'image_ids':[image['id']]}],
          'cameras':[{'id':'photo_cam','frame':'world','pose':cam.tolist(),'K':[[140,0,80],[0,140,60],[0,0,1]],'distortion':[0]*5,'resolution':[160,120],'image_ids':[image['id']],'evidence':['photo perspective estimate']}],'needs':[]}
    current=sha(p.root/'working/current_scene.yaml')
    apply_scene_plan(c,plan,scene_state='layout')
    row=c.scene['view_registrations'][image['id']]
    assert row['status']=='REGISTERED_ESTIMATED'and row['metric_scale_verified']is False
    assert row['provenance']=='estimated'and not row['physical_verified']
    assert registered_images(p,scene=c.scene)[0][0]['id']==image['id']
    assert c.scene['cameras'][-1]['K']['provenance']=='estimated'
    assert sha(p.root/'working/current_scene.yaml')==current
    assert not(c.root/'.cache/inference').exists()


def test_scene_plan_cannot_modify_measurements_or_reference_robot(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    p=Project.create(tmp_path,'protected');p.save_scene(legacy_scene());c=Candidate.create(p,'auto')
    before=c.scene
    with pytest.raises(ValueError,match='Protected|reference|measured'):
        apply_scene_plan(c,{'object_poses':[{'id':'table','pose':np.eye(4).tolist(),'image_ids':[],'evidence':['estimate']}],'cameras':[],'needs':[]})
    assert c.scene==before


def test_scene_plan_requires_real_image_ids_and_rejects_invalid_camera_transform(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    p=Project.create(tmp_path,'invalid');c=Candidate.create(p,'auto')
    plan={'object_poses':[],'cameras':[{'id':'fake','frame':'world','pose':np.eye(4).tolist(),'K':np.eye(3).tolist(),'distortion':[0]*5,'resolution':[160,120],'image_ids':['missing'],'evidence':['estimate']}],'needs':[]}
    with pytest.raises(ValueError,match='image'):apply_scene_plan(c,plan)
    assert not c.scene['cameras']


def test_source_camera_is_reused_for_registered_capture_without_new_pose(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.observations import register_image,registered_images
    from real2sim_builder.files import write
    from PIL import Image
    p=Project.create(tmp_path,'source view');p.save_scene(legacy_scene());c=Candidate.create(p,'auto')
    rgb=tmp_path/'real.png';Image.new('RGB',(160,120)).save(rgb)
    image=register_image(p,rgb,camera='side',camera_type='side',scene_state='layout')
    evidence=p.evidence;evidence['images'][0]['eligible']=False;write(p.root/'input/evidence.yaml',evidence)
    before=c.scene['cameras'];source=sha(p.root/'input/evidence.yaml')
    apply_scene_plan(c,{'object_poses':[],'cameras':[],'needs':[]},scene_state='layout')
    assert c.scene['cameras']==before
    assert registered_images(p,scene=c.scene)[0][0]['id']==image['id']
    assert sha(p.root/'input/evidence.yaml')==source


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


def test_other_layout_sensor_binding_is_context_only_not_static_alignment(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.observations import register_image
    from PIL import Image
    p=Project.create(tmp_path,'layout context');p.save_scene(legacy_scene());c=Candidate.create(p,'auto')
    rgb=tmp_path/'capture.png';Image.new('RGB',(160,120),'green').save(rgb)
    sensor=register_image(p,rgb,camera='side',camera_type='side',scene_state='capture_layout')
    cam=p.scene['cameras'][0]
    plan={'object_poses':[],'cameras':[{'id':'side','frame':'world','pose':cam['pose']['value'],'K':cam['K']['value'],'distortion':cam['distortion']['value'],'resolution':cam['resolution'],'image_ids':[sensor['id']],'evidence':['known fixed sensor']}],'needs':[]}
    apply_scene_plan(c,plan,scene_state='photo_layout',capture_layouts=[{'scene_state_id':'capture_layout','status':'DIFFERENT_LAYOUT'}])
    row=c.scene['view_registrations'][sensor['id']]
    assert row['comparison_scope']=='robot_context_only'
    assert row['static_layout_shared']is False


def test_composition_output_contract_excludes_reference_photos_and_unknown_cameras():
    from real2sim_builder.authoring import scene_plan_schema
    schema=scene_plan_schema(image_records=[{'id':'photo','camera':'cam','role':'scene_photo','split':'train'},
        {'id':'reference','camera':'reference_cam','role':'model_reference','split':'train'}],object_ids=['block'],frames=['world'])
    cam=schema['properties']['cameras']['items']['properties']
    assert cam['image_ids']['items']['enum']==['photo']
    assert cam['id']['enum']==['cam']
    assert schema['properties']['needs']['items']=={'type':'string'}
    assert cam['evidence']['items']=={'type':'string'}
    assert schema['properties']['object_poses']['items']['properties']['image_ids']['items']['enum']==['photo']


def test_composition_schema_lists_only_unresolved_declared_support_pairs():
    from real2sim_builder.authoring import scene_plan_schema
    from real2sim_builder.codex_cli import validate_answer

    schema=scene_plan_schema(support_pairs={'block':{'support':'table'},
        'cup':{'support':'plate','support_anchor':{'point_m':[0,0,0]}}})
    answer={'object_poses':[],'cameras':[],'lighting':None,'needs':[],'support_anchors':[{
        'id':'table_top','support':'table','point_m':[0,0,0],'normal':[0,0,1],
        'image_ids':[],'evidence':['synthetic contact']}]}
    with pytest.raises(ValueError):
        validate_answer(answer,schema)
    answer['support_anchors'][0]['id']='block'
    validate_answer(answer,schema)
    assert scene_plan_schema(support_pairs={})['properties']['support_anchors']['maxItems']==0


def test_scene_plan_can_complete_missing_mesh_support_anchor_but_cannot_move_it(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.scene import value,support_metrics
    p=Project.create(tmp_path,'explicit support');scene=legacy_scene()
    parent=scene['objects'][0];child=scene['objects'][1]
    parent['collision']={'type':'compound','parts':[{'type':'box','pose':np.eye(4).tolist(),'dimensions':parent['dimensions']['value']}]}
    scene['geometry_constraints']={'schema':'real2sim.geometry-constraints/1','units':'m','distances':[],
        'supports':{'block':{'support':'table','source':'user_declared','status':'CONFIRMED','evidence':['declared contact'],'parallel':True}}}
    child['pose']=value(np.eye(4).tolist(),'estimated',['initial placement'])
    p.save_scene(scene);c=Candidate.create(p,'auto')
    z=parent['dimensions']['value'][2]/2
    plan={'object_poses':[],'cameras':[],'needs':[],
        'support_anchors':[{'id':'block','support':'table','point_m':[0,0,z],'normal':[0,0,1],'image_ids':[],'evidence':['actual collision top face']} ]}
    apply_scene_plan(c,plan)
    relation=c.scene['geometry_constraints']['supports']['block']
    assert relation['support_anchor']=={'point_m':[0,0,z],'normal':[0,0,1]}
    assert relation['status']=='CONFIRMED'and relation['tolerance_m']==1e-6
    assert support_metrics(c.scene,root=p.root)['status']=='SATISFIED'
    before=c.scene
    plan['support_anchors'][0]['point_m'][2]+=0.01
    with pytest.raises(ValueError,match='anchor|Anchor|CONSTRAINT'):apply_scene_plan(c,plan)
    assert c.scene==before


def test_missing_mesh_anchor_requests_bounded_typed_composition_feedback(tmp_path):
    from real2sim_builder.automation import _refit_reconstruct as reconstruct
    from real2sim_builder.scene import value
    p=Project.create(tmp_path,'support feedback');scene=legacy_scene()
    parent=scene['objects'][0]
    parent['collision']={'type':'compound','parts':[{'type':'box','pose':np.eye(4).tolist(),'dimensions':parent['dimensions']['value']}]}
    scene['objects'][1]['pose']=value(np.eye(4).tolist(),'estimated',['initial placement'])
    scene['geometry_constraints']={'schema':'real2sim.geometry-constraints/1','units':'m','distances':[],
        'supports':{'block':{'support':'table','source':'user_declared','status':'CONFIRMED','evidence':['declared contact'],'parallel':True}}}
    p.save_scene(scene)
    result=reconstruct(p,candidate='auto',config={'objects':{'block':{'prompt':'block'}},'scene_plan':{'object_poses':[],'cameras':[],'needs':[]}})
    assert result['status']=='WAITING_FOR_CODEX_SCENE'
    config=read(Candidate(p,'auto').root/'review-config.yaml')
    assert 'block'in config['composition_feedback']['validation_error']
    assert 'scene_plan'not in config


def test_composition_does_not_overwrite_conflicting_configured_anchor(tmp_path):
    from real2sim_builder.automation import _refit_reconstruct as reconstruct
    scene=legacy_scene();z=scene['objects'][0]['dimensions']['value'][2]/2
    relation={'support':'table','source':'user_declared','status':'CONFIRMED','evidence':['declared contact'],'parallel':True,
        'support_anchor':{'point_m':[0,0,z],'normal':[0,0,1]}}
    scene['geometry_constraints']={'schema':'real2sim.geometry-constraints/1','units':'m','distances':[],'supports':{'block':relation}}
    p=Project.create(tmp_path,'anchor conflict');p.save_scene(scene)
    configured=copy.deepcopy(relation);configured['support_anchor']['point_m'][2]+=.01
    with pytest.raises(ValueError,match='CONSTRAINT_CONFLICT'):
        reconstruct(p,candidate='auto',config={'objects':{'block':{'prompt':'block'}},
            'scene_plan':{'object_poses':[],'cameras':[],'needs':[]},'fitting':{'supports':{'block':configured}}})


def test_agent_dimension_quotes_and_immutable_library_version():
    import pytest
    from real2sim_builder.authoring import apply_agent_analysis
    memo={'text':'두 용기 높이는 63mm예요.', 'sha256':'literal-memo'}
    objects={'vessel':{'geometry':{'kind':'container','dimensions_m':[.07,.07,.065],'provenance':'estimated'}}}
    claim={'object_id':'vessel','axes':['z'],'quote':memo['text'],'value_quote':'63mm'}
    old='../../object_assets/vessel/v001/manifest.json'
    exact='../../object_assets/vessel/v002/manifest.json'
    catalog=[{'manifest':old,'dimensions':{'value':[.07,.07,.065]}},
             {'manifest':exact,'dimensions':{'value':[.07,.07,.063]}}]
    apply_agent_analysis(objects,[claim],[{'object_id':'vessel','manifest':old}],catalog,memo)
    assert objects['vessel']['geometry']['dimensions_m']==[None,None,.063]
    assert 'asset_manifest' not in objects['vessel']
    apply_agent_analysis(objects,[],[{'object_id':'vessel','manifest':exact}],catalog,memo)
    assert objects['vessel']['asset_manifest']==exact
    with pytest.raises(ValueError,match='literal Memo'):
        apply_agent_analysis(objects,[{**claim,'value_quote':'6mm'}],[],catalog,memo)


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
    assert called[0]['run_modeling'] is True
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
    report=automation.reconstruct(project,candidate='draft',scene_state='phone_layout',config={},
                                  max_review_calls=0)
    assert report['status']=='DRAFT_READY',report
    package=verify_package(report['review_package']['path'])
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
    assert all((selected.root/'fitting/final/previews'/row['id']/'sim.png').is_file() for row in captures)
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
    from real2sim_builder.files import write
    from test_multiview_pipeline import rendered_fixture
    project, truth, source=rendered_fixture(tmp_path)
    ids=[r['id'] for r in project.evidence['images']]
    owner=Candidate.create(project,'precision',source_scene=source,
                           source_revision={'identity':{'revision':'synthetic-source'}})
    training=ids[:1] if guard_previous_view else ids
    if guard_previous_view:
        active=owner.scene
        active.setdefault('reconstruction_state',{}).update(
            alignment_image_ids=training, alignment_validation_image_ids=ids[1:])
        owner.save(active)
    baseline=sha(owner.root/'alignment_source.yaml')
    turns = []

    def review(candidate, work, attempt, deadline, *, continuation):
        evidence = read(work/'inputs/scenes/experiment/input/evidence.yaml')
        assert {view['id'] for view in evidence['images']} == set(training)
        assert deadline is None
        draft = read(work/'inputs/scene.json')
        draft['objects'][1]['pose']['value'] = copy.deepcopy(truth['objects'][1]['pose']['value'])
        if continuation:
            feedback = read(work/'feedback.json')
            assert feedback['status'] == 'REVISE_AND_RETRY'
            assert set(feedback['comparison_images']) == set(training)
            assert all(row['image_id'] in training for row in feedback['views'])
            assert Candidate(project, owner.name).scene['objects'] == source['objects']
        else:
            draft['objects'][1]['pose']['value'][0][3] += .65
        turns.append(continuation)
        write(work/'submission.json', {'scene': draft})

    monkeypatch.setattr(agent_workspace,'_execute_session',review)
    report=automation.run_scene_agent(project,candidate=owner.name,scene_state='layout',
        config={'agent_real2sim':True,'objects':{'block':{'role':'manipulable_object'}},
                'image_ids':ids,'scene_plan':{'object_poses':[],'cameras':[],'needs':[]}},
        refit_only=True,run_modeling=True,max_review_calls=1)
    assert report['status']=='DRAFT_READY',report
    assert turns == [False, True] and report['review_calls'] == 1
    assert report['selection']['status']=='IMPROVED' and report.get('review_package'),report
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


def test_agent_review_keeps_supported_edits_when_wrist_tolerance_is_missing():
    from real2sim_builder.authoring import constrain_agent_alignment_plan

    pose = np.eye(4)
    wrist = {'id': 'wrist', 'frame': 'robot_link_tool', 'pose': {
        'value': pose.tolist(), 'provenance': 'estimated', 'evidence': ['initial estimate']}}
    moved = pose.copy()
    moved[0, 3] = .01
    wrist_edit = {'id': 'wrist', 'pose': moved.tolist()}
    side_edit = {'id': 'side', 'pose': moved.tolist()}
    plan = {'object_poses': [], 'cameras': [wrist_edit, side_edit], 'needs': []}
    scene = {'cameras': [wrist]}

    result, rejected = constrain_agent_alignment_plan(scene, plan)
    assert result['cameras'] == [side_edit]
    assert rejected[0]['camera'] == 'wrist' and 'tolerance' in rejected[0]['reason']
    assert plan['cameras'] == [wrist_edit, side_edit]
    assert constrain_agent_alignment_plan(scene, {**plan, 'cameras': [{'id': 'wrist', 'pose': pose.tolist()}]})[1] == []
    wrist['optical_pose_bounds'] = {
        'nominal_link_to_sensor': pose.tolist(), 'translation_m': .02, 'rotation_rad': .1,
        'provenance': 'measured', 'evidence': ['rig measurement']}
    assert constrain_agent_alignment_plan(scene, plan)[1] == []
    wrist['optical_pose_bounds']['translation_m'] = .005
    assert constrain_agent_alignment_plan(scene, plan)[0]['cameras'] == [side_edit]


def test_agent_pose_accepts_decimals_and_rejects_reflections(tmp_path):
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.scene import transform
    project=Project.create(tmp_path/'scenes','agent-pose')
    scene=legacy_scene()
    scene['objects'][1]['pose']['provenance']='estimated'
    project.save_scene(scene)
    selected=Candidate.create(project,'test')
    matrix=np.eye(4)
    matrix[:2,:2]=[[.7071,-.7071],[.7071,.7071]]
    row={'id':'block','pose':matrix.tolist(),'image_ids':[],'evidence':['Synthetic Agent rotation']}
    plan={'object_poses':[row],'cameras':[],'needs':[]}
    apply_scene_plan(selected,plan,agent=True)
    transform(selected.scene['objects'][1]['pose']['value'])
    matrix[:3,:3]=np.diag([-1.,1.,1.])
    row['pose']=matrix.tolist()
    before=selected.scene
    with pytest.raises(ValueError,match='orthonormal'):
        apply_scene_plan(selected,plan,agent=True)
    assert selected.scene==before


@pytest.mark.parametrize('interrupt,next_batch', [(False, False), (True, False), (False, True)])
def test_progressive_agent_renders_and_revises_before_all_assets_exist(tmp_path, monkeypatch, interrupt, next_batch):
    """Typed Codex responses, actual Blender assets and MuJoCo comparisons."""
    import json
    import sys

    from PIL import Image

    from real2sim_builder import authoring, automation
    from real2sim_builder.observations import register_image

    monkeypatch.delenv('REAL2SIM_CODEX_MODEL', raising=False)
    project = Project.create(tmp_path/'scenes', 'progressive')
    rgb = tmp_path/'photo.png'
    Image.new('RGB', (160, 120), (110, 115, 125)).save(rgb)
    photo = register_image(project, rgb, camera='overview', camera_type='external', scene_state='layout')
    photo_id = photo['id']
    rgb_2 = tmp_path/'diagonal.png'
    Image.new('RGB', (160, 120), (117, 117, 125)).save(rgb_2)
    other = register_image(project,rgb_2,camera='diagonal',camera_type='external',scene_state='layout')
    original_evidence = sha(project.root/'input/evidence.yaml')
    camera_pose = np.diag([1., -1., -1., 1.])
    camera_pose[2, 3] = .55
    camera = {'id':'overview','frame':'world','pose':camera_pose.tolist(),
              'K':[[140,0,80],[0,140,60],[0,0,1]],'distortion':[0]*5,
              'resolution':[160,120],'image_ids':[photo_id],'evidence':['synthetic camera']}
    camera_pose[0,3] = .12
    alternate = {**camera,'id':'diagonal','image_ids':[other['id']],'pose':camera_pose.tolist()}

    def pose(name, x, z=0.):
        matrix = np.eye(4)
        matrix[0, 3] = x
        matrix[2, 3] = z
        return {'id':name,'pose':matrix.tolist(),'image_ids':[photo_id],'evidence':['synthetic position']}

    def plan(objects, cameras=()):
        return {'object_poses':objects,'cameras':list(cameras),'lighting':None,'needs':[],
                'robot_base':None,'physics':[],'support_anchors':[]}

    executable = tmp_path/'codex'
    executable.write_text('#!'+sys.executable+'\n'+"""
import json, sys
from pathlib import Path
output = Path(sys.argv[sys.argv.index('--output-last-message')+1])
output.write_text(Path(__file__).with_suffix('.response').read_text())
sys.stdin.read()
""")
    executable.chmod(0o700)
    run = authoring.run_codex_modeling
    events = []
    draft_images = []
    projected_centers = []
    anchor_visible_pixels = []
    revisions = 0
    stopped = False
    scheduled = False

    def response(candidate, **kwargs):
        nonlocal revisions, stopped, scheduled
        tasks = read(candidate.root/'modeling/tasks.json')
        if kwargs.get('review_fitting'):
            review = authoring.fitting_review(candidate)
            pending = review.get('draft', {}).get('pending_assets', [])
            if pending:
                assert set(pending) == ({'vase','extra'} if next_batch and not scheduled
                                        else {'extra'} if next_batch else {'vase'})
                assert not (set(pending) & {obj['id'] for obj in candidate.scene['objects'] if obj.get('object_asset')})
                assert {view['image_id'] for view in review['views']}=={photo_id,other['id']}
                view = next(view for view in review['views'] if view['image_id']==photo_id)
                assert not (candidate.root/'exports').exists()
                if revisions==0:
                    answer = {'action':'compare_views','objects':['anchor'],'reason':'inspect local detail',
                              'evidence':[photo_id],'scene_plan':{'crops':[{'image_id':photo_id,'xyxy':[30,20,100,90]}]}}
                    revisions += 1
                elif revisions==1:
                    refs=review['experiment']['references']
                    assert [row['kind'] for row in refs]==['real','sim']
                    assert all(Image.open(row['path']).size==(70,70) for row in refs)
                    draft_images.append(sha(view['references'][0]['path']))
                    box=view['sim_silhouettes']['anchor']['sim_box_xyxy']
                    projected_centers.append((box[0]+box[2])/2)
                    anchor_visible_pixels.append(view['sim_silhouettes']['anchor']['visible_sim_pixels'])
                    answer = {'action':'numeric','objects':['anchor'],'reason':'try a different position',
                              'evidence':[photo_id],'scene_plan':plan([pose('anchor', -.10)])}
                    revisions += 1
                else:
                    if interrupt and not stopped:
                        stopped=True
                        raise InterruptedError('fixture interruption after saved draft edit')
                    if not scheduled:
                        draft_images.append(sha(view['references'][0]['path']))
                        box=view['sim_silhouettes']['anchor']['sim_box_xyxy']
                        projected_centers.append((box[0]+box[2])/2)
                        anchor_visible_pixels.append(view['sim_silhouettes']['anchor']['visible_sim_pixels'])
                    else:
                        assert view['sim_silhouettes'].get('anchor',{}).get('visible_sim_pixels',0)<anchor_visible_pixels[-1]
                    if next_batch and not scheduled:
                        answer={'action':'build_assets','objects':[],'reason':'compare second object before modeling the last',
                                'evidence':[photo_id],'scene_plan':{'asset_groups':['vase']}}
                        scheduled=True
                    else:
                        answer = {'action':'complete','objects':[],'reason':'continue adding geometry',
                                  'evidence':[photo_id],'scene_plan':None}
                events.append('partial-review')
            else:
                answer = {'action':'complete','objects':[],'reason':'finish fixture',
                          'evidence':[photo_id],'scene_plan':None}
                events.append('final-review')
        elif kwargs.get('compose_scene'):
            pending = {t['asset_group'] for t in tasks['objects']}
            if pending and not scheduled:
                answer = plan([pose('anchor', .05)], [camera,alternate])
            else:
                name='extra' if scheduled and not pending else 'vase'
                answer = plan([pose(name, -.10, .055)]) if scheduled and name=='vase' else plan([
                    pose(name, .18 if name=='extra' else .12)])
            events.append('partial-compose' if pending else 'final-compose')
        else:
            names = [t['asset_group'] for t in tasks['objects']]
            if kwargs.get('choose_asset_batch'):
                names = names[:1]
            if kwargs.get('asset_batch'):
                names=list(kwargs['asset_batch'])
                assert tasks['fitting_feedback']['references']
            events.append(tuple(names))
            answer = {'blender_source': 'import bpy\n' + ''.join(
                f'bpy.ops.mesh.primitive_cone_add(radius1=.026,radius2=.012,depth=.055)\n'
                f'o=bpy.context.object\no["r2s_id"]={name!r}\n'
                'bpy.ops.mesh.primitive_cone_add(radius1=.026,radius2=.012,depth=.055)\n'
                'bpy.context.object.parent=o\nbpy.context.object["r2s_collision"]=True\n' for name in names)}
            if kwargs.get('choose_asset_batch'):
                answer['asset_groups'] = names
        executable.with_suffix('.response').write_text(json.dumps(answer))
        return run(candidate, executable=executable, **kwargs)

    monkeypatch.setattr(authoring, 'run_codex_modeling', response)
    settings={'objects':{name:{'prompt':name} for name in
                        (['anchor','vase','extra'] if next_batch else ['anchor','vase'])}}
    report = automation.reconstruct(project, candidate='draft', scene_state='layout',
        config=settings, max_review_calls=5 if next_batch else 4)
    if interrupt:
        assert report['status']=='STOPPED' and 'review_package' not in report
        assert Candidate(project,'draft').scene['objects'][0]['pose']['value'][0][3]==-.10
        report=automation.reconstruct(project,candidate='draft',scene_state='layout',max_review_calls=4)
    tail=[('vase',), 'partial-compose','partial-review',('extra',)] if next_batch else [('vase',)]
    assert events == [('anchor',), 'partial-compose', 'partial-review', 'partial-review','partial-review',
                      *tail,'final-compose', 'final-review'], report
    assert len(set(draft_images)) == 2
    assert projected_centers[0]-projected_centers[1]>30
    assert report['review_package']['native_readiness']
    selected = Candidate(Project(project.root), 'draft')
    assert {obj['id'] for obj in selected.scene['objects']} == set(settings['objects'])
    assert selected.scene['objects'][0]['pose']['value'][0][3] == -.10
    assert sha(project.root/'input/evidence.yaml') == original_evidence


def test_scene_plan_updates_camera_on_canonical_grid_for_rotated_view(tmp_path):
    from PIL import Image
    from real2sim_builder.authoring import apply_scene_plan
    from real2sim_builder.capture import observation_scene
    from real2sim_builder.observations import register_image, registered_images

    project=Project.create(tmp_path,'rotated view')
    project.save_scene(legacy_scene())
    selected=Candidate.create(project,'draft')
    camera=selected.scene['cameras'][0]
    source=tmp_path/'rotated.jpg'
    rgb=Image.new('RGB',(160,120))
    exif=rgb.getexif()
    exif[274]=6
    rgb.save(source,exif=exif)
    observation=register_image(project,source,camera=camera['id'],camera_type='side',scene_state='layout')
    plan={'object_poses':[],'needs':[], 'cameras':[{
        'id':camera['id'],'frame':camera['frame'],'resolution':camera['resolution'],
        'image_ids':[observation['id']],'evidence':['known rotated sensor image'],
        **{key:camera[key]['value'] for key in ('pose','K','distortion')}}]}
    apply_scene_plan(selected,plan,scene_state='layout',agent=True)
    source_view=registered_images(project,scene=selected.scene)[0][0]
    replay=observation_scene(selected.scene,source_view,project.root)
    assert selected.scene['cameras'][0]['resolution']==[160,120]
    assert replay['cameras'][0]['resolution']==[120,160]
    assert replay['cameras'][0]['K']['value'][0][0]==camera['K']['value'][1][1]
