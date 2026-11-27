"""Focused local boundaries: no Forward, CPD, DA3, full pipeline or Scene edits."""
from pathlib import Path
from types import SimpleNamespace
import copy
import numpy as np
import pytest
from PIL import Image
from real2sim_builder.files import write










def test_workspace_blender_path_is_scoped_and_restores_existing_environment(tmp_path,monkeypatch):
    import os
    from real2sim_builder.project import Project
    from real2sim_builder.rendering import blender_environment
    project=Project.create(tmp_path/'scenes','blender')
    program=tmp_path/'blender'
    program.write_text('#!/bin/sh\n')
    program.chmod(0o700)
    write(tmp_path/'runtime/reconstruction.yaml',{'runtimes':{'blender':{'executable':str(program)}}})
    monkeypatch.setenv('REAL2SIM_BLENDER','previous')
    with blender_environment(project):
        assert os.environ['REAL2SIM_BLENDER']==str(program)
    assert os.environ['REAL2SIM_BLENDER']=='previous'
