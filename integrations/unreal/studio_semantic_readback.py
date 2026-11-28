"""Independent sequence-value validation for a replayed Studio candidate.

This is plan conformance, not a proof of source equivalence, rendered fidelity,
or persistence across an editor restart.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

SUPPORTED_ACTIONS = frozenset({
    "transform", "skeletal_animation", "camera_setup", "camera_fov",
    "camera_cut", "light_intensity", "audio", "marker",
})


def _snapshot(path):
    raw = Path(path).read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def assess(expected, actual, plan):
    """Keep unmeasured action families explicitly incomplete."""
    from packages.validation.core import compare

    if expected["sequence_asset_path"] != actual.get("sequence_asset_path"):
        raise ValueError("Native readback sequence identity differs.")
    report = compare(expected, actual, benchmark="Studio prepared transfer")
    checks = report["checks"]
    # The legacy reader can include a static actor record without any actual
    # Sequencer binding. Do not count that record as binding evidence.
    names = {row["name"]: row for row in actual.get("bindings", [])}
    for name in plan["bindings"]:
        if not names.get(name, {}).get("binding_id"):
            checks.append({"id": "studio.binding_identity." + name,
                           "category": "STRUCTURAL", "status": "INCOMPLETE",
                           "message": "No native sequence binding identity observed."})
    from studio_scalar_readback import ACTION_CLASSES

    property_rows = actual.get("scalar_property_readback", [])
    unmeasured = sorted({row["kind"] for row in plan["actions"]}
                        - SUPPORTED_ACTIONS - ACTION_CLASSES.keys())
    for index, action in enumerate(plan["actions"]):
        if action["kind"] not in ACTION_CLASSES:
            continue
        matches = [row for row in property_rows if row.get("action_index") == index
                   and row.get("kind") == action["kind"]
                   and row.get("entity") == action.get("entity_name")]
        observation = matches[0] if len(matches) == 1 else {}
        status = observation.get("status")
        if status not in {"PASS", "FAIL", "INCOMPLETE"}:
            status = "INCOMPLETE"
        checks.append({"id": "studio.property." + str(index), "category": "PROPERTY",
                       "status": status, "expected": action,
                       "actual": observation.get("observed"),
                       "message": observation.get("reason") or
                       ("Native property track values checked." if status == "PASS"
                        else "Native property evidence missing or ambiguous.")})
    for kind in unmeasured:
        checks.append({"id": "studio.unmeasured_action." + kind,
                       "category": "COVERAGE", "status": "INCOMPLETE",
                       "message": "Detailed native value comparison unavailable for this action."})
    counts = {state.lower(): sum(row["status"] == state for row in checks)
              for state in ("PASS", "FAIL", "INCOMPLETE")}
    report["summary"] = {"passed": counts["pass"], "failed": counts["fail"],
                         "incomplete": counts["incomplete"]}
    report["status"] = "FAIL" if counts["fail"] else "INCOMPLETE" if counts["incomplete"] else "PASS"
    report["unmeasured_action_kinds"] = unmeasured
    return report


def capture(candidate, job, output, *, unreal_api):
    """Revalidate immutable source/plan and read actual saved native tracks."""
    root = str(Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    import prepared_transfer
    import readback_level_sequence
    import studio_persistence_audit as persistence
    import validation_expectation

    candidate, output = Path(candidate), Path(output)
    if output.exists() or output.parent.resolve() != candidate.resolve():
        raise ValueError("Semantic readback output must be fresh and candidate-owned.")
    session = prepared_transfer.verify(candidate)
    csir, source_hash = _snapshot(session["source"]["csir_path"])
    mapping, mapping_hash = _snapshot(session["target"]["mapping_path"])
    plan, plan_hash = _snapshot(candidate / "transfer-plan.json")
    if (source_hash != session["source"]["sha256"]
            or mapping_hash != session["target"]["mapping_sha256"]
            or plan_hash != session["artifact_sha256"]["transfer-plan.json"]
            or session["target"]["sequence_asset_path"] != job["sequence_path"]
            or plan["sequence_asset_path"] != job["sequence_path"]
            or persistence._project_key(persistence._loaded_project(unreal_api))
            != persistence._project_key(job["expected_project"])
            or persistence._loaded_level(unreal_api) != job["expected_level"]):
        raise ValueError("Semantic readback source or destination identity differs.")
    expected = validation_expectation.build_expectation(csir, mapping, prepared_plan=plan)
    lib = unreal_api.LevelSequenceEditorBlueprintLibrary
    previous = lib.get_current_level_sequence()
    previous_time = lib.get_current_time() if previous else None
    try:
        actual = readback_level_sequence.readback(job["sequence_path"], mapping)
        from studio_scalar_readback import capture as scalar_capture

        try:
            actual["scalar_property_readback"] = scalar_capture(
                job["sequence_path"], plan, unreal_api, readback_level_sequence)
        except (RuntimeError, ValueError, AttributeError, TypeError, ImportError) as exc:
            actual["scalar_property_readback_error"] = str(exc)
    finally:
        if previous:
            lib.open_level_sequence(previous)
            lib.set_current_time(previous_time)
        else:
            lib.close_level_sequence()
    if (prepared_transfer.verify(candidate) != session
            or _snapshot(candidate / "transfer-plan.json")[1] != plan_hash):
        raise ValueError("Prepared evidence changed during semantic readback.")
    comparison = assess(expected, actual, plan)
    report = {
        "kind": "cutsceneai.studio.semantic_readback",
        "job_id": job["job_id"], "candidate_id": job["candidate_id"],
        "sequence_path": job["sequence_path"], "transfer_plan_sha256": plan_hash,
        "status": comparison["status"], "summary": comparison["summary"],
        "comparison": comparison, "native_snapshot": actual,
        "unmeasured_action_kinds": comparison["unmeasured_action_kinds"],
        "fidelity_verified": False, "restart_verified": False,
    }
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, allow_nan=False)
        handle.write("\n")
    return report
