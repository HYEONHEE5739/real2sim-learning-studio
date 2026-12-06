"""Resolve the shared Wrist Cam execution URDF without changing measured-q identity."""

from pathlib import Path
import xml.etree.ElementTree as ET

from .files import read, sha
from .scene import local_path

PAD = 'fingertip_pad'
# The mounting carrier and wrist camera remain outside these two finger meshes.
FINGER_COLLISION = {'gripper': 1, 'jaw': 0}


def verify_fingertip_model(nominal, padded):
    """Allow only the named finger visuals and replacement Collision parts."""
    base = ET.parse(nominal).getroot()
    variant = ET.parse(padded).getroot()
    for name, index in FINGER_COLLISION.items():
        original = base.find(f"./link[@name='{name}']")
        link = variant.find(f"./link[@name='{name}']")
        if original is None or link is None:
            raise ValueError('Fingertip URDF requires the two nominal finger links')
        visual = link.findall(f"./visual[@name='{PAD}']")
        collisions = link.findall(f"./collision[@name='{PAD}']")
        replacements = [part for part in link.findall('collision')
                        if part.get('name', '').startswith('finger_hull_')]
        if len(visual) != 1 or len(collisions) != 1 or not replacements:
            raise ValueError(f'{name}: missing pad visual, pad collider or finger hulls')
        for part in [*visual, *collisions, *replacements]:
            geometry = part.findall('geometry')
            mesh = geometry[0].find('mesh') if len(geometry) == 1 else None
            filename = Path(mesh.get('filename', '')) if mesh is not None else Path()
            if (mesh is None or filename.is_absolute() or '..' in filename.parts
                    or filename.suffix != '.obj' or len(part.find('geometry')) != 1):
                raise ValueError(f'{name}: fingertip parts require link-local OBJ meshes')
        for part in [*visual, *collisions, *replacements]:
            link.remove(part)
        previous = original.findall('collision')[index]
        link.insert(list(original).index(previous), previous)
    # Canonicalization ignores XML formatting and attribute order only.
    if ET.canonicalize(ET.tostring(base), strip_text=True) != ET.canonicalize(
            ET.tostring(variant), strip_text=True):
        raise ValueError('Fingertip URDF changed nominal robot geometry outside the pads, FK or inertials')


def shared_fingertip_model(rig_manifest):
    """Return the verified optional execution URDF alongside the nominal Rig."""
    from .export import verify_native_closure

    rig_manifest = Path(rig_manifest)
    root = rig_manifest.parent
    descriptor = root / 'fingertip_pads/binding.json'
    if not descriptor.is_file():
        return None
    binding = read(descriptor)
    current = read(rig_manifest)
    nominal = local_path(root, current['model']['path'])
    if (binding.get('schema') != 'real2sim.fingertip-rig/1'
            or binding.get('rig_sha256') != sha(rig_manifest)
            or binding.get('nominal_model_sha256') != sha(nominal)):
        raise ValueError('Shared fingertip model differs from the selected Robot Rig')
    model = local_path(root, binding['model'])
    closure = verify_native_closure(root, model)
    actual = {path.relative_to(root).as_posix(): sha(path) for path in closure}
    if actual != binding['files']:
        raise ValueError('Shared fingertip URDF or mesh changed from its manifest')
    verify_fingertip_model(nominal, model)
    return model
