"""Run a named Real2Sim fixture check without accessing live devices."""

import argparse
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[4]
DOCS = ROOT / "docs"
BUILDER = "real2sim_builder/tests/"
WORKBENCH = "robot_learning_workbench/tests/"
TEST_ROOTS = (BUILDER.rstrip("/"), WORKBENCH.rstrip("/"), "scene_contract/tests")

CHECKS = {
    ("quick", "agent-reconstruction"): (
        "Autonomous dispatch and publication protection",
        [BUILDER + "test_codex_scene_plan.py::test_default_reconstruction_dispatches_agent_without_model_worker",
         BUILDER + "test_agent_workspace.py::test_submission_protects_measured_values_and_asset_paths",
         BUILDER + "test_agent_workspace.py::test_submission_accepts_existing_scene_with_unconstrained_script_outputs",
         BUILDER + "test_agent_workspace.py::test_full_scene_view_does_not_pass_when_one_surface_hides_everything",
         BUILDER + "test_agent_workspace.py::test_unbound_capture_can_be_the_only_visual_reference",
         BUILDER + "test_agent_workspace.py::test_initial_capture_uses_all_same_layout_and_excludes_other_pairs",
         BUILDER + "test_agent_workspace.py::test_initial_capture_rejects_measured_q_different_from_archive",
         BUILDER + "test_agent_workspace.py::test_independent_capture_is_outside_fit_and_evidence_signature",
         BUILDER + "test_agent_workspace.py::test_workspace_prompt_and_image_arguments_reach_codex_exec",
         BUILDER + "test_agent_workspace.py::test_workspace_reuses_codex_thread_until_file_recovery_is_needed",
         BUILDER + "test_codex_cli.py::test_resume_event_distinguishes_missing_local_thread_from_other_errors",
         BUILDER + "test_reconstruction_ui.py::test_file_recovery_button_preserves_selected_candidate_and_threads_cli_flag",
         BUILDER + "test_codex_cli.py::test_unlimited_workspace_exec_detects_quota_even_when_cli_exits_zero",
         BUILDER + "test_codex_cli.py::test_unlimited_workspace_exec_still_reaps_its_child_on_stop",
         BUILDER + "test_codex_cli.py::test_large_agent_prompt_uses_stdin_in_owned_exec",
         BUILDER + "test_reconstruction_ui.py::test_launch_always_continuous_and_passes_same_auth_and_model"],
    ),
    ("runtime", "agent-reconstruction"): (
        "Scripted Agent workspace, actual MuJoCo previews, resume and both exports",
        [BUILDER + "test_codex_scene_plan.py::test_agent_reconstruction_renders_and_reopens_native_package",
         BUILDER + "test_agent_workspace.py::test_workspace_executes_experiment_then_publishes_and_resumes",
         BUILDER + "test_agent_workspace.py::test_usage_limit_resumes_same_durable_workspace_with_new_login_home",
         BUILDER + "test_agent_workspace.py::test_renderer_failure_retains_submission_and_resume_feedback",
         BUILDER + "test_agent_workspace.py::test_phone_only_proposal_is_saved_without_native_alignment",
         BUILDER + "test_agent_workspace.py::test_initial_saves_visual_asset_with_unfinished_sibling_and_no_camera",
         BUILDER + "test_agent_workspace.py::test_second_trial_candidate_selection",
         BUILDER + "test_agent_workspace.py::test_first_draft_recovers_after_process_exit_between_receipt_and_scene"],
    ),
    ("quick", "model-library"): (
        "Exact version selection and preservation of partial Memo measurements",
        [BUILDER + "test_reconstruction_gates.py::test_memo_numeric_witness_units_are_verified_before_measured",
         BUILDER + "test_object_assets.py::test_partial_memo_dimension_constrains_asset_without_marking_other_axes_measured"],
    ),
    ("runtime", "model-library"): (
        "Synthetic USDA registration, shared reuse and portable native export",
        [BUILDER + "test_object_assets.py::test_register_reuse_instances_remove_and_portable_export",
         BUILDER + "test_object_assets.py::test_workspace_library_is_shared_but_scenes_and_exports_are_independent"],
    ),
    ("quick", "capture"): (
        "Capture readiness and bounded storage queue during Teleop",
        [WORKBENCH + "test_capture_storage.py::test_capture_stability_uses_the_same_clock_for_ready_and_remaining",
         WORKBENCH + "test_capture_sessions.py::test_capture_queue_is_bounded_and_full_is_explicit_without_stopping_teleop"],
    ),
    ("runtime", "capture"): (
        "Published raw and Pair files, interrupted registration and retry with a memory device",
        [WORKBENCH + "test_capture_sessions.py::test_pair_registration_keeps_prior_capture_bytes_and_original_identity"],
    ),
    ("quick", "initial-alignment"): (
        "Agent composition, protected shared Camera and immutable recorded q",
        [BUILDER + "test_capture_sensor_contract.py::test_writer_import_and_agent_registration_keep_sensor_identity",
         BUILDER + "test_alignment_rig.py::test_alignment_q_view_is_derived_from_named_raw_radians",
         BUILDER + "test_initial_alignment.py::test_archived_candidate_reuses_saved_scene_and_sealed_capture"],
    ),
    ("runtime", "initial-alignment"): (
        "Synthetic Rig and q replay against verified fixed optical derivative plus real Native render fixture",
        [BUILDER + "test_alignment_rig.py::test_original_rig_can_replay_only_against_its_checked_fixed_optical_derivative",
         WORKBENCH + "test_mujoco_model.py::test_registered_native_pose_flows_through_recipe_and_actual_render_child"],
    ),
    ("quick", "precision-alignment"): (
        "Real/Sim selection and Agent handoff from the immutable source Revision",
        [WORKBENCH + "test_qt_real_sim.py::test_p2_selection_and_recording_use_one_existing_session",
         BUILDER + "test_automation.py::test_pair_refit_uses_manifest_source_instead_of_current_and_rejects_mixed_revisions",
         BUILDER + "test_initial_alignment.py::test_refit_accepts_uncalibrated_wrist_estimate_without_altering_fixed_link",
         BUILDER + "test_fitting_checkpoint.py::test_agent_checkpoint_rejects_regression_in_a_comparison_capture"],
    ),
    ("runtime", "precision-alignment"): (
        "Recorded Teleop fit, independent review, Native export and memory command approval",
        [WORKBENCH + "test_mujoco_model.py::test_recording_refit_reexports_cameras_and_only_forward_correction",
         BUILDER + "test_codex_scene_plan.py::test_agent_precision_reuses_source_and_rerenders_a_review_correction",
         BUILDER + "test_initial_alignment.py::test_alignment_can_apply_only_a_registered_agent_remodel"],
    ),
    ("quick", "ui-integration"): (
        "Qt Scene Prepare and Real/Sim routes dispatch the existing Agent CLI",
        [WORKBENCH + "test_qt_real_sim.py::test_p2_selection_and_recording_use_one_existing_session",
         BUILDER + "test_reconstruction_ui.py::test_launch_always_continuous_and_passes_same_auth_and_model",
         BUILDER + "test_reconstruction_ui.py::test_agent_history_resumes_agent_and_keeps_historical_candidate_read_only",
         BUILDER + "test_reconstruction_ui.py::test_refit_inputs_handoff_and_slim_dialog_resume_without_new_captures"],
    ),
    ("runtime", "ui-integration"): (
        "Offline recording publication, inverse approval and Qt Candidate controls",
        [WORKBENCH + "test_mujoco_model.py::test_recording_refit_reexports_cameras_and_only_forward_correction",
         BUILDER + "test_reconstruction_ui.py::test_fresh_agent_candidate_preserves_existing_checkpoint_and_stop"],
    ),
    ("quick", "native-simulation"): (
        "Native execution rejects an unsupported renderer",
        [WORKBENCH + "test_engine_boundaries.py::test_authored_configuration_is_rejected_before_candidate_or_child_work"],
    ),
    ("runtime", "native-simulation"): (
        "Synthetic MuJoCo Native Pose render Child, Native Physics steps and open-container contact",
        [WORKBENCH + "test_mujoco_model.py::test_registered_native_pose_flows_through_recipe_and_actual_render_child",
         WORKBENCH + "test_mujoco_model.py::test_native_pose_renders_fixed_accessory_without_claiming_its_inertia",
         WORKBENCH + "test_mujoco_model.py::test_new_native_physics_has_actual_steps_gravity_contacts_and_joint_error",
         BUILDER + "test_builder_export.py::test_block_drop_stays_above_thin_convex_cup_floor"],
    ),
    ("quick", "native-export"): (
        "Immutable closure, rejection of stale validation and missing assets",
        [BUILDER + "test_builder_export.py::test_missing_or_remote_native_reference_is_not_silently_ignored",
         BUILDER + "test_builder_export.py::test_failed_export_and_stale_signature_never_publish"],
    ),
    ("runtime", "native-export"): (
        "Actual MuJoCo and USD parsers, portable publication and asset closure. PhysX execution separate",
        [BUILDER + "test_builder_export.py::test_original_native_exporters_preserve_body_pose_camera_units",
         BUILDER + "test_builder_export.py::test_revision_publish_move_and_asset_closure"],
    ),
}


def verdict(exit_code, xml_path):
    if exit_code:
        return "FAIL", f"pytest exit {exit_code}"
    try:
        cases = ET.parse(xml_path).findall(".//testcase")
    except (OSError, ET.ParseError):
        return "FAIL", "missing or invalid JUnit evidence"
    if not cases:
        return "FAIL", "JUnit has no test cases"
    if any(c.find("failure") is not None or c.find("error") is not None for c in cases):
        return "FAIL", "JUnit records a failure or error"
    skipped = sum(c.find("skipped") is not None for c in cases)
    if skipped:
        return "NOT_RUN", f"{skipped}/{len(cases)} selected cases skipped"
    return "PASS", f"{len(cases)} selected cases passed"


def verify_workflow(project_path, initial, precision):
    """Verify saved real-workflow evidence without starting a model or writing a Scene."""
    from dataclasses import asdict
    import math
    for package in ("scene_contract", "real2sim_builder", "robot_learning_workbench"):
        sys.path.insert(0,str(ROOT/package/"src"))
    from real2sim_builder.candidate import Candidate
    from real2sim_builder.export import verify_package
    from real2sim_builder.files import read,sha
    from real2sim_builder.project import Project
    from real2sim_builder.scene import identifier,local_path

    project=Project(project_path,read_only=True)
    evidence={row["id"]:row for row in project.evidence["images"] if row.get("id")}
    packages=[]
    for name in (initial,precision):
        identifier(name)
        if not (project.root/"scratch/agent"/name/"reconstruction.json").is_file():
            raise FileNotFoundError(f"{name}: saved Candidate report required")
        owner=Candidate(project,name)
        report=read(owner.root/"reconstruction.json")
        config=read(owner.root/"reconstruction-config.yaml")
        if report.get("pipeline") != "codex-workspace/1" or config.get("agent_real2sim") is not True:
            raise ValueError(f"{name}: Agent workspace provenance missing")
        workspace=owner.root/"workspace"
        run=read(workspace/"run.json")
        attempt=workspace/"attempts"/identifier(run.get("submitted_by","missing"))
        request=read(attempt/"events.json")
        code_events=[row for row in request["events"] if row.get("item_type")=="command_execution"]
        if not request["turn_completed"] or not request.get("usage") or not code_events:
            raise ValueError(f"{name}: completed online coding session required")
        if sha(workspace/"work/submission.json")!=run["submission"]:
            raise ValueError(f"{name}: published submission SHA differs")
        receipt=report.get("review_package")
        if not receipt:
            raise FileNotFoundError(f"{name}: published Native Package required")
        path=Path(receipt["path"]).resolve()
        if path.parent != (project.root/"exports").resolve():
            raise ValueError(f"{name}: Package outside the Project exports")
        package=verify_package(path)
        if asdict(package.identity)!=receipt["identity"]:
            raise ValueError(f"{name}: Package identity mismatch")
        if not any(isinstance(row,dict) and row.get("path")==str(path.relative_to(project.root))
                   and row.get("revision")==package.identity.revision and row.get("scene_id")==package.identity.scene_id
                   for row in project.info.get("execution_packages",[])):
            raise ValueError(f"{name}: Package missing from existing Scene catalogue")
        if not {"mujoco","isaac"}<=package.scene["engines"].keys():
            raise ValueError(f"{name}: MuJoCo and Isaac exports required")
        metrics=read(owner.root/"metrics.json")
        frozen=read(path/"provenance.json")["input_signature"]
        current=project.signature(owner.scene)
        if (metrics["input_signature"]!=frozen or current["target_sha256"]!=frozen["target_sha256"]
                or current["observations_sha256"]!=frozen["observations_sha256"]
                or any(current["files"].get(k)!=v for k,v in frozen["files"].items())):
            raise ValueError(f"{name}: metrics do not describe the retained Scene or used files changed")
        measured=[r for r in metrics["images"] if r.get("q_measured") and r["camera_type"] in {"side","wrist"}]
        if {r["camera_type"] for r in measured}!={"side","wrist"}:
            raise FileNotFoundError(f"{name}: original Side and Wrist replays required")
        quoted={r["image_id"] for r in measured if r.get("split")=="train"}
        for row in measured:
            image=evidence[row["image_id"]]
            if not image.get("capture_manifest") or sha(local_path(project.root,image["path"]))!=image["sha256"]:
                raise ValueError(f"{name}: Capture identity changed")
            named=dict(zip(image["joint_names"],image["q_measured"],strict=True))
            if row["q_measured"]!=[named[joint] for joint in owner.scene["robot_model"]["joint_names"]]:
                raise ValueError(f"{name}: measured q differs from the render input")
            if not math.isfinite(row["mae"]):
                raise ValueError(f"{name}: nonfinite render error")
        packages.append((owner,report,receipt["identity"],quoted))

    first, second=packages
    if second[0].info.get("source_revision",{}).get("identity")!=first[2]:
        raise ValueError("Precision did not use the initial registered Package")
    if first[3]&second[3]:
        raise ValueError("Precision evidence reuses initial measured views")
    if not (second[1].get("review_history") or second[1].get("selection",{}).get("status")=="IMPROVED"):
        raise FileNotFoundError("Precision Agent decision history required")
    print("PASS — published Agent/Native evidence linkage and measured-q replay")
    print("NOT_RUN — UI interactions and Isaac/PhysX execution require separate runtime evidence")


def focused_node(argument):
    filename, _, _ = argument.partition("::")
    path = (ROOT / filename).resolve()
    if not (path.is_file() and path.match("test_*.py")
            and any(path.is_relative_to(ROOT / directory) for directory in TEST_ROOTS)):
        raise argparse.ArgumentTypeError("select a test_*.py file or its pytest node under a package tests directory")
    return str(path.relative_to(ROOT)) + argument[len(filename):]


def offline_command(command, output, env):
    """Block external network in descendants and intercept installed Codex launchers."""
    sandbox = shutil.which("bwrap")
    if not sandbox:
        raise FileNotFoundError("bubblewrap is required for offline pytest")
    stub = output / "bin" / "codex"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\necho 'Live Codex disabled during verification' >&2\nexit 126\n")
    stub.chmod(0o755)
    path = env.get("PATH", os.defpath)
    # Cover absolute launcher paths too, including symlinked npm entry points.
    launchers = {(Path(directory) / "codex").resolve() for directory in path.split(os.pathsep)
                 if (Path(directory) / "codex").is_file()}
    prefix = [sandbox, "--die-with-parent", "--unshare-net", "--bind", "/", "/", "--dev", "/dev"]
    # Local archives must neither supply fixtures nor collect test output.
    if DOCS.is_dir() and not DOCS.is_symlink():
        prefix.extend(["--tmpfs", str(DOCS), "--remount-ro", str(DOCS)])
    else:
        # A minimal checkout may omit documentation. Never create the mount point on the host.
        prefix.extend(["--ro-bind", str(ROOT), str(ROOT)])
    for launcher in sorted(launchers):
        prefix.extend(["--ro-bind", str(stub), str(launcher)])
    env.update(PATH=str(stub.parent) + os.pathsep + path, CODEX_HOME=str(output / "codex-home"),
               REAL2SIM_CODEX_HOME=str(output / "codex-home"))
    env.pop("OPENAI_API_KEY", None)
    return [*prefix, "--", *command]


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("feature", nargs="?", choices=[*sorted({feature for _, feature in CHECKS}),"agent-workflow"])
    parser.add_argument("--test", action="append", type=focused_node, help="focused pytest file or node (repeatable)")
    parser.add_argument("--full", action="store_true", help="run the offline full regression; explicit user request required")
    parser.add_argument("--collect-only", action="store_true", help="collect the selected tests offline")
    parser.add_argument("--dry-run", action="store_true", help="show pytest targets without collection or execution")
    parser.add_argument("--level", choices=["quick", "runtime","full"], default="quick")
    parser.add_argument("--project",type=Path)
    parser.add_argument("--initial")
    parser.add_argument("--precision")
    args = parser.parse_args()
    if sum(map(bool, (args.feature, args.test, args.full))) != 1:
        parser.error("choose a feature or --test; only --full selects the entire regression")
    if not args.feature and args.level != "quick":
        parser.error("--level applies to named features only")
    if args.level=="full" or args.feature=="agent-workflow":
        if (args.level,args.feature)!=("full","agent-workflow"):
            print("NOT_RUN — use a named fixture or request FULL agent-workflow evidence verification")
            return 3
        if not all((args.project,args.initial,args.precision)):
            print("NEEDS_DATA — provide --project, --initial and --precision from an isolated Agent workflow")
            return 2
        if args.dry_run:
            print("Full workflow: inspect saved evidence only")
            return 0
        try:
            verify_workflow(args.project,args.initial,args.precision)
        except (FileNotFoundError,ImportError) as error:
            print("NEEDS_DATA — "+str(error))
            return 2
        except (OSError,ValueError,KeyError,TypeError,RuntimeError) as error:
            print("FAIL — "+str(error))
            return 1
        return 0
    if args.full:
        scope, nodes = "Full offline regression", TEST_ROOTS
    elif args.test:
        scope, nodes = "Focused offline pytest", args.test
    else:
        scope, nodes = CHECKS[args.level, args.feature]
    print(f"{scope}\n" + "\n".join(nodes), flush=True)
    if args.dry_run:
        return 0
    missing = ["pytest"] if find_spec("pytest") is None else []
    if args.feature in {"ui-integration", "agent-reconstruction"} and any("test_reconstruction_ui" in node for node in nodes):
        if not Path(os.environ.get("QT_PYTHON", ROOT / "workbench_runs/runtime/qt/bin/python3.11")).is_file():
            missing.append("existing Workbench Qt interpreter")
    uses_native = args.level == "runtime" and args.feature != "capture"
    uses_usd = uses_native or (args.level == "quick" and args.feature in {"model-library", "precision-alignment"})
    if uses_native and find_spec("mujoco") is None:
        missing.append("existing MuJoCo")
    usd_path = os.environ.get("REAL2SIM_USD_PYTHONPATH")
    if uses_usd and find_spec("pxr") is None and not (usd_path and (Path(usd_path) / "pxr").is_dir()):
        missing.append("existing USD / REAL2SIM_USD_PYTHONPATH")
    if missing:
        print("NEEDS_DATA — missing prerequisite: " + ", ".join(missing))
        return 2

    # tempfile probes its search path before pytest enters the namespace.
    for key in ("TMPDIR", "TEMP", "TMP"):
        if os.environ.get(key) and Path(os.environ[key]).resolve().is_relative_to(DOCS.resolve()):
            del os.environ[key]
    output = Path(tempfile.mkdtemp(prefix="verify-real2sim-"))
    paths = [str(ROOT / package / "src") for package in
             ("scene_contract", "real2sim_builder", "robot_learning_workbench")]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1",
               QT_QPA_PLATFORM="offscreen", MUJOCO_GL="egl", PYOPENGL_PLATFORM="egl",
               LIBGL_ALWAYS_SOFTWARE="1", HF_HOME=str(output / "hf"),
               HF_DATASETS_CACHE=str(output / "datasets"), XDG_CACHE_HOME=str(output / "cache"))
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    usd = env.get("REAL2SIM_USD_PYTHONPATH")
    if usd:
        paths.append(usd)
        libraries = env.get("LD_LIBRARY_PATH")
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, [str(Path(usd) / "bin"), libraries]))
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)

    xml = output / "tests.xml"
    log = output / "tests.log"
    print(f"Evidence: {output}", flush=True)
    command = [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", "--tb=short",
               "-o", "addopts=", "-o", "junit_family=xunit1", f"--basetemp={output / 'fixture'}",
               f"--junitxml={xml}", *nodes]
    if args.collect_only:
        command.append("--collect-only")
    try:
        command = offline_command(command, output, env)
        with log.open("w") as stream:
            outcome = subprocess.run(command, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
    except FileNotFoundError as error:
        print(f"NOT_RUN — {error}")
        return 3
    if args.collect_only:
        print("Collection failed" if outcome.returncode else "Collection passed")
        return outcome.returncode
    status, reason = verdict(outcome.returncode, xml)
    print(f"{status} — {reason}")
    return {"PASS": 0, "FAIL": 1, "NOT_RUN": 3}[status]


if __name__ == "__main__":
    raise SystemExit(main())
