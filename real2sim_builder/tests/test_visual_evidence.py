from PIL import Image
import pytest
from real2sim_builder.project import Project
from real2sim_builder.candidate import Candidate
from real2sim_builder.files import read,sha


def test_evidence_does_not_fabricate_images_or_accept_escape_or_symlinks(tmp_path):
    from real2sim_builder.visual_evidence import record
    project=Project.create(tmp_path/'projects','Evidence')
    candidate=Candidate.create(project,'auto')
    missing=candidate.root/'missing.png'
    with pytest.raises(ValueError,match='Missing'):record(candidate,'01_scene_analysis','COMPLETE',images=[missing])
    outside=tmp_path/'outside.png';Image.new('RGB',(5,5)).save(outside)
    with pytest.raises(ValueError,match='outside'):record(candidate,'01_scene_analysis','COMPLETE',images=[outside])
    link=candidate.root/'link.png';link.symlink_to(outside)
    with pytest.raises(ValueError,match='symlink|outside'):record(candidate,'01_scene_analysis','COMPLETE',images=[link])
    with pytest.raises(ValueError):record(candidate,'../../escape','COMPLETE')
    assert not(candidate.root/'evidence/index.json').exists()


def test_evidence_index_escapes_model_text_and_records_files_sha(tmp_path):
    from real2sim_builder.visual_evidence import record
    project=Project.create(tmp_path,'Evidence');candidate=Candidate.create(project,'auto')
    script=candidate.root/'author.py';script.write_text('# retained actual Blender script\n')
    stage=record(candidate,'workspace_draft','FAILED',files=[script],summary='<script>bad()</script>',details={'reused':False,'unverified':['back side']})
    entry=read(stage/'stage.json');assert entry['files'][0]['sha256']==sha(script)
    html=(candidate.root/'evidence/index.html').read_text()
    assert '<script>bad()'not in html and '&lt;script&gt;'in html
    assert entry['status']=='FAILED'and not entry['images']
