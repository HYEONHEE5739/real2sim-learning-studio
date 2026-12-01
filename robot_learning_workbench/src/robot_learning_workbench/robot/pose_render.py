"""Native measured-q/FK projection without physics steps, used by Real/Sim."""
from .scene_render import NativeRenderer
from .calibration import JOINTS


class PoseRenderer(NativeRenderer):
    state_application='native_measured_joint_state'

    def configure_device_sync(self, path, digest, enabled):
        from scene_contract.transforms import resolve_transform
        from .calibration import execution_urdf, mujoco_dynamics_urdf
        from .effective_profile import DeviceJointAdapter, device_side_projection, load_device_profile

        package = self.view.package
        record = load_device_profile(path, expected_sha256=digest)
        base = resolve_transform(package.scene['frames'], source='robot_base', target='world')
        nominal=execution_urdf(package)
        urdf=mujoco_dynamics_urdf(package) if self.view.engine=='mujoco' else nominal
        adapter = DeviceJointAdapter(record,urdf,base,self.view.mapping,gravity_reference=nominal)
        if grid := device_side_projection(record):
            if self.projection['side']['resolution'] != grid['resolution']:
                raise ValueError('Device Side calibration resolution differs from the Scene camera')
            self.rectification['side'] = grid
            self._rectified_projection = None
            self.device_side_camera_digest = digest
        self.device_sync = adapter
        self.device_sync_digest = digest
        self.device_sync_enabled = enabled
        return record['profile_name']

    def configure_effective_sync(self, mode, path, digest):
        import numpy as np
        from scipy.spatial.transform import Rotation
        from real2sim_builder.cameras import OPTICAL_TO_RENDER
        from .calibration import GravityTorques
        from .real_sim import load_effective_sync

        if self.view.engine != 'mujoco' or getattr(self,'effective_sync',None):
            raise ValueError('Effective sync requires an unconfigured Native MuJoCo Pose renderer')
        profile,urdf,base = load_effective_sync(self.view.package,mode,path,digest,self.view.mapping['sha256'])
        gravity = GravityTorques(urdf)

        def adjust(positions, rotations, index, delta, optical=False):
            q = rotations[index]
            pose = np.eye(4)
            pose[:3,3] = positions[index]
            pose[:3,:3] = Rotation.from_quat(q[[1,2,3,0]]).as_matrix()
            if optical:
                delta = OPTICAL_TO_RENDER @ delta @ OPTICAL_TO_RENDER
            changed = pose @ delta
            positions[index] = changed[:3,3]
            quat = Rotation.from_matrix(changed[:3,:3]).as_quat()
            rotations[index] = quat[[3,0,1,2]]

        if any(profile.base_delta):
            base_name = gravity.model.body(1).name
            native_base = next((i for i in range(1,self.model.nbody) if self.model.body(i).name in
                                (base_name,'robot_'+base_name) and self.model.body_parentid[i]==0),None)
            if native_base is None:
                raise ValueError('Native robot base body cannot be bound to this effective correction')
            adjust(self.model.body_pos,self.model.body_quat,native_base,profile.delta_pose(profile.base_delta))
        for name,delta in (('side',profile.delta_pose(profile.side_delta)),('wrist',profile.mount)):
            if not np.array_equal(delta,np.eye(4)):
                adjust(self.model.cam_pos,self.model.cam_quat,self.binding.camera_ids[name],delta,optical=True)
        self.effective_sync = (mode,profile,gravity,base @ profile.delta_pose(profile.base_delta),digest)
        self.state_application = 'native_effective_kinematic_state'

    def _solve_ee_ik(self, measured, effective):
        """Track the corrected tool and wrist camera pose in the Native model."""
        import mujoco
        import numpy as np
        from scipy.optimize import least_squares
        from scipy.spatial.transform import Rotation

        site = self.binding.eef_id
        wrist = self.binding.camera_ids['wrist']
        joints = list(self.binding.q_indices)
        self.data.qvel[:] = 0.

        def poses(q):
            self.data.qpos[joints] = q
            mujoco.mj_forward(self.model,self.data)
            return (self.data.site_xpos[site].copy(),self.data.site_xmat[site].reshape(3,3).copy(),
                    self.data.cam_xpos[wrist].copy(),self.data.cam_xmat[wrist].reshape(3,3).copy())

        target = poses(effective)

        def residual(arm):
            p,r,w,c = poses(np.r_[arm,measured[5]])
            return np.r_[p-target[0],.1*Rotation.from_matrix(target[1].T@r).as_rotvec(),
                         w-target[2],.1*Rotation.from_matrix(target[3].T@c).as_rotvec()]

        bounds = np.asarray(self.joint_limits[:5]).T
        solution = least_squares(residual, measured[:5], bounds=bounds, max_nfev=24, gtol=1e-9)
        residuals = residual(solution.x)
        if max(np.linalg.norm(residuals[:3]), np.linalg.norm(residuals[6:9])) > .001 or np.linalg.norm(residuals)>.002:
            raise ValueError('Effective EE/Wrist target did not converge in Native IK')
        return np.r_[solution.x,measured[5]]

    def _advance(self,measured):
        if getattr(self, 'device_sync_enabled', False):
            import numpy as np

            effective = self.device_sync.apply(measured)
            self.effective_joint_rad = effective.tolist()
            # Bound the displayed pose at Native limits. The measured packet and
            # the unclipped result remain separately available to the caller.
            measured = np.clip(effective, self.joint_limits[:,0], self.joint_limits[:,1])
        if sync := getattr(self,'effective_sync',None):
            mode,profile,gravity,base,_ = sync
            effective = self._measured(profile.apply(measured,gravity.evaluate(measured,base)))
            self.effective_joint_rad = effective.tolist()
            measured = self._solve_ee_ik(measured,effective) if mode=='ee_ik' else effective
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
        sync = getattr(self,'effective_sync',None)
        # Corrected preview and Pair share the Phase 1 rectified Sim raster.
        result = super().render(q,rectified=rectified or bool(sync) or hasattr(self, 'device_sync'))
        if sync:
            result.update(sync_mode=sync[0], effective_calibration_sha256=sync[4],
                          effective_joint_rad=self.effective_joint_rad)
        if getattr(self, 'device_sync_enabled', False):
            result.update(sync_mode='effective_joint', effective_calibration_sha256=self.device_sync_digest,
                          effective_joint_rad=self.effective_joint_rad,
                          state_application='native_effective_kinematic_state')
        if digest := getattr(self, 'device_side_camera_digest', None):
            result['device_side_camera_profile_sha256'] = digest
        return result


def create_pose_renderer(view,directory):
    if view.simulation_mode!='pose':raise ValueError('Native Pose profile required for measured-q rendering')
    return PoseRenderer(view,directory)
