"""Qt device contracts and regressions."""

import os
import subprocess

from test_qt_shell import UI


# Device setup ui

def test_direct_sight_purpose_reaches_basic_device_save_and_camera_switch(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
from robot_learning_workbench.ui.session_page import CapturePage
from robot_learning_workbench.ui.session_operations import execute
app=QApplication([])
root=Path(sys.argv[1])
page=CapturePage('/no/worker', 'modules', root)
setup=page.settings
inventory={'serial':[dict(path='/memory/'+role, serial=role) for role in ('leader','follower')],
           'cameras':[dict(path='/memory/'+name) for name in ('side','wrist')]}
def dispatch(operation, **arguments):
    assert operation == 'session_device_configure'
    setup.result({'ok':True, 'result':execute(operation, arguments)})
setup.job.start=dispatch
def save():
    setup.discovered(inventory)
    setup.leader.setCurrentIndex(1)
    setup.follower.setCurrentIndex(2)
    setup.name.setText('direct')
    if page.purpose.currentData() == 'monitored':
        assert setup.side.isEnabled() and setup.wrist.isEnabled()
        setup.side.setCurrentIndex(1)
        setup.wrist.setCurrentIndex(2)
    setup.save_selected()
    return QDialog.DialogCode.Accepted
setup.exec=save
page.purpose.setCurrentIndex(page.purpose.findData('manual'))
page.edit_settings()
path=root/'devices/direct/capture.yaml'
assert setup.saved_recipe == path, setup.status.text()
assert not setup.side.isEnabled() and not setup.wrist.isEnabled()
setup.load_recipe(path)
assert setup.recipe()['execution']['direct_sight'] and 'camera_config' not in setup.recipe()['inputs']
setup.save_selected()
attempts=[]
page.client.connect_session=attempts.append
asked=[]
def decline(*args):
    asked.append(args[1])
    return QMessageBox.StandardButton.No
QMessageBox.question=decline
page.connect_session()
assert not attempts and asked==['직접 시야 확인']
for purpose in ('capture', 'no_record', 'monitored'):
    page.purpose.setCurrentIndex(page.purpose.findData(purpose))
    page.connect_session()
    assert not attempts and 'Side/Wrist' in page.operation_message.text()
page.edit_settings()
assert setup.saved_recipe == path and 'camera_config' in setup.recipe()['inputs']
assert not setup.recipe()['execution'].get('direct_sight')
assert not any(m in sys.modules for m in ('serial','lerobot','torch','mujoco'))
page.close()
''', tmp_path)


def test_new_device_ui_has_basic_choices_and_one_advanced_recipe_buffer(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.device_setup import DeviceSetup
app=QApplication([]);p=DeviceSetup(Path(sys.argv[1]),'/no/worker','modules');p.show();app.processEvents()
p.discovered({'serial':[{'path':'/dev/ttyACM7','serial':'new','vid':1,'pid':2}],'cameras':[{'path':'/dev/v4l/by-id/one'},{'path':'/dev/v4l/by-id/two'}]})
assert p.robot.currentData()=='so101'and p.leader.count()==2 and p.side.count()==3
assert not p.advanced.isVisible()and not hasattr(p,'step')and not hasattr(p,'ports')
from PyQt6.QtWidgets import QPushButton
buttons={b.text():b for b in p.findChildren(QPushButton)}
assert buttons['저장'].isVisible() and buttons['장치 검색'].isVisible()
assert not buttons['구성 불러오기'].isVisible() and not buttons['고급 구성 새 파일 저장'].isVisible()
p.advanced_toggle.click();app.processEvents()
assert p.advanced.isVisible() and buttons['구성 불러오기'].isVisible() and buttons['고급 구성 새 파일 저장'].isVisible()
assert not any(m in sys.modules for m in('serial','lerobot','torch','mujoco'))
p.close()
''',tmp_path)

def test_scene_capture_right_panel_is_optional_inputs_and_bright_free_notes(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');w.show();app.processEvents();p=w.sessions['capture']
assert p.input_button.isVisible()and p.notes.isVisible()and p.save_materials.isVisible()
assert p.notes.palette().base().color().lightness()<80
assert p.settings.configuration.parent()is p.settings and not p.settings.configuration.isVisible()
assert 'Recipe'not in p.notes.placeholderText()
w.close();app.processEvents()
''',tmp_path)

def test_busy_device_request_and_missing_saved_file_are_reported_without_ui_exception(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtCore import QProcess
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.device_setup import DeviceSetup
app=QApplication([]);root=Path(sys.argv[1]);p=DeviceSetup(root,'/no/worker','modules')
p.operation='session_devices';p.job.process.state=lambda:QProcess.ProcessState.Running
p.save_selected();assert p.operation=='session_devices'and '기다리' in p.status.text()
p.configuration.addItem('Missing',str(root/'missing.yaml'));p.configuration.setCurrentIndex(p.configuration.count()-1)
assert p.saved_recipe is None and 'missing.yaml'in p.status.text()
p.close()
''',tmp_path)

def test_failed_scene_selection_cannot_capture_into_previous_scene(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');p=w.sessions['capture']
p.project={'project':str(root/'A'),'name':'A'};p.project_combo.addItem('A',str(root/'A'));p.settings.saved_recipe=root/'A-config.yaml';p.buttons(False)
p.job.start=lambda *args,**kwargs:None
p.load_project(root/'B');assert not p.connect_button.isEnabled()and p.project is None
p.project_result({'ok':False,'error':{'message':'Bound B configuration changed'}})
assert p.project is None and p.settings.saved_recipe is None and not p.connect_button.isEnabled()
assert 'changed'in p.operation_message.text()
w.close();app.processEvents()
''',tmp_path)

def test_snapshot_rows_in_one_historical_dataset_keep_distinct_observation_identity(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);root=Path(sys.argv[1]);w=Window('/no/worker',root/'modules',root/'workspace');p=w.sessions['capture']
for key in('one','two','one'):p.snapshot_table.append({'id':key,'path':str(root/'shared-dataset'),'q_measured':[]})
assert len(p.rows)==2 and p.snapshot_table.rowCount()==2
w.close()
''',tmp_path)

def test_snapshot_details_select_only_chosen_observation_images_and_pair(tmp_path):
    qt('''
from pathlib import Path
import sys,hashlib,json,yaml
from PyQt6.QtWidgets import QApplication,QPlainTextEdit
from PyQt6.QtGui import QImage,QColor
from robot_learning_workbench.ui.session_results import ResultsDialog
app=QApplication([]);root=Path(sys.argv[1]);dataset=root/'dataset';rows=[]
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
for name,color in(('one','red'),('two','blue')):
 shot=dataset/'shots'/name;shot.mkdir(parents=True)
 image=QImage(32,24,QImage.Format.Format_RGB32);image.fill(QColor(color));image.save(str(shot/'side.png'));image.save(str(shot/'sim_side.png'))
 (shot/'pair.json').write_text(json.dumps({'selected_snapshot':name}))
 (shot/'metadata.json').write_text(json.dumps({'files':{'side.png':sha(shot/'side.png')}}))
 (shot/'pair-manifest.json').write_text(json.dumps({
  'schema':'real2sim.capture-pair/1','raw_metadata_sha256':sha(shot/'metadata.json'),
  'files':{key:sha(shot/key) for key in ('pair.json','sim_side.png')},
 }))
 rows.append({'id':name,'path':'shots/'+name})
(dataset/'capture_manifest.yaml').write_text(yaml.safe_dump({'schema':'real2sim.snapshot/1','snapshots':rows}))
row={'id':'two','path':str(dataset),'q_measured':[.2]*6,'images':{'side':str(dataset/'shots/two/side.png')}}
dialog=ResultsDialog(row)
assert len(dialog.files)==2 and all(path.parent.name=='two'for path in dialog.files)
assert json.loads(dialog.findChild(QPlainTextEdit).toPlainText())['comparison']['selected_snapshot']=='two'
assert Path(dialog.selection.currentData()).parent.name=='two'
dialog.close()
''',tmp_path)

def test_device_popup_applies_existing_without_save_and_new_project_restores_it(tmp_path):
    from test_calibration_contract import _owned_camera_pair

    _owned_camera_pair(tmp_path)
    _owned_camera_pair(tmp_path, 'other-device')
    qt('''
from pathlib import Path
import sys
from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QApplication, QInputDialog
from real2sim_builder.files import read
from robot_learning_workbench.ui.session_operations import execute
from robot_learning_workbench.ui.session_page import CapturePage

app=QApplication([])
workspace=Path(sys.argv[1])
page=CapturePage(sys.executable, 'modules', workspace)
project=execute('session_new_project', {'directory':str(workspace/'scenes'), 'name':'Initial'})
page.project_result({'ok':True, 'result':project})
initial=workspace/'devices/so-101-device/capture.yaml'
other=workspace/'devices/other-device/capture.yaml'
assert page.settings.saved_recipe == initial
before={p:p.read_bytes() for p in (workspace/'devices').glob('*/*') if p.is_file()}
sent=[]
start=page.settings.job.start
def job(operation, **args):
    sent.append(operation)
    start(operation, **args)
page.settings.job.start=job

def try_selection(apply):
    dialog=page.settings
    dialog.configuration.setCurrentIndex(dialog.configuration.findData(str(other)))
    if apply:
        dialog.apply_button.click()
    else:
        dialog.reject()

QTimer.singleShot(0, lambda:try_selection(False))
page.edit_settings()
assert page.settings.saved_recipe == initial and sent == []
QTimer.singleShot(0, lambda:try_selection(True))
timeout=QTimer()
timeout.setSingleShot(True)
timeout.timeout.connect(page.settings.reject)
timeout.start(6000)
page.edit_settings()
timeout.stop()
assert sent == ['session_device_apply']
assert page.settings.saved_recipe == other and page.project['configuration_path'] == str(other)
assert str(other) == str((Path(project['project'])/read(Path(project['project'])/'project.yaml')['device_configuration']['path']).resolve())
assert {p:p.read_bytes() for p in (workspace/'devices').glob('*/*') if p.is_file()} == before

QInputDialog.getText=lambda *a:('Next project', True)
loop=QEventLoop()
page.job.finished.connect(loop.quit)
QTimer.singleShot(6000, loop.quit)
page.new_project()
loop.exec()
assert page.project['name'] == 'Next project' and page.settings.saved_recipe == other
page.close()
''', tmp_path)

def test_device_and_precision_selectors_isolate_removed_or_broken_inputs(tmp_path):
    from shutil import rmtree
    from real2sim_builder.files import read, write
    from robot_learning_workbench.robot.registration import catalog_configurations, validate_device_configuration
    from test_calibration_contract import _owned_camera_pair

    good, _ = _owned_camera_pair(tmp_path)
    deleted, _ = _owned_camera_pair(tmp_path, 'deleted')
    broken, _ = _owned_camera_pair(tmp_path, 'broken')
    repairable, _ = _owned_camera_pair(tmp_path, 'repairable')
    rmtree(deleted.parent)
    broken.write_text('broken: [')
    precision = repairable.parent/'precision.json'
    precision.write_text('[')
    recipe = read(repairable)
    recipe['inputs']['calibration_profile'] = precision.name
    write(repairable, recipe)
    rows = dict(catalog_configurations(tmp_path))
    assert rows[good] is None and rows[repairable]
    assert broken not in rows and deleted not in rows
    assert validate_device_configuration(tmp_path, good) == good
    qt('''
import sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.device_setup import DeviceSetup
from robot_learning_workbench.ui.precision_page import PrecisionPage
app=QApplication([]); root=Path(sys.argv[1])
setup=DeviceSetup(root,sys.executable,'modules')
setup.show()
for _ in range(500):
    labels=[setup.configuration.itemText(i) for i in range(setup.configuration.count())]
    if 'repairable · 설정 오류' in labels:break
    QTest.qWait(10)
precision=PrecisionPage(sys.executable,'modules',root)
precision.refresh()
for widget in (setup,precision):
    labels=[widget.configuration.itemText(i) for i in range(widget.configuration.count())]
    assert 'so-101-device' in labels and 'repairable · 설정 오류' in labels
    assert not any('deleted' in label or 'broken' in label for label in labels)
precision.stop_timers()
precision.close()
setup.close()
''',tmp_path)


# Leader teleop ui

def test_real_sim_connection_requests_supervised_leader_control_after_scene_ready(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);w=Window('/no/worker',Path(sys.argv[1])/'modules',Path(sys.argv[1])/'workspace');w.tabs.setCurrentIndex(1);w.show();app.processEvents();p=w.sessions['real_sim']
p.client.timer.stop()  # The test supplies progress directly, without a worker handle.
p.client.running=True;p.client.stage='paired_session';sent=[];p.client.send=lambda kind,payload=None:sent.append((kind,payload));p.request_control=True
p.update_progress({'session_state':'CONNECTING','teleoperation_available':True});app.processEvents();assert sent==[]
p.update_progress({'session_state':'OBSERVING','teleoperation_available':True});app.processEvents()
assert [row[0]for row in sent]==['teleop_start']
p.update_progress({'session_state':'OBSERVING','teleoperation_available':True});app.processEvents();assert len(sent)==1 and not p.connect_button.isEnabled()
p.update_progress({'session_state':'TELEOP_ACTIVE','teleop_active':True,'teleoperation_available':True});w.tabs.setCurrentIndex(0);app.processEvents()
assert sent[-1][0]=='teleop_stop'
p.client.running=False;w.close();app.processEvents()
''',tmp_path)


# Precision ui

def test_precision_tab_records_calculates_and_saves_without_separate_activation(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.precision_page import PrecisionPage
app=QApplication([]);w=Window('/no/worker',Path(sys.argv[1])/'modules',Path(sys.argv[1])/'workspace');p=w.sessions['precision'];assert isinstance(p,PrecisionPage)
assert w.tabs.widget(3)is p and 'precision_calibration'not in w.workflows
p.client.running=True;sent=[]
def send(kind,payload=None):
    sent.append((kind,payload));return str(len(sent))
p.client.send=send;p.latest={'torque':0};p.buttons()
p.angle.setValue(0);p.record.click();assert sent[-1]==('precision_record',{'joint':'shoulder_pan','angle_rad':0.})
p.pending.clear()
reference={'reference_id':'one','raw':1500,'angle_rad':0,'split':'train','before_model_rad':0.1}
projection={'kind':'precision_record','result':{},'joint':'shoulder_pan','candidate':{'status':'CALIBRATED_MANUAL','errors_rad':[.001]},'references':[reference]}
p.update_progress({'precision_result':projection});assert p.references.rowCount()==1 and p.save_as_button.isEnabled()
p.joint.setCurrentIndex(2);assert p.references.rowCount()==0
p.pending.clear();p.joint.setCurrentIndex(0);p.pending.clear();assert p.references.item(0,5).text()!='—'
received=[];p.profile_saved.connect(received.append)
saved={'path':'/saved/profile.json','sha256':'a'*64,'configuration_path':'/new/config.yaml','source_configuration_path':'/old/config.yaml'}
p.update_progress({'precision_result':{**projection,'kind':'precision_save','result':saved}})
assert received==[saved]and p.profile_file.text()=='/saved/profile.json'
p.client.running=False;w.close();app.processEvents()
''',tmp_path)

def test_precision_connections_do_not_create_workspace_session_recipes(tmp_path):
    qt('''
import sys, yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.precision_page import PrecisionPage
app=QApplication([])
root=Path(sys.argv[1])
cfg=root/'capture.yaml'
cfg.write_text(yaml.safe_dump({'inputs': {'device_profile':'follower.json','robot_model':'robot.urdf'},
                              'execution': {'device_source':'memory'}}))
p=PrecisionPage('/unused',root/'modules',root)
p.configuration.addItem('fixture',str(cfg))
p.model.setText(str(root/'robot.urdf'))
paths=[]
p.client.connect_session=paths.append
p.connect_session()
p.connect_session()
assert len(paths)==2 and paths[0]!=paths[1]
for path in paths:
 data=yaml.safe_load(path.read_text())
 assert data['stage']=='precision_session' and not path.is_relative_to(root)
 assert not Path(data['output']['directory']).is_relative_to(root)
assert not (root/'calibration').exists()
p.close()
''',tmp_path)

def test_real_sim_export_refresh_preserves_revision_and_disables_undeclared_engines(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app=QApplication([]);root=Path(sys.argv[1]);p=RealSimPage('/no/worker','modules',root);calls=[];p.job.start=lambda op,**args:calls.append((op,args))
row={'name':'Authored','revision':'r1','project_id':'project-one','scene_id':'scene-one','project':str(root/'scenes/one'),'scene':str(root/'scenes/one/exports/r1/scene.json'),'engines':['mujoco']}
p.loaded({'ok':True,'result':{'scenes':[row]}});assert p.scene_combo.currentData()['revision']=='r1'
assert not p.engine.model().item(1).isEnabled()and 'project-one'in p.scene_combo.currentText()
(root/'scenes/one').mkdir(parents=True);(root/'scenes/one/project.yaml').write_text('owned')
p.refresh_scenes(force=True);assert calls[-1][0]=='session_execution_scenes'and not p.client.active()
p.client.running=True;n=len(calls);p.refresh_scenes(force=True);assert len(calls)==n
p.client.running=False;p.template={'ready':True};p.project={'project':'old'};p.loaded({'ok':True,'result':{'scenes':[]}});p.buttons();assert p.template is None and p.project is None and not p.connect_button.isEnabled()
p.stop_timers();p.close()
''',tmp_path)

def test_real_sim_displays_simulated_state_separately_from_follower_measurement(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.real_sim_page import RealSimPage
app=QApplication([]);p=RealSimPage('/no/worker','modules',Path(sys.argv[1]));p.job.process.kill();p.job.process.waitForFinished(1000)
p.client.running=True
p.update_progress({'session_state':'OBSERVING','q_measured':[1.,0.,0.,0.,0.,0.],
 'simulation':{'applied_sim_joint_rad':[.9,.2,0.,0.,0.,0.],'sim_target_joint_rad':[1.,0.,0.,0.,0.,0.],
 'sim_joint_delta_rad':[-.1,.2,0.,0.,0.,0.],'physics_steps':10,'simulation_time_s':1.}})
assert '1.0000' in p.measured.text() and '0.9000, 0.2000' in p.simulated.text()
assert '최대 추종 차이 0.2000rad' in p.simulated.text()
p.client.running=False;p.ended('completed');assert p.simulated.text().endswith('—')
p.stop_timers();p.close();app.processEvents()
''',tmp_path)


# Teleop contract

def test_teleop_start_has_no_numeric_setup_or_device_fields(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);w=Window('/no/worker',Path(sys.argv[1])/'modules',Path(sys.argv[1])/'workspace');w.show();app.processEvents();p=w.sessions['capture']
assert not hasattr(p.settings,'motion_limits')
p.client.running=True;p.client.stage='capture_session';p.last_progress={'session_state':'OBSERVING','teleoperation_available':True};sent=[];p.client.send=lambda kind,payload=None:sent.append((kind,payload));p.buttons(True)
p.connect_button.click();assert sent==[('teleop_start',None)]
p.client.running=False;w.close();app.processEvents()
''',tmp_path)


# Ui restoration

def ui_restoration_qt(script,tmp_path):
    result=subprocess.run([UI,'-B','-c',script,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr

def test_dedicated_hardware_tabs_preserve_precision_and_require_explicit_motion_approval(tmp_path):
    ui_restoration_qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication,QPushButton
from robot_learning_workbench.ui.app import Window
app=QApplication([]);w=Window('/no/worker',Path(sys.argv[1])/'modules',Path(sys.argv[1])/'space');w.show();app.processEvents()
c=w.sessions['capture'];r=w.sessions['real_sim'];p=w.sessions['precision']
assert hasattr(c,'snapshot_table')and hasattr(c,'client')
assert set(r.previews)=={'side','wrist','sim_side','sim_wrist'}
assert not c.connect_button.isEnabled()and not hasattr(c,'start_teleop_button')and not hasattr(r,'start_teleop_button')
assert p.references.columnCount()==6 and not p.record.isEnabled()and not p.save_as_button.isEnabled()
for page in (w.workflows['real_evaluation'],):
    assert not any(b.isEnabled() and any(word in b.text()for word in ('힘 풀기','Home','Start Teleop','Torque Enable'))for b in page.findChildren(QPushButton))
assert w.navigation.item(w.page_rows['Data Curation']).isHidden()
w.curation_shortcut.click();app.processEvents();assert w.curation_dialog.isVisible()
w.curation_dialog.close();w.close();app.processEvents()
''',tmp_path)

# Names used by fixtures imported from the original sections.
qt = ui_restoration_qt
