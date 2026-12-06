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


@pytest.mark.parametrize('fail_second',[False,True])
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
    def infer(*a,**kw):
        calls.append('infer')
        if fail_second and calls.count('infer')==2:raise ValueError('Controlled second inference error')
        return np.ones((1,6))*.2
    monkeypatch.setattr(policy,'infer',infer)
    scene=NS(scene={'robot':{'model_sha256':'a'*64}})
    p=NS(stage='real_evaluation',effective_settings={'execution':{'mode':'observe_only','max_frames':2}},input_documents={},resolved_inputs={},scene=scene,output_path=tmp_path/'out')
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
    plan=NS(stage='real_evaluation',scene=None,effective_settings={'execution':options},output_path=tmp_path/'out')
    with pytest.raises(TimeoutError):live.run(plan,events=lambda _:None,commands=lambda:())
    report=json.loads((plan.output_path/'hardware-report.json').read_text())
    assert report['status']=='FAILED' and 0<report['frames']<100
    assert 'send' not in trace


@pytest.mark.parametrize('outcome', ['execute', 'nonfinite', 'cancel', 'timeout', 'active_cancel', 'stale'])
def test_policy_execute_limits_raw_goals_and_stops_before_late_actions(tmp_path, monkeypatch, outcome):
    from threading import Event
    import time
    from robot_learning_workbench import recipe
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.robot import calibration, configuration, effective_profile

    device, sdk, trace = make(tmp_path)
    device.read_only = True  # Same public read-only boundary as the production SDK.
    bus = sdk.bus
    packets = []
    read, write = bus.sync_read, bus.sync_write
    bus.sync_read = lambda name, **opts: dict.fromkeys(JOINTS, bus.torque) if name == 'Torque_Enable' else read(name, **opts)
    def write_register(name, payload, **opts):
        assert opts == {'normalize': False, 'num_retry': 0}
        if name == 'Goal_Position':
            packets.append(dict(payload))
            write(name, payload, **opts)
        else:
            assert name == 'Torque_Enable' and set(payload.values()) == {1}
            bus.torque = 1
    bus.sync_write = write_register
    bus.torque = 0
    initial_raw = dict(bus.present)
    measured = device.precision_mapper.calibrated_to_observation(
        {name: bus._normalize({motor.id: initial_raw[name]})[motor.id] for name, motor in bus.motors.items()},
        raw=initial_raw)
    limit = np.array(list(measured.values())) + .01
    inverted = []
    release = Event()
    inference_started = Event()
    stop_acks = []
    class Camera:
        metadata = {}
        def start(self): pass
        def close(self): pass
        def nearest(self, *_):
            now = time.monotonic_ns()
            return {'rgb': np.zeros((480,640,3),np.uint8), 'sequence': 1,
                    'read_start': {'monotonic_ns': now-1}, 'read_end': {'monotonic_ns': now}}

    monkeypatch.setattr(recipe, 'verify_prepared_inputs', lambda _: None)
    monkeypatch.setattr(live, 'open_inputs', lambda _: (device, {'side': Camera(), 'wrist': Camera()}))
    monkeypatch.setattr(live, 'policy_bundle', lambda _: (NS(reset=lambda: None), None, None, {}, {}))
    monkeypatch.setattr(live, 'policy_camera_grids', lambda _: dict.fromkeys(('side', 'wrist'), {}))
    monkeypatch.setattr('real2sim_builder.cameras.rectify_rgb', lambda image, grid, **kw: image)
    monkeypatch.setattr(policy, 'observation_batch', lambda *args, **kwargs: {})
    monkeypatch.setattr(configuration, 'follower_command', lambda *a, **k: ('cmd', device.precision_mapper))
    monkeypatch.setattr(calibration, 'execution_urdf', lambda _: None)
    monkeypatch.setattr(calibration, 'joint_specs', lambda _: {})
    monkeypatch.setattr(live, 'execution_command_bounds', lambda *_: dict(zip(JOINTS, zip(np.full(6, -3.), limit))))
    def inverse(action):
        inverted.append(action.copy())
        return action - .25
    monkeypatch.setattr(effective_profile, 'pipeline_policy_adapter',
                        lambda *_: (NS(real_to_sim=lambda q: np.asarray(q)+.25, sim_to_real=inverse),
                                    {'enabled': True, 'profile_name': 'P2', 'source': 'scene'}))
    def infer(*_a, **_kw):
        if outcome in ('cancel', 'timeout') or outcome == 'active_cancel' and packets:
            inference_started.set()
            release.wait(timeout=2.)
        return np.full((1,6), np.nan if outcome=='nonfinite' else 10.)
    monkeypatch.setattr(policy, 'infer', infer)
    def commands():
        if outcome in ('cancel', 'active_cancel') and inference_started.is_set() and not stop_acks:
            return [{'kind': 'cancel', 'command_id': 'stop'}]
        return []
    plan = NS(stage='real_evaluation', scene=NS(), output_path=tmp_path/'out',
              effective_settings={'execution': {'mode': 'execute', 'enable_motion': True,
                                  'max_frames': 2 if outcome == 'active_cancel' else 1,
                                  'max_joint_delta_rad': .05, 'max_joint_speed_rad_s': .5,
                                  'inference_timeout_s': .05}},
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
        if outcome in ('nonfinite', 'timeout', 'stale'):
            expected = TimeoutError if outcome == 'timeout' else ValueError
            with pytest.raises(expected):
                live.run(plan, events=stop_acks.append, commands=commands)
        else:
            result = live.run(plan, events=lambda row: stop_acks.append(row) if row['kind']=='command_ack' else None,
                              commands=commands)
            assert result.status == ('cancelled' if outcome in ('cancel', 'active_cancel') else 'completed')
    finally:
        release.set()
    report = json.loads((plan.output_path/'hardware-report.json').read_text())
    if outcome in ('execute', 'active_cancel'):
        assert report['arm_commands'] == 1 and packets[0] == initial_raw and len(packets) == 2
        np.testing.assert_array_equal(inverted[0], [10.]*6)
        sent = np.array(report['observations'][0]['encoded_follower_target_rad'])
        actual = np.array(list(measured.values()))
        assert np.all(sent <= limit) and np.any(sent > actual)
        assert np.max(abs(sent-actual)) <= .5/30
    else:
        assert report['arm_commands'] == 0 and packets == [] and bus.torque == 0
    assert ('disconnect', False) in trace
