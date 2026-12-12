"""Double-buffered PPM preview transport for the local Worker."""
from contextlib import contextmanager
from pathlib import Path
import os
import threading
import time

from .ipc import RunError, _atomic, _read
from .recipe import _bytes


def read_preview(run_dir):return _read(Path(run_dir)/'run.json').get('latest_preview')

@contextmanager
def preview_session(run_dir,events,*,interval_s=1/30):
    """Two owned PPM slots per camera, process-local sink, no recording dependency."""
    import shutil,mmap
    import numpy as np
    from .data import video
    root=Path(run_dir);folder=root/'preview'
    try:folder.mkdir(exist_ok=False)
    except OSError as error:
        events({'kind':'log','payload':{'level':'warning','message':'Preview setup unavailable: '+str(error)}})
        yield
        return
    previous=video._preview_sink;generation={};last={};warned=False;preview_lock=threading.RLock();slots={}
    def publish_frame(camera,image,frame_index,time_s,env_index=0,*,force=False):
        nonlocal warned
        if camera not in ('side','wrist','sim_side','sim_wrist'):return
        selection=folder/'selection.json'
        selected=_read(selection).get('env_index',0) if selection.is_file() else 0
        if selected!=env_index:return
        now=time.monotonic()
        if not force and now-last.get(camera,-float('inf'))<interval_s:return
        last[camera]=now;number=generation.get(camera,0)+1;generation[camera]=number;slot=number%2
        try:
            rgb=np.ascontiguousarray(image);height,width=rgb.shape[:2]
            stamp=f'{root.name} {camera} {number:020d}'
            header=f'P6\n# {stamp}\n{width} {height}\n255\n'.encode()
            path=folder/f'{camera}-{slot}.ppm'
            if path not in slots:
                size=len(header)+rgb.nbytes
                file=path.open('w+b');file.truncate(size);slots[path]=(file,mmap.mmap(file.fileno(),size))
            mapping=slots[path][1]
            mapping[0:1]=b'X'  # Invalidate before touching payload; commit the header last.
            mapping[len(header):]=memoryview(rgb).cast('B')
            mapping[1:len(header)]=header[1:];mapping[0:1]=b'P'
            metadata=dict(run_id=root.name,camera=camera,slot=slot,generation=number,frame_index=frame_index,time_s=time_s,env_index=env_index,shape=list(rgb.shape),published_monotonic_ns=time.monotonic_ns())
            # Existing IPC preview envelope stays metadata-only.
            target=folder/(camera+'.json');temporary=folder/(camera+'.json.tmp')
            temporary.write_bytes(_bytes(metadata));os.replace(temporary,target)
            events({'kind':'preview','payload':{k:v for k,v in metadata.items() if k!='run_id'}})
            return number
        except Exception as error:
            if not warned:
                warned=True;events({'kind':'log','payload':{'level':'warning','message':'Preview unavailable: '+str(error)}})
    def publish(*args, force=False):
        if not preview_lock.acquire(blocking=False):return
        try:return publish_frame(*args, force=force)
        except Exception as error:
            nonlocal warned
            if not warned:
                warned=True;events({'kind':'log','payload':{'level':'warning','message':'Preview unavailable: '+str(error)}})
        finally:preview_lock.release()
    video._preview_sink=publish
    try:yield
    finally:
        video._preview_sink=previous
        for file,mapping in slots.values():
            mapping.close();file.close()
        try:
            if folder.is_dir():shutil.rmtree(folder)
            else:folder.unlink(missing_ok=True)
        except OSError as error:events({'kind':'log','payload':{'level':'warning','message':'Preview cleanup unavailable: '+str(error)}})

def read_preview_frame(run_dir,camera):
    """Latest self-identifying PPM bytes; mismatch during overwrite is a dropped preview."""
    if camera not in ('side','wrist','sim_side','sim_wrist'):raise ValueError('Known Real/Sim Side/Wrist preview required')
    root=Path(run_dir);folder=root/'preview'
    try:
        meta=_read(folder/(camera+'.json'))
        if meta['run_id']!=root.name or meta['camera']!=camera or meta['slot'] not in (0,1):return None
        raw=(folder/f'{camera}-{meta["slot"]}.ppm').read_bytes()
        prefix=f'P6\n# {root.name} {camera} {meta["generation"]:020d}\n'.encode()
        if not raw.startswith(prefix):return None
        with (folder/f'{camera}-{meta["slot"]}.ppm').open('rb') as current:
            if current.read(len(prefix))!=prefix:return None
        return meta,raw
    except (OSError,ValueError,KeyError,RunError):return None

def select_preview_env(run_dir,env_index):
    if type(env_index) is not int or env_index<0:raise ValueError('Nonnegative preview env required')
    folder=Path(run_dir)/'preview'
    if folder.is_dir():_atomic(folder/'selection.json',{'env_index':env_index})
