"""Explicit Studio editor worker tool. Only create fresh staged materials."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.cinetwin.material_probe import PHASES
from packages.studio.cedx.compiler import PINS, digest
from packages.studio.cedx.session import file_sha, read, replay, run, verify_source


def expression_name(kind):
    return "MaterialExpression" + ("Sine" if kind == "SineRadians" else kind)


def inspect_target(api):
    project = Path(
        api.Paths.convert_relative_path_to_full(api.Paths.get_project_file_path())
    ).resolve(strict=True)
    if project.suffix.lower() != ".uproject":
        raise ValueError("Unreal staging project required")
    lib = api.MaterialEditingLibrary
    for method in (
        "create_material_expression",
        "connect_material_expressions",
        "connect_material_property",
        "recompile_material",
    ):
        if not callable(getattr(lib, method, None)):
            raise TypeError("Missing editor operation " + method)
    return {
        "kind": "cedx.unreal.1",
        "version": api.SystemLibrary.get_engine_version(),
        "project": digest(project.as_posix()),
        "project_sha256": file_sha(project),
        "operations": sorted(k for k in PINS if getattr(api, expression_name(k), None)),
    }


def load_textures(api, review):
    bindings = review["context"]["textures"]
    required = {
        cmd["value"] for cmd in review["attempts"][0]["commands"] if cmd["kind"] == "TextureSample"
    }
    if required != bindings.keys():
        raise ValueError("Missing or extraneous texture binding")
    loaded = {}
    for sha, path in bindings.items():
        if not re.fullmatch(r"/Game/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+", path):
            raise ValueError("Invalid texture path")
        texture = api.load_asset(path)
        if (
            not texture
            or texture.get_class().get_name() != "Texture2D"
            or not texture.get_editor_property("srgb")
            or texture.get_path_name().split(".")[0] != path
        ):
            raise ValueError("Expected exact sRGB Texture2D")
        source = texture.get_editor_property("asset_import_data").get_first_filename()
        if not source or file_sha(source) != sha:
            raise ValueError("Imported texture source differs from Unity")
        loaded[sha] = texture
    return loaded


def sample(api, material):
    world = api.get_editor_subsystem(api.UnrealEditorSubsystem).get_editor_world()
    library = api.RenderingLibrary
    rt = library.create_render_target2d(world, 8, 8, api.TextureRenderTargetFormat.RTF_RGBA16F)
    try:
        instance = api.MaterialLibrary.create_dynamic_material_instance(world, material)
        trace = []
        for phase in PHASES:
            instance.set_scalar_parameter_value("_Phase", phase)
            library.clear_render_target2d(world, rt, api.LinearColor(0, 0, 0, 0))
            library.draw_material_to_render_target(world, rt, instance)
            color = library.read_render_target_raw_pixel(world, rt, 4, 4, False)
            trace.append([color.r, color.g, color.b])
        return trace
    finally:
        library.release_render_target2d(rt)


def build(api, path, plan, textures, unlit, capture):
    folder, name = path.rsplit("/", 1)
    if api.EditorAssetLibrary.does_asset_exist(path):
        raise ValueError("Destination occupied")
    tools = api.AssetToolsHelpers.get_asset_tools()
    mat = tools.create_asset(name, folder, api.Material, api.MaterialFactoryNew())
    if not mat or mat.get_path_name().split(".")[0] != path:
        raise RuntimeError("Unable to create exact material destination")
    if unlit:
        mat.set_editor_property("shading_model", api.MaterialShadingModel.MSM_UNLIT)
    lib = api.MaterialEditingLibrary
    nodes = []

    def pin(index):
        return "RGB" if plan["commands"][index]["kind"] == "TextureSample" else ""

    for i, cmd in enumerate(plan["commands"]):
        kind, value = cmd["kind"], cmd.get("value")
        node = lib.create_material_expression(
            mat, getattr(api, expression_name(kind)), -300, i * 140
        )
        if not node:
            raise RuntimeError("Expression creation failed for " + kind)
        if kind == "Constant":
            node.set_editor_property("r", value)
        elif kind == "Constant3Vector":
            node.set_editor_property("constant", api.LinearColor(*value, 1.0))
        elif kind == "ScalarParameter":
            node.set_editor_property("parameter_name", value["name"])
            node.set_editor_property("default_value", value["default"])
        elif kind == "TextureSample":
            node.set_editor_property("texture", textures[value])
        elif kind == "SineRadians":
            node.set_editor_property("period", 6.283185307179586)
        for src, port in zip(cmd["inputs"], PINS[kind], strict=True):
            if lib.connect_material_expressions(nodes[src], pin(src), node, port) is not True:
                raise RuntimeError(f"Failed to connect {kind} input {port}")
        nodes.append(node)
    for output, index in plan["outputs"].items():
        prop = (
            api.MaterialProperty.MP_BASE_COLOR
            if output == "BaseColor"
            else api.MaterialProperty.MP_EMISSIVE_COLOR
        )
        if lib.connect_material_property(nodes[index], pin(index), prop) is not True:
            raise RuntimeError("Material output failed for " + output)
    lib.layout_material_expressions(mat)
    errors = lib.recompile_material(mat)
    if errors is None:
        raise RuntimeError("Native compiler diagnostics unavailable")
    if errors:
        return {"asset": path, "errors": [str(x)[:512] for x in errors], "saved": False}
    observed = sample(api, mat) if capture else []
    if not api.EditorAssetLibrary.save_loaded_asset(mat):
        raise RuntimeError("Unreal save failed")
    if not api.EditorAssetLibrary.does_asset_exist(path):
        raise RuntimeError("Missing persisted material")
    return {"asset": path, "errors": [], "saved": True, "observed": observed}


def execute(api, snapshot, review, *, unity_project, approval, backed_up=False, rights=False):
    if backed_up is not True or rights is not True:
        raise ValueError("Confirm backed-up staging project and source rights")
    verified = replay(snapshot, inspect_target(api), review, approval)
    verify_source(snapshot, unity_project)
    textures = load_textures(api, verified)
    paths = [
        f"/Game/CutSceneStudio/CEDX/M_{approval[:24]}_{i}" for i in range(len(verified["attempts"]))
    ]
    if any(api.EditorAssetLibrary.does_asset_exist(path) for path in paths):
        raise ValueError("Material staging destination occupied")
    commands = verified["attempts"][0]["commands"]
    capture = (
        verified["unlit"]
        and bool(snapshot.get("probes"))
        and not textures
        and all(cmd["kind"] != "Time" for cmd in commands)
    )
    result = run(
        verified,
        snapshot,
        lambda i, plan: build(api, paths[i], plan, textures, verified["unlit"], capture),
    )
    result["reserved_paths"] = paths
    return result


def apply(snapshot_path, review_path, **approval):
    import unreal

    return execute(unreal, read(snapshot_path), read(review_path), **approval)
