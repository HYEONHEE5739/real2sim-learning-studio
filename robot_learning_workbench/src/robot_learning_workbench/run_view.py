"""Read-only Worker presentation data shared by Studio panels."""
import json
from pathlib import Path


def exit_record_pending(run_dir, status):
    if status.status == 'unknown' or status.exit_code is not None or status.process_error:
        return False
    try:
        return json.loads((Path(run_dir) / 'spawn.json').read_text()).get('exit_monitored') is True
    except (OSError, ValueError, AttributeError):
        return False


def fresh_preview_frames(run_dir, cameras, generations, *, env_index=None):
    from .run import read_preview_frame

    for camera in cameras:
        frame = read_preview_frame(run_dir, camera)
        if frame is None:
            continue
        meta, raw = frame
        if env_index is not None and meta.get('env_index', 0) != env_index:
            continue
        if generations.get(camera) == meta['generation']:
            continue
        generations[camera] = meta['generation']
        yield camera, meta, raw
