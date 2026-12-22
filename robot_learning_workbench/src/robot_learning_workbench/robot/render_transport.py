"""Owned render child transport, newest live frame and one frozen Pair request."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os,time,json
import numpy as np
from ..data.io_primitives import atomic_json,encoded


def write_preview(path,value):
    """Replace disposable live IPC atomically; durable Capture files use atomic_json."""
    temporary=path.with_name(path.name+'.pending')
    try:temporary.write_bytes(encoded(value));os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def _live_rgb_header(camera, generation, width, height):
    return f'P6\n# render {camera} {generation:020d}\n{width} {height}\n255\n'.encode()


def write_live_rgb(path, camera, generation, image):
    """Publish a complete disposable RGB slot before its result envelope."""
    rgb = np.ascontiguousarray(image)
    if rgb.dtype != np.uint8 or rgb.ndim != 3 or rgb.shape[2] != 3 or not rgb.size:
        raise ValueError('Live preview requires RGB uint8')
    height, width = rgb.shape[:2]
    temporary = path.with_suffix('.pending')
    try:
        with temporary.open('wb') as stream:
            stream.write(_live_rgb_header(camera, generation, width, height))
            stream.write(memoryview(rgb).cast('B'))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return {'path': str(path), 'transport': 'rgb_ppm_v1', 'resolution': [width, height]}


class RenderProcess:
    """Owned simulation child; real serial control remains in Session."""
    _storage = None

    def __init__(self,plan,mapping):
        import subprocess,sys
        self.startup_times_ns={'parent_started':time.monotonic_ns()}
        self.engine=plan.engine;self.last_live=None;self.last_request=0;self.number=0;self.ready=None
        # Prepare/connect already verified the plan. The child loads SceneView
        # before declaring ready; the control owner need not build a second view.
        scene=Path(plan.resolved_inputs['scene']['path']);settings=Path(plan.resolved_inputs['engine_config']['path'])
        from ..data.io_primitives import plain
        pose=plain(plan.input_documents['engine_config'])
        for key in ('package_root','scene_identity','render_type','simulation_mode'):
            pose.pop(key,None)
        identity=dict(scene=plain(plan.scene_identity),settings=pose,mapping=mapping,engine=plan.engine)
        config = dict(scene=str(scene),settings=str(settings),mapping=mapping,identity=identity,engine=plan.engine,
                      explicit='calibration_configuration' in plan.resolved_inputs)
        self.correction_enabled = 'device_effective_calibration' in plan.resolved_inputs and (
            plan.effective_settings['execution'].get('device_effective_enabled', True))
        if row := plan.resolved_inputs.get('device_effective_calibration'):
            path = Path(row['path'])
            config['device_sync'] = dict(path=str(path),
                                         enabled=self.correction_enabled)
        env = None
        if self.engine == 'isaac':
            from real2sim_builder.cameras import isaac_usd_environment
            env = isaac_usd_environment()
        # Observation-only sessions have no published output directory. Keep
        # IPC private until the render child exits.
        self._storage = TemporaryDirectory(prefix='workbench-render-')
        self.root = Path(self._storage.name)
        try:
            atomic_json(self.root/'config.json',config)
            self.startup_times_ns['parent_inputs_checked']=time.monotonic_ns()
            self.log = (self.root/'stdout.log').open('wb')
            try:
                self.process = subprocess.Popen(
                    [sys.executable, '-B', '-m', 'robot_learning_workbench.robot.render_worker', str(self.root)],
                    stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True, env=env)
            except BaseException:
                self.log.close()
                raise
        except BaseException:
            self._storage.cleanup()
            raise
        self.startup_times_ns['spawned']=time.monotonic_ns()

    def observe(self,q):
        now=time.monotonic_ns()
        # The Isaac renderer already consumes only the newest request and limits
        # Pose updates to 30 Hz. Feed it at that rate instead of capping it at 10 Hz.
        interval_ns = 1_000_000_000 // 30 if self.engine == 'isaac' else 100_000_000
        if now-self.last_request<interval_ns:return
        self.number+=1;self.last_request=now;write_preview(self.root/'latest.json',{'id':'live_'+str(self.number),'q':list(q),'requested_ns':now,
            'correction_enabled':getattr(self,'correction_enabled',False)})

        return 'live_'+str(self.number)

    def set_correction(self, enabled):
        if not (self.ready or {}).get('joint_correction', {}).get('available'):
            raise ValueError('사용할 수 있는 Sim 관절 보정이 없습니다.')
        self.correction_enabled = enabled
        self.last_request = 0

    def _read(self,name,*,previous_id=None):
        read_started=time.monotonic_ns();path=self.root/name
        if not path.is_file():return None
        before=path.read_bytes();result=json.loads(before);images={}
        if result['id']==previous_id:return None
        for camera,row in result['files'].items():
            image=Path(row['path'])
            if not image.resolve().is_relative_to(self.root.resolve()):raise ValueError('Render result escaped owned storage')
            try:
                if row.get('transport') != 'rgb_ppm_v1':
                    return None
                resolution = row.get('resolution')
                generation = result.get('generation')
                if (type(generation) is not int or generation < 1 or not isinstance(resolution, list)
                        or len(resolution) != 2 or any(type(size) is not int or size < 1 for size in resolution)):
                    return None
                width, height = resolution
                header = _live_rgb_header(camera, generation, width, height)
                raw = image.read_bytes()
                if not raw.startswith(header) or len(raw) != len(header) + width * height * 3:
                    return None
                images[camera] = np.frombuffer(raw, dtype=np.uint8, offset=len(header)).reshape(height, width, 3)
            except(FileNotFoundError,OSError):return None
        if path.read_bytes()!=before:return None
        # Missing historical worker timestamps stay missing; never invent them.
        verified=time.monotonic_ns();timing=dict(result.get('render_transport_times_ns',{}))
        timing.update(parent_read_started=read_started,parent_verified=verified)
        return {**result,'images':images,'result_latency_ms':(verified-result['requested_ns'])/1e6,
            'render_transport_times_ns':timing}

    def poll(self):
        if self.ready is None and(self.root/'ready.json').is_file():self.ready=json.loads((self.root/'ready.json').read_text())
        if(self.root/'error.json').is_file():raise ValueError('Scene render failed: '+json.loads((self.root/'error.json').read_text())['error'])
        if self.process.poll()is not None:raise ValueError('Scene render child exited: '+str(self.process.returncode))
        live=self._read('live-result.json',previous_id=self.last_live['id']if self.last_live is not None else None)
        if live is not None and (self.last_live is None or live['id']!=self.last_live['id']):
            self.last_live_images = live['images']
            self.last_live={k:v for k,v in live.items()if k!='images'}
            from ..data import video
            if video._preview_sink is not None:
                for n,image in live['images'].items():video._preview_sink('sim_'+n,image,live['generation'],live['sim_timestamp']['monotonic_ns']/1e9,0)

    def close(self):
        from contextlib import suppress
        import signal,subprocess

        if self.log.closed:
            return

        def signal_group(sig):
            try:
                os.killpg(self.process.pid, sig)
            except ProcessLookupError:
                return False
            return True

        try:
            try:
                with suppress(FileNotFoundError):
                    (self.root/'stop').touch()
                with suppress(subprocess.TimeoutExpired):
                    self.process.wait(timeout=2)
            finally:
                # The dedicated group can outlive the process that launched it.
                if signal_group(signal.SIGTERM):
                    deadline = time.monotonic() + 5
                    self.process.poll()
                    while signal_group(0):
                        if time.monotonic() >= deadline:
                            signal_group(signal.SIGKILL)
                            break
                        time.sleep(.02)
                        self.process.poll()
                self.process.wait(timeout=5)
        finally:
            self.log.close()
            if self._storage is not None:
                self._storage.cleanup()
