"""Real policy contracts and regressions."""

import copy
import json
import numpy as np
import pytest
import time
import yaml

from pathlib import Path
from real2sim_builder.files import read, sha
from robot_learning_workbench import run as worker
from robot_learning_workbench.recipe import prepare_recipe, read_recipe
from robot_learning_workbench.robot import control, devices, live, offline
from robot_learning_workbench.robot.calibration import (
    joint_specs,
    JOINTS,
    PrecisionMapper,
)
from authoring_fixture import bound, CURRENT
from authoring_fixture import robot_lifecycle_make as make
from time import perf_counter_ns
from types import SimpleNamespace, SimpleNamespace as NS


# Gripper only

def follower(tmp_path):
    f,sdk,trace=make(tmp_path);f.read_only=True;f.connect()
    e=f.profile['joints']['gripper'];raw=round(e['anchor_raw'])
    sdk.bus.present['gripper']=raw;sdk.bus.goal['gripper']=raw
    def read(register,joint,normalize=False):
        assert joint=='gripper'
        return {'Torque_Enable':1,'Operating_Mode':0,'Present_Position':sdk.bus.present[joint],'Goal_Position':sdk.bus.goal[joint]}[register]
    def write(register,joint,value,normalize=False,num_retry=0):
        assert num_retry == 0
        assert joint=='gripper' and register=='Goal_Position' and not normalize
        trace.append(('write_one',register,joint,value));sdk.bus.goal[joint]=value;sdk.bus.present[joint]=value
    sdk.bus.read=read;sdk.bus.write=write
    return f,sdk,trace,raw

def test_only_single_approved_gripper_register_is_written(tmp_path):
    f,sdk,t,raw=follower(tmp_path)
    limits={n:e['limits']for n,e in f.profile['joints'].items()}
    target=f.precision_mapper.raw_to_observation(dict(sdk.bus.present, gripper=raw+1))['gripper']
    p=devices.gripper_proposal(f,target,model_bounds=limits,max_delta_raw=1)
    assert p['motor_id']==6 and p['raw_delta']==1
    with pytest.raises(devices.DeviceError):devices.send_gripper_once(f,p,approved=False)
    out=devices.send_gripper_once(f,p,approved=True)
    assert out['sent_joint']=='gripper' and out['command_count']==1
    with pytest.raises(devices.DeviceError):devices.send_gripper_once(f,p,approved=True)
    f.close()
    assert [x for x in t if isinstance(x,tuple) and x[0]=='write_one']==[('write_one','Goal_Position','gripper',raw+1)]
    assert 'disable'not in t and 'configure'not in t and 'send'not in t

@pytest.mark.parametrize('settles', [True, False])
def test_gripper_one_count_disagreement_gets_one_read_only_recheck(tmp_path, settles):
    f, sdk, trace, raw = follower(tmp_path)
    target = f.precision_mapper.raw_to_observation(dict(sdk.bus.present, gripper=raw+1))['gripper']
    limits = {n:e['limits'] for n,e in f.profile['joints'].items()}
    read = sdk.bus.read
    goals = []
    def sample(register, *args, **kwargs):
        if register == 'Goal_Position':
            goals.append(raw if settles and goals else raw-1)
            return goals[-1]
        return read(register, *args, **kwargs)
    sdk.bus.read = sample
    try:
        if settles:
            result = devices.gripper_proposal(f, target, model_bounds=limits, max_delta_raw=1)
            assert result['feedback_reads'] == 2 and result['hold_goal_raw'] == result['current_raw'] == raw
        else:
            with pytest.raises(devices.DeviceError, match=f'목표 RAW {raw-1}, 실측 RAW {raw}'):
                devices.gripper_proposal(f, target, model_bounds=limits, max_delta_raw=1)
        assert len(goals) == 2 and not any(isinstance(item, tuple) and item[0]=='write_one' for item in trace)
    finally:
        f.close()


def test_gripper_changed_hold_requires_another_proposal_and_approval(tmp_path):
    f, sdk, trace, raw = follower(tmp_path)
    target = f.precision_mapper.raw_to_observation(dict(sdk.bus.present, gripper=raw+2))['gripper']
    limits = {n:e['limits'] for n,e in f.profile['joints'].items()}
    try:
        first = devices.gripper_proposal(f, target, model_bounds=limits, max_delta_raw=2)
        sdk.bus.present['gripper'] = sdk.bus.goal['gripper'] = raw+1
        with pytest.raises(devices.GripperPoseChanged, match='승인 폐기'):
            devices.send_gripper_once(f, first, approved=True)
        current = devices.gripper_proposal(f, target, model_bounds=limits, max_delta_raw=2)
        assert current['raw_delta'] == 1 and current['target_raw'] == first['target_raw']
        with pytest.raises(devices.DeviceError, match='identity'):
            devices.send_gripper_once(f, first, approved=True)
        assert not any(isinstance(item, tuple) and item[0]=='write_one' for item in trace)
        devices.send_gripper_once(f, current, approved=True)
        with pytest.raises(devices.DeviceError):
            devices.send_gripper_once(f, current, approved=True)
        assert [x for x in trace if isinstance(x,tuple) and x[0]=='write_one']==[('write_one','Goal_Position','gripper',raw+2)]
    finally:
        f.close()


def test_unapproved_large_or_stale_motion_is_blocked(tmp_path):
    f,_,t,_=follower(tmp_path);limits={n:e['limits']for n,e in f.profile['joints'].items()}
    with pytest.raises(devices.DeviceError):devices.gripper_proposal(f,100.,model_bounds=limits,max_delta_raw=1)
    assert not any(isinstance(x,tuple)and x[0]=='write_one'for x in t)
    f.close()

def test_actual_sdk_needs_explicit_command_phase_binding(tmp_path):
    f,sdk,t,raw=follower(tmp_path)
    class OfficialBus(type(sdk.bus)):
        __module__='lerobot.motors.feetech.feetech'
    sdk.bus.__class__=OfficialBus
    with pytest.raises(devices.DeviceError,match='command Calibration'):
        devices.gripper_proposal(f,0.,model_bounds={n:e['limits']for n,e in f.profile['joints'].items()},max_delta_raw=1)
    f.close()

@pytest.mark.parametrize('cancel_position',[None,'first','last','duplicate','send_timeout','resolved','conflict','changed','new_pose'])
def test_worker_waits_for_exact_proposal_and_supervised_one_shot_approval(tmp_path,monkeypatch,cancel_position):
    from types import SimpleNamespace as NS
    from robot_learning_workbench.robot import live,configuration
    from robot_learning_workbench import recipe
    f,sdk,trace,raw=follower(tmp_path)
    entry=f.profile['joints']['gripper'];target=(raw+1-entry['anchor_raw'])*entry['rad_per_count']+entry['reference_angle_rad']
    proposal=[]; rejected=[]
    monkeypatch.setattr(live,'open_inputs',lambda _: (f,{}))
    monkeypatch.setattr(configuration,'bind_gripper_command',lambda *a: {'motion_approved':False})
    model=tmp_path/'model.urdf'
    # Joint limits used from exact model bytes in this fixture.
    model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"><origin xyz="0 0 0"/><parent link="p"/><child link="c"/><axis xyz="0 0 1"/><limit lower="'+str(e['limits'][0])+'" upper="'+str(e['limits'][1])+'"/></joint>'for n,e in f.profile['joints'].items())+'</robot>')
    p=NS(stage='teleoperation',scene=NS(files=[NS(path=model.name)], root=tmp_path, calibration={'records':{}}, scene={'robot':{'asset_path':model.name}}),
        input_documents={'device_profile':{'command_calibration_id':'explicit_command'}},output_path=tmp_path/'result',effective_settings={'execution':{'mode':'gripper_once','gripper_target_rad':target,'max_gripper_delta_raw':1}})
    if cancel_position in ('resolved', 'conflict'):
        p.resolved_inputs = {'device_command_calibration': {'value': 'prepared_command'}}
        if cancel_position == 'resolved':
            p.input_documents['device_profile'].clear()
    if cancel_position == 'new_pose':
        p.effective_settings['execution']['max_gripper_delta_raw'] = 2
    if cancel_position == 'changed':
        check = f._check_identity
        def recheck(*args, **kwargs):
            if proposal:
                raise ValueError('Calibration changed before send')
            return check(*args, **kwargs)
        monkeypatch.setattr(f, '_check_identity', recheck)
    def events(event):
        if 'gripper_proposal'in event.get('payload',{}).get('progress',{}):proposal.append(event['payload']['progress']['gripper_proposal'])
        if event['kind']=='command_ack' and event['payload']['status']=='rejected':
            rejected.append(event['payload']['command_id'])
    delivered = 0
    def commands():
        nonlocal delivered
        if delivered == len(proposal):return ()
        delivered = len(proposal)
        from robot_learning_workbench.robot.calibration import fingerprint
        approve={'kind':'gripper_approve','command_id':'approved','payload':{'proposal_sha256':fingerprint(proposal[0]),'target_raw':proposal[0]['target_raw'],'supervised':True,'clear':True,'stop_ready':True}}
        if cancel_position == 'new_pose':
            if len(proposal) == 1:
                sdk.bus.goal['gripper'] = sdk.bus.present['gripper'] = raw-1
                return (approve, dict(approve, command_id='stale'))
            assert rejected == ['approved', 'stale']
            assert not any(isinstance(row, tuple) and row[0]=='write_one' for row in trace)
            assert proposal[1]['raw_delta'] == 2 and proposal[1]['current_raw'] == raw-1
            approve['payload']['proposal_sha256'] = fingerprint(proposal[1])
            return (dict(approve, command_id='fresh'),)
        cancel={'kind':'cancel','command_id':'cancel'}
        return (cancel,approve)if cancel_position=='first'else(approve,cancel)if cancel_position=='last'else(approve,{**approve,'command_id':'second'})if cancel_position=='duplicate'else(approve,)
    if cancel_position in ('conflict', 'changed'):
        with pytest.raises(ValueError, match='Calibration'):
            live.run(p, events=events, commands=commands)
        assert bool(proposal) == (cancel_position == 'changed')
        assert not any(isinstance(row, tuple) and row[0] == 'write_one' for row in trace)
        return
    if cancel_position=='send_timeout':
        def timeout(*a,**kw):raise TimeoutError('Goal delivery unknown')
        sdk.bus.write=timeout
        with pytest.raises(devices.DeviceError):live.run(p,events=events,commands=commands)
        import json
        report=json.loads((p.output_path/'gripper-report.json').read_text())
        assert report['command_sent']=='unknown' and report['effect']=='unknown' and report['status']=='FAILED'
        return
    result=live.run(p,events=events,commands=commands)
    assert result.status==('cancelled'if cancel_position in ('first','last')else'completed')
    assert len(proposal) == (2 if cancel_position == 'new_pose' else 1)
    assert len([r for r in trace if isinstance(r,tuple)and r[0]=='write_one'])==(0 if cancel_position in ('first','last')else 1)

@pytest.mark.parametrize('hazard',['goal_changed','stopped','expired','packet_changed','stopped_during_read'])
def test_approval_is_invalidated_before_any_goal_write(tmp_path,hazard):
    f,sdk,trace,raw=follower(tmp_path);e=f.profile['joints']['gripper']
    target=(raw+1-e['anchor_raw'])*e['rad_per_count']+e['reference_angle_rad']
    p=devices.gripper_proposal(f,target,model_bounds={n:e['limits']for n,e in f.profile['joints'].items()},max_delta_raw=1)
    if hazard=='goal_changed':sdk.bus.goal['gripper']=raw+10
    if hazard=='stopped':f.stop()
    if hazard=='expired':p['created_ns']-=60_000_000_000
    if hazard=='packet_changed':p['target_raw']+=2
    if hazard=='stopped_during_read':
        read=sdk.bus.read
        def stop_on_read(*a,**kw):
            f.stop();return read(*a,**kw)
        sdk.bus.read=stop_on_read
    with pytest.raises(devices.DeviceError):devices.send_gripper_once(f,p,approved=True)
    f.close()
    assert not any(isinstance(x,tuple)and x[0]=='write_one'for x in trace)

def exercise_approved_memory(plan, mapper, measured_q):
    """Drive a prepared command through the physical worker on integer RAM registers."""
    from robot_learning_workbench.robot.teleoperation import fake_device
    from robot_learning_workbench.learning import policy
    from scene_contract.so101 import fingerprint, joint_angle
    from scene_contract.effective_calibration import mapping_coordinates

    mode = plan.effective_settings['execution']['mode']
    assert mode in ('execute','gripper_once')
    initial = dict(zip(JOINTS,np.asarray(measured_q).tolist(),strict=True))
    initial_raw = mapper.urdf_to_raw(initial)
    joint = 'gripper' if mode=='gripper_once' else 'shoulder_pan'
    step = -1 if initial[joint]>0 else 1
    requested = joint_angle(mapper.profile['joints'][joint],initial_raw[joint]+step)
    writes, queued = [], []

    def observer(spec, profile):
        assert mapping_coordinates(profile)==mapping_coordinates(mapper.profile)
        device = fake_device(spec,profile,initial_model_q=initial)
        device.read_only = True
        bus = device.bus
        if mode=='gripper_once':
            bus.sync_write('Torque_Enable',{'gripper':1},normalize=False)
        send = bus.sync_write
        def write(name, packet, **kwargs):
            assert kwargs.get('normalize') is False and kwargs.get('num_retry',0)==0
            assert all(type(value) is int for value in packet.values())
            writes.append((name,dict(packet)))
            send(name,packet,**kwargs)
        bus.sync_write = write
        bus.write = lambda name, joint, value, **kwargs: write(name,{joint:value},**kwargs)
        return device

    class Camera:
        metadata = {'synthetic_input':True}
        image = np.zeros((480,640,3),np.uint8)
        def start(self): pass
        def close(self): pass
        def nearest(self, target_ns=None, **kwargs):
            when = time.monotonic_ns() if target_ns is None else target_ns
            return dict(rgb=self.image,sequence=when,read_start={'monotonic_ns':when-1},
                        read_end={'monotonic_ns':when})

    def infer(model, pre, post, batch, **kwargs):
        target = batch['observation.state'].numpy().astype(float)
        if mode=='gripper_once':
            target[0,5] = requested
        else:
            target[0,0] += requested-initial[joint]
        return target

    def events(event):
        progress = event['payload'].get('progress',{})
        if target := progress.get('policy_approval_target'):
            queued.append(dict(kind='policy_approve',episode_id=target,command_id='one',
                               payload=dict(workspace_clear=True,emergency_stop_ready=True)))
        if proposal := progress.get('gripper_proposal'):
            assert not writes
            queued.append(dict(kind='gripper_approve',command_id='one',
                payload=dict(proposal_sha256=fingerprint(proposal),target_raw=proposal['target_raw'],
                             supervised=True,clear=True,stop_ready=True)))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(live,'create_observer',observer)
        patch.setattr(live.CameraReader,'from_config',lambda _:Camera())
        patch.setattr(policy,'policy_inputs',lambda *_:(NS(reset=lambda:None),None,None,dict(step=1),
                                                        dict(joint_order=list(JOINTS))))
        patch.setattr(policy,'infer',infer)
        result = live.run(plan,events=events,commands=lambda: [queued.pop()] if queued else [])
    assert result.status=='completed', result
    goals = [values for register,values in writes if register=='Goal_Position']
    if mode=='gripper_once':
        assert goals==[{'gripper':initial_raw['gripper']+step}] and len(writes)==1
    else:
        assert len(goals)>=2 and goals[0]==initial_raw and all(set(packet)==set(JOINTS) for packet in goals)
    return result


def policy_scene():
    return NS(root=CURRENT.parent, files=[NS(path=CURRENT.name)], calibration={'records':{}},
              scene=dict(units={'angle':'rad'},frames={},robot={'asset_path':CURRENT.name,'joint_order':list(JOINTS)},
                         cameras={n:dict(resolution=[640,480]) for n in ('side','wrist')}))


def review_fixture(directory, profile=None, *, offset=.05, approve=True):
    from authoring_fixture import forward_fit
    from scene_contract.calibration_set import SCHEMA, follower_setup
    from robot_learning_workbench.robot.effective_profile import (
        FILENAME, inverse_review, check_inverse_approval, set_inverse_approval,
    )
    from real2sim_builder.files import write
    from shutil import copytree
    if profile is None:
        profile = bound('follower')[1].profile
    mapper = PrecisionMapper(profile)
    root = directory / 'published'
    copytree(CURRENT.parent, root)
    config = directory / 'devices' / 'fixture' / 'capture.yaml'
    config.parent.mkdir(parents=True)
    master = directory / 'calibration' / 'arm' / 'r001' / 'calibration.json'
    master.parent.mkdir(parents=True)
    ref = dict(set_id='arm',revision='r001')
    device = dict(id=profile['identity']['id'],usb_identity=dict(serial='fixture-follower'))
    write(master,dict(ref,schema=SCHEMA,physical_verified=False,units='rad',coordinates='real_model_rad',
                      command='absolute_position',joint_order=list(JOINTS),
                      roles=dict(follower=dict(device=device,profile=profile))),json_format=True)
    write(config.parent/'device.json',dict(role='follower',calibration_set=ref,
          sdk=dict(id=device['id'],use_degrees=True),usb_identity=device['usb_identity']),json_format=True)
    write(config.parent/'cameras.json',dict(cameras={n:dict(index_or_path=n) for n in ('side','wrist')}),json_format=True)
    write(config,dict(inputs=dict(device_profile='device.json',calibration_profile=str(master),
                                 robot_model=str(CURRENT),camera_config='cameras.json'),
                      calibration_set=dict(ref,path=str(master))),json_format=True)
    frames = {name:dict(parent=parent,T_parent_from_frame=np.eye(4).tolist(),state='reference')
              for name,parent in (('world',None),('robot_base','world'),('side','world'),('wrist','robot_base'))}
    cameras = {role:dict(frame_id=role,K=np.eye(3).tolist(),resolution=[640,480],distortion=[0.]*5)
               for role in ('side','wrist')}
    scene = NS(root=root,calibration={'records':{}},files=[NS(path=CURRENT.name),NS(path=FILENAME)],
               scene=dict(units={'angle':'rad'},robot=dict(asset_path=CURRENT.name),frames=frames,engines={'mujoco':{}},
                          cameras=cameras,validation=dict(follower_setup=follower_setup(config))))
    record = forward_fit(mapper.metadata(),root/CURRENT.name,offset=offset)
    write(root/FILENAME,record,json_format=True)
    from robot_learning_workbench.data.control_contract import correction_semantics
    resolved = dict(device_effective_calibration=dict(path=str(root/FILENAME),source='scene',coefficients=correction_semantics(record)),
                    calibration_set=dict(configuration=str(config)))
    initial = inverse_review(config,scene)
    measurements = []
    for q in initial['holdout_q']:
        raw = mapper.urdf_to_raw(dict(zip(JOINTS,q)))
        measurements.append(dict(raw=[int(raw[name]) for name in JOINTS],model_q=[q[0]+offset,*q[1:]]))
    evidence = dict(setup=initial['target'],measurements=measurements,inspection='Synthetic bench fixture')
    if approve:
        review = inverse_review(config,scene,evidence=evidence)
        assert review['valid'],review['issues']
        set_inverse_approval(config,scene,review=review,reviewer='fixture')
        resolved['calibration_set']['inverse_approval'] = check_inverse_approval(config,scene)
    return config, scene, resolved, evidence


@pytest.fixture(scope='module')
def policy_approval(tmp_path_factory):
    return review_fixture(tmp_path_factory.mktemp('reviewed'))[2]


def test_inverse_approval_revocation_wins_over_slow_reviews(tmp_path,monkeypatch):
    from robot_learning_workbench.robot import effective_profile,registration

    config,scene,resolved,evidence = review_fixture(tmp_path)
    previous = read(config)
    review = effective_profile.inverse_review(config,scene,evidence=evidence)
    validate = effective_profile.inverse_review

    def concurrent_revoke(*args,**kwargs):
        result = validate(*args,**kwargs)
        effective_profile.set_inverse_approval(config,scene)
        return result
    monkeypatch.setattr(effective_profile,'inverse_review',concurrent_revoke)
    with pytest.raises(ValueError, match='검토 중'):
        effective_profile.set_inverse_approval(config,scene,review=review,reviewer='concurrent')
    # A previously validated selection can finish later. It owns only its own field.
    registration.update_device_consent(config,'teleop_alignment',None,previous)
    assert 'inverse_approval' not in read(config)
    with pytest.raises(ValueError,match='취소'):
        effective_profile.require_inverse_approval(NS(resolved_inputs=resolved))


def test_inverse_review_requires_independent_measurements_and_stops_on_revoke(tmp_path):
    from robot_learning_workbench.robot.effective_profile import (
        inverse_review, check_inverse_approval, set_inverse_approval, require_inverse_approval,
    )
    from real2sim_builder.files import write
    config,scene,resolved,evidence = review_fixture(tmp_path, approve=False)
    plan = NS(resolved_inputs=resolved)
    assert not inverse_review(config,scene)['valid']
    for key in ('inspection','measurements'):
        broken = copy.deepcopy(evidence)
        del broken[key]
        assert not inverse_review(config,scene,evidence=broken)['valid']
    for change in ('sign','out_of_range','residual'):
        broken = copy.deepcopy(evidence)
        q = broken['measurements'][0]['model_q']
        q[0] = {'sign':-q[0],'out_of_range':8.,'residual':q[0]+.2}[change]
        result = inverse_review(config,scene,evidence=broken)
        assert not result['valid']
        if change=='out_of_range':
            assert result['rows'][0]['blocked_axes'] and abs(result['rows'][0]['residual_rad'][0])>5
    with pytest.raises(ValueError,match='승인'):
        check_inverse_approval(config,scene)
    review = inverse_review(config,scene,evidence=evidence)
    set_inverse_approval(config,scene,review=review,reviewer='Synthetic bench')
    resolved['calibration_set']['inverse_approval'] = check_inverse_approval(config,scene)
    require_inverse_approval(plan)
    scene.scene['cameras']['side']['K'][0][0] += 1
    with pytest.raises(ValueError,match='설치'):
        check_inverse_approval(config,scene)
    scene.scene['cameras']['side']['K'][0][0] -= 1
    projection = scene.root/'camera_projection.json'
    scene.files.append(NS(path=projection.name))
    grid = dict(resolution=[640,480],raw_K=np.eye(3).tolist(),raw_distortion=[0.]*5,newCameraMatrix=np.eye(3).tolist())
    grids = dict(schema='real2sim.camera-projection/1',rectification=dict(side=grid))
    write(projection,grids,json_format=True)
    assert check_inverse_approval(config,scene) == resolved['calibration_set']['inverse_approval']
    for values in (grid['raw_distortion'],grid['raw_K'][0]):
        values[0] += .2
        write(projection,grids,json_format=True)
        with pytest.raises(ValueError,match='설치'):
            check_inverse_approval(config,scene)
        values[0] -= .2
    write(projection,grids,json_format=True)
    data = read(config)
    data['memo'] = 'unrelated comment'
    write(config,data,json_format=True)
    assert check_inverse_approval(config,scene) == resolved['calibration_set']['inverse_approval']
    data['inverse_approval']['evidence']['measurements'][0]['raw'][0] += 1
    write(config,data,json_format=True)
    with pytest.raises(ValueError,match='근거'):
        require_inverse_approval(plan)
    set_inverse_approval(config,scene)
    with pytest.raises(ValueError,match='취소'):
        require_inverse_approval(plan)


@pytest.mark.parametrize('profile', ['without-profile', 'disabled', 'forward-only', 'identity', 'with-b10', 'stale-synchronized-pair', 'cancel_prewrite'])
def test_policy_gripper_path_uses_only_the_official_gripper_output(tmp_path,monkeypatch,profile):
    stale = profile == 'stale-synchronized-pair'
    corrected = profile == 'with-b10'
    from types import SimpleNamespace as NS
    from robot_learning_workbench.robot import live,configuration
    from robot_learning_workbench import recipe
    from robot_learning_workbench.learning import policy
    from real2sim_builder.cameras import rectification_parameters, rectify_rgb
    import numpy as np
    f,sdk,trace,raw=follower(tmp_path);entry=f.profile['joints']['gripper']
    target=(raw+1-entry['anchor_raw'])*entry['rad_per_count']+entry['reference_angle_rad']
    raw_image = np.tile(np.arange(640, dtype=np.uint16) % 251, (480, 1)).astype(np.uint8)
    raw_image = np.repeat(raw_image[:, :, None], 3, axis=2)
    grid = rectification_parameters([[400, 0, 319.5], [0, 400, 239.5], [0, 0, 1]], [.25, 0, 0, 0, 0], (640, 480))
    rectified = rectify_rgb(raw_image, grid, cached=True)
    assert not np.array_equal(raw_image, rectified)
    camera_requests = []
    if stale:
        read = f.read
        def delayed_read():
            native, interval = read()
            interval['end']['monotonic_ns'] -= 205_000_000
            return native, interval
        monkeypatch.setattr(f, 'read', delayed_read)
    class Camera:
        def start(self):pass
        def nearest(self, target_ns=None):
            camera_requests.append(target_ns)
            stamp = time.monotonic_ns() if target_ns is None else target_ns
            if stale and target_ns is None:
                stamp -= 205_000_000
            return {'rgb': raw_image.copy(), 'read_end': {'monotonic_ns': stamp}}
        def close(self):pass
    monkeypatch.setattr(live,'open_inputs',lambda _: (f,{'side':Camera(),'wrist':Camera()}))
    monkeypatch.setattr(configuration,'bind_gripper_command',lambda *a: {})
    monkeypatch.setattr(live,'policy_camera_grids',lambda _: dict.fromkeys(('side', 'wrist'), grid))
    monkeypatch.setattr(policy,'policy_inputs',lambda *a:(NS(reset=lambda:None),None,None,{'step':4},{'joint_order':list(JOINTS)}))
    seen=[]
    used_pixels = []
    def observation(joints, pixels, **kwargs):
        seen.append(joints)
        used_pixels.append(pixels)
        return {}
    monkeypatch.setattr(policy,'observation_batch',observation)
    monkeypatch.setattr(policy,'infer',lambda *a,**kw:np.array([[100.,100.,100.,100.,100.,target]]))
    config, scene, resolved, _ = review_fixture(tmp_path, f.profile, offset=.05 if corrected else 0.,
                                                 approve=profile not in ('without-profile','disabled','forward-only'))
    if profile=='without-profile':
        resolved.pop('device_effective_calibration')
    p = NS(stage='real_evaluation',engine='mujoco',scene=scene,
           input_documents={'device_profile':{'command_calibration_id':'explicit'}},resolved_inputs=resolved,
           output_path=tmp_path/'policy',effective_settings={'execution':{'mode':'gripper_once',
               'max_gripper_delta_raw':1,'device_effective_enabled':profile!='disabled'}})
    from robot_learning_workbench.robot.calibration import fingerprint
    proposals, approvals = [], []
    handle, state = _ipc(tmp_path, p.stage)
    cancel = dict(command_id='cancel', kind='cancel', payload={})

    def events(event):
        worker._stage_event(handle.run_dir, state, event)
        if proposal := event['payload'].get('progress', {}).get('gripper_proposal'):
            proposals.append(proposal)
            approval = dict(command_id='one', kind='gripper_approve', payload=dict(
                proposal_sha256=fingerprint(proposal), target_raw=proposal['target_raw'],
                supervised=True, clear=True, stop_ready=True))
            approvals.append(approval)
            assert worker.send_command(handle, approval).status == 'queued'

    def commands():
        return _poll(handle, state, p.stage, p)

    if profile == 'cancel_prewrite':
        bus_read = sdk.bus.read
        def stop_after_feedback(register, *args, **kwargs):
            value = bus_read(register, *args, **kwargs)
            if register == 'Present_Position' and approvals:
                assert worker.send_command(handle, approvals[0]).status == 'accepted'
                assert worker.send_command(handle, cancel).status == 'queued'
            return value
        monkeypatch.setattr(sdk.bus, 'read', stop_after_feedback)

    if profile in ('without-profile', 'disabled', 'forward-only'):
        with pytest.raises(ValueError, match='승인'):
            live.run(p, events=events, commands=commands)
        assert not used_pixels and not proposals and not camera_requests
        assert not any(isinstance(x,tuple) and x[0]=='write_one' for x in trace)
        return
    if stale:
        import json
        with pytest.raises(TimeoutError, match='stale'):
            live.run(p, events=events, commands=commands)
        report = json.loads((p.output_path / 'gripper-report.json').read_text())
        assert report['status'] == 'FAILED' and not report['command_sent']
        assert not used_pixels and not proposals and all(request is not None for request in camera_requests[-2:])
        return
    result=live.run(p,events=events,commands=commands)
    assert len(used_pixels) == 1 and all(request is not None for request in camera_requests[-2:])
    for pixels in used_pixels[0].values():
        np.testing.assert_array_equal(pixels, rectified)
    if profile == 'cancel_prewrite':
        assert result.status == 'cancelled' and not result.attempt_summary['command_sent']
        assert worker.send_command(handle, cancel).status == 'completed'
        assert worker.send_command(handle, approvals[0]).status == 'rejected'
        assert not any(isinstance(entry, tuple) and entry[0]=='write_one' for entry in trace)
        assert not any(isinstance(entry, str) and entry.startswith('write_') for entry in trace)
        assert 'disable' not in trace and 'configure' not in trace and sdk.bus.goal['gripper'] == raw
        return
    assert worker.send_command(handle, approvals[0]).status == 'completed'
    assert result.status=='completed' and len([x for x in trace if isinstance(x,tuple)and x[0]=='write_one'])==1
    assert result.attempt_summary['joint_correction']['enabled'] is True
    delta = np.asarray(seen[0]) - result.attempt_summary['q_measured']
    np.testing.assert_allclose(delta, (.05 if corrected else 0.,0.,0.,0.,0.,0.), atol=1e-12)
    assert proposals[0]['requested_model_rad'] == target
    from robot_learning_workbench.data.curation import inspect_dataset
    review = inspect_dataset(p.output_path)
    assert result.completed_episodes == 1 and review['evaluation']['unscored'] == 1
    assert set(review['episodes'][0]['cameras']) == {'side', 'wrist'}


# Gripper r03 approval

def _ipc(tmp_path,stage):
    root=tmp_path/'ipc';root.mkdir();(root/'commands').mkdir();(root/'acks').mkdir()
    worker._status(root,'running','running',run_id='ipc',request_id='request',stage=stage,worker_identity=worker._worker_identity())
    return worker.RunHandle('ipc','request',root),{'seq':0,'context':{},'seen_commands':set(),'command_seq':0}

def _poll(handle,state,stage,plan):
    return worker._poll_commands(handle.run_dir, state, stage, plan=plan)

@pytest.mark.parametrize('case',['approve','wrong_proposal','cancel_first','cancel_last','timeout'])
def test_one_shot_memory_gripper_consumes_r03_approval_without_expanding_arm_authority(tmp_path,monkeypatch,case):
    from robot_learning_workbench.robot import live,configuration
    from robot_learning_workbench import recipe
    from robot_learning_workbench.robot.calibration import fingerprint
    device,sdk,trace,raw=follower(tmp_path);entry=device.profile['joints']['gripper']
    target=(raw+1-entry['anchor_raw'])*entry['rad_per_count']+entry['reference_angle_rad']
    model=tmp_path/'model.urdf';model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"><origin xyz="0 0 0"/><parent link="p"/><child link="c"/><axis xyz="0 0 1"/><limit lower="'+str(v['limits'][0])+'" upper="'+str(v['limits'][1])+'"/></joint>'for n,v in device.profile['joints'].items())+'</robot>')
    plan=NS(stage='teleoperation',scene=NS(files=[NS(path=model.name)], root=tmp_path, calibration={'records':{}}, scene={'robot':{'asset_path':model.name}}),
        input_documents={'device_profile':{'command_calibration_id':'explicit'}},output_path=tmp_path/'output',
        effective_settings={'execution':{'mode':'gripper_once','gripper_target_rad':target,'max_gripper_delta_raw':1}})
    monkeypatch.setattr(live,'open_inputs',lambda _:(device,{}))
    monkeypatch.setattr(configuration,'bind_gripper_command',lambda *a:{'scope':'explicit fake command binding'})
    handle,state=_ipc(tmp_path,'teleoperation');queued=False;polled=0
    if case=='timeout':
        ticks=iter(range(0,1000,31))
        monkeypatch.setattr(live.time,'monotonic',lambda:next(ticks))
    def events(event):
        nonlocal queued
        worker._stage_event(handle.run_dir,state,event)
        proposal=event.get('payload',{}).get('progress',{}).get('gripper_proposal')
        if proposal is not None and not queued and case!='timeout':
            queued=True
            approval={'command_id':'approve','kind':'gripper_approve','payload':{'proposal_sha256':'0'*64 if case=='wrong_proposal'else fingerprint(proposal),
                'target_raw':proposal['target_raw'],'supervised':True,'clear':True,'stop_ready':True}}
            cancel={'command_id':'cancel','kind':'cancel','payload':{}}
            commands=[cancel,approval]if case=='cancel_first'else[approval,cancel]if case=='cancel_last'else[approval]
            for command in commands:worker.send_command(handle,command)
    def commands():
        nonlocal polled
        polled+=1
        if polled==2 and case=='wrong_proposal':worker.send_command(handle,{'command_id':'cancel','kind':'cancel','payload':{}})
        assert polled<4,'Fake approval test did not terminate'
        return _poll(handle,state,'teleoperation',plan)
    result=live.run(plan,events=events,commands=commands)
    writes=[row for row in trace if isinstance(row,tuple)and row[0]=='write_one']
    assert len(writes)==int(case=='approve')
    assert result.status==('completed'if case=='approve'else'cancelled')
    if case=='timeout':
        assert result.attempt_summary['status']=='APPROVAL_TIMEOUT'and not queued and not polled
        return
    from robot_learning_workbench.ipc import command_rows
    approval = next(row['payload'] for row in command_rows(handle.run_dir) if row['payload']['command_id']=='approve')
    ack=worker.send_command(handle,approval)
    assert ack.status==('completed'if case=='approve'else'rejected')
    assert result.attempt_summary['arm_commands']==0

@pytest.mark.parametrize('mode,enabled,capability',[('observe_only',False,True),('fake_all',False,True),('gripper_once',True,True),('gripper_once',False,False)])
def test_other_prepared_modes_and_missing_command_capability_keep_approval_blocked(tmp_path,mode,enabled,capability):
    handle,state=_ipc(tmp_path,'real_evaluation')
    plan=NS(stage='real_evaluation',scene=NS(),input_documents={'device_profile':{'command_calibration_id':'explicit'}if capability else{}},
        effective_settings={'execution':{'mode':mode,'enable_motion':enabled,'max_gripper_delta_raw':1}})
    command={'command_id':'approve','kind':'gripper_approve','payload':{'proposal_sha256':'0'*64,'target_raw':1,'supervised':True,'clear':True,'stop_ready':True}}
    worker.send_command(handle,command)
    assert not _poll(handle,state,'real_evaluation',plan)
    assert worker.send_command(handle,command).status=='rejected'


@pytest.mark.parametrize('declared,prepared,allowed',[(None,'pinned',True),('other','pinned',False),(None,42,False)])
def test_gripper_ipc_requires_a_consistent_command_binding(tmp_path,declared,prepared,allowed):
    handle,state=_ipc(tmp_path,'real_evaluation')
    plan=NS(stage='real_evaluation',scene=NS(),input_documents={'device_profile':{'command_calibration_id':declared}},
            resolved_inputs={'device_command_calibration':{'value':prepared}},
            effective_settings={'execution':{'mode':'gripper_once','enable_motion':False,'max_gripper_delta_raw':1}})
    command={'command_id':'approve','kind':'gripper_approve','payload':dict(proposal_sha256='0'*64,target_raw=1,
              supervised=True,clear=True,stop_ready=True)}
    worker.send_command(handle,command)
    assert bool(_poll(handle,state,'real_evaluation',plan)) is allowed


# Live robot stage

@pytest.mark.parametrize('stage', ['capture', 'teleoperation'])
def test_observe_runner_uses_measured_state_and_never_activates_or_sends(tmp_path,monkeypatch,stage):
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
    monkeypatch.setattr(live,'open_inputs',lambda p:(device,{'side':Camera(),'wrist':Camera()}))
    p=NS(stage=stage,effective_settings={'execution':{'mode':'observe_only','max_frames':3}},input_documents={},resolved_inputs={},scene=None,output_path=tmp_path/'out')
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


@pytest.mark.parametrize('case', ['late_wrist', 'positive_skew', 'stalled_wrist', 'cancel', 'execute_recover', 'execute_stalled'])
def test_live_observation_resamples_only_fresh_complete_pairs(monkeypatch, case):
    session = live._LiveSession.__new__(live._LiveSession)
    session.execute = case.startswith('execute')
    session.actuation = NS(active=False)
    session.recording = NS(saved=0)
    session.episode_count = 1
    session.report = {'arm_commands': 0}
    session.camera_streak = session.expiry_streak = 0
    session.mode = 'execute' if session.execute else 'observe_only'
    session.policy = object()
    session.resume_after_ns = session.limit = session.started = None
    session.stability = live.Stability()
    clock = [1.]
    measured = []
    camera_queries = {'side': [], 'wrist': []}

    def sleep(seconds):
        clock[0] += seconds

    def read():
        t = round(clock[0] * 1e9)
        measured.append(t)
        return dict.fromkeys(JOINTS, 0.), {'end': {'monotonic_ns': t}}

    def nearest(name, t):
        calls = camera_queries[name]
        calls.append(t)
        lag = 120_000_000 if name == 'wrist' and (case not in ('late_wrist', 'positive_skew', 'execute_recover') or len(calls) == 1) else 0
        if case == 'positive_skew' and lag:
            clock[0] += .12
            lag = -lag  # Later than the joint reading, but not in the future.
        return dict(rgb=np.zeros((480, 640, 3), np.uint8), sequence=len(calls),
                    read_start={'monotonic_ns': t-lag-1}, read_end={'monotonic_ns': t-lag})

    monkeypatch.setattr(live, 'time', NS(monotonic=lambda:clock[0], monotonic_ns=lambda:round(clock[0]*1e9), sleep=sleep))
    session.device = NS(read=read, precision_mapper=None, last_raw={}, motor_specs={})
    session.cameras = {n: NS(nearest=lambda t, name=n: nearest(name, t)) for n in camera_queries}
    session.poll_stop = lambda: case == 'cancel'
    if case in ('late_wrist', 'positive_skew', 'execute_recover'):
        row, _ = session._observe(0)
        assert len(measured) == 2 and measured[1] > measured[0]
        assert row['timestamp_ns'] == measured[1]
        assert all(v['eligible'] and v['sequence'] == 2 for v in row['camera_timing'].values())
        assert len(session.stability.history) == 1
    else:
        if case == 'cancel':
            with pytest.raises(live._PolicyCancelled):
                session._observe(0)
        else:
            with pytest.raises(TimeoutError, match=r'wrist: skewed.*-120.0 ms.*100 ms'):
                session._observe(0)
        if case in ('stalled_wrist', 'execute_stalled'):
            assert len(measured) > 1 and clock[0] == pytest.approx(1.2)
        else:
            assert len(measured) == 1
        assert not session.stability.history
    assert camera_queries['side'] == camera_queries['wrist'] == measured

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
    from robot_learning_workbench.learning import policy
    device,_,trace=make(tmp_path);device.read_only=True;calls=[]
    from robot_learning_workbench import recipe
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
    scene=policy_scene()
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

def test_observe_only_rejects_zero_episodes_before_loading_policy(tmp_path,monkeypatch):
    from robot_learning_workbench import recipe
    monkeypatch.setattr(live,'policy_bundle',lambda _:pytest.fail('unsupported episodes reached policy preparation'))
    plan=NS(stage='real_evaluation',effective_settings={'execution':{'mode':'observe_only','episodes':0}})
    with pytest.raises(ValueError,match='episodes'):live.run(plan,events=lambda _:None,commands=lambda:())

def test_real_observation_reports_actual_count_on_timeout(tmp_path,monkeypatch):
    from robot_learning_workbench import recipe
    from robot_learning_workbench.learning import policy
    device,_,trace=make(tmp_path);device.read_only=True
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

def test_approval_window_starts_after_slow_preparation_and_rotates_on_reconnect(monkeypatch, policy_approval):
    from robot_learning_workbench import recipe

    clock = NS(now=0.)
    clock.monotonic = lambda: clock.now
    clock.monotonic_ns = lambda: int(clock.now * 1e9)
    clock.sleep = lambda _: setattr(clock, 'now', clock.now + 1)
    monkeypatch.setattr(live, 'time', clock)
    targets, starts, pending = [], [], []

    class Session:
        def __init__(self, *args):
            self.report = {}
            self.phase = 'device'

        def connect(self):
            clock.now += 60

        def check_deadline(self):
            assert not self.report

        def rollout(self, frames):
            starts.append(self.report['operator_approval']['target'])

        def close(self):
            return True

    monkeypatch.setattr(live, '_LiveSession', Session)

    def events(event):
        if event['kind'] == 'status':
            assert clock.now == (len(targets) + 1) * 60
            targets.append(event['payload']['progress']['policy_approval_target'])
            pending.append(dict(kind='policy_approve', command_id='confirm', episode_id=targets[0],
                                payload=dict(workspace_clear=True, emergency_stop_ready=True)))

    plan = NS(stage='real_evaluation',resolved_inputs=policy_approval,effective_settings=dict(execution=dict(mode='execute', enable_motion=True)))
    commands = lambda: [pending.pop()] if pending else []
    live.run(plan, events=events, commands=commands)
    with pytest.raises(live.DataError, match='operator approval'):
        live.run(plan, events=events, commands=commands)
    assert len(set(targets)) == 2 and starts == targets[:1]


@pytest.mark.parametrize('changed', [True, False])
def test_later_execute_round_rechecks_inputs_before_fresh_consent(tmp_path, changed):
    from robot_learning_workbench.robot.effective_profile import set_inverse_approval
    config, scene, resolved, _ = review_fixture(tmp_path)
    session = live._LiveSession.__new__(live._LiveSession)
    session.plan = NS(resolved_inputs=resolved,effective_settings={})
    session.recording = NS(saved=1, attempt=2)
    session.episode_count = 2
    session.execute, session.stopped = True, False
    session.report = {}
    session.actuation = NS(active=False)
    session._initial_feedback = lambda: session.report.update(initial_feedback={'checked': True})
    session.started = None
    events, pending = [], []

    def on_event(event):
        events.append(event)
        phase = event['payload'].get('progress', {}).get('real_eval_state')
        if phase == 'waiting':
            if changed:
                set_inverse_approval(config,scene)
            pending.append(dict(kind='resume', command_id='resume', episode_id=session.attempt_id))
        if phase in ('waiting', 'approval'):
            target = event['payload']['episode_id']
            if phase == 'approval':
                assert target != session.attempt_id and event['payload']['progress']['target'] == target
            pending.append(dict(kind='policy_approve', command_id=phase, episode_id=target,
                                payload=dict(workspace_clear=True, emergency_stop_ready=True)))

    session.events = on_event
    session.commands = lambda: [pending.pop(0)] if pending else []
    if changed:
        with pytest.raises(ValueError,match='취소'):
            session._await_next_round()
        assert session.round_state == 'waiting' and 'operator_approval' not in session.report
    else:
        assert session._await_next_round()
        assert session.report['initial_feedback']['checked']
        assert session.report['operator_approval']['command_id'] == 'approval'
        assert any(e['payload'].get('command_id') == 'waiting' and e['payload']['status'] == 'rejected'
                   for e in events)


@pytest.mark.parametrize('outcome', ['base_observe', 'base_execute', 'execute', 'nonfinite', 'cancel', 'timeout', 'active_cancel', 'stale',
                                    'no_approval', 'rejected_approval', 'old_approval', 'early_approval', 'cancel_ready', 'cancel_warmup', 'missing_p2', 'unsafe_feedback',
                                    'cancel_after_send', 'activation_ack_lost', 'hold_readback_lost',
                                    'cadence', 'expired_after_send', 'feedback_after_pacing',
                                    'queued_frame_after_pacing', 'hung_inference', 'failure_unknown_stop', 'rounds',
                                    'cancel_between_rounds', 'cold_warm', 'warm_timeout', 'camera_recover',
                                    'camera_limit', 'feedback_recover', 'feedback_limit',
                                    'camera_future', 'camera_invalid', 'camera_error', 'preprocess_timeout',
                                    'base_late', 'base_warm', 'base_unstable', 'activation_gap', 'pre_torque_gap',
                                    'base_before_hold', 'base_after_hold', 'base_cancel_hold', 'base_ui_loss_hold',
                                    'base_observe_cancel', 'base_observe_duration', 'base_slow_valid', 'hold_only',
                                    'elbow_before_approval', 'elbow_before_torque', 'elbow_after_hold'])
def test_policy_execute_limits_raw_goals_and_stops_before_late_actions(tmp_path, monkeypatch, outcome, policy_approval):
    from threading import Event, current_thread
    import time
    from robot_learning_workbench import ipc, recipe
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.robot import calibration, configuration, effective_profile

    device, sdk, trace = make(tmp_path)
    device.read_only = True  # Same public read-only boundary as the production SDK.
    bus = sdk.bus
    packets = []
    goal_times = []
    inference_workers = []
    warmup_workers = []
    warmup_batches = []
    wrist_samples = 0
    pacing = outcome in ('feedback_after_pacing', 'queued_frame_after_pacing')
    activation_gap = outcome in ('activation_gap', 'pre_torque_gap')
    hold_boundary = outcome in ('base_before_hold', 'base_after_hold', 'base_cancel_hold', 'base_ui_loss_hold')
    if pacing or activation_gap or hold_boundary:
        # Delay only the first delivery. Cached subsequent actions are immediate.
        now = [10.]
        def sleep(seconds):
            now[0] += seconds
            time.sleep(.001)  # Let the actual inference thread publish its result.
        clock = NS(monotonic=lambda: now[0], monotonic_ns=lambda: round(now[0] * 1e9), sleep=sleep)
        monkeypatch.setattr(live, 'time', clock)
        from robot_learning_workbench.robot import supervised
        monkeypatch.setattr(supervised, 'time', clock)
        read_feedback = device.read
        def stamped_read():
            sample, interval = read_feedback()
            interval['end']['monotonic_ns'] = clock.monotonic_ns()
            if activation_gap and wrist_samples in (3, 5):
                interval['end']['monotonic_ns'] -= 110_000_000
            return sample, interval
        monkeypatch.setattr(device, 'read', stamped_read)
        from robot_learning_workbench.learning import benchmark
        monkeypatch.setattr(benchmark, 'time', NS(perf_counter_ns=clock.monotonic_ns))

    clock_offset_ns = 0
    read, write = bus.sync_read, bus.sync_write
    def read_register(name, **opts):
        if name == 'Present_Position' and len(packets) == {'elbow_after_hold': 1, 'elbow_before_torque': 1}.get(outcome):
            bus.present['elbow_flex'] = 3058
        if outcome == 'base_before_hold' and name == 'Operating_Mode' and inverted:
            now[0] += .30
        if outcome == 'base_after_hold' and name == 'Goal_Position' and len(packets) == 1:
            now[0] += .30  # Verified write, before Torque_Enable.
        if name == 'Goal_Position' and outcome == 'pre_torque_gap' and len(packets) == 1:
            now[0] += .11
        if name == 'Torque_Enable':
            return dict.fromkeys(JOINTS, bus.torque)
        if name == 'Goal_Position' and outcome in ('hold_readback_lost', 'failure_unknown_stop') and len(packets) == 2:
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
            if bus.torque == 1 and outcome == 'activation_gap':
                now[0] += .11  # Final guard expires after torque and hold were confirmed.
            if bus.torque == 1 and outcome == 'activation_ack_lost':
                bus.present['shoulder_pan'] += 5
                raise TimeoutError('Torque enable acknowledgement lost')
    bus.sync_write = write_register
    bus.torque = int(outcome in ('hold_readback_lost', 'failure_unknown_stop', 'elbow_after_hold'))
    if outcome.startswith('elbow_'):
        elbow_max = bus.calibration['elbow_flex'].range_max
        bus.present['elbow_flex'] = elbow_max+5 if outcome == 'elbow_before_approval' else elbow_max-1
    initial_raw = dict(bus.present)
    measured = device.precision_mapper.raw_to_observation(initial_raw)
    limit = np.array(list(measured.values())) + .01
    if outcome.startswith('elbow_'):
        limit[2] = calibration.joint_angle(device.profile['joints']['elbow_flex'], elbow_max)
    inverted = []
    release = Event()
    inference_started = Event()
    inference_done = Event()
    policy_resets = []
    stop_acks = []
    class Camera:
        metadata = {}
        def __init__(self, view=None):
            self.view = view
        def start(self): pass
        def close(self): pass
        def nearest(self, *args):
            nonlocal wrist_samples
            now = live.time.monotonic_ns() if activation_gap or pacing or hold_boundary else time.monotonic_ns()
            if self.view == 'wrist' and args:
                wrist_samples += 1
                if (activation_gap and wrist_samples in (2, 4, 6)
                        or outcome == 'camera_recover' and 2 <= wrist_samples <= 3
                        or outcome == 'camera_limit' and 2 <= wrist_samples <= 6):
                    now -= 120_000_000
                if wrist_samples == 2 and outcome in ('camera_future', 'camera_invalid', 'camera_error'):
                    if outcome == 'camera_error':
                        raise live.DeviceError('camera_read', 'USB read failed', effect='not_applied')
                    return {'read_end': {'monotonic_ns': now + 1_000_000_000 if outcome == 'camera_future' else 1.25}}
            if self.view == 'side' and args and wrist_samples == 1 and outcome == 'camera_future':
                now -= 120_000_000  # A transient pair defect cannot hide a fatal timestamp in the other view.
            return {'rgb': np.zeros((480,640,3),np.uint8), 'sequence': 1,
                    'read_start': {'monotonic_ns': now-1}, 'read_end': {'monotonic_ns': now}}

    if outcome == 'expired_after_send':
        monkeypatch.setattr(live, 'time', NS(monotonic=time.monotonic, sleep=time.sleep,
                                           monotonic_ns=lambda: time.monotonic_ns() + clock_offset_ns))
    monkeypatch.setattr(live, 'open_inputs', lambda _: (device, {name: Camera(name) for name in ('side', 'wrist')}))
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
        return np.clip(action - .25, lower, limit)  # Bounded RealPolicyCalibrationAdapter inverse.
    monkeypatch.setattr(effective_profile, 'pipeline_policy_adapter',
                        lambda *_: (None if outcome == 'missing_p2' else NS(real_to_sim=lambda q: np.asarray(q)+.25, preview=lambda q:dict(limited_q=inverse(q).tolist(),blocked_axes=[])),
                                    {'enabled': True, 'profile_name': 'P2', 'source': 'scene'}))
    def infer(*_a, **_kw):
        if _kw.get('timing') is None:
            warmup_workers.append(current_thread())
            warmup_batches.append(_a[3])
            assert not packets and device.torque_commands == 0
            if outcome == 'cold_warm':
                time.sleep(.832 if len(warmup_workers) == 1 else .020)
            if (outcome == 'warm_timeout' and len(warmup_workers) >= 2
                    or outcome == 'base_warm' and len(warmup_workers) == 2):
                time.sleep(.075)
            return np.full((1, 6), -100.)
        inference_workers.append(current_thread())
        if outcome in ('base_observe_cancel', 'base_observe_duration'):
            inference_started.set()
            assert release.wait(timeout=1.), 'Controller blocked on observation inference before device close'
            inference_done.set()
        if outcome == 'base_slow_valid' and len(inference_workers) == 1:
            time.sleep(.112)
        if outcome == 'base_late' and len(inference_workers) == 1:
            time.sleep(.075)
            return np.full((1, 6), -99.)
        if outcome == 'hung_inference':
            inference_started.set()
            release.wait(timeout=3.)  # Finite safety valve on the unfixed baseline.
            inference_done.set()
        if outcome == 'failure_unknown_stop' and len(packets) == 1:
            raise ValueError('second policy input invalid')
        if outcome == 'cadence':
            time.sleep(.015)
        if outcome in ('cancel', 'timeout') or outcome == 'active_cancel' and len(packets) == 2:
            inference_started.set()
            release.wait(timeout=2.)
            time.sleep(.025)
            inference_done.set()
        return np.full((1,6), np.nan if outcome=='nonfinite' else 10.)
    monkeypatch.setattr(policy, 'infer', infer)
    if outcome in ('cancel', 'timeout', 'active_cancel', 'base_observe_cancel', 'base_observe_duration'):
        close_device = device.close

        def end_inference_after_robot_cleanup():
            close_device()
            release.set()

        monkeypatch.setattr(device, 'close', end_inference_after_robot_cleanup)
    monkeypatch.setattr(live, '_POLICY_APPROVAL_TIMEOUT_S', .02, raising=False)
    queued = []
    def operator_events(event):
        target = event['payload'].get('progress', {}).get('policy_approval_target')
        if target:
            assert outcome != 'elbow_before_approval'
            assert len(warmup_workers) >= 2 and 'connect' in trace and not packets
            if outcome == 'cancel_ready':
                queued.append(dict(kind='cancel', command_id='cancel_ready'))
            elif outcome not in ('no_approval', 'early_approval'):
                queued.append(dict(kind='policy_approve', command_id='approve',
                                   episode_id='prior-connection' if outcome == 'old_approval' else target,
                                   payload=dict(workspace_clear=outcome != 'rejected_approval', emergency_stop_ready=True)))
        elif outcome in ('rounds', 'cancel_between_rounds'):
            round_events(event)
        elif event['kind'] == 'command_ack':
            stop_acks.append(event)

    def round_events(event):
        from robot_learning_workbench.data.native import load_catalog
        from robot_learning_workbench.data.real_evaluation import save_manual_label
        payload = event['payload']
        if event['kind'] == 'command_ack':
            stop_acks.append(event)
            if payload['command_id'] == 'save' and payload['status'] == 'completed':
                assert [ep.episode_id for ep in load_catalog(plan.output_path).episodes] == ['real-evaluation-1']
        if event['kind'] != 'status':
            return
        progress = payload['progress']
        phase = progress['real_eval_state']
        target = progress['target']
        if phase == 'recording' and payload.get('tick') == 1 and progress['attempt'] <= 2:
            kind = 'discard' if progress['attempt'] == 1 else 'save'
            queued.append(dict(kind=kind, command_id=kind, episode_id=target))
        elif phase == 'waiting':
            with pytest.raises(ValueError, match='Finish'):
                save_manual_label(plan.output_path, 'real-evaluation-1', outcome='success', expected_version=0)
            if outcome == 'cancel_between_rounds' and progress['round'] == 2:
                queued.append(dict(kind='cancel', command_id='finish'))
            else:
                queued.append(dict(kind='resume', command_id='resume-' + target, episode_id=target))
        elif phase == 'approval':
            queued.append(dict(kind='policy_approve', command_id='approve-' + target, episode_id=target,
                               payload=dict(workspace_clear=True, emergency_stop_ready=True)))

    def commands():
        if outcome == 'early_approval' and not stop_acks:
            return [dict(kind='policy_approve', command_id='early',
                         payload=dict(workspace_clear=True, emergency_stop_ready=True))]
        if outcome == 'cancel_warmup' and warmup_workers and not stop_acks:
            return [dict(kind='cancel', command_id='stop-warmup')]
        if len(packets) == 1 and outcome == 'base_ui_loss_hold':
            return ipc._poll_commands(tmp_path, {'supervised_ui': True}, plan.stage, plan=plan)
        if len(packets) == 1 and outcome == 'base_cancel_hold':
            return [{'kind': 'cancel', 'command_id': 'stop'}]
        if queued:
            return [queued.pop(0)]
        if (outcome in ('cancel', 'active_cancel', 'hung_inference') and inference_started.is_set()
                or outcome in ('cancel_after_send', 'hold_readback_lost') and len(packets) == 1 and bus.torque):
            return [{'kind': 'cancel', 'command_id': 'stop'}]
        return []
    plan = NS(stage='real_evaluation', scene=policy_scene(), output_path=tmp_path/'out',
              effective_settings={'execution': {'mode': 'execute', 'enable_motion': True,
                                  'max_frames': {'active_cancel': 3, 'execute': 2, 'expired_after_send': 2, 'cadence': 8, 'elbow_after_hold': 2,
                                                 'feedback_after_pacing': 2, 'queued_frame_after_pacing': 2,
                                                 'failure_unknown_stop': 2, 'cold_warm': 2, 'camera_recover': 4,
                                                 'camera_limit': 7, 'feedback_recover': 4, 'feedback_limit': 5,
                                                 'camera_future': 2, 'camera_invalid': 2, 'camera_error': 2}.get(outcome, 1),
                                  'max_joint_delta_rad': .05, 'max_joint_speed_rad_s': .5,
                                  'inference_timeout_s': .1 if outcome == 'cadence' else .05}},
              resolved_inputs={**policy_approval,'device_command_calibration': {'value': 'cmd'},
                               'device_observation_calibration': {'value': 'obs'}}, input_documents={})
    if activation_gap:
        plan.effective_settings['execution']['max_frames'] = 6
        with pytest.raises(TimeoutError):
            live.run(plan, events=operator_events, commands=commands)
        report = json.loads((plan.output_path/'hardware-report.json').read_text())
        assert report['failure_diagnostic']['stage'] in ('L03', 'L08')
        assert report['policy_actions'] == 0 and bus.torque == 0
        assert report['command_sent'] and report['holds'] == report['arm_commands'] == 1
        assert report['observations'][0]['command_kind'] == 'initial_hold'
        if outcome == 'activation_gap':
            assert report['skipped_ticks']['by_reason']['command_feedback_expired'] >= 2
            assert report['skipped_ticks']['by_reason']['skew'] >= 1
            assert report['failure_diagnostic']['control_gap_ms'] >= 200
            assert report['failure_diagnostic']['remaining_control_ms'] == 0
            assert report['motion_stop']['state'] == 'held'
            assert packets == [initial_raw, initial_raw]  # Only activation hold and verified stop.
        else:
            assert report['torque_commands'] == 0 and packets == [initial_raw]
            assert report['motion_stop']['state'] == 'unpowered'
        return
    if outcome == 'hold_only':
        from robot_learning_workbench.data.curation import real_eval_export_candidates
        from robot_learning_workbench.data.native import load_catalog, read_array
        plan.effective_settings['execution'].pop('max_frames')
        result = live.run(plan, events=operator_events, commands=commands)
        report = json.loads((plan.output_path/'hardware-report.json').read_text())
        assert report['frames'] == report['holds'] == 1 and report['policy_actions'] == 0
        assert report['execution_outcome'] == 'no_policy_action'
        assert result.completed_episodes == 1
        ep, = load_catalog(plan.output_path).episodes
        assert read_array(ep, 'obs/events/command_kind').tolist() == [1]
        assert read_array(ep, 'obs/events/command_sent').tolist() == [True]
        assert real_eval_export_candidates(plan.output_path)['episodes'][0]['frame_range'] is None
        return
    if outcome.startswith('base_'):
        opts = plan.effective_settings['execution']
        opts.pop('max_frames')
        execute = not outcome.startswith('base_observe')
        if outcome == 'base_slow_valid':
            opts['inference_timeout_s'] = .18
        if outcome == 'base_unstable':
            from robot_learning_workbench.robot.supervised import ActivationUnstable, PolicyActuation
            send = PolicyActuation._send

            def unsteady(self, *args, **kwargs):
                if len(inference_workers) == 1:
                    assert not packets
                    raise ActivationUnstable('shoulder_pan 4')
                return send(self, *args, **kwargs)
            monkeypatch.setattr(PolicyActuation, '_send', unsteady)
        opts.update(strategy='base', duration_s=.29, mode='execute' if execute else 'observe_only',
                    enable_motion=execute)
        monkeypatch.setattr('robot_learning_workbench.data.real_evaluation.RealEvaluationRecording',
                            lambda *_: pytest.fail('Base opened Native recording'))
        if hold_boundary:
            if outcome == 'base_ui_loss_hold':
                with pytest.raises(ipc.RunError, match='UI 연결 유실'):
                    live.run(plan, events=operator_events, commands=commands)
            else:
                result = live.run(plan, events=operator_events, commands=commands)
                assert result.status == ('cancelled' if outcome == 'base_cancel_hold' else 'completed')
            report = json.loads((plan.output_path/'hardware-report.json').read_text())
            sent = outcome != 'base_before_hold'
            assert packets == ([initial_raw] if sent else [])
            assert report['policy_actions'] == report['torque_commands'] == bus.torque == 0
            assert report['holds'] == report['arm_commands'] == int(sent)
            assert report['command_sent'] is sent and ('disconnect', False) in trace
            if sent:
                assert report['motion_stop']['state'] == 'unpowered'
            if outcome == 'base_ui_loss_hold':
                assert report['status'] == 'FAILED' and report['command_effect'] == 'unknown'
            else:
                assert report['stop_verified'] and result.attempt_summary['command_sent'] is sent
            return
        def observe_commands():
            if outcome == 'base_observe_cancel' and inference_started.is_set():
                return [dict(kind='cancel', command_id='stop')]
            return []
        result = live.run(plan, events=operator_events, commands=commands if execute else observe_commands)
        assert result.completed_episodes == 0
        assert result.status == ('cancelled' if outcome == 'base_observe_cancel' else 'completed')
        report = json.loads((plan.output_path/'hardware-report.json').read_text())
        assert set(p.name for p in plan.output_path.iterdir()) == {'hardware-report.json','inference_benchmark.json'}
        assert 'observations' not in report
        if outcome in ('base_observe_cancel', 'base_observe_duration'):
            assert inference_done.is_set() and not packets and not warmup_workers
            assert report['frames'] == 1 and not report['command_sent']
            assert report['slow_inferences'] == report['inference_discards'] == 0
            assert report['drive_checks_not_run'] and report['physical_verified'] is False
            assert ('disconnect', False) in trace and policy_resets == [False, True]
            if outcome == 'base_observe_cancel':
                assert any(e['kind'] == 'command_ack' and e['payload']['command_id'] == 'stop' for e in stop_acks)
            return
        assert report['frames'] >= 2
        if execute:
            if outcome == 'base_late':
                assert report['skipped_ticks']['total'] == 1
                assert report['inference_discards'] == 1
                assert report['inference_benchmark']['inference_discards'] == 1
                assert not any(-99 in action for action in inverted)
            if outcome == 'base_slow_valid':
                assert report['slow_inferences'] == 1 and report['inference_discards'] == 0
                assert report['inference_benchmark']['inference_deadline_ms'] == 180
            if outcome == 'base_unstable':
                assert report['activation_retry'] == 'shoulder_pan 4'
            if outcome == 'base_warm':
                assert len(warmup_workers) == 3
            assert report['holds'] == 1 and report['policy_actions'] > 0 and report['stop_verified']
        else:
            assert not packets and not report['arm_commands'] and device.torque_commands == 0
            assert report['inference_benchmark']['latency_ms']['policy_input_to_action']['samples'] > 0
            assert 'activation' in report['drive_checks_not_run']
        return
    if outcome == 'cold_warm':
        plan.effective_settings['execution'].update(timeout_s=.35, task_instruction='Pick the red block',
                                                    inference_timeout_s=.12)
        def test_batch(q, pixels, *, joint_order, task):
            assert set(pixels) == {'side', 'wrist'} and all(p.shape == (480, 640, 3) for p in pixels.values())
            assert len(q) == 6 and joint_order == JOINTS and task == 'Pick the red block'
            return (q, task)
        monkeypatch.setattr(policy, 'observation_batch', test_batch)
    if outcome == 'preprocess_timeout':
        def slow_live_batch(*_args, **_kwargs):
            if current_thread().name != 'real-policy-inference':
                time.sleep(.065)
            return {}
        monkeypatch.setattr(policy, 'observation_batch', slow_live_batch)
    if outcome in ('feedback_recover', 'feedback_limit'):
        ordinary_read = device.read
        feedback_reads = 0
        def late_feedback():
            nonlocal feedback_reads
            feedback_reads += 1
            values, interval = ordinary_read()
            # Skip the read-only pre-approval sample, then delay the same command samples.
            bad_reads = (5, 7) if outcome == 'feedback_recover' else (5, 7, 9)
            if feedback_reads in bad_reads:
                interval['end']['monotonic_ns'] -= 105_000_000
            return values, interval
        monkeypatch.setattr(device, 'read', late_feedback)
    if outcome in ('rounds', 'cancel_between_rounds'):
        raw_images = {}
        for i, view in enumerate(('side', 'wrist')):
            image = np.zeros((480, 640, 3), np.uint8)
            image[:, :320] = [17 + i, 203 - i, 151]
            image[100:300, 380:550] = [211, 79 + i, 67]
            raw_images[view] = image

        class PatternCamera(Camera):
            def __init__(self, view):
                self.view = view

            def nearest(self, *args):
                return {**super().nearest(*args), 'rgb': raw_images[self.view]}

        monkeypatch.setattr(live, 'open_inputs', lambda _: (device, {v: PatternCamera(v) for v in raw_images}))
        monkeypatch.setattr('real2sim_builder.cameras.rectify_rgb',
                            lambda image, grid, **kw: np.ascontiguousarray(image[:, ::-1]))
        from robot_learning_workbench.data.recording import policy_joint_contract
        contract = dict(schema_version=1, scene_identity={'manifest_sha256': 'a'*64},
                        robot_model_sha256='b'*64, calibration_sha256='c'*64,
                        policy_tensor_dtype='float32', control_hz=30, pose_frame='robot_base',
                        cameras={n: dict(color='rgb', shape=[480, 640, 3], fps=30) for n in ('side', 'wrist')},
                        **policy_joint_contract())
        bundle = live.policy_bundle(plan)
        monkeypatch.setattr(live, 'policy_bundle', lambda _: (*bundle[:-1], contract))
        plan.effective_settings['execution'].update(episodes=2, max_frames=3,
                                                    task_instruction='Pick the red block')
    try:
        if outcome.startswith('elbow_'):
            with pytest.raises(ValueError, match=r'elbow_flex.*3058.*3053'):
                live.run(plan, events=operator_events, commands=commands)
            report = json.loads((plan.output_path/'hardware-report.json').read_text())
            assert report['status'] == 'FAILED' and not report.get('stop_verified')
            assert report['torque_commands'] == 0 and report['policy_actions'] == 0
            fault = report['feedback_failure']['joints']['elbow_flex']
            assert fault['raw'] == 3058 and fault['range_max'] == 3053 and fault['margin_raw'] == -5
            assert fault['real_model_rad'] > fault['bounds_rad'][1] and fault['margin_rad'] < 0
            if outcome == 'elbow_before_approval':
                assert not packets and not inference_workers and 'operator_approval' not in report
                assert not report['command_sent'] and not report['arm_commands']
            elif outcome == 'elbow_before_torque':
                assert packets == [initial_raw] and bus.torque == 0
                assert report['activation_hold_readback_rad'][2] == measured['elbow_flex']
                assert report['motion_stop']['state'] == 'unpowered'
            else:
                assert packets == [initial_raw]
                assert report['initial_feedback']['joints']['elbow_flex']['margin_raw'] == 1
                assert 'elbow_flex' in report['initial_feedback']['near_limit']
                assert report['motion_stop']['state'] == report['command_effect'] == 'unknown'
                assert report['arm_commands'] == 1 and bus.torque == 1
                assert report['stop_diagnostic']['error'] and '3058' in str(report['motion_stop']['errors'])
            return
        if outcome == 'stale':
            original = Camera.nearest
            def stale(camera, *args):
                packet = original(camera, *args)
                packet['read_end']['monotonic_ns'] -= 300_000_000
                return packet
            monkeypatch.setattr(Camera, 'nearest', stale)
        if outcome in ('cancel_ready', 'cancel_warmup'):
            result = live.run(plan, events=operator_events, commands=commands)
            assert result.status == 'cancelled'
            assert not packets and bus.torque == 0 and ('disconnect', False) in trace
            assert any(e['payload']['status'] == 'completed' for e in stop_acks)
            return
        if outcome in ('no_approval', 'rejected_approval', 'old_approval', 'early_approval'):
            with pytest.raises(Exception, match='operator approval'):
                live.run(plan, events=operator_events, commands=commands)
            assert 'connect' in trace and ('disconnect', False) in trace
            assert packets == [] and bus.torque == 0 and not plan.output_path.exists()
            if outcome != 'no_approval':
                assert stop_acks[-1]['payload']['status'] == 'rejected'
            return
        if outcome in ('camera_limit', 'feedback_limit', 'warm_timeout', 'camera_future', 'camera_invalid', 'camera_error', 'preprocess_timeout'):
            with pytest.raises(live.DeviceError if outcome == 'camera_error' else TimeoutError):
                live.run(plan, events=operator_events, commands=commands)
        elif outcome in ('nonfinite', 'timeout', 'stale', 'missing_p2', 'unsafe_feedback', 'activation_ack_lost'):
            expected = TimeoutError if outcome in ('timeout', 'stale', 'activation_ack_lost') else ValueError
            with pytest.raises(expected):
                live.run(plan, events=operator_events, commands=commands)
        elif outcome == 'failure_unknown_stop':
            with pytest.raises((ValueError, live.DeviceError)):
                live.run(plan, events=operator_events, commands=commands)
        elif outcome == 'hold_readback_lost':
            with pytest.raises(live.DeviceError, match='Stop hold readback lost'):
                live.run(plan, events=operator_events, commands=commands)
        else:
            result = live.run(plan, events=operator_events, commands=commands)
            assert result.status == ('cancelled' if outcome in ('cancel', 'active_cancel', 'cancel_after_send', 'hung_inference', 'cancel_between_rounds')
                                     else 'completed')
            if outcome == 'hung_inference':
                assert ('disconnect', False) in trace
                assert not inference_done.is_set(), 'Shutdown waited for the hung policy'
                assert policy_resets == [False] * 4 and inference_workers[0].daemon
    finally:
        release.set()
        if outcome == 'hung_inference' and inference_workers:
            inference_workers[0].join(timeout=1.)
    report = json.loads((plan.output_path/'hardware-report.json').read_text())
    if outcome in ('timeout', 'preprocess_timeout'):
        diagnostic = report['failure_diagnostic']
        assert report['inference_discards'] >= 1
        if outcome == 'timeout':
            assert report['slow_inferences'] == 1
        assert diagnostic['stage'] == ('L06' if outcome == 'timeout' else 'L05')
        assert diagnostic['elapsed_ms'] >= diagnostic['deadline_ms']
        assert diagnostic['round'] == diagnostic['episodes'] == 1 and diagnostic['round_arm_commands'] == 0
        assert set(diagnostic['camera_timing']) == {'side', 'wrist'}
        if outcome == 'preprocess_timeout':
            assert not inference_workers
    if outcome in ('cold_warm', 'warm_timeout', 'camera_recover', 'camera_limit', 'feedback_recover',
                   'feedback_limit', 'camera_future', 'camera_invalid', 'camera_error'):
        result_metrics = json.loads((plan.output_path/'inference_benchmark.json').read_text())
        assert report['warmup'] == result_metrics['warmup']
        assert report['skipped_ticks'] == result_metrics['skipped_ticks']
        if outcome == 'cold_warm':
            assert report['warmup']['cold_ms'] >= 500
            assert 18 <= report['warmup']['warm_chunk_ms'] < 120
            assert len(warmup_workers) == 2 and set(warmup_workers) == set(inference_workers)
            assert all(q == [.25] * 6 for q, _ in warmup_batches)
            assert len(policy_resets) == 6 and report['arm_commands'] == report['frames'] == 2
            assert all(row['policy_action_model_rad'] == [10.] * 6 for row in report['observations'])
        elif outcome == 'warm_timeout':
            assert report['warmup']['warm_chunk_ms'] > report['warmup']['deadline_ms']
            assert report['arm_commands'] == report['torque_commands'] == report['frames'] == 0
            assert 'warm 빈 큐 추론' in report['error'] and not packets and not inference_workers
        elif outcome in ('camera_future', 'camera_invalid', 'camera_error'):
            assert len(inference_workers) == report['arm_commands'] == 1
            assert report['skipped_ticks']['total'] == 0
            assert report['failure_diagnostic']['stage'] == 'L03' and report['motion_stop']['state'] == 'held'
        else:
            exhausted = outcome.endswith('limit')
            camera = outcome.startswith('camera')
            skips = 5 if outcome == 'camera_limit' else 3 if outcome == 'feedback_limit' else 2
            reason = 'skew' if camera else 'command_feedback_expired'
            assert report['skipped_ticks']['by_reason'] == {reason: skips}
            assert report['arm_commands'] == (1 if exhausted else 2)
            assert report['motion_stop']['state'] == 'held'
            if exhausted:
                failure = report['failure_diagnostic']
                assert failure['consecutive_skips'] == skips
                assert failure['stage'] == ('L03' if camera else 'L08') and failure['round_arm_commands'] == 1
            if camera:
                assert len(inference_workers) == report['arm_commands']
                if not exhausted:
                    from robot_learning_workbench.data.curation import real_eval_export_candidates
                    candidates = real_eval_export_candidates(plan.output_path)
                    assert len(candidates['episodes']) == 1
                    assert candidates['episodes'][0]['frame_range'] is None
                    assert '누락된 카메라 틱' in candidates['episodes'][0]['reason']
            else:
                assert [row['command_sent'] for row in report['observations']] == (
                    [True] + [False] * skips + ([] if exhausted else [True]))
                from robot_learning_workbench.data.native import load_catalog, read_array
                ep = load_catalog(plan.output_path).episodes[0]
                assert read_array(ep, 'obs/events/command_sent').tolist() == [
                    row['command_sent'] for row in report['observations']]
        assert bus.torque == 0 and ('disconnect', False) in trace
        return
    if outcome == 'cancel_between_rounds':
        from robot_learning_workbench.data.native import load_catalog
        assert result.completed_episodes == report['completed_episodes'] == 1
        assert [e.episode_id for e in load_catalog(plan.output_path).episodes] == ['real-evaluation-1']
        assert report['requested_episodes'] == 2
        return
    if outcome == 'rounds':
        from robot_learning_workbench.data.curation import real_eval_export_candidates
        from robot_learning_workbench.data.lerobot import export_real_eval_episodes
        from robot_learning_workbench.data.native import load_catalog, read_array
        from robot_learning_workbench.learning.validate import inspect_dataloader
        import pyarrow.parquet as pq

        choices = real_eval_export_candidates(plan.output_path)
        ids = [row['episode_id'] for row in choices['episodes']]
        assert ids == ['real-evaluation-1', 'real-evaluation-2']
        assert [row['frame_range'] for row in choices['episodes']] == [(1, 2), (1, 3)]
        for ep in load_catalog(plan.output_path).episodes:
            assert read_array(ep, 'obs/events/command_kind').tolist() == [1] + [2] * (ep.num_frames - 1)
            assert read_array(ep, 'obs/events/command_sent').all()
        assert len(policy_resets) == 10 and report['stop_verified']
        assert result.completed_episodes == 2
        dataset = export_real_eval_episodes(plan.output_path, tmp_path/'learning', episode_ids=ids,
                                            expected_identity=choices['identity'], expected_label_version=0)
        from lerobot.datasets.lerobot_dataset import LeRobotDataset
        official = LeRobotDataset('workbench/native', root=dataset, video_backend='pyav')
        for view, raw in raw_images.items():
            rgb = official[0]['observation.images.' + view].permute(1, 2, 0).mul(255).round().byte().numpy()
            np.testing.assert_array_equal(rgb, raw[:, ::-1])
        data = pq.read_table(next((dataset/'data').rglob('*.parquet')))
        reference = np.concatenate([read_array(ep, 'obs/evaluation/encoded_follower_target_rad')[1:]
                                    for ep in load_catalog(plan.output_path).episodes])
        np.testing.assert_allclose(data['action'].to_pylist(), reference + .25)
        inspected = inspect_dataloader(dataset, chunk_size=3, samples=5, batch_size=2)
        assert inspected['status'] != 'ERROR', inspected
        assert not inspected['alignment']['mismatches']
        assert any(any(row['action_is_pad']) for row in inspected['alignment']['pad_checks'])
        assert {'observation.images.' + n for n in ('side', 'wrist')} <= inspected['features']['loader'].keys()
        return
    if outcome in ('cancel', 'timeout', 'active_cancel'):
        assert inference_done.is_set() and not inference_workers[-1].is_alive()
        assert policy_resets == [False] * (5 if outcome == 'active_cancel' else 4) + [True]
    if outcome in ('execute', 'active_cancel'):
        assert report['arm_commands'] == 2
        assert packets[0] == initial_raw and packets[1] != initial_raw
        np.testing.assert_array_equal(inverted[0], [10.]*6)
        sent = np.array(report['observations'][0]['encoded_follower_target_rad'])
        actual = np.array(list(measured.values()))
        np.testing.assert_allclose(sent, actual, atol=1e-10)
        second = np.array(report['observations'][1]['encoded_follower_target_rad'])
        assert np.all(second <= limit) and np.max(abs(second-actual)) <= .5/30
        assert np.any(second > actual)
        assert len(packets) == 3  # activation hold, one policy target, stop hold
        assert packets[1] == device.precision_mapper.urdf_to_raw(dict(zip(JOINTS,second)))
        if outcome == 'active_cancel':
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
        intervals = np.diff(goal_times[:-1])
        assert np.min(intervals) >= .031 and np.median(intervals) < .044, intervals
        assert len(set(inference_workers)) == 1
        assert not inference_workers[0].is_alive()
    elif pacing:
        second = report['observations'][1]
        earliest_read = goal_times[0] + 1 / 30 - 1e-8
        command_read = second['command_feedback_interval']['end']['monotonic_ns'] / 1e9
        if outcome == 'queued_frame_after_pacing':
            assert second['timestamp_ns'] / 1e9 >= earliest_read
        assert command_read >= earliest_read
        assert report['inference_benchmark']['latency_ms']['command_delivery']['max'] < 1.
    elif outcome == 'failure_unknown_stop':
        assert 'second policy input invalid' in report['error']
        assert report['motion_stop']['state'] == 'unknown'
        assert 'Stop hold readback lost' in str(report['motion_stop']['errors'])
        assert report.get('command_effect') == 'unknown'
        assert report['status'] == 'FAILED' and report['arm_commands'] == 1
    elif outcome == 'expired_after_send':
        assert report['status'] == 'EXECUTION_COMPLETED' and report['arm_commands'] == 2
        assert report['observations'][1]['command_sent'] is True
        assert len(packets) == 3  # initial hold, policy target, stop hold
    else:
        if outcome == 'cancel_after_send':
            from robot_learning_workbench.data.native import load_catalog, read_array
            catalog = load_catalog(plan.output_path)
            assert report['arm_commands'] == 1 and len(packets) == 2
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


# Offline commands

def offline_policy_plan(tmp_path, monkeypatch, action):
    from shutil import copytree

    from lerobot.motors.feetech.feetech import FeetechMotorsBus
    from robot_learning_workbench.data.io_primitives import digest
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.recipe import _artifact
    from robot_learning_workbench.robot.capture import save_session

    def forbidden(*args, **kwargs):
        pytest.fail('Hardware constructor or IO called')

    for method in ('__init__','connect','disconnect','sync_read','sync_write'):
        monkeypatch.setattr(FeetechMotorsBus, method, forbidden)
    _, mapper = bound('follower')
    profile = copy.deepcopy(mapper.profile)
    motor_path = tmp_path / 'motors.json'
    motor_path.write_text(json.dumps({name: joint['motor']['calibration']
                                     for name, joint in profile['joints'].items()}))
    motor_entry = _artifact(motor_path)
    calibration_sha256 = sha(motor_path)
    profile['identity'].update(calibration_sha256=calibration_sha256, port=str(tmp_path / 'mock-port'))
    for joint in profile['joints'].values():
        joint['motor']['calibration_hash'] = calibration_sha256
        for reference in joint['references']:
            reference['calibration_hash'] = calibration_sha256
    mapper = PrecisionMapper(profile)
    precision_path = tmp_path / 'precision.json'
    precision_path.write_text(json.dumps(profile))

    cameras = {
        name: {'K': [[500., 0., 319.5], [0., 500., 239.5], [0., 0., 1.]],
               'distortion': [0.] * 5, 'resolution': [640, 480]}
        for name in ('side', 'wrist')
    }
    calibration = {'records': {}}
    scene = NS(
        root=CURRENT.parent, identity={'scene_id': 'offline-policy-fixture'}, calibration=calibration,
        scene={'robot': {'joint_order': list(JOINTS), 'asset_path':CURRENT.name}, 'cameras': cameras,'units':{'angle':'rad'},'frames':{}},
        files=[NS(path=CURRENT.name, sha256=profile['urdf_sha256'])],
    )
    # save_session can hardlink assets, so its source must be a private copy.
    source = tmp_path / 'fixture-robot'
    copytree(CURRENT.parent.parent, source)
    local_model = source / CURRENT.relative_to(CURRENT.parent.parent)
    capture_path = save_session(
        tmp_path / 'capture', model=local_model, mapping=mapper.metadata(),
        samples=[{'id': 'sample1', 'timestamp_ns': 100, 'q_measured': [0.] * 6, 'command_applied': False}],
        images=[{'side': np.full((480, 640, 3), 32, dtype=np.uint8),
                 'wrist': np.full((480, 640, 3), 64, dtype=np.uint8)}],
        metadata={'scene_identity': scene.identity, 'calibration_sha256': digest(calibration)},
    )
    device = {
        'role': 'follower', 'sdk': {'port': profile['identity']['port'], 'id': profile['identity']['id'], 'use_degrees': True},
        'calibration_id': 'observation', 'command_calibration_id': 'command', 'calibration_path': str(motor_path),
    }
    monkeypatch.setattr(offline, 'mapper_from_scene', lambda *args, **kwargs: mapper)
    monkeypatch.setattr(policy, 'policy_inputs', lambda *args: (None, None, None, {'step': 4}, {}))
    monkeypatch.setattr(policy, 'infer', lambda *args, **kwargs: np.array([action]))
    return NS(
        stage='real_evaluation',
        effective_settings={'execution': {'mode': 'offline'}, 'task_modules_sha256': {}, 'code_files': {}},
        scene=scene, scene_identity=scene.identity, input_documents={'device_profile': device,'calibration_profile':profile},
        resolved_inputs={'calibration_profile': _artifact(precision_path),
                         'capture_session': _artifact(capture_path), 'motor_calibration': motor_entry},
        output_path=tmp_path / 'output',
    )

@pytest.mark.parametrize('value',[100.,-100.])
def test_offline_policy_saturates_and_checks_official_integer_encoding(tmp_path,monkeypatch,value):
    p = offline_policy_plan(tmp_path, monkeypatch, [value] * 6)
    assert offline.run(p,events=lambda _:None,commands=lambda:()).status=='completed'
    report=json.loads((p.output_path/'offline-inspection.json').read_text());command=report['policy']['command_preflight']
    assert command['encoding_possible'] is True and all(command['saturation']['saturation_mask'])
    assert report['policy']['real_control_blockers'] == ['unverified_control_contract']
    assert report['policy']['motion_approved'] is False
    assert report['policy']['action_model_rad']==[value]*6 and report['policy']['command_sent'] is False
    assert all(command['bounds_rad'][i][0]<=command['encoded_model_rad'][n]<=command['bounds_rad'][i][1]for i,n in enumerate(JOINTS))
    raw_goals = report['policy']['sdk_goal_raw']
    motor_calibration = json.loads(Path(p.resolved_inputs['motor_calibration']['path']).read_text())
    assert set(raw_goals) == {str(motor['id']) for motor in motor_calibration.values()}
    for motor in motor_calibration.values():
        goal = raw_goals[str(motor['id'])]
        assert type(goal) is int and motor['range_min'] <= goal <= motor['range_max']
    assert report['hardware_connected'] is False and report['physical_verified'] is False

def test_missing_sdk_calibration_is_partial_not_approved(tmp_path,monkeypatch):
    p = offline_policy_plan(tmp_path, monkeypatch, [0.] * 6)
    del p.resolved_inputs['motor_calibration']
    del p.input_documents['device_profile']['calibration_path']
    offline.run(p,events=lambda _:None,commands=lambda:())
    report=json.loads((p.output_path/'offline-inspection.json').read_text())
    assert report['status']=='PARTIAL' and report['policy']['command_sent'] is False
    assert 'encoding' in report['command_binding'].lower()

def test_changed_calibration_is_rejected_and_explained(tmp_path,monkeypatch):
    from robot_learning_workbench import recipe

    p = offline_policy_plan(tmp_path, monkeypatch, [0.] * 6)
    Path(p.resolved_inputs['motor_calibration']['path']).write_text('{}')
    with pytest.raises(ValueError,match='calibration'):offline.run(p,events=lambda _:None,commands=lambda:())
    report=json.loads((p.output_path/'offline-inspection.json').read_text())
    assert report['status']=='REJECTED' and report['policy']['command_sent'] is False
    assert report['policy']['command_preflight']['encoding_possible'] is False
    assert 'calibration' in report['policy']['command_preflight']['reason']

@pytest.mark.parametrize('case',['safe','motor','quantization','nan','inf','shape','unit','order','no_intersection','branch','sdk'])
def test_shared_command_guards_without_connect_or_send(tmp_path,monkeypatch,case):
    from robot_learning_workbench.robot.devices import DeviceError
    follower,_,trace=make(tmp_path);follower._check_identity()
    bus=follower.device.bus
    bounds={n:s['limits']for n,s in joint_specs(CURRENT).items()};common=follower.precision_mapper.command_limits(bounds)
    q=np.array([sum(common[n])/2 for n in JOINTS]);kwargs={}
    if case=='motor':
        n=next(n for n in JOINTS if common[n][1]<bounds[n][1]-1e-6);q[JOINTS.index(n)]=bounds[n][1]
    if case=='quantization':q=np.array([common[n][1]for n in JOINTS])
    if case=='nan':q[0]=np.nan
    if case=='inf':q[0]=np.inf
    if case=='shape':q=q[:5]
    if case=='unit':kwargs['units']='degree'
    if case=='order':kwargs['joint_order']=JOINTS[::-1]
    if case=='no_intersection':bounds[JOINTS[0]]=[100.,101.]
    if case=='branch':
        c=follower.precision_mapper.profile['joints'][JOINTS[0]]['motor']['calibration'];c['range_max']=c['range_min']+4096
    if case=='sdk':
        # A mismatched motor register table must still block RAW transmission.
        bus.calibration['gripper'].homing_offset += 1
    if case in ('safe','motor','quantization'):
        actual,_,report=control.encode_model_target(q,follower=follower,model_bounds=bounds,**kwargs)
        assert report['encoding_possible'] and all(common[n][0]<=actual[i]<=common[n][1]for i,n in enumerate(JOINTS))
        assert any(report['saturation']['saturation_mask'])==(case=='motor')
    else:
        with pytest.raises(DeviceError if case=='sdk' else ValueError)as error:control.encode_model_target(q,follower=follower,model_bounds=bounds,**kwargs)
        if case=='sdk':assert error.value.command_preflight['encoding_possible'] is False
    assert trace==[]


# Pipeline effective calibration

@pytest.fixture
def pipeline_scene(tmp_path,monkeypatch):
    from authoring_fixture import published_fit
    return published_fit(tmp_path,monkeypatch,offset=.05,name='Fixture B-10')


def test_real_evaluation_converts_policy_io_and_never_sends(tmp_path, pipeline_scene, monkeypatch,
                                                         record_property):
    from types import SimpleNamespace

    from real2sim_builder.files import write
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot import live
    from robot_learning_workbench.robot.calibration import JOINTS, mapper_from_metadata
    from robot_learning_workbench.robot.effective_profile import RealPolicyCalibrationAdapter, pipeline_joint_adapter

    _, config, mapping, output = pipeline_scene
    scene_entry = output/'scene.json'
    checkpoint = tmp_path / 'policy'
    checkpoint.mkdir()
    write(checkpoint / 'config.json', {}, json_format=True)
    recipe = tmp_path / 'evaluation.yaml'
    write(recipe, dict(schema_version=1, stage='real_evaluation',
                       inputs={'policy': str(checkpoint), 'scene': str(scene_entry),
                               'calibration_configuration':str(config)},
                       execution={'episodes': 1, 'mode': 'observe_only'}, output={'directory': 'eval'}))
    plan = prepare_recipe(read_recipe(recipe))
    assert plan.resolved_inputs['device_effective_calibration']['source'] == 'scene'
    mapper = mapper_from_metadata(mapping)

    class MemoryFollower:
        precision_mapper = mapper
        identity = mapper.profile['identity']
        motor_specs = {name: entry['motor'] for name, entry in mapper.profile['joints'].items()}
        last_raw = {name: round(entry['anchor_raw']) for name, entry in mapper.profile['joints'].items()}

        def connect(self): pass

        def close(self): pass

        def read(self):
            from time import monotonic_ns

            return mapper.raw_to_observation(self.last_raw), {'end': {'monotonic_ns': monotonic_ns()}}

        def send(self, *_): pytest.fail('Observation-only Real Evaluation sent a command')

    device = MemoryFollower()
    monkeypatch.setattr(live, 'open_inputs', lambda _: (device, {}))
    monkeypatch.setattr(policy, 'policy_inputs', lambda *args: (
        SimpleNamespace(reset=lambda: None), None, None, {'step': 1}, {'joint_order': list(JOINTS)}))
    monkeypatch.setattr(policy, 'observation_batch', lambda joints, *args, **kwargs: joints)
    seen = []
    target = np.array([3., .13, -.15, .2, -.2, .3])

    def infer(_, pre, post, batch, **kwargs):
        seen.append(batch)
        return target[None]

    monkeypatch.setattr(policy, 'infer', infer)
    calls = []
    for name in ('real_to_sim', 'sim_to_real'):
        transform = getattr(RealPolicyCalibrationAdapter, name)
        def counted(self, value, name=name, transform=transform):
            calls.append(name)
            return transform(self, value)
        monkeypatch.setattr(RealPolicyCalibrationAdapter, name, counted)
    result = live.run(plan, events=lambda _: None, commands=lambda: ())
    assert calls == ['real_to_sim', 'sim_to_real']
    report = read(plan.output_path / 'hardware-report.json')
    row, = report['observations']
    assert result.status == 'completed' and report['arm_commands'] == 0 and not report['command_sent']
    assert not row['command_sent'] and not row['command_applied']
    packaged_profile = scene_entry.parent / 'real_sim_calibration.json'
    assert report['joint_correction']['source'] == 'scene'
    assert report['joint_correction']['profile_name'] == read(packaged_profile)['profile_name']
    assert row['inverse_review']['blocked_axes'] == ['shoulder_pan']
    assert abs(row['inverse_review']['residual_rad'][0]) > 1
    assert row['raw'] == device.last_raw
    decoded, _ = device.read()
    np.testing.assert_array_equal(row['q_measured'], [decoded[name] for name in JOINTS])
    expected_observation = np.array(row['q_measured'])
    expected_observation[0] += .05
    np.testing.assert_allclose(seen[0], expected_observation, atol=1e-12, rtol=0)
    np.testing.assert_array_equal(row['policy_observation_model_rad'], seen[0])
    np.testing.assert_array_equal(row['policy_action_model_rad'], target)
    joint_adapter, _ = pipeline_joint_adapter(plan, precision_mapper=mapper)
    adapter = RealPolicyCalibrationAdapter(joint_adapter, mapper)
    cmd = np.array(row['real_command_preview_rad'])
    assert cmd[0] == adapter.limits[0, 1]
    assert np.all(cmd >= adapter.limits[:, 0]) and np.all(cmd <= adapter.limits[:, 1])
    np.testing.assert_allclose(adapter.real_to_sim(cmd)[1:], target[1:], atol=1e-6, rtol=0)
    elapsed = []
    for _ in range(100):
        start = perf_counter_ns()
        adapter.real_to_sim(row['q_measured'])
        adapter.sim_to_real(target)
        elapsed.append((perf_counter_ns() - start) / 1e6)
    record_property('policy_adapter_io_pair_median_ms', float(np.median(elapsed)))

def test_offline_policy_uses_b10_without_opening_any_device(tmp_path, pipeline_scene, monkeypatch):
    from types import SimpleNamespace

    from PIL import Image
    from real2sim_builder import capture
    from real2sim_builder.files import write
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot import offline
    from robot_learning_workbench.robot.effective_profile import pipeline_policy_adapter
    from robot_learning_workbench.robot.calibration import mapper_from_metadata

    _, config, mapping, output = pipeline_scene
    scene_entry = output/'scene.json'
    checkpoint = tmp_path / 'policy'
    checkpoint.mkdir()
    write(checkpoint / 'config.json', {}, json_format=True)
    session = tmp_path / 'capture'
    session.mkdir()
    recipe = tmp_path / 'offline.yaml'
    write(recipe, dict(schema_version=1, stage='real_evaluation',
                       inputs={'scene': str(scene_entry), 'policy': str(checkpoint),
                               'calibration_configuration':str(config), 'capture_session': str(session)},
                       execution={'episodes': 1, 'mode': 'offline'}, output={'directory': 'out'}))
    measured = [.33, -.16, .11, .02, -.14, .3]
    target = np.array([.21, .12, -.23, .04, .05, .1])
    from robot_learning_workbench.robot.calibration import JOINTS
    manifest = {'joint_names': list(JOINTS), 'clock': {}, 'schema': 'fixture',
                'cameras': [{'id': name, 'resolution': [640, 480]} for name in ('side', 'wrist')]}
    images = []
    for camera in ('side', 'wrist'):
        filename = f'{camera}.png'
        Image.new('RGB', (640, 480)).save(session / filename)
        images.append({'camera': camera, 'path': filename, 'timestamp_ns': 1})
    sample = {'q_measured': measured, 'images': images, 'timestamp_ns': 1}
    plan = prepare_recipe(read_recipe(recipe))
    assert plan.resolved_inputs['device_effective_calibration']['source'] == 'scene'
    monkeypatch.setattr(capture, 'load_session', lambda _: (manifest, [sample], []))
    monkeypatch.setattr(offline, 'capture_binding', lambda *_: [])
    monkeypatch.setattr(policy, 'policy_inputs', lambda *_: (None, None, None, {'step': 1}, {}))
    monkeypatch.setattr(policy, 'observation_batch', lambda joints, *args, **kwargs: joints)
    seen = []
    def infer(_, pre, post, batch, **kwargs):
        seen.append(batch)
        return target[None]
    monkeypatch.setattr(policy, 'infer', infer)
    offline.run(plan, events=lambda _: None, commands=lambda: ())
    report = read(plan.output_path / 'offline-inspection.json')
    assert not report['hardware_connected'] and not report['policy']['command_sent']
    assert report['policy']['q_measured'] == measured
    adapter, _ = pipeline_policy_adapter(plan, mapper_from_metadata(mapping))
    np.testing.assert_allclose(seen[0], adapter.real_to_sim(measured), atol=1e-12)
    np.testing.assert_allclose(report['policy']['real_command_preview_rad'], adapter.sim_to_real(target))


# Robot offline stages

def plan(tmp_path,stage,*,mode='offline'):
    profile,_=bound('follower');p=tmp_path/'precision.json';p.write_text(json.dumps(profile))
    device=tmp_path/'device.json';device.write_text(json.dumps({'role':'follower','sdk':{'port':profile['identity']['port'],'id':profile['identity']['id'],'use_degrees':True}}))
    recipe=tmp_path/'recipe.yaml';recipe.write_text(yaml.safe_dump(dict(schema_version=1,stage=stage,inputs={'device_profile':str(device),'calibration_profile':str(p)},execution={'mode':mode},output={'directory':str(tmp_path/'out')})))
    return prepare_recipe(read_recipe(recipe))

def test_precision_offline_runner_rechecks_existing_evidence_not_devices(tmp_path):
    from robot_learning_workbench.robot.offline import run
    p=plan(tmp_path,'precision_calibration');result=run(p,events=lambda _:None,commands=lambda:())
    record=json.loads((p.output_path/'offline-inspection.json').read_text())
    assert result.status=='completed' and record['hardware_connected'] is False
    assert record['physical_verified'] is False and record['joint_reviews']
    assert record['sdk_config_class'].endswith('SO101FollowerConfig')

def test_offline_runner_does_not_activate_live_motion_or_publish_on_cancel(tmp_path):
    from robot_learning_workbench.robot.offline import run
    p=plan(tmp_path,'precision_calibration');events=[]
    result=run(p,events=events.append,commands=lambda:({'kind':'cancel','command_id':'cancel'},))
    assert result.status=='cancelled' and not p.output_path.exists()
    p=SimpleNamespace(effective_settings={'execution':{'mode':'live'}})
    with pytest.raises(ValueError,match='offline inspection'):run(p,events=lambda _:None,commands=lambda:())

def test_actual_policy_to_fake_follower_encoding_uses_safe_mapping(tmp_path):
    import numpy as np
    from robot_learning_workbench.learning.policy import load_policy,predict
    from robot_learning_workbench.robot.control import checked_target
    from robot_learning_workbench.robot.calibration import JOINTS
    import torch
    from checkpoint_fixture import official_checkpoint
    model=official_checkpoint()/'pretrained_model'
    policy,pre,post,record=load_policy(model)
    follower,sdk,trace=make(tmp_path);follower.connect()
    try:
        q,_=follower.read();mapper=follower.precision_mapper
        batch={'observation.state':torch.tensor([[q[n]for n in JOINTS]],dtype=torch.float32),**{'observation.images.'+n:torch.zeros(1,3,480,640)for n in ('side','wrist')}}
        requested=predict(policy,pre,post,batch)[0]
        limits=mapper.command_limits({n:e['limits']for n,e in mapper.profile['joints'].items()})
        applied=checked_target(requested,limits=[limits[n]for n in JOINTS],applied_dtype=np.float64)
        encoded,quantized=follower.encode_goal(dict(zip(JOINTS,applied)))
        assert set(encoded)==set(JOINTS)
        follower.activate();follower.send(encoded)
        policy.reset()
    finally:follower.close()
    assert trace.count('write_Goal_Position')==2 and not sdk.bus.is_connected

def test_capture_coordinates_require_explicit_model_mapping_and_radians():
    from robot_learning_workbench.robot.offline import capture_binding
    from robot_learning_workbench.robot.calibration import JOINTS
    assert capture_binding({'joint_names':list(JOINTS),'joint_units':['m']*6},None,None)
    assert capture_binding({'joint_names':list(JOINTS),'joint_units':['rad']*6},None,None)


def test_offline_capture_binding_allows_only_port_change_with_verified_mapping(monkeypatch):
    from robot_learning_workbench.data.io_primitives import digest

    _, mapper = bound('follower')
    local = copy.deepcopy(mapper.profile)
    local['identity']['port'] = '/memory/moved-port'
    selected = PrecisionMapper(local)
    monkeypatch.setattr(offline, 'mapper_from_scene', lambda *a, **kw: selected)
    scene = NS(identity={'revision': 'source'}, calibration={'records': {}})
    manifest = dict(joint_names=list(JOINTS), joint_units=['rad']*6,
                    scene_identity=scene.identity, calibration_sha256=digest(scene.calibration),
                    source_robot_sha256=mapper.profile['urdf_sha256'], joint_mapping=mapper.metadata())
    assert manifest['joint_mapping']['sha256'] != selected.metadata()['sha256']
    assert offline.capture_binding(manifest, scene, 'observation') == []
    assert not offline.capture_binding(dict(manifest,calibration_sha256='unrelated'),scene,'observation')
    for key in ('source_robot_sha256', 'scene_identity'):
        assert offline.capture_binding(dict(manifest, **{key: 'changed'}), scene, 'observation')
    local['identity']['id'] = 'different'
    assert offline.capture_binding(dict(manifest, joint_mapping=PrecisionMapper(local).metadata()), scene, 'observation')
    manifest['joint_mapping']['profile']['identity']['port'] = '/memory/unhashed'
    with pytest.raises(ValueError, match='mapping content mismatch'):
        offline.capture_binding(manifest, scene, 'observation')


def test_pending_calibration_recovery_prevents_connection_after_serial_lock(tmp_path):
    from robot_learning_workbench.robot.sdk_calibration import _journal_path

    folder = tmp_path/'calibration'/'set'/'revision'
    folder.mkdir(parents=True)
    device, _, trace = make(folder)
    device.read_only = True
    device.usb_identity = {'serial': 'fixture'}
    _journal_path(tmp_path, {'usb_identity': device.usb_identity}).write_text('{}')
    with pytest.raises(devices.DeviceError, match='복구 미확인'):
        device.connect()
    assert not trace and device._port_lock is None


def test_device_profile_identity_mismatch_is_not_approved(tmp_path):
    from robot_learning_workbench.robot.offline import run
    p=plan(tmp_path,'precision_calibration');device=tmp_path/'device.json';data=json.loads(device.read_text());data['sdk']['id']='different';device.write_text(json.dumps(data))
    # Re-prepare actual altered input, rather than merely testing input SHA race.
    p=prepare_recipe(read_recipe(tmp_path/'recipe.yaml'))
    with pytest.raises(ValueError,match='identity'):run(p,events=lambda _:None,commands=lambda:())
    assert not p.output_path.exists()

def test_precision_offline_leader_uses_saved_calibration_filename_identity(tmp_path):
    from robot_learning_workbench.robot.offline import run
    from authoring_fixture import device_profile_fixture

    profile, _ = bound('leader')
    precision = tmp_path / 'precision.json'
    precision.write_text(json.dumps(profile))
    device_path = Path(device_profile_fixture(tmp_path, 'leader'))
    spec = json.loads(device_path.read_text())
    assert profile['identity']['id'] == spec['sdk']['id'] + '.json'
    assert Path(spec['calibration_path']).name == profile['identity']['id']
    path = tmp_path / 'recipe.yaml'
    output = tmp_path / 'out'
    path.write_text(yaml.safe_dump({
        'schema_version': 1, 'stage': 'precision_calibration',
        'inputs': {'device_profile': str(device_path), 'calibration_profile': str(precision)},
        'execution': {'mode': 'offline'}, 'output': {'directory': str(output)},
    }))

    result = run(prepare_recipe(read_recipe(path)), events=lambda _: None, commands=lambda: ())
    report = json.loads((output / 'offline-inspection.json').read_text())
    assert result.status == 'completed' and report['hardware_connected'] is False
    assert report['sdk_config_class'].endswith('SO101LeaderConfig')
    assert set(report['joint_reviews']) == set(profile['joints'])

def test_follower_scene_observation_survives_port_change_without_relaxing_identity(tmp_path, monkeypatch):
    from copy import deepcopy
    from hashlib import sha256

    from real2sim_builder.export import export_revision
    from robot_learning_workbench.robot import configuration, live
    from scene_contract.package import load_scene
    from authoring_fixture import native_project

    _, project, mapping = native_project(tmp_path)
    destination = project.root / 'exports' / 'observation'
    export_revision(project, destination=destination, allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    package = load_scene(destination / 'scene.json')
    original = mapping['profile']
    local_port = '/dev/ttyACM90'
    assert original['identity']['port'] != local_port
    local = deepcopy(original)
    local['identity']['port'] = local_port

    calibration_id, mapper = configuration.follower_observation(package, local)
    assert mapper.profile['identity'] == original['identity']
    assert mapper.profile['joints'] == local['joints']
    for identity_change in ('id', 'calibration_sha256', 'motors'):
        incompatible = deepcopy(local)
        if identity_change == 'motors':
            incompatible['identity']['motors']['gripper']['id'] = 8
        else:
            incompatible['identity'][identity_change] = 'a' * 64
        with pytest.raises(ValueError, match='matching Follower'):
            configuration.follower_observation(package, incompatible, calibration_id)

    path = tmp_path / 'precision.json'
    path.write_text(json.dumps(local))
    spec = {'role': 'follower', 'sdk': {'port': local_port}}
    camera_config = {'cameras': {
        name: {'index_or_path': index, 'width': 640, 'height': 480, 'fps': 30}
        for index, name in enumerate(('side', 'wrist'))
    }}
    live_plan = SimpleNamespace(
        scene=package,
        input_documents={'device_profile': spec, 'camera_config': camera_config,'calibration_profile':local},
        resolved_inputs={
            'calibration_profile': {'path': str(path), 'files': {path.name: sha256(path.read_bytes()).hexdigest()}},
            'device_observation_calibration': {'value': calibration_id},
        },
    )
    monkeypatch.setattr(live.CameraReader, 'from_config', lambda cfg: cfg)
    monkeypatch.setattr(live, 'create_observer', lambda device, profile: (device, profile))
    (selected, applied), cameras = live.open_inputs(live_plan)
    assert selected['sdk']['port'] == applied['identity']['port'] == local_port
    assert applied['joints'] == mapper.profile['joints']
    assert set(cameras) == {'side', 'wrist'}
    assert mapper.profile['identity'] == original['identity']
    spec['calibration_id'] = 'stale'
    with pytest.raises(ValueError, match='observation Calibration IDs differ'):
        live.open_inputs(live_plan)

def test_offline_command_encoding_does_not_require_historical_serial_endpoint(tmp_path, monkeypatch):
    from lerobot.motors.feetech.feetech import FeetechMotorsBus
    from robot_learning_workbench.robot.offline import _encoding_follower, sdk_configuration
    from authoring_fixture import device_profile_fixture

    profile, _ = bound('follower')
    spec = json.loads(Path(device_profile_fixture(tmp_path, 'follower')).read_text())
    spec['sdk']['port'] = '/dev/ttyACM90'
    original_identity = profile['identity'].copy()
    assert spec['sdk']['port'] != original_identity['port']

    def unexpected_sdk_call(*_args, **_kwargs):
        pytest.fail('Offline encoding must not open a port or use SDK normalization')

    for method in ('connect', '_normalize', '_unnormalize'):
        monkeypatch.setattr(FeetechMotorsBus, method, unexpected_sdk_call)

    encoder = _encoding_follower(profile, sdk_configuration(spec), spec)
    assert encoder.identity == {**original_identity, 'port': spec['sdk']['port']}
    assert profile['identity'] == original_identity
    assert set(encoder.motor_specs) == set(profile['joints'])
    anchors = {name: int(j['anchor_raw']) for name, j in profile['joints'].items()}
    q = encoder.precision_mapper.raw_to_observation(anchors)
    assert encoder.encode_goal(q) == (anchors, q)

@pytest.mark.parametrize('camera_offset_ns', [0, 201_000_000], ids=['recorded-pair', 'stale-pair'])
def test_offline_real_policy_creates_review_only_native_catalog(tmp_path, monkeypatch, camera_offset_ns):
    from types import SimpleNamespace as NS
    import numpy as np
    import pytest
    from PIL import Image
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data.curation import discover_datasets, inspect_dataset
    from robot_learning_workbench.data.lerobot import materialize
    from robot_learning_workbench.data.review import EpisodeReview
    from robot_learning_workbench.learning import policy
    from robot_learning_workbench.robot import effective_profile, live, offline
    from real2sim_builder.cameras import rectification_parameters, rectify_rgb
    from robot_learning_workbench.robot.calibration import JOINTS

    captured = tmp_path / 'capture'
    captured.mkdir()
    images = []
    raw_image = np.tile(np.arange(64, dtype=np.uint8) * 4, (48, 1))
    raw_image = np.repeat(raw_image[:, :, None], 3, axis=2)
    grid = rectification_parameters([[38, 0, 31.5], [0, 38, 23.5], [0, 0, 1]], [.25, 0, 0, 0, 0], (64, 48))
    rectified = rectify_rgb(raw_image, grid, cached=True)
    assert not np.array_equal(raw_image, rectified)
    for camera in ('side', 'wrist'):
        Image.fromarray(raw_image).save(captured / f'{camera}.png')
        images.append({'camera': 'real_' + camera, 'path': f'{camera}.png',
                       'timestamp_ns': 100 + (camera_offset_ns if camera == 'wrist' else 0)})
    manifest = {'clock': 'monotonic', 'joint_names': list(JOINTS), 'schema': 'capture',
                'cameras': [{'id': name, 'resolution': [64, 48]} for name in ('side', 'wrist')]}
    sample = {'timestamp_ns': 100, 'q_measured': [0.1] * 6, 'images': images}
    monkeypatch.setattr(offline, 'capture_reader', lambda: NS(load_session=lambda _: (manifest, [sample], None)))
    monkeypatch.setattr(offline, 'sdk_configuration', lambda _: NS())
    monkeypatch.setattr(offline, 'capture_binding', lambda *args: [])
    monkeypatch.setattr(offline, 'mapper_from_scene', lambda *a, **kw: NS(metadata=lambda: {}))
    monkeypatch.setattr(effective_profile, 'pipeline_policy_adapter', lambda *a: (None, {'enabled': False, 'reason': 'profile_missing'}))
    monkeypatch.setattr(policy, 'policy_inputs', lambda *a: (None, None, None, {'step': 42}, {}))
    monkeypatch.setattr(live, 'policy_camera_grids', lambda _: dict.fromkeys(('side', 'wrist'), grid))
    used_pixels = []
    monkeypatch.setattr(policy, 'observation_batch', lambda q, pixels, **kw: used_pixels.append(pixels) or {})
    monkeypatch.setattr(policy, 'infer', lambda *a, **kw: np.full((1, 6), 0.2))
    output = tmp_path / 'evaluation' / 'offline'
    plan = NS(stage='real_evaluation', output_path=output, scene_identity=None,
              scene=policy_scene(),
              effective_settings={'execution': {'mode': 'offline'}},
              input_documents={'device_profile': {'calibration_id': 'mapping'}, 'policy_config': {'type': 'act'}},
              resolved_inputs={'capture_session': {'path': str(captured)}, 'policy': {'path': '/models/act'}})
    if camera_offset_ns:
        with pytest.raises((ValueError, TimeoutError), match='[Ss]kew'):
            offline.run(plan, events=lambda _: None, commands=lambda: ())
        assert not used_pixels
        return
    result = offline.run(plan, events=lambda _: None, commands=lambda: ())
    for pixels in used_pixels[0].values():
        np.testing.assert_array_equal(pixels, rectified)
    np.testing.assert_array_equal(np.asarray(Image.open(captured / 'side.png')), raw_image)
    assert result.completed_episodes == 1
    assert [row['category'] for row in discover_datasets(tmp_path)] == ['real_evaluation']
    inspection = inspect_dataset(output)
    assert inspection['evaluation']['unscored'] == 1
    assert inspection['evaluation']['policy_checkpoint'] == '/models/act'
    review = EpisodeReview(output, inspection['episodes'][0]['selection_id'])
    try:
        frame = review.frame(0)
        assert frame['values']['joint_targets'] == [0.2] * 6
        assert frame['signals']['obs/events/command_sent'] is False
        assert set(frame['rgb']) == {'side', 'wrist'}
    finally:
        review.close()
    with pytest.raises(ValueError, match='Evaluation recordings'):
        materialize(output, tmp_path/'train')


@pytest.mark.parametrize('settles', [False, True])
def test_real_eval_confirms_rest_only_after_three_stationary_samples(monkeypatch, settles):
    stamps = iter(range(1, 60))
    latest = 0

    def read():
        nonlocal latest
        latest = next(stamps)
        return dict.fromkeys(JOINTS, (min(latest, 20) if settles else latest) * .01), {'end': {'monotonic_ns': latest}}

    session = live._LiveSession.__new__(live._LiveSession)
    session.execute = True
    session.device = NS(precision_mapper=None, last_raw={}, motor_specs={}, read=read)
    session.recording = NS(saved=0)
    session.episode_count = 2
    session.report = {'command_sent': True, 'arm_commands': 1}
    session.camera_streak = session.expiry_streak = 0
    session.stop_actuation = lambda: {'state': 'held', 'errors': []}
    monkeypatch.setattr(live, 'time', NS(monotonic=lambda: latest / 30, sleep=lambda _: None))
    if settles:
        session._confirm_rest()
        assert session.report['stop_verified']
        assert latest == 22
        assert session.report['stop_diagnostic']['span_rad'] == dict.fromkeys(JOINTS, 0.)
    else:
        with pytest.raises(live.DeviceError, match='not stationary.*span') as error:
            session._confirm_rest()
        assert error.value.effect == 'unknown'
        assert 'stop_verified' not in session.report and latest == 45
        assert session.report['failure_diagnostic']['sample_limit'] == 45
        session.report['failure_diagnostic'] = dict(stage='L06')
        session.stop_actuation = lambda: {'state': 'unknown', 'errors': ['no readback']}
        with pytest.raises(live.DeviceError, match='no readback'):
            session._confirm_rest()
        assert session.report['failure_diagnostic'] == {'stage': 'L06'}
        assert 'no readback' in session.report['stop_diagnostic']['error']


@pytest.mark.parametrize(('delta', 'late'), [(-4, False), (-3, False), (3, False), (4, False), (3, True)])
def test_policy_activation_holds_the_latest_checked_encoder_read(tmp_path, monkeypatch, delta, late):
    from robot_learning_workbench.robot.calibration import joint_angle
    from robot_learning_workbench.robot.supervised import PolicyActuation, PolicyFeedbackExpired

    device, sdk, _ = make(tmp_path)
    device.read_only = True
    device.connect()
    bus = sdk.bus
    bus.torque = 0
    q, _ = device.read()
    measured = list(q.values())
    bounds = {name: row['limits'] for name, row in device.profile['joints'].items()}
    actuation = PolicyActuation(device, bounds, .5 / 30)
    latest = dict(device.last_raw)
    latest['shoulder_pan'] += delta
    reads, writes = bus.sync_read, bus.sync_write
    payloads = []
    def read(register, **kwargs):
        if register == 'Present_Position':
            return latest.copy()
        if register == 'Torque_Enable':
            return dict.fromkeys(JOINTS, bus.torque)
        return reads(register, **kwargs)

    def write(register, payload, **kwargs):
        payloads.append((register, dict(payload)))
        if register == 'Torque_Enable':
            bus.torque = 1
        else:
            writes(register, payload, **kwargs)

    monkeypatch.setattr(bus, 'sync_read', read)
    monkeypatch.setattr(bus, 'sync_write', write)
    try:
        if abs(delta) == 4:
            with pytest.raises(ValueError, match=fr'shoulder_pan {delta:+d} raw counts'.replace('+', r'\+')):
                actuation.send(measured, measured, lambda: None)
            assert payloads == []
        elif late:
            guards = 0

            def expire_before_policy_goal():
                nonlocal guards
                guards += 1
                if guards == 3:
                    raise PolicyFeedbackExpired('stale before goal', {})

            with pytest.raises(PolicyFeedbackExpired):
                actuation.send(measured, measured, expire_before_policy_goal)
            assert actuation.active and not actuation.stopped
            assert payloads == [('Goal_Position', latest), ('Torque_Enable', dict.fromkeys(JOINTS, 1))]
            actuation.send(actuation.previous.copy(), actuation.previous, lambda: None)
            assert payloads[-1] == ('Goal_Position', latest) and len(payloads) == 3
        else:
            sent = actuation.send(measured, measured, lambda: None)
            assert payloads == [('Goal_Position', latest), ('Torque_Enable', dict.fromkeys(JOINTS, 1))]
            assert sent[0] == pytest.approx(joint_angle(device.profile['joints']['shoulder_pan'], latest['shoulder_pan']))
    finally:
        # Restore the mock bus before closing and releasing any owned torque.
        monkeypatch.setattr(bus, 'sync_read', reads)
        monkeypatch.setattr(bus, 'sync_write', writes)
        if bus.torque:
            bus.torque = 0
        device.close()


def test_promotion_queue_overflow_does_not_interrupt_basic_recording(tmp_path, monkeypatch):
    from robot_learning_workbench.data import video
    from robot_learning_workbench.data.real_evaluation import RealEvaluationRecording
    from robot_learning_workbench.data.native import load_catalog
    from robot_learning_workbench.data.curation import real_eval_export_candidates
    record = RealEvaluationRecording(NS(output_path=tmp_path/'run', effective_settings={'execution': {}}))
    original = video.AsyncVideoWriter.offer
    monkeypatch.setattr(video.AsyncVideoWriter, 'offer',
                        lambda self, image: False if self.codec == 'libx264rgb' else original(self, image))
    images = {k: np.zeros((480, 640, 3), np.uint8) for k in ('side', 'wrist')}
    try:
        record.offer_policy_rgb(images)
        record.add(dict(timestamp_ns=1, q_measured=[0.]*6, policy_action_model_rad=[.2]*6,
                        policy_observation_model_rad=[.1]*6, command_sent=True, encoded_follower_target_rad=[.1]*6),
                   images)
        assert record.commit_episode(dict(mode='execute', status='EXECUTION_COMPLETED')) == 1
    finally:
        record.close()
    catalog = load_catalog(record.plan.output_path)
    assert set(catalog.episodes[0].media) == {'side', 'wrist'}
    assert real_eval_export_candidates(catalog.root)['episodes'][0]['reason'] == 'Corrected RGB queue full'


def test_alternating_camera_and_feedback_skips_share_one_control_deadline(monkeypatch):
    from robot_learning_workbench.robot import live
    from robot_learning_workbench.learning import policy

    session = live._LiveSession.__new__(live._LiveSession)
    session.base = True
    session.policy = session.pre = session.post = None
    session.camera_streak = session.expiry_streak = 0
    session.last_goal_dispatch = 10.
    session.round_skips, session.skip_counts = {}, {}
    session.report = {'arm_commands': 1}
    stopped = []
    session.stop_actuation = lambda: stopped.append(True)
    monkeypatch.setattr(policy, 'reset_inference', lambda *_: None)
    monkeypatch.setattr(live, 'time', NS(monotonic=lambda: now, monotonic_ns=lambda: round(now * 1e9)))
    error = ValueError('stale')
    error.diagnostic = dict(reason='stale')
    for now, stage in [(10.03, 'L03'), (10.09, 'L08'), (10.15, 'L03')]:
        session._skip(stage, error, now, 1, 3)
    assert not stopped
    assert session.resume_after_ns == 10_090_000_000  # Ignore images taken before the rejected command.
    now = 10.201
    with pytest.raises(TimeoutError):
        session._skip('L08', error, now, 1, 3)
    assert stopped == [True]
    assert session.report['failure_diagnostic']['control_gap_ms'] > 200
    assert session.report['failure_diagnostic']['stop_trigger'] == 'K21'
    assert session.report['failure_diagnostic']['consecutive_skips'] == 1
    now = 11.
    session.last_goal_dispatch = 10.91
    with pytest.raises(TimeoutError, match='consecutive_skips'):
        session._skip('L06', error, now, 2, 2)
    assert session.report['failure_diagnostic']['remaining_control_ms'] == pytest.approx(110.)
    assert session.report['failure_diagnostic']['stage'] == 'L06'
