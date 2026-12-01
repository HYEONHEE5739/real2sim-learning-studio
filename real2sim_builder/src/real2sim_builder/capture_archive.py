"""Remove project-owned captures, with separate archival and permanent deletion."""
import os
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path
from uuid import uuid4

from yaml import YAMLError

from .candidate import exclusive
from .capture import load_session
from .files import CATALOG_ERRORS, catalog_rows, path_missing, read, write


def _owned_path(project, value):
    path = Path(value)
    if not path.is_absolute():
        path = project.root / path
    if not path.is_relative_to(project.root) or path.resolve() != path:
        raise ValueError(f'프로젝트의 원본 경로를 확인할 수 없습니다: {value}')
    return path


def _registered_folders(project, evidence):
    folders = defaultdict(list)
    for key, directory, filename in (
        ('capture_sessions', 'captures', 'capture_manifest.yaml'),
        ('documents', 'observations', 'observation.json'),
    ):
        boundary = project.root / 'input' / directory
        for row in catalog_rows(evidence,key):
            if key == 'documents' and row.get('role') != 'unbound_sdk_camera_observation':
                continue
            try:
                path = _owned_path(project, row['path'])
            except (*CATALOG_ERRORS, RuntimeError):
                continue
            if path.name == filename and path.parent != boundary and path.parent.is_relative_to(boundary):
                folders[path.parent].append((key, row))
    return folders


def missing_capture_folders(project, evidence):
    """List missing directories, leaving damaged or partial folders available for repair."""
    return sorted(str(folder) for folder in _registered_folders(project, evidence) if path_missing(folder))


def _mentions(value, roots, identities, base):
    if isinstance(value, dict):
        return any(_mentions(item, roots, identities, base) for pair in value.items() for item in pair)
    if isinstance(value, list):
        return any(_mentions(item, roots, identities, base) for item in value)
    if not isinstance(value, str):
        return False
    if value in identities:
        return True
    if '/' not in value or '\x00' in value or '\n' in value:
        return False
    path = Path(os.path.normpath(base / value))
    return any(path.is_relative_to(root) for root in roots)


def _capture_index_entries(project, evidence, registered, roots):
    removed = defaultdict(list)
    identities = set()
    for folder in roots:
        for key, row in registered.get(folder, ()):
            removed[key].append(row)
            identities.update(row.get('snapshot_ids') or ())
            identities.update(row[k] for k in ('id', 'dataset_id') if row.get(k))
    if roots:
        removed['images'] = [row for row in catalog_rows(evidence, 'images') if _mentions(
            [row.get('path'), row.get('capture_manifest')], roots, set(), project.root)]
    return removed, identities


def _remove_index_entries(project, evidence, removed, roots, identities):
    if not any(removed.values()):
        return evidence
    identities.update(row['id'] for row in removed['images'] if row.get('id'))
    files = roots | {
        Path(row['path']) if Path(row['path']).is_absolute() else project.root / row['path']
        for row in removed['images'] if isinstance(row.get('path'), str)
    }
    for key in ('landmarks', 'masks', 'motions'):
        removed[key] = [row for row in catalog_rows(evidence, key)
                        if _mentions(row, files, identities, project.root)]
    return {key: [row for row in rows if row not in removed[key]] if removed.get(key) else rows
            for key, rows in evidence.items()}


def without_missing_inputs(project, evidence):
    """Filter vanished inputs without changing damaged sealed records or explicit bindings."""
    registered = _registered_folders(project, evidence)
    roots = {folder for folder in registered if path_missing(folder)}
    boundary = project.root / 'input'
    captures = boundary / 'captures'
    # Snapshots can share a dataset manifest. Drop images of a deleted
    # snapshot directory without modifying the surviving sealed dataset.
    paths = {value for row in catalog_rows(evidence, 'images')
             for key in ('capture_manifest', 'snapshot_metadata')
             if isinstance(value := row.get(key), str)}
    for value in paths:
        try:
            folder = _owned_path(project, value).parent
        except (*CATALOG_ERRORS, RuntimeError):
            continue
        if folder != captures and folder.is_relative_to(captures) and path_missing(folder):
            roots.add(folder)
    removed, identities = _capture_index_entries(project, evidence, registered, roots)
    sealed = (boundary / 'captures', boundary / 'observations')
    for key in ('images', 'videos', 'documents', 'robot_inputs'):
        for row in catalog_rows(evidence, key):
            if key == 'images' and row.get('capture_manifest'):
                continue
            try:
                path = _owned_path(project, row['path'])
            except (*CATALOG_ERRORS, RuntimeError):
                continue
            if (path.is_relative_to(boundary) and not any(path.is_relative_to(root) for root in sealed)
                    and path_missing(path)):
                removed[key].append(row)
    return _remove_index_entries(project, evidence, removed, roots, identities)


def _reference_files(project):
    yield project.root / 'working/current_scene.yaml'
    candidates = project.root / 'scratch/agent'
    for candidate in candidates.glob('*'):
        if candidate.is_symlink() or not (candidate / 'candidate.json').is_file():
            continue
        for name in ('candidate.json', 'candidate_scene.yaml', 'alignment_source.yaml', 'reconstruction.json',
                     'workspace/run.json', 'workspace/work/inputs/context.json', 'workspace/work/inputs/scene.json',
                     'workspace/work/inputs/scenes/experiment/input/evidence.yaml'):
            yield candidate / name
        yield from _package_reference_files(candidate / 'exports')
    yield from _package_reference_files(project.root / 'exports')
    for record in catalog_rows(read(project.root/'project.yaml'),'execution_packages'):
        location = record.get('path')
        if not isinstance(location, str) or not location:
            continue
        package = project.root / location
        if not package.is_dir():
            continue
        for name in ('provenance.json', 'authored_scene.json', 'scene.json', 'manifest.json', 'calibration.json'):
            yield package / name


def _package_reference_files(directory):
    for name in ('provenance.json', 'authored_scene.json', 'scene.json', 'manifest.json', 'calibration.json'):
        yield from directory.glob('*/' + name)


def _without_capture_bindings(scene, roots, identities, base):
    """Remove editable observation bindings, keeping geometry and historical provenance."""
    for key in ('view_registrations', 'camera_predictions'):
        if isinstance(scene.get(key), dict):
            scene[key] = {name: row for name, row in scene[key].items()
                          if not _mentions([name, row], roots, identities, base)}
    for key in ('derived_observations', 'reconstruction_observations'):
        layer = scene.get(key, {})
        for field, rows in layer.items():
            if isinstance(rows, list):
                layer[field] = [row for row in rows if not _mentions(row, roots, identities, base)]
    state = scene.get('reconstruction_state', {})
    for key, rows in state.items():
        if key.endswith('_ids') and isinstance(rows, list):
            state[key] = [row for row in rows if not _mentions(row, roots, identities, base)]


def _purge_captures(project, roots, identities, updated):
    """Detach editable inputs and remove owned files without rewriting published packages."""
    from .files import sha

    edits = {}
    copies = set()
    changed_candidates = set()
    for path in sorted(set(_reference_files(project))):
        if not path.is_file():
            continue
        rel = path.relative_to(project.root) if path.is_relative_to(project.root) else None
        in_package = rel is None or 'exports' in rel.parts
        if in_package:
            if path.name in ('scene.json', 'authored_scene.json', 'calibration.json'):
                data = read(path)
                runtime = ([data.get(k) for k in ('assets', 'robot_model')]
                           if path.name == 'authored_scene.json' else data)
                if _mentions(runtime, roots, set(), path.parent):
                    raise ValueError(f'Export가 캡처 폴더의 실행 파일을 직접 사용합니다: {path}')
            continue
        data = read(path)
        if not _mentions(data, roots, identities, project.root):
            continue
        candidate = project.root.joinpath(*rel.parts[:3]) if rel.parts[:2] == ('scratch', 'agent') else None
        if candidate:
            changed_candidates.add(candidate)
        if path.name in ('current_scene.yaml', 'candidate_scene.yaml', 'alignment_source.yaml'):
            if _mentions([data.get(k) for k in ('assets', 'robot_model', 'reconstruction_configuration')],
                         roots, set(), project.root):
                raise ValueError(f'Scene 형상 또는 로봇 파일이 캡처 폴더에 있습니다: {rel}')
            _without_capture_bindings(data, roots, identities, project.root)
            edits[path] = data

    # Frozen workspaces are historical. Keep their receipts for inspection and
    # remove their input copies. The resume guard requires a new input snapshot.
    for info in (project.root / 'scratch/agent').glob('*/candidate.json'):
        candidate = info.parent
        trial = candidate / 'workspace/work/inputs/scenes/experiment'
        if candidate.is_symlink() or info.is_symlink():
            continue
        for folder in roots:
            copy = trial / folder.relative_to(project.root)
            if copy.exists() or copy.is_symlink():
                copies.add(_owned_path(project, copy))
                changed_candidates.add(candidate)

    staging = Path(tempfile.mkdtemp(prefix='.capture-delete-', dir=project.root))
    undo = []
    moved = []
    try:
        for index, source in enumerate(sorted(roots | copies)):
            target = staging / str(index)
            if source.exists():
                source.rename(target)
                moved.append((source, target))
        for path, data in edits.items():
            _replace_for_purge(path, data, undo, staging)
        for candidate in sorted(changed_candidates):
            source = candidate / 'alignment_source.yaml'
            if source in edits:
                info = candidate / 'candidate.json'
                _replace_for_purge(info, {**read(info), 'base_scene_sha256': sha(source)}, undo, staging)
            if (candidate / 'workspace/run.json').is_file() or any(
                copy.is_relative_to(candidate) for copy in copies
            ):
                _replace_for_purge(candidate / 'workspace/inputs_removed.yaml', {'reason': 'capture_deleted'},
                                   undo, staging)
        project.write_evidence(updated)
    except BaseException:
        for source, target in reversed(moved):
            target.rename(source)
        for path, original in reversed(undo):
            if original is None:
                path.unlink(missing_ok=True)
            else:
                os.replace(original, path)
        shutil.rmtree(staging)
        raise
    shutil.rmtree(staging)
    project.invalidate()
    return {'candidates': sorted(path.name for path in changed_candidates)}


def _replace_for_purge(path, data, undo, staging):
    backup = staging / f'undo-{len(undo)}'
    if path.is_symlink():
        raise ValueError(f'Cannot edit symbolic link during Capture deletion: {path}')
    if path.exists():
        shutil.copy2(path, backup)
        undo.append((path, backup))
    else:
        undo.append((path, None))
    write(path, data)


def _validate_selection(folder, records, ids):
    if not (folder / 'COMPLETE').is_file():
        raise ValueError(f'봉인된 캡처를 확인할 수 없습니다: {folder.name}')
    if records[0][0] == 'documents':
        stored_ids = {folder.name}
    else:
        manifest = read(folder / 'capture_manifest.yaml')
        if manifest.get('schema') == 'real2sim.snapshot/1':
            stored_ids = {row['id'] for row in manifest['snapshots']}
        else:
            stored_ids = {row['id'] for row in load_session(folder)[1]}
    if not stored_ids or ids != stored_ids:
        raise ValueError(f'같은 원본 묶음의 촬영 기록을 모두 선택하세요: {folder.name}')


def remove_captures(project, captures=(), *, missing=False, permanent=False):
    """Archive a selection, or remove the index entries of confirmed missing directories."""
    with exclusive(project):
        evidence = project.read_evidence(resolve=False)
        registered = _registered_folders(project, evidence)
        selected = defaultdict(set)
        for capture in captures:
            folder = _owned_path(project, capture['path'])
            if folder not in registered:
                raise ValueError(f'등록된 캡처를 찾을 수 없습니다: {folder.name}')
            selected[folder].add(capture.get('id'))
        if missing and not selected:
            selected = {Path(path): set() for path in missing_capture_folders(project, evidence)}
        if not selected:
            raise ValueError('정리할 캡처가 없습니다.')
        for folder, ids in selected.items():
            if missing:
                if folder.exists():
                    raise ValueError(f'캡처 폴더가 다시 발견되었습니다: {folder.name}')
            else:
                _validate_selection(folder, registered[folder], ids)

        roots = set(selected)
        removed, identities = _capture_index_entries(project, evidence, registered, roots)
        updated = _remove_index_entries(project, evidence, removed, roots, identities)
        if permanent or missing:
            result = _purge_captures(project, roots, identities, updated)
            count = len(roots) if missing else sum(map(len, selected.values()))
            return {**result, 'count': count, 'missing': missing, 'permanent': not missing}

        for path in sorted(set(_reference_files(project))):
            if not path.is_file():
                continue
            label = os.path.relpath(path, project.root) if path.is_relative_to(project.root) else str(path)
            try:
                data = read(path)
            except (OSError, ValueError, YAMLError) as error:
                raise ValueError(f'캡처 사용 여부를 확인하지 못했습니다: {label}') from error
            if (_mentions(data, roots, identities, project.root)
                    or _mentions(data, roots, set(), path.parent)):
                raise ValueError(f'다음 Scene, Candidate 또는 Export가 캡처를 참조하고 있습니다: {label}')

        archive = _owned_path(project, project.root / '_removed_captures') / uuid4().hex
        archive.mkdir(parents=True)
        targets = {folder: archive / folder.relative_to(project.root) for folder in sorted(roots)}
        records = [{'original': source.relative_to(project.root).as_posix(),
                    'backup': None if missing else target.relative_to(project.root).as_posix()}
                   for source, target in targets.items()]
        pending = archive / 'pending.yaml'
        write(pending, {'captures': records, 'evidence': {key: rows for key, rows in removed.items() if rows}})
        moved = []
        try:
            if not missing:
                for source, target in targets.items():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    source.rename(target)
                    moved.append((source, target))
            project.write_evidence(updated)
        except Exception:
            for source, target in reversed(moved):
                target.rename(source)
            raise
        pending.rename(archive / 'receipt.yaml')
        project.invalidate()
        count = len(roots) if missing else sum(len(ids) for ids in selected.values())
        return {'count': count, 'missing': missing, 'archive': str(archive)}
