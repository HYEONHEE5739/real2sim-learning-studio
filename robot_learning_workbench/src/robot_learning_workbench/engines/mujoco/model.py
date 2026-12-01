"""Load and bind MuJoCo 3.3.7 models from a verified Scene package.

Official APIs: https://mujoco.readthedocs.io/en/3.3.7/python.html
Native position servos: https://mujoco.readthedocs.io/en/3.3.7/XMLreference.html#actuator-position
No engine wrapper, SDK, IK, task runner or original repository runtime access.
"""
from pathlib import Path
from ...robot.calibration import JOINTS, execution_urdf, package_asset
from dataclasses import dataclass
from collections.abc import Mapping
import hashlib,json,xml.etree.ElementTree as ET
import numpy as np
from real2sim_builder.exporters.mjcf_articulation import apply_visual_gamma, robot_xml, transform
from scene_contract.transforms import resolve_transform

@dataclass(frozen=True)
class ModelConfig:
    """Resolved engine inputs, never hidden defaults from an original workspace."""
    initial_joint_rad: tuple
    active_object_ids: tuple
    object_physics: Mapping
    physics_timestep_s: float = 1/300
    decimation: int = 10
    width: int = 640
    height: int = 480
    object_ids: tuple | None = None
    eef_site: str = 'tool0'
    robot_base_body: str = 'base'
    finger_bodies: tuple = ()
    visual_color_gamma: float = 1.0


@dataclass(frozen=True)
class ModelBindings:
    scene_identity: object
    model_sha256: str
    urdf_sha256: str
    joint_ids: tuple
    q_indices: tuple
    v_indices: tuple
    actuator_ids: tuple
    limits: np.ndarray
    initial_joint_rad: np.ndarray
    dynamic_objects: tuple
    object_indices: Mapping
    object_body_ids: Mapping
    eef_id: int
    finger_body_ids: tuple
    finger_geom_ids: tuple
    camera_ids: Mapping
    world_from_robot_base: np.ndarray
    decimation: int
    width: int
    height: int
    collision_sources: Mapping


def build_model(scene, prepared, *, projection_adapter=False, pose_only=False):
    """Compile the package's authored geometry with one real calibrated SO101.

    `prepared` is a resolved ModelConfig (or PreparedRun effective_settings['mujoco']
    carrying exactly those constructor fields). No original project path is read.
    """
    import mujoco
    if isinstance(prepared,ModelConfig):cfg=prepared
    elif hasattr(prepared,'effective_settings') and isinstance(prepared.effective_settings.get('mujoco'),Mapping):cfg=ModelConfig(**prepared.effective_settings['mujoco'])
    else:raise ValueError('Explicit resolved MuJoCo ModelConfig required; Recipe engine preparation is not implicit')
    raw_initial=np.asarray(cfg.initial_joint_rad)
    if raw_initial.dtype.kind not in 'fiu':raise ValueError('Numeric model radians required; bool/string units are invalid')
    initial=raw_initial.astype(float)
    if initial.shape!=(6,) or not np.isfinite(initial).all() or tuple(scene.scene['robot']['joint_order'])!=tuple(JOINTS):raise ValueError('Exact finite SO101 model-radian joint order required')
    if type(cfg.decimation) is not int or cfg.decimation<1 or not np.isfinite(cfg.physics_timestep_s) or not 0<cfg.physics_timestep_s<=.01:raise ValueError('Invalid physics/control clock')
    if type(cfg.width) is not int or type(cfg.height) is not int or min(cfg.width,cfg.height)<1:raise ValueError('Invalid image resolution')
    if len(set(cfg.active_object_ids))!=len(cfg.active_object_ids) or any(name not in scene.scene['objects'] or scene.scene['objects'][name]['role']!='task_object' for name in cfg.active_object_ids):raise ValueError('Invalid active object selection')
    if pose_only and cfg.active_object_ids:
        raise ValueError('Native Pose does not start with dynamic objects')
    if cfg.object_ids is not None and (len(set(cfg.object_ids))!=len(cfg.object_ids) or not set(cfg.active_object_ids)<=set(cfg.object_ids) or any(name not in scene.scene['objects'] or scene.scene['objects'][name]['role'] not in ('task_object','receptacle') for name in cfg.object_ids)):raise ValueError('Explicit task object selection is invalid')
    if scene.scene['robot'].get('bindings',{}).get('mujoco',{}).get('asset_path'):
        if cfg.visual_color_gamma != 1.0:
            raise ValueError('Packaged MJCF must declare its own materials; runtime visual_color_gamma is unsupported')
        return build_native_model(scene,cfg,pose_only=pose_only)
    from real2sim_builder.exporters.mjcf_articulation import assemble_scene_xml

    output, model_sha, limits, urdf, base = assemble_scene_xml(
        scene, cfg, projection_adapter=projection_adapter, pose_only=pose_only)
    if np.any(initial<limits[:,0]) or np.any(initial>limits[:,1]):raise ValueError('Initial joints outside model limits')
    model = mujoco.MjModel.from_xml_string(ET.tostring(output, encoding='unicode'))
    def ids(kind,names):
        result=tuple(int(mujoco.mj_name2id(model,kind,name)) for name in names)
        if any(i<0 for i in result):raise ValueError('Compiled model binding missing')
        return result
    joints=ids(mujoco.mjtObj.mjOBJ_JOINT,JOINTS);actuators=ids(mujoco.mjtObj.mjOBJ_ACTUATOR,['target_'+name for name in JOINTS]);objects_ids={name:model.body(name).id for name in scene.scene['objects'] if mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,name)>=0}
    dynamic = tuple(cfg.active_object_ids)
    object_indices={name:(int(model.jnt_qposadr[model.joint('object_free_'+name).id]),int(model.jnt_dofadr[model.joint('object_free_'+name).id])) for name in dynamic}
    for value in (initial,limits,base):value.setflags(write=False)
    finger_bodies=ids(mujoco.mjtObj.mjOBJ_BODY,['robot_gripper','robot_jaw']);finger_geom_ids=tuple(i for i in range(model.ngeom) if model.geom_bodyid[i] in finger_bodies and model.geom_contype[i])
    return model,ModelBindings(scene.identity,model_sha,hashlib.sha256(urdf.read_bytes()).hexdigest(),joints,tuple(map(int,model.jnt_qposadr[list(joints)])),tuple(map(int,model.jnt_dofadr[list(joints)])),actuators,limits,initial,dynamic,object_indices,objects_ids,model.site('tool0').id,finger_bodies,finger_geom_ids,{name:model.camera(name).id for name in scene.scene['cameras']},base,cfg.decimation,cfg.width,cfg.height,scene.scene['robot'].get('collision',{}))


def build_native_model(package,cfg,*,pose_only=False):
    """Bind a declared articulated MJCF directly; no v8 geometry reconstruction."""
    import mujoco
    binding=package.scene['robot']['bindings']['mujoco'];path=package_asset(package,binding['asset_path'])
    from scene_contract.objects import present_objects
    present=set(package.scene['objects'] if pose_only else present_objects(package.scene,cfg.active_object_ids))
    modular = 'modules' in binding
    if modular:
        if cfg.object_physics:
            raise ValueError('Modular MJCF uses the published object physics')
        if cfg.object_ids is not None and any(
                name not in cfg.object_ids and obj['role'] == 'receptacle'
                for name, obj in package.scene['objects'].items() if name in present):
            raise ValueError('Modular MJCF retains the published receptacles; select recipe objects to change membership')
        model, identity = _load_modular_model(package, path, binding['modules'], present)
        if not np.isclose(model.opt.timestep, cfg.physics_timestep_s, rtol=1e-12, atol=0):
            raise ValueError('Execution timestep differs from the published MJCF')
        if any(tuple(package.scene['cameras'][name]['resolution']) != (cfg.width, cfg.height)
               for name in ('side', 'wrist') if name in package.scene['cameras']):
            raise ValueError('Execution image dimensions differ from the published MJCF cameras')
    else:
        excluded=set(package.scene['objects'])-present
        if excluded:
            spec=mujoco.MjSpec.from_file(str(path))
            for name in excluded:
                body=spec.body(package.scene['objects'][name].get('bindings',{}).get('mujoco',{}).get('body_name',name))
                if body is not None:spec.delete(body)
            model=spec.compile()
        else:model=mujoco.MjModel.from_xml_path(str(path))
        model.opt.timestep=cfg.physics_timestep_s
        identity=hashlib.sha256((package.identity.manifest_sha256+json.dumps({'settings':dict(cfg.__dict__)},sort_keys=True)).encode()).hexdigest()
    def required(kind,name):
        index=mujoco.mj_name2id(model,kind,name)
        if index<0:raise ValueError('Declared MJCF is missing '+name)
        return index
    joints=tuple(required(mujoco.mjtObj.mjOBJ_JOINT,n)for n in JOINTS)
    if any(model.jnt_type[i]!=mujoco.mjtJoint.mjJNT_HINGE for i in joints):raise ValueError('SO101 MJCF requires six revolute model-radian joints')
    limits=np.asarray([model.jnt_range[i]for i in joints]);initial=np.asarray(cfg.initial_joint_rad,dtype=float)
    if initial.shape!=(6,)or not np.isfinite(initial).all()or np.any(initial<limits[:,0])or np.any(initial>limits[:,1]):raise ValueError('Initial joint state differs from MJCF limits')
    actuators=[]
    for joint in joints:
        matching=[i for i in range(model.nu)if model.actuator_trntype[i]==mujoco.mjtTrn.mjTRN_JOINT and model.actuator_trnid[i,0]==joint]
        if len(matching)!=1:raise ValueError('MJCF needs one position actuator for '+mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_JOINT,joint))
        index=matching[0]
        # Position servos use a restoring position bias; velocity/torque actuators
        # cannot consume an absolute-radian Target merely because dimensions fit.
        if model.actuator_biastype[index]!=mujoco.mjtBias.mjBIAS_AFFINE or model.actuator_gainprm[index,0]<=0 or not np.isclose(model.actuator_biasprm[index,1],-model.actuator_gainprm[index,0])or not np.array_equal(model.actuator_gear[index],np.array([1.,0,0,0,0,0])):raise ValueError('Declared MJCF actuator must consume absolute model radians with unit joint gear')
        actuators.append(index)
    objects={n:required(mujoco.mjtObj.mjOBJ_BODY,o.get('bindings',{}).get('mujoco',{}).get('body_name',n))for n,o in package.scene['objects'].items()if n in present and o['role']!='reference_robot'}
    indices={}
    for name in cfg.active_object_ids:
        body=objects[name];joint=model.body_jntadr[body]
        if model.body_jntnum[body]!=1 or model.jnt_type[joint]!=mujoco.mjtJoint.mjJNT_FREE:raise ValueError(name+': selected moving object needs a free joint in MJCF')
        indices[name]=(int(model.jnt_qposadr[joint]),int(model.jnt_dofadr[joint]))
    for i,actuator in enumerate(actuators):
        if model.actuator_ctrllimited[actuator]:limits[i]=[max(limits[i,0],model.actuator_ctrlrange[actuator,0]),min(limits[i,1],model.actuator_ctrlrange[actuator,1])]
    if np.any(limits[:,0]>limits[:,1])or np.any(initial<limits[:,0])or np.any(initial>limits[:,1]):raise ValueError('Initial state/actuator control ranges have no valid model intersection')
    fingers=tuple(required(mujoco.mjtObj.mjOBJ_BODY,n)for n in binding.get('finger_bodies',cfg.finger_bodies))
    camera_names = package.scene['cameras'] if modular else ('side','wrist')
    cameras={n:required(mujoco.mjtObj.mjOBJ_CAMERA,n)for n in camera_names}
    base=resolve_transform(package.scene['frames'],source='robot_base',target='world');urdf=execution_urdf(package)
    reference=mujoco.MjData(model);reference.qpos[[int(model.jnt_qposadr[i])for i in joints]]=initial;mujoco.mj_forward(model,reference)
    base_id=required(mujoco.mjtObj.mjOBJ_BODY,binding.get('base_body',cfg.robot_base_body));actual=np.eye(4);actual[:3,3]=reference.xpos[base_id];actual[:3,:3]=reference.xmat[base_id].reshape(3,3)
    if not np.allclose(actual,base,rtol=0,atol=1e-6):raise ValueError('Native MJCF robot base differs from declared Scene robot_base frame')
    eef_id=required(mujoco.mjtObj.mjOBJ_SITE,binding.get('eef_site',cfg.eef_site))
    if not modular:
        model.site_rgba[eef_id,3]=0  # Legacy authored sites can be visible.
    return model,ModelBindings(package.identity,identity,hashlib.sha256(urdf.read_bytes()).hexdigest(),joints,tuple(int(model.jnt_qposadr[i])for i in joints),tuple(int(model.jnt_dofadr[i])for i in joints),tuple(actuators),limits,initial,tuple(cfg.active_object_ids),indices,objects,eef_id,fingers,tuple(i for i in range(model.ngeom)if model.geom_bodyid[i]in fingers and model.geom_contype[i]),cameras,base,cfg.decimation,cfg.width,cfg.height,{})


def _load_modular_model(package, entry, modules, present):
    import mujoco
    from tempfile import TemporaryDirectory

    selected = [row['asset_path'] for name, row in modules['objects'].items() if name in present]
    includes = [modules['base']['asset_path'], *selected]
    files = [package_asset(package, name) for name in includes]
    if len(selected) == len(modules['objects']):
        model = mujoco.MjModel.from_xml_path(str(entry))
    else:
        wrapper = ET.Element('mujoco', model='so101_scene')
        # MuJoCo 3.3.7 resolves assets relative to the entry XML and included
        # files. One explicit assetdir makes the modules safe to load from
        # an unrelated temporary directory without copying dependencies.
        ET.SubElement(wrapper, 'compiler', assetdir=str(package.root))
        for file in files:
            ET.SubElement(wrapper, 'include', file=str(file))
        with TemporaryDirectory(prefix='workbench-mjcf-') as temp:
            path = Path(temp) / 'scene.xml'
            ET.ElementTree(wrapper).write(path, encoding='utf-8')
            model = mujoco.MjModel.from_xml_path(str(path))
    identity = hashlib.sha256(json.dumps([package.identity.manifest_sha256, includes]).encode()).hexdigest()
    return model, identity
