"""Single intentional CLI for project creation, evidence, reconstruction and export."""
import argparse
import json
import os
from pathlib import Path
import sys
from .candidate import exclusive
from .files import workspace_runtime
from .project import Project,read,write


def _bootstrap_usd(project):
    """Load OpenUSD in this worker even when Studio supplied no USD paths."""
    source = os.environ.get('REAL2SIM_USD_PYTHONPATH') or workspace_runtime(project.root, 'physics').get('source')
    if not source:
        return
    root = Path(source).expanduser().resolve()
    env = os.environ.copy()
    python_paths = env.get('PYTHONPATH', '').split(os.pathsep)
    library_paths = env.get('LD_LIBRARY_PATH', '').split(os.pathsep)
    library_path = str(root / 'bin')
    if str(root) in python_paths and library_path in library_paths:
        return
    if str(root) not in python_paths:
        env['PYTHONPATH'] = os.pathsep.join(filter(None, [*python_paths, str(root)]))
    if library_path not in library_paths:
        env['LD_LIBRARY_PATH'] = os.pathsep.join(filter(None, [library_path, *library_paths]))
    # The dynamic linker reads its search path at process startup. Keep the
    # worker PID and arguments so the existing Qt lifecycle continues to apply.
    os.execve(sys.executable, sys.orig_argv, env)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('import-capture');p.add_argument('project');p.add_argument('session')
    p=sub.add_parser('import-snapshots');p.add_argument('project');p.add_argument('dataset');p.add_argument('--validation',nargs='*',default=[]);p.add_argument('--scene-state')
    p=sub.add_parser('import-paired');p.add_argument('project');p.add_argument('dataset');p.add_argument('--validation',nargs='*',default=[]);p.add_argument('--scene-state');p.add_argument('--include-flagged-reason');p.add_argument('--reconciliation')
    p=sub.add_parser('rectify-evidence',help='Prepare derived sensor-grid images and calibrated K on an isolated Project copy')
    p.add_argument('project')
    p=sub.add_parser('fit-markerless',help='Fit opt-in simulation calibration from sealed Side/Wrist observations')
    p.add_argument('project');p.add_argument('--candidate');p.add_argument('--sessions',nargs='+',required=True)
    p.add_argument('--destination',required=True);p.add_argument('--options')
    p=sub.add_parser('clone');p.add_argument('source');p.add_argument('destination')
    sub.add_parser('capabilities')
    p=sub.add_parser('register-rgb');p.add_argument('project');p.add_argument('paths',nargs='+');p.add_argument('--camera',required=True);p.add_argument('--type',choices=['side','wrist','external'],required=True);p.add_argument('--scene-state',required=True);p.add_argument('--split',choices=['train','validation'],default='train');p.add_argument('--joints')
    p=sub.add_parser('reconstruct');p.add_argument('project');p.add_argument('--candidate',required=True);p.add_argument('--config');p.add_argument('--scene-state');p.add_argument('--recover-from-files',action='store_true',help='Start a new Codex thread using this Candidate’s saved files')
    p=sub.add_parser('object-asset');p.add_argument('project');p.add_argument('action',choices=['list','register','publish','instantiate']);p.add_argument('--id');p.add_argument('--path');p.add_argument('--dimensions');p.add_argument('--blend');p.add_argument('--manifest');p.add_argument('--candidate');p.add_argument('--object');p.add_argument('--pose');p.add_argument('--role',default='manipulable_object')
    p=sub.add_parser('blender-object-author');p.add_argument('project');p.add_argument('--candidate',required=True);p.add_argument('--script',required=True);p.add_argument('--objects',nargs='+',required=True)
    p=sub.add_parser('refit-pairs');p.add_argument('project');p.add_argument('--candidate',required=True);p.add_argument('--dataset');p.add_argument('--scene-state',required=True);p.add_argument('--config');p.add_argument('--include-flagged-reason');p.add_argument('--recover-from-files',action='store_true',help='Start a new Codex thread using this Candidate’s saved files')
    p=sub.add_parser('register-views');p.add_argument('project');p.add_argument('--candidate',required=True);p.add_argument('--anchors');p.add_argument('--scene-state')
    p=sub.add_parser('physics-check');p.add_argument('project');p.add_argument('--candidate',required=True);p.add_argument('--steps',type=int,default=500);p.add_argument('--engine',choices=['mujoco','isaac'],default='mujoco');p.add_argument('--native-worker',action='store_true',help=argparse.SUPPRESS)
    for name in ('diagnose','coverage','analyze-objects'):
        p=sub.add_parser(name);p.add_argument('project');p.add_argument('--candidate');p.add_argument('--engine',choices=['blender','mujoco'],default='mujoco')
    p=sub.add_parser('inspect');p.add_argument('project')
    p=sub.add_parser('auto-observe', help='Propose Candidate-local image annotations for Codex review')
    p.add_argument('project');p.add_argument('--candidate');p.add_argument('--scene-state');p.add_argument('--options')
    p.add_argument('--commit', metavar='PROPOSAL');p.add_argument('--selections', metavar='JSON')
    p=sub.add_parser('candidate');p.add_argument('project');p.add_argument('action',choices=['create','edit','asset','render','evaluate','promote','reject','blender-build','blender-author','blender-sync','fit','constrain']);p.add_argument('name');p.add_argument('--target');p.add_argument('--options');p.add_argument('--edits');p.add_argument('--path');p.add_argument('--kind',choices=['visual','collision','textures'],default='visual');p.add_argument('--engine',choices=['blender','mujoco'],default='blender');p.add_argument('--renderer',choices=['software-egl','egl','osmesa'],default='software-egl');p.add_argument('--validation',action='store_true');p.add_argument('--target-object');p.add_argument('--allow',default='pose');p.add_argument('--policy',choices=['review','independent']);p.add_argument('--evaluation-id',action='append',default=[])
    p=sub.add_parser('rollback');p.add_argument('project')
    p=sub.add_parser('validate');p.add_argument('project');p.add_argument('--engine',choices=['blender','mujoco'],default='blender');p.add_argument('--renderer',choices=['software-egl','egl','osmesa'],default='software-egl');p.add_argument('--policy',choices=['review','independent'],default='independent');p.add_argument('--options');p.add_argument('--evaluation-id',action='append',default=[])
    p=sub.add_parser('new');p.add_argument('name');p.add_argument('--projects',default='projects')
    p=sub.add_parser('add');p.add_argument('project');p.add_argument('paths',nargs='+');p.add_argument('--kind',choices=['image','reference','video','measurements','calibration','scene','robot','brief'],default='image');p.add_argument('--camera',default='side');p.add_argument('--split',choices=['train','validation'],default='train');p.add_argument('--joints');p.add_argument('--base')
    p=sub.add_parser('import-reference');p.add_argument('project');p.add_argument('--workspace',required=True);p.add_argument('--capture',required=True)
    p=sub.add_parser('control');p.add_argument('project');p.add_argument('action',choices=['pause','resume','stop'])
    p=sub.add_parser('status');p.add_argument('project')
    p=sub.add_parser('export');p.add_argument('project');p.add_argument('--destination',required=True);p.add_argument('--calibration');p.add_argument('--required-file',action='append',default=[]);p.add_argument('--allow-unvalidated',action='store_true');p.add_argument('--candidate');p.add_argument('--isaac-robot-asset');p.add_argument('--mujoco-robot-asset')
    p.add_argument('--initial-joint-rad',nargs=6,type=float,help='Native initial model radians in the declared six-joint order')
    p.add_argument('--mapping',help='Explicit Follower Mapping metadata JSON; otherwise use the Scene-bound Mapping')
    p=sub.add_parser('verify');p.add_argument('package')
    p=sub.add_parser('replay-actions',help='Replay a bound action trace in Native MuJoCo Physics')
    p.add_argument('package');p.add_argument('trace')
    p.add_argument('--control-case',choices=('recorded_targets','held_initial_targets','open_gripper'),default='recorded_targets')
    p=sub.add_parser('ui');p.add_argument('--projects',default='projects')
    args=parser.parse_args(argv)
    if args.command=='replay-actions':
        from .export import verify_package
        from .files import sha
        from .native_mujoco.replay import replay_action_trace
        package=verify_package(args.package)
        settings=read(package.root/'execution_profiles.json').get('mujoco',{}).get('physics')
        if settings is None:
            raise ValueError('Native MuJoCo Physics is blocked for this Package')
        trace=Path(args.trace)
        source=sha(trace)
        report=replay_action_trace(package,settings,read(trace),control_case=args.control_case)
        if sha(trace)!=source:
            raise ValueError('Action trace changed during replay')
        print(json.dumps({**report,'action_trace_sha256':source},indent=2))
        return 0
    if args.command=='capabilities':
        from .rendering import capability
        import importlib.util
        print(json.dumps({'geometry_input':'measured primitives and OBJ/STL; GLB/glTF LEGACY_UNSUPPORTED','unknown_camera_fit':['bootstrap','intrinsics','camera','distortion (k1)','quality'],'precision_mapping':'portable so101.precision-joint-mapping/1 hash/order/URDF-frame checks; manual status retained','capture_schema':['real2sim.snapshot/1','real2sim.capture/1 (legacy)'],'per_observation_fk':['urdf','scalar_joint_mjcf'],'scene_alignment':'Codex Agent; shared sensors and measured-q render comparisons','auto_observations':'auto-observe; Candidate-local Codex-reviewed derived proposals','native_scene_contract':'schema_version=1; immutable new destination','articulated_action_replay':False,'workflow_schema':'so101.scene-workflow/1','workflow_authoring':'candidate edit --edits (set_workflow)','workflow_recipe':'SO101 pick/place only; metadata validation is not executed-task validation','blender':capability(), **{n:importlib.util.find_spec(n) is not None for n in ('mujoco','pxr','trimesh')}},indent=2));return 0
    if args.command=='clone':
        from .project import clone_project
        print(clone_project(args.source,args.destination).root);return 0
    if args.command=='new':print(Project.create(args.projects,args.name).root);return 0
    if args.command=='verify':
        from .export import verify_package
        from dataclasses import asdict
        package=verify_package(args.package)
        print(json.dumps({'identity':asdict(package.identity),'files':len(package.files)},indent=2));return 0
    if args.command=='ui':
        from .ui import launch
        launch(Path(args.projects));return
    if args.command=='fit-markerless':
        from .calibration.markerless import fit_project_markerless
        from .candidate import Candidate
        project=Project(args.project,read_only=True)
        scene=Candidate(project,args.candidate).scene if args.candidate else project.scene
        report=fit_project_markerless(project,scene,args.sessions,args.destination,read(args.options) if args.options else {})
        print(json.dumps(report,indent=2))
        return 0
    project=Project(args.project)
    if args.command=='rectify-evidence':
        from .calibration.geometry import undistort_evidence
        with exclusive(project):
            undistort_evidence(project)
        return 0
    if __name__ == '__main__' and args.command in ('reconstruct', 'refit-pairs'):
        _bootstrap_usd(project)
    if args.command=='object-asset':
        from .object_assets import list_object_assets,register_object_asset,instance_operation,publish_object_asset
        if args.action=='list':result=list_object_assets(project)
        elif args.action=='publish':
            if not args.manifest:parser.error('object-asset publish requires --manifest')
            result=publish_object_asset(project,args.manifest)
        elif args.action=='register':
            if not args.id or not args.path:parser.error('register requires --id and --path')
            result=register_object_asset(project,args.path,asset_id=args.id,dimensions=read(args.dimensions)if args.dimensions else None,blend=args.blend)
        else:
            if not args.manifest or not args.candidate or not args.object:parser.error('instantiate requires --manifest, --candidate and --object')
            from .candidate import Candidate
            selected=Candidate(project,args.candidate)
            operation=instance_operation(project,args.manifest,args.object,pose=read(args.pose)if args.pose else None,role=args.role,user_selected=True)
            if any(o['id']==args.object for o in selected.scene['objects']):operation['op']='use_object_asset'
            result=selected.edit([operation])
        print(json.dumps(result,indent=2));return 0
    if args.command=='blender-object-author':
        from .candidate import Candidate
        from .rendering import author_object_assets
        selected=Candidate(project,args.candidate);config=project.root/'input/reconstruction.yaml'
        measurements={r['id']:{'value':r['dimensions_m'],'provenance':'measured','evidence':r['evidence']}for r in read(config).get('measurements',[])}if config.is_file()else{}
        result=author_object_assets(selected,args.script,args.objects,measurements)
        print(json.dumps(result,indent=2));return 0
    if args.command=='refit-pairs':
        from .automation import refit_pairs
        config=read(args.config)if args.config else None
        recovery={'recover_from_files':True} if args.recover_from_files else {}
        result=refit_pairs(project,candidate=args.candidate,dataset=args.dataset,scene_state=args.scene_state,
            config=config,include_flagged_reason=args.include_flagged_reason,**recovery)
        print(json.dumps(result,indent=2));return 0 if result.get('review_package') or (result['status']=='PARTIAL_DRAFT' and result.get('scene_saved')) or result['status']=='DRAFT_READY'else 2
    if args.command=='register-rgb':
        from .observations import register_sources
        rows=register_sources(project,args.paths,camera=args.camera,camera_type=args.type,scene_state=args.scene_state,split=args.split,
                joint_record=read(args.joints)if args.joints else None)
        print(json.dumps(rows,indent=2));return 0
    if args.command=='reconstruct':
        from .automation import reconstruct
        config=read(args.config)if args.config else None
        recovery={'recover_from_files':True} if args.recover_from_files else {}
        result=reconstruct(project,candidate=args.candidate,config=config,scene_state=args.scene_state,**recovery)
        print(json.dumps(result,indent=2));return 0 if result.get('review_package') or result['status']=='DRAFT_READY'else 2
    if args.command=='register-views':
        from .candidate import Candidate
        from .observations import register_views
        result=register_views(Candidate(project,args.candidate),read(args.anchors)if args.anchors else None,scene_state=args.scene_state)
        print(json.dumps(result,indent=2));return 0 if result['status']in('REGISTERED_ESTIMATED','DRAFT_READY','VISUAL_DRAFT_REVIEWED')else 2
    if args.command=='physics-check':
        from .candidate import Candidate
        from .validation import physics_probe
        selected=Candidate(project,args.candidate)
        if args.engine=='isaac'and args.native_worker:
            from isaaclab.app import AppLauncher
            launcher=AppLauncher(headless=True,enable_cameras=False,device='cpu',fast_shutdown=False)
            try:result=physics_probe(project,selected.scene,selected.root/'physics',steps=args.steps,engine='isaac')
            finally:launcher.app.close()
            print(json.dumps(result,indent=2));return 0
        with exclusive(project):
            if args.engine=='isaac':
                from .validation import isaac_physics_worker
                result=isaac_physics_worker(project,args.candidate,selected.root/'physics',args.steps)
            else:result=physics_probe(project,selected.scene,selected.root/'physics',steps=args.steps)
        print(json.dumps(result,indent=2));return 2 if result['status']=='NEEDS_MORE_DATA'else 0
    if args.command == 'auto-observe':
        from .observations import propose_observations, commit_observation_proposals
        if args.commit:
            if not args.selections:
                parser.error('--commit requires --selections (Codex-reviewed JSON list)')
            result = commit_observation_proposals(project, args.commit, selections=read(args.selections))
        else:
            if args.selections:
                parser.error('--selections requires --commit')
            result = propose_observations(project, candidate=args.candidate, scene_state=args.scene_state,
                                          options=read(args.options) if args.options else None)
        print(json.dumps(result, indent=2));return 2 if result['status'] == 'NEEDS_MORE_DATA' else 0
    if args.command=='import-capture':
        from .project import import_session
        with exclusive(project):
            if read(Path(args.session)/'capture_manifest.yaml').get('schema')=='real2sim.snapshot/1':
                from .project import import_snapshots
                result=import_snapshots(project,args.session)
            else:result=import_session(project,args.session)
        print(json.dumps(result,indent=2));return 0
    if args.command in ('import-snapshots','import-paired'):
        from .project import import_snapshots, import_paired
        with exclusive(project):
            if args.command=='import-paired':result=import_paired(project,args.dataset,args.validation,args.scene_state,reconciliation=args.reconciliation,include_flagged_reason=args.include_flagged_reason)
            else:result=import_snapshots(project,args.dataset,args.validation,args.scene_state)
        print(json.dumps(result,indent=2));return 0
    if args.command in ('diagnose','coverage','analyze-objects'):
        from .reconstruction import reports,diagnose,coverage
        report=reports(project,args.candidate,args.engine)
        result=diagnose(report) if args.command=='diagnose' else coverage(report) if args.command=='coverage' else {'status':'OBJECT_METRICS' if report else 'NEEDS_MORE_DATA','images':[{k:v for k,v in row.items() if k in ('image','observation','camera','split','objects')} for row in (report or {}).get('images',[])],'input_signature':(report or {}).get('input_signature')}
        print(json.dumps(result,indent=2));return 0
    if args.command=='inspect':
        print(json.dumps({'project':project.info,'state':project.state,'evidence':project.evidence,
            'scene':project.scene if (project.root/'working/current_scene.yaml').exists() else None,
            'candidates':sorted(p.parent.name for p in (project.root/'scratch/agent').glob('*/candidate.json'))},indent=2));return 0
    if args.command=='rollback':
        from .project import rollback
        print(json.dumps(rollback(project)));return 0
    if args.command=='validate':
        from .reconstruction import evaluate_project
        result=evaluate_project(project,args.engine,args.renderer,policy=args.policy,thresholds=read(args.options) if args.options else None,evaluation_ids=args.evaluation_id);print(json.dumps(result,indent=2));return 0 if result['passed'] or args.policy=='review' else 2
    if args.command=='candidate':
        from .project import Candidate
        from .rendering import workspace,Unavailable
        try:
            c=Candidate.create(project,args.name,args.target_object,args.allow.split(',')) if args.action=='create' else Candidate(project,args.name)
            if args.action=='create':result=c.info
            elif args.action=='edit':result=c.edit(read(args.edits))
            elif args.action=='constrain':result=c.constrain(args.options)
            elif args.action=='fit':result=c.fit(args.target,read(args.options) if args.options else None)
            elif args.action=='asset':result=c.asset(args.path,args.kind)
            elif args.action in ('render','evaluate'):result=c.evaluate(args.engine,args.renderer,args.validation,args.action=='render',policy=args.policy,thresholds=read(args.options) if args.options else None,evaluation_ids=args.evaluation_id)
            elif args.action=='promote':result=c.promote(policy=args.policy or 'review')
            elif args.action=='reject':result=c.reject()
            else:result=workspace(c,{'blender-build':'build','blender-author':'author','blender-sync':'sync'}[args.action],args.path)
            print(json.dumps(result,indent=2));return 2 if result.get('status') in ('NEEDS_MORE_DATA','NOT_IMPROVED','REJECTED') and args.action=='fit' else 0
        except Unavailable as exc:
            print(json.dumps({'status':'UNAVAILABLE','engine':'blender','reason':str(exc)}));return 3
    if args.command=='add':
        from . import project as evidence
        from .observations import register_image
        with exclusive(project):
            image_ids = set()
            for path in args.paths:
                if args.kind=='brief':evidence.save_scene_memo(project,Path(path).read_bytes().decode('utf-8'))
                elif args.kind in ('image','reference'):
                    # No measured q or pose comes with a standalone photo.
                    role = 'scene_photo' if args.kind == 'image' else 'model_reference'
                    row = register_image(project, path, camera=args.camera, camera_type='external',
                                         scene_state='photo_layout', split=args.split, role=role)
                    if row.get('role', 'scene_photo') != role:
                        raise ValueError(f'Image already registered with a different role for {args.camera}: {path}')
                    image_ids.add(row['id'])
                elif args.kind=='video':evidence.add_video(project,path,args.camera,args.split)
                elif args.kind=='scene':evidence.import_scene(project,path)
                elif args.kind in ('calibration','measurements'):evidence.import_metadata(project,path,args.kind)
                elif args.kind=='robot':evidence.import_robot(project,path,read(args.joints) if args.joints else {},read(args.base) if args.base else None)
            if image_ids:
                from .workspace_inputs import _usable_initial_images
                images = project.read_evidence(resolve=False)['images']
                usable, _ = _usable_initial_images(project, [row for row in images if row.get('id')],
                                                   set(), only=image_ids)
                print(json.dumps({'candidate_images': sum(row.get('role') == 'scene_photo' for row in usable),
                                  'automatic_alignment': False}))
    elif args.command=='import-reference':
        from .project import import_reference
        with exclusive(project):
            import_reference(project,args.workspace,args.capture)
    elif args.command=='control':project.control(args.action)
    elif args.command=='status':print(json.dumps(project.state,indent=2))
    elif args.command=='export':
        from .export import export_revision
        from dataclasses import asdict
        identity=export_revision(project,destination=Path(args.destination),candidate=args.candidate,
            calibration=read(args.calibration) if args.calibration else None,
            required_files=tuple(Path(p) for p in args.required_file),allow_unvalidated=args.allow_unvalidated,isaac_robot_asset=args.isaac_robot_asset,mujoco_robot_asset=args.mujoco_robot_asset,
            native_options={**({'initial_joint_rad':args.initial_joint_rad}if args.initial_joint_rad is not None else{}),
                **({'mapping':read(args.mapping)}if args.mapping else{})})
        if not project.read_only:project.update(export_destination=str(Path(args.destination).resolve()),export_identity=asdict(identity))
        print(json.dumps({'identity':asdict(identity),'destination':str(Path(args.destination).resolve())},indent=2))

    return 0


if __name__=='__main__':
    try: raise SystemExit(main())
    except Exception as exc:
        from .rendering import Unavailable
        print(json.dumps({'status':'UNAVAILABLE' if isinstance(exc,Unavailable) else 'FAILED','error':type(exc).__name__,'reason':str(exc)}))
        raise SystemExit(3 if isinstance(exc,Unavailable) else 1)
