"""Concrete continuous-session device construction; never connect on import/prepare."""
from pathlib import Path
import time
import numpy as np
from .calibration import JOINTS,profile_for_model
from ..data.io_primitives import plain
from .configuration import create_observer
from .devices import CameraReader,stereo_camera_configs


class MemoryCamera:
    """Explicit test source, visibly declared synthetic; no camera SDK constructor."""
    def __init__(self,name):
        self.is_connected=False;grid=np.indices((480,640)).sum(0)
        self.image=np.stack([(grid%24<12)*180,grid%255,np.full_like(grid,64 if name=='side'else 180)],axis=2).astype(np.uint8)
    def connect(self):self.is_connected=True
    def disconnect(self):self.is_connected=False
    def read(self):time.sleep(1/30);return self.image.copy()


def binding(plan, role, specs):
    device_key,profile_key=('device_profile','calibration_profile')if role=='follower'else('leader_device_profile','leader_calibration_profile')
    profile = plain(plan.input_documents[profile_key])
    if any(profile['joints'][n]['limits'] != specs[n]['limits'] for n in JOINTS):
        source = plan.resolved_inputs.get('source_robot_model')
        if not source:
            raise ValueError('Device calibration and execution model limits differ')
        execution = Path(plan.resolved_inputs['robot_model']['path']).read_bytes()
        profile = profile_for_model(profile, None,
                                    source_model=Path(source['path']).read_bytes(), execution_model=execution)
    spec=plan.input_documents[device_key]
    if spec['role']!=role:raise ValueError('Wrong device role')
    return spec,profile


def device(spec,profile,memory,initial=None,*,memory_port=None):
    if memory:
        import copy
        spec=copy.deepcopy(spec);profile=copy.deepcopy(profile)
        spec['sdk']['port']=str(memory_port);profile['identity']['port']=str(Path(memory_port).resolve())
        from .teleoperation import fake_device
        result=fake_device(spec,profile,initial_model_q=initial);result.read_only=True
    else:result=create_observer(spec,profile)
    return result


def construct(plan):
    from .calibration import PrecisionMapper
    specs = plain(plan.input_documents['robot_joints'])
    bounds = {n:e['limits'] for n,e in specs.items()}
    memory=plan.effective_settings['execution']['device_source']=='memory'
    roles = ('leader','follower') if ('leader_device_profile' in plan.resolved_inputs
            and not plan.effective_settings['execution'].get('observe_only')) else ('follower',)
    bindings={r:binding(plan,r,specs)for r in roles};initial=None
    if memory:
        limits={r:PrecisionMapper(p).command_limits(bounds)for r,(_,p)in bindings.items()}
        initial={n:(max(limits[r][n][0]for r in roles)+min(limits[r][n][1]for r in roles))/2 for n in JOINTS}
    devices={r:device(spec,profile,memory,initial,memory_port=plan.output_path/('memory-'+r))for r,(spec,profile)in bindings.items()}
    if len({Path(d.bus.port).resolve()for d in devices.values()})!=len(devices):raise ValueError('Leader/Follower cannot share a serial port')
    opts = plan.effective_settings['execution']
    if (opts.get('purpose') == 'manual' and plan.stage == 'capture_session'
            and opts.get('direct_sight') is True and 'camera_config' not in plan.input_documents):
        return devices, {}, bounds
    return devices,construct_cameras(plan),bounds


def construct_cameras(plan):
    memory=plan.effective_settings['execution']['device_source']=='memory'
    configs=stereo_camera_configs(
        plan.input_documents['camera_config']['cameras'],
        names_error='Both Side/Wrist camera definitions required',
        resolution_error='Capture requires original640x480 RGB at requested30Hz',
        distinct_error='Side/Wrist cannot share a camera device',
    )
    cameras={}
    for name,config in configs.items():
        cameras[name]=CameraReader(MemoryCamera(name),device='memory:'+name)if memory else CameraReader.from_config(config)
        cameras[name].metadata['synthetic_input']=memory
    return cameras
