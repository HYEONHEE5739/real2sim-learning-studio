"""Unknown primitive dimensions may fit; measured axes and asset versions stay fixed."""
import copy
import numpy as np






def test_native_changed_box_dimensions_match_fresh_compilation(tmp_path):
    from test_builder_export import legacy_scene
    from real2sim_builder.rendering import Renderer
    scene=legacy_scene();scene['objects'][1]['dimensions']['provenance']='estimated'
    original=copy.deepcopy(scene);changed=copy.deepcopy(scene)
    changed['objects'][1]['dimensions']['value'][0]*=1.4
    with Renderer(scene,tmp_path,tmp_path/'old') as renderer:
        before=renderer.mask('side','block');renderer.update_scene(changed)
        mask=renderer.mask('side','block');rgb=renderer.rgb('side');depth=renderer.depth('side')
        with Renderer(changed,tmp_path,tmp_path/'new') as fresh:
            assert np.array_equal(mask,fresh.mask('side','block'))
            assert np.array_equal(rgb,fresh.rgb('side'))
            assert np.allclose(depth,fresh.depth('side'))
        assert not np.array_equal(before,mask)
        renderer.update_scene(scene)
        assert np.array_equal(renderer.mask('side','block'),before)
    assert scene==original
