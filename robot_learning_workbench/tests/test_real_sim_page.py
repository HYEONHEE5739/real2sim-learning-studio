from test_ui_restoration import qt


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
from real2sim_builder import ui_reconstruction
from real2sim_builder.project import Project
from scene_contract import package
from scene_contract.package import SceneIdentity
from types import SimpleNamespace

app=QApplication([]);root=Path(sys.argv[1])
project=Project.create(root/'scenes','Demo scene')
RealSimPage.refresh_scenes=lambda self,force=False:None
package.load_scene=lambda path: SimpleNamespace(identity=SceneIdentity(project.info['id'],'auto_003','a'*64))
page=RealSimPage('/no/worker',[],root);page.stop_timers()
row={'project':str(project.root),'revision':'auto_003','scene':str(project.root/'exports/source/scene.json'),'engines':['mujoco']}
page.scene_combo.blockSignals(True);page.scene_combo.addItem('selected',row);page.scene_combo.blockSignals(False)
seen=[]
class Dialog:
 def __init__(self,*args,**kw):seen.append((args,kw))
 def exec(self):pass
ui_reconstruction.ReconstructionDialog=Dialog
page.buttons()
assert page.session_layout.actions.count()==3
assert page.history_toggle.text()=='촬영 · 정밀 정합 (0)' and page.history_toggle.isEnabled()
page.history_toggle.click();app.processEvents()
popup=page.session_layout.history_dialog
assert popup.isVisible() and popup.windowTitle()=='촬영 · 정밀 정합'
assert page.snapshot_table.rowCount()==0 and page.snapshot_table.horizontalHeaderItem(8).text()=='정합 사용'
assert page.refit_inputs.advanced.isHidden()
page.refit_inputs.memo.setPlainText('컵 위치 조정')
page.refit_inputs.relock.setChecked(True)
page.refit_button.click()
assert seen[0][0][2] is popup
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
assert 'Native Pose'in p.simulated.text()and '물리 실행 없음'in p.simulated.text()
simulation={**simulation,'physics_steps':10,'state_application':'native_physics_joint_target'}
p.update_progress({'session_state':'OBSERVING','simulation':simulation})
assert 'Native Physics'in p.simulated.text()and '물리 실행 없음'not in p.simulated.text()
p.close();app.processEvents()
''',tmp_path)
