"""Bindings merge — apply a flow node's override diff over the canonical
agent bindings.

Spec: docs/specs/d1-agent-resource-bindings.md §8.2

Diff vocabulary is alias-keyed `add` / `remove` per category. There is no
"modify" — to change a binding you remove the old alias and add the new
one (or simply add with the same alias, which replaces).

Pure function. Testable without spawning anything. Lives outside the
resolver because M4 wants to render the merged view in a "Compiled" panel
without triggering a real resolve cycle.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from backend.modules.assistant.bindings.schema import AgentBindings

_CATEGORIES = ("databases", "containers", "secrets", "mcps", "knowledge")


def merge_bindings(
    canonical: AgentBindings,
    overrides: dict[str, Any] | None,
) -> AgentBindings:
    """Apply `overrides` (flow node diff) onto `canonical` and return the
    merged AgentBindings.

    Override shape per category:

        {
          "secrets":    {"add": [SecretBinding-as-dict, ...],
                         "remove": ["alias-to-drop", ...]},
          "containers": {"add": [...], "remove": [...]},
          ...
        }

    Semantics:
      - `remove` runs first; aliases listed are dropped from canonical.
      - `add` runs second; entries are appended. If an alias matches an
        existing canonical alias, the override entry REPLACES it (the
        idiomatic "modify" path).
      - Categories absent from overrides are passed through untouched.
      - Duplicate aliases within the merged result raise ValueError.
    """
    if not overrides:
        return canonical

    merged: dict[str, list[dict[str, Any]]] = {
        cat: [item.model_dump() for item in getattr(canonical, cat)]
        for cat in _CATEGORIES
    }

    for cat in _CATEGORIES:
        diff = overrides.get(cat)
        if not diff:
            continue

        # Remove first
        remove_set = set(diff.get("remove", []))
        merged[cat] = [item for item in merged[cat] if item["alias"] not in remove_set]

        # Add / replace second
        for entry in diff.get("add", []):
            entry_dict: dict[str, Any] = entry if isinstance(entry, dict) else entry.model_dump()
            alias = entry_dict["alias"]
            for i, existing in enumerate(merged[cat]):
                if existing["alias"] == alias:
                    merged[cat][i] = entry_dict
                    break
            else:
                merged[cat].append(entry_dict)

    # Validate merged result against schema
    try:
        result = AgentBindings.model_validate(merged)
    except Exception as exc:
        raise ValueError(f"merged bindings failed schema validation: {exc}") from exc

    # Duplicate-alias check (within each category)
    for cat in _CATEGORIES:
        aliases = [item.alias for item in getattr(result, cat)]
        dupes = [a for a, cnt in Counter(aliases).items() if cnt > 1]
        if dupes:
            raise ValueError(f"duplicate aliases in '{cat}': {dupes}")

    return result
