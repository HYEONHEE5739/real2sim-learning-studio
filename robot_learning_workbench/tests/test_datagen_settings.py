"""DataGen inherits Annotation physics; an explicit conflicting file is not ignored."""
from copy import deepcopy
from dataclasses import asdict,replace
from importlib import import_module
import json
import pytest
from robot_learning_workbench import recipe
from robot_learning_workbench.data.native import NativeRun,load_catalog
from robot_learning_workbench.robot.calibration import JOINTS
from test_recipe_preparation import scene,source_doc,registry


def inputs(tmp_path,scene,engine,declared):
    settings={'initial_joint_rad':[0.]*6,'active_object_ids':['cube_red'],
              'object_physics':{'cube_red':{'mass_kg':.05,'material':{'static_friction':1.,'dynamic_friction':1.,'restitution':0.}}}}
    if engine=='isaac':settings['isaac']={'physics_timestep_s':1/300,'decimation':10}
    execution={'stage':'annotation','engine':engine,'scene_identity':asdict(scene.identity),
               'model_config':settings,'active_objects':['cube_red'],'partition':'unpartitioned',
               'recording':dict(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30,resolution=[640,480])}
    with NativeRun(tmp_path/'annotation',execution)as owner:pass
    values={'scene':'scene/scene.json','dataset':str(owner.root)}
    if declared is not None:
        override=deepcopy(settings);declared(override)
        path=tmp_path/'engine.json';path.write_text(json.dumps(override));values['engine_config']=str(path)
    doc=source_doc(tmp_path,stage='datagen',engine='isaaclab'if engine=='isaac'else engine,inputs=values,
        functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup'}}},
        execution={'seed':1047,'num_episodes':1,'max_attempts':2})
    plan=recipe.prepare_recipe(doc,scene=scene,tasks=registry())
    return plan,load_catalog(owner.root)


@pytest.mark.parametrize(('selected', 'recorded', 'recipe_value', 'recorded_value'), [
    ('isaac', 'mujoco', 'isaaclab', 'mujoco'),
    ('mujoco', 'isaac', 'mujoco', 'isaaclab'),
])
def test_datagen_engine_mismatch_identifies_recipe_fix(tmp_path, scene, selected, recorded,
                                                   recipe_value, recorded_value):
    plan, _ = inputs(tmp_path, scene, recorded, None)
    module = import_module('robot_learning_workbench.engines.' + selected + '.datagen')
    with pytest.raises(recipe.RecipeError) as error:
        module.load_inputs(replace(plan, engine=selected))
    assert error.value.code == 'INPUT_CONFLICT'
    assert '02 Annotation' in str(error.value)
    assert f'engine: {recipe_value}' in str(error.value)
    assert f'engine: {recorded_value}' in str(error.value)
    assert not plan.output_path.exists()


@pytest.mark.parametrize('engine',['mujoco','isaac'])
@pytest.mark.parametrize('field',['mass_kg','dynamic_friction'])
def test_both_datagen_loaders_reject_conflicting_explicit_physics_before_source_selection(tmp_path,scene,engine,field,monkeypatch):
    def change(cfg):
        target=cfg['object_physics']['cube_red']
        if field=='dynamic_friction':target=target['material']
        target[field]=.2
    plan,catalog=inputs(tmp_path,scene,engine,change)
    module=import_module('robot_learning_workbench.engines.'+engine+'.datagen')
    from robot_learning_workbench.tasks import execution
    def source_selection(*args):raise AssertionError('Explicit engine_config was ignored before source selection')
    monkeypatch.setattr(execution,'mimic_objects',source_selection)
    if engine=='isaac':monkeypatch.setattr(module,'model_identity',lambda *args:catalog.execution.get('model_sha256'))
    with pytest.raises(recipe.RecipeError)as error:module.load_inputs(plan)
    assert error.value.code=='INPUT_CONFLICT'and error.value.effect=='not_started'
    assert field in str(error.value)and 'inputs.engine_config'in str(error.value)
    assert not plan.output_path.exists()


@pytest.mark.parametrize('engine',['mujoco','isaac'])
@pytest.mark.parametrize('explicit',[False,True])
def test_inherited_settings_work_without_override_and_accept_equivalent_explicit_settings(tmp_path,scene,engine,explicit):
    from robot_learning_workbench.data.recording import datagen_settings
    def equivalent(cfg):
        cfg['package_root']='/different/local/package/location'
        cfg['initial_joint_rad']=dict(zip(JOINTS,cfg['initial_joint_rad']))
        cfg['active_object_ids']+=['cube_blue','cube_green']
    plan,catalog=inputs(tmp_path,scene,engine,equivalent if explicit else None)
    before=recipe._plain(catalog.execution);declared=recipe._plain(plan.input_documents)
    settings=recipe._plain(datagen_settings(plan,catalog))
    assert settings['object_physics']==before['model_config']['object_physics']
    assert settings['active_object_ids']==['cube_red']
    assert recipe._plain(catalog.execution)==before and recipe._plain(plan.input_documents)==declared
    assert not plan.output_path.exists()


@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_missing_recorded_settings_cannot_fall_back_to_a_new_config(tmp_path,scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings
    plan,catalog=inputs(tmp_path,scene,engine,lambda cfg:None)
    changed=dict(catalog.execution);changed.pop('model_config')
    with pytest.raises(recipe.RecipeError,match='model_config'):
        datagen_settings(plan,replace(catalog,execution=changed))


@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_runtime_rechecks_a_conflicting_plan_even_when_input_binding_already_exists(tmp_path,scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings
    plan,catalog=inputs(tmp_path,scene,engine,lambda cfg:None)
    documents=recipe._plain(plan.input_documents);documents['engine_config']['decimation'if engine=='mujoco'else'isaac']=(20 if engine=='mujoco'else{'physics_timestep_s':1/600,'decimation':20})
    if engine=='mujoco':documents['engine_config']['physics_timestep_s']=1/600
    with pytest.raises(recipe.RecipeError,match='decimation'):
        datagen_settings(replace(plan,input_documents=documents),catalog)


@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_equivalent_angle_representation_does_not_drop_an_extra_joint(tmp_path,scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings
    plan,catalog=inputs(tmp_path,scene,engine,lambda cfg:cfg['initial_joint_rad'].append(0.))
    with pytest.raises(recipe.RecipeError,match='initial_joint_rad'):
        datagen_settings(plan,catalog)


@pytest.mark.parametrize('engine',['mujoco','isaac'])
def test_recorded_model_must_contain_each_selected_active_object(tmp_path,scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings
    plan,catalog=inputs(tmp_path,scene,engine,None)
    changed=recipe._plain(catalog.execution)
    changed['model_config']['active_object_ids']=[]
    with pytest.raises(ValueError,match='[Aa]ctive'):
        datagen_settings(plan,replace(catalog,execution=changed))


@pytest.mark.parametrize('engine',['isaac','mujoco'])
def test_extra_dynamic_object_survives_annotation_to_generation(tmp_path,scene,engine):
    from robot_learning_workbench.data.recording import datagen_settings,replay_settings
    plan,catalog=inputs(tmp_path,scene,engine,None)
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


def test_registered_datagen_uses_annotation_physics_without_a_placement_override(tmp_path, scene, monkeypatch):
    from pathlib import Path
    from robot_learning_workbench import scene_preparation
    from robot_learning_workbench.data.recording import datagen_settings

    _, catalog = inputs(tmp_path, scene, 'mujoco', None)
    project = tmp_path / 'selected-project'
    project.mkdir()
    (project / 'project.yaml').write_text('schema: real2sim.project/1\nid: selected\n')
    profile = tmp_path / 'registered-physics.json'
    profile.write_text(json.dumps(catalog.execution['model_config']))
    monkeypatch.setattr(scene_preparation, 'registered_scene',
                        lambda *_args, **_kwargs: (scene, {
                            'scene': str(scene.root / 'scene.json'), 'engine_config': str(profile),
                        }))
    monkeypatch.setattr(recipe, '_scene_project_binding', lambda *_args, **_kwargs: {})
    doc = source_doc(tmp_path, stage='datagen', engine='mujoco',
                     inputs={'scene': str(project), 'dataset': str(catalog.root)},
                     functions={'acceptance': {'function': 'pick_place.v8_datagen',
                                               'params': {'object': 'cube_red', 'target': 'cup'}}},
                     execution={'seed': 1047, 'num_episodes': 1, 'max_attempts': 2})
    plan = recipe.prepare_recipe(doc, scene=scene, tasks=registry())
    assert 'engine_config' not in plan.input_documents
    assert datagen_settings(plan, catalog).active_object_ids == ['cube_red']
