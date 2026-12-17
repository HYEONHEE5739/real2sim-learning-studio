"""Qt presentation of the existing R03 lifecycle and explicit session commands."""
import time,uuid
from pathlib import Path
from PyQt6.QtCore import QObject,QTimer,pyqtSignal
from ..run_view import exit_record_pending, fresh_preview_frames
from .jobs import BackendJob


class SessionClient(QObject):
    progress=pyqtSignal(object)
    received=pyqtSignal(object)
    preview=pyqtSignal(str,bytes)
    frame_pair=pyqtSignal(str,int,bytes,bytes)
    terminal=pyqtSignal(str)
    error=pyqtSignal(str)
    log=pyqtSignal(str)
    def __init__(self,python,modules,parent=None):
        super().__init__(parent);self.modules=str(modules);self.handle=None;self.busy=False;self.running=False;self.phase=None;self.cursor=0;self.generations={};self.heartbeat=0;self.cancel_requested=False
        self.exit_pending=None
        self.pending_start = None
        self.pair_frames = {}
        self.exit_deadline=0
        self.stop_kind=None
        self.startup_times_ns={}
        self.job=BackendJob(python,self);self.job.finished.connect(self.done);self.job.log.connect(self.log)
        self.timer=QTimer(self);self.timer.setInterval(80);self.timer.timeout.connect(self.poll)
    def active(self):return self.busy or self.running
    def _begin_connection(self):
        if self.active():raise ValueError('기존 연결 종료를 기다리세요')
        self.exit_pending = None
        self.timer.stop()
        self.handle = self.pending_start = None
        self.pair_frames.clear()

    def connect_session(self,path):
        self._begin_connection()
        import yaml
        self.stage=yaml.safe_load(Path(path).read_text())['stage']
        self.startup_times_ns={'prepare_started':time.monotonic_ns()};self.progress.emit({'connection_phase':'scene_check','session_state':'CONNECTING'})
        self.path=str(path);self.phase='prepare';self.cancel_requested=False;self.stop_kind=None
        self.start_job('prepare',path=self.path,modules=self.modules)

    def start_job(self,operation,**arguments):
        self.busy=True
        try:
            self.job.start(operation,**arguments)
        except (OSError, RuntimeError, ValueError) as error:
            self.done({'ok':False,'error':{'message':str(error)}})
    def done(self,response):
        self.busy=False
        if not response.get('ok'):self.error.emit(response.get('error',{}).get('message','Backend error'));self.terminal.emit('failed');return
        result=response['result']
        if self.phase=='prepare':
            self.startup_times_ns['prepared']=time.monotonic_ns()
            if self.cancel_requested:self.terminal.emit('cancelled');return
            if not result.get('runnable'):self.error.emit(result['reason']);self.terminal.emit('failed');return
            try:
                self.start_prepared(self.path,result)
            except (OSError, RuntimeError, ValueError) as error:
                self.error.emit(str(error))
                self.terminal.emit('failed')
        elif self.phase=='start':
            self.startup_times_ns['worker_spawn_received']=time.monotonic_ns()
            self.progress.emit({'client_startup_times_ns':dict(self.startup_times_ns)})
            self.handle=result;self.running=True;self.cursor=0;self.generations.clear();self.heartbeat=0;self.exit_pending=None
            self.timer.start(80)
            if self.cancel_requested:
                kind=self.stop_kind or 'cancel'
                self.cancel_requested=False
                self.request_stop(kind)
    def start_prepared(self,path,prepared):
        self._begin_connection()
        from .view import missing_prepared_input
        if missing := missing_prepared_input(prepared):
            raise ValueError(missing)
        import yaml
        self.path=str(path);self.stage=yaml.safe_load(Path(path).read_text())['stage']
        if not hasattr(self,'startup_times_ns'):self.startup_times_ns={}
        self.startup_times_ns['worker_spawn_requested']=time.monotonic_ns()
        self.phase='start';self.cancel_requested=False;self.stop_kind=None
        self.start_job('start',path=self.path,modules=self.modules,request_id=uuid.uuid4().hex,expected_recipe_sha256=prepared['recipe_sha256'],expected_prepared_sha256=prepared['prepared_sha256'])

    def send(self,kind,payload=None,*,context=None):
        if not self.running:raise ValueError('연결된 Session이 없습니다')
        from ..run import RunHandle,send_command
        h=self.handle;key=uuid.uuid4().hex
        payload=dict(payload or{})
        if kind=='session_snapshot'and self.stage in('scene_capture','capture_session','paired_session'):
            payload.setdefault('requested_ns',time.monotonic_ns());payload.setdefault('policy','observation')
        command={'command_id':key,'kind':kind,'payload':payload}
        if context:
            for field in('episode_id','env_index'):
                if field in context:command[field]=context[field]
        receipt=send_command(RunHandle(h['run_id'],h['request_id'],Path(h['run_dir'])),command)
        if receipt.status=='rejected':raise ValueError(receipt.reason)
        if kind=='session_snapshot':
            self.progress.emit({'capture_update':dict(id=('pair_'if self.stage=='paired_session'else'observation_'if self.stage=='scene_capture'else'snapshot_')+key,
                command_id=key,phase='REQUESTED',requested_ns=payload.get('requested_ns'),path=None,q_measured=[])})
        return key
    def teleop_button(self, button, progress, connected, can_connect, label):
        """Render the action offered by this session, never queue a start on connect."""
        offer = progress.get('teleop_offer') or {}
        state = progress.get('session_state')
        token = offer.get('request_id')
        enabled = can_connect
        if self.active():
            label, enabled = '연결 중…', False
        if connected and self.running and not self.cancel_requested:
            if progress.get('teleop_active'):
                label = 'Teleop 활성'
            elif state == 'ALIGNING' and not offer:
                label, enabled = '이동 중 · 정지', True
            elif offer.get('action') == 'blocked':
                label = '구동 차단'
            elif token and state in ('OBSERVING', 'ALIGNING') and progress.get('teleoperation_available'):
                enabled = token != self.pending_start
                if not enabled:
                    label = '요청 확인 중…'
                elif offer['action'] == 'move':
                    label = 'Leader 위치로 천천히 이동'
                else:
                    label = '이동 완료 · Teleop 시작' if state == 'ALIGNING' else 'Teleop 시작'
            else:
                label = '연결됨'
        if button.isDown() and (button.text() != label or button.property('teleopRequest') != token):
            button.setDown(False)  # a release cannot approve a different action
        button.setProperty('teleopRequest', token)
        button.setText(label)
        button.setToolTip(offer.get('reason') or offer.get('notice') or progress.get('teleoperation_reason') or '')
        button.setEnabled(enabled)

    def teleop_click(self, button, progress):
        if not button.isEnabled() or not button.isVisible() or self.cancel_requested:
            return
        offer = progress.get('teleop_offer') or {}
        if progress.get('session_state') == 'ALIGNING' and not offer:
            self.send('teleop_stop')
        elif token := offer.get('request_id'):
            if token != self.pending_start:
                self.send('teleop_start', dict(request_id=token, requested_ns=time.monotonic_ns()))
                self.pending_start = token
                button.setEnabled(False)

    def poll(self):
        if self.busy:
            return
        if not self.running and self.exit_pending is None:return
        from ..run import RunHandle, read_status
        from ..ipc import verify_run_handle
        try:
            handle = self.handle
            verify_run_handle(RunHandle(handle['run_id'], handle['request_id'], Path(handle['run_dir'])))
            observed=read_status(self.handle['run_dir']if self.running else self.exit_pending)
            if not self.running:
                while self.read_events():pass
                if observed.exit_code is not None or observed.process_error or time.monotonic() >= self.exit_deadline:
                    self.exit_pending=None
                    self.timer.stop()
                    if observed.process_error:self.error.emit('작업 '+observed.status+' · '+observed.process_error['message'])
                return
            status=observed.status
            if status in('completed','failed','cancelled','unknown'):
                self.running=False
                # Drain final saved-snapshot/ACK events before publishing terminal.
                try:
                    while self.read_events():pass
                except (OSError, ValueError, KeyError, TypeError) as error:
                    self.log.emit('최종 이벤트 조회 실패 · '+str(error))
                if status=='unknown':
                    import shutil
                    shutil.rmtree(Path(self.handle['run_dir'])/'preview',ignore_errors=True)
                if exit_record_pending(self.handle['run_dir'], observed):
                    self.exit_pending=self.handle['run_dir']
                    self.exit_deadline=time.monotonic()+5
                    self.timer.start(250)
                else:
                    self.timer.stop()
                self.terminal.emit(status)
                if observed.process_error:self.error.emit('작업 '+status+' · '+observed.process_error['message'])
                return
            now=time.monotonic_ns()
            if self.stage in('scene_capture','capture_session','paired_session')and now-self.heartbeat>400_000_000:
                from ..run import RunHandle,touch_session
                h=self.handle;touch_session(RunHandle(h['run_id'],h['request_id'],Path(h['run_dir'])),now);self.heartbeat=now
            self.read_events()
            self.read_previews()
        except Exception as error:
            if not self.running:
                self.exit_pending=None
                self.timer.stop()
            self.error.emit(str(error))
            if self.running:
                self.progress.emit({'session_state':'UNKNOWN', 'command_effect':'unknown',
                                    'reason':'실행 기록 확인 불가 · 장치 정지 미확인'})
    def read_previews(self):
        paired = self.stage == 'paired_session' and self.receivers(self.frame_pair)
        cameras = ('side', 'sim_side') if paired else ('side', 'wrist', 'sim_side', 'sim_wrist')
        for camera, meta, raw in fresh_preview_frames(self.handle['run_dir'], cameras, self.generations):
            if not paired:
                self.preview.emit(camera, raw)
                continue
            # The two mmap slots may advance on either side of a Qt poll.
            # Only hand off samples with a common worker, tick and pose time.
            if meta['run_id'] == self.handle['run_id']:
                self.pair_frames[camera] = ((meta['frame_index'], meta['time_s']), raw)
        if paired and len(self.pair_frames) == 2:
            (left, real), (right, sim) = (self.pair_frames[name] for name in cameras)
            if left == right:
                self.pair_frames.clear()
                self.frame_pair.emit(self.handle['run_id'], left[0], real, sim)

    def read_events(self):
        from ..run import read_events
        page=read_events(self.handle['run_dir'],self.cursor,200);self.cursor=page.next_seq
        for event in page.items:
            self.received.emit(event)
            if event['kind']=='status':self.progress.emit(event['payload'].get('progress',{}))
        return len(page.items)
    def cancel(self):
        self.request_stop('cancel')

    def finish(self):
        self.request_stop('session_finish')

    def request_stop(self,kind):
        if self.cancel_requested or not self.active():
            return
        self.cancel_requested=True
        self.stop_kind=kind
        if self.running:
            try:
                self.send(kind)
            except (OSError, RuntimeError, ValueError) as error:
                self.cancel_requested=False
                self.error.emit('중단 요청 전달 실패 · '+str(error))
