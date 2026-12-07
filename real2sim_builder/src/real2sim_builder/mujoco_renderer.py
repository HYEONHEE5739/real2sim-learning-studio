"""Lazy offscreen MuJoCo rendering; software/EGL comparisons use separate workers."""
from functools import lru_cache
import os
import sys
from pathlib import Path
import numpy as np


DEFAULT_MUJOCO_RENDERER = 'software-egl'
_MUJOCO_BACKENDS = {'egl': 'egl', 'software-egl': 'egl', 'osmesa': 'osmesa'}


def _set_mujoco_environment(environment, backend, software):
    environment['MUJOCO_GL'] = environment['PYOPENGL_PLATFORM'] = backend
    if software:
        environment['LIBGL_ALWAYS_SOFTWARE'] = '1'
        mesa = '/usr/share/glvnd/egl_vendor.d/50_mesa.json'
        if Path(mesa).is_file():
            environment['__EGL_VENDOR_LIBRARY_FILENAMES'] = mesa
    else:
        environment.pop('LIBGL_ALWAYS_SOFTWARE', None)
        environment.pop('__EGL_VENDOR_LIBRARY_FILENAMES', None)


def mujoco_environment(mode):
    environment = os.environ.copy()
    _set_mujoco_environment(environment, _MUJOCO_BACKENDS[mode], mode == DEFAULT_MUJOCO_RENDERER)
    return environment


def configure_if_compatible(mode):
    """Set the GL backend before importing MuJoCo, or require an isolated worker."""
    if mode not in _MUJOCO_BACKENDS:
        raise ValueError('Unsupported renderer')
    backend = _MUJOCO_BACKENDS[mode]
    software = mode == DEFAULT_MUJOCO_RENDERER
    if 'mujoco' in sys.modules:
        return (os.environ.get('MUJOCO_GL') == backend
                and (os.environ.get('LIBGL_ALWAYS_SOFTWARE') == '1') == software)
    _set_mujoco_environment(os.environ, backend, software)
    return True


def configure(mode):
    if not configure_if_compatible(mode):
        raise RuntimeError('Change renderer in a new worker process')


def render_scene(scene, *, copy_static=True):
    """Omit unresolved cameras only from the transient render description.

    An uninitialized sensor must not block registered photo renders. Original
    Candidate cameras and all object/geometry completeness checks remain intact.
    """
    import copy
    result=copy.deepcopy(scene) if copy_static else {**scene,'cameras':copy.deepcopy(scene['cameras'])}
    from .scene import value
    for camera in result['cameras']:
        if camera['pose']['value']is None:
            binding=next((r for r in result.get('view_registrations',{}).values()if r.get('camera')==camera['id']and r.get('T_world_camera')is not None and r['status']in('REGISTERED_ESTIMATED','REGISTERED_CALIBRATED')),None)
            if binding:camera.update(frame='world',pose=value(binding['T_world_camera'],'estimated',['transient external Virtual Camera; actual per-view registration overrides it']))
    result['cameras']=[c for c in result['cameras']if all(c[k]['value']is not None for k in('K','pose','distortion'))]
    return result


def partial_render_scene(scene, *, visual_only=False):
    """Project a Candidate onto its renderable objects for visual inspection."""
    import copy
    from .scene import support_relations

    result = copy.deepcopy(scene)
    if visual_only:
        for obj in result['objects']:
            collision = obj['collision']
            if collision['type'] == 'unknown' or (collision['type'] == 'container' and collision['wall']['value'] is None):
                obj['collision_enabled'] = False
    result['objects'] = [
        obj for obj in result['objects']
        if obj['pose']['value'] is not None and obj['dimensions']['value'] is not None
        and obj['visual']['type'] != 'unknown'
        and (not obj.get('collision_enabled', True) or obj['collision']['type'] != 'unknown')
        and all(obj[field]['type']!='container' or obj[field]['wall']['value'] is not None
                for field in ('visual','collision') if field != 'collision' or obj.get('collision_enabled', True))
    ]
    visible = {obj['id'] for obj in result['objects']}
    if 'geometry_constraints' in result:
        constraints = result['geometry_constraints']
        constraints['distances'] = [row for row in constraints.get('distances', [])
                                    if set(row['objects']) <= visible]
        parents = visible | result['frames'].keys()
        constraints['supports'] = {name:row for name,row in support_relations(scene).items()
                                   if name in parents and row['support'] in visible}
        if not constraints['distances'] and not constraints['supports']:
            result.pop('geometry_constraints')
    result.pop('workflow', None)
    return result, sorted({obj['id'] for obj in scene['objects']} - visible)


@lru_cache(maxsize=1)
def _mujoco_srgb_table():
    import numpy as np
    linear = np.arange(256, dtype=float) / 255.
    display = np.where(linear <= .0031308, 12.92 * linear, 1.055 * linear**(1/2.4) - .055)
    return np.rint(np.clip(display, 0, 1) * 255).astype(np.uint8)


def mujoco_display_rgb(rgb):
    """Convert the native uint8 camera buffer to observation/display RGB."""
    return _mujoco_srgb_table()[rgb]


class Renderer:
    def __init__(self,scene,root,scratch,mode=DEFAULT_MUJOCO_RENDERER):
        from copy import deepcopy

        from .exporters.mjcf import export
        scene=render_scene(scene)
        self.mode=mode
        configure(mode)
        import mujoco
        self.mj = mujoco
        self.scene = scene
        # Geometry checks use the compiled snapshot, even as observation poses change.
        self._compiled_assets = deepcopy(scene['assets'])
        self.objects_by_id = {obj['id']: deepcopy(obj) for obj in scene['objects']}
        self.camera_views = {camera['id']: camera for camera in scene['cameras']}
        self.renderers = {}
        self.resolutions = {camera['id']: camera['resolution'] for camera in scene['cameras']}
        scratch=Path(scratch);scratch.mkdir(parents=True,exist_ok=True)
        self.root=root;self.scratch=scratch
        from .cameras import pinhole_scene
        export(pinhole_scene(scene),root,scratch/'scene.xml')
        self.model=mujoco.MjModel.from_xml_path(str(scratch/'scene.xml'));self.data=mujoco.MjData(self.model)
        mujoco.mj_forward(self.model,self.data)

    def update_scene(self,scene):
        """Update one posed observation; asset geometry/units remain compiled."""
        from .cameras import OPTICAL_TO_RENDER, mujoco_intrinsics
        from .scene import world_pose
        from scipy.spatial.transform import Rotation
        from .calibration.geometry import parts
        from .exporters.mjcf import material_parameters
        scene=render_scene(scene,copy_static=False)
        if scene['assets']!=self._compiled_assets:raise ValueError('Renderer geometry changed; recompile explicitly')
        if {o['id']for o in scene['objects']}!=set(self.objects_by_id):raise ValueError('Renderer objects changed; recompile explicitly')
        resized=False
        for obj in scene['objects']:
            old=self.objects_by_id[obj['id']]
            if any(obj[k]!=old[k]for k in('visual','collision')):raise ValueError('Renderer geometry changed; recompile explicitly')
            if obj['dimensions']['value']!=old['dimensions']['value']:
                from .calibration.geometry import dimension_axes
                axes={i for group in dimension_axes(old) for i in group}
                if not axes or any(obj['dimensions']['value'][i]!=old['dimensions']['value'][i] for i in range(3) if i not in axes):
                    raise ValueError('Renderer dimensions are protected or require a new Asset Version')
                resized=True
        if resized:
            # Compile the candidate geometry before replacing the live native model.
            # This refreshes bounding volumes/inertias too; no stale collision bounds.
            replacement=Renderer(scene,self.root,self.scratch,self.mode)
            self.close();self.__dict__.update(replacement.__dict__)
        camera_ids = {camera['id']: self.mj.mj_name2id(self.model, self.mj.mjtObj.mjOBJ_CAMERA, camera['id'])
                      for camera in scene['cameras']}
        if missing := [name for name, cid in camera_ids.items() if cid < 0]:
            raise ValueError('Renderer cameras changed; recompile explicitly: ' + ', '.join(missing))
        for obj in scene['objects']:
            self._body_pose(obj['id'],world_pose(scene,obj))
            for index,part in enumerate(parts(obj,'visual')):
                gid=self.mj.mj_name2id(self.model,self.mj.mjtObj.mjOBJ_GEOM,obj['id']+'_visual_'+str(index))
                self.model.geom_rgba[gid,:3]=part.get('color',obj['color']['value']or[.5]*3)
                mid=self.model.geom_matid[gid]
                if obj.get('material')or 'roughness'in part or 'metallic'in part:
                    if mid<0:raise ValueError('Renderer material changed structurally; recompile explicitly')
                    for key,val in material_parameters(obj,part).items():getattr(self.model,'mat_'+key)[mid]=val
        self.model.vis.headlight.ambient[:]=scene['lights']['ambient']['value']
        for light in scene['lights'].get('sources',[]):
            lid=self.mj.mj_name2id(self.model,self.mj.mjtObj.mjOBJ_LIGHT,'light_'+light['id'])
            if lid<0:raise ValueError('Renderer light changed structurally; recompile explicitly')
            pose=np.asarray(light['pose']['value']);self.model.light_pos[lid]=pose[:3,3];self.model.light_dir[lid]=-pose[:3,2]
            self.model.light_diffuse[lid]=np.asarray(light['color']['value'])*float(light['energy']['value'])/1000
        for camera in scene['cameras']:
            cid=camera_ids[camera['id']]
            pose=world_pose(scene,camera)@OPTICAL_TO_RENDER;q=Rotation.from_matrix(pose[:3,:3]).as_quat()
            self.model.cam_pos[cid]=pose[:3,3];self.model.cam_quat[cid]=np.r_[q[3],q[:3]]
            k=np.asarray(camera['K']['value']);w,h=camera['resolution']
            if self.resolutions[camera['id']]!=[w,h]and camera['id']in self.renderers:self.renderers.pop(camera['id']).close()
            self.resolutions[camera['id']]=[w,h];self.model.cam_resolution[cid]=[w,h];self.model.cam_sensorsize[cid]=[w,h]
            self.model.vis.global_.offwidth=max(self.model.vis.global_.offwidth,w);self.model.vis.global_.offheight=max(self.model.vis.global_.offheight,h)
            self.model.cam_intrinsic[cid]=mujoco_intrinsics(k, (w, h))
        self.camera_views={c['id']:c for c in scene['cameras']}
        self.mj.mj_forward(self.model,self.data)
        self.scene = scene

    def _body_pose(self,name,pose):
        from .scene import transform
        from scipy.spatial.transform import Rotation
        pose=transform(pose);body=self.mj.mj_name2id(self.model,self.mj.mjtObj.mjOBJ_BODY,name)
        if body<0 or self.model.body_parentid[body]!=0:raise ValueError('Static fitting requires a World-root object body')
        q=Rotation.from_matrix(pose[:3,:3]).as_quat();q=np.r_[q[3],q[:3]]
        joint=self.model.body_jntadr[body]
        if joint>=0 and self.model.jnt_type[joint]==self.mj.mjtJoint.mjJNT_FREE:
            address=self.model.jnt_qposadr[joint];self.data.qpos[address:address+7]=np.r_[pose[:3,3],q]
        else:self.model.body_pos[body]=pose[:3,3];self.model.body_quat[body]=q

    def set_object_pose(self,name,pose):
        """Move a World-root object for static mask refinement, without a step.

        Geometry, cameras, frames and robot kinematics stay compiled and fixed.
        This renderer-local operation never writes a Candidate or input file.
        """
        obj=next(o for o in self.scene['objects']if o['id']==name)
        if obj.get('link')or obj['role']=='reference_robot':raise ValueError('Robot pose is locked during object fitting')
        self._body_pose(name,pose);self.mj.mj_forward(self.model,self.data)

    def depth(self,camera):
        """Native optical-Z depth in Scene metres, with no physics step."""
        renderer=self._camera_renderer(camera);renderer.enable_depth_rendering()
        try:
            renderer.update_scene(self.data,camera=camera)
            from .cameras import distort_render
            return distort_render(self.camera_views[camera],renderer.render().copy(),nearest=True)
        finally:renderer.disable_depth_rendering()

    def _camera_renderer(self,camera):
        w,h=self.resolutions[camera]
        if camera not in self.renderers:self.renderers[camera]=self.mj.Renderer(self.model,height=h,width=w)
        return self.renderers[camera]

    def rgb(self,camera):
        renderer=self._camera_renderer(camera);renderer.update_scene(self.data,camera=camera)
        from .cameras import distort_render
        return distort_render(self.camera_views[camera],mujoco_display_rgb(renderer.render()))

    def mask(self,camera,obj,*,unoccluded=False):
        renderer=self._camera_renderer(camera)
        body=self.mj.mj_name2id(self.model,self.mj.mjtObj.mjOBJ_BODY,obj)
        if body<0:raise ValueError('Unknown silhouette object')
        geoms=np.flatnonzero(self.model.geom_bodyid==body)
        groups=self.model.geom_group[geoms].copy()
        option=None
        if unoccluded:
            option=self.mj.MjvOption()
            option.geomgroup[:]=0
            option.geomgroup[5]=1
            names=[self.mj.mj_id2name(self.model,self.mj.mjtObj.mjOBJ_GEOM,int(gid)) for gid in geoms]
            visual=geoms[[bool(name and name.startswith(obj+'_visual_')) for name in names]]
            self.model.geom_group[visual]=5
        renderer.enable_segmentation_rendering()
        try:
            renderer.update_scene(self.data,camera=camera,scene_option=option);seg=renderer.render()
            result=np.zeros(seg.shape[:2],bool)
            for gid in geoms:result|=(seg[:,:,0]==gid)&(seg[:,:,1]==int(self.mj.mjtObj.mjOBJ_GEOM))
            from .cameras import distort_render
            return distort_render(self.camera_views[camera],result,nearest=True)
        finally:
            self.model.geom_group[geoms]=groups
            renderer.disable_segmentation_rendering()

    def visible_silhouettes(self, camera):
        """Render one depth-tested ID image and label actual visual geoms."""
        from .cameras import distort_render
        renderer = self._camera_renderer(camera)
        renderer.enable_segmentation_rendering()
        try:
            renderer.update_scene(self.data, camera=camera)
            seg = renderer.render().copy()
        finally:
            renderer.disable_segmentation_rendering()
        # Label zero represents both unknown geometry and remap border pixels.
        objects = self.scene['objects']
        body_labels = np.zeros(self.model.nbody, dtype=np.int32)
        for label, obj in enumerate(objects, 1):
            body_labels[self.model.body(obj['id']).id] = label
        geom_labels = np.r_[0, np.where(self.model.geom_group == 1, body_labels[self.model.geom_bodyid], 0)].astype(np.int32)
        geoms = (seg[:, :, 1] == int(self.mj.mjtObj.mjOBJ_GEOM)) & (seg[:, :, 0] >= 0)
        ids = geom_labels[np.where(geoms, seg[:, :, 0]+1, 0)]
        warped = distort_render(self.camera_views[camera], ids, nearest=True)
        labels = {}
        for label, obj in enumerate(objects, 1):
            mask = warped == label
            labels[obj['id']] = mask
            if obj['role']=='reference_robot' and obj.get('link') in ('gripper','jaw'):
                labels['robot_gripper']=labels.get('robot_gripper',False) | mask
        return labels

    def close(self):
        for r in self.renderers.values():r.close()
        self.renderers.clear()
    def __enter__(self):return self
    def __exit__(self,*args):self.close()
