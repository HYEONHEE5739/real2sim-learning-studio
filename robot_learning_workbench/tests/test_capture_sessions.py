"""Capture sessions contracts and regressions."""

import copy
import io
import json
import numpy as np
import os
import pytest
import signal
import subprocess
import sys
import time
import yaml

from authoring_fixture import observation_recipe
from collections import deque
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path
from real2sim_builder.capture import import_session, load_session
from real2sim_builder.project import Project
from robot_learning_workbench.recipe import prepare_recipe, read_recipe
from robot_learning_workbench.robot import capture as c, render_transport, snapshots
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.robot.capture import save_session, snapshot_state
from robot_learning_workbench.robot.devices import CameraReader, DeviceError
from robot_learning_workbench.robot.real_sim import RealSimSession
from robot_learning_workbench.robot.session import HardwareSession
from robot_learning_workbench.robot.session_devices import construct
from robot_learning_workbench.robot.supervised import Teleoperation
from test_calibration_contract import bound, OLD
from test_runner_protocol import session_recipe
from threading import Event
from types import SimpleNamespace, SimpleNamespace as NS


# Capture contract

@pytest.mark.parametrize('kind', ['sdk_observation', 'follower'])
def test_capture_rechecks_recovery_after_serial_lease(tmp_path, monkeypatch, kind):
    from robot_learning_workbench.robot import devices, registration, scene_observation, sdk_calibration
    cal = tmp_path/'devices'/'test'/'calibration'/'sdk.json'
    cal.parent.mkdir(parents=True)
    cal.write_bytes(b'{}')
    spec = dict(calibration_path=str(cal), usb_identity={'serial':'fake'})
    port = '/fake'
    calls = []
    def lease(selected):
        assert selected == port
        journal = sdk_calibration._journal_path(tmp_path, spec)
        journal.parent.mkdir()
        journal.write_bytes(b'{}')
        return NS(close=lambda:calls.append('closed'))
    bus = NS(port=port, is_connected=False, connect=lambda:pytest.fail('must not open a pending device'))
    sdk = NS(bus=bus)
    monkeypatch.setattr(registration, 'resolve_serial', lambda _:port)
    if kind=='sdk_observation':
        monkeypatch.setattr(scene_observation, 'serial_lease', lease)
        reader = scene_observation.SDKObservation(sdk, spec, cal)
    else:
        from test_device_lifecycle import robot_lifecycle_make
        monkeypatch.setattr(devices, 'serial_lease', lease)
        reader, _, trace = robot_lifecycle_make(tmp_path)
        reader.bus = bus
        reader.read_only = True
        reader.calibration_path = cal
        reader.usb_identity = spec['usb_identity']
    with pytest.raises((ValueError, DeviceError), match='복구 미확인'):
        reader.connect()
    assert calls==['closed']


def pair(now=200000000,arm=.035,gripper=2.,camera_time=0):
    stability={'stable':True,'window_start_ns':-1000000000,'window_end_ns':1000000000}
    frame={'read_start':{'monotonic_ns':camera_time},'read_end':{'monotonic_ns':camera_time}}
    return c.assess_pair({'real_side':frame,'real_wrist':frame},{'monotonic_ns':0},
      {'start':{'monotonic_ns':0},'end':{'monotonic_ns':0}},stability,stability,
      {'max_arm_error_rad':arm,'gripper_error_percentage_points':gripper},now)

def test_camera_nearest_copies_and_does_not_claim_freshness():
    reader=CameraReader(NS(),device='fake',resolution=(3,2))
    assert reader.nearest() is None
    reader.frames.append({'rgb':np.ones((2,3,3),np.uint8),'read_end':{'monotonic_ns':0}})
    packet=reader.nearest(10**12);packet['rgb'][:]=0
    assert reader.frames[0]['rgb'].all()
    reader.error='fake error'
    with pytest.raises(DeviceError):reader.nearest()

def test_camera_close_reports_live_thread_even_if_disconnect_returns():
    trace=[];camera=NS(is_connected=True,disconnect=lambda:trace.append('disconnect'))
    reader=CameraReader(camera,device='fake',resolution=(3,2))
    reader.thread=NS(ident=1,join=lambda timeout:trace.append(timeout),is_alive=lambda:True)
    with pytest.raises(DeviceError) as e:reader.close()
    assert trace==[1.5] and e.value.effect=='unknown'

@pytest.fixture
def capture_contract_snapshot():
    _,m=bound('follower')
    bounds=m.command_limits({n:e['limits'] for n,e in m.profile['joints'].items()})
    native=m.urdf_to_calibrated({n:sum(v)/2 for n,v in bounds.items()})
    history=[];s=c.Stability();end=1000000000
    for i in range(8):
        t=end-(7-i)*100000000;history.append({'timestamp_ns':t,'native':dict(native)});s.add(t,m.calibrated_to_urdf(native))
    packet=lambda t:{'monotonic_ns':t,'unix_ns':t+1000000000}
    state={'joint_names':list(JOINTS),'sim_joint_mapping':m.metadata(),'physical_follower_measured_joint_state':native,
      'measured_samples':history,'real_stability':s.assess(),'precision_observation_only':True,'sent_target':None,
      'timestamps':{'follower':{'start':packet(end-1000000),'end':packet(end)},'real_cameras':{
        'real_'+n:{'read_start':packet(end-25000000-2000000),'read_end':packet(end-25000000),'sequence':1} for n in ('side','wrist')}}}
    profile={'cameras':{n:{'resolution':[64,48],'K':[[500,0,32],[0,500,24],[0,0,1]],'distortion':[0]*5,'T_parent_camera':np.eye(4).tolist(),'parent':'world'} for n in ('side','wrist')}}
    image=np.repeat((np.indices((48,64)).sum(0)%2*255).astype(np.uint8)[:,:,None],3,axis=2)
    return state,{'real_side':image,'real_wrist':image.copy()},profile

def test_snapshot_measured_commands_identity_and_owned_metadata(capture_contract_snapshot):
    state,images,profile=capture_contract_snapshot
    measured,observed,warnings=c.prepare_snapshot(state,images,profile,now_ns=1010000000)
    assert not warnings and measured['q_command'] is None and measured['hardware_synchronized'] is False
    assert [r['camera'] for r in observed]==['side','wrist'] and all(r['eligible'] for r in observed)
    assert measured['mapping_sha256']==state['sim_joint_mapping']['sha256']
    before=copy.deepcopy(measured);state['timestamps']['follower']['end']['monotonic_ns']=0
    assert measured==before

@pytest.mark.parametrize('bad',['moving','stale','future','skew','resolution','float_image','missing_history','passive_command','unknown_mapping','order','nonfinite','nan_pair'])
def test_snapshot_rejects_false_sensor_evidence(capture_contract_snapshot,bad):
    state,images,profile=capture_contract_snapshot
    if bad=='moving':state['real_stability']['stable']=False
    elif bad=='stale':state['timestamps']['real_cameras']['real_side']['read_end']['monotonic_ns']=700000000
    elif bad=='future':state['timestamps']['real_cameras']['real_side']['read_end']['monotonic_ns']=1100000000
    elif bad=='skew':state['timestamps']['real_cameras']['real_side']['read_end']['monotonic_ns']=850000000
    elif bad=='resolution':images['real_side']=images['real_side'][:20]
    elif bad=='float_image':images['real_side']=images['real_side'].astype(float)
    elif bad=='missing_history':state['measured_samples']=[]
    elif bad=='passive_command':state['sent_target']=state['physical_follower_measured_joint_state']
    elif bad=='unknown_mapping':state['sim_joint_mapping']={'schema':'UNKNOWN'}
    elif bad=='order':state['joint_names'].reverse()
    elif bad=='nonfinite':state['physical_follower_measured_joint_state']['gripper']=np.nan
    else:
        with pytest.raises(ValueError):pair(arm=np.nan)
        return
    with pytest.raises(ValueError):c.prepare_snapshot(state,images,profile,now_ns=1010000000)

def test_low_laplacian_variance_is_recorded_without_excluding_stable_view(capture_contract_snapshot):
    state,images,profile=capture_contract_snapshot
    images['real_wrist'][:]=0
    _,observed,warnings=c.prepare_snapshot(state,images,profile,now_ns=1010000000)
    assert observed[1]['camera']=='wrist' and observed[1]['blur_variance']==0
    assert all(image['eligible'] for image in observed)
    assert not warnings

def test_real_fake_camera_thread_bounded_and_released():
    calls=[];gate=Event()
    def read():gate.wait(.002);return np.zeros((2,3,3),np.uint8)
    camera=NS(is_connected=False,read=read)
    def connect():camera.is_connected=True;calls.append('connect')
    def disconnect():camera.is_connected=False;calls.append('disconnect');gate.set()
    camera.connect=connect;camera.disconnect=disconnect
    reader=CameraReader(camera,device='fake',resolution=(3,2));reader.start()
    import time
    until=time.monotonic()+2
    while reader.nearest() is None and time.monotonic()<until:gate.wait(.002)
    assert reader.nearest() is not None
    reader.close();reader.close();assert calls==['connect','disconnect'] and not reader.thread.is_alive()

def test_partial_profile_uses_raw_gripper_evidence_beyond_sdk_saturation():
    from robot_learning_workbench.robot.calibration import PrecisionMapper,raw_from_native
    _,full=bound('follower');p=copy.deepcopy(full.profile);p['joints']={'shoulder_pan':p['joints']['shoulder_pan']};mapper=PrecisionMapper(p)
    native=dict.fromkeys(JOINTS,0.);specs={n:e['motor'] for n,e in full.profile['joints'].items()}
    raw={n:raw_from_native(native[n],specs[n]) for n in JOINTS};raw['gripper']=specs['gripper']['calibration']['range_max']+10;native['gripper']=100
    q=c.observed_positions(mapper,native,raw=raw,motor_specs=specs)
    assert q['gripper']>np.deg2rad(100)

def test_camera_preview_shares_owned_readonly_rgb_even_if_sdk_reuses_buffer():
    from threading import Event
    import numpy as np

    rgb = np.full((2, 3, 3), 72, np.uint8)
    done = Event()

    def read():
        done.set()
        return rgb

    reader = CameraReader(NS(read=read, is_connected=False), device='reusing-sdk', resolution=(3, 2))
    reader.stop = done
    reader._run()
    rgb.fill(0)
    first, second = reader.nearest(copy_rgb=False), reader.nearest(copy_rgb=False)
    assert first['rgb'] is second['rgb']
    assert np.all(first['rgb'] == 72)
    with pytest.raises(ValueError):
        first['rgb'].setflags(write=True)
    first['read_end']['monotonic_ns'] = -1
    assert second['read_end']['monotonic_ns'] >= 0


# Capture evidence batch

def test_snapshot_registration_reads_the_evidence_index_once(tmp_path,monkeypatch):
    from real2sim_builder import files
    with capture_evidence_batch_active_session(tmp_path,'scene_prepare')as(session,events,pending):
        session.control.stop();reads=[];read=files.read
        def counted(path,*args,**kwargs):
            if Path(path)==session.project.root/'input/evidence.yaml':reads.append(str(path))
            return read(path,*args,**kwargs)
        for name,module in list(sys.modules.items()):
            if name.startswith('real2sim_builder')and getattr(module,'read',None)is read:monkeypatch.setattr(module,'read',counted)
        result=session.store.finish(pending)
        assert result['status']=='SAVED'
        assert len(reads)==1,f'One capture needlessly parsed the same index {len(reads)} times'

def test_pair_context_is_stored_once_and_old_consumers_receive_complete_fields(tmp_path):
    from real2sim_builder.files import read,sha
    with capture_evidence_batch_active_session(tmp_path,'scene_prepare')as(session,events,pending):
        session.control.stop()
        rendered=dict(images={n:np.full((480,640,3),90,np.uint8)for n in('side','wrist')},
            measured_q_rad=pending['sample']['q_measured'],applied_sim_joint_rad=pending['sample']['q_measured'],
            scene_identity={'manifest_sha256':'a'*64},engine='synthetic',sim_cameras={},joint_mapping=session.store.mapping,
            sim_timestamp={'monotonic_ns':pending['sample']['timestamp_ns']},runtime_profile={'padding':'x'*80_000})
        result=session.store.finish(pending,rendered=rendered)
        index=read(session.project.root/'input/evidence.yaml')
        assert len(index['images'])==2
        assert all('runtime_baseline'not in row and row['runtime_baseline_ref']for row in index['images'])
        assert (session.project.root/'input/evidence.yaml').stat().st_size<16_000
        expanded=session.project.evidence
        for row in expanded['images']:
            baseline=row['runtime_baseline']
            assert baseline['runtime_profile']==rendered['runtime_profile']
            assert baseline['joint_mapping']==session.store.mapping
            assert baseline['scene_identity']==rendered['scene_identity']
            assert baseline['sha256']==sha(session.project.root/baseline['path'])
        before=copy.deepcopy(index)
        session.project.write_evidence(expanded)
        assert read(session.project.root/'input/evidence.yaml')==before
        pair=Path(result['path'])/'pair.json';pair.write_text('{}')
        with pytest.raises(ValueError,match='hash mismatch'):session.project.evidence

def test_sealed_raw_capture_can_be_recovered_after_its_session_owner_closed(tmp_path):
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    from real2sim_builder.files import sha
    from real2sim_builder.capture import load_session
    with capture_evidence_batch_active_session(tmp_path,'scene_prepare')as(session,events,pending):
        root=Path(pending['staging']);before={str(p.relative_to(root)):sha(p)for p in root.rglob('*')if p.is_file()}
        project=session.project;q=pending['sample']['q_measured']
    result=SnapshotStore.recover(project,root)
    final=Path(result['path'])
    assert result['status']=='SAVED'and result['paired']is False
    assert before=={str(p.relative_to(final)):sha(p)for p in final.rglob('*')if p.is_file()}
    assert load_session(final)[1][0]['q_measured']==q
    assert SnapshotStore.recover(project,final)['registration']['status']=='ALREADY_REGISTERED'


# Capture request queue

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_two_capture_clicks_are_observed_before_the_first_save_finishes(tmp_path,kind,monkeypatch):
    with capture_evidence_batch_active_session(tmp_path,kind)as(session,events,_):
        original=session.writer.submit;held=[]
        def slow_save(*args,**kwargs):
            future=Future();held.append(future);return future
        monkeypatch.setattr(session.writer,'submit',slow_save)
        try:
            for index in range(2):
                time.sleep(.04)
                session.dispatch([{'kind':'session_snapshot','command_id':'click_'+str(index),'payload':{'requested_ns':time.monotonic_ns()}}])
            accepted=[e['payload']['command_id']for e in events if e['kind']=='command_ack'and e['payload']['status']=='accepted']
            assert accepted==['click_0','click_1'],'The next click was blocked by saving or the stable-pose wait'
            assert len(held)==2 and not any(f.done()for f in held)
            assert session.teleoperation.active
        finally:
            for future in held:future.set_exception(OSError('Controlled test writer shutdown'))
            monkeypatch.setattr(session.writer,'submit',original)

def test_moving_observation_can_be_archived_but_is_never_calibration_eligible(tmp_path):
    import json
    from pathlib import Path
    import numpy as np
    from robot_learning_workbench.robot.capture import snapshot_state
    from real2sim_builder.capture import load_session
    with capture_evidence_batch_active_session(tmp_path,'scene_prepare')as(session,events,pending):
        session.control.stop();follower=session.devices['follower'];measured,interval=follower.read();t=interval['end']['monotonic_ns']
        history=[dict(timestamp_ns=t-30_000_000,q_measured=list(measured.values()),raw=dict(follower.last_raw),feedback_interval=interval),
                 dict(timestamp_ns=t,q_measured=list(measured.values()),raw=dict(follower.last_raw),feedback_interval=interval)]
        packets={n:dict(read_start={'monotonic_ns':t-2_000_000},read_end={'monotonic_ns':t-1_000_000},sequence=2)for n in('side','wrist')}
        state=snapshot_state(follower,history,packets,{'stable':False,'reason':'motion_or_sampling_gap'})
        state.update(capture_policy='observation',captured_host_ns=t)
        raw={n:np.full((480,640,3),37,np.uint8)for n in('real_side','real_wrist')}
        archived=session.store.prepare('moving',state,raw,now_ns=t)
        manifest,samples,_=load_session(archived['staging'])
        assert manifest['capture_policy']=='observation'
        assert samples[0]['quality']['eligible_for_calibration']is False
        assert all(not i['eligible']for i in samples[0]['images'])
        measured=json.loads((Path(archived['staging'])/'state.json').read_text())
        assert measured['real_stability']['stable']is False

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_capture_queue_is_bounded_and_full_is_explicit_without_stopping_teleop(tmp_path,kind,monkeypatch):
    with capture_evidence_batch_active_session(tmp_path,kind)as(session,events,_):
        time.sleep(.06);held=[];original=session.writer.submit
        def slow(*args,**kwargs):
            future=Future();held.append(future);return future
        monkeypatch.setattr(session.writer,'submit',slow)
        sequence=session.teleoperation.sequence
        try:
            for index in range(5):
                time.sleep(.04)
                session.dispatch([dict(kind='session_snapshot',command_id='burst_'+str(index),payload={'requested_ns':time.monotonic_ns()})])
            receipts=[e['payload']for e in events if e['kind']=='command_ack']
            assert [r['command_id']for r in receipts if r['status']=='accepted']==['burst_'+str(i)for i in range(session.capture_queue.capacity)]
            assert any(r['command_id']=='burst_4'and r['status']=='rejected'and 'queue full'in r['reason']for r in receipts)
            assert len(held)==len(session.capture_queue.jobs)==session.capture_queue.capacity
            assert session.teleoperation.active and session.teleoperation.sequence>sequence+2
            assert session.state=='TELEOP_ACTIVE'
        finally:
            for future in held:future.set_exception(OSError('Test queue disposal'))
            monkeypatch.setattr(session.writer,'submit',original)

def test_request_uses_the_recorded_instant_and_never_a_later_frame(tmp_path,monkeypatch):
    from robot_learning_workbench.robot.capture import freeze_capture
    import numpy as np
    with capture_evidence_batch_active_session(tmp_path,'scene_prepare')as(session,events,_):
        session.control.stop();follower=session.devices['follower'];measured,interval=follower.read();t=interval['end']['monotonic_ns']
        session.history.clear()
        session.history.extend(dict(timestamp_ns=t-offset,q_measured=list(measured.values()),raw=dict(follower.last_raw),feedback_interval=interval)for offset in(30_000_000,0))
        for camera in session.cameras.values():
            camera.close()
            camera.frames.clear()
            for number,stamp,color in[(1,t-2_000_000,30),(2,t+20_000_000,200)]:
                camera.frames.append(dict(sequence=number,read_start={'monotonic_ns':stamp-1_000_000},read_end={'monotonic_ns':stamp},rgb=np.full((480,640,3),color,np.uint8)))
        monkeypatch.setattr(session,'read_observation',lambda:None);time.sleep(.03)
        command=dict(command_id='instant',payload={'requested_ns':t})
        state,images,sequences=freeze_capture(session,command,{})
        assert state['captured_host_ns']==state['capture_request']['requested_ns']==t
        assert sequences==dict(side=1,wrist=1)
        assert all(np.all(rgb==30)for rgb in images.values())
        assert all(row['read_end']['monotonic_ns']<=t for row in state['timestamps']['real_cameras'].values())
        with pytest.raises(ValueError,match='request window'):freeze_capture(session,dict(command_id='late',payload={'requested_ns':t-2_000_000_000}),{})

@pytest.mark.parametrize('case',['late_2.88','late_15.17','moving','flat_wrist','skew','no_covered_frame'])
def test_scene_prepare_saves_camera_frames_covered_by_measured_stability(tmp_path,monkeypatch,case):
    import numpy as np
    from real2sim_builder.capture import load_session
    from robot_learning_workbench.robot.capture import freeze_capture

    with capture_evidence_batch_active_session(tmp_path,'scene_prepare') as (session,_,_):
        session.control.stop()
        follower=session.devices['follower']
        follower.read()
        t=time.monotonic_ns()-50_000_000
        session.history.clear()
        for offset in range(600, -1, -30):
            stamp=t-offset*1_000_000
            raw=dict(follower.last_raw)
            if case=='moving' and offset==0:
                raw['shoulder_pan']+=30
            measured=follower.precision_mapper.raw_to_observation(raw)
            interval={'start':{'monotonic_ns':stamp-1_000_000},'end':{'monotonic_ns':stamp}}
            session.history.append(dict(timestamp_ns=stamp,q_measured=list(measured.values()),raw=raw,feedback_interval=interval))
        monkeypatch.setattr(session,'read_observation',lambda:None)
        gray=((np.indices((480,640))//8).sum(axis=0)%2*255).astype(np.uint8)
        sharp=np.repeat(gray[:,:,None],3,axis=2)
        for name,camera in session.cameras.items():
            camera.close()
            camera.frames.clear()
            rgb=np.zeros_like(sharp) if case=='flat_wrist' and name=='wrist' else sharp
            late=2_880_000 if case=='late_2.88' else 15_170_000
            if case in ('moving','flat_wrist'):late=-2_000_000
            stamps=[(2,t-82_000_000),(3,t-32_000_000),(4,t+late)]
            if case=='skew':stamps=[(2,t-105_000_000)]
            if case=='no_covered_frame':stamps=stamps[-1:]
            for seq,end in stamps:
                camera.frames.append(dict(sequence=seq,read_start={'monotonic_ns':end-20_000_000},
                                          read_end={'monotonic_ns':end},rgb=rgb))
        command=dict(command_id='aligned',payload={'requested_ns':t+20_000_000})
        if case=='skew':
            with pytest.raises(ValueError,match='stale or misaligned'):
                freeze_capture(session,command,{})
            return
        state,images,sequences=freeze_capture(session,command,{'side':1,'wrist':1})
        pending=session.store.prepare('aligned',state,images)
        _,samples,_=load_session(pending['staging'])
        expected=case.startswith('late_') or case=='flat_wrist'
        assert samples[0]['quality']['eligible_for_calibration'] is expected
        assert pending['eligible_for_calibration'] is expected
        result=session.store.finish(pending)
        assert result['eligible_for_calibration'] is expected
        if case=='flat_wrist':
            wrist=next(image for image in samples[0]['images'] if image['camera']=='wrist')
            assert wrist['blur_variance']==0 and wrist['eligible']
            from real2sim_builder.agent_workspace import _initial_captures
            images=session.project.read_evidence(resolve=False)['images']
            pairs,excluded=_initial_captures(images,None,None,[],set())
            assert set(pairs)=={'aligned'} and not excluded
            assert all(not row['capture_quality_reasons'] for row in pairs['aligned'])
        elif expected:
            assert sequences=={'side':3,'wrist':3}
            assert all(img['eligible'] for img in samples[0]['images'])
        elif case=='moving':
            assert state['real_stability']['joint_span_deg']['shoulder_pan']>1.0
            assert any('Moving' in reason for reason in pending['quality'])
        else:
            assert any('stable measured coverage' in reason for reason in pending['quality'])

def test_request_timestamp_and_nonterminal_receipt_travel_through_actual_r03(tmp_path):
    import json
    from robot_learning_workbench.run import RunHandle,send_command,_poll_commands,_stage_event,_command
    root=tmp_path/'run';root.mkdir()
    for name in('commands','acks'):(root/name).mkdir()
    (root/'run.json').write_text(json.dumps(dict(request_id='req',stage='capture_session',status='running',phase='running')))
    handle=RunHandle('run','req',root);state=dict(seq=0,seen_commands=set(),command_seq=0,context={})
    command=dict(command_id='click',kind='session_snapshot',payload={'requested_ns':time.monotonic_ns(),'policy':'observation'})
    assert send_command(handle,command).status=='queued'
    assert _poll_commands(root,state,'capture_session')==(command,)
    _stage_event(root,state,dict(kind='command_ack',payload=dict(command_id='click',status='accepted')))
    assert send_command(handle,command).status=='accepted'
    _stage_event(root,state,dict(kind='command_ack',payload=dict(command_id='click',status='completed')))
    assert send_command(handle,command).status=='completed'
    for bad in[{'requested_ns':True},{'requested_ns':-1},{'policy':'made_up'}]:
        with pytest.raises(Exception):_command(dict(command_id='bad',kind='session_snapshot',payload=bad))

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_actual_freshness_failure_during_queued_capture_stays_stopped(tmp_path,kind,monkeypatch):
    with capture_evidence_batch_active_session(tmp_path,kind)as(session,events,pending):
        held=Future();command=dict(kind='session_snapshot',command_id='slow',payload={})
        job=queued_writer(session,held,'finish',pending,command)
        try:
            control=session.teleoperation;target=control._target
            def slow_target(*, step_bounds=None):
                time.sleep(.12)
                return target(step_bounds=step_bounds)
            monkeypatch.setattr(control,'_target',slow_target)
            deadline=time.monotonic()+2
            while control.active:
                assert time.monotonic()<deadline
                time.sleep(.01)
            (session.record_control if kind=='scene_prepare'else session.collect_control)()
            assert session.state=='OBSERVING'
            assert 'Stale feedback'in control.last_attempt['error']
            assert control.last_attempt['timing_ms']['feedback_age']>100
        finally:
            held.set_exception(OSError('Capture test failed after safety stop'))
            (session.poll_capture if kind=='scene_prepare'else session.poll_save)()
        assert not control.active and session.state=='OBSERVING'
        assert session.capture_queue.failed[job['id']]['pending']is pending

def test_unbound_registration_keeps_each_camera_aligned_q_for_moving_capture(tmp_path):
    import numpy as np
    from robot_learning_workbench.robot.capture import snapshot_state
    from real2sim_builder.capture import load_session
    with capture_evidence_batch_active_session(tmp_path,'scene_prepare')as(session,events,_):
        session.control.stop();f=session.devices['follower'];_,interval=f.read();t=interval['end']['monotonic_ns'];history=[]
        for offset,delta in[(80_000_000,0),(0,20)]:
            raw=dict(f.last_raw);raw['shoulder_pan']+=delta
            measured=f.precision_mapper.raw_to_observation(raw)
            history.append(dict(timestamp_ns=t-offset,q_measured=list(measured.values()),raw=raw,feedback_interval=interval))
        packets={n:dict(sequence=2,read_start={'monotonic_ns':t-41_000_000},read_end={'monotonic_ns':t-40_000_000})for n in('side','wrist')}
        state=snapshot_state(f,history,packets,{'stable':False,'reason':'motion_or_sampling_gap'})
        state.update(captured_host_ns=t,capture_policy='observation')
        pending=session.store.prepare('moving_interpolation',state,{n:np.full((480,640,3),37,np.uint8)for n in('real_side','real_wrist')},now_ns=t)
        result=session.store.finish(pending);_,samples,_=load_session(result['path'])
        expected=samples[0]['images'][0]['q_measured']
        assert expected!=samples[0]['q_measured']
        assert all(row['q_measured']==expected and row['eligible']is False for row in session.project.evidence['images'])

def test_writer_submission_failure_after_sim_result_releases_queue_and_keeps_raw(tmp_path,monkeypatch):
    from pathlib import Path
    with capture_evidence_batch_active_session(tmp_path,'real_sim')as(session,events,pending):
        job=queued_writer(session,None,'finish',pending,dict(kind='session_snapshot',command_id='submitted',payload={}))
        job['phase']='SIM_PAIR';session.capture_queue.rendering=job['id']
        def refused(*a,**k):raise OSError('Writer refused a postprocess job')
        monkeypatch.setattr(session.writer,'submit',refused)
        session.capture_queue.rendered({'id':job['id']})
        assert not session.capture_queue.jobs and session.capture_queue.rendering is None
        assert session.capture_queue.failed[job['id']]['pending']is pending
        assert Path(pending['staging'],'COMPLETE').is_file()
        assert session.teleoperation.active


# Capture save continuity

class NoRender:
    """The save-result handler does not need to render or touch a GPU."""
    def close(self):pass

@contextmanager
def active_session(tmp_path,kind):
    path,project,spec=session_recipe(tmp_path)
    spec['inputs']['source_robot_model']=str(OLD)
    path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));plan.output_path.mkdir()
    devices,cameras,bounds=construct(plan);events=[]
    session=(HardwareSession(plan,devices,cameras,bounds,events=events.append)
             if kind=='scene_prepare'else RealSimSession(plan,devices,cameras,events=events.append))
    # Connect the explicit memory devices only. RealSimSession.connect would
    # spawn a renderer; that separate boundary is intentionally not exercised.
    for device in devices.values():device.connect()
    session.state='OBSERVING'
    if kind=='real_sim':session.renderer=NoRender()
    try:
        # Seal an actual measured-observation-format capture before activation;
        # all observations are synthetic, the SnapshotStore/Reader are real.
        follower=devices['follower'];measured,interval=follower.read();t=interval['end']['monotonic_ns']
        history=[dict(timestamp_ns=t-(6-i)*100_000_000,q_measured=list(measured.values()),raw=dict(follower.last_raw),feedback_interval=interval)for i in range(7)]
        packets={n:dict(read_start={'monotonic_ns':t-2_000_000},read_end={'monotonic_ns':t-1_000_000},sequence=1)for n in('side','wrist')}
        state=snapshot_state(follower,history,packets,dict(stable=True,window_start_ns=t-600_000_000,window_end_ns=t))
        pending=session.store.prepare('sealed_observation',state,{n:np.full((480,640,3),37,np.uint8)for n in('real_side','real_wrist')},now_ns=t)
        if kind=='scene_prepare':
            from robot_learning_workbench.robot.telemetry import Recorder
            session.recorder=Recorder(plan,follower)
        for camera in session.cameras.values():
            camera.start()
        deadline = time.monotonic() + 2
        while any(camera.nearest() is None for camera in session.cameras.values()):
            assert time.monotonic() < deadline
            time.sleep(.002)
        session.dispatch([dict(kind='session_heartbeat', command_id='heartbeat', payload={'timestamp_ns': time.monotonic_ns()})])
        session.control.start('explicit_start');session.state='TELEOP_ACTIVE'
        yield session,events,pending
    finally:
        # The completed fault Future has already been consumed by the test.
        session.close()

def queued_writer(session,future,phase,pending,command):
    job=dict(id=pending['id'],command=command,phase='QUEUED'if phase=='prepare'else'REGISTERING',
        pending=pending if phase=='finish'else None,future=future,sample=pending['sample'],
        request=dict(requested_ns=time.monotonic_ns(),clock_domain='host_monotonic_ns'),times={})
    session.capture_queue.jobs[job['id']]=job
    return job

def complete_writer(session,kind,future,phase,pending,command):
    """Deliver a real Future through the shared production save-result queue."""
    job=queued_writer(session,future,phase,pending,command)
    (session.poll_capture if kind=='scene_prepare'else session.poll_save)()
    return job

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
@pytest.mark.parametrize('phase',['prepare','finish'])
def test_capture_io_failure_retains_connection_and_existing_teleop_authorization(tmp_path,kind,phase):
    with active_session(tmp_path,kind)as(session,events,pending):
        sealed=Path(pending['staging']);before={str(p.relative_to(sealed)):p.read_bytes()for p in sealed.rglob('*')if p.is_file()}
        activation=session.teleoperation.last_activation.copy();sequence=session.teleoperation.sequence
        future=Future();future.set_exception(OSError('injected capture disk/import error'))
        command=dict(kind='session_snapshot',command_id='save_failed',payload={})
        complete_writer(session,kind,future,phase,pending,command)

        assert session.teleoperation.active,'A Capture disk error unexpectedly stopped the already-authorized Teleop loop'
        assert not session.terminal and all(d.bus.is_connected for d in session.devices.values())
        assert session.state=='TELEOP_ACTIVE'
        assert session.teleoperation.last_activation==activation
        assert before=={str(p.relative_to(sealed)):p.read_bytes()for p in sealed.rglob('*')if p.is_file()}
        assert session.capture_queue.failed[pending['id']]['pending']is(pending if phase=='finish'else None)
        assert any(e['kind']=='command_ack'and e['payload'].get('command_id')=='save_failed'and e['payload']['status']=='rejected'for e in events)
        # Progress uses the same running owner; no fresh teleop_start or implicit
        # reactivation is permitted after an ordinary save failure.
        deadline=time.monotonic()+.5
        while session.teleoperation.sequence<=sequence:
            time.sleep(.005)
            assert time.monotonic()<deadline

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_capture_device_fault_still_revokes_motion_authorization(tmp_path,kind):
    with active_session(tmp_path,kind)as(session,events,pending):
        future=Future();future.set_exception(DeviceError('device_identity','model/feedback identity invalid',effect='not_applied'))
        command=dict(kind='session_snapshot',command_id='device_failed',payload={})
        complete_writer(session,kind,future,'finish',pending,command)
        assert not session.teleoperation.active
        assert session.state=='OBSERVING'
        assert session.capture_queue.failed[pending['id']]['pending']is pending
        assert Path(pending['staging']).is_dir()

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_stop_precedence_is_preserved_while_a_capture_write_is_pending(tmp_path,kind):
    with active_session(tmp_path,kind)as(session,events,pending):
        queued=dict(kind='session_snapshot',command_id='capture_after_stop',payload={})
        stopped=dict(kind='teleop_stop',command_id='explicit_stop',payload={})
        session.dispatch([queued,stopped])
        assert not session.teleoperation.active
        assert any(e['kind']=='command_ack'and e['payload'].get('command_id')=='capture_after_stop'and e['payload']['status']=='rejected'for e in events)
        assert Path(pending['staging']).is_dir()

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_pending_capture_writer_keeps_the_existing_control_owner_progressing(tmp_path,kind):
    with active_session(tmp_path,kind)as(session,events,pending):
        future=Future()
        command=dict(kind='session_snapshot',command_id='slow_capture',payload={})
        job=queued_writer(session,future,'finish',pending,command)
        poll=session.poll_capture if kind=='scene_prepare'else session.poll_save
        drain=session.record_control if kind=='scene_prepare'else session.collect_control
        sequence=session.teleoperation.sequence;activation=session.teleoperation.last_activation.copy()
        try:
            # A writer that remains pending for many control cycles must not
            # wait() on the session thread or require fresh motion permission.
            for _ in range(8):
                session.dispatch([dict(kind='session_heartbeat',command_id='heartbeat',payload={'timestamp_ns':time.monotonic_ns()})])
                poll();drain();time.sleep(.035)
            assert session.teleoperation.active
            assert session.teleoperation.sequence>sequence+2
            assert session.teleoperation.last_activation==activation
            assert not session.terminal and session.capture_queue.jobs[pending['id']]['pending']is pending
        finally:
            # The fake boundary owns no filesystem transaction to complete.
            session.capture_queue.jobs.pop(job['id'])


# Capture storage performance

def test_unpaired_capture_publication_keeps_the_sealed_manifest_bytes(tmp_path):
    from pathlib import Path
    from real2sim_builder.capture import load_session
    with active_session(tmp_path,'scene_prepare')as(session,events,pending):
        before=(Path(pending['staging'])/'capture_manifest.yaml').read_bytes()
        result=session.store.finish(pending)
        assert (Path(result['path'])/'capture_manifest.yaml').read_bytes()==before
        manifest,rows,_=load_session(result['path'])
        assert manifest['schema']=='real2sim.snapshot/1'
        assert rows[0]['q_measured']==pending['sample']['q_measured']


# Capture workload isolation

def cpu_workload(marker):
    """No hardware: a process-local C wait that deliberately retains the GIL."""
    import ctypes
    library=ctypes.PyDLL(None)
    sleep=library.usleep;sleep.argtypes=[ctypes.c_uint];sleep.restype=ctypes.c_int
    Path(marker).write_text(str(os.getpid()))
    sleep(160_000)
    return os.getpid()

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_capture_cpu_work_cannot_expire_fresh_control_feedback(tmp_path,kind):
    with capture_evidence_batch_active_session(tmp_path,kind)as(session,events,pending):
        # Release the running memory serial owner before the one-cycle probe;
        # there is never concurrent SDK access. Starting this new controller is
        # explicit test authorization, never production automatic reactivation.
        session.control.stop()
        marker = tmp_path / 'capture-cpu-started'
        # Warm the callable as well as the process so unpickling does not
        # import the test module inside the timed feedback cycle.
        writer_pid = session.writer.submit(cpu_workload, str(marker)).result(timeout=10)
        assert writer_pid != os.getpid()
        marker.unlink()
        leader=session.devices['leader'];follower=session.devices['follower']
        control=Teleoperation(leader,follower,model_bounds={n:e['limits']for n,e in follower.profile['joints'].items()},session_id='isolation_probe')
        control.heartbeat(time.monotonic_ns())
        control.start(command_id='explicit_isolation_probe')
        target=control._target;future=None
        def target_during_capture(*, step_bounds=None):
            nonlocal future
            # Teleoperation.tick already read fresh Follower feedback here.
            future=session.writer.submit(cpu_workload,str(marker))
            deadline=time.monotonic()+5
            while not marker.exists():
                if future.done():future.result()
                assert time.monotonic()<deadline,'Capture workload did not start'
                time.sleep(.001)
            return target(step_bounds=step_bounds)
        control._target=target_during_capture
        try:
            row=control.tick()
            assert control.active and row['sequence']==1
            assert control.last_attempt['send_begin_ns']-row['feedback_interval']['end']['monotonic_ns']<=100_000_000
            assert not future.done(), 'Control waited for the capture workload'
        finally:
            control.stop()
            if future is not None:future.result(timeout=10)

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_two_actual_capture_transactions_keep_authorized_control_and_join_writer(tmp_path,kind,monkeypatch):
    """Real writer/Reader/Project, memory serial/cameras; only render is synthetic."""
    import yaml
    from test_runner_protocol import session_recipe
    from test_calibration_contract import OLD
    from robot_learning_workbench.recipe import prepare_recipe,read_recipe
    from robot_learning_workbench.robot.session_devices import construct
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.real_sim import RealSimSession
    from real2sim_builder.project import Project
    from real2sim_builder.capture import load_session

    class FrozenRender:
        def __init__(self,*_):
            self.last_live={'applied_sim_joint_rad':[0.]*6,'sim_target_joint_rad':[0.]*6,'sim_joint_delta_rad':[0.]*6,
                'physics_steps':0,'simulation_time_s':0.,'state_application':'native_measured_joint_state',
                'render_ms':0.,'sim_timestamp':{'monotonic_ns':time.monotonic_ns()}}
            self.capture_id=None;self.closed=False
        def observe(self,q):pass
        def capture(self,pending):self.capture_id=pending['id'];self.q=pending['sample']['q_measured']
        def poll(self):
            if self.capture_id is None:return None
            identifier=self.capture_id;self.capture_id=None
            return dict(id=identifier,images={n:np.full((480,640,3),90,np.uint8)for n in('side','wrist')},
                measured_q_rad=self.q,applied_sim_joint_rad=self.q,scene_identity={'manifest_sha256':'a'*64},
                engine='synthetic',sim_timestamp={'monotonic_ns':time.monotonic_ns()},sim_cameras={},joint_mapping={})
        def release_capture(self,_):return []
        def close(self):self.closed=True

    monkeypatch.setattr('robot_learning_workbench.robot.real_sim.RenderProcess',FrozenRender)
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));plan.output_path.mkdir();devices,cameras,bounds=construct(plan);events=[]
    session=(HardwareSession(plan,devices,cameras,bounds,events=events.append)if kind=='scene_prepare'
             else RealSimSession(plan,devices,cameras,events=events.append))
    writer_pid=None
    def cycle():
        session.dispatch([dict(kind='session_heartbeat',command_id='heartbeat',payload={'timestamp_ns':time.monotonic_ns()})])
        session.observe()
        if kind=='scene_prepare':session.poll_capture()
        time.sleep(1/30)
    try:
        session.connect();writer_pid=session.writer.submit(os.getpid).result(timeout=10)
        assert writer_pid!=os.getpid(),'Save work still shares the motor owner interpreter'
        cycle();session.dispatch([dict(kind='teleop_start',command_id='explicit_start',payload=dict(request_id=session.teleoperation.offer['request_id'],requested_ns=time.monotonic_ns()))])
        activation=session.teleoperation.last_activation.copy()
        for index in range(2):
            deadline=time.monotonic()+15
            while not session.snapshots or len(session.snapshots)<=index:
                cycle()
                assert time.monotonic()<deadline,events[-3:]
                assert session.teleoperation.active,events[-3:]
                if (session.state=='TELEOP_ACTIVE'and session.stability.assess().get('stable')
                    and not session.capture_queue.jobs):
                    session.dispatch([dict(kind='session_snapshot',command_id='shot_'+str(index),payload={})])
            assert session.state=='TELEOP_ACTIVE'
            assert session.teleoperation.last_activation==activation
            result=session.snapshots[index];manifest,rows,_=load_session(result['path'])
            assert rows[0]['q_measured']==result['q_measured']
            assert result['paired']==(kind=='real_sim')
            assert manifest['device_source']=='memory'
        evidence=Project(project.root).evidence
        assert len(evidence['capture_sessions'])==2 and len(evidence['images'])==4
        assert not any(e['payload'].get('error')for e in events if e['kind']=='status')
        phases={e['payload'].get('progress',{}).get('capture_update',{}).get('phase')for e in events if e['kind']=='status'}
        assert {'QUEUED','RAW_SAVED','REGISTERING','REGISTERED'}<=phases,'Per-Capture publication phases are not observable'
        assert all(r['capture_elapsed_s']>0 and r['save_timing_ms']['total']>0 for r in session.snapshots)
    finally:session.close()
    assert writer_pid is not None and not Path('/proc',str(writer_pid)).exists(),'Owned save process leaked after Session close'

def test_alignment_decodes_each_feedback_packet_once(monkeypatch):
    """Six joint reads must not repeat all Precision validation six times."""
    from robot_learning_workbench.robot import capture
    from robot_learning_workbench.robot.calibration import JOINTS
    calls=[]
    def observed(mapper,native,**_):calls.append(native);return dict(native)
    monkeypatch.setattr(capture,'observed_positions',observed)
    rows=[dict(timestamp_ns=100+i*10,native=dict.fromkeys(JOINTS,float(i)))for i in range(3)]
    assert capture.align_measured(rows,115,mapper=object())==[1.5]*5+[1.0]
    assert len(calls)==len(rows),'Each feedback packet was redundantly decoded for every joint'

def test_genuine_feedback_deadline_still_stops_and_records_the_failing_cycle(tmp_path):
    from robot_learning_workbench.robot.devices import DeviceError
    with capture_evidence_batch_active_session(tmp_path,'real_sim')as(session,events,pending):
        session.control.stop();leader=session.devices['leader'];follower=session.devices['follower']
        control=Teleoperation(leader,follower,model_bounds={n:e['limits']for n,e in follower.profile['joints'].items()},session_id='deadline_probe')
        control.heartbeat(time.monotonic_ns())
        control.start(command_id='explicit_deadline_probe');target=control._target
        def slow_target(*, step_bounds=None):
            time.sleep(.12)
            return target(step_bounds=step_bounds)
        control._target=slow_target
        with pytest.raises(DeviceError,match='Stale feedback/Leader command'):control.tick()
        assert not control.active
        assert control.last_attempt is not None,'The actual failed cycle disappeared from the session report'
        assert control.last_attempt['command_sent']is False and control.last_attempt['effect']=='not_applied'
        assert control.last_attempt['timing_ms']['feedback_age']>100
        assert 'Stale feedback'in control.last_attempt['error']

def fail_import_in_save_child(pending):
    """Inject one filesystem failure after rename, inside the real save owner."""
    from real2sim_builder import capture
    from robot_learning_workbench.robot.snapshots import save_snapshot
    original=capture.import_snapshots
    def fail(*args,**kwargs):raise OSError('injected registration failure after rename')
    capture.import_snapshots=fail
    try:return save_snapshot('finish',pending)
    finally:capture.import_snapshots=original

@pytest.mark.parametrize('kind',['scene_prepare','real_sim'])
def test_save_child_failure_reports_renamed_capture_and_preserves_explicit_retry(tmp_path,kind):
    from real2sim_builder.capture import load_session
    with capture_evidence_batch_active_session(tmp_path,kind)as(session,events,pending):
        original=(Path(pending['staging'])/'capture_manifest.yaml').read_bytes()
        future=session.writer.submit(fail_import_in_save_child,pending)
        with pytest.raises(OSError,match='after rename'):future.result(timeout=10)
        command=dict(kind='session_snapshot',command_id='failed_save',payload={})
        complete_writer(session,kind,future,'finish',pending,command)
        assert session.teleoperation.active
        recovered=session.capture_queue.failed[pending['id']]['pending']
        assert recovered and recovered.get('path'),'Renamed capture path was lost across the process boundary'
        sealed=Path(recovered['path'])
        assert not Path(recovered['staging']).exists() and sealed.is_dir()
        assert(sealed/'capture_manifest.yaml').read_bytes()==original
        assert load_session(sealed)[1][0]['q_measured']==pending['sample']['q_measured']
        if kind=='scene_prepare':
            session.dispatch([dict(kind='session_import',command_id='explicit_retry',payload={'snapshot_id':pending['id']})])
            deadline=time.monotonic()+10
            while session.capture_queue.jobs:
                session.dispatch([dict(kind='session_heartbeat',command_id='heartbeat',payload={'timestamp_ns':time.monotonic_ns()})])
                session.poll_capture();session.record_control();time.sleep(.02)
                assert time.monotonic()<deadline
            assert not session.capture_queue.jobs and session.snapshots[-1]['path']==str(sealed)
            assert session.teleoperation.active


# Real sim observation

def test_paired_observation_needs_no_leader_or_motion_budget(tmp_path):
    from robot_learning_workbench.robot.session_devices import construct
    path,project,_=observation_recipe(tmp_path);plan=prepare_recipe(read_recipe(path));devices,cameras,_=construct(plan)
    assert set(devices)=={'follower'}and set(cameras)=={'side','wrist'}and not devices['follower']._connected
    assert 'leader_device_profile'not in plan.resolved_inputs

def test_memory_observer_does_not_claim_the_real_follower_serial_port(tmp_path):
    from robot_learning_workbench.robot.session_devices import construct
    path,project,_=observation_recipe(tmp_path);plan=prepare_recipe(read_recipe(path));devices,_,_=construct(plan)
    follower=devices['follower'];expected=plan.output_path/'memory-follower'
    assert Path(follower.bus.port)==expected and follower.identity['port']==str(expected)
    assert follower.read_only


# Reconstruction pair integration

def test_scene_free_pair_is_discoverable_and_candidate_reuses_captured_robot(tmp_path):
    from test_device_lifecycle import robot_lifecycle_make as make
    from test_calibration_contract import CURRENT
    from real2sim_builder.project import Project,Candidate
    from real2sim_builder.files import sha
    from real2sim_builder.observations import input_images
    from real2sim_builder.automation import captured_robot,refit_pairs
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    from robot_learning_workbench.robot.capture import snapshot_state
    follower,_,_=make(tmp_path);follower.connect()
    try:
        measured,interval=follower.read();t=interval['end']['monotonic_ns']
        history=[{'timestamp_ns':t-(6-i)*100_000_000,'q_measured':list(measured.values()),'raw':dict(follower.last_raw),'feedback_interval':interval}for i in range(7)]
        packets={n:{'read_start':{'monotonic_ns':t-2_000_000},'read_end':{'monotonic_ns':t-1_000_000},'sequence':1}for n in('side','wrist')}
        state=snapshot_state(follower,history,packets,{'stable':True,'window_start_ns':t-600_000_000,'window_end_ns':t})
        p=Project.create(tmp_path/'projects','new scene pair');store=SnapshotStore(p,session_id='session',model=CURRENT,mapping=follower.precision_mapper.metadata())
        rgb={n:np.full((480,640,3),31,np.uint8)for n in('real_side','real_wrist')}
        pending=store.prepare('pair1',state,rgb,now_ns=t)
        rendered={'images':{n:rgb['real_'+n]for n in('side','wrist')},'measured_q_rad':pending['sample']['q_measured'],
            'applied_sim_joint_rad':[q+.01 for q in pending['sample']['q_measured']],
            'scene_identity':{'manifest_sha256':'a'*64},'engine':'mujoco','sim_timestamp':{'monotonic_ns':t+100_000_000},
            'sim_cameras':{},'joint_mapping':follower.precision_mapper.metadata()}
        result=store.finish(pending,rendered=rendered)
        images,layout,needs=input_images(p)
        assert len(images)==2 and layout.startswith('layout_')and not needs
        assert all(i['robot_model_sha256']==sha(CURRENT)and i['scene_state_id']==layout for i in images)
        original={str(f):sha(f)for f in Path(result['path']).rglob('*')if f.is_file()}
        c=Candidate.create(p,'bootstrap');robot=captured_robot(c,images)
        assert robot['status']=='IMPORTED_REFERENCE'and c.scene['robot_model']['mapping']==follower.precision_mapper.metadata()
        report=refit_pairs(p,candidate='bootstrap',scene_state=layout,config={'objects':{}})
        assert report['status']=='NEEDS_MORE_DATA'
        assert report['code']=='PAIR_SOURCE_UNRESOLVED'
        assert c.info.get('source_revision')is None
        assert not(p.root/'working/current_scene.yaml').exists()
        assert original=={str(f):sha(f)for f in Path(result['path']).rglob('*')if f.is_file()}
    finally:follower.close()


# Scene capture async

def delayed_materials(args,kwargs):
    from robot_learning_workbench.robot.snapshots import save_snapshot
    time.sleep(.25)
    return save_snapshot('materials',*args,**kwargs)

def test_scene_observation_accepts_two_clicks_and_updates_preview_while_writer_saves(tmp_path,monkeypatch):
    from real2sim_builder.project import Project
    from robot_learning_workbench.robot import scene_observation,snapshots
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data import video
    project=Project.create(tmp_path/'scenes','Observed camera inputs')
    output=tmp_path/'observations-run'
    plan=SimpleNamespace(output_path=output,resolved_inputs={'project':{'root':str(project.root)}})
    inner=snapshots.snapshot_writer(project=project,session_id='observations_run')
    writer_pid=inner.submit(os.getpid).result(timeout=10)
    assert writer_pid!=os.getpid()
    class Writer:
        def submit(self,fn,*args,**kwargs):
            if fn is snapshots.save_snapshot and args[0]=='materials':
                return inner.submit(delayed_materials,args[1:],kwargs)
            return inner.submit(fn,*args,**kwargs)
        def shutdown(self,**kwargs):return inner.shutdown(**kwargs)
    class Camera:
        def __init__(self):self.sequence=0;self.closed=False
        def start(self):pass
        def close(self):self.closed=True
        def statistics(self):return {'received_fps':30.}
        def nearest(self,target_ns=None,*,not_after=False):
            if target_ns is None:
                return {'sequence':self.sequence}
            assert not_after
            self.sequence+=1;end=target_ns-5_000_000
            return dict(rgb=np.full((480,640,3),39,np.uint8),sequence=self.sequence,
                read_start={'monotonic_ns':end-1_000_000,'unix_ns':time.time_ns()},
                read_end={'monotonic_ns':end,'unix_ns':time.time_ns()})
    cameras={n:Camera()for n in('side','wrist')}
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda *_:None)
    monkeypatch.setattr(scene_observation,'construct',lambda *_:({},cameras))
    monkeypatch.setattr(snapshots,'snapshot_writer',lambda **_:Writer())
    events=[];preview=[];clicks=0;begin=time.monotonic()
    monkeypatch.setattr(video,'_preview_sink',lambda *args:preview.append(args[0]))
    def commands():
        nonlocal clicks
        assert time.monotonic()-begin<8,'Observation loop did not finish'
        if sum('snapshot'in e.get('payload',{}).get('progress',{})for e in events)==2:
            return [dict(kind='session_finish',command_id='finish',payload={})]
        rows=[dict(kind='session_heartbeat',command_id='heartbeat',payload={'timestamp_ns':time.monotonic_ns()})]
        if clicks<2:
            rows.append(dict(kind='session_snapshot',command_id='click_'+str(clicks),payload={'requested_ns':time.monotonic_ns()}));clicks+=1
        return rows
    try:
        result=scene_observation.run(plan,events=events.append,commands=commands)
    finally:
        inner.shutdown(wait=True)
    accepted=[e for e in events if e['kind']=='command_ack'and e['payload']['status']=='accepted']
    assert len(accepted)==2 and len(preview)>=12
    assert result.status=='completed'
    assert all(c.closed for c in cameras.values())
    assert not __import__('pathlib').Path('/proc',str(writer_pid)).exists()
    saved=[e['payload']['progress']['snapshot']for e in events if 'snapshot'in e.get('payload',{}).get('progress',{})]
    assert len(saved)==2 and all(row['q_measured']==[]and row['request']['requested_ns']<=row['request']['observed_ns']for row in saved)
    statuses = [event['payload'] for event in events if event['kind'] == 'status']
    ticks = [payload.get('tick') for payload in statuses if 'capture_ready' in payload['progress']]
    assert ticks and ticks == list(range(len(ticks)))
    assert all('tick' not in payload for payload in statuses if 'snapshot' in payload['progress'] or 'capture_update' in payload['progress'])
    assert len(project.evidence['images'])==4 and len(project.evidence['documents'])==2


# Session feedback

def session(clock,monkeypatch):
    import robot_learning_workbench.robot.session as module
    s=HardwareSession.__new__(HardwareSession);s.events=[];s.events=s.events.append
    s.manual = False  # Capture Teleop, not the manual-only session.
    from robot_learning_workbench.robot.supervised import Teleoperation
    s.control=None
    s.state='OBSERVING';s.teleoperation=Teleoperation.__new__(Teleoperation);s.teleoperation.active=False;s.snapshots=[];s.terminal=False;s.closing=False
    s.capture_queue = snapshots.CaptureQueue(s)
    s.capture_error='';s.history=deque([{'timestamp_ns':clock-30000000},{'timestamp_ns':clock}])
    s.stability=SimpleNamespace(assess=lambda:{'stable':True,'window_start_ns':clock-600000000})
    s.packets={n:{'sequence':1,'read_end':{'monotonic_ns':clock-119000000}}for n in('side','wrist')};s.store=SimpleNamespace(last_sequences={})
    monkeypatch.setattr(module.time,'monotonic_ns',lambda:clock)
    return s

def test_slow_frame_still_rejected_but_request_can_wait_for_next_frame(monkeypatch):
    s=session(1000000000,monkeypatch);s.packets['side']['read_end']['monotonic_ns']=980000000
    assert not s.capture_ready()
    assert '119'in s.capture_error and '100'in s.capture_error and 'Wrist'in s.capture_error
    emitted=[];s.events=emitted.append;s.emit(capture_ready=False,capture_reason=s.capture_error)
    p=emitted[-1]['payload']['progress'];assert p['capture_request_allowed']and not p['capture_pending']
    assert p['teleoperation_available']and not p['teleoperation_reason']
    for index in range(s.capture_queue.capacity):
        s.capture_queue.jobs[index] = {'phase': 'QUEUED', 'request': {'requested_ns': 1_000_000_000}}
    s.emit()
    assert not emitted[-1]['payload']['progress']['capture_request_allowed']
    s.capture_queue.jobs.clear()
    s.packets['wrist']['read_end']['monotonic_ns']=990000000
    assert s.capture_ready()
    s.emit()
    assert emitted[-1]['payload']['progress']['capture_request_allowed']

def test_camera_start_wait_is_cancellable_and_only_names_missing_inputs(monkeypatch):
    from robot_learning_workbench.robot import devices
    now, messages = [0.], []
    monkeypatch.setattr(devices, 'time', NS(monotonic=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0]+delay)))
    cameras = dict(side=NS(nearest=lambda: {}), wrist=NS(nearest=lambda: {} if now[0] >= 5.9 else None))
    def wait(**options):
        return devices.wait_for_cameras(cameras, progress=messages.append, **options)
    assert wait(cancelled=lambda: False)
    assert 5.9 <= now[0] < 6 and len(messages)==1 and 'wrist' in messages[0] and 'side' not in messages[0]
    ready = now[0]
    assert wait(cancelled=lambda: False) and now[0] == ready
    cameras['wrist'].nearest = lambda: None
    assert not wait(cancelled=lambda: now[0] >= ready+.04)
    assert now[0] < ready+.1
    start = now[0]
    with pytest.raises(DeviceError, match='wrist.*재시도'):
        wait(cancelled=lambda: False, timeout_s=8)
    assert 8 <= now[0]-start < 8.1


def test_still_window_countdown_recovers_after_motion_and_calibration_gap():
    stability = c.Stability()
    for index in range(7):
        q = np.zeros(6)
        if index == 2:
            q[5] = np.deg2rad(1.001)
        stability.add(index*100_000_000, q)
    motion = stability.assess()
    assert motion['failed_joints'] == ['gripper'] and motion['remaining_s'] == pytest.approx(.3)
    assert '0.30초' in c.stability_reason(motion)
    stability.add(750_000_000, np.zeros(6))
    for ns in range(850_000_000, 1_350_000_000, 100_000_000):
        stability.add(ns, np.zeros(6))
    gap = stability.assess()
    assert gap['stable'] and gap['max_gap_ms'] == 150 and gap['remaining_s'] == pytest.approx(.1)
    stability.add(1_350_000_000, np.zeros(6))
    stable = stability.assess()
    assert stable['stable'] and stable['max_gap_ms'] == 100 and stable['remaining_s'] == 0


def test_stale_and_unstable_data_remain_ineligible(monkeypatch):
    s=session(1000000000,monkeypatch);s.packets['side']['read_end']['monotonic_ns']=790000000
    assert not s.capture_ready()and '210'in s.capture_error and '200'in s.capture_error
    s.stability=SimpleNamespace(assess=lambda:{'stable':False,'reason':'warming_up'})
    assert not s.capture_ready()and '0.6'in s.capture_error

def test_unstable_gripper_reports_the_measured_degree_limit(monkeypatch):
    from robot_learning_workbench.robot.capture import Stability
    from robot_learning_workbench.robot.calibration import JOINTS
    s=session(1000000000,monkeypatch);s.stability=Stability()
    for index in range(31):
        q=dict.fromkeys(JOINTS,0.);q['gripper']=np.deg2rad(3.) if index%2 else 0.
        s.stability.add(100000000+index*30000000,q)
    assert not s.capture_ready()
    assert '그리퍼'in s.capture_error and '3.00'in s.capture_error and '1.00°'in s.capture_error and '%p' not in s.capture_error


# Session runtime

def test_capture_session_persists_observations_at_most_every_250_ms(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import yaml
    from robot_learning_workbench import ipc, run as worker
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_calibration_contract import OLD

    path, _, spec = session_recipe(tmp_path)
    spec['inputs']['source_robot_model'] = str(OLD)
    path.write_text(yaml.safe_dump(spec))
    plan = prepare_recipe(read_recipe(path))
    devices, cameras, bounds = construct(plan)
    root = tmp_path / 'worker'
    root.mkdir()
    (root / 'run.json').write_text('{}')
    state = {'seq': 0, 'context': {}, 'frame_progress': {}}
    clock = SimpleNamespace(now=10.)
    monkeypatch.setattr(ipc, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    observed = []

    def publish(event):
        observed.append(event)
        worker._stage_event(root, state, event)

    session = HardwareSession(plan, devices, cameras, bounds, events=publish)
    try:
        session.connect()
        for frame in range(8):
            clock.now = 10. + frame / 32
            session.observe()
        clock.now = 10.25
        session.observe()
    finally:
        session.close()

    durable = [event['payload'] for event in worker.read_events(root).items]
    samples = [payload for payload in durable if 'q_measured' in payload['progress']]
    ticks = [event['payload'].get('tick') for event in observed if 'q_measured' in event['payload']['progress']]
    assert len(samples) == 2
    assert ticks == list(range(ticks[0], ticks[0] + 9))
    assert [sample['tick'] for sample in samples] == [ticks[0], ticks[-1]]
    assert [payload['progress']['session_state'] for payload in durable if 'tick' not in payload] == [
        'CONNECTING', 'OBSERVING', 'DISCONNECTING', 'DISCONNECTED']

def test_record_start_only_reaches_read_only_paired_worker(tmp_path, monkeypatch):
    from robot_learning_workbench import ipc
    command = dict(kind='session_record_start', payload={}, command_id='start')
    row = dict(payload=command, run_id=tmp_path.name, seq=1, protocol_version=1)
    monkeypatch.setattr(ipc, 'command_rows', lambda *_: [row])
    replies = []
    monkeypatch.setattr(ipc, '_ack', lambda root, state, cid, status, **kw: replies.append(status))
    for stage, inputs, expected in [('scene_capture', {}, False), ('paired_session', {}, False),
                                     ('paired_session', {'configuration': {}}, True)]:
        plan = NS(stage=stage, resolved_inputs=inputs)
        state = dict(command_seq=0, seen_commands=set(), context={})
        commands = ipc._poll_commands(tmp_path, state, stage, plan=plan)
        assert [c['kind'] for c in commands] == (['session_record_start'] if expected else [])
        assert replies[-1] == ('accepted' if expected else 'rejected')


def test_persistent_session_connects_once_and_capture_commands_leave_it_observing(tmp_path):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_calibration_contract import OLD
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD)
    import yaml
    path.write_text(yaml.safe_dump(spec));plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan)
    events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    try:
        s.connect();assert s.state=='OBSERVING'and not s.teleoperation.active
        deadline=time.monotonic()+5
        while not s.capture_ready():
            s.observe();time.sleep(.035)
            assert time.monotonic()<deadline
        for name in('one','two'):
            requested=time.monotonic_ns();s.command({'kind':'session_snapshot','command_id':name,'payload':{'requested_ns':requested}})
            assert s.state=='OBSERVING' and s.capture_queue.progress()['capture_pending']
            deadline=time.monotonic()+5
            while s.capture_queue.progress()['capture_pending']:
                s.observe();s.poll_capture();time.sleep(.035)
                assert time.monotonic()<deadline
            assert s.state=='OBSERVING'
            assert s.snapshots[-1]['request']['requested_ns']==requested
            assert s.snapshots[-1]['timestamp_ns']<=requested
            if name=='one':time.sleep(.05);s.observe()
        assert len(project.evidence['capture_sessions'])==2 and all(e['status']=='SAVED'for e in s.snapshots)
        assert all(not row['calibration_approved']for row in s.snapshots)
        s.command({'kind':'session_disconnect','command_id':'bye','payload':{}})
        assert s.state=='DISCONNECTED'and s.terminal and not s.teleoperation.active
        assert all(not d.bus.is_connected for d in devices.values())
    finally:s.close()

def test_session_cancel_in_same_batch_precedes_snapshot_or_motion(tmp_path):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_calibration_contract import OLD
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD)
    import yaml
    path.write_text(yaml.safe_dump(spec));plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan)
    events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    try:
        s.connect();s.dispatch([{'kind':'session_snapshot','command_id':'bad','payload':{}},{'kind':'cancel','command_id':'stop','payload':{}}])
        assert s.terminal and not s.snapshots and s.cancelled
        assert any(e['kind']=='command_ack'and e['payload']['command_id']=='bad'and e['payload']['status']=='rejected'for e in events)
    finally:s.close()

@pytest.mark.parametrize('registration_started', [False, True])
def test_disconnect_drains_one_started_snapshot_after_stopping_devices(tmp_path, registration_started):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_calibration_contract import OLD
    import yaml
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    try:
        s.connect();deadline=time.monotonic()+5
        while not s.capture_ready():
            s.observe();time.sleep(.035);assert time.monotonic()<deadline
        s.command({'kind':'session_snapshot','command_id':'one','payload':{}})
        assert s.capture_queue.progress()['capture_pending']
        if registration_started:
            deadline=time.monotonic()+5
            while s.capture_queue.progress()['capture_phase']!='registering':
                s.poll_capture();time.sleep(.01);assert time.monotonic()<deadline
        s.close()
        assert s.state=='DISCONNECTED'
        assert all(not d.bus.is_connected for d in devices.values())
        registered=project.evidence.get('capture_sessions',[])
        if registration_started:
            assert len(registered)==1
        else:
            assert not registered
            failed=s.capture_queue.failed['snapshot_one']
            assert (Path(failed['pending']['staging'])/'COMPLETE').is_file()
            assert 'sealed observation retained' in failed['error']
    finally:s.close()

def test_fake_supervised_cycle_records_native_targets_and_next_feedback(tmp_path):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from robot_learning_workbench.data.native import load_catalog,read_array
    from test_calibration_contract import OLD
    import yaml
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec));plan=prepare_recipe(read_recipe(path))
    devices,cameras,bounds=construct(plan);events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    try:
        s.connect();s.read_observation()
        s.dispatch([dict(kind='session_heartbeat', command_id='heartbeat', payload={'timestamp_ns': time.monotonic_ns()}),
                    {'kind':'teleop_start','command_id':'start','payload':dict(request_id=s.teleoperation.offer['request_id'],requested_ns=time.monotonic_ns())}])
        assert s.teleoperation.active
        for _ in range(4):s.observe();time.sleep(.035)
        s.command({'kind':'teleop_stop','command_id':'stop','payload':{}});assert not s.teleoperation.active
    finally:s.close()
    catalog=load_catalog(plan.output_path/'teleoperation');assert len(catalog.episodes)==1
    targets=read_array(catalog.episodes[0],'joint_targets');post=read_array(catalog.episodes[0],'states/joint_pos');pre=read_array(catalog.episodes[0],'obs/policy/joint_pos')
    assert targets.shape==post.shape==pre.shape and targets.shape[0]>=3 and targets.shape[1]==6
    import numpy as np
    np.testing.assert_array_equal(post[:-1],pre[1:])
    assert catalog.execution['hardware_connected']is False and catalog.execution['training_ready']is False

def test_disconnect_cleanup_failure_is_not_normal_worker_completion(tmp_path,monkeypatch):
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_calibration_contract import OLD
    import yaml
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);s=HardwareSession(plan,devices,cameras,bounds,events=lambda e:None)
    s.connect();real=devices['leader'].close
    def fail():real();raise RuntimeError('cleanup failed')
    monkeypatch.setattr(devices['leader'],'close',fail)
    with pytest.raises(Exception,match='cleanup failed'):s.command({'kind':'session_disconnect','command_id':'badclose','payload':{}})
    assert s.state=='FAILED'and s.terminal

@pytest.mark.parametrize('paired',[False,True])
def test_cancel_ack_confirms_intent_even_when_stop_effect_is_unknown(paired):
    from types import SimpleNamespace
    from threading import Event
    from robot_learning_workbench.robot.devices import DeviceError
    from robot_learning_workbench.robot.real_sim import RealSimSession
    from robot_learning_workbench.robot.session import HardwareSession

    cls=RealSimSession if paired else HardwareSession
    session=cls.__new__(cls)
    session.cancelled=False;session.terminal=False;session.closing=False
    session.seen=set();session.state='TELEOP_ACTIVE';session.teleoperation=None
    session.devices={};session.cameras={};session.renderer=None
    session.capture_queue=SimpleNamespace(close=lambda:None)
    session.writer=SimpleNamespace(shutdown=lambda **_:None)
    requested=Event()
    error=DeviceError('teleop_stop','SDK timed out',effect='unknown')

    def stop():
        assert requested.is_set()
        raise error

    session.control=SimpleNamespace(request_stop=requested.set,stop=stop,
                                    thread=SimpleNamespace(is_alive=lambda:True),recording_error=None)
    events=[]
    def receive(event):
        assert requested.is_set() and not session.terminal
        events.append(event)
    session.events=receive;session.emit=lambda **_:None
    command={'kind':'cancel','command_id':'stop-during-io','payload':{}}
    with pytest.raises(DeviceError) as report:
        session.dispatch([command])
    assert report.value.effect=='unknown'
    assert session.terminal and session.cancelled and session.state=='FAILED'
    assert len(events)==1 and events[0]['payload']['status']=='completed'

def test_retry_cannot_replace_pending_snapshot_command_during_save(tmp_path):
    from concurrent.futures import Future
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct
    from test_calibration_contract import OLD
    import yaml
    path,project,spec=session_recipe(tmp_path);spec['inputs']['source_robot_model']=str(OLD);path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));devices,cameras,bounds=construct(plan);events=[];s=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    future=Future();s.pending={'id':'shot'};s.pending_command={'command_id':'original'};s.saving=future;s.save_phase='finish'
    s.command({'kind':'session_import','command_id':'retry','payload':{'snapshot_id':'shot'}})
    assert s.saving is future and s.pending_command['command_id']=='original'
    assert events[-2]['payload']['status']=='rejected'
    s.saving=None;s.close()


# Session snapshots

def snapshot(root,model):
    save_session(root,model=model,mapping={'joint_order':list(JOINTS),'description':'controlled mapping fixture'},
        samples=[{'id':'sample1','timestamp_ns':100,'q_measured':[0.]*6,'command_applied':False}],
        images=[{n:np.full((480,640,3),17,np.uint8)for n in('side','wrist')}],metadata={'session_identity':'session1'})

def test_scene_free_capture_registers_without_inventing_camera_or_base(tmp_path):
    project=Project.create(tmp_path/'projects','New capture');model=tmp_path/'robot.urdf'
    model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    source=tmp_path/'snapshot';snapshot(source,model);before=(source/'capture_manifest.yaml').read_bytes()
    result=import_session(project,source)
    assert result['status']=='NEEDS_MORE_DATA'and result['imported']==2 and result['eligible']==0
    assert len(project.evidence['images'])==2 and len(project.evidence['capture_sessions'])==1
    assert all(not row['eligible']and 'unbound_capture_calibration'in row['exclusion_reasons']for row in project.evidence['images'])
    assert not(project.root/'working/current_scene.yaml').exists()
    assert (source/'capture_manifest.yaml').read_bytes()==before
    with pytest.raises(ValueError,match='already imported'):import_session(project,source)

def test_project_owned_capture_registers_in_place_without_second_bulk_copy(tmp_path):
    project=Project.create(tmp_path/'projects','In place');model=tmp_path/'robot.urdf';model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    source=project.root/'input/captures/snapshot';source.parent.mkdir();snapshot(source,model)
    image=source/'images/00000000-side.png';before=image.stat().st_ino
    result=import_session(project,source);assert result['imported']==2 and image.stat().st_ino==before
    assert len(list(project.root.rglob('*side.png')))==1
    with pytest.raises(ValueError,match='already imported'):import_session(project,source)

def test_failed_registration_restores_project_and_keeps_owned_measurements(tmp_path,monkeypatch):
    from real2sim_builder import capture
    project=Project.create(tmp_path/'projects','Rollback');model=tmp_path/'robot.urdf';model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    source=project.root/'input/captures/snapshot';source.parent.mkdir();snapshot(source,model)
    before=(project.root/'input/evidence.yaml').read_bytes();write=capture.write
    def fail(path,data):
        if Path(path).name=='capture_import.json':raise OSError('injected commit failure')
        return write(path,data)
    monkeypatch.setattr(capture,'write',fail)
    with pytest.raises(OSError):import_session(project,source)
    assert (project.root/'input/evidence.yaml').read_bytes()==before
    assert load_session(source)[1][0]['q_measured']==[0.]*6

def test_snapshot_store_repeats_without_reopening_devices_or_duplication(tmp_path):
    from test_device_lifecycle import robot_lifecycle_make as make
    from test_calibration_contract import CURRENT
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    from robot_learning_workbench.robot.capture import snapshot_state
    f,_,trace=make(tmp_path);f.connect()
    try:
        measured,interval=f.read();t=interval['end']['monotonic_ns'];history=[{'timestamp_ns':t-(6-i)*100_000_000,'q_measured':list(measured.values()),'raw':dict(f.last_raw),'feedback_interval':interval}for i in range(7)]
        packets={n:{'read_start':{'monotonic_ns':t-2_000_000},'read_end':{'monotonic_ns':t-1_000_000},'sequence':1}for n in('side','wrist')}
        state=snapshot_state(f,history,packets,{'stable':True,'window_start_ns':t-600_000_000,'window_end_ns':t})
        project=Project.create(tmp_path/'projects','Repeated');store=SnapshotStore(project,session_id='session1',model=CURRENT,mapping=f.precision_mapper.metadata())
        rgb={n:np.full((480,640,3),31,np.uint8)for n in('real_side','real_wrist')}
        a=store.prepare('capture1',state,rgb,now_ns=t);one=store.finish(a)
        packets={n:{**p,'sequence':2}for n,p in packets.items()};state=snapshot_state(f,history,packets,state['real_stability'])
        b=store.prepare('capture2',state,rgb,now_ns=t);two=store.finish(b)
        assert Path(one['path']).parent==Path(two['path']).parent==project.root/'input/captures/session1'
        assert len(project.evidence['capture_sessions'])==2 and len(project.evidence['images'])==4
        assert trace.count('connect')==1 and not one['calibration_approved']and not two['calibration_approved']
        for root in(one['path'],two['path']):
            m,rows,_=load_session(root);assert rows[0]['q_measured']==state['physical_q_measured']
            assert m['command_source']=='measured_observation_no_training_action'
        assert store.finish(b)['id']==two['id']
        from robot_learning_workbench.ui.session_operations import catalog
        saved=catalog(project.root)['snapshots']
        assert [(r['id'],r['images'],r['q_measured'])for r in saved]==[(r['id'],r['images'],r['q_measured'])for r in(one,two)]
        assert [r['unix_ns']for r in saved]==[one['unix_ns'],two['unix_ns']]
        assert catalog(Project.create(tmp_path/'projects','Empty').root)['snapshots']==[]
        with pytest.raises(ValueError,match='reused'):store.prepare('capture3',state,rgb,now_ns=t)
        from shutil import rmtree
        rmtree(store.directory)
        packets={n:{**p,'sequence':3}for n,p in packets.items()}
        state=snapshot_state(f,history,packets,state['real_stability'])
        three=store.finish(store.prepare('capture3',state,rgb,now_ns=t))
        assert three['path']==one['path'], 'Reused directory names must not revive the old binding'
        assert [r['dataset_id'] for r in project.evidence['capture_sessions']]==['capture3']
        assert [r['id'] for r in catalog(project.root)['snapshots']]==['capture3']
    finally:f.close()

@pytest.mark.parametrize('interrupt',[None,'pair-manifest.json','registration'])
def test_pair_registration_keeps_prior_capture_bytes_and_original_identity(tmp_path,interrupt):
    from test_device_lifecycle import robot_lifecycle_make as make
    from test_calibration_contract import CURRENT
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    from robot_learning_workbench.robot.capture import snapshot_state
    from robot_learning_workbench.data.native import file_sha256
    f,_,_=make(tmp_path);f.connect()
    try:
        measured,interval=f.read();t=interval['end']['monotonic_ns'];history=[{'timestamp_ns':t-(6-i)*100_000_000,'q_measured':list(measured.values()),'raw':dict(f.last_raw),'feedback_interval':interval}for i in range(7)]
        packets={n:{'read_start':{'monotonic_ns':t-2_000_000},'read_end':{'monotonic_ns':t-1_000_000},'sequence':1}for n in('side','wrist')};state=snapshot_state(f,history,packets,{'stable':True,'window_start_ns':t-600_000_000,'window_end_ns':t})
        project=Project.create(tmp_path/'projects','Paired');store=SnapshotStore(project,session_id='session',model=CURRENT,mapping=f.precision_mapper.metadata());rgb={n:np.full((480,640,3),31,np.uint8)for n in('real_side','real_wrist')}
        pending=store.prepare('pair1',state,rgb,now_ns=t)
        rendered=dict(images={n:rgb['real_'+n].copy()for n in('side','wrist')},measured_q_rad=pending['sample']['q_measured'],applied_sim_joint_rad=pending['sample']['q_measured'],scene_identity={'manifest_sha256':'a'*64},engine='mujoco',sim_timestamp={'monotonic_ns':t+100_000_000},sim_cameras={},joint_mapping=f.precision_mapper.metadata())
        rendered.update(applied_sim_joint_rad=[q+.05 for q in pending['sample']['q_measured']],sim_target_joint_rad=pending['sample']['q_measured'],
                        sim_joint_delta_rad=[.05]*6,physics_steps=10,total_physics_steps=50,simulation_time_s=.2,
                        state_application='native_physics_joint_target',sim_object_poses_world={'cube_red':np.eye(4).tolist()})
        if interrupt:
            import os
            from robot_learning_workbench.robot import pairs
            from real2sim_builder import capture
            folder=Path(pending['staging'])
            original={n:file_sha256(folder/n) for n in ('capture_manifest.yaml','metadata.json','state.json','side.png','wrist.png')}
            child=os.fork()
            if child==0:
                try:
                    if interrupt=='registration':
                        capture.import_snapshots=lambda *a,**kw:os._exit(33)
                    else:
                        write=pairs.atomic_json
                        def stop(path,*args):
                            if path.name==interrupt:os._exit(33)
                            return write(path,*args)
                        pairs.atomic_json=stop
                    store.finish(pending,rendered=rendered)
                finally:os._exit(99)
            assert os.waitstatus_to_exitcode(os.waitpid(child,0)[1])==33
            if interrupt=='registration':
                folder=next(store.directory.glob('capture*'))
                pending.update(staging=None,path=str(folder))
            loaded=load_session(folder)[1][0]
            assert loaded['q_measured']==pending['sample']['q_measured']
            assert all(file_sha256(folder/n)==v for n,v in original.items())
            assert bool(loaded['images'][0].get('runtime_baseline'))==(interrupt=='registration')
        one=store.finish(pending,rendered=None if interrupt=="registration" else rendered);original=Path(one['path']);before={str(p.relative_to(original)):file_sha256(p)for p in original.rglob('*')if p.is_file()}
        baseline=project.evidence['images'][0]['runtime_baseline'];assert(project.root/baseline['pair_path']).is_file()and(project.root/baseline['path']).is_file()
        assert baseline['sim_q_measured_rad']!=pending['sample']['q_measured']
        assert baseline['sim_target_joint_rad']==pending['sample']['q_measured']and baseline['physics_steps']==10
        assert baseline['sim_object_poses_world']==rendered['sim_object_poses_world']
        packets={n:{**p,'sequence':2}for n,p in packets.items()};state=snapshot_state(f,history,packets,state['real_stability'])
        new=store.prepare('pair2',state,rgb,now_ns=t);rendered['scene_identity']['manifest_sha256']='b'*64;two=store.finish(new,rendered=rendered)
        assert before=={str(p.relative_to(original)):file_sha256(p)for p in original.rglob('*')if p.is_file()}
        assert load_session(two['path'])[0]['command_source']=='measured_observation_no_training_action'
        assert len(project.evidence['capture_sessions'])==2
        from robot_learning_workbench.ui.session_operations import catalog
        restored=catalog(project.root)
        assert not restored['snapshot_errors']and len(restored['snapshots'])==2
        assert all(row['paired']and set(row['images'])=={'side','wrist','sim_side','sim_wrist'}for row in restored['snapshots'])
    finally:f.close()

def test_pair_transport_image_is_shared_and_ipc_paths_are_not_published(tmp_path):
    from robot_learning_workbench.robot.pairs import write_pair
    from robot_learning_workbench.data.native import atomic_json,file_sha256
    from PIL import Image
    root=tmp_path/'pending';shot=root/'shots/one';shot.mkdir(parents=True);rgb=np.full((480,640,3),90,np.uint8)
    files={};images=[];transport=tmp_path/'renderer';transport.mkdir()
    for name in('side','wrist'):
        Image.fromarray(rgb).save(shot/(name+'.png'));Image.fromarray(rgb).save(transport/(name+'.png'))
        files[name]={'path':str(transport/(name+'.png')),'sha256':file_sha256(transport/(name+'.png'))};images.append({'camera':name,'path':name+'.png'})
    atomic_json(shot/'metadata.json',{'images':images,'files':{}});manifest={'project_id':'fixture','snapshots':[{'path':'shots/one'}]};pending={'sample':{'q_measured':[0.]*6,'timestamp_ns':1},'quality':[]}
    result={'images':dict.fromkeys(('side','wrist'),rgb),'files':files,'measured_q_rad':[0.]*6,'applied_sim_joint_rad':[0.]*6,'scene_identity':{'manifest_sha256':'a'*64},'engine':'mujoco','sim_timestamp':{'monotonic_ns':2},'sim_cameras':{},'joint_mapping':{}}
    write_pair(root,manifest,pending,result)
    assert (shot/'sim_side.png').stat().st_ino==(transport/'side.png').stat().st_ino
    pair=json.loads((shot/'pair.json').read_text());assert 'files'not in pair

def test_snapshot_catalog_reads_healthy_shots_in_shared_dataset_after_deletion(tmp_path):
    from shutil import copytree, rmtree
    from real2sim_builder.capture import load_snapshots
    from real2sim_builder.files import read, sha, write
    from robot_learning_workbench.robot.capture import snapshot_state
    from robot_learning_workbench.ui.session_operations import saved_snapshots
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    from test_calibration_contract import CURRENT
    from test_device_lifecycle import robot_lifecycle_make as make

    follower,_,_=make(tmp_path)
    project=Project.create(tmp_path/'workspace/scenes','Shared dataset')
    follower.connect()
    try:
        store=SnapshotStore(project,session_id='shared',model=CURRENT,mapping=follower.precision_mapper.metadata())
        measured,interval=follower.read()
        stamp=interval['end']['monotonic_ns']
        history=[dict(timestamp_ns=stamp+i,q_measured=list(measured.values()),raw=dict(follower.last_raw),
                      feedback_interval=interval) for i in (-30_000_000,0)]
        packets={name:dict(read_start={'monotonic_ns':stamp-2_000_000},
                           read_end={'monotonic_ns':stamp-1_000_000},sequence=1) for name in ('side','wrist')}
        state=snapshot_state(follower,history,packets,
                             dict(stable=True,window_start_ns=history[0]['timestamp_ns'],window_end_ns=stamp))
        state['capture_policy']='observation'
        rgb={name:np.full((480,640,3),36,np.uint8) for name in ('real_side','real_wrist')}
        raw=store.prepare('first',state,rgb,now_ns=stamp)
        shared=store.finish(raw)
        root=Path(shared['path'])
        manifest=read(root/'capture_manifest.yaml')
        row=manifest['snapshots'][0]
        second=root/'second'
        copytree(root/row['path'],second)
        metadata=read(second/'metadata.json')
        metadata.update(id='second',scene_state_id='layout_b')
        write(second/'metadata.json',metadata)
        manifest['snapshots'].append(dict(id='second',scene_state_id='layout_b',path='second',
                                           metadata_sha256=sha(second/'metadata.json')))
        write(root/'capture_manifest.yaml',manifest)
        rows,errors=saved_snapshots(project)
        assert not errors and {item['id'] for item in rows}=={row['id'],'second'}
        rmtree(second)
        rows,errors=saved_snapshots(project)
        assert [item['id'] for item in rows]==[row['id']] and not errors
        with pytest.raises(FileNotFoundError):
            load_snapshots(root,scene_state='layout_b')
    finally:
        follower.close()

def test_material_closure_survives_relocation(tmp_path):
    from robot_learning_workbench.robot.capture import share_model
    from real2sim_builder.export import verify_native_closure
    src=tmp_path/'src';src.mkdir()
    model=src/'rig.urdf'
    model.write_text('<robot><mesh filename="body.obj"/><texture filename="label.png"/></robot>')
    (src/'body.obj').write_text('mtllib body.mtl\n')
    (src/'body.mtl').write_text('map_Kd body.png\n')
    for name in ('label.png','body.png'):(src/name).write_bytes(name.encode())
    entry,files=share_model(tmp_path/'package',model)
    root=tmp_path/'moved';(tmp_path/'package').rename(root)
    assert len(files)==5
    verify_native_closure(root,root/entry)


# Session worker cleanup

def _wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(.01)

@pytest.mark.parametrize('leader_exited', [True, False])
def test_renderer_cleanup_owns_group_even_after_leader_exits(tmp_path, monkeypatch, leader_exited):
    """An exited leader can leave descendants, and a group can disappear during TERM."""
    calls = []
    terminated = False

    class Leader:
        pid = 301

        def poll(self):
            return 0 if leader_exited or terminated else None

        def wait(self, timeout):
            if self.poll() is None:
                raise subprocess.TimeoutExpired('renderer', timeout)
            return self.poll()

    def signal_group(pgid, sig):
        nonlocal terminated
        assert pgid == Leader.pid
        calls.append(sig)
        if leader_exited and sig == signal.SIGTERM and not terminated:
            terminated = True
            return
        terminated = True
        raise ProcessLookupError('renderer group disappeared')

    worker = render_transport.RenderProcess.__new__(render_transport.RenderProcess)
    worker.root = tmp_path
    worker.process = Leader()
    worker.log = io.StringIO()
    monkeypatch.setattr(os, 'killpg', signal_group)

    worker.close()
    worker.close()

    assert calls.count(signal.SIGTERM) == 1
    assert worker.log.closed
    assert (tmp_path / 'stop').is_file()

def test_renderer_cleanup_signals_a_real_descendant_after_leader_exit(tmp_path):
    ready, stopped = (tmp_path / name for name in ('descendant-ready', 'descendant-stopped'))
    child = """
from pathlib import Path
import signal, sys
def stop(*_):
    Path(sys.argv[2]).touch()
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
Path(sys.argv[1]).touch()
signal.pause()
"""
    worker = render_transport.RenderProcess.__new__(render_transport.RenderProcess)
    worker.root = tmp_path
    worker.log = io.StringIO()
    worker.process = subprocess.Popen(
        [sys.executable, '-B', '-c', 'import subprocess, sys; subprocess.Popen(sys.argv[1:])',
         sys.executable, '-B', '-c', child, str(ready), str(stopped)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        assert worker.process.wait(timeout=5) == 0
        _wait_until(ready.is_file)
        worker.close()
        assert stopped.is_file()
    finally:
        from contextlib import suppress
        with suppress(ProcessLookupError):
            os.killpg(worker.process.pid, signal.SIGKILL)
        worker.process.wait(timeout=5)
        worker.log.close()

def test_native_physics_worker_can_start_with_an_optional_pose_profile(tmp_path, monkeypatch):
    from robot_learning_workbench.robot import render_worker, scene_render

    identity = {'revision': 'test'}
    config = dict(engine='mujoco', scene='unused', settings='unused', mapping={}, identity=identity,
                  device_sync={'path': 'not_used', 'digest': 'unused', 'enabled': True})
    (tmp_path / 'config.json').write_text(json.dumps(config))
    (tmp_path / 'stop').touch()
    monkeypatch.setattr(scene_render, 'SceneView', lambda *_, explicit=False: SimpleNamespace(
        identity=identity, simulation_mode='physics', render_type='native'))

    from contextlib import nullcontext
    monkeypatch.setattr(scene_render, 'create_renderer',
                        lambda *_: nullcontext(SimpleNamespace(control_dt_s=1 / 30)))

    render_worker.run(tmp_path)

    ready = json.loads((tmp_path / 'ready.json').read_text())
    assert ready['physics_enabled']
    assert ready['joint_correction']['available'] is False
    assert not (tmp_path / 'error.json').exists()

def _stall_writer_initializer(started):
    Path(started).write_text(str(os.getpid()))
    time.sleep(60)

def test_startup_timeout_reaps_a_real_spawned_writer(tmp_path, monkeypatch):
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context

    started = tmp_path / 'started'
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context('spawn'),
                             initializer=_stall_writer_initializer, initargs=(started,)) as writer:
        submit = writer.submit

        def submit_after_spawn(*args):
            future = submit(*args)
            _wait_until(started.is_file)
            return future

        monkeypatch.setattr(writer, 'submit', submit_after_spawn)
        with pytest.raises(TimeoutError, match='did not initialize'):
            snapshots.start_snapshot_writer(writer, timeout=.1)
        pid = started.read_text()
        _wait_until(lambda: not Path('/proc', pid).exists())

@pytest.mark.parametrize('kind', ['scene_prepare', 'real_sim', 'scene_observation'])
def test_startup_timeout_aborts_save_owner_without_draining(tmp_path, monkeypatch, kind):
    from robot_learning_workbench import recipe
    from robot_learning_workbench.robot import real_sim, scene_observation, session
    from real2sim_builder.project import Project

    calls = []

    def stuck(timeout):
        assert timeout == 30
        raise TimeoutError('startup deadline')

    class Writer:
        _processes = {1: SimpleNamespace(kill=lambda: calls.append('kill'))}

        def submit(self, function):
            assert function is snapshots.writer_ready
            return SimpleNamespace(result=stuck)

        def shutdown(self, *, wait=True, cancel_futures=False):
            calls.append((wait, cancel_futures))
            if wait:
                pytest.fail('stuck writer cannot be drained synchronously')

    project = Project.create(tmp_path / 'scenes', 'Capture startup timeout')
    plan = SimpleNamespace(
        output_path=tmp_path / 'out',
        resolved_inputs={'project': {'root': str(project.root)}, 'robot_model': {'path': 'unused'}},
        effective_settings={'execution': {'device_source': 'fake'}},
    )
    devices = {'follower': SimpleNamespace(
        precision_mapper=SimpleNamespace(metadata=lambda: {}),
        connect=lambda: pytest.fail('device started before save owner was ready'),
        close=lambda: None,
    )}
    events = lambda _: None

    if kind == 'scene_observation':
        monkeypatch.setattr(recipe, 'verify_prepared_inputs', lambda *_: None)
        monkeypatch.setattr(scene_observation, 'construct', lambda *_: (devices, {}))
        monkeypatch.setattr(snapshots, 'snapshot_writer', lambda **_: Writer())
        with pytest.raises(TimeoutError):
            scene_observation.run(plan, events=events, commands=lambda: ())
        assert (plan.output_path / 'session-report.json').is_file()
    else:
        module = session if kind == 'scene_prepare' else real_sim
        monkeypatch.setattr(module, 'snapshot_writer', lambda _: Writer())
        monkeypatch.setattr(module, 'SnapshotStore', lambda *_, **__: None)
        owner = (session.HardwareSession(plan, devices, {}, {}, events=events) if kind == 'scene_prepare'
                 else real_sim.RealSimSession(plan, devices, {}, events=events))
        with pytest.raises(TimeoutError):
            owner.connect()
        assert owner.terminal

    assert calls == ['kill', (False, True)]


# Shared application boundaries

def test_observation_loop_checks_commands_and_heartbeat_before_sampling(monkeypatch):
    from robot_learning_workbench.robot import session_loop
    from robot_learning_workbench.robot.devices import DeviceError

    actions = []
    monkeypatch.setattr(session_loop, 'time', SimpleNamespace(
        monotonic=lambda: 2.0, monotonic_ns=lambda: 4_000_000_000, sleep=lambda _seconds: None))
    session = SimpleNamespace(terminal=False, last_heartbeat=0, observe=lambda: actions.append('sample'))
    session.dispatch=lambda packet: actions.append(packet)
    with pytest.raises(DeviceError, match='heartbeat lost'):
        session_loop.run_observation_loop(session, lambda: 'poll', heartbeat_stage='test',
                                          heartbeat_message='heartbeat lost')
    assert actions == ['poll']
    session.last_heartbeat=4_000_000_000
    def dispatch(packet):
        actions.append(packet)
        session.terminal = packet == 'cancel'
    session.dispatch = dispatch
    packets = iter(('first', 'cancel'))
    session_loop.run_observation_loop(session, lambda: next(packets), heartbeat_stage='test',
                                      heartbeat_message='heartbeat lost', after_observe=lambda: actions.append('capture'))
    assert actions == ['poll', 'first', 'sample', 'capture', 'cancel']

# Names used by fixtures imported from the original sections.
capture_evidence_batch_active_session = active_session


@pytest.mark.parametrize("paired", [False, True])
def test_shutdown_stops_locally_before_broken_event_channel(paired):
    from types import SimpleNamespace
    from robot_learning_workbench.robot.real_sim import RealSimSession
    from robot_learning_workbench.robot.session import HardwareSession
    cls = RealSimSession if paired else HardwareSession
    session = cls.__new__(cls)
    trace = []
    session.terminal = False
    session.devices = session.cameras = {}
    session.control = SimpleNamespace(request_stop=lambda: trace.append("signal"),
        stop=lambda: trace.append("stop"), thread=None, recording_error=None)
    session.record_control = session.collect_control = lambda: None
    session.renderer = SimpleNamespace(close=lambda: trace.append("renderer"))
    session.capture_queue = SimpleNamespace(close=lambda: trace.append("queue"))
    session.writer = SimpleNamespace(shutdown=lambda **_: trace.append("writer"))
    def broken(**kwargs):
        trace.append("emit")
        raise OSError("journal deleted")
    session.emit = broken
    with pytest.raises(Exception, match="journal deleted"):
        session.close()
    session.close()
    assert trace[:2] == ["signal", "stop"]
    assert "writer" in trace and "queue" in trace and session.state == "FAILED"
    assert ("renderer" in trace) == paired


def test_session_report_refuses_replaced_directory(tmp_path):
    from types import SimpleNamespace
    from robot_learning_workbench.robot.session_loop import session_output
    path = tmp_path / "output"
    with session_output(SimpleNamespace(output_path=path), lambda _: None) as destination:
        path.rmdir()
        path.mkdir()
        with pytest.raises(RuntimeError, match="교체"):
            destination()
    assert not list(path.iterdir())


@pytest.mark.parametrize('purpose', ['manual', 'capture'])
def test_unrecorded_session_has_no_dataset_queue(tmp_path, monkeypatch, purpose):
    import yaml
    from robot_learning_workbench.robot import session, session_devices
    from test_calibration_contract import OLD

    path, _, spec = session_recipe(tmp_path)
    spec['inputs']['source_robot_model'] = str(OLD)
    spec['execution'].update(purpose=purpose, record_control=False)
    if purpose == 'manual':
        for name in ('project', 'camera_config'):
            del spec['inputs'][name]
        path.write_text(yaml.safe_dump(spec))
        with pytest.raises(ValueError, match='direct_sight'):
            read_recipe(path)
        spec['execution']['direct_sight'] = True
        monkeypatch.setattr(session, 'SnapshotStore', lambda *a, **kw: pytest.fail('SnapshotStore opened'))
    path.write_text(yaml.safe_dump(spec))
    plan = prepare_recipe(read_recipe(path))
    devices, cameras, bounds = session_devices.construct(plan)
    events = []
    worker = session.HardwareSession(plan, devices, cameras, bounds, events=events.append)
    try:
        worker.connect();worker.read_observation()
        worker.dispatch([dict(kind='session_heartbeat', command_id='heartbeat', payload={'timestamp_ns': time.monotonic_ns()}),
                         dict(kind='teleop_start', command_id='one', payload=dict(request_id=worker.teleoperation.offer['request_id'],requested_ns=time.monotonic_ns()))])
        time.sleep(.09)
        worker.observe()
        assert worker.teleop_active and worker.control.latest
        assert not worker.control.rows and not hasattr(worker, 'recorder')
        if purpose == 'manual':
            assert not cameras and not worker.capture_ready()
            worker.command(dict(kind='session_snapshot', command_id='invalid', payload={}))
            assert any(e['payload'].get('status') == 'rejected' for e in events)
    finally:
        worker.close()
    assert not (plan.output_path/'teleoperation').exists()


def test_control_timeout_never_reuses_busy_device():
    from types import SimpleNamespace
    from robot_learning_workbench.robot.teleop_loop import TeleoperationLoop
    from robot_learning_workbench.robot.session_loop import stop_session

    trace = []
    loop = TeleoperationLoop(SimpleNamespace(stop=lambda: trace.append('concurrent write')))
    loop.thread = SimpleNamespace(join=lambda timeout: trace.append(timeout), is_alive=lambda: True)
    stopped, errors = stop_session(SimpleNamespace(control=loop, emit=lambda: None))
    assert not stopped and trace == [1] and loop.stopped.is_set()
    assert any('정지 미확인' in message for message in errors)
    with pytest.raises(ValueError, match='정지 미확인'):
        loop.start('retry')


@pytest.mark.parametrize('fault', ['cancel', 'connect', 'render', 'camera', 'disconnect', 'disk', 'decode', 'ok'])
def test_calibration_preview_save_and_disconnection_boundaries(tmp_path, monkeypatch, fault):
    """Exercise worker to mmap and encoders, without SDK constructors or a live camera."""
    from robot_learning_workbench import preview, recipe
    from robot_learning_workbench.data import video
    from robot_learning_workbench.robot import p2_video, pose_render, capture

    folder = tmp_path/'p2_sample'
    plan = NS(output_path=folder)
    trace, updates, seen = [], [], []
    def fail_at(stage):
        if stage == fault:
            raise OSError(stage + ' interrupted')
    def close_follower():
        trace.append('follower')
        if fault == 'camera':
            raise ValueError('secondary close error')
    counter = iter(range(10))
    def frame(t, **kwargs):
        seq = next(counter)
        if seq == 2:
            fail_at('camera')
        stamp = dict(monotonic_ns=t-1)
        return dict(sequence=seq+1, rgb=np.full((480,640,3),seq+1,np.uint8), read_start=stamp, read_end=stamp)
    def read():
        stamp = dict(monotonic_ns=time.monotonic_ns())
        return dict.fromkeys(JOINTS,.1), dict(start=stamp, end=stamp)
    def render(q):
        if len(seen) == 2:
            fail_at('render')
        return dict(applied_sim_joint_rad=q, images=dict(side=np.full((480,640,3),100+len(seen),np.uint8)))
    follower = NS(read=read, connect=lambda:fail_at('connect'), read_only=True, close=close_follower,
                  bus=NS(sync_read=lambda *_a,**_k:dict.fromkeys(JOINTS,0)),
                  last_raw=dict.fromkeys(JOINTS,2000), motor_specs={}, precision_mapper=NS(metadata=lambda:{}))
    camera = NS(start=lambda:None, nearest=frame, close=lambda:trace.append('camera'))
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setattr(p2_video,'_mapping',lambda _:dict(sha256='synthetic'))
    monkeypatch.setattr(p2_video,'_record_binding',lambda _:{})
    monkeypatch.setattr(p2_video,'_paths',lambda _:{})
    monkeypatch.setattr(p2_video,'preview_view',lambda *_:NS(scene_identity={}, verify=lambda:None))
    monkeypatch.setattr(pose_render,'create_pose_renderer',lambda *_:NS(render=render,close=lambda:trace.append('renderer')))
    if fault == 'disk':
        monkeypatch.setattr(video.AsyncVideoWriter, 'write', lambda *a,**k:fail_at('disk'))
    if fault == 'decode':
        monkeypatch.setattr(p2_video, '_decode', lambda *_:fail_at('decode'))
    def events(event):
        if event['kind'] != 'status':
            return
        progress = event['payload']['progress']
        updates.append(progress['p2_frames'])
        assert progress['session_id'] == folder.name
        pair = [preview.read_preview_frame(tmp_path,n) for n in ('side','sim_side')]
        assert all(meta['frame_index'] == progress['pair_id'] for meta, _ in pair)
        assert pair[0][0]['time_s'] == pair[1][0]['time_s']
        seen.append(tuple(image[-1] for _, image in pair))
    def commands():
        if len(seen) == 1:
            assert not list(folder.glob('*.mp4'))
            return [dict(kind='session_record_start',command_id='start')]
        if len(seen) == 3:
            if fault == 'disconnect':
                camera.error = 'disconnect interrupted'
            return [dict(kind='session_finish',command_id='finish')] + (
                [dict(kind='cancel',command_id='cancel')] if fault=='cancel' else [])
        return []
    with preview.preview_session(tmp_path,events):
        if fault in ('ok','cancel'):
            result = p2_video.record(plan,{'follower':follower},{'side':camera},events,commands)
            assert updates == [0,1,2] and seen == [(1,100),(2,101),(3,102)]
            assert result.status == ('completed' if fault=='ok' else 'cancelled')
        else:
            with pytest.raises(OSError, match=fault+' interrupted'):
                p2_video.record(plan,{'follower':follower},{'side':camera},events,commands)
    report = json.loads((folder/'session-report.json').read_bytes())
    assert sorted(trace)==['camera','follower','renderer']
    if fault == 'ok':
        assert report['status']=='completed' and len(report['videos'])==2
        assert [r['pair_id'] for r in report['frames']]==[1,2]
        assert all(r['q']==r['sim_q']==[.1]*6 for r in report['frames'])
    else:
        assert 'videos' not in report
        assert report['status'] == ('cancelled' if fault=='cancel' else 'incomplete')
        if fault != 'cancel':
            assert report['error'] == fault+' interrupted'
