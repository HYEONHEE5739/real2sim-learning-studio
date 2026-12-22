"""Keep one result-local summary after Studio consumes a worker's final events."""
from contextlib import suppress
import json
import os
from pathlib import Path
import uuid

from .ipc import _decode, _directory_lock, _identifier, _read, _sync, commands_finished
from . import run

_SCHEMA = 'studio.execution/1'
_FINISHED = ('completed', 'cancelled')
_TRANSIENT = {
    'run.json', 'worker_request.json', 'prepared.json', 'spawn.json', 'execution.launch',
    'worker.claim', 'process_exit.json', 'stdout.log', 'events.idx', 'events.jsonl',
    'control.sqlite3', 'session-heartbeat.json',
}


def read_archive(root):
    """Return the local result summary. Its saved path is descriptive, never a live handle."""
    root = Path(root)
    path = root/'execution.log'
    if not os.path.lexists(path):
        return None
    if root.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError(f'잘못된 결과 요약 · {path}')
    item = _decode(path.read_bytes())
    if (not isinstance(item, dict) or item.get('schema') != _SCHEMA
            or item.get('phase') != 'terminal' or item.get('status') not in _FINISHED
            or not isinstance(item.get('stage'), str) or not item['stage']
            or item.get('output_file_identity') != list(run._path_identity(root))):
        raise ValueError(f'현재 결과와 실행 요약이 일치하지 않습니다 · {root}')
    for key in ('run_id', 'output_generation'):
        _identifier(item.get(key))
    return item


def _log_tail(journal):
    parts = []
    for name in ('stdout.log', 'official.log', 'hub.log'):
        path = journal/name
        if path.is_file():
            with path.open('rb') as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - 8192))
                text = f.read(8192).decode('utf-8', errors='replace').strip()
                if text:
                    parts.append(text)
    return '\n'.join(parts)


def _save(output, item, previous):
    """Publish before releasing the reservation. Never replace an unrelated file."""
    target = output/'execution.log'
    tmp = output/('.execution-' + uuid.uuid4().hex)
    try:
        with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                       'w', encoding='utf-8') as stream:
            json.dump(item, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        if list(run._path_identity(output)) != item['output_file_identity']:
            raise ValueError('결과 폴더가 바뀌었습니다.')
        if previous is None:
            os.link(tmp, target)
        elif (previous['output_generation'] == item['output_generation']
              and read_archive(output) == previous):
            os.replace(tmp, target)
        else:
            raise ValueError('다른 실행의 요약을 덮어쓸 수 없습니다.')
        _sync(output)
    finally:
        tmp.unlink(missing_ok=True)


def _temporary_files(journal, prepared):
    """Return only files owned by this stage, including its frozen resume input."""
    allowed = set(_TRANSIENT)
    if prepared['stage'] == 'train':
        allowed.update(('official.log', 'official-config.json', 'training-intent.json'))
        for name in prepared['resolved_inputs'].get('checkpoint', {}).get('files', {}):
            file = Path('resume-input')/name
            allowed.add(str(file))
            allowed.update(map(str, file.parents))
    elif prepared['stage'] in ('hub_download', 'hub_upload'):
        allowed.update(('hub.log', 'hub-result.json'))
    paths = sorted(journal.rglob('*'), reverse=True)
    for path in paths:
        if (str(path.relative_to(journal)) not in allowed or path.is_symlink()
                or path.stat().st_uid != os.getuid() or not (path.is_file() or path.is_dir())):
            raise ValueError(f'임시 파일의 소유권을 확인할 수 없습니다 · {path}')
    return paths


def _release_recipe(owned, output, saved):
    """Keep user files, edits and replacements, even if the name is unchanged."""
    if owned:
        path, created = owned
        with suppress(OSError):
            current = path.lstat()
            if (path.with_suffix('') == output and os.path.samestat(created, current)
                    and created.st_ctime_ns == current.st_ctime_ns and saved == path.read_bytes()):
                path.unlink()


def compact_run(handle, consumed_seq, *, generated_recipe=None):
    """Called by the owning Studio after callbacks and exit. Uncertain jobs stay intact."""
    from .results import _owner, anchor_matches
    try:
        journal = Path(handle['run_dir'])
        output = Path(handle['output_path'])
        if (journal != output.parent/'.workbench-runs'/_identifier(handle['run_id'])
                or journal != journal.resolve() or output != output.resolve()):
            return False
        with run._output_lease(output), _directory_lock(journal):
            marker = run.output_reservation_path(output)
            owner, record, generation = _owner(output)
            if (owner != journal or record.get('phase') != 'terminal'
                    or record.get('status') not in _FINISHED or record.get('error')
                    or record.get('result_seal_error') or record['last_event_seq'] != consumed_seq
                    or not commands_finished(journal)):
                return False
            report = _read(journal/'process_exit.json')
            if (type(report.get('exit_code')) is not int or report['exit_code'] != 0
                    or report.get('pid') != record['worker_identity']['pid']):
                return False
            request = _read(journal/'worker_request.json')['request']
            request_id = record['request_id']
            claim = Path(record['claim_path'])
            if (request.get('request_id') != request_id or handle['request_id'] != request_id
                    or claim != journal.parent/'requests'/(run._sha(request_id.encode()) + '.json')
                    or any(p.stat().st_uid != os.getuid() for p in (journal, marker, claim))):
                return False
            prepared = _read(journal/'prepared.json')
            snapshot = prepared['saved_yaml']['recipe']
            saved = run.snapshot_bytes(snapshot)
            if prepared['stage'] != record['stage'] or run._sha(saved) != request['expected_recipe_sha256']:
                return False
            files = _temporary_files(journal, prepared)
            if os.path.lexists(output):
                if (not output.is_dir() or record.get('output_file_identity') != list(run._path_identity(output))
                        or (record.get('result_seal') and not anchor_matches(output, record['result_seal']))):
                    return False
                previous = read_archive(output)
                item = {k: record[k] for k in ('run_id', 'stage', 'status', 'phase', 'output_file_identity',
                        'result_seal', 'attempt_summary', 'completed_episodes', 'progress', 'output_refs', 'error')
                        if k in record}
                if item['stage'] == 'train' and isinstance(item.get('attempt_summary'), dict):
                    for key in ('metrics', 'checkpoints'):
                        item['attempt_summary'].pop(key, None)  # Already in training-result.json
                item.update(schema=_SCHEMA, output_generation=_identifier(generation), output_path=str(output),
                            output_reused=bool(_read(marker).get('output_reused')), exit_code=0,
                            process_error=None, recipe_path=request['recipe_path'],
                            saved_yaml={'recipe': snapshot},
                            log=_log_tail(journal))
                _save(output, item, previous)
                if read_archive(output) != item:
                    return False
            elif record.get('output_file_identity') is not None:
                return False
            marker.unlink()
            claim.unlink()
            for path in files:
                if path.is_dir():
                    path.rmdir()
                else:
                    path.unlink()
            journal.rmdir()
            if generated_recipe and str(generated_recipe[0]) == request['recipe_path']:
                _release_recipe(generated_recipe, output, saved)
            with suppress(OSError), _directory_lock(output.parent):
                claim.parent.rmdir()
                journal.parent.rmdir()
            return True
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError):
        # A cleanup failure must neither invalidate a result nor erase diagnostic evidence.
        return False
