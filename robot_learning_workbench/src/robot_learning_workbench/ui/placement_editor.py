"""Qt Recipe placement editor. MuJoCo stays in the existing backend environment."""
import base64
from collections import deque
import json
from pathlib import Path

import yaml
from PyQt6.QtCore import QPointF, QProcess, QProcessEnvironment, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QGridLayout, QHBoxLayout,
    QApplication, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QSizePolicy, QSlider, QSplitter,
    QVBoxLayout, QWidget,
)

from .recipe_editor import RecipeSyntaxHighlighter

MOUSE_GUIDE = '좌클릭 선택·이동 · 빈 곳 드래그로 시점 회전 · 우클릭으로 이동 · 휠로 확대 · Q/E 물체 회전'
SIDE_GUIDE = '등록된 Side 카메라 · Q/E 물체 회전 · 배치 격자와 좌표축은 3D Free / Top-Down에서 표시'

def with_objects(text, objects):
    """Replace just the top-level objects mapping, keeping other YAML text intact."""
    root=yaml.compose(text)
    original=yaml.safe_load(text)
    if not isinstance(root,yaml.MappingNode) or not isinstance(original,dict):
        raise ValueError('Recipe는 YAML mapping이어야 합니다.')
    matches=[(key,value) for key,value in root.value if key.value=='objects']
    if len(matches)>1:
        raise ValueError('중복된 objects 항목을 YAML에서 정리하세요.')
    block=yaml.safe_dump({'objects':objects},sort_keys=False,allow_unicode=True)
    if root.flow_style:
        mapping=yaml.safe_dump(objects,default_flow_style=True,width=10**6,allow_unicode=True).strip()
        if matches:
            _,value=matches[0]
            start,end=value.start_mark.index,value.end_mark.index
            updated=text[:start]+mapping+text[end:]
        else:
            end=root.end_mark.index-1
            updated=text[:end]+(', ' if root.value else '')+'objects: '+mapping+text[end:]
    elif not matches:
        end=root.end_mark.index
        prefix=text[:end]
        updated=prefix+('' if prefix.endswith('\n') else '\n')+block+text[end:]
    else:
        key,value=matches[0]
        start=key.start_mark.index
        def last_content(node):
            if isinstance(node,yaml.MappingNode) and node.value:
                return max(last_content(child) for pair in node.value for child in pair) if not node.flow_style else node.end_mark.index
            if isinstance(node,yaml.SequenceNode) and node.value and not node.flow_style:
                return max(map(last_content,node.value))
            return node.end_mark.index
        end=last_content(value)
        if end and text[end-1]!='\n':
            next_line=text.find('\n',end)
            end=len(text) if next_line<0 else next_line+1
        updated=text[:start]+block+text[end:]
    result=yaml.safe_load(updated)
    expected={**original,'objects':objects}
    if result!=expected:
        raise ValueError('objects 블록이 다른 YAML 항목과 별칭으로 연결돼 있습니다.')
    return updated


class PlacementViewport(QWidget):
    action=pyqtSignal(str,dict)

    def __init__(self,parent=None):
        super().__init__(parent)
        self.setMinimumSize(300,230)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.image=QPixmap()
        self.view='Side Cam'
        self.button=None
        self.area=False
        self.start=None
        self.end=None
        self.selection=None
        self.can_rotate=False

    def sizeHint(self):
        return QSize(800,600)

    def image_rect(self):
        if self.image.isNull():return QRectF()
        size=self.image.size().scaled(self.size(),Qt.AspectRatioMode.KeepAspectRatio)
        return QRectF((self.width()-size.width())/2,(self.height()-size.height())/2,size.width(),size.height())

    def paintEvent(self,event):
        from PyQt6.QtGui import QColor,QPen

        painter=QPainter(self)
        painter.fillRect(self.rect(),QColor('#101113'))
        rect=self.image_rect()
        if rect.isEmpty():
            painter.setPen(QColor('#b1b4bc'))
            painter.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter,'MuJoCo 장면 불러오는 중…')
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(rect,self.image,QRectF(self.image.rect()))
        painter.fillRect(QRectF(rect.x()+10,rect.y()+10,104,26),QColor(0,0,0,150))
        painter.setPen(QColor('#f5f5f7'))
        painter.drawText(QRectF(rect.x()+18,rect.y()+10,88,26),Qt.AlignmentFlag.AlignVCenter,self.view)
        if self.start is not None and self.end is not None:
            painter.setPen(QPen(QColor('#ffd36b'),1.5))
            painter.setBrush(QColor(252,192,60,43))
            painter.drawRect(QRectF(self.start,self.end).normalized())

    def pointer(self,event,phase):
        rect=self.image_rect()
        if rect.isEmpty():return
        position=event.position()
        if phase=='press' and not rect.contains(position):return
        point=QPointF(min(rect.right(),max(rect.left(),position.x())),
                      min(rect.bottom(),max(rect.top(),position.y())))
        if self.area and self.button=='left':
            if phase=='press':self.start=point
            if phase=='move':self.end=point
            if phase=='release':self.start=self.end=None
            self.update()
        self.action.emit('pointer',dict(phase=phase,u=(point.x()-rect.x())/rect.width(),
                                       v=(point.y()-rect.y())/rect.height(),button=self.button,area=self.area))
        event.accept()

    def mousePressEvent(self,event):
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.button={Qt.MouseButton.LeftButton:'left',Qt.MouseButton.RightButton:'right',
                     Qt.MouseButton.MiddleButton:'middle'}.get(event.button())
        if self.button:self.pointer(event,'press')

    def mouseMoveEvent(self,event):
        if self.button:self.pointer(event,'move')

    def mouseReleaseEvent(self,event):
        if self.button:self.pointer(event,'release')
        self.button=None

    def wheelEvent(self,event):
        if not self.image.isNull():
            self.action.emit('zoom',{'delta':-.08*event.angleDelta().y()/120})
            event.accept()

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape and self.selection is not None:
            self.action.emit('select',{'name':None})
            event.accept()
            return
        direction={Qt.Key.Key_Q:-1,Qt.Key.Key_E:1}.get(event.key())
        modifiers=event.modifiers()
        if self.can_rotate and direction and modifiers in (Qt.KeyboardModifier.NoModifier,Qt.KeyboardModifier.ShiftModifier):
            snap=modifiers==Qt.KeyboardModifier.ShiftModifier
            self.action.emit('yaw',{'step':direction*(90 if snap else 5),'snap':snap})
            event.accept()
            return
        super().keyPressEvent(event)


class PlacementEditor(QDialog):
    def __init__(self,parent,python,editor,base,save_and_apply):
        super().__init__(parent)
        self.editor=editor
        self.save_and_apply=save_and_apply
        self.setWindowTitle('Recipe · 3D 물체 배치')
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.resize(1360,840)
        self.setMinimumSize(870,600)
        self.queue=deque()
        self.in_flight=False
        self.state={}
        self.refreshing=False
        self.closing=False
        self.buffer=bytearray()
        self.stderr=''
        self.process=QProcess(self)
        self.process.readyReadStandardOutput.connect(self.receive)
        self.process.readyReadStandardError.connect(self.read_error)
        self.process.finished.connect(self.worker_finished)
        self.process.errorOccurred.connect(self.worker_error)
        QApplication.instance().aboutToQuit.connect(self.close)

        layout=QVBoxLayout(self)
        layout.setContentsMargins(12,12,12,10)
        toolbar=QHBoxLayout()
        self.scene_label=QLabel('Scene Revision 불러오는 중…')
        toolbar.addWidget(self.scene_label,1)
        self.views=self.button_group(toolbar,('3D Free','Top-Down','Side Cam'),
                                     lambda name:self.send('view',name=name))
        self.top_snap=self.button(toolbar,'Snap to Surface',self.snap)
        self.apply=self.button(toolbar,'Apply to YAML',self.apply_yaml,primary=True)
        layout.addLayout(toolbar)
        split=QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(split,1)

        left=QWidget()
        left.setMinimumWidth(155)
        left_box=QVBoxLayout(left)
        left_box.addWidget(QLabel('Scene Objects'))
        self.items=QListWidget()
        self.items.itemChanged.connect(self.toggle)
        self.items.currentItemChanged.connect(self.select)
        left_box.addWidget(self.items,1)
        split.addWidget(left)

        self.viewport=PlacementViewport()
        self.viewport.action.connect(self.send_dict)
        split.addWidget(self.viewport)

        right=QWidget()
        right.setMinimumWidth(290)
        right_box=QVBoxLayout(right)
        right_box.addWidget(QLabel('Placement Settings'))
        modes=QHBoxLayout()
        self.modes=self.button_group(modes,('Fixed XY','Random Area'),
                                     lambda name:self.send('edit',mode='random' if name=='Random Area' else 'fixed'))
        right_box.addLayout(modes)
        surface_form=QFormLayout()
        self.surfaces=QComboBox()
        self.surfaces.currentIndexChanged.connect(self.select_surface)
        surface_form.addRow('Support Surface',self.surfaces)
        right_box.addLayout(surface_form)
        self.snap_button=self.button(right_box,'Snap to Surface',self.snap)
        self.xyz=QLabel('World XYZ (m) · —')
        self.xyz.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right_box.addWidget(self.xyz)
        self.frame_label=QLabel('Recipe frame · —')
        right_box.addWidget(self.frame_label)
        yaw_row=QHBoxLayout()
        yaw_row.addWidget(QLabel('Yaw'))
        self.yaw_slider=QSlider(Qt.Orientation.Horizontal)
        self.yaw_slider.setRange(0,360)
        self.yaw_slider.setAccessibleName('Yaw 슬라이더')
        self.yaw_slider.valueChanged.connect(self.slider_yaw)
        yaw_row.addWidget(self.yaw_slider,1)
        self.yaw_input=QDoubleSpinBox()
        self.yaw_input.setAccessibleName('Yaw 각도')
        self.yaw_input.setRange(0.,360.)
        self.yaw_input.setDecimals(2)
        self.yaw_input.setSingleStep(5.)
        self.yaw_input.setSuffix('°')
        self.yaw_input.setKeyboardTracking(False)
        self.yaw_input.valueChanged.connect(self.send_yaw)
        yaw_row.addWidget(self.yaw_input)
        right_box.addLayout(yaw_row)
        snap_row=QHBoxLayout()
        self.yaw_previous=self.button(snap_row,'-90°',lambda:self.send('yaw',step=-90,snap=True))
        self.yaw_snap=self.button(snap_row,'90° 정렬',lambda:self.send('yaw',snap=True))
        self.yaw_next=self.button(snap_row,'+90°',lambda:self.send('yaw',step=90,snap=True))
        self.yaw_snap.setToolTip('Recipe 프레임의 가장 가까운 90° 축에 정렬합니다. Q/E는 5°, Shift+Q/E는 90°씩 회전합니다.')
        right_box.addLayout(snap_row)
        self.restore_button=self.button(right_box,'Scene 원래 위치로 복원',
                                       lambda:self.send('edit',original=True,mode='fixed'))
        self.settle_button=self.button(right_box,'물리 안착 확인',lambda:self.send('settle'))

        self.area_panel=QWidget()
        bounds=QGridLayout(self.area_panel)
        bounds.setContentsMargins(0,0,0,0)
        self.bound_boxes=[]
        for index,name in enumerate(('X min','Y min','X max','Y max')):
            item=QDoubleSpinBox()
            item.setAccessibleName(name)
            item.setRange(-100.,100.)
            item.setDecimals(5)
            item.setSingleStep(.005)
            item.setSuffix(' m')
            row,col=divmod(index,2)
            bounds.addWidget(QLabel(name),row*2,col)
            bounds.addWidget(item,row*2+1,col)
            self.bound_boxes.append(item)
        self.area_draw=QPushButton('뷰에서 영역 그리기')
        self.area_draw.setCheckable(True)
        self.area_draw.toggled.connect(self.set_area_tool)
        bounds.addWidget(self.area_draw,4,0)
        self.bounds_button=self.button(bounds,'영역 적용',self.set_bounds,row=4,column=1)
        right_box.addWidget(self.area_panel)
        right_box.addWidget(QLabel('Live Recipe YAML'))
        self.live=QPlainTextEdit()
        self.live.setObjectName('codeEditor')
        self.live.setReadOnly(True)
        self.highlighter=RecipeSyntaxHighlighter(self.live.document())
        right_box.addWidget(self.live,1)
        split.addWidget(right)
        split.setSizes([190,795,315])
        split.setStretchFactor(1,1)
        for index in range(3):split.setCollapsible(index,False)

        self.status=QLabel(MOUSE_GUIDE)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.sync_controls()
        data=editor.data()
        inputs=data.get('inputs',{})
        path=inputs.get('scene')
        if not isinstance(path,str) or not path:
            self.error('실행 설정에서 Scene과 Revision을 먼저 선택하세요.')
            return
        if not isinstance(data.get('objects',{}),dict):
            self.error('Recipe의 objects 블록은 YAML mapping이어야 합니다.')
            return
        selected=(Path(base)/path).resolve()
        project=selected if selected.is_dir() else next((p for p in selected.parents if (p/'project.yaml').is_file()),selected.parent)
        env=QProcessEnvironment.systemEnvironment()
        # This local worker owns its GL context. Qt and other workflow processes
        # keep their original contexts and use their usual Python environments.
        if not env.value('MUJOCO_GL'):
            env.insert('MUJOCO_GL','egl' if not env.value('DISPLAY') or env.value('QT_QPA_PLATFORM')=='offscreen' else 'glfw')
        self.process.setProcessEnvironment(env)
        self.process.started.connect(lambda:self.send('open',path=str(selected),project=project.name,
                                    revision=inputs.get('scene_revision'),objects=data.get('objects',{})))
        self.process.start(str(python),['-B','-m','robot_learning_workbench.engines.mujoco.placement_worker'])

    @staticmethod
    def button(layout,text,callback,*,primary=False,row=None,column=None):
        button=QPushButton(text)
        button.setAutoDefault(False)
        if primary:button.setObjectName('primaryAction')
        button.clicked.connect(callback)
        if row is None:layout.addWidget(button)
        else:layout.addWidget(button,row,column)
        return button

    def button_group(self,layout,names,callback):
        group=QButtonGroup(self)
        buttons={}
        for name in names:
            button=self.button(layout,name,lambda _,name=name:callback(name))
            button.setCheckable(True)
            group.addButton(button)
            buttons[name]=button
        return buttons

    def error(self,message):
        if not self.closing:self.status.setText(message)

    def read_error(self):
        self.stderr=(self.stderr+bytes(self.process.readAllStandardError()).decode(errors='replace'))[-1500:]

    def worker_error(self,*_):
        if not self.closing:self.error(self.process.errorString())

    def worker_finished(self,*_):
        if not self.closing:
            self.error(self.stderr.strip() or 'MuJoCo 미리보기 연결이 종료됐습니다.')
            self.state={}
            self.in_flight=False
            self.queue.clear()
            self.sync_controls()

    def send_dict(self,op,args):
        self.send(op,**args)

    def send(self,op,**args):
        if self.process.state()!=QProcess.ProcessState.Running:return
        latest={'op':op,'args':args}
        previous=self.queue[-1] if self.queue else None
        coalesced={'pointer':'phase','yaw':'degrees'}.get(op)
        if op=='zoom' and previous is not None and previous['op']=='zoom':
            previous['args']['deltas'].append(args['delta'])
        elif op=='zoom':
            self.queue.append({'op':'zoom','args':{'deltas':[args['delta']]}})
        elif (previous is not None and coalesced and previous['op']==op
                and coalesced in args and coalesced in previous['args']
                and (op!='pointer' or args['phase']==previous['args']['phase']=='move')):
            self.queue[-1]=latest
        else:self.queue.append(latest)
        self.dispatch()

    def dispatch(self):
        if self.in_flight or not self.queue:return
        try:
            payload=json.dumps(self.queue.popleft(),allow_nan=False)
        except (ValueError,TypeError) as error:
            self.error(str(error))
            self.dispatch()
            return
        self.in_flight=True
        self.apply.setEnabled(False)
        self.process.write((payload+'\n').encode())

    def receive(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        while b'\n' in self.buffer:
            line,_,tail=self.buffer.partition(b'\n')
            self.buffer=bytearray(tail)
            self.in_flight=False
            try:reply=json.loads(line)
            except ValueError:
                self.error('MuJoCo 미리보기 응답을 읽지 못했습니다.')
                self.sync_controls()
                self.dispatch()
                continue
            if reply.get('entries') is not None:
                self.populate(reply)
            if reply.get('state') is not None:
                self.state=reply['state']
            if reply.get('image'):
                self.viewport.image.loadFromData(base64.b64decode(reply['image']))
                self.viewport.view=self.state['view']
                self.viewport.update()
            guide=SIDE_GUIDE if self.state.get('view')=='Side Cam' else MOUSE_GUIDE
            self.error(reply.get('message') or self.state.get('warning') or guide)
            self.sync_controls()
            self.dispatch()

    def populate(self,reply):
        self.refreshing=True
        self.scene_label.setText(reply['project']+'  ·  '+reply['revision'])
        self.surfaces.addItems(reply['surfaces'])
        for row in reply['entries']:
            label=row['id'] if row['editable'] else row['id']+'  ·  고정'
            item=QListWidgetItem(label,self.items)
            item.setData(Qt.ItemDataRole.UserRole,row['id'])
            if row['editable']:
                item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Unchecked)
        self.refreshing=False

    def sync_controls(self):
        self.refreshing=True
        state=self.state
        objects=state.get('objects',{})
        name=state.get('selected')
        enabled=name in objects and bool(state.get('surface'))
        if name is None:
            self.items.setCurrentRow(-1)
            self.items.clearSelection()
        for row in range(self.items.count()):
            item=self.items.item(row)
            ident=item.data(Qt.ItemDataRole.UserRole)
            if item.flags()&Qt.ItemFlag.ItemIsUserCheckable:
                wanted=Qt.CheckState.Checked if ident in objects else Qt.CheckState.Unchecked
                if item.checkState()!=wanted:item.setCheckState(wanted)
            if ident==name:self.items.setCurrentItem(item)
        for key,button in self.views.items():
            button.setEnabled(bool(state))
            button.setChecked(key==state.get('view'))
        random=state.get('random',False)
        for key,button in self.modes.items():
            button.setEnabled(enabled)
            button.setChecked(key==('Random Area' if random else 'Fixed XY'))
        self.surfaces.setCurrentIndex(self.surfaces.findText(state.get('surface') or ''))
        for widget in (self.surfaces,self.snap_button,self.top_snap,self.restore_button,self.settle_button):
            widget.setEnabled(enabled)
        yaw=state.get('yaw_deg')
        self.viewport.selection=name
        self.viewport.can_rotate=yaw is not None
        for widget in (self.yaw_slider,self.yaw_input,self.yaw_previous,self.yaw_snap,self.yaw_next):
            widget.setEnabled(yaw is not None)
        if not self.yaw_slider.isSliderDown():
            self.yaw_slider.setValue(round(yaw or 0.))
            self.yaw_input.setValue(yaw or 0.)
        self.area_panel.setVisible(enabled and random)
        if not (enabled and random):self.area_draw.setChecked(False)
        bounds=state.get('bounds')
        if bounds and not any(box.hasFocus() for box in self.bound_boxes):
            for box,value in zip(self.bound_boxes,[*bounds[0],*bounds[1]]):
                box.setValue(value)
        xyz=state.get('xyz')
        self.xyz.setText('World XYZ (m) · '+(', '.join(f'{v:.4f}' for v in xyz) if xyz else '—'))
        self.frame_label.setText('Recipe frame · '+(state.get('frame') or '—'))
        text=yaml.safe_dump({'objects':objects},sort_keys=False,allow_unicode=True)
        if self.live.toPlainText()!=text:self.live.setPlainText(text)
        self.apply.setEnabled(bool(state) and not self.in_flight and not self.queue)
        self.refreshing=False

    def select_surface(self,*_):
        if not self.refreshing and self.surfaces.currentText():
            self.send('edit',surface=self.surfaces.currentText())

    def snap(self):
        self.send('edit')

    def send_yaw(self,degrees):
        if not self.refreshing:
            self.send('yaw',degrees=degrees)

    def slider_yaw(self,degrees):
        if not self.refreshing:
            blocked=self.yaw_input.blockSignals(True)
            self.yaw_input.setValue(degrees)
            self.yaw_input.blockSignals(blocked)
            self.send_yaw(degrees)

    def set_area_tool(self,enabled):
        self.viewport.area=enabled
        self.viewport.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)
        if enabled:self.status.setText('지지면에서 마우스로 사각형을 그리세요. Top-Down에서 범위를 확인할 수 있습니다.')

    def set_bounds(self):
        a,b,c,d=(box.value() for box in self.bound_boxes)
        self.send('edit',mode='random',bounds=[[a,b],[c,d]])

    def select(self,item,_previous):
        if not self.refreshing:
            self.send('select',name=item.data(Qt.ItemDataRole.UserRole) if item is not None else None)

    def toggle(self,item):
        if not self.refreshing and item.flags()&Qt.ItemFlag.ItemIsUserCheckable:
            self.send('toggle',name=item.data(Qt.ItemDataRole.UserRole),enabled=item.checkState()==Qt.CheckState.Checked)

    def apply_yaml(self):
        try:
            self.editor.text.setPlainText(with_objects(self.editor.text.toPlainText(),self.state['objects']))
            if self.save_and_apply(dialog=self):self.accept()
            else:self.status.setText('objects를 YAML 편집본에 반영했습니다. 저장 및 적용에서 Prepare할 수 있습니다.')
        except (OSError, ValueError, yaml.YAMLError) as error:
            self.error(str(error))

    def done(self,result):
        self.closing=True
        if self.process.state()!=QProcess.ProcessState.NotRunning:
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(350):
                self.process.kill()
                self.process.waitForFinished(500)
        super().done(result)


def open_placement(settings,python,base):
    try:
        parent=settings.yaml_dialog if settings.yaml_dialog.isVisible() else settings
        dialog=PlacementEditor(parent,python,settings.editor,base,settings.save_and_apply)
    except (ValueError,yaml.YAMLError) as error:
        settings.error.emit(str(error))
        return
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.open()
