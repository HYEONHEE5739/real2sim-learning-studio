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
    from authoring_fixture import _owned_camera_pair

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
initial=workspace/'devices/so-101-device/capture.yaml'
project=execute('session_new_project', {'directory':str(workspace/'scenes'), 'name':'Initial', 'configuration':str(initial)})
page.project_result({'ok':True, 'result':project})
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

def test_joint_save_preserves_project_selection_until_explicit_binding(tmp_path, monkeypatch):
    from authoring_fixture import measured_pair

    measured_pair(tmp_path, monkeypatch)
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.robot.registration import bound_configuration
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
root=Path(sys.argv[1])
BackendJob.start=lambda *a,**k:None
w=Window('/no/worker',root/'modules',root)
capture=w.sessions['capture']
project=root/'scenes/demo'
previous=bound_configuration(project,root)
new=root/'devices/repeat/capture.yaml'
capture.project=dict(project=str(project),configuration_path=str(previous))
capture.settings.load_recipe(previous)
saved=dict(source_configuration_path=str(previous),configuration_path=str(new))
w.sessions['precision'].profile_saved.emit(saved)
assert capture.settings.saved_recipe==previous
assert capture.project['configuration_path']==str(previous)
assert '프로젝트' in w.statusBar().currentMessage()
w.sessions['precision'].bound(dict(ok=True,result=dict(project=str(project),path=str(new))))
assert capture.settings.saved_recipe==new and capture.project['configuration_path']==str(new)
assert new.parent.name in capture.device_state.text()
capture.project=None
capture.settings.load_recipe(previous)
w.sessions['precision'].profile_saved.emit(saved)
assert capture.settings.saved_recipe==new
w.close()
''', tmp_path)


def test_advanced_save_preserves_published_calibration_binding_and_legacy_copy(tmp_path, monkeypatch):
    from authoring_fixture import measured_pair

    measured_pair(tmp_path, monkeypatch)
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.device_setup import DeviceSetup
app=QApplication([])
root=Path(sys.argv[1])
setup=DeviceSetup(root,'/no/worker','modules')
requests=[]
setup.request=lambda op,**args:requests.append((op,args))
sealed=root/'devices/repeat/capture.yaml'
setup.load_recipe(sealed)
setup.save_advanced()
assert not requests and '보정본' in setup.status.text()
assert setup.saved_recipe==sealed and setup.recipe()['inputs']['calibration_profile']
setup.load_recipe(root/'devices/pair/capture.yaml')
setup.save_advanced()
assert len(requests)==1 and requests[0][0]=='session_device_save'
assert requests[0][1]['recipe']==setup.advanced.data()
setup.close()
''', tmp_path)


def test_device_and_precision_selectors_isolate_removed_or_broken_inputs(tmp_path):
    from shutil import rmtree
    from real2sim_builder.files import read, write
    from robot_learning_workbench.robot.registration import catalog_configurations, validate_device_configuration
    from authoring_fixture import _owned_camera_pair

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

def test_real_sim_needs_explicit_click_after_scene_ready(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
app=QApplication([]);w=Window('/no/worker',Path(sys.argv[1])/'modules',Path(sys.argv[1])/'workspace');w.tabs.setCurrentIndex(1);w.show();app.processEvents();p=w.sessions['real_sim']
p.client.timer.stop()  # The test supplies progress directly, without a worker handle.
p.client.running=True;p.client.stage='paired_session';sent=[];p.client.send=lambda kind,payload=None:sent.append((kind,payload))
p.update_progress({'session_state':'CONNECTING','teleoperation_available':True});app.processEvents();assert sent==[]
p.update_progress({'session_state':'OBSERVING','teleoperation_available':True});app.processEvents()
assert not sent and not p.connect_button.isEnabled()
p.update_progress({'teleop_offer':dict(action='follow',request_id='fresh')})
assert not sent and p.connect_button.text()=='Teleop 시작'
p.connect_button.click()
assert [row[0]for row in sent]==['teleop_start']
p.update_progress({'session_state':'OBSERVING','teleoperation_available':True});app.processEvents();assert len(sent)==1 and not p.connect_button.isEnabled()
p.update_progress({'session_state':'TELEOP_ACTIVE','teleop_active':True,'teleoperation_available':True});w.tabs.setCurrentIndex(0);app.processEvents()
assert sent[-1][0]=='teleop_stop'
p.client.running=False;w.close();app.processEvents()
''',tmp_path)


# Precision ui

def test_calibration_has_no_reference_editor_or_implicit_workspace_writes(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication,QPushButton
from robot_learning_workbench.ui.precision_page import PrecisionPage
app=QApplication([])
root=Path(sys.argv[1])
p=PrecisionPage('/unused',root/'modules',root)
p.refresh()
assert not any(hasattr(p,k) for k in ('references','save_as_button','legacy_toggle','profile_file'))
assert not any('기준점' in b.text() for b in p.findChildren(QPushButton))
assert not any(root.glob('**/*.sqlite3')) and not (root/'calibration').exists()
assert not p.fresh.isEnabled() and len(p.checks)==6
p.close()
''',tmp_path)


def test_calibration_error_retains_first_failure_and_log(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.precision_page import PrecisionPage
app=QApplication([])
p=PrecisionPage('/unused','modules',Path(sys.argv[1]))
p.client.handle={'run_id':'expected','run_dir':'/logs/worker'}
p.prompt={'step':'measure','active':'shoulder_pan'}
p.update_progress({'calibration_notice':'encoder fault'})
p.ended('failed')
p.error('worker process exited with 1')
for text in ('encoder fault','shoulder_pan','measure','Follower','/logs/worker'):
 assert text in p.state.text()
p.failure=''
p.client.running=True
p.client.send=lambda *args:'reply'
p.selected={'elbow_flex'}
p.prompt={'step':'apply','id':'current'}
p.send(p.prompt,'APPLY')
assert p.prompt is None
p.client.running=False
p.update_progress({'calibration_notice':'EEPROM fault'})
p.ended('failed')
for text in ('EEPROM fault','elbow_flex','승인','/logs/worker'):
 assert text in p.state.text(),p.state.text()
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
scene=Path(row['scene'])
scene.parent.mkdir(parents=True)
scene.write_text('{}')
p.loaded({'ok':True,'result':{'scenes':[row]}});assert p.scene_combo.currentData()['revision']=='r1'
assert not p.engine.model().item(1).isEnabled()and 'project-one'in p.scene_combo.currentText()
(root/'scenes/one/project.yaml').write_text('owned')
p.refresh_scenes(force=True);assert calls[-1][0]=='session_execution_scenes'and not p.client.active()
p.client.running=True;n=len(calls);p.refresh_scenes(force=True);assert len(calls)==n
p.client.running=False;p.template={'ready':True};p.project={'project':'old'};p.loaded({'ok':True,'result':{'scenes':[]}});p.buttons();assert p.template is None and p.project is None and not p.connect_button.isEnabled()
scene.unlink()
p.loaded({'ok':True,'result':{'scenes':[row]}})
assert p.scene_combo.count()==0 and not p.connect_button.isEnabled()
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
p.client.running=True;p.client.stage='capture_session';p.last_progress={'session_state':'OBSERVING','teleoperation_available':True,'teleop_offer':dict(action='follow',request_id='now')};sent=[];p.client.send=lambda kind,payload=None:sent.append((kind,payload));p.buttons(True)
p.connect_button.click()
(kind,payload),=sent
assert kind=='teleop_start' and set(payload)=={'request_id','requested_ns'}
assert payload['request_id']=='now' and payload['requested_ns']>0
p.client.running=False;w.close();app.processEvents()
''',tmp_path)


# Ui restoration

def ui_restoration_qt(script,tmp_path):
    result=subprocess.run([UI,'-B','-c',script,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=40)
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
assert not hasattr(p,'correction') and not hasattr(p,'tabs') and p.scroll.widget()
assert len(p.zero)==6 and not any(b.isEnabled() for b in p.zero.values()) and not p.finish.isEnabled()
for page in (w.workflows['real_evaluation'],):
    assert not any(b.isEnabled() and any(word in b.text()for word in ('힘 풀기','Home','Start Teleop','Torque Enable'))for b in page.findChildren(QPushButton))
assert w.navigation.item(w.page_rows['Data Curation']).isHidden()
w.curation_shortcut.click();app.processEvents();assert w.curation_dialog.isVisible()
w.curation_dialog.close();w.close();app.processEvents()
''',tmp_path)

# Names used by fixtures imported from the original sections.
qt = ui_restoration_qt


def test_precision_fresh_zero_and_p2_share_tab_without_teleop(tmp_path):
    qt('''
from pathlib import Path
import sys,yaml,json
from PyQt6.QtWidgets import QApplication,QMessageBox
from robot_learning_workbench.ui.precision_page import PrecisionPage
app=QApplication([])
root=Path(sys.argv[1])
cfg=root/'devices'/'new'/'capture.yaml'
cfg.parent.mkdir(parents=True)
cfg.write_text(yaml.safe_dump({'stage':'scene_capture','execution':{'device_source':'hardware'},
 'inputs':dict(device_profile='follower.json',leader_device_profile='leader.json',robot_model='arm.urdf',
               calibration_profile='profile.json',camera_config='cameras.json')}))
p=PrecisionPage(sys.executable,root/'modules',root)
calls=[]
p.client.connect_session=lambda path:calls.append(yaml.safe_load(Path(path).read_text()))
QMessageBox.warning=lambda *a:QMessageBox.StandardButton.Yes
p.role.setCurrentIndex(1)
p.fresh.click()
assert set(calls[-1]['inputs'])=={'configuration','device_profile','robot_model'}
assert calls[-1]['inputs']['device_profile'].endswith('leader.json')
assert calls[-1]['stage']=='sdk_calibration'
p.client.running=True
p.client.handle={'run_id':'test'}
sent=[]
p.client.send=lambda kind,payload:sent.append((kind,payload)) or str(len(sent))
rows={name:dict(selected=True,current_raw=2000) for name in p.checks}
def update(identity,active=None):
 p.update_progress({'calibration_prompt':dict(id=identity,role='leader',step='measure',
                   active=active,rows=rows,text='test')})
update('a')
assert p.active() and not p.select_all.isEnabled()
p.zero['wrist_flex'].click()
assert sent[-1][0]=='calibration_response' and sent[-1][1]['prompt_id']=='a'
assert json.loads(sent[-1][1]['response'])=={'action':'zero','joint':'wrist_flex'}
update('a')
p.zero['wrist_flex'].click()
assert len(sent)==1 and not p.save['wrist_flex'].isEnabled()
p.received(dict(kind='command_ack',payload=dict(status='completed',command_id='1')))
rows['wrist_flex'].update(current_rad=0.,zero_raw=2000,min_raw=2000,min_rad=0.,max_raw=2000,max_rad=0.)
update('b','wrist_flex')
assert p.values['wrist_flex']['zero'].text()=='2000' and p.gauge.row['max_raw']==2000
p.save['wrist_flex'].click()
assert json.loads(sent[-1][1]['response'])=={'action':'save','joint':'wrist_flex'}
p.received(dict(kind='command_ack',payload=dict(status='rejected',command_id='2',reason='측정 부족')))
assert '측정 부족' in p.state.text() and not p.finish.isEnabled()
update('c')
p.zero['gripper'].click()
assert json.loads(sent[-1][1]['response'])==dict(action='zero',joint='gripper')
p.received(dict(kind='command_ack',payload=dict(status='completed',command_id='3')))
rows['gripper'].update(current_rad=.5,zero_raw=2000,min_raw=2000,min_rad=0.,max_raw=2326,max_rad=.5)
update('d','gripper')
p.save['gripper'].click()
assert json.loads(sent[-1][1]['response'])==dict(action='save',joint='gripper')
p.client.running=False
p.ended('cancelled')
assert not p.active() and len(calls)==1
p.close()
''',tmp_path)


def test_precision_reopens_published_set_and_confirms_only_selected_axis(tmp_path, monkeypatch):
    from authoring_fixture import measured_pair
    saved = measured_pair(tmp_path, monkeypatch)
    assert saved.is_file()
    qt('''
from pathlib import Path
import sys,json
from PyQt6.QtWidgets import QApplication,QMessageBox,QInputDialog
from robot_learning_workbench.ui.precision_page import PrecisionPage
app=QApplication([])
p=PrecisionPage(sys.executable,Path(sys.argv[1])/'modules',Path(sys.argv[1]))
assert 'r003' in p.axis_version.text() and 'so101-' in p.axis_version.text()
assert len(p.baseline)==6 and p.checks['gripper'].isEnabled()
assert p.values['gripper']['zero'].text()=='2047' and '°' in p.values['gripper']['max'].text()
existing=p.configuration.currentIndex()
p.configuration.setCurrentIndex(-1)
assert not p.baseline and not p.fresh.isEnabled()
assert p.configuration.isEnabled() and p.role.isEnabled()
p.configuration.setCurrentIndex(existing)
assert p.fresh.isEnabled() and len(p.baseline)==6
calls=[]
p.client.connect_session=lambda path:calls.append(path)
QMessageBox.warning=lambda *a:QMessageBox.StandardButton.Yes
QMessageBox.question=lambda *a:QMessageBox.StandardButton.Ok
p.select_all.click()
assert not p.selected and not p.fresh.isEnabled() and '선택하세요' in p.summary.text()
p.checks['elbow_flex'].click()
p.row_headers['wrist_roll'].click()
assert p.selected=={'elbow_flex'} and p.detail_joint=='wrist_roll'
p.fresh.click()
assert calls
p.client.running=True
p.client.handle={'run_id':'test'}
sent=[]
p.client.send=lambda kind,payload:sent.append((kind,payload)) or str(len(sent))
p.client.cancel=lambda:sent.append('cancel')
p.update_progress({'calibration_prompt':dict(id='start',role='follower',step='start',text='test')})
app.processEvents()
assert json.loads(sent[-1][1]['response'])['selected']==['elbow_flex']
p.received(dict(kind='command_ack',payload=dict(status='completed',command_id='1')))
rows={n:dict(row,selected=n=='elbow_flex',saved=n=='elbow_flex') for n,row in p.baseline.items()}
p.update_progress({'calibration_prompt':dict(id='measure',role='follower',step='measure',partial=True,rows=rows,text='ready')})
assert p.finish.isEnabled() and '저장됨' in p.states['elbow_flex'].text()
QMessageBox.question=lambda *a:QMessageBox.StandardButton.Cancel
p.checks['elbow_flex'].click()
assert p.checks['elbow_flex'].isChecked() and len(sent)==1
p.finish.click()
assert json.loads(sent[-1][1]['response'])['action']=='finish'
p.received(dict(kind='command_ack',payload=dict(status='completed',command_id='2')))
p.update_progress({'calibration_prompt':dict(id='retry',role='follower',step='measure',retry=True,rows=rows,text='관측 초과')})
assert p.finish.isEnabled() and not p.zero['elbow_flex'].isEnabled() and not p.select_all.isEnabled()
assert p.values['elbow_flex']['zero'].text()=='2047' and '저장됨' in p.states['elbow_flex'].text()
QInputDialog.getText=lambda *a:('APPLY',False)
p.update_progress({'calibration_prompt':dict(id='apply',role='follower',step='apply',text='APPLY',rows=rows)})
app.processEvents()
assert sent[-1]=='cancel' and len(sent)==3
p.client.running=False
p.ended('cancelled')
assert 'r003' in p.axis_version.text()
signals=[]
p.profile_saved.connect(signals.append)
p.bound(dict(ok=True,result=dict(project='/project',path='/devices/new/capture.yaml')))
assert len(signals)==1 and signals[0]['configuration_path']=='/devices/new/capture.yaml'
assert signals[0]['project']=='/project'
assert not any(m in sys.modules for m in ('serial','lerobot','torch','mujoco'))
p.close()
''',tmp_path)


def test_gripper_marker_and_degrees_from_zero_show_urdf(tmp_path):
    qt('''
import json, math, sys, yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.robot.sdk_calibration import JOINTS, _Sweep
app = QApplication([])
root = Path(sys.argv[1])
device = root/'devices'/'example'
device.mkdir(parents=True)
model = root/'arm.urdf'
limits = [(-115,115),(-105,105),(-105,95),(-100,100),(-160,160),(-10,100)]
model.write_text('<robot>' + ''.join(
 f'<joint name="{n}" type="revolute"><parent link="a"/><child link="b"/><origin/><axis xyz="0 0 1"/>'
 f'<limit lower="{math.radians(lo)}" upper="{math.radians(hi)}"/></joint>'
 for n,(lo,hi) in zip(JOINTS, limits)) + '</robot>')
cfg = device/'capture.yaml'
(device/'sdk.json').write_text('{}')
(device/'follower.json').write_text(json.dumps(dict(role='follower',calibration_path=str(device/'sdk.json'),
    sdk=dict(id='sdk',calibration_dir=str(device)))))
(device/'cameras.json').write_text(json.dumps(dict(cameras={n:dict(index_or_path=n) for n in ('side','wrist')})))
cfg.write_text(yaml.safe_dump(dict(stage='scene_capture',execution=dict(device_source='hardware'),
    inputs=dict(device_profile='follower.json',camera_config='cameras.json',robot_model='../../arm.urdf'))))
BackendJob.start = lambda *a, **k: None
w = Window(sys.executable,root/'modules',root)
p = w.sessions['precision']
w.tabs.setCurrentWidget(p)
w.resize(1320,900)
w.show()
app.processEvents()
p.client.handle = dict(run_id='test')
p.client.running = True
p.inspect('gripper')
sweep = _Sweep(2021, 0, 4096, None)
for i,raw in enumerate((2021,2025,2500,2008)):
 if i:
  sweep.observe(raw,i)
 rows = {n:dict(selected=True,current_raw=2000) for n in JOINTS}
 rows['gripper'] = dict(sweep.row(raw),selected=True,saved=False,incomplete=sweep.incomplete(gripper=True))
 p.update_progress(dict(calibration_prompt=dict(id=str(i),step='measure',role='follower',
     text='그리퍼 영점 확정',active='gripper',rows=rows)))
 app.processEvents()
 assert p.values['gripper']['zero'].text() == '2021'
 expected = f'{(raw-2021)*360/4095:+.1f}°' if i else '0.0°'
 assert expected in p.detail_values['current'].text() and expected in p.values['gripper']['current'].text()
 assert p.save['gripper'].isEnabled() == (i>=3)
 assert '측정 중' in p.states['gripper'].text()
 for gauge in (p.gauges['gripper'],p.gauge):
  image = gauge.grab().toImage()
  x = image.width()/2 + (image.width()/2 - (22 if gauge.detailed else 8))*(raw-2021)/2048
  assert image.pixelColor(round(x),image.height()//2).name() == '#ffffff', raw
 if raw == 2008:
  assert w.grab().save(str(root/'gripper-degrees.png'))
assert not hasattr(p,'train') and not hasattr(p,'validation')
assert '+42.1°' in p.detail_values['max'].text() and '-1.1°' in p.detail_values['min'].text()
for name,(lo,hi) in zip(JOINTS,limits):
 label = p.urdf_labels[name]
 assert label.isVisible() and f'{lo}°' in label.text() and f'{hi}°' in label.text()
 assert label.width() >= label.sizeHint().width()
assert not p.scroll.horizontalScrollBar().maximum()
assert not p.scroll.verticalScrollBar().maximum()
p.client.running = False
p.configuration.setCurrentIndex(-1)
assert all('°' not in label.text() for label in p.urdf_labels.values())
w.close()
''',tmp_path)


def test_six_visible_rows_and_fixed_gauge_follow_verified_worker_samples(tmp_path, monkeypatch):
    from authoring_fixture import measured_pair
    measured_pair(tmp_path,monkeypatch)
    qt('''
from pathlib import Path
import math,sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.app import Window
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.robot.sdk_calibration import _Sweep
app=QApplication([])
root=Path(sys.argv[1])
BackendJob.start=lambda *a,**k:None
w=Window(sys.executable,root/'modules',root)
p=w.sessions['precision']
w.tabs.setCurrentWidget(p)
w.show()
app.processEvents()
p.role.setCurrentIndex(0)
p.client.handle={'run_id':'mock'}
p.client.running=True
p.inspect('elbow_flex')
rows={name:dict(p.baseline[name],current_raw=2047,current_rad=0.,selected=i<4,saved=i<2)
      for i,name in enumerate(p.checks)}
rows['wrist_flex']=dict(current_raw=2053,selected=True,saved=False)
sweep=_Sweep(2000,0,4096,math.tau/4095)
samples=(2000,1033,988,2000,3024,1636,1636,2150)
for i,raw in enumerate(samples):
 if i and i<6:
  sweep.observe(raw,i)
 row=rows['elbow_flex']=dict(sweep.row(raw),selected=True,saved=i>=6,incomplete=sweep.incomplete(False))
 p.update_progress({'calibration_prompt':dict(id=str(i),step='measure',role='follower',
    text='엘보 관절 · 범위 저장 완료' if i>=6 else '영점 확정 · 무리 없이 양쪽 방향으로 이동하세요.',
    active=None if i>=6 else 'elbow_flex',rows=rows,partial=True)})
 assert p.gauge.row==row and p.gauges['elbow_flex'].row==row
 if i>=5:
  assert row['min_raw']==988 and row['max_raw']==3024
 assert ('저장됨' in p.states['elbow_flex'].text())==(i>=6)
 for width,height in ((1320,900),(1920,1080)):
  w.resize(width,height)
  app.processEvents()
  scroll=p.scroll
  assert not scroll.horizontalScrollBar().maximum() and not scroll.verticalScrollBar().maximum()
  for button in [*p.zero.values(),*p.save.values(),p.finish]:
   assert button.isVisible() and button.width()>=button.sizeHint().width()
  assert w.grab().save(str(root/f'joint-{i}-{width}.png'))
p.client.running=False
w.close()
app.processEvents()
''',tmp_path)


def test_new_advanced_device_cannot_claim_a_taken_name(tmp_path):
    from robot_learning_workbench.robot.registration import save_configuration

    folder = tmp_path/'devices'/'robot-a'
    folder.mkdir(parents=True)
    for _ in range(2):
        try:
            save_configuration(tmp_path, 'Robot A', {'stage': 'scene_capture'})
        except ValueError as error:
            assert '이미' in str(error)
        else:
            raise AssertionError('Silently changed an explicit device name')
        assert list(folder.parent.iterdir()) == [folder]
        if folder.is_dir():
            folder.rmdir()
            folder.touch()
    folder.unlink()
    assert save_configuration(tmp_path, 'Robot A', {'stage': 'scene_capture'}) == folder/'capture.yaml'


def test_inverse_review_and_installation_require_operator_confirmation(tmp_path):
    qt('''
from pathlib import Path
import json, sys
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox, QPlainTextEdit, QPushButton
from robot_learning_workbench.ui.workflow import WorkflowPage
from robot_learning_workbench.ui.session_page import CapturePage
app=QApplication([])
root=Path(sys.argv[1])
page=WorkflowPage('real_evaluation','/no/worker','modules')
page.settings.base=lambda:root
page.settings.selected_revision=lambda:None
config = str(root/'capture.yaml')
page.editor.data=lambda:dict(inputs=dict(calibration_configuration=config,scene='scene.json'))
calls=[]
page.inverse_job.start=lambda op,**kw:calls.append((op,kw))
page.review_inverse.click()
assert calls==[('inverse_review',dict(configuration=config,scene=str(root/'scene.json'),action='review'))]
target=dict(setup=dict(usb_identity=dict(serial='F'),axis_order=['test']))
def render(dialog):
    buttons={b.text():b for b in dialog.findChildren(QPushButton)}
    approve=buttons['역변환 승인']
    if calls[-1][1].get('evidence'):
        assert approve.isEnabled()
        approve.click()
    else:
        assert not approve.isEnabled()
        evidence=next(entry for entry in dialog.findChildren(QPlainTextEdit) if not entry.isReadOnly())
        evidence.setPlainText(json.dumps(dict(inspection='bench',measurements=[])))
        buttons['오차·도달 범위 검증'].click()
QDialog.exec=render
QInputDialog.getText=lambda *a:('reviewer', True)
for state in (False, True):
    page.inverse_finished(dict(ok=True,result=dict(valid=state,issues=[],holdout_q=[],rows=[],target=target)))
    if not state:
        assert calls[-1][1]['evidence']['setup']==target
assert calls[-1][1]['action']=='approve' and calls[-1][1]['reviewer']=='reviewer'
page.inverse_finished(dict(ok=True,result=dict(status='approved',approved=True)))
assert page.inverse_status.text()=='approved'
QMessageBox.question=lambda *a:QMessageBox.StandardButton.Yes
page.revoke_inverse.click()
assert calls[-1][1]['action']=='revoke'
capture=CapturePage('/no/worker','modules',root)
device=capture.settings
device.saved_recipe=Path(config)
device.calibration_ref={'set_id':'real'}
device.dirty=False
device.request=lambda op,**kw:calls.append((op,kw))
proof=root/'proof.json'
proof.write_text(json.dumps(dict(follower_usb_identity={'serial':'F'},inspection='guard checked')))
QFileDialog.getOpenFileName=lambda *a:(str(proof),'')
QMessageBox.exec=lambda self:QMessageBox.StandardButton.No
device.choose_alignment()
assert calls[-1][1]['action']=='revoke'
QMessageBox.exec=lambda self:QMessageBox.StandardButton.Yes
device.choose_alignment()
assert calls[-1][0]=='set_alignment' and calls[-1][1]['path']==str(proof)
device.clear_alignment()
assert calls[-1][0]=='set_alignment' and 'path' not in calls[-1][1]
''',tmp_path)
