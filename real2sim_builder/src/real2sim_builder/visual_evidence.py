"""Candidate-owned visual work records and links to their source files."""
from pathlib import Path
import copy
import html
import shutil
import os
from .files import digest,read,write,sha
from .candidate import exclusive
from .scene import identifier
from scene_contract.naming import numbered_path


def run_identity(candidate):
    signature = candidate.project.signature(candidate.scene)
    memo = candidate.root / 'reconstruction_memo.json'
    guide = candidate.root / 'workspace/work/inputs/AGENTS.md'
    return digest([signature['scene_memo_sha256'], signature['evidence_sha256'],
                   candidate.info.get('source_revision'),
                   sha(memo) if memo.is_file() else None,
                   sha(guide) if guide.is_file() else None])


def record(candidate,stage,status,*,images=(),files=(),summary='',details=None):
    """Append one durable attempt; never overwrite earlier results or invent renders."""
    identifier("stage_"+stage)
    if status not in ('RUNNING','COMPLETE','FAILED','STOPPED','REUSED','NOT_VERIFIED','NEEDS_MORE_DATA'):
        raise ValueError('Unknown visual evidence status')
    prepared=[]
    for kind,paths in (('images',images),('files',files)):
        for raw in paths:
            path=Path(raw)
            if not path.is_absolute():path=candidate.root/path
            if path.is_symlink()or any(p.is_symlink()for p in path.parents if p!=candidate.project.root.parent):
                raise ValueError('Evidence symlink is forbidden')
            if not path.resolve().is_relative_to(candidate.project.root.resolve()):
                from .scene import local_path
                try:checked=local_path(candidate.project.root,os.path.relpath(path,candidate.project.root))
                except ValueError:raise ValueError('Evidence is outside Project')from None
                if checked.resolve()!=path.resolve():raise ValueError('Evidence is outside Project')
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
