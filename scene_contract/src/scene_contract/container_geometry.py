"""Recover a local +Z cup cavity from convex collision parts in metres."""
import json
from pathlib import Path
import struct

import numpy as np

from .transforms import resolve_transform, validate_transform


class UnsupportedContainer(ValueError):
    """The supplied common collision geometry cannot describe an open cup."""


_EPS = 1e-7


def _triangles(path, data):
    suffix = Path(path).suffix.lower()
    if suffix == '.obj':
        vertices, faces = [], []
        for line in data.decode().splitlines():
            row = line.split('#', 1)[0].split()
            if row and row[0] == 'v':
                vertices.append([float(value) for value in row[1:4]])
            elif row and row[0] == 'f':
                face = [int(value.split('/')[0]) for value in row[1:]]
                if len(face) < 3 or 0 in face:
                    raise ValueError('Invalid OBJ face')
                indices = [len(vertices) + i if i < 0 else i - 1 for i in face]
                faces.extend((indices[0], a, b) for a, b in zip(indices[1:], indices[2:]))
        return np.asarray(vertices), np.asarray(faces)
    if suffix == '.json':
        mesh = json.loads(data)
        if type(mesh.get('schema_version')) is not int or mesh['schema_version'] != 1:
            raise ValueError('Unsupported collision mesh JSON schema')
        return np.asarray(mesh['vertices_m']), np.asarray(mesh['triangles'])
    if suffix == '.stl':
        count = struct.unpack_from('<I', data, 80)[0] if len(data) >= 84 else 0
        if len(data) == 84 + 50 * count:
            layout = np.dtype([('normal', '<f4', 3), ('triangle', '<f4', (3, 3)), ('attribute', '<u2')])
            vertices = np.frombuffer(data, dtype=layout, offset=84)['triangle'].reshape(-1, 3)
        else:
            vertices = np.asarray([[float(n) for n in row.split()[1:]]
                                   for row in data.splitlines() if row.strip().startswith(b'vertex ')])
        return vertices, np.arange(len(vertices)).reshape(-1, 3)
    raise ValueError(f'Unsupported collision mesh format {suffix}')


def _mesh_edges(path, data):
    try:
        vertices, faces = _triangles(path, data)
        if (vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all()
                or faces.ndim != 2 or faces.shape[1] != 3 or not len(faces)
                or faces.dtype.kind not in 'iu' or faces.min() < 0 or faces.max() >= len(vertices)):
            raise ValueError('Invalid collision vertices or triangles')
        binary_stl = vertices.dtype.kind == 'f' and vertices.dtype.itemsize == 4
        vertices = vertices.astype(np.float64, copy=False)
        # Each endpoint contributes at most half a float32 rounding step to an edge.
        edge_noise = np.finfo(np.float32).eps * np.linalg.norm(np.max(np.abs(vertices), axis=0)) if binary_stl else 0.
        vertices, ids = np.unique(vertices, axis=0, return_inverse=True)
        faces = ids[faces]
        if len(vertices) < 4 or np.linalg.matrix_rank(vertices - vertices[0], tol=_EPS) != 3:
            raise ValueError('Collision part must be a 3D solid')
        edges, use_count = np.unique(
            np.sort(np.stack((faces, np.roll(faces, -1, axis=1)), -1).reshape(-1, 2), axis=1),
            axis=0, return_counts=True)
        if not np.all(use_count == 2) or len(np.unique(faces)) != len(vertices):
            raise ValueError('Collision part must be a closed surface')
        a, b, c = vertices[faces].transpose(1, 0, 2)
        first, second = b - a, c - a
        normal = np.cross(first, second)
        length = np.linalg.norm(normal, axis=1)
        if np.any(length < _EPS ** 2):
            raise ValueError('Degenerate collision face')
        for origin, u, v, axis, area in zip(a, first, second, normal / length[:, None], length):
            offset = vertices - origin
            distance = offset @ axis
            if distance.min() >= -_EPS or distance.max() <= _EPS:
                continue
            if edge_noise:
                # Bound perturbations to det(u, v, offset) from quantized vertices.
                # Thin triangles amplify plane error when we divide by their area.
                first_order = area + np.linalg.norm(np.cross(u, offset), axis=1) + np.linalg.norm(np.cross(v, offset), axis=1)
                higher_order = np.linalg.norm(u) + np.linalg.norm(v) + np.linalg.norm(offset, axis=1) + edge_noise
                tolerance = np.maximum(_EPS, edge_noise * (first_order + edge_noise * higher_order) / area)
                if not np.any(distance < -tolerance) or not np.any(distance > tolerance):
                    continue
            raise ValueError('Collision part must be convex')
        return vertices, edges
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        raise UnsupportedContainer(f'{path}: {error}') from error


def collision_mesh_vertices(path, data):
    """Read the vertices of a closed, convex collision solid in metres."""
    return _mesh_edges(path,data)[0]


def _hull(points):
    points = sorted(set(map(tuple, points)))

    def chain(rows):
        out = []
        for x, y in rows:
            while len(out) >= 2:
                ax, ay = out[-2]
                bx, by = out[-1]
                if (bx - ax) * (y - ay) > (by - ay) * (x - ax):
                    break
                out.pop()
            out.append((x, y))
        return out

    return np.asarray(chain(points)[:-1] + chain(reversed(points))[:-1])


def _section(vertices, edges, z):
    dz = vertices[:, 2] - z
    at_z = vertices[np.abs(dz) <= _EPS, :2]
    i, j = edges.T
    crossing = (dz[i] * dz[j] < 0)
    i, j = i[crossing], j[crossing]
    t = dz[i] / (dz[i] - dz[j])
    intersections = vertices[i, :2] + t[:, None] * (vertices[j, :2] - vertices[i, :2])
    polygon = _hull(np.concatenate((at_z, intersections)))
    return polygon if len(polygon) >= 3 else None


def _radial_bounds(polygon):
    edges = np.roll(polygon, -1, axis=0) - polygon
    length = np.linalg.norm(edges, axis=1)
    # The hull is CCW. A containing section gives the floor's supported radius.
    signed = (edges[:, 1] * polygon[:, 0] - edges[:, 0] * polygon[:, 1]) / length
    if np.all(signed >= -_EPS):
        return float(-max(0., signed.min())), float(np.linalg.norm(polygon, axis=1).max()), None
    t = np.clip(-np.sum(polygon * edges, axis=1) / length**2, 0., 1.)
    nearest = polygon + t[:, None] * edges
    closest = nearest[np.argmin(np.linalg.norm(nearest, axis=1))]
    axis_angle = np.arctan2(closest[1], closest[0])
    angles = (np.arctan2(polygon[:, 1], polygon[:, 0]) - axis_angle + np.pi) % (2 * np.pi) - np.pi
    start = float((axis_angle + angles.min()) % (2 * np.pi))
    end = start + float(np.ptp(angles))
    return float(np.linalg.norm(closest)), float(np.linalg.norm(polygon, axis=1).max()), (start, end)


def _cup_section(meshes, z):
    spans, inner, outer = [], np.inf, 0.
    for vertices, edges in meshes:
        polygon = _section(vertices, edges, z)
        if polygon is None:
            continue
        radius, maximum, angular = _radial_bounds(polygon)
        if angular is None or radius <= _EPS:
            raise UnsupportedContainer('Collision solid crosses the cavity axis above the floor')
        inner, outer = min(inner, radius), max(outer, maximum)
        start, end = angular
        spans.extend(((start, min(end, 2 * np.pi)), (0., end - 2 * np.pi)) if end > 2 * np.pi
                     else ((start, end),))
    covered = 0.
    # Mesh vertices are exported as float32. Allow shared-edge round-off only.
    angular_epsilon = _EPS / max(inner, _EPS)
    for start, end in sorted(spans):
        if start > covered + angular_epsilon:
            break
        covered = max(covered, end)
    if covered < 2 * np.pi - angular_epsilon:
        raise UnsupportedContainer('Collision walls do not enclose the cavity around local +Z')
    return [float(z), inner, outer]


def infer_container_geometry(collision, read_asset, *, frames=None, object_frame=None):
    """Return a conservative centered radial cavity profile, or raise UnsupportedContainer.

    Collision parts are closed convex meshes. The section radii describe the
    largest centered inner disk and the outer radial bound at each height.
    """
    if not collision:
        raise UnsupportedContainer('Open cup requires common collision geometry')
    parts = collision if isinstance(collision, (list, tuple)) else collision.get('parts', [collision])
    if not parts:
        raise UnsupportedContainer('Open cup requires common collision geometry')
    if len(parts) == 1:
        raise UnsupportedContainer('A single convex collision solid has no open cup cavity')
    meshes = []
    for part in parts:
        if part.get('kind') != 'mesh':
            raise UnsupportedContainer('Cup inference requires convex mesh collision parts')
        path = part['asset_path']
        vertices, edges = _mesh_edges(path, read_asset(path))
        if 'frame_id' in part and 'local_transform' in part:
            raise UnsupportedContainer('Collision needs one object-local transform or frame')
        local = (resolve_transform(frames, source=part['frame_id'], target=object_frame)
                 if 'frame_id' in part else validate_transform(part.get('local_transform', np.eye(4))))
        scale = np.asarray(part.get('scale', [1., 1., 1.]))
        if scale.shape != (3,) or scale.dtype.kind not in 'iuf' or not np.isfinite(scale).all() or np.any(scale <= 0):
            raise UnsupportedContainer('Collision scale must be positive finite XYZ')
        meshes.append(((vertices * scale) @ local[:3, :3].T + local[:3, 3], edges))

    levels = np.sort(np.concatenate([vertices[:, 2] for vertices, _ in meshes]))
    rim = float(levels[-1])
    floors = []
    for vertices, edges in meshes:
        bottom, top = vertices[:, 2].min(), vertices[:, 2].max()
        polygon = _section(vertices, edges, top)
        if polygon is not None:
            radius, _, _ = _radial_bounds(polygon)
            if radius < -_EPS:
                floors.append((float(top), float(bottom), -radius))
    if not floors:
        raise UnsupportedContainer('No collision floor spanning the cavity axis')
    floor, floor_bottom, support = max(floors)
    if rim - floor <= _EPS:
        raise UnsupportedContainer('Collision fills the cavity up to the rim')
    # Sample both sides of a collision part ending inside the cavity (e.g. a
    # bottom reinforcement ring) and regular levels for the tapered walls.
    changes = np.array([z for z in levels if floor + 4 * _EPS < z < rim - 4 * _EPS])
    changes = changes[np.r_[True, np.diff(changes) > 4 * _EPS]] if changes.size else changes
    regular = np.linspace(floor + 2 * _EPS, rim - 2 * _EPS, 25)
    heights = np.unique(np.r_[regular, changes - 2 * _EPS, changes + 2 * _EPS])
    by_height = {z: _cup_section(meshes, z) for z in heights}
    sections = list(by_height.values())
    if support + _EPS < sections[0][1]:
        raise UnsupportedContainer('Collision floor does not span the open cavity')
    typical = [by_height[z] for z in regular[1:-1]]
    return {'wall_m': float(np.median([outer - inner for _, inner, outer in typical])),
            'bottom_diameter_m': 2 * sections[0][2], 'floor_z_m': floor,
            'floor_bottom_z_m': floor_bottom, 'floor_thickness_m': floor - floor_bottom,
            'rim_z_m': rim, 'radial_sections_m': sections}
