"""Qt real sim contracts and regressions."""


from test_qt_shell import ui_restoration_qt as qt


# Device effective calibration

def test_real_sim_qt_shows_and_toggles_device_profile(tmp_path):
    from test_qt_shell import ui_restoration_qt as qt

    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app=QApplication([])
page=RealSimPage('/no/worker','modules',Path(sys.argv[1]))
sent=[]
page.template={'stage':'paired_session'}
page.selected_correction={'available':False, 'calibration_set':dict(set_id='abcdefgh', revision='r07')}
page.buttons()
assert 'abcdefgh/r07' in page.correction_status.text()
page.client.running=True
page.client.send=lambda kind,payload=None:sent.append((kind,payload))
page.update_progress({'session_state':'TELEOP_ACTIVE','teleop_active':True,
                      'joint_correction':{'available':True,'enabled':True,'name':'P2'}})
assert page.correction_toggle.isEnabled() and page.correction_toggle.isChecked()
assert 'P2' in page.correction_status.text()
assert 'abcdefgh/r07' in page.correction_status.text()
assert 'Teleop 명령 미적용' in page.correction_status.text()
page.correction_toggle.click()
assert sent==[('sim_joint_correction',{'enabled':False})]
page.update_progress({'joint_correction':{'available':True,'enabled':False,'name':'P2'}})
assert not page.correction_toggle.isChecked() and '꺼짐' in page.correction_status.text()
page.client.running=False
''',tmp_path)


# Live camera layout

def test_opening_ui_does_not_create_unused_pipeline_output_folders(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);workspace=root/'workspace';w=Window('/no/worker',root/'modules',workspace)
assert not workspace.exists()
from real2sim_builder.ui import Window as BuilderWindow
scenes = root/'scenes'
builder = BuilderWindow(scenes)
assert not scenes.exists()
from real2sim_builder.project import Project
import shutil
project = Project.create(scenes, 'Scene')
builder.refresh()
builder.list.setCurrentRow(0)
assert builder.project.root == project.root
shutil.rmtree(scenes)
builder.poll()
assert builder.project is None and not scenes.exists()
assert not builder.name.text() and builder.input_table.rowCount() == 0
builder.close()
w.close();app.processEvents()
''',tmp_path)

def test_both_live_pages_show_all_four_corners_without_cropping_or_stretching(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtGui import QColor,QPainter,QPixmap
from PyQt6.QtWidgets import QApplication,QWidget
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
BackendJob.start=lambda *a,**k:None
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace')
frame=QPixmap(640,480);frame.fill(QColor(31,189,123));painter=QPainter(frame)
corners=[(0,0,QColor('red')),(608,0,QColor('yellow')),
         (0,448,QColor('blue')),(608,448,QColor('magenta'))]
for x,y,color in corners:painter.fillRect(x,y,32,32,color)
painter.end();original=frame.toImage()
for page in w.sessions.values():page.stop_timers()
for width,height in[(1650,920),(1920,1080),(1280,720)]:
 for index,name in[(0,'capture'),(1,'real_sim')]:
  w.tabs.setCurrentIndex(index);w.resize(width,height);w.show();app.processEvents();page=w.sessions[name]
  for view in page.previews.values():view.setPixmap(frame)
  modes=[None]if name=='capture'else[2,0,1]
  for mode in modes:
   if mode is not None:page.view_mode.setCurrentIndex(mode)
   app.processEvents()
   for camera,view in page.previews.items():
    if not view.isVisible():continue
    # The camera label is a child widget over the top-left pixels. Check both layers.
    assert view.hud.isVisible() and view.title in view.hud.text()
    composite=view.grab().toImage()
    frame_layer=QPixmap(view.size())
    view.render(frame_layer,flags=QWidget.RenderFlag.DrawWindowBackground)
    image=frame_layer.toImage()
    hud=view.hud.geometry()
    assert composite.copy(hud)!=image.copy(hud), 'Camera label must be painted over the frame'
    scale=min(view.width()/640,view.height()/480)
    left=(view.width()-640*scale)/2;top=(view.height()-480*scale)/2
    for x,y,color in corners:
     px=round(left+(x+16)*scale);py=round(top+(y+16)*scale)
     assert image.pixelColor(px,py)==color,('Cropped live corner',name,camera,width,height,mode,x,y,view.size())
     if not hud.contains(px,py):assert composite.pixelColor(px,py)==color
    assert view.pixmap().toImage()==original, 'Display must preserve the complete 640x480 source'
w.close();app.processEvents()
assert not any(n in sys.modules for n in['torch','mujoco','isaaclab','lerobot','serial'])
''',tmp_path)

def test_scene_prepare_keeps_capture_history_accessible_without_shrinking_live_images(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');w.resize(1320,900);w.show();app.processEvents();p=w.sessions['capture']
assert all(v.height()>=300 for v in p.previews.values())
assert not p.snapshot_table.isVisible()
p.history_toggle.click();app.processEvents();assert p.snapshot_table.isVisible()
p.history_toggle.click();app.processEvents();assert all(v.height()>=300 for v in p.previews.values())
w.close();app.processEvents()
''',tmp_path)

def test_real_sim_can_compare_either_sensor_large_or_all_four_without_reconnecting(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');w.tabs.setCurrentIndex(1);w.resize(1320,900);w.show();app.processEvents()
p=w.sessions['real_sim'];calls=[];p.client.send=lambda *a,**k:calls.append((a,k));identities={k:id(v)for k,v in p.previews.items()}
for index,expected in [(0,{'side','sim_side'}),(1,{'wrist','sim_wrist'}),(2,set(p.previews))]:
 p.view_mode.setCurrentIndex(index);app.processEvents()
 assert {k for k,v in p.previews.items()if v.isVisible()}==expected
 assert {k:id(v)for k,v in p.previews.items()}==identities
 assert w.width()==1320 and w.height()==900
 if index!=2:assert all(p.previews[k].height()>=300 for k in expected)
assert not calls
w.close();app.processEvents()
''',tmp_path)

def test_live_image_expands_without_changing_recorded_frame_or_session(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtCore import QPoint,Qt,QTimer
from PyQt6.QtGui import QColor,QPixmap
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication,QDialog
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');w.show();app.processEvents()
page=w.sessions['capture'];view=page.previews['side'];frame=QPixmap(640,480);frame.fill(QColor('green'));view.setPixmap(frame);calls=[]
page.client.send=lambda *a,**k:calls.append((a,k));observed=[]
def inspect():
 dialogs=[d for d in QApplication.topLevelWidgets()if isinstance(d,QDialog)and d.isVisible()]
 assert len(dialogs)==1, 'Double click must open an enlarged camera view'
 dialog=dialogs[0];assert dialog.width()>=800 and dialog.height()>=600
 observed.append(dialog.size())
 dialog.accept()
QTimer.singleShot(50,inspect)
QTest.mouseDClick(view,Qt.MouseButton.LeftButton,pos=QPoint(view.width()//2,view.height()//2))
app.processEvents();assert observed, 'Double click did not open an enlarged camera view'
assert not calls, 'Enlarging an image must not stop or reconnect Teleop'
assert view.pixmap().size()==frame.size()
w.close();app.processEvents()
''',tmp_path)

def test_capture_ui_shows_save_phase_and_distinguishes_stopped_teleop(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace')
for name in ('capture',):
 page=w.sessions[name];page.client.running=True;page.client.timer.stop();page.client.send=lambda *a,**k:None
 page.update_progress({'session_state':'CAPTURING','capture_pending':True,'capture_phase':'finish','capture_elapsed_s':1.25,'teleop_active':True})
 assert '등록' in page.capture_hint.text() and '1.2' in page.capture_hint.text(),page.capture_hint.text()
 page.update_progress({'teleop_active':False})
 assert 'Teleop 중지' in page.capture_hint.text(),page.capture_hint.text()
 page.update_progress({'session_state':'TELEOP_ACTIVE','capture_pending':False,'capture_phase':None,'teleop_active':True})
 assert '등록' not in page.capture_hint.text() and 'Teleop 중지' not in page.capture_hint.text()
 page.client.running=False
w.close();app.processEvents()
''',tmp_path)


# Native only execution

def test_real_sim_ui_never_switches_to_another_engine_automatically(tmp_path):
    from test_qt_shell import ui_restoration_qt as qt
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app=QApplication([]);root=Path(sys.argv[1])
RealSimPage.refresh_scenes=lambda *args,**kwargs:None
p=RealSimPage('/no/worker',[],root);p.stop_timers();calls=[]
p.job.start=lambda *args,**kwargs:calls.append((args,kwargs))
p.engine.blockSignals(True);p.engine.setCurrentIndex(p.engine.findData('isaaclab'));p.engine.blockSignals(False)
row={'project':str(root),'scene':str(root/'exports/native/scene.json'),'engines':['mujoco'],'engine_config':{'mujoco':'configuration/pose.json'}}
p.scene_combo.blockSignals(True);p.scene_combo.addItem('Synthetic native',row);p.scene_combo.blockSignals(False)
p.load_selected()
assert p.engine.currentData()=='isaaclab'and not calls and p.template is None
assert not p.connect_button.isEnabled()and '직접 선택'in p.capture_hint.text()
p.engine.setCurrentIndex(p.engine.findData('mujoco'))
assert len(calls)==1 and calls[0][1]['engine']=='mujoco'
p.close();app.processEvents()
''',tmp_path)


# Real sim page

def test_real_sim_defaults_to_latest_and_preserves_explicit_revision(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app = QApplication([])
root = Path(sys.argv[1])
RealSimPage.refresh_scenes = lambda *args, **kwargs: None
RealSimPage.load_selected = lambda *args: None
def page():
    widget = RealSimPage('/no/worker', [], root)
    widget.stop_timers()
    return widget
def catalog(*rows):
    return {'ok': True, 'result': {'scenes': rows}}
def revision(name):
    scene = root / name / 'scene.json'
    scene.parent.mkdir()
    scene.write_text('{}')
    return dict(name='Example', project=str(root), project_id='p', scene_id='s', engines=['mujoco'],
                scene=str(scene), manifest_sha256=name, revision=name, last_registered='v2')
old, latest = revision('v1'), revision('v2')
p = page()
p.loaded(catalog(old, latest))
assert p.scene_combo.currentData()['revision'] == 'v2'
p.scene_combo.setCurrentIndex(0)
p.loaded(catalog(latest, old))
assert p.scene_combo.currentData()['revision'] == 'v1'
p.loaded(catalog(dict(old, manifest_sha256='replaced'), latest))
assert p.scene_combo.currentIndex() == -1
p.close()
Path(latest['scene']).unlink()
p = page()
p.loaded(catalog(old, latest))
assert p.scene_combo.count() == 1 and p.scene_combo.currentIndex() == -1
p.close()
''', tmp_path)


def test_real_sim_has_scene_engine_and_combined_teleop_record_stop_without_authoring(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication,QPushButton,QPlainTextEdit
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');w.tabs.setCurrentIndex(1);w.show();app.processEvents();p=w.sessions['real_sim']
assert set(p.previews)=={'side','wrist','sim_side','sim_wrist'}
assert p.engine.count()==2 and p.scene_combo.isVisible()
assert p.connect_button.text()=='Real/Sim 연결 · Teleop'and p.record.text()=='녹화 시작' and '연결 해제' in p.stop_button.text()
assert not hasattr(p, 'snapshot_table') and not hasattr(p, 'capture_button') and not hasattr(p,'history_toggle')
assert not hasattr(p,'candidate_combo')and not hasattr(p,'materials')and not hasattr(p,'settings')and not hasattr(p,'start_teleop_button')
texts=[b.text()for b in p.findChildren(QPushButton)]
assert not any('Teleoperation'in text or 'Input Data'in text or 'Scene 자료'in text for text in texts)
assert not any(m in sys.modules for m in('torch','lerobot','isaaclab','mujoco','serial'))
w.close();app.processEvents()
''',tmp_path)

def test_real_sim_offline_preview_requires_explicit_decision_and_refreshes_revision(tmp_path):
    qt("""
from pathlib import Path
import sys
from hashlib import sha256
from unittest.mock import patch
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication,QFileDialog,QPushButton,QComboBox
from PyQt6.QtGui import QPixmap,QColor
from robot_learning_workbench.ui.real_sim_page import RealSimPage
from robot_learning_workbench.ui.operations import read_only_operation

app=QApplication([])
root=Path(sys.argv[1])
page=RealSimPage('/no/worker',[],root)
page.stop_timers()
calls=[]
page.job.start=lambda operation,**kwargs:calls.append((operation,kwargs))
(root/'project.yaml').write_text('{}')
def scene(revision):
    path=root/'exports'/revision/'scene.json'
    path.parent.mkdir(parents=True)
    path.write_text('{}')
    return dict(name='Example',project=str(root),project_id='unit',revision=revision,
                scene=str(path),engines=['mujoco'])
initial,final=scene('initial'),scene('refined')
folder=root/'recordings'/'take-1'
folder.mkdir(parents=True)
sheet=folder/'preview.png'
pix=QPixmap(240,144);pix.fill(QColor('green'));assert pix.save(str(sheet))
review=dict(attempt='abc',report_sha256='2'*64,sheet_sha256=sha256(sheet.read_bytes()).hexdigest())
preview=dict(review,sheet=str(sheet),models=['vision-a','vision-b'])
page.loaded(dict(ok=True,result=dict(scenes=[initial])))
page.p2_selection.setCurrentIndex(1)
page.buttons()
assert not page.refit_button.isEnabled()
with patch.object(QFileDialog,'getExistingDirectory',return_value=str(folder)):
    page.choose_folder.click()
args=dict(project=str(root),scene=initial['scene'],recording=str(folder))
seen=[]
def select(label):
    dialog=app.activeModalWidget()
    models=dialog.findChild(QComboBox)
    models.setCurrentIndex(1)
    buttons={b.text(): b for b in dialog.findChildren(QPushButton)}
    seen.append((buttons['취소'].isDefault(),buttons['비교 이미지 1장 전송 후 정밀 정합'].isEnabled()))
    buttons[label].click()

for choice in ('취소','로컬 정합만 진행','비교 이미지 1장 전송 후 정밀 정합'):
    calls.clear()
    page.refit_button.click()
    assert calls==[('session_refine_preview',args)] and not page.refit_button.isEnabled()
    QTimer.singleShot(0,lambda:select(choice))
    page.job.finished.emit(dict(ok=True,result=dict(preview,models=[] if choice=='로컬 정합만 진행' else preview['models'])))
    if choice=='취소':
        assert len(calls)==1 and not page.refining and not sheet.exists()
        assert pix.save(str(sheet))
        continue
    model=None if choice=='로컬 정합만 진행' else 'vision-b'
    assert calls[-1]==('session_refine_scene',dict(args,model=model,**review))
    assert not read_only_operation(*calls[-1])
    if model is None:
        page.job.finished.emit(dict(ok=True,result=dict(status='NEEDS_POSES',reason='서로 다른 자세 부족')))
        assert page.scene_combo.currentData()==initial and '자세 부족' in page.operation_message.text()
    else:
        page.job.finished.emit(dict(ok=True,result=dict(status='PUBLISHED',scene=final['scene'])))
        assert calls[-1][0]=='session_execution_scenes'
        page.job.finished.emit(dict(ok=True,result=dict(scenes=[initial,final])))
        assert page.scene_combo.currentData()==final and page.p2_selection.currentData() is None
        assert not page.client.active() and not page.refit_button.isEnabled()
assert seen==[(True,True),(True,False),(True,True)]
page.close()
""",tmp_path)


def test_real_sim_rejects_preview_changed_before_display(tmp_path):
    qt("""
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app=QApplication([])
root=Path(sys.argv[1])
page=RealSimPage('/no/worker',[],root)
page.stop_timers()
sheet=root/'changed.png'
sheet.write_bytes(b'changed')
calls=[]
page.job.start=lambda operation,**kwargs:calls.append(operation)
page.refining='session_refine_preview'
page.loaded(dict(ok=True,result=dict(sheet=str(sheet),sheet_sha256='0'*64)))
assert not calls and not page.refining and '비교 이미지' in page.operation_message.text()
page.close()
""",tmp_path)


def test_stop_during_preparation_does_not_start_a_late_session(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.session_client import SessionClient
app=QApplication([]);client=SessionClient('/no/worker','modules');calls=[];terminal=[]
client.job.start=lambda *a,**k:calls.append((a,k));client.terminal.connect(terminal.append)
client.path='pending.yaml';client.busy=True;client.phase='prepare';client.cancel()
client.done({'ok':True,'result':{'runnable':True,'recipe_sha256':'a'*64,'prepared_sha256':'b'*64}})
assert not calls and terminal==['cancelled']and not client.active()
client.timer.stop()
''',tmp_path)

def test_reopening_studio_reuses_a_closed_real_sim_session_name_with_no_captures(tmp_path):
    qt('''
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication
from robot_learning_workbench import run
from robot_learning_workbench.recipe import read_recipe
from robot_learning_workbench.ui.real_sim_page import RealSimPage

app = QApplication([])
workspace = Path(sys.argv[1])
started = []

def open_page():
    page = RealSimPage('/no/worker', [], workspace)
    page.stop_timers()
    page.template = {
        'schema_version': 1, 'stage': 'paired_session', 'engine': 'mujoco',
        'inputs': {key: str(workspace / 'inputs' / (key + '.json')) for key in (
            'project', 'scene', 'engine_config', 'device_profile',
            'calibration_profile', 'camera_config', 'robot_model')},
        'execution': {'device_source': 'memory'},
    }

    def start(path):
        recipe = read_recipe(path)
        output = Path(recipe.spec.output['directory'])
        request = run.StartRequest(f'connection-{len(started)}', path, recipe.sha256,
                                   recipe.spec.stage, output)
        handle = run.start(request)
        started.append((path, output, handle))
        page.client.phase = 'start'
        page.client.done(dict(ok=True, result=dict(run_id=handle.run_id, request_id=handle.request_id,
                                                   run_dir=str(handle.run_dir), output_path=str(output))))
        run._atomic(handle.run_dir/'prepared.json', {'stage': 'paired_session', 'saved_yaml': {'recipe': path.read_text()}})

    scene = Path(page.template['inputs']['scene'])
    scene.parent.mkdir(exist_ok=True)
    scene.touch()
    page.scene_combo.blockSignals(True)
    page.scene_combo.addItem('Test Scene', {'scene': str(scene)})
    page.scene_combo.blockSignals(False)
    page.client.connect_session = start
    return page

real_popen = subprocess.Popen
def spawn(args, *positional, **kwargs):
    if '--monitor' in args:
        return object()
    return real_popen(args, *positional, **kwargs)

with patch.object(run.subprocess, 'Popen', side_effect=spawn):
    first = open_page()
    first.connect_session()
    assert started, first.operation_message.text()
    recipe, output, handle = started[0]
    reservation, = output.parent.glob('.workbench-output-*.json')
    assert json.loads(reservation.read_bytes())['run_id'] == handle.run_id
    run._status(handle.run_dir, 'cancelled', 'terminal', worker_identity={'pid':123},
                attempt_summary={'saved':False})
    run._atomic(handle.run_dir/'process_exit.json', {'pid':123, 'exit_code':0})
    first.client.poll()
    first.close()
    assert not any(path.exists() for path in (recipe, output, reservation, handle.run_dir))

    second = open_page()
    second.connect_session()
    assert len(started) == 2, second.operation_message.text()
    assert started[1][1] == output
    assert json.loads(reservation.read_bytes())['run_id'] == started[1][2].run_id != handle.run_id
    assert not handle.run_dir.exists()
    second.close()
''',tmp_path)

def test_stop_while_start_reply_is_pending_cancels_the_claimed_worker(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.session_client import SessionClient
app=QApplication([]);client=SessionClient('/no/worker','modules');sent=[];client.send=lambda kind,payload=None:sent.append(kind)
client.busy=True;client.phase='start';client.cancel();client.done({'ok':True,'result':{'run_id':'owned'}})
assert sent==['cancel']and client.running
client.running=False;client.timer.stop()
''',tmp_path)

def test_native_pose_and_physics_status_remain_distinct(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app=QApplication([]);p=RealSimPage('/no/worker',[],Path(sys.argv[1]));p.catalog_timer.stop();p.client.timer.stop()
simulation={'applied_sim_joint_rad':[0.]*6,'sim_joint_delta_rad':[0.]*6,'physics_steps':0,'state_application':'native_measured_joint_state'}
p.update_progress({'session_state':'OBSERVING','simulation':simulation})
assert 'Native Pose'in p.simulated.text()and '물체 배치 고정'in p.simulated.text()
simulation={**simulation,'state_application':'native_effective_kinematic_state'}
p.update_progress({'session_state':'OBSERVING','simulation':simulation})
assert 'Native Pose'in p.simulated.text()and '물체 배치 고정'in p.simulated.text()
simulation={**simulation,'physics_steps':10,'state_application':'native_physics_joint_target'}
p.update_progress({'session_state':'OBSERVING','simulation':simulation})
assert 'Native Physics'in p.simulated.text()and '물체 배치 고정'not in p.simulated.text()
p.close();app.processEvents()
''',tmp_path)


# Studio redesign

def test_viewport_hud_keeps_full_rgb_and_realign_uses_recording(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor,QPixmap,QPainter
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
from robot_learning_workbench.ui.theme import apply_style
app=QApplication([])
root=Path(sys.argv[1]);page=RealSimPage('/no/worker','modules',root)
apply_style(page);page.resize(1100,720);page.show();app.processEvents()
assert set(page.previews)=={'side','sim_side','wrist','sim_wrist'}
page.view_mode.setCurrentIndex(0);app.processEvents()
assert not page.previews['wrist'].isVisible()
view=page.previews['side']
assert view.hud.parent() is view and 'REAL SIDE' in view.hud.text()
pix=QPixmap(640,480);pix.fill(QColor('red'))
painter=QPainter(pix);painter.fillRect(0,470,640,10,QColor('lime'));painter.end()
view.setPixmap(pix);app.processEvents()
result=view.grab().toImage()
size=pix.size().scaled(view.size(),Qt.AspectRatioMode.KeepAspectRatio)
assert view.hud.x()==(view.width()-size.width())//2+4
assert view.hud.y()==(view.height()-size.height())//2+4
bottom=(view.height()+size.height())//2-3
assert result.pixelColor(view.width()//2,bottom).green()>200
assert page.session_layout.actions.count()==3
assert page.refit_button.isVisible() and page.choose_folder.isVisible()
assert not page.refit_button.isEnabled()
page.stop_timers();page.close()
''',tmp_path)


def test_p2_selection_and_recording_use_one_existing_session(tmp_path):
    qt("""
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app=QApplication([])
root=Path(sys.argv[1])
page=RealSimPage('/no/worker','modules',root)
page.refresh_scenes=lambda *args:None
calls=[]
page.job.start=lambda op,**values:calls.append((op,values))
for name in ('project.yaml','scene.json','manifest.json'):
    (root/name).write_text('{}')
row=dict(scene=str(root/'scene.json'),project=str(root),name='scene',project_id='unit',revision='r1',engines=['mujoco'])
options=[dict(path=str(root/name),label=name,p2=bool(i)) for i,name in enumerate(('new joint','approved'))]
page.loaded(dict(ok=True,result=dict(scenes=[row],calibration_options=options)))
page.calibration.setCurrentIndex(1)
page.p2_selection.setCurrentIndex(1)
assert calls[-1][1]['calibration_configuration']==options[0]['path'] and calls[-1][1]['enabled'] is False
page.p2_selection.setCurrentIndex(2)
assert calls[-1][1]['p2_configuration']==options[1]['path']
page.p2_selection.setCurrentIndex(1)
page.populate_calibrations(options)
assert page.p2_selection.currentData() is False and page.calibration.currentData()==options[0]['path']
page.template={'stage':'paired_session'}
page.selected_correction={'available':False,'calibration_set':dict(set_id='abcdefgh', revision='r07')}
page.client.running=True
sent=[]
page.client.send=lambda kind,payload=None:sent.append((kind,payload))
page.update_progress(dict(session_state='OBSERVING'))
assert not page.record.isEnabled()
page.update_progress(dict(session_state='TELEOP_ACTIVE',joint_correction=dict(available=True,enabled=False,name='P2')))
assert not page.record.isEnabled()
page.update_progress(dict(joint_correction=dict(available=False)))
assert page.record.isEnabled() and not page.calibration.isEnabled()
assert not hasattr(page,'wrist')
page.record.click()
assert sent==[('p2_start',{})]
progress=dict(status='recording',count=54,seconds=34.5,dropped=2)
page.update_progress(dict(p2=progress))
assert '34.5초' in page.record_info.text() and '남음' not in page.record_info.text()
assert page.record.text()=='녹화 종료 · 저장' and not page.refit_button.isEnabled()
page.record.click()
assert sent[-1]==('p2_stop',{}) and len(sent)==2
page.update_progress(dict(p2=dict(progress,status='saving')))
assert not page.record.isEnabled()
page.update_progress(dict(p2=dict(progress,status='completed',folder=str(root),analysis_hint='분석 보류 · 검증 자세 2/3')))
assert '저장 완료' in page.record_info.text() and '검증 자세 2/3' in page.record_info.text()
page.copy_folder.click()
assert QApplication.clipboard().text()==str(root) and page.record.isEnabled()
assert page.last_progress['session_state']=='TELEOP_ACTIVE'
for width,height in [(1320,900),(1920,1080)]:
    page.resize(width,height)
    page.show()
    app.processEvents()
    for button in (page.record,page.copy_folder,page.open_folder,page.stop_button):
        assert button.isVisible() and button.width()>=button.minimumSizeHint().width()
assert not page.refit_button.isEnabled()
page.record.click()
page.update_progress(dict(p2=progress))
page.discard.click()
assert sent[-1]==('p2_cancel',{})
page.update_progress(dict(p2=dict(progress,status='cancelled',folder=str(root))))
assert not page.recording_folder and not page.refit_button.isEnabled()
page.client.running=False
page.stop_timers()
page.close()
""",tmp_path)


def test_calibration_has_no_exclusive_recorder_or_sdk_dialog(tmp_path):
    qt("""
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([])
root=Path(sys.argv[1])
window=Window('/no/worker',root/'modules',root/'workspace')
assert 'robot_learning_workbench.ui.calibration_review' not in sys.modules
assert not hasattr(window.sessions['precision'],'correction')
assert not hasattr(window.sessions['capture'].settings,'calibration_client')
assert not hasattr(window.sessions['capture'].settings,'calibration')
from PyQt6.QtTest import QTest
page=window.sessions['real_sim']
page.client.running=True
calls=[]
page.client.cancel=lambda:calls.append('cancel')
assert not window.close() and calls==['cancel']
page.client.running=False
QTest.qWait(300)
assert window.close()
""",tmp_path)


def test_real_sim_block_single_start_auto_follow_and_stop(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
BackendJob.start=lambda *a,**k:None
p=RealSimPage('/no/worker','unused',Path(sys.argv[1]))
p.show()
p.stop_timers()
app.processEvents()
p.client.running=True
sent=[]
p.client.send=lambda kind,payload=None:sent.append((kind,payload))
b=p.connect_button
p.selected_correction={'calibration_set':dict(set_id='abcdefgh',revision='r07')}
p.update_progress(dict(session_state='OBSERVING', teleoperation_available=True,teleop_active=False,
  teleop_offer=dict(action='blocked',reason='테이블 경로 미확인')))
assert '테이블 경로 미확인' in p.capture_hint.text() and not b.isEnabled()
b.click()
assert not sent
for token in ('cancel','ok'):
 p.update_progress(dict(session_state='OBSERVING',teleop_offer=dict(action='move',request_id=token)))
 assert b.text()=='Teleop 시작' and 'Follower가 Leader 자세로 천천히 이동한 뒤 자동으로 추종합니다' in p.capture_hint.text()
 b.click();b.click()
 assert sent[-1][0]=='teleop_start' and sent[-1][1]['request_id']==token
 p.update_progress(dict(session_state='ALIGNING',capture_request_allowed=False,teleop_offer=None))
 assert not p.record.isEnabled() and b.text()=='이동 중 · 정지'
 if token=='cancel':
  b.click()
  assert sent[-1]==('teleop_stop',None)
 else:
  p.update_progress(dict(session_state='ALIGNING',teleop_offer=dict(action='follow',request_id='ready')))
  assert len(sent)==3 and not p.record.isEnabled() and b.text()=='이동 중 · 정지'
  p.update_progress(dict(session_state='TELEOP_ACTIVE',teleop_active=True,capture_request_allowed=True,teleop_offer=None))
  assert b.text()=='Teleop 활성' and p.record.isEnabled() and p.stop_button.isEnabled()
  assert len(sent)==3
p.client.running=False
p.close()
''',tmp_path)
