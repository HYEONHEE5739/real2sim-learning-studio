"""Isaac model contracts and regressions."""

import copy
import numpy as np
import os
import pytest
import subprocess
import sys

from collections.abc import Mapping
from dataclasses import replace
from importlib.metadata import distribution
from pathlib import Path
from pxr import Plug
from robot_learning_workbench.engines.isaac import env_cfg
from scipy.spatial.transform import Rotation
from types import ModuleType, SimpleNamespace


# Isaac camera intrinsics

# Register the installed USD resource before the first Stage freezes its
# SchemaRegistry. These tests exercise the real schema without starting Kit.
_usd_cache = Path(distribution('isaacsim').locate_file('isaacsim/extscache'))
_lens_plugins = list(_usd_cache.glob('omni.usd.schema.omni_lens_distortion-*/usd_plugins'))
assert len(_lens_plugins) == 1
Plug.Registry().RegisterPlugins(str(_lens_plugins[0]))

def _mutable(value):
    if isinstance(value, Mapping):
        return {key: _mutable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mutable(item) for item in value]
    return value

def _scene_with_cameras(side, wrist=None, *, side_resolution=(640, 480), wrist_resolution=(640, 480)):
    package, settings = package_and_inputs()
    scene = _mutable(package.scene)
    scene['cameras']['side'].update(K=np.asarray(side).tolist(), resolution=list(side_resolution), distortion=[0.] * 5)
    scene['cameras']['wrist'].update(K=np.asarray(side if wrist is None else wrist).tolist(),
                                   resolution=list(wrist_resolution), distortion=[0.] * 5)
    return replace(package, scene=scene), {key: copy.deepcopy(value) for key, value in settings.items()
                                         if key not in ('baseline_metadata', 'package_root')}

class _Cfg:
    def __init__(self, *args, **kwargs):
        if args:
            assert len(args) == 1
            self.name = args[0]
        self.__dict__.update(kwargs)

class _Pinhole(_Cfg):
    horizontal_aperture_offset = 0.
    vertical_aperture_offset = 0.

    @classmethod
    def from_intrinsic_matrix(cls, intrinsic_matrix, width, height, focal_length=None, **kwargs):
        # Exact observed contract of the installed Lab2.3 converter: it warns
        # and collapses non-square pixels / offsets. It is not an exact oracle.
        k = np.asarray(intrinsic_matrix).reshape(3, 3)
        f = (k[0, 0] + k[1, 1]) / 2
        pixel = 1 / float(width) if focal_length is None else focal_length / f
        return cls(focal_length=pixel * f, horizontal_aperture=pixel * width,
                   vertical_aperture=pixel * height, **kwargs)

class _Camera:
    @property
    def data(self):return self._data

    def update(self,*args,**kwargs):pass

    def _update_intrinsic_matrices(self, env_ids):
        # Installed Lab2.3 readback: horizontal aperture only, centered/square.
        for i in env_ids:
            f=self.cfg.width*self._sensor_prims[i].GetFocalLengthAttr().Get()/self._sensor_prims[i].GetHorizontalApertureAttr().Get()
            self._data.intrinsic_matrices[i]=self._data.intrinsic_matrices.new_tensor(
                [[f,0.,self.cfg.width/2],[0.,f,self.cfg.height/2],[0.,0.,1.]])

    def _update_poses(self, env_ids):
        self.updated_pose_ids = list(env_ids)

@pytest.fixture
def config_sdk(monkeypatch):
    """Replace only Isaac imports and USD asset derivation, not Camera inputs."""
    def module(name, **attrs):
        result = ModuleType(name)
        result.__dict__.update(attrs)
        if '.' not in name:
            result.__path__ = []
        monkeypatch.setitem(sys.modules, name, result)
        if '.' in name:
            parent, child = name.rsplit('.', 1)
            if parent in sys.modules:
                setattr(sys.modules[parent], child, result)
        return result
    module('isaaclab')
    module('isaaclab.sim', **{name: _Cfg for name in (
        'UsdFileCfg', 'RigidBodyPropertiesCfg', 'ArticulationRootPropertiesCfg',
        'MassPropertiesCfg', 'CollisionPropertiesCfg', 'DomeLightCfg')}, PinholeCameraCfg=_Pinhole)
    module('isaaclab.scene', InteractiveSceneCfg=_Cfg)
    initial = type('Asset', (_Cfg,), {'InitialStateCfg': _Cfg})
    module('isaaclab.assets', AssetBaseCfg=initial, ArticulationCfg=initial, RigidObjectCfg=initial)
    module('isaaclab.actuators', ImplicitActuatorCfg=_Cfg)
    camera_cfg = type('CameraCfg', (_Cfg,), {'OffsetCfg': _Cfg})
    frame = type('FrameCfg', (_Cfg,), {'FrameCfg': _Cfg})
    module('isaaclab.sensors', Camera=_Camera, CameraCfg=camera_cfg,
           FrameTransformerCfg=frame, ContactSensorCfg=_Cfg)
    module('isaaclab.sensors.frame_transformer.frame_transformer_cfg', OffsetCfg=_Cfg)
    class EnvCfg:
        def __init__(self):
            self.sim = _Cfg()
    module('isaaclab.envs', ManagerBasedEnvCfg=EnvCfg)
    module('isaaclab.managers', **{name: _Cfg for name in
        ('ObservationGroupCfg', 'ObservationTermCfg', 'EventTermCfg', 'SceneEntityCfg')})
    module('isaaclab.envs.mdp', joint_pos=lambda env: None, joint_vel=lambda env: None,
           image=lambda env: None)
    module('isaaclab.envs.mdp.actions', JointPositionActionCfg=_Cfg)
    module('isaaclab.utils', configclass=lambda cls: cls)
    prepared = []
    def assets(package, inputs, directory):
        prepared.append(copy.deepcopy(inputs))
        return {'static': Path(directory) / 'static.usda', 'mounted': {}, 'objects': {}}
    monkeypatch.setattr(env_cfg, 'write_scene_assets', assets)
    return prepared

def _physical_matrix(camera):
    spawn = camera.spawn
    fx = camera.width * spawn.focal_length / spawn.horizontal_aperture
    fy = camera.height * spawn.focal_length / spawn.vertical_aperture
    return np.array([[fx, 0., camera.width / 2 - spawn.horizontal_aperture_offset * fx / spawn.focal_length],
                     [0., fy, camera.height / 2 + spawn.vertical_aperture_offset * fy / spawn.focal_length],
                     [0., 0., 1.]])

@pytest.mark.parametrize('fx,fy,cx,cy', [
    (700., 700., 320., 240.), (600., 800., 320., 240.), (600., 800., 300., 210.),
], ids=['centered_square', 'centered_anisotropic', 'required_offcenter'])
def test_scene_intrinsic_reaches_actual_isaac_camera_config_without_averaging(tmp_path, config_sdk, fx, fy, cx, cy):
    expected = np.array([[fx, 0., cx], [0., fy, cy], [0., 0., 1.]])
    package, settings = _scene_with_cameras(expected)
    original = _mutable(package.scene)
    cfg = env_cfg.build_env_cfg(package, settings, runtime_directory=tmp_path / 'runtime', device='cpu')
    for name in ('side', 'wrist'):
        np.testing.assert_array_equal(config_sdk[0]['profile']['cameras'][name]['K'], expected)
        # Float64 arithmetic roundoff budget: at most a few products/divisions,
        # scaled by the exact values involved, not a hand-picked pixel tolerance.
        got = _physical_matrix(getattr(cfg.scene, 'camera_' + name))
        np.testing.assert_allclose(got, expected, rtol=8*np.finfo(float).eps, atol=0.)
        points = np.array([[0., 0., 1.], [.1, -.1, 2.], [-.2, .3, 1.5], [.5, .2, 4.]])
        projection = lambda k: (points @ k.T)[:, :2] / points[:, 2:3]
        np.testing.assert_allclose(projection(got), projection(expected), rtol=16*np.finfo(float).eps, atol=0.)
        sensor=_runtime_sensor(getattr(cfg.scene,'camera_'+name),count=1)
        np.testing.assert_array_equal(_native_matrix(sensor,0),expected)
        np.testing.assert_array_equal(sensor.data.intrinsic_matrices[0].numpy(),expected)
    assert _mutable(package.scene) == original

def test_side_and_wrist_keep_independent_k_resolution_and_optical_mount(tmp_path, config_sdk):
    side = np.array([[600., 0., 300.], [0., 800., 210.], [0., 0., 1.]])
    wrist = np.array([[470., 0., 180.], [0., 510., 120.], [0., 0., 1.]])
    package, settings = _scene_with_cameras(side, wrist, wrist_resolution=(400, 300))
    original = _mutable(package.scene)
    inputs = env_cfg.execution_inputs(package, settings)
    cfg = env_cfg.build_env_cfg(package, settings, runtime_directory=tmp_path / 'runtime', device='cpu')
    for name, expected in [('side', side), ('wrist', wrist)]:
        camera = getattr(cfg.scene, 'camera_' + name)
        assert (camera.width, camera.height) == tuple(inputs['profile']['cameras'][name]['resolution'])
        assert camera.offset.convention == 'ros'
        pose = np.eye(4)
        pose[:3, 3] = camera.offset.pos
        pose[:3, :3] = Rotation.from_quat(np.asarray(camera.offset.rot)[[1, 2, 3, 0]]).as_matrix()
        np.testing.assert_allclose(pose, inputs['profile']['cameras'][name]['T_parent_camera'], atol=8*np.finfo(float).eps)
        np.testing.assert_allclose(_physical_matrix(camera), expected, rtol=8*np.finfo(float).eps, atol=0.)
    assert '/Robot/' not in cfg.scene.camera_side.prim_path
    assert '/Robot/' in cfg.scene.camera_wrist.prim_path
    assert _mutable(package.scene) == original

@pytest.mark.parametrize('bad', ['shape', 'nan', 'inf', 'negative_fx', 'zero_fy', 'skew', 'homogeneous'])
def test_invalid_or_unsupported_scene_k_is_rejected_before_runtime_assets(tmp_path, config_sdk, bad):
    k = np.array([[700., 0., 320.], [0., 700., 240.], [0., 0., 1.]])
    if bad == 'shape': k = k[:2]
    elif bad == 'nan': k[0, 0] = np.nan
    elif bad == 'inf': k[0, 2] = np.inf
    elif bad == 'negative_fx': k[0, 0] = -700.
    elif bad == 'zero_fy': k[1, 1] = 0.
    elif bad == 'skew': k[0, 1] = 1.
    else: k[2, 2] = 2.
    package, settings = _scene_with_cameras(k)
    with pytest.raises(ValueError):
        env_cfg.build_env_cfg(package, settings, runtime_directory=tmp_path / 'runtime', device='cpu')
    assert not config_sdk

def _runtime_sensor(camera, count=2):
    """Real USD Camera/schema, actual Workbench subclass, CPU tensor buffers.

    Replace only the Kit/Replicator lifecycle. The installed Lab initializer
    calls this same _update_intrinsic_matrices hook after creating buffers.
    """
    import torch
    from pxr import Usd,UsdGeom
    stage=Usd.Stage.CreateInMemory()
    sensors=[]
    for index in range(count):
        prim=UsdGeom.Camera.Define(stage,f'/World/Camera_{index}')
        for field,attr in [('focal_length','FocalLength'),('horizontal_aperture','HorizontalAperture'),
            ('vertical_aperture','VerticalAperture'),('horizontal_aperture_offset','HorizontalApertureOffset'),
            ('vertical_aperture_offset','VerticalApertureOffset')]:
            getattr(prim,'Create'+attr+'Attr')(float(getattr(camera.spawn,field)))
        sensors.append(prim)
    sensor=object.__new__(camera.class_type)
    sensor.cfg=camera;sensor._sensor_prims=sensors;sensor._view=SimpleNamespace(count=count)
    sensor._ALL_INDICES=torch.arange(count);sensor.device=sensor._device='cpu'
    sensor._data=SimpleNamespace(intrinsic_matrices=torch.zeros(count,3,3,dtype=torch.float32))
    sensor.stage=stage
    sensor._update_intrinsic_matrices(sensor._ALL_INDICES)
    return sensor

def test_wrist_mount_offset_reused_while_live_link_pose_updates(tmp_path, config_sdk, monkeypatch):
    import torch

    k = np.array([[600., 0., 320.], [0., 600., 240.], [0., 0., 1.]])
    package, settings = _scene_with_cameras(k)
    cfg = env_cfg.build_env_cfg(package, settings, runtime_directory=tmp_path / 'runtime', device='cpu')
    camera = _runtime_sensor(cfg.scene.camera_wrist)
    camera.cfg.prim_path = '/World/Robot/gripper/Camera_wrist'
    camera._data.pos_w = torch.zeros(2, 3)
    camera._data.quat_w_world = torch.zeros(2, 4)
    transforms = torch.tensor([[0., 0., 0., 0., 0., 0., 1.], [1., 0., 0., 0., 0., 0., 1.]])
    camera._mount_view = SimpleNamespace(get_transforms=lambda: transforms)
    offsets = []

    def compose(pos, quat, offset, offset_quat):
        offsets.append((offset.data_ptr(), offset_quat.data_ptr()))
        return pos + offset, quat

    monkeypatch.setitem(sys.modules, 'isaaclab.utils.math', SimpleNamespace(
        combine_frame_transforms=compose, convert_camera_frame_orientation_convention=lambda rotation, **_: rotation))
    camera._update_poses(torch.tensor([1]))
    first = camera._data.pos_w[1].clone()
    transforms[1, 0] += 0.25
    camera._update_poses(torch.tensor([1]))

    assert offsets[0] == offsets[1]
    torch.testing.assert_close(camera._data.pos_w[1], first + torch.tensor([.25, 0., 0.]))
    torch.testing.assert_close(camera._data.pos_w[0], torch.zeros(3))

def _native_matrix(sensor, index):
    prim=sensor._sensor_prims[index].GetPrim()
    assert prim.HasAPI('OmniLensDistortionOpenCvPinholeAPI')
    assert prim.GetAttribute('omni:lensdistortion:model').Get()=='opencvPinhole'
    prefix='omni:lensdistortion:opencvPinhole:'
    assert tuple(prim.GetAttribute(prefix+'imageSize').Get())==(sensor.cfg.width,sensor.cfg.height)
    for name in ('k1','k2','p1','p2','k3','k4','k5','k6','s1','s2','s3','s4'):
        assert prim.GetAttribute(prefix+name).Get()==0.
    return np.array([[prim.GetAttribute(prefix+'fx').Get(),0,prim.GetAttribute(prefix+'cx').Get()],
        [0,prim.GetAttribute(prefix+'fy').Get(),prim.GetAttribute(prefix+'cy').Get()],[0,0,1.]])

def test_native_schema_and_runtime_readback_preserve_both_sensor_intrinsics(tmp_path, config_sdk):
    expected={'side':np.array([[600.,0,300],[0,800,210],[0,0,1.]]),
        'wrist':np.array([[470.,0,180],[0,510,120],[0,0,1.]])}
    package,settings=_scene_with_cameras(expected['side'],expected['wrist'],wrist_resolution=(400,300))
    cfg=env_cfg.build_env_cfg(package,settings,runtime_directory=tmp_path/'runtime',device='cpu',num_envs=2)
    for name,k in expected.items():
        camera=getattr(cfg.scene,'camera_'+name)
        camera.prim_path=camera.prim_path.replace('{ENV_REGEX_NS}','/World/envs/env_.*')
        sensor=_runtime_sensor(camera)
        for index in range(2):
            np.testing.assert_array_equal(_native_matrix(sensor,index),k)
            np.testing.assert_array_equal(sensor._data.intrinsic_matrices[index].numpy(),k)
        # Same hook on subsequent Camera refresh must not restore centered K.
        sensor._update_intrinsic_matrices(sensor._ALL_INDICES)
        np.testing.assert_array_equal(sensor._data.intrinsic_matrices[0].numpy(),k)

def test_runtime_intrinsic_setter_changes_only_requested_env_and_reads_native_schema(tmp_path, config_sdk):
    import torch
    original=np.array([[600.,0,300],[0,800,210],[0,0,1.]])
    package,settings=_scene_with_cameras(original);source=_mutable(package.scene)
    cfg=env_cfg.build_env_cfg(package,settings,runtime_directory=tmp_path/'runtime',device='cpu',num_envs=2)
    sensor=_runtime_sensor(cfg.scene.camera_side)
    updated=torch.tensor([[[650.,0,285],[0,775,205],[0,0,1.]]])
    sensor.set_intrinsic_matrices(updated,focal_length=35.,env_ids=[1])
    sensor._update_intrinsic_matrices(sensor._ALL_INDICES)
    np.testing.assert_array_equal(_native_matrix(sensor,0),original)
    np.testing.assert_array_equal(_native_matrix(sensor,1),updated[0].numpy())
    np.testing.assert_array_equal(sensor._data.intrinsic_matrices[1].numpy(),updated[0].numpy())
    assert sensor._sensor_prims[0].GetFocalLengthAttr().Get()==24.
    assert sensor._sensor_prims[1].GetFocalLengthAttr().Get()==35.
    assert _mutable(package.scene)==source

@pytest.mark.parametrize('bad',['batch','nan','negative','ids'])
def test_runtime_intrinsic_setter_validates_entire_batch_before_writes(tmp_path, config_sdk,bad):
    import torch
    original=np.array([[600.,0,300],[0,800,210],[0,0,1.]])
    package,settings=_scene_with_cameras(original)
    cfg=env_cfg.build_env_cfg(package,settings,runtime_directory=tmp_path/'runtime',device='cpu',num_envs=2)
    sensor=_runtime_sensor(cfg.scene.camera_side)
    before=sensor.stage.GetSessionLayer().ExportToString();data=sensor._data.intrinsic_matrices.clone()
    matrices=torch.tensor(np.repeat(original[None],2,axis=0));ids=None
    if bad=='batch':matrices=matrices[:1]
    elif bad=='nan':matrices[1,0,2]=float('nan')
    elif bad=='negative':matrices[1,0,0]=-1.
    else:ids=[0,2]
    with pytest.raises(ValueError):sensor.set_intrinsic_matrices(matrices,env_ids=ids)
    assert sensor.stage.GetSessionLayer().ExportToString()==before
    assert torch.equal(sensor._data.intrinsic_matrices,data)

def test_native_projection_has_only_schema_float32_rounding_error(tmp_path,config_sdk):
    k=np.array([[600.1234567,0.,300.2345678],[0.,800.3456789,210.4567891],[0.,0.,1.]])
    package,settings=_scene_with_cameras(k)
    cfg=env_cfg.build_env_cfg(package,settings,runtime_directory=tmp_path/'runtime',device='cpu')
    camera=cfg.scene.camera_side;sensor=_runtime_sensor(camera,count=1)
    native=_native_matrix(sensor,0)
    np.testing.assert_array_equal(native,k.astype(np.float32).astype(float))
    points=np.array([[0.,0.,1.],[.1,-.3,2.],[-.2,.3,.5],[.5,.2,4.],[-.1,.1,.4]])
    local=np.asarray(env_cfg.execution_inputs(package,settings)['profile']['cameras']['side']['T_parent_camera'])
    # A world -> ROS optical round trip checks the same pose ordering as the
    # returned config; pinhole +Z-forward uses x/z and y/z (image y-down).
    world=points@local[:3,:3].T+local[:3,3]
    pose=np.eye(4);pose[:3,3]=camera.offset.pos
    pose[:3,:3]=Rotation.from_quat(np.asarray(camera.offset.rot)[[1,2,3,0]]).as_matrix()
    optical=(world-pose[:3,3])@pose[:3,:3]
    project=lambda matrix,xyz:(xyz@matrix.T)[:,:2]/xyz[:,2:3]
    # Exact coefficient quantization plus float64 round-trip arithmetic bounds;
    # this is not a chosen pixel-accuracy threshold or a rendered-pixel test.
    delta=np.abs(native-k)
    quantization=np.abs(points[:,:2]/points[:,2:3])*np.diag(delta)[:2]+delta[:2,2]
    arithmetic=64*np.finfo(float).eps*np.maximum(1.,np.abs(project(k,points)))
    assert np.all(np.abs(project(native,optical)-project(k,points))<=quantization+arithmetic)

def test_native_comparison_covers_target_pixels_and_preserves_usd_aperture(tmp_path,config_sdk):
    k = np.array([[603.5,0,289.6],[0,559.2,211.3],[0,0,1.]])
    package, settings = _scene_with_cameras(k)
    cfg = env_cfg.build_env_cfg(package,settings,runtime_directory=tmp_path/'runtime',device='cpu')
    sensor = _runtime_sensor(cfg.scene.camera_side, count=1)
    raster_k = sensor.set_comparison_intrinsics(k)
    raw_k = _native_matrix(sensor,0)
    np.testing.assert_allclose(raw_k[:2,2]-.5,raster_k[:2,2],atol=2e-5)
    assert raster_k[0,0] == raster_k[1,1]
    prim = sensor._sensor_prims[0].GetPrim()
    assert prim.GetAttribute('horizontalApertureOffset').Get() == pytest.approx((320-k[0,2])*24/k[0,0])
    assert prim.GetAttribute('verticalApertureOffset').Get() == pytest.approx((k[1,2]-240)*24/k[1,1])
    corners = np.array([[0.,0.,1.],[639.,479.,1.]])
    pixels = (raster_k @ np.linalg.solve(k, corners.T)).T[:,:2]
    assert np.all(pixels >= -1e-10) and np.all(pixels <= [639+1e-10,479+1e-10])

def test_missing_native_schema_fails_explicitly_without_centered_fallback(tmp_path,config_sdk,monkeypatch):
    package,settings=_scene_with_cameras([[600.,0,300],[0,800,210],[0,0,1.]])
    cfg=env_cfg.build_env_cfg(package,settings,runtime_directory=tmp_path/'runtime',device='cpu')
    monkeypatch.setattr(env_cfg,'_PINHOLE_SCHEMA','UnavailablePinholeAPI')
    with pytest.raises(NotImplementedError,match='NOT_SUPPORTED'):_runtime_sensor(cfg.scene.camera_side)

def _sample_environment(cfg):
    """Actual Camera subclass/schema/buffers; fake physics state, no Kit/GPU."""
    import torch
    from robot_learning_workbench.robot.calibration import JOINTS
    class Scene(dict):
        rigid_objects={}
    scene=Scene()
    for name in ('side','wrist'):
        camera=getattr(cfg.scene,'camera_'+name);sensor=_runtime_sensor(camera,count=1)
        sensor._data.output={'rgb':torch.zeros(1,camera.height,camera.width,4,dtype=torch.uint8)}
        sensor._data.pos_w=torch.tensor([[.4,.3,.8]])
        sensor._data.quat_w_ros=torch.tensor([[1.,0.,0.,0.]])
        scene['camera_'+name]=sensor
    root=torch.tensor([[0.,0.,0.,1.,0.,0.,0.]])
    scene['robot']=SimpleNamespace(joint_names=list(JOINTS),body_names=['gripper'],
        data=SimpleNamespace(root_pose_w=root,body_link_pose_w=root[:,None,:],
            joint_pos=torch.zeros(1,6),joint_vel=torch.zeros(1,6)))
    return SimpleNamespace(scene=scene,cfg=cfg,num_envs=1,step_dt=1/30,physics_dt=1/300,
        sim=SimpleNamespace(render=lambda:None))

def test_native_camera_to_source_annotation_sample_preserves_both_full_intrinsics(tmp_path,config_sdk):
    from robot_learning_workbench.engines.isaac.state import read_sample
    side=np.array([[600.,0,300],[0,800,210],[0,0,1.]])
    wrist=np.array([[470.,0,180],[0,510,120],[0,0,1.]])
    package,settings=_scene_with_cameras(side,wrist,wrist_resolution=(400,300))
    cfg=env_cfg.build_env_cfg(package,settings,runtime_directory=tmp_path/'runtime',device='cpu')
    env=_sample_environment(cfg)
    sample=read_sample(env,0,'pre_step',0)
    for name,k in [('side',side),('wrist',wrist)]:
        np.testing.assert_array_equal(sample['cameras'][name]['K'],k)
        np.testing.assert_array_equal(sample['cameras'][name]['K'],_native_matrix(env.scene['camera_'+name],0))
        assert sample['cameras'][name]['rgb'].shape==tuple(reversed(package.scene['cameras'][name]['resolution']))+(3,)
        assert sample['cameras'][name]['quat_w_ros'].tolist()==[1.,0.,0.,0.]

def test_native_renderer_metadata_uses_sensor_pixel_grid_and_intrinsics(tmp_path,config_sdk):
    from robot_learning_workbench.robot.scene_render import NativeRenderer
    side=np.array([[600.,0,300],[0,800,210],[0,0,1.]])
    wrist=np.array([[470.,0,180],[0,510,120],[0,0,1.]])
    package,settings=_scene_with_cameras(side,wrist,wrist_resolution=(400,300))
    cfg=env_cfg.build_env_cfg(package,settings,runtime_directory=tmp_path/'runtime',device='cpu')
    renderer=object.__new__(NativeRenderer);renderer.env=_sample_environment(cfg)
    renderer.view=SimpleNamespace(verify=lambda:None,engine='isaac',scene_identity={'test':'synthetic'},source_scene={},mapping={})
    from robot_learning_workbench.robot.calibration import joint_specs,execution_urdf,JOINTS
    bounds=joint_specs(execution_urdf(package));renderer.joint_limits=np.asarray([bounds[n]['limits']for n in JOINTS])
    renderer.projection={name:{'resolution':list(row['resolution']),'K':{'value':np.asarray(row['K']).tolist()},
        'distortion':{'value':list(row['distortion'])}}for name,row in package.scene['cameras'].items()}
    renderer.total_physics_steps=renderer.last_frame_steps=0
    renderer._advance=lambda measured:(measured.copy(),cfg.decimation)
    result=renderer.render(np.zeros(6))
    for name,k in [('side',side),('wrist',wrist)]:
        camera=result['sim_cameras'][name]
        assert camera['resolution']==list(package.scene['cameras'][name]['resolution'])
        assert result['images'][name].shape==tuple(reversed(camera['resolution']))+(3,)
        np.testing.assert_array_equal(camera['K'],k)


# Isaac engine

ROOT=Path(__file__).resolve().parents[2]

def isaac_engine_package_and_inputs():
    from mujoco_fixture import task_package, task_config
    from scene_contract.package import load_scene
    from dataclasses import asdict
    package=load_scene(task_package(True)/'scene.json')
    return package,dict(task_config(isaac=True),scene_identity=asdict(package.identity))


def test_isaac_module_import_is_inert_and_fixed_execution_metadata_is_bound():
    before=set(sys.modules)
    from robot_learning_workbench.engines.isaac.env_cfg import execution_inputs
    package,inputs=isaac_engine_package_and_inputs();bound=execution_inputs(package,inputs)
    assert bound['dt']==1/240 and bound['decimation']==8
    assert bound['joint_order']==tuple(package.scene['robot']['joint_order'])
    assert bound['robot_urdf'].is_relative_to(package.root)
    assert bound['profile']['cameras']['wrist']['parent']=='gripper'
    assert not any(n.split('.')[0] in ('isaaclab','omni','pxr') for n in set(sys.modules)-before)

def test_engine_metadata_cannot_escape_scene_manifest():
    from robot_learning_workbench.engines.isaac.env_cfg import execution_inputs
    package,inputs=isaac_engine_package_and_inputs()
    bad=_mutable(package.scene)
    bad['robot']['bindings']['isaac']['asset_path']='../../outside.usdc'
    with pytest.raises(ValueError):execution_inputs(replace(package,scene=bad),inputs)


def test_wrong_revision_and_unknown_dynamic_object_are_rejected():
    from robot_learning_workbench.engines.isaac.env_cfg import execution_inputs
    package,inputs=isaac_engine_package_and_inputs();bad=copy.deepcopy(inputs);bad['scene_identity']['revision']='unknown'
    with pytest.raises(ValueError):execution_inputs(package,bad)
    bad=copy.deepcopy(inputs);bad['active_object_ids']=['robot_gripper_0']
    with pytest.raises(ValueError):execution_inputs(package,bad)

def test_unknown_device_or_nonpositive_physics_dt_is_not_a_fallback():
    from robot_learning_workbench.engines.isaac.env_cfg import execution_inputs
    package,inputs=isaac_engine_package_and_inputs();bad=copy.deepcopy(inputs);bad['isaac']['physics_timestep_s']=0
    with pytest.raises(ValueError):execution_inputs(package,bad)

def test_derived_assets_exclude_reference_robot_and_unselected_dynamic_objects(tmp_path):
    from robot_learning_workbench.engines.isaac.env_cfg import execution_inputs,write_scene_assets
    package,inputs=isaac_engine_package_and_inputs();bound=execution_inputs(package,inputs)
    files=write_scene_assets(package,bound,tmp_path/'native')
    from pxr import Usd
    stage=Usd.Stage.Open(str(files['static']))
    assert not stage.GetPrimAtPath('/Static/robot_gripper_0').IsActive()
    assert not stage.GetPrimAtPath('/Static/cube_blue').IsActive()
    assert not stage.GetPrimAtPath('/Static/cube_red').IsActive()
    assert stage.GetPrimAtPath('/Static/table').IsActive()
    dynamic=Usd.Stage.Open(str(files['objects']['cube_red']))
    assert dynamic.GetDefaultPrim().GetPath().pathString=='/Object'
    assert not files['mounted']  # The synthetic Scene has no link-mounted object.

def test_configuration_rejects_missing_engine_context_before_importing_isaac(tmp_path):
    from robot_learning_workbench.engines.isaac.env_cfg import build_env_cfg
    package,inputs=isaac_engine_package_and_inputs()
    with pytest.raises(ValueError):build_env_cfg(package,None,runtime_directory=tmp_path/'runtime')

def test_restore_preflight_preserves_dtype_and_rejects_partial_or_nonfinite_state():
    import numpy as np
    from robot_learning_workbench.engines.isaac.state import validate_initial
    initial={'articulation':{'robot':{'root_pose':np.array([[0,0,0,1,0,0,0]],np.float32),'root_velocity':np.zeros((1,6),np.float32),'joint_position':np.zeros((1,6),np.float32),'joint_velocity':np.zeros((1,6),np.float32)}},'rigid_object':{'cube_red':{'root_pose':np.array([[0,0,.03,1,0,0,0]],np.float64),'root_velocity':np.zeros((1,6),np.float64)}}}
    result=validate_initial(initial,1,('cube_red',))
    assert result['rigid_object']['cube_red']['root_pose'].dtype==np.float64
    assert result['articulation']['robot']['joint_position'].dtype==np.float32
    result['articulation']['robot']['joint_position'][0,0]=1
    assert initial['articulation']['robot']['joint_position'][0,0]==0
    for kind in ('missing','nan','shape'):
        bad=copy.deepcopy(initial)
        if kind=='missing':bad['rigid_object']={}
        elif kind=='nan':bad['articulation']['robot']['joint_position'][0,0]=np.nan
        else:bad['articulation']['robot']['root_velocity']=np.zeros((1,5))
        with pytest.raises(ValueError):validate_initial(bad,1,('cube_red',))

def test_model_radian_target_preserves_endpoint_without_usd_degree_roundtrip():
    import numpy as np
    from robot_learning_workbench.engines.isaac.mdp import validate_targets
    limits=np.array([[-1.7453265190124512,1.7453265190124512]]*6,np.float32)
    q=limits[:,1][None].copy()
    np.testing.assert_array_equal(validate_targets(q,limits[None]),q)
    np.testing.assert_array_equal(validate_targets(np.nextafter(q,np.float32(np.inf)),limits[None]),q)
    for bad in (q.astype(bool),np.full((1,6),np.nan)):
        with pytest.raises(ValueError):validate_targets(bad,limits[None])

def test_execution_requires_packaged_isaac_usd_without_importer_fallback():
    from robot_learning_workbench.engines.isaac.env_cfg import execution_inputs
    package,inputs=isaac_engine_package_and_inputs()
    from dataclasses import replace
    scene=dict(package.scene);robot=dict(scene['robot']);robot.pop('bindings',None);scene['robot']=robot
    with pytest.raises(ValueError,match='physics-enabled SO101 USD'):
        execution_inputs(replace(package,scene=scene),inputs)

def test_thin_convex_box_uses_exact_primitive_in_derived_isaac_scene():
    from itertools import product
    import numpy as np
    from pxr import Gf, Usd, UsdGeom, UsdPhysics
    from robot_learning_workbench.engines.isaac.env_cfg import _cook_box_as_primitive

    stage = Usd.Stage.CreateInMemory()
    points = [Gf.Vec3f(*point) for point in product((-.06, .06), (-.09, .09), (0., .0002))]
    mesh = UsdGeom.Mesh.Define(stage, '/Support')
    mesh.CreatePointsAttr(points)
    mesh.AddTranslateOp().Set(Gf.Vec3d(1., 2., 3.))
    prim = mesh.GetPrim()
    UsdPhysics.CollisionAPI.Apply(prim)
    UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr('convexHull')

    _cook_box_as_primitive(stage, prim)

    assert prim.IsA(UsdGeom.Cube) and prim.HasAPI(UsdPhysics.CollisionAPI)
    assert not prim.HasAPI(UsdPhysics.MeshCollisionAPI)
    transform = np.asarray(UsdGeom.Xformable(prim).GetLocalTransformation()).T
    np.testing.assert_allclose(np.diag(transform)[:3], [.12, .18, .0002], rtol=1e-7)
    np.testing.assert_allclose(transform[:3, 3], [1., 2., 3.0001], rtol=0, atol=1e-10)


# Isaac schema bootstrap

def test_real_sim_render_process_finds_installed_isaac_usd_without_shell_paths(tmp_path):
    # The Studio launcher supplies project modules, with no USD paths.
    from importlib.metadata import distribution
    root = Path(distribution('isaacsim').locate_file('isaacsim/extscache'))
    has_isaac_path = lambda path: Path(path).is_relative_to(root)
    env = dict(os.environ)
    env.pop('REAL2SIM_USD_PYTHONPATH', None)
    for name in ('PYTHONPATH', 'LD_LIBRARY_PATH'):
        env[name] = os.pathsep.join(path for path in env.get(name, '').split(os.pathsep)
                                    if path and not has_isaac_path(path))
    (tmp_path / 'sitecustomize.py').write_text("""
import sys
from types import ModuleType

if sys.argv[0] == '-m':
    class AppLauncher:
        def __init__(self, **_):
            from pxr import Usd, UsdGeom
            self.stage = Usd.Stage.CreateInMemory()
            camera = UsdGeom.Camera.Define(self.stage, '/Camera')
            assert camera.GetPrim().CanApplyAPI('OmniLensDistortionOpenCvPinholeAPI')
            (root / 'schema-ok').touch()
            raise SystemExit(0)

    from pathlib import Path
    root = Path(sys.argv[-1])
    sys.modules['isaaclab'] = ModuleType('isaaclab')
    module = sys.modules['isaaclab.app'] = ModuleType('isaaclab.app')
    module.AppLauncher = AppLauncher
""", encoding='utf-8')
    env['PYTHONPATH'] = os.pathsep.join(filter(None, (str(tmp_path), env['PYTHONPATH'])))
    result = subprocess.run([sys.executable, '-B', '-c', r'''
import sys
from pathlib import Path
from types import SimpleNamespace
from robot_learning_workbench.robot.render_transport import RenderProcess

output = Path(sys.argv[1])
settings = output / 'settings.json'
settings.write_text('{}')
plan = SimpleNamespace(engine='isaac', output_path=output, scene_identity={},
    resolved_inputs={'scene': {'path': str(output / 'scene.json')},
                     'engine_config': {'path': str(settings)}},
    input_documents={'engine_config':{}},
    effective_settings={'execution': {}})
renderer = RenderProcess(plan, {'sha256': 'test'})
try:
    assert renderer.process.wait(timeout=12) == 0, (renderer.root / 'stdout.log').read_text()
    assert (renderer.root / 'schema-ok').is_file()
finally:
    renderer.close()
''', str(tmp_path)], capture_output=True, text=True, env=env, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr

def test_real_render_worker_registers_lens_schema_before_app_creates_the_first_stage(tmp_path):
    result=subprocess.run([sys.executable,'-B','-c',r'''
import json,sys,time
from pathlib import Path
from types import ModuleType,SimpleNamespace
import numpy as np
from pxr import Usd,UsdGeom
from robot_learning_workbench.data.native import atomic_json
from robot_learning_workbench.robot import render_worker,scene_render,pose_render
from robot_learning_workbench.engines.isaac import env_cfg
root=Path(sys.argv[1]);identity={'source':'synthetic-schema-bootstrap'}
atomic_json(root/'config.json',dict(engine='isaac',scene='',settings='',mapping={},identity=identity))
atomic_json(root/'latest.json',dict(id='live1',q=[0.]*6,requested_ns=time.monotonic_ns()))
state={}
class App:
    def close(self):state['closed']=True
class AppLauncher:
    def __init__(self,**kwargs):
        # Kit creates stages during initialization. Keep that real USD boundary
        # while replacing only the expensive simulator launcher.
        self.app=App();stage=Usd.Stage.CreateInMemory();state['camera']=UsdGeom.Camera.Define(stage,'/Camera');state['stage']=stage
module=ModuleType('isaaclab.app');module.AppLauncher=AppLauncher
sys.modules['isaaclab']=ModuleType('isaaclab');sys.modules['isaaclab.app']=module
scene_render.SceneView=lambda *args,**kwargs:SimpleNamespace(identity=identity,render_type='native',simulation_mode='pose')
k=np.array([[600.,0.,300.],[0.,800.,210.],[0.,0.,1.]])
class Renderer:
    def __enter__(self):
        camera=state['camera'];env_cfg._set_native_pinhole(camera,k,(640,480),env_cfg._pinhole_properties(k,(640,480)))
        assert np.array_equal(env_cfg._native_pinhole_matrix(camera,(640,480)),k)
        return self
    def __exit__(self,*args):pass
    def render(self,q):
        (root/'stop').touch()
        return dict(images={'side':np.zeros((12,16,3),np.uint8)})
pose_render.create_pose_renderer=lambda *args:Renderer()
render_worker.run(root)
assert state['closed'] and not(root/'error.json').exists()
assert json.loads((root/'ready.json').read_text())['ready']
assert json.loads((root/'live-result.json').read_text())['id']=='live1'
''',str(tmp_path)],capture_output=True,text=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),timeout=15)
    assert result.returncode==0,result.stdout+result.stderr

def test_schema_bootstrap_is_repeatable_and_preserves_original_camera_values():
    result=subprocess.run([sys.executable,'-B','-c',r'''
import numpy as np
from pxr import Usd,UsdGeom
from robot_learning_workbench.engines.isaac import env_cfg
env_cfg.prepare_camera_schema()
stage=Usd.Stage.CreateInMemory();camera=UsdGeom.Camera.Define(stage,'/Camera')
k=np.array([[600.,0.,300.],[0.,800.,210.],[0.,0.,1.]])
env_cfg._set_native_pinhole(camera,k,(640,480),env_cfg._pinhole_properties(k,(640,480)))
before=stage.GetRootLayer().ExportToString()
env_cfg.prepare_camera_schema()
assert before==stage.GetRootLayer().ExportToString()
assert np.array_equal(env_cfg._native_pinhole_matrix(camera,(640,480)),k)
'''],capture_output=True,text=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),timeout=15)
    assert result.returncode==0,result.stdout+result.stderr

def test_missing_installed_schema_is_explicit_and_does_not_create_a_fallback(tmp_path):
    result=subprocess.run([sys.executable,'-B','-c',r'''
import importlib.metadata,sys
from pathlib import Path
from types import SimpleNamespace
from robot_learning_workbench.engines.isaac import env_cfg
root=Path(sys.argv[1]);importlib.metadata.distribution=lambda name:SimpleNamespace(locate_file=lambda path:root)
try:env_cfg.prepare_camera_schema()
except RuntimeError as error:assert 'NEEDS_RUNTIME'in str(error)and'omni_lens_distortion'in str(error)
else:raise AssertionError('Missing schema must not use physical aperture/default intrinsics instead')
assert not list(root.iterdir())
''',str(tmp_path)],capture_output=True,text=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),timeout=15)
    assert result.returncode==0,result.stdout+result.stderr

def test_native_package_parser_cannot_freeze_out_the_installed_physx_schema():
    result=subprocess.run([sys.executable,'-B','-c',r'''
from importlib.metadata import distribution
from pathlib import Path
from pxr import Plug,Usd,UsdPhysics
from robot_learning_workbench.engines.isaac.env_cfg import prepare_camera_schema
prepare_camera_schema()
stage=Usd.Stage.CreateInMemory();scene=UsdPhysics.Scene.Define(stage,'/World/Physics').GetPrim()
# Kit discovers these after the Package parser in Source/Stage14. That must
# still work, so the bootstrap must have registered them before this Stage.
root=Path(distribution('isaacsim').locate_file('isaacsim/extscache'))
for path in root.glob('omni.usd.schema.physx-*/plugins/*/resources'):
    Plug.Registry().RegisterPlugins(str(path))
assert scene.CanApplyAPI('PhysxSceneAPI')
assert scene.ApplyAPI('PhysxSceneAPI')
'''],capture_output=True,text=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),timeout=15)
    assert result.returncode==0,result.stdout+result.stderr

# Names used by fixtures imported from the original sections.
package_and_inputs = isaac_engine_package_and_inputs
