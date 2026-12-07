"""Recipe placement is exercised with real MuJoCo and the existing Qt/backend split."""
import hashlib
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest
import yaml

from robot_learning_workbench.engines.mujoco.placement_preview import PlacementPreview, load_revision
from robot_learning_workbench.tasks import placement

ROOT = Path(__file__).resolve().parents[2]
QT = ROOT/'workbench_runs/runtime/qt/bin/python3.11'
MODULES = ROOT/'robot_learning_workbench/task_modules.yaml'


@pytest.fixture
def package(tmp_path):
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import write
    from test_native_reconstruction_execution import native_project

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


def screen_point(view,world):
    camera=view.mj.mjv_averageCamera(*view.renderer.scene.camera)
    forward,up=camera.forward,camera.up
    right=np.cross(forward,up)
    delta=world-camera.pos
    factor=1 if camera.orthographic else camera.frustum_near/(delta@forward)
    height=camera.frustum_top-camera.frustum_bottom
    return (.5+(delta@right*factor-camera.frustum_center)/(height*4/3),
            (camera.frustum_top-delta@up*factor)/height)


@pytest.mark.parametrize('draw_fails', [False, True])
def test_worker_reopening_releases_first_context_before_drawing_next(monkeypatch, capsys, draw_fails):
    from io import StringIO
    from types import SimpleNamespace
    from robot_learning_workbench.engines.mujoco import placement_worker as worker

    lifecycle = []

    class Preview:
        def __init__(self, name, _objects):
            self.name = name
            self.package = SimpleNamespace(identity=SimpleNamespace(revision=name))
            self.surfaces = self.specs = {}

        def draw(self):
            lifecycle.append(('draw', self.name))
            if draw_fails and self.name == 'next':
                raise RuntimeError('fixture EGL failure')
            return np.zeros((1, 1, 3), dtype=np.uint8)

        def state(self):
            return {}

        def close(self):
            lifecycle.append(('close', self.name))

    monkeypatch.setattr(worker, 'PlacementPreview', Preview)
    monkeypatch.setattr(worker, 'load_revision', lambda path, _revision: path)
    names = ('first', 'next', 'recovered') if draw_fails else ('first', 'next')
    requests = [dict(op='open', args=dict(path=name, revision=name, project='fixture', objects={}))
                for name in names]
    monkeypatch.setattr(worker.sys, 'stdin', StringIO('\n'.join(map(json.dumps, requests))))
    worker.main()

    replies = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    expected = [(True, name) for name in names]
    if draw_fails:
        expected[1] = (False, None)
        assert replies[1]['message'] == 'fixture EGL failure'
    assert [(reply['ok'], reply.get('revision')) for reply in replies] == expected
    assert lifecycle == [(operation, name) for name in names for operation in ('draw', 'close')]


def test_render_pick_drag_and_contact_use_the_registered_model(package):
    view=PlacementPreview(package,{})
    try:
        assert 'red_block' not in view.bindings.object_body_ids
        view.toggle('red_block',True)
        images=[]
        for name in ('3D Free','Side Cam','Top-Down'):
            view.view=name
            image=view.draw().copy()
            assert image.shape==(480,640,3) and image.std()>10
            images.append(image)
        assert len({hashlib.sha256(image).digest() for image in images})==3
        assert view.renderer.scene.camera[0].orthographic
        eye=screen_point(view,view.poses['red_block'][:3,3])
        assert view.pick(*eye)=='red_block'
        target=screen_point(view,np.array([.1,.13,view.poses['red_block'][2,3]]))
        view.pointer('press',*eye,button='left')
        view.pointer('move',*target,button='left')
        view.pointer('release',*target,button='left')
        params=view.contact('red_block')
        np.testing.assert_allclose(view.poses['red_block'][:2,3],[.1,.13],atol=1e-7)
        local=np.linalg.solve(view.frame(params.frame)@params._context['support_pose'],view.poses['red_block'])
        bottom=min((part@local[:3,:3].T+local[:3,3])[:,2].min() for part in params._context['parts'])
        assert bottom==pytest.approx(0.,abs=1e-10)
        state=view.data.qpos.copy()
        view.check_settling()
        np.testing.assert_array_equal(view.data.qpos,state)
        view.pointer('press',*target,button='left')
        view.pointer('move',1.,0.,button='left')
        view.pointer('release',1.,0.,button='left')
        assert abs(view.poses['red_block'][1,3])<=.4-.03+1e-9
        moved=view.poses['red_block'].copy()
        view.toggle('red_block',False)
        assert 'red_block' not in view.bindings.object_body_ids
        view.toggle('red_block',True)
        np.testing.assert_array_equal(view.poses['red_block'],moved)
    finally:
        view.close()


def test_side_preview_matches_mujoco_observation_for_the_same_state(package):
    from robot_learning_workbench.engines.mujoco.rendering import camera_rgb

    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.select(None)
        initial_view=view.view
        view.view='Side Cam'
        shown=view.draw().copy()
        expected=camera_rgb(view.renderer,view.data,'side')
        np.testing.assert_array_equal(shown,expected)
        assert initial_view=='Side Cam'
        assert shown.shape==(480,640,3)
    finally:
        view.close()


def test_yaw_snap_aligns_to_rotated_paper_without_rotating_the_camera(package,tmp_path):
    from robot_learning_workbench.recipe import _function_bindings,read_recipe
    from robot_learning_workbench.tasks.registry import load_registry

    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.edit('red_block',surface='table / paper',xy=[0.,0.])
        view.objects['red_block']['placement']['params']['min_center_distance_m'] = .05
        paper=view.frame('object_paper')
        body=view.bindings.object_body_ids['red_block']
        initial_xy=view.data.xpos[body,:2].copy()
        view.draw()
        camera=view.renderer.scene.camera[0].pos.copy()
        for expected in (0.,90.,180.,270.):
            view.rotate(degrees=expected+12.)
            view.rotate(snap=True)
            params=view.objects['red_block']['placement']['params']
            assert params['frame']=='object_paper'
            assert params['min_center_distance_m'] == .05
            assert params['yaw_rad']==pytest.approx(np.deg2rad(expected))
            np.testing.assert_allclose(view.data.xmat[body].reshape(3,3),
                                       paper[:3,:3]@placement.yaw_matrix(np.deg2rad(expected)),atol=1e-12)
            np.testing.assert_allclose(view.data.xpos[body,:2],initial_xy,atol=1e-12)
        view.draw()
        np.testing.assert_array_equal(view.renderer.scene.camera[0].pos,camera)
        data=dict(schema_version=1,stage='source',engine='mujoco',inputs={'scene':str(package.root/'scene.json')},
                  execution={'single_task':'Place the red block.','num_episodes':1,'episode_time_s':10.},
                  output={'directory':str(tmp_path/'source')},objects=view.objects,functions={})
        recipe=tmp_path/'source.yaml'
        recipe.write_text(yaml.safe_dump(data))
        registry=load_registry(('robot_learning_workbench.tasks.placement',))
        for engine in ('mujoco','isaac'):
            binding=_function_bindings(read_recipe(recipe),package,registry,('red_block',),engine)['objects.red_block.placement']
            np.testing.assert_allclose(binding.request_fields['orientation'],placement.yaw_matrix(1.5*np.pi),atol=1e-12)
            assert binding.params.min_center_distance_m == .05
        reopened=PlacementPreview(package,yaml.safe_load(recipe.read_text())['objects'])
        try:np.testing.assert_allclose(reopened.poses['red_block'],view.poses['red_block'],atol=1e-12)
        finally:reopened.close()
    finally:
        view.close()


def test_selected_cup_and_block_have_cyan_overlay_and_clear_back_to_native_rgb(package):
    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.select(None)
        original=view.draw().copy()
        rgba=view.model.geom_rgba.copy()
        qpos=view.data.qpos.copy()
        for name in ('red_block','cup_far','paper'):
            # A click and the list use the same selection state.
            if name=='red_block':
                pixel=screen_point(view,view.poses[name][:3,3])
                view.pointer('press',*pixel,button='left')
                view.pointer('release',*pixel,button='left')
            else:
                view.select(name)
            assert view.selected==name
            image=view.draw()
            cyan=(image[:,:,2]>image[:,:,0])&(image[:,:,1]>image[:,:,0])
            assert np.count_nonzero(cyan & np.any(image!=original,axis=2))>20
            view.select(None)
            np.testing.assert_array_equal(view.draw(),original)
        np.testing.assert_array_equal(view.model.geom_rgba,rgba)
        np.testing.assert_array_equal(view.data.qpos,qpos)
    finally:
        view.close()


def test_empty_click_clears_selection_and_camera_drag_keeps_it(package):
    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.view='3D Free'
        view.draw()
        point=next((u,v) for u in (.01,.99) for v in (.01,.99) if view.pick(u,v) is None)
        u,v=point
        end=u+(.10 if u<.5 else -.10)
        camera=view.cameras['3D Free']
        before=camera.azimuth
        view.pointer('press',u,v,button='left')
        view.pointer('move',end,v,button='left')
        view.pointer('move',u,v,button='left')
        view.pointer('release',u,v,button='left')
        assert view.selected=='red_block'
        view.pointer('press',u,v,button='left')
        view.pointer('move',end,v,button='left')
        view.pointer('release',end,v,button='left')
        assert camera.azimuth!=before
        view.draw()
        u,v=next((u,v) for u in (.01,.99) for v in (.01,.99) if view.pick(u,v) is None)
        view.pointer('press',u,v,button='left')
        view.pointer('release',u,v,button='left')
        assert view.selected is None
    finally:
        view.close()


def test_random_area_uses_published_bounds_and_round_trips(package,tmp_path):
    from robot_learning_workbench.recipe import _function_bindings, read_recipe
    from robot_learning_workbench.tasks.registry import load_registry

    view=PlacementPreview(package,{})
    try:
        view.toggle('red_block',True)
        view.edit('red_block',mode='random',bounds=[[.05,.08],[.15,.18]])
        original=view.poses['red_block'].copy()
        data=dict(schema_version=1,stage='source',engine='mujoco',inputs={'scene':str(package.root/'scene.json')},
                  execution={'single_task':'Place the red block.','num_episodes':1,'episode_time_s':10.},
                  output={'directory':str(tmp_path/'source')},objects=view.objects,functions={})
        recipe=tmp_path/'source.yaml'
        recipe.write_text(yaml.safe_dump(data))
        tasks=load_registry(('robot_learning_workbench.tasks.placement',))
        bindings=_function_bindings(read_recipe(recipe),package,tasks,('red_block',),'mujoco')
        binding=bindings['objects.red_block.placement']
        lo,hi=binding.params.bounds_m
        for _ in range(12):
            draw=placement.contact_random_xy(placement.PlacementRequest('red_block','world','table',
                         rules_id=placement.CONTACT_RULE),params=binding.params)
            assert np.all(draw.pose[:2,3]>=lo) and np.all(draw.pose[:2,3]<=hi)
        reopened=PlacementPreview(package,yaml.safe_load(recipe.read_text())['objects'])
        try:np.testing.assert_allclose(reopened.poses['red_block'],original,atol=1e-12)
        finally:reopened.close()
    finally:
        view.close()


def test_replace_objects_preserves_other_yaml_and_comments(tmp_path):
    if not QT.is_file():pytest.skip('Workbench Qt is not installed')
    script="""
from robot_learning_workbench.ui.placement_editor import with_objects
import yaml
block={'red_block':{'placement':{'function':'placement.fixed_xy','params':{'xy_m':[0.,0.]}}}}
for old in ('objects: {}', 'objects:\\n  old:\\n    nested: true', 'objects: {old: &thing 1}'):
    header='# guide\\nstage: source # inline\\ninputs:\\n  scene: test\\n'
    tail='# task comment\\nfunctions:\\n  success: keep # unchanged\\n'
    text=header+old+'\\n'+tail
    updated=with_objects(text,block)
    assert updated.startswith(header) and updated.endswith(tail)
    assert yaml.safe_load(updated)['objects']==block
assert yaml.safe_load(with_objects('{stage: source, objects: {}}',block))['objects']==block
"""
    result=subprocess.run([str(QT),'-B','-c',script],capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr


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
