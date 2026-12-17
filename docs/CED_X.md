# CED-X-001 · Reconstruct a Unity Shader Graph in Unreal

This branch adds an experimental material tool to Studio. It also adds
`cedx_accountability` to normal file-based backend reports. Each CSIR finding
and scoped Source Sense component keeps its identity, candidate route or
evidence gap. A count-only surface is marked `SUMMARY_ONLY`. Coverage never
certifies conversion. Existing timeline approval and execution remain separate.

## Try the compiler without either engine

Run from the checkout using the Studio Python environment. Choose a fresh output directory.

```powershell
python tools/studio.py cedx --demo --out "$env:TEMP/cedx-demo-1"
python -m pytest -q tests/studio/test_cedx.py
```

The simulation builds a timed glow with speed, intensity, linear tint and a
synthetic texture. Inspect `review.json` for the ordered, source-attributed
commands and `attempt-0.dot` for a graph. Graphviz can render it with
`dot -Tsvg attempt-0.dot -o material.svg`. The demo cannot authorize a native write.
The compiler compares the source formula and target commands at seven inputs.
The result remains `UNVERIFIED` until independent native evidence is available.

## Exercise both editors on a disposable project

Use Unity 6 with URP and Shader Graph 17, Unreal Editor 5.8 with rendering,
Python Editor Script Plugin and Editor Scripting Utilities. Restart the editors
after updating the checkout. Use a backed-up staging project, a fresh local
run directory outside both projects and assets you may copy. Keep snapshots
private. They can contain graph source and project-specific identifiers.

1. Install the Studio Unity package as in the README. In a linear-color project
   make an opaque URP Unlit graph. Disable material override and alpha clipping.
   Add an exposed Float with reference `_Phase`. Connect it to Sine and connect
   Sine to Base Color. Save the graph and a material using it under Assets.
   Select the material and choose **Tools → CutScene Studio → CED-X → Export
   selected Shader Graph material**. Save as `source.json`. The exporter uses
   a temporary clone for its seven optional phase samples. It never edits the source.
2. In Unreal's Python console, point `repo` at this checkout and `work` at the
   new run directory. Use the following as Python statements.

```python
import json, sys
from pathlib import Path
repo = Path.home() / "Projects" / "CutScene-Studio"
work = Path.home() / "cedx-run-1"
sys.path.insert(0, str(repo / "integrations" / "unreal"))
import studio_local_editor_worker as worker
target = worker.inspect_material_target()
with (work / "target.json").open("x", encoding="utf-8") as stream:
    json.dump(target, stream, indent=2)
```

3. Prepare the review outside the editor. Change the example Unity project root
   to match the export. Add `--ollama qwen2.5:7b-instruct` to use the existing
   local agent after installing its dependencies and starting the model.

```powershell
$work = Join-Path $HOME "cedx-run-1"
python tools/studio.py cedx --snapshot "$work/source.json" --target "$work/target.json" --unity-project "$HOME/Projects/UnitySample" --out "$work/review"
```

4. Check the source inventory, warnings, operations and **all** attempts.
   Exit 2 means the graph is blocked. Exit 3 means the inputs or environment
   need attention. Exit 0 means review is available. Copy the printed SHA-256
   only after inspecting that review. Reconfirm the loaded staging project.
   Run this in Unreal only if both confirmations are true.

```python
approved = "replace-with-the-reviewed-sha256"
result = worker.reconstruct_material(
    work / "source.json", work / "review" / "review.json",
    unity_project=Path.home() / "Projects" / "UnitySample",
    approval=approved, backed_up=True, rights=True)
with (work / "result.json").open("x", encoding="utf-8") as stream:
    json.dump(result, stream, indent=2, allow_nan=False)
print(result)
```

The editor checks the loaded project path and file hash, capability probe,
Unity file hashes, GUIDs, project identity, knowledge and approval. It recompiles
from source and compares the entire review. Only fresh material assets under
`/Game/CutSceneStudio/CEDX` are permitted. The tool does not assign them to
existing actors. A compiler diagnostic or probe mismatch permits the next
reviewed candidate, up to three attempts total. An unexpected native error
stops the run. Failed attempts may leave new assets in memory or on disk.
Inspect the reported reserved paths, discard that staging copy or restore
its backup. The tool never deletes existing assets or silently overwrites a prior run.

5. Check the per-attempt probe and compare the two rendered materials.
   Try a second graph with an additional Multiply and an explicitly wired
   Float constant. For a synthesis experiment, wire A, B and T on a Lerp
   node, drive T from Sine, and enable Ollama. The agent may propose up to five
   binary instructions. The compiler checks their polynomial coefficients against
   A + (B − A) × T and gives the agent one correction attempt. Floating-point
   comparisons and native checks are still necessary.

## Knowledge, validation and limits

- [Knowledge catalog](../packages/studio/cedx/knowledge.json) contains version gates,
  source meanings, evidence links and executable expressions. Updating it changes
  the approval hash. The Unreal Sine input is scaled by 1/(2π) or the period is set
  to 2π. Model text is never evaluated as Python, C++ or HLSL.
- Optional `--documents pair.json` consumes two local Knowledge Manager snapshots.
  Use top-level keys `reviewed` and `observed`. Each maps the catalog evidence keys
  `unity`, `unreal` and `commands` to an object with the exact catalog `url`,
  `version` and a lowercase `normalized_sha256`. Changes block affected operations.
  This is an offline adapter. The Studio process does not crawl websites, import
  arbitrary documentation as code or automatically approve new operations.
- Optional `--textures textures.json` maps each source texture file SHA-256 to an
  existing Unreal package path such as `/Game/Textures/T_Brick`. The editor checks
  the imported source file's bytes and sRGB setting. Only default UV0 RGB is
  modeled. Import settings and rendered texture parity remain unverified.
- The exporter reads a selected saved material. It supports a subset of Unity
  MultiJson, scalar constants and parameters, linear-project Color nodes, Time,
  arithmetic, Sine, Cosine, One Minus, Lerp, texture samples, Base Color and
  Emission. Connect all arithmetic inputs. Unsupported nodes, custom HLSL,
  subgraphs, keyword variants, unsupported ports and unknown versions block
  the graph. Default blocks are inventoried but their shading parity is unproven.
- CineTwin compares RGB at one sample position for seven controlled phase values
  using the Unity capture, Unreal readback and CPU oracle. Absolute tolerance is
  0.005 per channel. Flat or missing traces cannot pass. Only this probe can be
  `VERIFIED`. Time, textures, lighting, arbitrary behavior and the full scene stay
  outside this claim. The top-level material remains `UNVERIFIED` even after a
  passing probe. Compare native evidence separately before accepting an asset.
- Save the optional `result["experience"]` object alone to use `--experience`.
  It reorders eligible plans for an exact matching context. It cannot authorize a
  write or bypass retesting. Use pristine staging for repeat runs. No training,
  cloud upload, live model inference or engine execution occurs in CI.
