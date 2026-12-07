"""Existing MuJoCo/Blender rendering; engines remain lazy and unavailable is explicit.

MuJoCo3.3.7 Renderer: https://mujoco.readthedocs.io/en/3.3.7/python.html#rendering
Blender worker is invoked only through an already installed executable.
"""
import sys
from contextlib import contextmanager,ExitStack

# Compatibility for callers invoking the historical Blender script directly.
if __name__ == '__main__' and '--blender-worker' in sys.argv:
    from pathlib import Path
    from runpy import run_path

    run_path(str(Path(__file__).with_name('blender_worker.py')), run_name='__main__')

import os
from pathlib import Path
import numpy as np
from .mujoco_renderer import (
    DEFAULT_MUJOCO_RENDERER, Renderer, configure, configure_if_compatible,
    mujoco_display_rgb, mujoco_environment, partial_render_scene, render_scene,
)

_BLENDER_WORKER = Path(__file__).with_name('blender_worker.py').resolve()


@contextmanager
def render_views(factory,root,scratch,image_records=(),mode=DEFAULT_MUJOCO_RENDERER):
    """One native context: reuse sensors, release each requested photo view.

    Both engines receive the same metadata-selected transient description.
    Switchable engines retain geometry/context while releasing photo products.
    Other engines close the preceding context before opening the next view.
    """
    from .cameras import camera_roles,select_render_cameras
    active=ExitStack();renderer=None;allocated=None
    @contextmanager
    def view(scene,camera_id):
        nonlocal renderer,allocated
        roles=camera_roles(scene,image_records)
        reference=roles.get(camera_id)=='reference'
        selected=select_render_cameras(scene,image_records=image_records,camera_ids=[camera_id]if reference else None)
        names=tuple(c['id']for c in selected['cameras'])
        if camera_id not in names:raise ValueError('Requested Camera is not a recorded render observation: '+camera_id)
        if renderer is not None and names!=allocated and not callable(getattr(renderer,'release_cameras',None)):
            active.close();renderer=None;allocated=None
        if renderer is None:
            renderer=active.enter_context(factory(selected,root,scratch,mode));allocated=names
        else:renderer.update_scene(selected)
        try:yield renderer
        finally:
            if reference:
                release=getattr(renderer,'release_cameras',None)
                if callable(release):release()
                else:active.close();renderer=None;allocated=None
    try:yield view
    finally:active.close()


@contextmanager
def for_observation(project,scene,image,default,folder):
    if not image.get('session_id')and image.get('id')not in scene.get('view_registrations',{}):
        yield default;return
    from .project import observation_scene
    from .rendering import BlenderRenderer
    posed=observation_scene(scene,image,project.root)
    factory=BlenderRenderer if getattr(default,'engine',None)=='blender' else Renderer
    with factory(posed,project.root,folder,getattr(default,'mode','software-egl')) as model:
        if factory is BlenderRenderer:
            model.blend=getattr(default,'blend',None)
            model.repose=bool(model.blend)
        yield model


@contextmanager
def observation_renderers(project, scene, default, folder, images):
    """Reuse one posed reader per compatible camera set during a validation."""
    from contextlib import nullcontext
    from .capture import ObservationKinematics, observation_scene

    if not isinstance(default, Renderer):
        yield lambda image, index: for_observation(project, scene, image, default, folder/str(index))
        return
    kinematics = ObservationKinematics()
    with render_views(Renderer, project.root, folder, images, default.mode) as view:
        def render_observation(image, index):
            if not image.get('session_id') and image.get('id') not in scene.get('view_registrations', {}):
                return nullcontext(default)
            posed = observation_scene(scene, image, project.root, kinematics=kinematics)
            return view(posed, image['camera'])
        yield render_observation


import copy
import json
import shutil
import subprocess
from .project import write, read, sha
from .project import validate, world_pose, frame_world, local_path, value
from .project import blender_intrinsics, render_pose, CONVENTIONS
from .project import preserve
from .calibration.geometry import parts, mesh_data, obj_data


class Unavailable(RuntimeError): pass


def worker_environment():
    """Blender ships its own Python/USD/MaterialX; isolate host binding paths."""
    environment = os.environ.copy()
    for key in ('PYTHONPATH', 'PYTHONHOME', 'LD_LIBRARY_PATH', 'LD_PRELOAD'):
        environment.pop(key, None)
    return environment


def capability(*, environment=None):
    requested=os.environ.get('REAL2SIM_BLENDER','blender')
    executable=shutil.which(requested)
    if not executable: return {'available':False,'reason':'Blender executable not found; set REAL2SIM_BLENDER to an existing executable','requested':requested}
    try:
        result=subprocess.run([executable,'--version'],capture_output=True,text=True,timeout=15,env=worker_environment()if environment is None else environment)
        if result.returncode: raise RuntimeError(result.stderr)
        return {'available':True,'executable':executable,'version':result.stdout.splitlines()[0]}
    except (OSError,subprocess.SubprocessError,RuntimeError) as exc:
        return {'available':False,'reason':str(exc),'requested':requested}


def object_worker_environment():
    """No inherited credentials, Python hooks, loader injection or user config."""
    return {'PATH':'/usr/bin:/bin','HOME':'/nonexistent','LANG':'C.UTF-8','LC_ALL':'C.UTF-8',
        'TMPDIR':'/tmp','XDG_CACHE_HOME':'/tmp/cache','XDG_CONFIG_HOME':'/tmp/config',
        'PYTHONNOUSERSITE':'1','OMP_NUM_THREADS':'2','OPENBLAS_NUM_THREADS':'2'}


def object_sandbox(executable,folder):
    """Empty root, installed Blender resources/system libraries, one owned job.

    Discover the trusted installation before running generated code. No host
    home, project, authentication directories, executable search tree or GPU
    devices are mounted. A missing runtime fails closed, without a root bind.
    """
    import re
    sandbox=shutil.which('bwrap')
    if not sandbox:raise Unavailable('Object authoring requires installed bwrap')
    executable=Path(executable).resolve();folder=Path(folder).resolve()
    environment=object_worker_environment()
    probe=subprocess.run([str(executable),'--background','-noaudio','--factory-startup','--python-expr',
        'import bpy,json;print("R2S_RESOURCE="+json.dumps((bpy.utils.resource_path("SYSTEM") or bpy.utils.resource_path("LOCAL"))))'],
        capture_output=True,text=True,timeout=30,env=environment,check=True)
    found=re.search(r'^R2S_RESOURCE=(.+)$',probe.stdout,re.MULTILINE)
    if not found:raise Unavailable('Cannot discover installed Blender resources for isolated authoring')
    resource=json.loads(found.group(1))
    if not resource or not Path(resource).is_absolute():raise Unavailable('Invalid Blender runtime resource path')
    resources=Path(resource).resolve()
    if not resources.is_dir()or not(resources/'scripts').is_dir()or resources in(Path('/'),Path.home())or Path(__file__).resolve().is_relative_to(resources):
        raise Unavailable('Blender system resource directory missing or unsafe')
    dependencies=subprocess.run(['ldd',str(executable)],capture_output=True,text=True,timeout=15,check=True,env=environment)
    libraries=re.findall(r'(?:=>\s*|^\s*)(/[^\s]+)',dependencies.stdout,re.MULTILINE)
    if not libraries or 'not found'in dependencies.stdout:raise Unavailable('Blender runtime dependencies unresolved')
    mounts={str(executable):executable,str(resources):resources,str(_BLENDER_WORKER):_BLENDER_WORKER}
    for library in libraries:
        path=Path(library)
        if not path.is_file():raise Unavailable('Blender dependency missing: '+str(path))
        if 'ld-linux'in path.name:mounts[str(path)]=path.resolve()
        else:
            if path.parent in(Path('/'),Path.home()):raise Unavailable('Unsafe Blender dependency directory')
            mounts[str(path.parent)]=path.parent.resolve()
    # Optional system font/cache configuration only, never the user's config.
    for path in('/usr/share/fonts','/etc/fonts','/etc/ld.so.cache','/etc/localtime'):
        if Path(path).exists():mounts[path]=Path(path).resolve()
    command=[sandbox,'--tmpfs','/','--dev','/dev','--proc','/proc','--tmpfs','/tmp',
        '--unshare-net','--unshare-pid','--die-with-parent','--new-session']
    for target,source in sorted(mounts.items(),key=lambda item:len(item[0])):
        command.extend(['--ro-bind',str(source),target])
    command.extend(['--bind',str(folder),str(folder)])
    for name in('inputs','author.py'):
        path=folder/name
        if path.exists():command.extend(['--ro-bind',str(path),str(path)])
    command.extend(['--chdir',str(folder)])
    return command,environment


def invoke(request, folder, *, checkpoint=None, timeout_s=600):
    available=capability(environment=object_worker_environment())if request.get('sandbox')else capability()
    if not available['available']: raise Unavailable(available['reason'])
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    write(folder/'request.json',request)
    command=[available['executable'],'--background','-noaudio','--factory-startup','--python-exit-code','1',
             '--python',str(_BLENDER_WORKER),'--','--blender-worker',str(folder/'request.json')]
    environment=worker_environment()
    if request.get('sandbox'):
        prefix,environment=object_sandbox(available['executable'],folder)
        command=[*prefix,*command]
    with (folder/'blender.log').open('w') as stream:
        import signal,time
        child=subprocess.Popen(command,stdout=stream,stderr=subprocess.STDOUT,env=environment,start_new_session=True)
        started=time.monotonic()
        try:
            while child.poll()is None:
                if checkpoint:checkpoint()
                if time.monotonic()-started>timeout_s:raise TimeoutError('Blender worker timeout')
                time.sleep(.1)
            if child.returncode:raise subprocess.CalledProcessError(child.returncode,command)
        finally:
            if child.poll()is None:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=3)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
    return read(folder/'result.json')


def description(scene, root):
    validate(scene,root);objects=[]
    for obj in scene['objects']:
        pieces=[]
        for part in parts(obj,'visual'):
            row={k:(v.tolist() if isinstance(v,np.ndarray) else v) for k,v in part.items()}
            if row.get('texture'):row['texture']=str(local_path(root,scene['assets'][row['texture']]['path']))
            if part['type']=='mesh':
                path=local_path(root,scene['assets'][part['asset']]['path'])
                vertices,faces=mesh_data(path)
                row.update(vertices=vertices.tolist(),faces=faces.tolist())
                if path.suffix.lower()=='.obj': row['uv']=obj_data(path)[2].tolist()
            pieces.append(row)
        texture=obj['visual'].get('texture')
        objects.append({'id':obj['id'],'role':obj['role'],'pose':world_pose(scene,obj).tolist(),'parts':pieces,
                        'color':obj['color']['value'] or [.5]*3,
                        'roughness':obj.get('material',{}).get('roughness',{}).get('value',.6),
                        'metallic':obj.get('material',{}).get('metallic',{}).get('value',0.),
                        'texture':str(local_path(root,scene['assets'][texture]['path'])) if texture else None})
    cameras=[]
    for c in scene['cameras']:
        if any(c['distortion']['value']): raise ValueError('Undistort evidence before Blender rendering')
        cameras.append({'id':c['id'],'pose':render_pose(scene,c).tolist(),'resolution':c['resolution'],
                        'intrinsics':blender_intrinsics(c)})
    return {'objects':objects,'cameras':cameras,'ambient':scene['lights']['ambient']['value'],'lights':scene['lights'].get('sources',[]),'conventions':CONVENTIONS}


class BlenderRenderer:
    engine = 'blender'
    def __init__(self,scene,root,scratch,mode=None):
        self.scene=scene;self.root=Path(root);self.folder=Path(scratch).resolve();self.done=False;self.blend=None;self.repose=False
    def prepare(self):
        if not self.done:
            request={'action':'render','scene':description(self.scene,self.root),'output':str(self.folder)}
            if self.blend:
                request.update(action='render-blend',blend=str(self.blend))
                if self.repose:request['repose']=True
            invoke(request,self.folder)
            self.done=True
    def rgb(self,camera):
        from PIL import Image
        self.prepare();return np.asarray(Image.open(self.folder/(camera+'.png')).convert('RGB'))
    def mask(self,camera,obj):
        self.prepare();return np.load(self.folder/(camera+'__'+obj+'.npy'),allow_pickle=False)
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self,*args): self.close()


def workspace(candidate, action='build', script=None):
    from .project import exclusive
    with exclusive(candidate.project):
        candidate.require_open(); folder=candidate.root/'blender';blend=candidate.root/'candidate.blend'
        request={'action':action,'output':str(folder),'blend':str(blend)}
        if action=='build':
            request['scene']=description(candidate.scene,candidate.project.root)
        else:
            record=read(folder/'canonical_signature.json')
            if record!=candidate.project.signature(candidate.scene): raise ValueError('Canonical changed since Blender build; rebuild workspace')
            if not blend.is_file(): raise ValueError('Build the Blender workspace first')
        if action=='author':
            if script is None or not Path(script).is_file(): raise ValueError('Author requires a bpy script path')
            request['script']=str(Path(script).resolve())
        result=invoke(request,folder)
        if action=='build':
            write(folder/'canonical_signature.json',candidate.project.signature(candidate.scene))
        if action in ('build','author'):
            write(folder/'authored.json',{'blend_sha256':sha(blend),'action':action})
        if action=='sync':
            synchronize(candidate,result)
            write(folder/'canonical_signature.json',candidate.project.signature(candidate.scene))
            write(folder/'sync.json',{'blend_sha256':sha(blend),'input_signature':candidate.project.signature(candidate.scene)})
        return result


def synchronize(candidate, result):
    """Explicit visual sync; preserve collision and protected measured/calibrated values."""
    scene=copy.deepcopy(candidate.scene);p=candidate.project
    original={o['id']:o for o in scene['objects']}
    if set(original)-{o['id'] for o in result['objects']}: raise ValueError('Remove canonical objects explicitly through edit, not implicit Blender deletion')
    def import_asset(path,kind):
        path=Path(path).resolve()
        if not path.is_relative_to(candidate.root): raise ValueError('Blender asset escapes candidate workspace')
        digest=sha(path);key='asset_'+digest[:16]
        scene['assets'][key]={'path':path.relative_to(p.root).as_posix(),'sha256':digest,'source':'blender_reconstruction','category':kind}
        return key
    def update(node,key,data):
        old=node.get(key)
        if old is not None and old.get('value') is not None and np.allclose(old['value'],data,atol=1e-6,rtol=1e-6): return
        node[key]=value(data,'estimated',['explicit Blender visual reconstruction synchronization'])
    for row in result['objects']:
        obj=next((o for o in scene['objects'] if o['id']==row['id']),None)
        if obj is None:
            obj={'id':row['id'],'role':row['role'],'frame':'world','pose':value(None),'dimensions':value(None),
                 'color':value(None),'visual':{'type':'unknown'},'collision':{'type':'unknown'},
                 'physics':{'mass_kg':value(None),'friction':value(None)}}
            scene['objects'].append(obj)
        old=copy.deepcopy(obj)
        update(obj,'pose',(np.linalg.inv(frame_world(scene,obj['frame']))@np.asarray(row['pose'])).tolist())
        update(obj,'dimensions',row['dimensions']);update(obj,'color',row['color'])
        obj['role']=row['role'];obj['visual']={'type':'mesh','asset':import_asset(row['mesh'],'visual'),
                                           'scale':[1,1,1],'source':'blender_reconstruction','provenance':'estimated'}
        if row.get('texture'):obj['visual']['texture']=import_asset(row['texture'],'textures')
        material=obj.setdefault('material',{})
        for key in ('roughness','metallic'):update(material,key,row[key])
        preserve(old,obj,obj['id'])
    for row in result['cameras']:
        c=next((c for c in scene['cameras'] if c['id']==row['id']),None)
        if c is None:
            c={'id':row['id'],'frame':'world','pose':value(None),'K':value(None),'distortion':value([0.]*5,'estimated'),'resolution':row['resolution']}
            scene['cameras'].append(c)
        old=copy.deepcopy(c)
        update(c,'pose',(np.linalg.inv(frame_world(scene,c['frame']))@np.asarray(row['pose'])).tolist())
        update(c,'K',row['K']);c['resolution']=row['resolution'];preserve(old,c,c['id'])
    if 'ambient' in result:
        old=copy.deepcopy(scene['lights']);update(scene['lights'],'ambient',result['ambient'])
        scene['lights']['sources']=[]
        for row in result.get('lights',[]):
            node=next((copy.deepcopy(x) for x in old.get('sources',[]) if x['id']==row['id']),{'id':row['id'],'type':row['type']})
            before=copy.deepcopy(node)
            for key in ('pose','energy','color','size'):update(node,key,row[key])
            preserve(before,node,'light.'+row['id']);scene['lights']['sources'].append(node)
        preserve(old,scene['lights'],'lights')
    candidate.save(scene)


def author_object_assets(candidate,script,object_ids,measurements=None):
    """Run the existing Blender worker for selected new assets only.

    The bpy script is authored by Codex, not generated from dimensions. Existing
    Scene objects and prior Blender workspaces remain byte-identical.
    """
    from .object_assets import register_object_asset
    from .candidate import exclusive
    from .export import verify_native_closure
    from .scene import identifier
    from pxr import Usd,UsdGeom,UsdPhysics
    from scene_contract.naming import numbered_path
    names=[identifier(n)for n in object_ids]
    if not names or len(set(names))!=len(names):raise ValueError('Unique object IDs required')
    script=Path(script).resolve()
    if not script.is_file():raise FileNotFoundError(script)
    with exclusive(candidate.project):
        candidate.require_open();folder=numbered_path(candidate.root/'blender/objects','build')
        folder.mkdir(parents=True);owned=folder/'author.py';shutil.copyfile(script,owned)
        if(script.parent/'inputs').is_dir():
            if (script.parent/'inputs').is_symlink()or any(p.is_symlink()for p in(script.parent/'inputs').rglob('*')):
                raise ValueError('Object authoring inputs may not contain symlinks')
            shutil.copytree(script.parent/'inputs',folder/'inputs')
        result=invoke({'action':'object-author','script':str(owned),'object_ids':names,'output':str(folder),'sandbox':True},folder,checkpoint=candidate.project.checkpoint)
        if sorted(row['id'] for row in result['objects'])!=sorted(names):
            raise ValueError('Blender outputs must match the requested objects')
        blend=folder/'source.blend'
        if Path(result['blend'])!=blend or blend.is_symlink() or not blend.is_file():
            raise ValueError('Blender source must be owned by this build')
        records=[]
        for row in result['objects']:
            path=folder/row['id']/(row['id']+'.usda')
            if Path(row['usda'])!=path or path.resolve()!=path or not path.is_file():
                raise ValueError('Blender USD output must be inside its object build')
            verify_native_closure(path.parent,path)
            for name,preview in row.get('previews',{}).items():
                file=Path(preview)
                if (name not in ('front','side','top','isometric') or file!=path.parent/(name+'.png')
                        or file.resolve()!=file or not file.is_file()):
                    raise ValueError('Blender preview must be an owned view PNG')
            stage=Usd.Stage.Open(str(path))
            if not stage:raise ValueError('Blender did not produce readable USDA')
            UsdGeom.SetStageMetersPerUnit(stage,1);UsdGeom.SetStageUpAxis(stage,'Z')
            for prim in stage.Traverse():
                parent=prim;collision=False
                while parent and not parent.IsPseudoRoot():
                    collision=collision or bool(parent.GetAttribute('userProperties:r2s_collision').Get());parent=parent.GetParent()
                if collision and prim.IsA(UsdGeom.Mesh):
                    UsdPhysics.CollisionAPI.Apply(prim).CreateCollisionEnabledAttr(True)
                    UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr('convexHull')
                    UsdGeom.Imageable(prim).CreateVisibilityAttr('invisible')
            stage.GetRootLayer().Save()
            records.append(register_object_asset(candidate.project,path,asset_id=row['id'],
                dimensions=(measurements or{}).get(row['id']),blend=result['blend']))
            write(folder/'registered.json',records)
        return {'status':'REGISTERED_UNVALIDATED','assets':records,'build':str(folder),
            'authored_usda':{r['id']:r['usda']for r in result['objects']},
            'previews':{r['id']:r.get('previews',{})for r in result['objects']},'physical_verified':False}


@contextmanager
def blender_environment(project):
    """Use the workspace's Blender installation for this Builder invocation."""
    from .files import workspace_runtime
    executable = workspace_runtime(project.root, 'blender').get('executable')
    if not executable:
        yield
        return
    path = Path(executable).expanduser()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise Unavailable('Configured Blender executable is unavailable')
    previous = os.environ.get('REAL2SIM_BLENDER')
    os.environ['REAL2SIM_BLENDER'] = str(path.resolve())
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop('REAL2SIM_BLENDER', None)
        else:
            os.environ['REAL2SIM_BLENDER'] = previous
