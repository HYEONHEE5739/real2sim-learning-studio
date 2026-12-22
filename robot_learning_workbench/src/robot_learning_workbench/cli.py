"""CLI for the same saved-file APIs used by Workbench. No shell command Recipes."""
import argparse
import contextlib
import json
from pathlib import Path
import sys

from .recipe import read_recipe,prepare_recipe,RecipeError,_plain


def prepare(path,*,stage=None,task_modules=None):
    doc=read_recipe(path,expected_stage=stage);tasks=None
    if doc.spec.objects or doc.spec.functions:
        if task_modules is None:raise RecipeError('TASK_MODULES_INVALID','task_modules','explicit task_modules.yaml required')
        from .tasks.registry import read_module_names,load_registry,selected_modules
        tasks=load_registry(selected_modules(doc.spec,read_module_names(Path(task_modules))))
    return prepare_recipe(doc,scene=None,tasks=tasks,inputs={})


def _inspection_markdown(report):
    lines = [f'# {report["kind"].replace("_", " ").title()}', '',
             f'Dataset: `{report["dataset"]}`', '']

    def section(title, value):
        lines.extend((f'## {title}', '', '````json',
                      json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False), '````', ''))

    section('Summary', report['summary'])
    if report['kind'] == 'dataset_triage':
        lines.extend(('| Episode | Grade | Lag (ticks) | Trim [start, end) | Reasons |',
                      '|---|---|---:|---|---|'))
        for row in report['episodes']:
            episode = str(row['episode_id']).replace('|', '&#124;').replace('\n', ' ')
            lines.append(f'| {episode} | {row["grade"]} | {row["lag_ticks"]} | {row["trim"]} | '
                         f'{", ".join(row["reasons"])} |')
        lines.append('')
    for key, value in report.items():
        if key not in ('dataset', 'kind', 'summary'):
            section(key.replace('_', ' ').title(), value)
    return '\n'.join(lines)


def _inspection_command(args):
    from .data.io_primitives import inspection_output, write_atomic_bytes

    inputs = (args.dataset, getattr(args, 'checkpoint', None), getattr(args, 'thresholds', None))
    destination = inspection_output(args.out, *inputs) if args.out else None
    contact = getattr(args, 'contact_sheet', None)
    if contact:
        contact = inspection_output(contact, *inputs)
        if contact == destination:
            raise ValueError('Report and contact sheet must use distinct paths')
    with contextlib.redirect_stdout(sys.stderr):
        if args.command == 'inspect-dataloader':
            from .learning.validate import inspect_dataloader
            report = inspect_dataloader(args.dataset, checkpoint=args.checkpoint, chunk_size=args.chunk_size,
                batch_size=args.batch_size, samples=args.samples, seed=args.seed, contact_sheet=contact)
        elif args.command == 'triage-dataset':
            from .data.io_primitives import read_json
            from .learning.validate import _offline_inspection

            thresholds = read_json(args.thresholds) if args.thresholds else None
            report = _offline_inspection('triage', dict(source=str(args.dataset), split=args.split,
                                                       profile=args.profile, thresholds=thresholds))
        else:
            from .data.lerobot import audit_external_dataset
            report = audit_external_dataset(args.dataset, target_views=tuple(args.target_views.split(',')))
    rendered = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
                if args.format == 'json' else _inspection_markdown(report))
    if destination:
        write_atomic_bytes(destination, rendered.encode(), exclusive=True)
    else:
        sys.stdout.write(rendered)
    return 0


def _confirm_upload(request):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError('업로드는 전송할 파일을 직접 확인할 수 있는 대화형 터미널에서 실행하세요.')
    from .learning.hub import approved_files, upload_target

    inputs, opts = request.recipe['inputs'], request.recipe['execution']
    folder = (request.recipe_path.parent / inputs['artifact']).resolve()
    target = upload_target(inputs, opts)
    files = approved_files(folder, opts)
    if not files:
        raise ValueError('전송할 파일이 없습니다.')
    scope = '비공개' if target['private'] else '공개'
    parent = '첫 업로드' if target['initial'] else target['parent']
    print(f"{str(folder)!r} → {target['repo_type']} {target['repo_id']!r} ({scope})",
          f"브랜치 {target['revision']!r} · {parent}", f"전송 파일 {len(files)}개", sep='\n', file=sys.stderr)
    for name in files:
        print(f'  {name!r}', file=sys.stderr)
    print('전송하려면 UPLOAD를 입력하세요. ', file=sys.stderr, end='', flush=True)
    if sys.stdin.readline().strip() != 'UPLOAD':
        raise ValueError('업로드를 취소했습니다.')
    return dict(files=files, target=target)


def main(argv=None):
    parser=argparse.ArgumentParser(prog='robot-learning-workbench')
    commands=parser.add_subparsers(dest='command',required=True)
    for name in ('validate','prepare'):
        p=commands.add_parser(name);p.add_argument('recipe');p.add_argument('--stage');p.add_argument('--task-modules')
    p=commands.add_parser('run');p.add_argument('recipe');p.add_argument('--stage');p.add_argument('--task-modules');p.add_argument('--request-id',required=True);p.add_argument('--run-root')
    p=commands.add_parser('status');p.add_argument('run_dir')
    p=commands.add_parser('events');p.add_argument('run_dir');p.add_argument('--after-seq',type=int,default=0);p.add_argument('--limit',type=int,default=200)
    p=commands.add_parser('command');p.add_argument('run_dir');p.add_argument('--id',required=True);p.add_argument('--kind',required=True);p.add_argument('--payload',default='{}');p.add_argument('--episode-id');p.add_argument('--env-index',type=int)
    p=commands.add_parser('worker',help=argparse.SUPPRESS);p.add_argument('run_dir');p.add_argument('--monitor',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--output-lease',type=int,help=argparse.SUPPRESS)
    mix = commands.add_parser('dataset-mix')
    mix.add_argument('recipe')
    mix.add_argument('--dry-run', action='store_true')
    comparison = commands.add_parser('compare-runs')
    comparison.add_argument('runs', nargs='+')
    comparison.add_argument('--baseline', required=True)
    comparison.add_argument('--format', choices=('json', 'md'), default='json')
    comparison.add_argument('--out', type=Path)
    inspect = commands.add_parser('inspect-dataloader', help='Check local official training batches')
    sampling = inspect.add_mutually_exclusive_group()
    sampling.add_argument('--checkpoint', type=Path)
    sampling.add_argument('--chunk-size', type=int)
    inspect.add_argument('--batch-size', type=int, default=4)
    inspect.add_argument('--samples', type=int, default=12)
    inspect.add_argument('--seed', type=int, default=0)
    inspect.add_argument('--contact-sheet', type=Path)
    triage = commands.add_parser('triage-dataset', help='Report episode timing, motion and salvage ranges')
    triage.add_argument('--split')
    triage.add_argument('--profile', choices=('auto', 'sim', 'real'), default='auto')
    triage.add_argument('--thresholds', type=Path, help='JSON object overriding the diagnostic thresholds')
    audit = commands.add_parser('audit-external-dataset', help='Check a local LeRobot dataset for SO-101 compatibility')
    audit.add_argument('--target-views', choices=('side', 'side,wrist'), default='side,wrist')
    inspection_commands = {'inspect-dataloader', 'triage-dataset', 'audit-external-dataset'}
    for command in (inspect, triage, audit):
        command.add_argument('dataset', type=Path)
        command.add_argument('--format', choices=('json', 'md'), default='json')
        command.add_argument('--out', type=Path)
    args=parser.parse_args(argv)
    try:
        if args.command in inspection_commands:
            return _inspection_command(args)
        if args.command == 'dataset-mix':
            from .data.lerobot import materialize_mix

            with contextlib.redirect_stdout(sys.stderr):
                result = materialize_mix(args.recipe, dry_run=args.dry_run)
            print(json.dumps(result if args.dry_run else {'output': str(result)}, ensure_ascii=False))
            return 0
        if args.command == 'compare-runs':
            from .learning.experiment import compare_saved_runs, render_comparison_markdown

            from .data.io_primitives import inspection_output, write_atomic_bytes

            destination = inspection_output(args.out, *args.runs) if args.out else None
            report = compare_saved_runs(args.runs, baseline=args.baseline)
            rendered = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
                        if args.format == 'json' else render_comparison_markdown(report))
            if destination:
                write_atomic_bytes(destination, rendered.encode(), exclusive=True)
            else:
                sys.stdout.write(rendered)
            return 0
        if args.command=='worker':
            from .run import load_worker_request,execute
            if args.monitor:
                import os
                import subprocess
                from .run import _exclusive,_monitor,_worker_environment
                run_dir = Path(args.run_dir)
                handoff = run_dir / 'execution.launch'
                # Stay with the execution child even after a short-lived UI start call.
                _exclusive(handoff, {'pid': os.getpid()})
                try:
                    lease = args.output_lease
                    inherited = [] if lease is None else ['--output-lease', str(lease)]
                    child = subprocess.Popen([sys.executable,'-B','-m','robot_learning_workbench.cli','worker',*inherited,args.run_dir],
                                             env=_worker_environment(),stdin=subprocess.DEVNULL,
                                             pass_fds=() if lease is None else (lease,))
                except OSError:
                    handoff.unlink(missing_ok=True)
                    raise
                with child:
                    child.wait()
                    # Release the monitor's copy before publishing the final exit event.
                    if lease is not None:
                        os.close(lease)
                    code = _monitor(child, run_dir)
                return code if code>=0 else 128-code
            result=execute(load_worker_request(Path(args.run_dir)), _lease_fd=args.output_lease)
            return 0 if result.status in ('completed','cancelled') else 1
        if args.command in ('run','status','events','command'):
            from . import run
            if args.command=='run':
                request = run.start_request(args.recipe, args.request_id, modules=args.task_modules, expected_stage=args.stage)
                if request.expected_stage == 'hub_upload':
                    from dataclasses import replace
                    request = replace(request, upload_approval=_confirm_upload(request))
                result=_plain(run.start(request,run_root=args.run_root))
            elif args.command=='status':result=_plain(run.read_status(args.run_dir))
            elif args.command=='events':result=_plain(run.read_events(args.run_dir,args.after_seq,args.limit))
            else:
                root=Path(args.run_dir).resolve();record=run._read(root/'run.json');handle=run.RunHandle(root.name,record['request_id'],root)
                command={'command_id':args.id,'kind':args.kind,'payload':run._decode(args.payload)}
                for key in ('episode_id','env_index'):
                    if getattr(args,key) is not None:command[key]=getattr(args,key)
                result=_plain(run.send_command(handle,command))
            print(json.dumps(result,ensure_ascii=False));return 0
        if args.command=='validate':
            doc=read_recipe(args.recipe,expected_stage=args.stage);result={'stage':doc.spec.stage,'status':'syntax_valid'}
        else:
            with contextlib.redirect_stdout(sys.stderr):
                plan=prepare(args.recipe,stage=args.stage,task_modules=args.task_modules)
                # Generic artifacts retain deferred checks. A resolved official dataset
                # has enough local metadata to check the trainer's input contract now.
                if plan.stage == 'train' and plan.resolved_inputs['dataset']['kind'] == 'lerobot_dataset':
                    from .learning.train import training_command
                    training_command(plan)
            result=plan.summary();result['status']='prepared'
        print(json.dumps(result,ensure_ascii=False));return 0
    except FileNotFoundError as exc:
        path = exc.filename or getattr(args, 'run_dir', None) or getattr(args, 'dataset', None)
        print(json.dumps({'code':'INPUT_MISSING', 'message':f'입력 · 필수 경로 누락 · {path}',
                          'issues':[], 'effect':'not_started'}, ensure_ascii=False), file=sys.stderr)
        return 2
    except Exception as exc:
        error={'code':getattr(exc,'code','INPUT_INVALID'),'message':str(exc),'issues':_plain(getattr(exc,'issues',())),'effect':getattr(exc,'effect','not_started')}
        print(json.dumps(error,ensure_ascii=False),file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(main())
