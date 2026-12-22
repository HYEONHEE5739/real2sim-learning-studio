"""New immutable Scene revisions, native reference closure and preserved identities.

USD uses installed Sdf/UsdUtils; XML uses declared include/mesh/texture filenames.
No lookup in the original workspace, engine startup, device or Dataset services.
"""
import copy
import fcntl
import json
import os
import re
from pathlib import Path
import shutil
import uuid
import xml.etree.ElementTree as ET
from .project import read,write,sha,local_path,validate


class ExportError(ValueError):
    def __init__(self,code,field,reason,*,effect='not_started'):
        self.code=code;self.effect=effect;self.issues=({'field':field,'reason':reason},)
        super().__init__(field+': '+reason)


def _source_path(parent,reference,resolutions):
    if reference in resolutions:return Path(resolutions[reference]).resolve()
    if ':' in reference and not Path(reference).is_absolute():raise ExportError('ASSET_UNRESOLVED',reference,'explicit local resolution required; no network or search fallback')
    return (parent/reference).resolve()


def _xml_references(tree):
    compiler=tree.find('compiler');directories={}
    if compiler is not None:
        assetdir=compiler.get('assetdir','')
        directories={'mesh':compiler.get('meshdir',assetdir),'texture':compiler.get('texturedir',assetdir)}
    for node in tree.iter():
        key='filename' if node.tag in ('mesh','texture') and 'filename' in node.attrib else 'file'
        if key in node.attrib:yield node,key,str(Path(directories.get(node.tag,''))/node.get(key))


def _expanded_xml(source,resolutions,*,package_root=None):
    """MJCF include is relative to the main model, including nested includes.

    https://mujoco.readthedocs.io/en/3.3.7/XMLreference.html#include
    Flatten only XML include syntax, preserving element order and numeric strings.
    """
    tree=ET.parse(source);root=tree.getroot();included=[];seen={source}
    if root.tag!='mujoco':return tree,included
    def expand(parent):
        for node in list(parent):
            if node.tag!='include':expand(node);continue
            ref=node.attrib['file']
            if package_root is not None and (Path(ref).is_absolute() or ':' in ref):
                raise ExportError('ASSET_UNRESOLVABLE',ref,'package-relative MJCF include required')
            path=_source_path(source.parent,ref,resolutions)
            if package_root is not None and not path.is_relative_to(package_root):
                raise ExportError('ASSET_UNRESOLVABLE',ref,'MJCF include escapes the package')
            if path in seen:raise ExportError('ASSET_INVALID',str(path),'duplicate/cyclic MJCF include')
            if not path.is_file():raise ExportError('ASSET_MISSING',str(path),'MJCF include missing')
            seen.add(path);included.append(path);child=ET.parse(path).getroot();expand(child)
            offset=list(parent).index(node);parent.remove(node)
            for i,item in enumerate(list(child)):parent.insert(offset+i,item)
    expand(root);return tree,included


def _declared_children(source,resolutions):
    suffix=source.suffix.lower()
    if suffix in ('.usd','.usda','.usdc'):
        from pxr import UsdUtils
        refs=UsdUtils.ExtractExternalReferences(str(source))
        return [_source_path(source.parent,r,resolutions) for group in refs for r in group]
    if suffix in ('.xml','.mjcf','.urdf'):
        tree,_=_expanded_xml(source,resolutions)
        return [_source_path(source.parent,ref,resolutions) for _,_,ref in _xml_references(tree.getroot())]
    children=[]
    if suffix=='.mdl':
        # Only the installed OmniPBR module subset is supported, not arbitrary MDL.
        for module in re.findall(r'^\s*import\s+([^;]+);',source.read_text(),re.MULTILINE):
            if module.startswith('::'):
                library=module.rsplit('::',1)[0]
                if library not in {'::df','::state','::math','::base','::tex','::anno','::debug','::nvidia::core_definitions'}:
                    raise ExportError('ASSET_UNSUPPORTED',str(source),'unbound absolute MDL module: '+module)
            elif re.fullmatch(r'[A-Za-z_]\w*::\*',module):
                children.append(_source_path(source.parent,module.split('::')[0]+'.mdl',resolutions))
            else:raise ExportError('ASSET_UNSUPPORTED',str(source),'explicit MDL module support required: '+module)
    if suffix in ('.obj','.mtl'):
        for row in source.read_text().splitlines():
            words=row.split()
            if words and words[0]=='mtllib':children.extend(_source_path(source.parent,r,resolutions) for r in words[1:])
            elif words and (words[0].startswith('map_') or words[0] in ('bump','disp')):
                if len(words)!=2:raise ExportError('ASSET_UNSUPPORTED',str(source),'explicit MTL texture options needed')
                children.append(_source_path(source.parent,words[1],resolutions))
    return children


def copy_native_asset(source,destination,*,resolutions=None,copied=None,report=None,_layout=None):
    """Copy explicit local native dependencies once; only derived paths are rewritten."""
    if Path(source).suffix.lower() in ('.glb','.gltf'):
        raise ExportError('LEGACY_UNSUPPORTED',str(source),'GLB/glTF is retired; explicitly supply OBJ/STL or native Robot assets')
    source=Path(source).resolve();destination=Path(destination).resolve();destination.mkdir(parents=True,exist_ok=True)
    copied={} if copied is None else copied;resolutions=resolutions or {};report=[] if report is None else report
    if source in copied:return copied[source]
    if not source.is_file():raise ExportError('ASSET_MISSING',str(source),'required native file missing')
    if _layout is None:
        seen=set();queue=[source]
        while queue:
            item=queue.pop()
            if item in seen:continue
            if not item.is_file():raise ExportError('ASSET_MISSING',str(item),'required native dependency missing')
            seen.add(item);queue.extend(_declared_children(item,resolutions))
        common=Path(os.path.commonpath([str(p.parent) for p in seen]))
        from scene_contract.naming import available_path,readable_name
        label=readable_name(source.stem)
        for existing in (destination/'assets').glob(label+'*'):
            if existing.is_dir()and all((existing/p.relative_to(common)).is_file()and sha(existing/p.relative_to(common))==sha(p)for p in seen):
                copied.update({p:existing/p.relative_to(common)for p in seen})
                return copied[source]
        base=available_path(destination/'assets',label)
        # Shared model meshes must retain the same relative layout for every URDF.
        # Reuse an already copied graph's prefix instead of rewriting calibrated
        # model bytes merely because its shared mesh was copied first.
        for item in sorted(seen):
            if item not in copied:continue
            prefix=copied[item]
            for _ in item.relative_to(common).parts:prefix=prefix.parent
            if prefix.is_relative_to(destination) and all(copied[p]==prefix/p.relative_to(common) for p in seen if p in copied):
                base=prefix;break
        _layout=(base,common)
    target=_layout[0]/source.relative_to(_layout[1]);target.parent.mkdir(parents=True,exist_ok=True);copied[source]=target
    suffix=source.suffix.lower();shutil.copyfile(source,target)
    if suffix in ('.usd','.usda','.usdc'):
        # https://openusd.org/release/api/dependencies_8h.html
        from pxr import Sdf,UsdUtils
        layer=Sdf.Layer.FindOrOpen(str(source))
        if layer is None:raise ExportError('ASSET_INVALID',str(source),'USD layer cannot be opened')
        derived=Sdf.Layer.CreateAnonymous();derived.TransferContent(layer);changes=[]
        def rewrite(reference):
            if not reference:return reference
            child=_source_path(source.parent,reference,resolutions)
            packaged=copy_native_asset(child,destination,resolutions=resolutions,copied=copied,report=report,_layout=_layout)
            relative=os.path.relpath(packaged,target.parent)
            if relative!=reference:changes.append(reference)
            return relative
        UsdUtils.ModifyAssetPaths(derived,rewrite)
        # Export with the original file extension; never Save the input layer.
        if changes and not derived.Export(str(target)):raise ExportError('ASSET_INVALID',str(source),'USD derived layer export failed')
    elif suffix in ('.xml','.mjcf','.urdf'):
        tree,included=_expanded_xml(source,resolutions);root=tree.getroot();changed=bool(included)
        for path in included:report.append({'source':str(path),'source_sha256':sha(path),'derived_into':target.relative_to(destination).as_posix(),'reason':'MJCF include expanded relative to main file'})
        for node,key,reference in list(_xml_references(root)):
            packaged=copy_native_asset(_source_path(source.parent,reference,resolutions),destination,resolutions=resolutions,copied=copied,report=report,_layout=_layout)
            relative=os.path.relpath(packaged,target.parent)
            changed=changed or node.get(key)!=relative
            node.set(key,relative)
        compiler=root.find('compiler')
        if compiler is not None:
            for key in ('meshdir','texturedir','assetdir'):
                if key in compiler.attrib:changed=True;compiler.attrib.pop(key)
        if changed:tree.write(target,encoding='unicode',xml_declaration=True)
    elif suffix=='.mdl':
        for child in _declared_children(source,resolutions):
            copy_native_asset(child,destination,resolutions=resolutions,copied=copied,report=report,_layout=_layout)
    elif suffix=='.obj':
        # Preserve geometry exactly; only external material library references change.
        rows=[]
        for row in source.read_text().splitlines(keepends=True):
            words=row.split()
            if words and words[0]=='mtllib':
                paths=[copy_native_asset(_source_path(source.parent,r,resolutions),destination,resolutions=resolutions,copied=copied,report=report,_layout=_layout) for r in words[1:]]
                row='mtllib '+' '.join(os.path.relpath(p,target.parent) for p in paths)+'\n'
            rows.append(row)
        if ''.join(rows)!=source.read_text():target.write_text(''.join(rows))
    elif suffix=='.mtl':
        rows=[]
        for row in source.read_text().splitlines(keepends=True):
            words=row.split()
            if words and (words[0].startswith('map_') or words[0] in ('bump','disp')):
                if len(words)!=2:raise ExportError('ASSET_UNSUPPORTED',str(source),'MTL texture options require an explicit importer')
                p=copy_native_asset(_source_path(source.parent,words[1],resolutions),destination,resolutions=resolutions,copied=copied,report=report,_layout=_layout)
                row=words[0]+' '+os.path.relpath(p,target.parent)+'\n'
            rows.append(row)
        target.write_text(''.join(rows))
    report.append({'source':str(source),'source_sha256':sha(source),'path':target.relative_to(destination).as_posix(),'sha256':sha(target),'derived_paths_only':sha(source)!=sha(target)})
    return target


def verify_native_closure(root,entry):
    """Read-only native closure; every resolved dependency must stay inside root."""
    root=Path(root).resolve();entry=Path(entry);entry=entry if entry.is_absolute() else root/entry
    seen=set();queue=[entry]
    while queue:
        path=queue.pop().resolve()
        if path in seen:continue
        if not path.is_relative_to(root) or not path.is_file():raise ExportError('ASSET_MISSING',str(path),'missing or external native dependency')
        seen.add(path);suffix=path.suffix.lower()
        if suffix in ('.usd','.usda','.usdc'):
            from pxr import Sdf,UsdUtils
            # Official recursive resolver catches references, payloads and asset values.
            for group in UsdUtils.ExtractExternalReferences(str(path)):
                for reference in group:
                    if Path(reference).is_absolute() or ':' in reference:raise ExportError('ASSET_UNRESOLVABLE',reference,'USD asset path must be package-relative')
            layers,assets,missing=UsdUtils.ComputeAllDependencies(Sdf.AssetPath(str(path)))
            if missing:raise ExportError('ASSET_UNRESOLVABLE',str(path),str(missing))
            queue.extend(Path(p.realPath) for p in layers);queue.extend(Path(p) for p in assets)
        elif suffix in ('.xml','.mjcf','.urdf'):
            tree,included = _expanded_xml(path, {}, package_root=root)
            seen.update(included)
            for _,_,ref in _xml_references(tree.getroot()):
                if Path(ref).is_absolute() or ':' in ref:raise ExportError('ASSET_UNRESOLVABLE',ref,'package-relative native dependency required')
                queue.append(path.parent/ref)
        elif suffix in ('.obj','.mtl'):
            for row in path.read_text().splitlines():
                words=row.split()
                if not words:continue
                references=words[1:] if words[0]=='mtllib' else words[-1:] if words[0].startswith('map_') or words[0] in ('bump','disp') else []
                for reference in references:
                    if Path(reference).is_absolute() or ':' in reference:raise ExportError('ASSET_UNRESOLVABLE',reference,'package-relative material dependency required')
                    queue.append(path.parent/reference)
        elif suffix=='.mdl':queue.extend(_declared_children(path,{}))
    return seen


from .exporters import mjcf,usd


def _frame_name(frames,prefix,name):
    result=prefix+name
    if result in frames:raise ExportError('SCENE_INVALID',result,'generated Frame ID collides; rename explicitly')
    return result


def _scene_spec(scene,scene_id,revision,mapping,model_path,required):
    import numpy as np
    from .calibration.geometry import parts
    frames={};world=np.asarray(scene['frames']['world']['transform']['value'])
    aliases={name:name for name in scene['frames']}
    if not np.array_equal(world,np.eye(4)):
        if 'builder_world' in scene['frames']:raise ExportError('SCENE_INVALID','world','builder_world alias collision')
        aliases['world']='builder_world';frames['world']={'parent':None,'state':'reference','T_parent_from_frame':np.eye(4).tolist()}
    for name,frame in scene['frames'].items():
        frames[aliases[name]]={'parent':aliases.get(frame['parent']),'state':'reference','T_parent_from_frame':frame['transform']['value']}
        if name=='world' and aliases[name]!='world':frames[aliases[name]]['parent']='world'
    def geom(obj,field):
        result=[]
        for part in parts(obj,field):
            node={'kind':'mesh' if part['type']=='mesh' else 'primitive','local_transform':part['pose'].tolist(),'scale':part.get('scale',[1.,1.,1.])}
            if part['type']=='mesh':node['asset_path']=scene['assets'][part['asset']]['path']
            else:node.update(primitive=part['type'],dimensions_m=part['dimensions'].tolist())
            result.append(node)
        return result[0] if len(result)==1 else {'kind':'compound','parts':result}
    objects={};supports={}
    for obj in scene['objects']:
        fid=_frame_name(frames,'object_',obj['id']);frames[fid]={'parent':aliases[obj['frame']],'state':'reference','T_parent_from_frame':obj['pose']['value']}
        task_geometry={'dimensions_m':obj['dimensions']['value'], **copy.deepcopy(obj.get('task_geometry', {}))}
        collision=obj['collision']
        if collision['type']=='container':
            task_geometry.setdefault('wall_m',collision['wall']['value'])
            if 'bottom_diameter_m' in collision:task_geometry.setdefault('bottom_diameter_m',collision['bottom_diameter_m'])
        from scene_contract.objects import spawn_mode
        objects[obj['id']]={'spawn':spawn_mode(obj),'name':obj['id'],'role':'task_object' if obj['role']=='manipulable_object' else obj['role'],'frame_id':fid,
            'visual':geom(obj,'visual'),'collision':geom(obj,'collision'),'physics':copy.deepcopy(obj['physics']),'task_geometry':task_geometry,
            'bindings':{'isaac':{'prim_path':mapping['isaac'][obj['id']]},'mujoco':{'body_name':obj['id']}},'builder_role':obj['role']}
        if obj.get('parent_object'):objects[obj['id']]['parent_object']=obj['parent_object']
        if obj['role']=='support_surface':supports[obj['id']]={'object_id':obj['id'],'placement_frame_id':aliases[obj['frame']]}
    cameras={}
    for camera in scene['cameras']:
        fid=_frame_name(frames,'camera_',camera['id']);frames[fid]={'parent':aliases[camera['frame']],'state':'reference','T_parent_from_frame':camera['pose']['value']}
        cameras[camera['id']]={'frame_id':fid,'K':camera['K']['value'],'distortion':camera['distortion']['value'],'resolution':camera['resolution'],
            'convention':'x_right_y_down_z_forward','validation':copy.deepcopy(camera.get('calibration_quality',{'state':'UNVALIDATED'}))}
    robot={}
    if scene.get('robot_model'):
        robot={'asset_path':model_path,'joint_order':scene['robot_model']['joint_names'],'required_files':required,
               'source_model_sha256':scene['robot_model']['model_sha256'],'reference_snapshot_only':True}
    return {'schema_version':1,'scene_id':scene_id,'revision':revision,'units':{'length':'m','angle':'rad','time':'s','mass':'kg'},'frames':frames,
            'objects':objects,'robot':robot,'cameras':cameras,'supports':supports,'engines':{},'calibration':'calibration.json','manifest':'manifest.json',
            'validation':{'execution':'NOT_TESTED','geometry':'UNVALIDATED','physics':'UNVALIDATED'}}


def _collision_binding(root,copied):
    """Bind known SO101 auxiliary files and exact source bytes; no repo fallback."""
    from .exporters.mjcf import load_robot_collision
    by_name={p.name:p for p in copied}
    expected=('finger_convex_parts.json','usd_contact_pads.json')
    if not all(name in by_name for name in expected):raise ExportError('ASSET_MISSING','robot.collision','explicit Finger Collision and contact pad inputs required for SO101')
    hashes={sha(target):target for target in copied.values()}
    binding={}
    for name in expected:
        data=read(by_name[name]);references={}
        if name=='finger_convex_parts.json':identities={row['mesh']:row['source_sha256'] for row in data['meshes']}
        else:identities=data['source_sha256']
        for key,expected_hash in identities.items():
            if expected_hash not in hashes:raise ExportError('ASSET_MISSING',name+':'+key,'exact collision source hash missing; provide original source Asset explicitly')
            references[key]={'asset_path':hashes[expected_hash].relative_to(root).as_posix(),'sha256':expected_hash}
        binding['finger_convex_parts' if name==expected[0] else 'contact_pads']={'asset_path':copied[by_name[name]].relative_to(root).as_posix(),'sources':references}
    load_robot_collision(root,binding)
    return binding


def write_wrist_camera_inertia(source, destination):
    """Derive inertials for the fixed camera assembly, preserving the URDF joint frames."""
    import numpy as np
    from .calibration.geometry import mesh_data, origin

    root=ET.parse(source)
    link=root.find("link[@name='wrist_camera_mount_link']")
    if link is None or link.find('inertial') is not None:
        return None
    joint=root.find("joint[@name='wrist_camera_mount_joint']")
    if (joint is None or joint.get('type')!='fixed'
            or joint.find('child').get('link')!=link.get('name')):
        raise ValueError('Camera mass requires the declared fixed wrist mount')
    points=[]
    for part in link.findall('collision'):
        mesh=part.find('geometry/mesh')
        if mesh is None:
            raise ValueError('Camera inertia requires Collision mesh bounds')
        vertices,_=mesh_data((Path(source).parent/mesh.get('filename')).resolve())
        vertices=vertices*np.fromstring(mesh.get('scale','1 1 1'),sep=' ')
        pose=origin(part.find('origin'))
        points.append(vertices@pose[:3,:3].T+pose[:3,3])
    if not points:
        raise ValueError('Camera assembly has no Collision geometry for inertia')
    vertices=np.concatenate(points)
    low,high=vertices.min(axis=0),vertices.max(axis=0)
    size=high-low
    if not np.isfinite(size).all() or np.any(size<=0):
        raise ValueError('Invalid Camera assembly Collision dimensions')
    mass=.060  # Estimated webcam, clip and pad together in kilograms.
    center=(low+high)/2
    diagonal=mass/12*(size@size-size**2)
    inertial=ET.SubElement(link,'inertial')
    ET.SubElement(inertial,'origin',xyz=' '.join(map(str,center)))
    ET.SubElement(inertial,'mass',value=str(mass))
    ET.SubElement(inertial,'inertia',ixx=str(diagonal[0]),iyy=str(diagonal[1]),izz=str(diagonal[2]),
                  ixy='0',ixz='0',iyz='0')
    root.write(destination,encoding='utf-8',xml_declaration=True)
    return dict(mass_kg=mass,center_m=center.tolist(),inertia_diagonal_kg_m2=diagonal.tolist(),
                method='estimated uniform cuboid from wrist camera collision bounds',physical_verified=False)


def verify_package(path):
    from scene_contract.package import load_scene
    root=Path(path).resolve();package=load_scene(root/'scene.json');registered={f.path for f in package.files}
    for engine in package.scene['engines'].values():
        for dependency in verify_native_closure(root,engine['asset_path']):
            if dependency.relative_to(root).as_posix() not in registered:raise ExportError('ASSET_UNREGISTERED',str(dependency),'native closure file missing from manifest')
    if package.scene['robot'].get('asset_path'):
        for dependency in verify_native_closure(root,package.scene['robot']['asset_path']):
            if dependency.relative_to(root).as_posix() not in registered:raise ExportError('ASSET_UNREGISTERED',str(dependency),'robot dependency missing from manifest')
    for binding in package.scene['robot'].get('bindings',{}).values():
        for dependency in verify_native_closure(root,binding['asset_path']):
            if dependency.relative_to(root).as_posix() not in registered:raise ExportError('ASSET_UNREGISTERED',str(dependency),'execution robot dependency missing from manifest')
    mujoco_binding = package.scene['robot'].get('bindings', {}).get('mujoco', {})
    if 'modules' in mujoco_binding:
        try:
            mjcf.verify_articulation(package, mujoco_binding)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ExportError('ASSET_INVALID', 'mujoco', str(error)) from error
    dynamics=package.scene['engines'].get('mujoco',{}).get('robot_dynamics')
    if dynamics:
        for dependency in verify_native_closure(root,dynamics['asset_path']):
            if dependency.relative_to(root).as_posix() not in registered:
                raise ExportError('ASSET_UNREGISTERED',str(dependency),'MuJoCo dynamics dependency missing from manifest')
    if padded := package.scene['robot'].get('fingertip_urdf'):
        from .fingertip_pads import verify_fingertip_model
        from scene_contract.so101 import mujoco_dynamics_urdf, package_asset
        for dependency in verify_native_closure(root, padded):
            if dependency.relative_to(root).as_posix() not in registered:
                raise ExportError('ASSET_UNREGISTERED', str(dependency), 'fingertip URDF dependency missing from manifest')
        verify_fingertip_model(root / package.scene['robot']['asset_path'], root / padded)
        if padded_dynamics := package.scene['robot'].get('fingertip_dynamics_urdf'):
            verify_fingertip_model(mujoco_dynamics_urdf(package), package_asset(package, padded_dynamics))
    if package.scene['robot'].get('collision'):
        from .exporters.mjcf import load_robot_collision
        load_robot_collision(root,package.scene['robot']['collision'])
    return package


def _source_revision_package(project, source_revision):
    if source_revision and source_revision.get('execution') != 'saved_scene':
        from dataclasses import asdict
        source_path = source_revision.get('path')
        if not source_path:
            raise ExportError('INPUT_CHANGED', 'source_revision', 'Registered Refit source Package is unavailable')
        source = verify_package(local_path(project.root, source_path))
        if asdict(source.identity) != source_revision['identity']:
            raise ExportError('INPUT_CHANGED', 'source_revision', 'Refit source Manifest changed')
        return source
    return None


def resolve_fingertip_urdf(project, scene, source_revision=None):
    """Keep a sealed Refit's model; use the shared Rig for new or legacy Scenes."""
    from .evidence import resolve_robot_rig_manifest
    from .fingertip_pads import shared_fingertip_model

    model = scene.get('robot_model', {})
    rig = scene.get('robot_rig')
    if not rig or model.get('format') != 'urdf':
        return None
    source = _source_revision_package(project, source_revision)
    path = None
    if source and (padded := source.scene['robot'].get('fingertip_urdf')):
        if source.scene['robot']['source_model_sha256'] != model['model_sha256']:
            raise ExportError('INPUT_CHANGED', 'robot_model', 'Refit fingertip model uses a different Robot')
        path = local_path(source.root, padded)
    else:
        selected = project.info.get('robot_rig') or {}
        rig_sha = rig.get('rig_sha256')
        if rig_sha and selected.get('sha256') == rig_sha:
            manifest = resolve_robot_rig_manifest(project, selected['path'], rig_sha)
            if read(manifest)['model']['sha256'] == model['model_sha256']:
                path = shared_fingertip_model(manifest)
    if (expected := rig.get('fingertip_urdf_sha256')) and (path is None or sha(path) != expected):
        raise ExportError('INPUT_CHANGED', 'robot_model', 'Fingertip URDF differs from the Candidate inputs')
    return path


def resolve_isaac_robot_asset(project, scene, source_revision=None):
    """Prefer a sealed source Revision binding, then the selected rig's companion."""
    if source := _source_revision_package(project, source_revision):
        inherited = source.scene['robot'].get('bindings', {}).get('isaac', {}).get('asset_path')
        if inherited:
            if source.scene['robot']['source_model_sha256'] != scene['robot_model']['model_sha256']:
                raise ExportError('INPUT_CHANGED', 'robot_model', 'Inherited Isaac articulation uses a different Robot')
            return local_path(source.root, inherited)
    selected = project.info.get('robot_rig') or {}
    rig_identity = scene.get('robot_rig', {}).get('rig_sha256')
    if not rig_identity or selected.get('sha256') != rig_identity:
        return None
    from .evidence import load_robot_rig, resolve_robot_rig_manifest
    manifest = resolve_robot_rig_manifest(project, selected['path'], rig_identity)
    companion = manifest.parent / 'isaac' / 'binding.json'
    if not companion.is_file():
        return None
    rig = load_robot_rig(manifest)
    record = read(companion)
    if (record.get('schema') != 'real2sim.isaac-rig-binding/1'
            or record.get('rig_sha256') != rig_identity
            or rig['model']['sha256'] != scene['robot_model']['model_sha256']):
        raise ExportError('INPUT_CHANGED', 'isaac_robot_asset', 'Isaac companion identity differs from selected Robot Rig')
    asset = local_path(companion.parent, record['asset_path'])
    closure = verify_native_closure(manifest.parent, asset)
    files = {file.relative_to(manifest.parent).as_posix(): sha(file) for file in closure}
    if files != record.get('files'):
        raise ExportError('INPUT_CHANGED', 'isaac_robot_asset', 'Isaac companion files differ from their manifest')
    return asset


def follower_records(calibration, spec, urdf, mapping):
    """Make both runtime declarations from the same checked Precision profile."""
    from scene_contract.so101 import JOINTS, mapper_from_metadata
    mapper = mapper_from_metadata(mapping)
    profile = mapper.profile
    source = profile.get('runtime_model_binding', {}).get('saved_urdf_sha256', profile['urdf_sha256'])
    if set(spec['robot']['joint_order'])!=set(JOINTS) or len(spec['robot']['joint_order'])!=len(JOINTS):
        raise ExportError('CALIBRATION_CONFLICT','robot','Encoder and URDF joint names differ')
    # The Native profile consumes encoder order. Authored Scene
    # FK can keep the URDF's traversal order and name-keyed q.
    spec['robot']['joint_order']=list(JOINTS)
    observed={'kind':'encoder_mapping','target':'robot','algorithm_id':'so101_precision_v1',
        'joint_order':list(JOINTS),'source_model_sha256':source,'execution_model_sha256':profile['urdf_sha256'],'parameters':mapping,
        'application':{'mode':'runtime','phase':'device_observation','input_space':'follower_homed_count','output_space':'model_rad','order_index':0},
        'validation':{'physical_verified':False},'evidence_ids':[]}
    calibration['records']['follower_mapping'] = observed
    from scene_contract.so101 import joint_specs
    from scene_contract.so101 import execution_command_bounds
    bounds = {name: joint['limits'] for name, joint in joint_specs(urdf).items()}
    try:
        execution_command_bounds(mapper, bounds)
    except ValueError:
        pass  # Partial observation calibration remains useful.
    else:
        command = copy.deepcopy(observed)
        command['application'].update(phase='device_command', input_space='model_rad',
            output_space='follower_homed_count', input_calibration_ids=['follower_mapping'])
        calibration['records']['follower_command'] = command


def _manifest(staging):
    entries = [{'path': file.relative_to(staging).as_posix(), 'size_bytes': file.stat().st_size,
                'sha256': sha(file)} for file in sorted(staging.rglob('*'))
               if file.is_file() and file != staging/'manifest.json']
    write(staging/'manifest.json', {'schema_version':1, 'files':entries})


def _verify_native_profiles(staging, spec, native_options, image_records):
    from scene_contract.package import load_scene
    # Parser loading is separate from PhysX/sensors/engine workflow validation.
    import mujoco
    m=mujoco.MjModel.from_xml_path(str(staging/spec['engines']['mujoco']['asset_path']))
    from pxr import Usd
    stage=Usd.Stage.Open(str(staging/spec['engines']['isaac']['asset_path']))
    if stage is None or not stage.GetDefaultPrim():raise ExportError('ASSET_INVALID','isaac','USD stage/default prim missing')
    spec['engines']['mujoco']['loader_validation']={'status':'PARSED','ngeom':m.ngeom}
    spec['engines']['isaac']['loader_validation']={'status':'PARSED','runtime':'NOT_TESTED'}
    write(staging/'scene.json',spec);_manifest(staging);package=load_scene(staging/'scene.json')
    from .registration import native_profiles
    profiles,readiness=native_profiles(package,native_options,image_records)
    write(staging/'execution_profiles.json',profiles)
    spec['validation']['native_readiness']=readiness
    if profiles:spec['robot']['reference_snapshot_only']=False
    write(staging/'scene.json',spec);_manifest(staging);package=verify_package(staging)
    return package


def _seal_revision(staging, destination):
    for p in staging.rglob('*'):
        if p.is_file():
            with p.open('rb') as stream:os.fsync(stream.fileno())
    # Lock only publication. The kernel releases the lock if a writer dies.
    directory = os.open(destination.parent, os.O_RDONLY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ExportError('OUTPUT_BUSY', str(destination.parent), '발행 중입니다. 잠시 후 다시 시도하세요.') from error
        if os.path.lexists(destination):
            raise ExportError('OUTPUT_EXISTS', str(destination), '이미 있는 이름입니다. 다른 Scene 경로를 선택하세요.')
        os.rename(staging, destination)
        try:
            os.fsync(directory)
        except OSError as error:
            raise ExportError('EXPORT_STATE_UNKNOWN',str(destination),'published package exists; directory durability was not confirmed; inspect this destination before retrying',effect='unknown') from error
    finally:
        os.close(directory)


def _selection(project, update):
    """Validate the proposed binding without changing the active Project."""
    from scene_contract.calibration_set import read_set

    if set(update) != {'device_configuration'}:
        raise ValueError('Only the selected device configuration may change during calibration')
    binding = update['device_configuration']
    config = (project.root/binding['path']).resolve()
    if (set(binding) != {'path', 'sha256', 'automatic_connect'} or binding['automatic_connect'] is not False
            or not config.is_relative_to(project.workspace/'devices') or sha(config) != binding['sha256']):
        raise ValueError('Device configuration missing or changed during calibration')
    selected = read_set(config)
    if not selected or 'follower' not in selected['roles']:
        raise ValueError('Select an immutable Follower calibration')
    return selected


def _verify_calibration_selection(project, update, package, *, scene_fit=None):
    from scene_contract.calibration_set import reference
    from scene_contract.effective_calibration import scene_correction
    from scene_contract.so101 import PrecisionMapper, capture_coordinate_profile, mapper_from_scene
    from .device_calibration import portable_mapping

    selected = _selection(project, update)
    mapping = portable_mapping(PrecisionMapper(selected['roles']['follower']['profile']).metadata())
    observed = mapper_from_scene(package, 'follower_mapping', role='follower', phase='device_observation')
    correction = scene_correction(package.files)
    effective_sha = correction[1] if correction else None
    if scene_fit is not None:
        from scene_contract.package import read_verified_file
        if selected.get('effective') or not correction or json.loads(read_verified_file(package, correction[0])) != scene_fit:
            raise ValueError('Scene correction differs from the fitted parameters')
    elif selected.get('effective_sha256') != effective_sha:
        raise ValueError('Scene correction differs from the selected calibration')
    if (package.scene['validation'].get('calibration_set') != reference(selected)
            or capture_coordinate_profile(observed.profile) != mapping['profile']):
        raise ValueError('Published Scene differs from the selected Follower or P2 revision')
    if 'follower_command' in package.calibration['records']:
        inverse = mapper_from_scene(package, 'follower_command', role='follower', phase='device_command')
        if inverse.profile != observed.profile:
            raise ValueError('Follower observation and command must use identical Precision coordinates')


def _write_effective(staging, record, selected):
    from scene_contract.effective_calibration import FILENAME, joint_profile

    joint_profile(record)
    if selected is None:
        write(staging/FILENAME, record)
    else:
        if selected['effective'] != record:
            raise ValueError('P2 differs from the approved calibration')
        os.link(Path(selected['path']).parent/FILENAME, staging/FILENAME)


def _portable_authored_scene(scene):
    """Use package-local model provenance and keep device locators out of new exports."""
    from .device_calibration import portable_mapping

    for asset in scene.get('assets', {}).values():
        if Path(str(asset.get('source',''))).is_absolute():
            asset.pop('source')
    model = scene['robot_model']
    model['mapping'] = portable_mapping(model['mapping'])
    if binding := model.get('capture_kinematics'):
        binding['mapping_sha256'] = model['mapping']['sha256']
    for obj in scene['objects']:
        if obj['role'] == 'reference_robot':
            for key in ('pose','dimensions'):
                evidence = obj[key].get('evidence')
                if isinstance(evidence, list):
                    obj[key]['evidence'] = [model['path'] if isinstance(item, str) and item.endswith('/'+model['path'])
                                            else item for item in evidence]
    if re.search(r'"/dev/|"port"\s*:', json.dumps(scene)):
        raise ValueError('Portable Scene cannot include local device paths')


def _stage_calibration(project, source, staging, revision, mapping, effective, calibration_ref, update):
    from dataclasses import asdict
    from scene_contract.calibration_set import reference
    from scene_contract.package import read_verified_file
    from scene_contract.so101 import mapper_from_scene
    from .device_calibration import capture_fk_evidence, revision_mapping

    parent = asdict(source.identity)
    if effective is not None and effective.get('source_scene') != parent:
        raise ValueError('P2 was approved for a different parent Scene')
    if (set(calibration_ref) != {'set_id','revision','sha256'}
            or not all(re.fullmatch(r'[A-Za-z0-9_-]+', calibration_ref[key]) for key in ('set_id','revision'))
            or not re.fullmatch('[a-f0-9]{64}', calibration_ref['sha256'])):
        raise ValueError('Invalid calibration revision reference')
    selected = _selection(project, update) if update is not None else None
    if selected and (reference(selected) != calibration_ref or selected['effective'] != effective):
        raise ValueError('Calibration revision differs from proposed Project binding')
    spec = json.loads(read_verified_file(source, 'scene.json'))
    authored = json.loads(read_verified_file(source, 'authored_scene.json'))
    validate(authored, source.root, complete=True)
    original_mapping = authored.get('robot_model', {}).get('mapping')
    runtime = revision_mapping(source, authored, mapping, effective)
    # A portable package seals model radians, but does not retain the original
    # pre-homing samples. Never reinterpret those angles as new measurements.
    for key in ('derived_observations', 'reconstruction_observations', 'view_registrations',
                'camera_predictions', 'reconstruction_configuration'):
        authored.pop(key, None)
    state = authored['reconstruction_state'] = {'calibration_set':calibration_ref}
    if effective is not None:
        state['device_joint_calibration'] = effective
    _portable_authored_scene(authored)
    old_profiles = json.loads(read_verified_file(source, 'execution_profiles.json'))
    initials = [settings['initial_joint_rad'] for modes in old_profiles.values() for settings in modes.values()]
    if not initials or any(q != initials[0] for q in initials):
        raise ValueError('A single sealed Sim initialization is required')
    old_records = source.calibration['records']
    if any(row['kind'] != 'encoder_mapping' or row['target'] != 'robot' for row in old_records.values()):
        raise ValueError('Additional Scene calibration needs explicit dependency review')
    spec.update(revision=revision, validation={'execution':'NOT_TESTED', 'geometry':'UNVALIDATED',
                'physics':'UNVALIDATED', 'calibration_set':calibration_ref, 'source_scene':parent})
    calibration = {'schema_version':1, 'records':{}, 'evidence':{}}
    follower_records(calibration, spec, source.root/authored['robot_model']['path'], runtime)
    # Link only manifest-owned native inputs. Personal recordings, Project
    # configuration, source provenance and fitting evidence stay with the parent.
    for item in source.files:
        path = Path(item.path)
        if (path.parts[0] not in ('assets','objects') and item.path != 'camera_projection.json'
                and not (path.parts[0] == 'evidence' and path.suffix == '.source')
                and path.suffix not in ('.usda', '.usdc', '.usd', '.xml', '.mjcf', '.urdf')):
            continue
        if path.suffix.lower() in {'.mp4', '.avi', '.mkv', '.mov', '.webm'}:
            continue
        target = staging/path
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(local_path(source.root, item.path), target)
    validate(authored, staging, complete=True)
    write(staging/'authored_scene.json', authored)
    write(staging/'calibration.json', calibration)
    if effective is not None:
        _write_effective(staging, effective, selected)
    previous = json.loads(read_verified_file(source, 'provenance.json'))
    images = previous.get('evidence', {}).get('images', [])
    write(staging/'provenance.json', {'source_scene':parent, 'calibration_set':calibration_ref,
          'initial_pose':'parent Sim initialization only',
          'capture_fk': capture_fk_evidence(images, original_mapping, authored, staging)})
    package = _verify_native_profiles(staging, spec, {'initial_joint_rad':initials[0]}, [])
    for engine, modes in old_profiles.items():
        for mode in modes:
            readiness = package.scene['validation']['native_readiness'][engine]
            if readiness[mode] != 'READY':
                raise ValueError(f'{engine} {mode} profile failed revalidation: {readiness["needs"]}')
    for name, row in calibration['records'].items():
        mapper = mapper_from_scene(package, name, role='follower', phase=row['application']['phase'])
        if mapper.metadata() != runtime:
            raise ValueError('Reloaded Scene encoder differs from submitted Precision mapping')
    if update is not None:
        _verify_calibration_selection(project, update, package)
    return package.identity


def _bound_calibration(project, working, spec):
    from scene_contract.calibration_set import reference

    state = working.get('reconstruction_state', {})
    if not (ref := state.get('calibration_set')):
        return None
    info = read(project.root/'project.yaml')
    if info.get('device_configuration') != project.info.get('device_configuration'):
        raise ValueError('Project device selection changed while exporting')
    selected = _selection(project, {'device_configuration': info['device_configuration']})
    if reference(selected) != ref or selected['effective'] != state.get('device_joint_calibration'):
        raise ValueError('Candidate calibration changed after preparation')
    _portable_authored_scene(working)
    spec['validation']['calibration_set'] = ref
    return selected


def publish_calibration_revision(project, source_package, *, destination, source_identity, mapping,
                                 effective, calibration_ref, project_update=None, expected_project_sha256=None):
    """Revalidate a sealed Scene and atomically register a new Follower revision."""
    from dataclasses import asdict
    from tempfile import TemporaryDirectory
    from .candidate import exclusive
    from .registration import register_export

    project.require_writable()
    source = verify_package(source_package)
    destination = Path(destination).absolute()
    if (destination.parent.resolve() != project.root/'exports' or destination.is_symlink()
            or destination.exists() or destination.is_relative_to(source.root)):
        raise ValueError('A new Project export directory is required')
    if source_identity != asdict(source.identity) or destination.name == source.identity.revision:
        raise ValueError('Parent Scene identity changed or revision already in use')
    with exclusive(project), TemporaryDirectory(dir=destination.parent, prefix='.building-') as folder:
        index = project.root/'project.yaml'
        original = sha(index)
        if expected_project_sha256 is not None and original != expected_project_sha256:
            raise ValueError('Project changed since calibration approval')
        staging = Path(folder)
        identity = _stage_calibration(project, source, staging, destination.name, mapping, effective,
                                      calibration_ref, project_update)
        if verify_package(source.root).identity != source.identity or sha(index) != original:
            raise ValueError('Project or parent Scene changed during calibration')
        _seal_revision(staging, destination)
        try:
            register_export(project, destination, project_update=project_update, just_published=True)
        except BaseException:
            os.rename(destination, staging)
            raise
        return identity


def export_revision(project,*,destination,candidate=None,calibration=None,required_files=(),engine_sources=None,
                    scene_id=None,revision=None,allow_unvalidated=False,isaac_robot_asset=None,mujoco_robot_asset=None,asset_resolutions=None,
                    native_options=None, structural_draft=False, scene_fit=None):
    """Publish a new revision only after file/closure checks; never replace originals.

    Inputs are project-owned edit data or explicit read-only source files. Calibration
    is S02 declaration data: no fitter, encoder, residual or hardware command runs.
    """
    from .project import Candidate
    if os.path.lexists(destination):
        raise ExportError('OUTPUT_EXISTS', str(destination), '이미 있는 이름입니다. 다른 Scene 경로를 선택하세요.')
    destination=Path(destination).resolve();scene_id=scene_id or project.info['id'];revision=revision or destination.name
    native_options=dict(native_options or{})
    if set(native_options)-{'mapping','initial_joint_rad'}:raise ValueError('Unknown native execution option')
    if engine_sources:raise ExportError('ENGINE_SOURCE_UNSUPPORTED','engine_sources','replacement native assets require separately verified bindings; use the Builder Native exporters')
    if (project.read_only and destination.is_relative_to(project.root)) or project.root.is_relative_to(destination) or destination==project.root:raise ExportError('OUTPUT_CONFLICT',str(destination),'must not contain/replace input project')
    source_revision = None
    if candidate is not None:
        selected=Candidate(project,candidate);scene=selected.scene;selected.check_scope(scene);report_path=selected.root/'metrics.json'
        source_revision = selected.info.get('source_revision')
        if source_revision and (mujoco_robot_asset is not None or asset_resolutions):
            raise ExportError('ASSET_INVALID','robot_model','Alignment export must use the frozen source geometry')
        if not allow_unvalidated:raise ExportError('VALIDATION_REQUIRED','candidate','unpromoted candidate requires explicit review export')
    else:scene=project.scene;report_path=project.root/'working/validation/report.json'
    fingertip_model = resolve_fingertip_urdf(project, scene, source_revision)
    if fingertip_model is not None:
        if mujoco_robot_asset is not None or isaac_robot_asset is not None:
            raise ExportError('ASSET_INVALID', 'robot_model', 'Both engines must use the selected shared fingertip URDF')
    elif isaac_robot_asset is None or source_revision:
        bound_asset = resolve_isaac_robot_asset(project, scene, source_revision)
        if isaac_robot_asset is not None and Path(isaac_robot_asset).resolve() != bound_asset:
            raise ExportError('ASSET_INVALID','robot_model','Alignment export must use the frozen source geometry')
        isaac_robot_asset = bound_asset
    validate(scene,project.root,complete=True);signature=project.signature(scene)
    if structural_draft:
        if candidate is None or not allow_unvalidated:
            raise ExportError('VALIDATION_REQUIRED', 'candidate', 'structural drafts require a Candidate review export')
        receipt = read(selected.root / 'workspace/draft.json')
        snapshot = local_path(project.root, receipt['scene'])
        if (not snapshot.is_relative_to(selected.root / 'workspace/validations')
                or sha(snapshot) != receipt['scene_sha256'] or receipt['signature'] != signature
                or read(snapshot) != scene):
            raise ExportError('INPUT_CHANGED', 'candidate', 'Scene differs from its saved draft')
        report = {'input_signature': signature, 'passed': False, 'images': [], 'physics_steps': 0,
                  'scope': 'Structural review export', 'independent_verification': False,
                  'needs': receipt['needs']}
    else:
        if not report_path.is_file():raise ExportError('VALIDATION_REQUIRED','report','fresh review/validation report required')
        report=read(report_path)
    if report.get('input_signature')!=signature:raise ExportError('INPUT_CHANGED','report','stale validation/evidence signature')
    if not report.get('passed') and not allow_unvalidated:raise ExportError('VALIDATION_REQUIRED','report','explicit unvalidated review export required')
    destination.parent.mkdir(parents=True,exist_ok=True);staging=destination.parent/('.building-'+uuid.uuid4().hex);staging.mkdir()
    try:
        copied={};derivations=[];working=copy.deepcopy(scene)
        # Reserve the complete URDF layout before individual mesh references.
        # Relative mesh paths are part of the calibrated model bytes.
        model_path=None
        if working.get('robot_model'):
            source=local_path(project.root,working['robot_model']['path'])
            if sha(source)!=working['robot_model']['model_sha256']:raise ExportError('INPUT_CHANGED','robot_model','source model bytes changed')
            target=copy_native_asset(source,staging,copied=copied,report=derivations);model_path=target.relative_to(staging).as_posix();working['robot_model']['path']=model_path
        for asset in working['assets'].values():
            source=local_path(project.root,asset['path']);target=copy_native_asset(source,staging,copied=copied,report=derivations)
            asset['path']=target.relative_to(staging).as_posix();asset['sha256']=sha(target)
        for mask in working.get('derived_observations', {}).get('masks', []):
            source = local_path(project.root, mask['path'])
            if sha(source) != mask['sha256']:
                raise ExportError('INPUT_CHANGED', mask['path'], 'approved mask changed')
            target = copy_native_asset(source, staging, copied=copied, report=derivations)
            mask['path'] = target.relative_to(staging).as_posix()
        for cloud in working.get('reconstruction_observations',{}).get('clouds',[]):
            for key,digest in(('path','sha256'),('mask','mask_sha256')):
                source=local_path(project.root,cloud[key])
                if sha(source)!=cloud[digest]:raise ExportError('INPUT_CHANGED',cloud[key],'reconstruction observation changed')
                target=copy_native_asset(source,staging,copied=copied,report=derivations)
                cloud[key]=target.relative_to(staging).as_posix()
        if working.get('reconstruction_configuration'):
            config=working['reconstruction_configuration'];source=local_path(project.root,config['path'])
            if sha(source)!=config['sha256']:raise ExportError('INPUT_CHANGED',config['path'],'reconstruction configuration changed')
            target=copy_native_asset(source,staging,copied=copied,report=derivations)
            config['path']=target.relative_to(staging).as_posix()
        explicit=tuple(required_files) or tuple(project.info.get('export_dependencies',()))
        required=[]
        for file in explicit:
            entry={'source':str(file),'usage':'runtime'} if isinstance(file,(str,Path)) else file
            if set(entry)!={'source','usage'} or entry['usage'] not in ('runtime','identity_evidence'):raise ExportError('ASSET_INVALID','required_files','explicit source/usage required')
            source=Path(entry['source']);source=source.resolve() if source.is_absolute() else local_path(project.root,str(source))
            if entry['usage']=='identity_evidence':
                if not source.is_file():raise ExportError('ASSET_MISSING',str(source),'historical model evidence missing')
                target=staging/'evidence'/(sha(source)+source.suffix+'.source');target.parent.mkdir(exist_ok=True);shutil.copyfile(source,target)
                derivations.append({'source':str(source),'source_sha256':sha(source),'path':target.relative_to(staging).as_posix(),'sha256':sha(target),'usage':'identity_evidence; not an executable model'})
                copied[source]=target
            else:target=copy_native_asset(source,staging,copied=copied,report=derivations)
            required.append(target.relative_to(staging).as_posix())
        engines={};mapping={}
        from .cameras import rectification_parameters
        execution=copy.deepcopy(working)
        rectification={}
        for camera in execution['cameras']:
            distortion=camera['distortion']['value']
            if any(distortion):
                grid=rectification_parameters(camera['K']['value'],distortion,camera['resolution'])
                camera['K']['value']=grid['newCameraMatrix']
                camera['distortion']['value']=[0.]*len(distortion)
            elif 'original_K' in camera:
                grid=dict(resolution=camera['resolution'],raw_K=camera['original_K']['value'],
                          raw_distortion=camera['original_distortion']['value'],newCameraMatrix=camera['K']['value'])
            else:
                continue
            rectification[camera['id']]=grid
        if rectification:
            write(staging/'camera_projection.json',{'schema':'real2sim.camera-projection/1',
                'native_projection':'rectified execution; Real/Sim previews can use the original lens grid',
                'source_camera_calibration_changed':False,
                'rectification':rectification,
                'cameras':{c['id']:{'K':c['K']['value'],'resolution':c['resolution'],'distortion':c['distortion']['value']}for c in working['cameras']}})
        for engine,module,suffix in [('mujoco',mjcf,'.xml'),('isaac',usd,'.usda')]:
            target=staging/('scene'+suffix);mapping[engine]=module.export(execution,staging,target)
            engines[engine]={'asset_path':target.relative_to(staging).as_posix(),'loader_validation':'NOT_TESTED','required_files':required}
        spec=_scene_spec(execution,scene_id,revision,mapping,model_path,required);spec['engines']=engines
        selected_calibration = _bound_calibration(project, working, spec)
        from scene_contract.container_geometry import UnsupportedContainer, infer_container_geometry

        for obj in working['objects']:
            if obj['role'] != 'receptacle':
                continue
            exported = spec['objects'][obj['id']]
            geometry = exported['task_geometry']
            if geometry.get('wall_m') is None:
                try:
                    inferred = infer_container_geometry(
                        exported['collision'], lambda path: local_path(staging, path).read_bytes(),
                        frames=spec['frames'], object_frame=exported['frame_id'])
                except UnsupportedContainer as error:
                    geometry['container_inference_issue'] = str(error)
                else:
                    geometry.pop('container_inference_issue', None)
                    geometry.update({key: value for key, value in inferred.items() if geometry.get(key) is None})
            obj['task_geometry'] = copy.deepcopy(geometry)
        isaac_target = None
        if isaac_robot_asset is not None and fingertip_model is None:
            source=Path(isaac_robot_asset)
            source=source.resolve() if source.is_absolute() else local_path(project.root,str(source))
            if source.suffix.lower() not in ('.usd','.usda','.usdc'):raise ExportError('ASSET_INVALID','isaac_robot_asset','native execution USD required')
            target=copy_native_asset(source,staging,copied=copied,report=derivations,resolutions=asset_resolutions)
            from pxr import Usd
            stage=Usd.Stage.Open(str(target))
            if stage is None or not stage.GetDefaultPrim():raise ExportError('ASSET_INVALID','isaac_robot_asset','execution USD default prim required')
            spec['robot'].setdefault('bindings',{})['isaac']={'asset_path':target.relative_to(staging).as_posix()}
            isaac_target = target
        if mujoco_robot_asset is not None:
            source=Path(mujoco_robot_asset);source=source.resolve()if source.is_absolute()else local_path(project.root,str(source))
            target=copy_native_asset(source,staging,copied=copied,report=derivations)
            spec['robot'].setdefault('bindings',{})['mujoco']={'asset_path':target.relative_to(staging).as_posix()}
        elif model_path and working.get('robot_rig',{}).get('mount_frame')=='wrist_camera_mount_link':
            source=staging/model_path
            derived=source.with_name(source.stem+'.mujoco-dynamics.urdf')
            if inertia:=write_wrist_camera_inertia(source,derived):
                engines['mujoco']['robot_dynamics']={'asset_path':derived.relative_to(staging).as_posix(),
                    'source_model_sha256':sha(source),'wrist_camera_inertia':inertia}
        if fingertip_model is not None:
            from .fingertip_pads import verify_fingertip_model
            from .exporters.isaac_robot import author_articulation

            padded = copy_native_asset(fingertip_model, staging, copied=copied, report=derivations)
            verify_fingertip_model(staging / model_path, padded)
            spec['robot']['fingertip_urdf'] = padded.relative_to(staging).as_posix()
            dynamics = padded.with_name(padded.stem + '.dynamics.urdf')
            if write_wrist_camera_inertia(padded, dynamics):
                spec['robot']['fingertip_dynamics_urdf'] = dynamics.relative_to(staging).as_posix()
            else:
                dynamics = padded
            isaac_target = author_articulation(dynamics, staging / 'robot_fingertips.usdc',
                                              nominal_sha=working['robot_model']['model_sha256'])
            spec['robot'].setdefault('bindings', {})['isaac'] = {
                'asset_path': isaac_target.relative_to(staging).as_posix()}
            from pxr import Usd
            stage = Usd.Stage.Open(str(isaac_target))
        if isaac_target is not None:
            from .exporters.isaac_robot import SOURCE_HASH, compose_robot, verify_articulation
            if stage.GetRootLayer().customLayerData.get(SOURCE_HASH):
                model = spec['robot'].get('fingertip_dynamics_urdf') or spec['robot'].get('fingertip_urdf')
                if model is None:
                    model = engines['mujoco'].get('robot_dynamics', {}).get('asset_path', model_path)
                verify_articulation(staging / model, isaac_target)
                compose_robot(staging / engines['isaac']['asset_path'], isaac_target, execution)
        if (fingertip_model is None and working.get('robot_model')
                and any(p.name in ('finger_convex_parts.json', 'usd_contact_pads.json') for p in copied)):
            spec['robot']['collision']=_collision_binding(staging,copied)
        calibration=copy.deepcopy(calibration) if calibration is not None else {'schema_version':1,'records':{},'evidence':{}}
        if not any(r['kind']=='encoder_mapping'for r in calibration['records'].values()):
            mapping=native_options.get('mapping',working.get('robot_model',{}).get('mapping'))
            if mapping:
                from scene_contract.so101 import mapper_from_metadata
                if selected_calibration:
                    from .device_calibration import portable_mapping
                    mapping = portable_mapping(mapping)
                mapper=mapper_from_metadata(mapping);profile=mapper.profile
                source=profile.get('runtime_model_binding',{}).get('saved_urdf_sha256',profile['urdf_sha256'])
                # A converted mapping's historical source must remain manifest-bound.
                hashes={sha(target)for target in copied.values()}
                if source in hashes and profile['urdf_sha256']==working.get('robot_model',{}).get('model_sha256'):
                    follower_records(calibration, spec, staging / model_path, mapping)
        # Paths in explicit calibration records refer to this package. Missing model
        # bytes/parameters or baked-runtime duplicate declarations are rejected by S02.
        for name,record in calibration['records'].items():
            if 'parameters_file' in record:
                source=Path(record['parameters_file']);source=source if source.is_absolute() else local_path(project.root,str(source))
                target=copy_native_asset(source,staging,copied=copied,report=derivations);record['parameters_file']=target.relative_to(staging).as_posix()
            app=record['application']
            if app['mode']=='baked':
                relocated=[]
                for path in app['asset_paths']:
                    source=Path(path)
                    source=(source if source.is_absolute() else local_path(project.root, path)).resolve()
                    if source not in copied:copy_native_asset(source,staging,copied=copied,report=derivations)
                    relocated.append(copied[source].relative_to(staging).as_posix())
                app['asset_paths']=relocated
        write(staging/'calibration.json',calibration)
        write(staging/'scene.json',spec)
        write(staging/'authored_scene.json',working)
        if joint_profile := working.get('reconstruction_state', {}).get('device_joint_calibration'):
            _write_effective(staging, joint_profile, selected_calibration)
        elif scene_fit is not None:
            from scene_contract.effective_calibration import _mapping_identity, joint_profile as read_profile
            from .calibration.markerless import recording_issue
            fit = read_profile(scene_fit)
            if issue := recording_issue(fit, scene_fit['scene_fit']):
                raise ValueError(issue)
            if (not selected_calibration or scene_fit.get('inverse_approved') is not False
                    or scene_fit['mapping_identity'] != _mapping_identity(scene['robot_model']['mapping'])
                    or any(fit.sag_rad_per_nm) or not all(k == 1. for k in fit.scale)):
                raise ValueError('Automatic Scene correction must be a verified forward-only fit')
            scene_fit = dict(scene_fit, camera_sha256=selected_calibration['input_sha256']['camera_config'])
            _write_effective(staging, scene_fit, None)
        from .evidence import scene_memo
        memo=scene_memo(project)
        if memo['sha256']!=signature['scene_memo_sha256']:raise ExportError('INPUT_CHANGED','scene_memo','Scene memo changed while exporting')
        provenance = {'candidate':candidate,'input_signature':signature,'validation':report,
                      'calibration_execution':'declarations_only; no parameter application'}
        if memo['text']:
            (staging/'scene_memo.txt').write_bytes(memo['text'].encode('utf-8'))
            provenance['scene_memo'] = dict(path='scene_memo.txt', sha256=memo['sha256'], saved=True)
        if selected_calibration:
            provenance.update(calibration_set=spec['validation']['calibration_set'], project_id=project.info['id'])
        else:
            provenance.update(project=copy.deepcopy(project.info), original_scene=scene,
                              evidence=project.scene_evidence(scene), native_assets=derivations)
        if fingertip_model is not None:
            provenance['fingertip_urdf_sha256'] = sha(fingertip_model)
        write(staging/'provenance.json', provenance)
        _manifest(staging);package=verify_package(staging)
        if spec['robot'] and mujoco_robot_asset is None:
            try:
                baked = mjcf.export_articulation(package)
            except ValueError as error:
                # Incomplete robot/physics inputs may still have a useful review
                # package. Report the bake blocker and keep its legacy Pose probe.
                spec['engines']['mujoco']['articulation_bake_error'] = str(error)
            else:
                spec['robot'].setdefault('bindings', {})['mujoco'] = baked
            write(staging/'scene.json',spec);_manifest(staging)
        package = _verify_native_profiles(staging, spec, native_options, project.scene_evidence(scene)['images'])
        if selected_calibration:
            _verify_calibration_selection(project, {'device_configuration':project.info['device_configuration']}, package,
                                          scene_fit=scene_fit)
        if scene_fit is not None and source_revision:
            parent = _source_revision_package(project, source_revision)
            # Both manifests are verified. Share immutable payloads only after
            # all writers and engine probes have finished with the new package.
            payloads = {f.path: f.sha256 for f in parent.files if f.path.startswith(('assets/', 'objects/'))}
            for item in package.files:
                if payloads.get(item.path) == item.sha256:
                    target = local_path(staging, item.path)
                    target.unlink()
                    os.link(local_path(parent.root, item.path), target)
            previous = read(parent.root/'execution_profiles.json')
            for engine, modes in previous.items():
                for mode in modes:
                    state = package.scene['validation']['native_readiness'][engine]
                    if state[mode] != 'READY':
                        raise ValueError(f'{engine} {mode} 정합 후 재검증 실패: {state["needs"]}')
        if project.signature(scene)!=signature:raise ExportError('INPUT_CHANGED','project','input changed while exporting')
        _seal_revision(staging, destination)
        if not project.read_only:
            from .registration import register_export
            try:
                register_export(project, destination, just_published=True)
            except BaseException:
                if scene_fit is not None and source_revision:
                    os.rename(destination, staging)
                raise
        return package.identity
    finally:
        if staging.exists():shutil.rmtree(staging)


def publish_recording_revision(project, source, corrected, correction, recording_sha256):
    """Re-export from the uncorrected package so optical changes reach both engines."""
    from contextlib import suppress
    from dataclasses import asdict
    from scene_contract.effective_calibration import scene_correction
    from scene_contract.package import read_verified_file
    from .candidate import Candidate, exclusive
    from .calibration.markerless import _camera_locked

    if (source.root.parent != project.root/'exports' or source.identity.scene_id != project.info['id']
            or scene_correction(source.files) or correction.get('inverse_approved') is not False):
        raise ValueError('정합은 현재 프로젝트의 무보정 초기 Scene에서만 시작합니다.')
    original = json.loads(read_verified_file(source, 'authored_scene.json'))
    desired = copy.deepcopy(original)
    sensors = {c['id']: c for c in corrected['cameras']}
    for camera in desired['cameras']:
        if camera['id'] in ('side', 'wrist') and not _camera_locked(camera):
            for field in ('pose', 'calibration_quality'):
                if field in sensors[camera['id']]:
                    camera[field] = sensors[camera['id']][field]
    if desired != corrected:
        raise ValueError('영상 정합은 훈련 카메라의 외부 자세만 변경할 수 있습니다.')
    # A new candidate inherits assets from the exact registered revision. The
    # source's estimated projections and fitting inputs are not new observations.
    for asset in [*original['assets'].values(), original['robot_model']]:
        path = local_path(source.root, asset['path'])
        asset['path'] = path.relative_to(project.root).as_posix()
    for key in ('derived_observations', 'reconstruction_observations', 'view_registrations',
                'camera_predictions', 'reconstruction_configuration'):
        original.pop(key, None)
    original['reconstruction_state']['input_image_ids'] = []
    target = dict(original, cameras=corrected['cameras'])
    parent = asdict(source.identity)
    from datetime import datetime
    identifier = datetime.now().strftime('refined_%Y%m%d_%H%M%S_%f')[:-3]
    directory = project.root/'exports'/identifier
    revision = dict(identity=parent, execution='published_package',
                    path=source.root.relative_to(project.root).as_posix(),
                    scene_sha256=sha(source.root/'authored_scene.json'))
    previous = json.loads(read_verified_file(source, 'execution_profiles.json'))
    from scene_contract.so101 import mapper_from_scene
    mapper = mapper_from_scene(source, 'follower_mapping', role='follower', phase='device_observation')
    options = dict(initial_joint_rad=previous['mujoco']['pose']['initial_joint_rad'], mapping=mapper.metadata())
    required = [dict(source=str(local_path(source.root, path)), usage='identity_evidence'
                     if path.startswith('evidence/') else 'runtime')
                for path in source.scene['robot']['required_files']]
    with exclusive(project):
        scratch = project.root/'scratch/agent'
        created = [p for p in (scratch, scratch.parent) if not p.exists()]
        candidate = Candidate.create(project, identifier, source_scene=original, source_revision=revision)
        # This private candidate only checks the edit scope. Keep the exported
        # Scene and its evidence, not a second editable copy for every recording.
        identity = candidate.root.stat()
        parents = [(p,p.stat()) for p in created]
        try:
            candidate.save(target)
            # This is a cross-validated visual fit, never an independent physics
            # certification. Publish for explicit selection, not as the current Scene.
            write(candidate.root/'metrics.json', dict(input_signature=project.signature(target),
                passed=False, scope='Real/Sim recording', source_scene=parent, recording_sha256=recording_sha256,
                independent_verification=False, physics_steps=0, images=[], scene_fit=correction['scene_fit']))
            export_revision(project, destination=directory, candidate=identifier,
                            native_options=options, required_files=required,
                            allow_unvalidated=True, scene_fit=correction)
        finally:
            if candidate.root.is_dir() and os.path.samestat(candidate.root.lstat(), identity):
                shutil.rmtree(candidate.root)
            for path, owner in parents:
                with suppress(OSError):
                    if os.path.samestat(path.lstat(), owner):
                        path.rmdir()
    return directory
