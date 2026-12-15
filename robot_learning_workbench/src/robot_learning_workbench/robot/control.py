"""Integer encoder goals and explicit model/Teleop targets; no engine or bus writes."""
import numpy as np
from collections.abc import Mapping,Sequence
from typing import TYPE_CHECKING
from scene_contract.joint_targets import TargetRejected as TargetRejected, checked_target as checked_target
from .calibration import JOINTS,values
if TYPE_CHECKING:
    from .devices import Follower


def command_target(measured, *, leader_mapper, follower, model_bounds, engine_bounds=None):
    """Bound a measured Leader pose in radians using the Follower's own calibration."""
    requested = values(measured)
    if leader_mapper.profile['urdf_sha256'] != follower.precision_mapper.profile['urdf_sha256']: raise ValueError('Leader/Follower model mismatch')
    return encode_model_target([requested[n] for n in JOINTS],follower=follower,model_bounds=model_bounds,engine_bounds=engine_bounds)


def encode_model_target(requested: Sequence[float]|np.ndarray, *, follower: 'Follower', model_bounds: Mapping[str,Sequence[float]], engine_bounds: np.ndarray|None=None, joint_order: Sequence[str]=JOINTS, units: str='model_rad') -> tuple[np.ndarray,dict,dict]:
    """Shared pure preflight for model targets; never connect, activate or send."""
    mapper=follower.precision_mapper
    bounds=np.array([model_bounds[n] for n in JOINTS],dtype=float)
    if bounds.shape!=(6,2) or not np.isfinite(bounds).all(): raise ValueError('Expected finite model bounds')
    if engine_bounds is not None:
        engine=np.asarray(engine_bounds,dtype=float)
        if engine.shape!=(6,2) or not np.isfinite(engine).all(): raise ValueError('Expected finite engine bounds')
        bounds[:,0]=np.maximum(bounds[:,0],engine[:,0]);bounds[:,1]=np.minimum(bounds[:,1],engine[:,1])
    if np.any(bounds[:,0]>bounds[:,1]): raise ValueError('No common model/engine/motor range')
    motor_bounds=mapper.command_limits(dict(zip(JOINTS,bounds.tolist())))
    bounds=np.array([motor_bounds[n] for n in JOINTS])
    saturation={};goal=checked_target(requested,limits=bounds,applied_dtype=np.float64,joint_order=joint_order,units=units,diagnostics=saturation)
    diagnostics={'requested_model_rad':dict(zip(JOINTS,np.asarray(requested).tolist())),'bounds_rad':bounds.tolist(),'hardware_measured':False,'saturation':saturation}
    try:
        command, actual = follower.encode_goal(dict(zip(JOINTS, goal.tolist())))
        q = np.array([actual[n] for n in JOINTS])
        if np.any(q<bounds[:,0]) or np.any(q>bounds[:,1]):raise ValueError('Encoded motor target outside approved bounds')
    except Exception as error:
        error.command_preflight={**diagnostics,'encoding_possible':False,'reason':str(error)}
        raise
    return q,command,{**diagnostics,'encoded_model_rad':actual,'encoding_possible':True}
