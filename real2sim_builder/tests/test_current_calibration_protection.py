"""Calibration and Candidate review leave Current unchanged until explicit promotion."""
import copy
import json

import numpy as np
import pytest
from PIL import Image

from real2sim_builder.calibration.camera import fit_cameras, project_point, landmark_metrics
from real2sim_builder.observations import register_image, register_views
from real2sim_builder.project import Project
from real2sim_builder import agent_workspace, export
from real2sim_builder.automation import reconstruct
from real2sim_builder.candidate import Candidate, project_busy
from real2sim_builder.cli import main
from test_builder_calibration import scene


def landmarks(truth):
    rows = []
    for point in [[-.1, -.1, 0], [.1, -.1, 0], [-.1, .1, 0],
                  [.1, .1, 0], [0, 0, .1], [.04, -.05, .12]]:
        row = {'camera': 'side', 'point_m': point, 'split': 'train'}
        row['uv'] = project_point(truth, truth['cameras'][0], row)[0].tolist()
        rows.append(row)
    return rows


@pytest.mark.parametrize('provenance', ['measured', 'calibrated'])
def test_camera_fitter_never_changes_protected_pose(scene, provenance):
    rows = landmarks(scene)
    scene['cameras'][0]['pose']['value'][0][3] += .035
    scene['cameras'][0]['pose']['provenance'] = provenance
    original = copy.deepcopy(scene)
    result, report = fit_cameras(scene, rows)
    assert result == original and scene == original


def test_estimated_camera_still_uses_metric_landmarks(scene):
    rows = landmarks(scene)
    scene['cameras'][0]['pose']['value'][0][3] += .035
    scene['cameras'][0]['pose']['provenance'] = 'estimated'
    original = copy.deepcopy(scene)
    result, report = fit_cameras(scene, rows)
    assert landmark_metrics(result, rows)['rmse_px'] < .01
    assert result['cameras'][0]['pose']['provenance'] == 'optimized'
    assert result['objects'] == original['objects'] and scene == original


def prepared(tmp_path, scene):
    truth = copy.deepcopy(scene)
    scene['cameras'][0]['pose']['value'][0][3] += .035
    scene['cameras'][0]['pose']['provenance'] = 'estimated'
    scene['objects'][1]['visual'] = {'type': 'unknown'}
    p = Project.create(tmp_path / 'projects', 'Protected Current')
    p.save_scene(scene)
    image = tmp_path / 'input.png'
    Image.new('RGB', (160, 120), 'gray').save(image)
    register_image(p, image, camera='side', camera_type='external', scene_state='fixture')
    evidence = p.read_evidence(resolve=False)
    evidence['landmarks'] = landmarks(truth)
    p.write_evidence(evidence)
    return p


def fit_candidate(owner):
    assert project_busy(owner.project)
    fitted, _ = fit_cameras(owner.scene, owner.project.evidence['landmarks'])
    owner.save(fitted)


@pytest.mark.parametrize('ending,expected', [
    ('needs', 'NEEDS_MORE_DATA'), ('error', 'FAILED'), ('stop', 'STOPPED')])
def test_unsuccessful_reconstruction_and_retry_preserve_current_bytes(tmp_path, scene, monkeypatch, ending, expected):
    p = prepared(tmp_path, scene)
    path = p.root / 'working/current_scene.yaml'
    path.write_bytes(path.read_bytes() + b'\n# preserve prior Current formatting\n')
    before = path.read_bytes()

    def offline_setup(owner, *_):
        fit_candidate(owner)
        if ending == 'error':
            raise RuntimeError('synthetic failure after fitting')
        if ending == 'stop':
            owner.project.control('stop')
            owner.project.checkpoint()
        return None, ['missing geometry']

    monkeypatch.setattr(agent_workspace, '_setup', offline_setup)
    for _ in range(2):
        report = reconstruct(p, candidate='trial')
        assert report['status'] == expected, report
        if ending == 'error':
            assert 'synthetic failure' in report['error']
        assert path.read_bytes() == before and not project_busy(p)
        fitted = Candidate(p, 'trial').scene
        assert landmark_metrics(fitted, p.evidence['landmarks'])['rmse_px'] < .01


def test_reconstruction_keeps_calibrated_distortion_and_source_evidence(tmp_path, scene, monkeypatch):
    scene['cameras'][0]['distortion']['value'] = [.02, -.001, .001, 0., 0.]
    p = prepared(tmp_path, scene)
    original = p.scene
    original['cameras'][0]['pose']['provenance'] = 'calibrated'
    p.save_scene(original)
    current = p.root / 'working/current_scene.yaml'
    evidence = p.root / 'input/evidence.yaml'
    before = current.read_bytes(), evidence.read_bytes()

    def offline_setup(owner, *_):
        fit_candidate(owner)
        return None, ['missing geometry']

    monkeypatch.setattr(agent_workspace, '_setup', offline_setup)
    assert reconstruct(p, candidate='trial')['status'] == 'NEEDS_MORE_DATA'
    assert Candidate(p, 'trial').scene['cameras'] == original['cameras']
    assert (current.read_bytes(), evidence.read_bytes()) == before


@pytest.mark.parametrize('invalid,reason', [('protected', 'Protected'), ('matrix', 'finite 4x4')])
def test_candidate_rejects_invalid_fit_before_writing_either_scene(tmp_path, scene, invalid, reason):
    p = prepared(tmp_path, scene)
    owner = Candidate.create(p, 'trial')
    paths = [p.root / 'working/current_scene.yaml', owner.root / 'candidate_scene.yaml']
    before = [path.read_bytes() for path in paths]
    proposal, _ = fit_cameras(owner.scene, p.evidence['landmarks'])
    if invalid == 'protected':
        proposal['objects'][0]['dimensions']['value'][0] *= 2
    else:
        proposal['cameras'][0]['pose']['value'][0][0] = np.nan
    with pytest.raises(ValueError, match=reason):
        owner.save(proposal)
    assert [path.read_bytes() for path in paths] == before


@pytest.mark.parametrize('export_fails', [False, True])
def test_cli_review_never_replaces_current_before_explicit_promotion(tmp_path, scene, monkeypatch, capsys, export_fails):
    p = prepared(tmp_path, scene)
    ready = p.scene
    ready['objects'][1]['visual'] = {'type': 'box'}
    p.save_scene(ready)
    path = p.root / 'working/current_scene.yaml'
    path.write_bytes(path.read_bytes() + b'\n# preserve during review\n')
    before = path.read_bytes()

    def offline_review(project, *, candidate, **_):
        owner = Candidate.create(project, candidate)
        fit_candidate(owner)
        evidence = project.evidence
        anchors = dict(source='measured', evidence=['synthetic landmarks'],
                       world_points_m=[row['point_m'] for row in evidence['landmarks']],
                       uv_px=[row['uv'] for row in evidence['landmarks']])
        registration = register_views(owner, {evidence['images'][0]['id']: anchors})
        assert registration['views'], registration
        assert owner.evaluate('mujoco', policy='review')['images']
        return dict(status='DRAFT_READY', selected_checkpoint='trial', needs=[])

    monkeypatch.setattr(agent_workspace, 'run_workspace', offline_review)
    if export_fails:
        def fail(*args, **kwargs):
            raise RuntimeError('synthetic exporter failure')
        monkeypatch.setattr(export, 'export_revision', fail)
    assert main(['reconstruct', str(p.root), '--candidate', 'trial']) == 0
    report = json.loads(capsys.readouterr().out)
    assert path.read_bytes() == before and not project_busy(p)
    if export_fails:
        assert report['export_status'] == 'FAILED' and 'synthetic exporter failure' in report['needs'][-1]
        assert 'review_package' not in report
        return
    assert report['export_status'] == 'REVIEW_PACKAGE_READY', report
    export.verify_package(report['review_package']['path'])
    assert main(['candidate', str(p.root), 'promote', 'trial', '--policy', 'review']) == 0
    assert json.loads(capsys.readouterr().out)['acceptance'] == 'DRAFT'
    assert path.read_bytes() != before and not project_busy(p)
    assert landmark_metrics(p.scene, p.evidence['landmarks'])['rmse_px'] < .01
    assert p.scene['objects'] == ready['objects']


def test_corrupt_current_is_reported_without_leaking_worker_lock(tmp_path, monkeypatch):
    import yaml
    p = Project.create(tmp_path / 'projects', 'Invalid Current')
    current = p.root / 'working/current_scene.yaml'
    current.write_bytes(b'scene: [\n')
    before = current.read_bytes()
    monkeypatch.setattr(agent_workspace, 'run_workspace', lambda *a, **kw: pytest.fail('invalid Scene launched an Agent'))
    with pytest.raises(yaml.YAMLError):
        reconstruct(p, candidate='trial')
    assert current.read_bytes() == before and not project_busy(p)
