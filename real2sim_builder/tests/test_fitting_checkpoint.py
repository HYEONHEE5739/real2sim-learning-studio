"""Workspace checkpoint selection and retained evidence."""
import pytest
from real2sim_builder.project import Project,Candidate
from real2sim_builder.files import write,read
from real2sim_builder.automation import retain_fitting


@pytest.mark.parametrize(('wrist_after', 'expected'), [(4.00001, 'IMPROVED'), (4.01, 'REGRESSED')])
def test_fitting_selection_ignores_subpixel_noise_but_blocks_wrist_regression(wrist_after, expected):
    from real2sim_builder.automation import compare_fitting_scores, fitting_scores

    def scores(side, wrist):
        return fitting_scores({'validation_guards_selection': True, 'images': [
            {'image_id': 'side', 'camera_type': 'side', 'split': 'train',
             'objects': [{'object_id': 'block', 'center_error_px': side}]},
            {'image_id': 'wrist', 'camera_type': 'wrist', 'split': 'validation',
             'objects': [{'object_id': 'block', 'center_error_px': wrist}]},
        ]})

    before = scores(3.0, 4.0)
    comparison = compare_fitting_scores(scores(1.0, wrist_after), before)
    assert comparison['status'] == expected
    geometry = comparison['changes']['geometry']
    assert [row['image_id'] for row in geometry['improved']] == ['side']
    assert [row['image_id'] for row in geometry['regressed']] == (
        ['wrist'] if expected == 'REGRESSED' else [])
    assert compare_fitting_scores(scores(3.0, 4.00001), before)['status'] == 'NO_CHANGE'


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
    preview=c.root/'fitting/final/previews/w/real.png';preview.parent.mkdir(parents=True);preview.write_bytes(b'first')
    write(c.root/'metrics.json',metrics(p,c,.1))
    best=retain_fitting(c,None,{'status':'NOT_VERIFIED'})
    write(cfg,{'round':2});preview.write_bytes(b'second');write(c.root/'metrics.json',metrics(p,c,.3))
    assert retain_fitting(c,best,{'status':'NOT_VERIFIED'})==best
    assert read(best/'files/reconstruction-config.yaml') == {'round': 1}
    assert (best/'files/fitting/final/previews/w/real.png').read_bytes() == b'first'
    assert read(best/'files/metrics.json')['input_signature'] == read(best/'manifest.json')['signature']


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
    assert read(best/'files/metrics.json')['images'][1]['mae']==.2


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
