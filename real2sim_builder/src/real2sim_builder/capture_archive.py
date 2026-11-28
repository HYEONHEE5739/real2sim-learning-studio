"""Remove project-owned captures from Evidence with a reversible archive."""
import os
from collections import defaultdict
from pathlib import Path
from uuid import uuid4

from yaml import YAMLError

from .candidate import exclusive
from .capture import load_session
from .files import read, write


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
        for row in evidence.get(key, ()):
            if key == 'documents' and row.get('role') != 'unbound_sdk_camera_observation':
                continue
            try:
                path = _owned_path(project, row['path'])
            except (KeyError, ValueError, OSError, RuntimeError):
                continue
            if path.name == filename and path.parent != boundary and path.parent.is_relative_to(boundary):
                folders[path.parent].append((key, row))
    return folders


def missing_capture_folders(project, evidence):
    """List missing directories, leaving damaged or partial folders available for repair."""
    return sorted(str(folder) for folder in _registered_folders(project, evidence) if not folder.exists())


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


def _reference_files(project):
    yield project.root / 'working/current_scene.yaml'
    candidates = project.root / 'scratch/agent'
    for candidate in candidates.iterdir() if candidates.is_dir() else ():
        if not (candidate / 'candidate.json').is_file():
            continue
        for name in ('candidate.json', 'candidate_scene.yaml', 'alignment_source.yaml', 'reconstruction.json',
                     'workspace/run.json', 'workspace/work/inputs/context.json', 'workspace/work/inputs/scene.json',
                     'workspace/work/inputs/scenes/experiment/input/evidence.yaml'):
            yield candidate / name
        yield from _package_reference_files(candidate / 'exports')
    yield from _package_reference_files(project.root / 'exports')
    for record in project.info.get('execution_packages', ()):
        package = project.root / record['path']
        for name in ('provenance.json', 'authored_scene.json', 'scene.json', 'manifest.json'):
            yield package / name


def _package_reference_files(directory):
    for name in ('provenance.json', 'authored_scene.json', 'scene.json', 'manifest.json'):
        yield from directory.glob('*/' + name)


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


def remove_captures(project, captures=(), *, missing=False):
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
        removed = defaultdict(list)
        identities = set()
        for folder in roots:
            for key, row in registered[folder]:
                removed[key].append(row)
                identities.update(row.get('snapshot_ids', ()))
                identities.update(row[k] for k in ('id', 'dataset_id') if row.get(k))
        removed['images'] = [row for row in evidence.get('images', ()) if _mentions(
            [row.get('path'), row.get('capture_manifest')], roots, set(), project.root)]
        identities.update(row['id'] for row in removed['images'] if row.get('id'))
        for key in ('landmarks', 'masks', 'motions'):
            removed[key] = [row for row in evidence.get(key, ())
                            if _mentions(row, roots, identities, project.root)]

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

        updated = {key: [row for row in rows if row not in removed[key]] if removed.get(key) else rows
                   for key, rows in evidence.items()}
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
