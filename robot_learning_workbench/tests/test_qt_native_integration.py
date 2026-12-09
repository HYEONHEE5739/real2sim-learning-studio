"""Offscreen Studio flows that use real native packages or renderers."""

import hashlib
import json
import numpy as np
import os
import pytest
import subprocess
import sys
import yaml

from collections import deque
from copy import deepcopy
from pathlib import Path
from real2sim_builder.export import export_revision
from real2sim_builder.files import write
from robot_learning_workbench.engines.mujoco.placement_preview import load_revision
from robot_learning_workbench.tasks import placement
from robot_learning_workbench.ui.session_operations import execution_scenes, real_sim_setup
from test_mujoco_model import native_reconstruction_execution_native_project as native_project


# Placement editor

ROOT = Path(__file__).resolve().parents[2]

QT = ROOT/'workbench_runs/runtime/qt/bin/python3.11'

MODULES = ROOT/'robot_learning_workbench/task_modules.yaml'

@pytest.fixture
def package(tmp_path):
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import write
    from test_mujoco_model import native_reconstruction_execution_native_project as native_project

    _,project,_=native_project(tmp_path)
    scene=project.scene
    scene['objects'][1].update(id='red_block',spawn='recipe')
    for name,role,position,size in (
        ('paper','workspace',(.10,.20,.0012),(.18,.16,.0024)),
        ('cup_far','receptacle',(-.185,-.20,.04),(.05,.05,.08)),
    ):
        obj=deepcopy(scene['objects'][0])
        obj.update(id=name,role=role)
        matrix=np.eye(4)
        matrix[:3,3]=position
        if name=='paper':
            matrix[:3,:3]=placement.yaw_matrix(np.deg2rad(17.))
        obj['pose']['value']=matrix.tolist()
        obj['dimensions']['value']=list(size)
        scene['objects'].append(obj)
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    export_revision(project,destination=project.root/'exports/ui-placement',revision='ui-placement',
                    allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    return load_revision(project.root,'ui-placement')

def test_registered_project_qt_apply_prepare_and_reload(tmp_path):
    project_path=os.environ.get('REAL2SIM_PLACEMENT_TEST_PROJECT')
    if not project_path or not QT.is_file():pytest.skip('Explicit read-only project and Workbench Qt required')
    from robot_learning_workbench.cli import prepare
    from robot_learning_workbench.engines.mujoco.source import reset_placements, resolved_model_config
    from robot_learning_workbench.engines.mujoco.model import build_model
    from robot_learning_workbench.engines.mujoco.state import restore_episode
    import mujoco

    project=Path(project_path)
    try:
        package=load_revision(project,'refit_001-modular-isaac-mujoco')
    except ValueError:
        package=load_revision(project)
    files=[project/'project.yaml',package.root/'manifest.json',*(package.root/f.path for f in package.files)]
    before={path:hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    script=tmp_path/'source.yaml'
    before_yaml=dict(schema_version=1,stage='source',engine='mujoco',inputs={'scene':str(project),
        'scene_revision':package.identity.revision},execution={'single_task':'Put the red block in the near cup.',
        'num_episodes':1,'episode_time_s':5.0},output={'directory':str(tmp_path/'source')},objects={},functions={})
    script.write_text(yaml.safe_dump(before_yaml,sort_keys=False))
    screenshot=tmp_path/'placement-editor.png'
    saved=tmp_path/'saved.yaml'
    snapshot=tmp_path/'preview.json'
    code="""
from pathlib import Path
import json,sys,time
import yaml
from PyQt6.QtCore import Qt,QCoreApplication,QEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication,QFileDialog
from robot_learning_workbench.ui.placement_editor import PlacementEditor
from robot_learning_workbench.ui.source_page import SourcePage
from robot_learning_workbench.ui.theme import STYLE
app=QApplication([])
app.setQuitOnLastWindowClosed(False)
root,python,modules,script,saved,screenshot,snapshot=sys.argv[1:]
app.setStyleSheet(STYLE)
page=SourcePage(python,modules,Path(root))
page.resize(1440,900)
page.show()
settings=page.settings
settings.editor.load(script)
paths=[];settings.apply_requested.connect(paths.append)
def wait(check):
    end=time.monotonic()+15
    while time.monotonic()<end:
        app.processEvents()
        if check():return
        time.sleep(.01)
    raise AssertionError(page.state.text()+' / '+page.log.toPlainText()[-1800:])
settings.placement_button.click()
dialog=settings.findChild(PlacementEditor)
assert dialog is not None
wait(lambda:dialog.apply.isEnabled())
red=next(dialog.items.item(i) for i in range(dialog.items.count())
         if dialog.items.item(i).data(Qt.ItemDataRole.UserRole)=='red_block')
red.setCheckState(Qt.CheckState.Checked)
wait(lambda:dialog.apply.isEnabled() and 'red_block' in dialog.state['objects'])
for mode in ('Top-Down','Side Cam','3D Free'):
    dialog.views[mode].click()
    wait(lambda:dialog.apply.isEnabled() and dialog.state['view']==mode)
    assert not dialog.viewport.image.isNull()
    if mode!='3D Free':
        assert dialog.grab().save(str(Path(screenshot).with_name(mode.lower().replace(' ','-')+'.png')))
dialog.send('edit',surface='desk / paper',xy=[0.,0.])
wait(lambda:dialog.apply.isEnabled())
def yaw(angle):
    return dialog.apply.isEnabled() and abs(dialog.state.get('yaw_deg',-1)-angle)<1e-8
dialog.yaw_input.setValue(76.25)
wait(lambda:yaw(76.25))
dialog.yaw_snap.click()
wait(lambda:yaw(90.))
dialog.yaw_next.click()
wait(lambda:yaw(180.))
dialog.yaw_previous.click()
wait(lambda:yaw(90.))
dialog.viewport.setFocus()
QTest.keyClick(dialog.viewport,Qt.Key.Key_E,Qt.KeyboardModifier.ShiftModifier)
wait(lambda:yaw(180.))
QTest.keyClick(dialog.viewport,Qt.Key.Key_Q)
wait(lambda:yaw(175.))
dialog.yaw_slider.setValue(270)
wait(lambda:yaw(270.))
assert abs(yaml.safe_load(dialog.live.toPlainText())['objects']['red_block']['placement']['params']['yaw_rad']-4.71238898038469)<1e-12
cup=next(dialog.items.item(i) for i in range(dialog.items.count())
         if dialog.items.item(i).data(Qt.ItemDataRole.UserRole) in ('cup_2','cup_far'))
dialog.items.setCurrentItem(cup)
wait(lambda:dialog.apply.isEnabled() and dialog.state['selected'] in ('cup_2','cup_far'))
assert not dialog.yaw_input.isEnabled()
assert dialog.grab().save(str(Path(screenshot).with_name('selected-cup.png')))
QTest.keyClick(dialog.viewport,Qt.Key.Key_Escape)
wait(lambda:dialog.apply.isEnabled() and dialog.state['selected'] is None)
dialog.items.setCurrentItem(red)
wait(lambda:yaw(270.))
assert dialog.grab().save(screenshot)
Path(snapshot).write_text(json.dumps(dialog.state))
QFileDialog.getSaveFileName=lambda *a,**k:(saved,'')
dialog.apply.click()
assert paths==[Path(saved)] and not dialog.isVisible()
wait(lambda:page.ready is not None or not page.busy)
# The offline runner hides /dev. The genuine Source USB preflight may
# therefore block after the Recipe has been successfully saved and parsed.
assert page.ready is not None or 'USB identity missing or not unique' in page.state.text(),(
    page.state.text(),page.log.toPlainText())
QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
settings.editor.load(saved)
settings.placement_button.click()
dialog=settings.findChild(PlacementEditor)
wait(lambda:dialog.apply.isEnabled())
red=next(dialog.items.item(i) for i in range(dialog.items.count())
         if dialog.items.item(i).data(Qt.ItemDataRole.UserRole)=='red_block')
dialog.items.setCurrentItem(red)
wait(lambda:yaw(270.))
assert json.loads(Path(snapshot).read_text())['xyz']==dialog.state['xyz']
dialog.close()
if settings.catalog.process.state().value:
    settings.catalog.process.waitForFinished(3000)
page.close()
"""
    result=subprocess.run([str(QT),'-B','-c',code,str(tmp_path),sys.executable,str(MODULES),str(script),
                           str(saved),str(screenshot),str(snapshot)],capture_output=True,text=True,timeout=90)
    assert result.returncode==0,result.stdout+result.stderr
    assert screenshot.stat().st_size>20_000
    saved_doc=yaml.safe_load(saved.read_text())
    assert {k:v for k,v in saved_doc.items() if k!='objects'}=={k:v for k,v in before_yaml.items() if k!='objects'}
    assert saved_doc['objects']['red_block']['placement']['params']['yaw_rad']==pytest.approx(1.5*np.pi)
    plan=prepare(saved,task_modules=MODULES)
    config=resolved_model_config(plan)
    model,bindings=build_model(plan.scene,config)
    state=mujoco.MjData(model)
    restore_episode(model,state,bindings,None)
    reset_placements(plan,model,state,bindings)
    xyz=json.loads(snapshot.read_text())['xyz']
    np.testing.assert_allclose(state.xpos[bindings.object_body_ids['red_block']],xyz,atol=1e-10)
    from scene_contract.transforms import resolve_transform
    paper=resolve_transform(plan.scene.scene['frames'],source='object_paper',target='world')
    np.testing.assert_allclose(state.xmat[bindings.object_body_ids['red_block']].reshape(3,3),
                               paper[:3,:3]@placement.yaw_matrix(1.5*np.pi),atol=1e-10)
    assert {path:hashlib.sha256(path.read_bytes()).hexdigest() for path in files}==before


# Scene selection performance

@pytest.fixture
def exported_scene(tmp_path):
    workspace, project, _ = native_project(tmp_path)
    destination = project.root / "exports" / "selection-review"
    identity = export_revision(project, destination=destination, revision="selection_review", allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    return workspace, project, destination, identity

def _bind_synthetic_configuration(workspace, project):
    from robot_learning_workbench.robot.registration import bind_configuration, save_configuration

    root = workspace / "devices" / "synthetic-inputs"
    root.mkdir(parents=True)
    sdk = root / "sdk.json"
    write(sdk, {})
    device = root / "device.json"
    write(device, {"role": "follower", "calibration_path": str(sdk)})
    calibration = root / "precision.json"
    write(calibration, {"synthetic": True})
    cameras = root / "cameras.json"
    write(cameras, {"cameras": {}})
    model = root / "robot.urdf"
    model.write_text('<robot name="synthetic"><link name="base"/></robot>')
    # Selection resolves these owned paths. Device validation remains pending.
    configuration = save_configuration(workspace, "Synthetic selection", {
        "schema_version": 1, "stage": "scene_capture",
        "inputs": {"device_profile": str(device), "calibration_profile": str(calibration),
                   "camera_config": str(cameras), "robot_model": str(model)},
        "execution": {"device_source": "memory"}, "output": {"directory": "unused"},
    })
    bind_configuration(project.root, configuration, workspace)
    return configuration

def test_unchanged_successful_ui_selection_does_not_start_duplicate_setup_jobs(exported_scene, tmp_path):
    from test_qt_shell import ui_restoration_qt as qt

    workspace, project, destination, _ = exported_scene
    _bind_synthetic_configuration(workspace, project)
    row = execution_scenes(workspace)["scenes"][0]
    setup = real_sim_setup(workspace, project.root, destination / "scene.json", "mujoco")
    (tmp_path / "ui-selection.json").write_text(json.dumps({"workspace": str(workspace), "row": row, "setup": setup}))
    qt('''
import json
from pathlib import Path
import sys
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.real_sim_page import RealSimPage

app = QApplication([])
data = json.loads((Path(sys.argv[1]) / 'ui-selection.json').read_text())
calls = []
def record_start(self, operation, **arguments):
    calls.append(operation)

with patch.object(BackendJob, 'start', record_start):
    page = RealSimPage(sys.executable, [], Path(data['workspace']))
    page.stop_timers()
    try:
        page.scene_combo.blockSignals(True)
        page.scene_combo.addItem('Synthetic review', data['row'])
        page.scene_combo.blockSignals(False)
        calls.clear()
        page.load_selected()
        assert calls == ['session_real_setup']
        page.loaded({'ok': True, 'result': data['setup']})
        assert page.template == data['setup']['recipe']
        calls.clear()

        page.load_selected()
        page.load_selected()

        assert not calls, 'Unchanged successful selection started duplicate setup jobs: ' + repr(calls)
        assert page.template == data['setup']['recipe']
    finally:
        page.stop_timers()
        page.close()
        app.processEvents()
''', tmp_path)

def test_real_sim_refreshes_existing_selector_after_external_package_removal(exported_scene):
    from test_qt_shell import ui_restoration_qt as qt

    workspace, project, _, _=exported_scene
    config=_bind_synthetic_configuration(workspace,project)
    (config.parent/'effective_calibration.json').write_text('[')
    qt('''
import sys,time
from pathlib import Path
from shutil import rmtree
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.real_sim_page import RealSimPage
root=Path(sys.argv[1])
app=QApplication([])
page=RealSimPage(sys.executable,root/'modules.yaml',root)
page.show()

def until(condition):
    deadline=time.monotonic()+12
    while not condition() and time.monotonic()<deadline:
        app.processEvents()
        QTest.qWait(20)
    assert condition(),page.capture_hint.text()

until(lambda: page.scene_combo.count()==1 and page.template is not None)
assert not page.selected_correction['available'] and page.selected_correction['reason']
scene=Path(page.scene_combo.currentData()['scene'])
rmtree(scene.parent)
until(lambda: page.scene_combo.count()==0)
assert page.template is None and not page.connect_button.isEnabled()
page.stop_timers();page.close()
''',workspace)

def test_refit_and_project_revision_catalogs_load_in_backend(exported_scene):
    from test_qt_lifecycle import qt

    workspace, project, destination, identity = exported_scene
    write(workspace / 'ui-fixture.json', {'project':str(project.root),
          'source':str(destination/'scene.json'), 'revision':identity.revision})
    qt('''
from PyQt6.QtWidgets import QComboBox
from real2sim_builder.files import read
from real2sim_builder.project import Project
from real2sim_builder.ui_refit_inputs import RefitInputs
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.snapshot_table import SnapshotTable

def until(condition):
    for _ in range(500):
        if condition():break
        QTest.qWait(10)
    assert condition()

fixture = read(root/'ui-fixture.json')
table = SnapshotTable(paired=True)
table.insertColumn(table.columnCount())
refit = RefitInputs(Project(fixture['project'], read_only=True), fixture['source'], [], table,
                    catalog_job=BackendJob(backend))
refit.change_source()
assert refit.identity is None and refit.loading
until(lambda:not refit.loading)
assert refit.identity['revision']==fixture['revision']
assert refit.request()['refit_capture_ids']==[]

engine=QComboBox();engine.addItem('mujoco')
settings=PipelineSettings('annotation',backend,root,engine)
settings.refresh_project_revisions(Path(fixture['project']),select=True)
assert settings.revision.count()<=1
until(lambda:settings.editor.data()['inputs'].get('scene_revision')==fixture['revision'])
settings.close()
refit.close()
''', workspace)


# Ui idle performance

def test_zoom_commands_batch_only_adjacent_wheel_events(monkeypatch):
    pytest.importorskip("PyQt6")
    from PyQt6.QtCore import QProcess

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
