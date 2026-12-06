import os
from pathlib import Path
import shutil

from PIL import Image
import pytest

from real2sim_builder import cli
from real2sim_builder.candidate import exclusive, project_busy
from real2sim_builder.evidence import import_metadata
from real2sim_builder.files import read, relocated_export_path, sha, write
from real2sim_builder.project import Project, clone_project
from real2sim_builder.scene import empty


def test_invalid_metadata_mask_preserves_current_scene_and_evidence(tmp_path):
    project = Project.create(tmp_path / 'scenes', 'Metadata')
    scene_path = project.root / 'working/current_scene.yaml'
    evidence_path = project.root / 'input/evidence.yaml'
    project.save_scene(empty('Metadata'))
    before = (scene_path.read_bytes(), evidence_path.read_bytes())
    Image.new('L', (4, 4)).save(tmp_path / 'mask.png')
    inputs = tmp_path / 'measured.yaml'
    write(inputs, {'units': 'm', 'objects': [{'id': 'block', 'dimensions': [.02, .03, .04]}],
                   'masks': [{'path': 'mask.png', 'image': 'missing.png', 'object': 'block'}]})

    with pytest.raises(ValueError, match='Mask image must identify one imported frame'):
        import_metadata(project, inputs)

    assert (scene_path.read_bytes(), evidence_path.read_bytes()) == before


def test_metadata_preserves_raw_sdk_image_index_rows(tmp_path):
    project = Project.create(tmp_path / 'scenes', 'Metadata')
    path = project.root / 'input/observations/session/snapshot/side.png'
    path.parent.mkdir(parents=True)
    Image.new('RGB', (4, 4)).save(path)
    row = {'role': 'scene_photo', 'camera': 'side', 'path': path.relative_to(project.root).as_posix(),
           'sha256': sha(path), 'split': 'train'}
    evidence_path = project.root / 'input/evidence.yaml'
    write(evidence_path, {**read(evidence_path), 'images': [row]})
    assert project.evidence['images'][0]['role'] == 'sdk_reference'
    measurements = tmp_path / 'measured.yaml'
    write(measurements, {'units': 'm', 'objects': [{'id': 'block', 'dimensions': [.02, .03, .04]}]})

    import_metadata(project, measurements)

    assert read(evidence_path)['images'] == [row]
    assert project.scene['objects'][0]['dimensions']['provenance'] == 'measured'


def test_metadata_restores_prior_scene_if_evidence_cannot_be_published(tmp_path, monkeypatch):
    project = Project.create(tmp_path / 'scenes', 'Metadata')
    project.save_scene(empty('Metadata'))
    scene_path = project.root / 'working/current_scene.yaml'
    evidence_path = project.root / 'input/evidence.yaml'
    before = (scene_path.read_bytes(), evidence_path.read_bytes())
    inputs = tmp_path / 'measured.yaml'
    write(inputs, {'units': 'm', 'objects': [{'id': 'block', 'dimensions': [.02, .03, .04]}]})
    replace = os.replace

    def reject_evidence(source, destination):
        if Path(destination) == evidence_path:
            raise OSError('Injected evidence publication failure')
        return replace(source, destination)

    monkeypatch.setattr(os, 'replace', reject_evidence)
    with pytest.raises(OSError, match='Injected evidence publication failure'):
        import_metadata(project, inputs)

    assert (scene_path.read_bytes(), evidence_path.read_bytes()) == before


def test_cli_locks_project_while_adding_evidence(tmp_path, monkeypatch):
    from real2sim_builder import project as project_api

    project = Project.create(tmp_path / 'scenes', 'Metadata')
    measurements = tmp_path / 'measured.yaml'
    write(measurements, {'units': 'm'})
    original = project_api.import_metadata

    def import_locked(owner, path, kind):
        assert project_busy(owner)
        return original(owner, path, kind)

    monkeypatch.setattr(project_api, 'import_metadata', import_locked)
    assert cli.main(['add', str(project.root), str(measurements), '--kind', 'measurements']) == 0
    assert not project_busy(project)


def test_clone_holds_source_lock_during_copy_without_mutating_source(tmp_path, monkeypatch):
    source = Project.create(tmp_path / 'scenes', 'Original')
    source.save_scene(empty('Original'))
    marker = source.root / 'working/owner.json'
    marker.unlink()
    original_copytree = shutil.copytree

    def copytree(origin, target, *args, **kwargs):
        if origin == source.root:
            assert not (source.root / 'working/run.lock').exists()
            with pytest.raises(RuntimeError, match='busy'):
                with exclusive(source):
                    pytest.fail('A writer may not acquire the source during the clone')
        return original_copytree(origin, target, *args, **kwargs)

    monkeypatch.setattr(shutil, 'copytree', copytree)
    cloned = clone_project(source.root, tmp_path / 'clones' / 'copied')

    assert cloned.scene == source.scene
    assert not project_busy(source)
    assert not marker.exists()


def test_relocated_export_requires_a_directory_name_for_revision(tmp_path):
    project = Project.create(tmp_path / 'scenes', 'Revision')
    manifest = project.root / 'manifest.json'
    manifest.write_text('{}')
    former = 'scratch/agent/auto_001/exports/review'
    project_path = project.root / 'project.yaml'
    write(project_path, {**read(project_path), 'execution_packages': [{
        'previous_path': former, 'path': 'exports/..', 'revision': '..', 'manifest_sha256': sha(manifest),
    }]})

    with pytest.raises(ValueError, match='Relocated Scene Package'):
        relocated_export_path(project.root / former / 'project.yaml')
