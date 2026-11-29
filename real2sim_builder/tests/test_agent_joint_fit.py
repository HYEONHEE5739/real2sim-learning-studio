import copy

import numpy as np
import pytest
from PIL import Image

from real2sim_builder.calibration import geometry
from real2sim_builder.calibration.camera import project_point
from real2sim_builder.files import write
from real2sim_builder.observations import register_image
from real2sim_builder.project import Project
from real2sim_builder.scene import value
from test_builder_export import legacy_scene


def test_other_layout_fit_keeps_static_objects_out_of_robot_residuals(tmp_path):
    from real2sim_builder.observations import landmark_in_scope
    from real2sim_builder.validation import frame_landmark_metrics
    from real2sim_builder.automation import fitting_scores

    scene = legacy_scene()
    scene['frames']['robot_base'] = {'parent':'world','transform': value(np.eye(4).tolist(),'estimated')}
    camera = scene['cameras'][0]
    view = {'id':'off_layout','image_id':'off_layout','comparison_scope':'robot_context_only',
            'split':'train','resolution':[160,120],'q_measured':[0.]}
    points = [{'frame':'world','point_m':[0.,0.,0.]},
              {'object':'block','point_m':[0.,0.,0.]},
              {'frame':'robot_base','point_m':[0.,0.,0.]}]
    for point in points:
        point.update(observation=view['id'],uv=[36,44])
    assert [landmark_in_scope(scene,view,row) for row in points]==[False,False,True]
    residuals=frame_landmark_metrics(scene,camera,view,{'landmarks':points})
    assert len(residuals)==1 and residuals[0]['object_id']=='frame:robot_base'
    assert list(fitting_scores({'images':[{**view,'frame_landmarks':residuals}]}).values())==[
        [residuals[0]['landmark_rmse_px']]]


def test_declared_mask_is_bound_to_the_observation_not_image_path():
    from real2sim_builder.validation import mask_matches_view

    mask={'observation':'one','image':'input/shared.png'}
    assert mask_matches_view(mask,{'id':'one','path':mask['image']})
    assert not mask_matches_view(mask,{'id':'two','path':mask['image']})
    assert mask_matches_view({'image':mask['image']},{'id':'two','path':mask['image']})
