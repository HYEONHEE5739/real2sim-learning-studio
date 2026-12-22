"""Explicit Capture selection through real Qt/CLI/Pair readers; no device/model work."""
import copy
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from real2sim_builder import automation
from real2sim_builder.candidate import Candidate
from real2sim_builder.capture import load_session
from real2sim_builder.export import export_revision
from real2sim_builder.files import read, sha, write
from real2sim_builder.project import Project
from robot_learning_workbench.robot.calibration import JOINTS
from robot_learning_workbench.robot.capture import snapshot_state
from robot_learning_workbench.robot.snapshots import SnapshotStore
from test_builder_export import legacy_scene
from test_capture_sensor_contract import _robot, _rgb


def _snapshot(project, store, mapper, identifier, layout, identity, package, sequence, *, paired=True):
    stamp = 2_000_000_000 + sequence * 1_000_000_000
    raw = dict.fromkeys(JOINTS, 2000)
    specs = {name: entry['motor'] for name, entry in mapper.profile['joints'].items()}
    q = list(mapper.raw_to_observation(raw).values())
    interval = {'start': {'monotonic_ns': stamp - 1}, 'end': {'monotonic_ns': stamp}}
    history = [{'timestamp_ns': stamp - (6-i) * 100_000_000, 'q_measured': q,
                'raw': raw, 'feedback_interval': interval} for i in range(7)]
    packets = {name: {'read_start': {'monotonic_ns': stamp - 2_000_000},
                     'read_end': {'monotonic_ns': stamp - 1_000_000}, 'sequence': sequence}
               for name in ('side', 'wrist')}
    state = snapshot_state(SimpleNamespace(precision_mapper=mapper, motor_specs=specs,
                                          identity={'id': 'memory_only'}), history, packets,
                           {'stable': True, 'window_start_ns': stamp-600_000_000,
                            'window_end_ns': stamp})
    pending = store.prepare(identifier, state, {'real_side': _rgb(), 'real_wrist': _rgb()}, now_ns=stamp)
    # Explicitly author different synthetic layouts before committing the fixture.
    staging = Path(pending['staging'])
    manifest = read(staging/'capture_manifest.yaml')
    metadata = read(staging/'metadata.json')
    metadata['scene_state_id'] = layout
    write(staging/'metadata.json', metadata)
    manifest['snapshots'][0].update(scene_state_id=layout, metadata_sha256=sha(staging/'metadata.json'))
    write(staging/'capture_manifest.yaml', manifest)
    if not paired:
        return store.finish(pending)
    return store.finish(pending, rendered={
        'images': {'side': _rgb(), 'wrist': _rgb()},
        'measured_q_rad': pending['sample']['q_measured'],
        'applied_sim_joint_rad': [q+.01 for q in pending['sample']['q_measured']],
        'scene_identity': identity,
        'source_scene': {'package_path': str(package), 'identity': identity,
                         'authored_scene_sha256': sha(package/'authored_scene.json')},
        'engine': 'synthetic', 'sim_timestamp': {'monotonic_ns': stamp},
        'sim_cameras': {}, 'joint_mapping': mapper.metadata(),
    })


def _fixture(tmp_path, *, second_source=False, same_layout=False, source_robot=False, raw_second=False):
    model, mapper = _robot(tmp_path)
    project = Project.create(tmp_path/'projects', 'explicit refit selection')
    source=legacy_scene()
    if source_robot:
        from real2sim_builder.scene import value
        owned=project.root/'input/model.urdf';owned.write_bytes(model.read_bytes())
        source['frames']['robot_base']={'parent':'world','transform':value(np.eye(4).tolist(),'calibrated')}
        source['robot_model']={'format':'urdf','path':'input/model.urdf','model_sha256':sha(owned),
            'joint_names':list(JOINTS),'mapping':mapper.metadata(),'mapping_verified':False}
    project.save_scene(source)
    write(project.root/'working/validation/report.json', {'passed': False, 'input_signature': project.signature()})
    first = project.root/'exports/first'
    identity = asdict(export_revision(project, destination=first, allow_unvalidated=True))
    second = first
    other_identity = identity
    if second_source:
        second = project.root/'exports/second'
        scene = project.scene
        scene['objects'][1]['color']['value'] = [.1, .6, .3]
        project.save_scene(scene)
        write(project.root/'working/validation/report.json', {'passed': False, 'input_signature': project.signature()})
        other_identity = asdict(export_revision(project, destination=second, allow_unvalidated=True))
        assert other_identity != identity
    store = SnapshotStore(project, session_id='recorded_session', model=model, mapping=mapper.metadata())
    a = _snapshot(project, store, mapper, 'capture_a', 'layout_a', identity, first, 1)
    b = _snapshot(project, store, mapper, 'capture_b', 'layout_a' if same_layout else 'layout_b', other_identity, second, 2, paired=not raw_second)
    assert a['id'] == load_session(Path(a['path']))[1][0]['id'] == 'capture_a'
    assert b['id'] == load_session(Path(b['path']))[1][0]['id'] == 'capture_b'
    images = project.evidence['images']
    assert {row['snapshot_id'] for row in images} == {'capture_a', 'capture_b'}
    return project, first, identity, [a, b]


def _immutable(project):
    folders = [project.root/'input', project.root/'exports']
    rows = {p.relative_to(project.root).as_posix(): sha(p)
            for folder in folders for p in folder.rglob('*') if p.is_file()}
    current = project.root/'working/current_scene.yaml'
    rows[current.relative_to(project.root).as_posix()] = sha(current)
    return rows


def _agent(project, **options):
    config=options['config']
    # Keep actual Pair source resolution and Candidate publication; replace only
    # sensor render/optimization beyond the selection boundary.
    return {'pipeline': 'codex-workspace/1', 'status': 'DRAFT_READY', 'physical_verified': False, 'needs': [],
            'selected_layout': config['scene_state_id'], 'selected_images': config['image_ids']}


@pytest.mark.parametrize('selection,layout', [('capture_a', 'layout_a'), ('capture_b', 'layout_b')])
def test_explicit_capture_selects_its_layout_through_actual_backend(tmp_path, monkeypatch, selection, layout):
    project, _, identity, _ = _fixture(tmp_path)
    before = _immutable(project)
    monkeypatch.setattr(automation, 'run_scene_agent', _agent)
    result = automation.refit_pairs(project, candidate='chosen', scene_state=layout, config={
        'refit_capture_ids': [selection], 'refit_source_identity': identity,
        'numeric_refinement': {'enabled': True}})
    assert result['status'] == 'DRAFT_READY', result
    assert result['selected_layout'] == layout
    assert len(result['selected_images']) == 2
    assert all(selection in key for key in result['selected_images'])
    assert Candidate(project, 'chosen').scene['reconstruction_state']['id'] == layout
    assert _immutable(project) == before


@pytest.mark.parametrize('bad', ['mixed_layout', 'unknown_id', 'partial_unknown', 'wrong_layout', 'missing_layout', 'missing_snapshot', 'mixed_source'])
def test_backend_never_silently_drops_an_explicit_capture_selection(tmp_path, monkeypatch, bad):
    project, _, identity, _ = _fixture(tmp_path, second_source=bad == 'mixed_source', same_layout=bad == 'mixed_source')
    selected = ['capture_a']
    if bad in ('mixed_layout', 'mixed_source'):
        selected.append('capture_b')
    elif bad == 'unknown_id':
        selected = ['absent_capture']
    elif bad == 'partial_unknown':
        selected.append('absent_capture')
    elif bad in ('missing_layout', 'missing_snapshot'):
        evidence = project.evidence
        for image in evidence['images']:
            if image.get('snapshot_id') == 'capture_a':
                image.pop('scene_state_id' if bad == 'missing_layout' else 'snapshot_id')
        write(project.root/'input/evidence.yaml', evidence)
    before = _immutable(project)
    calls = []
    monkeypatch.setattr(automation, 'run_scene_agent', lambda *args,**kw: calls.append(kw) or _agent(*args,**kw))
    result = automation.refit_pairs(project, candidate='refused',
        scene_state='layout_b' if bad == 'wrong_layout' else 'layout_a', config={
            'refit_capture_ids': selected, 'refit_source_identity': identity,
            'numeric_refinement': {'enabled': True}})
    partial = bad in ('partial_unknown', 'mixed_source', 'mixed_layout')
    assert result['status'] == ('DRAFT_READY' if partial else 'NEEDS_MORE_DATA'), result
    assert result['needs']
    if partial:
        assert len(calls) == 1
        assert all('capture_a' in key for key in result['selected_images'])
        assert ('capture_b' if bad != 'partial_unknown' else 'absent_capture') in result['needs'][0]
    else:
        assert result.get('code'), result
        assert not calls
        assert not (project.root/'scratch/agent/refused').exists()
    assert _immutable(project) == before


def test_pair_sha_guard_and_legacy_archived_identity_are_kept(tmp_path, monkeypatch):
    project, _, identity, _ = _fixture(tmp_path)
    evidence = project.evidence
    for image in evidence['images']:
        if image['snapshot_id'] == 'capture_a':
            # Historical imports can resolve identity from the verified Pair file.
            image.pop('runtime_baseline_ref',None)  # This fixture explicitly represents the legacy inline format.
            image['runtime_baseline'].pop('scene_identity')
    write(project.root/'input/evidence.yaml', evidence)
    monkeypatch.setattr(automation, 'run_scene_agent', _agent)
    config = {'refit_capture_ids': ['capture_a'], 'refit_source_identity': identity,
              'numeric_refinement': {'enabled': True}}
    first = automation.refit_pairs(project, candidate='legacy', scene_state='layout_a', config=config)
    assert first['status'] == 'DRAFT_READY', first
    image = next(row for row in project.evidence['images'] if row['snapshot_id'] == 'capture_a')
    pair = project.root/image['runtime_baseline']['pair_path']
    pair.write_bytes(pair.read_bytes()+b'\n')
    second = automation.refit_pairs(project, candidate='tampered', scene_state='layout_a', config=config)
    assert second['status'] == 'NEEDS_MORE_DATA' and second['code'] == 'PAIR_SOURCE_MISMATCH'
    assert not (project.root/'scratch/agent/tampered').exists()


def test_referenced_pair_corruption_keeps_the_existing_backend_needs_contract(tmp_path):
    project,_,identity,_=_fixture(tmp_path)
    image=project.evidence['images'][0];pair=project.root/image['runtime_baseline']['pair_path']
    pair.write_bytes(pair.read_bytes()+b'\n')
    result=automation.refit_pairs(project,candidate='tampered_ref',scene_state='layout_a',config={
        'refit_capture_ids':['capture_a'],'refit_source_identity':identity,'numeric_refinement':{'enabled':True}})
    assert result['status']=='NEEDS_MORE_DATA'and result['code']=='PAIR_SOURCE_MISMATCH'
    assert not(project.root/'scratch/agent/tampered_ref').exists()


@pytest.mark.parametrize('bad', ['none', 'package_sha', 'model_sha', 'mapping_sha', 'joint_order'])
def test_selection_keeps_real_source_package_and_robot_identity_guards(tmp_path, monkeypatch, bad):
    project, package, identity, _ = _fixture(tmp_path, source_robot=True)
    if bad == 'package_sha':
        (package/'manifest.json').write_bytes((package/'manifest.json').read_bytes()+b'\n')
    elif bad != 'none':
        evidence=project.evidence
        for image in evidence['images']:
            if image['snapshot_id']!='capture_a':continue
            if bad=='model_sha':image['robot_model_sha256']='0'*64
            elif bad=='mapping_sha':image['mapping_sha256']='0'*64
            else:image['joint_names']=list(reversed(image['joint_names']))
        write(project.root/'input/evidence.yaml',evidence)
    before=_immutable(project);calls=[]
    monkeypatch.setattr(automation,'run_scene_agent',lambda *args,**kw:calls.append(kw)or _agent(*args,**kw))
    result=automation.refit_pairs(project,candidate='identity',scene_state='layout_a',config={
        'refit_capture_ids':['capture_a'],'refit_source_identity':identity,'numeric_refinement':{'enabled':True}})
    assert result['status']==('DRAFT_READY'if bad=='none'else'NEEDS_MORE_DATA'),result
    assert bool(calls)==(bad=='none')
    assert (project.root/'scratch/agent/identity/candidate.json').exists()==(bad=='none')
    assert _immutable(project)==before


@pytest.mark.parametrize('bad', ['empty_selection', 'wrong_candidate_layout', 'wrong_candidate_source'])
def test_bad_selection_cannot_rewrite_an_existing_candidate_or_its_report(tmp_path, monkeypatch, bad):
    project, _, identity, _ = _fixture(tmp_path, second_source=bad=='wrong_candidate_source')
    monkeypatch.setattr(automation,'run_scene_agent',_agent)
    config={'refit_capture_ids':['capture_a'],'refit_source_identity':identity,'numeric_refinement':{'enabled':True}}
    first=automation.refit_pairs(project,candidate='existing',scene_state='layout_a',config=config)
    assert first['status']=='DRAFT_READY'
    candidate=Candidate(project,'existing')
    frozen={p.relative_to(candidate.root).as_posix():sha(p)for p in candidate.root.rglob('*')if p.is_file()}
    before=_immutable(project)
    if bad=='empty_selection':config['refit_capture_ids']=[];layout='layout_a'
    else:
        config['refit_capture_ids']=['capture_b'];layout='layout_b'
        if bad=='wrong_candidate_source':
            from scene_contract.package import load_scene
            config['refit_source_identity']=asdict(load_scene(project.root/'exports/second/scene.json').identity)
    result=automation.refit_pairs(project,candidate='existing',scene_state=layout,config=config)
    assert result['status']=='NEEDS_MORE_DATA',result
    assert {p.relative_to(candidate.root).as_posix():sha(p)for p in candidate.root.rglob('*')if p.is_file()}==frozen
    assert _immutable(project)==before


def _gui_probe(tmp_path, mode):
    code = '''
import sys
from pathlib import Path
# Existing Qt package only; preserve the backend environment's NumPy/native ABI.
sys.path.append(str(Path('workbench_runs/runtime/qt/lib/python3.11/site-packages').absolute()))
from test_refit_capture_selection import gui_probe
gui_probe(Path(sys.argv[1]), sys.argv[2])
'''
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', XDG_CONFIG_HOME=str(tmp_path/'qt-settings'))
    env['PYTHONPATH'] = os.pathsep.join([str(Path(__file__).parent.absolute()), env.get('PYTHONPATH', '')])
    result = subprocess.run([sys.executable, '-B', '-c', code, str(tmp_path), mode],
                            env=env, capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout+result.stderr


@pytest.mark.parametrize('mode', ['page_a', 'page_b', 'reuse_a', 'new_layout', 'new_source', 'no_ids', 'mixed_layout', 'mixed_source', 'missing_id', 'missing_metadata'])
def test_real_qt_selection_candidate_reuse_and_cli_backend_contract(tmp_path, mode):
    _gui_probe(tmp_path, mode)


def gui_probe(tmp_path, mode):
    from PyQt6.QtWidgets import QApplication
    from real2sim_builder import ui_reconstruction as ui, cli
    from real2sim_builder.ui_refit_inputs import RefitInputs
    from robot_learning_workbench.ui.jobs import BackendJob
    from robot_learning_workbench.ui.snapshot_table import SnapshotTable
    app = QApplication([])
    project, package, identity, rows = _fixture(tmp_path,
        second_source=mode in ('mixed_source', 'new_source'), same_layout=mode == 'mixed_source')
    before = _immutable(project)
    original_dialog = ui.ReconstructionDialog
    seen = []
    ui.ReconstructionDialog.refresh_account = lambda self: None
    if mode in ('page_a', 'page_b'):
        chosen = 0 if mode == 'page_a' else 1
        class ProbeDialog(original_dialog):
            def refresh_account(self):
                self.account_result({'snapshot': {'version': 'fixture', 'logged_in': True,
                    'account': {}, 'usage': [], 'models': [{'model': 'fixture',
                        'defaultReasoningEffort': 'medium',
                        'supportedReasoningEfforts': [{'reasoningEffort': 'medium'}]}]}}, self.generation)
            def exec(self):
                self.timer.stop()
                self.model.setCurrentText('fixture')
                self.start.click()  # actual Qt signal -> run -> launch -> config
                assert seen, self.summary.toPlainText()
                return 0
            def start_cli(self, args):
                # Process transport boundary only; real CLI dispatch/backend below.
                path = Path(args[args.index('--config')+1])
                seen.append({'args':args, 'config':read(path)})
                assert cli.main(args) == 0
        ui.ReconstructionDialog = ProbeDialog
        with patch.object(automation, 'run_scene_agent', _agent):
            # The Builder's still-photo refit tool owns this selection contract.
            from PyQt6.QtCore import Qt
            from PyQt6.QtTest import QTest
            table = SnapshotTable(paired=True, python=sys.executable)
            table.insertColumn(table.columnCount())
            for row in rows:
                table.append(row)
            inputs = RefitInputs(project, str(package/'scene.json'), [], table,
                                 catalog_job=BackendJob(sys.executable))
            errors = []
            inputs.catalog_ready.connect(errors.append)
            inputs.change_source()
            for _ in range(500):
                if not inputs.loading:
                    break
                QTest.qWait(10)
            assert inputs.defaults, errors
            for key, checkbox in inputs.defaults.items():
                checkbox.setCheckState(Qt.CheckState.Checked if key == rows[chosen]['id'] else Qt.CheckState.Unchecked)
            dialog = ui.ReconstructionDialog(project.root, sys.executable, refit=True,
                source_scene=inputs.source.currentData(), refit_request=inputs.request(), engine='mujoco')
            dialog.exec()
            dialog.deleteLater()
            assert seen, errors
            config = seen[0]['config']
            expected = rows[chosen]['id']
            assert config['refit_capture_ids'] == [expected], config
            assert config['scene_state_id'] == ('layout_a' if chosen == 0 else 'layout_b'), config
            report = read(project.root/'scratch/agent'/config['candidate']/'reconstruction.json')
            assert report['status'] == 'DRAFT_READY', report
            assert len(report['selected_images']) == 2
            assert all(expected in key for key in report['selected_images'])
            inputs.close()
            table.close()
        # The user's explicit Reconstruction Memo is the page's normal write.
        assert _immutable(project) == before
        return
    selected = ['capture_a']
    if mode == 'no_ids':
        selected = []
    elif mode in ('mixed_layout', 'mixed_source'):
        selected.append('capture_b')
    elif mode == 'missing_id':
        selected.append('not_recorded')
    elif mode == 'missing_metadata':
        evidence = project.evidence
        for image in evidence['images']:
            if image.get('snapshot_id') == 'capture_a':
                image.pop('scene_state_id')
        write(project.root/'input/evidence.yaml', evidence)
    if mode in ('no_ids', 'mixed_layout', 'mixed_source', 'missing_id', 'missing_metadata'):
        before = _immutable(project)
        rejected = False
        try:
            dialog = original_dialog(project.root, sys.executable, refit=True,
                                     source_scene=package/'scene.json', capture_ids=selected)
            try:
                config = dialog.configuration()
                assert config['refit_capture_ids'] == selected
                if mode in ('mixed_source', 'missing_id'):
                    assert dialog._refit_selection()['capture_ids'] == ['capture_a']
            finally:
                dialog.close()
        except ValueError:
            rejected = True
        assert rejected == (mode not in ('mixed_source', 'missing_id'))
        assert _immutable(project) == before
        assert not list((project.root/'scratch/agent').glob('*/candidate.json'))
        return
    # Build a real source-bound Candidate through the Backend, then exercise
    # Dialog's matching source/layout reuse decision while newer B exists.
    with patch.object(automation, 'run_scene_agent', _agent):
        report = automation.refit_pairs(project, candidate='existing_a', scene_state='layout_a', config={
            'refit_capture_ids':['capture_a'], 'refit_source_identity':identity,
            'numeric_refinement':{'enabled':True}})
    assert report['status'] == 'DRAFT_READY', report
    project.update(candidate='existing_a')
    candidate_before = (project.root/'scratch/agent/existing_a/candidate_scene.yaml').read_bytes()
    selected = ['capture_a'] if mode == 'reuse_a' else ['capture_b']
    chosen_package = package if mode != 'new_source' else project.root/'exports/second'
    dialog = original_dialog(project.root, sys.executable, refit=True,
                             source_scene=chosen_package/'scene.json', capture_ids=selected)
    assert (dialog.candidate_name == 'existing_a') is (mode == 'reuse_a')
    assert dialog.configuration()['scene_state_id'] == ('layout_a' if mode == 'reuse_a' else 'layout_b')
    assert (project.root/'scratch/agent/existing_a/candidate_scene.yaml').read_bytes() == candidate_before
    assert _immutable(project) == before
    dialog.close()



def test_refit_binding_reorders_named_radians_only_for_the_pinned_rig():
    names = list(JOINTS)
    target = list(reversed(names))
    image = {'joint_names': names, 'q_measured': [float(i) for i in range(len(names))],
             'joint_units': ['rad']*len(names), 'robot_model_sha256': 'source', 'mapping_sha256': 'mapping'}
    scene = {'robot_rig': {'rig_sha256':'rig'}, 'robot_model': {
        'joint_names':target, 'model_sha256':'target', 'source_robot_sha256':'source',
        'mapping':{'sha256':'mapping'}, 'capture_kinematics':{
            'status':'KINEMATICS_COMPATIBLE', 'rig_sha256':'rig', 'source_model_sha256':'source',
            'target_model_sha256':'target', 'mapping_sha256':'mapping',
            'source_joint_names':names, 'target_joint_names':target}}}
    original = copy.deepcopy(image)
    aligned = automation._bound_refit_observation(scene, image)
    assert aligned['joint_names'] == target and aligned['q_measured'] == list(reversed(image['q_measured']))
    assert image == original
    with pytest.raises(ValueError, match='verified named-radian Rig binding'):
        automation._bound_refit_observation(scene, {**image, 'mapping_sha256':'other'})
    scene['robot_rig']['rig_sha256'] = 'other'
    with pytest.raises(ValueError, match='invalid Capture Rig binding'):
        automation._bound_refit_observation(scene, image)


def test_refit_package_keeps_comparison_and_memo_separate_from_training(tmp_path, monkeypatch):
    project, _, identity, _ = _fixture(tmp_path, same_layout=True)
    before = _immutable(project)

    def check_inputs(project, **options):
        candidate = Candidate(project, options['candidate'])
        state = candidate.scene['reconstruction_state']
        assert len(state['alignment_image_ids']) == len(state['alignment_validation_image_ids']) == 2
        assert all('capture_a' in name for name in state['alignment_image_ids'])
        assert all('capture_b' in name for name in state['alignment_validation_image_ids'])
        memo = read(candidate.root/'reconstruction_memo.json')
        assert memo['source_identity'] == identity and memo['text'] == 'Refine the red block pose'
        return _agent(project, **options)

    monkeypatch.setattr(automation, 'run_scene_agent', check_inputs)
    result = automation.refit_pairs(project, candidate='split', scene_state='layout_a', config={
        'refit_capture_ids': ['capture_a', 'capture_b'], 'validation_capture_ids': ['capture_b'],
        'refit_source_identity': identity, 'refit_memo': 'Refine the red block pose'})
    assert result['status'] == 'DRAFT_READY', result
    assert _immutable(project) == before
    assert not (project.root/'working/reconstruction_memo.json').exists()


def test_refit_uses_sealed_raw_without_pair_and_isolates_a_corrupt_pair(tmp_path, monkeypatch):
    project, _, identity, _ = _fixture(tmp_path, source_robot=True, same_layout=True, raw_second=True)
    indexed = project.evidence['images']
    paired = next(row for row in indexed if row['snapshot_id'] == 'capture_a')
    pair = project.root/paired['runtime_baseline']['pair_path']
    pair.write_bytes(pair.read_bytes()+b'\n')
    before = _immutable(project)
    calls = []
    monkeypatch.setattr(automation,'run_scene_agent',lambda *a,**kw: calls.append(kw) or _agent(*a,**kw))
    result = automation.refit_pairs(project,candidate='fresh',scene_state='layout_a',config={
        'refit_capture_ids':['capture_a','capture_b'], 'refit_source_identity':identity,
    })
    assert result['status'] == 'DRAFT_READY', result
    assert result['needs'] and 'capture_a' in result['needs'][0]
    config = calls[0]['config']
    assert set(config['fresh_render_image_ids']) == set(config['image_ids'])
    assert all('capture_b' in key for key in config['image_ids'])
    assert _immutable(project) == before


def test_same_revision_for_two_captures_verifies_one_package(tmp_path, monkeypatch):
    from real2sim_builder import export

    project, package, identity, _ = _fixture(tmp_path, same_layout=True)
    original = export.verify_package
    calls = []

    def measured(path):
        calls.append(path.resolve())
        return original(path)

    monkeypatch.setattr(export, 'verify_package', measured)
    selected = automation.select_refit_pairs(
        project, capture_ids=['capture_a', 'capture_b'], scene_state='layout_a', source_identity=identity)
    assert selected['capture_ids'] == ['capture_a', 'capture_b']
    assert len(selected['images']) == 4
    assert calls == [package.resolve()]


@pytest.mark.parametrize('warnings,eligible', [
    (['blur_or_textureless_image'], True),
    (['blur_or_textureless_image', 'capture_quality_not_static'], False),
])
def test_archived_pair_blur_is_read_only_advisory(tmp_path, warnings, eligible):
    project, _, _, _ = _fixture(tmp_path)
    from real2sim_builder.capture import load_snapshots

    first = project.evidence['images'][0]
    pair_path = project.root/first['runtime_baseline']['pair_path']
    pair = read(pair_path)
    pair['quality'] = {'eligible':False,'warnings':warnings}
    write(pair_path,pair)
    manifest_path = pair_path.with_name('pair-manifest.json')
    manifest = read(manifest_path)
    manifest['files']['pair.json'] = sha(pair_path)
    write(manifest_path,manifest)
    before = _immutable(project)
    _, (sample,), _ = load_snapshots((project.root/first['capture_manifest']).parent,
                                     scene_state=first['scene_state_id'],snapshot_ids={first['snapshot_id']})
    assert sample['quality']['eligible_for_calibration'] is eligible
    assert bool(sample['quality'].get('legacy_blur_rechecked')) is eligible
    assert _immutable(project) == before


def test_refit_empty_memo_does_not_inherit_an_older_memo(tmp_path, monkeypatch):
    from hashlib import sha256

    project, _, identity, _ = _fixture(tmp_path, same_layout=True)
    prior = 'Earlier note'
    memo = project.root/'working/reconstruction_memo.json'
    write(memo, {'text': prior, 'sha256': sha256(prior.encode()).hexdigest(), 'source_identity': identity})

    def check_inputs(project, **options):
        owner = Candidate(project, options['candidate'])
        assert not (owner.root/'reconstruction_memo.json').exists()
        assert 'reconstruction_memo' not in options['config']
        return _agent(project, **options)

    monkeypatch.setattr(automation, 'run_scene_agent', check_inputs)
    result = automation.refit_pairs(project, candidate='no_memo', scene_state='layout_a', config={
        'refit_capture_ids': ['capture_a'], 'refit_source_identity': identity, 'refit_memo': ''})
    assert result['status'] == 'DRAFT_READY'
    assert read(memo)['text'] == prior
