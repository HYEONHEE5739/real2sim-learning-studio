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


def test_evidence_accepts_workspace_alias_and_rejects_internal_symlink(tmp_path):
    from real2sim_builder.visual_evidence import record

    project = Project.create(tmp_path / 'workspace' / 'scenes', 'Evidence')
    candidate = Candidate.create(project, 'auto')
    source = candidate.root / 'frames' / 'result.png'
    source.parent.mkdir()
    Image.new('RGB', (5, 5)).save(source)
    alias = tmp_path / 'alias'
    alias.symlink_to(project.workspace, target_is_directory=True)
    alias_source = alias / source.relative_to(project.workspace)

    stage = record(candidate, 'comparison', 'COMPLETE', images=[alias_source])
    image, = stage['images']
    assert image['source'] == source.relative_to(project.root).as_posix()
    assert image['sha256'] == sha(source)

    shared = project.workspace / 'object_assets' / 'cup' / 'v001' / 'reference.png'
    shared.parent.mkdir(parents=True)
    Image.new('RGB', (5, 5), 'blue').save(shared)
    stage = record(candidate, 'comparison', 'COMPLETE', images=[alias / shared.relative_to(project.workspace)])
    image, = stage['images']
    assert image['source'] == '../../object_assets/cup/v001/reference.png'
    assert image['sha256'] == sha(shared)

    link = candidate.root / 'local_link'
    link.symlink_to(source.parent, target_is_directory=True)
    with pytest.raises(ValueError, match='symlink'):
        record(candidate, 'comparison', 'COMPLETE', images=[alias / (link / source.name).relative_to(project.workspace)])


def test_evidence_index_escapes_model_text_and_records_files_sha(tmp_path):
    from real2sim_builder.visual_evidence import record
    project=Project.create(tmp_path,'Evidence');candidate=Candidate.create(project,'auto')
    script=candidate.root/'author.py';script.write_text('# retained actual Blender script\n')
    stage=record(candidate,'workspace_draft','FAILED',files=[script],summary='<script>bad()</script>',details={'reused':False,'unverified':['back side']})
    entry=read(candidate.root/'evidence/index.json')['stages'][0]
    assert entry==stage and entry['files'][0]['sha256']==sha(script)
    assert not (candidate.root/'evidence/workspace_draft').exists()
    html=(candidate.root/'evidence/index.html').read_text()
    assert '<script>bad()'not in html and '&lt;script&gt;'in html
    assert entry['status']=='FAILED'and not entry['images']


def test_rebuild_dashboard_from_saved_views_without_extra_index(tmp_path):
    from real2sim_builder.files import write
    from real2sim_builder.visual_evidence import rebuild_index

    candidate = tmp_path/'auto_003'
    root = candidate/'evidence'
    root.mkdir(parents=True)
    (root/'index.html').write_text('legacy')
    write(candidate/'candidate.json', {})
    write(candidate/'reconstruction.json', {'status': 'DRAFT_READY'})
    source = candidate/'fitting/final'
    review = candidate/'workspace/validations/review_003'
    rows = [
        {'image_id': f'pose_{i}', 'camera_type': camera, 'split': 'train',
         'objects': [{'object_id': 'cup', 'landmark_rmse_px': float(i + 1)}]}
        for i, camera in enumerate(['side']*4 + ['wrist'])
    ]
    metrics = {'input_signature': {'target_sha256': 'fixture'}, 'images': rows}
    for folder in (source, review/'comparison'):
        write(folder/'metrics.json', metrics)
        for row in rows:
            dest = folder/'previews'/row['image_id']
            dest.mkdir(parents=True)
            Image.new('RGB', (24, 8), 'blue').save(dest/'side_by_side.png')
    write(review/'baseline/metrics.json', {**metrics, 'images': [
        {**r, 'objects': [{'object_id':'cup', 'landmark_rmse_px': 6.0}]} for r in rows]})
    write(review/'selection.json', {'status':'IMPROVED'})
    write(candidate/'workspace/work/experiments/not_official/metrics.json', metrics)
    source_files = {p: sha(p) for p in candidate.rglob('*') if p.is_file() and root not in p.parents}

    page_path = rebuild_index(candidate)
    page = page_path.read_text()
    assert not (root/'index.legacy.html').exists()
    assert page.index('FINAL_SUMMARY') < page.index('03_iteration_001')
    assert 'IMPROVED' in page and '-2.25 px' in page and '개별 뷰 상세 보기' in page
    assert 'not_official' not in page
    assert 'Native 실루엣 미저장' in page
    assert {p.name for p in (root/'dashboard/final').glob('*.png')} == {
        f'{camera}_{view}_sheet.png' for camera in ('side', 'wrist')
        for view in ('side_by_side', 'overlay', 'diff', 'outline')
    }
    with Image.open(root/'dashboard/final/side_overlay_sheet.png') as sheet:
        assert sheet.size == (3*336, 2*290)
    assert all(sha(p) == checksum for p, checksum in source_files.items())
    assert not (source/'previews/pose_0/overlay.png').exists()
    rebuild_index(candidate)
    assert not (root/'index.legacy.html').exists()


def test_manifest_publication_deduplicates_valid_pngs_and_survives_interruption(tmp_path, monkeypatch):
    import os

    from real2sim_builder.files import comparison_manifest, evidence_member
    from real2sim_builder.visual_evidence import (comparison_image, publish_comparison, publish_final_comparison,
                                                selected_comparison)

    project = Project.create(tmp_path/'scenes', 'atomic evidence')
    owner = Candidate.create(project, 'draft')
    first, second = (owner.root/f'workspace/validations/review_00{index}/comparison' for index in (1, 2))
    for source in (first, second):
        path = source/'previews/pair_x_side/diff.png'
        path.parent.mkdir(parents=True)
        Image.new('RGB', (8, 5), 'blue').save(path)
    Image.new('RGB', (8, 5), 'red').save(second/'previews/pair_x_side/outline.png')

    real_replace = os.replace
    def interrupt(temp, destination):
        if destination.parent.name == 'assets':
            assert sha(temp) == destination.stem
            assert not destination.exists()
            raise InterruptedError('before publish')
        real_replace(temp, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'replace', interrupt)
        with pytest.raises(InterruptedError, match='before publish'):
            publish_comparison(owner, first)
    assert not list((owner.root/'evidence/assets').iterdir())
    assert not (first/'manifest.json').exists()
    assert (first/'previews/pair_x_side/diff.png').is_file()

    for source in (first, second):
        publish_comparison(owner, source)
        assert not (source/'previews').exists()

    first_path = comparison_image(owner.root, first, 'pair_x_side', 'diff')
    assert first_path == comparison_image(owner.root, second, 'pair_x_side', 'diff')
    assert len(list((owner.root/'evidence/assets').glob('*.png'))) == 2
    publish_final_comparison(owner, second)
    assert selected_comparison(owner.root, owner.root/'fitting/final') == second
    assert {path.name for path in (owner.root/'fitting/final').iterdir()} == {'manifest.json'}

    first_path.write_bytes(b'corrupt')
    checksum = comparison_manifest(owner.root, first)['images']['previews/pair_x_side/diff.png']
    with pytest.raises(ValueError, match='Evidence SHA mismatch'):
        evidence_member(owner.root, checksum)


def test_builder_source_has_no_workbench_imports():
    import ast
    from pathlib import Path
    import real2sim_builder

    imports = set()
    for path in Path(real2sim_builder.__file__).parent.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                imports.add(node.module)
            elif isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
    assert not {name for name in imports if name.split('.')[0] == 'robot_learning_workbench'}
