"""Read-only Refit Capture choices from the selected package and project evidence."""
from dataclasses import asdict
from pathlib import Path
import time

from .files import CATALOG_ERRORS, catalog_mapping
from .observations import rechecked_blur_images, view_quality_reasons
from .project import Project
from .scene import local_path


def capture_catalog(project, source, sessions):
    from scene_contract.package import load_scene

    project = Project(project, read_only=True)
    path = Path(source)
    if not path.is_relative_to(project.root):
        raise ValueError('기준 Scene이 선택한 프로젝트에 속하지 않습니다.')
    identity = asdict(load_scene(path).identity)
    memo = catalog_mapping(project.root/'working/reconstruction_memo.json')
    source = catalog_mapping(path.parent/'authored_scene.json')
    state = source.get('reconstruction_state', {})
    used = set(state.get('input_image_ids', ()))
    for key in ('alignment_image_ids', 'alignment_validation_image_ids'):
        used.update(state.get(key, ()))
    sessions = {row['id']: (index, row) for index, row in enumerate(sessions, 1) if row.get('id')}
    groups = {}
    for view in project.read_evidence(resolve=False)['images']:
        if view.get('snapshot_id') and view.get('capture_manifest'):
            groups.setdefault(view['snapshot_id'], []).append(view)
    checks = rechecked_blur_images(project, [view for views in groups.values() for view in views])
    layouts = {}
    archive_rows = []
    current_pairs = {}
    for key, views in groups.items():
        try:
            captures = {view['camera']: view for view in views}
            if len(views) != 2 or set(captures) != {'side', 'wrist'}:
                continue
            manifest_path = local_path(project.root, views[0]['capture_manifest'])
            if not manifest_path.is_file() or any(v['capture_manifest'] != views[0]['capture_manifest'] for v in views):
                continue
            manifest = catalog_mapping(manifest_path)
            if not manifest:
                continue
            pair = manifest.get('pair_scene_identity')
            baseline = views[0].get('runtime_baseline') or views[0].get('runtime_baseline_ref')
            if baseline and not pair:
                pair = baseline.get('scene_identity')
                if not pair and baseline.get('pair_path'):
                    pair_path = local_path(project.root, baseline['pair_path'])
                    pair = catalog_mapping(pair_path).get('scene_identity')
                if not pair:
                    continue
            if pair and pair != identity:
                continue
            if any(not local_path(project.root, v['path']).is_file() for v in views):
                continue
            layout_id = views[0]['scene_state_id']
            if any(v['scene_state_id'] != layout_id for v in views):
                continue
            layouts[key] = layout_id
            index, live = sessions.get(key, (manifest_path.parent.name.removeprefix('capture_'), {}))
            saved_metadata = catalog_mapping(manifest_path.parent/'metadata.json') if not live else {}
            stamp = live.get('unix_ns') or saved_metadata.get('unix_ns')
            when = (time.strftime('%H:%M:%S', time.localtime(stamp/1e9)) if stamp else
                    time.strftime('저장 %H:%M:%S', time.localtime(manifest_path.stat().st_mtime)))
            paths = {}
            for camera, view in captures.items():
                paths[camera] = local_path(project.root, view['path'])
                baseline = view.get('runtime_baseline_ref') or view.get('runtime_baseline') or {}
                if baseline.get('path'):
                    paths['sim_' + camera] = local_path(project.root, baseline['path'])
            seen = any(v['id'] in used for v in views)
            reasons = [reason for v in views for reason in view_quality_reasons(v, rechecked=checks)]
            eligible = not reasons and all(v.get('q_measured') is not None for v in views)
            train = eligible and not seen and all(v.get('split') != 'validation' for v in views)
            row = (key, index, when, paths, train, eligible, seen)
            archive_rows.append((manifest_path.parent.parent.name, row))
            if key in sessions and pair:
                current_pairs[key] = train
        except (*CATALOG_ERRORS, OverflowError):
            continue
    return dict(identity=identity, memo=memo.get('text', '') if memo.get('source_identity') == identity else '',
                layouts=layouts, archive_rows=archive_rows, current_pairs=current_pairs)
