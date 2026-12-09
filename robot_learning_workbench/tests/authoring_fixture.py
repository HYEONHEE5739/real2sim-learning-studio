import copy,json
import shutil
from types import SimpleNamespace

import yaml
from pathlib import Path
import numpy as np
import pytest
from real2sim_builder.project import Project,Candidate
from real2sim_builder.files import write,sha
from real2sim_builder.evidence import import_robot,copy_input
from real2sim_builder.scene import empty,value
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.tasks.placement import SurfaceParams, validate_params
from robot_learning_workbench.tasks.registry import load_registry


def candidate_fixture(tmp_path):
    project=Project.create(tmp_path/'projects','Static candidate fixture');model=tmp_path/'robot.urdf'
    links=['base']+['link'+str(i)for i in range(6)]
    body=''.join('<link name="'+n+'"><visual><geometry><box size="0.025 0.025 0.04"/></geometry></visual></link>'for n in links)
    for i,n in enumerate(JOINTS):body+='<joint name="'+n+'" type="revolute"><parent link="'+links[i]+'"/><child link="'+links[i+1]+'"/><origin xyz="0 0 0.04" rpy="0 0 0"/><axis xyz="0 1 0"/><limit lower="-2" upper="2" effort="10" velocity="1"/></joint>'
    model.write_text('<robot name="fixture">'+body+'</robot>');mapping={'joint_order':list(JOINTS),'output':'urdf_joint_radian','fixture':True}
    import_robot(project,model,joints=dict.fromkeys(JOINTS,0));scene=project.scene
    from real2sim_builder.calibration.geometry import link_transforms
    fk=link_transforms(model,dict.fromkeys(JOINTS,0))
    for obj in scene['objects']:
        if obj.get('link'):obj['link_local_pose']=(np.linalg.inv(fk[obj['link']])@np.asarray(obj['pose']['value'])).tolist()
    scene['robot_model']={'format':'urdf','path':copy_input(project,model,'models'),'model_sha256':sha(model),'joint_names':list(JOINTS),'mapping':mapping}
    t=np.eye(4);t[:3,:3]=[[1,0,0],[0,-1,0],[0,0,-1]];t[:3,3]=[0,0,.8]
    scene['cameras']=[dict(id=n,frame='world',pose=value(t.tolist(),'estimated'),K=value([[500.,0,320.],[0,500.,240.],[0,0,1]],'estimated'),resolution=[640,480],distortion=value([0.]*5,'estimated'))for n in('side','wrist')]
    project.save_scene(scene);candidate=Candidate.create(project,'candidate_one');return project,candidate,model,mapping


REPOSITORY = Path(__file__).resolve().parents[2]

POSE_REVISION = 'refit_001-fingertip-contact-review'

def saved_device_recipe():
    path = REPOSITORY / 'workbench_runs/devices/so-101-device/capture.yaml'
    recipe = yaml.safe_load(path.read_text())
    recipe['inputs'] = {key:str((path.parent/value).resolve()) for key,value in recipe['inputs'].items()}
    return recipe

def copy_pose_revision(project):
    from real2sim_builder.registration import register_export

    source = REPOSITORY / 'workbench_runs/scenes/colorblock-pickplace/exports' / POSE_REVISION
    destination = project.root / 'exports' / POSE_REVISION
    shutil.copytree(source, destination)
    return destination / 'scene.json', register_export(project, destination)

def observation_recipe(tmp_path,engine='mujoco'):
    project=Project.create(tmp_path/'projects','Scene observation')
    config=saved_device_recipe()
    inputs={k:v for k,v in config['inputs'].items()if not k.startswith('leader')}
    scene, record = copy_pose_revision(project)
    engine_key = 'isaac' if engine == 'isaaclab' else engine
    inputs.update(project=str(project.root), scene=str(scene),
                  engine_config=str(project.root / record['engine_profiles'][engine_key]['pose']))
    data={'schema_version':1,'stage':'paired_session','engine':engine,'inputs':inputs,'execution':{'device_source':'memory'},'output':{'directory':str(tmp_path/'observation')}}
    path=tmp_path/'observation.yaml';path.write_text(yaml.safe_dump(data));return path,project,data


def contact_placement_plan(second_xy):
    """Build identical Scene and binding inputs for both engine placements."""
    def frame(x, y, z, parent='world'):
        pose = np.eye(4)
        pose[:3, 3] = [x, y, z]
        return {'parent': parent, 'T_parent_from_frame': pose.tolist(), 'state': 'reference'}

    def box(name, role, size):
        return {'role': role, 'frame_id': name, 'task_geometry': {'dimensions_m': size}, 'collision': {
            'kind': 'primitive', 'primitive': 'box', 'dimensions_m': size,
        }}

    scene = SimpleNamespace(scene={
        'frames': {'world': frame(0, 0, 0, None), 'desk': frame(0, 0, 0),
                   'red': frame(-.12, 0, .022), 'blue': frame(0, 0, .022), 'cup': frame(0, .11, .05)},
        'objects': {'desk': box('desk', 'support_surface', [.4, .4, .02]),
                    'red': box('red', 'task_object', [.024]*3),
                    'blue': box('blue', 'task_object', [.024]*3),
                    'cup': box('cup', 'receptacle', [.05, .05, .08])},
        'supports': {'desk': {'object_id': 'desk', 'placement_frame_id': 'world'}},
    })
    tasks = load_registry(('robot_learning_workbench.tasks.placement',))
    bindings = {}
    for name, xy in [('red', (0., 0.)), ('blue', second_xy)]:
        params = SurfaceParams(name, 'world', 'desk', min_center_distance_m=.05)
        validate_params(params, scene)
        bindings[f'objects.{name}.placement'] = SimpleNamespace(
            name='placement.surface_random_xy' if name == 'red' else 'placement.surface_fixed_xy',
            kind='placement', params=params, request_fields={} if name == 'red' else {'xy_m': xy},
        )
    return SimpleNamespace(scene=scene, object_order=('red', 'blue'), tasks=tasks, function_bindings=bindings)
