"""One owned rendering child, newest live request only."""
from pathlib import Path
import sys,time,json
from ..data.io_primitives import atomic_json
from .render_transport import write_live_rgb, write_preview


def run(root):
    from .scene_render import SceneView,create_renderer
    startup=dict(worker_entered=time.monotonic_ns())
    root=Path(root);config=json.loads((root/'config.json').read_text());launcher=None;seen=None;generation=0
    try:
        if config['engine']=='isaac':
            from ..engines.isaac.env_cfg import prepare_camera_schema
            prepare_camera_schema();startup['camera_schema_registered']=time.monotonic_ns()
            from isaaclab.app import AppLauncher
            launcher=AppLauncher(headless=True,enable_cameras=True,device='cuda:0',fast_shutdown=False)
            startup['kit_ready']=time.monotonic_ns()
        view=SceneView(config['scene'],config['engine'],config['settings'],config['mapping'],explicit=config.get('explicit',False))
        startup['scene_loaded']=time.monotonic_ns()
        if view.identity!=config['identity']:raise ValueError('Scene changed before render child startup')
        comparison=view.simulation_mode=='pose'
        if comparison:
            from .pose_render import create_pose_renderer
        factory=create_pose_renderer if comparison else create_renderer
        startup['renderer_started']=time.monotonic_ns()
        with factory(view,root/'runtime')as renderer:
            correction = {'available': False}
            if 'device_sync' in config:
                if not comparison:
                    raise ValueError('Device joint correction requires Native Pose mode')
                name = renderer.configure_device_sync(**config['device_sync'])
                correction = {'available': True, 'name': name}
            startup['renderer_initialized']=time.monotonic_ns()
            interval=1/30 if comparison else renderer.control_dt_s
            atomic_json(root/'ready.json',{'ready':True,'identity':view.identity,'render_type':view.render_type,'physics_enabled':not comparison,
                'startup_times_ns':startup,'renderer_times_ns':getattr(renderer,'initialization_times_ns',{}),'joint_correction':correction})
            last_target=None;next_step=time.monotonic();previous_job=None
            while not(root/'stop').exists():
                request=None
                path = root/'latest.json'
                if path.is_file():
                    candidate=json.loads(path.read_text())
                    from real2sim_builder.scene import identifier
                    required = {'id','q','requested_ns'}
                    if (not required <= set(candidate) or set(candidate)-required-{'correction_enabled'}
                            or type(candidate.get('correction_enabled',False)) is not bool):
                        raise ValueError('Invalid render request')
                    identifier(candidate['id'])
                    if candidate['id']!=seen:
                        request = candidate
                        request_read_ns = time.monotonic_ns()
                now=time.monotonic()
                if now<next_step:time.sleep(min(.01,next_step-now));continue
                if request is None:
                    if last_target is not None and not comparison:
                        renderer.advance(last_target);next_step=now+renderer.control_dt_s
                    else:time.sleep(.01)
                    continue
                seen = request['id']
                last_target = request['q']
                encoding_times = {}
                timing=dict(requested=request['requested_ns'],request_read=request_read_ns,
                    render_started=time.monotonic_ns(),previous_job=previous_job)
                timing['ppm']=encoding_times
                if correction['available']:
                    renderer.device_sync_enabled = request.get('correction_enabled', config['device_sync']['enabled'])
                result=renderer.render(last_target)
                timing['render_completed']=time.monotonic_ns();generation+=1;next_step=now+interval
                folder=root/'live'/str(generation%2);folder.mkdir(parents=True,exist_ok=True)
                files={}
                for name,rgb in result.pop('images').items():
                    path=folder/(name+'.ppm')
                    row=dict(encode_started=time.monotonic_ns())
                    files[name]=write_live_rgb(path, name, generation, rgb)
                    row['encoded']=time.monotonic_ns()
                    encoding_times[name]=row
                timing['result_ready']=time.monotonic_ns()
                result.update(id=request['id'],requested_ns=request['requested_ns'],generation=generation,files=files,render_transport_times_ns=timing)
                write_preview(root/'live-result.json',result)
                previous_job=dict(id=request['id'],render_started=timing['render_started'],
                    render_completed=timing['render_completed'],result_ready=timing['result_ready'],published=time.monotonic_ns())
    except BaseException as error:
        atomic_json(root/'error.json',{'error':str(error)});raise
    finally:
        if launcher is not None:launcher.app.close()


if __name__=='__main__':run(sys.argv[1])
