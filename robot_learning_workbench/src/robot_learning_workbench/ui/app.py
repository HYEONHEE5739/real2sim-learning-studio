"""Workbench execution pages; Scene authoring belongs to the Builder package."""
import argparse,sys,time
from pathlib import Path
from PyQt6.QtCore import QTimer,Qt
from PyQt6.QtWidgets import QApplication,QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QListWidget,QStackedWidget,QPushButton,QLabel,QTabWidget,QComboBox,QDialog
from .jobs import BackendJob
from .workflow import WorkflowPage
from .source_page import SourcePage
from .curation import CurationPage
from .view import LiveSessionTabs
from ..recipe import STAGE_SPECS


class Window(QMainWindow):
    close_timeout_s = 15

    def __init__(self,backend_python,modules,workspace):
        super().__init__()
        from scene_contract.naming import check_storage_available
        check_storage_available(workspace)
        from .theme import apply_style
        apply_style(self);self.setWindowTitle('Real2Sim Learning Studio');self.resize(1320,900);self.workspace=Path(workspace).resolve()
        self.closing=False
        self.close_timer=QTimer(self)
        self.close_timer.setSingleShot(True)
        self.close_timer.timeout.connect(self.close)
        central=QWidget();self.setCentralWidget(central);layout=QVBoxLayout(central);layout.setContentsMargins(8,4,8,4);layout.setSpacing(4)
        self.safety=QLabel();self.safety.setObjectName('safetyBanner');self.safety.setWordWrap(True);layout.addWidget(self.safety)
        self.tabs=LiveSessionTabs();self.tabs.setObjectName('studioTabs');layout.addWidget(self.tabs,1)
        self.curation=CurationPage(backend_python,self.workspace,self,task_modules=modules)
        self.curation.train_requested.connect(self.use_training_dataset)
        self.curation.datagen_requested.connect(self.open_target_recipe)
        self.curation.label_saved.connect(self.refresh_label)
        self.workflows={stage:WorkflowPage(stage,backend_python,modules,self)for stage in ('annotation','datagen','train','simulation_evaluation','offline_validation','hub_download','hub_upload','real_evaluation')}
        self.source=SourcePage(backend_python,modules,self.workspace,self);self.workflows['source']=self.source
        for stage in ('datagen', 'simulation_evaluation', 'real_evaluation'):
            page = self.workflows[stage]
            page.followup.clicked.connect(lambda _, current=page: self.open_followup(current))
        from .session_page import CapturePage
        from .real_sim_page import RealSimPage
        from .precision_page import PrecisionPage
        self.sessions={'capture':CapturePage(backend_python,modules,self.workspace,self),'real_sim':RealSimPage(backend_python,modules,self.workspace,self),'precision':PrecisionPage(backend_python,modules,self.workspace,self)}
        self.sessions['precision'].profile_saved.connect(self.precision_saved)
        self.pipeline=QWidget();outer=QVBoxLayout(self.pipeline);outer.setContentsMargins(4,4,4,4);outer.setSpacing(6)
        header=QWidget();header.setObjectName('dashboardHeader');header_layout=QHBoxLayout(header);title_box=QVBoxLayout();brand=QLabel('SO-101  /  WORKSPACE');brand.setObjectName('eyebrow');title_box.addWidget(brand)
        self.dashboard_title=QLabel('Source Demo');self.dashboard_title.setObjectName('dashboardTitle');title_box.addWidget(self.dashboard_title);header_layout.addLayout(title_box,1)
        self.engine_stack=QStackedWidget();self.engine_stack.setMaximumWidth(180);self.engine_stack.setMaximumHeight(50);header_layout.addWidget(self.engine_stack)
        self.settings_toggle=QPushButton('실행 설정');self.settings_toggle.setCheckable(True);self.settings_toggle.setChecked(True);self.settings_toggle.toggled.connect(self.toggle_settings);header_layout.addWidget(self.settings_toggle);outer.addWidget(header)
        body=QHBoxLayout();body.setSpacing(4);outer.addLayout(body,1)
        self.navigation_panel=QWidget();self.navigation_panel.setObjectName('navigationPanel');self.navigation_panel.setFixedWidth(220);nav=QVBoxLayout(self.navigation_panel);label=QLabel('WORKFLOW');label.setObjectName('eyebrow');nav.addWidget(label)
        self.section=QComboBox();self.section.addItems(['Sim 작업 파이프라인','Real']);nav.addWidget(self.section)
        self.navigation=QListWidget();self.navigation.setObjectName('stageNavigation');nav.addWidget(self.navigation,1)
        self.curation_shortcut=QPushButton('Data Curation');self.curation_shortcut.clicked.connect(lambda:self.navigation.setCurrentRow(self.page_rows['Data Curation']));nav.addWidget(self.curation_shortcut)
        self.comparison_dialog = None
        self.compare_shortcut = QPushButton('실험 비교')
        self.compare_shortcut.clicked.connect(lambda: self.open_comparison(backend_python))
        nav.addWidget(self.compare_shortcut)
        hint=QLabel('단계를 선택하고\n입력을 확인한 뒤 실행하세요.');hint.setObjectName('mutedLabel');hint.setWordWrap(True);nav.addWidget(hint);body.addWidget(self.navigation_panel)
        self.stack=QStackedWidget();body.addWidget(self.stack,1)
        self.pages=[('Source Demo',self.source),('Annotation',self.workflows['annotation']),('Mimic / Datagen',self.workflows['datagen']),('Data Curation',self.curation),('모델 학습',self.workflows['train']),('Sim 평가',self.workflows['simulation_evaluation']),('Offline Validation',self.workflows['offline_validation']),('Hub 다운로드',self.workflows['hub_download']),('Hub 업로드',self.workflows['hub_upload']),('Real Evaluation',self.workflows['real_evaluation'])]
        self.page_rows={name:i for i,(name,_)in enumerate(self.pages)}
        self._last_pipeline_row=self.page_rows['Source Demo']
        for i,(name,page)in enumerate(self.pages):
            self.navigation.addItem(f'{i+1:02d}  {name}');self.stack.addWidget(QWidget()if page is self.curation else page)
            engine=page.engine if isinstance(page,(WorkflowPage,SourcePage))else QWidget()
            self.engine_stack.addWidget(engine)
        self.curation_dialog=QDialog(self);self.curation_dialog.setWindowTitle('Data Curation · Episode 검토');self.curation_dialog.resize(1400,920);self.curation_dialog.setWindowModality(Qt.WindowModality.WindowModal);QVBoxLayout(self.curation_dialog).addWidget(self.curation)
        self.tabs.addTab(self.sessions['capture'],'1 · Scene Prepare');self.tabs.addTab(self.sessions['real_sim'],'2 · Real / Sim');self.tabs.addTab(self.pipeline,'3 · Workspace Pipeline');self.tabs.addTab(self.sessions['precision'],'4 · Calibration')
        self.navigation.currentRowChanged.connect(self.select_stage);self.section.currentIndexChanged.connect(self.change_section);self.change_section(0);self.navigation.setCurrentRow(self.page_rows['Source Demo'])
        self.tabs.currentChanged.connect(self.update_banner)
        self.tabs.setCurrentIndex(0)
        self.statusBar().showMessage('Real2Sim Studio · 원본 보존 · 연결과 중단은 사용자 조작')

    def update_banner(self,index):
        if index not in(0,1,2,3):return
        text={0:'로봇 연결 · Teleop 버튼으로 연결 후 Leader → Follower 제어 시작 · 종료하면 새 목표 전송 중단',1:'Real/Sim: Leader → 실제 Follower 제어 · Follower 측정 자세를 Sim에 반영',3:'Calibration · 관절 보정은 현장 승인 후 토크 해제 · Sim / Real 오차 보정은 Follower 무명령 관측'}
        if index==2:text[index]='Source Demo: Leader → Simulation 로봇 · 실제 Follower 명령 없음'if self.pages[self._last_pipeline_row][1]is self.source else'Workspace Pipeline · 선택 단계의 Script와 입력으로 실행'
        self.safety.setText(text[index])

    def precision_saved(self,result):
        capture=self.sessions['capture']
        project = result.get('project')
        if capture.project and not project:
            self.statusBar().showMessage('보정본 저장 완료 · 열린 프로젝트에 사용하려면 Calibration에서 별도로 적용하세요.')
            return
        matches = (capture.project and capture.project['project'] == project if project
                   else str(capture.settings.saved_recipe) == result['source_configuration_path'])
        if not capture.active() and matches:
            from .builder_facade import CATALOG_ERRORS
            try:
                capture.settings.load_recipe(result['configuration_path'])
                if project:
                    capture.project['configuration_path'] = result['configuration_path']
                    capture.device_state.setText('장치 구성 적용 · '+Path(result['configuration_path']).parent.name)
            except (*CATALOG_ERRORS,RuntimeError) as error:
                capture.settings.saved_recipe=None;capture.buttons(False)
                self.statusBar().showMessage('저장된 Precision 장치 구성을 읽을 수 없습니다 · '+str(error))
                return
            capture.buttons(False)
            self.statusBar().showMessage('보정 저장 · 다음 연결부터 선택한 장치의 새 보정을 사용합니다.')
        else:
            self.statusBar().showMessage('보정본 저장 완료 · 현재 장치 선택은 유지됩니다.')

    def use_training_dataset(self, path):
        from PyQt6.QtWidgets import QMessageBox
        from ..recipe_inputs import mixed_dataset_selection
        train = self.workflows['train']
        parent = self.curation.mix_dialog or self.curation
        publication = parent.publication if self.curation.mix_dialog and parent.published == path else None
        if train.active() or not publication or not (Path(path) / 'meta' / 'info.json').is_file():
            QMessageBox.warning(parent, '학습 입력', '학습 상태와 발행 결과를 확인하고 Dataset을 다시 선택하세요.')
            return
        version = train.settings.version
        try:
            mixed_dataset_selection(path, expected=publication)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            QMessageBox.warning(parent, '학습 입력', str(error))
            return
        if train.editor.dirty and train.settings.version:
            if QMessageBox.question(parent, '학습 초안 변경', '편집 중인 학습 YAML의 Dataset을 변경할까요? '
                                    '저장된 파일은 유지되며 본문 서식이 다시 작성됩니다.',
                                    defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        if train.active() or version != train.settings.version or publication is not parent.publication:
            QMessageBox.warning(parent, '학습 입력', '편집 중인 입력이 변경되었습니다. Dataset을 다시 선택하세요.')
            return
        try:
            train.settings.set_inputs({'dataset': path}, publication=publication)
        except Exception as error:
            QMessageBox.warning(parent, '학습 YAML을 확인하세요', str(error))
            return
        if self.curation.mix_dialog:
            self.curation.mix_dialog.close()
        self.curation_dialog.close()
        self.section.setCurrentIndex(0)
        self.navigation.setCurrentRow(self.page_rows['모델 학습'])
        train.state.setText('Dataset 연결됨 · 추가 데이터는 Fine-tune을 권장합니다. 학습 JSON을 맞춘 뒤 저장 및 적용하세요.')

    def open_target_recipe(self, path):
        import yaml
        from PyQt6.QtWidgets import QMessageBox
        page = self.workflows['datagen']
        if page.active() or (page.editor.dirty and page.settings.version):
            QMessageBox.information(self.curation, 'Mimic / Datagen',
                                    '실행을 마치고 편집 중인 초안을 저장한 뒤 다시 여세요.')
            return
        try:
            page.settings.load_script(path)  # apply_requested prepares without starting a worker
        except (OSError, ValueError, RuntimeError, yaml.YAMLError) as error:
            QMessageBox.warning(self.curation, 'Datagen Recipe', str(error))
            return
        self.curation_dialog.close()
        self.section.setCurrentIndex(0)
        self.navigation.setCurrentRow(self.page_rows['Mimic / Datagen'])

    def refresh_label(self, change):
        from .experiment_comparison import relabelled_selection

        if self.comparison_dialog:
            self.comparison_dialog.refresh_label(change)
        page = self.workflows['real_evaluation']
        offer = page.comparison_offer
        if not offer or not offer.get('current'):
            return
        current = offer['current']
        changed = next((item for item in (current, *offer['candidates']) if item['path'] == change['path']), None)
        if not changed:
            return
        fresh = relabelled_selection(changed, change, offer.get('report'))
        page.followup.hide()
        if not fresh:
            if page.comparison_job:
                page.comparison_job.retire()
                page.comparison_job = None
            page.comparison_offer = None
            page.log.appendPlainText('평가 결과가 변경되었습니다. 비교 대상을 다시 선택하세요.')
            return
        # Keep the new selection available for another label edit while the read is pending.
        current = fresh if changed is current else current
        candidates = [fresh if item is changed else item for item in offer['candidates']]
        page.comparison_offer = dict(current=current, candidates=candidates)
        self.compare_completed(page, expected=current)

    def compare_completed(self, page, *, expected=None):
        from .paths import run_result_path
        from .experiment_comparison import followup_summary

        handle = page.handle
        output = run_result_path(handle)
        if self.closing or output is None:
            return
        if 'expert_round' in page.execution:
            page.followup.setText('교정 구간 검토 · LeRobot 내보내기')
            page.followup.show()
            return
        if page.comparison_job:
            page.comparison_job.retire()
        job = page.comparison_job = BackendJob(page.backend_python, page)
        dialog = self.comparison_dialog
        baseline = dialog.chosen_baseline() if dialog else None
        page.followup.hide()

        def received(response):
            if page.comparison_job is not job:
                return
            page.comparison_job = None
            job.deleteLater()
            if self.closing or page.handle is not handle or run_result_path(handle) != output:
                return
            if not response.get('ok'):
                page.log.appendPlainText('자동 비교 보류 · ' + response.get('error', {}).get('message', '조회 실패'))
                return
            offer = response['result']
            selected = self.comparison_dialog.chosen_baseline() if self.comparison_dialog else None
            if selected != baseline:
                self.compare_completed(page, expected=expected)
                return
            page.comparison_offer = offer
            page.log.appendPlainText(followup_summary(offer))
            page.followup.setText('전후 비교 열기' if offer.get('report') else '비교 기준 선택')
            page.followup.setVisible(bool(offer.get('current')))

        job.finished.connect(received)
        try:
            job.start('auto_compare_evaluation', workspace=str(self.workspace), path=str(output),
                      expected_run_id=handle['run_id'], expected=expected, baseline=baseline)
        except (OSError, RuntimeError, ValueError) as error:
            received({'error': {'message': str(error)}})

    def open_followup(self, page):
        from .paths import run_result_path
        output = run_result_path(page.handle) if page.handle else None
        if output is None or page.active() or page.observed_status != 'completed':
            page.followup.hide()
            page.show_error('저장된 완료 결과를 다시 확인하세요.')
            return
        if page.stage == 'datagen':
            self.curation_dialog.show()
            self.curation.open_mix(output)
        elif 'expert_round' in page.execution:
            page.open_result()
        elif page.comparison_offer:
            self.open_comparison(page.backend_python, offer=page.comparison_offer)

    def open_comparison(self, backend_python, *, offer=None):
        if self.comparison_dialog is None:
            from .experiment_comparison import ExperimentComparisonDialog

            dialog = ExperimentComparisonDialog(backend_python, self.workspace, self)
            self.comparison_dialog = dialog
            dialog.finished.connect(lambda: setattr(self, 'comparison_dialog', None))
            stop = self.stack.currentWidget().cancel_button
            top = stop.mapToGlobal(stop.rect().bottomLeft()).y() + 10
            dialog.resize(dialog.width(), max(440, self.geometry().bottom() - top - 45))
            dialog.move(self.geometry().center().x() - dialog.width() // 2, top)
            dialog.show()
            if not offer:
                dialog.refresh()
        if offer:
            self.comparison_dialog.use_followup(offer)
        if self.comparison_dialog.isMinimized():
            self.comparison_dialog.showNormal()
        self.comparison_dialog.raise_()
        self.comparison_dialog.activateWindow()

    def change_section(self,index):
        self.curation_shortcut.setVisible(index==0)
        names=('Source Demo','Annotation','Mimic / Datagen','모델 학습','Sim 평가','Offline Validation','Hub 다운로드','Hub 업로드')if index==0 else('Real Evaluation',)
        allowed={self.page_rows[name]for name in names}
        for i in range(self.navigation.count()):self.navigation.item(i).setHidden(i not in allowed)
        if self.navigation.currentRow()not in allowed:self.navigation.setCurrentRow(min(allowed))

    def select_stage(self,row):
        if row<0:return
        if self.pages[row][1] is self.curation:
            self.curation_dialog.show();self.curation_dialog.raise_();self.navigation.blockSignals(True);self.navigation.setCurrentRow(self._last_pipeline_row);self.navigation.blockSignals(False);return
        self._last_pipeline_row=row;self.stack.setCurrentIndex(row);self.tabs.setCurrentIndex(2);self.update_banner(2);name,page=self.pages[row];self.dashboard_title.setText(name)
        workflow=page
        self.settings_toggle.blockSignals(True);self.settings_toggle.setVisible(hasattr(workflow,'settings_scroll'));self.settings_toggle.setChecked(not workflow.settings_scroll.isHidden()if hasattr(workflow,'settings_scroll')else False);self.settings_toggle.blockSignals(False)
        self.engine_stack.setCurrentIndex(row)
        self.engine_stack.setVisible(isinstance(workflow, (WorkflowPage, SourcePage))
                                     and STAGE_SPECS[workflow.stage].native_mode == 'physics')

    def toggle_settings(self,visible):
        page=self.pages[self._last_pipeline_row][1]
        if hasattr(page,'settings_scroll'):page.settings_scroll.setVisible(visible)

    def closeEvent(self,event):
        from PyQt6.QtCore import QProcess
        capture=self.sessions['capture']
        pages=[*self.workflows.values(),*self.sessions.values()]
        if not self.closing:
            self.closing=True
            self.close_started=time.monotonic()
            self.centralWidget().setEnabled(False)
            self.sessions['real_sim'].catalog_timer.stop()
            if self.comparison_dialog is not None:
                self.comparison_dialog.close()
            self.curation.close_review()
            capture.after_materials_save=None
            for page in pages:
                if page.active():
                    try:
                        page.cancel_run()
                    except (OSError, RuntimeError, ValueError) as error:
                        self.statusBar().showMessage(str(error))
            for job in self.findChildren(BackendJob):
                if job.read_only:
                    job.stop()
        elapsed=time.monotonic()-self.close_started
        jobs=[job for job in self.findChildren(BackendJob) if job.process.state()!=QProcess.ProcessState.NotRunning]
        if elapsed>=1:
            for job in jobs:
                if job.read_only:
                    job.process.kill()
        active=any(page.active() for page in pages)
        if active or jobs or self.curation.reader.process.state()!=QProcess.ProcessState.NotRunning:
            if elapsed>=self.close_timeout_s:
                self.abort_close('종료 확인 시간이 지났습니다. 실행 상태를 확인한 뒤 다시 종료하세요.')
                event.ignore()
                return
            message=('취소와 실제 worker/Preview 정리를 기다립니다…' if active
                     else '현재 파일 작업 종료를 기다립니다…')
            self.wait_to_close(event,message)
            return
        if (capture.materials.has_unsaved_materials() and capture.materials.save_error
                and not capture.materials.memo_timer.isActive()):
            self.abort_close('Scene 입력 자동 저장 실패 · 저장을 다시 시도하세요.')
            self.tabs.setCurrentWidget(capture)
            event.ignore()
            return
        if not capture.flush_materials():
            self.wait_to_close(event,'Scene 입력 저장을 기다립니다…')
            return
        self.close_timer.stop()
        for page in self.workflows.values():page.timer.stop()
        for page in self.sessions.values():page.stop_timers()
        self.curation.close_review()
        event.accept()

    def wait_to_close(self,event,message):
        self.statusBar().showMessage(message)
        event.ignore()
        self.close_timer.start(100)

    def abort_close(self,message):
        self.close_timer.stop()
        self.closing=False
        self.centralWidget().setEnabled(True)
        real_sim=self.sessions['real_sim']
        real_sim.catalog_signature=None
        if real_sim.isVisible():real_sim.catalog_timer.start()
        self.statusBar().showMessage(message)


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--backend-python',required=True);parser.add_argument('--task-modules',required=True);parser.add_argument('--workspace',required=True)
    args=parser.parse_args(argv)
    if not Path(args.backend_python).is_file():parser.error('기존 backend Python 경로가 필요합니다')
    app=QApplication.instance() or QApplication(sys.argv[:1]);window=Window(args.backend_python,args.task_modules,args.workspace);window.show();return app.exec()


if __name__=='__main__':raise SystemExit(main())
