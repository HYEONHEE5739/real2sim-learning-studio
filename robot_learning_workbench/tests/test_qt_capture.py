"""Qt capture contracts and regressions."""

import numpy as np
import os
import pytest
import subprocess
import sys

from PIL import Image
from pathlib import Path
from real2sim_builder.capture import import_session
from real2sim_builder.files import read, sha, write
from real2sim_builder.project import Project
from robot_learning_workbench.data.native import atomic_json, file_sha256
from robot_learning_workbench.robot import pairs
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.ui.session_operations import catalog
from test_capture_sessions import active_session, snapshot
from test_qt_shell import UI, ui_restoration_qt as qt


# Capture connection ready

def test_capture_lists_saved_projects_and_selection_restores_connect_readiness(tmp_path):
    qt('''
from pathlib import Path
import sys,yaml
from PyQt6.QtCore import QProcess
from PyQt6.QtWidgets import QApplication
from real2sim_builder.project import Project
from robot_learning_workbench.robot.registration import bind_configuration
from robot_learning_workbench.ui.session_page import CapturePage
root=Path(sys.argv[1]);workspace=root/'workspace'
project=Project.create(workspace/'scenes','My first scene')
device=workspace/'devices'/'saved';device.mkdir(parents=True)
camera=device/'cameras.json';camera.write_text('{"cameras":{"side":{"index_or_path":"/missing/side"},"wrist":{"index_or_path":"/missing/wrist"}}}')
configuration=device/'capture.yaml';configuration.write_text(yaml.safe_dump({'schema_version':1,'stage':'scene_capture',
    'inputs':{'camera_config':'cameras.json'},'execution':{'device_source':'hardware'},'output':{'directory':'unused'}}))
bind_configuration(project.root,configuration,workspace)
app=QApplication([]);page=CapturePage('/home/hyeonhee/miniconda3/envs/lerobot-arena/bin/python','unused',workspace)
page.show();app.processEvents()
for job in page.findChildren(__import__('robot_learning_workbench.ui.jobs',fromlist=['BackendJob']).BackendJob):
    if job.process.state()!=QProcess.ProcessState.NotRunning:assert job.process.waitForFinished(10000)
app.processEvents()
index=page.project_combo.findData(str(project.root))
assert index>0,'Saved Project absent; connection stays grey with no selectable destination'
assert page.project is None and not page.connect_button.isEnabled()
assert 'Project'in page.connection_hint.text()and page.connection_hint.isVisible()
page.project_combo.setCurrentIndex(index)
assert page.job.process.waitForFinished(10000)
app.processEvents()
assert page.project['project']==str(project.root)
assert page.settings.saved_recipe==configuration.resolve()
assert page.connect_button.isEnabled() and not page.connection_hint.isVisible()
assert not page.client.active() and not list((workspace/'capture').glob('*.yaml'))
page.project_combo.setCurrentIndex(0);app.processEvents()
assert page.project is None and page.settings.saved_recipe is None and not page.connect_button.isEnabled()
assert not any(name in sys.modules for name in('serial','lerobot','torch','mujoco'))
page.stop_timers();page.close()
''',tmp_path)

def test_capture_explains_missing_configuration_after_project_selection(tmp_path):
    Project.create(tmp_path,'empty')
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.session_page import CapturePage
app=QApplication([]);root=Path(sys.argv[1]);page=CapturePage('/no/worker','unused',root)
page.project_result({'ok':True,'result':{'project':str(root/'empty'),'name':'Empty','configuration_path':None}})
page.show();app.processEvents();page.buttons(False)
assert not page.connect_button.isEnabled()
assert '장치 설정'in page.connection_hint.text()and page.connection_hint.isVisible()
assert '장치 설정'in page.connect_button.toolTip()
page.stop_timers();page.close()
''',tmp_path)


# Capture connection ui

SCRIPT=r'''
from pathlib import Path
import sys
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication,QPushButton,QScrollArea
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([]);root=Path(sys.argv[1]);BackendJob.start=lambda *a,**k:None
w=Window('/no/worker',root/'modules',root/'workspace');w.show()
for p in w.sessions.values():p.stop_timers()
p=w.sessions['capture'];p.project={'project':str(root/'project'),'name':'test'}
p.settings.saved_recipe=root/'saved.yaml'
data={'stage':'capture_session','inputs':{'leader_device_profile':'leader'},'execution':{'device_source':'memory'}}
p.settings.recipe=lambda:dict(data,inputs=data['inputs'].copy())
sent=[];connections=[];p.client.send=lambda kind,payload=None:sent.append(kind)
def connected(path):
 connections.append(path);p.client.stage=data['stage'];p.client.running=True
p.client.connect_session=connected;p.buttons(False)
def settle():
 for _ in range(5):app.processEvents()
settle()
'''

def test_connection_only_observes_and_each_teleop_start_requires_a_click(tmp_path):
    qt(SCRIPT+r'''
assert not hasattr(p,'start_teleop_button'),'Scene Prepare must expose only three session actions'
p.connect_button.click();assert len(connections)==1 and sent==[]
p.update_progress({'session_state':'CONNECTING','teleoperation_available':True});assert not sent
p.update_progress({'session_state':'OBSERVING','teleoperation_available':True,'teleop_active':False})
assert not sent and not p.connect_button.isEnabled()
p.update_progress({'teleop_offer':dict(action='follow',request_id='first')})
assert not sent and p.connect_button.text()=='Teleop 시작'
p.connect_button.click();p.connect_button.click()
for _ in range(4):p.update_progress({'session_state':'OBSERVING','teleoperation_available':True,'teleop_active':False})
assert sent==['teleop_start'] and not p.connect_button.isEnabled()
assert '확인 중' in p.connect_button.text()
p.update_progress({'session_state':'TELEOP_ACTIVE','teleop_active':True});assert not p.connect_button.isEnabled()
p.update_progress({'session_state':'OBSERVING','teleop_active':False,'teleop_offer':dict(action='follow',request_id='second'),'error':'Stale feedback/Leader command'})
assert sent==['teleop_start'] and p.connect_button.isEnabled()
p.connect_button.click();assert sent==['teleop_start','teleop_start']and len(connections)==1
p.client.running=False;w.close();settle()
''',tmp_path)

def test_no_start_on_finish_tab_change_rejection_and_camera_only(tmp_path):
    qt(SCRIPT+r'''
for cancelled_by in ['finish','tab','rejected','client_error','camera_only']:
 p.client.running=False;p.finishing=False;p.last_progress={};w.tabs.setCurrentIndex(0);settle()
 data['stage']='scene_capture'if cancelled_by=='camera_only'else'capture_session'
 p.buttons(False);p.connect_button.click();sent.clear()
 if cancelled_by=='finish':p.client.finish=lambda:None;p.finish()
 elif cancelled_by=='tab':w.tabs.setCurrentIndex(1);settle()
 elif cancelled_by=='rejected':p.event_received({'kind':'command_ack','payload':{'status':'rejected','reason':'Device identity mismatch'}})
 elif cancelled_by=='client_error':p.client.error.emit('Connection response could not be read')
 p.update_progress({'session_state':'OBSERVING','teleoperation_available':cancelled_by!='camera_only','teleop_active':False,'capture_request_allowed':True})
 assert 'teleop_start'not in sent,(cancelled_by,sent)
 p.client.running=False
w.close();settle()
''',tmp_path)

def test_three_actions_fit_left_camera_column_and_right_sidebar_keeps_its_width(tmp_path):
    qt(SCRIPT+r'''
for size in[(1280,720),(1320,900),(1650,920),(1920,1080)]:
 w.resize(*size);settle()
 controls=[p.connect_button,p.capture_button,p.finish_button]
 assert not hasattr(p,'start_teleop_button')
 left=p.camera_area.mapTo(p,QPoint());right=left.x()+p.camera_area.width()
 assert abs(controls[0].mapTo(p,QPoint()).x()-left.x())<=2
 assert abs(controls[-1].mapTo(p,QPoint()).x()+controls[-1].width()-right)<=2
 assert max(b.width()for b in controls)-min(b.width()for b in controls)<=2
 assert all(b.visibleRegion().boundingRect().height()==b.height()for b in controls)
 sidebar=p.materials.parentWidget()
 scroll=next(area for area in p.findChildren(QScrollArea) if area.widget() is sidebar)
 margins=sidebar.layout().contentsMargins()
 assert scroll.width()==240 and p.materials.width()==sidebar.width()-margins.left()-margins.right()
p.connect_button.click()
for size in [(1320,900),(1920,1080)]:
 w.resize(*size)
 p.update_progress(dict(session_state='CONNECTING',capture_reason='wrist 카메라 준비 중 · 첫 영상 대기'))
 settle()
 assert 'wrist' in p.capture_hint.text() and p.finish_button.isEnabled()
 p.update_progress(dict(session_state='OBSERVING',capture_request_allowed=True,teleoperation_available=True,
    capture_reason='그리퍼 1.20° > 1.00° · 정지 유지 시 약 0.40초 남음',
    teleop_offer=dict(action='follow',request_id='start',notice='시작 시 토크가 꺼진 축은 최대 1° 이동할 수 있습니다.')))
 settle()
 assert '1°' in p.capture_hint.text() and '0.40초' in p.capture_hint.text()
 assert p.capture_button.isEnabled() and p.connect_button.isEnabled()
 assert all(b.visibleRegion().boundingRect().height()==b.height() for b in controls+[p.capture_hint])
p.client.running=False
w.close();settle()
''',tmp_path)


# Capture feedback ui

def test_repeated_unready_updates_do_not_toggle_capture_button(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtCore import QObject,QEvent
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');p=w.sessions['capture']
p.settings.recipe=lambda:{'execution':{'device_source':'hardware'}}
p.client.running=True;p.client.stage='capture_session'
class Changes(QObject):
 def __init__(self):super().__init__();self.states=[]
 def eventFilter(self,obj,event):
  if event.type()==QEvent.Type.EnabledChange:self.states.append(obj.isEnabled())
  return False
progress={'session_state':'OBSERVING','teleop_active':False,'capture_ready':False,'capture_reason':'wrist: stale/skew, 재촬영 필요','device_source':'hardware'}
p.update_progress(progress);watch=Changes();p.capture_button.installEventFilter(watch)
for _ in range(8):p.update_progress(progress)
assert watch.states==[],watch.states
p.client.running=False;w.close()
''',tmp_path)

def test_teleop_rejection_remains_visible_across_live_camera_updates(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');p=w.sessions['capture']
p.settings.recipe=lambda:{'execution':{'device_source':'hardware'}}
p.client.running=True;p.client.stage='capture_session'
p.event_received({'kind':'command_ack','payload':{'status':'rejected','reason':'Explicit reviewed command/follow budget required before motion; observation needs none'}})
for _ in range(5):p.update_progress({'session_state':'OBSERVING','capture_ready':False,'capture_reason':'안정된 Follower 관측을 기다립니다','device_source':'hardware'})
assert 'budget'in p.capture_hint.text()or any('budget'in label.text()and label.isVisibleTo(p)for label in p.findChildren(__import__('PyQt6.QtWidgets',fromlist=['QLabel']).QLabel))
p.client.running=False;w.close()
''',tmp_path)

def test_capture_requests_stay_available_between_slow_camera_frames_and_busy_locks(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');p=w.sessions['capture']
p.settings.recipe=lambda:{'execution':{'device_source':'hardware'}};p.client.running=True;p.client.stage='capture_session'
for ready in(False,True,False,True):
 p.update_progress({'session_state':'OBSERVING','capture_ready':ready,'capture_request_allowed':True,'capture_pending':False,'device_source':'hardware'})
 assert p.capture_button.isEnabled()
p.update_progress({'session_state':'CAPTURING','capture_request_allowed':False,'capture_pending':True})
assert not p.capture_button.isEnabled()and '캡처 중'in p.capture_button.text()
p.update_progress({'session_state':'DISCONNECTING','capture_request_allowed':False,'capture_pending':False})
assert not p.capture_button.isEnabled()
p.client.running=False;w.close()
''',tmp_path)

def test_teleop_configuration_reason_is_independent_of_capture_stability(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');p=w.sessions['capture']
p.settings.recipe=lambda:{'execution':{'device_source':'hardware'}};p.client.running=True;p.client.stage='capture_session'
p.update_progress({'session_state':'OBSERVING','teleoperation_available':False,'teleoperation_reason':'Teleoperation: 명령 변화·추종 오차 제한 검토 필요','capture_ready':True,'capture_request_allowed':True,'device_source':'hardware'})
assert not p.connect_button.isEnabled()and p.capture_button.isEnabled()
assert '제한'in p.connect_button.toolTip()
p.client.running=False;w.close()
''',tmp_path)


# Capture history removal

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

def test_history_popup_confirms_permanent_deletion_and_refreshes(project_with_captures):
    project, workspace = project_with_captures
    stored = catalog(project.root)['snapshots']
    # Same legacy sample ID in three separately registered folders.
    folders = [Path(row['path']) for row in stored]
    config_sha = sha(project.root / 'project.yaml')
    script = """
import sys, time
from pathlib import Path
from PyQt6.QtCore import QItemSelectionModel, Qt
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
assert all(not table.item(0, col).data(Qt.ItemDataRole.DecorationRole).isNull() for col in (2, 3))
assert not page.remove_captures_button.isEnabled()
assert '2건' in page.history_status.text()
page.stop_timers()
page.close()
"""
    result = subprocess.run([UI, '-B', '-c', script, str(project.root), str(workspace), sys.executable],
                            env=dict(os.environ, QT_QPA_PLATFORM='offscreen'), capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not folders[0].exists() and not folders[2].exists()
    assert folders[1].exists()
    assert not (project.root / '_removed_captures').exists()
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
    from test_qt_shell import ui_restoration_qt as qt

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
    candidate_dir.mkdir(parents=True)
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


# Capture panel layout

PROBE=r'''
from pathlib import Path
import json,os,sys
from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QColor,QPixmap
from PyQt6.QtWidgets import QApplication,QScrollArea
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob

app=QApplication([]);root=Path(sys.argv[1]);root.mkdir(exist_ok=True,parents=True)
BackendJob.start=lambda *a,**k:None
w=Window('/no/worker',root/'modules',root/'workspace');failures=[];records=[]
source=(Path.cwd()/'workbench_runs/scenes/colorblock-pickplace'
        /'input/captures/real_sim_20261130_01/capture_001')
replay=os.environ.get('R2S_LAYOUT_SCREENSHOTS')=='1'
frame=QPixmap(640,480);frame.fill(QColor(30,160,130))
def settle():
 for _ in range(5):app.processEvents()
def check(ok,reason):
 if not ok:failures.append(reason)
def fully_visible(widget):
 region=widget.visibleRegion().boundingRect()
 return widget.isVisible() and region.width()>=widget.width()-1 and region.height()>=widget.height()-1
for page in w.sessions.values():page.stop_timers()
for size in [(1650,920),(1920,1080),(1280,720)]:
 for index,name in [(0,'capture'),(1,'real_sim')]:
  w.tabs.setCurrentIndex(index);w.resize(*size);w.show();settle();p=w.sessions[name]
  if name=='real_sim':
   check(p.view_mode.currentIndex()==2,(name,size,'default must be four views'))
   p.view_mode.setCurrentIndex(2);settle()
  for camera,view in p.previews.items():
   image=QPixmap(str(source/(camera+'.png')))if replay else frame
   view.setPixmap(image)
   p.previews[camera].set_camera_status(camera.upper()+' · 저장 영상 재생'if replay else camera.upper()+' · 합성 UI 시험')
  controls=([p.connect_button,p.capture_button,p.finish_button]if name=='capture'else[p.connect_button,p.record,p.stop_button])
  p.client.timer.stop();p.client.stage='capture_session'if name=='capture'else'paired_session';p.client.running=True;p.client.send=lambda *a,**k:None
  p.update_progress({'session_state':'OBSERVING','teleop_active':False,'teleoperation_available':True,'capture_request_allowed':True,'device_source':'memory'})
  p.state.setText('저장 영상 재생 · 합성 기록 행 / 실물 연결 없음'if replay else'Qt geometry test')
  if name=='real_sim':
   assert not hasattr(p,'snapshot_table')
   p.selected_correction={'calibration_set':dict(set_id='layout',revision='r002')}
   for phase in ['recording','saving','completed']:
    p.update_progress(dict(session_state='TELEOP_ACTIVE',teleop_active=True,p2=dict(
        count=1200,dropped=1,seconds=90.8,status=phase,folder=str(root/'p2_demo'))))
    settle()
    check((w.width(),w.height())==size,(name,size,phase,'window forced larger'))
    check(all(fully_visible(b)for b in controls),(name,size,phase,'action clipped'))
    check(all(fully_visible(v) and v.height()>=90 for v in p.previews.values()),(name,size,phase,'camera clipped'))
    check(p.record.isEnabled()==(phase!='saving'),(name,size,phase,'record action'))
    records.append(dict(page=name,requested_window=list(size),phase=phase,
                        camera_heights=[v.height() for v in p.previews.values()]))
   p.client.running=False
   continue
  for count in [0,20,100]:
   p.snapshot_table.reset()
   for row in range(count):p.snapshot_table.append({'id':'ui_'+str(row),'path':str(root/('synthetic_'+str(row))),'unix_ns':1_700_000_000_000_000_000+row*1_000_000_000,'q_measured':[0.]*6,'images':{},'paired':False})
   assert not p.history_toggle.isCheckable(),'History must open a popup instead of expanding the main page'
   dialog=p.session_layout.history_dialog;dialog.close();settle()
   check(not p.snapshot_table.isVisible(),(name,size,count,'history popup must start closed'))
   collapsed=[v.height()for v in p.previews.values()]
   check(p.history_toggle.mapTo(p,QPoint()).x()>p.width()/2,(name,size,'history button must be on the right'))
   for opened in [True,False,True,False,True]:
    if opened:p.history_toggle.click()
    else:dialog.close()
    settle()
    check(dialog.isVisible()==opened and not dialog.isModal(),(name,size,count,'popup state'))
    check([v.height()for v in p.previews.values()]==collapsed,(name,size,count,'popup changed camera allocation'))
    check((w.width(),w.height())==size,(name,size,count,'window forced larger',w.width(),w.height()))
    check(all(fully_visible(b)for b in controls),(name,size,count,opened,'action clipped'))
    check(all(fully_visible(v)for v in p.previews.values()),(name,size,count,opened,'camera clipped'))
    check(all(v.height()>=90 for v in p.previews.values()),(name,size,count,opened,'camera too short'))
    if size[1]>=920:
     check(fully_visible(p.project_combo),(name,size,count,opened,'selector unnecessarily scrolled out'))
   if hasattr(p,'session_layout'):
    layout=p.session_layout
    check(isinstance(layout.page_scroll,QScrollArea),(name,'page fallback missing'))
    check(p.camera_area.height()<=layout.page_scroll.viewport().height()+2,(name,size,count,'camera exceeds live viewport'))
    check(p.snapshot_table.height()<=dialog.height(),(name,size,count,'table expands with rows'))
   else:check(False,(name,'bounded shared layout missing'))
   if count>=20:check(p.snapshot_table.verticalScrollBar().maximum()>0,(name,size,count,'table internal scroll missing'))
   if replay:
    path=root/(os.environ.get('R2S_LAYOUT_PHASE','after')+'-'+name+'-'+str(size[0])+'x'+str(size[1])+'-n'+str(count)+'.png');w.grab().save(str(path))
    dialog.grab().save(str(path.with_stem(path.stem+'-popup')))
   records.append({'page':name,'requested_window':list(size),'actual_window':[w.width(),w.height()],'rows':count,'camera_heights':[v.height()for v in p.previews.values()],
     'collapsed_camera_heights':collapsed,'camera_visible':[fully_visible(v)for v in p.previews.values()],'buttons_visible':[fully_visible(b)for b in controls],
     'table_height':p.snapshot_table.height(),'table_scroll_max':p.snapshot_table.verticalScrollBar().maximum(),
     'popup_size':[dialog.width(),dialog.height()]})
  p.client.running=False;dialog.close()
w.close();settle()
(root/(os.environ.get('R2S_LAYOUT_PHASE','after')+'-geometry.json')).write_text(json.dumps({'records':records,'failures':failures},ensure_ascii=False,indent=2))
assert not any(m in sys.modules for m in ['torch','lerobot','mujoco','isaaclab','serial'])
if os.environ.get('R2S_LAYOUT_RECORD_ONLY')!='1':assert not failures,failures[:12]
print(json.dumps({'cases':len(records),'failures':len(failures)}))
'''

def test_capture_history_respects_window_and_camera_geometry_for_all_sizes_and_row_counts(tmp_path):
    qt(PROBE,tmp_path)

def test_history_thumbnails_keep_rows_compact_at_different_image_resolutions(tmp_path):
    qt(r'''
from pathlib import Path
import sys
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor,QPixmap
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob

app=QApplication([])
root=Path(sys.argv[1])
BackendJob.start=lambda *args,**kwargs:None
images=[]
for width,height in ((640,480),(1920,1080)):
    path=root/f'{width}x{height}.png'
    pixmap=QPixmap(width,height)
    pixmap.fill(QColor('#367aa5'))
    assert pixmap.save(str(path))
    images.append(str(path))

window=Window('/no/worker',root/'modules',root/'workspace')
for page in window.sessions.values():page.stop_timers()
window.resize(1280,720)
window.show()
reason='Side 안정 시간 구간 미충족 · Wrist 흐림 또는 무늬 부족'
for index,name in ((0,'capture'),):
    window.tabs.setCurrentIndex(index)
    page=window.sessions[name]
    table=page.snapshot_table
    for row in range(10):
        table.append({'id':str(row),'q_measured':[0.]*6,'phase':'FAILED','error':reason})
    for row in range(1,10):
        table.append({'id':str(row),'phase':'REGISTERED','eligible_for_calibration':True,
                      'images':dict.fromkeys(table.cameras.values(),images[row%2])})
    page.history_toggle.click()
    app.processEvents()
    dialog=page.session_layout.history_dialog
    assert dialog.isVisible() and table.rowCount()==10
    assert table.verticalHeader().isHidden()
    heights=[table.rowHeight(row) for row in range(table.rowCount())]
    assert min(heights)>=55 and max(heights)<=70, (name,heights)
    assert table.rowAt(table.viewport().height()-1)>=5
    assert table.item(0,table.q_column+1).toolTip()==reason
    table.append(dict(id='1', stability=dict(stable=False,
        joint_span_deg={'gripper':1.32}, failed_joints=['gripper'], thresholds={'span_deg':1.})))
    assert '1.32° > 1.00°' in table.item(1,table.q_column+1).toolTip()
    # Thumbnails now use scaled decoration pixmaps. The selected record retains its full original.
    for row,width in ((1,1920),(2,640)):
        icon=table.item(row,2).data(Qt.ItemDataRole.DecorationRole)
        assert not icon.isNull() and icon.width()<=72 and icon.height()<=56
        assert QPixmap(table.rows[row]['images']['side']).width()==width
    dialog.close()
window.close()
app.processEvents()
''',tmp_path)

def test_history_zoom_keeps_same_table_selection_and_controls_and_scroll_fallback(tmp_path):
    qt(r'''
from pathlib import Path
import sys
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication,QScrollArea
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([]);root=Path(sys.argv[1]);BackendJob.start=lambda *a,**k:None
w=Window('/no/worker',root/'modules',root/'workspace');w.resize(1280,720);w.show();app.processEvents()
for index,name in [(0,'capture')]:
 w.tabs.setCurrentIndex(index);app.processEvents();p=w.sessions[name];p.client.timer.stop();layout=p.session_layout
 sent=[];p.client.stage='capture_session';p.client.send=lambda kind,payload=None,**kw:sent.append(kind);p.client.running=True
 p.update_progress({'session_state':'OBSERVING','teleop_active':False,'teleoperation_available':True,'capture_request_allowed':True,'teleop_offer':dict(action='follow',request_id='first')})
 for i in range(20):p.snapshot_table.append({'id':str(i),'path':str(root/str(i)),'q_measured':[0.]*6})
 p.history_toggle.click();app.processEvents();p.snapshot_table.selectRow(5)
 table=p.snapshot_table;before=[r.copy()for r in table.rows]
 popup=layout.history_dialog;p.history_toggle.click();app.processEvents()
 assert popup is not None,'History button must open a popup directly'
 assert layout.history_dialog is popup
 assert layout.history_dialog.isVisible() and not layout.history_dialog.isModal()
 assert p.snapshot_table is table and table.isVisible() and table.currentRow()==5
 assert all(b.isVisible()for b in [p.connect_button,p.capture_button])
 raw=b'P6\n4 3\n255\n'+bytes([30,80,190])*12
 QTimer.singleShot(0,lambda:p.show_preview('side',raw));app.processEvents()
 assert p.previews['side'].pixmap().width()==4 and p.previews['side'].pixmap().height()==3
 assert not sent,'Opening history changed live control state'
 p.capture_button.click();assert sent==['session_snapshot'];sent.clear()
 p.connect_button.click()
 assert sent==['teleop_start'];sent.clear()
 p.snapshot_table.append({'id':'live','path':str(root/'live'),'q_measured':[0.]*6})
 layout.history_dialog.close();app.processEvents()
 assert not popup.isVisible() and not table.isVisible()
 p.history_toggle.click();app.processEvents()
 assert layout.history_dialog is popup and table.isVisible()
 assert table.rows[:20]==before and table.currentRow()==5 and table.rowCount()==21
 # Existing selected-snapshot details keep their original signal target.
 import robot_learning_workbench.ui.snapshot_table as module
 seen=[]
 class Details:
  def __init__(self,row,parent,*,python):seen.append(row['id'])
  def exec(self):pass
  def deleteLater(self):pass
 original=module.ResultsDialog;module.ResultsDialog=Details
 try:table.cellDoubleClicked.emit(5,0)
 finally:module.ResultsDialog=original
 assert seen==['5']
 p.show_error('Long guidance\n'*50);app.processEvents()
 bar=layout.page_scroll.verticalScrollBar();assert bar.maximum()>0
 bar.setValue(bar.maximum());app.processEvents()
 assert p.operation_message.visibleRegion().boundingRect().bottom()>=p.operation_message.height()-2
 assert p.capture_button.visibleRegion().boundingRect().height()==p.capture_button.height()
 p.client.finish=lambda:sent.append('session_finish');p.finish_button.click();assert sent==['session_finish']
 p.finishing=False
 p.client.running=False
 p.operation_message.hide();bar.setValue(0);popup.close()
w.close();app.processEvents()
''',tmp_path)

def test_scene_prepare_diagnostic_log_opens_on_the_right_and_keeps_live_messages(tmp_path):
    qt(r'''
from pathlib import Path
import sys
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([]);root=Path(sys.argv[1]);BackendJob.start=lambda *a,**k:None
w=Window('/no/worker',root/'modules',root/'workspace');w.resize(1280,720);w.show()
for page in w.sessions.values():page.stop_timers()
for _ in range(5):app.processEvents()
p=w.sessions['capture'];sent=[];p.client.send=lambda *a,**k:sent.append(a)
assert hasattr(p,'diagnostics_button'),'Diagnostic log needs a right-hand popup button'
assert p.diagnostics_button.mapTo(p,QPoint()).x()>p.width()/2
assert not p.log.isVisible()
p.show_error('before opening')
for _ in range(5):app.processEvents()
heights=[v.height()for v in p.previews.values()]
p.diagnostics_button.click();app.processEvents()
popup=p.log.window()
assert popup is not w and popup.isVisible() and not popup.isModal()
assert [v.height()for v in p.previews.values()]==heights
p.show_error('arrived while open');assert 'arrived while open'in p.log.toPlainText()
p.history_toggle.click();app.processEvents()
assert popup.isVisible()and p.session_layout.history_dialog.isVisible()
popup.close();p.show_error('arrived while closed');p.diagnostics_button.click();app.processEvents()
assert p.log.window()is popup and 'before opening'in p.log.toPlainText()and 'arrived while closed'in p.log.toPlainText()
assert p.log.isReadOnly()and not sent
w.close();app.processEvents()
assert not popup.isVisible()and not p.session_layout.history_dialog.isVisible()
''',tmp_path)


# Capture queue ui

def test_scene_prepare_accepts_another_click_and_updates_the_same_capture_row(tmp_path):
    qt(r'''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([]);root=Path(sys.argv[1]);BackendJob.start=lambda *a,**k:None
w=Window('/no/worker',root/'modules',root/'workspace');w.show()
for p in w.sessions.values():p.stop_timers()
for index,name in[(0,'capture')]:
 w.tabs.setCurrentIndex(index);app.processEvents();p=w.sessions[name];p.client.running=True;p.client.cancel_requested=False
 p.client.stage='capture_session';sent=[];p.client.send=lambda kind,payload=None:sent.append(kind)
 p.update_progress(dict(session_state='TELEOP_ACTIVE',teleop_active=True,teleoperation_available=True,
  capture_pending=True,capture_queue_size=1,capture_queue_capacity=4,capture_request_allowed=True,capture_phase='registering'))
 assert p.capture_button.isEnabled()and '중'in p.capture_hint.text()and '추가 촬영 가능'in p.capture_hint.text()
 p.capture_button.click();assert sent==['session_snapshot']
 for phase in['REQUESTED','OBSERVED','QUEUED','RAW_SAVED','SIM_PAIR','REGISTERING','REGISTERED']:
  p.update_progress({'capture_update':dict(id='shot',command_id='command',phase=phase,path=str(root/'shot'),q_measured=[0.]*6)})
 assert p.snapshot_table.rowCount()==1 and p.rows[0]['phase']=='REGISTERED'
 p.update_progress({'capture_update':dict(id='full',command_id='rejected',phase='REQUESTED',path=None)})
 p.event_received(dict(kind='command_ack',payload=dict(command_id='rejected',status='rejected',reason='Capture queue full')))
 assert p.rows[1]['phase']=='FAILED'and 'queue full'in p.rows[1]['error']
 p.update_progress(dict(capture_queue_size=4,capture_request_allowed=False));assert not p.capture_button.isEnabled()
 p.update_progress({'capture_update':dict(id='unfinished',command_id='unfinished',phase='RAW_SAVED',path=str(root/'pending'))})
 p.client.running=False;p.ended('failed')
 assert p.rows[0]['phase']=='REGISTERED'and p.rows[2]['phase']=='FAILED'
w.close();app.processEvents()
assert not any(n in sys.modules for n in['torch','mujoco','isaaclab','lerobot','serial'])
''',tmp_path)

def test_qt_capture_click_carries_its_clock_to_actual_r03_command_storage(tmp_path):
    qt(r'''
from pathlib import Path
import json,sys,time
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.session_client import SessionClient
from robot_learning_workbench.run import _poll_commands
app=QApplication([]);root=Path(sys.argv[1])/'run';root.mkdir()
for name in['commands','acks']:(root/name).mkdir()
(root/'run.json').write_text(json.dumps(dict(request_id='request',stage='capture_session',status='running',phase='running')))
client=SessionClient('/no/worker','unused');client.timer.stop();client.running=True;client.stage='capture_session'
client.handle=dict(run_id='run',request_id='request',run_dir=str(root));updates=[];client.progress.connect(updates.append)
before=time.monotonic_ns();key=client.send('session_snapshot');after=time.monotonic_ns()
state=dict(seq=0,seen_commands=set(),command_seq=0,context={})
command,=_poll_commands(root,state,'capture_session')
assert command['command_id']==key and before<=command['payload']['requested_ns']<=after
assert command['payload']['policy']=='observation'
assert updates[0]['capture_update']['phase']=='REQUESTED'
assert not any(u.get('snapshot')for u in updates),'A click was misreported as a saved capture'
client.running=False;client.deleteLater();app.processEvents()
assert not any(n in sys.modules for n in['torch','mujoco','isaaclab','lerobot','serial'])
''',tmp_path)


# Capture request queue

def test_scene_prepare_displays_eligibility_on_save_and_history_reload(tmp_path):
    import os
    import subprocess
    import sys
    from test_qt_shell import UI

    with active_session(tmp_path,'scene_prepare') as (session,_,pending):
        result=session.store.finish(pending)
        assert result['eligible_for_calibration'] is True
        project=session.project.root

    script = """
import sys,time
from pathlib import Path
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.session_page import CapturePage

app=QApplication([])
page=CapturePage(sys.argv[3],Path(sys.argv[2])/'unused.yaml',sys.argv[2])
page.show()
page.load_project(sys.argv[1])
end=time.monotonic()+10
while len(page.rows)!=1 and time.monotonic()<end:
    app.processEvents()
    QTest.qWait(10)
page.history_toggle.click()
assert page.session_layout.history_dialog.isVisible()
table=page.snapshot_table
column=table.q_column+1
assert table.item(0,column).text()=='적격'
page.update_progress({'capture_update':{'id':'fresh','phase':'RAW_SAVED','eligible_for_calibration':True}})
assert table.item(1,column).text()=='적격'
assert page.operation_message.isVisible() and page.operation_message.text()=='적격'
page.update_progress({'snapshot':{'id':'fresh','status':'SAVED','eligible_for_calibration':False,
    'quality':['Moving or warming-up observation','wrist: blurred or textureless image'],
    'stability':{'arm_span_deg':1.846}}})
message=table.item(1,column).text()
assert message=='부적격 (사유: 팔 움직임 1.85° > 1.00°)'
assert page.operation_message.text()==message
for stability,expected in [
    ({'gripper_span_percentage_points':2.51},'그리퍼 2.51%p > 2.00%p'),
    ({'joint_span_deg':{'gripper':1.3187},'failed_joints':['gripper'],'thresholds':{'span_deg':1.}},
     '그리퍼(gripper) 1.32° > 1.00°')]:
    page.update_progress({'snapshot':{'id':'fresh','status':'SAVED','eligible_for_calibration':False,
        'quality':['Moving or warming-up observation'],'stability':stability}})
    assert expected in table.item(1,column).text() and expected in page.operation_message.text()
table.append(dict(id='damaged', eligible_for_calibration=False, quality=['Moving or warming-up observation'],
                  stability={'stable':False,'failed_joints':['elbow_flex']}))
assert '기록 불완전' in table.item(2,column).text()
table.append(dict(id='continuous', stability={'stable':False,'failed_joints':['elbow_flex'],
                 'joint_span_deg':{'elbow_flex':1.2},'thresholds':{'span_deg':1.}}))
assert 'elbow_flex 1.20° > 1.00°' in table.item(3,column).text()
page.update_progress({'q_measured':[0.]*6,'raw':{'gripper':2047}})
assert 'RAW 2047' in page.joint_labels[-1].text() and '0.00°' in page.joint_labels[-1].text()
page.stop_timers()
page.close()
"""
    result=subprocess.run([UI,'-B','-c',script,str(project),str(project.parent.parent),sys.executable],
        env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr


# Capture session ui

def test_project_selection_restores_saved_snapshots_and_clears_other_project(tmp_path):
    for name in ('one', 'two'):
        Project.create(tmp_path,name)
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');p=w.sessions['capture']
row={'id':'shot','path':str(root/'capture'),'unix_ns':1000000000,'q_measured':[0.]*6,'images':{}}
data={'project':str(root/'one'),'name':'one','snapshots':[row]}
p.project_result({'ok':True,'result':data})
assert p.rows==[row]and p.snapshot_table.rowCount()==1
p.project_result({'ok':True,'result':data})
assert p.snapshot_table.rowCount()==1
p.settings.recipe=lambda:{'stage':'scene_capture','inputs':{},'execution':{'device_source':'memory'}}
p.client.connect_session=lambda path:None
p.connect_session()
assert p.rows==[row]and p.snapshot_table.rowCount()==1
p.project_result({'ok':True,'result':{'project':str(root/'two'),'name':'two','snapshots':[]}})
assert p.rows==[]and p.snapshot_table.rowCount()==0
w.close();app.processEvents()
''',tmp_path)

def test_dedicated_capture_and_pair_tabs_follow_mockup_and_keep_sdk_out_of_qt(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace')
for size in ((1320,900),(1920,1080)):
 w.resize(*size);w.show();app.processEvents()
 p=w.sessions['capture'];w.tabs.setCurrentIndex(0);app.processEvents()
 assert p.project_combo.isVisible()and p.settings_button.isVisible()
 assert set(p.previews)=={'side','wrist'}
 p.history_toggle.click();app.processEvents()
 assert p.snapshot_table.isVisible()and len(p.joint_labels)==6
 p.session_layout.history_dialog.close();app.processEvents()
 assert not p.connect_button.isEnabled()and not p.capture_button.isEnabled()
 assert not hasattr(p,'disconnect_button')and not hasattr(p,'stop_teleop_button')
 assert [b.text()for b in(p.connect_button,p.capture_button,p.finish_button)]==['로봇 연결 · Teleop','캡처','종료']
 assert not hasattr(p,'start_teleop_button')
 assert not p.finish_button.isEnabled()
 assert p.width()<=size[0]and p.height()<size[1]
w.close();app.processEvents();assert not w.isVisible()
assert not any(m in sys.modules for m in ('torch','lerobot','isaaclab','mujoco','serial'))
''',tmp_path)

def test_session_identity_controls_and_hidden_pending_activation_are_locked(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication,QInputDialog
from robot_learning_workbench.ui.app import Window
app=QApplication([]);w=Window('/no/worker',Path(sys.argv[1])/'modules',Path(sys.argv[1])/'workspace');w.show();app.processEvents();p=w.sessions['capture']
p.client.running=True;p.client.stage='capture_session';p.last_progress={'teleop_active':False};sent=[];p.send=lambda kind,payload=None:sent.append(kind);p.buttons(True)
assert not p.settings.configuration.isEnabled()and all(not b.isEnabled()for b in p.project_buttons)
QInputDialog.getText=lambda *a:(_ for _ in()).throw(AssertionError('Must not open Project editor while connected'))
p.new_project();assert p.project is None
w.tabs.setCurrentIndex(1);app.processEvents();assert 'teleop_stop'in sent
p.client.running=False;w.close();app.processEvents()
''',tmp_path)


# Deferred pair diagnostics

def pair_fixture(tmp_path):
    root=tmp_path/'capture';root.mkdir()
    rgb=np.arange(12*16*3,dtype=np.uint8).reshape(12,16,3)
    sim=np.roll(rgb,1,axis=1)
    files={}
    for n in('side','wrist'):
        path=root/(n+'.png');Image.fromarray(rgb).save(path);files[path.name]=file_sha256(path)
    atomic_json(root/'metadata.json',dict(files=files,images=[dict(camera=n,path=n+'.png')for n in('side','wrist')]))
    pending=dict(sample=dict(q_measured=[0.]*6,timestamp_ns=1),quality=[])
    rendered=dict(images=dict.fromkeys(('side','wrist'),sim),measured_q_rad=[0.]*6,applied_sim_joint_rad=[0.]*6,scene_identity={'manifest_sha256':'a'*64})
    pairs.write_pair(root,dict(project_id='test',snapshots=[dict(path='.')]),pending,rendered,diagnostics=False)
    return root,rgb,sim

def test_details_generate_comparisons_on_demand_and_release_temporary_files(tmp_path):
    from test_qt_shell import ui_restoration_qt as qt
    root,_,_=pair_fixture(tmp_path)
    originals={str(p.relative_to(root)):file_sha256(p)for p in root.rglob('*')if p.is_file()}
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QPushButton
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.session_results import ResultsDialog
app=QApplication([])
root=Path(sys.argv[1])/'capture'
dialog=ResultsDialog({'path':str(root),'id':'synthetic'})
dialog.show();app.processEvents()
button=next(b for b in dialog.findChildren(QPushButton)if b.text().startswith('비교 이미지 생성'))
initial=dialog.selection.count()
folder=Path(dialog.comparison_temporary.path())
assert not list(folder.rglob('*.png'))
button.click()
assert not button.isEnabled()
for _ in range(500):
    if dialog.selection.count()==initial+6:break
    QTest.qWait(10)
assert dialog.selection.count()==initial+6 and not button.isEnabled()
assert {str(p.relative_to(folder)) for p in folder.rglob('*.png')} == {
    f'{camera}/{view}.png' for camera in ('side','wrist')
    for view in ('side_by_side','overlay','diff')}
dialog.selection.setCurrentIndex(initial+1);app.processEvents()
dialog.close();app.processEvents()
assert not folder.exists()
''',tmp_path)
    assert originals=={str(p.relative_to(root)):file_sha256(p)for p in root.rglob('*')if p.is_file()}


# Robot rig selection

def test_final_rig_combo_retains_version_and_uncalibrated_tooltip(tmp_path):
    from test_qt_shell import UI
    code='''
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.scene_inputs import SceneInputs
app=QApplication([]);panel=SceneInputs('.');events=[]
panel.robotRigRequested.connect(events.append)
panel.load({'project':None,'inputs':[],'notes':'','robot_variants':[
 {'name':'SO-ARM101 + Wrist Camera','label':'SO-ARM101 + Wrist Camera',
  'version':'v006','rig':'rig.yaml','mount_status':'estimated',
  'calibration_status':'uncalibrated'}]})
assert not events
assert panel.robot_variant.itemText(1)=='SO-ARM101 + Wrist Camera'
tip=panel.robot_variant.itemData(1,Qt.ItemDataRole.ToolTipRole)
assert all(value in tip for value in ['v006','estimated','uncalibrated']),tip
panel.close()
'''
    process=subprocess.run([UI,'-B','-c',code],
        env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=20)
    assert process.returncode==0,process.stdout+process.stderr

def test_real_qt_robot_combo_emits_explicit_selection_only_and_preserves_saved_notes(tmp_path):
    from test_qt_shell import UI
    code='''
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QComboBox
from robot_learning_workbench.ui.scene_inputs import SceneInputs
import sys
app=QApplication([]);panel=SceneInputs(sys.argv[1]);events=[];saved=[]
assert isinstance(panel.robot_variant,QComboBox)
panel.robotRigRequested.connect(events.append)
panel.saveRequested.connect(lambda files,text:saved.append((files,text)))
rig=str(Path(sys.argv[1])/'robot_rigs/camera/v001/rig.yaml')
original='My original Memo\\r\\nDo not change Capture or Camera Calibration.\\r\\n'
data={'project':str(Path(sys.argv[1])/'scenes/one'),'inputs':[],'notes':original,'notes_saved':True,
 'robot_variants':[{'name':'SO-ARM101','rig':None,'path':None},
  {'name':'SO-ARM101 + Wrist Camera','rig':rig,'path':'variant.urdf','mount_status':'estimated','calibration_status':'uncalibrated'}],
 'robot_rig':{'path':'../../robot_rigs/camera/v001/rig.yaml','sha256':'a'*64}}
panel.load(data);app.processEvents()
assert not events,'Loading a Scene cannot trigger a write or selection action'
assert panel.robot_variant.count()==2
assert panel.robot_variant.currentText()=='SO-ARM101 + Wrist Camera'
panel.robot_variant.setCurrentIndex(0);app.processEvents()
assert events==[''],events
panel.robot_variant.setCurrentIndex(1);app.processEvents()
assert events==['',rig],events
panel.load(dict(data,robot_rig=None));app.processEvents()
assert panel.robot_variant.currentIndex()==0 and events==['',rig]
panel.load(dict(data,robot_variants=[]));app.processEvents()
assert '확인 필요'in panel.robot_variant.currentText()
assert panel.robot_variant.currentData()==rig and events==['',rig]
assert panel.note_text()==original and not panel.has_unsaved_materials() and not saved
assert not any(n in sys.modules for n in ['torch','mujoco','isaaclab','lerobot'])
panel.close()
'''
    process=subprocess.run([UI,'-B','-c',code,str(tmp_path)],
        env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=20)
    assert process.returncode==0,process.stdout+process.stderr


# Scene note template

def test_scene_notes_start_with_editable_template_and_preserve_saved_text(tmp_path):
    code='''
import sys
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.scene_inputs import SceneInputs
app=QApplication([]);panel=SceneInputs('.')
assert not panel.notes.toPlainText()
assert '자유롭게'in panel.notes.placeholderText()
panel.load(dict(notes='',notes_saved=False))
assert not panel.notes.toPlainText()
assert '별도 필수 치수 입력은 없습니다'in panel.notes.placeholderText()
panel.load(dict(notes='My measured scene',notes_saved=True))
assert panel.notes.toPlainText()=='My measured scene'
panel.load(dict(notes='',notes_saved=True))
assert not panel.notes.toPlainText()
original='Line one\\r\\n日本語 💜\\r\\n'
saved=[];panel.saveRequested.connect(lambda files,text:saved.append(text))
panel.load(dict(project=sys.argv[1],notes=original,notes_saved=True))
assert panel.note_text()==original and not panel.has_unsaved_materials()
assert not saved
panel.notes.setPlainText('edited text')
assert not saved
QTest.qWait(800)
assert saved==['edited text'],repr(saved)
'''
    result=subprocess.run([UI,'-B','-c',code,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stdout+result.stderr


# Scene prepare autosave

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


# Studio redesign

def test_scene_make_autosaves_then_opens_and_preserves_failed_draft(tmp_path):
    Project.create(tmp_path/'scenes','test')
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.session_page import CapturePage
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
BackendJob.start=lambda *_a,**_kw:None
root=Path(sys.argv[1])
page=CapturePage('/no/worker','modules',root)
record={'project':str(root/'scenes/test'),'name':'test','notes':'old'}
page.project_result({'ok':True,'result':record})
calls=[]
page.job.start=lambda op,**args: calls.append((op,args))
page.materials.open_reconstruction=lambda:calls.append('open')
page.notes.setPlainText('new')
page.materials.pending.append({'path':str(root/'sample.png'),'role':'scene_photo'})
page.materials.reconstruct.click()
assert len(calls)==1 and calls[0][0]=='session_materials'
assert calls[0][1]['notes']=='new' and calls[0][1]['files'][0]['role']=='scene_photo'
page.materials.reconstruct.click()
assert len(calls)==1
page.project_result({'ok':False,'error':{'message':'read-only fixture'}})
assert len(calls)==1 and page.materials.pending and page.notes.toPlainText()=='new'
page.materials.reconstruct.click()
page.project_result({'ok':True,'result':dict(record,notes='new')})
assert len(calls)==3 and calls[-1]=='open' and not page.materials.has_unsaved_materials()
page.materials.reconstruct.click()
assert calls[-2:]==['open','open']
page.close()
''',tmp_path)


def test_capture_single_start_auto_follow_and_stop(tmp_path):
    qt(SCRIPT+r'''
p.connect_button.click()
b=p.connect_button
def status(state, action=None, token=None):
 p.update_progress(dict(session_state=state, teleoperation_available=True, teleop_active=state=='TELEOP_ACTIVE',
   capture_request_allowed=state!='ALIGNING',teleop_offer=dict(action=action,request_id=token) if action else None))
 settle()
status('OBSERVING','move','slow')
assert not sent and b.text()=='Teleop 시작'
assert 'Follower가 Leader 자세로 천천히 이동한 뒤 자동으로 추종합니다' in p.capture_hint.text()
b.click();b.click()
assert sent==['teleop_start']
status('ALIGNING')
assert b.text()=='이동 중 · 정지' and not p.capture_button.isEnabled()
b.click()
assert sent[-1]=='teleop_stop'
status('OBSERVING','move','again')
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
QTest.mousePress(b,Qt.MouseButton.LeftButton)
status('OBSERVING','move','rotated')
QTest.mouseRelease(b,Qt.MouseButton.LeftButton)
assert not b.isDown() and len(sent)==2, 'unchanged label cannot approve a replacement token'
b.click()
status('ALIGNING')
status('ALIGNING','follow','ready')
assert b.text()=='이동 중 · 정지' and not p.capture_button.isEnabled()
status('TELEOP_ACTIVE')
assert b.text()=='Teleop 활성' and p.capture_button.isEnabled()
assert sent==['teleop_start','teleop_stop','teleop_start']
assert not b.isEnabled() and p.finish_button.isEnabled()
p.client.running=False
w.close()
''',tmp_path)
