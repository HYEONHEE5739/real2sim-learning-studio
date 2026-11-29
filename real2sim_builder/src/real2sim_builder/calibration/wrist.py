"""Shared optical initialization from frozen Rig and prior Scene evidence."""
import copy
import numpy as np
from ..scene import transform
from ..files import sha


def _alignment_prior(scene, prior):
    """Transfer a declared scene revision through named object centers, keeping scale and gravity fixed."""
    from pathlib import Path
    from ..files import read
    from ..scene import world_pose, frame_world
    from .registration import align_points

    package=Path(prior['package'])
    digest=sha(package/'manifest.json')
    if digest != prior['manifest_sha256']:
        raise ValueError('Alignment seed package identity changed')
    entry=next((e for e in read(package/'manifest.json')['files'] if e['path']=='authored_scene.json'),None)
    if not entry or sha(package/'authored_scene.json')!=entry['sha256']:
        raise ValueError('Alignment seed scene differs from manifest')
    old=read(package/'authored_scene.json')
    sources={o['id']:o for o in old['objects']}
    targets={o['id']:o for o in scene['objects']}
    matches=prior['object_correspondences']
    if len(matches)<3 or len(set(matches.values()))!=len(matches):
        raise ValueError('Three unique object correspondences required for a scene seed')
    x=np.array([world_pose(old,sources[n])[:3,3] for n in matches])
    y=np.array([world_pose(scene,targets[n])[:3,3] for n in matches.values()])
    dz=np.median(y[:,2]-x[:,2])
    x[:,2]=y[:,2]=0
    fit=align_points(x,y,estimate_scale=False)
    if fit['status']!='ESTIMATED':raise ValueError('Non-collinear object centers required for seed')
    T=np.array(fit['T_target_source'])
    if T[2,2]<0.999999:raise ValueError('Matched object layout reverses the support normal')
    T[2,3]=dz
    identity='Estimated prior '+digest+' via '+str(matches)+'; seed planar RMSE '+str(fit['rmse'])+' m; shared installation unverified'
    base=scene['frames'].get('robot_base')
    if base and base['parent']=='world' and base['transform']['provenance'] in ('estimated','unknown'):
        from ..scene import value
        base['transform']=value((T@frame_world(old,'robot_base')).tolist(),'estimated',[identity])
    return {c['id']:c for c in old['cameras']},T,identity


def initialize_alignment_sensors(scene, images, *, prior=None, optical_seeds=None):
    """Supply renderable shared optical hypotheses without changing mesh, q or mount."""
    from ..scene import value
    prior_cameras,prior_world,prior_evidence=_alignment_prior(scene,prior) if prior else ({},None,None)
    cameras={c['id']:c for c in scene['cameras']}
    external=next((c for c in scene['cameras'] if c.get('camera_type')=='external' and
                   c['frame']=='world' and c['pose']['value'] is not None),None)
    for name in sorted({im['camera'] for im in images}):
        camera=cameras[name]
        kind=camera.get('camera_type',name)
        w,h=camera['resolution']
        if any(im['resolution'] != [w,h] or im['camera_type']!=kind for im in images if im['camera']==name):
            raise ValueError('Shared sensor identity or image grid changed')
        old=prior_cameras.get(name)
        if old and (old['resolution']!=[w,h] or old.get('camera_type',name)!=kind):
            raise ValueError('Prior sensor identity or image grid differs')
        seed = (optical_seeds or {}).get(name, {})
        if camera['K']['value'] is None and 'K' in seed:
            k = np.asarray(seed['K'], float)
            if k.shape != (3, 3) or not np.isfinite(k).all() or min(k[0, 0], k[1, 1]) <= 0:
                raise ValueError('Expected finite 3x3 optical seed with positive focal lengths')
            camera['K'] = value(k.tolist(), 'estimated', ['Caller optical hypothesis'])
        if camera['K']['value'] is None:
            if old and old['K']['value'] is not None:
                camera['K']=value(copy.deepcopy(old['K']['value']),'estimated',[prior_evidence])
            else:
                focal=float(max(w,h))
                camera['K']=value([[focal,0,w/2],[0,focal,h/2],[0,0,1]],'estimated',
                                  ['Pinhole initialization fx=fy=max(width,height); sensor focal length unmeasured'])
        if camera['distortion']['value'] is None:
            camera['distortion']=value([0.]*5,'estimated',['Zero-distortion optical seed'])
        if camera['pose']['value'] is not None:
            continue
        if 'pose' in seed:
            camera['pose'] = value(transform(seed['pose']).tolist(), 'estimated', ['Caller optical hypothesis'])
        elif kind=='wrist' and camera['frame']=='robot_link_'+(scene.get('robot_rig') or {}).get('optical_frame',''):
            camera['pose']=value(np.eye(4).tolist(),'estimated',['Nominal URDF optical frame; physical hand-eye unverified'])
        elif kind=='side' and camera['frame']=='world':
            if old and old['frame']=='world' and old['pose']['value'] is not None:
                camera['pose']=value((prior_world@transform(old['pose']['value'])).tolist(),'estimated',[prior_evidence])
            elif external:
                camera['pose']=value(copy.deepcopy(external['pose']['value']),'estimated',
                    ['Initial support-frame viewpoint from '+external['id']+'; fixed Side installation unverified'])
