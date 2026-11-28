import os
from pathlib import Path
import subprocess
import sys

import pytest
from PIL import Image

from real2sim_builder.files import sha, write
from real2sim_builder.project import Project
from test_workbench_window import UI


PREAMBLE = '''
import sys, time
from pathlib import Path
from PyQt6.QtCore import QProcess
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog
from robot_learning_workbench.ui.app import Window
from real2sim_builder.files import read

app = QApplication([])
root, first, second = map(Path, sys.argv[1:4])

def until(predicate):
    limit = time.monotonic() + 8
    while not predicate() and time.monotonic() < limit:
        app.processEvents()
        QTest.qWait(10)
    assert predicate()

def start(path):
    window = Window(sys.argv[4], root/'modules.yaml', root)
    window.show()
    page = window.sessions['capture']
    page.load_project(path)
    until(lambda: page.project and page.project['project'] == str(path))
    until(lambda: page.catalog_job.process.state() == QProcess.ProcessState.NotRunning)
    return window, page

def idle(page):
    return page.job.process.state() == QProcess.ProcessState.NotRunning and page.materials.isEnabled()

def close(window):
    window.close()
    until(lambda: not window.isVisible())
'''


@pytest.fixture
def workspace(tmp_path):
    first = Project.create(tmp_path/'scenes', 'First').root
    second = Project.create(tmp_path/'scenes', 'Second').root
    return tmp_path, first, second


def run_qt(workspace, body):
    process = subprocess.run([UI, '-B', '-c', PREAMBLE + body, *map(str, workspace), sys.executable],
        env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), capture_output=True, text=True, timeout=35)
    assert process.returncode == 0, process.stdout + process.stderr


def test_file_buttons_register_sources_without_scene_make_and_keep_bytes_on_exclusion(workspace):
    root, _, _ = workspace
    Image.new('RGB', (20, 20), 'red').save(root/'scene.png')
    Image.new('RGB', (20, 20), 'blue').save(root/'model.png')
    (root/'notes.csv').write_text('name,height_mm\ncup,63\n')
    run_qt(workspace, '''
window, page = start(first)
for button, filename in [(page.materials.scene_add, 'scene.png'), (page.materials.model_add, 'model.png'),
                         (page.materials.add, 'notes.csv')]:
    QFileDialog.getOpenFileNames = lambda *args: ([str(root/filename)], '')
    button.click()
    until(lambda: idle(page) and any(row['name'] == filename and row['status'] == 'REGISTERED'
                                    for row in page.project['inputs']))
close(window)
window, page = start(first)
assert {row['name'] for row in page.project['inputs']} == {'scene.png', 'model.png', 'notes.csv'}
assert {row['role'] for row in page.project['inputs']} >= {'scene_photo', 'model_reference'}
row = next(row for row in page.project['inputs'] if row['name'] == 'model.png')
item, = [page.materials.files.item(i) for i in range(page.materials.files.count())
         if page.materials.files.item(i).text().endswith('model.png')]
page.materials.files.setCurrentItem(item)
page.materials.remove.click()
until(lambda: idle(page) and len(page.project['inputs']) == 2)
assert (first/row['path']).read_bytes() == (root/'model.png').read_bytes()
assert not (first/'input/scene_memo.txt').exists()
close(window)
window, page = start(first)
assert {row['name'] for row in page.project['inputs']} == {'scene.png', 'notes.csv'}
close(window)
''')


def test_memo_is_debounced_and_flushed_on_tab_project_switch_and_close(workspace):
    run_qt(workspace, '''
window, page = start(first)
memo = first/'input/scene_memo.txt'
page.notes.setPlainText('debounced 메모')
assert not memo.exists()
QTest.qWait(250)
assert not memo.exists()
until(lambda: idle(page) and memo.exists() and memo.read_text() == 'debounced 메모')
page.notes.setPlainText('tab 메모')
window.tabs.setCurrentIndex(1)
until(lambda: idle(page) and memo.read_text() == 'tab 메모')
window.tabs.setCurrentIndex(0)
page.notes.setPlainText('첫 프로젝트 메모')
page.project_combo.setCurrentIndex(page.project_combo.findData(str(second)))
until(lambda: page.project and page.project['project'] == str(second))
assert memo.read_text() == '첫 프로젝트 메모' and page.notes.toPlainText() == ''
page.notes.setPlainText('종료 직전 메모')
close(window)
window, page = start(second)
assert page.notes.toPlainText() == '종료 직전 메모'
close(window)
window, page = start(first)
assert page.notes.toPlainText() == '첫 프로젝트 메모'
close(window)
''')


def test_file_chooser_returning_during_memo_save_preserves_new_file_and_text(workspace):
    root, _, _ = workspace
    Image.new('RGB', (20, 20), 'red').save(root/'scene.png')
    run_qt(workspace, '''
window, page = start(first)
def choose(*args):
    # A native file dialog runs a nested event loop, so a memo timer can fire here.
    page.notes.setPlainText('first revision')
    page.materials.request_save()
    assert page.materials.saving
    page.notes.setPlainText('latest revision')
    return [str(root/'scene.png')], ''

QFileDialog.getOpenFileNames = choose
page.materials.scene_add.click()
close(window)
window, page = start(first)
assert page.notes.toPlainText() == 'latest revision'
assert [row['name'] for row in page.project['inputs']] == ['scene.png']
close(window)
''')


def test_robot_model_persists_even_when_closing_before_save_response(workspace):
    root, _, _ = workspace
    folder = root/'robot_rigs/fixture'
    folder.mkdir(parents=True)
    source, model = folder/'source.urdf', folder/'model.urdf'
    source.write_text('<robot name="base"><link name="base"/></robot>')
    model.write_text('''<robot name="wrist"><link name="base"/><link name="mount"/><link name="optical"/>
      <joint name="wrist_camera_mount_joint" type="fixed"><parent link="base"/><child link="mount"/></joint>
      <joint name="camera_optical_joint" type="fixed"><parent link="mount"/><child link="optical"/></joint></robot>''')
    identity = [[int(i == j) for j in range(4)] for i in range(4)]
    write(folder/'rig.yaml', dict(schema='real2sim.robot-rig/1', name='Fixture Wrist Rig',
        source_robot=source.name, source_robot_sha256=sha(source), model={'path': model.name, 'sha256': sha(model)},
        files={p.name: sha(p) for p in (source, model)}, mount_status='estimated', calibration_status='uncalibrated',
        physical_verified=False, joint_names=[], T_link_mount=identity, T_mount_optical=identity,
        mount_link='base', mount_frame='mount', optical_frame='optical'))
    run_qt(workspace, '''
window, page = start(first)
combo = page.materials.robot_variant
combo.setCurrentIndex(combo.findText('Fixture Wrist Rig'))
close(window)
window, page = start(first)
assert page.materials.robot_variant.currentText() == 'Fixture Wrist Rig'
assert read(first/'project.yaml')['robot_rig']['sha256']
assert not (first/'input/scene_memo.txt').exists()
page.materials.robot_variant.setCurrentIndex(0)
close(window)
window, page = start(first)
assert page.materials.robot_variant.currentIndex() == 0 and 'robot_rig' not in read(first/'project.yaml')
close(window)
''')
