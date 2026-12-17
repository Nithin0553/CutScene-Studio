"""Prepare a CED-X review offline. Does not write to either engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.studio.cedx.compiler import PINS, compile_graph, digest
from packages.studio.cedx.session import cpu_check, prepare, read, verify_source


def graphviz(plan):
    lines = ["digraph Material {", "rankdir=LR;"]
    for index, cmd in enumerate(plan["commands"]):
        lines.append(f'n{index} [label="{cmd["source"]} / {cmd["kind"]}"];')
        for slot, prior in enumerate(cmd["inputs"]):
            lines.append(f'n{prior} -> n{index} [label="{slot}"];')
    for name, ref in plan["outputs"].items():
        lines.append(f"n{ref} -> {name};")
    return "\n".join([*lines, "}"]) + "\n"


def demo(agent=None):
    graph = {
        "nodes": [
            {"id": "time", "op": "time"},
            {"id": "speed", "op": "scalar", "value": 2.5},
            {"id": "phase", "op": "multiply", "inputs": ["time", "speed"]},
            {"id": "wave", "op": "sine", "inputs": ["phase"]},
            {"id": "intensity", "op": "scalar", "value": 3},
            {"id": "glow", "op": "multiply", "inputs": ["wave", "intensity"]},
            {"id": "tint", "op": "color", "value": [0.4, 0.6, 0.9]},
            {"id": "emission", "op": "multiply", "inputs": ["glow", "tint"]},
            {"id": "diffuse", "op": "texture", "value": "a" * 64},
        ],
        "outputs": {"BaseColor": "diffuse", "EmissiveColor": "emission"},
    }
    plan = compile_graph(graph, PINS, agent=agent)
    if plan["status"] != "BLOCKED":
        cpu_check(graph, plan)
    return {"kind": "cedx.simulation", "attempts": [plan], "status": plan["status"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--snapshot", type=Path)
    group.add_argument("--demo", action="store_true")
    parser.add_argument("--unity-project", type=Path)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--documents", type=Path)
    parser.add_argument("--textures", type=Path)
    parser.add_argument("--experience", type=Path)
    parser.add_argument("--ollama", metavar="MODEL")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.demo and not (args.unity_project and args.target):
        parser.error("--snapshot requires --unity-project and --target")
    if args.experience and args.ollama:
        parser.error("Choose one preference source per review")
    try:
        agent = None
        if args.ollama:
            from packages.studio.ollama_provider import OllamaProvider
            from packages.studio.transfer_agent import TransferAgent

            agent = TransferAgent(OllamaProvider(model=args.ollama))
        if args.demo:
            result = demo(agent)
        else:
            snapshot = read(args.snapshot)
            verify_source(snapshot, args.unity_project)
            result = prepare(
                snapshot,
                read(args.target),
                agent=agent,
                documents=read(args.documents) if args.documents else None,
                textures=read(args.textures) if args.textures else None,
                experience=read(args.experience) if args.experience else None,
            )
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "review.json").write_text(
            json.dumps(result, indent=2, allow_nan=False), encoding="utf-8"
        )
        for i, plan in enumerate(result["attempts"]):
            if plan["commands"]:
                (args.out / f"attempt-{i}.dot").write_text(graphviz(plan), encoding="utf-8")
        print(result["status"], result["kind"], "review SHA-256", digest(result))
        return 2 if result["status"] == "BLOCKED" else 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ImportError,
        OverflowError,
    ) as exc:
        print("BLOCKED", str(exc), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
