"""Codex-first authoring through the current single-screen Workbench entry."""
from test_reconstruction_ui import qt_check
import pytest


def test_retired_geometry_settings_do_not_become_runtime_requirements(tmp_path):
    qt_check(tmp_path,'''
model=Path(sys.argv[1])/'weights';model.write_bytes(b'local test checkpoint')
source=Path(sys.argv[1])/'mast3r';(source/'mast3r').mkdir(parents=True)
(source/'mast3r/model.py').write_text('# installed source fixture')
config={'candidate':'same_candidate','sam':{'python':sys.executable,'model':str(model)},
 'geometry':{'backend':'mast3r_colmap','python':sys.executable,'model':str(model),
             'source':str(source),'colmap_python':sys.executable}}
write(p.root/'input/reconstruction.yaml',config)
d=ui.ReconstructionDialog(p.root,sys.executable)
assert d.configuration()==config
assert not d.findChildren(QTabWidget)and not d.findChildren(QTableWidget)
assert len(d.findChildren(ui.QComboBox))==3
models=[{'model':'test','defaultReasoningEffort':'high','supportedReasoningEfforts':[{'reasoningEffort':'high'}]}]
d.account_result({'snapshot':{'version':'test cli','logged_in':True,'account':{},'models':models,'usage':[]}},0)
commands=[];d.start_cli=lambda args:commands.append(args)
d.launch()
assert commands[0][0]=='reconstruct' and '--run-modeling' not in commands[0]
sent=read(Path(commands[0][commands[0].index('--config')+1]))
assert sent['candidate']=='same_candidate'and sent['geometry']==config['geometry']
assert d.effort.currentData()=='high'
d.close()
''')




def test_existing_scene_prepare_button_opens_current_dialog_with_saved_backend(tmp_path):
    qt_check(tmp_path,'''
from robot_learning_workbench.ui.scene_inputs import SceneInputs
config={'candidate':'saved','geometry':{'backend':'mast3r_colmap','source':'saved runtime'}}
write(p.root/'input/reconstruction.yaml',config)
seen=[]
def inspect(dialog):
 assert dialog.configuration()['geometry']['backend']=='mast3r_colmap'
 assert dialog.configuration()==config
 assert not dialog.findChildren(QTabWidget)and not dialog.findChildren(QTableWidget)
 seen.append(dialog.candidate_name)
 return 0
ui.ReconstructionDialog.exec=inspect
panel=SceneInputs(p.root.parent)
panel.backend_python=sys.executable
panel.load({'project':str(p.root),'notes':'Scene memo retained','inputs':[]})
assert panel.reconstruct.isEnabled()
panel.reconstruct.click()
assert seen==['saved']and panel.note_text()=='Scene memo retained'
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
