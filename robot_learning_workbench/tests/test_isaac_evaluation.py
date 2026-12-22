"""Isaac evaluation contracts and regressions."""

from mujoco_fixture import prepared_evaluation
import numpy as np
import pytest

from pathlib import Path
from robot_learning_workbench.data import native as n
from types import SimpleNamespace as NS


# Evaluation initial state


# Simulation evaluation


def test_isaac_close_error_still_closes_native_owner(tmp_path,monkeypatch):
    """Lifecycle unit only: no fake engine success or rollout acceptance."""
    import sys,types
    from robot_learning_workbench.engines.isaac import evaluation,env_cfg
    from robot_learning_workbench.data import native
    from robot_learning_workbench.generation import mimic
    from robot_learning_workbench import recipe
    plan=prepared_evaluation(tmp_path);plan=__import__('dataclasses').replace(plan,engine='isaac')
    monkeypatch.setattr(evaluation,'settings_for',lambda plan:{'active_object_ids':list(plan.object_order)})
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *args:{'robot_urdf':Path(__file__)})
    monkeypatch.setattr(env_cfg,'build_env_cfg',lambda *args,runtime_directory,**kwargs:runtime_directory)
    monkeypatch.setattr(evaluation,'policy_inputs',lambda *args:(None,None,None,{},None))
    monkeypatch.setattr(evaluation,'evaluation_execution',lambda *args:{'episodes':1})
    monkeypatch.setattr(evaluation,'execution_contract',lambda *args:{})
    monkeypatch.setattr(mimic,'bind_kinematics',lambda *args,**kwargs:None)
    closed=[]
    class Owner:
        def __init__(self, path, *_):
            self.root = path
            self.root.mkdir()
        def close(self):closed.append('owner')
    class Env:
        def __init__(self,*,cfg):
            self.layer=cfg/'static.usda'
            self.layer.parent.mkdir()
            self.layer.write_text('#usda 1.0')
        def reset(self):raise RuntimeError('injected setup failure')
        def close(self):
            assert self.layer.is_file()
            closed.append('env');raise RuntimeError('injected close failure')
    from robot_learning_workbench.engines import common
    monkeypatch.setattr(evaluation,'NativeRun',Owner)
    monkeypatch.setattr(native,'history',lambda root:[])
    monkeypatch.setattr(common,'history',native.history)
    monkeypatch.setitem(sys.modules,'isaaclab.envs',types.SimpleNamespace(ManagerBasedEnv=Env))
    with pytest.raises(RuntimeError,match='close failure'):evaluation.run(plan,events=lambda row:None,commands=lambda:())
    assert closed==['env','owner']
    assert not list(tmp_path.glob('isaac-evaluation-*'))

def test_isaac_vector_uses_the_urdf_bound_to_the_running_environment(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench.data.native import NativeRun
    from robot_learning_workbench.engines.isaac import evaluation,env_cfg
    from robot_learning_workbench.generation import mimic
    from robot_learning_workbench.learning import policy

    bound=tmp_path/'normalized.urdf'
    env=SimpleNamespace(num_envs=2,cfg=SimpleNamespace(workbench_inputs={'robot_urdf':bound}))
    plan=SimpleNamespace(scene=None,input_documents={'engine_config':{'robot_urdf':'raw'}})
    used=[]
    def bind(path,**_):
        used.append(path)
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *_:{'robot_urdf':tmp_path/'raw.urdf'})
    monkeypatch.setattr(mimic,'bind_kinematics',bind)
    monkeypatch.setattr(policy,'fork_policy_bundle',lambda bundle:bundle)
    monkeypatch.setattr(evaluation,'initial_state',lambda *_:{})
    with NativeRun(tmp_path/'vector',{'stage':'simulation_evaluation','seed':3}) as owner:
        evaluation.rollout_vector(plan,owner,env,SimpleNamespace(model_sha256='model'),(),
                                  {'episodes':0},events=lambda _:None,commands=lambda:())
    assert used==[bound,bound]


def test_eval_heatmap_uses_scene_relative_initial_pose_without_second_origin_subtraction(tmp_path):
    from robot_learning_workbench.data.placement_coverage import read_eval_starts
    from robot_learning_workbench.data.recording import add_initial
    from scene_contract.package import SceneIdentity
    from dataclasses import asdict
    from checkpoint_fixture import episode

    identity = SceneIdentity('project', 'revision')
    world_from_paper = [[0., -1., 0., .2], [1., 0., 0., .3], [0., 0., 1., 0.], [0., 0., 0., 1.]]
    scene = NS(identity=identity, scene={'objects': {'cube': {}}, 'frames': {
        'world': {'parent': None, 'state': 'reference', 'T_parent_from_frame': np.eye(4).tolist()},
        'paper': {'parent': 'world', 'state': 'reference', 'T_parent_from_frame': world_from_paper}}})
    execution = {'stage': 'simulation_evaluation', 'engine': 'isaac', 'seed': 42, 'scene_identity': asdict(identity)}
    with n.NativeRun(tmp_path / 'eval', execution) as run:
        segment = run.segment('evaluation-1')
        claim = run.claim_attempt(segment)
        record = episode()
        add_initial(record, {'rigid_object': {'cube': {'root_pose': [[.18, .31, .01, 1., 0., 0., 0.]]}}})
        segment.write_episode(record, episode_id='one', metadata={
            'initial_frame': 'scene_world', 'engine_env_origin': [5., 10., 0.],
            'success': False, 'failure_reason': 'drop_failure'})
        segment.record_attempt(claim, status='failure', episode_id='one')
        segment.commit()
    starts = read_eval_starts(run.root, scene, object_id='cube', frame='paper')
    np.testing.assert_allclose(starts['rows'][0]['xy_m'], [.01, .02])
    assert starts['rows'][0]['outcome'] == 'drop_failure'
