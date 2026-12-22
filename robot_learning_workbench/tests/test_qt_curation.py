"""Qt curation contracts and regressions."""

import numpy as np
import os
import pytest
from robot_learning_workbench.data.io_primitives import file_sha256
import subprocess
import sys

from robot_learning_workbench.data import lerobot, native
from robot_learning_workbench.data.native import NativeRun
from robot_learning_workbench.data.revisions import save_revision
from robot_learning_workbench.data.video import AsyncVideoWriter
from robot_learning_workbench.ui.operations import execute
from checkpoint_fixture import ancestor, dataset
from checkpoint_fixture import episode, execution
from test_qt_shell import UI


# Curation library

from checkpoint_fixture import library

def test_evaluation_catalog_filters_and_qt_summary(tmp_path):
    import json
    from test_qt_shell import qt
    from robot_learning_workbench.data.curation import filter_episodes, inspect_dataset
    from robot_learning_workbench.data.publication import publish_attempt

    root = tmp_path / 'evaluation' / 'sim'
    cfg = {**execution('simulation_evaluation'), 'seed': 1, 'engine': 'mujoco'}
    with native.NativeRun(root, cfg) as owner:
        owner.evaluation_provenance = {'policy_checkpoint': '/models/ACT', 'policy_type': 'act'}
        for index, passed in enumerate((True, False)):
            seg = owner.segment(f'evaluation-{index + 1}')
            claim = owner.claim_attempt(seg)
            report = {'success': passed, 'category': 'task_success' if passed else 'max_steps',
                      'grasp_tracked': True, 'grasp_latched': False, 'steps': 2}
            publish_attempt(owner, seg, claim, episode(2), {}, report, lambda row: None)
    inspection = inspect_dataset(root)
    assert inspection['evaluation']['failure_reasons'] == {'grasp_failure': 1}
    assert filter_episodes(root, recorded_success=True) == ('evaluation-1',)
    assert filter_episodes(root, recorded_success=False, category='grasp_failure') == ('evaluation-2',)
    with pytest.raises(ValueError, match='Evaluation recordings'):
        lerobot.merge([root, root], tmp_path / 'train')
    state = execute({'operation': 'curation_editor', 'arguments': {'workspace': str(tmp_path), 'path': str(root)}})
    (tmp_path / 'editor.json').write_text(json.dumps(state))
    quality = execute({'operation': 'quality_report', 'arguments': {'source': str(root)}})
    (tmp_path / 'quality.json').write_text(json.dumps(quality))
    from robot_learning_workbench.data.placement_coverage import outcome_grid
    grid = outcome_grid([{'episode_id': 'evaluation-2', 'xy_m': [0., 0.], 'outcome': 'grasp_failure'}], bins=1)
    (tmp_path / 'grid.json').write_text(json.dumps({**grid, 'objects': ['cube'], 'frames': ['world'],
        'dataset_identity': state['inspection']['scope']['identity'], 'label_version': 0,
        'object_id': 'cube', 'frame': 'world', 'unrecorded_attempts': 0}))
    qt('''
import json,sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.curation import CurationPage
app = QApplication([])
root = Path(sys.argv[1])
page = CurationPage('/no/worker', root)
page.request_plot = lambda: None
page.seek = lambda frame: None
page.job.start = lambda *args, **kwargs: None
page.load_source(str(root/'evaluation'/'sim'))
page.finished({'ok': True, 'result': json.loads((root/'editor.json').read_text())})
assert '성공률 50.0%' in page.evaluation_summary.text()
assert 'grasp_failure 1' in page.evaluation_summary.text()
grid = json.loads((root/'grid.json').read_text())
page.show_failure_grid(dict(grid, dataset_identity={'dataset_id': 'different'}))
assert page.eval_grid is None and not page.draft_button.isEnabled()
page.show_failure_grid(dict(grid, label_version=1))
assert page.eval_grid is None and not page.draft_button.isEnabled()
page.show_failure_grid(grid)
page.failure_grid.setCurrentCell(0, 0)
assert page.draft_button.isEnabled() and page.failure_grid.item(0, 0).text() == '1/1'
assert not page.buttons['LeRobot Export'].isEnabled()
page.filter.setCurrentIndex(page.filter.findData('grasp_failure'))
assert page.episode_list.item(0).isHidden() and not page.episode_list.item(1).isHidden()
assert page.quality_button.isEnabled()
page.validate_quality()
assert page.operation == 'quality_report'
page.finished({'ok': True, 'result': json.loads((root/'quality.json').read_text())})
assert '총 2개' in page.quality_report_text.toPlainText()
assert page.quality_report_text.isReadOnly()
assert not page.dirty
''', tmp_path)

def test_qt_library_opens_and_plays_all_four_dataset_types(library,tmp_path):
    import json,os,subprocess,sys
    from test_qt_shell import UI
    workspace,paths=library
    code='''
from pathlib import Path
import json,sys,time
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.curation import CurationPage
app=QApplication([]);paths=json.loads(sys.argv[3]);p=CurationPage(sys.argv[1],Path(sys.argv[2]));p.resize(1320,940)
assert hasattr(p,'datasets'),'Data Curation has no Workspace Dataset selector'
p.show()
def wait(predicate):
    deadline=time.monotonic()+30
    while not predicate()and time.monotonic()<deadline:app.processEvents();QTest.qWait(20)
    assert predicate(),p.state.text()
wait(lambda:len(p.datasets.rows)==4 and bool(p.rows) and not p.busy)
for kind,path in paths.items():
    wait(lambda:not p.busy and not p.plot_busy)
    p.datasets.kind.setCurrentIndex(p.datasets.kind.findData(kind))
    assert p.datasets.choices.count()==1
    assert p.datasets.choices.currentData()['path']==path
    wait(lambda:p.source==path and not p.busy)
    assert len(p.rows)==1 and p.episode_list.count()==1
    p.seek(2);wait(lambda:not p.busy and getattr(p,'last_review',{}).get('original_frame')==2)
    assert all(not image.pixmap().isNull()for image in p.images.values())
    p.toggle_play();wait(lambda:not p.playing)
    assert p.timeline.value()==3
wait(lambda:not p.plot_busy and not p.busy)
assert not any(name in sys.modules for name in ('torch','mujoco','isaaclab','lerobot'))
p.close();app.processEvents()
'''
    result=subprocess.run([UI,'-B','-c',code,sys.executable,str(workspace),json.dumps({k:str(v)for k,v in paths.items()})],
        env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=100)
    assert result.returncode==0,result.stdout+result.stderr

def test_qt_dataset_choice_switches_immediately_and_counts_included_episodes(library,tmp_path):
    import json,os,subprocess,sys
    from test_qt_shell import UI
    workspace,paths=library
    other=workspace/'source'/'another'
    with native.NativeRun(other,execution('source'))as run:
        segment=run.segment('one')
        for i in range(2):segment.write_episode(episode(4),episode_id='other-'+str(i))
        segment.commit()
    code='''
import sys,time
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication,QPushButton
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.curation import CurationPage
app=QApplication([]);root=Path(sys.argv[2]);p=CurationPage(sys.argv[1],root);p.show()
def wait(test):
 end=time.monotonic()+25
 while not test()and time.monotonic()<end:app.processEvents();QTest.qWait(10)
 assert test(),p.state.text()
wait(lambda:bool(p.rows)and not p.busy and len(p.datasets.rows)==5)
labels=[button.text()for button in p.findChildren(QPushButton)]
assert not {'선택 Dataset 열기','새로고침','선택 Episode 제외 / 포함'}&set(labels)
p.datasets.kind.setCurrentIndex(p.datasets.kind.findData('source'))
def index(path):return next(i for i in range(p.datasets.choices.count())if p.datasets.choices.itemData(i)['path']==str(path))
original=root/'source'/'my-source';other=root/'source'/'another'
p.datasets.choices.setCurrentIndex(index(original));p.datasets.choices.setCurrentIndex(index(other))
wait(lambda:p.source==str(other)and not p.busy and len(p.rows)==2)
assert p.episode_list.item(0).text().startswith('other-0')
assert '전체 2개 중 2개 포함'in p.selection_count.text()
p.episode_list.item(0).setCheckState(Qt.CheckState.Unchecked)
assert '전체 2개 중 1개 포함'in p.selection_count.text()
assert '제외 1'in p.selection_count.text()
assert not hasattr(p,'export_scope')
p.filter.setCurrentText('Source Demo')
assert '전체 2개 중 1개 포함'in p.selection_count.text()
p.datasets.choices.setCurrentIndex(index(original))
wait(lambda:p.source==str(original)and not p.busy and len(p.rows)==1)
assert p.episode_list.item(0).text().splitlines()[0]=='Episode 1'
assert p.episode_list.item(0).data(Qt.ItemDataRole.UserRole)=='source-11'
assert p.table.item(0,1).text()=='Episode 1'
assert '전체 1개 중 1개 포함'in p.selection_count.text()
assert not hasattr(p,'export_scope')
p.datasets.kind.addItem('비어 있는 종류','absent');p.datasets.kind.setCurrentIndex(p.datasets.kind.count()-1)
wait(lambda:not p.busy and p.source is None and not p.rows)
assert p.episode_list.count()==0 and '전체 0개 중 0개 포함'in p.selection_count.text()
assert p.timeline.maximum()==0 and not p.timeline.markers
assert p.overview.summary.text()=='Episode를 선택하세요.'
p.close();app.processEvents()
'''
    result=subprocess.run([UI,'-B','-c',code,sys.executable,str(workspace)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=70)
    assert result.returncode==0,result.stdout+result.stderr


# Curation overview

def test_quality_overview_selects_recorded_initial_positions_and_explains_hints():
    code='''
from PyQt6.QtWidgets import QApplication,QPushButton
from PyQt6.QtTest import QTest
from PyQt6.QtCore import Qt
from robot_learning_workbench.ui.curation_quality import QualityOverview
app=QApplication([]);panel=QualityOverview();panel.resize(1100,560);panel.show()
rows=[dict(selection_id='e1',quality=dict(flags=['EE 정지 비율 높음'],initial_objects={'cube_red':[.1,.2,.03]},duration=2.,stop_fraction=.9,command_stop_fraction=.2,jitter=3.,gripper_jitter=4.)),dict(selection_id='e2',quality=dict(flags=[],initial_objects={'cube_red':[.3,.2,.03]}))]
for row in rows:row.update(success_source='recording_only',recorded_success=None)
panel.set_rows(rows,['cube_red']);panel.select(0);app.processEvents()
assert not {'다른 Dataset 배치 비교','비교 지우기'}&{b.text()for b in panel.findChildren(QPushButton)}
assert panel.objects.currentText()=='cube_red'
assert len(panel.scatter.rows)==2
assert '확인 필요'in panel.summary.text() and '90.0%'in panel.summary.text()
assert 'RMS'not in panel.summary.text()
assert panel.scatter.width()>panel.width()*.85
assert panel.summary.height()<100
region={'support':[[-.5,-.5],[.5,-.5],[.5,.5],[-.5,.5]],'allowed':[[.09,.19],[.31,.19],[.31,.21],[.09,.21]],'robot_xy':[0.,0.]}
panel.regions={'cube_red':region};panel.refresh();app.processEvents()
assert abs(panel.scatter.screen[1].x()-panel.scatter.screen[0].x())>400
rows[0]['quality']['initial_objects']['cube_blue']=[.2,.2,.03]
panel.set_rows(rows,['cube_blue']);app.processEvents()
assert panel.objects.count()==1 and panel.objects.currentText()=='cube_blue'
assert len(panel.scatter.rows)==1
panel.set_rows(rows,['cube_red']);panel.select(0);app.processEvents()
hits=[];panel.selected.connect(hits.append)
point=panel.scatter.screen[1].toPoint();QTest.mouseClick(panel.scatter,Qt.MouseButton.LeftButton,pos=point)
assert hits==[1],hits
panel.set_selection([dict(included=False,split='train'),dict(included=True,split='val')]);app.processEvents()
assert not panel.scatter.rows[0]['included'] and panel.scatter.rows[1]['split']=='val'
assert len(panel.scatter.rows)==2
assert panel.scatter.has_splits()
panel.set_rows([dict(selection_id='official',quality=dict(flags=[],initial_objects={}))]);app.processEvents()
assert not panel.scatter.rows and '없'in panel.position_note.text()
panel.close()
'''
    result=subprocess.run([UI,'-B','-c',code],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr


# Curation playback

def test_qt_playback_advances_in_seconds_without_frame_jobs_or_status_flicker(tmp_path):
    video=tmp_path/'side.mp4';writer=AsyncVideoWriter(video,width=64,height=48)
    for i in range(90):writer.write(np.full((48,64,3),i*2,np.uint8))
    writer.close();workspace=tmp_path/'workspace'
    with NativeRun(workspace/'source'/'demo',execution('source'))as run:
        segment=run.segment('one');segment.write_episode(episode(90),episode_id='demo',metadata={'success_source':'recording_only'},media={'side':video,'wrist':video})
        segment.write_episode(episode(90),episode_id='no-wrist',metadata={'success_source':'recording_only'},media={'side':video});segment.commit()
    code='''
import sys,time
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.curation import CurationPage
app=QApplication([]);p=CurationPage(sys.argv[1],Path(sys.argv[2]));p.resize(1320,940);p.show()
def wait(predicate):
    deadline=time.monotonic()+25
    while not predicate()and time.monotonic()<deadline:app.processEvents();QTest.qWait(10)
    assert predicate(),p.state.text()
wait(lambda:bool(p.rows)and not p.busy and not p.plot_busy and bool(getattr(p,'last_review',None)))
p.toggle_play();states=[];begin=time.monotonic()
while time.monotonic()-begin<1.25:app.processEvents();states.append(p.state.text());QTest.qWait(10)
p.stop_playback();app.processEvents()
assert p.timeline.value()>=28,('Playback stalled at frame',p.timeline.value())
assert len(set(states))==1,('Frame status flickers',set(states))
assert 's / 'in p.clock_label.text(),p.clock_label.text()
assert p.operation!='frame','A new Backend process is still being used per frame'
pid=p.reader.process.processId()
p.seek(5);p.seek(40);p.seek(10)
wait(lambda:p.last_review.get('original_frame')==10)
assert p.reader.process.processId()==pid
p.seek(0);wait(lambda:p.last_review.get('original_frame')==0)
p.select_episode(1);wait(lambda:p.last_review.get('selection_id')=='no-wrist')
assert p.images['wrist'].pixmap().isNull(),'Previous Episode camera leaked into current playback'
assert '기록된 영상 없음'in p.images['wrist'].text()
assert p.reader.process.processId()==pid
p.hide();wait(lambda:not p.reader.process.processId())
p.show();wait(lambda:not p.plot_busy and bool(p.reader.process.processId())and p.last_review.get('selection_id')=='no-wrist')
p.close()
wait(lambda:not p.reader.process.processId() and not p.preview_directory.exists())
'''
    result=subprocess.run([UI,'-B','-c',code,sys.executable,str(workspace)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=50)
    assert result.returncode==0,result.stdout+result.stderr


# Dataset merge

def test_qt_multi_dataset_picker_and_merge_button_do_not_include_current_native_selection(tmp_path):
    code='''
from pathlib import Path
import sys
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication,QDialog,QFileDialog
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.curation import CurationPage
from robot_learning_workbench.ui.dataset_merge import DatasetMergeDialog
app=QApplication([]);root=Path(sys.argv[1]);rows=[]
for name in('one','two','three'):
 folder=root/name;(folder/'meta').mkdir(parents=True);(folder/'meta/info.json').write_text('{}')
 rows.append(dict(name=name,path=str(folder),category='lerobot',readable=True,episodes=2))
rows.append(dict(name='native',path=str(root/'native'),category='source',readable=True,episodes=20))
d=DatasetMergeDialog('/no/worker',root,rows);assert d.list.count()==3 and not d.merge_button.isEnabled()
d.list.item(0).setCheckState(Qt.CheckState.Checked);assert not d.merge_button.isEnabled()
d.list.item(2).setCheckState(Qt.CheckState.Checked);assert d.merge_button.isEnabled()
d.add_folder(root/'one');assert d.list.count()==3
assert d.paths==[str(root/'one'),str(root/'three')];d.close()
p=CurationPage('/no/worker',root);p.resize(1320,940);p.show();app.processEvents();p.datasets.rows=rows
assert not hasattr(p,'export_scope')
p.source=str(root/'native');p.dirty=True
calls=[];p.perform=lambda op,**args:calls.append((op,args))
def choose(dialog):
 dialog.list.item(0).setCheckState(Qt.CheckState.Checked);dialog.list.item(2).setCheckState(Qt.CheckState.Checked)
 return QDialog.DialogCode.Accepted
DatasetMergeDialog.exec=choose;QFileDialog.getExistingDirectory=lambda *args,**kw:str(root)
QTest.mouseClick(p.buttons['Dataset Merge'],Qt.MouseButton.LeftButton);app.processEvents()
assert calls[-1][0]=='merge' and calls[-1][1]['sources']==[str(root/'one'),str(root/'three')]
assert p.source not in calls[-1][1]['sources'] and calls[-1][1]['workspace']==str(root)
p.operation='merge';p.finished({'ok':True,'result':{'path':str(root/'merged')}})
assert p.source==str(root/'native') and p.dirty,'Merge discarded unsaved Curation edits'
assert str(root/'merged')in p.state.text()
p.close();app.processEvents()
'''
    result=subprocess.run([UI,'-B','-c',code,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr

def test_qt_ten_to_eight_two_exports_and_merge_uses_actual_official_writers(tmp_path):
    from checkpoint_fixture import execution
    from checkpoint_fixture import episode
    from robot_learning_workbench.robot.calibration import JOINTS
    settings=execution('source');settings.update(single_task='Pick the red cube.')
    settings['recording'].update(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30)
    workspace=tmp_path/'space';(workspace/'dataset').mkdir(parents=True)
    with native.NativeRun(workspace/'source/demo',settings)as owner:
        segment=owner.segment('one')
        for i in range(10):segment.write_episode(episode(6),episode_id=f'e{i}')
        segment.commit()
    before={p:file_sha256(p)for p in owner.root.rglob('*')if p.is_file()}
    code='''
from pathlib import Path
import sys,time
from PyQt6.QtCore import QTimer,Qt
from PyQt6.QtWidgets import QApplication,QFileDialog,QInputDialog
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.curation import CurationPage
from robot_learning_workbench.ui.dataset_merge import DatasetMergeDialog
app=QApplication([]);root=Path(sys.argv[2]);p=CurationPage(sys.argv[1],root);p.resize(1320,940);p.show()
def wait(test):
 end=time.monotonic()+40
 while not test()and time.monotonic()<end:app.processEvents();QTest.qWait(10)
 assert test(),p.state.text()
wait(lambda:len(p.rows)==10 and not p.busy and not p.plot_busy)
p.split();wait(lambda:not p.busy and p.dirty)
QInputDialog.getText=lambda *a,**kw:('split',True);p.save_revision()
train=root/'curation/source-demo/split_r001/train.json';val=train.with_name('val.json')
wait(lambda:p.source==str(train)and not p.busy and not p.plot_busy)
assert len(p.rows)==8 and val.is_file()
QFileDialog.getExistingDirectory=lambda *a,**kw:str(root/'dataset')
p.export();wait(lambda:not p.busy and 'LeRobot 저장 완료'in p.state.text())
p.revisions.choices.setCurrentIndex(p.revisions.choices.findData(str(val)))
wait(lambda:p.source==str(val)and not p.busy and not p.plot_busy)
assert len(p.rows)==2
p.export();wait(lambda:not p.busy and 'LeRobot 저장 완료'in p.state.text())
# The Merge dialog discovers new exports itself; no page reopen/refresh is needed.
def choose():
 dialog=app.activeModalWidget()
 if not isinstance(dialog,DatasetMergeDialog)or dialog.list.count()!=2:
  QTimer.singleShot(20,choose);return
 for i in range(2):dialog.list.item(i).setCheckState(Qt.CheckState.Checked)
 dialog.merge_button.click()
QTimer.singleShot(20,choose);QTest.mouseClick(p.buttons['Dataset Merge'],Qt.MouseButton.LeftButton)
wait(lambda:p.source is not None and Path(p.source).name.startswith('merged_')and not p.busy and not p.plot_busy)
assert len(p.rows)==10
p.close();app.processEvents()
'''
    result=subprocess.run([UI,'-B','-c',code,sys.executable,str(workspace)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=140)
    assert result.returncode==0,result.stdout+result.stderr
    exports=sorted((workspace/'dataset').glob('lerobot_*'))
    assert sorted(len(native.load_catalog(root).episodes)for root in exports)==[2,8]
    merged=next((workspace/'dataset').glob('merged_*'));catalog=native.load_catalog(merged)
    assert len(catalog.episodes)==10 and sorted(len(ids)for ids in catalog.splits.values())==[2,8]
    assert before=={p:file_sha256(p)for p in owner.root.rglob('*')if p.is_file()}


# Revision inputs

def test_pipeline_dataset_dialog_selects_original_or_revision_and_updates_recipe(tmp_path):
    workspace=tmp_path/'space'
    for kind in('source','annotation'):
        with native.NativeRun(workspace/kind/'demo',execution(kind)) as original:
            segment=original.segment('one')
            for i in range(3):
                segment.write_episode(episode(6),episode_id=f'e{i}',
                                      metadata={'source_lineage':ancestor(f'original-{i}')} if kind=='annotation' else {})
            segment.commit()
        save_revision(workspace,original.root,'selected',splits={'train':['e0','e1'],'val':['e2']})
    code='''
import sys,time,yaml
from pathlib import Path
from PyQt6.QtCore import QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication,QWidget
from robot_learning_workbench.ui.dataset_input import DatasetInputDialog
from robot_learning_workbench.ui.workflow import WorkflowPage
app=QApplication([]);root=Path(sys.argv[2])
def wait(condition):
 end=time.monotonic()+30
 while not condition()and time.monotonic()<end:app.processEvents();QTest.qWait(10)
 assert condition()
for stage,kind in(('annotation','source'),('datagen','annotation')):
 parent=QWidget();parent.workspace=root
 page=WorkflowPage(stage,sys.argv[1],root/'modules.yaml',parent)
 script=root/(stage+'.yaml')
 script.write_text(yaml.safe_dump(dict(schema_version=1,stage=stage,engine='mujoco',inputs=dict(dataset=str(root/kind/'demo')),execution={},output=dict(directory=str(root/stage/'output')))))
 page.job.start=lambda *a,**k:None;page.settings.load_script(script);page.busy=False;page.buttons()
 revision=str(root/'curation'/f'{kind}-demo/selected_r001/val.json')
 def choose():
  dialog=app.activeModalWidget()
  if not isinstance(dialog,DatasetInputDialog)or dialog.open_button.isEnabled()is False or dialog.revisions.choices.findData(revision)<0:
   QTimer.singleShot(20,choose);return
  assert dialog.datasets.kind.currentData()==kind
  assert dialog.path==str(root/kind/'demo')
  dialog.revisions.choices.setCurrentIndex(dialog.revisions.choices.findData(revision))
  assert dialog.path==revision
  dialog.open_button.click()
 QTimer.singleShot(20,choose);page.settings.choose_input('dataset')
 assert page.settings.selectors['dataset'].toolTip()==revision
 assert page.editor.data()['inputs']['dataset']==revision
 wait(lambda:page.settings.query.process.state().value==0);page.close();parent.close()
dialog=DatasetInputDialog(sys.argv[1],root,'annotation');dialog.show()
wait(lambda:bool(dialog.path)and dialog.open_button.isEnabled())
dialog.load(str(root/'missing.json'))
assert not dialog.path and not dialog.open_button.isEnabled()
wait(lambda:dialog.job.process.state().value==0)
assert not dialog.path and not dialog.open_button.isEnabled()
dialog.load(str(root/'source/demo'));dialog.clear()
wait(lambda:dialog.job.process.state().value==0)
assert not dialog.path and not dialog.open_button.isEnabled()
dialog.reject()
assert not any(name in sys.modules for name in('torch','mujoco','isaaclab','lerobot'))
'''
    result=subprocess.run([UI,'-B','-c',code,sys.executable,str(workspace)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=100)
    assert result.returncode==0,result.stdout+result.stderr


# Revision ui

def test_qt_managed_revisions_open_selected_dataset_and_original_dropdown(tmp_path):
    workspace=tmp_path/'space';source=dataset(workspace/'source/demo1');dataset(workspace/'datagen/generated','datagen')
    code='''
import sys,time,json
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QInputDialog,QFileDialog,QComboBox,QSpinBox
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.curation import CurationPage
app=QApplication([]);root=Path(sys.argv[2]);p=CurationPage(sys.argv[1],root);p.show()
def wait(test):
 end=time.monotonic()+30
 while not test()and time.monotonic()<end:app.processEvents();QTest.qWait(10)
 assert test(),p.state.text()
wait(lambda:bool(p.rows)and not p.busy and not p.plot_busy)
assert hasattr(p,'revisions'),'No separate Revision selector'
assert not any(hasattr(p,name)for name in('histogram','review_button','frame','trim_start','trim_stop','assign','result','export_scope'))
assert p.table.columnCount()==7
def original(path):
 i=next(i for i in range(p.datasets.choices.count())if p.datasets.choices.itemData(i)['path']==str(path))
 p.datasets.choices.setCurrentIndex(i)
 wait(lambda:p.source==str(path)and not p.busy and not p.plot_busy)
original(root/'source/demo1')
QInputDialog.getText=lambda *a,**kw:('clean',True)
p.advanced_toggle.setChecked(True);app.processEvents()
p.table.item(0,2).setText('1');p.table.item(0,3).setText('4')
assert p.table.item(0,4).text()=='6'
def set_split(row,value):
 p.table.setCurrentCell(row,6);p.table.editItem(p.table.item(row,6));app.processEvents()
 combo=p.table.findChild(QComboBox)
 assert combo is not None and [combo.itemText(i)for i in range(combo.count())]==['','train','val']
 combo.setCurrentText(value);QTest.keyClick(combo,Qt.Key.Key_Return);app.processEvents()
 assert p.table.item(row,6).text()==value
epoch=p.reader.epoch
set_split(0,'val');assert p.reader.epoch==epoch,'Editing a Split reopened the same Episode'
set_split(0,'');set_split(0,'train');set_split(1,'train');set_split(2,'val')
p.save_revision()
first=root/'curation/source-demo1/clean_r001/train.json'
validation=first.with_name('val.json')
wait(lambda:p.source==str(first)and not p.busy and not p.plot_busy)
assert p.original_source==str(root/'source/demo1')
assert p.datasets.choices.currentData()['path']==p.original_source
assert [row['episode_id']for row in p.rows]==['e0','e1']
assert '전체 2개 중 2개 포함'in p.selection_count.text()
assert p.frame_range()==(1,4) and p.table.item(0,4).text()=='6'
assert p.table.item(0,6).text()=='train' and p.table.item(1,6).text()=='train'
assert validation.is_file() and 'train: 2'in p.state.text() and 'val: 1'in p.state.text()
# A nested Revision preserves the original length while bounding editable ranges.
p.table.editItem(p.table.item(0,3));app.processEvents();editor=p.table.findChild(QSpinBox)
assert editor.maximum()==4 and editor.minimum()==2
QTest.keyClick(editor,Qt.Key.Key_Escape);app.processEvents()
p.train_ratio.setValue(50);p.split()
wait(lambda:not p.busy and p.analysis_panel.isVisible())
app.processEvents()
rect=p.overview.scatter.rect();point=p.overview.scatter.mapTo(p.page_scroll.viewport(),rect.center())
assert p.page_scroll.viewport().rect().contains(point),'Preview did not scroll to the distribution'
assert p.revisions.choices.currentData()==str(first)
assert p.revisions.choices.currentText()=='clean_train_r001 · 2 Episode'
assert sum(row['selection_range'][1]-row['selection_range'][0]for row in p.rows)==9
p.episode_list.item(1).setCheckState(Qt.CheckState.Unchecked)
set_split(0,'train');p.table.item(0,2).setText('2');p.save_revision()
second=first.parent.with_name('clean_r002')/'train.json'
wait(lambda:p.source==str(second)and not p.busy and not p.plot_busy)
assert '전체 1개 중 1개 포함'in p.selection_count.text()
assert p.rows[0]['selection_range']==[2,4]
doc=json.loads(second.read_text());assert(second.parent/doc['source']['path']).resolve()==root/'source/demo1'
p.revisions.choices.setCurrentIndex(p.revisions.choices.findData(str(first)))
wait(lambda:p.source==str(first)and not p.busy and not p.plot_busy)
assert len(p.rows)==2 and all(row['included']for row in p.rows)
p.revisions.choices.setCurrentIndex(0)
wait(lambda:p.source==str(root/'source/demo1')and not p.busy and not p.plot_busy)
assert '전체 3개 중 3개 포함'in p.selection_count.text()
original(root/'datagen/generated');assert p.revisions.choices.count()==1
dialogs=[]
def choose(*args,**kwargs):dialogs.append(args[2]);return str(first),'JSON'
QFileDialog.getOpenFileName=choose;p.choose_revision()
wait(lambda:p.source==str(first)and not p.busy and not p.plot_busy)
assert dialogs==[str(root/'curation')]
assert p.datasets.choices.currentData()['path']==str(root/'source/demo1')
calls=[]
p.perform=lambda op,**args:calls.append((op,args))
QFileDialog.getExistingDirectory=lambda *args:str(root/'exports')
p.export()
assert calls[-1][0]=='materialize' and 'split'not in calls[-1][1]
assert calls[-1][1]['source']==str(first) and calls[-1][1]['workspace']==str(root)
p.close();wait(lambda:not p.preview_directory.exists())
'''
    result=subprocess.run([UI,'-B','-c',code,sys.executable,str(workspace)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=110)
    assert result.returncode==0,result.stdout+result.stderr


# Single task

TASK='Pick the red cube and place it in cup 1.'

def labelled_source(root,task=TASK):
    from robot_learning_workbench.robot.calibration import JOINTS
    settings=execution('source');settings.update(single_task=task)
    settings['recording'].update(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30)
    with native.NativeRun(root,settings)as run:
        segment=run.segment('one');segment.write_episode(episode(4),episode_id='demo');segment.commit()
    return native.load_catalog(root)

def test_curation_shows_recorded_task_and_exports_without_text_entry(tmp_path):
    labelled_source(tmp_path/'source');(tmp_path/'exports').mkdir()
    code='''
import sys,time,yaml
from pathlib import Path
from PyQt6.QtWidgets import QApplication,QFileDialog,QComboBox
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.curation import CurationPage
from robot_learning_workbench.ui.source_settings import SourceSettings
app=QApplication([]);root=Path(sys.argv[2]);p=CurationPage(sys.argv[1],root);p.show();p.load_source(root/'source')
def wait(test):
 end=time.monotonic()+25
 while not test()and time.monotonic()<end:app.processEvents();QTest.qWait(10)
 assert test(),p.state.text()
wait(lambda:bool(p.rows)and not p.busy)
assert not hasattr(p,'task'), 'Curation still owns an editable task field'
assert 'cup 1'in p.task_label.text()
QFileDialog.getExistingDirectory=lambda *a,**kw:str(root/'exports')
p.export();wait(lambda:not p.busy)
assert list((root/'exports').glob('lerobot_*/meta/tasks.parquet')),p.state.text()
engine=QComboBox();engine.addItem('mujoco');settings=SourceSettings(sys.argv[1],root,engine)
defaults=yaml.safe_load(settings.default_script())['execution']
assert 'single_task'in defaults and 'seed'not in defaults
wait(lambda:settings.catalog.process.state().value==0)
p.close();settings.close();app.processEvents()
'''
    result=subprocess.run([UI,'-B','-c',code,sys.executable,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stdout+result.stderr


# Ui restoration

def qt(script,tmp_path):
    result=subprocess.run([UI,'-B','-c',script,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr

def test_curation_keeps_original_episode_video_timeline_and_folded_tools(tmp_path):
    qt('''
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.curation import CurationPage
from robot_learning_workbench.ui.view import CameraView,EventTimeline
import sys
app=QApplication([]);page=CurationPage('/no/worker',Path(sys.argv[1]));page.resize(1320,900);page.show();app.processEvents()
assert page.splitter.widget(0) is page.episode_panel
assert isinstance(page.timeline,EventTimeline)
assert all(isinstance(v,CameraView)for v in page.images.values())
assert not page.analysis_panel.isVisible() and not page.advanced_panel.isVisible()
assert page.preview_tabs.count()>=2 and page.play_button.isVisible()
assert not hasattr(page,'trim_start') and not hasattr(page,'result')
assert not page.table.isVisible()
page.advanced_toggle.setChecked(True);app.processEvents()
assert page.table.isVisible()
assert page.train_ratio.mapTo(page, page.train_ratio.rect().center()).y()==page.split_seed.mapTo(page, page.split_seed.rect().center()).y()
page.close()
''',tmp_path)

def test_actual_backend_curation_trim_frame_and_revision_roundtrip(tmp_path):
    from robot_learning_workbench.data import native as n
    from robot_learning_workbench.data.video import AsyncVideoWriter
    from checkpoint_fixture import execution
    from checkpoint_fixture import episode
    import numpy as np,sys
    video=tmp_path/'camera.mp4';writer=AsyncVideoWriter(video,width=64,height=48)
    for i in range(6):writer.write(np.full((48,64,3),i*30,np.uint8))
    writer.close()
    with n.NativeRun(tmp_path/'source',execution())as owner:
        segment=owner.segment('one');e=episode(6)
        import torch
        e.data['obs']['datagen_info']={'subtask_term_signals':{'grasp':torch.tensor([[0],[0],[0],[1],[1],[1]],dtype=torch.uint8)}}
        segment.write_episode(e,episode_id='ep',media={'side':video});segment.commit()
    before=file_sha256(n.load_catalog(owner.root).episodes[0].file)
    qt('''
from pathlib import Path
import sys,time,json
from PyQt6.QtWidgets import QApplication,QFileDialog,QInputDialog
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.curation import CurationPage
app=QApplication([]);root=Path(sys.argv[1]);p=CurationPage("BACKEND_PYTHON",root);p.show()
def wait(condition):
    end=time.monotonic()+30
    while not condition():
        if time.monotonic()>end:raise AssertionError(p.state.text()+p.metrics.text())
        app.processEvents();QTest.qWait(10)
p.load_source(root/'source');wait(lambda:len(p.rows)==1 and not p.busy and not p.plot_busy)
assert p.episode_list.count()==1 and p.table.currentRow()==0
from PyQt6.QtCore import Qt
assert p.table.item(0,2).flags() & Qt.ItemFlag.ItemIsEditable
assert p.table.item(0,3).flags() & Qt.ItemFlag.ItemIsEditable
p.table.item(0,2).setText('2');p.table.item(0,3).setText('5')
wait(lambda:not p.busy and getattr(p,'last_review',{}).get('original_frame')==2)
assert p.clock_label.text().startswith('0.00s / 0.07s')
p.seek(1)
wait(lambda:not p.busy and getattr(p,'last_review',{}).get('original_frame')==3)
assert p.dirty and p.timeline.value()==1
assert p.timeline.markers[0]['frame']==1
assert not p.images['side'].pixmap().isNull()
assert p.actions.frame==3 and p.actions.sample_frame==3 and p.trajectory.frame==3
QInputDialog.getText=lambda *a,**kw:('revision',True)
p.save_revision();wait(lambda:bool(p.revision_record)and not p.busy and not p.plot_busy and getattr(p,'last_review',{}).get('original_frame')==2)
assert Path(p.source).is_relative_to(root/'curation') and Path(p.source).name=='revision_r001.json'
assert not p.dirty and p.rows[0]['selection_range']==[2,5]
assert p.frame_range()==(2,5)
assert p.plot_data['original_range']==[2,5]
assert p.clock_label.text().startswith('0.00s / 0.07s') and p.last_review['original_frame']==2
p.seek(0);wait(lambda:not p.busy)
assert p.actions.frame==0 and p.actions.sample_frame==0
assert p.plot_data['frames']==3 and not hasattr(p,'histogram')
p.analysis_toggle.setChecked(True);app.processEvents()
p.preview_tabs.setCurrentIndex(1);app.processEvents()
p.close();app.processEvents()
'''.replace('BACKEND_PYTHON',sys.executable),tmp_path)
    assert file_sha256(n.load_catalog(owner.root).episodes[0].file)==before


def test_expert_export_is_explicit_bound_to_source_and_opens_mix_only_on_success(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication, QFileDialog
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.curation import CurationPage
from robot_learning_workbench.ui.operations import read_only_operation
app = QApplication([])
root = Path(sys.argv[1])
jobs = []
BackendJob.start = lambda self, op, **args: jobs.append((op, args))
p = CurationPage("/no/worker",root)
p.original_source = p.source = str(root/"rollout")
(root/"rollout").mkdir()
p.source_files = ()
p.original_identity = {"dataset_id":"r"}
summary = dict(stage="simulation_evaluation",expert_round=2,expert_frames=0)
p.show()
p.show_evaluation_summary(summary)
assert not p.expert_button.isEnabled() and p.eval_toggle.isHidden()
assert p.promote_button.isHidden() and "성공률" not in p.evaluation_summary.text()
p.show_evaluation_summary(dict(summary,expert_frames=4))
assert p.expert_button.isVisible() and p.expert_button.isEnabled()
QFileDialog.getSaveFileName = lambda *a: (str(root/"round2"), "")
p.expert_button.click()
op, args = jobs[-1]
assert op=="export_expert_corrections" and not read_only_operation(op,args)
assert args["expected_identity"] == p.original_identity and args["source"] == p.source
p.finished({"ok":False,"error":{"message":"changed"}})
assert p.mix_dialog is None
p.expert_button.click()
p.finished({"ok":True,"result":{"path":str(root/"round2")}})
assert p.mix_dialog.sources.item(0,1).text() == str(root/"round2")
p.show_evaluation_summary(None)
assert p.expert_button.isHidden()
''',tmp_path)


def test_real_export_controls_only_on_real_eval(tmp_path):
    from test_qt_shell import qt
    qt("""
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.curation import CurationPage
from robot_learning_workbench.ui.jobs import BackendJob
from pathlib import Path
import sys
app = QApplication([])
BackendJob.start = lambda *args, **kwargs: None
page = CurationPage('/no/worker', Path(sys.argv[1]))
assert page.promote_button.isHidden()
summary = dict(stage='real_evaluation', failure_reasons={}, success_rate=None, attempts=1,
               successes=0, failures=0, cancelled=0, unscored=0, unrecorded_attempts=0)
page.show_evaluation_summary(summary)
assert not page.promote_button.isHidden()
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QCheckBox, QFileDialog, QListWidget
page.original_identity = {'dataset_id':'offline'}
page.original_source = str(page.workspace/'source')
calls = []
page.perform = lambda op, **kw: calls.append((op, kw))
QFileDialog.getSaveFileName = lambda *a: (str(page.workspace/'dataset'), '')
def accept():
    dialog = app.activeModalWidget()
    check = dialog.findChild(QCheckBox)
    assert not check.isChecked()
    check.setChecked(True)
    dialog.findChild(QListWidget).item(0).setCheckState(Qt.CheckState.Checked)
    dialog.accept()
QTimer.singleShot(0, accept)
page.select_export_rounds(dict(identity=page.original_identity, label_version=page.manual_label_version,
                              episodes=[dict(episode_id='attempt1', outcome='success', reason=None)]))
op, args = calls.pop()
assert op == 'export_real_eval' and args['deep'] and args['episode_ids'] == ['attempt1']
assert args['workspace'] == str(page.workspace)
page.show_evaluation_summary(None)
assert page.promote_button.isHidden()
""", tmp_path)


def test_dataset_refresh_clears_deleted_selection_without_switching(tmp_path):
    from test_qt_shell import qt

    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication, QFileDialog
from robot_learning_workbench.ui.curation import CurationPage
app = QApplication([])
root = Path(sys.argv[1])
first, second = root/'first', root/'second'
first.mkdir(); second.mkdir()
page = CurationPage('/no/worker', root)
picker = page.datasets
picker.blockSignals(True)
def row(path):
    return dict(name=path.name, path=str(path), category='source', readable=True, error='', episodes=1, frames=3)
picker.finished({'ok': True, 'result': {'datasets': [row(first), row(second)]}})
assert picker.choices.currentData() == row(first)
first.rmdir()
picker.finished({'ok': True, 'result': {'datasets': [row(second)]}})
assert picker.choices.currentIndex() == -1
picker.finished({'ok': True, 'result': {'datasets': [row(second)]}})
assert picker.choices.currentIndex() == -1
QFileDialog.getOpenFileName = lambda *args: ('', '')
page.choose_revision()
assert not (root/'curation').exists()
''', tmp_path)


def test_result_actions_require_current_preview_and_dataset_identity(tmp_path):
    from test_qt_shell import qt

    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.curation import CurationPage, _ResultDialog
from robot_learning_workbench.ui.jobs import BackendJob
app = QApplication([])
root = Path(sys.argv[1])
source = root/'source'/'first'
source.mkdir(parents=True)
BackendJob.start = lambda *args, **kwargs: None
page = CurationPage('/no/worker', root)
picker = page.datasets
picker.blockSignals(True)
def refresh(key):
    row = dict(name='first', path=str(source), category='source', readable=True,
               error='', episodes=1, frames=3, identity={'dataset_id': key})
    picker.finished({'ok':True, 'result':{'datasets':[row]}})
refresh('original')
assert picker.choices.currentIndex() == 0
refresh('replaced')
assert picker.choices.currentIndex() == -1
dialog = _ResultDialog(page.job.python, root, page)
row = dict(path=str(source), state='종료', run_id='original')
dialog.finished_job({'ok':True, 'result':{'items':[row]}})
dialog.items.setCurrentIndex(1)
dialog.inspect()
assert not any(b.isEnabled() for b in dialog.actions.values())
dialog.finished_job({'ok':True, 'result':dict(row, references=[], can_trash=True,
                    can_restore=False, can_reconnect=False, token='review')})
assert dialog.actions['trash'].isEnabled()
from PyQt6.QtWidgets import QInputDialog, QMessageBox
dialog.inspect()
dialog.finished_job({'ok':True,'result':dict(row,references=[],can_trash=False,can_restore=True,
                    can_reconnect=False,token='proof',restore_as=True)})
assert '다른 이름' in dialog.actions['restore'].text()
QInputDialog.getText=lambda *a, **kw:('archived',True)
QMessageBox.question=lambda *a: QMessageBox.StandardButton.Yes
submitted=[]
dialog.job.start=lambda op,**kw:submitted.append((op,kw))
dialog.actions['restore'].click()
assert submitted[0][0]=='change_result' and submitted[0][1]['restore_name']=='archived'
assert submitted[0][1]['run_id']=='original' and submitted[0][1]['expected']=='proof'
dialog.items.setCurrentIndex(0)
assert not any(b.isEnabled() for b in dialog.actions.values())
assert not (root/'.workbench-trash').exists()
''', tmp_path)


def test_qt_mix_yaml_roundtrip_and_non_destructive_save(tmp_path):
    qt(r'''
from pathlib import Path
import sys, yaml
from PyQt6.QtWidgets import QApplication, QFileDialog
from robot_learning_workbench.ui.dataset_merge import DatasetMixDialog

app = QApplication([])
root = Path(sys.argv[1])
d = DatasetMixDialog('/no/worker', root)
recipe = dict(schema_version=1, kind='lerobot_mix', seed=17,
              sources=[dict(id='demo', dataset='../demo', weight=0.25)],
              sampling=dict(unit='source_episode', total=3), cameras=['side'],
              quality=dict(max_command_idle_fraction=0.23, exclude_saturated_frames=True),
              feedback_evaluations=['../eval'], output=dict(directory='../train'))
folder = root / 'recipes'
folder.mkdir()
path = folder / 'input.yaml'
path.write_text(yaml.safe_dump(recipe))
QFileDialog.getOpenFileName = lambda *a: (str(path), '')
d.load_recipe()
assert d.recipe() == recipe and d.base_dir == folder
assert d.total.isEnabled() and d.saturation.isChecked()
dest = folder / 'copy.yaml'
QFileDialog.getSaveFileName = lambda *a: (str(dest), '')
d.save_recipe()
assert dest.is_file(), d.status.text()
assert yaml.safe_load(dest.read_text()) == recipe
d.seed.setText('42')
d.save_recipe()
assert yaml.safe_load(dest.read_text()) == recipe
dest = root / 'new.yaml'
d.save_recipe()
moved = yaml.safe_load(dest.read_text())
for value, target in [(moved['sources'][0]['dataset'], 'demo'), (moved['output']['directory'], 'train'),
                      (moved['feedback_evaluations'][0], 'eval')]:
    assert (dest.parent / value).resolve() == root / target
dest = root / 'devices' / 'protected.yaml'
dest.parent.mkdir()
d.save_recipe()
assert not dest.exists() and '보존' in d.status.text()
previous = d.recipe()
for bad in [dict(recipe, kind='merge'),dict(recipe, sources=[dict(recipe['sources'][0], count=2)]),
            dict(recipe, unknown=True), dict(recipe, cameras=['wrist'])]:
    path.write_text(yaml.safe_dump(bad))
    d.load_recipe()
    assert d.recipe() == previous
(root / 'new.yaml').write_text(yaml.safe_dump(recipe))
d.preview_button.click()
assert not d.job and '변경' in d.status.text()
d.mode.setCurrentIndex(0)
d.sources.item(0, 2).setText('8')
d.add_folder(root / 'demo')
assert not d.total.isEnabled() and d.recipe()['sampling'] == {'unit':'source_episode'}
assert d.recipe()['sources'][0]['count'] == 8 and d.recipe()['sources'][1]['id'] != 'demo'
d.remove_source()
assert len(d.recipe()['sources']) == 1
''', tmp_path)


def test_qt_mix_preview_retirement_publish_and_handoff(tmp_path):
    qt(r'''
import sys
from pathlib import Path
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui import dataset_merge as ui
from robot_learning_workbench.ui.theme import apply_style

class FakeJob(QObject):
    finished = pyqtSignal(object)
    def __init__(self, python, parent):
        super().__init__(parent)
        self.retired = False
    def start(self, operation, **args):
        self.operation, self.args = operation, args
        calls.append(self)
    def retire(self):
        self.retired = True

ui.BackendJob = FakeJob
app = QApplication([])
root = Path(sys.argv[1])
calls, transfers = [], []
d = ui.DatasetMixDialog('/no/worker', root)
apply_style(d)
d.train_requested.connect(transfers.append)
d.add_folder(root / 'demo')
d.output.setText(str(root / 'result'))
d.show()
app.processEvents()
d.preview_button.click()
first = d.job
assert first.operation == 'mix_preview' and first.args['recipe'] == d.recipe()
assert first.args['workspace'] == first.args['base_dir'] == str(root)
assert not d.publish_button.isEnabled() and not d.train_button.isEnabled()
d.seed.setText('7')
assert first.retired and d.job is None
d.preview_button.click()
second = d.job
d.close()
assert second.retired and not d.isVisible()
d.show()
assert d.seed.text() == '7'
d.preview_button.click()
third = d.job
plan = dict(disk={'copy_bytes': 32, 'free_bytes': 1500}, counts={'demo':1}, split_counts={'train':2,'test':0,'val':0},
            excluded=[dict(source='demo',reason='idle')], requested_episodes=1,
            published_episodes=2, published_frames=48, cameras=['side','wrist'], output=d.output.text())
success = dict(ok=True,result=plan)
first.finished.emit(success)
second.finished.emit(success)
assert d.job is third and not d.publish_button.isEnabled()
third.finished.emit(dict(ok=False,error={'message':'occupied'}))
assert not d.publish_button.isEnabled() and 'occupied' in d.status.text()
d.preview_button.click()
d.job.finished.emit(success)
assert d.publish_button.isEnabled() and not d.train_button.isEnabled()
for text in ['원본 요청 1회', '발행 2구간', '48프레임', 'demo', 'idle', 'train 2', 'side', 'wrist', d.output.text()]:
    assert text in d.summary.toPlainText(), text
for w, h in [(1320,900), (1920,1080)]:
    d.resize(w,h)
    app.processEvents()
    assert d.width() <= w and d.height() <= h
    for control in [d.sources,d.summary,d.preview_button,d.publish_button,d.train_button,d.close_button]:
        assert control.isVisible() and d.rect().contains(control.mapTo(d, control.rect().bottomRight()))
    assert d.grab().save(str(root / f'mix-{w}.png'))
d.saturation.setChecked(True)
assert not d.publish_button.isEnabled()
d.preview_button.click()
d.job.finished.emit(success)
d.publish_button.click()
writer = d.job
d.publish_button.click()
d.reject()
d.close()
assert d.isVisible() and d.job is writer and not writer.retired and calls.count(writer) == 1
assert not d.form.isEnabled() and writer.operation == 'mix_publish' and writer.args['expected_plan'] == plan
writer.finished.emit(dict(ok=False,error={'message':'source changed'}))
assert not d.train_button.isEnabled() and not d.publish_button.isEnabled()
assert d.form.isEnabled() and d.preview_button.isEnabled() and 'source changed' in d.status.text()
d.preview_button.click()
d.job.finished.emit(success)
d.publish_button.click()
d.job.finished.emit(dict(ok=True,result={'output':d.output.text(),'publication':{'dataset_id':'mixed'}}))
assert d.publication['dataset_id'] == 'mixed'
assert d.train_button.isEnabled() and not transfers
d.train_button.click()
assert transfers == [d.output.text()]
d.remove_source()
assert d.publication is None
assert not d.train_button.isEnabled() and not d.publish_button.isEnabled()
d.close()
''', tmp_path)


def test_qt_multiple_target_regions_preview_and_open_without_start(tmp_path, monkeypatch):
    import json
    from checkpoint_fixture import target_batch
    from scene_contract.package import load_scene
    from robot_learning_workbench.ui import operations

    args = target_batch(tmp_path)
    scene = load_scene(args['scene'])
    monkeypatch.setattr(operations, '_evaluation_scene', lambda *_: (scene, args['scene']))
    request = {k: str(v) if k in ('source', 'template', 'destination', 'task_modules') else v
               for k, v in args.items() if k not in ('scene', 'output_root')}
    request['workspace'] = str(tmp_path)
    grid = execute(dict(operation='eval_grid', arguments=request))
    request['bounds_m'] = grid['bounds_m']
    assert operations.read_only_operation('target_datagen_preview', request)
    assert not operations.read_only_operation('target_datagen_draft', request)
    plan = execute(dict(operation='target_datagen_preview', arguments=request))
    assert plan['ready'], plan
    published = execute(dict(operation='target_datagen_draft', arguments=dict(request, expected_plan=plan)))
    assert all(row['saved'] for row in published['regions'])
    (tmp_path / 'view.json').write_text(json.dumps([grid, plan, published]))
    qt(r'''
import json, sys
from pathlib import Path
from PyQt6.QtWidgets import QApplication, QFileDialog
from robot_learning_workbench.ui.curation import CurationPage
app = QApplication([])
root = Path(sys.argv[1])
grid, plan, published = json.loads((root / 'view.json').read_text())
p = CurationPage('/no/worker', root)
p.datasets.refresh = lambda: None
p.resize(1320, 900)
p.show()
p.source = str(root / 'evaluation')
p.eval_identity = grid['dataset_identity']
p.eval_toggle.show()
p.eval_toggle.setChecked(True)
p.show_failure_grid(grid)
p.failure_grid.setCurrentCell(0, 0)
p.failure_grid.item(1, 1).setSelected(True)
assert p.selected_failures() == [[0,0],[1,1]]
assert '실패율 100.0%' in p.failure_grid.item(0, 0).toolTip()
assert '시작 위치' in p.eval_note.text() and '범위 밖 0' in p.eval_note.text()
QFileDialog.getOpenFileName = lambda *a: (str(root / 'recipe.yaml'), '')
QFileDialog.getSaveFileName = lambda *a: (str(root / 'target.yaml'), '')
jobs, opened = [], []
p.datagen_requested.connect(opened.append)
p.job.start = lambda op, **args: jobs.append((op, args))
p.draft_button.click()
assert jobs[-1][0] == 'target_datagen_preview' and len(jobs[-1][1]['regions']) == 2
p.hide()
p.show()
p.finished({'ok':True,'result':plan})
assert p.target_plan is None and not p.drafts_panel.isVisible()
p.draft_button.click()
p.finished({'ok':True,'result':plan})
assert p.save_drafts.isEnabled() and not p.open_draft.isEnabled()
p.drafts.item(1, 2).setText('2')
assert not p.save_drafts.isEnabled()
p.drafts.item(1, 2).setText('3')
p.recheck_drafts.click()
assert jobs[-1][1]['regions'][1]['num_episodes'] == 3
p.finished({'ok':True,'result':plan})
p.save_drafts.click()
assert jobs[-1][0] == 'target_datagen_draft' and jobs[-1][1]['expected_plan'] == plan
p.finished({'ok':True,'result':published})
assert not opened and not p.save_drafts.isEnabled()
for width, height in [(1320,900),(1920,1080)]:
    p.resize(width, height)
    app.processEvents()
    p.page_scroll.ensureWidgetVisible(p.drafts_panel)
    app.processEvents()
    assert p.width() <= width and p.drafts.isVisible() and p.open_draft.isVisible()
    assert p.grab().save(str(root / f'target-{width}.png'))
p.drafts.setCurrentCell(1,0)
p.open_draft.click()
assert opened == [published['regions'][1]['path']]
Path(opened[0]).write_text('external change')
p.open_draft.click()
assert len(opened) == 1 and '변경' in p.state.text()
p.failure_grid.clearSelection()
p.show_target_plan(published)
assert p.target_plan is None and not p.drafts_panel.isVisible()
p.close()
''', tmp_path)
