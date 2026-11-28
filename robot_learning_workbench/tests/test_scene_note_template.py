import os,subprocess
from test_workbench_window import UI


def test_scene_notes_start_with_editable_template_and_preserve_saved_text(tmp_path):
    code='''
import sys
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.scene_inputs import SceneInputs
app=QApplication([]);panel=SceneInputs('.')
assert not panel.notes.toPlainText()
assert '자유롭게'in panel.notes.placeholderText()
panel.load(dict(notes='',notes_saved=False))
assert not panel.notes.toPlainText()
assert '별도 필수 치수 입력은 없습니다'in panel.notes.placeholderText()
panel.load(dict(notes='My measured scene',notes_saved=True))
assert panel.notes.toPlainText()=='My measured scene'
panel.load(dict(notes='',notes_saved=True))
assert not panel.notes.toPlainText()
original='Line one\\r\\n日本語 💜\\r\\n'
saved=[];panel.saveRequested.connect(lambda files,text:saved.append(text))
panel.load(dict(project=sys.argv[1],notes=original,notes_saved=True))
assert panel.note_text()==original and not panel.has_unsaved_materials()
assert not saved
panel.notes.setPlainText('edited text')
assert not saved
QTest.qWait(800)
assert saved==['edited text'],repr(saved)
'''
    result=subprocess.run([UI,'-B','-c',code,str(tmp_path)],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stdout+result.stderr
