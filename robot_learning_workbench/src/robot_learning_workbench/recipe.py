"""Saved declarative Recipe validation/preparation. No engine, device or training loop."""
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass, replace
from pathlib import Path
from types import MappingProxyType
import hashlib
import json
import math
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


@dataclass(frozen=True)
class RecipeDocument:
    path:Path
    raw:bytes
    sha256:str
    base_dir:Path
    spec:RecipeSpec


_SIM={'source','annotation','datagen','simulation_evaluation','real_sim'}
_PROJECT_SCENE_STAGES={'source','annotation','datagen','simulation_evaluation','real_evaluation'}
_INPUTS={
 'precision_session':({'configuration','device_profile','robot_model'},{'calibration_profile','source_robot_model'}),
 'scene_capture':({'project','camera_config'},{'device_profile','leader_device_profile','calibration_profile','leader_calibration_profile','robot_model','source_robot_model'}),
 'sdk_calibration':({'device_profile'},set()),
 'capture_session':({'project','device_profile','calibration_profile','camera_config','robot_model'},{'source_robot_model','leader_device_profile','leader_calibration_profile'}),
 'paired_session':({'project','scene','engine_config','device_profile','calibration_profile','camera_config','robot_model'},{'source_robot_model','leader_device_profile','leader_calibration_profile','effective_calibration','device_effective_calibration'}),
 'teleoperation':({'device_profile','calibration_profile'},{'leader_device_profile','leader_calibration_profile','scene','camera_config'}),
 'source':({'scene'},{'device_profile','leader_calibration_profile','source_robot_model','engine_config','resume_dataset','source_dataset'}),'annotation':({'dataset'},{'scene','engine_config'}),'datagen':({'scene','dataset'},{'resume_dataset','engine_config'}),
 'simulation_evaluation':({'scene','policy'},{'engine_config','resume_dataset','policy_contract'}),'real_evaluation':({'policy','device_profile'},{'scene','camera_config','calibration_profile','capture_session','policy_contract'}),
 'train':({'dataset','training_config'},{'policy','checkpoint'}),'offline_validation':({'dataset','policy'},{'policy_contract'}),
 'convert':({'dataset'},{'feature_mapping'}),'merge':({'datasets'},set()),'hub_upload':({'artifact','repo_id'},{'revision'}),
 'hub_download':({'repo_id'},{'revision'}),'capture':({'device_profile','camera_config'},{'calibration_profile','capture_session','scene','robot_model'}),
 'precision_calibration':({'device_profile'},{'calibration_profile'}),'real_sim':({'scene','device_profile'},{'camera_config','calibration_profile','capture_session','engine_config','robot_model'})}
_EXEC={
 'precision_session':({'device_source','role'},set()),
 'scene_capture':({'device_source'},set()),
 'sdk_calibration':({'confirm_on_site'},{'timeout_s'}),
 'capture_session':({'device_source'},set()),
 'paired_session':({'device_source'},{'sync_mode','device_effective_enabled'}),
 'teleoperation':({'mode'},{'max_frames','gripper_target_rad','max_gripper_delta_raw'}),
 'source':(set(),{'single_task','episodes','num_episodes','resume','env_num','num_envs','headless','episode_time_s','reset_time_s','device_effective_enabled'}),'annotation':({'mode'},{'env_num','num_envs','headless'}),
 'datagen':({'max_attempts','seed'},{'target_successes','num_episodes','resume','env_num','num_envs','headless','max_episode_steps','mimic_object','mimic_target'}),
 'simulation_evaluation':({'episodes','seed'},{'timeout_s','env_num','num_envs','headless','task_instruction','inference_device'}),
 'real_evaluation':({'episodes'},{'timeout_s','enable_motion','mode','task_instruction','max_frames','max_gripper_delta_raw','device_effective_enabled','max_joint_delta_rad','max_joint_speed_rad_s','inference_timeout_s','inference_device'}),'train':({'mode'},set()),
 'offline_validation':(set(),{'batch_size','max_batches','inference_device'}),'convert':(set(),{'task_instruction'}),'merge':(set(),{'task_instruction'}),
 'hub_upload':({'repo_type','parent_commit','private','confirm_upload'},set()),'hub_download':({'repo_type'},set()),'capture':(set(),{'episodes','mode','max_frames'}),
 'precision_calibration':({'mode'},set()),'real_sim':({'mode'},set())}
_ROLES={'source':{'signals','metrics'},'annotation':{'signals','acceptance','metrics'},
 'datagen':{'signals','acceptance','metrics'},'simulation_evaluation':{'signals','success','metrics'},'real_sim':{'signals','metrics'}}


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


def _validate(data,path):
    required={'schema_version','stage','inputs','execution','output'}
    _mapping(data,required|{'engine','objects','functions'},required,'recipe',path)
    if type(data['schema_version']) is not int or data['schema_version']!=1:_fail('schema_version','unsupported Schema',path,code='SCHEMA_UNSUPPORTED')
    stage=data['stage']
    if not isinstance(stage,str) or stage not in _INPUTS:_fail('stage','unknown stage',path)
    if stage in _SIM or stage in ('paired_session',):
        if data.get('engine') not in ('isaaclab','mujoco'):_fail('engine','isaaclab or mujoco required',path)
    elif 'engine' in data:_fail('engine','not used by this stage',path)
    req,opt=_INPUTS[stage]
    _mapping(data['inputs'],req|opt|({'scene_revision'} if stage in _PROJECT_SCENE_STAGES else set()),req,'inputs',path)
    if stage=='paired_session'and('leader_device_profile'in data['inputs'])!=('leader_calibration_profile'in data['inputs']):_fail('inputs','Leader device and Precision profile must be selected together',path)
    for key,value in data['inputs'].items():
        if key=='scene_revision' and value in ('', None):continue
        values=value if key=='datasets' else [value]
        if not isinstance(values,list) or not values or any(not isinstance(v,str) or not v.strip() for v in values):_fail('inputs.'+key,'nonempty explicit path/ID required',path)
    req,opt=_EXEC[stage];_mapping(data['execution'],req|opt,req,'execution',path)
    for key,value in data['execution'].items():
        where='execution.'+key
        if key=='device_source':
            if value not in('hardware','memory'):_fail(where,'explicit hardware or memory required',path)
        elif key=='role':
            if value not in('leader','follower'):_fail(where,'explicit Leader/Follower role required',path)
        elif key=='inference_device':
            if not isinstance(value,str) or not re.fullmatch(r'cpu|mps|cuda(?::(?:0|[1-9][0-9]*))?',value):
                _fail(where,'expected cpu, mps, cuda or cuda:<index>',path)
        elif key in ('episodes','target_successes','max_attempts','env_num','num_envs','num_episodes','batch_size','max_batches','max_episode_steps','max_frames','max_gripper_delta_raw'):
            if type(value) is not int or value<1:_fail(where,'positive integer required',path)
        elif key=='repo_type':
            if value not in ('dataset','model'):_fail(where,'dataset or model required',path)
        elif key=='parent_commit':
            if not isinstance(value,str) or len(value)!=40 or any(c not in '0123456789abcdef' for c in value):_fail(where,'resolved parent commit required',path)
        elif key=='seed':
            if type(value) is not int or not 0<=value<2**32:_fail(where,'uint32 integer required',path)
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
            if value not in (('fake_all','observe_only','gripper_once') if stage=='teleoperation' else ('manual','auto') if stage=='annotation' else {'capture':('offline','observe_only','live_capture'),'precision_calibration':('offline',),'real_evaluation':('offline','observe_only','execute','gripper_once','fake_all'),'real_sim':('offline',)}[stage] if stage in ('capture','precision_calibration','real_evaluation','real_sim') else ('scratch','finetune','resume')):_fail(where,'unsupported stage mode',path)
    if stage=='real_evaluation' and data['execution'].get('mode') in ('observe_only', 'execute'):
        if data['execution']['episodes'] != 1:
            _fail('execution.episodes','Live Real Eval requires episodes=1; max_frames controls sample count',path)
        execute = data['execution']['mode'] == 'execute'
        if data['execution'].get('enable_motion', False) != execute:
            _fail('execution.enable_motion','Explicit enable_motion is required only for execute',path)
        if execute and not {'scene', 'calibration_profile', 'camera_config'} <= data['inputs'].keys():
            _fail('inputs','Real execution requires Scene, Follower Precision and both cameras',path)
    if stage=='scene_capture'and data['execution']['device_source']!='hardware':_fail('execution.device_source','Scene materials use real observations; use capture_session for mapped memory tests',path)
    if stage=='sdk_calibration'and data['execution']['confirm_on_site']is not True:_fail('execution.confirm_on_site','Explicit on-site calibration approval required',path)
    if stage in ('source','datagen'):
        opts=data['execution'];count='episodes' if stage=='source' else 'target_successes'
        if ('num_episodes' in opts)==(count in opts):_fail('execution','Specify exactly one of num_episodes (additional) or '+count+' (legacy cumulative)',path)
        if opts.get('resume') and ('num_episodes' not in opts or 'resume_dataset' in data['inputs']):_fail('execution.resume','Same-path append needs additional num_episodes, without legacy resume_dataset',path)
    if stage=='source' and {'device_profile','source_dataset'}<=data['inputs'].keys():_fail('inputs','Leader input and recorded Source input cannot be combined',path)
    if 'env_num' in data['execution'] and 'num_envs' in data['execution']:_fail('execution','Use env_num only, not two environment-count names',path)
    _mapping(data['output'],{'directory'}|({'repo_id'} if stage in ('convert','merge') else set()),{'directory'},'output',path)
    if any(not isinstance(v,str) or not v.strip() for v in data['output'].values()):_fail('output','nonempty paths/IDs required',path)
    objects=data.get('objects',{})
    if stage in ('source','datagen','simulation_evaluation'):
        if not isinstance(objects,dict):_fail('objects','explicit creation list required',path)
        for name,value in objects.items():
            if not isinstance(name,str) or not name:_fail('objects','nonempty Object ID required',path)
            _mapping(value,{'placement','task_object'},{'placement'},'objects.'+name,path);_declaration(value['placement'],'objects.'+name+'.placement',path)
            if 'task_object'in value and type(value['task_object'])is not bool:_fail('objects.'+name+'.task_object','true or false required',path)
    elif 'objects' in data:_fail('objects','not used; Annotation restores recorded initial state',path)
    if 'functions' in data and stage not in _ROLES:_fail('functions','not used by this stage',path)
    functions=data.get('functions',{})
    _mapping(functions,_ROLES.get(stage,set()),set(),'functions',path)
    for role,value in functions.items():
        if role=='signals':
            if not isinstance(value,dict):_fail('functions.signals','named declarations required',path)
            for signal,decl in value.items():
                if not isinstance(signal,str) or not signal.isidentifier():_fail('functions.signals','signal identifier required',path)
                _declaration(decl,'functions.signals.'+signal,path)
        else:_declaration(value,'functions.'+role,path)
    needed='acceptance' if stage in ('annotation','datagen') else 'success' if stage=='simulation_evaluation' else None
    if needed and needed not in functions:_fail('functions.'+needed,'explicit stage decision required',path)
    return RecipeSpec(1,stage,_freeze(data['inputs']),_freeze(data['execution']),_freeze(data['output']),data.get('engine'),_freeze(objects),_freeze(functions))


def read_recipe(path,*,expected_stage=None):
    path=Path(path).resolve()
    try:raw=path.read_bytes()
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
    load_catalog(path)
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
    from scene_contract.package import load_scene
    from .data.native import load_catalog
    spec=doc.spec;resolved={};documents={};dataset=None;catalog=inputs or {}
    if spec.engine in('isaac','isaaclab')and spec.stage in('source','annotation','datagen','simulation_evaluation'):
        from .engines.isaac.env_cfg import prepare_camera_schema
        prepare_camera_schema()  # Before any Package parser opens the first USD Stage.
    if spec.stage in _PROJECT_SCENE_STAGES:
        revision = spec.inputs.get('scene_revision')
        expanded = {key: value for key, value in spec.inputs.items() if key != 'scene_revision'}
        selected = _resolve(doc, expanded['scene']) if 'scene' in expanded else None
        root = selected if selected is not None and (selected/'project.yaml').is_file() else None
        if revision and root is None and selected is not None and selected.name == 'scene.json':
            root = next((parent for parent in selected.parents if (parent/'project.yaml').is_file()), None)
        if revision and root is None:
            _fail('inputs.scene_revision','Select a Scene Project folder for an explicit Revision',doc.path)
        if root is not None:
            from real2sim_builder.project import Project
            from .scene_preparation import registered_scene, source_inputs
            project = Project(root, read_only=True)
            try:
                if spec.stage=='source':
                    binding=source_inputs(project,spec.engine,revision)
                    bound=binding['inputs']
                    resolved['source_device_configuration']=_freeze(_artifact(Path(binding['configuration'])))
                else:
                    _, bound = registered_scene(project, revision, engine=spec.engine)
            except (OSError, ValueError, KeyError, TypeError) as error:
                _fail('inputs.scene_revision' if revision else 'inputs.scene',str(error),doc.path)
            if selected != root and str(selected) != bound['scene']:
                _fail('inputs.scene_revision','Revision and explicit scene.json path differ',doc.path)
            for key,value in bound.items():
                if spec.stage == 'datagen' and key == 'engine_config' and key not in expanded:
                    # The registered profile establishes readiness. DataGen uses
                    # the engine configuration recorded with the Annotation.
                    continue
                if key != 'scene' and key in expanded and _resolve(doc,expanded[key])!=Path(value):
                    _fail('inputs.'+key,'differs from the selected Scene binding',doc.path)
                expanded[key]=value
            resolved['source_project_binding' if spec.stage=='source' else 'scene_project_binding']=_freeze(
                _scene_project_binding(project, revision, source=spec.stage=='source'))
        spec=replace(spec,inputs=_freeze(expanded))
    if spec.stage=='source':
        if ('device_profile'in spec.inputs)==('source_dataset'in spec.inputs):
            _fail('inputs.scene','Scene Project에서 Leader 연결을 찾을 수 없습니다. 등록된 Scene 최상위 폴더를 선택하세요.',doc.path)
    for key,value in spec.inputs.items():
        if key in ('repo_id','revision'):
            resolved[key]=_freeze({'kind':'identifier','value':value});continue
        values=value if key=='datasets' else (value,);items=[]
        for item in values:
            pinned=None
            if item.startswith('hf://'):
                pinned=catalog.get(key)
                if (not isinstance(pinned,Mapping) or pinned.get('source_uri')!=item or not isinstance(pinned.get('revision'),str)
                        or len(pinned['revision'])!=40 or any(c not in '0123456789abcdef' for c in pinned['revision'])
                        or not isinstance(pinned.get('path'),str) or not Path(pinned['path']).is_absolute()):
                    _fail('inputs.'+key,'official resolver must supply a pinned local snapshot; no implicit network/cache write',doc.path,code='INPUT_UNRESOLVED')
            path=Path(pinned['path']).resolve() if pinned is not None else _resolve(doc,item)
            if key=='project':
                # Pin Project identity, not its intentionally mutable Evidence.
                from real2sim_builder.project import Project
                project=Project(path);project.require_writable();entry=_artifact(path/'project.yaml');entry['root']=str(path)
                items.append(_freeze(entry));continue
            if key=='policy':
                folder=policy_model_path(path)
                if folder.name=='pretrained_model' and (folder.parent/'workbench-checkpoint.json').is_file():path=folder.parent
            if key=='scene':
                actual=load_scene(path,expected=scene.identity if scene is not None else None,check_evidence=False);scene=actual
                identity=_plain(actual.identity);entry={'kind':'scene','path':str(path),'identity':identity}
            elif key in ('dataset','datasets','resume_dataset','source_dataset') and ((path/'run.json').is_file() or (path.is_file() and path.suffix=='.json' and _json_input(path)[0].get('kind')=='curated_native')):
                data=load_catalog(path)
                if spec.stage in ('convert', 'merge') and data.execution.get('stage') in ('simulation_evaluation', 'real_evaluation'):
                    _fail('inputs.'+key,'Evaluation recordings are review-only',doc.path,code='EVALUATION_DATASET')
                if spec.stage in ('train','offline_validation'):_fail('inputs.'+key,'explicit exact Native LeRobot materialization required; no episodes= selection fallback',doc.path,code='MATERIALIZATION_REQUIRED')
                if key=='dataset':dataset=data
                entry={'kind':'native_dataset','path':str(data.root),'identity':_plain(data.identity)}
            else:
                if key in ('dataset','datasets'):
                    if spec.stage in ('annotation','datagen') or not path.is_dir() or not (path/'meta/info.json').is_file():
                        _fail('inputs.'+key,'Native recording required for replay; policy inputs require official LeRobot Metadata, with explicit conversion and no retired-format fallback',doc.path,code='INPUT_FORMAT_UNSUPPORTED')
                entry=_official_dataset(path) if (key=='dataset' and spec.stage in ('train','offline_validation') or key=='artifact' and spec.stage=='hub_upload' and spec.execution['repo_type']=='dataset') and (path/'meta/tasks.parquet').is_file() else _artifact(path)
                if path.is_file() and path.suffix=='.json':
                    data,digest=_json_input(path)
                    if entry['files'][path.name]!=digest:_fail('inputs.'+key,'changed during read',doc.path,code='INPUT_CHANGED')
                    documents[key]=_freeze(data)
                if key=='policy':
                    folder=policy_model_path(path);config_path=folder/'config.json'
                    config,digest=_json_input(config_path)
                    if entry['files'][config_path.relative_to(path).as_posix()]!=digest:_fail('inputs.policy','changed config',doc.path,code='INPUT_CHANGED')
                    if (config.get('type')=='simvla' and spec.stage in ('simulation_evaluation','real_evaluation')
                            and not spec.execution.get('task_instruction')):
                        _fail('execution.task_instruction','SimVLA requires a task instruction',doc.path)
                    documents['policy_config']=_freeze(config)
                if key=='dataset' and spec.stage in ('train','offline_validation') and (not path.is_dir() or not (path/'meta/info.json').is_file()):
                    _fail('inputs.dataset','official Dataset metadata required; legacy inputs need explicit conversion',doc.path)
            if pinned is not None:entry.update(source_uri=item,revision=pinned['revision'],resolution='caller_pinned_snapshot')
            provided=catalog.get(key)
            if provided is not None:
                identity=_plain(getattr(provided,'identity',provided.get('identity',provided) if isinstance(provided,Mapping) else provided))
                if identity!=entry['identity']:_fail('inputs.'+key,'catalog identity differs from saved input',doc.path,code='INPUT_CHANGED')
            items.append(_freeze(entry))
        resolved[key]=tuple(items) if key=='datasets' else items[0]
    if spec.stage in ('capture','precision_calibration','real_evaluation','real_sim','source','teleoperation') and (calibration:=documents.get('device_profile',{}).get('calibration_path')):
        path=Path(calibration)
        if not path.is_absolute():_fail('inputs.device_profile.calibration_path','explicit absolute SDK calibration path required',doc.path)
        resolved['motor_calibration']=_freeze(_artifact(path.resolve()))
    if spec.stage in('scene_capture','capture_session','paired_session','precision_session'):
        for name in('device_profile','leader_device_profile'):
            if name not in documents:continue
            path=Path(documents[name]['calibration_path'])
            if not path.is_absolute():_fail('inputs.'+name,'explicit SDK calibration path required',doc.path)
            resolved[name+'_sdk_calibration']=_freeze(_artifact(path.resolve()))
    if spec.stage=='paired_session':
        from real2sim_builder.project import Project
        project=Project(resolved['project']['root'],read_only=True)
        rows=[r for r in project.info.get('execution_packages',[])if(project.root/r['path']/'scene.json').resolve()==scene.root/'scene.json']
        if len(rows)!=1:_fail('inputs.scene','registered Scene Package required for Real/Sim',doc.path)
        if any(rows[0].get(k)!=getattr(scene.identity,k)for k in('scene_id','revision','manifest_sha256')):_fail('inputs.scene','registered Scene Revision/Manifest identity differs',doc.path,code='SCENE_INTEGRITY_MISMATCH')
        key='isaac'if spec.engine=='isaaclab'else spec.engine
        settings=rows[0].get('engine_profiles',{}).get(key,{}).get('pose')
        if not settings or not(project.root/settings).resolve().is_relative_to(project.root)or(project.root/settings).resolve()!=Path(resolved['engine_config']['path']):_fail('inputs.engine_config','registered Native Pose configuration required for Real/Sim',doc.path)
        sync_mode = spec.execution.get('sync_mode')
        if bool(sync_mode) != ('effective_calibration' in resolved) or (sync_mode and key!='mujoco'):
            _fail('execution.sync_mode','Effective sync requires an explicit calibration input and Native MuJoCo Pose',doc.path)
        if sync_mode and resolved['effective_calibration']['kind']!='file':
            _fail('inputs.effective_calibration','One verified calibration JSON file is required',doc.path)
        if 'device_effective_calibration' in resolved and (
                sync_mode or resolved['device_effective_calibration']['kind'] != 'file'):
            _fail('inputs.device_effective_calibration','One device profile file without a Scene-specific sync mode is required',doc.path)
        if profile := resolved.get('device_effective_calibration'):
            from .robot.effective_profile import device_side_projection, load_device_profile
            try:
                path = Path(profile['path'])
                record = load_device_profile(path, expected_sha256=profile['files'][path.name])
                grid = device_side_projection(record, documents['camera_config']['cameras']['side'])
                if grid and grid['resolution'] != list(scene.scene['cameras']['side']['resolution']):
                    raise ValueError('Device Side calibration resolution differs from the Scene camera')
            except (OSError, ValueError, KeyError, TypeError) as error:
                _fail('inputs.device_effective_calibration',str(error),doc.path)
    if spec.stage in('source','annotation','datagen','simulation_evaluation','paired_session'):
        config=documents.get('engine_config')
        required_mode='pose'if spec.stage=='paired_session'else'physics'
        # Annotation/DataGen may consume the Dataset's already pinned Native
        # physics model_config. Their engine loader validates that recorded
        # contract; do not require an unrelated second settings file.
        if config is not None and(config.get('render_type','native')!='native'or config.get('simulation_mode',None if required_mode=='pose'else'physics')!=required_mode):
            _fail('inputs.engine_config','Native '+required_mode+' configuration required',doc.path)
    if scene is not None and 'scene' not in resolved:
        scene=load_scene(scene.root/'scene.json',expected=scene.identity,check_evidence=False)
        resolved['scene']=_freeze({'kind':'scene','path':str(scene.root/'scene.json'),'identity':_plain(scene.identity)})
    if (spec.stage=='real_evaluation' and spec.execution.get('mode') in ('observe_only', 'execute')
            and scene is not None and 'calibration_profile' in resolved):
        from .robot.calibration import load_profile
        from .robot.configuration import follower_command, follower_observation
        try:
            local=resolved['calibration_profile']
            path=Path(local['path'])
            profile=load_profile(path,expected_sha256=local['files'][path.name],role='follower')
            device=documents['device_profile']
            if device.get('role')!='follower':
                raise ValueError('Real Evaluation requires a Follower observation device')
            observation_id, observation = follower_observation(scene,profile,device.get('calibration_id'))
            if spec.execution['mode'] == 'execute':
                command_id, _ = follower_command(scene, observation, device.get('command_calibration_id'))
                resolved['device_command_calibration'] = _freeze({'kind':'identifier','value':command_id})
        except (OSError,ValueError,KeyError,TypeError) as error:
            _fail('inputs.calibration_profile',str(error),doc.path)
        resolved['device_observation_calibration']=_freeze({'kind':'identifier','value':observation_id})
    if (scene is not None and spec.execution.get('device_effective_enabled', True)
            and (spec.stage == 'source' and 'source_dataset' not in resolved
                 or spec.stage == 'real_evaluation' and spec.execution.get('mode') in ('observe_only', 'execute', 'offline', 'gripper_once'))):
        from .robot.effective_profile import pipeline_profile, load_device_profile
        selection = pipeline_profile(scene, resolved['device_profile']['path'],
                                     configuration=resolved.get('source_device_configuration', {}).get('path'))
        if selection:
            path, origin, expected = selection
            try:
                entry = _artifact(path)
                sha256 = entry['files'][path.name]
                if expected is not None and sha256 != expected:
                    raise ValueError('Packaged profile does not match the Scene manifest')
                load_device_profile(path, expected_sha256=sha256)
            except (OSError, ValueError, KeyError, TypeError) as error:
                _fail('inputs.device_effective_calibration', str(error), doc.path)
            resolved['device_effective_calibration'] = _freeze({**entry, 'source': origin})
    expected=None
    if dataset is not None and spec.stage in ('annotation','datagen'):
        if any(e.start!=0 or (e.stop is not None and e.stop!=e.num_frames) for e in dataset.episodes):_fail('inputs.dataset','trimmed training view has no measured initial state at its new first frame',doc.path,code='REPLAY_INITIAL_UNAVAILABLE')
        expected=dataset.execution.get('scene_identity')
        if not expected:_fail('inputs.dataset','recorded Scene identity missing; validated migration required',doc.path,code='SCENE_REVISION_MISSING')
        if scene is None:_fail('inputs.scene','exact recorded Scene package location required',doc.path,code='SCENE_REVISION_MISSING')
        if _plain(scene.identity)!=_plain(expected):_fail('inputs.scene','recorded Revision/hash mismatch',doc.path,code='SCENE_INTEGRITY_MISMATCH')
    engine='isaac' if spec.engine=='isaaclab' else spec.engine
    if spec.stage in _SIM:
        if scene is None:_fail('inputs.scene','Scene package required',doc.path)
        if engine not in scene.scene['engines']:_fail('engine','Scene has no declared engine entry',doc.path,code='SCENE_ENGINE_UNSUPPORTED')
    order=tuple(spec.objects)
    if scene is not None:
        for name in order:
            if name not in scene.scene['objects'] or scene.scene['objects'][name].get('role')!='task_object':_fail('objects.'+name,'unknown/non-task object',doc.path)
    selected=order if order else tuple(dataset.execution.get('active_objects',())) if dataset else ()
    if dataset is not None and spec.stage=='datagen' and not selected:_fail('inputs.dataset','Object-relative Mimic needs a recorded moving object selection',doc.path)
    bindings=_function_bindings(doc,scene,tasks,selected,engine)
    output=_resolve(doc,spec.output['directory'])
    if spec.stage=='train':
        config=documents['training_config']
        if bool(config.get('resume',False))!=(spec.execution['mode']=='resume'):_fail('inputs.training_config.resume','differs from saved mode',doc.path,code='INPUT_CONFLICT')
        if spec.execution['mode']=='resume' and 'checkpoint' not in resolved:_fail('inputs.checkpoint','explicit closed local checkpoint required',doc.path,code='RESUME_INCOMPATIBLE')
        if config.get('output_dir') is not None:
            declared=config['output_dir']
            if not isinstance(declared,str) or not Path(declared).is_absolute() or Path(declared).resolve()!=output:_fail('inputs.training_config.output_dir','explicit absolute official output must match Recipe; no silent override',doc.path,code='INPUT_CONFLICT')
        declared_dataset=config.get('dataset',{})
        if isinstance(declared_dataset,Mapping) and declared_dataset.get('root') is not None:
            root=declared_dataset['root']
            if not isinstance(root,str) or not Path(root).is_absolute() or Path(root).resolve()!=Path(resolved['dataset']['path']):_fail('inputs.training_config.dataset.root','official Dataset root differs from Recipe',doc.path,code='INPUT_CONFLICT')
    appending=spec.stage in ('source','datagen') and spec.execution.get('resume',False)
    if appending:
        previous=load_catalog(output)
        if previous.kind!='native' or previous.execution.get('stage')!=spec.stage or previous.execution.get('engine')!=engine:_fail('output.directory','Matching native stage/engine required for append',doc.path,code='RESUME_INCOMPATIBLE')
        resolved['append_dataset']=_freeze({'kind':'native_dataset','path':str(output),'identity':_plain(previous.identity)})
    elif output.exists():
        reason=f'출력 폴더가 이미 존재합니다: {output}. 새 수집/실행에는 아직 사용하지 않은 output.directory를 지정하세요.'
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
    code_names=['recipe.py','run.py','cli.py']
    if spec.stage=='precision_session':code_names+=['robot/precision.py','robot/precision_storage.py','robot/calibration.py','robot/devices.py','robot/registration.py','robot/configuration.py','robot/teleoperation.py','robot/offline.py']
    if engine in ('mujoco','isaac') and spec.stage in ('source','annotation','datagen','simulation_evaluation'):
        code_names.append('engines/common.py')
        code_names += ['engines/'+engine+'/'+name+'.py' for name in ('source','model','state','control',{'simulation_evaluation':'evaluation'}.get(spec.stage,spec.stage))]
        if spec.stage=='simulation_evaluation':code_names += ['engines/'+engine+'/evaluation.py']
        if engine=='isaac':code_names += ['engines/isaac/env_cfg.py','engines/isaac/mdp.py']
        if engine=='mujoco':code_names += ['engines/mujoco/rendering.py']
        code_names += ['data/native.py','data/video.py','data/recording.py','data/publication.py','commands.py','tasks/evaluation.py','robot/calibration.py','robot/devices.py','robot/configuration.py','robot/control.py']
        code_names += ['tasks/execution.py','tasks/registry.py','tasks/placement.py']
        if engine=='isaac'and spec.stage in('datagen','simulation_evaluation'):code_names+=['engines/isaac/annotation.py']
        if spec.stage in('datagen','simulation_evaluation')or engine=='isaac':code_names+=['generation/mimic.py']
        if spec.stage=='simulation_evaluation':code_names += ['learning/policy.py','learning/smol_compat.py']
    if spec.stage in ('convert','merge'):code_names += ['data/lerobot.py','data/native.py','data/curation.py','data/recording.py','robot/calibration.py']
    if spec.stage in ('train','offline_validation'):code_names += ['learning/train.py','learning/policy.py','learning/validate.py','learning/smol_compat.py','data/lerobot.py','data/recording.py','robot/calibration.py']
    if spec.stage in ('hub_download','hub_upload'):code_names += ['learning/hub.py','learning/train.py']
    if spec.stage in ('capture','precision_calibration','real_evaluation','real_sim','teleoperation'):code_names += ['robot/teleoperation.py','robot/live.py','robot/offline.py','robot/configuration.py','robot/control.py','robot/calibration.py','robot/capture.py','robot/devices.py','learning/policy.py','learning/smol_compat.py']
    if spec.stage=='capture_session':code_names += ['robot/session.py','robot/supervised.py','robot/pairs.py','robot/snapshots.py','robot/session_devices.py','robot/telemetry.py','robot/configuration.py','robot/control.py','robot/calibration.py','robot/capture.py','robot/devices.py']
    if spec.stage in('scene_capture','sdk_calibration'):code_names+=['robot/scene_observation.py','robot/sdk_calibration.py','robot/registration.py','robot/devices.py','robot/offline.py','robot/snapshots.py']
    if spec.stage in('capture_session','paired_session'):code_names+=['robot/teleop_loop.py']
    if spec.stage=='capture_session':code_names+=['robot/registration.py']
    if spec.stage=='paired_session':code_names+=['robot/real_sim.py','robot/scene_render.py','robot/render_transport.py','robot/render_worker.py','robot/session_devices.py','robot/configuration.py','robot/calibration.py','robot/devices.py','robot/registration.py','robot/capture.py','robot/snapshots.py','robot/pairs.py','robot/supervised.py','robot/control.py','robot/telemetry.py','engines/mujoco/model.py','engines/mujoco/state.py','engines/isaac/env_cfg.py','engines/isaac/state.py','engines/isaac/mdp.py','data/video.py']
    if spec.stage in _PROJECT_SCENE_STAGES:code_names+=['scene_preparation.py']
    if spec.stage=='source':code_names+=['robot/registration.py','robot/capture.py']
    if spec.stage=='real_evaluation':code_names.extend(('data/recording.py','data/real_evaluation.py','data/native.py','data/video.py'))
    if 'device_effective_calibration' in resolved and spec.stage in ('source', 'real_evaluation'):
        code_names.append('robot/effective_profile.py')
    if spec.stage=='paired_session':code_names+=['engines/mujoco/rendering.py','robot/pose_render.py']
    if spec.stage in ('annotation', 'datagen', 'simulation_evaluation'):
        code_names.append('attempt_progress.py')
    code_root = Path(__file__).parent
    if spec.stage == 'datagen':
        code_names.extend(path.relative_to(code_root).as_posix()
                          for path in sorted((code_root / 'generation/reference').glob('*.py')))
    code_files={str(p):_sha(p.read_bytes()) for name in code_names if (p:=code_root/name).is_file()}
    # Pin the implementations behind the compatibility imports as well.
    from scene_contract import atomic
    contract_root = Path(atomic.__file__).parent
    shared_names = ['atomic.py']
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
    if 'engines/mujoco/model.py' in code_names:
        builder_names.extend(('native_mujoco/model.py', 'native_mujoco/state.py',
                              'native_mujoco/control.py', 'exporters/mjcf_articulation.py'))
    if 'engines/isaac/env_cfg.py' in code_names:
        builder_names.append('native_isaac.py')
    if 'robot/registration.py' in code_names:
        builder_names.append('project.py')
    if 'robot/effective_profile.py' in code_names or spec.stage == 'paired_session':
        builder_names.append('device_calibration.py')
    if builder_names:
        from importlib.util import find_spec

        builder_spec = find_spec('real2sim_builder')
        if builder_spec is not None:
            builder_root = Path(builder_spec.origin).parent
            for name in builder_names:
                p = builder_root / name
                code_files[str(p)] = _sha(p.read_bytes())
    if spec.stage in _SIM or spec.stage=='paired_session':
        from scene_contract import objects as object_membership
        p=Path(object_membership.__file__);code_files[str(p)]=_sha(p.read_bytes())
    if spec.stage in ('annotation', 'datagen', 'simulation_evaluation'):
        from scene_contract import container_geometry
        p = Path(container_geometry.__file__)
        code_files[str(p)] = _sha(p.read_bytes())
    if spec.stage in ('capture','real_sim','real_evaluation','scene_capture','capture_session','paired_session'):
        from .robot.offline import capture_reader
        capture=capture_reader()
        builder_names=('capture.py','files.py','scene.py','project.py','candidate.py','evidence.py','rendering.py','validation.py','calibration/geometry.py','exporters/usd.py','exporters/mjcf.py')
        if spec.stage in ('paired_session','real_evaluation'):builder_names+=('cameras.py',)
        for name in builder_names:
            p=Path(capture.__file__).parent/name;code_files[str(p)]=_sha(p.read_bytes())
    runtime_execution=_plain(spec.execution)
    if spec.stage in ('annotation','datagen')and dataset is not None and dataset.execution.get('single_task'):
        runtime_execution['single_task']=dataset.execution['single_task']
    if 'env_num' in runtime_execution:runtime_execution['num_envs']=runtime_execution['env_num']
    effective={'execution':runtime_execution,'task_modules_sha256':source_files,'code_files':code_files}
    if spec.stage in('source','annotation','datagen','simulation_evaluation'):
        from .data.native import task_object_ids
        explicit_targets=any('task_object'in obj for obj in spec.objects.values())
        if dataset is not None and not explicit_targets:
            targets=task_object_ids(dataset.execution)
            if spec.objects:targets=tuple(name for name in targets if name in spec.objects)
        else:targets=tuple(name for name,obj in spec.objects.items()if obj.get('task_object',not explicit_targets))
        effective['task_objects']=list(targets)
    if spec.stage=='datagen':effective['ik_policy_contract']=dict(algorithm='pinocchio_dls',failure_policy='best_effort',parameters=dict(position_weight=1.,orientation_weight=.01,max_iterations=200,tolerance=1e-3,damping=1e-3,step_size=.3),safety=dict(finite=True,joint_limits=True,max_arm_command_jump_rad=.5,jump_reference='previous_applied_command_arm'),runtime_identity_state='requires E06 binding; no solver/model/code identity fabricated')
    pending=[]
    if spec.stage in _SIM:pending.append('engine_binding_and_initial_state_restore')
    if spec.stage=='datagen':pending.append('datagen_ik_runtime_identity')
    if spec.stage=='train':pending.append('official_training_validation')
    if 'policy' in spec.inputs:pending.append('official_policy_processor_validation')
    if any(k in spec.inputs for k in ('device_profile','camera_config','calibration_profile')):pending.append('device_calibration_validation')
    code=_sha(_bytes({'task_sources':sorted(set(source_files.values())),'core_sources':workflow_sources(code_files)}))
    return PreparedRun(doc.sha256,spec.stage,engine,_freeze(resolved),_freeze(_plain(scene.identity)) if scene else None,order,bindings,_freeze(effective),code,output,tuple(pending),_freeze(documents),scene,tasks)


def verify_prepared_inputs(prepared):
    from scene_contract.package import load_scene,SceneIdentity
    from .data.native import load_catalog,DatasetIdentity
    for value in prepared.resolved_inputs.values():
        for entry in (value if isinstance(value,tuple) else (value,)):
            if entry['kind']=='identifier':continue
            try:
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
            except (ValueError,OSError,KeyError,TypeError) as exc:raise RecipeError('INPUT_CHANGED','inputs',str(exc)) from exc
    for path,digest in {**prepared.effective_settings['task_modules_sha256'],**prepared.effective_settings['code_files']}.items():
        if _sha(Path(path).read_bytes())!=digest:_fail('functions','Task code changed',code='INPUT_CHANGED')
