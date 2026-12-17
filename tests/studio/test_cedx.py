"""Engine-free CED-X experiments. No native acceptance is implied."""

from __future__ import annotations

import copy
import hashlib
import json
import math
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from integrations.unreal import cedx_material
from packages.cinetwin.material_probe import PHASES, compare
from packages.studio.cedx.compiler import PINS, compile_graph, digest, simulate
from packages.studio.cedx.session import prepare, read, replay, run, verify_source
from packages.studio.cedx.synthesis import prove
from packages.studio.cedx.unity import extract
from packages.studio.transfer_agent import TransferAgent
from tools import studio_cedx

PROGRAM = [
    {"op": "Subtract", "a": 1, "b": 0},
    {"op": "Multiply", "a": 3, "b": 2},
    {"op": "Add", "a": 0, "b": 4},
]


def test_demo_deterministic(tmp_path):
    for name in ("one", "two"):
        assert studio_cedx.main(["--demo", "--out", str(tmp_path / name)]) == 0
    assert (tmp_path / "one/review.json").read_bytes() == (
        tmp_path / "two/review.json"
    ).read_bytes()
    assert "EmissiveColor" in (tmp_path / "one/attempt-0.dot").read_text()
    assert studio_cedx.main(["--demo", "--out", str(tmp_path / "one")]) == 3


@pytest.mark.parametrize(
    ("op", "unavailable"),
    [
        ("sine", "SineRadians"),
        ("sine", "Multiply"),
        ("cosine", "Cosine"),
        ("one_minus", "OneMinus"),
        ("subtract", "Subtract"),
        ("lerp", "LinearInterpolate"),
    ],
)
def test_unseen_topologies_and_target_alternatives(op, unavailable):
    args = {"subtract": ["t", "x"], "lerp": ["t", "x", "t"]}.get(op, ["t"])
    graph = {
        "nodes": [
            {"id": "out", "op": op, "inputs": args},
            {"id": "t", "op": "time"},
            {"id": "x", "op": "scalar", "value": -2.3},
        ],
        "outputs": {"EmissiveColor": "out"},
    }
    plan = compile_graph(graph, set(PINS) - {unavailable})
    assert plan["status"] == "UNVERIFIED"
    assert unavailable not in {x["kind"] for x in plan["commands"]}
    for t in (-2.5, 0.001, 0.75, 1.25, math.pi, 42):
        a, b = simulate(graph, plan, t)
        assert a["EmissiveColor"] == pytest.approx(b["EmissiveColor"], abs=1e-8)


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "a", "op": "sine", "inputs": ["a"]},
        {"id": "a", "op": "sine", "inputs": ["missing"]},
        {"id": "a", "op": "add", "inputs": ["t"]},
        {"id": "t", "op": "time"},
        {"id": "a", "op": "custom_hlsl"},
        {"id": "a", "op": "scalar", "value": True},
        {"id": "a", "op": "parameter", "value": {"name": "../bad", "default": 3}},
    ],
)
def test_inactive_or_bad_nodes_cannot_disappear(bad):
    plan = compile_graph(
        {"nodes": [{"id": "t", "op": "time"}, bad], "outputs": {"BaseColor": "t"}}, PINS
    )
    assert plan["status"] == "BLOCKED"
    assert len(plan["findings"]) == 2
    assert not plan["commands"]


def test_agent_synthesizes_and_repairs_polynomial():
    pytest.importorskip("langgraph")
    provider = MagicMock()
    provider.generate.side_effect = [
        SimpleNamespace(data={"steps": PROGRAM[:1]}),
        SimpleNamespace(data={"steps": PROGRAM}),
    ]
    graph = {
        "nodes": [{"id": k, "op": "scalar", "value": v} for k, v in zip("abt", (2, 4, 0.25))]
        + [{"id": "n", "op": "lerp", "inputs": list("abt")}],
        "outputs": {"BaseColor": "n"},
    }
    plan = compile_graph(graph, PINS, agent=TransferAgent(provider))
    assert provider.generate.call_count == 2
    assert "failed" in provider.generate.call_args.args[0]
    assert plan["selections"]["lerp"] == "synthesized"
    assert simulate(graph, plan, 0)[1]["BaseColor"] == [2.5] * 3
    assert compile_graph(graph, PINS, program=PROGRAM, choices=plan["selections"]) == plan


@pytest.mark.parametrize(
    "bad",
    [
        [{"op": "exec", "a": 0, "b": 1}],
        PROGRAM * 2,
        [{"op": "Add", "a": 3, "b": 1}],
        PROGRAM[:2],
        [],
    ],
)
def test_reject_unproven_code(bad):
    with pytest.raises(ValueError):
        prove(bad, PINS)


def ref(name):
    return {"m_Id": name}


def edge(src, port, dest, slot):
    return {
        "m_OutputSlot": {"m_Node": ref(src), "m_SlotId": port},
        "m_InputSlot": {"m_Node": ref(dest), "m_SlotId": slot},
    }


def obj(name, kind, **fields):
    return {"m_ObjectId": name, "m_Type": "UnityEditor.ShaderGraph." + kind, **fields}


@pytest.fixture
def snapshot(tmp_path):
    items = [
        obj(
            "root",
            "GraphData",
            m_Nodes=[ref(i) for i in "psb"],
            m_Edges=[edge("p", 0, "s", 0), edge("s", 1, "b", 0)],
            m_ActiveTargets=[ref("target")],
        ),
        obj("target", "UniversalTarget", m_ActiveSubTarget=ref("sub")),
        obj("sub", "UniversalUnlitSubTarget"),
        obj("p", "PropertyNode", m_Property=ref("phase")),
        obj("phase", "Vector1ShaderProperty", m_OverrideReferenceName="_Phase"),
        obj("s", "SineNode"),
        obj("b", "BlockNode", m_SerializedDescriptor="SurfaceDescription.BaseColor"),
    ]
    data = {
        "kind": "cedx.unity.material.1",
        "package": "17.0.4",
        "unity": "6000.0",
        "project": "sha256:"
        + hashlib.sha256(tmp_path.resolve().as_posix().lower().encode()).hexdigest(),
        "pipeline": "UnityEngine.Rendering.Universal.UniversalRenderPipelineAsset",
        "properties": [{"name": "_Phase", "kind": "Float", "scalar": 0.5}],
        "graph_text": "\n\n".join(map(json.dumps, items)),
        "dependencies": [],
        "probes": [dict.fromkeys("rgb", math.sin(x)) for x in PHASES],
    }
    (tmp_path / "Assets").mkdir()
    for key, file, content in (
        ("material", "m.mat", "material"),
        ("graph", "g.shadergraph", data["graph_text"]),
    ):
        path = tmp_path / "Assets" / file
        path.write_bytes(content.encode())
        guid = digest(file)[:32]
        path.with_name(file + ".meta").write_text("guid: " + guid)
        data.update(
            {
                key + "_path": "Assets/" + file,
                key + "_guid": guid,
                key + "_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
        data["dependencies"].append(guid)
    return data


@pytest.fixture
def api(tmp_path):
    mock = MagicMock()
    project = tmp_path / "stage.uproject"
    project.write_text("{}")
    mock.Paths.convert_relative_path_to_full.return_value = str(project)
    mock.SystemLibrary.get_engine_version.return_value = "5.8.3"
    mock.EditorAssetLibrary.does_asset_exist.return_value = False
    return mock


def test_cli_real_input_shape(snapshot, tmp_path, api):
    src, target = tmp_path / "source.json", tmp_path / "target.json"
    src.write_text(json.dumps(snapshot))
    target.write_text(json.dumps(cedx_material.inspect_target(api)))
    assert (
        studio_cedx.main(
            [
                "--snapshot",
                str(src),
                "--unity-project",
                str(tmp_path),
                "--target",
                str(target),
                "--out",
                str(tmp_path / "run"),
            ]
        )
        == 0
    )
    review = read(tmp_path / "run/review.json")
    assert len(review["inventory"]) == 3
    assert replay(snapshot, read(target), review, digest(review)) == review
    (tmp_path / "Assets/m.mat").write_text("changed")
    with pytest.raises(ValueError, match="Stale"):
        verify_source(snapshot, tmp_path)


def test_custom_function_blocked(snapshot, api):
    snapshot["graph_text"] = snapshot["graph_text"].replace("SineNode", "CustomFunctionNode")
    review = prepare(snapshot, cedx_material.inspect_target(api))
    assert review["status"] == "BLOCKED"
    assert review["attempts"][0]["findings"][1]["status"] == "UNSUPPORTED"


def test_unsupported_version(snapshot, api):
    snapshot["package"] = "19.0"
    assert prepare(snapshot, cedx_material.inspect_target(api))["status"] == "BLOCKED"


def test_replay_rejects_edited_plan_even_if_rehashed(snapshot, api):
    target = cedx_material.inspect_target(api)
    review = prepare(snapshot, target)
    review["attempts"][0]["commands"][0]["kind"] = "RunPython"
    with pytest.raises(ValueError, match="changed"):
        replay(snapshot, target, review, digest(review))


@pytest.mark.parametrize("reason", ["rights", "backed_up", "approval", "project", "occupied"])
def test_native_preflight_before_any_mutation(snapshot, api, tmp_path, reason):
    review = prepare(snapshot, cedx_material.inspect_target(api))
    args = {"rights": True, "backed_up": True, "approval": digest(review)}
    if reason in args:
        args[reason] = False
    elif reason == "occupied":
        api.EditorAssetLibrary.does_asset_exist.return_value = True
    else:
        (tmp_path / "stage.uproject").write_text("changed")
    with pytest.raises(ValueError):
        cedx_material.execute(api, snapshot, review, unity_project=tmp_path, **args)
    api.AssetToolsHelpers.get_asset_tools.assert_not_called()


def test_controlled_native_mock_and_preference_replay(snapshot, api, tmp_path):
    target = cedx_material.inspect_target(api)
    review = prepare(snapshot, target)
    lib = api.MaterialEditingLibrary
    lib.connect_material_expressions.return_value = True
    lib.connect_material_property.return_value = True
    lib.recompile_material.side_effect = [["bad candidate"], []]
    tools = api.AssetToolsHelpers.get_asset_tools.return_value

    def create(name, folder, *_):
        mat = MagicMock()
        mat.get_path_name.return_value = folder + "/" + name + "." + name
        return mat

    tools.create_asset.side_effect = create
    api.EditorAssetLibrary.does_asset_exist.side_effect = [False] * 4 + [True]
    api.RenderingLibrary.read_render_target_raw_pixel.side_effect = [
        SimpleNamespace(**x) for x in snapshot["probes"]
    ]
    report = cedx_material.execute(
        api,
        snapshot,
        review,
        unity_project=tmp_path,
        approval=digest(review),
        rights=True,
        backed_up=True,
    )
    assert len(report["attempts"]) == 2
    assert report["status"] == "UNVERIFIED"
    assert report["experience"]["probe"]["status"] == "VERIFIED"
    assert report["full_material_verified"] is False
    reused = prepare(snapshot, target, experience=report["experience"])
    assert reused["attempts"][0]["selections"]["sine"] == "period"
    target["version"] = "5.8.4"
    with pytest.raises(ValueError, match="stale"):
        prepare(snapshot, target, experience=report["experience"])


def test_compare_rejects_constant_or_nonfinite_traces():
    flat = [[1] * 3 for _ in PHASES]
    assert compare(flat, flat, flat)["status"] == "UNVERIFIED"
    data = copy.deepcopy(flat)
    data[0][0] = math.nan
    assert compare(flat, flat, data)["status"] == "UNVERIFIED"


def test_mismatch_is_bounded_and_never_learned(snapshot, api):
    review = prepare(snapshot, cedx_material.inspect_target(api))
    result = run(review, snapshot, lambda *_: {"observed": [[0] * 3 for _ in PHASES], "errors": []})
    assert result["status"] == "FAILED"
    assert "experience" not in result
    assert len(result["attempts"]) == 2


def test_disconnected_graph_invalid_edges(snapshot):
    snapshot["graph_text"] = snapshot["graph_text"].replace('"m_SlotId": 1', '"m_SlotId": 3')
    assert extract(snapshot)["limitations"]


def test_documentation_change_blocks_only_affected_graph(snapshot, api):
    from packages.studio.cedx.compiler import KNOWLEDGE
    from packages.studio.cedx.evidence import changes

    knowledge = read(KNOWLEDGE)
    target = cedx_material.inspect_target(api)
    old = {
        name: {"url": url, "version": "v1", "normalized_sha256": "a" * 64}
        for name, url in knowledge["evidence"].items()
    }
    updated = copy.deepcopy(old)
    docs = {"reviewed": old, "observed": updated}
    plan = prepare(snapshot, target, documents=docs)
    assert plan["status"] == "UNVERIFIED"
    assert replay(snapshot, target, plan, digest(plan)) == plan
    updated["unity"]["normalized_sha256"] = "b" * 64
    assert changes(knowledge, old, updated)["requires_revalidation"] == ["sine"]
    assert prepare(snapshot, target, documents=docs)["status"] == "BLOCKED"
    updated["unity"]["url"] = "file:///invalid"
    with pytest.raises(ValueError, match="Invalid documentation"):
        prepare(snapshot, target, documents=docs)


def test_color_and_texture_reconstruction(snapshot, api):
    snapshot["color_space"] = "Linear"
    snapshot["properties"] = [
        {"name": "_Base", "kind": "Texture", "uv0_color": True, "texture_sha256": "c" * 64}
    ]
    nodes = [
        obj(
            "root",
            "GraphData",
            m_Nodes=[ref(i) for i in "pcmsb"],
            m_Edges=[
                edge("p", 0, "s", 1),
                edge("s", 0, "m", 0),
                edge("c", 0, "m", 1),
                edge("m", 2, "b", 0),
            ],
            m_ActiveTargets=[ref("target")],
        ),
        obj("target", "UniversalTarget", m_ActiveSubTarget=ref("sub")),
        obj("sub", "UniversalLitSubTarget"),
        obj("p", "PropertyNode", m_Property=ref("prop")),
        obj("prop", "Texture2DShaderProperty", m_DefaultReferenceName="_Base"),
        obj("s", "SampleTexture2DNode"),
        obj("m", "MultiplyNode"),
        obj(
            "c", "ColorNode", m_SGVersion=1, m_Color={"color": dict.fromkeys("rgb", 0.5), "mode": 0}
        ),
        obj("b", "BlockNode", m_SerializedDescriptor="SurfaceDescription.BaseColor"),
    ]
    snapshot["graph_text"] = "\n".join(map(json.dumps, nodes))
    target = cedx_material.inspect_target(api)
    assert prepare(snapshot, target)["status"] == "BLOCKED"
    plan = prepare(snapshot, target, textures={"c" * 64: "/Game/Brick"})
    assert plan["status"] == "UNVERIFIED"
    assert len(plan["inventory"]) == 5
    color = next(x for x in plan["attempts"][0]["commands"] if x["kind"] == "Constant3Vector")
    assert color["value"] == pytest.approx([0.21404114] * 3)
    with pytest.raises(ValueError, match="Texture2D"):
        cedx_material.load_textures(api, plan)


def test_no_model_when_missing_native_primitive(snapshot, api):
    target = cedx_material.inspect_target(api)
    target["operations"] = ["Time"]
    agent = MagicMock()
    plan = prepare(snapshot, target, agent=agent)
    assert plan["status"] == "BLOCKED"
    assert not plan["attempts"][0]["commands"]
    agent.select_mapping.assert_not_called()
