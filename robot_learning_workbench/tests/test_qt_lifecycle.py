"""Qt lifecycle contracts and regressions."""

import os
import pytest
import subprocess
import sys

from test_qt_shell import UI
from types import SimpleNamespace


# Runtime portability

def test_recipe_save_preserves_other_users_installs_and_allows_new_workspace(tmp_path):
    script = '''
import sys
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.recipe_editor import RecipeEditor
app=QApplication([]);root=Path(sys.argv[1]);home=root/'another user';home.mkdir()
editor=RecipeEditor();editor.text.setPlainText('schema_version: 1\\n')
for name in ('independent-checkout','miniconda3','IsaacLab'):
    original=home/name/'protected.yaml';original.parent.mkdir();original.write_text('original')
    if name=='independent-checkout':(original.parent/'.git').mkdir()
    with patch.object(Path,'home',return_value=home):
        try:editor.save(original)
        except ValueError:pass
        else:raise AssertionError('Protected another-user install was overwritten: '+str(original))
    assert original.read_text()=='original'
target=root/'workspace/scripts/new.yaml'
with patch.object(Path,'home',return_value=home):editor.save(target)
assert target.read_text()=='schema_version: 1\\n'
from robot_learning_workbench.ui.paths import protected_destination
assert not protected_destination(target,backend_python='/no/worker')
assert not protected_destination(target,backend_python='/envs/example/bin/python')
editor.close()
'''
    process = subprocess.run([UI, '-B', '-c', script, str(tmp_path)],
                             env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
                             capture_output=True, text=True)
    assert process.returncode == 0, process.stdout + process.stderr

def test_training_json_save_protects_explicit_backend_prefix_and_symlink_targets(tmp_path):
    script = '''
import json,sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication,QDialog,QWidget,QPlainTextEdit,QLabel
from robot_learning_workbench.ui.training_json import TrainingJsonDialog
app=QApplication([]);root=Path(sys.argv[1]);prefix=root/'custom backend';(prefix/'bin').mkdir(parents=True)
python=prefix/'bin/python';python.touch();workspace=root/'workspace';workspace.mkdir()
page=QWidget();page.backend_python=str(python);page.workspace=workspace;page.ready=None
page.editor=SimpleNamespace(data=lambda:{'inputs':{'dataset':'dataset'},'execution':{'mode':'scratch'},'output':{'directory':'policy'}})
page.settings=SimpleNamespace(base=lambda:workspace,set_inputs=lambda _:None)
dialog=TrainingJsonDialog.__new__(TrainingJsonDialog);QDialog.__init__(dialog,page)
dialog.page=page;dialog.text=QPlainTextEdit();dialog.status=QLabel();dialog.text.setPlainText(json.dumps({'policy':{'type':'act'}}))
link=root/'looks writable';link.symlink_to(prefix,target_is_directory=True)
for target in (prefix/'new.json',link/'alias.json'):
    with patch('robot_learning_workbench.ui.training_json.QFileDialog.getSaveFileName',return_value=(str(target),'')):
        dialog.save()
    assert not target.exists() and 'scripts/train' in dialog.status.text(),dialog.status.text()
assert not any(name in sys.modules for name in ('torch','mujoco','isaaclab','lerobot'))
'''
    process = subprocess.run([UI, '-B', '-c', script, str(tmp_path)],
                             env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
                             capture_output=True, text=True)
    assert process.returncode == 0, process.stdout + process.stderr

def test_source_and_device_editors_protect_their_owned_backend_without_launcher_env(tmp_path):
    script = '''
import os,sys
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication,QComboBox
from robot_learning_workbench.ui.source_settings import SourceSettings
from robot_learning_workbench.ui.device_setup import DeviceSetup
os.environ.pop('BACKEND_PYTHON',None)
app=QApplication([]);root=Path(sys.argv[1]);prefix=root/'nonstandard backend';(prefix/'bin').mkdir(parents=True)
python=prefix/'bin/python';python.touch();original=prefix/'protected.yaml';original.write_text('original')
engine=QComboBox();engine.addItem('mujoco')
with patch('robot_learning_workbench.ui.jobs.BackendJob.start'):
    source=SourceSettings(str(python),root/'workspace',engine)
    device=DeviceSetup(root/'workspace',str(python),'modules')
for editor in (source.editor,device.advanced):
    editor.text.setPlainText('changed')
    try:editor.save(original)
    except ValueError:pass
    else:raise AssertionError('Editor lost its actual backend prefix')
    assert original.read_text()=='original'
source.close();device.close()
'''
    process = subprocess.run([UI, '-B', '-c', script, str(tmp_path)],
                             env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
                             capture_output=True, text=True)
    assert process.returncode == 0, process.stdout + process.stderr


# Shared application boundaries

def test_shared_rpc_transport_handles_partial_and_invalid_records(tmp_path):
    qt(r"""
from robot_learning_workbench.ui.rpc_client import JsonLineRpcClient

rpc = JsonLineRpcClient()
chunks = iter((b'{"id":1', b'}\n[]\ninvalid\n{"id":2}\n'))
rpc.process = SimpleNamespace(readAllStandardOutput=lambda: next(chunks))
assert list(rpc.responses()) == []
assert list(rpc.responses()) == [{'id': 1}, None, None, {'id': 2}]
assert rpc.encode({'id': 3}) == b'{"id": 3}\n'
""", tmp_path)


def test_object_library_environment_is_resolved_only_in_backend(tmp_path):
    qt("""
from robot_learning_workbench.ui import builder_facade, operations
from robot_learning_workbench.ui.jobs import BackendJob

looked_up = []
source = root/'runtime'
def resolve(project):
    looked_up.append(project)
    return source

builder_facade.library_runtime_source = resolve
job = BackendJob('/no/worker')
job.process = SimpleNamespace(
    state=lambda: QProcess.ProcessState.NotRunning, setProcessEnvironment=lambda _value: None,
    start=lambda *_: None, write=lambda _value: None, closeWriteChannel=lambda: None)
job.start('object_library', project='scene', action='list')
assert job.read_only and not looked_up
environment = operations.object_library_environment('scene', {'PYTHONPATH': '/existing'})
assert looked_up == ['scene']
assert environment['PYTHONPATH'].split(':') == [str(source), '/existing']
assert environment['LD_LIBRARY_PATH'].split(':')[0] == str(source/'bin')
assert operations.object_library_environment('scene', environment) is None
""", tmp_path)


# Studio ui recovery

def qt(code, tmp_path):
    preamble = """
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from PyQt6.QtCore import QProcess, Qt, QTimer
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest

app = QApplication([])
root = Path(sys.argv[1])
backend = sys.argv[2]
"""
    result = subprocess.run([UI, '-B', '-c', preamble + code, str(tmp_path), sys.executable],
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
                            text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr

def test_session_diagnostics_do_not_revoke_teleop_and_terminal_drain_blocks_sends(tmp_path):
    qt("""
from robot_learning_workbench import run
from robot_learning_workbench.ui.real_sim_page import RealSimPage
page = RealSimPage(backend, 'modules', root)
page.client.pending_start = 'sent'
page.client.job.log.emit('optional codec warning')
page.job.log.emit('catalog diagnostic')
assert page.client.pending_start == 'sent'
assert 'optional codec warning' in page.log.toPlainText()
assert 'catalog diagnostic' in page.log.toPlainText()
client = page.client
client.running = True
client.stage = 'paired_session'
client.handle = {'run_dir': str(root), 'run_id': root.name, 'request_id': 'i'}
(root/'run.json').write_text('{"request_id":"i"}')
client.send = lambda kind: sent.append(kind)
sent = []
event = {'kind': 'status', 'payload': {'progress': {
    'session_state': 'OBSERVING', 'teleoperation_available': True}}}
page.show()
page.client.pending_start = None
with patch.object(run, 'read_status', return_value=SimpleNamespace(
    status='completed', phase='terminal', exit_code=0, process_error=None)), patch.object(
    run, 'read_events', side_effect=[SimpleNamespace(items=[event], next_seq=1),
                                     SimpleNamespace(items=[], next_seq=1)]):
    client.poll()
assert sent == []
assert not client.running
page.stop_timers()
""", tmp_path)

@pytest.mark.parametrize('method,kind', [('cancel', 'cancel'), ('finish', 'session_finish')])
def test_session_stop_is_idempotent_and_dispatch_errors_are_reported(tmp_path, method, kind):
    qt(f"""
from robot_learning_workbench.ui.session_client import SessionClient
client = SessionClient(backend, 'modules')
client.running = True
sent, errors = [], []
client.error.connect(errors.append)
def send(kind):
    sent.append(kind)
    if len(sent) == 1:
        raise OSError('write interrupted')
client.send = send
for _ in range(3):
    client.{method}()
assert sent == [{kind!r}, {kind!r}] and len(errors) == 1
client.timer.stop()
""", tmp_path)

def test_window_close_cancels_once_and_recovers_when_shutdown_stalls(tmp_path):
    qt("""
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
with patch.object(BackendJob, 'start'):
    window = Window(backend, root/'modules', root)
    window.show()
    page = window.sessions['real_sim']
    page.active = lambda: True
    calls = []
    page.cancel_run = lambda: calls.append('cancel')
    window.close_timeout_s = 0.1
    window.close()
    assert not page.catalog_timer.isActive()
    QTest.qWait(800)
    assert calls == ['cancel']
    assert not window.closing and window.isVisible()
    assert not page.catalog_timer.isActive()
    page.active = lambda: False
    assert window.close()
""", tmp_path)

def test_object_library_escape_closes_resources_and_stale_thumbnail_is_ignored(tmp_path):
    qt("""
from PyQt6.QtGui import QImage
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QListWidgetItem, QWidget
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui import object_library
class Viewport(QWidget):
    error = pyqtSignal(str)
    rendered = pyqtSignal(object)
    def __init__(self):
        super().__init__()
        self.state = {}
    def load(self, payload): pass
    def request_render(self): pass
    def reset_view(self): pass
with patch.object(BackendJob, 'start'), patch.object(object_library, 'AssetViewport', Viewport):
    dialog = object_library.ObjectLibraryDialog(root, backend)
    first, second = QListWidgetItem('first'), QListWidgetItem('second')
    for item, name in [(first, 'first'), (second, 'second')]:
        item.setData(Qt.ItemDataRole.UserRole, (name, 'shared'))
        dialog.items.addItem(item)
    dialog.items.setCurrentItem(second)
    image = QImage(8, 8, QImage.Format.Format_RGB32)
    dialog.version.addItem('v001', 'second/manifest.json')
    dialog.rendered_manifest = 'first/manifest.json'
    dialog.thumbnail(image)
    assert first.icon().isNull() and second.icon().isNull()
    dialog.rendered_manifest = 'second/manifest.json'
    dialog.thumbnail(image)
    assert first.icon().isNull() and not second.icon().isNull()
    with patch.object(dialog.job, 'stop') as stop, patch.object(dialog.view, 'close') as close:
        QTimer.singleShot(0, lambda: QTest.keyClick(dialog, Qt.Key.Key_Escape))
        dialog.exec()
        assert dialog.closed
        assert stop.call_count == close.call_count == 1
""", tmp_path)

def test_review_client_can_send_next_request_after_bad_response(tmp_path):
    qt("""
from robot_learning_workbench.ui.review_client import ReviewClient
client = ReviewClient(backend, root, root/'preview')
client.inflight = {'id': 1, 'epoch': 1, 'seek': 1}
client.latest = {'id': 2, 'epoch': 1, 'seek': 2}
sent, errors = [], []
client.error.connect(errors.append)
client.send = lambda: sent.append(client.latest) if client.inflight is None else None
client.buffer.extend(b'{broken JSON}'+bytes([10]))
client.read()
assert client.inflight is None and sent == [client.latest]
assert len(errors) == 1
client.close()
""", tmp_path)

@pytest.mark.parametrize('line', ['  scene:', '  scene: # empty input', '  scene:    # empty input'])
def test_source_selector_fills_empty_yaml_scalar_and_preserves_comments(tmp_path, line):
    qt(f"""
import yaml
from PyQt6.QtWidgets import QComboBox
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.source_settings import SourceSettings
engine = QComboBox()
engine.addItem('mujoco')
with patch.object(BackendJob, 'start'):
    settings = SourceSettings(backend, root, engine)
text = '# Source recipe guide'+chr(10)+'inputs:'+chr(10)+{line!r}+chr(10)
settings.editor.text.setPlainText(text)
settings.update_choice('scene', '/some/scene')
changed = settings.editor.text.toPlainText()
assert yaml.safe_load(changed)['inputs']['scene'] == '/some/scene'
assert changed.startswith('# Source recipe guide')
if '# empty input' in text:
    assert ' # empty input' in changed
""", tmp_path)

def test_calibration_reply_is_ignored_after_worker_has_ended(tmp_path):
    qt("""
from PyQt6.QtWidgets import QInputDialog
from robot_learning_workbench.ui.precision_page import PrecisionPage
dialog = PrecisionPage(backend, 'modules', root)
client = dialog.client
client.running = True
client.handle = {'run_id': 'calibration'}
def prompt(*args):
    client.running = False
    return 'APPLY', True
QInputDialog.getText = prompt
sent = []
def send(*args):
    sent.append(args)
    raise ValueError('worker already gone')
client.send = send
dialog.update_progress({'calibration_prompt': {'id': 'p', 'role': dialog.role.currentData(),
                         'step': 'apply', 'text': 'Fixture'}})
QTest.qWait(25)
assert not sent and not client.running
client.timer.stop()
""", tmp_path)

def test_scene_memo_is_retried_when_capture_releases_writer(tmp_path):
    qt("""
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.session_page import CapturePage
with patch.object(BackendJob, 'start'):
    page = CapturePage(backend, 'modules', root)
page.project = {'project': str(root)}
page.materials.project_path = root
page.notes.setPlainText('pending memo')
client = page.client
client.running = True
assert not page.flush_materials()
QTest.qWait(700)  # The memo timer expires while capture owns the session.
client.running = False
jobs = []
page.job.start = lambda op, **kw: jobs.append((op, kw))
page.ended('completed')
assert len(jobs) == 1 and jobs[0][1]['notes'] == 'pending memo'
page.stop_timers()
""", tmp_path)

@pytest.mark.parametrize('receiver', ['raises', 'starts'])
def test_real_evaluation_prioritizes_hardware_report_and_recovers_job_launch_failure(tmp_path, receiver):
    qt(f"""
import json
from robot_learning_workbench import run
from robot_learning_workbench.ui.workflow import WorkflowPage
page = WorkflowPage('real_evaluation', backend, root/'modules')
page.timer.stop()
output = root/'result'
output.mkdir()
page.handle = {{'run_dir': str(root), 'output_path': str(output), 'run_id': root.name, 'request_id':'req'}}
(root/'run.json').write_text(json.dumps(dict(status='completed',phase='terminal',run_id=root.name,request_id='req')))
run.output_reservation_path(output).write_text(json.dumps(dict(run_id=root.name,output_generation=root.name)))
(output/'hardware-report.json').write_text('{{}}')
called = []
def start(operation, **kwargs):
    called.append(operation)
    if {receiver!r} == 'raises':
        raise OSError('launch failed')
page.job.start = start
with patch.object(run, 'read_status', return_value=SimpleNamespace(
    status='completed', phase='terminal', exit_code=0, process_error=None)), patch.object(
    run, 'read_events', return_value=SimpleNamespace(items=[], next_seq=1)):
    page.poll()
assert called == ['hardware_result']
if {receiver!r} == 'raises':
    assert not page.busy and page.operation is None
    assert 'launch failed' in page.log.toPlainText()
""", tmp_path)

def test_real_sim_camera_receipt_without_joint_skew(tmp_path):
    qt("""
from robot_learning_workbench.ui.real_sim_page import RealSimPage
page = RealSimPage(backend, 'modules', root)
page.update_progress({'camera_timing': {'side': {'age_ms': 20, 'joint_skew_ms': None}}})
page.stop_timers()
""", tmp_path)

def test_curation_invalid_frame_range_can_be_corrected_after_reopening(tmp_path):
    qt("""
from PyQt6.QtWidgets import QTableWidgetItem
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.curation import CurationPage
with patch.object(BackendJob, 'start'):
    page = CurationPage(backend, root)
page.source = str(root)
page.loading = True
page.rows = [{'selection_id': 'episode', 'selection_range': [0, 10]}]
page.table.setRowCount(1)
page.table.setItem(0, 2, QTableWidgetItem('broken'))
page.table.setItem(0, 3, QTableWidgetItem('10'))
page.table.setCurrentCell(0, 2)
page.loading = False
page.show()
assert not page.plot_busy
page.timestamps = [i / 30 for i in range(10)]
page.update_plot_cursor()
page.update_clock(0)
page.advance()
page.sync_timeline_events()
requests = []
page.reader.request = lambda *args, **kwargs: requests.append(args[0])
page.refresh_list = lambda: None
page.table.item(0, 2).setText('2')
assert requests == [2] and page.timeline.maximum() == 7
page.close()
""", tmp_path)

def test_trajectory_bounds_follow_frame_mesh_and_same_row_changes(tmp_path):
    qt("""
import numpy as np
from robot_learning_workbench.ui.plots import ReviewPlot
plot = ReviewPlot('trajectory')
plot.row = {'ee': [[0., 0., 0.]], 'sample_indices': [0]}
plot.set_scene({'objects': {'block': {
    'triangles': [[[0, 0, 0], [1, 0, 0], [0, 1, 0]]], 'color': '#fff'}}})
pose = np.eye(4)
plot.set_frame(0, {'object_poses': {'block': pose.tolist()}})
assert plot.bounds()[1][0] < 2
pose[0, 3] = 5
plot.set_frame(0, {'object_poses': {'block': pose.tolist()}})
assert plot.bounds()[1][0] > 6
""", tmp_path)

def test_source_rejection_reenables_current_episode_commands(tmp_path):
    qt("""
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.source_page import SourcePage
with patch.object(BackendJob, 'start'):
    page = SourcePage(backend, 'modules', root)
page.voice.setChecked(False)
page.client.running = True
page.client.send = lambda *a, **k: 'command'
context = {'episode_id': 'ep', 'env_index': 0, 'tick': 10}
page.contexts[0] = context
page.buttons()
page.command('discard')
assert page.pending_commands == {'command'}
page.received({'kind': 'command_ack', 'payload': {'command_id': 'command', 'status': 'rejected'}})
assert page.contexts[0] == context and page.commands['discard'].isEnabled()
page.timer.stop()
""", tmp_path)

def test_atomic_recipe_save_keeps_original_when_publish_fails(tmp_path):
    qt("""
from robot_learning_workbench.ui import recipe_editor, paths
editor = recipe_editor.RecipeEditor()
destination = root/'recipe.yaml'
destination.write_text('# old guide'+chr(10)+'stage: source')
editor.load(destination)
editor.text.setPlainText('# new guide'+chr(10)+'stage: source')
class CannotCommit(recipe_editor.QSaveFile):
    def commit(self):
        self.cancelWriting()
        return False
with patch.object(paths, 'protected_destination', return_value=False):
    with patch.object(recipe_editor, 'QSaveFile', CannotCommit):
        try:
            editor.save()
        except OSError:
            pass
        else:
            raise AssertionError('expected failed publication')
    assert editor.dirty and destination.read_text().startswith('# old guide')
    editor.save()
assert not editor.dirty and destination.read_text().startswith('# new guide')
""", tmp_path)

def test_window_stops_a_stuck_read_job_without_killing_write_jobs(tmp_path):
    qt("""
import signal
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
with patch.object(BackendJob, 'start'):
    window = Window(backend, root/'modules', root)
job = window.sessions['capture'].catalog_job
job.read_only = True
job.process.start(backend, ['-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print("ready", flush=True); time.sleep(30)'])
assert job.process.waitForReadyRead(4000)
window.show()
window.close()
assert window.isVisible()
QTest.qWait(1600)
assert not window.isVisible()
assert job.process.state() == QProcess.ProcessState.NotRunning
assert job.process.exitCode() == signal.SIGKILL

with patch.object(BackendJob, 'start'):
    window = Window(backend, root/'modules', root)
write_job = window.sessions['capture'].job
write_job.process.start(backend, ['-c', 'import sys; print("ready", flush=True); sys.stdin.read()'])
assert write_job.process.waitForReadyRead(4000)
window.close_timeout_s = 0.1
window.show()
window.close()
QTest.qWait(250)
assert window.isVisible() and not window.closing
assert write_job.process.state() == QProcess.ProcessState.Running
write_job.process.closeWriteChannel()
assert write_job.process.waitForFinished(4000) and write_job.process.exitCode() == 0
assert window.close()
""", tmp_path)

def test_review_worker_sends_library_prints_to_diagnostics(tmp_path):
    qt("""
import io, json
from contextlib import contextmanager
from robot_learning_workbench import run
from robot_learning_workbench.data import review
from robot_learning_workbench.ui import review_worker

class Reader:
    def __init__(self, *_args, **_kwargs):
        self.episode = SimpleNamespace(source_root=root/'sealed')
    def info(self):
        print('decoder diagnostics')
        return {}
    def frame(self, frame):
        return {'rgb': {}, 'selection_frame': frame}
    def close(self):
        pass

@contextmanager
def preview(*args, **kwargs):
    yield

commands = io.StringIO(json.dumps({'id': 1, 'epoch': 2, 'seek': 3,
    'source': str(root/'sealed'), 'selection_id': 'fixture', 'frame': 0}) + chr(10))
protocol, diagnostics = io.StringIO(), io.StringIO()
with patch.object(review, 'EpisodeReview', Reader), patch.object(run, 'preview_session', preview), patch.multiple(
    sys, stdin=commands, stdout=protocol, stderr=diagnostics,
    argv=['review_worker', '--output', str(root/'preview'), '--workspace', str(root)]):
    review_worker.main()
assert json.loads(protocol.getvalue())['ok']
assert diagnostics.getvalue().strip() == 'decoder diagnostics'
""", tmp_path)

def test_scene_inputs_releases_each_closed_library_dialog(tmp_path):
    qt("""
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QDialog
from robot_learning_workbench.ui import object_library
from robot_learning_workbench.ui.scene_inputs import SceneInputs
opened = []
class Library(QDialog):
    def __init__(self, project, python, parent):
        super().__init__(parent)
        opened.append(self)
        QTimer.singleShot(0, self.reject)
from real2sim_builder.project import Project
inputs = SceneInputs(root)
inputs.project_path = Project.create(root/'scenes','Example').root
inputs.backend_python = backend
with patch.object(object_library, 'ObjectLibraryDialog', Library):
    inputs.open_library()
    inputs.open_library()
QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
assert len(opened) == 2 and all(sip.isdeleted(dialog) for dialog in opened)
""", tmp_path)

def test_reconstruction_escape_waits_for_owned_worker(tmp_path):
    qt("""
from real2sim_builder.project import Project
from real2sim_builder.ui_reconstruction import ReconstructionDialog
project = Project.create(root, 'Fixture')
with patch.object(ReconstructionDialog, 'refresh_account'):
    dialog = ReconstructionDialog(project.root, backend)
    worker = {'running': True}
    dialog.busy = lambda: worker['running']
    stopped = []
    dialog.request_stop = lambda: stopped.append(True)
    QTimer.singleShot(0, lambda: QTest.keyClick(dialog, Qt.Key.Key_Escape))
    def complete():
        worker['running'] = False
        dialog.close()
    QTimer.singleShot(20, complete)
    dialog.exec()
assert stopped == [True] and not dialog.timer.isActive()
""", tmp_path)


# Ui idle performance

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

@pytest.fixture(scope='module')
def app():
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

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
    handle = {'run_id': tmp_path.name, 'request_id':'req', 'run_dir': str(tmp_path), 'output_path': str(tmp_path / 'output')}
    client.phase = 'start'
    client.done({'ok': True, 'result': handle})
    assert client.timer.isActive()
    (tmp_path / 'run.json').write_text(json.dumps(dict(status='completed', phase='terminal', run_id=tmp_path.name, request_id='req')))
    (tmp_path / 'process_exit.json').write_text('{"exit_code": 0}')
    monkeypatch.setattr(client, 'read_events', lambda: 0)
    client.poll()
    assert not client.timer.isActive()
    page.handle = handle
    page.timer.start()
    page.poll()
    assert not page.timer.isActive()
    assert page.handle == handle

def test_session_restart_drops_previous_exit_poll(app, tmp_path, monkeypatch):
    from robot_learning_workbench.ui.session_client import SessionClient

    client = SessionClient(sys.executable, tmp_path / 'modules.yaml')
    client.exit_pending = str(tmp_path / 'previous-run')
    client.timer.start(250)
    recipe = tmp_path / 'session.yaml'
    recipe.write_text('stage: real_sim\n')
    monkeypatch.setattr(client.job, 'start', lambda *_args, **_kw: None)
    client.connect_session(recipe, selected={'stage':'real_sim'})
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
    from PyQt6.QtGui import QColor
    from PyQt6.QtGui import QImage
    from PyQt6.QtCore import Qt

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
    import json
    page.handle = {'run_id': tmp_path.name, 'request_id':'req', 'run_dir': str(tmp_path), 'output_path': str(tmp_path / 'output')}
    monkeypatch.setattr(page, 'verify_terminal_output', lambda: None)
    (tmp_path / 'run.json').write_text(json.dumps(dict(status='completed', phase='terminal',
        last_event_seq=201, run_id=tmp_path.name, request_id='req')))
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
    from PyQt6.QtCore import QProcess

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
    from PyQt6.QtGui import QImage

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
    from PyQt6.QtCore import QProcess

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


def test_new_script_conflict_and_open_edit(tmp_path):
    qt("""
from robot_learning_workbench.ui.recipe_editor import RecipeEditor
editor = RecipeEditor()
editor.text.setPlainText('stage: source')
target = root/'source.yaml'
for kind in ('folder', 'file', 'link'):
    if kind == 'folder':
        target.mkdir()
    elif kind == 'file':
        target.write_text('keep')
    else:
        target.symlink_to(root/'missing')
    try:
        editor.save(target)
    except ValueError as error:
        assert '이미' in str(error)
    else:
        raise AssertionError('Saved over ' + kind)
    if kind == 'file':
        assert target.read_text() == 'keep'
    if kind == 'folder':
        target.rmdir()
    else:
        target.unlink()
assert not (root/'missing').exists()
editor.save(target)
editor.text.setPlainText('stage: datagen')
editor.save()
assert target.read_text() == 'stage: datagen'
from robot_learning_workbench.ui import paths
with patch.object(paths, 'PROJECT_ROOT', root/'checkout'):
    docs = paths.PROJECT_ROOT/'docs'
    docs.mkdir(parents=True)
    alias = root/'alias'
    alias.symlink_to(docs, target_is_directory=True)
    for save in (lambda: editor.save(alias/'new'/'run.yaml'),
                 lambda: paths.save_session_recipe(docs/'new', 'session', {'stage': 'capture_session'})):
        try:
            save()
        except ValueError:
            pass
        else:
            raise AssertionError('Saved into the documentation tree')
    assert not list(docs.iterdir())
    other = root/'docs'/'project'/'settings.yaml'
    other.parent.mkdir(parents=True)
    other.write_text('stage: annotation')
    editor.load(other)
    editor.text.setPlainText('stage: source')
    editor.save()
    assert other.read_text() == 'stage: source'
""", tmp_path)


def test_only_generated_unchanged_session_recipes_with_backups_are_removed(tmp_path):
    qt("""
from robot_learning_workbench.run_archive import _release_recipe
from robot_learning_workbench.ui.session_client import SessionClient
client = SessionClient(backend, 'modules')
for case in ('ok', 'edited', 'replaced', 'different', 'user'):
    folder = root/case
    client.generated_recipe = None
    if case == 'user':
        folder.mkdir()
        path = folder/'my.yaml'
        path.write_text('stage: source')
    else:
        path = client.session_recipe(folder, 'session', {'stage': 'capture_session'})
    raw = path.read_bytes()
    client.terminal.emit('completed')
    assert path.exists()  # A terminal task alone is not proof of a normal process exit.
    if case == 'edited':
        path.write_text('keep')
    if case == 'replaced':
        path.rename(folder/'moved')
        path.write_bytes(raw)
    _release_recipe(client.generated_recipe, folder/'other' if case=='different' else path.with_suffix(''))
    assert path.exists() == (case != 'ok'), case
recipe = {'stage': 'capture_session', 'inputs': {'project': str(root)}}
first = client.session_recipe(root, 'session', recipe)
first.unlink()
(root/'input'/'captures'/first.stem).mkdir(parents=True)
assert client.session_recipe(root, 'session', recipe) != first
""", tmp_path)
