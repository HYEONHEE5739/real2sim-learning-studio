"""Shared Task evaluation/Annotation acceptance; no concrete engine imports."""
import numpy as np
from ..data.native import digest,DataError


def accept_annotation(physical_passed,frames,mode,marks):
    if mode not in ('auto','manual'):raise ValueError('Unknown Annotation mode')
    if not physical_passed:return False,None
    if mode=='auto':return True,None
    if len(marks)!=1 or not 0<marks[0]<frames-1:return False,None
    return True,marks[0]



def evaluation_result(*,placed,grasp,steps,limit):
    if placed and steps==0:
        return dict(success=False,category='initial_state_satisfied',steps=0,grasp_latched=bool(grasp),placement=True,
                    initial_state_success=True,policy_executed=False)
    return dict(success=bool(placed),category='task_success' if placed else 'max_steps' if steps>=limit else 'task_failure',
                steps=steps,grasp_latched=bool(grasp),placement=bool(placed))



def evaluation_execution(plan,execution,record):
    from ..recipe import _plain
    from ..learning.policy import inference_device
    steps = report_limit(plan)
    execution.update(seed=plan.effective_settings['execution']['seed'],policy_identity=digest(record),policy_checkpoint_step=record['step'],policy_files=record['files'],policy_training_dataset=record.get('dataset_identity'),
        evaluation_contract=digest({'bindings':_plain(plan.function_bindings),'max_steps':steps,'control_policy':'position_saturation_inward_v1','policy_device':inference_device(plan),'task_instruction':plan.effective_settings['execution'].get('task_instruction')}),
        episodes=plan.effective_settings['execution']['episodes'],max_steps=steps,rng_policy='evaluation_seed_entropy_placement_v1')
    execution['recording'].update(timestamp_clock='episode_control_relative',engine_clock='physics_simulation_seconds',applied_command='commands/applied_joint_rad')
    opts = plan.effective_settings['execution']
    if 'expert_round' in opts:
        from ..learning.experiment import checkpoint_evidence
        checkpoint = getattr(plan, 'resolved_inputs', {}).get('policy', {}).get('path')
        _, lineage = checkpoint_evidence(checkpoint, record)
        execution.update(expert_round=opts['expert_round'], single_task=opts.get('task_instruction'),
                         training_lineage=_plain(lineage))
        execution['evaluation_contract'] = digest({'policy_contract':execution['evaluation_contract'],
                                                    'expert_round':opts['expert_round']})
    return execution



def trackers_for(plan,eid,*,control_dt_s,env_index=0):
    episode={'episode_id':eid,'env_index':env_index,'control_dt_s':control_dt_s}
    return {role.split('.',1)[1]:plan.tasks.functions[b.name].callable(params=b.params,episode=episode.copy())
            for role,b in plan.function_bindings.items() if b.kind=='tracker'}



def post_evaluation(plan,row,trackers,signals,state,initial_positions,report,command=None):
    from ..tasks.pick_place import object_metrics, release_evidence
    from .execution import metrics, update_signals, success_at
    update_signals(plan,row,trackers,signals)
    binding=plan.function_bindings['success'];placed=success_at(plan,row)
    grasp=bool(signals.get('grasp') and signals['grasp'].value)
    placement_task=binding.name in('pick_place.v8_evaluation','pick_place.placement')
    for key,value in (('first_grasp_post_tick',grasp),('first_placement_post_tick',placed and placement_task),('first_task_success_post_tick',placed)):
        if value and report.get(key) is None:report[key]=row['tick']
    if binding.name in('pick_place.v8_evaluation','pick_place.placement'):
        report['metrics']=object_metrics(plan.object_order,binding.params.object,{n:p[:3,3] for n,p in row['object_poses'].items()},row['eef_pose'][:3,3],state,grasp,placed,initial_positions)
        grasp_binding = plan.function_bindings.get('signals.grasp')
        report['grasp_tracked'] = bool(grasp_binding and grasp_binding.name == 'pick_place.stable_grasp')
        if report['grasp_tracked'] and grasp and command is not None and row.get('grasp_inputs') is not None:
            contacts = row.get('contacts', {})
            evidence = release_evidence(trackers['grasp'], row['grasp_inputs']['relative'],
                                        (contacts.get('left', False), contacts.get('right', False)),
                                        command, row['tick'], 30, *state.get('release_evidence', (None, None, False, 0, None)))
            state['release_evidence'] = evidence
            report['drop_step'] = evidence[-1]
    report['success_function']=binding.name
    if declared := metrics(plan, row):
        report.setdefault('declared_metrics', {}).update(declared)
    return placed,grasp



def evaluation_steps(timeout_s):
    if timeout_s is None:
        timeout_s = 10
    return max(1, int(np.ceil(timeout_s * 30)))


def report_limit(plan):
    return evaluation_steps(plan.effective_settings['execution'].get('timeout_s'))


def evaluation_provenance(plan):
    return dict(policy_checkpoint=plan.resolved_inputs['policy']['path'],
                policy_type=plan.input_documents.get('policy_config', {}).get('type'),
                task_instruction=plan.effective_settings['execution'].get('task_instruction'))

