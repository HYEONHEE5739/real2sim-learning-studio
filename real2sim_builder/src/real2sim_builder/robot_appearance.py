"""Visual-only defaults for the photographed SO-101 Wrist Cam assembly."""
from .scene import value

# The same CAD materials can be printed in other colors. Bind this finish to the
# selected assembled URDF, never to a joint name, a scene name or a device port.
WRIST_CAM_URDF = 'c5d8128a0b5a9ef531ae91ca80764f4658c8f95a892a61c7446f0a52bac22272'
_PHOTO_FINISHES = {
    '3d_printed': ((76, 49, 117), .70),
    'sts3215': ((25, 24, 32), .78),
}
# This atlas contains the dark housing, silver hinge and pale pad in separate UV regions.
CAMERA_ATLAS_SHA = '131666a43ac606005911ddf1799898a4e4eae2b45eb2834cf933b291c5eebb82'
CAMERA_ATLAS_GAIN = (.49, .50, .53)
PHOTO_EVIDENCE = 'SO-101 Wrist Cam: colorblock-pickplace phone and Side/Wrist photographs'
LEGACY_UNASSIGNED_COLOR = [.55, .3, .8]


def _linear_channel(byte):
    """Decode a display sRGB swatch for a linear diffuse shader."""
    channel = byte / 255
    return channel / 12.92 if channel <= .04045 else ((channel + .055) / 1.055) ** 2.4


def photographed_surfaces(root, urdf_sha):
    """Canonical appearances by reference visual ID, leaving explicit colors intact."""
    surfaces = {}
    if urdf_sha != WRIST_CAM_URDF:
        return surfaces
    evidence = [PHOTO_EVIDENCE]
    for link in root.findall('link'):
        for index, visual in enumerate(link.findall('visual')):
            material = visual.find('material')
            if material is None or len(material) or material.get('name') not in _PHOTO_FINISHES:
                continue
            rgb, roughness = _PHOTO_FINISHES[material.get('name')]
            surfaces[f"robot_{link.get('name')}_{index}"] = {
                'color': value([_linear_channel(c) for c in rgb], 'estimated', evidence),
                'material': {'roughness': value(roughness, 'estimated', evidence),
                             'metallic': value(0., 'estimated', evidence)},
            }
    return surfaces
