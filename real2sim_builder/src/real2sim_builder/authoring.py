"""Validation of Scene authoring inputs and observation bindings."""


def memo_dimension_claims(geometry, row, memo, used):
    """Check explicit scalar and labelled XYZ witnesses in the Scene Memo.

    Subject and axis selection remain Codex interpretations. Only a unique,
    locally bound literal number/unit/axis witness can become user-measured.
    Unlabelled tuples and ambiguous statements stay estimated pending review.
    """
    import re
    from decimal import Decimal, InvalidOperation
    claims=geometry.get('measurement_claims',[])
    if not isinstance(claims,list):raise ValueError('Invalid measurement witnesses')
    if not claims:return False
    labels={'x':{'x','width','너비','폭','가로'},'y':{'y','depth','깊이','세로'},
            'z':{'z','height','높이'},'wall':{'wall','wall thickness','두께','벽 두께'},
            'bottom_diameter':{'bottom diameter','base diameter','바닥 지름','하단 지름'}}
    def subject_in(text,label):
        return re.search(r'(?<!\w)'+re.escape(label)+r'(?!\w)',text,re.IGNORECASE)is not None
    def axis_in(text,label):
        # Check only the supplied literal label, not the surrounding prose.
        # Korean particles may follow an axis label; ASCII word fragments may not.
        return re.search(r'(?<!\w)'+re.escape(label)+r'(?![A-Za-z0-9_])',text,re.IGNORECASE)is not None
    numeric = r'[+]?(?:\d+(?:\.\d*)?|\.\d+)'
    axes = ['(?:' + '|'.join(sorted(labels[axis])) + ')' for axis in 'xyz']
    separator = r'\s*[×xX*]\s*'
    xyz_pattern = re.compile(
        r'(?<!\w)' + separator.join(axes) + r'\s*[:=]?\s*'
        + separator.join(f'({numeric})' for _ in 'xyz') + r'\s*(mm|cm|m)(?![A-Za-z])',
        re.IGNORECASE,
    )
    seen=set()
    for claim in claims:
        expected={'field','object_id','subject_quote','axis_quote','statement_quote','value_quote','value','unit'}
        if not isinstance(claim,dict)or set(claim)!=expected or any(not isinstance(v,str)or not v.strip()for v in claim.values()):raise ValueError('Explicit scalar measurement witness required')
        field=claim['field'];subject=claim['subject_quote'];statement=claim['statement_quote']
        if field not in labels or field in seen or claim['object_id']!=row['id']:raise ValueError('Measurement Object/axis mismatch')
        if (statement not in geometry['evidence_quote']or memo['text'].count(statement)!=1
            or not subject_in(statement,subject)or claim['value_quote']not in statement
            or claim['axis_quote'].casefold()not in labels[field]
            or not subject_in(row['id']+' '+row['prompt'],subject)):raise ValueError('Measurement subject/axis quote is ambiguous or inconsistent')
        number = re.fullmatch(rf'\s*({numeric})\s*(mm|cm|m)\s*', claim['value_quote'])
        numbers = re.findall(rf'(?<![\w.])({numeric})\s*(mm|cm|m)(?![A-Za-z])', statement)
        composite = list(xyz_pattern.finditer(statement))
        if composite and field in 'xyz':
            if len(composite) != 1 or len(numbers) != 1:
                raise ValueError('Ambiguous labelled XYZ dimension witness')
            match = composite[0]
            literal, unit = match['xyz'.index(field) + 1], match[4].lower()
            tuple_quote = statement[match.start(1):match.end(4)]
            if claim['value_quote'].strip() not in {literal, tuple_quote, match[0]}:
                raise ValueError('XYZ witness does not name the measured axis value')
        elif (number and numbers == [number.groups()] and axis_in(statement, claim['axis_quote'])
              and not re.search(numeric + separator + numeric, statement)):
            literal, unit = number.groups()
        else:
            raise ValueError('Single literal scalar number/unit witness required')
        if unit != claim['unit']:
            raise ValueError('Measurement witness unit mismatch')
        try:
            raw = Decimal(claim['value'])
            quoted = Decimal(literal)
            converted=raw*{'mm':Decimal('.001'),'cm':Decimal('.01'),'m':Decimal(1)}[claim['unit']]
        except (InvalidOperation,KeyError):raise ValueError('Invalid numeric measurement witness')from None
        proposed=(geometry['dimensions_m']['xyz'.index(field)] if field in ('x','y','z')
                  else geometry.get(field+'_m'))
        if not raw.is_finite()or raw<=0 or raw!=quoted or proposed is None or abs(Decimal(str(proposed))-converted)>Decimal('1e-12'):
            raise ValueError('Measurement numeric/unit conversion contradicts returned dimension')
        witness=(statement,claim['value_quote'])
        if witness in used and used[witness]!=row['id']:raise ValueError('Same scalar witness assigned to different Objects')
        subject_binding=('subject',subject.casefold())
        if subject_binding in used and used[subject_binding]!=row['id']:raise ValueError('Ambiguous Memo subject assigned to different Objects')
        used[witness]=row['id'];used[subject_binding]=row['id'];seen.add(field)
    required={axis for axis,v in zip('xyz',geometry['dimensions_m'])if v is not None}
    if geometry['wall_m']is not None:required.add('wall')
    if geometry.get('bottom_diameter_m') is not None:required.add('bottom_diameter')
    return required==seen

def task_intent(answer,objects):
    """Validate Codex's task intent; never infer a task from natural language."""
    task=answer.get('task')
    if task is None:return None
    expected={'kind','instruction','object_id','target_id','steps','required_observations','needs'}
    if not isinstance(task,dict)or set(task)!=expected:raise ValueError('Invalid Task intent fields')
    if any(not isinstance(task[k],str)or not task[k].strip()for k in('kind','instruction')):raise ValueError('Task kind/instruction required')
    if any(not isinstance(task[k],list)or any(not isinstance(v,str)for v in task[k])for k in('steps','required_observations','needs')):raise ValueError('Invalid Task requirements')
    if any(task[k]is not None and task[k]not in objects for k in('object_id','target_id')):raise ValueError('Task refers to unknown Object ID')
    if task['object_id']is not None and task['object_id']==task['target_id']:raise ValueError('Task object and target must differ')
    return __import__('copy').deepcopy(task)

def geometry_specs(config,scene):
    """One numeric input for geometry, calibration and modeling; no text parsing.

    Optional saved structured measurements and protected Scene measurements remain
    authoritative. A memo conflict needs review, never silent replacement.
    """
    import copy
    import numpy as np
    records={r['id']:copy.deepcopy(r)for r in config.get('measurements',[])}
    for name,record in records.items():
        record.setdefault('provenance','measured')
        record.setdefault('role',config.get('objects',{}).get(name,{}).get('role','manipulable_object'))
    for obj in scene['objects']:
        if obj.get('link')or obj['role']=='reference_robot':continue
        dimensions=obj['dimensions']if obj['dimensions']['provenance']in('measured','calibrated')else obj['dimensions'].get('constraints',{})
        if dimensions.get('provenance')in('measured','calibrated'):
            kind=obj['collision']['type'];kind=kind if kind in('box','cylinder','sphere','container')else'mesh'
            declared=config.get('objects',{}).get(obj['id'],{}).get('geometry')
            if declared:kind=declared['kind']  # USDA collision decomposition does not change the declared measured shape.
            known={'id':obj['id'],'kind':kind,'role':obj['role'],
                'dimensions_m':dimensions['value'],'provenance':dimensions['provenance'],
                'evidence':dimensions.get('evidence')or['protected Scene measurement']}
            old=records.get(obj['id'])
            if old and old['dimensions_m']!=known['dimensions_m']:raise ValueError(obj['id']+': saved measurement conflict')
            records[obj['id']]={**known,**(old or{})}
    for name,obj in config.get('objects',{}).items():
        if scene.get('robot_model')and obj.get('role')=='reference_robot':continue
        if not obj.get('geometry'):continue
        proposed={**copy.deepcopy(obj['geometry']),'id':name,'role':obj.get('role','manipulable_object')}
        old=records.get(name)
        if old:
            for actual,wanted in zip(old['dimensions_m'],proposed['dimensions_m']):
                if actual is not None and wanted is not None and not np.isclose(actual,wanted,rtol=1e-9,atol=1e-12):raise ValueError(name+': locked dimension conflict')
            # Do not discard old source records or fill missing measured axes with estimates.
            if proposed.get('wall_m')is not None and old.get('wall_m')is not None and old['wall_m']!=proposed['wall_m']:raise ValueError(name+': locked wall conflict')
            continue
        records[name]=proposed
    return list(records.values())

def bind_scene_views(result, images, scene_state, capture_layouts=(), *, rechecked=()):
    """Bind original RGB and pixel grids to the Scene's shared optical cameras."""
    import copy
    from .cameras import camera_pixels
    from .observations import camera_type, observation_frame, view_quality_reasons
    from .scene import camera_calibration_signature, frame_world
    import numpy as np

    registrations = copy.deepcopy(result.get('view_registrations', {}))
    for image in images:
        cam=next(c for c in result['cameras']if c['id']==image['camera']);a,optical=camera_pixels(cam,image);kind=camera_type(image)
        if image.get('q_measured')is not None and len(image['q_measured'])!=len(image.get('joint_names',[])):raise ValueError('Invalid measured q')
        calibrated=all(cam[k]['provenance']in('measured','calibrated')for k in('pose','K','distortion'))
        layouts={row['scene_state_id']:row['status']for row in capture_layouts}
        same_layout=not scene_state or image['scene_state_id']==scene_state or layouts.get(image['scene_state_id'])=='SAME_LAYOUT'
        external_pose = None
        if kind=='external':
            external_pose = frame_world(result,cam['frame'])@np.asarray(cam['pose']['value'])
            external_pose[:3,:3] = external_pose[:3,:3] @ optical.T
        registrations[image['id']]={'image_id':image['id'],'source_image_sha256':image['sha256'],'capture_frame':observation_frame(image),
            'scene_state_id':image['scene_state_id'],'camera_type':kind,'camera':cam['id'],
            'status':'REGISTERED_CALIBRATED'if calibrated else'REGISTERED_ESTIMATED',
            'T_world_camera':external_pose.tolist() if external_pose is not None else None,
            'camera_signature':camera_calibration_signature(result,cam),'pose_binding':'shared_camera',
            'pixel_from_camera':a.tolist(),'optical_from_camera':optical.tolist(),
            'calibration_evidence':cam['pose'].get('evidence',[]),'metric_scale_verified':calibrated,'provenance':'derived'if calibrated else'estimated','physical_verified':False,
            'use_for_joint_fitting':True,'comparison_scope':'full_scene'if same_layout else'robot_context_only','static_layout_shared':same_layout,
            'report':{'source':'Codex image-based Scene composition; no Depth/metric reconstruction','needs':view_quality_reasons(image,rechecked=rechecked)}}
    result['view_registrations']=registrations
    if scene_state:
        result['reconstruction_state']={**result.get('reconstruction_state',{}),'id':scene_state,'static_layout_verified':False}
    return result
