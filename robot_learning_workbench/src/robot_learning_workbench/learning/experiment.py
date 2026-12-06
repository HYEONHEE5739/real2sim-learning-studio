"""Run-level provenance. Only resolved inputs and published checkpoints are recorded."""
from hashlib import sha256
from pathlib import Path
import subprocess

from ..data.native import atomic_json, decode_json, digest, read_json


def _git_commit():
    try:
        result = subprocess.run(['git', '-C', str(Path(__file__).parent), 'rev-parse', 'HEAD'],
                                capture_output=True, text=True, check=True, timeout=2)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _training_origin(checkpoint_path, record):
    if not checkpoint_path:
        return {}
    path = Path(checkpoint_path)
    if path.parent.name != 'checkpoints':
        return {}
    try:
        metadata = read_json(path.parents[1] / 'experiment_manifest.json')
    except (OSError, ValueError):
        return {}
    dataset_identity = record.get('dataset_identity') or {}
    if (not isinstance(metadata, dict) or metadata.get('stage') != 'train'
            or not dataset_identity.get('metadata_sha256')
            or metadata.get('dataset_metadata_sha256') != dataset_identity['metadata_sha256']):
        return {}
    if metadata.get('checkpoint_path') == str(path):
        return metadata
    if record.get('recipe_sha256') and record['recipe_sha256'] == metadata.get('recipe_sha256'):
        return {**metadata, 'previous_checkpoint': None}
    return {}


def _earlier_sealed_checkpoint(checkpoint_path, record):
    if not checkpoint_path or not record.get('recipe_sha256') or type(record.get('step')) is not int:
        return None
    current = Path(checkpoint_path)
    if current.parent.name != 'checkpoints' or not current.name.isdecimal():
        return None
    try:
        candidates = sorted((path for path in current.parent.iterdir()
                             if path.name.isdecimal() and int(path.name) < record['step']),
                            key=lambda path: int(path.name), reverse=True)
    except OSError:
        return None
    for path in candidates:
        try:
            seal = read_json(path / 'workbench-checkpoint.json')
        except (OSError, ValueError):
            continue
        if (isinstance(seal, dict) and seal.get('complete') is True and seal.get('step') == int(path.name)
                and seal.get('recipe_sha256') == record['recipe_sha256']
                and seal.get('dataset_identity') == record.get('dataset_identity')):
            return str(path)
    return None


def _recorded_dataset_version(record):
    from ..data.native import DatasetIdentity, load_catalog

    if not record.get('dataset_path') or not record.get('dataset_identity'):
        return None
    try:
        dataset = load_catalog(record['dataset_path'], expected=DatasetIdentity(**record['dataset_identity']))
        if dataset.kind == 'lerobot':
            return read_json(dataset.root / 'meta/info.json').get('codebase_version')
    except (OSError, ValueError, TypeError):
        return None


def _scene_profile(scene):
    if scene is None:
        return None
    from ..robot.effective_profile import FILENAME

    for item in scene.files:
        if item.path == FILENAME:
            path = scene.root / FILENAME
            profile_name = None
            try:
                raw = path.read_bytes()
                if sha256(raw).hexdigest() == item.sha256:
                    record = decode_json(raw)
                    profile_name = record.get('profile_name') if isinstance(record, dict) else None
            except (OSError, ValueError):
                pass  # The package verifier owns integrity. A display field is optional.
            return {'profile_name': profile_name, 'sha256': item.sha256, 'source': 'scene',
                    'enabled': False, 'scope': 'scene_snapshot_only'}
    return None


def _dataset_scene_profile(dataset, identity):
    """Resolve an exact registered Scene snapshot when the Dataset only pins its identity."""
    if not all(identity.get(field) for field in ('scene_id', 'revision', 'manifest_sha256')):
        return None
    workspace = next((parent for parent in dataset.root.parents if parent.name == 'workbench_runs'), None)
    if workspace is None:
        return None
    from ..scene_preparation import CATALOG_ERRORS, catalog_projects, registered_scene, scene_registration

    for project in catalog_projects(workspace):
        if project.info['id'] != identity['scene_id']:
            continue
        try:
            registration = scene_registration(project, identity['revision'])
            if registration.get('manifest_sha256') == identity['manifest_sha256']:
                package, _ = registered_scene(project, identity['revision'])
                if package.identity.manifest_sha256 == identity['manifest_sha256']:
                    return _scene_profile(package)
        except CATALOG_ERRORS:
            continue
    return None


def write_experiment_manifest(plan, *, dataset=None, training_config=None, checkpoints=(),
                              policy_record=None, correction=None):
    from ..recipe import _plain

    inputs = plan.resolved_inputs
    documents = plan.input_documents
    execution = plan.effective_settings['execution']
    policy_record = policy_record or {}
    scene_identity = _plain(getattr(plan, 'scene_identity', None)) or {}
    checkpoint_path = inputs.get('policy', {}).get('path')
    previous_checkpoint = None
    dataset_entry = inputs.get('dataset', {})
    dataset_sha = dataset_version = None
    dataset_identity = policy_record.get('dataset_identity') or {}
    calibration = correction
    if plan.stage == 'train':
        checkpoints = sorted(checkpoints, key=lambda item: item['step'])
        parent = inputs.get('checkpoint', inputs.get('policy', {})).get('path')
        checkpoint_path = checkpoints[-1]['path'] if checkpoints else None
        previous_checkpoint = checkpoints[-2]['path'] if len(checkpoints) > 1 else parent
        policy_config = training_config['policy']
        config = training_config
        seed = training_config.get('seed')
        if dataset is not None:
            dataset_identity = vars(dataset.identity)
            dataset_sha = dataset_entry.get('identity') or dataset_identity.get('metadata_sha256')
            if dataset.kind == 'lerobot':
                dataset_version = read_json(dataset.root / 'meta/info.json').get('codebase_version')
            source = dataset.execution
            scene_identity = source.get('scene_identity') or scene_identity
            if profile_sha := source.get('effective_joint_profile_sha256'):
                calibration = {'sha256': profile_sha, 'profile_name': source.get('effective_joint_profile_name'),
                               'source': 'dataset', 'scope': 'dataset_lineage'}
    else:
        policy_config = documents.get('policy_config', {})
        config = {'recipe_sha256': getattr(plan, 'recipe_sha256', None),
                  'settings': plan.effective_settings, 'policy': policy_config,
                  'engine': documents.get('engine_config'), 'functions': getattr(plan, 'function_bindings', {})}
        seed = execution.get('seed')
        origin = _training_origin(checkpoint_path, policy_record)
        dataset_version = origin.get('dataset_version') or _recorded_dataset_version(policy_record)
        dataset_sha = origin.get('dataset_sha256')
        previous_checkpoint = origin.get('previous_checkpoint')
        if not previous_checkpoint or not Path(previous_checkpoint).is_dir():
            previous_checkpoint = _earlier_sealed_checkpoint(checkpoint_path, policy_record)
        if calibration is None and plan.stage == 'simulation_evaluation':
            calibration = _scene_profile(getattr(plan, 'scene', None))
    metadata_sha = dataset_identity.get('metadata_sha256')
    contract = policy_record.get('control_contract') or documents.get('policy_contract') or {}
    if not contract and dataset is not None:
        contract = (getattr(dataset, 'metadata', None) or {}).get('control_contract') or {}
    scene_identity = scene_identity or contract.get('scene_identity') or {}
    if calibration is None and dataset is not None:
        calibration = _dataset_scene_profile(dataset, scene_identity)
    manifest = dict(schema_version=1, stage=plan.stage, engine=getattr(plan, 'engine', None),
                    git_commit=_git_commit(), code_identity=getattr(plan, 'code_identity', None),
                    recipe_sha256=getattr(plan, 'recipe_sha256', None),
                    dataset_id=dataset_identity.get('dataset_id'), dataset_version=dataset_version,
                    dataset_sha256=dataset_sha or metadata_sha, dataset_metadata_sha256=metadata_sha,
                    dataset_sha256_scope='prepared_metadata_and_file_sizes' if dataset_sha and dataset_sha != metadata_sha
                    else 'catalog_metadata' if metadata_sha else None,
                    scene_revision=scene_identity.get('revision'), scene_identity=scene_identity or None,
                    calibration_profile=calibration, scene_calibration_sha256=contract.get('calibration_sha256'),
                    policy_type=policy_config.get('type'), config_hash=digest(_plain(config)), seed=seed,
                    checkpoint_path=checkpoint_path, previous_checkpoint=previous_checkpoint)
    atomic_json(plan.output_path / 'experiment_manifest.json', manifest)
    return manifest
