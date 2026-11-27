"""Gate policy regressions: synthetic arrays and fake workers only, no models."""
from pathlib import Path
import copy
import numpy as np
import pytest
from PIL import Image
from real2sim_builder.files import read, write, sha


def stage_config():
    return {'scene_state_id':'layout','support':{'frame_selection':{'mode':'heuristic','min_component_px':4}}}


def assessment(**changes):
    return {'identity':'IDENTIFIED','box':'ASSOCIATED','memo':'CONSISTENT',
            'uncertainties':['HIDDEN_GEOMETRY','UNMEASURED_DIMENSIONS','FRONT'],**changes}


class ScopedModels(DecompositionModels):
    def __init__(self,identity='IDENTIFIED'):
        super().__init__();self.identity=identity
    def __call__(self,op,req,folder):
        response=super().__call__(op,req,folder)
        if op=='vlm'and req.get('task')=='scene_instances':
            response['answer'].update(uncertain=bool(response['answer']['objects']),memo_consistent=True)
            for obj in response['answer']['objects']:obj['assessment']=assessment(identity=self.identity)
        return response












def dimension_reply(text,claims=None,dimensions=None):
    from test_modeling_handoff import semantic_reply
    geometry={'kind':'container','dimensions_m':dimensions or[None,None,.1],'source':'user_memo',
        'evidence_quote':text,'evidence':[],'wall_m':None,'support':None}
    if claims is not None:geometry['measurement_claims']=claims
    return semantic_reply([{'id':'cup','prompt':'cup','role':'receptacle','geometry':geometry}],text)


def claim(unit='mm',value='100',**kw):
    return {'field':'z','object_id':'cup','subject_quote':'cup','axis_quote':'height',
            'statement_quote':'cup height '+value+unit,'value_quote':value+unit,'value':value,'unit':unit,**kw}


@pytest.mark.parametrize('unit,value',[('mm','100'),('cm','10'),('m','0.1')])
def test_memo_numeric_witness_units_are_verified_before_measured(unit,value):
    import hashlib
    from real2sim_builder.authoring import parse_scene_analysis
    text='cup height '+value+unit;memo={'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest()}
    parsed=parse_scene_analysis(dimension_reply(text,[claim(unit,value)]),memo)
    assert parsed['cup']['geometry']['provenance']=='measured'
    assert parsed['cup']['geometry']['numeric_evidence_verified']is True


@pytest.mark.parametrize('change',[{'value':'1000'},{'field':'x'},{'object_id':'other'},{'subject_quote':'other'},{'axis_quote':'width'}])
def test_memo_bad_numeric_subject_or_axis_claim_never_becomes_measured(change):
    import hashlib
    from real2sim_builder.authoring import parse_scene_analysis
    text='cup height 100mm; other width 200mm';memo={'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest()}
    with pytest.raises(ValueError):parse_scene_analysis(dimension_reply(text,[claim(**change)]),memo)


def test_legacy_quote_only_geometry_is_not_promoted_to_measured():
    import hashlib
    from real2sim_builder.authoring import parse_scene_analysis
    text='cup height 100mm';memo={'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest()}
    parsed=parse_scene_analysis(dimension_reply(text),memo)
    assert parsed['cup']['geometry']['provenance']=='estimated'
    assert parsed['cup']['geometry']['measurement_review']=='UNVERIFIED_NUMERIC_EVIDENCE'




















def test_same_memo_subject_cannot_transfer_different_numbers_between_instances():
    import hashlib
    from real2sim_builder.authoring import parse_scene_analysis
    text='cup height 100mm. cup height 200mm.';memo={'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest()}
    a=dimension_reply(text,[claim(statement_quote='cup height 100mm.')])
    b=copy.deepcopy(a['objects'][0]);b['id']='cup_other';b['geometry']['dimensions_m'][2]=.2
    b['geometry']['measurement_claims']=[claim(value='200',value_quote='200mm',object_id='cup_other',statement_quote='cup height 200mm.')]
    a['objects'].append(b)
    with pytest.raises(ValueError,match='subject'):parse_scene_analysis(a,memo)








def test_korean_literal_scalar_with_explicit_subject_and_axis_is_checked():
    import hashlib
    from real2sim_builder.authoring import parse_scene_analysis
    text='컵 높이는 100mm야.';memo={'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest()}
    reply=dimension_reply(text,[claim(subject_quote='컵',axis_quote='높이',statement_quote=text)])
    reply['objects'][0]['prompt']='컵'
    assert parse_scene_analysis(reply,memo)['cup']['geometry']['numeric_evidence_verified']is True










@pytest.mark.parametrize('text,witness,dimensions',[
    ('othercup height 100mm',claim(statement_quote='othercup height 100mm'),[None,None,.1]),
    ('cup box 100mm',claim(field='x',axis_quote='x',statement_quote='cup box 100mm'),[.1,None,None]),
])
def test_measurement_labels_cannot_be_substrings_of_other_subjects_or_words(text,witness,dimensions):
    import hashlib
    from real2sim_builder.authoring import parse_scene_analysis
    memo={'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest()}
    with pytest.raises(ValueError,match='subject/axis'):
        parse_scene_analysis(dimension_reply(text,[witness],dimensions),memo)
