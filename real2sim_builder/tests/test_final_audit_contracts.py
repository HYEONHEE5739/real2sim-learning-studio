"""Independent cross-phase contracts found during the final Working Tree audit."""
import json

import numpy as np
from PIL import Image

from real2sim_builder.calibration.camera import project_point
from real2sim_builder.calibration.geometry import fit, metrics
from real2sim_builder.files import sha, write
from real2sim_builder.scene import camera_calibration_signature, value
from scene_fixture import camera_project




def _holdout_problem(tmp_path):
    project, scene = camera_project(tmp_path, wrist=True)
    camera = scene['cameras'][0]
    camera['frame'] = 'world'
    camera['K'] = value([[400, 0, 320], [0, 400, 240], [0, 0, 1]], 'optimized')
    pose = np.eye(4)
    pose[:3, 3] = [.03, -.015, .02]
    camera['pose'] = value(pose.tolist(), 'optimized')
    scene['robot_model']['model_sha256'] = sha(project.root / scene['robot_model']['path'])
    evidence = project.evidence
    for index, image in enumerate(evidence['images']):
        path = project.root / ('input/synthetic-' + str(index) + '.png')
        Image.new('RGB', (640, 480), (20 + index * 30, 60, 80)).save(path)
        image.update(camera_type='side', path=path.relative_to(project.root).as_posix(), sha256=sha(path),
                     scene_state_id='layout', resolution=[640, 480], role='capture')
    for row in evidence['landmarks']:
        row['uv'] = project_point(scene, camera, row)[0].tolist()
    write(project.root / 'input/evidence.yaml', evidence)
    return project, scene


def test_consumed_holdout_cannot_be_reused_as_independent_camera_audit(tmp_path):
    project, scene = _holdout_problem(tmp_path)
    evidence_sha = sha(project.root / 'input/evidence.yaml')
    held = [row for row in project.evidence['landmarks'] if row['observation'] == 'pose_3']
    assert metrics(project, scene, held)['count'] == 16
    retained, audit = fit(project, scene, 'quality:camera', {'pixel_uncertainty_px': .1})
    assert audit['status'] == 'NEEDS_MORE_DATA' and 'fresh holdout' in audit['need']
    assert retained == scene
    journal = project.root / 'working/calibration_holdout_usage.jsonl'
    assert 'pose_3' in {identity for line in journal.read_text().splitlines()
                        for identity in json.loads(line)['holdout_observations']}
    assert sha(project.root / 'input/evidence.yaml') == evidence_sha


def test_fresh_fixed_scene_audit_still_reports_its_limited_scope(tmp_path):
    project, scene = _holdout_problem(tmp_path)
    result, report = fit(project, scene, 'quality:camera', {'pixel_uncertainty_px': .1})
    assert report['status'] == 'IMPROVED'
    assert result['cameras'][0]['calibration_quality']['physical_verified'] is False
    assert result['cameras'][0]['pose'] == scene['cameras'][0]['pose']
    assert result['cameras'][0]['K'] == scene['cameras'][0]['K']


def test_repeated_scene_validation_reports_diagnostics_not_independent_geometry_validation(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from real2sim_builder.reconstruction import validate_scene
    project, scene = _holdout_problem(tmp_path)
    # This is a synthetic metric/render contract. Images are returned by an
    # explicit renderer double; the pixel/CAD diagnostics and ledger are real.
    scene['robot_model']['mapping_verified'] = True
    @contextmanager
    def render(project, scene, image, default, folder):
        rgb = np.asarray(Image.open(project.root / image['path']).convert('RGB'))
        yield SimpleNamespace(scene=scene, rgb=lambda _: rgb, mask=lambda *_: np.zeros(rgb.shape[:2], bool))
    monkeypatch.setattr('real2sim_builder.rendering.for_observation', render)
    report, _ = validate_scene(project, scene, SimpleNamespace(engine='mock'), tmp_path / 'validation',
                               {'mae': .12, 'reprojection_px': 5., 'silhouette_iou': .8})
    assert report['passed'] is True  # Declared criteria, never physical/final-test approval.
    assert report['validation_scope'] == 'MULTIPOSE_GEOMETRY_DIAGNOSTIC'
    assert report['independent_verification'] is False
    assert report['final_independent_test'] == 'NOT_RECORDED'
    assert report['physics_status'] == 'PHYSICS_NOT_VALIDATED'
    rows = [json.loads(line) for line in (project.root / 'working/calibration_holdout_usage.jsonl').read_text().splitlines()]
    assert any(row['target'] == 'scene_validation' and row['holdout_observations'] == ['pose_3'] for row in rows)
