"""Canonical Native metadata, file hashes and atomic publication primitives."""
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
import base64
import gzip
import hashlib
import json
import math
import os

import numpy as np

from scene_contract.atomic import sync_directory, write_atomic_bytes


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


class DataError(ValueError):
    def __init__(self,code,field,reason,effect='not_started'):
        self.code=code;self.message=f'{field}: {reason}';self.effect=effect
        self.issues=({'field':field,'reason':reason},)
        super().__init__(self.message)


def plain(v):
    if isinstance(v,Mapping):return {k:plain(x) for k,x in v.items()}
    if isinstance(v,(tuple,list)):return [plain(x) for x in v]
    if isinstance(v,np.ndarray):
        if v.dtype.hasobject:return {'dtype':v.dtype.str,'shape':list(v.shape),'values':[plain(x) for x in v.flat]}
        return {'dtype':v.dtype.str,'shape':list(v.shape),'base64':base64.b64encode(v.tobytes()).decode()}
    if isinstance(v,np.generic):return plain(v.item())
    if isinstance(v,bytes):return {'bytes_base64':base64.b64encode(v).decode()}
    if isinstance(v,Path):return str(v)
    return v


def encoded(v):return json.dumps(plain(v),sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def digest(v):return hashlib.sha256(encoded(v)).hexdigest()
def link_or_copy_verified(source,target,expected):
    import errno,shutil
    try:
        os.link(source,target)
    except OSError as error:
        if error.errno not in (errno.EXDEV,errno.EOPNOTSUPP,errno.EPERM,errno.EMLINK):raise
        with open(source,'rb') as src,open(target,'xb') as dst:
            shutil.copyfileobj(src,dst)
    if file_sha256(target)!=expected:
        raise DataError('INPUT_CHANGED',str(source),'Copied input hash changed')


def file_sha256(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(4*1024*1024),b''):h.update(block)
    return h.hexdigest()


def decode_json(raw):
    def pairs(rows):
        d={}
        for k,v in rows:
            if k in d:raise DataError('DATA_INVALID','JSON','duplicate key')
            d[k]=v
        return d
    value=json.loads(raw,object_pairs_hook=pairs);encoded(value);return value


def read_json(path):
    try:
        raw=Path(path).read_bytes()
        if str(path).endswith('.gz'):raw=gzip.decompress(raw)
        return decode_json(raw)
    except (OSError,ValueError) as exc:raise DataError('DATA_INVALID',str(path),str(exc)) from exc


def atomic_json(path,value,*,exclusive=False):
    path=Path(path);raw=encoded(value)
    if path.suffix=='.gz':raw=gzip.compress(raw,mtime=0)
    write_atomic_bytes(path,raw,exclusive=exclusive)


def parse_fps(value):
    """Read a finite positive FPS, including a PyAV ratio such as '30000/1001'."""
    try:
        rate = Fraction(str(value))
        if 0 < float(rate) < math.inf:
            return rate
    except (ValueError, ZeroDivisionError, OverflowError):
        pass
    raise ValueError('Finite positive video FPS required')
