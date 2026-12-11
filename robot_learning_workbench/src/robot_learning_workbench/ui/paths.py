"""UI output paths and generated session Recipes."""
from itertools import count
from pathlib import Path
import os
import sys
import time

# Default locations offered by Studio. Saved Recipes supply their own output path.
GROUPS = {
    'teleoperation': 'source', 'scene': 'scenes', 'source': 'source', 'annotation': 'annotation',
    'datagen': 'datagen', 'curation': 'curation', 'convert': 'dataset', 'merge': 'dataset', 'train': 'policy',
    'simulation_evaluation': 'evaluation', 'offline_validation': 'evaluation', 'real_evaluation': 'evaluation',
    'capture': 'evaluation', 'precision_calibration': 'evaluation', 'real_sim': 'evaluation',
}

_INPUT_GROUPS = {'policy': 'policy', 'checkpoint': 'policy', 'scene': 'scenes',
                 'dataset': 'dataset', 'artifact': 'dataset'}
_DATASET_PICKER_GROUPS = {'annotation': 'source', 'datagen': 'annotation'}


def output_path(workspace,stage,name=None):
    from scene_contract.naming import numbered_path
    group=GROUPS[stage];name=name or numbered_path(Path(workspace)/group,stage).name
    if not isinstance(name,str) or not name.strip() or name in ('.','..') or Path(name).name!=name or '/' in name or '\\' in name:raise ValueError('One explicit Run name required')
    return Path(workspace).resolve()/group/name


def recipe_output_path(workspace, stage):
    from scene_contract.naming import numbered_path

    if stage == 'source':
        return numbered_path(Path(workspace) / GROUPS[stage], 'demo')
    if stage in ('hub_download', 'hub_upload'):
        return numbered_path(Path(workspace) / 'dataset', stage)
    return output_path(workspace, stage)


def save_session_recipe(directory, prefix, recipe):
    """Give a fresh session a numbered Recipe and an unused output path."""
    import yaml
    from ..run import RunError, check_new_output

    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%d')
    for index in count(1):
        output = root / f'{prefix}_{stamp}_{index:02d}'
        try:
            check_new_output(output)
        except RunError:
            continue
        path = output.with_suffix('.yaml')
        content = yaml.safe_dump({**recipe, 'output': {'directory': str(output)}},
                                 sort_keys=False, allow_unicode=True)
        try:
            stream = path.open('x', encoding='utf-8')
        except FileExistsError:
            continue
        with stream:
            stream.write(content)
        return path


def run_result_path(handle):
    from ..run import output_matches_run

    path = Path(handle['output_path'])
    return path if path.exists() and output_matches_run(path, handle.get('run_dir')) else None


def input_directory(workspace,stage,key):
    group = _INPUT_GROUPS.get(key)
    if key == 'dataset':
        group = _DATASET_PICKER_GROUPS.get(stage, group)
    return Path(workspace).resolve()/group if group else Path(workspace).resolve()


def protected_destination(path, *, backend_python=None, workspace=None):
    """Preserve original projects and installed runtimes for the current account."""
    target=Path(path).resolve()
    roots=[Path.home()/name for name in ('miniconda3','IsaacLab')]
    roots.extend((Path(sys.prefix),Path(sys.base_prefix)))
    for name in ('ISAACLAB_ROOT','CONDA_PREFIX'):
        if os.environ.get(name):roots.append(Path(os.environ[name]))
    python=backend_python or os.environ.get('BACKEND_PYTHON')
    if python:
        executable=Path(python).expanduser().absolute()
        roots.append(executable)
        # A command/wrapper outside a bin layout does not identify an install
        # prefix. In particular /no/worker must never protect the whole '/'.
        prefix=executable.parent.parent
        if executable.parent.name=='bin'and prefix!=Path(prefix.anchor):
            container=prefix.parent.parent if prefix.parent.name=='envs'else prefix
            roots.append(prefix if container==Path(container.anchor)else container)
    if workspace:roots.extend(Path(workspace)/name for name in ('scenes','devices','runtime','.assets'))
    if any(target.is_relative_to(root.resolve()) for root in roots):return True
    # Other checkouts are protected by their own Git boundary, without knowing
    # any unrelated project's name or installation location.
    project=Path(__file__).resolve().parents[4]
    return any(parent!=project and (parent/'.git').exists() for parent in target.parents)
