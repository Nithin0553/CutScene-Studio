"""A deliberately narrow equivalence test for unlit, scalar-driven RGB."""

from __future__ import annotations

import math

PHASES = (0, 0.25, 0.5, 1, 1.5, 2, 3)
ABS_TOLERANCE = 0.005


def compare(expected, source, target):
    """Compare paired native captures to each other AND an independent CPU oracle."""
    result = {
        "scope": "unlit_phase_rgb",
        "phases": list(PHASES),
        "status": "UNVERIFIED",
        "tolerance": ABS_TOLERANCE,
        "full_material_verified": False,
    }
    for trace in (expected, source, target):
        if len(trace) != len(PHASES) or any(
            len(rgb) != 3 or not all(type(v) in (int, float) and math.isfinite(v) for v in rgb)
            for rgb in trace
        ):
            return dict(result, reason="Incomplete or non-finite RGB capture")
    if max(max(c) - min(c) for c in zip(*expected)) <= 4 * ABS_TOLERANCE:
        return dict(result, reason="Insufficient variation to identify phase response")
    errors = [
        max(max(values) - min(values) for values in zip(a, b, c))
        for a, b, c in zip(expected, source, target)
    ]
    return dict(
        result,
        status="VERIFIED" if max(errors) <= ABS_TOLERANCE else "FAILED",
        max_error=max(errors),
        errors=errors,
    )
