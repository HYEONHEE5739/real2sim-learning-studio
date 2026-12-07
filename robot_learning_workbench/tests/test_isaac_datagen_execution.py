"""Offline Isaac orchestration with real Native attempt publication."""
import sys
from types import SimpleNamespace

import pytest

from robot_learning_workbench.data.native import NativeRun, file_sha256, history, read_json
from robot_learning_workbench.engines.isaac import datagen, env_cfg, source
from robot_learning_workbench.tasks.registry import TaskError


@pytest.mark.parametrize('fatal',[True,False])
def test_vector_records_placements_and_stops_peers_on_fatal_error(tmp_path,monkeypatch,fatal):
    error = RuntimeError('injected encoder failure')
    attempts = []
    closed = []
    bound = tmp_path/'bound.urdf'
    reset_slots = []
    env = SimpleNamespace(num_envs=2, device='cpu', reset=lambda *, env_ids:reset_slots.extend(env_ids.tolist()),
                          cfg=SimpleNamespace(workbench_inputs={'robot_urdf':bound}))
    plan = SimpleNamespace(scene=None, function_bindings={})
    catalog = SimpleNamespace(execution={'model_config':{}})
    references = []

    def generate(*args, env_index, **kwargs):
        claim = args[-1]
        attempts.append(claim['attempt'])
        if fatal and claim['attempt'] == 1:
            raise error
        try:
            yield None
            return None, {}, {'status':'failure', 'category':'place_failure', 'ik_diagnostics':[]}
        finally:
            closed.append(env_index)

    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *_:{'robot_urdf':tmp_path/'raw.urdf'})
    monkeypatch.setattr(datagen.mimic,'bind_kinematics',lambda path,**_:references.append(path))
    placement = {'cube':{'applied':True}}
    def place(_, engine, *, env_index, reset_first):
        assert engine is env and not reset_first and reset_slots[-1] == env_index
        return placement
    monkeypatch.setattr(source,'reset_placements',place)
    monkeypatch.setattr(datagen,'generation_steps',generate)
    with NativeRun(tmp_path/'dataset',{'stage':'datagen','seed':7}) as owner:
        args = plan,owner,env,None,catalog,SimpleNamespace(model_sha256='bound')
        opts = {'target_successes':2,'max_attempts':3 if fatal else 2}
        if fatal:
            with pytest.raises(RuntimeError) as caught:
                datagen.run_vector(*args,opts,events=lambda _:None,commands=lambda:())
            assert caught.value is error
        else:
            result = datagen.run_vector(*args,opts,events=lambda _:None,commands=lambda:())
            assert result.attempt_summary['budget_exhausted']
        rows = history(owner.root)
    assert attempts == [1,2] and closed == ([1] if fatal else [0,1])
    assert reset_slots == [0,1]
    assert references == [bound,bound]
    assert [row['status'] for row in rows] == ['failure','failure']
    assert [row['diagnostics']['category'] for row in rows] == (
        ['execution_error','vector_execution_error'] if fatal else ['place_failure','place_failure'])
    assert rows[0]['diagnostics']['placements']==placement
    if not fatal:
        assert rows[1]['diagnostics']['placements']==placement


@pytest.mark.parametrize(('kind','expected_attempts','fresh_worker'),[
    ('random_current',2,False),
    ('random_legacy',1,True),
    ('fixed',2,False),
])
def test_single_env_placement_history_separates_candidate_failure_from_worker_scope(
    tmp_path,monkeypatch,kind,expected_attempts,fresh_worker,
):
    from robot_learning_workbench import recipe

    options = {'seed':7,'max_attempts':2,
               **({'target_successes':2} if kind == 'random_legacy' else {'num_episodes':2})}
    function = 'placement.fixed_xy' if kind == 'fixed' else 'placement.random_workspace'
    binding = recipe.FunctionBinding('objects.cube.placement',function,'placement',{},None,{},())
    plan = SimpleNamespace(output_path=tmp_path/'dataset',scene=None,resolved_inputs={},
                           effective_settings={'execution':options},
                           function_bindings={binding.role:binding})
    catalog = SimpleNamespace(identity={'dataset_id':'source'},execution={'partition':'train'},episodes=[])
    pool = SimpleNamespace(episode_ids=[],env_cfg=SimpleNamespace(subtask_configs={}))
    resets = []
    env = SimpleNamespace(num_envs=1,reset=lambda:resets.append(True),close=lambda:None)

    placements = {'cube':{'applied':True}}
    calls = []

    def reset_placements(*_, reset_first):
        assert not reset_first and len(resets) == len(calls) + 2
        calls.append('reset')
        if kind != 'fixed' and len(calls)==1:
            raise TaskError('INVALID_PLACEMENT','cube','infeasible sample')
        return placements

    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setitem(sys.modules,'isaaclab.envs',SimpleNamespace(ManagerBasedEnv=lambda **_:env))
    monkeypatch.setattr(env_cfg,'build_env_cfg',lambda *_,**__:None)
    monkeypatch.setattr(datagen,'load_inputs',lambda _:(catalog,pool,{},SimpleNamespace(identity={})))
    monkeypatch.setattr(source,'execution_contract',lambda *_:{'engine':'isaac'})
    monkeypatch.setattr(source,'reset_placements',reset_placements)
    monkeypatch.setattr(datagen,'generate_attempt',lambda *_,**__:(None,{},{
        'status':'failure','category':'place_failure','ik_diagnostics':[],
    }))
    result = datagen.run(plan,events=lambda _:None,commands=lambda:())
    rows = history(plan.output_path)
    assert len(rows) == expected_attempts
    assert len(resets) == expected_attempts + 1  # Initial engine warmup and one reset per attempt.
    assert result.attempt_summary['fresh_worker_required'] is fresh_worker
    assert read_json(plan.output_path/'run.json')['closed']
    if kind != 'fixed':
        assert rows[0]['diagnostics']['category']=='invalid_placement'
    if expected_attempts > 1:
        assert rows[-1]['diagnostics']['placements']==placements


def test_isaac_source_execution_pins_placement_bindings(tmp_path,monkeypatch):
    from robot_learning_workbench.recipe import FunctionBinding

    urdf = tmp_path/'robot.urdf'
    urdf.write_text('<robot name="fixture"/>')
    placement = FunctionBinding('objects.cube.placement','placement.fixed_xy','placement',
                                {'xy_m':[.1,.2]},None,{},())
    robot = {'joint_order':['pan','lift','elbow','pitch','roll','gripper']}
    plan = SimpleNamespace(stage='source', scene=SimpleNamespace(scene={'robot':robot,'objects':{}},calibration={}),
                           scene_identity={}, function_bindings={'objects.cube.placement':placement},
                           effective_settings={'execution':{},'task_modules_sha256':{},'code_files':{}},
                           object_order=('cube',))
    monkeypatch.setattr(source,'model_identity',lambda *_:'test-model')
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *_:{'robot_urdf':urdf})
    config = source.execution_contract(plan,{'active_object_ids':[]})
    assert config['urdf_sha256']==file_sha256(urdf)
    assert config['placements']['objects.cube.placement']['params']['xy_m']==[.1,.2]


def test_isaac_recorded_source_binds_its_running_environment_urdf(tmp_path,monkeypatch):
    from robot_learning_workbench.generation import mimic

    bound = tmp_path/'bound.urdf'
    env = SimpleNamespace(num_envs=2,cfg=SimpleNamespace(workbench_inputs={'robot_urdf':bound}))
    inputs = SimpleNamespace(execution={'model_config':{}},episodes=[None,None])
    references = []
    monkeypatch.setattr(env_cfg,'execution_inputs',lambda *_:{'robot_urdf':tmp_path/'raw.urdf'})
    monkeypatch.setattr(mimic,'bind_kinematics',lambda path,**_:references.append(path))
    monkeypatch.setattr(source,'initial_state',lambda *_:{})
    with NativeRun(tmp_path/'source',{'stage':'source'}) as owner:
        source.collect_vector(SimpleNamespace(scene=None),owner,env,SimpleNamespace(model_sha256='bound'),
                              inputs,{'episodes':0},events=lambda _:None,commands=lambda:())
    assert references==[bound,bound]
