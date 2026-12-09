"""Candidate-owned visual work records and links to their source files."""
from pathlib import Path
import copy
import html
import shutil
import os
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import quote
from .files import (CHECKPOINT_SCHEMA, COMPARISON_SCHEMA, catalog_mapping, checkpoint_member,
                    comparison_manifest, digest, evidence_member, evidence_path, path_has_symlink,
                    read, write, sha)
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


def _reference(candidate, path):
    return {'path': path.relative_to(candidate).as_posix(), 'sha256': sha(path)}


def _publish_bytes(source, target, checksum):
    """Copy into the target filesystem and publish only verified complete bytes."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, prefix='.evidence-', delete=False) as stream:
        temporary = Path(stream.name)
    try:
        shutil.copyfile(source, temporary)
        if sha(temporary) != checksum:
            raise ValueError('Evidence changed during copy')
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _image_asset(candidate, source, checksum):
    reference = {'path': f'evidence/assets/{checksum}.png', 'sha256': checksum}
    target = evidence_path(candidate, reference['path'])
    if target.exists():
        evidence_member(candidate, reference)
    else:
        _publish_bytes(source, target, checksum)
    return reference


def publish_comparison(owner, source):
    """Give each completed Builder comparison an immutable image inventory."""
    if not owner.info.get('evidence_layout'):
        return
    root = owner.root
    source = evidence_path(root, source)
    if comparison_manifest(root, source) is not None:
        return
    paths = [*source.glob('*.png'), *source.glob('previews/*/*.png')]
    images = {}
    for path in sorted(paths):
        evidence_path(root, path)
        images[path.relative_to(source).as_posix()] = _image_asset(root, path, sha(path))
    write(source / 'manifest.json', {'schema': COMPARISON_SCHEMA, 'images': images})
    for path in paths:
        path.unlink()
    for view in (source / 'previews').glob('*'):
        if view.is_dir() and not any(view.iterdir()):
            view.rmdir()
    previews = source / 'previews'
    if previews.is_dir() and not any(previews.iterdir()):
        previews.rmdir()


def comparison_image(candidate, source, view, kind):
    from .files import comparison_png

    manifest = comparison_manifest(candidate, source)
    if manifest is None:
        return comparison_png(evidence_path(candidate, source / 'previews' / view), kind)
    reference = manifest['images'].get(f'previews/{view}/{kind}.png')
    return evidence_member(candidate, reference) if reference else None


def record_visual_review(owner, review, comparison, status):
    row = {'comparison': comparison.relative_to(owner.root).as_posix(), 'status': status}
    if comparison_manifest(owner.root, comparison) is not None:
        row['manifest'] = _reference(owner.root, comparison / 'manifest.json')
    write(review / 'visual_review.json', row)


def feedback_image(work, source):
    # The Agent receives only training previews. A separate copy prevents an
    # Agent write from changing the host's archived evidence via a hardlink.
    checksum = sha(source)
    target = evidence_path(work, f'review_images/{checksum}.png')
    if not target.exists() or sha(target) != checksum:
        _publish_bytes(source, target, checksum)
    return target.relative_to(work).as_posix()


def selected_comparison(candidate, final):
    path = evidence_path(candidate, final / 'manifest.json')
    if not path.is_file():
        return final
    selection = read(path)
    if selection['schema'] != COMPARISON_SCHEMA:
        raise ValueError('Unknown final comparison schema')
    return evidence_member(candidate, selection['comparison']).parent


def publish_final_comparison(owner, source):
    final = evidence_path(owner.root, 'fitting/final')
    if owner.info.get('evidence_layout'):
        publish_comparison(owner, source)
        reference = _reference(owner.root, source / 'manifest.json')
        owner.project.checkpoint()
        write(final / 'manifest.json', {'schema': COMPARISON_SCHEMA, 'comparison': reference})
        return
    final.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=final.parent, prefix='.comparison-') as directory:
        staged = Path(directory) / 'new'
        backup = Path(directory + '-previous')
        shutil.copytree(source, staged)
        owner.project.checkpoint()
        if final.exists():
            final.rename(backup)
        try:
            staged.rename(final)
        except OSError:
            if backup.exists():
                backup.rename(final)
            raise
        if backup.exists():
            shutil.rmtree(backup)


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
        old = fitting_scores(read(checkpoint_member(candidate.root, best, previous, 'metrics.json')))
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
    root = candidate.root
    paths = {candidate.project.root / relative for relative in signature['files']
             if (candidate.project.root / relative).is_relative_to(root)}
    for name in ('metrics.json', 'reconstruction-config.yaml', 'modeling/results.json'):
        if (root / name).is_file():
            paths.add(root / name)
    paths.update(path for path in (root / 'physics').rglob('*') if path.is_file())
    new_layout = bool(candidate.info.get('evidence_layout'))
    parent = evidence_path(root, 'checkpoints' if new_layout else 'fitting/checkpoints')
    parent.mkdir(parents=True, exist_ok=True)
    folder = numbered_path(parent, 'checkpoint')
    final = evidence_path(root, 'fitting/final')
    source = selected_comparison(root, final)
    images = comparison_manifest(root, source)
    manifest = {'scores': scores, 'signature': signature, 'files': {}, 'authoring_run': run_identity(candidate)}
    if new_layout:
        manifest.update(schema=CHECKPOINT_SCHEMA, report=report)
        if images is not None:
            manifest['comparison'] = _reference(root, source / 'manifest.json')
            for name, reference in images['images'].items():
                evidence_member(root, reference)
                manifest['files'][name] = reference
        else:
            for path in final.glob('previews/*/*.png'):
                evidence_path(root, path)
                manifest['files'][path.relative_to(final).as_posix()] = _image_asset(root, path, sha(path))
    else:
        paths.update(path for path in (final / 'previews').rglob('*') if path.is_file())

    with TemporaryDirectory(dir=parent, prefix='.checkpoint-') as directory:
        staged = Path(directory)
        write(staged / 'scene.yaml', candidate.scene)
        manifest['scene_sha256'] = sha(staged / 'scene.yaml')
        if not new_layout:
            write(staged / 'report.json', report)
            manifest['report_sha256'] = sha(staged / 'report.json')
        for index, path in enumerate(sorted(paths), 1):
            name = evidence_path(root, path).relative_to(root).as_posix()
            location = Path('payload', f'{index:04d}-{path.name}') if new_layout else Path('files', name)
            checksum = sha(path)
            _publish_bytes(path, staged / location, checksum)
            manifest['files'][name] = ({'path': (folder / location).relative_to(root).as_posix(), 'sha256': checksum}
                                       if new_layout else checksum)
        write(staged / 'manifest.json', manifest)
        staged.rename(folder)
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
            if any(path_has_symlink(root, path) for root in roots):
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
        for kind, path, digest in prepared:
            if kind == 'images' and path.suffix.lower() == '.png' and candidate.info.get('evidence_layout'):
                asset = _image_asset(candidate.root, path, digest)
                target = candidate.root / asset['path']
            else:
                name = path.name
                if name in occupied:
                    name = str(len(occupied) + 1) + '_' + name
                occupied.add(name)
                target = folder / 'artifacts' / name
                _publish_bytes(path, target, digest)
            row[kind].append({'path': target.relative_to(root).as_posix(), 'sha256': digest,
                              'source': os.path.relpath(path, candidate.project.root)})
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
    previews = evidence_path(candidate, source if direct else source/'previews')
    manifest = comparison_manifest(candidate, source)
    def lookup(relative):
        reference = manifest['images'].get(relative)
        return evidence_member(candidate, reference) if reference else None

    views, sheets = comparison_sheets(rows, previews,
                                      evidence_path(candidate, f'evidence/dashboard/{label}'),
                                      recover=True, reuse_sheets=source,
                                      lookup=lookup if manifest is not None else None)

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
    if not evidence_path(candidate, 'candidate.json').is_file():
        raise ValueError('Expected a Candidate directory containing candidate.json')
    root = evidence_path(candidate, 'evidence')
    root.mkdir(exist_ok=True)
    target = evidence_path(candidate, 'evidence/index.html')
    legacy = evidence_path(candidate, 'evidence/index.legacy.html')
    if backup_legacy and target.is_file() and not legacy.exists():
        shutil.copyfile(target, legacy)
    report = catalog_mapping(evidence_path(candidate, 'reconstruction.json')) if report is None else report
    timeline = []
    comparisons = []
    stages = report.get('stages', {})
    validations = evidence_path(candidate, 'workspace/validations')
    for review in sorted(validations.glob('review_*'), key=lambda path: int(path.name[7:]) if path.name[7:].isdigit() else 0):
        if not review.is_dir() or review.is_symlink() or not review.name[7:].isdigit():
            continue
        name = review.name

        def saved(*parts):
            return catalog_mapping(evidence_path(candidate, review.relative_to(candidate).joinpath(*parts)))

        side = saved('side_lock', 'report.json')
        checkpoint = saved('alignment_checkpoint.json').get('reconstruction_state', {}).get('alignment_locks', {})
        if side.get('status') == 'READY_FOR_VISUAL_LOCK' and ('side' in checkpoint or stages.get('side_tf', {}).get('review') == name):
            fit = side['fit']
            loo = side.get('loo_mean_px'), side.get('loo_max_px')
            stats = f"적합 평균 {fit['mean_px']:.2f} px · 최대 {fit['max_px']:.2f} px"
            stats += f" · LOO 평균 {loo[0]:.2f} px · 최대 {loo[1]:.2f} px" if None not in loo else ' · LOO 미기록'
            source = review/'side_lock'
            if not any((source/i/'overlay.png').is_file() for i in side['poses'] if identifier(i)):
                replay = evidence_path(candidate, f'evidence/side-replay/{name}')
                proof = catalog_mapping(evidence_path(candidate, replay/'provenance.json'))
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
        source = evidence_path(candidate, receipt.get('comparison', (review/'comparison').relative_to(candidate)))
        if not source.is_relative_to(validations):
            raise ValueError('Comparison must point to a Builder review')
        if 'manifest' in receipt and evidence_member(candidate, receipt['manifest']) != source / 'manifest.json':
            raise ValueError('Visual review manifest points to another comparison')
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
        source = selected_comparison(candidate, evidence_path(candidate, 'fitting/final'))
        metrics = catalog_mapping(evidence_path(candidate, 'metrics.json')) or catalog_mapping(source/'metrics.json')
        signature = report.get('input_signature')
        if status == 'PARTIAL_DRAFT':
            signature = catalog_mapping(evidence_path(candidate, 'workspace/draft.json')).get('signature', signature)
        signature = signature or metrics.get('input_signature')
        if signature and (metrics.get('input_signature') != signature or (comparison_manifest(candidate, source) is None and not (source/'previews').is_dir())):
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
