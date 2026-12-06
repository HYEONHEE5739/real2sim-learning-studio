"""Read-only MuJoCo model and mouse interaction for the Recipe placement editor."""
from copy import deepcopy
from dataclasses import replace
from itertools import product
import math
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation
from scene_contract.objects import spawn_mode
from scene_contract.package import load_scene
from scene_contract.transforms import resolve_transform

from ...robot.calibration import package_asset
from ...tasks import placement
from .model import ModelConfig, build_model
from .rendering import camera_rgb
from .state import restore_episode

BOX_CORNERS = np.array(list(product((-1.,1.),repeat=3)))
BOX_EDGES = tuple((i,i^bit) for i in range(8) for bit in (1,2,4) if not i&bit)


def yaw_degrees(rotation):
    degrees=math.degrees(math.atan2(rotation[1,0],rotation[0,0])) % 360.
    return 0. if degrees>=360.-1e-10 else degrees


def orientation_at_yaw(rotation,degrees):
    delta=math.radians(degrees-yaw_degrees(rotation))
    return placement.yaw_matrix(delta)@rotation



def load_revision(path, revision=None):
    """Resolve the same registered revision as Prepare, without binding hardware."""
    from real2sim_builder.project import Project
    from ...scene_preparation import registered_scene

    path = Path(path).resolve()
    if path.is_dir():
        return registered_scene(Project(path, read_only=True), revision)[0]
    if revision:
        root = next((p for p in path.parents if (p/'project.yaml').is_file()), None)
        if root is None:
            raise ValueError('Scene Revision requires a registered Scene project')
        package, inputs = registered_scene(Project(root, read_only=True), revision)
        if path != Path(inputs['scene']):
            raise ValueError('Recipe Scene path and Revision differ')
        return package
    return load_scene(path)


def image_ray(camera, u, v, aspect):
    """Invert the averaged MuJoCo GL frustum at fractional image coordinates."""
    forward = np.asarray(camera.forward, dtype=float)
    up = np.asarray(camera.up, dtype=float)
    right = np.cross(forward, up)
    height = camera.frustum_top - camera.frustum_bottom
    x = camera.frustum_center + (u - .5) * height * aspect
    y = camera.frustum_top - v * height
    origin = np.asarray(camera.pos, dtype=float)
    offset = right*x + up*y
    if camera.orthographic:
        return origin + offset, forward
    direction = forward*camera.frustum_near + offset
    return origin, direction/np.linalg.norm(direction)


def plane_hit(origin, direction, world_from_plane):
    normal = world_from_plane[:3, 2]
    divisor = normal @ direction
    if abs(divisor) < 1e-8:
        return None
    distance = normal @ (world_from_plane[:3, 3] - origin) / divisor
    return origin + direction*distance if distance > 0 else None


def constrain_xy(xy, polygon):
    """Project an outside point onto the nearest edge of a convex CCW region."""
    edge = np.roll(polygon, -1, axis=0) - polygon
    delta = xy - polygon
    if np.all(edge[:, 0]*delta[:, 1] - edge[:, 1]*delta[:, 0] >= -1e-10):
        return xy
    length = np.sum(edge*edge, axis=1)
    fraction = np.clip(np.divide(np.sum(delta*edge, axis=1), length,
                                 out=np.zeros_like(length), where=length > 0), 0, 1)
    points = polygon + edge*fraction[:, None]
    return points[np.argmin(np.linalg.norm(points - xy, axis=1))]


class PlacementPreview:
    def __init__(self, package, objects):
        import json
        import mujoco

        self.mj = mujoco
        self.package = package
        self.scene = package.scene
        self.objects = deepcopy(objects)
        if any(not isinstance(row,dict) or not isinstance(row.get('placement'),dict)
               or not isinstance(row['placement'].get('function'),str)
               or not isinstance(row['placement'].get('params',{}),dict)
               for row in self.objects.values()):
            raise ValueError('Recipe objects의 placement.function과 params를 확인하세요.')
        self.specs = {name: obj for name, obj in self.scene['objects'].items() if obj['role'] != 'reference_robot'}
        self.editable = tuple(name for name, obj in self.specs.items()
                              if obj['role'] == 'task_object' and spawn_mode(obj) == 'recipe')
        self.authored = {name: self.frame(obj['frame_id']) for name, obj in self.specs.items()}
        self.poses = dict(self.authored)
        self.excluded = {}
        self.warning = ''
        self.selected = None
        self.surfaces = {}
        for support, record in self.scene['supports'].items():
            frame = record.get('placement_frame_id', record.get('frame_id'))
            try:
                placement.surface_geometry(package, support, frame)
            except ValueError:
                continue
            self.surfaces[support] = (support, frame, None)
            if 'object_id' in record:
                for name, spec in self.specs.items():
                    if spec['role'] != 'workspace':
                        continue
                    try:
                        placement.surface_geometry(package, support, spec['frame_id'], name)
                    except ValueError:
                        continue
                    self.surfaces[f'{support} / {name}'] = (support, spec['frame_id'], name)
        if set(self.objects) - set(self.editable):
            self.warning = '편집기에서 지원하지 않는 Recipe 물체는 YAML에 그대로 유지됩니다.'
        profile = {}
        if any(entry.path == 'execution_profiles.json' for entry in package.files):
            profile = json.loads(package_asset(package, 'execution_profiles.json').read_text()).get('mujoco', {}).get('physics', {})
        self.config = ModelConfig(initial_joint_rad=tuple(profile.get('initial_joint_rad', (0.,)*6)),
                                  active_object_ids=(), object_physics={}, physics_timestep_s=profile.get('physics_timestep_s', 1/300))
        self.view = 'Side Cam'
        self.top_span = .50
        self.cameras = {name: mujoco.MjvCamera() for name in ('3D Free','Top-Down','Side Cam')}
        center = np.mean([self.authored[n][:3, 3] for n in self.editable], axis=0) if self.editable else np.zeros(3)
        for name, camera in self.cameras.items():
            camera.lookat[:] = center
            camera.distance = .60
            camera.azimuth, camera.elevation = ((90, -90) if name == 'Top-Down' else (136, -32))
        self.cameras['Side Cam'].type = mujoco.mjtCamera.mjCAMERA_FIXED
        self.renderer = None
        self.option = mujoco.MjvOption()
        self.parameter_cache = {}
        self.drag = None
        self.blank_press = None
        self.area_start = None
        self.rebuild()
        for name in self.editable:
            if name in self.objects:
                try:
                    self.restore(name)
                except (ValueError, KeyError, TypeError) as error:
                    self.warning = f'{name} · {error}'

    def close(self):
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None

    def frame(self, name):
        return resolve_transform(self.scene['frames'], source=name, target='world')

    def rebuild(self):
        ids = tuple(n for n in self.objects if n in self.specs and self.specs[n]['role']=='task_object')
        model, bindings = build_model(self.package, replace(self.config, active_object_ids=ids))
        data = self.mj.MjData(model)
        restore_episode(model,data,bindings,None)
        self.close()
        self.model, self.data, self.bindings = model, data, bindings
        self.free_fovy = model.vis.global_.fovy
        self.cameras['Side Cam'].fixedcamid = self.bindings.camera_ids['side']
        for name in self.bindings.object_indices:
            self.set_pose(name, self.poses[name], forward=False)
        self.mj.mj_forward(self.model,self.data)

    def set_pose(self, name, world, *, forward=True):
        self.poses[name] = world
        index = self.bindings.object_indices.get(name)
        if index is not None:
            q, _ = index
            x, y, z, w = Rotation.from_matrix(world[:3,:3]).as_quat()
            self.data.qpos[q:q+7] = [*world[:3,3],w,x,y,z]
            if forward:
                self.mj.mj_forward(self.model,self.data)

    def options(self, name):
        decl = self.objects.get(name, {}).get('placement', {})
        return decl.get('function', ''), decl.get('params', {})

    def surface(self, name):
        _, params = self.options(name)
        match = next((key for key, (support, _, surface) in self.surfaces.items()
                      if (support, surface)==(params.get('support'), params.get('surface_object'))), None)
        if match:
            return match
        if params.get('workspace'):
            candidate = f"{params.get('support')} / {params['workspace']}"
            if candidate in self.surfaces:
                return candidate
        return self.authored_surface(name)

    def authored_surface(self,name):
        for key in reversed(self.surfaces):
            support, frame, overlay = self.surfaces[key]
            if overlay:
                plane, region = placement.surface_geometry(self.package, support, frame, overlay)
                point = np.linalg.solve(self.frame(frame)@plane, self.authored[name][:,3])[:2]
                if np.allclose(point,constrain_xy(point,region),atol=1e-9,rtol=0):
                    return key
        return next(iter(self.surfaces), None)

    def contact(self, name, surface=None):
        key = surface or self.surface(name)
        if key not in self.surfaces:
            raise ValueError('Scene에 편집 가능한 충돌 지지면이 없습니다.')
        support, default_frame, overlay = self.surfaces[key]
        function, old = self.options(name)
        frame = old.get('frame',default_frame) if surface is None else default_frame
        margin = old.get('margin_m', 0.)
        separation = old.get('separation_m', 0.)
        center_distance = old.get('min_center_distance_m', 0.)
        if function=='placement.random_workspace':
            margin,separation=0.,0.
        cache_key=(name,frame,key,margin,separation,center_distance)
        if cache_key not in self.parameter_cache:
            params = placement.SurfaceParams(name,frame,support,surface_object=overlay,
                                             margin_m=margin,separation_m=separation,
                                             min_center_distance_m=center_distance)
            placement.validate_params(params,self.package)
            self.parameter_cache[cache_key] = params
        return self.parameter_cache[cache_key]

    def restore(self, name):
        function, old = self.options(name)
        if not function:
            return
        xy = old.get('xy_m')
        rotation = old.get('orientation')
        if 'yaw_rad' in old and function!='placement.random_workspace':
            if rotation is not None:
                raise ValueError('yaw_rad와 orientation 중 하나를 지정하세요.')
            rotation=placement.yaw_matrix(old['yaw_rad'])
        if function in ('placement.fixed_xy','placement.random_xy') and old.get('rules') != placement.CONTACT_RULE:
            # Preserve legacy clearance, orientation and bounding-box behaviour on reopen.
            values = {k:v for k,v in old.items() if k in ('frame','support','rules','margin_m','separation_m','clearance_m')}
            params = placement.PlacementParams(object=name,**values)
            placement.validate_params(params,self.package)
            if xy is None:
                xy = params._context['support_pose'][:2,3]
            request = placement.PlacementRequest(name,params.frame,params.support,xy_m=xy,orientation=rotation)
            pose = placement.fixed_xy(request,params=params).pose
        elif function == 'placement.random_workspace':
            values = {k:v for k,v in old.items() if k in ('frame','support','workspace','rules','separation_m','yaw_rad')}
            params = placement.WorkspaceParams(object=name,**values)
            placement.validate_params(params,self.package)
            context = params._context
            xy = np.mean(context['bounds'],axis=0)
            pose = placement.contact_pose(context['parts'],context['rotation'],xy,context['support_pose'])[0]
        elif function in ('placement.contact_fixed_xy','placement.contact_random_xy','placement.surface_fixed_xy','placement.surface_random_xy') or old.get('rules')==placement.CONTACT_RULE:
            params = self.contact(name)
            context = params._context
            rotation = context['object_pose'][:3,:3] if rotation is None else np.asarray(rotation)
            if xy is None:
                bounds=old.get('bounds_m')
                region=placement.placement_region(context,rotation,replace_context(params,bounds))
                xy=region.mean(axis=0)
            pose = placement.contact_pose(context['parts'],rotation,xy,context['support_pose'])[0]
        else:
            raise ValueError('사용자 정의 placement는 YAML을 유지하며 원래 Scene 위치를 표시합니다.')
        self.set_pose(name,self.frame(params.frame)@pose)

    def edit(self, name, *, surface=None, mode=None, xy=None, bounds=None, original=False, yaw_deg=None):
        if name not in self.objects or name not in self.editable:
            raise ValueError('Recipe에 포함된 조작 물체를 선택하세요.')
        if original:surface = self.authored_surface(name)
        params = self.contact(name,surface)
        previous, old = self.options(name)
        same_surface = surface is None
        mode = mode or ('random' if 'random' in previous else 'fixed')
        source = self.authored[name] if original else self.poses[name]
        input_pose = np.linalg.solve(self.frame(params.frame), source)
        rotation = input_pose[:3,:3]
        if yaw_deg is not None:
            rotation=orientation_at_yaw(rotation,yaw_deg)
        yaw_rad=math.radians(yaw_degrees(rotation))
        upright=placement.yaw_matrix(yaw_rad)
        save_yaw=np.allclose(rotation,upright,atol=1e-10,rtol=0) and (
            yaw_deg is not None or ('yaw_rad' in old and not original))
        if save_yaw:
            rotation=upright
        limits = placement.placement_region(params._context,rotation,params)
        xy = constrain_xy(input_pose[:2,3] if xy is None else np.array(xy),limits)
        values = dict(frame=params.frame,support=params.support,rules=placement.CONTACT_RULE)
        if params.surface_object:
            values['surface_object'] = params.surface_object
        for key in ('margin_m','separation_m','min_center_distance_m'):
            if key in old and previous != 'placement.random_workspace':
                values[key] = old[key]
        if save_yaw:
            values['yaw_rad']=yaw_rad
        elif not np.allclose(rotation,params._context['object_pose'][:3,:3],atol=1e-9,rtol=0):
            values['orientation'] = rotation.tolist()
        if mode=='random':
            if bounds is None and same_surface:
                bounds = old.get('bounds_m')
            if bounds is None:
                bounds = np.array([limits.min(axis=0),limits.max(axis=0)])
            bounds = np.asarray(bounds,float)
            if bounds.shape!=(2,2) or not np.isfinite(bounds).all() or np.any(bounds[0]>=bounds[1]):
                raise ValueError('Random Area는 X/Y 최소값이 최대값보다 작아야 합니다.')
            # Clip the editable rectangle to the safe domain while keeping the sampler's polygon check.
            bounds = np.array([np.maximum(bounds[0],limits.min(axis=0)),np.minimum(bounds[1],limits.max(axis=0))])
            region=placement.placement_region(params._context,rotation,replace_context(params,bounds.tolist()))
            xy = region.mean(axis=0)
            values['bounds_m'] = bounds.tolist()
        else:
            values['xy_m'] = xy.tolist()
        pose = placement.contact_pose(params._context['parts'],rotation,xy,params._context['support_pose'])[0]
        self.objects[name]['placement'] = {'function':f'placement.{mode}_xy','params':values}
        self.set_pose(name,self.frame(params.frame)@pose)
        self.warning = ''

    def selected_yaw(self):
        name=self.selected
        if name not in self.editable or name not in self.objects or not self.surface(name):
            return None
        function,params=self.options(name)
        if function not in placement.XY_FUNCTIONS and function!='placement.random_workspace':
            return None
        frame=params.get('frame')
        if frame not in self.scene['frames']:
            return None
        local_rotation=self.frame(frame)[:3,:3].T@self.poses[name][:3,:3]
        return yaw_degrees(local_rotation)

    def rotate(self, *, degrees=None, step=0, snap=False):
        current=self.selected_yaw()
        if current is None:
            return
        if degrees is None:
            anchor=90*math.floor((current+45)/90) if snap else current
            degrees=anchor+step
        degrees%=360.
        name=self.selected
        function,params=self.options(name)
        if function=='placement.random_workspace' or (
            function in ('placement.fixed_xy','placement.random_xy') and params.get('rules')!=placement.CONTACT_RULE
        ):
            # An angle change keeps a saved Workspace sampler or legacy clearance.
            entry=self.objects[name]['placement']
            values={key:value for key,value in params.items() if key not in ('yaw_rad','orientation')}
            yaw=math.radians(degrees)
            local=self.frame(params['frame'])[:3,:3].T@self.poses[name][:3,:3]
            if np.allclose(local,placement.yaw_matrix(math.radians(current)),atol=1e-10,rtol=0):
                values['yaw_rad']=yaw
            else:
                values['orientation']=orientation_at_yaw(local,degrees).tolist()
            self.objects[name]['placement']={**entry,'params':values}
            try:
                self.restore(name)
            except (ValueError,KeyError,TypeError):
                self.objects[name]['placement']=entry
                raise
        else:
            self.edit(name,yaw_deg=degrees)
        self.warning=''

    def select(self,name):
        self.selected=name
        self.warning=''

    def pick(self,u,v):
        origin,ray=self.ray(u,v)
        geom=np.empty(1,dtype=np.int32)
        if self.mj.mj_ray(self.model,self.data,origin,ray,self.option.geomgroup,1,-1,geom)<0:
            return None
        body=int(self.model.geom_bodyid[geom[0]])
        while body:
            name=next((key for key,index in self.bindings.object_body_ids.items() if index==body),None)
            if name:return name
            body=int(self.model.body_parentid[body])
        return None

    def ray(self,u,v):
        camera=self.mj.mjv_averageCamera(*self.renderer.scene.camera)
        return image_ray(camera,u,v,self.renderer.width/self.renderer.height)

    def hit(self,u,v):
        params=self.contact(self.selected)
        world_from_frame=self.frame(params.frame)
        point=plane_hit(*self.ray(u,v),world_from_frame@params._context['support_pose'])
        return None if point is None else np.linalg.solve(world_from_frame,np.r_[point,1])[:2]

    def pointer(self, phase, u, v, *, button='', area=False):
        name=self.selected
        if phase=='press':
            self.drag=None
            self.blank_press=None
            self.area_start=None
            if button=='left' and area and name in self.objects:
                self.area_start=self.hit(u,v)
                return
            hit=self.pick(u,v) if button=='left' else None
            if hit:
                self.select(hit)
                if hit in self.objects and hit in self.editable and self.surface(hit) and 'random' not in self.options(hit)[0]:
                    point=self.hit(u,v)
                    if point is not None:
                        frame=self.contact(hit).frame
                        center=np.linalg.solve(self.frame(frame),self.poses[hit][:,3])[:2]
                        self.drag=('object',center-point)
            else:
                if button=='left':self.blank_press=(u,v)
                if self.view!='Side Cam':
                    self.drag=('pan' if button!='left' or self.view=='Top-Down' else 'orbit',(u,v))
        elif phase=='move' and self.drag:
            if self.blank_press and self.pointer_distance(u,v,self.blank_press)>=3:
                self.blank_press=None
            kind,start=self.drag
            if kind=='object':
                point=self.hit(u,v)
                if point is not None:self.edit(name,xy=point+start)
            else:
                action=self.mj.mjtMouse.mjMOUSE_MOVE_H if kind=='pan' else self.mj.mjtMouse.mjMOUSE_ROTATE_H
                aspect=self.renderer.width/self.renderer.height
                self.mj.mjv_moveCamera(self.model,action,(u-start[0])*aspect,v-start[1],
                                       self.renderer.scene,self.cameras[self.view])
                self.drag=(kind,(u,v))
        elif phase=='release':
            start,self.area_start=self.area_start,None
            self.drag=None
            blank,self.blank_press=self.blank_press,None
            if blank is not None and self.pointer_distance(u,v,blank)<3:
                self.select(None)
            if start is not None:
                end=self.hit(u,v)
                if end is not None and np.all(np.abs(start-end)>=.0001):
                    self.edit(name,mode='random',bounds=[np.minimum(start,end).tolist(),np.maximum(start,end).tolist()])

    def pointer_distance(self,u,v,start):
        return math.hypot((u-start[0])*self.renderer.width,(v-start[1])*self.renderer.height)

    def toggle(self,name,enabled):
        if name not in self.editable:
            raise ValueError('고정 Scene 물체는 Recipe에서 제외할 수 없습니다.')
        entry=self.objects.get(name)
        previous_pose=self.poses[name]
        try:
            if enabled and entry is None:
                if name in self.excluded:
                    self.objects[name],self.poses[name]=self.excluded[name]
                else:
                    self.objects[name]={}
                    self.edit(name,original=True)
            elif not enabled:
                self.objects.pop(name,None)
                self.poses[name]=self.authored[name]
            self.rebuild()
        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
            if entry is None:self.objects.pop(name,None)
            else:self.objects[name]=entry
            self.poses[name]=previous_pose
            raise
        if enabled:self.excluded.pop(name,None)
        elif entry is not None:self.excluded[name]=(entry,previous_pose)
        self.selected=name

    def draw(self):
        if self.renderer is None:
            width,height=self.bindings.width,self.bindings.height
            self.model.vis.global_.offwidth=max(self.model.vis.global_.offwidth,width)
            self.model.vis.global_.offheight=max(self.model.vis.global_.offheight,height)
            self.renderer=self.mj.Renderer(self.model,width=width,height=height)
        # MuJoCo 3.3.7 uses the global flag for the free-camera projection.
        self.model.vis.global_.orthographic = int(self.view=='Top-Down')
        # Orthographic fovy is the visible vertical span in metres.
        self.model.vis.global_.fovy = self.top_span if self.view=='Top-Down' else self.free_fovy
        decorate=self.decorations if self.selected is not None else None
        return camera_rgb(self.renderer,self.data,self.cameras[self.view],option=self.option,decorate=decorate)

    def zoom(self, delta):
        if self.view=='Top-Down':
            self.top_span=float(np.clip(self.top_span*np.exp(delta),.025,4.))
        elif self.view=='3D Free':
            self.mj.mjv_moveCamera(self.model,self.mj.mjtMouse.mjMOUSE_ZOOM,0,delta,
                                   self.renderer.scene,self.cameras[self.view])

    def check_settling(self):
        name=self.selected
        if name not in self.bindings.object_indices:
            raise ValueError('Recipe에 포함된 조작 물체를 선택하세요.')
        probe=self.mj.MjData(self.model)
        probe.qpos[:]=self.data.qpos
        probe.ctrl[:]=self.data.ctrl
        self.mj.mj_forward(self.model,probe)
        for _ in range(120):
            self.mj.mj_step(self.model,probe)
        body=self.bindings.object_body_ids[name]
        displacement=np.linalg.norm(probe.xpos[body]-self.data.xpos[body])
        _,v=self.bindings.object_indices[name]
        speed=np.linalg.norm(probe.qvel[v:v+3])
        duration=120*self.model.opt.timestep
        self.warning=f'{name} · {duration:.2f}초 물리 확인 · 이동 {1000*displacement:.2f} mm · 끝 속도 {1000*speed:.2f} mm/s'

    def decorations(self):
        name=self.selected
        if name not in self.poses or name not in self.bindings.object_body_ids:return
        scene=self.renderer.scene
        def line(a,b,color,*,arrow=False):
            if scene.ngeom==scene.maxgeom:return
            geom=scene.geoms[scene.ngeom]
            self.mj.mjv_initGeom(geom,self.mj.mjtGeom.mjGEOM_LINE,np.zeros(3),np.zeros(3),
                                np.eye(3).ravel(),np.array(color,dtype=np.float32))
            kind=self.mj.mjtGeom.mjGEOM_ARROW if arrow else self.mj.mjtGeom.mjGEOM_LINE
            self.mj.mjv_connector(geom,kind,.0024 if arrow else 1.3,a,b)
            scene.ngeom+=1
        body=self.bindings.object_body_ids[name]
        axes=self.data.xmat[body].reshape(3,3)
        origin=self.data.xpos[body].copy()
        self.highlight(body,origin,axes,line)
        if self.view=='Side Cam':
            return
        if name in self.editable and self.surface(name):
            try:
                params=self.contact(name)
            except ValueError:
                params=None
            if params is not None:
                local=params._context
                vertices=np.concatenate(local['parts'])@self.poses[name][:3,:3].T+origin
                anchor=origin.copy()
                anchor[2]=vertices[:,2].max()+.002
                plane=self.frame(params.frame)@local['support_pose']
                center=np.linalg.solve(plane,np.r_[origin,1])[:2]
                region=local['region']
                low=np.maximum(region.min(0),center-.11)
                high=np.minimum(region.max(0),center+.11)
                if np.all(low<high):
                    for x in np.arange(np.ceil(low[0]/.02)*.02,high[0],.02):
                        a,b=grid_segment(region,0,x,low[1],high[1])
                        if b>a:line(grid_point(plane,x,a),grid_point(plane,x,b),(.20,.78,.95,.65))
                    for y in np.arange(np.ceil(low[1]/.02)*.02,high[1],.02):
                        a,b=grid_segment(region,1,y,low[0],high[0])
                        if b>a:line(grid_point(plane,a,y),grid_point(plane,b,y),(.20,.78,.95,.65))
                bounds=self.options(name)[1].get('bounds_m')
                if bounds:
                    (x0,y0),(x1,y1)=bounds
                    frame=self.frame(params.frame)
                    inv=np.linalg.inv(local['support_pose'])
                    points=[]
                    for x,y in ((x0,y0),(x1,y0),(x1,y1),(x0,y1)):
                        z=-(inv[2,0]*x+inv[2,1]*y+inv[2,3])/inv[2,2]
                        points.append((frame@np.array([x,y,z+.001,1]))[:3])
                    for a,b in zip(points,points[1:]+points[:1]):
                        line(a,b,(1.,.77,.27,1.))
                origin=anchor
        for axis,color in zip(axes.T,((.98,.24,.26,1),(.30,.87,.38,1),(.31,.59,1.,1))):
            line(origin,origin+.052*axis,color,arrow=True)

    def highlight(self,body,origin,axes,line):
        """Tint visible geoms and draw an oriented box in the render scene only."""
        scene=self.renderer.scene
        world_bounds=[]
        cyan=np.array([.15,.85,1.],dtype=np.float32)
        for geom in scene.geoms[:scene.ngeom]:
            if geom.objtype!=self.mj.mjtObj.mjOBJ_GEOM or geom.rgba[3]<=0:
                continue
            index=geom.objid
            if not 0<=index<self.model.ngeom:
                continue
            ancestor=int(self.model.geom_bodyid[index])
            while ancestor and ancestor!=body:
                ancestor=int(self.model.body_parentid[ancestor])
            if ancestor!=body:
                continue
            geom.rgba[:3]=.65*geom.rgba[:3]+.35*cyan
            center,half=self.model.geom_aabb[index].reshape(2,3)
            points=center+BOX_CORNERS*half
            world_bounds.append(points@self.data.geom_xmat[index].reshape(3,3).T+self.data.geom_xpos[index])
        if world_bounds:
            local=(np.concatenate(world_bounds)-origin)@axes
            low,high=local.min(axis=0)-.001,local.max(axis=0)+.001
            corners=(low+(BOX_CORNERS+1.)*.5*(high-low))@axes.T+origin
            for a,b in BOX_EDGES:
                line(corners[a],corners[b],(.15,.85,1.,.85))

    def state(self):
        name=self.selected
        function,params=self.options(name)
        xyz=self.poses[name][:3,3].tolist() if name in self.poses else None
        return dict(objects=self.objects,selected=name,xyz=xyz,view=self.view,warning=self.warning,
                    surface=self.surface(name) if name in self.editable else None,
                    frame=params.get('frame'),random='random' in function,bounds=params.get('bounds_m'),
                    yaw_deg=self.selected_yaw())


def replace_context(params,bounds):
    changed=replace(params,bounds_m=bounds)
    object.__setattr__(changed,'_context',params._context)
    return changed


def grid_point(plane,x,y):
    return (plane@np.array([x,y,.0004,1.]))[:3]


def grid_segment(region,axis,value,low,high):
    other=1-axis
    for normal,bound in placement.region_planes(region):
        needed=bound-value*normal[axis]
        if normal[other]>1e-10:
            low=max(low,needed/normal[other])
        elif normal[other]<-1e-10:
            high=min(high,needed/normal[other])
        elif needed>1e-10:
            return 1.,0.
    return low,high
