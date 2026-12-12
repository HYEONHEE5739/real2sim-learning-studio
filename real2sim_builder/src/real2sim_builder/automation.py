"""Agent reconstruction and Real/Sim refinement on one Project lifecycle.

Actual RGB interpretation, sandboxed Blender assets, native multiview render
review and durable visual evidence share one resumable loop. Current
Scenes, measured inputs and prior exports remain protected.
"""
from scene_contract.naming import numbered_path
from .files import CATALOG_ERRORS,catalog_rows,digest,read,relocated_export_path,write,sha
from .candidate import Candidate,exclusive,source_revision_at_current_path
import copy


from .fitting_scores import FITTING_SCORE_BASIS, compare_fitting_scores, fitting_scores
from .visual_evidence import retain_fitting
from .workspace_inputs import bind_agent_captures, captured_robot, check_agent_captures


def reconstruct(project, *, candidate, config=None, scene_state=None, recover_from_files=False):
    """Run Agent authoring with the existing Candidate and Codex lifecycle."""
    from .scene import identifier
    identifier(candidate)
    root = project.root / 'scratch/agent' / candidate
    frozen = root / 'reconstruction-config.yaml'
    resume_workspace = (root / 'workspace/run.json').is_file()
    saved = frozen if resume_workspace and frozen.is_file() else project.root / 'input/reconstruction.yaml'
    configured = copy.deepcopy(config if config is not None else read(saved) if saved.is_file() else {})
    for entry in configured.get('objects', {}).values():
        if entry.get('asset_manifest') and entry.get('asset_selection') != 'agent':
            entry['asset_selection'] = 'user'
    if (root/'candidate.json').is_file():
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
    # Historical Runtime configuration is not an Agent execution input.
    configured.pop('runtimes',None)
    if 'mode' in configured.get('simulator',{}):
        raise ValueError('simulator.mode was removed; execution uses registered Native profiles')
    configured['agent_real2sim']=True
    if recover_from_files:
        configured['_recover_codex_from_files']=True
    return run_scene_agent(project, candidate=candidate, config=configured, scene_state=scene_state)


def run_scene_agent(project, *, candidate, config, scene_state=None, refit_only=False):
    """Run the workspace and publish the selected Scene as an immutable Review Package."""
    from dataclasses import asdict
    from .agent_workspace import run_workspace
    from .export import export_revision, resolve_fingertip_urdf, verify_package
    from .registration import register_export
    from .scene import validate
    from .rendering import blender_environment

    with exclusive(project), blender_environment(project):
        result = run_workspace(project, candidate=candidate, config=config,
                               scene_state=scene_state, refit_only=refit_only)
        structural = bool(result.get('saved_draft') and result['status'] == 'PARTIAL_DRAFT' and not refit_only)
        if not structural and not (result['status'] == 'DRAFT_READY' and result.get('selected_checkpoint')):
            return result
        selected=Candidate(project,candidate)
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
        try:
            validate(scene,project.root,complete=True)
            native, required = agent_export_inputs(project,scene)
            stem = selected.name + '-review-' + review_id
            signature = project.signature(scene)
            fingertip_model = resolve_fingertip_urdf(project, scene, selected.info.get('source_revision'))
            fingertip_sha = sha(fingertip_model) if fingertip_model is not None else None
            export_root = project.root / 'exports'
            if export_root.is_symlink():
                raise ValueError('Project exports must be a local directory')
            registered = {row['revision']: (project.root / row['path']).resolve()
                          for row in catalog_rows(read(project.root / 'project.yaml'), 'execution_packages')
                          if isinstance(row.get('revision'), str) and isinstance(row.get('path'), str)}
            suffix = 1
            while True:
                revision = stem if suffix == 1 else f'{stem}-{suffix:02d}'
                destination = export_root / revision
                recorded = registered.get(revision)
                if not destination.is_symlink() and destination.is_dir() and (recorded is None or recorded == destination.resolve()):
                    try:
                        package = verify_package(destination)
                        provenance = read(destination / 'provenance.json')
                        if (package.identity.scene_id == project.info['id'] and package.identity.revision == revision
                                and provenance.get('candidate') == selected.name
                                and provenance.get('input_signature') == signature
                                and provenance.get('fingertip_urdf_sha256') == fingertip_sha):
                            register_export(project, destination)
                            identity = package.identity
                            break
                    except (*CATALOG_ERRORS, RuntimeError):
                        pass
                if recorded is None and not (destination.exists() or destination.is_symlink()):
                    identity = export_revision(project, destination=destination, candidate=selected.name,
                        revision=revision, allow_unvalidated=True, required_files=required, native_options=native,
                        structural_draft=structural)
                    break
                suffix += 1
            result['review_package']={'path':str(destination),'identity':asdict(identity),
                'native_readiness':read(destination/'scene.json')['validation']['native_readiness']}
            result['export_status'] = 'REVIEW_PACKAGE_READY'
        except (ValueError,OSError,ImportError,RuntimeError) as error:
            result['needs']=[*result.get('needs',[]),'Native Export: '+str(error)]
            result['export_status'] = 'FAILED'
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
    from scene_contract.so101 import PrecisionMapper,mapper_from_metadata
    folder=local_path(project.root,image['capture_manifest']).parent
    manifest,_,_=load_snapshots(folder,scene_state=image['scene_state_id'],snapshot_ids={image['snapshot_id']})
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


def _bound_refit_observation(scene, image):
    """Replay a sealed observation through the package's verified Rig binding."""
    from .observations import alignment_observation

    model = scene.get('robot_model', {})
    binding = model.get('capture_kinematics')
    if not binding:
        return image
    rig_sha = scene.get('robot_rig', {}).get('rig_sha256')
    if (binding.get('status') != 'KINEMATICS_COMPATIBLE'
            or not rig_sha or binding.get('rig_sha256') != rig_sha
            or binding.get('source_model_sha256') != model.get('source_robot_sha256')):
        raise ValueError('Source Revision has an invalid Capture Rig binding')
    return alignment_observation(scene, image)


def pair_source(project,images, *, source_identity=None, verified=None):
    """Resolve one manifest-covered authored Revision; never substitute Current."""
    import copy
    from dataclasses import asdict
    from pathlib import Path
    from .scene import local_path,validate
    from .export import verify_package
    verified = {} if verified is None else verified
    identities=[];baselines=[]
    pairs = {}
    for image in images:
        baseline=copy.deepcopy(image['runtime_baseline'])
        if baseline.get('pair_path'):
            path=local_path(project.root,baseline['pair_path'])
            pair_key = path, baseline.get('pair_sha256')
            if pair_key not in pairs:
                if not path.is_file()or sha(path)!=pair_key[1]:
                    return None,None,'PAIR_SOURCE_MISMATCH','Recorded Pair SHA mismatch'
                pairs[pair_key] = read(path)
            pair=pairs[pair_key]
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
    identity=identities[0] if identities else source_identity
    if not identity:
        return None,None,'PAIR_SOURCE_UNRESOLVED','Select a verified source Revision for a fresh comparison'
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
            source_key = path.resolve(), identity['manifest_sha256']
            cached = verified.get(source_key)
            if cached is None:
                package = verify_package(path)
                authored = next((entry for entry in package.files if entry.path == 'authored_scene.json'), None)
                if authored is None:
                    raise ValueError('Source Revision has no manifest-covered authored Scene')
                from scene_contract.package import read_verified_file
                import json
                raw = json.loads(read_verified_file(package, authored.path))
            else:
                package, authored, raw = cached
            if asdict(package.identity)!=identity:raise ValueError('Scene identity differs from Pair')
            for baseline in baselines:
                expected=baseline.get('source_scene',{}).get('authored_scene_sha256')
                if expected and expected!=authored.sha256:raise ValueError('Pair authored Scene SHA mismatch')
            scene=copy.deepcopy(raw)
            for asset in scene['assets'].values():asset['path']=local_path(path,asset['path']).relative_to(project.root).as_posix()
            if scene.get('robot_model'):
                model=scene['robot_model'];model['path']=local_path(path,model['path']).relative_to(project.root).as_posix()
                for image,baseline in zip(images,baselines):
                    aligned = _bound_refit_observation(scene, image)
                    if aligned.get('joint_names')!=model['joint_names']:raise ValueError('Pair measured joint order differs from source Revision')
                    if aligned.get('robot_model_sha256')!=model['model_sha256']:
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
            if cached is None:
                validate(scene,project.root,complete=True)
                verified[source_key] = package, authored, raw
            record={'identity':identity,'path':path.relative_to(project.root).as_posix(),
                'authored_scene_sha256':authored.sha256}
            return scene,record,None,None
        except (ValueError,OSError,KeyError)as error:failures.append(str(error))
    return None,None,'PAIR_SOURCE_UNRESOLVED','Verified source Revision unavailable: '+'; '.join(failures)


def select_refit_pairs(project, *, capture_ids=None, scene_state=None, source_identity=None):
    """Keep each usable capture in one declared layout and Revision."""
    if capture_ids is None or not capture_ids or not isinstance(capture_ids, (list, tuple)):
        return _select_recorded_pairs(project, capture_ids=capture_ids, scene_state=scene_state, source_identity=source_identity)
    from .observations import input_images
    rows = project.read_evidence(resolve=False)['images']
    verified = {}
    groups = []
    rejected = {}
    codes = []
    if any(not isinstance(name, str) or not name for name in capture_ids):
        return {'status':'NEEDS_MORE_DATA','code':'PAIR_SOURCE_UNRESOLVED','needs':['Select valid Capture IDs']}
    for name in dict.fromkeys(capture_ids):
        try:
            result = _select_recorded_pairs(project, capture_ids=[name], scene_state=scene_state, source_identity=source_identity)
        except (*CATALOG_ERRORS, RuntimeError, StopIteration) as error:
            result = {'code':'PAIR_SOURCE_MISMATCH','needs':[str(error)]}
        indexed = [row for row in rows if row.get('snapshot_id') == name]
        if not result.get('code'):
            try:
                images,_,_ = input_images(project, result['scene_state_id'], image_ids={r['id'] for r in result['images']})
                if any(row.get('capture_manifest') for row in images):
                    _verify_refit_snapshot(project, images, raw_only=False)
                _,_,code,reason = pair_source(project, images, verified=verified)
                if code:
                    raise ValueError(reason)
            except (*CATALOG_ERRORS, RuntimeError, StopIteration) as error:
                result = {'code':'PAIR_SOURCE_MISMATCH','needs':[str(error)]}
            else:
                groups.append((name, result['scene_state_id'], result['source_identity'], images, False))
                continue
        # An explicitly selected source can render sealed raw captures with no
        # historical baseline. Corrupt or foreign Pair references stay isolated.
        if source_identity and indexed and not any(row.get('runtime_baseline') or row.get('runtime_baseline_ref') for row in indexed):
            try:
                layout = indexed[0]['scene_state_id']
                if (scene_state and layout != scene_state) or any(row.get('scene_state_id') != layout for row in indexed):
                    raise ValueError('Capture belongs to a different physical layout')
                images,_,_ = input_images(project, layout, image_ids={r['id'] for r in indexed})
                manifest = _verify_refit_snapshot(project, images, raw_only=True)
                source,_,code,reason = pair_source(project, [], source_identity=source_identity, verified=verified)
                if code:
                    raise ValueError(reason)
                model = source.get('robot_model', {})
                for image in images:
                    aligned = _bound_refit_observation(source, image)
                    if (model.get('model_sha256') != aligned.get('robot_model_sha256')
                            or model.get('joint_names') != aligned.get('joint_names')
                            or model.get('mapping', {}).get('sha256') != manifest['joint_mapping']['sha256']):
                        raise ValueError('Raw Capture does not match the source Robot and mapping')
                groups.append((name, layout, source_identity, images, True))
                continue
            except (*CATALOG_ERRORS, RuntimeError, StopIteration) as error:
                result['needs'].append(str(error))
        rejected[name] = ' | '.join(result['needs'])
        codes.append(result['code'])
    needs = [f'{name}: {reason}' for name,reason in rejected.items()]
    if not groups:
        return {'status':'NEEDS_MORE_DATA','code':codes[0],'needs':needs}
    if len({group[1] for group in groups}) != 1:
        return {'status':'NEEDS_MORE_DATA','code':'PAIR_LAYOUT_MISMATCH','needs':['Select one physical layout']}
    if any(group[2] != groups[0][2] for group in groups):
        return {'status':'NEEDS_MORE_DATA','code':'PAIR_SOURCE_MISMATCH','needs':['Select one source Revision']}
    return {'status':'SELECTED','images':[row for group in groups for row in group[3]],
            'scene_state_id':groups[0][1], 'source_identity':groups[0][2], 'capture_ids':[group[0] for group in groups],
            'fresh_render_image_ids':[row['id'] for group in groups if group[4] for row in group[3]], 'needs':needs}


def _verify_refit_snapshot(project, images, *, raw_only):
    from .capture import load_snapshots, _sensor_fields
    from .scene import local_path

    sources = {(row.get('snapshot_id'), row.get('capture_manifest')) for row in images}
    if len(sources) != 1 or not all(next(iter(sources))):
        raise ValueError('Select one sealed Capture archive per snapshot')
    name, relative = next(iter(sources))
    path = local_path(project.root, relative)
    entries = project.read_evidence(resolve=False).get('capture_sessions', [])
    if not any(row['path'] == relative and row['sha256'] == sha(path) for row in entries):
        raise ValueError('Capture manifest differs from registered evidence')
    manifest, (sample,), _ = load_snapshots(path.parent, scene_state=images[0]['scene_state_id'],
                                           snapshot_ids={name}, raw_only=raw_only)
    if raw_only and sample['historical_pair_present']:
        raise ValueError('Capture has a historical Pair; verify its source rather than replacing it')
    if not sample['quality']['eligible_for_calibration']:
        raise ValueError('Capture stability, timing or Pair quality failed')
    sealed = {row['camera']:row for row in sample['images']}
    if len(sealed) != len(images) or sealed.keys() != {row['camera'] for row in images}:
        raise ValueError('Capture differs from sealed camera streams')
    for image in images:
        actual = sealed[image['camera']]
        sensor = _sensor_fields(manifest, next(row for row in manifest['cameras'] if row['id'] == image['camera']))
        if (any(image.get(key) != val for key,val in sensor.items()) or image.get('joint_names') != manifest['joint_names']
                or any(image.get(key) != actual[key] for key in ('q_measured', 'timestamp_ns', 'resolution'))
                or image['sha256'] != sha(path.parent / actual['path'])):
            raise ValueError('Capture RGB or q differs from sealed source')
    return manifest


def _select_recorded_pairs(project, *, capture_ids=None, scene_state=None, source_identity=None):
    """Resolve a Snapshot's index and historical Pair identity."""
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


def initial_alignment_source(project, name, capture_ids, layout, *, rig_manifest=None, sensor_seed=None, excluded=None):
    if excluded is None:
        return _initial_alignment_source(project, name, capture_ids, layout, rig_manifest=rig_manifest, sensor_seed=sensor_seed)
    if not capture_ids or len(set(capture_ids)) != len(capture_ids):
        raise ValueError('Choose unique Capture IDs')
    source = revision = None
    observations = []
    base = _initial_alignment_base(project, name)
    evidence = project.read_evidence(resolve=False)
    rigs = {}
    fk_models = {}
    for capture_id in capture_ids:
        try:
            trial, identity, views = _initial_alignment_source(
                project, name, [capture_id], layout, rig_manifest=rig_manifest, sensor_seed=sensor_seed,
                base=base, evidence=evidence, rigs=rigs, fk_models=fk_models)
            if source is not None and (identity != revision or trial.get('robot_model') != source.get('robot_model')
                    or trial['frames'] != source['frames'] or trial['cameras'] != source['cameras']):
                raise ValueError('Capture changes the selected Rig or shared Camera contract')
        except (*CATALOG_ERRORS, RuntimeError, StopIteration) as error:
            excluded.append(f'{capture_id}: {error}')
            continue
        source, revision = trial, identity
        observations.extend(views)
    if not observations:
        raise ValueError('No eligible Capture remains: ' + ' | '.join(excluded))
    return source, revision, observations


def _initial_alignment_base(project, name):
    """Verify one published Scene or frozen Candidate for this selection."""
    from .scene import identifier, local_path, validate
    from pathlib import Path
    owner = Candidate(project, identifier(name))
    report_path=owner.root/'reconstruction.json'
    report=read(report_path) if report_path.is_file() else {}
    receipt=report.get('review_package')
    if receipt:
        from .export import verify_package
        from dataclasses import asdict
        folder=relocated_export_path(Path(receipt['path'])).resolve()
        if folder.parent not in ((owner.root/'exports').resolve(), (project.root/'exports').resolve()):
            raise ValueError('Agent Review Package is outside the Project export directories')
        package=verify_package(folder)
        if asdict(package.identity)!=receipt['identity']:
            raise ValueError('Agent Review Package identity changed')
        if folder.parent == (project.root/'exports').resolve() and read(folder/'provenance.json').get('candidate') != owner.name:
            raise ValueError('Agent Review Package belongs to a different Candidate')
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
    revision = {'identity':identity, 'initial_candidate':name, 'execution':execution,
                'scene_sha256':sha(path)}
    if receipt:
        revision['path'] = path.parent.relative_to(project.root).as_posix()
    return owner, scene, revision


def _initial_alignment_source(project, name, capture_ids, layout, *, rig_manifest=None, sensor_seed=None,
                              base=None, evidence=None, rigs=None, fk_models=None):
    """Bind each sealed observation to a verified source Scene."""
    from .scene import local_path, validate, value, camera_is_mounted
    from .observations import input_images, alignment_observation, camera_type
    from .capture import load_snapshots, alignment_rig_binding
    from .evidence import load_robot_rig, resolve_robot_rig_manifest
    from .calibration.geometry import compile_link_transforms
    import numpy as np

    owner, template, revision = _initial_alignment_base(project, name) if base is None else base
    scene, identity = copy.deepcopy(template), revision['identity']
    evidence = project.read_evidence(resolve=False) if evidence is None else evidence
    rigs = {} if rigs is None else rigs
    fk_models = {} if fk_models is None else fk_models

    def poses(model, q):
        if model not in fk_models:
            fk_models[model] = compile_link_transforms(model)
        return fk_models[model](q)

    ids = set(capture_ids)
    if not ids or len(ids)!=len(capture_ids):
        raise ValueError('Choose unique Capture IDs')
    views = {im['id'] for im in evidence['images'] if im.get('snapshot_id') in ids}
    images = input_images(project,layout,image_ids=views)[0]
    if {im['snapshot_id'] for im in images}!=ids:
        raise ValueError('Capture missing from selected layout')
    verified_rig = None
    for key in sorted(ids):
        views = [im for im in images if im['snapshot_id']==key]
        if any(im.get('runtime_baseline') and im['runtime_baseline'].get('scene_identity') != identity
               for im in views):
            raise ValueError('Recorded Pair comes from a different source Revision')
        names = {im['camera'] for im in views}
        if (len(names)!=len(views) or len({im['capture_manifest'] for im in views})!=1
                or len({im['split'] for im in views})!=1):
            raise ValueError('Capture requires a single synchronized camera set')
        relative = views[0]['capture_manifest']
        manifest_path = local_path(project.root, relative)
        if not any(record['path'] == relative and record['sha256'] == sha(manifest_path)
                   for record in evidence.get('capture_sessions', [])):
            raise ValueError('Capture manifest differs from registered evidence')
        folder = manifest_path.parent
        manifest,samples,_ = load_snapshots(folder,scene_state=layout,snapshot_ids={key})
        sample = next((r for r in samples if r['id']==key), None)
        if sample is None:
            raise ValueError('Selected Capture is missing from the sealed archive')
        if not sample['quality']['eligible_for_calibration']:
            raise ValueError('Capture stability, timing or Pair quality failed')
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
                rig_key = (str(selected), expected)
                if rig_key not in rigs:
                    rigs[rig_key] = load_robot_rig(resolve_robot_rig_manifest(project, selected, expected))
                verified_rig = rigs[rig_key]
            binding=alignment_rig_binding(project,scene,manifest,folder,verified_rig)
            if model.get('capture_kinematics',binding)!=binding:
                raise ValueError('Conflicting kinematic bindings in selected Captures')
            model['capture_kinematics']=binding
        elif model.get('mapping',manifest['joint_mapping'])!=manifest['joint_mapping'] or model.get('capture_kinematics'):
            raise ValueError('Capture and Scene require the same Robot Rig and mapping')
        model['mapping']=manifest['joint_mapping']
        if verified_rig:
            q = dict(zip(manifest['joint_names'], sample['q_measured'], strict=True))
            source_fk = poses(folder/manifest['robot']['path'], q)
            target_fk = poses(local_path(project.root, model['path']), q)
            if any(link not in target_fk or not np.allclose(pose,target_fk[link],rtol=0,atol=1e-12) for link,pose in source_fk.items()):
                raise ValueError('Capture/Scene common-link FK disagrees at recorded q')
        for im in views:
            actual=sealed[im['camera']]
            camera_record = camera_records[im['camera']]
            if (im['q_measured']!=actual['q_measured'] or im['timestamp_ns']!=actual['timestamp_ns'] or sha(folder/actual['path'])!=im['sha256']
                    or im.get('robot_model_sha256')!=manifest['files'][manifest['robot']['path']]
                    or im.get('mapping_sha256')!=manifest['joint_mapping']['sha256']
                    or im.get('joint_names')!=manifest['joint_names']
                    or im.get('joint_units')!=['rad']*len(manifest['joint_names'])
                    or im['resolution']!=camera_record['resolution']
                    or camera_type(im)!=camera_type({**camera_record,'camera':im['camera']})):
                raise ValueError('Capture identity differs from sealed RGB, joints, rig, mapping or camera')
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
    return scene,revision,images


def refit_pairs(project, *, candidate, scene_state, dataset=None, config=None,
                include_flagged_reason=None, recover_from_files=False):
    """Use sealed Pair observations and their source Scene in the Codex workspace."""
    from .candidate import require_workspace_candidate
    from .capture import import_paired,load_snapshots
    from .observations import input_images
    from pathlib import Path
    import copy
    from .scene import identifier
    identifier(candidate)
    def unavailable(code,needs):
        result={'candidate':candidate,'status':'NEEDS_MORE_DATA','alignment_status':'ALIGNMENT_NEEDS_DATA','code':code,'needs':needs,'physical_verified':False}
        project.update(status=result['status'],needs=needs,task='Pair source/layout requires review')
        return result
    with exclusive(project):
        root = project.root / 'scratch/agent' / candidate
        require_workspace_candidate(root)
        workspace_exists = (root / 'workspace/run.json').is_file()
        selection_path = root / 'reconstruction-config.yaml'
        if workspace_exists:
            config = {**read(selection_path), **(config or {})}
        independent = set((config or {}).get('independent_capture_ids', ()))
        requested = (config or {}).get('refit_capture_ids')
        if independent and (not requested or independent.intersection(requested)):
            return unavailable('ALIGNMENT_INPUT_OVERLAP',
                               ['Independent evaluation Capture must be reserved separately from fitting and comparison'])
        if dataset:
            session=read(Path(dataset)/'capture_manifest.yaml')['session_id']
            if any(r['id']==session for r in project.evidence.get('capture_sessions',[])):
                load_snapshots(dataset,scene_state=scene_state)
            else:
                import_paired(project,dataset,scene_state=scene_state,include_flagged_reason=include_flagged_reason)
        initial_name=(config or {}).get('initial_scene_candidate')
        if initial_name:
            try:
                capture_ids=config.get('refit_capture_ids',[])
                excluded = []
                kwargs={'excluded':excluded}
                if config.get('alignment_rig_manifest'):
                    kwargs['rig_manifest']=config['alignment_rig_manifest']
                if config.get('alignment_seed_revision'):
                    kwargs['sensor_seed']=config['alignment_seed_revision']
                source,revision,paired=initial_alignment_source(project,initial_name,capture_ids,scene_state,**kwargs)
                if config.get('refit_source_identity',revision['identity'])!=revision['identity']:
                    raise ValueError('Source Scene changed since Capture selection')
            except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
                return unavailable('ALIGNMENT_SOURCE_INPUT', [str(error)])
        else:
            selection=select_refit_pairs(project,capture_ids=(config or{}).get('refit_capture_ids'),
                scene_state=scene_state,source_identity=(config or{}).get('refit_source_identity'))
            if selection.get('code'):return unavailable(selection['code'],selection['needs'])
            fresh = set(selection.get('fresh_render_image_ids', ()))
            if requested is None:
                ids={i['id']for i in selection['images']}
                paired,_,needs=input_images(project,scene_state,image_ids=ids)
                if {i['id']for i in paired}!=ids:return unavailable('PAIR_SOURCE_UNRESOLVED',needs+['Selected Capture observations are unavailable'])
            else:
                paired = selection['images']
            source,revision,code,reason=pair_source(project,[row for row in paired if row['id'] not in fresh],
                                                    source_identity=selection['source_identity'])
            if code:return unavailable(code,[reason])
        held_ids = set((config or {}).get('validation_capture_ids', ()))
        if not held_ids.issubset(requested or ()):
            return unavailable('ALIGNMENT_INPUT_OVERLAP', ['Comparison Captures must belong to this selection'])
        paired = [{**im, 'split': 'validation'} if im['snapshot_id'] in held_ids else im for im in paired]
        exists=(root/'candidate.json').exists()
        if exists:
            selected=Candidate(project,candidate)
            stored_revision = source_revision_at_current_path(project, selected.info.get('source_revision')) or {}
            # Older Candidate receipts pin the same published identity/SHA without a locator.
            same_revision = stored_revision == revision or (
                'path' not in stored_revision and stored_revision == {k:v for k,v in revision.items() if k != 'path'})
            if not same_revision or selected.scene.get('reconstruction_state',{}).get('id')!=scene_state:
                return unavailable('PAIR_CANDIDATE_MISMATCH',['Use a new Candidate for this source Revision/layout'])
        else:
            selected=Candidate.create(project,candidate,source_scene=source,source_revision=revision,
                                      pending_capture_selection=True)
            scene=selected.scene
            source_state = source.get('reconstruction_state', {})
            scene['reconstruction_state'] = {key: copy.deepcopy(source_state[key])
                for key in ('alignment_locks', 'device_joint_calibration') if key in source_state}
            scene['reconstruction_state'].update(id=scene_state, static_layout_verified=False)
            selected.save(scene)
        config=copy.deepcopy(read(project.root/'input/reconstruction.yaml')if config is None and(project.root/'input/reconstruction.yaml').is_file()else config or{})
        config['scene_state_id']=scene_state
        memo_path=project.root/'working/reconstruction_memo.json'
        import hashlib
        memo = config.get('reconstruction_memo')
        if 'refit_memo' in config:
            text = config['refit_memo']
            if not isinstance(text, str):
                return unavailable('PAIR_MEMO_SOURCE_MISMATCH', ['Reconstruction Memo must be text'])
            memo = {'text': text, 'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                    'source_identity': revision['identity']}
        elif memo is None and memo_path.is_file() and not initial_name and not workspace_exists:
            memo = read(memo_path)
        if memo is not None:
            if hashlib.sha256(memo['text'].encode('utf-8')).hexdigest()!=memo['sha256']:raise ValueError('Reconstruction Memo SHA mismatch')
            if memo['source_identity']!=revision['identity']:return unavailable('PAIR_MEMO_SOURCE_MISMATCH',['Reconstruction Memo belongs to a different source Revision'])
            if memo['text'].strip() or not selected.info.get('evidence_layout'):
                if not workspace_exists:
                    write(selected.root/'reconstruction_memo.json',memo)
                config['reconstruction_memo']=memo
            else:
                config.pop('reconstruction_memo', None)
                if not workspace_exists:
                    (selected.root/'reconstruction_memo.json').unlink(missing_ok=True)
        config['image_ids']=[i['id']for i in paired]
        if initial_name:
            fresh = {row['id'] for row in paired if not row.get('runtime_baseline')}
        config['fresh_render_image_ids'] = sorted(fresh)
        if not initial_name:
            config['refit_exclusions'] = selection.get('needs', [])
        else:
            config['refit_exclusions'] = excluded
        # Each requested Capture set is explicit. Do not silently keep the
        # previous attempt's observations just because its layout label matches.
        scene=selected.scene;ids=set(config['image_ids'])
        train=[im['id'] for im in paired if im['split']=='train']
        if not train:
            return unavailable('ALIGNMENT_NEEDS_DATA',['Select at least one training Capture'])
        if not workspace_exists:
            scene['reconstruction_state']['alignment_image_ids']=train
            scene['reconstruction_state']['alignment_validation_image_ids']=[im['id'] for im in paired if im['split']=='validation']
            scene['view_registrations']={key:r for key,r in scene.get('view_registrations',{}).items() if key in ids}
            selected.save(scene)
        config['agent_real2sim']=True
        config['capture_layouts']=[{'scene_state_id':scene_state,'status':'SAME_LAYOUT'}]
        if not selection_path.is_file():
            write(selection_path, config)
        if recover_from_files:
            config['_recover_codex_from_files']=True
        result = run_scene_agent(project, candidate=candidate, config=config,
                                 scene_state=scene_state, refit_only=True)
        result['source_revision']=revision
        result['needs'] = list(dict.fromkeys([*result.get('needs', []), *config.get('refit_exclusions', [])]))
        write(selected.root/'reconstruction.json',result)
        return result
