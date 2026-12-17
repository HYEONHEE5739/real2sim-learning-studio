"""Recipe schema, input resolution and preparation."""

import hashlib
import json
import pytest
import yaml

from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from real2sim_builder.project import Project
from robot_learning_workbench import recipe, recipe as r
from robot_learning_workbench.data import native
from robot_learning_workbench.data.native import load_catalog, NativeRun
from robot_learning_workbench.data.revisions import save_revision
from robot_learning_workbench.recipe import prepare_recipe, read_recipe, verify_prepared_inputs
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.tasks.registry import load_registry
from scene_contract.package import load_scene
from test_curation_lineage import ancestor, dataset as revision_inputs_dataset
from test_native_dataset import episode, execution
from test_placement_geometry import scene as v8_scene


# Capture session protocol

@pytest.mark.parametrize('revision', [None, 'main', 'x' * 40, 'b' * 40])
def test_hub_download_requires_a_resolved_revision_at_prepare(tmp_path, revision):
    inputs = {'repo_id': 'test/repo'}
    if revision is not None:
        inputs['revision'] = revision
    path = tmp_path / 'download.yaml'
    path.write_text(yaml.safe_dump(dict(schema_version=1, stage='hub_download', inputs=inputs,
                                       execution={'repo_type': 'dataset'}, output={'directory': 'result'})))
    doc = read_recipe(path)
    if revision == 'b' * 40:
        assert prepare_recipe(doc).resolved_inputs['revision']['value'] == revision
    else:
        with pytest.raises(ValueError, match='SHA'):
            prepare_recipe(doc)

def session_recipe(tmp_path):
    root=Path(__file__).resolve().parents[2];e=root/'docs/evidence/hardware-read-gripper'
    project=Project.create(tmp_path/'projects','Session project')
    from test_calibration_contract import INV
    from test_calibration_contract import CURRENT
    from test_calibration_contract import device_profile_fixture
    data=dict(schema_version=1,stage='capture_session',inputs={'project':str(project.root),'device_profile':device_profile_fixture(tmp_path,'follower'),'calibration_profile':INV['roles']['follower']['profile_path'],
        'leader_device_profile':device_profile_fixture(tmp_path,'leader'),'leader_calibration_profile':INV['roles']['leader']['profile_path'],'camera_config':str(e/'cameras.json'),'robot_model':str(CURRENT)},
        execution={'device_source':'memory'},output={'directory':str(tmp_path/'session-output')})
    path=tmp_path/'session.yaml';path.write_text(yaml.safe_dump(data));return path,project,data

def test_session_prepared_identity_pins_project_identity_but_allows_new_evidence(tmp_path):
    p,project,_=session_recipe(tmp_path);plan=prepare_recipe(read_recipe(p));verify_prepared_inputs(plan)
    project.update(task='new immutable capture registered');verify_prepared_inputs(plan)
    info=project.root/'project.yaml';info.write_text(info.read_text().replace('Session project','Different Project'))
    with pytest.raises(Exception,match='changed'):verify_prepared_inputs(plan)


# Datagen settings

def annotated_episode():
    import torch
    demo = episode(16)
    demo.data['obs']['datagen_info'] = {'subtask_term_signals':{'grasp':(torch.arange(16)>=3).int()}}
    return demo


def inputs(tmp_path,scene,engine,declared):
    settings={'initial_joint_rad':[0.]*6,'active_object_ids':['cube_red'],
              'object_physics':{'cube_red':{'mass_kg':.05,'material':{'static_friction':1.,'dynamic_friction':1.,'restitution':0.}}}}
    if engine=='isaac':settings['isaac']={'physics_timestep_s':1/300,'decimation':10}
    execution={'stage':'annotation','engine':engine,'scene_identity':asdict(scene.identity),
               'model_config':settings,'active_objects':['cube_red'],'partition':'unpartitioned',
               'recording':dict(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30,resolution=[640,480])}
    with NativeRun(tmp_path/'annotation',execution) as owner:
        segment = owner.segment('one')
        segment.write_episode(annotated_episode(), episode_id='demo')
        segment.commit()
    values={'scene':'scene/scene.json','dataset':str(owner.root)}
    if declared is not None:
        override=deepcopy(settings);declared(override)
        path=tmp_path/'engine.json';path.write_text(json.dumps(override));values['engine_config']=str(path)
    doc=datagen_settings_source_doc(tmp_path,stage='datagen',engine='isaaclab'if engine=='isaac'else engine,inputs=values,
        functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup'}}},
        execution={'seed':1047,'num_episodes':1,'max_attempts':2})
    plan=recipe.prepare_recipe(doc,scene=scene,tasks=registry())
    return plan,load_catalog(owner.root)

@pytest.mark.parametrize('engine',['mujoco','isaac'])
@pytest.mark.parametrize('explicit',[False,True])
def test_inherited_settings_work_without_override_and_accept_equivalent_explicit_settings(tmp_path,datagen_settings_scene,engine,explicit):
    from robot_learning_workbench.data.recording import datagen_settings
    def equivalent(cfg):
        cfg['package_root']='/different/local/package/location'
        cfg['initial_joint_rad']=dict(zip(JOINTS,cfg['initial_joint_rad']))
        cfg['active_object_ids']+=['cube_blue','cube_green']
    plan,catalog=inputs(tmp_path,datagen_settings_scene,engine,equivalent if explicit else None)
    before=recipe._plain(catalog.execution);declared=recipe._plain(plan.input_documents)
    settings=recipe._plain(datagen_settings(plan,catalog))
    assert settings['object_physics']==before['model_config']['object_physics']
    assert settings['active_object_ids']==['cube_red']
    assert recipe._plain(catalog.execution)==before and recipe._plain(plan.input_documents)==declared
    assert not plan.output_path.exists()

@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_missing_recorded_settings_cannot_fall_back_to_a_new_config(tmp_path,datagen_settings_scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings
    plan,catalog=inputs(tmp_path,datagen_settings_scene,engine,lambda cfg:None)
    changed=dict(catalog.execution);changed.pop('model_config')
    with pytest.raises(recipe.RecipeError,match='model_config'):
        datagen_settings(plan,replace(catalog,execution=changed))

@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_runtime_rechecks_a_conflicting_plan_even_when_input_binding_already_exists(tmp_path,datagen_settings_scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings
    plan,catalog=inputs(tmp_path,datagen_settings_scene,engine,lambda cfg:None)
    documents=recipe._plain(plan.input_documents);documents['engine_config']['decimation'if engine=='mujoco'else'isaac']=(20 if engine=='mujoco'else{'physics_timestep_s':1/600,'decimation':20})
    if engine=='mujoco':documents['engine_config']['physics_timestep_s']=1/600
    with pytest.raises(recipe.RecipeError,match='decimation'):
        datagen_settings(replace(plan,input_documents=documents),catalog)

@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_equivalent_angle_representation_does_not_drop_an_extra_joint(tmp_path,datagen_settings_scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings
    plan,catalog=inputs(tmp_path,datagen_settings_scene,engine,lambda cfg:cfg['initial_joint_rad'].append(0.))
    with pytest.raises(recipe.RecipeError,match='initial_joint_rad'):
        datagen_settings(plan,catalog)

@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_recorded_model_must_contain_each_selected_active_object(tmp_path,datagen_settings_scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings
    plan,catalog=inputs(tmp_path,datagen_settings_scene,engine,None)
    changed=recipe._plain(catalog.execution)
    changed['model_config']['active_object_ids']=[]
    with pytest.raises(ValueError,match='[Aa]ctive'):
        datagen_settings(plan,replace(catalog,execution=changed))

@pytest.mark.parametrize('engine',['isaac','mujoco'])
def test_extra_dynamic_object_survives_annotation_to_generation(tmp_path,datagen_settings_scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings,replay_settings
    plan,catalog=inputs(tmp_path,datagen_settings_scene,engine,None)
    execution=recipe._plain(catalog.execution)
    execution.update(stage='source',task_objects=['cube_red'],active_objects=['cube_red','cube_blue'])
    execution['model_config']['active_object_ids']=list(execution['active_objects'])
    with NativeRun(tmp_path/'source-extra',execution):pass
    source=load_catalog(tmp_path/'source-extra')
    cfg=replay_settings(replace(plan,stage='annotation'),source)
    with NativeRun(tmp_path/'annotation-extra',{**source.execution,'stage':'annotation','model_config':cfg}):pass
    annotation=load_catalog(tmp_path/'annotation-extra')
    generated=recipe._plain(datagen_settings(plan,annotation))
    assert annotation.execution['task_objects']==['cube_red']
    assert generated['active_object_ids']==source.execution['active_objects']

def test_registered_datagen_uses_annotation_physics_without_a_placement_override(tmp_path, datagen_settings_scene, monkeypatch):
    from pathlib import Path
    from robot_learning_workbench import scene_preparation
    from robot_learning_workbench.data.recording import datagen_settings

    _, catalog = inputs(tmp_path, datagen_settings_scene, 'mujoco', None)
    project = tmp_path / 'selected-project'
    project.mkdir()
    (project / 'project.yaml').write_text('schema: real2sim.project/1\nid: selected\nname: Selected\n')
    profile = tmp_path / 'registered-physics.json'
    profile.write_text(json.dumps(catalog.execution['model_config']))
    monkeypatch.setattr(scene_preparation, 'registered_scene',
                        lambda *_args, **_kwargs: (datagen_settings_scene, {
                            'scene': str(datagen_settings_scene.root / 'scene.json'), 'engine_config': str(profile),
                        }))
    doc = datagen_settings_source_doc(tmp_path, stage='datagen', engine='mujoco',
                     inputs={'scene': str(project), 'dataset': str(catalog.root)},
                     functions={'acceptance': {'function': 'pick_place.v8_datagen',
                                               'params': {'object': 'cube_red', 'target': 'cup'}}},
                     execution={'seed': 1047, 'num_episodes': 1, 'max_attempts': 2})
    plan = recipe.prepare_recipe(doc, scene=datagen_settings_scene, tasks=registry())
    assert 'engine_config' not in plan.input_documents
    assert datagen_settings(plan, catalog).active_object_ids == ['cube_red']


# Recipe

def source_yaml():
    return '''schema_version: 1
stage: source
engine: mujoco
inputs: {scene: scene/scene.json, device_profile: leader.json}
objects:
  red:
    placement: {function: placement.random_xy, params: {frame: workspace, support: top, rules: v8_preserved}}
execution: {episodes: 2}
output: {directory: outputs/source}
'''

def save(tmp_path,text):
    p=tmp_path/'recipe.yaml';p.write_text(text);return p

@pytest.mark.parametrize('stage,engine,inputs,execution,expected', [
    ('paired_session', None, {}, {}, ('engine', 'isaaclab or mujoco required')),
    ('real_evaluation', 'mujoco', {}, {}, ('engine', 'not used by this stage')),
    ('train', None, {'dataset': 'data', 'training_config': 'train.json', 'scene_revision': ''},
     {'mode': 'scratch'}, ('inputs.scene_revision', 'unknown field')),
    ('annotation', 'mujoco', {'dataset': 'source'}, {'mode': 'offline'},
     ('execution.mode', 'unsupported stage mode')),
    ('annotation', 'isaaclab', {'dataset': 'source', 'scene_revision': None}, {'mode': 'auto'},
     ('functions.acceptance', 'explicit stage decision required')),
    ('simulation_evaluation', 'mujoco', {'scene': 'scene.json', 'policy': 'policy'},
     {'episodes': 1, 'seed': 0}, ('functions.success', 'explicit stage decision required')),
    ('source', 'mujoco', {'scene': 'scene.json'}, {'num_episodes': 1, 'episodes': 2},
     ('execution.num_episodes', '새 회차 수 num_episodes와 누적 episodes 중 하나만 지정하세요.')),
])
def test_stage_error_contract(tmp_path, stage, engine, inputs, execution, expected):
    import yaml

    data = dict(schema_version=1, stage=stage, inputs=inputs, execution=execution,
                output={'directory': 'output'})
    if engine:
        data['engine'] = engine
    path = save(tmp_path, yaml.safe_dump(data))
    with pytest.raises(r.RecipeError) as failure:
        r.read_recipe(path)
    issue, = failure.value.issues
    assert failure.value.code == 'RECIPE_INVALID'
    assert (issue.field, issue.reason) == expected

def test_recipe_exact_bytes_order_and_no_task_import(tmp_path):
    text=source_yaml().replace('  red:', '  blue:\n    placement: {function: placement.random_xy, params: {frame: workspace, support: top}}\n  red:')
    doc=r.read_recipe(save(tmp_path,text),expected_stage='source')
    assert doc.raw==text.encode() and doc.base_dir==tmp_path
    assert tuple(doc.spec.objects)==('blue','red')
    with pytest.raises(TypeError):doc.spec.execution['seed']=0

@pytest.mark.parametrize('change',[
 lambda s:s+'surprise: true\n',lambda s:s.replace('episodes: 2','seed: true'),lambda s:s.replace('episodes: 2','episodes: 0'),
 lambda s:s.replace('engine: mujoco','engine: bullet'),lambda s:s.replace('episodes: 2','seed: .nan'),
 lambda s:s.replace('schema_version: 1','schema_version: 2'),lambda s:s.replace('episodes: 2','seed: 1, seed: 2'),
 lambda s:s.replace('inputs: {scene:', 'inputs: &a {scene:'),lambda s:s.replace('episodes: 2','seed: !!python/object:os.system {}'),
 lambda s:s.replace('stage: source','stage: unknown'),lambda s:s.replace('episodes: 2','episodes: "2"'),
 lambda s:s.replace('objects:','functions: {success: {function: x, params: {}}}\nobjects:'),
])
def test_invalid_yaml_or_stage_fields_are_structured(tmp_path,change):
    with pytest.raises(r.RecipeError) as error:r.read_recipe(save(tmp_path,change(source_yaml())))
    assert error.value.code in ('RECIPE_INVALID','SCHEMA_UNSUPPORTED') and error.value.issues[0].source

def test_annotation_has_no_objects_and_train_has_no_engine_requirement(tmp_path):
    train='''schema_version: 1
stage: train
inputs: {dataset: data, training_config: train.json}
execution: {mode: scratch}
output: {directory: models/new}
'''
    assert r.read_recipe(save(tmp_path,train)).spec.engine is None
    with pytest.raises(r.RecipeError):r.read_recipe(save(tmp_path,train+'engine: mujoco\n'))
    with pytest.raises(r.RecipeError):r.read_recipe(save(tmp_path,train),expected_stage='annotation')

@pytest.mark.parametrize('key',['ik_solver','ik_failure_policy','ik_parameters','ik_identity'])
def test_datagen_rejects_conflicting_ik_settings_and_normalizes_known_defaults(tmp_path,key):
    text='''schema_version: 1
stage: datagen
engine: mujoco
inputs: {scene: scene.json, dataset: dataset.json}
objects: {red: {placement: {function: placement.random_xy, params: {frame: world, support: top}}}}
functions: {acceptance: {function: pick_place.v8_datagen, params: {object: red, target: cup}}}
execution: {seed: 1, target_successes: 2, max_attempts: 4}
output: {directory: new}
'''
    data = yaml.safe_load(text)
    defaults = dict(ik_solver='pinocchio_dls', ik_failure_policy='best_effort', ik_parameters=dict(r.DLS_PARAMETERS))
    data['execution'].update(defaults)
    assert not defaults.keys() & read_recipe(save(tmp_path, yaml.safe_dump(data))).spec.execution.keys()
    data['execution'][key] = 'stop' if key == 'ik_failure_policy' else 'best_effort'
    with pytest.raises(r.RecipeError) as error:r.read_recipe(save(tmp_path,yaml.safe_dump(data)))
    assert error.value.code=='RECIPE_INVALID'

def test_sequential_validation_rejects_large_batch_before_model_loading(tmp_path):
    data = dict(schema_version=1, stage='offline_validation', inputs={'dataset':'data','policy':'model'},
                execution={'batch_size':2}, output={'directory':'result'})
    with pytest.raises(r.RecipeError, match='batch_size=1'):
        read_recipe(save(tmp_path, yaml.safe_dump(data)))


@pytest.mark.parametrize('extra',['functions: {}','objects: {}','engine: mujoco'])
def test_engine_independent_stage_rejects_irrelevant_sections(tmp_path,extra):
    text='''schema_version: 1
stage: offline_validation
inputs: {dataset: data, policy: model}
execution: {batch_size: 1}
output: {directory: results}
'''+extra+'\n'
    with pytest.raises(r.RecipeError):r.read_recipe(save(tmp_path,text))

def test_recipe_symlink_has_same_parent_semantics_in_cli_api_and_worker(tmp_path):
    target=tmp_path/'target';target.mkdir();alias=tmp_path/'alias';alias.mkdir()
    saved=save(target,source_yaml());link=alias/'recipe.yaml';link.symlink_to(saved)
    doc=r.read_recipe(link)
    assert doc.path==saved.resolve() and doc.base_dir==target.resolve()


# Recipe preparation

@pytest.fixture
def scene(tmp_path):
    root=tmp_path/'scene';root.mkdir();v8_scene.__wrapped__(root)
    data=json.loads((root/'scene.json').read_text());(root/'entry.xml').write_text('<mujoco/>')
    data['engines']={'mujoco':{'asset_path':'entry.xml'},'isaac':{'asset_path':'entry.xml'}}
    data['objects']['cup']={'role':'environment','frame_id':'world','task_geometry':{'dimensions_m':[.1,.1,.1],'wall_m':.002,'bottom_diameter_m':.08}}
    (root/'scene.json').write_text(json.dumps(data))
    entries=[{'path':p.name,'size_bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in [root/'scene.json',root/'calibration.json',root/'entry.xml']]
    (root/'manifest.json').write_text(json.dumps({'schema_version':1,'files':entries}));return load_scene(root/'scene.json')

def source_doc(tmp_path,objects=None,**changes):
    import yaml
    data={'schema_version':1,'stage':'source','engine':'mujoco','inputs':{'scene':'scene/scene.json','device_profile':'leader.json'},
        'objects':objects or {'cube_red':{'placement':{'function':'placement.random_xy','params':{'frame':'workspace','support':'marker_top','rules':'v8_preserved'}}}},
        'execution':{'episodes':2},'output':{'directory':'new'}}
    data.update(changes);(tmp_path/'leader.json').write_text('{"role":"leader"}')
    p=tmp_path/'recipe.yaml';p.write_text(yaml.safe_dump(data,sort_keys=False));return r.read_recipe(p)


def targeted_scene(tmp_path):
    """Synthetic flat board with a bounded placement and no engine initialization."""
    from test_placement_geometry import spec_box

    root = scene.__wrapped__(tmp_path).root
    path = root / 'scene.json'
    data = json.loads(path.read_text())
    data['objects']['cube_red']['collision'] = [spec_box(size=(.024, .024, .024))]
    data['supports']['marker_top'].update(frame_id='workspace',
        region_xy_m=[[-.15, -.15], [.15, -.15], [.15, .15], [-.15, .15]])
    data['frames']['workspace']['T_parent_from_frame'] = data['frames']['world']['T_parent_from_frame']
    path.write_text(json.dumps(data))
    manifest = json.loads((root / 'manifest.json').read_text())
    entry = next(row for row in manifest['files'] if row['path'] == path.name)
    entry.update(size_bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (root / 'manifest.json').write_text(json.dumps(manifest))
    return load_scene(path)


def recipe_preparation_registry():return load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement'))

@pytest.mark.parametrize('kind', ['non_native', 'wrong_stage', 'wrong_engine', 'source'])
def test_resume_dataset_must_be_a_matching_native_run(tmp_path, scene, kind):
    previous = tmp_path / 'previous'
    if kind == 'non_native':
        previous.mkdir()
    else:
        with NativeRun(previous, dict(stage='annotation' if kind == 'wrong_stage' else 'source',
                                      engine='isaac' if kind == 'wrong_engine' else 'mujoco')):
            pass
    doc = source_doc(tmp_path, inputs={'scene': 'scene/scene.json', 'device_profile': 'leader.json',
                                       'resume_dataset': 'previous'})
    if kind == 'source':
        plan = prepare_recipe(doc, scene=scene, tasks=recipe_preparation_registry())
        assert plan.resolved_inputs['resume_dataset']['kind'] == 'native_dataset'
    else:
        with pytest.raises(recipe.RecipeError) as error:
            prepare_recipe(doc, scene=scene, tasks=recipe_preparation_registry())
        assert error.value.code == 'RESUME_INCOMPATIBLE'


def test_recorded_source_in_registered_project_needs_no_leader(tmp_path, scene, monkeypatch):
    from robot_learning_workbench import scene_preparation

    project = Project.create(tmp_path/'projects', 'Recorded source')
    profile = tmp_path/'profile.json'
    profile.write_text('{}')
    monkeypatch.setattr(scene_preparation, 'registered_scene',
                        lambda *_a, **_kw:(scene, {'scene':str(scene.root/'scene.json'), 'engine_config':str(profile)}))
    monkeypatch.setattr(scene_preparation, 'source_inputs', lambda *_a:pytest.fail('unexpected Leader lookup'))
    with NativeRun(tmp_path/'empty', {'stage':'source','engine':'mujoco'}):
        pass
    empty = source_doc(tmp_path, inputs={'scene':str(project.root), 'source_dataset':'empty'})
    with pytest.raises(recipe.RecipeError, match='Source'):
        prepare_recipe(empty, scene=scene, tasks=recipe_preparation_registry())
    with NativeRun(tmp_path/'previous', execution('source')) as run:
        segment = run.segment('recording')
        segment.write_episode(episode(), episode_id='one')
        segment.commit()
    doc = source_doc(tmp_path, inputs={'scene':str(project.root), 'source_dataset':'previous'})
    plan = prepare_recipe(doc, scene=scene, tasks=recipe_preparation_registry())
    assert {'scene_project_binding','scene','source_dataset'} <= plan.resolved_inputs.keys()
    assert not {'device_profile','source_device_configuration','engine_config'} & plan.resolved_inputs.keys()
    verify_prepared_inputs(plan)


def test_scene_object_order_params_and_input_identity_are_fixed(tmp_path,scene):
    objects={n:{'placement':{'function':'placement.random_xy','params':{'frame':'workspace','support':'marker_top'}}} for n in ('cube_blue','cube_red')}
    doc=source_doc(tmp_path,objects);plan=r.prepare_recipe(doc,scene=scene,tasks=recipe_preparation_registry(),inputs={})
    assert plan.object_order==('cube_blue','cube_red') and plan.scene_identity==asdict(scene.identity)
    assert plan.function_bindings['objects.cube_red.placement'].params.object=='cube_red'
    assert plan.output_path==tmp_path/'new' and plan.engine=='mujoco'
    r.verify_prepared_inputs(plan)
    (tmp_path/'leader.json').write_text('{"changed":true}')
    with pytest.raises(r.RecipeError) as error:r.verify_prepared_inputs(plan)
    assert error.value.code=='INPUT_CHANGED'

def test_fixed_request_values_are_separate_from_registered_params(tmp_path,scene):
    obj={'cube_red':{'placement':{'function':'placement.fixed_xy','params':{'frame':'workspace','support':'marker_top','xy_m':[.02,-.24]}}}}
    plan=r.prepare_recipe(source_doc(tmp_path,obj),scene=scene,tasks=recipe_preparation_registry(),inputs={})
    binding=plan.function_bindings['objects.cube_red.placement']
    assert binding.request_fields['xy_m']==(.02,-.24)
    assert not hasattr(binding.params,'xy_m')

def dataset(tmp_path,scene):
    with NativeRun(tmp_path/'data',{'stage':'source','scene_identity':asdict(scene.identity),'active_objects':['cube_red']}):pass

def annotation_doc(tmp_path):
    p=tmp_path/'annotation.yaml';p.write_text('''schema_version: 1
stage: annotation
engine: mujoco
inputs: {dataset: data, scene: scene/scene.json}
functions:
  acceptance: {function: pick_place.annotation, params: {object: cube_red, target: cup}}
execution: {mode: auto}
output: {directory: annotation}
''');return r.read_recipe(p)

def test_acceptance_only_binds_one_grasp_tracker_without_running_it(tmp_path,scene):
    dataset(tmp_path,scene);plan=r.prepare_recipe(annotation_doc(tmp_path),scene=scene,tasks=recipe_preparation_registry(),inputs={})
    assert plan.function_bindings['signals.grasp'].params.object=='cube_red'
    assert plan.function_bindings['signals.grasp'].phase=='post_step'
    assert plan.function_bindings['acceptance'].phase=='episode_end'
    assert len([b for b in plan.function_bindings.values() if b.kind=='tracker'])==1
    assert plan.object_order==()  # recorded initial, never random reset

def test_missing_historical_scene_identity_is_not_latest_fallback(tmp_path,scene):
    with NativeRun(tmp_path/'data',{'stage':'source'}):pass
    with pytest.raises(r.RecipeError):r.prepare_recipe(annotation_doc(tmp_path),scene=scene,tasks=recipe_preparation_registry(),inputs={})

def test_training_preparation_has_no_scene_or_task_requirement(tmp_path):
    data=tmp_path/'official/meta';data.mkdir(parents=True);(data/'info.json').write_text('{"features":{}}')
    (tmp_path/'train.json').write_text('{"policy":{"type":"act"}}')
    p=tmp_path/'train.yaml';p.write_text('''schema_version: 1
stage: train
inputs: {dataset: official, training_config: train.json}
execution: {mode: scratch}
output: {directory: model}
''')
    plan=r.prepare_recipe(r.read_recipe(p),scene=None,tasks=None,inputs={})
    assert plan.scene_identity is None and not plan.function_bindings
    assert 'official_training_validation' in plan.pending_checks

@pytest.mark.parametrize('bad',['object','frame','function','selection'])
def test_bad_refs_and_removed_objects_rejected(tmp_path,scene,bad):
    doc=source_doc(tmp_path)
    data=r._plain(doc.spec)
    if bad=='object':data['objects']={'missing':data['objects']['cube_red']}
    if bad=='frame':data['objects']['cube_red']['placement']['params']['frame']='missing'
    if bad=='function':data['objects']['cube_red']['placement']['function']='unknown.reset'
    if bad=='selection':
        data['functions']={'metrics':{'function':'pick_place.v8_metrics','params':{'object':'cube_blue','target':'cup'}}}
    import yaml
    (tmp_path/'recipe.yaml').write_text(yaml.safe_dump(data,sort_keys=False))
    with pytest.raises(ValueError):r.prepare_recipe(r.read_recipe(tmp_path/'recipe.yaml'),scene=scene,tasks=recipe_preparation_registry(),inputs={})

def test_cli_uses_same_preparation_and_does_not_execute_stage(tmp_path,capsys):
    from robot_learning_workbench.cli import main
    official=tmp_path/'official/meta';official.mkdir(parents=True);(official/'info.json').write_text('{}');(tmp_path/'train.json').write_text('{"policy":{"type":"act"}}')
    p=tmp_path/'train.yaml';p.write_text('''schema_version: 1
stage: train
inputs: {dataset: official, training_config: train.json}
execution: {mode: scratch}
output: {directory: model}
''')
    assert main(['prepare',str(p),'--stage','train'])==0
    result=json.loads(capsys.readouterr().out)
    assert result['status']=='prepared' and 'official_training_validation' in result['pending_checks']
    assert not (tmp_path/'model').exists()

def test_datagen_fixed_contract_is_provenance_not_fake_runtime_identity(tmp_path,scene):
    dataset(tmp_path,scene)
    doc=source_doc(tmp_path,stage='datagen',inputs={'scene':'scene/scene.json','dataset':'data'},
        functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup'}}},
        execution={'seed':1047,'target_successes':2,'max_attempts':4})
    plan=r.prepare_recipe(doc,scene=scene,tasks=recipe_preparation_registry(),inputs={})
    policy=plan.effective_settings['ik_policy_contract']
    assert policy['algorithm']=='pinocchio_dls' and policy['failure_policy']=='best_effort'
    assert 'code_sha256' not in policy and 'datagen_ik_runtime_identity' in plan.pending_checks


def test_targeted_datagen_requires_matching_object_frame_and_explicit_provenance(tmp_path):
    package = targeted_scene(tmp_path)
    inputs(tmp_path, package, 'mujoco', None)
    feedback = dict(evaluations=[dict(dataset_id='evaluation', metadata_sha256='a'*64)],
                    partial=False, label_version=1, object_id='cube_red', frame='workspace', cell=[0, 1])
    def draft(**changes):
        return source_doc(tmp_path, stage='datagen',
            inputs={'scene':'scene/scene.json', 'dataset':'annotation'},
            functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup'}}},
            objects={'cube_red':{'placement':{'function':'placement.random_xy','params':{
                'frame':'workspace','support':'marker_top','rules':'collision_contact',
                'bounds_m':[[-.1,-.1],[.1,.1]]}}}},
            execution=dict(seed=1047, num_episodes=1, max_attempts=4, target_feedback={**feedback, **changes}))
    plan = prepare_recipe(draft(), scene=package, tasks=recipe_preparation_registry())
    assert recipe._plain(plan.effective_settings['execution']['target_feedback']) == feedback
    for bad in ({'extra': 0}, {'evaluations': []}, {'evaluations':[{'dataset_id':'A','metadata_sha256':'bad'}]},
                {'partial': 0}, {'label_version': -1}, {'frame': 'world'}, {'cell': [0, True]},
                {'object_id': 'cube_blue'}):
        with pytest.raises(recipe.RecipeError, match='target_feedback'):
            prepare_recipe(draft(**bad), scene=package, tasks=recipe_preparation_registry())
    region = {key: feedback.pop(key) for key in ('object_id', 'frame', 'cell', 'label_version')}
    region['evaluation_ids'] = ['evaluation']
    before = dict(region, frame='world', label_version=0, evaluation_ids=['evaluation'], cell=[0, 0])
    plan = prepare_recipe(draft(regions=[before, region]), scene=package, tasks=recipe_preparation_registry())
    assert recipe._plain(plan.effective_settings['execution']['target_feedback']['regions']) == [before, region]
    for bad in ([], [dict(region, evaluation_ids=['missing'])], [dict(region, evaluation_ids=[])],
                [dict(before, label_version=-1), region], [region, before]):
        with pytest.raises(recipe.RecipeError, match='target_feedback'):
            prepare_recipe(draft(regions=bad), scene=package, tasks=recipe_preparation_registry())

def test_changed_scene_and_task_code_conflicts(tmp_path,scene):
    doc=source_doc(tmp_path);plan=r.prepare_recipe(doc,scene=scene,tasks=recipe_preparation_registry(),inputs={})
    (tmp_path/'scene/entry.xml').write_text('mutated asset')
    with pytest.raises(r.RecipeError) as ex:r.verify_prepared_inputs(plan)
    assert ex.value.code=='INPUT_CHANGED'

def test_annotation_supplied_scene_is_pinned_even_without_recipe_location(tmp_path,scene):
    dataset(tmp_path,scene);doc=annotation_doc(tmp_path)
    text=doc.raw.decode().replace(', scene: scene/scene.json','');doc.path.write_text(text)
    plan=r.prepare_recipe(r.read_recipe(doc.path),scene=scene,tasks=recipe_preparation_registry(),inputs={})
    assert plan.resolved_inputs['scene']['identity']==asdict(scene.identity)
    (tmp_path/'scene/entry.xml').write_text('changed')
    with pytest.raises(r.RecipeError):r.verify_prepared_inputs(plan)

def test_new_task_module_needs_no_core_change_and_changed_code_is_blocked(tmp_path,scene,monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path));path=tmp_path/'extra_recipe_task.py'
    path.write_text('''from dataclasses import dataclass
from robot_learning_workbench.tasks.registry import FunctionSpec
called=0
@dataclass(frozen=True)
class Params:
 threshold: float=.5
def metrics(sample,*,params):
 global called
 called+=1
 return {"x":1.}
FUNCTIONS={"extra.metrics":FunctionSpec(kind="metrics",stages={"source"},engines={"independent"},params_type=Params,callable=metrics)}
''')
    tasks=load_registry(('robot_learning_workbench.tasks.placement','extra_recipe_task'))
    doc=source_doc(tmp_path,functions={'metrics':{'function':'extra.metrics','params':{'threshold':.2}}})
    plan=r.prepare_recipe(doc,scene=scene,tasks=tasks,inputs={})
    import extra_recipe_task
    assert extra_recipe_task.called==0 and plan.function_bindings['metrics'].params.threshold==.2
    path.write_text(path.read_text()+'\n# changed code identity\n')
    with pytest.raises(r.RecipeError):r.verify_prepared_inputs(plan)

def test_unregistered_policy_is_rejected_by_official_training_before_output(tmp_path):
    from test_learning_training import config
    from robot_learning_workbench.learning.train import training_command
    cfg=config(tmp_path/'model');cfg['policy']['type']='unknown_fixture_policy'
    (tmp_path/'train.json').write_text(json.dumps(cfg))
    path=tmp_path/'train.yaml';path.write_text(__import__('yaml').safe_dump(dict(schema_version=1,stage='train',
        inputs={'dataset':cfg['dataset']['root'],'training_config':'train.json'},execution={'mode':'scratch'},output={'directory':'model'})))
    plan=r.prepare_recipe(r.read_recipe(path))
    with pytest.raises(ValueError)as error:training_command(plan)
    assert error.value.code=='POLICY_UNSUPPORTED' and not (tmp_path/'model').exists()

@pytest.mark.parametrize('mode,active', [('scratch', None), ('finetune', 'policy'), ('resume', 'checkpoint')])
def test_training_prepare_uses_only_active_model_input(tmp_path, mode, active):
    data = tmp_path/'official/meta'
    data.mkdir(parents=True)
    (data/'info.json').write_text('{}')
    (tmp_path/'train.json').write_text(json.dumps({'policy':{'type':'act'}, 'resume':mode == 'resume'}))
    fields = dict(dataset='official', training_config='train.json', policy='missing-initial', checkpoint='missing-step')
    if active:
        fields[active] = 'model'
        (tmp_path/'model').mkdir()
        (tmp_path/'model/config.json').write_text('{"type":"act"}')
    spec = dict(schema_version=1, stage='train', execution={'mode':mode}, inputs=fields,
                input_identities={key:{'sha256':'f'*64} for key in ('policy','checkpoint') if key != active},
                output={'directory':'new'})
    path = tmp_path/'train.yaml'
    path.write_text(yaml.safe_dump(spec))
    plan = prepare_recipe(read_recipe(path))
    assert set(plan.resolved_inputs) & {'policy','checkpoint'} == ({active} if active else set())
    verify_prepared_inputs(plan)
    assert yaml.safe_load(path.read_bytes()) == spec
    if active:
        (tmp_path/'model/config.json').write_text('{"type":"changed"}')
        with pytest.raises(recipe.RecipeError):
            verify_prepared_inputs(plan)


def test_official_train_config_cannot_override_saved_output(tmp_path):
    data=tmp_path/'official/meta';data.mkdir(parents=True);(data/'info.json').write_text('{}')
    (tmp_path/'train.json').write_text(json.dumps({'policy':{'type':'act'},'output_dir':str(tmp_path/'other')}))
    path=tmp_path/'train.yaml';path.write_text('''schema_version: 1
stage: train
inputs: {dataset: official, training_config: train.json}
execution: {mode: scratch}
output: {directory: model}
''')
    with pytest.raises(r.RecipeError) as ex:r.prepare_recipe(r.read_recipe(path),scene=None,tasks=None,inputs={})
    assert ex.value.code=='INPUT_CONFLICT'

def test_official_resume_requires_explicit_checkpoint_before_any_output_change(tmp_path):
    data=tmp_path/'official/meta';data.mkdir(parents=True);(data/'info.json').write_text('{}');(tmp_path/'train.json').write_text('{"policy":{"type":"act"},"resume":true}')
    (tmp_path/'model').mkdir()
    path=tmp_path/'train.yaml';path.write_text('''schema_version: 1
stage: train
inputs: {dataset: official, training_config: train.json}
execution: {mode: resume}
output: {directory: model}
''')
    with pytest.raises(r.RecipeError) as ex:r.prepare_recipe(r.read_recipe(path),scene=None,tasks=None,inputs={})
    assert ex.value.code=='RESUME_INCOMPATIBLE'

def test_official_snapshot_file_symlinks_are_hashed_without_copying(tmp_path):
    model=tmp_path/'snapshot';model.mkdir();blob=tmp_path/'blob';blob.write_bytes(b'fixture weight bytes')
    (model/'model.safetensors').symlink_to(blob)
    artifact=r._artifact(model)
    assert artifact['files']['model.safetensors']==hashlib.sha256(blob.read_bytes()).hexdigest()
    blob.write_bytes(b'changed bytes');assert r._artifact(model)['identity']!=artifact['identity']

def test_pinned_hub_catalog_uses_local_snapshot_without_network_or_scene(tmp_path):
    official=tmp_path/'snapshot/meta';official.mkdir(parents=True);(official/'info.json').write_text('{}');(tmp_path/'train.json').write_text('{"policy":{"type":"act"}}')
    path=tmp_path/'train.yaml';path.write_text('''schema_version: 1
stage: train
inputs: {dataset: 'hf://owner/data', training_config: train.json}
execution: {mode: scratch}
output: {directory: model}
''')
    artifact=r._artifact(official.parent)
    entry={**artifact,'source_uri':'hf://owner/data','revision':'1'*40}
    plan=r.prepare_recipe(r.read_recipe(path),scene=None,tasks=None,inputs={'dataset':entry})
    assert plan.resolved_inputs['dataset']['revision']=='1'*40 and plan.scene_identity is None

def test_orientation_booleans_are_not_coerced_to_rotation_numbers(tmp_path,scene):
    objects={'cube_red':{'placement':{'function':'placement.random_xy','params':{'frame':'workspace','support':'marker_top','orientation':[[True,False,False],[False,True,False],[False,False,True]]}}}}
    with pytest.raises(r.RecipeError):r.prepare_recipe(source_doc(tmp_path,objects),scene=scene,tasks=recipe_preparation_registry(),inputs={})

@pytest.mark.parametrize('kind',['retired_workbench_index','official_policy_projection'])
def test_replay_preparation_requires_native_recording_not_generic_artifact(tmp_path,scene,kind):
    data=tmp_path/'data';data.mkdir()
    if kind=='retired_workbench_index':(data/'dataset.json').write_text('{"dataset_id":"retired","episodes":[]}')
    else:
        (data/'meta').mkdir();(data/'meta/info.json').write_text('{}')
    with pytest.raises(r.RecipeError) as exc:r.prepare_recipe(annotation_doc(tmp_path),scene=scene,tasks=recipe_preparation_registry(),inputs={})
    assert exc.value.code=='INPUT_FORMAT_UNSUPPORTED'

def test_workflow_identity_distinguishes_same_basename(tmp_path, scene, monkeypatch):
    doc = source_doc(tmp_path)
    tasks = recipe_preparation_registry()
    original = r.prepare_recipe(doc, scene=scene, tasks=tasks, inputs={})
    sources = r.workflow_sources(original.effective_settings['code_files'])
    base = Path(r.__file__).parent
    changed = base / 'engines/mujoco/control.py'
    assert sources['robot_learning_workbench/robot/control.py'] == r._sha((base / 'robot/control.py').read_bytes())
    assert sources['robot_learning_workbench/engines/mujoco/control.py'] == r._sha(changed.read_bytes())
    # Change only what the hasher observes, without writing into the source tree.
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda path: read_bytes(path) + (b'\n' if path == changed else b''))
    updated = r.prepare_recipe(doc, scene=scene, tasks=tasks, inputs={})
    assert updated.code_identity != original.code_identity
    assert updated.sha256 != original.sha256
    with pytest.raises(r.RecipeError, match='changed'):
        r.verify_prepared_inputs(original)

@pytest.mark.parametrize('stage', ['annotation', 'datagen', 'simulation_evaluation'])
def test_workflow_inputs_pin_attempt_progress_and_mimic_reference(tmp_path, scene, monkeypatch, stage):
    (tmp_path/'policy').mkdir()
    (tmp_path/'policy/config.json').write_text('{"type":"act"}')
    dataset(tmp_path, scene)
    doc = (
        annotation_doc(tmp_path) if stage == 'annotation' else
        source_doc(tmp_path, stage=stage, inputs={
            'scene': 'scene/scene.json',
            **({'dataset': 'data'} if stage == 'datagen' else {'policy': 'policy'}),
        }, execution={
            'seed': 1047, **({'max_attempts': 2, 'target_successes': 1} if stage == 'datagen' else {'episodes': 1}),
        }, functions={
            'acceptance' if stage == 'datagen' else 'success': {
                'function': 'pick_place.v8_datagen' if stage == 'datagen' else 'pick_place.v8_evaluation',
                'params': {'object': 'cube_red', 'target': 'cup'},
            }
        })
    )
    tasks = recipe_preparation_registry()
    before = r.prepare_recipe(doc, scene=scene, tasks=tasks, inputs={})
    base = Path(r.__file__).parent
    sources = before.effective_settings['code_files']
    changed = base/'attempt_progress.py'
    assert str(changed) in sources
    if stage == 'datagen':
        assert all(str(path) in sources for path in (base/'generation/reference').glob('*.py'))
        changed = base/'generation/reference/data_generator.py'
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda path: read_bytes(path) + (b'\n' if path == changed else b''))
    after = r.prepare_recipe(doc, scene=scene, tasks=tasks, inputs={})
    assert after.code_identity != before.code_identity
    with pytest.raises(r.RecipeError, match='Task code changed') as exc:
        r.verify_prepared_inputs(before)
    assert exc.value.code == 'INPUT_CHANGED'

@pytest.mark.parametrize('shared_source', [
    'real2sim_builder/native_mujoco/model.py', 'scene_contract/so101.py',
    'robot_learning_workbench/engines/common.py',
    'robot_learning_workbench/ipc.py', 'robot_learning_workbench/preview.py',
    'robot_learning_workbench/recipe_inputs.py', 'robot_learning_workbench/tasks/geometry2d.py',
    'real2sim_builder/mujoco_renderer.py',
])
def test_workflow_identity_freezes_moved_implementation(tmp_path, scene, monkeypatch, shared_source):
    doc = source_doc(tmp_path)
    before = r.prepare_recipe(doc, scene=scene, tasks=recipe_preparation_registry(), inputs={})
    files = before.effective_settings['code_files']
    changed = next(Path(path) for path in files if path.endswith('/' + shared_source))
    assert r.workflow_sources(files)[shared_source] == r._sha(changed.read_bytes())

    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda path: read_bytes(path) + (b'\n' if path == changed else b''))
    with pytest.raises(r.RecipeError, match='Task code changed'):
        r.verify_prepared_inputs(before)
    after = r.prepare_recipe(doc, scene=scene, tasks=recipe_preparation_registry(), inputs={})
    assert after.code_identity != before.code_identity

@pytest.mark.parametrize('stage', ['convert', 'merge', 'train', 'offline_validation'])
def test_prepare_pins_publication_for_dataset_consumers(tmp_path, stage):
    import yaml

    official = tmp_path / 'official/meta'
    official.mkdir(parents=True)
    (official / 'info.json').write_text('{}')
    (tmp_path / 'config.json').write_text('{"policy": {"type": "act"}}')
    policy = tmp_path / 'policy'
    policy.mkdir()
    (policy / 'config.json').write_text('{"type": "act"}')
    for root in ('source-a', 'source-b'):
        with NativeRun(tmp_path / root, {'stage': 'source'}):
            pass
    inputs = {
        'convert': {'dataset': 'source-a'},
        'merge': {'datasets': ['source-a', 'source-b']},
        'train': {'dataset': 'official', 'training_config': 'config.json'},
        'offline_validation': {'dataset': 'official', 'policy': 'policy'},
    }
    path = tmp_path / 'consumer.yaml'
    path.write_text(yaml.safe_dump({
        'schema_version': 1, 'stage': stage, 'inputs': inputs[stage],
        'execution': {'mode': 'scratch'} if stage == 'train' else {},
        'output': {'directory': 'result'},
    }))
    plan = r.prepare_recipe(r.read_recipe(path))
    sources = r.workflow_sources(plan.effective_settings['code_files'])
    publication = Path(r.__file__).parent / 'data/publication.py'
    assert sources['robot_learning_workbench/data/publication.py'] == hashlib.sha256(publication.read_bytes()).hexdigest()
    assert 'real2sim_builder/native_mujoco/replay.py' not in sources

def test_prepare_pins_native_replay_for_mujoco_annotation(tmp_path, scene):
    from real2sim_builder.native_mujoco import replay

    dataset(tmp_path, scene)
    annotation = r.prepare_recipe(annotation_doc(tmp_path), scene=scene, tasks=recipe_preparation_registry())
    source = r.prepare_recipe(source_doc(tmp_path), scene=scene, tasks=recipe_preparation_registry())
    replay_key = 'real2sim_builder/native_mujoco/replay.py'
    digest = hashlib.sha256(Path(replay.__file__).read_bytes()).hexdigest()
    assert r.workflow_sources(annotation.effective_settings['code_files'])[replay_key] == digest
    assert replay_key not in r.workflow_sources(source.effective_settings['code_files'])


# Revision inputs

@pytest.mark.parametrize('stage',['annotation','datagen'])
@pytest.mark.parametrize('role',['all','train','val'])
def test_prepared_pipeline_consumes_only_selected_whole_episodes(tmp_path,datagen_settings_scene,stage,role):
    kind='source'if stage=='annotation'else'annotation';workspace=tmp_path/'space'
    settings=execution(kind);settings.update(scene_identity=asdict(datagen_settings_scene.identity),single_task='Put red cube in cup 1.')
    with native.NativeRun(workspace/kind/'demo',settings)as owner:
        segment=owner.segment('one')
        for i in range(3):
            segment.write_episode(annotated_episode() if kind=='annotation' else episode(6),episode_id=f'e{i}',
                                  metadata={'source_lineage':ancestor(f'original-{i}')} if kind=='annotation' else {})
        segment.commit()
    if role=='all':selected=save_revision(workspace,owner.root,'selected',exclude=['e1'])['all']
    else:selected=save_revision(workspace,owner.root,'selected',splits={'train':['e0','e1'],'val':['e2']})[role]
    import yaml
    if stage=='annotation':
        original_doc=revision_inputs_annotation_doc(tmp_path);data=yaml.safe_load(original_doc.path.read_text());data['inputs']['dataset']=str(selected.root)
        original_doc.path.write_text(yaml.safe_dump(data));doc=recipe.read_recipe(original_doc.path)
    else:
        doc=datagen_settings_source_doc(tmp_path,stage=stage,inputs={'scene':'scene/scene.json','dataset':str(selected.root)},
            functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup'}}},
            execution={'seed':42,'num_episodes':20,'max_attempts':40})
    plan=recipe.prepare_recipe(doc,scene=datagen_settings_scene,tasks=registry())
    path=plan.resolved_inputs['dataset']['path']
    assert path==str(selected.root)
    assert [e.episode_id for e in native.load_catalog(path).episodes]==({'all':['e0','e2'],'train':['e0','e1'],'val':['e2']}[role])
    assert plan.effective_settings['execution']['single_task']=='Put red cube in cup 1.'
    recipe.verify_prepared_inputs(plan)
    trimmed=save_revision(workspace,selected.root,'trim',frame_ranges={selected.episodes[0].episode_id:(1,6)})[role]
    import yaml
    data=yaml.safe_load(doc.path.read_text());data['inputs']['dataset']=str(trimmed.root);doc.path.write_text(yaml.safe_dump(data))
    with pytest.raises(recipe.RecipeError)as error:recipe.prepare_recipe(recipe.read_recipe(doc.path),scene=datagen_settings_scene,tasks=registry())
    assert error.value.code=='REPLAY_INITIAL_UNAVAILABLE'

def test_curated_datagen_materializes_only_selected_episodes_and_frames(tmp_path):
    from robot_learning_workbench.data.lerobot import materialize
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    workspace=tmp_path/'space';original=revision_inputs_dataset(workspace/'datagen/demo','datagen')
    selected=save_revision(workspace,original.root,'train',exclude=['e1'],frame_ranges={'e0':(1,4)})['all']
    output=materialize(selected,tmp_path/'official')
    final=LeRobotDataset('workbench/native',root=output,video_backend='pyav')
    assert final.num_episodes==2 and len(final)==9
    assert [e.episode_id for e in native.load_catalog(selected.root).episodes]==['e0','e2']


# Single task

TASK='Pick the red cube and place it in cup 1.'

@pytest.mark.parametrize('stage',['annotation','datagen'])
def test_preparation_inherits_source_task_without_another_recipe_field(tmp_path,datagen_settings_scene,stage):
    with native.NativeRun(tmp_path/'data',{'stage':'source'if stage=='annotation'else'annotation','scene_identity':asdict(datagen_settings_scene.identity),'active_objects':['cube_red'],'single_task':TASK}) as owner:
        if stage == 'datagen':
            segment = owner.segment('one')
            segment.write_episode(annotated_episode(), episode_id='demo')
            segment.commit()
    doc=revision_inputs_annotation_doc(tmp_path)if stage=='annotation'else datagen_settings_source_doc(tmp_path,stage=stage,inputs={'scene':'scene/scene.json','dataset':'data'},functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup'}}},execution={'seed':42,'num_episodes':20,'max_attempts':40})
    plan=recipe.prepare_recipe(doc,scene=datagen_settings_scene,tasks=registry())
    assert plan.effective_settings['execution']['single_task']==TASK
    assert 'single_task'not in doc.spec.execution


# Teleop contract

def test_retired_numeric_recipe_fields_are_not_kept_as_hidden_defaults(tmp_path):
    from robot_learning_workbench.recipe import read_recipe
    path,_,data=session_recipe(tmp_path)
    for key in('max_command_step_rad','max_follow_error_rad'):
        data['execution']={'device_source':'memory',key:.1};path.write_text(yaml.safe_dump(data))
        with pytest.raises(ValueError,match='unknown'):read_recipe(path)


# Workspace outputs

def test_stage_output_suggestions_never_create_or_move_data(tmp_path):
    from robot_learning_workbench.ui.paths import output_path,input_directory
    for stage, group in [
        ('source', 'source'), ('teleoperation', 'source'), ('annotation', 'annotation'),
        ('datagen', 'datagen'), ('curation', 'curation'), ('convert', 'dataset'),
        ('merge', 'dataset'), ('train', 'policy'), ('simulation_evaluation', 'evaluation'),
        ('scene', 'scenes'), ('offline_validation', 'evaluation'), ('real_evaluation', 'evaluation'),
        ('capture', 'evaluation'), ('precision_calibration', 'evaluation'), ('real_sim', 'evaluation'),
    ]:
        path=output_path(tmp_path,stage,'named-run')
        assert path==tmp_path/group/'named-run' and not path.exists()
    assert input_directory(tmp_path,'annotation','dataset')==tmp_path/'source'
    assert input_directory(tmp_path,'datagen','dataset')==tmp_path/'annotation'
    assert input_directory(tmp_path,'train','dataset')==tmp_path/'dataset'
    assert input_directory(tmp_path,'simulation_evaluation','policy')==tmp_path/'policy'
    assert input_directory(tmp_path,'hub_upload','artifact')==tmp_path/'dataset'
    assert input_directory(tmp_path,'real_evaluation','scene')==tmp_path/'scenes'
    assert input_directory(tmp_path,'custom_stage','configuration')==tmp_path
    for stage in ('hub_download', 'hub_upload', 'paired_session'):
        with pytest.raises(KeyError):
            output_path(tmp_path, stage)
    for name in ('../escape','/absolute','a/b','..'):
        with pytest.raises(ValueError):output_path(tmp_path,'source',name)

# Names used by fixtures imported from the original sections.
datagen_settings_scene = scene
datagen_settings_source_doc = source_doc
registry = recipe_preparation_registry
revision_inputs_annotation_doc = annotation_doc


@pytest.mark.parametrize('episodes', [1, 3, 0])
def test_real_rollout_recipe_episode_count(tmp_path, episodes):
    path = tmp_path / 'real.yaml'
    doc = dict(schema_version=1, stage='real_evaluation', inputs=dict(policy='checkpoint', device_profile='device'),
               execution=dict(mode='observe_only', episodes=episodes), output=dict(directory='evaluation'))
    path.write_text(yaml.safe_dump(doc))
    if episodes:
        assert read_recipe(path).spec.execution['episodes'] == episodes
    else:
        with pytest.raises(ValueError, match='positive integer'):
            read_recipe(path)


def test_prepare_reports_deleted_dataset_field_and_path(tmp_path):
    from robot_learning_workbench.recipe import RecipeError

    path = tmp_path / 'train.yaml'
    path.write_text("""schema_version: 1
stage: train
inputs: {dataset: deleted, training_config: config.json}
execution: {mode: scratch}
output: {directory: output}
""")
    with pytest.raises(RecipeError, match='필수 입력 경로 누락') as raised:
        prepare_recipe(read_recipe(path))
    assert raised.value.code == 'INPUT_MISSING'
    assert raised.value.issues[0].field == 'inputs.dataset'
    assert str(tmp_path / 'deleted') in str(raised.value)
    assert not (tmp_path / 'output').exists()


@pytest.mark.parametrize('invalid', [{}, {'duration_s': 0}, {'duration_s': float('inf')},
                                     {'duration_s': 5,'episodes': 1, 'strategy': 'unknown'}, {'duration_s': 5,'mode':'offline'}])
def test_base_duration_and_legacy_separation(tmp_path, invalid):
    path = tmp_path / 'base.yaml'
    doc = dict(schema_version=1, stage='real_evaluation', inputs=dict(policy='p', device_profile='d'),
               execution=dict(strategy='base',mode='observe_only',enable_motion=False), output=dict(directory='out'))
    path.write_text(yaml.safe_dump(doc | {'execution':doc['execution'] | invalid}))
    with pytest.raises(ValueError):
        read_recipe(path)
    doc['execution']['duration_s'] = 1.5
    path.write_text(yaml.safe_dump(doc))
    assert read_recipe(path).spec.execution['duration_s'] == 1.5


def test_real_eval_removes_only_explicitly_inactive_options(tmp_path):
    doc = dict(schema_version=1, stage='real_evaluation', inputs=dict(policy='p', device_profile='d'),
               execution=dict(mode='observe_only', enable_motion=False, duration_s=5, episodes=1,
                              max_frames=10, timeout_s=4), output=dict(directory='out'))
    with pytest.raises(r.RecipeError, match='strategy|episodes'):
        read_recipe(save(tmp_path, yaml.safe_dump(doc)))
    for strategy in ('base','episodic'):
        doc['execution']['strategy'] = strategy
        raw = yaml.safe_dump(doc)
        opts = read_recipe(save(tmp_path, raw)).spec.execution
        assert set(opts) == set(doc['execution']) - (
            {'episodes', 'max_frames', 'timeout_s'} if strategy == 'base' else {'duration_s'})
        assert (tmp_path/'recipe.yaml').read_text() == raw


def test_normalized_source_aliases_are_lossless_and_isaac_check_is_lazy(tmp_path, monkeypatch, scene):
    monkeypatch.setenv('ISAACLAB_ROOT', str(tmp_path/'no-lab'))
    data = yaml.safe_load(source_yaml())
    data['execution'].update(num_episodes=2, env_num=3, num_envs=3)
    data['objects']['red']['placement']['params']['xy_m'] = [1, 2]
    raw = yaml.safe_dump(data)
    doc = read_recipe(save(tmp_path, raw))
    assert doc.raw == raw.encode() and doc.spec.execution == {'num_episodes':2,'env_num':3}
    assert 'xy_m' not in doc.spec.objects['red']['placement']['params']
    prepare_recipe(source_doc(tmp_path, {}), scene=scene, tasks=recipe_preparation_registry())
    data['engine'] = 'isaaclab'
    with pytest.raises(r.RecipeError, match='ISAACLAB_ROOT'):
        prepare_recipe(read_recipe(save(tmp_path, yaml.safe_dump(data))))
    for fields, inputs in (({'num_envs':1}, {}), ({'env_num':True,'num_envs':1}, {}),
                           ({'resume':True}, {}), ({}, {'resume_dataset':'previous'})):
        invalid = deepcopy(data)
        invalid['execution'].update(fields)
        invalid['inputs'].update(inputs)
        with pytest.raises(r.RecipeError, match='env_num|num_episodes'):
            read_recipe(save(tmp_path, yaml.safe_dump(invalid)))
    data['inputs']['resume_dataset'] = 'previous'
    del data['execution']['episodes']
    data['execution']['resume'] = True
    with pytest.raises(r.RecipeError, match='resume_dataset'):
        read_recipe(save(tmp_path, yaml.safe_dump(data)))


def test_unbound_pipeline_cannot_borrow_another_devices_default_p2(tmp_path):
    from types import SimpleNamespace
    from robot_learning_workbench.robot.effective_profile import pipeline_profile
    wrong = tmp_path/'devices/so-101-device/effective_calibration.json'
    wrong.parent.mkdir(parents=True)
    wrong.write_text('{}')
    package = SimpleNamespace(root=tmp_path/'scenes/old/exports/initial', files=[])
    assert pipeline_profile(package, tmp_path/'devices/current/follower.json') is None


def test_missing_calibration_set_never_falls_back_to_a_neighbour(tmp_path):
    from types import SimpleNamespace
    from robot_learning_workbench.robot.effective_profile import pipeline_profile
    folder = tmp_path/'devices/hand'
    folder.mkdir(parents=True)
    config = folder/'capture.yaml'
    config.write_text(yaml.safe_dump({'calibration_set':dict(path='../../calibration/arm/r001/calibration.json',
                                                              set_id='arm', revision='r001', sha256='0'*64)}))
    (folder/'effective_calibration.json').write_text('{}')
    with pytest.raises(ValueError, match='보정'):
        pipeline_profile(SimpleNamespace(root=tmp_path, files=[]), folder/'leader.json', configuration=config)
