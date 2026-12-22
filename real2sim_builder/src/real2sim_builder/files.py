"""Existing atomic Builder JSON/YAML files and streaming SHA; no new format."""
import hashlib,json,os,uuid
from pathlib import Path
import yaml

# Catch these at a read-only catalogue item boundary. Execution readers still
# raise on missing files, invalid metadata and identity mismatches.
CATALOG_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError)


def path_missing(path):
    """Distinguish deletion from a path that cannot be inspected."""
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        pass
    return False


def catalog_rows(document, key):
    """Enumerate well-formed rows from an index for display."""
    rows = document.get(key) if isinstance(document, dict) else None
    return (row for row in rows if isinstance(row, dict)) if isinstance(rows, (list, tuple)) else iter(())


def catalog_mapping(path):
    """Read an optional metadata document in a selector or status panel."""
    try:
        record = read(path)
    except CATALOG_ERRORS:
        return {}
    return record if isinstance(record, dict) else {}


def read(path):
    with Path(path).open() as stream:
        if Path(path).suffix=='.json':return json.load(stream)
        text=stream.read()
    # Capture's atomic JSON writer intentionally uses its existing .yaml name.
    # JSON is YAML-compatible; avoid parsing large Mapping records a second way.
    if text.lstrip().startswith(('{','[')):
        try:return json.loads(text)
        except json.JSONDecodeError:pass  # Ordinary flow-style YAML remains valid.
    return yaml.load(text,Loader=getattr(yaml,'CSafeLoader',yaml.SafeLoader))


def write(path, data, *, json_format=False):
    path = Path(path)
    compact=None
    if json_format:
        try:compact=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False)
        except (TypeError,ValueError):pass  # Preserve legacy YAML-only scalar types without coercion.
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temp.open('w') as stream:
            if compact is not None:stream.write(compact+'\n')
            elif path.suffix == '.json':
                json.dump(data, stream, indent=2, allow_nan=False)
            else:
                yaml.dump(data, stream, Dumper=getattr(yaml,'CSafeDumper',yaml.SafeDumper), sort_keys=False, allow_unicode=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def digest(value, *, compact=True, allow_nan=False):
    """SHA-256 with the JSON encoding pinned by the owning artifact format."""
    separators = (',', ':') if compact else None
    encoded = json.dumps(value, sort_keys=True, allow_nan=allow_nan, separators=separators)
    return hashlib.sha256(encoded.encode()).hexdigest()


def resolved_within(root, path, *, message):
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(message)
    return resolved


def path_has_symlink(root, path):
    """Check components inside the owning boundary, even for missing targets."""
    return any(part.is_symlink() for part in (path, *path.parents) if part.is_relative_to(root))


def is_owned_path(root, path):
    """Check that a lexical path is already canonical under its owning root."""
    return path.is_relative_to(root) and path.resolve() == path


def evidence_path(candidate, relative):
    path = candidate / relative
    if (not path.is_relative_to(candidate) or '..' in path.relative_to(candidate).parts
            or path_has_symlink(candidate, path)):
        raise ValueError('Evidence path must be inside the Candidate')
    return path


def evidence_member(candidate, reference):
    path = evidence_path(candidate, reference['path'])
    if sha(path) != reference['sha256']:
        raise ValueError('Evidence SHA mismatch: ' + str(path))
    return path


def frozen_project_path(inputs):
    return evidence_path(inputs, 'project/root')


def comparison_png(folder, name):
    path = folder / (name + '.png')
    return path if path.is_file() and not path.is_symlink() else None


COMPARISON_SCHEMA = 'real2sim.comparison-assets/1'
CHECKPOINT_SCHEMA = 'real2sim.fitting-checkpoint/2'


def comparison_manifest(candidate, source):
    path = evidence_path(candidate, source / 'manifest.json')
    if not path.exists():
        return None
    manifest = read(path)
    if manifest['schema'] != COMPARISON_SCHEMA:
        raise ValueError('Unknown comparison manifest schema')
    return manifest


def checkpoint_roots(candidate):
    return (candidate / 'checkpoints', candidate / 'fitting/checkpoints')


def checkpoint_member(candidate, manifest, name):
    if manifest.get('schema') != CHECKPOINT_SCHEMA:
        raise ValueError('Unknown fitting checkpoint schema')
    return evidence_member(candidate, manifest['files'][name])


def workspace_runtime(project_root, name):
    """Read one installed-runtime setting from the workspace."""
    path = project_root.parent.parent / 'runtime/reconstruction.yaml'
    if not path.is_file():
        return {}
    config = read(path)
    runtimes = config.get('runtimes', {}) if isinstance(config, dict) else None
    runtime = runtimes.get(name, {}) if isinstance(runtimes, dict) else None
    if not isinstance(runtime, dict):
        raise ValueError(f'Expected a runtime mapping for {name}: {path}')
    return runtime
