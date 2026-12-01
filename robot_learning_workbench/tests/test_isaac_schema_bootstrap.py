"""Fresh-process USD/Camera bootstrap; no Kit, GPU, camera or robot devices."""
import os
from pathlib import Path
import subprocess
import sys


def test_real_sim_render_process_finds_installed_isaac_usd_without_shell_paths(tmp_path):
    # The Studio launcher supplies project modules, with no USD paths.
    from importlib.metadata import distribution
    root = Path(distribution('isaacsim').locate_file('isaacsim/extscache'))
    has_isaac_path = lambda path: Path(path).is_relative_to(root)
    env = dict(os.environ)
    env.pop('REAL2SIM_USD_PYTHONPATH', None)
    for name in ('PYTHONPATH', 'LD_LIBRARY_PATH'):
        env[name] = os.pathsep.join(path for path in env.get(name, '').split(os.pathsep)
                                    if path and not has_isaac_path(path))
    (tmp_path / 'sitecustomize.py').write_text("""
import sys
from types import ModuleType

if sys.argv[0] == '-m':
    class AppLauncher:
        def __init__(self, **_):
            from pxr import Usd, UsdGeom
            self.stage = Usd.Stage.CreateInMemory()
            camera = UsdGeom.Camera.Define(self.stage, '/Camera')
            assert camera.GetPrim().CanApplyAPI('OmniLensDistortionOpenCvPinholeAPI')
            (root / 'schema-ok').touch()
            raise SystemExit(0)

    from pathlib import Path
    root = Path(sys.argv[-1])
    sys.modules['isaaclab'] = ModuleType('isaaclab')
    module = sys.modules['isaaclab.app'] = ModuleType('isaaclab.app')
    module.AppLauncher = AppLauncher
""", encoding='utf-8')
    env['PYTHONPATH'] = os.pathsep.join(filter(None, (str(tmp_path), env['PYTHONPATH'])))
    result = subprocess.run([sys.executable, '-B', '-c', r'''
import sys
from pathlib import Path
from types import SimpleNamespace
from robot_learning_workbench.data.native import file_sha256
from robot_learning_workbench.robot.render_transport import RenderProcess

output = Path(sys.argv[1])
settings = output / 'settings.json'
settings.write_text('{}')
plan = SimpleNamespace(engine='isaac', output_path=output, scene_identity={},
    resolved_inputs={'scene': {'path': str(output / 'scene.json')},
                     'engine_config': {'path': str(settings), 'files': {settings.name: file_sha256(settings)}}},
    effective_settings={'execution': {}})
renderer = RenderProcess(plan, {'sha256': 'test'})
try:
    assert renderer.process.wait(timeout=12) == 0, (renderer.root / 'stdout.log').read_text()
    assert (renderer.root / 'schema-ok').is_file()
finally:
    renderer.close()
''', str(tmp_path)], capture_output=True, text=True, env=env, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_real_render_worker_registers_lens_schema_before_app_creates_the_first_stage(tmp_path):
    result=subprocess.run([sys.executable,'-B','-c',r'''
import json,sys,time
from pathlib import Path
from types import ModuleType,SimpleNamespace
import numpy as np
from pxr import Usd,UsdGeom
from robot_learning_workbench.data.native import atomic_json
from robot_learning_workbench.robot import render_worker,scene_render,pose_render
from robot_learning_workbench.engines.isaac import env_cfg
root=Path(sys.argv[1]);identity={'source':'synthetic-schema-bootstrap'}
atomic_json(root/'config.json',dict(engine='isaac',scene='',settings='',mapping={},identity=identity))
atomic_json(root/'latest.json',dict(id='live1',q=[0.]*6,requested_ns=time.monotonic_ns()))
state={}
class App:
    def close(self):state['closed']=True
class AppLauncher:
    def __init__(self,**kwargs):
        # Kit creates stages during initialization. Keep that real USD boundary
        # while replacing only the expensive simulator launcher.
        self.app=App();stage=Usd.Stage.CreateInMemory();state['camera']=UsdGeom.Camera.Define(stage,'/Camera');state['stage']=stage
module=ModuleType('isaaclab.app');module.AppLauncher=AppLauncher
sys.modules['isaaclab']=ModuleType('isaaclab');sys.modules['isaaclab.app']=module
scene_render.SceneView=lambda *args:SimpleNamespace(identity=identity,render_type='native',simulation_mode='pose')
k=np.array([[600.,0.,300.],[0.,800.,210.],[0.,0.,1.]])
class Renderer:
    def __enter__(self):
        camera=state['camera'];env_cfg._set_native_pinhole(camera,k,(640,480),env_cfg._pinhole_properties(k,(640,480)))
        assert np.array_equal(env_cfg._native_pinhole_matrix(camera,(640,480)),k)
        return self
    def __exit__(self,*args):pass
    def render(self,q):
        (root/'stop').touch()
        return dict(images={'side':np.zeros((12,16,3),np.uint8)})
pose_render.create_pose_renderer=lambda *args:Renderer()
render_worker.run(root)
assert state['closed'] and not(root/'error.json').exists()
assert json.loads((root/'ready.json').read_text())['ready']
assert json.loads((root/'live-result.json').read_text())['id']=='live1'
''',str(tmp_path)],capture_output=True,text=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),timeout=15)
    assert result.returncode==0,result.stdout+result.stderr


def test_schema_bootstrap_is_repeatable_and_preserves_original_camera_values():
    result=subprocess.run([sys.executable,'-B','-c',r'''
import numpy as np
from pxr import Usd,UsdGeom
from robot_learning_workbench.engines.isaac import env_cfg
env_cfg.prepare_camera_schema()
stage=Usd.Stage.CreateInMemory();camera=UsdGeom.Camera.Define(stage,'/Camera')
k=np.array([[600.,0.,300.],[0.,800.,210.],[0.,0.,1.]])
env_cfg._set_native_pinhole(camera,k,(640,480),env_cfg._pinhole_properties(k,(640,480)))
before=stage.GetRootLayer().ExportToString()
env_cfg.prepare_camera_schema()
assert before==stage.GetRootLayer().ExportToString()
assert np.array_equal(env_cfg._native_pinhole_matrix(camera,(640,480)),k)
'''],capture_output=True,text=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),timeout=15)
    assert result.returncode==0,result.stdout+result.stderr


def test_missing_installed_schema_is_explicit_and_does_not_create_a_fallback(tmp_path):
    result=subprocess.run([sys.executable,'-B','-c',r'''
import importlib.metadata,sys
from pathlib import Path
from types import SimpleNamespace
from robot_learning_workbench.engines.isaac import env_cfg
root=Path(sys.argv[1]);importlib.metadata.distribution=lambda name:SimpleNamespace(locate_file=lambda path:root)
try:env_cfg.prepare_camera_schema()
except RuntimeError as error:assert 'NEEDS_RUNTIME'in str(error)and'omni_lens_distortion'in str(error)
else:raise AssertionError('Missing schema must not use physical aperture/default intrinsics instead')
assert not list(root.iterdir())
''',str(tmp_path)],capture_output=True,text=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),timeout=15)
    assert result.returncode==0,result.stdout+result.stderr


def test_native_package_parser_cannot_freeze_out_the_installed_physx_schema():
    result=subprocess.run([sys.executable,'-B','-c',r'''
from importlib.metadata import distribution
from pathlib import Path
from pxr import Plug,Usd,UsdPhysics
from robot_learning_workbench.engines.isaac.env_cfg import prepare_camera_schema
prepare_camera_schema()
stage=Usd.Stage.CreateInMemory();scene=UsdPhysics.Scene.Define(stage,'/World/Physics').GetPrim()
# Kit discovers these after the Package parser in Source/Stage14. That must
# still work, so the bootstrap must have registered them before this Stage.
root=Path(distribution('isaacsim').locate_file('isaacsim/extscache'))
for path in root.glob('omni.usd.schema.physx-*/plugins/*/resources'):
    Plug.Registry().RegisterPlugins(str(path))
assert scene.CanApplyAPI('PhysxSceneAPI')
assert scene.ApplyAPI('PhysxSceneAPI')
'''],capture_output=True,text=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),timeout=15)
    assert result.returncode==0,result.stdout+result.stderr
