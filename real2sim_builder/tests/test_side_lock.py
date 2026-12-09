"""Device-locked Side alignment and ordering through the workspace gates."""
import copy
from dataclasses import asdict

import numpy as np
import pytest

from real2sim_builder.agent_workspace import _alignment_gate, _seed_with_alignment_locks, apply_device_side_intrinsics
from real2sim_builder.calibration.side_lock import align_side
from real2sim_builder.capture import observation_scene
from real2sim_builder.cameras import project_pixels
from real2sim_builder.scene import frame_world, local_path
from test_agent_workspace import scene_prepare_fixture


@pytest.mark.parametrize('mode', ('create', 'relock', 'inherit'))
def test_side_fit_with_approved_optics_and_ordered_camera_locks(tmp_path, monkeypatch, mode):
    from real2sim_builder.rendering import configure_if_compatible, DEFAULT_MUJOCO_RENDERER
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration, GravityTorques
    from robot_learning_workbench.robot.effective_profile import SCHEMA, _gravity_identity, _mapping_identity

    refit = mode != 'create'
    configure_if_compatible(DEFAULT_MUJOCO_RENDERER)
    project, _, captures = scene_prepare_fixture(tmp_path, 'calibration fixture', multiple=True, inertial=True)
    scene = project.scene
    model = scene['robot_model']
    identity = _gravity_identity(GravityTorques(local_path(project.root, model['path'])))
    example_K = [[678.4,0,319.5],[0,678.4,239.5],[0,0,1]]
    profile = dict(schema=SCHEMA, device_id='fixture', profile_name='P2',
                   gravity_identity=identity, mapping_identity=_mapping_identity(model['mapping']),
                   profile=asdict(EffectiveJointCalibration(offset_rad=(.01,.02,.03,.04,.05))),
                   side_camera={'camera_source':'side-fixture','resolution':captures[0]['resolution'],
                                'K':example_K, 'distortion':[.2,0,0,0,0]})
    assert profile['side_camera']['resolution'] == [640,480]
    scene.setdefault('reconstruction_state', {})['device_joint_calibration'] = profile
    side = next(cam for cam in scene['cameras'] if cam['id']=='side')
    side['K']['provenance'] = side['distortion']['provenance'] = 'estimated'
    apply_device_side_intrinsics(scene)
    side['pose']['provenance'] = 'estimated'
    original = copy.deepcopy(scene)
    world_camera = np.diag([1., -1., -1., 1.])
    world_camera[:3,3] = [0.,0.,2.]
    context = {'training_ids':[row['id'] for row in captures],
               'scene_state':captures[0]['scene_state_id'], 'capture_layouts':[],
               'comparison_ids':[], 'refit':False,'render_options':{}}
    points = []
    for row in captures:
        if row['camera'] != 'side':
            continue
        posed = observation_scene(scene, {**row, 'eligible':True}, project.root, complete=False)
        for link in ('robot_base','link_5'):
            frame = link if link=='robot_base' else 'robot_link_'+link
            matrix = frame_world(posed, frame)
            for local in [[0.,0.,0.],[.01,0,.01],[0,.01,0],[.01,.01,.02]]:
                point = (matrix@np.r_[local,1])[:3]
                optical = world_camera[:3,:3].T@(point-world_camera[:3,3])
                uv = project_pixels(side, [optical])[0]
                assert (uv>=0).all() and (uv<[640,480]).all()
                points.append({'image_id':row['id'],'link':link,'point_m':local,'uv_px':uv.tolist()})
    result = align_side(project, scene, context, points, tmp_path/'fit', render=False)
    assert result['status']=='READY_FOR_VISUAL_LOCK',result['needs']
    assert result['loo_mean_px'] < 1e-6
    np.testing.assert_allclose(result['side']['pose']['value'],world_camera,atol=1e-6)
    assert result['side']['K']==side['K'] and result['side']['distortion']==side['distortion']
    assert scene==original
    with pytest.raises(ValueError, match='eligible training'):
        align_side(project, scene, {**context,'reserved_reference_ids':[points[0]['image_id']]},
                   points,tmp_path/'restricted',render=False)
    moved = copy.deepcopy(scene)
    obj = next(row for row in moved['objects'] if row['role']!='reference_robot')
    obj['pose']['value'][0][3] += .01
    with pytest.raises(ValueError, match='before changing environment'):
        _alignment_gate(project,scene,scene,moved,{},context,tmp_path/'misordered')

    step1 = copy.deepcopy(scene)
    nxt, state = _alignment_gate(project, scene, scene, step1, {
        'side_lock':{'landmarks':points, 'reviewed':True}}, context, tmp_path/'stage1')
    assert nxt=='wrist' and step1['reconstruction_state']['alignment_locks']==state
    fixed = _seed_with_alignment_locks(scene,state)
    assert next(c for c in fixed['cameras'] if c['id']=='side')==state['side']
    with pytest.raises(ValueError, match='Stage 2 requires visual approval'):
        _alignment_gate(project, scene, step1, fixed, {}, context, tmp_path/'no_review')
    wrist_ids = [row['id'] for row in captures if row['camera']=='wrist']
    with monkeypatch.context() as local_patch:
        local_patch.setattr('real2sim_builder.validation.alignment_metrics', lambda *_args,**_opts: {
            'images':[{'image_id':name,'camera_type':'wrist'} for name in wrist_ids]})
        step2 = copy.deepcopy(fixed)
        nxt, state = _alignment_gate(project, scene, step1, step2, {'wrist_lock':True}, context, tmp_path/'stage2')
    assert nxt=='objects' and state['wrist_views']==sorted(wrist_ids)
    step3 = _seed_with_alignment_locks(scene,state)
    obj = next(row for row in step3['objects'] if row['role']!='reference_robot')
    obj['pose']['value'][0][3] += .01
    assert _alignment_gate(project, scene, step2, step3, {}, context,tmp_path/'stage3') == ('objects',None)
    next(cam for cam in step3['cameras'] if cam['id']=='side')['pose']['value'][0][3] += .01
    with pytest.raises(ValueError, match='Stage 1 Robot Base and Side camera are locked'):
        _alignment_gate(project, scene, step2, step3, {}, context,tmp_path/'improper_stage3')

    from real2sim_builder import agent_workspace
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.files import read, sha, write

    # Exercise the real checkpoint loop, project freeze and Native comparison.
    # The fixture supplies the profile and three deterministic Codex responses.
    if mode == 'inherit':
        scene = step2
    project.save_scene(scene)
    master = sha(project.root/'working/current_scene.yaml')
    if refit:
        owner = Candidate.create(project, 'gated', source_scene=scene, source_revision={'identity':{}})
        original_source_sha = sha(owner.root/'alignment_source.yaml')
    steps = []

    def submit(owner, work, attempt, deadline, *, continuation):
        ctx = read(work/'inputs/context.json')
        assert ctx['device_alignment_workflow'] and ctx['refit']==refit
        proposal = read(work/'inputs/scene.json')
        receipt = work/'alignment_checkpoint.json'
        next_stage = read(receipt)['next_stage'] if receipt.is_file() else 'side'
        if receipt.is_file():
            proposal = _seed_with_alignment_locks(proposal, read(receipt)['locks'])
        bundle = {'scene':proposal, 'decision':'checkpoint'}
        if next_stage=='side':
            bundle['side_lock'] = {'landmarks':points, 'reviewed':True}
        elif next_stage=='wrist':
            bundle['wrist_lock'] = True
        else:
            obj = next(row for row in proposal['objects'] if row['role']!='reference_robot')
            obj['pose']['value'][0][3] += .001
            bundle['decision'] = 'finish'
        steps.append(next_stage)
        write(work/'submission.json', bundle)

    monkeypatch.setattr(agent_workspace, '_execute_session', submit)
    report = agent_workspace.run_workspace(project, candidate='gated', refit_only=refit,
        scene_state=context['scene_state'], config={'image_ids':context['training_ids'],
                                                   'relock_cameras': mode == 'relock'})
    assert steps==(['objects'] if mode == 'inherit' else ['side','wrist','objects']), report
    assert report['status']=='DRAFT_READY', report
    assert report['alignment_locks']['wrist_views']==sorted(wrist_ids)
    assert report['stages']['native_comparison']['views']==len(captures)
    assert 'visual_evidence_error' not in report
    candidate_root = Candidate(project, 'gated').root
    page = (candidate_root/'evidence/index.html').read_text()
    sections = (['FINAL_SUMMARY', '03_iteration_001'] if mode == 'inherit'
                else ['FINAL_SUMMARY', '01_side_lock', '02_wrist_lock', '03_iteration_001'])
    assert [page.index(section) for section in sections] == sorted(page.index(section) for section in sections)
    from real2sim_builder.files import comparison_manifest, evidence_member
    from real2sim_builder.visual_evidence import selected_comparison
    source = selected_comparison(candidate_root, candidate_root/'fitting/final')
    images = comparison_manifest(candidate_root, source)['images']
    for camera in ('side', 'wrist'):
        for mode in ('overlay', 'diff', 'outline'):
            assert evidence_member(candidate_root, images[f'{camera}_{mode}_sheet.png']).is_file()
    assert any(name.endswith('/outline.png') for name in images)
    assert sha(project.root/'working/current_scene.yaml')==master
    if refit:
        assert sha(owner.root/'alignment_source.yaml')==original_source_sha
    if mode == 'inherit':
        receipt = read(candidate_root/'workspace/work/alignment_checkpoint.json')
        assert receipt['locks'] == scene['reconstruction_state']['alignment_locks']
        assert receipt['source'] == 'Inherited from source Revision'
        assert report['stages']['side_tf']['status'] == report['stages']['wrist_alignment']['status'] == 'INHERITED'
