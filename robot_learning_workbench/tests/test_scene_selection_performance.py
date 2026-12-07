"""Scene selection stays cheap; execution preparation retains full integrity checks."""
from collections import Counter
import json
from pathlib import Path

import pytest

from real2sim_builder.export import export_revision
from real2sim_builder.files import read, write
from robot_learning_workbench.ui.session_operations import execution_scenes, real_sim_setup
from scene_contract import package
from test_native_reconstruction_execution import native_project


@pytest.fixture
def exported_scene(tmp_path):
    workspace, project, _ = native_project(tmp_path)
    destination = project.root / "exports" / "selection-review"
    identity = export_revision(project, destination=destination, revision="selection_review", allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    return workspace, project, destination, identity


def _observe_full_validation(monkeypatch):
    calls = Counter()
    real_load_scene = package.load_scene
    real_verify_files = package.verify_files

    def load_scene(*args, **kwargs):
        calls["load_scene"] += 1
        return real_load_scene(*args, **kwargs)

    def verify_files(*args, **kwargs):
        calls["verify_files"] += 1
        return real_verify_files(*args, **kwargs)

    monkeypatch.setattr(package, "load_scene", load_scene)
    monkeypatch.setattr(package, "verify_files", verify_files)
    return calls


def _bind_synthetic_configuration(workspace, project):
    from robot_learning_workbench.robot.registration import bind_configuration, save_configuration

    root = workspace / "devices" / "synthetic-inputs"
    root.mkdir(parents=True)
    sdk = root / "sdk.json"
    write(sdk, {})
    device = root / "device.json"
    write(device, {"role": "follower", "calibration_path": str(sdk)})
    calibration = root / "precision.json"
    write(calibration, {"synthetic": True})
    cameras = root / "cameras.json"
    write(cameras, {"cameras": {}})
    model = root / "robot.urdf"
    model.write_text('<robot name="synthetic"><link name="base"/></robot>')
    # Selection resolves these owned paths. Device validation remains pending.
    configuration = save_configuration(workspace, "Synthetic selection", {
        "schema_version": 1, "stage": "scene_capture",
        "inputs": {"device_profile": str(device), "calibration_profile": str(calibration),
                   "camera_config": str(cameras), "robot_model": str(model)},
        "execution": {"device_source": "memory"}, "output": {"directory": "unused"},
    })
    bind_configuration(project.root, configuration, workspace)
    return configuration


def test_permanent_capture_removal_preserves_published_export(tmp_path):
    import shutil

    import mujoco
    from real2sim_builder.candidate import Candidate, require_workspace_candidate
    from real2sim_builder.capture import import_session
    from real2sim_builder.export import verify_package
    from real2sim_builder.files import sha
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot.calibration import JOINTS
    from robot_learning_workbench.ui.session_operations import catalog, execute
    from test_session_snapshots import snapshot

    workspace, project, _ = native_project(tmp_path)
    capture = project.root / 'input/captures/capture_001'
    capture.parent.mkdir(exist_ok=True)
    model = tmp_path / 'capture.urdf'
    model.write_text('<robot>' + ''.join(f'<joint name="{name}" type="revolute"/>' for name in JOINTS) + '</robot>')
    snapshot(capture, model)
    import_session(project, capture)
    image_ids = [row['id'] for row in project.evidence['images']]
    report = project.root / 'working/validation/report.json'
    write(report, {**read(report), 'input_signature': project.signature()})
    dest = project.root / 'exports/review'
    identity = export_revision(project, destination=dest, allow_unvalidated=True,
                               native_options={'initial_joint_rad': [0.] * 6})
    assert image_ids[0] in (dest / 'provenance.json').read_text()
    before = {path.relative_to(dest): sha(path) for path in dest.rglob('*') if path.is_file()}

    owner = Candidate.create(project, 'used_capture')
    scene = owner.scene
    scene['view_registrations'] = {name: {'camera': 'side'} for name in image_ids}
    scene.setdefault('reconstruction_state', {})['input_image_ids'] = image_ids
    write(owner.root / 'candidate_scene.yaml', scene)
    frozen = owner.root / 'workspace/work/inputs/scenes/experiment' / capture.relative_to(project.root)
    shutil.copytree(capture, frozen)
    _bind_synthetic_configuration(workspace, project)
    row, = catalog(project.root)['snapshots']
    result = execute('session_remove_captures', dict(path=project.root, workspace=workspace,
                     captures=[{'path': row['path'], 'id': row['id']}], permanent=True))
    assert result['snapshots'] == [] and result['capture_removal']['permanent']
    assert not capture.exists() and not frozen.exists()
    assert not (project.root / '_removed_captures').exists()
    assert not project.evidence['images'] and not project.evidence['capture_sessions']
    assert owner.scene['view_registrations'] == {} and owner.scene['reconstruction_state']['input_image_ids'] == []
    with pytest.raises(ValueError, match='캡처가 삭제'):
        require_workspace_candidate(owner.root)
    assert verify_package(dest).identity == identity
    assert {path.relative_to(dest): sha(path) for path in dest.rglob('*') if path.is_file()} == before
    assert mujoco.MjModel.from_xml_path(str(dest / 'scene.xml')).ngeom > 0
    recipe = workspace / 'post-deletion.yaml'
    write(recipe, real_sim_setup(workspace, project.root, dest/'scene.json', 'mujoco')['recipe'])
    assert prepare_recipe(read_recipe(recipe)).scene.identity == identity


def test_execution_scene_catalog_lists_registered_packages_without_full_validation(exported_scene, monkeypatch):
    workspace, project, first, first_identity = exported_scene
    second = project.root / "exports" / "second-review"
    second_identity = export_revision(project, destination=second, revision="second_review", allow_unvalidated=True,native_options={'initial_joint_rad':[0.]*6})
    calls = _observe_full_validation(monkeypatch)

    rows = execution_scenes(workspace)["scenes"]

    assert {row["scene"] for row in rows} == {str(first / "scene.json"), str(second / "scene.json")}
    assert {row["revision"] for row in rows} == {first_identity.revision, second_identity.revision}
    assert all(set(row["engines"]) == {"mujoco"} for row in rows)
    assert calls == Counter(), "Catalog selection expanded the immutable asset closure"


def test_changed_manifest_is_not_a_normal_selectable_scene(exported_scene):
    workspace, _, destination, _ = exported_scene
    assert execution_scenes(workspace)["scenes"]
    manifest = destination / "manifest.json"
    manifest.write_text(manifest.read_text() + "\n")

    rows = execution_scenes(workspace)["scenes"]

    assert not rows or all(row.get("valid") is False and row.get("reason") for row in rows)


@pytest.mark.parametrize("engine", ["mujoco"])
def test_real_sim_settings_resolution_does_not_validate_asset_closure(exported_scene, monkeypatch, engine):
    workspace, project, destination, _ = exported_scene
    configuration = _bind_synthetic_configuration(workspace, project)
    calls = _observe_full_validation(monkeypatch)

    setup = real_sim_setup(workspace, project.root, destination / "scene.json", engine)

    recipe = setup["recipe"]
    assert recipe["stage"] == "paired_session" and recipe["engine"] == engine
    assert Path(recipe["inputs"]["scene"]) == destination / "scene.json"
    assert Path(recipe["inputs"]["engine_config"]).is_file()
    assert Path(setup["configuration"]) == configuration
    assert calls == Counter(), "Settings selection performed execution-time asset validation"


def test_recipe_preparation_rejects_corrupt_assets_before_device_construction(exported_scene, monkeypatch):
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.robot import session_devices

    workspace, project, destination, identity = exported_scene
    _bind_synthetic_configuration(workspace, project)
    recipe = real_sim_setup(workspace, project.root, destination / "scene.json", "mujoco")["recipe"]
    recipe["output"]["directory"] = str(workspace / "unstarted-real-sim")
    recipe_path = workspace / "selected-real-sim.yaml"
    write(recipe_path, recipe)
    document = read_recipe(recipe_path)

    def no_device_construction(*args, **kwargs):
        pytest.fail("Recipe preparation constructed a device")

    monkeypatch.setattr(session_devices, "construct", no_device_construction)
    monkeypatch.setattr(session_devices, "device", no_device_construction)
    prepared = prepare_recipe(document)
    assert prepared.scene.identity == identity
    # Keep the manifest unchanged and alter an asset at the same byte length.
    asset = next(row for row in read(destination / "manifest.json")["files"] if row["path"].endswith(".usda"))
    path = destination / asset["path"]
    contents = bytearray(path.read_bytes())
    contents[-1] ^= 1
    path.write_bytes(contents)

    with pytest.raises(package.SceneError) as error:
        prepare_recipe(document)

    assert error.value.code == "SCENE_INTEGRITY_MISMATCH"
    assert error.value.effect == "not_started"
    assert not (workspace / "unstarted-real-sim").exists()


def test_unchanged_successful_ui_selection_does_not_start_duplicate_setup_jobs(exported_scene, tmp_path):
    from test_ui_restoration import qt

    workspace, project, destination, _ = exported_scene
    _bind_synthetic_configuration(workspace, project)
    row = execution_scenes(workspace)["scenes"][0]
    setup = real_sim_setup(workspace, project.root, destination / "scene.json", "mujoco")
    (tmp_path / "ui-selection.json").write_text(json.dumps({"workspace": str(workspace), "row": row, "setup": setup}))
    qt('''
import json
from pathlib import Path
import sys
from unittest.mock import patch
from PyQt6.QtWidgets import QApplication
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.real_sim_page import RealSimPage

app = QApplication([])
data = json.loads((Path(sys.argv[1]) / 'ui-selection.json').read_text())
calls = []
def record_start(self, operation, **arguments):
    calls.append(operation)

with patch.object(BackendJob, 'start', record_start):
    page = RealSimPage(sys.executable, [], Path(data['workspace']))
    page.stop_timers()
    try:
        page.scene_combo.blockSignals(True)
        page.scene_combo.addItem('Synthetic review', data['row'])
        page.scene_combo.blockSignals(False)
        calls.clear()
        page.load_selected()
        assert calls == ['session_real_setup']
        page.loaded({'ok': True, 'result': data['setup']})
        assert page.template == data['setup']['recipe']
        calls.clear()

        page.load_selected()
        page.load_selected()

        assert not calls, 'Unchanged successful selection started duplicate setup jobs: ' + repr(calls)
        assert page.template == data['setup']['recipe']
    finally:
        page.stop_timers()
        page.close()
        app.processEvents()
''', tmp_path)


def test_deleted_candidate_export_and_capture_are_isolated_by_real_catalogues(exported_scene):
    from shutil import rmtree
    from real2sim_builder.candidate import Candidate, catalog_candidates
    from real2sim_builder.capture import import_session
    from real2sim_builder.capture_archive import remove_captures
    from real2sim_builder.project import Project
    from robot_learning_workbench.recipe import prepare_recipe, read_recipe
    from robot_learning_workbench.scene_preparation import list_scenes
    from robot_learning_workbench.ui.pipeline_inputs import scenes
    from robot_learning_workbench.ui.session_operations import catalog
    from test_session_snapshots import snapshot
    from robot_learning_workbench.robot.calibration import JOINTS

    workspace, project, survivor, _ = exported_scene
    deleted = project.root / 'exports/review-draft'
    export_revision(project, destination=deleted, revision='to_delete', allow_unvalidated=True,
                    native_options={'initial_joint_rad': [0.] * 6})
    _bind_synthetic_configuration(workspace, project)
    recipe = real_sim_setup(workspace, project.root, deleted/'scene.json', 'mujoco')['recipe']
    recipe_path = workspace/'deleted-input.yaml'
    write(recipe_path, recipe)
    assert prepare_recipe(read_recipe(recipe_path)).scene.root == deleted

    broken_project = workspace/'scenes/broken'
    broken_project.mkdir()
    (broken_project/'project.yaml').write_text('broken: [')
    gone_project = Project.create(workspace/'scenes', 'Gone')
    rmtree(gone_project.root)

    captures = project.root/'input/captures'
    captures.mkdir()
    robot = workspace/'fixture.urdf'
    robot.write_text('<robot>' + ''.join(f'<joint name="{name}" type="revolute"/>' for name in JOINTS) + '</robot>')
    for name in ('gone','damaged','free'):
        folder=captures/name
        snapshot(folder,robot)
        import_session(project,folder)
    original = catalog(project.root)['snapshots']
    free = next(row for row in original if Path(row['path']).name=='free')
    candidate = Candidate.create(project,'auto_001',pending_capture_selection=True)
    write(candidate.root/'reconstruction.json',{'capture':free['path']})
    write(deleted/'provenance.json',{'capture':free['path']})

    # Deletion leaves the original Project and Evidence index entries in place.
    rmtree(candidate.root)
    rmtree(deleted)
    rmtree(captures/'gone')
    (captures/'damaged'/'capture_manifest.yaml').write_text('broken: [')
    metadata = read(project.root/'project.yaml')
    metadata['execution_packages'].insert(0,{'broken':'stale row'})
    write(project.root/'project.yaml',metadata)
    assert list(catalog_candidates(project))==[]
    assert [row['project'] for row in list_scenes(workspace)]==[str(project.root)]
    assert [row['scene'] for row in execution_scenes(workspace)['scenes']]==[str(survivor/'scene.json')]
    assert [row['scene'] for row in scenes(workspace)['scenes']]==[str(survivor/'scene.json')]
    details = catalog(project.root,workspace)
    assert details['snapshots']==[free]
    assert details['missing_snapshots']==[str(captures/'gone')]
    assert len(details['snapshot_errors'])==1
    assert 'damaged' in details['snapshot_errors'][0]
    removed=remove_captures(Project(project.root),[{'path':free['path'],'id':free['id']}])
    assert removed['count']==1 and not (captures/'free').exists()
    assert deleted.relative_to(project.root).as_posix() in {
        row.get('path') for row in read(project.root/'project.yaml')['execution_packages']}
    with pytest.raises(package.SceneError,match='missing|No such file') as error:
        prepare_recipe(read_recipe(recipe_path))
    assert error.value.code=='SCENE_REVISION_MISSING'


def test_real_sim_refreshes_existing_selector_after_external_package_removal(exported_scene):
    from test_ui_restoration import qt

    workspace, project, _, _=exported_scene
    config=_bind_synthetic_configuration(workspace,project)
    (config.parent/'effective_calibration.json').write_text('[')
    qt('''
import sys,time
from pathlib import Path
from shutil import rmtree
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from robot_learning_workbench.ui.real_sim_page import RealSimPage
root=Path(sys.argv[1])
app=QApplication([])
page=RealSimPage(sys.executable,root/'modules.yaml',root)
page.show()

def until(condition):
    deadline=time.monotonic()+12
    while not condition() and time.monotonic()<deadline:
        app.processEvents()
        QTest.qWait(20)
    assert condition(),page.capture_hint.text()

until(lambda: page.scene_combo.count()==1 and page.template is not None)
assert not page.selected_correction['available'] and page.selected_correction['reason']
scene=Path(page.scene_combo.currentData()['scene'])
rmtree(scene.parent)
until(lambda: page.scene_combo.count()==0)
assert page.template is None and not page.connect_button.isEnabled()
page.stop_timers();page.close()
''',workspace)


def test_refit_and_project_revision_catalogs_load_in_backend(exported_scene):
    from test_studio_ui_recovery import qt

    workspace, project, destination, identity = exported_scene
    write(workspace / 'ui-fixture.json', {'project':str(project.root),
          'source':str(destination/'scene.json'), 'revision':identity.revision})
    qt('''
from PyQt6.QtWidgets import QComboBox
from real2sim_builder.files import read
from real2sim_builder.project import Project
from real2sim_builder.ui_refit_inputs import RefitInputs
from robot_learning_workbench.ui.pipeline_settings import PipelineSettings
from robot_learning_workbench.ui.jobs import BackendJob
from robot_learning_workbench.ui.snapshot_table import SnapshotTable

def until(condition):
    for _ in range(500):
        if condition():break
        QTest.qWait(10)
    assert condition()

fixture = read(root/'ui-fixture.json')
table = SnapshotTable(paired=True)
table.insertColumn(table.columnCount())
refit = RefitInputs(Project(fixture['project'], read_only=True), fixture['source'], [], table,
                    catalog_job=BackendJob(backend))
refit.change_source()
assert refit.identity is None and refit.loading
until(lambda:not refit.loading)
assert refit.identity['revision']==fixture['revision']
assert refit.request()['refit_capture_ids']==[]

engine=QComboBox();engine.addItem('mujoco')
settings=PipelineSettings('annotation',backend,root,engine)
settings.refresh_project_revisions(Path(fixture['project']),select=True)
assert settings.revision.count()<=1
until(lambda:settings.editor.data()['inputs'].get('scene_revision')==fixture['revision'])
settings.close()
refit.close()
''', workspace)
