"""Scene catalog contracts and regressions."""

import copy
import hashlib
import json
import pytest

from pathlib import Path
from real2sim_builder.files import read, sha, write
from real2sim_builder.project import Project
from restore_scene_fixtures import restore
from robot_learning_workbench.tasks.registry import load_registry, validate_params
from robot_learning_workbench.ui.session_operations import real_sim_setup
from test_pick_place import final_sample, task_scene
from test_task_registry import scene


# Fixture assets

def manifest(root, rows):
    root.mkdir()
    (root/'manifest.json').write_text(json.dumps({'files':[
        {'path':name,'size_bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
        for name,data in rows.items()]}))

def test_restore_only_missing_exact_bytes_and_preserves_existing_files(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'missing.usda').write_bytes(b'original USD bytes')
    target=tmp_path/'fixture';manifest(target,{'missing.usda':b'original USD bytes','existing.txt':b'original'})
    (target/'existing.txt').write_bytes(b'intentionally tampered')
    before=(target/'manifest.json').read_bytes()
    assert restore(source,[target])==[str(target/'missing.usda')]
    assert (target/'missing.usda').read_bytes()==b'original USD bytes'
    assert (target/'existing.txt').read_bytes()==b'intentionally tampered'
    assert (target/'manifest.json').read_bytes()==before

def test_wrong_original_hash_cannot_partially_restore_a_fixture(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'good').write_bytes(b'good');(source/'bad').write_bytes(b'changed')
    target=tmp_path/'fixture';manifest(target,{'good':b'good','bad':b'original'})
    with pytest.raises(ValueError,match='Matching original bytes'):restore(source,[target])
    assert sorted(p.name for p in target.iterdir())==['manifest.json']


# Real sim setup

def test_scene_catalog_ignores_malformed_previous_path_without_changing_registration(tmp_path):
    from robot_learning_workbench.scene_preparation import execution_scenes

    project = Project.create(tmp_path / 'scenes', 'Versions')
    records = []
    for revision, former in [('v1', 123), ('v2', 'exports/original')]:
        root = project.root / 'exports' / revision
        data = json.dumps(dict(scene_id='example', revision=revision, engines={})).encode()
        manifest(root, {'scene.json': data})
        (root / 'scene.json').write_bytes(data)
        records.append(dict(scene_id='example', revision=revision, path='exports/' + revision,
                            manifest_sha256=sha(root / 'manifest.json'), previous_path=former))
    index = project.root / 'project.yaml'
    write(index, {**project.info, 'execution_packages': records})
    before = index.read_bytes()
    first, second = execution_scenes(tmp_path)['scenes']
    assert first['revision'] == 'v1' and first['valid'] and 'previous_scene' not in first
    assert second['previous_scene'] == str(project.root / 'exports/original/scene.json')
    assert index.read_bytes() == before


def test_real_sim_setup_checks_registered_manifest_before_selecting_scene(tmp_path, monkeypatch):
    from real2sim_builder.export import export_revision
    from robot_learning_workbench.robot import registration
    from test_mujoco_model import export_registration_export_project

    workspace, p = export_registration_export_project(tmp_path)
    folder = p.root / 'exports' / 'review'
    export_revision(p, destination=folder, revision='review', allow_unvalidated=True)
    info = read(p.root/'project.yaml')
    record, = info['execution_packages']
    assert record['manifest_sha256'] == sha(folder / 'manifest.json')
    info['execution_packages'] = [{**record, 'manifest_sha256': '0'*64}]
    write(p.root/'project.yaml',info)
    monkeypatch.setattr(registration, 'bound_configuration', lambda *_: pytest.fail('device lookup before manifest'))
    with pytest.raises(ValueError, match='Registered Manifest hash changed'):
        real_sim_setup(workspace, p.root, folder / 'scene.json', 'mujoco')

def test_missing_content_addressed_model_resolves_only_from_pinned_identical_rig(tmp_path, monkeypatch):
    from real2sim_builder import evidence
    from real2sim_builder.files import sha
    from robot_learning_workbench.ui.session_operations import _resolve_device_model

    project = Project.create(tmp_path/'scenes', 'Device')
    rig = tmp_path/'robot_rigs'/'camera'
    rig.mkdir(parents=True)
    model = rig/'base.urdf'
    model.write_text('<robot name="fixture"/>')
    manifest = rig/'rig.yaml'
    manifest.write_text('fixture')
    project.info['robot_rig'] = {'path': str(manifest), 'sha256': sha(manifest)}
    monkeypatch.setattr(evidence, 'load_robot_rig', lambda path: {
        'source_robot': model.name, 'source_robot_sha256': sha(model)})
    old_path = str(tmp_path/'deleted'/'assets'/sha(model)/'urdf'/'base.urdf')
    assert _resolve_device_model(project, old_path) == str(model)
    model.write_text('<robot name="different"/>')
    assert _resolve_device_model(project, old_path) == old_path
    manifest.write_text('different selection')
    with pytest.raises(ValueError, match='manifest changed'):
        _resolve_device_model(project, old_path)


# Robot rig selection

@pytest.fixture
def rig_case(tmp_path,monkeypatch):
    # Reuse the real native USD/Collision fixture, without Blender/model inference.
    tests=Path(__file__).resolve().parents[2]/'real2sim_builder/tests'
    monkeypatch.syspath_prepend(str(tests))
    from test_robot_rig import rig_fixture
    from real2sim_builder.evidence import create_robot_rig
    project,source,manifest,mount,optical=rig_fixture(tmp_path)
    destination=project.workspace/'robot_rigs/test-camera/v001'
    rig=create_robot_rig(source,manifest,destination,mount_link='wrist',
        T_link_mount=mount.tolist(),T_mount_optical=optical.tolist(),
        evidence=['Synthetic shared Camera Rig; estimated mount, not Calibration'])
    return project,rig,source,manifest

def test_workspace_variants_discover_registered_rig_without_loading_models(rig_case,monkeypatch):
    from robot_learning_workbench.scene_preparation import robot_variants
    import real2sim_builder.evidence as evidence
    project,rig,source,manifest=rig_case
    # Discovery is a metadata operation; selection performs full closure validation.
    def forbidden(*args,**kwargs):pytest.fail('Catalog cannot import a Robot into a Scene')
    monkeypatch.setattr(evidence,'import_robot_rig',forbidden)
    before={p:sha(p)for p in project.workspace.rglob('*')if p.is_file()}
    variants=robot_variants(project.workspace)
    original=next(row for row in variants if row['rig']is None)
    assert original['name']=='SO-ARM101'
    selected=next(row for row in variants if row['rig']==rig['path'])
    assert selected['name']==rig['name']
    assert selected['version']=='v001'
    assert 'v001'in selected['label'] and 'estimated'in selected['label']
    assert Path(selected['path']).resolve()==Path(rig['path']).parent/rig['model']['path']
    assert all(sha(p)==value for p,value in before.items())

def test_final_visual_rig_uses_its_name_without_claiming_calibration(rig_case):
    from robot_learning_workbench.scene_preparation import robot_variants
    project,rig,source,manifest=rig_case
    path=Path(rig['path']);record=read(path)
    record.update(name='SO-ARM101 + Wrist Camera',status='FINAL_VISUAL_MODEL')
    write(path,record)
    row=next(r for r in robot_variants(project.workspace)if r.get('rig')==str(path))
    assert row['label']=='SO-ARM101 + Wrist Camera'
    assert row['version']=='v001'
    assert row['mount_status']=='estimated'
    assert row['calibration_status']=='uncalibrated'
    assert record['physical_verified']is False

def test_named_rig_without_version_directory_is_discovered_and_selected(rig_case):
    import shutil
    from robot_learning_workbench.scene_preparation import robot_variants,select_robot_rig
    project,rig,source,manifest=rig_case
    previous=Path(rig['path']);named=project.workspace/'robot_rigs/so101_wrist_cam'
    original_model_sha=rig['model']['sha256'];previous.parent.rename(named)
    shutil.copytree(named,named.parent/'_archive_rigs/old_camera')
    path=named/'rig.yaml';record=read(path)
    record.update(name='SO-101 Wrist Cam',status='FINAL_VISUAL_MODEL')
    write(path,record)
    row,=[r for r in robot_variants(project.workspace) if r.get('rig')]
    assert row['rig']==str(path) and row['label']=='SO-101 Wrist Cam'
    assert row['version']is None
    assert row['model_sha256']==original_model_sha
    assert row['calibration_status']=='uncalibrated'
    result=select_robot_rig(project.root,path)
    assert result['robot_rig']['path']=='../../robot_rigs/so101_wrist_cam/rig.yaml'
    assert result['robot_rig']['sha256']==sha(path)

def test_selecting_and_clearing_only_changes_project_binding(rig_case,monkeypatch):
    from robot_learning_workbench.scene_preparation import select_robot_rig,scene_details
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.evidence import save_scene_memo
    import real2sim_builder.evidence as evidence
    project,rig,source,manifest=rig_case
    save_scene_memo(project,'Original hardware note, 63mm cup height.\r\n')
    candidate=Candidate.create(project,'existing_candidate')
    calibration=project.root/'input/existing-calibration.json'
    write(calibration,{'status':'existing_fixture','do_not_rebind':True})
    info=project.info
    info['device_configuration']={'path':'../../devices/synthetic/capture.yaml','sha256':'a'*64,'automatic_connect':False}
    write(project.root/'project.yaml',info)
    before={p:sha(p)for p in project.root.rglob('*')if p.is_file()and p.name!='project.yaml'}
    before_info=read(project.root/'project.yaml')
    def forbidden(*args,**kwargs):pytest.fail('Selection cannot migrate Current/Candidate or register a camera')
    monkeypatch.setattr(evidence,'import_robot_rig',forbidden)

    result=select_robot_rig(project.root,rig['path'])
    binding=Project(project.root,read_only=True).info['robot_rig']
    assert not Path(binding['path']).is_absolute()
    assert (project.root/binding['path']).resolve()==Path(rig['path'])
    assert binding['sha256']==sha(rig['path'])
    assert result['robot_rig']['sha256']==binding['sha256']
    assert scene_details(project.root)['robot_rig']['sha256']==binding['sha256']
    assert any(row['rig']==rig['path']for row in result['robot_variants'])
    assert all(sha(p)==value for p,value in before.items())
    current=project.root/'working/current_scene.yaml'
    assert not current.exists()
    assert not candidate.scene.get('robot_model')

    result=select_robot_rig(project.root,None)
    after=Project(project.root,read_only=True).info
    assert not after.get('robot_rig')and result['robot_rig']is None
    assert {k:v for k,v in after.items()if k!='robot_rig'}==before_info
    assert all(sha(p)==value for p,value in before.items())

def test_corrupt_rig_selection_is_rejected_before_project_metadata_write(rig_case):
    from robot_learning_workbench.scene_preparation import select_robot_rig
    project,rig,source,manifest=rig_case
    before=sha(project.root/'project.yaml')
    model=Path(rig['path']).parent/rig['model']['path']
    model.write_bytes(model.read_bytes()+b'\n<!-- unauthorized edit -->\n')
    with pytest.raises(ValueError,match='(?i)sha|changed|integrity|hash'):
        select_robot_rig(project.root,rig['path'])
    assert sha(project.root/'project.yaml')==before
    assert not Project(project.root,read_only=True).info.get('robot_rig')

def test_one_frozen_rig_can_be_selected_by_two_scenes_without_asset_changes(rig_case):
    from robot_learning_workbench.scene_preparation import select_robot_rig
    project,rig,source,manifest=rig_case
    second=Project.create(project.root.parent,'Second Scene')
    before={p:sha(p)for p in Path(rig['path']).parent.rglob('*')if p.is_file()}
    first_selection=select_robot_rig(project.root,rig['path'])
    second_selection=select_robot_rig(second.root,rig['path'])
    assert first_selection['robot_rig']['sha256']==second_selection['robot_rig']['sha256']
    assert all(sha(p)==value for p,value in before.items())
    assert not(project.root/'working/current_scene.yaml').exists()
    assert not(second.root/'working/current_scene.yaml').exists()

def test_rig_selection_requires_the_explicit_workspace_rig_pool(rig_case,tmp_path):
    import shutil
    from robot_learning_workbench.scene_preparation import select_robot_rig
    project,rig,source,manifest=rig_case
    outside=tmp_path/'unregistered-copy';shutil.copytree(Path(rig['path']).parent,outside)
    before=sha(project.root/'project.yaml')
    with pytest.raises(ValueError,match='Workspace|workspace'):
        select_robot_rig(project.root,outside/'rig.yaml')
    assert sha(project.root/'project.yaml')==before

def test_rig_catalogue_isolates_deleted_corrupt_and_incomplete_versions(rig_case):
    from shutil import copytree, rmtree
    from robot_learning_workbench.scene_preparation import robot_variants, select_robot_rig

    project,rig,_,_=rig_case
    good=Path(rig['path'])
    parent=good.parent.parent
    for name in ('v002','v003','v004'):
        copytree(good.parent,parent/name)
    rmtree(parent/'v002')
    (parent/'v003'/'rig.yaml').write_text('broken: [')
    (parent/'v004'/rig['model']['path']).unlink()
    assert [row['rig'] for row in robot_variants(project.workspace) if row['rig']]==[str(good)]
    with pytest.raises(FileNotFoundError):
        select_robot_rig(project.root,parent/'v004'/'rig.yaml')


# Scene migration

@pytest.mark.parametrize('workspace_path', ['workspace', 'alias'])
def test_migration_owns_workspace_relative_and_symlinked_targets(tmp_path, monkeypatch, workspace_path):
    from robot_learning_workbench.scene_migration import own_file

    monkeypatch.chdir(tmp_path)
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (tmp_path / 'alias').symlink_to(workspace, target_is_directory=True)
    source = tmp_path / 'original.txt'
    source.write_text('measured data')
    records = []
    target = own_file(source, Path(workspace_path) / 'inputs/asset.txt', workspace, records)
    assert target.read_text() == source.read_text()
    assert target.stat().st_ino != source.stat().st_ino
    assert records == [{'source': str(source), 'source_sha256': sha(source),
                        'path': 'inputs/asset.txt', 'sha256': sha(source)}]

def test_migration_rebuilds_project_and_owns_data_without_source_links(tmp_path):
    from authoring_fixture import candidate_fixture
    from robot_learning_workbench.scene_migration import migrate_authoring
    original,c,model,mapping=candidate_fixture(tmp_path);note=original.root/'input/note.txt';note.write_text('existing measurement')
    evidence=original.evidence;evidence['briefs']=[{'path':'input/note.txt','sha256':sha(note)}];write(original.root/'input/evidence.yaml',evidence)
    before={str(p):sha(p)for p in original.root.rglob('*')if p.is_file()}
    migrated=migrate_authoring(original.root,tmp_path/'new','pickplace_colorblock');new=Project(migrated['project'])
    assert new.info['name']=='pickplace_colorblock'and new.info['id']!=original.info['id']
    assert new.scene['objects']==original.scene['objects']and new.evidence['briefs']==original.evidence['briefs']
    assert all(sha(p)==h for p,h in before.items())
    assert not any(p.is_symlink()for p in new.root.rglob('*'))
    assert (new.root/'input/note.txt').stat().st_ino!=note.stat().st_ino
    assert list((new.root/'scratch/agent').glob('*/candidate_scene.yaml'))
    import shutil
    shutil.rmtree(original.root);assert read(new.root/'input/note.txt')=='existing measurement'
    from real2sim_builder.scene import validate
    validate(new.scene,new.root,complete=True)

def test_optional_urdf_import_copies_mesh_closure_and_missing_mesh_is_explicit(tmp_path):
    from robot_learning_workbench.scene_preparation import create_scene,save_inputs,scene_details
    p=create_scene(tmp_path/'workspace','URDF only');mesh=tmp_path/'mesh.stl';mesh.write_bytes(b'not decoded until geometry validation')
    urdf=tmp_path/'robot.urdf';urdf.write_text('<robot name="test"><link name="base"><visual><geometry><mesh filename="mesh.stl"/></geometry></visual></link></robot>')
    result=save_inputs(p['project'],[str(urdf)],'');saved=Path(p['project'])/next(r['path']for r in result['inputs']if r['kind']=='robot')
    mesh.unlink();urdf.unlink();assert saved.is_file()
    import xml.etree.ElementTree as ET
    assert (saved.parent/ET.parse(saved).find('.//mesh').get('filename')).is_file()

def test_old_package_registration_requires_native_profiles_and_preserves_original(tmp_path):
    from robot_learning_workbench.scene_migration import register_package
    from real2sim_builder.export import export_revision
    from test_mujoco_model import export_registration_export_project as export_project
    _,old=export_project(tmp_path/'old');source=old.root/'exports/review'
    export_revision(old,destination=source,allow_unvalidated=True)
    # Model an archived package explicitly, without changing any user package.
    # The manifest declaration is what the import checks before copying.
    manifest=read(source/'manifest.json');manifest['files']=[row for row in manifest['files']if row['path']!='execution_profiles.json'];write(source/'manifest.json',manifest)
    before={str(p):sha(p)for p in source.rglob('*')if p.is_file()}
    project=Project.create(tmp_path/'scenes','package')
    with pytest.raises(ValueError,match='Native execution profiles'):
        register_package(project,source,tmp_path)
    assert before=={str(p):sha(p)for p in source.rglob('*')if p.is_file()}
    assert not list((project.root/'exports').iterdir())

def test_runtime_residual_is_removed_from_new_authoring_revisions(tmp_path):
    from authoring_fixture import candidate_fixture
    from robot_learning_workbench.scene_migration import migrate_authoring
    from real2sim_builder.scene import value
    original,c,m,mapping=candidate_fixture(tmp_path);s=original.scene;s['robot_model']['simulation_joint_offsets_rad']=value([.01]*6,'estimated',['historical only']);write(original.root/'working/current_scene.yaml',s)
    result=migrate_authoring(original.root,tmp_path/'new','new')
    assert 'simulation_joint_offsets_rad'not in Project(result['project']).scene['robot_model']
    archive=read(Path(result['project'])/'input/migration/source-scene.yaml');assert archive['robot_model']['simulation_joint_offsets_rad']==s['robot_model']['simulation_joint_offsets_rad']


# Scene preparation

def test_empty_and_note_only_projects_do_not_require_model_or_scene(tmp_path):
    from robot_learning_workbench.scene_preparation import create_scene,save_inputs,scene_details,list_scenes
    project=create_scene(tmp_path,'notes_only')
    assert project['name']=='notes_only'and project['inputs']==[]and not project['reconstruction_ready']
    assert not(Path(project['project'])/'working/current_scene.yaml').exists()
    result=save_inputs(project['project'],[], '컵 지름 80mm, 블록 세 개. 아직 실측 보정 없음.')
    assert scene_details(project['project'])['notes']=='컵 지름 80mm, 블록 세 개. 아직 실측 보정 없음.'
    assert list_scenes(tmp_path)[0]['project']==project['project']
    assert not result['reconstruction_ready']

def test_optional_images_and_unknown_measurements_are_archived_not_invented_geometry(tmp_path):
    from robot_learning_workbench.scene_preparation import create_scene,save_inputs,scene_details
    from PIL import Image
    p=create_scene(tmp_path,'photos');image=tmp_path/'phone.png';Image.new('RGB',(30,20)).save(image);measurement=tmp_path/'distances.txt';measurement.write_text('table height about 400mm, unverified')
    result=save_inputs(p['project'],[str(image),str(measurement)],'notes')
    assert len(result['inputs'])==2 and result['notes']=='notes'
    assert all(row['path'].startswith('input/')for row in result['inputs'])
    image.unlink();measurement.unlink();assert len(scene_details(p['project'])['inputs'])==2
    assert not(Path(p['project'])/'working/current_scene.yaml').exists()

def test_saved_phone_batch_is_reconstruction_input_without_camera_or_dimensions(tmp_path):
    from robot_learning_workbench.scene_preparation import create_scene,save_inputs
    from real2sim_builder.project import Project
    from real2sim_builder.observations import input_images
    from PIL import Image
    root=create_scene(tmp_path/'workspace','photos')['project']
    paths=[]
    for index in range(2):
        path=tmp_path/f'phone{index}.jpg';Image.new('RGB',(30,20),(index,50,0)).save(path);paths.append(path)
    save_inputs(root,paths,'컵 높이는 100mm야')
    rows,state,needs=input_images(Project(root))
    assert len(rows)==2 and not needs and state
    assert all(r['camera_type']=='external' and r['split']=='train' and r['q_measured']is None for r in rows)
    assert all(r['registration_status']=='UNREGISTERED' and not r['eligible'] for r in rows)
    assert len({r['camera'] for r in rows})==2
    original=Project(root).evidence
    save_inputs(root,paths,'updated memo')
    assert Project(root).evidence==original
    third=tmp_path/'later.jpg';Image.new('RGB',(30,20),'blue').save(third)
    save_inputs(root,[third],'later capture')
    assert input_images(Project(root))[0]==[]  # Distinct uploads never imply the same layout.
    assert len(input_images(Project(root),state)[0])==2

def test_scene_and_model_inputs_keep_names_roles_and_distinct_unknown_lenses(tmp_path):
    from PIL import Image
    from robot_learning_workbench.scene_preparation import create_scene,save_inputs
    from real2sim_builder.project import Project
    from real2sim_builder.observations import input_images
    root=tmp_path/'workbench';details=create_scene(root,'Auto Version');sources=[]
    for name,color in [('scene_img1.jpg','red'),('wrist_camera_img1.jpg','blue')]:
        p=tmp_path/name;Image.new('RGB',(40,30),color).save(p);sources.append(p)
    save_inputs(details['project'],[{'path':str(sources[0]),'role':'scene_photo'},{'path':str(sources[1]),'role':'model_reference'}],'Keep my memo')
    project=Project(details['project']);rows=project.evidence['images']
    assert [r['path']for r in rows]==['input/scene_photos/scene_img1.jpg','input/model_references/wrist_camera_img1.jpg']
    assert [r['role']for r in rows]==['scene_photo','model_reference']
    assert all(r['physical_camera_id']is None for r in rows)
    assert rows[0]['camera']!=rows[1]['camera']and not rows[0]['camera'].startswith('phone_')
    assert [r['id']for r in input_images(project)[0]]==[rows[0]['id']]


# Scene task

def intent():
    return dict(kind='pick_place', instruction='Put the red block in the cup.',
                object_id='red', target_id='cup', steps=['pick', 'place'],
                required_observations=['contacts', 'placement_points'], needs=[])

@pytest.mark.parametrize('engine', ['mujoco', 'isaac'])
def test_task_proposal_reuses_registered_functions_and_physical_acceptance(task_scene, engine):
    from robot_learning_workbench.tasks.scene import task_recipe
    registry=load_registry(('robot_learning_workbench.tasks.pick_place',))
    original=copy.deepcopy(intent())
    for stage in ('annotation','datagen','simulation_evaluation'):
        result=task_recipe(task_scene,original,registry,stage,engine)
        assert result['status']=='CONFIGURED' and result['source_sha256']==dict(registry.source_sha256)
        role='success' if stage=='simulation_evaluation' else 'acceptance'
        binding=result['functions'][role]; spec=registry.functions[binding['function']]
        params=validate_params(registry,binding['function'],binding['params'],kind=spec.kind,stage=stage,engine=engine,scene=task_scene)
        assert spec.callable(final_sample(),params=params)
        assert not spec.callable(final_sample(placed=False),params=params)
        if role=='acceptance':assert not spec.callable(final_sample(grasp=False),params=params)
        assert result['execution_verified'] is False
    assert original==intent()

@pytest.mark.parametrize('change', [dict(kind='fold_cloth'),dict(needs=['drawer joint']),dict(required_observations=['cloth_vertices'])])
def test_missing_task_capabilities_do_not_fall_back_to_pick_place(task_scene,change):
    from robot_learning_workbench.tasks.scene import task_recipe
    registry=load_registry(('robot_learning_workbench.tasks.pick_place',))
    result=task_recipe(task_scene,intent()|change,registry,'datagen','mujoco')
    assert result['status']=='NEEDS_IMPLEMENTATION' and result['needs']
    assert result['functions']=={} and result['execution_verified'] is False

def test_scene_only_and_invalid_task_reference(task_scene):
    from robot_learning_workbench.tasks.scene import task_recipe
    registry=load_registry(('robot_learning_workbench.tasks.pick_place',))
    assert task_recipe(task_scene,None,registry,'annotation','mujoco')['status']=='NO_TASK'
    with pytest.raises(ValueError,match='unknown Object'):
        task_recipe(task_scene,intent()|dict(target_id='missing'),registry,'annotation','mujoco')

def test_exported_task_reads_owned_config_and_rejects_changed_bytes(task_scene):
    import hashlib,json,yaml
    from scene_contract.package import load_scene
    from robot_learning_workbench.tasks.scene import exported_task
    root=task_scene.root
    config=root/'task.yaml';config.write_text(yaml.safe_dump({'task':intent()}))
    authored=root/'authored_scene.json'
    authored.write_text(json.dumps({'reconstruction_configuration':{'path':'task.yaml','sha256':hashlib.sha256(config.read_bytes()).hexdigest()}}))
    manifest=json.loads((root/'manifest.json').read_text())
    for path in (config,authored):
        manifest['files'].append(dict(path=path.name,size_bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    (root/'manifest.json').write_text(json.dumps(manifest))
    package=load_scene(root/'scene.json')
    assert exported_task(package)==intent()
    config.write_text(yaml.safe_dump({'task':intent()|dict(target_id='other')}))
    with pytest.raises(ValueError,match='changed'):exported_task(package)


def test_deleted_projects_are_omitted_from_explicit_and_workspace_scene_catalogs(tmp_path):
    import shutil
    from robot_learning_workbench.scene_preparation import execution_scenes

    project = Project.create(tmp_path / 'scenes', 'missing')
    shutil.rmtree(project.root)
    assert execution_scenes(tmp_path, project_path=project.root)['scenes'] == []
    assert execution_scenes(tmp_path)['scenes'] == []
    assert not project.root.exists()
