"""Run-local status projection of durably published Native attempts."""

COUNTERS = ('attempts', 'successes', 'failures', 'skipped', 'cancelled')


def _environment(index):
    return dict.fromkeys(COUNTERS, 0) | dict(env_index=index, state='idle', episode_id=None, frames=0)


def attempt_counter(row):
    status = row['status']
    if row.get('diagnostics', {}).get('status') == 'skipped' or status == 'skipped':
        return 'skipped'
    return {'success': 'successes', 'cancelled': 'cancelled'}.get(status, 'failures')


def attach_progress(owner, events, count, **limits):
    from .data.native import history

    book = _attempt_book(history(owner.root), count, limits)
    events({'kind': 'status', 'payload': {'progress': snapshot(book)}})
    owner.attempt_progress = book

    def published(row):
        completion = _completion(row)
        _complete(book, completion)
        events({'kind': 'status', 'payload': {'progress': {**snapshot(book), '_completed_attempt': completion}}})

    owner.attempt_published = published


def _attempt_book(rows, count, limits):
    book = {'summary': limits, 'per_env': {index: _environment(index) for index in range(count)}}
    for row in rows:
        _complete(book, _completion(row))
    return book


def saved_attempt_progress(rows, execution):
    stage = execution.get('stage')
    if stage not in ('annotation', 'datagen', 'simulation_evaluation'):
        return {}
    if stage == 'datagen':
        limits = {key: execution.get(key) for key in ('target_successes', 'max_attempts')}
    else:
        limits = {'total_episodes': execution.get('episodes') if stage == 'simulation_evaluation' else None}
    book = _attempt_book(rows, 1, limits)
    result = snapshot(book)
    for row in result['per_env']:
        row['state'] = 'done'
    return result


def _completion(row):
    diagnostics = row.get('diagnostics', {})
    return {
        'env_index': diagnostics.get('env_index') or 0, 'counter': attempt_counter(row),
        'episode_id': row['episode_id'] or row.get('intent_id'),
        'frames': diagnostics.get('frames', diagnostics.get('steps')),
    }


def _complete(book, completion):
    index = completion['env_index']
    row = book['per_env'].setdefault(index, _environment(index))
    row['attempts'] += 1
    row[completion['counter']] += 1
    if completion['frames'] is not None:
        row['frames'] = completion['frames']
    elif row['state'] not in ('running', 'paused'):
        row['frames'] = 0
    row['state'] = 'idle'
    if completion['episode_id'] is not None:
        row['episode_id'] = completion['episode_id']


def observe_frame(state, payload):
    book = state.get('attempt_progress')
    if book is None or not {'tick', 'env_index'} <= payload.keys():
        return
    index = payload['env_index']
    row = book['per_env'].setdefault(index, _environment(index))
    episode_id = payload.get('episode_id')
    paused = row['state'] == 'paused' and row['episode_id'] == episode_id
    paused = payload.get('progress', {}).get('expert_paused', paused)
    row.update(state='paused' if paused else 'running', episode_id=episode_id, frames=payload['tick'])


def update_progress(state, payload):
    progress = payload.get('progress', {})
    if 'attempt_progress' not in state and 'summary' in progress and 'per_env' in progress:
        state['attempt_progress'] = {'summary': progress['summary'], 'per_env': {
            row['env_index']: row.copy() for row in progress['per_env']}, 'legacy': {}}
    book = state.get('attempt_progress')
    if book is None:
        return payload
    if completion := progress.get('_completed_attempt'):
        _complete(book, completion)
    observe_frame(state, payload)
    book['legacy'].update({key: value for key, value in progress.items()
                           if key not in ('_completed_attempt', 'summary', 'per_env')})
    return {**payload, 'progress': {**book['legacy'], **snapshot(book)}}


def snapshot(book):
    rows = [dict(book['per_env'][i]) for i in sorted(book['per_env'])]
    summary = {**book['summary'], **{key: sum(row[key] for row in rows) for key in COUNTERS}}
    if summary.get('target_successes') is not None and summary.get('max_attempts') is not None:
        summary['shortfall'] = max(0, summary['target_successes'] - summary['successes'])
        summary['goal_reached'] = not summary['shortfall']
        summary['remaining_attempts'] = max(0, summary['max_attempts'] - summary['attempts'])
    return {'summary': summary, 'per_env': rows}


def attempt_result_summary(owner, original):
    book = getattr(owner, 'attempt_progress', None)
    if book is None:
        return original
    progress = snapshot(book)
    for row in progress['per_env']:
        row['state'] = 'done'
    return {**original, **progress}


def finish_progress(state, root):
    from .run import _read, _atomic

    book = state.get('attempt_progress')
    if book is None:
        return {}
    for row in book['per_env'].values():
        row['state'] = 'done'
    result = snapshot(book)
    record = _read(root / 'run.json')
    record['progress'] = {**record.get('progress', {}), **result}
    _atomic(root / 'run.json', record)
    return result
