"""Candidate-owned visual work records and links to their source files."""
from pathlib import Path
import copy
import html
import shutil
import os
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from .files import catalog_mapping,digest,read,write,sha
from .candidate import exclusive
from .fitting_scores import compare_fitting_scores, fitting_scores
from .scene import identifier, local_path
from scene_contract.naming import numbered_path


def run_identity(candidate):
    signature = candidate.project.signature(candidate.scene)
    memo = candidate.root / 'reconstruction_memo.json'
    guide = candidate.root / 'workspace/work/inputs/AGENTS.md'
    return digest([signature['scene_memo_sha256'], signature['evidence_sha256'],
                   candidate.info.get('source_revision'),
                   sha(memo) if memo.is_file() else None,
                   sha(guide) if guide.is_file() else None])


def retain_fitting(candidate,best,report):
    """Retain a valid non-regressing round and its mutable Candidate closure."""
    import shutil
    from .scene import validate
    validate(candidate.scene,candidate.project.root)
    candidate.check_scope(candidate.scene)
    metrics=read(candidate.root/'metrics.json');scores=fitting_scores(metrics)
    if not scores:return best
    signature=candidate.project.signature(candidate.scene)
    if best and read(best/'manifest.json').get('authoring_run')!=run_identity(candidate):best=None
    if metrics.get('input_signature')!=signature:raise ValueError('Stale fitting checkpoint metrics')
    if best:
        previous=read(best/'manifest.json')
        old=fitting_scores(read(best/'files/metrics.json'))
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
    for name in ('metrics.json', 'reconstruction-config.yaml', 'modeling/results.json'):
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


def record(candidate,stage,status,*,images=(),files=(),summary='',details=None):
    """Append one durable attempt; never overwrite earlier results or invent renders."""
    identifier("stage_"+stage)
    if status not in ('RUNNING','COMPLETE','FAILED','STOPPED','REUSED','NOT_VERIFIED','NEEDS_MORE_DATA'):
        raise ValueError('Unknown visual evidence status')
    project_root = candidate.project.root
    roots = (project_root, candidate.project.workspace / 'object_assets')
    prepared=[]
    for kind,paths in (('images',images),('files',files)):
        for raw in paths:
            path=Path(raw)
            if not path.is_absolute():path=candidate.root/path
            if not any(path.is_relative_to(root) for root in roots):
                # Rebase external aliases of the known roots. Symlinks within
                # the Project or Library still belong to the untrusted path.
                for parent in reversed(path.parents):
                    if (base := parent.resolve()) in roots:
                        path = base / path.relative_to(parent)
                        break
                else:
                    raise ValueError('Evidence is outside Project')
            if any(p.is_symlink() for p in (path, *path.parents) if any(p.is_relative_to(root) for root in roots)):
                raise ValueError('Evidence symlink is forbidden')
            try:
                checked = local_path(project_root, os.path.relpath(path, project_root))
            except ValueError:
                raise ValueError('Evidence is outside Project') from None
            if checked.resolve() != path.resolve():
                raise ValueError('Evidence is outside Project')
            if not path.is_file():raise ValueError('Missing evidence file: '+str(path))
            if kind=='images':
                from PIL import Image
                with Image.open(path)as image:image.verify()
            prepared.append((kind,path,sha(path)))
    with exclusive(candidate.project):
        candidate.require_open();root=candidate.root/'evidence'
        index=read(root/'index.json')if(root/'index.json').is_file()else{'schema':'real2sim.visual-evidence/1','candidate':candidate.name,'stages':[]}
        folder=numbered_path(root/stage,'attempt');folder.mkdir(parents=True)
        row={'id':stage,'status':status,'path':folder.relative_to(root).as_posix(),'summary':str(summary),
             'details':copy.deepcopy(details or{}),'images':[],'files':[],'physical_verified':False,'run_identity':run_identity(candidate)}
        guide = candidate.root / 'workspace/work/inputs/AGENTS.md'
        if guide.is_file():
            row['guidance'] = {'path': guide.relative_to(candidate.root).as_posix(), 'sha256': sha(guide)}
        runtimes = sorted((candidate.root / 'workspace/attempts').glob('attempt_*/runtime.json'))
        row['runtime'] = read(runtimes[-1]) if runtimes else None
        row['input_signature']=candidate.project.signature(candidate.scene)
        occupied=set()
        for kind,path,digest in prepared:
            name=path.name
            if name in occupied:name=str(len(occupied)+1)+'_'+name
            occupied.add(name);target=folder/'artifacts'/name;target.parent.mkdir(exist_ok=True)
            shutil.copyfile(path,target)
            if sha(target)!=digest:raise ValueError('Evidence changed during copy')
            row[kind].append({'path':target.relative_to(root).as_posix(),'sha256':digest,
                'source':os.path.relpath(path,candidate.project.root)})
        write(folder/'stage.json',row)
        (folder/'report.md').write_text('# '+stage+' — '+status+'\n\n'+str(summary)+'\n',encoding='utf8')
        index['stages'].append(row);write(root/'index.json',index)
        if not (candidate.root/'workspace/run.json').is_file():
            _index_html(root,index)
        return folder


def _index_html(root,index):
    sections=[]
    for row in index['stages']:
        text='<section><h2>'+html.escape(row['id']+' / '+row['status'])+'</h2><p>'+html.escape(row['summary'])+'</p>'
        for image in row['images']:
            link=html.escape(image['path'],quote=True);text+='<a href="'+link+'"><img loading="lazy" src="'+link+'"></a>'
        for file in row['files']:
            text+='<p><a href="'+html.escape(file['path'],quote=True)+'">'+html.escape(Path(file['path']).name)+'</a></p>'
        for name in ('scene_state.json','checkpoint.json'):
            if(root/row['path']/name).is_file():text+='<p><a href="'+html.escape(row['path']+'/'+name,quote=True)+'">'+name+'</a></p>'
        iteration=row.get('details',{}).get('iteration')
        if iteration:
            identifier(iteration)
            for path in sorted((root/'04_iterations'/iteration/'comparisons').glob('*/*.png')):
                text+='<a href="'+html.escape(path.relative_to(root).as_posix(),quote=True)+'">'+html.escape(path.name)+'</a> '
            for name in ('changes.json','checkpoint.json','report.md'):
                path=root/'04_iterations'/iteration/name
                if path.is_file():text+='<p><a href="'+html.escape(path.relative_to(root).as_posix(),quote=True)+'">'+iteration+' / '+name+'</a></p>'
        text+='<p><a href="'+html.escape(row['path'],quote=True)+'/stage.json">Stage record / SHA</a></p></section>';sections.append(text)
    page='<!doctype html><meta charset="utf-8"><title>Scene 제작 기록</title><style>body{font:16px sans-serif;background:#18212b;color:#eee;max-width:1500px;margin:24px auto}a{color:#6de0c1}img{max-width:48%;margin:4px}section{border-top:1px solid #607080;padding:12px}</style><h1>Scene 제작 기록</h1><p>실제 생성 파일과 관측 근거. 추정값은 Calibration/물리 인증이 아닙니다.</p>'+'\n'.join(sections)
    (root/'index.html').write_text(page,encoding='utf8')


_IMAGE_LABELS = {'side_by_side': 'Real | Sim', 'overlay': '50:50 겹침', 'diff': '차이 · Diff', 'outline': '외곽선 · Outline'}
_REVIEW_STATES = {'DRAFT_READY', 'PARTIAL_DRAFT'}


def _owned_path(candidate, relative):
    path = candidate / relative
    if (not path.is_relative_to(candidate) or '..' in path.relative_to(candidate).parts
            or any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(candidate))):
        raise ValueError('Evidence path must be inside the Candidate')
    return path


def _pixels(metrics, baseline=None):
    scores = fitting_scores(metrics)
    return compare_fitting_scores(scores, fitting_scores(baseline) if baseline else scores).get('pixels')


def _pixel_table(pixels, *, delta=False):
    if not pixels:
        return '<p>기하 픽셀 오차를 계산할 대응점이 기록되지 않았습니다.</p>'
    cameras = pixels.get('camera_mean_px', {})
    rows = [('균등 평균', pixels['mean_before_px'], pixels['mean_px']),
            *[(camera.title() + ' 평균', cameras.get(camera, {}).get('before'), cameras.get(camera, {}).get('after'))
              for camera in ('side', 'wrist')],
            ('최대 그룹 오차', pixels['max_group_before_px'], pixels['max_group_px'])]
    def px(value):
        return f'{value:.2f} px' if value is not None else '—'

    if delta:
        headings = '<th>이전</th><th>이번</th><th>변화</th>'
        cells = ''.join(f'<tr><th>{label}</th><td>{px(before)}</td><td>{px(after)}</td>'
                        '<td>' + (f'{after-before:+.2f} px' if before is not None and after is not None else '—')
                        + '</td></tr>' for label, before, after in rows)
    else:
        headings = '<th>현재</th>'
        cells = ''.join(f'<tr><th>{label}</th><td>{px(after)}</td></tr>' for label, _, after in rows)
    return '<table><thead><tr><th>지표</th>' + headings + '</tr></thead><tbody>' + cells + '</tbody></table>'


def _gallery(candidate, source, rows, label, *, kinds=tuple(_IMAGE_LABELS), direct=False):
    from .validation import comparison_sheets, view_pixel_label

    root = candidate/'evidence'
    previews = _owned_path(candidate, source if direct else source/'previews')
    views, sheets = comparison_sheets(rows, previews,
                                      _owned_path(candidate, f'evidence/dashboard/{label}'),
                                      recover=True, reuse_sheets=source)

    def figure(path, caption):
        url = quote(Path(os.path.relpath(path, root)).as_posix(), safe='/')
        caption = html.escape(caption)
        return (f'<figure><figcaption>{caption}</figcaption>'
                f'<a href="{url}"><img loading="lazy" src="{url}" alt="{caption}"></a></figure>')

    cameras = ''.join(f'<h3>{camera.title()}</h3><div class="sheets">' + ''.join(
        figure(sheets[camera, kind], _IMAGE_LABELS[kind]) for kind in kinds if (camera, kind) in sheets)
        + '</div>' for camera in ('side', 'wrist') if any((camera, kind) in sheets for kind in kinds))
    if any(files.get('outline') and files['outline'].name == 'sim_edges.png' for _, files in views):
        cameras += '<p>RGB edges로 표시된 타일은 저장된 Sim RGB의 에지를 사용합니다. Native 실루엣 미저장.</p>'
    details = ''.join(
        f"<h4>{html.escape(row['image_id'])} · {html.escape(view_pixel_label(row))}</h4>"
        + '<div class="views">' + ''.join(figure(files[k], caption) for k, caption in _IMAGE_LABELS.items() if k in files)
        + '</div>' for row, files in views)
    if details:
        cameras += '<details><summary>개별 뷰 상세 보기</summary>' + details + '</details>'
    return cameras or '<p>저장된 비교 이미지가 없습니다.</p>'


def rebuild_index(candidate_dir, *, report=None, backup_legacy=False):
    """Rebuild the official Builder timeline and final dashboard from saved evidence."""
    candidate = Path(candidate_dir).resolve()
    if not _owned_path(candidate, 'candidate.json').is_file():
        raise ValueError('Expected a Candidate directory containing candidate.json')
    root = _owned_path(candidate, 'evidence')
    root.mkdir(exist_ok=True)
    target = _owned_path(candidate, 'evidence/index.html')
    legacy = _owned_path(candidate, 'evidence/index.legacy.html')
    if backup_legacy and target.is_file() and not legacy.exists():
        shutil.copyfile(target, legacy)
    report = catalog_mapping(_owned_path(candidate, 'reconstruction.json')) if report is None else report
    timeline = []
    comparisons = []
    stages = report.get('stages', {})
    validations = _owned_path(candidate, 'workspace/validations')
    for review in sorted(validations.glob('review_*'), key=lambda path: int(path.name[7:]) if path.name[7:].isdigit() else 0):
        if not review.is_dir() or review.is_symlink() or not review.name[7:].isdigit():
            continue
        name = review.name

        def saved(*parts):
            return catalog_mapping(_owned_path(candidate, review.relative_to(candidate).joinpath(*parts)))

        side = saved('side_lock', 'report.json')
        checkpoint = saved('alignment_checkpoint.json').get('reconstruction_state', {}).get('alignment_locks', {})
        if side.get('status') == 'READY_FOR_VISUAL_LOCK' and ('side' in checkpoint or stages.get('side_tf', {}).get('review') == name):
            fit = side['fit']
            loo = side.get('loo_mean_px'), side.get('loo_max_px')
            stats = f"적합 평균 {fit['mean_px']:.2f} px · 최대 {fit['max_px']:.2f} px"
            stats += f" · LOO 평균 {loo[0]:.2f} px · 최대 {loo[1]:.2f} px" if None not in loo else ' · LOO 미기록'
            source = review/'side_lock'
            if not any((source/i/'overlay.png').is_file() for i in side['poses'] if identifier(i)):
                replay = _owned_path(candidate, f'evidence/side-replay/{name}')
                proof = catalog_mapping(_owned_path(candidate, replay/'provenance.json'))
                if proof.get('stored_report_sha256') == sha(source/'report.json'):
                    source = replay
                    stats += ' · 저장된 잠금 자세 재렌더'
            rows = [{'image_id': i, 'camera_type': 'side', 'fit': pose} for i, pose in side['poses'].items()]
            timeline.append(('01_side_lock', 'Stage 1 · Side 잠금', name, f'<p>LOCKED · {stats}</p>' +
                             _gallery(candidate, source, rows, '01_side_lock', kinds=('overlay', 'outline'), direct=True)))
            continue
        wrist = saved('wrist_lock', 'metrics.json')
        if wrist.get('images') and ('wrist' in checkpoint or stages.get('wrist_alignment', {}).get('review') == name):
            timeline.append(('02_wrist_lock', 'Stage 2 · Wrist 잠금', name, f"<p>LOCKED · {len(wrist['images'])}뷰</p>" +
                             _gallery(candidate, review/'wrist_lock', wrist['images'], '02_wrist_lock', kinds=('overlay', 'outline'))))
            continue
        receipt = saved('visual_review.json')
        source = _owned_path(candidate, receipt.get('comparison', (review/'comparison').relative_to(candidate)))
        if not source.is_relative_to(validations):
            raise ValueError('Comparison must point to a Builder review')
        metrics = catalog_mapping(source/'metrics.json')
        if not metrics and not receipt:
            continue
        key = f'03_iteration_{len(comparisons)+1:03d}'
        selection = saved('selection.json') or (report.get('selection') or {} if stages.get('native_comparison', {}).get('review') == name else {})
        verdict = selection.get('status') or receipt.get('status') or saved('feedback.json').get('comparison_status')
        verdict = verdict or ('BASELINE' if not comparisons and metrics.get('images') else 'NOT_VERIFIED')
        baseline = saved('baseline', 'metrics.json')
        pixels = selection.get('pixels')
        if not pixels or 'camera_mean_px' not in pixels:
            matched = _pixels(metrics, baseline) if baseline else None
            pixels = matched or pixels
        comparisons.append((source, metrics))
        reason = html.escape(selection.get('reason', ''))
        stats = f'<p>{html.escape(verdict)}{(" · " + reason) if reason else ""}</p>'
        stats += _pixel_table(pixels, delta=True) if pixels else _pixel_table(_pixels(metrics))
        timeline.append((key, f'Stage 3 · 배치·정합 반복 {len(comparisons)}', name, stats +
                         _gallery(candidate, source, metrics.get('images', []), key, kinds=('overlay', 'diff', 'outline'))))

    status = report.get('status', 'RUNNING')
    final = ''
    if status in _REVIEW_STATES:
        source = _owned_path(candidate, 'fitting/final')
        metrics = catalog_mapping(_owned_path(candidate, 'metrics.json')) or catalog_mapping(source/'metrics.json')
        signature = report.get('input_signature')
        if status == 'PARTIAL_DRAFT':
            signature = catalog_mapping(_owned_path(candidate, 'workspace/draft.json')).get('signature', signature)
        signature = signature or metrics.get('input_signature')
        if signature and (metrics.get('input_signature') != signature or not (source/'previews').is_dir()):
            source, metrics = next(((path, row) for path, row in reversed(comparisons)
                                    if row.get('input_signature') == signature), (source, {}))
        final = (
            f'<section id="FINAL_SUMMARY"><h2>최종 요약 · {html.escape(status)}</h2>'
            f'<p>배치·정합 반복 {len(comparisons)}회</p>' + _pixel_table(_pixels(metrics))
            + _gallery(candidate, source, metrics.get('images', []), 'final') + '</section>')
    history = ''.join(f'<details class="stage" id="{key}"><summary>{title} · {review}</summary>{body}</details>'
                      for key, title, review, body in timeline)
    page = ''.join((
        '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>Scene 제작 기록</title><style>',
        'body{font:15px system-ui,sans-serif;margin:24px auto;padding:0 18px;max-width:1500px;background:#111418;color:#ecf1f8}',
        'a{color:#92c9ff}section,.stage{padding:14px;background:#191e25;border-radius:8px;margin:12px 0}',
        '.sheets,.views{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));gap:12px}',
        'figure{margin:0;min-width:0}img{display:block;width:100%;border-radius:4px}figcaption{padding:0 0 6px}',
        'summary{cursor:pointer;font-weight:600;padding:8px 0}th,td{text-align:left;padding:6px 14px;border-bottom:1px solid #344052}',
        '</style><body><h1>Scene 제작 기록 · ', html.escape(candidate.name), '</h1>', final,
        '<h2>단계·반복 타임라인</h2>', history or '<p>아직 Builder 검토 기록이 없습니다.</p>', '</body></html>',
    ))
    with NamedTemporaryFile('w', encoding='utf-8', dir=root, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(page)
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Rebuild an existing Candidate evidence dashboard from saved results.')
    parser.add_argument('candidate_dir')
    parser.add_argument('--backup-legacy', action='store_true')
    args = parser.parse_args()
    print(rebuild_index(args.candidate_dir, backup_legacy=args.backup_legacy))
