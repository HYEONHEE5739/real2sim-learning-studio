"""Worker ownership, file-backed IPC and producer lifecycle."""

import hashlib
import json
import os
import pytest
import signal
import subprocess
import sys
import threading
import time
import yaml

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from robot_learning_workbench import run, run as w
from robot_learning_workbench.commands import command_channels, control_commands, step_completed
from robot_learning_workbench.recipe import read_recipe
from robot_learning_workbench.run import _command
from authoring_fixture import annotation_doc, dataset, scene


# Attempt progress

@pytest.mark.parametrize('count', [1, 2])
@pytest.mark.parametrize('stage,limits', [
    ('annotation', {'total_episodes': 5}),
    ('datagen', {'target_successes': 3, 'max_attempts': 5}),
    ('simulation_evaluation', {'total_episodes': 5}),
])
def test_attempt_counters_survive_frame_throttle_and_terminal(tmp_path, monkeypatch, count, stage, limits):
    from checkpoint_fixture import episode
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
    goal = dict(goal_reached=False, remaining_attempts=0, shortfall=2) if stage == 'datagen' else {}
    assert final['summary'] == {**limits, **goal, 'attempts': 5, 'successes': 1, 'failures': 2, 'skipped': 1, 'cancelled': 1}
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


# Capture session protocol

def test_session_control_uses_explicit_existing_r03_envelope(tmp_path):
    for kind,payload in [('session_snapshot',{}),('session_disconnect',{}),('session_finish',{}),('teleop_start',dict(request_id='current',requested_ns=1)),('teleop_stop',{})]:
        assert _command({'command_id':'one','kind':kind,'payload':payload})['kind']==kind
    for kind in ('p2_start','p2_stop','p2_cancel'):
        assert _command({'command_id':'one','kind':kind,'payload':{}})['kind']==kind
        with pytest.raises(Exception):
            _command({'command_id':'one','kind':kind,'payload':dict(wrist=False)})
    for payload in ({}, {'approved':True}, dict(request_id='current',requested_ns=True)):
        with pytest.raises(Exception):_command({'command_id':'one','kind':'teleop_start','payload':payload})

def test_session_heartbeat_is_bounded_latest_liveness_not_durable_user_commands(tmp_path):
    import time
    from robot_learning_workbench.run import touch_session,RunHandle,_poll_commands
    root=tmp_path/'runone';root.mkdir();(root/'run.json').write_text(json.dumps({'request_id':'req','stage':'capture_session'}))
    handle=RunHandle('runone','req',root)
    for _ in range(5):touch_session(handle,time.monotonic_ns())
    assert not (root/'control.sqlite3').exists()
    state={'seen_commands':set(),'command_seq':0}
    rows=_poll_commands(root,state,'capture_session');assert rows[-1]['kind']=='session_heartbeat'
    assert not (root/'control.lock').exists()
    assert len(list(root.glob('session-heartbeat.json')))==1 and not state['seen_commands']


# Run claims

def request(tmp_path,request_id='intent'):
    (tmp_path/'data/meta').mkdir(parents=True,exist_ok=True);(tmp_path/'data/meta/info.json').write_text('{}');(tmp_path/'train.json').write_text('{"policy":{"type":"act"}}')
    path=tmp_path/'train.yaml';path.write_text('''schema_version: 1
stage: train
inputs: {dataset: data, training_config: train.json}
execution: {mode: scratch}
output: {directory: output}
''')
    return w.start_request(path, request_id)

@pytest.mark.parametrize('frontend', ['studio', 'cli'])
@pytest.mark.parametrize('stage', ['hub_download', 'paired_session', 'source', 'train'])
def test_one_prepare_per_start(tmp_path, monkeypatch, capsys, record_property, frontend, stage):
    from collections import Counter
    from types import SimpleNamespace
    from robot_learning_workbench import cli, recipe, recipe_inputs
    from scene_contract import so101
    from robot_learning_workbench.robot import session_devices
    from robot_learning_workbench.ui import operations
    from authoring_fixture import source_doc

    if stage == 'hub_download':
        path = tmp_path/'hub.yaml'
        path.write_text(yaml.safe_dump(dict(schema_version=1, stage=stage,
            inputs={'repo_id':'fixture/local','revision':'a'*40},
            execution={'repo_type':'dataset'},output={'directory':'receipt'})))
    elif stage == 'paired_session':
        from authoring_fixture import observation_recipe
        path, _, _ = observation_recipe(tmp_path, with_leader=True)
    elif stage == 'source':
        scene.__wrapped__(tmp_path)
        path = source_doc(tmp_path).path
    else:
        path = request(tmp_path).recipe_path
    # Editor selection and explicit inspection are outside a new start.
    selected = yaml.safe_load(path.read_text())
    path.write_text('# harmless edit\n' + path.read_text())
    modules = Path(__file__).resolve().parents[1]/'task_modules.yaml'
    counts = Counter()
    def watch(module, name):
        method = getattr(module, name)
        def counted(*args, **kwargs):
            counts[name] += 1
            return method(*args, **kwargs)
        monkeypatch.setattr(module, name, counted)
    for module, name in ((recipe, '_parse_recipe'), (recipe, 'prepare_recipe'), (cli, 'prepare_recipe'),
                         (recipe_inputs, 'resolve_recipe_inputs'), (so101,'joint_specs'),
                         (operations,'prepared')):
        watch(module, name)
    capsys.readouterr()
    with monkeypatch.context() as patch:
        patch.setattr(w.subprocess, 'Popen', lambda *a, **kw:SimpleNamespace(pid=os.getpid()))
        if frontend == 'studio':
            import io
            import importlib.util
            find_spec = importlib.util.find_spec
            patch.setattr(importlib.util, 'find_spec', lambda name, *a, **kw:
                          None if name == 'pxr' else find_spec(name, *a, **kw))
            payload = dict(operation='start', arguments=dict(
                path=str(path), request_id='intent', modules=str(modules), selected=selected))
            patch.setattr(sys, 'stdin', io.StringIO(json.dumps(payload)))
            assert operations.main() == 0
            response = json.loads(capsys.readouterr().out)['result']
        else:
            assert cli.main(['run',str(path),'--request-id','intent','--task-modules',str(modules)]) == 0
            response = json.loads(capsys.readouterr().out)
    assert counts == {'_parse_recipe':1}
    def run_fixture(plan, **callbacks):
        assert plan.stage == stage
        if stage == 'hub_download':
            class Transfer:
                def __init__(self, *args, **kwargs):
                    self.stdin = self
                def write(self, raw):
                    payload = json.loads(raw)
                    assert payload['operation'] == stage
                    w._atomic(Path(payload['result_file']), {'local_fixture':True})
                def close(self):
                    pass
                def poll(self):
                    return 0
                wait = poll
            with monkeypatch.context() as patch:
                patch.setattr(subprocess, 'Popen', Transfer)
                result = w._run_stage(plan, **callbacks)
            assert w._read(plan.output_path/'hub-result.json')['local_fixture']
            return result
        if stage == 'paired_session':
            from robot_learning_workbench.robot import real_sim
            devices, cameras, bounds = session_devices.construct(plan)
            assert set(devices) == {'follower','leader'} and bounds
            session = real_sim.RealSimSession(plan, devices, cameras, bounds=bounds, events=callbacks['events'])
            assert not hasattr(session,'queue') and session.teleoperation is not None
            with monkeypatch.context() as patch:
                patch.setattr(real_sim, 'RenderProcess', lambda *a:SimpleNamespace(close=lambda:None))
                session.connect()
                session.close()
            assert not plan.output_path.exists()
        return w.StageResult('completed')
    result = w.execute(w.load_worker_request(Path(response['run_dir'])), _runner=run_fixture)
    assert result.status == 'completed', result.error
    expected = dict(_parse_recipe=1, prepare_recipe=1, resolve_recipe_inputs=1)
    if stage == 'paired_session':
        expected['joint_specs'] = 1
    record_property('calls', dict(counts))
    assert counts == expected


def test_worker_uses_selected_isaac_runtime_without_preview_parser(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import importlib.util
    from real2sim_builder import cameras

    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, 'find_spec', lambda name, *a, **kw:
                        None if name == 'pxr' else find_spec(name, *a, **kw))
    library = str(tmp_path/'usd')
    environment = dict(os.environ, PYTHONPATH=library, LD_LIBRARY_PATH=library+'/bin')
    monkeypatch.setattr(cameras, 'isaac_usd_environment', lambda: environment.copy())
    env = w._worker_environment(SimpleNamespace(stage='annotation', engine='isaaclab'))
    assert library in env['PYTHONPATH'].split(os.pathsep)
    assert env['LD_LIBRARY_PATH'] == library+'/bin'


def test_studio_reloads_model_and_rejects_redirected_output(tmp_path, monkeypatch):
    from robot_learning_workbench.ui.operations import execute

    path = request(tmp_path).recipe_path
    chosen = yaml.safe_load(path.read_text())
    data = yaml.safe_load(path.read_text())
    args = dict(operation='start',arguments=dict(path=str(path),selected=chosen,request_id='studio'))
    monkeypatch.setattr(w.subprocess,'Popen',lambda *a, **kw:None)
    path.write_text('schema_version: [')
    with pytest.raises(ValueError):
        execute(args)
    data['output']['directory'] = 'changed'
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError, match='출력 위치'):
        execute(args)
    data['output'] = chosen['output']
    data['execution']['mode'] = 'finetune'
    data['inputs']['policy'] = 'new-model'
    (tmp_path/'new-model').mkdir()
    w._atomic(tmp_path/'new-model/config.json', {'type':'act'})
    path.write_text(yaml.safe_dump(data))
    response = execute(args)
    assert response['recipe']['inputs']['policy'] == 'new-model'
    def runner(plan, **kwargs):
        assert plan.resolved_inputs['policy']['path'] == str(tmp_path/'new-model')
        return w.StageResult('completed')
    assert w.execute(w.load_worker_request(Path(response['run_dir'])), _runner=runner).status == 'completed'


def test_new_annotation_consumes_recreated_source_not_earlier_owner(tmp_path, monkeypatch, scene):
    from robot_learning_workbench import recipe, results
    from authoring_fixture import recipe_preparation_registry

    (tmp_path/'execution.log').write_text('unrelated text log')
    dataset(tmp_path, scene)
    doc = annotation_doc(tmp_path)
    def read():
        return recipe.prepare_recipe(doc, tasks=recipe_preparation_registry()).catalogs['dataset']
    old = read()
    root = old.root
    root.rename(tmp_path/'previous')
    (tmp_path/'previous/execution.log').write_text('{')
    dataset(tmp_path, scene)
    (root/'run.json').touch()
    assert read().identity.dataset_id != old.identity.dataset_id
    with w._output_lease(root):
        with pytest.raises(w.RunError):
            results.verify_result_input(root)


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'utf-16'])
def test_start_decodes_saved_yaml_and_pins_values(tmp_path, encoding):
    original = request(tmp_path)
    original.recipe_path.write_bytes(('# a comment\r\n'+original.recipe_path.read_text()).encode(encoding))
    assert w.start_request(original.recipe_path, original.request_id) == original


def test_concurrent_same_request_starts_only_one_process(tmp_path,monkeypatch):
    calls=[]
    class Process:
        pid=123456
    monkeypatch.setattr(w.subprocess,'Popen',lambda *a,**kw:(calls.append(a),Process())[1])
    req=request(tmp_path)
    def start(_):
        try:return w.start(req)
        except w.RunError as ex:
            assert ex.code=='RUN_STATE_UNKNOWN';return None  # in-progress durable claim, never launch again
    with ThreadPoolExecutor(max_workers=8) as pool:handles=list(pool.map(start,range(8)))
    handle=next(h for h in handles if h)
    assert len(calls)==1 and w.start(req).run_id==handle.run_id
    assert all(h is None or h.run_id==handle.run_id for h in handles)
    with pytest.raises(w.RunError) as ex:w.start(replace(req, recipe=dict(req.recipe, inputs=dict(dataset='other', training_config='train.json'))))
    assert ex.value.code=='REQUEST_CONFLICT'

def test_partial_claim_is_unknown_and_not_removed(tmp_path,monkeypatch):
    req=request(tmp_path);root=tmp_path/'runs';(root/'requests').mkdir(parents=True)
    path=root/'requests'/(w._sha(req.request_id.encode())+'.json');path.write_bytes(b'')
    with pytest.raises(w.RunError) as ex:w.start(req,run_root=root)
    assert ex.value.code=='RUN_STATE_UNKNOWN' and path.read_bytes()==b''

def test_different_requests_cannot_reserve_same_output(tmp_path,monkeypatch):
    leases = []
    def launch(*args, **kwargs):
        fd, = kwargs['pass_fds']
        leases.append(os.dup(fd))  # Model the descriptor passed to a live monitor.
    monkeypatch.setattr(w.subprocess, 'Popen', launch)
    req = request(tmp_path)
    try:
        w.start(req)
        with pytest.raises(w.RunError, match='사용 중인 워커'):
            w.start(replace(req,request_id='second'))
        assert len(leases) == 1
    finally:
        for fd in leases:
            os.close(fd)
    assert not w.output_reservation_path(req.output_path).with_suffix('.lock').exists()


def test_run_cannot_create_output_or_journal_in_checkout_docs(tmp_path, monkeypatch):
    monkeypatch.setattr(w, 'PROJECT_ROOT', tmp_path)
    req = request(tmp_path)
    docs = tmp_path / 'docs'
    with pytest.raises(w.RunError, match='문서 폴더'):
        w.start(req, run_root=docs / 'journal')
    req.recipe_path.write_text(req.recipe_path.read_text().replace('directory: output', 'directory: docs/run'))
    with pytest.raises(w.RunError, match='문서 폴더'):
        w.start(w.start_request(req.recipe_path, 'another'), run_root=tmp_path / 'journal')
    assert not docs.exists() and not (tmp_path / 'journal').exists()
    docs.mkdir()
    (tmp_path / '.workbench-runs').symlink_to(docs, target_is_directory=True)
    journal = tmp_path / 'journal'
    journal.mkdir()
    (journal / 'requests').symlink_to(docs, target_is_directory=True)
    for root in (None, journal):
        with pytest.raises(w.RunError, match='문서 폴더'):
            w.start(req, run_root=root)
    assert not list(docs.iterdir())


@pytest.mark.parametrize('kind', ['file', 'empty', 'dangling-link'])
def test_existing_output_rejected_without_new_files(tmp_path, monkeypatch, kind):
    req = request(tmp_path)
    output = req.output_path
    if kind == 'file':
        output.write_text('preserve')
    elif kind == 'empty':
        output.mkdir()
    else:
        output.symlink_to(tmp_path/'missing')
    before = set(tmp_path.rglob('*'))
    with pytest.raises(w.RunError, match='이미 있는 이름입니다') as conflict:
        w.start(req)
    assert conflict.value.code == 'OUTPUT_EXISTS' and str(output) in str(conflict.value)
    assert before == set(tmp_path.rglob('*'))
    if kind == 'empty':
        output.rmdir()
    else:
        output.unlink()
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
    w.start(req)


@pytest.mark.parametrize('terminal', ['completed', 'cancelled', 'failed'])
def test_deleted_workflow_output_can_be_reused_after_terminal_run(tmp_path, monkeypatch, terminal):
    calls = []
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: calls.append(a))
    req = request(tmp_path)
    first = w.start(req)
    output = req.output_path
    output.mkdir()
    w._status(first.run_dir, terminal, 'terminal')
    marker = w.output_reservation_path(output)
    # Also exercise markers written before output generations were introduced.
    prior = w._read(marker)
    prior.pop('output_generation', None)
    w._atomic(marker, prior)
    with pytest.raises(w.RunError) as exc:
        w.start(replace(req, request_id='existing-folder'))
    assert exc.value.code == 'OUTPUT_EXISTS' and w._read(marker) == prior
    output.rmdir()
    leases = []
    def spawn(*args, **kwargs):
        calls.append(args)
        leases.append(os.dup(kwargs['pass_fds'][0]))
    monkeypatch.setattr(w.subprocess, 'Popen', spawn)
    def compete(i):
        try:
            return w.start(replace(req, request_id=f'new-{i}'))
        except w.RunError as error:
            assert error.code == 'OUTPUT_EXISTS'
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            second, = filter(None, pool.map(compete, range(4)))
    finally:
        for fd in leases:
            os.close(fd)
    assert len(calls) == 2 and second.run_id != first.run_id
    assert w._read(marker)['run_id'] == second.run_id
    assert w.read_status(first.run_dir).status == terminal and w.start(req) == first
    assert not w.output_matches_run(output, first.run_dir)
    assert w.output_matches_run(output, second.run_dir)

@pytest.mark.parametrize('damaged', ['unknown','unreadable','missing'])
def test_history_alone_never_blocks_deleted_output(tmp_path, monkeypatch, damaged):
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
    req = request(tmp_path)
    first = w.start(req)
    w._atomic(first.run_dir/'spawn.json', {'identity_unobservable': True})
    assert w.read_status(first.run_dir).status == 'unknown'
    marker = w.output_reservation_path(req.output_path)
    if damaged == 'unreadable':
        marker.write_bytes(b'{')
    elif damaged == 'missing':
        (first.run_dir/'run.json').unlink()
    second = w.start(replace(req, request_id='another'))
    assert w._read(marker)['run_id'] == second.run_id != first.run_id
    assert w.output_auxiliary_path(req.output_path, '.official.log').parent == second.run_dir

def test_appended_recordings_share_history_only_until_output_is_replaced(tmp_path, monkeypatch):
    from robot_learning_workbench.data.native import NativeRun

    (tmp_path / 'project').mkdir()
    script = tmp_path / 'source.yaml'
    output = tmp_path / 'demo'
    recipe = dict(schema_version=1, stage='source', engine='mujoco', inputs={'scene': 'project'},
                  execution={'num_episodes': 1}, output={'directory': str(output)})
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
    def collect(request_id, resume=False):
        recipe['execution']['resume'] = resume
        script.write_text(yaml.safe_dump(recipe))
        h = w.start(w.start_request(script, request_id))
        w._status(h.run_dir, 'completed', 'terminal')
        return h.run_dir
    first = collect('first')
    with NativeRun(output, {'stage': 'source', 'engine': 'mujoco'}):
        pass
    middle = collect('middle', resume=True)
    last = collect('last', resume=True)
    assert all(w.output_matches_run(output, h) for h in (first, middle, last))
    output.rename(tmp_path / 'saved')
    new = collect('fresh')
    assert w.output_matches_run(output, new)
    assert not any(w.output_matches_run(output, h) for h in (first, middle, last))

def test_project_scene_input_allows_sibling_output(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'project.yaml').write_text('{}')
    path = tmp_path / 'source.yaml'
    path.write_text('''schema_version: 1
stage: source
engine: mujoco
inputs: {scene: project}
execution: {episodes: 1}
output: {directory: demo}
''')
    req = w.start_request(path, 'scene-sibling')
    calls = []
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kwargs: calls.append(args))
    handle = w.start(req)
    assert len(calls) == 1 and w.read_status(handle.run_dir).status == 'prepared'

@pytest.mark.parametrize('explicit_run_root', [False, True])
def test_merge_refuses_output_inside_any_input_dataset(tmp_path, monkeypatch, explicit_run_root):
    for name in ('source_a', 'source_b'):
        (tmp_path / name).mkdir()
    path = tmp_path / 'merge.yaml'
    path.write_text('''schema_version: 1
stage: merge
inputs: {datasets: [source_a, source_b]}
execution: {}
output: {directory: source_b/outputs/merged}
''')
    output = tmp_path / 'source_b/outputs/merged'
    req = w.start_request(path, 'merge-inside-input')
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('immutable input would be written'))
    with pytest.raises(w.RunError, match='immutable input boundary') as exc:
        w.start(req, run_root=tmp_path/'runs' if explicit_run_root else None)
    assert exc.value.code == 'OUTPUT_EXISTS'
    assert not output.parent.exists()

@pytest.mark.parametrize('active_writer', [False, True])
@pytest.mark.parametrize('has_marker', [False, True])
def test_resume_with_deleted_run_directory_checks_native_writer(tmp_path, monkeypatch, active_writer, has_marker):
    from robot_learning_workbench.data.native import NativeRun

    project = tmp_path / 'inputs/project'
    project.mkdir(parents=True)
    path = tmp_path / 'source.yaml'
    path.write_text('''schema_version: 1
stage: source
engine: mujoco
inputs: {scene: inputs/project}
execution: {resume: true, num_episodes: 1}
output: {directory: datasets/demo}
''')
    output = tmp_path / 'datasets/demo'
    calls = []
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kwargs: calls.append(args))
    with NativeRun(output, {'stage': 'source', 'engine': 'mujoco'}):
        req = w.start_request(path, 'resume-deleted-run')
        reservation = w.output_reservation_path(output)
        previous = {'run_dir': str(tmp_path / 'deleted-run')}
        if has_marker:
            w._exclusive(reservation, previous)
        if active_writer:
            with pytest.raises(w.RunError, match='writer is still active'):
                w.start(req)
            assert not calls and reservation.exists() == has_marker
            if has_marker:
                assert w._read(reservation) == previous
            return
    handle = w.start(req)
    assert len(calls) == 1 and w._read(reservation)['run_id'] == handle.run_id

def test_resume_does_not_replace_reservation_for_corrupt_existing_run(tmp_path, monkeypatch):
    from robot_learning_workbench.data.native import NativeRun

    (tmp_path / 'project').mkdir()
    path = tmp_path / 'source.yaml'
    path.write_text('''schema_version: 1
stage: source
engine: mujoco
inputs: {scene: project}
execution: {resume: true, num_episodes: 1}
output: {directory: datasets/demo}
''')
    output = tmp_path / 'datasets/demo'
    with NativeRun(output, {'stage': 'source', 'engine': 'mujoco'}):
        pass
    existing = tmp_path / 'opaque-run'
    existing.mkdir()
    (existing / 'run.json').write_text('{')
    reservation = w.output_reservation_path(output)
    previous = {'run_dir': str(existing)}
    w._exclusive(reservation, previous)
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('unverified claimant would be launched'))
    req = w.start_request(path, 'resume-corrupt-run')
    with pytest.raises(w.RunError) as exc:
        w.start(req)
    assert exc.value.code == 'RUN_STATE_UNKNOWN'
    assert w._read(reservation) == previous

@pytest.mark.skipif(sys.platform!='linux',reason='Linux MuJoCo GL backends')
@pytest.mark.parametrize(('env_num','configured','nvidia_ready','expected'),[
    (2,None,True,'egl'),
    (4,'glfw',True,'egl'),
    (2,'egl',True,'egl'),
    (4,None,False,'egl'),
    (2,None,None,'egl'),
    (2,'egl',False,'egl'),
    (2,'osmesa',True,'osmesa'),
    (1,'glfw',True,'glfw'),
])
def test_annotation_worker_launch_uses_a_thread_safe_renderer(tmp_path,monkeypatch,env_num,configured,nvidia_ready,expected):
    if configured is None:
        monkeypatch.delenv('MUJOCO_GL',raising=False)
    else:
        monkeypatch.setenv('MUJOCO_GL',configured)
    for name in ('PYOPENGL_PLATFORM','LIBGL_ALWAYS_SOFTWARE','__EGL_VENDOR_LIBRARY_FILENAMES',
                 '__EGL_VENDOR_LIBRARY_DIRS','MUJOCO_EGL_DEVICE_ID'):
        monkeypatch.delenv(name,raising=False)
    icd=tmp_path/'10_nvidia.json'
    if nvidia_ready is not None:
        icd.touch()
    monkeypatch.setattr(w,'_EGL_VENDOR_DIRS',(tmp_path,))
    probes=[]

    def probe(environment):
        probes.append(environment)
        return nvidia_ready

    monkeypatch.setattr(w,'_probe_nvidia_egl',probe)
    recipe=tmp_path/'annotation.yaml'
    recipe.write_text(f"""schema_version: 1
stage: annotation
engine: mujoco
inputs: {{dataset: source, scene: scene/scene.json}}
execution: {{mode: auto, env_num: {env_num}, headless: true}}
output: {{directory: output}}
functions:
  acceptance: {{function: pick_place.annotation, params: {{object: red_block, target: cup_1}}}}
""")
    modules=tmp_path/'task_modules.yaml'
    modules.write_text('modules: []\n')
    launches=[]

    class Process:
        pid=123456

    def launch(*args,**kwargs):
        launches.append(kwargs['env'])
        return Process()

    monkeypatch.setattr(w.subprocess,'Popen',launch)
    w.start(w.start_request(recipe, 'annotation', modules=modules))
    assert launches[0].get('MUJOCO_GL')==expected
    if env_num>1:
        assert launches[0]['PYOPENGL_PLATFORM']==expected
    if env_num>1 and expected=='egl':
        assert len(probes)==int(nvidia_ready is not None)
        if probes:
            assert probes[0]['__EGL_VENDOR_LIBRARY_FILENAMES']==str(icd)
            assert 'LIBGL_ALWAYS_SOFTWARE' not in probes[0]
        if nvidia_ready:
            assert launches[0]['__EGL_VENDOR_LIBRARY_FILENAMES']==str(icd)
            assert 'LIBGL_ALWAYS_SOFTWARE' not in launches[0]
        else:
            assert launches[0]['LIBGL_ALWAYS_SOFTWARE']=='1'
    else:
        assert probes==[]
    assert os.environ.get('MUJOCO_GL')==configured
    assert 'PYOPENGL_PLATFORM' not in os.environ

@pytest.mark.skipif(sys.platform!='linux',reason='Linux MuJoCo GL backends')
@pytest.mark.parametrize(('setting','value'),[
    ('LIBGL_ALWAYS_SOFTWARE','1'),
    ('__EGL_VENDOR_LIBRARY_FILENAMES','/custom/egl.json'),
    ('__EGL_VENDOR_LIBRARY_DIRS','/custom'),
    ('MUJOCO_EGL_DEVICE_ID','0'),
])
def test_parallel_egl_respects_explicit_renderer_selection(tmp_path,monkeypatch,setting,value):
    from types import SimpleNamespace
    monkeypatch.setenv('MUJOCO_GL','egl')
    for name in ('LIBGL_ALWAYS_SOFTWARE','__EGL_VENDOR_LIBRARY_FILENAMES',
                 '__EGL_VENDOR_LIBRARY_DIRS','MUJOCO_EGL_DEVICE_ID'):
        monkeypatch.delenv(name,raising=False)
    monkeypatch.setenv(setting,value)
    (tmp_path/'10_nvidia.json').touch()
    monkeypatch.setattr(w,'_EGL_VENDOR_DIRS',(tmp_path,))
    monkeypatch.setattr(w,'_probe_nvidia_egl',lambda _:pytest.fail('Explicit EGL selector was ignored'))
    spec=SimpleNamespace(engine='mujoco',stage='datagen',execution={'env_num':4})
    output=w._worker_environment(spec)
    assert output[setting]==value
    assert output['MUJOCO_GL']==output['PYOPENGL_PLATFORM']=='egl'

def test_nvidia_probe_timeout_is_unavailable(monkeypatch):
    def timeout(command,**kwargs):
        raise w.subprocess.TimeoutExpired(command,kwargs['timeout'])

    monkeypatch.setattr(w.subprocess,'run',timeout)
    assert not w._probe_nvidia_egl({})

def test_frame_progress_coalesces_per_env_and_keeps_command_context_current(tmp_path,monkeypatch):
    root=tmp_path/'run';root.mkdir()
    w._status(root,'running','running',request_id='frame')
    state=dict(seq=0,context={},seen_commands=set(),command_seq=0,preview=None,frame_progress={})
    now=0.
    monkeypatch.setattr(w.time,'monotonic',lambda:now)

    def progress(env,episode,tick):
        w._stage_event(root,state,{'kind':'status','payload':{
            'episode_id':episode,'env_index':env,'tick':tick,'progress':{'frames':tick}}})

    progress(0,'a',0)
    progress(1,'b',0)
    now=.01
    progress(0,'a',1)
    assert state['env_contexts'][0]['tick']==1
    assert [event['payload']['tick'] for event in w.read_events(root).items]==[0,0]

    command={'command_id':'mark-a','kind':'mark','episode_id':'a','env_index':0,
             'payload':{'event':'grasp','frame':1}}
    handle = w.RunHandle(root.name,'frame',root)
    assert w.send_command(handle,command).status=='queued'
    assert w._poll_commands(root,state,'annotation')==(command,)
    w._stage_event(root,state,{'kind':'command_ack','payload':{
        'command_id':'mark-a','status':'completed','applied_tick':1}})
    assert w.send_command(handle,command).applied_tick==1

    progress(1,'c',0)  # Episode changes publish immediately, even inside the interval.
    now=.26
    progress(0,'a',2)
    statuses=[event['payload'] for event in w.read_events(root).items if event['kind']=='status']
    assert [(event['episode_id'],event['tick']) for event in statuses]==[('a',0),('b',0),('c',0),('a',2)]

def test_actual_incomplete_training_dataset_is_failed_before_output(tmp_path):
    import time
    handle=w.start(request(tmp_path))
    for _ in range(200):
        status=w.read_status(handle.run_dir)
        if status.status in ('failed','completed','cancelled'):break
        time.sleep(.02)
    assert status.status=='failed' and status.error['code']=='DATA_PARTIAL'
    assert not (tmp_path/'output').exists()

def test_claim_without_spawn_ack_is_unknown_and_never_relaunched(tmp_path,monkeypatch):
    req=request(tmp_path);root=tmp_path/'runs';(root/'requests').mkdir(parents=True)
    run_id='a'*32;directory=root/run_id;directory.mkdir();w._status(directory,'prepared','preparing')
    claim=root/'requests'/(w._sha(req.request_id.encode())+'.json')
    w._atomic(claim,{'run_id':run_id,'run_dir':str(directory),'payload_sha256':w._sha(w._bytes(req))})
    calls=[];monkeypatch.setattr(w.subprocess,'Popen',lambda *a,**kw:calls.append(1))
    with pytest.raises(w.RunError) as ex:w.start(req,run_root=root)
    assert ex.value.code=='RUN_STATE_UNKNOWN' and not calls


# Shared application boundaries

def test_shared_preview_reads_new_frames_only_for_the_selected_env(monkeypatch, tmp_path):
    from robot_learning_workbench import run, run_view

    frames = {'side': ({'generation': 4, 'env_index': 1}, b'one'),
              'wrist': ({'generation': 2, 'env_index': 0}, b'other')}
    monkeypatch.setattr(run, 'read_preview_frame', lambda directory, camera: frames[camera])
    seen = {}
    assert list(run_view.fresh_preview_frames(tmp_path, frames, seen, env_index=1)) == [
        ('side', frames['side'][0], b'one')]
    assert seen == {'side': 4}
    assert list(run_view.fresh_preview_frames(tmp_path, frames, seen, env_index=1)) == []


# Step command conflicts

def _state():return {'steps':0,'paused':False,'cancelled':False,'marks':[]}

def _step(identifier,count=2):
    return {'command_id':identifier,'kind':'step','payload':{'count':count},'env_index':0,'episode_id':'episode-a'}

def _apply(rows,state,events):
    control_commands(rows,state,events,tick=7,episode_id='episode-a',env_index=0)

def _acks(events,identifier):
    return[event['payload']for event in events if event['kind']=='command_ack'and event['payload']['command_id']==identifier]


def test_expert_step_requires_current_paused_frame_and_single_mujoco_stage(tmp_path):
    from types import SimpleNamespace
    from robot_learning_workbench import ipc
    from robot_learning_workbench.attempt_progress import saved_attempt_progress

    command = dict(_step('manual', 1), payload={'count':1, 'target_rad':[0.1]*6, 'tick':7})
    assert _command(command) == command
    for defect in (dict(tick=-1), dict(count=2), dict(target_rad=[0.]*5),
                   dict(target_rad=[True]*6), dict(target_rad=[float('nan')]*6),
                   dict(target_rad=[10**400]*6)):
        with pytest.raises(ipc.RunError):
            _command(dict(command, payload={**command['payload'], **defect}))
    with pytest.raises(ipc.RunError):
        _command({k:v for k,v in command.items() if k != 'episode_id'})
    for enabled in (False, True):
        root = tmp_path/f'run-{enabled}'
        root.mkdir()
        w._status(root, 'running', 'running', request_id='one')
        state = dict(seq=0, context={}, seen_commands=set(), command_seq=0, preview=None, frame_progress={})
        plan = SimpleNamespace(stage='simulation_evaluation', engine='mujoco',
                               effective_settings={'execution': {'expert_round':1} if enabled else {}})
        initial = saved_attempt_progress([], {'stage':'simulation_evaluation', 'episodes':1})
        ipc._stage_event(root,state,dict(kind='status',payload=dict(progress=initial)))
        for tick in (6, 7):
            ipc._stage_event(root, state, dict(kind='status', payload=dict(
                episode_id='episode-a', env_index=0, tick=tick, progress={'expert_paused':True})))
        assert w.read_events(root).items[-1]['payload']['tick'] == 7
        assert w.read_events(root).items[-1]['payload']['progress']['per_env'][0]['state'] == 'paused'
        ipc._stage_event(root, state, dict(kind='status', payload=dict(
            episode_id='episode-a', env_index=0, tick=7, progress={'expert_paused':False})))
        assert w.read_events(root).items[-1]['payload']['progress']['expert_paused'] is False
        assert w.read_events(root).items[-1]['payload']['progress']['per_env'][0]['state'] == 'running'
        ipc._stage_event(root, state, dict(kind='status', payload=dict(
            episode_id='episode-a', env_index=0, tick=7, progress={'expert_paused':True})))
        handle = w.RunHandle(root.name,'one',root)
        assert ipc.send_command(handle,command).status=='queued'
        assert ipc._poll_commands(root,state,plan.stage,plan=plan) == ((command,) if enabled else ())
        if not enabled:
            assert ipc.send_command(handle, command).status == 'rejected'
    for paused, tick in ((False, 7), (True, 6)):
        controls = dict(_state(), paused=paused, expert_round=1)
        events = []
        _apply([dict(command, payload={**command['payload'], 'tick':tick})], controls, events.append)
        assert _acks(events,'manual')[0]['status'] == 'rejected' and not controls['steps']
    controls = dict(_state(), paused=False, expert_round=1)
    events = []
    _apply([dict(kind='pause', command_id='freeze'), command], controls, events.append)
    assert _acks(events,'manual')[0]['status'] == 'rejected' and not controls['steps']

@pytest.mark.parametrize('same_poll',[True,False])
def test_second_distinct_step_is_rejected_without_losing_first_or_failing_worker(same_poll):
    state=_state();events=[];first=_step('first');second=_step('second',1)
    if same_poll:_apply([first,second],state,events.append)
    else:
        _apply([first],state,events.append);_apply([second],state,events.append)
    assert state['steps']==2 and state['step_command']=='first'and state['paused']
    assert not _acks(events,'first')
    rejection=_acks(events,'second')
    assert len(rejection)==1 and rejection[0]['status']=='rejected'and rejection[0].get('reason')
    step_completed(state,events.append,8)
    assert state['steps']==1 and not _acks(events,'first')
    step_completed(state,events.append,9)
    assert _acks(events,'first')==[{'command_id':'first','status':'completed','applied_tick':9}]
    assert state['steps']==0 and 'step_command'not in state

def test_same_pending_step_replay_does_not_send_premature_terminal_ack():
    state=_state();events=[];row=_step('same')
    _apply([row],state,events.append);_apply([dict(row)],state,events.append)
    assert state['steps']==2 and state['step_command']=='same'
    assert not _acks(events,'same')
    step_completed(state,events.append,8);step_completed(state,events.append,9)
    assert _acks(events,'same')==[{'command_id':'same','status':'completed','applied_tick':9}]

@pytest.mark.parametrize('cancel_first',[False,True])
def test_busy_step_plus_cancel_never_raises_and_cancel_wins(cancel_first):
    state=_state();events=[];_apply([_step('first')],state,events.append)
    cancel={'command_id':'cancel','kind':'cancel','payload':{'reason':'stop'}}
    rows=[cancel,_step('second',1)]if cancel_first else[_step('second',1),cancel]
    _apply(rows,state,events.append)
    assert state['cancelled']is True
    assert not _acks(events,'first'),'Cancellation must not invent completed physics steps'
    assert _acks(events,'cancel')[0]['status']=='completed'

def test_channel_ack_dedup_cannot_hide_original_step_completion():
    queue=[_step('first'),_step('first'),_step('second',1)];events=[]
    def commands():
        rows=queue.copy();queue.clear();return rows
    polls,send=command_channels(commands,events.append,1)
    state=_state();_apply(polls[0](),state,send)
    assert not _acks(events,'first')
    assert len(_acks(events,'second'))==1 and _acks(events,'second')[0]['status']=='rejected'
    step_completed(state,send,8);step_completed(state,send,9)
    assert _acks(events,'first')==[{'command_id':'first','status':'completed','applied_tick':9}]
    assert polls[0]()==[]

def test_vector_step_remains_rejected_without_per_env_physics_permission():
    queue=[_step('vector-step',1)];events=[]
    def commands():
        rows=queue.copy();queue.clear();return rows
    polls,send=command_channels(commands,events.append,2,vector=True)
    assert polls[0]()==[]and polls[1]()==[]
    assert len(_acks(events,'vector-step'))==1
    assert _acks(events,'vector-step')[0]['status']=='rejected'

def test_real_r03_claims_distinct_steps_once_and_records_conflict_as_rejected(tmp_path,monkeypatch):
    from robot_learning_workbench import run as worker
    handle,_=claim_without_spawn(tmp_path,monkeypatch)
    state={'seq':0,'context':{'episode_id':'episode-a','env_index':0},'seen_commands':set(),'command_seq':0}
    first=_step('first');second=_step('second',1)
    worker.send_command(handle,first);worker.send_command(handle,first);worker.send_command(handle,second)
    pending=worker._poll_commands(handle.run_dir,state,'annotation')
    assert[command['command_id']for command in pending]==['first','second']
    assert worker._poll_commands(handle.run_dir,state,'annotation')==()
    events=[]
    def send(event):
        events.append(event);worker._stage_event(handle.run_dir,state,event)
    control=_state();_apply(pending,control,send)
    assert worker.send_command(handle,first).status=='accepted'
    assert worker.send_command(handle,second).status=='rejected'
    step_completed(control,send,8);step_completed(control,send,9)
    assert worker.send_command(handle,first).status=='completed'
    assert worker.send_command(handle,first).applied_tick==9
    assert len(_acks(events,'first'))==1 and len(_acks(events,'second'))==1

def test_annotation_step_flushes_only_its_next_frame_before_the_throttle_deadline(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench import run as worker

    handle, _ = claim_without_spawn(tmp_path, monkeypatch)
    state = {'seq': 0, 'context': {}, 'seen_commands': set(), 'command_seq': 0, 'frame_progress': {}, 'stage': 'annotation'}
    from robot_learning_workbench import ipc
    monkeypatch.setattr(ipc, 'time', SimpleNamespace(monotonic=lambda: 8.))

    def send(event):
        worker._stage_event(handle.run_dir, state, event)

    def frame(env, tick, episode='episode-a'):
        send({'kind': 'status', 'payload': {'episode_id': episode, 'env_index': env,
                                           'tick': tick, 'progress': {'frames': tick}}})

    frame(0, 3)
    frame(1, 9, 'episode-b')
    controls = _state()
    step = _step('step', 1)
    worker.send_command(handle, step)
    control_commands(worker._poll_commands(handle.run_dir, state, 'annotation'), controls, send,
                     tick=4, episode_id='episode-a', env_index=0)
    frame(0, 4)
    step_completed(controls, send, 4)
    assert worker.send_command(handle, step).applied_tick == 4
    frame(1, 10, 'episode-b')
    frame(0, 5)
    frame(0, 5)
    rows = worker.read_events(handle.run_dir).items
    assert [(row['payload']['env_index'], row['payload']['tick']) for row in rows if row['kind'] == 'status'] == [
        (0, 3), (1, 9), (0, 5)]


# Worker exit integration

def test_exit_observation_survives_the_short_lived_start_backend(tmp_path):
    req = worker_exit_integration_request(tmp_path)
    intent = tmp_path / 'intent.json'
    intent.write_text(json.dumps(run._plain(req)))
    # Hold the launched process until the start backend has actually exited.
    starter = '''import json,sys
from pathlib import Path
from robot_learning_workbench import run
data=json.loads(Path(sys.argv[1]).read_text())
for key in ('recipe_path','output_path'):data[key]=Path(data[key])
popen=run.subprocess.Popen
delay="import os,sys,time; from pathlib import Path; gate=Path(sys.argv[1]); deadline=time.monotonic()+15\\nwhile not gate.exists() and time.monotonic()<deadline:time.sleep(.01)\\nif not gate.exists():raise SystemExit(99)\\nos.execv(sys.executable,[sys.executable,*sys.argv[2:]])"
def launch(argv,**kw):return popen([argv[0],'-B','-c',delay.replace('\\\\n','\\n'),str(Path(sys.argv[1]).parent/'release'),*argv[1:]],**kw)
run.subprocess.Popen=launch
print(json.dumps(run._plain(run.start(run.StartRequest(**data)))),flush=True)
'''
    result = subprocess.run([sys.executable, '-B', '-c', starter, str(intent)],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    handle = json.loads(result.stdout)
    folder = Path(handle['run_dir'])
    assert run.read_status(folder).status == 'prepared'
    # The starter exited before the monitor had even imported the CLI. The
    # inherited lease alone must still exclude a second writer at that path.
    try:
        with pytest.raises(run.RunError, match='사용 중인 워커'):
            run.start(replace(req, request_id='competing-starter'))
    finally:
        (tmp_path / 'release').touch()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = run.read_status(folder)
        if getattr(state, 'exit_code', None) is not None:
            break
        time.sleep(.02)
    assert state.status == 'failed' and state.error['code'] == 'DATA_PARTIAL'
    assert state.exit_code == 1
    assert state.process_error is not None
    report = json.loads((folder / 'process_exit.json').read_text())
    assert not Path(f"/proc/{report['pid']}").exists()  # wait() reaped the execution child.
    run.check_new_output(req.output_path)

def test_ui_outcome_preserves_unknown_exit_for_legacy_and_published_task_success():
    from robot_learning_workbench.ui.operations import run_outcome
    old = run_outcome({'status': 'completed', 'attempt_summary': {'latest': {'success': True}}})
    assert old['worker_finished'] and old['task_success'] is True
    assert old['exit_code'] is None and not old['process_finished']


# Worker exit status

def terminal_record(folder, status, *, error=None):
    folder.mkdir()
    record = dict(run_id='exit-test', status=status, phase='terminal', progress={'tick': 3},
                  last_event_seq=2, error=error, output_refs=['published'])
    run._atomic(folder / 'run.json', record)
    return record

@pytest.mark.parametrize(('task_status', 'code'), [
    ('completed', 0), ('completed', 7), ('failed', 3),
    ('cancelled', 0), ('cancelled', 9),
])
def test_observed_exit_is_independent_of_published_task_result(tmp_path, task_status, code):
    folder = tmp_path / 'worker'
    error = {'code': 'TASK_FAILED', 'message': 'task failure', 'issues': [], 'effect': 'unknown'} if task_status == 'failed' else None
    record = terminal_record(folder, task_status, error=error)
    original = (folder / 'run.json').read_bytes()
    with subprocess.Popen([sys.executable, '-B', '-c', f'raise SystemExit({code})']) as child:
        run._monitor(child, folder)
    status = run.read_status(folder)
    assert child.returncode == code
    assert status.status == task_status and status.error == error
    assert status.progress == record['progress'] and status.last_event_seq == 2
    assert status.exit_code == code
    assert (status.process_error is None) == (code == 0)
    if code:
        assert str(code) in status.process_error['message']
    assert json.loads((folder / 'process_exit.json').read_text())['exit_code'] == code
    assert (folder / 'run.json').read_bytes() == original
    assert not (folder / 'result.json').exists()

def test_terminal_status_before_process_exit_does_not_invent_zero(tmp_path):
    folder = tmp_path / 'worker'
    terminal_record(folder, 'completed')
    with subprocess.Popen([sys.executable, '-B', '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE) as child:
        try:
            status = run.read_status(folder)
            assert child.poll() is None
            assert status.status == 'completed' and status.exit_code is None
            assert status.process_error is None
            assert asdict(status)['exit_code'] is None
            assert not (folder / 'process_exit.json').exists()
        finally:
            child.stdin.close()
            child.wait(timeout=10)
        run._monitor(child, folder)
    assert run.read_status(folder).exit_code == 0

@pytest.mark.parametrize('task_status', ['completed', 'failed', 'cancelled'])
def test_legacy_terminal_records_remain_readable_with_unknown_exit(tmp_path, task_status):
    folder = tmp_path / 'legacy'
    error = {'code': 'OLD_FAILURE', 'message': 'old task error'} if task_status == 'failed' else None
    terminal_record(folder, task_status, error=error)
    before = (folder / 'run.json').read_bytes()
    status = run.read_status(folder)
    assert status.status == task_status and status.error == error
    assert status.exit_code is None and status.process_error is None
    assert (folder / 'run.json').read_bytes() == before
    assert not (folder / 'process_exit.json').exists()

@pytest.mark.parametrize('code', [0, 7])
def test_exit_without_terminal_task_record_keeps_existing_failure_contract(tmp_path, code):
    folder = tmp_path / 'unfinished'
    folder.mkdir()
    run._status(folder, 'running', 'running')
    with subprocess.Popen([sys.executable, '-B', '-c', f'raise SystemExit({code})']) as child:
        run._monitor(child, folder)
    status = run.read_status(folder)
    assert status.status == 'failed' and status.phase == 'terminal'
    assert status.error['code'] == 'WORKER_EXITED'
    assert status.exit_code == code

def test_launcher_exit_before_worker_handoff_is_observed(tmp_path):
    folder = tmp_path / 'unlaunched-worker'
    folder.mkdir()
    run._status(folder, 'prepared', 'preparing')
    with subprocess.Popen([sys.executable, '-B', '-c', 'raise SystemExit(7)']) as launcher:
        run._monitor(launcher, folder, execution_child=False)
    state = run.read_status(folder)
    assert state.status == 'failed' and state.exit_code == 7
    assert state.error['code'] == 'WORKER_EXITED'
    assert json.loads((folder / 'process_exit.json').read_text())['pid'] == launcher.pid

def test_launcher_exit_cannot_replace_execution_exit_after_handoff(tmp_path):
    folder = tmp_path / 'pending-execution-worker'
    folder.mkdir()
    run._status(folder, 'prepared', 'preparing')
    with subprocess.Popen([sys.executable, '-B', '-c', 'raise SystemExit(7)']) as launcher:
        run._exclusive(folder / 'execution.launch', {'pid': launcher.pid})
        run._monitor(launcher, folder, execution_child=False)
    assert run.read_status(folder).exit_code is None
    assert not (folder / 'process_exit.json').exists()

def test_signal_termination_preserves_the_actual_negative_exit_code(tmp_path):
    folder = tmp_path / 'worker'
    terminal_record(folder, 'completed')
    with subprocess.Popen([sys.executable, '-B', '-c',
                           'import os,signal; os.kill(os.getpid(),signal.SIGTERM)']) as child:
        run._monitor(child, folder)
    status = run.read_status(folder)
    assert child.returncode == -signal.SIGTERM
    assert status.status == 'completed' and status.exit_code == -signal.SIGTERM
    assert status.process_error is not None

def test_nonzero_shutdown_does_not_invalidate_an_atomically_published_native_dataset(tmp_path):
    from robot_learning_workbench.data import native
    from checkpoint_fixture import episode, execution

    writer = native.NativeRun(tmp_path / 'published', execution())
    segment = writer.segment('saved')
    segment.write_episode(episode(), episode_id='recorded')
    segment.commit()
    writer.close()
    catalog = native.load_catalog(writer.root)
    identity = catalog.identity
    actions = native.read_array(catalog.episodes[0], 'actions').copy()
    files = {str(path.relative_to(writer.root)): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in writer.root.rglob('*') if path.is_file()}
    folder = tmp_path / 'worker'
    terminal_record(folder, 'completed')
    with subprocess.Popen([sys.executable, '-B', '-c', 'raise SystemExit(7)']) as child:
        run._monitor(child, folder)
    status = run.read_status(folder)
    assert status.status == 'completed' and status.exit_code == 7
    current = native.load_catalog(writer.root, expected=identity)
    assert current.identity == identity and len(current.episodes) == 1
    assert native.read_array(current.episodes[0], 'actions').tobytes() == actions.tobytes()
    assert {str(path.relative_to(writer.root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in writer.root.rglob('*') if path.is_file()} == files

@pytest.mark.parametrize('raw', ['{', '{"exit_code":null}', '{"exit_code":true}'])
def test_invalid_exit_metadata_cannot_turn_a_published_result_into_successful_shutdown(tmp_path, raw):
    folder = tmp_path / 'worker'
    terminal_record(folder, 'completed')
    (folder / 'process_exit.json').write_text(raw)
    before = (folder / 'run.json').read_bytes()
    state = run.read_status(folder)
    assert state.status == 'completed' and state.error is None
    assert state.exit_code is None and state.process_error['code'] == 'WORKER_EXIT_UNKNOWN'
    assert (folder / 'run.json').read_bytes() == before


# Worker protocol

def claim_without_spawn(tmp_path,monkeypatch):
    class Process:pid=os.getpid()
    with monkeypatch.context() as patch:
        patch.setattr(w.subprocess,'Popen',lambda *a,**kw:Process())
        handle=w.start(worker_exit_integration_request(tmp_path))
    return handle,w.load_worker_request(handle.run_dir)

def test_execute_fixture_and_second_worker_claim_is_rejected(tmp_path,monkeypatch):
    handle,req=claim_without_spawn(tmp_path,monkeypatch);calls=[]
    def runner(plan,*,events,commands):
        calls.append(plan.stage);events({'kind':'log','payload':{'level':'info','message':'fixture log'}})
        return w.StageResult('completed')
    result=w.execute(req,_runner=runner)
    assert result.status=='completed' and len(calls)==1
    assert w.read_status(handle.run_dir).status=='completed'
    record = w._read(handle.run_dir/'run.json')
    assert record['fixture_runner'] is True
    assert (record['run_id'], record['status'], record['output_refs'], record['error']) == (
        result.run_id, result.status, list(result.output_refs), result.error)
    assert not any((handle.run_dir / name).exists() for name in ('result.json','recipe.yaml','task_modules.yaml'))
    assert w.load_worker_request(handle.run_dir).request.recipe == req.request.recipe
    with pytest.raises(w.RunError):w.execute(req,_runner=runner)
    events=w.read_events(handle.run_dir,after_seq=0,limit=2)
    assert len(events.items)==2 and events.next_seq==2
    assert w.read_events(handle.run_dir,after_seq=2).items[-1]['payload']['status']=='completed'

def test_saved_yaml_edit_affects_only_the_next_start(tmp_path, monkeypatch):
    handle, req = claim_without_spawn(tmp_path, monkeypatch)
    path = req.request.recipe_path
    path.write_text('changed')
    with pytest.raises(ValueError):
        w.start_request(path, 'invalid')
    path.write_text(yaml.safe_dump(dict(req.request.recipe, output={'directory':'updated'})))
    assert w.start_request(path, 'new').output_path == tmp_path/'updated'
    calls = []
    def runner(plan, **kwargs):
        calls.append(plan.output_path)
        return w.StageResult('completed')
    assert w.execute(req, _runner=runner).status == 'completed'
    assert calls == [req.request.output_path]


def test_command_dedup_unsupported_and_cooperative_cancel(tmp_path,monkeypatch):
    handle,req=claim_without_spawn(tmp_path,monkeypatch);applied=[]
    assert not (handle.run_dir/'acks').exists()
    bad={'command_id':'step1','kind':'step','payload':{'count':1}}
    assert w.send_command(handle,bad).status=='queued'
    cancel={'command_id':'cancel1','kind':'cancel','payload':{'reason':'test'}}
    w.send_command(handle,cancel)
    assert w.send_command(handle,cancel).command_id=='cancel1'
    with pytest.raises(w.RunError):w.send_command(handle,{**cancel,'payload':{'reason':'different'}})
    def runner(plan,*,events,commands):
        rows=commands();applied.extend(c['command_id'] for c in rows)
        assert commands()==()
        events({'kind':'command_ack','payload':{'command_id':'cancel1','status':'completed'}})
        return w.StageResult('cancelled')
    assert w.execute(req,_runner=runner).status=='cancelled'
    assert applied==['cancel1']
    assert w.send_command(handle,bad).status=='rejected'
    assert w.send_command(handle,cancel).status=='completed'
    assert not (handle.run_dir/'control.lock').exists()

@pytest.mark.parametrize('mode', ['execute', 'observe_only'])
def test_policy_approval_command_is_only_dispatched_for_live_execution(tmp_path, monkeypatch, mode):
    from types import SimpleNamespace

    handle, _ = claim_without_spawn(tmp_path, monkeypatch)
    command = {'command_id': 'safety-confirmation', 'kind': 'policy_approve',
               'payload': {'workspace_clear': True, 'emergency_stop_ready': True}}
    with pytest.raises(w.RunError, match='confirmations'):
        w.send_command(handle, {**command, 'payload': {'workspace_clear': True}})
    assert w.send_command(handle, command).status == 'queued'
    plan = SimpleNamespace(stage='real_evaluation', input_documents={},
                           effective_settings={'execution': {'mode': mode, 'enable_motion': mode == 'execute'}})
    state = {'command_seq': 0, 'seen_commands': set(), 'context': {}, 'seq': 0}
    rows = w._poll_commands(handle.run_dir, state, plan.stage, plan=plan)
    assert rows == ((command,) if mode == 'execute' else ())
    assert w.send_command(handle, command).status == ('accepted' if mode == 'execute' else 'rejected')

def test_recipe_edit_after_one_read_does_not_override_current_plan(tmp_path,monkeypatch):
    handle,req=claim_without_spawn(tmp_path,monkeypatch)
    def runner(plan,*,events,commands):
        req.request.recipe_path.write_text('new edit for next run')
        assert plan.stage == req.request.expected_stage == 'train' and plan.output_path == req.request.output_path
        return w.StageResult('completed')
    assert w.execute(req,_runner=runner).status=='completed'

def test_preview_is_bounded_snapshot_and_stdout_not_control(tmp_path,monkeypatch):
    handle,req=claim_without_spawn(tmp_path,monkeypatch)
    def runner(plan,*,events,commands):
        for i in range(200):events({'kind':'preview','payload':{'camera':'side','slot':0,'generation':i,'frame_index':i,'time_s':i/30}})
        events({'kind':'status','payload':{'progress':{'frames':200}}})
        return w.StageResult('completed')
    w.execute(req,_runner=runner)
    assert w.read_preview(handle.run_dir)['payload']['generation']==199
    assert len(w.read_events(handle.run_dir,after_seq=0,limit=1000).items)<10

def wait_for(fn,timeout=8):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        value=fn()
        if value:return value
        time.sleep(.01)
    pytest.fail('worker did not reach expected state')

def test_real_process_commands_ack_targets_stdout_and_cancel(tmp_path,scene,monkeypatch):
    dataset(tmp_path,scene);doc=annotation_doc(tmp_path)
    modules=Path(__file__).resolve().parents[1]/'task_modules.yaml'
    script=tmp_path/'fixture_worker.py';script.write_text('''import json,sys,time
from pathlib import Path
from robot_learning_workbench.run import execute,load_worker_request,StageResult
request=load_worker_request(Path(sys.argv[1]))
def runner(plan,*,events,commands):
 print('{"kind":"status","payload":{"status":"completed"}}',flush=True)
 plan.output_path.mkdir();applied=[]
 events({'kind':'status','payload':{'progress':{'fixture_ready':True},'episode_id':'episode_a','env_index':0,'tick':7}})
 end=time.monotonic()+6
 while time.monotonic()<end:
  for command in commands():
   applied.append(command['command_id'])
   events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':'completed','applied_tick':7+len(applied)}})
   if command['kind']=='cancel':
    path=plan.output_path/'fixture-applied.json';path.write_text(json.dumps(applied))
    return StageResult('cancelled',(str(path),))
  time.sleep(.005)
 raise RuntimeError('fixture timeout')
result=execute(request,_runner=runner, _lease_fd=int(sys.argv[2]))
raise SystemExit(0 if result.status=='cancelled' else 1)
''')
    popen=w.subprocess.Popen
    def launch(argv,**kw):
        return popen([argv[0],'-B',str(script),argv[-1],str(kw['pass_fds'][0])],**kw)
    with monkeypatch.context() as patch:
        patch.setattr(w.subprocess,'Popen',launch)
        handle=w.start(w.start_request(doc.path, 'real-ipc', modules=modules))
    wait_for(lambda:w.read_status(handle.run_dir).progress.get('fixture_ready'))
    stale={'command_id':'old','kind':'mark','episode_id':'old_episode','env_index':0,'payload':{'event':'grasp','frame':203}}
    w.send_command(handle,stale)
    step={'command_id':'step','kind':'step','episode_id':'episode_a','env_index':0,'payload':{'count':1}}
    w.send_command(handle,step);w.send_command(handle,step)
    wait_for(lambda:w.send_command(handle,step).status=='completed')
    mark={'command_id':'mark','kind':'mark','episode_id':'episode_a','env_index':0,'payload':{'event':'grasp','frame':203}}
    w.send_command(handle,mark);wait_for(lambda:w.send_command(handle,mark).status=='completed')
    w.send_command(handle,{'command_id':'stop','kind':'cancel','payload':{'reason':'done'}})
    wait_for(lambda:w.read_status(handle.run_dir).status=='cancelled')
    assert json.loads((tmp_path/'annotation/fixture-applied.json').read_text())==['step','mark','stop']
    assert w.send_command(handle,stale).status=='rejected'
    assert w.send_command(handle,step).applied_tick==8
    assert '"status":"completed"' in (handle.run_dir/'stdout.log').read_text()
    events=w.read_events(handle.run_dir,after_seq=0,limit=1000)
    assert not any(e['kind']=='status' and e['payload'].get('status')=='completed' for e in events.items)

def test_invalid_handle_cannot_inject_other_run_command(tmp_path,monkeypatch):
    handle,req=claim_without_spawn(tmp_path,monkeypatch)
    with pytest.raises(w.RunError):w.send_command(replace(handle,run_id='other'),{'command_id':'bad','kind':'cancel','payload':{}})
    assert not (handle.run_dir/'control.sqlite3').exists()

@pytest.mark.parametrize('event',[
 {'kind':'log','payload':{'level':'info','message':42}},
 {'kind':'status','payload':{'progress':[1,2]}},
 {'kind':'status','payload':{'status':'completed'}},
 {'kind':'preview','payload':{'camera':False,'slot':0,'generation':1,'frame_index':1,'time_s':0.}},
])
def test_invalid_producer_messages_fail_explicitly(tmp_path,monkeypatch,event):
    handle,req=claim_without_spawn(tmp_path,monkeypatch)
    def runner(plan,*,events,commands):events(event);return w.StageResult('completed')
    result=w.execute(req,_runner=runner)
    assert result.status=='failed' and result.error['code']=='PROTOCOL_INVALID'

def test_actual_worker_kill_preserves_episode_and_unresolved_ack(tmp_path,monkeypatch):
    req=worker_exit_integration_request(tmp_path,'kill-probe');script=tmp_path/'kill_fixture.py'
    script.write_text('''import sys,time
from pathlib import Path
import numpy as np
from robot_learning_workbench.run import execute,load_worker_request
from robot_learning_workbench.data.native import NativeRun,load_catalog
from isaaclab.utils.datasets import EpisodeData
import torch
request=load_worker_request(Path(sys.argv[1]))
def runner(plan,*,events,commands):
 with NativeRun(plan.output_path,{'stage':'source'}) as owner:
  segment=owner.segment('saved')
  ep=EpisodeData();ep.data={'actions':torch.zeros((1,7)),'obs':{'q':torch.zeros((1,6))}}
  segment.write_episode(ep,episode_id='saved');segment.commit()
 dataset=load_catalog(plan.output_path)
 events({'kind':'episode_committed','payload':{'dataset_path':str(dataset.root),'dataset_identity':{'dataset_id':dataset.identity.dataset_id},'episode_id':'saved'}})
 events({'kind':'status','payload':{'progress':{'fixture_ready':True}}})
 while True:
  if commands():
   events({'kind':'status','payload':{'progress':{'accepted_no_ack':True}}})
   time.sleep(10)
  time.sleep(.005)
execute(request,_runner=runner, _lease_fd=int(sys.argv[2]))
''')
    original=w.subprocess.Popen;children=[]
    def launch(argv,**kw):
        process=original([argv[0],'-B',str(script),argv[-1],str(kw['pass_fds'][0])],**kw);children.append(process);return process
    with monkeypatch.context() as patch:
        patch.setattr(w.subprocess,'Popen',launch);handle=w.start(req)
    wait_for(lambda:w.read_status(handle.run_dir).progress.get('fixture_ready'))
    command={'command_id':'pending-cancel','kind':'cancel','payload':{}}
    w.send_command(handle,command);wait_for(lambda:w.read_status(handle.run_dir).progress.get('accepted_no_ack'))
    import os,signal
    identity=w._read(handle.run_dir/'run.json')['worker_identity'];assert identity['pid']==children[0].pid
    os.kill(children[0].pid,signal.SIGKILL)
    wait_for(lambda:w.read_status(handle.run_dir).status=='failed')
    assert w.read_status(handle.run_dir).error['code']=='WORKER_EXITED'
    assert w.send_command(handle,command).status=='accepted'  # not completed, never replayed
    assert w.start(req).run_id==handle.run_id and len(children)==1
    from robot_learning_workbench.data.native import load_catalog
    assert load_catalog(tmp_path/'output').episodes[0].num_frames==1

def test_worker_never_reads_a_command_before_sender_finishes(tmp_path,monkeypatch):
    from robot_learning_workbench import ipc
    handle,req=claim_without_spawn(tmp_path,monkeypatch);started=threading.Event();finish=threading.Event();result=[];errors=[]
    encode = ipc._bytes
    def slow(value):
        if isinstance(value,dict) and value.get('kind')=='command':
            started.set();assert finish.wait(2)
        return encode(value)
    def send():
        try:w.send_command(handle,{'command_id':'one','kind':'cancel','payload':{}})
        except Exception as ex:errors.append(ex)
    def poll():
        try:result.extend(w._poll_commands(handle.run_dir,{'seq':0,'context':{},'seen_commands':set(),'command_seq':0},'train'))
        except Exception as ex:errors.append(ex)
    monkeypatch.setattr(ipc,'_bytes',slow);sender=threading.Thread(target=send);sender.start();assert started.wait(2)
    reader=threading.Thread(target=poll);reader.start();time.sleep(.02);assert not result and not errors
    finish.set();sender.join(2);reader.join(2)
    assert not errors and [row['command_id'] for row in result]==['one']

def test_worker_request_transport_rejects_changed_settings(tmp_path, monkeypatch):
    handle, req = claim_without_spawn(tmp_path, monkeypatch)
    changed = replace(req, request=replace(req.request, recipe=dict(req.request.recipe, inputs={})))
    w._atomic(handle.run_dir/'worker_request.json', w._plain(changed))
    with pytest.raises(w.RunError) as exc:
        w.execute(changed, _runner=lambda *a, **kw:pytest.fail('tampered request executed'))
    assert exc.value.code == 'INPUT_CHANGED'


def test_commands_and_retries_share_one_durable_file(tmp_path, monkeypatch):
    from robot_learning_workbench import ipc
    handle, _ = claim_without_spawn(tmp_path, monkeypatch)
    root = handle.run_dir
    initial = set(root.iterdir())
    assert ipc.command_rows(root) == []
    with pytest.raises(RuntimeError):
        with ipc._command_store(root, create=True):
            raise RuntimeError('interrupted first write')
    assert ipc.command_rows(root) == []
    for i in range(50):
        command = {'command_id': f'retry_{i}', 'kind': 'cancel', 'payload': {}}
        assert w.send_command(handle, command) == w.send_command(handle, command)
    assert [row['seq'] for row in ipc.command_rows(root)] == list(range(1, 51))
    assert set(root.iterdir()) - initial == {root/'control.sqlite3'}


@pytest.mark.parametrize('damage', ['missing', 'replacement', 'rollback', 'foreign', 'truncated'])
def test_command_journal_loss_never_queues_or_replays_cancel(tmp_path, monkeypatch, damage):
    from robot_learning_workbench import ipc
    handle, _ = claim_without_spawn(tmp_path, monkeypatch)
    journal = handle.run_dir / 'control.sqlite3'
    cancel = dict(kind='cancel', command_id='stop')
    assert w.send_command(handle, cancel).status == 'queued'
    queued = journal.read_bytes()
    state = dict(seq=0, context={}, seen_commands=set(), command_seq=0)
    assert w._poll_commands(handle.run_dir, state, 'train') == (cancel,)
    w._stage_event(handle.run_dir, state, {'kind': 'command_ack', 'payload': dict(command_id='stop', status='completed')})
    assert w.send_command(handle, cancel).status == 'completed'
    if damage == 'replacement':
        journal.rename(tmp_path / 'copy')
        journal.write_bytes((tmp_path / 'copy').read_bytes())
    elif damage == 'missing':
        journal.unlink()
    elif damage == 'foreign':
        other = tmp_path / 'other'
        other.mkdir()
        second, _ = claim_without_spawn(other, monkeypatch)
        w.send_command(second, cancel)
        journal.write_bytes((second.run_dir / journal.name).read_bytes())
    else:
        journal.write_bytes(queued if damage == 'rollback' else b'')
    before = journal.read_bytes() if journal.exists() else None
    for command_id in ('stop', 'another'):
        with pytest.raises(ipc.RunError, match='control.sqlite3'):
            w.send_command(handle, dict(cancel, command_id=command_id))
    with pytest.raises(ipc.RunError, match='control.sqlite3'):
        w._poll_commands(handle.run_dir, state, 'train')
    assert (journal.read_bytes() if journal.exists() else None) == before


def test_interrupted_command_binding_cannot_be_adopted(tmp_path, monkeypatch):
    from robot_learning_workbench import ipc
    handle, _ = claim_without_spawn(tmp_path, monkeypatch)
    command = dict(kind='cancel', command_id='stop')

    def interrupted(path, value):
        assert path == handle.run_dir / 'run.json' and value.get('command_store')
        raise OSError('interrupted ownership write')

    with monkeypatch.context() as patch:
        patch.setattr(ipc, '_atomic', interrupted)
        with pytest.raises(OSError, match='interrupted ownership'):
            w.send_command(handle, command)
    with pytest.raises(ipc.RunError, match='control.sqlite3'):
        ipc.command_rows(handle.run_dir)
    with pytest.raises(ipc.RunError, match='control.sqlite3'):
        w.send_command(handle, command)


def test_mock_worker_stops_when_command_store_disappears(tmp_path, monkeypatch):
    handle, req = claim_without_spawn(tmp_path, monkeypatch)

    def runner(plan, *, events, commands):
        w.send_command(handle, dict(kind='cancel', command_id='stop'))
        (handle.run_dir / 'control.sqlite3').unlink()
        commands()
        pytest.fail('Worker ignored a missing command store')

    result = w.execute(req, _runner=runner)
    status = w.read_status(handle.run_dir)
    assert result.status == status.status == 'failed'
    assert status.error['code'] == 'RUN_STATE_UNKNOWN' and status.error['effect'] == 'unknown'


def test_control_payload_bounds_and_duplicate_json_keys(tmp_path,monkeypatch):
    handle,req=claim_without_spawn(tmp_path,monkeypatch)
    with pytest.raises(w.RunError):w.send_command(handle,{'command_id':'large','kind':'cancel','payload':{'reason':'x'*70000}})
    assert not (handle.run_dir/'control.sqlite3').exists()
    with pytest.raises(ValueError):w._decode('{"count":1,"count":2}')

@pytest.mark.parametrize('result',[None,w.StageResult('completed',output_refs=''),w.StageResult('completed',completed_episodes=True)])
def test_invalid_stage_return_is_not_success(tmp_path,monkeypatch,result):
    handle,req=claim_without_spawn(tmp_path,monkeypatch)
    value=w.execute(req,_runner=lambda *a,**kw:result)
    assert value.status=='failed' and value.error['code']=='STAGE_RESULT_INVALID'

def test_preview_accepts_full_resolution_env_timing_metadata(tmp_path):
    from robot_learning_workbench.run import _stage_event
    state={'preview_seq':0};value={'camera':'side','slot':1,'generation':1,'frame_index':0,'time_s':0.,'env_index':3,'shape':[480,640,3],'published_monotonic_ns':4}
    _stage_event(tmp_path,state,{'kind':'preview','payload':value})
    assert state['preview']['payload']['env_index']==3

@pytest.mark.parametrize(('stage', 'engine', 'inputs', 'execution', 'functions'), [
    ('source', 'mujoco', {'scene': 'scene/scene.json'}, {'episodes': 1}, {}),
    ('simulation_evaluation', 'mujoco', {'scene': 'scene/scene.json', 'policy': 'policy'},
     {'episodes': 1, 'seed': 7},
     {'success': {'function': 'pick_place.placement', 'params': {}}}),
    ('real_sim', 'mujoco', {'scene': 'scene/scene.json', 'device_profile': 'device.json'},
     {'mode': 'offline'}, {}),
    ('paired_session', 'isaaclab',
     {key: 'scene/' + key for key in ('project', 'scene', 'engine_config', 'device_profile',
                              'calibration_profile', 'camera_config', 'robot_model')},
     {'device_source': 'memory'}, {}),
])
def test_frame_status_throttle_keeps_commands_immediate(tmp_path, monkeypatch, stage, engine,
                                                        inputs, execution, functions):
    from types import SimpleNamespace
    from robot_learning_workbench import recipe
    from robot_learning_workbench.commands import control_commands, step_completed

    output = tmp_path / 'output'
    path = tmp_path / 'recipe.yaml'
    spec = dict(schema_version=1, stage=stage, engine=engine, inputs=inputs,
                execution=execution, output={'directory': 'output'})
    if functions:
        spec['functions'] = functions
    path.write_text(json.dumps(spec))
    doc = recipe.read_recipe(path)
    modules = Path(__file__).resolve().parents[1] / 'task_modules.yaml'
    with monkeypatch.context() as patch:
        patch.setattr(w.subprocess, 'Popen', lambda *a, **kw: SimpleNamespace(pid=os.getpid()))
        patch.setattr(w, '_worker_environment', lambda *args: {})
        handle = w.start(w.start_request(path, 'frame-status', modules=modules))
    prepared = SimpleNamespace(stage=stage, engine='isaac' if engine == 'isaaclab' else engine,
                               output_path=output, summary=lambda: {})
    monkeypatch.setattr(recipe, 'prepare_recipe', lambda *a, **kw: prepared)
    sim_episode = stage in ('source', 'simulation_evaluation')
    target = {'episode_id': 'a', 'env_index': 0} if sim_episode else {}
    controls = dict(paused=False, steps=0, cancelled=False)

    def runner(plan, *, events, commands):
        monkeypatch.setattr(w.time, 'monotonic', lambda: 20.)
        seen_ticks = []

        def tick(number):
            events({'kind': 'status', 'payload': {**target, 'tick': number, 'progress': {'frames': number}}})
            statuses = w.read_events(handle.run_dir).items
            seen_ticks[:] = [row['payload']['tick'] for row in statuses if row['kind'] == 'status'
                             and 'tick' in row['payload']]

        def accept(number, kind, payload=None):
            command = dict(target, command_id=kind, kind=kind, payload=payload or {})
            assert w.send_command(handle, command).status == 'queued'
            tick(number)
            assert seen_ticks == [0]
            rows = commands()
            assert rows == (command,)
            assert w.send_command(handle, command).status == 'accepted'
            if sim_episode:
                control_commands(rows, controls, events, tick=number, **target)
            else:
                events({'kind': 'command_ack', 'payload': {'command_id': kind, 'status': 'completed'}})
            return command

        tick(0)
        assert commands() == ()
        if sim_episode:
            pause = accept(1, 'pause')
            assert controls['paused'] and w.send_command(handle, pause).applied_tick == 1
            step = accept(2, 'step', {'count': 1})
            assert w.send_command(handle, step).status == 'accepted'
            step_completed(controls, events, 2)
            assert w.send_command(handle, step).applied_tick == 2
            resume = accept(3, 'resume')
            assert not controls['paused'] and w.send_command(handle, resume).applied_tick == 3
            if stage == 'source':
                save = accept(4, 'save')
                assert controls['save'] and w.send_command(handle, save).applied_tick == 4
                discard = accept(5, 'discard')
                assert controls['discard'] and w.send_command(handle, discard).applied_tick == 5
        if stage == 'paired_session':
            stop = accept(6, 'teleop_stop')
            assert w.send_command(handle, stop).status == 'completed'
            events({'kind': 'status', 'payload': {'progress': {'session_state': 'OBSERVING'}}})
            assert w.read_status(handle.run_dir).progress['session_state'] == 'OBSERVING'
        cancel = accept(7, 'cancel')
        assert w.send_command(handle, cancel).status == 'completed'
        assert w.read_status(handle.run_dir).phase == 'stopping'
        return w.StageResult('cancelled')

    assert w.execute(w.load_worker_request(handle.run_dir), _runner=runner).status == 'cancelled'
    assert w.read_status(handle.run_dir).phase == 'terminal'

def test_vector_telemetry_shares_one_durable_window_and_keeps_each_context(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.attempt_progress import attach_progress

    root = tmp_path / 'vector'
    root.mkdir()
    (root / 'run.json').write_text('{}')
    state = {'seq': 0, 'context': {}, 'frame_progress': {}}
    clock = SimpleNamespace(now=20.)
    monkeypatch.setattr(w.time, 'monotonic', lambda: clock.now)

    def emit(event):
        return w._stage_event(root, state, event)

    # Begin with the same aggregate projection used by Annotation/Datagen/Eval.
    import robot_learning_workbench.data.native as native
    monkeypatch.setattr(native, 'history', lambda _: [])
    attach_progress(SimpleNamespace(root=root), emit, 16, total_episodes=16)

    def frame(index, number, episode=None):
        return emit({'kind': 'status', 'payload': {'env_index': index, 'tick': number,
            'episode_id': episode or f'ep_{index}', 'progress': {'frames': number}}})

    for tick in range(32):
        clock.now = 20. + tick / 32
        for env in range(16):
            frame(env, tick)
    rows = [row['payload'] for row in w.read_events(root).items if 'tick' in row['payload']]
    assert len(rows) == 16 + 3
    assert [row['frames'] for row in rows[-1]['progress']['per_env']] == [24] + [23] * 15
    assert [row['tick'] for row in state['env_contexts'].values()] == [31] * 16
    assert frame(7, 0, episode='new_episode')['payload']['episode_id'] == 'new_episode'
    assert state['env_contexts'][7]['tick'] == 0

def test_worker_public_protocol_imports_are_compatible_after_extraction():
    from robot_learning_workbench import ipc, preview

    assert w.RunError is ipc.RunError
    assert w.EventPage is ipc.EventPage
    assert w.CommandReceipt is ipc.CommandReceipt
    assert w.RunStatus is ipc.RunStatus
    assert w.send_command is ipc.send_command
    assert w.read_events is ipc.read_events
    assert w.read_status is ipc.read_status
    assert w.preview_session is preview.preview_session
    assert w.read_preview_frame is preview.read_preview_frame

# Names used by fixtures imported from the original sections.
worker_exit_integration_request = request


@pytest.mark.parametrize('kind', ['resume', 'save', 'discard'])
def test_real_rollout_commands_target_the_current_attempt(tmp_path, monkeypatch, kind):
    from types import SimpleNamespace

    handle, _ = claim_without_spawn(tmp_path, monkeypatch)
    plan = SimpleNamespace(stage='real_evaluation', input_documents={},
                           effective_settings={'execution': {'mode': 'observe_only'}})
    state = {'command_seq': 0, 'seen_commands': set(), 'context': {'episode_id': 'round2'}, 'seq': 0}
    for target in ('round1', 'round2'):
        w.send_command(handle, dict(command_id=target, kind=kind, episode_id=target, payload={}))
    accepted = w._poll_commands(handle.run_dir, state, plan.stage, plan=plan)
    assert [row['episode_id'] for row in accepted] == ['round2']
    assert not w._poll_commands(handle.run_dir, state, plan.stage, plan=plan)


def test_output_lease_survives_journal_and_reservation_deletion(tmp_path, monkeypatch):
    import shutil

    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
    req = request(tmp_path)
    first = w.start(req)
    with w._output_lease(req.output_path):
        shutil.rmtree(first.run_dir)
        w.output_reservation_path(req.output_path).unlink()
        with pytest.raises(w.RunError, match='사용 중인 워커'):
            w.start(replace(req, request_id='blocked'))
    prior_log = req.output_path.with_suffix('.official.log')
    prior_log.write_text('old log')
    second = w.start(replace(req, request_id='new'))
    assert w.output_auxiliary_path(req.output_path, '.official.log') == second.run_dir / 'official.log'
    assert prior_log.read_text() == 'old log'
    assert first.run_id != second.run_id
    assert not w.output_matches_run(req.output_path, first.run_dir)
    with pytest.raises(w.RunError):
        w.send_command(first, {'command_id': 'stop', 'kind': 'cancel', 'payload': {}})
    assert not first.run_dir.exists()


@pytest.mark.parametrize('lost', ['journal', 'reservation', 'output'])
def test_worker_checks_generation_before_continuing_after_deletion(tmp_path, monkeypatch, lost):
    from types import SimpleNamespace
    from robot_learning_workbench import recipe
    import shutil

    req = request(tmp_path)
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
    handle = w.start(req)
    wire = w.load_worker_request(handle.run_dir)
    plan = SimpleNamespace(stage=req.expected_stage, engine=None, output_path=req.output_path, summary=lambda: {})
    monkeypatch.setattr(recipe, 'prepare_recipe', lambda *a, **kw: plan)

    def runner(plan, *, events, commands):
        plan.output_path.mkdir()
        commands()
        if lost == 'journal':
            shutil.rmtree(handle.run_dir)
        elif lost == 'reservation':
            w.output_reservation_path(plan.output_path).unlink()
        else:
            plan.output_path.rmdir()
        commands()
        pytest.fail('worker was allowed to continue after it lost ownership')

    result = w.execute(wire, _runner=runner)
    assert result.status == 'failed'
    assert result.error['code'] == 'RUN_STATE_UNKNOWN'
    assert result.error['effect'] == 'unknown'
    if lost == 'journal':
        assert not handle.run_dir.exists()
    if lost == 'output':
        assert not req.output_path.exists()


def test_execute_ui_heartbeat_latched_only_for_studio(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench import ipc
    plan = SimpleNamespace(stage="real_evaluation", input_documents={},
        effective_settings={"execution": {"mode": "execute", "enable_motion": True}})
    state = {}
    assert ipc._poll_commands(tmp_path, state, plan.stage, plan=plan) == ()
    monkeypatch.setattr(ipc.time, "monotonic_ns", lambda: 4_000_000_001)
    heartbeat = tmp_path / "session-heartbeat.json"
    ipc._atomic(heartbeat, {"timestamp_ns": 4_000_000_000, "run_id": tmp_path.name})
    assert ipc._poll_commands(tmp_path, state, plan.stage, plan=plan) == ()
    heartbeat.unlink()
    with pytest.raises(ipc.RunError, match="UI"):
        ipc._poll_commands(tmp_path, state, plan.stage, plan=plan)
    plan.effective_settings["execution"]["mode"] = "observe_only"
    assert ipc._poll_commands(tmp_path, state, plan.stage, plan=plan) == ()


def _managed_result(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
    req = request(tmp_path/'policy')
    handle = w.start(req)
    root = req.output_path
    root.mkdir()
    (root/'training-result.json').write_text('{"metrics":[17]}')
    (root/'weights').write_bytes(b'original weights')
    w._status(handle.run_dir, 'completed', 'terminal', output_file_identity=w._path_identity(root),
              result_seal=results.seal_result(root), output_refs=[str(root)])
    return root, handle


@pytest.mark.parametrize('relative', ['evaluation/group/A', 'other/A', 'other/custom-log'])
def test_comparison_follows_only_requested_sealed_evaluation(tmp_path, monkeypatch, relative):
    from checkpoint_fixture import _comparison_fixture
    from robot_learning_workbench import results
    from robot_learning_workbench.learning.experiment import auto_compare_evaluation

    (tmp_path/'evaluation').mkdir()
    previous = _comparison_fixture(tmp_path/'evaluation'/'parent')
    output = tmp_path/relative
    recipe = tmp_path/'sim.yaml'
    recipe.write_text(yaml.safe_dump(dict(schema_version=1, stage='simulation_evaluation', engine='mujoco',
        inputs={'scene':'scene','policy':'policy'}, execution={'episodes':4,'seed':1},
        functions={'success':{'function':'fixture.success'}}, output={'directory':relative})))
    modules = tmp_path/'modules.yaml'
    modules.write_text('modules: []')
    request = w.start_request(recipe, 'A', modules=modules)
    custom = tmp_path/'journals' if output.name == 'custom-log' else None
    with monkeypatch.context() as patch:
        patch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
        handle = w.start(request, run_root=custom)
    _comparison_fixture(output, 3)
    for path, extra in ((previous, dict(checkpoint_id='a'*64)),
                        (output, dict(checkpoint_id='b'*64, input_checkpoint_id='a'*64))):
        manifest = path/'experiment_manifest.json'
        w._atomic(manifest, {**json.loads(manifest.read_bytes()), **extra})

    def choices():
        return [row for row in results.comparison_choices(tmp_path, [output]) if row['path']==str(output)]

    assert choices() == []  # Still active.
    w._status(handle.run_dir, 'completed', 'terminal', output_file_identity=w._path_identity(output),
              result_seal=results.seal_result(output))
    assert w.output_matches_run(output, handle.run_dir)
    assert all(row['path'] != str(output) for row in results.comparison_choices(tmp_path))
    choice, = choices()
    assert choice['run_id'] == handle.run_id
    offer = auto_compare_evaluation(tmp_path, output, expected_run_id=handle.run_id)
    assert offer['status'] == 'compared' and offer['current'] == choice
    assert offer['report']['comparisons'][0]['success_rate_delta_pp'] == 50
    assert auto_compare_evaluation(tmp_path, output, expected_run_id='old')['status'] == 'unavailable'

    marker = w.output_reservation_path(output)
    if custom is None:
        saved = marker.read_bytes()
        marker.unlink()
        assert not choices()  # A retained journal is not a standalone external import.
        marker.write_bytes(saved)
    for file, key, value in ((marker, 'output_generation', 'stale'),
                             (handle.run_dir/'worker_request.json', 'request', {'output_path':str(previous)}),
                             (handle.run_dir/'run.json', 'phase', 'running')):
        original = file.read_bytes()
        w._atomic(file, {**json.loads(original), key:value})
        assert not choices()
        with pytest.raises(ValueError):
            results.verify_comparison_choice(output, choice)
        file.write_bytes(original)
    moved = tmp_path/'.workbench-trash'/handle.run_id/'result'
    moved.parent.mkdir(parents=True)
    output.rename(moved)
    assert all(row['path'] != str(moved) for row in results.comparison_choices(tmp_path, [moved]))
    _comparison_fixture(output, 3)
    assert not choices()
    with pytest.raises(ValueError):
        results.verify_comparison_choice(output, choice)


def test_explicit_comparison_preserves_legacy_and_follows_new_custom_owner(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    root, old = _managed_result(tmp_path, monkeypatch)
    record = old.run_dir/'run.json'
    original = record.read_bytes()
    legacy = json.loads(original)
    del legacy['result_seal']
    w._atomic(record, legacy)
    choice, = results.comparison_choices(tmp_path, [root])
    results.verify_comparison_choice(root, choice)
    record.write_bytes(original)
    saved = tmp_path/'previous'
    root.rename(saved)
    handle = w.start(request(tmp_path/'policy', request_id='new'), run_root=tmp_path/'custom-history')
    saved.rename(root)
    w._status(handle.run_dir, 'completed', 'terminal', output_file_identity=w._path_identity(root),
              result_seal=results.seal_result(root))
    assert not results.comparison_choices(tmp_path)
    current, = results.comparison_choices(tmp_path, [root])
    assert current['run_id'] == handle.run_id
    results.verify_comparison_choice(root, current)
    with pytest.raises(ValueError):
        results.verify_comparison_choice(root, choice)


def test_comparison_choices_pin_current_owner_without_writes(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    root, first = _managed_result(tmp_path, monkeypatch)
    def snapshot():
        return {file: file.read_bytes() for file in tmp_path.rglob('*') if file.is_file()}

    before = snapshot()
    original, = results.comparison_choices(tmp_path, [root])
    assert original['run_id'] == first.run_id and original['stage'] == 'train'
    results.verify_comparison_choice(root, json.loads(json.dumps(original)))
    assert snapshot() == before

    root.rename(tmp_path / 'saved')
    with pytest.raises(FileNotFoundError):
        results.verify_comparison_choice(root, original)
    second = w.start(request(tmp_path/'policy', request_id='retry'))
    (tmp_path / 'saved').rename(root)  # Same path, same inode and content, different worker.
    assert results.comparison_choices(tmp_path, [root]) == []
    w._status(second.run_dir, 'completed', 'terminal', attempt_summary={'saved': False})
    assert results.comparison_choices(tmp_path, [root]) == []
    w._status(second.run_dir, 'completed', 'terminal', attempt_summary={'saved': True},
              output_file_identity=w._path_identity(root), result_seal=results.seal_result(root))
    current, = results.comparison_choices(tmp_path)
    assert current['run_id'] == second.run_id
    with pytest.raises(ValueError, match='다시 선택'):
        results.verify_comparison_choice(root, original)
    (root/'training-result.json').touch()
    results.verify_comparison_choice(root, current)
    w.output_reservation_path(root).unlink()
    with pytest.raises(ValueError, match='다시 선택'):
        results.verify_comparison_choice(root, current)
    assert results.comparison_choices(tmp_path, [root]) == []


def test_comparison_choices_deduplicate_external_paths_and_ignore_trash(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    monkeypatch.chdir(tmp_path)
    saved = tmp_path/'evaluation'/'same-name'
    external = tmp_path/'elsewhere'/'same-name'
    trash = tmp_path/'.workbench-trash'/'past'/'result'
    active = tmp_path/'evaluation'/'recording'
    for folder in (saved, external, trash, active):
        folder.mkdir(parents=True)
    for folder in (saved, trash, active):
        (folder/'evaluation-summary.json').write_text('{}')
    (external/'experiment_manifest.json').write_text('{broken')
    (external/'evaluation-summary.json').write_text('{}')
    (active/'run.json').write_text('{"execution":{"stage":"simulation_evaluation"},"closed":false}')
    (tmp_path/'alias').symlink_to(saved)
    choices = results.comparison_choices(tmp_path, ['alias', 'evaluation/same-name', external, saved, trash, active])
    assert len(choices) == 2
    by_path = {row['path']: row for row in choices}
    assert by_path[str(saved)]['stage'] == 'simulation_evaluation'
    assert by_path[str(external)]['stage'] is None
    assert all(row['run_id'] is None for row in choices)
    results.verify_comparison_choice(external, by_path[str(external)])
    replacement = tmp_path/'new-summary'
    replacement.write_text('{}')
    replacement.replace(external/'evaluation-summary.json')
    results.verify_comparison_choice(external, by_path[str(external)])
    saved.rename(tmp_path/'old')
    saved.mkdir()
    with pytest.raises(ValueError, match='다시 선택'):
        results.verify_comparison_choice(saved, by_path[str(saved)])


def _reuse_fixture(tmp_path, monkeypatch, key):
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
    dataset = tmp_path / 'dataset' / 'demo'
    policy = tmp_path / 'policy' / 'act'
    output = dataset if key == 'dataset' else policy
    def publish(path):
        if path == dataset:
            (path/'meta').mkdir(parents=True)
            (path/'meta/info.json').write_text('{}')
            (path/'workbench.json').write_text('{"dataset_id":"same-bytes"}')
        else:
            model = path/'checkpoints/000100/pretrained_model'
            model.mkdir(parents=True)
            (model/'config.json').write_text('{"type":"act"}')
            (model.parent/'workbench-checkpoint.json').write_text('{"step":100}')
            (path/'training-result.json').write_text('{}')
    def produce(name):
        path = tmp_path/'producer.yaml'
        path.write_text(yaml.safe_dump(dict(schema_version=1, stage='hub_download',
            inputs={'repo_id':'fixture/local', 'revision':'a'*40}, execution={'repo_type':'dataset' if key == 'dataset' else 'model'},
            output={'directory':str(output)})))
        handle = w.start(w.start_request(path, name))
        def runner(plan, **kw):
            publish(plan.output_path)
            return w.StageResult('completed', (str(output),))
        assert w.execute(w.load_worker_request(handle.run_dir), _runner=runner).status == 'completed'
        return handle
    publish(policy if output == dataset else dataset)
    paths = {'dataset':'dataset/demo', 'policy':'policy/act/checkpoints/000100/pretrained_model'}
    data = dict(schema_version=1, stage='offline_validation', inputs=paths, execution={}, output={'directory':'check'})
    if key == 'checkpoint':
        (tmp_path/'training.json').write_text('{"resume":true}')
        data.update(stage='train', inputs=dict(dataset=paths['dataset'], training_config='training.json',
                    checkpoint='policy/act/checkpoints/000100'), execution={'mode':'resume'})
    return output, produce, data


@pytest.mark.parametrize('key', ['dataset', 'policy', 'checkpoint'])
def test_fresh_input_uses_selected_path_even_after_reuse_copy_and_touch(tmp_path, monkeypatch, key):
    import shutil
    from robot_learning_workbench import recipe, results

    output, produce, data = _reuse_fixture(tmp_path, monkeypatch, key)
    first = produce('A')
    script = tmp_path/'selection.yaml'
    script.write_text(yaml.safe_dump(data))
    before = script.read_bytes()
    previous = recipe.prepare_recipe(read_recipe(script))
    backup = tmp_path/'backup'
    output.rename(backup)
    second = produce('B')
    assert not w.output_matches_run(output, first.run_dir) and w.output_matches_run(output, second.run_dir)
    assert not results.inspect_result(tmp_path, output)['can_trash']
    output.rename(tmp_path/'saved')
    shutil.copytree(backup, output)
    (output/'execution.log').write_text('{')
    output.touch()
    fresh = recipe.prepare_recipe(read_recipe(script))
    assert previous.resolved_inputs[key] == fresh.resolved_inputs[key]
    assert before == script.read_bytes()
    assert not results.inspect_result(tmp_path, output, run_id=second.run_id)['can_trash']


def test_active_input_protection_uses_frozen_recipe_even_after_edit(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    output, produce, data = _reuse_fixture(tmp_path, monkeypatch, 'dataset')
    produce('A')
    script = tmp_path/'consumer.yaml'
    script.write_text(yaml.safe_dump(dict(data, output={'directory':'evaluation/check'})))
    job = w.start(w.start_request(script, 'consumer'))
    script.unlink()
    assert not results.inspect_result(tmp_path, output)['can_trash']
    w._status(job.run_dir, 'failed', 'terminal')
    assert results.inspect_result(tmp_path, output)['can_trash']


@pytest.mark.parametrize('fault', ['clean', 'episode', 'episode_init', 'unknown_stop', 'cleanup', 'replaced', 'active_writer'])
def test_failed_report_needs_confirmed_cleanup_and_is_never_a_normal_input(tmp_path, monkeypatch, fault):
    from types import SimpleNamespace
    from robot_learning_workbench import results
    from robot_learning_workbench.robot import live
    from robot_learning_workbench.data.native import _inactive

    output = tmp_path/'evaluation/base'
    script = tmp_path/'base.yaml'
    (tmp_path/'device.json').write_text('{"role":"follower"}')
    (tmp_path/'model').mkdir()
    (tmp_path/'model/config.json').write_text('{"type":"act"}')
    execution = dict(mode='observe_only', episodes=1) if fault.startswith('episode') else dict(strategy='base', mode='observe_only', duration_s=1)
    script.write_text(yaml.safe_dump(dict(schema_version=1, stage='real_evaluation',
        inputs=dict(device_profile='device.json', policy='model'), output=dict(directory=str(output)),
        execution=execution)))
    monkeypatch.setattr(live, 'policy_bundle', lambda p: (SimpleNamespace(reset=lambda: None), None, None, {}, {}))
    monkeypatch.setattr(live, 'open_inputs', lambda p: (SimpleNamespace(torque_commands=0), {}))
    def connect(session):
        if fault == 'episode':
            from robot_learning_workbench.data.real_evaluation import RealEvaluationRecording
            session.recording = RealEvaluationRecording(session.plan)
            session.recording.check_ownership = session.events.check_ownership
        if fault == 'unknown_stop':
            session.actuation = SimpleNamespace(stopped=True, stop=lambda: {'state':'unknown', 'errors':['stop']})
        raise TimeoutError('fixture timeout')
    locks = []
    def close(devices):
        if fault == 'cleanup':
            raise RuntimeError('fixture closure')
        if fault == 'replaced':
            output.rename(output.with_name('original'))
            output.mkdir()
            (output/'hardware-report.json').write_text('{"status":"FAILED"}')
        if fault == 'active_writer':
            (output/'.writer.lock').touch()
            locks.append(_inactive(output))
    monkeypatch.setattr(live._LiveSession, 'connect', connect)
    monkeypatch.setattr(live, 'close_devices', close)
    with monkeypatch.context() as patch:
        patch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
        handle = w.start(w.start_request(script, 'failed'))
    try:
        result = w.execute(w.load_worker_request(handle.run_dir), _runner=live.run)
    finally:
        for lock in locks:
            lock.close()
    assert result.status == 'failed' and 'fixture timeout' in result.error['message']
    assert (output/'hardware-report.json').is_file()
    view = results.inspect_result(tmp_path, output)
    if fault not in ('clean', 'episode', 'episode_init'):
        assert not view['can_trash'] and not view['can_reconnect']
        return
    if fault == 'episode':
        assert w._read(output/'run.json')['closed'] is True
    assert view['can_trash'] and '실패' in view['state']
    assert any('실패' in row['state'] for row in results.result_history(tmp_path) if row['run_id'] == handle.run_id)
    results.change_result(tmp_path, output, 'trash', expected=view['token'])
    trashed = results.inspect_result(tmp_path, output)
    results.change_result(tmp_path, output, 'restore', expected=trashed['token'])
    assert w.read_status(handle.run_dir).status == 'failed'
    (output/'hardware-report.json').write_text('{}')
    assert not results.inspect_result(tmp_path, output)['can_trash']


def test_append_rechecks_selected_owner_before_writing(tmp_path, monkeypatch):
    from robot_learning_workbench.data.native import NativeRun

    output = tmp_path/'source/demo'
    path = tmp_path/'source.yaml'
    source = dict(schema_version=1, stage='source', engine='mujoco', inputs={'scene':'project'},
                  execution={'num_episodes':1, 'resume':True}, output={'directory':str(output)})
    path.write_text(yaml.safe_dump(source))
    def create():
        with NativeRun(output, {'stage':'source', 'engine':'mujoco'}):
            pass
    create()
    request = w.start_request(path, 'resume')
    output.rename(tmp_path/'old')
    create()
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw:pytest.fail('stale append target'))
    with pytest.raises(w.RunError) as error:
        w.start(request)
    assert error.value.code == 'RESUME_INCOMPATIBLE'


def test_result_trash_checks_every_merge_input(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    output, produce, _ = _reuse_fixture(tmp_path, monkeypatch, 'dataset')
    produce('A')
    script = tmp_path/'merge.yaml'
    data = dict(schema_version=1, stage='merge', inputs={'datasets':['other', 'dataset/demo']},
                execution={}, output={'directory':'merged'})
    for _ in range(2):
        script.write_text(yaml.safe_dump(data))
        assert not results.inspect_result(tmp_path, output)['can_trash']
        data['inputs']['datasets'].reverse()
    script.unlink()
    assert results.inspect_result(tmp_path, output)['can_trash']


def test_merge_preserves_current_curated_input_order(tmp_path):
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data.curation import save_curation
    from checkpoint_fixture import dataset

    source = dataset(tmp_path/'source/demo')
    views = [save_curation(tmp_path/f'view-{i}.json', source, order=[f'e{i}']) for i in range(2)]
    path = tmp_path/'merge.yaml'
    for _ in range(2):
        data = dict(schema_version=1, stage='merge', inputs={'datasets':[str(v.root) for v in views]},
                    execution={}, output={'directory':'merged'})
        path.write_text(yaml.safe_dump(data))
        plan = recipe.prepare_recipe(read_recipe(path))
        assert [v.identity for v in plan.catalogs['datasets']] == [v.identity for v in views]
        views.reverse()


@pytest.fixture
def model_upload(tmp_path):
    checkpoint = tmp_path/'policy/step'
    leaf = checkpoint/'pretrained_model'
    leaf.mkdir(parents=True)
    for name in ('config.json', 'model.safetensors', 'policy_preprocessor.json', 'policy_postprocessor.json'):
        (leaf/name).write_text('{"steps":[]}')
    (checkpoint/'training_state').mkdir()
    (checkpoint/'training_state/state.json').write_text('{}')
    data = dict(schema_version=1, stage='hub_upload', inputs=dict(artifact='policy/step/pretrained_model', repo_id='fixture/local', revision='release'),
                execution=dict(repo_type='model', parent_commit='1'*40, private=True),
                output={'directory':'receipt'})
    script = tmp_path/'upload.yaml'
    script.write_text(yaml.safe_dump(data))
    return script, checkpoint, leaf


@pytest.mark.parametrize('terminal,reply', [(False, 'UPLOAD'), (True, 'no'), (True, 'UPLOAD')])
def test_cli_upload_needs_fresh_interactive_consent(model_upload, monkeypatch, terminal, reply):
    from io import StringIO
    from robot_learning_workbench import cli, recipe
    from robot_learning_workbench.learning.hub import upload_approval

    script, checkpoint, leaf = model_upload
    with pytest.raises(ValueError, match='전송 파일'):
        w.start(w.start_request(script, 'upload'))
    prompt = StringIO()
    source = StringIO(reply+'\n')
    source.isatty = prompt.isatty = lambda: terminal
    monkeypatch.setattr(cli.sys, 'stdin', source)
    monkeypatch.setattr(cli.sys, 'stderr', prompt)
    approvals = []
    monkeypatch.setattr(w, 'start', lambda req, **kw: approvals.append(req.upload_approval))
    code = cli.main(['run', str(script), '--request-id', 'upload'])
    message = prompt.getvalue()
    if terminal:
        for expected in (str(leaf), 'fixture/local', 'release', 'model.safetensors', '1'*40, '비공개'):
            assert expected in message
        assert 'training_state' not in message
    else:
        assert '대화형 터미널' in message and 'model.safetensors' not in message
    if terminal and reply == 'UPLOAD':
        assert code == 0 and approvals == [upload_approval(recipe.prepare_recipe(read_recipe(script)))]
    else:
        assert code == 2 and not approvals
    assert not (script.parent/'.workbench-runs').exists()


def test_upload_model_binding_is_the_selected_leaf_only(model_upload, monkeypatch):
    from robot_learning_workbench import recipe
    from robot_learning_workbench.learning.hub import upload_approval

    script, checkpoint, leaf = model_upload
    plan = recipe.prepare_recipe(read_recipe(script))
    assert plan.resolved_inputs['artifact']['path'] == str(leaf)
    (checkpoint/'training_state/state.json').write_text('{"step":1}')
    approval = upload_approval(plan)
    assert upload_approval(recipe.prepare_recipe(read_recipe(script))) == approval
    req = w.start_request(script, 'upload', upload_approval=approval)
    monkeypatch.setattr(w.subprocess,'Popen', lambda *a, **kw:None)
    handle = w.start(req)
    (leaf/'model.safetensors').write_text('changed')
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: pytest.fail('changed artifact was sent'))
    result = w.execute(w.load_worker_request(handle.run_dir))
    assert result.status == 'failed' and result.error['code'] == 'INPUT_CHANGED'


@pytest.mark.parametrize('reference', ['dataset', 'path', 'feedback', 'malformed'])
def test_mix_recipe_protects_inputs_and_rechecks_before_trash(tmp_path, monkeypatch, reference):
    from robot_learning_workbench import results

    root, _ = _managed_result(tmp_path, monkeypatch)
    script = tmp_path/'scripts'/'mix.yaml'
    script.parent.mkdir(exist_ok=True)
    spec = dict(schema_version=1, kind='lerobot_mix', sources=[{'id':'one', 'dataset':'../dataset/other'}],
                output={'directory':str(root)})
    script.write_text(yaml.safe_dump(spec))
    preview = results.inspect_result(tmp_path, root)
    assert preview['can_trash']
    unrelated = script.with_name('unrelated.yaml')
    unrelated.write_text(yaml.safe_dump(dict(kind='lerobot_mix',feedback_evaluations=['missing',None])))
    assert results.inspect_result(tmp_path,root)['can_trash']
    if reference in ('dataset', 'path'):
        spec['sources'] = [{'id':'one', reference:os.path.relpath(root, script.parent)}]
    elif reference == 'feedback':
        spec['feedback_evaluations'] = [str(root)]
    else:
        spec['feedback_evaluations'] = str(root)
    script.write_text(yaml.safe_dump(spec))
    assert not results.inspect_result(tmp_path, root)['can_trash']
    with pytest.raises(ValueError):
        results.change_result(tmp_path, root, 'trash', expected=preview['token'])
    assert root.exists()


def test_result_trash_rechecks_impact_and_restores_without_clobber(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    root, handle = _managed_result(tmp_path, monkeypatch)
    stamps = {p:p.stat().st_mtime_ns for p in tmp_path.rglob('*')}
    check = results.inspect_result(tmp_path, root)
    assert check['state'] == '정상' and check['can_trash']
    assert {p:p.stat().st_mtime_ns for p in tmp_path.rglob('*')} == stamps
    recipe = tmp_path/'scripts'/'eval.yaml'
    recipe.parent.mkdir()
    recipe.write_text('stage: train\nexecution: {mode: resume}\ninputs: {checkpoint: ../policy/output/weights}')
    with pytest.raises(ValueError):
        results.change_result(tmp_path, root, 'trash', expected=check['token'])
    assert root.exists() and not results.inspect_result(tmp_path, root)['can_trash']
    recipe.unlink()
    checked = results.inspect_result(tmp_path, root)
    results.change_result(tmp_path, root, 'trash', expected=checked['token'])
    assert not root.exists() and (handle.run_dir/'run.json').is_file()
    trashed = results.inspect_result(tmp_path, root)
    assert trashed['state'] == '휴지통' and trashed['can_restore']
    # An unfinished trash receipt affects restoration only.
    receipt = tmp_path/'.workbench-trash'/handle.run_id/'receipt.json'
    saved = w._read(receipt)
    w._atomic(receipt, dict(saved, state='moving'))
    w.check_new_output(root)
    assert not results.inspect_result(tmp_path,root)['can_restore']
    w._atomic(receipt, saved)
    w.check_new_output(root)
    root.mkdir()
    with pytest.raises(ValueError):
        results.change_result(tmp_path, root, 'restore', expected=trashed['token'])
    assert not list(root.iterdir())
    root.rmdir()
    results.change_result(tmp_path, root, 'restore', expected=trashed['token'])
    assert (root/'weights').read_bytes() == b'original weights'
    assert w.output_matches_run(root, handle.run_dir)


@pytest.mark.parametrize('kind', ['dataset','policy','checkpoint'])
def test_trashed_generation_survives_new_owner_and_restores_to_new_name(tmp_path, monkeypatch, kind):
    from robot_learning_workbench import results

    root, produce, _ = _reuse_fixture(tmp_path, monkeypatch, kind)
    first = produce('first')
    preview = results.inspect_result(tmp_path,root)
    results.change_result(tmp_path,root,'trash',expected=preview['token'])
    old = results.inspect_result(tmp_path,root)
    assert old['can_restore']
    second = produce('second')
    assert first.run_id != second.run_id and not w.output_matches_run(root,first.run_dir)
    assert w.output_matches_run(root,second.run_dir)
    sealed = results.seal_result(root)
    owner = w.output_reservation_path(root).read_bytes()
    assert any(r['state']=='휴지통' and r['run_id']==first.run_id for r in results.result_history(tmp_path))
    conflict = results.inspect_result(tmp_path,root,run_id=first.run_id)
    assert conflict['can_restore'] and conflict['restore_as']
    def restore(name, token=conflict['token']):
        return results.change_result(tmp_path,root,'restore',expected=token,run_id=first.run_id,restore_name=name)
    for name in ('../escape', root.name, '.hidden', None):
        with pytest.raises(ValueError):
            restore(name)
    with pytest.raises(ValueError):
        restore('old-copy', old['token'])
    dest = root.with_name('old-copy')
    dest.mkdir()
    with pytest.raises(ValueError):
        restore(dest.name)
    dest.rmdir()
    stale = w.output_reservation_path(dest)
    stale.write_bytes(b'old marker')
    with w._output_lease(root):
        assert restore(dest.name)['path'] == str(dest)
    assert not stale.exists()
    assert (tmp_path/'.workbench-trash'/first.run_id/'previous-destination.json').read_bytes() == b'old marker'
    assert results.seal_result(dest) == w._read(first.run_dir/'run.json')['result_seal']
    assert w.output_reservation_path(root).read_bytes() == owner and results.seal_result(root)==sealed
    assert not w.output_matches_run(root,first.run_dir) and w.output_matches_run(root,second.run_dir)


@pytest.mark.parametrize('stage,group,anchor,inputs,execution', [
    ('source','source','run.json',dict(scene='scene'),dict(num_episodes=1)),
    ('annotation','annotation','run.json',dict(dataset='source/input'),dict(mode='auto')),
    ('datagen','datagen','run.json',dict(dataset='annotation/input',scene='scene'),dict(seed=0,max_attempts=1,num_episodes=1)),
    ('convert','dataset','workbench.json',dict(dataset='datagen/input'),{}),
    ('train','policy','training-result.json',dict(dataset='dataset/input',training_config='config'),dict(mode='scratch')),
    ('simulation_evaluation','evaluation','evaluation-summary.json',dict(policy='policy/input',scene='scene'),dict(seed=0,episodes=1)),
])
def test_each_stage_isolates_removed_corrupt_and_trashed_generations(tmp_path, monkeypatch, stage, group, anchor, inputs, execution):
    """Synthetic worker outputs exercise the actual reservation and history protocol only."""
    import shutil
    from robot_learning_workbench import results, recipe
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *a, **kw: None)
    root = tmp_path/group/'demo'
    data = dict(schema_version=1,stage=stage,inputs=inputs,execution=execution,output={'directory':str(root)})
    spec = recipe.STAGE_SPECS[stage]
    if spec.requires_engine:
        data['engine'] = 'mujoco'
    if spec.decision_role:
        data['functions'] = {spec.decision_role:{'function':'fixture.decision'}}
    path = tmp_path/'recipe.yaml'
    path.write_text(yaml.safe_dump(data))
    modules = tmp_path/'modules.yaml'
    modules.write_text('modules: []')
    def publish(name):
        handle = w.start(w.start_request(path, name, modules=modules))
        root.mkdir()
        w._atomic(root/anchor, {'dataset_id':name})
        w._status(handle.run_dir, 'completed','terminal',output_file_identity=w._path_identity(root),
                  result_seal=results.seal_result(root),output_refs=[str(root)])
        return handle
    deleted = publish('deleted')
    w._atomic(root/anchor, {'dataset_id':'replacement'})
    assert not results.inspect_result(tmp_path,root)['can_trash']
    results.verify_result_input(root)
    shutil.rmtree(root)
    assert results.result_history(tmp_path)[0]['state']=='누락'
    trashed = publish('trashed')
    preview = results.inspect_result(tmp_path,root)
    results.change_result(tmp_path,root,'trash',expected=preview['token'])
    current = publish('current')
    results.verify_result_input(root)
    assert results.inspect_result(tmp_path,root)['generation'] == current.run_id
    for previous in (deleted,trashed):
        assert not w.output_matches_run(root,previous.run_dir)
    prior = results.inspect_result(tmp_path,root,run_id=trashed.run_id)
    results.change_result(tmp_path,root,'restore',expected=prior['token'],run_id=trashed.run_id,restore_name='archive')
    assert w._read(root.with_name('archive')/anchor)['dataset_id']=='trashed'
    assert w._read(root/anchor)['dataset_id']=='current' and w.output_matches_run(root,current.run_dir)


def test_result_references_follow_real_media_links_and_skip_independent_files(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    root, handle = _managed_result(tmp_path, monkeypatch)
    media = tmp_path/'dataset'/'sample'/'videos'
    media.mkdir(parents=True)
    hard = media/'independent.mp4'
    hard.hardlink_to(root/'weights')
    stale = tmp_path/'scripts'/'unrelated.yaml'
    stale.parent.mkdir()
    stale.write_text('output: [broken')
    preview = results.inspect_result(tmp_path,root)
    assert preview['can_trash']
    linked = media/'dependent.mp4'
    linked.symlink_to(root/'weights')
    report = results.inspect_result(tmp_path,root)
    assert not report['can_trash'] and any(r['required'] and r['path'].endswith('dependent.mp4')
                                          for r in report['references'])
    with pytest.raises(ValueError):
        results.change_result(tmp_path,root,'trash',expected=preview['token'])
    linked.unlink()
    meta = media.parent/'meta'
    meta.mkdir()
    declaration = meta/'info.json'
    declaration.write_text(json.dumps({'video_path': str(root/'{key}.mp4')}))
    assert not results.inspect_result(tmp_path,root)['can_trash']
    declaration.write_text(json.dumps({'video_path':'videos/independent.mp4'}))
    clean = results.inspect_result(tmp_path,root)
    results.change_result(tmp_path,root,'trash',expected=clean['token'])
    assert hard.read_bytes()==b'original weights' and not root.exists()


def test_result_reconnect_checks_local_inventory_and_reservation(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    root, handle = _managed_result(tmp_path, monkeypatch)
    moved = root.rename(root.with_name('moved'))
    missing = results.inspect_result(tmp_path, root)
    assert missing['state'] == '누락' and not missing['can_restore']
    original = (moved/'training-result.json').rename(tmp_path/'safe-report')
    (moved/'training-result.json').write_text('{}')
    with pytest.raises(ValueError):
        results.change_result(tmp_path, root, 'reconnect', expected=missing['token'], source=moved)
    original.replace(moved/'training-result.json')
    recipe = tmp_path/'scripts'/'policy.yaml'
    recipe.parent.mkdir()
    recipe.write_text('stage: train\ninputs: {checkpoint: ../policy/moved/weights}')
    with pytest.raises(ValueError, match='참조하는 작업'):
        results.change_result(tmp_path, root, 'reconnect', expected=missing['token'], source=moved)
    recipe.unlink()
    results.change_result(tmp_path, root, 'reconnect', expected=missing['token'], source=moved)
    assert root.is_dir() and not moved.exists()
    root.rename(moved)
    root.mkdir()
    (root/'training-result.json').write_text('{}')
    assert results.inspect_result(tmp_path, root)['state'] == '교체'
    assert not w.output_matches_run(root, handle.run_dir)
    w.output_reservation_path(root).unlink()
    assert not results.inspect_result(tmp_path, root)['can_trash']


def test_result_protected_links_active_owner_and_interrupted_receipt(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    root, handle = _managed_result(tmp_path, monkeypatch)
    checked = results.inspect_result(tmp_path, root)
    with w._output_lease(root):
        with pytest.raises(ValueError):
            results.change_result(tmp_path, root, 'trash', expected=checked['token'])
    link = root/'external'
    link.symlink_to(tmp_path)
    assert not results.inspect_result(tmp_path, root)['can_trash']
    link.unlink()
    save = results._atomic
    def fail(path, data):
        if data.get('state') == 'trashed':
            raise OSError('injected')
        return save(path, data)
    monkeypatch.setattr(results, '_atomic', fail)
    with pytest.raises(OSError, match='injected'):
        results.change_result(tmp_path, root, 'trash', expected=checked['token'])
    assert root.is_dir()
    w._status(handle.run_dir, 'running', 'running')
    assert not results.inspect_result(tmp_path, root)['can_trash']
    for protected in (tmp_path, tmp_path/'devices', tmp_path/'scenes'/'s'/'exports'/'r'):
        assert not results.inspect_result(tmp_path, protected)['can_trash']


def test_result_history_checks_metadata_capture_and_training_edges(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    root, handle = _managed_result(tmp_path, monkeypatch)
    checkpoint = tmp_path / 'policy' / 'training' / 'checkpoints' / '000025'
    checkpoint.mkdir(parents=True)
    record = checkpoint / 'workbench-checkpoint.json'
    record.write_text(json.dumps(dict(checkpoint_id='child', dataset_identity={'dataset_id':'previous'},
                                      episode_keys=['previous/demo'])))
    policy = checkpoint/'pretrained_model'
    policy.mkdir()
    (policy/'train_config.json').write_text(json.dumps(dict(dataset={'root':str(root)},
                                                           policy={'pretrained_path':str(root/'weights')})))
    report = results.inspect_result(tmp_path, root)
    assert report['can_trash']
    assert {edge['reason'] for edge in report['references'] if not edge['required']} >= {'학습 설정 이력', '학습 초기 가중치'}
    script = tmp_path/'finetune.yaml'
    script.write_text(yaml.safe_dump(dict(schema_version=1, stage='train',
        inputs=dict(policy=str(root/'weights'),dataset='data',training_config='config.json'),
        execution=dict(mode='finetune'), output=dict(directory='next'))))
    report = results.inspect_result(tmp_path, root)
    assert not report['can_trash']
    assert any(edge['required'] and edge['reason']=='train · policy' for edge in report['references'])
    script.unlink()
    assert results.inspect_result(tmp_path, root)['can_trash']
    project = tmp_path / 'scenes' / 'demo'
    (project / 'input').mkdir(parents=True)
    capture = project / 'input' / 'captures' / 'first'
    (project / 'input' / 'evidence.yaml').write_text('capture_sessions: [{path: input/captures/first/capture_manifest.yaml}]')
    protected = results.inspect_result(tmp_path, capture)
    assert protected['state'] == '보호 대상' and any(e['reason'] == '촬영 원본' for e in protected['references'])
    results.verify_result_input(root / 'weights')
    w._atomic(root / 'training-result.json', {})
    def history_state():
        return next(row['state'] for row in results.result_history(tmp_path) if row['run_id'] == handle.run_id)
    assert not results.inspect_result(tmp_path, root)['can_trash']
    results.verify_result_input(root / 'weights')
    assert not w.output_matches_run(root, handle.run_dir)
    root.rename(tmp_path/'moved')
    assert history_state() == '누락'
    root.mkdir()
    assert results.inspect_result(tmp_path, root)['state'] == '교체'
    results.verify_result_input(root)


def test_new_output_inventory_never_reads_payload_bytes(tmp_path, monkeypatch):
    from robot_learning_workbench import results

    (tmp_path/'run.json').write_text('{}')
    (tmp_path/'video.mp4').write_bytes(b'fake')
    old = results.seal_result(tmp_path)
    assert results.anchor_matches(tmp_path, old)
    monkeypatch.setattr(Path, 'open', lambda path, *args, **kwargs: pytest.fail(str(path)))
    seal = results.seal_result(tmp_path)
    assert seal == old and results.anchor_matches(tmp_path, seal)
    (tmp_path/'video.mp4').unlink()
    assert results.seal_result(tmp_path) == seal


def _compact_experiment(output, run_id, generation=None):
    from robot_learning_workbench import results

    output.mkdir(parents=True)
    w._atomic(output/'evaluation-summary.json', {'name': 'same result'})
    seal = results.seal_result(output)
    w._atomic(output/'execution.log', dict(
        schema='studio.execution/1', phase='terminal', status='completed', stage='simulation_evaluation',
        run_id=run_id, output_generation=generation or run_id,
        output_file_identity=list(w._path_identity(output)), output_path=str(output), result_seal=seal))
    assert results.seal_result(output) == seal


def test_training_cleanup_only_uses_the_workers_own_resume_files(tmp_path):
    from robot_learning_workbench.run_archive import _temporary_files

    journal = tmp_path / 'journal'
    frozen = journal / 'resume-input' / 'parent' / 'training_state'
    frozen.mkdir(parents=True)
    copied = frozen / 'optimizer.safetensors'
    copied.write_bytes(b'training state')
    intent = journal / 'training-intent.json'
    intent.write_text(json.dumps({'resume_files':['parent/training_state/optimizer.safetensors']}))
    prepared = {'stage':'train'}
    assert copied in _temporary_files(journal, prepared)
    extra = frozen / 'operator-note.txt'
    extra.write_bytes(b'keep this file')
    with pytest.raises(ValueError, match='operator-note'):
        _temporary_files(journal, prepared)
    intent.write_text(json.dumps({'resume_files':['../operator-note.txt']}))
    with pytest.raises(ValueError, match='체크포인트 경로'):
        _temporary_files(journal, prepared)
    assert extra.read_bytes() == b'keep this file' and copied.exists()


def test_compact_history_and_comparison_follow_the_result(tmp_path):
    import shutil
    from robot_learning_workbench import results

    root = tmp_path/'evaluation'/'sample'
    _compact_experiment(root, 'a'*32, 'b'*32)
    assert results.inspect_result(tmp_path, root)['generation'] == 'b'*32
    choice, = results.comparison_choices(tmp_path)
    assert choice['run_id'] == 'a'*32 and choice['stage'] == 'simulation_evaluation'
    results.verify_comparison_choice(root, choice)
    token, origin = results.label_comparison_tokens(root)
    assert token == choice['token']
    w._atomic(root/'manual-labels.json', {'version':1, 'label': 'success'})
    updated, same = results.label_comparison_tokens(root)
    assert updated != token and same == origin
    old, = results.comparison_choices(tmp_path)
    shutil.rmtree(root)
    assert results.result_history(tmp_path) == []
    _compact_experiment(root, 'c'*32)
    stale = results.inspect_result(tmp_path, root, run_id=old['run_id'])
    assert stale['run_id'] == old['run_id'] and not stale['can_trash'] and not stale['token']
    current = results.inspect_result(tmp_path, root)
    assert current['can_trash']
    with pytest.raises(results.SelectionRequired):
        results.change_result(tmp_path, root, 'trash', expected=current['token'], run_id=old['run_id'])
    with pytest.raises(ValueError):
        results.verify_comparison_choice(root, old)
    assert results.inspect_result(tmp_path, root)['generation'] == 'c'*32
    broken = root.with_name('broken')
    _compact_experiment(broken, 'd'*32)
    (broken/'execution.log').write_text('{')
    assert [row['path'] for row in results.comparison_choices(tmp_path)] == [str(root)]
    assert not results.inspect_result(tmp_path, broken)['can_trash']
    assert not list(tmp_path.rglob('.workbench-runs'))


def test_compact_trash_restore_and_name_reuse(tmp_path):
    from robot_learning_workbench import results

    root = tmp_path/'evaluation'/'sample'
    first, second = 'a'*32, 'b'*32
    _compact_experiment(root, first)
    for reuse in (False, True):
        preview = results.inspect_result(tmp_path, root)
        assert preview['can_trash']
        results.change_result(tmp_path, root, 'trash', expected=preview['token'])
        assert not root.exists()
        trash, = results.result_history(tmp_path)
        assert trash['state'] == '휴지통' and trash['run_id'] == first
        old = results.inspect_result(tmp_path, root)
        assert old['can_restore'] and not old.get('restore_as')
        if reuse:
            _compact_experiment(root, second)
            with pytest.raises(ValueError):
                results.change_result(tmp_path, root, 'restore', expected=old['token'], run_id=first)
            old = results.inspect_result(tmp_path, root, run_id=first)
            assert old['can_restore'] and old['restore_as']
        results.change_result(tmp_path, root, 'restore', expected=old['token'], run_id=first,
                              restore_name='previous' if reuse else None)
    restored = root.with_name('previous')
    assert results.inspect_result(tmp_path, restored)['run_id'] == first
    assert results.inspect_result(tmp_path, root)['run_id'] == second
    assert results.inspect_result(tmp_path, restored)['can_trash']
    assert len(results.comparison_choices(tmp_path)) == 2
    assert not list(tmp_path.rglob('.workbench-output-*'))
    assert not (tmp_path/'.workbench-trash').exists()


def test_compact_active_append_takes_precedence(tmp_path):
    from robot_learning_workbench import results

    root = tmp_path/'evaluation'/'sample'
    _compact_experiment(root, 'a'*32)
    active = root.parent/'.workbench-runs'/('b'*32)
    active.mkdir(parents=True)
    w._atomic(active/'run.json', dict(run_id=active.name, stage='simulation_evaluation', phase='preparing'))
    w._atomic(active/'worker_request.json', dict(request=dict(output_path=str(root))))
    w._atomic(w.output_reservation_path(root), dict(run_id=active.name, run_dir=str(active), output_generation='a'*32))
    assert not results.comparison_choices(tmp_path)
    assert not results.inspect_result(tmp_path, root)['can_trash']
    assert all(row['run_id'] != 'a'*32 for row in results.result_history(tmp_path))


def test_compact_static_recipe_protects_its_selected_path(tmp_path):
    from robot_learning_workbench import results

    root = tmp_path/'evaluation'/'sample'
    _compact_experiment(root, 'a'*32)
    recipe = tmp_path/'selected.yaml'
    data = dict(schema_version=1, stage='offline_validation',
                inputs={'dataset': 'dataset/demo', 'policy': 'evaluation/sample'}, execution={},
                output={'directory': 'evaluation/check'})
    recipe.write_text(yaml.safe_dump(data))
    assert not results.inspect_result(tmp_path, root)['can_trash']


@pytest.mark.parametrize('actual,selected,required', [
    ('new', 'old', False), ('same', 'same', True), ('new', None, True), (None, 'old', True),
    ('new', 'invalid id', True), ('new', 'lerobot:demo', True)])
def test_curation_reference_only_releases_a_different_known_dataset(tmp_path, actual, selected, required):
    from robot_learning_workbench import results

    root = tmp_path/'source'/'demo'
    root.mkdir(parents=True)
    info = {'closed':True}
    if actual is not None:
        info['dataset_id'] = actual
    w._atomic(root/'run.json', info)
    w._atomic(root/'execution.log', dict(
        schema='studio.execution/1', phase='terminal', status='completed', stage='source',
        run_id='a'*32, output_generation='a'*32, output_file_identity=list(w._path_identity(root)),
        output_path=str(root), result_seal=results.seal_result(root)))
    views = tmp_path/'curation'
    views.mkdir()
    source = {'path':'../source/demo'}
    if selected is not None:
        source['identity'] = {'dataset_id':selected}
    w._atomic(views/'trial.json', dict(kind='curated_native', source=source))
    report = results.inspect_result(tmp_path, root)
    assert report['can_trash'] is not required
    assert any(row['path']=='curation/trial.json' and row['required'] is required for row in report['references'])
    if not required:
        (tmp_path/'active.yaml').write_text(yaml.safe_dump(dict(stage='annotation', inputs=dict(dataset='source/demo'))))
        assert not results.inspect_result(tmp_path, root)['can_trash']


def test_compact_trash_rejects_added_payload_since_preview(tmp_path):
    from robot_learning_workbench import results

    root = tmp_path/'source'/'demo'
    (root/'capture').mkdir(parents=True)
    native = root/'run.json'
    native.write_text('{"closed":true,"dataset_id":"original"}')
    original = native.read_bytes()
    seal = results.seal_result(root)
    w._atomic(root/'execution.log', dict(
        schema='studio.execution/1', phase='terminal', status='completed', stage='source',
        run_id='a'*32, output_generation='a'*32, output_file_identity=list(w._path_identity(root)),
        output_path=str(root), result_seal=seal))
    assert results.seal_result(root) == seal
    preview = results.inspect_result(tmp_path, root)
    assert preview['can_trash']
    (root/'capture'/'execution.log').write_text('payload')
    with pytest.raises(ValueError):
        results.change_result(tmp_path, root, 'trash', expected=preview['token'])
    assert native.read_bytes() == original


@pytest.mark.parametrize('scenario', ['saved', 'cancelled_without_output', 'failed', 'unknown_exit',
                                      'late_cancel', 'pending_ack', 'damaged_queue', 'damaged_snapshot', 'bad_exit'])
def test_compact_retains_only_verified_studio_result(tmp_path, monkeypatch, scenario):
    from types import SimpleNamespace
    from robot_learning_workbench.run_archive import compact_run, read_archive

    # A synthetic producer exercises the real IPC journal, without network, GPU or robot.
    output = tmp_path/'dataset'/'trial'
    recipe = output.with_suffix('.yaml')
    recipe.parent.mkdir()
    recipe.write_text(yaml.safe_dump(dict(schema_version=1, stage='hub_download',
        inputs=dict(repo_id='fixture/demo', revision='a'*40), execution=dict(repo_type='dataset'),
        output=dict(directory=str(output)))))
    generated = recipe, recipe.stat(), recipe.read_bytes()
    fake_process = SimpleNamespace(pid=os.getpid(), wait=lambda: 1 if scenario == 'bad_exit' else 0)
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kw: SimpleNamespace(pid=os.getpid()))
    handle = w.start(w.start_request(recipe, 'trial'))
    live = dict(asdict(handle), output_path=str(output))

    def runner(plan, *, events, commands):
        if scenario == 'failed':
            raise ValueError('fixture failure')
        if scenario == 'cancelled_without_output':
            return w.StageResult('cancelled', attempt_summary={'saved': False})
        if scenario in ('pending_ack', 'damaged_queue'):
            w.send_command(handle, {'command_id':'last', 'kind':'cancel', 'payload':{}})
            assert commands()
            if scenario == 'damaged_queue':
                events({'kind':'command_ack', 'payload':{'command_id':'last','status':'completed'}})
        if scenario in ('late_cancel', 'pending_ack'):
            assert not commands()
            late = dict(kind='cancel', command_id='late')
            assert w.send_command(handle, late).status == 'queued'
        (output/'meta').mkdir(parents=True)
        (output/'meta/info.json').write_text('{}')
        (output/'workbench.json').write_text('{"dataset_id":"synthetic"}')
        return w.StageResult('completed', (str(output),))

    wire = w.load_worker_request(handle.run_dir)
    try:
        outcome = w.execute(wire, _runner=runner)
    except (ValueError, RuntimeError):
        assert scenario == 'failed'
    else:
        assert outcome.status == {'failed': 'failed', 'cancelled_without_output': 'cancelled'}.get(scenario, 'completed')
    page = w.read_events(handle.run_dir)
    cursor = page.next_seq
    if scenario in ('late_cancel', 'pending_ack'):
        assert [row['status'] for row in _acks(page.items, 'late')] == ['rejected']
        assert w.send_command(handle, dict(kind='cancel', command_id='late')).status == 'rejected'
    if scenario == 'pending_ack':
        assert [row['status'] for row in _acks(page.items, 'last')] == ['accepted']
    if scenario == 'saved':
        assert not (handle.run_dir/'control.sqlite3').exists()
    def retire():
        return compact_run(live, cursor, generated_recipe=generated)
    assert not retire() and recipe.exists()
    if scenario != 'unknown_exit':
        w._monitor(fake_process, handle.run_dir)
    if scenario == 'damaged_queue':
        (handle.run_dir/'control.sqlite3').write_bytes(b'damaged')
    if scenario == 'damaged_snapshot':
        (handle.run_dir/'prepared.json').write_bytes(b'{}')
    if scenario not in ('saved', 'late_cancel', 'cancelled_without_output'):
        assert not retire() and recipe.exists()
        assert (handle.run_dir/'run.json').exists()
        assert w.output_reservation_path(output).exists()
        return
    if scenario in ('saved', 'late_cancel'):
        assert not compact_run(live, cursor - 1)
        collision = output/'execution.log'
        collision.write_text('user file')
        assert not retire() and collision.read_text() == 'user file'
        collision.unlink()
        foreign = handle.run_dir/'keep-me.txt'
        foreign.write_text('user data')
        assert not retire() and foreign.read_text() == 'user data'
        foreign.unlink()
    else:
        # Even after unlinking the marker, no new writer may reserve an
        # unsaved session's name until the old client has finished cleanup.
        marker = w.output_reservation_path(output)
        unlink = Path.unlink
        def compete(path, *args, **kwargs):
            unlink(path, *args, **kwargs)
            if path == marker:
                with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(w.RunError, match='사용 중인 워커'):
                    pool.submit(w.check_new_output, output).result(timeout=3)
        monkeypatch.setattr(Path, 'unlink', compete)
    saved = recipe.read_text()
    assert retire() and not recipe.exists()
    assert not handle.run_dir.parent.exists() and not w.output_reservation_path(output).exists()
    if scenario in ('saved', 'late_cancel'):
        archive = read_archive(output)
        assert archive['run_id'] == handle.run_id and archive['recipe'] == yaml.safe_load(saved)
        assert w.output_matches_run(output, handle.run_dir)
        with pytest.raises(w.RunError):
            w.send_command(handle, dict(kind='cancel', command_id='old'))
        assert not handle.run_dir.exists()
    else:
        assert not output.exists()
        w.check_new_output(output)
