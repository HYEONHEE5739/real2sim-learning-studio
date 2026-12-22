"""Codex-first authoring through the current single-screen Workbench entry."""
from test_reconstruction_ui import qt_check


def test_scene_prepare_opens_current_dialog_with_saved_scene_state(tmp_path):
    qt_check(tmp_path,'''
from robot_learning_workbench.ui.scene_inputs import SceneInputs
write(p.root/'input/reconstruction.yaml',{'scene_state_id':'saved'})
seen=[]
def inspect(dialog):
 assert dialog.configuration()['scene_state_id']=='saved'
 assert not dialog.findChildren(QTabWidget) and not dialog.findChildren(QTableWidget)
 seen.append(dialog.candidate_name)
 return 0
ui.ReconstructionDialog.exec=inspect
panel=SceneInputs(p.root.parent)
panel.backend_python=sys.executable
panel.load({'project':str(p.root),'notes':'Scene memo retained','inputs':[]})
assert panel.reconstruct.isEnabled()
panel.reconstructionRequested.connect(panel.open_reconstruction)
panel.reconstruct.click()
assert len(seen)==1 and panel.note_text()=='Scene memo retained'
panel.close()
''')


def test_initial_batch_defaults_to_scene_photos_without_relabeling_capture(tmp_path):
    qt_check(tmp_path,'''
from real2sim_builder.ui_reconstruction import saved_configuration
images=[{'id':'phone','role':'scene_photo','scene_state_id':'photos'},
        {'id':'sensor','role':'capture','scene_state_id':'capture'},
        {'id':'model','role':'model_reference','scene_state_id':'reference'}]
write(p.root/'input/evidence.yaml',{'images':images})
assert saved_configuration(p,'same')['scene_state_id']=='photos'
assert p.evidence['images']==images
''')
