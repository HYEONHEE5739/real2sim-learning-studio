"""Recorded motion hints ported from the original Curation scan/outlier rules.

Idle: EEF speed <2mm/s; command idle: every joint <1 degree/s.
Jitter: RMS commanded angular acceleration. Relative flags use median+3*MAD
with the original spread floor and at least five comparable Episodes.
Revision thresholds use the original Dataset so excluding peers does not relabel
unchanged Episodes. Trimmed metrics are still measured over the selected range.
These hints never change recorded success, include/exclude, or split assignments.
"""
from contextlib import ExitStack, closing, nullcontext
import numpy as np
from .curation import _parent
from .episode_arrays import episode_chunks as _chunks, field_semantics as _field_semantics
from .native import episode_group, task_object_ids


def _command_idle(velocity):
    return np.max(np.abs(velocity), axis=1) < np.deg2rad(1)


def initial_positions(catalog,ep,*,object_ids=None,group=None):
    """Object positions at the original Episode start, never the Trim start."""
    if ep.format!='isaac_hdf5':return ep.metadata.get('initial_objects',{})
    recording=catalog.execution.get('recording',{})
    if recording.get('pose_frame')!='robot_base'or recording.get('units')!='m_rad_s':return{}
    result={};names=task_object_ids(catalog.execution) if object_ids is None else object_ids
    with episode_group(ep) if group is None else nullcontext(group) as opened:
        objects=opened.get('obs/datagen_info/object_pose',{})
        for name in names:
            if name not in objects:continue
            pose=np.asarray(objects[name][0])
            if pose.shape==(4,4)and np.isfinite(pose).all():result[name]=pose[:3,3].tolist()
    return result


def episode_quality(catalog,ep,official):
    native=ep.format=='isaac_hdf5';clock='obs/timestamp'if native else'timestamp';target='joint_targets'if native else'action'
    names=task_object_ids(catalog.execution);pick=names[0]if len(names)==1 else None
    result=dict(flags=[],flag_details=[],duration=None,stop_fraction=None,command_stop_fraction=None,jitter=None,gripper_jitter=None,target_movement_m=None,lift_height_m=None,
        target_object_id=pick,target_objects=list(names),target_metric_status='NO_TASK_OBJECT'if not names else'MULTIPLE_TASK_OBJECTS'if len(names)>1 else'NOT_RECORDED')
    with ExitStack()as stack:
        group=stack.enter_context(episode_group(ep))
        if native and catalog.execution.get('stage') == 'annotation':
            from .recording import generation_issue
            signal = group.get('obs/datagen_info/subtask_term_signals/grasp', ())
            if issue := generation_issue(ep, signal):
                result['flags'].append('Datagen · ' + issue[1])
        result['initial_objects']=initial_positions(catalog,ep,group=group)
        recording=catalog.execution.get('recording',{})
        metric_poses=recording.get('pose_frame')=='robot_base'and recording.get('units')=='m_rad_s'
        if _field_semantics(catalog,target)['unit']!='rad':result['reason']='관절 단위 근거 없음';return result
        def chunks(name):
            return stack.enter_context(closing(_chunks((ep,), name, 2048, official, group=group)))
        eef_key='obs/datagen_info/eef_pose/tool0'
        eef=chunks(eef_key) if group is not None and metric_poses and eef_key in group else None
        object_key='obs/datagen_info/object_pose/'+str(pick)
        objects=chunks(object_key) if pick is not None and group is not None and metric_poses and object_key in group else None
        if objects is not None:result['target_metric_status']='AVAILABLE'
        last_t=last_q=last_v=last_ee=last_obj=None;first=None;last=None;idle=cmd_idle=count=acc_count=0;accsum=np.zeros(6);movement=0.;initial_z=top_z=None
        for values,times in zip(chunks(target), chunks(clock)):
            times=np.asarray(times).reshape(-1);values=np.asarray(values)
            if values.shape!=(len(times),6)or not np.isfinite(times).all()or not np.isfinite(values).all():raise ValueError('Invalid aligned motion quality data')
            ee=next(eef)[:,:3,3]if eef is not None else None;obj=next(objects)[:,:3,3]if objects is not None else None
            if obj is not None and(obj.shape!=(len(times),3)or not np.isfinite(obj).all()):raise ValueError('Invalid recorded Task Object positions')
            if first is None:
                first=float(times[0])
            # Include the final sample of the previous block so a block edge
            # contributes the same velocity and acceleration as any frame.
            time_dtype=times.dtype if times.dtype.kind == 'f' else np.float64
            clock_values=times.astype(time_dtype, copy=False)
            dt=np.diff(clock_values) if last_t is None else np.diff(
                clock_values, prepend=np.asarray(last_t, dtype=time_dtype))
            if np.any(dt<=0):raise ValueError('Non-increasing recorded timestamps')
            deltas=np.diff(values, axis=0) if last_q is None else np.diff(values, axis=0, prepend=last_q[None])
            v=deltas/dt.astype(values.dtype if values.dtype.kind=='f' else np.float64)[:,None]
            if len(v):
                cmd_idle+=int(_command_idle(v).sum());count+=len(v)
                velocity_diff=np.diff(v, axis=0) if last_v is None else np.diff(v, axis=0, prepend=last_v[None])
                accel_dt=dt[-len(velocity_diff):] if len(velocity_diff) else dt[:0]
                accsum+=np.square(velocity_diff/accel_dt.astype(v.dtype)[:,None]).sum(axis=0, dtype=np.float64)
                acc_count+=len(velocity_diff)
                last_v=v[-1]
            if ee is not None:
                eef_diff=np.diff(ee, axis=0) if last_ee is None else np.diff(ee, axis=0, prepend=last_ee[None])
                distances=np.linalg.norm(eef_diff, axis=1)
                idle+=int((distances/dt.astype(distances.dtype)<.002).sum())
                last_ee=ee[-1]
            if obj is not None:
                if initial_z is None:initial_z=top_z=float(obj[0,2])
                top_z=max(top_z,float(obj[:,2].max()))
                object_diff=np.diff(obj, axis=0) if last_obj is None else np.diff(obj, axis=0, prepend=last_obj[None])
                movement+=float(np.linalg.norm(object_diff, axis=1).sum(dtype=np.float64))
                last_obj=obj[-1]
            last_t=last=float(times[-1]);last_q=values[-1]
        step=(last-first)/count if count else 0.
        result.update(duration=(last-first+step)if first is not None else 0.,command_stop_fraction=float(cmd_idle/count)if count else None,
                      stop_fraction=float(idle/count)if eef is not None and count else None,
                      jitter=float(np.sqrt(accsum[:5].mean()/acc_count))if acc_count else None,gripper_jitter=float(np.sqrt(accsum[5]/acc_count))if acc_count else None,
                      target_movement_m=movement if obj is not None else None,lift_height_m=top_z-initial_z if initial_z is not None else None)
    return result


def _quality_row(catalog,ep,official):
    try:return episode_quality(catalog,ep,official)
    except (ValueError,KeyError,OSError)as error:return dict(flags=[],flag_details=[],initial_objects={},reason=str(error))


def motion_quality(catalog):
    original=catalog
    while original.kind=='curated':original=_parent(original)
    official={};by_id={ep.selection_id or ep.episode_id:ep for ep in original.episodes}
    reference={name:_quality_row(original,ep,official)for name,ep in by_id.items()}
    rows={}
    for ep in catalog.episodes:
        name=ep.selection_id or ep.episode_id;full=by_id[name]
        same_range=ep.start==full.start and (ep.stop or ep.num_frames)==(full.stop or full.num_frames)
        rows[name]=reference[name]if same_range else _quality_row(catalog,ep,official)
    for metric,low,high in [('duration','짧은 시간','긴 시간'),('stop_fraction',None,'EE 정지 비율 높음'),('command_stop_fraction',None,'정지 명령 많음'),('jitter',None,'명령 Jitter 높음')]:
        valid=[r for r in reference.values()if r.get(metric)is not None and np.isfinite(r[metric])]
        if len(valid)<5:continue
        values=np.array([r[metric]for r in valid]);median=float(np.median(values));spread=max(float(1.4826*np.median(abs(values-median))),abs(median)*.1,1e-6)
        for row in rows.values():
            value=row.get(metric)
            if value is None or not np.isfinite(value):continue
            label=high if value>median+3*spread else low if low and value<median-3*spread else None
            if label:
                row['flags'].append(label);row['flag_details'].append(dict(label=label,metric=metric,value=value,median=median,threshold=median+3*spread if label==high else median-3*spread,group_size=len(valid)))
    return rows
