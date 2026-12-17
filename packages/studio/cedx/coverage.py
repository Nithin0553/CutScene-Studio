"""One review row per CSIR finding and in-scope Source Sense component."""

from __future__ import annotations


def account(preflight, surface, dispatch):
    rows = []
    catalog = dispatch.catalog()
    for item in preflight["findings"]:
        route = dispatch.recipe(item["ced"], features=catalog)
        actions = route.get("potential_builder_actions", [])
        rows.append(
            {
                "location": item["source_location"],
                "id": item["source_id"],
                "semantic": item["ced"],
                "state": item["state"],
                "strategy": route["candidate_route"],
                "operations": actions,
                "reason": item["reason"],
                "behavior_verified": False,
            }
        )
    detailed = bool(surface and "component_findings" in surface)
    if detailed:
        for index, item in enumerate(surface["component_findings"]):
            rows.append(
                {
                    "location": f"component[{index}]",
                    "id": item["source_component_id"],
                    "semantic": item["native_component"],
                    "state": item["state"],
                    "strategy": "source_snapshot"
                    if "PARTIAL" in item["state"]
                    else "native_evidence_required",
                    "behavior_verified": False,
                }
            )
    return {
        "occurrences": len(rows),
        "rows": rows,
        "complete_transfer_verified": False,
        "surface_included": detailed,
        "source_sense": "DETAILED" if detailed else "SUMMARY_ONLY" if surface else "NOT_COLLECTED",
    }
