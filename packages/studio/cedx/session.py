"""Reproducible material preparation, native replay and bounded feedback."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from packages.cinetwin.material_probe import PHASES, compare

from .compiler import KNOWLEDGE, compile_graph, digest, simulate
from .evidence import changes
from .unity import extract


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def file_sha(path):
    with Path(path).open("rb") as stream:
        return (
            hashlib.file_digest(stream, "sha256").hexdigest()
            if hasattr(hashlib, "file_digest")
            else hashlib.sha256(stream.read()).hexdigest()
        )


def verify_source(snapshot, project):
    root = Path(project).resolve(strict=True)
    fingerprint = hashlib.sha256(root.as_posix().rstrip("/").lower().encode()).hexdigest()
    if snapshot["project"] != "sha256:" + fingerprint:
        raise ValueError("Unity project changed")
    for name, ext in (("material", ".mat"), ("graph", ".shadergraph")):
        path = (root / snapshot[name + "_path"]).resolve(strict=True)
        if not path.is_relative_to(root / "Assets") or path.suffix.lower() != ext:
            raise ValueError("Source asset must be under Assets")
        meta = Path(str(path) + ".meta")
        if file_sha(path) != snapshot[name + "_sha256"] or not re.search(
            r"(?m)^guid: " + re.escape(snapshot[name + "_guid"]) + "$",
            meta.read_text(encoding="utf-8-sig"),
        ):
            raise ValueError("Stale Unity asset or GUID")
        if name == "graph" and path.read_bytes().decode("utf-8-sig") != snapshot["graph_text"]:
            raise ValueError("Graph content differs from Unity file")


def cpu_check(graph, plan):
    textures = {x["value"]: [0.21, 0.56, 0.86] for x in graph["nodes"] if x["op"] == "texture"}
    for t in PHASES:
        src, dst = simulate(graph, plan, t, {"_Phase": t}, textures)
        for port, expected in src.items():
            for a, b in zip(expected, dst[port], strict=True):
                if not (math.isfinite(a) and math.isclose(a, b, abs_tol=1e-6, rel_tol=1e-6)):
                    raise ValueError("CPU semantic comparison failed")


def prepare(
    snapshot,
    target,
    *,
    agent=None,
    selections=None,
    textures=None,
    experience=None,
    program=None,
    documents=None,
):
    """Plan a primary and up to two explicit alternatives for review before writes."""
    graph = extract(snapshot)
    version = ".".join(target["version"].split(".")[:2])
    if version not in read(KNOWLEDGE)["unreal_minor"]:
        graph["limitations"].append("Unreviewed Unreal version")
    if target.get("kind") != "cedx.unreal.1":
        raise ValueError("Missing Unreal capability probe")
    context = {
        "snapshot": digest(snapshot),
        "target": digest(target),
        "knowledge": digest(read(KNOWLEDGE)),
        "textures": textures or {},
    }
    if documents is not None:
        impact = changes(read(KNOWLEDGE), documents["reviewed"], documents["observed"])
        context["documents"] = documents
        affected = {n["op"] for n in graph["nodes"]} & set(impact["requires_revalidation"])
        if affected:
            graph["limitations"].append(
                "Changed documentation requires review for " + ", ".join(sorted(affected))
            )
    required = {n["value"] for n in graph["nodes"] if n["op"] == "texture" and n.get("value")}
    if required != context["textures"].keys():
        graph["limitations"].append("Require one Unreal texture path per Unity source SHA-256")
    if experience is not None:
        if (
            experience["context"] != context
            or experience["probe"]["status"] != "VERIFIED"
            or experience["probe"] != compare(*experience["traces"])
        ):
            raise ValueError("Experience is stale or lacks passing phase evidence")
        # Only a preference. Recompile and repeat all native checks on every run.
        selections = [experience["selection"]]
        program = experience["program"]
    attempts = []
    choices = selections[0] if selections else None
    initial = compile_graph(
        graph, target["operations"], choices=choices, agent=agent, program=program
    )
    result = {
        "kind": "cedx.review.1",
        "context": context,
        "inventory": graph["inventory"],
        "unlit": graph["unlit"],
        "attempts": attempts,
        "status": initial["status"],
    }
    attempts.append(initial)
    if initial["status"] == "BLOCKED":
        return result
    if experience is not None:
        measured, traces = verify_phase(graph, snapshot, initial, experience["traces"][2])
        if measured != experience["probe"] or traces != experience["traces"]:
            raise ValueError("Experience differs from original Unity evidence")
    cpu_check(graph, initial)
    for op, selected in initial["selections"].items():
        if len(attempts) >= 3:
            break
        options = next(r["candidates"] for r in initial["findings"] if r["op"] == op)
        if len(options) > 1:
            other = next(x for x in options if x != selected)
            variant = compile_graph(
                graph,
                target["operations"],
                program=initial["program"],
                choices=dict(initial["selections"], **{op: other}),
            )
            cpu_check(graph, variant)
            attempts.append(variant)
    return result


def replay(snapshot, target, review, approval):
    if not approval or digest(review) != approval or review["status"] != "UNVERIFIED":
        raise ValueError("Missing exact approval or blocked review")
    reference = prepare(
        snapshot,
        target,
        selections=[review["attempts"][0]["selections"]],
        textures=review["context"]["textures"],
        program=review["attempts"][0]["program"],
        documents=review["context"].get("documents"),
    )
    if digest(reference) != approval:
        raise ValueError("Source, target, commands or knowledge changed since review")
    return reference


def verify_phase(graph, snapshot, plan, observed):
    if not graph["unlit"] or any(n["op"] in ("time", "texture") for n in graph["nodes"]):
        return {
            "status": "UNVERIFIED",
            "reason": "Needs matched clock, UV or lighting evidence",
        }, []
    expected = [simulate(graph, plan, 0, {"_Phase": x})[0]["EmissiveColor"] for x in PHASES]
    source = [[c[k] for k in "rgb"] for c in snapshot.get("probes", [])]
    traces = [expected, source, observed]
    return compare(*traces), traces


def run(review, snapshot, execute):
    """Only the editor adapter may call this after replay and native preflight."""
    graph = extract(snapshot)
    report = {
        "status": "FAILED",
        "attempts": [],
        "full_material_verified": False,
        "review_sha256": digest(review),
    }
    for index, plan in enumerate(review["attempts"]):
        row = {"index": index, "selection": plan["selections"]}
        report["attempts"].append(row)
        try:
            row.update(execute(index, plan))
            if row["errors"]:
                continue
            probe, traces = verify_phase(graph, snapshot, plan, row.pop("observed", []))
            row["probe"] = probe
            if probe["status"] == "FAILED":
                continue
            report["status"] = "UNVERIFIED"
            if probe["status"] == "VERIFIED":
                report["experience"] = {
                    "context": review["context"],
                    "selection": plan["selections"],
                    "probe": probe,
                    "traces": traces,
                    "program": plan["program"],
                }
            break
        except Exception as exc:  # noqa: BLE001 - editor boundary, retain evidence
            row["error"] = str(exc)
            break  # Unknown editor or persistence failure. Do not mutate again.
    return report
