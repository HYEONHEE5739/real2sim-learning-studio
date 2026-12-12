"""Independent saved Policy inference on validation data; never called by Trainer."""
from pathlib import Path
import time,resource
import numpy as np
from ..data.native import load_catalog,DatasetIdentity,atomic_json,DataError,read_json
from ..data.lerobot import control_contract,episode_overlap
from .policy import inference_device,load_policy,infer,predict


def evaluate(plan,*,events,commands):
    from ..recipe import verify_prepared_inputs,_plain
    from ..run import StageResult
    verify_prepared_inputs(plan);dataset=load_catalog(plan.resolved_inputs['dataset']['path']);contract=control_contract(dataset)
    policy,pre,post,record=load_policy(plan.resolved_inputs['policy']['path'], device=inference_device(plan))
    declared=_plain(plan.input_documents.get('policy_contract'))
    if record.get('external_official'):
        if declared is not None and declared!=contract:raise DataError('POLICY_INCOMPATIBLE','policy_contract','Declared Policy meaning differs from Dataset contract')
        contract=declared  # No declaration: compare numbers, without asserting robot units.
        source='explicit_policy_contract' if declared is not None else 'features_only'
    else:
        if contract!=record['control_contract'] or declared is not None and declared!=contract:raise DataError('POLICY_INCOMPATIBLE','dataset','Scene/model/control/feature semantics differ')
        source='checkpoint'
    overlap=None
    if record.get('dataset_path'):
        training=load_catalog(record['dataset_path'],expected=DatasetIdentity(**record['dataset_identity']))
        if dataset.identity==training.identity:raise DataError('DATA_LEAKAGE','validation','Training Dataset is not independent validation')
        overlap=episode_overlap(training,dataset)
        if overlap:raise DataError('DATA_LEAKAGE','validation','Train/validation Episodes, Native aliases or source ancestry overlap')
        if overlap is None and contract is not None:raise DataError('DATA_LEAKAGE','validation','Original Episode/Resume/source lineage is unproven')
    from lerobot.datasets.utils import dataset_to_policy_features
    metadata=read_json(dataset.root/'meta/info.json');available=dataset_to_policy_features(metadata['features'])
    inputs=policy.config.input_features or {};outputs=policy.config.output_features or {}
    if not inputs or set(outputs)!={'action'} or any(k not in available or v.type!=available[k].type or tuple(v.shape)!=tuple(available[k].shape) for k,v in {**inputs,**outputs}.items()):raise DataError('POLICY_INCOMPATIBLE','features','Official Policy/Dataset feature types or shapes differ')
    if contract is not None and (any(metadata['features'].get(k,{}).get('names')!=contract['joint_order'] for k in ('observation.state','action')) or any(getattr(policy.config,k,False) for k in ('adapt_to_pi_aloha','use_delta_joint_actions_aloha'))):raise DataError('POLICY_INCOMPATIBLE','features','Joint order or absolute model-radian action meaning differs')
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    from torch.utils.data import DataLoader
    # select_action owns observation history and action queues. Training delta
    # timestamps would supply a second history axis to Diffusion/VQBeT here.
    d=LeRobotDataset(repo_id='workbench/native',root=dataset.root,video_backend='pyav')
    # Single-step queued inference: clear chunk on each Episode boundary.
    opts=plan.effective_settings['execution'];batch_size=opts.get('batch_size',1)
    if batch_size!=1:raise ValueError('Sequential Policy action queue validation requires batch_size=1')
    loader=DataLoader(d,batch_size=1,shuffle=False,num_workers=0);errors=[];latencies=[];last=None;cancelled=False
    from .benchmark import InferenceBenchmark
    benchmark = InferenceBenchmark()
    for index,batch in enumerate(loader):
        if index>=opts.get('max_batches',len(d)):break
        for command in commands():
            if command['kind']=='cancel':cancelled=True;events({'kind':'command_ack','payload':{'command_id':command['command_id'],'status':'completed'}})
        if cancelled:break
        episode=int(batch['episode_index'][0])
        if episode!=last:policy.reset();last=episode
        started=time.perf_counter()
        timing = benchmark.frame()
        action = (infer(policy,pre,post,batch,contract=contract,timing=timing) if contract is not None
                  else predict(policy,pre,post,batch,timing=timing))
        timing.finish()
        latencies.append(time.perf_counter()-started);target=batch['action'].numpy()
        if not np.isfinite(target).all():raise DataError('DATA_INVALID','action','Nonfinite Dataset target')
        if action.shape!=target.shape:raise DataError('POLICY_INCOMPATIBLE','action','Policy and Dataset target shape differ')
        errors.append(action-target)
        events({'kind':'status','payload':{'progress':{'batches':index+1}}})
    if not errors and not cancelled:raise DataError('VALIDATION_EMPTY','validation','No real inference batches')
    metrics={'batches':len(errors),'mae_rad':np.abs(errors).mean(axis=(0,1)).tolist() if errors else None,'rmse_rad':np.sqrt(np.square(errors).mean(axis=(0,1))).tolist() if errors else None,'latency_mean_s':float(np.mean(latencies)) if latencies else None,'peak_rss_mib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,'control_contract':contract,'physical_success':'unmeasured','checkpoint_step':record['step'],'train_val_episode_overlap':overlap,'lineage_status':'verified' if overlap==0 else 'unverified_external_provenance','units':'rad' if contract else 'unspecified_dataset_units'}
    if contract is None:
        metrics['mae']=metrics.pop('mae_rad');metrics['rmse']=metrics.pop('rmse_rad')
    metrics.update(contract_source=source,robot_control_approved=False)
    plan.output_path.mkdir();atomic_json(plan.output_path/'validation.json',metrics)
    atomic_json(plan.output_path/'inference_benchmark.json', benchmark.summary())
    return StageResult('cancelled' if cancelled else 'completed',(str(plan.output_path/'validation.json'),),0,metrics)


def inspection_output(path, *inputs):
    """Resolve a new report destination before reading inputs or writing results."""
    original = Path(path).absolute()
    destination = original.resolve()
    protected = Path(__file__).resolve().parents[4] / 'workbench_runs'
    for candidate in (original, destination):
        if ('workbench_runs' in candidate.parts or candidate.is_relative_to(protected)
                or any(candidate.is_relative_to(Path(source).resolve()) for source in inputs if source)):
            raise ValueError('Inspection output must be outside input and workbench_runs directories')
    if original.exists() or original.is_symlink():
        raise FileExistsError(original)
    return destination


def inspect_dataloader(root, *, checkpoint=None, chunk_size=None, batch_size=4, samples=12,
                       seed=0, contact_sheet=None) -> dict:
    """Inspect real official batches in a process with offline, temporary HF caches."""
    if any(type(value) is not int or value < 1 for value in (batch_size, samples)):
        raise ValueError('batch_size and samples must be positive integers')
    if chunk_size is not None and (checkpoint is not None or type(chunk_size) is not int or chunk_size < 1):
        raise ValueError('Provide a checkpoint or positive chunk size')
    if type(seed) is not int or seed < 0:
        raise ValueError('seed must be a nonnegative integer')
    root = Path(root).resolve()
    if not (root / 'meta/info.json').is_file():
        raise ValueError(f'dataset · 공식 메타데이터 누락 · {root / "meta/info.json"}')
    if checkpoint and not Path(checkpoint).exists():
        raise ValueError(f'checkpoint · 체크포인트 누락 · {Path(checkpoint).resolve()}')
    request = dict(root=str(root), checkpoint=str(Path(checkpoint).resolve()) if checkpoint else None,
                   chunk_size=chunk_size, batch_size=batch_size, samples=samples, seed=seed,
                   contact_sheet=str(inspection_output(contact_sheet, root, checkpoint)) if contact_sheet else None)
    return _offline_inspection('dataloader', request)


def _offline_inspection(operation, request):
    import json
    import os
    import subprocess
    import sys
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix='workbench-dataloader-') as cache:
        env = dict(os.environ, HF_HOME=cache, HF_HUB_CACHE=cache, HF_DATASETS_CACHE=cache,
                   HF_LEROBOT_HOME=cache, HF_ASSETS_CACHE=cache, XDG_CACHE_HOME=cache,
                   HF_HUB_OFFLINE='1', HF_DATASETS_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
        result = subprocess.run([sys.executable, '-B', '-c',
                                 'from robot_learning_workbench.learning.validate import _inspection_worker; _inspection_worker()'],
                                input=json.dumps(dict(operation=operation, arguments=request)),
                                capture_output=True, text=True, env=env)
    if result.returncode:
        raise DataError('INSPECTION_FAILED', operation, result.stderr.strip().splitlines()[-1]
                        if result.stderr.strip() else 'Offline inspection worker failed')
    return json.loads(result.stdout)


def _inspection_worker():
    import contextlib
    import json
    import sys

    request = json.load(sys.stdin)
    with contextlib.redirect_stdout(sys.stderr):
        if request['operation'] == 'dataloader':
            report = _inspect_local_batches(**request['arguments'])
        elif request['operation'] == 'triage':
            from ..data.validation import triage_dataset
            report = triage_dataset(**request['arguments'])
        else:
            raise ValueError('Unknown offline inspection')
    print(json.dumps(_finite_report(report), allow_nan=False))


def _finite_report(value):
    if isinstance(value, dict):
        return {key: _finite_report(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_finite_report(item) for item in value]
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _inspection_samples(episodes, count, seed):
    rng = np.random.default_rng(seed)
    order = [0, *[int(i) for i in rng.permutation(len(episodes)) if i]]
    points = []
    for position in (2, 0, 1):
        for episode in order[:max(1, (count + 2) // 3)]:
            row = episodes[episode]
            start, stop = row['dataset_from_index'], row['dataset_to_index']
            index = (start, (start + stop - 1) // 2, stop - 1)[position]
            if start < stop and index not in points:
                points.append(index)
    if len(points) < count:
        chosen = set(points)
        remaining = [index for row in episodes for index in range(row['dataset_from_index'], row['dataset_to_index'])
                     if index not in chosen]
        points.extend(rng.choice(remaining, size=min(count - len(points), len(remaining)),
                                replace=False).tolist())
    return points[:count]


def _tensor_summary(array):
    valid = np.isfinite(array)
    return dict(shape=list(array.shape), dtype=str(array.dtype),
                min=float(array[valid].min()) if valid.any() else None,
                max=float(array[valid].max()) if valid.any() else None,
                nan=int(np.isnan(array).sum()), inf=int(np.isinf(array).sum()))


def _compare_statistics(stored, observed, episodes, findings, *, source):
    for key in observed:
        if key not in stored:
            findings.append(dict(code='STATS_MISSING', severity='WARN', field=key, source=source))
            continue
        stats = stored[key]
        try:
            mean, std = (np.asarray(stats[name], dtype=float).reshape(-1) for name in ('mean', 'std'))
            bounds = [np.asarray(stats.get(name, default), dtype=float).reshape(-1)
                      for name, default in (('min', -np.inf), ('max', np.inf))]
            if (mean.shape != std.shape or len(mean) != len(observed[key]['std'])
                    or not np.isfinite(mean).all() or not np.isfinite(std).all()
                    or (std < 0).any() or (mean < bounds[0]).any() or (mean > bounds[1]).any()
                    or any(name in stats and not np.isfinite(bound).all()
                           for name, bound in zip(('min', 'max'), bounds))):
                raise ValueError('Invalid statistics')
        except (KeyError, TypeError, ValueError):
            findings.append(dict(code='STATS_INVALID', severity='ERROR', field=key, source=source))
            continue
        near_zero = std <= 1e-6
        if near_zero.any():
            findings.append(dict(code='STATS_COLLAPSED', severity='WARN', field=key, source=source,
                                 axes=np.flatnonzero(near_zero).tolist()))
        if episodes >= 3:
            measured = np.asarray(observed[key]['std'])
            ratios = measured / np.maximum(std, 1e-6)
            ratios[(measured <= 1e-6) & near_zero] = 1.
            if ((ratios < .25) | (ratios > 4)).any():
                findings.append(dict(code='STATS_SCALE_MISMATCH', severity='WARN', field=key, source=source,
                                     observed=measured.tolist(), expected=std.tolist(), ratio=ratios.tolist()))


def _inspection_checkpoint(checkpoint):
    from lerobot.configs.policies import PreTrainedConfig
    from lerobot.policies import factory  # noqa: F401  Registers official config and processor types.
    from lerobot.processor import PolicyProcessorPipeline
    from lerobot.processor.converters import batch_to_transition, transition_to_batch
    from .policy import register_policy_type
    from ..recipe import policy_model_path

    folder = policy_model_path(checkpoint)
    register_policy_type(read_json(folder / 'config.json').get('type'))
    cfg = PreTrainedConfig.from_pretrained(folder, local_files_only=True)
    filename = 'policy_preprocessor.json'
    if not (folder / filename).is_file():
        raise ValueError(f'Local checkpoint is missing {filename}')
    steps = read_json(folder / filename).get('steps', [])
    overrides = ({'device_processor': {'device': 'cpu'}}
                 if any(step.get('registry_name') == 'device_processor' for step in steps) else {})
    processor = PolicyProcessorPipeline.from_pretrained(
        folder, config_filename=filename, overrides=overrides,
        to_transition=batch_to_transition, to_output=transition_to_batch)
    return cfg, processor


def _check_sample_alignment(ds, row, batch, position, offsets, checks, mismatches, storage):
    from lerobot.datasets.video_utils import decode_video_frames

    index, episode = int(row['index']), int(row['episode_index'])
    ep = ds.meta.episodes[episode]
    start, stop = ep['dataset_from_index'], ep['dataset_to_index']
    raw = ds.hf_dataset.with_format(None)
    check = dict(index=index, episode_index=episode, frame_index=int(row['frame_index']))
    for key in ('observation.state', 'action', *ds.meta.camera_keys):
        delta = offsets.get(key, [0])
        indices = np.asarray(delta) + index
        clamped = np.clip(indices, start, stop - 1).tolist()
        expected_pad = ((indices < start) | (indices >= stop)).tolist()
        if key in offsets:
            observed_pad = batch[key + '_is_pad'][position].tolist() if key + '_is_pad' in batch else None
            if observed_pad != expected_pad:
                mismatches.append(dict(index=index, field=key + '_is_pad', expected=expected_pad,
                                       observed=observed_pad))
            if key == 'action':
                check.update(action_indices=clamped, action_is_pad=observed_pad)
        if key in ds.meta.video_keys:
            offset = ep[f'videos/{key}/from_timestamp']
            pts = [t + offset for t in raw[clamped]['timestamp']]
            expected = decode_video_frames(ds.root / ds.meta.get_video_file_path(episode, key),
                                           pts, .25 / ds.fps, backend='pyav').numpy()
            storage[key].append((expected.transpose(0, 2, 3, 1) * 255).round().astype(np.uint8))
        elif key in ds.meta.camera_keys:
            expected = np.stack([ds.hf_dataset[i][key].numpy() for i in clamped])
            storage[key].append((expected.transpose(0, 2, 3, 1) * 255).round().astype(np.uint8))
        else:
            expected = np.asarray(raw[clamped][key], dtype=ds.meta.features[key]['dtype'])
            storage[key].append(expected)
        if key not in offsets or (key in ds.meta.video_keys and len(delta) == 1):
            expected = expected[0]
        actual = batch[key][position].numpy()
        if actual.shape != expected.shape or not np.allclose(actual, expected, rtol=1e-6, atol=1e-7):
            mismatches.append(dict(index=index, field=key, expected_indices=clamped))
    for key in ('timestamp', 'episode_index', 'frame_index', 'index'):
        if not np.isclose(batch[key][position].item(), row[key], rtol=0, atol=1e-7):
            mismatches.append(dict(index=index, field=key, expected=row[key]))
    if int(row['frame_index']) != index - start or not np.isclose(
            row['timestamp'], (index - start) / ds.fps, atol=.25 / ds.fps, rtol=0):
        mismatches.append(dict(index=index, field='episode_clock', expected=(index - start) / ds.fps))
    checks.append(check)


def _save_contact_sheet(path, tiles):
    import io
    from PIL import Image, ImageDraw
    from ..data.io_primitives import write_atomic_bytes

    if not tiles:
        return None
    columns = min(3, len(tiles))
    sheet = Image.new('RGB', (columns * 264, ((len(tiles) + columns - 1) // columns) * 216), '#17202a')
    draw = ImageDraw.Draw(sheet)
    for index, (caption, rgb) in enumerate(tiles):
        image = Image.fromarray(rgb)
        image.thumbnail((256, 192))
        x, y = index % columns * 264 + 4, index // columns * 216
        draw.text((x, y + 2), caption, fill='white')
        sheet.paste(image, (x, y + 20))
    stream = io.BytesIO()
    sheet.save(stream, format='PNG')
    write_atomic_bytes(Path(path), stream.getvalue(), exclusive=True)
    return str(path)


def _inspect_local_batches(root, checkpoint, chunk_size, batch_size, samples, seed, contact_sheet):
    from lerobot.datasets.factory import resolve_delta_timestamps
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    from ..data.lerobot import lerobot_catalog, local_lerobot_metadata

    root = Path(root)
    catalog = lerobot_catalog(root)
    meta = local_lerobot_metadata(root)
    cfg, processor = _inspection_checkpoint(checkpoint) if checkpoint else (None, None)
    offsets_s = (resolve_delta_timestamps(cfg, meta) if cfg is not None
                 else {'action': [i / meta.fps for i in range(chunk_size or 1)]})
    # The official constructor can mkdir or try a local cache reload when an
    # input vanishes. Give it a disposable view whose leaf files reference the
    # validated originals. A late deletion can only fail this inspection.
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix='workbench-lerobot-view-') as directory:
        local = Path(directory)
        paths = {path for path in (root / 'meta').rglob('*') if path.is_file()}
        paths.update(ep.file for ep in catalog.episodes)
        paths.update(Path(info['path']) for ep in catalog.episodes for info in ep.media.values())
        for path in sorted(paths):
            relative = path.relative_to(root)
            if not path.is_file():
                raise ValueError(f'dataset · 부분 삭제 · {relative}')
            target = local / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(path)
        ds = LeRobotDataset('workbench/local', root=local, delta_timestamps=offsets_s,
                             video_backend='pyav', download_videos=False)
        return _inspect_batches(root, ds, meta, cfg, processor, checkpoint, batch_size, samples, seed, contact_sheet)


def _inspect_batches(root, ds, meta, cfg, processor, checkpoint, batch_size, samples, seed, contact_sheet):
    import torch
    from torch.utils.data import DataLoader
    from lerobot.datasets.utils import dataset_to_policy_features

    indices = _inspection_samples(ds.meta.episodes, samples, seed)
    if not indices:
        raise ValueError('Dataset has no frames to inspect')
    torch.manual_seed(seed)
    cameras = set(meta.camera_keys)
    model_cameras = cameras if cfg is None else set(cfg.image_features)
    camera_bindings = {key: key for key in cameras}
    for step in getattr(processor, 'steps', ()):
        rename = getattr(step, 'rename_map', {})
        camera_bindings = {raw_key: rename.get(model_key, model_key) for raw_key, model_key in camera_bindings.items()}
    camera_bindings = {key: value for key, value in camera_bindings.items() if value in model_cameras}
    policy_features = dataset_to_policy_features(meta.features)
    fields = ('observation.state', 'action', *sorted(cameras))
    loader, processed = {}, {}
    raw_arrays = {key: [] for key in fields}
    storage = {key: [] for key in fields}
    checks, mismatches, findings, tiles = [], [], [], []
    offsets = ds.delta_indices or {}
    if model_cameras - set(camera_bindings.values()):
        findings.append(dict(code='MODEL_CAMERA_MISSING', severity='ERROR', field='cameras',
                             expected=sorted(model_cameras), observed=sorted(camera_bindings.values())))
    raw = ds.hf_dataset.with_format(None)
    for batch in DataLoader(ds, sampler=indices, batch_size=batch_size, num_workers=0):
        for key in fields:
            array = batch[key].numpy()
            dtype_ok = array.dtype.kind == 'f' or (key in cameras and array.dtype == np.uint8)
            tail = tuple(policy_features[key].shape)
            history = ((len(offsets[key]),) if key in offsets
                       and (key not in cameras or len(offsets[key]) > 1) else ())
            expected_shape = (len(batch['index']), *history, *tail)
            if not dtype_ok or array.shape != expected_shape:
                findings.append(dict(code='TENSOR_CONTRACT', severity='ERROR', field=key,
                                     expected=list(expected_shape), observed=list(array.shape), dtype=str(array.dtype)))
            if key in cameras and dtype_ok and array.dtype.kind == 'f' and ((array < 0) | (array > 1)).any():
                findings.append(dict(code='RGB_RANGE', severity='ERROR', field=key))
            raw_arrays[key].append(array)
        for i, index in enumerate(batch['index'].tolist()):
            _check_sample_alignment(ds, raw[index], batch, i, offsets, checks, mismatches, storage)
        model_batch = (processor({key: value.clone() if torch.is_tensor(value) else value
                                  for key, value in batch.items()}) if processor else {})
        for key, value in model_batch.items():
            if torch.is_tensor(value):
                processed.setdefault(key, []).append(_tensor_summary(value.detach().float().cpu().numpy()
                    if value.dtype == torch.bfloat16 else value.detach().cpu().numpy()) | {'dtype': str(value.dtype)})
        if contact_sheet:
            for i, index in enumerate(batch['index'].tolist()):
                row = raw[index]
                for key, model_key in sorted(camera_bindings.items()):
                    tensor = model_batch.get(model_key)
                    value = tensor[i].detach().cpu().float().numpy() if torch.is_tensor(tensor) else None
                    is_rgb = (value is not None and value.ndim in (3, 4) and value.shape[-3] == 3
                              and np.isfinite(value).all() and value.min() >= 0 and value.max() <= 1)
                    if is_rgb:
                        caption = 'processor RGB'
                    else:
                        value = batch[key][i].numpy()
                        caption = 'processor input' if processor else 'DataLoader RGB'
                    if value.ndim == 4:
                        value = value[-1]
                    if value.shape[0] == 3 and np.isfinite(value).all():
                        pixels = value if value.dtype == np.uint8 else (np.clip(value, 0, 1) * 255).round()
                        tiles.append((f'E{row["episode_index"]} F{row["frame_index"]} {key.rsplit(".", 1)[-1]} {caption}',
                                      pixels.astype(np.uint8).transpose(1, 2, 0)))
    observed = {}
    for key, arrays in raw_arrays.items():
        array = np.concatenate(arrays)
        loader[key] = _tensor_summary(array)
        if key in cameras:
            if array.ndim not in (4, 5) or array.shape[-3] != 3:
                continue
            values = np.moveaxis(array, -3, -1).reshape(-1, 3)
            if array.dtype == np.uint8:
                values = values.astype(np.float32) / 255
        elif key == 'action':
            values = array[:, offsets.get(key, [0]).index(0), :] if 0 in offsets.get(key, []) else np.asarray(
                raw[indices][key])
        else:
            values = np.asarray(raw[indices][key])
        if values.ndim == 2 and np.isfinite(values).all():
            observed[key] = dict(mean=values.mean(0).tolist(), std=values.std(0).tolist())
    stored = read_json(root / 'meta/stats.json') if (root / 'meta/stats.json').is_file() else {}
    processor_stats = {key: {name: np.asarray(value).tolist() for name, value in stats.items()}
                       for step in getattr(processor, 'steps', ()) if isinstance(getattr(step, 'stats', None), dict)
                       for key, stats in step.stats.items()}
    episodes = len({row['episode_index'] for row in checks})
    _compare_statistics(stored, observed, episodes, findings, source='dataset')
    if processor_stats:
        processor_observed = {camera_bindings.get(key, key): value for key, value in observed.items()
                              if key not in cameras or key in camera_bindings}
        _compare_statistics(processor_stats, processor_observed, episodes, findings, source='processor')
    storage_summary = {key: {**meta.features[key], 'sample': _tensor_summary(np.concatenate(storage[key]))}
                       for key in fields}
    for key, rows in {**{key: [value] for key, value in loader.items()},
                      **{f'storage:{key}': [value['sample']] for key, value in storage_summary.items()},
                      **{f'processed:{key}': value for key, value in processed.items()}}.items():
        if any(row['nan'] or row['inf'] for row in rows):
            findings.append(dict(code='NONFINITE', severity='ERROR', field=key))
    if mismatches:
        findings.append(dict(code='ALIGNMENT', severity='ERROR', field='timestamps_or_padding'))
    sheet = _save_contact_sheet(contact_sheet, tiles) if contact_sheet else None
    if contact_sheet and sheet is None:
        findings.append(dict(code='CONTACT_SHEET_NO_RGB', severity='WARN', field='cameras'))
    status = 'ERROR' if any(row['severity'] == 'ERROR' for row in findings) else 'WARN' if findings else 'PASS'
    return dict(schema_version=1, kind='dataloader_inspection', dataset=str(root), scope='sampled',
                settings=dict(batch_size=batch_size, samples=samples, seed=seed, checkpoint=checkpoint,
                              video_backend='pyav', camera_bindings=camera_bindings),
                summary=dict(episodes=episodes, samples=len(indices)), status=status,
                sample_indices=indices, features=dict(storage=storage_summary,
                                                       loader=loader, processed=processed),
                normalization=dict(stored={key: stored.get(key) for key in fields}, observed=observed,
                                   processor=processor_stats), alignment=dict(offsets=offsets,
                                   pad_checks=checks, mismatches=mismatches), contact_sheet=sheet, findings=findings)
