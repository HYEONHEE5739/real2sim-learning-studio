"""Workspace Library UI; all USD/disk mutations use the existing backend job."""
from PyQt6.QtCore import Qt,QProcess,QTimer
from PyQt6.QtGui import QIcon,QPixmap
from PyQt6.QtWidgets import QDialog,QDialogButtonBox,QFormLayout,QVBoxLayout,QHBoxLayout,QLineEdit,QListWidget,QListWidgetItem,QLabel,QComboBox,QPushButton,QFileDialog,QInputDialog,QSlider,QSpinBox,QGridLayout,QWidget,QScrollArea,QSizePolicy,QMessageBox
from .jobs import BackendJob
from .asset_viewport import AssetViewport


class ObjectLibraryDialog(QDialog):
    def __init__(self,project,python,parent=None):
        super().__init__(parent);self.project=str(project);self.assets=[];self.selected=None;self.operation=None;self.closed=False;self.pending=None
        self.requested_manifest = self.rendered_manifest = None
        self.setWindowTitle('Object Library · Workspace 공유 자산');self.resize(1050,820)
        layout=QVBoxLayout(self);layout.setContentsMargins(4,4,4,4);self.search=QLineEdit();self.search.setPlaceholderText('Asset ID / 이름 검색');layout.addWidget(self.search)
        body=QHBoxLayout();body.setSpacing(4);layout.addLayout(body,1);self.items=QListWidget();self.items.setFixedWidth(220);body.addWidget(self.items)
        right=QVBoxLayout();body.addLayout(right,3);self.version=QComboBox();right.addWidget(self.version);self.view=AssetViewport();self.view.setMinimumHeight(240);right.addWidget(self.view,1)
        sliders=QHBoxLayout();right.addLayout(sliders)
        for attribute,title,initial in [('opacity','Visual',100),('visible_opacity','Collision Front',0),('hidden_opacity','Collision Hidden',0)]:
            column=QVBoxLayout();sliders.addLayout(column,1);label=QLabel(f'{title} {initial}%');label.setWordWrap(True);column.addWidget(label)
            slider=QSlider(Qt.Orientation.Horizontal);slider.setRange(0,100);slider.setValue(initial);column.addWidget(slider)
            setattr(self,attribute,slider);setattr(self,attribute+'_label',label)
        self.opacity.setToolTip('Visual의 색상만 숨기거나 투명하게 합니다. Collision의 앞/뒤 판정을 위한 Depth는 유지합니다.')
        info=QHBoxLayout();right.addLayout(info);self.details=QLabel('Object를 선택하세요.');self.details.setWordWrap(True);self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);info.addWidget(self.details,1)
        self.reset=QPushButton('Reset View');info.addWidget(self.reset);self.reset.clicked.connect(self.view.reset_view)
        self.advanced=QPushButton('▸ Advanced / Debug');self.advanced.setCheckable(True);right.addWidget(self.advanced)
        self.advanced_panel=QScrollArea();self.advanced_panel.setWidgetResizable(True);self.advanced_panel.setMinimumHeight(96);self.advanced_panel.setMaximumHeight(180)
        content=QWidget();self.advanced_panel.setWidget(content);wire=QGridLayout(content);right.addWidget(self.advanced_panel);self.advanced_panel.hide()
        wire.addWidget(QLabel('Edge Mode'),0,0);self.edge_mode=QComboBox();self.edge_mode.addItem('Feature Edges','feature');self.edge_mode.addItem('All Edges','all');wire.addWidget(self.edge_mode,0,1)
        wire.addWidget(QLabel('Feature Angle'),0,2);self.feature_angle=QSpinBox();self.feature_angle.setRange(0,180);self.feature_angle.setValue(25);self.feature_angle.setSuffix('°');wire.addWidget(self.feature_angle,0,3)
        wire.addWidget(QLabel('Collision Mode'),1,0);self.collision_mode=QComboBox()
        self.collision_mode.addItem('Visible Only','visible');self.collision_mode.addItem('X-Ray','xray');self.collision_mode.setCurrentIndex(1);wire.addWidget(self.collision_mode,1,1)
        self.collision_only=QPushButton('Collision Only');self.collision_only.setCheckable(True);wire.addWidget(self.collision_only,1,2,1,2)
        self.collision_only.setToolTip('불투명 Collision 면과 Edge를 진단합니다. 해제하면 기존 슬라이더 값으로 돌아갑니다.')
        self.edge_mode.setToolTip('Feature Edges: 주요 모서리와 현재 시점의 외곽선. All Edges: 전체 삼각형 진단.')
        self.legend=QLabel('청록 실선: 보이는 Collision · 주황 점선: 가려진 Collision (X-Ray)');self.legend.setWordWrap(True);wire.addWidget(self.legend,2,0,1,4)
        self.advanced_details=QLabel();self.advanced_details.setWordWrap(True);self.advanced_details.setTextFormat(Qt.TextFormat.PlainText)
        self.advanced_details.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.advanced_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse);wire.addWidget(self.advanced_details,3,0,1,4)
        self.action_help = QLabel('새로 생성 시 공용 Library 자산이 Codex에 자동 전달되므로, 특정 모델을 강제로 지정할 때만 아래 Candidate 버튼을 사용하세요.')
        self.action_help.setWordWrap(True)
        help_row = QHBoxLayout()
        layout.addLayout(help_row)
        help_row.addWidget(self.action_help, 1)
        self.action_guide = QPushButton('버튼 설명')
        self.action_guide.setToolTip('아래 입력칸과 버튼의 사용법을 한 곳에서 봅니다.')
        self.action_guide.clicked.connect(self.show_action_guide)
        help_row.addWidget(self.action_guide)
        row=QHBoxLayout();layout.addLayout(row);self.candidate=QComboBox();self.candidate.setEditable(True);row.addWidget(QLabel('현재 Scene Candidate'));row.addWidget(self.candidate)
        self.candidate.lineEdit().setPlaceholderText('대상 작업 후보 이름')
        self.object_id=QLineEdit();self.object_id.setPlaceholderText('새 인스턴스 / 기존 Object ID (예: cup_1)');row.addWidget(self.object_id)
        self.add=QPushButton('Candidate에 추가');row.addWidget(self.add);self.assign=QPushButton('기존 Object 버전 지정');row.addWidget(self.assign)
        actions=QHBoxLayout();layout.addLayout(actions);self.register=QPushButton('새 USDA 등록');self.publish=QPushButton('Library에 게시');self.refresh=QPushButton('새로고침')
        self.archive = QPushButton('공용 자산 영구 삭제')
        for b in(self.register,self.publish,self.refresh,self.archive):actions.addWidget(b)
        self.search.setToolTip('공용 자산과 현재 프로젝트의 로컬 자산을 이름으로 검색합니다.')
        self.version.setToolTip('미리보기와 Candidate 연결에 사용할 버전을 선택합니다.')
        self.candidate.setToolTip('선택한 모델을 연결할 Scene 작업 후보(Candidate)의 이름입니다.')
        self.candidate.lineEdit().setToolTip(self.candidate.toolTip())
        self.object_id.setToolTip('Scene에서 부를 새 물체 이름 또는 이미 배치된 Object ID를 입력합니다. 예: cup_1, red_block_1')
        self.add.setToolTip('입력한 이름으로 새 물체를 Draft에 추가합니다. 배치하기 전에 선택한 모델과 버전을 고정할 때 사용합니다.')
        self.assign.setToolTip('이미 배치된 물체의 위치와 회전을 유지하면서 선택한 3D 모델 버전을 연결합니다.')
        self.register.setToolTip('PC의 .usda 파일을 공용 Library에 등록합니다. 이미 있는 Asset ID를 입력하면 수정본을 다음 버전으로 등록합니다.')
        self.publish.setToolTip('현재 프로젝트의 로컬 자산을 공용 Library에 복사해 다른 Scene에서도 재사용할 수 있게 합니다.')
        self.refresh.setToolTip('공용 Library와 현재 프로젝트의 로컬 자산 목록을 다시 불러옵니다.')
        self.archive.setToolTip('선택한 공용 Asset ID의 모든 버전을 영구 삭제합니다. 원본 모델 파일을 직접 쓰는 작업본이 있으면 차단합니다.')
        self.status=QLabel();self.status.setWordWrap(True);layout.addWidget(self.status)
        self.job=BackendJob(python,self);self.job.finished.connect(self.received);self.job.log.connect(self.status.setText)
        self.job.process.stateChanged.connect(self.update_library_actions)
        self.search.textChanged.connect(self.populate);self.items.currentItemChanged.connect(self.choose);self.version.currentIndexChanged.connect(self.preview)
        self.collision_mode.currentIndexChanged.connect(self.display_changed);self.opacity.valueChanged.connect(self.display_changed)
        self.edge_mode.currentIndexChanged.connect(self.display_changed);self.feature_angle.valueChanged.connect(self.display_changed)
        self.visible_opacity.valueChanged.connect(self.display_changed);self.hidden_opacity.valueChanged.connect(self.display_changed)
        self.collision_only.toggled.connect(self.display_changed);self.advanced.toggled.connect(self.toggle_advanced)
        self.view.error.connect(self.status.setText);self.view.rendered.connect(self.thumbnail)
        self.add.clicked.connect(lambda:self.edit('instantiate'));self.assign.clicked.connect(lambda:self.edit('assign'));self.register.clicked.connect(self.register_usda);self.publish.clicked.connect(lambda:self.call('publish',manifest=self.manifest()));self.refresh.clicked.connect(lambda:self.call('list'))
        self.archive.clicked.connect(self.confirm_archive)
        self.update_library_actions()
        self.display_changed();self.call('list')
    def show_action_guide(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Object Library · 버튼 설명')
        dialog.resize(640, 340)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        layout.addLayout(form)
        controls = [
            ('현재 Scene Candidate', self.candidate),
            ('새 인스턴스 / 기존 Object ID', self.object_id),
            *((button.text(), button) for button in (
                self.add, self.assign, self.register, self.publish, self.refresh, self.archive
            )),
        ]
        for name, control in controls:
            description = QLabel(control.toolTip())
            description.setWordWrap(True)
            form.addRow(name, description)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()
        dialog.deleteLater()
    def call(self,action,**args):
        if self.closed:return
        if self.job.process.state()!=QProcess.ProcessState.NotRunning:
            if action in('preview','list'):self.pending=(action,args)
            return
        self.operation=action
        self.requested_manifest=args.get('manifest') if action=='preview' else None
        self.status.setText('처리 중…')
        try:
            self.job.start('object_library',project=self.project,action=action,**args)
        except (OSError, RuntimeError, ValueError) as error:
            self.status.setText(str(error))
    def manifest(self):return self.version.currentData()
    def populate(self):
        self.items.clear();query=self.search.text().casefold()
        keys = {(row['asset_id'], row['scope']) for row in self.assets if query in row['asset_id'].casefold()}
        for name, scope in sorted(keys, key=lambda key: (key[0], key[1] != 'shared')):
            item = QListWidgetItem(f"[{'공용' if scope == 'shared' else '로컬'}] {name}")
            item.setData(Qt.ItemDataRole.UserRole, (name, scope))
            self.items.addItem(item)
    def choose(self,item,old=None):
        self.version.blockSignals(True);self.version.clear()
        if item:
            name, scope = item.data(Qt.ItemDataRole.UserRole)
            for r in self.assets:
                if (r['asset_id'], r['scope']) == (name, scope):
                    self.version.addItem(r['version']+(' · 손상'if r.get('error')else''),r['manifest'])
        self.version.blockSignals(False);self.preview()
    def preview(self):
        self.update_library_actions()
        self.rendered_manifest=None
        self.view.load(None);self.details.setText('선택한 버전 검증/로딩 중…');self.advanced_details.clear();self.advanced_details.setToolTip('')
        if self.manifest():self.call('preview',manifest=self.manifest())
        else:self.details.setText('Object를 선택하세요.')
    def update_library_actions(self, *_):
        selected = self.items.currentItem()
        scope = selected.data(Qt.ItemDataRole.UserRole)[1] if selected else None
        ready = bool(self.manifest()) and self.job.process.state() == QProcess.ProcessState.NotRunning
        self.publish.setEnabled(ready and scope == 'local')
        self.archive.setEnabled(ready and scope == 'shared')
    def confirm_archive(self):
        if not self.archive.isEnabled():
            return
        name, _ = self.items.currentItem().data(Qt.ItemDataRole.UserRole)
        manifest = self.manifest()
        answer = QMessageBox.question(
            self, '공용 자산 영구 삭제',
            f'{name}의 공용 버전 전체를 영구 삭제할까요? 이 작업은 복구할 수 없습니다.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.call('delete', manifest=manifest)
    def received(self,response):
        if self.closed:return
        if (result:=getattr(self,'close_result',None)) is not None:
            self.done(result)
            return
        if self.pending:
            action,args=self.pending;self.pending=None;QTimer.singleShot(0,lambda:self.call(action,**args))
            if self.operation=='preview':return
        if not response.get('ok'):self.status.setText(str(response.get('error',{}).get('message','작업 실패')));return
        data=response['result']
        if self.operation=='list':
            self.assets=data['assets'];self.candidate.clear();self.candidate.addItems(data['candidates']or['library_draft']);self.populate();self.status.setText('버전은 불변입니다. 선택한 Candidate에만 추가/지정됩니다.')
        elif self.operation=='preview':
            if self.requested_manifest!=self.manifest():
                return
            self.rendered_manifest=self.requested_manifest
            self.view.load(data)
            size=' × '.join('?'if v is None else f'{v*1000:g}'for v in data['dimensions']['value'])+' mm'
            validation={'AUTHORED_UNVALIDATED':'미검증','UNRESOLVED':'형상 미확정'}.get(data['collision_status'],'미확인')
            self.details.setText(f'크기: {size} · 충돌 검증: {validation}');self.status.clear()
            visual=[m for m in data['meshes']if m['kind']=='visual'];textures=sum(bool(m.get('texture_png'))for m in visual)
            self.advanced_details.setText(f"Object ID: {data['asset_id']} · Version: {data['version']}\nDimensions: {size} · Provenance: {data['dimensions']['provenance']}\nMaterial / Texture: Visual {len(visual)}개 · Texture {textures}개\nCollision: {data['collision_status']} · 물리 검증: "+('검증됨'if data.get('physical_verified')is True else'미검증'))
            self.advanced_details.setToolTip('\n'.join([data['material_scope'],*data['dimensions'].get('evidence',[])]))
        else:self.status.setText('완료 · '+str(data.get('status',data.get('version',''))));self.call('list')
    def display_changed(self):
        diagnostic=self.collision_only.isChecked();xray=self.collision_mode.currentData()=='xray'
        self.opacity.setEnabled(not diagnostic);self.visible_opacity.setEnabled(not diagnostic);self.hidden_opacity.setEnabled(xray and not diagnostic)
        self.feature_angle.setEnabled(self.edge_mode.currentData()=='feature')
        self.opacity_label.setText('Visual '+str(self.opacity.value())+'%')
        self.visible_opacity_label.setText('Collision Front '+str(self.visible_opacity.value())+'%')
        self.hidden_opacity_label.setText('Collision Hidden '+str(self.hidden_opacity.value())+'%')
        self.view.state.update(show_visual=not diagnostic,show_collision=diagnostic or self.visible_opacity.value()>0 or(xray and self.hidden_opacity.value()>0),
            collision_mode=self.collision_mode.currentData(),visual_opacity=self.opacity.value()/100.,
            edge_mode=self.edge_mode.currentData(),feature_angle=self.feature_angle.value(),
            visible_opacity=1. if diagnostic else self.visible_opacity.value()/100.,
            hidden_opacity=max(.2,self.hidden_opacity.value()/100.)if diagnostic else self.hidden_opacity.value()/100.)
        self.view.request_render()
    def show_collision_only(self):
        self.collision_only.setChecked(True)
    def toggle_advanced(self,checked):
        self.advanced_panel.setVisible(checked);self.advanced.setText(('▾ 'if checked else'▸ ')+'Advanced / Debug')
    def thumbnail(self,image):
        if self.closed or not self.manifest() or self.manifest()!=self.rendered_manifest:
            return
        item=self.items.currentItem()
        if item:item.setIcon(QIcon(QPixmap.fromImage(image.scaled(96,96,Qt.AspectRatioMode.KeepAspectRatio))))
    def edit(self,action):
        if self.manifest()and self.object_id.text().strip():self.call(action,manifest=self.manifest(),candidate=self.candidate.currentText(),object_id=self.object_id.text().strip())
    def register_usda(self):
        file,_=QFileDialog.getOpenFileName(self,'새 Object USDA 등록','','USD ASCII (*.usda)')
        if not file:return
        name,ok=QInputDialog.getText(self,'Object Identity','Asset ID (명시적 새 자산/새 버전)')
        if ok and name.strip():self.call('register',path=file,asset_id=name.strip())
    def done(self,result):
        if self.closed:return
        process=self.job.process
        active=process.state()!=QProcess.ProcessState.NotRunning
        if active and self.operation not in ('preview','list'):
            self.close_result=result
            self.pending=None
            self.status.setText('자산 저장이 끝나면 창을 닫습니다.')
            return
        self.closed=True
        self.pending=None
        self.view.close()
        self.job.stop()
        if active and not process.waitForFinished(500):
            process.kill()
            process.waitForFinished(500)
        super().done(result)
