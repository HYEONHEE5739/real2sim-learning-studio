from scene_contract.naming import numbered_path
"""Native selections and existing Curation APIs; slow reads run outside Qt."""
from pathlib import Path
from tempfile import gettempdir
import uuid
from PyQt6.QtCore import Qt,QTimer,QElapsedTimer,pyqtSignal
from PyQt6.QtGui import QPixmap,QColor
from PyQt6.QtWidgets import QMessageBox,QWidget,QVBoxLayout,QHBoxLayout,QPushButton,QLabel,QFileDialog,QTableWidget,QTableWidgetItem,QAbstractItemView,QSpinBox,QComboBox,QScrollArea,QSplitter,QGridLayout,QListWidget,QListWidgetItem,QTabWidget,QDoubleSpinBox,QInputDialog,QHeaderView,QDialog,QPlainTextEdit,QLineEdit,QFormLayout,QDialogButtonBox
from .view import ppm_image
from .jobs import BackendJob
from .dataset_picker import DatasetPicker, EVAL_LABELS
from .revision_picker import RevisionPicker
from .dataset_merge import DatasetMergeDialog
from .review_client import ReviewClient
from .curation_quality import QualityOverview,outcome,validation_text
from .curation_table import FrameRangeDelegate,SplitDelegate


class CurationPage(QWidget):
    train_requested = pyqtSignal(str)
    datagen_requested = pyqtSignal(str)
    label_saved = pyqtSignal(object)

    def __init__(self,python,workspace,parent=None,*,source_only=False,task_modules=None):
        super().__init__(parent)
        from .view import CameraView,EventTimeline
        from .plots import ReviewPlot
        from .theme import STYLE
        self.setStyleSheet(STYLE);self.workspace=Path(workspace);self.source_only=source_only;self.source=None;self.original_source=None;self.original_identity=None;self.revision_record=None;self.rows=[];self.dirty=False;self.loading=False;self.operation=None;self.busy=False;self.pending_source=None;self.preview_directory=Path(gettempdir())/('workbench-review-'+uuid.uuid4().hex)
        self._syncing_review=False;self.playing=False;self.plot_busy=False;self.plot_data=None;self.timestamps=[];self.elapsed=QElapsedTimer();self.play_start=0;self.last_requested=None
        layout=QVBoxLayout(self);layout.setSpacing(10);header=QHBoxLayout();layout.addLayout(header)
        title=QLabel('Source 검토'if source_only else'Data Curation');title.setStyleSheet('font-size:22px; font-weight:600;');header.addWidget(title);header.addStretch()
        self.split_provenance = None
        self.quality_button = QPushButton('품질 검사')
        self.quality_button.setToolTip('저장된 영상과 관절 기록의 프레임·시각·수치 이상을 읽기 전용으로 검사합니다.')
        self.quality_button.setEnabled(False)
        self.quality_button.clicked.connect(self.validate_quality)
        header.addWidget(self.quality_button)
        for text,fn in [('데이터 열기',self.choose_source),('Revision 열기',self.choose_revision)]:
            button=QPushButton(text);button.clicked.connect(fn);header.addWidget(button)
        if not source_only:
            self.mix_dialog = None
            self.mix_button = QPushButton('학습 데이터 혼합')
            self.mix_button.clicked.connect(lambda: self.open_mix())
            header.addWidget(self.mix_button)
            self.manage_results = QPushButton('결과 관리')
            self.manage_results.clicked.connect(self.open_results)
            header.addWidget(self.manage_results)
        self.datasets=DatasetPicker(python,self.workspace,self);layout.addWidget(self.datasets)
        self.datasets.selected.connect(self.load_source);self.datasets.cleared.connect(lambda:self.load_source(''))
        self.revisions=RevisionPicker(self);layout.addWidget(self.revisions);self.revisions.selected.connect(self.load_source)
        self.state=QLabel('Episode 검토 · 영상과 기록 확인 · 원본 보존');self.state.setWordWrap(True);layout.addWidget(self.state)
        self.evaluation_summary = QLabel()
        self.evaluation_summary.setWordWrap(True)
        self.evaluation_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.evaluation_summary.hide()
        self.eval_stage = None
        self.eval_grid = None
        self.eval_identity = None
        self.manual_label_version = 0
        self.task_modules = task_modules
        self.manual_button = QPushButton('실물 수동 판정')
        self.manual_button.clicked.connect(self.edit_manual_label)
        self.manual_button.hide()
        header.addWidget(self.manual_button)
        self.promote_button = QPushButton('학습용 회차 내보내기')
        self.promote_button.clicked.connect(lambda: self.perform('real_export_candidates', source=self.original_source))
        self.promote_button.hide()
        header.addWidget(self.promote_button)
        self.expert_button = QPushButton('교정 구간 내보내기')
        self.expert_button.clicked.connect(self.export_corrections)
        self.expert_button.hide()
        header.addWidget(self.expert_button)
        layout.addWidget(self.evaluation_summary)
        self.page_scroll=QScrollArea();self.page_scroll.setWidgetResizable(True);layout.addWidget(self.page_scroll,1);content=QWidget();page=QVBoxLayout(content);page.setContentsMargins(0,0,0,0);page.setSpacing(10);self.page_scroll.setWidget(content)
        self.splitter=QSplitter();self.splitter.setMinimumHeight(380);page.addWidget(self.splitter,1)
        self.episode_panel=QWidget();left=QVBoxLayout(self.episode_panel);self.splitter.addWidget(self.episode_panel);left.addWidget(QLabel('Episode 목록'))
        self.filter=QComboBox();self.filter.addItems(['전체','작업 성공','작업 실패','Source Demo','train','val','확인 필요']);self.filter.currentIndexChanged.connect(self.apply_filter);left.addWidget(self.filter)
        self.episode_list=QListWidget();self.list=self.episode_list;self.episode_list.setMinimumWidth(220);self.episode_list.setWordWrap(True);left.addWidget(self.episode_list,1)
        self.episode_list.currentRowChanged.connect(self.select_episode);self.episode_list.itemChanged.connect(self.include_changed)
        self.selection_count=QLabel('전체 0개 중 0개 포함');self.selection_count.setWordWrap(True);left.addWidget(self.selection_count)
        right=QWidget();review=QVBoxLayout(right);self.splitter.addWidget(right);self.episode_title=QLabel('Episode를 선택하세요');review.addWidget(self.episode_title)
        self.preview_tabs=QTabWidget();review.addWidget(self.preview_tabs,1);videos=QWidget();rgb=QHBoxLayout(videos);self.images={}
        for name in ('side','wrist'):
            col=QVBoxLayout();rgb.addLayout(col,1);col.addWidget(QLabel(name.title()));label=CameraView('영상 없음',(120,120));col.addWidget(label,1);self.images[name]=label
        self.preview_tabs.addTab(videos,'영상 · Side / Wrist')
        trajectory_page=QWidget();trajectory_layout=QVBoxLayout(trajectory_page);views=QHBoxLayout();views.addWidget(QLabel('드래그 회전 · 휠 확대'));trajectory_layout.addLayout(views)
        self.trajectory=ReviewPlot('trajectory');trajectory_layout.addWidget(self.trajectory,1)
        self.geometry_note=QLabel();self.geometry_note.setWordWrap(True);self.geometry_note.hide();trajectory_layout.addWidget(self.geometry_note)
        for name in ('3D','XY','XZ','YZ'):
            button=QPushButton(name);button.clicked.connect(lambda _,n=name:self.trajectory.set_view(n));views.addWidget(button)
        self.trajectory.set_view('3D');self.preview_tabs.addTab(trajectory_page,'로봇 · 물체 경로')
        playbar=QHBoxLayout();review.addLayout(playbar);self.play_button=QPushButton('재생');self.play_button.clicked.connect(self.toggle_play);playbar.addWidget(self.play_button)
        self.timeline=EventTimeline();self.timeline.setRange(0,0);self.timeline.valueChanged.connect(self.seek);self.timeline.eventPicked.connect(self.seek);playbar.addWidget(self.timeline,1)
        self.clock_label=QLabel('0.00s / 0.00s');playbar.addWidget(self.clock_label);self.rate=QComboBox();self.rate.addItems(['0.25×','0.5×','1×','2×']);self.rate.setCurrentIndex(2);self.rate.currentIndexChanged.connect(self.restart_clock);playbar.addWidget(self.rate)
        self.frame_signals = QLabel()
        self.frame_signals.setWordWrap(True)
        self.frame_signals.hide()
        review.addWidget(self.frame_signals)
        self.splitter.setSizes([300,1050]);self.splitter.setStretchFactor(1,1)
        self.analysis_toggle,self.analysis_panel,analysis=self.fold(page,'상세 분석 · 초기 물체 배치 / 품질 / 관절 움직임')
        self.eval_toggle, self.eval_panel, eval_panel = self.fold(page, '실패 회차의 시작 위치 · 타깃 Datagen')
        self.eval_toggle.hide()
        controls = QHBoxLayout()
        eval_panel.addLayout(controls)
        self.eval_object = QComboBox()
        self.eval_frame = QComboBox()
        self.eval_radius = QDoubleSpinBox()
        self.eval_radius.setDecimals(3)
        self.eval_radius.setRange(.001, 1.)
        self.eval_radius.setValue(.010)
        for label, control in [('물체', self.eval_object), ('좌표계', self.eval_frame), ('반폭 (m)', self.eval_radius)]:
            controls.addWidget(QLabel(label))
            controls.addWidget(control)
        refresh_grid = QPushButton('격자 읽기')
        refresh_grid.clicked.connect(self.read_failure_grid)
        controls.addWidget(refresh_grid)
        self.draft_button = QPushButton('선택 구역 미리보기')
        self.draft_button.setEnabled(False)
        self.draft_button.clicked.connect(self.save_datagen_draft)
        controls.addWidget(self.draft_button)
        self.eval_note = QLabel()
        eval_panel.addWidget(self.eval_note)
        self.failure_grid = QTableWidget()
        self.failure_grid.setMinimumHeight(280)
        self.failure_grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.failure_grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.failure_grid.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.failure_grid.itemSelectionChanged.connect(self.update_draft_button)
        self.failure_grid.currentCellChanged.connect(self.update_cell_note)
        self.eval_object.currentIndexChanged.connect(self.update_draft_button)
        self.eval_frame.currentIndexChanged.connect(self.update_draft_button)
        self.eval_radius.valueChanged.connect(self.update_draft_button)
        eval_panel.addWidget(self.failure_grid)
        self.cell_note = QLabel('Ctrl 또는 Shift로 여러 칸을 선택할 수 있습니다.')
        self.cell_note.setWordWrap(True)
        eval_panel.addWidget(self.cell_note)
        self.target_request = self.target_plan = None
        self.drafts_panel = QWidget()
        drafts = QVBoxLayout(self.drafts_panel)
        drafts.addWidget(QLabel('구역별 반폭·목표·시도 예산을 편집한 뒤 다시 확인하세요. 저장해도 실행하지 않습니다.'))
        self.drafts = QTableWidget(0, 7)
        self.drafts.setHorizontalHeaderLabels(['칸 (Y, X)', '반폭 (m)', '목표', '최대 시도', 'XY 범위 (m)', '출력 폴더', '상태'])
        self.drafts.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.drafts.setColumnWidth(4, 256)
        self.drafts.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.drafts.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.drafts.itemChanged.connect(self.draft_edited)
        self.drafts.currentCellChanged.connect(self.update_open_draft)
        drafts.addWidget(self.drafts)
        actions = QHBoxLayout()
        drafts.addLayout(actions)
        self.recheck_drafts = QPushButton('계획 다시 확인')
        self.save_drafts = QPushButton('초안 저장')
        self.open_draft = QPushButton('Datagen에서 열기')
        self.recheck_drafts.clicked.connect(self.recheck_target_plan)
        self.save_drafts.clicked.connect(self.publish_target_plan)
        self.open_draft.clicked.connect(self.open_target_draft)
        for button in (self.recheck_drafts, self.save_drafts, self.open_draft):
            actions.addWidget(button)
        self.drafts_panel.hide()
        eval_panel.addWidget(self.drafts_panel)
        self.overview=QualityOverview();analysis.addWidget(self.overview);self.overview.selected.connect(self.select_episode);self.scatter=self.overview.scatter
        self.actions=ReviewPlot('actions');self.actions.setMinimumHeight(175);analysis.addWidget(self.actions)
        self.metrics=QLabel('기록되지 않은 EEF·Task·기하 오차는 추정하지 않습니다.');self.metrics.setWordWrap(True);analysis.addWidget(self.metrics)
        self.advanced_toggle,self.advanced_panel,advanced=self.fold(page,'Dataset 구성 · Trim / Train·Validation / 상세 표')
        self.table=QTableWidget(0,7);self.table.setHorizontalHeaderLabels(['사용','Episode','원본 시작','원본 끝(미포함)','원본 최대 끝','원 Episode 판정','Split'])
        for column,width in enumerate((64,140,110,150,150,190,100)):self.table.setColumnWidth(column,width)
        self.table.horizontalHeader().setSectionResizeMode(5,QHeaderView.ResizeMode.Stretch)
        self.table.setItemDelegateForColumn(2,FrameRangeDelegate(self.table));self.table.setItemDelegateForColumn(3,FrameRangeDelegate(self.table));self.table.setItemDelegateForColumn(6,SplitDelegate(self.table))
        self.table.itemChanged.connect(self.edited);self.table.currentCellChanged.connect(lambda row,col,previous_row,previous_col:self.selection_changed()if row!=previous_row else None);self.table.setMinimumHeight(240);advanced.addWidget(self.table)
        self.table.cellClicked.connect(lambda row,col:self.table.editItem(self.table.item(row,col))if not self.source_only and col in(2,3,6)else None)
        self.buttons={}
        if not source_only:
            ratio=QHBoxLayout();advanced.addLayout(ratio)
            self.train_ratio=QDoubleSpinBox();self.train_ratio.setRange(1,99);self.train_ratio.setValue(80);self.train_ratio.setSuffix('%');self.train_ratio.setMaximumWidth(140)
            self.split_seed=QSpinBox();self.split_seed.setRange(0,2147483647);self.split_seed.setMaximumWidth(160)
            ratio.addWidget(QLabel('Train 비율'));ratio.addWidget(self.train_ratio);ratio.addWidget(QLabel('Split Seed'));ratio.addWidget(self.split_seed)
            button=QPushButton('Train/Val 배치 미리보기');button.clicked.connect(self.split);ratio.addWidget(button,1);self.buttons['Train/Val 분할']=button
            button.setToolTip('같은 Source 에피소드나 수집 세션에서 파생된 항목을 한쪽에 함께 배치합니다.')
        else:self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.task_label=QLabel('작업 설명 · single_task: Dataset을 선택하세요.');self.task_label.setWordWrap(True);self.task_label.setTextFormat(Qt.TextFormat.PlainText)
        footer=QGridLayout();layout.addLayout(footer)
        if not source_only:
            footer.addWidget(self.task_label,0,0,1,3)
            for i,(text,fn)in enumerate([('Revision 저장',self.save_revision),('LeRobot Export',self.export),('Dataset Merge',self.merge)]):
                button=QPushButton(text);button.clicked.connect(fn);footer.addWidget(button,1,i);self.buttons[text]=button
                if i==0:button.setObjectName('primaryAction')
        self.job=BackendJob(python,self);self.job.finished.connect(self.finished)
        self.reader=ReviewClient(python,self.workspace,self.preview_directory,self);self.reader.opened.connect(self.review_opened);self.reader.frame.connect(self.review_finished);self.reader.error.connect(self.review_error)
        self.play_timer=QTimer(self);self.play_timer.setInterval(16);self.play_timer.timeout.connect(self.advance)
        self.source_files = ()
        self.source_identity = None
        self.source_watch=QTimer(self);self.source_watch.setInterval(750)
        self.source_watch.timeout.connect(self.check_source)

    @staticmethod
    def fold(layout,title):
        button=QPushButton('▸ '+title);button.setCheckable(True);layout.addWidget(button);panel=QWidget();body=QVBoxLayout(panel);layout.addWidget(panel);panel.hide()
        def toggle(expanded):panel.setVisible(expanded);button.setText(('▾ 'if expanded else'▸ ')+title)
        button.toggled.connect(toggle);return button,panel,body

    def select_episode(self,index):
        if index>=0:
            if self.episode_list.item(index).isHidden():self.filter.setCurrentIndex(0)
            self.table.setCurrentCell(index,1)

    def include_changed(self,item):
        if self.loading or self.source_only:return
        self.table.item(self.episode_list.row(item),0).setCheckState(item.checkState())

    def episode_label(self, index):
        row = self.rows[index]
        if row['success_source'] == 'recording_only':
            return f'Episode {index+1}'
        return row['selection_id']

    def refresh_list(self):
        self.episode_list.blockSignals(True)
        try:
            if self.episode_list.count()!=len(self.rows):self.episode_list.clear()
            for i,row in enumerate(self.rows):
                label=outcome(row);flags=row.get('quality',{}).get('flags',[])
                role=self.table.item(i,6).text()or'미분할';item=self.episode_list.item(i)
                if item is None:item=QListWidgetItem();self.episode_list.addItem(item)
                item.setText(self.episode_label(i)+'\n'+label+' · '+role+('\n확인 필요 · '+', '.join(flags)if flags else''));item.setData(Qt.ItemDataRole.UserRole,row['selection_id'])
                item.setForeground(QColor('#efb467'if flags else'#dce5ee'))
                hint = '확인 필요는 불량 판정이나 자동 제외가 아닙니다.\n'+', '.join(flags) if flags else label
                item.setToolTip(f"ID {row['selection_id']}\n{hint}")
                if not self.source_only:item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable);item.setCheckState(self.table.item(i,0).checkState())
        finally:self.episode_list.blockSignals(False)
        self.apply_filter()
        self.overview.set_selection([dict(included=self.table.item(i,0).checkState()==Qt.CheckState.Checked,split=self.table.item(i,6).text())for i in range(len(self.rows))])

    def apply_filter(self,*_):
        for i,row in enumerate(self.rows):
            role=self.table.item(i,6).text();kind=self.filter.currentIndex();recording=row['success_source']=='recording_only'
            visible=kind==0 or kind==1 and not recording and row['recorded_success']is True or kind==2 and not recording and row['recorded_success']is False or kind==3 and recording or kind in(4,5)and role==self.filter.currentText()or kind==6 and bool(row.get('quality',{}).get('flags'))
            if kind >= 7:
                visible = self.filter.currentData() in (row.get('failure_reason'), row.get('category')) and row['recorded_success'] is False
            self.episode_list.item(i).setHidden(not visible)
        total=len(self.rows);included=sum(self.table.item(i,0).checkState()==Qt.CheckState.Checked for i in range(total));shown=sum(not self.episode_list.item(i).isHidden()for i in range(total))
        self.selection_count.setText(f'전체 {total}개 중 {included}개 포함 · 제외 {total-included} · 표시 {shown}')

    def export_corrections(self):
        if self.busy or not self.original_identity:
            return
        if self.dirty or self.source != self.original_source:
            self.state.setText('원본 교정 수집을 다시 여세요. 원본에서 확인된 모든 교정 구간을 발행합니다.')
            return
        source, identity = self.source, self.original_identity
        output, _ = QFileDialog.getSaveFileName(
            self, '전체 전문가 교정 구간 · 새 LeRobot Dataset 폴더 이름', str(self.workspace / 'dataset'))
        if output and source == self.source and identity == self.original_identity:
            self.perform('export_expert_corrections', workspace=str(self.workspace), source=source,
                         expected_identity=identity, output=output)

    def select_export_rounds(self, result):
        if result['identity'] != self.original_identity or result['label_version'] != self.manual_label_version:
            self.state.setText('평가 원본 또는 수동 판정이 변경되었습니다. 다시 열어 주세요.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('학습용으로 내보낼 실물 회차 선택')
        layout = QVBoxLayout(dialog)
        choices = QListWidget()
        layout.addWidget(choices)
        for row in result['episodes']:
            caption = row['reason'] or row['outcome'] or '미채점'
            item = QListWidgetItem(row['episode_id'] + ' · ' + caption, choices)
            item.setData(Qt.ItemDataRole.UserRole, row['episode_id'])
            if row['reason']:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Unchecked)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected = [choices.item(i).data(Qt.ItemDataRole.UserRole) for i in range(choices.count())
                    if choices.item(i).checkState() == Qt.CheckState.Checked]
        if not selected:
            self.state.setText('내보낼 회차를 선택하세요.')
            return
        output, _ = QFileDialog.getSaveFileName(self, '새 LeRobot Dataset 폴더 이름', str(self.workspace / 'dataset'))
        if output:
            self.perform('export_real_eval', source=self.original_source, output=output, episode_ids=selected,
                         expected_identity=result['identity'], expected_label_version=result['label_version'])

    def edit_manual_label(self):
        index = self.table.currentRow()
        if self.busy or self.dirty or not 0 <= index < len(self.rows):
            self.state.setText('Episode를 선택하고 미저장 편집을 먼저 저장하세요.')
            return
        source, identity, version = self.original_source, self.original_identity, self.manual_label_version
        row = self.rows[index]
        previous = row.get('manual_label') or {}
        position = previous.get('initial_position') or {}
        dialog = QDialog(self)
        dialog.setWindowTitle('실물 수동 판정')
        form = QFormLayout(dialog)
        choice = QComboBox()
        for title, value in [('판정 해제', None), ('성공', 'success'), ('집기 실패', 'grasp_failure'),
                             ('이동 중 떨어짐', 'drop_failure'), ('배치 실패', 'place_failure'), ('기타 실패', 'other')]:
            choice.addItem(title, value)
        choice.setCurrentIndex(choice.findData(previous.get('outcome')))
        note = QPlainTextEdit(previous.get('note', ''))
        object_id = QLineEdit(position.get('object_id', ''))
        frame = QLineEdit(position.get('frame', ''))
        xy = QLineEdit(', '.join(map(str, position.get('xy_m', ()))))
        form.addRow('판정', choice)
        form.addRow('메모', note)
        form.addRow('물체 ID (선택)', object_id)
        form.addRow('Scene 좌표계 ID (선택)', frame)
        form.addRow('실측 X, Y (m, 선택)', xy)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if (source, identity, version) != (self.original_source, self.original_identity, self.manual_label_version):
            self.state.setText('평가 원본 또는 수동 판정이 변경되었습니다. 다시 열어 주세요.')
            return
        verdict = choice.currentData()
        initial = None
        if verdict is not None and any(box.text().strip() for box in (object_id, frame, xy)):
            try:
                coordinates = [float(value.strip()) for value in xy.text().split(',')]
            except ValueError:
                self.state.setText('실측 좌표를 X, Y 형식으로 입력하세요.')
                return
            initial = dict(object_id=object_id.text().strip(), frame=frame.text().strip(), xy_m=coordinates,
                           scene_manifest_sha256=self.eval_scene_sha, source='operator_measured')
        self.perform('manual_eval_label', run=source, workspace=str(self.workspace), episode_id=row['episode_id'],
                     outcome=verdict, note=note.toPlainText(), initial_position=initial,
                     expected_identity=identity, expected_version=version)

    def read_failure_grid(self):
        if not self.source or self.busy:
            return
        self.perform('eval_grid', source=self.source, workspace=str(self.workspace),
                     expected_identity=self.eval_identity, expected_label_version=self.manual_label_version,
                     object_id=self.eval_object.currentText(), frame=self.eval_frame.currentText())

    def show_failure_grid(self, grid):
        if (not self.source or not self.eval_identity or grid.get('dataset_identity') != self.eval_identity
                or grid.get('label_version') != self.manual_label_version):
            self.eval_grid = None
            self.failure_grid.setRowCount(0)
            self.update_draft_button()
            self.state.setText('변경된 평가의 격자를 다시 조회하세요.')
            return
        self.failure_grid.clearSelection()
        self.eval_grid = grid
        for widget, values, selected in ((self.eval_object, grid['objects'], grid['object_id']),
                                         (self.eval_frame, grid['frames'], grid['frame'])):
            widget.blockSignals(True)
            widget.clear()
            widget.addItems(values)
            widget.setCurrentText(selected)
            widget.blockSignals(False)
        cells = grid['cells']
        self.failure_grid.clear()
        self.failure_grid.setRowCount(len(cells))
        self.failure_grid.setColumnCount(len(cells))
        self.failure_grid.setHorizontalHeaderLabels([f'X {x:.3f}' for x in grid['x_edges'][:-1]])
        self.failure_grid.setVerticalHeaderLabels([f'Y {y:.3f}' for y in grid['y_edges'][:-1]])
        for y, row in enumerate(cells):
            for x, cell in enumerate(row):
                rate = cell['failure_rate']
                item = QTableWidgetItem('—' if rate is None else f"{cell['failures']}/{cell['scored']}")
                item.setToolTip(self.cell_summary(cell) + f" · 방문 {cell['visits']} · " +
                                ', '.join(f'{reason} {count}' for reason, count in cell['failure_reasons'].items()))
                if rate is not None:
                    item.setBackground(QColor.fromHsvF((1 - rate) * .34, .62, .45))
                self.failure_grid.setItem(y, x, item)
        self.eval_note.setText(f"물체 시작 위치 · 칸마다 실패/채점 · 성공 {grid['successes']} · 실패 {grid['failures']} · "
                               f"미채점 {grid['unscored']} · 위치 없음 {grid['missing_position']} · "
                               f"범위 밖 {grid['outside_bounds']} · 미저장 시도 {grid['unrecorded_attempts']}")
        self.update_draft_button()

    @staticmethod
    def cell_summary(cell):
        rate = cell['failure_rate']
        percent = '—' if rate is None else f'{rate:.1%}'
        return (f"성공 {cell['successes']} · 실패 {cell['failures']} · "
                f"채점 {cell['scored']} · 실패율 {percent}")

    def selected_failures(self):
        grid = self.eval_grid
        if not grid or self.eval_object.currentText() != grid['object_id'] or self.eval_frame.currentText() != grid['frame']:
            return []
        return sorted([item.row(), item.column()] for item in self.failure_grid.selectedItems()
                      if grid['cells'][item.row()][item.column()]['failures'])

    def update_draft_button(self, *_):
        self.target_request = self.target_plan = None
        self.drafts_panel.hide()
        cells = self.selected_failures()
        self.draft_button.setEnabled(bool(cells))
        self.update_cell_note()

    def update_cell_note(self, *_):
        item = self.failure_grid.currentItem()
        note = 'Ctrl 또는 Shift로 여러 칸을 선택할 수 있습니다.'
        if self.eval_grid and item and item.isSelected():
            summary = self.cell_summary(self.eval_grid['cells'][item.row()][item.column()])
            note = f'{summary} · 선택한 실패 구역 {len(self.selected_failures())}개 · Ctrl 또는 Shift로 여러 칸 선택'
        self.cell_note.setText(note)

    def save_datagen_draft(self):
        if self.busy or not self.draft_button.isEnabled():
            return
        grid = self.eval_grid
        template, _ = QFileDialog.getOpenFileName(self, 'Datagen 템플릿 선택', str(self.workspace), 'YAML (*.yaml *.yml)')
        if not template:
            return
        destination, _ = QFileDialog.getSaveFileName(self, '초안 이름 선택 · 여러 칸이면 좌표를 덧붙입니다',
                                                     str(Path(template).parent / 'targeted.yaml'), 'YAML (*.yaml)')
        if destination and grid is self.eval_grid and self.selected_failures():
            if not destination.endswith(('.yaml', '.yml')):
                destination += '.yaml'
            self.target_request = dict(workspace=str(self.workspace), source=self.source,
                expected_identity=grid['dataset_identity'], expected_label_version=grid['label_version'],
                expected_starts_sha256=grid['starts_sha256'], template=template, destination=destination,
                task_modules=self.task_modules, object_id=grid['object_id'], frame=grid['frame'],
                bounds_m=grid['bounds_m'], bins=len(grid['cells']),
                regions=[dict(cell=cell, radius_m=self.eval_radius.value()) for cell in self.selected_failures()])
            self.target_plan = None
            self.drafts_panel.hide()
            self.perform('target_datagen_preview', **self.target_request)

    def draft_edited(self, *_):
        self.target_plan = None
        self.save_drafts.setEnabled(False)
        self.open_draft.setEnabled(False)
        self.state.setText('구역 설정 변경 · 계획을 다시 확인하세요.')

    def recheck_target_plan(self):
        if self.busy or not self.target_request:
            return
        try:
            for i, region in enumerate(self.target_request['regions']):
                region['radius_m'] = float(self.drafts.item(i, 1).text())
                for col, key in ((2, 'num_episodes'), (3, 'max_attempts')):
                    value = self.drafts.item(i, col).text().strip()
                    if value:
                        region[key] = int(value)
                    else:
                        region.pop(key, None)
        except ValueError:
            self.state.setText('반폭은 미터 단위 숫자, 목표와 시도 수는 정수를 입력하세요.')
            return
        self.perform('target_datagen_preview', **self.target_request)

    def publish_target_plan(self):
        if not self.busy and self.target_request and self.target_plan and self.save_drafts.isEnabled():
            self.save_drafts.setEnabled(False)
            self.perform('target_datagen_draft', expected_plan=self.target_plan, **self.target_request)

    def show_target_plan(self, result):
        if not self.target_request:
            return
        saved = self.operation == 'target_datagen_draft'
        self.target_plan = result
        rows = result['regions']
        self.drafts.blockSignals(True)
        self.drafts.setRowCount(len(rows))
        for i, row in enumerate(rows):
            xy = ' ~ '.join(f'({x:.4f}, {y:.4f})' for x, y in row.get('bounds_m', ()))
            status = row.get('error') or ('저장 완료' if row.get('saved') else '미저장' if saved else '준비됨')
            for col, value in enumerate((row['cell'], row['radius_m'], row.get('num_episodes', ''),
                                         row.get('max_attempts', ''), xy, Path(row['output']).name, status)):
                item = QTableWidgetItem(str(value))
                if col not in (1, 2, 3) or row.get('saved'):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setToolTip(f"{value}\n{row['path']}\n{row['output']}")
                self.drafts.setItem(i, col, item)
        self.drafts.blockSignals(False)
        self.drafts.setCurrentCell(0, 0)
        self.drafts_panel.show()
        self.save_drafts.setEnabled(result['ready'] and not saved)
        self.update_open_draft()
        errors = [row['error'] for row in rows if row.get('error')]
        message = (f"초안 저장 {sum(bool(row.get('saved')) for row in rows)}/{len(rows)}"
                   if saved else f"선택한 {len(rows)}개 구역 · 발행 경로와 실제 범위를 확인하세요.")
        self.state.setText(message + (' · ' + errors[0] if errors else ''))
        QTimer.singleShot(0, lambda: self.page_scroll.ensureWidgetVisible(self.drafts_panel))

    def update_open_draft(self, *_):
        index = self.drafts.currentRow()
        self.open_draft.setEnabled(bool(self.target_plan and 0 <= index < len(self.target_plan['regions'])
                                        and self.target_plan['regions'][index].get('saved')))

    def open_target_draft(self):
        if self.busy or not self.open_draft.isEnabled() or not self.target_plan:
            return
        from hashlib import sha256
        row = self.target_plan['regions'][self.drafts.currentRow()]
        try:
            if sha256(Path(row['path']).read_bytes()).hexdigest() != row['recipe_sha256']:
                raise ValueError('저장 후 초안이 변경되었습니다. 파일을 확인하세요.')
        except (OSError, ValueError) as exc:
            self.state.setText(str(exc))
            return
        self.datagen_requested.emit(row['path'])

    def show_evaluation_summary(self, summary):
        self.eval_stage = summary['stage'] if summary else None
        self.promote_button.setVisible(self.eval_stage == 'real_evaluation' and not self.source_only)
        self.manual_button.setVisible(self.eval_stage == 'real_evaluation' and not self.source_only)
        expert = bool(summary and 'expert_round' in summary)
        self.expert_button.setVisible(expert and not self.source_only)
        self.expert_button.setEnabled(expert and bool(summary.get('expert_frames')))
        self.eval_toggle.setVisible(bool(summary) and not self.source_only and not expert)
        if not summary or expert:
            self.eval_toggle.setChecked(False)
        self.eval_grid = None
        self.eval_object.clear()
        self.eval_frame.clear()
        self.failure_grid.setRowCount(0)
        self.eval_note.clear()
        self.update_draft_button()
        self.filter.blockSignals(True)
        while self.filter.count() > 7:
            self.filter.removeItem(self.filter.count() - 1)
        self.filter.setCurrentIndex(0)
        if expert:
            self.evaluation_summary.setText(
                f"전문가 교정 수집 · 라운드 {summary['expert_round']} · 교정 {summary['expert_frames']}프레임 · "
                "독립 평가 제외 · 원본에서 연속 교정 구간만 발행합니다.")
        elif summary:
            manual = summary.get('manual')
            reason_counts = {**summary['failure_reasons'], **(manual['failure_reasons'] if manual else {})}
            for reason in sorted(reason_counts):
                self.filter.addItem('실패 사유 · ' + reason, reason)
            rate = summary['success_rate']
            score = f'{rate:.1%}' if rate is not None else '판정 미기록'
            rate_caption = '' if manual is not None else f' · 성공률 {score}'
            policy = summary.get('policy_checkpoint') or summary.get('policy_checkpoint_step') or '미기록'
            text = (f"[{EVAL_LABELS[summary['stage']]}] {summary.get('engine') or '—'} · 시도 {summary['attempts']} · "
                    f"성공 {summary['successes']} · 실패 {summary['failures']} · 취소 {summary['cancelled']}{rate_caption}\n"
                    f"정책 {summary.get('policy_type') or ''} {policy}")
            if summary['unscored']:
                text += f" · 판정 미기록 {summary['unscored']}"
            if manual is not None:
                text += f"\n수동 성공 {manual['successes']}/{manual['scored']} · 미채점 {manual['unscored']}"
                if manual['success_rate'] is not None:
                    text += f" · {manual['success_rate']:.1%}"
                if manual['failure_reasons']:
                    text += ' · ' + ' · '.join(f'{key} {value}' for key, value in sorted(manual['failure_reasons'].items()))
            reason_counts = summary['failure_reasons']
            if reason_counts:
                text += '\n실패 사유 · ' + ' · '.join(f'{key} {value}' for key, value in sorted(reason_counts.items()))
            if summary['unrecorded_attempts']:
                text += f" · 영상/관절 기록이 없는 시도 {summary['unrecorded_attempts']}"
            self.evaluation_summary.setText(text)
        self.filter.blockSignals(False)
        self.evaluation_summary.setVisible(bool(summary))
        for label in ('Train/Val 분할', 'LeRobot Export'):
            if label in self.buttons:
                self.buttons[label].setEnabled(not summary)

    def frame_range(self,index=None):
        index=self.table.currentRow()if index is None else index
        if not 0<=index<len(self.rows):
            raise ValueError('Episode를 선택하세요.')
        parent_low,parent_high=self.rows[index]['selection_range']
        cells=[self.table.item(index,col) for col in (2,3)]
        try:low,high=(int(cell.text() if cell is not None else '') for cell in cells)
        except ValueError:raise ValueError('시작·끝 프레임은 정수로 입력하세요.')from None
        if not parent_low<=low<high<=parent_high:
            raise ValueError(f'편집 가능한 구간은 [{parent_low}, {parent_high})이며 시작은 끝보다 작아야 합니다.')
        return low,high

    def review_range(self,index=None):
        try:
            return self.frame_range(index)
        except ValueError as error:
            self.review_error(str(error))
            return None

    def update_plot_cursor(self):
        index=self.table.currentRow()
        if index<0 or index>=len(self.rows):return
        if not (bounds:=self.review_range(index)):return
        frame=self.timeline.value()+bounds[0]-self.rows[index]['selection_range'][0]
        self.actions.set_frame(frame);payload=getattr(self,'last_review',{})
        self.trajectory.set_frame(frame,payload if payload.get('selection_id')==self.rows[index]['selection_id']else None)

    def seek(self,value):
        if self._syncing_review:return
        self.stop_playback()
        self._syncing_review=True
        self.timeline.setValue(value);self.update_clock(value)
        self._syncing_review=False;self.update_plot_cursor()
        self.review()

    def update_clock(self,value):
        index=self.table.currentRow()
        if index<0 or not self.timestamps:return
        if not (bounds:=self.review_range(index)):return
        offset=bounds[0]-self.rows[index]['selection_range'][0]
        times=self.timestamps[offset:offset+self.timeline.maximum()+1]
        if times:self.clock_label.setText(f'{times[min(value,len(times)-1)]-times[0]:.2f}s / {times[-1]-times[0]:.2f}s · {value+1} frame')

    def restart_clock(self,*_):
        self.play_start=self.timeline.value();self.elapsed.start()

    def toggle_play(self):
        if self.playing:self.stop_playback();return
        if not self.timestamps or self.plot_busy or not self.review_range():return
        if self.timeline.value()==self.timeline.maximum():self.seek(0)
        self.playing=True;self.play_button.setText('일시정지');self.restart_clock();self.play_timer.start()

    def advance(self):
        import bisect
        index=self.table.currentRow()
        if index<0 or not self.timestamps:return
        if not (bounds:=self.review_range(index)):return
        offset=bounds[0]-self.rows[index]['selection_range'][0]
        stamp=self.timestamps[offset+self.play_start]+self.elapsed.elapsed()/1000*[.25,.5,1,2][self.rate.currentIndex()]
        value=min(self.timeline.maximum(),max(0,bisect.bisect_right(self.timestamps,stamp)-1-offset))
        if value!=self.last_requested:self.reader.request(offset+value);self.last_requested=value


    def stop_playback(self):
        self.playing=False;self.play_timer.stop();self.play_button.setText('재생')

    def hideEvent(self,event):
        if self.busy and self.operation in ('eval_grid', 'target_datagen_preview'):
            self.retired_preview = True
        self.source_watch.stop();self.close_review();super().hideEvent(event)

    def showEvent(self,event):
        super().showEvent(event)
        self.source_watch.start()
        self.check_source()
        if self.source and self.rows:self.request_plot();self.review()

    def closeEvent(self,event):
        self.close_review();super().closeEvent(event)

    @staticmethod
    def file_identity(path):
        try:
            stat = Path(path).stat()
        except OSError:
            return None
        return stat.st_dev, stat.st_ino

    def check_source(self):
        if self.source and self.file_identity(self.source) != self.source_identity:
            self.datasets.clear_selection()
            self.load_source('', notice='선택한 Dataset 또는 Revision이 삭제되었습니다.')
        elif self.source and self.original_source and (
                not Path(self.original_source).exists() or any(not path.is_file() for path in self.source_files)):
            self.load_source(self.source, notice='원본 누락 또는 부분 삭제')

    def close_review(self):
        self.plot_busy=False;self.stop_playback();self.reader.close()

    def request_plot(self):
        i=self.table.currentRow()
        if i<0 or not self.source or not self.review_range(i):return
        self.plot_busy=True;self.timestamps=[];self.last_requested=None;self.last_review={}
        self.reader.select(self.source,self.rows[i]['selection_id'])

    def review_opened(self,info):
        self.plot_busy=False
        self.timestamps=info['timestamps'];data=info['plot'];self.plot_data=data;times=data['timestamps'];row={'states':data.get('states'),'state_action_comparable':data.get('state_action_comparable',False),'actions':data['targets'],'frames':data['frames'],'sample_indices':data['indices'],'timestamps':times,'duration':float(times[-1]-times[0]),'events':data['events'],'target_unit':data['target_unit'],'joint_order':data['joint_order']}
        self.actions.row=row
        scene=info.get('scene',{});self.trajectory.set_scene(scene)
        self.trajectory.row={**row,'ee':data['eef'],'object_paths':data.get('object_paths',{}),'display_frame':data['eef_frame'],'eef_unit':data['eef_unit']}if data['eef']is not None or scene else None
        self.geometry_note.setVisible(bool(info.get('scene_note')));self.geometry_note.setText('연결 가능한 원 Scene 모델이 없습니다. 영상·기록된 경로는 확인할 수 있습니다.');self.geometry_note.setToolTip(info.get('scene_note',''))
        self.trajectory.setToolTip(info.get('scene_note','')or'기록된 측정 관절·물체 자세와 원 Scene의 표시용 축약 Mesh. Physics 재실행 아님.')
        self.overview.regions=info.get('regions',{});self.overview.refresh();self.update_plot_cursor()
        target_label = '기록된 정책 출력 · 적용 명령과 별도' if data.get('target_phase') == 'policy_output_not_applied' else '기록 Target'
        self.sync_timeline_events();self.metrics.setText(target_label+' · '+data['target_unit']+' · '+str(data['frames'])+' frame'+(' · 그래프 최대512점 표본'if data['sampled']else'')+'\n'+data['event_phase'])

    def sync_timeline_events(self):
        if self.plot_data is None:return
        if not (bounds:=self.review_range()):return
        shift=bounds[0]-self.plot_data['original_range'][0]
        events={key:value-shift for key,value in self.plot_data['events'].items()if 0<=value-shift<=self.timeline.maximum()}
        self.timeline.set_events(events,self.timestamps[shift:shift+self.timeline.maximum()+1]or None)

    def review_error(self,message):
        self.plot_busy=False;self.stop_playback();self.state.setText(message)

    def review_finished(self,result):
        i=self.table.currentRow()
        if i<0 or result['selection_id']!=self.rows[i]['selection_id']:return
        if not (bounds:=self.review_range(i)):return
        value=result['original_frame']-bounds[0]
        if not 0<=value<=self.timeline.maximum():return
        self.last_review={k:v for k,v in result.items()if k!='images'};self._syncing_review=True
        self.timeline.setValue(value);self.update_clock(value);self._syncing_review=False
        self.update_plot_cursor()
        signals = result.get('signals', {})
        labels = {'states/grasp_latched': '잡기', 'states/placement': '배치', 'states/task_success': '작업 성공',
                  'obs/events/command_sent': '명령 송신'}
        values = [f"{label} {'✓' if signals[key] else '—'}" for key, label in labels.items() if key in signals]
        self.frame_signals.setText(' · '.join(values))
        self.frame_signals.setVisible(bool(values))
        if self.playing and value>=self.timeline.maximum():self.stop_playback()
        for camera,label in self.images.items():
            raw=result['images'].get(camera)
            if raw is not None:label.setPixmap(QPixmap.fromImage(ppm_image(raw)))
            else:label.clear();label.setText(camera+' · 기록된 영상 없음')

    def open_results(self):
        if self.busy or self.dirty:
            self.state.setText('편집을 저장하고 진행 중인 작업을 끝낸 뒤 결과 관리를 여세요.')
            return
        self.close_review()
        dialog = _ResultDialog(self.job.python, self.workspace, self)
        dialog.exec()
        dialog.deleteLater()
        self.check_source()
        if self.source and self.rows:
            self.request_plot()
        self.datasets.refresh()

    def perform(self,operation,**arguments):
        if self.busy:self.state.setText('현재 작업이 끝난 뒤 실행하세요');return
        self.retired_preview = False
        self.eval_panel.setEnabled(False)
        self.busy=True;self.datasets.setEnabled(operation=='curation_editor');self.revisions.setEnabled(False);self.splitter.setEnabled(False);self.quality_button.setEnabled(False);self.operation=operation;self.state.setText('Dataset 불러오는 중…'if operation=='curation_editor'else '품질 검사 중…'if operation=='quality_report'else operation+' 처리 중…');self.job.start(operation,**arguments)
    def choose_source(self):
        p=QFileDialog.getExistingDirectory(self,'Dataset 최상위 폴더 선택 · run.json 또는 meta/info.json',str(self.workspace))
        if p:self.load_source(p)
    def choose_revision(self):
        root=self.workspace/'curation'
        p,_=QFileDialog.getOpenFileName(self,'저장 Curation Revision',str(root),'JSON (*.json)')
        if p:self.load_source(p)
    def load_source(self,path,*,notice=''):
        self.load_notice=notice
        path=str(Path(path).resolve())if path else''
        if self.busy:self.pending_source=path;return
        self.close_review();self.source=None;self.original_source=None;self.original_identity=None;self.revision_record=None;self.revisions.reset();self.rows=[];self.last_review={};self.plot_data=None;self.timestamps=[];self.plot_busy=False
        self.loading=True;self.table.setRowCount(0);self.episode_list.clear();self.overview.set_rows([]);self.loading=False;self.apply_filter()
        self.show_evaluation_summary(None)
        self.eval_identity = None
        self.source_files = ()
        self.source_identity = None
        for button in self.buttons.values():button.setEnabled(False)
        self.split_provenance = None
        self.quality_button.setEnabled(False)
        self.actions.row=None;self.trajectory.row=None;self.trajectory.set_scene({});self.actions.update();self.trajectory.update()
        self.metrics.clear();self.geometry_note.hide()
        self.frame_signals.hide()
        self._syncing_review=True;self.timeline.setRange(0,0);self.timeline.set_events({});self._syncing_review=False
        self.filter.setCurrentIndex(0)
        self.episode_title.setText('Dataset을 불러오는 중…');self.task_label.setText('작업 설명 · 불러오는 중…');self.clock_label.setText('0.00s / 0.00s')
        for label in self.images.values():label.clear();label.setText('영상 없음')
        if not path:
            self.state.setText(notice or '선택할 Dataset이 없습니다.');self.episode_title.setText('Episode 없음');self.task_label.setText('작업 설명 · Dataset 없음');return
        self.source_identity = self.file_identity(path)
        self.perform('curation_editor',workspace=str(self.workspace),path=path)
    def edited(self,item=None):
        if self.loading:return
        self.dirty=True
        if item is not None and item.column()in(2,3):
            try:low,high=self.frame_range(item.row())
            except ValueError as error:self.stop_playback();self.state.setText(str(error));return
            if item.row()==self.table.currentRow():
                self._syncing_review=True;self.timeline.setRange(0,high-low-1);self._syncing_review=False
                if self.reader.context!=(self.source,self.rows[item.row()]['selection_id']) or (
                        not self.timestamps and not self.plot_busy):
                    self.request_plot()
                self.sync_timeline_events();self.seek(0)
        self.state.setText('선택 편집 중 · 새 Revision으로 저장한 뒤 Export하세요');self.refresh_list()
    def selection_changed(self):
        if self.loading:return
        index=self.table.currentRow()
        if index<0 or index>=len(self.rows):return
        self.stop_playback();self._syncing_review=True
        try:
            low,high=self.frame_range(index)
            self.timeline.setRange(0,max(0,high-low-1));self.timeline.setValue(0)
            self.episode_list.setCurrentRow(index);self.episode_title.setText(self.episode_label(index)+' · 원본 ['+str(low)+', '+str(high)+')')
        except ValueError as error:self.state.setText(str(error));return
        finally:self._syncing_review=False
        self.overview.select(index);self.last_review={};self.request_plot();self.seek(0)
    def finished(self,response):
        self.eval_panel.setEnabled(True)
        self.busy=False;self.datasets.setEnabled(True);self.revisions.setEnabled(self.source is not None);self.splitter.setEnabled(True)
        self.quality_button.setEnabled(self.source is not None)
        pending=self.pending_source;self.pending_source=None
        if self.operation == 'manual_eval_label' and response.get('ok'):
            self.label_saved.emit(response['result']['comparison_change'])
        if pending is not None and not(self.operation=='curation_editor'and response.get('ok')and response['result']['path']==pending):
            self.load_source(pending);return
        if getattr(self, 'retired_preview', False):
            self.state.setText('이전 미리보기 요청을 닫았습니다. 다시 확인하세요.')
            return
        if not response.get('ok'):
            self.stop_playback();self.state.setText(response.get('error',{}).get('message','오류'));return
        result=response['result'];self.state.setText('완료')
        if self.operation=='curation_editor':
            identity = self.file_identity(result['path'])
            if identity is None or identity != self.source_identity:
                self.datasets.clear_selection()
                self.load_source('', notice='선택한 Dataset 또는 Revision이 삭제되었습니다.')
                return
            if result.get('source_missing'):
                self.source = result['path']
                self.revision_record = result['revision']
                self.revisions.set_source(None, self.revision_record, [])
                self.state.setText(f"원본 누락 · {result['source_missing']}")
                self.episode_title.setText(f"Revision · {self.revision_record['name']}")
                self.task_label.setText(f"저장된 선택 {result['saved_selections']}개")
                return
            inspection = result['inspection']
            if (inspection.get('source_runs') and
                    inspection['source_runs'][0]['identity'] != result['original_identity']):
                self.datasets.clear_selection()
                self.load_source('', notice='조회 중 평가 원본이 변경되었습니다. 다시 열어 주세요.')
                return
            if not Path(result['original_path']).exists():
                self.load_source(result['path'])
                return
            for button in self.buttons.values():button.setEnabled(True)
            self.close_review();self.plot_data=None;self.actions.row=None;self.trajectory.row=None;self.trajectory.set_scene({});self.last_review={};self.timestamps=[]
            descriptions=result.get('task_descriptions',[]);self.task_label.setText('작업 설명 · single_task: '+' / '.join(value or'미기록'for value in descriptions));self.task_label.setToolTip('Source에서 저장한 작업 문장입니다. Export와 Merge는 Episode의 문장을 그대로 사용합니다.')
            self.source=result['path'];self.original_source=result['original_path'];self.original_identity=result['original_identity'];self.revision_record=result['revision']
            self.source_files = tuple(Path(name) for name in result.get('payloads', ()))
            self.quality_button.setEnabled(True)
            self.datasets.show_original(result['original']);self.revisions.set_source(self.original_source,self.revision_record,result['revisions'])
            self.rows=result['inspection']['episodes'];self.overview.set_rows(self.rows,result.get('task_objects',()));self.loading=True;self.table.setRowCount(len(self.rows))
            self.eval_identity = inspection.get('scope', {}).get('identity')
            self.manual_label_version = inspection.get('manual_label_version', 0)
            self.eval_scene_sha = (inspection.get('evaluation') or {}).get('scene_manifest_sha256')
            self.show_evaluation_summary(inspection.get('evaluation'))
            try:
                for i,row in enumerate(self.rows):
                    check=QTableWidgetItem();check.setFlags(Qt.ItemFlag.ItemIsEnabled|(Qt.ItemFlag.ItemIsUserCheckable if not self.source_only else Qt.ItemFlag(0)));check.setCheckState(Qt.CheckState.Checked if row['included']else Qt.CheckState.Unchecked);self.table.setItem(i,0,check)
                    label=outcome(row)+' · Env '+str(row.get('env_index','?'))
                    values=[self.episode_label(i),*row['edit_range'],row['original_frames'],label,row['edit_split']or'']
                    for j,value in enumerate(values,1):
                        item=QTableWidgetItem(str(value))
                        if j==1:item.setToolTip(f"ID {row['selection_id']}")
                        if j==2:item.setData(Qt.ItemDataRole.UserRole,row['selection_range'])
                        if j in(2,3,4):item.setToolTip(f"원본 전체: {row['original_frames']} frame · 편집 가능: [{row['selection_range'][0]}, {row['selection_range'][1]})")
                        if j in (1,4,5):item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                        self.table.setItem(i,j,item)
                self.dirty=False
            finally:self.loading=False
            self.refresh_list()
            if self.rows:
                self.table.blockSignals(True);self.table.setCurrentCell(0,1);self.table.blockSignals(False)
                self.episode_list.blockSignals(True);self.episode_list.setCurrentRow(0);self.episode_list.blockSignals(False)
                self.selection_changed()
            warnings=sum(bool(row.get('quality',{}).get('flags'))for row in self.rows)
            self.state.setText(f'{len(self.rows)} Episode · 확인 필요 {warnings} · 주의 표시는 자동 제외가 아닙니다.'+(' · '+self.load_notice if self.load_notice else''))
        elif self.operation == 'real_export_candidates':
            self.select_export_rounds(result)
        elif self.operation == 'export_real_eval':
            self.state.setText('학습용 데이터셋 저장 완료 · ' + result['path'])
        elif self.operation == 'export_expert_corrections':
            self.state.setText('교정 Dataset 발행 완료 · ' + result['path'])
            if self.isVisible() and not (self.mix_dialog and self.mix_dialog.publishing):
                self.open_mix(result['path'])
        elif self.operation == 'eval_grid':
            self.show_failure_grid(result)
        elif self.operation == 'manual_eval_label':
            self.load_source(self.source, notice='수동 판정을 저장했습니다.')
        elif self.operation in ('target_datagen_preview', 'target_datagen_draft'):
            self.show_target_plan(result)
        elif self.operation=='split':
            self.loading=True
            for role,ids in result['splits'].items():
                for i,row in enumerate(self.rows):
                    if row['selection_id'] in ids:self.table.item(i,6).setText(role)
            self.loading=False;self.edited();self.analysis_toggle.setChecked(True)
            self.split_provenance = result
            if 'lineage_groups' in result:
                self.state.setText(f"Source 계보 그룹 {result['lineage_groups']}개 · 실제 Train {result['actual_train_fraction']:.1%} · Revision 저장 대기")
            QTimer.singleShot(0,lambda:self.page_scroll.ensureWidgetVisible(self.overview.scatter,0,12))
        elif self.operation=='quality_report':
            self.show_quality_report(result)
        elif self.operation=='save_revision':
            saved=result['datasets'];summary='저장 완료 · '+' / '.join(f"{row['role']}: {row['episodes']} Episode"for row in saved)
            self.load_source(saved[0]['path'],notice=summary)
        elif self.operation=='merge':
            if self.dirty:self.state.setText('Dataset Merge 저장 완료 · '+result['path']+' · 현재 편집은 유지됩니다.')
            else:self.load_source(result['path'],notice='Dataset Merge 저장 완료 · '+result['path'])
        elif self.operation=='materialize':self.state.setText('LeRobot 저장 완료 · '+result['path'])

    def stable(self):
        if not self.source or not self.original_source or self.dirty:self.state.setText('Dataset 선택 후 변경한 선택/구간을 Revision에 저장하세요');return False
        return True
    def review(self):
        if not self.source:return
        i=self.table.currentRow()
        if i<0:self.state.setText('Episode를 선택하세요');return
        if not (bounds:=self.review_range(i)):return
        low,high=bounds
        self.last_requested=self.timeline.value();self.reader.request(low-self.rows[i]['selection_range'][0]+self.timeline.value(),manual=True)
    def save_revision(self):
        if not self.original_source or self.busy:return
        initial=self.revision_record['name']if self.revision_record else'선별'
        prompt = '같은 이름은 다음 버전으로 저장합니다. 새 이름은 r001부터 시작합니다.' if self.revision_record else '새 선별 이름을 입력하세요. 이미 저장한 이름은 사용할 수 없습니다.'
        name,ok=QInputDialog.getText(self,'Revision 저장',prompt,text=initial)
        if not ok:return
        try:
            order=[];ranges={};splits={};exclude=[]
            for i,row in enumerate(self.rows):
                id_=row['selection_id'];order.append(id_)
                ranges[id_]=list(self.frame_range(i));role=self.table.item(i,6).text().strip()
                if self.table.item(i,0).checkState()!=Qt.CheckState.Checked:
                    exclude.append(id_)
                elif role:splits.setdefault(role,[]).append(id_)
            provenance = self.split_provenance
            if provenance is not None and provenance['splits'] != splits:
                provenance = None
            self.perform('save_revision',workspace=str(self.workspace),source=self.source,name=name,
                         expected_selection=self.revision_record['identity'] if self.revision_record else None,
                         expected_original=self.original_identity,
                         order=order,exclude=exclude,frame_ranges=ranges,splits=splits,split_provenance=provenance)
        except ValueError as error:self.state.setText(str(error))
    def split(self):
        if self.stable():self.perform('split',source=self.source,train_fraction=self.train_ratio.value()/100,seed=self.split_seed.value())
    def validate_quality(self):
        if not self.busy and self.stable():
            self.perform('quality_report', source=self.source)

    def show_quality_report(self, report):
        if not hasattr(self, 'quality_dialog'):
            self.quality_dialog = QDialog(self)
            self.quality_dialog.setWindowTitle('데이터 품질 검사')
            self.quality_dialog.resize(840, 580)
            self.quality_report_text = QPlainTextEdit()
            self.quality_report_text.setReadOnly(True)
            QVBoxLayout(self.quality_dialog).addWidget(self.quality_report_text)
        self.quality_report_text.setPlainText(validation_text(report))
        self.quality_dialog.show()
        self.quality_dialog.raise_()
    def export(self):
        if not self.stable():return
        parent=QFileDialog.getExistingDirectory(self,'새 Export 출력 상위 폴더',str(self.workspace/'dataset'))
        if parent:self.perform('materialize',source=self.source,output=str(Path(parent)/numbered_path(parent,'lerobot').name))
    def open_mix(self, path=None):
        from .dataset_merge import DatasetMixDialog
        if self.mix_dialog is None:
            self.mix_dialog = DatasetMixDialog(self.job.python, self.workspace, self)
            self.mix_dialog.train_requested.connect(self.train_requested)
        if path and not self.mix_dialog.publishing:
            self.mix_dialog.add_folder(str(path))
        self.mix_dialog.show()
        self.mix_dialog.raise_()
        self.mix_dialog.activateWindow()

    def merge(self):
        if self.busy:self.state.setText('현재 작업이 끝난 뒤 실행하세요');return
        dialog=DatasetMergeDialog(self.job.python,self.workspace,self.datasets.rows,self)
        try:
            if dialog.exec()!=QDialog.DialogCode.Accepted:return
            sources=dialog.paths
        finally:
            dialog.deleteLater()
        parent=QFileDialog.getExistingDirectory(self,'새 Dataset Merge 출력 상위 폴더',str(self.workspace/'dataset'))
        if parent:self.perform('merge',sources=sources,output=str(Path(parent)/numbered_path(parent,'merged').name))


class _ResultDialog(QDialog):
    """One backend job at a time. Never abandon a rename or act on an earlier preview."""

    def __init__(self, python, workspace, parent):
        super().__init__(parent)
        self.setWindowTitle('결과 관리 · 원본과 실행 이력 보호')
        self.resize(760, 420)
        self.workspace = str(workspace)
        self.job = BackendJob(python, self)
        self.job.finished.connect(self.finished_job)
        self.pending = self.preview = None
        layout = QVBoxLayout(self)
        self.items = QComboBox()
        self.items.currentIndexChanged.connect(self.invalidate)
        layout.addWidget(self.items)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.choose = QPushButton('폴더 지정…')
        self.choose.clicked.connect(self.select_folder)
        self.check = QPushButton('참조 확인')
        self.check.clicked.connect(self.inspect)
        bar.addWidget(self.choose)
        bar.addWidget(self.check)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.actions = {}
        for key, title in [('trash','휴지통 이동'), ('restore','원위치 복원'), ('reconnect','다시 연결…')]:
            button = self.actions[key] = QPushButton(title)
            button.clicked.connect(lambda _, action=key: self.confirm(action))
            row.addWidget(button)
        self.start('result_history')

    def reject(self):
        if self.pending is None:
            super().reject()

    def invalidate(self):
        self.preview = None
        self.details.setPlainText('결과를 선택하고 참조를 확인하세요. 파일 탐색기에서 지운 원본은 복원할 수 없습니다.')
        for button in self.actions.values():
            button.setEnabled(False)

    def select_folder(self):
        path = QFileDialog.getExistingDirectory(self, '참조를 확인할 결과 또는 Scene 폴더', self.workspace)
        if path:
            self.items.addItem(path, dict(path=path, run_id=None))
            self.items.setCurrentIndex(self.items.count()-1)
            self.inspect()

    def start(self, op, **args):
        if self.pending:
            return
        self.pending = op
        self.invalidate()
        self.details.setPlainText('확인 중…')
        for widget in (self.items, self.choose, self.check):
            widget.setEnabled(False)
        self.job.start(op, workspace=self.workspace, **args)

    def inspect(self):
        row = self.items.currentData()
        if row:
            self.start('inspect_result', path=row['path'], run_id=row['run_id'])

    def finished_job(self, response):
        op, self.pending = self.pending, None
        for widget in (self.items, self.choose, self.check):
            widget.setEnabled(True)
        if not response.get('ok'):
            self.details.setPlainText(response.get('error', {}).get('message', '참조 확인 실패'))
            return
        result = response['result']
        if op == 'result_history':
            self.items.clear()
            self.items.addItem('실행 이력 선택')
            for row in result['items']:
                name = str(Path(row['path']).relative_to(self.workspace))
                self.items.addItem(f"{name} · {row['state']} · {(row['run_id'] or '')[:8]}", row)
        elif op == 'inspect_result':
            self.preview = result
            lines = [result['path'], result['state'], result.get('reason','')]
            for edge in result['references']:
                lines.append(('필수' if edge['required'] else '이력') + f" · {edge['path']} · {edge['reason']}")
            self.details.setPlainText('\n'.join(lines + ([] if result['references'] else ['확인된 참조 없음'])))
            self.actions['restore'].setText('다른 이름으로 복원…' if result.get('restore_as') else '원위치 복원')
            for key, button in self.actions.items():
                button.setEnabled(result['can_'+key])
        else:
            QMessageBox.information(self, '결과 관리', result['state'] + '\n' + result['path'])
            self.start('result_history')

    def confirm(self, action):
        view = self.preview
        if not view or not view['can_'+action]:
            return
        source = None
        if action == 'reconnect':
            source = QFileDialog.getExistingDirectory(self, '원래 위치로 되돌릴 동일 원본 폴더', self.workspace)
            if not source:
                return
        destination = Path(view['path'])
        options = {}
        if action == 'restore':
            options['run_id'] = view['run_id']
            if view.get('restore_as'):
                name, accepted = QInputDialog.getText(self, '다른 이름으로 복원', '새 폴더 이름', text=destination.name+'-restored')
                if not accepted or not name.strip() or Path(name).name != name or name.startswith('.'):
                    return
                destination = destination.with_name(name)
                options['restore_name'] = name
        message = self.actions[action].text() + '\n' + ((source + ' → ') if source else '') + str(destination)
        if QMessageBox.question(self, '대상 확인', message, QMessageBox.StandardButton.Yes |
                                QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.start('change_result', path=view['path'], expected=view['token'], action=action, source=source, **options)
