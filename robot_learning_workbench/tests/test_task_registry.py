"""Task registry contracts and regressions."""

import importlib
import pytest
import sys

from dataclasses import asdict
from robot_learning_workbench import recipe
from robot_learning_workbench.data import native
from robot_learning_workbench.tasks.registry import (
    load_registry,
    read_module_names,
    resolve,
    TaskError,
    validate_params,
)
from checkpoint_fixture import episode, execution
from authoring_fixture import (
    annotation_doc,
    recipe_preparation_registry as registry,
    scene as task_objects_scene,
)
from types import SimpleNamespace


# Isaac workflows

@pytest.mark.parametrize(
    'acceptance,marks,manual_events,expected',
    [
        ('pick_place.annotation', [1], {}, {'grasp': 1, 'place': 3}),
        ('custom.accept', [], {'contact': 2}, {'contact': 2}),
        ('custom.accept', [], {'contact': 3}, None),
    ],
)
def test_shared_annotation_retains_manual_boundary_schema(acceptance, marks, manual_events, expected):
    from types import SimpleNamespace as NS

    import torch

    from robot_learning_workbench.engines.common import finish_annotation

    native = episode(4)
    native.success = False
    native.data['obs']['events'] = {'place': torch.zeros((4, 1), dtype=torch.uint8)}
    native.data['obs']['datagen_info'] = {'subtask_term_signals': {}}
    plan = NS(effective_settings={'execution': {'mode': 'manual'}},
              function_bindings={'acceptance': NS(name=acceptance)})
    report = {}
    accepted = finish_annotation(plan, native, frames=4,
                                 controls={'marks': marks, 'event_marks': manual_events},
                                 passed=True, report=report)
    assert accepted == native.success == (expected is not None)
    assert report['physical_replay_passed'] is True
    assert report['status'] == ('success' if accepted else 'failure')
    if expected is None:
        assert 'annotation' not in report
    else:
        assert report['annotation'] == {**expected, 'method': 'manual', 'acceptance_function': acceptance}
        for name in expected.keys() - {'place'}:
            event = native.data['obs']['events'][name]
            assert event.dtype == torch.uint8
            assert torch.equal(event, native.data['obs']['datagen_info']['subtask_term_signals'][name])


# Task objects

def test_annotation_inherits_recorded_task_objects(tmp_path,task_objects_scene):
    with native.NativeRun(tmp_path/'data',dict(stage='source',scene_identity=asdict(task_objects_scene.identity),active_objects=['cube_red','cube_blue'],task_objects=['cube_blue'])):pass
    plan=recipe.prepare_recipe(annotation_doc(tmp_path),scene=task_objects_scene,tasks=registry())
    assert list(plan.effective_settings['task_objects'])==['cube_blue']

def test_initial_distribution_uses_episode_start_even_when_training_range_is_trimmed(tmp_path):
    import numpy as np,torch
    from robot_learning_workbench.data.curation import save_curation
    from robot_learning_workbench.data.quality import motion_quality
    settings=execution('source');settings.update(task_objects=['cube_blue'])
    settings['recording'].update(units='m_rad_s',pose_frame='robot_base')
    with native.NativeRun(tmp_path/'data',settings)as run:
        segment=run.segment('one');e=episode(6);poses=np.tile(np.eye(4),(6,1,1));poses[:,0,3]=np.arange(6)*.01
        e.data['obs']['datagen_info']={'object_pose':{'cube_blue':torch.from_numpy(poses)}}
        segment.write_episode(e,episode_id='e');segment.commit()
    selected=save_curation(tmp_path/'trim.json',run.root,frame_ranges={'e':(3,6)})
    assert motion_quality(selected)['e']['initial_objects']['cube_blue']==[0.,0.,0.]

def test_annotation_uses_recorded_instances_even_with_an_engine_template(tmp_path):
    from robot_learning_workbench.data.recording import replay_settings
    from robot_learning_workbench.robot.calibration import JOINTS
    settings=execution('source');settings.update(active_objects=['blue'])
    settings['recording'].update(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30,resolution=[640,480])
    with native.NativeRun(tmp_path/'source',settings):pass
    catalog=native.load_catalog(tmp_path/'source')
    template={'active_object_ids':['red','blue','green'],'initial_joint_rad':[0.]*6}
    for engine in('mujoco','isaac'):
        plan=SimpleNamespace(scene_identity=settings['scene_identity'],engine=engine,input_documents={'engine_config':template})
        resolved=replay_settings(plan,catalog)
        assert resolved['active_object_ids']==['blue']
        assert template['active_object_ids']==['red','blue','green']


# Task registry

def test_module_list_is_data_only_and_preserves_order(tmp_path):
    path=tmp_path/"task_modules.yaml"
    path.write_text("# Explicit order\nmodules:\n  - robot_learning_workbench.tasks.pick_place\n  - robot_learning_workbench.tasks.placement\n")
    assert read_module_names(path)==("robot_learning_workbench.tasks.pick_place","robot_learning_workbench.tasks.placement")
    path.write_text("modules: [unlisted_task]\n")
    with pytest.raises(TaskError):
        read_module_names(path)
    assert 'unlisted_task' not in sys.modules

def test_empty_explicit_list_is_valid(tmp_path):
    path=tmp_path/"task_modules.yaml";path.write_text("modules: []\n")
    assert read_module_names(path)==()

@pytest.mark.parametrize("text",["modules: [a, a]", "modules: a", "modules: [true]", "modules: [../a.py]",
    "modules: ['a:b']", "modules: ['a..b']", "modules: [a]\nmodules: [b]", "modules: []\nextra: true",
    "modules: [!!python/object/apply:os.system ['echo forbidden']]", "modules: &x [*x]", "[]", "{}", "modules: [class]"])
def test_invalid_module_lists_are_rejected_without_import(tmp_path,text):
    path=tmp_path/"task_modules.yaml";path.write_text(text)
    with pytest.raises(TaskError) as raised:read_module_names(path)
    assert raised.value.code=="TASK_MODULES_INVALID"
    assert raised.value.effect=="not_started"
    assert raised.value.issues[0].field

def test_untrusted_builtin_location_is_rejected_before_import(monkeypatch, tmp_path):
    name = 'robot_learning_workbench.tasks.pick_place'
    original = importlib.import_module
    def guarded_import(module):
        if module == name:
            pytest.fail('module executed before location check')
        return original(module)
    monkeypatch.setattr(importlib.util, 'find_spec', lambda _:SimpleNamespace(origin=str(tmp_path/'pick_place.py')))
    monkeypatch.setattr(importlib, 'import_module', guarded_import)
    with pytest.raises(TaskError, match='위치'):
        load_registry((name,))


def test_module_list_read_errors_are_structured(tmp_path):
    with pytest.raises(TaskError):read_module_names(tmp_path/"missing.yaml")

MODULE = '''from dataclasses import dataclass
from robot_learning_workbench.tasks.registry import FunctionSpec
@dataclass(frozen=True)
class Params:
    threshold: float = 0.03
def check(sample, *, params):
    raise AssertionError("registration must not execute predicates")
def create(*, params, episode):
    raise AssertionError("registration must not instantiate trackers")
FUNCTIONS = {
    "test.check": FunctionSpec(kind="predicate", stages={"annotation"}, engines={"mujoco"}, params_type=Params, callable=check),
    "test.tracker": FunctionSpec(kind="tracker", stages={"annotation"}, engines={"independent"}, params_type=Params, callable=create),
}
'''

@pytest.fixture
def task_module(tmp_path, monkeypatch):
    import uuid
    name="t01_"+uuid.uuid4().hex
    monkeypatch.syspath_prepend(str(tmp_path))
    def write(body=MODULE):
        (tmp_path/(name+".py")).write_text(body)
        importlib.invalidate_caches()
        return name
    yield write
    sys.modules.pop(name,None)

def test_explicit_registration_keeps_plain_callable_without_running_it(task_module,tmp_path):
    name=task_module()
    path=tmp_path/"task_modules.yaml";path.write_text(f"modules: [{name}]\n")
    with pytest.raises(TaskError):
        read_module_names(path)
    registry=load_registry((name,))
    spec=resolve(registry,"test.check",kind="predicate",stage="annotation",engine="mujoco")
    assert spec.callable is sys.modules[name].check
    assert registry.modules==(name,)
    assert resolve(registry,"test.tracker",kind="tracker",stage="annotation",engine=None).callable is sys.modules[name].create
    with pytest.raises(TypeError):registry.functions["extra"]=spec
    with pytest.raises(AttributeError):spec.engines.add("isaac")

@pytest.mark.parametrize("change",[
    'kind="bad"', 'stages={"train"}', 'engines={"unknown"}',
    'engines={"independent", "mujoco"}', 'contract_version=True', 'contract_version=2',
    'params_type=dict', 'requires=("eval(x)",)', 'bindings={"datagen": {"phase": "post_step"}}',
    'bindings={"annotation": {"phase": "bad"}}',
])
def test_invalid_declarations(task_module,change):
    body=MODULE.replace('kind="predicate", stages={"annotation"}, engines={"mujoco"}, params_type=Params, callable=check',
        'kind="predicate", stages={"annotation"}, engines={"mujoco"}, params_type=Params, callable=check, '+change)
    # Replace a keyword rather than creating a Python syntax error.
    key=change.split('=')[0]
    original={'kind':'kind="predicate", ', 'stages':'stages={"annotation"}, ', 'engines':'engines={"mujoco"}, ', 'params_type':'params_type=Params, '}.get(key)
    if original:body=body.replace(original,'',1)
    with pytest.raises(TaskError) as raised:load_registry((task_module(body),))
    assert raised.value.code=="TASK_DECLARATION_INVALID"

@pytest.mark.parametrize("body",[
    MODULE.replace('"test.check"','"bad/name"'),
    MODULE.replace('FUNCTIONS = {','DECLARATIONS = {'),
    MODULE.replace('def check(sample, *, params):','def check(sample, params):'),
    MODULE.replace('def check(sample, *, params):','async def check(sample, *, params):'),
    MODULE.replace('def check(sample, *, params):','def check(sample, *, params, extra):'),
    MODULE.replace('def create(*, params, episode):','def create(params, episode):'),
    MODULE.replace('callable=check','callable="some.module:check"'),
])
def test_bad_names_missing_declaration_and_callable_contract(task_module,body):
    with pytest.raises(TaskError):load_registry((task_module(body),))

def test_duplicate_modules_names_and_import_failures(task_module):
    name=task_module()
    with pytest.raises(TaskError):load_registry((name,name))
    with pytest.raises(TaskError) as raised:load_registry((name,"t01_missing_module"))
    assert raised.value.__cause__ is not None
    with pytest.raises(TaskError):load_registry([name])

@pytest.mark.parametrize("name,kind,stage,engine,code",[
    ("missing","predicate","annotation","mujoco","TASK_UNKNOWN"),
    ("test.check","acceptance","annotation","mujoco","TASK_UNSUPPORTED"),
    ("test.check","predicate","source","mujoco","TASK_UNSUPPORTED"),
    ("test.check","predicate","annotation","isaac","TASK_UNSUPPORTED"),
    ("test.check","predicate","annotation",None,"TASK_UNSUPPORTED"),
])
def test_resolve_refuses_fallback(task_module,name,kind,stage,engine,code):
    with pytest.raises(TaskError) as raised:resolve(load_registry((task_module(),)),name,kind=kind,stage=stage,engine=engine)
    assert raised.value.code==code

def test_only_listed_modules_imported_and_duplicate_global_names_refused(task_module,tmp_path):
    (tmp_path/"unlisted_t01.py").write_text('raise AssertionError("must not discover")')
    name=task_module()
    registry=load_registry((name,))
    assert "unlisted_t01" not in sys.modules
    (tmp_path/"duplicate_t01.py").write_text(f"from {name} import FUNCTIONS")
    try:
        with pytest.raises(TaskError):load_registry((name,"duplicate_t01"))
    finally:sys.modules.pop("duplicate_t01",None)
    assert len(registry.functions)==2

PARAM_MODULE = '''from dataclasses import dataclass, field
from typing import Literal
from robot_learning_workbench.tasks.registry import FunctionSpec
@dataclass(frozen=True)
class Bounds:
    xy: tuple[float, float]
@dataclass(frozen=True)
class Params:
    object_id: str = field(metadata={"reference": "object"})
    frame_id: str = field(metadata={"reference": "frame"})
    support_id: str = field(metadata={"reference": "support"})
    bounds: Bounds
    enabled: bool = True
    count: int = 2
    mode: Literal["fixed", "random"] = "fixed"
    optional: float | None = None
    weights: dict[str, float] = field(default_factory=dict)
    targets: list[str] = field(default_factory=list, metadata={"reference": "object"})
def check(sample, *, params):
    raise AssertionError("validation must not run predicate")
def validate_params(params, scene):
    if params.count < 1:raise ValueError("count must be positive")
FUNCTIONS={"test.refs": FunctionSpec(kind="predicate", stages={"annotation"}, engines={"independent"}, params_type=Params, callable=check)}
'''

@pytest.fixture
def scene(tmp_path):
    import json
    from scene_contract.package import load_scene
    root=tmp_path/"scene";root.mkdir()
    identity=[[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]
    data={"schema_version":1,"scene_id":"test_scene","revision":"r1","units":{"length":"m","angle":"rad","time":"s","mass":"kg"},
        "frames":{"world":{"parent":None,"T_parent_from_frame":identity,"state":"reference"}},
        "objects":{"red":{"frame_id":"world","role":"task_object"},"blue":{"frame_id":"world","role":"task_object"},"cup":{"frame_id":"world","role":"environment"}},
        "robot":{},"cameras":{},"supports":{"table":{"frame_id":"world"}},"engines":{},"validation":{},"calibration":"calibration.json","manifest":"manifest.json"}
    (root/"scene.json").write_text(json.dumps(data))
    (root/"calibration.json").write_text(json.dumps({"schema_version":1,"records":{},"evidence":{}}))
    entries=[{"path":p.name} for p in (root/"scene.json",root/"calibration.json")]
    (root/"manifest.json").write_text(json.dumps({"schema_version":1,"files":entries}))
    return load_scene(root/"scene.json")

def values():return {"object_id":"red","frame_id":"world","support_id":"table","bounds":{"xy":[0.1,0.2]}}

def parameters(registry,data,scene=None,**kwargs):
    return validate_params(registry,"test.refs",data,kind="predicate",stage="annotation",scene=scene,**kwargs)

def test_typed_params_and_real_scene_contract(task_module,scene):
    registry=load_registry((task_module(PARAM_MODULE),))
    data=values();data["targets"]=["cup"]
    result=parameters(registry,data,scene,selected_objects=("red",))
    assert result.bounds.xy==(0.1,0.2)
    assert result.enabled is True and result.count==2 and result.optional is None
    assert result.targets==["cup"]
    data["targets"].append("blue")
    assert result.targets==["cup"]
    assert scene.identity.revision=="r1"

@pytest.mark.parametrize("change",[
    {"extra":0}, {"count":True}, {"count":1.5}, {"count":0}, {"enabled":1}, {"mode":"unknown"},
    {"optional":float("nan")}, {"optional":float("inf")}, {"optional":"0.1"},
    {"bounds":{"xy":[1]}}, {"bounds":{"xy":[True,0.1]}}, {"bounds":{"xy":[1,2],"extra":1}},
    {"weights":{"x":"0.2"}}, {"weights":{1:0.2}}, {"object_id":"unknown"}, {"frame_id":"unknown"}, {"support_id":"unknown"},
    {"targets":["unknown"]}, {"targets":"red"},
])
def test_bad_params_and_scene_references(task_module,scene,change):
    registry=load_registry((task_module(PARAM_MODULE),))
    with pytest.raises(TaskError) as raised:parameters(registry,values()|change,scene)
    assert raised.value.code=="TASK_PARAMS_INVALID"
    assert raised.value.issues[0].field
    assert raised.value.effect=="not_started"

def test_missing_scene_required_param_and_selection(task_module,scene):
    registry=load_registry((task_module(PARAM_MODULE),))
    with pytest.raises(TaskError):parameters(registry,values())
    with pytest.raises(TaskError):parameters(registry,{k:v for k,v in values().items() if k!="bounds"},scene)
    with pytest.raises(TaskError) as raised:parameters(registry,values(),scene,selected_objects=("blue",))
    assert raised.value.code=="OBJECT_NOT_SELECTED"
    with pytest.raises(TaskError):parameters(registry,values(),scene,selected_objects=("unknown",))

def test_scalar_params_do_not_require_scene_and_no_task_call(task_module):
    registry=load_registry((task_module(),))
    params=validate_params(registry,"test.check",{},kind="predicate",stage="annotation",engine="mujoco")
    assert params.threshold==0.03

@pytest.mark.parametrize("body",[
    PARAM_MODULE.replace('metadata={"reference": "object"}','metadata={"reference": "bad"}',1),
    PARAM_MODULE.replace('count: int = 2','count: object = 2'),
    PARAM_MODULE.replace('count: int = 2','count: int = True'),
    PARAM_MODULE.replace('object_id: str','object_id: float',1),
])
def test_bad_parameter_schemas_rejected_at_registration(task_module,body):
    with pytest.raises(TaskError) as raised:load_registry((task_module(body),))
    assert raised.value.code=="TASK_DECLARATION_INVALID"

def test_invalid_custom_validator_result(task_module,scene):
    body=PARAM_MODULE.replace('if params.count < 1:raise ValueError("count must be positive")','return True')
    registry=load_registry((task_module(body),))
    with pytest.raises(TaskError):parameters(registry,values(),scene)

BINDING_MODULE = MODULE + '''
FUNCTIONS["test.accept"] = FunctionSpec(kind="acceptance", stages={"annotation"}, engines={"mujoco"}, params_type=Params,
    callable=lambda final, *, params: False, requires=("signals.grasp",),
    bindings={"annotation":{"phase":"episode_end", "signals":{"grasp":{"function":"test.tracker", "params":{"threshold":0.1}}}}})
'''

def test_literal_bindings_checked_and_preserved_without_runtime_scheduler(task_module):
    registry=load_registry((task_module(BINDING_MODULE),))
    spec=resolve(registry,"test.accept",kind="acceptance",stage="annotation",engine="mujoco")
    assert spec.bindings["annotation"]["signals"]["grasp"]["function"]=="test.tracker"
    with pytest.raises(TypeError):spec.bindings["annotation"]["phase"]="pre_step"

@pytest.mark.parametrize("body",[
    BINDING_MODULE.replace('"function":"test.tracker"','"function":"missing"'),
    BINDING_MODULE.replace('"function":"test.tracker"','"function":"test.check"'),
    BINDING_MODULE.replace('"threshold":0.1','"missing":0.1'),
    BINDING_MODULE.replace('"threshold":0.1','"threshold":"bad"'),
    BINDING_MODULE.replace('"threshold":0.1','"threshold":float("inf")'),
])
def test_binding_provider_and_partial_parameter_defaults(task_module,body):
    with pytest.raises(TaskError):load_registry((task_module(body),))

@pytest.mark.parametrize("change",[
    'kind=[]', 'bindings={"annotation": {"phase": []}}', 'requires=[[]]',
    'stages="annotation"', 'engines=[]', 'stages=["annotation", "annotation"]',
])
def test_malformed_declaration_values_have_structured_errors(task_module,change):
    key=change.split('=')[0]
    body=MODULE.replace('callable=check)', 'callable=check, '+change+')')
    original={'kind':'kind="predicate", ', 'stages':'stages={"annotation"}, ', 'engines':'engines={"mujoco"}, '}.get(key)
    if original:body=body.replace(original,'',1)
    with pytest.raises(TaskError) as raised:load_registry((task_module(body),))
    assert raised.value.code=="TASK_DECLARATION_INVALID"

@pytest.mark.parametrize("provider",['{"function": []}', '{"function": "test.tracker", "extra": 1}', '{"function": "test.tracker", "delayed": 1}'])
def test_malformed_binding_providers_are_structured(task_module,provider):
    body=BINDING_MODULE.replace('{"function":"test.tracker", "params":{"threshold":0.1}}',provider)
    with pytest.raises(TaskError):load_registry((task_module(body),))

def test_explicit_binding_cycles_and_post_to_pre_are_rejected(task_module):
    tail='''
FUNCTIONS["test.tracker"] = FunctionSpec(kind="tracker", stages={"annotation"}, engines={"independent"}, params_type=Params, callable=create,
    bindings={"annotation":{"phase":"post_step", "signals":{"self_ref":{"function":"test.tracker"}}}})
'''
    with pytest.raises(TaskError):load_registry((task_module(MODULE+tail),))

def test_binding_phase_requires_delayed_for_previous_post_signal(task_module):
    tracker='''
FUNCTIONS["test.tracker"] = FunctionSpec(kind="tracker", stages={"annotation"}, engines={"independent"}, params_type=Params, callable=create,
    bindings={"annotation":{"phase":"post_step"}})
'''
    pre=BINDING_MODULE.replace('"phase":"episode_end"','"phase":"pre_step"')+tracker
    with pytest.raises(TaskError):load_registry((task_module(pre),))

def test_delayed_binding_is_preserved_not_executed(task_module):
    body=BINDING_MODULE.replace('"phase":"episode_end"','"phase":"pre_step"').replace('"function":"test.tracker",','"function":"test.tracker", "delayed":True,')
    body+='''
FUNCTIONS["test.tracker"] = FunctionSpec(kind="tracker", stages={"annotation"}, engines={"independent"}, params_type=Params, callable=create,
    bindings={"annotation":{"phase":"post_step"}})
'''
    registry=load_registry((task_module(body),))
    assert registry.functions["test.accept"].bindings["annotation"]["signals"]["grasp"]["delayed"] is True

@pytest.mark.parametrize("kind,signature",[("placement","request, *, params"),("metrics","sample, *, params"),("acceptance","final, *, params")])
def test_other_plain_roles(task_module,kind,signature):
    body=MODULE.replace('kind="predicate"',f'kind="{kind}"',1).replace('sample, *, params',signature,1)
    registry=load_registry((task_module(body),))
    assert resolve(registry,"test.check",kind=kind,stage="annotation",engine="mujoco").kind==kind

def test_defaults_factory_is_not_executed_at_registration(task_module):
    body=MODULE.replace('threshold: float = 0.03','threshold: float = __import__("dataclasses").field(default_factory=lambda: float("nan"))')
    registry=load_registry((task_module(body),))
    with pytest.raises(TaskError):validate_params(registry,"test.check",{},kind="predicate",stage="annotation",engine="mujoco")

def test_import_error_keeps_original_cause(task_module):
    with pytest.raises(TaskError) as raised:load_registry((task_module('raise RuntimeError("declared module failed")'),))
    assert raised.value.code=="TASK_IMPORT_ERROR"
    assert isinstance(raised.value.__cause__,RuntimeError)

def test_optional_reference_none_does_not_require_scene(task_module):
    body=MODULE.replace('from dataclasses import dataclass','from dataclasses import dataclass, field').replace('threshold: float = 0.03','object_id: str | None = field(default=None, metadata={"reference":"object"})')
    registry=load_registry((task_module(body),))
    result=validate_params(registry,"test.check",{},kind="predicate",stage="annotation",engine="mujoco")
    assert result.object_id is None

def test_nonfinite_literal_schema_is_rejected(task_module):
    body=MODULE.replace('from dataclasses import dataclass','from typing import Literal\nfrom dataclasses import dataclass').replace('threshold: float = 0.03','threshold: Literal[float("inf")] = float("inf")')
    with pytest.raises(TaskError):load_registry((task_module(body),))

def test_non_string_resolution_arguments_are_structured(task_module):
    registry=load_registry((task_module(),))
    for arguments in ({"stage":[]},{"engine":[]},{"kind":[]}):
        args={"kind":"predicate","stage":"annotation","engine":"mujoco"}|arguments
        with pytest.raises(TaskError):resolve(registry,"test.check",**args)

def test_binding_function_reference_must_be_string(task_module):
    body=BINDING_MODULE.replace('"function":"test.tracker"','"function":{}')
    with pytest.raises(TaskError):load_registry((task_module(body),))

def test_explicit_module_params_then_direct_plain_function_call(task_module):
    body=MODULE.replace('raise AssertionError("registration must not execute predicates")','return sample["value"] < params.threshold')
    registry=load_registry((task_module(body),))
    spec=resolve(registry,"test.check",kind="predicate",stage="annotation",engine="mujoco")
    params=validate_params(registry,"test.check",{"threshold":0.1},kind="predicate",stage="annotation",engine="mujoco")
    assert spec.callable({"value":0.09},params=params) is True
    assert spec.callable({"value":0.11},params=params) is False

def test_empty_declaration_module_does_not_invent_functions(task_module):
    name=task_module('FUNCTIONS = {}\n')
    registry=load_registry((name,))
    assert not registry.functions
    assert not registry.functions

def test_changed_task_module_is_not_revalidated_from_old_import_cache(task_module):
    name = task_module()
    first = load_registry((name,))
    assert first.functions['test.check'].params_type().threshold == 0.03
    assert load_registry((name,)).functions['test.check'].callable is first.functions['test.check'].callable

    task_module(MODULE.replace('0.03', '0.08'))
    with pytest.raises(TaskError, match='restart') as exc:
        load_registry((name,))
    assert exc.value.code == 'TASK_IMPORT_ERROR'
