"""Offline boundary with the Knowledge Manager. No executable content is imported."""

from __future__ import annotations

from .compiler import DIGEST, digest

# Documents can invalidate support. Enabling new operations requires review.
IMPACT = {
    "unity": {"sine"},
    "unreal": {"sine", "cosine", "multiply", "add", "subtract", "one_minus", "lerp"},
    "commands": None,
}


def changes(knowledge, baseline, current):
    sources = knowledge["evidence"]
    for manifest in (baseline, current):
        if set(manifest) != set(sources):
            raise ValueError("Incomplete documentation manifest")
        for name, row in manifest.items():
            if (
                row["url"] != sources[name]
                or not row["version"]
                or not DIGEST.fullmatch(row["normalized_sha256"])
            ):
                raise ValueError("Invalid documentation source, version or digest")
    changed = sorted(k for k in sources if baseline[k] != current[k])
    affected = set()
    for key in changed:
        affected.update(IMPACT[key] or knowledge["operations"])
    return {
        "kind": "cedx.evidence.1",
        "knowledge": digest(knowledge),
        "reviewed": digest(baseline),
        "observed": digest(current),
        "changed": changed,
        "requires_revalidation": sorted(affected),
    }
