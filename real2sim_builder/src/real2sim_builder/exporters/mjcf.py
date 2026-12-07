# Algorithms ported from the original Builder; source SHA/AST in BU evidence.
# Official formats: https://mujoco.readthedocs.io/en/3.3.7/XMLreference.html
# https://openusd.org/release/api/class_usd_geom_camera.html
"""Compile the canonical description directly to MJCF. No USD dependency."""
from pathlib import Path
import copy
import xml.etree.ElementTree as ET
import os
import json
import numpy as np
from scipy.spatial.transform import Rotation
from real2sim_builder.scene import validate, world_pose, local_path
from ..calibration.geometry import parts
from ..files import sha


def numbers(x):return ' '.join(format(float(v),'.12g') for v in np.asarray(x).ravel())
def pose(t):
    q=Rotation.from_matrix(t[:3,:3]).as_quat()
    return {'pos':numbers(t[:3,3]),'quat':numbers(np.r_[q[3],q[:3]])}


def material_parameters(obj,part=None):
    """PBR authoring to native Phong approximation, not material calibration."""
    material=obj.get('material',{})
    part=part or{}
    roughness=part.get('roughness',material.get('roughness',{}).get('value',.5))
    metallic=part.get('metallic',material.get('metallic',{}).get('value',0.))
    return {'shininess':1.-roughness,'specular':.5+.5*metallic}


def export(scene,root,path):
    validate(scene,root,complete=True);path=Path(path)
    model=ET.Element('mujoco',model=scene['name']);ET.SubElement(model,'compiler',angle='radian',autolimits='true')
    custom=ET.SubElement(model,'custom')
    ET.SubElement(custom,'text',name='canonical_frames',data=json.dumps(scene['frames'],sort_keys=True))
    ET.SubElement(custom,'text',name='semantic_roles',data=json.dumps({o['id']:o['role'] for o in scene['objects']},sort_keys=True))
    option=ET.SubElement(model,'option',timestep='.002',gravity='0 0 -9.81')
    # Same native contact setting as the Workbench physics model. A convex mesh
    # resting on a flat support needs multiple contacts, not a single point.
    ET.SubElement(option,'flag',multiccd='enable')
    visual=ET.SubElement(model,'visual')
    width=max(c['resolution'][0] for c in scene['cameras']);height=max(c['resolution'][1] for c in scene['cameras'])
    ET.SubElement(visual,'global',offwidth=str(width),offheight=str(height))
    from real2sim_builder.cameras import CLIP
    ET.SubElement(model,'statistic',extent='1')
    ET.SubElement(visual,'map',znear=str(CLIP[0]),zfar=str(CLIP[1]))
    ET.SubElement(visual,'quality',offsamples='4')
    ET.SubElement(visual,'headlight',ambient=numbers(scene['lights']['ambient']['value']),diffuse='.7 .7 .7',specular='.1 .1 .1')
    assets=ET.SubElement(model,'asset');world=ET.SubElement(model,'worldbody');mesh_names={};texture_names={}
    for obj in scene['objects']:
        body=ET.SubElement(world,'body',name=obj['id'],**pose(world_pose(scene,obj)))
        mass=obj['physics']['mass_kg']['value'];dynamic=obj['role']=='manipulable_object' and mass is not None and mass>0
        if dynamic: ET.SubElement(body,'freejoint',name=obj['id']+'_free')
        collisions=parts(obj,'collision')
        for field in ('visual','collision'):
            for i,part in enumerate(parts(obj,field)):
                attrs={'name':obj['id']+'_'+field+'_'+str(i),**pose(part['pose']),
                    'contype':'0' if field=='visual' else '1','conaffinity':'0' if field=='visual' else '1',
                    'group':'1' if field=='visual' else '3','rgba':numbers([*part.get('color',obj['color']['value'] or [.5]*3),1 if field=='visual' else 0]),
                    'mass':str(float(mass)/len(collisions)) if dynamic and field=='collision' else '0'}
                # Default 20ms soft contacts can cross thin container floors at
                # impact, even with smaller timesteps. Use a critically damped
                # 4ms response (2 * timestep), also used by native contact pads.
                # This is a solver setting, not a measured material stiffness.
                if field=='collision':attrs['solref']='.004 1'
                kind=part['type'];dims=part['dimensions'];attrs['type']=kind
                if kind=='box':attrs['size']=numbers(dims/2)
                elif kind=='sphere':
                    if not np.allclose(dims,dims[0]):raise ValueError('Sphere requires equal dimensions')
                    attrs['size']=str(dims[0]/2)
                elif kind=='cylinder':
                    if not np.isclose(dims[0],dims[1]):raise ValueError('Cylinder requires equal diameters')
                    attrs['size']=numbers([dims[0]/2,dims[2]/2])
                elif kind=='mesh':
                    visual_only = field == 'visual'
                    key=(part['asset'],tuple(part.get('scale',[1,1,1])),visual_only)
                    if key not in mesh_names:
                        name='mesh_'+str(len(mesh_names));mesh_names[key]=name
                        mesh = ET.SubElement(assets,'mesh',name=name,file=os.path.relpath(local_path(root,scene['assets'][part['asset']]['path']),path.parent),scale=numbers(key[1]))
                        # A decal or open visual shell has area but no volume.
                        # Its mass is zero. Collision retains volumetric inertia.
                        if visual_only:
                            mesh.set('inertia', 'shell')
                    attrs['mesh']=mesh_names[key]
                friction=obj['physics']['friction']['value']
                if friction is not None:attrs['friction']=numbers([friction,.005,.0001])
                texture=part.get('texture',obj['visual'].get('texture')) if field=='visual' else None
                material={}
                if texture:
                    if texture not in texture_names:
                        name='texture_'+str(len(texture_names));texture_names[texture]=name
                        ET.SubElement(assets,'texture',name=name,type='2d',file=os.path.relpath(local_path(root,scene['assets'][texture]['path']),path.parent))
                    material.update(texture=texture_names[texture],texrepeat='1 1',texuniform='true')
                if field=='visual'and(obj.get('material')or 'roughness'in part or 'metallic'in part):
                    material.update({k:str(v)for k,v in material_parameters(obj,part).items()})
                if material:
                    name=obj['id']+'_material_'+str(i);ET.SubElement(assets,'material',name=name,**material);attrs['material']=name
                ET.SubElement(body,'geom',**attrs)
    for light in scene['lights'].get('sources',[]):
        t=np.asarray(light['pose']['value']);gain=float(light['energy']['value'])/1000
        ET.SubElement(world,'light',name='light_'+light['id'],pos=numbers(t[:3,3]),dir=numbers(-t[:3,2]),
            directional='true' if light['type']=='sun' else 'false',diffuse=numbers(np.asarray(light['color']['value'])*gain))
    from real2sim_builder.cameras import OPTICAL_TO_RENDER, mujoco_intrinsics
    conversion=OPTICAL_TO_RENDER
    for camera in scene['cameras']:
        k=np.asarray(camera['K']['value']);w,h=camera['resolution']
        if np.any(np.asarray(camera['distortion']['value'])!=0):raise ValueError('Undistort evidence before exporting pinhole simulator cameras')
        intrinsic = mujoco_intrinsics(k, (w, h))
        ET.SubElement(world,'camera',name=camera['id'],**pose(world_pose(scene,camera)@conversion),
            resolution=f'{w} {h}',sensorsize=f'{w} {h}',focal=numbers(intrinsic[:2]),
            principal=numbers(intrinsic[2:]))
    ET.indent(model);ET.ElementTree(model).write(path,encoding='unicode',xml_declaration=True)
    return {o['id']:'/worldbody/'+o['id'] for o in scene['objects']}


_ASSET_ATTRIBUTES = ('mesh', 'material', 'texture')


def _asset_references(tree):
    return {(key, node.attrib[key]) for node in tree.iter()
            for key in _ASSET_ATTRIBUTES if key in node.attrib}


def _used_assets(assets, bodies):
    references = _asset_references(bodies)
    for asset in assets:
        if (asset.tag, asset.get('name')) in references:
            references.update(_asset_references(asset))
    return [asset for asset in assets if (asset.tag, asset.get('name')) in references]


def _write_xml(path, root):
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)


def export_articulation(package):
    """Bake a relocatable base and selectable world-body modules in staging."""
    from scene_contract.objects import spawn_mode
    from ..native_mujoco.model import ModelConfig
    from .mjcf_articulation import assemble_scene_xml

    objects = package.scene['objects']
    dynamic = tuple(name for name, obj in objects.items() if obj['role'] == 'task_object')
    cfg = ModelConfig((0.,) * 6, dynamic, {})
    base, *_ = assemble_scene_xml(package, cfg, legacy_state=False)
    world = base.find('worldbody')
    by_name = {body.get('name'): body for body in world.findall('body')}
    selectable = [name for name, obj in objects.items() if spawn_mode(obj) == 'recipe']
    for name in selectable:
        if name not in by_name:
            raise ValueError(f'{name}: independently selectable objects require a top-level body')
    for name in dynamic:
        body = by_name.get(name)
        if body is None or body.find('freejoint') is None:
            raise ValueError(f'{name}: task object requires an independent free body')

    root = package.root
    assets = base.find('asset')
    for node in assets:
        if file := node.get('file'):
            node.set('file', Path(file).relative_to(root).as_posix())
    entry = ET.Element('mujoco', model='so101_scene')
    ET.SubElement(entry, 'include', file='scene_base.xml')
    modules = {}
    if selectable:
        (root / 'objects').mkdir()
    for index, name in enumerate(selectable):
        body = by_name[name]
        world.remove(body)
        module = ET.Element('mujocoinclude')
        module_assets = ET.SubElement(module, 'asset')
        module_assets.extend(copy.deepcopy(_used_assets(assets, body)))
        ET.SubElement(module, 'worldbody').append(body)
        # Names are local to neither include nor asset file. Shared geometry
        # gets a private declaration per module with the same on-disk bytes.
        renames = {(a.tag, a.get('name')): f'object_{index}_{a.get("name")}' for a in module_assets}
        for node in module_assets:
            node.set('name', renames[(node.tag, node.get('name'))])
        for node in module.iter():
            for key in _ASSET_ATTRIBUTES:
                identity = (key, node.get(key))
                if identity in renames:
                    node.set(key, renames[identity])
        path = f'objects/{name}.xml'
        _write_xml(root / path, module)
        modules[name] = {'asset_path': path}
        ET.SubElement(entry, 'include', file=path)
    assets[:] = _used_assets(assets, world)
    _write_xml(root / 'scene_base.xml', base)
    _write_xml(root / 'scene.xml', entry)
    return {
        'asset_path': 'scene.xml',
        'base_body': world.find('body').get('name'),
        'eef_site': 'tool0',
        'finger_bodies': ['robot_gripper', 'robot_jaw'],
        'modules': {'base': {'asset_path': 'scene_base.xml'}, 'objects': modules},
    }


def verify_articulation(package, binding):
    import mujoco
    from collections.abc import Mapping
    from ..cameras import mujoco_intrinsics
    from scene_contract.objects import spawn_mode
    from scene_contract.so101 import JOINTS

    root = package.root
    modules = binding['modules']
    if not isinstance(modules, Mapping) or set(modules) != {'base', 'objects'}:
        raise ValueError('Modular MJCF requires a base and an object-module mapping')
    base = modules['base']['asset_path']
    objects = modules['objects']
    selectable = [name for name, obj in package.scene['objects'].items() if spawn_mode(obj) == 'recipe']
    entry = binding['asset_path']
    if (entry != package.scene['engines']['mujoco']['asset_path'] or entry != 'scene.xml'
            or base != 'scene_base.xml' or not isinstance(objects, Mapping) or list(objects) != selectable
            or any(row['asset_path'] != f'objects/{name}.xml' for name, row in objects.items())):
        raise ValueError('Modular MJCF paths must match the Scene object declarations')
    includes = [node.get('file') for node in ET.parse(root / entry).findall('include')]
    if includes != [base, *(objects[name]['asset_path'] for name in selectable)]:
        raise ValueError('Modular MJCF entry must include the declared base and object modules in order')
    for name in selectable:
        module = ET.parse(root / objects[name]['asset_path']).getroot()
        if [body.get('name') for body in module.findall('worldbody/body')] != [name]:
            raise ValueError(f'{name}: MJCF module must declare its own object body')
    for path in (entry, base):
        model = mujoco.MjModel.from_xml_path(str(root / path))
        if (len(JOINTS) != model.nu or set(package.scene['robot']['joint_order']) != set(JOINTS)
                or np.count_nonzero(model.jnt_type == mujoco.mjtJoint.mjJNT_HINGE) != len(JOINTS)):
            raise ValueError(f'{path}: six robot hinge joints and six actuators required')
        for name in JOINTS:
            joint = model.joint(name).id
            actuator = model.actuator('target_' + name).id
            if (model.jnt_type[joint] != mujoco.mjtJoint.mjJNT_HINGE
                    or model.actuator_trntype[actuator] != mujoco.mjtTrn.mjTRN_JOINT
                    or model.actuator_trnid[actuator, 0] != joint):
                raise ValueError(f'{path}: invalid robot joint or actuator binding for {name}')
        for name, row in package.scene['cameras'].items():
            index = model.camera(name).id
            if (not np.array_equal(model.cam_resolution[index], row['resolution'])
                    or not np.allclose(model.cam_intrinsic[index], mujoco_intrinsics(
                        row['K'], row['resolution']), rtol=1e-7, atol=1e-6)):
                raise ValueError(f'{path}: camera {name} differs from the published pixel grid')
        for name in selectable:
            body = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, name)
            if (body >= 0) != (path == entry):
                raise ValueError(f'{path}: invalid selectable body membership for {name}')
            if body >= 0 and package.scene['objects'][name]['role'] == 'task_object':
                if (model.body_jntnum[body] != 1
                        or model.jnt_type[model.body_jntadr[body]] != mujoco.mjtJoint.mjJNT_FREE):
                    raise ValueError(f'{path}: {name} does not have exactly one free joint')


_COLLISION_SCHEMAS = {
    'finger_convex_parts': 'so101.finger-convex-parts/1',
    'contact_pads': 'so101.usd-contact-pads/1',
}


def collision_payload(kind, declaration, resolve, *, schema_error, identity_error, source_error):
    """Verify a declared collision payload using the caller's ownership resolver."""
    data = json.loads(resolve(declaration['asset_path']).read_text())
    if data.get('schema') != _COLLISION_SCHEMAS[kind]:
        raise ValueError(schema_error)
    identities = ({row['mesh']: row['source_sha256'] for row in data['meshes']}
                  if kind == 'finger_convex_parts' else data['source_sha256'])
    if set(identities) != set(declaration['sources']):
        raise ValueError(identity_error)
    for name, expected in identities.items():
        source = declaration['sources'][name]
        if source['sha256'] != expected or sha(resolve(source['asset_path'])) != expected:
            raise ValueError(source_error.format(name=name))
    return data


def load_robot_collision(root,binding):
    """Read SO101 collision inputs strictly from the exported package declaration.

    Returns the original offline vertex/contact-pad payloads for the consuming
    engine builder. It never searches ROOT/assets or applies a robot command.
    """
    root=Path(root).resolve()
    def local(path):
        p=Path(path)
        if p.is_absolute() or (root/p).resolve().is_relative_to(root) is False:raise ValueError('Collision input escapes package')
        target=root/p
        if not target.is_file():raise ValueError('Missing collision input: '+str(path))
        return target
    if set(binding)!=set(_COLLISION_SCHEMAS):raise ValueError('Both Finger Collision and contact pad declarations are required')
    return {kind: collision_payload(
        kind, binding[kind], local, schema_error='Unknown collision input schema: ' + kind,
        identity_error='Collision source identity list mismatch', source_error='Collision source changed: {name}',
    ) for kind in _COLLISION_SCHEMAS}
