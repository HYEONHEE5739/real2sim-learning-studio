"""Discover live workers and self-contained results, and support explicit reversible moves."""
from contextlib import ExitStack
import ctypes
import hashlib
import json
import os
from pathlib import Path
import stat

import yaml

from .ipc import _atomic, _directory_lock, _identifier, _sync, read_status
from .recipe import output_conflict, RESULT_INPUTS, _bytes, _parse_recipe, _sha
from .run import _output_lease, _path_identity, output_reservation_path
from .run_archive import read_archive

_GROUPS = {'source', 'annotation', 'datagen', 'dataset', 'policy', 'training', 'evaluation', 'curation'}
_HISTORY_GROUPS = _GROUPS | {'real_sim', 'capture'}
MANAGED_STAGES = {'source', 'annotation', 'datagen', 'convert', 'merge', 'train', 'simulation_evaluation',
           'real_evaluation', 'offline_validation', 'hub_download'}
_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError, yaml.YAMLError)
_ANCHORS = ('run.json', 'workbench.json', 'training-result.json', 'hardware-report.json',
            'validation.json', 'evaluation-summary.json', 'meta/info.json')


def _read_document(path):
    """Return the parsed mapping and the exact bytes used for validation."""
    if path.resolve() != path or not path.is_file():
        raise ValueError(f'파일 누락 또는 링크 · {path}')
    raw = path.read_bytes()
    data = yaml.safe_load(raw) if path.suffix in ('.yaml', '.yml') else json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f'메타데이터 형식 오류 · {path}')
    return data, raw


def _document(path):
    return _read_document(path)[0]


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _tree_hash(root, *, include_labels=False):
    """Check local file inventory for moves without opening video and model payloads."""
    entries = []
    device = root.stat().st_dev
    def fail(error):
        raise error
    for current, dirs, files in os.walk(root, onerror=fail):
        for name in dirs + files:
            path = Path(current)/name
            relative = str(path.relative_to(root))
            entry = path.lstat()
            if entry.st_dev != device:
                raise ValueError(f'다른 파일시스템 · {relative}')
            if stat.S_ISLNK(entry.st_mode):
                target = os.readlink(path)
                if Path(target).is_absolute() or not path.resolve(strict=True).is_relative_to(root):
                    raise ValueError(f'외부 또는 절대 링크 · {relative}')
                value = ['link', target]
            elif stat.S_ISDIR(entry.st_mode):
                value = 'directory'
            elif stat.S_ISREG(entry.st_mode):
                if relative == 'execution.log' or (not include_labels and relative == 'manual-labels.json'):
                    continue
                value = entry.st_ino, entry.st_size, entry.st_mtime_ns
            else:
                raise ValueError(f'일반 파일이 아닙니다 · {relative}')
            entries.append((relative, value))
    return _digest(sorted(entries))


def seal_result(root):
    """The terminal journal binds a directory to its anchor and local file inventory."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        return None
    name = next((name for name in _ANCHORS if (root/name).is_file()), None)
    if not name or (root/name).resolve() != root/name:
        return None
    return dict(anchor=name, stamp=_stamp(root/name), tree=_tree_hash(root))


def _stamp(file):
    info = file.stat()
    return [info.st_ino, info.st_size, info.st_mtime_ns]


def seal_failed_report(root):
    """Recovery evidence only. The stage has already closed its devices and writers."""
    from .data.native import _inactive

    with ExitStack() as locks:
        report = _document(root/'hardware-report.json')
        if report.get('status') != 'FAILED':
            raise ValueError('실패 보고서가 확인되지 않았습니다.')
        writer = root/'.writer.lock'
        if os.path.lexists(writer):
            if writer.is_symlink() or not writer.is_file():
                raise ValueError('잘못된 기록 잠금')
            locks.enter_context(_inactive(root))
        if (root/'run.json').exists() and _document(root/'run.json').get('closed') is not True:
            raise ValueError('Native 기록 종료를 확인할 수 없습니다.')
        seal = seal_result(root)
        if not seal:
            raise ValueError('실패 결과의 원본을 확인할 수 없습니다.')
        return seal


def anchor_matches(path, seal):
    anchor = seal['anchor']
    file = Path(path)/anchor
    if anchor not in _ANCHORS or file != file.resolve() or not file.is_file():
        return False
    return _stamp(file) == seal['stamp']


def _managed(workspace, path):
    try:
        parts = path.relative_to(workspace).parts
        return (len(parts) == 2 and parts[0] in _GROUPS and not parts[1].startswith('.')
                and path == path.resolve() and not path.is_symlink() and '..' not in parts)
    except _ERRORS:
        return False


def _jobs(workspace):
    for group in sorted(_HISTORY_GROUPS):
        yield from _jobs_in(workspace/group)


def _jobs_in(parent):
    if parent.is_symlink():
        return
    for file in parent.glob('.workbench-runs/*/worker_request.json'):
        try:
            req = _document(file)['request']
            output = Path(req['output_path'])
            if output.parent == parent:
                yield file.parent, output
        except _ERRORS:
            continue


def _history_row(workspace, journal, root, *, record=None):
    run_id = journal.name if journal else record['run_id']
    row = dict(path=str(root), run_id=run_id, state='상태 불명')
    try:
        data = _document(journal/'run.json') if record is None else record
        slot = workspace/'.workbench-trash'/run_id
        if (slot/'result').is_dir():
            row['state'] = '휴지통'
            return row
        marker = None
        if journal:
            reservation = output_reservation_path(root)
            marker = _document(reservation) if os.path.lexists(reservation) else {}
        if journal and marker.get('run_id') != run_id:
            row['state'] = '과거 실행' if root.exists() else '누락'
        elif data.get('attempt_summary', {}).get('saved') is False:
            row['state'] = '미저장'
        elif data['phase'] != 'terminal':
            row['state'] = '상태 불명' if read_status(journal).status == 'unknown' else '진행 중'
        elif not root.exists():
            row['state'] = '누락'
        elif data.get('output_file_identity') and tuple(data['output_file_identity']) != _path_identity(root):
            row['state'] = '교체'
        else:
            seal = data.get('result_seal')
            if seal and not anchor_matches(root, seal):
                row['state'] = '손상 또는 교체'
            elif data['status'] == 'failed':
                row['state'] = '실패 · 참조 확인 필요' if data.get('failure_cleanup_confirmed') else '실패 · 소유권 미확인'
            else:
                row['state'] = '종료 · 참조 확인 필요'
                if (data['status'] in ('completed', 'cancelled') and data.get('run_id') == run_id
                        and (journal is None or marker.get('run_dir') == str(journal))):
                    row['published_stage'] = data.get('stage')
                    if 'expert_round' in data.get('attempt_summary', {}):
                        row['expert_round'] = data['attempt_summary']['expert_round']
    except _ERRORS:
        pass
    return row


def _trashed_archives(workspace, root=None):
    """Find moved results from their receipts even after the old name is reused."""
    for receipt in (workspace/'.workbench-trash').glob('*/receipt.json'):
        try:
            meta = _document(receipt)
            original = Path(meta['path'])
            if (root is not None and original != root) or not _managed(workspace, original):
                continue
            record = read_archive(receipt.parent/'result')
            if record and record['run_id'] == receipt.parent.name == meta['run_id']:
                yield original, record
        except _ERRORS:
            continue


def result_history(workspace):
    """Discover live journals and compact results independently, without building an index."""
    workspace = Path(workspace).resolve()
    rows, seen = [], set()
    for journal, root in _jobs(workspace):
        seen.add(root)
        rows.append(_history_row(workspace, journal, root))
    for group in sorted(_HISTORY_GROUPS):
        parent = workspace/group
        if not parent.is_dir() or parent.is_symlink():
            continue
        for root in parent.glob('*'):
            if root.name.startswith('.') or root.is_symlink() or not root.is_dir():
                continue
            try:
                if not os.path.lexists(output_reservation_path(root)):
                    record = read_archive(root)
                    if record is not None:
                        rows.append(_history_row(workspace, None, root, record=record))
                        continue
            except _ERRORS:
                rows.append(dict(path=str(root), run_id=None, state='실행 기록 손상'))
                continue
            if root not in seen and group in _GROUPS:
                rows.append(dict(path=str(root), run_id=None, state='별도 발행 또는 소유자 불명'))
    ids = {row['run_id'] for row in rows}
    for root, record in _trashed_archives(workspace):
        if record['run_id'] not in ids:
            rows.append(_history_row(workspace, None, root, record=record))
    return sorted(rows, key=lambda row: (row['path'], row['run_id'] or ''))


_EXPERIMENT_FILES = {'training-result.json': 'train', 'validation.json': 'offline_validation',
                     'evaluation-summary.json': 'simulation_evaluation', 'hardware-report.json': 'real_evaluation'}


def _comparison_token(root, run_id, *, with_origin=False):
    """Pin the directory and result metadata without reading media or model weights."""
    if (not root.is_dir() or root.resolve() != root or '.workbench-trash' in root.parts
            or '.workbench-runs' in root.parts):
        return None
    reservation = output_reservation_path(root)
    stamp = [_path_identity(root), run_id]
    if os.path.lexists(reservation):
        marker = _document(reservation)
        if not run_id or marker['run_id'] != run_id:
            return None
        stamp.extend((marker['run_dir'], marker.get('output_generation')))
    else:
        record = read_archive(root)
        if (record and record['run_id']) != run_id:
            return None
        if record:
            stamp.extend((record['output_generation'], _stamp(root/'execution.log')))
    labels = []
    for name in ('run.json', 'experiment_manifest.json', 'inference_benchmark.json',
                 'manual-labels.json', *_EXPERIMENT_FILES):
        file = root/name
        if file.is_file():
            info = file.stat()
            target = labels if name == 'manual-labels.json' else stamp
            target.extend((name, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
    token = _digest(stamp + labels)
    return (token, _digest(stamp)) if with_origin else token


def _explicit_result(workspace, root):
    """Check the selected path's own claim without broadening workspace discovery."""
    journal, item, _ = _owner(root, allow_custom_journal=True)
    if not item.get('output_file_identity') or not item.get('result_seal'):
        raise ValueError('실행 결과의 지문을 확인할 수 없습니다.')
    return _history_row(workspace, journal, root, record=item)


def comparison_choices(workspace, extra_paths=()):
    """Offer only current experiment results and explicitly selected external directories."""
    rows = result_history(workspace)
    known = {row['path'] for row in rows}
    extras = set()
    for path in extra_paths:
        try:
            extras.add(str(Path(path).resolve(strict=True)))
        except _ERRORS:
            continue
    # Older journals may name the same output. Only a current published row
    # already covers this selection. Never discover unrelated nested results.
    scoped = set()
    for path in extras - {row['path'] for row in rows if row.get('published_stage')}:
        root = Path(path)
        try:
            if os.path.lexists(output_reservation_path(root)) or read_archive(root):
                rows.append(_explicit_result(Path(workspace), root))
                scoped.add(path)
            elif path not in known and not any(output == root for _, output in _jobs_in(root.parent)):
                rows.append(dict(path=path, run_id=None, state='외부 폴더'))
        except _ERRORS:
            continue
    choices = []
    for row in rows:
        root, run_id = Path(row['path']), row['run_id']
        stage = row.get('published_stage')
        if 'expert_round' in row or (run_id is not None and stage not in _EXPERIMENT_FILES.values()):
            continue
        try:
            token = _comparison_token(root, run_id)
        except _ERRORS:
            continue
        if not token:
            continue
        if run_id is None:
            try:
                if (root/'run.json').is_file():
                    record = _document(root/'run.json')
                    if record.get('closed') is False or 'expert_round' in record.get('execution', {}):
                        continue
                    stage = record.get('execution', {}).get('stage')
                elif (root/'experiment_manifest.json').is_file():
                    manifest = _document(root/'experiment_manifest.json')
                    if 'expert_round' in manifest:
                        continue
                    stage = manifest.get('stage')
                else:
                    stage = next((kind for file, kind in _EXPERIMENT_FILES.items() if (root/file).is_file()), None)
            except _ERRORS:
                stage = None  # Let the comparison reader explain corrupt explicitly added folders.
            if stage not in _EXPERIMENT_FILES.values():
                if str(root) not in extras:
                    continue
                stage = None
        choice = dict(path=str(root), run_id=run_id, state=row['state'], stage=stage, token=token)
        if row['path'] in scoped:
            choice['explicit_owner'] = True
        choices.append(choice)
    return sorted(choices, key=lambda row: row['path'])


def verify_comparison_choice(path, expected):
    """Check the selected owner before and after reading one comparison row."""
    root = Path(path)
    if not root.exists():
        raise FileNotFoundError(f'실행 결과 누락 · {root}')
    run_id = expected['run_id']
    try:
        token = _comparison_token(root, run_id)
        if token and token == expected['token'] and str(root) == expected['path']:
            if run_id is None:
                return
            if expected.get('explicit_owner') or not os.path.lexists(output_reservation_path(root)):
                state = _explicit_result(root.parent.parent, root)
            else:
                journal = root.parent/'.workbench-runs'/run_id
                state = _history_row(root.parent.parent, journal, root)
                if Path(_document(journal/'worker_request.json')['request']['output_path']) != root:
                    raise ValueError('실행 요청의 출력 위치가 다릅니다.')
            if (state['run_id'] == run_id and state.get('published_stage') == expected['stage']
                    and 'expert_round' not in state):
                return
    except _ERRORS:
        pass
    raise ValueError(f'실행 결과나 소유자가 변경되었습니다. 새로고침 후 다시 선택하세요 · {root}')


def label_comparison_tokens(root):
    """Snapshot the selected result and its label-independent generation around a sidecar write."""
    try:
        reservation = output_reservation_path(root)
        record = _document(reservation) if os.path.lexists(reservation) else read_archive(root)
        owner = record and record['run_id']
        return _comparison_token(root, owner, with_origin=True) or (None, None)
    except _ERRORS:
        return None, None  # An unavailable comparison must not prevent a valid label save.


def _references(workspace, root, *, generation=None, compact=False):
    """Read actual input edges. An old run's own output directory is never an input."""
    edges = set()
    past_generations = set()
    def report(path, reason, required):
        name = path.relative_to(workspace) if path.is_relative_to(workspace) else path
        edges.add((str(name), reason, required))

    def check(file, value, reason, required=True, *, base=None):
        if not isinstance(value, str) or not value or value.startswith('hf://'):
            return
        path = ((base or file.parent)/value).resolve()
        if path == root or path.is_relative_to(root):
            report(file, reason, required)

    def inputs(file, data, active, *, recipe_bytes=None):
        # Only static Recipes may lose a dependency. Live jobs still own their paths.
        pins = {}
        if recipe_bytes is not None and generation and data.get('input_identities'):
            try:
                # The general YAML reader silently collapses duplicate keys.
                pins = _parse_recipe(file, recipe_bytes).spec.input_identities
            except _ERRORS:
                pass  # Incomplete or malformed Recipe: keep every path protected.

        def declared(key, value, reason, index=0):
            required = active
            if recipe_bytes is not None and generation and key in RESULT_INPUTS:
                pin = pins.get(key)
                if key == 'datasets' and pin:
                    pin = pin[index]
                selected = pin and pin.get('generation')
                # A selected Recipe cannot consume a different compact generation.
                # Active jobs above are still protected independently of these pins.
                if selected in past_generations or (compact and selected and selected != generation):
                    reason += ' · 과거 세대 참조'
                    required = False
                elif selected != generation:
                    reason += ' · 세대 확인 불가 · 입력을 다시 선택하세요'
            check(file, value, reason, required)

        for key, raw in data.get('inputs', {}).items():
            if recipe_bytes is not None and data.get('stage') == 'train' and key in ('checkpoint','policy'):
                from .recipe import TRAIN_MODEL_INPUT
                mode = data.get('execution', {}).get('mode')
                if mode in TRAIN_MODEL_INPUT and TRAIN_MODEL_INPUT[mode] != key:
                    continue
            for index, item in enumerate(raw if isinstance(raw, list) else [raw]):
                if isinstance(item, dict):
                    item = item.get('path')
                if key in ('repo_id', 'revision', 'scene_revision'):
                    continue
                declared(key, item, f"{data.get('stage', '')} · {key}", index)
                if key == 'scene' and data['inputs'].get('scene_revision') and isinstance(item, str):
                    check(file, str(Path(item)/'exports'/data['inputs']['scene_revision']), 'Scene Revision', active)
        if data.get('execution', {}).get('resume'):
            declared('append_dataset', data.get('output', {}).get('directory'), '이어쓰기')
        if data.get('kind') == 'lerobot_mix':
            malformed = False
            for key, label in (('sources','Dataset mixer'),('feedback_evaluations','Dataset mixer · 환류 평가')):
                items = data.get(key, [] if key=='feedback_evaluations' else None)
                if not isinstance(items,list):
                    malformed = True
                    items = [items]
                for item in items:
                    if isinstance(item,dict):
                        item = item.get('dataset',item.get('path'))
                    if isinstance(item,str) and item.strip():
                        check(file, item, label, active)
                    else:
                        malformed = True
            if malformed:
                raise ValueError('혼합 설정의 입력 경로 확인 필요')

    for journal, output in _jobs(workspace):
        if output == root:
            # A generation starts with its creating job. Appends have their own
            # run IDs but keep the original generation. Never open a path from a pin.
            if generation and journal.name != generation:
                try:
                    item, proof = _journal_claim(root, journal)
                    if (proof['output_generation'] == journal.name and item['phase'] == 'terminal'
                            and item.get('output_file_identity') and item.get('result_seal')):
                        past_generations.add(journal.name)
                except _ERRORS:
                    pass  # Missing history cannot prove a reference is obsolete.
            continue
        active = None
        try:
            status = _document(journal/'run.json')
            active = status['phase'] != 'terminal'
            if (journal/'prepared.json').is_file():
                prepared = _document(journal/'prepared.json')
                inputs(journal, dict(stage=status['stage'], inputs=prepared.get('resolved_inputs', {})), active)
            if active:
                request = _document(journal/'worker_request.json')['request']
                script = Path(request['recipe_path'])
                inputs(script, _document(script), True)
        except _ERRORS:
            # A missing archive cannot reserve every unrelated output forever.
            # Still treat any recoverable input of an unknown worker as active.
            if active is not False and not (journal/'process_exit.json').exists():
                try:
                    request = _document(journal/'worker_request.json')['request']
                    script = Path(request['recipe_path'])
                    inputs(script, _document(script), True)
                except _ERRORS:
                    report(journal, '실행 입력 확인 불가', active is True)

    identity = None
    for name in ('run.json', 'workbench.json'):
        if (root/name).is_file():
            identity = _document(root/name).get('dataset_id')
            break
    # Inspect links only on explicit impact preview/recheck, never on catalog refresh.
    # An independent hardlink remains readable after the original folder is moved.
    def unavailable(error):
        report(Path(error.filename or workspace), '참조 목록 확인 불가', True)

    for base, dirs, files in os.walk(workspace, onerror=unavailable):
        parent = Path(base)
        if parent == root:
            dirs.clear()
            continue
        dirs[:] = [name for name in dirs if not name.startswith('.') and name not in (
            'runtime','diagnostics','assets','__pycache__')]
        for name in dirs + files:
            link = parent/name
            if link.is_symlink():
                try:
                    check(link, str(link), '원본 파일 링크 · 원본을 유지하거나 독립 사본을 사용하세요.')
                except _ERRORS:
                    report(link, '해석할 수 없는 링크', False)
        for name in files:
            file = parent/name
            if name.startswith('.'):
                continue
            kind = file.relative_to(workspace).parts[0]
            curated = kind == 'curation' and file.suffix == '.json'
            recipe = file.suffix in ('.yaml', '.yml')
            if not (curated or recipe or name in ('workbench-checkpoint.json', 'workbench.json','info.json',
                                                   'experiment_manifest.json', 'run.json', 'pair.json',
                                                   'candidate.json', 'scene.json', 'train_config.json')):
                continue
            try:
                data, raw = _read_document(file)
                if name == 'info.json' and file.parent.name == 'meta':
                    for key in ('video_path', 'data_path'):
                        check(file, data.get(key), '원본 데이터 경로 · 복원 또는 독립 사본 필요', base=file.parent.parent)
                if recipe and ('stage' in data or data.get('kind') == 'lerobot_mix'):
                    inputs(file, data, True, recipe_bytes=raw)
                if data.get('kind') == 'curated_native':
                    original = data['source']['path']
                    redirected = data.get('relocations', {}).get(original, original)
                    check(file, redirected, 'Curation 원본', True)
                if name == 'workbench-checkpoint.json':
                    check(file, data.get('dataset_path'), '학습 재개·Offline Validation 원본')
                    for ancestor in data.get('ancestor_datasets', ()):
                        check(file, ancestor.get('dataset_path'), '부모 모델의 검증용 학습 원본')
                if name == 'train_config.json':
                    check(file, (data.get('dataset') or {}).get('root'), '학습 설정 이력', False)
                    check(file, (data.get('policy') or {}).get('pretrained_path'), '학습 초기 가중치', False)
                if name == 'experiment_manifest.json':
                    check(file, data.get('checkpoint_path'), '평가 이력', False)
                if name == 'project.yaml':
                    for row in data.get('execution_packages', []):
                        check(file, row['path'], '등록된 실행 Revision')
                if name == 'pair.json':
                    for key in ('scene', 'scene_path', 'scene_package'):
                        check(file, data.get(key), 'Real/Sim 촬영 기준', False)
                if name == 'evidence.yaml':
                    for group in ('capture_sessions','images','snapshots','captures','pairs'):
                        for row in data.get(group, []):
                            check(file, row['path'], '촬영 원본', base=file.parent.parent)
                if identity and identity in json.dumps(data, ensure_ascii=False):
                    report(file, '데이터 계보·출처', False)
            except _ERRORS:
                if curated or kind == 'scripts' or name in ('workbench-checkpoint.json','info.json','project.yaml','evidence.yaml'):
                    try:
                        # A broken unrelated document must not block all results (e.g. a common
                        # folder name "output"). Preserve plausible relative/absolute references.
                        raw = file.read_bytes() if file.is_file() and not file.is_symlink() else b''
                        relevant = any(os.fsencode(part) in raw for part in (
                            str(root), str(root.relative_to(workspace)), os.path.relpath(root, file.parent)))
                    except OSError:
                        relevant = True
                    report(file, '참조 확인 불가', relevant)
    return [dict(path=p, reason=s, required=r) for p,s,r in sorted(edges)]

def _journal_claim(root, journal):
    item = _document(journal/'run.json')
    request, raw = _read_document(journal/'worker_request.json')
    claim = Path(item['claim_path'])
    if claim.parent != journal.parent/'requests':
        raise ValueError('실행 요청 위치 불일치')
    proof = _document(claim)
    if (item['run_id'] != journal.name or request['run_id'] != journal.name
            or Path(request['request']['output_path']) != root
            or request['request']['expected_stage'] != item['stage']
            or proof['run_id'] != journal.name or proof['run_dir'] != str(journal)
            or proof['payload_sha256'] != _sha(_bytes(request['request']))
            or proof['worker_request_sha256'] != _sha(raw)):
        raise ValueError('실행 예약·세대·요청 검증 실패')
    return item, proof


def _owner(root, *, allow_custom_journal=False):
    reservation = output_reservation_path(root)
    if not os.path.lexists(reservation):
        record = read_archive(root)
        if not record:
            raise ValueError('실행 기록을 찾을 수 없습니다.')
        return None, record, record['output_generation']
    marker = _document(reservation)
    journal = Path(marker['run_dir'])
    if (marker['run_id'] != journal.name or '.workbench-trash' in journal.parts
            or (not allow_custom_journal and journal.parent != root.parent/'.workbench-runs')):
        raise ValueError('기본 실행 이력과 일치하지 않습니다.')
    item, proof = _journal_claim(root, journal)
    if (not marker.get('output_generation')
            or any(proof.get(k) != marker[k] for k in ('output_generation','payload_sha256'))):
        raise ValueError('실행 예약·세대·요청 검증 실패')
    return journal, item, marker['output_generation']


class SelectionRequired(ValueError):
    """An old path alone no longer identifies the selected result."""


def verify_result_input(path, *, require_selection=False):
    """Resolve the current local generation without opening unrelated run histories."""
    path = Path(path)
    for root in (path, *path.parents):
        if not root.is_dir():
            continue
        marker = output_reservation_path(root)
        if os.path.lexists(marker):
            owner = _document(marker)
            journal = Path(owner['run_dir'])
            record = _document(journal/'run.json') if (journal/'run.json').is_file() else {}
        else:
            record = owner = read_archive(root)
            if not record:
                continue
        if require_selection and owner.get('output_reused'):
            raise SelectionRequired(f'실행할 원본을 다시 선택하세요 · {root}')
        if record.get('status') == 'failed' and record.get('stage') == 'real_evaluation':
            raise ValueError(f'실패한 평가 결과를 실행 입력으로 사용할 수 없습니다 · {root}')
        if record.get('output_file_identity') and tuple(record['output_file_identity']) != _path_identity(root):
            raise ValueError(f'동일 경로의 결과 폴더가 교체되었습니다 · {root}')
        seal = record.get('result_seal')
        if seal and not anchor_matches(root, seal):
            raise ValueError(f'실행 결과의 기준 파일이 변경되었습니다 · {root}')
        return owner.get('output_generation')


def _selected_owner(workspace, root, run_id):
    """A trashed generation remains verifiable after its name has been reused."""
    if not run_id and not os.path.lexists(root) and not os.path.lexists(output_reservation_path(root)):
        matches = [record for _, record in _trashed_archives(workspace, root)]
        if len(matches) == 1:
            run_id = matches[0]['run_id']
    if run_id:
        payload = workspace/'.workbench-trash'/_identifier(run_id)/'result'
        if os.path.lexists(payload):
            record = read_archive(payload)
            if record and record['run_id'] == run_id:
                return None, record, record['output_generation']
            journal = root.parent/'.workbench-runs'/run_id
            item, proof = _journal_claim(root, journal)
            return journal, item, proof['output_generation']
    journal, item, generation = _owner(root)
    if run_id and run_id != item['run_id']:
        raise SelectionRequired('과거 실행 · 현재 결과와 분리')
    return journal, item, generation


def inspect_result(workspace, path, *, run_id=None):
    workspace, root = Path(workspace).resolve(), Path(path).absolute()
    result = dict(path=str(root), run_id=run_id, state='상태 불명', references=[],
                  can_trash=False, can_restore=False, can_reconnect=False, token=None)
    try:
        if not root.is_relative_to(workspace) or root == workspace or root.resolve() != root:
            return dict(result, state='보호 대상')
        managed = _managed(workspace, root)
        if managed:
            try:
                journal, item, generation = _selected_owner(workspace, root, run_id)
            except SelectionRequired as error:
                return dict(result, state=str(error))
            except _ERRORS:
                if not run_id:
                    result['references'] = _references(workspace, root)
                raise
        else:
            result['references'] = _references(workspace, root)
            if root.parent.name in ('real_sim', 'capture') and root.parent.parent == workspace:
                journal, item, _ = _owner(root)
                if (not run_id or run_id == item['run_id']) and item.get('attempt_summary', {}).get('saved') is False:
                    return dict(result, state='미저장')
            return dict(result, state='보호 대상')
        result.update(run_id=item['run_id'], generation=generation)
        if not (workspace/'.workbench-trash'/item['run_id']/'result').is_dir():
            result['references'] = _references(workspace, root, generation=generation, compact=journal is None)
        if item['stage'] not in MANAGED_STAGES:
            return dict(result, state='보호 대상')
        status = read_status(journal).status if journal else item['status']
        if status == 'unknown':
            return result
        if item['phase'] != 'terminal' or status not in ('completed', 'failed', 'cancelled'):
            return dict(result, state='진행 중')
        if status == 'failed' and item.get('failure_cleanup_confirmed') is not True:
            return dict(result, state='실패 · 소유권 또는 정리 완료 미확인')
        if item.get('attempt_summary', {}).get('saved') is False:
            return dict(result, state='미저장')
        stored = item.get('result_seal')
        expected = item.get('output_file_identity')
        slot = workspace/'.workbench-trash'/item['run_id']
        if slot.resolve() != slot:
            return dict(result, state='보호 대상')
        payload = slot/'result'
        stored_in_trash = os.path.lexists(payload)
        target = payload if stored_in_trash else root
        if target.is_symlink():
            return dict(result, state='보호 대상')
        if not target.exists():
            result.update(state='누락', can_reconnect=bool(stored and expected))
        elif not expected:
            return dict(result, reason='출력 소유권을 확인할 수 없습니다.')
        elif tuple(expected) != _path_identity(target):
            return dict(result, state='교체')
        else:
            seal = seal_result(target)
            if not seal or stored and stored != seal:
                return dict(result, state='손상 또는 교체')
            if not stored:
                return dict(result, reason='과거 실행에 소유 기록이 없어 이동을 차단했습니다.')
            result['contents'] = _tree_hash(target, include_labels=True) if (target/'manual-labels.json').exists() else seal['tree']
            if stored_in_trash:
                receipt = _document(slot/'receipt.json')
                if receipt.get('state') != 'trashed' or (receipt['path'], receipt['generation'], receipt['run_id'], receipt['contents']) != (
                        str(root), generation, item['run_id'], result['contents']):
                    return dict(result, state='휴지통 검증 실패')
                result.update(state='휴지통', can_restore=True)
                if os.path.lexists(root) or not _restore_target_available(root, journal):
                    result.update(restore_as=True, reason='원위치에 다른 결과 또는 실행 예약이 있습니다. 다른 이름으로 복원하세요.')
            else:
                result.update(state='실패 · 정리 전용' if status == 'failed' else '정상',
                              can_trash=not any(e['required'] for e in result['references']))
        result['token'] = _digest([result, stored, expected, item['status']])
    except _ERRORS as error:
        return dict(result, reason=str(error), can_trash=False, can_restore=False, can_reconnect=False)
    return result


def _restore_target_available(root, journal):
    if journal is None:
        return not os.path.lexists(output_reservation_path(root))
    try:
        return _owner(root)[0] == journal
    except _ERRORS:
        return False


def _move(source, dest):
    """Same-FS Linux atomic rename with NOREPLACE, including existing empty directories."""
    rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    if rename is None:
        raise ValueError('덮어쓰기 방지를 지원하지 않는 파일시스템입니다.')
    if rename(-100, os.fsencode(source), -100, os.fsencode(dest), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(dest))


def change_result(workspace, path, action, *, expected, source=None, run_id=None, restore_name=None):
    """Recheck the exact preview under the worker's name lease, never delete or overwrite."""
    from .data.native import _inactive

    workspace, root = Path(workspace).resolve(), Path(path).absolute()
    if not expected or action not in ('trash', 'restore', 'reconnect') or not _managed(workspace, root):
        raise ValueError('결과 선택과 참조 확인이 필요합니다.')
    with _directory_lock(root.parent), ExitStack() as locks:
        if restore_name is None:
            locks.enter_context(_output_lease(root))
        journal, item, generation = _selected_owner(workspace, root, run_id)
        slot = workspace/'.workbench-trash'/item['run_id']
        payload = slot/'result'
        origin = root if action == 'trash' else payload
        dest = payload if action == 'trash' else root
        if restore_name is not None:
            if (action != 'restore' or not isinstance(restore_name, str) or not restore_name.strip()
                    or Path(restore_name).name != restore_name or restore_name.startswith('.')):
                raise ValueError('복원할 새 폴더 이름을 입력하세요.')
            dest = root.with_name(restore_name)
            if dest == root or not _managed(workspace, dest):
                raise ValueError('복원할 다른 폴더 이름을 선택하세요.')
            locks.enter_context(_output_lease(dest))
        if action == 'reconnect':
            origin = Path(source).absolute()
            if (not _managed(workspace, origin) or origin == root
                    or os.path.lexists(output_reservation_path(origin))):
                raise ValueError('재연결 대상은 다른 예약이 없는 작업공간 내 원본이어야 합니다.')
            locks.enter_context(_output_lease(origin))
            if any(edge['required'] for edge in _references(workspace, origin)):
                raise ValueError('재연결 원본 경로를 참조하는 작업이 있습니다.')
        if os.path.lexists(dest):
            raise ValueError(output_conflict(dest))
        if origin.resolve() != origin or not origin.is_dir() or dest.resolve() != dest:
            raise ValueError('경로 누락 또는 링크')
        if (origin/'.writer.lock').is_file():
            if (origin/'.writer.lock').is_symlink():
                raise ValueError('잘못된 기록 잠금')
            locks.enter_context(_inactive(origin))
        view = inspect_result(workspace, root, run_id=item['run_id'])
        if (not view['can_'+action] or view['token'] != expected or view.get('generation') != generation
                or (view.get('restore_as') and dest == root)
                or tuple(item['output_file_identity']) != _path_identity(origin)):
            raise ValueError('참조·소유권·세대가 달라졌거나 작업이 차단되었습니다. 참조를 다시 확인하세요.')
        if action == 'reconnect' and seal_result(origin) != item['result_seal']:
            raise ValueError('재연결 원본의 식별자 또는 파일 목록 불일치')
        if action == 'trash':
            slot.mkdir(parents=True, exist_ok=True)
            if slot.resolve() != slot:
                raise ValueError('휴지통 경로 오류')
            _sync(slot.parent)
        receipt = dict(path=str(root), run_id=item['run_id'], generation=generation,
                       contents=view.get('contents'), state='moving')
        if restore_name is not None:
            # Do not rewrite the historical output claim or transfer it to a different path.
            receipt['restored_to'] = str(dest)
        if action == 'trash':
            _atomic(slot/'receipt.json', receipt)
        if (_path_identity(origin) != tuple(item['output_file_identity']) or origin.resolve() != origin
                or action == 'restore' and dest == root and not _restore_target_available(root, journal)
                or dest.resolve() != dest or _selected_owner(workspace, root, item['run_id']) != (journal, item, generation)):
            raise ValueError('이동 전 대상 또는 소유권이 변경되었습니다.')
        _move(origin, dest)
        previous = None
        try:
            _sync(origin.parent)
            _sync(dest.parent)
            if _path_identity(dest) != tuple(item['output_file_identity']):
                raise ValueError('이동 중 대상이 교체되었습니다.')
            if restore_name is not None:
                # A restored copy is independent. Keep a stale destination marker
                # with the trash receipt instead of binding it to this directory.
                marker = output_reservation_path(dest)
                if os.path.lexists(marker):
                    _move(marker, slot/'previous-destination.json')
                    previous = marker
            if action != 'reconnect':
                _atomic(slot/'receipt.json', dict(receipt, state='trashed' if action == 'trash' else 'restored'))
        except Exception as error:
            try:
                _move(dest, origin)
                if previous is not None:
                    _move(slot/'previous-destination.json', previous)
                _sync(origin.parent)
                _sync(dest.parent)
            except OSError as rollback:
                raise RuntimeError(f'이동 기록 실패 · 원본 보존 위치 확인 필요 {dest} · {rollback}') from error
            raise
        if action == 'restore' and journal is None and previous is None:
            # The restored result carries its own identity. A completed receipt
            # must not turn into a permanent history of previously used names.
            try:
                (slot/'receipt.json').unlink()
                slot.rmdir()
                slot.parent.rmdir()
            except OSError:
                pass  # Other trash entries may still occupy either directory.
        return dict(path=str(root if action == 'trash' else dest), state='휴지통' if action == 'trash' else '복원 완료')
