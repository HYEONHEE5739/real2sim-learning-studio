import os
import subprocess
import sys
from pathlib import Path

import pytest

from real2sim_builder.candidate import Candidate
from real2sim_builder.capture import import_session
from real2sim_builder.files import read, sha, write
from real2sim_builder.project import Project
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.ui.session_operations import catalog, execute
from test_session_snapshots import snapshot
from test_workbench_window import UI


@pytest.fixture
def project_with_captures(tmp_path):
    workspace = tmp_path / 'workspace'
    project = Project.create(workspace / 'scenes', 'Capture history')
    model = tmp_path / 'robot.urdf'
    model.write_text('<robot>' + ''.join(f'<joint name="{n}" type="revolute"/>' for n in JOINTS) + '</robot>')
    for index in range(1, 4):
        root = project.root / 'input/captures' / f'capture_{index:03d}'
        root.parent.mkdir(exist_ok=True)
        snapshot(root, model)
        import_session(project, root)
    return project, workspace


def selection(row):
    return {'path': row['path'], 'id': row['id']}


def test_history_popup_confirms_archives_selection_and_refreshes(project_with_captures):
    project, workspace = project_with_captures
    stored = catalog(project.root)['snapshots']
    # Same legacy sample ID in three separately registered folders.
    folders = [Path(row['path']) for row in stored]
    contents = [{file.relative_to(root): sha(file) for file in root.rglob('*') if file.is_file()} for root in folders]
    config_sha = sha(project.root / 'project.yaml')
    script = """
import sys, time
from pathlib import Path
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox
from robot_learning_workbench.ui.session_page import CapturePage

app = QApplication([])
page = CapturePage(sys.argv[3], Path(sys.argv[2])/'unused.yaml', sys.argv[2])
page.load_project(sys.argv[1])

def until(predicate):
    deadline = time.monotonic() + 12
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(15)
    assert predicate(), page.operation_message.text()

page.show()
until(lambda: page.history_toggle.text() == '촬영 기록 (3)')
page.history_toggle.click()
table = page.snapshot_table
flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
for index in (0, 2):
    table.selectionModel().select(table.model().index(index, 0), flags)
assert page.remove_captures_button.isEnabled()
assert not page.clean_missing_button.isEnabled()
QMessageBox.question = lambda *args: QMessageBox.StandardButton.No
page.remove_captures_button.click()
assert table.rowCount() == 3
QMessageBox.question = lambda *args: QMessageBox.StandardButton.Yes
page.remove_captures_button.click()
until(lambda: page.history_toggle.text() == '촬영 기록 (1)')
assert [Path(row['path']).name for row in page.rows] == ['capture_002']
assert table.cellWidget(0, 2) is not None and table.cellWidget(0, 3) is not None
assert not page.remove_captures_button.isEnabled()
assert '2건' in page.history_status.text()
page.stop_timers()
page.close()
"""
    result = subprocess.run([UI, '-B', '-c', script, str(project.root), str(workspace), sys.executable],
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    receipt, = (project.root / '_removed_captures').glob('*/receipt.yaml')
    archived = {row['original']: project.root / row['backup'] for row in read(receipt)['captures']}
    for index in (0, 2):
        assert not folders[index].exists()
        root = archived[folders[index].relative_to(project.root).as_posix()]
        assert {file.relative_to(root): sha(file) for file in root.rglob('*') if file.is_file()} == contents[index]
    assert len(project.evidence['capture_sessions']) == 1 and len(project.evidence['images']) == 2
    assert sha(project.root / 'project.yaml') == config_sha


def test_failed_attempt_without_a_file_can_be_dismissed_alone_or_with_a_capture(project_with_captures):
    project, workspace = project_with_captures
    index = project.root / 'input/evidence.yaml'
    before = sha(index)
    rows = catalog(project.root)['snapshots']
    script = """
import sys, time
from pathlib import Path
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox
from real2sim_builder.files import sha
from robot_learning_workbench.ui.session_page import CapturePage

app = QApplication([])
page = CapturePage(sys.argv[3], Path(sys.argv[2])/'unused.yaml', sys.argv[2])
page.show()
page.load_project(sys.argv[1])

def until(predicate):
    deadline = time.monotonic() + 12
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(15)
    assert predicate(), page.history_status.text()

until(lambda: len(page.rows) == 3)
for key in ('dismiss_alone', 'dismiss_with_capture', 'preserve_failure'):
    page.update_progress({'capture_update': {
        'id':key, 'command_id':key, 'phase':'FAILED', 'path':None,
        'error':'Measured interpolation gap exceeds 100 ms'}})
page.history_toggle.click()
table = page.snapshot_table
table.selectRow(3)
assert page.remove_captures_button.isEnabled(), 'A failed attempt without a file must be dismissible'
QMessageBox.question = lambda *args: QMessageBox.StandardButton.Yes
page.remove_captures_button.click()
assert page.history_toggle.text() == '촬영 기록 (5)'
assert 'dismiss_alone' not in {row['id'] for row in page.rows}
assert sha(Path(sys.argv[1])/'input/evidence.yaml') == sys.argv[4]
assert not (Path(sys.argv[1])/'_removed_captures').exists()

table.clearSelection()
flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
for index in (0, 3):
    table.selectionModel().select(table.model().index(index, 0), flags)
assert page.remove_captures_button.isEnabled()
page.remove_captures_button.click()
until(lambda: page.history_toggle.text() == '촬영 기록 (3)')
assert [Path(row['path']).name for row in page.rows if row.get('path')] == ['capture_002', 'capture_003']
assert [row['id'] for row in page.rows if not row.get('path')] == ['preserve_failure']
page.stop_timers()
page.close()
"""
    result = subprocess.run([UI, '-B', '-c', script, str(project.root), str(workspace), sys.executable, before],
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not Path(rows[0]['path']).exists()
    assert all(Path(row['path']).is_dir() for row in rows[1:])
    assert len(project.read_evidence(resolve=False)['capture_sessions']) == 2


def test_session_error_without_a_command_does_not_mark_a_saved_capture_failed(tmp_path):
    from test_ui_restoration import qt

    qt("""
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.snapshot_table import SnapshotTable

app = QApplication([])
table = SnapshotTable()
table.append({'id':'saved','path':sys.argv[1]})
table.reject(None, 'General session error')
assert table.rows[0].get('phase') is None
""", tmp_path)


@pytest.mark.parametrize('origin', ['candidate', 'export'])
def test_referenced_capture_blocks_untouched_batch(project_with_captures, origin):
    project, workspace = project_with_captures
    rows = catalog(project.root)['snapshots']
    capture = Path(rows[0]['path'])
    if origin == 'candidate':
        Candidate.create(project, 'protected', pending_capture_selection=True)
        image_id = project.evidence['images'][0]['id']
        write(project.root / 'scratch/agent/protected/workspace/work/inputs/context.json', {'training_ids': [image_id]})
    else:
        write(project.root / 'exports/protected/provenance.json',
              {'input_signature': {'files': {str(capture / 'capture_manifest.yaml'): 'fixture-sha'}}})
    before = sha(project.root / 'input/evidence.yaml')
    with pytest.raises(ValueError, match='protected'):
        execute('session_remove_captures', dict(path=project.root, workspace=workspace,
                                               captures=list(map(selection, rows))))
    assert sha(project.root / 'input/evidence.yaml') == before
    assert all(Path(row['path']).is_dir() for row in rows)
    assert not (project.root / '_removed_captures').exists()


def test_missing_cleanup_only_removes_absent_directories(project_with_captures, tmp_path):
    project, workspace = project_with_captures
    first, second, third = catalog(project.root)['snapshots']
    evidence = project.read_evidence(resolve=False)
    for row in evidence['images'][:2]:
        prefix = Path(first['path']).relative_to(project.root)
        row['runtime_baseline_ref'] = {
            'schema': 'real2sim.runtime-baseline-ref/1', 'camera': row['camera'],
            'path': str(prefix / 'sim.png'), 'sha256': 'a' * 64,
            'pair_path': str(prefix / 'pair.json'), 'pair_sha256': 'b' * 64,
        }
    project.write_evidence(evidence)
    Path(first['path']).rename(tmp_path / 'externally_moved')
    Path(second['images']['side']).rename(tmp_path / 'externally_moved_side.png')
    bad = catalog(project.root)
    assert bad['snapshot_errors'] == []
    assert bad['missing_snapshots'] == [str(Path(first['path']))]
    clean = execute('session_remove_captures', dict(path=project.root, workspace=workspace, missing=True))
    assert clean['capture_removal']['count'] == 1 and clean['missing_snapshots'] == []
    assert clean['snapshot_errors'] == []
    assert clean['snapshots'] == [third]
    assert {r['id'] for r in project.evidence['capture_sessions']} == {'capture_002', 'capture_003'}
    assert len(project.evidence['images']) == 4 and Path(second['path']).is_dir()


def test_deleted_captures_open_quietly_and_next_save_prunes_index(project_with_captures, tmp_path):
    from shutil import rmtree

    project, workspace = project_with_captures
    index = project.root / 'input/evidence.yaml'
    rmtree(project.root / 'input/captures')
    before = sha(index)
    script = """
import sys, time
from pathlib import Path
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.session_page import CapturePage

app = QApplication([])
page = CapturePage(sys.argv[3], Path(sys.argv[2])/'unused.yaml', sys.argv[2])
page.show()
page.load_project(sys.argv[1])

def until(predicate):
    deadline = time.monotonic() + 12
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(15)
    assert predicate(), page.operation_message.text()

until(page.clean_missing_button.isEnabled)
page.history_toggle.click()
assert page.history_toggle.text() == '촬영 기록 (0)'
assert not page.history_status.text()
assert not page.operation_message.isVisible()
assert '[Errno 2]' not in page.log.toPlainText()
page.stop_timers()
page.close()
"""
    result = subprocess.run([UI, '-B', '-c', script, str(project.root), str(workspace), sys.executable],
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sha(index) == before
    assert len(read(index)['capture_sessions']) == 3
    candidate_dir = project.root / 'exports/deleted'
    write(project.root/'project.yaml', {**project.info, 'execution_packages': [{'path': 'exports/deleted'}]})
    candidate_dir.mkdir()
    rmtree(candidate_dir)
    root = project.root / 'input/captures/new_capture'
    root.parent.mkdir()
    snapshot(root, tmp_path / 'robot.urdf')
    import_session(project, root)
    assert [row['id'] for row in read(index)['capture_sessions']] == ['new_capture']
    assert len(read(index)['images']) == 2
    assert read(project.root/'project.yaml')['execution_packages'] == []
    details = catalog(project.root)
    assert [row['path'] for row in details['snapshots']] == [str(root)]
    assert not details['snapshot_errors'] and not details['missing_snapshots']


def test_archive_rolls_back_when_index_write_fails(project_with_captures, monkeypatch):
    project, workspace = project_with_captures
    rows = catalog(project.root)['snapshots']
    index = project.root / 'input/evidence.yaml'
    before = sha(index)

    def fail_write(self, data):
        raise OSError('injected index failure')

    monkeypatch.setattr(Project, 'write_evidence', fail_write)
    with pytest.raises(OSError, match='injected index failure'):
        execute('session_remove_captures', dict(path=project.root, workspace=workspace,
                                               captures=list(map(selection, rows))))
    assert sha(index) == before and all(Path(row['path']).is_dir() for row in rows)
