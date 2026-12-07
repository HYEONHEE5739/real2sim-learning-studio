"""Output ownership checks shared by offline adapters and system ROS Python."""
from pathlib import Path


def new_output(path, *protected, overlap_error='Output is inside an input'):
    out = Path(path).resolve()
    if out.exists() or Path(path).is_symlink():
        raise ValueError(f'New output path required: {out}')
    if any(out.is_relative_to(Path(root).resolve()) for root in protected):
        raise ValueError(f'{overlap_error}: {out}')
    return out
