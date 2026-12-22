"""Metric geometry, reference FK and held-out fitting; no control or actuators.

Original Builder algorithm bodies are consolidated here to share native geometry
with USD/MJCF without adding a second geometry layer. See calibration-source.json.
"""
from pathlib import Path
import re
import struct
import numpy as np
from scipy.spatial.transform import Rotation


def dimension_axes(obj):
    """Coupled free axes of an unbound primitive; library geometry needs a new version."""
    record=obj['dimensions'];kind=obj['visual']['type']
    if (obj.get('object_asset') or obj.get('link') or obj['role']=='reference_robot'
            or record['provenance'] in ('measured','calibrated') or record['value'] is None
            or kind not in ('box','sphere','cylinder') or obj['collision']['type']!=kind):return []
    constraint=record.get('constraints',{})
    known=constraint.get('value',constraint.get('dimensions_m',[None]*3))
    groups={'box':[(0,),(1,),(2,)],'sphere':[(0,1,2)],'cylinder':[(0,1),(2,)]}[kind]
    return [axes for axes in groups if all(known[i] is None for i in axes)]


def mesh_data(path):
    path=Path(path)
    if path.suffix.lower()=='.obj':
        vertices, faces, _ = obj_data(path)
    elif path.suffix.lower()=='.stl':
        data=path.read_bytes()
        count=struct.unpack('<I',data[80:84])[0] if len(data)>=84 else 0
        if len(data)==84+50*count:
            triangles=np.frombuffer(data, dtype=np.dtype([('normal','<f4',(3,)),('vertices','<f4',(3,3)),('attr','<u2')]), offset=84,count=count)['vertices'].astype(float)
        else:
            points=re.findall(rb'vertex\s+([-+\deE.]+)\s+([-+\deE.]+)\s+([-+\deE.]+)',data)
            triangles=np.asarray(points,dtype=float).reshape(-1,3,3)
        vertices=triangles.reshape(-1,3);faces=np.arange(len(vertices)).reshape(-1,3)
    else:
        import trimesh
        mesh=trimesh.load(path,force='mesh',process=False)
        vertices=np.asarray(mesh.vertices);faces=np.asarray(mesh.faces)
    if not len(vertices) or not np.isfinite(vertices).all(): raise ValueError('Invalid mesh vertices')
    return vertices,faces


def parts(obj, field):
    geom=obj[field];kind=geom['type'];dims=np.asarray(obj['dimensions']['value'],float)
    if field=='collision' and not obj.get('collision_enabled',True):return []
    if kind == 'compound':
        from real2sim_builder.scene import transform
        result = []
        for part in geom.get('parts', []):
            size = np.asarray(part['dimensions'], float)
            if part['type'] not in ('box','sphere','cylinder','mesh') or size.shape != (3,) or not np.isfinite(size).all() or min(size) <= 0:
                raise ValueError('Compound collision requires positive primitive dimensions')
            if part['type']=='mesh'and not part.get('asset'):raise ValueError('Compound mesh requires an asset')
            result.append({**part, 'pose': transform(part['pose']), 'dimensions': size})
        if not result: raise ValueError('Empty compound geometry')
        return result
    if kind in ('box','sphere','cylinder','mesh'):
        return [{**geom,'pose':np.eye(4),'dimensions':dims}]
    if kind!='container':raise ValueError('Unsupported/incomplete geometry: '+obj['id'])
    wall=geom['wall']['value']
    if wall is None:
        raise ValueError('Container collision wall thickness is unresolved')
    wall=float(wall)
    if dims.shape != (3,) or not np.isfinite(dims).all() or not 0 < wall < min(dims)/2:
        raise ValueError('Invalid open container wall thickness or dimensions')
    x,y,z=dims
    def box(size,xyz,angle=0):
        pose=np.eye(4);pose[:3,3]=xyz;pose[:3,:3]=Rotation.from_euler('z',angle).as_matrix()
        return {'type':'box','pose':pose,'dimensions':np.asarray(size)}
    if not geom.get('round',False):
        return [box([x,y,wall],[0,0,-z/2+wall/2]),
            box([wall,y,z],[-(x-wall)/2,0,0]),box([wall,y,z],[(x-wall)/2,0,0]),
            box([x-2*wall,wall,z],[0,-(y-wall)/2,0]),box([x-2*wall,wall,z],[0,(y-wall)/2,0])]
    top=x/2;bottom=float(geom.get('bottom_diameter_m',x))/2
    result=[{'type':'cylinder','pose':np.eye(4),'dimensions':np.array([2*bottom,2*bottom,wall])}]
    result[0]['pose'][2,3]=-z/2+wall/2
    for ring in range(4):
        radius=bottom+(top-bottom)*(ring+.5)/4-wall/2
        for segment in range(32):
            angle=2*np.pi*segment/32
            result.append(box([wall,2*radius*np.tan(np.pi/32)*1.01,z/4],
                [radius*np.cos(angle),radius*np.sin(angle),-z/2+(ring+.5)*z/4],angle))
    return result


def write_stl(path,vertices,faces):
    """Canonical derived mesh snapshot, preserving metre vertices without scaling."""
    path=Path(path)
    with path.open('wb') as stream:
        stream.write(b'Real2Sim derived reference geometry'.ljust(80,b'\0'));stream.write(struct.pack('<I',len(faces)))
        for face in faces:
            triangle=np.asarray(vertices)[face]
            normal=np.cross(triangle[1]-triangle[0],triangle[2]-triangle[0]);length=np.linalg.norm(normal)
            normal=normal/length if length else np.zeros(3)
            stream.write(struct.pack('<12fH',*normal,*triangle.ravel(),0))


def obj_data(path):
    """Triangulated OBJ with expanded corners, preserving UV seams for both exporters."""
    source=[]; uv=[]; vertices=[]; texcoords=[]; faces=[]
    for line in Path(path).read_text().splitlines():
        row=line.split()
        if not row: continue
        if row[0]=='v': source.append([float(x) for x in row[1:4]])
        elif row[0]=='vt': uv.append([float(x) for x in row[1:3]])
        elif row[0]=='f':
            corners=row[1:]
            for i in range(1,len(corners)-1):
                face=[]
                for token in (corners[0],corners[i],corners[i+1]):
                    indexes=token.split('/'); vi=int(indexes[0]); face.append(len(vertices))
                    vertices.append(source[vi-1 if vi>0 else vi])
                    ti=int(indexes[1]) if len(indexes)>1 and indexes[1] else 0
                    texcoords.append(uv[ti-1 if ti>0 else ti] if ti else [0.,0.])
                faces.append(face)
    if not vertices: raise ValueError('OBJ has no faces')
    return np.asarray(vertices),np.asarray(faces),np.asarray(texcoords)


import xml.etree.ElementTree as ET
from real2sim_builder.scene import transform, value


def origin(node):
    t = np.eye(4)
    if node is not None:
        t[:3,3] = np.fromstring(node.get('xyz','0 0 0'), sep=' ')
        t[:3,:3] = Rotation.from_euler('xyz', np.fromstring(node.get('rpy','0 0 0'), sep=' ')).as_matrix()
    return t


def compile_link_transforms(urdf):
    """Bind one unchanged kinematic model for a replay or solver operation."""
    if Path(urdf).suffix.lower() in ('.xml','.mjcf'):
        import mujoco
        model=mujoco.MjModel.from_xml_path(str(urdf))
        joints_by_address=[]
        for index in range(model.njnt):
            name=mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_JOINT,index)
            if model.jnt_type[index] not in (mujoco.mjtJoint.mjJNT_HINGE,mujoco.mjtJoint.mjJNT_SLIDE):raise ValueError('Capture FK requires scalar named MJCF joints')
            joints_by_address.append((name, model.jnt_qposadr[index]))
        expected = {name for name, _ in joints_by_address}
        bodies = [mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_BODY,i) or f'body_{i}' for i in range(model.nbody)]

        def mjcf_poses(joints):
            data=mujoco.MjData(model)
            for name,address in joints_by_address:
                if name not in joints or not np.isfinite(joints[name]):raise ValueError('Missing/nonfinite MJCF measured joint: '+str(name))
                data.qpos[address]=joints[name]
            if set(joints)!=expected:raise ValueError('Measured joint names differ from model')
            mujoco.mj_forward(model,data)
            result={}
            for index,name in enumerate(bodies):
                t=np.eye(4);t[:3,:3]=data.xmat[index].reshape(3,3);t[:3,3]=data.xpos[index];result[name]=t
            return result
        return mjcf_poses
    root = ET.parse(urdf).getroot()
    expected={j.get('name') for j in root.findall('joint') if j.get('type')!='fixed'}
    edges = root.findall('joint'); children = {j.find('child').get('link') for j in edges}
    roots = {l.get('name') for l in root.findall('link')} - children
    if len(roots) != 1: raise ValueError('URDF must be a single tree')
    root_link = next(iter(roots))
    visited = {root_link}
    ordered = []
    pending = list(edges)
    while pending:
        before = len(pending)
        for joint in pending[:]:
            parent = joint.find('parent').get('link'); child = joint.find('child').get('link')
            if parent not in visited: continue
            kind = joint.get('type')
            axis = None
            if kind != 'fixed':
                axis_node = joint.find('axis')
                axis = np.fromstring(axis_node.get('xyz','1 0 0') if axis_node is not None else '1 0 0', sep=' ')
                if np.linalg.norm(axis) == 0: raise ValueError('Zero joint axis')
                axis /= np.linalg.norm(axis)
                if kind not in ('revolute','continuous','prismatic'):
                    raise ValueError('Unsupported reference joint: '+kind)
            ordered.append((parent,child,joint.get('name'),kind,axis,origin(joint.find('origin'))))
            visited.add(child)
            pending.remove(joint)
        if before == len(pending): raise ValueError('Cyclic/disconnected URDF')

    def urdf_poses(joints):
        if set(joints)!=expected:raise ValueError('Measured joint names differ from model')
        poses={root_link:np.eye(4)}
        for parent,child,name,kind,axis,offset in ordered:
            motion=np.eye(4)
            if kind != 'fixed':
                q = float(joints[name])
                if not np.isfinite(q): raise ValueError('Nonfinite joint state')
                if kind in ('revolute','continuous'): motion[:3,:3] = Rotation.from_rotvec(axis*q).as_matrix()
                else: motion[:3,3] = axis*q
            poses[child]=poses[parent] @ offset @ motion
        return poses
    return urdf_poses


def link_transforms(urdf, joints):
    return compile_link_transforms(urdf)(joints)


def reference_geometry(urdf, joints, import_asset, frame='robot_base', recorded_links=None, *, nominal_sha=None):
    root = ET.parse(urdf).getroot()
    from ..fingertip_pads import PAD
    from ..robot_appearance import LEGACY_UNASSIGNED_COLOR, photographed_surfaces
    surfaces = photographed_surfaces(root, nominal_sha or sha(urdf))
    named_colors = {m.get('name'): m.find('color') for m in root.findall('material')}
    poses = {k:transform(v) for k,v in recorded_links.items()} if recorded_links else link_transforms(urdf,joints)
    result = []
    for link in root.findall('link'):
        for i, visual in enumerate(link.findall('visual')):
            geometry = visual.find('geometry'); mesh = geometry.find('mesh')
            if link.get('name') not in poses: raise ValueError('Missing reference FK link')
            if mesh is not None:
                path = mesh.get('filename')
                if path.startswith('package://'): raise ValueError('Resolve package:// meshes explicitly before import')
                source = (Path(urdf).parent/path).resolve()
                scale = np.fromstring(mesh.get('scale','1 1 1'),sep=' ').tolist()
                geom = {'type':'mesh','asset':import_asset(source),'scale':scale}
                
                vertices,_ = mesh_data(source)
                dims = np.maximum(np.ptp(vertices*np.asarray(scale),axis=0),1e-8).tolist()
            else:
                box=geometry.find('box'); sphere=geometry.find('sphere'); cylinder=geometry.find('cylinder')
                if box is not None: dims=np.fromstring(box.get('size'),sep=' ').tolist(); geom={'type':'box'}
                elif sphere is not None: dims=[2*float(sphere.get('radius'))]*3; geom={'type':'sphere'}
                elif cylinder is not None: dims=[2*float(cylinder.get('radius'))]*2+[float(cylinder.get('length'))]; geom={'type':'cylinder'}
                else: raise ValueError('Unsupported URDF visual')
            color=visual.find('material/color')
            material = visual.find('material')
            if color is None and material is not None:
                color = named_colors.get(material.get('name'))
            rgb = np.fromstring(color.get('rgba'), sep=' ')[:3].tolist() if color is not None else LEGACY_UNASSIGNED_COLOR.copy()
            result.append({'id':'robot_'+link.get('name')+'_'+str(i),'role':'reference_robot','frame':frame,
                'pose':value((poses[link.get('name')]@origin(visual.find('origin'))).tolist(),'derived',[str(urdf)]),
                'dimensions':value(dims,'derived',[str(urdf)]),'visual':geom,'collision':{'type':'unknown'},
                'color':value(rgb,'estimated'),'physics':{'mass_kg':value(None),'friction':value(None)},
                'collision_enabled':False,'link':link.get('name'),
                'link_local_pose':origin(visual.find('origin')).tolist()})
            obj = result[-1]
            obj.update(surfaces.get(obj['id'], {}))
            if visual.get('name') == PAD:
                obj['rig_fingertip_pad'] = True
                obj['material'] = {'roughness': value(.95, 'estimated'), 'metallic': value(0., 'estimated')}
    return result,poses


def reference_model(path,joints,import_asset,scratch):
    """MJCF/USD reference snapshots. Derive geometry, never import control/task code."""
    
    path=Path(path);scratch=Path(scratch);scratch.mkdir(parents=True,exist_ok=True);objects=[]
    def append(name,vertices,faces,t,color):
        mesh=scratch/(name+'.stl');write_stl(mesh,vertices,faces);asset=import_asset(mesh)
        dimensions=np.maximum(np.ptp(vertices,axis=0),1e-8).tolist()
        objects.append({'id':name,'role':'reference_robot','frame':'robot_base','pose':value(t.tolist(),'derived',[str(path)]),
            'dimensions':value(dimensions,'derived',[str(path)]),'visual':{'type':'mesh','asset':asset},'collision':{'type':'unknown'},
            'collision_enabled':False,'color':value(color,'derived',[str(path)]),'physics':{'mass_kg':value(None),'friction':value(None)}})
    import trimesh
    poses={'root':np.eye(4)}
    if path.suffix.lower() in ('.xml','.mjcf'):
        import mujoco
        model=mujoco.MjModel.from_xml_path(str(path));data=mujoco.MjData(model)
        for j in range(model.njnt):
            name=mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_JOINT,j)
            if model.jnt_type[j] not in (mujoco.mjtJoint.mjJNT_HINGE,mujoco.mjtJoint.mjJNT_SLIDE):raise ValueError('MJCF reference requires scalar joints or a baked static model')
            if name not in joints:raise ValueError('Reference joint state missing: '+str(name))
            data.qpos[model.jnt_qposadr[j]]=float(joints[name])
        mujoco.mj_forward(model,data)
        poses=link_transforms(path,joints)
        for i in range(model.ngeom):
            size=model.geom_size[i];kind=model.geom_type[i]
            if kind==mujoco.mjtGeom.mjGEOM_MESH:
                m=model.geom_dataid[i];v=model.mesh_vertadr[m];f=model.mesh_faceadr[m]
                vertices=model.mesh_vert[v:v+model.mesh_vertnum[m]];faces=model.mesh_face[f:f+model.mesh_facenum[m]]
            elif kind==mujoco.mjtGeom.mjGEOM_BOX:
                mesh=trimesh.creation.box(extents=2*size);vertices,faces=mesh.vertices,mesh.faces
            elif kind==mujoco.mjtGeom.mjGEOM_SPHERE:
                mesh=trimesh.creation.icosphere(subdivisions=2,radius=size[0]);vertices,faces=mesh.vertices,mesh.faces
            elif kind==mujoco.mjtGeom.mjGEOM_CYLINDER:
                mesh=trimesh.creation.cylinder(radius=size[0],height=2*size[1]);vertices,faces=mesh.vertices,mesh.faces
            elif kind==mujoco.mjtGeom.mjGEOM_CAPSULE:
                mesh=trimesh.creation.capsule(radius=size[0],height=2*size[1]);vertices,faces=mesh.vertices,mesh.faces
            else:raise ValueError('Unsupported MJCF reference visual geom: '+str(kind))
            t=np.eye(4);t[:3,3]=data.geom_xpos[i];t[:3,:3]=data.geom_xmat[i].reshape(3,3)
            append('reference_geom_'+str(i),vertices,faces,t,model.geom_rgba[i,:3].tolist())
            body=int(model.geom_bodyid[i]);objects[-1]['link']=mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_BODY,body) or 'body_'+str(body)
    elif path.suffix.lower() in ('.usd','.usda','.usdc'):
        if joints:raise ValueError('USD references must be baked poses; use URDF/MJCF for joint FK')
        from pxr import Usd,UsdGeom
        stage=Usd.Stage.Open(str(path))
        if stage is None:raise ValueError('Cannot open USD reference')
        scale=UsdGeom.GetStageMetersPerUnit(stage);up=UsdGeom.GetStageUpAxis(stage)
        conversion=np.eye(3) if up=='Z' else Rotation.from_euler('x',90,degrees=True).as_matrix()
        for prim in stage.Traverse():
            if not prim.IsA(UsdGeom.Gprim) or prim.GetAttribute('visibility').Get()=='invisible':continue
            if prim.IsA(UsdGeom.Mesh):
                geom=UsdGeom.Mesh(prim);vertices=np.asarray(geom.GetPointsAttr().Get(),float);indices=list(geom.GetFaceVertexIndicesAttr().Get());counts=list(geom.GetFaceVertexCountsAttr().Get());faces=[];offset=0
                for count in counts:
                    polygon=indices[offset:offset+count];offset+=count
                    faces.extend([[polygon[0],polygon[j],polygon[j+1]] for j in range(1,count-1)])
                faces=np.asarray(faces,int)
            elif prim.IsA(UsdGeom.Cube):
                mesh=trimesh.creation.box(extents=[UsdGeom.Cube(prim).GetSizeAttr().Get()]*3);vertices,faces=mesh.vertices,mesh.faces
            elif prim.IsA(UsdGeom.Sphere):
                mesh=trimesh.creation.icosphere(subdivisions=2,radius=UsdGeom.Sphere(prim).GetRadiusAttr().Get());vertices,faces=mesh.vertices,mesh.faces
            elif prim.IsA(UsdGeom.Cylinder):
                geom=UsdGeom.Cylinder(prim)
                if geom.GetAxisAttr().Get()!='Z':raise ValueError('USD reference cylinder requires Z axis')
                mesh=trimesh.creation.cylinder(radius=geom.GetRadiusAttr().Get(),height=geom.GetHeightAttr().Get());vertices,faces=mesh.vertices,mesh.faces
            else:raise ValueError('Unsupported USD reference Gprim: '+prim.GetTypeName())
            t=np.asarray(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default())).T
            vertices=(np.c_[vertices,np.ones(len(vertices))]@t.T)[:,:3]*scale;vertices=vertices@conversion.T
            color=UsdGeom.Gprim(prim).GetDisplayColorAttr().Get();rgb=list(color[0]) if color else [.6,.6,.6]
            append('reference_geom_'+str(len(objects)),vertices,faces,np.eye(4),rgb)
    else:raise ValueError('Reference model must be URDF, MJCF/XML or USD')
    if not objects:raise ValueError('Reference model has no supported geometry')
    return objects,poses


import copy
from scipy.optimize import least_squares
from real2sim_builder.capture import ObservationKinematics, observation_scene
from real2sim_builder.scene import value, cameras_audited, camera_calibration_signature
from .camera import project_point
from real2sim_builder.observations import annotation_evidence
from ..cameras import CLIP


def metrics(project,scene,rows):
    observations={i.get('id'):i for i in annotation_evidence(project,scene)['images'] if i.get('id')}
    from ..observations import _record_holdout_usage
    _record_holdout_usage(project,[observations[r['observation']]for r in rows
        if r.get('visible',True)and r.get('weight',1)>0 and observations[r['observation']].get('eligible',False)],scene,'pose_metrics')
    grouped={};errors=[];behind=0
    views = {}
    kinematics = ObservationKinematics()
    for row in rows:
        if row.get('visible',True) is False or row.get('weight',1)<=0:continue
        image=observations[row['observation']]
        if not image.get('eligible',False):continue
        if image['id'] not in views:
            posed=observation_scene(scene,image,project.root,complete=False,kinematics=kinematics)
            views[image['id']] = posed, next(c for c in posed['cameras'] if c['id']==image['camera'])
        posed, camera = views[image['id']]
        uv,z=project_point(posed,camera,row,minimum_depth=CLIP[0]);err=float(np.linalg.norm(uv-np.asarray(row['uv'])))
        errors.append(err);behind+=int(z<=0);grouped.setdefault(image['id'],[]).append(err)
    return {'count':len(errors),'rmse_px':float(np.sqrt(np.mean(np.square(errors)))) if errors else None,'behind_camera':behind,
            'per_observation':{k:float(np.sqrt(np.mean(np.square(v)))) for k,v in grouped.items()}}



_POSE_PARAMETERS = ('tx', 'ty', 'tz', 'rx', 'ry', 'rz')
_FIELD_PARAMETERS = {'K': ('fx','fy','cx','cy'), 'distortion': ('k1',),
                     'dimensions': ('x','y','z'), 'pose': _POSE_PARAMETERS, 'transform': _POSE_PARAMETERS}


def _training_pose_count(images, *, fixed_camera=False):
    poses = {tuple(image['q_measured']) for image in images if image.get('q_measured') is not None}
    static_only = (fixed_camera and bool(images) and not poses
                   and all(not image.get('session_id') and image.get('camera_type') != 'wrist' for image in images))
    return (1 if static_only else len(poses)), static_only


def _fit_bounds(names, seed, radius, options, *, require_initial=True):
    seed, radius = np.asarray(seed, float), np.asarray(radius, float)
    variables = options.get('variables', names)
    bounds = options.get('bounds', {})
    if not variables or len(set(variables)) != len(variables) or set(variables) - set(names) or set(bounds) - set(variables):
        raise ValueError('Specify distinct free parameter names and bounds for those variables')
    indices = [names.index(name) for name in variables]
    limits = np.array([bounds.get(names[i], (seed[i]-radius[i], seed[i]+radius[i])) for i in indices], float)
    if (limits.shape != (len(indices), 2) or not np.isfinite(limits).all()
            or np.any(limits[:, 0] >= limits[:, 1])):
        raise ValueError('Expected finite increasing fit bounds')
    if require_initial and (np.any(seed[indices] < limits[:, 0]) or np.any(seed[indices] > limits[:, 1])):
        raise ValueError('Finite increasing bounds must contain the initial estimate')
    for name, (lo, _) in zip(variables, limits):
        if name in {'fx', 'fy', 'focal', 'x', 'y', 'z'} and lo <= 0:
            raise ValueError('Focal length and dimensions must remain positive')
    return indices, limits[:, 0], limits[:, 1]


def fit_groups(project, scene, targets, observation_ids, options=None):
    """Train-only joint reprojection experiment with caller-specified free parameters."""
    options = options or {}
    from scipy.optimize import least_squares
    from ..editing import PROTECTED, remodelable
    from ..cameras import project_pixels
    from ..scene import world_pose
    from ..observations import landmark_in_scope

    if not targets or len(targets)>options.get('max_targets', 12) or len(set(targets))!=len(targets):
        raise ValueError('Select distinct fitting targets within max_targets')
    candidate=copy.deepcopy(scene)
    cameras={row['id']:row for row in candidate['cameras']}
    objects={row['id']:row for row in candidate['objects']}
    seeds=[];lower=[];upper=[];assignments=[];parameter_names=[]
    for target in targets:
        kind,_,name=target.partition(':')
        if kind in ('camera','intrinsics','distortion') and name in cameras:
            node=cameras[name]
            field={'camera':'pose','intrinsics':'K','distortion':'distortion'}[kind]
        elif kind=='object' and name in objects and remodelable(scene,objects[name]):
            node,field=objects[name],'pose'
        elif kind=='base' and name=='robot_base' and name in candidate['frames']:
            node,field=candidate['frames'][name],'transform'
        else:
            raise ValueError('Unknown or protected fit target: '+target)
        parameter=node[field]
        if parameter['provenance'] in PROTECTED or parameter['value'] is None:
            raise ValueError('Fit target must have an editable initial estimate: '+target)
        initial=np.asarray(parameter['value'],float)
        if field=='K':
            seed=initial[[0,1,0,1],[0,1,2,2]]
            radius=[seed[0]*.15,seed[1]*.15,15.,15.]
        elif field=='distortion':
            seed=initial[:1]
            radius=[.15]
        else:
            seed=np.r_[initial[:3,3],Rotation.from_matrix(initial[:3,:3]).as_rotvec()]
            radius=[.08,.08,.08,.25,.25,.25]
        spec = options.get('groups', {}).get(target, {})
        names = _FIELD_PARAMETERS[field]
        indices, lo, hi = _fit_bounds(names, seed, radius, spec)
        section = slice(len(seeds), len(seeds)+len(indices))
        seeds.extend(seed[indices]); lower.extend(lo); upper.extend(hi)
        parameter_names.extend(f'{target}/{names[i]}' for i in indices)
        assignments.append((parameter, field, section, initial, seed, indices))

    permit_partial=all(target.startswith(('object:','camera:')) for target in targets)
    evidence=annotation_evidence(project,scene,include_partial_model=permit_partial)
    ids=set(observation_ids)
    images={row['id']:row for row in evidence['images']
            if row.get('id') in ids and row['split']=='train' and row.get('eligible')}
    if ids!=images.keys():
        raise ValueError('Joint fitting requires eligible training observations')
    grouped={}
    for row in evidence['landmarks']:
        image=images.get(row.get('observation'))
        if image and row.get('visible',True) and row.get('weight',1)>0 and landmark_in_scope(scene,image,row):
            grouped.setdefault(row['observation'],[]).append(row)
    if sum(map(len,grouped.values())) < max((len(seeds)+1)//2, options.get('min_train_landmarks', 1)):
        return scene,{'status':'NEEDS_MORE_DATA','reason':'More identified 3D-to-pixel correspondences required'}
    if any(target=='base:robot_base' or (target.startswith('camera:') and
           cameras[target.split(':',1)[1]]['frame'].startswith('robot_link_')) for target in targets):
        poses={tuple(images[name]['q_measured']) for name in grouped if images[name].get('q_measured') is not None}
        if len(poses)<options.get('min_train_poses', 2):
            return scene,{'status':'NEEDS_MORE_DATA','reason':'Shared Rig parameters require landmarks at distinct measured q'}

    kinematics = ObservationKinematics()

    def residual(x, *, pixel_only=False):
        for parameter,field,section,initial,seed,indices in assignments:
            v=seed.copy(); v[indices]=x[section]
            if field=='K':
                matrix=initial.copy()
                matrix[[0,1,0,1],[0,1,2,2]]=v
            elif field=='distortion':
                matrix=initial.copy()
                matrix[0]=v[0]
            else:
                matrix=np.eye(4)
                matrix[:3,3]=v[:3]
                matrix[:3,:3]=Rotation.from_rotvec(v[3:]).as_matrix()
            parameter['value']=matrix.tolist()
        errors=[];behind=0
        for name,rows in grouped.items():
            project.checkpoint()
            image=images[name]
            posed=observation_scene(candidate,image,project.root,complete=False,validate_static=False,optimize_camera=True,
                                    kinematics=kinematics)
            camera=next(c for c in posed['cameras'] if c['id']==image['camera'])
            from .camera import point_world
            world=np.array([point_world(posed,row,allow_partial_model=permit_partial) for row in rows])
            inverse=np.linalg.inv(world_pose(posed,camera))
            optical=world@inverse[:3,:3].T+inverse[:3,3]
            z=optical[:,2].copy()
            optical[:,2]=np.maximum(z,.001)
            delta=project_pixels(camera,optical)-np.asarray([row['uv'] for row in rows])
            weights=np.sqrt([row.get('weight',1.) for row in rows])
            if not pixel_only:
                weights *= np.array([3/max(float(row.get('sigma_px',3)), .5) for row in rows])
            errors.extend((delta*weights[:,None]).ravel())
            behind+=int(np.count_nonzero(z<=0))
            if not pixel_only:
                errors.extend(np.maximum(.001-z,0)*10000)
        return (np.asarray(errors),behind) if pixel_only else errors

    seed=np.array(seeds);radius=(np.asarray(upper)-lower)/2
    before,_=residual(seed,pixel_only=True)
    solution=least_squares(residual,seed,bounds=(lower,upper),
                           x_scale=radius,loss='soft_l1',f_scale=3.,max_nfev=options.get('max_nfev', 80))
    after,behind=residual(solution.x,pixel_only=True)
    s=np.linalg.svd(solution.jac*radius,compute_uv=False)
    rank=int(np.count_nonzero(s>s[0]*1e-7))
    condition=float(s[0]/s[-1]) if rank==len(seed) else None
    report={'targets':targets,'observation_ids':sorted(grouped),'jacobian_rank':rank,
            'partially_measured_points':sum(row.get('geometry_basis')=='partially_measured_model'
                                           for rows in grouped.values() for row in rows),
            'parameter_count':len(seed),'parameter_names':parameter_names,'condition_number':condition,'behind_camera':behind,
            'bounds':{'lower':lower,'upper':upper},
            'uncertainty_std':np.sqrt(np.maximum(0,np.diag(np.linalg.pinv(solution.jac.T@solution.jac) *
                np.sum(solution.fun**2)/max(1,len(solution.fun)-len(seed))))).tolist(),
            'uncertainty_scope':'local linearized training residual; no independent test',
            'before_rmse_px':float(np.sqrt(np.mean(before**2)*2)),
            'after_rmse_px':float(np.sqrt(np.mean(after**2)*2))}
    report['per_observation']={}
    offset=0
    for key,rows in grouped.items():
        end=offset+2*len(rows)
        report['per_observation'][key]={'points':len(rows),
            'before_rmse_px':float(np.sqrt(np.sum(before[offset:end]**2)/len(rows))),
            'after_rmse_px':float(np.sqrt(np.sum(after[offset:end]**2)/len(rows)))}
        offset=end
    if condition is None:
        return scene,{**report,'status':'NEEDS_MORE_DATA','reason':'Unobservable parameter group or missing fixed anchors'}
    if not solution.success or behind or np.linalg.norm(after)>=np.linalg.norm(before)-1e-6:
        return scene,{**report,'status':'REJECTED','reason':'No converged reprojection improvement with positive depth'}
    for parameter,*_ in assignments:
        parameter['provenance']='optimized'
        parameter['evidence']=['Joint reprojection fit: '+', '.join(sorted(grouped))]
    return candidate,{**report,'status':'IMPROVED'}


def fit(project,scene,target,options=None):
    from ..scene import camera_is_mounted

    options=options or {}
    candidate=copy.deepcopy(scene);kind,name=target.split(':',1)
    if kind == 'static-camera':
        from .camera import calibrate_static_charuco
        return calibrate_static_charuco(project, scene, name, options)
    registration=scene.get('world_registration')
    if registration and (registration.get('status')=='NEEDS_MORE_DATA' or not registration.get('metric_scale_verified')):
        return scene,{'status':'NEEDS_MORE_DATA','need':'Establish the metric World registration before camera/image optimization'}
    if kind=='bootstrap':
        return bootstrap(project,scene,name,options)
    if kind=='quality':
        return assess_camera(project,scene,name,options)
    if kind in ('camera','intrinsics','distortion'):
        node=next(c for c in candidate['cameras'] if c['id']==name);field='K' if kind=='intrinsics' else 'distortion' if kind=='distortion' else 'pose'
    elif kind=='base':node=candidate['frames'][name];field='transform'
    elif kind in ('object','dimensions'):
        node=next(o for o in candidate['objects'] if o['id']==name);field='dimensions' if kind=='dimensions' else 'pose'
    else:raise ValueError('Fit one camera/intrinsics/base/object/dimensions group')
    if node[field]['provenance'] in ('measured','calibrated'):raise ValueError('Measured/calibrated parameter locked')
    evidence = annotation_evidence(project,scene)
    observations={i.get('id'):i for i in evidence['images'] if i.get('id')}
    rows=[r for r in evidence['landmarks'] if r.get('observation') in observations and observations[r['observation']]['eligible'] and r.get('visible',True) and r.get('weight',1)>0]
    if kind in ('camera','intrinsics','distortion'):rows=[r for r in rows if observations[r['observation']]['camera']==name]
    train=[r for r in rows if observations[r['observation']]['split']=='train'];held=[r for r in rows if observations[r['observation']]['split']=='validation']
    groups={observations[r['observation']]['group_id'] for r in train};hold_groups={observations[r['observation']]['group_id'] for r in held}
    if groups & hold_groups:raise ValueError('Train/holdout group leakage')
    cameras = {camera['id']:camera for camera in scene['cameras']}
    active_cameras = {observations[r['observation']]['camera'] for r in train+held}
    fixed_camera = (kind != 'base' and all(not camera_is_mounted(scene,cameras[c]['frame']) for c in active_cameras))
    pose_count, static_only = _training_pose_count(
        [observations[i] for i in {r['observation'] for r in train}], fixed_camera=fixed_camera)
    poses_required = options.get('min_train_poses', 1 if static_only else 2)
    train_required = options.get('min_train_landmarks', 8)
    holdout_required = max(1, options.get('min_holdout_landmarks', 1))
    if pose_count<poses_required or len(train)<max(1,train_required) or len(held)<holdout_required:
        pose_kind = 'fixed-camera pose' if static_only and poses_required == 1 else 'measured poses'
        return scene,{'status':'NEEDS_MORE_DATA','need':f'Need {poses_required} {pose_kind}, {train_required} train and {holdout_required} held-out landmarks'}
    if node[field]['value'] is None or any(cameras[c][parameter]['value'] is None
                                         for c in active_cameras for parameter in ('K','distortion')):
        return scene,{'status':'NEEDS_MORE_DATA','need':'Initialize shared camera pose and lens before scoped fitting'}
    if field=='distortion':
        camera_points=np.array([r['uv'] for r in train],float);k=np.asarray(node['K']['value'])
        radial=np.linalg.norm((camera_points-k[:2,2])/np.array([k[0,0],k[1,1]]),axis=1)
        if np.max(radial)<.5 or np.ptp(radial)<.25:
            return scene,{'status':'NEEDS_MORE_DATA','need':'Peripheral and central correspondences are required before radial distortion fitting'}
        seed=np.array([node['distortion']['value'][0]]);radius=np.array([.2])
        def assign(x):
            node[field]['value']=list(node[field]['value']);node[field]['value'][0]=float(x[0])
    elif field=='K':
        k=np.asarray(node[field]['value']);seed=np.array([k[0,0],k[1,1],k[0,2],k[1,2]]);radius=np.array([seed[0]*.2,seed[1]*.2,30,30])
        def assign(x):node[field]['value']=[[float(x[0]),0,float(x[2])],[0,float(x[1]),float(x[3])],[0,0,1]]
    elif field=='dimensions':
        seed=np.asarray(node[field]['value']);radius=seed*.2
        def assign(x):node[field]['value']=x.tolist()
    else:
        t=np.asarray(node[field]['value']);seed=np.r_[t[:3,3],Rotation.from_matrix(t[:3,:3]).as_rotvec()];radius=np.r_[[.1]*3,[.4]*3]
        def assign(x):
            t=np.eye(4);t[:3,3]=x[:3];t[:3,:3]=Rotation.from_rotvec(x[3:]).as_matrix();node[field]['value']=t.tolist()
    names = _FIELD_PARAMETERS[field]
    indices, lower, upper = _fit_bounds(names, seed, radius, options)
    initial = np.asarray(seed, dtype=float)
    assign_all = assign
    seed = seed[indices]
    radius = (upper-lower)/2
    def assign(x):
        values = initial.copy()
        values[indices] = x
        assign_all(values)
    kinematics = ObservationKinematics()

    def residual(x):
        assign(x);result=[]
        views = {}
        for row in train:
            name = row['observation']
            if name not in views:
                image=observations[name]
                posed=observation_scene(candidate,image,project.root,complete=False,kinematics=kinematics)
                views[name] = posed, next(c for c in posed['cameras'] if c['id']==image['camera'])
            posed, camera = views[name]
            uv,z=project_point(posed,camera,row,minimum_depth=CLIP[0]);weight=np.sqrt(row.get('weight',1.))
            result.extend((uv-np.asarray(row['uv']))*weight);result.append(max(0,CLIP[0]-z)*10000)
        return result
    before=metrics(project,scene,train);hold_before=metrics(project,scene,held)
    solution=least_squares(residual,seed,bounds=(lower,upper),loss='soft_l1',max_nfev=options.get('max_nfev', 100))
    singular=np.linalg.svd(solution.jac*radius[None,:],compute_uv=False)
    rank=int(np.linalg.matrix_rank(solution.jac));assign(solution.x)
    condition=float(singular[0]/singular[-1]) if singular[-1]>1e-12 else None
    variance=float(np.sum(solution.fun**2)/max(1,len(solution.fun)-len(seed)))
    covariance=np.linalg.pinv(solution.jac.T@solution.jac)*variance
    after=metrics(project,candidate,train);hold_after=metrics(project,candidate,held)
    report={'target':target,'scaled_jacobian_singular_values':singular.tolist(),'condition_number':condition,
            'uncertainty_std':np.sqrt(np.maximum(0,np.diag(covariance))).tolist(),'uncertainty_scope':'local linearized robust residual; not hardware confidence',
            'parameter_names':[names[i] for i in indices], 'bounds':{'lower':lower.tolist(),'upper':upper.tolist()},'jacobian_rank':rank,'parameter_count':len(seed),'train_before':before,'train_after':after,
            'holdout_before':hold_before,'holdout_after':hold_after,'scope':'KINEMATIC_REPLAY_ONLY','physics_status':'PHYSICS_NOT_VALIDATED'}
    if rank<len(seed) or condition is None or condition>1e8:return scene,{**report,'status':'NEEDS_MORE_DATA','need':'Independent non-collinear measured landmarks and more diverse poses; parameter group is unobservable'}
    if after['behind_camera'] or hold_after['behind_camera']:
        return scene,{**report,'status':'REJECTED','reason':'Train and holdout landmarks require positive optical depth'}
    if after['rmse_px']>=before['rmse_px']-1e-6 or hold_after['rmse_px']>hold_before['rmse_px']+1e-6:
        return scene,{**report,'status':'REJECTED','reason':'Train did not improve or independent holdout regressed'}
    node[field]['provenance']='optimized';node[field]['evidence'].append('multi-pose train-only robust landmark fit; independent holdout checked')
    return candidate,{**report,'status':'IMPROVED'}


def bootstrap(project,scene,name,options):
    """Train-only multi-start pinhole K+shared pose initialization, one holdout test.

    This extends the existing robust reprojection fitter. It does not create
    per-snapshot camera transforms or fit geometry to compensate for K.
    """
    import cv2
    from ..cameras import project_pixels
    from .camera import point_world
    from real2sim_builder.scene import camera_is_mounted, frame_world
    candidate=copy.deepcopy(scene);node=next(c for c in candidate['cameras'] if c['id']==name)
    if node['K']['provenance'] in ('measured','calibrated') or node['pose']['provenance'] in ('measured','calibrated'):
        raise ValueError('Bootstrap requires unknown/estimated K and pose; use scoped fitting for unlocked fields')
    images={i['id']:i for i in annotation_evidence(project,scene)['images'] if i.get('id') and i.get('eligible') and i['camera']==name and i.get('role')!='reference_context'}
    rows=[r for r in annotation_evidence(project,scene)['landmarks'] if r.get('observation') in images and r.get('visible',True) and r.get('weight',1)>0]
    train=[r for r in rows if images[r['observation']]['split']=='train'];held=[r for r in rows if images[r['observation']]['split']=='validation']
    train_groups={images[r['observation']]['group_id'] for r in train};held_groups={images[r['observation']]['group_id'] for r in held}
    if train_groups & held_groups:raise ValueError('Train/holdout group leakage')
    wrist=camera_is_mounted(scene,node['frame'])
    observations=sorted({r['observation'] for r in train})
    pose_count, _ = _training_pose_count([images[i] for i in observations], fixed_camera=not wrist)
    base_report={'target':'bootstrap:'+name,'camera':name,'scope':'PINHOLE_SHARED_K_AND_MOUNT' if wrist else 'PINHOLE_FIXED_CAMERA',
                 'holdout_used_for_seed_selection':False,'physics_status':'PHYSICS_NOT_VALIDATED'}
    def need(reason,**extra):return scene,{**base_report,**extra,'status':'NEEDS_MORE_DATA','need':reason}
    minimum_train = max(1, options.get('min_train_landmarks', 12))
    minimum_holdout = max(1, options.get('min_holdout_landmarks', 4))
    minimum_poses = options.get('min_train_poses', 3 if wrist else 1)
    if len(train)<minimum_train or len(held)<minimum_holdout or pose_count<minimum_poses:
        return need(f'Need {minimum_train} train and {minimum_holdout} holdout landmarks across {minimum_poses} training poses')
    names = ('focal', *_POSE_PARAMETERS, 'cx', 'cy')
    parameters = {**options, 'variables': options.get('variables', names[:7])}
    # Bootstrap needs stable metric anchors, not unconstrained object estimates.
    for row in train+held:
        if row.get('object'):
            obj=next(o for o in scene['objects'] if o['id']==row['object'])
            if any(obj[k]['provenance'] not in ('measured','calibrated') for k in ('pose','dimensions')):
                return need('Measured object pose/dimensions required for camera anchors; isolate object refinement')
    # Pose camera-frame points once per measured q. q is never adjusted.
    point_sets={};points=[]
    kinematics = ObservationKinematics()
    posed_views = {key: observation_scene(candidate,images[key],project.root,complete=False,kinematics=kinematics)
                   for key in dict.fromkeys(row['observation'] for row in train)}
    for row in train:
        posed=posed_views[row['observation']]
        point=point_world(posed,row);points.append(point)
        parent=frame_world(posed,node['frame'])
        local=(np.linalg.inv(parent)@np.r_[point,1])[:3]
        point_sets.setdefault(row['observation'],[]).append((local,row))
    points=np.asarray(points);sv=np.linalg.svd(points-points.mean(0),compute_uv=False)
    if 'focal' in parameters['variables'] and any(v in parameters['variables'] for v in _POSE_PARAMETERS) and (len(sv)<3 or sv[-1]<max(sv[0]*1e-3,1e-6)):
        return need('Noncoplanar metric anchors at multiple depths; planar K/depth/translation ambiguity is unresolved',point_singular_values=sv.tolist())
    if wrist:
        parents=[frame_world(posed_views[i],node['frame']) for i in observations]
        angles=[Rotation.from_matrix(a[:3,:3].T@b[:3,:3]).magnitude() for a in parents for b in parents]
        if any(v in parameters['variables'] for v in _POSE_PARAMETERS) and max(angles)<np.deg2rad(options.get('min_wrist_rotation_deg', 10)):
            return need('Wrist mount initialization needs diverse robot orientations')
    w,h=node['resolution']; fovs=options.get('fov_seeds_deg',[40.,60.,80.])
    if not fovs or any(not 0<float(f)<180 for f in fovs):
        raise ValueError('FOV seeds must be within (0, 180) degrees')
    initial_k = node['K']['value']
    default_aspect = 1. if initial_k is None else initial_k[1][1]/initial_k[0][0]
    aspect=float(options.get('aspect_ratio',default_aspect))
    if not np.isfinite(aspect) or aspect<=0:
        raise ValueError('Positive fy/fx aspect required')
    distortion = copy.deepcopy(node['distortion'])
    if distortion['value'] is None:
        distortion = value([0.]*5,'estimated')
    default_principal = [w/2, h/2] if initial_k is None else [initial_k[0][2], initial_k[1][2]]
    cx, cy = options.get('principal_seed_px', default_principal)
    def assign(x):
        t=np.eye(4);t[:3,3]=x[1:4];t[:3,:3]=Rotation.from_rotvec(x[4:7]).as_matrix()
        node['pose']=value(t.tolist(),'estimated')
        node['K']=value([[float(x[0]),0,float(x[7])],[0,float(x[0]*aspect),float(x[8])],[0,0,1]],'estimated')
        node['distortion']=distortion
    def residual(x):
        assign(x);result=[]
        inv=np.linalg.inv(np.asarray(node['pose']['value']))
        for entries in point_sets.values():
            for p,row in entries:
                q=(inv@np.r_[p,1])[:3];z=max(q[2],CLIP[0])
                uv = project_pixels(node, [[q[0],q[1],z]])[0]
                confidence=.25 if row.get('source') in ('estimated','derived') else 1.
                result.extend((np.asarray(uv)-row['uv'])*np.sqrt(row.get('weight',1)*confidence))
                result.append(max(0,CLIP[0]-q[2])*1e4)
        return np.asarray(result)
    solutions=[]
    pose_seed = node['pose']['value']
    pose_variables = set(parameters['variables']) & set(_POSE_PARAMETERS)
    pnp_seed = options.get('pnp_seed', pose_variables == set(_POSE_PARAMETERS))
    for fov in fovs:
        focal=w/(2*np.tan(np.deg2rad(fov)/2))
        if 'focal' not in parameters['variables'] and initial_k is not None:
            focal=initial_k[0][0]
        k=np.array([[focal,0,cx],[0,focal*aspect,cy],[0,0,1]])
        pose = None if pose_seed is None else np.asarray(pose_seed)
        if pose is None or (pnp_seed and pose_variables):
            for entries in point_sets.values():
                if len(entries)<max(3, options.get('min_pnp_points', 6)):
                    continue
                xx=np.asarray([p for p,_ in entries]);uv=np.asarray([r['uv'] for _,r in entries],float)
                ok,rv,tv=cv2.solvePnP(xx,uv,k,np.asarray(distortion['value']),flags=cv2.SOLVEPNP_SQPNP)
                if not ok:
                    continue
                extrinsic=np.eye(4);extrinsic[:3,:3]=cv2.Rodrigues(rv)[0];extrinsic[:3,3]=tv.ravel()
                pose=np.linalg.inv(extrinsic)
                break
        if pose is None:
            continue
        pose_vector = np.r_[pose[:3,3],Rotation.from_matrix(pose[:3,:3]).as_rotvec()]
        if pose_seed is not None:
            known = np.asarray(pose_seed)
            nominal = np.r_[known[:3,3],Rotation.from_matrix(known[:3,:3]).as_rotvec()]
            for j, parameter in enumerate(_POSE_PARAMETERS):
                if parameter not in pose_variables:
                    pose_vector[j] = nominal[j]
        x=np.r_[focal,pose_vector,cx,cy]
        limits = {'focal': (min(w/(2*np.tan(np.deg2rad(140)/2)), focal*.8),
                            max(w/(2*np.tan(np.deg2rad(15)/2)), focal*1.2)),
                  **parameters.get('bounds', {})}
        limits = {key: limit for key, limit in limits.items()
                  if key != 'focal' or 'focal' in parameters['variables']}
        indices, lower, upper = _fit_bounds(names, x, [focal*.2,*([.5]*3),*([1.5]*3),15,15],
                                           {**parameters,'bounds':limits}, require_initial=False)
        def expanded(y):
            full = x.copy()
            full[indices] = y
            return full
        solution=least_squares(lambda y: residual(expanded(y)),np.clip(x[indices],lower,upper),bounds=(lower,upper),
                               loss='soft_l1',max_nfev=options.get('max_nfev', 150),x_scale='jac')
        full=expanded(solution.x)
        solutions.append((float(np.mean(residual(full)**2)),solution,lower,upper,full))
    if not solutions:return need('Training metric correspondences for a PnP seed or an initial shared optical pose')
    _,solution,lower,upper,full=min(solutions,key=lambda r:r[0]);assign(full)
    count=len(solution.x)
    radius=(upper-lower)/2;singular=np.linalg.svd(solution.jac*radius[None,:],compute_uv=False)
    rank=int(np.count_nonzero(singular>singular[0]*1e-7));condition=float(singular[0]/max(singular[-1],1e-30))
    variance=float(np.sum(solution.fun**2)/max(1,len(solution.fun)-count))
    std=np.sqrt(np.maximum(0,np.diag(np.linalg.pinv(solution.jac.T@solution.jac)*variance)))
    fitted=metrics(project,candidate,train)
    report={**base_report,'train_after':fitted,'parameter_names':['fx_shared_fy_ratio' if name=='focal' else name for name in parameters['variables']],
        'fixed_parameters':['aspect_ratio',*[v for v in names if v not in parameters['variables']],'distortion'],'fov_seeds_deg':fovs,'selected_by':'train reprojection only',
        'point_singular_values':sv.tolist(),'jacobian_rank':rank,'parameter_count':count,'condition_number':condition,
        'uncertainty_std':std.tolist(),'uncertainty_scope':'local linearization; not physical certification',
        'bounds':{'lower':lower.tolist(),'upper':upper.tolist()},'seed_train_costs':[r[0] for r in solutions]}
    if rank<count or condition>1e7 or np.max(std/radius)>.25 or fitted['behind_camera']:
        return need('K/depth/translation or principal point/rotation ambiguity: add metric depths and pose diversity',**report)
    held_metrics=metrics(project,candidate,held);report['holdout_after']=held_metrics
    if held_metrics['behind_camera'] or held_metrics['rmse_px']>float(options.get('reprojection_px',5.)):
        return scene,{**report,'status':'REJECTED','reason':'Independent holdout failed; do not search seeds using this holdout'}
    sessions={images[r['observation']].get('session_id') for r in train}
    held_sessions={images[r['observation']].get('session_id') for r in held}
    independent=bool(held_sessions and None not in held_sessions and not sessions & held_sessions)
    anchors_verified=all(r.get('source') in ('measured','calibrated','verified') and r.get('evidence') for r in train+held)
    mapping_verified=not wrist or bool(scene.get('robot_model',{}).get('mapping_verified'))
    # Bootstrap leaves cx/cy/aspect/distortion uncalibrated. Full K remains ESTIMATED.
    node['K']['provenance']='optimized';node['pose']['provenance']='optimized'
    for key in ('K','pose'):node[key]['evidence']=['train-only pinhole initialization; holdout checked']
    node['calibration_quality']={'state':'ESTIMATED','intrinsic_state':'ESTIMATED','extrinsic_state':'ESTIMATED',
        'fixed_unverified_parameters':report['fixed_parameters'], 'independent_session_holdout':independent,
        'metric_anchors_verified':anchors_verified,'robot_mapping_verified':mapping_verified,
        'holdout_rmse_px':held_metrics['rmse_px'],'scope':report['scope'],'physical_verified':False}
    return candidate,{**report,'status':'IMPROVED','calibration_quality':node['calibration_quality'],
        'holdout_observations':sorted({r['observation'] for r in held}),
        'additional_evidence':['Verify principal point/aspect, peripheral distortion and independent metric poses before CALIBRATED']}


def assess_camera(project,scene,name,options):
    """No fitting: audit full pinhole K + shared extrinsic on fixed metric evidence."""
    from .camera import point_world
    from real2sim_builder.scene import frame_world
    candidate=copy.deepcopy(scene);node=next(c for c in candidate['cameras'] if c['id']==name)
    images={i['id']:i for i in annotation_evidence(project,scene)['images'] if i.get('id') and i.get('eligible') and i['camera']==name and i.get('role')!='reference_context'}
    rows=[r for r in annotation_evidence(project,scene)['landmarks'] if r.get('observation') in images and r.get('visible',True) and r.get('weight',1)>0]
    train=[r for r in rows if images[r['observation']]['split']=='train'];held=[r for r in rows if images[r['observation']]['split']=='validation']
    def missing(need,**extra):return scene,{**extra,'status':'NEEDS_MORE_DATA','target':'quality:'+name,'need':need}
    if len(train)<12 or len(held)<6:return missing('At least 12 train and 6 independent-session verification landmarks required')
    if node['frame'].startswith('robot_link_') and not scene.get('robot_model',{}).get('mapping_verified'):
        return missing('Wrist FK/joint mapping is manually estimated; camera physical calibration remains unverified')
    journal=project.root/'working/calibration_holdout_usage.jsonl'
    if journal.exists():
        import json
        used={identity for line in journal.read_text().splitlines() for identity in json.loads(line).get('holdout_observations',[])}
        if used & {r['observation'] for r in held}:return missing('Final calibration audit needs fresh holdout images not used in previous candidate/seed review')
    if {images[r['observation']].get('session_id') for r in train} & {images[r['observation']].get('session_id') for r in held}:
        return missing('Holdout must be from a separately collected session, not adjacent frames')
    if any(not images[r['observation']].get('session_id') for r in rows):return missing('Explicit independent session identity is required')
    if any(r.get('source') not in ('measured','calibrated','verified') or not r.get('evidence') for r in rows):
        return missing('Verified metric anchors with explicit evidence are required')
    for r in rows:
        if r.get('object'):
            obj=next(o for o in scene['objects'] if o['id']==r['object'])
            if any(obj[k]['provenance'] not in ('measured','calibrated') for k in ('pose','dimensions')):return missing('Metric object anchors must be locked and measured')
    if any(node[field]['value'] is None for field in ('K','pose','distortion')):return missing('Initialize camera and lens first')
    k=np.asarray(node['K']['value']);t=np.asarray(node['pose']['value'])
    x=np.r_[k[0,0],k[1,1],k[0,2],k[1,2],t[:3,3],Rotation.from_matrix(t[:3,:3]).as_rotvec()]
    kinematics = ObservationKinematics()

    def residual(params):
        proposal=copy.deepcopy(scene);camera=next(c for c in proposal['cameras'] if c['id']==name)
        camera['K']['value']=[[params[0],0,params[2]],[0,params[1],params[3]],[0,0,1]]
        pose=np.eye(4);pose[:3,3]=params[4:7];pose[:3,:3]=Rotation.from_rotvec(params[7:]).as_matrix();camera['pose']['value']=pose.tolist()
        result=[];views={}
        for r in train:
            key = r['observation']
            if key not in views:
                views[key]=observation_scene(proposal,images[key],project.root,complete=False,kinematics=kinematics)
            posed=views[key]
            uv,z=project_point(posed,camera,r,minimum_depth=CLIP[0]);result.extend(uv-r['uv'])
        return np.asarray(result)
    scale=np.r_[x[:2]*.2,[30,30],[.1]*3,[.4]*3];step=np.maximum(abs(x)*1e-6,1e-6)
    jac=np.column_stack([(residual(x+np.eye(10)[i]*step[i])-residual(x-np.eye(10)[i]*step[i]))/(2*step[i]) for i in range(10)])
    singular=np.linalg.svd(jac*scale[None,:],compute_uv=False)
    rank=int(np.count_nonzero(singular>singular[0]*1e-7));condition=float(singular[0]/max(singular[-1],1e-30))
    variance=max(float(options.get('pixel_uncertainty_px',1.))**2,float(np.mean(residual(x)**2)))
    if not np.isfinite(variance) or variance<=0:raise ValueError('Positive finite pixel uncertainty required')
    std=np.sqrt(np.maximum(0,np.diag(np.linalg.pinv(jac.T@jac)*variance)))
    if rank<10 or condition>1e7 or np.max(std/scale)>.25:return missing('Full K/pose remains unobservable or uncertain; supply noncoplanar depths and broader image coverage',jacobian_rank=rank,condition_number=condition,uncertainty_std=std.tolist())
    before=metrics(project,scene,train);validation=metrics(project,scene,held)
    if before['behind_camera'] or validation['behind_camera'] or validation['rmse_px']>float(options.get('reprojection_px',5.)):
        return scene,{'status':'REJECTED','target':'quality:'+name,'holdout_after':validation}
    node['calibration_quality']={'state':'CALIBRATED','intrinsic_state':'CALIBRATED','extrinsic_state':'CALIBRATED',
        'scope':'independent metric reprojection pinhole audit; not external physical certification',
        'independent_session_holdout':True,'physical_verified':False,'distortion_state':'ESTIMATED',
        'robot_mapping_verified':bool(scene.get('robot_model',{}).get('mapping_verified')),
        'holdout_rmse_px':validation['rmse_px'],'jacobian_rank':rank}
    node['calibration_quality']['input_sha256']=camera_calibration_signature(candidate,node)
    return candidate,{'status':'IMPROVED','target':'quality:'+name,'train_after':before,'holdout_after':validation,
        'jacobian_rank':rank,'condition_number':condition,'uncertainty_std':std.tolist(),'calibration_quality':node['calibration_quality'],
        'holdout_observations':sorted({r['observation'] for r in held}),'holdout_used_for_fitting':False}


from PIL import Image
from real2sim_builder.scene import frame_world, world_pose, local_path, value


def array(path):
    if path.suffix.lower() == '.npy':
        return np.load(path, allow_pickle=False)
    if path.suffix.lower() == '.npz':
        with np.load(path, allow_pickle=False) as stored:
            if len(stored.files) != 1:
                raise ValueError('Cloud/depth NPZ must contain one named array')
            return stored[stored.files[0]]
    return np.loadtxt(path)


from PIL import Image
from real2sim_builder.files import write, sha
from real2sim_builder.scene import local_path, value
from real2sim_builder.evidence import copy_input


def undistort_evidence(project):
    from ..cameras import rectification_parameters, rectify_points, rectify_rgb
    from ..capture import load_rectified_capture

    project.require_writable()
    if not (project.root / 'working/current_scene.yaml').exists():
        return
    scene = project.scene
    evidence = project.evidence
    changed = False
    for camera in scene['cameras']:
        already_rectified = 'original_K' in camera
        raw_distortion = camera['original_distortion'] if already_rectified else camera['distortion']
        if raw_distortion['value'] is None or camera['K']['value'] is None:
            continue
        distortion = np.asarray(raw_distortion['value'], float)
        if not np.any(distortion):
            continue
        images = [row for row in evidence['images'] if row['camera'] == camera['id']
                  and row.get('role') != 'model_reference']
        if any(not row.get('rectification') for row in images) and any(
                row['camera'] == camera['id'] for row in scene.get('view_registrations', {}).values()):
            raise ValueError('Rectify source evidence before binding cropped or registered views')
        raw_k = camera['original_K'] if already_rectified else camera['K']
        resolution = tuple(camera['resolution'])
        if already_rectified:
            params = dict(resolution=list(resolution), raw_K=raw_k['value'], raw_distortion=distortion.tolist(),
                          newCameraMatrix=camera['K']['value'])
        else:
            # If evidence publication succeeded before a process stopped, use
            # its saved output matrix and finish publishing the Scene.
            saved = next((row['rectification'] for row in images if isinstance(row.get('rectification'), dict)), None)
            params = saved or rectification_parameters(raw_k['value'], distortion, resolution)
            if (params['raw_K'] != raw_k['value'] or params['raw_distortion'] != distortion.tolist()
                    or params['resolution'] != list(resolution)):
                raise ValueError('Saved rectification differs from the source Camera')
        for image in images:
            if image.get('rectification') == params:
                continue
            if image.get('rectification') or image.get('pixel_from_camera') is not None or image.get('exif_orientation', 1) != 1:
                raise ValueError('Rectification requires original sensor-grid evidence')
            if tuple(image['resolution']) != resolution:
                raise ValueError('Distortion calibration and image resolutions differ')
            project.checkpoint()
            old_path = image['path']
            original = local_path(project.root, old_path)
            if sha(original) != image['sha256']:
                raise ValueError('Source image changed before rectification')
            corrected = load_rectified_capture(original, params)
            scratch = project.root / 'scratch/undistorted.png'
            scratch.parent.mkdir(exist_ok=True)
            Image.fromarray(corrected).save(scratch)
            image['original_path'] = old_path
            image['original_sha256'] = image['sha256']
            image['path'] = copy_input(project, scratch, 'calibrated')
            image['sha256'] = sha(project.root / image['path'])
            image['rectification'] = params
            changed = True
            for mask in evidence['masks']:
                if mask['image'] != old_path:
                    continue
                pixels = np.asarray(Image.open(local_path(project.root, mask['path'])).convert('L'))
                if pixels.shape[::-1] != resolution:
                    raise ValueError('Rectification mask has wrong resolution')
                Image.fromarray(rectify_rgb(pixels, params, nearest=True)).save(scratch)
                mask['original_path'] = mask['path']
                mask['path'] = copy_input(project, scratch, 'calibrated')
                mask['image'] = image['path']
        for landmark in evidence['landmarks']:
            if landmark['camera'] == camera['id'] and 'original_uv' not in landmark:
                landmark['original_uv'] = copy.deepcopy(landmark['uv'])
                landmark['uv'] = rectify_points([landmark['uv']], params)[0].tolist()
                changed = True
        if not already_rectified:
            camera['original_distortion'] = copy.deepcopy(raw_distortion)
            camera['original_K'] = copy.deepcopy(raw_k)
            source = 'calibrated' if raw_k['provenance'] in ('calibrated', 'measured') and raw_distortion['provenance'] in ('calibrated', 'measured') else 'derived'
            camera['K'] = value(params['newCameraMatrix'], source, ['OpenCV full-resolution rectified pixel grid'])
            camera['distortion'] = value([0.] * len(distortion), source, ['OpenCV rectified pixel grid'])
            changed = True
    if changed:
        project.write_evidence(evidence)
        project.save_scene(scene)
