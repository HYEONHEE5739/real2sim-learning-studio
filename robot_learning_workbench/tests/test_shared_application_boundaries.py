from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml


def test_shared_rpc_transport_handles_partial_and_invalid_records():
    from robot_learning_workbench.ui.rpc_client import JsonLineRpcClient

    rpc = JsonLineRpcClient()
    chunks = iter((b'{"id":1', b'}\n[]\ninvalid\n{"id":2}\n'))
    rpc.process = SimpleNamespace(readAllStandardOutput=lambda: next(chunks))
    assert list(rpc.responses()) == []
    assert list(rpc.responses()) == [{'id': 1}, None, None, {'id': 2}]
    assert rpc.encode({'id': 3}) == b'{"id": 3}\n'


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


def test_object_library_environment_is_resolved_only_in_backend(monkeypatch, tmp_path):
    from robot_learning_workbench.ui import builder_facade, operations
    from robot_learning_workbench.ui.jobs import BackendJob

    looked_up = []
    source = tmp_path/'runtime'
    def resolve(project):
        looked_up.append(project)
        return source

    monkeypatch.setattr(builder_facade, 'library_runtime_source', resolve)
    job = BackendJob('/no/worker')
    job.process = SimpleNamespace(
        state=lambda: 0, setProcessEnvironment=lambda _value: None, start=lambda *_: None,
        write=lambda _value: None, closeWriteChannel=lambda: None,
    )
    from PyQt6.QtCore import QProcess
    job.process.state=lambda: QProcess.ProcessState.NotRunning
    job.start('object_library', project='scene', action='list')
    assert job.read_only and not looked_up
    environment = operations.object_library_environment('scene', {'PYTHONPATH': '/existing'})
    assert looked_up == ['scene']
    assert environment['PYTHONPATH'].split(':') == [str(source), '/existing']
    assert environment['LD_LIBRARY_PATH'].split(':')[0] == str(source/'bin')
    assert operations.object_library_environment('scene', environment) is None


@pytest.mark.parametrize('current', [{}, {'PYTHONPATH': '', 'LD_LIBRARY_PATH': ''}])
def test_object_library_runtime_adds_no_empty_search_directory(monkeypatch, tmp_path, current):
    from robot_learning_workbench.ui import builder_facade, operations

    monkeypatch.setattr(builder_facade, 'library_runtime_source', lambda _: tmp_path)
    env = operations.object_library_environment('scene', current)
    assert env['PYTHONPATH'].split(os.pathsep) == [str(tmp_path)]
    assert env['LD_LIBRARY_PATH'].split(os.pathsep) == [str(tmp_path / 'bin')]


@pytest.mark.parametrize('operation', ['object_library', 'pipeline_task'])
def test_backend_runtime_switch_keeps_worker_pid_and_stdin(operation, tmp_path):
    # Use a tiny receiver in the alternate runtime to observe the PID owned by Qt.
    package = tmp_path / 'robot_learning_workbench'
    ui = package / 'ui'
    ui.mkdir(parents=True)
    (package / '__init__.py').touch()
    (ui / '__init__.py').touch()
    (ui / 'operations.py').write_text(
        'import hashlib, json, os, sys\n'
        'print(json.dumps([os.getpid(), hashlib.sha256(sys.stdin.buffer.read()).hexdigest()]))\n')
    bootstrap = '''
import importlib.util, os, sys
from robot_learning_workbench.ui import operations
from real2sim_builder import cameras
env = dict(os.environ, PYTHONPATH=sys.argv[1])
operations.object_library_environment = lambda *_args: env
cameras.isaac_usd_environment = lambda: env
find_spec = importlib.util.find_spec
importlib.util.find_spec = lambda name, *args: None if name == "pxr" else find_spec(name, *args)
raise SystemExit(operations.main())
'''
    request = {'operation': operation, 'arguments': {'project': 'scene', 'engine': 'isaaclab'},
               'memo': '큰 요청' * 20000}
    raw = json.dumps(request, ensure_ascii=False).encode('utf-8')
    with subprocess.Popen([sys.executable, '-B', '-c', bootstrap, str(tmp_path)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
        try:
            stdout, stderr = worker.communicate(raw, timeout=15)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.communicate()
            raise
        assert worker.returncode == 0, stderr.decode()
        receiver_pid, received_digest = json.loads(stdout)
        assert received_digest == sha256(raw).hexdigest()
        assert receiver_pid == worker.pid


def test_recipe_text_edits_preserve_comments_and_other_sections():
    from robot_learning_workbench.recipe_editing import replace_recipe_scalar, with_objects

    original = '# guide\ninputs:\n  scene: # keep\n  config: config.json\nobjects: {}\nfunctions: {} # retained\n'
    updated = replace_recipe_scalar(original, 'inputs', 'scene', 'demo')
    updated = with_objects(updated, {'cup': {'task_object': True}})
    assert '# guide' in updated and '# keep' in updated and '# retained' in updated
    value = yaml.safe_load(updated)
    assert value['inputs'] == {'scene': 'demo', 'config': 'config.json'}
    assert value['objects'] == {'cup': {'task_object': True}}
    assert value['functions'] == {}


def test_stereo_camera_configuration_rejects_normalized_aliases():
    from robot_learning_workbench.robot.devices import stereo_camera_configs

    format_args = {'width': 640, 'height': 480, 'fps': 30}
    configs = {'side': {'index_or_path': 0, **format_args},
               'wrist': {'index_or_path': Path('/dev/video0'), **format_args}}
    errors = dict(names_error='missing sides', resolution_error='invalid format', distinct_error='same V4L2 device')
    with pytest.raises(ValueError, match='same V4L2 device'):
        stereo_camera_configs(configs, **errors)
    configs['wrist']['index_or_path'] = Path('/dev/video1')
    assert tuple(stereo_camera_configs(configs, **errors)) == ('side', 'wrist')
    configs['wrist']['fps'] = 29
    with pytest.raises(ValueError, match='invalid format'):
        stereo_camera_configs(configs, **errors)


def test_observation_loop_checks_commands_and_heartbeat_before_sampling(monkeypatch):
    from robot_learning_workbench.robot import session_loop
    from robot_learning_workbench.robot.devices import DeviceError

    actions = []
    monkeypatch.setattr(session_loop, 'time', SimpleNamespace(
        monotonic=lambda: 2.0, monotonic_ns=lambda: 4_000_000_000, sleep=lambda _seconds: None))
    session = SimpleNamespace(terminal=False, last_heartbeat=0, observe=lambda: actions.append('sample'))
    session.dispatch=lambda packet: actions.append(packet)
    with pytest.raises(DeviceError, match='heartbeat lost'):
        session_loop.run_observation_loop(session, lambda: 'poll', heartbeat_stage='test',
                                          heartbeat_message='heartbeat lost')
    assert actions == ['poll']
    session.last_heartbeat=4_000_000_000
    def dispatch(packet):
        actions.append(packet)
        session.terminal = packet == 'cancel'
    session.dispatch = dispatch
    packets = iter(('first', 'cancel'))
    session_loop.run_observation_loop(session, lambda: next(packets), heartbeat_stage='test',
                                      heartbeat_message='heartbeat lost', after_observe=lambda: actions.append('capture'))
    assert actions == ['poll', 'first', 'sample', 'capture', 'cancel']
