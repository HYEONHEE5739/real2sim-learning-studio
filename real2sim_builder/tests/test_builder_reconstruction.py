"""Image-only drafts keep unresolved geometry explicit; no retired Scan route."""
from PIL import Image
from real2sim_builder.project import Project




def test_validation_report_completes_with_no_images_and_no_fake_pass(tmp_path):
    from real2sim_builder.reconstruction import validate_scene
    from test_builder_export import legacy_scene
    p=Project.create(tmp_path/'projects','validation');p.save_scene(legacy_scene())
    report,rendered=validate_scene(p,p.scene,None,tmp_path/'review',{'mae':.1,'silhouette_iou':.8,'reprojection_px':3.})
    assert report['passed'] is False and report['physics_status']=='PHYSICS_NOT_VALIDATED'
    assert report['input_signature']==p.signature() and 'diagnosis' in report and 'coverage' in report
    assert rendered=={}


def test_review_promotes_draft_even_when_scores_fail_but_independent_approval_requires_unused_evidence(tmp_path):
    import pytest
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import write
    from real2sim_builder.observations import _record_holdout_usage
    from real2sim_builder.reconstruction import _independent_inputs
    from test_builder_export import legacy_scene

    project = Project.create(tmp_path, 'review policy')
    project.save_scene(legacy_scene())
    owner = Candidate.create(project, 'review')
    write(owner.root/'metrics.json', {'input_signature':project.signature(owner.scene),'images':[{'mae':.5}],
                                   'evaluation_policy':'review','passed':False,'threshold_passed':False})
    with pytest.raises(ValueError, match='fresh independent'):
        owner.promote(policy='independent')
    assert owner.promote(policy='review')['acceptance'] == 'DRAFT'

    held = {'id':'held','group_id':'new_group','sha256':'a'*64,'split':'validation','eligible':True}
    assert _independent_inputs(project,[held])
    _record_holdout_usage(project,[held],project.scene,'candidate_comparison')
    assert not _independent_inputs(project,[held])
    assert not _independent_inputs(project,[{**held,'id':'same_capture_relabelled','group_id':'renamed'}])


def test_independent_evaluate_uses_a_fresh_holdout_once(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    import numpy as np
    from real2sim_builder import rendering, validation
    from real2sim_builder.files import sha
    from real2sim_builder.reconstruction import validate_scene
    from test_builder_export import legacy_scene

    project = Project.create(tmp_path/'scenes', 'independent policy')
    scene = legacy_scene()
    project.save_scene(scene)
    rgb_path = project.root/'input/held.png'
    rgb = np.full((120,160,3),100,np.uint8)
    Image.fromarray(rgb).save(rgb_path)
    data = project.read_evidence(resolve=False)
    data['images'].append({'id':'held','split':'validation','camera':'side','resolution':[160,120],
                           'path':'input/held.png','sha256':sha(rgb_path),'group_id':'held_group','eligible':True})
    project.write_evidence(data)

    @contextmanager
    def for_observation(*args):
        yield SimpleNamespace(scene=scene, rgb=lambda _:rgb)

    monkeypatch.setattr(rendering, 'for_observation', for_observation)
    monkeypatch.setattr(validation,'view_object_metrics',lambda *a:(
        [{'object':obj['id'],'iou':1.,'center_error_px':0.} for obj in scene['objects']],{}))
    report, _ = validate_scene(project, scene, None, tmp_path/'review', policy='review')
    assert report['validation_scope'] == 'REVIEW_DRAFT' and not report['images']
    report, _ = validate_scene(project, scene, None, tmp_path/'first', policy='independent')
    assert report['passed'] and report['independent_verification'], report
    report, _ = validate_scene(project, scene, None, tmp_path/'repeat', policy='independent')
    assert not report['passed'] and report['final_independent_test'] == 'FAILED'
