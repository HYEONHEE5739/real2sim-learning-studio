# Reused from the original Builder metrics/parity; source SHA recorded in evidence.
"""Diagnostics do not confuse global image similarity with geometric correctness."""
from pathlib import Path
import shutil
from math import ceil, isfinite
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps
import cv2


def camera_quality(images,criteria=None):
    """Check explicit per-view criteria; never infer calibration from average RGB."""
    criteria=criteria or {};groups={};missing=[];failures=[]
    for role in ('wrist','side','external'):
        rows=[r for r in images if r.get('camera_type')==role]
        groups[role]={'count':len(rows),'images':[r['image_id']for r in rows]}
        groups[role]['metrics']={key:{'mean':float(np.mean([r[key]for r in rows if key in r])),
                                      'min':float(min(r[key]for r in rows if key in r)),
                                      'max':float(max(r[key]for r in rows if key in r))}
            for key in ('mae','rmse','edge_iou')if any(key in r for r in rows)}
        if role=='external':continue
        if not rows:missing.append(role+': observations missing')
        rule=criteria.get(role,{})
        if not rule.get('evidence')or not rule.get('metrics'):
            missing.append(role+': explicit tolerances and evidence required');continue
        for row in rows:
            for metric,bounds in rule['metrics'].items():
                if not bounds or set(bounds)-{'min','max'}:raise ValueError('Quality bounds require min/max')
                if any(isinstance(v,bool)or not isinstance(v,(int,float))or not np.isfinite(v)for v in bounds.values()):
                    raise ValueError('Finite numeric quality bounds required')
                actual=row.get(metric)
                if not isinstance(actual,(int,float))or not np.isfinite(actual):
                    missing.append(row['image_id']+': metric unavailable '+metric);continue
                if ('min'in bounds and actual<bounds['min'])or('max'in bounds and actual>bounds['max']):
                    failures.append({'image_id':row['image_id'],'camera_type':role,'metric':metric,'value':actual,'bounds':bounds})
    poses=[]
    for row in images:
        if row.get('camera_type')!='wrist':continue
        q=row.get('q_measured')
        if not isinstance(q,list)or not q or not all(isinstance(v,(int,float))and not isinstance(v,bool)and np.isfinite(v)for v in q):
            missing.append(row['image_id']+': measured q missing');continue
        if tuple(q)not in poses:poses.append(tuple(q))
    if len(poses)<2:missing.append('Multiple distinct measured Wrist poses required; pose diversity is not calibration observability')
    return {'status':'NOT_MET'if failures else'NOT_VERIFIED'if missing else'CRITERIA_MET_UNVERIFIED',
            'cameras':groups,'distinct_wrist_q':len(poses),'needs':missing,'violations':failures,
            'criteria':criteria,'physical_verified':False,'scope':'Declared image criteria only; geometry, contact and calibration need separate verification'}


def compare(real,sim,folder,*,save_inputs=True,png_compress_level=6,save_images=True):
    if type(png_compress_level)is not int or not 0<=png_compress_level<=9:raise ValueError('PNG compression level must be an integer in 0..9')
    real=np.asarray(real,dtype=np.uint8);sim=np.asarray(sim,dtype=np.uint8)
    if real.shape!=sim.shape or real.ndim!=3 or real.shape[2]!=3:raise ValueError('Real/sim RGB resolution mismatch')
    folder=Path(folder)
    if save_images:folder.mkdir(parents=True,exist_ok=True)
    error=np.abs(real.astype(float)-sim.astype(float))/255.
    edge_a=cv2.Canny(real,70,160)>0;edge_b=cv2.Canny(sim,70,160)>0
    union=np.count_nonzero(edge_a|edge_b)
    metrics={'mae':float(error.mean()),'rmse':float(np.sqrt(np.mean(error**2))),
        'edge_iou':float(np.count_nonzero(edge_a&edge_b)/union) if union else 1.}
    if not save_images:return metrics
    for name,array in {'real':real,'sim':sim,'side_by_side':np.concatenate([real,sim],axis=1),
        'overlay':np.rint((real.astype(float)+sim)/2).astype(np.uint8),'difference':np.uint8(np.clip(error*255,0,255))}.items():
        if save_inputs or name not in ('real','sim'):Image.fromarray(array).save(folder/(name+'.png'),compress_level=png_compress_level)
    shutil.copyfile(folder/'difference.png', folder/'diff.png')
    return metrics


def mask_metrics(observed,rendered):
    a=np.asarray(observed,bool);b=np.asarray(rendered,bool)
    if a.shape!=b.shape or not a.any():raise ValueError('Invalid silhouette masks')
    union=np.count_nonzero(a|b);ca=np.argwhere(a).mean(0);cb=np.argwhere(b).mean(0) if b.any() else None
    return {'iou':float(np.count_nonzero(a&b)/union),'center_error_px':float(np.linalg.norm(ca-cb)) if cb is not None else None}


def silhouette_overlay(real, silhouettes, path):
    """Show projections on the real RGB, with no inferred Real mask."""
    from PIL import Image
    overlay = real.copy()
    report = {}
    for name, mask in silhouettes.items():
        y, x = np.nonzero(mask)
        report[name] = {'visible_sim_pixels': len(x), 'real_mask': 'NOT_RECORDED',
                        'sim_box_xyxy': [int(x.min()), int(y.min()), int(x.max()) + 1, int(y.max()) + 1]
                        if len(x) else None}
        if not len(x):
            continue
        contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        color = (255, 208, 0) if name == 'robot_gripper' else (40, 240, 255)
        cv2.drawContours(overlay, contours, -1, color, 1)
        position = (int(x.min()), max(12, int(y.min()) - 3))
        cv2.putText(overlay, name, position, cv2.FONT_HERSHEY_SIMPLEX, .35, (0, 0, 0), 2)
        cv2.putText(overlay, name, position, cv2.FONT_HERSHEY_SIMPLEX, .35, color, 1)
    Image.fromarray(overlay).save(path)
    return report


COMPARISON_IMAGES = ('side_by_side', 'overlay', 'diff', 'outline')
_LEGACY_COMPARISONS = {'diff': 'difference', 'outline': 'silhouette_overlay'}


def view_pixel_label(row):
    if 'fit' in row:
        fit = row['fit']
        return f"CAD mean {fit['mean_px']:.2f} px | max {fit['max_px']:.2f} px"
    errors = [obj.get(key) for obj in [*row.get('objects', ()), *row.get('frame_landmarks', ())]
              for key in ('landmark_rmse_px', 'center_error_px')]
    errors = [value for value in errors if type(value) in (int, float) and isfinite(value)]
    return f'Max group {max(errors):.2f} px' if errors else 'Geometry px unavailable'


def _png(folder, name):
    path = folder / (name + '.png')
    return path if path.is_file() and not path.is_symlink() else None


def _recover_view_images(source, output, files):
    """Read old RGB pairs and derive only the missing presentation images."""
    real, sim = (_png(source, name) for name in ('real', 'sim'))
    if real and sim:
        with Image.open(real) as a, Image.open(sim) as b:
            pair = a.convert('RGB'), b.convert('RGB')
    elif side_by_side := files.get('side_by_side'):
        with Image.open(side_by_side) as combined:
            width, height = combined.size
            if width % 2 or width < 2:
                return
            pair = (combined.crop((0, 0, width//2, height)).convert('RGB'),
                    combined.crop((width//2, 0, width, height)).convert('RGB'))
    else:
        return
    if pair[0].size != pair[1].size:
        return
    output.mkdir(parents=True, exist_ok=True)
    real_rgb, sim_rgb = map(np.asarray, pair)
    arrays = {
        'side_by_side': lambda: np.concatenate([real_rgb, sim_rgb], axis=1),
        'overlay': lambda: np.rint((real_rgb.astype(float) + sim_rgb) / 2).astype(np.uint8),
        'diff': lambda: np.abs(real_rgb.astype(np.int16) - sim_rgb).astype(np.uint8),
    }
    for name, array in arrays.items():
        if name not in files:
            path = output / (name + '.png')
            Image.fromarray(array()).save(path)
            files[name] = path
    if 'outline' not in files:
        # Historical RGB without ID masks can only show Sim image edges.
        edges = cv2.Canny(cv2.cvtColor(sim_rgb, cv2.COLOR_RGB2GRAY), 70, 160) > 0
        preview = real_rgb.copy()
        preview[edges] = (255, 188, 51)
        path = output / 'sim_edges.png'
        Image.fromarray(preview).save(path)
        files['outline'] = path


def _contact_sheet(tiles, output, *, height=252, columns=3):
    width, header = 336, 38
    columns = min(columns, len(tiles))
    sheet = Image.new('RGB', (columns * width, ceil(len(tiles)/columns) * (height+header)), '#15191e')
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype('DejaVuSans.ttf', 12)
    except OSError:
        font = ImageFont.load_default()
    for index, (row, image) in enumerate(tiles):
        x, y = index % columns * width, index // columns * (height + header)
        with Image.open(image) as source:
            tile = ImageOps.contain(source.convert('RGB'), (width - 6, height - 6))
        sheet.paste(tile, (x+(width-tile.width)//2, y+header+(height-tile.height)//2))
        image_id = row['image_id']
        if len(image_id) > 46:
            image_id = image_id[:25] + '...' + image_id[-16:]
        draw.text((x+6, y+3), image_id, font=font, fill='white')
        caption = view_pixel_label(row)
        if image.name == 'sim_edges.png':
            caption += ' | RGB edges'
        draw.text((x+6, y+20), caption, font=font, fill='#b4dffc')
    sheet.save(output)


def comparison_sheets(rows, previews, output, *, recover=False, reuse_sheets=None):
    """Build presentation sheets from verified or previously saved comparison PNGs."""
    from .scene import identifier

    views = []
    for row in rows:
        source = previews / identifier(row['image_id'])
        if source.is_symlink() or not source.is_dir():
            continue
        files = {}
        for name in COMPARISON_IMAGES:
            path = _png(source, name)
            if not path and name in _LEGACY_COMPARISONS:
                path = _png(source, _LEGACY_COMPARISONS[name])
            if path:
                files[name] = path
        if recover and len(files) < len(COMPARISON_IMAGES):
            _recover_view_images(source, output/'previews'/row['image_id'], files)
        if files:
            views.append((row, files))

    sheets = {}
    for camera in ('side', 'wrist'):
        if not any(row.get('camera_type') == camera for row, _ in views):
            continue
        for name in COMPARISON_IMAGES:
            tiles = [(row, files[name]) for row, files in views
                     if row.get('camera_type') == camera and name in files]
            if not tiles:
                continue
            filename = f'{camera}_{name}_sheet.png'
            path = _png(reuse_sheets, Path(filename).stem) if reuse_sheets is not None else None
            if path is None:
                output.mkdir(parents=True, exist_ok=True)
                path = output/filename
                if name == 'side_by_side':
                    _contact_sheet(tiles[:1], path, height=126, columns=1)
                else:
                    _contact_sheet(tiles, path)
            sheets[camera, name] = path
    return views, sheets


def paired_diagnostics(project, observation, real, candidate, folder, scene=None, engine=None):
    """Three-way comparison; numerical clues require external agent interpretation."""
    baseline=observation.get('runtime_baseline')
    if not baseline:return None
    from .project import local_path
    from .project import sha
    path=local_path(project.root,baseline['path'])
    if sha(path)!=baseline['sha256']:raise ValueError('Runtime baseline modified after import')
    runtime=np.asarray(Image.open(path).convert('RGB'))
    from .capture import pair_rectification
    params = pair_rectification(baseline, observation['camera'], (real.shape[1], real.shape[0]))
    if params is not None:
        from .cameras import distort_render
        # Builder observations retain their own pixel grid. Display the saved
        # Pair on that grid without relabeling its original camera metadata.
        rectification = observation.get('rectification')
        target_k = rectification['newCameraMatrix'] if isinstance(rectification, dict) else params['raw_K']
        target_d = [0.] * 5 if isinstance(rectification, dict) else params['raw_distortion']
        camera = {'resolution': params['resolution'], 'K': {'value': target_k},
                  'distortion': {'value': target_d}}
        runtime = distort_render(camera, runtime, source_K=params['newCameraMatrix'])
    return {'real_runtime':compare(real,runtime,Path(folder)/'real_runtime'),
        'candidate_runtime':compare(candidate,runtime,Path(folder)/'candidate_runtime'),
        'identity':paired_identity(scene,observation,engine,project.root) if scene is not None else {'geometry_comparable':False,'reasons':['scene unavailable']},
        'workspace_context':baseline['workspace_context'],'runtime_engine':baseline['engine'],
        'meaning':'historical runtime baseline, not optimization ground truth',
        'diagnosis':'Agent must distinguish scene mismatch from adapter/render mismatch; image metrics alone do not establish cause'}


def view_object_metrics(project, scene, observation, renderer, evidence, *, all_silhouettes=False):
    """Use one visible ID pass when the renderer provides it."""
    silhouettes = getattr(renderer, 'visible_silhouettes', None)
    if callable(silhouettes):
        masks = silhouettes(observation['camera'])
    elif callable(getattr(renderer, 'mask', None)):
        ids = {row['object'] for row in evidence.get('masks', [])
               if mask_matches_view(row, observation) and row.get('mask_kind', 'silhouette') == 'silhouette'}
        if all_silhouettes:
            ids.update(obj['id'] for obj in scene['objects'])
        masks = {name: renderer.mask(observation['camera'], name) for name in sorted(ids)}
    else:
        masks = {}
    return object_metrics(project, scene, observation, masks, evidence=evidence), masks


def mask_matches_view(mask, observation):
    if mask.get('observation'):
        return mask['observation']==observation.get('id')
    return mask['image']==observation['path']


def frame_landmark_metrics(scene, camera, observation, evidence):
    from .calibration.camera import project_point
    from .observations import landmark_in_scope
    from .files import digest

    groups = {}
    for row in evidence['landmarks']:
        if (row.get('object') or row.get('frame', 'world') not in scene['frames'] or row.get('observation')!=observation['id']
                or not row.get('visible',True) or row.get('weight',1)<=0
                or not landmark_in_scope(scene,observation,row)):
            continue
        uv, depth = project_point(scene,camera,row)
        residual = np.linalg.norm(uv-np.asarray(row['uv'])) if depth>0 else np.hypot(*observation['resolution'])
        groups.setdefault(row.get('frame','world'),[]).append((row,float(residual)))
    return [{'object_id':'frame:'+frame, 'landmark_count':len(rows),
             'landmark_rmse_px':float(np.sqrt(np.average([err**2 for _,err in rows],
                                                        weights=[r.get('weight',1) for r,_ in rows]))),
             'annotation_sources':[{'type':'frame_landmark','sha256':digest(row),
                                    'geometry_basis':row.get('geometry_basis')} for row,_ in rows]}
            for frame,rows in sorted(groups.items())]


def object_metrics(project, scene, observation, masks, evidence=None):
    """Object/observation keyed geometry. Missing real evidence remains null."""
    from .project import local_path, world_pose
    from .project import sha
    from .calibration.camera import project_point
    from .observations import landmark_in_scope
    from scipy.ndimage import binary_erosion, distance_transform_edt
    if evidence is None:
        from .observations import annotation_evidence
        evidence = annotation_evidence(project, scene, include_partial_model=True)
    rows=[]
    camera=next(c for c in scene['cameras'] if c['id']==observation['camera'])
    annotations=[m for m in evidence.get('masks',[]) if mask_matches_view(m,observation)
                 and m.get('mask_kind', 'silhouette') == 'silhouette']
    landmarks=[r for r in evidence.get('landmarks',[]) if
               (r.get('observation')==observation.get('id') if r.get('observation') else
                r.get('camera')==observation['camera'] and r.get('split','train')==observation['split'])
               and r.get('visible',True) and r.get('weight',1)>0 and landmark_in_scope(scene,observation,r)]
    for obj in scene['objects']:
        identity=obj['id'];sim=masks.get(identity);sources=[]
        row={'object':identity,'object_id':identity,'observation':observation.get('id',observation['path']),
             'camera':observation['camera'],'split':observation['split'],'role':obj['role'],
             'landmark_rmse_px':None,'landmark_residual_xy':None,'landmark_count':0,
             'iou':None,'boundary_chamfer_px':None,'centroid_residual_xy':None,
             'center_error_px':None,'bbox_scale_ratio':None,'visible_area_ratio':None,
             'predicted_visible_pixels':int(np.count_nonzero(sim)) if sim is not None else None,
             'evidence_status':'NOT_EVALUABLE','annotation_sources':sources}
        valid = False
        pts=[r for r in landmarks if r.get('object')==identity]
        if pts:
            residuals=[];weights=[]
            for point in pts:
                uv,z=project_point(scene,camera,point,allow_partial_model=True)
                residuals.append(uv-np.asarray(point['uv']) if z>0 else
                                 np.array([np.hypot(*observation['resolution']), 0.]))
                weights.append(float(point.get('weight',1)))
                import hashlib,json
                sources.append({'type':'landmark','sha256':hashlib.sha256(json.dumps(point,sort_keys=True).encode()).hexdigest(),
                                'provenance':point.get('provenance','provided_unverified'),
                                'geometry_basis':point.get('geometry_basis')})
            if weights:
                valid = True
                row.update(landmark_count=len(weights),landmark_rmse_px=float(np.sqrt(np.average(np.sum(np.square(residuals),axis=1),weights=weights))),
                           landmark_residual_xy=np.average(residuals,axis=0,weights=weights).tolist())
        a=next((m for m in annotations if m['object']==identity and landmark_in_scope(scene,observation,m)),None)
        if a is not None:
            path=local_path(project.root,a['path']);real=np.asarray(Image.open(path).convert('L'))>0
            sources.append({'type':'real_mask','path':a['path'],'sha256':sha(path),'provenance':a.get('provenance','provided_unverified')})
            if sim is not None:
                row.update(mask_metrics(real,sim))
                valid = True
            if sim is not None and sim.any():
                ea=real & ~binary_erosion(real);eb=sim & ~binary_erosion(sim)
                row['boundary_chamfer_px']=float((distance_transform_edt(~eb)[ea].mean()+distance_transform_edt(~ea)[eb].mean())/2)
                ra=np.argwhere(real);rb=np.argwhere(sim)
                row['centroid_residual_xy']=(rb.mean(0)-ra.mean(0))[::-1].tolist()
                row['bbox_scale_ratio']=((np.ptp(rb,axis=0)+1)/(np.ptp(ra,axis=0)+1))[::-1].tolist()
                row['visible_area_ratio']=float(sim.sum()/real.sum())
        row['evidence_status']='EVALUATED_PROVIDED_EVIDENCE' if valid else 'NOT_EVALUABLE'
        delta=world_pose(scene,camera)[:3,3]-world_pose(scene,obj)[:3,3]
        row['predicted_view_direction']=(world_pose(scene,obj)[:3,:3].T@delta/np.linalg.norm(delta)).tolist() if np.linalg.norm(delta)>1e-9 else None
        rows.append(row)
    return rows


def paired_identity(scene,observation,runtime_engine=None,root=None):
    """Historical RGB is comparable as a diagnostic, not an adapter parity proof."""
    from .project import world_pose
    baseline=observation.get('runtime_baseline',{});checks={};reasons=[]
    q=baseline.get('sim_q_measured_rad');measured=observation.get('q_measured')
    delta=np.asarray(q)-np.asarray(measured) if q is not None and measured is not None else None
    checks['joint_max_abs_delta_rad']=float(np.max(abs(delta))) if delta is not None else None
    checks['same_q']=bool(delta is not None and delta.shape==(len(scene.get('robot_model',{}).get('joint_names',q)),) and np.allclose(delta,0,atol=1e-6))
    recorded=baseline.get('sim_cameras',{}).get(observation['camera'],{})
    camera=next(c for c in scene['cameras'] if c['id']==observation['camera'])
    checks['same_resolution']=recorded.get('resolution')==camera['resolution']
    checks['same_K']=bool('K' in recorded and np.allclose(recorded['K'],camera['K']['value'],atol=1e-6))
    checks['same_world_optical_pose']=bool('T_world_optical' in recorded and np.allclose(recorded['T_world_optical'],world_pose(scene,camera),atol=1e-6))
    mapping=baseline.get('joint_mapping');expected=scene.get('robot_model',{}).get('mapping')
    checks['same_mapping']=mapping==expected if mapping is not None else None
    checks['same_engine']=runtime_engine==baseline.get('engine') if runtime_engine else None
    # Stable identity is only available if importer retained original Workspace context.
    context=baseline.get('workspace_context',{});checks['workspace_identity_present']=bool(context.get('workspace_id') and context.get('content_sha256') and context.get('builder',{}).get('manifest_sha256'))
    checks['same_scene_asset_version']=None  # portable canonical and historical Workspace hashes differ in representation
    for key in ('same_q','same_resolution','same_K','same_world_optical_pose','same_mapping','same_engine','same_scene_asset_version'):
        if checks[key] is not True:reasons.append(key+': '+('unknown' if checks[key] is None else 'different'))
    return {'checks':checks,'geometry_comparable':not reasons,'reasons':reasons,
            'interpretation':'Do not diagnose adapter geometry from unmatched historical RGB; replay matching pose/version first'}


"""Read exported MJCF and USD back; compare geometry and cameras to the canonical recipe."""
import xml.etree.ElementTree as ET
import json
from scipy.spatial.transform import Rotation

TOLERANCE=1e-5


def _settling_evidence(histories, *, support_normals=None, position_threshold=1e-4, orientation_threshold=1e-3, window=20):
    """Observed motion, not an independent friction/toppling certification.

    Per-step limits match source Stage12. Unlike its PyBullet implementation,
    velocities are not reset to zero to force convergence.
    """
    records={}
    for name,history in histories.items():
        a=np.asarray(history);positions=a[:,:3,3];rotations=a[:,:3,:3]
        delta_p=np.linalg.norm(np.diff(positions,axis=0),axis=1)
        delta_r=np.array([Rotation.from_matrix(x.T@y).magnitude()for x,y in zip(rotations[:-1],rotations[1:])])
        total_r=float(Rotation.from_matrix(rotations[0].T@rotations[-1]).magnitude())
        up0=rotations[0]@np.array([0.,0,1.]);up1=rotations[-1]@np.array([0.,0,1.])
        movement=positions[-1]-positions[0]
        normal=np.asarray((support_normals or{}).get(name,[0.,0,1.]),float)
        support_known=name in(support_normals or{})
        tangent=float(np.linalg.norm(movement-normal*(movement@normal)))
        # Actual declared support normal; unknown support stays explicitly unknown.
        records[name]={'T_world_before':a[0].tolist(),'T_world_after':a[-1].tolist(),
            'sample_count':len(a),'position_delta_total_m':float(np.linalg.norm(movement)),
            'orientation_delta_total_rad':total_r,
            'position_delta_last_m':float(delta_p[-1])if len(delta_p)else None,
            'orientation_delta_last_rad':float(delta_r[-1])if len(delta_r)else None,
            'tangential_displacement_m':tangent if support_known else None,
            'tangent_basis':'declared support'if support_known else'NOT_VERIFIED',
            'gravity_plane_displacement_m':float(np.linalg.norm(movement[:2])),
            'up_axis_change_rad':float(np.arctan2(np.linalg.norm(np.cross(up0,up1)),np.clip(up0@up1,-1,1))),
            'sliding_toppling':'motion diagnostics only; contact/friction stability NOT_VERIFIED',
            'stable_window':bool(len(delta_p)>=window and np.all(delta_p[-window:]<position_threshold)and np.all(delta_r[-window:]<orientation_threshold)),
            'thresholds':{'position_m':position_threshold,'orientation_rad':orientation_threshold,'window_steps':window}}
    return records


def reviewed_stabilized_scene(scene,proposals,approval,root=None):
    """Apply reviewed estimates to a Candidate through existing validation only."""
    import copy
    from .files import digest
    from .editing import preserve
    from .scene import world_pose,value,transform,validate
    if approval.get('approved')is not True or not approval.get('evidence')or approval.get('source_scene_sha256')!=digest(scene):
        raise ValueError('Explicit matching stabilization review required')
    result=copy.deepcopy(scene);nodes={o['id']:o for o in result['objects']}
    if not set(proposals)<=set(nodes):raise ValueError('Unknown stabilization Object')
    # Compute every local pose against the same unchanged source parent frames.
    for name,row in proposals.items():
        if row.get('stable_window')is not True:raise ValueError('Unstable pose cannot be applied')
        obj=nodes[name]
        if obj['role']!='manipulable_object' or obj.get('link'):raise ValueError('Stabilization cannot modify Robot/support objects')
        parent=world_pose(scene,{'frame':obj['frame'],'pose':value(np.eye(4).tolist())})
        local=np.linalg.inv(parent)@transform(row['T_world_after'])
        obj['pose']=value(local.tolist(),'estimated',approval['evidence']+['Passive settling proposal; physical accuracy NOT_VERIFIED'])
    preserve(scene,result);validate(result,root,complete=True)
    return result


def physics_probe(project,scene,folder,*,steps=500,engine='mujoco'):
    """Execute passive MuJoCo object settling; never certify robot/PhysX by proxy.

    Uses the existing MJCF collision exporter. Unknown mass/friction are reported
    rather than assigning values solely to pass a simulation-readiness gate.
    """
    from pathlib import Path
    from .scene import validate
    from .exporters import mjcf,usd
    from .files import write
    from .calibration.geometry import parts
    if type(steps)is not int or not 1<=steps<=10000:raise ValueError('Physics probe requires 1..10000 actual steps')
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    output=folder/('physics-isaac.json'if engine=='isaac'else'physics.json')
    report={'status':'NEEDS_MORE_DATA','physical_verified':False,'robot_articulation':'NOT_TESTED',
            'isaac':{'status':'NOT_TESTED','physics_steps':0},'scope':'passive object gravity/contact only; not a Task or articulated robot test',
            'needs':[],'mujoco':{'status':'NOT_TESTED','steps':0},'containers':[]}
    try:validate(scene,project.root,complete=True)
    except ValueError as error:
        report['needs'].append(str(error));write(output,report);return report
    if engine=='mujoco':
        import mujoco
        from .cameras import pinhole_scene
        path=folder/'scene.xml';mjcf.export(pinhole_scene(scene),project.root,path)
        model=mujoco.MjModel.from_xml_path(str(path));data=mujoco.MjData(model);mujoco.mj_forward(model,data)
        report['collision_query']={'status':'QUERIED','physics_steps':0,'enabled_geometries':sum(bool(model.geom_contype[i]or model.geom_conaffinity[i])for i in range(model.ngeom)),
            'contacts':[{'a':mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_GEOM,int(c.geom1)),
                         'b':mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_GEOM,int(c.geom2)),'distance_m':float(c.dist)}for c in data.contact[:data.ncon]],
            'scope':'initial native collision query; no dynamics or mass/friction validation','physical_verified':False}
    dynamic=[o for o in scene['objects']if o['role']=='manipulable_object']
    from .scene import support_relations,support_binding
    support_normals={}
    declared_supports = support_relations(scene)
    for name,row in declared_supports.items():
        if row['status']!='CONFIRMED':continue
        try:support_normals[name]=support_binding(scene,name,row,project.root)['basis'][:,2]
        except ValueError:pass  # Missing support geometry is not replaced by a World-horizontal plane.
    for obj in dynamic:
        for field in('mass_kg','friction'):
            v=obj['physics'][field]['value']
            if v is None or(field=='mass_kg'and v<=0):report['needs'].append(obj['id']+': specify '+field+' with provenance')
    for obj in scene['objects']:
        if obj['collision']['type']=='container':
            report['containers'].append({'id':obj['id'],'open_geometry_declared':True,
                'collision_parts':len(parts(obj,'collision')),'block_drop_test':'NOT_TESTED'})
    if report['needs']:write(output,report);return report
    if engine=='isaac':
        # This function runs after AppLauncher only. CLI owns a separate child;
        # importing Builder/Qt never initializes Kit or claims GPU memory.
        from isaacsim.core.api import SimulationContext
        from isaacsim.core.prims import RigidPrim
        from isaacsim.core.utils.stage import open_stage
        from pxr import UsdGeom,UsdPhysics
        path=folder/'scene.usda';usd.export(scene,project.root,path);open_stage(str(path))
        context=SimulationContext(physics_dt=.002,rendering_dt=.02,stage_units_in_meters=1.,backend='numpy',device='cpu')
        bodies=None
        try:
            bodies=RigidPrim(prim_paths_expr=['/Scene/'+o['id']for o in dynamic],track_contact_forces=True,
                contact_filter_prim_paths_expr=[[]for _ in dynamic])if dynamic else None
            context.reset()
            if bodies:bodies.initialize()
            stage=__import__('omni.usd',fromlist=['get_context']).get_context().get_stage()
            initial=np.asarray(bodies.get_world_poses()[0]).copy()if bodies else np.empty((0,3))
            histories={o['id']:[]for o in dynamic}
            def collect():
                if bodies is None:return
                positions,quaternions=bodies.get_world_poses()
                for obj,position,quaternion in zip(dynamic,positions,quaternions):
                    t=np.eye(4);t[:3,3]=position;q=np.asarray(quaternion)
                    t[:3,:3]=Rotation.from_quat(q[[1,2,3,0]]).as_matrix();histories[obj['id']].append(t)
            collect()
            for _ in range(steps):project.checkpoint();context.step(render=False);collect()
            final=np.asarray(bodies.get_world_poses()[0])if bodies else np.empty((0,3))
            velocities=np.asarray(bodies.get_velocities())if bodies else np.empty((0,6))
            forces=np.asarray(bodies.get_net_contact_forces(dt=.002))if bodies else np.empty((0,3))
            report['isaac']={'status':'STEPPED','physics_steps':steps,'simulation_seconds':steps*.002,
                'initial_positions_m':initial.tolist(),'final_positions_m':final.tolist(),'finite':bool(np.isfinite(final).all()and np.isfinite(velocities).all()),
                'max_final_speed':float(np.max(abs(velocities)))if velocities.size else 0.,'net_contact_forces_n':forces.tolist(),'objects':_settling_evidence(histories,support_normals=support_normals),
                'settled':None,'penetration_validation':'NOT_RECORDED; no stable-pose application without verified contact result',
                'enabled_colliders':sum(p.HasAPI(UsdPhysics.CollisionAPI)and UsdPhysics.CollisionAPI(p).GetCollisionEnabledAttr().Get()is not False for p in stage.Traverse())}
            report['needs']+=['Independent physical parameter, open-container drop and articulated robot/gripper validation required']
            write(folder/'physics-isaac.json',report)
            return report
        finally:
            context.stop();bodies=None;SimulationContext.clear_instance()
    if engine!='mujoco':raise ValueError('Physics engine must be mujoco or isaac')
    def contacts():
        return [{'a':mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_GEOM,int(c.geom1)),
                 'b':mujoco.mj_id2name(model,mujoco.mjtObj.mjOBJ_GEOM,int(c.geom2)),
                 'distance_m':float(c.dist)}for c in data.contact[:data.ncon]]
    body_ids={o['id']:mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,o['id'])for o in dynamic}
    def snapshot(body):
        t=np.eye(4);t[:3,:3]=data.xmat[body].reshape(3,3);t[:3,3]=data.xpos[body];return t
    histories={name:[snapshot(body)]for name,body in body_ids.items()}
    initial=contacts();finite=True;completed=0
    dynamic_bodies = set(body_ids.values())
    observed_contacts = {}
    wrench = np.zeros(6)
    for index in range(steps):
        project.checkpoint();mujoco.mj_step(model,data);completed=index+1
        if not np.isfinite(data.qpos).all()or not np.isfinite(data.qvel).all():finite=False;break
        for contact_id, contact in enumerate(data.contact[:data.ncon]):
            geoms = (int(contact.geom1), int(contact.geom2))
            if (contact.efc_address < 0
                    or dynamic_bodies.isdisjoint(int(model.geom_bodyid[geom]) for geom in geoms)):
                continue
            pair = tuple(sorted(mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, geom) for geom in geoms))
            entry = observed_contacts.setdefault(pair, {'geometries': list(pair), 'first_step': completed,
                                                       'last_step': completed, 'peak_normal_force_n': 0.})
            mujoco.mj_contactForce(model, data, contact_id, wrench)
            entry['last_step'] = completed
            entry['peak_normal_force_n'] = max(entry['peak_normal_force_n'], float(wrench[0]))
        mujoco.mj_kinematics(model,data)
        for name,body in body_ids.items():histories[name].append(snapshot(body))
    if finite:
        # The final contact report needs the integrated pose's collision and constraints.
        mujoco.mj_forward(model,data)
    final=contacts();speed=float(np.max(abs(data.qvel)))if model.nv else 0.
    penetrations=[r for r in initial if r['distance_m']<-.001]
    final_penetrations=[r for r in final if r['distance_m']<-.001]
    motion=_settling_evidence(histories,support_normals=support_normals)
    contact_distances = {}
    for contact in data.contact[:data.ncon]:
        bodies = frozenset(mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, int(model.geom_bodyid[geom]))
                           for geom in (contact.geom1, contact.geom2))
        contact_distances.setdefault(bodies, []).append(float(contact.dist))
    report['support_contacts'] = []
    for name, relation in declared_supports.items():
        support = relation['support']
        distances = contact_distances.get(frozenset((name, support)), [])
        status = 'NOT_TESTED'
        if name in body_ids and finite:
            status = ('NO_CONTACT' if not distances else 'PENETRATION'
                      if min(distances) < -relation['tolerance_m'] else 'CONTACT_OBSERVED')
        report['support_contacts'].append({'object_id':name,'support_id':support,'status':status,
                                           'minimum_distance_m':min(distances,default=None),
                                           'declaration':relation['status']})
        if relation['status'] == 'CONFIRMED' and status in ('NO_CONTACT', 'PENETRATION'):
            report['needs'].append(f'{name}: declared support {support} needs review ({status})')
    np.savez_compressed(folder/'physics-pose-history.npz',**{name:np.asarray(rows)for name,rows in histories.items()})
    report['mujoco']={'status':'STEPPED','steps':completed,'simulation_seconds':completed*float(model.opt.timestep),
        'finite':finite,'initial_contacts':initial,'initial_penetrations':penetrations,'final_contacts':final,'final_penetrations':final_penetrations,
        'contact_count':len(final),'max_final_generalized_speed':speed,'settled':finite and speed<.01 and not final_penetrations and all(o['stable_window']for o in motion.values()),
        'objects':motion,'pose_history':str(folder/'physics-pose-history.npz'),
        'dynamic_contact_pairs':list(observed_contacts.values()),
        'parameters':{o['id']:o['physics']for o in dynamic}}
    if penetrations:report['needs'].append('Initial inter-object penetration exceeds 1mm')
    if final_penetrations:report['needs'].append('Final inter-object penetration exceeds 1mm; low velocity alone is not settling')
    if not finite or speed>=.01:report['needs'].append('Objects did not reach the settling threshold')
    report['needs']+=['Isaac/PhysX steps and robot articulation collision require native execution validation',
                       'Open-container block-drop and independent physical parameter validation remain required']
    write(folder/'physics.json',report);return report


def isaac_physics_worker(project,candidate,folder,steps):
    """Bounded owned native child; an installed Isaac environment is required."""
    import os,signal,subprocess,sys,time
    from .files import read
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);started=time.monotonic()
    (folder/'physics-isaac.json').unlink(missing_ok=True)
    command=[sys.executable,'-B','-m','real2sim_builder.cli','physics-check',str(project.root),'--candidate',candidate,
        '--steps',str(steps),'--engine','isaac','--native-worker']
    with(folder/'isaac-worker.log').open('w')as log:
        child=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:
            while child.poll()is None:
                project.checkpoint()
                if time.monotonic()-started>240:raise TimeoutError('Isaac physics probe timed out; inspect '+str(folder/'isaac-worker.log'))
                time.sleep(.1)
            if child.returncode:raise RuntimeError('Isaac physics child failed; inspect '+str(folder/'isaac-worker.log'))
            return read(folder/'physics-isaac.json')
        finally:
            if child.poll()is None:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=3)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()


def check(scene,root,mjcf,usd):
    from .project import world_pose,local_path,render_pose
    from .calibration.geometry import parts,mesh_data
    from .cameras import mujoco_intrinsics
    failures=[];checks=[]
    def equal(name,actual,expected):
        a=np.asarray(actual);b=np.asarray(expected)
        okay=a.shape==b.shape and np.allclose(a,b,atol=TOLERANCE,rtol=TOLERANCE)
        (checks if okay else failures).append(name)
    def truth(name,condition): (checks if condition else failures).append(name)
    def pose(node):
        t=np.eye(4);t[:3,3]=np.fromstring(node.get('pos','0 0 0'),sep=' ')
        q=np.fromstring(node.get('quat','1 0 0 0'),sep=' ');t[:3,:3]=Rotation.from_quat(np.r_[q[1:],q[0]]).as_matrix();return t
    def numeric_attribute(node, name):
        try:
            return [float(item) for item in node.get(name, '').split()]
        except ValueError:
            return []
    tree=ET.parse(mjcf).getroot();bodies={b.get('name'):b for b in tree.findall('worldbody/body')}
    ids={o['id'] for o in scene['objects']};truth('mujoco object IDs/count',set(bodies)==ids)
    meshes={m.get('name'):m for m in tree.findall('asset/mesh')}
    try:
        from pxr import Usd,UsdGeom,UsdShade
    except ImportError:
        return {'status':'UNAVAILABLE','reason':'pxr USD bindings required for structural parity (Isaac runtime not required)', 'failures':failures}
    stage=Usd.Stage.Open(str(usd))
    if stage is None: return {'status':'FAIL','failures':['USD load']}
    frame_node=tree.find("custom/text[@name='canonical_frames']")
    truth('MJCF canonical frame graph metadata',frame_node is not None and json.loads(frame_node.get('data'))==scene['frames'])
    frame_attr=stage.GetPrimAtPath('/Scene').GetAttribute('canonical_frames').Get()
    truth('USD canonical frame graph metadata',bool(frame_attr) and json.loads(frame_attr)==scene['frames'])
    role_node=tree.find("custom/text[@name='semantic_roles']")
    truth('MJCF semantic roles',role_node is not None and json.loads(role_node.get('data'))=={o['id']:o['role'] for o in scene['objects']})
    usd_objects={p.GetName() for p in stage.GetPrimAtPath('/Scene').GetChildren() if p.IsA(UsdGeom.Xform)}
    truth('usd object IDs/count',usd_objects==ids)
    equal('usd metre units',UsdGeom.GetStageMetersPerUnit(stage),1.)
    truth('usd Z up',UsdGeom.GetStageUpAxis(stage)=='Z')
    for obj in scene['objects']:
        name=obj['id'];body=bodies.get(name);prim=stage.GetPrimAtPath('/Scene/'+name)
        if body is None or not prim: failures.append(name+' missing');continue
        equal(name+' MJCF world pose',pose(body),world_pose(scene,obj))
        equal(name+' USD world pose',np.asarray(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default())).T,world_pose(scene,obj))
        truth(name+' USD semantic role',prim.GetAttribute('semantic_role').Get()==obj['role'])
        dynamic=obj['role']=='manipulable_object' and (obj['physics']['mass_kg']['value'] or 0)>0
        truth(name+' MJCF dynamic intent',(body.find('freejoint') is not None)==dynamic)
        truth(name+' USD dynamic intent',bool(prim.GetAttribute('physics:rigidBodyEnabled').Get())==dynamic)
        expected_count=sum(len(parts(obj,f)) for f in ('visual','collision'))
        equal(name+' MJCF part count',len(body.findall('geom')),expected_count)
        library = obj.get('object_asset')
        if library:
            asset = local_path(root, scene['assets'][library['entry_asset']]['path'])
            child = prim.GetChild('Asset')
            declared = child.GetMetadata('references') if child else None
            references = declared.GetAppliedItems() if declared else []
            truth(name+' USD part count', [p.GetName() for p in prim.GetChildren()] == ['Asset'])
            truth(name+' USD asset reference',
                  len(references) == 1 and references[0].assetPath
                  and (Path(usd).parent / references[0].assetPath).resolve() == asset.resolve()
                  and str(references[0].primPath) == library['default_prim']
                  and any(spec.layer.realPath and Path(spec.layer.realPath).resolve() == asset.resolve()
                          and str(spec.path) == library['default_prim'] for spec in child.GetPrimStack()))
        else:
            equal(name+' USD part count',len(list(prim.GetChildren())),expected_count)
        for field in ('visual','collision'):
            for i,part in enumerate(parts(obj,field)):
                label=name+'_'+field+'_'+str(i);node=body.find("geom[@name='"+label+"']")
                if node is None:failures.append(label+' MJCF part missing');continue
                kind=part['type'];dims=part['dimensions']
                equal(label+' MJCF local pose',pose(node),part['pose'])
                truth(label+' MJCF primitive kind',node.get('type')==kind)
                if kind in ('box','sphere','cylinder'):
                    expected_size=dims/2 if kind=='box' else [dims[0]/2] if kind=='sphere' else [dims[0]/2,dims[2]/2]
                    equal(label+' MJCF dimensions',numeric_attribute(node, 'size'),expected_size)
                else:
                    asset=local_path(root,scene['assets'][part['asset']]['path'])
                    scale=part.get('scale',[1,1,1]);mesh=meshes.get(node.get('mesh'))
                    truth(label+' MJCF mesh asset reference',mesh is not None and mesh.get('file') and
                          (Path(mjcf).parent/mesh.get('file')).resolve()==asset.resolve())
                    if mesh is not None:
                        equal(label+' mesh scale',numeric_attribute(mesh, 'scale') if 'scale' in mesh.attrib else [1,1,1],scale)
                texture=part.get('texture', obj['visual'].get('texture')) if field=='visual' else None
                if texture:
                    material=tree.find("asset/material[@name='"+node.get('material','')+"']")
                    tex=tree.find("asset/texture[@name='"+material.get('texture','')+"']") if material is not None else None
                    expected_asset=local_path(root,scene['assets'][texture]['path'])
                    truth(label+' MJCF texture reference',tex is not None and tex.get('file') and
                          (Path(mjcf).parent/tex.get('file')).resolve()==expected_asset.resolve())
                truth(label+' collision meaning',(node.get('contype')=='1')==(field=='collision'))
                if library:
                    continue  # USD uses the exact authored Asset's separate Visual and Collision.
                sub=prim.GetChild(field+'_'+str(i))
                if not sub:failures.append(label+' USD part missing');continue
                correct_kind=sub.GetTypeName()=={'box':'Cube','sphere':'Sphere','cylinder':'Cylinder','mesh':'Mesh'}[kind]
                truth(label+' USD primitive kind', correct_kind)
                if not correct_kind:continue
                expected=part['pose'].copy()
                if kind=='box':expected[:3,:3]=expected[:3,:3]@np.diag(dims/2)
                equal(label+' USD local pose/scale',np.asarray(UsdGeom.Xformable(sub).GetLocalTransformation()).T,expected)
                if kind=='box':equal(label+' USD size',UsdGeom.Cube(sub).GetSizeAttr().Get(),2.)
                elif kind=='sphere':equal(label+' USD radius',UsdGeom.Sphere(sub).GetRadiusAttr().Get(),dims[0]/2)
                elif kind=='cylinder':
                    equal(label+' USD radius',UsdGeom.Cylinder(sub).GetRadiusAttr().Get(),dims[0]/2)
                    equal(label+' USD height',UsdGeom.Cylinder(sub).GetHeightAttr().Get(),dims[2])
                else:
                    vertices,faces=mesh_data(asset);usdmesh=UsdGeom.Mesh(sub)
                    equal(label+' USD mesh vertices',usdmesh.GetPointsAttr().Get(),vertices*np.asarray(scale))
                    equal(label+' USD mesh faces',usdmesh.GetFaceVertexIndicesAttr().Get(),faces.ravel())
                if texture:
                    bound,_=UsdShade.MaterialBindingAPI(sub).ComputeBoundMaterial()
                    shader=bound.GetPrim().GetChild('Image') if bound else None
                    usd_texture=shader.GetAttribute('inputs:file').Get() if shader else None
                    truth(label+' USD texture reference',usd_texture is not None and
                          (Path(usd).parent/usd_texture.path).resolve()==expected_asset.resolve())
                truth(label+' USD collision meaning',bool(sub.GetAttribute('physics:collisionEnabled').Get())==(field=='collision'))
    cameras={c.get('name'):c for c in tree.findall('worldbody/camera')}
    truth('camera IDs',set(cameras)=={c['id'] for c in scene['cameras']})
    for c in scene['cameras']:
        name=c['id'];k=np.asarray(c['K']['value']);w,h=c['resolution'];node=cameras.get(name)
        usd_cam=UsdGeom.Camera(stage.GetPrimAtPath('/Scene/'+name))
        if node is None or not usd_cam:failures.append(name+' camera missing');continue
        equal(name+' MJCF camera pose',pose(node),render_pose(scene,c))
        equal(name+' USD camera pose',np.asarray(UsdGeom.Xformable(usd_cam).ComputeLocalToWorldTransform(Usd.TimeCode.Default())).T,render_pose(scene,c))
        expected = mujoco_intrinsics(k, (w, h))
        equal(name+' resolution',numeric_attribute(node, 'resolution'),[w,h])
        equal(name+' MJCF sensor size',numeric_attribute(node, 'sensorsize'),[w,h])
        equal(name+' MJCF focal pixels',numeric_attribute(node, 'focal'),expected[:2])
        equal(name+' MJCF principal pixels',numeric_attribute(node, 'principal'),expected[2:])
        focal=usd_cam.GetFocalLengthAttr().Get();ha=usd_cam.GetHorizontalApertureAttr().Get();va=usd_cam.GetVerticalApertureAttr().Get()
        equal(name+' USD focal pixels',[w*focal/ha,h*focal/va],[k[0,0],k[1,1]])
        equal(name+' USD principal pixels',[w/2-usd_cam.GetHorizontalApertureOffsetAttr().Get()*w/ha,h/2+usd_cam.GetVerticalApertureOffsetAttr().Get()*h/va],[k[0,2],k[1,2]])
    return {'status':'PASS' if not failures else 'FAIL','absolute_tolerance':TOLERANCE,'relative_tolerance':TOLERANCE,
            'checks':len(checks),'failures':failures,'hierarchy':'canonical frame graph is baked to equal world transforms; frame graph retained in manifest',
            'scope':'exported structural geometry/camera parity; not Isaac runtime/photometric parity'}


def _compare_in_mujoco_worker(project, scene, folder, options, mode):
    """Start with a fresh GL environment when the caller already loaded MuJoCo."""
    import subprocess
    import sys
    from tempfile import TemporaryDirectory
    from .files import read, write
    from .rendering import mujoco_environment

    folder = Path(folder).resolve()
    with TemporaryDirectory(prefix='real2sim-mujoco-compare-') as scratch:
        request = Path(scratch) / 'request.json'
        error_path = request.with_name('error.json')
        write(request, {'project': str(project.root), 'read_only': project.read_only,
                        'scene': scene, 'folder': str(folder), 'options': options})
        child = subprocess.run(
            [sys.executable, '-B', '-m', 'real2sim_builder.validation', str(request)],
            env=mujoco_environment(mode), capture_output=True, text=True,
            timeout=options.get('native_timeout_s'),
        )
        if child.returncode:
            if error_path.is_file():
                error = read(error_path)
                error_type = {'InterruptedError': InterruptedError, 'ValueError': ValueError,
                              'PermissionError': PermissionError}.get(error['type'], RuntimeError)
                raise error_type(error['message'])
            raise RuntimeError(f'MuJoCo comparison worker exited {child.returncode}: {child.stderr[-4000:]}')
        return read(folder / 'metrics.json')


def _mujoco_comparison_worker(request_path):
    from .files import read, write
    from .project import Project
    from .rendering import DEFAULT_MUJOCO_RENDERER, configure

    request = read(request_path)
    try:
        configure(request['options'].get('renderer', DEFAULT_MUJOCO_RENDERER))
        project = Project(request['project'], read_only=request['read_only'])
        alignment_metrics(project, request['scene'], Path(request['folder']), request['options'])
    except Exception as error:
        write(request_path.with_name('error.json'), {'type': type(error).__name__, 'message': str(error)})
        raise


def alignment_metrics(project,scene,folder,options=None):
    """Common per-view metrics/overlays for every backend, with honest units."""
    options = options or {}
    if options.get('engine','mujoco')=='isaac' and 'renderer_factory'not in options:
        from .isaac_render import run_job
        return run_job(project,scene,folder,options,'compare')
    from PIL import Image,ImageOps
    from .rendering import (DEFAULT_MUJOCO_RENDERER, Renderer, configure_if_compatible,
                            partial_render_scene, render_scene, render_views)
    mode = options.get('renderer', DEFAULT_MUJOCO_RENDERER)
    if 'renderer_factory' not in options and not configure_if_compatible(mode):
        return _compare_in_mujoco_worker(project, scene, folder, options, mode)
    from .capture import observation_scene
    from .observations import registered_images,camera_type,annotation_evidence
    from .scene import local_path,world_pose,validate
    from .files import write
    images,state,needs=registered_images(project,scene=scene)
    if options.get('training_only'):
        images=[image for image in images if image['split']=='train']
    from .observations import _record_holdout_usage
    _record_holdout_usage(project,images,scene,'alignment_metrics')
    evidence=annotation_evidence(project,scene,include_selection_guards=True,include_partial_model=True)
    renderable, omitted = partial_render_scene(scene, visual_only=True) if options.get('partial_scene') else (scene, [])
    if omitted:
        needs.append('Unfinished objects omitted from preview: ' + ', '.join(sorted(omitted)))
    result=[]
    with render_views(options.get('renderer_factory',Renderer),project.root,folder/'native',project.scene_evidence(scene)['images'],mode)as render_view:
        for image in images:
            project.checkpoint()
            try:
                posed=observation_scene(renderable,image,project.root,complete=False)
                try:validate(render_scene(posed),project.root,complete=True)
                except ValueError as error:
                    needs.append(f"{image['id']}: {error}")
                    continue
                destination=folder/'previews'/image['id']
                with render_view(posed,image['camera'])as renderer:
                    real=np.asarray(ImageOps.exif_transpose(Image.open(local_path(project.root,image['path']))).convert('RGB'))
                    metrics=compare(real,renderer.rgb(image['camera']),destination)
                    objects,masks=view_object_metrics(project,posed,image,renderer,evidence,all_silhouettes=True)
                    if masks:
                        metrics['sim_silhouettes'] = silhouette_overlay(real, masks,
                                                                      destination / 'outline.png')
                        if options.get('silhouette_diagnostics'):
                            shutil.copyfile(destination/'outline.png', destination/'silhouette_overlay.png')
                    scope=scene.get('view_registrations',{}).get(image['id'],{}).get('comparison_scope','full_scene')
                    binding=scene.get('view_registrations',{}).get(image['id'],{})
                    cam=next(c for c in posed['cameras']if c['id']==image['camera'])
                    frame_landmarks=frame_landmark_metrics(posed,cam,image,evidence)
                    from .scene import frame_world
                    context={'optical_convention':'+X right, +Y down, +Z forward','camera_frame':cam['frame'],
                        'K':cam['K']['value'],'distortion':cam['distortion']['value'],'resolution':cam['resolution'],
                        'pixel_from_camera':binding.get('pixel_from_camera'),'optical_from_camera':binding.get('optical_from_camera'),
                        'lighting':posed.get('lighting'),'engine':options.get('engine','mujoco'),
                        'T_world_camera':world_pose(posed,cam).tolist(),'T_parent_camera':cam['pose']['value'],
                        'T_world_parent':frame_world(posed,cam['frame']).tolist(),
                        'T_world_robot_links':{name:frame_world(posed,name).tolist()for name in posed['frames']if name.startswith('robot_link_')},
                        'scope':'Actual transforms used for this measured-q render; estimated extrinsics remain uncalibrated'}
                    result.append({'image_id':image['id'],'image':image['path'],'camera':image['camera'],'camera_type':camera_type(image),'q_measured':image.get('q_measured'),'split':image['split'],'resolution':image['resolution'],**metrics,'objects':objects,
                        'frame_landmarks':frame_landmarks,'comparison_scope':scope,
                        'use_for_best_selection':scope=='full_scene' or bool(frame_landmarks) or any(
                            obj['landmark_count'] or obj['iou'] is not None for obj in objects),
                        'render_context':context})
            except InterruptedError:
                raise
            except (ValueError, OSError, RuntimeError) as error:
                if not options.get('partial_views'):
                    raise
                needs.append(f"{image['id']}: {error}")
    report={'images':result,'scene_state_id':state,'needs':list(dict.fromkeys(needs)),
            'input_signature':project.signature(scene),'passed':False,'physics_steps':0,'scope':'common draft comparison',
            'omitted_objects':omitted,
            'independent_verification':False,'final_independent_test':'NOT_RECORDED',
            'camera_quality':camera_quality(result,options.get('camera_quality'))}
    comparison_sheets(result, folder/'previews', folder)
    write(folder/'metrics.json',report);return report


if __name__ == '__main__':
    import sys

    _mujoco_comparison_worker(Path(sys.argv[1]))
