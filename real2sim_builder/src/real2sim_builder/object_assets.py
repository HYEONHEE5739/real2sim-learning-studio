"""Immutable, portable object USDA assets; placement belongs to Candidate.edit.

USD remains the visual authority. Triangulated OBJ/PNG derivatives let the
existing canonical geometry and MuJoCo exporter consume the same authored asset.
No model generation, collision decomposition or physical approval is inferred.
"""
import copy
import os
from pathlib import Path
import shutil
import tempfile
import uuid
import re
import time
from contextlib import ExitStack, contextmanager

import numpy as np

from .candidate import exclusive
from .files import checkpoint_roots, CATALOG_ERRORS, digest, read, write, sha
from .scene import identifier, local_path, transform, value


ARCHIVED_OBJECTS = '_archive_old_objects'
_VERSION_NAME = re.compile(r'v[0-9]{3,}')


def asset_manifests(project, *, catalog=False):
    """Metadata discovery shared with Qt; no USD/model import or file copying."""
    shared=project.workspace/'object_assets'
    if shared.is_symlink() and not catalog:raise ValueError('Workspace Library symlink is forbidden')
    result=[]
    for base in(shared,project.root/'input/object_assets'):
        if catalog and base.is_symlink():continue
        for path in sorted(base.glob('*/*/manifest.json')):
            if not _VERSION_NAME.fullmatch(path.parent.name):continue
            relative=os.path.relpath(path,project.root)
            result.append(path)
    return result


@contextmanager
def library_write(project):
    """Project lock plus one Workspace registration owner, across processes."""
    import fcntl
    with exclusive(project):
        base=project.workspace/'object_assets'
        if base.is_symlink():raise ValueError('Workspace Library symlink is forbidden')
        base.mkdir(exist_ok=True)
        lock=base/'.register.lock'
        if lock.is_symlink():raise ValueError('Workspace Library lock symlink is forbidden')
        with os.fdopen(os.open(lock,os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600),'a')as stream:
            try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise RuntimeError('Workspace Object Library is busy; retry after registration')from None
            try:yield base
            finally:fcntl.flock(stream,fcntl.LOCK_UN)


def inspect_usda(path):
    from pxr import Usd, UsdGeom, UsdPhysics
    from .export import verify_native_closure
    path=Path(path).resolve()
    if path.suffix.lower()!='.usda':raise ValueError('Object asset entry must be USDA')
    closure=verify_native_closure(path.parent,path)
    stage=Usd.Stage.Open(str(path))
    if not stage or not stage.GetDefaultPrim():raise ValueError('Object USDA requires a default Prim')
    if not stage.HasAuthoredMetadata('metersPerUnit') or UsdGeom.GetStageMetersPerUnit(stage)!=1:
        raise ValueError('Object USDA must declare metersPerUnit = 1')
    if UsdGeom.GetStageUpAxis(stage)!='Z':raise ValueError('Object USDA must declare Z up')
    root=stage.GetDefaultPrim()
    if any(p.HasAPI(UsdPhysics.RigidBodyAPI)or p.HasAPI(UsdPhysics.ArticulationRootAPI)for p in Usd.PrimRange(root)):
        raise ValueError('Object assets contain visual/collision only; assign rigid bodies at Scene instances, preserve Robot articulation separately')
    if not np.allclose(np.asarray(UsdGeom.Xformable(root).ComputeLocalToWorldTransform(Usd.TimeCode.Default())),np.eye(4)):
        raise ValueError('Object root must have identity transform; place instances through Candidate.edit')
    meshes=[UsdGeom.Mesh(p)for p in Usd.PrimRange(root)if p.IsA(UsdGeom.Mesh)]
    if not meshes:raise ValueError('Object USDA contains no Mesh')
    if any(a.ValueMightBeTimeVarying()for p in Usd.PrimRange(root)for a in p.GetAttributes()):
        raise ValueError('Static object assets cannot contain animated transforms')
    return stage,closure


def _face_triangles(points):
    """Return original corner indices, clipping planar concave USD polygons.

    Keep the existing convex fan; clip concave ears without changing UV corner
    addressing. Non-planar concave/self-intersecting n-gons fail explicitly.
    """
    count=len(points)
    if count==3:return [(0,1,2)]
    centered=np.asarray(points,float)-np.mean(points,axis=0)
    extent=float(np.max(np.ptp(centered,axis=0)))
    epsilon=np.finfo(float).eps*max(extent*extent,np.finfo(float).tiny)*count*32
    normal=np.sum(np.cross(centered,np.roll(centered,-1,axis=0)),axis=0)
    length=float(np.linalg.norm(normal))
    if length<=epsilon:
        if np.linalg.matrix_rank(centered)<2:return [(0,i,i+1)for i in range(1,count-1)]
        raise ValueError('Unsupported degenerate/self-intersecting USD polygon; triangulate in the authoring tool')
    xy=np.delete(centered,int(np.argmax(abs(normal))),axis=1)
    def cross(a,b,c):
        u=b-a;v=c-a
        return float(u[0]*v[1]-u[1]*v[0])
    signed=sum(cross(np.zeros(2),xy[i],xy[(i+1)%count])for i in range(count))
    sign=1 if signed>0 else -1
    for i in range(count):
        for j in range(i+2,count):
            if i==0 and j==count-1:continue
            a,b=xy[i],xy[(i+1)%count];c,d=xy[j],xy[(j+1)%count]
            if cross(a,b,c)*cross(a,b,d)<-epsilon**2 and cross(c,d,a)*cross(c,d,b)<-epsilon**2:
                raise ValueError('Unsupported self-intersecting USD polygon')
    if all(sign*cross(xy[i-1],xy[i],xy[(i+1)%count])>=-epsilon for i in range(count)):
        return [(0,i,i+1)for i in range(1,count-1)]
    if np.max(abs(centered@(normal/length)))>max(extent*1e-6,np.finfo(float).eps):
        raise ValueError('Unsupported non-planar concave USD n-gon; triangulate in the authoring tool')
    remaining=list(range(count));triangles=[]
    while len(remaining)>3:
        for index,b in enumerate(remaining):
            a,c=remaining[index-1],remaining[(index+1)%len(remaining)]
            if sign*cross(xy[a],xy[b],xy[c])<=epsilon:continue
            if any(all(sign*cross(xy[u],xy[v],xy[p])>=-epsilon for u,v in((a,b),(b,c),(c,a)))
                   for p in remaining if p not in(a,b,c)):continue
            triangles.append((a,b,c));remaining.pop(index);break
        else:raise ValueError('Unsupported degenerate USD polygon; triangulate in the authoring tool')
    triangles.append(tuple(remaining))
    return triangles


def _convert(stage,folder):
    """Bake mesh transforms/UV seams, separate material subsets and collision.

    Only PreviewSurface/image textures are accepted. Unsupported materials are
    explicit errors, never silently replaced with a default material.
    """
    from pxr import Usd, UsdGeom, UsdShade, UsdPhysics
    root=stage.GetDefaultPrim();visual=[];collision=[];all_points=[];textures={}
    def material_for(prim):
        mat=UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0]
        if not mat:return {'color':[.5]*3,'roughness':.6,'metallic':0.}
        shader=mat.ComputeSurfaceSource()[0]
        if not shader or shader.GetIdAttr().Get()!='UsdPreviewSurface':raise ValueError('Bake object materials to UsdPreviewSurface')
        result={}
        for key,default in [('diffuseColor',[.5]*3),('roughness',.6),('metallic',0.)]:
            inp=shader.GetInput(key);data=inp.Get()if inp else None
            result['color'if key=='diffuseColor'else key]=list(data)if key=='diffuseColor'and data is not None else data if data is not None else default
            if inp and inp.HasConnectedSource():
                source=inp.GetConnectedSource()[0];tex=UsdShade.Shader(source.GetPrim())
                if key!='diffuseColor'or tex.GetIdAttr().Get()!='UsdUVTexture':raise ValueError('Bake procedural/connected material channels before registration')
                asset=tex.GetInput('file').Get();path=Path(asset.resolvedPath)
                if not path.is_file():raise ValueError('Object material texture missing')
                from PIL import Image
                dest=folder/('texture_'+sha(path)[:16]+'.png')
                if not dest.exists():
                    with Image.open(path)as image:image.convert('RGB').save(dest)
                result['texture']=dest.name;textures[dest.name]=dest
                result['color']=[1.,1.,1.]
        return result
    for prim in Usd.PrimRange(root):
        if not prim.IsA(UsdGeom.Mesh):continue
        mesh=UsdGeom.Mesh(prim);points=np.asarray(mesh.GetPointsAttr().Get(),float)
        counts=np.asarray(mesh.GetFaceVertexCountsAttr().Get(),int);indices=np.asarray(mesh.GetFaceVertexIndicesAttr().Get(),int)
        if points.ndim!=2 or points.shape[1]!=3 or not np.isfinite(points).all()or counts.sum()!=len(indices)or np.any(counts<3):raise ValueError('Invalid USDA Mesh topology')
        if np.any(indices<0)or np.any(indices>=len(points)):raise ValueError('Mesh vertex index outside points')
        matrix=np.asarray(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default())).T
        points=points@matrix[:3,:3].T+matrix[:3,3]
        is_collision=prim.HasAPI(UsdPhysics.CollisionAPI)and UsdPhysics.CollisionAPI(prim).GetCollisionEnabledAttr().Get()is not False
        if not is_collision and UsdGeom.Imageable(prim).ComputeVisibility()=='invisible':continue
        if not is_collision:all_points.append(points)
        uv=UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st');coords=np.asarray(uv.ComputeFlattened())if uv and uv.HasValue()else None
        interpolation=uv.GetInterpolation()if coords is not None else None
        groups={};offset=0
        subsets=UsdGeom.Subset.GetGeomSubsets(mesh,UsdGeom.Tokens.face,'materialBind')
        subset_by_face={int(face):sub.GetPrim()for sub in subsets for face in sub.GetIndicesAttr().Get()}
        for face,count in enumerate(counts):
            material=subset_by_face.get(face,prim);key=str(material.GetPath());group=groups.setdefault(key,{'prim':material,'rows':[]})
            for triangle in _face_triangles(points[indices[offset:offset+count]]):
                corners=[offset+index for index in triangle]
                if mesh.GetOrientationAttr().Get()=='leftHanded':corners.reverse()
                for corner in corners:
                    vertex=indices[corner];texcoord=[0.,0.]
                    if coords is not None:
                        address=corner if interpolation=='faceVarying'else vertex if interpolation in('vertex','varying')else face if interpolation=='uniform'else 0
                        texcoord=coords[address]
                    group['rows'].append((points[vertex],texcoord))
            offset+=count
        for group in groups.values():
            rows=group['rows'];dest=folder/('collision'if is_collision else'visual');dest=dest.with_name(dest.name+'_'+str(len(collision)if is_collision else len(visual))+'.obj')
            lines=['v '+' '.join(map(str,p))for p,_ in rows]+['vt '+' '.join(map(str,t))for _,t in rows]
            lines+=['f '+' '.join(f'{j+1}/{j+1}'for j in range(i,i+3))for i in range(0,len(rows),3)]
            dest.write_text('\n'.join(lines)+'\n')
            part={'type':'mesh','file':dest.name,'pose':np.eye(4).tolist(),'dimensions':np.maximum(np.ptp(np.array([r[0]for r in rows]),axis=0),1e-9).tolist()}
            if not is_collision:
                part.update(material_for(group['prim']))
                if part.get('texture')and coords is None:raise ValueError('Textured Mesh requires authored UV coordinates')
            else:
                # Reuse the canonical collision validator, including concavity.
                from .scene import empty,validate
                test=empty('collision');test['assets']={'mesh':{'path':dest.name,'sha256':sha(dest)}}
                test['objects']=[{'id':'piece','role':'fixture','frame':'world','pose':value(np.eye(4).tolist(),'estimated'),
                    'dimensions':value(part['dimensions'],'estimated'),'color':value([.5]*3,'estimated'),'physics':{},
                    'visual':{'type':'unknown'},'collision':{'type':'mesh','asset':'mesh'}}]
                validate(test,folder)
            (collision if is_collision else visual).append(part)
    if not visual:raise ValueError('Object asset has no visible Mesh')
    return visual,collision,np.ptp(np.concatenate(all_points),axis=0).tolist()


def dimensions_match(declared,actual):
    """Check only known axes; a null dimension does not invent a measurement."""
    return all(wanted is None or np.isclose(wanted,got,rtol=.02,atol=1e-5)for wanted,got in zip(declared,actual))


def _version_names(asset):
    return {path.name for path in asset.glob('v*') if _VERSION_NAME.fullmatch(path.name)}


def _registration_records(project, asset, versions):
    """Read versions independently. Damaged entries cannot participate in reuse."""
    records = {}
    for version in sorted(versions):
        path = asset / version / 'manifest.json'
        relative = os.path.relpath(path, project.root)
        try:
            checked = local_path(project.root, relative)
            if checked != path:
                continue
            record = read(checked)
            if (record.get('schema'), record.get('asset_id'), record.get('version'), record.get('manifest')) != (
                'real2sim.object-asset/1', asset.name, version, relative
            ):
                continue
            identity = digest(record)
        except (*CATALOG_ERRORS, RuntimeError):
            continue
        records[version] = (record, identity)
    return records


def _find_reusable_asset(project, records, key, identity):
    for record in records:
        if record.get(key) != identity:
            continue
        try:
            return verify_object_asset(project, record)
        except (*CATALOG_ERRORS, RuntimeError):
            continue
    return None


def _shared_version_history(project, library, asset_id):
    """Keep issued versions outside the asset directory, under the library write lock."""
    path = library / '.versions' / (asset_id + '.json')
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError('Object Library version history symlink is forbidden')
    try:
        saved = read(path)
    except FileNotFoundError:
        saved = {}
    if not isinstance(saved, dict) or any(
        not _VERSION_NAME.fullmatch(name) or
        (identity is not None and (not isinstance(identity, str) or not re.fullmatch(r'[0-9a-f]{64}', identity)))
        for name, identity in saved.items()
    ):
        raise ValueError(f'Invalid Object Library version history for {asset_id}')

    asset = library / asset_id
    if asset.is_symlink():
        raise ValueError('Object asset storage symlink is forbidden')
    active = _version_names(asset)
    records = _registration_records(project, asset, active)
    archived = _version_names(library / ARCHIVED_OBJECTS / 'workspace' / asset_id)
    history = dict(saved)
    # Bootstrap older libraries on write. Even a missing or malformed manifest
    # occupies its version number while the version directory is visible.
    for name in (active | archived) - history.keys():
        history[name] = records[name][1] if name in records else None
    if history != saved:
        write(path, history)
    reusable = [record for name, (record, identity) in records.items() if history[name] == identity]
    return path, history, reusable


def register_object_asset(project,path,*,asset_id,dimensions=None,origin='authored object origin',blend=None,generation_id=None,project_only=False,require_collision=False):
    """Own a versioned USD closure and portable derivatives; never edit sources."""
    identifier(asset_id);stage,closure=inspect_usda(path);source=Path(path).resolve()
    if dimensions is not None:
        dims=dimensions['value']
        if not isinstance(dims,list)or len(dims)!=3 or any(d is not None and(type(d)not in(int,float)or not np.isfinite(d)or d<=0)for d in dims):raise ValueError('Positive object dimensions required')
        if dimensions.get('provenance')not in('measured','estimated','calibrated')or not dimensions.get('evidence'):raise ValueError('Object dimension provenance and evidence required')
    identity={p.relative_to(source.parent).as_posix():sha(p)for p in sorted(closure)}
    version_input={'files':identity,'dimensions':dimensions,'origin':origin,'blend':sha(blend)if blend else None,'converter_sha256':sha(__file__)}
    source_fingerprint=digest(version_input, compact=False, allow_nan=True)
    with library_write(project)as library:
        local = project.root / 'input/object_assets' / asset_id
        base=local if project_only else library/asset_id
        if base.is_symlink() or base.parent.is_symlink():raise ValueError('Object asset storage symlink is forbidden')
        history_path, history, shared = _shared_version_history(project, library, asset_id)
        existing = shared
        if project_only:
            existing = [record for record, _ in _registration_records(project, local, _version_names(local)).values()]
        if record := _find_reusable_asset(project, existing, 'source_fingerprint', source_fingerprint):
            if require_collision and not record['collision']:
                raise ValueError('Object requires explicit Collision geometry')
            return record
        base.mkdir(parents=True,exist_ok=True);pending=base/('.building-'+uuid.uuid4().hex);pending.mkdir()
        try:
            # Closure is already package-local; retaining its relative layout
            # keeps shader and mesh references byte-identical.
            for p in sorted(closure):
                target=pending/'usd'/p.relative_to(source.parent);target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,target)
            entry=pending/'usd'/source.name;owned,_=inspect_usda(entry)
            from pxr import UsdGeom,UsdPhysics
            for prim in owned.Traverse():
                if prim.IsA(UsdGeom.Mesh)and prim.HasAPI(UsdPhysics.CollisionAPI):
                    UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr('convexHull')
            owned.GetRootLayer().Save()
            visual,collision,size=_convert(owned,pending)
            if require_collision and not collision:raise ValueError('Object requires explicit Collision geometry')
            mismatch = dimensions is not None and not dimensions_match(dims, size)
            if mismatch and dimensions['provenance'] != 'estimated':
                raise ValueError('USDA bounds disagree with declared object dimensions; fix Blender scale')
            dimension_record=copy.deepcopy(dimensions)if dimensions else value(size,'estimated',['authored USDA mesh bounds'])
            if mismatch:
                dimension_record = value(size, 'estimated', ['authored USDA mesh bounds'])
                dimension_record['estimate_discrepancy'] = {'declared':copy.deepcopy(dimensions),
                    'warning':'Estimated dimensions differ from mesh bounds beyond the 2% relative tolerance'}
            elif dimensions and any(d is None for d in dims):
                dimension_record=value(size,'estimated',['authored USDA mesh bounds; only specified axes are constrained'])
                dimension_record['constraints']=copy.deepcopy(dimensions)
            if blend:shutil.copyfile(blend,pending/'source.blend')
            manifest={'schema':'real2sim.object-asset/1','asset_id':asset_id,'version':None,'entry':'usd/'+source.name,
                'default_prim':str(stage.GetDefaultPrim().GetPath()),'units':'m','up_axis':'Z','origin':origin,
                'dimensions':dimension_record,
                'visual':visual,'collision':collision,'collision_status':'AUTHORED_UNVALIDATED'if collision else'UNRESOLVED',
                'source_sha256':sha(source),'source_blend':'source.blend'if blend else None,'physical_verified':False,
                'files':{p.relative_to(pending).as_posix():sha(p)for p in pending.rglob('*')if p.is_file()}}
            content={k:manifest[k]for k in('files','dimensions','origin','default_prim','units','up_axis')}
            content_sha256=digest(content, compact=False, allow_nan=True)
            if record := _find_reusable_asset(project, existing, 'content_sha256', content_sha256):
                shutil.rmtree(pending)
                return record
            archived_local = library / ARCHIVED_OBJECTS / 'projects' / project.info['id'] / asset_id
            versions = history.keys() | _version_names(local) | _version_names(archived_local)
            number=max([int(version[1:]) for version in versions]+[0])+1
            version=f'v{number:03d}';dest=base/version
            local_path(project.root,os.path.relpath(dest/'manifest.json',project.root))
            manifest.update(version=version,content_sha256=content_sha256,source_fingerprint=source_fingerprint,created_ns=time.time_ns())
            manifest['semantic_sha256']=_semantic_digest(manifest)
            if generation_id:manifest['generation_request_id']=generation_id
            manifest['manifest']=os.path.relpath(dest/'manifest.json',project.root)
            write(pending/'manifest.json',manifest)
            if not project_only:
                history[version] = digest(manifest)
                write(history_path, history)
            pending.rename(dest)
        except BaseException:
            shutil.rmtree(pending,ignore_errors=True);raise
        verify_object_asset(project,manifest)
        return manifest


def _semantic_digest(record):
    # Storage path/version and creation time are deliberately not geometry.
    fields=('entry','default_prim','dimensions','origin','units','up_axis','visual','collision','collision_status','physical_verified','source_blend')
    content={'schema':'real2sim.object-asset-semantics/1','content_sha256':record['content_sha256'],
             **{key:record.get(key)for key in fields}}
    return digest(content, compact=False)


def verify_object_asset(project,record):
    path=local_path(project.root,record['manifest']);base=path.parent
    base_root=project.workspace/'object_assets'if Path(record['manifest']).parts[:3]==('..','..','object_assets')else project.root/'input/object_assets'
    if not re.fullmatch(r'v[0-9]{3,}',str(record.get('version',''))):raise ValueError('Sequential asset version required')
    if not re.fullmatch(r'[0-9a-f]{64}',str(record.get('content_sha256',''))):raise ValueError('Content digest required')
    expected=base_root/identifier(record['asset_id'])/record['version']/'manifest.json'
    if path!=expected or read(path)!=record:raise ValueError('Object asset ID/version/manifest identity mismatch')
    if record.get('schema')!='real2sim.object-asset/1':raise ValueError('Unsupported object asset manifest')
    for relative,expected_sha in record['files'].items():
        if Path(relative).is_absolute()or any(p in('..','.')for p in Path(relative).parts):raise ValueError('Object asset dependency escapes version')
        target=base
        for part in Path(relative).parts:
            target=target/part
            if target.is_symlink():raise ValueError('Object asset dependency symlink is forbidden')
        target=target.resolve()
        if not target.is_relative_to(base)or not target.is_file()or sha(target)!=expected_sha:raise ValueError('Object asset dependency changed: '+relative)
    content={k:record[k]for k in('files','dimensions','origin','default_prim','units','up_axis')}
    if digest(content, compact=False, allow_nan=True)!=record['content_sha256']:raise ValueError('Object asset content digest mismatch')
    if record['entry']not in record['files']:raise ValueError('Object asset entry must be a verified dependency')
    stage,_=inspect_usda(base/record['entry'])
    if record.get('semantic_sha256')is not None:
        if record['semantic_sha256']!=_semantic_digest(record):raise ValueError('Object asset semantic digest mismatch')
    else:
        # Legacy immutable manifests retain their content/version SHA. Derive
        # their consumed metadata from native USD in temporary storage only.
        with tempfile.TemporaryDirectory(prefix='real2sim-asset-verify-')as folder:
            visual,collision,_=_convert(stage,Path(folder))
        if record['visual']!=visual or record['collision']!=collision:
            raise ValueError('Legacy Object asset semantics disagree with native USDA')
        if record['default_prim']!=str(stage.GetDefaultPrim().GetPath()):raise ValueError('Object asset default Prim changed')
        expected='AUTHORED_UNVALIDATED'if collision else'UNRESOLVED'
        if record['collision_status']!=expected or record.get('physical_verified')is not False:
            raise ValueError('Object asset collision verification is not authored geometry')
    return record


def list_object_assets(project):
    """Metadata catalogue only; validate closure strictly when a version is used.

    One malformed entry is an item error, never a failure of unrelated Scenes.
    No USD imports or texture reads are needed to populate a menu.
    """
    result=[]
    for path in asset_manifests(project, catalog=True):
        relative=os.path.relpath(path,project.root)
        summary={'asset_id':path.parent.parent.name,'version':path.parent.name,'manifest':relative,
                 'collision_status':'UNRESOLVED','dimensions':None}
        try:
            checked=local_path(project.root,relative)
            record=read(checked)
            if not isinstance(record,dict)or record.get('schema')!='real2sim.object-asset/1':raise ValueError('Invalid asset manifest metadata')
            if any(record.get(k)!=summary[k]for k in('asset_id','version','manifest')):raise ValueError('Asset ID/version/path mismatch')
            if not all(k in record for k in('files','dimensions','collision_status','entry')):raise ValueError('Incomplete asset metadata')
            if not isinstance(record['files'],dict) or record['entry'] not in record['files']:
                raise ValueError('Asset entry is not in its file manifest')
            for name in record['files']:
                if not local_path(checked.parent,name).is_file():
                    raise ValueError(f'Missing asset dependency: {name}')
            result.append(record)
        except FileNotFoundError:
            continue
        except (*CATALOG_ERRORS,RuntimeError)as error:
            result.append({**summary,'error':str(error)})
    return result


def publish_object_asset(project,manifest,*,source_project=None):
    """Explicitly publish a verified legacy version; never retarget its Scenes."""
    owner=source_project or project
    original=verify_object_asset(owner,read(local_path(owner.root,manifest)))
    source=local_path(owner.root,manifest).parent
    with library_write(project)as library:
        dest=library/original['asset_id']/original['version']
        reference=os.path.relpath(dest/'manifest.json',project.root)
        local_path(project.root,reference)
        record={**original,'manifest':reference}
        asset_id, version = original['asset_id'], original['version']
        history_path, history, _ = _shared_version_history(project, library, asset_id)
        identity = digest(record)
        exists = dest.exists()
        if exists:
            current=verify_object_asset(project,read(dest/'manifest.json'))
            if current!=record:raise ValueError('Workspace Asset ID/version collision; existing version preserved')
        elif version in _version_names(library/ARCHIVED_OBJECTS/'workspace'/asset_id):
            raise ValueError('Workspace Asset version is reserved by its archived manifest')
        if version in history and history[version] != identity:
            raise ValueError('Workspace Asset version is reserved for its original manifest')
        if exists:
            return current
        dest.parent.mkdir(parents=True,exist_ok=True);pending=dest.with_name('.building-'+uuid.uuid4().hex);pending.mkdir()
        try:
            for relative,expected_sha in original['files'].items():
                target=pending/relative;target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(source/relative,target)
                if sha(target)!=expected_sha:raise ValueError('Legacy asset changed during publication')
            write(pending/'manifest.json',record)
            history[version] = identity
            write(history_path, history)
            pending.rename(dest)
        except BaseException:
            shutil.rmtree(pending,ignore_errors=True);raise
        return verify_object_asset(project,record)


def archive_object_asset(project, manifest, *, permanent=False):
    """Remove one shared Asset ID from the catalogue and reserve its issued versions."""
    import fcntl
    from .candidate import _legacy_owner_active
    from .capture_archive import _mentions

    with library_write(project) as library, ExitStack() as locks:
        source = local_path(project.root, manifest).parent.parent
        if (source.parent != library or not _VERSION_NAME.fullmatch(Path(manifest).parent.name)
                or Path(manifest).name != 'manifest.json' or not (project.root / manifest).is_file()):
            raise ValueError('활성 공용 자산을 선택하세요.')
        asset_id = identifier(source.name)
        archive = library / ARCHIVED_OBJECTS / 'workspace'
        destination = archive / asset_id
        if not permanent and any(path.is_symlink() for path in (archive.parent, archive, destination)):
            raise ValueError('Object Library archive symlink is forbidden')

        roots = {project.root, *(path.parent for path in (project.workspace / 'scenes').glob('*/project.yaml')
                                if not path.parent.is_symlink())}
        for root in sorted(roots - {project.root}):
            working = root / 'working'
            if not working.is_dir():
                continue
            fd = os.open(working, os.O_RDONLY)
            locks.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError(f'{root.name} 작업을 마친 뒤 자산을 정리하세요.') from error
            if _legacy_owner_active(working / 'run.lock'):
                raise RuntimeError(f'{root.name} 작업을 마친 뒤 자산을 정리하세요.')
        for root in sorted(roots):
            candidates = root / 'scratch/agent'
            references = [root / 'working/current_scene.yaml', root / 'input/reconstruction.yaml']
            for name in ('candidate_scene.yaml', 'alignment_source.yaml', 'reconstruction-config.yaml',
                         'workspace/validated_scene.json', 'workspace/validations/*/draft.json',
                         'workspace/validations/*/bound_draft.json', 'workspace/validations/*/alignment_checkpoint.json',
                         'workspace/validations/*/unresolved_alignment_draft.json'):
                references.extend(candidates.glob('*/' + name))
            for candidate in candidates.glob('*'):
                if candidate.is_symlink() or not candidate.is_dir():
                    continue
                for directory in checkpoint_roots(candidate):
                    references.extend(directory.glob('*/scene.yaml'))
            # Exported packages own their payload. Inspect actual Scene paths,
            # not provenance that names a former library origin.
            references.extend((root / 'exports').glob('*/authored_scene.json'))
            references.extend(candidates.glob('*/exports/*/authored_scene.json'))
            for path in references:
                if path.is_file() and _mentions(read(path), {source}, set(),
                                                path.parent if path.name == 'authored_scene.json' else root):
                    raise ValueError(f'기존 Scene/Candidate가 참조하는 자산입니다. ({root.name}/{path.relative_to(root)})')

        versions = sorted(_version_names(source), key=lambda name: int(name[1:]))
        _shared_version_history(project, library, asset_id)
        if permanent:
            shutil.rmtree(source)
            return {'status': 'DELETED', 'asset_id': asset_id, 'versions': versions}
        archive.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            source.rename(destination)
        else:
            entries = list(source.iterdir())
            if not destination.is_dir() or any(
                (destination / entry.name).exists() or (destination / entry.name).is_symlink()
                for entry in entries
            ):
                raise ValueError('보관함에 같은 이름의 자산 파일이 있습니다.')
            moved = []
            try:
                for entry in entries:
                    entry.rename(destination / entry.name)
                    moved.append(entry)
                source.rmdir()
            except OSError:
                for entry in reversed(moved):
                    (destination / entry.name).rename(entry)
                raise
        return {'status': 'ARCHIVED', 'asset_id': asset_id, 'versions': versions,
                'archive': destination.relative_to(project.workspace).as_posix()}


def instance_operation(project,manifest,name,*,pose=None,role='manipulable_object',user_selected=False):
    """One existing edit operation: add an instance plus its immutable assets."""
    record=verify_object_asset(project,read(local_path(project.root,manifest)));base=local_path(project.root,manifest).parent
    assets={};prefix='oa_'+__import__('hashlib').sha256((record['asset_id']+':'+record['version']).encode()).hexdigest()[:12]+'_'
    for index,(relative,digest)in enumerate(record['files'].items()):
        assets[prefix+str(index)]={'path':os.path.relpath(base/relative,project.root),'sha256':digest,'source':'object USDA asset','category':'visual'}
    manifest_key=prefix+'manifest'
    assets[manifest_key]={'path':manifest,'sha256':sha(local_path(project.root,manifest)),'source':'immutable Object Asset Manifest','category':'metadata'}
    keys={r['path']:k for k,r in assets.items()}
    def geometry(rows):
        result=[]
        for row in rows:
            part={k:copy.deepcopy(v)for k,v in row.items()if k!='file'}
            part['asset']=keys[os.path.relpath(base/row['file'],project.root)]
            if part.get('texture'):part['texture']=keys[os.path.relpath(base/part['texture'],project.root)]
            result.append(part)
        return {'type':'compound','parts':result}if result else{'type':'unknown'}
    entry_key=keys[os.path.relpath(base/record['entry'],project.root)]
    return {'op':'add_object','id':identifier(name),'role':role,'pose':transform(np.eye(4)if pose is None else pose).tolist(),
        'unknown_pose':pose is None,
        'dimensions':record['dimensions']['value'],'dimension_record':record['dimensions'],
        'visual':geometry(record['visual']),'collision':geometry(record['collision']),'assets':assets,
        'object_asset':{'asset_id':record['asset_id'],'version':record['version'],'entry_asset':entry_key,'default_prim':record['default_prim'],
            **({'user_selected':True} if user_selected else {}),
            'collision_status':record['collision_status'],'manifest_asset':manifest_key,'manifest_sha256':sha(local_path(project.root,manifest))}}
