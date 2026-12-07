"""Isaac DataGen binding, without importing or simulating an Isaac app."""
from pathlib import Path
import json
import pytest
ROOT=Path(__file__).resolve().parents[2]


def test_isaac_annotation_model_and_pool_are_ready_for_fixed_ik(tmp_path):
    import yaml
    from robot_learning_workbench.engines.isaac.datagen import load_inputs
    from robot_learning_workbench.recipe import read_recipe,prepare_recipe
    from robot_learning_workbench.tasks.registry import load_registry
    settings=json.loads((ROOT/'docs/evidence/e01-v8-collision/runtime-inputs.json').read_text())
    spec=dict(schema_version=1,stage='datagen',engine='isaaclab',inputs={'scene':str(Path(settings['package_root'])/'scene.json'),'dataset':str(ROOT/'docs/evidence/simulation-workflows/isaac-production-annotation-second/annotation')},execution={'target_successes':1,'max_attempts':2,'seed':1047,'headless':True},output={'directory':str(tmp_path/'out')},objects={n:{'placement':{'function':'placement.fixed_xy','params':{'frame':'world','support':'table','xy_m':[i*.055,-.22]}}} for i,n in enumerate(('cube_red','cube_blue','cube_green'))},functions={'acceptance':{'function':'pick_place.v8_datagen','params':{'object':'cube_red','target':'cup_a'}}})
    p=tmp_path/'r.yaml';p.write_text(yaml.safe_dump(spec,sort_keys=False));plan=prepare_recipe(read_recipe(p),tasks=load_registry(('robot_learning_workbench.tasks.pick_place','robot_learning_workbench.tasks.placement')))
    catalog,pool,settings,kin=load_inputs(plan)
    assert len(catalog.episodes)==1 and pool.subtask_boundaries['tool0']==[[(0,223),(223,388)]]
    assert kin.identity['policy']=='best_effort'


def test_isaac_datagen_publishes_measured_finger_contacts_alongside_force(tmp_path,monkeypatch):
    from types import SimpleNamespace as NS
    import numpy as np
    import torch
    from robot_learning_workbench.data import native, video
    from robot_learning_workbench.engines.isaac import annotation, datagen, state
    from robot_learning_workbench.generation import mimic
    from robot_learning_workbench.robot.calibration import JOINTS

    q=np.zeros(6,dtype=np.float32)
    pose=np.eye(4)
    force=np.array([[.2,0,0],[0,0,0]],dtype=np.float32)
    accepted=NS(kind='predicate',name='fixture.acceptance',requires=(),params={})
    plan=NS(function_bindings={'acceptance':accepted},effective_settings={'execution':{}},
            tasks=NS(functions={accepted.name:NS(callable=lambda row,params:True)}))
    cfg=NS(workbench_joint_limits_rad=[[-2,2]]*6,workbench_inputs={'profile':{'robot_base':{'T_world':pose}}})
    scene=type('Scene',(dict,),{})()
    scene['robot']=NS(joint_names=JOINTS,data=NS(joint_pos_target=torch.zeros((1,6))))
    scene.env_origins=torch.zeros((1,3))
    env=NS(scene=scene,cfg=cfg,step_dt=1/30)
    pool=NS(env_cfg=NS(subtask_configs={'tool0':[None]}))
    waypoint=NS(pose=torch.eye(4),gripper_action=torch.zeros(1),noise=0.)
    monkeypatch.setattr(state,'initial_state',lambda *args,**kwargs:{'articulation':{},'rigid_object':{}})
    monkeypatch.setattr(mimic,'randomize_boundaries',lambda *args,**kwargs:{})
    monkeypatch.setattr(mimic,'plan_subtask',lambda *args,**kwargs:
        NS(source_index=0,source_episode='input',boundary=(0,1),waypoints=[waypoint]))
    monkeypatch.setattr(mimic,'solve_dls',lambda *args,**kwargs:NS(command=q.copy(),diagnostics={}))
    monkeypatch.setattr(mimic,'ik_record',lambda *args,**kwargs:{})

    def sample(env,plan,phase,tick,eid,signals,*,env_index):
        return dict(phase=phase,tick=tick,dt_s=env.step_dt,joint_positions=q,joint_velocities=q,
                    eef_pose=pose,object_poses={},contacts={'left':True,'right':False,'force_w':force},
                    cameras={name:{'rgb':np.zeros((8,8,3),dtype=np.uint8)} for name in ('side','wrist')})

    monkeypatch.setattr(annotation,'task_sample',sample)
    monkeypatch.setattr(video,'AsyncVideoWriter',lambda path,**kwargs:
        NS(video_path=path,_closed=True,write=lambda rgb:None,close=lambda:None))
    with native.NativeRun(tmp_path/'generated',dict(stage='datagen',engine='isaac',seed=7)) as owner:
        segment=owner.segment('one')
        claim=owner.claim_attempt(segment)
        stream=datagen.generation_steps(plan,env,pool,NS(model_sha256='test'),segment,claim,
                                        events=lambda _:None,commands=lambda:())
        np.testing.assert_array_equal(next(stream),q)
        with pytest.raises(StopIteration) as done:
            next(stream)
        episode,_,report=done.value.value
        assert report['status']=='success'
        segment.write_episode(episode,episode_id='generated')
        segment.record_attempt(claim,status='success',episode_id='generated');segment.commit()
    [stored]=native.load_catalog(owner.root).episodes
    contacts=native.read_array(stored,'states/finger_contact')
    assert contacts.dtype==np.bool_
    np.testing.assert_array_equal(contacts,[[True,False]])
    np.testing.assert_array_equal(native.read_array(stored,'states/contact_force_w'),force[None])
