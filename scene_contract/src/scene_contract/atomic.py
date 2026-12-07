"""Durable byte publication for local contract artifacts."""
import os
from pathlib import Path
import uuid


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic_bytes(path, raw, *, exclusive=False):
    """Publish bytes and sync their directory, optionally claiming a new path."""
    path = Path(path)
    target = path if exclusive else path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with target.open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if not exclusive:
            os.replace(target, path)
    finally:
        if not exclusive:
            target.unlink(missing_ok=True)
    sync_directory(path.parent)
