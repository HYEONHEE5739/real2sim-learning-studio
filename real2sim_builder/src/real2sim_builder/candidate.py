"""Existing Builder candidate responsibilities; authoring schemas unchanged."""
from pathlib import Path
from .editing import apply, check_scope, preserve
from contextlib import contextmanager
from contextvars import ContextVar
import copy
from .scene import SCHEMA, empty, identifier, local_path, validate
import fcntl
import os
from .files import catalog_mapping, read, sha, write
import shutil


_held_projects=ContextVar('builder_held_projects',default=frozenset())
WORKSPACE_PIPELINE = 'codex-workspace/1'


def require_workspace_candidate(root):
    if (root / 'workspace/inputs_removed.yaml').is_file():
        raise ValueError('제작에 사용한 캡처가 삭제되었습니다. 새 Candidate에서 Scene 만들기를 시작하세요.')
    report = root / 'reconstruction.json'
    if report.is_file() and read(report).get('pipeline') != WORKSPACE_PIPELINE:
        raise ValueError('이전 Reconstruction 기록입니다. 새 Candidate에서 Scene 만들기를 시작하세요.')


def project_busy(project):
    working = project.root / 'working'
    fd = os.open(working, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return _legacy_owner_active(working / 'run.lock')
    finally:
        os.close(fd)


def _legacy_owner_active(marker):
    if not marker.exists():
        return False
    owner = marker.read_text().strip()
    if owner.startswith('flock '):
        return False  # Caller already holds the OS lock.
    if not owner.isdecimal() or int(owner) <= 0:
        return True
    try:
        os.kill(int(owner), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


@contextmanager
def exclusive(project):
    project.require_writable()
    owner = (os.getpid(), project.root)
    if owner in _held_projects.get():
        yield
        return
    working = project.root / 'working'
    marker = working / 'run.lock'
    fd = os.open(working, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('Project is busy; stop the active worker before editing') from error
        if _legacy_owner_active(marker):
            raise RuntimeError('Project is busy or has an unresolved legacy owner')
        # Atomic replacement avoids an empty owner marker after abrupt exit.
        tmp = working / '.writer-owner.tmp'
        tmp.write_text('flock ' + str(os.getpid()))
        os.replace(tmp, marker)
        token = _held_projects.set(_held_projects.get() | {owner})
        try:
            yield
        finally:
            _held_projects.reset(token)
            marker.unlink(missing_ok=True)
    finally:
        os.close(fd)


def catalog_candidates(project):
    """Return live Candidate metadata for selectors without opening a write lock."""
    for path in sorted((project.root / 'scratch/agent').glob('*/candidate.json')):
        folder = path.parent
        scene=folder/'candidate_scene.yaml'
        if folder.is_symlink() or path.is_symlink() or scene.is_symlink():
            continue
        info = catalog_mapping(path)
        if (info.get('id') == folder.name and isinstance(info.get('status'), str)
                and catalog_mapping(scene).get('schema') == SCHEMA):
            try:
                identifier(folder.name)
            except ValueError:
                continue
            yield folder, info


def source_revision_at_current_path(project, revision):
    if not revision or not revision.get('path'):
        return revision
    path = local_path(project.root, revision['path'])
    return {**revision, 'path': path.relative_to(project.root).as_posix()}


class Candidate:

    def __init__(self, project, name):
        identifier(name)
        self.project = project
        self.name = name
        self.root = project.root / 'scratch/agent' / name
        if not (self.root / 'candidate.json').is_file():
            raise ValueError('Unknown candidate: ' + name)

    @classmethod
    def create(cls, project, name, target_object=None, allow=None, *, source_scene=None, source_revision=None,
               pending_capture_selection=False):
        identifier(name)
        with exclusive(project):
            root = project.root / 'scratch/agent' / name
            if pending_capture_selection and not root.exists():
                project.prune_missing_inputs()
            scene = project.scene if (project.root / 'working/current_scene.yaml').exists() else empty(project.info['name'])
            current_signature=project.signature(scene, pending_capture_selection=pending_capture_selection)
            if source_scene is not None:
                if not source_revision:raise ValueError('Source Scene requires a verified Revision identity')
                scene=copy.deepcopy(source_scene);validate(scene,project.root)
            scope = None
            if target_object is not None:
                if target_object not in {o['id'] for o in scene['objects']}:
                    raise ValueError('Unknown target object')
                fields = allow or ['pose']
                if not set(fields) <= {'pose', 'dimensions', 'visual', 'collision', 'color', 'material', 'physics', 'spawn'}:
                    raise ValueError('Invalid allowed object fields')
                scope = {'target_object': target_object, 'allow': fields}
            root.mkdir(parents=True, exist_ok=False)
            if source_revision:
                write(root / 'alignment_source.yaml', scene)
            write(root / 'candidate_scene.yaml', scene)
            write(root / 'candidate.json', {'scope': scope, 'base_scene_sha256': sha(root / 'candidate_scene.yaml'), 'id': name, 'status': 'OPEN', 'base_signature': current_signature, 'source_revision': source_revision, 'base_exists': (project.root / 'working/current_scene.yaml').exists(),
                                            'pending_capture_selection': pending_capture_selection})
        return cls(project, name)

    @property
    def scene(self):
        return read(self.root / 'candidate_scene.yaml')

    @property
    def info(self):
        return read(self.root / 'candidate.json')

    def require_open(self):
        if self.info['status'] != 'OPEN':
            raise ValueError('Candidate is not open')

    def save(self, scene):
        self.project.require_writable()
        self.require_open()
        validate(scene, self.project.root)
        self.check_scope(scene)
        preserve(self.scene, scene)
        write(self.root / 'candidate_scene.yaml', scene)

    def check_scope(self, scene, *, modeling_results=None):
        if self.info.get('source_revision'):
            from .editing import preserve_alignment
            source = self.root/'alignment_source.yaml'
            if not source.exists() or sha(source) != self.info['base_scene_sha256']:
                raise ValueError('Alignment source snapshot missing or changed; use a new refit Candidate')
            baseline = read(source)
            if modeling_results is None:
                receipt = self.root / 'modeling/results.json'
                modeling_results = read(receipt) if receipt.is_file() else {}
            baseline = self._reviewed_geometry(baseline, scene, modeling_results)
            preserve_alignment(baseline, scene)
            bindings=scene.get('view_registrations',{})
            if bindings:
                from .cameras import camera_pixels
                import numpy as np
                cameras={c['id']:c for c in scene['cameras']}
                for im in self.project.scene_evidence(scene)['images']:
                    binding=bindings.get(im.get('id'))
                    if not binding or not im.get('capture_manifest'):continue
                    if binding.get('camera')!=im['camera'] or binding.get('T_world_camera') is not None:
                        raise ValueError('CALIBRATION_CONFLICT: Capture needs the shared physical sensor')
                    affine,rot=camera_pixels(cameras[im['camera']],im)
                    if not np.allclose(binding.get('pixel_from_camera',np.eye(3)),affine) or not np.allclose(binding.get('optical_from_camera',np.eye(3)),rot):
                        raise ValueError('CALIBRATION_CONFLICT: Capture optical axes or pixel affine differ from recorded image')
            model = scene.get('robot_model')
            if model and sha(local_path(self.project.root,model['path'])) != model['model_sha256']:
                raise ValueError('Alignment Robot URDF changed')
        if not self.info.get('scope'):
            return
        check_scope(self.project.scene, scene, self.info.get('scope'))

    def _reviewed_geometry(self, baseline, scene, results):
        """Rebuild permitted geometry from immutable versions produced by this Candidate."""
        from .object_assets import instance_operation
        from .editing import remodelable

        before = {obj['id']: obj for obj in baseline['objects']}
        changes = {obj['id']: obj for obj in scene['objects']
                   if obj.get('object_asset') != before.get(obj['id'], {}).get('object_asset')}
        remaining = scene['assets'].keys() - baseline['assets'].keys()
        if not changes and not remaining:
            return baseline
        receipts = [*results.get('groups', {}).values(), *results.get('history', [])]
        for receipt in receipts:
            request = receipt.get('request_id')
            reused = receipt.get('selection') == 'agent_suggested_reuse'
            if receipt.get('request_status') != 'REGISTERED' or not (reused or (request or '').startswith('review_')):
                continue
            manifest_path = local_path(self.project.root, receipt['manifest'])
            recorded_sha = receipt['manifest_sha256']
            referenced = any(row.get('sha256') == recorded_sha for row in scene['assets'].values())
            if not referenced:
                continue
            if sha(manifest_path) != recorded_sha or (not reused and read(manifest_path).get('generation_request_id') != request):
                raise ValueError('RECONSTRUCTION_REVIEW: modeled Asset receipt or generation identity changed')
            for name in receipt['members']:
                if name not in changes or not remodelable(scene, changes[name]):
                    continue
                if before.get(name, {}).get('object_asset',{}).get('user_selected'):
                    raise ValueError('RECONSTRUCTION_REVIEW: user-selected asset is locked')
                operation = instance_operation(self.project, receipt['manifest'], name, user_selected=False)
                if changes[name].get('object_asset') != operation['object_asset']:
                    continue
                if name in before:
                    operation['op'] = 'use_object_asset'
                    revised = apply(baseline, [operation], self.project.root)
                    target = next(obj for obj in revised['objects'] if obj['id'] == name)
                    for field in ('object_asset', 'visual', 'collision', 'dimensions'):
                        before[name][field] = target[field]
                elif any(changes[name][field] != operation[field] for field in ('visual', 'collision')) or (
                        changes[name]['dimensions'] != operation['dimension_record']):
                    raise ValueError('RECONSTRUCTION_REVIEW: new instance differs from registered Agent geometry')
                del changes[name]
                for key, value in operation['assets'].items():
                    if key in remaining and scene['assets'][key] == value:
                        baseline['assets'][key] = value
                        remaining.remove(key)
        if changes or remaining:
            raise ValueError('RECONSTRUCTION_REVIEW: Asset replacement requires this Candidate’s registered Agent review')
        return baseline

    def edit(self, operations):
        with exclusive(self.project):
            if self.info.get('source_revision'):
                fields = {'update_pose': {'op','id','value','evidence'},
                          'set_camera': {'op','id','pose','K','distortion','evidence'}}
                for operation in operations:
                    if operation.get('op') == 'use_object_asset':
                        continue  # save() verifies the exact generated version and geometry.
                    if operation.get('op') not in fields or set(operation) - fields[operation['op']]:
                        raise ValueError('RECONSTRUCTION_REVIEW: edit exceeds rigid/optical alignment scope')
            self.save(apply(self.scene, operations, self.project.root))
        return {'candidate': self.name, 'scene': str(self.root / 'candidate_scene.yaml')}

    def asset(self, path, kind='visual'):
        if kind not in ('visual', 'collision', 'textures'):
            raise ValueError('Unknown asset category')
        if Path(path).suffix.lower() in ('.glb','.gltf'):
            raise ValueError('LEGACY_UNSUPPORTED: import an OBJ/STL asset or measured primitive instead of GLB/glTF')
        with exclusive(self.project):
            self.require_open()
            if self.info.get('source_revision'):
                raise ValueError('RECONSTRUCTION_REVIEW: Real/Sim cannot import assets')
            path = Path(path).resolve()
            digest = sha(path)
            dest = self.root / 'assets' / kind / (digest + path.suffix.lower())
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest != path:
                shutil.copy2(path, dest)
            scene = self.scene
            key = 'asset_' + digest[:16]
            scene['assets'][key] = {'path': dest.relative_to(self.project.root).as_posix(), 'sha256': digest, 'source': 'candidate imported asset', 'category': kind}
            self.save(scene)
        return {'asset': key, 'path': str(dest)}

    def evaluate(self, engine='blender', renderer='software-egl', validation=False, render_only=False, *, policy=None, thresholds=None, evaluation_ids=()):
        from real2sim_builder.rendering import Renderer
        from real2sim_builder.rendering import BlenderRenderer
        from real2sim_builder.validation import compare
        from real2sim_builder.reconstruction import validate_scene
        policy = policy or ('independent' if validation else 'review')
        if policy not in ('review', 'independent') or (render_only and policy == 'independent'):
            raise ValueError('Select review or independent evaluation; rendering alone is review')
        from PIL import Image, ImageOps
        import numpy as np
        with exclusive(self.project):
            self.require_open()
            scene = self.scene
            self.check_scope(scene)
            validate(scene, self.project.root, complete=engine != 'blender')
            folder = self.root / 'renders' / engine
            factory = BlenderRenderer if engine == 'blender' else Renderer
            model = factory(scene, self.project.root, folder, renderer)
            blend = self.root / 'candidate.blend'
            if engine == 'blender' and blend.exists():
                build_signature = read(self.root / 'blender/canonical_signature.json')
                if build_signature != self.project.signature(scene):
                    raise ValueError('Blender workspace is stale; rebuild or sync explicitly')
                authored = read(self.root / 'blender/authored.json') if (self.root / 'blender/authored.json').exists() else {}
                sync = read(self.root / 'blender/sync.json') if (self.root / 'blender/sync.json').exists() else {}
                if authored.get('action') != 'build' or authored.get('blend_sha256') != sha(blend):
                    if sync.get('blend_sha256') != sha(blend) or sync.get('input_signature') != self.project.signature(scene):
                        raise ValueError('Explicit Blender synchronization required before evaluation; canonical is metric authority')
                model.blend = blend
            with model:
                if not render_only:
                    report, _ = validate_scene(self.project, scene, model, folder, thresholds, policy=policy, evaluation_ids=evaluation_ids)
                else:
                    rows = []
                    for index, obs in enumerate(self.project.evidence['images']):
                        if obs['split'] != 'train' or obs.get('eligible') is False:
                            continue
                        camera = next((c for c in scene['cameras'] if c['id'] == obs['camera']))
                        if camera['resolution'] != obs['resolution']:
                            raise ValueError('Camera/evidence resolution mismatch')
                        target = folder / 'previews' / f"{index:03d}_{obs['camera']}"
                        target.mkdir(parents=True, exist_ok=True)
                        from real2sim_builder.rendering import for_observation
                        with for_observation(self.project, scene, obs, model, folder / 'posed' / str(index)) as posed:
                            sim = posed.rgb(obs['camera'])
                        Image.fromarray(sim).save(target / (engine + '.png'))
                        metrics = {}
                        if not render_only:
                            real = np.asarray(ImageOps.exif_transpose(Image.open(local_path(self.project.root, obs['path']))).convert('RGB'))
                            metrics = compare(real, sim, target)
                            from real2sim_builder.validation import paired_diagnostics
                            paired = paired_diagnostics(self.project, obs, real, sim, target / 'paired')
                            if paired:
                                metrics['paired_diagnostics'] = paired
                        rows.append({'image': obs['path'], 'camera': obs['camera'], **metrics})
                    report = {'images': rows, 'scope': 'train render only' if render_only else 'train comparison', 'train_mae': float(np.mean([r['mae'] for r in rows])) if rows and (not render_only) else None, 'passed': False, 'needs': ['Independent held-out validation is required for acceptance']}
                report.update(engine=engine, input_signature=self.project.signature(scene))
                if engine == 'blender' and blend.exists():
                    report['blend_sha256'] = sha(blend)
            write(folder / 'metrics.json', report)
            write(self.root / 'metrics.json', report)
        return report

    def propose_observations(self, *, scene_state=None, options=None):
        from .observations import propose_observations
        return propose_observations(self.project, candidate=self.name, scene_state=scene_state, options=options)

    def commit_observations(self, proposal_file, *, selections):
        from .observations import commit_observation_proposals
        path = Path(proposal_file)
        if not path.is_absolute():
            path = local_path(self.project.root, str(path))
        if read(path).get('candidate') != self.name:
            raise ValueError('Proposal belongs to another Candidate')
        return commit_observation_proposals(self.project, path, selections=selections)

    def fit(self, target, options=None):
        from real2sim_builder.calibration.geometry import fit, fit_groups
        if target.partition(':')[0] not in ('camera','static-camera','intrinsics','distortion','bootstrap','quality','groups'):
            raise ValueError('Use Agent Real/Sim refinement for Scene alignment; fit is for explicit Camera calibration')
        with exclusive(self.project):
            self.require_open()
            if target == 'groups':
                spec = dict(options or {})
                scene, report = fit_groups(self.project, self.scene, spec.pop('targets', ()),
                                           spec.pop('observation_ids', ()), spec)
            else:
                scene, report = fit(self.project, self.scene, target, options)
            if report['status'] == 'IMPROVED':
                self.save(scene)
            write(self.root / 'fit.json', report)
            if report.get('holdout_after') and report['holdout_after'].get('count', 1) > 0:
                import json
                images = {i.get('id'): i for i in self.project.evidence['images'] if i.get('id')}
                ids = report.get('holdout_observations', report.get('held_out_observations')) or sorted({r['observation'] for r in self.project.evidence['landmarks'] if r.get('observation') in images and images[r['observation']]['split'] == 'validation'})
                with (self.project.root / 'working/calibration_holdout_usage.jsonl').open('a') as stream:
                    stream.write(json.dumps({'candidate': self.name, 'target': target, 'holdout_observations': ids, 'status': report['status']}) + '\n')
        return report

    def constrain(self, path):
        from .initialization import constrain
        return constrain(self,path)

    def reject(self):
        with exclusive(self.project):
            self.require_open()
            info = self.info
            info['status'] = 'REJECTED'
            write(self.root / 'candidate.json', info)
        return info

    def promote(self, *, policy='review'):
        if policy not in ('review', 'independent'):
            raise ValueError('Select review or independent promotion')
        with exclusive(self.project):
            self.require_open()
            p = self.project
            info = self.info
            scene = self.scene
            self.check_scope(scene)
            current = p.scene if (p.root / 'working/current_scene.yaml').exists() else empty(p.info['name'])
            preserve(current, scene)
            if p.signature(current, pending_capture_selection=info.get('pending_capture_selection', False)) != info['base_signature']:
                raise ValueError('Candidate base is stale; create a new candidate')
            report = read(self.root / 'metrics.json')
            if report.get('input_signature') != p.signature(scene):
                raise ValueError('Candidate evaluation is stale')
            if (self.root / 'candidate.blend').exists():
                sync = read(self.root / 'blender/sync.json') if (self.root / 'blender/sync.json').exists() else {}
                if sync.get('blend_sha256') != sha(self.root / 'candidate.blend') or sync.get('input_signature') != p.signature(scene):
                    raise ValueError('Explicit Blender synchronization required before promotion')
            if report.get('scope') == 'train render only' or not report.get('images'):
                raise ValueError('Evaluate the candidate before promotion')
            if policy == 'independent':
                from .reconstruction import independent_evidence_receipt
                receipt = report.get('independent_evidence')
                if (report.get('evaluation_policy') != 'independent'
                        or not report.get('independent_verification') or not receipt):
                    raise ValueError('Independent promotion requires a passed fresh independent evaluation')
                if receipt != independent_evidence_receipt(p, receipt['image_ids']):
                    raise ValueError('Independent evaluation evidence changed')
            validate(scene, p.root, complete=policy == 'independent')
            promoted = copy.deepcopy(scene)
            for asset in promoted['assets'].values():
                source = local_path(p.root, asset['path'])
                if source.is_relative_to(self.root):
                    category = asset.get('category', 'textures' if source.suffix.lower() in ('.png', '.jpg', '.jpeg') else 'visual')
                    target = p.root / 'working/assets' / category / (sha(source) + source.suffix.lower())
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        shutil.copy2(source, target)
                    asset['path'] = target.relative_to(p.root).as_posix()
                    asset['sha256'] = sha(target)
            validate(promoted, p.root, complete=policy == 'independent')
            rollback = p.root / 'scratch/agent/rollback.json'
            current_blend = p.root / 'working/blender/current.blend'
            previous_blend = p.root / 'scratch/agent/rollback.blend'
            previous_blend.unlink(missing_ok=True)
            if current_blend.exists():
                shutil.copy2(current_blend, previous_blend)
            write(rollback, {'scene': current, 'existed': info['base_exists'], 'state': p.state, 'promoted_signature': p.signature(promoted), 'had_blend': current_blend.exists(), 'report': read(p.root / 'working/validation/report.json') if (p.root / 'working/validation/report.json').exists() else None})
            previous = p.state
            try:
                p.save_scene(promoted)
                write(p.root / 'working/validation/report.json', {**report, 'passed': False, 'independent_verification': False, 'final_independent_test': 'NOT_RECORDED', 'input_signature': p.signature(promoted), 'needs': ['Final cross-engine validation required after promotion'], 'validation_scope': 'VISUAL_ONLY'})
                p.update(status='DRAFT', stage=None, decision='CONTINUE', export=None, task='Candidate promoted; final cross-engine validation required', candidate=self.name)
                info['status'] = 'PROMOTED'
                write(self.root / 'candidate.json', info)
                blend = self.root / 'candidate.blend'
                if not blend.exists():
                    current_blend.unlink(missing_ok=True)
                if blend.exists():
                    target = p.root / 'working/blender/current.blend'
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(blend, target)
            except Exception:
                if info['base_exists']:
                    write(p.root / 'working/current_scene.yaml', current)
                else:
                    (p.root / 'working/current_scene.yaml').unlink(missing_ok=True)
                write(p.root / 'working/state.json', previous)
                restore_report(p, read(rollback).get('report'))
                if previous_blend.exists():
                    shutil.copy2(previous_blend, current_blend)
                else:
                    current_blend.unlink(missing_ok=True)
                info['status'] = 'OPEN'
                write(self.root / 'candidate.json', info)
                raise
        return {'candidate': self.name, 'status': 'PROMOTED', 'acceptance': 'DRAFT', 'promotion_policy': policy, 'independent_geometry_verified': policy == 'independent'}


def rollback(project):
    project.require_writable()
    with exclusive(project):
        path = project.root / 'scratch/agent/rollback.json'
        record = read(path)
        if project.signature() != record['promoted_signature']:
            raise ValueError('Current scene changed after promotion; refusing rollback')
        if record['existed']:
            write(project.root / 'working/current_scene.yaml', record['scene'])
        else:
            (project.root / 'working/current_scene.yaml').unlink(missing_ok=True)
        blend = project.root / 'working/blender/current.blend'
        if record.get('had_blend'):
            blend.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(project.root / 'scratch/agent/rollback.blend', blend)
        else:
            blend.unlink(missing_ok=True)
        restore_report(project, record.get('report'))
        project.update(**{k: v for k, v in record['state'].items() if k not in ('updated_at', 'task')}, task='Candidate promotion rolled back')
        path.unlink()
    return {'status': 'ROLLED_BACK'}


def restore_report(project, report):
    project.require_writable()
    path = project.root / 'working/validation/report.json'
    if report is None:
        path.unlink(missing_ok=True)
    else:
        write(path, report)


def nonregression(baseline, candidate, scope=None, *, pixel_tolerance=.001, iou_tolerance=1e-5):
    """Check meaningful geometric changes on the same comparison evidence."""
    failures = []
    improved = False
    for split in ('train', 'validation'):
        old = baseline.get('multipose', {}).get(split, {})
        new = candidate.get('multipose', {}).get(split, {})
        if not new.get('count') or new.get('count') != old.get('count'):
            failures.append(split + ' requires the same independent pose correspondences')
            continue
        if new['behind_camera'] > old['behind_camera']:
            failures.append(split + ' points behind camera')
        if split == 'train':
            improved |= new['rmse_px'] < old['rmse_px'] - pixel_tolerance
            if new['rmse_px'] > old['rmse_px'] + pixel_tolerance:
                failures.append('train reprojection regressed')
        elif new['rmse_px'] > old['rmse_px'] + pixel_tolerance:
            failures.append('holdout reprojection regressed')
    old_rows = {r['image']: r for r in baseline['images']}
    if set(old_rows) != {r['image'] for r in candidate['images']}:
        failures.append('Evidence observations missing or added')
    for row in candidate['images']:
        old = old_rows.get(row['image'])
        if old is None:
            failures.append('Evidence changed')
            continue
        old_objects = {o['object']: o for o in old.get('objects', [])}
        if set(old_objects) != {o['object'] for o in row.get('objects', [])}:
            failures.append('Object evaluation coverage changed')
        for obj in row.get('objects', []):
            previous = old_objects.get(obj['object'], {})
            for key in ('landmark_rmse_px', 'boundary_chamfer_px', 'center_error_px'):
                a = previous.get(key)
                b = obj.get(key)
                if a is not None and (b is None or ((row['split'] == 'validation' or (scope and obj['object'] != scope['target_object'])) and b > a + pixel_tolerance)):
                    failures.append('Object geometry regressed or evidence lost: ' + obj['object'] + ' ' + key)
                if row['split'] == 'train' and a is not None and (b is not None):
                    improved |= b < a - pixel_tolerance
            if (row['split'] == 'validation' or (scope and obj['object'] != scope['target_object'])) and previous.get('iou') is not None and (obj.get('iou') is None or obj['iou'] < previous['iou'] - iou_tolerance):
                failures.append('Object IoU regressed: ' + obj['object'])
        if row['split'] == 'train':
            continue
        old_masks = {r['object']: r for r in old['silhouettes']}
        for mask in row['silhouettes']:
            previous = old_masks.get(mask['object'])
            if previous is None:
                failures.append('Silhouette evidence changed')
                continue
            if mask['iou'] < previous['iou'] - iou_tolerance:
                failures.append('holdout silhouette regressed: ' + mask['object'])
            if previous['center_error_px'] is not None and (mask['center_error_px'] is None or mask['center_error_px'] > previous['center_error_px'] + pixel_tolerance):
                failures.append('holdout center error regressed')
    if scope and set(scope['allow']) & {'pose', 'dimensions', 'visual', 'collision'}:
        geometric_gain = any((o.get(k) is not None and n.get(k) is not None and (n[k] < o[k] - pixel_tolerance) for row in candidate['images'] if row['split'] == 'train' for n in row.get('objects', []) if n['object'] == scope['target_object'] for o in old_rows.get(row['image'], {}).get('objects', []) if o['object'] == n['object'] for k in ('landmark_rmse_px', 'boundary_chamfer_px', 'center_error_px')))
        if not geometric_gain:
            failures.append('Scoped geometry requires object evidence improvement; global MAE alone is insufficient')
    if not improved:
        failures.append('No train improvement')
    return {'passed': not failures, 'failures': failures, 'policy': 'train improvement and held-out comparison nonregression'}

