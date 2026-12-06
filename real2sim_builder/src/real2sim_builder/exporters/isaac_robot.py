"""Author and verify the SO-101 rig as an OpenUSD fixed-base articulation."""
import argparse
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
from scipy.spatial.transform import Rotation

from ..calibration.geometry import link_transforms, mesh_data, obj_data, origin
from ..files import sha


SOURCE_HASH = 'real2simDynamicsUrdfSha256'
ROBOT_PRIM = 'Robot'


def _rig(urdf):
    model = ET.parse(urdf).getroot()
    links = {link.get('name'): link for link in model.findall('link')}
    joints = {joint.get('name'): joint for joint in model.findall('joint')}
    states = {name: 0. for name, joint in joints.items() if joint.get('type') == 'revolute'}
    poses = link_transforms(urdf, states)
    children = {joint.find('child').get('link'): joint for joint in joints.values()}
    base, = links.keys() - children.keys()
    return model, links, joints, poses, base


def _inertia(link):
    record = link.find('inertial')
    if record is None:
        return None
    mass = float(record.find('mass').get('value'))
    tensor = record.find('inertia')
    matrix = np.array([[float(tensor.get('i' + ''.join(sorted(a + b)))) for b in 'xyz'] for a in 'xyz'])
    moments, axes = np.linalg.eigh(matrix)
    if not np.any(moments) and mass <= 1e-9 and link.find('visual') is None and link.find('collision') is None:
        return None  # The URDF tool0 datum has no physical volume.
    if mass <= 0 or np.any(moments <= 0):
        raise ValueError('Nonpositive mass or inertia for ' + link.get('name'))
    axes[:, -1] *= np.linalg.det(axes)
    frame = origin(record.find('origin'))
    return mass, frame[:3, 3], moments, frame[:3, :3] @ axes


def _quat(rotation, gf):
    x, y, z, w = Rotation.from_matrix(rotation).as_quat()
    return gf.Quatf(float(w), gf.Vec3f(float(x), float(y), float(z)))


def _rotation(quat):
    return Rotation.from_quat([*quat.GetImaginary(), quat.GetReal()]).as_matrix()


def _transform(geometry, matrix, gf, usd_geom):
    usd_geom.Xformable(geometry).MakeMatrixXform().Set(gf.Matrix4d(matrix.T.tolist()))


def _geometry(stage, path, part, source_dir):
    from pxr import Gf, UsdGeom, UsdPhysics, Vt

    geometry, = part.find('geometry')
    shape = origin(part.find('origin'))
    mesh_path = None
    if geometry.tag == 'mesh':
        mesh_path = source_dir / geometry.get('filename')
        scale = np.fromstring(geometry.get('scale', '1 1 1'), sep=' ')
        vertices, faces = mesh_data(mesh_path)
        body = UsdGeom.Mesh.Define(stage, path)
        body.CreatePointsAttr(Vt.Vec3fArray.FromNumpy((vertices * scale).astype(np.float32)))
        body.CreateFaceVertexCountsAttr([3] * len(faces))
        body.CreateFaceVertexIndicesAttr(Vt.IntArray.FromNumpy(faces.astype(np.int32).ravel()))
        body.CreateSubdivisionSchemeAttr('none')
        if part.tag == 'collision':
            UsdPhysics.MeshCollisionAPI.Apply(body.GetPrim()).CreateApproximationAttr('convexHull')
    elif geometry.tag == 'box':
        body = UsdGeom.Cube.Define(stage, path)
        body.CreateSizeAttr(1.)
        shape[:3, :3] = shape[:3, :3] @ np.diag(np.fromstring(geometry.get('size'), sep=' '))
    elif geometry.tag == 'sphere':
        body = UsdGeom.Sphere.Define(stage, path)
        body.CreateRadiusAttr(float(geometry.get('radius')))
    elif geometry.tag == 'cylinder':
        body = UsdGeom.Cylinder.Define(stage, path)
        body.CreateAxisAttr('Z')
        body.CreateHeightAttr(float(geometry.get('length')))
        body.CreateRadiusAttr(float(geometry.get('radius')))
    else:
        raise ValueError('Unsupported robot geometry: ' + geometry.tag)
    _transform(body, shape, Gf, UsdGeom)
    if part.tag == 'collision':
        UsdPhysics.CollisionAPI.Apply(body.GetPrim())
        body.CreateVisibilityAttr('invisible')
    return body, mesh_path


def _appearance(stage, body, mesh, color, roughness, path):
    from pxr import Gf, Sdf, UsdGeom, UsdShade, Vt
    from ..robot_appearance import CAMERA_ATLAS_GAIN, CAMERA_ATLAS_SHA

    material = UsdShade.Material.Define(stage, body.GetPath().AppendChild('Material'))
    surface = UsdShade.Shader.Define(stage, material.GetPath().AppendChild('Surface'))
    surface.CreateIdAttr('UsdPreviewSurface')
    diffuse = surface.CreateInput('diffuseColor', Sdf.ValueTypeNames.Color3f)
    diffuse.Set(Gf.Vec3f(*color))
    surface.CreateInput('roughness', Sdf.ValueTypeNames.Float).Set(roughness)
    if mesh is not None and mesh.suffix.lower() == '.obj':
        maps = [mesh.parent / row.split(maxsplit=1)[1]
                for source in mesh.read_text().splitlines() if source.startswith('mtllib ')
                for row in (mesh.parent / source.split(maxsplit=1)[1]).read_text().splitlines()
                if row.startswith('map_Kd ')]
        if len(set(maps)) == 1:
            texture = maps[0]
            _, _, uv = obj_data(mesh)
            UsdGeom.PrimvarsAPI(body).CreatePrimvar('st', Sdf.ValueTypeNames.TexCoord2fArray, 'vertex').Set(
                Vt.Vec2fArray.FromNumpy(uv.astype(np.float32)))
            reader = UsdShade.Shader.Define(stage, material.GetPath().AppendChild('UV'))
            reader.CreateIdAttr('UsdPrimvarReader_float2')
            reader.CreateInput('varname', Sdf.ValueTypeNames.String).Set('st')
            sampler = UsdShade.Shader.Define(stage, material.GetPath().AppendChild('Texture'))
            sampler.CreateIdAttr('UsdUVTexture')
            sampler.CreateInput('file', Sdf.ValueTypeNames.Asset).Set(os.path.relpath(texture, path.parent))
            sampler.CreateInput('sourceColorSpace', Sdf.ValueTypeNames.Token).Set('sRGB')
            sampler.CreateInput('st', Sdf.ValueTypeNames.Float2).ConnectToSource(
                reader.CreateOutput('result', Sdf.ValueTypeNames.Float2))
            if sha(texture) == CAMERA_ATLAS_SHA:
                sampler.CreateInput('scale', Sdf.ValueTypeNames.Float4).Set(Gf.Vec4f(*CAMERA_ATLAS_GAIN, 1.))
            diffuse.ConnectToSource(sampler.CreateOutput('rgb', Sdf.ValueTypeNames.Float3))
    material.CreateSurfaceOutput().ConnectToSource(surface.CreateOutput('surface', Sdf.ValueTypeNames.Token))
    UsdShade.MaterialBindingAPI.Apply(body.GetPrim()).Bind(material)


def author_articulation(urdf, destination, *, nominal_sha=None):
    """Bake URDF coordinates into USD, retaining fixed masses and optical datums."""
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade
    from ..fingertip_pads import PAD
    from ..robot_appearance import photographed_surfaces

    urdf, destination = Path(urdf).resolve(), Path(destination).resolve()
    if destination.exists():
        raise FileExistsError(destination)
    model, links, joints, poses, base = _rig(urdf)
    stage = Usd.Stage.CreateNew(str(destination))
    UsdGeom.SetStageMetersPerUnit(stage, 1.)
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    root = UsdGeom.Xform.Define(stage, '/' + ROBOT_PRIM)
    stage.SetDefaultPrim(root.GetPrim())
    stage.GetRootLayer().customLayerData = {SOURCE_HASH: sha(urdf)}
    inertias = {name: _inertia(link) for name, link in links.items()}
    bodies = {name: root.GetPath().AppendChild(name) for name in links if inertias[name] is not None}
    materials = {m.get('name'): m.find('color') for m in model.findall('material')}
    finishes = photographed_surfaces(model, nominal_sha or sha(urdf))
    for name, link in links.items():
        if name not in bodies:
            edge, = [joint for joint in joints.values() if joint.find('child').get('link') == name]
            parent = edge.find('parent').get('link')
            if edge.get('type') != 'fixed' or link.find('collision') is not None or link.find('visual') is not None:
                raise ValueError('Inertial required for physical link ' + name)
            frame = UsdGeom.Xform.Define(stage, bodies[parent].AppendChild(name))
            _transform(frame, origin(edge.find('origin')), Gf, UsdGeom)
            continue
        link_prim = UsdGeom.Xform.Define(stage, bodies[name])
        _transform(link_prim, poses[name], Gf, UsdGeom)
        UsdPhysics.RigidBodyAPI.Apply(link_prim.GetPrim())
        mass, center, moments, axes = inertias[name]
        inertia = UsdPhysics.MassAPI.Apply(link_prim.GetPrim())
        inertia.CreateMassAttr(mass)
        inertia.CreateCenterOfMassAttr(Gf.Vec3f(*center))
        inertia.CreateDiagonalInertiaAttr(Gf.Vec3f(*moments))
        inertia.CreatePrincipalAxesAttr(_quat(axes, Gf))
        for field in ('visual', 'collision'):
            for index, part in enumerate(link.findall(field)):
                geometry, mesh = _geometry(stage, bodies[name].AppendChild(f'{field}_{index}'), part, urdf.parent)
                if field == 'visual':
                    material = part.find('material')
                    color_node = material.find('color') if material is not None else None
                    if color_node is None and material is not None:
                        color_node = materials.get(material.get('name'))
                    color = [.5] * 3 if color_node is None else list(map(float, color_node.get('rgba').split()[:3]))
                    finish = finishes.get(f'robot_{name}_{index}')
                    _appearance(stage, geometry, mesh,
                                finish['color']['value'] if finish else color,
                                finish['material']['roughness']['value'] if finish else
                                .95 if part.get('name') == PAD else .6, destination)
                elif part.get('name') == PAD or part.get('name', '').startswith('finger_hull_'):
                    prim = geometry.GetPrim()
                    prim.AddAppliedSchema('PhysxCollisionAPI')
                    prim.CreateAttribute('physxCollision:contactOffset', Sdf.ValueTypeNames.Float, custom=False).Set(.0005)
                    prim.CreateAttribute('physxCollision:restOffset', Sdf.ValueTypeNames.Float, custom=False).Set(0.)
                    if part.get('name') == PAD:
                        prim.SetCustomDataByKey('urdf_collision_name', PAD)
                        contact = UsdShade.Material.Define(stage, root.GetPath().AppendChild('FingertipContact'))
                        physics = UsdPhysics.MaterialAPI.Apply(contact.GetPrim())
                        physics.CreateStaticFrictionAttr(1.)
                        physics.CreateDynamicFrictionAttr(1.)
                        physics.CreateRestitutionAttr(0.)
                        contact.GetPrim().AddAppliedSchema('PhysxMaterialAPI')
                        contact.GetPrim().CreateAttribute('physxMaterial:frictionCombineMode',
                                                          Sdf.ValueTypeNames.Token, custom=False).Set('max')
                        UsdShade.MaterialBindingAPI.Apply(prim).Bind(contact, materialPurpose='physics')
    joint_root = root.GetPath().AppendChild('Joints')
    anchor = UsdPhysics.FixedJoint.Define(stage, joint_root.AppendChild('root_joint'))
    anchor.CreateBody1Rel().SetTargets([bodies[base]])
    # Fixed-base articulation roots belong on the world-to-base joint.
    # https://openusd.org/release/api/class_usd_physics_articulation_root_a_p_i.html
    UsdPhysics.ArticulationRootAPI.Apply(anchor.GetPrim())
    for name, joint in joints.items():
        parent, child = (joint.find(key).get('link') for key in ('parent', 'child'))
        if child not in bodies:
            continue
        matrix = origin(joint.find('origin'))
        axes = np.eye(3)
        if joint.get('type') == 'revolute':
            edge = UsdPhysics.RevoluteJoint.Define(stage, joint_root.AppendChild(name))
            axis = np.fromstring(joint.find('axis').get('xyz'), sep=' ')
            axes = Rotation.align_vectors([axis / np.linalg.norm(axis)], [[1., 0., 0.]])[0].as_matrix()
            edge.CreateAxisAttr('X')
            limit = joint.find('limit')
            edge.CreateLowerLimitAttr(np.rad2deg(float(limit.get('lower'))))
            edge.CreateUpperLimitAttr(np.rad2deg(float(limit.get('upper'))))
            drive = UsdPhysics.DriveAPI.Apply(edge.GetPrim(), 'angular')
            drive.CreateTypeAttr('force')
            drive.CreateMaxForceAttr(float(limit.get('effort')))
            drive.CreateTargetPositionAttr(0.)
        else:
            edge = UsdPhysics.FixedJoint.Define(stage, joint_root.AppendChild(name))
        edge.CreateBody0Rel().SetTargets([bodies[parent]])
        edge.CreateBody1Rel().SetTargets([bodies[child]])
        edge.CreateLocalPos0Attr(Gf.Vec3f(*matrix[:3, 3]))
        edge.CreateLocalRot0Attr(_quat(matrix[:3, :3] @ axes, Gf))
        edge.CreateLocalRot1Attr(_quat(axes, Gf))
    stage.GetRootLayer().Save()
    return destination


def verify_articulation(urdf, asset):
    """Check joint zero, sign, limits, link frames, collider counts and inertia."""
    from pxr import Usd, UsdGeom, UsdPhysics

    _, links, joints, poses, base = _rig(urdf)
    stage = Usd.Stage.Open(str(asset))
    if stage.GetRootLayer().customLayerData.get(SOURCE_HASH) != sha(urdf):
        raise ValueError('Isaac articulation was not derived from this dynamics URDF')
    root = stage.GetDefaultPrim()
    if not root or UsdGeom.GetStageMetersPerUnit(stage) != 1. or UsdGeom.GetStageUpAxis(stage) != 'Z':
        raise ValueError('Isaac articulation must declare a metre, Z-up default prim')
    prims = list(Usd.PrimRange(root))
    anchors = [p for p in prims if p.HasAPI(UsdPhysics.ArticulationRootAPI)]
    if (len(anchors) != 1 or not anchors[0].IsA(UsdPhysics.FixedJoint)
            or UsdPhysics.FixedJoint(anchors[0]).GetBody1Rel().GetTargets() != [root.GetPath().AppendChild(base)]):
        raise ValueError('Isaac fixed-base ArticulationRoot does not anchor the URDF root link')
    by_name = {p.GetName(): p for p in prims if p.IsA(UsdGeom.Xform)}
    cache = UsdGeom.XformCache()
    error = max(float(np.max(np.abs(np.asarray(cache.GetLocalToWorldTransform(by_name[n])).T - pose)))
                for n, pose in poses.items())
    if error > 1e-7:
        raise ValueError('USD link transforms differ from zero-radian URDF FK')
    colliders = {}
    for name, link in links.items():
        prim = by_name[name]
        collision = link.findall('collision')
        if len(collision) != sum(child.HasAPI(UsdPhysics.CollisionAPI) for child in prim.GetChildren()):
            raise ValueError('USD collision part count differs for ' + name)
        colliders[name] = len(collision)
        for i, part in enumerate(collision):
            collider = prim.GetChild(f'collision_{i}')
            geometry, = part.find('geometry')
            frame = origin(part.find('origin'))
            if geometry.tag == 'box':
                frame[:3, :3] = frame[:3, :3] @ np.diag(np.fromstring(geometry.get('size'), sep=' '))
            if (not collider.HasAPI(UsdPhysics.CollisionAPI)
                    or not np.allclose(np.asarray(UsdGeom.Xformable(collider).GetLocalTransformation()).T,
                                       frame, atol=1e-8, rtol=0)):
                raise ValueError('USD collision transform differs for ' + name)
            if geometry.tag == 'mesh':
                mesh, _ = mesh_data(Path(urdf).parent / geometry.get('filename'))
                scale = np.fromstring(geometry.get('scale', '1 1 1'), sep=' ')
                points = np.asarray(UsdGeom.Mesh(collider).GetPointsAttr().Get())
                if (points.shape != mesh.shape or not np.allclose(points, mesh * scale, atol=1e-7, rtol=0)
                        or UsdPhysics.MeshCollisionAPI(collider).GetApproximationAttr().Get() != 'convexHull'):
                    raise ValueError('USD collision mesh differs for ' + name)
        if inertia := _inertia(link):
            mass, center, moments, axes = inertia
            api = UsdPhysics.MassAPI(prim)
            actual = _rotation(api.GetPrincipalAxesAttr().Get())
            tensor = actual @ np.diag(api.GetDiagonalInertiaAttr().Get()) @ actual.T
            if (not prim.HasAPI(UsdPhysics.RigidBodyAPI) or not np.isclose(api.GetMassAttr().Get(), mass)
                    or not np.allclose(api.GetCenterOfMassAttr().Get(), center, atol=1e-8, rtol=0)
                    or not np.allclose(tensor, axes @ np.diag(moments) @ axes.T, atol=1e-11, rtol=1e-5)):
                raise ValueError('USD inertia differs for ' + name)
    revolute = {p.GetName(): UsdPhysics.RevoluteJoint(p) for p in prims if p.IsA(UsdPhysics.RevoluteJoint)}
    expected = {name: joint for name, joint in joints.items() if joint.get('type') == 'revolute'}
    if revolute.keys() != expected.keys():
        raise ValueError('USD revolute joints differ from URDF')
    for name, joint in expected.items():
        edge = revolute[name]
        parent, child = (joint.find(key).get('link') for key in ('parent', 'child'))
        if (edge.GetBody0Rel().GetTargets() != [by_name[parent].GetPath()]
                or edge.GetBody1Rel().GetTargets() != [by_name[child].GetPath()]):
            raise ValueError('USD joint bodies differ for ' + name)
        matrix = origin(joint.find('origin'))
        child_rotation = _rotation(edge.GetLocalRot1Attr().Get())
        parent_rotation = _rotation(edge.GetLocalRot0Attr().Get())
        axis = np.fromstring(joint.find('axis').get('xyz'), sep=' ')
        axis /= np.linalg.norm(axis)
        if (edge.GetAxisAttr().Get() != 'X' or not np.allclose(child_rotation[:, 0], axis, atol=1e-6)
                or not np.allclose(parent_rotation @ child_rotation.T, matrix[:3, :3], atol=1e-6)
                or not np.allclose(edge.GetLocalPos0Attr().Get(), matrix[:3, 3], atol=1e-7)
                or not np.allclose(edge.GetLocalPos1Attr().Get(), 0.)):
            raise ValueError('USD joint zero frame or signed axis differs for ' + name)
        limit = joint.find('limit')
        limits = [float(limit.get(key)) for key in ('lower', 'upper')]
        if not np.allclose(np.deg2rad([edge.GetLowerLimitAttr().Get(), edge.GetUpperLimitAttr().Get()]),
                           limits, atol=1e-7, rtol=0):
            raise ValueError('USD joint limits differ for ' + name)
        if not edge.GetPrim().HasAPI(UsdPhysics.DriveAPI, 'angular'):
            raise ValueError('USD angular drive is missing for ' + name)
    return {'joint_names': sorted(revolute), 'links': list(poses),
            'max_zero_fk_matrix_error': error, 'collision_parts': colliders}


def compose_robot(scene_path, asset, scene):
    """Package an articulated reference at the canonical Robot Base pose."""
    from pxr import Gf, Usd, UsdGeom, UsdPhysics
    from ..scene import world_pose

    stage = Usd.Stage.Open(str(scene_path))
    root = stage.GetDefaultPrim().GetPath()
    if stage.GetPrimAtPath(root.AppendChild(ROBOT_PRIM)):
        raise ValueError('Scene object name conflicts with the Isaac Robot prim')
    robot = UsdGeom.Xform.Define(stage, root.AppendChild(ROBOT_PRIM))
    robot.GetPrim().GetReferences().AddReference('./' + os.path.relpath(asset, scene_path.parent))
    pose = world_pose(scene, {'frame': 'robot_base', 'pose': {'value': np.eye(4).tolist()}})
    _transform(robot, pose, Gf, UsdGeom)
    anchor = UsdPhysics.FixedJoint.Get(stage, robot.GetPath().AppendPath('Joints/root_joint'))
    anchor.CreateLocalPos0Attr(Gf.Vec3f(*pose[:3, 3]))
    anchor.CreateLocalRot0Attr(_quat(pose[:3, :3], Gf))
    for obj in scene['objects']:
        if obj['role'] == 'reference_robot':
            stage.GetPrimAtPath(root.AppendChild(obj['id'])).SetActive(False)
    stage.GetRootLayer().Save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('urdf', type=Path)
    parser.add_argument('usd', type=Path)
    parser.add_argument('--create', action='store_true')
    parser.add_argument('--nominal-urdf', type=Path)
    args = parser.parse_args()
    if args.create:
        author_articulation(args.urdf, args.usd, nominal_sha=sha(args.nominal_urdf) if args.nominal_urdf else None)
    print(json.dumps(verify_articulation(args.urdf, args.usd), indent=2))


if __name__ == '__main__':
    main()
