"""Read-only grid of recorded Native episode-start object positions."""
import argparse
from dataclasses import asdict
import json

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
