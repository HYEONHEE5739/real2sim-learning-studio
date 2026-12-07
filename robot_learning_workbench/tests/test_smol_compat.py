import hashlib
from pathlib import Path
import pytest


def test_fixed_smol_patch_is_scoped_and_refuses_unknown_upstream_bytes():
    from robot_learning_workbench.learning.smol_compat import patched_source,UPSTREAM_SHA256
    import importlib.util
    path=Path(importlib.util.find_spec('lerobot').origin).parent/'policies/smolvla/modeling_smolvla.py';raw=path.read_bytes()
    assert hashlib.sha256(raw).hexdigest()==UPSTREAM_SHA256
    result=patched_source(raw);assert 'batch.get("action_is_pad")' in result and 'num_valid' in result
    assert 'masked_fill' in result and path.read_bytes()==raw
    with pytest.raises(ValueError,match='source identity'):patched_source(raw+b'\n')


def test_semantic_patch_identity_accepts_only_current_and_reviewed_legacy_record():
    from robot_learning_workbench.learning.smol_compat import identity, matches_identity

    current = identity()
    assert current['patch_sha256'] == hashlib.sha256(
        f"{current['patch_id']}:{current['upstream_sha256']}".encode()).hexdigest()
    assert matches_identity(current)
    assert matches_identity({
        **current, 'patch_sha256': '924ba710f6500f83957d94c5693f4d793355d03e1adfa600ffe24c219dc98c8c',
    })
    assert not matches_identity({**current, 'patch_sha256': '0' * 64})
    assert not matches_identity({**current, 'upstream_sha256': '0' * 64})
    assert not matches_identity(None)
