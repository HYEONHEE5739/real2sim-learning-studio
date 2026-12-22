"""Native measured-q/FK projection without physics steps, used by Real/Sim."""
from .scene_render import NativeRenderer
from .calibration import JOINTS


class PoseRenderer(NativeRenderer):
    state_application='native_measured_joint_state'

    def configure_device_sync(self, path, enabled):
        from scene_contract.transforms import resolve_transform
        from .calibration import execution_urdf, mujoco_dynamics_urdf
        from .effective_profile import DeviceJointAdapter, device_side_projection, load_device_profile

        package = self.view.package
        record = load_device_profile(path)
        base = resolve_transform(package.scene['frames'], source='robot_base', target='world')
        nominal=execution_urdf(package)
        urdf=mujoco_dynamics_urdf(package) if self.view.engine=='mujoco' else nominal
        adapter = DeviceJointAdapter(record,urdf,base,self.view.mapping,gravity_reference=nominal)
        if grid := device_side_projection(record):
            if self.projection['side']['resolution'] != grid['resolution']:
                raise ValueError('Device Side calibration resolution differs from the Scene camera')
            self.rectification['side'] = grid
            self._rectified_projection = None
        self.device_sync = adapter
        self.device_sync_enabled = enabled
        return record['profile_name']

    def _advance(self,measured):
        if getattr(self, 'device_sync_enabled', False):
            import numpy as np

            effective = self.device_sync.apply(measured)
            self.effective_joint_rad = effective.tolist()
            # Bound the displayed pose at Native limits. The measured packet and
            # the unclipped result remain separately available to the caller.
            measured = np.clip(effective, self.joint_limits[:,0], self.joint_limits[:,1])
        if self.view.engine=='mujoco':
            import mujoco
            self.data.qpos[list(self.binding.q_indices)]=measured
            self.data.qvel[list(self.binding.v_indices)]=0
            mujoco.mj_forward(self.model,self.data)
        else:
            import torch
            env=self.env;robot=env.scene['robot'];ids=[robot.joint_names.index(n)for n in JOINTS]
            pose=robot.data.joint_pos.clone();pose[:,ids]=torch.as_tensor(measured,dtype=pose.dtype,device=env.device)
            robot.write_joint_state_to_sim(pose,torch.zeros_like(pose))
            env.scene.write_data_to_sim();env.sim.forward();env.scene.update(env.physics_dt)
        return measured.copy(),0

    def render(self, q, *, rectified=False):
        result = super().render(q,rectified=rectified or hasattr(self, 'device_sync'))
        if getattr(self, 'device_sync_enabled', False):
            result.update(sync_mode='effective_joint',
                          effective_joint_rad=self.effective_joint_rad,
                          state_application='native_effective_kinematic_state')
        return result


def create_pose_renderer(view,directory):
    if view.simulation_mode!='pose':raise ValueError('Native Pose profile required for measured-q rendering')
    return PoseRenderer(view,directory)
