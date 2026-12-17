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
for name in ('capture','real_sim'):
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


def test_real_sim_has_scene_engine_and_combined_teleop_capture_stop_without_authoring(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication,QPushButton,QPlainTextEdit
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');w.tabs.setCurrentIndex(1);w.show();app.processEvents();p=w.sessions['real_sim']
assert set(p.previews)=={'side','wrist','sim_side','sim_wrist'}
assert p.engine.count()==2 and p.scene_combo.isVisible()
assert p.connect_button.text()=='Real/Sim 연결 · Teleop'and p.capture_button.text()=='캡처'and p.stop_button.text()=='중단'
assert not hasattr(p,'candidate_combo')and not hasattr(p,'materials')and not hasattr(p,'settings')and not hasattr(p,'start_teleop_button')
texts=[b.text()for b in p.findChildren(QPushButton)]
assert not any('Teleoperation'in text or 'Input Data'in text or 'Scene 자료'in text for text in texts)
assert not any(m in sys.modules for m in('torch','lerobot','isaaclab','mujoco','serial'))
w.close();app.processEvents()
''',tmp_path)

def test_capture_and_refit_popup_opens_with_zero_rows_and_passes_request(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication,QPushButton
from robot_learning_workbench.ui.real_sim_page import RealSimPage
from robot_learning_workbench.ui.jobs import BackendJob
from real2sim_builder import ui_reconstruction
from real2sim_builder.refit_catalog import capture_catalog
from real2sim_builder.project import Project
from scene_contract import package
from scene_contract.package import SceneIdentity
from types import SimpleNamespace

app=QApplication([]);root=Path(sys.argv[1])
project=Project.create(root/'scenes','Demo scene')
RealSimPage.refresh_scenes=lambda self,force=False:None
package.load_scene=lambda path: SimpleNamespace(identity=SceneIdentity(project.info['id'],'auto_003','a'*64))
requests=[]
BackendJob.start=lambda self,operation,**kwargs:requests.append((operation,kwargs))
page=RealSimPage('/no/worker',[],root);page.stop_timers()
row={'project':str(project.root),'revision':'auto_003','scene':str(project.root/'exports/source/scene.json'),'engines':['mujoco']}
page.scene_combo.blockSignals(True);page.scene_combo.addItem('selected',row);page.scene_combo.blockSignals(False)
seen=[]
disposed=[]
class Dialog:
 def __init__(self,*args,**kw):seen.append((args,kw))
 def exec(self):pass
 def deleteLater(self):disposed.append(True)
ui_reconstruction.ReconstructionDialog=Dialog
page.buttons()
assert page.session_layout.actions.count()==3
assert page.history_toggle.text()=='촬영 · 정밀 정합 (0)' and page.history_toggle.isEnabled()
page.history_toggle.click();app.processEvents()
popup=page.session_layout.history_dialog
assert popup.isVisible() and popup.windowTitle()=='촬영 · 정밀 정합'
assert page.snapshot_table.rowCount()==0 and page.snapshot_table.horizontalHeaderItem(8).text()=='정합 사용'
assert page.refit_inputs.advanced.isHidden()
assert requests==[('refit_captures',dict(project=str(project.root),source=row['scene'],sessions=[]))]
assert page.refit_inputs.loading and not page.refit_button.isEnabled()
page.refit_button.click()
assert not seen
page.refit_inputs.job.finished.emit(dict(ok=True,result=capture_catalog(**requests[0][1])))
assert not page.refit_inputs.loading and page.refit_button.isEnabled()
assert page.refit_inputs.identity['revision']==row['revision']
page.refit_inputs.memo.setPlainText('컵 위치 조정')
page.refit_inputs.relock.setChecked(True)
page.refit_button.click()
assert seen[0][0][2] is popup
assert disposed==[True]
assert seen[0][1]=={'refit':True,'source_scene':row['scene'],'engine':'mujoco',
                    'refit_request':{'scene_state_id':None,'refit_capture_ids':[],
                    'validation_capture_ids':[],'independent_capture_ids':[],
                    'relock_cameras':True,'refit_memo':'컵 위치 조정'}}
page.close();app.processEvents()
''',tmp_path)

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
        page.client.handle = {'output_path': str(output)}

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
    run._status(handle.run_dir, 'cancelled', 'terminal')
    first.ended('cancelled')
    first.close()
    assert not recipe.exists() and not output.exists()
    reservation, = output.parent.glob('.workbench-output-*.json')
    old_record = reservation.read_bytes()
    assert json.loads(old_record)['run_id'] == handle.run_id

    second = open_page()
    second.connect_session()
    assert len(started) == 2, second.operation_message.text()
    assert started[1][1] == output
    assert json.loads(reservation.read_bytes())['run_id'] == started[1][2].run_id != handle.run_id
    assert run.read_status(handle.run_dir).status == 'cancelled'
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

def test_viewport_hud_keeps_full_rgb_and_realign_enters_existing_selector(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor,QPixmap,QPainter
from PyQt6.QtWidgets import QApplication
from real2sim_builder import ui_reconstruction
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
page.history_toggle.click();app.processEvents()
assert page.session_layout.history_dialog.isVisible()
assert page.session_layout.history_dialog.windowTitle()=='촬영 · 정밀 정합'
page.stop_timers();page.close()
''',tmp_path)


def test_calibration_account_filters_unverified_models_and_requires_explicit_fallback(tmp_path):
    qt("""
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.calibration_review import CalibrationReviewPage
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
calls=[]
BackendJob.start=lambda self,operation,**kwargs:calls.append((self,operation,kwargs))
page=CalibrationReviewPage('/no/worker','modules',Path(sys.argv[1]))
assert not calls
page.show()
app.processEvents()
assert [row[1] for row in calls]==['session_execution_scenes','session_p2_history']
account=page.account
assert not account.busy() and not account.model.count()
def model(name,images=True):
    return dict(model=name,inputModalities=['image','text'] if images else ['text'],
                supportedReasoningEfforts=[dict(reasoningEffort='medium')],defaultReasoningEffort='medium')
def query(rows,generation=0):
    account.account_result(dict(snapshot=dict(version='test',logged_in=True,account={},models=rows,usage=[])),generation)
query([model('astra-no-images',False),model('explicit-choice')])
assert account.model.count()==1 and account.model.currentIndex()==-1
assert '직접' in account.notice.text()
query([model('alternative'),model('astra-fixture')])
assert account.model.currentText()=='astra-fixture' and account.effort.currentData()=='medium'
query([],5)
assert account.model.currentText()=='astra-fixture'
query([])
assert not account.model.currentText() and not page.analyze.isEnabled()
page.refresh()
assert len(calls)==4
calls[1][0].finished.emit(dict(ok=True,result={'recordings':[dict(folder='old')]}))
assert not page.history.count()
page.stop_timers()
page.close()
""", tmp_path)


def test_correction_recorder_pairs_are_live_before_and_during_explicit_recording(tmp_path):
    qt("""
import json, sys, yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QMessageBox
from robot_learning_workbench.ui.calibration_review import CalibrationReviewPage
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
root=Path(sys.argv[1])
cfg=root/'devices/unit/capture.yaml'
cfg.parent.mkdir(parents=True)
cfg.write_text(yaml.safe_dump(dict(stage='scene_capture',calibration_set=dict(set_id='example',revision='r009'),
    inputs=dict(device_profile='follower.json',leader_device_profile='leader.json',
                calibration_profile='follower-map.json',camera_config='cameras.json',robot_model='arm.urdf'))))
scene=dict(valid=True,project=str(root/'scenes/p'),scene=str(root/'scenes/p/exports/r/scene.json'),
           name='example',revision='r',engines=['mujoco'],engine_config={'mujoco':'pose.json'})
records=[]
def backend(self,operation,**kwargs):
    assert operation in ['session_execution_scenes','session_p2_history']
    self.finished.emit({'ok':True,'result':dict(scenes=[scene],recordings=records)})
BackendJob.start=backend
page=CalibrationReviewPage('/no/worker','modules',root)
page.show()
page.video.click()
dialog=page.recorder
assert dialog and dialog.isVisible()
dialog.scene.setCurrentIndex(0)
dialog.configuration.setCurrentIndex(0)
assert 'r009' in dialog.detail.text() and 'cameras.json' in dialog.detail.text()
connections=[]
client=dialog.client
commands=[]
client.send=lambda kind,*_:commands.append(kind) or 'ack_1'
def start(path):
    connections.append(yaml.safe_load(path.read_text()))
    client.handle=dict(run_id='new')
    client.running=True
client.connect_session=start
QMessageBox.question=lambda *a:QMessageBox.StandardButton.Cancel
dialog.connect_button.click()
assert not connections and not (root/'calibration').exists()
QMessageBox.question=lambda *a:QMessageBox.StandardButton.Yes
dialog.connect_button.click()
recipe=connections[-1]
assert recipe['stage']=='paired_session' and recipe['inputs']['configuration']==str(cfg)
assert not any('leader' in key or 'effective' in key for key in recipe['inputs'])
assert not commands and not dialog.start_button.isEnabled() and not page.approve.isEnabled()
def ppm(value):
    return b'P6\\n640 480\\n255\\n'+bytes([value,0,0])*(640*480)
client.frame_pair.emit('old',4,ppm(1),ppm(2))
client.frame_pair.emit('new',5,ppm(1),b'broken')
assert not dialog.start_button.isEnabled()
client.frame_pair.emit('new',6,ppm(1),ppm(2))
assert dialog.start_button.isEnabled() and not dialog.finish_button.isEnabled()
def colors():
    return [view.pixmap().toImage().pixelColor(0,0).red() for view in dialog.views]
assert colors()==[1,2]
dialog.start_button.click()
dialog.start_button.click()
assert commands==['session_record_start']
client.progress.emit(dict(session_id='old',recording=True))
assert not dialog.finish_button.isEnabled()
folder=Path(recipe['output']['directory'])
client.progress.emit(dict(session_id=folder.name,recording=True,p2_frames=1,elapsed_s=.1,
                          fps=10,skew_ms=5,dropped=0,q=[.1]*6))
client.frame_pair.emit('new',7,ppm(3),ppm(4))
client.frame_pair.emit('new',6,ppm(5),ppm(6))
assert colors()==[3,4] and '저장 1쌍' in dialog.summary.text() and dialog.finish_button.isEnabled()
assert '녹화 중' in dialog.status.text() and not dialog.start_button.isEnabled()
dialog.frozen()
assert all('정지' in v.hud.text() for v in dialog.views)
dialog.finish_button.click()
assert commands==['session_record_start','session_finish'] and not page.recording
folder.mkdir()
from hashlib import sha256
saved=json.dumps(dict(session_id=folder.name,status='completed',schema='p2-video/1')).encode()
(folder/'session-report.json').write_bytes(saved)
records.append(dict(folder=str(folder),report_sha256=sha256(saved).hexdigest(),project=scene['project'],scene=scene['scene'],calibration='r009',
                    frame_count=1,seconds=.1,configuration=str(cfg),status='complete',analyses=[]))
client.running=False
client.terminal.emit('completed')
assert page.recorder is None and page.recording['folder']==str(folder)
page.video.click()
assert page.recorder and page.recorder is not dialog and page.recorder.last_frame==-1
second=page.recorder
second.client.connect_session=lambda _:second.client.error.emit('Camera identity changed')
second.configuration.setCurrentIndex(0)
second.connect_button.click()
assert 'Camera identity changed' in second.status.text()
second.client.running=True
second.client.send=lambda kind,*_:commands.append(kind)
second.close()
assert commands==['session_record_start','session_finish','cancel'] and page.recorder is second
second.client.running=False
second.client.terminal.emit('cancelled')
assert not page.active() and page.recorder is None
page.stop_timers()
page.close()
""", tmp_path)


def test_correction_attempt_consent_resume_cancel_and_publish_are_separate(tmp_path):
    qt("""
import sys
from hashlib import sha256
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QDialog,QCheckBox
from PyQt6.QtGui import QDesktopServices,QPixmap
from robot_learning_workbench.ui.calibration_review import CalibrationReviewPage
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
root=Path(sys.argv[1])
folder=root/'calibration/p2_fixture'
output=folder/'analyses/attempt_1'
output.mkdir(parents=True)
sheet=output/'fit.png'
image=QPixmap(32,32)
image.fill()
assert image.save(str(sheet))
model=dict(model='astra-test',inputModalities=['image'],defaultReasoningEffort='high',
           supportedReasoningEfforts=[dict(reasoningEffort='high')])
record=dict(folder=str(folder),configuration=str(root/'devices/one/capture.yaml'),project='project',
            seconds=3.1,frame_count=31,revision='r001',calibration='set/r001',date='2026-12-01',
            report_sha256='d'*64,status='complete',analyses=[])
calls=[]
attempt=dict(output=str(output),sheet_sha256=sha256(sheet.read_bytes()).hexdigest(),sha256='1'*64,
             report_sha256=record['report_sha256'],fit=[1,3],holdout=[8],status='preview',
             can_resume=True,can_approve=False,stage='이미지 전송 승인 대기')
opened=[]
QDesktopServices.openUrl=lambda url: opened.append(url.toLocalFile()) or True
html=output/'index.html'
html.write_bytes(b'original')
def backend(self,operation,**data):
    calls.append((operation,data))
    if operation=='session_execution_scenes':
        self.finished.emit(dict(ok=True,result={'scenes':[]}))
    elif operation=='session_p2_history':
        self.finished.emit(dict(ok=True,result={'recordings':[record]}))
    elif operation=='session_p2_preview':
        assert data['folder']==str(folder) and data['report_sha256']==record['report_sha256']
        record['analyses']=[attempt]
        self.finished.emit(dict(ok=True,result=attempt))
    elif operation=='session_p2_cancel':
        self.finished.emit(dict(ok=True,result={'cancelled':True}))
    elif operation=='session_p2_rebuild':
        assert data['sha256']==attempt['sha256']
        self.finished.emit(dict(ok=True,result=dict(path=str(html),html_sha256=sha256(b'original').hexdigest())))
BackendJob.start=backend
page=CalibrationReviewPage('/no/worker','modules',root)
page.show()
app.processEvents()
assert not page.analyze.isEnabled() and not page.approve.isEnabled()
page.account.account_result(dict(snapshot=dict(version='mock',logged_in=True,account={},models=[model],usage=[])),0)
QDialog.exec=lambda dialog:QDialog.DialogCode.Rejected
page.analyze.click()
assert calls[2][0]=='session_p2_preview' and calls[2][1]['output'] is None
assert not any(op=='session_p2_analyze' for op,_ in calls)
assert page.resume.isEnabled()
assert page.image.isEnabled()
preview = output/'check.png'
preview.symlink_to(sheet)
page.select_attempt()
assert not page.image.isEnabled() and page.preview.pixmap().isNull()
preview.unlink()
page.select_attempt()
assert page.image.isEnabled()
page.html.click()
assert calls[-3][0]=='session_p2_rebuild' and opened==[str(html)]
html.write_bytes(b'tampered after backend check')
page.html.click()
assert opened==[str(html)] and '변경' in page.status.text()
original=sheet.read_bytes()
sheet.write_bytes(b'tamper')
QDialog.exec=lambda dialog:QDialog.DialogCode.Accepted
page.resume.click()
assert not any(op=='session_p2_analyze' for op,_ in calls)
assert '이미지' in page.status.text()
sheet.write_bytes(original)
page.resume.click()
assert calls[-2][0]=='session_p2_preview' and calls[-2][1]['output']==str(output)
assert calls[-1][0]=='session_p2_analyze' and calls[-1][1]['effort']=='high'
assert calls[-1][1]['model']=='astra-test' and calls[-1][1]['sheet_sha256']==attempt['sheet_sha256']
assert not page.video.isEnabled() and not page.approve.isEnabled() and page.stop.isEnabled()
page.stop.click()
assert calls[-1][0]=='session_p2_cancel'
(output/'review.json').write_text('{"status":"running"}')
page.update_progress()
assert sum(op=='session_p2_cancel' for op,_ in calls)==1
attempt.update(status='cancelled',has_response=True,effort='high',model='astra-test',sha256='2'*64)
page.job.finished.emit(dict(ok=False,error={'message':'cancelled'}))
page.account.account_result({'error':'offline'},0)
assert page.resume.isEnabled() and not page.analyze.isEnabled()
QDialog.exec=lambda dialog:(_ for _ in ()).throw(AssertionError('stored response must not ask to resend'))
page.resume.click()
assert calls[-1][0]=='session_p2_analyze' and calls[-1][1]['model']=='astra-test'
assert calls[-1][1]['sha256']==attempt['sha256']
(output/'check.png').write_bytes(original)
attempt.update(status='completed',can_resume=False,can_approve=True,offsets=[0]*5,
               image_sha256=attempt['sheet_sha256'],sha256='a'*64,scores=dict(test_before=8.,test_after=3.))
page.job.finished.emit(dict(ok=True,result=attempt))
assert page.approve.isEnabled() and '8.00 → 3.00' in page.result.text()
def approve(dialog):
    assert not dialog.findChild(QCheckBox).isChecked()
    return QDialog.DialogCode.Accepted
QDialog.exec=approve
page.approve.click()
assert calls[-1][0]=='session_p2_approve' and calls[-1][1]['approve_inverse'] is False
page.job.finished.emit(dict(ok=False,error={'message':'project changed'}))
assert 'project changed' in page.status.text()
def approve_inverse(dialog):
    dialog.findChild(QCheckBox).setChecked(True)
    return QDialog.DialogCode.Accepted
QDialog.exec=approve_inverse
saved=[]
page.profile_saved.connect(saved.append)
page.approve.click()
assert calls[-1][0]=='session_p2_approve' and calls[-1][1]['approve_inverse'] is True
attempt.update(status='published',approved=True,can_approve=False)
page.job.finished.emit(dict(ok=True,result=dict(path='new',project='project',revision='new-scene',
    previous=dict(revision='r001'),calibration=dict(revision='r002'),inverse_approved=True)))
assert len(saved)==1 and saved[0]['configuration_path']=='new' and not page.approve.isEnabled()
assert 'new-scene' in page.status.text()
record['analyses'].insert(0,dict(attempt,output=str(output.with_name('another')),status='preview'))
page.refresh()
assert page.attempt.currentIndex()==1 and page.review['output']==str(output)
page.stop_timers()
page.close()
""", tmp_path)


def test_calibration_app_close_waits_for_read_only_recorder(tmp_path):
    qt("""
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
BackendJob.start=lambda *a,**k:None
window=Window('/no/worker','modules',Path(sys.argv[1]))
window.show()
precision=window.sessions['precision']
window.tabs.setCurrentWidget(precision)
page=precision.correction
precision.tabs.setCurrentWidget(page)
page.video.click()
client=page.recorder.client
commands=[]
client.send=commands.append
client.running=True
assert not window.close() and commands==['cancel'] and precision.active()
client.running=False
client.terminal.emit('cancelled')
assert page.recorder is None and not precision.active()
assert window.close()
""", tmp_path)


def test_real_sim_block_move_wait_follow_and_stop(tmp_path):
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
p.update_progress(dict(session_state='OBSERVING', teleoperation_available=True,teleop_active=False,
  teleop_offer=dict(action='blocked',reason='테이블 경로 미확인')))
assert '테이블 경로 미확인' in p.capture_hint.text() and not b.isEnabled()
b.click()
assert not sent
for token in ('cancel','ok'):
 p.update_progress(dict(session_state='OBSERVING',teleop_offer=dict(action='move',request_id=token)))
 assert b.text()=='Leader 위치로 천천히 이동' and '관절 차이가 커서' in p.capture_hint.text()
 b.click();b.click()
 assert sent[-1][0]=='teleop_start' and sent[-1][1]['request_id']==token
 p.update_progress(dict(session_state='ALIGNING',capture_request_allowed=False,teleop_offer=None))
 assert not p.capture_button.isEnabled() and b.text()=='이동 중 · 정지'
 if token=='cancel':
  b.click()
  assert sent[-1]==('teleop_stop',None)
 else:
  p.update_progress(dict(session_state='ALIGNING',teleop_offer=dict(action='follow',request_id='ready')))
  assert len(sent)==3 and not p.capture_button.isEnabled() and b.text()=='이동 완료 · Teleop 시작'
  b.click();b.click()
  assert len(sent)==4 and sent[-1][1]['request_id']=='ready'
  p.update_progress(dict(session_state='TELEOP_ACTIVE',teleop_active=True,capture_request_allowed=True,teleop_offer=None))
  assert b.text()=='Teleop 활성' and p.capture_button.isEnabled()
p.client.running=False
p.close()
''',tmp_path)
