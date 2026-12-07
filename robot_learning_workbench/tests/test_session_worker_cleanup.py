"""Capture writer and renderer shutdown without opening a device or engine."""
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from robot_learning_workbench.robot import render_transport, snapshots


def _wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(.01)


@pytest.mark.parametrize('leader_exited', [True, False])
def test_renderer_cleanup_owns_group_even_after_leader_exits(tmp_path, monkeypatch, leader_exited):
    """An exited leader can leave descendants, and a group can disappear during TERM."""
    calls = []
    terminated = False

    class Leader:
        pid = 301

        def poll(self):
            return 0 if leader_exited or terminated else None

        def wait(self, timeout):
            if self.poll() is None:
                raise subprocess.TimeoutExpired('renderer', timeout)
            return self.poll()

    def signal_group(pgid, sig):
        nonlocal terminated
        assert pgid == Leader.pid
        calls.append(sig)
        if leader_exited and sig == signal.SIGTERM and not terminated:
            terminated = True
            return
        terminated = True
        raise ProcessLookupError('renderer group disappeared')

    worker = render_transport.RenderProcess.__new__(render_transport.RenderProcess)
    worker.root = tmp_path
    worker.process = Leader()
    worker.log = io.StringIO()
    monkeypatch.setattr(os, 'killpg', signal_group)

    worker.close()
    worker.close()

    assert calls.count(signal.SIGTERM) == 1
    assert worker.log.closed
    assert (tmp_path / 'stop').is_file()


def test_renderer_cleanup_signals_a_real_descendant_after_leader_exit(tmp_path):
    ready, stopped = (tmp_path / name for name in ('descendant-ready', 'descendant-stopped'))
    child = """
from pathlib import Path
import signal, sys
def stop(*_):
    Path(sys.argv[2]).touch()
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
Path(sys.argv[1]).touch()
signal.pause()
"""
    worker = render_transport.RenderProcess.__new__(render_transport.RenderProcess)
    worker.root = tmp_path
    worker.log = io.StringIO()
    worker.process = subprocess.Popen(
        [sys.executable, '-B', '-c', 'import subprocess, sys; subprocess.Popen(sys.argv[1:])',
         sys.executable, '-B', '-c', child, str(ready), str(stopped)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        assert worker.process.wait(timeout=5) == 0
        _wait_until(ready.is_file)
        worker.close()
        assert stopped.is_file()
    finally:
        from contextlib import suppress
        with suppress(ProcessLookupError):
            os.killpg(worker.process.pid, signal.SIGKILL)
        worker.process.wait(timeout=5)
        worker.log.close()


def test_native_physics_worker_can_start_with_an_optional_pose_profile(tmp_path, monkeypatch):
    from robot_learning_workbench.robot import render_worker, scene_render

    identity = {'revision': 'test'}
    config = dict(engine='mujoco', scene='unused', settings='unused', mapping={}, identity=identity,
                  device_sync={'path': 'not_used', 'digest': 'unused', 'enabled': True})
    (tmp_path / 'config.json').write_text(json.dumps(config))
    (tmp_path / 'stop').touch()
    monkeypatch.setattr(scene_render, 'SceneView', lambda *_: SimpleNamespace(
        identity=identity, simulation_mode='physics', render_type='native'))

    from contextlib import nullcontext
    monkeypatch.setattr(scene_render, 'create_renderer',
                        lambda *_: nullcontext(SimpleNamespace(control_dt_s=1 / 30)))

    render_worker.run(tmp_path)

    ready = json.loads((tmp_path / 'ready.json').read_text())
    assert ready['physics_enabled']
    assert ready['joint_correction']['available'] is False
    assert not (tmp_path / 'error.json').exists()


def _stall_writer_initializer(started):
    Path(started).write_text(str(os.getpid()))
    time.sleep(60)


def test_startup_timeout_reaps_a_real_spawned_writer(tmp_path, monkeypatch):
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context

    started = tmp_path / 'started'
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context('spawn'),
                             initializer=_stall_writer_initializer, initargs=(started,)) as writer:
        submit = writer.submit

        def submit_after_spawn(*args):
            future = submit(*args)
            _wait_until(started.is_file)
            return future

        monkeypatch.setattr(writer, 'submit', submit_after_spawn)
        with pytest.raises(TimeoutError, match='did not initialize'):
            snapshots.start_snapshot_writer(writer, timeout=.1)
        pid = started.read_text()
        _wait_until(lambda: not Path('/proc', pid).exists())


@pytest.mark.parametrize('kind', ['scene_prepare', 'real_sim', 'scene_observation'])
def test_startup_timeout_aborts_save_owner_without_draining(tmp_path, monkeypatch, kind):
    from robot_learning_workbench import recipe
    from robot_learning_workbench.robot import real_sim, scene_observation, session
    from real2sim_builder.project import Project

    calls = []

    def stuck(timeout):
        assert timeout == 30
        raise TimeoutError('startup deadline')

    class Writer:
        _processes = {1: SimpleNamespace(kill=lambda: calls.append('kill'))}

        def submit(self, function):
            assert function is snapshots.writer_ready
            return SimpleNamespace(result=stuck)

        def shutdown(self, *, wait=True, cancel_futures=False):
            calls.append((wait, cancel_futures))
            if wait:
                pytest.fail('stuck writer cannot be drained synchronously')

    project = Project.create(tmp_path / 'scenes', 'Capture startup timeout')
    plan = SimpleNamespace(
        output_path=tmp_path / 'out',
        resolved_inputs={'project': {'root': str(project.root)}, 'robot_model': {'path': 'unused'}},
        effective_settings={'execution': {'device_source': 'fake'}},
    )
    devices = {'follower': SimpleNamespace(
        precision_mapper=SimpleNamespace(metadata=lambda: {}),
        connect=lambda: pytest.fail('device started before save owner was ready'),
        close=lambda: None,
    )}
    events = lambda _: None

    if kind == 'scene_observation':
        monkeypatch.setattr(recipe, 'verify_prepared_inputs', lambda *_: None)
        monkeypatch.setattr(scene_observation, 'construct', lambda *_: (devices, {}))
        monkeypatch.setattr(snapshots, 'snapshot_writer', lambda **_: Writer())
        with pytest.raises(TimeoutError):
            scene_observation.run(plan, events=events, commands=lambda: ())
        assert (plan.output_path / 'session-report.json').is_file()
    else:
        module = session if kind == 'scene_prepare' else real_sim
        monkeypatch.setattr(module, 'snapshot_writer', lambda _: Writer())
        monkeypatch.setattr(module, 'SnapshotStore', lambda *_, **__: None)
        owner = (session.HardwareSession(plan, devices, {}, {}, events=events) if kind == 'scene_prepare'
                 else real_sim.RealSimSession(plan, devices, {}, events=events))
        with pytest.raises(TimeoutError):
            owner.connect()
        assert owner.terminal

    assert calls == ['kill', (False, True)]
