"""Persistent R03 hardware sessions. UI commands never carry motor targets."""
import time
from collections import deque
from .capture import Stability,observed_positions,snapshot_state
from .devices import close_devices,DeviceError
from .supervised import Teleoperation
from .teleop_loop import TeleoperationLoop,control_diagnostics
from .snapshots import SnapshotStore,snapshot_writer,start_snapshot_writer,CaptureQueue
from .calibration import JOINTS
from ..data.native import atomic_json


class HardwareSession:
    def __init__(self,plan,devices,cameras,bounds,*,events):
        from real2sim_builder.project import Project
        self.plan=plan;self.devices=devices;self.cameras=cameras;self.events=events
        self.state='DISCONNECTED';self.terminal=False;self.closing=False;self.cancelled=False;self.finished=False;self.snapshots=[]
        self.history=deque(maxlen=180);self.packets={};self.stability=Stability();self.last_heartbeat=time.monotonic_ns();self.capture_error='연결 후 안정된 관측을 기다립니다';self.seen=set()
        self.project=Project(plan.resolved_inputs['project']['root']);self.session_id=plan.output_path.name.replace('-','_')
        self.store=SnapshotStore(self.project,session_id=self.session_id,model=plan.resolved_inputs['robot_model']['path'],mapping=devices['follower'].precision_mapper.metadata())
        self.writer=snapshot_writer(self.store);self.capture_queue=CaptureQueue(self)
        self.teleoperation=None;self.control=None;self.observation_tick=0
        if 'leader'in devices:
            self.teleoperation=Teleoperation(devices['leader'],devices['follower'],model_bounds=bounds,session_id=self.session_id);self.control=TeleoperationLoop(self.teleoperation)

    @property
    def teleop_active(self):return bool(self.teleoperation and self.teleoperation.active)

    def emit(self,*,tick=None,**progress):
        reason=''if self.teleoperation else'Leader를 선택하면 Teleoperation을 준비할 수 있습니다. 현재는 Follower 관측/Capture입니다.'
        payload={'progress':{'session_state':self.state,'teleop_active':self.teleop_active,
            'teleoperation_available':self.teleoperation is not None,'teleoperation_reason':reason,
            **self.capture_queue.progress(),'snapshots':len(self.snapshots),**progress}}
        if tick is not None:payload['tick']=tick
        self.events({'kind':'status','payload':payload})

    def ack(self,command,status='completed',reason=None):
        self.events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':status,**({'reason':reason}if reason else{})}})

    def connect(self):
        self.state='CONNECTING';self.emit()
        try:
            writer, self.writer = self.writer, None
            self.writer = start_snapshot_writer(writer)
            for device in self.devices.values():device.connect()
            for camera in self.cameras.values():camera.start()
            self.state='OBSERVING';self.emit(device_source=self.plan.effective_settings['execution']['device_source'],identities={n:d.identity for n,d in self.devices.items()})
        except Exception:self.state='FAILED';self.close();raise

    def read_observation(self):
        if self.control:samples=self.control.samples(self.history[-1]['timestamp_ns']if self.history else 0)
        else:
            device=self.devices['follower'];native,interval=device.read();q=observed_positions(device.precision_mapper,native,raw=device.last_raw,motor_specs=device.motor_specs)
            samples=[{'native':native,'interval':interval,'raw':dict(device.last_raw),'q_measured':[q[n]for n in JOINTS]}]
        for sample in samples:
            native=sample['native'];interval=sample['interval'];t=interval['end']['monotonic_ns']
            if not self.history or t>self.history[-1]['timestamp_ns']:
                self.history.append(dict(timestamp_ns=t,native=native,raw=sample['raw'],q_measured=sample['q_measured'],feedback_interval=interval));self.stability.add(t,native)
        t=self.history[-1]['timestamp_ns']
        self.packets={n:c.nearest(t,not_after=True,copy_rgb=False)for n,c in self.cameras.items()};self.observed_at_ns=time.monotonic_ns()
    def observe(self):
        self.read_observation();device=self.devices['follower'];t=self.history[-1]['timestamp_ns']
        self.record_control()
        from ..data import video
        if video._preview_sink is not None:
            for name,packet in self.packets.items():
                if packet is not None:video._preview_sink(name,packet['rgb'],packet['sequence'],(t-self.history[0]['timestamp_ns'])/1e9,0)
        self.emit(tick=self.observation_tick,feedback_gap_ms=(self.history[-1]['timestamp_ns']-self.history[-2]['timestamp_ns'])/1e6 if len(self.history)>1 else None,q_measured=self.history[-1]['q_measured'],raw=self.history[-1]['raw'],capture_ready=self.capture_ready(),capture_reason=self.capture_error,
                  camera_timing={n:None if p is None else {**self.cameras[n].statistics(),'sequence':p['sequence'],'age_ms':(time.monotonic_ns()-p['read_end']['monotonic_ns'])/1e6,'joint_skew_ms':(p['read_end']['monotonic_ns']-t)/1e6}for n,p in self.packets.items()})
        self.observation_tick+=1
    def record_control(self):
        if self.control is None:return
        error=self.control.record_to(getattr(self,'recorder',None))
        if error:
            if self.state=='TELEOP_ACTIVE':self.state='OBSERVING'
            self.emit(error=error)

    def capture_ready(self):
        from .capture import capture_reason
        self.capture_error=capture_reason(self.history,self.stability,self.packets,self.store.last_sequences,busy=False)
        return not self.capture_error

    def dispatch(self,commands):
        commands=list(commands)
        for command in commands:
            if command['kind']=='session_heartbeat':
                t=command['payload']['timestamp_ns']
                if 0<=time.monotonic_ns()-t<=1_000_000_000:
                    self.last_heartbeat=max(self.last_heartbeat,t)
                    if self.teleoperation:self.teleoperation.heartbeat(t)
        commands=[c for c in commands if c['kind']!='session_heartbeat'];stops=[c for c in commands if c['kind']in('cancel','session_disconnect','session_finish','teleop_stop')]
        if stops:
            for c in commands:
                if c not in stops:self.ack(c,'rejected','Stop/cancel takes precedence')
            for c in stops:self.command(c)
        else:
            for c in commands:self.command(c)

    def command(self,command):
        key=command['command_id']
        if key in self.seen:return
        self.seen.add(key);kind=command['kind'];payload=command['payload']
        if self.terminal:self.ack(command,'rejected','Session is disconnected');return
        if kind=='cancel':
            self.cancelled=True
            if self.control:self.control.request_stop()
            # ACK the cancellation request. Terminal state reports cleanup.
            try:self.ack(command)
            finally:self.close()
            return
        if kind=='teleop_stop':
            try:
                stop=self.control.stop() if self.control else None
                if not stop or stop['state']!='unknown':self.record_control()
            except Exception as error:
                self.ack(command,'rejected',str(error))
                raise DeviceError('teleop_stop',str(error),effect='unknown') from error
            self.state='OBSERVING'
            if stop and stop['state']=='unknown':
                reason='Follower stop not confirmed: '+'; '.join(stop['errors'])
                self.ack(command,'rejected',reason);self.emit(error=reason)
            else:
                self.ack(command);self.emit()
            return
        try:
            if kind in('session_disconnect','session_finish'):
                self.finished=kind=='session_finish';self.close()
            elif kind=='teleop_start':
                if self.control is None:raise ValueError('Leader/Precision 구성이 필요합니다. Follower 관측과 Snapshot은 계속 사용할 수 있습니다.')
                from .telemetry import Recorder
                if not hasattr(self,'recorder'):self.recorder=Recorder(self.plan,self.devices['follower'])
                self.control.start(key);self.state='TELEOP_ACTIVE';self.emit()
            elif kind=='session_snapshot':
                if self.closing or self.state not in('OBSERVING','TELEOP_ACTIVE'):raise ValueError('Session is not ready for Capture')
                self.capture_queue.request(command);return
            elif kind=='session_import':
                self.capture_queue.retry(command);return
            else:raise ValueError('Command is not supported by this Session')
            self.ack(command)
        except Exception as error:
            if self.terminal:
                self.ack(command,'rejected',str(error));raise
            if isinstance(error,DeviceError)and self.control:self.control.request_stop()
            self.ack(command,'rejected',str(error))
            if isinstance(error,DeviceError)and self.control:self.control.stop()
            self.state='TELEOP_ACTIVE'if self.teleop_active else'OBSERVING';self.emit(error=str(error),pending_captures=self.capture_queue.pending_records())

    def poll_capture(self):
        self.capture_queue.poll()

    def close(self):
        if self.terminal:return
        self.closing=True;self.state='DISCONNECTING';self.emit();errors=[]
        try:
            stop=self.control.stop() if self.control else None
            if stop and stop['state']=='unknown':errors.append('Follower stop not confirmed: '+'; '.join(stop['errors']))
        except Exception as error:errors.append(str(error))
        stopped=not(self.control and self.control.thread and self.control.thread.is_alive())
        if stopped:
            try:self.record_control()
            except Exception as error:errors.append(str(error))
        if self.control and self.control.recording_error and self.control.recording_error not in errors:errors.append(self.control.recording_error)
        try:close_devices({**(self.devices if stopped else{}),**self.cameras})
        except Exception as error:errors.append(str(error))
        if hasattr(self,'recorder'):
            try:self.recorder.close()
            except Exception as error:errors.append(str(error))
        # Close devices first, then join the bounded, already-owned save work.
        try:
            try:self.capture_queue.close()
            finally:
                if self.writer is not None:self.writer.shutdown(wait=True)
        except Exception as error:errors.append(str(error))
        self.terminal=True;self.state='FAILED'if errors else'DISCONNECTED';self.emit(cleanup_errors=errors)
        if errors:raise DeviceError('session_close','; '.join(errors),effect='unknown')


def run(plan,*,events,commands):
    from ..recipe import verify_prepared_inputs
    from ..run import StageResult
    from .session_devices import construct
    verify_prepared_inputs(plan);devices,cameras,bounds=construct(plan);plan.output_path.mkdir()
    try:session=HardwareSession(plan,devices,cameras,bounds,events=events)
    except Exception:close_devices({**devices,**cameras});raise
    error=None
    try:
        session.connect()
        while not session.terminal:
            begin=time.monotonic();session.dispatch(commands())
            if session.terminal:break
            if time.monotonic_ns()-session.last_heartbeat>3_000_000_000:raise DeviceError('session','UI heartbeat lost; no further goals',effect='not_applied')
            session.observe()
            session.poll_capture()
            time.sleep(max(0,1/30-(time.monotonic()-begin)))
    except Exception as exc:error=str(exc);raise
    finally:
        try:session.close()
        finally:atomic_json(plan.output_path/'session-report.json',dict(state=session.state,error=error,project_id=session.project.info['id'],snapshots=session.snapshots,
            pending_snapshot=next((r['pending']for r in session.capture_queue.pending_records()if r.get('pending')),None),pending_captures=session.capture_queue.pending_records(),**control_diagnostics(session.control),device_source=plan.effective_settings['execution']['device_source'],motion_verified=False,
            stop_policy='hold_present_release_session_torque_on_disconnect', motion_stop=devices['follower'].supervised_stop))
    return StageResult('cancelled'if session.cancelled else'completed',(str(plan.output_path),),0,{'snapshots':len(session.snapshots),'disconnected':True,'task_finished':session.finished})
