"""Immutable Snapshot and Pair inspection, without SDK or image calculations."""
import json
import os
import sys
import yaml
from pathlib import Path
from PyQt6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QComboBox,QPlainTextEdit,QPushButton,QMessageBox
from PyQt6.QtCore import QTemporaryDir
from .view import CameraView
from .jobs import BackendJob


class ResultsDialog(QDialog):
    def __init__(self,row,parent=None,*,python=None):
        super().__init__(parent);self.setWindowTitle('Capture 상세 · 원본 보존');self.resize(1120,800);layout=QVBoxLayout(self);root=Path(row['path']).resolve()
        from real2sim_builder.files import CATALOG_ERRORS,catalog_rows
        manifest=yaml.safe_load((root/'capture_manifest.yaml').read_text()) if (root/'capture_manifest.yaml').is_file() else {}
        if not isinstance(manifest,dict):
            raise ValueError('Capture manifest를 읽을 수 없습니다.')
        if manifest.get('schema')=='real2sim.snapshot/1':
            selected=[shot for shot in catalog_rows(manifest,'snapshots') if shot.get('id')==row['id']]
            if len(selected)!=1:raise ValueError('Choose one recorded Snapshot identity')
            shot=(root/selected[0]['path']).resolve()
            if not shot.is_relative_to(root)or not shot.is_dir():raise ValueError('Selected Snapshot path is missing or outside its Dataset')
            root=shot
        from real2sim_builder.capture import catalog_snapshot_metadata
        from real2sim_builder.scene import local_path
        errors=[]
        sealed=catalog_snapshot_metadata(root,errors)['files'] if (root/'metadata.json').is_file() else None
        self.files=(sorted(path for p in sealed if p.endswith('.png') and (path:=local_path(root,p)).is_file()) if sealed is not None
                    else sorted(p for p in root.rglob('*.png') if p.is_file()))
        self.selection=QComboBox();layout.addWidget(self.selection)
        self.view=CameraView();layout.addWidget(self.view,3)
        for path in self.files:self.selection.addItem(str(path.relative_to(root)),str(path))
        self.selection.currentIndexChanged.connect(lambda _:self.view.show_image(self.selection.currentData())if self.selection.currentData()else None)
        if self.files:self.view.show_image(self.files[0])
        details=dict(row)
        if errors:details['comparison_errors']=errors
        if sealed is not None and 'pair.json' in sealed:
            try:
                details['comparison']=json.loads((root/'pair.json').read_text())
            except CATALOG_ERRORS as error:
                details['comparison_error']=str(error)
        if details.get('comparison',{}).get('comparison_images',{}).get('status')=='DEFERRED':
            button=QPushButton('비교 이미지 생성 · 원본 보존');layout.addWidget(button)
            self.comparison_temporary=QTemporaryDir()
            temporary=self.comparison_temporary
            job=BackendJob(python or os.environ.get('BACKEND_PYTHON',sys.executable),self)

            def ready(response):
                if not response.get('ok'):
                    button.setEnabled(True)
                    QMessageBox.warning(self,'비교 이미지',response.get('error',{}).get('message','비교 이미지 생성 실패'))
                    return
                folder=Path(temporary.path())
                for path in response['result']['images']:
                    self.selection.addItem('comparison/'+str(Path(path).relative_to(folder)),path)

            job.finished.connect(ready)
            self.finished.connect(lambda _:job.retire(temporary.remove))

            def comparisons():
                button.setEnabled(False)
                job.start('capture_comparisons',root=str(root),destination=temporary.path())
            button.clicked.connect(comparisons)
        text=QPlainTextEdit(json.dumps(details,ensure_ascii=False,indent=2));text.setReadOnly(True);layout.addWidget(text,1)
