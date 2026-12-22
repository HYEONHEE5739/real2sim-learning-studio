import copy
import numpy as np
from real2sim_builder.scene import value


def test_shared_camera_seeds_preserve_nominal_optical_frame_and_measured_intrinsics():
    from real2sim_builder.calibration.wrist import initialize_alignment_sensors
    t=np.eye(4);t[2,3]=-.5
    side={'id':'side','camera_type':'side','frame':'world','resolution':[640,480],'pose':value(None),'K':value(None),'distortion':value(None)}
    wrist=copy.deepcopy(side);wrist.update(id='wrist',camera_type='wrist',frame='robot_link_optical',pose=value(np.eye(4).tolist(),'estimated'))
    wrist['K']=value([[510,0,320],[0,510,240],[0,0,1]],'measured',['bench calibration'])
    external=copy.deepcopy(side);external.update(id='photo',camera_type='external',pose=value(t.tolist(),'estimated'))
    scene={'objects':[],'cameras':[external,side,wrist],'robot_rig':{'optical_frame':'optical'}}
    original=copy.deepcopy(wrist)
    initialize_alignment_sensors(scene,[{'camera':s,'camera_type':s,'resolution':[640,480]} for s in ('side','wrist')])
    assert side['pose']['value']==t.tolist() and side['pose']['provenance']=='estimated'
    assert wrist['K']==original['K'] and wrist['pose']==original['pose']
    assert side['K']['value'][0][0]>0 and side['distortion']['provenance']=='estimated'


def test_scene_prepare_create_button_runs_builder_in_fresh_candidate(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys
    code = """
from pathlib import Path
import sys
from PyQt6.QtCore import QProcess
from PyQt6.QtWidgets import QApplication,QPushButton
from robot_learning_workbench.ui.scene_inputs import SceneInputs
from real2sim_builder import ui_reconstruction
from real2sim_builder.files import read
from real2sim_builder.project import Project

app=QApplication([])
root=Path(sys.argv[1])
project=Project.create(root/'scenes','Scene 만들기 UI')
inputs=SceneInputs(root)
assert inputs.reconstruct.text()=='Scene 만들기'
assert '초기 Scene 정합' not in [button.text() for button in inputs.findChildren(QPushButton)]
assert not inputs.reconstruct.isEnabled()

snapshot={'logged_in':True,'version':'test','models':[{'model':'test-model',
          'supportedReasoningEfforts':[{'reasoningEffort':'low'}],'defaultReasoningEffort':'low'}],
          'usage':[]}
ui_reconstruction.ReconstructionDialog.refresh_account=lambda self:self.account_result(
    {'snapshot':snapshot},self.generation)
launched=[]
def run_dialog(dialog):
    assert dialog.windowTitle()=='Agent Real2Sim · Scene 만들기'
    assert dialog.start.text()=='새로 생성'
    dialog.start.click()
    assert dialog.process.arguments()[:4]==['-B','-m','real2sim_builder.cli','reconstruct'],dialog.summary.toPlainText()
    assert dialog.process.state()==QProcess.ProcessState.NotRunning or dialog.process.waitForFinished(15000)
    report=read(project.root/'scratch/agent'/dialog.candidate_name/'reconstruction.json')
    assert dialog.process.exitCode()==2 and report['status']=='NEEDS_MORE_DATA'
    assert report['needs'] and report['modeling_calls']==0
    assert not list((project.root/'scratch/agent').rglob('request_*'))
    launched.append(dialog.candidate_name)
    dialog.close()
    return 0
ui_reconstruction.ReconstructionDialog.exec=run_dialog
inputs.backend_python=sys.argv[2]
inputs.load({'project':str(project.root)})
assert inputs.reconstruct.isEnabled()
inputs.reconstructionRequested.connect(inputs.open_reconstruction)
inputs.reconstruct.click()
assert launched==['auto_001']
inputs.close()
"""
    qt=Path(os.environ.get('QT_PYTHON', Path('workbench_runs/runtime/qt/bin/python3.11').absolute()))
    env=dict(os.environ,QT_QPA_PLATFORM='offscreen',XDG_CONFIG_HOME=str(tmp_path/'qt-settings'),
             REAL2SIM_CODEX_HOME=str(tmp_path/'codex-home'))
    run=subprocess.run([qt,'-B','-c',code,str(tmp_path),sys.executable],env=env,
                       text=True,capture_output=True,timeout=25)
    assert run.returncode==0,run.stderr


def test_prior_registration_preserves_scale_and_verifies_scene_identity(tmp_path):
    import pytest
    from real2sim_builder.files import sha, write
    from real2sim_builder.calibration.wrist import initialize_alignment_sensors
    from scene_fixture import table_scene
    old = table_scene()
    centers = [[0, 0, .03], [.12, 0, .03], [0, .2, .03]]
    for index, xyz in enumerate(centers):
        block = copy.deepcopy(old['objects'][1])
        block['id'] = f'b{index}'
        matrix = np.eye(4)
        matrix[:3, 3] = xyz
        block['pose'] = value(matrix.tolist(), 'estimated')
        old['objects'].append(block)
    old['frames']['robot_base'] = {'parent': 'world', 'transform': value(np.eye(4).tolist(), 'estimated')}
    path = tmp_path/'authored_scene.json'
    write(path, old)
    write(tmp_path/'manifest.json', {'files': [{'path':path.name}]})
    prior = {'package':str(tmp_path),
             'object_correspondences':{f'b{i}':f'b{i}' for i in range(3)}}
    new = copy.deepcopy(old)
    delta = np.array([-.15,.24,.01])
    for obj in new['objects'][-3:]:
        pose = np.array(obj['pose']['value'])
        pose[:3,3] += delta
        obj['pose'] = value(pose.tolist(), 'estimated')
    new['cameras'][0]['pose'] = value(None)
    frozen = copy.deepcopy(new['objects'])
    initialize_alignment_sensors(new,[{'camera':'side','camera_type':'side','resolution':[160,120]}],prior=prior)
    expected=np.array(old['cameras'][0]['pose']['value'])
    expected[:3,3]+=delta
    np.testing.assert_allclose(new['cameras'][0]['pose']['value'],expected,atol=1e-10)
    assert new['objects']==frozen and new['cameras'][0]['pose']['provenance']=='estimated'
    write(tmp_path/'manifest.json', {'files':[]})
    with pytest.raises(ValueError,match='missing from manifest'):
        initialize_alignment_sensors(new,[],prior=prior)
