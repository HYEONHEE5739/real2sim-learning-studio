"""Run-level provenance. Only resolved inputs and published checkpoints are recorded."""
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import zlib

from ..data.native import atomic_json, decode_json, digest, read_json


def _git_commit():
    try:
        result = subprocess.run(['git', '-C', str(Path(__file__).parent), 'rev-parse', 'HEAD'],
                                capture_output=True, text=True, check=True, timeout=2)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _manifest_matches_step(metadata, identity, sha):
    return (metadata.get('stage') == 'train' and sha and metadata.get('checkpoint_sha256') == sha
            and identity.get('dataset_id') and metadata.get('dataset_id') == identity['dataset_id']
            and identity.get('metadata_sha256') and metadata.get('dataset_metadata_sha256') == identity['metadata_sha256'])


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
            or metadata.get('dataset_id') not in (None, dataset_identity.get('dataset_id'))
            or metadata.get('dataset_metadata_sha256') != dataset_identity['metadata_sha256']):
        return {}
    if _manifest_matches_step(metadata, dataset_identity, digest(record)):
        return metadata
    if metadata.get('checkpoint_sha256') and metadata.get('checkpoint_path') == str(path):
        return {}
    # A legacy path or a sibling step supplies display hints only. It cannot
    # prove this model saw the feedback recorded in another manifest.
    hints = {key: metadata.get(key) for key in ('dataset_version', 'dataset_sha256')}
    if metadata.get('checkpoint_path') == str(path):
        return {**hints, 'previous_checkpoint': metadata.get('previous_checkpoint')}
    if record.get('recipe_sha256') and record['recipe_sha256'] == metadata.get('recipe_sha256'):
        return hints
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


def _recorded_dataset(record):
    from ..data.lerobot import _feedback_ids
    from ..data.native import DatasetIdentity, load_catalog

    if record.get('dataset_path') and record.get('dataset_identity'):
        try:
            dataset = load_catalog(record['dataset_path'], expected=DatasetIdentity(**record['dataset_identity']))
            if dataset.kind == 'lerobot':
                return read_json(dataset.root / 'meta/info.json').get('codebase_version'), _feedback_ids([dataset])
        except (OSError, ValueError, TypeError, KeyError):
            pass  # The original Dataset can be unavailable for a detached checkpoint.
    return None, []


def _checkpoint_history(record, origin, feedback=()):
    """Union known uses without asserting completeness for a legacy model."""
    from ..data.lerobot import _feedback_ids

    lineage = record.get('training_lineage') or dict(
        input_checkpoint_sha256=None, feedback_history_status='unknown', feedback_evaluations=[])
    known = (origin.get('dataset_mix') or {}).get('feedback_evaluations') or []
    if not (known or feedback):
        return lineage
    uses = [*lineage.get('feedback_evaluations', ()), *known, *feedback]
    return dict(lineage, feedback_evaluations=_feedback_ids([], uses))


def checkpoint_evidence(checkpoint_path, record):
    """Resolve the same verified history for training, evaluation and correction capture."""
    origin = _training_origin(checkpoint_path, record)
    partial = (record.get('training_lineage') or {}).get('feedback_history_status') != 'recorded'
    feedback = []
    if partial or not origin.get('dataset_version'):
        version, feedback = _recorded_dataset(record)
        if version and not origin.get('dataset_version'):
            origin = dict(origin, dataset_version=version)
    return origin, _checkpoint_history(record, origin, feedback if partial else ())


def training_lineage(dataset, *, parent=None, resume=False, prepared_files=None):
    """Freeze feedback once, while the initial model is still the verified input."""
    from ..data.lerobot import _feedback_ids
    from .policy import checkpoint_record

    metadata = getattr(dataset, 'metadata', None) or {}
    # Even external LeRobot catalogs have an fps entry without any provenance.
    sources = [dataset] if metadata else []
    plan = (metadata.get('mix') or {}).get('plan', {})
    known = bool(metadata.get('dataset_id') or metadata.get('mix')) and plan.get('feedback_history_status') != 'unknown'
    inherited = []
    status = 'recorded' if known and not (parent or resume) else 'unknown'
    parent_sha = None
    if parent:
        root = Path(parent).resolve()
        if root.name == 'pretrained_model':
            root = root.parent
        seal = root / 'workbench-checkpoint.json'
        if prepared_files is not None and 'workbench-checkpoint.json' in prepared_files:
            # training_command verified all checkpoint files. Bind the same
            # seal here without rehashing the weights on every saved step.
            raw = seal.read_bytes()
            if sha256(raw).hexdigest() != prepared_files[seal.name]:
                raise ValueError('Input checkpoint changed after preparation')
            record = decode_json(raw)
        elif prepared_files is None and seal.is_file():
            record = checkpoint_record(root)
        else:
            record = None
        if record:
            parent_sha = digest(record)
            _, lineage = checkpoint_evidence(root, record)
            inherited = lineage['feedback_evaluations']
            if known:
                status = lineage['feedback_history_status']
    return dict(input_checkpoint_sha256=parent_sha, feedback_history_status=status,
                feedback_evaluations=_feedback_ids(sources, inherited))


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
                              policy_record=None, correction=None, lineage=None):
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
        if lineage is None:
            lineage = training_lineage(dataset, parent=parent, resume=training_config.get('resume'))
        dataset_mix = (getattr(dataset, 'metadata', None) or {}).get('mix')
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
        origin, lineage = checkpoint_evidence(checkpoint_path, policy_record)
        dataset_version = origin.get('dataset_version')
        dataset_mix = origin.get('dataset_mix')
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
    # The original model input is distinct from the previous step in this run.
    if plan.stage == 'train':
        manifest['input_checkpoint'] = parent
        if checkpoints and checkpoints[-1].get('sha256'):
            manifest['checkpoint_sha256'] = checkpoints[-1]['sha256']
        elif checkpoint_path and (seal := Path(checkpoint_path) / 'workbench-checkpoint.json').is_file():
            record = read_json(seal)
            if (record.get('step') == checkpoints[-1]['step'] and record.get('dataset_identity') == dataset_identity
                    and record.get('recipe_sha256') == manifest['recipe_sha256']):
                manifest['checkpoint_sha256'] = digest(record)
    manifest['input_checkpoint_sha256'] = lineage.get('input_checkpoint_sha256')
    manifest['feedback_history_status'] = lineage['feedback_history_status']
    if dataset_mix or lineage['feedback_evaluations']:
        manifest['dataset_mix'] = {'plan_sha256': (dataset_mix or {}).get('plan_sha256'),
                                   'recipe': (dataset_mix or {}).get('recipe'),
                                   'feedback_evaluations': lineage['feedback_evaluations']}
    if policy_record:
        manifest['checkpoint_sha256'] = digest(policy_record)
    if contract.get('cameras'):
        manifest['policy_cameras'] = sorted(contract['cameras'])
    if plan.stage == 'simulation_evaluation':
        from ..tasks.evaluation import report_limit

        if 'expert_round' in execution:
            manifest['expert_round'] = execution['expert_round']
        bindings = config['functions']
        if bindings.get('success'):
            manifest['evaluation_protocol'] = _plain({
                'task': execution.get('task_instruction'),
                'success': bindings['success'],
                'placements': {role: binding for role, binding in bindings.items() if role.startswith('objects.')},
                'timeout_s': execution.get('timeout_s'), 'max_steps': report_limit(plan), 'seed': seed,
            })
    if plan.stage == 'real_evaluation':
        from ..data.real_evaluation import rollout_limits

        from ..data.control_contract import execution_semantics

        manifest['evaluation_protocol'] = {'task': execution.get('task_instruction'), 'mode': execution.get('mode'),
                                           **rollout_limits(execution)}
        if basis := execution_semantics(plan):
            manifest['evaluation_protocol']['execution_basis_sha256'] = basis
    atomic_json(plan.output_path / 'experiment_manifest.json', manifest)
    return manifest


def evaluation_protocol(stage, manifest, execution, attempts):
    """Reconcile recorded evaluation conditions without comparing policy or device identities."""
    from ..data.curation import EVALUATION_STAGES

    if stage not in EVALUATION_STAGES:
        return None, []
    saved = manifest.get('evaluation_protocol')
    protocol = {}
    issues = set()

    def merge(field, value):
        valid = True
        if field in ('max_steps', 'max_frames'):
            valid = type(value) is int and value > 0
        elif field in ('duration_s', 'timeout_s'):
            valid = ((value is None and field == 'timeout_s')
                     or (type(value) in (int, float) and 0 < value <= sys.float_info.max / 30))
        elif field in ('mode', 'calibration', 'verdict_version') or (field == 'task' and value is not None):
            valid = isinstance(value, str) and bool(value.strip())
        elif field == 'strategy':
            valid = value in ('episodic', 'base')
        elif field == 'success':
            valid = isinstance(value, (str, dict)) and bool(value)
        elif field == 'placements':
            valid = isinstance(value, dict)
        elif field == 'seed':
            valid = type(value) is int
        if not valid:
            issues.add(field + '_invalid')
        elif field in protocol and protocol[field] != value:
            issues.add(field + '_conflict')
        else:
            protocol[field] = value

    def calibration(profile):
        if profile is None:
            return
        if not isinstance(profile, dict):
            issues.add('calibration_invalid')
        elif profile.get('enabled') is False:
            merge('calibration', 'disabled')
        elif profile.get('enabled') is True:
            merge('calibration', profile.get('sha256'))
        elif 'enabled' in profile:
            issues.add('calibration_invalid')

    # Older Sim manifests put the success binding in task when language input was absent.
    if saved is not None and not isinstance(saved, dict):
        issues.add('protocol_invalid')
    else:
        for key, value in (saved or {}).items():
            if key == 'task' and isinstance(value, dict) and value == saved.get('success'):
                continue
            merge(key, value)
    if 'verdict_version' in execution:
        merge('verdict_version', execution['verdict_version'])
    for key in ('single_task', 'task_instruction'):
        if key in execution:
            merge('task', execution[key])
    if stage == 'simulation_evaluation':
        functions = execution.get('source_functions', {})
        if not isinstance(functions, dict):
            issues.add('success_invalid')
        elif 'success' in functions:
            merge('success', functions['success'])
    for attempt in attempts:
        detail = attempt.get('diagnostics', {})
        if 'verdict_version' in detail:
            merge('verdict_version', detail['verdict_version'])
        if 'task_instruction' in detail:
            merge('task', detail['task_instruction'])
        if stage == 'simulation_evaluation' and 'success_function' in detail:
            binding = protocol.get('success')
            if isinstance(binding, dict):
                if binding.get('name') != detail['success_function']:
                    issues.add('success_conflict')
            else:
                merge('success', detail['success_function'])
        if stage == 'real_evaluation':
            calibration(detail.get('joint_correction'))
            if 'execution_mode' in detail:
                merge('mode', detail['execution_mode'])

    if stage == 'simulation_evaluation':
        from ..tasks.evaluation import evaluation_steps

        if 'seed' in manifest and manifest['seed'] is not None:
            merge('seed', manifest['seed'])
        for key in ('placements', 'max_steps', 'seed'):
            if key in execution:
                merge(key, execution[key])
        # Compare the actual step budget, including the legacy ten-second default.
        if 'timeout_s' in protocol:
            merge('max_steps', evaluation_steps(protocol.pop('timeout_s')))
        if 'success' in protocol:
            protocol.setdefault('task', None)
            binding = protocol['success']
            name = binding.get('name') if isinstance(binding, dict) else binding
            if name in ('pick_place.v8_evaluation', 'pick_place.placement'):
                protocol.setdefault('verdict_version', 'pick_place.goal/1')
        elif not saved:
            issues.add('success_unknown')
    else:
        calibration(manifest.get('calibration_profile'))
        for key in ('strategy', 'mode', 'max_frames', 'timeout_s', 'duration_s'):
            if key in execution:
                merge(key, execution[key])
        limits = ('duration_s',) if protocol.get('strategy') == 'base' else ('max_frames', 'timeout_s')
        for key in ('strategy', 'mode', 'calibration', *limits):
            if key not in protocol:
                issues.add(key + '_unknown')
    return protocol or None, sorted(issues)


def _summary_outcomes(summary):
    """Only legacy Sim runs without a Native ledger use the exported counters."""
    counts = {}
    for key in ('attempts', 'successes', 'failures', 'cancelled', 'unscored'):
        value = summary.get(key)
        if value is None and key not in ('attempts', 'successes'):
            continue
        if type(value) is not int or value < 0:
            raise ValueError(f'evaluation-summary.json · invalid {key}')
        counts[key] = value
    attempts = counts.pop('attempts')
    reasons = summary.get('failure_reasons')
    if reasons is not None:
        if not isinstance(reasons, dict) or any(type(count) is not int or count < 0 for count in reasons.values()):
            raise ValueError('evaluation-summary.json · invalid failure_reasons')
        if sum(reasons.values()) > counts.get('failures', attempts - sum(counts.values())):
            raise ValueError('evaluation-summary.json · failure_reasons exceed failures')
    # Unresolved attempts need not have a final verdict.
    if sum(counts.values()) > attempts:
        raise ValueError('evaluation-summary.json · outcomes exceed attempts')
    return dict(attempts=attempts, successes=counts['successes'], failures=counts.get('failures'),
                cancelled=counts.get('cancelled'), failure_reasons=reasons,
                success_rate=counts['successes'] / attempts if attempts else None)


def _measurement(value):
    return type(value) in (int, float) and 0 <= value <= sys.float_info.max


def _comparison_performance(benchmark, warnings):
    """Keep valid measurements, even if another counter or percentile is malformed."""
    def field(mapping, key, prefix='', *, kind=None):
        value = mapping.get(key)
        if value is None:
            return None
        if kind is not None:
            valid = type(value) is kind and (kind is not int or value >= 0)
        else:
            valid = _measurement(value)
        if not valid:
            warnings.append(f'inference_benchmark.json · {prefix}{key} 값 오류 · 미측정')
            return None
        return value

    latency = field(benchmark, 'latency_ms', kind=dict) or {}

    def distribution(name):
        values = field(latency, name, 'latency_ms.', kind=dict) or {}
        return {key: field(values, key, f'latency_ms.{name}.', kind=int if key == 'samples' else None)
                for key in ('samples', 'p50', 'p95')}

    return dict(model_forward_ms=distribution('model_forward'), control_cycle_ms=distribution('control_cycle'),
                peak_vram_mb=field(benchmark, 'peak_vram_mb'), vram_scope=field(benchmark, 'vram_scope', kind=str),
                cycle_scope=field(benchmark, 'cycle_scope', kind=str))


def _checked_feedback(history, root):
    feedback = history.get('feedback_evaluations', []) if isinstance(history, dict) else None
    if not isinstance(feedback, list) or any(
            not isinstance(row, dict) or not isinstance(row.get('dataset_id'), str) or not row['dataset_id']
            for row in feedback):
        raise ValueError(f'Invalid feedback evaluation history in {root}')
    return feedback


def _sealed_checkpoints(root, training, manifest, dataset_identity):
    """Match completed steps to their recorded seals without loading model weights."""
    candidates = training.get('checkpoints', [])
    if not isinstance(candidates, list):
        raise ValueError('training-result.json · invalid checkpoints')
    steps = []
    for candidate in candidates:
        if not isinstance(candidate, dict) or not isinstance(candidate.get('path'), str):
            raise ValueError('training-result.json · invalid checkpoint entry')
        folder = Path(candidate['path']).resolve()
        path = folder / 'workbench-checkpoint.json'
        if not folder.is_relative_to(root / 'checkpoints') or not path.is_file():
            continue
        seal = read_json(path)
        if not isinstance(seal, dict) or seal.get('complete') is not True:
            continue
        identity = seal.get('dataset_identity')
        step = seal.get('step')
        sha = digest(seal)
        expected = [candidate.get('sha256')]
        if manifest.get('checkpoint_path') and Path(manifest['checkpoint_path']).resolve() == folder:
            expected.append(manifest.get('checkpoint_sha256'))
        if (type(step) is not int or step != candidate.get('step') or not isinstance(identity, dict)
                or any(value and identity.get(key) != value for key, value in dataset_identity.items())
                or any(value and value != sha for value in expected)):
            raise ValueError(f'training-result.json · checkpoint identity mismatch · {path}')
        # An unpinned legacy step can be displayed, but its path cannot attest
        # which checkpoint produced the training manifest's feedback history.
        item = dict(path=str(folder), step=step, dataset_identity=identity, sha256=sha if any(expected) else None)
        if item['sha256']:
            origin = manifest if _manifest_matches_step(manifest, identity, sha) else {}
            history = _checkpoint_history(seal, origin)
            item['feedback_evaluations'] = _checked_feedback(history, path)
            if 'input_checkpoint_sha256' in (seal.get('training_lineage') or {}):
                item['input_checkpoint_sha256'] = history['input_checkpoint_sha256']
        steps.append(item)
    return steps


def read_experiment_run(path):
    """Collect saved evidence, with the Native attempt ledger as the outcome authority."""
    from ..data.curation import EVALUATION_STAGES, evaluation_summary
    from ..data.native import DataError, evaluation_sources, history, load_catalog

    root = Path(path).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Select a saved training or evaluation directory')
    files, warnings = {}, []

    def read(name):
        if not (root / name).is_file():
            return {}
        doc = read_json(root / name)
        if not isinstance(doc, dict):
            raise ValueError(f'Expected a JSON object in {root / name}')
        files[name] = str(root / name)
        return doc

    def measurements(name):
        try:
            return read(name)
        except (OSError, ValueError) as error:
            warnings.append(f'{name} · 미측정 · {error}')
            return {}

    manifest = read('experiment_manifest.json')
    mix = manifest.get('dataset_mix')
    if mix is not None:
        _checked_feedback(mix, root)
    benchmark = measurements('inference_benchmark.json')
    validation = measurements('validation.json')
    for key in ('mae', 'rmse', 'mae_rad', 'rmse_rad', 'latency_mean_s', 'peak_rss_mib'):
        value = validation.get(key)
        if value is None:
            continue
        values = value if isinstance(value, list) and key.startswith(('mae', 'rmse')) else [value]
        if not values or not all(map(_measurement, values)):
            warnings.append(f'validation.json · {key} 값 오류 · 미측정')
            validation[key] = None
    training = read('training-result.json')
    execution = {}
    attempts = []
    ledger = None
    evaluation_identity = None
    ancestors = []
    lineage_invalid = False
    outcomes = None
    record = read('run.json')
    if 'expert_round' in manifest or 'expert_round' in (record.get('execution') or {}):
        raise ValueError('전문가 교정 수집은 독립 정책 평가에서 제외됩니다.')
    if 'run.json' in files:
        if not isinstance(record.get('execution'), dict) or not isinstance(record.get('dataset_id'), str):
            raise ValueError('run.json · invalid execution or dataset_id')
        catalog = load_catalog(root)
        execution = catalog.execution
        if execution.get('stage') in EVALUATION_STAGES:
            evaluation_identity = asdict(catalog.identity)
            labels = None
            if execution['stage'] == 'real_evaluation':
                from ..data.real_evaluation import read_manual_labels

                labels = read_manual_labels(catalog)['episodes']
                if (root / 'manual-labels.json').is_file():
                    files['manual-labels.json'] = str(root / 'manual-labels.json')
            attempts = history(root, require_final=True)
            outcomes = evaluation_summary(execution, attempts, labels=labels, catalog=catalog)
            try:
                sources, partial = evaluation_sources(catalog, record=record)
                ancestors = sources[1:]
                if partial:
                    warnings.append('구형 재개 기록 · 직전 부모까지만 남은 구간이 있어 이전 시도 승계 범위를 모두 확인할 수 없습니다.')
            except DataError as error:
                lineage_invalid = True
                warnings.append(str(error))
            ledger = 'verified' if record.get('attempt_ledger_version') == 1 else 'legacy_unsealed'
            if ledger == 'legacy_unsealed':
                warnings.append('구형 평가 원장 · 게시 기록은 확인했으나 종료 시점의 원장 지문은 없습니다.')
    elif any((root / name).exists() for name in ('segments', '.writer.lock', 'provenance.json.gz')):
        raise FileNotFoundError(f'Native 실행 메타데이터 누락 · {root / "run.json"}')
    # A cached summary cannot override a ledger or resurrect a broken Native run.
    rollouts = read('evaluation-summary.json') if outcomes is None else {}
    if 'expert_round' in rollouts:
        raise ValueError('전문가 교정 수집은 독립 정책 평가에서 제외됩니다.')
    stage = manifest.get('stage') or execution.get('stage')
    if not execution and not rollouts and stage in (None, 'real_evaluation') and (root/'hardware-report.json').is_file():
        hardware = read('hardware-report.json')
        if hardware.get('strategy') == 'base':
            stage = 'real_evaluation'
            execution = {k: hardware[k] for k in ('mode', 'strategy', 'duration_s') if k in hardware}
            execution['engine'] = 'real'
            warnings.append('Base · 회차 채점 없음')
    stage = stage or ('simulation_evaluation' if rollouts else 'offline_validation' if validation else 'train' if training else None)
    if stage is None or (manifest.get('stage') and execution.get('stage') and stage != execution['stage']):
        raise ValueError(f'No consistent saved experiment evidence in {root}')
    if rollouts.get('latest') is not None:
        # Legacy runs may retain the last attempt's diagnostics only in the summary.
        attempts = [{'diagnostics': rollouts['latest']}]
    protocol, issues = evaluation_protocol(stage, manifest, execution, attempts)
    if lineage_invalid:
        issues.append('evaluation_lineage_invalid')

    def reconcile(key, recorded, declared):
        if recorded is not None and declared is not None and recorded != declared:
            issues.append(key + '_conflict')
        return recorded if recorded is not None else declared

    def engine_name(value):
        return 'isaac' if value == 'isaaclab' else value

    engine = reconcile('engine', engine_name(execution.get('engine')), engine_name(manifest.get('engine')))
    scene = reconcile('scene', execution.get('scene_identity'), manifest.get('scene_identity'))
    checkpoint_sha = reconcile('checkpoint', execution.get('policy_identity'), manifest.get('checkpoint_sha256'))
    training_dataset = execution.get('policy_training_dataset') or {}
    if not isinstance(training_dataset, dict):
        raise ValueError('Invalid policy_training_dataset')
    dataset_identity = dict(
        dataset_id=reconcile('dataset', training_dataset.get('dataset_id'), manifest.get('dataset_id')),
        metadata_sha256=reconcile('dataset_metadata', training_dataset.get('metadata_sha256'), manifest.get('dataset_metadata_sha256')))
    lineage_status = manifest.get('feedback_history_status', 'unknown')
    if any(key in issues for key in ('checkpoint_conflict', 'dataset_conflict', 'dataset_metadata_conflict')):
        mix = None
        lineage_status = 'unknown'
        warnings.append('평가 기록과 매니페스트의 모델 또는 학습 데이터가 달라 학습 이력을 연결하지 않았습니다.')
    if scene is not None and not isinstance(scene, dict):
        raise ValueError(f'Invalid scene identity in {root}')
    if outcomes is None and rollouts:
        if stage != 'simulation_evaluation':
            raise ValueError(f'Unexpected simulation summary for {stage}')
        outcomes = _summary_outcomes(rollouts)
        ledger = 'summary_only'
    if outcomes is not None:
        if any(not isinstance(name, str) or not name.strip() for name in outcomes.get('failure_reasons') or {}):
            raise ValueError('Invalid failure_reasons in evaluation')
        outcomes['denominator'] = ('all_recorded_attempts' if stage == 'simulation_evaluation'
                                   else 'manually_scored_completed_execute_episodes')
        if stage == 'real_evaluation':
            outcomes['success_rate'] = outcomes['manual']['success_rate']
        elif not execution and rollouts.get('denominator') not in (
            None, 'all recorded attempts, including rejection/errors/cancellation'
        ):
            outcomes['denominator'] = rollouts['denominator']
    checkpoint = manifest.get('checkpoint_path') or (outcomes or {}).get('policy_checkpoint')
    sealed_checkpoints = []
    if stage == 'train':
        sealed_checkpoints = _sealed_checkpoints(root, training, manifest, dataset_identity)
        if sealed_checkpoints:
            latest = max(sealed_checkpoints, key=lambda row: row['step'])
            if not all(dataset_identity.values()):
                dataset_identity = {key: latest['dataset_identity'].get(key) for key in dataset_identity}
            if checkpoint is None or Path(checkpoint).resolve() == Path(latest['path']):
                checkpoint, checkpoint_sha = latest['path'], latest['sha256']
    cameras = manifest.get('policy_cameras')
    if cameras is not None and (not isinstance(cameras, list) or not all(isinstance(k, str) for k in cameras)):
        warnings.append('experiment_manifest.json · policy_cameras 형식 오류')
        cameras = None
    return dict(path=str(root), stage=stage, evidence=files, warnings=warnings, conditions=dict(
        engine=engine,
        scene_identity=scene, scene_revision=(scene or {}).get('revision') or manifest.get('scene_revision'),
        policy_type=manifest.get('policy_type') or (outcomes or {}).get('policy_type'),
        checkpoint=checkpoint, checkpoint_sha256=checkpoint_sha, sealed_checkpoints=sealed_checkpoints,
        checkpoint_step=(outcomes or {}).get('policy_checkpoint_step', validation.get('checkpoint_step')),
        dataset_identity=dataset_identity,
        mix=mix, cameras=cameras, ledger=ledger, protocol_issues=issues,
        feedback_history_status=lineage_status,
        input_checkpoint_sha256=manifest.get('input_checkpoint_sha256'),
        recipe_sha256=manifest.get('recipe_sha256'), config_hash=manifest.get('config_hash'),
        seed=manifest.get('seed', execution.get('seed')), protocol=protocol,
        evaluation_identity=evaluation_identity, evaluation_ancestors=ancestors),
        outcomes=outcomes, performance=_comparison_performance(benchmark, warnings),
        offline_validation=validation or None, training=training or None)


def read_comparison_run(path, *, expected=None):
    """Expose a missing or unreadable run without dropping other comparison rows."""
    root = Path(path)
    try:
        if expected is None:
            root = root.resolve()
        else:
            from ..results import verify_comparison_choice
            verify_comparison_choice(root, expected)
        row = read_experiment_run(root)
        if expected is not None:
            verify_comparison_choice(root, expected)
        return row
    except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, zlib.error, RuntimeError) as error:
        status = 'missing' if isinstance(error, FileNotFoundError) or getattr(error, 'code', None) == 'DATA_MISSING' else 'unreadable'
        return dict(path=str(root), availability=status,
                    error=f'run · {"실행 결과 누락" if status == "missing" else "실행 결과 읽기 불가"} · {root} · {error}',
                    stage=None, evidence={}, conditions=None, outcomes=None, performance=None)


def compare_saved_runs(paths, *, baseline, selections=None):
    """CLI paths are resolved here. Studio paths already identify a pinned selection."""
    if selections is None:
        def canonical(path):
            try:
                return str(Path(path).resolve())
            except (RuntimeError, OSError):
                # Isolate a broken symlink as one unreadable row in read_comparison_run.
                return str(Path(path).absolute())

        paths = dict.fromkeys(map(canonical, paths))
        baseline = canonical(baseline)
    rows = [read_comparison_run(path, expected=selections[path] if selections is not None else None)
            for path in paths]
    return compare_experiments(rows, baseline=baseline)


def _comparison_hint(choice, name):
    """Read only small local hints to narrow the search. Recheck ownership on final read."""
    try:
        doc = read_json(Path(choice['path']) / name)
        return doc if isinstance(doc, dict) else {}
    except (ValueError, OSError):
        return {}


def _training_evidence(choices, conditions):
    """Keep all verified uses. Only infer a parent from unambiguous evidence."""
    identity = conditions['dataset_identity']
    sha = conditions['checkpoint_sha256']
    if not sha or not all(identity.values()):
        return {}, None
    runs, claims = {}, set()
    for item in choices:
        if item['stage'] != 'train':
            continue
        manifest = _comparison_hint(item, 'experiment_manifest.json')
        if manifest.get('checkpoint_sha256') != sha:
            steps = _comparison_hint(item, 'training-result.json').get('checkpoints')
            if not isinstance(steps, list) or not any(isinstance(s, dict) and s.get('sha256') == sha for s in steps):
                continue
        training = read_comparison_run(item['path'], expected=item)
        trained = training['conditions'] or {}
        for step in trained.get('sealed_checkpoints', ()):
            if step['sha256'] != sha or step['dataset_identity'] != identity:
                continue
            runs[item['path']] = training
            history = digest(step['feedback_evaluations'])
            parent = trained['input_checkpoint_sha256'] if trained['checkpoint_sha256'] == sha else None
            if isinstance(parent, str) and parent:
                claims.add((parent, history))
            parent = step.get('input_checkpoint_sha256', parent)
            claims.add((parent if isinstance(parent, str) else None, history))
    return runs, claims.pop()[0] if len(claims) == 1 else None


def auto_compare_evaluation(workspace, path, *, expected_run_id=None, expected=None, baseline=None):
    """Resolve a finished evaluation's parent without guessing from paths, step numbers or recency."""
    from ..data.curation import EVALUATION_STAGES
    from ..results import comparison_choices, verify_comparison_choice

    path = str(Path(path).resolve())
    extra = [path] + ([baseline['path']] if baseline else [])
    choices = comparison_choices(workspace, extra)
    current = next((item for item in choices if item['path'] == path), None)

    proof = []

    def result(status, reason, candidates=(), report=None):
        return dict(status=status, reason=reason, current=current, candidates=list(candidates),
                    evidence=proof, report=report)

    if (not current or current['stage'] not in EVALUATION_STAGES
            or (expected_run_id is not None and current['run_id'] != expected_run_id)
            or (expected is not None and current != expected)):
        current = None
        return result('unavailable', '평가 결과가 누락되거나 교체되었습니다. 다시 선택하세요.')
    target = read_comparison_run(path, expected=current)
    conditions = target['conditions']
    if not conditions:
        current = None
        return result('unavailable', target['error'])
    others = [item for item in choices if item['stage'] in EVALUATION_STAGES and item['path'] != path]
    if baseline and baseline not in others:
        return result('unavailable', '기준 평가가 현재 평가와 같거나 변경되었습니다. 다시 선택하세요.')

    parent = conditions['input_checkpoint_sha256']
    conflicts = {'checkpoint_conflict', 'dataset_conflict', 'dataset_metadata_conflict'}

    def evidence_for(row):
        if conflicts.intersection(row['protocol_issues']):
            return {}, None
        return _training_evidence(choices, row)

    training, verified_parent = evidence_for(conditions)
    if conflicts.intersection(conditions['protocol_issues']):
        parent = None
    elif parent is None and 'input_checkpoint_sha256' not in _comparison_hint(current, 'experiment_manifest.json'):
        parent = verified_parent
    if not baseline and (not isinstance(parent, str) or len(parent) != 64
                         or any(c not in '0123456789abcdef' for c in parent)):
        return result('choose' if others else 'waiting',
                      '초기 학습이거나 부모 체크포인트 근거가 없습니다. 기준 평가를 선택하세요.', others)

    matches = []
    for item in ([baseline] if baseline else others):
        if not baseline:
            hint = _comparison_hint(item, 'experiment_manifest.json').get('checkpoint_sha256')
            if not hint:
                execution = _comparison_hint(item, 'run.json').get('execution')
                hint = execution.get('policy_identity') if isinstance(execution, dict) else None
            if hint != parent:
                continue
        prior = read_comparison_run(item['path'], expected=item)
        evidence = prior['conditions']
        if not evidence:
            if baseline:
                return result('unavailable', prior['error'])
            continue
        if not baseline and (evidence['checkpoint_sha256'] != parent
                             or conflicts.intersection(evidence['protocol_issues'])):
            continue
        if conditions['evaluation_identity'] and conditions['evaluation_identity'] == evidence['evaluation_identity']:
            if baseline:
                return result('unavailable', '현재 평가와 같은 기록은 기준으로 선택할 수 없습니다.')
            continue
        prior_training, _ = evidence_for(evidence)
        linked = training | prior_training
        # Let the existing comparator incorporate feedback from a verified
        # legacy training row. The UI receives only the two evaluated runs.
        report = compare_experiments([prior, target, *linked.values()], baseline=item['path'])
        report['runs'] = report['runs'][:2]
        report['comparisons'] = report['comparisons'][:1]
        matches.append((item, report, linked))
    if not matches:
        return result('waiting', '부모 체크포인트의 저장된 평가가 필요합니다.', others)
    if len(matches) > 1:
        compatible = [entry for entry in matches if not set(
            entry[1]['comparisons'][0]['incomparable_conditions']) - {'feedback_retest'}]
        if len(compatible) != 1:
            return result('choose', '가능한 기준 평가가 여러 개입니다. 직접 선택하세요.',
                          [item for item, _, _ in matches])
        matches = compatible
    prior, report, linked = matches[0]
    proof = [item for item in choices if item['path'] in linked]
    try:
        for selected in (prior, current, *proof):
            verify_comparison_choice(Path(selected['path']), selected)
    except (OSError, ValueError, RuntimeError) as error:
        current = None
        return result('unavailable', str(error))
    return result('compared', '직접 선택한 기준 평가' if baseline else '입력 체크포인트로 연결한 기준 평가',
                  [prior], report)


def compare_experiments(runs, *, baseline):
    """Compare evidence without combining distributions or incomparable verdicts."""
    rows = [dict(run) for run in runs]
    indexed = {row['path']: row for row in rows}
    if len(rows) < 2 or len(indexed) != len(rows) or baseline not in indexed:
        raise ValueError('Provide at least two distinct runs and a baseline from that set')
    first = indexed[baseline]
    comparisons = []
    linked_feedback = {row['path']: set() for row in rows}

    def diff(before, after, scale=1.):
        return None if before is None or after is None else (after - before) * scale

    for row in rows:
        conditions, reference = row['conditions'], first['conditions']
        row['training_runs'] = []
        if conditions is None or reference is None:
            if row['path'] != baseline:
                comparisons.append(dict(run=row['path'], outcome_comparable=False,
                    incomparable_conditions=['baseline_unavailable' if reference is None else 'run_unavailable'],
                    success_rate_delta_pp=None, model_forward_p50_delta_ms=None,
                    model_forward_p95_delta_ms=None, control_cycle_p95_delta_ms=None, peak_vram_delta_mb=None))
            if conditions is None:
                continue
        identity = conditions['dataset_identity']
        if row['stage'] != 'train' and all(identity.values()):
            for train in rows:
                trained = train['conditions']
                if train['stage'] != 'train':
                    continue
                checkpoints = trained['sealed_checkpoints'] or [
                    {'sha256': trained['checkpoint_sha256'], 'path': trained['checkpoint'],
                     'feedback_evaluations': (trained.get('mix') or {}).get('feedback_evaluations', []),
                     'dataset_identity': trained['dataset_identity']}
                ]
                for checkpoint in checkpoints:
                    if checkpoint['dataset_identity'] != identity:
                        continue
                    if conditions['checkpoint_sha256'] and checkpoint['sha256'] == conditions['checkpoint_sha256']:
                        row['training_runs'].append(train['path'])
                        linked_feedback[row['path']].update(
                            item['dataset_id'] for item in checkpoint.get('feedback_evaluations', ()))
                        break
        if row['path'] == baseline or reference is None:
            continue
        before, after = first['outcomes'] or {}, row['outcomes'] or {}
        reasons = []
        for name, left, right in (
            ('stage', first['stage'], row['stage']), ('engine', reference['engine'], conditions['engine']),
            ('scene', reference['scene_identity'] or reference['scene_revision'], conditions['scene_identity'] or conditions['scene_revision']),
            ('protocol', reference['protocol'], conditions['protocol']),
            ('denominator', before.get('denominator'), after.get('denominator')),
        ):
            if left is None or right is None or left != right:
                reasons.append(name)
        if 'protocol' in reasons:
            left, right = reference['protocol'] or {}, conditions['protocol'] or {}
            reasons.extend(key for key in sorted(left.keys() | right.keys()) if left.get(key) != right.get(key))
        for entry in (reference, conditions):
            for issue in entry.get('protocol_issues', ()):
                if issue not in reasons:
                    reasons.append(issue)
        if first['stage'] == row['stage']:
            if row['stage'] == 'real_evaluation' and not all(
                    score.get('manual', {}).get('scored') for score in (before, after)):
                reasons.append('no_scored_episodes')
            if row['stage'] == 'simulation_evaluation' and not all(
                    score.get('attempts') for score in (before, after)):
                reasons.append('no_attempts')
        old, new = first['performance'], row['performance']
        same_engine = bool(reference['engine']) and conditions['engine'] == reference['engine']
        same_runtime = same_engine and row['stage'] == first['stage']
        comparisons.append(dict(
            run=row['path'], outcome_comparable=not reasons, incomparable_conditions=reasons,
            success_rate_delta_pp=None if reasons else diff(before.get('success_rate'), after.get('success_rate'), 100.),
            model_forward_p50_delta_ms=diff(old['model_forward_ms']['p50'], new['model_forward_ms']['p50']) if same_runtime else None,
            model_forward_p95_delta_ms=diff(old['model_forward_ms']['p95'], new['model_forward_ms']['p95']) if same_runtime else None,
            control_cycle_p95_delta_ms=diff(old['control_cycle_ms']['p95'], new['control_cycle_ms']['p95'])
            if same_runtime and old['cycle_scope'] and old['cycle_scope'] == new['cycle_scope'] else None,
            peak_vram_delta_mb=diff(old['peak_vram_mb'], new['peak_vram_mb'])
            if same_runtime and old['vram_scope'] and old['vram_scope'] == new['vram_scope'] else None))
    # A model can have seen the *other* evaluation in this pair. Do not let
    # an unrelated third model invalidate the comparison.
    feedback, evaluations = {}, {}
    for row in rows:
        path = row['path']
        conditions = row['conditions'] or {}
        evaluation = (conditions.get('evaluation_identity') or {}).get('dataset_id')
        evaluations[path] = {evaluation} if evaluation else set()
        evaluations[path].update(origin['dataset_id'] for origin in conditions.get('evaluation_ancestors', ()))
        feedback[path] = linked_feedback[path] | {
            identity['dataset_id'] for identity in (conditions.get('mix') or {}).get('feedback_evaluations', [])}
        row['evaluation_use'] = ('feedback_retest' if evaluations[path] & feedback[path] else 'undetermined')
    for comparison in comparisons:
        path = comparison['run']
        if evaluations[baseline] & evaluations[path]:
            comparison['incomparable_conditions'].append('same_evaluation')
            comparison['outcome_comparable'] = False
        if (evaluations[baseline] | evaluations[path]) & (feedback[baseline] | feedback[path]):
            comparison['incomparable_conditions'].append('feedback_retest')
            comparison['outcome_comparable'] = False
        if not comparison['outcome_comparable']:
            for key in comparison:
                if '_delta_' in key:
                    comparison[key] = None
    return dict(schema_version=1, baseline=baseline, runs=rows, comparisons=comparisons)


def render_comparison_markdown(report):
    def display(value, *, rate=False):
        if value is None:
            return '미측정'
        if rate:
            return f'{value:.1%}'
        return f'{value:.3f}' if isinstance(value, float) else str(value)

    def cell(value):
        return str(value).replace('|', r'\|').replace('\n', ' ')

    lines = ['# Experiment comparison', '', f"기준 실행 `{report['baseline']}`", '',
             '| 실행 | 엔진 | 카메라 | 성공 / 분모 | 성공률 | 실패 사유 | 추론 p50 / p95 (ms) | VRAM (MB) |',
             '|---|---|---|---|---:|---|---:|---:|']
    for run in report['runs']:
        if run['conditions'] is None:
            fields = (run['path'], '—', '—', '—', '—', run['error'], '—', '—')
            lines.append('| ' + ' | '.join(map(cell, fields)) + ' |')
            continue
        outcome, performance, condition = run['outcomes'] or {}, run['performance'], run['conditions']
        manual = outcome.get('manual')
        score = manual if manual is not None else outcome
        denominator = score.get('scored') if manual is not None else score.get('attempts')
        reasons = score.get('failure_reasons')
        attempts = '미측정' if denominator is None else f"{score['successes']} / {denominator}"
        latency = performance['model_forward_ms']
        fields = (run['path'], condition['engine'] or '미기록', ', '.join(condition['cameras'] or []) or '미기록',
                  attempts, display(score.get('success_rate'), rate=True),
                  ', '.join(f'{name} {count}' for name, count in sorted(reasons.items())) if reasons is not None else '미기록',
                  f"{display(latency['p50'])} / {display(latency['p95'])}", display(performance['peak_vram_mb']))
        lines.append('| ' + ' | '.join(map(cell, fields)) + ' |')
    for run in report['runs']:
        pick = (run.get('outcomes') or {}).get('pick_release')
        if pick:
            lines.append(f"\n집기 후 놓기 · {cell(run['path'])} · {pick['successes']}/{pick['measured']}회 확인 · 미확인 {pick['unknown']}회")
    lines.extend(['', '## 기준 대비 차이', '',
                  '| 실행 | 성공률 (%p) | 추론 p50 (ms) | 추론 p95 (ms) | VRAM (MB) | 비교 조건 차이 |',
                  '|---|---:|---:|---:|---:|---|'])
    for delta in report['comparisons']:
        fields = (delta['run'], display(delta['success_rate_delta_pp']), display(delta['model_forward_p50_delta_ms']),
                  display(delta['model_forward_p95_delta_ms']), display(delta['peak_vram_delta_mb']),
                  ', '.join(delta['incomparable_conditions']) or '—')
        lines.append('| ' + ' | '.join(map(cell, fields)) + ' |')
    lines.extend(['', '## 실행 조건과 저장 근거', ''])
    for run in report['runs']:
        condition, performance = run['conditions'], run['performance']
        lines.append(f"### {run['path']}")
        lines.append('')
        if condition is None:
            lines.append(f"- {run['error']}")
            continue
        for warning in run.get('warnings', []):
            lines.append(f'- 경고 · {cell(warning)}')
        identity = condition['dataset_identity']
        lines.append(f"- 데이터 {identity['dataset_id'] or '미기록'} · SHA {identity['metadata_sha256'] or '미기록'}")
        mix = condition.get('mix') or {}
        lines.append(f"- 정책 {condition['policy_type'] or '미기록'} · 체크포인트 {condition['checkpoint'] or condition['checkpoint_step'] or '미기록'}")
        lines.append(f"- Scene {condition['scene_revision'] or '미기록'} · seed {display(condition['seed'])} · 믹서 계획 {mix.get('plan_sha256') or '미기록'}")
        lines.append(f"- Recipe SHA {condition['recipe_sha256'] or '미기록'} · 설정 SHA {condition['config_hash'] or '미기록'}")
        cycle = performance['control_cycle_ms']
        lines.append(f"- 제어 주기 p50 / p95 {display(cycle['p50'])} / {display(cycle['p95'])} ms")
        if performance['vram_scope']:
            lines.append(f"- VRAM 범위 {performance['vram_scope']}")
        if run['outcomes']:
            outcome = run['outcomes']
            lines.append(f"- 시도 {display(outcome.get('attempts'))} · 실패 {display(outcome.get('failures'))} · 취소 {display(outcome.get('cancelled'))}")
            if outcome.get('manual') is not None:
                lines.append(f"- 미채점 실물 구동 {outcome['manual']['unscored']}")
        if run['evaluation_use'] == 'feedback_retest':
            lines.append('- 데이터 환류에 사용한 평가 세트를 다시 평가한 결과')
        if condition.get('feedback_history_status') == 'unknown':
            lines.append('- 과거 평가 데이터의 학습 사용 이력은 일부 또는 전부 미확인입니다.')
        if run['offline_validation']:
            result = run['offline_validation']
            units = result.get('units') or ('rad' if 'mae_rad' in result else 'unspecified_dataset_units')
            suffix = '_rad' if units == 'rad' else ''
            unit_label = '단위 미확인' if units == 'unspecified_dataset_units' else units
            lines.append(f"- Offline Validation MAE {display(result.get('mae'+suffix))} · "
                         f"RMSE {display(result.get('rmse'+suffix))} ({unit_label})")
        lines.append(f"- 저장 근거 {', '.join(run['evidence']) or '미기록'}")
        lines.append('')
    return '\n'.join(lines)
