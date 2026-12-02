"""Analytic tapered cup sections with an independently sized floor."""
import json

import numpy as np
import pytest

from scene_contract.container_geometry import UnsupportedContainer, infer_container_geometry


def prism(lower, upper):
    count = len(lower)
    triangles = [(0, i + 1, i) for i in range(1, count - 1)]
    triangles.extend((count, count + i, count + i + 1) for i in range(1, count - 1))
    for i in range(count):
        j = (i + 1) % count
        triangles.extend(((i, j, i + count), (j, j + count, i + count)))
    return json.dumps({'schema_version': 1, 'vertices_m': np.vstack((lower, upper)).tolist(),
                       'triangles': triangles}).encode()


def cup(*, omit_wall=False, omit_floor=False):
    n = 32
    angles = np.arange(n) * (2 * np.pi / n)
    circle = np.c_[np.cos(angles), np.sin(angles)]
    floor_bottom, floor, rim = -.030, -.027, .032
    assets = {}
    if not omit_floor:
        assets['floor.json'] = prism(np.c_[.026 * circle, np.full(n, floor_bottom)],
                                     np.c_[.026 * circle, np.full(n, floor)])
    for i in range(n - int(omit_wall)):
        j = (i + 1) % n
        directions = circle[[i, j, j, i]]
        assets[f'wall-{i}.json'] = prism(
            np.c_[directions * np.array([.026, .026, .0248, .0248])[:, None], np.full(4, floor)],
            np.c_[directions * np.array([.035, .035, .0338, .0338])[:, None], np.full(4, rim)])
    return {'kind': 'compound', 'parts': [{'kind': 'mesh', 'asset_path': name} for name in assets]}, assets


def test_tapered_cup_uses_exact_mesh_sections_and_separate_floor():
    collision, assets = cup()
    # Test that declared collision scale and local pose are applied before slicing.
    transform = np.eye(4)
    transform[2, 3] = .010
    for part in collision['parts']:
        part.update(scale=[2, 2, 2], local_transform=transform.tolist())
    geometry = infer_container_geometry(collision, assets.__getitem__)
    assert geometry['floor_z_m'] == pytest.approx(-.044)
    assert geometry['floor_bottom_z_m'] == pytest.approx(-.050)
    assert geometry['floor_thickness_m'] == pytest.approx(.006)
    assert geometry['rim_z_m'] == pytest.approx(.074)
    radii = np.asarray(geometry['radial_sections_m'])
    fraction = (radii[:, 0] - geometry['floor_z_m']) / (geometry['rim_z_m'] - geometry['floor_z_m'])
    outer = 2 * (.026 + .009 * fraction)
    inner = (outer - .0024) * np.cos(np.pi / 32)
    np.testing.assert_allclose(radii[:, 1], inner, atol=1e-9)
    np.testing.assert_allclose(radii[:, 2], outer, atol=1e-9)
    assert geometry['wall_m'] == pytest.approx(np.median(outer - inner))


@pytest.mark.parametrize(('omit_wall', 'omit_floor', 'message'), [
    (True, False, 'do not enclose'), (False, True, 'No collision floor')])
def test_open_sides_or_missing_floor_do_not_acquire_a_cavity(omit_wall, omit_floor, message):
    collision, assets = cup(omit_wall=omit_wall, omit_floor=omit_floor)
    with pytest.raises(UnsupportedContainer, match=message):
        infer_container_geometry(collision, assets.__getitem__)


def test_single_solid_collision_hull_is_rejected():
    collision, assets = cup()
    with pytest.raises(UnsupportedContainer, match='single convex collision solid'):
        infer_container_geometry(collision['parts'][0], assets.__getitem__)
