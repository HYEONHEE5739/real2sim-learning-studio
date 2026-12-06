"""Author articulated MJCF for publication and pre-modular package compatibility."""
from collections.abc import Mapping
import copy
import hashlib
import json
import xml.etree.ElementTree as ET

import numpy as np
from scipy.spatial.transform import Rotation

from scene_contract.transforms import resolve_transform
from ..fingertip_pads import PAD

KP=(55.,30.,25.,12.,7.,4.)
KD=(.7,.8,.7,.5,.5,.3)
SO101_POSITION_FORCE_LIMIT=30.

def numbers(values):
    return ' '.join((f'{float(v):.12g}' for v in np.asarray(values).reshape(-1)))

def transform(value):
    t = np.asarray(value, dtype=float)
    if t.shape != (4, 4) or not np.isfinite(t).all() or (not np.allclose(t[3], [0, 0, 0, 1])) or (not np.allclose(t[:3, :3].T @ t[:3, :3], np.eye(3), atol=1e-06)) or (not np.isclose(np.linalg.det(t[:3, :3]), 1.0, atol=1e-06)):
        raise ValueError('Expected finite rigid 4x4 transform')
    return t

def pose_attrs(value):
    t = transform(value)
    q = Rotation.from_matrix(t[:3, :3]).as_quat()
    return {'pos': numbers(t[:3, 3]), 'quat': numbers(q[[3, 0, 1, 2]])}

def origin(node):
    t = np.eye(4)
    if node is not None:
        t[:3, 3] = np.fromstring(node.get('xyz', '0 0 0'), sep=' ')
        t[:3, :3] = Rotation.from_euler('xyz', np.fromstring(node.get('rpy', '0 0 0'), sep=' ')).as_matrix()
    return t

def robot_xml(urdf, base_pose, finger_convex, contact_pads, *, pose_only=False):
    from robot_learning_workbench.robot.calibration import JOINTS

    # The selected URDF already contains the baked Geometry residual.
    offsets = dict.fromkeys(JOINTS, 0.)
    root = ET.parse(urdf).getroot()
    links = {link.get('name'): link for link in root.findall('link')}
    joints = root.findall('joint')
    children = {j.find('child').get('link') for j in joints}
    bases = set(links) - children
    if len(bases) != 1:
        raise ValueError('URDF must have a single fixed robot base')
    movable = {j.get('name'): j for j in joints if j.get('type') != 'fixed'}
    if set(movable) != set(JOINTS):
        raise ValueError('URDF must have the six named SO101 revolute joints')
    result = ET.Element('mujocoinclude')
    assets = ET.SubElement(result, 'asset')
    meshes = {}
    source_hashes = {str(urdf): hashlib.sha256(urdf.read_bytes()).hexdigest()}
    if finger_convex is not None and finger_convex.get('schema') != 'so101.finger-convex-parts/1':
        raise ValueError('Unknown SO101 finger collision export')
    convex_parts = {(entry['link'], entry['collision_index']): entry for entry in (finger_convex or {}).get('meshes',[])}
    materials = {m.get('name'): m.find('color').get('rgba') for m in root.findall('material')}
    world = ET.SubElement(result, 'worldbody')

    def add_link(parent, name, frame, joint=None):
        if joint is not None and joint.get('type') != 'fixed':
            axis = np.fromstring(joint.find('axis').get('xyz'), sep=' ')
            motion = np.eye(4)
            motion[:3, :3] = Rotation.from_rotvec(axis / np.linalg.norm(axis) * offsets[joint.get('name')]).as_matrix()
            frame = frame @ motion
        if name == 'tool0':
            ET.SubElement(parent, 'site', name='tool0', size='.002', rgba='0 1 0 0', **pose_attrs(frame))
            return
        body = ET.SubElement(parent, 'body', name='robot_' + name, **pose_attrs(frame))
        if joint is not None and joint.get('type') != 'fixed':
            if joint.get('type') != 'revolute':
                raise ValueError('Only SO101 revolute joints supported')
            limit = joint.find('limit')
            ET.SubElement(body, 'joint', name=joint.get('name'), type='hinge', axis=joint.find('axis').get('xyz'), range=f"{limit.get('lower')} {limit.get('upper')}", damping='0', armature='.001')
        inertial = links[name].find('inertial')
        if inertial is None or inertial.find('mass')is None or inertial.find('inertia')is None:
            # A bare fixed frame carries coordinates only. A physical welded
            # accessory still needs explicit inertials for Physics.
            bare_frame = not (links[name].findall('visual') or links[name].findall('collision'))
            fixed = joint is not None and joint.get('type') == 'fixed'
            if not (inertial is None and fixed and (pose_only or bare_frame)):
                raise ValueError('URDF link '+name+': explicit inertial mass and inertia tensor required for Native MuJoCo')
        else:
            tensor = inertial.find('inertia').attrib
            inertia = np.array([[float(tensor['ixx']), float(tensor['ixy']), float(tensor['ixz'])], [float(tensor['ixy']), float(tensor['iyy']), float(tensor['iyz'])], [float(tensor['ixz']), float(tensor['iyz']), float(tensor['izz'])]])
            inertial_pose = origin(inertial.find('origin'))
            inertia = inertial_pose[:3, :3] @ inertia @ inertial_pose[:3, :3].T
            ET.SubElement(body, 'inertial', pos=numbers(inertial_pose[:3, 3]), mass=inertial.find('mass').get('value'), fullinertia=numbers([inertia[0, 0], inertia[1, 1], inertia[2, 2], inertia[0, 1], inertia[0, 2], inertia[1, 2]]))
        for kind in ('visual', 'collision'):
            for (index, geom) in enumerate(links[name].findall(kind)):
                mesh = geom.find('geometry/mesh')
                if mesh is None:
                    raise ValueError('Expected SO101 mesh geometry')
                path = (urdf.parent / mesh.get('filename')).resolve()
                scale = mesh.get('scale', '1 1 1')
                key = (str(path), scale)
                if key not in meshes:
                    meshes[key] = f'mesh_{len(meshes)}'
                    ET.SubElement(assets, 'mesh', name=meshes[key], file=str(path), scale=scale)
                    source_hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
                attributes = {'name': f'{name}_{kind}_{index}', 'type': 'mesh', 'mesh': meshes[key], **pose_attrs(origin(geom.find('origin')))}
                pad = geom.get('name') == PAD
                if pad:
                    attributes['name'] = f'{name}_fingertip_pad'
                    if kind == 'collision':
                        attributes['name'] += '_contact'
                if kind == 'collision' and name in ('gripper', 'jaw')and finger_convex is not None:
                    entry = convex_parts.get((name, index))
                    if not entry or entry['source_sha256'] != source_hashes[str(path)]:
                        raise ValueError('Finger collision STL changed; regenerate offline convex export: ' + str(path))
                    if not entry['parts']:
                        raise ValueError('Empty finger collision export')
                    for (part_index, part) in enumerate(entry['parts']):
                        part_name = f'{name}_collision_{index}_part_{part_index}'
                        ET.SubElement(assets, 'mesh', name=part_name, vertex=numbers(part['vertices']), face=' '.join((str(int(v)) for row in part['faces'] for v in row)), scale=scale)
                        ET.SubElement(body, 'geom', **{**attributes, 'name': part_name, 'mesh': part_name, 'contype': '2', 'conaffinity': '1', 'group': '3', 'rgba': '0 0 0 0'})
                    continue
                if kind == 'visual':
                    material = geom.find('material')
                    attributes.update(contype='0', conaffinity='0', group='2', rgba=materials.get(material.get('name') if material is not None else '', '.7 .7 .7 1'))
                    if pad:
                        attributes['rgba'] = material.find('color').get('rgba')
                else:
                    attributes.update(contype='2', conaffinity='1', group='3', rgba='0 0 0 0')
                    if pad:
                        attributes.update(mass='0', friction='1 .005 .0001', priority='1',
                                          condim='4', solref='.004 1', solimp='.95 .99 .001')
                ET.SubElement(body, 'geom', **attributes)
        for child_joint in joints:
            if child_joint.find('parent').get('link') == name:
                add_link(body, child_joint.find('child').get('link'), origin(child_joint.find('origin')), child_joint)
    add_link(world, next(iter(bases)), base_pose)
    actuators = ET.SubElement(result, 'actuator')
    limits = []
    for (index, name) in enumerate(JOINTS):
        limit = movable[name].find('limit')
        limits.append([float(limit.get('lower')), float(limit.get('upper'))])
        effort = SO101_POSITION_FORCE_LIMIT
        ET.SubElement(actuators, 'position', name='target_' + name, joint=name, kp=str(KP[index]), kv=str(KD[index]), ctrlrange=numbers(limits[-1]), forcerange=numbers([-effort, effort]))
    if contact_pads.get('schema') != 'so101.usd-contact-pads/1':
        raise ValueError('Unknown SO101 contact pad export')
    for pad in contact_pads['pads']:
        body = result.find(".//body[@name='robot_" + pad['link'] + "']")
        if body is None: raise ValueError('Contact pad link missing: ' + pad['link'])
        ET.SubElement(body, 'geom', name=pad['link']+'_contact_pad', type='box',
            size=numbers(np.asarray(pad['dimensions_m'])/2), **pose_attrs(pad['T_link']),
            rgba=numbers(pad['rgba']), contype='2' if pad['collision'] else '0',
            conaffinity='1' if pad['collision'] else '0', friction=numbers([pad['dynamic_friction'],.005,.0001]),
            priority='1',condim='4',solref='.004 1',solimp='.95 .99 .001')
    result.tag='mujoco'
    ET.SubElement(result,'compiler',angle='radian',autolimits='true',inertiafromgeom='false')
    return result, limits, source_hashes


def apply_visual_gamma(root, gamma):
    """Explicit render-only transfer for Scene colors; never alter colliders."""
    if type(gamma) not in (int, float) or not np.isfinite(gamma) or gamma <= 0:
        raise ValueError('visual_color_gamma must be finite and positive')
    if gamma == 1:
        return
    for geom in root.findall('.//geom'):
        if geom.get('group') != '2' or geom.get('rgba') is None:
            continue
        rgba = np.fromstring(geom.get('rgba'), sep=' ')
        rgba[:3] = np.clip(rgba[:3], 0, 1) ** gamma
        geom.set('rgba', numbers(rgba))


def _collision_inputs(package):
    from robot_learning_workbench.robot.calibration import package_asset

    binding=package.scene['robot'].get('collision');result={}
    if not binding:return {'finger_convex_parts':None,'contact_pads':{'schema':'so101.usd-contact-pads/1','pads':[]}}
    for kind,schema in [('finger_convex_parts','so101.finger-convex-parts/1'),('contact_pads','so101.usd-contact-pads/1')]:
        declaration=binding[kind];payload=json.loads(package_asset(package,declaration['asset_path']).read_text())
        if payload.get('schema')!=schema:raise ValueError('Unknown Collision schema')
        identities={row['mesh']:row['source_sha256'] for row in payload['meshes']} if kind=='finger_convex_parts' else payload['source_sha256']
        if set(identities)!=set(declaration['sources']):raise ValueError('Collision source identity set mismatch')
        for name,digest in identities.items():
            source=declaration['sources'][name]
            if source['sha256']!=digest or hashlib.sha256(package_asset(package,source['asset_path']).read_bytes()).hexdigest()!=digest:raise ValueError('Collision source hash mismatch')
        result[kind]=payload
    return result


def _restore_unassigned_robot_colors(output, objects, urdf, canonical):
    """Supply the rig finish to older packages that saved the importer fallback."""
    from real2sim_builder.exporters.mjcf import material_parameters
    from real2sim_builder.robot_appearance import (
        CAMERA_ATLAS_GAIN, CAMERA_ATLAS_SHA, LEGACY_UNASSIGNED_COLOR, WRIST_CAM_URDF, photographed_surfaces,
    )
    model_sha = canonical.get('robot_model', {}).get('model_sha256')
    if model_sha != WRIST_CAM_URDF or hashlib.sha256(urdf.read_bytes()).hexdigest() != model_sha:
        return
    surfaces = photographed_surfaces(ET.parse(urdf).getroot(), model_sha)
    for name, obj in objects.items():
        color = obj.get('color', {})
        if (obj.get('role') != 'reference_robot' or obj.get('material') or color.get('evidence')
                or color.get('provenance') != 'estimated'):
            continue
        geom = output.find(f".//geom[@name='builder_{name}_visual_0']")
        if geom is None:
            continue
        texture = obj['visual'].get('texture')
        if texture:
            if (obj.get('link') == 'wrist_camera_mount_link' and color.get('value') == [1., 1., 1.]
                    and canonical['assets'][texture]['sha256'] == CAMERA_ATLAS_SHA):
                geom.set('rgba', numbers([*CAMERA_ATLAS_GAIN, 1.]))
            continue
        if name not in surfaces or color.get('value') != LEGACY_UNASSIGNED_COLOR or geom.get('material'):
            continue
        surface = surfaces[name]
        geom.set('rgba', numbers([*surface['color']['value'], 1.]))
        mat_name = f'builder_{name}_material_0'
        ET.SubElement(output.find('asset'), 'material', name=mat_name,
                      **{k: str(v) for k, v in material_parameters(surface).items()})
        geom.set('material', mat_name)


def _apply_revision_lighting(output, authored, width, height):
    visual = authored.find('visual')
    lights = authored.findall('worldbody/light')
    if visual is not None:
        visual = copy.deepcopy(visual)
        viewport = visual.find('global')
        if viewport is None:
            viewport = ET.SubElement(visual, 'global')
        viewport.set('offwidth', str(width))
        viewport.set('offheight', str(height))
        output.remove(output.find('visual'))
        output.append(visual)
    if (statistic := authored.find('statistic')) is not None:
        output.append(copy.deepcopy(statistic))
    if visual is not None or lights:
        world = output.find('worldbody')
        world.remove(world.find('light'))
        world.extend(copy.deepcopy(lights))


def assemble_scene_xml(scene, cfg, *, projection_adapter=False, pose_only=False, legacy_state=True):
    """Author Native MJCF at export time or load a pre-modular Scene."""
    from robot_learning_workbench.robot.calibration import execution_urdf, mujoco_dynamics_urdf, package_asset

    canonical=json.loads(package_asset(scene,'authored_scene.json').read_text())if (scene.root/'authored_scene.json').is_file()else json.loads(package_asset(scene,'provenance.json').read_text())['original_scene']
    objects={obj['id']:obj for obj in canonical['objects']};frames=scene.scene['frames']
    base=resolve_transform(frames,source='robot_base',target='world')
    urdf=execution_urdf(scene)
    binding = scene.scene['robot']
    padded = binding.get('fingertip_dynamics_urdf') or binding.get('fingertip_urdf')
    if padded:
        model = package_asset(scene, padded)
        collision = {'finger_convex_parts': None, 'contact_pads': {'schema': 'so101.usd-contact-pads/1', 'pads': []}}
    else:
        model = mujoco_dynamics_urdf(scene)
        collision = _collision_inputs(scene)
    robot,limits,_=robot_xml(model,base,collision['finger_convex_parts'],collision['contact_pads'],pose_only=pose_only)
    limits=np.asarray(limits)
    native_path=package_asset(scene,scene.scene['engines']['mujoco']['asset_path']);authored=ET.parse(native_path).getroot()
    output=ET.Element('mujoco',model='so101_workbench')
    ET.SubElement(output,'compiler',angle='radian',autolimits='true',inertiafromgeom='false')
    option=ET.SubElement(output,'option',timestep=str(cfg.physics_timestep_s),integrator='implicitfast',gravity='0 0 -9.81',cone='elliptic',iterations='100',tolerance='1e-10',impratio='10',noslip_iterations='10')
    ET.SubElement(option,'flag',multiccd='enable')
    default=ET.SubElement(output,'default');ET.SubElement(default,'geom',friction='1 .005 .0001',condim='3',contype='1',conaffinity='3',solref='.01 1')
    visual=ET.SubElement(output,'visual');ET.SubElement(visual,'global',offwidth=str(cfg.width),offheight=str(cfg.height));ET.SubElement(visual,'quality',shadowsize='2048',offsamples='4');ET.SubElement(visual,'map',znear='.001');ET.SubElement(visual,'headlight',ambient='.45 .45 .45',diffuse='.2 .2 .2',specular='0 0 0')
    assets=robot.find('asset');renames={node.get('name'):'builder_'+node.get('name') for node in authored.find('asset')}
    for original in authored.find('asset'):
        asset=copy.deepcopy(original);asset.set('name',renames[asset.get('name')])
        for key in ('mesh','material','texture'):
            if asset.get(key) in renames:asset.set(key,renames[asset.get(key)])
        if asset.get('file'):asset.set('file',str(package_asset(scene,(native_path.parent/asset.get('file')).relative_to(scene.root).as_posix())))
        assets.append(asset)
    output.append(assets);world=robot.find('worldbody');output.append(world);output.append(robot.find('actuator'))
    ET.SubElement(world,'light',pos='0 0 1',dir='-.3 -.4 -1',directional='true',castshadow='false',ambient='.25 .25 .25',diffuse='.5 .5 .5',specular='.05 .05 .05')
    dynamic=tuple(cfg.active_object_ids);replaced={obj['link'] for obj in objects.values() if obj['role']=='reference_robot'}
    authored_pads = {obj['link'] for obj in objects.values() if obj.get('rig_fingertip_pad')}
    for body in world.findall('.//body'):
        link = body.get('name').removeprefix('robot_')
        if link in replaced:
            for geom in list(body.findall('geom')):
                if ('_visual_' in geom.get('name','')
                        or link in authored_pads and geom.get('name') == f'{link}_fingertip_pad'):
                    body.remove(geom)
    def world_pose(name):return resolve_transform(frames,source=scene.scene['objects'][name]['frame_id'],target='world')
    def mounted(frame):
        while frame!='world':
            if frame.startswith('robot_link_'):return frame.removeprefix('robot_link_')
            frame=canonical['frames'][frame]['parent']
        return None
    from scene_contract.objects import present_objects
    # Pose replays the saved arrangement. Recipe membership selects Physics bodies.
    present = scene.scene['objects'] if pose_only or not legacy_state else present_objects(scene.scene,dynamic)
    excluded=set(objects)-set(present)
    if not pose_only and cfg.object_ids is not None:excluded.update(name for name,obj in objects.items() if obj['role'] in ('manipulable_object','receptacle') and name not in cfg.object_ids)
    while True:
        dependent={name for name,obj in objects.items() if obj.get('parent_object') in excluded}
        if dependent<=excluded:break
        excluded|=dependent
    for source in authored.find('worldbody').findall('body'):
        name=source.get('name');obj=objects[name]
        if name in excluded:continue
        physical=cfg.object_physics.get(name);local=np.eye(4)
        if physical is None:
            declared=scene.scene['objects'][name]['physics'];mass=declared.get('mass_kg');mass=mass.get('value')if isinstance(mass,Mapping)else mass
            friction=declared.get('friction');friction=friction.get('value')if isinstance(friction,Mapping)else friction
            if name in dynamic and(mass is None or mass<=0):raise ValueError(name+': declare positive mass_kg for a dynamic Scene object')
            physical={'role':'DYNAMIC_MANIPULAND'if name in dynamic else'STATIC','mass_kg':mass,'collision':obj['role']!='reference_robot','material':{'dynamic_friction':1. if friction is None else friction}}
        if obj['role']=='reference_robot':
            body=world.find(".//body[@name='robot_"+obj['link']+"']");local=transform(obj['link_local_pose'])
        elif mounted(obj['frame']):
            link=mounted(obj['frame']);body=world.find(".//body[@name='robot_"+link+"']");local=np.linalg.inv(resolve_transform(frames,source='robot_link_'+link,target='world'))@world_pose(name)
        elif obj.get('parent_object'):
            parent=obj['parent_object'];body=world.find("body[@name='"+parent+"']");local=np.linalg.inv(world_pose(parent))@world_pose(name)
        else:
            body=ET.SubElement(world,'body',name=name,**pose_attrs(world_pose(name)))
            if name in dynamic:
                if physical is None or physical['role']!='DYNAMIC_MANIPULAND' or not physical['mass_kg']>0:raise ValueError('Dynamic object requires explicit positive mass/physics')
                ET.SubElement(body,'freejoint',name='object_free_'+name)
                dimensions=scene.scene['objects'][name].get('task_geometry',{}).get('dimensions_m');mass=float(physical['mass_kg'])
                if dimensions is not None:
                    size=np.asarray(dimensions,float)
                    ET.SubElement(body,'inertial',pos='0 0 0',mass=str(mass),diaginertia=numbers(mass/12*(size@size-size**2)))
                else:output.find('compiler').set('inertiafromgeom','auto')
        if body is None:raise ValueError('Missing runtime geometry owner: '+name)
        collision_count=sum('_visual_'not in g.get('name','')for g in source.findall('geom'))
        for original in source.findall('geom'):
            visual_geom='_visual_' in original.get('name','');is_collision=not visual_geom and physical is not None and physical['collision']
            if not visual_geom and not is_collision:continue
            geom=copy.deepcopy(original);t=np.eye(4);t[:3,3]=np.fromstring(geom.get('pos','0 0 0'),sep=' ');q=np.fromstring(geom.get('quat','1 0 0 0'),sep=' ');t[:3,:3]=Rotation.from_quat(q[[1,2,3,0]]).as_matrix();geom.attrib.update(pose_attrs(local@t));geom.set('name','builder_'+geom.get('name'))
            for key in ('mesh','material'):
                if geom.get(key):geom.set(key,renames[geom.get(key)])
            geom.set('contype','1' if is_collision else '0');geom.set('conaffinity','3' if is_collision else '0');geom.set('mass','0');geom.set('group','3' if is_collision else '2')
            if is_collision and name in dynamic and body.find('inertial')is None:
                geom.set('mass',str(float(physical['mass_kg'])/collision_count))
            if is_collision:geom.set('rgba','0 0 0 0');geom.set('friction',numbers([physical['material']['dynamic_friction'],.005,.0001]))
            body.append(geom)
    from real2sim_builder.cameras import mujoco_intrinsics
    for name,camera in scene.scene['cameras'].items():
        original=next(c for c in canonical['cameras'] if c['id']==name)
        if any(camera['distortion']):
            if not projection_adapter:raise ValueError('MuJoCo requires explicitly undistorted camera input outside the Native Real/Sim projection adapter')
            projection=json.loads(package_asset(scene,'camera_projection.json').read_text())
            if projection.get('cameras',{}).get(name,{}).get('distortion')!=list(camera['distortion']):
                raise ValueError('MuJoCo camera distortion requires a matching manifest-bound projection adapter')
        link=mounted(original['frame'])
        if link:
            parent=world.find(".//body[@name='robot_"+link+"']");pose=resolve_transform(frames,source=camera['frame_id'],target='robot_link_'+link)
        else:parent=world;pose=resolve_transform(frames,source=camera['frame_id'],target='world')
        width, height = (cfg.width, cfg.height) if legacy_state else camera['resolution']
        pose[:3,:3]=pose[:3,:3]@np.diag([1.,-1.,-1.]);k=np.array(camera['K'],float);k[0]*=width/camera['resolution'][0];k[1]*=height/camera['resolution'][1]
        intrinsic=mujoco_intrinsics(k, (width, height))
        ET.SubElement(parent,'camera',name=name,**pose_attrs(pose),resolution=f'{width} {height}',sensorsize=f'{width} {height}',focal=numbers(intrinsic[:2]),principal=numbers(intrinsic[2:]))
    # Preserve the historical Physics state identity for recorded snapshots.
    # The verified package manifest already pins the authored appearance.
    model_sha = None
    if legacy_state:
        state_model = output
        if cfg.visual_color_gamma != 1.0:
            state_model = copy.deepcopy(output)
            apply_visual_gamma(state_model, cfg.visual_color_gamma)
        state_xml = ET.tostring(state_model, encoding='unicode').replace(str(scene.root), 'package:')
        model_sha = hashlib.sha256((state_xml + scene.identity.manifest_sha256).encode()).hexdigest()
    width, height = cfg.width, cfg.height
    if not legacy_state and scene.scene['cameras']:
        resolutions = [camera['resolution'] for camera in scene.scene['cameras'].values()]
        width = max(size[0] for size in resolutions)
        height = max(size[1] for size in resolutions)
    _apply_revision_lighting(output, authored, width, height)
    _restore_unassigned_robot_colors(output, objects, urdf, canonical)
    apply_visual_gamma(output, cfg.visual_color_gamma)
    return output, model_sha, limits, urdf, base
