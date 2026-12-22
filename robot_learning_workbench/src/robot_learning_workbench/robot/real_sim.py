"""Supervised Leader→Follower control and measured Follower→native Scene rendering."""
from collections import deque
import time
from .capture import read_feedback
from .devices import close_devices,DeviceError
from .session_loop import (await_session_cameras, control_progress, start_control, cleanup_step, finish_session,
                           run_observation_loop, session_commands, session_output, STOP_COMMANDS, stop_session)
from .render_transport import RenderProcess
from .supervised import Teleoperation
from .teleop_loop import TeleoperationLoop,control_diagnostics
from ..data.native import atomic_json


class RealSimSession:
    recording = None

    def __init__(self,plan,devices,cameras,*,events,bounds=None):
        if 'follower'not in devices or set(devices)-{'follower','leader'}:raise ValueError('Real/Sim requires a Follower and optional Leader')
        self.plan=plan;self.devices=devices;self.cameras=cameras;self.events=events;self.follower=devices['follower']
        self.history=deque(maxlen=180)
        self.packets={}
        self.render_error=None
        self.preview_sequences={};self.observation_tick=0
        self.state='DISCONNECTED';self.terminal=False;self.closing=False;self.cancelled=False;self.renderer=None;self.seen=set()
        self.created_ns = time.monotonic_ns()
        self.last_heartbeat = None
        self.teleoperation=None;self.control=None;self.control_history=deque(maxlen=300);self.last_error=None;self.connection_times_ns={}
        if 'leader'in devices:
            if not bounds or plan.effective_settings['execution'].get('observe_only'):
                raise ValueError('Teleop에는 Leader와 Follower의 실행 관절 한계가 필요합니다.')
            self.teleoperation=Teleoperation(devices['leader'],self.follower,model_bounds=bounds,session_id=plan.output_path.name,
                                              device_source=plan.effective_settings['execution']['device_source'], plan=plan)
            self.control=TeleoperationLoop(self.teleoperation, record=False, cameras=cameras, keep_diagnostics=True)
    def emit(self,*,tick=None,**progress):
        payload={'progress':{**control_progress(self, progress),'device_source':self.plan.effective_settings['execution']['device_source'],
            'teleoperation_available':self.teleoperation is not None,
            'teleoperation_reason':''if self.teleoperation else'Leader/Precision 구성이 없어 관측만 가능합니다. Capture의 장치 설정에서 Leader를 선택하세요.'}}
        if self.recording:
            payload['progress']['p2'] = self.recording.progress()
        if tick is not None:payload['tick']=tick
        self.events({'kind':'status','payload':payload})
    def ack(self,c,status='completed',reason=None):
        self.events({'kind':'command_ack','payload':{'command_id':c['command_id'],'status':status,**({'reason':reason}if reason else{})}})
    def connect(self, commands=None):
        self.state='CONNECTING';self.connection_times_ns['connect_started']=time.monotonic_ns()
        self.emit(connection_phase='scene_check')
        try:
            self.emit(connection_phase='devices')
            for role,device in self.devices.items():
                self.connection_times_ns[role+'_connect_started']=time.monotonic_ns();device.connect();self.connection_times_ns[role+'_connected']=time.monotonic_ns()
            self.emit(connection_phase='cameras')
            for role,camera in self.cameras.items():
                self.connection_times_ns[role+'_camera_start']=time.monotonic_ns();camera.start()
            if not await_session_cameras(self, commands):return
            if self.plan.effective_settings['execution']['device_source'] == 'hardware':
                for device in self.devices.values():
                    device._check_identity(hardware=True)
            self.emit(connection_phase='sim_initialization')
            self.renderer=RenderProcess(self.plan,self.follower.precision_mapper.metadata());self.render_deadline=time.monotonic()+180
            self.connection_times_ns['renderer_spawned']=time.monotonic_ns()
            self.emit(connection_phase='first_frame',connection_times_ns=dict(self.connection_times_ns))
        except BaseException:
            with cleanup_step(): self.close()
            raise
    def dispatch(self,commands):
        for c in session_commands(self, commands):
            if c['command_id']in self.seen:continue
            self.seen.add(c['command_id'])
            if self.terminal:self.ack(c,'rejected','Session is disconnected');continue
            if c['kind']=='cancel':
                self.cancelled=True
                if self.control:self.control.request_stop()
                # Physical stop/readback and shutdown are reported separately.
                try:self.ack(c)
                finally:self.close()
                continue
            if c['kind'] in STOP_COMMANDS:
                try:
                    if c['kind']=='teleop_stop':
                        stop=self.control.stop() if self.control else None
                        if self.recording:self.recording.finish('cancelled','Teleop 중단')
                        if self.control:self.collect_control()
                        if self.state in ('TELEOP_ACTIVE','ALIGNING'):self.state='OBSERVING'
                    else:
                        stop=None
                        self.close()
                except Exception as error:
                    self.ack(c,'rejected',str(error))
                    raise
                if stop and stop['state']=='unknown':
                    self.last_error='Follower stop not confirmed: '+'; '.join(stop['errors'])
                    self.ack(c,'rejected',self.last_error);self.emit(error=self.last_error)
                    continue
                self.ack(c)
                if c['kind']=='teleop_stop':self.emit()
                continue
            if c['kind'] == 'teleop_start':
                try:
                    if self.teleoperation is None:raise ValueError('Leader and its Precision profile are required for Teleoperation')
                    start_control(self,c);self.ack(c)
                except Exception as error:self.last_error=str(error);self.ack(c,'rejected',str(error));self.emit(error=str(error))
                continue
            try:
                if self.state == 'ALIGNING':
                    raise ValueError('저속 이동 중에는 녹화와 설정 변경을 사용할 수 없습니다')
                if c['kind'] in ('p2_stop','p2_cancel'):
                    if not self.recording or self.recording.status != 'recording':
                        raise ValueError('진행 중인 녹화가 없습니다.')
                    if c['kind']=='p2_cancel':
                        self.recording.finish('cancelled','녹화 취소')
                    elif (self.state != 'TELEOP_ACTIVE' or not self.teleoperation.active
                          or self.teleoperation.cancelled() or self.render_error
                          or any(getattr(camera,'error',None) for camera in self.cameras.values())):
                        self.recording.finish('incomplete','추종 또는 영상 연결이 끊겼습니다.')
                        raise ValueError('추종 또는 영상 연결이 끊겼습니다.')
                    else:
                        self.recording.finish('completed')
                    self.ack(c)
                    self.emit()
                    continue
                if self.recording and self.recording.worker.is_alive():
                    raise ValueError('녹화 또는 저장이 진행 중입니다.')
                if c['kind']=='p2_start':
                    from .p2_video import TeleopRecording
                    if (self.closing or self.state!='TELEOP_ACTIVE' or not self.teleoperation.active
                            or self.teleoperation.cancelled() or self.render_error
                            or not {'side','wrist'} <= self.cameras.keys()
                            or any(getattr(camera,'error',None) for camera in self.cameras.values())
                            or self.renderer.correction_enabled or not self.renderer.last_live):
                        raise ValueError('보정 전 영상과 Teleop 추종 상태를 확인하세요.')
                    self.recording = TeleopRecording(self.plan)
                    self.ack(c)
                    self.emit()
                    continue
                if c['kind']=='sim_joint_correction':
                    if self.closing or self.state not in ('OBSERVING','TELEOP_ACTIVE'):
                        raise ValueError('Wait for Real/Sim connection')
                    self.renderer.set_correction(c['payload']['enabled'])
                    self.ack(c)
                    continue
                raise ValueError('Unsupported Real/Sim session command')
            except Exception as error:
                if isinstance(error,DeviceError)and self.control:self.control.request_stop()
                self.ack(c,'rejected',str(error))
                reason = str(error)
                if isinstance(error, DeviceError) and self.control:
                    stop = self.control.stop()
                    if stop and stop['state'] == 'unknown':
                        reason += '; Follower stop not confirmed: ' + '; '.join(stop['errors'])
                    self.state = 'OBSERVING'
                self.last_error = reason
                self.emit(error=reason)
    def read_observation(self):
        t = read_feedback(self.devices['follower'], self.control, self.history, None)
        self.packets={n:c.nearest(t,not_after=True,copy_rgb=False)for n,c in self.cameras.items()};self.observed_at=time.monotonic_ns()
    def observe(self):
        self.read_observation();t=self.history[-1]['timestamp_ns'];self.collect_control()
        if 'first_real_frames'not in self.connection_times_ns and all(p is not None for p in self.packets.values()):
            self.connection_times_ns['first_real_frames']=time.monotonic_ns()
        if not self.render_error:
            try:
                request=self.renderer.observe(self.history[-1]['q_measured'])
                self.renderer.poll()
                if self.recording and self.recording.status == 'recording':
                    try:
                        if self.state!='TELEOP_ACTIVE' or not self.teleoperation.active:
                            raise ValueError('Teleop 추종 중단')
                        feedback = self.history[-1]
                        control = next((row for row in reversed(self.control_history)
                                        if row.get('feedback_interval') == feedback['feedback_interval']),None)
                        if feedback['timestamp_ns'] > self.teleoperation.alignment_end_ns:
                            self.recording.capture(request,feedback,self.packets,control,self.renderer)
                    except Exception as exc:
                        self.recording.finish('incomplete',str(exc))
                if self.renderer.last_live is not None and self.state=='CONNECTING':
                    self.connection_times_ns['first_sim_frame']=time.monotonic_ns();self.state='OBSERVING'
                    self.emit(connection_phase='ready',connection_times_ns=dict(self.connection_times_ns),
                        renderer_startup=getattr(self.renderer,'ready',None))
            except Exception as error:
                if self.state=='CONNECTING':raise
                if self.recording:self.recording.finish('incomplete',str(error))
                self.render_error=str(error)
                self.emit(error='Sim renderer: '+self.render_error)
        if self.state=='CONNECTING'and time.monotonic()>self.render_deadline:raise TimeoutError('Sim 첫 영상 대기 180초 초과 · Scene과 엔진 설정을 확인하고 연결 해제 후 재시도하세요.')
        from ..data import video
        if video._preview_sink:
            projection=(self.renderer.last_live or {}).get('comparison_projection',{})
            for name,packet in self.packets.items():
                if packet is None:
                    continue
                parameters=projection.get(name.removeprefix('real_'))
                rgb=packet['rgb']
                if parameters:
                    if self.preview_sequences.get(name)==packet['sequence']:
                        continue
                    from real2sim_builder.cameras import rectify_rgb
                    rgb=rectify_rgb(rgb,parameters,cached=True)
                    self.preview_sequences[name]=packet['sequence']
                video._preview_sink(name,rgb,packet['sequence'],t/1e9,0)
        correction = (getattr(self.renderer,'ready',None) or {}).get('joint_correction',{})
        correction = {**correction, 'enabled':bool(correction.get('available') and getattr(self.renderer,'correction_enabled',False))}
        self.emit(tick=self.observation_tick,q_measured=self.history[-1]['q_measured'],raw=self.history[-1]['raw'],
            joint_correction=correction,
            simulation=None if self.renderer.last_live is None else {key:self.renderer.last_live[key] for key in ('applied_sim_joint_rad','sim_target_joint_rad','sim_joint_delta_rad','physics_steps','simulation_time_s','state_application','sync_mode','effective_joint_rad')if key in self.renderer.last_live},
            camera_timing={n:None if p is None else {**self.cameras[n].statistics(),'age_ms':(time.monotonic_ns()-p['read_end']['monotonic_ns'])/1e6,'joint_skew_ms':(p['read_end']['monotonic_ns']-t)/1e6}for n,p in self.packets.items()},
            render_timing=None if self.renderer.last_live is None else {'render_ms':self.renderer.last_live['render_ms'],'age_ms':(time.monotonic_ns()-self.renderer.last_live['sim_timestamp']['monotonic_ns'])/1e6})
        self.observation_tick+=1

    def collect_control(self):
        if not self.control:return
        rows,error=self.control.drain()
        self.control_history.extend(rows)
        if error:
            self.last_error=error
            if self.state in ('TELEOP_ACTIVE','ALIGNING'):self.state='OBSERVING'
            self.emit(error=error)
    def close(self):
        if self.terminal:return
        stopped, errors = stop_session(self)
        if self.control:
            if stopped:
                try:self.collect_control()
                except Exception as error:errors.append(str(error))
            if self.control.recording_error and self.control.recording_error not in errors:errors.append(self.control.recording_error)
        try:close_devices({**(self.devices if stopped else{}),**self.cameras})
        except Exception as error:errors.append(str(error))
        if self.recording:
            self.recording.finish('incomplete','연결 종료')
            self.recording.worker.join()
        if self.renderer:
            try:self.renderer.close()
            except Exception as error:errors.append(str(error))
        finish_session(self, errors, 'real_sim_close')


def run(plan,*,events,commands):
    from ..run import StageResult
    from .session_devices import construct
    devices,cameras,bounds=construct(plan)
    session=None;error=None; saved=False
    try:
        session=RealSimSession(plan,devices,cameras,events=events,bounds=bounds)
        session.connect(commands)
        run_observation_loop(
            session, commands, heartbeat_stage='real_sim', heartbeat_message='UI heartbeat lost; closing observation',
        )
    except Exception as exc:error=str(exc);raise
    finally:
        try:
            with cleanup_step():
                if session:session.close()
                else:close_devices({**devices,**cameras})
        finally:
            with cleanup_step():
                report={'state':session.state if session else'FAILED','error':error or(session.last_error if session else None),'scene_identity':dict(plan.scene_identity),
                'hardware_connected':plan.effective_settings['execution']['device_source']=='hardware',
                **control_diagnostics(session.control if session else None),
                'recent_control_records':list(session.control_history)if session else[],
                'motion_verified':False,
                'stop_policy':'hold_present_release_session_torque_on_disconnect','motion_stop':devices['follower'].supervised_stop}
                report['connection_times_ns']=session.connection_times_ns if session else{}
                if report['error']or report['pending_control_rows']or report['state']=='FAILED':
                    with session_output(plan, events) as destination:
                        atomic_json(destination(), report)
                        saved = True
    refs = (str(plan.output_path),) if saved else ()
    return StageResult('cancelled'if session.cancelled else'completed',refs,0,{'saved':bool(refs),'motion_verified':False})
