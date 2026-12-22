"""Fitting and replay use only synthetic imagery and isolated robot models."""
import numpy as np
import pytest


def test_effective_joint_model_roundtrip_keeps_encoder_and_gripper(tmp_path):
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    profile = EffectiveJointCalibration(scale=(1.02,1.,1.,1.,.98),
                                        offset_rad=(.03,.01,0.,-.01,0.),
                                        sag_rad_per_nm=(0.,.02,.04,-.01,0.))
    raw = np.array([.4,.3,-.2,.7,.9,.2])
    torque = np.array([90.,1.,2.,4.,90.,1.])
    expected = [1.02*.4+.03,.33,-.12,.65,.98*.9,.2]
    np.testing.assert_allclose(profile.apply(raw,torque),expected)
    np.testing.assert_array_equal(raw,[.4,.3,-.2,.7,.9,.2])
    path = tmp_path/'effective.json'
    profile.save(path)
    assert EffectiveJointCalibration.load(path) == profile
    with pytest.raises(ValueError, match='pitch'):
        EffectiveJointCalibration(sag_rad_per_nm=(.001,0.,0.,0.,0.))
    with pytest.raises(ValueError, match='offset'):
        EffectiveJointCalibration(offset_rad=(.2,0.,0.,0.,0.))


@pytest.mark.parametrize('approved', [False, True])
def test_calibration_selection_survives_scene_prepare_export_and_registration(tmp_path, monkeypatch, approved):
    import json
    import os
    from real2sim_builder.device_calibration import configuration_mapping
    from real2sim_builder.export import export_revision, publish_calibration_revision, verify_package
    from real2sim_builder.files import read, sha, write
    from real2sim_builder.workspace_inputs import bind_device_joint_calibration
    from scene_contract import calibration_set
    from scene_contract.effective_calibration import FILENAME
    from test_builder_export import _calibration_parent, _calibration_inputs

    project, parent = _calibration_parent(tmp_path)
    args = json.loads(json.dumps(_calibration_inputs(parent)))
    if not approved:
        args['effective'] = None
    # The application reader is doubled. Both exports, the native loaders and the
    # Project index use real files, including a stale legacy file beside capture.yaml.
    config = project.workspace/'devices'/'last-leader'/'capture.yaml'
    write(config, {'inputs':{'robot_model':os.path.relpath(project.root/'arm.urdf', config.parent)}})
    write(config.parent/FILENAME, {'stale':True})
    master = project.workspace/'calibration'/'test'/'r002'/calibration_set.HARDWARE_FILENAME
    selected = dict(args['calibration_ref'], path=str(master), effective=args['effective'],
                    roles={'follower':{'profile':args['mapping']['profile']}})
    if approved:
        write(master.parent/FILENAME, args['effective'], json_format=True)
        selected['effective_sha256'] = sha(master.parent/FILENAME)
    def read_set(path):
        assert path == config
        return selected
    monkeypatch.setattr(calibration_set, 'read_set', read_set)
    assert configuration_mapping(config) == args['mapping']
    update = {'device_configuration':{'path':os.path.relpath(config, project.root), 'sha256':sha(config),
                                      'automatic_connect':False}}
    dest = project.root/'exports'/'calibrated'
    publish_calibration_revision(project, parent, destination=dest, project_update=update, **args)
    assert read(project.root/'project.yaml')['device_configuration'] == update['device_configuration']
    scene = project.scene
    scene['robot_model']['mapping'] = args['mapping']
    scene['reconstruction_state'] = {'device_joint_calibration':{'stale':True}}
    if approved:
        with pytest.raises(ValueError, match='영상 보정이 없는'):
            bind_device_joint_calibration(project, scene)
        # Only an explicit calibration revision can carry an approved profile.
        scene['reconstruction_state'] = read(dest/'authored_scene.json')['reconstruction_state']
    else:
        bind_device_joint_calibration(project, scene)
        assert 'device_joint_calibration' not in scene['reconstruction_state']
    project.save_scene(scene)
    write(project.root/'working/validation/report.json', {'passed':False,'input_signature':project.signature()})
    normal = project.root/'exports'/'prepared'
    export_revision(project, destination=normal, allow_unvalidated=True,
                    isaac_robot_asset=project.root/'robot.usda', native_options={'initial_joint_rad':[0.]*6})
    for folder in (normal, dest):
        package = verify_package(folder)
        assert package.scene['validation']['calibration_set'] == args['calibration_ref']
        assert (folder/FILENAME).is_file() is approved
        if approved:
            assert sha(folder/FILENAME) == selected['effective_sha256']
    selected['sha256'] = '0'*64
    with pytest.raises(ValueError, match='changed'):
        export_revision(project, destination=project.root/'exports'/'stale', allow_unvalidated=True)


def _rig(tmp_path):
    from real2sim_builder.files import sha
    from real2sim_builder.scene import empty, value
    from robot_learning_workbench.robot.calibration import JOINTS

    path = tmp_path/'arm.urdf'
    xml = ['<robot name="arm"><link name="base"/>']
    lengths = ((0,0,.17),(.015,.01,.09),(.16,0,.04),(.14,0,.02),(.095,.01,0),(.06,.02,0))
    axes = ('0 0 1','0 1 0','0 1 0','0 1 0','1 0 0','0 0 1')
    scene = empty('synthetic markerless')
    for i, (name, axis, xyz) in enumerate(zip(JOINTS,axes,lengths)):
        link = f'link{i}'
        xml.append(f'<link name="{link}"><inertial><origin xyz=".052 0 .012"/><mass value=".16"/>'
                   '<inertia ixx=".0002" ixy="0" ixz="0" iyy=".0002" iyz="0" izz=".0002"/></inertial></link>')
        parent = 'base' if i==0 else f'link{i-1}'
        origin = ' '.join(map(str,xyz))
        xml.append(f'<joint name="{name}" type="revolute"><parent link="{parent}"/><child link="{link}"/>'
                   f'<origin xyz="{origin}"/><axis xyz="{axis}"/><limit lower="-2" upper="2" effort="10" velocity="5"/></joint>')
        offset = np.eye(4)
        offset[:3,3] = (.035, .009*(-1)**i, .015)
        dims = [.09-.008*i,.043-.002*i,.049-.003*i]
        scene['objects'].append(dict(id=f'arm_{i}', frame='world', role='reference_robot', link=link,
                                     link_local_pose=offset.tolist(), pose=value(np.eye(4).tolist(),'derived'),
                                     dimensions=value(dims,'measured'), visual={'type':'box'},collision={'type':'box'},
                                     color=value([.6,.16,.7],'measured'),physics={'mass_kg':value(None),'friction':value(.1,'measured')}))
    xml.append('</robot>')
    path.write_text(''.join(xml))
    scene['frames']['robot_base'] = {'parent':'world','transform':value(np.eye(4).tolist(),'calibrated')}
    scene['frames']['robot_link_link4'] = {'parent':'robot_base','transform':value(np.eye(4).tolist(),'derived')}
    # A crop of the arm at the left border, with the remaining links in clear view.
    eye = np.array([.46,-.64,.40])
    forward = np.array([.32,0,.27])-eye
    forward /= np.linalg.norm(forward)
    right = np.cross(forward,[0.,0.,1.])
    right /= np.linalg.norm(right)
    side = np.eye(4)
    side[:3,:3] = np.column_stack([right,np.cross(forward,right),forward])
    side[:3,3] = eye
    wrist = np.diag([1.,-1.,-1.,1.])
    wrist[:3,3] = [.05,0,.005]
    for name,frame,pose,k in [
            ('side','world',side,[[615.,0,102.1],[0,586.,197.3],[0,0,1.]]),
            ('wrist','robot_link_link4',wrist,[[254.,0,306.],[0,272.,240.],[0,0,1.]])]:
        scene['cameras'].append(dict(id=name,frame=frame,resolution=[640,480],pose=value(pose.tolist(),'calibrated' if name=='side' else 'estimated'),
                                     K=value(k,'calibrated'),distortion=value([0.]*5,'calibrated')))
    scene['robot_model'] = dict(format='urdf',path=path.name,model_sha256=sha(path),
                                joint_names=list(JOINTS),mapping={'sha256':'a'*64})
    return scene


@pytest.mark.parametrize('evidence',['side-and-wrist','wrist-only','sparse-mixed'])
def test_markerless_fit_holds_out_six_clipped_views(tmp_path,evidence):
    import cv2
    from real2sim_builder.calibration.markerless import MarkerlessFit, fit_markerless
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    rng = np.random.default_rng(771)
    scene = _rig(tmp_path)
    profile = EffectiveJointCalibration(
        scale=(1.012,.986,1.016,1.011,.982),
        offset_rad=(.012,-.016,.012,-.013,.011),
        sag_rad_per_nm=(0.,.011,-.016,.014,0.),
        mount_translation_m=(.0014,-.0013,.002),mount_rotation_rad=(.008,-.011,.012))
    rows = []
    for i in range(28):
        q = rng.uniform([-.24,-.22,-.22,-.19,-.28,.12],[.27,.19,.23,.23,.29,.34])
        rows.append(dict(id=str(i),group='golden',q=[q,q],side=np.zeros((480,640,3),np.uint8),
                         wrist=np.zeros((480,640,3),np.uint8),
                         wrist_robot_mask=np.zeros((480,640),bool)))
    generator = MarkerlessFit(scene,tmp_path,tmp_path/'golden',rows)
    try:
        side,links,cameras,_ = generator.poses(profile)
        assert any(generator.render_side(side,pose)[0][:,0].any() for pose in links)
        for row,robot in zip(rows,links):
            mask,_,_ = generator.render_side(side,robot)
            row['mask'] = mask
            row['side'][mask] = [157,60,175]
        # Warp a unique static, textured tabletop into each measured view.
        # SIFT has access only to the pixels, never the world/image correspondences.
        texture = np.full((680,900,3), 113, np.uint8)
        for _ in range(760):
            xy = tuple(map(int, rng.integers([7,7],[893,673])))
            color = tuple(map(int,rng.integers(20,245,3)))
            cv2.circle(texture,xy,int(rng.integers(3,12)),color,-1)
        world_corners = np.array([[-.20,-.40,0],[1.,-.40,0],[1.,.50,0],[-.20,.50,0]])
        texture_corners = np.float32([[0,0],[899,0],[899,679],[0,679]])
        for camera,row in zip(cameras,rows):
            p = (world_corners-camera[:3,3])@camera[:3,:3]
            pixels = p@generator.K['wrist'].T
            image_corners = (pixels[:,:2]/pixels[:,2:]).astype(np.float32)
            H = cv2.getPerspectiveTransform(texture_corners, image_corners)
            row['wrist'] = cv2.warpPerspective(texture,H,(640,480))
        # EE uses the same link-local tool offset across all poses.
        tool = np.array([.09,.02,0.,1.])
        expected_ee = np.stack([link['arm_4']@tool for link in links])[:,:3]
        before_ee = np.stack([link['arm_4']@tool for link in generator.poses(EffectiveJointCalibration())[1]])[:,:3]
        if evidence=='sparse-mixed':
            for i,row in enumerate(rows):
                if i not in (0,1,2):
                    row.pop('wrist')
                    row['q'][1] = None
            _, report = fit_markerless(scene,tmp_path,tmp_path/'fit',rows,outer_iterations=2,automatic_diagnostics=True)
            assert report['signals']['side']['used'] and report['signals']['wrist']['used']
            assert {'0','1','2'} <= set(report['train']) and '1' not in report['holdout']
            assert report['signals']['wrist']['holdout_count']==0
            return
        if evidence=='wrist-only':
            for row in rows:
                row.pop('side')
                row.pop('mask')
                row['q'][0] = None
            result, report = fit_markerless(scene,tmp_path,tmp_path/'fit',rows,outer_iterations=5,automatic_diagnostics=True)
            assert report['mode']=='wrist_only' and not report['signals']['side']['used']
            assert report['signals']['wrist']['used'] and not report['delta_T_mount_frozen']
            assert report['after']['wrist']['mean_px'] < report['before']['wrist']['mean_px']
            assert report['after']['side']['count']==0 and not result.review_ready
            return
        result, report = fit_markerless(scene,tmp_path,tmp_path/'fit',rows,outer_iterations=5,automatic_diagnostics=True)
        predicted_ee = np.stack([link['arm_4']@tool for link in generator.poses(result)[1]])[:,:3]
    finally:
        generator.close()
    held = report['holdout_indices']
    mm = np.linalg.norm(predicted_ee[held]-expected_ee[held],axis=1)*1000
    baseline_mm = np.linalg.norm(before_ee[held]-expected_ee[held],axis=1)*1000
    print('markerless holdout', report['before'],report['after'],'EE mm',baseline_mm.tolist(),mm.tolist())
    assert len(report['train'])==22 and len(held)==6
    assert not any(result.side_delta)
    assert report['after']['side']['max_px']<2.
    assert report['after']['wrist']['max_px']<1.5
    assert max(mm)<2.
    assert np.mean(mm)<np.mean(baseline_mm)
    assert report['status']=='REVIEW_READY'
    assert len(list((tmp_path/'fit').glob('[0-9]*-after.png')))==6


def test_markerless_sift_tracks_static_texture_and_median_mask():
    from real2sim_builder.calibration.markerless import side_masks, wrist_tracks

    rng = np.random.default_rng(290)
    base = rng.integers(0,256,(180,260,3),dtype=np.uint8)
    import cv2
    views = [cv2.warpAffine(base,np.float32([[1,0,i*2],[0,1,i]]),(260,180)) for i in range(5)]
    tracks = wrist_tracks(views,['layout']*5,list(range(5)))
    assert len(tracks)>20
    for choices, pixels in tracks[:20]:
        np.testing.assert_allclose(pixels - pixels[0], (choices - choices[0])[:,None]*[2,1], atol=.7)
    masks = [np.zeros((180,260),bool) for _ in views]
    frames = [np.zeros((180,260,3),np.uint8) for _ in views]
    for i,(rgb,mask) in enumerate(zip(frames,masks)):
        mask[60:100, i*45:i*45+30] = True
        rgb[mask] = (60,180,220)
    found = side_masks(frames,['layout']*5,masks,[None]*5,[0,1,2,3])
    for expected,actual in zip(masks,found):
        assert np.count_nonzero(expected&actual)/np.count_nonzero(expected|actual)>.96


def test_side_mask_rejects_cast_shadow_and_preserves_robot_and_supplied_mask():
    from real2sim_builder.calibration.markerless import side_masks

    robot = np.zeros((120,180), bool)
    robot[30:68, 64:94] = True
    image = np.full((*robot.shape,3), (225,222,216), np.uint8)
    current = image.copy()
    current[65:90, 76:117] = (142,140,136)  # neutral cast shadow joined to the silhouette
    current[56:66, 88:114] = (255,252,245)  # same surface after a shadow moves away
    current[46:58, 105:115] = (140,49,170)  # detached foreground near the robot
    current[30:68, 64:94] = (84,29,126)
    current[42:56, 76:82] = (35,34,33)  # dark neutral material inside the robot
    supplied = np.zeros_like(robot)
    supplied[18:26, 20:27] = True
    masks = side_masks([image]*3+[current]*2, ['layout']*5, [robot]*5,
                       [None]*4+[supplied], [0,1,2])
    assert np.count_nonzero(masks[3]&robot)/np.count_nonzero(masks[3]|robot) > .96
    assert not masks[3][75,96] and not masks[3][51,110] and not masks[3][60,104]
    assert masks[3][48,79]
    np.testing.assert_array_equal(masks[4],supplied)


def test_markerless_without_wrist_tracks_fits_side_and_freezes_mount(tmp_path):
    from real2sim_builder.calibration.markerless import MarkerlessFit, fit_markerless
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    scene = _rig(tmp_path)
    seed = np.random.default_rng(282)
    blank = np.zeros((480,640,3),np.uint8)
    rows = []
    for i in range(12):
        q = seed.uniform([-.27,-.22,-.22,-.18,-.29,.12],[.27,.21,.23,.23,.29,.34])
        rows.append(dict(id=str(i),group=f'layout{i//4}',q=[q,q],side=blank,wrist=blank,
                         wrist_robot_mask=np.zeros(blank.shape[:2],bool)))
    with_offset = EffectiveJointCalibration(offset_rad=(.019,-.014,.016,-.013,.019))
    generator = MarkerlessFit(scene,tmp_path,tmp_path/'source',rows)
    try:
        side,links,*_ = generator.poses(with_offset)
        for row,robot_links in zip(rows,links):
            row['mask'] = generator.render_side(side,robot_links)[0]
    finally:
        generator.close()

    fit = tmp_path/'fit'
    result, report = fit_markerless(scene,tmp_path,fit,rows,outer_iterations=3,automatic_diagnostics=True)
    assert report['mode']=='side_only' and report['wrist_tracks_count']==0
    assert report['delta_T_mount_frozen'] and report['side_locked'] and not any(result.side_delta)
    np.testing.assert_array_equal(result.mount,np.eye(4))
    assert any(result.offset_rad) and len(report['holdout'])==3
    assert report['after']['side']['mean_px'] < .6*report['before']['side']['mean_px']
    assert report['after']['iou'] > report['before']['iou']
    assert report['after']['wrist']['count']==0 and not result.review_ready
    assert (fit/'holdout-before.png').is_file() and (fit/'holdout-after.png').is_file()


def test_markerless_two_side_frames_without_wrist_use_only_available_evidence(tmp_path):
    from real2sim_builder.calibration.markerless import MarkerlessFit, fit_markerless
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    scene = _rig(tmp_path)
    blank = np.zeros((480,640,3),np.uint8)
    rows = [dict(id=str(i),group='layout',q=[q,None],side=blank) for i,q in enumerate(
        ([.08,-.12,.16,.03,.14,.20],[-.09,.12,.07,-.07,.07,.21]))]
    truth = EffectiveJointCalibration(offset_rad=(.018,-.013,.012,.005,.014))
    generator = MarkerlessFit(scene,tmp_path,tmp_path/'source',rows)
    try:
        side, links, *_ = generator.poses(truth)
        for row, robot_links in zip(rows,links,strict=True):
            row['mask'] = generator.render_side(side,robot_links)[0]
    finally:
        generator.close()

    output = tmp_path/'sparse'
    result, report = fit_markerless(scene,tmp_path,output,rows,outer_iterations=2)
    assert report['mode']=='side_only' and report['signals']['side']['used']
    assert not report['signals']['wrist']['used'] and report['delta_T_mount_frozen']
    assert len(report['train'])==len(report['holdout'])==1
    assert any(result.offset_rad) and not result.review_ready
    assert (output/'effective_calibration.json').is_file()
    assert (output/'holdout-after.png').is_file()


def test_markerless_static_anchors_fit_without_images_and_empty_run_saves_identity(tmp_path):
    import cv2
    from real2sim_builder.calibration.markerless import fit_markerless
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    scene = _rig(tmp_path)
    camera = scene['cameras'][0]
    camera['pose']['provenance'] = 'estimated'
    nominal = np.asarray(camera['pose']['value'])
    target = nominal @ EffectiveJointCalibration.delta_pose((.013,-.008,.016,.014,-.011,.009))
    optical = np.array([[x,y,z] for x in (-.12,.12) for y in (-.08,.09) for z in (.55,.68)])
    points = optical @ target[:3,:3].T + target[:3,3]
    pixels = cv2.projectPoints(optical,np.zeros(3),np.zeros(3),np.asarray(camera['K']['value']),None)[0].reshape(-1,2)
    rows = [dict(id=str(i),group='layout') for i in range(2)]
    anchors = [dict(capture=row['id'],world_m=xyz.tolist(),uv_px=uv.tolist())
               for row in rows for xyz,uv in zip(points,pixels,strict=True)]
    result, report = fit_markerless(scene,tmp_path,tmp_path/'anchors',rows,anchors=anchors)
    assert report['mode']=='anchors_only' and report['signals']['anchors']['used']
    assert report['anchors_after']['mean_px'] < .1*report['anchors_before']['mean_px']
    assert any(result.side_delta) and not any(result.offset_rad) and not result.review_ready

    empty_path = tmp_path/'empty'
    result, report = fit_markerless(scene,tmp_path,empty_path,[])
    assert report['mode']=='nominal_only' and report['status']=='NEEDS_REVIEW'
    assert not any(result.side_delta) and not any(result.offset_rad)
    assert report['after']['side']['mean_px'] is None
    assert EffectiveJointCalibration.load(empty_path/'effective_calibration.json') == result


def test_disabled_markerless_wrist_diagnostics_do_not_touch_holdout(tmp_path, monkeypatch):
    from real2sim_builder.calibration import markerless

    scene = _rig(tmp_path)
    rgb = np.zeros((480,640,3), np.uint8)
    rows = [dict(id=str(i), group='layout', q=[None, [.02*i, 0., 0., 0., 0., .2]], wrist=rgb)
            for i in range(6)]
    train, holdout = markerless.split_poses(rows)
    calls = []

    def tracks(*_):
        calls.append('diagnostics')
        return []

    monkeypatch.setattr(markerless, 'wrist_tracks', tracks)
    _, report = markerless.fit_markerless(scene, tmp_path, tmp_path/'fit', rows)

    assert not calls
    assert report['train_indices'] == train and report['holdout_indices'] == holdout
    assert report['wrist_tracks_count'] == 0


def test_markerless_anchor_fit_is_independent_of_held_anchors_and_unobserved_train_frames(tmp_path, monkeypatch):
    from real2sim_builder.calibration import markerless

    scene = _rig(tmp_path)
    camera = scene['cameras'][0]
    camera['pose']['provenance'] = 'estimated'
    optical = np.array([[x,y,z] for x in (-.12,.12) for y in (-.08,.09) for z in (.55,.68)])
    pose = np.asarray(camera['pose']['value'])
    world = optical @ pose[:3,:3].T + pose[:3,3]
    k = np.asarray(camera['K']['value'])
    pixels = optical[:,:2] / optical[:,2:3] * k.diagonal()[:2] + k[:2,2] + [8., -5.]
    training = [dict(capture='train', world_m=xyz, uv_px=uv) for xyz,uv in zip(world,pixels,strict=True)]
    holdout = [dict(anchor, capture='held') for anchor in training]
    rows = [dict(id=name, group='layout') for name in ('train','held')]
    monkeypatch.setattr(markerless, 'split_poses', lambda rows: ([0]+list(range(2,len(rows))),[1]))

    first, report = markerless.fit_markerless(scene, tmp_path, tmp_path/'first', rows, anchors=training+holdout)
    second, repeated = markerless.fit_markerless(scene, tmp_path, tmp_path/'second', rows+[dict(id='unused',group='layout')],
                                                anchors=training+holdout*3)

    assert report['signals']['anchors']['train_count'] == repeated['signals']['anchors']['train_count'] == 8
    assert report['signals']['anchors']['holdout_count'] == 8 and repeated['signals']['anchors']['holdout_count'] == 24
    np.testing.assert_allclose(first.side_delta, second.side_delta, atol=1e-12, rtol=0)
    assert report['stages'] == repeated['stages']


def test_capture_rows_excludes_only_the_unusable_camera(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from PIL import Image
    from real2sim_builder import capture
    from real2sim_builder.calibration.markerless import capture_rows

    scene = _rig(tmp_path)
    model = scene['robot_model']
    folder = tmp_path/'input/captures/session/capture_001'
    folder.mkdir(parents=True)
    (folder/'capture_manifest.yaml').touch()
    Image.new('RGB',(640,480)).save(folder/'side.png')
    manifest = dict(source_robot_sha256=model['model_sha256'],joint_mapping=model['mapping'],
                    joint_names=model['joint_names'],joint_units=['rad']*6)
    sample = dict(q_measured=[0.]*6, images=[dict(camera='side',eligible=True,path='side.png'),
                                          dict(camera='wrist',eligible=False,path='wrist.png')])
    monkeypatch.setattr(capture,'load_session',lambda _: (manifest,[sample],[]))
    rows, excluded = capture_rows(SimpleNamespace(root=tmp_path),scene,['session'])
    assert len(rows)==1 and rows[0]['q']==[[0.]*6,None]
    assert set(rows[0]['source'])=={'side'}
    assert excluded==[dict(id='session/capture_001',sensor='wrist',reason='capture quality flag')]


def test_purple_body_mask_keeps_fixed_base_and_excludes_blue_and_black():
    from real2sim_builder.calibration.markerless import purple_body_mask

    image = np.full((140,200,3),220,np.uint8)
    image[28:85,20:56] = (23,22,27)
    image[47:105,130:190] = (99,36,168)
    image[20:52,68:135] = (75,25,137)
    image[86:119,98:128] = (39,61,157)
    image[92:125,30:65] = (95,32,160)
    support = np.zeros(image.shape[:2],bool)
    support[20:105,65:190] = True
    result = purple_body_mask(image,support)
    assert result[85,170] and result[34,100]
    assert not result[48,36] and not result[99,112] and not result[110,48]


def test_purple_rig_contract_uses_fixed_links_and_hides_camera_and_dark_servos(tmp_path):
    import xml.etree.ElementTree as ET
    from real2sim_builder.calibration.markerless import purple_rig_parts

    urdf = tmp_path/'rig.urdf'
    urdf.write_text('''<robot><material name="motor"><color rgba=".02 .02 .02 1"/></material>
        <link name="base"><visual/><visual><material name="motor"/></visual></link>
        <link name="static_plate"/><link name="arm"/><link name="camera_body"/><link name="optical"/>
        <joint type="fixed"><parent link="base"/><child link="static_plate"/></joint>
        <joint type="revolute"><parent link="base"/><child link="arm"/></joint>
        <joint type="fixed"><parent link="arm"/><child link="camera_body"/></joint>
        <joint type="fixed"><parent link="camera_body"/><child link="optical"/></joint></robot>''')
    objects = [dict(id=f'robot_{link}_{i}',link=link,role='reference_robot',color={'value':[.55,.3,.8]})
               for link,i in [('base',0),('base',1),('static_plate',0),('arm',0),('camera_body',0),('optical',0)]]
    base,arm,hidden = purple_rig_parts(ET.parse(urdf).getroot(),objects,'optical')
    assert base=={'robot_base_0','robot_static_plate_0'}
    assert arm=={'robot_arm_0'}
    assert hidden=={'robot_camera_body_0','robot_optical_0'}


def test_whole_body_rigid_then_joint_fit(tmp_path):
    from real2sim_builder.calibration.markerless import MarkerlessFit, fit_base_first
    from real2sim_builder.scene import value
    from robot_learning_workbench.robot.calibration import EffectiveJointCalibration

    scene = _rig(tmp_path)
    scene['frames']['robot_base']['transform']['provenance'] = 'estimated'
    scene['cameras'][0]['pose']['provenance'] = 'estimated'
    scene['cameras'][0]['K']['value'][0][2] = 236.
    offset = np.eye(4)
    offset[:3,3] = [0.,0.,.08]
    base = dict(scene['objects'][0],id='fixed_base_visual',link='base',link_local_pose=offset.tolist(),
                dimensions=value([.075,.058,.15],'measured'))
    scene['objects'].append(base)
    truth = EffectiveJointCalibration(base_delta=(.014,-.009,.006,.055,-.06,.06),
                                      offset_rad=(.029,-.038,.025,-.016,.014))
    rng = np.random.default_rng(51)
    rows = []
    for i in range(8):
        q = rng.uniform([-.22,-.22,-.22,-.2,-.3,.1],[.24,.24,.24,.24,.3,.33])
        rows.append(dict(id=str(i),group='static',q=[q,None],side=np.full((480,640,3),220,np.uint8)))
    generator = MarkerlessFit(scene,tmp_path,tmp_path/'source',rows,purple_body=True)
    try:
        camera,robot,*_ = generator.poses(truth)
        for i,row in enumerate(rows):
            target = generator.render_side(camera,robot[i],selection=generator.base_parts|generator.arm_parts)[0]
            row['side'][target] = (102,39,174)
    finally:
        generator.close()

    folder = tmp_path/'fit'
    profile,report = fit_base_first(scene,tmp_path,folder,rows,outer_iterations=3)
    assert report['stage1_used_measured_q'] and report['base_camera_frozen_in_stage2']
    assert report['camera_status']=='FIXED_NOMINAL'
    assert not any(profile.side_delta) and not any(profile.mount_translation_m)
    metrics = report['train_metrics']
    assert report['fit_target']=='whole_purple_body'
    assert metrics['stage1']['iou'] > metrics['initial']['iou']+.05
    assert any(profile.base_delta[3:5])
    for previous,following in (('initial','stage1'),('stage1','stage2')):
        assert metrics[following]['iou'] >= metrics[previous]['iou']
        for key in ('mean_px','max_px'):
            assert metrics[following]['side'][key] <= metrics[previous]['side'][key]
    assert report['stage_validation']['stage1']=='PASSED_HOLDOUT'
    assert profile.base_delta == EffectiveJointCalibration.load(folder/'stage1_calibration.json').base_delta
    saved = EffectiveJointCalibration.load(folder/'effective_calibration.json')
    assert saved==profile
    if report['stage_validation']['stage2']=='REJECTED_HOLDOUT':
        assert saved==EffectiveJointCalibration.load(folder/'stage1_calibration.json')
        assert (folder/'stage2_trial.json').is_file()
    assert not any(EffectiveJointCalibration.load(folder/'stage1_calibration.json').offset_rad)
    assert (folder/'mask-debug.png').is_file() and (folder/'real-sim-overlay.png').is_file()


def test_whole_body_guard_rejects_tradeoffs():
    from real2sim_builder.calibration.markerless import silhouette_improves
    baseline = dict(iou=.6,side=dict(mean_px=5.,max_px=20.),chamfer_huber_25px=3.)
    better = dict(iou=.7,side=dict(mean_px=4.,max_px=19.),chamfer_huber_25px=2.)
    assert silhouette_improves(baseline,better)
    assert not silhouette_improves(baseline,dict(better,iou=.59))
    for key in ('mean_px','max_px'):
        assert not silhouette_improves(baseline,dict(better,side={**better['side'],key:baseline['side'][key]+1}))


def _recording_rows():
    rgb = np.zeros((8,8,3),np.uint8)
    return [dict(id=str(i), group='table', q=[[i*.03]*6]*2, side=rgb, wrist=rgb, holdout=i>=6)
            for i in range(9)]


def test_recorded_scene_keeps_validation_separate(tmp_path, monkeypatch):
    from real2sim_builder.calibration import markerless as model

    rows = _recording_rows()
    assert model.fit_recorded_scene({}, tmp_path, tmp_path/'out', rows[1:])[1]['status'] == 'NEEDS_POSES'
    # Changing the gripper alone cannot provide another verification pose.
    rows[-1]['q'] = [[.03]*5+[.9]]*2
    candidate, check = model.fit_recorded_scene({}, tmp_path, tmp_path/'out', rows)
    assert candidate is None and check['status'] == 'NEEDS_POSES' and check['holdout_count'] == 2
    rows[-1]['wrist'] = None
    assert model.fit_recorded_scene({}, tmp_path, tmp_path/'out', rows)[1]['pairs'] == 8

    def no_gain(scene, root, folder, pairs, *, automatic_diagnostics, recorded_split, offset_seed):
        assert automatic_diagnostics and recorded_split == (list(range(6)), [6,7,8])
        np.testing.assert_allclose(offset_seed, [.01]*5)
        before = dict(side=dict(mean_px=1.), wrist=dict(mean_px=1.))
        return model.EffectiveJointCalibration(review_ready=True), dict(
            train=list(range(6)), holdout=[6,7,8], before=before, after={**before, 'side':dict(mean_px=.7)},
            observability=dict(effective_rank=5), camera_observability=None, signals={}, overlays=None, stages=[])

    monkeypatch.setattr(model, 'fit_markerless', no_gain)
    proposal = dict(fit=list(range(6)), seed=[.01]*5)
    for invalid in (dict(proposal, fit=[0,1,2,3,4,7]), dict(proposal, seed=[.2]*5)):
        with pytest.raises(ValueError):
            model.fit_recorded_scene({}, tmp_path, tmp_path/'out', _recording_rows(), assistance=invalid)
    candidate, report = model.fit_recorded_scene({}, tmp_path, tmp_path/'out', _recording_rows(), assistance=proposal)
    assert candidate is None and report['status'] == 'NO_VALIDATED_GAIN' and 'wrist' in report['reason']
    report['after']['wrist'] = dict(mean_px=.8)
    passed = model.EffectiveJointCalibration(review_ready=True)
    assert not model.recording_issue(passed, report)
    assert model.recording_issue(passed, dict(report, holdout=[5,6,7]))


def test_recorded_scene_bakes_optics_once_and_preserves_source(tmp_path, monkeypatch):
    import copy
    from scene_contract import effective_calibration as effective
    from real2sim_builder.calibration import markerless as model

    scene = _rig(tmp_path)
    scene['robot_model']['mapping']['profile'] = {'identity': {'id': 'fixture'}}
    scene['cameras'][0]['pose']['provenance'] = 'estimated'
    original = copy.deepcopy(scene)
    fit = model.EffectiveJointCalibration(review_ready=True, offset_rad=(.02,-.01,.01,.005,-.01),
        side_delta=(.004,0.,0.,0.,.01,0.), mount_translation_m=(.001,.002,0.),
        mount_rotation_rad=(.01,0.,0.), scene_binding_sha256='b'*64)
    before = dict(side=dict(mean_px=1.), wrist=dict(mean_px=1.))
    after = dict(side=dict(mean_px=.5), wrist=dict(mean_px=.4))
    report = dict(train=list(range(6)), holdout=[6,7,8], before=before, after=after,
                  gravity_identity='c'*64, kinematics_identity='d'*64, observability=dict(effective_rank=5),
                  camera_observability=dict(effective_rank=12), signals={}, overlays=None, stages=[])
    monkeypatch.setattr(model, 'fit_markerless', lambda *a, **kw: (fit, report))
    monkeypatch.setattr(effective, '_mapping_identity', lambda mapping: 'e'*64)
    corrected, result = model.fit_recorded_scene(scene, tmp_path, tmp_path/'out', _recording_rows())
    assert scene == original and corrected['frames'] == original['frames']
    for c, old, delta in zip(corrected['cameras'], original['cameras'],
                             [fit.delta_pose(fit.side_delta), fit.mount], strict=True):
        np.testing.assert_allclose(c['pose']['value'], old['pose']['value'] @ delta)
        assert c['pose']['provenance'] == 'optimized' and c['pose']['evidence']
        assert c['K'] == old['K'] and c['distortion'] == old['distortion']
    record = result['scene_fit']
    assert result['status'] == 'FORWARD_ONLY' and record['inverse_approved'] is False
    portable = effective.joint_profile(record)
    assert portable.offset_rad == fit.offset_rad and not any(portable.side_delta)
    np.testing.assert_array_equal(portable.mount, np.eye(4))
    scene['cameras'][0]['pose']['provenance'] = 'measured'
    with pytest.raises(ValueError, match='실측 카메라'):
        model.fit_recorded_scene(scene, tmp_path, tmp_path/'out', _recording_rows())


def test_recorded_fit_does_not_move_held_evidence_into_training(tmp_path):
    from real2sim_builder.calibration import markerless as model

    scene = _rig(tmp_path)
    rows = _recording_rows()
    for row in rows:
        row.update(side=np.zeros((480,640,3),np.uint8), wrist=np.zeros((480,640,3),np.uint8))
        if row['holdout']:
            mask = np.zeros((480,640),np.uint8)
            mask[80:120, 60:120] = 1
            row['mask'] = mask
    folder = tmp_path/'fit'
    candidate, report = model.fit_recorded_scene(scene,tmp_path,folder,rows)
    assert candidate is None and report['status'] == 'NO_VALIDATED_GAIN'
    assert report['train'] == list('012345') and report['holdout'] == list('678')
    assert not report['signals']['side']['used'] and report['signals']['side']['holdout_count'] == 3
    assert not (folder/'effective_calibration.json').exists()
