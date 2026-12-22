import copy
from pathlib import Path
import pytest

from real2sim_builder import capture, observations


def test_alignment_q_view_is_derived_from_named_raw_radians():
    original={'id':'v','joint_names':['b','a'],'q_measured':[.1,.5],'joint_units':['rad','rad'],
              'robot_model_sha256':'source','mapping_sha256':'mapping','split':'train'}
    model={'joint_names':['a','b'],'model_sha256':'target','mapping':{'sha256':'mapping'},
           'capture_kinematics':{'source_model_sha256':'source','target_model_sha256':'target',
           'source_joint_names':['b','a'],'target_joint_names':['a','b'],'mapping_sha256':'mapping'}}
    scene={'robot_model':model,'reconstruction_state':{'alignment_validation_image_ids':['v']}}
    saved=copy.deepcopy(original)
    row=observations.alignment_observation(scene,original)
    assert original==saved
    assert row['q_measured']==[.5,.1] and row['joint_names']==['a','b'] and row['split']=='validation'
    assert row['robot_model_sha256']=='target' and row['capture_robot_model_sha256']=='source'
    assert observations.source_record_digest(row)==observations.source_record_digest(original)
    for key,val in [('joint_names',['a','b']),('joint_units',['deg','deg']),('mapping_sha256','other'),
                    ('robot_model_sha256','other')]:
        with pytest.raises(ValueError):
            observations.alignment_observation(scene,dict(original,**{key:val}))


def test_original_rig_can_replay_only_against_its_checked_fixed_optical_derivative(tmp_path):
    import hashlib
    import json
    from test_robot_rig import build
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.evidence import import_robot_rig, load_robot_rig, resolve_robot_rig_manifest
    from real2sim_builder.files import sha

    rig,(project,source,*_)=build(tmp_path)
    source_rig = Path(rig['path']).parent
    selected_rig = project.workspace/'robot_rigs/previous'
    selected_rig.parent.mkdir(parents=True)
    source_rig.rename(selected_rig)
    rig = load_robot_rig(selected_rig/'rig.yaml')
    c=Candidate.create(project,'rig')
    import_robot_rig(c,rig['path'])
    scene=c.scene
    names=list(reversed(rig['joint_names']))
    mapping={'version':'so101.sim-joint-mapping/1','joint_order':names,'output':'urdf_joint_radian'}
    mapping['sha256']=hashlib.sha256(json.dumps(mapping,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    manifest={'robot':{'path':source.name},'files':{source.name:sha(source)},'joint_names':names,
              'joint_mapping':mapping,'joint_units':['rad']*len(names)}
    original = Path(rig['path'])
    archive = project.workspace/'robot_rigs/_archive_rigs'/original.parent.name
    archive.parent.mkdir(parents=True)
    original.parent.rename(archive)
    expected = scene['robot_rig']['rig_sha256']
    assert resolve_robot_rig_manifest(project, original)==original
    with pytest.raises(FileNotFoundError):
        resolve_robot_rig_manifest(project, original, expected)
    explicit = archive / 'rig.yaml'
    with pytest.raises(ValueError, match='manifest changed'):
        resolve_robot_rig_manifest(project, explicit, '0'*64)
    archived = load_robot_rig(resolve_robot_rig_manifest(project, explicit, expected))
    proof=capture.alignment_rig_binding(project,scene,manifest,source.parent,archived)
    assert proof['status']=='KINEMATICS_COMPATIBLE' and proof['camera_calibration']=='UNVERIFIED'
    for wrong in [dict(manifest, joint_units=['deg']*len(names)),
                  dict(manifest, files={source.name:'0'*64}),
                  dict(manifest, source_robot_sha256='0'*64),
                  dict(manifest, joint_names=names[::-1])]:
        with pytest.raises(ValueError):
            capture.alignment_rig_binding(project,scene,wrong,source.parent,archived)
