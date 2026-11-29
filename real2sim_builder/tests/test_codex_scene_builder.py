"""Agent authoring, Source refit and Native comparison contracts."""
import numpy as np
from PIL import Image
from real2sim_builder.project import Project
from real2sim_builder.candidate import Candidate
from real2sim_builder.files import read,sha
from test_builder_export import legacy_scene


def test_unmeasured_physics_keeps_initial_native_contacts_but_never_claims_stepping(tmp_path):
    from real2sim_builder.validation import physics_probe
    p=Project.create(tmp_path,'initial contacts');scene=legacy_scene()
    result=physics_probe(p,scene,tmp_path/'physics')
    assert result['collision_query']['status']=='QUERIED'
    assert result['collision_query']['physics_steps']==0
    assert result['collision_query']['enabled_geometries']>0
    assert result['mujoco']['steps']==0 and not result['physical_verified']
    assert scene['objects'][1]['physics']['mass_kg']['value']is None


def test_native_initial_compile_keeps_camera_distortion_and_warps_actual_pixels(tmp_path):
    import copy
    from real2sim_builder.rendering import Renderer
    from real2sim_builder.cameras import distort_render
    from real2sim_builder.validation import physics_probe
    scene=legacy_scene();clean=copy.deepcopy(scene)
    scene['cameras'][0]['distortion']['value']=[.15,0,0,0,0]
    original=copy.deepcopy(scene);p=Project.create(tmp_path,'distorted camera')
    with Renderer(clean,p.root,tmp_path/'clean')as renderer:ideal=renderer.rgb('side')
    with Renderer(scene,p.root,tmp_path/'distorted')as renderer:actual=renderer.rgb('side')
    assert np.array_equal(actual,distort_render(scene['cameras'][0],ideal))
    assert not np.array_equal(actual,ideal)
    report=physics_probe(p,scene,tmp_path/'contacts')
    assert report['collision_query']['status']=='QUERIED'
    assert scene==original
