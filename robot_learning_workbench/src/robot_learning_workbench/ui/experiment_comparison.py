"""Read-only Studio view of the same comparison report produced by compare-runs."""
import json
from collections import Counter
from html import escape
from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtGui import QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSplitter,
    QStackedWidget, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .jobs import BackendJob
from .theme import COLORS


_PATH = Qt.ItemDataRole.UserRole
_VALUE = _PATH + 1
_DASH = '—'
_STAGES = {'simulation_evaluation': 'Sim 평가', 'real_evaluation': 'Real 평가',
           'offline_validation': '오프라인 검증', 'train': '모델 학습'}
_FIELDS = {'verdict_version': '판정 버전', 'execution_basis': '장치·카메라 보정', 'task': '작업 문장', 'success': '성공 조건', 'placements': '물체 배치',
           'seed': '시드', 'max_steps': '최대 스텝', 'mode': '실행 모드', 'strategy': '평가 방식',
           'max_frames': '최대 프레임', 'timeout_s': '제한 시간 (s)', 'duration_s': '실행 시간 (s)',
           'calibration': '보정', 'engine': '엔진', 'stage': '단계', 'scene': 'Scene'}
_REASONS = {**{key: name + ' 다름' for key, name in _FIELDS.items()},
            'protocol': '세부 평가 조건 다름', 'denominator': '분모 정의 다름',
            'feedback_retest': '학습에 재사용', 'no_scored_episodes': '수동 채점 없음',
            'same_evaluation': '동일 평가 기록',
            'no_attempts': '기록한 시도 없음', 'baseline_unavailable': '기준 실행 확인 불가',
            'run_unavailable': '후보 실행 확인 불가', 'evaluation_lineage_invalid': '재개 출처 손상'}
_COLUMNS = ('실행', '성공 / 분모', '미채점', '성공률', '기준 대비', '추론 p95', '성공률 비교')


def _explain(key):
    if key in _REASONS:
        return _REASONS[key]
    for suffix, description in (('_unknown', '미확인'), ('_invalid', '값 오류'), ('_conflict', '기록 충돌')):
        if key.endswith(suffix):
            field = key.removesuffix(suffix)
            return f'{_FIELDS.get(field, field)} {description}'
    return '비교 보류'


def _label(text='', style=''):
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setObjectName(style)
    return label


def _text(value):
    if value is None or value == '':
        return _DASH
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _number(value, unit='', *, signed=False):
    if value is None:
        return _DASH
    return ('+' if signed and value > 0 else '') + f'{value:.1f}' + unit


def _score(row, comparison):
    outcome, conditions = row.get('outcomes') or {}, row.get('conditions') or {}
    manual = outcome.get('manual')
    score = manual if manual is not None else outcome
    total = score.get('scored' if manual is not None else 'attempts')
    rate = score.get('success_rate')
    latency = ((row.get('performance') or {}).get('model_forward_ms') or {}).get('p95')
    base = comparison is None
    reasons = [] if base else comparison.get('incomparable_conditions', [])
    delta = None if base or not comparison['outcome_comparable'] else comparison.get('success_rate_delta_pp')
    if row.get('error'):
        status = '누락' if row.get('availability') == 'missing' else '읽기 불가'
    elif (conditions.get('protocol') or {}).get('strategy') == 'base':
        status = 'Base · 회차 채점 없음'
    elif row.get('stage') in ('train', 'offline_validation'):
        status = _STAGES[row['stage']] + ' · 참고'
    elif total == 0:
        status = '수동 채점 없음' if manual is not None else '기록한 시도 없음'
    elif base:
        status = '기준 실행'
    elif reasons:
        key = next((key for key in reasons if key != 'protocol'), reasons[0])
        status = _explain(key)
    else:
        status = '비교 가능' if delta is not None else '비교 보류'
    rate_text = _DASH if rate is None else f'{rate * 100:.1f}'.removesuffix('.0') + '%'
    return (
        (Path(row['path']).name, None),
        (f"{score['successes']} / {total}" if total else _DASH, score.get('successes')),
        (_text(score.get('unscored')) if manual is not None else _DASH, score.get('unscored')),
        (rate_text, rate), ('기준' if base else _number(delta, '%p', signed=True), delta),
        (_number(latency, ' ms'), latency), (status, None),
    )


def relabelled_selection(item, change, report):
    """Renew only the exact choice that was pinned before this label edit."""
    if (not change['after'] or item['token'] != change['before']
            or item['path'] != change['path'] or item['stage'] != 'real_evaluation'):
        return None
    for row in (report or {}).get('runs', ()):
        if row['path'] == item['path'] and (row.get('conditions') or {}).get('evaluation_identity') != change['identity']:
            return None
    return dict(item, token=change['after'])


def followup_summary(offer):
    report = offer.get('report')
    if not report:
        return '평가 비교 · ' + offer['reason']
    previous, current = report['runs']
    old = _score(previous, None)
    new = _score(current, report['comparisons'][0])
    return (f"평가 비교 · {old[0][0]} {old[1][0]} → {new[0][0]} {new[1][0]} · "
            f"{new[4][0]} · {new[6][0]}")


def _evidence(row):
    c = row.get('conditions') or {}
    perf = row.get('performance') or {}
    protocol = c.get('protocol') or {}
    outcomes = row.get('outcomes') or {}
    manual = outcomes.get('manual') or {}
    fields = {}
    if row.get('error'):
        fields['조회 상태'] = row.get('availability')
        fields['오류'] = row['error']
    if row.get('warnings'):
        fields['경고'] = '\n'.join(row['warnings'])
    fields.update({_FIELDS.get(key, key): value for key, value in protocol.items()})
    fields['단계'] = _STAGES.get(row.get('stage'), row.get('stage'))
    fields['엔진'] = c.get('engine')
    fields['Scene · Revision'] = c.get('scene_revision')
    fields['Scene'] = c.get('scene_identity')
    fields['평가 원장'] = '원장 확인 완료' if c.get('ledger') == 'verified' else None
    fields['성공률 분모'] = outcomes.get('denominator')
    if pick := outcomes.get('pick_release'):
        fields['집기 후 놓기'] = f"{pick['successes']}/{pick['measured']}회 확인 · 미확인 {pick['unknown']}회"
    if manual:
        fields['수동 판정 실패 사유'] = manual.get('failure_reasons')
    if outcomes:
        fields['실행 시도 / 실패 / 취소'] = ' / '.join(
            _text(outcomes.get(k)) for k in ('attempts', 'failures', 'cancelled'))
        fields['실행 실패 사유'] = outcomes.get('failure_reasons')
    for key, name in [('model_forward_ms', '추론'), ('control_cycle_ms', '제어 주기')]:
        dist = perf.get(key) or {}
        fields[name + ' p50 / p95 (ms) · 표본'] = (
            f"{_number(dist.get('p50'))} / {_number(dist.get('p95'))} · {_text(dist.get('samples'))}")
    fields['제어 주기 측정 범위'] = perf.get('cycle_scope')
    fields['최대 VRAM (MB)'] = _number(perf.get('peak_vram_mb'))
    fields['VRAM 측정 범위'] = perf.get('vram_scope')
    if validation := row.get('offline_validation'):
        for key in ('mae', 'rmse', 'mae_rad', 'rmse_rad', 'units', 'latency_mean_s', 'peak_rss_mib'):
            if key in validation:
                fields['검증 · ' + key] = validation[key]
    fields['정책'] = c.get('policy_type')
    fields['카메라'] = c.get('cameras')
    fields['체크포인트'] = c.get('checkpoint')
    fields['스텝'] = c.get('checkpoint_step')
    fields['체크포인트 ID'] = c.get('checkpoint_id')
    fields['연결된 학습 실행'] = row.get('training_runs')
    fields['학습 데이터 ID'] = c.get('dataset_identity')
    fields['평가 ID'] = c.get('evaluation_identity')
    fields['이어받은 평가'] = c.get('evaluation_ancestors')
    fields['학습에 사용한 평가'] = (c.get('mix') or {}).get('feedback_evaluations')
    fields['학습 이력'] = c.get('feedback_history_status')
    fields['자체 평가 재사용'] = row.get('evaluation_use')
    fields['실행 폴더'] = row['path']
    return fields


class _Cell(QTableWidgetItem):
    def __lt__(self, other):
        value, other_value = self.data(_VALUE), other.data(_VALUE)
        if value is None and other_value is None:
            return super().__lt__(other)
        return value is not None and (other_value is None or value < other_value)


class _RateBar(QStyledItemDelegate):
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        rate = index.data(_VALUE)
        if rate is None:
            return
        rect = option.rect.adjusted(10, 0, -68, 0)
        rect.setHeight(6)
        rect.moveTop(option.rect.center().y() - 3)
        painter.fillRect(rect, QColor(COLORS['raised']))
        rect.setWidth(round(rect.width() * rate))
        painter.fillRect(rect, QColor(COLORS['accent']).lighter(145))


def _table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(38)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return table


class ExperimentComparisonDialog(QDialog):
    def __init__(self, backend_python, workspace, parent):
        super().__init__(parent)
        self.setPalette(parent.palette())
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint)
        self.setWindowTitle('실험 결과 비교')
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.python, self.workspace = backend_python, str(workspace)
        self.job = self.report = None
        self.selected, self.entries = {}, {}
        self.suggested = set()
        self.extras = set()
        self.resize(min(parent.width() - 36, 1250), min(parent.height() - 200, 815))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        heading = QHBoxLayout()
        heading.addWidget(_label('실험 결과 비교', 'dashboardTitle'))
        heading.addStretch()
        self.selection_button = QPushButton('실행 선택')
        self.selection_button.clicked.connect(self._toggle_page)
        heading.addWidget(self.selection_button)
        self.refresh_button = QPushButton('새로고침')
        self.refresh_button.clicked.connect(self.refresh)
        heading.addWidget(self.refresh_button)
        close = QPushButton('닫기')
        close.clicked.connect(self.close)
        heading.addWidget(close)
        layout.addLayout(heading)
        controls = QWidget()
        controls.setObjectName('actionCard')
        bar = QHBoxLayout(controls)
        self.count = _label('', 'taskBadge')
        bar.addWidget(self.count)
        bar.addWidget(_label('기준 실행'))
        self.baseline = QComboBox()
        self.baseline.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.baseline.currentIndexChanged.connect(self._baseline_changed)
        bar.addWidget(self.baseline, 1)
        self.compare_button = QPushButton('비교')
        self.compare_button.setObjectName('primaryAction')
        self.compare_button.clicked.connect(self.compare)
        bar.addWidget(self.compare_button)
        layout.addWidget(controls)
        self.status = _label('', 'mutedLabel')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self._build_choices()
        self._build_report()
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self._sync_controls()

    def _build_choices(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('실행 이름 또는 경로 검색')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        filters.addWidget(self.search, 1)
        self.stage = QComboBox()
        self.stage.addItem('모든 단계')
        for key, label in _STAGES.items():
            self.stage.addItem(label, key)
        self.stage.currentIndexChanged.connect(self._filter)
        filters.addWidget(self.stage)
        self.add_button = QPushButton('폴더 추가…')
        self.add_button.clicked.connect(self._add_folder)
        filters.addWidget(self.add_button)
        layout.addLayout(filters)
        self.choices = QListWidget()
        self.choices.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.choices.itemChanged.connect(self._check)
        layout.addWidget(self.choices)
        layout.addWidget(_label('Space로 선택 · Ctrl+C로 경로 복사 · 검색에서 숨긴 실행도 선택에 포함됩니다.', 'mutedLabel'))
        self.pages.addWidget(page)
        self._copy_shortcut(self.choices)

    def _build_report(self):
        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        top = QWidget()
        box = QVBoxLayout(top)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.pinned, self.table = _table(_COLUMNS), _table(_COLUMNS)
        for table in (self.pinned, self.table):
            table.setWordWrap(False)
            table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
            table.setItemDelegateForColumn(3, _RateBar(table))
            for i, width in enumerate((0, 110, 80, 155, 110, 110, 190)):
                if width:
                    table.horizontalHeader().setSectionResizeMode(i, QHeaderView.ResizeMode.Fixed)
                    table.setColumnWidth(i, width)
            box.addWidget(table)
            self._copy_shortcut(table)
        self.pinned.setFixedHeight(76)
        self.pinned.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.pinned.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.horizontalHeader().hide()
        self.pinned.horizontalHeader().setSectionsClickable(True)
        self.pinned.horizontalHeader().sectionClicked.connect(self._sort)
        self.table.currentCellChanged.connect(self._detail)
        box.addWidget(_label('Sim은 전체 시도, Real은 수동 채점 회차 기준입니다.  — 는 미측정 또는 비교 보류를 뜻합니다.', 'mutedLabel'))
        split.addWidget(top)
        bottom = QWidget()
        box = QVBoxLayout(bottom)
        box.setContentsMargins(0, 5, 0, 0)
        self.reason = _label('', 'sectionTitle')
        self.reason.setWordWrap(True)
        box.addWidget(self.reason)
        self.reason_codes = _label('', 'mutedLabel')
        self.reason_codes.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.reason_codes.setWordWrap(True)
        box.addWidget(self.reason_codes)
        self.details = _table(('항목', '기준 실행', '선택 실행'))
        self.details.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.details.setColumnWidth(0, 205)
        self.details.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.details.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        box.addWidget(self.details)
        split.addWidget(bottom)
        split.setSizes([270, 255])
        self.pages.addWidget(split)

    def _copy_shortcut(self, view):
        shortcut = QShortcut(QKeySequence.StandardKey.Copy, view)
        shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)

        def copy():
            item = view.currentItem()
            if item and item.data(_PATH):
                QApplication.clipboard().setText(item.data(_PATH))

        shortcut.activated.connect(copy)

    def _retire(self):
        if self.job is not None:
            job, self.job = self.job, None
            job.retire()

    def done(self, result):
        self._retire()
        super().done(result)

    def _request(self, operation, receive, **args):
        self._retire()
        job = self.job = BackendJob(self.python, self)
        self.choices.setEnabled(operation != 'comparison_choices')
        self.baseline.setEnabled(operation != 'comparison_choices')
        self._sync_controls()

        def finished(reply):
            if self.job is not job:
                return
            self.job = None
            job.deleteLater()
            self.choices.setEnabled(True)
            self.baseline.setEnabled(True)
            try:
                if not reply.get('ok'):
                    raise ValueError(reply.get('error', {}).get('message', '잘못된 응답'))
                receive(reply['result'])
            except (AttributeError, KeyError, TypeError, ValueError, IndexError) as error:
                self._clear_report()
                self.status.setText('조회 실패 · ' + str(error)[:250])
            self._sync_controls()

        job.finished.connect(finished)
        try:
            job.start(operation, **args)
        except (RuntimeError, OSError, ValueError) as error:
            finished({'ok': False, 'error': {'message': str(error)}})

    def _sync_controls(self):
        self.count.setText(f'{len(self.selected)}개 선택')
        self.compare_button.setEnabled(self.job is None and len(self.selected) >= 2 and bool(self.baseline.currentData()))
        self.refresh_button.setEnabled(self.job is None)
        self.add_button.setEnabled(self.job is None)
        self.selection_button.setVisible(self.report is not None)
        self.selection_button.setText('실행 선택' if self.pages.currentIndex() else '결과 보기')

    def _clear_report(self):
        self.report = None
        self.rows, self.pairs = {}, {}
        self.pages.setCurrentIndex(0)
        self.table.setRowCount(0)
        self.pinned.setRowCount(0)
        self.details.setRowCount(0)
        self.reason.clear()
        self.reason_codes.clear()

    def _toggle_page(self):
        self.pages.setCurrentIndex(1 - self.pages.currentIndex())
        self._sync_controls()

    def _add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, '실험 실행 폴더 추가', self.workspace)
        if folder:
            self.extras.add(folder)
            self.search.clear()
            self.stage.setCurrentIndex(0)
            self.refresh()

    def refresh(self):
        self._clear_report()
        self.status.setText('저장된 실행을 찾고 있습니다…')
        self._request('comparison_choices', self._loaded, workspace=self.workspace, extra_paths=sorted(self.extras))

    def _loaded(self, response):
        self.entries = {row['path']: row for row in response['items']}
        self._populate()
        self._hint()

    def _hint(self):
        if not self.choices.count():
            text = '비교할 실행이 없습니다. 폴더 추가에서 저장된 평가·학습·검증 폴더를 선택하세요.'
        elif any(self._stale(path) for path in self.selected):
            text = '누락되거나 교체된 선택이 있습니다. 새 결과를 사용하려면 해당 선택을 해제하고 다시 고르세요.'
        elif len(self.selected) < 2:
            text = '실행을 두 개 이상 선택하세요. 목록에 없는 실행은 폴더 추가로 불러올 수 있습니다.'
        else:
            text = '기준 실행을 선택하고 비교를 누르세요. 결과는 읽기 전용으로 열립니다.'
        self.status.setText(text)

    def _stale(self, path):
        return path not in self.entries or self.selected[path]['token'] != self.entries[path]['token']

    def _populate(self):
        with QSignalBlocker(self.choices):
            self.choices.clear()
            for path, row in {**self.entries, **self.selected}.items():
                selected = path in self.selected
                name = _STAGES.get(row.get('stage'), '외부')
                if path in self.suggested:
                    name = '기준 후보 · ' + name
                if selected and self._stale(path):
                    name = '누락 또는 교체'
                item = QListWidgetItem(f'{name}    {Path(path).name}     ·     {path}')
                item.setToolTip(escape(path))
                item.setData(_PATH, path)
                item.setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
                self.choices.addItem(item)
        self._filter()

    def _filter(self):
        text, stage = self.search.text().casefold(), self.stage.currentData()
        for i in range(self.choices.count()):
            item = self.choices.item(i)
            path = item.data(_PATH)
            row = self.selected.get(path) or self.entries[path]
            item.setHidden(text not in path.casefold() or bool(stage and row.get('stage') != stage))

    def _check(self, item):
        path = item.data(_PATH)
        self._retire()
        self._clear_report()
        if item.checkState() == Qt.CheckState.Checked:
            self.selected[path] = self.entries[path]
        else:
            stale = self._stale(path)
            self.selected.pop(path)
            if stale:
                self._populate()
        self._sync_baseline(self.baseline.currentData())

    def _sync_baseline(self, current):
        with QSignalBlocker(self.baseline):
            self.baseline.clear()
            self.baseline.addItem('기준 실행 선택')
            for key in self.selected:
                title = self.baseline.fontMetrics().elidedText(
                    f'{Path(key).name}   ·   {key}', Qt.TextElideMode.ElideMiddle, max(180, self.baseline.width() - 48))
                self.baseline.addItem(title, key)
                self.baseline.setItemData(self.baseline.count() - 1, escape(key), Qt.ItemDataRole.ToolTipRole)
            if current in self.selected:
                self.baseline.setCurrentIndex(self.baseline.findData(current))
        self.baseline.setToolTip(escape(self.baseline.currentData() or ''))
        self._sync_controls()
        self._hint()

    def chosen_baseline(self):
        return self.selected.get(self.baseline.currentData())

    def refresh_label(self, change):
        path = change['path']
        item = self.selected.get(path) or self.entries.get(path)
        if not item:
            return
        fresh = relabelled_selection(item, change, self.report)
        if not fresh:
            self.refresh()
            return
        self.entries[path] = fresh
        if path in self.selected:
            self.selected[path] = fresh
            if not self.choices.isEnabled():
                self.refresh()
                return
            self._retire()
            self._clear_report()
            self._sync_controls()
            self._hint()
            self.compare()

    def use_followup(self, offer):
        """Refresh seals when opening a background comparison, retaining manual selections."""
        self._retire()
        self._clear_report()
        current = offer['current']
        candidates = {row['path']: row for row in offer['candidates']}
        self.suggested = set(candidates) if offer.get('status') in ('choose', 'compared') else set()
        self.extras.update([*candidates, current['path']])
        self.selected.setdefault(current['path'], current)
        for item in offer.get('evidence', []):
            self.selected.setdefault(item['path'], item)
            self.extras.add(item['path'])
        baseline = self.baseline.currentData() or (offer.get('report') or {}).get('baseline')
        if baseline in candidates:
            self.selected.setdefault(baseline, candidates[baseline])

        def loaded(response):
            self._loaded(response)
            self._sync_baseline(baseline)
            if not any(self._stale(path) for path in self.selected):
                if self.compare_button.isEnabled():
                    self.compare()
                else:
                    self.status.setText(offer['reason'])

        self.status.setText('저장된 평가를 다시 확인하고 있습니다…')
        self._request('comparison_choices', loaded, workspace=self.workspace, extra_paths=sorted(self.extras))

    def _baseline_changed(self):
        pending = self.report is not None or self.job is not None
        self.baseline.setToolTip(escape(self.baseline.currentData() or ''))
        self._retire()
        self._clear_report()
        self._sync_controls()
        if pending and self.compare_button.isEnabled():
            self.compare()
        else:
            self._hint()

    def compare(self):
        if not self.compare_button.isEnabled():
            return
        self._clear_report()
        self.status.setText('평가 기록과 비교 조건을 확인하고 있습니다…')
        self._request('compare_runs', self._render, items=list(self.selected.values()),
                      baseline=self.baseline.currentData())

    def _fill(self, table, index, row, comparison):
        path = row['path']
        for column, (text, value) in enumerate(_score(row, comparison)):
            if column == 0 and text in self.duplicate_names:
                text += '   ·   ' + str(Path(path).parent)
            item = _Cell(text)
            item.setData(_PATH, path)
            item.setData(_VALUE, value)
            item.setToolTip(escape(path if column == 0 else text))
            if column in (1, 2, 4, 5):
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            elif column == 3:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if column == 6 and row.get('error'):
                item.setForeground(QColor(COLORS['danger']))
            elif column == 6 and (comparison is None or comparison['outcome_comparable']):
                item.setForeground(QColor(COLORS['accent']).lighter(150))
            elif column == 4 and value:
                item.setForeground(QColor(COLORS['accent']).lighter(150) if value > 0 else QColor(COLORS['danger']))
            table.setItem(index, column, item)

    def _render(self, report):
        baseline = report['baseline']
        rows = {row['path']: row for row in report['runs']}
        pairs = {pair['run']: pair for pair in report['comparisons']}
        if (baseline != self.baseline.currentData() or rows.keys() != self.selected.keys()
                or pairs.keys() != rows.keys() - {baseline}):
            raise ValueError('선택한 실행과 응답이 다릅니다. 다시 비교하세요.')
        names = Counter(Path(path).name for path in rows)
        self.duplicate_names = {name for name, count in names.items() if count > 1}
        self.pinned.setRowCount(1)
        self._fill(self.pinned, 0, rows[baseline], None)
        self.pinned.horizontalHeader().setSortIndicatorShown(False)
        self.table.setRowCount(len(pairs))
        for i, path in enumerate(pairs):
            self._fill(self.table, i, rows[path], pairs[path])
        self.report, self.rows, self.pairs = report, rows, pairs
        self.pages.setCurrentIndex(1)
        self.status.setText('후보 행을 선택해 근거를 확인하세요. 기준 대비 차이는 퍼센트포인트(%p)입니다. '
                            'unknown과 undetermined는 독립성이 확인됐다는 뜻이 아닙니다.')
        self.table.setCurrentCell(0, 0)
        self.table.setFocus()

    def _sort(self, index):
        header = self.pinned.horizontalHeader()
        order = Qt.SortOrder.AscendingOrder
        if (header.isSortIndicatorShown() and header.sortIndicatorSection() == index
                and header.sortIndicatorOrder() == order):
            order = Qt.SortOrder.DescendingOrder
        header.setSortIndicator(index, order)
        header.setSortIndicatorShown(True)
        self.table.sortItems(index, order)
        self._detail()

    def _detail(self):
        if not self.report or self.table.currentRow() < 0:
            return
        path = self.table.item(self.table.currentRow(), 0).data(_PATH)
        baseline = self.rows[self.report['baseline']]
        candidate, pair = self.rows[path], self.pairs[path]
        reasons = pair['incomparable_conditions']
        if 'feedback_retest' in reasons:
            message = '학습에 재사용 · 두 모델 중 하나가 비교 대상 평가 데이터를 학습에 사용했습니다.'
        elif reasons:
            message = '비교 보류 · ' + ' · '.join(dict.fromkeys(_explain(key) for key in reasons))
        else:
            message = '기준 대비 ' + _score(candidate, pair)[4][0]
        if counts := pair.get('research_counts'):
            values = [f"{key} {score['successes']}/{score['attempts']} ({score['success_rate']:.1%})"
                      for key, score in counts.items()]
            message += '\n연구용 조건별 성공 횟수 · ' + ' · '.join(values)
        self.reason.setText(message)
        self.reason_codes.setText(' · '.join(reasons))
        self.reason_codes.setVisible(bool(reasons))
        left, right = _evidence(baseline), _evidence(candidate)
        values = [('실행', Path(baseline['path']).name, Path(path).name)]
        for field in dict.fromkeys([*left, *right]):
            values.append((field, left.get(field), right.get(field)))
        for key, title in [('model_forward_p50_delta_ms', '추론 p50 차이 (ms)'),
                           ('model_forward_p95_delta_ms', '추론 p95 차이 (ms)'),
                           ('control_cycle_p95_delta_ms', '제어 주기 p95 차이 (ms)'),
                           ('peak_vram_delta_mb', 'VRAM 차이 (MB)')]:
            values.append((title, None, _number(pair.get(key), signed=True)))
        self.details.setRowCount(len(values))
        for i, cells in enumerate(values):
            for j, value in enumerate(cells):
                text = _text(value)
                item = QTableWidgetItem(text)
                item.setToolTip(escape(text))
                self.details.setItem(i, j, item)
        self.details.resizeRowsToContents()
        self.details.scrollToTop()
