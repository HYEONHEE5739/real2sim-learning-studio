"""Studio-facing Builder boundary for project catalogues and owned dialogs."""
from pathlib import Path

from real2sim_builder.files import CATALOG_ERRORS, catalog_mapping, catalog_rows, read


def library_runtime_source(project_path):
    from real2sim_builder.files import workspace_runtime
    from real2sim_builder.project import Project

    root = Project(project_path, read_only=True).root
    return workspace_runtime(root, 'physics').get('source')


def library_operation(project_path, action, **arguments):
    from real2sim_builder.asset_view import library_action
    from real2sim_builder.project import Project

    return library_action(Project(project_path), action, **arguments)


def scene_project_record(path):
    record = catalog_mapping(Path(path)/'project.yaml')
    return record if record.get('schema') == 'real2sim.project/1' else {}


def make_refit_inputs(project_path, scene, choices, parent, *, catalog_job):
    from real2sim_builder.project import Project
    from real2sim_builder.ui_refit_inputs import RefitInputs

    return RefitInputs(Project(project_path, read_only=True), scene, choices, parent, catalog_job=catalog_job)


def reconstruction_dialog(project_path, python, parent, **options):
    from real2sim_builder.ui_reconstruction import ReconstructionDialog

    return ReconstructionDialog(project_path, python, parent, **options)


def image_account_panel(parent):
    from real2sim_builder.ui_reconstruction import ImageAccountPanel

    return ImageAccountPanel(parent)
