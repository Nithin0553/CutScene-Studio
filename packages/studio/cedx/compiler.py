"""Compile a Source Sense expression DAG into bounded Unreal editor commands.

Each expansion is a tree of allowlisted operations referencing input slots by
index. Source nodes can be shared. The editor repeats compilation on approval.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from .synthesis import prove

KNOWLEDGE = Path(__file__).with_name("knowledge.json")
ARITY = {
    "lerp": 3,
    "scalar": 0,
    "parameter": 0,
    "color": 0,
    "time": 0,
    "texture": 0,
    "multiply": 2,
    "add": 2,
    "subtract": 2,
    "one_minus": 1,
    "sine": 1,
    "cosine": 1,
}
PINS = {
    "LinearInterpolate": ("A", "B", "Alpha"),
    "Constant": (),
    "Constant3Vector": (),
    "ScalarParameter": (),
    "TextureSample": (),
    "Time": (),
    "Sine": ("",),
    "SineRadians": ("",),
    "Cosine": ("",),
    "OneMinus": ("",),
    "Multiply": ("A", "B"),
    "Add": ("A", "B"),
    "Subtract": ("A", "B"),
}
IDENTIFIER = re.compile(r"[A-Za-z0-9_]{1,80}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def digest(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def number(value):
    return type(value) in (int, float) and abs(value) <= 1e12


def valid_value(op, v):
    if op == "scalar":
        return number(v)
    if op == "color":
        return isinstance(v, list) and len(v) == 3 and all(map(number, v))
    if op == "parameter":
        return (
            isinstance(v, dict)
            and set(v) == {"name", "default"}
            and isinstance(v["name"], str)
            and IDENTIFIER.fullmatch(v["name"])
            and number(v["default"])
        )
    if op == "texture":
        return isinstance(v, str) and DIGEST.fullmatch(v)
    return v is None


def primitives(tree):
    yield tree[0]
    for child in tree[1:]:
        if isinstance(child, list):
            yield from primitives(child)


def expand(commands, source, tree, inputs, value):
    """Emit children first. No source or model string is interpreted as code."""
    kind = tree[0]
    args = tree[1:]
    command = {"kind": kind, "source": source, "inputs": []}
    if kind in {"Constant", "Constant3Vector", "ScalarParameter", "TextureSample"}:
        (payload,) = args
        command["value"] = value if payload == "$value" else payload
    else:
        if len(args) != len(PINS[kind]):
            raise ValueError("Wrong expansion arity")
        for child in args:
            index = (
                inputs[child]
                if type(child) is int
                else expand(commands, source, child, inputs, value)
            )
            command["inputs"].append(index)
    commands.append(command)
    return len(commands) - 1


def compile_graph(graph, capabilities, *, choices=None, agent=None, rejected=None, program=None):
    """Return diagnostics even for disconnected, unknown and malformed nodes."""
    knowledge = json.loads(KNOWLEDGE.read_text(encoding="utf-8"))
    available = set(capabilities) & PINS.keys()
    knowledge_sha = digest(knowledge)
    synthesis_failure = None
    if agent is not None and any(n.get("op") == "lerp" for n in graph["nodes"]):
        try:
            program = agent.synthesize_lerp(available)
        except ValueError as exc:
            synthesis_failure = str(exc)
    if program is not None:
        knowledge["operations"]["lerp"]["recipes"]["synthesized"] = prove(program, available)
    choices = choices or {}
    rejected = rejected or {}
    rows = graph["nodes"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2048:
        raise ValueError("Expected 1 to 2048 source nodes")
    findings = []
    problems = list(graph.get("limitations", []))
    result = {
        "schema": "cedx.material.1",
        "source_sha256": digest(graph),
        "program": program,
        "knowledge_sha256": knowledge_sha,
        "knowledge_revision": knowledge["revision"],
        "capabilities": sorted(available),
        "findings": findings,
        "problems": problems,
        "status": "BLOCKED",
        "commands": [],
        "outputs": {},
        "selections": {},
        "native_verified": False,
    }
    if synthesis_failure:
        result["synthesis_diagnostic"] = synthesis_failure
        problems.append("Agent composition failed proof or inference")
    by_id, deps, eligible = {}, {}, {}
    for i, row in enumerate(rows):
        key, op = row.get("id"), row.get("op")
        finding = {"index": i, "id": key, "op": op, "status": "BLOCKED"}
        findings.append(finding)
        inputs = row.get("inputs", [])
        if not isinstance(key, str) or not IDENTIFIER.fullmatch(key) or key in by_id:
            finding["reason"] = "Invalid or duplicate source identity"
            continue
        by_id[key] = row
        if not isinstance(op, str) or op not in ARITY:
            finding.update(status="UNSUPPORTED", reason="No reviewed behavior or implementation")
            continue
        if (
            not isinstance(inputs, list)
            or len(inputs) != ARITY[op]
            or not all(isinstance(x, str) for x in inputs)
            or not valid_value(op, row.get("value"))
        ):
            finding["reason"] = "Invalid input ports or value"
            continue
        deps[key] = inputs
        info = knowledge["operations"][op]
        recipes = {
            name: tree
            for name, tree in info["recipes"].items()
            if set(primitives(tree)) <= available and name not in rejected.get(op, ())
        }
        finding.update(meaning=info["meaning"], candidates=list(recipes))
        if not recipes:
            finding["reason"] = "No remaining implementation on this target"
            continue
        eligible[op] = recipes
        finding["status"] = "CANDIDATE"
    outputs = graph.get("outputs", {})
    if (
        not isinstance(outputs, dict)
        or not outputs
        or set(outputs) - {"BaseColor", "EmissiveColor"}
        or any(not isinstance(k, str) or k not in by_id for k in outputs.values())
    ):
        problems.append("Missing or invalid material outputs")
    if any(dep not in by_id for inputs in deps.values() for dep in inputs):
        problems.append("Dangling source connection")
    try:
        order = tuple(TopologicalSorter(deps).static_order())
    except CycleError:
        problems.append("Cyclic shader graph")
    if problems or any(r["status"] != "CANDIDATE" for r in findings):
        return result
    if set(choices) - eligible.keys():
        raise ValueError("Extraneous mapping choices")
    # Ask once per distinct behavior, independent of project size and names.
    for op, recipes in sorted(eligible.items()):
        choice = choices.get(op, next(iter(recipes)))
        if op == "lerp" and program and op not in choices:
            choice = "synthesized"
        elif agent is not None and len(recipes) > 1 and op not in choices:
            from packages.studio.transfer_agent import MappingCandidate

            reason = knowledge["operations"][op]["meaning"]
            options = tuple(
                MappingCandidate(name, op, f"{reason} Plan {tree}"[:240])
                for name, tree in recipes.items()
            )
            decision = agent.select_mapping(op, options)
            choice = decision.mapping_id if decision.status == "proposed" else None
            if choice not in recipes:
                problems.append(f"{op}: {decision.reason}")
                return result
        if choice not in recipes:
            raise ValueError("Unapproved material implementation")
        result["selections"][op] = choice
    refs = {}
    for key in order:
        row = by_id[key]
        op = row["op"]
        tree = eligible[op][result["selections"][op]]
        refs[key] = expand(
            result["commands"], key, tree, [refs[x] for x in deps[key]], row.get("value")
        )
    result["outputs"] = {port: refs[key] for port, key in outputs.items()}
    result["status"] = "UNVERIFIED"
    for finding in findings:
        finding.update(status="UNVERIFIED", command=refs[finding["id"]])
    return result


def simulate(graph, plan, seconds, parameters=None, textures=None):
    """Independent CPU oracle and emitted-command evaluation. Never native evidence."""
    parameters, textures = parameters or {}, textures or {}

    def evaluate(op, args, value):
        if op in ("Constant", "scalar"):
            return [value] * 3
        if op in ("Constant3Vector", "color"):
            return value
        if op in ("Time", "time"):
            return [seconds] * 3
        if op in ("parameter", "ScalarParameter"):
            return [parameters.get(value["name"], value["default"])] * 3
        if op in ("texture", "TextureSample"):
            return textures[value]
        functions = {
            "LinearInterpolate": lambda a, b, t: a + (b - a) * t,
            "lerp": lambda a, b, t: a * (1 - t) + b * t,
            "sine": math.sin,
            "cosine": math.cos,
            "SineRadians": math.sin,
            "Sine": lambda x: math.sin(math.tau * x),
            "Cosine": lambda x: math.cos(math.tau * x),
            "Multiply": lambda a, b: a * b,
            "Add": lambda a, b: a + b,
            "Subtract": lambda a, b: a - b,
            "OneMinus": lambda x: 1 - x,
        }
        aliases = {
            "multiply": "Multiply",
            "add": "Add",
            "subtract": "Subtract",
            "one_minus": "OneMinus",
        }
        return [functions[aliases.get(op, op)](*values) for values in zip(*args, strict=True)]

    source, target = {}, []
    nodes = {n["id"]: n for n in graph["nodes"]}
    for key in TopologicalSorter({k: n.get("inputs", []) for k, n in nodes.items()}).static_order():
        row = nodes[key]
        source[key] = evaluate(
            row["op"], [source[i] for i in row.get("inputs", [])], row.get("value")
        )
    for cmd in plan["commands"]:
        target.append(evaluate(cmd["kind"], [target[i] for i in cmd["inputs"]], cmd.get("value")))
    return (
        {k: source[v] for k, v in graph["outputs"].items()},
        {k: target[v] for k, v in plan["outputs"].items()},
    )
