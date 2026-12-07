import json
from pathlib import Path
from types import SimpleNamespace as NS
import numpy as np
import pytest
from robot_learning_workbench.robot import live
from test_robot_lifecycle import make
from robot_learning_workbench.robot.calibration import JOINTS


def test_observe_runner_uses_measured_state_and_never_activates_or_sends(tmp_path,monkeypatch):
    device,_,trace=make(tmp_path);device.read_only=True
    class Camera:
        metadata={'device':'fake','requested_size':[640,480]}
        def start(self):pass
        def nearest(self,target_ns=None):
            import time
            t=time.monotonic_ns()
            return {'rgb':np.zeros((480,640,3),np.uint8),'sequence':1,'read_start':{'monotonic_ns':t-1},'read_end':{'monotonic_ns':t}}
        def close(self):pass
    from robot_learning_workbench import recipe
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setattr(live,'open_inputs',lambda p:(device,{'side':Camera(),'wrist':Camera()}))
    p=NS(stage='capture',effective_settings={'execution':{'mode':'observe_only','max_frames':3}},input_documents={},resolved_inputs={},scene=None,output_path=tmp_path/'out')
    events=[]
    out=live.run(p,events=events.append,commands=lambda:())
    record=json.loads((p.output_path/'hardware-report.json').read_text())
    assert out.status=='completed' and record['frames']==3 and record['arm_commands']==0
    assert [row['payload']['tick'] for row in events if row['kind']=='status']==[0,1,2]
    assert all(r['command_sent'] is False for r in record['observations'])
    assert not any(x in ('disable','configure','send','enable')for x in trace)
    assert ('disconnect',False)in trace


def test_full_real_motion_is_rejected_before_any_connection(tmp_path,monkeypatch):
    monkeypatch.setattr(live,'open_inputs',lambda _:pytest.fail('must reject before connection'))
    p=NS(effective_settings={'execution':{'mode':'full_robot','enable_motion':True}})
    with pytest.raises(ValueError,match='ARM_MOTION_NOT_APPROVED'):live.run(p,events=lambda _:None,commands=lambda:())


def test_policy_command_bounds_intersect_urdf_and_motor_ranges(tmp_path):
    device, _, trace = make(tmp_path)
    mapper = device.precision_mapper
    urdf_bounds = {name: tuple(mapper.profile['joints'][name]['limits']) for name in JOINTS}
    motor_bounds = live.execution_command_bounds(mapper, urdf_bounds)
    assert all(lo >= urdf_bounds[name][0] and hi <= urdf_bounds[name][1]
               for name, (lo, hi) in motor_bounds.items())
    mid = float(np.mean(motor_bounds['elbow_flex']))
    limited = live.execution_command_bounds(mapper, {**urdf_bounds, 'elbow_flex': (mid, motor_bounds['elbow_flex'][1])})
    assert limited['elbow_flex'][0] >= mid
    high = motor_bounds['elbow_flex'][1]
    with pytest.raises(ValueError, match='no common model/motor command range'):
        live.execution_command_bounds(mapper, {**urdf_bounds, 'elbow_flex': (high+1, high+2)})
    assert trace == []


@pytest.mark.parametrize('fail_second',[False,True,'interrupt'])
def test_real_observe_policy_performs_official_path_but_never_sends(tmp_path,monkeypatch,fail_second):
    # Fake optical/device boundary; actual loop must call policy_inputs/infer/reset.
    from test_robot_lifecycle import make
    from robot_learning_workbench.learning import policy
    device,_,trace=make(tmp_path);device.read_only=True;calls=[]
    from robot_learning_workbench import recipe
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    class Camera:
        metadata = {'device': 'memory'}
        def start(self): pass
        def close(self): pass
        def nearest(self, target_ns=None):
            import time
            stamp = time.monotonic_ns()
            return {'rgb': np.full((48, 64, 3), 60, np.uint8), 'sequence': 1,
                    'read_start': {'monotonic_ns': stamp-1}, 'read_end': {'monotonic_ns': stamp}}
    monkeypatch.setattr(live,'open_inputs',lambda p:(device,{name: Camera() for name in ('side', 'wrist')}))
    monkeypatch.setattr(live,'policy_camera_grids',lambda _: dict.fromkeys(('side', 'wrist'), {}))
    monkeypatch.setattr('real2sim_builder.cameras.rectify_rgb',lambda image,*a,**kw:image)
    from robot_learning_workbench.robot import effective_profile
    monkeypatch.setattr(effective_profile,'pipeline_policy_adapter',lambda *_:(None,{'enabled':False,'reason':'profile_missing'}))
    monkeypatch.setattr(policy,'policy_inputs',lambda *a:(NS(reset=lambda:calls.append('reset')),None,None,{'step':4},{'joint_order':list(JOINTS)}))
    monkeypatch.setattr(policy,'observation_batch',lambda *a,**kw:{})
    recordings = []
    if fail_second == 'interrupt':
        from robot_learning_workbench.data.real_evaluation import RealEvaluationRecording
        close = RealEvaluationRecording.close

        def track_close(recording):
            recordings.append((recording.temp.name, len(recording.rows)))
            close(recording)

        monkeypatch.setattr(RealEvaluationRecording, 'close', track_close)

    def infer(*a,**kw):
        calls.append('infer')
        if fail_second == 'interrupt' and calls.count('infer') == 2:
            raise KeyboardInterrupt
        if fail_second and calls.count('infer')==2:raise ValueError('Controlled second inference error')
        return np.ones((1,6))*.2
    monkeypatch.setattr(policy,'infer',infer)
    scene=NS(scene={'robot':{'model_sha256':'a'*64}})
    p=NS(stage='real_evaluation',effective_settings={'execution':{'mode':'observe_only','max_frames':2}},input_documents={},resolved_inputs={},scene=scene,output_path=tmp_path/'out')
    if fail_second == 'interrupt':
        with pytest.raises(KeyboardInterrupt):
            live.run(p, events=lambda _: None, commands=lambda: ())
        assert ('disconnect', False) in trace
        assert len(recordings) == 1
        directory, rows = recordings[0]
        assert rows == 1 and not Path(directory).exists()
        return
    if fail_second:
        with pytest.raises(ValueError,match='second inference'):live.run(p,events=lambda _:None,commands=lambda:())
    else:live.run(p,events=lambda _:None,commands=lambda:())
    record=json.loads((p.output_path/'hardware-report.json').read_text())
    assert calls==['reset','infer','infer','reset']
    assert record['observations'][0]['policy_action_model_rad']==[.2]*6
    assert record['command_sent'] is False
    assert record['status']==('FAILED'if fail_second else'HARDWARE_READ_VERIFIED')
    if fail_second:assert 'second inference'in record['error']
    from robot_learning_workbench.data.curation import inspect_dataset
    from robot_learning_workbench.data.review import EpisodeReview
    from robot_learning_workbench.data.lerobot import materialize
    inspected=inspect_dataset(p.output_path)
    assert inspected['evaluation']['failures']==int(fail_second)
    entry=inspected['episodes'][0]
    assert entry['recorded_success'] is (False if fail_second else None)
    assert set(entry['cameras'])=={'side','wrist'}
    review=EpisodeReview(p.output_path,entry['selection_id'])
    try:
        frame=review.frame(0)
        assert set(frame['rgb'])=={'side','wrist'}
        assert frame['values']['joint_targets']==[.2]*6
    finally:
        review.close()
    from robot_learning_workbench.data.validation import validate_dataset
    timing = validate_dataset(p.output_path)['episodes'][0]['timing_coverage']['cameras']
    assert all(timing[name]['measured_capture_skew_ms'] is not None for name in ('side', 'wrist'))
    assert all(timing[name]['video']['missing_frames'] == 0 for name in ('side', 'wrist'))
    with pytest.raises(ValueError,match='Evaluation recordings'):
        materialize(p.output_path,tmp_path/'training')


def test_observe_only_rejects_multiple_episodes_before_loading_policy(tmp_path,monkeypatch):
    from robot_learning_workbench import recipe
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setattr(live,'policy_bundle',lambda _:pytest.fail('unsupported episodes reached policy preparation'))
    plan=NS(stage='real_evaluation',effective_settings={'execution':{'mode':'observe_only','episodes':2}})
    with pytest.raises(ValueError,match='episodes'):live.run(plan,events=lambda _:None,commands=lambda:())


def test_real_observation_reports_actual_count_on_timeout(tmp_path,monkeypatch):
    from robot_learning_workbench import recipe
    from robot_learning_workbench.learning import policy
    device,_,trace=make(tmp_path);device.read_only=True
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setattr(live,'open_inputs',lambda p:(device,{}))
    monkeypatch.setattr(live,'policy_camera_grids',lambda _: {})
    from robot_learning_workbench.robot import effective_profile
    monkeypatch.setattr(effective_profile,'pipeline_policy_adapter',lambda *_:(None,{'enabled':False,'reason':'profile_missing'}))
    monkeypatch.setattr(live,'policy_bundle',lambda p:(NS(reset=lambda:None),None,None,{},{}))
    monkeypatch.setattr(policy,'observation_batch',lambda *a,**k:{})
    monkeypatch.setattr(policy,'infer',lambda *a,**k:np.zeros((1,6)))
    options={'mode':'observe_only','episodes':1,'max_frames':100,'timeout_s':0.05}
    plan=NS(stage='real_evaluation',scene=None,effective_settings={'execution':options},output_path=tmp_path/'out',
            input_documents={},resolved_inputs={})
    with pytest.raises(TimeoutError):live.run(plan,events=lambda _:None,commands=lambda:())
    report=json.loads((plan.output_path/'hardware-report.json').read_text())
    assert report['status']=='FAILED' and 0<report['frames']<100
    assert 'send' not in trace


@pytest.mark.parametrize('outcome', ['execute', 'nonfinite', 'cancel', 'timeout', 'active_cancel', 'stale',
                                    'no_approval', 'rejected_approval', 'missing_p2', 'unsafe_feedback',
                                    'cancel_after_send', 'activation_ack_lost', 'hold_readback_lost',
                                    'cadence', 'expired_after_send', 'feedback_after_pacing',
                                    'queued_frame_after_pacing', 'hung_inference', 'failure_unknown_stop'])
def test_policy_execute_limits_raw_goals_and_stops_before_late_actions(tmp_path, monkeypatch, outcome):
    from threading import Event, current_thread
    import time
    from robot_learning_workbench import recipe
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.robot import calibration, configuration, effective_profile

    device, sdk, trace = make(tmp_path)
    device.read_only = True  # Same public read-only boundary as the production SDK.
    bus = sdk.bus
    packets = []
    goal_times = []
    inference_workers = []
    pacing = outcome in ('feedback_after_pacing', 'queued_frame_after_pacing')
    if pacing:
        # Delay only the first delivery. Cached subsequent actions are immediate.
        now = [10.]
        def sleep(seconds):
            now[0] += seconds
            time.sleep(.001)  # Let the actual inference thread publish its result.
        clock = NS(monotonic=lambda: now[0], monotonic_ns=lambda: round(now[0] * 1e9), sleep=sleep)
        monkeypatch.setattr(live, 'time', clock)
        read_feedback = device.read
        def stamped_read():
            sample, interval = read_feedback()
            interval['end']['monotonic_ns'] = clock.monotonic_ns()
            return sample, interval
        monkeypatch.setattr(device, 'read', stamped_read)
        from robot_learning_workbench.learning import benchmark
        monkeypatch.setattr(benchmark, 'time', NS(perf_counter_ns=clock.monotonic_ns))

    clock_offset_ns = 0
    read, write = bus.sync_read, bus.sync_write
    def read_register(name, **opts):
        if name == 'Torque_Enable':
            return dict.fromkeys(JOINTS, bus.torque)
        if name == 'Goal_Position' and outcome in ('hold_readback_lost', 'failure_unknown_stop') and len(packets) == 3:
            raise TimeoutError('Stop hold readback lost')
        return read(name, **opts)
    bus.sync_read = read_register
    def write_register(name, payload, **opts):
        nonlocal clock_offset_ns
        assert opts == {'normalize': False, 'num_retry': 0}
        if name == 'Goal_Position':
            packets.append(dict(payload))
            goal_times.append(live.time.monotonic())
            write(name, payload, **opts)
            if outcome == 'expired_after_send' and len(packets) == 2:
                clock_offset_ns = 201_000_000
        else:
            assert name == 'Torque_Enable' and len(set(payload.values())) == 1
            bus.torque = next(iter(payload.values()))
            if bus.torque == 1 and outcome == 'activation_ack_lost':
                bus.present['shoulder_pan'] += 5
                raise TimeoutError('Torque enable acknowledgement lost')
    bus.sync_write = write_register
    bus.torque = int(outcome in ('hold_readback_lost', 'failure_unknown_stop'))
    initial_raw = dict(bus.present)
    measured = device.precision_mapper.calibrated_to_observation(
        {name: bus._normalize({motor.id: initial_raw[name]})[motor.id] for name, motor in bus.motors.items()},
        raw=initial_raw)
    limit = np.array(list(measured.values())) + .01
    inverted = []
    release = Event()
    inference_started = Event()
    inference_done = Event()
    policy_resets = []
    stop_acks = []
    class Camera:
        metadata = {}
        def start(self): pass
        def close(self): pass
        def nearest(self, *_):
            now = live.time.monotonic_ns() if pacing else time.monotonic_ns()
            return {'rgb': np.zeros((480,640,3),np.uint8), 'sequence': 1,
                    'read_start': {'monotonic_ns': now-1}, 'read_end': {'monotonic_ns': now}}

    if outcome == 'expired_after_send':
        monkeypatch.setattr(live, 'time', NS(monotonic=time.monotonic, sleep=time.sleep,
                                           monotonic_ns=lambda: time.monotonic_ns() + clock_offset_ns))
    monkeypatch.setattr(recipe, 'verify_prepared_inputs', lambda _: None)
    monkeypatch.setattr(live, 'open_inputs', lambda _: (device, {'side': Camera(), 'wrist': Camera()}))
    monkeypatch.setattr(live, 'policy_bundle', lambda _: (
        NS(reset=lambda: policy_resets.append(inference_done.is_set()),
           _action_queue=[1] if outcome == 'queued_frame_after_pacing' else []), None, None, {}, {}))
    monkeypatch.setattr(live, 'policy_camera_grids', lambda _: dict.fromkeys(('side', 'wrist'), {}))
    monkeypatch.setattr('real2sim_builder.cameras.rectify_rgb', lambda image, grid, **kw: image)
    monkeypatch.setattr(policy, 'observation_batch', lambda *args, **kwargs: {})
    monkeypatch.setattr(configuration, 'follower_command', lambda *a, **k: ('cmd', device.precision_mapper))
    monkeypatch.setattr(calibration, 'execution_urdf', lambda _: None)
    monkeypatch.setattr(calibration, 'joint_specs', lambda _: {})
    lower = np.array(list(measured.values())) + .005 if outcome == 'unsafe_feedback' else np.full(6, -3.)
    monkeypatch.setattr(live, 'execution_command_bounds', lambda *_: dict(zip(JOINTS, zip(lower, limit))))
    def inverse(action):
        if pacing and not inverted:
            now[0] += .057
        inverted.append(action.copy())
        return action - .25
    monkeypatch.setattr(effective_profile, 'pipeline_policy_adapter',
                        lambda *_: (None if outcome == 'missing_p2' else NS(real_to_sim=lambda q: np.asarray(q)+.25, sim_to_real=inverse),
                                    {'enabled': True, 'profile_name': 'P2', 'source': 'scene'}))
    def infer(*_a, **_kw):
        inference_workers.append(current_thread())
        if outcome == 'hung_inference':
            inference_started.set()
            release.wait(timeout=3.)  # Finite safety valve on the unfixed baseline.
            inference_done.set()
        if outcome == 'failure_unknown_stop' and len(packets) == 2:
            raise ValueError('second policy input invalid')
        if outcome == 'cadence':
            time.sleep(.015)
        if outcome in ('cancel', 'timeout') or outcome == 'active_cancel' and len(packets) == 3:
            inference_started.set()
            release.wait(timeout=2.)
            time.sleep(.025)
            inference_done.set()
        return np.full((1,6), np.nan if outcome=='nonfinite' else 10.)
    monkeypatch.setattr(policy, 'infer', infer)
    if outcome in ('cancel', 'timeout', 'active_cancel'):
        close_device = device.close

        def end_inference_after_robot_cleanup():
            close_device()
            release.set()

        monkeypatch.setattr(device, 'close', end_inference_after_robot_cleanup)
    monkeypatch.setattr(live, '_POLICY_APPROVAL_TIMEOUT_S', .02, raising=False)
    sent_approval = False
    def commands():
        nonlocal sent_approval
        if outcome != 'no_approval' and not sent_approval:
            sent_approval = True
            return [{'kind': 'policy_approve', 'command_id': 'approve',
                     'payload': {'workspace_clear': outcome != 'rejected_approval', 'emergency_stop_ready': True}}]
        if (outcome in ('cancel', 'active_cancel', 'hung_inference') and inference_started.is_set()
                or outcome in ('cancel_after_send', 'hold_readback_lost') and len(packets) == 2):
            return [{'kind': 'cancel', 'command_id': 'stop'}]
        return []
    plan = NS(stage='real_evaluation', scene=NS(), output_path=tmp_path/'out',
              effective_settings={'execution': {'mode': 'execute', 'enable_motion': True,
                                  'max_frames': {'active_cancel': 3, 'execute': 2, 'cadence': 8,
                                                 'feedback_after_pacing': 2, 'queued_frame_after_pacing': 2,
                                                 'failure_unknown_stop': 2}.get(outcome, 1),
                                  'max_joint_delta_rad': .05, 'max_joint_speed_rad_s': .5,
                                  'inference_timeout_s': .1 if outcome == 'cadence' else .05}},
              resolved_inputs={'device_command_calibration': {'value': 'cmd'},
                               'device_observation_calibration': {'value': 'obs'}}, input_documents={})
    try:
        if outcome == 'stale':
            original = Camera.nearest
            def stale(camera, *args):
                packet = original(camera, *args)
                packet['read_end']['monotonic_ns'] -= 300_000_000
                return packet
            monkeypatch.setattr(Camera, 'nearest', stale)
        if outcome in ('no_approval', 'rejected_approval'):
            with pytest.raises(Exception, match='operator approval'):
                live.run(plan, events=stop_acks.append, commands=commands)
            assert packets == [] and 'connect' not in trace and not plan.output_path.exists()
            return
        if outcome in ('nonfinite', 'timeout', 'stale', 'missing_p2', 'unsafe_feedback', 'activation_ack_lost'):
            expected = TimeoutError if outcome in ('timeout', 'stale', 'activation_ack_lost') else ValueError
            with pytest.raises(expected):
                live.run(plan, events=stop_acks.append, commands=commands)
        elif outcome == 'failure_unknown_stop':
            with pytest.raises((ValueError, live.DeviceError)):
                live.run(plan, events=stop_acks.append, commands=commands)
        elif outcome == 'hold_readback_lost':
            with pytest.raises(live.DeviceError, match='Stop hold readback lost'):
                live.run(plan, events=stop_acks.append, commands=commands)
        else:
            result = live.run(plan, events=lambda row: stop_acks.append(row) if row['kind']=='command_ack' else None,
                              commands=commands)
            assert result.status == ('cancelled' if outcome in ('cancel', 'active_cancel', 'cancel_after_send', 'hung_inference')
                                     else 'completed')
            if outcome == 'hung_inference':
                assert ('disconnect', False) in trace
                assert not inference_done.is_set(), 'Shutdown waited for the hung policy'
                assert policy_resets == [False] and inference_workers[0].daemon
    finally:
        release.set()
        if outcome == 'hung_inference' and inference_workers:
            inference_workers[0].join(timeout=1.)
    report = json.loads((plan.output_path/'hardware-report.json').read_text())
    if outcome in ('cancel', 'timeout', 'active_cancel'):
        assert inference_done.is_set() and not inference_workers[-1].is_alive()
        assert policy_resets == [False, True]
    if outcome in ('execute', 'active_cancel'):
        assert report['arm_commands'] == 2
        assert packets[0] == initial_raw and packets[1] == initial_raw
        np.testing.assert_array_equal(inverted[0], [10.]*6)
        sent = np.array(report['observations'][0]['encoded_follower_target_rad'])
        actual = np.array(list(measured.values()))
        np.testing.assert_allclose(sent, actual, atol=1e-10)
        second = np.array(report['observations'][1]['encoded_follower_target_rad'])
        assert np.all(second <= limit) and np.max(abs(second-actual)) <= .5/30
        assert np.any(second > actual)
        if outcome == 'active_cancel':
            assert len(packets) == 4
            assert any(row['payload']['command_id'] == 'stop' for row in stop_acks)
        assert report['operator_approval']['command_id'] == 'approve'
        assert report['inference_benchmark']['latency_ms']['command_delivery']['samples'] == report['arm_commands']
        from robot_learning_workbench.data.native import load_catalog
        catalog = load_catalog(plan.output_path)
        assert catalog.execution['review_only'] and catalog.episodes[0].num_frames == report['arm_commands']
        evidence = json.loads((plan.output_path/'experiment_manifest.json').read_text())
        assert evidence['calibration_profile']['profile_name'] == 'P2'
    elif outcome == 'cadence':
        assert report['arm_commands'] == 8
        # The first write is the activation hold, the last is the stop hold.
        intervals = np.diff(goal_times[1:-1])
        assert np.min(intervals) >= .031 and np.median(intervals) < .044, intervals
        assert len(set(inference_workers)) == 1
        assert not inference_workers[0].is_alive()
    elif pacing:
        second = report['observations'][1]
        earliest_read = goal_times[1] + 1 / 30 - 1e-8
        command_read = second['command_feedback_interval']['end']['monotonic_ns'] / 1e9
        if outcome == 'queued_frame_after_pacing':
            assert second['timestamp_ns'] / 1e9 >= earliest_read
        assert command_read >= earliest_read
        assert report['inference_benchmark']['latency_ms']['command_delivery']['max'] < 1.
    elif outcome == 'failure_unknown_stop':
        assert report['motion_stop']['state'] == 'unknown'
        assert report.get('command_effect') == 'unknown'
        assert report['status'] == 'FAILED' and report['arm_commands'] == 1
    elif outcome == 'expired_after_send':
        assert report['status'] == 'EXECUTION_COMPLETED' and report['arm_commands'] == 1
        assert report['observations'][0]['command_sent'] is True
    else:
        if outcome == 'cancel_after_send':
            from robot_learning_workbench.data.native import load_catalog, read_array
            catalog = load_catalog(plan.output_path)
            assert report['arm_commands'] == 1 and len(packets) == 3
            assert read_array(catalog.episodes[0], 'obs/events/command_sent').tolist() == [True]
        elif outcome == 'activation_ack_lost':
            assert report['arm_commands'] == 0
            assert packets == [initial_raw, bus.present]
        elif outcome == 'hold_readback_lost':
            assert report['command_effect'] == 'unknown' and report['motion_stop']['state'] == 'unknown'
            assert report['torque_commands'] == 0 and bus.torque == 1
            assert any(row['payload'].get('command_id') == 'stop' and row['payload']['status'] == 'rejected'
                       for row in stop_acks)
        else:
            assert report['arm_commands'] == 0 and packets == [] and bus.torque == 0
    if outcome == 'missing_p2':
        assert trace == []
    else:
        assert ('disconnect', False) in trace
    if outcome in ('execute', 'active_cancel', 'cancel_after_send', 'activation_ack_lost'):
        assert report['torque_commands'] == 6
        assert packets[-1] == bus.present
        assert bus.torque == 0
