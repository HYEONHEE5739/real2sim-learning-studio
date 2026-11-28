"""Presentation tests with no devices, network, or Agent execution."""
from test_ui_restoration import qt


def test_scene_make_autosaves_then_opens_and_preserves_failed_draft(tmp_path):
    qt('''
from pathlib import Path
import sys
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.session_page import CapturePage
from robot_learning_workbench.ui.jobs import BackendJob
app=QApplication([])
BackendJob.start=lambda *_a,**_kw:None
root=Path(sys.argv[1])
page=CapturePage('/no/worker','modules',root)
record={'project':str(root/'scenes/test'),'name':'test','notes':'old'}
page.project_result({'ok':True,'result':record})
calls=[]
page.job.start=lambda op,**args: calls.append((op,args))
page.materials.open_reconstruction=lambda:calls.append('open')
page.notes.setPlainText('new')
page.materials.pending.append({'path':str(root/'sample.png'),'role':'scene_photo'})
page.materials.reconstruct.click()
assert len(calls)==1 and calls[0][0]=='session_materials'
assert calls[0][1]['notes']=='new' and calls[0][1]['files'][0]['role']=='scene_photo'
page.materials.reconstruct.click()
assert len(calls)==1
page.project_result({'ok':False,'error':{'message':'read-only fixture'}})
assert len(calls)==1 and page.materials.pending and page.notes.toPlainText()=='new'
page.materials.reconstruct.click()
page.project_result({'ok':True,'result':dict(record,notes='new')})
assert len(calls)==3 and calls[-1]=='open' and not page.materials.has_unsaved_materials()
page.materials.reconstruct.click()
assert calls[-2:]==['open','open']
page.close()
''',tmp_path)


def test_viewport_hud_keeps_full_rgb_and_realign_enters_existing_selector(tmp_path):
    qt('''
import sys
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor,QPixmap,QPainter
from PyQt6.QtWidgets import QApplication
from real2sim_builder import ui_reconstruction
from robot_learning_workbench.ui.real_sim_page import RealSimPage
from robot_learning_workbench.ui.theme import apply_style
app=QApplication([])
root=Path(sys.argv[1]);page=RealSimPage('/no/worker','modules',root)
apply_style(page);page.resize(1100,720);page.show();app.processEvents()
assert set(page.previews)=={'side','sim_side','wrist','sim_wrist'}
page.view_mode.setCurrentIndex(0);app.processEvents()
assert not page.previews['wrist'].isVisible()
view=page.previews['side']
assert view.hud.parent() is view and 'REAL SIDE' in view.hud.text()
pix=QPixmap(640,480);pix.fill(QColor('red'))
painter=QPainter(pix);painter.fillRect(0,470,640,10,QColor('lime'));painter.end()
view.setPixmap(pix);app.processEvents()
result=view.grab().toImage()
size=pix.size().scaled(view.size(),Qt.AspectRatioMode.KeepAspectRatio)
assert view.hud.x()==(view.width()-size.width())//2+4
assert view.hud.y()==(view.height()-size.height())//2+4
bottom=(view.height()+size.height())//2-3
assert result.pixelColor(view.width()//2,bottom).green()>200
calls=[]
ui_reconstruction.choose_alignment=lambda roots,python,parent,**kwargs:calls.append((list(roots),kwargs))
page.project={'project':str(root/'scene')}
page.main_refit.click()
assert calls==[([str(root/'scene')],{'engine':'mujoco'})]
page.stop_timers();page.close()
''',tmp_path)
