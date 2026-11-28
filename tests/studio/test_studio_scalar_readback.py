"""Exact native scalar track observation using explicit reflected mock objects."""
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integrations" / "unreal"))
import studio_scalar_readback as scalar


class Actor:
    def get_path_name(self):
        return "/Game/Level.Hero"


def fixture(kind, case):
    actor = Actor()
    target = actor
    name = "bHidden" if kind == "actor_visibility" else "Strength"
    value = False if kind == "actor_visibility" else True if kind == "property_bool" else 2.5
    action = {"kind": kind, "entity_name": "Hero", "actor_label": "Hero",
              "target_scope": "actor", "target_class": "Actor",
              "target_property_name": name, "target_property_path": name,
              "keys": [{"frame": 0, "hidden": True} if kind == "actor_visibility"
                       else {"frame": 0, "value": value}]}
    observed = (not value if type(value) is bool else value + 1) if case == "wrong_value" else value
    key = NS(get_time=lambda unit: NS(frame=1 if case == "wrong_frame" else 0,
                                      sub_frame=.5 if case == "subframe" else 0),
             get_value=lambda: observed,
             get_interpolation_mode=lambda: "cubic" if case == "wrong_interpolation" else "linear")
    section = NS(get_is_active=lambda: case != "inactive")
    if case == "missing_active":
        del section.get_is_active
    track = NS(get_class=lambda: NS(get_name=lambda: scalar.ACTION_CLASSES[kind]),
               get_property_name=lambda: name,
               get_property_path=lambda: "Wrong" if case == "wrong_path" else name)
    sequence = NS(get_playback_end=lambda: 24)
    binding = NS()
    tracks = [track, track] if case == "duplicate" else [track]
    if case == "missing_track":
        tracks = []
    reader = NS(_find_actor=lambda label: actor, _bindings=lambda seq: [binding],
                _binding_tracks=lambda bind: tracks,
                _bound_object=lambda seq, bind: None if case == "unresolved" else target,
                _sections=lambda item: [section],
                _section_range=lambda item: (0, 23 if case == "wrong_range" else 24),
                _frame_time_value=lambda time: time.frame)
    api = NS(Actor=Actor, MovieSceneTimeUnit=NS(DISPLAY_RATE="display"),
             RichCurveInterpMode=NS(RCIM_LINEAR="linear"))
    return action, sequence, api, reader, lambda item: [NS(get_keys=lambda: [key])]


@pytest.mark.parametrize("kind", ["property_float", "property_bool", "actor_visibility"])
def test_property_values_and_visibility_inversion(kind):
    result = scalar.observe(*fixture(kind, "valid"))
    assert result["status"] == "PASS"
    if kind == "actor_visibility":
        assert result["observed"]["keys"] == [{"frame": 0, "value": False}]


@pytest.mark.parametrize("case,status", [
    ("wrong_value", "FAIL"), ("wrong_frame", "FAIL"), ("subframe", "FAIL"),
    ("wrong_interpolation", "FAIL"), ("inactive", "FAIL"), ("wrong_path", "FAIL"),
    ("duplicate", "FAIL"), ("missing_track", "FAIL"), ("wrong_range", "FAIL"),
    ("unresolved", "INCOMPLETE"), ("missing_active", "INCOMPLETE"),
])
def test_property_observation_fails_closed(case, status):
    assert scalar.observe(*fixture("property_float", case))["status"] == status


@pytest.mark.parametrize("error", [RuntimeError, AttributeError, TypeError, KeyError, OSError, OverflowError])
def test_native_channel_api_failure_remains_incomplete(error):
    action, sequence, api, reader, _channels = fixture("property_float", "valid")

    def unavailable(_section):
        raise error("Native channel evidence unavailable.")

    result = scalar.observe(action, sequence, api, reader, unavailable)
    assert result["status"] == "INCOMPLETE"
    assert "Native channel evidence unavailable." in result["reason"]
