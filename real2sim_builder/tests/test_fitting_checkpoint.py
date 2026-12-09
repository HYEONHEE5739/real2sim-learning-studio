"""Workspace checkpoint selection and retained evidence."""
import pytest
from real2sim_builder.project import Project,Candidate
from real2sim_builder.files import write,read
from real2sim_builder.automation import compare_fitting_scores, fitting_scores, retain_fitting


def _view(image_id, camera, *errors, split='train'):
    return {'image_id': image_id, 'camera_type': camera, 'split': split,
            'objects': [{'object_id': f'part_{i}', 'landmark_rmse_px': error}
                        for i, error in enumerate(errors)]}


def _compare(before, after, **kwargs):
    def scores(images):
        return fitting_scores({'validation_guards_selection': True, 'images': images})
    return compare_fitting_scores(scores(after), scores(before), **kwargs)


@pytest.mark.parametrize(('after', 'status'), [
    (6.0, 'IMPROVED'), (6.01, 'REGRESSED'),  # after limit with growth > 3
    (5.0, 'IMPROVED'), (4.00001, 'IMPROVED'),
])
def test_fitting_selection_allows_local_tradeoffs_up_to_absolute_limit(after, status):
    before = [_view('side', 'side', 10.0), _view('wrist', 'wrist', 2.0)]
    trial = [_view('side', 'side', 2.0), _view('wrist', 'wrist', after)]
    result = _compare(before, trial)
    assert result['status'] == status
    assert result['pixels']['max_group_px'] == after
    assert bool(result['local_tradeoffs_px']) == (status == 'IMPROVED')


@pytest.mark.parametrize(('before', 'after', 'status'), [
    (4.0, 7.0, 'IMPROVED'), (4.0, 7.01, 'REGRESSED'),
    (2.0, 5.01, 'REGRESSED'),  # the local cap passes but the overall maximum grows
])
def test_fitting_selection_caps_maximum_group_error(before, after, status):
    initial = [_view('pose1', 'side', before), _view('pose2', 'side', before)]
    trial = [_view('pose1', 'side', 0.0), _view('pose2', 'side', after)]
    assert _compare(initial, trial)['status'] == status


@pytest.mark.parametrize(('after', 'status'), [(3.75, 'IMPROVED'), (3.751, 'NO_CHANGE')])
def test_pixel_threshold_and_pixel_metrics_are_distinct_from_iou(after, status):
    before, trial = _view('view', 'side', 4.0), _view('view', 'side', after)
    before['objects'][0].update(iou=.8, center_error_px=4.0)
    trial['objects'][0].update(iou=.73, center_error_px=after)
    assert _compare([before], [trial])['status'] == status
    trial['objects'][0]['iou'] = .69
    assert _compare([before], [trial])['status'] == 'REGRESSED'
    trial['objects'].clear()
    assert _compare([before], [trial])['status'] == 'INCOMPARABLE'


def test_fit_balances_groups_poses_and_cameras():
    before = [_view('s1', 'side', 6, 6, 6), _view('s2', 'side', 6), _view('w1', 'wrist', 4)]
    after = [_view('s1', 'side', 0, 0, 0), _view('s2', 'side', 6), _view('w1', 'wrist', 5)]
    result = _compare(before, after)
    assert result['status'] == 'IMPROVED'
    assert result['train_pixels']['mean_before_px'] == 5
    assert result['train_pixels']['mean_px'] == 4
    assert result['train_pixels']['max_group_px'] == 6


def test_comparison_mean_must_not_grow_and_allowed_tradeoffs_are_reported():
    before = [_view('fit', 'side', 4), _view('guard', 'wrist', 2, 4, split='validation')]
    trial = [_view('fit', 'side', 1), _view('guard', 'wrist', 2.5, 3.5, split='validation')]
    result = _compare(before, trial)
    assert result['status'] == 'IMPROVED'
    assert result['comparison_pixels']['mean_delta_px'] == 0
    assert result['local_tradeoffs_px'][0]['image_id'] == 'guard'
    assert '+0.50 px' in result['warnings'][0]
    trial[1]['objects'][1]['landmark_rmse_px'] = 3.6
    assert _compare(before, trial)['status'] == 'REGRESSED'
    trial[1]['use_for_best_selection'] = False
    assert _compare(before, trial)['status'] == 'INCOMPARABLE'


def metrics(p,c,error):
    from PIL import Image
    folder=c.root/'fitting/final/previews/w';folder.mkdir(parents=True,exist_ok=True)
    for kind in ('real','sim','side_by_side','overlay','difference'):
        if not(folder/(kind+'.png')).exists():Image.new('RGB',(8,8),'white').save(folder/(kind+'.png'))
    return {'input_signature':p.signature(c.scene),'images':[{'image_id':'w','camera_type':'wrist','split':'train','q_measured':[0]*6,'mae':error,'rmse':error,'edge_iou':1-error,'objects':[]}]}


def test_checkpoint_keeps_scene_config_metrics_and_preview(tmp_path):
    p=Project.create(tmp_path,'best');c=Candidate.create(p,'draft')
    cfg=c.root/'reconstruction-config.yaml';write(cfg,{'round':1})
    scene=c.scene;scene['reconstruction_configuration']={'path':cfg.relative_to(p.root).as_posix()};c.save(scene)
    from PIL import Image
    from real2sim_builder.files import checkpoint_member
    preview=c.root/'fitting/final/previews/w/real.png';preview.parent.mkdir(parents=True)
    Image.new('RGB',(8,8),'red').save(preview)
    first=preview.read_bytes()
    write(c.root/'metrics.json',metrics(p,c,.1))
    best=retain_fitting(c,None,{'status':'NOT_VERIFIED'})
    write(cfg,{'round':2});Image.new('RGB',(8,8),'blue').save(preview);write(c.root/'metrics.json',metrics(p,c,.3))
    assert retain_fitting(c,best,{'status':'NOT_VERIFIED'})==best
    manifest=read(best/'manifest.json')
    assert best.parent==c.root/'checkpoints'
    assert not (best/'files').exists()
    assert read(checkpoint_member(c.root,best,manifest,'reconstruction-config.yaml')) == {'round': 1}
    assert checkpoint_member(c.root,best,manifest,'previews/w/real.png').read_bytes() == first
    assert read(checkpoint_member(c.root,best,manifest,'metrics.json'))['input_signature'] == manifest['signature']


def test_proxy_regression_does_not_veto_an_improved_view(tmp_path):
    p=Project.create(tmp_path,'roles');c=Candidate.create(p,'draft')
    report=metrics(p,c,.2);phone=dict(report['images'][0],image_id='phone',camera_type='external',q_measured=None,mae=.9,rmse=.9,edge_iou=.1)
    report['images'].append(phone);write(c.root/'metrics.json',report)
    best=retain_fitting(c,None,{})
    report['images'][0]['mae']=.21
    phone.update(mae=.01,rmse=.01,edge_iou=.99)
    write(c.root/'metrics.json',report)
    selection={}
    assert retain_fitting(c,best,selection)!=best
    assert selection['selection']['geometry_evaluated'] is False
    assert {row['image_id'] for row in selection['selection']['changes']['image_proxy']['regressed']}=={'w'}
    report['images'][0]['mae']=.1;write(c.root/'metrics.json',report)
    assert retain_fitting(c,best,{})!=best


def test_agent_checkpoint_rejects_regression_in_a_comparison_capture(tmp_path):
    p=Project.create(tmp_path,'comparison guard');c=Candidate.create(p,'draft')
    report=metrics(p,c,.2)
    other=dict(report['images'][0],image_id='prior',split='validation',q_measured=[.1]*6,
               objects=[{'object_id':'cup', 'center_error_px':2.}])
    report['images'].append(other)
    report['validation_guards_selection']=True
    write(c.root/'metrics.json',report)
    best=retain_fitting(c,None,{})

    report['images'][0].update(mae=.1,rmse=.1,edge_iou=.9)
    other['objects'][0]['center_error_px']=3.
    write(c.root/'metrics.json',report)
    report={}
    assert retain_fitting(c,best,report)==best
    assert report['selection']['status']=='REGRESSED'
    assert {row['image_id'] for row in report['selection']['changes']['geometry']['regressed']}=={'prior'}
    from real2sim_builder.files import checkpoint_member
    assert read(checkpoint_member(c.root,best,read(best/'manifest.json'),'metrics.json'))['images'][1]['mae']==.2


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
    assert read(best/'scene.yaml')['objects'][0]['object_asset']['version'] == first['version']
