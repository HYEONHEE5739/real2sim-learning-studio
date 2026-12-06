from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import pytest
from robot_learning_workbench import run as w
from robot_learning_workbench.recipe import read_recipe


def request(tmp_path,request_id='intent'):
    (tmp_path/'data/meta').mkdir(parents=True,exist_ok=True);(tmp_path/'data/meta/info.json').write_text('{}');(tmp_path/'train.json').write_text('{"policy":{"type":"act"}}')
    path=tmp_path/'train.yaml';path.write_text('''schema_version: 1
stage: train
inputs: {dataset: data, training_config: train.json}
execution: {mode: scratch}
output: {directory: output}
''')
    return w.StartRequest(request_id,path,read_recipe(path).sha256,'train',tmp_path/'output')


def test_concurrent_same_request_starts_only_one_process(tmp_path,monkeypatch):
    calls=[]
    class Process:
        pid=123456
    monkeypatch.setattr(w.subprocess,'Popen',lambda *a,**kw:(calls.append(a),Process())[1])
    req=request(tmp_path)
    def start(_):
        try:return w.start(req)
        except w.RunError as ex:
            assert ex.code=='RUN_STATE_UNKNOWN';return None  # in-progress durable claim, never launch again
    with ThreadPoolExecutor(max_workers=8) as pool:handles=list(pool.map(start,range(8)))
    handle=next(h for h in handles if h)
    assert len(calls)==1 and w.start(req).run_id==handle.run_id
    assert all(h is None or h.run_id==handle.run_id for h in handles)
    with pytest.raises(w.RunError) as ex:w.start(replace(req,expected_recipe_sha256='f'*64))
    assert ex.value.code=='REQUEST_CONFLICT'


def test_partial_claim_is_unknown_and_not_removed(tmp_path,monkeypatch):
    req=request(tmp_path);root=tmp_path/'runs';(root/'requests').mkdir(parents=True)
    path=root/'requests'/(w._sha(req.request_id.encode())+'.json');path.write_bytes(b'')
    with pytest.raises(w.RunError) as ex:w.start(req,run_root=root)
    assert ex.value.code=='RUN_STATE_UNKNOWN' and path.read_bytes()==b''


def test_different_requests_cannot_reserve_same_output(tmp_path,monkeypatch):
    class Process:pid=123456
    calls=[];monkeypatch.setattr(w.subprocess,'Popen',lambda *a,**kw:(calls.append(a),Process())[1])
    req=request(tmp_path);w.start(req)
    with pytest.raises(w.RunError):w.start(replace(req,request_id='second'))
    assert len(calls)==1


def test_project_scene_input_allows_sibling_output(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'project.yaml').write_text('{}')
    path = tmp_path / 'source.yaml'
    path.write_text('''schema_version: 1
stage: source
engine: mujoco
inputs: {scene: project}
execution: {episodes: 1}
output: {directory: demo}
''')
    req = w.StartRequest('scene-sibling', path, read_recipe(path).sha256, 'source', tmp_path / 'demo')
    calls = []
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kwargs: calls.append(args))
    handle = w.start(req)
    assert len(calls) == 1 and w.read_status(handle.run_dir).status == 'prepared'


@pytest.mark.parametrize('explicit_run_root', [False, True])
def test_merge_refuses_output_inside_any_input_dataset(tmp_path, monkeypatch, explicit_run_root):
    for name in ('source_a', 'source_b'):
        (tmp_path / name).mkdir()
    path = tmp_path / 'merge.yaml'
    path.write_text('''schema_version: 1
stage: merge
inputs: {datasets: [source_a, source_b]}
execution: {}
output: {directory: source_b/outputs/merged}
''')
    output = tmp_path / 'source_b/outputs/merged'
    req = w.StartRequest('merge-inside-input', path, read_recipe(path).sha256, 'merge', output)
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('immutable input would be written'))
    with pytest.raises(w.RunError, match='immutable input boundary') as exc:
        w.start(req, run_root=tmp_path/'runs' if explicit_run_root else None)
    assert exc.value.code == 'OUTPUT_EXISTS'
    assert not output.parent.exists()


@pytest.mark.parametrize('active_writer', [False, True])
def test_resume_with_deleted_run_directory_checks_native_writer(tmp_path, monkeypatch, active_writer):
    from robot_learning_workbench.data.native import NativeRun

    project = tmp_path / 'inputs/project'
    project.mkdir(parents=True)
    path = tmp_path / 'source.yaml'
    path.write_text('''schema_version: 1
stage: source
engine: mujoco
inputs: {scene: inputs/project}
execution: {resume: true, num_episodes: 1}
output: {directory: datasets/demo}
''')
    output = tmp_path / 'datasets/demo'
    req = w.StartRequest('resume-deleted-run', path, read_recipe(path).sha256, 'source', output)
    calls = []
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kwargs: calls.append(args))
    with NativeRun(output, {'stage': 'source', 'engine': 'mujoco'}):
        reservation = w.output_reservation_path(output)
        previous = {'run_dir': str(tmp_path / 'deleted-run')}
        w._exclusive(reservation, previous)
        if active_writer:
            with pytest.raises(w.RunError, match='writer is still active'):
                w.start(req)
            assert not calls and w._read(reservation) == previous
            return
    handle = w.start(req)
    assert len(calls) == 1 and w._read(reservation)['run_id'] == handle.run_id


def test_resume_does_not_replace_reservation_for_corrupt_existing_run(tmp_path, monkeypatch):
    from robot_learning_workbench.data.native import NativeRun

    (tmp_path / 'project').mkdir()
    path = tmp_path / 'source.yaml'
    path.write_text('''schema_version: 1
stage: source
engine: mujoco
inputs: {scene: project}
execution: {resume: true, num_episodes: 1}
output: {directory: datasets/demo}
''')
    output = tmp_path / 'datasets/demo'
    with NativeRun(output, {'stage': 'source', 'engine': 'mujoco'}):
        pass
    existing = tmp_path / 'opaque-run'
    existing.mkdir()
    (existing / 'run.json').write_text('{')
    reservation = w.output_reservation_path(output)
    previous = {'run_dir': str(existing)}
    w._exclusive(reservation, previous)
    monkeypatch.setattr(w.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('unverified claimant would be launched'))
    req = w.StartRequest('resume-corrupt-run', path, read_recipe(path).sha256, 'source', output)
    with pytest.raises(w.RunError) as exc:
        w.start(req)
    assert exc.value.code == 'RUN_STATE_UNKNOWN'
    assert w._read(reservation) == previous


@pytest.mark.skipif(sys.platform!='linux',reason='Linux MuJoCo GL backends')
@pytest.mark.parametrize(('env_num','configured','nvidia_ready','expected'),[
    (2,None,True,'egl'),
    (4,'glfw',True,'egl'),
    (2,'egl',True,'egl'),
    (4,None,False,'egl'),
    (2,None,None,'egl'),
    (2,'egl',False,'egl'),
    (2,'osmesa',True,'osmesa'),
    (1,'glfw',True,'glfw'),
])
def test_annotation_worker_launch_uses_a_thread_safe_renderer(tmp_path,monkeypatch,env_num,configured,nvidia_ready,expected):
    if configured is None:
        monkeypatch.delenv('MUJOCO_GL',raising=False)
    else:
        monkeypatch.setenv('MUJOCO_GL',configured)
    for name in ('PYOPENGL_PLATFORM','LIBGL_ALWAYS_SOFTWARE','__EGL_VENDOR_LIBRARY_FILENAMES',
                 '__EGL_VENDOR_LIBRARY_DIRS','MUJOCO_EGL_DEVICE_ID'):
        monkeypatch.delenv(name,raising=False)
    icd=tmp_path/'10_nvidia.json'
    if nvidia_ready is not None:
        icd.touch()
    monkeypatch.setattr(w,'_EGL_VENDOR_DIRS',(tmp_path,))
    probes=[]

    def probe(environment):
        probes.append(environment)
        return nvidia_ready

    monkeypatch.setattr(w,'_probe_nvidia_egl',probe)
    recipe=tmp_path/'annotation.yaml'
    recipe.write_text(f"""schema_version: 1
stage: annotation
engine: mujoco
inputs: {{dataset: source, scene: scene/scene.json}}
execution: {{mode: auto, env_num: {env_num}, headless: true}}
output: {{directory: output}}
functions:
  acceptance: {{function: pick_place.annotation, params: {{object: red_block, target: cup_1}}}}
""")
    modules=tmp_path/'task_modules.yaml'
    modules.write_text('modules: []\n')
    launches=[]

    class Process:
        pid=123456

    def launch(*args,**kwargs):
        launches.append(kwargs['env'])
        return Process()

    monkeypatch.setattr(w.subprocess,'Popen',launch)
    w.start(w.StartRequest('annotation',recipe,read_recipe(recipe).sha256,'annotation',tmp_path/'output',
                           modules,w._sha(modules.read_bytes())))
    assert launches[0].get('MUJOCO_GL')==expected
    if env_num>1:
        assert launches[0]['PYOPENGL_PLATFORM']==expected
    if env_num>1 and expected=='egl':
        assert len(probes)==int(nvidia_ready is not None)
        if probes:
            assert probes[0]['__EGL_VENDOR_LIBRARY_FILENAMES']==str(icd)
            assert 'LIBGL_ALWAYS_SOFTWARE' not in probes[0]
        if nvidia_ready:
            assert launches[0]['__EGL_VENDOR_LIBRARY_FILENAMES']==str(icd)
            assert 'LIBGL_ALWAYS_SOFTWARE' not in launches[0]
        else:
            assert launches[0]['LIBGL_ALWAYS_SOFTWARE']=='1'
    else:
        assert probes==[]
    assert os.environ.get('MUJOCO_GL')==configured
    assert 'PYOPENGL_PLATFORM' not in os.environ


@pytest.mark.skipif(sys.platform!='linux',reason='Linux MuJoCo GL backends')
@pytest.mark.parametrize(('setting','value'),[
    ('LIBGL_ALWAYS_SOFTWARE','1'),
    ('__EGL_VENDOR_LIBRARY_FILENAMES','/custom/egl.json'),
    ('__EGL_VENDOR_LIBRARY_DIRS','/custom'),
    ('MUJOCO_EGL_DEVICE_ID','0'),
])
def test_parallel_egl_respects_explicit_renderer_selection(tmp_path,monkeypatch,setting,value):
    from types import SimpleNamespace
    monkeypatch.setenv('MUJOCO_GL','egl')
    for name in ('LIBGL_ALWAYS_SOFTWARE','__EGL_VENDOR_LIBRARY_FILENAMES',
                 '__EGL_VENDOR_LIBRARY_DIRS','MUJOCO_EGL_DEVICE_ID'):
        monkeypatch.delenv(name,raising=False)
    monkeypatch.setenv(setting,value)
    (tmp_path/'10_nvidia.json').touch()
    monkeypatch.setattr(w,'_EGL_VENDOR_DIRS',(tmp_path,))
    monkeypatch.setattr(w,'_probe_nvidia_egl',lambda _:pytest.fail('Explicit EGL selector was ignored'))
    spec=SimpleNamespace(engine='mujoco',stage='datagen',execution={'env_num':4})
    output=w._worker_environment(spec)
    assert output[setting]==value
    assert output['MUJOCO_GL']==output['PYOPENGL_PLATFORM']=='egl'


def test_nvidia_probe_timeout_is_unavailable(monkeypatch):
    def timeout(command,**kwargs):
        raise w.subprocess.TimeoutExpired(command,kwargs['timeout'])

    monkeypatch.setattr(w.subprocess,'run',timeout)
    assert not w._probe_nvidia_egl({})


def test_frame_progress_coalesces_per_env_and_keeps_command_context_current(tmp_path,monkeypatch):
    root=tmp_path/'run';root.mkdir()
    (root/'commands').mkdir();(root/'acks').mkdir()
    w._status(root,'running','running')
    state=dict(seq=0,context={},seen_commands=set(),command_seq=0,preview=None,frame_progress={})
    now=0.
    monkeypatch.setattr(w.time,'monotonic',lambda:now)

    def progress(env,episode,tick):
        w._stage_event(root,state,{'kind':'status','payload':{
            'episode_id':episode,'env_index':env,'tick':tick,'progress':{'frames':tick}}})

    progress(0,'a',0)
    progress(1,'b',0)
    now=.01
    progress(0,'a',1)
    assert state['env_contexts'][0]['tick']==1
    assert [event['payload']['tick'] for event in w.read_events(root).items]==[0,0]

    command={'command_id':'mark-a','kind':'mark','episode_id':'a','env_index':0,
             'payload':{'event':'grasp','frame':1}}
    w._atomic(root/'commands'/'mark-a.json',{
        'protocol_version':1,'run_id':root.name,'seq':1,'payload':command})
    assert w._poll_commands(root,state,'annotation')==(command,)
    w._stage_event(root,state,{'kind':'command_ack','payload':{
        'command_id':'mark-a','status':'completed','applied_tick':1}})
    assert w._read(root/'acks'/'mark-a.json')['applied_tick']==1

    progress(1,'c',0)  # Episode changes publish immediately, even inside the interval.
    now=.26
    progress(0,'a',2)
    statuses=[event['payload'] for event in w.read_events(root).items if event['kind']=='status']
    assert [(event['episode_id'],event['tick']) for event in statuses]==[('a',0),('b',0),('c',0),('a',2)]


def test_actual_invalid_training_config_is_failed_before_output(tmp_path):
    import time
    handle=w.start(request(tmp_path))
    for _ in range(200):
        status=w.read_status(handle.run_dir)
        if status.status in ('failed','completed','cancelled'):break
        time.sleep(.02)
    assert status.status=='failed' and status.error['code']=='TRAIN_CONFIG_INVALID'
    assert not (tmp_path/'output').exists()


def test_claim_without_spawn_ack_is_unknown_and_never_relaunched(tmp_path,monkeypatch):
    req=request(tmp_path);root=tmp_path/'runs';(root/'requests').mkdir(parents=True)
    run_id='a'*32;directory=root/run_id;directory.mkdir();w._status(directory,'prepared','preparing')
    claim=root/'requests'/(w._sha(req.request_id.encode())+'.json')
    w._atomic(claim,{'run_id':run_id,'run_dir':str(directory),'payload_sha256':w._sha(w._bytes(req))})
    calls=[];monkeypatch.setattr(w.subprocess,'Popen',lambda *a,**kw:calls.append(1))
    with pytest.raises(w.RunError) as ex:w.start(req,run_root=root)
    assert ex.value.code=='RUN_STATE_UNKNOWN' and not calls
