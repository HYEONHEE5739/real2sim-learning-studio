"""The Builder and shared Scene contract must run without Workbench installed."""
import ast
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
LOWER_PACKAGES = {'scene_contract': {'real2sim_builder', 'robot_learning_workbench'},
                  'real2sim_builder': {'robot_learning_workbench'}}


def test_builder_and_contract_have_no_upward_imports():
    imports = []
    for package, forbidden in LOWER_PACKAGES.items():
        for path in sorted((ROOT / package / 'src' / package).rglob('*.py')):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    if name and name.split('.')[0] in forbidden:
                        imports.append((str(path.relative_to(ROOT)), node.lineno, name))
    assert imports == []


def test_builder_runtime_imports_without_workbench(tmp_path):
    script = '''
from importlib.abc import MetaPathFinder
from pathlib import Path
import sys

class BlockWorkbench(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] == 'robot_learning_workbench':
            raise AssertionError(f'Builder depends on {fullname}')

sys.meta_path.insert(0, BlockWorkbench())
from real2sim_builder.agent_workspace import _runtime
from real2sim_builder.calibration import markerless, side_lock
from real2sim_builder.device_calibration import load_device_profile
from real2sim_builder.exporters.mjcf import export_articulation
from real2sim_builder.native_isaac import scene_execution_inputs
from real2sim_builder.native_mujoco.replay import replay_action_trace
from real2sim_builder.project import Project, bound_configuration
from scene_contract.so101 import EffectiveJointCalibration, JOINTS

project = Project.create(Path(sys.argv[1]), 'Standalone')
assert bound_configuration(project.root, project.workspace) is None
assert len(JOINTS) == 6
record = project.root / 'fit.json'
fit = EffectiveJointCalibration()
fit.save(record)
assert EffectiveJointCalibration.load(record) == fit
runtime, _ = _runtime()
assert runtime['python']
assert 'robot_learning_workbench' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-B', '-c', script, str(tmp_path)], text=True,
                            capture_output=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
    assert result.returncode == 0, result.stdout + result.stderr


def test_workbench_compatibility_paths_share_the_same_implementations(tmp_path):
    from real2sim_builder import device_calibration, native_isaac
    from real2sim_builder.native_mujoco import model, replay, state
    from robot_learning_workbench.engines.isaac import env_cfg
    from robot_learning_workbench.engines.mujoco import annotation, model as old_model, state as old_state
    from robot_learning_workbench.robot import calibration, configuration, control, effective_profile
    from scene_contract import effective_calibration, joint_targets, so101

    for name in ('JOINTS', 'PrecisionMapper', 'EffectiveJointCalibration', 'GravityTorques', 'execution_urdf'):
        assert getattr(calibration, name) is getattr(so101, name)
    assert configuration.execution_command_bounds is so101.execution_command_bounds
    assert control.checked_target is joint_targets.checked_target
    assert effective_profile.DeviceJointAdapter is effective_calibration.DeviceJointAdapter
    assert effective_profile.device_side_projection is device_calibration.device_side_projection
    assert old_model.ModelConfig is model.ModelConfig
    assert old_state.restore_episode is state.restore_episode
    assert annotation.replay_action_trace is replay.replay_action_trace
    assert env_cfg.scene_execution_inputs is native_isaac.scene_execution_inputs

    record = tmp_path / 'effective_calibration.json'
    calibration.EffectiveJointCalibration().save(record)
    raw = record.read_bytes()
    assert b': ' not in raw and raw.startswith(b'{"base_delta":')
    assert calibration.EffectiveJointCalibration.load(record) == so101.EffectiveJointCalibration()
