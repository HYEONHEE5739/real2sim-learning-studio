"""Native simulated joint drives and contact physics; never a real robot command."""
from pathlib import Path
from dataclasses import asdict
import copy,json,time
import numpy as np
from scene_contract.package import load_scene
from .calibration import JOINTS,mapper_from_scene
from .registration import mapping_coordinates_equal
from ..data.native import file_sha256


def verify_pose_mapping(package, mapping):
    from real2sim_builder.device_calibration import revision_mapping
    authored = json.loads((package.root/'authored_scene.json').read_bytes())
    return revision_mapping(package, authored, mapping, None)


class SceneView:
    def __init__(self,scene,engine,settings,mapping,*,explicit=False):
        self.path=Path(scene).resolve();self.engine=engine;self.settings_path=Path(settings).resolve();self.mapping=copy.deepcopy(mapping)
        self.package=load_scene(self.path);self.scene_identity=asdict(self.package.identity)
        if engine not in self.package.scene['engines']:raise ValueError('Selected Scene does not declare this engine')
        authored=self.package.root/'authored_scene.json'
        self.source_scene={'package_path':str(self.package.root),'identity':self.scene_identity,
            'authored_scene_sha256':file_sha256(authored)if authored.is_file()else None}
        self.settings_sha256=file_sha256(self.settings_path);self.settings=json.loads(self.settings_path.read_text());self.settings.pop('package_root',None)
        expected_identity=self.settings.pop('scene_identity',None)
        if expected_identity is not None and expected_identity!=self.scene_identity:raise ValueError('Engine settings belong to another Scene revision')
        self.render_type=self.settings.pop('render_type','native')
        if self.render_type!='native':raise ValueError('Native execution settings required')
        self.simulation_mode=self.settings.pop('simulation_mode',None)
        if self.simulation_mode not in('pose','physics'):raise ValueError('Explicit Native Pose/Physics mode required')
        matches=[]
        for name,record in self.package.calibration['records'].items():
            if record['kind']!='encoder_mapping'or record['application'].get('phase')!='device_observation':continue
            parameters=json.loads((self.package.root/record['parameters_file']).read_text())if 'parameters_file'in record else record['parameters']
            profile=parameters.get('profile',parameters)
            if profile.get('role')=='follower':matches.append(name)
        if len(matches)!=1:raise ValueError('Scene requires one unambiguous Follower observation Calibration')
        from .calibration import PrecisionMapper,capture_coordinate_profile
        mapper=mapper_from_scene(self.package,matches[0],role='follower',phase='device_observation')
        expected=mapper.metadata()
        archived=PrecisionMapper(capture_coordinate_profile(mapper.profile)).metadata()
        if explicit and self.simulation_mode == 'pose':
            verify_pose_mapping(self.package, self.mapping)
        elif not (mapping_coordinates_equal(expected,self.mapping) or mapping_coordinates_equal(archived,self.mapping)):
            raise ValueError('Follower measured coordinates differ from selected Scene Calibration')
        self.watched=[self.path,self.package.root/'manifest.json',self.settings_path,*[self.package.root/f.path for f in self.package.files]]
        self.stats=self._stats();self.identity={'scene':self.scene_identity,'settings_sha256':self.settings_sha256,'mapping_sha256':mapping['sha256'],'engine':engine}
    def _stats(self):
        result=[]
        for path in self.watched:
            stat=path.stat();result.append((str(path),stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns))
        return result
    def verify(self):
        if self._stats()!=self.stats:
            load_scene(self.path,expected=self.package.identity)
            if file_sha256(self.settings_path)!=self.settings_sha256:raise ValueError('Engine settings changed during Real/Sim connection')
            self.stats=self._stats()


class NativeRenderer:
    state_application='native_physics_joint_target'
    def __init__(self,view,directory):
        self.initialization_times_ns={'started':time.monotonic_ns()}
        self.view=view;self.env=None;self.renderer=None;self.model=None;self.binding=None;self.total_physics_steps=0;self.last_frame_steps=0
        self.baked_mjcf = view.engine == 'mujoco' and 'modules' in view.package.scene['robot'].get('bindings', {}).get('mujoco', {})
        directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
        if view.engine=='mujoco':
            import mujoco
            from ..engines.mujoco.model import ModelConfig,build_model
            self.initialization_times_ns['model_compile_started']=time.monotonic_ns()
            self.model,self.binding=build_model(view.package,ModelConfig(**view.settings),projection_adapter=True,
                                                pose_only=view.simulation_mode=='pose');self.data=mujoco.MjData(self.model)
            self.initialization_times_ns['model_compiled']=time.monotonic_ns()
            from ..engines.mujoco.state import restore_episode
            restore_episode(self.model,self.data,self.binding,None)
            self.renderer=mujoco.Renderer(self.model,height=480,width=640)
            self.joint_limits=np.asarray(self.binding.limits)
        elif view.engine=='isaac':
            from isaaclab.envs import ManagerBasedEnv
            from ..engines.isaac.env_cfg import build_env_cfg
            settings = {**view.settings, 'simulation_mode': view.simulation_mode}
            try:self.env=ManagerBasedEnv(cfg=build_env_cfg(view.package,settings,runtime_directory=directory/'native',projection_adapter=True));self.env.reset()
            except BaseException:self.close();raise
            from .calibration import execution_urdf,joint_specs
            bounds=joint_specs(execution_urdf(view.package));self.joint_limits=np.asarray([bounds[n]['limits']for n in JOINTS])
        else:raise ValueError('Actual MuJoCo or Isaac Scene engine required')
        self.projection={name:dict(resolution=list(row['resolution']),K={'value':np.asarray(row['K']).tolist()},
            distortion={'value':list(row['distortion'])})for name,row in view.package.scene['cameras'].items()if name in('side','wrist')}
        self.rectification = self._load_rectification()
        self._rectified_projection = None
        self._isaac_raster = {}
        self.initialization_times_ns['ready']=time.monotonic_ns()

    def _load_rectification(self):
        from real2sim_builder.cameras import package_rectification, rectification_parameters

        saved = package_rectification(self.view.package)
        result = {}
        for name, camera in self.projection.items():
            k, d, size = camera['K']['value'], camera['distortion']['value'], camera['resolution']
            if name in saved:
                result[name] = saved[name]
            elif any(d):
                result[name] = rectification_parameters(k, d, size)
        return result

    def _set_comparison_projection(self, enabled):
        from real2sim_builder.cameras import mujoco_intrinsics

        if self.baked_mjcf or enabled == self._rectified_projection:
            return
        for name, camera in self.projection.items():
            params = self.rectification.get(name)
            k = params['newCameraMatrix' if enabled else 'raw_K'] if params else camera['K']['value']
            if self.view.engine == 'mujoco':
                if not params:
                    continue
                cid = self.binding.camera_ids[name]
                if not np.array_equal(self.model.cam_resolution[cid], params['resolution']):
                    raise ValueError('MuJoCo render resolution differs from the calibration pixel grid')
                self.model.cam_intrinsic[cid] = mujoco_intrinsics(k, params['resolution'])
            else:
                sensor = self.env.scene['camera_' + name]
                self._isaac_raster[name] = (k, sensor.set_comparison_intrinsics(k))
        self._rectified_projection = enabled
    @property
    def control_dt_s(self):
        return float(self.model.opt.timestep)*self.binding.decimation if self.view.engine=='mujoco'else self.env.physics_dt*self.env.cfg.decimation

    def advance(self,q):
        """Progress a control interval even when no new preview is requested."""
        self.view.verify();measured=self._measured(q)
        target,steps=self._advance(measured);self.total_physics_steps+=steps
        return target
    def _measured(self,q):
        raw=np.asarray(q)
        if raw.shape!=(6,)or raw.dtype.kind not in'fiu'or not np.isfinite(raw).all():raise ValueError('Six finite measured model-radian joints required')
        measured=raw.astype(np.float64)
        if np.any(measured<self.joint_limits[:,0])or np.any(measured>self.joint_limits[:,1]):raise ValueError('Measured joint outside Native model limits')
        return measured
    def _advance(self,measured):
        # Same checked targets and physics intervals as Source/DataGen.
        # https://mujoco.readthedocs.io/en/3.3.7/APIreference/APIfunctions.html#mj-step
        # https://isaac-sim.github.io/IsaacLab/v2.3.0/source/api/lab/isaaclab.envs.html
        if self.view.engine=='mujoco':
            from ..engines.mujoco.control import step
            step(self.model,self.data,self.binding,measured)
            return self.data.ctrl[list(self.binding.actuator_ids)].copy(),self.binding.decimation
        from ..engines.isaac.mdp import apply_joint_targets
        apply_joint_targets(self.env,measured[None])
        robot=self.env.scene['robot'];ids=[robot.joint_names.index(n)for n in JOINTS]
        return robot.data.joint_pos_target[0,ids].detach().cpu().numpy().copy(),self.env.cfg.decimation
    def render(self,q, *, rectified=False):
        self.view.verify();begin=time.monotonic_ns();measured=self._measured(q);images={};cameras={};objects={}
        if hasattr(self, '_rectified_projection'):
            self._set_comparison_projection(rectified)
        comparison_projection = getattr(self, 'rectification', {})
        target,steps=self._advance(measured);self.total_physics_steps+=steps
        if self.view.engine=='mujoco':
            from ..engines.mujoco.state import camera_pose
            from ..engines.mujoco.rendering import camera_rgb
            for name in('side','wrist'):
                images[name] = camera_rgb(self.renderer, self.data, self.binding.camera_ids[name])
                params = comparison_projection.get(name)
                k = self.view.package.scene['cameras'][name]['K']
                if params and not self.baked_mjcf:
                    k = params['newCameraMatrix' if rectified else 'raw_K']
                cameras[name]={'resolution':[640,480],'K':k,'T_world_optical':camera_pose(self.model,self.data,self.binding,name).tolist()}
            applied=self.data.qpos[list(self.binding.q_indices)].copy()
            for name,row in self.view.package.scene['objects'].items():
                if row['role']not in('task_object','receptacle')or name not in self.binding.object_body_ids:continue
                index=self.binding.object_body_ids[name];matrix=np.eye(4)
                matrix[:3,:3]=self.data.xmat[index].reshape(3,3);matrix[:3,3]=self.data.xpos[index]
                objects[name]=matrix.tolist()
            simulation_time=float(self.data.time)
        else:
            from scipy.spatial.transform import Rotation
            env=self.env;robot=env.scene['robot'];ids=[robot.joint_names.index(n)for n in JOINTS]
            for _ in range(3):env.sim.render()
            for name in('side','wrist'):
                sensor=env.scene['camera_'+name];sensor.update(env.physics_dt,force_recompute=True)
                images[name]=sensor.data.output['rgb'][0,:,:,:3].detach().cpu().numpy().copy()
                quaternion=sensor.data.quat_w_ros[0].detach().cpu().numpy();transform=np.eye(4);transform[:3,:3]=Rotation.from_quat(quaternion[[1,2,3,0]]).as_matrix();transform[:3,3]=sensor.data.pos_w[0].detach().cpu().numpy()
                cameras[name]={'resolution':[images[name].shape[1],images[name].shape[0]],'K':sensor.data.intrinsic_matrices[0].detach().cpu().numpy().tolist(),'T_world_optical':transform.tolist()}
            applied=robot.data.joint_pos[0,ids].detach().cpu().numpy().copy()
            for name,asset in env.scene.rigid_objects.items():
                matrix=np.eye(4);quaternion=asset.data.root_quat_w[0].detach().cpu().numpy()
                matrix[:3,:3]=Rotation.from_quat(quaternion[[1,2,3,0]]).as_matrix();matrix[:3,3]=asset.data.root_pos_w[0].detach().cpu().numpy()
                objects[name]=matrix.tolist()
            simulation_time=self.total_physics_steps*env.physics_dt
        from real2sim_builder.cameras import distort_render
        for name,rgb in images.items():
            camera = self.projection[name]
            params = comparison_projection.get(name)
            isaac_raster = getattr(self, '_isaac_raster', {}).get(name)
            native_k, raster_k = isaac_raster if isaac_raster is not None else (cameras[name]['K'], cameras[name]['K'])
            if params and rectified:
                if (cameras[name]['resolution'] != params['resolution'] or
                        (not self.baked_mjcf and
                         not np.allclose(native_k, params['newCameraMatrix'], rtol=1e-7, atol=1e-6))):
                    raise ValueError('Native Camera differs from the rectified pixel grid')
                output_k, output_d = params['newCameraMatrix'], [0.] * 5
            elif params:
                output_k, output_d = params['raw_K'], params['raw_distortion']
            else:
                output_k, output_d = native_k, camera['distortion']['value']
            output = dict(resolution=cameras[name]['resolution'], K={'value':output_k},
                          distortion={'value':output_d})
            images[name] = distort_render(output, rgb, source_K=raster_k)
            cameras[name].update(K=output_k, distortion=output_d)
        steps=self.total_physics_steps-self.last_frame_steps;self.last_frame_steps=self.total_physics_steps
        return {'images':images,'measured_q_rad':measured.tolist(),'applied_sim_joint_rad':applied.tolist(),'sim_joint_delta_rad':(applied.astype(np.float64)-measured).tolist(),
            'sim_target_joint_rad':target.tolist(),'sim_object_poses_world':objects,'simulation_time_s':simulation_time,
            'scene_identity':self.view.scene_identity,'source_scene':self.view.source_scene,'engine':self.view.engine,'physics_steps':steps,'total_physics_steps':self.total_physics_steps,'state_application':self.state_application,
            'sim_timestamp':{'monotonic_ns':time.monotonic_ns(),'timestamp_kind':'render_completion_not_camera_exposure'},'render_ms':(time.monotonic_ns()-begin)/1e6,
            'sim_cameras':cameras,'joint_mapping':self.view.mapping,'geometry_status':'UNMEASURED',
            **({'comparison_projection':comparison_projection} if rectified and comparison_projection else {})}
    def close(self):
        if self.renderer is not None:self.renderer.close();self.renderer=None
        if self.env is not None:self.env.close();self.env=None
    def __enter__(self):return self
    def __exit__(self,*_):self.close()


def create_renderer(view,directory):
    if view.simulation_mode!='physics':raise ValueError('Native Physics profile required for physics execution')
    return NativeRenderer(view,directory)
