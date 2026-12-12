"""Single Native publisher helpers; engine loops own step/reset/resources."""
from dataclasses import asdict
from pathlib import Path
import numpy as np
from .io_primitives import DataError, atomic_json, read_json
from .native import DatasetIdentity, NativeRun, load_catalog


def _episode_present(owner, index, episode_id):
    name = index.episodes.get(episode_id)
    return name is not None and (owner.root/'segments'/name/'data.hdf5').is_file()


class EpisodeCommitEvent(dict):
    """In-process proof from the owner. The durable event is the usual plain mapping."""

    def __init__(self, owner, episode_id):
        self.owner = owner
        index = owner.publication_index()
        if not _episode_present(owner, index, episode_id):
            raise DataError('DATA_INCOMPLETE', episode_id, 'Episode has not been published')
        super().__init__(kind='episode_committed', payload={
            'episode_id': episode_id, 'dataset_path': str(owner.root),
            'dataset_identity': asdict(index.identity)})

    def verified(self):
        index = self.owner.publication_index()
        payload = self['payload']
        return (payload['dataset_path'] == str(self.owner.root)
                and _episode_present(self.owner, index, payload['episode_id'])
                and DatasetIdentity(**payload['dataset_identity']) == index.identity)


def publish_event(owner, episode_id, events):
    if isinstance(owner, NativeRun):
        events(EpisodeCommitEvent(owner, episode_id))
    else:
        catalog = load_catalog(owner)
        events({'kind':'episode_committed','payload':{
            'episode_id':episode_id,'dataset_path':str(catalog.root),'dataset_identity':asdict(catalog.identity)}})


def source_progress(events, phase, episode_number):
    events({'kind': 'status', 'payload': {'progress': {
        'source_phase': phase, 'source_episode_number': episode_number}}})


def publish_annotation(owner,seg,claim,ep,media,report,catalog,original,events):
    from .lineage import source_reference
    summary={k:v for k,v in report.items() if k not in ('trace','source_initial_snapshot','replay_initial_snapshot','source_initial_state')}
    if ep is not None:
        eid='annotation-'+str(claim['attempt']-1)
        seg.write_episode(ep,episode_id=eid,metadata={**report,'source_lineage':source_reference(catalog,original),'source_metadata':original.metadata},media=media)
        for path in media.values():Path(path).unlink()
        seg.record_attempt(claim,status='success',episode_id=eid,diagnostics=summary);seg.commit();publish_event(owner,eid,events)
    else:
        seg.record_attempt(claim,status='cancelled' if report['status']=='cancelled' else 'failure',diagnostics=summary);seg.commit()
    return ep is not None,summary



def publish_generation(owner,segment,claim,ep,media,report,catalog,kin,events):
    """Publish a completed generation attempt from either engine."""
    from ..recipe import _plain
    summary={k:v for k,v in report.items() if k!='ik_diagnostics'}
    rows=report['ik_diagnostics'];summary['ik_summary']={'applied_steps':len(rows),'native_nonconverged_steps':sum(not r['converged'] for r in rows),'pose_diagnostic_failed_steps':sum(not r['common_pose_passed'] for r in rows)}
    summary['last_applied_ik']=rows[-1] if rows else None
    if ep is not None:
        eid='datagen-'+str(claim['attempt'])
        lineage=[{'dataset':_plain(catalog.identity),**selection,'source_lineage':catalog.episodes[selection['source_index']].metadata.get('source_lineage')} for selection in report['selected_sources']]
        segment.write_episode(ep,episode_id=eid,metadata={**summary,'non_tensor_arrays':{'ik/failure_reason':np.asarray([r['failure_reason'].encode() for r in report['ik_diagnostics']],dtype='S64')},'ik_identity':kin.identity,'source_lineage':lineage,'success_source':report.get('acceptance_function','stable_grasp_and_placement')},media=media)
        for p in media.values():Path(p).unlink()
        segment.record_attempt(claim,status='success',episode_id=eid,diagnostics=summary);segment.commit();publish_event(owner,eid,events)
    else:
        for p in segment.folder.glob('*.mp4'):p.unlink()
        status='cancelled' if report['status']=='cancelled' else 'ik_failure' if report['category']=='ik_failure' else 'failure'
        segment.record_attempt(claim,status=status,diagnostics=summary);segment.commit()
    return ep is not None



def publish_attempt(owner,segment,claim,ep,media,report,events):
    report = {**getattr(owner, 'evaluation_provenance', {}), 'engine': owner.execution['engine'], **report}
    status='cancelled' if report['category']=='cancelled' else 'success' if report['success'] else 'failure'
    report['status'] = status
    if status == 'failure':
        report['failure_reason'] = report['category']
        if report['category'] == 'max_steps' and report.get('grasp_tracked'):
            report['failure_reason'] = ('grasp_failure' if not report.get('grasp_latched') else
                                        'drop_failure' if report.get('drop_step') is not None else 'place_failure')
    eid='evaluation-'+str(claim['attempt']);saved=None
    if ep is not None:
        ep.success=report['success'];segment.write_episode(ep,episode_id=eid,metadata={**report,'success_source':report.get('success_function','simulation_place_condition')},media=media)
        for path in media.values():Path(path).unlink()
        saved=eid
    summary_report={k:v for k,v in report.items() if k!='initial_snapshot'}
    segment.record_attempt(claim,status=status,episode_id=saved,diagnostics=summary_report);segment.commit()
    if saved:publish_event(owner,eid,events)
    index = owner.publication_index()
    attempts, successes = len(index.attempts), index.outcomes['success']
    summary=dict(attempts=attempts,successes=successes,failures=index.outcomes['failure'],cancelled=index.outcomes['cancelled'],
        initial_state_satisfied=index.categories['initial_state_satisfied'],
        safety_rejections=index.categories['action_safety_rejection'],success_rate=successes/attempts if attempts else None,
        denominator='all recorded attempts, including rejection/errors/cancellation',completed_episodes=len(index.episodes),latest=summary_report)
    if 'expert_round' in owner.execution:
        summary.update(expert_round=owner.execution['expert_round'], success_rate=None,
                       denominator='expert correction collection, excluded from policy evaluation')
    atomic_json(owner.root/'evaluation-summary.json',summary)
    return summary


def publication_pending(root):
    root=Path(root)
    if root.name.endswith('.staging'):return True
    marker=root/'workbench-publication.json'
    if not marker.is_file():return False  # External/legacy official Datasets.
    state=read_json(marker)
    if state.get('schema_version')!=1 or state.get('state')not in('staging','complete'):
        raise DataError('DATA_INVALID','publication','Unsupported Dataset publication state')
    return state['state']!='complete'
