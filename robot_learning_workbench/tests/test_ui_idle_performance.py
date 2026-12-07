"""Regression coverage for cheap and inactive Qt presentations."""
from collections import deque
import os
from pathlib import Path
import sys

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
pytest.importorskip('PyQt6')
from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def test_only_running_session_is_polled(app, monkeypatch, tmp_path):
    import json

    from robot_learning_workbench.ui.session_client import SessionClient
    from robot_learning_workbench.ui.workflow import WorkflowPage

    page = WorkflowPage('annotation', sys.executable, tmp_path / 'modules.yaml')
    monkeypatch.setattr(page, 'verify_terminal_output', lambda: None)
    client = SessionClient(sys.executable, tmp_path / 'modules.yaml')
    assert not page.timer.isActive()
    assert not client.timer.isActive()
    handle = {'run_id': 'fixture', 'run_dir': str(tmp_path), 'output_path': str(tmp_path / 'output')}
    client.phase = 'start'
    client.done({'ok': True, 'result': handle})
    assert client.timer.isActive()
    (tmp_path / 'run.json').write_text(json.dumps({'status': 'completed', 'phase': 'terminal'}))
    (tmp_path / 'process_exit.json').write_text('{"exit_code": 0}')
    monkeypatch.setattr(client, 'read_events', lambda: 0)
    client.poll()
    assert not client.timer.isActive()
    page.handle = handle
    page.timer.start()
    page.poll()
    assert not page.timer.isActive()
    assert page.handle == handle


@pytest.mark.parametrize('prepared', [False, True], ids=['connect', 'start-prepared'])
def test_session_restart_drops_previous_exit_poll(app, tmp_path, monkeypatch, prepared):
    from robot_learning_workbench.ui.session_client import SessionClient

    client = SessionClient(sys.executable, tmp_path / 'modules.yaml')
    client.exit_pending = str(tmp_path / 'previous-run')
    client.timer.start(250)
    recipe = tmp_path / 'session.yaml'
    recipe.write_text('stage: real_sim\n')
    monkeypatch.setattr(client.job, 'start', lambda *_args, **_kw: None)
    if prepared:
        client.start_prepared(recipe, {'recipe_sha256': 'r', 'prepared_sha256': 'p'})
    else:
        client.connect_session(recipe)
    assert client.busy
    assert client.exit_pending is None
    assert not client.timer.isActive()


def test_busy_session_ignores_queued_exit_poll(app, tmp_path, monkeypatch):
    from robot_learning_workbench import run
    from robot_learning_workbench.ui.session_client import SessionClient

    client = SessionClient(sys.executable, tmp_path / 'modules.yaml')
    client.busy = True
    client.exit_pending = str(tmp_path / 'previous-run')
    reads = []
    monkeypatch.setattr(run, 'read_status', reads.append)
    client.poll()
    assert reads == []


def test_snapshot_uses_small_decoration_without_cell_widgets(app, tmp_path):
    from robot_learning_workbench.ui.snapshot_table import SnapshotTable

    source = tmp_path / 'side.png'
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    image.fill(QColor('red'))
    assert image.save(str(source))
    table = SnapshotTable()
    table.append({'id': 'fixture', 'images': {'side': str(source)}})
    assert table.cellWidget(0, 2) is None
    pixmap = table.item(0, 2).data(Qt.ItemDataRole.DecorationRole)
    assert 0 < pixmap.width() <= 75 and 0 < pixmap.height() <= 56
    assert table.rows[0]['images']['side'] == str(source)


def test_zoom_commands_batch_only_adjacent_wheel_events(monkeypatch):
    from types import SimpleNamespace

    from robot_learning_workbench.ui.placement_editor import PlacementEditor
    from robot_learning_workbench.engines.mujoco.placement_worker import handle

    editor = SimpleNamespace(process=SimpleNamespace(state=lambda: QProcess.ProcessState.Running),
                             queue=deque(), dispatch=lambda: None)
    for delta in (-0.08, -0.08, 0.16):
        PlacementEditor.send(editor, 'zoom', delta=delta)
    PlacementEditor.send(editor, 'view', name='Top-Down')
    PlacementEditor.send(editor, 'zoom', delta=-0.08)
    assert [item['op'] for item in editor.queue] == ['zoom', 'view', 'zoom']
    calls = []
    for command in editor.queue:
        handle(SimpleNamespace(zoom=calls.append), command)
    assert calls == [-0.08, -0.08, 0.16, -0.08]


def test_official_loss_tail_handles_partial_lines_rewrite_and_cadence(app, tmp_path, monkeypatch):
    from robot_learning_workbench.learning import train
    from robot_learning_workbench.ui.learning import LossChart

    output = tmp_path / 'train'
    log = output.with_suffix('.official.log')
    (tmp_path / 'train.training-intent.json').write_text('{"config": {"log_freq": 200}}')
    chart = LossChart()
    chart.set_output(output)
    original = train._STEP_ENTRY

    class Counter:
        calls = []

        def findall(self, fragment):
            self.calls.append(fragment)
            return original.findall(fragment)

    counter = Counter()
    monkeypatch.setattr(train, '_STEP_ENTRY', counter)
    log.write_text('step:200 loss:6.25\nstep:400 loss:')
    chart.refresh()
    assert chart.points == [{'step': 200, 'loss': 6.25}]
    with log.open('a') as stream:
        stream.write('2.5\n')
    chart.refresh(force=True)
    assert chart.points == [{'step': 200, 'loss': 6.25}, {'step': 400, 'loss': 2.5}]
    assert counter.calls == ['step:200 loss:6.25\n', 'step:400 loss:2.5\n']
    log.write_text('step:800 loss:1.0\n')
    chart.refresh(force=True)
    assert chart.points == [{'step': 800, 'loss': 1.0}]


def test_review_actions_reuse_static_layer_during_playback(app):
    from robot_learning_workbench.ui.plots import ReviewPlot

    plot = ReviewPlot('actions')
    plot.resize(600, 300)
    plot.row = {'actions': [[0.0] * 6, [1.0] * 6], 'duration': 1.0, 'frames': 2}
    first = plot.grab().toImage()
    layer = plot.action_layer
    plot.set_frame(1)
    second = plot.grab().toImage()
    assert plot.action_layer is layer
    assert first != second  # Cursor moves even when target lines are unchanged.
    plot.resize(650, 300)
    plot.grab()
    assert plot.action_layer is not layer


def test_real_sim_catalog_only_polls_while_visible(app, tmp_path, monkeypatch):
    from robot_learning_workbench.ui.real_sim_page import RealSimPage

    calls = []
    monkeypatch.setattr(RealSimPage, 'refresh_scenes', lambda self: calls.append('scan'))
    page = RealSimPage(sys.executable, tmp_path / 'modules.yaml', tmp_path)
    assert not page.catalog_timer.isActive() and not calls
    page.show()
    assert page.catalog_timer.isActive() and calls == ['scan']
    page.hide()
    assert not page.catalog_timer.isActive()
    page.show()
    assert calls == ['scan', 'scan']
    page.close()


def test_terminal_workflow_drains_journal_and_picks_up_late_exit(app, tmp_path, monkeypatch):
    from robot_learning_workbench import run
    from robot_learning_workbench.ui.workflow import WorkflowPage

    page = WorkflowPage('annotation', sys.executable, tmp_path / 'modules.yaml')
    page.handle = {'run_id': 'r', 'run_dir': str(tmp_path), 'output_path': str(tmp_path / 'output')}
    monkeypatch.setattr(page, 'verify_terminal_output', lambda: None)
    (tmp_path / 'run.json').write_text('{"status":"completed","phase":"terminal","last_event_seq":201}')
    (tmp_path / 'spawn.json').write_text('{"exit_monitored":true}')
    acks = iter([{'kind': 'command_ack', 'payload': {'command_id': str(i)}} for i in range(201)])

    def events(_root, seq, limit):
        items = tuple(next(acks, None) for _ in range(min(201-seq, limit)))
        return run.EventPage(items, seq+len(items))

    monkeypatch.setattr(run, 'read_events', events)
    page.timer.start()
    for expected_cursor in (100, 200, 201):
        page.poll()
        assert page.after_seq == expected_cursor and page.timer.isActive()
    assert page.timer.interval() == 250
    (tmp_path / 'process_exit.json').write_text('{"exit_code":1}')
    page.poll()
    assert not page.timer.isActive() and 'Process exit 1' in page.state.text()
    assert page.log.toPlainText().count('ACK') == 201


def test_builder_reuses_evidence_until_disk_revision_changes(app, tmp_path, monkeypatch):
    from real2sim_builder import ui
    from real2sim_builder.project import Project
    from PyQt6.QtGui import QTextCursor

    project = Project.create(tmp_path / 'scenes', 'Example')
    window = ui.Window(tmp_path / 'scenes')
    real_catalog = ui.catalog_mapping
    calls = []

    def catalog(path):
        calls.append(path.name)
        return real_catalog(path)

    monkeypatch.setattr(ui, 'catalog_mapping', catalog)
    window.project = project
    window.poll()
    cursor = window.inputs.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor)
    window.inputs.setTextCursor(cursor)
    window.poll()
    assert window.inputs.textCursor().hasSelection()
    assert calls == ['state.json', 'evidence.yaml']
    (project.root / 'input/evidence.yaml').write_text('images: [{path: test.png}]')
    window.poll()
    assert calls == ['state.json', 'evidence.yaml', 'evidence.yaml']
    assert window.input_table.item(0, 1).text() == 'test.png'
    window.close()


def test_disposable_read_job_retires_without_blocking_or_callbacks(app):
    from PyQt6.QtCore import QEventLoop, QTimer
    from robot_learning_workbench.ui.jobs import BackendJob

    job = BackendJob(sys.executable)
    calls = []
    job.finished.connect(lambda _: calls.append('dialog callback'))
    job.process.start(sys.executable, ['-c', 'import time; time.sleep(30)'])
    loop = QEventLoop()
    job.destroyed.connect(loop.quit)
    assert job.process.state() != QProcess.ProcessState.NotRunning
    job.retire(lambda: calls.append('cleanup'))
    assert calls == []
    QTimer.singleShot(2500, loop.quit)
    loop.exec()
    assert calls == ['cleanup']


def test_asset_thumbnail_is_captured_once_per_payload(app, monkeypatch):
    from robot_learning_workbench.ui.asset_viewport import AssetViewport

    viewport = AssetViewport()
    grabs = []

    def grab():
        grabs.append(viewport.payload)
        return QImage(640, 480, QImage.Format.Format_RGB32)

    monkeypatch.setattr(viewport, 'grabFramebuffer', grab)
    first, second = {'meshes': []}, {'meshes': []}
    viewport.load(first)
    viewport.capture()
    assert viewport.image.width() == 96
    viewport.request_render()
    assert not viewport.running
    viewport.resizeGL(700, 400)
    viewport.capture()
    assert len(grabs) == 1
    viewport.load(second)
    assert viewport.running
    viewport.capture()
    assert len(grabs) == 2 and grabs[-1] is second
    viewport.close()


def test_review_worker_close_defers_directory_cleanup(app, tmp_path):
    from PyQt6.QtCore import QEventLoop, QTimer
    from robot_learning_workbench.ui.review_client import ReviewClient

    directory = tmp_path / 'preview'
    directory.mkdir()
    client = ReviewClient(sys.executable, tmp_path, directory)
    # This fixture waits for stdin to close, as the normal worker does.
    client.process.start(sys.executable, ['-c', 'import sys; sys.stdin.read()'])
    loop = QEventLoop()
    client.process.finished.connect(loop.quit)
    client.close()
    assert directory.exists() and client.stop_timer.isActive()
    QTimer.singleShot(2500, loop.quit)
    loop.exec()
    assert client.process.state()==QProcess.ProcessState.NotRunning
    assert not directory.exists() and not client.stop_timer.isActive()
