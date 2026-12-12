"""Read-only grid of recorded Native episode-start object positions."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path

import numpy as np
from scene_contract.package import load_scene
from scene_contract.transforms import resolve_transform

from .native import load_catalog
from .quality import initial_positions


def start_position_coverage(catalog, package, object_id, frame, bounds_m, *, bins=3):
    """Count original episode starts in explicit grid bounds in the chosen Scene frame."""
    if catalog.execution.get('scene_identity') != asdict(package.identity):
        raise ValueError('Coverage requires the exact Scene Revision used by the dataset')
    recording = catalog.execution.get('recording', {})
    if recording.get('pose_frame') != 'robot_base' or recording.get('units') != 'm_rad_s':
        raise ValueError('Coverage requires Native robot-base poses in metres')
    if object_id not in package.scene['objects']:
        raise ValueError(f'Scene has no object {object_id!r}')
    bounds = np.asarray(bounds_m, dtype=float)
    if (bounds.shape != (2, 2) or not np.isfinite(bounds).all() or np.any(bounds[0] >= bounds[1])
            or type(bins) is not int or bins <= 0):
        raise ValueError('Coverage requires finite XY lower/upper bounds and a positive grid size')
    frame_from_base = resolve_transform(package.scene['frames'], source='robot_base', target=frame)
    samples, missing = [], []
    for episode in catalog.episodes:
        position = (initial_positions(catalog, episode, object_ids=(object_id,)).get(object_id)
                    if episode.format == 'isaac_hdf5' else None)
        if position is None:
            missing.append(episode.episode_id)
            continue
        samples.append((frame_from_base[:2, :3] @ position + frame_from_base[:2, 3]).tolist())
    xy = np.asarray(samples).reshape(-1, 2)
    x_edges, y_edges = np.linspace(*bounds, num=bins + 1).T
    grid = np.histogram2d(xy[:, 1], xy[:, 0], bins=(y_edges, x_edges))[0].astype(int)
    return {
        'scene_revision': package.identity.revision, 'object_id': object_id, 'frame': frame,
        'samples': len(samples), 'missing_episodes': missing, 'outside_bounds': len(samples) - int(grid.sum()),
        'bounds_m': bounds.tolist(), 'grid_y_low_to_high': grid.tolist(),
        'occupied_cells': int(np.count_nonzero(grid)), 'total_cells': grid.size,
    }


def read_eval_starts(source, scene, *, object_id, frame):
    """Return measured episode starts in one frame of the exact recorded Scene."""
    from .curation import EVALUATION_STAGES, inspect_dataset
    from .native import Catalog, episode_group
    from .real_evaluation import manual_score_eligible

    catalog = source if isinstance(source, Catalog) else load_catalog(source)
    package = load_scene(scene) if isinstance(scene, (str, Path)) else scene
    stage = catalog.execution.get('stage')
    if stage not in EVALUATION_STAGES or catalog.execution.get('scene_identity') != asdict(package.identity):
        raise ValueError('Evaluation starts require the exact recorded Scene identity')
    if object_id not in package.scene['objects']:
        raise ValueError(f'Scene has no object {object_id!r}')
    frame_from_world = resolve_transform(package.scene['frames'], source='world', target=frame)
    inspection = inspect_dataset(catalog)
    episodes = {ep.selection_id or ep.episode_id: ep for ep in catalog.episodes}
    attempts = {row['episode_id']: row for row in inspection['source_attempts'] if row.get('episode_id') is not None}
    rows = []
    for row in inspection['episodes']:
        ep = episodes[row['selection_id']]
        label = row.get('manual_label') or {}
        xy = None
        if stage == 'real_evaluation':
            attempt = attempts.get(ep.episode_id, {})
            outcome = label.get('outcome') if manual_score_eligible(catalog.execution, attempt) else None
            position = label.get('initial_position')
            if position and position['object_id'] == object_id:
                # XY alone can be transferred between parallel planes, where omitted Z cannot shift XY.
                transform = resolve_transform(package.scene['frames'], source=position['frame'], target=frame)
                if np.allclose(transform[:2, 2], 0., atol=1e-8, rtol=0):
                    xy = (transform[:2, :2] @ position['xy_m'] + transform[:2, 3]).tolist()
        else:
            outcome = ('success' if row['recorded_success'] is True else
                       (row['failure_reason'] or row['category'] or 'other')
                       if row['recorded_success'] is False and row['category'] != 'cancelled' else None)
            with episode_group(ep) as group:
                pose = group.get(f'initial_state/rigid_object/{object_id}/root_pose')
                if pose is not None and pose.shape in ((7,), (1, 7)):
                    xyz = np.asarray(pose).reshape(7)[:3]
                    if np.isfinite(xyz).all():
                        # Isaac evaluation writes relative=True, already in Scene world.
                        xy = (frame_from_world[:2, :3] @ xyz + frame_from_world[:2, 3]).tolist()
        rows.append({'episode_id': ep.episode_id, 'xy_m': xy, 'outcome': outcome})
    unrecorded = sum(row.get('episode_id') is None for row in inspection['source_attempts']) if catalog.kind == 'native' else 0
    return dict(rows=rows, unrecorded_attempts=unrecorded, object_id=object_id, frame=frame,
                label_version=inspection.get('manual_label_version', 0),
                stage=stage, scene_identity=asdict(package.identity), dataset_identity=asdict(catalog.identity))


def outcome_grid(rows, *, bounds_m=None, bins=8):
    """Aggregate supplied samples into [Y][X] cells, inclusive on the last edges."""
    from collections import Counter

    if type(bins) is not int or not 1 <= bins <= 128:
        raise ValueError('Expected 1–128 grid cells per axis')
    rows = list(rows)
    if bounds_m is None:
        samples = np.array([row['xy_m'] for row in rows if row['xy_m'] is not None], dtype=float)
        bounds_m = ([samples.min(axis=0) - .005, samples.max(axis=0) + .005]
                    if samples.size else [[-.005, -.005], [.005, .005]])
    bounds = np.asarray(bounds_m, dtype=float)
    if bounds.shape != (2, 2) or not np.isfinite(bounds).all() or np.any(bounds[0] >= bounds[1]):
        raise ValueError('Expected finite XY lower/upper bounds in metres')
    x_edges, y_edges = np.linspace(*bounds, num=bins + 1).T
    cells = [[dict(visits=0, successes=0, failures=0, failure_reasons=Counter(), failed_starts=[])
              for _ in range(bins)] for _ in range(bins)]
    counts = Counter()
    for row in rows:
        if row['outcome'] is None:
            counts['unscored'] += 1
        if row['xy_m'] is None:
            counts['missing_position'] += 1
            continue
        point = np.asarray(row['xy_m'], dtype=float)
        if point.shape != (2,) or not np.isfinite(point).all():
            raise ValueError('Expected a finite sample XY in metres')
        if np.any(point < bounds[0]) or np.any(point > bounds[1]):
            counts['outside_bounds'] += 1
            continue
        x = min(bins - 1, int(np.searchsorted(x_edges, point[0], side='right') - 1))
        y = min(bins - 1, int(np.searchsorted(y_edges, point[1], side='right') - 1))
        cell = cells[y][x]
        cell['visits'] += 1
        if row['outcome'] == 'success':
            cell['successes'] += 1
            counts['successes'] += 1
        elif row['outcome'] is not None:
            cell['failures'] += 1
            counts['failures'] += 1
            cell['failure_reasons'][row['outcome']] += 1
            cell['failed_starts'].append(dict(row))
    for row in cells:
        for cell in row:
            cell['scored'] = cell['successes'] + cell['failures']
            cell['failure_rate'] = cell['failures'] / cell['scored'] if cell['scored'] else None
    return dict(bounds_m=bounds.tolist(), x_edges=x_edges.tolist(), y_edges=y_edges.tolist(),
                cells=cells, **{key: counts[key] for key in ('successes', 'failures', 'unscored', 'outside_bounds', 'missing_position')})


def target_datagen_drafts(template, failures, *, placement, radius_m, output_root):
    """Create one draft per supplied failure region represented by its measured starts."""
    from copy import deepcopy
    from ..recipe import result_input_paths

    if not np.isfinite(radius_m) or radius_m <= 0:
        raise ValueError('radius_m must be positive metres')
    if template.get('stage') != 'datagen':
        raise ValueError('Select a Datagen template with a verified Annotation input')
    object_id = placement['object_id']
    drafts = []
    for index, rows in enumerate(failures, 1):
        if not rows:
            continue
        xy = np.array([row['xy_m'] for row in rows], dtype=float)
        if xy.ndim != 2 or xy.shape[1] != 2 or not np.isfinite(xy).all():
            raise ValueError('Failed starts must have finite XY')
        center = xy[np.argmin(np.linalg.norm(xy - xy.mean(axis=0), axis=1))]
        low, high = center - radius_m, center + radius_m
        recipe = deepcopy(template)
        declaration = recipe['objects'][object_id]['placement']
        if declaration['function'] not in ('placement.fixed_xy', 'placement.random_xy',
                                            'placement.contact_fixed_xy', 'placement.contact_random_xy',
                                            'placement.surface_fixed_xy', 'placement.surface_random_xy'):
            raise ValueError('Target placement requires an XY Datagen template')
        params = declaration.setdefault('params', {})
        params.pop('xy_m', None)
        if params.get('rules') != 'collision_contact':
            # Legacy box XY used positive clearance; exact contact owns Z.
            params.pop('clearance_m', None)
        if 'bounds_m' in params and params.get('frame') == placement['frame']:
            low = np.maximum(low, params['bounds_m'][0])
            high = np.minimum(high, params['bounds_m'][1])
        params.update({key: value for key, value in placement.items() if key != 'object_id'})
        if np.any(low >= high):
            raise ValueError('Failure region does not overlap the template placement bounds')
        params.update(rules='collision_contact', bounds_m=[low.tolist(), high.tolist()])
        declaration['function'] = 'placement.random_xy'
        recipe['inputs'].pop('resume_dataset', None)
        recipe['execution']['resume'] = False
        recipe['output']['directory'] = str(Path(output_root) / f'failure-region-{index:03d}')
        # A fresh run still consumes the pinned Annotation, but not the old output.
        paths = result_input_paths(recipe)
        pins = {key: pin for key, pin in recipe.get('input_identities', {}).items() if key in paths}
        if pins:
            recipe['input_identities'] = pins
        else:
            recipe.pop('input_identities', None)
        drafts.append(recipe)
    return drafts


def save_target_drafts(source, scene, template, *, object_id, frame, bounds_m, bins,
                       cell, radius_m, destination, task_modules, expected_identity, expected_label_version):
    """Validate the exact saved YAML with Prepare before publishing a single selected cell."""
    from tempfile import TemporaryDirectory
    import yaml
    from ..cli import prepare
    from ..recipe import read_recipe
    from .io_primitives import write_atomic_bytes
    from .native import plain
    from .real_evaluation import locked_evaluation

    if not expected_identity:
        raise ValueError('Evaluation identity required. Reload the grid.')
    with locked_evaluation(source, expected_identity=expected_identity, expected_version=expected_label_version) as locked:
        catalog = locked[0]
    starts = read_eval_starts(catalog, scene, object_id=object_id, frame=frame)
    grid = outcome_grid(starts['rows'], bounds_m=bounds_m, bins=bins)
    y, x = cell
    if not (0 <= y < bins and 0 <= x < bins):
        raise ValueError('Select a valid failure cell')
    failures = grid['cells'][y][x]['failed_starts']
    if not failures:
        raise ValueError('The selected cell contains no measured failures')
    template = Path(template).resolve()
    doc = read_recipe(template, expected_stage='datagen')
    # Use resolved input paths so moving the draft cannot change its bindings.
    recipe = yaml.safe_load(doc.raw)
    for key in ('scene', 'dataset', 'engine_config'):
        if key in recipe['inputs']:
            recipe['inputs'][key] = str((doc.base_dir / recipe['inputs'][key]).resolve())
    placement = recipe['objects'][object_id]['placement']['params']
    if placement['frame'] != frame:
        raise ValueError('Select the frame used by the template placement')
    destination = Path(destination).resolve()
    draft, = target_datagen_drafts(recipe, [failures], placement={'object_id': object_id, 'frame': frame},
                                 radius_m=radius_m, output_root=destination.parent / (destination.stem + '-runs'))
    payload = ('# Targeted from evaluation dataset ' + starts['dataset_identity']['dataset_id'] + '\n'
               + yaml.safe_dump(draft, sort_keys=False)).encode()
    with TemporaryDirectory(prefix='target-datagen-') as tmp:
        candidate = Path(tmp) / destination.name
        candidate.write_bytes(payload)
        prepared = prepare(candidate, stage='datagen', task_modules=task_modules)
        if plain(prepared.scene_identity) != starts['scene_identity']:
            raise ValueError('Datagen and evaluation must use the same Scene Revision')
        if load_catalog(prepared.resolved_inputs['dataset']['path']).execution.get('stage') != 'annotation':
            raise ValueError('Targeted Datagen requires verified Annotation input')
    # Preparing the draft may take time. Revalidate just before publication.
    with locked_evaluation(source, expected_identity=expected_identity, expected_version=expected_label_version):
        write_atomic_bytes(destination, payload, exclusive=True)
    return {'path': str(destination), 'output': draft['output']['directory']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', help='Native Source or Datagen dataset directory')
    parser.add_argument('scene', help='scene.json for the exact recorded Scene Revision')
    parser.add_argument('--object', required=True, help='Object instance ID')
    parser.add_argument('--frame', required=True, help='Scene frame ID')
    parser.add_argument('--bounds-m', required=True, type=float, nargs=4, metavar=('XMIN', 'YMIN', 'XMAX', 'YMAX'))
    parser.add_argument('--bins', type=int, default=3, help='Grid cells per axis')
    args = parser.parse_args()
    bounds = np.asarray(args.bounds_m).reshape(2, 2)
    try:
        result = start_position_coverage(load_catalog(args.dataset), load_scene(args.scene),
                                         args.object, args.frame, bounds, bins=args.bins)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
