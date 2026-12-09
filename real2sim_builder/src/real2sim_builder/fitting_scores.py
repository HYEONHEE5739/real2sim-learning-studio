"""Comparable Scene fitting evidence and candidate selection policy."""


# Ignore numerical jitter. Pixel residuals and normalized image/IoU residuals
# use separate absolute tolerances.
_FITTING_NOISE_PX = 1e-3
_FITTING_NOISE_NORMALIZED = 1e-6
FITTING_SCORE_BASIS = 'per-metric-evidence/2'
_MIN_MEAN_GAIN_PX = 0.25
_MAX_GROWTH_PX = 3.0
_LOCAL_ERROR_LIMIT_PX = 6.0
_LOCAL_WARNING_PX = 0.5
_MAX_IOU_DROP = 0.10
_PIXEL_ROUNDOFF = 1e-9


def fitting_scores(metrics):
    """Comparable residuals per view; selected validation views guard Agent refits."""
    import math,json
    scores={}
    for row in metrics.get('images',[]):
        split=row.get('split')
        if ((split!='train' and not (split=='validation' and metrics.get('validation_guards_selection')))
                or row.get('use_for_best_selection') is False):continue
        key=json.dumps([row['image_id'],row.get('camera_type'),row.get('q_measured'),split],sort_keys=True)
        objects=sorted([*row.get('objects',[]),*row.get('frame_landmarks',[])],
                       key=lambda obj:obj.get('object_id',obj.get('object')))
        fields=[];values=[]
        for obj in objects:
            iou=obj.get('iou')
            center_error = obj.get('center_error_px')
            if center_error is None and iou == 0 and row.get('resolution'):
                # An off-screen object has no measured centroid. Rank the
                # missing silhouette below any in-frame centroid comparison.
                center_error = math.hypot(*row['resolution'])
            residuals={'landmark_rmse_px':obj.get('landmark_rmse_px'),
                       'silhouette_error':None if iou is None else 1-iou,
                       'center_error_px':center_error}
            for field,value in residuals.items():
                if value is None:continue
                evidence_types = ('landmark','frame_landmark') if field == 'landmark_rmse_px' else ('real_mask',)
                fields.append([obj.get('object_id',obj.get('object')),field,
                               [source for source in obj.get('annotation_sources', []) if source.get('type') in evidence_types]])
                values.append(value)
        iou=row.get('edge_iou')
        proxy=[row.get('mae'),row.get('rmse'),None if iou is None else 1-iou]
        if row.get('comparison_scope') != 'robot_context_only' and all(
                isinstance(v, (int,float)) and not isinstance(v,bool) and math.isfinite(v) for v in proxy):
            # Keep proxy coverage even when only one Scene has usable geometry.
            if fields:
                fields = [[None,'mae'],[None,'rmse'],[None,'edge_error']] + fields
            values = proxy + values
        if not values:
            continue
        key+=json.dumps(fields,sort_keys=True)
        if key in scores or any(isinstance(v,bool)or not isinstance(v,(int,float))or not math.isfinite(v)for v in values):return {}
        scores[key]=values
    return scores


def _pixel_summary(rows):
    """Equal weight per object/link within a view, per pose within a camera, and per camera."""
    from collections import defaultdict
    from statistics import mean

    groups = defaultdict(list)
    for row in rows:
        groups[row['camera_type'], row['image_id'], row['object_id']].append(row)
    poses = defaultdict(list)
    for (camera, image_id, _), group in groups.items():
        poses[camera, image_id].append(tuple(mean(row[key] for row in group) for key in ('before', 'after')))
    cameras = defaultdict(list)
    for (camera, _), errors in poses.items():
        cameras[camera].append(tuple(map(mean, zip(*errors))))
    if not cameras:
        return None
    camera_means = [tuple(map(mean, zip(*errors))) for errors in cameras.values()]
    before, after = map(mean, zip(*camera_means))
    max_before = max(row['before'] for row in rows)
    max_after = max(row['after'] for row in rows)
    return {'mean_before_px': before, 'mean_px': after, 'mean_delta_px': after - before,
            'max_group_before_px': max_before, 'max_group_px': max_after, 'max_group_delta_px': max_after - max_before,
            'camera_mean_px': {camera: {'before': a, 'after': b, 'delta': b-a}
                               for camera, (a, b) in zip(cameras, camera_means)}}


def compare_fitting_scores(scores, previous, *, changed_object_geometry=()):
    """Select on matched fit evidence and guard comparison captures separately."""
    import json

    def unpack(source):
        metrics = {}
        for key, values in source.items():
            view, offset = json.JSONDecoder().raw_decode(key)
            fields = json.loads(key[offset:])
            for field, value in zip(fields or [[None,'mae'],[None,'rmse'],[None,'edge_error']], values, strict=True):
                kind = 'image_proxy' if field[0] is None else 'geometry'
                if len(view) == 3:
                    view.append('train')
                metrics[kind, json.dumps(view, sort_keys=True), json.dumps(field, sort_keys=True)] = (view, field, value)
        return metrics

    current, baseline = unpack(scores), unpack(previous)
    common = current.keys() & baseline.keys()
    changes={'geometry':{'improved':[],'regressed':[]},
             'image_proxy':{'improved':[],'regressed':[]}}
    pixels = []
    iou_regressions = []
    for key in sorted(common):
        kind = key[0]
        view, field, after = current[key]
        before = baseline[key][2]
        delta = after - before
        pixel_metric = field[1].endswith('_px')
        row = {'image_id':view[0],'camera_type':view[1],'split':view[3],'object_id':field[0],
               'metric':field[1],'before':before,'after':after,'delta':delta}
        if pixel_metric:
            pixels.append(row)
        elif field[1] == 'silhouette_error' and delta > _MAX_IOU_DROP + _FITTING_NOISE_NORMALIZED:
            iou_regressions.append(row)
        tolerance = _FITTING_NOISE_PX if pixel_metric else _FITTING_NOISE_NORMALIZED
        if abs(delta) > tolerance:
            changes[kind]['regressed' if delta > 0 else 'improved'].append(row)

    def protected_geometry(key):
        if key[0] != 'geometry':
            return False
        field = baseline[key][1]
        sources = field[2] if len(field) > 2 else []
        return (field[0] not in changed_object_geometry or not sources
                or any(row.get('geometry_basis') != 'agent_visual_model' for row in sources))

    missing_geometry = any(protected_geometry(key) for key in baseline.keys() - common)
    pixel_splits = {split: [row for row in pixels if row['split'] == split] for split in ('train', 'validation')}
    summary = _pixel_summary(pixels)
    training = _pixel_summary(pixel_splits['train'])
    validation = _pixel_summary(pixel_splits['validation'])
    local_regressions = [row for row in pixels if row['delta'] > _MAX_GROWTH_PX + _PIXEL_ROUNDOFF
                         and row['after'] > _LOCAL_ERROR_LIMIT_PX + _PIXEL_ROUNDOFF]
    guard_failures = []
    if local_regressions:
        guard_failures.append('A geometric group worsened by more than 3 px and now exceeds 6 px')
    if summary and summary['max_group_delta_px'] > _MAX_GROWTH_PX + _PIXEL_ROUNDOFF:
        guard_failures.append('Maximum geometric group error grew by more than 3 px')
    if validation and validation['max_group_delta_px'] > _MAX_GROWTH_PX + _PIXEL_ROUNDOFF:
        guard_failures.append('Maximum comparison group error grew by more than 3 px')
    if validation and validation['mean_delta_px'] > _PIXEL_ROUNDOFF:
        guard_failures.append('Mean geometric error increased on comparison views')
    if iou_regressions:
        guard_failures.append('Silhouette IoU dropped by more than 0.10')

    allowed = [row for row in pixels if row['delta'] >= _LOCAL_WARNING_PX - _PIXEL_ROUNDOFF
               and row not in local_regressions]
    warnings = []
    if changes['image_proxy']['regressed']:
        warnings.append('RGB image proxies worsened in one or more views; inspect the overlays')
    if current.keys() != baseline.keys():
        warnings.append('Some view metrics have no equivalent evidence in the other Scene')
    for row in allowed:
        warnings.append(f"{row['split']} / {row['camera_type']} / {row['image_id']} / {row['object_id']} / "
                        f"{row['metric']} {row['before']:.2f} → {row['after']:.2f} px (+{row['delta']:.2f} px)")
    geometry_evaluated = any(key[0] == 'geometry' for key in common)
    if missing_geometry or not common:
        status,reason='INCOMPARABLE','Existing geometric evidence was lost or no observations can be compared'
    elif guard_failures:
        status, reason = 'REGRESSED', ' | '.join(guard_failures)
    elif summary and summary['mean_delta_px'] <= -_MIN_MEAN_GAIN_PX + _PIXEL_ROUNDOFF:
        status, reason = 'IMPROVED', 'Mean geometry improved by at least 0.25 px within the regression guards'
    elif not pixels and any(row['split'] == 'train' for row in changes['geometry']['improved']):
        status, reason = 'IMPROVED', 'Comparable fitting silhouette IoU improved within its ratio guard'
    elif not geometry_evaluated and any(row['split'] == 'train' for row in changes['image_proxy']['improved']):
        status,reason='IMPROVED','RGB proxies improved in some views without a measured geometric regression'
    else:
        status,reason='NO_CHANGE','No comparable improvement'
    label = status
    if summary:
        label += f" · 균등 평균 {summary['mean_px']:.2f} px · 최대 그룹 오차 {summary['max_group_px']:.2f} px"
    return {'status':status,'reason':reason,'changes':changes,'warnings':warnings,'summary':label,
            'pixels':summary,'train_pixels':training,'comparison_pixels':validation,
            'local_tradeoffs_px':allowed,'geometry_evaluated':geometry_evaluated}


def review_transition(selection, *, incomplete, missing_views, scores, refit, decision):
    """Choose the disposition of a validated submission without writing it."""
    verdict = selection.get('status')
    retain_previous = verdict == 'NO_CHANGE'
    rejection = selection['reason'] if verdict in ('REGRESSED', 'INCOMPARABLE') else None
    partial = incomplete or bool(missing_views) or not scores
    publish_draft = not rejection and not retain_previous and (
        not refit or partial or decision in ('checkpoint', 'needs_data'))
    return partial, retain_previous, rejection, publish_draft


def receipt_transition(current, draft, validated, seed):
    """A receipt can replay only from its own accepted predecessor."""
    if validated is not None:
        if current == validated['signature']:
            return 'current'
        if current in (seed, (draft or {}).get('signature')):
            return 'replay'
        raise ValueError('Candidate changed after workspace validation')
    if draft and current == draft['parent'] and current != draft['signature']:
        return 'replay'
    if current != (draft['signature'] if draft else seed):
        raise ValueError('Candidate changed during its autonomous session')
    return 'current'
