"""Bounded reconstruction review and measured/image-based initialization."""
from PIL import Image, ImageOps
from pathlib import Path
import copy
from real2sim_builder.scene import local_path, validate
import numpy as np
from real2sim_builder.files import read, write
from .initialization import apply_geometry_constraints, constrain


def missing_geometry(scene):
    needs = []
    if not scene['objects']:
        needs.append({'need': 'metric dimensions and pose of one support surface, with its visible corners identified', 'reason': 'Images alone do not determine metric scale, depth or hidden object geometry'})
    for camera in scene['cameras']:
        if camera['K']['value'] is None:
            needs.append({'need': f"{camera['id']}: camera intrinsics at the input resolution", 'reason': 'Pixel size cannot be separated from focal length and scene scale'})
        if camera['pose']['value'] is None:
            needs.append({'need': f"{camera['id']}: at least four non-collinear 3D/2D correspondences", 'reason': 'Camera extrinsics are not observable from the current evidence'})
    for obj in scene['objects']:
        for field in ('visual', 'collision'):
            if field == 'collision' and (not obj.get('collision_enabled', True)):
                continue
            geometry = obj[field]
            if geometry['type'] == 'unknown':
                needs.append({'need': f"{obj['id']}: supported {field} primitive or measured mesh", 'reason': 'The shape cannot be inferred from the available metric evidence'})
            if geometry['type'] == 'container' and geometry['wall']['value'] is None:
                needs.append({'need': f"{obj['id']}: measured wall thickness", 'reason': 'Open receptacle collision requires an identifiable floor/wall thickness'})
        for field in ('dimensions', 'pose'):
            if obj[field]['value'] is None:
                needs.append({'need': f"{obj['id']}: {field} in metres/workspace frame", 'reason': 'Interaction-critical geometry is unresolved'})
    return needs


def reports(project, candidate=None, engine='mujoco'):
    path = project.root / ('scratch/agent/' + candidate + '/renders/' + engine + '/metrics.json' if candidate else 'working/validation/report.json')
    if not path.exists():
        return None
    report = read(path)
    scene = read(project.root / 'scratch/agent' / candidate / 'candidate_scene.yaml') if candidate else project.scene
    if report.get('input_signature') != project.signature(scene):
        raise ValueError('Diagnostic render/report is stale')
    return report


def diagnose(report):
    if report is None:
        return {'status': 'NEEDS_MORE_DATA', 'needs': ['Run candidate evaluate or validate to generate fresh metrics'], 'hypotheses': []}
    rows = [o for image in report.get('images', []) for o in image.get('objects', [])]
    hypotheses = []
    vectors = [r for r in rows if r.get('centroid_residual_xy') is not None or r.get('landmark_residual_xy') is not None]
    by_object = {}
    for row in vectors:
        by_object.setdefault(row['object'], []).append(row)
    if len(by_object) > 1:
        per_object = [np.mean([r.get('centroid_residual_xy') or r['landmark_residual_xy'] for r in v], axis=0) for v in by_object.values()]
        common = np.mean(per_object, axis=0)
        spread = np.std(per_object, axis=0)
        if np.linalg.norm(common) > 3 and np.linalg.norm(spread) < np.linalg.norm(common):
            hypotheses.append({'cause': 'camera_or_base', 'confidence': 'tentative', 'evidence': {'common_residual_xy': common.tolist(), 'object_spread_xy': spread.tolist()}, 'experiment': 'Lock objects and test one camera extrinsic or robot-base candidate; compare all views'})
    for name, rr in by_object.items():
        err = max((r.get('center_error_px') or r.get('landmark_rmse_px') or 0 for r in rr))
        if err > 5:
            hypotheses.append({'cause': 'object_pose_or_geometry', 'object': name, 'confidence': 'tentative', 'error_px': err, 'experiment': 'Object-scoped pose candidate first; lock camera/base/dimensions and protect other objects'})
    wrist = [r for r in vectors if r['camera'] == 'wrist']
    if len({r['observation'] for r in wrist}) > 1:
        vv = np.array([r.get('centroid_residual_xy') or r['landmark_residual_xy'] for r in wrist])
        if np.linalg.norm(np.std(vv, axis=0)) > 5:
            hypotheses.append({'cause': 'wrist_mount_or_FK', 'confidence': 'tentative', 'experiment': 'Compare robot-fixed fingertip landmarks and static-object landmarks across poses; measured q stays frozen'})
    pairs = [r['paired_diagnostics'] for r in report.get('images', []) if r.get('paired_diagnostics')]
    unmatched = [p['identity'] for p in pairs if not p.get('identity', {}).get('geometry_comparable')]
    if unmatched:
        hypotheses.insert(0, {'cause': 'historical_runtime_identity_mismatch', 'confidence': 'confirmed_metadata_mismatch_only', 'count': len(unmatched), 'experiment': 'Rerender Builder and Runtime at exactly recorded measured q, same package/camera; RGB alone cannot prove adapter error'})
    elif pairs and any((p['candidate_runtime']['mae'] > 0.05 for p in pairs)):
        hypotheses.append({'cause': 'adapter_or_engine_appearance', 'confidence': 'tentative', 'experiment': 'Compare same-pose projected landmarks/ID silhouettes and world transforms before changing canonical geometry'})
    if not vectors:
        hypotheses.append({'cause': 'geometry_evidence_missing', 'confidence': 'known_missing_evidence', 'experiment': 'Provide real object masks or image landmarks with explicit annotation provenance; global MAE is appearance evidence'})
    q_checks = [p.get('identity', {}).get('checks', {}) for p in pairs]
    if any(row.get('same_q') is False and row.get('joint_max_abs_delta_rad') is not None for row in q_checks):
        hypotheses.insert(0, {'cause': 'tracking_or_timing', 'confidence': 'metadata_hypothesis', 'experiment': 'Use static measured-q replay; do not automatically change geometry to compensate for moving plant/time differences'})
    if report.get('camera_calibration'):
        for camera, quality in report['camera_calibration'].items():
            if quality.get('state') != 'CALIBRATED':
                hypotheses.insert(0, {'cause': 'unknown_camera_intrinsic_or_registration', 'camera': camera, 'confidence': 'unverified_calibration', 'experiment': 'Lock measured geometry; initialize K/pose with metric landmarks before object refinement'})
    for rank, hypothesis in enumerate(hypotheses, 1):
        hypothesis['rank'] = rank
    return {'status': 'DIAGNOSTIC_HYPOTHESES', 'hypotheses': hypotheses, 'source_signature': report.get('input_signature'), 'cause_not_established': True, 'photometry_is_not_geometry_acceptance': True}


def coverage(report):
    if report is None:
        return {'status': 'NEEDS_MORE_DATA', 'objects': [], 'recommendations': []}
    by_object = {}
    for image in report.get('images', []):
        for row in image.get('objects', []):
            by_object.setdefault(row['object'], []).append(row)
    objects = []
    recommendations = []
    for name, rows in by_object.items():
        if rows[0].get('role') not in (None, 'support_surface', 'manipulable_object', 'receptacle', 'workspace'):
            continue
        visible = [r for r in rows if (r.get('predicted_visible_pixels') or 0) > 0]
        directions = np.array([r['predicted_view_direction'] for r in visible if r.get('predicted_view_direction')])
        diversity = None
        if len(directions):
            diversity = float(np.rad2deg(np.arccos(np.clip((directions @ directions.T).min(), -1, 1))))
        real = [r for r in rows if r.get('annotation_sources')]
        verified = [r for r in real if any((a.get('provenance') in ('measured', 'verified', 'user_verified') for a in r['annotation_sources']))]
        row = {'object': name, 'predicted_visible_observations': len(visible), 'observation_count': len(rows), 'predicted_direction_diversity_deg': diversity, 'predicted_direction_bins': sorted(set(('top' if v[2] > 0.5 else 'bottom' if v[2] < -0.5 else 'side' for v in directions))), 'provided_real_evidence_observations': len(real), 'verified_real_evidence_observations': len(verified), 'surface_coverage': 'unknown; ID mask does not identify unseen surface normals', 'rim_or_interior_coverage': 'unknown', 'scope': 'simulation visibility prediction; actual exposure/occlusion needs real annotations'}
        objects.append(row)
        if not visible or diversity is None or diversity < 20 or (not verified):
            recommendations.append({'object': name, 'status': 'TENTATIVE', 'manual_teleop_only': True, 'direction': '사용자가 안전한 높이의 사선 Wrist 시점에서 물체를 그리퍼로 가리지 않게 정지 촬영하고, 반대쪽 시점을 추가합니다. 컵은 테두리와 내부가 함께 보이게 합니다.', 'reason': 'Low predicted visibility/diversity or unverified real coverage', 'hardware_command': None})
    return {'status': 'PREDICTED_COVERAGE', 'objects': objects, 'recommendations': recommendations, 'source_signature': report.get('input_signature'), 'automatic_hardware_motion': False}


DEFAULT_APPROVAL_THRESHOLDS = {'mae': .12, 'reprojection_px': 5., 'silhouette_iou': .8}


def _training_images(images):
    return [row for row in images if row.get('split') == 'train']


def _independent_inputs(project, images):
    """Check reused validation observations by ID, content and capture group."""
    import json
    from .files import read
    held = [row for row in images if row.get('split') == 'validation' and row.get('eligible') is not False]
    shown = _training_images(images)
    journal = project.root / 'working/calibration_holdout_usage.jsonl'
    used_ids, used_groups, used_shas = set(), set(), set()
    if journal.is_file():
        for line in journal.read_text().splitlines():
            if not line.strip():
                continue
            try:
                use = json.loads(line)
                used_ids.update(use.get('holdout_observations', ()))
                used_ids.update(use.get('exposed_observations', ()))
                used_groups.update(use.get('holdout_groups', ()))
                used_groups.update(use.get('exposed_groups', ()))
                used_shas.update(use.get('holdout_image_sha256', ()))
                used_shas.update(use.get('exposed_image_sha256', ()))
            except (ValueError, TypeError, AttributeError):
                return False
    for path in (project.root / 'scratch/agent').glob('*/workspace/run.json'):
        old = read(path).get('context', {})
        for key in ('training_ids', 'comparison_ids', 'appearance_ids', 'phone_reference_ids', 'input_image_ids'):
            used_ids.update(old.get(key, ()))
    registered = project.read_evidence(resolve=False)['images']
    shown.extend(row for row in registered if row.get('id') in used_ids)
    used_groups.update(row.get('group_id') for row in shown if row.get('group_id'))
    used_shas.update(row.get('sha256') for row in shown if row.get('sha256'))
    return bool(held and all(row.get('id') and row.get('sha256') and row['id'] not in used_ids
                    and row['sha256'] not in used_shas and row.get('group_id') not in used_groups
                    for row in held))


def independent_evidence_receipt(project, image_ids):
    """Bind an independent verdict to the original registered evidence bytes."""
    from .files import digest, sha
    wanted = set(image_ids)
    if not wanted:
        raise ValueError('Independent evaluation needs image identities')
    evidence = project.read_evidence(image_ids=wanted)
    images = sorted(evidence['images'], key=lambda row: row['id'])
    if {row['id'] for row in images} != wanted:
        raise ValueError('Independent evaluation images are missing')
    for row in images:
        if row.get('split') != 'validation' or sha(local_path(project.root, row['path'])) != row.get('sha256'):
            raise ValueError('Independent evaluation image or split changed')
    for row in evidence.get('masks', ()):
        if row.get('sha256') and sha(local_path(project.root, row['path'])) != row['sha256']:
            raise ValueError('Independent evaluation mask changed')
    return {'image_ids': sorted(wanted), 'evidence_sha256': digest(evidence)}


def validate_scene(project, scene, renderer, folder, thresholds=None, *, policy='diagnostic',
                   evaluation_ids=()):
    from real2sim_builder.calibration.camera import landmark_metrics
    from real2sim_builder.validation import compare, view_object_metrics
    from .observations import annotation_evidence
    evidence_scene = scene
    if evaluation_ids:
        if policy != 'independent':
            raise ValueError('Explicit evaluation IDs require independent evaluation')
        original = project.read_evidence(resolve=False)['images']
        held = {row['id']:row for row in original
                if row.get('id') in evaluation_ids and row.get('split') == 'validation'}
        if set(held) != set(evaluation_ids) or not _independent_inputs(project, [*_training_images(original), *held.values()]):
            raise ValueError('Select fresh registered validation IDs with disjoint groups and image content')
        from .agent_workspace import bind_observations
        from .automation import _verify_refit_snapshot
        for name in {row.get('snapshot_id') for row in held.values()} - {None}:
            recorded = [row for row in original if row.get('snapshot_id') == name]
            _verify_refit_snapshot(project, recorded, raw_only=False)
        evidence_scene = copy.deepcopy(scene)
        state = evidence_scene.setdefault('reconstruction_state', {})
        training = state.get('alignment_image_ids', [row['id'] for row in _training_images(original) if row.get('id')])
        state.update(alignment_image_ids=training, alignment_validation_image_ids=list(held),
                     input_image_ids=list(dict.fromkeys([*state.get('input_image_ids', training), *held])))
        bound, failures = bind_observations(project, evidence_scene, {
            'training_ids': [], 'comparison_ids': list(held),
            'scene_state': state.get('id'), 'capture_layouts': [], 'refit': True,
        })
        if failures:
            raise ValueError('Independent observations could not be bound: ' + ' | '.join(failures))
        evidence_scene.setdefault('view_registrations', {}).update(bound['view_registrations'])
    evidence = annotation_evidence(project, evidence_scene, include_selection_guards=policy != 'review')
    if policy not in ('review', 'diagnostic', 'independent'):
        raise ValueError('Unknown evaluation policy')
    limits = {**DEFAULT_APPROVAL_THRESHOLDS, **(thresholds or {})}
    if (set(limits) != set(DEFAULT_APPROVAL_THRESHOLDS) or not all(np.isfinite(v) and v >= 0 for v in limits.values())
            or limits['silhouette_iou'] > 1 or limits['mae'] > 1):
        raise ValueError('Invalid evaluation thresholds')
    images = evidence['images']
    fresh = policy == 'independent' and _independent_inputs(project, images)
    if policy == 'review':
        images = [row for row in images if row.get('split') == 'train']
    from .observations import _record_holdout_usage, _record_observation_usage
    _record_observation_usage(project, _training_images(images), scene, 'scene_review')
    _record_holdout_usage(project,images,scene,'scene_validation')
    rows = []
    rendered = {}
    excluded = []
    from .rendering import observation_renderers
    with observation_renderers(project, evidence_scene, renderer, folder / 'posed', images) as render_observation:
        for index, image in enumerate(images):
            if image.get('eligible') is False:
                excluded.append({'id': image.get('id'), 'reasons': image.get('exclusion_reasons')})
                continue
            project.checkpoint()
            camera = next((c for c in scene['cameras'] if c['id'] == image['camera']))
            if camera['resolution'] != image['resolution']:
                raise ValueError('Camera calibration resolution differs from evidence; rescale K explicitly')
            real = np.asarray(ImageOps.exif_transpose(Image.open(local_path(project.root, image['path']))).convert('RGB'))
            with render_observation(image, index) as posed_renderer:
                sim = posed_renderer.rgb(image['camera'])
                objects, _ = view_object_metrics(project, posed_renderer.scene, image, posed_renderer, evidence)
                posed_scene = posed_renderer.scene
            rendered[image['path']] = sim
            metrics = compare(real, sim, folder / 'previews' / f"{index:03d}_{image['camera']}")
            if getattr(renderer, 'engine', None) == 'blender':
                Image.fromarray(sim).save(folder / 'previews' / f"{index:03d}_{image['camera']}" / 'blender.png')
            from real2sim_builder.validation import paired_diagnostics
            paired = paired_diagnostics(project, image, real, sim, folder / 'previews' / f"{index:03d}_{image['camera']}" / 'paired', posed_scene, getattr(renderer, 'engine', 'mujoco'))
            if paired:
                metrics['paired_diagnostics'] = paired
            metrics['silhouettes'] = [{k: obj[k] for k in ('object', 'iou', 'center_error_px')}
                                      for obj in objects if obj['iou'] is not None]
            rows.append({'image': image['path'], 'observation': image.get('id'), 'camera': image['camera'], 'split': image['split'], 'objects': objects, **metrics})
    train = [r for r in evidence['landmarks'] if r.get('split', 'train') == 'train' and (not r.get('observation'))]
    held = [] if policy == 'review' else [r for r in evidence['landmarks'] if r.get('split', 'train') == 'validation' and (not r.get('observation'))]
    calibration = {'train': landmark_metrics(scene, train), 'validation': landmark_metrics(scene, held)}
    held_images = [r for r in rows if r['split'] == 'validation']
    needs = []
    if not held_images:
        needs.append({'need': 'one independent validation image from a reconstructed camera', 'reason': 'The current scene has no held-out view/frame'})
    constrained = {m['object'] for r in held_images for m in r['silhouettes']}
    for object_id in {r['object'] for r in held if r.get('object')}:
        points = np.array([r['point_m'] for r in held if r.get('object') == object_id])
        if len(points) >= 4 and np.linalg.matrix_rank(points - points.mean(0)) >= 2:
            constrained.add(object_id)
    observation_ids = {i.get('id'): i for i in images if i.get('id') and i.get('eligible') is not False}
    held_pose = [r for r in evidence['landmarks'] if r.get('observation') in observation_ids and observation_ids[r['observation']]['split'] == 'validation' and r.get('visible', True) and (r.get('weight', 1) > 0)]
    for object_id in {r['object'] for r in held_pose if r.get('object')}:
        points = np.array([r.get('point_fraction', r.get('point_m')) for r in held_pose if r.get('object') == object_id])
        if len(points) >= 4 and np.linalg.matrix_rank(points - points.mean(0)) >= 2:
            constrained.add(object_id)
    critical = {o['id'] for o in scene['objects'] if o['role'] in ('support_surface', 'manipulable_object', 'receptacle')}
    unconstrained = critical - constrained
    if unconstrained:
        needs.append({'need': 'held-out object masks or measured corner landmarks for ' + ', '.join(sorted(unconstrained)), 'reason': 'Global image similarity does not independently verify interaction-critical geometry'})
    from real2sim_builder.calibration.geometry import metrics as pose_metrics
    ids = {i.get('id'): i for i in images if i.get('id')}
    pose_rows = [r for r in evidence['landmarks'] if r.get('observation') in ids]
    multipose = {split: pose_metrics(project, evidence_scene, [r for r in pose_rows if ids[r['observation']]['split'] == split]) for split in ('train', 'validation')}
    if evidence.get('capture_sessions'):
        train_groups = {i['group_id'] for i in ids.values() if i.get('eligible') and i['split'] == 'train' and i.get('group_id')}
        held_groups = {i['group_id'] for i in ids.values() if i.get('eligible') and i['split'] == 'validation' and i.get('group_id')}
        poses = {tuple(i['q_measured']) for i in ids.values() if i.get('eligible') and i['split'] == 'train' and i.get('q_measured')}
        if train_groups & held_groups:
            raise ValueError('Train/holdout group leakage')
        if len(poses) < 2:
            needs.append({'need': 'at least two distinct measured calibration poses', 'reason': 'Multi-pose consistency is unobservable from one pose'})
        if multipose['validation']['count'] == 0:
            needs.append({'need': 'independent held-out pose landmarks', 'reason': 'Multi-pose kinematic accuracy not validated'})
        if not scene.get('robot_model', {}).get('mapping_verified'):
            needs.append({'need': 'verified real-feedback to model joint mapping', 'reason': 'Capture mapping remains unverified'})
    from real2sim_builder.scene import camera_calibration_signature
    camera_quality = {c['id']: dict(c.get('calibration_quality', {'state': 'ESTIMATED', 'scope': 'no explicit calibration assessment'})) for c in scene['cameras'] if c.get('purpose', 'observation') != 'inspection'}
    for camera in scene['cameras']:
        quality = camera_quality.get(camera['id'])
        if quality and quality['state'] == 'CALIBRATED' and (quality.get('input_sha256') != camera_calibration_signature(scene, camera)):
            quality.update(state='ESTIMATED', reason='Calibration audit is stale after camera/registration/FK changes')
    photometric = bool(held_images) and all((r['mae'] <= limits['mae'] for r in held_images))
    geometric = all((m['iou'] >= limits['silhouette_iou'] and m['center_error_px'] is not None and (m['center_error_px'] <= limits['reprojection_px']) for r in held_images for m in r['silhouettes']))
    if held:
        geometric = geometric and calibration['validation']['rmse_px'] <= limits['reprojection_px'] and (calibration['validation']['behind_camera'] == 0)
    if multipose['validation']['count']:
        geometric = geometric and multipose['validation']['rmse_px'] <= limits['reprojection_px'] and (multipose['validation']['behind_camera'] == 0)
    if policy == 'independent' and not fresh:
        needs.append({'need': 'fresh independent evaluation images',
                      'reason': 'Validation evidence was previously used, overlaps training, or lacks stable identity'})
    threshold_pass = bool(not needs and photometric and geometric)
    approved = threshold_pass and fresh
    has_geometry = bool(constrained or held or multipose['validation']['count'])
    approved = approved and has_geometry
    receipt = independent_evidence_receipt(project, [row['observation'] for row in held_images]) if approved else None
    scope = ('INDEPENDENT_GEOMETRY_VALIDATED' if approved else
             'REVIEW_DRAFT' if policy == 'review' else
             'MULTIPOSE_GEOMETRY_DIAGNOSTIC' if threshold_pass and pose_rows else 'VISUAL_ONLY')
    report = {
        'camera_calibration': camera_quality, 'excluded_observations': excluded, 'multipose': multipose,
        'physics_status': 'PHYSICS_NOT_VALIDATED', 'validation_scope': scope,
        'passed': approved if policy == 'independent' else policy == 'diagnostic' and threshold_pass,
        'images': rows, 'landmarks': calibration, 'needs': needs, 'thresholds': limits,
        'threshold_passed': threshold_pass, 'evaluation_policy': policy,
        'train_mae': float(np.mean([r['mae'] for r in rows if r['split'] == 'train'])) if any(r['split'] == 'train' for r in rows) else None,
        'holdout_used_for_fitting': False, 'input_signature': project.signature(scene),
        'independent_verification': approved, 'independent_evidence': receipt,
        'final_independent_test': ('PASSED' if approved else 'FAILED' if policy == 'independent' else 'NOT_RECORDED'),
    }
    report['diagnosis'] = diagnose(report)
    report['coverage'] = coverage(report)
    return (report, rendered)


def evaluate_project(project, engine='blender', renderer='software-egl', *, policy='independent', thresholds=None, evaluation_ids=()):
    from real2sim_builder.rendering import Renderer
    'No fitting: final held-out evaluation, MuJoCo sanity, structural dual-engine parity.'
    from real2sim_builder.candidate import exclusive
    from real2sim_builder.rendering import BlenderRenderer
    from real2sim_builder.exporters import mjcf as mujoco, usd
    from real2sim_builder.validation import check
    from real2sim_builder.cameras import pinhole_scene
    with exclusive(project):
        scene = project.scene
        validate(scene, project.root, complete=policy == 'independent')
        factory = BlenderRenderer if engine == 'blender' else Renderer
        folder = project.root / 'working/validation'
        with factory(scene, project.root, project.root / 'scratch/final_render', renderer) as model:
            report, _ = validate_scene(project, scene, model, folder, thresholds, policy=policy, evaluation_ids=evaluation_ids)
        if policy == 'review':
            write(folder / 'review.json', report)
            return report
        with Renderer(scene, project.root, project.root / 'scratch/final_physics', renderer) as physics:
            data = physics.mj.MjData(physics.model)
            for _ in range(20):
                physics.mj.mj_step(physics.model, data)
            finite = bool(np.isfinite(data.qpos).all() and np.isfinite(data.qvel).all())
        parity_dir = project.root / 'scratch/final_parity'
        parity_dir.mkdir(parents=True, exist_ok=True)
        pinhole = pinhole_scene(scene)
        mujoco.export(pinhole, project.root, parity_dir / 'scene.xml')
        usd.export(pinhole, project.root, parity_dir / 'scene.usd')
        parity = check(pinhole, project.root, parity_dir / 'scene.xml', parity_dir / 'scene.usd')
        report.update(engine=engine, physics={'finite': finite, 'scope': '20 passive steps; not identified dynamics'}, cross_engine_parity=parity)
        report['passed'] = bool(report['passed'] and finite and (parity['status'] == 'PASS'))
        report['independent_verification'] = bool(report['independent_verification'] and report['passed'])
        if not report['passed']:
            report['final_independent_test'] = 'FAILED'
            if report['validation_scope'] == 'INDEPENDENT_GEOMETRY_VALIDATED':
                report['validation_scope'] = 'VISUAL_ONLY'
                report['geometry_validation_scope'] = 'INDEPENDENT_GEOMETRY_VALIDATED'
        if parity['status'] != 'PASS':
            report['needs'].append({'need': 'Cross-engine structural parity PASS', 'reason': str(parity)})
        write(folder / 'report.json', report)
        if not report['passed']:
            project.update(status='NEEDS_MORE_DATA' if report['needs'] else 'FAILED', stage='VALIDATION', decision='NEEDS_MORE_DATA' if report['needs'] else 'FAILED', needs=report['needs'], metrics={'train_mae': report['train_mae']}, export=None)
        else:
            project.update(status='DRAFT', stage='VALIDATION', decision='CONTINUE', task='Validation passed; export to accept')
        return report

