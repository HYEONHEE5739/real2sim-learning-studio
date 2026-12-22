import copy,json
import math,hashlib
from tempfile import TemporaryDirectory
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace

import yaml
from pathlib import Path
import numpy as np
import pytest
from real2sim_builder.project import Project,Candidate
from real2sim_builder.files import read,write,sha
from real2sim_builder.evidence import import_robot,copy_input
from real2sim_builder.scene import empty,value
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.robot import calibration as c
from robot_learning_workbench.robot.calibration import PrecisionMapper,load_profile,native_from_raw,review_joint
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


def observation_recipe(tmp_path, engine='mujoco', *, with_leader=False):
    """Publish a synthetic Native revision and matching memory-only devices."""
    from real2sim_builder.export import export_revision
    from robot_learning_workbench.robot.effective_profile import configuration_mapping
    from robot_learning_workbench.robot.registration import bind_configuration, save_configuration

    workspace, project, _ = native_project(tmp_path)
    scene = project.scene
    model = project.root/scene['robot_model']['path']
    cameras = tmp_path/'cameras.json'
    write(cameras, {'cameras': {name: dict(index_or_path='memory:'+name, width=640, height=480, fps=30)
                                for name in ('side','wrist')}})
    inputs = dict(robot_model=str(model), camera_config=str(cameras))
    for role, prefix in (('follower', ''), ('leader', 'leader_')):
        if prefix and not with_leader:
            continue
        device, profile = fake_device_inputs(tmp_path, role)
        data = json.loads(Path(profile).read_text())
        data['urdf_sha256'] = sha(model)
        for joint, entry in data['joints'].items():
            entry['limits'] = scene['robot_model']['mapping']['profile']['joints'][joint]['limits']
        write(Path(profile), data)
        inputs[prefix+'device_profile'], inputs[prefix+'calibration_profile'] = device, profile
    config = dict(schema_version=1, stage='capture_session', inputs=inputs, execution={'device_source':'memory'},
                  output={'directory':str(tmp_path/'session')})
    path = save_configuration(workspace, 'Synthetic devices', config)
    mapping = configuration_mapping(path)
    scene['robot_model']['mapping'] = mapping
    if with_leader:
        bind_configuration(project.root, path, workspace)
    project.save_scene(scene)
    write(project.root/'working/validation/report.json', dict(passed=False,input_signature=project.signature()))
    folder = project.root/'exports'/'native'
    export_revision(project, destination=folder, allow_unvalidated=True, native_options={'initial_joint_rad':[0.]*6})
    project = Project(project.root)
    record, = project.info['execution_packages']
    key = 'isaac' if engine=='isaaclab' else engine
    data = dict(schema_version=1, stage='paired_session', engine=engine,
                inputs=dict(inputs, project=str(project.root), scene=str(folder/'scene.json'),
                            engine_config=str(project.root/record['engine_profiles'][key]['pose'])),
                execution=config['execution'], output={'directory':str(tmp_path/'observation')})
    recipe=tmp_path/'observation.yaml'
    recipe.write_text(yaml.safe_dump(data))
    return recipe,project,data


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


def export_project(tmp_path):
    workspace=tmp_path/'workspace';project=Project.create(workspace/'scenes','Export review')
    scene=empty('Export review')
    for name,role,size,z in(('table','support_surface',[1.,.8,.04],-.02),('block','manipulable_object',[.06]*3,.03)):
        pose=np.eye(4);pose[2,3]=z
        scene['objects'].append({'id':name,'role':role,'frame':'world','pose':value(pose.tolist(),'measured'),'dimensions':value(size,'measured'),
            'visual':{'type':'box'},'collision':{'type':'box'},'color':value([.5,.2,.1],'measured'),'physics':{'mass_kg':value(None),'friction':value(.1,'measured')}})
    pose=np.eye(4);pose[:3,:3]=[[1,0,0],[0,-1,0],[0,0,-1]];pose[2,3]=1
    for name in('side','wrist'):
        scene['cameras'].append({'id':name,'camera_type':name,'frame':'world','pose':value(pose.tolist(),'calibrated'),'K':value([[640.,0,320.],[0,640.,240.],[0,0,1]],'calibrated'),
            'resolution':[640,480],'distortion':value([0.]*5,'calibrated')})
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',{'passed':False,'input_signature':project.signature(),'scope':'synthetic unvalidated review'})
    return workspace,project


def native_project(tmp_path, *, articulated=False):
    from real2sim_builder.evidence import import_robot
    from scene_contract.so101 import PrecisionMapper
    workspace,project=export_project(tmp_path)
    _,mapper=bound('follower')
    profile=copy.deepcopy(mapper.profile)
    profile.pop('runtime_model_binding',None)
    model=project.root/'input/robot.urdf'
    mesh=project.root/'input/tetra.obj'
    mesh.write_text('v 0 0 0\nv .025 .001 .001\nv .001 .025 .001\nv .001 .001 .025\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n')
    if articulated:
        # Closed rectangular shells give observable edges on all six moving links.
        vertices = [(x,y,z) for z in (-.018,.018) for y in (-.014,.014) for x in (.012,.085)]
        faces = [(1,3,4,2),(5,6,8,7),(1,2,6,5),(3,7,8,4),(1,5,7,3),(2,4,8,6)]
        mesh.write_text(''.join(f'v {x} {y} {z}\n' for x,y,z in vertices)
                        + ''.join(f'f {a} {b} {c}\nf {a} {c} {d}\n' for a,b,c,d in faces))
    links=['base','shoulder','upper_arm','forearm','wrist','gripper','jaw']
    text=['<robot name="synthetic">']
    for name in links:
        text.append('<link name="'+name+'"><inertial><mass value=".1"/><inertia ixx=".0001" ixy="0" ixz="0" iyy=".0001" iyz="0" izz=".0001"/></inertial><visual><geometry><mesh filename="tetra.obj"/></geometry></visual><collision><geometry><mesh filename="tetra.obj"/></geometry></collision></link>')
    for i,name in enumerate(JOINTS):
        lo,hi=profile['joints'][name]['limits']
        xyz = ('0 0 .17','.015 .01 .09','.16 0 .04','.14 0 .02','.095 .01 0','.06 .02 0')[i] if articulated else '0 0 .035'
        axis = ('0 0 1','0 1 0','0 1 0','0 1 0','1 0 0','0 0 1')[i] if articulated else '0 1 0'
        text.append(f'<joint name="{name}" type="revolute"><parent link="{links[i]}"/><child link="{links[i+1]}"/><origin xyz="{xyz}"/><axis xyz="{axis}"/><limit lower="{lo}" upper="{hi}" effort="10" velocity="2"/></joint>')
    text.append('<link name="tool0"/><joint name="tool_fixed" type="fixed"><parent link="gripper"/><child link="tool0"/><origin xyz="0 0 .02"/></joint>')
    text.append('<link name="camera_optical_frame"/><joint name="optical_fixed" type="fixed"><parent link="gripper"/><child link="camera_optical_frame"/></joint></robot>')
    model.write_text(''.join(text))
    profile['urdf_sha256']=sha(model)
    mapping=PrecisionMapper(profile).metadata()
    import_robot(project,model,joints=dict.fromkeys(JOINTS,0.),base=np.eye(4).tolist())
    scene=project.scene
    scene['robot_model']['mapping']=mapping
    scene['objects'][1]['physics']['mass_kg']['value']=.05
    scene['objects'][1]['pose']['value'][0][3]=.25
    scene['cameras'][1]['frame']='robot_link_gripper'
    scene['cameras'][1]['pose']['value']=np.eye(4).tolist()
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    return workspace,project,mapping


def _bind_synthetic_configuration(workspace, project):
    from robot_learning_workbench.robot.registration import bind_configuration, save_configuration

    root = workspace / "devices" / "synthetic-inputs"
    root.mkdir(parents=True)
    sdk = root / "sdk.json"
    write(sdk, {})
    device = root / "device.json"
    write(device, {"role": "follower", "calibration_path": str(sdk)})
    calibration = root / "precision.json"
    write(calibration, {"synthetic": True})
    cameras = root / "cameras.json"
    write(cameras, {"cameras": {}})
    model = project.root/project.scene['robot_model']['path']
    configuration = save_configuration(workspace, "Synthetic selection", {
        "schema_version": 1, "stage": "scene_capture",
        "inputs": {"device_profile": str(device), "calibration_profile": str(calibration),
                   "camera_config": str(cameras), "robot_model": str(model)},
        "execution": {"device_source": "memory"}, "output": {"directory": "unused"},
    })
    bind_configuration(project.root, configuration, workspace)
    return configuration


@pytest.fixture
def package(tmp_path):
    from real2sim_builder.export import export_revision
    from real2sim_builder.files import write
    from robot_learning_workbench.engines.mujoco.placement_preview import load_revision
    from robot_learning_workbench.tasks import placement

    _,project,_=native_project(tmp_path)
    scene=project.scene
    scene['objects'][1].update(id='red_block',spawn='recipe')
    for name,role,position,size in (
        ('paper','workspace',(.10,.20,.0012),(.18,.16,.0024)),
        ('cup_far','receptacle',(-.185,-.20,.04),(.05,.05,.08)),
    ):
        obj=copy.deepcopy(scene['objects'][0])
        obj.update(id=name,role=role)
        matrix=np.eye(4)
        matrix[:3,3]=position
        if name=='paper':
            matrix[:3,:3]=placement.yaw_matrix(np.deg2rad(17.))
        obj['pose']['value']=matrix.tolist()
        obj['dimensions']['value']=list(size)
        scene['objects'].append(obj)
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    export_revision(project,destination=project.root/'exports/ui-placement',revision='ui-placement',
                    allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    return load_revision(project.root,'ui-placement')


def _owned_camera_pair(workspace, name='so-101-device'):
    from real2sim_builder.files import read, write
    from robot_learning_workbench.robot.registration import configure_selected

    choices = {'robot': 'so101', 'leader': {'path': '/dev/ttyACM9', 'serial': 'leader'},
               'follower': {'path': '/dev/ttyACM8', 'serial': 'follower'},
               'side': '/fixture/side', 'wrist': '/fixture/wrist'}
    path = configure_selected(workspace, name, choices)
    inputs = read(path)['inputs']
    for key in ('device_profile', 'leader_device_profile'):
        write(read(inputs[key])['calibration_path'], {})
    return path, choices

_models = TemporaryDirectory(prefix='synthetic-so101-')


def _robot_model(name, pan_limit):
    path = Path(_models.name)/name/'urdf'/'fixture.urdf'
    path.parent.mkdir(parents=True)
    links = ('base', 'shoulder', 'upper_arm', 'forearm', 'wrist', 'gripper', 'jaw')
    axes = ('0 0 1', '0 1 0', '0 1 0', '0 1 0', '1 0 0', '0 0 1')
    limits = [(-pan_limit, pan_limit), (-1.75, 1.75), (-1.7, 1.7), (-1.65, 1.65),
              (-2.79, 2.79), (-.17, 1.74)]
    xml = ['<robot name="fixture">']
    for link in links:
        xml.append(f'<link name="{link}"><inertial><origin xyz=".012 0 .02"/>'
                   '<mass value=".1"/><inertia ixx=".0001" ixy="0" ixz="0" iyy=".0001" iyz="0" izz=".0001"/>'
                   '</inertial><visual><geometry><box size=".02 .02 .03"/></geometry></visual>'
                   '<collision><geometry><mesh filename="fixture.obj"/></geometry></collision></link>')
    for i, joint in enumerate(JOINTS):
        lo, hi = limits[i]
        xml.append(f'<joint name="{joint}" type="revolute"><parent link="{links[i]}"/><child link="{links[i+1]}"/>'
                   f'<origin xyz=".02 0 .05"/><axis xyz="{axes[i]}"/>'
                   f'<limit lower="{lo}" upper="{hi}" effort="10" velocity="2"/></joint>')
    for frame, xyz in [('tool0', '.06 0 0'), ('camera_optical_frame', '0 0 .04')]:
        xml.append(f'<link name="{frame}"/><joint name="{frame}_fixed" type="fixed">'
                   f'<parent link="gripper"/><child link="{frame}"/><origin xyz="{xyz}"/></joint>')
    path.with_name('fixture.obj').write_text('v 0 0 0\nv .016 .001 .001\nv .001 .016 .001\nv .001 .001 .016\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n')
    path.write_text(''.join(xml)+'</robot>')
    return path


OLD = _robot_model('calibration', 1.9)
CURRENT = _robot_model('execution', 1.92)


def _sdk_bytes(role):
    # Deterministic, asymmetric, in-memory motor settings. The two arms have
    # different registers even when both use the same zero-based coordinate.
    table = {n: dict(id=i, drive_mode=0, homing_offset=i if role == 'leader' else -i,
                     range_min=1790 if n == 'gripper' else 600+i,
                     range_max=3220 if n == 'gripper' else 3490-i)
             for i, n in enumerate(JOINTS, 1)}
    table['elbow_flex']['range_max'] = 3053
    if role == 'leader':
        table['wrist_roll'].update(range_min=100, range_max=3950)
        table['gripper'].update(range_min=1800, range_max=3000)
    return json.dumps(table, sort_keys=True).encode()


def device_profile_fixture(directory, role, *, port=None):
    calibration = directory/(role+'-sdk-calibration')/(role+'.json')
    calibration.parent.mkdir(exist_ok=True)
    calibration.write_bytes(_sdk_bytes(role))
    record = dict(role=role, calibration_path=str(calibration),
                  sdk=dict(port=str(port or '/memory/'+role), id=role,
                           use_degrees=True, calibration_dir=str(calibration.parent)))
    path = directory/(role+'-device.json')
    write(path, record)
    return str(path)


def fake_device_inputs(directory, role):
    """Return a device and Precision profile bound to the same test-local port."""
    port = (directory / f'{role}-mock-port').resolve()
    device_path = device_profile_fixture(directory, role, port=port)
    profile = bound(role)[0]
    profile['identity']['port'] = str(port)
    profile_path = directory / f'{role}-precision.json'
    write(profile_path, profile)
    return device_path, str(profile_path)


def bound(role):
    """Six synthetic encoder zeros, bound to the two local URDF fixtures."""
    from scene_contract.so101 import RAW_SWEEP
    raw = _sdk_bytes(role)
    digest = hashlib.sha256(raw).hexdigest()
    motors = {name:dict(id=i, model='sts3215') for i,name in enumerate(JOINTS, 1)}
    identity = dict(role=role, port='/memory/'+role, calibration_sha256=digest,
                    id='leader.json' if role == 'leader' else role, motors=motors)
    saved = dict(schema=c.SCHEMA, procedure=RAW_SWEEP, id='fixture_'+role, role=role, identity=identity,
                 urdf_sha256=sha(OLD), joints={}, physical_verified=False)
    records = json.loads(raw)
    for name, entry in c.joint_specs(OLD).items():
        ref = dict(joint=name, raw=2047, angle_rad=0., split='train', reference_kind='encoder_zero',
                   calibration_hash=digest, reference_id='fixture_'+name, evidence='manual')
        motor = dict(calibration_hash=digest, calibration=records[name], resolution=4096, apply_drive_mode=True,
                     mode='RANGE_0_100' if name=='gripper' else 'DEGREES')
        saved['joints'][name] = review_joint(c.fit_joint([ref], motor, name, entry['limits'], 'encoder_zero'))
    effective = c.profile_for_model(saved, sha(CURRENT), source_model=OLD.read_bytes(), execution_model=CURRENT.read_bytes())
    return saved, c.PrecisionMapper(effective)


@dataclass
class Cal:
    id:int
    drive_mode:int
    homing_offset:int
    range_min:int
    range_max:int

class Bus:
    def __init__(self,profile,trace):
        self.trace=trace;self.port=profile['identity']['port'];self.is_connected=False;self.is_calibrated=True;self.apply_drive_mode=True
        self.motors={n:SimpleNamespace(id=e['motor']['calibration']['id'],model='sts3215',norm_mode=SimpleNamespace(name=e['motor']['mode'])) for n,e in profile['joints'].items()}
        self.calibration={n:Cal(**e['motor']['calibration']) for n,e in profile['joints'].items()}
        self.specs={n:e['motor'] for n,e in profile['joints'].items()};self.model_resolution_table={'sts3215':4096}
        self.present={n:round(e['anchor_raw']) for n,e in profile['joints'].items()};self.goal=dict(self.present)
        self.port_handler=SimpleNamespace(closePort=self.close_port);self.torque=1;self.fault=None
    def close_port(self):self.trace.append('port_close');self.is_connected=False
    def connect(self):self.trace.append('connect');self.is_connected=True
    def disconnect(self,disable_torque=True):
        self.trace.append(('disconnect',disable_torque))
        if disable_torque:self.disable_torque()
        self.close_port()
    def disable_torque(self,*args):
        self.trace.append('disable')
        if self.fault=='disable':raise TimeoutError('torque response lost')
        self.torque=0
    def sync_read(self,name,**kw):
        self.trace.append('read_'+name)
        if name=='Present_Position':return dict(self.present)
        if name=='Goal_Position':return dict(self.goal) if self.fault!='readback' else dict.fromkeys(JOINTS,-1)
        return dict.fromkeys(JOINTS,0)
    def sync_write(self,name,packet,**kw):
        self.trace.append('write_'+name)
        assert kw.get('normalize') is False and kw.get('num_retry', 0) == 0
        assert all(type(value) is int for value in packet.values())
        if self.fault == 'send' and name == 'Goal_Position':
            self.fault = None
            raise TimeoutError('sent but response lost')
        self.goal=dict(packet)
    def _normalize(self,raw):pytest.fail('SDK normalization reached during RAW observation')
    def _unnormalize(self,native):pytest.fail('SDK normalization reached during RAW goal encoding')

class SDK:
    def __init__(self,profile,trace):
        self.id=profile['identity']['id'];self.bus=Bus(profile,trace);self.trace=trace;self.action_features={n+'.pos':float for n in JOINTS}
    @property
    def is_calibrated(self):return self.bus.is_calibrated
    def configure(self):
        self.trace.append('configure');self.bus.disable_torque()
        try:
            if self.bus.fault=='configure':raise OSError('configure failed after register writes')
        finally:self.bus.torque=1;self.trace.append('enable')
    def send_action(self,packet):
        pytest.fail('SDK send_action would renormalize the verified integer packet')

def robot_lifecycle_make(tmp_path,role='follower',*,port=None,profile=None):
    saved = profile if profile is not None else bound(role)[1].profile
    trace = []
    path=tmp_path/(saved['identity']['id'] if role=='leader' else role+'.json')
    path.write_text(json.dumps({n:e['motor']['calibration'] for n,e in saved['joints'].items()}))
    # Distinct, controlled file identity; profile fit evidence remains untouched.
    profile=copy.deepcopy(saved);identity=copy.deepcopy(profile['identity']);identity['calibration_sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
    identity['port']=str(port or tmp_path/('memory-'+role));profile['identity']=identity
    for e in profile['joints'].values():
        e['motor']['calibration_hash']=identity['calibration_sha256']
        for ref in e['references']:ref['calibration_hash']=identity['calibration_sha256']
    sdk=SDK(profile,trace)
    from robot_learning_workbench.robot.devices import Follower, Leader
    cls=Follower if role=='follower' else Leader
    obj=cls(sdk,profile=profile,calibration_path=path,identity=identity,model_hash=profile['urdf_sha256'])
    return obj,sdk,trace


def measured_pair(tmp_path, monkeypatch, roles=('follower','leader'), *, model=None, failed_sample=None):
    from dataclasses import dataclass
    from types import SimpleNamespace
    from robot_learning_workbench.recipe import read_recipe, prepare_recipe
    from robot_learning_workbench.robot import devices, registration, sdk_calibration as sdk

    @dataclass
    class MotorRecord:
        id: int
        drive_mode: int = 0
        homing_offset: int = 100
        range_min: int = 964
        range_max: int = 3053

    class Bus:
        port = '/fake'
        model_resolution_table = {'sts3215':4096}
        is_connected = False
        apply_drive_mode = True  # Match the Feetech bus declaration for reopening the saved pair.

        def __init__(self):
            self.motors = {n:SimpleNamespace(id=i,model='sts3215',norm_mode=SimpleNamespace(
                name='RANGE_0_100' if n=='gripper' else 'DEGREES')) for i,n in enumerate(JOINTS,1)}
            self.saved = {n:MotorRecord(m.id) for n,m in self.motors.items()}
            self.positions = {n:iter([2000,2047]) for n in JOINTS}
            self.live = dict.fromkeys(JOINTS,2000)
            self.writes = 0
            self.written = []
            self.locks = dict.fromkeys(JOINTS,1)
            self.locks['gripper'] = 0
            self.original_locks = dict(self.locks)
            self.lock_changes = []
            self.torque = dict.fromkeys(JOINTS,1)
            self.exclusive = []

        def read(self, reg, name, normalize):
            assert not normalize
            return next(self.positions[name]) if reg=='Present_Position' else 0

        def sync_read(self, reg, normalize):
            assert not normalize
            if reg == 'Present_Position':
                return dict(self.live)
            return {'Torque_Enable':self.torque, 'Lock':self.locks,
                    'Operating_Mode':dict.fromkeys(JOINTS,0)}[reg]

        def write(self, reg, name, value, normalize):
            assert not normalize
            if reg=='Lock':
                self.lock_changes.append((name,value))
                self.locks[name] = value
            else:
                assert reg=='Torque_Enable' and value==0
                self.torque[name] = value

        def read_calibration(self):
            return self.saved

        def write_calibration(self, data):
            assert not any(self.locks[n] for n in data)
            self.writes += 1
            self.written.append(set(data))
            self.saved.update(data)

        def connect(self):
            self.is_connected = True

        def disconnect(self, disable_torque):
            assert not disable_torque and self.exclusive[-2:]==[True,False]
            assert self.locks==self.original_locks
            self.is_connected = False

    monkeypatch.setattr(devices,'set_serial_exclusive',lambda bus, flag:bus.exclusive.append(flag))
    monkeypatch.setattr(registration,'verify_serial',lambda *_:None)
    cfg = registration.configure_selected(tmp_path,'pair',{'robot':'so101','side':'side','wrist':'wrist',
        'follower':dict(path='/fake',serial='F'),'leader':dict(path='/leader',serial='L')})
    if model is None:
        model = tmp_path/'model.urdf'
        model.write_text('<robot>'+''.join(f'<joint name="{n}" type="revolute"><parent link="a"/>'
            '<child link="b"/><origin/><axis xyz="1 0 0"/><limit lower="-2" upper="2"/></joint>' for n in JOINTS)+'</robot>')
    for role in roles:
        prior = cfg.read_bytes()
        device = (cfg.parent / read(cfg)['inputs']['leader_device_profile' if role=='leader' else 'device_profile']).resolve()
        old = (device.parent / read(device)['calibration_path']).resolve()
        assert not old.exists()
        if role=='leader':
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_text('deliberately invalid legacy content')
        path = tmp_path/(role+'.yaml')
        write(path,dict(schema_version=1,stage='sdk_calibration',execution=dict(confirm_on_site=True),
             inputs=dict(configuration=str(cfg),device_profile=str(device),robot_model=str(model)),
             output=dict(directory=str(tmp_path/role))))
        plan = prepare_recipe(read_recipe(path),inputs={})
        plan.output_path.mkdir()
        for approve in (False, True):
            spec = sdk.validate(plan)
            root = tmp_path/'devices'/('precision-'+role+str(approve))
            cal = root/'calibration'/role/(spec['sdk']['id']+'.json')
            cal.parent.mkdir(parents=True)
            spec['sdk']['calibration_dir'] = str(cal.parent)
            spec['calibration_path'] = str(cal)
            bus = Bus()
            order = []
            def prompt(text, **details):
                if details.get('step')=='start':
                    return json.dumps(dict(selected=list(JOINTS)))
                return 'APPLY' if approve else 'no'
            def drive(axes,zero,lo,hi):
                for name in reversed(axes):
                    order.append(('zero',name))
                    yield dict(action='zero',joint=name)
                    for value in (lo,zero,hi):
                        bus.live[name] = value
                        yield None
                    order.append(('range',name))
                    bus.live[name] = zero-100
                    yield None
                    yield dict(action='save',joint=name)
                    bus.live[name] = zero
                yield dict(action='finish')
            seq = drive(JOINTS,2000,1200,3011)
            def poll(text, **details):
                if details.get('notify_only'):
                    row = details['rows'][details['active']]
                    assert row['min_raw']==row['max_raw']==row['current_raw']==row['zero_raw']
                    return
                cmd = next(seq)
                return json.dumps(cmd) if cmd else None
            def collect():
                return sdk._fresh(plan,bus,spec,root,cfg,prompt,poll)
            if not approve:
                with pytest.raises(InterruptedError):
                    collect()
                assert bus.writes==0 and not cal.exists() and not (root/'capture.yaml').exists()
                assert bus.lock_changes==[] and not bus.is_connected
                continue
            result = collect()
            assert order==[(step,n) for n in reversed(JOINTS) for step in ('zero','range')]
            assert not bus.is_connected and bus.writes==1
            assert cfg.read_bytes()==prior
            assert not cal.exists()
            profile = load_profile(result['path'],role=role)
            assert profile['joints']['elbow_flex']['motor']['calibration']==dict(
                id=3,drive_mode=0,homing_offset=53,range_min=1247,range_max=3058)
            mapper = PrecisionMapper(profile)
            assert mapper.raw_to_urdf(dict.fromkeys(JOINTS,2047))==dict.fromkeys(JOINTS,0.)
            assert native_from_raw(2047,profile['joints']['elbow_flex']['motor'])!=0
            grip=profile['joints']['gripper']
            assert profile['procedure']=='manual_zero_sweep/4'
            assert all(j['reference_mode']=='encoder_zero' for j in profile['joints'].values())
            assert mapper.urdf_to_raw(dict.fromkeys(JOINTS,0.))==dict.fromkeys(JOINTS,2047)
            for delta in (-10, 0, 10):
                raw = dict.fromkeys(JOINTS, 2047 + delta)
                q = mapper.raw_to_observation(raw)
                assert q == pytest.approx(dict.fromkeys(JOINTS, delta*math.tau/4095))
            # Reread the same poses after homing. Even out-of-model samples retain their sign.
            for displacement in (-1750, -10, 0, 10, 600):
                homed = (sdk._position(2000 + displacement, 100) - 53) % 4096
                packet = dict(dict.fromkeys(JOINTS, 2047), gripper=homed)
                assert mapper.raw_to_observation(packet)['gripper'] == pytest.approx(displacement * math.tau / 4095)
            with pytest.raises(ValueError, match='half-turn'):
                mapper.raw_to_observation(dict(dict.fromkeys(JOINTS, 2047), gripper=4095))
            assert grip['status']=='REVIEWED_MANUAL' and not grip['review']['independent_validation']
            assert grip['reference_mode']=='encoder_zero'
            assert grip['motor']['mode']=='RANGE_0_100'
            assert [r['raw'] for r in grip['references']]==[2047]
            assert all(math.degrees(entry['rad_per_count'])==pytest.approx(360/4095)
                       for entry in profile['joints'].values())
            target = dict.fromkeys(JOINTS,0.)
            target['gripper'] = 600*math.tau/4095
            native = mapper.urdf_to_calibrated(target)
            assert native['gripper']==pytest.approx(native_from_raw(2647,grip['motor']))
            assert mapper.calibrated_to_urdf(native)==pytest.approx(target)
            assert profile['physical_verified'] is False
            cfg = Path(result['configuration_path'])
            if role == 'leader':
                leader_bus = bus
                leader_profile = profile
        if role=='leader':
            assert old.read_text()=='deliberately invalid legacy content'
    profile, bus = leader_profile, leader_bus
    assert read(cfg)['stage']=='capture_session' and result['active']
    project = Project.create(tmp_path/'scenes','demo')
    assert sdk.bind_project(tmp_path,cfg,project.root)==cfg
    assert registration.bound_configuration(project.root,tmp_path)==cfg
    with pytest.raises(ValueError):
        sdk.bind_project(tmp_path,cfg,tmp_path/'scenes/missing')

    # A repeat of one axis never synthesizes new reference IDs for the others
    # and must not rewrite their registers, even when the SDK digest changes.
    parent = cfg.read_bytes()
    device = (cfg.parent/read(cfg)['inputs']['leader_device_profile']).resolve()
    path = tmp_path/'repeat.yaml'
    write(path,dict(schema_version=1,stage='sdk_calibration',execution=dict(confirm_on_site=True),
        inputs=dict(configuration=str(cfg),device_profile=str(device),robot_model=str(model)),
        output=dict(directory=str(tmp_path/'repeat'))))
    plan = prepare_recipe(read_recipe(path),inputs={})
    plan.output_path.mkdir()
    spec = sdk.validate(plan)
    root = tmp_path/'devices'/'repeat'
    cal = root/'calibration'/'leader'/(spec['sdk']['id']+'.json')
    cal.parent.mkdir(parents=True)
    spec['sdk']['calibration_dir'] = str(cal.parent)
    spec['calibration_path'] = str(cal)
    bus.positions = {name:iter([2047,2047]) for name in JOINTS}
    bus.positions['elbow_flex'] = iter([2050,2047])
    bus.live = dict.fromkeys(JOINTS,2047)
    bus.live['elbow_flex'] = 2050
    bus.lock_changes.clear()
    seq = drive(('elbow_flex',),2050,1400,3000)
    order = []
    prompts = []
    if failed_sample is not None:
        idle_sample = sdk._idle_sample
        samples_read = []
        def fault_once(bus, mapper, **kwargs):
            samples_read.append(kwargs)
            if len(samples_read)!=failed_sample:
                return idle_sample(bus, mapper, **kwargs)
            with monkeypatch.context() as fault:
                read_registers = bus.sync_read
                def packet(reg, normalize):
                    values = read_registers(reg, normalize)
                    if reg=='Present_Position':
                        if failed_sample==1:
                            del values['wrist_flex']
                        else:
                            values['gripper']=mapper.profile['joints']['gripper']['motor']['calibration']['range_min']-12
                    return values
                fault.setattr(bus,'sync_read',packet)
                return idle_sample(bus, mapper, **kwargs)
        monkeypatch.setattr(sdk,'_idle_sample',fault_once)

    def repeat(text, **details):
        prompts.append(details['step'])
        if details.get('retry'):
            assert '누락' in text or '허용 범위 초과' in text
            assert details['rows']['elbow_flex']['saved']
            assert not (root/'capture.yaml').exists()
            assert bus.saved['elbow_flex'].homing_offset==53
            return json.dumps(dict(action='finish'))
        if details.get('step')=='start':
            return json.dumps(dict(selected=['elbow_flex']))
        if text.startswith('APPLY'):
            assert 'elbow_flex' in text and '53' in text and '56' in text
            assert len(details['rows'])==6
        return prompt(text,**details)
    activate = registration.activate_device_configuration
    def after_disconnect(*args,**kwargs):
        assert not bus.is_connected
        return activate(*args,**kwargs)
    monkeypatch.setattr(registration,'activate_device_configuration',after_disconnect)
    result = sdk._fresh(plan,bus,spec,root,cfg,repeat,poll)
    assert order==[('zero','elbow_flex'),('range','elbow_flex')]
    assert bus.written[-1]=={'elbow_flex'} and cfg.read_bytes()==parent
    assert prompts==['start']+(['apply'] if failed_sample in (2,3) else [])+(['measure'] if failed_sample else [])+['apply']
    # A rejected post-write packet requires a verified rollback before reapproval.
    assert bus.lock_changes==[('elbow_flex',0),('elbow_flex',1)]*(3 if failed_sample==3 else 1)
    assert registration.bound_configuration(project.root,tmp_path)==cfg
    child = load_profile(result['path'],role='leader')
    assert child['joints']['elbow_flex']['motor']['calibration']['homing_offset']==56
    for name in set(JOINTS)-{'elbow_flex'}:
        old_entry = profile['joints'][name]
        new_entry = child['joints'][name]
        assert new_entry['motor']['calibration']==old_entry['motor']['calibration']
        assert new_entry['rad_per_count']==old_entry['rad_per_count']
        assert [r['reference_id'] for r in new_entry['references']]==[r['reference_id'] for r in old_entry['references']]
    evidence = read(plan.output_path/'measurement.json')
    assert evidence['changed']==['elbow_flex'] and evidence['before']!=evidence['readback']
    assert evidence['samples']['elbow_flex']['zero_raw']==2050
    assert evidence['physical_verified'] is False
    sdk.require_recovered(tmp_path,spec)
    return Path(result['configuration_path'])


def forward_fit(mapping, model, *, offset=.04, name='P2', holdout=None):
    from dataclasses import asdict
    from scene_contract.so101 import EffectiveJointCalibration, GravityTorques
    from scene_contract.effective_calibration import (SCHEMA, _mapping_identity, _gravity_identity,
                                                      _kinematics_identity)
    gravity = GravityTorques(model)
    joint = EffectiveJointCalibration(offset_rad=(offset,0.,0.,0.,0.), review_ready=True)
    def metrics(error):
        camera = dict(mean_px=error,max_px=error*1.2)
        return dict(side=camera,wrist=camera,iou=.9)
    return dict(schema=SCHEMA,device_id=mapping['profile']['identity']['id'],profile_name=name,
                mapping_identity=_mapping_identity(mapping),gravity_identity=_gravity_identity(gravity),
                kinematics_identity=_kinematics_identity(gravity),profile=asdict(joint),inverse_approved=False,
                scene_fit=dict(status='FORWARD_ONLY',train=list(range(6)),holdout=[6,7,8],
                               holdout_q=holdout or [[a,0.,0.,0.,0.,.4] for a in (-.2,0.,.2)],
                               observability=dict(effective_rank=5),before=metrics(2.),after=metrics(.3)))


def published_fit(directory, monkeypatch, *, offset=.04, name='P2'):
    from real2sim_builder.export import export_revision, publish_recording_revision, verify_package
    from real2sim_builder.workspace_inputs import bind_device_joint_calibration
    from real2sim_builder.device_calibration import configuration_mapping
    from robot_learning_workbench.robot.registration import bind_configuration
    from real2sim_builder.files import read
    workspace, project, _ = native_project(directory)
    model = project.root / project.scene['robot_model']['path']
    config = measured_pair(workspace,monkeypatch,model=model)
    bind_configuration(project.root, config, workspace)
    project = Project(project.root)
    scene = project.scene
    mapping = configuration_mapping(config)
    scene['robot_model']['mapping'] = mapping
    bind_device_joint_calibration(project, scene)
    project.save_scene(scene)
    write(project.root/'working/validation/report.json',dict(passed=False,input_signature=project.signature()))
    initial = project.root/'exports'/'initial'
    export_revision(project,destination=initial,allow_unvalidated=True,native_options=dict(initial_joint_rad=[0.]*6))
    source = verify_package(initial)
    fit = forward_fit(mapping,model,offset=offset,name=name)
    output = publish_recording_revision(project,source,read(initial/'authored_scene.json'),fit,'fixture')
    return project, config, mapping, output


# Recipes and their selected input files

def session_recipe(tmp_path):
    project = Project.create(tmp_path/'projects', 'Session project')
    cameras = tmp_path/'cameras.json'
    cameras.write_text(json.dumps({'cameras': {
        name: dict(index_or_path='memory:'+name, width=640, height=480, fps=30)
        for name in ('side', 'wrist')}}))
    inputs = dict(project=str(project.root), camera_config=str(cameras), robot_model=str(CURRENT))
    for role, prefix in (('follower', ''), ('leader', 'leader_')):
        inputs[prefix+'device_profile'], inputs[prefix+'calibration_profile'] = fake_device_inputs(tmp_path, role)
    data = dict(schema_version=1, stage='capture_session', inputs=inputs,
                execution={'device_source':'memory'}, output={'directory':str(tmp_path/'session-output')})
    path=tmp_path/'session.yaml';path.write_text(yaml.safe_dump(data));return path,project,data


def annotated_episode():
    import torch
    from checkpoint_fixture import episode
    demo = episode(16)
    demo.data['obs']['datagen_info'] = {'subtask_term_signals':{'grasp':(torch.arange(16)>=3).int()}}
    return demo


def inputs(tmp_path,scene,engine,declared):
    from dataclasses import asdict
    from robot_learning_workbench.data.native import NativeRun, load_catalog
    from robot_learning_workbench.recipe import prepare_recipe

    settings={'initial_joint_rad':[0.]*6,'active_object_ids':['cube_red'],
              'object_physics':{'cube_red':{'mass_kg':.05,'material':{'static_friction':1.,'dynamic_friction':1.,'restitution':0.}}}}
    if engine=='isaac':settings['isaac']={'physics_timestep_s':1/300,'decimation':10}
    execution={'stage':'annotation','engine':engine,'scene_identity':asdict(scene.identity),
               'robot_model':{'axis':'x'}, 'execution_basis':{'units':'m_rad_s','cameras':{'side':{},'wrist':{}}},
               'model_config':settings,'active_objects':['cube_red'],'partition':'unpartitioned',
               'recording':dict(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30,resolution=[640,480])}
    with NativeRun(tmp_path/'annotation',execution) as owner:
        segment = owner.segment('one')
        segment.write_episode(annotated_episode(), episode_id='demo')
        segment.commit()
    values={'scene':'scene/scene.json','dataset':str(owner.root)}
    if declared is not None:
        override=copy.deepcopy(settings);declared(override)
        path=tmp_path/'engine.json';path.write_text(json.dumps(override));values['engine_config']=str(path)
    doc=source_doc(tmp_path,stage='datagen',engine='isaaclab'if engine=='isaac'else engine,inputs=values,
        functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup'}}},
        execution={'seed':1047,'num_episodes':1,'max_attempts':2})
    plan=prepare_recipe(doc,scene=scene,tasks=recipe_preparation_registry())
    return plan,load_catalog(owner.root)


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


@pytest.fixture
def scene(tmp_path):
    from scene_contract.package import load_scene
    from test_placement_geometry import scene as v8_scene
    root=tmp_path/'scene';root.mkdir();v8_scene.__wrapped__(root)
    data=json.loads((root/'scene.json').read_text());(root/'entry.xml').write_text('<mujoco/>')
    data['engines']={'mujoco':{'asset_path':'entry.xml'},'isaac':{'asset_path':'entry.xml'}}
    data['cameras'] = {name:{'frame_id':'world','resolution':[640,480],
                             'K':[[500.,0.,320.],[0.,500.,240.],[0.,0.,1.]]} for name in ('side','wrist')}
    data['objects']['cup']={'role':'environment','frame_id':'world','task_geometry':{'dimensions_m':[.1,.1,.1],'wall_m':.002,'bottom_diameter_m':.08}}
    (root/'scene.json').write_text(json.dumps(data))
    entries=[{'path':p.name} for p in [root/'scene.json',root/'calibration.json',root/'entry.xml']]
    (root/'manifest.json').write_text(json.dumps({'schema_version':1,'files':entries}));return load_scene(root/'scene.json')


def source_doc(tmp_path,objects=None,**changes):
    from robot_learning_workbench.recipe import read_recipe
    data={'schema_version':1,'stage':'source','engine':'mujoco','inputs':{'scene':'scene/scene.json','device_profile':'leader.json'},
        'objects':objects or {'cube_red':{'placement':{'function':'placement.random_xy','params':{'frame':'workspace','support':'marker_top','rules':'v8_preserved'}}}},
        'execution':{'episodes':2},'output':{'directory':'new'}}
    data.update(changes);(tmp_path/'leader.json').write_text('{"role":"leader"}')
    p=tmp_path/'recipe.yaml';p.write_text(yaml.safe_dump(data,sort_keys=False));return read_recipe(p)


def targeted_scene(tmp_path):
    """Synthetic flat board with a bounded placement and no engine initialization."""
    from scene_contract.package import load_scene
    from test_placement_geometry import spec_box

    root = scene.__wrapped__(tmp_path).root
    path = root / 'scene.json'
    data = json.loads(path.read_text())
    data['objects']['cube_red']['collision'] = [spec_box(size=(.024, .024, .024))]
    data['supports']['marker_top'].update(frame_id='workspace',
        region_xy_m=[[-.15, -.15], [.15, -.15], [.15, .15], [-.15, .15]])
    data['frames']['workspace']['T_parent_from_frame'] = data['frames']['world']['T_parent_from_frame']
    path.write_text(json.dumps(data))
    return load_scene(path)


def recipe_preparation_registry():return load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement'))


def dataset(tmp_path,scene):
    from dataclasses import asdict
    from robot_learning_workbench.data.native import NativeRun

    with NativeRun(tmp_path/'data',{'stage':'source','scene_identity':asdict(scene.identity),'active_objects':['cube_red']}):pass


def annotation_doc(tmp_path):
    from robot_learning_workbench.recipe import read_recipe
    p=tmp_path/'annotation.yaml';p.write_text('''schema_version: 1
stage: annotation
engine: mujoco
inputs: {dataset: data, scene: scene/scene.json}
functions:
  acceptance: {function: pick_place.annotation, params: {object: cube_red, target: cup}}
execution: {mode: auto}
output: {directory: annotation}
''');return read_recipe(p)


# Capture storage and UI consumers share the same synthetic observations.

def snapshot(root,model):
    from robot_learning_workbench.robot.capture import save_session
    save_session(root,model=model,mapping={'joint_order':list(JOINTS),'description':'controlled mapping fixture'},
        samples=[{'id':'sample1','timestamp_ns':100,'q_measured':[0.]*6,'command_applied':False}],
        images=[{n:np.full((480,640,3),17,np.uint8)for n in('side','wrist')}],metadata={'session_identity':'session1'})


@contextmanager
def active_session(tmp_path):
    import time
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot.capture import snapshot_state
    from robot_learning_workbench.robot.session import HardwareSession
    from robot_learning_workbench.robot.session_devices import construct

    path,project,spec=session_recipe(tmp_path)
    spec['inputs']['source_robot_model']=str(OLD)
    path.write_text(yaml.safe_dump(spec))
    plan=prepare_recipe(read_recipe(path));plan.output_path.mkdir()
    devices,cameras,bounds=construct(plan);events=[]
    session=HardwareSession(plan,devices,cameras,bounds,events=events.append)
    for device in devices.values():device.connect()
    session.state='OBSERVING'
    try:
        # Seal an actual measured-observation-format capture before activation;
        # all observations are synthetic, the SnapshotStore/Reader are real.
        follower=devices['follower'];measured,interval=follower.read();t=interval['end']['monotonic_ns']
        history=[dict(timestamp_ns=t-(6-i)*100_000_000,q_measured=list(measured.values()),raw=dict(follower.last_raw),feedback_interval=interval)for i in range(7)]
        packets={n:dict(read_start={'monotonic_ns':t-2_000_000},read_end={'monotonic_ns':t-1_000_000},sequence=1)for n in('side','wrist')}
        state=snapshot_state(follower,history,packets,dict(stable=True,window_start_ns=t-600_000_000,window_end_ns=t))
        pending=session.store.prepare('sealed_observation',state,{n:np.full((480,640,3),37,np.uint8)for n in('real_side','real_wrist')},now_ns=t)
        from robot_learning_workbench.robot.telemetry import Recorder
        session.recorder=Recorder(plan,follower)
        for camera in session.cameras.values():
            camera.start()
        deadline = time.monotonic() + 2
        while any(camera.nearest() is None for camera in session.cameras.values()):
            assert time.monotonic() < deadline
            time.sleep(.002)
        session.dispatch([dict(kind='session_heartbeat', command_id='heartbeat', payload={'timestamp_ns': time.monotonic_ns()})])
        session.control.start('explicit_start');session.state='TELEOP_ACTIVE'
        yield session,events,pending
    finally:
        # The completed fault Future has already been consumed by the test.
        session.close()


@pytest.fixture
def project_with_captures(tmp_path):
    from real2sim_builder.capture import import_session

    workspace = tmp_path / 'workspace'
    project = Project.create(workspace / 'scenes', 'Capture history')
    model = tmp_path / 'robot.urdf'
    model.write_text('<robot>' + ''.join(f'<joint name="{n}" type="revolute"/>' for n in JOINTS) + '</robot>')
    for index in range(1, 4):
        root = project.root / 'input/captures' / f'capture_{index:03d}'
        root.parent.mkdir(exist_ok=True)
        snapshot(root, model)
        import_session(project, root)
    return project, workspace


def pair_fixture(tmp_path):
    from PIL import Image
    from robot_learning_workbench.data.io_primitives import atomic_json, file_sha256
    from robot_learning_workbench.robot import pairs

    root=tmp_path/'capture';root.mkdir()
    rgb=np.arange(12*16*3,dtype=np.uint8).reshape(12,16,3)
    sim=np.roll(rgb,1,axis=1)
    files={}
    for n in('side','wrist'):
        path=root/(n+'.png');Image.fromarray(rgb).save(path);files[path.name]=file_sha256(path)
    atomic_json(root/'metadata.json',dict(files=files,images=[dict(camera=n,path=n+'.png')for n in('side','wrist')]))
    pending=dict(sample=dict(q_measured=[0.]*6,timestamp_ns=1),quality=[])
    rendered=dict(images=dict.fromkeys(('side','wrist'),sim),measured_q_rad=[0.]*6,applied_sim_joint_rad=[0.]*6,scene_identity={'scene_id':'fixture','revision':'initial'})
    pairs.write_pair(root,dict(project_id='test',snapshots=[dict(path='.')]),pending,rendered,diagnostics=False)
    return root,rgb,sim
