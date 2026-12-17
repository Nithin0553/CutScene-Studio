"""Prove a proposed Lerp rewrite by comparing polynomial coefficients.

Input indices 0, 1, 2 represent A, B, T. Each subsequent instruction may
reference only earlier results. No interpreter or native code is exposed.
"""

from __future__ import annotations

import json
from collections import defaultdict

BINARY = ("Add", "Subtract", "Multiply")


def prove(program, available):
    if not isinstance(program, list) or not 1 <= len(program) <= 5:
        raise ValueError("Expected one to five instructions")
    terms = [{(i,): 1} for i in range(3)]
    trees = [0, 1, 2]
    for row in program:
        if not isinstance(row, dict) or set(row) != {"op", "a", "b"}:
            raise ValueError("Unexpected instruction fields")
        op, a, b = row["op"], row["a"], row["b"]
        if (
            op not in BINARY
            or op not in available
            or any(type(i) is not int or not 0 <= i < len(terms) for i in (a, b))
        ):
            raise ValueError("Unsupported operation or forward reference")
        result = defaultdict(int)
        if op == "Multiply":
            for x, c in terms[a].items():
                for y, d in terms[b].items():
                    result[tuple(sorted(x + y))] += c * d
        else:
            result.update(terms[a])
            for x, c in terms[b].items():
                result[x] += c if op == "Add" else -c
        terms.append({k: v for k, v in result.items() if v})
        trees.append([op, trees[a], trees[b]])
    if terms[-1] != {(0,): 1, (1, 2): 1, (0, 2): -1}:
        raise ValueError("Polynomial does not equal A + (B - A) * T")
    return trees[-1]


def propose(provider, available):
    from packages.studio.ollama_provider import OllamaError

    ops = sorted(set(BINARY) & set(available))
    if not ops:
        raise ValueError("No arithmetic capabilities")
    index = {"type": "integer", "minimum": 0, "maximum": 6}
    step = {
        "type": "object",
        "properties": {"op": {"enum": ops}, "a": index, "b": index},
        "required": ["op", "a", "b"],
        "additionalProperties": False,
    }
    schema = {
        "type": "object",
        "properties": {"steps": {"type": "array", "items": step, "minItems": 1, "maxItems": 5}},
        "required": ["steps"],
        "additionalProperties": False,
    }
    prompt = (
        "Build Unity Lerp A+(B-A)*T from Unreal binary material expressions "
        f"{ops}. Inputs A=0 B=1 T=2. Result indices start at 3. "
        "Each step takes previous indices a and b. Last step is output. JSON only."
    )
    for attempt in range(2):
        try:
            steps = provider.generate(prompt, schema).data["steps"]
            prove(steps, ops)
            return steps
        except OllamaError as exc:
            raise ValueError("Local synthesis unavailable") from exc
        except ValueError as exc:
            if attempt:
                raise
            prompt += f" Previous candidate {json.dumps(steps)} failed: {exc}. Correct it."
