from hashlib import sha256
import json

import pytest

from real2sim_builder.files import digest
from real2sim_builder.scene import local_path
from real2sim_builder.submission_compiler import owned_file
from real2sim_builder.visual_evidence import _owned_path


@pytest.mark.parametrize('compact', [True, False])
def test_structured_digests_keep_existing_bytes(compact):
    row = {'사진': [1.25, True, None], 'file': 'scene.json'}
    old_json = (json.dumps(row, sort_keys=True, separators=(',', ':'), allow_nan=False) if compact
                else json.dumps(row, sort_keys=True, allow_nan=False))
    assert digest(row, compact=compact) == sha256(old_json.encode()).hexdigest()
    assert digest({'value': float('nan')}, compact=False, allow_nan=True) == sha256(b'{"value": NaN}').hexdigest()
    with pytest.raises(ValueError):
        digest({'value': float('nan')}, compact=compact)


def test_project_local_asset_and_candidate_keep_distinct_link_rules(tmp_path):
    root = tmp_path/'candidate'
    root.mkdir()
    content = root/'evidence.txt'
    content.write_text('evidence')
    alias = root/'alias.txt'
    alias.symlink_to(content)
    assert local_path(root, 'alias.txt') == content
    with pytest.raises(ValueError, match='owned experiment'):
        owned_file(root, 'alias.txt')
    with pytest.raises(ValueError, match='inside the Candidate'):
        _owned_path(root, 'alias.txt')
    assert _owned_path(root, 'missing.txt') == root/'missing.txt'
