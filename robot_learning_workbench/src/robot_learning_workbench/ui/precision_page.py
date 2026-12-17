"""Studio calibration. The worker owns all measurements, validation and writes."""
import json
import math
from pathlib import Path

import yaml
from PyQt6.QtCore import QPointF, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog,
                             QLabel, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStyle, QStyleOptionButton,
                             QVBoxLayout, QWidget)
from scene_contract.so101 import JOINTS, joint_specs

from .jobs import BackendJob
from .paths import save_session_recipe
from .session_client import SessionClient


_BLUE, _GREEN, _MUTED = '#6bbaff', '#42dbab', '#9baabc'


def _pair(label, row, key, color):
    value = row.get(key+'_rad')
    angle = '—' if value is None else (f'{math.degrees(value):+.1f}°' if value else '0.0°')
    raw = row.get(key+'_raw')
    label.setText(f'<span style="color:{color};font-weight:600">{angle}</span><br>'
                  f'<span style="color:{_MUTED};font-size:11px">RAW {raw if raw is not None else "—"}</span>')


class _AxisCheck(QCheckBox):
    """Keep the theme's indicator, adding a visible mark even in the mixed state."""

    def paintEvent(self,event):
        super().paintEvent(event)
        if self.checkState() == Qt.CheckState.Unchecked:
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        box = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor('white'),2))
        p.translate(box.center())
        if self.checkState()==Qt.CheckState.PartiallyChecked:
            p.drawLine(-4,0,4,0)
        else:
            p.drawLine(-4,0,-1,3)
            p.drawLine(-1,3,4,-3)


class _Gauge(QWidget):
    """Render a fixed signed scale. The white marker is independent of the saved ends."""

    def __init__(self, detailed=False):
        super().__init__()
        self.detailed = detailed
        self.row = {}
        self.setMinimumSize(160 if detailed else 100, 72 if detailed else 28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def display(self, row, color):
        self.row, self.color = row, color
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = self.row
        big = self.detailed
        middle, y = self.width()/2, self.height()/2
        half = middle - (22 if big else 8)
        width = 6 if big else 4
        def line(x1,y1,x2,y2,color,w):
            p.setPen(QPen(QColor(color),w))
            p.drawLine(QPointF(x1,y1),QPointF(x2,y2))
        line(middle-half,y,middle+half,y,'#3c495c',width)
        span = row.get('span_rad')
        if big:
            for i in range(-20,21):
                x = middle+i*half/20
                line(x,y+9,x,y+(18 if i%5==0 else 13),'#667689',1)
            if span:
                for i in (-1,0,1):
                    tick = f'{math.degrees(span)*i:.0f}°'
                    p.drawText(int(middle+i*half)-24,int(y+18),48,17,
                               Qt.AlignmentFlag.AlignCenter,tick)
        if row.get('zero_raw') is None:
            return
        def x_for(key):
            value = row.get(key+'_rad')
            if value is None or not span:
                return None
            return middle + half * max(-1.,min(1.,value/span))
        lo, hi, x = map(x_for,('min','max','current'))
        if lo is not None and hi is not None and hi > lo:
            line(lo,y,hi,y,self.color,width)
            for edge in (lo,hi):
                line(edge,y-7,edge,y+7,self.color,2)
        line(middle,y-9,middle,y+9,'#e8eff8',2)
        if x is not None or row.get('current_raw') == row['zero_raw']:
            x = middle if x is None else x
            p.setPen(QPen(QColor(self.color if big else '#141920'),3 if big else 2))
            p.setBrush(QColor('white'))
            radius = 7 if big else 5
            p.drawEllipse(QPointF(x,y),radius,radius)
            if big:
                p.setPen(QColor('#dceeff'))
                p.drawText(max(0,min(int(x)-42,self.width()-84)),int(y-32),84,18,
                           Qt.AlignmentFlag.AlignCenter, f"RAW {row['current_raw']}")


class PrecisionPage(QWidget):
    profile_saved = pyqtSignal(object)

    def __init__(self, python, modules, workspace, parent=None):
        super().__init__(parent)

        self.workspace = Path(workspace).resolve()
        self.client = SessionClient(python,modules,self)
        self.client.progress.connect(self.update_progress)
        self.client.error.connect(self.error)
        self.client.received.connect(self.received)
        self.client.terminal.connect(self.ended)
        self.binding = BackendJob(python,self)
        self.binding.finished.connect(self.bound)
        self.binding_pending = False
        self.prompt = self.pending = self.fresh_result = self.last_response = None
        self.failure = ''
        self.consumed = set()
        self.detail_joint = JOINTS[0]
        self.baseline = self.rows = {}
        self.selected = set(JOINTS)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.scroll = scroll
        layout.addWidget(scroll)
        panel = QWidget()
        page = QVBoxLayout(panel)
        page.setContentsMargins(12,8,12,8)
        page.setSpacing(8)
        scroll.setWidget(panel)

        top = QHBoxLayout()
        page.addLayout(top)
        title = QLabel('관절 영점 · 범위 보정')
        title.setObjectName('dashboardTitle')
        top.addWidget(title)
        self.axis_version = QLabel()
        self.axis_version.setObjectName('mutedLabel')
        self.axis_version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        top.addWidget(self.axis_version,1)
        self.role = QComboBox()
        self.role.addItem('Follower','follower')
        self.role.addItem('Leader','leader')
        top.addWidget(self.role)
        self.fresh = QPushButton('＋ 새 보정 시작')
        self.fresh.clicked.connect(self.fresh_start)
        top.addWidget(self.fresh)
        selectors = QHBoxLayout()
        page.addLayout(selectors)
        self.configuration, self.project = QComboBox(), QComboBox()
        for title,widget in (('장치 설정',self.configuration),('프로젝트',self.project)):
            selectors.addWidget(QLabel(title))
            widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            widget.setMinimumContentsLength(14)
            selectors.addWidget(widget,1)
        self.refresh_button = QPushButton('새로고침')
        self.refresh_button.clicked.connect(self.refresh)
        self.apply_button = QPushButton('프로젝트에 적용')
        self.apply_button.clicked.connect(self.apply_project)
        selectors.addWidget(self.refresh_button)
        selectors.addWidget(self.apply_button)
        self.state = QLabel()
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        self.state.setWordWrap(True)
        self.state.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.state.setObjectName('taskBadge')
        page.addWidget(self.state)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(1)
        grid.setColumnStretch(5,2)
        page.addLayout(grid,4)
        def add(widget,r,col):
            grid.addWidget(widget,r,col)
            return widget
        def label(text,r,col):
            widget = add(QLabel(text),r,col)
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            return widget
        self.select_all = add(_AxisCheck(),0,0)
        self.select_all.setStyleSheet('padding-left:8px')
        self.select_all.setAccessibleName('관절 전체 선택')
        self.select_all.clicked.connect(lambda:self.change_selection(
            set() if len(self.selected)==len(JOINTS) else set(JOINTS)))
        self.header = label('관절',0,1)
        for col,text in ((2,'현재 각도 / RAW'),(3,'영점 RAW'),(4,'최소'),(5,'측정 범위'),(6,'최대'),
                         (7,'영점 설정'),(8,'범위 확정'),(9,'상태')):
            label(text,0,col).setObjectName('mutedLabel')
        self.checks, self.zero, self.save, self.gauges = {}, {}, {}, {}
        self.row_headers, self.values, self.states, self.urdf_labels = {}, {}, {}, {}
        for r,name in enumerate(JOINTS,1):
            grid.setRowMinimumHeight(r,52)
            grid.setRowStretch(r,1)
            header = self.row_headers[name] = QPushButton()
            header.setAccessibleName(name+' 상세 보기')
            header.setCheckable(True)
            header.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
            header.clicked.connect(lambda _,n=name:self.inspect(n))
            grid.addWidget(header,r,0,1,10)
            check = self.checks[name] = add(_AxisCheck(),r,0)
            check.setStyleSheet('padding-left:8px')
            check.setAccessibleName(name+' 보정 선택')
            check.clicked.connect(lambda _,n=name:self.change_selection(self.selected ^ {n}))
            label(name.replace('_',' ').title(),r,1).setStyleSheet('font-weight:600;')
            self.values[name] = {key:label('',r,col) for key,col in [('current',2),('zero',3),('min',4),('max',6)]}
            track = QVBoxLayout()
            track.setSpacing(0)
            self.gauges[name] = _Gauge()
            track.addWidget(self.gauges[name])
            limits = self.urdf_labels[name] = QLabel()
            limits.setAlignment(Qt.AlignmentFlag.AlignCenter)
            limits.setObjectName('mutedLabel')
            limits.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            track.addWidget(limits)
            grid.addLayout(track,r,5)
            self.zero[name] = add(QPushButton('현재 위치 0° 저장'),r,7)
            self.zero[name].clicked.connect(lambda _,n=name:self.row_action('zero',n))
            self.save[name] = add(QPushButton('범위 저장'),r,8)
            self.save[name].clicked.connect(lambda _,n=name:self.row_action('save',n))
            self.states[name] = label('',r,9)
            self.states[name].setMinimumWidth(90)
        hint = QLabel('6축 공통  ·  현재 위치 0° 저장 → 각도와 RAW 확인 → 범위 저장')
        hint.setObjectName('mutedLabel')
        grid.addWidget(hint,7,1,1,9)
        detail = QWidget()
        detail.setObjectName('settingCard')
        detail_layout = QGridLayout(detail)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        detail_layout.addWidget(self.detail,0,0,1,5)
        self.detail_values = {}
        for col,(key,title) in enumerate((('min','최소'),('current','현재'),('zero','영점'),('max','최대'))):
            text = QLabel(title)
            text.setObjectName('mutedLabel')
            detail_layout.addWidget(text,1,col,Qt.AlignmentFlag.AlignCenter)
            number = self.detail_values[key] = QLabel()
            number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            number.setMinimumWidth(88)
            number.setObjectName('sectionTitle')
            detail_layout.addWidget(number,2,col)
        self.gauge = _Gauge(True)
        detail_layout.addWidget(self.gauge,1,4,2,1)
        detail_layout.setColumnStretch(4,1)
        page.addWidget(detail,1)

        bottom = QHBoxLayout()
        self.summary = QLabel()
        self.cancel = QPushButton('취소')
        self.finish = QPushButton('보정 완료')
        self.finish.setObjectName('primaryAction')
        self.cancel.clicked.connect(self.cancel_run)
        self.finish.clicked.connect(lambda:self.row_action('finish',None))
        bottom.addWidget(self.summary,1)
        bottom.addWidget(self.cancel)
        bottom.addWidget(self.finish)
        page.addLayout(bottom)
        self.configuration.currentIndexChanged.connect(self.select_configuration)
        self.role.currentIndexChanged.connect(self.select_configuration)
        self.project.currentIndexChanged.connect(self.buttons)
        self.refresh()

    def active(self):
        return self.client.active() or self.binding_pending

    def stop_timers(self):
        self.client.timer.stop()

    def cancel_run(self):
        if self.client.active():
            self.client.cancel()
        self.buttons()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        if self.active():
            return
        from ..robot.registration import catalog_configurations, recent_device_configuration
        selected = self.configuration.currentData() or str(recent_device_configuration(self.workspace) or '')
        capture = getattr(self.window(),'sessions',{}).get('capture')
        project = self.project.currentData() or (getattr(capture,'project',None) or {}).get('project')
        with QSignalBlocker(self.configuration), QSignalBlocker(self.project):
            self.configuration.clear()
            for path,error in catalog_configurations(self.workspace):
                self.configuration.addItem(path.parent.name+(' · 설정 오류' if error else ''),str(path))
                if error:
                    self.configuration.setItemData(self.configuration.count()-1,error,Qt.ItemDataRole.ToolTipRole)
            self.configuration.setCurrentIndex(self.configuration.findData(selected) if selected else
                                               (0 if self.configuration.count()==1 else -1))
            self.project.clear()
            self.project.addItem('선택 안 함 · 나중에 적용',None)
            for path in sorted((self.workspace/'scenes').glob('*/project.yaml')):
                if path.is_file() and not path.parent.is_symlink():
                    self.project.addItem(path.parent.name,str(path.parent))
            self.project.setCurrentIndex(max(0,self.project.findData(str(project))))
        self.select_configuration()

    def show_urdf_limits(self, model):
        specs = {}
        if model and model.is_file():
            try:
                specs = joint_specs(model)
            except (OSError, ValueError, TypeError, AttributeError, SyntaxError):
                # Prepare reports invalid URDFs. Do not retain another device's limits.
                pass
        for name, label in self.urdf_labels.items():
            text = 'URDF —'
            if name in specs:
                lo, hi = (round(math.degrees(v), 2) for v in specs[name]['limits'])
                text = f'URDF  {lo:g}° ~ {hi:g}°'
            label.setText(text)

    def select_configuration(self):
        if self.active():
            return
        self.axis_version.setText('기준 보정본 없음')
        self.baseline, self.rows = {}, {}
        self.selected = set(JOINTS)
        self.state.setText('선택한 관절만 재측정합니다. 기준 보정본이 없으면 6축 모두 측정하세요.')
        path = self.configuration.currentData()
        self.valid = False
        model = None
        if path:
            try:
                from scene_contract.calibration_set import read_set
                from ..robot.sdk_calibration import baseline_row
                data = yaml.safe_load(Path(path).read_text())
                if data['inputs'].get('robot_model'):
                    model = Path(path).parent / data['inputs']['robot_model']
                key = 'leader_device_profile' if self.role.currentData()=='leader' else 'device_profile'
                record = read_set(path)
                if record:
                    self.axis_version.setText(f"기준 {record['set_id']} · {record['revision']} · " +
                        ('Sim / Real 오차 보정 승인됨' if record['effective'] else '오차 보정 미적용'))
                    role = record['roles'].get(self.role.currentData())
                    if role:
                        self.baseline = {n:baseline_row(joint) for n,joint in role['profile']['joints'].items()}
                        self.state.setText('저장된 호밍 후 RAW 기준입니다. 부분 보정은 변경할 관절만 체크하세요.')
                self.valid = key in data['inputs'] and data['execution']['device_source']=='hardware'
                if not self.valid:
                    self.state.setText('선택한 역할의 장치를 먼저 등록하세요.')
            except Exception as exc:
                self.state.setText('장치 설정을 확인하세요 · '+str(exc))
        self.show_urdf_limits(model)
        self.render()

    def inspect(self,name):
        self.detail_joint = name
        self.render()

    def render(self):
        count = len(self.selected)
        self.select_all.setCheckState(Qt.CheckState.Checked if count==6 else
                                     Qt.CheckState.PartiallyChecked if count else Qt.CheckState.Unchecked)
        self.header.setText('전체 선택' if count==6 else '일부 선택' if count else '전체 해제')
        for name in JOINTS:
            row = self.rows.get(name,self.baseline.get(name,{}))
            selected = name in self.selected
            self.checks[name].setChecked(selected)
            self.row_headers[name].setChecked(name==self.detail_joint)
            if not selected:
                state,color = '○ 기존 유지',_MUTED
            elif row.get('saved'):
                state,color = '✓ 저장됨',_GREEN
            elif not self.rows and name in self.baseline:
                state,color = '✓ 기준본',_GREEN
            elif row.get('zero_raw') is None:
                state,color = '○ 영점 대기','#ff8585'
            else:
                state,color = '● 측정 중',_BLUE
            self.states[name].setText(f'<span style="color:{color}">{state}</span>')
            for key,widget in self.values[name].items():
                if key == 'zero':
                    widget.setText(str(row.get('zero_raw','—')))
                else:
                    _pair(widget,row,key,color if key=='current' else '#e1e7f1')
            self.gauges[name].display(row,color)
            if name==self.detail_joint:
                title = name.replace('_',' ').title() + '  ·  ' + state
                title += '  ·  ' + self.urdf_labels[name].text()
                if self.rows and name in self.baseline:
                    old = self.baseline[name]
                    title += f"    기준본 RAW (호밍 후)  {old['min_raw']} ↔ {old['max_raw']}  ·  영점 {old['zero_raw']}"
                self.detail.setText(title)
                for key,widget in self.detail_values.items():
                    if key=='zero' and 'zero_raw' in row:
                        widget.setText(f"0.0°<br>RAW {row['zero_raw']}")
                    else:
                        _pair(widget,row,key,color if key=='current' else '#f2f2f4')
                self.gauge.display(row,color)
        self.buttons()

    def buttons(self):
        busy = self.active()
        for widget in (self.configuration,self.project,self.refresh_button,self.role):
            widget.setEnabled(not busy)
        self.fresh.setEnabled(not busy and self.valid and bool(self.selected))
        self.apply_button.setEnabled(not busy and bool(self.baseline and self.project.currentData()))
        self.cancel.setEnabled(self.client.active() and not self.client.cancel_requested)
        prompt = self.prompt or {}
        editing = (self.client.running and not self.client.cancel_requested and not self.pending
                   and prompt.get('step')=='measure')
        partial = bool(self.baseline and (not busy or editing and prompt.get('partial')))
        self.select_all.setEnabled(partial)
        active = prompt.get('active')
        for name in JOINTS:
            self.checks[name].setEnabled(partial)
            self.zero[name].setEnabled(editing and not prompt.get('retry') and name in self.selected and active in (None,name))
            reason = self.rows.get(name,{}).get('incomplete')
            self.save[name].setEnabled(editing and active==name and not reason)
            blocked = ('측정 시작 후 사용할 수 있습니다.' if not editing else
                       '측정할 관절을 선택하세요.' if name not in self.selected else
                       f'{active} 범위를 먼저 저장하세요.' if active and name!=active else '')
            self.zero[name].setToolTip(blocked or ('측정을 다시 확인하세요.' if prompt.get('retry') else ''))
            self.save[name].setToolTip(blocked or reason or ('영점을 먼저 저장하세요.' if not active else ''))
        remaining = [name for name in JOINTS if name in self.selected and not self.rows.get(name,{}).get('saved')]
        self.finish.setEnabled(editing and bool(self.selected) and not remaining)
        instruction = ''
        if self.client.cancel_requested:
            instruction = '취소와 정지 확인 중'
        elif busy and not editing:
            instruction = '보정 응답 또는 현장 승인 대기 중'
        elif not self.valid:
            instruction = '사용할 장치 설정과 역할을 선택하세요.'
        elif not self.selected:
            instruction = '측정할 관절을 선택하세요.'
        elif editing and remaining:
            instruction = self.save[active].toolTip() if active else f'{remaining[0]} 영점을 저장하세요.'
            instruction = instruction or f'{active} 범위를 저장하세요.'
        elif not busy and not self.baseline:
            instruction = '프로젝트 적용 전에 새 보정을 완료하세요.'
        elif not busy and not self.project.currentData():
            instruction = '기본값을 적용할 프로젝트를 선택하세요.'
        count = len(self.selected)
        self.summary.setText(f'선택 {count}개 · 저장 {count-len(remaining)}개 · 유지 {6-count}개  {instruction}')
        self.summary.setToolTip(instruction)

    def change_selection(self,names):
        dropped = [n for n in self.selected-names if 'zero_raw' in self.rows.get(n,{})]
        if dropped and QMessageBox.question(self,'선택 해제',
                ', '.join(dropped)+'의 새 영점과 누적 범위를 버리고 기준본을 유지할까요?',
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)!=QMessageBox.StandardButton.Yes:
            self.render()
            return
        if self.client.running:
            self.send_action(dict(action='select',selected=sorted(names)))
        else:
            self.selected = names
        self.render()

    def row_action(self,action,name):
        if name:
            self.inspect(name)
        self.send_action(dict(action=action,joint=name))

    def send_action(self,payload):
        if self.prompt and self.prompt['step']=='measure':
            self.send(self.prompt,json.dumps(payload))

    def send(self,prompt,value):
        if (not self.client.running or self.client.cancel_requested or self.pending or
                self.prompt is None or self.prompt['id']!=prompt['id'] or prompt['id'] in self.consumed):
            return
        try:
            self.pending = self.client.send('calibration_response',dict(prompt_id=prompt['id'],response=value))
            self.consumed.add(prompt['id'])
            self.last_response = prompt
            self.prompt = None
        except Exception as exc:
            self.error(str(exc))
        self.buttons()

    def fresh_start(self):
        try:
            if self.active() or any(p is not self and p.active() for p in
                    (*getattr(self.window(),'sessions',{}).values(),*getattr(self.window(),'workflows',{}).values())):
                raise ValueError('다른 작업을 먼저 종료하세요.')
            path = Path(self.configuration.currentData())
            data = yaml.safe_load(path.read_text())
            key = 'leader_device_profile' if self.role.currentData()=='leader' else 'device_profile'
            model = data['inputs'].get('robot_model')
            if not model:
                model = QFileDialog.getOpenFileName(self,'작업공간 URDF 선택',str(self.workspace),'URDF (*.urdf)')[0]
                if not model:
                    return
            project = self.project.currentData()
            from ..data.native import file_sha256
            self.start_request = dict(selected=sorted(self.selected),project=project,source_sha256=file_sha256(path),
                project_sha256=file_sha256(Path(project)/'project.yaml') if project else None)
            inputs = dict(configuration=str(path),device_profile=str((path.parent/data['inputs'][key]).resolve()),
                          robot_model=str((path.parent/model).resolve()))
            recipe = dict(schema_version=1,stage='sdk_calibration',inputs=inputs,
                          execution=dict(confirm_on_site=True,timeout_s=900))
            if QMessageBox.warning(self,'새 관절 보정',self.role.currentText()+' · '+', '.join(sorted(self.selected))+
                    '\n팔을 지지하고 안전 정지를 확인하세요. 선택한 관절의 토크를 해제합니다. '
                    '최종 승인 후에만 새 보정을 모터에 기록합니다.',
                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel)!=QMessageBox.StandardButton.Yes:
                return
            target = save_session_recipe(self.workspace/'calibration','fresh',recipe)
            self.show_urdf_limits(Path(inputs['robot_model']))
            self.failure = ''
            self.consumed.clear()
            self.prompt = self.pending = self.fresh_result = self.last_response = None
            self.rows = {}
            self.state.setText('새 보정 준비 중')
            self.client.connect_session(target)
            self.buttons()
        except Exception as exc:
            self.error(str(exc))

    def confirm(self,run,prompt):
        def current():
            return (self.client.running and self.client.handle['run_id']==run and self.prompt and
                    self.prompt['id']==prompt['id'] and not self.client.cancel_requested)
        if not current():
            return
        if prompt['step']=='start':
            value = json.dumps(self.start_request)
            ok = QMessageBox.question(self,'관절별 보정 · '+prompt['role'],prompt['text'],
                QMessageBox.StandardButton.Ok|QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)==QMessageBox.StandardButton.Ok
        else:
            token = 'RESTORE' if prompt['step']=='restore' else 'APPLY'
            value,ok = QInputDialog.getText(self,'모터 기록 최종 승인',prompt['text']+f'\n적용하려면 {token} 입력')
            ok = ok and value==token
        if current():
            if ok:
                self.send(prompt,value)
            else:
                self.cancel_run()

    def update_progress(self,progress):
        if 'fresh_saved' in progress:
            self.fresh_result = progress['fresh_saved']
        if 'calibration_notice' in progress:
            self.error(progress['calibration_notice'])
        prompt = progress.get('calibration_prompt')
        if not prompt or not self.client.running or prompt['id'] in self.consumed:
            return
        if prompt['role']!=self.role.currentData():
            self.cancel_run()
            self.error('로봇 역할이 달라 연결을 취소했습니다.')
            return
        self.prompt = prompt
        self.state.setText(prompt['text'] if prompt['step']=='measure' else '현장에서 안내를 확인하세요.')
        if prompt['step']=='measure':
            self.rows = prompt['rows']
            self.selected = {n for n,r in self.rows.items() if r['selected']}
            self.render()
        else:
            self.buttons()
            run = self.client.handle['run_id']
            QTimer.singleShot(0,lambda:self.confirm(run,prompt))

    def received(self,event):
        if event.get('run_id') and event['run_id']!=(self.client.handle or {}).get('run_id'):
            return
        payload = event['payload']
        if event['kind']=='command_ack' and payload['command_id']==self.pending:
            if payload['status'] in ('completed','rejected'):
                self.pending = None
                if payload['status']=='rejected':
                    self.state.setText(payload.get('reason','보정 명령 거부'))
                self.buttons()
        elif event['kind']=='error':
            self.error(payload.get('message',str(payload)))

    def error(self,message):
        if not self.failure:
            context = self.prompt or self.last_response or {}
            step = context.get('step','준비 / 연결')
            phase = {'measure':'measure · 관절 측정','start':'연결','restore':'복구',
                     'apply':'최종 승인 · 모터 기록'}.get(step,step)
            axis = context.get('active') or '6축'
            if step == 'apply' and 0 < len(self.selected) < len(JOINTS):
                axis = ', '.join(n for n in JOINTS if n in self.selected)
            folder = (self.client.handle or {}).get('run_dir')
            self.failure = (f'{self.role.currentText()} · {phase} · {axis} · {message}\n'
                            '장치 연결과 정지 상태, 측정 범위를 확인하세요.'+
                            (f'  상세 기록  {folder}' if folder else ''))
        self.state.setText(self.failure)

    def ended(self,status):
        result = self.fresh_result
        if status!='cancelled' and not (status=='completed' and result):
            self.error('보정 작업 종료 · '+status)
        self.pending = self.prompt = self.fresh_result = None
        self.last_response = None
        self.select_configuration()
        if status=='completed' and result:
            self.saved(result)
            self.state.setText('보정본 저장 완료 · ' + ('프로젝트에 별도로 적용하세요.' if result.get('active')
                               else '장치 설정 선택 실패 · '+str(result.get('activation_error'))))
        elif self.failure:
            self.state.setText(self.failure)
        else:
            self.state.setText('관절 보정을 취소했습니다.')

    def saved(self,result):
        self.refresh()
        self.configuration.setCurrentIndex(self.configuration.findData(result['configuration_path']))
        if result.get('active',True):
            self.profile_saved.emit(result)

    def apply_project(self):
        from ..data.native import file_sha256
        try:
            if self.active() or any(p.active() for p in
                    (*getattr(self.window(),'sessions',{}).values(),*getattr(self.window(),'workflows',{}).values())):
                raise ValueError('진행 중인 작업을 먼저 종료하세요.')
            path,project = Path(self.configuration.currentData()),Path(self.project.currentData())
            digest = file_sha256(path)
            if QMessageBox.question(self,'프로젝트 장치 설정 변경',
                    f'{project.name}에 {path.parent.name} 보정을 적용할까요? 기존 Scene 버전과 학습 자료는 유지됩니다.',
                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel)==QMessageBox.StandardButton.Yes:
                self.binding_pending = True
                self.buttons()
                self.binding.start('session_precision_bind',workspace=str(self.workspace),configuration=str(path),
                                   project=str(project),expected_sha256=digest)
        except Exception as exc:
            self.binding_pending = False
            self.error(str(exc))
            self.buttons()

    def bound(self,response):
        self.binding_pending = False
        self.buttons()
        try:
            if not response.get('ok'):
                raise ValueError(response['error']['message'])
            result = response['result']
            self.profile_saved.emit(dict(result,configuration_path=result['path']))
            self.state.setText('프로젝트에 새 보정 적용 완료 · '+result['project'])
        except Exception as exc:
            self.error(str(exc))
