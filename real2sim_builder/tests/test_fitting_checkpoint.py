"""Advanced Codex/source-refit contracts retained alongside the default staged pipeline."""
import pytest
from real2sim_builder.project import Project,Candidate
from real2sim_builder.files import write,read
from real2sim_builder.automation import retain_fitting,restore_fitting


def metrics(p,c,error):
    from PIL import Image
    folder=c.root/'fitting/final/previews/w';folder.mkdir(parents=True,exist_ok=True)
    for kind in ('real','sim','side_by_side','overlay','difference'):
        if not(folder/(kind+'.png')).exists():Image.new('RGB',(8,8),'white').save(folder/(kind+'.png'))
    return {'input_signature':p.signature(c.scene),'images':[{'image_id':'w','camera_type':'wrist','split':'train','q_measured':[0]*6,'mae':error,'rmse':error,'edge_iou':1-error,'objects':[]}]}


def test_checkpoint_restores_scene_config_metrics_and_preview(tmp_path):
    p=Project.create(tmp_path,'best');c=Candidate.create(p,'draft')
    cfg=c.root/'reconstruction-config.yaml';write(cfg,{'round':1})
    scene=c.scene;scene['reconstruction_configuration']={'path':cfg.relative_to(p.root).as_posix()};c.save(scene)
    preview=c.root/'fitting/final/previews/w/real.png';preview.parent.mkdir(parents=True);preview.write_bytes(b'first')
    write(c.root/'metrics.json',metrics(p,c,.1))
    best=retain_fitting(c,None,{'status':'NOT_VERIFIED'})
    write(cfg,{'round':2});preview.write_bytes(b'second');write(c.root/'metrics.json',metrics(p,c,.3))
    assert retain_fitting(c,best,{'status':'NOT_VERIFIED'})==best
    restore_fitting(c,best)
    assert read(cfg)=={'round':1} and preview.read_bytes()==b'first'
    assert read(c.root/'metrics.json')['input_signature']==p.signature(c.scene)


def test_incomparable_views_and_corrupt_checkpoint_are_not_accepted(tmp_path):
    p=Project.create(tmp_path,'compare');c=Candidate.create(p,'draft')
    write(c.root/'metrics.json',metrics(p,c,.2));best=retain_fitting(c,None,{})
    newer=metrics(p,c,.1);newer['images'][0]['q_measured'][0]=1
    write(c.root/'metrics.json',newer)
    assert retain_fitting(c,best,{})==best
    (best/'scene.yaml').write_text('tampered')
    with pytest.raises(ValueError,match='checkpoint'):restore_fitting(c,best)


@pytest.mark.parametrize('exit_kind',['budget','failure','stop','complete'])
def test_pipeline_restores_best_after_later_model_round(tmp_path,monkeypatch,exit_kind):
    from real2sim_builder import automation,authoring
    p=Project.create(tmp_path,exit_kind);c=Candidate.create(p,'draft');rounds=[0]
    def stage(project,**kwargs):
        rounds[0]+=1
        scene=c.scene;scene['test_round']=rounds[0];c.save(scene)
        if rounds[0]==2 and exit_kind=='failure':raise RuntimeError('child failed')
        if rounds[0]==2 and exit_kind=='stop':return {'status':'STOPPED'}
        write(c.root/'metrics.json',metrics(p,c,.1 if rounds[0]==1 else .4))
        return {'status':'NOT_VERIFIED','stages':{'codex_review':{'status':'WAITING_FOR_CODEX_REVIEW'}}}
    monkeypatch.setattr(automation,'_reconstruct',stage)
    monkeypatch.setattr(automation,'modeling_tasks',lambda *a:None)
    monkeypatch.setattr(authoring,'run_codex_modeling',lambda *a,**k:{'decision':{'action':'complete'if rounds[0]==2 else'numeric','objects':[],'evidence':['w'],'reason':'refine','scene_plan':{'object_poses':[],'cameras':[],'needs':[]}if rounds[0]==1 else None}})
    if exit_kind=='failure':
        with pytest.raises(RuntimeError):automation._refit_reconstruct(p,candidate='draft',config={'objects':{}},run_modeling=True,max_review_calls=1)
    else:
        result=automation._refit_reconstruct(p,candidate='draft',config={'objects':{}},run_modeling=True,max_review_calls=2 if exit_kind=='complete'else 1)
        assert result['restored_best']
        assert result['status']==('STOPPED' if exit_kind=='stop' else 'BEST_RESTORED_UNVERIFIED'if exit_kind=='complete'else 'REVIEW_BUDGET_EXHAUSTED')
    assert c.scene['test_round']==1
    assert read(c.root/'metrics.json')['input_signature']==p.signature(c.scene)


def test_improved_phone_cannot_replace_regressed_wrist(tmp_path):
    p=Project.create(tmp_path,'roles');c=Candidate.create(p,'draft')
    report=metrics(p,c,.2);phone=dict(report['images'][0],image_id='phone',camera_type='external',q_measured=None,mae=.9,rmse=.9,edge_iou=.1)
    report['images'].append(phone);write(c.root/'metrics.json',report)
    best=retain_fitting(c,None,{})
    report['images'][0]['mae']=.21
    phone.update(mae=.01,rmse=.01,edge_iou=.99)
    write(c.root/'metrics.json',report)
    assert retain_fitting(c,best,{})==best
    report['images'][0]['mae']=.1;write(c.root/'metrics.json',report)
    assert retain_fitting(c,best,{})!=best


def test_agent_checkpoint_rejects_regression_in_a_comparison_capture(tmp_path):
    p=Project.create(tmp_path,'comparison guard');c=Candidate.create(p,'draft')
    report=metrics(p,c,.2)
    other=dict(report['images'][0],image_id='prior',split='validation',q_measured=[.1]*6)
    report['images'].append(other)
    report['validation_guards_selection']=True
    write(c.root/'metrics.json',report)
    best=retain_fitting(c,None,{})

    report['images'][0].update(mae=.1,rmse=.1,edge_iou=.9)
    other.update(mae=.21,rmse=.21,edge_iou=.79)
    write(c.root/'metrics.json',report)
    report={}
    assert retain_fitting(c,best,report)==best
    assert report['selection']['status']=='INCONCLUSIVE_IMAGE_PROXY'
    assert {row['image_id'] for row in report['selection']['changes']['image_proxy']['regressed']}=={'prior'}
    restore_fitting(c,best)
    assert read(c.root/'metrics.json')['images'][1]['mae']==.2


def test_resume_restores_partial_pose_when_evaluation_was_interrupted(tmp_path, monkeypatch):
    from real2sim_builder import automation
    from real2sim_builder.files import sha

    project=Project.create(tmp_path,'interrupted draft')
    candidate=Candidate.create(project,'draft')
    previous=candidate.scene
    snapshot=candidate.root/'fitting/reviews/review_001/scene.yaml'
    write(snapshot,previous)
    candidate.save({**previous,'unfinished_trial':True})
    write(candidate.root/'reconstruction.json',{'pipeline':'codex-first/2','status':'RUNNING',
        'draft_rollback':{'path':snapshot.relative_to(project.root).as_posix(),'sha256':sha(snapshot)}})

    def run(*_,**__):
        assert candidate.scene==previous
        result={'status':'NEEDS_MORE_DATA'}
        write(candidate.root/'reconstruction.json',result)
        return result

    monkeypatch.setattr(automation,'_run_experiments',run)
    assert automation._refit_reconstruct(project,candidate='draft')['status']=='NEEDS_MORE_DATA'


def test_agent_review_can_request_physics_without_another_scene_build(tmp_path, monkeypatch):
    from real2sim_builder import automation, authoring, validation
    p=Project.create(tmp_path,'experiment')
    c=Candidate.create(p,'draft')
    tested=[]
    def initial(project, **options):
        assert not tested
        write(c.root/'metrics.json',metrics(p,c,.1))
        return {'status':'DRAFT_READY','needs':[],'stages':{'codex_review':{'status':'WAITING_FOR_CODEX_REVIEW'}}}
    def judge(*args, **kwargs):
        return {'decision':{'action':'complete' if tested else 'probe_physics',
                            'objects':[],'evidence':['w'],'reason':'check contact'}}
    def probe(*args, **kwargs):
        tested.append('probe')
        return {'mujoco':{'steps':5},'scope':'passive'}
    monkeypatch.setattr(automation,'_reconstruct',initial)
    monkeypatch.setattr(automation,'modeling_tasks',lambda *args:None)
    monkeypatch.setattr(authoring,'run_codex_modeling',judge)
    monkeypatch.setattr(validation,'physics_probe',probe)
    result=automation._refit_reconstruct(p,candidate='draft',config={'objects':{}},
                                         run_modeling=True,max_review_calls=2)
    assert tested==['probe']
    assert result['status']=='VISUAL_DRAFT_REVIEWED'
    assert result['review_history'][0]['experiment_result']['mujoco']['steps']==5


def test_resume_discards_unfinished_native_trial(tmp_path, monkeypatch):
    from real2sim_builder import automation, authoring
    from real2sim_builder.visual_evidence import run_identity
    p=Project.create(tmp_path,'interrupted')
    c=Candidate.create(p,'draft')
    config={'authoring_mode':'codex','fitting':{},'objects':{}}
    write(c.root/'reconstruction-config.yaml',config)
    write(c.root/'metrics.json',metrics(p,c,.1))
    report={'status':'DRAFT_READY','needs':[],'stages':{'codex_review':{'status':'WAITING_FOR_CODEX_REVIEW'}}}
    kept=retain_fitting(c,None,report)
    accepted=c.scene
    c.save({**accepted,'trial_only':True})
    write(c.root/'reconstruction.json',{**report,'status':'RUNNING','pipeline':'codex-first/2',
          'authoring_run':run_identity(c),'selected_checkpoint':str(kept),'unfinished_experiment':'fit'})
    monkeypatch.setattr(automation,'_reconstruct',lambda *a,**k:pytest.fail('restored Native comparison repeated'))
    monkeypatch.setattr(automation,'modeling_tasks',lambda *a:None)
    monkeypatch.setattr(authoring,'run_codex_modeling',lambda *a,**k:
                        {'decision':{'action':'complete','objects':[],'evidence':['w'],'reason':'review done'}})
    result=automation._refit_reconstruct(p,candidate='draft',config=config,run_modeling=True)
    assert c.scene==accepted
    assert result['selected_checkpoint']==str(kept)
    assert result['status']=='VISUAL_DRAFT_REVIEWED'


def test_review_quota_resume_uses_validated_fitting_without_repeating_it(tmp_path,monkeypatch):
    from real2sim_builder import automation,authoring,codex_cli
    p=Project.create(tmp_path,'review resume');c=Candidate.create(p,'same')
    config={'authoring_mode':'codex','objects':{},'fitting':{}}
    write(c.root/'reconstruction-config.yaml',config)
    write(c.root/'metrics.json',metrics(p,c,.1))
    ready={'status':'NOT_VERIFIED','stages':{'codex_review':{'status':'WAITING_FOR_CODEX_REVIEW'}}}
    best=retain_fitting(c,None,ready)
    write(c.root/'reconstruction.json',{**ready,'status':'FAILED','failed_stage':'CODEX_REVIEW','error_code':'USAGE_LIMIT',
        'selected_checkpoint':str(best),'modeling_calls':1,'review_calls':0})
    monkeypatch.setattr(automation,'_reconstruct',lambda *a,**k:pytest.fail('completed fitting repeated'))
    monkeypatch.setattr(automation,'modeling_tasks',lambda *a:None)
    monkeypatch.setattr(authoring,'run_codex_modeling',lambda *a,**k:{'decision':{'action':'complete','objects':[],'evidence':['w'],'reason':'ok'}})
    result=automation._refit_reconstruct(p,candidate='same',config=config,run_modeling=True)
    assert result['status']=='VISUAL_DRAFT_REVIEWED' and result['review_calls']==1
    assert Candidate(p,'same').scene==c.scene


def test_review_failure_finalizes_project_status_after_restoring_best(tmp_path,monkeypatch):
    from real2sim_builder import automation,authoring
    from real2sim_builder.codex_cli import CodexExecutionError
    p=Project.create(tmp_path,'quota state');c=Candidate.create(p,'same')
    def stage(project,**kw):
        write(c.root/'metrics.json',metrics(p,c,.1))
        return {'status':'DRAFT_READY','needs':[],'stages':{'codex_review':{'status':'WAITING_FOR_CODEX_REVIEW'}}}
    monkeypatch.setattr(automation,'_reconstruct',stage)
    monkeypatch.setattr(automation,'modeling_tasks',lambda *a:None)
    def fail(*a,**k):raise CodexExecutionError('USAGE_LIMIT')
    monkeypatch.setattr(authoring,'run_codex_modeling',fail)
    with pytest.raises(CodexExecutionError):automation._refit_reconstruct(p,candidate='same',config={'objects':{}},run_modeling=True)
    saved=read(c.root/'reconstruction.json')
    assert saved['status']=='FAILED'and saved['error_code']=='USAGE_LIMIT'
    assert p.state['status']=='FAILED'and p.state['stage']=='CODEX_REVIEW'
    assert p.state['error_code']=='USAGE_LIMIT'
    assert saved['resume']['available']and not(p.root/'working/run.lock').exists()


def test_better_remodel_can_replace_library_closure_but_other_inputs_stay_bound(tmp_path):
    from real2sim_builder.object_assets import instance_operation, register_object_asset
    from test_object_assets import asset_fixture

    project = Project.create(tmp_path, 'versions')
    candidate = Candidate.create(project, 'draft')
    first_source = asset_fixture(tmp_path / 'original')
    first = register_object_asset(project, first_source, asset_id='bowl')
    candidate.edit([instance_operation(project, first['manifest'], 'bowl')])
    write(candidate.root / 'metrics.json', metrics(project, candidate, .3))
    best = retain_fitting(candidate, None, {})
    second_source = asset_fixture(tmp_path / 'remodel')
    second = register_object_asset(project, second_source, asset_id='bowl', origin='revised origin evidence')
    assert second['version'] != first['version']
    change = instance_operation(project, second['manifest'], 'bowl')
    change['op'] = 'use_object_asset'
    candidate.edit([change])
    write(candidate.root / 'metrics.json', metrics(project, candidate, .2))
    better = retain_fitting(candidate, best, {})
    assert better != best
    restore_fitting(candidate, best)
    assert candidate.scene['objects'][0]['object_asset']['version'] == first['version']
