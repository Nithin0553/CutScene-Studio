"""Native track conformance for explicit scalar and visual-only activation actions."""
from __future__ import annotations

import math

ACTION_CLASSES = {
    "property_float": "MovieSceneFloatTrack",
    "property_bool": "MovieSceneBoolTrack",
    "actor_visibility": "MovieSceneVisibilityTrack",
}


def _class_name(obj):
    return str(obj.get_class().get_name())


def _object_path(obj):
    path = str(obj.get_path_name())
    if not path.startswith("/"):
        raise ValueError("Native bound object path unavailable.")
    return path


def _target(actor, action, api):
    if action["kind"] == "actor_visibility":
        return actor, "bHidden", "bHidden"
    klass = getattr(api, action["target_class"], None)
    if klass is None:
        raise RuntimeError("Native target property class unavailable.")
    if action["target_scope"] == "actor":
        if not isinstance(actor, klass):
            raise ValueError("Mapped actor class differs.")
        target = actor
    elif action["target_scope"] == "component":
        components = list(actor.get_components_by_class(klass))
        if len(components) != 1:
            raise ValueError("Mapped property component is missing or ambiguous.")
        target = components[0]
    else:
        raise ValueError("Invalid native property scope.")
    return target, action["target_property_name"], action["target_property_path"]


def _key(key, api, reader, *, numeric):
    time = key.get_time(api.MovieSceneTimeUnit.DISPLAY_RATE)
    subframe = getattr(time, "sub_frame", None)
    if subframe is None:
        raise RuntimeError("Native key subframe evidence unavailable.")
    if not math.isfinite(float(subframe)) or abs(float(subframe)) > 1e-7:
        raise ValueError("Unexpected subframe property key.")
    frame, value = reader._frame_time_value(time), key.get_value()
    if numeric:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("Invalid native numeric property value.")
        mode = key.get_interpolation_mode()
        linear = getattr(getattr(api, "RichCurveInterpMode", None), "RCIM_LINEAR", None)
        if linear is None:
            raise RuntimeError("Native linear interpolation evidence unavailable.")
        if mode != linear:
            raise ValueError("Native scalar key interpolation differs from linear.")
    elif type(value) is not bool:
        raise ValueError("Native Boolean property key has wrong type.")
    return {"frame": frame, "value": value}


def _expected_keys(action):
    if action["kind"] == "actor_visibility":
        # MovieSceneVisibilityTrack channels store visibility, not bHidden.
        return [{"frame": row["frame"], "value": not row["hidden"]} for row in action["keys"]]
    return action["keys"]


def _same_keys(expected, actual, *, numeric):
    if len(expected) != len(actual):
        return False
    for wanted, observed in zip(expected, actual, strict=True):
        if wanted["frame"] != observed["frame"]:
            return False
        a, b = wanted["value"], observed["value"]
        if numeric:
            if not math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6):
                return False
        elif a is not b:
            return False
    return True


def observe(action, sequence, api, reader, channel_reader):
    """Resolve the exact actual target and enumerate native property writers.

    No matching by display labels or inferred component names. Unknown native
    APIs and unresolved candidate bindings cannot be counted as a pass.
    """
    row = {"status": "INCOMPLETE", "kind": action["kind"],
           "entity": action.get("entity_name"), "observed": None}
    try:
        actor = reader._find_actor(action["actor_label"])
        target, name, path = _target(actor, action, api)
        identity = _object_path(target)
        matches = []
        unresolved = False
        for binding in reader._bindings(sequence):
            for track in reader._binding_tracks(binding):
                kind = _class_name(track)
                if kind not in ACTION_CLASSES.values():
                    continue
                obj = reader._bound_object(sequence, binding)
                if obj is None:
                    unresolved = True
                    continue
                if _object_path(obj) != identity:
                    continue
                observed_name = str(track.get_property_name())
                observed_path = str(track.get_property_path())
                if observed_name == name or observed_path == path:
                    matches.append((track, kind, observed_name, observed_path))
        if unresolved:
            raise RuntimeError("Native property binding object unresolved.")
        if len(matches) != 1:
            raise ValueError("Expected exactly one native property writer; found " + str(len(matches)))
        track, kind, observed_name, observed_path = matches[0]
        row["observed"] = {"object_path": identity, "track_class": kind,
                           "property_name": observed_name, "property_path": observed_path}
        if (kind != ACTION_CLASSES[action["kind"]] or observed_name != name or observed_path != path):
            raise ValueError("Native property track class or path differs.")
        sections = reader._sections(track)
        if len(sections) != 1:
            raise ValueError("Expected exactly one native property section.")
        section = sections[0]
        bounds = reader._section_range(section)
        row["observed"]["section_range"] = list(bounds)
        if tuple(bounds) != (0, int(sequence.get_playback_end())):
            raise ValueError("Native property section range differs.")
        active = getattr(section, "get_is_active", None)
        if not callable(active):
            active = getattr(section, "is_active", None)
        if not callable(active):
            raise TypeError("Native property section activation evidence unavailable.")
        if active() is not True:
            raise ValueError("Native property section inactive.")
        channels = channel_reader(section)
        if len(channels) != 1:
            raise ValueError("Expected exactly one native property channel.")
        numeric = action["kind"] == "property_float"
        keys = sorted((_key(key, api, reader, numeric=numeric)
                       for key in channels[0].get_keys()), key=lambda item: item["frame"])
        row["observed"]["keys"] = keys
        if not _same_keys(_expected_keys(action), keys, numeric=numeric):
            raise ValueError("Native property key times or values differ.")
        row["status"] = "PASS"
    except ValueError as exc:
        row.update(status="FAIL", reason=str(exc))
    except (AttributeError, RuntimeError, TypeError, LookupError, OSError, OverflowError) as exc:
        row.update(status="INCOMPLETE", reason=str(exc))
    return row


def capture(sequence_path, plan, api, reader):
    import unreal_compat

    sequence = api.load_asset(sequence_path)
    if sequence is None:
        raise RuntimeError("Native sequence unavailable for scalar readback.")
    return [
        {"action_index": index, **observe(action, sequence, api, reader,
                                          unreal_compat.get_section_channels)}
        for index, action in enumerate(plan["actions"])
        if action["kind"] in ACTION_CLASSES
    ]
