"""Read Unity Shader Graph MultiJson without loading assemblies or HLSL."""

from __future__ import annotations

import json
import re

from .compiler import DIGEST, KNOWLEDGE

PREFIX = "UnityEditor.ShaderGraph."
# Ordered input slot numbers and legal output slot.
PORTS = {
    "LerpNode": ("lerp", (0, 1, 2), 3),
    "TimeNode": ("time", (), 0),
    "SineNode": ("sine", (0,), 1),
    "CosineNode": ("cosine", (0,), 1),
    "OneMinusNode": ("one_minus", (0,), 1),
    "MultiplyNode": ("multiply", (0, 1), 2),
    "AddNode": ("add", (0, 1), 2),
    "SubtractNode": ("subtract", (0, 1), 2),
    "ColorNode": ("color", (), 0),
    "Vector1Node": ("scalar", (), 0),
    "PropertyNode": ("parameter", (), 0),
    "SampleTexture2DNode": ("texture", (1,), 0),
}
OUTPUTS = {
    "SurfaceDescription.BaseColor": "BaseColor",
    "SurfaceDescription.Emission": "EmissiveColor",
}


def objects(text):
    if len(text) > 16_000_000:
        raise ValueError("Shader Graph exceeds source limit")
    decoder = json.JSONDecoder()
    position = 0
    result = {}
    while position < len(text):
        if text[position].isspace() or text[position] == "\ufeff":
            position += 1
            continue
        row, position = decoder.raw_decode(text, position)
        key = row["m_ObjectId"]
        if not key or key in result:
            raise ValueError("Invalid or duplicate Shader Graph object")
        result[key] = row
    return result


def extract(snapshot):
    if snapshot["kind"] != "cedx.unity.material.1":
        raise ValueError("Wrong Unity snapshot")
    for field in ("graph_sha256", "material_sha256"):
        if not DIGEST.fullmatch(snapshot[field]):
            raise ValueError("Missing source digest")
    if not re.fullmatch("sha256:[0-9a-f]{64}", snapshot["project"]):
        raise ValueError("Missing project identity")
    for field in ("material_guid", "graph_guid"):
        if (
            not re.fullmatch("[0-9a-f]{32}", snapshot[field])
            or snapshot[field] not in snapshot["dependencies"]
        ):
            raise ValueError("Incomplete Unity dependency identity")
    data = objects(snapshot["graph_text"])
    (root,) = [n for n in data.values() if n["m_Type"] == PREFIX + "GraphData"]
    nodes = {ref["m_Id"]: data[ref["m_Id"]] for ref in root["m_Nodes"]}
    if len(nodes) != len(root["m_Nodes"]):
        raise ValueError("Duplicate node reference")
    types = {k: v["m_Type"].removeprefix(PREFIX) for k, v in nodes.items()}
    issues, notes, records, outputs = [], [], [], {}
    if (
        int(snapshot["package"].split(".")[0])
        not in json.loads(KNOWLEDGE.read_text())["shader_graph_major"]
    ):
        issues.append("Unreviewed Shader Graph version")
    if not (snapshot.get("pipeline") or "").endswith(".UniversalRenderPipelineAsset"):
        issues.append("Only URP targets reviewed")
    if root.get("m_Keywords") or root.get("m_Dropdowns"):
        issues.append("Keyword or dropdown variants require analysis")
    targets = [data[r["m_Id"]] for r in root.get("m_ActiveTargets", [])]
    unlit = False
    if len(targets) != 1 or not targets[0]["m_Type"].endswith(".UniversalTarget"):
        issues.append("Expected one UniversalTarget")
    else:
        target = targets[0]
        sub = data[target["m_ActiveSubTarget"]["m_Id"]]["m_Type"].split(".")[-1]
        unlit = sub == "UniversalUnlitSubTarget"
        if sub not in ("UniversalLitSubTarget", "UniversalUnlitSubTarget") or (
            target.get("m_SurfaceType", 0)
            or target.get("m_AlphaClip")
            or target.get("m_AllowMaterialOverride")
        ):
            issues.append("Unsupported surface, clipping or material override")
    incoming = {key: {} for key in nodes}
    for edge in root["m_Edges"]:
        a, b = edge["m_OutputSlot"], edge["m_InputSlot"]
        src, dst = a["m_Node"]["m_Id"], b["m_Node"]["m_Id"]
        slot = b["m_SlotId"]
        if src not in nodes or dst not in nodes or slot in incoming[dst]:
            issues.append("Dangling or multiply driven port")
            continue
        if types[src] in PORTS and a["m_SlotId"] != PORTS[types[src]][2]:
            issues.append(f"{src}: unsupported output channel")
        incoming[dst][slot] = src
    props = {p["name"]: p for p in snapshot["properties"]}
    texture_refs = {}
    for key, row in nodes.items():
        if types[key] == "PropertyNode":
            prop = data[row["m_Property"]["m_Id"]]
            name = prop.get("m_OverrideReferenceName") or prop.get("m_DefaultReferenceName")
            value = props.get(name, {})
            if value.get("kind") == "Texture" and value.get("uv0_color"):
                texture_refs[key] = value.get("texture_sha256")
    for key, row in nodes.items():
        kind, edges = types[key], incoming[key]
        note = {"id": key, "type": kind}
        notes.append(note)
        if kind == "BlockNode":
            label = row.get("m_SerializedDescriptor")
            note.update(block=label, state="DEFAULT" if not edges else "CONNECTED")
            if not edges:
                continue
            port = OUTPUTS.get(label)
            if unlit and port == "BaseColor":
                port = "EmissiveColor"
            if not port or port in outputs or set(edges) != {0}:
                issues.append(f"{key}: unsupported or ambiguous block {label}")
            else:
                outputs[port] = edges[0]
            continue
        if key in texture_refs:
            note["state"] = "TEXTURE_REFERENCE"
            if not any(key in v.values() for v in incoming.values()):
                issues.append(f"{key}: unused texture dependency")
            continue
        op, slots, _ = PORTS.get(kind, ("unknown." + kind, (), None))
        record = {"id": key, "op": op, "inputs": []}
        records.append(record)
        note["state"] = "EXPRESSION"
        if set(edges) != set(slots):
            issues.append(f"{key}: implicit or unsupported input ports")
            continue
        if kind == "SampleTexture2DNode":
            if row.get("m_TextureType", 0) or row.get("m_MipSamplingMode", 0):
                issues.append(f"{key}: non-default texture sampling")
            record["value"] = texture_refs.get(edges[1])
        elif kind == "PropertyNode":
            prop = data[row["m_Property"]["m_Id"]]
            name = prop.get("m_OverrideReferenceName") or prop.get("m_DefaultReferenceName")
            value = props.get(name, {})
            if value.get("kind") not in ("Float", "Range"):
                issues.append(f"{key}: unresolved or unsupported property")
            else:
                record["value"] = {"name": name, "default": value["scalar"]}
        elif kind == "ColorNode":
            color = row["m_Color"]
            rgb = [color["color"][c] for c in "rgb"]
            if (
                snapshot.get("color_space") != "Linear"
                or row.get("m_SGVersion") != 1
                or color["mode"] not in (0, 1)
            ):
                issues.append(f"{key}: unsupported color space or node version")
            elif color["mode"] == 0:
                rgb = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
            record["value"] = rgb
        elif kind == "Vector1Node":
            inputs = [data[r["m_Id"]] for r in row["m_Slots"] if data[r["m_Id"]]["m_Id"] == 1]
            record["value"] = inputs[0]["m_Value"] if len(inputs) == 1 else None
        else:
            record["inputs"] = [edges[s] for s in slots]
    return {
        "nodes": records,
        "outputs": outputs,
        "unlit": unlit,
        "limitations": issues,
        "inventory": notes,
    }
