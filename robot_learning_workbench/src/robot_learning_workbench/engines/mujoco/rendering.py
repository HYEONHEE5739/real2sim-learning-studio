"""Camera observations and previews exclude debug sites.

MuJoCo3.3.7 Renderer.update_scene / mjvOption.sitegroup:
https://mujoco.readthedocs.io/en/3.3.7/programming/visualization.html
Only visualization options change; the model, tool0 and physics state stay intact.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext


def _renderer(model, bindings):
    import mujoco
    return mujoco.Renderer(model, height=bindings.height, width=bindings.width)


class RendererSlot:
    """A lazy renderer owned by the thread running this simulation slot."""

    def __init__(self, model, bindings):
        self.model = model
        self.bindings = bindings
        self.renderer = None

    def get(self):
        if self.renderer is None:
            self.renderer = _renderer(self.model, self.bindings)
        return self.renderer

    def close(self):
        if self.renderer is not None:
            renderer, self.renderer = self.renderer, None
            renderer.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def episode_renderer(model, bindings, slot):
    """Borrow a run's renderer, or own one for a standalone episode call."""
    return _renderer(model, bindings) if slot is None else nullcontext(slot.get())


@contextmanager
def render_workers(model, bindings, count, name):
    """Pin each used environment's jobs and GL cleanup to one thread."""
    workers = {}
    with ExitStack() as stack:
        def submit(index, task, /, *args, **kwargs):
            if not 0 <= index < count:
                raise ValueError('Invalid MuJoCo render slot')
            if index not in workers:
                executor = stack.enter_context(ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix=f'{name}-{index}'))
                workers[index] = executor, RendererSlot(model, bindings)
            executor, slot = workers[index]
            return executor.submit(task, *args, renderer_slot=slot, **kwargs)

        try:
            yield submit
        finally:
            # Queue closure after any in-flight attempt and before joining workers.
            closures = [executor.submit(slot.close) for executor, slot in workers.values()]
            for closed in closures:
                closed.result()


def camera_rgb(renderer,data,camera,*,option=None,decorate=None):
    import mujoco
    from real2sim_builder.rendering import mujoco_display_rgb

    if option is None:
        option=mujoco.MjvOption()
    option.sitegroup[:]=0
    renderer.update_scene(data,camera=camera,scene_option=option)
    if decorate is not None:
        decorate()
    return mujoco_display_rgb(renderer.render())
