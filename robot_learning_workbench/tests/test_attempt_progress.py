import pytest


@pytest.mark.parametrize('count', [1, 2])
@pytest.mark.parametrize('stage,limits', [
    ('annotation', {'total_episodes': 5}),
    ('datagen', {'target_successes': 3, 'max_attempts': 5}),
    ('simulation_evaluation', {'total_episodes': 5}),
])
def test_attempt_counters_survive_frame_throttle_and_terminal(tmp_path, monkeypatch, count, stage, limits):
    from test_native_dataset import episode
    from robot_learning_workbench.attempt_progress import attach_progress, finish_progress
    from robot_learning_workbench import run
    from robot_learning_workbench.data.native import NativeRun

    root = tmp_path / 'ipc'
    root.mkdir()
    run._atomic(root / 'run.json', {'stage': stage})
    monkeypatch.setattr(run.time, 'monotonic', lambda: 1.0)
    state = {'seq': 0, 'context': {}, 'frame_progress': {}}
    events = lambda event: run._stage_event(root, state, event)
    with NativeRun(tmp_path / 'data', {'stage': stage, 'seed': 1}) as owner:
        attach_progress(owner, events, count, **limits)
        for index, status in enumerate(('success', 'failure', 'ik_failure', 'failure', 'cancelled')):
            env = index % count
            episode_id = f'episode-{index}'
            payload = {'env_index': env, 'episode_id': episode_id, 'tick': 0, 'progress': {'frames': 0}}
            events({'kind': 'status', 'payload': payload})
            seq = state['seq']
            events({'kind': 'status', 'payload': {**payload, 'tick': 1}})
            assert state['seq'] == seq
            assert state['env_contexts'][env]['tick'] == 1
            segment = owner.segment(episode_id)
            claim = owner.claim_attempt(segment)
            saved = episode_id if status == 'success' else None
            if saved:
                segment.write_episode(episode(2), episode_id=saved)
            segment.record_attempt(claim, status=status, episode_id=saved,
                                   diagnostics={'env_index': env, 'status': 'skipped' if index == 3 else status})
            segment.commit()
            assert state['seq'] == seq + 1
            event = run.read_events(root, seq).items[0]
            assert 'tick' not in event['payload']
            assert event['payload']['progress']['summary']['attempts'] == index + 1
            assert event['payload']['progress']['frames'] == 0
            assert event['payload']['progress']['per_env'][env]['frames'] == 1

    final = finish_progress(state, root)
    assert final['summary'] == {**limits, 'attempts': 5, 'successes': 1, 'failures': 2, 'skipped': 1, 'cancelled': 1}
    assert all(env['state'] == 'done' for env in final['per_env'])
    for key in ('attempts', 'successes', 'failures', 'skipped', 'cancelled'):
        assert sum(row[key] for row in final['per_env']) == final['summary'][key]
    assert run._read(root / 'run.json')['progress']['summary'] == final['summary']


def test_large_env_vector_keeps_complete_snapshot_outside_bounded_ipc_event(tmp_path):
    from types import SimpleNamespace
    from robot_learning_workbench.attempt_progress import attach_progress
    from robot_learning_workbench import run

    run._atomic(tmp_path / 'run.json', {'stage': 'simulation_evaluation'})
    state = {'seq': 0, 'context': {}, 'frame_progress': {}}
    owner = SimpleNamespace(root=tmp_path / 'dataset')
    attach_progress(owner, lambda event: run._stage_event(tmp_path, state, event), 650, total_episodes=900)
    event = run.read_events(tmp_path).items[0]
    assert len(run._bytes(event)) <= 65536
    assert event['payload']['progress']['per_env_in_run_record'] is True
    assert len(run._read(tmp_path / 'run.json')['progress']['per_env']) == 650


def test_workbench_attempt_progress_switches_between_single_and_multi_env(tmp_path):
    from test_pipeline_scripts import qt

    qt('''
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.workflow import WorkflowPage

app = QApplication([])
page = WorkflowPage('simulation_evaluation', '/no/worker', 'modules')
page.timer.stop()
rows = [dict(env_index=i, attempts=1, successes=int(i==0), failures=int(i==1),
             skipped=0, cancelled=0, state='running', episode_id=f'evaluation-{i+1}', frames=15)
        for i in range(2)]
summary = dict(attempts=2, total_episodes=10, successes=1, failures=1, skipped=0, cancelled=0)
assert page.show_attempt_progress({'summary': summary, 'per_env': rows})
assert '완료 2 / 전체 10 · 성공 1 · 실패 1' in page.progress_text.text()
assert not page.env_progress.isHidden()
assert page.env_progress.topLevelItem(1).text(3) == '1'
assert page.env_progress.topLevelItem(1).text(6) == '15'
assert page.show_attempt_progress({'summary': summary, 'per_env': rows[:1]})
assert page.env_progress.isHidden()
assert not page.show_attempt_progress({})
assert page.env_progress.topLevelItemCount() == 0
for stage, rate in [('annotation', '채택률'), ('datagen', '성공률')]:
    stage_page = WorkflowPage(stage, '/no/worker', 'modules')
    stage_page.timer.stop()
    assert stage_page.show_attempt_progress({'summary': summary, 'per_env': rows})
    assert f'{rate} 50.0%' in stage_page.progress_text.text()
    assert stage_page.env_progress.topLevelItemCount() == 2
''', tmp_path)
