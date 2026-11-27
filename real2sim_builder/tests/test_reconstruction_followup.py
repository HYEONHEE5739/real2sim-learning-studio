"""Follow-up contracts: synthetic inputs only; no model or simulator Forward."""
import copy
import numpy as np
import pytest


def validity(**changes):
    return {'validity':'yes','identity_preserved':True,'other_objects_present':False,
        'uncertain':True,'reason':'Hidden back surface cannot be observed',
        'assessment':{'observed_shape_preserved':True,'foreground_valid':True,'measurement_consistent':True,
                      'uncertainties':['HIDDEN_GEOMETRY','UNMEASURED_DIMENSIONS']},**changes}






def relation(kind,statement,bindings,measurements,reference=None,quote=None):
    import re
    return {'relation':kind,'statement_quote':statement,'relation_quote':quote or {'cube':'정육면체','cylinder':'지름','axes':'치수','equal_dimensions':'같은 치수','same_product':'같은 제품'}[kind],
        'bindings':[{'object_id':name,'subject_quote':subject}for name,subject in bindings],
        'measurements':[{'field':field,'axis_quote':axis,'value_quote':number+unit,'value':number,'unit':unit,
            'clause_quote':re.search(re.escape(axis)+r'[^0-9]*'+re.escape(number+unit),statement).group()}for field,axis,number,unit in measurements],
        'reference_object_id':reference}


def parse_relations(rows,text):
    import hashlib
    from test_modeling_handoff import semantic_reply
    from real2sim_builder.authoring import parse_scene_analysis
    answer=semantic_reply(rows,text)
    return parse_scene_analysis(answer,{'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest()})


def geometry(kind,dims,text,relations):
    return {'kind':kind,'dimensions_m':dims,'source':'user_memo','evidence_quote':text,
        'evidence':[],'wall_m':None,'support':None,'measurement_claims':[],'dimension_relations':relations}


def test_three_colored_cubes_share_explicit_edge_with_each_id_bound():
    text='빨간색, 파란색, 초록색 블록은 각각 한 변이 24mm인 정육면체다.'
    bindings=[('red_block','빨간색'),('blue_block','파란색'),('green_block','초록색')]
    r=relation('cube',text,bindings,[('edge','한 변','24','mm')])
    rows=[{'id':name,'prompt':subject+' 블록','role':'manipulable_object','geometry':geometry('box',[.024]*3,text,[r])}for name,subject in bindings]
    parsed=parse_relations(rows,text)
    assert set(parsed)=={n for n,_ in bindings}
    for obj in parsed.values():
        assert obj['geometry']['dimensions_m']==[.024]*3
        assert obj['geometry']['numeric_evidence_verified']is True
        assert obj['geometry']['dimension_relations']==[r]
        assert obj['geometry']['semantics_verified']is False


def test_cylinder_diameter_height_are_separate_not_copied_to_z():
    text='컵의 지름은 8cm이고 높이는 10cm다.'
    r=relation('cylinder',text,[('cup','컵')],[('diameter','지름','8','cm'),('z','높이','10','cm')])
    rows=[{'id':'cup','prompt':'컵','role':'receptacle','geometry':geometry('container',[.08,.08,.1],text,[r])}]
    parsed=parse_relations(rows,text)['cup']['geometry']
    assert parsed['numeric_evidence_verified']is True and parsed['dimensions_m'][2]==.1
    rows[0]['geometry']['dimensions_m'][2]=.08
    with pytest.raises(ValueError,match='relation|dimension'):parse_relations(rows,text)


@pytest.mark.parametrize('fault',['unit','axis','object','ambiguous','equal_estimate'])
def test_invalid_relation_evidence_never_becomes_measured(fault):
    text='red cube edge 24mm.'
    r=relation('cube',text,[('red','red')],[('edge','edge','24','mm')],quote='cube')
    rows=[{'id':'red','prompt':'red cube','role':'manipulable_object','geometry':geometry('box',[.024]*3,text,[r])}]
    if fault=='unit':r['measurements'][0]['unit']='cm'
    elif fault=='axis':r['measurements'][0]['field']='z'
    elif fault=='object':r['bindings'][0]['object_id']='other'
    elif fault=='ambiguous':rows.append({'id':'red2','prompt':'red cube','role':'manipulable_object','geometry':None})
    else:
        text='red and blue have same dimensions.'
        rows[0]['geometry']=geometry('box',[.024]*3,text,[])
        eq=relation('equal_dimensions',text,[('red','red'),('blue','blue')],[],reference='red',quote='same dimensions')
        rows.append({'id':'blue','prompt':'blue cube','role':'manipulable_object','geometry':geometry('box',[.024]*3,text,[eq])})
    with pytest.raises(ValueError):parse_relations(rows,text)


def world_anchors(scale=2.):
    from scipy.spatial.transform import Rotation
    x=np.array([[0,0,0],[.1,0,0],[0,.1,0],[0,0,.1],[.07,.08,.04]])
    R=Rotation.from_euler('xyz',[.1,.2,.3]).as_matrix();t=np.array([.2,-.3,.04])
    return [{'id':str(i),'group_id':str(i),'split':'validation'if i==4 else'train',
        'support_point':p.tolist(),'robot_world_point_m':(scale*R@p+t).tolist(),
        'source':'measured','evidence':['independent surveyed point correspondence']}for i,p in enumerate(x)]












def test_radius_and_length_width_thickness_have_explicit_axes():
    text='cylinder radius 4cm height 10cm.'
    r=relation('cylinder',text,[('cyl','cylinder')],[('radius','radius','4','cm'),('z','height','10','cm')],quote='cylinder')
    parsed=parse_relations([{'id':'cyl','prompt':'cylinder','role':'manipulable_object','geometry':geometry('cylinder',[.08,.08,.1],text,[r])}],text)
    assert parsed['cyl']['geometry']['numeric_evidence_verified']
    text='plate dimensions length 20cm width 10cm thickness 5mm.'
    r=relation('axes',text,[('plate','plate')],[('x','length','20','cm'),('y','width','10','cm'),('z','thickness','5','mm')],quote='dimensions')
    parsed=parse_relations([{'id':'plate','prompt':'plate','role':'manipulable_object','geometry':geometry('box',[.2,.1,.005],text,[r])}],text)
    assert parsed['plate']['geometry']['numeric_evidence_verified']


def test_explicit_same_product_can_derive_only_grounded_dimensions():
    text='red cube edge 24mm. red and blue are same product.'
    r=relation('cube','red cube edge 24mm.',[('red','red')],[('edge','edge','24','mm')],quote='cube')
    eq=relation('same_product','red and blue are same product.',[('red','red'),('blue','blue')],[],reference='red',quote='same product')
    rows=[{'id':name,'prompt':name+' cube','role':'manipulable_object','geometry':geometry('box',[.024]*3,text,relations)}for name,relations in [('blue',[eq]),('red',[r])]]
    parsed=parse_relations(rows,text)
    assert parsed['blue']['geometry']['numeric_evidence_verified']
    assert parsed['blue']['geometry']['derivation']['verified_dimensions']==dict(x=.024,y=.024,z=.024)








def test_korean_subject_fragment_and_unbound_second_size_are_not_measurements():
    text='컵받침의 지름은 8cm다.'
    r=relation('cylinder',text,[('cup','컵')],[('diameter','지름','8','cm')])
    rows=[{'id':'cup','prompt':'컵','role':'receptacle','geometry':geometry('container',[.08,.08,None],text,[r])}]
    with pytest.raises(ValueError,match='subject'):parse_relations(rows,text)
    text='red cube edge 24mm and blue cube edge 30mm.'
    r=relation('cube',text,[('red','red'),('blue','blue')],[('edge','edge','24','mm')],quote='cube')
    rows=[{'id':name,'prompt':name+' cube','role':'manipulable_object','geometry':geometry('box',[.024]*3,text,[r])}for name in('red','blue')]
    with pytest.raises(ValueError,match='numeric'):parse_relations(rows,text)


def test_derived_memo_size_cannot_override_existing_measured_asset(tmp_path):
    from real2sim_builder.authoring import geometry_specs
    from real2sim_builder.scene import empty
    from real2sim_builder.initialization import measured_geometry
    text='red cube edge 24mm.'
    r=relation('cube',text,[('red','red')],[('edge','edge','24','mm')],quote='cube')
    parsed=parse_relations([{'id':'red','prompt':'red cube','role':'manipulable_object','geometry':geometry('box',[.024]*3,text,[r])}],text)
    original=measured_geometry(empty('protected'),[{'id':'red','kind':'box','dimensions_m':[.03]*3,'evidence':['existing caliper measurement']}])
    before=copy.deepcopy(original)
    with pytest.raises(ValueError,match='conflict|locked'):geometry_specs({'objects':parsed},original)
    assert original==before
