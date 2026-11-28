"""Plan conformance must not silently pass unmeasured actions."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integrations" / "unreal"))
import studio_semantic_readback as semantic


def pair():
    expected = {"sequence_asset_path": "/Game/Sequence",
                "display_rate": {"numerator": 24, "denominator": 1},
                "playback": {"start_frame": 0, "end_frame": 24},
                "bindings": [], "camera_cuts": [], "audio_sections": [],
                "markers": [{"frame": 12, "label": "Cue"}]}
    actual = {**expected, "markers_readback_complete": True}
    plan = {"bindings": {}, "actions": [{"kind": "marker"}]}
    return expected, actual, plan


@pytest.mark.parametrize("case,status", [
    ("valid", "PASS"), ("wrong_marker", "FAIL"), ("missing_marker_api", "INCOMPLETE"),
    ("unmeasured", "INCOMPLETE"), ("unmeasured_and_wrong", "FAIL"),
])
def test_semantic_status_preserves_failures_and_incomplete(case, status):
    expected, actual, plan = pair()
    if case in {"wrong_marker", "unmeasured_and_wrong"}:
        actual["markers"] = [{"frame": 13, "label": "Cue"}]
    if case == "missing_marker_api":
        actual["markers_readback_complete"] = False
    if case in {"unmeasured", "unmeasured_and_wrong"}:
        plan["actions"].append({"kind": "property_bool"})
    result = semantic.assess(expected, actual, plan)
    assert result["status"] == status
    assert sum(result["summary"].values()) == len(result["checks"])


def test_static_actor_without_native_binding_is_not_a_semantic_pass():
    expected, actual, plan = pair()
    expected["bindings"] = [{"name": "Hero", "tracks": []}]
    actual["bindings"] = [{"name": "Hero", "binding_id": "", "tracks": []}]
    plan["bindings"] = {"Hero": "CSAI_Hero"}
    assert semantic.assess(expected, actual, plan)["status"] == "INCOMPLETE"


def test_unrelated_sequence_cannot_be_compared():
    expected, actual, plan = pair()
    actual["sequence_asset_path"] = "/Game/Other"
    with pytest.raises(ValueError, match="sequence identity"):
        semantic.assess(expected, actual, plan)
