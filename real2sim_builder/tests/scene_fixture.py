"""Builder input scenes and assets. Load the USD runtime only for mesh fixtures."""
import numpy as np
import pytest

from real2sim_builder.project import Project, empty, observation_scene, value, write


def table_scene():
    scene = empty('Measured workspace')
    for name, role, z, size in [('table', 'support_surface', -.02, [1, .8, .04]),
                                ('block', 'manipulable_object', .03, [.06]*3)]:
        pose = np.eye(4)
        pose[2, 3] = z
        scene['objects'].append(dict(
            id=name, role=role, frame='world', pose=value(pose.tolist(), 'measured'),
            dimensions=value(size, 'measured'), visual={'type':'box'}, collision={'type':'box'},
            color=value([.5,.2,.1], 'measured'),
            physics={'mass_kg':value(None), 'friction':value(.1,'measured')}))
    eye = np.array([.6, .4, .5])
    forward = -eye/np.linalg.norm(eye)
    right = np.cross(forward, [0,0,1])
    right /= np.linalg.norm(right)
    pose = np.eye(4)
    pose[:3,:3] = np.column_stack([right, np.cross(forward,right), forward])
    pose[:3,3] = eye
    scene['cameras'].append(dict(
        id='side', frame='world', pose=value(pose.tolist(), 'calibrated'),
        K=value([[160.,0,80.],[0,160.,60.],[0,0,1]], 'calibrated'),
        resolution=[160,120], distortion=value([0.]*5, 'calibrated')))
    return scene


@pytest.fixture
def scene():
    workspace = table_scene()
    workspace['name'] = 'Synthetic measured workspace'
    for obj, color in zip(workspace['objects'], ([.5,.5,.5], [.8,.15,.1])):
        obj['color'] = value(color, 'measured')
    return workspace


def project_fixture(tmp_path):
    p=Project.create(tmp_path/'projects','workspace');p.save_scene(table_scene())
    write(p.root/'working/validation/report.json',{'passed':False,'input_signature':p.signature(),'scope':'synthetic unvalidated review'})
    return p


def camera_project(tmp_path,planar=False,wrist=False):
    from real2sim_builder.calibration.camera import project_point
    p=Project.create(tmp_path/'projects','camera');scene=empty('unknown')
    if wrist:
        path=p.root/'input/robot.urdf';path.write_text('<robot name="test"><link name="base"/><link name="mount"/><joint name="hinge" type="revolute"><parent link="base"/><child link="mount"/><axis xyz="0 0 1"/><limit lower="-3" upper="3" effort="1" velocity="1"/></joint></robot>')
        scene['frames']['robot_base']={'parent':'world','transform':value(np.eye(4).tolist(),'measured')}
        scene['frames']['robot_link_mount']={'parent':'robot_base','transform':value(np.eye(4).tolist(),'derived')}
        scene['robot_model']={'path':'input/robot.urdf','joint_names':['hinge'],'mapping':{'source':'fixture'},'mapping_verified':False}
    t=np.eye(4);t[:3,3]=[.03,-.015,.02]
    camera={'id':'camera','frame':'robot_link_mount' if wrist else 'world','pose':value(t.tolist(),'estimated'),
            'K':value([[400,0,320],[0,400,240],[0,0,1]],'estimated'),'resolution':[640,480],'distortion':value([0.]*5,'estimated')}
    scene['cameras']=[camera];rows=[];images=[];rng=np.random.default_rng(1)
    points=rng.uniform([-.12,-.1,.4],[.12,.1,.8],(16,3))
    if planar:points[:,2]=.5
    for i,q in enumerate([-.4,.1,.6,1.]):
        obs={'id':f'pose_{i}','camera':'camera','split':'train' if i<3 else 'validation','group_id':f'g{i}',
             'q_measured':[q],'eligible':True}
        if wrist:obs.update(session_id='train' if i<3 else 'holdout',joint_names=['hinge'])
        images.append(obs)
        posed=observation_scene(scene,obs,p.root,complete=False)
        for point in points:
            row={'observation':obs['id'],'frame':'world','point_m':point.tolist(),'source':'measured','evidence':'synthetic metric fixture'}
            row['uv']=project_point(posed,posed['cameras'][0],row)[0].tolist();rows.append(row)
    evidence=p.evidence;evidence['images']=images;evidence['landmarks']=rows;write(p.root/'input/evidence.yaml',evidence)
    scene['cameras'][0]['K']=value(None);scene['cameras'][0]['pose']=value(None)
    return p,scene


def asset_fixture(folder):
    from pxr import Usd, UsdGeom, UsdShade, Sdf, Gf
    from PIL import Image
    folder.mkdir(parents=True)
    Image.new('RGB', (4, 4), 'red').save(folder/'texture.png')
    stage=Usd.Stage.CreateNew(str(folder/'block.usda'))
    UsdGeom.SetStageMetersPerUnit(stage, 1);UsdGeom.SetStageUpAxis(stage, 'Z')
    root=UsdGeom.Xform.Define(stage, '/Object');stage.SetDefaultPrim(root.GetPrim())
    # Real triangulated mesh, UV and PreviewSurface texture, not an opaque stub.
    import trimesh
    box=trimesh.creation.box(extents=[.03]*3)
    for name,collision in [('Visual',False),('Collision',True)]:
        mesh=UsdGeom.Mesh.Define(stage,'/Object/'+name)
        mesh.CreatePointsAttr(box.vertices.tolist());mesh.CreateFaceVertexCountsAttr([3]*len(box.faces))
        mesh.CreateFaceVertexIndicesAttr(box.faces.ravel().tolist())
        if collision:
            from pxr import UsdPhysics
            UsdPhysics.CollisionAPI.Apply(mesh.GetPrim()).CreateCollisionEnabledAttr(True)
            mesh.CreateVisibilityAttr('invisible')
        else:
            uv=UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('st',Sdf.ValueTypeNames.TexCoord2fArray,'vertex')
            uv.Set([(0.,0.)]*len(box.vertices))
            material=UsdShade.Material.Define(stage,'/Object/Material')
            surface=UsdShade.Shader.Define(stage,'/Object/Material/Surface');surface.CreateIdAttr('UsdPreviewSurface')
            texture=UsdShade.Shader.Define(stage,'/Object/Material/Image');texture.CreateIdAttr('UsdUVTexture')
            texture.CreateInput('file',Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath('texture.png'))
            surface.CreateInput('diffuseColor',Sdf.ValueTypeNames.Color3f).ConnectToSource(texture.ConnectableAPI(),'rgb')
            surface.CreateInput('roughness',Sdf.ValueTypeNames.Float).Set(.4)
            material.CreateSurfaceOutput().ConnectToSource(surface.ConnectableAPI(),'surface')
            UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    stage.GetRootLayer().Save()
    return folder/'block.usda'
