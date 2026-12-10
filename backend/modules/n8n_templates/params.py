"""Per-customer parameters of a template.

A template declares parameters: named node fields that each deployed copy sets
for itself (a customer's tenant id, a base URL, a channel, a schedule). A
parameter points at one or more scalar fields (`fields`), each a `node` plus a
dotted `path` under the node's parameters (list indices as numbers, e.g.
`assignments.assignments.0.value`). One value sets all of them: the same Data
Table id used by two nodes is one parameter.

The source workflow keeps its own value in that field, so it stays runnable and
that value is the default. A copy's values are written into the definition
before it is deployed, and the copy's baseline is the rendered definition, so a
customer value is never reported as a local change, while an edit made by hand
on the instance still is.

In a bundle (a template with member workflows), a field may name the member it
lives in with `workflow` (the member's key, its source workflow id). A field
without one is on the root workflow. Each function works on one workflow at a
time: `workflow=""` is the root, otherwise the member's key.

Pure functions only: no I/O.
"""

from __future__ import annotations

import copy
import hashlib
import math
import re
from typing import Any, Optional

from backend.modules.n8n_templates.fingerprint import is_marker

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_PARAMETERS = 50
MAX_VALUE_LEN = 10000
_STICKY = "n8n-nodes-base.stickyNote"


def split_path(path: str) -> list[Any]:
    out: list[Any] = []
    for seg in str(path or "").split("."):
        if seg == "":
            raise ValueError("empty path segment")
        out.append(int(seg) if seg.isdigit() else seg)
    return out


def _node(definition: dict, name: str) -> Optional[dict]:
    return next((n for n in definition.get("nodes") or [] if n.get("name") == name), None)


def _walk(params: Any, segs: list[Any]) -> tuple[bool, Any]:
    cur = params
    for s in segs:
        if isinstance(s, int) and isinstance(cur, list) and 0 <= s < len(cur):
            cur = cur[s]
        elif isinstance(cur, dict) and str(s) in cur:
            cur = cur[str(s)]
        else:
            return False, None
    return True, cur


def get_value(definition: dict, node: str, path: str) -> tuple[bool, Any]:
    """(found, value) of one parameter field in a definition."""
    n = _node(definition, node)
    if n is None:
        return False, None
    try:
        segs = split_path(path)
    except ValueError:
        return False, None
    return _walk(n.get("parameters") or {}, segs)


def _is_scalar(v: Any) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def fields_of(p: dict, workflow: str = "") -> list[dict]:
    """The fields one parameter sets in one workflow ("" for the root)."""
    return [f for f in p.get("fields") or []
            if f.get("node") and f.get("path") and str(f.get("workflow") or "") == workflow]


def workflows_of(p: dict) -> list[str]:
    """The workflows a parameter has fields in, root ("") first."""
    seen: list[str] = []
    for f in p.get("fields") or []:
        w = str(f.get("workflow") or "")
        if w not in seen:
            seen.append(w)
    return sorted(seen, key=lambda w: (w != "", w))


def default_of(definition: dict, p: dict, workflow: str = "") -> tuple[bool, Any]:
    """(found, value) of a parameter's first field present in `definition`."""
    for f in fields_of(p, workflow):
        found, v = get_value(definition, f["node"], f["path"])
        if found:
            return True, v
    return False, None


def kind_of(v: Any) -> str:
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    return "string"


def coerce(value: Any, like: Any) -> Any:
    """Give `value` the type of the field's current value. Raises ValueError when it cannot."""
    k = kind_of(like)
    if k == "boolean":
        if isinstance(value, bool):
            return value
        s = str(value).strip().lower()
        if s in ("true", "1", "yes", "on"):
            return True
        if s in ("false", "0", "no", "off"):
            return False
        raise ValueError(f"'{value}' is not true or false")
    if k == "number":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            n = value
        else:
            s = str(value).strip()
            try:
                n = int(s) if re.fullmatch(r"-?\d+", s) else float(s)
            except ValueError:
                raise ValueError(f"'{value}' is not a number") from None
        # float() takes "NaN", "inf" and "1e999"; none of them is a value JSON can carry.
        if isinstance(n, float) and not math.isfinite(n):
            raise ValueError(f"'{value}' is not a finite number")
        return n
    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


def _set(params: Any, segs: list[Any], value: Any) -> bool:
    cur = params
    for s in segs[:-1]:
        if isinstance(s, int) and isinstance(cur, list) and 0 <= s < len(cur):
            cur = cur[s]
        elif isinstance(cur, dict) and str(s) in cur:
            cur = cur[str(s)]
        else:
            return False
    last = segs[-1]
    if isinstance(last, int) and isinstance(cur, list) and 0 <= last < len(cur):
        cur[last] = value
        return True
    if isinstance(cur, dict) and str(last) in cur:
        cur[str(last)] = value
        return True
    return False


def clean_values(spec: list[dict], values: Optional[dict]) -> dict:
    """Values for declared keys only; empty strings and None mean "use the default"."""
    keys = {p["key"] for p in spec or []}
    out = {}
    for k, v in (values or {}).items():
        if k in keys and v is not None and v != "":
            out[k] = v
    return out


def default_in(definition: dict, p: dict, members: Optional[dict] = None) -> tuple[bool, Any]:
    """`default_of` over the root, then each member it has fields in (`members`: key -> definition)."""
    for w in workflows_of(p):
        d = definition if not w else (members or {}).get(w)
        if d is not None:
            found, v = default_of(d, p, w)
            if found:
                return True, v
    return False, None


def apply(definition: dict, spec: list[dict], values: Optional[dict],
          workflow: str = "") -> tuple[dict, list[str]]:
    """The definition with a copy's values written in, and problems (for the operator).

    A parameter with no value keeps the template's default. A parameter whose
    node or field is not in this version is reported and skipped.
    """
    vals = clean_values(spec, values)
    if not spec or not vals:
        return definition, []
    out = copy.deepcopy(definition)
    problems: list[str] = []
    for p in spec:
        if p["key"] not in vals:
            continue
        label = p.get("label") or p["key"]
        # Convert for every field first and write only when all convert: a parameter is set
        # on all its fields or on none, never half.
        writes, failed = [], False
        for f in fields_of(p, workflow):
            found, current = get_value(out, f["node"], f["path"])
            if not found:
                problems.append(f"{label}: field {f['node']} › {f['path']} is not in this version, not set")
                continue
            try:
                writes.append((f, coerce(vals[p["key"]], current)))
            except ValueError as e:
                problems.append(f"{label}: {e}")
                failed = True
                break
        if failed:
            continue
        for f, v in writes:
            _set(_node(out, f["node"]).setdefault("parameters", {}), split_path(f["path"]), v)
    return out, problems


def defaults(definition: dict, spec: list[dict], members: Optional[dict] = None) -> dict:
    """Each parameter's value in the template version (what a copy gets without its own value)."""
    out = {}
    for p in spec or []:
        found, v = default_in(definition, p, members)
        out[p["key"]] = v if found else None
    return out


def unapply(definition: dict, spec: list[dict], template_definition: dict, workflow: str = "") -> dict:
    """Put the template's defaults back in a copy's definition (adopting a copy as a version).

    Without this, one customer's values would become every customer's default.
    """
    if not spec:
        return definition
    out = copy.deepcopy(definition)
    for p in spec:
        for f in fields_of(p, workflow):
            found, default = get_value(template_definition, f["node"], f["path"])
            node = _node(out, f["node"])
            if found and node is not None:
                _set(node.setdefault("parameters", {}), split_path(f["path"]), copy.deepcopy(default))
    return out


def missing_required(spec: list[dict], values: Optional[dict]) -> list[str]:
    vals = clean_values(spec, values)
    return [p.get("label") or p["key"] for p in spec or [] if p.get("required") and p["key"] not in vals]


def validate_spec(spec: list[dict], definition: dict,
                  members: Optional[dict] = None) -> tuple[list[dict], list[str]]:
    """Normalised parameters and the errors that stop them being saved.

    `members` (key -> definition) are the bundle's other workflows, for fields that name one."""
    errors: list[str] = []
    out: list[dict] = []
    if len(spec) > MAX_PARAMETERS:
        return [], [f"At most {MAX_PARAMETERS} parameters."]
    seen_keys: set[str] = set()
    seen_fields: set[tuple[str, str, str]] = set()
    for i, raw in enumerate(spec):
        key = str(raw.get("key") or "").strip()
        where = f"Parameter {i + 1}"
        raw_fields = raw.get("fields") or ([{"node": raw.get("node"), "path": raw.get("path")}]
                                           if raw.get("node") else [])
        fields = [{"node": str(f.get("node") or ""), "path": str(f.get("path") or "").strip(),
                   **({"workflow": str(f["workflow"])} if f.get("workflow") else {})}
                  for f in raw_fields if isinstance(f, dict)]
        if not KEY_RE.match(key):
            errors.append(f"{where}: key '{key}' must be lowercase letters, digits and _ (start with a letter).")
            continue
        if key in seen_keys:
            errors.append(f"{where}: key '{key}' is used twice.")
            continue
        if not fields:
            errors.append(f"{where}: pick at least one field.")
            continue
        kinds, bad = set(), False
        for f in fields:
            node, path, wf = f["node"], f["path"], f.get("workflow", "")
            if (wf, node, path) in seen_fields:
                errors.append(f"{where}: {node} › {path} is already set by a parameter.")
                bad = True
                continue
            target = definition if not wf else (members or {}).get(wf)
            if target is None:
                errors.append(f"{where}: {node} › {path} is in a workflow that is not part of the template.")
                bad = True
                continue
            found, value = get_value(target, node, path)
            if not found:
                errors.append(f"{where}: {node} › {path} is not a field in the latest version.")
                bad = True
            elif not _is_scalar(value):
                errors.append(f"{where}: {node} › {path} is not a single value (text, number or true/false).")
                bad = True
            else:
                kinds.add(kind_of(value))
            seen_fields.add((wf, node, path))
        if bad:
            continue
        if len(kinds) > 1:
            errors.append(f"{where}: its fields hold different kinds of value ({', '.join(sorted(kinds))}).")
            continue
        seen_keys.add(key)
        out.append({
            "key": key,
            "label": str(raw.get("label") or key).strip()[:80],
            "description": str(raw.get("description") or "").strip()[:300],
            "fields": fields,
            "kind": kinds.pop(),
            "required": bool(raw.get("required")),
        })
    return out, errors


def check_values(spec: list[dict], values: dict, definition: dict, members: Optional[dict] = None) -> list[str]:
    """Errors in a set of values: unknown keys, values that do not fit the field's type, too long."""
    keys = {p["key"]: p for p in spec or []}
    errors = []
    for k, v in (values or {}).items():
        if k not in keys:
            errors.append(f"'{k}' is not a parameter of this template.")
            continue
        if v is None or v == "":
            continue
        if len(str(v)) > MAX_VALUE_LEN:
            errors.append(f"{keys[k].get('label') or k}: value too long.")
            continue
        # Every field, in every workflow it is in: a value that fits the root but not a member
        # would otherwise be written to the root and refused for the member.
        for w in workflows_of(keys[k]):
            d = definition if not w else (members or {}).get(w)
            if d is None:
                continue
            bad = ""
            for f in fields_of(keys[k], w):
                found, current = get_value(d, f["node"], f["path"])
                if not found:
                    continue
                try:
                    coerce(v, current)
                except ValueError as e:
                    bad = f"{keys[k].get('label') or k}: {e}"
                    break
            if bad:
                errors.append(bad)
                break
    return errors


def stale(spec: list[dict], definition: dict, members: Optional[dict] = None) -> list[str]:
    """Parameters whose field is not in `definition` (after publishing a version that removed it)."""
    out = []
    for p in spec or []:
        for w in workflows_of(p):
            d = definition if not w else (members or {}).get(w)
            where = "" if not w else f"{(d or {}).get('name') or w} › "
            for f in fields_of(p, w):
                if d is None or not get_value(d, f["node"], f["path"])[0]:
                    out.append(f"{p.get('label') or p['key']} ({where}{f['node']} › {f['path']})")
    return out


def candidates(definition: dict, limit: int = 400, workflow: str = "") -> list[dict]:
    """Every single-value field of every node, for the parameter picker. `value` is cut at 200
    characters for display; `digest` is of the whole value, so equal-value matching stays exact."""
    out: list[dict] = []

    def walk(node: str, ntype: str, v: Any, segs: list[str], depth: int) -> None:
        if len(out) >= limit or depth > 8:
            return
        if isinstance(v, dict):
            for k, x in v.items():
                walk(node, ntype, x, segs + [str(k)], depth + 1)
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(node, ntype, x, segs + [str(i)], depth + 1)
        elif _is_scalar(v) and segs:
            s = "" if v is None else str(v)
            out.append({"node": node, "type": ntype, "path": ".".join(segs), "kind": kind_of(v),
                        **({"workflow": workflow} if workflow else {}),
                        "value": s if len(s) <= 200 else s[:200] + "…",
                        "digest": hashlib.sha256(s.encode()).hexdigest()[:16]})

    for n in definition.get("nodes") or []:
        if is_marker(n) or n.get("type") == _STICKY:
            continue
        walk(n.get("name", ""), n.get("type", ""), n.get("parameters") or {}, [], 0)
    return out
