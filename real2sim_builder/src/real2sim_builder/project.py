"""Builder Project lifecycle and public authoring API; role modules own algorithms."""
from pathlib import Path
import hashlib
import fcntl
import json
import os
import re
import shutil
from tempfile import TemporaryDirectory
import time
import uuid
from .scene import (
    WORKFLOW_SCHEMA,
    GEOMETRY_CONSTRAINT_SCHEMA,
    value,
    transform,
    empty,
    checked_value,
    cameras_audited,
    camera_calibration_signature,
    identifier,
    local_path,
    validate,
    frame_world,
    world_pose,
    uncertainties,
    validate_workflow,
    geometry_constraint_metrics,
    validate_geometry_constraints,
    validate_horizontal_layout,
    SCHEMA,
    SOURCES,
    ROLES,
)
from .files import read, write, sha, path_missing
from .evidence import (
    copy_input,
    add_image,
    add_video,
    extract_videos,
    asset_importer,
    import_scene,
    import_metadata,
    import_robot,
    import_reference,
    save_scene_memo,
    scene_memo,
    PROVENANCE,
)
from .capture import (
    mapping_contract,
    load_session,
    align,
    _import_session,
    observation_scene,
    import_session,
    validate_joint_units,
    validate_model_files,
    legacy_static_reasons,
    load_snapshots,
    import_snapshots,
    import_paired,
    CAPTURE_SCHEMA,
)
from .editing import preserve, check_scope, apply, PROTECTED
from .cameras import render_pose, blender_intrinsics, OPTICAL_TO_RENDER, CLIP, CONVENTIONS
from .candidate import exclusive, Candidate, rollback, restore_report, nonregression


STAGES = ['ANALYZE', 'CAMERA & SCALE', 'GEOMETRY', 'VISUAL', 'PHYSICS', 'VALIDATION', 'EXPORT']


STATUSES = {'DRAFT', 'RUNNING', 'PAUSED', 'STOPPED', 'ACCEPTED', 'NEEDS_MORE_DATA', 'FAILED', 'PARTIAL_DRAFT', 'DRAFT_READY', 'WAITING_FOR_CODEX', 'WAITING_FOR_CODEX_ANALYSIS', 'WAITING_FOR_CODEX_SCENE'}


class Project:

    def __init__(self, root, *, read_only=None):
        self.root = Path(root).resolve()
        from scene_contract.naming import check_storage_available
        check_storage_available(self.root.parent.parent)
        self.info = read(self.root / 'project.yaml')
        if not isinstance(self.info, dict) or self.info.get('schema') != 'real2sim.project/1':
            raise ValueError('Expected an existing real2sim.project/1 project')
        marker = self.root / 'working/owner.json'
        owned = marker.is_file() and read(marker) == {'schema':'real2sim.builder-owner/1','project_id':self.info['id']}
        if read_only is False and not owned:
            raise PermissionError('Unmarked source projects are read-only; clone_project into a new workspace first')
        self.read_only = not owned if read_only is None else bool(read_only)

    def require_writable(self):
        if self.read_only:
            raise PermissionError('Project is open for read-only inspection; create an isolated copy before editing')

    @classmethod
    def create(cls, projects, name):
        if not name.strip():
            raise ValueError('Scene name required')
        from scene_contract.naming import reserve_directory
        root=reserve_directory(projects,name)
        project_id='project_'+uuid.uuid4().hex
        for child in ('input', 'input/assets', 'working', 'scratch', 'exports'):
            (root / child).mkdir()
        write(root / 'project.yaml', {'schema': 'real2sim.project/1', 'id': project_id, 'name': name, 'created_at': time.time()})
        write(root / 'input/evidence.yaml', {'images': [], 'videos': [], 'landmarks': [], 'masks': [], 'motions': []})
        write(root / 'working/state.json', {'status': 'DRAFT', 'stage': None, 'iteration': 0, 'decision': 'CONTINUE', 'metrics': {}, 'needs': []})
        write(root/'working/owner.json', {'schema':'real2sim.builder-owner/1','project_id':project_id})
        return cls(root)

    @property
    def evidence(self):
        return self.read_evidence()

    def read_evidence(self, *, resolve=True, image_ids=None, appearance_only=(), live_only=False, raw_image_ids=()):
        data=read(self.root/'input/evidence.yaml')
        if live_only:
            from .capture_archive import without_missing_inputs
            data = without_missing_inputs(self, data)
        if resolve:
            from .evidence import sdk_reference_image
            data['images'] = [sdk_reference_image(row) for row in data['images']]
        if image_ids is not None:
            data['images'] = [row for row in data['images'] if row.get('id') in image_ids]
            annotation_ids = set(image_ids).difference(appearance_only)
            paths = {row['path'] for row in data['images'] if row['id'] in annotation_ids and row.get('path')}
            for i, row in enumerate(data['images']):
                if row['id'] in appearance_only:
                    data['images'][i] = {key: row[key] for key in
                                         ('id','path','sha256','resolution','camera','split','group_id','scene_state_id')
                                         if key in row}
                    data['images'][i]['role'] = 'appearance_reference'
            manifests = {row.get('capture_manifest') for row in data['images']}
            if 'capture_sessions' in data:
                data['capture_sessions'] = [row for row in data['capture_sessions'] if row['path'] in manifests]
            for key in ('landmarks', 'masks'):
                if key in data:
                    data[key] = [row for row in data[key] if
                                 (row.get('image_id') or row.get('observation')) in annotation_ids
                                 or (not (row.get('image_id') or row.get('observation'))
                                     and row.get('image') in paths)]
        if raw_image_ids:
            data['images'] = [{k:v for k,v in row.items() if k not in ('runtime_baseline', 'runtime_baseline_ref')}
                              if row.get('id') in raw_image_ids else row for row in data['images']]
        if resolve:
            from .capture import resolve_baseline_references
            return resolve_baseline_references(self,data)
        return data

    def scene_evidence(self, scene):
        ids = scene.get('reconstruction_state', {}).get('input_image_ids')
        appearance = set(scene.get('reconstruction_state', {}).get('appearance_ids', ()))
        raw_ids = set(scene.get('reconstruction_state', {}).get('fresh_render_image_ids', ()))
        return self.read_evidence(image_ids=None if ids is None else set(ids), appearance_only=appearance, raw_image_ids=raw_ids)

    def write_evidence(self, data):
        """Keep new immutable Pair references compact; legacy rows stay inline."""
        self.require_writable()
        write(self.root/'input/evidence.yaml', self._stored_evidence(data), json_format=True)

    def _stored_evidence(self, data):
        from .capture import compact_baseline_references
        from .capture_archive import without_missing_inputs
        # JSON is valid YAML and the established Reader already supports it.
        # Repeated additions avoid YAML parse/format overhead; old YAML-only
        # scalar types use the safe fallback instead of changing their meaning.
        kept = without_missing_inputs(self, data)
        return compact_baseline_references(self, kept)

    def existing_package_records(self, records):
        """Omit absent package roots while retaining records for strict verification."""
        return [row for row in records if not (
            isinstance(row, dict) and isinstance(row.get('path'), str) and row['path']
            and path_missing(self.root / row['path']))]

    def prune_missing_inputs(self):
        """Refresh the editable Project indexes at a write boundary."""
        from .capture_archive import without_missing_inputs
        with exclusive(self):
            original = self.read_evidence(resolve=False)
            kept = without_missing_inputs(self, original)
            if kept != original:
                self.write_evidence(kept)
            self.prune_missing_packages()

    def prune_missing_packages(self):
        with exclusive(self):
            path = self.root / 'project.yaml'
            info = read(path)
            records = info.get('execution_packages')
            if isinstance(records, list):
                kept = self.existing_package_records(records)
                if kept != records:
                    info['execution_packages'] = kept
                    write(path, info)
            self.info = info

    @property
    def workspace(self):
        """Workspace selected by the existing <workspace>/scenes Project pool."""
        return self.root.parent.parent

    @property
    def state(self):
        return read(self.root / 'working/state.json')

    @property
    def scene(self):
        return read(self.root / 'working/current_scene.yaml')

    def update(self, **fields):
        self.require_writable()
        state = {**self.state, **fields, 'updated_at': time.time()}
        if state['status'] not in STATUSES:
            raise ValueError('Invalid run status')
        write(self.root / 'working/state.json', state)
        with (self.root / 'history.jsonl').open('a') as stream:
            stream.write(json.dumps(state, allow_nan=False) + '\n')
        return state

    def control(self, command):
        self.require_writable()
        if command not in ('pause', 'resume', 'stop'):
            raise ValueError('Unknown command')
        write(self.root / 'working/control.json', {'command': command})

    def invalidate(self):
        self.require_writable()
        if self.state['status'] not in ('DRAFT', 'RUNNING', 'PAUSED'):
            self.update(status='DRAFT', stage=None, decision='CONTINUE', needs=[], export=None, error=None, task='Inputs changed; validation must be rerun')

    def signature(self, scene=None, *, pending_capture_selection=False):
        """Bind a validation decision to the exact scene and local evidence bytes."""
        scene = scene if scene is not None else self.scene
        # Starting a Candidate checks its base Scene separately. Images enter
        # the signature after the Builder has verified the selected Capture set.
        records = (self.read_evidence(image_ids=set(), resolve=False) if pending_capture_selection
                   else self.scene_evidence(scene))
        evidence = {k:v for k,v in records.items() if k not in('briefs','current_brief','scene_briefs')}
        memo=scene_memo(self)
        files = {}

        def collect(node):
            if isinstance(node, dict):
                for key, item in node.items():
                    if key in ('path', 'mask') and isinstance(item, str):
                        if item not in files:
                            files[item] = sha(local_path(self.root, item))
                    else:
                        collect(item)
            elif isinstance(node, list):
                for item in node:
                    collect(item)
        collect(evidence)
        collect(scene['assets'])
        collect(scene.get('derived_observations', {}))
        collect(scene.get('reconstruction_observations', {}))
        collect(scene.get('reconstruction_configuration',{}))

        def digest(data):
            return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()
        return {'scene_sha256': digest(scene), 'evidence_sha256': digest(evidence), 'scene_memo_sha256':memo['sha256'], 'files': files}

    def checkpoint(self):
        self.require_writable()
        instruction = self._consume_control()
        if instruction == 'stop':
            raise InterruptedError('User stopped reconstruction')
        if instruction == 'pause':
            self.update(status='PAUSED')
            while True:
                time.sleep(0.1)
                instruction = self._consume_control()
                if instruction == 'stop':
                    raise InterruptedError('User stopped reconstruction')
                if instruction == 'resume':
                    break
            self.update(status='RUNNING')

    def _consume_control(self):
        """Claim one atomic command before reading; a later replacement stays pending."""
        command = self.root / 'working/control.json'
        claimed = command.with_name('control-'+uuid.uuid4().hex+'.claimed')
        try:
            command.rename(claimed)
        except FileNotFoundError:
            return None
        try:
            return read(claimed)['command']
        finally:
            claimed.unlink()

    def save_scene(self, scene):
        self.require_writable()
        write(self.root / 'working/current_scene.yaml', scene)
        self.invalidate()

    def _save_scene_and_evidence(self, scene, evidence):
        """Stage the validated metadata import under the caller's project lock."""
        self.require_writable()
        scene_path = self.root / 'working/current_scene.yaml'
        evidence_path = self.root / 'input/evidence.yaml'
        with TemporaryDirectory(prefix='.metadata-', dir=self.root) as temporary:
            stage = Path(temporary)
            staged_scene = stage / scene_path.name
            staged_evidence = stage / evidence_path.name
            previous_scene = stage / 'previous_scene.yaml'
            write(staged_scene, scene)
            write(staged_evidence, self._stored_evidence(evidence), json_format=True)
            if scene_path.exists():
                shutil.copyfile(scene_path, previous_scene)
            try:
                staged_scene.replace(scene_path)
                staged_evidence.replace(evidence_path)
            except BaseException:
                if not staged_scene.exists() and staged_evidence.exists():
                    if previous_scene.exists():
                        previous_scene.replace(scene_path)
                    else:
                        scene_path.unlink()
                raise
        self.invalidate()


def bound_configuration(project,workspace):
    project=Project(project,read_only=True);binding=project.info.get('device_configuration')
    if not binding:return None
    path=(project.root/binding['path']).resolve();workspace=Path(workspace).resolve()
    if not path.is_relative_to(workspace/'devices')or not path.is_file()or sha(path)!=binding['sha256']:raise ValueError('Bound device configuration missing or changed; review and bind again')
    return path



def clone_project(source, destination):
    """Copy an existing authoring project to a new owned workspace, never edit it."""
    original=Project(source,read_only=True)
    from .candidate import _legacy_owner_active
    destination=Path(destination).resolve()
    if destination.is_relative_to(original.root) or original.root.is_relative_to(destination):
        raise ValueError('Project clone requires a separate output directory')
    if destination.exists():
        raise FileExistsError(destination)
    temporary=destination.with_name('.'+destination.name+'.building-'+uuid.uuid4().hex)
    working=original.root/'working'
    fd=os.open(working,os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd,fcntl.LOCK_SH|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('Source project has an active owner; cannot freeze a clone') from error
        if _legacy_owner_active(working/'run.lock'):
            raise RuntimeError('Source project has an unresolved owner; cannot freeze a clone')
        destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copytree(original.root,temporary,symlinks=False)
        write(temporary/'working/owner.json',{'schema':'real2sim.builder-owner/1','project_id':original.info['id']})
        # Working ownership locks are not copied as live process claims.
        (temporary/'working/run.lock').unlink(missing_ok=True)
        (temporary/'working/control.json').unlink(missing_ok=True)
        if original.workspace!=temporary.parent.parent:
            from .object_assets import publish_object_asset
            target=Project(temporary);references=set()
            scenes=[temporary/'working/current_scene.yaml',*(temporary/'scratch/agent').glob('*/candidate_scene.yaml')]
            for path in scenes:
                if not path.is_file():continue
                for asset in read(path).get('assets',{}).values():
                    parts=Path(asset['path']).parts
                    if parts[:3]==('..','..','object_assets'):
                        references.add('/'.join(parts[:5])+'/manifest.json')
            for reference in sorted(references):publish_object_asset(target,reference,source_project=original)
        if (temporary/'working/current_scene.yaml').is_file():
            validate(read(temporary/'working/current_scene.yaml'),temporary)
        os.rename(temporary,destination)
        return Project(destination)
    finally:
        os.close(fd)
        if temporary.exists():shutil.rmtree(temporary)

