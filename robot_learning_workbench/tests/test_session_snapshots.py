import json
from pathlib import Path
import numpy as np
import pytest
from real2sim_builder.project import Project
from real2sim_builder.capture import load_session,import_session
from robot_learning_workbench.robot.capture import save_session
from robot_learning_workbench.robot.calibration import JOINTS


def snapshot(root,model):
    save_session(root,model=model,mapping={'joint_order':list(JOINTS),'description':'controlled mapping fixture'},
        samples=[{'id':'sample1','timestamp_ns':100,'q_measured':[0.]*6,'command_applied':False}],
        images=[{n:np.full((480,640,3),17,np.uint8)for n in('side','wrist')}],metadata={'session_identity':'session1'})


def test_scene_free_capture_registers_without_inventing_camera_or_base(tmp_path):
    project=Project.create(tmp_path/'projects','New capture');model=tmp_path/'robot.urdf'
    model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    source=tmp_path/'snapshot';snapshot(source,model);before=(source/'capture_manifest.yaml').read_bytes()
    result=import_session(project,source)
    assert result['status']=='NEEDS_MORE_DATA'and result['imported']==2 and result['eligible']==0
    assert len(project.evidence['images'])==2 and len(project.evidence['capture_sessions'])==1
    assert all(not row['eligible']and 'unbound_capture_calibration'in row['exclusion_reasons']for row in project.evidence['images'])
    assert not(project.root/'working/current_scene.yaml').exists()
    assert (source/'capture_manifest.yaml').read_bytes()==before
    with pytest.raises(ValueError,match='already imported'):import_session(project,source)


def test_project_owned_capture_registers_in_place_without_second_bulk_copy(tmp_path):
    project=Project.create(tmp_path/'projects','In place');model=tmp_path/'robot.urdf';model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    source=project.root/'input/captures/snapshot';source.parent.mkdir();snapshot(source,model)
    image=source/'images/00000000-side.png';before=image.stat().st_ino
    result=import_session(project,source);assert result['imported']==2 and image.stat().st_ino==before
    assert len(list(project.root.rglob('*side.png')))==1
    with pytest.raises(ValueError,match='already imported'):import_session(project,source)


def test_failed_registration_restores_project_and_keeps_owned_measurements(tmp_path,monkeypatch):
    from real2sim_builder import capture
    project=Project.create(tmp_path/'projects','Rollback');model=tmp_path/'robot.urdf';model.write_text('<robot>'+''.join('<joint name="'+n+'" type="revolute"/>'for n in JOINTS)+'</robot>')
    source=project.root/'input/captures/snapshot';source.parent.mkdir();snapshot(source,model)
    before=(project.root/'input/evidence.yaml').read_bytes();write=capture.write
    def fail(path,data):
        if Path(path).name=='capture_import.json':raise OSError('injected commit failure')
        return write(path,data)
    monkeypatch.setattr(capture,'write',fail)
    with pytest.raises(OSError):import_session(project,source)
    assert (project.root/'input/evidence.yaml').read_bytes()==before
    assert load_session(source)[1][0]['q_measured']==[0.]*6


def test_snapshot_store_repeats_without_reopening_devices_or_duplication(tmp_path):
    from test_robot_lifecycle import make
    from test_precision_calibration import CURRENT
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    from robot_learning_workbench.robot.capture import snapshot_state
    f,_,trace=make(tmp_path);f.connect()
    try:
        native,interval=f.read();t=interval['end']['monotonic_ns'];history=[{'timestamp_ns':t-(6-i)*100_000_000,'native':native,'raw':dict(f.last_raw),'feedback_interval':interval}for i in range(7)]
        packets={n:{'read_start':{'monotonic_ns':t-2_000_000},'read_end':{'monotonic_ns':t-1_000_000},'sequence':1}for n in('side','wrist')}
        state=snapshot_state(f,history,packets,{'stable':True,'window_start_ns':t-600_000_000,'window_end_ns':t})
        project=Project.create(tmp_path/'projects','Repeated');store=SnapshotStore(project,session_id='session1',model=CURRENT,mapping=f.precision_mapper.metadata())
        rgb={n:np.full((480,640,3),31,np.uint8)for n in('real_side','real_wrist')}
        a=store.prepare('capture1',state,rgb,now_ns=t);one=store.finish(a)
        packets={n:{**p,'sequence':2}for n,p in packets.items()};state=snapshot_state(f,history,packets,state['real_stability'])
        b=store.prepare('capture2',state,rgb,now_ns=t);two=store.finish(b)
        assert Path(one['path']).parent==Path(two['path']).parent==project.root/'input/captures/session1'
        assert len(project.evidence['capture_sessions'])==2 and len(project.evidence['images'])==4
        assert trace.count('connect')==1 and not one['calibration_approved']and not two['calibration_approved']
        for root in(one['path'],two['path']):
            m,rows,_=load_session(root);assert rows[0]['q_measured']==state['physical_q_measured']
            assert m['command_source']=='measured_observation_no_training_action'
        assert store.finish(b)['id']==two['id']
        from robot_learning_workbench.ui.session_operations import catalog
        saved=catalog(project.root)['snapshots']
        assert [(r['id'],r['images'],r['q_measured'])for r in saved]==[(r['id'],r['images'],r['q_measured'])for r in(one,two)]
        assert [r['unix_ns']for r in saved]==[one['unix_ns'],two['unix_ns']]
        assert catalog(Project.create(tmp_path/'projects','Empty').root)['snapshots']==[]
        with pytest.raises(ValueError,match='reused'):store.prepare('capture3',state,rgb,now_ns=t)
        from shutil import rmtree
        rmtree(store.directory)
        packets={n:{**p,'sequence':3}for n,p in packets.items()}
        state=snapshot_state(f,history,packets,state['real_stability'])
        three=store.finish(store.prepare('capture3',state,rgb,now_ns=t))
        assert three['path']==one['path'], 'Reused directory names must not revive the old binding'
        assert [r['dataset_id'] for r in project.evidence['capture_sessions']]==['capture3']
        assert [r['id'] for r in catalog(project.root)['snapshots']]==['capture3']
    finally:f.close()


@pytest.mark.parametrize('interrupt',[None,'pair-manifest.json','registration'])
def test_pair_registration_keeps_prior_capture_bytes_and_original_identity(tmp_path,interrupt):
    from test_robot_lifecycle import make
    from test_precision_calibration import CURRENT
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    from robot_learning_workbench.robot.capture import snapshot_state
    from robot_learning_workbench.data.native import file_sha256
    f,_,_=make(tmp_path);f.connect()
    try:
        native,interval=f.read();t=interval['end']['monotonic_ns'];history=[{'timestamp_ns':t-(6-i)*100_000_000,'native':native,'raw':dict(f.last_raw),'feedback_interval':interval}for i in range(7)]
        packets={n:{'read_start':{'monotonic_ns':t-2_000_000},'read_end':{'monotonic_ns':t-1_000_000},'sequence':1}for n in('side','wrist')};state=snapshot_state(f,history,packets,{'stable':True,'window_start_ns':t-600_000_000,'window_end_ns':t})
        project=Project.create(tmp_path/'projects','Paired');store=SnapshotStore(project,session_id='session',model=CURRENT,mapping=f.precision_mapper.metadata());rgb={n:np.full((480,640,3),31,np.uint8)for n in('real_side','real_wrist')}
        pending=store.prepare('pair1',state,rgb,now_ns=t)
        rendered=dict(images={n:rgb['real_'+n].copy()for n in('side','wrist')},measured_q_rad=pending['sample']['q_measured'],applied_sim_joint_rad=pending['sample']['q_measured'],scene_identity={'manifest_sha256':'a'*64},engine='mujoco',sim_timestamp={'monotonic_ns':t+100_000_000},sim_cameras={},joint_mapping=f.precision_mapper.metadata())
        rendered.update(applied_sim_joint_rad=[q+.05 for q in pending['sample']['q_measured']],sim_target_joint_rad=pending['sample']['q_measured'],
                        sim_joint_delta_rad=[.05]*6,physics_steps=10,total_physics_steps=50,simulation_time_s=.2,
                        state_application='native_physics_joint_target',sim_object_poses_world={'cube_red':np.eye(4).tolist()})
        if interrupt:
            import os
            from robot_learning_workbench.robot import pairs
            from real2sim_builder import capture
            folder=Path(pending['staging'])
            original={n:file_sha256(folder/n) for n in ('capture_manifest.yaml','metadata.json','state.json','side.png','wrist.png')}
            child=os.fork()
            if child==0:
                try:
                    if interrupt=='registration':
                        capture.import_snapshots=lambda *a,**kw:os._exit(33)
                    else:
                        write=pairs.atomic_json
                        def stop(path,*args):
                            if path.name==interrupt:os._exit(33)
                            return write(path,*args)
                        pairs.atomic_json=stop
                    store.finish(pending,rendered=rendered)
                finally:os._exit(99)
            assert os.waitstatus_to_exitcode(os.waitpid(child,0)[1])==33
            if interrupt=='registration':
                folder=next(store.directory.glob('capture*'))
                pending.update(staging=None,path=str(folder))
            loaded=load_session(folder)[1][0]
            assert loaded['q_measured']==pending['sample']['q_measured']
            assert all(file_sha256(folder/n)==v for n,v in original.items())
            assert bool(loaded['images'][0].get('runtime_baseline'))==(interrupt=='registration')
        one=store.finish(pending,rendered=None if interrupt=="registration" else rendered);original=Path(one['path']);before={str(p.relative_to(original)):file_sha256(p)for p in original.rglob('*')if p.is_file()}
        baseline=project.evidence['images'][0]['runtime_baseline'];assert(project.root/baseline['pair_path']).is_file()and(project.root/baseline['path']).is_file()
        assert baseline['sim_q_measured_rad']!=pending['sample']['q_measured']
        assert baseline['sim_target_joint_rad']==pending['sample']['q_measured']and baseline['physics_steps']==10
        assert baseline['sim_object_poses_world']==rendered['sim_object_poses_world']
        packets={n:{**p,'sequence':2}for n,p in packets.items()};state=snapshot_state(f,history,packets,state['real_stability'])
        new=store.prepare('pair2',state,rgb,now_ns=t);rendered['scene_identity']['manifest_sha256']='b'*64;two=store.finish(new,rendered=rendered)
        assert before=={str(p.relative_to(original)):file_sha256(p)for p in original.rglob('*')if p.is_file()}
        assert load_session(two['path'])[0]['command_source']=='measured_observation_no_training_action'
        assert len(project.evidence['capture_sessions'])==2
        from robot_learning_workbench.ui.session_operations import catalog
        restored=catalog(project.root)
        assert not restored['snapshot_errors']and len(restored['snapshots'])==2
        assert all(row['paired']and set(row['images'])=={'side','wrist','sim_side','sim_wrist'}for row in restored['snapshots'])
    finally:f.close()


def test_pair_transport_image_is_shared_and_ipc_paths_are_not_published(tmp_path):
    from robot_learning_workbench.robot.pairs import write_pair
    from robot_learning_workbench.data.native import atomic_json,file_sha256
    from PIL import Image
    root=tmp_path/'pending';shot=root/'shots/one';shot.mkdir(parents=True);rgb=np.full((480,640,3),90,np.uint8)
    files={};images=[];transport=tmp_path/'renderer';transport.mkdir()
    for name in('side','wrist'):
        Image.fromarray(rgb).save(shot/(name+'.png'));Image.fromarray(rgb).save(transport/(name+'.png'))
        files[name]={'path':str(transport/(name+'.png')),'sha256':file_sha256(transport/(name+'.png'))};images.append({'camera':name,'path':name+'.png'})
    atomic_json(shot/'metadata.json',{'images':images,'files':{}});manifest={'project_id':'fixture','snapshots':[{'path':'shots/one'}]};pending={'sample':{'q_measured':[0.]*6,'timestamp_ns':1},'quality':[]}
    result={'images':dict.fromkeys(('side','wrist'),rgb),'files':files,'measured_q_rad':[0.]*6,'applied_sim_joint_rad':[0.]*6,'scene_identity':{'manifest_sha256':'a'*64},'engine':'mujoco','sim_timestamp':{'monotonic_ns':2},'sim_cameras':{},'joint_mapping':{}}
    write_pair(root,manifest,pending,result)
    assert (shot/'sim_side.png').stat().st_ino==(transport/'side.png').stat().st_ino
    pair=json.loads((shot/'pair.json').read_text());assert 'files'not in pair


def test_snapshot_catalog_reads_healthy_shots_in_shared_dataset_after_deletion(tmp_path):
    from shutil import copytree, rmtree
    from real2sim_builder.capture import load_snapshots
    from real2sim_builder.files import read, sha, write
    from robot_learning_workbench.robot.capture import snapshot_state
    from robot_learning_workbench.ui.session_operations import saved_snapshots
    from robot_learning_workbench.robot.snapshots import SnapshotStore
    from test_precision_calibration import CURRENT
    from test_robot_lifecycle import make

    follower,_,_=make(tmp_path)
    project=Project.create(tmp_path/'workspace/scenes','Shared dataset')
    follower.connect()
    try:
        store=SnapshotStore(project,session_id='shared',model=CURRENT,mapping=follower.precision_mapper.metadata())
        native,interval=follower.read()
        stamp=interval['end']['monotonic_ns']
        history=[dict(timestamp_ns=stamp+i,native=native,raw=dict(follower.last_raw),
                      feedback_interval=interval) for i in (-30_000_000,0)]
        packets={name:dict(read_start={'monotonic_ns':stamp-2_000_000},
                           read_end={'monotonic_ns':stamp-1_000_000},sequence=1) for name in ('side','wrist')}
        state=snapshot_state(follower,history,packets,
                             dict(stable=True,window_start_ns=history[0]['timestamp_ns'],window_end_ns=stamp))
        state['capture_policy']='observation'
        rgb={name:np.full((480,640,3),36,np.uint8) for name in ('real_side','real_wrist')}
        raw=store.prepare('first',state,rgb,now_ns=stamp)
        shared=store.finish(raw)
        root=Path(shared['path'])
        manifest=read(root/'capture_manifest.yaml')
        row=manifest['snapshots'][0]
        second=root/'second'
        copytree(root/row['path'],second)
        metadata=read(second/'metadata.json')
        metadata.update(id='second',scene_state_id='layout_b')
        write(second/'metadata.json',metadata)
        manifest['snapshots'].append(dict(id='second',scene_state_id='layout_b',path='second',
                                           metadata_sha256=sha(second/'metadata.json')))
        write(root/'capture_manifest.yaml',manifest)
        rows,errors=saved_snapshots(project)
        assert not errors and {item['id'] for item in rows}=={row['id'],'second'}
        rmtree(second)
        rows,errors=saved_snapshots(project)
        assert [item['id'] for item in rows]==[row['id']] and not errors
        with pytest.raises(FileNotFoundError):
            load_snapshots(root,scene_state='layout_b')
    finally:
        follower.close()


def test_material_closure_survives_relocation(tmp_path):
    from robot_learning_workbench.robot.capture import share_model
    from real2sim_builder.export import verify_native_closure
    src=tmp_path/'src';src.mkdir()
    model=src/'rig.urdf'
    model.write_text('<robot><mesh filename="body.obj"/><texture filename="label.png"/></robot>')
    (src/'body.obj').write_text('mtllib body.mtl\n')
    (src/'body.mtl').write_text('map_Kd body.png\n')
    for name in ('label.png','body.png'):(src/name).write_bytes(name.encode())
    entry,files=share_model(tmp_path/'package',model)
    root=tmp_path/'moved';(tmp_path/'package').rename(root)
    assert len(files)==5
    verify_native_closure(root,root/entry)
