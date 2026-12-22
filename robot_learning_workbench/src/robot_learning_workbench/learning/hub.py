"""Explicit official Hub operations; auth remains in the existing HF credential store.

https://huggingface.co/docs/huggingface_hub/v0.35.3/guides/download
https://huggingface.co/docs/huggingface_hub/v0.35.3/guides/upload
"""
from pathlib import Path
from huggingface_hub import HfApi,snapshot_download
from huggingface_hub.utils import validate_repo_id
from ..data.native import DataError,atomic_json


def api():return HfApi()


def create_repository(repo_id: str, repo_type: str, *, private: bool, confirm: bool) -> dict:
    """Explicit remote mutation only; never create a Repo as an upload fallback."""
    validate(repo_id,repo_type,'main')
    if type(private)is not bool or confirm is not True:raise DataError('HUB_APPROVAL_REQUIRED','hub','Explicit Repo/type/visibility and creation approval required')
    url=api().create_repo(repo_id=repo_id,repo_type=repo_type,private=private,exist_ok=False)
    return dict(repo_id=repo_id,repo_type=repo_type,private=private,url=str(url),created=True)


def validate(repo_id,repo_type,revision):
    validate_repo_id(repo_id)
    if repo_type not in ('model','dataset') or not isinstance(revision,str) or not revision.strip():
        raise DataError('HUB_INPUT_INVALID','hub','Explicit model/dataset type and revision required')


def resolve(repo_id: str,repo_type: str,revision: str) -> dict:
    validate(repo_id,repo_type,revision)
    info=api().repo_info(repo_id,repo_type=repo_type,revision=revision)
    if info.sha is None:
        if getattr(info, 'siblings', None):
            raise DataError('HUB_CONFLICT', 'revision', 'Remote repository has files but no parent commit')
        return dict(repo_id=repo_id, repo_type=repo_type, revision=revision, commit=None, private=info.private)
    if not isinstance(info.sha,str) or len(info.sha)!=40 or any(c not in '0123456789abcdef' for c in info.sha):raise ValueError('Hub did not return a pinned commit')
    return dict(repo_id=repo_id,repo_type=repo_type,revision=revision,commit=info.sha,private=info.private)


def download(resolved: dict) -> str:
    from ..data.lerobot import check_artifact_links

    commit=resolved['commit'];validate(resolved['repo_id'],resolved['repo_type'],commit)
    if len(commit)!=40 or any(c not in '0123456789abcdef' for c in commit):raise ValueError('Resolve revision before download')
    # Official cache owns immutable blobs. No second full copy into Workspace.
    result = snapshot_download(repo_id=resolved['repo_id'],repo_type=resolved['repo_type'],revision=commit)
    root = Path(result).resolve()
    if root.parent.name == 'snapshots' and root.name != commit:
        raise ValueError('Downloaded snapshot differs from requested revision')
    check_artifact_links(root)
    return result


def upload_files(folder, repo_type, *, extra_files=()):
    """Select only official artifacts and files the model publisher explicitly adds."""
    from .policy import inference_files

    root = Path(folder).resolve()
    if repo_type == 'model':
        paths = inference_files(root)
        paths.update(extra_files)
    elif repo_type == 'dataset' and not extra_files:
        paths = {name for path in root.rglob('*') if path.is_file()
                 for name in [path.relative_to(root).as_posix()]
                 if name in {'meta/info.json', 'meta/stats.json', 'meta/tasks.parquet'}
                 or name.startswith(('data/', 'meta/episodes/')) and name.endswith('.parquet')
                 or name.startswith('videos/') and name.endswith('.mp4')}
    else:
        raise ValueError('Invalid repository or extra files')
    for name in paths:
        path = root/name
        if (Path(name).is_absolute() or '..' in Path(name).parts or not path.is_file()
                or path.is_symlink() or not path.resolve().is_relative_to(root)
                or any(part.startswith('.') for part in Path(name).parts)
                or path.name in {'token', 'stored_tokens', 'execution.log'} or path.suffix.lower() in {'.pem', '.key'}):
            raise ValueError(f'Cannot publish {name}')
    return sorted(paths)


def approved_files(folder, options):
    from ..data.io_primitives import file_sha256

    paths = upload_files(folder, options['repo_type'], extra_files=options.get('extra_files', ()))
    return {name: file_sha256(Path(folder)/name) for name in paths}


def upload_target(inputs, opts):
    return dict(repo_id=inputs['repo_id'], repo_type=opts['repo_type'], private=opts['private'],
                revision=inputs.get('revision', 'main'), parent=opts['parent_commit'],
                initial=opts.get('initial_upload', False))


def upload_approval(plan):
    from ..recipe import _plain

    inputs = plan.resolved_inputs
    target = {key: inputs[key]['value'] for key in ('repo_id', 'revision') if key in inputs}
    return dict(files=_plain(inputs['artifact']['files']),
                target=upload_target(target, plan.effective_settings['execution']))


def upload(folder: Path,repo_id: str,repo_type: str,*,parent: str,private: bool,confirm: bool,revision: str='main', expected_files=None, initial=False, extra_files=()) -> dict:
    from ..data.lerobot import check_artifact_links, prepare_upload_dataset

    validate(repo_id,repo_type,revision)
    if confirm is not True or type(private) is not bool:
        raise ValueError('Explicit upload confirmation and visibility required')
    if parent is None:
        if initial is not True:
            raise ValueError('Explicit first upload confirmation required')
    elif initial or not isinstance(parent, str) or len(parent)!=40 or any(c not in '0123456789abcdef' for c in parent):
        raise ValueError('Explicit parent commit required')
    root=Path(folder).resolve()
    if not root.is_dir():raise ValueError('Explicit local artifact directory required')
    # Never upload workstation credentials/caches or a complete Workspace by accident.
    if repo_type == 'dataset':
        check_artifact_links(root)
    if repo_type=='dataset' and not (root/'meta/info.json').is_file():raise ValueError('Official LeRobot Dataset artifact required')
    if repo_type=='model' and not all((root/n).is_file() for n in ('config.json','model.safetensors','policy_preprocessor.json','policy_postprocessor.json')):raise ValueError('Official Policy and processors required')
    import shutil
    from tempfile import TemporaryDirectory
    from ..data.io_primitives import file_sha256

    paths = upload_files(root, repo_type, extra_files=extra_files)
    if expected_files is not None and paths != sorted(expected_files):
        raise ValueError('Approved artifact files changed before upload')
    # Freeze all bytes and isolate all rewrites from local originals and hardlinks.
    with TemporaryDirectory(prefix='hub-upload-') as tmp:
        staging = Path(tmp)
        for name in paths:
            target = staging / name
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(root / name, target)
            if expected_files is not None and file_sha256(target) != expected_files[name]:
                raise ValueError(f'Approved artifact files changed during staging: {name}')
        if repo_type == 'dataset':
            prepare_upload_dataset(staging)
        if sorted(p.relative_to(staging).as_posix() for p in staging.rglob('*') if p.is_file()) != paths:
            raise ValueError('Upload list changed during staging')
        current=resolve(repo_id,repo_type,revision)
        if current['commit']!=parent or current['private']!=private:raise DataError('HUB_CONFLICT','revision','Remote parent/visibility changed; resolve and review again')
        result=api().upload_folder(repo_id=repo_id,repo_type=repo_type,folder_path=staging,revision=revision,
                                   parent_commit=parent,commit_message='Workbench explicit artifact publication')
    return dict(repo_id=repo_id,repo_type=repo_type,commit=result.oid,url=result.commit_url,private=private)


def run(plan,*,events,commands,approval=None):
    """R03 owns the attempt; a bounded child owns the explicit network operation."""
    import os,sys,json,time,subprocess
    from ..recipe import _plain
    from ..run import StageResult, output_auxiliary_path
    from .train import stop_child
    if plan.output_path.exists():raise ValueError('New Hub receipt output required')
    opts=_plain(plan.effective_settings['execution']);inputs=plan.resolved_inputs
    payload=dict(operation=plan.stage,repo_id=inputs['repo_id']['value'],repo_type=opts['repo_type'],revision=inputs.get('revision',{}).get('value','main'))
    if plan.stage=='hub_upload':
        if approval != upload_approval(plan):
            raise DataError('INPUT_CHANGED', 'artifact', '업로드 대상 또는 파일 내용이 변경되었습니다. 다시 확인하세요.')
        payload.update(folder=inputs['artifact']['path'],expected_files=_plain(inputs['artifact']['files']),parent=opts['parent_commit'],private=opts['private'],confirm=True,
                       initial=opts.get('initial_upload',False), extra_files=opts.get('extra_files',()))
    else:
        revision=payload['revision']
        if len(revision)!=40 or any(c not in '0123456789abcdef' for c in revision):raise ValueError('Resolve and save a commit before downloading')
    env=os.environ.copy();env.update(HF_HUB_OFFLINE='0',HF_DATASETS_OFFLINE='0')
    log=output_auxiliary_path(plan.output_path, '.hub.log');result_file=output_auxiliary_path(plan.output_path, '.hub-result.json')
    payload['result_file']=str(result_file);cancelled=False
    with log.open('xb') as stream:
        child=subprocess.Popen([sys.executable,'-B','-m',__name__],stdin=subprocess.PIPE,stdout=stream,stderr=subprocess.STDOUT,env=env,start_new_session=True)
        try:
            child.stdin.write(json.dumps(payload).encode());child.stdin.close()
            while child.poll() is None:
                for cmd in commands():
                    if cmd['kind']=='cancel':
                        cancelled=True;events({'kind':'command_ack','payload':{'command_id':cmd['command_id'],'status':'completed'}})
                if cancelled:break
                time.sleep(.1)
            code=stop_child(child) if cancelled else child.wait()
        finally:
            if child.poll() is None:stop_child(child)
    if cancelled:return StageResult('cancelled',(),0,{'remote_effect':'unknown' if plan.stage=='hub_upload' else 'not_uploaded','cache_may_be_partial':True})
    if code:raise DataError('HUB_OPERATION_FAILED','hub',f'Official Hub child exit {code}; see {log}',effect='unknown' if plan.stage=='hub_upload' else 'not_applied')
    from ..data.native import read_json
    result=read_json(result_file);plan.output_path.mkdir();atomic_json(plan.output_path/'hub-result.json',result)
    result_file.unlink()
    return StageResult('completed',(str(plan.output_path/'hub-result.json'),),0,result)


def main():
    import json,sys
    request=json.load(sys.stdin);output=Path(request.pop('result_file'));operation=request.pop('operation')
    if operation=='hub_upload':result=upload(**request)
    else:
        result=resolve(**request);result['path']=download(result)
    atomic_json(output,result,exclusive=True)


if __name__=='__main__':main()
