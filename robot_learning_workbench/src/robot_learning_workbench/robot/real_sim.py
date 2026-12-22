"""Supervised Leader→Follower control and measured Follower→native Scene rendering."""
from collections import deque
from pathlib import Path
import time
from .capture import Stability,read_feedback,capture_reason
from .devices import close_devices,DeviceError
from .session_loop import (await_session_cameras, control_progress, start_control, cleanup_step, close_capture_writer, finish_session,
                           run_observation_loop, session_commands, session_output, STOP_COMMANDS, stop_session)
from .snapshots import SnapshotStore,snapshot_writer,start_snapshot_writer,CaptureQueue
from .render_transport import RenderProcess
from .supervised import Teleoperation
from .teleop_loop import TeleoperationLoop,control_diagnostics
from ..data.native import atomic_json


def load_effective_sync(package, mode, path, digest, mapping_sha256):
    """Bind an explicit offline profile to this revision's nominal FK frames."""
    import numpy as np
    from real2sim_builder.cameras import rectification_parameters
    from real2sim_builder.files import read, sha
    from scene_contract.transforms import resolve_transform
    from .calibration import EffectiveJointCalibration, effective_scene_binding, execution_urdf

    if mode not in ('effective_joint','ee_ik') or sha(path)!=digest:
        raise ValueError('Invalid or changed Real/Sim effective calibration input')
    profile = EffectiveJointCalibration.load(path)
    if not profile.review_ready:
        raise ValueError('Effective calibration did not pass offline holdout review criteria')
    urdf = execution_urdf(package)
    if profile.urdf_sha256 != sha(urdf) or profile.mapping_sha256 != mapping_sha256:
        raise ValueError('Effective calibration URDF or observation mapping differs')
    frames = package.scene['frames']
    side_frame = package.scene['cameras']['side']['frame_id']
    wrist_frame = package.scene['cameras']['wrist']['frame_id']
    wrist_parent = frames[wrist_frame]['parent']
    base = resolve_transform(frames,source='robot_base',target='world')
    side = resolve_transform(frames,source=side_frame,target='world')
    wrist = resolve_transform(frames,source=wrist_frame,target=wrist_parent)
    lens = package.root/'camera_projection.json'
    saved = read(lens).get('rectification',{}) if lens.is_file() else {}
    grids = {}
    for name in ('side','wrist'):
        camera = package.scene['cameras'][name]
        grids[name] = saved.get(name) or rectification_parameters(camera['K'],camera['distortion'],camera['resolution'])
    if profile.scene_binding_sha256 != effective_scene_binding(base,side,wrist,wrist_parent,grids):
        raise ValueError('Effective calibration belongs to different nominal frames or camera pixel grids')
    authored = read(package.root/'authored_scene.json')
    locked = {'measured','calibrated'}
    cameras = {c['id']:c for c in authored['cameras']}
    if (any(profile.side_delta) and cameras['side']['pose']['provenance'] in locked
            or not np.allclose(profile.mount,np.eye(4)) and cameras['wrist']['pose']['provenance'] in locked
            or any(profile.base_delta) and authored['frames']['robot_base']['transform']['provenance'] in locked):
        raise ValueError('Effective calibration cannot move a protected frame')
    return profile, urdf, base


class RealSimSession:
    recording = None

    def __init__(self,plan,devices,cameras,*,events):
        from real2sim_builder.project import Project
        if 'follower'not in devices or set(devices)-{'follower','leader'}:raise ValueError('Real/Sim requires a Follower and optional Leader')
        self.plan=plan;self.devices=devices;self.cameras=cameras;self.events=events;self.follower=devices['follower']
        mode=plan.effective_settings['execution'].get('sync_mode')
        if mode:
            from scene_contract.package import load_scene
            profile=plan.resolved_inputs['effective_calibration']
            path=Path(profile['path'])
            load_effective_sync(load_scene(plan.resolved_inputs['scene']['path']),mode,path,
                                profile['files'][path.name],self.follower.precision_mapper.metadata()['sha256'])
        self.project=Project(plan.resolved_inputs['project']['root']);self.history=deque(maxlen=180);self.stability=Stability.for_device(self.follower);self.packets={}
        self.preview_sequences={};self.observation_tick=0
        self.store=SnapshotStore(self.project,session_id=plan.output_path.name.replace('-','_'),model=plan.resolved_inputs['robot_model']['path'],mapping=self.follower.precision_mapper.metadata())
        self.state='DISCONNECTED';self.terminal=False;self.closing=False;self.cancelled=False;self.renderer=None;self.snapshots=[];self.seen=set()
        self.created_ns = time.monotonic_ns()
        self.last_heartbeat = None
        self.writer=snapshot_writer(self.store);self.capture_queue=CaptureQueue(self,paired=True)
        self.teleoperation=None;self.control=None;self.control_history=deque(maxlen=300);self.last_error=None;self.connection_times_ns={}
        if 'leader'in devices:
            from .calibration import joint_specs
            bounds={n:e['limits']for n,e in joint_specs(plan.resolved_inputs['robot_model']['path']).items()}
            self.teleoperation=Teleoperation(devices['leader'],self.follower,model_bounds=bounds,session_id=plan.output_path.name,
                                              device_source=plan.effective_settings['execution']['device_source'], plan=plan)
            self.control=TeleoperationLoop(self.teleoperation, record=False, cameras=cameras, keep_diagnostics=True)
    def emit(self,*,tick=None,**progress):
        payload={'progress':{**control_progress(self, progress),'device_source':self.plan.effective_settings['execution']['device_source'],
            'teleoperation_available':self.teleoperation is not None,
            'teleoperation_reason':''if self.teleoperation else'Leader/Precision 구성이 없어 관측만 가능합니다. Capture의 장치 설정에서 Leader를 선택하세요.',
            'snapshots':len(self.snapshots)}}
        if self.recording:
            payload['progress']['p2'] = self.recording.progress()
        if tick is not None:payload['tick']=tick
        self.events({'kind':'status','payload':payload})
    def ack(self,c,status='completed',reason=None):
        self.events({'kind':'command_ack','payload':{'command_id':c['command_id'],'status':status,**({'reason':reason}if reason else{})}})
    def connect(self, commands=None):
        self.state='CONNECTING';self.connection_times_ns['connect_started']=time.monotonic_ns()
        self.emit(connection_phase='scene_check',capture_reason='Scene 검사와 저장 Worker 준비 중')
        try:
            writer, self.writer = self.writer, None
            self.writer = start_snapshot_writer(writer)
            self.connection_times_ns['writer_ready']=time.monotonic_ns();self.emit(connection_phase='devices')
            for role,device in self.devices.items():
                self.connection_times_ns[role+'_connect_started']=time.monotonic_ns();device.connect();self.connection_times_ns[role+'_connected']=time.monotonic_ns()
            self.emit(connection_phase='cameras')
            for role,camera in self.cameras.items():
                self.connection_times_ns[role+'_camera_start']=time.monotonic_ns();camera.start()
            if not await_session_cameras(self, commands):return
            from ..recipe import verify_prepared_inputs
            self.connection_times_ns['input_verify_started']=time.monotonic_ns();verify_prepared_inputs(self.plan)
            self.connection_times_ns['input_verified']=time.monotonic_ns();self.emit(connection_phase='sim_initialization')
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
                    raise ValueError('저속 이동 중에는 캡처와 설정 변경을 사용할 수 없습니다')
                if c['kind'] in ('p2_stop','p2_cancel'):
                    if not self.recording or self.recording.status != 'recording':
                        raise ValueError('진행 중인 녹화가 없습니다.')
                    if c['kind']=='p2_cancel':
                        self.recording.finish('cancelled','녹화 취소')
                    elif (self.state != 'TELEOP_ACTIVE' or not self.teleoperation.active
                          or self.teleoperation.cancelled() or self.capture_queue.render_error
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
                            or self.teleoperation.cancelled() or self.capture_queue.jobs or self.capture_queue.render_error
                            or not {'side','wrist'} <= self.cameras.keys()
                            or any(getattr(camera,'error',None) for camera in self.cameras.values())
                            or self.renderer.correction_enabled or not self.renderer.last_live):
                        raise ValueError('보정 전 영상과 Teleop 추종 상태, 캡처 대기열을 확인하세요.')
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
                if c['kind']=='session_import':self.capture_queue.retry(c);continue
                if c['kind']!='session_snapshot':raise ValueError('Unsupported Real/Sim session command')
                if self.closing or self.state not in('OBSERVING','TELEOP_ACTIVE'):raise ValueError('Wait for Real/Sim connection')
                self.capture_queue.request(c)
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
        t = read_feedback(self.devices['follower'], self.control, self.history, self.stability)
        self.packets={n:c.nearest(t,not_after=True,copy_rgb=False)for n,c in self.cameras.items()};self.observed_at=time.monotonic_ns()
    def observe(self):
        self.read_observation();t=self.history[-1]['timestamp_ns'];self.collect_control()
        if 'first_real_frames'not in self.connection_times_ns and all(p is not None for p in self.packets.values()):
            self.connection_times_ns['first_real_frames']=time.monotonic_ns()
        if not self.capture_queue.render_error:
            try:
                request=self.renderer.observe(self.history[-1]['q_measured']);result=self.renderer.poll()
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
                if result is not None:self.capture_queue.rendered(result)
            except Exception as error:
                if self.state=='CONNECTING':raise
                if self.recording:self.recording.finish('incomplete',str(error))
                self.capture_queue.renderer_failed(error);self.emit(error='Sim renderer: '+str(error))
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
        reason=capture_reason(self.history,self.stability,self.packets,self.store.last_sequences,busy=False)
        correction = (getattr(self.renderer,'ready',None) or {}).get('joint_correction',{})
        correction = {**correction, 'enabled':bool(correction.get('available') and getattr(self.renderer,'correction_enabled',False))}
        self.emit(tick=self.observation_tick,q_measured=self.history[-1]['q_measured'],raw=self.history[-1]['raw'],capture_ready=not reason,capture_reason=reason or'최신 측정 관절값으로 Real/Sim Capture할 수 있습니다',
            joint_correction=correction,
            simulation=None if self.renderer.last_live is None else {key:self.renderer.last_live[key] for key in ('applied_sim_joint_rad','sim_target_joint_rad','sim_joint_delta_rad','physics_steps','simulation_time_s','state_application','sync_mode','effective_joint_rad','effective_calibration_sha256')if key in self.renderer.last_live},
            camera_timing={n:None if p is None else {**self.cameras[n].statistics(),'age_ms':(time.monotonic_ns()-p['read_end']['monotonic_ns'])/1e6,'joint_skew_ms':(p['read_end']['monotonic_ns']-t)/1e6}for n,p in self.packets.items()},
            render_timing=None if self.renderer.last_live is None else {'render_ms':self.renderer.last_live['render_ms'],'age_ms':(time.monotonic_ns()-self.renderer.last_live['sim_timestamp']['monotonic_ns'])/1e6})
        self.observation_tick+=1
        self.poll_save()
    def poll_save(self):
        self.capture_queue.poll()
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
        # Pending Pair publications still read PNGs owned by the renderer.
        try:
            close_capture_writer(self.capture_queue, self.writer)
        except Exception as error:errors.append(str(error))
        if self.renderer:
            try:self.renderer.close()
            except Exception as error:errors.append(str(error))
        finish_session(self, errors, 'real_sim_close')


def run(plan,*,events,commands):
    from ..recipe import verify_prepared_inputs
    from ..run import StageResult
    from .session_devices import construct
    verify_prepared_inputs(plan);devices,cameras,_=construct(plan)
    session=None;error=None; saved=False
    try:
        session=RealSimSession(plan,devices,cameras,events=events)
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
                report={'state':session.state if session else'FAILED','error':error or(session.last_error if session else None),'scene_identity':dict(plan.scene_identity),'snapshots':session.snapshots if session else[],
                'pending_snapshot':next((r['pending']for r in session.capture_queue.pending_records()if r.get('pending')),None)if session else None,'pending_captures':session.capture_queue.pending_records()if session else[],'hardware_connected':plan.effective_settings['execution']['device_source']=='hardware',
                **control_diagnostics(session.control if session else None),
                'recent_control_records':list(session.control_history)if session else[],
                'motion_verified':False,
                'stop_policy':'hold_present_release_session_torque_on_disconnect','motion_stop':devices['follower'].supervised_stop}
                report['connection_times_ns']=session.connection_times_ns if session else{}
                if report['error']or report['snapshots']or report['pending_snapshot']or report['pending_control_rows']or report['state']=='FAILED':
                    with session_output(plan, events) as destination:
                        atomic_json(destination(), report)
                        saved = True
    refs = (str(plan.output_path),) if saved else ()
    return StageResult('cancelled'if session.cancelled else'completed',refs,0,{'snapshots':len(session.snapshots),'saved':bool(refs),'motion_verified':False})
