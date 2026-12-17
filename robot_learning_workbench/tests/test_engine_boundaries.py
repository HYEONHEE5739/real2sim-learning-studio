"""Lazy imports, stage executor targets and portable runtime discovery."""

import ast
import importlib
import json
import os
import pytest
import shutil
import subprocess
import sys
import tomllib
import yaml

from hashlib import sha256
from pathlib import Path
from robot_learning_workbench import run as w
from robot_learning_workbench.recipe import STAGE_SPECS
from robot_learning_workbench.robot import offline
from test_real_policy import plan


# Engine boundaries

def test_concrete_engines_have_no_cross_backend_imports():
    root=Path(__file__).parents[1]/'src/robot_learning_workbench/engines'
    violations=[]
    for engine,other in [('isaac','mujoco'),('mujoco','isaac')]:
        for path in (root/engine).glob('*.py'):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node,ast.ImportFrom) and other in (node.module or '').split('.'):
                    violations.append((engine,path.name,node.lineno,node.module))
    assert not violations,violations

def test_shared_workflow_modules_do_not_load_physics_or_gui():
    import subprocess,sys
    code='''import sys
from robot_learning_workbench.data.recording import validate_recording
from robot_learning_workbench.commands import command_channels
from robot_learning_workbench.data.publication import publish_generation
from robot_learning_workbench.data import validation, quality, lerobot
from robot_learning_workbench.learning import validate
from robot_learning_workbench.learning.policy import reset_inference
from robot_learning_workbench.robot import live, supervised
from robot_learning_workbench.recipe import STAGE_SPECS
assert len(STAGE_SPECS) == 19
assert 'precision_session' not in STAGE_SPECS and 'precision_calibration' in STAGE_SPECS
from robot_learning_workbench.tasks.evaluation import evaluation_result
from robot_learning_workbench.cli import main
try:
    main(['--help'])
except SystemExit as exc:
    assert exc.code == 0
assert evaluation_result(placed=True,grasp=False,steps=1,limit=10)['success']
assert not any(n in sys.modules for n in ('mujoco','isaaclab','torch','PyQt6'))
'''
    result=subprocess.run([sys.executable,'-B','-c',code],capture_output=True,text=True)
    assert result.returncode==0,result.stderr

def test_data_and_task_helpers_do_not_depend_on_runner_or_ui():
    root=Path(__file__).parents[1]/'src/robot_learning_workbench'
    violations=[]
    for name in ('data/recording.py','data/publication.py','data/video.py','tasks/evaluation.py'):
        for node in ast.walk(ast.parse((root/name).read_text())):
            if isinstance(node,ast.ImportFrom) and (node.module or '').split('.')[0] in ('run','ui'):
                violations.append((name,node.lineno,node.module))
    assert not violations,violations

def test_moved_orchestration_keeps_append_provenance_and_strict_core(tmp_path):
    import pytest
    from test_native_dataset import dataset_append_execution as execution
    from test_native_dataset import add
    from robot_learning_workbench.data.native import NativeRun,load_catalog,read_json,DataError
    old={**execution(),'workflow_code':{'source.py':'before','robot/control.py':'safe','state.py':'state','devices.py':'device','mimic.py':'ik'}}
    path=tmp_path/'source'
    with NativeRun(path,old) as owner:add(owner)
    ep=load_catalog(path).episodes[0];header=ep.file.parent/'segment.json.gz'
    original_header=header.read_bytes();original_file=ep.file.read_bytes()
    new={**old,'workflow_code':{**old['workflow_code'],'source.py':'after','commands.py':'moved','recording.py':'moved','publication.py':'moved','configuration.py':'moved'}}
    with NativeRun(path,new,append=True) as owner:add(owner)
    assert header.read_bytes()==original_header and ep.file.read_bytes()==original_file
    assert read_json(path/'run.json')['execution_history'][0]['workflow_code']==old['workflow_code']
    for name in ('robot/control.py','state.py','devices.py','mimic.py'):
        changed={**new,'workflow_code':{**new['workflow_code'],name:'changed'}}
        with pytest.raises(DataError):NativeRun(path,changed,append=True)


# Native only execution

def test_authored_configuration_is_rejected_before_candidate_or_child_work(tmp_path):
    from real2sim_builder.automation import reconstruct
    from real2sim_builder.project import Project
    project=Project.create(tmp_path,'obsolete mode')
    with pytest.raises(ValueError, match='simulator.mode|Native'):
        reconstruct(project,candidate='invalid',config={'simulator': {'mode': 'authored'}})


# Offline dependencies

def test_capture_dependency_is_optional_and_declared():
    p=Path(__file__).resolve().parents[1]/'pyproject.toml'
    config=tomllib.loads(p.read_text());extra=config['project']['optional-dependencies']['offline']
    assert 'lerobot==0.4.1' in extra and any(x.startswith('real2sim-builder>=') for x in extra)
    assert not any('real2sim-builder' in x for x in config['project']['dependencies'])

@pytest.mark.parametrize('extra', ['ui', 'simulation'])
def test_builder_is_declared_by_features_with_runtime_imports(extra):
    config = tomllib.loads((Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text())
    assert 'real2sim-builder>=0.1,<0.2' in config['project']['optional-dependencies'][extra]

def test_capture_dependency_error_is_clear_and_precedes_output(tmp_path,monkeypatch):
    from dataclasses import replace
    p=replace(plan(tmp_path,'precision_calibration'),stage='capture');original=importlib.import_module
    def missing(name,package=None):
        if name=='real2sim_builder.capture':raise ModuleNotFoundError("Builder not installed",name='real2sim_builder')
        return original(name,package)
    monkeypatch.setattr(importlib,'import_module',missing)
    with pytest.raises(ValueError,match='offline.*extra')as error:offline.run(p,events=lambda _:None,commands=lambda:())
    assert error.value.code=='STAGE_DEPENDENCY_MISSING' and not p.output_path.exists()

def test_backend_import_and_cli_prepare_do_not_require_builder(tmp_path):
    import subprocess,sys
    code='''
import sys,importlib.abc
class MissingBuilder(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname=='real2sim_builder' or fullname.startswith('real2sim_builder.'):
   raise ModuleNotFoundError('Builder absent in isolated test',name=fullname)
sys.meta_path.insert(0,MissingBuilder())
from robot_learning_workbench.cli import main
from robot_learning_workbench.learning.policy import policy_catalog
from robot_learning_workbench.robot.offline import capture_reader
from pathlib import Path
root=Path(sys.argv[1]);(root/'dataset/meta').mkdir(parents=True);(root/'dataset/meta/info.json').write_text('{}');(root/'train.json').write_text('{}')
p=root/'train.yaml';p.write_text('schema_version: 1\\nstage: train\\ninputs: {dataset: dataset, training_config: train.json}\\nexecution: {mode: scratch}\\noutput: {directory: output}\\n')
assert main(['prepare',str(p)])==0
try:capture_reader()
except ValueError as e:assert e.code=='STAGE_DEPENDENCY_MISSING'
else:raise AssertionError('Capture should require Builder')
assert not any(n.startswith('real2sim_builder') for n in sys.modules)
'''
    result=subprocess.run([sys.executable,'-B','-c',code,str(tmp_path)],capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr

def test_legacy_export_paths_still_check_relocated_identity(tmp_path):
    from types import SimpleNamespace

    from real2sim_builder.files import sha, write
    from robot_learning_workbench.recipe import _resolve

    current = tmp_path / 'exports/published'
    current.mkdir(parents=True)
    manifest = current / 'manifest.json'
    manifest.write_text('{}')
    former = 'scratch/agent/auto_001/exports/review'
    write(tmp_path / 'project.yaml', {'execution_packages': [{
        'previous_path': former, 'path': 'exports/published', 'revision': 'published',
        'manifest_sha256': sha(manifest),
    }]})
    doc = SimpleNamespace(base_dir=tmp_path)
    assert _resolve(doc, former + '/scene.json') == current / 'scene.json'
    manifest.write_text('{"changed": true}')
    with pytest.raises(ValueError, match='identity changed'):
        _resolve(doc, former + '/scene.json')

def test_device_profile_sdk_calibration_bytes_are_pinned(tmp_path):
    import json,yaml
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe,verify_prepared_inputs
    from test_learning_policy import MODEL
    cal=tmp_path/'motors.json';cal.write_text('{}')
    device=tmp_path/'device.json';device.write_text(json.dumps({'role':'follower','sdk':{'port':'/dev/not-opened','id':'offline'},'calibration_path':str(cal)}))
    recipe=tmp_path/'real.yaml';recipe.write_text(yaml.safe_dump(dict(schema_version=1,stage='real_evaluation',inputs={'device_profile':str(device),'policy':str(MODEL)},execution={'mode':'offline','episodes':1},output={'directory':str(tmp_path/'out')})))
    prepared=prepare_recipe(read_recipe(recipe));assert prepared.resolved_inputs['motor_calibration']['path']==str(cal)
    cal.write_text('{"changed":true}')
    with pytest.raises(ValueError,match='changed'):verify_prepared_inputs(prepared)


# Runtime portability

ROOT = Path(__file__).resolve().parents[2]

def test_launcher_uses_checkout_local_qt_runtime_when_no_override_is_set(tmp_path):
    project,_,_,capture,env=_launcher(tmp_path)
    runtime=project/'workbench_runs/runtime/qt/bin/python3.11'
    runtime.parent.mkdir(parents=True)
    shutil.copy2(env.pop('QT_PYTHON'),runtime)
    result=subprocess.run(['bash',str(project/'run_workbench_ui.sh')],cwd=tmp_path,
        env=env,capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr
    record=json.loads(capture.read_text())
    assert record['args'][:3]==['-B','-m','robot_learning_workbench.ui.app']
    assert record['args'][record['args'].index('--workspace')+1]==env['WORKBENCH_WORKSPACE']

def _launcher(tmp_path):
    project = tmp_path / 'other user' / 'relocated studio'
    project.mkdir(parents=True)
    shutil.copy2(ROOT / 'run_workbench_ui.sh', project)
    modules = project / 'robot_learning_workbench/task_modules.yaml'
    modules.parent.mkdir()
    modules.write_text('{}\n')
    capture = tmp_path / 'launch.json'
    fake_qt = tmp_path / 'existing Qt python'
    fake_qt.write_text('#!/usr/bin/python3\nimport json,os,sys\n'
                       'open(os.environ["R2S_LAUNCH_CAPTURE"],"w").write(json.dumps('
                       '{"args":sys.argv[1:],"pythonpath":os.environ.get("PYTHONPATH","")}))\n')
    fake_qt.chmod(0o755)
    backend = tmp_path / 'custom env/bin/python'
    backend.parent.mkdir(parents=True)
    backend.symlink_to('/usr/bin/python3')
    lab = tmp_path / 'custom IsaacLab'
    (lab / 'source/isaaclab').mkdir(parents=True)
    env = dict(os.environ, QT_PYTHON=str(fake_qt), BACKEND_PYTHON=str(backend),
               ISAACLAB_ROOT=str(lab), WORKBENCH_WORKSPACE=str(tmp_path / 'my workspace'),
               R2S_LAUNCH_CAPTURE=str(capture), PYTHONPATH=str(tmp_path / 'inherited packages'))
    return project, backend, lab, capture, env

def test_relocated_launcher_uses_explicit_existing_runtimes_and_workspace(tmp_path):
    project, backend, lab, capture, env = _launcher(tmp_path)
    result = subprocess.run(['bash', str(project / 'run_workbench_ui.sh')], cwd=tmp_path,
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    record = json.loads(capture.read_text())
    args = record['args']
    assert args[args.index('--backend-python') + 1] == str(backend)
    assert args[args.index('--workspace') + 1] == env['WORKBENCH_WORKSPACE']
    assert args[args.index('--task-modules') + 1] == str(project / 'robot_learning_workbench/task_modules.yaml')
    paths = record['pythonpath'].split(os.pathsep)
    assert paths[:3] == [str(project / directory) for directory in
                        ('scene_contract/src', 'real2sim_builder/src', 'robot_learning_workbench/src')]
    assert str(lab / 'source/isaaclab') in paths
    assert not any('/home/hyeonhee/' in path for path in paths)

def test_launcher_defers_invalid_isaaclab_root_until_engine_selected(tmp_path):
    project, _, _, capture, env = _launcher(tmp_path)
    env['ISAACLAB_ROOT'] = str(tmp_path / 'missing runtime')
    result = subprocess.run(['bash', str(project / 'run_workbench_ui.sh')], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert env['ISAACLAB_ROOT'] not in json.loads(capture.read_text())['pythonpath']

@pytest.mark.parametrize('key', ['QT_PYTHON', 'BACKEND_PYTHON'])
def test_launcher_rejects_missing_explicit_runtime_before_gui(tmp_path, key):
    project, _, _, capture, env = _launcher(tmp_path)
    env[key] = str(tmp_path / 'missing runtime')
    result = subprocess.run(['bash', str(project / 'run_workbench_ui.sh')], env=env,
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert key in result.stderr
    assert not capture.exists()

def test_launcher_retains_cli_path_override_precedence(tmp_path):
    project, backend, _, capture, env = _launcher(tmp_path)
    env['BACKEND_PYTHON'] = str(tmp_path / 'obsolete default')
    workspace = tmp_path / 'explicit CLI workspace'
    result = subprocess.run(['bash', str(project / 'run_workbench_ui.sh'),
                             '--backend-python', str(backend), '--workspace', str(workspace)],
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    args = json.loads(capture.read_text())['args']
    assert args[-4:] == ['--backend-python', str(backend), '--workspace', str(workspace)]


# Shared application boundaries

@pytest.mark.parametrize('current', [{}, {'PYTHONPATH': '', 'LD_LIBRARY_PATH': ''}])
def test_object_library_runtime_adds_no_empty_search_directory(monkeypatch, tmp_path, current):
    from robot_learning_workbench.ui import builder_facade, operations

    monkeypatch.setattr(builder_facade, 'library_runtime_source', lambda _: tmp_path)
    env = operations.object_library_environment('scene', current)
    assert env['PYTHONPATH'].split(os.pathsep) == [str(tmp_path)]
    assert env['LD_LIBRARY_PATH'].split(os.pathsep) == [str(tmp_path / 'bin')]

@pytest.mark.parametrize('operation', ['object_library', 'pipeline_task'])
def test_backend_runtime_switch_keeps_worker_pid_and_stdin(operation, tmp_path):
    # Use a tiny receiver in the alternate runtime to observe the PID owned by Qt.
    package = tmp_path / 'robot_learning_workbench'
    ui = package / 'ui'
    ui.mkdir(parents=True)
    (package / '__init__.py').touch()
    (ui / '__init__.py').touch()
    (ui / 'operations.py').write_text(
        'import hashlib, json, os, sys\n'
        'print(json.dumps([os.getpid(), hashlib.sha256(sys.stdin.buffer.read()).hexdigest()]))\n')
    bootstrap = '''
import importlib.util, os, sys
from robot_learning_workbench.ui import operations
from real2sim_builder import cameras
env = dict(os.environ, PYTHONPATH=sys.argv[1])
operations.object_library_environment = lambda *_args: env
cameras.isaac_usd_environment = lambda: env
find_spec = importlib.util.find_spec
importlib.util.find_spec = lambda name, *args: None if name == "pxr" else find_spec(name, *args)
raise SystemExit(operations.main())
'''
    request = {'operation': operation, 'arguments': {'project': 'scene', 'engine': 'isaaclab'},
               'memo': '큰 요청' * 20000}
    raw = json.dumps(request, ensure_ascii=False).encode('utf-8')
    with subprocess.Popen([sys.executable, '-B', '-c', bootstrap, str(tmp_path)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
        try:
            stdout, stderr = worker.communicate(raw, timeout=15)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.communicate()
            raise
        assert worker.returncode == 0, stderr.decode()
        receiver_pid, received_digest = json.loads(stdout)
        assert received_digest == sha256(raw).hexdigest()
        assert receiver_pid == worker.pid

def test_recipe_text_edits_preserve_comments_and_other_sections():
    from robot_learning_workbench.recipe_editing import replace_recipe_scalar, with_objects

    original = '# guide\ninputs:\n  scene: # keep\n  config: config.json\nobjects: {}\nfunctions: {} # retained\n'
    updated = replace_recipe_scalar(original, 'inputs', 'scene', 'demo')
    updated = with_objects(updated, {'cup': {'task_object': True}})
    assert '# guide' in updated and '# keep' in updated and '# retained' in updated
    value = yaml.safe_load(updated)
    assert value['inputs'] == {'scene': 'demo', 'config': 'config.json'}
    assert value['objects'] == {'cup': {'task_object': True}}
    assert value['functions'] == {}


# Worker protocol

@pytest.mark.parametrize('stage,engine,mode,target', [
    ('source', 'mujoco', None, 'engines.mujoco.source.run'),
    ('annotation', 'mujoco', 'manual', 'engines.mujoco.annotation.run'),
    ('datagen', 'mujoco', None, 'engines.mujoco.datagen.run'),
    ('simulation_evaluation', 'mujoco', None, 'engines.mujoco.evaluation.run'),
    ('paired_session', 'isaac', None, 'robot.real_sim.run'),
    ('scene_capture', None, None, 'robot.scene_observation.run'),
    ('sdk_calibration', None, None, 'robot.sdk_calibration.run'),
    ('capture_session', None, None, 'robot.session.run'),
    ('capture', None, 'live_capture', 'robot.live.run'),
    ('precision_calibration', None, 'offline', 'robot.offline.run'),
    ('real_evaluation', None, 'fake_all', 'robot.teleoperation.run'),
    ('real_evaluation', None, 'observe_only', 'robot.live.run'),
    ('real_sim', 'mujoco', 'offline', 'robot.offline.run'),
    ('teleoperation', None, 'observe_only', 'robot.teleoperation.run'),
    ('hub_download', None, None, 'learning.hub.run'),
    ('hub_upload', None, None, 'learning.hub.run'),
    ('convert', None, None, 'data.lerobot.run'),
    ('merge', None, None, 'data.lerobot.run'),
    ('train', None, 'resume', 'learning.train.train'),
    ('offline_validation', None, None, 'learning.validate.evaluate'),
])
def test_stage_dispatch_loads_expected_runner(monkeypatch, stage, engine, mode, target):
    from types import SimpleNamespace

    calls = []
    plan = SimpleNamespace(stage=stage, engine=engine, effective_settings={'execution': {'mode': mode}})
    expected_module, expected_function = target.rsplit('.', 1)

    def fake_import(name, package):
        assert (name, package) == ('.' + expected_module, 'robot_learning_workbench')
        return SimpleNamespace(**{expected_function: lambda plan, **_: calls.append(plan)})

    monkeypatch.setattr(w.importlib, 'import_module', fake_import)
    w._run_stage(plan, events=None, commands=None)
    assert calls == [plan]

@pytest.mark.parametrize('stage', tuple(STAGE_SPECS))
def test_stage_runner_targets_exist_without_importing_engines(stage):
    spec = STAGE_SPECS[stage]
    targets = (spec.runner, *(target for _, target in spec.mode_runners))
    engines = ('mujoco', 'isaac') if spec.native_mode == 'physics' else (None,)
    package = Path(w.__file__).parent

    for target in targets:
        for engine in engines:
            module, function = target.format(engine=engine).rsplit('.', 1)
            path = package.joinpath(*module.split('.')).with_suffix('.py')
            label = f'{stage} → {module}:{function}'
            assert path.is_file(), label
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            assert any(isinstance(node, ast.FunctionDef) and node.name == function for node in tree.body), label


def test_manual_teleop_imports_without_recording_or_render_backends():
    code = '''import sys
for name in ('isaaclab', 'h5py', 'av', 'mujoco', 'torch', 'PyQt6'):
    sys.modules[name] = None
from robot_learning_workbench import run, recipe_inputs
from robot_learning_workbench.robot import session, session_devices
from robot_learning_workbench.data import video
assert not any(name.endswith('.telemetry') for name in sys.modules)
'''
    result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
