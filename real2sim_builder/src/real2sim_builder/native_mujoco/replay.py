"""Offline verification of a model-radian Action Trace against a Scene."""
from dataclasses import asdict
import json

import numpy as np

from .control import command_target, step
from .model import ModelConfig, JOINTS, build_model
from .state import read_sample, restore_episode


def replay_action_trace(package, settings, trace, *, checkpoint=None, control_case='recorded_targets'):
    """Replay model-radian commands from a declared initial Native scene."""
    import mujoco
    from scene_contract.so101 import execution_urdf, joint_specs

    if (trace.get('scene_identity')!=asdict(package.identity)
            or trace.get('kinematics') != joint_specs(execution_urdf(package))
            or trace.get('joint_order')!=list(JOINTS)):
        raise ValueError('Action trace Scene, URDF or joint order differs')
    if trace.get('provenance') not in ('fixture','recorded'):
        raise ValueError('Declare the action trace provenance')
    declared=json.loads((package.root/'execution_profiles.json').read_text())
    if not settings or settings!=declared.get('mujoco',{}).get('physics'):
        raise ValueError('Replay requires the verified Native Physics profile')
    if trace.get('initial_q_rad')!=list(settings['initial_joint_rad']):
        raise ValueError('Action trace initial measured q differs from the Native reset')
    samples=trace.get('samples')
    if not isinstance(samples,list) or not 1<=len(samples)<=10000:
        raise ValueError('Replay requires 1–10000 ordered command samples')
    model,binding=build_model(package,ModelConfig(**settings))
    data=mujoco.MjData(model)
    dt=float(model.opt.timestep)*binding.decimation
    times=np.asarray([row['time_s'] for row in samples],float)
    if not np.isfinite(times).all() or not np.allclose(times,np.arange(len(times))*dt,rtol=0,atol=1e-6):
        raise ValueError('Action clock must state command times relative to reset in Native control intervals')

    targets=[command_target(row['target_rad'],binding) for row in samples]
    if control_case=='held_initial_targets':
        targets=[command_target(trace['initial_q_rad'],binding)]*len(samples)
    elif control_case=='open_gripper':
        opening=trace.get('gripper_open_rad')
        if type(opening) not in (int,float) or not np.isfinite(opening):
            raise ValueError('Provide the evidenced open gripper model angle for the control case')
        finger=JOINTS.index('gripper')
        for index,target in enumerate(targets):
            target=target.copy()
            target[finger]=opening
            targets[index]=command_target(target,binding)
    elif control_case!='recorded_targets':
        raise ValueError('Unknown action control case')
    contact_object=trace.get('contact_object')
    if contact_object is not None and contact_object not in binding.dynamic_objects:
        raise ValueError('Contact Object must be dynamic in this Native Physics profile')
    measured=[]
    observed_positions=[]
    for row in samples:
        q=row.get('q_measured_after_rad')
        if q is not None:
            q=np.asarray(q,float)
            if q.shape!=(len(JOINTS),) or not np.isfinite(q).all():
                raise ValueError('Expected a finite post-command measured q vector')
        measured.append(q)
        positions={}
        for name,position in row.get('object_positions_robot_base_m',{}).items():
            point=np.asarray(position,float)
            if name not in binding.dynamic_objects or point.shape!=(3,) or not np.isfinite(point).all():
                raise ValueError('Observed Object track needs a finite position of a dynamic Object in Robot Base')
            positions[name]=point
        observed_positions.append(positions)
    restore_episode(model,data,binding,None)
    initial=read_sample(model,data,binding,'episode_start',0)
    records=[]
    for index,target in enumerate(targets):
        if checkpoint:
            checkpoint()
        step(model,data,binding,target)
        sample=read_sample(model,data,binding,'post_step',index,object_id=contact_object)
        q=sample['joint_positions']
        contacts=set()
        for contact in data.contact[:data.ncon]:
            if contact.dist<=0:
                names=tuple(sorted(model.body(int(model.geom_bodyid[gid])).name for gid in (contact.geom1,contact.geom2)))
                contacts.add(names)
        records.append({'command_time_s':float(times[index]),'post_step_time_s':float(data.time),
            'target_rad':target.tolist(),'q_sim_rad':q.tolist(),
            'robot_q_error_rad':float(np.linalg.norm(q-measured[index])) if measured[index] is not None else None,
            'gripper_contacts':sample.get('contacts'),
            'object_position_error_m':{name:float(np.linalg.norm(sample['object_poses'][name][:3,3]-point))
                                       for name,point in observed_positions[index].items()},
            'object_poses_robot_base':{name:sample['object_poses'][name].tolist() for name in binding.dynamic_objects},
            'contact_body_pairs':[list(pair) for pair in sorted(contacts)]})
    return {'status':'STEPPED','mode':'action_replay','engine':'mujoco','provenance':trace['provenance'],
            'control_case':control_case,
            'scene_identity':asdict(package.identity),'control_dt_s':dt,
            'physics_steps':len(records)*binding.decimation,'records':records,
            'initial_object_poses_robot_base':{name:initial['object_poses'][name].tolist() for name in binding.dynamic_objects},
            'physical_verified':False,'task_status':'NOT_TESTED'}
