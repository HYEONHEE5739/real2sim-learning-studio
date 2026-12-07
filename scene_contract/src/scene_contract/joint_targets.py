"""Finite SO-101 targets in model radians and representable joint limits."""
import numpy as np

from .so101 import JOINTS


class TargetRejected(ValueError):
    code='COMMAND_TARGET_REJECTED'
    effect='not_applied'
    def __init__(self,reason,diagnostics):
        super().__init__(reason);self.diagnostics=diagnostics
        self.issues=({'field':'joint_target','reason':reason,'source':diagnostics},)


def checked_target(target,*,limits,applied_dtype,joint_order=JOINTS,units='model_rad',diagnostics=None):
    """Finite position targets saturate to dtype-representable INWARD limits.

    NumPy1.26 nextafter: https://numpy.org/doc/1.26/reference/generated/numpy.nextafter.html
    Saturation never extends model limits or repairs invalid units/identity/input.
    """
    original=np.asarray(target);bounds=np.asarray(limits,dtype=np.float64);dtype=np.dtype(applied_dtype)
    info={'original_action':original.tolist() if original.dtype.kind in 'fiu' and np.isfinite(original).all() else repr(target),
          'original_dtype':str(original.dtype),'applied_dtype':str(dtype),'joint_order':list(JOINTS),
          'units':'model_rad','command_applied':False,'violations':[]}
    if tuple(joint_order)!=JOINTS or units!='model_rad':raise TargetRejected('Expected declared SO101 order and model_rad units',info)
    if original.shape!=(6,) or original.dtype.kind not in 'fiu' or not np.isfinite(original).all():
        raise TargetRejected('Expected finite six-joint model-radian command',info)
    if bounds.shape!=(6,2) or not np.isfinite(bounds).all() or np.any(bounds[:,0]>bounds[:,1]) or dtype not in (np.dtype('float32'),np.dtype('float64')):
        raise TargetRejected('Invalid finite model/engine/motor command bounds or payload dtype',info)
    with np.errstate(over='ignore'):
        low=bounds[:,0].astype(dtype);high=bounds[:,1].astype(dtype)
    low=np.where(low.astype(np.float64)<bounds[:,0],np.nextafter(low,dtype.type(np.inf)),low)
    high=np.where(high.astype(np.float64)>bounds[:,1],np.nextafter(high,dtype.type(-np.inf)),high)
    if not np.isfinite(low).all() or not np.isfinite(high).all() or np.any(low>high):
        raise TargetRejected('No finite native payload inside approved limits',info)
    request=original.astype(np.float64)
    mask=(request<low.astype(np.float64))|(request>high.astype(np.float64))
    payload=np.minimum(np.maximum(request,low.astype(np.float64)),high.astype(np.float64)).astype(dtype)
    if not np.isfinite(payload).all() or np.any(payload.astype(np.float64)<bounds[:,0]) or np.any(payload.astype(np.float64)>bounds[:,1]):
        raise TargetRejected('Final payload outside original limits',info)
    info.update(policy='position_saturation_inward_v1',safe_limits_rad=np.stack([low,high],axis=1).astype(np.float64).tolist(),
                applied_target=payload.tolist(),saturation_mask=mask.tolist(),saturated_joints=[JOINTS[i] for i in np.flatnonzero(mask)],
                delta_rad=(payload.astype(np.float64)-request).tolist())
    if diagnostics is not None:diagnostics.update(info)
    return payload.copy()
