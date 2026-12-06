"""Fingertip collision can change without rebinding the measured-q URDF."""

import xml.etree.ElementTree as ET

import pytest

from real2sim_builder.files import sha, write
from real2sim_builder.fingertip_pads import (
    FINGER_COLLISION, PAD, shared_fingertip_model, verify_fingertip_model,
)


def test_shared_fingertip_urdf_preserves_coordinate_model_and_checks_mesh_sha(tmp_path):
    mesh = tmp_path / 'pad.obj'
    mesh.write_text('v 0 0 0\n')
    nominal = tmp_path / 'robot.urdf'
    root = ET.Element('robot', name='fingers')
    for link_name, index in FINGER_COLLISION.items():
        link = ET.SubElement(root, 'link', name=link_name)
        for _ in range(index + 1):
            collision = ET.SubElement(link, 'collision')
            ET.SubElement(ET.SubElement(collision, 'geometry'), 'mesh', filename=mesh.name)
    joint = ET.SubElement(root, 'joint', name='gripper', type='revolute')
    ET.SubElement(joint, 'axis', xyz='0 0 1')
    ET.ElementTree(root).write(nominal)
    for link_name, index in FINGER_COLLISION.items():
        link = root.find(f"./link[@name='{link_name}']")
        link.remove(link.findall('collision')[index])
        for kind, name in (('visual', PAD), ('collision', 'finger_hull_00'), ('collision', PAD)):
            part = ET.SubElement(link, kind, name=name)
            ET.SubElement(ET.SubElement(part, 'geometry'), 'mesh', filename=mesh.name)
    padded = tmp_path / 'padded.urdf'
    ET.ElementTree(root).write(padded)
    rig = tmp_path / 'rig.yaml'
    write(rig, {'model': {'path': nominal.name}})
    binding = tmp_path / 'fingertip_pads/binding.json'
    write(binding, {'schema': 'real2sim.fingertip-rig/1', 'rig_sha256': sha(rig),
                    'nominal_model_sha256': sha(nominal), 'model': padded.name,
                    'files': {path.name: sha(path) for path in (padded, mesh)}})

    assert shared_fingertip_model(rig) == padded
    mesh.write_text('v 1 0 0\n')
    with pytest.raises(ValueError, match='mesh changed'):
        shared_fingertip_model(rig)
    joint.find('axis').set('xyz', '0 0 -1')
    ET.ElementTree(root).write(padded)
    with pytest.raises(ValueError, match='changed nominal robot geometry'):
        verify_fingertip_model(nominal, padded)
