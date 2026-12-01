"""Existing Builder editing responsibilities; authoring schemas unchanged."""
from .scene import identifier, validate, value
import copy
import numpy as np


PROTECTED = {'measured', 'calibrated'}


def preserve(before, after, path='scene'):
    if path.endswith('.reconstruction_state.alignment_locks'):
        # The workspace owns this review receipt. The actual camera, base and
        # calibrated fields still go through their normal protection checks.
        return
    if path.endswith('.geometry_constraints.supports') and isinstance(before,dict):
        from .scene import support_relations
        # Validate normalized semantics, allowing only initial derived references
        # to be filled in. A solver cannot drop/relax an established relation.
        declarations={**before,**(after or{})}
        names=set(declarations)|{(r if isinstance(r,str)else r['support'])for r in declarations.values()}
        stub={'objects':[{'id':n}for n in names],'frames':{}}
        previous=support_relations(stub,before)
        following=support_relations(stub,after or{})
        for name,row in previous.items():
            if row['status']!='CONFIRMED':continue
            new=following.get(name)
            if new is None or any(new.get(k)!=v for k,v in row.items()):
                raise ValueError('CONSTRAINT_CONFLICT: protected support relation: '+name)
        return
    if isinstance(before, dict):
        if (before.get('provenance') in tuple(PROTECTED) or before.get('source') in tuple(PROTECTED)) and before != after:
            raise ValueError('Protected measured/calibrated field: ' + path)
        if isinstance(after, dict):
            for key, old in before.items():
                if key in after:
                    preserve(old, after[key], path + '.' + key)
                else:
                    preserve(old, None, path + '.' + key)
        else:
            for key, old in before.items():
                preserve(old, None, path + '.' + key)
    elif isinstance(before, list):
        identified=bool(before)and all(isinstance(o,dict)and 'id'in o for o in before)
        by_id={o['id']:o for o in after}if identified and isinstance(after,list)else{}
        for i, old in enumerate(before):
            following = by_id.get(old['id'])if identified else after[i] if isinstance(after, list) and i < len(after) else None
            # Removing a placed asset instance preserves the independent
            # measured asset in the library; it does not edit its dimensions.
            if identified and following is None and path.endswith('.objects')and old.get('object_asset'):continue
            preserve(old, following, path + '.' + str(i))


def check_scope(before, after, scope):
    """Object ID keyed locks; shared frames/cameras/lights and other objects stay exact."""
    if not scope:
        return
    name = scope['target_object']
    fields = set(scope['allow'])
    old = {o['id']: o for o in before['objects']}
    new = {o['id']: o for o in after['objects']}
    if old.keys() != new.keys():
        raise ValueError('Object scope forbids add/remove')
    for identity, obj in old.items():
        following = new[identity]
        if identity != name:
            if obj != following:
                raise ValueError('Locked object changed: ' + identity)
        else:
            for key in set(obj) | set(following):
                if key not in fields and obj.get(key) != following.get(key):
                    raise ValueError('Locked object field: ' + key)
    for key in (set(before) | set(after)) - {'objects', 'assets'}:
        if before.get(key) != after.get(key):
            raise ValueError('Locked scene group changed: ' + key)
    if 'visual' not in fields:
        if before['assets'] != after['assets']:
            raise ValueError('Locked assets changed')
    else:
        for key, row in before['assets'].items():
            if after['assets'].get(key) != row:
                raise ValueError('Accepted asset changed in place')


def apply(scene, operations, root):
    result = copy.deepcopy(scene)
    for operation in operations:
        op = operation['op']
        name = operation.get('id')
        if name:
            identifier(name)
        if op == 'use_object_asset':
            obj=next(o for o in result['objects']if o['id']==name)
            if obj.get('link')or obj['role']=='reference_robot':raise ValueError('Robot object cannot be replaced by a modeled asset')
            old=copy.deepcopy(obj)
            for key,row in operation['assets'].items():
                if key in result['assets']and result['assets'][key]!=row:raise ValueError('Object asset key conflict')
                result['assets'][key]=copy.deepcopy(row)
            for field in('visual','collision','object_asset'):obj[field]=copy.deepcopy(operation[field])
            dims=operation['dimension_record']
            protected=obj['dimensions']if obj['dimensions']['provenance']in PROTECTED else obj['dimensions'].get('constraints',{})
            if protected.get('provenance')in PROTECTED:
                for axis,known in enumerate(protected['value']):
                    if known is not None and not np.isclose(known,dims['value'][axis],rtol=.02,atol=1e-5):
                        raise ValueError('Asset dimensions disagree with existing measured geometry')
            if obj['dimensions']['provenance']not in PROTECTED:obj['dimensions']=copy.deepcopy(dims)
            preserve(old,obj,name)
        elif op == 'add_object':
            if any((o['id'] == name for o in result['objects'])):
                raise ValueError('Duplicate object ID')
            t = operation.get('pose', np.eye(4).tolist())
            shape = operation.get('visual', {'type': 'box'})
            obj = {'id': name, 'role': operation.get('role', 'fixture'), 'frame': operation.get('frame', 'world'), 'pose': value(t, 'estimated'), 'dimensions': value(operation.get('dimensions')), 'color': value(operation.get('color', [0.6] * 3), 'estimated'), 'visual': shape, 'collision': operation.get('collision', {'type': 'unknown'}), 'physics': {'mass_kg': value(None), 'friction': value(None)}}
            if operation.get('dimensions') is not None:
                obj['dimensions'] = value(operation['dimensions'], 'estimated')
            if operation.get('dimension_record'):obj['dimensions']=copy.deepcopy(operation['dimension_record'])
            if operation.get('unknown_pose'):obj['pose']=value(None)
            if operation.get('object_asset'):
                for key,row in operation['assets'].items():
                    if key in result['assets']and result['assets'][key]!=row:raise ValueError('Object asset key conflict')
                    result['assets'][key]=copy.deepcopy(row)
                obj['object_asset']=copy.deepcopy(operation['object_asset'])
            if 'spawn'in operation:obj['spawn']=operation['spawn']
            result['objects'].append(obj)
        elif op == 'remove_object':
            obj = next((o for o in result['objects'] if o['id'] == name))
            result['objects'].remove(obj)
        elif op in ('update_pose', 'update_dimensions', 'set_material', 'set_visual_mesh', 'set_collision'):
            obj = next((o for o in result['objects'] if o['id'] == name))
            if obj.get('object_asset')and op!='update_pose':raise ValueError('Edit geometry/material/collision through a new object asset version; instance edits change pose only')
            old = copy.deepcopy(obj)
            evidence = operation.get('evidence', ['agent candidate hypothesis'])
            if op in ('update_pose', 'update_dimensions'):
                obj['pose' if op == 'update_pose' else 'dimensions'] = value(operation['value'], 'estimated', evidence)
            elif op == 'set_material':
                if 'color' in operation:
                    obj['color'] = value(operation['color'], 'estimated', evidence)
                obj.setdefault('material', {}).update({k: value(v, 'estimated', evidence) for k, v in operation.items() if k in ('roughness', 'metallic')})
                if 'texture' in operation:
                    obj['visual']['texture'] = operation['texture']
            elif op == 'set_visual_mesh':
                obj['visual'] = {'type': 'mesh', 'asset': operation['asset'], 'scale': operation.get('scale', [1, 1, 1]), 'source': 'agent_authored', 'provenance': 'estimated'}
                if operation.get('texture'):
                    obj['visual']['texture'] = operation['texture']
            else:
                obj['collision'] = copy.deepcopy(operation['value'])
            preserve(old, obj, name)
        elif op == 'set_camera':
            cameras = result['cameras']
            existing = next((c for c in cameras if c['id'] == name), None)
            if existing is None:
                existing = {'id': name, 'frame': operation.get('frame', 'world'), 'pose': value(None), 'K': value(None), 'distortion': value([0.0] * 5, 'estimated'), 'resolution': operation['resolution']}
                cameras.append(existing)
            old = copy.deepcopy(existing)
            for key in ('pose', 'K', 'distortion'):
                if key in operation:
                    existing[key] = value(operation[key], 'estimated', operation.get('evidence', []))
            for key in ('frame', 'resolution', 'purpose', 'reference_orientation'):
                if key in operation:
                    existing[key] = operation[key]
            preserve(old, existing, name)
        elif op == 'set_spawn':
            obj = next(o for o in result['objects'] if o['id'] == name)
            obj['spawn'] = operation['value']
        elif op == 'set_workflow':
            previous = result.get('workflow', {})
            result['workflow'] = copy.deepcopy(operation['value'])
            preserve(previous, result['workflow'], 'workflow')
        elif op == 'set_lighting':
            old = copy.deepcopy(result['lights'])
            result['lights']['ambient'] = value(operation['ambient'], 'estimated', operation.get('evidence', []))
            if 'sources' in operation:
                result['lights']['sources'] = [{'id': r['id'], 'type': r['type'], **{k: value(r[k], 'estimated') for k in ('pose', 'color', 'energy', 'size')}} for r in operation['sources']]
                for previous in old.get('sources', []):
                    following = next((r for r in result['lights']['sources'] if r['id'] == previous['id']), {})
                    preserve(previous, following, 'light.' + previous['id'])
            preserve(old, result['lights'], 'lights')
        else:
            raise ValueError('Unsupported edit operation: ' + op)
    if result.get('geometry_constraints',{}).get('supports'):
        from .initialization import project_supports
        result,_=project_supports(result,root=root,allow_incomplete=True)
    validate(result, root)
    return result



class WristOpticalConflict(ValueError):
    """A proposed optical pose is outside the sourced alignment scope."""


def check_wrist_optical_pose(camera, pose, *, estimated_field=None):
    from .scene import transform
    if pose == camera['pose']['value']:
        return
    if not camera['frame'].startswith('robot_link_'):
        raise WristOpticalConflict('CALIBRATION_CONFLICT: Wrist optical pose needs a fixed Robot link')
    limits = camera.get('optical_pose_bounds', {})
    if not limits.get('evidence') or limits.get('provenance') not in PROTECTED:
        if (estimated_field and estimated_field.get('provenance') in ('estimated', 'optimized')
                and estimated_field.get('evidence')):
            transform(pose)
            return
        raise WristOpticalConflict('CALIBRATION_CONFLICT: evidenced Wrist optical tolerance required')
    seed = transform(limits['nominal_link_to_sensor'])
    delta = np.linalg.inv(seed) @ transform(pose)
    angle = np.arccos(np.clip((np.trace(delta[:3, :3]) - 1) / 2, -1, 1))
    bounds = np.array([limits['translation_m'], limits['rotation_rad']], float)
    if not np.isfinite(bounds).all() or np.any(bounds < 0) or np.any([np.linalg.norm(delta[:3, 3]), angle] > bounds):
        raise WristOpticalConflict('CALIBRATION_CONFLICT: Wrist optical correction exceeds recorded tolerance')


def remodelable(scene, obj):
    housing = (scene.get('robot_rig') or {}).get('assembly', {}).get('asset_id')
    return (obj['role'] != 'reference_robot' and not obj.get('link') and not obj.get('robot_attachment')
            and not obj['frame'].startswith('robot_link_')
            and not (housing and (obj.get('object_asset') or {}).get('asset_id') == housing))


def primitive_trial(obj):
    shape = obj['visual']['type']
    return shape in ('box', 'sphere', 'cylinder', 'unknown') and obj['collision']['type'] in (shape, 'unknown')


def preserve_alignment(source, scene):
    """Protect the source rig and existing instance contract during a refit."""
    from .scene import transform
    def fixed(record, editable):
        return {key: val for key, val in record.items() if key not in editable}

    diagnostics = {'view_registrations', 'reconstruction_observations', 'derived_observations',
                   'reconstruction_state', 'uncertainties', 'reconstruction_configuration'}
    editable_sections = diagnostics | {'objects', 'cameras', 'frames', 'lights', 'geometry_constraints'}
    if fixed(source, editable_sections) != fixed(scene, editable_sections):
        raise ValueError('RECONSTRUCTION_REVIEW: alignment cannot change Scene structure or assets')
    for section in ('objects','cameras'):
        previous = {row['id']:row for row in source[section]}
        current = {row['id']:row for row in scene[section]}
        if (not previous.keys() <= current.keys() or len(current) != len(scene[section])
                or (section == 'cameras' and previous.keys() != current.keys())):
            raise ValueError('RECONSTRUCTION_REVIEW: alignment cannot replace '+section)
        if section == 'objects':
            for name in current.keys() - previous.keys():
                obj = current[name]
                if not remodelable(scene, obj) or (not obj.get('object_asset') and not primitive_trial(obj)):
                    raise ValueError('RECONSTRUCTION_REVIEW: new instances need a registered asset or a draft primitive')
        for name, old in previous.items():
            row = current[name]
            editable = set()
            if section == 'objects' and remodelable(source, old):
                editable = {'pose'}
            if section == 'cameras' and old.get('camera_type', name) in ('side','wrist'):
                editable = {'pose','K','distortion','calibration_quality'}
            if fixed(old, editable) != fixed(row, editable):
                raise ValueError('RECONSTRUCTION_REVIEW: immutable alignment geometry/frame '+name)
            if 'pose' in editable and row['pose']['value'] is not None:
                transform(row['pose']['value'])
            if section == 'cameras':
                for field in ('K','distortion'):
                    if row.get(field)!=old.get(field) and not (row.get(field) or {}).get('evidence'):
                        raise ValueError('CALIBRATION_CONFLICT: sensor parameter change requires evidence')
            if section == 'cameras' and old.get('camera_type', name) == 'wrist':
                check_wrist_optical_pose(old, row['pose']['value'], estimated_field=row['pose'])
    frames = scene['frames']
    if source['frames'].keys() != frames.keys():
        raise ValueError('CALIBRATION_CONFLICT: frame set changed')
    for name, old in source['frames'].items():
        allowed = {'transform'} if name=='robot_base' else set()
        if fixed(frames[name],allowed)!=fixed(old,allowed):
            raise ValueError('CALIBRATION_CONFLICT: physical mounting frame changed')
    for record in scene.get('view_registrations',{}).values():
        if record.get('T_world_camera') is not None and record.get('camera') in {
            c['id'] for c in scene['cameras'] if c.get('camera_type',c['id']) in ('side','wrist')}:
            raise ValueError('CALIBRATION_CONFLICT: independent sensor pose for Capture')
    preserve(source, scene)
