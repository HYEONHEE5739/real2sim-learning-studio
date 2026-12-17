"""Saved declarative Recipe validation/preparation. No engine, device or training loop."""
from collections.abc import Mapping, Set
from dataclasses import dataclass, fields, is_dataclass, replace
from pathlib import Path
from types import MappingProxyType
import hashlib
import json
import math
import os
import re
import yaml


@dataclass(frozen=True)
class Issue:
    field:str
    reason:str
    source:str|None=None
    line:int|None=None


class RecipeError(ValueError):
    def __init__(self,code,field,reason,source=None,line=None):
        self.code=code;self.message=f'{field}: {reason}';self.effect='not_started'
        self.issues=(Issue(field,reason,str(source) if source else None,line),)
        super().__init__(self.message)


def _fail(field,reason,source=None,code='RECIPE_INVALID',line=None):raise RecipeError(code,field,reason,source,line)
def _freeze(v):
    if isinstance(v,Mapping):return MappingProxyType({k:_freeze(x) for k,x in v.items()})
    if isinstance(v,(list,tuple)):return tuple(_freeze(x) for x in v)
    return v

def workflow_sources(files):
    from importlib.util import find_spec
    roots=[]
    for name in ('robot_learning_workbench','real2sim_builder','scene_contract'):
        try:
            spec=find_spec(name)
        except ModuleNotFoundError as error:
            if name!='real2sim_builder' or error.name!=name:
                raise
            continue
        if spec is not None:
            roots.append(Path(spec.origin).parent)
    result={}
    for filename,digest in files.items():
        path=Path(filename).resolve()
        root=next((root for root in roots if path.is_relative_to(root)),None)
        if root is None:raise ValueError('Execution source outside installed packages: '+str(path))
        result[path.relative_to(root.parent).as_posix()]=digest
    return result


def _plain(v):
    if isinstance(v,Mapping):return {k:_plain(x) for k,x in v.items()}
    if is_dataclass(v):return {f.name:_plain(getattr(v,f.name)) for f in fields(v)}
    if isinstance(v,(list,tuple)):return [_plain(x) for x in v]
    if isinstance(v,Path):return str(v)
    return v

def _bytes(v):return json.dumps(_plain(v),sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def _sha(raw):return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class RecipeSpec:
    schema_version:int
    stage:str
    inputs:Mapping
    execution:Mapping
    output:Mapping
    engine:str|None=None
    objects:Mapping=None
    functions:Mapping=None
    input_identities:Mapping=None


TRAIN_MODEL_INPUT = MappingProxyType({'scratch': None, 'finetune': 'policy', 'resume': 'checkpoint'})
DLS_PARAMETERS = MappingProxyType(dict(position_weight=1., orientation_weight=.01, max_iterations=200,
                                       tolerance=1e-3, damping=1e-3, step_size=.3))
RESULT_INPUTS = frozenset({'policy', 'dataset', 'datasets', 'resume_dataset', 'source_dataset',
                           'checkpoint', 'artifact', 'append_dataset'})


@dataclass(frozen=True)
class RecipeDocument:
    path:Path
    raw:bytes
    sha256:str
    base_dir:Path
    spec:RecipeSpec


@dataclass(frozen=True)
class StageSpec:
    """The validation, input binding and execution contract for a Recipe stage."""

    runner: str
    required_inputs: Set[str] | tuple[str, ...]
    required_execution: Set[str] | tuple[str, ...] = ()
    optional_inputs: Set[str] = frozenset()
    optional_execution: Set[str] = frozenset()
    modes: tuple[str, ...] = ()
    function_roles: Set[str] = frozenset()
    decision_role: str | None = None
    allows_objects: bool = False
    allows_output_repo: bool = False
    scene_binding: str | None = None
    native_mode: str | None = None
    legacy_scene_engine: bool = False
    mode_runners: tuple[tuple[str, str], ...] = ()
    vector_pause: bool = False
    dataset_format: str | None = None
    append_counter: str | None = None
    sdk_calibration: str | None = None

    def __post_init__(self):
        # Keep the existing first-missing-field behavior for each key set.
        for name in ('required_inputs', 'required_execution'):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for name in ('optional_inputs', 'optional_execution', 'function_roles'):
            object.__setattr__(self, name, frozenset(getattr(self, name)))

    @property
    def checks_scene_engine(self):
        return self.native_mode == 'physics' or self.legacy_scene_engine

    @property
    def requires_engine(self):
        return self.native_mode is not None or self.legacy_scene_engine

    @property
    def hub_transfer(self):
        return 'repo_type' in self.required_execution


_LIVE_MODE_RUNNERS = (('offline', 'robot.offline.run'), ('fake_all', 'robot.teleoperation.run'))
_PHYSICS_OPTIONS = frozenset({'env_num', 'num_envs', 'headless'})

STAGE_SPECS = MappingProxyType({
    'scene_capture': StageSpec(
        'robot.scene_observation.run', {'project', 'camera_config'}, {'device_source'},
        optional_inputs={'device_profile', 'leader_device_profile', 'calibration_profile',
                         'leader_calibration_profile', 'robot_model', 'source_robot_model'},
        sdk_calibration='session',
    ),
    'sdk_calibration': StageSpec(
        'robot.sdk_calibration.run', {'device_profile'}, {'confirm_on_site'}, optional_execution={'timeout_s'},
        optional_inputs={'configuration', 'robot_model'},
    ),
    'capture_session': StageSpec(
        'robot.session.run', {'project', 'device_profile', 'calibration_profile', 'camera_config', 'robot_model'},
        {'device_source'}, optional_inputs={'source_robot_model', 'leader_device_profile', 'leader_calibration_profile'},
        optional_execution={'purpose', 'direct_sight', 'record_control'},
        sdk_calibration='session',
    ),
    'paired_session': StageSpec(
        'robot.real_sim.run',
        {'project', 'scene', 'engine_config', 'device_profile', 'calibration_profile', 'camera_config', 'robot_model'},
        {'device_source'},
        optional_inputs={'source_robot_model', 'leader_device_profile', 'leader_calibration_profile',
                         'effective_calibration', 'device_effective_calibration', 'configuration',
                         'calibration_configuration', 'p2_configuration'},
        optional_execution={'sync_mode', 'device_effective_enabled'}, native_mode='pose', sdk_calibration='session',
    ),
    'teleoperation': StageSpec(
        'robot.teleoperation.run', {'device_profile', 'calibration_profile'}, {'mode'},
        optional_inputs={'leader_device_profile', 'leader_calibration_profile', 'scene', 'camera_config'},
        optional_execution={'max_frames', 'gripper_target_rad', 'max_gripper_delta_raw'},
        modes=('fake_all', 'observe_only', 'gripper_once'), sdk_calibration='motor',
    ),
    'source': StageSpec(
        'engines.{engine}.source.run', {'scene'},
        optional_inputs={'device_profile', 'leader_calibration_profile', 'source_robot_model',
                         'engine_config', 'resume_dataset', 'source_dataset', 'calibration_configuration', 'p2_configuration'},
        optional_execution=_PHYSICS_OPTIONS | {'single_task', 'episodes', 'num_episodes', 'resume',
                                               'episode_time_s', 'reset_time_s', 'device_effective_enabled'},
        function_roles={'signals', 'metrics'}, allows_objects=True, scene_binding='source',
        native_mode='physics', append_counter='episodes', sdk_calibration='motor',
    ),
    'annotation': StageSpec(
        'engines.{engine}.annotation.run', {'dataset'}, {'mode'},
        optional_inputs={'scene', 'engine_config'}, optional_execution=_PHYSICS_OPTIONS, modes=('manual', 'auto'),
        function_roles={'signals', 'acceptance', 'metrics'}, decision_role='acceptance',
        scene_binding='registered', native_mode='physics', vector_pause=True,
        dataset_format='replay',
    ),
    'datagen': StageSpec(
        'engines.{engine}.datagen.run', {'scene', 'dataset'}, {'max_attempts', 'seed'},
        optional_inputs={'resume_dataset', 'engine_config'},
        optional_execution=_PHYSICS_OPTIONS | {'target_successes', 'num_episodes', 'resume',
                                               'max_episode_steps', 'mimic_object', 'mimic_target', 'target_feedback'},
        function_roles={'signals', 'acceptance', 'metrics'}, decision_role='acceptance',
        allows_objects=True, scene_binding='recorded', native_mode='physics', vector_pause=True,
        dataset_format='replay', append_counter='target_successes',
    ),
    'simulation_evaluation': StageSpec(
        'engines.{engine}.evaluation.run', {'scene', 'policy'}, {'episodes', 'seed'},
        optional_inputs={'engine_config', 'resume_dataset', 'policy_contract'},
        optional_execution=_PHYSICS_OPTIONS | {'timeout_s', 'task_instruction', 'inference_device', 'expert_round'},
        function_roles={'signals', 'success', 'metrics'}, decision_role='success',
        allows_objects=True, scene_binding='registered', native_mode='physics', vector_pause=True,
    ),
    'real_evaluation': StageSpec(
        'robot.live.run', {'policy', 'device_profile'},
        optional_inputs={'scene', 'camera_config', 'calibration_profile', 'capture_session', 'policy_contract',
                         'calibration_configuration', 'p2_configuration'},
        optional_execution={'strategy', 'duration_s', 'episodes', 'timeout_s', 'enable_motion', 'mode', 'task_instruction', 'max_frames',
                            'max_gripper_delta_raw', 'device_effective_enabled', 'max_joint_delta_rad',
                            'max_joint_speed_rad_s', 'inference_timeout_s', 'inference_device'},
        modes=('offline', 'observe_only', 'execute', 'gripper_once', 'fake_all'), mode_runners=_LIVE_MODE_RUNNERS,
        scene_binding='registered', sdk_calibration='motor',
    ),
    'train': StageSpec(
        'learning.train.train', {'dataset', 'training_config'}, {'mode'},
        optional_inputs={'policy', 'checkpoint'}, modes=tuple(TRAIN_MODEL_INPUT),
        dataset_format='official',
    ),
    'offline_validation': StageSpec(
        'learning.validate.evaluate', {'dataset', 'policy'}, optional_inputs={'policy_contract'},
        optional_execution={'batch_size', 'max_batches', 'inference_device'}, dataset_format='official',
    ),
    'convert': StageSpec(
        'data.lerobot.run', {'dataset'}, optional_inputs={'feature_mapping'},
        optional_execution={'task_instruction'}, dataset_format='publication',
        allows_output_repo=True,
    ),
    'merge': StageSpec(
        'data.lerobot.run', {'datasets'}, optional_execution={'task_instruction'},
        dataset_format='publication', allows_output_repo=True,
    ),
    'hub_upload': StageSpec(
        'learning.hub.run', {'artifact', 'repo_id'}, {'repo_type', 'parent_commit', 'private', 'confirm_upload'},
        optional_inputs={'revision'},
    ),
    'hub_download': StageSpec(
        'learning.hub.run', {'repo_id'}, {'repo_type'}, optional_inputs={'revision'},
    ),
    'capture': StageSpec(
        'robot.live.run', {'device_profile', 'camera_config'},
        optional_inputs={'calibration_profile', 'capture_session', 'scene', 'robot_model'},
        optional_execution={'episodes', 'mode', 'max_frames'}, modes=('offline', 'observe_only', 'live_capture'),
        mode_runners=_LIVE_MODE_RUNNERS, sdk_calibration='motor',
    ),
    'precision_calibration': StageSpec(
        'robot.live.run', {'device_profile'}, {'mode'}, optional_inputs={'calibration_profile'}, modes=('offline',),
        mode_runners=_LIVE_MODE_RUNNERS, sdk_calibration='motor',
    ),
    'real_sim': StageSpec(
        'robot.live.run', {'scene', 'device_profile'}, {'mode'},
        optional_inputs={'camera_config', 'calibration_profile', 'capture_session', 'engine_config', 'robot_model'},
        modes=('offline',), function_roles={'signals', 'metrics'}, legacy_scene_engine=True,
        mode_runners=_LIVE_MODE_RUNNERS, sdk_calibration='motor',
    ),
})


def _mapping(value,allowed,required,field,path):
    if not isinstance(value,dict):_fail(field,'expected mapping',path)
    for key in value:
        if not isinstance(key,str) or key not in allowed:_fail(field+'.'+str(key),'unknown field',path)
    for key in required:
        if key not in value:_fail(field+'.'+key,'required field',path)


def _declaration(value,field,path):
    _mapping(value,{'function','params'},{'function'},field,path)
    if not isinstance(value['function'],str) or not value['function']:_fail(field+'.function','nonempty registered name required',path)
    if not isinstance(value.get('params',{}),dict):_fail(field+'.params','expected parameter mapping',path)


_REGION_KEYS = ('label_version', 'object_id', 'frame', 'cell')


def target_feedback_regions(value):
    """Ordered region contexts, latest placement last. Original drafts have one flat context."""
    if 'regions' in value:
        return value['regions']
    ids = [origin['dataset_id'] for origin in value['evaluations']]
    return [dict(evaluation_ids=ids, **{key: value[key] for key in _REGION_KEYS})]


def _validate_target_feedback(value, field, path):
    grouped = isinstance(value, dict) and 'regions' in value
    keys = {'evaluations', 'partial'} | ({'regions'} if grouped else set(_REGION_KEYS))
    _mapping(value, keys, keys, field, path)
    origins = value['evaluations']
    if not isinstance(origins, list) or not origins or type(value['partial']) is not bool:
        _fail(field, '평가 출처 목록과 재개 이력의 완전성 표시가 필요합니다.', path)
    seen = set()
    for origin in origins:
        keys = {'dataset_id', 'metadata_sha256'}
        _mapping(origin, keys, keys, field+'.evaluations', path)
        name, sha = origin['dataset_id'], origin['metadata_sha256']
        if (not isinstance(name, str) or not name.strip() or name in seen
                or not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha)):
            _fail(field+'.evaluations', '평가별 고유 ID와 SHA-256이 필요합니다.', path)
        seen.add(name)
    regions = target_feedback_regions(value)
    if not isinstance(regions, list) or not regions:
        _fail(field, '평가 구역 목록이 필요합니다.', path)
    referenced = set()
    for region in regions:
        keys = {'evaluation_ids', *_REGION_KEYS}
        _mapping(region, keys, keys, field+'.regions', path)
        ids, cell = region['evaluation_ids'], region['cell']
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) for i in ids):
            _fail(field, '구역별 평가 ID 목록이 필요합니다.', path)
        referenced.update(ids)
        if (not isinstance(cell, list) or len(cell) != 2
                or any(type(i) is not int or i < 0 for i in [*cell, region['label_version']])
                or any(not isinstance(region[k], str) or not region[k].strip() for k in ('object_id', 'frame'))):
            _fail(field, '격자 행·열, 라벨 버전, 대상 물체와 기준 프레임을 확인하세요.', path)
    if referenced != seen:
        _fail(field, '구역별 평가 ID와 평가 출처가 일치하지 않습니다.', path)


def result_input_paths(data):
    """Include the existing output only when this Recipe consumes it as an append input."""
    paths = {k:v for k,v in data['inputs'].items() if k in RESULT_INPUTS}
    if STAGE_SPECS[data['stage']].append_counter and data['execution'].get('resume'):
        paths['append_dataset'] = data['output']['directory']
    return paths


def normalize_recipe_options(data, path=None):
    """Canonicalize a parsed copy only. The original bytes still identify the Recipe."""
    stage = data.get('stage') if isinstance(data, dict) else None
    spec = STAGE_SPECS.get(stage) if isinstance(stage, str) else None
    if not spec or not isinstance(opts := data.get('execution'), dict) or not isinstance(inputs := data.get('inputs'), dict):
        return
    if 'env_num' in spec.optional_execution and 'num_envs' in opts:
        value = opts['num_envs']
        if 'env_num' in opts and (type(value) is not int or opts['env_num'] != value):
            _fail('execution.env_num', 'env_num과 num_envs가 다릅니다. 환경 수를 하나만 지정하세요.', path)
        opts.setdefault('env_num', opts.pop('num_envs'))
    count = spec.append_counter
    if count and count in opts and 'num_episodes' in opts:
        # Cumulative and additional counts coincide only for a fresh recording.
        if (not opts.get('resume') and 'resume_dataset' not in inputs
                and type(opts[count]) is int and opts[count] == opts['num_episodes']):
            opts.pop(count)
        else:
            _fail('execution.num_episodes', f'새 회차 수 num_episodes와 누적 {count} 중 하나만 지정하세요.', path)
    if stage == 'real_evaluation':
        if opts.get('strategy') == 'base':
            for key in ('episodes', 'max_frames', 'timeout_s'):
                opts.pop(key, None)
        elif opts.get('strategy') == 'episodic':
            opts.pop('duration_s', None)
    if stage == 'datagen':
        for key, fixed in (('ik_solver', 'pinocchio_dls'), ('ik_failure_policy', 'best_effort'),
                           ('ik_parameters', DLS_PARAMETERS)):
            if key not in opts:
                continue
            value = opts[key]
            if value != fixed or (isinstance(value, dict) and any(type(v) not in (int,float) for v in value.values())):
                _fail('execution.' + key, '고정 IK 설정과 다릅니다. 이 항목을 제거하세요.', path)
            opts.pop(key)
    if spec.allows_objects and isinstance(data.get('objects'), dict):
        for obj in data['objects'].values():
            placement = obj.get('placement') if isinstance(obj, dict) else None
            if not isinstance(placement, dict) or not isinstance(params := placement.get('params'), dict):
                continue
            function = placement.get('function')
            if function in ('placement.random_xy', 'placement.contact_random_xy', 'placement.surface_random_xy'):
                params.pop('xy_m', None)
            elif function in ('placement.fixed_xy', 'placement.contact_fixed_xy', 'placement.surface_fixed_xy'):
                params.pop('bounds_m', None)


def _validate(data,path):
    required={'schema_version','stage','inputs','execution','output'}
    _mapping(data,required|{'engine','objects','functions','input_identities'},required,'recipe',path)
    if type(data['schema_version']) is not int or data['schema_version']!=1:_fail('schema_version','unsupported Schema',path,code='SCHEMA_UNSUPPORTED')
    stage=data['stage']
    if not isinstance(stage,str) or stage not in STAGE_SPECS:_fail('stage','unknown stage',path)
    stage_spec = STAGE_SPECS[stage]
    if stage_spec.requires_engine:
        if data.get('engine') not in ('isaaclab','mujoco'):_fail('engine','isaaclab or mujoco required',path)
    elif 'engine' in data:_fail('engine','not used by this stage',path)
    input_keys = stage_spec.optional_inputs.union(stage_spec.required_inputs)
    if stage_spec.scene_binding:
        input_keys |= {'scene_revision'}
    required = stage_spec.required_inputs
    if stage == 'capture_session' and isinstance(data.get('execution'), dict):
        opts = data['execution']
        if opts.get('purpose', 'capture') not in ('capture', 'manual'):
            _fail('execution.purpose', 'capture 또는 manual을 선택하세요', path)
        if opts.get('purpose') == 'manual':
            required = (set(required) - {'project'}) | {'leader_device_profile', 'leader_calibration_profile'}
            if opts.get('direct_sight') is True:
                required = required - {'camera_config'}
            elif isinstance(data.get('inputs'), dict) and 'camera_config' not in data['inputs']:
                _fail('execution.direct_sight', '카메라 없는 수동 조작에는 직접 시야 확인이 필요합니다', path)
            if opts.get('record_control'):
                _fail('execution.record_control', '제어 기록은 Capture에서 선택하세요', path)
        elif 'direct_sight' in opts:
            _fail('execution.direct_sight', '직접 시야 설정은 일반 Teleop 전용입니다', path)
    if isinstance(data['execution'], dict) and 'expert_round' in data['execution']:
        opts = data['execution']
        if stage != 'simulation_evaluation' or data.get('engine') != 'mujoco' or opts.get('env_num', opts.get('num_envs',1)) != 1:
            _fail('execution.expert_round', '전문가 교정은 MuJoCo 단일 환경 Sim 평가만 지원합니다.', path)
        if isinstance(data['inputs'], dict) and ('resume_dataset' in data['inputs'] or data['inputs'].keys() - input_keys):
            _fail('inputs', '전문가 교정은 실물 장치나 기존 실행 재개 없이 새 Sim 기록으로 시작하세요.', path)
        if 'task_instruction' not in opts:
            _fail('execution.task_instruction', '전문가 교정 데이터를 학습용으로 내보내려면 작업 문장이 필요합니다.', path)
    if isinstance(data['inputs'], dict):
        inputs = data['inputs']
        if 'calibration_configuration' in inputs and stage in ('paired_session','real_evaluation'):
            required = set(required) - {'device_profile','calibration_profile','camera_config','robot_model'}
        if stage=='real_evaluation' and 'calibration_configuration' in inputs and 'scene' not in inputs:
            _fail('inputs.scene','직접 선택한 보정본에는 실행 기준 Scene이 필요합니다.',path)
        if 'p2_configuration' in inputs and 'calibration_configuration' not in inputs:
            _fail('inputs.p2_configuration','먼저 관절 보정본을 직접 선택하세요.',path)
        if {'calibration_configuration','p2_configuration'} & inputs.keys():
            if {'configuration','effective_calibration','device_effective_calibration','source_dataset'} & inputs.keys():
                _fail('inputs','보정 선택과 이전 방식 보정 또는 기록 재생을 함께 사용할 수 없습니다.',path)
            if 'p2_configuration' in inputs and isinstance(data['execution'],dict) and data['execution'].get('device_effective_enabled') is False:
                _fail('inputs.p2_configuration','오차 보정 끄기 또는 보정본 선택 중 하나만 지정하세요.',path)
    _mapping(data['inputs'], input_keys, required, 'inputs', path)
    if stage=='paired_session'and('leader_device_profile'in data['inputs'])!=('leader_calibration_profile'in data['inputs']):_fail('inputs','Leader device and Precision profile must be selected together',path)
    for key,value in data['inputs'].items():
        if key=='scene_revision' and value in ('', None):continue
        values=value if key=='datasets' else [value]
        if not isinstance(values,list) or not values or any(not isinstance(v,str) or not v.strip() for v in values):_fail('inputs.'+key,'nonempty explicit path/ID required',path)
    _mapping(data['execution'], stage_spec.optional_execution.union(stage_spec.required_execution),
             stage_spec.required_execution, 'execution', path)
    for key,value in data['execution'].items():
        where='execution.'+key
        if key in ('direct_sight', 'record_control'):
            if type(value) is not bool:_fail(where,'true or false required',path)
        elif key=='device_source':
            if value not in('hardware','memory'):_fail(where,'explicit hardware or memory required',path)
        elif key=='inference_device':
            if not isinstance(value,str) or not re.fullmatch(r'cpu|mps|cuda(?::(?:0|[1-9][0-9]*))?',value):
                _fail(where,'expected cpu, mps, cuda or cuda:<index>',path)
        elif key in ('episodes','expert_round','target_successes','max_attempts','env_num','num_envs','num_episodes','batch_size','max_batches','max_episode_steps','max_frames','max_gripper_delta_raw'):
            if type(value) is not int or value<1:_fail(where,'positive integer required',path)
            if stage == 'offline_validation' and key == 'batch_size' and value != 1:
                _fail(where,'Sequential Policy action queue validation requires batch_size=1',path)
        elif key=='repo_type':
            if value not in ('dataset','model'):_fail(where,'dataset or model required',path)
        elif key=='parent_commit':
            if not isinstance(value,str) or len(value)!=40 or any(c not in '0123456789abcdef' for c in value):_fail(where,'resolved parent commit required',path)
        elif key=='seed':
            if type(value) is not int or not 0<=value<2**32:_fail(where,'uint32 integer required',path)
        elif key=='target_feedback':
            _validate_target_feedback(value, where, path)
        elif key in ('headless','enable_motion','resume','private','confirm_upload','confirm_on_site','device_effective_enabled'):
            if type(value) is not bool:_fail(where,'boolean required',path)
        elif key in ('timeout_s','episode_time_s','reset_time_s'):
            if type(value) not in (int,float) or not math.isfinite(value) or (value<0 if key=='reset_time_s' else value<=0):_fail(where,'finite valid seconds required',path)
        elif key in ('max_joint_delta_rad','max_joint_speed_rad_s','inference_timeout_s'):
            maximum = {'max_joint_delta_rad': .05, 'max_joint_speed_rad_s': 1.5, 'inference_timeout_s': .2}[key]
            if type(value) not in (int,float) or not 0 < value <= maximum:
                _fail(where,f'number in (0, {maximum}] required',path)
        elif key=='gripper_target_rad':
            if type(value)not in (int,float) or not math.isfinite(value):_fail(where,'explicit finite gripper target rad required',path)
        elif key in('mimic_object','mimic_target'):
            if not isinstance(value,str)or not value.strip():_fail(where,'explicit Scene object ID required',path)
        elif key in ('task_instruction','single_task'):
            if not isinstance(value,str) or not value.strip():_fail(where,'explicit language instruction required',path)
        elif key=='sync_mode':
            if value not in ('effective_joint','ee_ik'):_fail(where,'effective_joint or ee_ik required',path)
        elif key=='mode':
            if value not in stage_spec.modes:_fail(where,'unsupported stage mode',path)
    if stage == 'real_evaluation':
        opts = data['execution']
        strategy = opts.get('strategy', 'episodic')
        if strategy not in ('base', 'episodic'):
            _fail('execution.strategy', 'base 또는 episodic을 선택하세요', path)
        if strategy == 'base':
            if opts.get('mode') not in ('execute', 'observe_only'):
                _fail('execution.mode', 'Base는 observe_only 또는 execute 전용입니다', path)
            duration = opts.get('duration_s')
            if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
                _fail('execution.duration_s', 'Base 실행 시간은 양의 유한한 초 단위입니다', path)
        elif 'episodes' not in opts or 'duration_s' in opts:
            _fail('execution.episodes', '회차 평가에는 episodes가 필요하며 duration_s는 사용할 수 없습니다', path)
    if stage=='real_evaluation' and data['execution'].get('mode') in ('observe_only', 'execute'):
        execute = data['execution']['mode'] == 'execute'
        if data['execution'].get('enable_motion', False) != execute:
            _fail('execution.enable_motion','Explicit enable_motion is required only for execute',path)
        if execute and ('scene' not in data['inputs'] or ('calibration_configuration' not in data['inputs'] and not {'calibration_profile', 'camera_config'} <= data['inputs'].keys())):
            _fail('inputs','Real execution requires Scene, Follower Precision and both cameras',path)
    if stage=='scene_capture'and data['execution']['device_source']!='hardware':_fail('execution.device_source','Scene materials use real observations; use capture_session for mapped memory tests',path)
    if stage=='sdk_calibration' and ('configuration' in data['inputs']) != ('robot_model' in data['inputs']):
        _fail('inputs','Per-joint zeroing requires both configuration and robot_model',path)
    if stage=='paired_session' and 'configuration' in data['inputs']:
        if (data.get('engine')!='mujoco' or data['execution'].get('device_source')!='hardware'
                or set(data['inputs']) & {'leader_device_profile','effective_calibration','device_effective_calibration'}
                or set(data['execution']) != {'device_source'}):
            _fail('inputs','Sim / Real 오차 보정에는 보정 전 관측 전용 MuJoCo Follower가 필요합니다.',path)
    if stage=='sdk_calibration'and data['execution']['confirm_on_site']is not True:_fail('execution.confirm_on_site','Explicit on-site calibration approval required',path)
    if count := stage_spec.append_counter:
        opts = data['execution']
        if 'num_episodes' not in opts and count not in opts:_fail('execution.num_episodes','새로 생성할 회차 수를 지정하세요.',path)
        if opts.get('resume') and ('num_episodes' not in opts or 'resume_dataset' in data['inputs']):_fail('execution.resume','같은 폴더 재개는 새 회차 수 num_episodes를 지정하고 별도 입력 resume_dataset을 제거하세요.',path)
    if stage=='source' and {'device_profile','source_dataset'}<=data['inputs'].keys():_fail('inputs','Leader input and recorded Source input cannot be combined',path)
    _mapping(data['output'],{'directory'}|({'repo_id'} if stage_spec.allows_output_repo else set()),{'directory'},'output',path)
    if any(not isinstance(v,str) or not v.strip() for v in data['output'].values()):_fail('output','nonempty paths/IDs required',path)
    identities = data.get('input_identities', {})
    paths = result_input_paths(data)
    _mapping(identities, paths, set(), 'input_identities', path)
    for key, identity in identities.items():
        pins = identity if key == 'datasets' else [identity]
        field = 'input_identities.' + key
        if not isinstance(pins, list) or len(pins) != (len(paths[key]) if key == 'datasets' else 1):
            _fail(field, 'one identity per input required', path)
        for pin in pins:
            _mapping(pin, {'generation', 'dataset_id', 'sha256'}, {'sha256'}, field, path)
            if (not all(isinstance(v, str) and v for v in pin.values())
                    or not re.fullmatch('[0-9a-f]{64}', pin['sha256'])):
                _fail(field, 'invalid input identity', path)
    objects=data.get('objects',{})
    if stage_spec.allows_objects:
        if not isinstance(objects,dict):_fail('objects','explicit creation list required',path)
        for name,value in objects.items():
            if not isinstance(name,str) or not name:_fail('objects','nonempty Object ID required',path)
            _mapping(value,{'placement','task_object'},{'placement'},'objects.'+name,path);_declaration(value['placement'],'objects.'+name+'.placement',path)
            if 'task_object'in value and type(value['task_object'])is not bool:_fail('objects.'+name+'.task_object','true or false required',path)
    elif 'objects' in data:_fail('objects','not used; Annotation restores recorded initial state',path)
    if 'functions' in data and not stage_spec.function_roles:_fail('functions','not used by this stage',path)
    functions=data.get('functions',{})
    _mapping(functions,stage_spec.function_roles,set(),'functions',path)
    for role,value in functions.items():
        if role=='signals':
            if not isinstance(value,dict):_fail('functions.signals','named declarations required',path)
            for signal,decl in value.items():
                if not isinstance(signal,str) or not signal.isidentifier():_fail('functions.signals','signal identifier required',path)
                _declaration(decl,'functions.signals.'+signal,path)
        else:_declaration(value,'functions.'+role,path)
    needed = stage_spec.decision_role
    if needed and needed not in functions:_fail('functions.'+needed,'explicit stage decision required',path)
    return RecipeSpec(1,stage,_freeze(data['inputs']),_freeze(data['execution']),_freeze(data['output']),data.get('engine'),_freeze(objects),_freeze(functions),_freeze(identities))


def read_recipe(path,*,expected_stage=None):
    path=Path(path).resolve()
    try:raw=path.read_bytes()
    except FileNotFoundError as exc:raise RecipeError('INPUT_MISSING','recipe',f'Recipe 파일 누락 · {path}',path) from exc
    except OSError as exc:raise RecipeError('RECIPE_INVALID','path',str(exc),path) from exc
    return _parse_recipe(path,raw,expected_stage)


def _parse_recipe(path,raw,expected_stage=None):
    class Loader(yaml.SafeLoader):pass
    def mapping(loader,node):
        result={}
        for key_node,value_node in node.value:
            key=loader.construct_object(key_node,deep=True)
            if not isinstance(key,str) or key in result:_fail(str(key),'duplicate/non-string YAML key',path,line=key_node.start_mark.line+1)
            result[key]=loader.construct_object(value_node,deep=True)
        return result
    Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,mapping)
    try:
        if any(isinstance(t,(yaml.tokens.AliasToken,yaml.tokens.AnchorToken)) for t in yaml.scan(raw)):_fail('yaml','anchors/aliases are unsupported',path)
        data=yaml.load(raw,Loader=Loader)
        normalize_recipe_options(data, path)
        def check(value,field='recipe'):
            if isinstance(value,dict):
                for key,v in value.items():
                    if isinstance(data,dict) and data.get('stage')=='datagen' and key in ('ik_solver','ik_failure_policy','ik_parameters','ik_identity','ik_configuration','ik_policy_configuration'):_fail(field+'.'+key,'IK is fixed by the system',path)
                    check(v,field+'.'+key)
            elif isinstance(value,list):
                for i,v in enumerate(value):check(v,f'{field}[{i}]')
            elif value is not None and type(value) not in (str,int,float,bool):_fail(field,'only JSON scalar/list/mapping values allowed',path)
            elif type(value) is float and not math.isfinite(value):_fail(field,'nonfinite value',path)
        check(data);spec=_validate(data,path)
        if expected_stage is not None and spec.stage!=expected_stage:_fail('stage','different UI/CLI stage',path)
        return RecipeDocument(path,raw,_sha(raw),path.parent,spec)
    except yaml.YAMLError as exc:
        mark=getattr(exc,'problem_mark',None)
        raise RecipeError('RECIPE_INVALID','yaml',str(exc),path,mark.line+1 if mark else None) from exc


@dataclass(frozen=True)
class FunctionBinding:
    role:str
    name:str
    kind:str
    params:object
    phase:str|None
    request_fields:Mapping
    requires:tuple


@dataclass(frozen=True)
class PreparedRun:
    recipe_sha256:str
    stage:str
    engine:str|None
    resolved_inputs:Mapping
    scene_identity:Mapping|None
    object_order:tuple
    function_bindings:Mapping
    effective_settings:Mapping
    code_identity:str
    output_path:Path
    pending_checks:tuple
    input_documents:Mapping
    scene:object=None
    tasks:object=None

    @property
    def sha256(self):return _sha(_bytes(self.summary()))

    def summary(self):
        return {k:_plain(getattr(self,k)) for k in ('recipe_sha256','stage','engine','resolved_inputs','scene_identity','object_order','function_bindings','effective_settings','code_identity','output_path','pending_checks')}


def _resolve(doc,value):
    path=(doc.base_dir / Path(value)).resolve()
    if any(parent.name=='exports' and parent.parts[-4:-2]==('scratch','agent') for parent in path.parents):
        from real2sim_builder.files import relocated_export_path
        return relocated_export_path(path).resolve()
    return path


def policy_model_path(path: Path|str) -> Path:
    """Resolve input layout only; official loading and integrity belong to policy.py."""
    root=Path(path).resolve()
    if (root/'workbench-checkpoint.json').is_file():return root/'pretrained_model'
    if (root/'config.json').is_file():return root
    if (root/'pretrained_model/config.json').is_file():return root/'pretrained_model'
    raise RecipeError('INPUT_INVALID','inputs.policy','Select an official Model folder with config.json, model.safetensors and processors, a Workbench checkpoint root with workbench-checkpoint.json/pretrained_model/, or its pretrained_model/ folder. Training Resume also requires training_state/.')


def _artifact(path):
    from .data.native import file_sha256
    if not path.exists():_fail('inputs',f'missing {path}',code='INPUT_MISSING')
    entries={}
    paths=[path] if path.is_file() else sorted(path.rglob('*'))
    for file in paths:
        if file.is_symlink() and not file.is_file():_fail('inputs',f'directory/broken symlink requires explicit resolution: {file}',code='INPUT_INVALID')
        if file.is_file():entries[file.name if path.is_file() else file.relative_to(path).as_posix()]=file_sha256(file)
    return {'path':str(path),'kind':'file' if path.is_file() else 'directory','identity':_sha(_bytes(entries)),'files':entries}


def _scene_project_binding(project, revision, *, source):
    path = project.root / 'project.yaml'
    if not revision:
        return {**_artifact(path), 'root': str(project.root), 'name': project.info['name']}
    from .scene_preparation import scene_registration
    record = scene_registration(project, revision)
    binding = {'id': project.info['id'], 'name': project.info['name'], 'registration': record}
    if source:
        binding['device_configuration'] = project.info.get('device_configuration')
    return {'path': str(path), 'kind': 'scene_project_registration', 'identity': _sha(_bytes(binding)),
            'root': str(project.root), 'name': project.info['name'], 'revision': revision, 'source': source}


def _official_dataset(path):
    """Pin small official metadata and file sizes, sharing immutable bulk bytes."""
    from .data.native import file_sha256,load_catalog
    try:
        load_catalog(path)
    except ValueError as error:
        if getattr(error, 'code', None) in ('DATA_MISSING', 'DATA_PARTIAL'):
            raise RecipeError('INPUT_MISSING', 'inputs.dataset', str(error)) from error
        raise
    files={p.relative_to(path).as_posix():file_sha256(p) for p in (path/'meta').rglob('*') if p.is_file()}
    if (path/'workbench.json').is_file():files['workbench.json']=file_sha256(path/'workbench.json')
    sizes={p.relative_to(path).as_posix():p.stat().st_size for name in ('data','videos') for p in (path/name).rglob('*') if p.is_file()}
    return {'path':str(path),'kind':'lerobot_dataset','identity':_sha(_bytes({'metadata':files,'sizes':sizes})),'files':files,'bulk_sizes':sizes}


def _json_input(path):
    from .data.native import decode_json
    raw=path.read_bytes();data=decode_json(raw)
    if not isinstance(data,dict):_fail('inputs',f'{path} must contain a JSON object')
    return data,_sha(raw)


def _bind(tasks,scene,stage,engine,selected,role,decl,*,params_extra=None,request_fields=None):
    from .tasks.registry import resolve,validate_params
    kind='tracker' if role.startswith('signals.') else 'placement' if role.startswith('objects.') else 'predicate' if role=='success' else role
    spec=resolve(tasks,decl['function'],kind=kind,stage=stage,engine=engine)
    names={f.name for f in fields(spec.params_type)}
    values={**{k:v for k,v in (params_extra or {}).items() if k in names},**_plain(decl.get('params',{}))}
    params=validate_params(tasks,decl['function'],values,kind=kind,stage=stage,engine=engine,scene=scene,selected_objects=selected)
    default_phase='episode_start' if kind=='placement' else 'episode_end' if kind=='acceptance' else 'pre_step' if kind=='metrics' and stage!='simulation_evaluation' else 'post_step'
    return FunctionBinding(role,decl['function'],kind,params,spec.bindings.get(stage,{}).get('phase',default_phase),_freeze(request_fields or {}),spec.requires)


def _function_bindings(doc,scene,tasks,selected,engine):
    result={};spec=doc.spec
    if (spec.objects or spec.functions) and tasks is None:_fail('functions','explicit Task registry required',doc.path)
    for name,obj in spec.objects.items():
        decl=_plain(obj['placement']);values=decl.setdefault('params',{});request={}
        if values.get('object',name)!=name:_fail('objects.'+name,'parameter object differs from creation ID',doc.path)
        for key,length in (('xy_m',2),('orientation',3)):
            if key not in values:continue
            value=values.pop(key)
            if not isinstance(value,list) or len(value)!=length:_fail('objects.'+name+'.'+key,'invalid request shape',doc.path)
            if key=='xy_m' and any(type(v) not in (int,float) or not math.isfinite(v) for v in value):_fail('objects.'+name+'.xy_m','finite XY metres required',doc.path)
            if key=='orientation':
                import numpy as np
                from scene_contract.transforms import validate_transform
                raw=np.asarray(value)
                if raw.shape!=(3,3) or raw.dtype.kind not in 'fiu':_fail('objects.'+name+'.orientation','numeric rotation matrix required; bool is not an angle/rotation value',doc.path)
                matrix=np.eye(4)
                try:matrix[:3,:3]=raw;validate_transform(matrix)
                except (ValueError,TypeError) as exc:raise RecipeError('RECIPE_INVALID','objects.'+name+'.orientation',str(exc),doc.path) from exc
            request[key]=value
        if values.get('rules')=='collision_contact' and decl['function'] in ('placement.fixed_xy','placement.random_xy'):
            decl['function']=decl['function'].replace('placement.', 'placement.surface_', 1)
        if 'yaw_rad' in values:
            from .tasks.placement import XY_FUNCTIONS, yaw_matrix
            if decl['function'] in XY_FUNCTIONS:
                field='objects.'+name+'.yaw_rad'
                if 'orientation' in request:_fail(field,'Specify yaw_rad or orientation, not both',doc.path)
                try:request['orientation']=yaw_matrix(values.pop('yaw_rad')).tolist()
                except ValueError as error:raise RecipeError('RECIPE_INVALID',field,str(error),doc.path) from error
        if decl['function'] in ('placement.fixed_xy','placement.contact_fixed_xy','placement.surface_fixed_xy') and 'xy_m' not in request:_fail('objects.'+name+'.xy_m','Fixed XY requires explicit position',doc.path)
        if decl['function']=='placement.surface_fixed_xy' and 'bounds_m' in values:_fail('objects.'+name+'.bounds_m','Bounds are only used for random placement',doc.path)
        role='objects.'+name+'.placement';result[role]=_bind(tasks,scene,spec.stage,engine,selected,role,decl,params_extra={'object':name},request_fields=request)
        if decl['function'] in ('placement.surface_fixed_xy','placement.surface_random_xy'):
            from .tasks.placement import PlacementRequest, contact_fixed_xy, placement_region
            params=result[role].params
            if 'xy_m' in request and decl['function']=='placement.surface_random_xy':
                _fail('objects.'+name+'.xy_m','Random placement takes bounds, not a fixed position',doc.path)
            if decl['function']=='placement.surface_fixed_xy':
                contact_fixed_xy(PlacementRequest(name,params.frame,params.support,rules_id=params.rules,**request),params=params)
            else:
                rotation=request.get('orientation',params._context['object_pose'][:3,:3])
                placement_region(params._context,rotation,params)
    for role,decl in spec.functions.items():
        if role=='signals':
            for name,provider in decl.items():
                key='signals.'+name;result[key]=_bind(tasks,scene,spec.stage,engine,selected,key,provider)
        else:result[role]=_bind(tasks,scene,spec.stage,engine,selected,role,decl)
    # Resolve declared signal providers only. No generic DAG scheduler or phase execution.
    queue=list(result.values())
    while queue:
        binding=queue.pop(0);declaration=tasks.functions[binding.name].bindings.get(spec.stage,{})
        for signal,provider in declaration.get('signals',{}).items():
            key='signals.'+signal;provider_spec=tasks.functions[provider['function']]
            available=_plain(binding.params);names={f.name for f in fields(provider_spec.params_type)}
            values={k:v for k,v in available.items() if k in names};values.update(_plain(provider.get('params',{})))
            candidate=_bind(tasks,scene,spec.stage,engine,selected,key,{'function':provider['function'],'params':values})
            if key in result:
                if result[key].name!=candidate.name or _bytes(result[key].params)!=_bytes(candidate.params):_fail('functions.'+key,'conflicting tracker parameters',doc.path)
            else:result[key]=candidate;queue.append(candidate)
        for required in binding.requires:
            if required.startswith('signals.') and required not in result and required.split('.',1)[1] not in declaration.get('signals',{}):
                _fail('functions.'+binding.role,'missing explicit signal provider '+required,doc.path)
    return _freeze(result)


def prepare_recipe(doc,*,scene=None,tasks=None,inputs=None):
    if doc.spec.engine == 'isaaclab' and (root := os.environ.get('ISAACLAB_ROOT')):
        if not (Path(root) / 'source/isaaclab').is_dir():
            _fail('engine', f'ISAACLAB_ROOT/source/isaaclab 경로를 확인하세요. 현재 설정 {root}', doc.path)
    from .data.native import load_catalog
    from .recipe_inputs import resolve_recipe_inputs, result_generation

    spec, scene, dataset, resolved, documents = resolve_recipe_inputs(doc, scene, inputs or {})
    stage_spec = STAGE_SPECS[spec.stage]
    expected=None
    if dataset is not None and stage_spec.dataset_format == 'replay':
        if any(e.start!=0 or (e.stop is not None and e.stop!=e.num_frames) for e in dataset.episodes):_fail('inputs.dataset','trimmed training view has no measured initial state at its new first frame',doc.path,code='REPLAY_INITIAL_UNAVAILABLE')
        expected=dataset.execution.get('scene_identity')
        if not expected:_fail('inputs.dataset','recorded Scene identity missing; validated migration required',doc.path,code='SCENE_REVISION_MISSING')
        if scene is None:_fail('inputs.scene','exact recorded Scene package location required',doc.path,code='SCENE_REVISION_MISSING')
        if _plain(scene.identity)!=_plain(expected):_fail('inputs.scene','recorded Revision/hash mismatch',doc.path,code='SCENE_INTEGRITY_MISMATCH')
    engine='isaac' if spec.engine=='isaaclab' else spec.engine
    if stage_spec.checks_scene_engine:
        if scene is None:_fail('inputs.scene','Scene package required',doc.path)
        if engine not in scene.scene['engines']:_fail('engine','Scene has no declared engine entry',doc.path,code='SCENE_ENGINE_UNSUPPORTED')
    order=tuple(spec.objects)
    if scene is not None:
        for name in order:
            if name not in scene.scene['objects'] or scene.scene['objects'][name].get('role')!='task_object':_fail('objects.'+name,'unknown/non-task object',doc.path)
    selected=order if order else tuple(dataset.execution.get('active_objects',())) if dataset else ()
    if dataset is not None and spec.stage=='datagen' and not selected:_fail('inputs.dataset','Object-relative Mimic needs a recorded moving object selection',doc.path)
    bindings=_function_bindings(doc,scene,tasks,selected,engine)
    if feedback := spec.execution.get('target_feedback'):
        current = target_feedback_regions(feedback)[-1]
        placement = bindings.get(f"objects.{current['object_id']}.placement")
        if (dataset.execution.get('stage') != 'annotation' or placement is None
                or placement.name != 'placement.surface_random_xy'
                or placement.params.frame != current['frame'] or placement.params.bounds_m is None):
            _fail('execution.target_feedback', '검증된 Annotation과 같은 물체·프레임의 Random Area가 필요합니다.', doc.path)
    output=_resolve(doc,spec.output['directory'])
    if spec.stage=='train':
        config=documents['training_config']
        if bool(config.get('resume',False))!=(spec.execution['mode']=='resume'):_fail('inputs.training_config.resume','differs from saved mode',doc.path,code='INPUT_CONFLICT')
        if spec.execution['mode']=='finetune' and 'policy' not in resolved:_fail('inputs.policy','Fine-tuning requires an explicit local Policy',doc.path)
        if spec.execution['mode']=='resume' and 'checkpoint' not in resolved:_fail('inputs.checkpoint','explicit closed local checkpoint required',doc.path,code='RESUME_INCOMPATIBLE')
        if config.get('output_dir') is not None:
            declared=config['output_dir']
            if not isinstance(declared,str) or not Path(declared).is_absolute() or Path(declared).resolve()!=output:_fail('inputs.training_config.output_dir','explicit absolute official output must match Recipe; no silent override',doc.path,code='INPUT_CONFLICT')
        declared_dataset=config.get('dataset',{})
        if isinstance(declared_dataset,Mapping) and declared_dataset.get('root') is not None:
            root=declared_dataset['root']
            if not isinstance(root,str) or not Path(root).is_absolute() or Path(root).resolve()!=Path(resolved['dataset']['path']):_fail('inputs.training_config.dataset.root','official Dataset root differs from Recipe',doc.path,code='INPUT_CONFLICT')
    appending=stage_spec.append_counter is not None and spec.execution.get('resume',False)
    if appending:
        previous=load_catalog(output)
        if previous.kind!='native' or previous.execution.get('stage')!=spec.stage or previous.execution.get('engine')!=engine:_fail('output.directory','Matching native stage/engine required for append',doc.path,code='RESUME_INCOMPATIBLE')
        generation = result_generation(doc, 'append_dataset', output)
        resolved['append_dataset']=_freeze({'kind':'native_dataset','path':str(output),'identity':_plain(previous.identity), **generation})
    elif output.exists():
        reason=f'출력 폴더가 이미 존재합니다: {output}. 새 경로를 선택하거나, 이전 실행이 끝난 뒤 결과 폴더를 이동·삭제하면 같은 이름으로 다시 실행할 수 있습니다.'
        index = 1
        while (candidate := output.with_name(f'{output.name}_{index:03d}')).exists() or candidate.is_symlink():
            index += 1
        reason += f' 새 이름 제안 · {candidate.name}'
        if spec.stage in ('source','datagen'):reason+=' resume: true는 동일 계약의 기존 Dataset에 추가 수집할 때만 사용합니다.'
        elif spec.stage=='train':reason+=' 공식 Trainer Resume에는 별도로 검증된 출력 정책이 필요합니다.'
        _fail('output.directory',reason,doc.path,code='OUTPUT_EXISTS')
    source_files={}
    for entry in resolved.values():
        rows=entry if isinstance(entry,tuple) else (entry,)
        for row in rows:
            if row.get('path'):
                p=Path(row['path'])
                if appending and row is resolved.get('append_dataset'):continue
                if appending and p==output and row.get('kind')=='native_dataset':continue
                if row['kind']=='scene' and output.is_relative_to(p.parent):_fail('output.directory','must not write inside immutable Scene package',doc.path)
                if output==p or output in p.parents or (p.is_dir() and output.is_relative_to(p)):_fail('output.directory','must be separate from all immutable inputs',doc.path)
    if tasks is not None:
        import inspect
        used={Path(inspect.getsourcefile(tasks.functions[b.name].callable)).resolve()for b in bindings.values()}
        used.update(Path(inspect.getsourcefile(tasks.validators[b.name])).resolve()for b in bindings.values()if b.name in tasks.validators)
        used.update(Path(inspect.getsourcefile(tasks.functions[b.name].params_type)).resolve()for b in bindings.values())
        source_files={name:digest for name,digest in tasks.source_sha256.items()if Path(name).resolve()in used}
    code_names=['recipe.py','recipe_inputs.py','results.py','run.py','ipc.py','preview.py','cli.py']

    if engine in ('mujoco','isaac') and stage_spec.native_mode == 'physics':
        code_names.extend(('engines/common.py', 'data/workflow_migration.py', 'data/_legacy_workflow_pins.py'))
        runner_file = stage_spec.runner.split('.')[-2]
        code_names += ['engines/'+engine+'/'+name+'.py' for name in ('source','model','state','control',runner_file)]
        if spec.stage=='simulation_evaluation':code_names += ['engines/'+engine+'/evaluation.py']
        if engine=='isaac':code_names += ['engines/isaac/env_cfg.py','engines/isaac/mdp.py']
        if engine=='mujoco':code_names += ['engines/mujoco/rendering.py']
        code_names += ['data/native.py','data/video.py','data/recording.py','data/publication.py','commands.py','tasks/evaluation.py','robot/calibration.py','robot/devices.py','robot/configuration.py','robot/control.py']
        code_names += ['tasks/execution.py','tasks/registry.py','tasks/placement.py','tasks/geometry2d.py']
        if engine=='isaac'and spec.stage in('datagen','simulation_evaluation'):code_names+=['engines/isaac/annotation.py']
        if spec.stage in('datagen','simulation_evaluation')or engine=='isaac':code_names+=['generation/mimic.py']
        if spec.stage=='simulation_evaluation':code_names += ['learning/policy.py','learning/smol_compat.py']
    if spec.stage in ('convert','merge'):code_names += ['data/lerobot.py','data/native.py','data/curation.py','data/recording.py','robot/calibration.py']
    if spec.stage in ('train','offline_validation'):code_names += ['learning/train.py','learning/policy.py','learning/validate.py','learning/smol_compat.py','data/lerobot.py','data/recording.py','robot/calibration.py']
    if spec.stage in ('hub_download','hub_upload'):code_names += ['learning/hub.py','learning/train.py']
    if spec.stage in ('capture','precision_calibration','real_evaluation','real_sim','teleoperation'):code_names += ['robot/teleoperation.py','robot/live.py','robot/offline.py','robot/configuration.py','robot/control.py','robot/calibration.py','robot/capture.py','robot/devices.py','learning/policy.py','learning/smol_compat.py']
    if spec.stage=='capture_session':code_names += ['robot/session.py','robot/supervised.py','robot/pairs.py','robot/snapshots.py','robot/session_devices.py','robot/telemetry.py','robot/configuration.py','robot/control.py','robot/calibration.py','robot/capture.py','robot/devices.py']
    if spec.stage in('scene_capture','sdk_calibration'):code_names+=['robot/scene_observation.py','robot/sdk_calibration.py','robot/registration.py','robot/devices.py','robot/offline.py','robot/snapshots.py']
    if spec.stage in('capture_session','paired_session'):code_names+=['robot/teleop_loop.py','robot/session_loop.py']
    if spec.stage=='capture_session':code_names+=['robot/registration.py']
    if spec.stage=='paired_session':code_names+=['robot/real_sim.py','robot/scene_render.py','robot/render_transport.py','robot/render_worker.py','robot/session_devices.py','robot/configuration.py','robot/calibration.py','robot/devices.py','robot/registration.py','robot/capture.py','robot/snapshots.py','robot/pairs.py','robot/supervised.py','robot/control.py','robot/telemetry.py','engines/mujoco/model.py','engines/mujoco/state.py','engines/isaac/env_cfg.py','engines/isaac/state.py','engines/isaac/mdp.py','data/video.py']
    if stage_spec.scene_binding:code_names+=['scene_preparation.py']
    if spec.stage=='source':code_names+=['robot/registration.py','robot/capture.py']
    if spec.stage=='real_evaluation':
        code_names.extend(('robot/supervised.py', 'robot/session_loop.py', 'data/recording.py',
                           'data/real_evaluation.py', 'data/native.py', 'data/video.py'))
    if 'device_effective_calibration' in resolved and spec.stage in ('source', 'real_evaluation'):
        code_names.append('robot/effective_profile.py')
    measuring = spec.stage == 'sdk_calibration' and 'configuration' in spec.inputs
    if measuring:
        code_names+=['robot/calibration.py','data/native.py']
    recording_calibration = spec.stage == 'paired_session' and 'configuration' in spec.inputs
    if recording_calibration or 'calibration_set' in resolved:
        code_names.extend(('robot/sdk_calibration.py', 'robot/registration.py'))
    if 'calibration_configuration' in resolved and spec.stage!='paired_session':
        code_names.extend(('robot/scene_render.py','robot/p2_video.py'))
    if spec.stage=='paired_session':code_names+=['engines/mujoco/rendering.py','robot/pose_render.py','robot/p2_video.py']
    if stage_spec.decision_role:
        code_names.append('attempt_progress.py')
    code_root = Path(__file__).parent
    if spec.stage == 'datagen':
        code_names.extend(path.relative_to(code_root).as_posix()
                          for path in sorted((code_root / 'generation/reference').glob('*.py')))
    if any(name in code_names for name in ('data/native.py', 'data/video.py', 'data/lerobot.py')):
        code_names.append('data/io_primitives.py')
    if 'data/lerobot.py' in code_names:
        code_names.extend(('data/control_contract.py', 'data/lineage.py', 'data/publication.py'))
    if spec.stage in ('convert', 'merge'):
        code_names.extend(('data/episode_arrays.py', 'data/video_io.py'))
    if spec.stage == 'datagen':
        code_names.append('data/lineage.py')
    code_files={str(p):_sha(p.read_bytes()) for name in dict.fromkeys(code_names) if (p:=code_root/name).is_file()}
    # Pin the implementations behind the compatibility imports as well.
    from scene_contract import atomic
    contract_root = Path(atomic.__file__).parent
    shared_names = ['atomic.py']
    if measuring:
        shared_names.append('naming.py')
    if measuring or recording_calibration or 'calibration_set' in resolved:
        shared_names.extend(('calibration_set.py', 'so101.py', 'effective_calibration.py'))
    if 'robot/calibration.py' in code_names:
        shared_names.append('so101.py')
    if 'robot/control.py' in code_names:
        shared_names.append('joint_targets.py')
    if 'robot/effective_profile.py' in code_names or spec.stage == 'paired_session':
        shared_names.extend(('so101.py', 'effective_calibration.py'))
    for name in dict.fromkeys(shared_names):
        p = contract_root / name
        code_files[str(p)] = _sha(p.read_bytes())
    builder_names = []
    if measuring:
        builder_names.append('files.py')
    if engine == 'mujoco' and spec.stage == 'annotation':
        builder_names.append('native_mujoco/replay.py')
    if 'engines/mujoco/model.py' in code_names:
        builder_names.extend(('native_mujoco/model.py', 'native_mujoco/state.py',
                              'native_mujoco/control.py', 'exporters/mjcf_articulation.py',
                              'mujoco_renderer.py'))
    if 'engines/isaac/env_cfg.py' in code_names:
        builder_names.append('native_isaac.py')
    if 'robot/registration.py' in code_names:
        builder_names.append('project.py')
    if 'robot/effective_profile.py' in code_names or spec.stage == 'paired_session':
        builder_names.append('device_calibration.py')
    if 'calibration_configuration' in resolved:
        builder_names.append('export.py')
    if builder_names:
        from importlib.util import find_spec

        builder_spec = find_spec('real2sim_builder')
        if builder_spec is not None:
            builder_root = Path(builder_spec.origin).parent
            for name in builder_names:
                p = builder_root / name
                code_files[str(p)] = _sha(p.read_bytes())
    if stage_spec.requires_engine:
        from scene_contract import objects as object_membership
        p=Path(object_membership.__file__);code_files[str(p)]=_sha(p.read_bytes())
    if stage_spec.decision_role:
        from scene_contract import container_geometry
        p = Path(container_geometry.__file__)
        code_files[str(p)] = _sha(p.read_bytes())
    if spec.stage in ('capture','real_sim','real_evaluation','scene_capture','capture_session','paired_session') and spec.execution.get('purpose') != 'manual':
        from .robot.offline import capture_reader
        capture=capture_reader()
        builder_names=('capture.py','files.py','scene.py','project.py','candidate.py','evidence.py','rendering.py','mujoco_renderer.py','blender_worker.py','validation.py','calibration/geometry.py','exporters/usd.py','exporters/mjcf.py')
        if spec.stage in ('paired_session','real_evaluation'):builder_names+=('cameras.py',)
        for name in builder_names:
            p=Path(capture.__file__).parent/name;code_files[str(p)]=_sha(p.read_bytes())
    runtime_execution=_plain(spec.execution)
    if stage_spec.dataset_format == 'replay' and dataset is not None and dataset.execution.get('single_task'):
        runtime_execution['single_task']=dataset.execution['single_task']
    if 'env_num' in runtime_execution:runtime_execution['num_envs']=runtime_execution['env_num']
    if spec.stage in ('source','annotation','datagen'):
        from .data.recording import validate_generation_episodes, validate_source_ranges, validate_source_stream_count
        try:
            if spec.stage == 'source':
                replay = resolved.get('source_dataset')
                available = len(load_catalog(replay['path']).episodes) if replay else 1
                validate_source_stream_count(live=not replay, available=available, requested=runtime_execution.get('num_envs',1))
            elif dataset and spec.stage=='datagen' and dataset.execution.get('stage')=='annotation':
                validate_generation_episodes(dataset)
            elif dataset and spec.stage=='annotation' and dataset.execution.get('stage')=='source':
                validate_source_ranges(dataset)
        except ValueError as exc:
            _fail('inputs.dataset' if spec.stage!='source' else 'execution.num_envs',str(exc),doc.path)
    effective={'execution':runtime_execution,'task_modules_sha256':source_files,'code_files':code_files}
    if stage_spec.native_mode == 'physics':
        from .data.native import task_object_ids
        explicit_targets=any('task_object'in obj for obj in spec.objects.values())
        if dataset is not None and not explicit_targets:
            targets=task_object_ids(dataset.execution)
            if spec.objects:targets=tuple(name for name in targets if name in spec.objects)
        else:targets=tuple(name for name,obj in spec.objects.items()if obj.get('task_object',not explicit_targets))
        effective['task_objects']=list(targets)
    if spec.stage=='datagen':effective['ik_policy_contract']=dict(algorithm='pinocchio_dls',failure_policy='best_effort',parameters=dict(DLS_PARAMETERS),safety=dict(finite=True,joint_limits=True,max_arm_command_jump_rad=.5,jump_reference='previous_applied_command_arm'),runtime_identity_state='requires E06 binding; no solver/model/code identity fabricated')
    pending=[]
    if stage_spec.checks_scene_engine:pending.append('engine_binding_and_initial_state_restore')
    if spec.stage=='datagen':pending.append('datagen_ik_runtime_identity')
    if spec.stage=='train':pending.append('official_training_validation')
    if 'policy' in spec.inputs:pending.append('official_policy_processor_validation')
    if any(k in spec.inputs for k in ('device_profile','camera_config','calibration_profile')):pending.append('device_calibration_validation')
    code=_sha(_bytes({'task_sources':sorted(set(source_files.values())),'core_sources':workflow_sources(code_files)}))
    return PreparedRun(doc.sha256,spec.stage,engine,_freeze(resolved),_freeze(_plain(scene.identity)) if scene else None,order,bindings,_freeze(effective),code,output,tuple(pending),_freeze(documents),scene,tasks)


def verify_prepared_inputs(prepared):
    from scene_contract.package import load_scene,SceneIdentity
    from .data.native import load_catalog,DatasetIdentity
    for field, value in prepared.resolved_inputs.items():
        for entry in (value if isinstance(value,tuple) else (value,)):
            if entry['kind']=='identifier':continue
            if not Path(entry['path']).exists():
                _fail('inputs.'+field, f'준비 이후 입력 경로 누락 · {entry["path"]}', code='INPUT_MISSING')
            try:
                if field in ('calibration_set','p2_set'):
                    from scene_contract.calibration_set import read_set
                    current = read_set(entry['configuration'])
                    if not current or current['sha256'] != entry['sha256']:
                        raise ValueError('준비 이후 보정본이 변경되었습니다.')
                if field in RESULT_INPUTS:
                    from .results import verify_result_input
                    generation = verify_result_input(entry['path'], allow_reused='output_generation' in entry)
                    if generation != entry.get('output_generation'):
                        raise ValueError('실행 결과 세대가 변경되었습니다. 입력을 다시 선택하세요.')
                if entry['kind']=='scene':load_scene(Path(entry['path']),expected=SceneIdentity(**entry['identity']),check_evidence=False)
                elif entry['kind']=='native_dataset':
                    load_catalog(entry['path'],expected=DatasetIdentity(**entry['identity']))
                elif entry['kind']=='lerobot_dataset':
                    if _official_dataset(Path(entry['path']))['identity']!=entry['identity']:raise ValueError('official metadata or bulk sizes changed')
                elif entry['kind']=='scene_project_registration':
                    from real2sim_builder.project import Project
                    project = Project(entry['root'], read_only=True)
                    if _scene_project_binding(project, entry['revision'], source=entry['source'])['identity'] != entry['identity']:
                        raise ValueError('Registered Scene or Project device binding changed')
                elif _artifact(Path(entry['path']))['identity']!=entry['identity']:raise ValueError('file bytes changed')
            except (ValueError,OSError,KeyError,TypeError) as exc:
                raise RecipeError('INPUT_CHANGED', 'inputs.'+field, f'{exc} · {entry["path"]}') from exc
    for path,digest in {**prepared.effective_settings['task_modules_sha256'],**prepared.effective_settings['code_files']}.items():
        if _sha(Path(path).read_bytes())!=digest:_fail('functions','Task code changed',code='INPUT_CHANGED')
