"""Board-free, offline calibration from independent static-layout RGB groups."""
from dataclasses import replace
import copy
from pathlib import Path
import xml.etree.ElementTree as ET

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.spatial import cKDTree

from scene_contract.so101 import (
    EffectiveJointCalibration, GravityTorques, JOINTS,
)
from ..cameras import rectification_parameters, rectify_points, rectify_rgb
from ..scene import frame_world, local_path, value
from ..files import digest, sha, write


SENSORS = ('side','wrist')


def edge_points(mask):
    """Ignore the image border, where the silhouette is clipped."""
    pixels = cv2.Canny(mask.astype(np.uint8)*255, 50, 100)
    return np.argwhere(pixels[2:-2, 2:-2])[:, ::-1] + 2


def edge_distance(shape, edges):
    grid = np.ones(shape,np.uint8)
    grid[edges[:,1],edges[:,0]] = 0
    return cv2.distanceTransform(grid,cv2.DIST_L2,cv2.DIST_MASK_PRECISE)


def side_masks(images, groups, priors, supplied, train):
    """Learn the per-session background on training images only."""
    masks = list(supplied)
    # Keep sub-two-pixel edge detail. Area filtering below rejects isolated speckles.
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(3,3))
    envelope_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(61,61))
    support_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(19,19))
    for group in sorted(set(groups)):
        reference = [images[i] for i in train if groups[i]==group and images[i] is not None]
        if not reference:
            continue
        background = np.median(reference, axis=0).astype(np.uint8)
        background_lab = cv2.cvtColor(background,cv2.COLOR_RGB2Lab).astype(np.float32)
        background_l = background_lab[...,0]
        background_sat = cv2.cvtColor(background,cv2.COLOR_RGB2HSV)[...,1].astype(np.float32)
        pale_surface = (background_l>=125) & (background_sat<=46)
        for i, img in enumerate(images):
            if groups[i] != group or masks[i] is not None or img is None or priors[i] is None:
                continue
            foreground = np.max(np.abs(img.astype(np.float32) - background), axis=2) > 26
            lab = cv2.cvtColor(img,cv2.COLOR_RGB2Lab).astype(np.float32)
            sat = cv2.cvtColor(img,cv2.COLOR_RGB2HSV)[...,1].astype(np.float32)
            chroma_change = np.sum((lab[...,1:] - background_lab[...,1:])**2,axis=2)
            # Also discard the brighter background revealed when a shadow moves away.
            illumination_change = (pale_surface & (np.abs(background_l-lab[...,0])>=12)
                                   & (lab[...,0]>=.30*background_l) & (chroma_change<=10**2)
                                   & (np.abs(sat-background_sat)<=24))
            prior = priors[i].astype(np.uint8)
            envelope = cv2.dilate(prior,envelope_kernel)>0
            cleaned = cv2.morphologyEx((foreground & ~illumination_change & envelope).astype(np.uint8), cv2.MORPH_OPEN,kernel)
            cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_CLOSE,kernel)
            _, labels, stats, _ = cv2.connectedComponentsWithStats(cleaned)
            # Depth occlusion can split the arm into several supported components.
            support = cv2.dilate(prior,support_kernel)>0
            keep = np.zeros(len(stats),bool)
            keep[np.unique(labels[support])] = True
            keep[0] = False
            keep &= stats[:,cv2.CC_STAT_AREA]>30
            masks[i] = keep[labels]
    return masks


def purple_body_mask(rgb, nominal):
    """Segment purple plastic on the rectified grid, including static regions."""
    hue,saturation,light = cv2.split(cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV))
    lab_a = cv2.cvtColor(rgb,cv2.COLOR_RGB2Lab)[...,1]
    purple = (hue>=124) & (hue<=166) & (saturation>=62) & (light>=25) & (lab_a>=139)
    opening = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(3,3))
    closing = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(7,7))
    mask = cv2.morphologyEx(purple.astype(np.uint8),cv2.MORPH_OPEN,opening)
    mask = cv2.morphologyEx(mask,cv2.MORPH_CLOSE,closing)
    _,labels,stats,_ = cv2.connectedComponentsWithStats(mask)
    support = cv2.dilate(nominal.astype(np.uint8),cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(29,29)))>0
    overlap = np.bincount(labels[support],minlength=len(stats))
    area = stats[:,cv2.CC_STAT_AREA]
    keep = (area>=24) & (overlap>=np.maximum(8,.30*area))
    keep[0] = False
    return keep[labels]


def purple_rig_parts(urdf, objects, optical):
    """Use URDF topology for stationary links and visual materials for dark parts."""
    joints = {j.find('child').get('link'):j for j in urdf.findall('joint')}
    camera_links = set()
    while optical in joints and joints[optical].get('type')=='fixed':
        camera_links.add(optical)
        optical = joints[optical].find('parent').get('link')
    materials = {m.get('name'):m.find('color') for m in urdf.findall('material')}
    colors = {}
    for link in urdf.findall('link'):
        for i,visual in enumerate(link.findall('visual')):
            material = visual.find('material')
            if material is not None:
                color = material.find('color')
                if color is None:
                    color = materials.get(material.get('name'))
                if color is not None:
                    colors[f'robot_{link.get("name")}_{i}'] = np.fromstring(color.get('rgba'),sep=' ')[:3]
    fixed,moving,hidden = set(),set(),set()
    for obj in objects:
        name,link = obj['id'],obj.get('link')
        if not link or obj['role']!='reference_robot':
            continue
        if link in camera_links:
            hidden.add(name)
            continue
        color = colors.get(name,obj['color']['value'])
        if color is None or len(color)!=3 or color[0]-color[1]<.025 or color[2]-color[1]<.05:
            continue
        while link in joints and joints[link].get('type')=='fixed':
            link = joints[link].find('parent').get('link')
        (moving if link in joints else fixed).add(name)
    return fixed,moving,hidden


def wrist_tracks(images, groups, indices, excluded=None):
    """Mutual SIFT matches verified in multiple views of each static layout."""
    sift = cv2.SIFT_create(nfeatures=650)
    features = {}
    for i in indices:
        mask = None if excluded is None else (~excluded[i]).astype(np.uint8)*255
        features[i] = sift.detectAndCompute(cv2.cvtColor(images[i],cv2.COLOR_RGB2GRAY),mask)
    matcher = cv2.BFMatcher()
    tracks, owner = {}, {}

    def match(a,b):
        return {m.queryIdx:m.trainIdx for pair in matcher.knnMatch(a,b,k=2)
                if len(pair)==2 for m,n in [pair] if m.distance < .72*n.distance}

    edges = []
    for j, i in enumerate(indices):
        key_a, a = features[i]
        if a is None or len(a)<10:
            continue
        for k in indices[j+1:]:
            if groups[i] != groups[k]:
                continue
            key_b,b = features[k]
            if b is None or len(b)<10:
                continue
            reverse = match(b,a)
            pairs = [(x,y) for x,y in match(a,b).items() if reverse.get(y)==x]
            if len(pairs)<10:
                continue
            uv_a = np.array([key_a[x].pt for x,_ in pairs])
            uv_b = np.array([key_b[y].pt for _,y in pairs])
            _, fundamental = cv2.findFundamentalMat(uv_a,uv_b,cv2.FM_RANSAC,1.2,.995)
            _, homography = cv2.findHomography(uv_a,uv_b,cv2.RANSAC,1.2)
            # A near-planar work surface often leaves the fundamental model degenerate.
            candidates = [m.ravel().astype(bool) for m in (fundamental,homography) if m is not None]
            if not candidates:
                continue
            inlier = max(candidates,key=np.count_nonzero)
            if np.count_nonzero(inlier)<10:
                continue
            edges.extend((np.linalg.norm(a[x]-b[y]), (i,x), (k,y))
                         for (x,y), keep in zip(pairs,inlier) if keep)
    adjacency = set()
    for _, a,b in sorted(edges):
        adjacency.add(frozenset((a,b)))
        left,right = owner.get(a,a),owner.get(b,b)
        if left==right:
            continue
        first,second = tracks.get(left,{a[0]:a}),tracks.get(right,{b[0]:b})
        if first.keys() & second.keys():
            continue
        tracks[left] = {**first,**second}
        tracks.pop(right,None)
        for node in tracks[left].values():
            owner[node] = left
    # Prefer wide supporting tracks over unstable, two-view-only points.
    ranked = []
    for members in tracks.values():
        if len(members)<3:
            continue
        nodes = list(members.values())
        if min(sum(frozenset((a,b)) in adjacency for b in nodes) for a in nodes)<2:
            continue
        ranked.append(members)
    ranked.sort(key=lambda row:-len(row))
    return [(np.array(sorted(t)), np.array([features[i][0][t[i][1]].pt for i in sorted(t)]))
            for t in ranked[:160]]


class TrackProjection:
    """Variable projection: triangulate static points from the current cameras."""
    def __init__(self, tracks):
        self.groups = []
        for count in sorted({len(i) for i,_ in tracks}):
            rows = [(i,p) for i,p in tracks if len(i)==count]
            self.groups.append((np.stack([r[0] for r in rows]),np.stack([r[1] for r in rows])))

    def residual(self, poses, K):
        residual = []
        for ids, uv in self.groups:
            p = K @ np.linalg.inv(poses[ids])[..., :3, :]
            a = (uv[...,None]*p[:,:,2:3] - p[:,:,:2]).reshape(len(ids),-1,4)
            _,_,v = np.linalg.svd(a,full_matrices=False)
            xyzw = v[:,-1,:]
            image = np.einsum('ntij,nj->nti',p,xyzw)
            w = xyzw[:,3,None]
            z = image[:,:,2]
            valid = (z*w>0) & (abs(w)>1e-8) & (abs(z)>1e-8)
            prediction = image[:,:,:2]/np.where(abs(z)>1e-8,z,1e-8)[...,None]
            residual.append(np.where(valid[...,None], prediction-uv, 50.).reshape(-1,2))
        return np.concatenate(residual) if residual else np.empty((0,2))


def supported_tracks(tracks, cameras, k):
    """Reject inconsistent tracks using the nominal model before either fit."""
    accepted = []
    inverse = np.linalg.inv(k)
    for ids, pixels in tracks:
        rays = np.einsum('nij,nj->ni',cameras[ids,:3,:3],np.c_[pixels,np.ones(len(ids))]@inverse.T)
        rays /= np.linalg.norm(rays,axis=1,keepdims=True)
        if np.min(rays@rays.T)>np.cos(np.deg2rad(1.)):
            continue
        delta = TrackProjection([(ids,pixels)]).residual(cameras,k)
        if np.max(np.linalg.norm(delta,axis=1)) < 15.:
            accepted.append((ids,pixels))
    return accepted


def errors(values):
    values = np.asarray(values)
    return dict(mean_px=float(values.mean()),max_px=float(values.max()),count=len(values)) if len(values) else dict(mean_px=None,max_px=None,count=0)


def write_side_overview(folder, label, indices, rows, overlays):
    """Show identical Capture order and field of view before and after fitting."""
    columns = min(3,len(indices))
    width, height = 424, 360
    overview = np.full((((len(indices)+columns-1)//columns)*height+30,columns*width,3),28,np.uint8)
    cv2.putText(overview,f'{label.title()} | Orange: detected Side edges | Cyan: MuJoCo edges',
                (9,20),cv2.FONT_HERSHEY_SIMPLEX,.48,(240,240,240),1,cv2.LINE_AA)
    for tile,(index,overlay) in enumerate(zip(indices,overlays,strict=True)):
        x,y = (tile%columns)*width, (tile//columns)*height+30
        cv2.putText(overview,rows[index]['id'],(x+7,y+17),cv2.FONT_HERSHEY_SIMPLEX,.43,(240,240,240),1,cv2.LINE_AA)
        scale = min((width-12)/overlay.shape[1],(height-25)/overlay.shape[0])
        preview = cv2.resize(overlay,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
        overview[y+23:y+23+preview.shape[0],x+6:x+6+preview.shape[1]] = preview
    cv2.imwrite(str(folder/f'{label}.png'),overview)


def _camera_locked(camera):
    return (camera['pose']['provenance'] in ('calibrated', 'measured')
            or camera.get('calibration_quality', {}).get('state') == 'CALIBRATED')


class MarkerlessFit:
    def __init__(self, scene, root, folder, rows, *, purple_body=False):
        from ..rendering import Renderer, partial_render_scene

        self.scene = copy.deepcopy(scene)
        self.rows = rows
        rig = scene['robot_model']
        if len(rig['joint_names']) != 6 or set(rig['joint_names']) != set(JOINTS) or rig['format']!='urdf':
            raise ValueError('Named SO101 URDF and model-radian observation required')
        self.urdf = local_path(root,rig['path'])
        if sha(self.urdf) != rig['model_sha256']:
            raise ValueError('Nominal URDF changed')
        self.gravity = GravityTorques(self.urdf)
        self.q = np.full((len(rows),2,6),np.nan)
        self.frame_exclusions = []
        for i,row in enumerate(rows):
            samples = row.get('q')
            for j,q in enumerate((samples if samples is not None else (None,None))[:len(SENSORS)]):
                measured = np.asarray(q)
                if measured.shape==(6,) and measured.dtype.kind in 'fiu' and np.isfinite(measured).all():
                    self.q[i,j] = measured
                elif row.get(SENSORS[j]) is not None or (j==0 and row.get('mask') is not None):
                    self.frame_exclusions.append(dict(id=row['id'],sensor=SENSORS[j],reason='missing finite measured q'))
        self.q_available = np.isfinite(self.q).all(axis=-1)
        self.base = frame_world(scene,'robot_base')
        self.base_locked = scene['frames']['robot_base']['transform']['provenance'] in ('calibrated','measured')
        self.cameras = {}
        self.camera_exclusions = {}
        self.parameters = {}
        self.K = {}
        self.rgb = {name:[None]*len(rows) for name in SENSORS}
        self.wrist_link = None
        for name in SENSORS:
            try:
                camera = next(c for c in scene['cameras'] if c['id']==name)
                origin = np.asarray(camera['pose']['value'],float)
                if origin.shape!=(4,4) or not np.isfinite(origin).all():
                    raise ValueError('missing nominal pose')
                frame = camera['frame']
                if (name=='side' and frame!='world') or (name=='wrist' and not frame.startswith('robot_link_')):
                    raise ValueError('unsupported nominal camera frame')
                rectified = 'original_K' in camera
                raw_k,raw_d = (camera['original_K']['value'],camera['original_distortion']['value']) if rectified else (
                    camera['K']['value'],camera['distortion']['value'])
                params = rectification_parameters(raw_k,raw_d,camera['resolution'])
                if rectified:
                    params['newCameraMatrix'] = rectification_parameters(camera['K']['value'],[0.]*5,camera['resolution'])['newCameraMatrix']
                if name=='wrist':
                    self.wrist_link = self.gravity.model.body(frame.removeprefix('robot_link_')).id
            except (KeyError,StopIteration,TypeError,ValueError) as exc:
                self.camera_exclusions[name] = str(exc) or 'nominal camera unavailable'
                continue
            self.cameras[name] = camera
            self.parameters[name] = params
            self.K[name] = np.asarray(params['newCameraMatrix'])
            for i,row in enumerate(rows):
                image = row.get(name)
                if image is None:
                    continue
                if (image.shape!=(params['resolution'][1],params['resolution'][0],3) or image.dtype!=np.uint8):
                    self.frame_exclusions.append(dict(id=row['id'],sensor=name,reason='invalid RGB or resolution'))
                    continue
                self.rgb[name][i] = rectify_rgb(image,params)
        self.side,self.wrist = (np.asarray(self.cameras[n]['pose']['value'],float) if n in self.cameras else None for n in SENSORS)
        if self.side is not None:
            self.side = frame_world(scene, 'world') @ self.side
        self.side_locked = 'side' in self.cameras and _camera_locked(self.cameras['side'])
        self.mount_locked = 'wrist' in self.cameras and _camera_locked(self.cameras['wrist'])
        # Render the actual arm geometry and any existing static occluders.
        prepared,_ = partial_render_scene(scene,visual_only=True)
        if purple_body:
            wrist = self.cameras.get('wrist',{}).get('frame','').removeprefix('robot_link_')
            self.base_parts,self.arm_parts,self.hidden_parts = purple_rig_parts(
                ET.parse(self.urdf).getroot(),prepared['objects'],wrist)
            scene = copy.deepcopy(scene)
            scene['objects'] = [o for o in scene['objects'] if o['id'] not in self.hidden_parts]
            prepared,_ = partial_render_scene(scene,visual_only=True)
        prepared['cameras'] = [copy.deepcopy(camera) for camera in self.cameras.values()]
        for camera in prepared['cameras']:
            camera.update(frame='world', K=value(self.K[camera['id']].tolist(),'derived'),
                          distortion=value([0.]*5,'derived'))
        self.render_scene = prepared
        self.links = {o['id']:self.gravity.model.body(o['link']).id for o in prepared['objects']
                      if o.get('link') and o.get('link_local_pose') is not None}
        self.locals = {o['id']:np.asarray(o['link_local_pose']) for o in prepared['objects'] if o['id'] in self.links}
        prepared['frames']['world']['transform'] = value(np.eye(4).tolist(),'derived')
        has_pixels = any(image is not None for images in self.rgb.values() for image in images)
        has_pixels |= 'side' in self.cameras and any(row.get('mask') is not None for row in rows)
        self.renderer = Renderer(prepared,root,folder/'native') if has_pixels and self.links else None

    def close(self):
        if self.renderer is not None:
            self.renderer.close()

    def poses(self, profile, indices=None):
        base = self.base @ profile.delta_pose(profile.base_delta)
        side = self.side @ profile.delta_pose(profile.side_delta) if self.side is not None else None
        link_poses, wrist_poses, limits = [], [], []
        for i,(q_side,q_wrist) in enumerate(self.q):
            if indices is not None and i not in indices:
                link_poses.append({})
                wrist_poses.append(np.full((4,4),np.nan))
                continue
            robot = {}
            wrist = np.full((4,4),np.nan)
            for j,q in enumerate((q_side,q_wrist)):
                if not np.isfinite(q).all():
                    continue
                tau = self.gravity.evaluate(q,base)
                effective = profile.apply(q,tau)
                bounds = self.gravity.limits
                limits.extend(np.maximum(bounds[:,0]-effective,0)+np.maximum(effective-bounds[:,1],0))
                self.gravity.forward(effective,base)
                if j==0:
                    robot = {key:base @ self.gravity.link_pose(link)
                             for key,link in self.links.items()}
                elif self.wrist_link is not None:
                    wrist = base @ self.gravity.link_pose(self.wrist_link) @ self.wrist @ profile.mount
            link_poses.append(robot)
            wrist_poses.append(wrist)
        return side,link_poses,np.asarray(wrist_poses).reshape(-1,4,4),np.asarray(limits)

    def robot_masks(self, camera, optical_pose, robot):
        view = next(c for c in self.render_scene['cameras'] if c['id']==camera)
        view['pose'] = value(optical_pose.tolist(),'derived')
        for obj in self.render_scene['objects']:
            key = obj['id']
            if key in robot:
                obj.update(frame='world',pose=value((robot[key] @ self.locals[key]).tolist(),'derived'))
        self.renderer.update_scene(self.render_scene)
        labels = self.renderer.visible_silhouettes(camera)
        masks = {key:labels[key] for key in self.links}
        return np.logical_or.reduce(list(masks.values())),masks

    def render_side(self, side, robot, *, depth=False, selection=None):
        union,masks = self.robot_masks('side',side,robot)
        if selection is not None:
            masks = {key:mask for key,mask in masks.items() if key in selection}
            union = np.logical_or.reduce(list(masks.values())) if masks else np.zeros_like(union)
        return union,masks,self.renderer.depth('side') if depth and union.any() else None

    def correspondences(self, side, robot, masks, indices, *, selection=None, bidirectional=False,
                        observed_edges=None):
        """Freeze render correspondences for one differentiable ICP iteration."""
        result = []
        K = self.K['side']
        for i in indices:
            observed, seen = _edges_with_tree(masks[i]) if observed_edges is None else observed_edges[i]
            visible,labels,depth = self.render_side(side,robot[i],depth=True,selection=selection)
            contour = edge_points(visible)
            if not len(observed) or not len(contour):
                continue
            samples = []
            for key, label in labels.items():
                # Canny is sometimes on the background side of a boundary.
                boundary = contour[label[contour[:,1],contour[:,0]]]
                if len(boundary)<3:
                    continue
                sampled = boundary[::max(1,len(boundary)//55)]
                optical = (np.c_[sampled,np.ones(len(sampled))] @ np.linalg.inv(K).T)
                optical *= depth[sampled[:,1],sampled[:,0],None]
                good = np.isfinite(optical).all(axis=1) & (optical[:,2]>0)
                if not np.any(good):
                    continue
                rgb_world = optical[good] @ side[:3,:3].T + side[:3,3]
                pose = robot[i][key]
                link_point = (rgb_world-pose[:3,3])@pose[:3,:3]
                _, owners = seen.query(sampled[good])
                result.append((i,key,link_point,observed[owners]))
                samples.append((key,sampled[good],link_point))
            if bidirectional and samples:
                points = np.concatenate([pixels for _,pixels,_ in samples])
                reverse = observed[::max(1,len(observed)//200)]
                _,owners = cKDTree(points).query(reverse)
                start = 0
                for key,pixels,local in samples:
                    stop = start+len(pixels)
                    use = (owners>=start) & (owners<stop)
                    if use.any():
                        result.append((i,key,local[owners[use]-start],reverse[use]))
                    start = stop
        return result

    def score(self, pose, masks, indices, tracks, *, folder=None, label='', preview=(), preview_split='holdout'):
        side,robot,wrist,limits = pose
        distance, ious, missing = [], [], 0
        overlays = []
        for i in sorted(set(indices)|set(preview)):
            union,_,_ = self.render_side(side,robot[i])
            expected = edge_points(union)
            observed = edge_points(masks[i]) if masks[i] is not None else np.empty((0,2),int)
            if i in indices:
                if len(expected) and len(observed):
                    distance.extend(edge_distance(union.shape,observed)[expected[:,1],expected[:,0]])
                    distance.extend(edge_distance(union.shape,expected)[observed[:,1],observed[:,0]])
                else:
                    missing += 1
                denominator = np.count_nonzero(union|masks[i])
                if denominator:
                    ious.append(float(np.count_nonzero(union&masks[i])/denominator))
            if folder is not None and i in preview:
                image = self.rgb['side'][i]
                overlay = image.copy() if image is not None else cv2.cvtColor(masks[i].astype(np.uint8)*120,cv2.COLOR_GRAY2RGB)
                for points,color in ((observed,(255,193,55)),(expected,(50,235,250))):
                    overlay[points[:,1],points[:,0]] = color
                bgr = cv2.cvtColor(overlay,cv2.COLOR_RGB2BGR)
                cv2.imwrite(str(folder/f'{i:03d}-{label}.png'),bgr)
                overlays.append((i,bgr))
        if overlays:
            ids,images = zip(*overlays)
            write_side_overview(folder,f'{preview_split}-{label}',ids,self.rows,images)
        residual = tracks.residual(wrist,self.K.get('wrist'))
        return dict(side=errors(distance),iou=float(np.mean(ious)) if ious else None, missing_side=missing,
                    wrist=errors(np.linalg.norm(residual,axis=1)), limit_violation_rad=float(max(limits,default=0.)))


def split_poses(rows):
    count = len(rows)
    if count < 2:
        return list(range(count)),[]
    wanted = min(count-1,max(3,round(count*.2))) if count>=6 else 1
    groups = {}
    for i,row in enumerate(rows):
        groups.setdefault(row['group'],[]).append(i)
    # Wrist triangulation needs three views of one unchanged layout in each split.
    eligible = sorted(groups.values(), key=lambda g:-len(g))
    for reserve in (3,1):
        held = []
        for members in eligible:
            n = min(wanted-len(held),len(members)-reserve)
            if n > 0:
                chosen = (np.linspace(1,len(members)-2,n) if reserve==3
                          else np.linspace(0,len(members)-1,n+1)[1:])
                held.extend(members[i] for i in chosen.round().astype(int))
            if len(held)==wanted:
                break
        if len(held)==wanted and (reserve==1 or max(sum(i in held for i in g) for g in eligible)>=3):
            break
    if len(held)<wanted:
        remaining = [i for i in range(count) if i not in held]
        held.extend(remaining[-(wanted-len(held)):])
    return sorted(set(range(count))-set(held)),sorted(held)


def fit_markerless(scene, root, folder, rows, *, anchors=(), outer_iterations=4, diagnostic_only=False,
                   automatic_diagnostics=False, recorded_split=None, offset_seed=None):
    """Fit static-layout views. Recorded sessions keep their fixed chronological split."""
    root,folder = Path(root),Path(folder)
    if type(outer_iterations) is not int or not 1 <= outer_iterations <= 12:
        raise ValueError('outer_iterations must be between 1 and 12')
    folder.mkdir(parents=True,exist_ok=True)
    recording = recorded_split is not None
    train,held = recorded_split if recording else split_poses(rows)
    groups = [row['group'] for row in rows]
    fitter = MarkerlessFit(scene,root,folder,rows)
    try:
        identity = EffectiveJointCalibration()
        nominal = fitter.poses(identity)
        prior, supplied, wrist_exclusions = [None]*len(rows), [None]*len(rows), [None]*len(rows)
        side_views, wrist_views = [], []
        for i,row in enumerate(rows):
            if fitter.renderer is not None and fitter.side is not None and fitter.q_available[i,0]:
                mask = row.get('mask')
                if mask is not None:
                    if mask.shape==tuple(reversed(fitter.parameters['side']['resolution'])):
                        supplied[i] = rectify_rgb((mask!=0).astype(np.uint8),fitter.parameters['side'],nearest=True)>0
                    else:
                        fitter.frame_exclusions.append(dict(id=row['id'],sensor='side',reason='invalid supplied mask grid'))
                if fitter.rgb['side'][i] is not None or supplied[i] is not None:
                    side_views.append(i)
                    prior[i] = fitter.render_side(nominal[0],nominal[1][i])[0]
            image = fitter.rgb['wrist'][i]
            if image is None or not fitter.q_available[i,1]:
                continue
            wrist_views.append(i)
            exclusion = row.get('wrist_robot_mask')
            if exclusion is None or exclusion.shape!=image.shape[:2]:
                exclusion = np.zeros(image.shape[:2],bool)
                if fitter.renderer is not None:
                    fitter.gravity.forward(fitter.q[i,1],fitter.base)
                    robot = {key:fitter.base @ fitter.gravity.link_pose(link) for key,link in fitter.links.items()}
                    exclusion = fitter.robot_masks('wrist',nominal[2][i],robot)[0]
                    exclusion = cv2.dilate(exclusion.astype(np.uint8),np.ones((15,15),np.uint8))
            wrist_exclusions[i] = exclusion.astype(bool)

        landmarks = []
        ids = {row['id']:i for i,row in enumerate(rows)}
        for anchor in anchors:
            if not isinstance(anchor,dict):
                fitter.frame_exclusions.append(dict(reason='unusable static anchor'))
                continue
            capture,name = anchor.get('capture'),anchor.get('camera','side')
            index = ids.get(capture)
            xyz = np.asarray(anchor.get('world_m'))
            uv = np.asarray(anchor.get('uv_px'))
            if (index is None or name not in fitter.K or (name=='wrist' and not fitter.q_available[index,1])
                    or xyz.shape!=(3,) or uv.shape!=(2,) or xyz.dtype.kind not in 'fiu'
                    or uv.dtype.kind not in 'fiu' or not np.isfinite(xyz).all() or not np.isfinite(uv).all()):
                fitter.frame_exclusions.append(dict(id=capture,sensor=name,reason='unusable static anchor'))
                continue
            landmarks.append((index,name,xyz,rectify_points([uv],fitter.parameters[name])[0]))

        def observations(train,held):
            masks = side_masks(fitter.rgb['side'],groups,prior,supplied,train) if automatic_diagnostics else supplied
            counts = [len(edge_points(mask)) if mask is not None else 0 for mask in masks]
            side_fit,side_check = [[i for i in ids if i in side_views and counts[i] > (0 if supplied[i] is not None else 20)]
                                   for ids in (train,held)]
            proposals = [wrist_tracks(fitter.rgb['wrist'],groups,[i for i in ids if i in wrist_views],wrist_exclusions)
                         if automatic_diagnostics and len(wrist_views)>=3 else [] for ids in (train,held)]
            fit_tracks,check_tracks = [supported_tracks(tracks,nominal[2],fitter.K['wrist']) if tracks else []
                                       for tracks in proposals]
            fit_anchors,check_anchors = [[a for a in landmarks if a[0] in ids] for ids in (train,held)]
            return masks,counts,side_fit,side_check,proposals,fit_tracks,check_tracks,fit_anchors,check_anchors

        (masks,counts,train_side,holdout_side,proposals,train_tracks,holdout_tracks,
         train_anchors,holdout_anchors) = observations(train,held)
        # Recover usable evidence split across provisional train/holdout.
        # Move its source frames to train before generating holdout metrics.
        needed = set()
        if not recording and not train_side and holdout_side:
            needed.add(holdout_side[0])
        if not recording and not train_anchors and holdout_anchors:
            needed.add(holdout_anchors[0][0])
        if not recording and automatic_diagnostics and held and not train_tracks and len(wrist_views)>=3:
            tracks = holdout_tracks or supported_tracks(
                wrist_tracks(fitter.rgb['wrist'],groups,wrist_views,wrist_exclusions),nominal[2],fitter.K['wrist'])
            if tracks:
                needed.update(int(i) for i in tracks[0][0])
        if needed:
            train,held = sorted(set(train)|needed),[i for i in held if i not in needed]
            (masks,counts,train_side,holdout_side,proposals,train_tracks,holdout_tracks,
             train_anchors,holdout_anchors) = observations(train,held)
        # Sparse sets can have all usable evidence on one side of the split.
        # Use it for fitting and report that an independent check is unavailable.
        if not recording and held and not (train_side or train_tracks or train_anchors):
            all_frames = sorted(train+held)
            trial = observations(all_frames,[])
            if trial[2] or trial[5] or trial[7]:
                train,held = all_frames,[]
                (masks,counts,train_side,holdout_side,proposals,train_tracks,holdout_tracks,
                 train_anchors,holdout_anchors) = trial

        train_projector,holdout_projector = TrackProjection(train_tracks),TrackProjection(holdout_tracks)
        mount_frozen = not train_tracks or fitter.mount_locked
        training_counts = dict(side=len(train_side),wrist=len(train_tracks),anchors=len(train_anchors))
        holdout_counts = dict(side=len(holdout_side),wrist=len(holdout_tracks),anchors=len(holdout_anchors))
        signals = {name:dict(used=bool(count),train_count=count,holdout_count=holdout_counts[name],
                             reason=None if count else 'no usable training observations')
                   for name,count in training_counts.items()}
        if train_side:
            mode = 'side_wrist' if train_tracks else 'side_only'
        else:
            mode = 'wrist_only' if train_tracks else ('anchors_only' if train_anchors else 'nominal_only')
        preview = [i for i in held if i in side_views]
        preview_split = 'holdout'
        if not preview:
            preview = [i for i in train if i in side_views]
            preview_split = 'training'

        # When Side and Base are both free a World anchor is needed to separate
        # them. The nominal Base fixes that ambiguity, as does its nominal yaw.
        wrist_anchors = any(name=='wrist' for _,name,_,_ in train_anchors)
        side_anchors = any(name=='side' for _,name,_,_ in train_anchors)
        arm_observed = bool(train_side or train_tracks or wrist_anchors)
        fit_base = (not recording and not fitter.base_locked and arm_observed
                    and bool(wrist_anchors or (train_side and (fitter.side_locked or side_anchors))))
        flexible, rigid = [], []
        if arm_observed:
            flexible = [('offset_rad',i,.15) for i in range(5)]
        if arm_observed and not recording:
            flexible += [('scale',i,.05) for i in range(5)]
            train_q = fitter.q[train][fitter.q_available[train]]
            peak = np.max(np.abs([fitter.gravity.evaluate(q,fitter.base) for q in train_q]),axis=0)
            flexible += [('sag_rad_per_nm',i,min(.5,.12/max(.01,peak[i]))) for i in (1,2,3)]
        if not mount_frozen:
            rigid += [('mount_translation_m',i,.005) for i in range(3)]
            rigid += [('mount_rotation_rad',i,np.deg2rad(3)) for i in range(3)]
        if fit_base:
            rigid += [('base_delta',i,.04 if i<3 else .12) for i in range(5)]
        if not fitter.side_locked and (train_side or side_anchors):
            rigid += [('side_delta',i,.08 if i<3 else .17) for i in range(6)]
        parameters = rigid+flexible
        prior_strength = .18
        x = np.zeros(len(parameters))

        def profile(vector):
            fields = {}
            for total,(name,i,bound) in zip(vector,parameters,strict=True):
                values = fields.setdefault(name,list(getattr(identity,name)))
                values[i] += total*bound
            return replace(identity,**fields)

        def project(camera, world, K):
            optical = (world-camera[:3,3]) @ camera[:3,:3]
            return optical[:,:2]*(K.diagonal()[:2]/np.maximum(optical[:,2:3],1e-5)) + K[:2,2]

        def anchor_errors(pose, anchors):
            side,_,wrist,_ = pose
            return np.asarray([project(side if name=='side' else wrist[i],world[None],fitter.K[name])[0]-uv
                               for i,name,world,uv in anchors]).reshape(-1,2)

        # Holdout limit residuals must not influence the optimizer either.
        fitting_indices = frozenset(train) if recording else None

        def train_score(vector):
            pose = fitter.poses(profile(vector), indices=fitting_indices)
            score = fitter.score(pose,masks,train_side,train_projector)
            loss = 1000*score['limit_violation_rad']
            if train_side:
                side = score['side']['mean_px']
                loss += (side if side is not None else 50.) + 8*(1-(score['iou'] or 0.)) + 5*score['missing_side']
            if train_tracks:
                loss += .8*score['wrist']['mean_px']
            if train_anchors:
                loss += float(np.linalg.norm(anchor_errors(pose,train_anchors),axis=1).mean())
            if not (train_side and train_tracks):
                loss += prior_strength**2*float(vector@vector)
            return loss

        current = train_score(x)
        stages = []
        ranks = camera_ranks = None
        cameras = list(range(len(rigid)))
        if recording and offset_seed is not None and flexible:
            # CLI pixel labels suggest a joint-only starting point. Never use
            # that suggestion for nominal renders, camera priors or validation.
            seed = x.copy()
            seed[len(rigid):] = offset_seed / .15
            objective = train_score(seed)
            improves = objective < current
            stages.append(dict(stage='offset_seed', train_objective_before=current,
                               trial_objective=objective, accepted=bool(improves)))
            if improves:
                current, x = objective, seed
        if recording:
            # Solve the arm against the initial rig first. Freeze its offsets when
            # refining the two shared camera poses to avoid gauge compensation.
            phases = [('joint_offsets',list(range(len(rigid),len(parameters))),outer_iterations)]
            # Side edges and Wrist reprojection have disjoint camera parameters.
            # Measure each rig's observability in its own residual scale.
            for role in SENSORS:
                free = [i for i, (field, _, _) in enumerate(rigid) if (field == 'side_delta') == (role == 'side')]
                phases.append((role, free, outer_iterations))
        else:
            phases = [('rigid',cameras,max(1,outer_iterations//2)),
                      ('joint_and_sag',list(range(len(parameters))) if flexible else [],outer_iterations)]
        for name,free,budget in phases:
            for iteration in range(budget if free else 0):
                fitted = fitter.poses(profile(x), indices=fitting_indices)
                correspondences = fitter.correspondences(*fitted[:2],masks,train_side) if train_side else []
                if not (correspondences or train_tracks or train_anchors):
                    break

                def residual(candidate, *, with_prior=True):
                    vector = x.copy()
                    vector[free] = candidate
                    pose = fitter.poses(profile(vector), indices=fitting_indices)
                    side,robot,wrist,limits = pose
                    terms = []
                    if correspondences and name != 'wrist':
                        edges = np.concatenate([project(side,local@robot[i][key][:3,:3].T + robot[i][key][:3,3],fitter.K['side'])-uv
                                                for i,key,local,uv in correspondences])
                        terms.append(edges.ravel()/np.sqrt(len(edges)))
                    if train_tracks and name != 'side':
                        wrist_errors = train_projector.residual(wrist,fitter.K['wrist'])
                        terms.append(.8*wrist_errors.ravel()/np.sqrt(len(wrist_errors)))
                    if train_anchors:
                        terms.append(anchor_errors(pose,train_anchors).ravel()/np.sqrt(len(train_anchors)))
                    if with_prior:
                        terms.extend((prior_strength*vector[free],1000*limits))
                    return np.concatenate(terms)

                low,high = np.maximum(-1,x[free]-.65),np.minimum(1,x[free]+.65)
                solution = least_squares(residual,x[free],bounds=(low,high),diff_step=1e-3,
                                         loss='soft_l1',f_scale=.5,max_nfev=15,ftol=1e-3)
                proposed = x.copy()
                proposed[free] = solution.x
                trials = [(train_score(trial),trial) for trial in (proposed,(x+proposed)*.5)]
                score,accepted = min(trials,key=lambda t:t[0])
                rows_data = len(residual(solution.x,with_prior=False))
                singular = np.linalg.svd(solution.jac[:rows_data],compute_uv=False)
                rank = dict(parameter_count=len(free),relative_singular_values=(singular/max(singular[0],1e-12)).tolist(),
                            effective_rank=int(np.count_nonzero(singular>singular[0]*.002)))
                if name in SENSORS:
                    camera_ranks = {**(camera_ranks or {}), name:rank}
                else:
                    ranks = rank
                accepted_step = score < current and (not recording or rank['effective_rank'] == len(free))
                stages.append(dict(stage=name,iteration=iteration,train_objective_before=current,
                                   trial_objective=score,accepted=bool(accepted_step)))
                if not accepted_step:
                    break
                current,x = score,accepted
        corrected = fitter.poses(profile(x))
        baseline,after = [fitter.score(pose,masks,holdout_side,holdout_projector,folder=folder,label=label,
                                       preview=preview,preview_split=preview_split)
                          for pose,label in ((nominal,'before'),(corrected,'after'))]
        limits_ok = max(corrected[3],default=0.)<1e-7
        thresholds = dict(side_max_px=2.,wrist_max_px=1.5)
        side_passed, wrist_passed = _camera_checks(baseline, after)
        validation_ok = bool(not diagnostic_only and train_side and len(train_tracks)>=4 and len(holdout_side)>=3
                             and side_passed and wrist_passed and limits_ok)
        state = ('ESTIMATED' if any(stage['accepted'] for stage in stages) else
                 'UNCHANGED' if any(training_counts.values()) else 'NO_USABLE_EVIDENCE')
        final = replace(profile(x),review_ready=validation_ok)
        report = dict(status='REVIEW_READY' if validation_ok else 'NEEDS_REVIEW', fit_status=state, mode=mode,
                      signals=signals, before=baseline, after=after, train=[rows[i]['id'] for i in train],
                      holdout=[rows[i]['id'] for i in held], train_indices=train, holdout_indices=held,
                      train_tracks=len(train_tracks), holdout_tracks=len(holdout_tracks),
                      wrist_tracks_count=len(train_tracks)+len(holdout_tracks),
                      wrist_track_proposals=[len(t) for t in proposals],
                      wrist_visible_fraction=[float(np.mean(~mask)) if mask is not None else None for mask in wrist_exclusions],
                      delta_T_mount_frozen=mount_frozen, side_locked=fitter.side_locked, mount_locked=fitter.mount_locked,
                      base_fixed=not fit_base, edge_sample_counts=counts, valid_side_train=len(train_side),
                      valid_side_holdout=len(holdout_side),
                      insufficient_side_edges=[rows[i]['id'] for i in side_views if counts[i]<=20],
                      frame_exclusions=fitter.frame_exclusions, camera_exclusions=fitter.camera_exclusions,
                      review_thresholds=thresholds,
                      side_holdout_passed=bool(side_passed) if holdout_side else None,
                      wrist_holdout_passed=bool(wrist_passed) if holdout_tracks else None,
                      observability=ranks, stages=stages, all_poses_in_limits=bool(limits_ok),
                      anchors_before=errors(np.linalg.norm(anchor_errors(nominal,holdout_anchors),axis=1)),
                      anchors_after=errors(np.linalg.norm(anchor_errors(corrected,holdout_anchors),axis=1)),
                      gravity_model='URDF inertials and qfrc_bias at measured q, zero velocity',
                      metric_ee='NOT_MEASURED',pixel_grid=fitter.parameters,
                      overlays=dict(split=preview_split,before=f'{preview_split}-before.png',after=f'{preview_split}-after.png')
                      if preview else None)
        if recording:
            from scene_contract.effective_calibration import _gravity_identity, _kinematics_identity
            report.update(camera_observability=camera_ranks, gravity_identity=_gravity_identity(fitter.gravity),
                          kinematics_identity=_kinematics_identity(fitter.gravity))
            if issue := recording_issue(final, report):
                final = replace(final, review_ready=False)
                report.update(status='NEEDS_REVIEW', reason=issue)
        if diagnostic_only:
            report['reason'] = 'Capture quality flags were bypassed for diagnosis'
        if not recording:
            final.save(folder/'effective_calibration.json')
            write(folder/'report.json',report,json_format=True)
        return final,report
    finally:
        fitter.close()



def _edges_with_tree(mask):
    points = edge_points(mask)
    return points, cKDTree(points) if len(points) else None


def silhouette_metrics(predicted, observed, *, observed_edges=None):
    """Report raw edge errors separately from the clipped fitting objective."""
    from itertools import repeat

    distances, overlaps = [], []
    views = zip(predicted, observed, strict=True)
    prepared = zip(views, observed_edges, strict=True) if observed_edges is not None else zip(views, repeat(None))
    for (actual,target), cached in prepared:
        b,tree = _edges_with_tree(target) if cached is None else cached
        a=edge_points(actual)
        if len(a) and len(b):
            distances.extend((tree.query(a)[0],cKDTree(a).query(b)[0]))
        elif actual.any() or target.any():
            distances.append(np.full(max(1,len(a)+len(b)),np.hypot(*actual.shape)))
        union = np.count_nonzero(actual|target)
        if union:
            overlaps.append(np.count_nonzero(actual&target)/union)
    distance = np.concatenate(distances) if distances else np.empty(0)
    clipped = np.minimum(distance,25.)
    huber = np.where(clipped<=5.,clipped**2/10.,clipped-2.5)
    return dict(side=errors(distance),iou=float(np.mean(overlaps)) if overlaps else None,
                chamfer_huber_25px=float(huber.mean()) if len(huber) else None)


def silhouette_loss(metrics):
    edge = metrics['chamfer_huber_25px']
    return edge + 10.*(1.-metrics['iou']) if edge is not None else 35.


def purple_diagnostics(folder, fitter, rows, indices, observed, nominal, stage1, stage2):
    if not indices:
        return
    panels = {key:[] for key in ('mask-debug','initial','stage1','stage2')}
    comparison = []
    for i,purple,start,first,last in zip(indices,observed,nominal,stage1,stage2,strict=True):
        rgb = fitter.rgb['side'][i]
        real_mask = np.zeros_like(rgb)
        real_mask[purple] = (170,71,235)
        sim_mask = np.zeros_like(rgb)
        sim_mask[last] = (46,205,232)
        panels['mask-debug'].append(cv2.cvtColor(np.hstack((real_mask,sim_mask)),cv2.COLOR_RGB2BGR))
        overlays = []
        for key,mask in (('initial',start),('stage1',first),('stage2',last)):
            blended = rgb.copy()
            blended[mask] = np.rint(.61*rgb[mask]+.39*np.array([47,227,243])).astype(np.uint8)
            edge = edge_points(mask)
            blended[edge[:,1],edge[:,0]] = (48,238,251)
            rendered = cv2.cvtColor(blended,cv2.COLOR_RGB2BGR)
            panels[key].append(rendered)
            overlays.append(rendered)
        comparison.append(np.hstack((cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR),*overlays)))

    def sheet(name, images, captions):
        block_width = images[0].shape[1]//len(captions)
        image_height = round(block_width*images[0].shape[0]*len(captions)/images[0].shape[1])
        row_height = image_height+28
        total_width = block_width*len(captions)
        canvas = np.full((37+row_height*len(images),total_width,3),26,np.uint8)
        for j,caption in enumerate(captions):
            cv2.putText(canvas,caption,(j*block_width+8,24),cv2.FONT_HERSHEY_SIMPLEX,.58,(239,239,239),1,cv2.LINE_AA)
        for j,(i,image) in enumerate(zip(indices,images,strict=True)):
            y = 37+j*row_height
            cv2.putText(canvas,rows[i]['id'],(8,y+17),cv2.FONT_HERSHEY_SIMPLEX,.46,(220,220,220),1,cv2.LINE_AA)
            canvas[y+24:y+24+image_height] = cv2.resize(image,(total_width,image_height),interpolation=cv2.INTER_AREA)
        if not cv2.imwrite(str(folder/name),canvas):
            raise OSError('Could not write calibration image '+name)

    sheet('mask-debug.png',panels['mask-debug'],('Real purple body','Sim purple links'))
    sheet('real-sim-overlay.png',comparison,('Real Side','Nominal on Real','Stage 1 | rigid on Real','Stage 2 | joints on Real'))
    sheet('holdout-before.png',panels['initial'],('Nominal Sim on Real Side',))
    sheet('holdout-after.png',panels['stage2'],('Stage 2 on Real Side',))


def silhouette_improves(reference, trial):
    """Guard the individual training metrics as well as the combined objective."""
    return (reference['iou'] is not None and trial['iou'] is not None
            and trial['iou'] >= reference['iou']
            and trial['side']['mean_px'] <= reference['side']['mean_px']
            and trial['side']['max_px'] <= reference['side']['max_px']
            and silhouette_loss(trial) < silhouette_loss(reference))


def fit_base_first(scene, root, folder, rows, *, anchors=(), optimize_camera=False,
                   outer_iterations=4):
    """Fit rigid pose then joint corrections to the same visible purple body."""
    if type(outer_iterations) is not int or not 1<=outer_iterations<=12:
        raise ValueError('outer_iterations must be between 1 and 12')
    fitter = MarkerlessFit(scene,root,folder,rows,purple_body=True)
    try:
        initial = EffectiveJointCalibration()
        side,nominal,_,_ = fitter.poses(initial)
        body_parts = fitter.base_parts|fitter.arm_parts
        good = [i for i,image in enumerate(fitter.rgb['side']) if image is not None
                and fitter.q_available[i,0] and fitter.renderer is not None and body_parts]
        masks = {}
        for i in good:
            seed = fitter.render_side(side,nominal[i],selection=body_parts)[0]
            masks[i] = purple_body_mask(fitter.rgb['side'][i],seed)
        observed_edges = {i: _edges_with_tree(mask) for i, mask in masks.items()}
        indices = [i for i in good if len(observed_edges[i][0])>20]
        train,held = split_poses([rows[i] for i in indices])
        train,held = [[indices[j] for j in split] for split in (train,held)]

        def render_masks(pose, split):
            camera,robot = pose[:2]
            return [fitter.render_side(camera,robot[i],selection=body_parts)[0] for i in split]

        def measure(pose, split):
            return silhouette_metrics(render_masks(pose,split),[masks[i] for i in split],
                                      observed_edges=[observed_edges[i] for i in split])

        steps = []
        baseline_limit = max(fitter.poses(initial,train)[3],default=0.)
        def optimize(profile_for, dimensions, stage):
            # Both the coarse probes and ICP proposals are scored on fresh
            # full-body renders of every training pose on the rectified grid.
            x = np.zeros(dimensions)
            current = measure(fitter.poses(profile_for(x),train),train)
            current_cost = silhouette_loss(current)

            def consider(y):
                nonlocal x,current,current_cost
                pose = fitter.poses(profile_for(y),train)
                metrics = measure(pose,train)
                cost = silhouette_loss(metrics)+.13*float(y@y)
                if (cost < current_cost and silhouette_improves(current,metrics)
                        and max(pose[3],default=0.)<=baseline_limit+1e-9):
                    x,current,current_cost = y,metrics,cost

            for step in (.25,.125,.0625):
                for axis in range(dimensions):
                    origin = x.copy()
                    for sign in (-1,1):
                        y = origin.copy()
                        y[axis] = np.clip(y[axis]+sign*step,-1.,1.)
                        consider(y)
            for iteration in range(outer_iterations):
                camera,robot,*_ = fitter.poses(profile_for(x),train)
                matches = fitter.correspondences(camera,robot,masks,train,selection=body_parts,bidirectional=True,
                                                 observed_edges=observed_edges)
                if not matches:
                    break

                def residual(y):
                    cam,links,_,limits = fitter.poses(profile_for(y),train)
                    displacement = np.concatenate([
                        project_pixels(cam,local@links[i][key][:3,:3].T + links[i][key][:3,3],
                                       fitter.K['side'])-uv for i,key,local,uv in matches])
                    distance = np.linalg.norm(displacement,axis=1)
                    displacement *= (25./np.maximum(25.,distance))[:,None]
                    return np.r_[displacement.ravel(),np.sqrt(len(distance))*.4*y,1000.*limits]

                solved = least_squares(residual,x,bounds=(np.maximum(-1,x-.5),np.minimum(1,x+.5)),
                                       loss='huber',f_scale=5.,max_nfev=18)
                origin = x.copy()
                for fraction in (1.,.5,.25,.125):
                    consider(origin+fraction*(solved.x-origin))
                if np.array_equal(x,origin):
                    break
            steps.append(dict(stage=stage,scaled_parameters=x.tolist(),train_metrics=current))
            return profile_for(x)

        rigid = initial
        camera_status = 'FIXED_NOMINAL'
        anchor_report = None
        if optimize_camera and not fitter.side_locked and side is not None and train:
            pairs = [(a['world_m'],a['uv_px']) for a in anchors
                     if a.get('camera','side')=='side' and a.get('capture') in {rows[i]['id'] for i in train}]
            if len(pairs)>=4:
                points,pixels = (np.asarray(v,float) for v in zip(*pairs))
                if (points.shape!=(len(pairs),3) or pixels.shape!=(len(pairs),2)
                        or not np.isfinite(points).all() or not np.isfinite(pixels).all()):
                    raise ValueError('Invalid static workspace anchors')
                if np.linalg.matrix_rank(points-points.mean(axis=0))>=2:
                    pixels = rectify_points(pixels,fitter.parameters['side'])
                    bounds = np.array([.012]*3+[np.deg2rad(2.)]*3)

                    def residual(x):
                        camera = side@initial.delta_pose(x*bounds)
                        return (project_pixels(camera,points,fitter.K['side'])-pixels).ravel()

                    result = least_squares(residual,np.zeros(6),bounds=(-1.,1.),loss='huber',f_scale=2.)
                    candidate = replace(rigid,side_delta=tuple(result.x*bounds))
                    anchor_report = dict(count=len(points),before=errors(np.linalg.norm(residual(np.zeros(6)).reshape(-1,2),axis=1)),
                        proposed=errors(np.linalg.norm(residual(result.x).reshape(-1,2),axis=1)))
                    if (anchor_report['proposed']['mean_px']<anchor_report['before']['mean_px']
                            and silhouette_improves(measure((side,nominal),train),measure(fitter.poses(candidate,train),train))):
                        rigid,camera_status = candidate,'ADJUSTED_WITH_STATIC_ANCHORS'
            if camera_status=='FIXED_NOMINAL':
                camera_status = 'FIXED_NO_SUPPORTED_IMPROVEMENT'
        if fitter.side_locked:
            camera_status = 'FIXED_PROTECTED'
        if train and not fitter.base_locked:
            basis = rigid
            def rigid_parameters(x):
                return replace(basis,base_delta=tuple(x*np.array([.04]*3+[.12]*3)))
            rigid = optimize(rigid_parameters,6,'rigid')
        frozen_base = fitter.base @ rigid.delta_pose(rigid.base_delta)
        arm_profile = rigid
        if train and fitter.arm_parts:
            peak = np.max(np.abs([fitter.gravity.evaluate(fitter.q[i,0],frozen_base) for i in train]),axis=0)
            spans = np.r_[[.15]*5,[.05]*5,np.minimum(.5,.12/np.maximum(.01,peak[1:4]))]

            def arm_parameters(x):
                scaled = x*spans
                return replace(rigid,offset_rad=tuple(scaled[:5]),scale=tuple(1.+scaled[5:10]),
                               sag_rad_per_nm=(0.,*scaled[10:],0.))

            arm_profile = optimize(arm_parameters,13,'joints')

        poses = {'initial':(side,nominal),'stage1':fitter.poses(rigid),'stage2':fitter.poses(arm_profile)}
        locked,after = poses['stage1'],poses['stage2']
        preview = held or train[:3]
        purple_diagnostics(folder,fitter,rows,preview,[masks[i] for i in preview],
                           *(render_masks(pose,preview) for pose in poses.values()))
        report = dict(status='NEEDS_REVIEW',mode='purple_base_first',
                      train=[rows[i]['id'] for i in train],holdout=[rows[i]['id'] for i in held],
                      base_parts=sorted(fitter.base_parts),arm_parts=sorted(fitter.arm_parts),
                      excluded_camera_parts=sorted(fitter.hidden_parts),camera_status=camera_status,
                      static_anchor_check=anchor_report,fit_target='whole_purple_body',base_locked_by_provenance=fitter.base_locked,
                      T_world_base=frozen_base.tolist(),T_world_side=locked[0].tolist() if side is not None else None,
                      base_camera_frozen_in_stage2=bool(rigid.base_delta==arm_profile.base_delta and rigid.side_delta==arm_profile.side_delta),
                      stage1_used_measured_q=True,
                      train_metrics={name:measure(pose,train) for name,pose in poses.items()},
                      holdout_metrics={name:measure(pose,held) for name,pose in poses.items()},
                      fit_steps=steps,delta_q0_rad=list(arm_profile.offset_rad),scale=list(arm_profile.scale),
                      K_sag_rad_per_nm=list(arm_profile.sag_rad_per_nm),joint_names=list(JOINTS[:5]),
                      limit_violation_rad=float(max(after[3],default=0.)),wrist_mount_frozen=True,
                      excluded_side=[rows[i]['id'] for i in range(len(rows)) if i not in indices],
                      diagnostic_split='holdout' if held else 'training' if preview else None,
                      pixel_grid=fitter.parameters)
        # Evaluate the two frozen proposals once. A holdout veto never feeds
        # back into the optimizer. Preserve the proposed transforms for review.
        effective = initial
        effective_stage = 'initial'
        validation = {}
        for stage,previous,proposed,prior in (('stage1','initial',rigid,initial),
                                               ('stage2','stage1',arm_profile,rigid)):
            if proposed==prior:
                validation[stage] = 'UNCHANGED'
                continue
            if previous=='stage1' and validation[previous]=='REJECTED_HOLDOUT':
                validation[stage] = 'PARENT_REJECTED'
                continue
            scores = report['holdout_metrics']
            if held and not silhouette_improves(scores[previous],scores[stage]):
                validation[stage] = 'REJECTED_HOLDOUT'
                continue
            validation[stage] = 'PASSED_HOLDOUT' if held else 'TRAIN_ONLY'
            effective,effective_stage = proposed,stage
        report.update(stage_validation=validation,effective_stage=effective_stage)
        rigid.save(folder/'stage1_calibration.json')
        if arm_profile!=effective:
            arm_profile.save(folder/'stage2_trial.json')
        effective.save(folder/'effective_calibration.json')
        write(folder/'report.json',report,json_format=True)
        return effective,report
    finally:
        fitter.close()


def project_pixels(camera, points, K):
    optical = (points-camera[:3,3])@camera[:3,:3]
    return optical[:,:2]*(K.diagonal()[:2]/np.maximum(optical[:,2:3],1e-5))+K[:2,2]

def capture_rows(project, scene, sessions, *, include_flagged=False, masks=None):
    """Build pose pairs with the original per-camera q and sealed source hashes."""
    from PIL import Image
    from ..capture import load_session

    rows, excluded = [], []
    masks = masks or {}
    model = scene['robot_model']
    binding = model.get('capture_kinematics',{})
    expected_urdf = binding.get('source_model_sha256',model['model_sha256'])
    expected_mapping = binding.get('mapping_sha256',model['mapping']['sha256'])
    for session in sessions:
        directory = local_path(project.root,'input/captures/'+session)
        folders = sorted(directory.glob('*/capture_manifest.yaml'))
        if not folders:
            excluded.append(dict(id=session,reason='no sealed captures'))
        for path in folders:
            capture_id = f'{session}/{path.parent.name}'
            try:
                m,samples,_ = load_session(path.parent)
            except (OSError,KeyError,TypeError,ValueError) as exc:
                excluded.append(dict(id=capture_id,reason=f'unusable sealed capture: {exc}'))
                continue
            if (m.get('source_robot_sha256')!=expected_urdf or m['joint_mapping'].get('sha256')!=expected_mapping
                    or set(m['joint_names'])!=set(JOINTS) or m['joint_units']!=['rad']*6):
                excluded.append(dict(id=capture_id,reason='Capture Rig or mapping differs from selected Scene'))
                continue
            layout = m.get('scene_state_id') or m.get('snapshots',[{}])[0].get('scene_state_id')
            for sample in samples:
                images = {row['camera']:row for row in sample['images']}
                name = capture_id if len(samples)==1 else f"{capture_id}/{sample['id']}"
                record = dict(id=name,group=(session,str(layout)),q=[None,None],source={})
                for j,sensor in enumerate(SENSORS):
                    view = images.get(sensor)
                    if view is None or (not include_flagged and not view.get('eligible',False)):
                        reason = 'missing camera' if view is None else 'capture quality flag'
                        excluded.append(dict(id=name,sensor=sensor,reason=reason))
                        continue
                    try:
                        raw_q = np.asarray(view.get('q_measured',sample['q_measured']))
                        if raw_q.shape!=(len(JOINTS),) or raw_q.dtype.kind not in 'fiu' or not np.isfinite(raw_q).all():
                            raise ValueError('missing finite measured q')
                        q = dict(zip(m['joint_names'],raw_q,strict=True))
                        source = local_path(path.parent,view['path'])
                        with Image.open(source) as image:
                            if image.getexif().get(274,1)!=1:
                                raise ValueError('capture needs original sensor orientation')
                            record[sensor] = np.asarray(image.convert('RGB'))
                        record['source'][sensor] = sha(source)
                        record['q'][j] = [q[joint] for joint in JOINTS]
                    except (OSError,KeyError,TypeError,ValueError) as exc:
                        excluded.append(dict(id=name,sensor=sensor,reason=str(exc)))
                if name in masks and record['q'][0] is not None:
                    try:
                        with Image.open(local_path(project.root,masks[name])) as image:
                            record['mask'] = np.asarray(image.convert('L'))>0
                    except (OSError,ValueError) as exc:
                        excluded.append(dict(id=name,sensor='side_mask',reason=str(exc)))
                if record['source']:
                    rows.append(record)
    return rows,excluded


def fit_project_markerless(project, scene, sessions, folder, options):
    from ..rendering import configure

    flags = ('include_flagged','optimize_camera','base_refine_6dof','automatic_diagnostics')
    if (not isinstance(options,dict) or options.keys()-{'masks','anchors','outer_iterations','mode',*flags}
            or any(type(options.get(flag,False)) is not bool for flag in flags)
            or options.get('mode','optional_evidence') not in ('optional_evidence','purple_base_first')):
        raise ValueError('Invalid Markerless options')
    folder = Path(folder).resolve()
    if folder.is_relative_to(project.root):
        raise ValueError('Write diagnostics outside the source Project')
    folder.mkdir(parents=True,exist_ok=False)
    configure('software-egl')
    rows,excluded = capture_rows(project,scene,sessions,include_flagged=options.get('include_flagged',False),
                                 masks=options.get('masks'))
    inputs = dict(scene_sha256=digest(scene), source=[dict(id=row['id'],images=row['source']) for row in rows],
                  excluded=excluded, sessions=sessions, include_flagged=options.get('include_flagged',False),options=options)
    write(folder/'inputs.json',inputs,json_format=True)
    fit_options = dict(anchors=options.get('anchors',()),outer_iterations=options.get('outer_iterations',4))
    if options.get('mode')=='purple_base_first':
        _,report = fit_base_first(scene,project.root,folder,rows,**fit_options,
                                   optimize_camera=options.get('optimize_camera',False))
    else:
        _,report = fit_markerless(scene,project.root,folder,rows,**fit_options,
                                  diagnostic_only=options.get('include_flagged',False),
                                  automatic_diagnostics=options.get('automatic_diagnostics',False))
    excluded_captures = {item['id'] for item in excluded}-{row['id'] for row in rows}
    return {**report,'output':str(folder),'used':len(rows),'excluded':len(excluded_captures),
            'excluded_observations':len(excluded)}


def _camera_checks(before, after):
    side = (not before.get('missing_side') and not after.get('missing_side')
            and after.get('iou') is not None and before.get('iou') is not None
            and 0 <= before['iou'] <= after['iou'] <= 1)
    def passed(name, limit):
        a, b = before[name].get('mean_px'), after[name].get('mean_px')
        maximum = after[name].get('max_px')
        return (all(v is not None and np.isfinite(v) for v in (a,b,maximum))
                and 0 <= b <= a and b <= maximum < limit)
    return bool(side and passed('side', 2.)), bool(passed('wrist', 1.5))


_ALIGNED = '두 카메라가 이미 정합되어 있습니다. 새 Scene이 필요하지 않습니다.'


def recording_issue(fit, report):
    """Apply identical limits to the solved fit and the published profile."""
    train, held = set(report.get('train', ())), set(report.get('holdout', ()))
    rank = report.get('observability') or {}
    if rank.get('effective_rank') != 5 or len(train) < 6 or len(held) < 3 or train & held:
        return '팔 5축의 식별 또는 독립 Side·Wrist 검증에 필요한 근거가 부족합니다.'
    before, after = report['before'], report['after']
    for name, passed in zip(SENSORS, _camera_checks(before, after), strict=True):
        if not passed:
            return f'{name} 독립 검증 오차 또는 겹침 기준을 충족하지 못했습니다.'
    if not fit.review_ready:
        return report.get('reason') or '관절 한계 또는 관측 근거를 확인하세요.'
    if all(np.isclose(before[name]['mean_px'], after[name]['mean_px']) for name in SENSORS):
        return _ALIGNED
    return ''


def fit_recorded_scene(scene, root, folder, rows, *, assistance=None):
    """Refine a copy of the initial Scene from synchronized raw Follower views.

    The caller selects diverse chronological keyframes and marks the final
    verification interval before fitting. Its frames can never enter training.
    """
    import json
    from dataclasses import asdict
    from scene_contract.effective_calibration import SCHEMA, _mapping_identity
    from ..editing import check_wrist_optical_pose, WristOpticalConflict

    if scene.get('reconstruction_state', {}).get('device_joint_calibration'):
        raise ValueError('보정이 없는 초기 Scene의 녹화를 선택하세요.')
    poses = []
    usable = []
    train, held = [], []
    cut = next((i for i, r in enumerate(rows) if r.get('holdout')), len(rows) * 2 // 3)
    for i, row in enumerate(rows):
        if row.get('holdout', i >= cut) != (i >= cut):
            raise ValueError('녹화 후반 검증 자세는 분석 자세와 분리해야 합니다.')
        q = np.asarray(row.get('q'), dtype=float)
        if (q.shape != (2, 6) or not np.isfinite(q).all()
                or any(row.get(camera) is None for camera in SENSORS)
                or any(np.max(np.abs(q[:, :5] - other)) <= 1e-3 for other in poses)):
            continue
        poses.append(q[:, :5])
        (held if i >= cut else train).append(len(usable))
        usable.append(row)
    if len(train) < 6 or len(held) < 3:
        return None, dict(status='NEEDS_POSES', pairs=len(usable), train_count=len(train),
                          holdout_count=len(held), reason='분석용 팔 자세 6개와 독립 검증 자세 3개가 필요합니다.')

    seed = None
    if assistance is not None:
        if (not isinstance(assistance, dict) or not isinstance(assistance.get('fit'), list)
                or not all(type(i) is int for i in assistance['fit'])
                or sorted(assistance['fit']) != sorted(int(usable[i]['id']) for i in train)):
            raise ValueError('Codex 분석과 녹화의 학습용 프레임이 다릅니다.')
        seed = np.asarray(assistance.get('seed'))
        if (seed.shape != (5,) or seed.dtype.kind not in 'iuf'
                or not np.isfinite(seed).all() or np.any(np.abs(seed) > .15)):
            raise ValueError('팔 5축 초기 보정값은 ±0.15 rad 이내여야 합니다.')

    fit, report = fit_markerless(scene, root, folder, usable, automatic_diagnostics=True,
                                 recorded_split=(train, held), offset_seed=seed)
    summary = {key: report[key] for key in ('train', 'holdout', 'before', 'after', 'observability',
                                           'camera_observability', 'signals', 'overlays', 'stages')}
    summary['holdout_q'] = [np.asarray(usable[i]['q'])[0].tolist() for i in held]
    if issue := recording_issue(fit, report):
        status = 'ALREADY_ALIGNED' if issue == _ALIGNED else 'NO_VALIDATED_GAIN'
        return None, dict(summary, status=status, reason=issue)

    # Bake the optical deltas once in their respective parent frames. The
    # portable correction must carry only the joint offsets, never the cameras.
    corrected = copy.deepcopy(scene)
    transforms = {'side': fit.delta_pose(fit.side_delta), 'wrist': fit.mount}
    for camera in corrected['cameras']:
        name = camera['id']
        if name not in transforms or np.array_equal(transforms[name], np.eye(4)):
            continue
        if _camera_locked(camera):
            raise ValueError(f'{name} 실측 카메라 자세는 변경할 수 없습니다.')
        updated = (np.asarray(camera['pose']['value']) @ transforms[name]).tolist()
        pose = value(updated, 'optimized', ['Real/Sim recording ' + ', '.join(map(str, report['train']))])
        if name == 'wrist':
            try:
                check_wrist_optical_pose(camera, updated, estimated_field=pose)
            except WristOpticalConflict as error:
                return None, dict(summary, status='NO_VALIDATED_GAIN', reason=str(error))
        camera.update(pose=pose, calibration_quality={'state': 'ESTIMATED'})

    mapping = scene['robot_model']['mapping']
    portable = replace(fit, side_delta=(0.,)*6, mount_translation_m=(0.,)*3,
                       mount_rotation_rad=(0.,)*3)
    record = dict(schema=SCHEMA, profile_name='Scene · Real/Sim', inverse_approved=False,
                  device_id=mapping['profile']['identity']['id'], mapping_identity=_mapping_identity(mapping),
                  gravity_identity=report['gravity_identity'], kinematics_identity=report['kinematics_identity'],
                  profile=asdict(portable), scene_fit=summary)
    return corrected, dict(summary, status='FORWARD_ONLY', scene_fit=json.loads(json.dumps(record, allow_nan=False)))
