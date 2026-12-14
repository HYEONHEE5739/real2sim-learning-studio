"""Read-only pose recording and review of independent Sim / Real correction attempts."""
from hashlib import sha256
from math import degrees
import json
from pathlib import Path
import time

from PyQt6.QtCore import QProcess, QSignalBlocker, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QGroupBox, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from .builder_facade import CATALOG_ERRORS, catalog_mapping, image_account_panel
from .jobs import BackendJob
from .paths import save_session_recipe
from .session_client import SessionClient
from .view import CameraView, LiveCameraView, ppm_image

_ATTEMPT_STATUS = {
    'preview': '전송 전', 'running': '분석 중', 'completed': '분석 완료', 'failed': '실패',
    'interrupted': '중단됨', 'cancelled': '취소', 'published': '발행 완료', 'damaged': '손상',
}


def _label(text='', style='mutedLabel'):
    label = QLabel(text)
    label.setObjectName(style)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _button(layout, text, slot, style=''):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setObjectName(style)
    button.clicked.connect(slot)
    layout.addWidget(button)
    return button


def _calibration(ref):
    if isinstance(ref, dict):
        return f"{ref.get('set_id', '—')} / {ref.get('revision', '—')}"
    return str(ref or '—')


def _choices(rows, selected, project):
    rows = [row for row in rows if row.get('valid') and 'mujoco' in row['engines']]
    index = next((i for i, row in enumerate(rows) if row['scene'] == selected), -1)
    if not selected and project:
        index = next((i for i, row in enumerate(rows) if row['project'] == project
                      and row['revision'] == row.get('last_registered')), -1)
    return rows, index


def _set_scenes(combo, rows, index):
    with QSignalBlocker(combo):
        combo.clear()
        for row in rows:
            combo.addItem(f"{row['name']}  ·  {row['revision']}", row)
        combo.setCurrentIndex(index)
        combo.setPlaceholderText('프로젝트와 Scene 버전 선택' if rows else '등록된 MuJoCo Pose Scene 없음')


class RecordingDialog(QDialog):
    """The paired session is the sole owner of connections, frames and video files."""
    saved = pyqtSignal(str, str)

    def __init__(self, review):
        super().__init__(review)
        self.review = review
        self.workspace = review.workspace
        self.setWindowTitle('Real / Sim 녹화')
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(1180, 760)
        self.client = SessionClient(review.python, review.modules, self)
        self.client.frame_pair.connect(self.frame_pair)
        self.client.progress.connect(self.progress)
        self.client.received.connect(self.event_received)
        self.client.error.connect(self.error)
        self.client.terminal.connect(self.ended)
        self.pending_close = False
        self.path = self.failure = self.pending_start = None
        self.recording = False
        self.last_frame = -1
        self.stale = QTimer(self)
        self.stale.setSingleShot(True)
        self.stale.timeout.connect(self.frozen)
        layout = QVBoxLayout(self)
        title = QHBoxLayout()
        layout.addLayout(title)
        title.addWidget(_label('Real / Sim 녹화', 'dashboardTitle'), 1)
        title.addWidget(QLabel('Follower 읽기 전용   ·   목표 명령 없음   ·   오차 보정 미적용'))
        inputs = QHBoxLayout()
        layout.addLayout(inputs)
        self.scene = QComboBox()
        self.configuration = QComboBox()
        inputs.addWidget(QLabel('Scene / Revision'))
        inputs.addWidget(self.scene, 3)
        inputs.addWidget(QLabel('장치 설정'))
        inputs.addWidget(self.configuration, 2)
        self.connect_button = _button(inputs, '연결 · 미리보기', self.connect_session)
        self.detail = _label()
        self.location = _label()
        layout.addWidget(self.detail)
        layout.addWidget(self.location)
        panes = QHBoxLayout()
        panes.setSpacing(6)
        layout.addLayout(panes, 1)
        self.views = [LiveCameraView('연결 대기', title=title) for title in ('REAL · Side', 'SIM · Side')]
        for view in self.views:
            panes.addWidget(view, 1)
        self.summary = _label('경과 —   ·   저장 —   ·   FPS —   ·   관절 시차 —   ·   누락 —')
        self.angles = _label('관절 측정 대기')
        self.status = _label('선택한 Scene과 카메라 위치·렌즈를 확인한 뒤 연결하세요.', 'settingsHeading')
        for label in (self.summary, self.angles, self.status):
            layout.addWidget(label)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.cancel_button = _button(actions, '닫기', self.close, 'ghostAction')
        actions.addStretch()
        self.start_button = _button(actions, '녹화 시작', self.start_recording, 'primaryAction')
        self.finish_button = _button(actions, '종료 · 저장', self.finish_recording, 'stopAction')
        self.scene.currentIndexChanged.connect(self.selected)
        self.configuration.currentIndexChanged.connect(self.selected)
        from ..robot.registration import catalog_configurations
        for path, _ in catalog_configurations(self.workspace, check_inputs=False):
            self.configuration.addItem(path.parent.name, str(path))
        self.configuration.setPlaceholderText('Follower 보정본 선택')
        self.configuration.setCurrentIndex(self.configuration.findData(review.selected_configuration()))
        self.set_scenes()

    def set_scenes(self):
        if self.client.active():
            return
        combo = self.review.scene
        rows = [combo.itemData(i) for i in range(combo.count())]
        _set_scenes(self.scene, rows, combo.currentIndex())
        self.selected()

    def selected(self):
        config = self.configuration.currentData()
        data = catalog_mapping(Path(config)) if config else {}
        inputs = data.get('inputs') if isinstance(data.get('inputs'), dict) else {}
        self.detail.setText(f"Follower 보정본   {_calibration(data.get('calibration_set'))}     ·     "
                            f"Side 카메라   {inputs.get('camera_config', '미지정')}")
        self.location.setText('저장 위치   ' + str(self.workspace/'calibration'))
        self.buttons()

    def buttons(self):
        active = self.client.active()
        for widget in (self.scene, self.configuration):
            widget.setEnabled(not active)
        self.connect_button.setEnabled(bool(not active and self.scene.currentData() and self.configuration.currentData()))
        ready = self.client.running and not self.client.cancel_requested
        self.start_button.setEnabled(ready and self.stale.isActive() and not self.pending_start and not self.recording)
        self.finish_button.setEnabled(ready and self.recording)
        self.cancel_button.setText('취소 · 연결 종료' if active else '닫기')
        self.cancel_button.setEnabled(not (active and self.client.cancel_requested))

    def connect_session(self):
        if self.client.active():
            return
        try:
            row = self.scene.currentData()
            config = Path(self.configuration.currentData())
            data = catalog_mapping(config)
            keys = ('robot_model', 'source_robot_model', 'device_profile', 'calibration_profile', 'camera_config')
            inputs = {k: str((config.parent/data['inputs'][k]).resolve()) for k in keys if k in data['inputs']}
            if not data.get('calibration_set') or 'calibration_profile' not in inputs:
                raise ValueError('관절 보정에서 Follower 영점·범위와 그리퍼 각도를 먼저 저장하세요.')
            inputs.update(configuration=str(config), project=row['project'], scene=row['scene'],
                          engine_config=str(Path(row['project'])/row['engine_config']['mujoco']))
            if QMessageBox.question(
                self, '수동 관측 확인',
                f"{self.scene.currentText()}\n{self.detail.text()}\n"
                '팔을 안전하게 지지하고 Follower 토크가 꺼진 정지 상태이며 카메라 위치와 렌즈가 일치합니까?\n'
                '연결 후 녹화 시작을 누르기 전까지 영상은 저장하지 않습니다.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            ) != QMessageBox.StandardButton.Yes:
                return
            if self.pending_close or self.review.conflict():
                raise ValueError('다른 작업을 마친 뒤 연결하세요.')
            if catalog_mapping(config) != data:
                raise ValueError('연결 전 장치 구성이 바뀌었습니다. 다시 선택하세요.')
            recipe = dict(schema_version=1, stage='paired_session', engine='mujoco',
                          inputs=inputs, execution=dict(device_source='hardware'))
            self.path = save_session_recipe(self.workspace/'calibration', 'p2', recipe)
            self.location.setText('저장 위치   ' + str(self.path.with_suffix('')))
            self.last_frame = -1
            self.failure = self.pending_start = None
            self.recording = False
            self.summary.clear()
            self.angles.clear()
            for view in self.views:
                view.clear()
            self.status.setText('연결 중 · 첫 관절 측정과 두 영상을 기다립니다.')
            self.client.connect_session(self.path)
        except (*CATALOG_ERRORS, RuntimeError) as error:
            self.status.setText(str(error))
        self.buttons()

    def frame_pair(self, run_id, index, real, sim):
        if (not self.client.running or self.client.cancel_requested
                or run_id != (self.client.handle or {}).get('run_id') or index <= self.last_frame):
            return
        images = [ppm_image(raw) for raw in (real, sim)]
        if any(image.isNull() for image in images) or images[0].size() != images[1].size():
            return
        for view, image in zip(self.views, images):
            view.setPixmap(QPixmap.fromImage(image))
            view.set_camera_status(f'{view.title} · #{index}')
        self.last_frame = index
        self.stale.start(1500)
        if not self.failure and not self.pending_start:
            self.status.setText('● 녹화 중 · 여러 자세를 보여 주세요. 마지막 구간은 독립 검증에 사용됩니다.'
                                if self.recording else '미리보기 · 영상 저장 전')
        self.buttons()

    def frozen(self):
        for view in self.views:
            view.set_camera_status(view.title + ' · 정지')
        if self.client.running and not self.failure:
            self.status.setText('미리보기 정지 · 새 영상 쌍 대기')
        self.buttons()

    def progress(self, progress):
        if not self.path or progress.get('session_id') != self.path.stem:
            return
        self.recording = bool(progress['recording'])
        if self.recording:
            self.pending_start = None
        self.summary.setText(f"경과 {progress['elapsed_s']:.1f}초    ·    저장 {progress['p2_frames']}쌍"
                             f"    ·    {progress['fps']:.1f} FPS    ·    관절 시차 {progress['skew_ms']:.1f} ms"
                             f"    ·    누락 {progress['dropped']}쌍")
        q = '   /   '.join(f'{v:+.1f}°' for v in map(degrees, progress['q']))
        self.angles.setText('Pan / Lift / Elbow / Flex / Roll / Gripper     ' + q)
        self.buttons()

    def event_received(self, event):
        payload = event.get('payload', {})
        if event['kind'] == 'error':
            self.error(payload.get('message') or str(payload))
        elif event['kind'] == 'command_ack' and payload.get('status') == 'rejected':
            if payload.get('command_id') == self.pending_start:
                self.pending_start = None
            self.status.setText(str(payload.get('reason') or '명령 거부'))
            self.buttons()

    def start_recording(self):
        if not self.start_button.isEnabled():
            return
        try:
            self.pending_start = self.client.send('session_record_start')
            self.status.setText('녹화 요청 중 · 첫 저장 쌍 대기')
        except (*CATALOG_ERRORS, RuntimeError) as error:
            self.status.setText(str(error))
        self.buttons()

    def finish_recording(self):
        if self.finish_button.isEnabled():
            self.status.setText('종료 중 · 두 영상 디코딩과 관절 기록을 검증합니다.')
            self.client.finish()
            self.buttons()

    def error(self, message):
        if not self.failure:
            self.failure = message
        self.status.setText(self.failure)

    def ended(self, status):
        self.stale.stop()
        self.frozen()
        self.recording = False
        self.pending_start = None
        if status == 'completed' and self.path:
            folder = self.path.with_suffix('')
            try:
                raw = (folder/'session-report.json').read_bytes()
                report = json.loads(raw)
                if (report.get('session_id') != folder.name or report.get('status') != 'completed'
                        or report.get('schema') != 'p2-video/1'):
                    raise ValueError('종료한 녹화와 최종 저장 기록이 일치하지 않습니다.')
                self.saved.emit(str(folder), sha256(raw).hexdigest())
                self.accept()
                return
            except CATALOG_ERRORS as error:
                self.error(str(error))
        handle = self.client.handle or {}
        self.status.setText(f"{self.failure or '녹화가 종료되었습니다.'} · 저장 미완료 · {handle.get('run_dir', '')}")
        self.buttons()
        if self.pending_close:
            self.close()

    def reject(self):
        self.close()

    def closeEvent(self, event):
        self.pending_close = True
        if self.client.active():
            self.client.cancel()
            self.buttons()
            event.ignore()
            return
        self.stale.stop()
        self.client.timer.stop()
        self.done(QDialog.DialogCode.Rejected)
        event.accept()


class CalibrationReviewPage(QWidget):
    """Own the chosen recording and attempt. Only explicit approval can publish."""
    profile_saved = pyqtSignal(object)

    def __init__(self, python, modules, workspace, parent=None):
        super().__init__(parent)
        self.python = python
        self.modules = modules
        self.workspace = Path(workspace).resolve()
        self.owner = parent
        self.recorder = self.job = self.cancel_job = self.operation = None
        self.readers = {}
        self.rows = []
        self.restoring = None
        self.known_scene = None
        self.stop_requested = None
        self.started = None
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.update_progress)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        selection = QHBoxLayout()
        layout.addLayout(selection)
        selection.addWidget(QLabel('프로젝트 / Scene 버전'))
        self.scene = QComboBox()
        self.scene.setPlaceholderText('프로젝트와 Scene 버전 선택')
        selection.addWidget(self.scene, 1)
        self.reload = _button(selection, '목록 새로고침', self.refresh)
        self.video = _button(selection, 'Real / Sim 녹화', self.open_recorder, 'primaryAction')
        self.selection_info = _label()
        layout.addWidget(self.selection_info)
        body = QHBoxLayout()
        layout.addLayout(body, 1)

        recordings = QGroupBox('녹화 기록')
        body.addWidget(recordings, 4)
        left = QVBoxLayout(recordings)
        self.history = QListWidget()
        self.history.setIconSize(QSize(88, 66))
        self.history.setSpacing(3)
        self.history.setWordWrap(True)
        left.addWidget(self.history, 1)
        self.details = _label()
        left.addWidget(self.details)
        source_actions = QHBoxLayout()
        left.addLayout(source_actions)
        self.real = _button(source_actions, 'REAL 재생', lambda: self.open_source('side.mp4'))
        self.sim = _button(source_actions, 'SIM 재생', lambda: self.open_source('sim_side.mp4'))
        self.folder = _button(source_actions, '녹화 폴더', self.open_source)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        panel = QWidget()
        scroll.setWidget(panel)
        body.addWidget(scroll, 6)
        right = QVBoxLayout(panel)
        right.setContentsMargins(0, 0, 0, 0)
        self.account = image_account_panel(panel)
        right.addWidget(self.account)
        analysis = QGroupBox('분석 기록')
        right.addWidget(analysis)
        actions = QVBoxLayout(analysis)
        self.attempt = QComboBox()
        self.attempt.setPlaceholderText('아직 분석하지 않았습니다.')
        actions.addWidget(self.attempt)
        row = QHBoxLayout()
        actions.addLayout(row)
        self.analyze = _button(row, '새 분석', lambda: self.prepare(False), 'primaryAction')
        self.resume = _button(row, '이어서 실행', lambda: self.prepare(True))
        self.stop = _button(row, '중단', self.cancel_analysis, 'stopAction')
        self.stage = _label()
        actions.addWidget(self.stage)
        review = QGroupBox('결과 검토')
        right.addWidget(review, 1)
        result = QVBoxLayout(review)
        self.result = _label('', 'sectionTitle')
        result.addWidget(self.result)
        self.preview = CameraView(minimum=(120, 110))
        result.addWidget(self.preview, 1)
        links = QHBoxLayout()
        result.addLayout(links)
        self.image = _button(links, '결과 이미지', self.open_image)
        self.log = _button(links, '실행 로그 / 검토 사항', self.open_log)
        self.html = _button(links, 'HTML 근거', self.open_report)
        self.html.setToolTip('근거를 브라우저에서 엽니다. 누락된 보고서는 로컬 자료로 다시 만듭니다.')
        self.output = _button(links, '결과 폴더', self.open_result)
        self.approve = _button(result, '시각 보정 검토 · 새 Revision 발행', self.publish, 'primaryAction')
        self.status = _label('새 분석 전에는 사용량 새로고침으로 모델을 확인하세요. 독립 검증 영상은 외부로 전송하지 않습니다.', 'taskBadge')
        layout.addWidget(self.status)

        self.account.changed.connect(self.buttons)
        self.scene.currentIndexChanged.connect(self.filter_recordings)
        self.history.currentRowChanged.connect(self.select_recording)
        self.attempt.currentIndexChanged.connect(self.select_attempt)
        self.select_recording()

    def selected_configuration(self):
        source = getattr(self.owner, 'configuration', None)
        return source.currentData() if source else None

    def active(self):
        return bool(self.job or self.cancel_job or self.account.busy() or
                    (self.recorder and self.recorder.client.active()))

    def conflict(self):
        window = self.window()
        pages = [*getattr(window, 'sessions', {}).values(), *getattr(window, 'workflows', {}).values()]
        return (getattr(window, 'closing', False) or any(page.active() for page in pages if page is not self.owner)
                or (self.owner is not None and self.owner.client.active()))

    def cancel_run(self):
        if self.recorder:
            self.recorder.close()
        if self.account.auth_process.state() != QProcess.ProcessState.NotRunning:
            self.account.pending_close = True
            self.account.auth_process.terminate()
        self.cancel_analysis()

    def stop_timers(self):
        self.timer.stop()
        for job in self.readers.values():
            job.retire()
        self.readers.clear()
        self.account.log_dialog.close()
        if self.recorder:
            self.recorder.close()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.active():
            self.refresh()

    def read(self, operation, receive):
        previous = self.readers.pop(operation, None)
        if previous:
            previous.retire()
        job = self.readers[operation] = BackendJob(self.python, self)

        def finished(response):
            if self.readers.get(operation) is not job:
                return
            self.readers.pop(operation)
            job.deleteLater()
            if getattr(self.window(), 'closing', False):
                return
            if response.get('ok'):
                receive(response['result'])
            else:
                self.status.setText(response.get('error', {}).get('message', '기록 조회 실패'))
            self.buttons()

        job.finished.connect(finished)
        job.start(operation, workspace=str(self.workspace))

    def refresh(self):
        if self.job or getattr(self.window(), 'closing', False):
            return
        self.read('session_execution_scenes', self.scenes_loaded)
        self.read('session_p2_history', self.history_loaded)

    def scenes_loaded(self, result):
        project = getattr(self.owner, 'project', None)
        rows, index = _choices(result['scenes'], self.known_scene, project.currentData() if project else None)
        _set_scenes(self.scene, rows, index)
        if self.recorder:
            self.recorder.set_scenes()
        self.filter_recordings()

    def history_loaded(self, result):
        self.rows = result['recordings']
        self.filter_recordings()

    def filter_recordings(self):
        scene = self.scene.currentData() or {}
        self.known_scene = scene.get('scene') or self.known_scene
        target = self.restoring
        if not target and self.recording:
            target = (self.recording.get('folder'), self.recording.get('report_sha256'))
        selected = -1
        with QSignalBlocker(self.history):
            self.history.clear()
            for record in self.rows:
                if scene and record.get('scene') and record['scene'] != scene['scene']:
                    continue
                folder = Path(record['folder'])
                status = {'complete': '완료', 'incomplete': '미완료', 'damaged': '손상'}.get(record.get('status'), '확인 필요')
                label = (f"{folder.name}   ·   {status}\n"
                         f"{record.get('date', '')}   ·   {record.get('seconds') or 0:.1f}초   ·   "
                         f"{record.get('frame_count', 0)}쌍\n{record.get('revision', '—')}"
                         f"   ·   {_calibration(record.get('calibration'))}")
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, record)
                item.setToolTip(str(folder))
                if record.get('thumbnail'):
                    item.setIcon(QIcon(record['thumbnail']))
                self.history.addItem(item)
                if target and target[0] == str(folder) and (not target[1] or target[1] == record.get('report_sha256')):
                    selected = self.history.count()-1
            if not target and self.history.count():
                selected = 0
            self.history.setCurrentRow(selected)
        if selected >= 0:
            self.restoring = None
        self.select_recording()

    def select_recording(self):
        item = self.history.currentItem()
        self.recording = item.data(Qt.ItemDataRole.UserRole) if item else {}
        record = self.recording
        if record:
            self.selection_info.setText(f"{Path(record.get('project') or '').name}    /    "
                                        f"{record.get('revision', '—')}    ·    보정본 {_calibration(record.get('calibration'))}"
                                        f"    ·    {Path(record['folder']).name}")
            self.details.setText(record.get('error') or str(record['folder']))
        else:
            self.selection_info.setText('기존 Scene을 선택해 수동으로 Follower를 관측합니다. 실물 구동 명령은 보내지 않습니다.')
            self.details.setText('이 Scene의 녹화본을 선택하거나 새로 녹화하세요.')
        with QSignalBlocker(self.attempt):
            previous = getattr(self, 'review', {}).get('output')
            selected = 0
            self.attempt.clear()
            for attempt in record.get('analyses', []):
                name = Path(attempt['output']).name
                if attempt['output'] == previous:
                    selected = self.attempt.count()
                self.attempt.addItem(f"{name}  ·  {_ATTEMPT_STATUS.get(attempt['status'], '확인 필요')}  ·  "
                                     f"{attempt.get('model') or '모델 미선택'}", attempt)
            if self.attempt.count():
                self.attempt.setCurrentIndex(selected)
        self.select_attempt()

    def select_attempt(self):
        self.review = self.attempt.currentData() or {}
        review = self.review
        self.analyze.setText('새 시도로 재분석' if self.attempt.count() else '새 분석')
        stage = review.get('error') or review.get('stage') or '분석용 영상만 전송합니다. 독립 검증 영상은 이 컴퓨터에서만 사용합니다.'
        if review.get('can_resume'):
            stage += (' · 이어서 실행하면 저장된 응답으로 검증을 재개합니다.' if review.get('has_response')
                      else ' · 이어서 실행하면 이미지를 확인하고 전송할 수 있습니다.')
        self.stage.setText(stage)
        scores = review.get('scores') or {}
        if 'test_before' in scores and 'test_after' in scores:
            verdict = '발행 완료' if review.get('approved') else review.get('verdict', '')
            self.result.setText(f"검증 오차   {scores['test_before']:.2f} → {scores['test_after']:.2f} px"
                                f"    ·    {verdict}")
        else:
            self.result.setText(review.get('reason') or '분석 결과 대기')
        self.preview.clear()
        image = self.image_path()
        if image:
            self.preview.show_image(image)
        self.image.setEnabled(image is not None)
        self.buttons()

    def buttons(self):
        idle = not (self.job or self.cancel_job or self.recorder)
        for widget in (self.scene, self.history, self.attempt, self.reload, self.video, self.account):
            widget.setEnabled(idle)
        complete = self.recording.get('status') == 'complete'
        model = bool((self.account.account or {}).get('logged_in') and self.account.model.currentText()
                     and not self.account.busy())
        self.real.setEnabled(complete)
        self.sim.setEnabled(complete)
        self.folder.setEnabled(bool(self.recording))
        self.analyze.setEnabled(idle and complete and model)
        self.resume.setEnabled(idle and complete and bool(self.review.get('can_resume'))
                               and (model or bool(self.review.get('has_response'))))
        self.stop.setEnabled(self.operation == 'session_p2_analyze' and not self.stop_requested)
        self.log.setEnabled(bool(self.review))
        self.html.setEnabled(idle and bool(self.review.get('sha256')))
        self.output.setEnabled(bool(self.review))
        self.approve.setEnabled(idle and complete and bool(self.review.get('can_approve')))

    def open_recorder(self):
        if self.recorder or self.job:
            return
        self.recorder = RecordingDialog(self)
        self.recorder.finished.connect(self.recorder_closed)
        self.recorder.saved.connect(self.recording_saved)
        self.recorder.show()
        self.buttons()

    def recorder_closed(self):
        dialog, self.recorder = self.recorder, None
        dialog.deleteLater()
        self.buttons()

    def recording_saved(self, path, digest):
        self.status.setText('녹화 완료 · 검증한 두 영상과 측정값을 저장했습니다.')
        self.restoring = (path, digest)
        self.known_scene = self.recorder.scene.currentData()['scene']
        with QSignalBlocker(self.scene):
            self.scene.setCurrentIndex(-1)
        self.refresh()

    def image_path(self):
        if not self.review or self.review.get('status') == 'damaged':
            return None
        output = Path(self.review['output'])
        try:
            path = output/'check.png'
            if not path.exists() and not path.is_symlink():
                path = output/'fit.png'
            if path.resolve(strict=True) == path and path.is_file():
                return path
        except (OSError, RuntimeError):
            pass
        return None

    def open_image(self):
        if image := self.image_path():
            self.open_file(image)
        else:
            self.status.setText('비교 이미지를 확인할 수 없습니다. 녹화 기록을 새로고침하세요.')

    def open_report(self):
        self.start('session_p2_rebuild', output=self.review['output'], sha256=self.review['sha256'],
                   report_sha256=self.recording['report_sha256'])

    def open_source(self, name=''):
        self.open_file(Path(self.recording['folder']) / (name or ''))

    def open_result(self, name=''):
        self.open_file(Path(self.review['output']) / (name or ''))

    def open_file(self, path):
        try:
            if (path.resolve(strict=True) != path or not path.is_relative_to(self.workspace/'calibration')
                    or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))):
                raise ValueError('파일을 열 수 없습니다. 녹화 기록을 새로고침하세요.')
        except (*CATALOG_ERRORS, RuntimeError) as error:
            self.status.setText(str(error))

    def open_log(self):
        try:
            path = Path(self.review['output'])/'execution.log'
            text = path.read_text(errors='replace') if path.is_file() and path.resolve() == path else ''
            self.account.summary.setPlainText('\n'.join([self.stage.text(), self.result.text(),
                                                        self.review.get('reason') or '', text]))
            self.account.log_dialog.setWindowTitle('분석 로그 · 검토 사항')
            self.account.open_log()
        except (*CATALOG_ERRORS, RuntimeError) as error:
            self.status.setText(str(error))

    def prepare(self, resume):
        if self.job or self.conflict():
            self.status.setText('다른 작업을 마친 뒤 분석하세요.')
            return
        self.status.setText('로컬에서 프레임 쌍 선택 중 · 전송 전')
        self.start('session_p2_preview', report_sha256=self.recording['report_sha256'],
                   output=self.review['output'] if resume else None)

    def request(self, job, operation, **data):
        try:
            job.start(operation, workspace=str(self.workspace), configuration=self.recording['configuration'],
                      folder=self.recording['folder'], **data)
        except (*CATALOG_ERRORS, RuntimeError) as error:
            job.finished.emit({'ok': False, 'error': {'message': str(error)}})

    def start(self, operation, **data):
        for job in self.readers.values():
            job.retire()
        self.readers.clear()
        self.job = BackendJob(self.python, self)
        self.job.finished.connect(self.finished)
        self.operation = operation
        if operation == 'session_p2_analyze':
            self.stop_requested = None
            self.started = time.monotonic()
            self.timer.start()
            self.update_progress()
        self.buttons()
        self.request(self.job, operation, **data)

    def update_progress(self):
        state = catalog_mapping(Path(self.review['output'])/'review.json')
        elapsed = int(time.monotonic()-self.started)
        step = '중단 요청 중' if self.stop_requested else (state.get('stage') or '분석 중')
        self.status.setText(f"{step}  ·  {elapsed//60:02d}:{elapsed%60:02d} 경과")
        if self.stop_requested == 'pending' and not self.cancel_job and state.get('status') == 'running':
            self.cancel_analysis()

    def cancel_analysis(self):
        if self.operation != 'session_p2_analyze' or self.cancel_job or self.stop_requested == 'sent':
            return
        self.stop_requested = 'pending'
        self.cancel_job = BackendJob(self.python, self)

        def cancelled(response):
            self.cancel_job.deleteLater()
            self.cancel_job = None
            if not response.get('ok'):
                self.stop_requested = None
                self.status.setText(response.get('error', {}).get('message', '중단 요청 실패'))
            elif response['result'].get('cancelled'):
                self.stop_requested = 'sent'
            self.buttons()

        self.cancel_job.finished.connect(cancelled)
        self.buttons()
        self.request(self.cancel_job, 'session_p2_cancel', output=self.review['output'],
                     report_sha256=self.recording['report_sha256'])

    def finished(self, response):
        self.timer.stop()
        operation = self.operation
        self.job.deleteLater()
        self.job = self.operation = None
        if getattr(self.window(), 'closing', False):
            return
        try:
            if not response.get('ok'):
                raise ValueError(response['error']['message'])
            result = response['result']
            if operation == 'session_p2_preview':
                self.review = result
                self.confirm_analysis()
            elif operation == 'session_p2_analyze':
                self.status.setText('분석 완료 · HTML 근거와 악화한 자세를 확인하세요. 아직 프로젝트에 적용되지 않았습니다.')
            elif operation == 'session_p2_approve':
                self.applied(result)
            elif operation == 'session_p2_rebuild':
                path = Path(self.review['output'])/'index.html'
                if (result['path'] != str(path) or path.resolve(strict=True) != path
                        or sha256(path.read_bytes()).hexdigest() != result['html_sha256']):
                    raise ValueError('검증한 HTML 보고서가 변경되었습니다. 녹화 기록을 새로고침하세요.')
                self.open_file(path)
        except (*CATALOG_ERRORS, RuntimeError) as error:
            self.status.setText(str(error))
        finally:
            self.buttons()
            if not self.job:
                self.refresh()

    def confirm_image(self, title, filename, digest, message, *, publish=False):
        path = Path(self.review['output'])/filename
        if path.resolve(strict=True) != path:
            raise ValueError('검토할 이미지 경로가 바뀌었습니다. 녹화 기록을 새로고침하세요.')
        data = path.read_bytes()
        image = QPixmap()
        if sha256(data).hexdigest() != digest or not image.loadFromData(data):
            raise ValueError('검토할 이미지가 바뀌었습니다. 녹화 기록을 새로고침하세요.')
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(910, 754)
        layout = QVBoxLayout(dialog)
        layout.addWidget(_label(message, 'sectionTitle'))
        scroll = QScrollArea()
        scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sheet = QLabel()
        if image.width() > 850:
            image = image.scaledToWidth(850, Qt.TransformationMode.SmoothTransformation)
        sheet.setPixmap(image)
        sheet.setFixedSize(image.size())
        scroll.setWidget(sheet)
        layout.addWidget(scroll, 1)
        if publish:
            inverse = QCheckBox('실물 명령 역변환도 별도 승인합니다. 실제 부하 검증과 구동 승인은 별도로 필요합니다.')
            layout.addWidget(inverse)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('시각 보정 승인 · 새 버전 발행' if publish else '확인한 이미지만 전송')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('취소')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        return accepted, publish and inverse.isChecked()

    def confirm_analysis(self):
        review = self.review
        model = self.account.model.currentText()
        effort = self.account.effort.currentData()
        if review.get('has_response'):
            model, effort = review['model'], review.get('effort')
            self.status.setText('저장된 모델 응답에서 검증 재개 · 추가 전송 없음')
        else:
            if not model or not (self.account.account or {}).get('logged_in'):
                raise ValueError('계정과 사용 가능한 이미지 모델을 확인하세요. 전송하지 않았습니다.')
            accepted, _ = self.confirm_image(
                '분석용 이미지 확인', 'fit.png', review['sheet_sha256'],
                f"{model} · {effort or '기본 강도'}\n전송할 프레임 {review['fit']}  ·  전송 제외 {review['holdout']}\n"
                '표시한 Real / Sim 비교 시트만 선택한 Codex 모델로 전송합니다.')
            if not accepted:
                self.status.setText('전송 취소 · 분석 시도에 검토용 이미지를 보존했습니다.')
                return
        if not self.conflict():
            self.start('session_p2_analyze', output=review['output'], model=model, effort=effort,
                       sha256=review['sha256'],
                       sheet_sha256=review['sheet_sha256'], report_sha256=review['report_sha256'])

    def publish(self):
        review = self.review
        if self.job or not review.get('can_approve') or self.conflict():
            self.status.setText('다른 작업을 마치고 검증된 후보를 선택하세요.')
            return
        try:
            angles = '   /   '.join(f'{float(v):+.6f}' for v in review['offsets'])
            accepted, inverse = self.confirm_image(
                '새 보정본과 Scene Revision 발행', 'check.png', review['image_sha256'],
                f"{self.selection_info.text()}\n{self.result.text()}\n"
                f"각도(rad) · Pan / Lift / Elbow / Flex / Roll   {angles}\n"
                '수동 영상에서 부하 처짐을 추정하지 않습니다. Follower와 프로젝트를 다시 확인하세요.\n'
                + '\n'.join(review.get('checkpoints', [])), publish=True)
            if accepted and self.review is review and not self.conflict():
                self.status.setText('입력과 근거를 대조하고 새 보정본과 Scene을 검증합니다.')
                self.start('session_p2_approve', output=review['output'], sha256=review['sha256'], approve_inverse=inverse)
        except (*CATALOG_ERRORS, RuntimeError) as error:
            self.status.setText(str(error))

    def applied(self, result):
        path = result['path']
        self.profile_saved.emit(dict(result, configuration_path=path, source_configuration_path=self.recording['configuration']))
        self.status.setText(f"발행 완료 · {result['previous']['revision']} → {result['calibration']['revision']}"
                            f" · 새 Scene {result['revision']} · 실물 검증 전 · 역변환 "
                            + ('검토 승인' if result['inverse_approved'] else '보류')
                            + ('\n'+result['warning'] if result.get('warning') else ''))
