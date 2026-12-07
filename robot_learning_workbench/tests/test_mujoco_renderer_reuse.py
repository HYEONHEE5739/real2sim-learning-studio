"""Renderer reuse with real software EGL and independent native states."""
import threading

import mujoco
import numpy as np
import pytest

from robot_learning_workbench.engines.mujoco import rendering
from test_source_preview_marker import marker_model


def test_workers_reuse_renderers_and_close_on_the_creating_thread(monkeypatch):
    model, _, binding = marker_model()
    states = [mujoco.MjData(model) for _ in range(2)]
    for index, data in enumerate(states):
        data.qpos[binding.q_indices[0]] = index * 0.2
        mujoco.mj_forward(model, data)
    native = mujoco.Renderer
    with native(model, height=binding.height, width=binding.width) as fresh:
        expected = [[rendering.camera_rgb(fresh, data, camera) for camera in ('side', 'wrist')]
                    for data in states]

    created, closed = [], []
    class CountedRenderer(native):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.thread_id = threading.get_ident()
            created.append(self.thread_id)

        def close(self):
            if self._gl_context is not None:
                assert self.thread_id == threading.get_ident()
                closed.append(self.thread_id)
            super().close()

    monkeypatch.setattr(mujoco, 'Renderer', CountedRenderer)

    def capture(data, *, renderer_slot):
        renderer = renderer_slot.get()
        assert renderer.thread_id == threading.get_ident()
        return [rendering.camera_rgb(renderer, data, camera) for camera in ('side', 'wrist')]

    with pytest.raises(ValueError, match='attempt failed'):
        with rendering.render_workers(model, binding, 2, 'test-render') as submit:
            for _ in range(3):
                pending = [submit(index, capture, state) for index, state in enumerate(states)]
                for i, result in enumerate(pending):
                    for rgb, reference in zip(result.result(), expected[i], strict=True):
                        np.testing.assert_array_equal(rgb, reference)
            raise ValueError('attempt failed')

    assert len(created) == 2 and len(set(created)) == 2
    assert sorted(closed) == sorted(created)


def test_source_target_fk_uses_only_kinematics(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from robot_learning_workbench.engines.mujoco.source import collect_episode

    model, data, binding = marker_model()
    requested = np.array([0.12, -0.25, 0.4, 0.02, -0.1, 0.3])
    reference = mujoco.MjData(model)
    reference.qpos[:] = requested
    mujoco.mj_forward(model, reference)
    poses = []
    kinematics = mujoco.mj_kinematics

    def observe(model, fk):
        assert fk is not data
        kinematics(model, fk)
        poses.append((fk.site_xpos.copy(), fk.site_xmat.copy()))

    monkeypatch.setattr(mujoco, 'mj_kinematics', observe)
    _, _, _, status = collect_episode(
        model, data, binding, SimpleNamespace(folder=tmp_path/'episode'),
        episode_id='first', frames=2, read_target=lambda: requested, events=lambda _: None, commands=lambda: ())
    assert status == 'completed' and len(poses) == 2
    for position, rotation in poses:
        np.testing.assert_array_equal(position, reference.site_xpos)
        np.testing.assert_array_equal(rotation, reference.site_xmat)
