from pathlib import Path


def test_copy_never_returns_another_writers_temporary_file(tmp_path):
    from scene_contract.naming import copy_named

    source = tmp_path / 'image.jpg'
    source.write_bytes(b'photo')
    store = tmp_path / 'store'
    store.mkdir()
    pending = store / '.copy-pretend-writer'
    pending.write_bytes(source.read_bytes())
    published = copy_named(source, store)
    pending.unlink()
    assert published.name == source.name
    assert published.read_bytes() == b'photo'


def test_copy_skips_an_entry_vanishing_during_digest(tmp_path, monkeypatch):
    from scene_contract.naming import copy_named

    source = tmp_path / 'image.jpg'
    source.write_bytes(b'photo')
    store = tmp_path / 'store'
    store.mkdir()
    previous = store / 'previous.jpg'
    previous.write_bytes(source.read_bytes())
    original_open = Path.open

    def open_after_concurrent_cleanup(path, *args, **kwargs):
        if path == previous:
            previous.unlink()
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', open_after_concurrent_cleanup)
    assert copy_named(source, store).read_bytes() == b'photo'


def test_numbered_path_retains_dots_and_checks_legacy_paths(tmp_path, monkeypatch):
    from scene_contract.naming import numbered_path

    for name in ('v1', 'v1.0_001.yaml', 'v1.0_002', 'v1.0_003.json'):
        (tmp_path / name).touch()
    check = Path.exists
    attempts = 0

    def bounded_check(path):
        nonlocal attempts
        if path.parent == tmp_path:
            attempts += 1
            assert attempts <= 20, 'same dotted prefix still being tested'
        return check(path)

    monkeypatch.setattr(Path, 'exists', bounded_check)
    assert numbered_path(tmp_path, 'v1.0', suffix='.json').name == 'v1.0_004.json'
    assert numbered_path(tmp_path, 'v1.0').name == 'v1.0_003'


def test_readable_collisions_and_content_deduplication(tmp_path):
    from scene_contract.naming import reserve_directory,copy_named
    assert reserve_directory(tmp_path,'Auto Version').name=='auto-version'
    assert reserve_directory(tmp_path,'Auto Version').name=='auto-version-2'
    first=tmp_path/'source1';second=tmp_path/'source2';first.mkdir();second.mkdir()
    (first/'scene_img1.jpg').write_bytes(b'original');(second/'scene_img1.jpg').write_bytes(b'different')
    store=tmp_path/'photos'
    assert copy_named(first/'scene_img1.jpg',store).name=='scene_img1.jpg'
    assert copy_named(first/'scene_img1.jpg',store).name=='scene_img1.jpg'
    assert copy_named(second/'scene_img1.jpg',store).name=='scene_img1_2.jpg'
    assert (store/'scene_img1.jpg').read_bytes()==b'original'


def test_new_projects_have_readable_folders_and_independent_identity(tmp_path):
    from real2sim_builder.project import Project
    import pytest
    import shutil
    a = Project.create(tmp_path, 'Auto Version')
    assert a.root.name == 'auto-version'
    assert {p.name for p in a.root.iterdir()} == {'input', 'working', 'project.yaml'}
    assert Project(a.root).info == a.info
    with pytest.raises(FileExistsError, match='이미 있는 이름입니다'):
        Project.create(tmp_path, 'Auto Version')
    shutil.rmtree(a.root)
    a.root.mkdir()
    with pytest.raises(FileExistsError):
        Project.create(tmp_path, 'auto-version')
    a.root.rmdir()
    a.root.touch()
    with pytest.raises(FileExistsError):
        Project.create(tmp_path, 'Auto Version')
    a.root.unlink()
    assert not (tmp_path/'auto-version-2').exists()
    b = Project.create(tmp_path, 'Auto Version')
    assert b.root == a.root
    assert a.info['id']!=b.info['id']and a.info['id']!=a.root.name
