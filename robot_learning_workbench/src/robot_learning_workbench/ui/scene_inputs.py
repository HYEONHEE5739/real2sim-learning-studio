"""Optional Scene materials and one free-form note buffer."""
from pathlib import Path
from PyQt6.QtCore import pyqtSignal,Qt,QTimer
from PyQt6.QtWidgets import QWidget,QVBoxLayout,QPushButton,QLabel,QListWidget,QListWidgetItem,QPlainTextEdit,QFileDialog,QComboBox


DEFAULT_NOTES = """Codex에게 Scene 제작을 요청하듯 자유롭게 적어주세요.
장면과 작업 목적, 물체 특징, 알고 있는 실측 크기와 단위,
같은 제품인 물체, 위치 관계, 원하는 형상·색·재질 등을 함께 설명하면 됩니다.
예: 두 컵은 같은 제품이고 높이는 100mm야. 빨간 블록을 왼쪽 컵에 넣고 싶어.
정해진 형식이나 별도 필수 치수 입력은 없습니다."""


class SceneInputs(QWidget):
    saveRequested=pyqtSignal(list,str)
    reconstructionRequested=pyqtSignal()
    robotRigRequested=pyqtSignal(str)
    def __init__(self,workspace,parent=None):
        super().__init__(parent);self._loaded_notes='';self._displayed_notes='';self.workspace=str(workspace);self.pending=[];box=QVBoxLayout(self);box.setContentsMargins(0,0,0,0)
        self._loaded_rig=''
        self._inputs=[]
        self.exclusion=None
        self.saving=False
        self.save_error=''
        self.memo_timer=QTimer(self)
        self.memo_timer.setSingleShot(True)
        self.memo_timer.setInterval(650)
        self.memo_timer.timeout.connect(self.request_save)
        box.addWidget(QLabel('Scene 입력'))
        box.addWidget(QLabel('Robot Model'))
        self.robot_variant=QComboBox();self.robot_variant.addItem('기존 로봇 / Rig 미선택','');box.addWidget(self.robot_variant)
        self.robot_variant.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.robot_variant.currentIndexChanged.connect(lambda _:self.robotRigRequested.emit(self.robot_variant.currentData()or''))
        self.robot_variant.currentTextChanged.connect(self.robot_variant.setToolTip)
        self.scene_add=QPushButton('＋ Scene 이미지 추가');box.addWidget(self.scene_add);self.scene_add.clicked.connect(lambda:self.choose('scene_photo'))
        self.model_add=QPushButton('＋ Model 이미지 추가');box.addWidget(self.model_add);self.model_add.clicked.connect(lambda:self.choose('model_reference'))
        self.add=QPushButton('기타 자료 추가');box.addWidget(self.add);self.add.clicked.connect(lambda:self.choose('attachment'))
        self.files=QListWidget();self.files.setTextElideMode(Qt.TextElideMode.ElideMiddle);self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);self.files.setMaximumHeight(170);box.addWidget(self.files)
        self.remove=QPushButton('선택 자료 제외');box.addWidget(self.remove)
        self.remove.setToolTip('선택 자료를 Scene 입력에서 제외합니다. 저장된 파일은 보관합니다.')
        self.remove.clicked.connect(self.exclude_selected)
        self.files.currentItemChanged.connect(self.update_remove)
        box.addWidget(QLabel('Scene 메모'));self.notes=QPlainTextEdit();self.notes.setPlaceholderText(DEFAULT_NOTES);self.notes.setMinimumHeight(140);box.addWidget(self.notes,1)
        self.save=QLabel()
        self.save.setObjectName('mutedLabel');self.save.setWordWrap(True);box.addWidget(self.save)
        self.notes.textChanged.connect(self.memo_changed)
        self.retry=QPushButton('저장 다시 시도');box.addWidget(self.retry)
        self.retry.clicked.connect(self.request_save)
        self.reconstruct=QPushButton('Scene 만들기');box.addWidget(self.reconstruct);self.reconstruct.setEnabled(False)
        self.reconstruct.setObjectName('primaryAction')
        self.reconstruct.clicked.connect(self.reconstructionRequested);self.project_path=None;self.backend_python=None
        self.library=QPushButton('Object Library · 3D 보기');box.addWidget(self.library);self.library.setEnabled(False);self.library.clicked.connect(self.open_library)
        self.update_save_status()

    def open_library(self):
        if self.project_path and self.backend_python:
            from .object_library import ObjectLibraryDialog
            self.open_project_dialog(ObjectLibraryDialog)

    def note_text(self):
        text=self.notes.toPlainText()
        # Qt normalizes display line endings; an untouched prompt retains bytes.
        return self._loaded_notes if text==self._displayed_notes else text

    def has_unsaved_materials(self):
        return bool(self.pending or self.exclusion) or self.note_text()!=self._loaded_notes or self.rig_path()!=self._loaded_rig

    def rig_path(self):
        return self.robot_variant.currentData() or ''

    def changes(self):
        notes=self.note_text()
        changes={'files':list(self.pending),'notes':notes if notes!=self._loaded_notes else None}
        if self.rig_path()!=self._loaded_rig:
            changes['rig_path']=self.rig_path() or None
        if self.exclusion:
            changes['exclude']=self.exclusion
        return changes

    def request_save(self):
        self.saveRequested.emit(list(self.pending),self.note_text())

    def memo_changed(self):
        if self.project_path:
            self.memo_timer.start()
        self.update_save_status()

    def update_save_status(self):
        if not self.project_path:
            self.save.setText('Project를 선택하세요')
        elif self.saving:
            self.save.setText('저장 중…')
        elif self.save_error:
            self.save.setText('자동 저장 실패')
        elif self.has_unsaved_materials():
            self.save.setText('저장 대기 중…')
        else:
            self.save.setText('자동 저장됨')
        self.save.setToolTip(self.save_error)
        self.retry.setVisible(bool(self.save_error) and not self.saving)

    def set_saving(self,saving):
        self.saving=saving
        for widget in (self.scene_add,self.model_add,self.add,self.robot_variant):
            widget.setEnabled(not saving)
        self.update_save_status()
        self.update_remove()

    def update_remove(self):
        item=self.files.currentItem()
        row=item.data(Qt.ItemDataRole.UserRole) if item else None
        self.remove.setEnabled(not self.saving and bool(row and (row.get('removable') or row.get('pending'))))

    def exclude_selected(self):
        if not self.remove.isEnabled():
            return
        row=self.files.currentItem().data(Qt.ItemDataRole.UserRole)
        if row.get('pending'):
            self.pending.remove({'path':row['path'],'role':row['role']})
            self.render_files()
            if not self.has_unsaved_materials():
                self.save_error=''
            self.update_save_status()
        else:
            self.exclusion={'kind':row['kind'],'path':row['path']}
            self.request_save()

    def apply_saved(self,data,changes):
        self.pending=[row for row in self.pending if row not in changes['files']]
        if self.exclusion==changes.get('exclude'):
            self.exclusion=None
        self.save_error=''
        if changes['notes'] is not None:
            self._loaded_notes=data['notes']
            self._displayed_notes=changes['notes']
        if 'rig_path' in changes:
            self._loaded_rig=changes['rig_path'] or ''
        if 'inputs' in data:
            self._inputs=data['inputs']
            self.render_files()

    def open_reconstruction(self):
        if not self.project_path or not self.backend_python:return
        from .builder_facade import reconstruction_dialog
        self.open_project_dialog(reconstruction_dialog)

    def open_project_dialog(self, factory):
        try:
            if not (Path(self.project_path) / 'project.yaml').is_file():
                self.load({})
                self.save.setText('선택한 Scene 프로젝트가 삭제되었습니다.')
                return
            dialog = factory(self.project_path, self.backend_python, self)
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
        except Exception as error:
            self.save.setText(str(error))

    def choose(self,role='scene_photo'):
        if not self.project_path or self.saving:return
        project_path=self.project_path
        image_filter='Images (*.png *.jpg *.jpeg *.webp *.tif *.tiff)'if role!='attachment'else'Builder inputs (*.urdf *.stl *.obj *.usd *.usda *.usdc *.mp4 *.mov *.avi *.json *.yaml *.csv *.txt *.pdf);;All files (*)'
        files,_=QFileDialog.getOpenFileNames(self,'Scene 자료 선택',self.workspace,image_filter)
        if project_path!=self.project_path:return
        for file in files:
            row={'path':file,'role':role}
            if row not in self.pending:self.pending.append(row)
        if files:
            self.render_files()
            self.request_save()
    def load(self,data):
        self.robot_variant.blockSignals(True);self.robot_variant.clear();self.robot_variant.addItem('기존 로봇 / Rig 미선택','')
        selected=None;binding=data.get('robot_rig')
        if binding and data.get('project'):
            try:
                selected=(Path(data['project'])/binding['path']).resolve()
            except (OSError,RuntimeError,ValueError,KeyError,TypeError):
                self.robot_variant.setItemText(0,'등록된 Robot Rig 확인 필요')
        for row in data.get('robot_variants',[]):
            if row.get('rig'):
                self.robot_variant.addItem(row.get('label',row['name']),row['rig'])
                detail=' · '.join(str(row[key])for key in('version','mount_status','calibration_status')if row.get(key))
                self.robot_variant.setItemData(self.robot_variant.count()-1,detail,Qt.ItemDataRole.ToolTipRole)
        if selected:
            index=self.robot_variant.findData(str(selected))
            if index<0:self.robot_variant.addItem('등록된 Robot Rig 확인 필요',str(selected));index=self.robot_variant.count()-1
            self.robot_variant.setCurrentIndex(index)
        self.robot_variant.blockSignals(False)
        self.robot_variant.setToolTip(self.robot_variant.currentText())
        self.project_path=data.get('project');self.reconstruct.setEnabled(bool(self.project_path and self.backend_python))
        self.library.setEnabled(bool(self.project_path and self.backend_python))
        self.memo_timer.stop()
        self._loaded_rig=self.rig_path()
        self.pending=[];self.exclusion=None;self.save_error=''
        self._inputs=data.get('inputs',[])
        self._loaded_notes=data.get('notes','')
        self.notes.blockSignals(True)
        self.notes.setPlainText(self._loaded_notes);self._displayed_notes=self.notes.toPlainText()
        self.notes.blockSignals(False)
        self.update_save_status()
        self.render_files()

    def render_files(self):
        self.files.clear()
        for role,title in [('scene_photo','Scene Photos'),('model_reference','Model References'),(None,'기타 자료')]:
            rows=[r for r in self._inputs if (r.get('role')if r.get('role')in('scene_photo','model_reference')else None)==role]
            if rows:self.files.addItem(title)
            for row in rows:
                item=QListWidgetItem(row.get('status','등록')+' · '+(row.get('name')or Path(row['path']).name))
                item.setData(Qt.ItemDataRole.UserRole,row);self.files.addItem(item)
        for row in self.pending:
            item=QListWidgetItem('저장 대기 · '+Path(row['path']).name)
            item.setData(Qt.ItemDataRole.UserRole,{**row,'pending':True});self.files.addItem(item)
        self.update_remove()
