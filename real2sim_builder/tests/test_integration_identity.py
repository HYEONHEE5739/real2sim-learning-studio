"""Instance identity and independent authoring, using synthetic observations."""
import copy
import numpy as np
from PIL import Image
from real2sim_builder.project import Project,Candidate
from real2sim_builder.files import sha
from real2sim_builder.authoring import modeling_groups


def test_product_similarity_never_automatically_shares_new_assets(tmp_path):
    p=Project.create(tmp_path,'two cups');c=Candidate.create(p,'draft')
    objects={name:{'prompt':'paper cup','category':'cup','asset_group':'same_product',
        'asset_group_relation':{'status':'CONFIRMED','provenance':'user_declared','evidence':['same product']}}
        for name in ('cup_one','cup_two')}
    groups,_=modeling_groups(c,{'objects':objects},{})
    assert set(groups)=={'cup_one','cup_two'}
    assert groups['cup_one']['members']==['cup_one']
    assert groups['cup_two']['members']==['cup_two']






def test_codex_plan_chooses_representative_views_and_no_asset_groups(tmp_path):
    from real2sim_builder.authoring import scene_analysis_schema,parse_scene_analysis
    from real2sim_builder.evidence import save_scene_memo
    p=Project.create(tmp_path,'plan');memo=save_scene_memo(p,'two cups')
    schema=scene_analysis_schema()
    assert 'asset_groups'not in schema['properties']
    obj={'id':'cup_one','prompt':'cup','role':'receptacle','category':'cup','modeling_notes':'',
         'geometry':None,'representative_view':{'image_id':'clear','evidence':'separate visible cup'},
         'observations':[{'image_id':'clear','box_xyxy':[2,2,10,10],'evidence':'visible rim',
                          'points':[{'xy':[5,5],'label':1}]}]}
    answer={'scene_memo_sha256':memo['sha256'],'objects':[obj],'task':None,'needs':[]}
    objects=parse_scene_analysis(answer,memo,['occluded','clear'])
    assert objects['cup_one']['representative_view']=='clear'
    assert 'asset_group'not in objects['cup_one']
    assert objects['cup_one']['images']['clear']['points']==[{'xy':[5,5],'label':1}]


def test_existing_shared_asset_keeps_bindings_but_new_model_is_isolated(tmp_path):
    from real2sim_builder.authoring import attach_modeled_assets,modeling_tasks
    from real2sim_builder.object_assets import register_object_asset,instance_operation
    from test_object_assets import asset_fixture
    p=Project.create(tmp_path/'projects','preserved shared');c=Candidate.create(p,'draft')
    asset=register_object_asset(p,asset_fixture(tmp_path/'asset'),asset_id='old_cups')
    for name in ('a','b'):c.edit([instance_operation(p,asset['manifest'],name,role='receptacle')])
    original=copy.deepcopy(c.scene);digest=sha(p.root/asset['manifest'])
    config={'objects':{n:{'prompt':'cup','asset_group':'old_cups'}for n in ('a','b')}}
    assert modeling_tasks(c,config,{})['pending']==[]
    assert attach_modeled_assets(c,config,{})['attached']==[]
    config['objects']['a'].update(asset_manifest=asset['manifest'],modeling_action='new')
    groups,_=modeling_groups(c,config,{})
    assert groups['a']['members']==['a'] and groups['b']['members']==['b']
    assert modeling_tasks(c,config,{})['pending']==['a']
    assert c.scene==original and sha(p.root/asset['manifest'])==digest


def test_independent_asset_preserves_codex_memo_change_diagnostics(tmp_path):
    from real2sim_builder.evidence import save_scene_memo
    p=Project.create(tmp_path,'memo change');c=Candidate.create(p,'draft')
    old=save_scene_memo(p,'a cup');save_scene_memo(p,'change its height')
    config={'objects':{'cup':{'prompt':'cup','asset_group':'old_product',
        'asset_group_relation':{'status':'CONFIRMED','provenance':'user_declared',
          'memo_sha256':old['sha256'],'change_kind':'geometry','evidence':['old memo']}}}}
    groups,_=modeling_groups(c,config,{})
    assert groups['cup']['memo_relation_stale']
    assert groups['cup']['relations'][0]['change_kind']=='geometry'
