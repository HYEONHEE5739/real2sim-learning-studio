"""Mimic numerics contracts and regressions."""

import copy
import json
import numpy as np
import pytest
import torch

from pathlib import Path
from robot_learning_workbench.generation import mimic
from robot_learning_workbench.robot.calibration import JOINTS


# Datagen ik

ROOT=Path(__file__).resolve().parents[2]

def model_input():
    from scene_contract.package import load_scene
    info=json.loads((ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text())
    scene=load_scene(Path(info['package_root'])/'scene.json')
    row=next(r for r in scene.calibration['records'].values() if r['algorithm_id']=='precision_bound_residual')
    path=next(scene.root/f.path for f in scene.files if f.sha256==row['execution_model_sha256'] and f.path.endswith('.urdf'))
    return path,row['execution_model_sha256']

def test_dls_same_pose_and_identity():
    path,sha=model_input();kin=mimic.bind_kinematics(path,model_sha256=sha,joint_order=JOINTS)
    measured=np.zeros(6);goal=kin.forward_kinematics(measured[:5])
    result=mimic.solve_dls(kin,goal,measured,measured,0.,model_sha256=sha,joint_order=JOINTS,frame='robot_base',units='m_rad')
    assert np.array_equal(result.command,measured)
    assert result.diagnostics['converged'] and not result.diagnostics['command_applied']
    assert result.diagnostics['native_result']['iterations']==1
    assert result.identity['solver']=='pinocchio_dls'

@pytest.mark.parametrize('delta,valid',[(np.nextafter(.5,0),True),(.5,True),(np.nextafter(.5,1),False)])
def test_jump_uses_previous_applied_not_measured(delta,valid):
    limits=np.tile([-2.,2.],(6,1));arm=np.array([delta,0,0,0,0.])
    command,reason=mimic.best_effort_candidate(arm,0.,np.zeros(6),limits)
    assert (command is not None)==valid
    assert reason==('' if valid else 'candidate_jump')

@pytest.mark.parametrize('candidate,reason',[(np.zeros(4),'candidate_shape'),(np.array([np.nan,0,0,0,0]),'candidate_nonfinite'),(np.array([3.,0,0,0,0]),'joint_limit_violation')])
def test_invalid_candidates_never_hold_or_clip(candidate,reason):
    command,actual=mimic.best_effort_candidate(candidate,0.,np.zeros(6),np.tile([-2.,2.],(6,1)))
    assert command is None and actual==reason

def test_model_frame_joint_units_rejected():
    path,sha=model_input()
    with pytest.raises(ValueError):mimic.bind_kinematics(path,model_sha256='0'*64,joint_order=JOINTS)
    with pytest.raises(ValueError):mimic.bind_kinematics(path,model_sha256=sha,joint_order=tuple(reversed(JOINTS)))
    kin=mimic.bind_kinematics(path,model_sha256=sha,joint_order=JOINTS)
    for override in ({'frame':'world'},{'units':'degrees'},{'model_sha256':'0'*64},{'joint_order':tuple(reversed(JOINTS))}):
        args=dict(model_sha256=sha,joint_order=JOINTS,frame='robot_base',units='m_rad');args.update(override)
        with pytest.raises(ValueError):mimic.solve_dls(kin,np.eye(4),np.zeros(6),np.zeros(6),0.,**args)

def test_solver_invalid_candidate_is_structured_attempt_failure():
    path,sha=model_input();kin=mimic.bind_kinematics(path,model_sha256=sha,joint_order=JOINTS)
    q=np.zeros(6);previous=q.copy();previous[0]=.51
    with pytest.raises(mimic.IKFailure) as error:
        mimic.solve_dls(kin,kin.forward_kinematics(q[:5]),q,previous,0.,model_sha256=sha,joint_order=JOINTS,frame='robot_base',units='m_rad')
    assert error.value.diagnostics['failure_reason']=='candidate_jump'
    assert not error.value.diagnostics['command_applied']
    assert np.array_equal(previous,np.array([.51,0,0,0,0,0]))

def test_valid_unconverged_candidate_is_eligible_not_applied(monkeypatch):
    path,sha=model_input();kin=mimic.bind_kinematics(path,model_sha256=sha,joint_order=JOINTS)
    q=np.zeros(6);goal=kin.forward_kinematics(q[:5]);goal[0,3]+=1.
    monkeypatch.setattr(kin,'inverse_kinematics',lambda *args,**kwargs:(np.zeros(5),False,{'iterations':200}))
    result=mimic.solve_dls(kin,goal,q,q,0.,model_sha256=sha,joint_order=JOINTS,frame='robot_base',units='m_rad')
    assert result.command is not None and not result.diagnostics['common_pose_passed']
    assert not result.diagnostics['command_applied'] and not result.diagnostics['converged']

@pytest.mark.parametrize('offset,valid',[(np.nextafter(1e-7,0),True),(1e-7,True),(np.nextafter(1e-7,1),False)])
def test_best_effort_limit_epsilon_is_not_engine_clipping(offset,valid):
    bounds=np.tile([0.,2.],(6,1));candidate=np.array([-offset,0,0,0,0.])
    result,reason=mimic.best_effort_candidate(candidate,0.,np.zeros(6),bounds)
    assert (result is not None)==valid
    if valid:assert result[0]==-offset
    else:assert reason=='joint_limit_violation'

def test_actual_dls_unreachable_target_keeps_valid_best_effort_candidate():
    path,sha=model_input();kin=mimic.bind_kinematics(path,model_sha256=sha,joint_order=JOINTS)
    measured=np.zeros(6);target=kin.forward_kinematics(measured[:5]);target[0,3]+=2.
    arm,converged,_=kin.inverse_kinematics(measured[:5],target,**mimic.DLS_PARAMETERS)
    assert not converged
    previous=np.r_[arm,0.]
    result=mimic.solve_dls(kin,target,measured,previous,0.,model_sha256=sha,joint_order=JOINTS,frame='robot_base',units='m_rad')
    np.testing.assert_array_equal(result.command[:5],arm)
    assert result.diagnostics['candidate_valid'] and not result.diagnostics['converged']
    assert not result.diagnostics['common_pose_passed'] and not result.diagnostics['command_applied']
    np.testing.assert_array_equal(result.diagnostics['measured_joint_rad'],measured)

def test_bound_dls_identity_is_required_unchanged_for_native_continuation(tmp_path):
    import copy
    from robot_learning_workbench.data.native import NativeRun,resume_to,DataError
    from test_native_dataset import execution
    path,sha=model_input();kin=mimic.bind_kinematics(path,model_sha256=sha,joint_order=JOINTS)
    config=execution();config['ik']=kin.identity
    with NativeRun(tmp_path/'original',config) as owner:
        segment=owner.segment('failed-attempt');claim=owner.claim_attempt(segment)
        segment.record_attempt(claim,status='ik_failure',diagnostics={'fixture':'invalid candidate; no completed Episode fabricated'});segment.commit()
    same=resume_to(tmp_path/'original',tmp_path/'same',config);same.close()
    for key,value in [('solver','scipy_ls'),('policy','strict'),('code_sha256','0'*64),('seed_reference','previous_command')]:
        changed=copy.deepcopy(config);changed['ik'][key]=value
        with pytest.raises(DataError) as error:resume_to(tmp_path/'original',tmp_path/key,changed)
        assert error.value.code=='RESUME_INCOMPATIBLE' and not (tmp_path/key).exists()

def test_nonnumeric_solver_candidate_is_diagnostic_failure_not_fk_error(monkeypatch):
    path,sha=model_input();kin=mimic.bind_kinematics(path,model_sha256=sha,joint_order=JOINTS)
    q=np.zeros(6);goal=kin.forward_kinematics(q[:5])
    monkeypatch.setattr(kin,'inverse_kinematics',lambda *a,**k:(np.array(['bad']*5),False,{'iterations':1,'position_error':float('inf')}))
    with pytest.raises(mimic.IKFailure) as error:
        mimic.solve_dls(kin,goal,q,q,0.,model_sha256=sha,joint_order=JOINTS,frame='robot_base',units='m_rad')
    assert error.value.diagnostics['failure_reason']=='candidate_nonfinite'
    json.dumps(error.value.diagnostics,allow_nan=False)

def test_native_ik_array_names_dtype_and_units_match_b02():
    path,sha=model_input();kin=mimic.bind_kinematics(path,model_sha256=sha,joint_order=JOINTS);q=np.zeros(6)
    result=mimic.solve_dls(kin,kin.forward_kinematics(q[:5]),q,q,0.,model_sha256=sha,joint_order=JOINTS,frame='robot_base',units='m_rad')
    row=mimic.ik_record(result,.01,applied=True)
    assert row['ik_duration_ms']==10. and row['ik_iterations_or_evaluations']==1
    assert row['ik_position_error_mm']==result.diagnostics['position_error_m']*1000
    assert row['ik_orientation_error_deg']==np.degrees(result.diagnostics['rotation_error_rad'])
    assert np.asarray(row['ik_iterations_or_evaluations']).dtype==np.int64
    assert np.asarray(row['ik_converged']).dtype==np.bool_
    assert np.asarray(row['candidate_joint_rad']).dtype==np.float64
    assert row['command_applied'] and not result.diagnostics['command_applied']

def test_dls_iterations_do_not_resolve_fixed_joint_names(monkeypatch):
    path, sha = model_input()
    kin = mimic.bind_kinematics(path, model_sha256=sha, joint_order=JOINTS)
    seed = np.zeros(5)
    target = kin.forward_kinematics(np.array([0.25, -0.27, 0.18, -0.23, 0.37]))
    expected = kin.inverse_kinematics(seed, target, orientation_weight=0.2)
    assert expected[2]['iterations'] > 1

    def unexpected(*_):
        pytest.fail('IK iterations must not look up fixed joint names')

    monkeypatch.setattr(type(kin.model), 'getJointId', unexpected)
    actual = kin.inverse_kinematics(seed, target, orientation_weight=0.2)
    np.testing.assert_array_equal(actual[0], expected[0])
    assert actual[1:] == expected[1:]


# Mimic regression

def test_attempt_seed_matches_recorded_v8_and_does_not_change_global_rng():
    from robot_learning_workbench.generation.mimic import attempt_seed
    before=np.random.get_state()
    assert attempt_seed(1047,1)==892243098
    assert np.array_equal(before[1],np.random.get_state()[1])
    for seed,attempt in ((1,0),(1047,20),(2**32-1,2)):
        assert attempt_seed(seed,attempt)==int(np.random.SeedSequence([seed,attempt]).generate_state(1)[0])
    for values in ((-1,1),(1,-1),(True,1),(1,1.2)):
        with pytest.raises(ValueError):attempt_seed(*values)

def test_random_stream_nested_isolation_and_exception_restore():
    from robot_learning_workbench.generation.mimic import RandomStream
    np_before=np.random.get_state();torch_before=torch.random.get_rng_state().clone()
    stream=RandomStream(91)
    with stream.active():
        a=np.random.rand()
        with stream.active():b=torch.rand(3)
    with pytest.raises(RuntimeError):
        with stream.active():
            c=np.random.rand();raise RuntimeError('abort')
    reference=np.random.RandomState(91)
    assert a==reference.rand() and c==reference.rand()
    assert torch.equal(b,torch.rand(3,generator=torch.Generator().manual_seed(91)))
    assert all(np.array_equal(a,b) if isinstance(a,np.ndarray) else a==b for a,b in zip(np_before,np.random.get_state()))
    assert torch.equal(torch_before,torch.random.get_rng_state())

def test_reference_object_transform_keeps_original_multiply_order():
    from robot_learning_workbench.generation.reference.data_generator import transform_source_data_segment_using_object_pose
    from robot_learning_workbench.generation.reference.math import pose_inv
    theta=torch.tensor(.3);a=torch.eye(4);a[:2,:2]=torch.stack([torch.stack([theta.cos(),-theta.sin()]),torch.stack([theta.sin(),theta.cos()])]);a[:3,3]=torch.tensor([.2,-.1,.05])
    old=torch.eye(4);old[:3,3]=torch.tensor([.12,.08,.2]);poses=torch.eye(4).repeat(4,1,1);poses[:,:3,3]=torch.tensor([.03,-.04,.25])
    result=transform_source_data_segment_using_object_pose(a,poses,old)
    torch.testing.assert_close(result,a@(pose_inv(old)@poses),rtol=0,atol=0)

def episode(length=45,grasp=12,offset=0.):
    pose=torch.eye(4).repeat(length,1,1);pose[:,0,3]=torch.arange(length)*.001
    block=torch.eye(4).repeat(length,1,1);block[:,1,3]=offset
    cup=torch.eye(4).repeat(length,1,1);cup[:,0,3]=.2
    signal=torch.zeros(length,1,dtype=torch.uint8);signal[grasp:]=1
    return {'actions':torch.zeros(length,7,dtype=torch.float64),'obs':{'datagen_info':{'eef_pose':{'tool0':pose.clone()},'target_eef_pose':{'tool0':pose.clone()},'object_pose':{'block':block,'cup':cup},'subtask_term_signals':{'grasp':signal}}}}

def test_source_pool_preserves_explicit_order_dtype_boundary_and_input_bytes():
    from robot_learning_workbench.generation.mimic import source_pool,configuration
    data=episode(grasp=12);before=copy.deepcopy(data)
    pool=source_pool([('demo_10',data),('demo_2',episode(grasp=17))],configuration('block','cup'))
    assert pool.episode_ids==('demo_10','demo_2')
    assert pool.subtask_boundaries=={'tool0':[[(0,13),(13,45)],[(0,18),(18,45)]]}
    assert pool.datagen_infos[0].gripper_action['tool0'].dtype==torch.float32
    assert torch.equal(data['actions'],before['actions']) and data['actions'].dtype==torch.float64
    assert torch.equal(data['obs']['datagen_info']['subtask_term_signals']['grasp'],before['obs']['datagen_info']['subtask_term_signals']['grasp'])
    with pytest.raises(ValueError):source_pool([('same',data),('same',data)],configuration('block','cup'))
    with pytest.raises(ValueError):source_pool([],configuration('block','cup'))

def test_invalid_annotation_is_not_shifted_or_invented_to_make_a_subtask():
    from robot_learning_workbench.generation.mimic import source_pool,configuration
    for mutation in ('missing','all_zero','starts_true','nonbinary','falling','nonfinite','missing_object'):
        data=episode();info=data['obs']['datagen_info']
        if mutation=='missing':del info['subtask_term_signals']['grasp']
        elif mutation=='all_zero':info['subtask_term_signals']['grasp'][:]=0
        elif mutation=='starts_true':info['subtask_term_signals']['grasp'][:]=1
        elif mutation=='nonbinary':info['subtask_term_signals']['grasp'][20]=2
        elif mutation=='falling':info['subtask_term_signals']['grasp'][25]=0
        elif mutation=='nonfinite':info['eef_pose']['tool0'][5,0,0]=float('nan')
        elif mutation=='missing_object':del info['object_pose']['block']
        with pytest.raises(ValueError):source_pool([('demo',data)],configuration('block','cup'))

def test_randomized_offsets_match_reference_draw_order_and_keep_final_end():
    from robot_learning_workbench.generation.mimic import source_pool,configuration,RandomStream,randomize_boundaries
    pool=source_pool([('demo_0',episode()),('demo_1',episode(grasp=14))],configuration('block','cup'))
    stream=RandomStream(892243098);out=randomize_boundaries(pool,stream=stream)['tool0']
    expected=np.array(pool.subtask_boundaries['tool0']);rng=np.random.RandomState(892243098)
    expected[:,0,0]+=rng.randint(0,1,size=2)
    expected[:,0,1]+=rng.randint(0,11,size=2);expected[:,1,0]=expected[:,0,1];expected[:,1,1]+=rng.randint(0,1,size=2)
    np.testing.assert_array_equal(out,expected)
    np.testing.assert_array_equal(stream.numpy[1],rng.get_state()[1])
    assert out[:,-1,1].tolist()==[45,45]

def test_single_arm_subtask_plan_source_selection_interpolation_and_gripper():
    from robot_learning_workbench.generation.mimic import source_pool,configuration,RandomStream,randomize_boundaries,plan_subtask
    pool=source_pool([('demo_0',episode()),('demo_1',episode(offset=.04))],configuration('block','cup'))
    stream=RandomStream(44);boundaries=randomize_boundaries(pool,stream=stream);eef=torch.eye(4);objects={'block':torch.eye(4),'cup':torch.eye(4)}
    grasp=plan_subtask(pool,0,boundaries,eef_pose=eef,object_poses=objects,stream=stream)
    assert grasp.source_index in (0,1) and grasp.source_episode==pool.episode_ids[grasp.source_index]
    assert len(grasp.waypoints)==int(np.diff(boundaries['tool0'][grasp.source_index,0])[0])+6
    before=stream.torch.clone()
    place=plan_subtask(pool,1,boundaries,eef_pose=eef,object_poses=objects,stream=stream,previous=grasp)
    assert place.source_index==grasp.source_index and torch.equal(before,stream.torch)
    assert all(w.pose.shape==(4,4) and w.gripper_action.shape==(1,) and w.noise==0. for w in place.waypoints)
    with pytest.raises(ValueError):plan_subtask(pool,1,boundaries,eef_pose=eef,object_poses=objects,stream=stream)
    with pytest.raises(ValueError):plan_subtask(pool,0,boundaries,eef_pose=eef,object_poses={'block':torch.full((4,4),float('nan'))},stream=stream)

def test_subtask_declarations_reject_unsupported_execution_and_offset_fields():
    from robot_learning_workbench.generation.mimic import Subtask,subtask_configuration
    for task in (Subtask('block',None,(0,1)),Subtask(None,None),Subtask('block',None,nn_k=0),Subtask('block',None,action_noise=.03),Subtask('block',None,first_subtask_start_offset_range=(0,5)),Subtask('block',None,selection_strategy='IK')):
        with pytest.raises(ValueError):subtask_configuration([task])

@pytest.mark.parametrize('selection',['random','nearest_neighbor_object','nearest_neighbor_robot_distance'])
def test_all_v8_selection_strategies_reuse_original_reference_and_order(selection):
    from robot_learning_workbench.generation.mimic import source_pool,Subtask,subtask_configuration,RandomStream,randomize_boundaries,plan_subtask
    tasks=[Subtask('block','grasp',(0,2),selection_strategy=selection,nn_k=2),Subtask('cup',None)]
    pool=source_pool([('demo_10',episode(offset=.3)),('demo_2',episode(offset=.02)),('demo_1',episode(offset=.06))],subtask_configuration(tasks))
    a=RandomStream(99);b=RandomStream(99);first=randomize_boundaries(pool,stream=a);second=randomize_boundaries(pool,stream=b)
    objects={'block':torch.eye(4),'cup':torch.eye(4)}
    p=plan_subtask(pool,0,first,eef_pose=torch.eye(4),object_poses=objects,stream=a)
    q=plan_subtask(pool,0,second,eef_pose=torch.eye(4),object_poses=objects,stream=b)
    assert p.source_index==q.source_index and p.source_episode==('demo_10','demo_2','demo_1')[p.source_index]
    assert torch.equal(a.torch,b.torch)
    assert all(torch.equal(x.pose,y.pose) and torch.equal(x.gripper_action,y.gripper_action) for x,y in zip(p.waypoints,q.waypoints))

def test_invalid_live_plan_ownership_and_boundaries_fail_without_extra_draw():
    from robot_learning_workbench.generation.mimic import source_pool,configuration,RandomStream,randomize_boundaries,plan_subtask
    pool=source_pool([('a',episode())],configuration('block','cup'));stream=RandomStream(10);boundaries=randomize_boundaries(pool,stream=stream)
    before=stream.torch.clone();kwargs=dict(eef_pose=torch.eye(4),object_poses={'block':torch.eye(4)},stream=stream)
    for invalid in ({'tool0':np.array([[[0,999],[999,1000]]])},{'tool0':boundaries['tool0'].astype(float)},{'wrong':boundaries['tool0']}):
        with pytest.raises(ValueError):plan_subtask(pool,0,invalid,**kwargs)
    assert torch.equal(before,stream.torch)

@pytest.mark.parametrize('bad',['bad',None,True])
def test_nonnumeric_source_arrays_fail_at_input_boundary(bad):
    from robot_learning_workbench.generation.mimic import source_pool,configuration
    data=episode();data['obs']['datagen_info']['eef_pose']['tool0']=bad
    with pytest.raises(ValueError):source_pool([('a',data)],configuration('block','cup'))

@pytest.mark.parametrize('grasp_tick', [12, 17])
def test_pre_ik_waypoints_retarget_pose_and_preserve_gripper(grasp_tick):
    from robot_learning_workbench.generation import mimic as m

    record = episode(grasp=grasp_tick, offset=.125)
    info = record['obs']['datagen_info']
    targets = info['target_eef_pose']['tool0']
    targets[:, 2, 3] = .125
    gripper = record['actions'][:, -1:] = torch.arange(45, dtype=torch.float64)[:, None] / 100
    tasks = (m.Subtask('block', 'grasp', num_interpolation_steps=0),
             m.Subtask('cup', None, num_interpolation_steps=0))
    pool = m.source_pool([('demo', record)], m.subtask_configuration(tasks))
    stream = m.RandomStream(19)
    boundaries = m.randomize_boundaries(pool, stream=stream)
    objects = {'block': torch.eye(4), 'cup': torch.eye(4)}
    objects['block'][1, 3] = .375
    objects['cup'][0, 3] = .1

    previous = None
    for index, (start, end) in enumerate(((0, grasp_tick + 1), (grasp_tick + 1, 45))):
        result = m.plan_subtask(pool, index, boundaries, eef_pose=torch.eye(4),
                                object_poses=objects, stream=stream, previous=previous)
        poses, commands = targets[start:end].clone(), gripper[start:end].float()
        if index == 0:
            poses = torch.cat([torch.eye(4)[None], poses])
            poses[:, 1, 3] = .25
            commands = torch.cat([commands[:1], commands])
        else:
            poses[:, 0, 3] -= .1
        assert (result.source_index, result.source_episode, result.boundary) == (0, 'demo', (start, end))
        torch.testing.assert_close(torch.stack([w.pose for w in result.waypoints]), poses, atol=1e-8, rtol=0)
        torch.testing.assert_close(torch.stack([w.gripper_action for w in result.waypoints]), commands, atol=0, rtol=0)
        assert all(w.noise == 0 for w in result.waypoints)
        previous = result


def test_short_successful_demo_reports_offset_limit_without_rewriting_grasp(monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.engines import common

    data = episode(length=100, grasp=92)
    row = SimpleNamespace(episode_id='demo_17', start=0, stop=None, num_frames=100)
    catalog = SimpleNamespace(episodes=[row])
    monkeypatch.setattr(common, 'load_recorded_episode', lambda _: SimpleNamespace(data=data))
    with pytest.raises(ValueError, match=r'demo_17.*grasp=92.*93 \+ 6 < 100'):
        common.load_generation_pool(catalog, mimic.configuration('block', 'cup'))
    assert data['obs']['datagen_info']['subtask_term_signals']['grasp'].sum() == 8
    cfg = mimic.subtask_configuration([mimic.Subtask('block', 'grasp', (0, 6)), mimic.Subtask('cup', None)])
    assert common.load_generation_pool(catalog, cfg).subtask_boundaries['tool0'][0][0][1] == 93


def test_generation_preflight_collects_trim_missing_signal_order_and_short_tail(tmp_path):
    import h5py
    from types import SimpleNamespace
    from robot_learning_workbench.data.recording import validate_generation_episodes, validate_source_stream_count
    path = tmp_path / 'demos.h5'
    demos = []
    with h5py.File(path, 'w') as f:
        for name in ('trim', 'missing', 'reverse', 'short', 'valid'):
            row = SimpleNamespace(file=path, key=name, episode_id=name, format='isaac_hdf5',
                                  start=int(name == 'trim'), stop=None, num_frames=30)
            demos.append(row)
            group = f.create_group('data/' + name)
            if name != 'missing':
                values = np.arange(30) >= (26 if name == 'short' else 10)
                if name == 'reverse':
                    values[20] = False
                group['obs/datagen_info/subtask_term_signals/grasp'] = values
    with pytest.raises(ValueError, match=r'trim.*missing.*reverse.*short.*1/5'):
        validate_generation_episodes(SimpleNamespace(episodes=demos))
    validate_generation_episodes(SimpleNamespace(episodes=demos[-1:]))
    with pytest.raises(ValueError, match='0/4'):
        validate_generation_episodes(SimpleNamespace(episodes=demos[:-1]))
    with pytest.raises(ValueError, match='0개'):
        validate_generation_episodes(SimpleNamespace(episodes=[]))
    for live, available, hint in [(True, 0, 'Leader'), (False, 0, '0개'), (False, 2, '2개')]:
        with pytest.raises(ValueError, match=hint):
            validate_source_stream_count(live=live, available=available, requested=3)
    validate_source_stream_count(live=False, available=3, requested=3)


def test_datagen_resume_shortfall_after_exhausted_budget():
    from robot_learning_workbench.attempt_progress import saved_attempt_progress
    from robot_learning_workbench.ui.operations import run_outcome
    rows = [dict(episode_id=str(i), status='success' if i < 37 else 'failure',
                 diagnostics={'env_index': i % 3}) for i in range(80)]
    progress = saved_attempt_progress(rows, dict(stage='datagen', target_successes=50, max_attempts=80))
    outcome = run_outcome(dict(status='completed', attempt_summary=progress))
    assert outcome['goal_reached'] is False
    assert '37/50, 13개 부족' in outcome['goal_message']
    assert progress['summary']['remaining_attempts'] == 0
    assert sum(r['attempts'] for r in progress['per_env']) == 80


def test_recorded_source_inherits_only_the_original_execution_basis():
    from types import SimpleNamespace
    from robot_learning_workbench.engines.common import bind_recorded_streams
    source = SimpleNamespace(identity={'dataset_id': 'source'},
                             execution={'scene_identity': {'revision': 'A'}, 'execution_basis_sha256': 'a'*64})
    replay = dict(scene_identity={'revision': 'A'}, execution_basis_sha256='b'*64)
    bind_recorded_streams(replay, source, 2)
    assert replay['execution_basis_sha256'] == 'a'*64 and replay['episodes'] == 2
    with pytest.raises(ValueError, match='Scene'):
        bind_recorded_streams(dict(scene_identity={'revision': 'B'}), source, 2)
    source.execution.pop('execution_basis_sha256')
    bind_recorded_streams(replay, source, 1)
    assert 'execution_basis_sha256' not in replay
