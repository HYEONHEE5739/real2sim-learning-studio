"""Resolve published Isaac inputs without starting Isaac Lab or PhysX."""
import json
import math
from pathlib import Path


def scene_execution_inputs(package,settings,*,projection_adapter=False):
    """Resolve a new Scene from its declared assets, not v8 baseline file names."""
    from dataclasses import asdict
    from collections.abc import Mapping
    from scene_contract.transforms import resolve_transform
    from scene_contract.so101 import JOINTS, execution_urdf, joint_specs
    files={f.path:f for f in package.files};identity=asdict(package.identity)
    if 'scene_identity'in settings and dict(settings['scene_identity'])!=identity:raise ValueError('Engine configuration belongs to another Scene revision')
    if tuple(package.scene['robot']['joint_order'])!=JOINTS:raise ValueError('Scene robot joint order must match SO101')
    urdf=execution_urdf(package);asset=package.scene['robot'].get('bindings',{}).get('isaac',{}).get('asset_path')
    if asset not in files or Path(asset).suffix.lower()not in('.usd','.usda','.usdc'):raise ValueError('Declare robot.bindings.isaac.asset_path with a physics-enabled SO101 USD; the static Builder reference robot is not an Articulation')
    q=settings.get('initial_joint_rad')
    if isinstance(q,(list,tuple)):q=dict(zip(JOINTS,q))if len(q)==6 else{}
    limits=joint_specs(urdf)
    if not isinstance(q,dict)or set(q)!=set(JOINTS)or any(type(q[n])not in(int,float)or not math.isfinite(q[n])or not limits[n]['limits'][0]<=q[n]<=limits[n]['limits'][1]for n in JOINTS):raise ValueError('Declare six initial_joint_rad values within the selected URDF limits')
    active=tuple(settings.get('active_object_ids',[n for n,o in package.scene['objects'].items()if o['role']=='task_object']))
    if len(set(active))!=len(active)or any(n not in package.scene['objects']or package.scene['objects'][n]['role']!='task_object'for n in active):raise ValueError('active_object_ids must name declared task objects')
    physics=settings.get('isaac',{});dt=physics.get('physics_timestep_s',1/300);decimation=physics.get('decimation',10)
    if not math.isfinite(dt)or dt<=0 or type(decimation)is not int or decimation<1:raise ValueError('Invalid physics timestep/decimation')
    def scalar(value):return value.get('value')if isinstance(value,Mapping)else value
    compiled={}
    for name,obj in package.scene['objects'].items():
        mass=scalar(obj['physics'].get('mass_kg'));friction=scalar(obj['physics'].get('friction'));override=settings.get('object_physics',{}).get(name,{})
        mass=override.get('mass_kg',mass)
        if name in active and(type(mass)not in(int,float)or not math.isfinite(mass)or mass<=0):raise ValueError(name+': dynamic object requires explicit positive mass_kg')
        compiled[name]={'collision':override.get('collision',obj['role']!='reference_robot'),'mass_kg':mass,'material':override.get('material',{'static_friction':1. if friction is None else friction,'dynamic_friction':1. if friction is None else friction,'restitution':0.})}
    authored=json.loads((package.root/'authored_scene.json').read_text())if(package.root/'authored_scene.json').is_file()else json.loads((package.root/'provenance.json').read_text())['original_scene']
    # Datums with no mass are Xforms in the rig USD. Use their rigid ancestor
    # as the sensor body while preserving the exact authored optical transform.
    from pxr import Sdf
    from .exporters.isaac_robot import SOURCE_HASH
    layer = Sdf.Layer.FindOrOpen(str(package.root / asset))
    datums = {}
    if layer and layer.customLayerData.get(SOURCE_HASH):
        import xml.etree.ElementTree as ET
        robot = ET.parse(urdf).getroot()
        for joint in robot.findall("joint[@type='fixed']"):
            child = joint.find('child').get('link')
            link = robot.find(f"link[@name='{child}']")
            if link.find('inertial') is None or child == 'tool0' and link.find('visual') is None:
                datums[child] = joint.find('parent').get('link')
    cameras={};rows={c['id']:c for c in authored['cameras']}
    for name,camera in package.scene['cameras'].items():
        if name not in ('side','wrist'):continue  # Photo cameras remain package references, not live sensors.
        if any(camera['distortion']):
            if not projection_adapter:raise ValueError(name+': undistorted pinhole camera required outside the Native Real/Sim projection adapter')
            projection=json.loads((package.root/'camera_projection.json').read_text())
            if projection.get('cameras',{}).get(name,{}).get('distortion')!=list(camera['distortion']):
                raise ValueError(name+': matching manifest-bound camera projection required')
        frame=rows[name]['frame'];parent='world'
        while frame is not None:
            if frame.startswith('robot_link_'):parent=frame.removeprefix('robot_link_');break
            frame=authored['frames'][frame]['parent']
        parent = datums.get(parent, parent)
        local=resolve_transform(package.scene['frames'],source=camera['frame_id'],target='robot_link_'+parent if parent!='world'else'world')
        cameras[name]={'parent':parent,'T_parent_camera':local.tolist(),'resolution':list(camera['resolution']),'K':camera['K']}
    if not {'side','wrist'}<=cameras.keys():raise ValueError('Scene must declare Side/Wrist cameras')
    profile={'robot_base':{'T_world':resolve_transform(package.scene['frames'],source='robot_base',target='world').tolist()},'cameras':cameras}
    result = {'profile':profile,'task':{'dynamic':list(active)},'physics':{},'compiled_physics':{'objects':compiled},'robot_usd':package.root/asset,'robot_urdf':urdf,'joint_order':JOINTS,'initial_joint_rad':q,'active_object_ids':active,'dt':dt,'decimation':decimation,'seed':settings.get('seed',0),'scene_identity':identity,'source_settings':settings}
    if parent := datums.get('tool0'):
        local = resolve_transform(package.scene['frames'], source='robot_link_tool0', target='robot_link_'+parent)
        result['tool_attachment'] = {'parent': parent, 'transform': local.tolist()}
    return result
