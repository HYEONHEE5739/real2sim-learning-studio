"""Read recorded HDF5 or LeRobot numeric rows without changing dtype or phase."""
from contextlib import nullcontext

from .control_contract import control_contract
from .io_primitives import DataError
from .native import episode_group


def field_semantics(catalog,name):
    recording=catalog.execution.get('recording',{});unit=None;phase=None;frame=None
    contract=(catalog.metadata or {}).get('control_contract')
    if catalog.episodes and catalog.episodes[0].format=='lerobot':
        contract=control_contract(catalog)
    if name in ('joint_targets','obs/policy/joint_pos','commands/applied_joint_rad','commands/requested_joint_rad','commands/saturation_delta_rad','states/joint_pos','observation.state','action'):
        unit='rad' if recording.get('units') in ('m_rad_s','model_rad') or contract else 'unknown'
        phase='post_step' if name.startswith('states/') else 'pre_step' if name in ('obs/policy/joint_pos','observation.state') else 'command_for_step_t'
        if name == 'joint_targets' and recording.get('joint_targets_role') == 'policy_preview':
            phase = 'policy_output_not_applied'
    elif name in ('obs/policy/joint_vel','states/joint_vel'):unit='rad/s' if recording.get('units') in ('m_rad_s','model_rad') else 'unknown';phase='pre_step' if name.startswith('obs/') else 'post_step'
    elif name.startswith(('obs/events/','states/grasp','states/placement','states/finger_contact')):unit='bool';phase='pre_step' if name.startswith('obs/') else 'post_step'
    elif name=='states/contact_force_w':unit='N';phase='post_step';frame='world'
    elif name in ('obs/timestamp','action_timestamp','timestamp','source.timestamp'):unit='s';phase='recorded_clock'
    else:raise DataError('CURATION_FIELD_UNSUPPORTED',name,'Explicit supported observation/action/event field required; no inferred unit/frame')
    joints=(recording.get('joint_order') or (contract or {}).get('joint_order')) if name in ('joint_targets','obs/policy/joint_pos','commands/applied_joint_rad','commands/requested_joint_rad','commands/saturation_delta_rad','states/joint_pos','observation.state','action','obs/policy/joint_vel','states/joint_vel') else None
    return dict(unit=unit,phase=phase,frame=frame,joint_order=joints)


def episode_chunks(episodes,name,size,official,*,group=None):
    """Bounded HDF5 hyperslabs or official HF row slices, preserving raw dtype.

    https://docs.h5py.org/en/stable/high/dataset.html#reading-writing-data
    """
    import numpy as np
    for ep in episodes:
        stop=ep.num_frames if ep.stop is None else ep.stop
        if ep.format=='isaac_hdf5':
            with episode_group(ep) if group is None else nullcontext(group) as opened:
                if name not in opened:raise DataError('CURATION_FIELD_MISSING',name,'Field not recorded in '+ep.episode_id)
                data=opened[name]
                if not data.shape or data.shape[0]!=ep.num_frames:raise DataError('CURATION_INVALID',name,'Not an aligned time-series field')
                for start in range(ep.start,stop,size):yield data[start:min(start+size,stop)]
        else:
            if ep.source_root not in official:
                from lerobot.datasets.lerobot_dataset import LeRobotDataset
                official[ep.source_root]=LeRobotDataset('workbench/native',root=ep.source_root,video_backend='pyav')
            ds=official[ep.source_root]
            if name not in ds.features or ds.features[name]['dtype'] in ('video','image','string'):raise DataError('CURATION_FIELD_MISSING',name,'Numeric official feature required')
            offset=ep.metadata['dataset_from_index'];data=ds.hf_dataset.with_format(None)
            for start in range(ep.start,stop,size):yield np.asarray(data[offset+start:offset+min(start+size,stop)][name],dtype=ds.features[name]['dtype'])
