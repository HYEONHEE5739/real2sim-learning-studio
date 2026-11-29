"""Agent reconstruction and Real/Sim refinement on one Project lifecycle.

Actual RGB interpretation, sandboxed Blender assets, native multiview render
review and durable visual evidence share one resumable loop. Current
Scenes, measured inputs and prior exports remain protected.
"""
from scene_contract.naming import numbered_path
from .files import digest,read,write,sha
from .candidate import Candidate,exclusive
from .authoring import modeling_tasks,attach_modeled_assets,analysis_required
import copy
import subprocess


def fitting_scores(metrics):
    """Comparable residuals per view; selected validation views guard Agent refits."""
    import math,json
    scores={}
    for row in metrics.get('images',[]):
        split=row.get('split')
        if ((split!='train' and not (split=='validation' and metrics.get('validation_guards_selection')))
                or row.get('use_for_best_selection') is False):continue
        key=json.dumps([row['image_id'],row.get('camera_type'),row.get('q_measured')],sort_keys=True)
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
                fields.append([obj.get('object_id',obj.get('object')),field,obj.get('annotation_sources',[])])
                values.append(value)
        if not fields:
            if row.get('comparison_scope')=='robot_context_only':
                continue
            # Photometric comparison remains a visual proxy when this view
            # has no real geometry evidence. It cannot certify alignment.
            iou=row.get('edge_iou')
            values=[row.get('mae'),row.get('rmse'),None if iou is None else 1-iou]
        key+=json.dumps(fields,sort_keys=True)
        if key in scores or any(isinstance(v,bool)or not isinstance(v,(int,float))or not math.isfinite(v)for v in values):return {}
        scores[key]=values
    return scores


def compare_fitting_scores(scores, previous):
    """Explain the guard on the exact same observations and metric basis."""
    import json

    if scores.keys()!=previous.keys() or any(len(scores[k])!=len(previous[k]) for k in scores):
        return {'status':'INCOMPARABLE','reason':'Observation or score basis changed'}
    changes={'geometry':{'improved':[],'regressed':[]},
             'image_proxy':{'improved':[],'regressed':[]}}
    for key,values in scores.items():
        view,offset=json.JSONDecoder().raw_decode(key)
        fields=json.loads(key[offset:])
        kind='geometry' if fields else 'image_proxy'
        fields=fields or [[None,'mae'],[None,'rmse'],[None,'edge_error']]
        for field,before,after in zip(fields,previous[key],values,strict=True):
            delta=after-before
            if abs(delta)<=1e-9:
                continue
            changes[kind]['regressed' if delta>0 else 'improved'].append({
                'image_id':view[0],'camera_type':view[1],'object_id':field[0],'metric':field[1],
                'before':before,'after':after,'delta':delta})
    if changes['geometry']['regressed']:
        status,reason='REGRESSED','A measured or bound geometric residual worsened'
    elif changes['image_proxy']['regressed']:
        status,reason='INCONCLUSIVE_IMAGE_PROXY','Image proxy worsened; no measured repeatability bound supports accepting the tradeoff'
    elif any(group['improved'] for group in changes.values()):
        status,reason='IMPROVED','A comparable residual improved with no other regression'
    else:
        status,reason='NO_CHANGE','No comparable improvement'
    return {'status':status,'reason':reason,'changes':changes}


def retain_fitting(candidate,best,report):
    """Retain a valid non-regressing round and its mutable Candidate closure."""
    import shutil,uuid
    from .scene import validate
    validate(candidate.scene,candidate.project.root)
    candidate.check_scope(candidate.scene)
    metrics=read(candidate.root/'metrics.json');scores=fitting_scores(metrics)
    if not scores:return best
    signature=candidate.project.signature(candidate.scene)
    from .visual_evidence import run_identity
    if best and read(best/'manifest.json').get('authoring_run')!=run_identity(candidate):best=None
    if metrics.get('input_signature')!=signature:raise ValueError('Stale fitting checkpoint metrics')
    if best:
        previous=read(best/'manifest.json');old=previous['scores']
        if any(signature[key]!=previous['signature'][key]for key in ('evidence_sha256','scene_memo_sha256')):return best
        def external_files(record):
            return {path:digest for path,digest in record['files'].items()
                if not(candidate.project.root/path).is_relative_to(candidate.root)}
        prior_files=external_files(previous['signature'])
        current_files=external_files(signature)
        if current_files != prior_files:
            # A remodel may replace an immutable asset reference. Unchanged
            # capture, rig and calibration bytes still bind both comparisons.
            roots = (candidate.project.root / 'input/object_assets',
                     candidate.project.workspace / 'object_assets')
            changed_paths = current_files.keys() ^ prior_files.keys()
            if any(current_files[path] != prior_files[path] for path in current_files.keys() & prior_files.keys()):
                return best
            if any(not any((candidate.project.root / path).resolve().is_relative_to(root) for root in roots)
                   for path in changed_paths):
                return best
            for path in prior_files.keys() - current_files.keys():
                previous_asset = candidate.project.root / path
                if not previous_asset.is_file() or sha(previous_asset) != prior_files[path]:
                    return best
        report['selection']=compare_fitting_scores(scores,old)
        if report['selection']['status']!='IMPROVED':
            return best
    folder=numbered_path(candidate.root/'fitting/checkpoints','checkpoint')
    folder.mkdir(parents=True)
    write(folder/'scene.yaml',candidate.scene);write(folder/'report.json',report)
    paths=set()
    for relative in signature['files']:
        path=candidate.project.root/relative
        if path.is_relative_to(candidate.root):paths.add(path)
    for name in ('metrics.json','reconstruction-config.yaml','review-config.yaml','fitting/codex-review.json','modeling/results.json','modeling/tasks.json'):
        path=candidate.root/name
        if path.is_file():paths.add(path)
    for name in ('fitting/final/previews','physics'):
        path=candidate.root/name
        if path.exists():paths.update(p for p in path.rglob('*')if p.is_file())
    files={}
    for path in paths:
        relative=path.relative_to(candidate.root).as_posix();target=folder/'files'/relative
        target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(path,target);files[relative]=sha(target)
    write(folder/'manifest.json',{'scores':scores,'signature':signature,'files':files,'authoring_run':run_identity(candidate),
        'scene_sha256':sha(folder/'scene.yaml'),'report_sha256':sha(folder/'report.json')})
    return folder


def restore_fitting(candidate,folder,*,keep_pending_review=False):
    """Validate all saved bytes before restoring only Candidate-owned files."""
    import shutil
    manifest=read(folder/'manifest.json')
    for name,key in (('scene.yaml','scene_sha256'),('report.json','report_sha256')):
        if sha(folder/name)!=manifest[key]:raise ValueError('Corrupt fitting checkpoint')
    for relative,digest in manifest['files'].items():
        target=(candidate.root/relative).resolve()
        if not target.is_relative_to(candidate.root.resolve())or sha(folder/'files'/relative)!=digest:
            raise ValueError('Corrupt fitting checkpoint file')
    for relative,digest in manifest['signature']['files'].items():
        path=candidate.project.root/relative
        if not path.is_relative_to(candidate.root)and sha(path)!=digest:
            raise ValueError('External input changed since fitting checkpoint')
    scene=read(folder/'scene.yaml')
    receipts=folder/'files/modeling/results.json'
    candidate.check_scope(scene,modeling_results=read(receipts) if 'modeling/results.json' in manifest['files'] else {})
    for relative in manifest['files']:
        target=candidate.root/relative;target.parent.mkdir(parents=True,exist_ok=True)
        if keep_pending_review and relative in ('review-config.yaml','modeling/tasks.json','modeling/results.json') and target.is_file():
            continue
        shutil.copyfile(folder/'files'/relative,target)
    candidate.save(scene)
    if candidate.project.signature(candidate.scene)!=manifest['signature']:raise ValueError('Fitting checkpoint signature mismatch')


def reconstruct(project,*,candidate,config=None,scene_state=None,max_modeling_calls=6,modeling_timeout_s=900,max_review_calls=3,recover_from_files=False):
    """Run Agent authoring with the existing Candidate and Codex lifecycle."""
    from .scene import identifier
    identifier(candidate)
    saved=project.root/'scratch/agent'/candidate/'review-config.yaml'
    if not saved.is_file():
        saved=project.root/'input/reconstruction.yaml'
    configured=copy.deepcopy(config if config is not None else read(saved) if saved.is_file() else {})
    previous=project.root/'scratch/agent'/candidate/'reconstruction.json'
    if previous.is_file() and read(previous).get('pipeline') not in (None,'codex-first/2','codex-workspace/1'):
        raise ValueError('이전 Reconstruction 기록입니다. Agent 작업은 새 Candidate로 생성하세요.')
    for entry in configured.get('objects', {}).values():
        if entry.get('asset_manifest') and entry.get('asset_selection') != 'agent':
            entry['asset_selection'] = 'user'
    if (previous.parent/'candidate.json').is_file():
        scene=Candidate(project,candidate).scene
    elif (project.root/'working/current_scene.yaml').is_file():
        scene=project.scene
    else:
        scene=None
    if scene is not None:
        for obj in scene['objects']:
            asset=obj.get('object_asset',{})
            if asset.get('user_selected'):
                manifest=scene['assets'][asset['manifest_asset']]['path']
                entry=configured.setdefault('objects',{}).setdefault(obj['id'],{'role':obj['role']})
                if entry.get('asset_manifest',manifest)!=manifest:
                    raise ValueError('Existing user-selected Asset Version differs: '+obj['id'])
                entry.update(asset_manifest=manifest,asset_selection='user')
    frozen = previous.with_name('reconstruction-config.yaml')
    resume_workspace = (previous.parent / 'workspace/run.json').is_file()
    if 'robot_rig' not in configured:
        source = read(frozen) if resume_workspace and frozen.is_file() else project.info
        if binding := source.get('robot_rig'):
            configured['robot_rig'] = copy.deepcopy(binding)
    binding = configured.get('robot_rig')
    if (not resume_workspace and isinstance(binding, dict) and binding.get('sha256')
            and not (project.root / binding['path']).exists()):
        from os.path import relpath
        from .evidence import resolve_robot_rig_manifest
        resolved = resolve_robot_rig_manifest(project, binding['path'], binding['sha256'])
        binding['path'] = relpath(resolved, project.root)
    if scene_state is not None:configured['scene_state_id']=scene_state
    if previous.is_file() and read(previous).get('pipeline') == 'codex-first/2':
        configured.update(max_modeling_calls=max_modeling_calls,modeling_timeout_s=modeling_timeout_s)
        if type(max_modeling_calls)is not int or not 1<=max_modeling_calls<=30:raise ValueError('Bounded Codex call budget required')
        if not 1<=modeling_timeout_s<=3600:raise ValueError('Bounded Codex deadline required')
    # Historical Runtime configuration is not an Agent execution input.
    configured.pop('runtimes',None)
    if 'mode' in configured.get('simulator',{}):
        raise ValueError('simulator.mode was removed; execution uses registered Native profiles')
    configured['agent_real2sim']=True
    if recover_from_files:
        configured['_recover_codex_from_files']=True
    return run_scene_agent(project,candidate=candidate,config=configured,scene_state=scene_state,
        run_modeling=True,max_modeling_calls=max_modeling_calls,
        modeling_timeout_s=modeling_timeout_s,max_review_calls=max_review_calls)


def run_scene_agent(project, **options):
    """Publish the selected Scene through the ordinary immutable Export path."""
    from .export import export_revision, verify_package
    from .registration import register_export
    from .scene import validate
    from .rendering import blender_environment
    from dataclasses import asdict
    with exclusive(project), blender_environment(project):
        path=project.root/'scratch/agent'/options['candidate']/'reconstruction.json'
        prior=read(path) if path.is_file() else {}
        if prior.get('pipeline')=='codex-first/2' or not options.get('run_modeling'):
            result=_refit_reconstruct(project,**options)
        else:
            from .agent_workspace import run_workspace
            refit=options.get('refit_only',False)
            result=run_workspace(project,candidate=options['candidate'],config=options.get('config') or {},
                scene_state=options.get('scene_state'),refit_only=refit)
        structural = bool(result.get('pipeline') == 'codex-workspace/1' and result.get('saved_draft')
                          and result['status'] == 'PARTIAL_DRAFT' and not options.get('refit_only'))
        if not structural:
            if not options.get('run_modeling') or result.get('draft') or not result.get('selected_checkpoint'):
                return result
            if result['status'] not in ('DRAFT_READY','VISUAL_DRAFT_REVIEWED','BEST_RESTORED_UNVERIFIED',
                                        'NEEDS_MORE_DATA','REVIEW_BUDGET_EXHAUSTED'):
                return result
        selected=Candidate(project,options['candidate'])
        scene=selected.scene
        metrics={'images': []} if structural else read(selected.root/'metrics.json')
        rendered={row['image_id'] for row in metrics['images'] if row.get('q_measured') is not None}
        guard_ids={row['image_id'] for row in metrics['images'] if row.get('split')=='validation'}
        raw_rows=[image for image in project.scene_evidence(scene)['images'] if image.get('id') in rendered
                  and image.get('snapshot_id')]
        if raw_rows:
            result['capture_selection']={'all':sorted({image['snapshot_id'] for image in raw_rows}),
                'validation':sorted({image['snapshot_id'] for image in raw_rows if image['id'] in guard_ids}),
                'image_sha256':sorted({image['sha256'] for image in raw_rows})}
        review_id = ('draft-' + digest(project.signature(scene))[:20] if structural
                     else result['selected_checkpoint'].rsplit('/',1)[-1])
        destination=selected.root/'exports'/('review-'+review_id)
        try:
            validate(scene,project.root,complete=True)
            native, required = agent_export_inputs(project,scene)
            if destination.exists():
                package=verify_package(destination)
                if read(destination/'provenance.json')['input_signature']!=project.signature(scene):
                    raise ValueError('Existing Review Package is bound to different Scene inputs')
                register_export(project,destination)
                identity=package.identity
            else:
                identity=export_revision(project,destination=destination,candidate=selected.name,
                    revision=selected.name+'-'+destination.name,allow_unvalidated=True,
                    required_files=required,native_options=native, **({'structural_draft': True} if structural else {}))
            result['review_package']={'path':str(destination),'identity':asdict(identity),
                'native_readiness':read(destination/'scene.json')['validation']['native_readiness']}
            if result.get('pipeline')=='codex-workspace/1':result['export_status']='REVIEW_PACKAGE_READY'
        except (ValueError,OSError,ImportError,RuntimeError) as error:
            result['needs']=[*result.get('needs',[]),'Native Export: '+str(error)]
            if result.get('pipeline')=='codex-workspace/1':result['export_status']='FAILED'
        write(selected.root/'reconstruction.json',result)
        return result


def agent_export_inputs(project,scene):
    from .scene import local_path
    from .capture import load_snapshots
    source=scene.get('robot_model') or {}
    captures=[i for i in project.scene_evidence(scene)['images'] if i.get('id') in
              scene.get('view_registrations',{}) and i.get('q_measured') is not None]
    if not source or not captures:
        return {},()
    image=captures[0]
    named=dict(zip(image['joint_names'],image['q_measured'],strict=True))
    order=(source.get('mapping') or {}).get('joint_order',source['joint_names'])
    if set(order)!=set(source['joint_names']) or len(order)!=len(source['joint_names']):
        raise ValueError('Encoder mapping and authored Robot joint names differ')
    native={'initial_joint_rad':[named[n] for n in order]}
    binding=source.get('capture_kinematics')
    if not binding:
        return native,()
    from robot_learning_workbench.robot.calibration import PrecisionMapper,mapper_from_metadata
    folder=local_path(project.root,image['capture_manifest']).parent
    manifest,_,_=load_snapshots(folder,scene_state=image['scene_state_id'])
    original=folder/manifest['robot']['path']
    if sha(original)!=binding['source_model_sha256'] or source['model_sha256']!=binding['target_model_sha256']:
        raise ValueError('Verified fixed Camera derivative changed before Export')
    profile=copy.deepcopy(mapper_from_metadata(source['mapping']).profile)
    if profile['urdf_sha256']!=binding['source_model_sha256']:
        raise ValueError('Encoder profile does not match the sealed Capture URDF')
    capture_binding=profile.get('runtime_model_binding')
    profile['runtime_model_binding']={'saved_urdf_sha256':profile['urdf_sha256'],
        'change':'verified_fixed_camera_links_only','persisted':False,
        'capture_runtime_model_binding':capture_binding}
    profile['urdf_sha256']=source['model_sha256']
    native['mapping']=PrecisionMapper(profile).metadata()
    return native,[{'source':str(original),'usage':'identity_evidence'}]


def _refit_reconstruct(project,*,candidate,config=None,scene_state=None,run_modeling=False,max_modeling_calls=6,modeling_timeout_s=900,max_review_calls=3,refit_only=False):
    """Keep the best comparable round even on Stop, child failure or budget exit."""
    best=[None];result=None;failure=None
    with exclusive(project):
        prior_path=project.root/'scratch/agent'/candidate/'reconstruction.json'
        prior=read(prior_path)if prior_path.is_file()else{}
        checkpoint=prior.get('selected_checkpoint')
        rollback=prior.get('draft_rollback')
        if prior.get('status') in ('RUNNING','FAILED','STOPPED') and rollback:
            from .scene import local_path
            current=Candidate(project,candidate)
            snapshot=local_path(project.root,rollback['path'])
            if not snapshot.is_relative_to(current.root/'fitting/reviews') or sha(snapshot)!=rollback['sha256']:
                raise ValueError('Invalid interrupted draft checkpoint')
            current.save(read(snapshot))
        if checkpoint:
            from pathlib import Path
            saved=Path(checkpoint).resolve()
            if not saved.is_relative_to(project.root/'scratch/agent'/candidate/'fitting/checkpoints'):
                raise ValueError('Checkpoint is outside this Candidate')
            if saved.is_dir():
                manifest=read(saved/'manifest.json')
                from .visual_evidence import run_identity
                current=Candidate(project,candidate)
                if manifest.get('authoring_run')==run_identity(current):
                    if prior.get('status')=='RUNNING' and prior.get('unfinished_experiment'):
                        restore_fitting(current,saved)
                    if project.signature(current.scene)==manifest['signature']:
                        best[0]=saved
        # A completed Stop can leave a late control message. Clear it only under the lock.
        project.control('resume')
        initial_result=None
        if best[0] is not None and (prior.get('failed_stage')=='CODEX_REVIEW' or prior.get('unfinished_experiment')):
            selected=Candidate(project,candidate)
            frozen=selected.root/'reconstruction-config.yaml'
            requested=config if config is not None else read(project.root/'input/reconstruction.yaml')
            if frozen.is_file()and _fitting_configuration(requested,refit_only)==read(frozen)and scene_state in(None,requested.get('scene_state_id')):
                restore_fitting(selected,best[0])
                initial_result=read(best[0]/'report.json')
        try:
            result=_run_experiments(project,candidate=candidate,config=config,scene_state=scene_state,
                run_modeling=run_modeling,max_modeling_calls=max_modeling_calls,modeling_timeout_s=modeling_timeout_s,
                max_review_calls=max_review_calls,refit_only=refit_only,best=best,initial_result=initial_result)
            return result
        except Exception as error:
            failure=error
            raise
        finally:
            if best[0] is not None:
                selected=Candidate(project,candidate)
                restored=selected.project.signature(selected.scene)!=read(best[0]/'manifest.json')['signature']
                path=selected.root/'reconstruction.json'
                final=result if result is not None else(read(path)if path.is_file()else {'status':'FAILED'})
                if failure is not None:final.update(status='STOPPED'if isinstance(failure,InterruptedError)else'FAILED',error=str(failure))
                pending=selected.root/'review-config.yaml'
                keep_pending=refit_only and final['status'] in ('STOPPED','FAILED') and pending.is_file() and bool(read(pending).get('refit_structural'))
                restore_fitting(selected,best[0],keep_pending_review=keep_pending)
                final['selected_checkpoint']=str(best[0]);final['restored_best']=restored
                final['input_signature']=project.signature(selected.scene)
                if restored:
                    final['latest_attempt']={k:copy.deepcopy(final[k])for k in ('stages','visual_review')if k in final}
                    saved=read(best[0]/'report.json');final['stages']=saved.get('stages',{})
                    final['observation_metrics']=saved.get('observation_metrics',[])
                    final.pop('visual_review',None)
                    if final.get('status')=='VISUAL_DRAFT_REVIEWED':final['status']='BEST_RESTORED_UNVERIFIED'
                write(path,final)
            path=project.root/'scratch/agent'/candidate/'reconstruction.json'
            if (path.parent/'candidate.json').is_file():
                final=read(path)if path.is_file()else(result or {'status':'FAILED'})
                if failure is not None:final.update(status='STOPPED'if isinstance(failure,InterruptedError)else'FAILED',error=str(failure),error_code=getattr(failure,'code',None))
                selected=Candidate(project,candidate)
                if project.state.get('candidate')==candidate:
                    final.setdefault('modeling_calls',project.state.get('codex_calls',0))
                    final.setdefault('review_calls',project.state.get('review_calls',0))
                final['resume']={'candidate':candidate,'available':selected.info['status']=='OPEN',
                    'input_signature':project.signature(selected.scene),'stage':project.state.get('stage'),
                    'completed_stages':[k for k,v in final.get('stages',{}).items()if v.get('status')in('RENDERED','COMPOSED_ESTIMATED','ASSETS_READY')],
                    'incomplete_stage':final.get('failed_stage')or project.state.get('stage')}
                from .visual_evidence import run_identity
                final['pipeline']='codex-first/2';final['authoring_run']=run_identity(selected)
                if final.get('status')in('FAILED','STOPPED'):
                    project.update(status=final['status'],stage=final.get('failed_stage')or project.state.get('stage'),
                        error=final.get('error'),error_code=final.get('error_code'),
                        task='Candidate and completed evidence retained; resume the unfinished stage')
                write(path,final)
                if result is not None:result.update(final)
                if final.get('pipeline')=='codex-first/2':
                    from .visual_evidence import record,finish_iteration,current_images
                    status=final.get('status')
                    if status in('STOPPED','FAILED'):finish_iteration(selected,status=status)
                    metrics=read(selected.root/'metrics.json')if(selected.root/'metrics.json').is_file()else{}
                    images=current_images(selected,kinds=('sim','side_by_side'),metrics=metrics)if metrics.get('input_signature')==project.signature(selected.scene)else[]
                    record(selected,'06_final_comparison','STOPPED'if status=='STOPPED'else'FAILED'if status=='FAILED'else'COMPLETE'if images else'NOT_VERIFIED',
                        images=images,files=[p for p in(path,selected.root/'metrics.json')if p.is_file()],
                        summary='Selected best actual Scene / '+str(status)+'; independent sensor, physics and Task verification remain separate',
                        details={'candidate_status':selected.info['status'],'selected_checkpoint':final.get('selected_checkpoint'),
                            'restored_best':final.get('restored_best',False),'unverified':final.get('needs',[])})


def _run_experiments(project,*,candidate,config=None,scene_state=None,run_modeling=False,max_modeling_calls=6,modeling_timeout_s=900,max_review_calls=3,refit_only=False,best=None,initial_result=None):
    """Prepare the first Scene, then let the Agent choose bounded experiments."""
    saved_config=project.root/'input/reconstruction.yaml'
    config=copy.deepcopy(config if config is not None else read(saved_config)if saved_config.is_file()else{})
    config['authoring_mode']='codex'
    if isinstance(max_modeling_calls,bool)or not isinstance(max_modeling_calls,int)or max_modeling_calls<0:
        raise ValueError('Nonnegative integer max_modeling_calls required')
    if isinstance(max_review_calls,bool)or not isinstance(max_review_calls,int)or max_review_calls<0:
        raise ValueError('Nonnegative integer max_review_calls required')
    previous_path=project.root/'scratch/agent'/candidate/'reconstruction.json'
    previous=read(previous_path)if previous_path.is_file()else{}
    from .visual_evidence import run_identity
    if previous and ((previous.get('pipeline')!='codex-first/2')or(previous.get('authoring_run')and previous['authoring_run']!=run_identity(Candidate(project,candidate)))):
        previous={}
    calls=previous.get('modeling_calls',0);reviews=previous.get('review_calls',0);history=previous.get('review_history',[])
    project.update(codex_calls=calls,review_calls=reviews,candidate=candidate)

    result=initial_result
    while True:
        if result is None:
            result=_reconstruct(project,candidate=candidate,config=config,scene_state=scene_state,refit_only=refit_only,
                                draft_enabled=run_modeling and max_review_calls>0)
            prepared=project.root/'scratch/agent'/candidate/'reconstruction-config.yaml'
            if prepared.is_file():
                config=read(prepared)

        if not run_modeling:return result
        result.update(modeling_calls=calls,review_calls=reviews,review_history=history)
        draft=result.get('draft')
        if not draft and result.get('stages',{}).get('codex_review',{}).get('status')=='WAITING_FOR_CODEX_REVIEW' and result['status']not in('FAILED','STOPPED'):
            best[0]=retain_fitting(Candidate(project,candidate),best[0],result)
            if best[0] is not None:
                result['selected_checkpoint']=str(best[0])
        if result['status']not in('WAITING_FOR_CODEX_ANALYSIS','WAITING_FOR_CODEX','WAITING_FOR_CODEX_SCENE'):
            review_stage=result.get('stages',{}).get('codex_review',{})
            result.update(review_calls=reviews,review_history=history)
            if draft and result['status'] not in ('FAILED','STOPPED') and (reviews>=max_review_calls or not draft['training_views']):
                config = _finish_draft_review(Candidate(project, candidate), config)
                result = None
                continue
            if review_stage.get('status')!='WAITING_FOR_CODEX_REVIEW' or result['status'] in ('FAILED','STOPPED'):
                write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
                return result
            if reviews>=max_review_calls:
                result.update(status='REVIEW_BUDGET_EXHAUSTED',stop_reason='max_review_calls')
                write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
                return result
            from .authoring import run_codex_modeling
            selected=Candidate(project,candidate)
            # Retain each evaluated Scene before a structural replacement.
            # This is a resumable checkpoint, not a claim of global optimum.
            import uuid
            folder=numbered_path(selected.root/'fitting/reviews','review')
            write(folder/'scene.yaml',selected.scene)
            write(folder/'metrics.json',read(selected.root/'metrics.json'))
            try:
                project.checkpoint()
                modeling_tasks(selected,config or read(project.root/'input/reconstruction.yaml'),None)
                project.update(status='RUNNING',stage='CODEX_REVIEW',codex_calls=calls,review_calls=reviews,task='Codex comparison judgment')
                judged=run_codex_modeling(selected,timeout_s=modeling_timeout_s,review_fitting=True)
            except Exception as error:
                if getattr(error,'remote_attempted',False):reviews+=1;project.update(review_calls=reviews)
                result.update(status='STOPPED'if isinstance(error,InterruptedError)else'FAILED',
                    failed_stage='CODEX_REVIEW',error=str(error),error_code=getattr(error,'code',None),modeling_calls=calls,review_calls=reviews,review_history=history)
                write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
                if isinstance(error,InterruptedError):return result
                raise
            reviews+=1;project.update(review_calls=reviews);decision=judged['decision'];history.append(decision)
            write(folder/'decision.json',judged)
            result.update(review_calls=reviews,review_history=history,visual_review=decision)
            action=decision['action']
            if draft and action in ('complete','build_assets'):
                groups=decision['scene_plan']['asset_groups'] if action=='build_assets' else ()
                config = _finish_draft_review(selected, config, next_batch=groups,
                                              feedback=judged.get('feedback'))
                result = None
                continue
            if action in ('complete','needs_data'):
                if action=='needs_data':
                    result['needs']=list(dict.fromkeys([*result.get('needs',[]),decision['reason']]))
                result.update(status='VISUAL_DRAFT_REVIEWED'if action=='complete'and not result.get('needs')else'NEEDS_MORE_DATA',physical_verified=False)
                write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
                return result
            prior_config=config
            config=copy.deepcopy(config or read(project.root/'input/reconstruction.yaml'))
            if action in ('inspect_assets','observe','probe_physics','preview_asset','compare_views'):
                key=digest([project.signature(selected.scene),action,sorted(decision['objects']),
                            sorted(decision['evidence']),decision.get('scene_plan')])
                prior_tool=next((step for step in history[:-1] if step.get('experiment_key')==key),None)
                if prior_tool:
                    decision['experiment_result']={'status':'ALREADY_EVALUATED','prior':prior_tool['experiment_result']}
                else:
                    decision['experiment_key']=key
                    try:
                        project.update(stage='AGENT_EXPERIMENT',task=action)
                        decision['experiment_result']=_inspect_scene(selected,decision,folder,config)
                    except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as error:
                        if isinstance(error, InterruptedError):
                            raise
                        decision['experiment_result']={'status':'REJECTED','reason':str(error)}
                write(folder/'decision.json',judged)
                write(selected.root/'fitting/experiment.json',decision['experiment_result'])
                write(selected.root/'reconstruction.json',result)
                continue
            if action in ('numeric','fit'):
                plan=decision.get('scene_plan')
                if action=='fit':
                    key=digest([project.signature(selected.scene),'fit',sorted(plan['targets']),sorted(decision['evidence'])])
                    previous_fit=next((step for step in history[:-1] if step.get('experiment_key')==key),None)
                    if previous_fit:
                        plan=None
                        decision['experiment_result']={'status':'ALREADY_EVALUATED','prior':previous_fit['experiment_result']}
                    else:
                        decision['experiment_key']=key
                        try:
                            plan,fit=_fit_experiment(selected,decision)
                        except ValueError as error:
                            plan,fit=None,{'status':'REJECTED','reason':str(error)}
                        decision['experiment_result']=fit
                    write(folder/'decision.json',judged)
                    write(selected.root/'fitting/experiment.json',decision['experiment_result'])
                    write(selected.root/'reconstruction.json',result)
                    if plan is None:
                        continue
                if plan is None:
                    result.update(status='NEEDS_MORE_DATA',needs=['Codex correction omitted a concrete Scene plan; no Depth solver was executed'])
                    write(selected.root/'reconstruction.json',result);return result
                if config.get('agent_real2sim') and refit_only:
                    from .authoring import constrain_agent_alignment_plan
                    plan,rejected=constrain_agent_alignment_plan(selected.scene,plan)
                    if rejected:
                        decision['rejected_camera_edits']=rejected
                        write(folder/'decision.json',judged)
                        if action=='fit':
                            decision['experiment_result']={**decision['experiment_result'],
                                'status':'REJECTED','reason':'Joint solution exceeds the recorded camera protection'}
                            write(selected.root/'fitting/experiment.json',decision['experiment_result'])
                            write(selected.root/'reconstruction.json',result)
                            continue
                        if not any(plan.get(key) for key in ('object_poses','cameras','robot_base','lighting','physics','support_anchors')):
                            result.update(status='NEEDS_MORE_DATA',needs=plan['needs'])
                            write(selected.root/'reconstruction.json',result)
                            return result
                config['scene_plan']=plan
            elif action=='remodel':
                if calls>=max_modeling_calls:
                    result.update(status='WAITING_FOR_CODEX',stop_reason='max_modeling_calls')
                    write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
                    return result
                if refit_only:
                    from .editing import remodelable
                    allowed={o['id'] for o in selected.scene['objects'] if remodelable(selected.scene,o)}
                    if set(decision['objects']) - allowed:
                        result.update(status='NEEDS_MORE_DATA',needs=['Remodel request targets a protected Robot or attachment'])
                        write(selected.root/'reconstruction.json',result)
                        return result
                    config['refit_structural']=True
                config['fitting_feedback']=judged.get('feedback',{})
                for name in decision['objects']:
                    if name not in config.get('objects',{}):raise ValueError('No modeling configuration for '+name)
                    _remodel_target(selected,name,config)
                    spec=config['objects'][name]
                    spec.pop('asset_manifest',None)
                    spec.update(modeling_action='new',modeling_request_id='review_'+uuid.uuid4().hex)
                    spec['modeling_notes']=str(spec.get('modeling_notes',''))+'\nFitting review: '+decision['reason']
            from .visual_evidence import start_iteration, finish_iteration
            start_iteration(selected,decision)
            if action in ('numeric','fit','accept_asset','bind_observations') and config.get('agent_real2sim'):
                from .authoring import apply_scene_plan
                from .initialization import project_supports
                working={**result,'status':'RUNNING','unfinished_experiment':action}
                if draft:
                    snapshot=folder/'scene.yaml'
                    working['draft_rollback']={'path':snapshot.relative_to(project.root).as_posix(),
                                               'sha256':sha(snapshot)}
                write(selected.root/'reconstruction.json',working)
                project.update(status='RUNNING',stage='FITTING',task='Testing Agent change against Native observations')
                old_best=best[0]
                previous_scene = selected.scene if draft else None
                try:
                    if action=='accept_asset':
                        _accept_asset_preview(selected,decision,history,config)
                    elif action=='bind_observations':
                        _bind_observations(selected,decision,history)
                    else:
                        apply_scene_plan(selected,plan,scene_state=config.get('scene_state_id'),
                                         image_ids=config.get('image_ids'),capture_layouts=config.get('capture_layouts',[]),agent=True)
                    scene,_=project_supports(selected.scene,config.get('fitting',{}).get('supports'),project.root,allow_incomplete=True)
                    selected.save(scene)
                    trial=_evaluate_scene(selected,config,copy.deepcopy(result),refit_only=refit_only,
                                          finish_evidence=False)
                    if not draft and trial['status']!='DRAFT_READY':
                        raise ValueError('; '.join(trial['needs']))
                    if action=='fit':
                        trial['stages']['fitting']['solver_executed']=True
                        trial['stages']['fitting']['joint_fit']=decision['experiment_result']
                        if refit_only:
                            trial['stages']['pair_comparison'].update(solver_executed=True,
                                scope='Native observation comparison after joint landmark fitting')
                    trial_metrics=read(selected.root/'metrics.json')
                    write(folder/'trial-metrics.json',trial_metrics)
                    # A verified observation changes the evaluation basis,
                    # while leaving every Scene pose and asset unchanged.
                    if not draft:
                        best[0]=retain_fitting(selected,None if action=='bind_observations' else old_best,trial) or old_best
                        selection=trial.get('selection')
                        if selection:
                            write(folder/'trial-selection.json',selection)
                        if best[0] is None or best[0]==old_best:
                            raise ValueError(selection['reason'] if selection else 'No comparable checkpoint improvement')
                        trial['selected_checkpoint']=str(best[0])
                    elif not trial['draft']['training_views']:
                        raise ValueError('; '.join(trial['needs']))
                    finish_iteration(selected)
                    result=trial
                    decision['experiment_result']={**decision.get('experiment_result',{}),
                        'status':'DRAFT_RENDERED' if draft else 'RETAINED'}
                    if draft:
                        # The saved Candidate already contains the approved edits.
                        config['scene_plan']={'object_poses':[],'cameras':[],'needs':trial['needs']}
                        write(selected.root/'review-config.yaml',config)
                except ValueError as error:
                    config=prior_config
                    if draft:
                        selected.save(previous_scene)
                        result=_evaluate_scene(selected,config,copy.deepcopy(result),refit_only=refit_only)
                    elif best[0] is None:
                        raise
                    else:
                        restore_fitting(selected,best[0])
                    finish_iteration(selected,status='NOT_VERIFIED')
                    decision['experiment_result']={**decision.get('experiment_result',{}),
                                                   'status':'REJECTED','reason':str(error)}
                write(selected.root/'fitting/experiment.json',decision['experiment_result'])
                write(folder/'decision.json',judged)
                write(selected.root/'reconstruction.json',result)
                continue
            write(selected.root/'review-config.yaml',config)
            result=None
            continue
        if calls>=max_modeling_calls:
            result['stop_reason']='max_modeling_calls'
            write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
            return result
        from .authoring import run_codex_modeling
        try:
            project.checkpoint()
            project.update(status='RUNNING',stage='SCENE_COMPOSITION'if result['status']=='WAITING_FOR_CODEX_SCENE'else'CODEX_MODELING'if result['status']=='WAITING_FOR_CODEX'else'CODEX ANALYSIS',codex_calls=calls,review_calls=reviews,task='Codex execution')
            kwargs={'compose_scene':True}if result['status']=='WAITING_FOR_CODEX_SCENE'else{}
            if result.get('choose_asset_batch') and max_modeling_calls-calls>=4:
                kwargs['choose_asset_batch'] = True
            if result.get('draft_asset_batch'):
                kwargs['asset_batch'] = result['draft_asset_batch']
            modeled=run_codex_modeling(Candidate(project,candidate),timeout_s=modeling_timeout_s,**kwargs)
        except Exception as error:
            if getattr(error,'remote_attempted',False):calls+=1;project.update(codex_calls=calls)
            status='STOPPED'if isinstance(error,InterruptedError)else'FAILED'
            result.update(status=status,error=str(error),error_code=getattr(error,'code',None),failed_stage='CODEX_SCENE'if result.get('status')=='WAITING_FOR_CODEX_SCENE'else'CODEX_MODELING',modeling_calls=calls,review_calls=reviews,review_history=history)
            write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
            project.update(status=status,stage='CODEX_MODELING',error=str(error),task='Candidate retained; resume reconstruction')
            if isinstance(error,InterruptedError):return result
            raise
        if not modeled.get('reused'):calls+=1
        project.update(codex_calls=calls,review_calls=reviews)
        if modeled['status']=='ANALYZED_OBJECT_PROPOSALS'and modeled.get('objects')=={}:
            result.update(status='NEEDS_MORE_DATA',needs=modeled.get('needs',[]),modeling_calls=calls,modeling=modeled)
            write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
            project.update(status='NEEDS_MORE_DATA',needs=result['needs'],task='Scene analysis requires additional evidence')
            return result
        if modeled['status']not in('REGISTERED_UNVALIDATED','ASSETS_READY','ANALYZED_OBJECT_PROPOSALS','SCENE_COMPOSED'):
            result.update(status=modeled['status'],modeling_calls=calls,modeling=modeled)
            write(project.root/'scratch/agent'/candidate/'reconstruction.json',result)
            return result
        # Analysis writes the typed plan through the existing configuration
        # owner. Continue with that plan, never the stale caller snapshot.
        saved=project.root/'scratch/agent'/candidate/'review-config.yaml'
        if not saved.is_file():saved=project.root/'input/reconstruction.yaml'
        if modeled.get('configuration'):
            from pathlib import Path
            response=Path(modeled['configuration']).resolve()
            if not response.is_relative_to(project.root):raise ValueError('Modeled configuration is outside Project')
            saved=response
        if saved.is_file() and(not reviews or modeled['status'] in ('ANALYZED_OBJECT_PROPOSALS','SCENE_COMPOSED')):config=read(saved)
        result=None


def _finish_draft_review(candidate, config, *, next_batch=(), feedback=None):
    """Advance to more geometry while keeping the existing poses and cameras."""
    config = copy.deepcopy(config)
    if next_batch:
        config['draft_asset_batch'] = list(next_batch)
    else:
        config['draft_review_complete'] = True
        config.pop('draft_asset_batch', None)
    if feedback:
        config['fitting_feedback'] = feedback
    config.pop('draft_review_plan', None)
    config.pop('scene_plan', None)
    write(candidate.root/'review-config.yaml', config)
    return config


def _fit_experiment(candidate, decision):
    from .calibration.geometry import fit_groups
    from .observations import annotation_evidence
    scene=candidate.scene
    targets=decision['scene_plan']['targets']
    fitted,report=fit_groups(candidate.project,scene,targets,decision['evidence'])
    if report['status']!='IMPROVED':
        return None,report
    evidence=['Joint landmark reprojection; '+', '.join(report['observation_ids'])]
    images=[row for row in annotation_evidence(candidate.project,scene)['images']
            if row.get('id') in report['observation_ids']]
    camera_ids={target.split(':',1)[1] for target in targets if target.split(':',1)[0] in ('camera','intrinsics','distortion')}
    object_ids={target.split(':',1)[1] for target in targets if target.startswith('object:')}
    plan={'needs':[],'lighting':None,'cameras':[],'object_poses':[]}
    for camera in fitted['cameras']:
        if camera['id'] in camera_ids:
            plan['cameras'].append({**{key:camera[key] for key in ('id','frame','resolution')},
                **{key:camera[key]['value'] for key in ('pose','K','distortion')},
                'image_ids':[row['id'] for row in images if row['camera']==camera['id']], 'evidence':evidence})
    for obj in fitted['objects']:
        if obj['id'] in object_ids:
            plan['object_poses'].append({'id':obj['id'],'pose':obj['pose']['value'],
                'image_ids':[row['id'] for row in images if row.get('comparison_scope','full_scene')=='full_scene'
                             or obj.get('robot_attachment')],'evidence':evidence})
    if 'base:robot_base' in targets:
        plan['robot_base']={'pose':fitted['frames']['robot_base']['transform']['value'],
                            'image_ids':report['observation_ids'],'evidence':evidence}
    return plan,report


def _remodel_target(candidate, name, config):
    from .editing import remodelable
    scene=candidate.scene
    obj=next((row for row in scene['objects'] if row['id']==name),None)
    spec=config.get('objects',{}).get(name,{})
    if (obj is None or not remodelable(scene,obj) or obj.get('object_asset',{}).get('user_selected')
            or (spec.get('asset_manifest') and spec.get('asset_selection')!='agent')):
        raise ValueError('Protected or user-selected Asset Version: '+name)
    return obj


def _bind_observations(candidate, decision, history):
    from pathlib import Path
    from .observations import bind_landmarks, commit_observation_proposals
    plan=decision['scene_plan']
    if 'landmarks' in plan:
        decision['experiment_result']=bind_landmarks(candidate,plan['landmarks'],decision['evidence'])
        return
    prior=next((step['experiment_result'] for step in reversed(history[:-1])
                if step['action']=='observe' and step.get('experiment_result',{}).get('status')=='PROPOSED'),None)
    if prior is None:
        raise ValueError('Obtain image proposals before binding observations')
    path=candidate.project.root/prior['proposal_file']
    if sha(path)!=prior['proposal_sha256']:
        raise ValueError('Image proposal receipt changed')
    allowed={row['id'] for row in prior['proposals'] if row['image_id'] in decision['evidence']}
    options=plan['selections']
    if any(row.get('proposal_id') not in allowed for row in options):
        raise ValueError('Select proposals from the shown training images')
    selections=[{key:value for key,value in row.items() if value is not None} for row in options]
    decision['experiment_result']=commit_observation_proposals(candidate.project,Path(path),selections=selections)


def _accept_asset_preview(candidate, decision, history, config):
    from .rendering import register_object_preview
    from .object_assets import instance_operation
    name=decision['objects'][0]
    obj=_remodel_target(candidate,name,config)
    ready=next((step['experiment_result'] for step in reversed(history[:-1])
                if step['action']=='preview_asset' and step['objects']==[name]
                and step.get('experiment_result',{}).get('status')=='PREVIEW_READY'),None)
    if ready is None:
        raise ValueError('Review a completed Blender preview before accepting an asset')
    path=ready['receipt']
    if sha(path)!=ready['receipt_sha256']:
        raise ValueError('Preview receipt changed')
    generation='review_'+ready['receipt_sha256']
    asset=register_object_preview(candidate,path,name,asset_id=obj.get('object_asset',{}).get('asset_id'),
                                  generation_id=generation)
    results=candidate.root/'modeling/results.json'
    records=read(results) if results.is_file() else {'schema':'real2sim.modeling-results/2','groups':{},'assets':{}}
    receipt={'request_id':asset.get('generation_request_id'),'request_status':'REGISTERED','members':[name],
             'manifest':asset['manifest'],'manifest_sha256':sha(candidate.project.root/asset['manifest'])}
    if receipt not in records.setdefault('history',[]):
        records['history'].append(receipt)
        write(results,records)
    operation=instance_operation(candidate.project,asset['manifest'],name,user_selected=False)
    candidate.edit([{**operation,'op':'use_object_asset'}])
    decision['experiment_result']={'asset_id':asset['asset_id'],'version':asset['version']}


def _inspect_scene(candidate, decision, folder, config):
    project=candidate.project
    scene=candidate.scene
    if decision['action']=='compare_views':
        metrics=read(candidate.root/'metrics.json')
        if metrics['input_signature']!=project.signature(scene):
            raise ValueError('Native comparison inputs changed')
        ids=set(decision['evidence']);names=set(decision['objects'])
        rows=[{**row,'objects':[obj for obj in row.get('objects',[])
                                if not names or obj.get('object_id') in names]}
              for row in metrics['images'] if row['image_id'] in ids and row['split']=='train']
        if {row['image_id'] for row in rows}!=ids:
            raise ValueError('Select available training comparisons')
        result={'status':'REUSED_NATIVE_COMPARISONS','views':rows}
        crops=(decision.get('scene_plan') or {}).get('crops', [])
        if crops:
            from PIL import Image
            from .scene import identifier
            previews=candidate.root/'fitting'/('draft' if metrics.get('draft') else 'final')/'previews'
            result['references']=[]
            for index, crop in enumerate(crops):
                image_id=identifier(crop['image_id'])
                if image_id not in ids:
                    raise ValueError('Select a training comparison for each crop')
                left, top, right, bottom = crop['xyxy']
                for kind in ('real', 'sim'):
                    with Image.open(previews/image_id/(kind+'.png')) as rgb:
                        if not (0 <= left < right <= rgb.width and 0 <= top < bottom <= rgb.height):
                            raise ValueError('Crop lies outside the rendered observation')
                        output=folder/f'crop_{index}_{kind}.png'
                        rgb.crop((left,top,right,bottom)).save(output)
                    result['references'].append({'kind':kind,'image_id':image_id,'source_xyxy':crop['xyxy'],
                                                 'path':str(output),'sha256':sha(output)})
        return result
    if decision['action']=='preview_asset':
        from .rendering import author_object_assets
        name=decision['objects'][0]
        obj=_remodel_target(candidate,name,config)
        script=folder/'author.py'
        script.write_text(decision['scene_plan']['blender_source'],encoding='utf-8')
        dims=obj['dimensions']
        measured=dims if dims['provenance'] in ('measured','calibrated') else dims.get('constraints')
        preview=author_object_assets(candidate,script,[name],{name:measured},preview_only=True)
        return {'status':preview['status'],'receipt':preview['receipt'],'receipt_sha256':sha(preview['receipt']),
                'geometry':preview['objects'][name],
                'references':[{'kind':kind,'path':path,'sha256':sha(path)}
                              for kind,path in preview['previews'][name].items()]}
    if decision['action']=='probe_physics':
        from .rendering import render_scene
        from .validation import physics_probe
        from .visual_evidence import record
        engine=config.get('fitting',{}).get('engine','mujoco')
        report=physics_probe(project,render_scene(scene),folder/'physics',engine=engine)
        files=[p for p in (folder/'physics').rglob('*.json') if p.is_file()]
        ran=report.get('mujoco',{}).get('steps',0) or report.get('isaac',{}).get('physics_steps',0)
        record(candidate,'05_physics','COMPLETE' if ran else 'NOT_VERIFIED',
               files=files,summary='Candidate passive physics probe',details=report)
        rows={}
        for name in ('mujoco','isaac'):
            rows[name]={key:value for key,value in report.get(name,{}).items()
                        if key in ('status','steps','physics_steps','settled','initial_penetrations','final_penetrations')}
            for kind in ('initial_penetrations','final_penetrations'):
                if kind in rows[name]:
                    rows[name][kind]=rows[name][kind][:12]
        return {**rows,'status':report.get('status'),'scope':report.get('scope'),'needs':report.get('needs',[])}
    if decision['action']=='observe':
        import hashlib
        from .observations import propose_observations
        report=propose_observations(project,candidate=candidate.name,
                                    options={'observation_ids':decision['evidence']})
        receipt=project.root/report['proposal_file']
        references=[]
        for image_id in decision['evidence']:
            preview=receipt.parent/(hashlib.sha256(image_id.encode()).hexdigest()[:20]+'_preview.png')
            if preview.is_file():
                references.append({'kind':image_id,'path':str(preview),'sha256':sha(preview)})
        return {**report,'proposals':report['proposals'][:30],'references':references,
                'proposal_sha256':sha(receipt)}
    from .scene import support_relations
    names=set(decision['objects'])
    objects=[{key:row[key] for key in ('id','frame','role','dimensions','pose','visual','collision','physics')}
             for row in scene['objects'] if not names or row['id'] in names]
    return {'status':'INSPECTED','objects':objects,'supports':support_relations(scene)}


def captured_robot(candidate,images,*,scene=None):
    """Reuse archived URDF/FK/Mapping in the Candidate without editing Current."""
    from .scene import local_path,value
    from .calibration.geometry import reference_geometry,reference_model
    from .evidence import asset_importer
    from .capture import load_snapshots
    import numpy as np
    publish = scene is None
    if publish:
        scene=candidate.scene
    if scene.get('robot_model'):return {'status':'EXISTING_MODEL'}
    image=next((i for i in images if i.get('capture_manifest')and i.get('q_measured')is not None),None)
    if image is None:return {'status':'UNRESOLVED','needs':['No mapped Robot Capture; relative RGB analysis remains available']}
    root=local_path(candidate.project.root,image['capture_manifest']).parent
    manifest,_,_=load_snapshots(root,scene_state=image['scene_state_id'])
    model=root/manifest['robot']['path'];joints=dict(zip(image['joint_names'],image['q_measured']))
    scene['frames']['robot_base']={'parent':'world','transform':value(np.eye(4).tolist(),'estimated',['robot-base coordinate gauge, not measured World registration'])}
    importer=asset_importer(candidate.project,scene)
    if model.suffix.lower()=='.urdf':objects,fk=reference_geometry(model,joints,importer)
    else:objects,fk=reference_model(model,joints,importer,candidate.root/'robot_reference')
    scene['objects'].extend(objects)
    for name,pose in fk.items():scene['frames']['robot_link_'+name]={'parent':'robot_base','transform':value(pose.tolist(),'derived',['recorded measured-q FK'])}
    scene['robot_model']={'format':'urdf'if model.suffix.lower()=='.urdf'else'mjcf','path':model.relative_to(candidate.project.root).as_posix(),
        'model_sha256':sha(model),'source_robot_sha256':manifest.get('source_robot_sha256'),'joint_names':image['joint_names'],
        'mapping':manifest['joint_mapping'],'mapping_verified':False,'joint_coordinate_status':'RECORDED_MODEL_RAD; physical verification unchanged'}
    if publish:
        candidate.save(scene)
    return {'status':'IMPORTED_REFERENCE','model_sha256':sha(model),'physical_verified':False,'scope':'recorded model/mapping; no control or Calibration approval'}


def bind_agent_captures(candidate, captures, rig_path=None):
    """Verify that the Scene Robot can replay each sealed image at recorded q."""
    from .evidence import load_robot_rig
    scene=candidate.scene
    rig=load_robot_rig(rig_path) if rig_path else None
    accepted, model=check_agent_captures(candidate.project,scene,captures,rig)
    if accepted and not scene.get('robot_model') and not rig:
        captured_robot(candidate,[image for image in captures if image['id'] in accepted],scene=scene)
    if scene.get('robot_model'):
        scene['robot_model'].update(model)
    candidate.save(scene)
    return accepted


def check_agent_captures(project, scene, captures, rig=None, *, target_model_path=None):
    """Check measured-q, archive and Rig identity without importing or saving."""
    from .scene import local_path
    from .capture import alignment_rig_binding, load_snapshots
    from .observations import camera_type, view_quality_reasons
    model=dict(scene.get('robot_model') or {})
    sessions={row['path']:row['sha256'] for row in project.read_evidence(resolve=False).get('capture_sessions', [])}
    archives={}
    accepted=[]
    for image in captures:
        if image.get('split')!='train' or view_quality_reasons(image):
            continue
        key=image['capture_manifest']
        if key not in archives:
            path=local_path(project.root,key)
            if sha(path)!=sessions.get(key):
                raise ValueError('Initial Capture manifest differs from registered evidence')
            folder=path.parent
            manifest, samples, _=load_snapshots(folder,scene_state=image['scene_state_id'])
            if manifest.get('pair_scene_identity'):
                raise ValueError('Choose an original Scene Prepare Capture for initial placement')
            source_sha=manifest['files'][manifest['robot']['path']]
            mapping=manifest['joint_mapping']
            if not model and not rig:
                model={'model_sha256':source_sha,'joint_names':manifest['joint_names']}
            if model.get('mapping',mapping)!=mapping:
                raise ValueError('Agent Capture set mixes different Robot coordinate bindings')
            if source_sha!=model['model_sha256']:
                if not rig:
                    raise ValueError('Initial Capture requires the archived Robot or a verified Rig')
                binding=alignment_rig_binding(project,scene,manifest,folder,rig,target_model_path=target_model_path)
                if model.get('capture_kinematics',binding)!=binding:
                    raise ValueError('Agent Capture set mixes different Robot models')
                model['capture_kinematics']=binding
            elif model.get('capture_kinematics') or manifest['joint_names']!=model['joint_names']:
                raise ValueError('Agent Capture set differs from the selected Robot coordinate binding')
            model['mapping']=mapping
            archives[key]=(folder,source_sha,mapping['sha256'],manifest['joint_names'],manifest['joint_units'],
                           {row['id']:row for row in manifest['cameras']},
                           {(sample['id'],row['camera']):row for sample in samples for row in sample['images']})
        folder, source_sha, mapping_sha, names, units, cameras, rows=archives[key]
        row=rows.get((image['snapshot_id'],image['camera']))
        if (not row or image['q_measured']!=row['q_measured'] or sha(folder/row['path'])!=image['sha256']
                or image['mapping_sha256']!=mapping_sha or image['robot_model_sha256']!=source_sha
                or image['joint_names']!=names or image['joint_units']!=units or units!=['rad']*len(names)
                or camera_type(image)!=camera_type({**cameras[image['camera']], 'camera':image['camera']})
                or image['resolution']!=row['resolution'] or image['timestamp_ns']!=row['timestamp_ns']):
            raise ValueError('Agent Capture RGB or measured q differs from the sealed record')
        accepted.append(image['id'])
    return accepted,model


def pair_source(project,images):
    """Resolve one manifest-covered authored Revision; never substitute Current."""
    import copy
    from dataclasses import asdict
    from pathlib import Path
    from .scene import local_path,validate
    from .export import verify_package
    identities=[];baselines=[]
    for image in images:
        baseline=copy.deepcopy(image['runtime_baseline'])
        if baseline.get('pair_path'):
            path=local_path(project.root,baseline['pair_path'])
            if not path.is_file()or sha(path)!=baseline.get('pair_sha256'):
                return None,None,'PAIR_SOURCE_MISMATCH','Recorded Pair SHA mismatch'
            pair=read(path)
            if baseline.get('scene_identity')and baseline['scene_identity']!=pair.get('scene_identity'):
                return None,None,'PAIR_SOURCE_MISMATCH','Registered and archived Pair source identities disagree'
            baseline.update({k:pair[k]for k in('scene_identity','source_scene','joint_mapping')if k in pair})
        baselines.append(baseline);identity=baseline.get('scene_identity')
        if not identity or set(identity)!={'scene_id','revision','manifest_sha256'}:
            return None,None,'PAIR_SOURCE_UNRESOLVED','Pair lacks a complete source Scene identity'
        if baseline.get('workspace_context',{}).get('content_sha256')!=identity['manifest_sha256']:
            return None,None,'PAIR_SOURCE_MISMATCH','Pair source identity disagrees with its recorded manifest'
        hint=baseline.get('source_scene',{})
        if hint.get('identity',identity)!=identity:return None,None,'PAIR_SOURCE_MISMATCH','Pair source locator identity mismatch'
        identities.append(identity)
    if any(i!=identities[0]for i in identities):return None,None,'PAIR_SOURCE_MISMATCH','Select one source Revision per refit group'
    identity=identities[0]
    paths=[project.root/r['path']for r in project.info.get('execution_packages',[])]
    paths.extend(p.parent for p in (project.root/'exports').glob('*/scene.json'))
    paths.extend(p.parent for p in (project.root/'input/refit_sources').glob('*/scene.json'))
    for baseline in baselines:
        hint=baseline.get('source_scene',{}).get('package_path')
        if hint:
            path=Path(hint)
            if path.resolve().is_relative_to(project.root):paths.append(path)
    failures=[]
    for path in dict.fromkeys(paths):
        try:
            if sha(path/'manifest.json')!=identity['manifest_sha256']:continue
            package=verify_package(path)
            if asdict(package.identity)!=identity:raise ValueError('Scene identity differs from Pair')
            if 'authored_scene.json'not in{f.path for f in package.files}:raise ValueError('Source Revision has no manifest-covered authored Scene')
            for baseline in baselines:
                expected=baseline.get('source_scene',{}).get('authored_scene_sha256')
                if expected and expected!=sha(path/'authored_scene.json'):raise ValueError('Pair authored Scene SHA mismatch')
            scene=copy.deepcopy(read(path/'authored_scene.json'))
            for asset in scene['assets'].values():asset['path']=local_path(path,asset['path']).relative_to(project.root).as_posix()
            if scene.get('robot_model'):
                model=scene['robot_model'];model['path']=local_path(path,model['path']).relative_to(project.root).as_posix()
                for image,baseline in zip(images,baselines):
                    if image.get('joint_names')!=model['joint_names']:raise ValueError('Pair measured joint order differs from source Revision')
                    if image.get('robot_model_sha256')!=model['model_sha256']:
                        # Reuse the package's existing baked Geometry binding. The
                        # measured coordinate model and baked FK model can differ;
                        # this never permits arbitrary SHA aliases or q offsets.
                        bound=[r for r in package.calibration['records'].values()if r['kind']=='robot_residual'
                            and r['application']['mode']=='baked'and r.get('source_model_sha256')==image.get('robot_model_sha256')
                            and r.get('execution_model_sha256')==model['model_sha256']]
                        if len(bound)!=1:raise ValueError('Pair measured Robot model differs from source Revision without a verified baked binding')
                    mapping=baseline.get('joint_mapping')
                    if not mapping or mapping.get('sha256')!=image.get('mapping_sha256'):raise ValueError('Pair mapping identity mismatch')
                    from .capture import mapping_coordinates_equal
                    if model.get('mapping')and not mapping_coordinates_equal(model['mapping'],mapping):raise ValueError('Source Revision mapping differs from Pair')
            # Source geometry/assets are immutable; derived fitting inputs belong to the new layout.
            for key in('reconstruction_observations','derived_observations','view_registrations','camera_predictions','reconstruction_configuration'):
                scene.pop(key,None)
            validate(scene,project.root,complete=True)
            record={'identity':identity,'path':path.relative_to(project.root).as_posix(),
                'authored_scene_sha256':sha(path/'authored_scene.json')}
            return scene,record,None,None
        except (ValueError,OSError,KeyError)as error:failures.append(str(error))
    return None,None,'PAIR_SOURCE_UNRESOLVED','Verified source Revision unavailable: '+'; '.join(failures)


def select_refit_pairs(project, *, capture_ids=None, scene_state=None, source_identity=None):
    """Resolve the complete requested Snapshot set before layout/source filtering.

    Metadata-only for the UI; refit_pairs still verifies RGB, Pair and native
    package/model/mapping closure before creating or changing a Candidate.
    """
    def unavailable(code,reason):return {'status':'NEEDS_MORE_DATA','code':code,'needs':[reason]}
    explicit=capture_ids is not None
    if explicit:
        if not isinstance(capture_ids,(list,tuple))or not capture_ids or any(not isinstance(n,str)or not n for n in capture_ids):
            return unavailable('PAIR_SOURCE_UNRESOLVED','Select a nonempty set of recorded Capture IDs')
        requested=set(capture_ids)
        ids = {row['id'] for row in project.read_evidence(resolve=False)['images']
               if row.get('id') and row.get('snapshot_id') in requested}
        try:images=project.read_evidence(image_ids=ids)['images']
        except (ValueError,OSError)as error:return unavailable('PAIR_SOURCE_MISMATCH','Recorded Pair reference is invalid: '+str(error))
        if requested!={i.get('snapshot_id')for i in images}:
            return unavailable('PAIR_SOURCE_UNRESOLVED','Selected Capture IDs are missing from registered observations')
        if any(not i.get('id')or not i.get('scene_state_id')or not i.get('runtime_baseline')for i in images):
            return unavailable('PAIR_SOURCE_UNRESOLVED','Selected Capture lacks image, Layout or Pair metadata')
        for name in requested:
            archives={(i.get('session_id'),i.get('capture_manifest'))for i in images if i['snapshot_id']==name}
            if len(archives)!=1:return unavailable('PAIR_SOURCE_MISMATCH','Capture ID is ambiguous across recorded archives')
    else:
        # The existing CLI can select a complete group by an explicit layout.
        # The UI always supplies IDs and cannot fall back to the latest layout.
        if not scene_state:return unavailable('PAIR_LAYOUT_MISMATCH','Select Capture IDs or an explicit Scene Layout')
        from .observations import input_images
        rows,_,needs=input_images(project,scene_state)
        images=[i for i in rows if i.get('runtime_baseline')]
    if not images:return unavailable('PAIR_SOURCE_UNRESOLVED','Select a completed registered Real/Sim Pair session in this layout')
    from .scene import local_path
    selected=[];identities=[]
    for image in images:
        baseline=image['runtime_baseline'];identity=baseline.get('scene_identity')
        if baseline.get('pair_path'):
            path=local_path(project.root,baseline['pair_path'])
            if not path.is_file()or sha(path)!=baseline.get('pair_sha256'):
                return unavailable('PAIR_SOURCE_MISMATCH','Recorded Pair SHA mismatch')
            archived=read(path).get('scene_identity')
            if identity and identity!=archived:return unavailable('PAIR_SOURCE_MISMATCH','Registered and archived Pair source identities disagree')
            identity=archived
        if not isinstance(identity,dict)or set(identity)!={'scene_id','revision','manifest_sha256'}or any(not isinstance(v,str)or not v for v in identity.values()):
            return unavailable('PAIR_SOURCE_UNRESOLVED','Pair lacks a complete source Scene identity')
        if source_identity and identity!=source_identity:
            if explicit:return unavailable('PAIR_SOURCE_MISMATCH','Selected Capture belongs to a different source Revision')
            continue
        if baseline.get('workspace_context',{}).get('content_sha256')!=identity['manifest_sha256']:
            return unavailable('PAIR_SOURCE_MISMATCH','Pair source identity disagrees with its recorded manifest')
        selected.append(image);identities.append(identity)
    if not selected:return unavailable('PAIR_SOURCE_UNRESOLVED','No recorded Pair belongs to the selected source Revision')
    states={i.get('scene_state_id')for i in selected}
    if len(states)!=1 or not next(iter(states))or(scene_state and states!={scene_state}):
        return unavailable('PAIR_LAYOUT_MISMATCH','Select Captures from one matching physical Layout')
    if any(i!=identities[0]for i in identities):return unavailable('PAIR_SOURCE_MISMATCH','Select one source Revision per refit group')
    return {'status':'SELECTED','images':selected,'scene_state_id':next(iter(states)),
        'source_identity':identities[0],'capture_ids':list(dict.fromkeys(capture_ids))if explicit else sorted({i['snapshot_id']for i in selected if i.get('snapshot_id')})}


def alignment_source_identity(project, owner):
    """Identify a published revision or the standard saved Candidate Scene."""
    report_path=owner.root/'reconstruction.json'
    report=read(report_path) if report_path.is_file() else {}
    receipt=report.get('review_package')
    if receipt:
        return receipt['identity']
    path=owner.root/'candidate_scene.yaml'
    return {'scene_id':project.info['id'], 'revision':owner.name, 'manifest_sha256':sha(path)}


def initial_alignment_source(project, name, capture_ids, layout, *, rig_manifest=None, sensor_seed=None):
    """Load the exact published support-gauge Scene and sealed observations."""
    from .scene import identifier, local_path, validate, value
    from .observations import input_images, alignment_observation, camera_type
    from .capture import load_snapshots, alignment_rig_binding
    from .evidence import load_robot_rig, resolve_robot_rig_manifest
    from .calibration.geometry import link_transforms
    from .scene import camera_is_mounted
    import numpy as np
    from pathlib import Path
    owner = Candidate(project, identifier(name))
    report_path=owner.root/'reconstruction.json'
    report=read(report_path) if report_path.is_file() else {}
    receipt=report.get('review_package')
    if receipt:
        from .export import verify_package
        from dataclasses import asdict
        folder=Path(receipt['path']).resolve()
        if not folder.is_relative_to((owner.root/'exports').resolve()):
            raise ValueError('Agent Review Package is outside its Candidate')
        package=verify_package(folder)
        if asdict(package.identity)!=receipt['identity']:
            raise ValueError('Agent Review Package identity changed')
        path=folder/'authored_scene.json'
        scene=read(path)
        for asset in scene['assets'].values():
            asset['path']=local_path(folder,asset['path']).relative_to(project.root).as_posix()
        if scene.get('robot_model'):
            model=scene['robot_model']
            model['path']=local_path(folder,model['path']).relative_to(project.root).as_posix()
            # A new sealed sensor set is verified against the chosen Rig below.
            model.pop('capture_kinematics',None)
        for key in ('view_registrations','reconstruction_observations','derived_observations','reconstruction_configuration'):
            scene.pop(key,None)
        identity=receipt['identity']
        execution='published_package'
    else:
        path=owner.root/'candidate_scene.yaml'
        scene=owner.scene
        for key in ('view_registrations','reconstruction_observations','derived_observations',
                    'camera_predictions','reconstruction_configuration'):
            scene.pop(key,None)
        identity=alignment_source_identity(project, owner)
        execution='saved_scene'
    if not scene['objects'] or any(obj['pose']['value'] is None for obj in scene['objects']):
        raise ValueError('Alignment needs a saved Scene with placed objects')
    validate(scene, project.root)
    ids = set(capture_ids)
    if not ids or len(ids)!=len(capture_ids):
        raise ValueError('Choose unique Capture IDs')
    views = {im['id'] for im in project.read_evidence(resolve=False)['images'] if im.get('snapshot_id') in ids}
    images = input_images(project,layout,image_ids=views)[0]
    if {im['snapshot_id'] for im in images}!=ids:
        raise ValueError('Capture missing from selected layout')
    verified_rig = None
    for key in sorted(ids):
        views = [im for im in images if im['snapshot_id']==key]
        names = {im['camera'] for im in views}
        if (len(names)!=len(views) or len({im['capture_manifest'] for im in views})!=1
                or len({im['split'] for im in views})!=1):
            raise ValueError('Capture requires a single synchronized camera set')
        folder = local_path(project.root,views[0]['capture_manifest']).parent
        manifest,samples,_ = load_snapshots(folder,scene_state=layout)
        sample = next((r for r in samples if r['id']==key), None)
        if sample is None:
            raise ValueError('Selected Capture is missing from the sealed archive')
        sealed = {im['camera']:im for im in sample['images']}
        if names != sealed.keys() or len(sealed)!=len(sample['images']):
            raise ValueError('Capture selection differs from sealed camera streams')
        camera_records = {row['id']:row for row in manifest['cameras']}
        model = scene.get('robot_model') or {}
        if (model.get('model_sha256')!=manifest['files'][manifest['robot']['path']]
                or model.get('joint_names')!=manifest['joint_names']):
            if not verified_rig:
                expected = scene.get('robot_rig', {}).get('rig_sha256')
                frozen = owner.root / 'reconstruction-config.yaml'
                binding = read(frozen).get('robot_rig', {}) if frozen.is_file() else {}
                selected = rig_manifest
                if not selected:
                    if isinstance(binding, dict) and binding.get('sha256') == expected:
                        selected = binding.get('path')
                    selected = selected or (project.info.get('robot_rig') or {}).get('path')
                if not selected:
                    raise ValueError('ALIGNMENT_NEEDS_DATA: matching Rig manifest required for Capture joint replay')
                if not expected:
                    raise ValueError('Selected Rig manifest differs from frozen Scene')
                verified_rig = load_robot_rig(resolve_robot_rig_manifest(project, selected, expected))
            binding=alignment_rig_binding(project,scene,manifest,folder,verified_rig)
            if model.get('capture_kinematics',binding)!=binding:
                raise ValueError('Conflicting kinematic bindings in selected Captures')
            model['capture_kinematics']=binding
        elif model.get('mapping',manifest['joint_mapping'])!=manifest['joint_mapping'] or model.get('capture_kinematics'):
            raise ValueError('Capture and Scene require the same Robot Rig and mapping')
        model['mapping']=manifest['joint_mapping']
        for im in views:
            actual=sealed[im['camera']]
            camera_record = camera_records[im['camera']]
            if (im['q_measured']!=actual['q_measured'] or sha(folder/actual['path'])!=im['sha256']
                    or im.get('robot_model_sha256')!=manifest['files'][manifest['robot']['path']]
                    or im.get('mapping_sha256')!=manifest['joint_mapping']['sha256']
                    or im.get('joint_names')!=manifest['joint_names']
                    or im.get('joint_units')!=['rad']*len(manifest['joint_names'])
                    or im['resolution']!=camera_record['resolution']
                    or camera_type(im)!=camera_type({**camera_record,'camera':im['camera']})):
                raise ValueError('Capture identity differs from sealed RGB, joints, rig, mapping or camera')
            if verified_rig:
                q=dict(zip(manifest['joint_names'],actual['q_measured'],strict=True))
                source_fk=link_transforms(folder/manifest['robot']['path'],q)
                target_fk=link_transforms(local_path(project.root,model['path']),q)
                if any(link not in target_fk or not np.allclose(pose,target_fk[link],rtol=0,atol=1e-12) for link,pose in source_fk.items()):
                    raise ValueError('Capture/Scene common-link FK disagrees at recorded q')
            existing=next((c for c in scene['cameras'] if c['id']==im['camera']),None)
            if existing:
                if (existing.get('camera_type',camera_type(im))!=camera_type(im)
                        or (camera_type(im)=='wrist')!=camera_is_mounted(scene,existing['frame'])):
                    raise ValueError('Sensor frame conflicts with Capture camera identity')
                continue
            rig=scene.get('robot_rig',{})
            if im['camera_type']=='wrist' and sum(view['camera_type']=='wrist' for view in views)>1:
                raise ValueError('ALIGNMENT_NEEDS_DATA: explicit optical frames required for multiple mounted cameras')
            frame='world' if im['camera_type']=='side' else 'robot_link_'+rig.get('optical_frame','')
            if frame not in scene['frames']:
                raise ValueError('ALIGNMENT_NEEDS_DATA: missing optical link for shared Wrist Sensor')
            scene['cameras'].append({'id':im['camera'],'frame':frame,'resolution':im['resolution'],
                'camera_type':im['camera_type'],'K':value(None),'pose':value(None) if frame=='world' else
                value(np.eye(4).tolist(),'estimated',['Rig optical frame origin']),
                'distortion':value([0.]*5,'estimated',['Uncalibrated pinhole initialization'])})
            if im['camera_type']=='wrist' and rig.get('optical_pose_bounds'):
                scene['cameras'][-1]['optical_pose_bounds']=copy.deepcopy(rig['optical_pose_bounds'])
    from .calibration.wrist import initialize_alignment_sensors
    initialize_alignment_sensors(scene, images, prior=sensor_seed)
    images=[alignment_observation(scene,im) for im in images]
    validate(scene,project.root)
    return scene,{'identity':identity,'initial_candidate':name,'execution':execution,
                  'scene_sha256':sha(path)},images


def refit_pairs(project,*,candidate,scene_state,dataset=None,config=None,include_flagged_reason=None,max_modeling_calls=6,max_review_calls=3,recover_from_files=False):
    """Existing Pair reader/import -> layout-specific Candidate -> cached fitting.

    Runtime Sim is diagnostic only. Measured q and original Real RGB drive the
    new Candidate. Asset geometry is reused, not reauthored for a pose change.
    """
    from .capture import import_paired,load_snapshots
    from .observations import input_images
    import copy
    from .scene import identifier
    identifier(candidate)
    def unavailable(code,needs):
        result={'candidate':candidate,'status':'NEEDS_MORE_DATA','alignment_status':'ALIGNMENT_NEEDS_DATA','code':code,'needs':needs,'physical_verified':False}
        project.update(status=result['status'],needs=needs,task='Pair source/layout requires review')
        return result
    with exclusive(project):
        independent = set((config or {}).get('independent_capture_ids', ()))
        requested = (config or {}).get('refit_capture_ids')
        if independent and (not requested or independent.intersection(requested)):
            return unavailable('ALIGNMENT_INPUT_OVERLAP',
                               ['Independent evaluation Capture must be reserved separately from fitting and comparison'])
        if dataset:
            manifest,_,_=load_snapshots(dataset,scene_state=scene_state)
            session=manifest['session_id']
            if not any(r['id']==session for r in project.evidence.get('capture_sessions',[])):
                import_paired(project,dataset,scene_state=scene_state,include_flagged_reason=include_flagged_reason)
        initial_name=(config or {}).get('initial_scene_candidate')
        if initial_name:
            try:
                capture_ids=config.get('refit_capture_ids',[])
                kwargs={}
                if config.get('alignment_rig_manifest'):
                    kwargs['rig_manifest']=config['alignment_rig_manifest']
                if config.get('alignment_seed_revision'):
                    kwargs['sensor_seed']=config['alignment_seed_revision']
                source,revision,paired=initial_alignment_source(project,initial_name,capture_ids,scene_state,**kwargs)
                held_ids=set(config.get('validation_capture_ids',[]))
                if not held_ids.issubset(capture_ids):
                    raise ValueError('Comparison Captures must belong to this selection')
                paired=[{**im,'split':'validation'} if im['snapshot_id'] in held_ids else im for im in paired]
                if config.get('refit_source_identity',revision['identity'])!=revision['identity']:
                    raise ValueError('Source Scene changed since Capture selection')
            except (ValueError, OSError, KeyError) as error:
                return unavailable('ALIGNMENT_SOURCE_INPUT', [str(error)])
        else:
            selection=select_refit_pairs(project,capture_ids=(config or{}).get('refit_capture_ids'),
                scene_state=scene_state,source_identity=(config or{}).get('refit_source_identity'))
            if selection.get('code'):return unavailable(selection['code'],selection['needs'])
            ids={i['id']for i in selection['images']}
            paired,_,needs=input_images(project,scene_state,image_ids=ids)
            if {i['id']for i in paired}!=ids:return unavailable('PAIR_SOURCE_UNRESOLVED',needs+['Selected Capture observations are unavailable'])
            source,revision,code,reason=pair_source(project,paired)
            if code:return unavailable(code,[reason])
        exists=(project.root/'scratch/agent'/candidate/'candidate.json').exists()
        if exists:
            selected=Candidate(project,candidate)
            if selected.info.get('source_revision')!=revision or selected.scene.get('reconstruction_state',{}).get('id')!=scene_state:
                return unavailable('PAIR_CANDIDATE_MISMATCH',['Use a new Candidate for this source Revision/layout'])
        else:
            selected=Candidate.create(project,candidate,source_scene=source,source_revision=revision,
                                      pending_capture_selection=True)
            scene=selected.scene;scene['reconstruction_state']={'id':scene_state,'static_layout_verified':False};selected.save(scene)
        config=copy.deepcopy(read(project.root/'input/reconstruction.yaml')if config is None and(project.root/'input/reconstruction.yaml').is_file()else config or{})
        config['scene_state_id']=scene_state
        memo_path=project.root/'working/reconstruction_memo.json'
        if memo_path.is_file() and not initial_name:
            import hashlib
            memo=read(memo_path)
            if hashlib.sha256(memo['text'].encode('utf-8')).hexdigest()!=memo['sha256']:raise ValueError('Reconstruction Memo SHA mismatch')
            if memo['source_identity']!=revision['identity']:return unavailable('PAIR_MEMO_SOURCE_MISMATCH',['Reconstruction Memo belongs to a different source Revision'])
            write(selected.root/'reconstruction_memo.json',memo)
            config['reconstruction_memo']=memo
        config['image_ids']=[i['id']for i in paired]
        # Each requested Capture set is explicit. Do not silently keep the
        # previous attempt's observations just because its layout label matches.
        scene=selected.scene;ids=set(config['image_ids'])
        train=[im['id'] for im in paired if im['split']=='train']
        if not train:
            return unavailable('ALIGNMENT_NEEDS_DATA',['Select at least one training Capture'])
        if not (selected.root/'workspace/run.json').is_file():
            scene['reconstruction_state']['alignment_image_ids']=train
            scene['reconstruction_state']['alignment_validation_image_ids']=[im['id'] for im in paired if im['split']=='validation']
            scene['view_registrations']={key:r for key,r in scene.get('view_registrations',{}).items() if key in ids}
            selected.save(scene)
        config['agent_real2sim']=True
        saved_report=selected.root/'reconstruction.json'
        latest=read(saved_report) if saved_report.is_file() else {}
        pending_path=selected.root/'review-config.yaml'
        pending=read(pending_path) if pending_path.is_file() else {}
        from .visual_evidence import run_identity
        resume_remodel=(latest.get('status') in ('STOPPED','FAILED') and latest.get('authoring_run')==run_identity(selected)
                        and pending.get('refit_structural') and pending.get('scene_state_id')==scene_state
                        and sorted(pending.get('image_ids',[]))==sorted(config['image_ids'])
                        and sorted(pending.get('validation_capture_ids',[]))==sorted(config.get('validation_capture_ids',[]))
                        and pending.get('fitting',{}).get('engine','mujoco')==config.get('fitting',{}).get('engine','mujoco'))
        if resume_remodel:
            config.update({key:pending[key] for key in ('objects','scene_plan','fitting_feedback','refit_structural')
                           if key in pending})
        else:
            config.pop('refit_structural',None)
            config.pop('fitting_feedback',None)
            config['objects']={o['id']:{'role':o['role']} for o in source['objects']
                               if not o.get('link') and o['role']!='reference_robot'}
            config['scene_plan']={'object_poses':[],'cameras':[],'lighting':None,'needs':[]}
        config['capture_layouts']=[{'scene_state_id':scene_state,'status':'SAME_LAYOUT'}]
        selection_path=selected.root/'reconstruction-config.yaml'
        if not selection_path.is_file():
            write(selection_path, config)
        if recover_from_files:
            config['_recover_codex_from_files']=True
        result=run_scene_agent(project,candidate=candidate,config=config,scene_state=scene_state,
            refit_only=True,run_modeling=True,max_modeling_calls=max_modeling_calls,
            max_review_calls=max_review_calls)
        result['source_revision']=revision
        write(selected.root/'reconstruction.json',result)
        return result


def _fitting_configuration(config,refit_only):
    config=copy.deepcopy(config)
    config['authoring_mode']='codex'
    for key in ('sam','geometry','da3','camera_initialization','selections'):config.pop(key,None)
    fitting=config.setdefault('fitting',{})
    for key in ('optimize_dimensions','optimize_appearance','optimize_lighting'):
        fitting.pop(key,None)
    if refit_only:
        config['refit_mode']=True
    return config


def _reconstruct(project,*,candidate,config=None,scene_state=None,refit_only=False,draft_enabled=False):
    """Single Codex-first authoring path; Depth and segmentation are not prerequisites."""
    from .authoring import geometry_specs,apply_scene_plan
    from .initialization import measured_geometry,project_supports
    from .visual_evidence import record,finish_iteration
    from .rendering import render_scene
    from .scene import validate
    config=copy.deepcopy(read(project.root/'input/reconstruction.yaml')if config is None else config)
    config=_fitting_configuration(config,refit_only);config['authoring_mode']='codex'
    fitting=config['fitting'];selected=Candidate(project,candidate)if(project.root/'scratch/agent'/candidate/'candidate.json').exists()else Candidate.create(project,candidate)
    selected.require_open()
    prior=selected.root/'reconstruction.json'
    if prior.is_file()and read(prior).get('pipeline')!='codex-first/2'and not(selected.root/'evidence/00_prior_candidate').exists():
        record(selected,'00_prior_candidate','REUSED',files=[p for p in(prior,selected.root/'candidate_scene.yaml',selected.root/'candidate.json',selected.root/'reconstruction-config.yaml',selected.root/'modeling/results.json')if p.is_file()],
            summary='Existing Candidate state before Codex-first execution; original inference caches remain intact')
    frozen=selected.root/'reconstruction-config.yaml';write(frozen,config)
    scene=selected.scene
    # Historical inference caches stay intact; retired generated observations do not drive this path.
    scene.pop('reconstruction_observations',None);scene.pop('camera_predictions',None)
    scene['reconstruction_configuration']={'path':frozen.relative_to(project.root).as_posix(),'sha256':sha(frozen),'provenance':'derived'}
    selected.save(scene)
    report={'candidate':candidate,'status':'NEEDS_MORE_DATA','pipeline':'codex-first/2','physical_verified':False,'stages':{},'needs':[]}
    def progress(stage,task):
        project.checkpoint();write(selected.root/'reconstruction.json',report);project.update(status='RUNNING',stage=stage,task=task,candidate=candidate)
    def finish():
        report['input_signature']=project.signature(selected.scene)
        report['evidence_index']=str(selected.root/'evidence/index.html')
        write(selected.root/'reconstruction.json',report);project.update(status=report['status'],needs=report['needs'],task='Candidate and visual evidence retained')
        return report
    try:
        from .evidence import scene_memo
        from .observations import input_images
        photos,state,needs=input_images(project,scene_state or config.get('scene_state_id'))
        config['scene_state_id']=state
        if config.get('agent_real2sim') and not refit_only and not any(im.get('split') == 'train' for im in photos):
            report['needs']=needs or ['Register at least one Scene image for Agent reconstruction']
            return finish()
        if not refit_only:
            captures=[i for i in project.evidence['images']if i.get('capture_manifest')and i.get('q_measured')is not None]
            rig=config.get('robot_rig')
            if config.get('agent_real2sim') and rig:
                from .evidence import import_robot_rig, resolve_robot_rig_manifest
                path = (resolve_robot_rig_manifest(project, rig['path'], rig.get('sha256'))
                        if isinstance(rig, dict) else resolve_robot_rig_manifest(project, rig))
                report['stages']['robot_reference']=import_robot_rig(selected,path)
                if captures:
                    bind_agent_captures(selected,captures,path)
            else:
                report['stages']['robot_reference']=captured_robot(selected,captures)
        needs_analysis=(not config.get('objects'))or(not refit_only and analysis_required(config,scene_memo(project)['sha256'],project=project))
        if needs_analysis:
            progress('CODEX ANALYSIS','Read Scene/Model photos and the literal Memo')
            report['stages']['modeling']=modeling_tasks(selected,config,{})
            report['status']=report['stages']['modeling']['status'];report['needs']=report['stages']['modeling']['needs'];return finish()
        progress('GEOMETRY','Protect measurements and attach independently authored USDA assets')
        geometry=geometry_specs(config,selected.scene)
        if not refit_only:selected.save(measured_geometry(selected.scene,geometry))
        if refit_only and not config.get('refit_structural'):
            report['stages']['assets']={'attached':[],'scope':'Source Revision immutable asset versions reused'}
            task=modeling_tasks(selected,config,{})
            task.update(status='ASSETS_READY',pending=[],needs=[])
        else:
            report['stages']['assets']=attach_modeled_assets(selected,config,{})
            task=modeling_tasks(selected,config,{})
        report['stages']['modeling']=task
        requested_batch=config.get('draft_asset_batch')
        if requested_batch:
            remaining=set(task['pending'])
            batch=[name for name in requested_batch if name in remaining]
            if batch:
                report.update(status=task['status'],needs=task['needs'],draft_asset_batch=batch)
                return finish()
            config.pop('draft_asset_batch')
            write(frozen,config)
            write(selected.root/'review-config.yaml',config)
        if task['status']!='ASSETS_READY':
            ready = any(o['role']!='reference_robot' and o['visual']['type']!='unknown'
                        for o in selected.scene['objects'])
            early = (draft_enabled and config.get('agent_real2sim') and not refit_only
                     and not config.get('draft_review_complete') and task['status']=='WAITING_FOR_CODEX'
                     and (not config.get('scene_plan') or config.get('draft_review_plan')))
            if not early or not ready:
                report.update(status=task['status'],needs=task['needs'])
                if early and len(task['pending'])>1:
                    report['choose_asset_batch'] = True
                return finish()
            report['draft'] = {'pending_assets':task['pending']}
        if config.get('agent_real2sim') and not refit_only and not config.get('scene_plan'):
            # Composition must see confirmed support declarations before it can
            # locate mesh support anchors in the real asset's local frame.
            scene,_=project_supports(selected.scene,fitting.get('supports'),project.root,allow_incomplete=True)
            selected.save(scene)
            write(frozen,config)
            modeling_tasks(selected,config,{})
        if refit_only and not config.get('scene_plan')and selected.scene.get('cameras'):
            source=selected.scene
            if all(all(c[k]['value']is not None for k in('pose','K','distortion'))for c in source['cameras'])and all(o['pose']['value']is not None for o in source['objects']):
                config['scene_plan']={'object_poses':[],'cameras':[],'lighting':None,'needs':[]}
        from .visual_evidence import record_reused_assets
        record_reused_assets(selected,config)
        # Composition is another typed call at the existing Codex execution boundary.
        if not config.get('scene_plan'):
            report.update(status='WAITING_FOR_CODEX_SCENE',needs=['Estimate Object/Camera composition from actual images'])
            report['stages']['composition']={'status':'WAITING_FOR_CODEX_SCENE'};return finish()
        progress('SCENE_COMPOSITION','Apply estimated Camera/Object plan; protect q, measurements and calibration')
        report['stages']['composition']=apply_scene_plan(selected,config['scene_plan'],scene_state=state,
            image_ids=config.get('image_ids'),capture_layouts=config.get('capture_layouts',[]),
            agent=config.get('agent_real2sim',False))
        supports=copy.deepcopy(config.get('fitting',{}).get('supports',{}))
        for name,row in selected.scene.get('geometry_constraints',{}).get('supports',{}).items():
            if row.get('support_anchor')and name in supports:
                original=supports[name]
                if isinstance(original,str):original={'support':original}
                if original.get('support_anchor')is not None and original['support_anchor']!=row['support_anchor']:raise ValueError('CONSTRAINT_CONFLICT: configured Support Anchor differs from Scene')
                supports[name]={**original,'support_anchor':row['support_anchor']}
        supported,physical=project_supports(selected.scene,supports,project.root,allow_incomplete=True)
        selected.save(supported);report['stages']['physical_constraints']=physical
        if report.get('draft'):
            progress('FITTING','Render the available geometry before completing the remaining assets')
            _evaluate_scene(selected,config,report,refit_only=False)
            return finish()
        from .scene import support_relations
        nodes={o['id']:o for o in supported['objects']}
        missing=[name for name,row in support_relations(supported).items()if row['status']=='CONFIRMED'and not row.get('support_anchor')and nodes[row['support']]['collision']['type']not in('box','cylinder')]
        if missing:
            config['composition_feedback']={'validation_error':'Explicit Support Anchors required for declared contacts: '+', '.join(missing),'previous_plan':config.pop('scene_plan')}
            write(frozen,config);write(selected.root/'review-config.yaml',config);modeling_tasks(selected,config,{})
            report.update(status='WAITING_FOR_CODEX_SCENE',needs=[config['composition_feedback']['validation_error']])
            record(selected,'03_scene_composition','NEEDS_MORE_DATA',summary=report['needs'][0]);return finish()
        try:validate(render_scene(selected.scene),project.root,complete=True)
        except ValueError as error:
            report['needs']=[str(error)];record(selected,'03_first_scene','NEEDS_MORE_DATA',summary=str(error));return finish()
        progress('FITTING','Render Native multiview comparisons')
        _evaluate_scene(selected,config,report,refit_only=refit_only)
        return finish()
    except InterruptedError:
        report['status']='STOPPED';finish_iteration(selected,status='STOPPED');record(selected,'06_final_comparison','STOPPED',summary='Stop retained completed stages and the first/best Scene');return finish()
    except Exception as error:
        report.update(status='FAILED',error=str(error))
        if 'CONSTRAINT_CONFLICT'in str(error):report['error_code']='CONSTRAINT_CONFLICT'
        finish_iteration(selected,status='FAILED');record(selected,'06_final_comparison','FAILED',summary=str(error));finish();raise


def _evaluate_scene(selected, config, report, *, refit_only, finish_evidence=True):
    """Evaluate the current Scene without replaying authoring or reimporting its Rig."""
    from .validation import alignment_metrics, physics_probe
    from .visual_evidence import record, freeze_scene, finish_iteration, current_images
    from .rendering import render_scene
    project=selected.project
    fitting=config.get('fitting',{})
    draft=report.get('draft')
    scene=selected.scene
    if draft:
        from .rendering import partial_render_scene
        scene, omitted = partial_render_scene(scene)
    comparison = selected.root/'fitting'/('draft' if draft else 'final')
    if draft and not scene['objects']:
        metrics={'images':[], 'needs':['Place at least one renderable Object in the Scene']}
    else:
        metrics=alignment_metrics(project,scene,comparison,
                                  {**fitting, 'silhouette_diagnostics': bool(config.get('agent_real2sim')),
                                   'training_only':bool(draft)})
    if draft:
        draft.update(omitted_objects=omitted, training_views=sum(row['split']=='train' for row in metrics['images']))
        metrics.update(input_signature=project.signature(selected.scene),draft=draft)
        write(selected.root/'metrics.json',metrics)
        images = [comparison/'previews'/row['image_id']/'side_by_side.png'
                  for row in metrics['images']]
        if images:
            record(selected,'03_partial_scene','COMPLETE',images=images,files=[selected.root/'metrics.json'],
                   summary='Partial Native comparison before model completion',details=draft)
        report['status']='PARTIAL_DRAFT'
        report['needs']=metrics['needs']
        report['stages']['codex_review']={'status':'WAITING_FOR_CODEX_REVIEW'}
        return report
    if config.get('agent_real2sim') and any(
            row['split']=='train' and row.get('q_measured') is not None and row.get('use_for_best_selection',True)
            for row in metrics['images']):
        # A virtual phone view has its own estimated camera. It remains
        # visible to the Agent but cannot veto a real-sensor improvement.
        for row in metrics['images']:
            if row.get('q_measured') is None:
                row['use_for_best_selection']=False
        metrics['selection_basis']='same-layout measured-q sensor observations'
    if config.get('agent_real2sim') and refit_only:
        held_ids=set(selected.scene.get('reconstruction_state',{}).get('alignment_validation_image_ids',[]))
        actual_guards={row['image_id'] for row in metrics['images']
                       if row['split']=='validation' and row.get('use_for_best_selection') is not False}
        if held_ids-actual_guards:
            report['status']='NEEDS_MORE_DATA'
            report['needs']=['Selected comparison Captures could not all be rendered']
            return report
        metrics['validation_guards_selection']=bool(held_ids)
    elif config.get('agent_real2sim'):
        metrics['validation_guards_selection']=any(
            row['split']=='validation' and row.get('use_for_best_selection',True)
            for row in metrics['images'])
    write(selected.root/'metrics.json',metrics)
    if refit_only:report['stages']['pair_comparison']={'views':len(metrics['images']),'scope':'Source Camera and measured-q RGB; no Depth or geometric solver','solver_executed':False,'needs':metrics['needs']}
    if not metrics['images']:
        report['status']='NEEDS_MORE_DATA'
        report['needs']=metrics['needs']or['No usable photo/sensor cameras were returned'];record(selected,'03_first_scene','NEEDS_MORE_DATA',summary='No renderable observation views');return report
    rendered=current_images(selected,metrics=metrics)
    first=freeze_scene(selected,'03_first_scene',images=rendered,summary='First actual Simulator Scene before iterative edits',details={'engine':fitting.get('engine','mujoco'),'units':'metres for measured assets, estimated placement/cameras','physics_steps':0,'initial_collision':'See matching 05_physics stage; NOT_VERIFIED until query finishes'})
    report['stages']['first_scene']={'status':'RENDERED','path':str(first),'views':len(metrics['images'])}
    if not config.get('agent_real2sim'):
        report['stages']['physics']=physics_probe(project,render_scene(selected.scene),selected.root/'physics')
    if finish_evidence:
        finish_iteration(selected)
    from .authoring import fitting_review
    review=fitting_review(selected)
    report['stages']['codex_review']={'status':review['status'],'wrist_observed':review['wrist_observed']}
    report['stages']['camera_quality']=metrics.get('camera_quality',{})
    report['observation_metrics']=[{key:row[key] for key in ('image_id','camera','split','objects')}
                                   for row in metrics['images']]
    report['stages']['fitting']={'status':'RENDERED_UNVERIFIED','solver_executed':False,'training_view_count':sum(i.get('split')=='train'for i in metrics['images']),'physical_verified':False}
    report['status']='DRAFT_READY';report['needs']=list(dict.fromkeys(config.get('scene_plan',{}).get('needs',[])+metrics.get('needs',[])))
    return report
