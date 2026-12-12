"""Small Task contract helpers; concrete engines own observations and stepping."""
import numpy as np


def contact_object(plan):
    consumers=[b for b in plan.function_bindings.values()if 'grasp_inputs'in b.requires or 'contacts'in b.requires]
    objects={getattr(b.params,'object',None)for b in consumers}
    if None in objects:raise ValueError('Finger contact samples require an explicit params.object on the consuming Task function')
    if len(objects)>1:raise ValueError('One sample cannot represent contacts for multiple objects; declare a single contact object')
    return next(iter(objects),None)


def placement_bindings(plan):
    return [b for b in plan.function_bindings.values()if 'placement_points'in b.requires]


def add_placement_points(plan, row, *, corners=None):
    """Compute the target-local corners once for each object/target pair."""
    from .pick_place import numpy_corners

    by_pair = {}
    points = row['placement_points'] = {}
    ambiguous = set()
    for binding in placement_bindings(plan):
        obj, target = binding.params.object, binding.params.target
        if (obj, target) in by_pair:
            continue
        size = plan.scene.scene['objects'][obj]['task_geometry']['dimensions_m']
        if corners is None:
            poses = row['object_poses']
            values = numpy_corners(poses[obj], poses[target], size)
        else:
            values = corners(obj, target, size)
        entry = by_pair[obj, target] = {'target_id': target, 'points': values}
        if obj in points:
            ambiguous.add(obj)
        points[obj] = entry
    if ambiguous:
        for obj in ambiguous:
            del points[obj]
        row['_placement_pairs'] = by_pair
    else:
        row.pop('_placement_pairs', None)
    return row


def _task_sample(binding, row):
    """Keep the public object-keyed sample even when roles use different targets."""
    if '_placement_pairs' not in row:
        return row
    sample = row.copy()
    pairs = sample.pop('_placement_pairs')
    if 'placement_points' in binding.requires:
        obj, target = binding.params.object, binding.params.target
        sample['placement_points'] = {**row['placement_points'], obj: pairs[obj, target]}
    return sample


def predicate(plan,role,row):
    binding=plan.function_bindings[role]
    for field in binding.requires:
        if field.startswith('signals.'):
            if field.split('.',1)[1]not in row.get('signals',{}):raise ValueError(binding.name+': missing '+field)
        elif field not in row:raise ValueError(binding.name+': missing sample field '+field)
    result=plan.tasks.functions[binding.name].callable(_task_sample(binding,row),params=binding.params)
    if type(result)is not bool:raise ValueError(binding.name+': Task condition must return bool')
    return result


def recorded_signals(signals):
    return {name:bool(getattr(value,'value',value))for name,value in signals.items()}


def placement_signal(plan, row):
    # A metric may describe another target or threshold. Use it as a diagnostic
    # only when no Pick & Place decision was declared.
    from .pick_place import v8_placement
    for role in ('success', 'acceptance', 'metrics'):
        binding = plan.function_bindings.get(role)
        if binding is not None and 'placement_points' in binding.requires and binding.name in (
            'pick_place.placement', 'pick_place.annotation', 'pick_place.v8_datagen',
            'pick_place.v8_evaluation', 'pick_place.v8_metrics',
        ):
            return v8_placement(_task_sample(binding, row), params=binding.params)
    return False


def metrics(plan,row):
    return {role: plan.tasks.functions[b.name].callable(_task_sample(b, row), params=b.params)
            for role, b in plan.function_bindings.items() if b.kind == 'metrics' and b.phase == row['phase']}


def annotation_events(episode,*,manual_frame=None,manual_events=None):
    import torch
    episode.pre_export();signals=episode.data['obs'].get('datagen_info',{}).get('subtask_term_signals',{})
    if manual_frame is not None:
        length=len(episode.data['joint_targets']);signal=torch.from_numpy((np.arange(length)>=manual_frame).astype(np.uint8)[:,None]);signals['grasp']=signal;episode.data['obs']['events']['grasp']=signal
    for name,frame in(manual_events or {}).items():
        length=len(episode.data['joint_targets'])
        if not 0<frame<length-1:raise ValueError('Manual subtask boundary must be inside the recorded Episode')
        signal=torch.from_numpy((np.arange(length)>=frame).astype(np.uint8)[:,None]);signals[name]=signal;episode.data['obs']['events'][name]=signal
    events={}
    for name,values in episode.data['obs'].get('events',{}).items():
        indices=torch.nonzero(values.reshape(len(values),-1).any(1))
        if len(indices):events[name]=int(indices[0,0])
    return events


def mimic_objects(plan):
    """Mimic remains object-relative pick/transport; custom acceptance is separate."""
    params=plan.function_bindings['acceptance'].params;settings=plan.effective_settings['execution']
    object_id=settings.get('mimic_object',getattr(params,'object',None));target=settings.get('mimic_target',getattr(params,'target',None))
    if object_id is None or target is None:raise ValueError('Object-relative Mimic needs execution.mimic_object and execution.mimic_target, or acceptance params.object/target. Replacing Task success alone does not define a new Mimic algorithm.')
    if object_id not in plan.scene.scene['objects']or target not in plan.scene.scene['objects']:raise ValueError('Mimic object/target must name declared Scene objects')
    return object_id,target


def update_signals(plan,row,trackers,signals):
    from .pick_place import SignalValue
    # Delayed signals have a false pre-step latch before their first update.
    # Publish every declared channel from frame zero, preserving array alignment.
    for name in trackers:
        signals.setdefault(name,SignalValue(False,-1,'episode_start',{'initialized':True}))
    for name, tracker in trackers.items():
        binding = plan.function_bindings['signals.' + name]
        if binding.phase == row['phase']:
            row['signals'] = dict(signals)
            signals[name] = tracker.update(_task_sample(binding, row))
    row['signals']=dict(signals)


def success_at(plan,row):
    return predicate(plan,'success',row)if plan.function_bindings['success'].phase==row['phase']else False
