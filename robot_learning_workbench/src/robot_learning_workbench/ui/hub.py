"""Explicit Hub actions read the same YAML buffer as the pipeline worker."""
from pathlib import Path

from PyQt6.QtWidgets import QWidget,QHBoxLayout,QPushButton,QMessageBox,QFileDialog
from PyQt6.QtCore import QProcess
from .jobs import BackendJob


class HubActions(QWidget):
    def __init__(self,page):
        super().__init__(page);self.page=page;self.version=None;self.operation=None
        row=QHBoxLayout(self);row.setContentsMargins(0,0,0,0)
        self.resolve_button=QPushButton('Revision 조회');self.create_button=QPushButton('새 Repo 생성')
        row.addWidget(self.resolve_button);row.addWidget(self.create_button)
        self.resolve_button.clicked.connect(self.resolve);self.create_button.clicked.connect(self.create)
        if page.stage == 'hub_upload':
            self.extras = QPushButton('모델 추가 파일')
            self.extras.clicked.connect(self.select_model_files)
            row.addWidget(self.extras)
        self.job=BackendJob(page.backend_python,self);self.job.finished.connect(self.received)

    def select_model_files(self):
        try:
            data, version = self.page.editor.data(), self.page.settings.version
            folder = data.get('inputs', {}).get('artifact')
            model = data.get('execution', {}).get('repo_type') == 'model'
        except Exception as error:
            self.page.show_error(str(error))
            return
        if not isinstance(folder, str) or not folder.strip() or not model:
            self.page.show_error('모델 업로드와 해당 폴더를 먼저 선택하세요.')
            return
        root = (self.page.settings.base() / folder).resolve()
        if not root.is_dir():
            self.page.show_error('모델 폴더가 없습니다.')
            return
        paths = QFileDialog.getOpenFileNames(self, '추가로 전송할 모델 파일', str(root))[0]
        if not paths or self.page.settings.version != version:
            return
        try:
            names = sorted(Path(path).relative_to(root).as_posix() for path in paths)
        except ValueError:
            self.page.show_error('선택한 모델 폴더 안의 파일만 추가할 수 있습니다.')
            return
        self.page.settings.update(lambda doc: doc['execution'].update(extra_files=names))

    def arguments(self):
        data=self.page.editor.data();repo=data.get('inputs',{}).get('repo_id','')
        if not repo:raise ValueError('YAML의 inputs.repo_id를 입력하세요.')
        return data,repo,data.get('execution',{}).get('repo_type','dataset')

    def resolve(self):
        try:
            if self.job.process.state()!=QProcess.ProcessState.NotRunning:return
            data,repo,kind=self.arguments();self.version=self.page.settings.version;self.operation='resolve'
            self.job.start('hub_resolve',repo_id=repo,repo_type=kind,revision=data['inputs'].get('revision')or'main')
        except Exception as error:self.page.show_error(str(error))

    def create(self):
        try:
            if self.job.process.state()!=QProcess.ProcessState.NotRunning:return
            data,repo,kind=self.arguments();private=data.get('execution',{}).get('private',True)
            if QMessageBox.question(self,'Hub 저장소 생성',f'{kind}: {repo}\nPrivate={private}\n새 원격 저장소를 생성할까요?',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
            self.operation='create';self.version=self.page.settings.version;self.job.start('hub_create',repo_id=repo,repo_type=kind,private=private,confirm=True)
        except Exception as error:self.page.show_error(str(error))

    def received(self,response):
        if not response.get('ok'):self.page.show_error(response.get('error',{}).get('message','Hub 작업 실패'));return
        result=response['result']
        if self.operation=='create':self.page.show_error('Repo 생성 완료 · '+result['url']);return
        if self.version!=self.page.settings.version:self.page.show_error('조회 중 Script가 변경되어 결과를 적용하지 않았습니다.');return
        if result['commit'] is None:
            if self.page.stage != 'hub_upload':
                self.page.show_error('빈 저장소입니다. 다운로드할 버전이 없습니다.')
                return
            if QMessageBox.question(self,'첫 업로드', f"{result['repo_id']} 저장소가 비어 있습니다. 부모 커밋 없이 첫 업로드를 준비할까요?",
                                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        def edit(data):
            if self.page.stage == 'hub_upload':
                data['inputs']['revision'] = result['revision']
                data['execution'].update(parent_commit=result['commit'], initial_upload=result['commit'] is None, private=result['private'])
            else:
                data['inputs']['revision'] = result['commit']
        self.page.settings.update(edit);self.page.show_error(('Commit '+result['commit'] if result['commit'] else '최초 업로드')+' · 저장 및 적용 후 실행하세요.')
